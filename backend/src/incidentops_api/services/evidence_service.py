"""Case-insensitive text search over the target repository's Python files.

Behind the investigation agent's ``grep_repository`` tool, the fallback when the
knowledge graph does not help. Read-only.
"""

from incidentops_api.core.config import get_settings

ALLOWED_SUFFIXES = {".py"}
IGNORED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
}


def search_source_code(
    query: str,
    max_results: int = 10,
) -> list[dict]:
    """Search configured repository source files for a text query.

    Matches the trimmed ``query`` as a case-insensitive substring of single
    lines in ``.py`` files under ``EVIDENCE_REPO_PATH``. Skips files under
    :data:`IGNORED_DIRS`, files whose resolved path leaves the repository
    (symlinks) and unreadable files; bytes that are not UTF-8 are dropped.

    Returns:
        Up to ``max_results`` dicts ``{file, line, snippet}``: ``file`` is
        repository-relative POSIX, ``line`` 1-based and ``snippet`` the
        stripped line, cut to 300 characters. Files are visited in file-system
        order, not sorted. Empty when the path is unset or not a directory, or
        the query is blank.
    """

    settings = get_settings()
    repo_path = settings.evidence_repo_path

    if repo_path is None:
        return []

    repo_path = repo_path.resolve()

    if not repo_path.is_dir():
        return []

    normalized_query = query.strip().lower()

    if not normalized_query:
        return []

    results = []

    for file_path in repo_path.rglob("*"):
        if not file_path.is_file():
            continue

        if file_path.suffix.lower() not in ALLOWED_SUFFIXES:
            continue

        if any(part in IGNORED_DIRS for part in file_path.parts):
            continue

        try:
            resolved_path = file_path.resolve()
            resolved_path.relative_to(repo_path)
        except (OSError, ValueError):
            continue

        try:
            lines = file_path.read_text(
                encoding="utf-8",
                errors="ignore",
            ).splitlines()
        except OSError:
            continue

        for line_number, line in enumerate(lines, start=1):
            if normalized_query in line.lower():
                results.append(
                    {
                        "file": file_path.relative_to(repo_path).as_posix(),
                        "line": line_number,
                        "snippet": line.strip()[:300],
                    }
                )

                if len(results) >= max_results:
                    return results

    return results
