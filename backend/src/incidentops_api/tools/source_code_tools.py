from langchain_core.tools import tool

from incidentops_api.services.evidence_service import search_source_code


@tool
def search_repository(query: str) -> list[dict]:
    """Search the configured application repository for Python source-code
    lines relevant to an incident. Returns file paths, line numbers, and
    matching code snippets. Use specific error messages, function names,
    route names, or identifiers when searching.
    """
    return search_source_code(
        query=query,
        max_results=10,
    )

