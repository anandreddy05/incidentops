"""What the coding agent can do: read the graph and its workspace, write files
there and run the tests a limited number of times.

The tools (:mod:`incidentops_api.tools.remediation_tools`) are thin wrappers
around :class:`RemediationContext`. File rules are enforced by
:class:`~incidentops_api.services.workspace.Workspace`, the number of test runs
here.
"""

from typing import Any

from fastapi.concurrency import run_in_threadpool

from incidentops_api.graph.queries import GraphQueryService
from incidentops_api.schemas.remediation import TestResults
from incidentops_api.services.investigation_context import (
    GraphUnavailableError,
    compact_overview,
)
from incidentops_api.services.workspace import Workspace, is_test_file

# The first test run and two retries.
MAX_ATTEMPTS = 3


class RemediationContext:
    """One remediation's workspace and progress.

    Args:
        workspace: The clone.
        graph: Query service of the target repository, or ``None`` without
            Neo4j; the symbol methods then raise :class:`GraphUnavailableError`.
        reviewed_diff: The change a human rejected, when the agent revises it.
            The tests do not run until the change is a different one.
    """

    def __init__(
        self,
        workspace: Workspace,
        graph: GraphQueryService | None,
        reviewed_diff: str | None = None,
    ) -> None:
        self.workspace = workspace
        # Of this run; a revision starts again at 0.
        self.attempts = 0
        # Of the last test run, whatever was written since.
        self.results: TestResults | None = None
        self._changed_since_run = False
        self._graph = graph
        self._reviewed_diff = reviewed_diff

    @property
    def tests_passed(self) -> bool:
        """Whether the tests passed on the files as they are now."""
        return (
            self.results is not None
            and self.results.passed
            and not self._changed_since_run
        )

    @property
    def attempts_used(self) -> bool:
        """Whether no test run is left."""
        return self.attempts >= MAX_ATTEMPTS

    async def _overview(self, symbol_id: str) -> dict[str, Any]:
        if self._graph is None:
            raise GraphUnavailableError(
                "The knowledge graph is unavailable; use read_file"
            )
        overview = await self._graph.get_overview(symbol_id)
        if overview is None:
            raise LookupError(f"Unknown symbol_id: {symbol_id}")
        return overview

    async def get_symbol_overview(self, symbol_id: str) -> dict[str, Any]:
        """Signature, docstring, summary and location of one symbol, as of the
        last ingestion.

        Raises:
            GraphUnavailableError: Neo4j was unavailable when the run started.
            LookupError: The graph has no such symbol.
        """
        return compact_overview(await self._overview(symbol_id))

    async def read_symbol_source(self, symbol_id: str) -> dict[str, Any]:
        """Source of one symbol as it is now in the workspace.

        Raises:
            GraphUnavailableError: Neo4j was unavailable when the run started.
            LookupError: The graph or the workspace has no such symbol.
        """
        symbol = await self._overview(symbol_id)
        source = await run_in_threadpool(
            self.workspace.read_symbol, symbol["file"], symbol["qualified_name"]
        )
        return {"symbol_id": symbol_id, **source}

    async def read_file(self, path: str) -> str:
        """See :meth:`Workspace.read_file`."""
        return await run_in_threadpool(self.workspace.read_file, path)

    async def write_file(self, path: str, content: str) -> str:
        """See :meth:`Workspace.write_file`."""
        name = await run_in_threadpool(self.workspace.write_file, path, content)
        self._changed_since_run = True
        return name

    async def run_tests(self) -> TestResults:
        """Run the test suite. Each run is one attempt; without a change since
        the last run, its results are returned again.

        Raises:
            ValueError: The fix or the regression test is still missing, or the
                change is still the one that was rejected.
            PermissionError: No attempts are left, or files were changed in
                another way than with :meth:`write_file`.
        """
        if self.results is not None and not self._changed_since_run:
            return self.results
        if self.attempts_used:
            raise PermissionError(f"All {MAX_ATTEMPTS} test runs are used")
        changed = await run_in_threadpool(self.workspace.changed_files)
        if all(is_test_file(name) for name in changed):
            raise ValueError("Nothing is fixed yet: change the code with write_file")
        if not any(is_test_file(name) for name in changed):
            raise ValueError(
                "The regression test is missing: add a new test_*.py file next to "
                "the existing tests with write_file"
            )
        if (
            self._reviewed_diff is not None
            and await run_in_threadpool(self.workspace.diff) == self._reviewed_diff
        ):
            raise ValueError(
                "The change is still the one that was rejected: revise it with "
                "write_file"
            )
        self.attempts += 1
        self.results = await run_in_threadpool(self.workspace.run_tests)
        self._changed_since_run = False
        return self.results
