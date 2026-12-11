from dataclasses import dataclass, field


@dataclass(frozen=True)
class ImportBinding:
    local_name: str
    imported_name: str
    module_name: str
    target_file: str
    is_module_import: bool = False
    # Line of the import statement. Not part of identity.
    line: int = field(default=0, compare=False)
