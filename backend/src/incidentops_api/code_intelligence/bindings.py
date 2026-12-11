"""Import bindings: what a name imported in one file refers to in another."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ImportBinding:
    """A name bound by an import statement, resolved to a repository file.

    For ``from app.models import Order as O``: ``local_name`` is ``O``,
    ``imported_name`` ``Order``, ``module_name`` ``app.models`` and
    ``target_file`` that module's file. For a module binding
    (``is_module_import``), ``imported_name`` is the module's dotted name and
    calls through the binding are looked up in ``target_file``.
    """

    local_name: str
    imported_name: str
    module_name: str
    target_file: str
    is_module_import: bool = False
    # Line of the import statement. Not part of identity.
    line: int = field(default=0, compare=False)
