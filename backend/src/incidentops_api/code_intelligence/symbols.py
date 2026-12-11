from dataclasses import dataclass, field

from incidentops_api.code_intelligence.bindings import ImportBinding
from incidentops_api.code_intelligence.imports import ImportResolver
from incidentops_api.code_intelligence.modules import ModuleIndex
from incidentops_api.code_intelligence.parser import (
    CodeEntity,
    FunctionCall,
    ImportEntity,
    ParseResult,
)


@dataclass(frozen=True)
class Symbol:
    name: str
    qualified_name: str
    entity_type: str
    file_path: str
    start_line: int
    end_line: int
    parent: str | None = None


@dataclass
class ResolvedCall:
    caller: str | None
    callee: str
    file_path: str
    line: int
    column: int
    resolved_symbol: Symbol | None = None

    @property
    def is_resolved(self) -> bool:
        return self.resolved_symbol is not None


@dataclass
class SymbolIndex:
    symbols: dict[str, list[Symbol]] = field(default_factory=dict)
    symbols_by_file: dict[str, list[Symbol]] = field(default_factory=dict)

    # Original imports extracted by Tree-sitter.
    imports_by_file: dict[str, list[ImportEntity]] = field(default_factory=dict)

    # Imports resolved to modules and files.
    import_bindings_by_file: dict[str, list[ImportBinding]] = field(
        default_factory=dict
    )

    resolved_calls: list[ResolvedCall] = field(default_factory=list)

    def add_symbol(self, symbol: Symbol) -> None:
        self.symbols.setdefault(symbol.name, []).append(symbol)
        self.symbols_by_file.setdefault(symbol.file_path, []).append(symbol)

    def find_by_name(self, name: str) -> list[Symbol]:
        return self.symbols.get(name, [])

    def find_by_file(self, file_path: str) -> list[Symbol]:
        return self.symbols_by_file.get(file_path, [])


