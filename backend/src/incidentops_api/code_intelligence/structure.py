"""Data types for a Python project's layout (source roots, packages, modules),
produced by :class:`~.structure_detector.PythonProjectStructureDetector`.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PythonSourceRoot:
    """A directory that module names are relative to (``"."`` is the repository
    root), with the detector's confidence and reasoning.
    """

    path: str
    confidence: float
    reason: str


@dataclass(frozen=True)
class PythonPackage:
    """A directory containing ``__init__.py``.

    ``name`` is its dotted path from the repository root, not from a source
    root. Namespace packages are not detected, so ``is_namespace`` is always
    ``False``.
    """

    name: str
    directory: str
    is_namespace: bool = False


@dataclass(frozen=True)
class PythonModuleFile:
    """A Python file and its dotted module name under its source root."""

    file_path: str
    module_name: str
    source_root: str


@dataclass
class PythonProjectStructure:
    """Detected layout of a repository, plus warnings about what the detector could
    not decide (missing or ambiguous source roots, files outside packages).
    """

    source_roots: list[PythonSourceRoot] = field(default_factory=list)
    packages: list[PythonPackage] = field(default_factory=list)
    modules: list[PythonModuleFile] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
