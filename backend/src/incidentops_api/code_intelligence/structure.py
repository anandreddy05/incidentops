from dataclasses import dataclass, field


@dataclass(frozen=True)
class PythonSourceRoot:
    path: str
    confidence: float
    reason: str


@dataclass(frozen=True)
class PythonPackage:
    name: str
    directory: str
    is_namespace: bool = False


@dataclass(frozen=True)
class PythonModuleFile:
    file_path: str
    module_name: str
    source_root: str


@dataclass
class PythonProjectStructure:
    source_roots: list[PythonSourceRoot] = field(default_factory=list)
    packages: list[PythonPackage] = field(default_factory=list)
    modules: list[PythonModuleFile] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