class SymbolResolver:
    def __init__(self) -> None:
        self.import_resolver = ImportResolver()

    def build_index(
        self,
        parse_results: list[ParseResult],
        module_index: ModuleIndex | None = None,
    ) -> SymbolIndex:
        index = SymbolIndex()

        # Step 1: Register all declarations.
        for result in parse_results:
            for entity in result.entities:
                symbol = self._create_symbol(entity)
                index.add_symbol(symbol)

            index.imports_by_file[result.file_path] = result.imports

        # Step 2: Resolve imports to module and file bindings.
        if module_index is not None:
            index.import_bindings_by_file = self.import_resolver.build_bindings(
                imports_by_file=index.imports_by_file,
                module_index=module_index,
            )

        # Step 3: Resolve calls after declarations and imports
        # have been registered.
        for result in parse_results:
            for call in result.calls:
                resolved = self._resolve_call(
                    call=call,
                    index=index,
                )
                index.resolved_calls.append(resolved)

        return index

    def _create_symbol(
        self,
        entity: CodeEntity,
    ) -> Symbol:
        qualified_name = (
            f"{entity.parent}.{entity.name}" if entity.parent else entity.name
        )

        return Symbol(
            name=entity.name,
            qualified_name=qualified_name,
            entity_type=entity.entity_type,
            file_path=entity.file_path,
            start_line=entity.start_line,
            end_line=entity.end_line,
            parent=entity.parent,
        )

    def _resolve_instance_method(
        self,
        call: FunctionCall,
        index: SymbolIndex,
    ) -> Symbol | None:
        if not call.caller or not call.callee.startswith("self."):
            return None

        caller_candidates = [
            symbol
            for symbol in index.find_by_file(call.file_path)
            if symbol.qualified_name == call.caller and symbol.entity_type == "method"
        ]

        if len(caller_candidates) != 1:
            return None

        caller_symbol = caller_candidates[0]

        if not caller_symbol.parent:
            return None

        method_name = call.callee.removeprefix("self.")

        candidates = [
            symbol
            for symbol in index.find_by_name(method_name)
            if symbol.file_path == call.file_path
            and symbol.entity_type == "method"
            and symbol.parent == caller_symbol.parent
        ]

        return candidates[0] if len(candidates) == 1 else None

    def _resolve_class_method(
        self,
        call: FunctionCall,
        index: SymbolIndex,
    ) -> Symbol | None:
        if "." not in call.callee:
            return None

        class_path, method_name = call.callee.rsplit(".", 1)

        # Find classes in the current file whose qualified name
        # matches the class path.
        class_candidates = [
            symbol
            for symbol in index.find_by_file(call.file_path)
            if symbol.entity_type == "class" and symbol.qualified_name == class_path
        ]

        # If called from inside a class, also allow a class name
        # relative to the caller's enclosing class.
        if call.caller:
            caller_candidates = [
                symbol
                for symbol in index.find_by_file(call.file_path)
                if symbol.qualified_name == call.caller
            ]

            if len(caller_candidates) == 1:
                caller = caller_candidates[0]

                if caller.entity_type == "method" and caller.parent:
                    relative_class_path = f"{caller.parent}.{class_path}"

                    relative_candidates = [
                        symbol
                        for symbol in index.find_by_file(call.file_path)
                        if symbol.entity_type == "class"
                        and symbol.qualified_name == relative_class_path
                    ]

                    class_candidates.extend(relative_candidates)

        # Deduplicate candidates while preserving ambiguity.
        class_candidates = list(dict.fromkeys(class_candidates))

        if len(class_candidates) != 1:
            return None

        target_class = class_candidates[0]

        methods = [
            symbol
            for symbol in index.find_by_file(call.file_path)
            if symbol.entity_type == "method"
            and symbol.name == method_name
            and symbol.parent == target_class.qualified_name
        ]

        return methods[0] if len(methods) == 1 else None

    def _resolve_lexical_function(
        self,
        call: FunctionCall,
        index: SymbolIndex,
    ) -> Symbol | None:
        """Resolve a bare-name call to a function in the same file.

        Follows Python's lexical scoping: search the caller's own scope,
        then each enclosing function scope outward, then module level.
        Class bodies are not enclosing scopes for the functions inside
        them, so they are skipped. The nearest scope that defines the
        name wins; more than one match in that scope is ambiguous.
        """
        file_symbols = index.find_by_file(call.file_path)
        class_scopes = {
            symbol.qualified_name
            for symbol in file_symbols
            if symbol.entity_type == "class"
        }
        functions = [
            symbol
            for symbol in index.find_by_name(call.callee)
            if symbol.file_path == call.file_path and symbol.entity_type == "function"
        ]

        scopes: list[str | None] = []
        scope = call.caller
        while scope:
            if scope not in class_scopes:
                scopes.append(scope)
            scope = scope.rpartition(".")[0]
        scopes.append(None)

        for scope in scopes:
            candidates = [symbol for symbol in functions if symbol.parent == scope]
            if candidates:
                return candidates[0] if len(candidates) == 1 else None

        return None

    def _resolve_call(
        self,
        call: FunctionCall,
        index: SymbolIndex,
    ) -> ResolvedCall:
        resolved_symbol = None

        # Case 0: Instance method calls.
        if call.callee.startswith("self."):
            resolved_symbol = self._resolve_instance_method(
                call=call,
                index=index,
            )

            return ResolvedCall(
                caller=call.caller,
                callee=call.callee,
                file_path=call.file_path,
                line=call.line,
                column=call.column,
                resolved_symbol=resolved_symbol,
            )

        # Case 0.5: Class-qualified method calls.
        if "." in call.callee:
            resolved_symbol = self._resolve_class_method(
                call=call,
                index=index,
            )

            if resolved_symbol is not None:
                return ResolvedCall(
                    caller=call.caller,
                    callee=call.callee,
                    file_path=call.file_path,
                    line=call.line,
                    column=call.column,
                    resolved_symbol=resolved_symbol,
                )

        import_bindings = index.import_bindings_by_file.get(
            call.file_path,
            [],
        )

        matching_bindings = []

        # Case 1: Module-qualified calls.
        # Examples:
        # orders.create_order()
        # app.services.orders.create_order()
        if "." in call.callee:
            for binding in import_bindings:
                if not binding.is_module_import:
                    continue

                prefix = binding.local_name + "."

                if not call.callee.startswith(prefix):
                    continue

                matching_bindings.append(binding)

            if len(matching_bindings) == 1:
                binding = matching_bindings[0]

                imported_suffix = call.callee.rsplit(".", 1)[-1]

                candidates = [
                    symbol
                    for symbol in index.find_by_name(imported_suffix)
                    if symbol.file_path == binding.target_file
                ]

                if len(candidates) == 1:
                    resolved_symbol = candidates[0]

        # Case 2: Direct or aliased symbol imports.
        # Example: create() -> create_order()
        else:
            matching_bindings = [
                binding
                for binding in import_bindings
                if binding.local_name == call.callee and not binding.is_module_import
            ]

            if len(matching_bindings) == 1:
                binding = matching_bindings[0]

                candidates = [
                    symbol
                    for symbol in index.find_by_name(binding.imported_name)
                    if symbol.file_path == binding.target_file
                ]

                if len(candidates) == 1:
                    resolved_symbol = candidates[0]

        # Case 3: Same-file declaration fallback.
        if not matching_bindings and "." not in call.callee:
            resolved_symbol = self._resolve_lexical_function(call, index)

        return ResolvedCall(
            caller=call.caller,
            callee=call.callee,
            file_path=call.file_path,
            line=call.line,
            column=call.column,
            resolved_symbol=resolved_symbol,
        )
