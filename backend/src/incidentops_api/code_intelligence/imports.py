"""Resolution of parsed import statements to repository modules and files."""

from incidentops_api.code_intelligence.bindings import ImportBinding
from incidentops_api.code_intelligence.modules import ModuleIndex
from incidentops_api.code_intelligence.parser import ImportEntity


class ImportResolver:
    """Turns parsed :class:`ImportEntity` records into :class:`ImportBinding` records.

    Only imports that land in a repository module produce bindings. Imports of
    the standard library or third-party packages, star imports and ambiguous
    module names produce none; call resolution then treats those names as
    external or unknown.
    """

    def build_bindings(
        self,
        imports_by_file: dict[str, list[ImportEntity]],
        module_index: ModuleIndex,
    ) -> dict[str, list[ImportBinding]]:
        """The bindings each file's imports create, keyed by repository-relative path.

        - ``import a.b`` or ``import a.b as x``: a module binding with local name
          ``a`` (or ``x``), if ``a.b`` is a repository module.
        - ``from m import name``: a module binding when ``m.name`` is itself a
          module, otherwise a symbol binding to ``m``'s file. Whether ``m`` really
          defines ``name`` is checked later, during call resolution.
        - Relative imports are resolved against the importing file's module; a file
          without a module name cannot resolve them.
        """
        bindings_by_file: dict[str, list[ImportBinding]] = {}

        for file_path, imports in imports_by_file.items():
            bindings: list[ImportBinding] = []

            current_module = module_index.find_by_file(file_path)

            for import_entity in imports:
                # Case 1: Ordinary module imports.
                # Example: import app.services.orders as orders
                if not import_entity.module:
                    for imported in import_entity.imported_names:
                        module_name = imported.name

                        target_module = module_index.find_by_name(module_name)

                        if target_module is None:
                            continue

                        local_name = imported.alias or module_name.split(".")[0]

                        bindings.append(
                            ImportBinding(
                                local_name=local_name,
                                imported_name=module_name,
                                module_name=target_module.name,
                                target_file=target_module.file_path,
                                is_module_import=True,
                                line=import_entity.start_line,
                            )
                        )

                    continue

                # Case 2: From-import statements.
                module_name = import_entity.module

                if import_entity.is_relative:
                    if current_module is None:
                        continue

                    module_name = self.resolve_relative_module(
                        current_module=current_module.name,
                        relative_module=module_name,
                        is_package=current_module.is_package,
                    )

                if module_name is None:
                    continue

                target_module = module_index.find_by_name(module_name)

                for imported in import_entity.imported_names:
                    if imported.name == "*":
                        continue

                    # `from pkg import submodule` binds a module, not a symbol.
                    submodule = module_index.find_by_name(
                        f"{module_name}.{imported.name}"
                    )

                    if submodule is not None:
                        bindings.append(
                            ImportBinding(
                                local_name=imported.alias or imported.name,
                                imported_name=submodule.name,
                                module_name=submodule.name,
                                target_file=submodule.file_path,
                                is_module_import=True,
                                line=import_entity.start_line,
                            )
                        )
                        continue

                    if target_module is None:
                        continue

                    bindings.append(
                        ImportBinding(
                            local_name=imported.alias or imported.name,
                            imported_name=imported.name,
                            module_name=target_module.name,
                            target_file=target_module.file_path,
                            line=import_entity.start_line,
                        )
                    )

            bindings_by_file[file_path] = bindings

        return bindings_by_file

    @staticmethod
    def resolve_relative_module(
        current_module: str,
        relative_module: str,
        is_package: bool = False,
    ) -> str | None:
        """Absolute module name for a possibly relative one: ``..models`` imported in
        ``app.services.orders`` gives ``app.models``.

        Args:
            current_module: Module containing the import.
            relative_module: Module text of the import, with its leading dots.
            is_package: Whether ``current_module`` is a package ``__init__``, for
                which a single dot means the package itself.

        Returns:
            The absolute name, or ``None`` when the dots climb above the top-level
            package. Absolute names are returned unchanged.
        """
        if not relative_module.startswith("."):
            return relative_module

        level = len(relative_module) - len(relative_module.lstrip("."))
        imported_module = relative_module[level:]

        package_parts = (
            current_module.split(".") if is_package else current_module.split(".")[:-1]
        )

        levels_up = level - 1

        if levels_up >= len(package_parts):
            return None

        if levels_up:
            package_parts = package_parts[:-levels_up]

        if imported_module:
            package_parts.extend(imported_module.split("."))

        return ".".join(package_parts)
