from dataclasses import dataclass, field
from pathlib import Path

from incidentops_api.code_intelligence.modules import (
    ModuleIndex,
    ModuleIndexer,
)
from incidentops_api.code_intelligence.parser import (
    ParseResult,
    PythonParser,
)
from incidentops_api.code_intelligence.repository import (
    RepositoryFile,
    RepositoryScanner,
)
from incidentops_api.code_intelligence.structure import (
    PythonProjectStructure,
)
from incidentops_api.code_intelligence.structure_detector import (
    PythonProjectStructureDetector,
)
from incidentops_api.code_intelligence.symbols import (
    SymbolIndex,
    SymbolResolver,
)


@dataclass
class RepositoryAnalysis:
    repository_path: str
    files: list[RepositoryFile] = field(default_factory=list)
    parse_results: list[ParseResult] = field(default_factory=list)
    project_structure: PythonProjectStructure = field(
        default_factory=PythonProjectStructure
    )
    module_index: ModuleIndex | None = None
    symbol_index: SymbolIndex | None = None

    @property
    def total_files(self) -> int:
        return len(self.files)

    @property
    def parsed_files(self) -> int:
        return len(self.parse_results)

    @property
    def files_with_errors(self) -> list[str]:
        return [result.file_path for result in self.parse_results if result.has_errors]


class RepositoryAnalyzer:
    def __init__(self) -> None:
        self.parser = PythonParser()
        self.module_indexer = ModuleIndexer()
        self.structure_detector = PythonProjectStructureDetector()
        self.symbol_resolver = SymbolResolver()

    def analyze(
        self,
        repository_path: str | Path,
        source_root: str | Path | None = None,
    ) -> RepositoryAnalysis:
        repository_path = Path(repository_path).resolve()

        scanner = RepositoryScanner(repository_path)
        files = scanner.scan()

        python_files = [file for file in files if file.extension == ".py"]

        # Every path in the analysis is repository-relative POSIX
        # (`backend/src/app/main.py`), the same identity the module index
        # and import bindings use. Absolute paths would never match them.
        parse_results = [
            self.parser.parse_source(
                source_bytes=file.absolute_path.read_bytes(),
                file_path=file.path,
            )
            for file in python_files
        ]

        project_structure = self.structure_detector.detect(
            repository_path=repository_path,
            source_files=[file.path for file in python_files],
        )

        # A manually supplied source root overrides automatic detection.
        if source_root is not None:
            source_root_path = Path(source_root)

            if source_root_path.is_absolute():
                try:
                    source_root_path = source_root_path.relative_to(repository_path)
                except ValueError as exc:
                    raise ValueError(
                        "Source root must be inside the repository."
                    ) from exc

            source_root_path = source_root_path.as_posix()

            project_structure.source_roots = [
                root
                for root in project_structure.source_roots
                if root.path == source_root_path
            ]

            if not project_structure.source_roots:
                from incidentops_api.code_intelligence.structure import (
                    PythonSourceRoot,
                )

                project_structure.source_roots = [
                    PythonSourceRoot(
                        path=source_root_path,
                        confidence=1.0,
                        reason="Manually configured source root.",
                    )
                ]

        # Without detected packages (a flat repository of scripts), index
        # modules relative to the repository root so symbols still get
        # module-qualified IDs. The detected structure is left as it is.
        module_roots = [root.path for root in project_structure.source_roots] or ["."]

        module_index = self.module_indexer.build_index(
            repository_path=repository_path,
            source_files=[file.path for file in python_files],
            source_roots=module_roots,
        )

        symbol_index = self.symbol_resolver.build_index(
            parse_results=parse_results,
            module_index=module_index,
        )

        return RepositoryAnalysis(
            repository_path=str(repository_path),
            files=files,
            parse_results=parse_results,
            project_structure=project_structure,
            module_index=module_index,
            symbol_index=symbol_index,
        )
