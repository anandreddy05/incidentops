"""Index of the repository's Python modules, by dotted name and by file."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class PythonModule:
    """A Python module. ``is_package`` marks an ``__init__.py``, whose module name
    is its package's.
    """

    name: str
    file_path: str
    is_package: bool = False


@dataclass
class ModuleIndex:
    """Lookup of modules by name and by repository-relative file path.

    Two files can claim the same module name (for example, the same package
    under two source roots). Such names are ambiguous: :meth:`find_by_name`
    returns ``None`` for them rather than guessing, and :meth:`find_all_by_name`
    lists every claimant.
    """

    modules: dict[str, PythonModule] = field(default_factory=dict)
    modules_by_file: dict[str, PythonModule] = field(default_factory=dict)
    duplicate_modules: dict[str, list[PythonModule]] = field(default_factory=dict)

    def add_module(self, module: PythonModule) -> None:
        """Register a module. If its name is taken, it is recorded as a duplicate and
        the first module stays in ``modules``.
        """
        existing = self.modules.get(module.name)

        if existing is None:
            self.modules[module.name] = module
        else:
            duplicates = self.duplicate_modules.setdefault(
                module.name,
                [existing],
            )
            duplicates.append(module)

        self.modules_by_file[module.file_path] = module

    def find_by_name(self, name: str) -> PythonModule | None:
        """The module with this name, or ``None`` if absent or ambiguous."""
        if self.is_ambiguous(name):
            return None

        return self.modules.get(name)

    def find_all_by_name(self, name: str) -> list[PythonModule]:
        """Every module claiming this name; more than one if it is ambiguous."""
        if name in self.duplicate_modules:
            return list(self.duplicate_modules[name])

        module = self.modules.get(name)
        return [module] if module is not None else []

    def find_by_file(self, file_path: str) -> PythonModule | None:
        """The module defined by a repository-relative file, if any."""
        return self.modules_by_file.get(file_path)

    def is_ambiguous(self, name: str) -> bool:
        """Whether more than one file claims this module name."""
        return name in self.duplicate_modules


class ModuleIndexer:
    """Builds a :class:`ModuleIndex` from file paths and source roots."""

    def build_index(
        self,
        repository_path: str | Path,
        source_files: list[str | Path],
        source_root: str | Path | None = None,
        source_roots: list[str | Path] | None = None,
    ) -> ModuleIndex:
        """Index the ``.py`` files among ``source_files`` by module name.

        Names are relative to the source root containing the file. Files under no
        root or under more than one (nested roots) are left out, as is a root-level
        ``__init__.py``, which has no module name. With no roots given, the
        repository root is the only root.

        Args:
            repository_path: Repository checkout; relative paths are resolved
                against it.
            source_files: Files to index, absolute or repository-relative.
            source_root: A single source root. Exclusive with ``source_roots``.
            source_roots: Several source roots.

        Raises:
            ValueError: Both root arguments are given, or a root is outside the
                repository or is not a directory.
        """
        repository_path = Path(repository_path).resolve()

        if source_roots is not None and source_root is not None:
            raise ValueError("Provide either source_root or source_roots, not both.")

        if source_roots is not None:
            roots = source_roots
        elif source_root is not None:
            roots = [source_root]
        else:
            roots = [repository_path]

        resolved_roots = []

        for root in roots:
            root = Path(root)

            if not root.is_absolute():
                root = repository_path / root

            root = root.resolve()

            try:
                root.relative_to(repository_path)
            except ValueError as exc:
                raise ValueError(
                    f"Source root must be inside the repository: {root}"
                ) from exc

            if not root.is_dir():
                raise ValueError(f"Source root does not exist: {root}")

            if root not in resolved_roots:
                resolved_roots.append(root)

        index = ModuleIndex()

        for source_file in source_files:
            file_path = Path(source_file)

            if not file_path.is_absolute():
                file_path = repository_path / file_path

            file_path = file_path.resolve()

            if file_path.suffix.lower() != ".py":
                continue

            matching_roots = []

            for root in resolved_roots:
                try:
                    relative_path = file_path.relative_to(root)
                    matching_roots.append(relative_path)
                except ValueError:
                    continue

            if len(matching_roots) != 1:
                continue

            relative_path = matching_roots[0]
            module_name, is_package = self._get_module_name(relative_path)

            if not module_name:
                continue

            index.add_module(
                PythonModule(
                    name=module_name,
                    file_path=file_path.relative_to(repository_path).as_posix(),
                    is_package=is_package,
                )
            )

        return index

    @staticmethod
    def _get_module_name(
        relative_path: Path,
    ) -> tuple[str, bool]:
        """Dotted module name of a root-relative path, and whether the file is a
        package ``__init__.py``.
        """
        parts = list(relative_path.with_suffix("").parts)

        is_package = parts[-1] == "__init__"

        if is_package:
            parts.pop()

        return ".".join(parts), is_package
