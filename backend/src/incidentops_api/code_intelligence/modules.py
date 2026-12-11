from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class PythonModule:
    name: str
    file_path: str
    is_package: bool = False


@dataclass
class ModuleIndex:
    modules: dict[str, PythonModule] = field(default_factory=dict)
    modules_by_file: dict[str, PythonModule] = field(default_factory=dict)
    duplicate_modules: dict[str, list[PythonModule]] = field(default_factory=dict)

    def add_module(self, module: PythonModule) -> None:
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
        if self.is_ambiguous(name):
            return None

        return self.modules.get(name)

    def find_all_by_name(self, name: str) -> list[PythonModule]:
        if name in self.duplicate_modules:
            return list(self.duplicate_modules[name])

        module = self.modules.get(name)
        return [module] if module is not None else []

    def find_by_file(self, file_path: str) -> PythonModule | None:
        return self.modules_by_file.get(file_path)

    def is_ambiguous(self, name: str) -> bool:
        return name in self.duplicate_modules


class ModuleIndexer:
    def build_index(
        self,
        repository_path: str | Path,
        source_files: list[str | Path],
        source_root: str | Path | None = None,
        source_roots: list[str | Path] | None = None,
    ) -> ModuleIndex:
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
        parts = list(relative_path.with_suffix("").parts)

        is_package = parts[-1] == "__init__"

        if is_package:
            parts.pop()

        return ".".join(parts), is_package
