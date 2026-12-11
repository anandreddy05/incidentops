"""Infers a Python project's source roots, packages and modules from where its
``__init__.py`` files are.
"""

from collections import defaultdict
from pathlib import Path

from incidentops_api.code_intelligence.structure import (
    PythonModuleFile,
    PythonPackage,
    PythonProjectStructure,
    PythonSourceRoot,
)


class PythonProjectStructureDetector:
    """Heuristic layout detection that reports doubts as warnings instead of
    failing. Reads the file system; writes nothing.
    """

    def detect(
        self,
        repository_path: str | Path,
        source_files: list[str | Path],
    ) -> PythonProjectStructure:
        """Detect the layout of ``source_files`` inside ``repository_path``.

        Non-Python files, missing files and paths outside the repository are
        ignored. A source root is the parent directory of a top-level package (a
        package whose ancestors are not packages), so ``backend/src/app/__init__.py``
        makes ``backend/src`` a root.
        """
        repository_path = Path(repository_path).resolve()

        files = [self._resolve_file(repository_path, file) for file in source_files]

        files = [
            file
            for file in files
            if file is not None and file.suffix.lower() == ".py" and file.is_file()
        ]

        structure = PythonProjectStructure()

        package_directories = self._find_package_directories(
            repository_path,
            files,
        )

        structure.packages = self._build_packages(
            repository_path,
            package_directories,
        )

        structure.source_roots = self._infer_source_roots(
            repository_path,
            files,
            package_directories,
            structure.warnings,
        )

        structure.modules = self._build_modules(
            repository_path,
            files,
            structure.source_roots,
            structure.warnings,
        )

        return structure

    @staticmethod
    def _resolve_file(
        repository_path: Path,
        file_path: str | Path,
    ) -> Path | None:
        """Absolute path of ``file_path``, or ``None`` if it is outside the
        repository."""
        file_path = Path(file_path)

        if not file_path.is_absolute():
            file_path = repository_path / file_path

        file_path = file_path.resolve()

        try:
            file_path.relative_to(repository_path)
        except ValueError:
            return None

        return file_path

    @staticmethod
    def _find_package_directories(
        repository_path: Path,
        files: list[Path],
    ) -> set[Path]:
        """Every directory between a file and the repository root (exclusive) that
        contains ``__init__.py``.
        """
        directories = {file.parent for file in files}

        package_directories = set()

        for directory in directories:
            current = directory

            while current != repository_path:
                if (current / "__init__.py").is_file():
                    package_directories.add(current)

                try:
                    current = current.parent
                    current.relative_to(repository_path)
                except ValueError:
                    break

        return package_directories

    @staticmethod
    def _build_packages(
        repository_path: Path,
        package_directories: set[Path],
    ) -> list[PythonPackage]:
        """One :class:`PythonPackage` per package directory, sorted by path."""
        packages = []

        for directory in sorted(package_directories):
            relative = directory.relative_to(repository_path)

            parts = list(relative.parts)

            packages.append(
                PythonPackage(
                    name=".".join(parts),
                    directory=relative.as_posix(),
                    is_namespace=False,
                )
            )

        return packages

    @staticmethod
    def _infer_source_roots(
        repository_path: Path,
        files: list[Path],
        package_directories: set[Path],
        warnings: list[str],
    ) -> list[PythonSourceRoot]:
        """The parents of the top-level packages, each with confidence 0.85.

        Appends warnings for files outside every package, for finding no root and
        for finding more than one.
        """
        top_level_packages = {
            package
            for package in package_directories
            if not any(
                parent in package_directories
                for parent in package.parents
                if parent != repository_path
            )
        }

        packages_by_parent: dict[Path, list[Path]] = defaultdict(list)

        for package in top_level_packages:
            packages_by_parent[package.parent].append(package)

        roots = []

        for parent, packages in sorted(packages_by_parent.items()):
            relative_root = parent.relative_to(repository_path).as_posix()

            roots.append(
                PythonSourceRoot(
                    path=relative_root,
                    confidence=0.85,
                    reason=(
                        f"Detected {len(packages)} top-level package(s) "
                        "under a common directory."
                    ),
                )
            )

        # Handle standalone Python files outside detected packages.
        packaged_files = {
            file
            for package in package_directories
            for file in files
            if package in file.parents
        }

        standalone_files = [file for file in files if file not in packaged_files]

        if standalone_files:
            warnings.append(
                f"{len(standalone_files)} Python file(s) are outside detected "
                "packages and may need manual source-root configuration."
            )

        if not roots:
            warnings.append("No Python source roots could be inferred.")
            return []

        if len(roots) > 1:
            warnings.append(
                "Multiple possible Python source roots were detected. "
                "Review the inferred configuration."
            )

        return roots

    @staticmethod
    def _build_modules(
        repository_path: Path,
        files: list[Path],
        source_roots: list[PythonSourceRoot],
        warnings: list[str],
    ):
        """Module names of the files under exactly one source root.

        Files under no root are skipped silently; files under several roots are
        skipped with a warning. An ``__init__.py`` takes its package's name.
        """
        modules = []

        for file in files:
            matching_roots = []

            for root in source_roots:
                root_path = (
                    repository_path if root.path == "." else repository_path / root.path
                ).resolve()

                try:
                    relative = file.relative_to(root_path)
                except ValueError:
                    continue

                matching_roots.append((root, relative))

            if len(matching_roots) != 1:
                if len(matching_roots) > 1:
                    warnings.append(
                        f"Ambiguous source root for {file.relative_to(repository_path)}"
                    )
                continue

            root, relative = matching_roots[0]

            parts = list(relative.with_suffix("").parts)

            if parts[-1] == "__init__":
                parts.pop()

            if not parts:
                continue

            modules.append(
                PythonModuleFile(
                    file_path=file.relative_to(repository_path).as_posix(),
                    module_name=".".join(parts),
                    source_root=root.path,
                )
            )

        return modules
