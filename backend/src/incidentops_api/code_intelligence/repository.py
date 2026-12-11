"""Discovery of a repository's source files for code analysis. Read-only."""

from dataclasses import dataclass
from pathlib import Path

import pathspec

DEFAULT_IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    "dist",
    "build",
    "coverage",
    ".next",
    ".nuxt",
    "target",
}

DEFAULT_SOURCE_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
    ".cpp",
    ".cc",
    ".c",
    ".h",
    ".hpp",
    ".cs",
    ".rb",
    ".php",
    ".swift",
    ".kt",
    ".kts",
    ".scala",
    ".vue",
    ".svelte",
}


@dataclass(frozen=True)
class RepositoryFile:
    """A source file found by the scanner. ``path`` is repository-relative POSIX,
    the file identity used throughout code intelligence and the graph.
    """

    path: str
    absolute_path: Path
    extension: str
    size_bytes: int


class RepositoryScanner:
    """Lists the source files of a repository checkout.

    Skips symlinks, files inside a directory named in ``ignored_dirs`` (at any
    depth), files matched by the root ``.gitignore`` (nested ``.gitignore``
    files are not read), other extensions, and files larger than
    ``max_file_size_bytes``. Never writes to the repository.

    Raises:
        NotADirectoryError: On construction, when the path is not a directory.
    """

    def __init__(
        self,
        repository_path: str | Path,
        ignored_dirs: set[str] | None = None,
        source_extensions: set[str] | None = None,
        max_file_size_bytes: int = 1_000_000,
    ) -> None:
        self.repository_path = Path(repository_path).resolve()
        self.ignored_dirs = (
            DEFAULT_IGNORED_DIRS if ignored_dirs is None else ignored_dirs
        )
        self.source_extensions = (
            DEFAULT_SOURCE_EXTENSIONS
            if source_extensions is None
            else source_extensions
        )
        self.max_file_size_bytes = max_file_size_bytes

        if not self.repository_path.is_dir():
            raise NotADirectoryError(
                f"Repository directory not found: {self.repository_path}"
            )

        gitignore = self.repository_path / ".gitignore"

        if gitignore.is_file():
            patterns = gitignore.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
            self.ignore_spec = pathspec.PathSpec.from_lines(
                "gitwildmatch",
                patterns,
            )
        else:
            self.ignore_spec = pathspec.PathSpec.from_lines(
                "gitwildmatch",
                [],
            )

    def scan(self) -> list[RepositoryFile]:
        """Return the discovered files sorted by path, so analysis is deterministic.

        Files whose size cannot be read are skipped.
        """
        discovered_files = []

        for file_path in self.repository_path.rglob("*"):
            if file_path.is_symlink() or not file_path.is_file():
                continue

            relative_path = file_path.relative_to(self.repository_path)
            relative_posix = relative_path.as_posix()

            if any(part in self.ignored_dirs for part in relative_path.parts[:-1]):
                continue

            if self.ignore_spec.match_file(relative_posix):
                continue

            if file_path.suffix.lower() not in self.source_extensions:
                continue

            try:
                size_bytes = file_path.stat().st_size
            except OSError:
                continue

            if size_bytes > self.max_file_size_bytes:
                continue

            discovered_files.append(
                RepositoryFile(
                    path=relative_posix,
                    absolute_path=file_path,
                    extension=file_path.suffix.lower(),
                    size_bytes=size_bytes,
                )
            )

        return sorted(discovered_files, key=lambda item: item.path)
