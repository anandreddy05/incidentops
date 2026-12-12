"""The investigation agent's tools: thin wrappers over
:class:`~incidentops_api.services.investigation_context.InvestigationContext`,
which enforces scope and size limits. All read-only.

A tool's docstring is the description the LLM sees, so it is written for the
model. No tool takes an incident ID: the context is bound to one incident, so
the agent cannot read another one.
"""

from typing import Any, Literal

from langchain_core.tools import BaseTool, tool

from incidentops_api.services.investigation_context import InvestigationContext


def build_investigation_tools(context: InvestigationContext) -> list[BaseTool]:
    """The tools of one investigation, bound to its context."""

    @tool
    async def get_incident_events() -> list[dict[str, Any]]:
        """Get the telemetry events of this incident, newest first: route,
        status code, exception type and message, and the stack frames that
        point into the repository (the last frame is where the exception was
        raised). Identical events are merged, with a count.
        """
        return await context.get_events()

    @tool
    async def find_symbols_for_frames() -> list[dict[str, Any]]:
        """Map the stack frames of this incident to the functions that contain
        them, with signature, docstring and summary. The innermost frame comes
        first. Start here when the incident has an exception.
        """
        return await context.find_symbols_for_frames()

    @tool
    async def search_symbols(query: str) -> list[dict[str, Any]]:
        """Search functions, classes and files by words in their name,
        docstring or summary. Use it when there are no stack frames, or to find
        code by topic, for example "checkout order total".
        """
        return await context.search_symbols(query)

    @tool
    async def get_symbol_overview(symbol_id: str) -> dict[str, Any]:
        """Get signature, docstring, summary, file, line range and route of one
        symbol. Cheap: prefer it to reading source.
        """
        return await context.get_symbol_overview(symbol_id)

    @tool
    async def get_neighbors(
        symbol_id: str,
        direction: Literal["callers", "callees", "imports", "imported_by"],
        depth: int = 1,
    ) -> list[dict[str, Any]]:
        """Get overviews of the functions that call a symbol (callers) or that
        it calls (callees), up to depth 1 or 2, or of the files its file
        imports or is imported by. `lines` are the call-site lines. Calls on
        objects are not resolved, so an empty result does not prove that there
        are no callers.
        """
        return await context.get_neighbors(symbol_id, direction, depth)

    @tool
    async def read_symbol_source(symbol_id: str) -> dict[str, Any]:
        """Read the full source of one function or class, with line numbers.
        Expensive: read only the few symbols you suspect.
        """
        return await context.read_symbol_source(symbol_id)

    @tool
    async def grep_repository(query: str) -> list[dict[str, Any]]:
        """Find lines in the repository's Python files that contain an exact
        text (case-insensitive). Fallback for when the other tools do not find
        the code, for example for a constant, a setting or an error message.
        """
        return await context.grep_repository(query)

    return [
        get_incident_events,
        find_symbols_for_frames,
        search_symbols,
        get_symbol_overview,
        get_neighbors,
        read_symbol_source,
        grep_repository,
    ]
