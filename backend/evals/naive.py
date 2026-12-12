"""The naive baseline: the same agent without the knowledge graph.

It finds code with text search and reads whole files. Everything else is the
same as for the real agent: the incident's events, the metrics, the rules and
categories of the prompt, the report and the token budget. So the difference
between the scorecards is the effect of the graph.
"""

from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, tool

from incidentops_api.agents.investigation_agent import PROMPT_INTRO, PROMPT_RULES
from incidentops_api.core.config import get_settings
from incidentops_api.services.investigation_context import InvestigationContext
from incidentops_api.tools.investigation_tools import build_investigation_tools

SHARED_TOOLS = ("get_incident_events", "query_metrics")

NAIVE_STEPS = """
How to investigate:
1. Call get_incident_events.
2. Decide from the exception type and message whether the code is a suspect.
   An error from a dependency (connection refused or reset, timeout, name
   resolution, out of memory or disk) or about a setting (authentication
   failed, unknown database, missing table or variable) points outside the
   code: call query_metrics, and do not search the code for a defect. An error
   such as AttributeError, KeyError or TypeError points to the code: go on
   with step 3, metrics are not needed. Without an exception, or if the type
   does not settle it, call query_metrics too.
3. The innermost frame is where the exception was raised. The defect may be
   there, in a caller that passed bad data, or in a function it calls. Use
   grep_repository to find callers and definitions.
4. Call read_file for the files you suspect. Read the code before you blame it.
5. Without stack frames, use grep_repository with words from the route and the
   message.
6. Stop as soon as the evidence explains the incident. Then reply with a short
   conclusion and no tool call.
""".strip()

NAIVE_PROMPT = f"{PROMPT_INTRO}\n\n{NAIVE_STEPS}\n\n{PROMPT_RULES}"


def read_repository_file(file: str) -> dict[str, Any]:
    """A whole file of the target repository, with line numbers.

    Raises:
        LookupError: There is no such file in the repository. The message does
            not contain the path on disk.
    """
    root = get_settings().evidence_repo_path
    if root is None:
        raise LookupError("No repository is configured")
    root = Path(root).resolve()
    path = (root / file).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise LookupError(f"No such file in the repository: {file}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {
        "file": path.relative_to(root).as_posix(),
        "source": "\n".join(f"{i}: {line}" for i, line in enumerate(lines, start=1)),
    }


def build_naive_tools(context: InvestigationContext) -> list[BaseTool]:
    """The baseline's tools: events and metrics, text search, whole files."""

    @tool
    async def grep_repository(query: str) -> list[dict[str, Any]] | str:
        """Find lines in the repository's Python files that contain an exact
        text (case-insensitive).
        """
        return await context.grep_repository(query) or "No results"

    @tool
    async def read_file(file: str) -> dict[str, Any]:
        """Read a whole file of the repository, with line numbers. The path is
        relative to the repository, as in the stack frames and in the results
        of grep_repository.
        """
        return read_repository_file(file)

    shared = [
        item for item in build_investigation_tools(context) if item.name in SHARED_TOOLS
    ]
    return [*shared, grep_repository, read_file]
