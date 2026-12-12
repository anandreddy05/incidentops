"""The coding agent's tools: thin wrappers over
:class:`~incidentops_api.services.remediation_context.RemediationContext`,
which enforces what may be read, written and run. There is no shell tool.

A tool's docstring is the description the LLM sees, so it is written for the
model.
"""

from typing import Any

from langchain_core.tools import BaseTool, tool

from incidentops_api.services.remediation_context import (
    MAX_ATTEMPTS,
    RemediationContext,
)

RUN_TESTS = "run_tests"


def build_remediation_tools(context: RemediationContext) -> list[BaseTool]:
    """The tools of one remediation, bound to its workspace."""

    @tool
    async def get_symbol_overview(symbol_id: str) -> dict[str, Any]:
        """Get signature, docstring, summary, file, line range and route of one
        function or class. Cheap: prefer it to reading source.
        """
        return await context.get_symbol_overview(symbol_id)

    @tool
    async def read_symbol_source(symbol_id: str) -> dict[str, Any]:
        """Read the current source of one function or class."""
        return await context.read_symbol_source(symbol_id)

    @tool
    async def read_file(path: str) -> str:
        """Read a whole file. The path is relative to the repository root.
        Required before replacing an existing file with write_file.
        """
        return await context.read_file(path) or "(empty file)"

    @tool
    async def write_file(path: str, content: str) -> str:
        """Create a Python file, or replace an existing one. `content` is the
        complete new content of the file, not a fragment or a diff. Existing
        test files cannot be changed.
        """
        return f"Wrote {await context.write_file(path, content)}"

    @tool(RUN_TESTS)
    async def run_tests() -> dict[str, Any]:
        """Run the whole test suite, including your new test file, and then your
        new tests without your fix, where they must fail. The number of runs is
        limited, so write the fix and the regression test first.
        """
        results = await context.run_tests()
        return {
            **results.model_dump(exclude={"duration_ms", "exit_code", "timed_out"}),
            "runs_left": MAX_ATTEMPTS - context.attempts,
        }

    return [get_symbol_overview, read_symbol_source, read_file, write_file, run_tests]
