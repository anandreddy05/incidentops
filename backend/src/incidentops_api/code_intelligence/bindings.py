from dataclasses import dataclass


@dataclass(frozen=True)
class ImportBinding:
    local_name: str
    imported_name: str
    module_name: str
    target_file: str
    is_module_import: bool = False
