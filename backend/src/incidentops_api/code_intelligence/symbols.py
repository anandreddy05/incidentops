"""Symbol table and static call resolution over parsed files.

Resolution is conservative. A call becomes a fact (resolved) only when
exactly one definition matches. Otherwise it records why it stayed
unresolved (a ``REASON_*`` value) and, where useful, candidate symbols as
hints for agents.
"""

from dataclasses import dataclass, field

from incidentops_api.code_intelligence.bindings import ImportBinding
from incidentops_api.code_intelligence.imports import ImportResolver
from incidentops_api.code_intelligence.modules import ModuleIndex
from incidentops_api.code_intelligence.parser import (
    CodeEntity,
    FunctionCall,
    ImportEntity,
    ParseResult,
    RouteInfo,
)

# Why a call stayed unresolved. Unresolved calls are hints for agents,
# never facts: they are not written to the graph as CALLS edges.
REASON_AMBIGUOUS = "ambiguous"
"""More than one definition matches; `candidates` lists them."""

REASON_EXTERNAL = "external_import"
"""The name comes from an import outside the repository (stdlib, packages)."""

REASON_IMPORT_TARGET_MISSING = "import_target_missing"
"""Imported from a repository module that does not define it as a
function or class (re-export, variable, or a name defined elsewhere)."""

REASON_UNKNOWN_RECEIVER = "unknown_receiver"
"""Attribute call on an object whose type is unknown (`obj.method()`);
needs type inference. `candidates` lists repository methods of that name."""

REASON_NO_DEFINITION = "no_definition"
"""No matching definition in scope: a builtin, an inherited method, a
star import, or a dynamic name. `candidates` lists same-named repository
symbols, if any."""


@dataclass(frozen=True)
class Symbol:
    """A definition with a stable identity: the unit the graph and agents address.

    Equality and hashing use naming, kind and location only; the descriptive
    fields (signature, docstring and so on) do not affect identity.
    """

    name: str
    qualified_name: str
    entity_type: str
    file_path: str
    start_line: int
    end_line: int
    parent: str | None = None
    module: str | None = None
    # Source-derived descriptions for tiered reading. Not part of identity.
    signature: str = field(default="", compare=False)
    docstring: str | None = field(default=None, compare=False)
    decorators: tuple[str, ...] = field(default=(), compare=False)
    routes: tuple[RouteInfo, ...] = field(default=(), compare=False)
    source_hash: str = field(default="", compare=False)
    # Definition source (decorators excluded), for LLM summaries. Never
    # written to the graph.
    source_code: str = field(default="", compare=False, repr=False)

    @property
    def id(self) -> str:
        """Canonical symbol ID: `<module>:<qualified_name>`.

        Files outside every source root (tests, scripts) have no module
        name, so their symbols use the repository-relative file path
        instead: `<file_path>:<qualified_name>`.
        """
        return f"{self.module or self.file_path}:{self.qualified_name}"


@dataclass
class ResolvedCall:
    """A parsed call and the outcome of resolving it.

    ``resolved_symbol`` is set only for a unique match. Otherwise
    ``unresolved_reason`` holds a ``REASON_*`` value and ``candidates`` lists the
    ambiguous matches or same-named hints (none for external names).
    ``caller_symbol`` is the enclosing definition when it is unique in its file.
    """

    caller: str | None
    callee: str
    file_path: str
    line: int
    column: int
    resolved_symbol: Symbol | None = None
    caller_symbol: Symbol | None = None
    candidates: list[Symbol] = field(default_factory=list)
    unresolved_reason: str | None = None

    @property
    def is_resolved(self) -> bool:
        """Whether the call resolved to exactly one symbol."""
        return self.resolved_symbol is not None


@dataclass
class SymbolIndex:
    """All symbols of a repository, with its imports and resolved calls.

    Symbols are indexed by simple name, by file and by canonical ID. An ID maps
    to several symbols when a name is defined more than once in one scope.
    """

    symbols: dict[str, list[Symbol]] = field(default_factory=dict)
    symbols_by_file: dict[str, list[Symbol]] = field(default_factory=dict)
    symbols_by_id: dict[str, list[Symbol]] = field(default_factory=dict)

    # Original imports extracted by Tree-sitter.
    imports_by_file: dict[str, list[ImportEntity]] = field(default_factory=dict)

    # Imports resolved to modules and files.
    import_bindings_by_file: dict[str, list[ImportBinding]] = field(
        default_factory=dict
    )

    resolved_calls: list[ResolvedCall] = field(default_factory=list)

    def add_symbol(self, symbol: Symbol) -> None:
        """Register a symbol under its name, its file and its ID."""
        self.symbols.setdefault(symbol.name, []).append(symbol)
        self.symbols_by_file.setdefault(symbol.file_path, []).append(symbol)
        self.symbols_by_id.setdefault(symbol.id, []).append(symbol)

    def find_by_name(self, name: str) -> list[Symbol]:
        """Every symbol with this simple name, in any file."""
        return self.symbols.get(name, [])

    def find_by_file(self, file_path: str) -> list[Symbol]:
        """Symbols defined in a repository-relative file, in parse order."""
        return self.symbols_by_file.get(file_path, [])

    def find_by_id(self, symbol_id: str) -> Symbol | None:
        """Return the symbol with this ID, or None if absent or ambiguous."""
        matches = self.symbols_by_id.get(symbol_id, [])
        return matches[0] if len(matches) == 1 else None

    @property
    def duplicate_ids(self) -> dict[str, list[Symbol]]:
        """IDs defined more than once (for example, conditional definitions)."""
        return {
            symbol_id: symbols
            for symbol_id, symbols in self.symbols_by_id.items()
            if len(symbols) > 1
        }

    def find_in_file(self, file_path: str, qualified_name: str) -> list[Symbol]:
        """Symbols in ``file_path`` with this qualified name; several if it is
        defined more than once.
        """
        return [
            symbol
            for symbol in self.find_by_file(file_path)
            if symbol.qualified_name == qualified_name
        ]


@dataclass
class _Outcome:
    """Result of one resolution rule: matching candidates, and the reason
    to report if there are none."""

    candidates: list[Symbol]
    reason: str = REASON_NO_DEFINITION


class SymbolResolver:
    """Builds a :class:`SymbolIndex` and resolves every call against it."""

    def __init__(self) -> None:
        self.import_resolver = ImportResolver()

    def build_index(
        self,
        parse_results: list[ParseResult],
        module_index: ModuleIndex | None = None,
    ) -> SymbolIndex:
        """Index the definitions in ``parse_results`` and resolve their calls.

        Three passes: register every definition, resolve imports to bindings, then
        resolve calls, so a call can reach a definition in any file whatever the
        order. Without ``module_index``, symbol IDs use file paths and no imports
        resolve.
        """
        index = SymbolIndex()

        # Step 1: Register all declarations.
        for result in parse_results:
            module = (
                module_index.find_by_file(result.file_path)
                if module_index is not None
                else None
            )
            module_name = module.name if module is not None else None

            for entity in result.entities:
                index.add_symbol(self._create_symbol(entity, module_name))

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
                index.resolved_calls.append(self._resolve_call(call, index))

        return index

    @staticmethod
    def _create_symbol(entity: CodeEntity, module: str | None) -> Symbol:
        """Symbol for a parsed entity, qualified by its parent's name."""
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
            module=module,
            signature=entity.signature,
            docstring=entity.docstring,
            decorators=tuple(entity.decorators),
            routes=tuple(entity.routes),
            source_hash=entity.source_hash,
            source_code=entity.source_code,
        )

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def _resolve_call(self, call: FunctionCall, index: SymbolIndex) -> ResolvedCall:
        """Resolve one call and classify the outcome.

        The caller symbol is set only when its qualified name is unique in the
        file. After deduplication, one candidate resolves the call, several make it
        ``ambiguous``, and none keeps the rule's reason plus same-named hints.
        """
        caller_symbol = None
        if call.caller:
            callers = index.find_in_file(call.file_path, call.caller)
            caller_symbol = callers[0] if len(callers) == 1 else None

        outcome = self._find_candidates(call, caller_symbol, index)

        # Deduplicate while preserving order.
        candidates = list(dict.fromkeys(outcome.candidates))
        resolved = candidates[0] if len(candidates) == 1 else None

        if resolved is not None:
            reason = None
            candidates = []
        elif len(candidates) > 1:
            reason = REASON_AMBIGUOUS
        else:
            reason = outcome.reason
            candidates = self._hints(call, index) if reason != REASON_EXTERNAL else []

        return ResolvedCall(
            caller=call.caller,
            callee=call.callee,
            file_path=call.file_path,
            line=call.line,
            column=call.column,
            resolved_symbol=resolved,
            caller_symbol=caller_symbol,
            candidates=candidates,
            unresolved_reason=reason,
        )

    def _find_candidates(
        self,
        call: FunctionCall,
        caller_symbol: Symbol | None,
        index: SymbolIndex,
    ) -> _Outcome:
        """Apply the first resolution rule that fits the shape of the callee."""
        callee = call.callee

        # Rule 1: instance method calls, `self.method()`.
        if callee.startswith("self."):
            return self._instance_method(call, caller_symbol, index)

        if "." in callee:
            # Rule 2: class-qualified calls within the file, `Class.method()`.
            outcome = self._class_method(call, caller_symbol, index)
            if outcome is not None:
                return outcome

            # Rule 3: calls through an import, `module.func()` or
            # `ImportedClass.method()`.
            return self._imported_attribute(call, index)

        # Rule 4: bare names bound by `from module import name`.
        outcome = self._imported_name(call, index)
        if outcome is not None:
            return outcome

        # Rule 5: bare names defined in the same file (lexical scoping).
        lexical = self._lexical_definition(call, index)
        if lexical:
            return _Outcome(lexical)

        if self._is_external_name(call.file_path, callee, index):
            return _Outcome([], REASON_EXTERNAL)

        return _Outcome([], REASON_NO_DEFINITION)

    # ------------------------------------------------------------------
    # Rules
    # ------------------------------------------------------------------

    @staticmethod
    def _instance_method(
        call: FunctionCall,
        caller_symbol: Symbol | None,
        index: SymbolIndex,
    ) -> _Outcome:
        """``self.method()`` inside a method: the method of that name on the caller's
        class, in the same file. Inherited methods are not followed, and
        ``self.attr.method()`` has an unknown receiver.
        """
        method_name = call.callee.removeprefix("self.")

        # `self.repo.save()`: the attribute's type is unknown.
        if "." in method_name:
            return _Outcome([], REASON_UNKNOWN_RECEIVER)

        if (
            caller_symbol is None
            or caller_symbol.entity_type != "method"
            or not caller_symbol.parent
        ):
            return _Outcome([], REASON_NO_DEFINITION)

        return _Outcome(
            index.find_in_file(call.file_path, f"{caller_symbol.parent}.{method_name}")
        )

    @staticmethod
    def _class_method(
        call: FunctionCall,
        caller_symbol: Symbol | None,
        index: SymbolIndex,
    ) -> _Outcome | None:
        """`Class.method()` for a class defined in the same file.

        Also allows a class path relative to the caller's enclosing class.
        Returns None when no unique class matches, so later rules apply.
        """
        class_path, method_name = call.callee.rsplit(".", 1)
        class_paths = [class_path]

        if (
            caller_symbol is not None
            and caller_symbol.entity_type == "method"
            and caller_symbol.parent
        ):
            class_paths.append(f"{caller_symbol.parent}.{class_path}")

        classes = list(
            dict.fromkeys(
                symbol
                for path in class_paths
                for symbol in index.find_in_file(call.file_path, path)
                if symbol.entity_type == "class"
            )
        )

        if len(classes) != 1:
            return None

        methods = [
            symbol
            for symbol in index.find_in_file(
                call.file_path, f"{classes[0].qualified_name}.{method_name}"
            )
            if symbol.entity_type == "method"
        ]

        return _Outcome(methods) if methods else None

    def _imported_attribute(self, call: FunctionCall, index: SymbolIndex) -> _Outcome:
        """Dotted calls through an import: ``module.func()``, ``pkg.mod.func()`` or
        ``ImportedClass.method()``.

        A head name imported from outside the repository gives ``external_import``;
        one bound by no import (a local variable, say) gives ``unknown_receiver``.
        """
        bindings = index.import_bindings_by_file.get(call.file_path, [])
        callee = call.callee
        head = callee.split(".", 1)[0]

        matches: list[tuple[ImportBinding, str]] = []
        for binding in bindings:
            if binding.is_module_import:
                prefix = self._module_call_prefix(binding)
                if callee.startswith(prefix + "."):
                    matches.append((binding, callee[len(prefix) + 1 :]))
            elif binding.local_name == head:
                # `from module import Class` then `Class.method()`.
                remainder = callee[len(head) + 1 :]
                matches.append((binding, f"{binding.imported_name}.{remainder}"))

        # Prefer the longest matching module prefix (`a.b` over `a`).
        if len(matches) > 1:
            shortest = min(len(remainder) for _, remainder in matches)
            matches = [m for m in matches if len(m[1]) == shortest]

        if not matches:
            if self._is_external_name(call.file_path, head, index):
                return _Outcome([], REASON_EXTERNAL)
            return _Outcome([], REASON_UNKNOWN_RECEIVER)

        candidates = [
            symbol
            for binding, qualified_name in matches
            for symbol in index.find_in_file(binding.target_file, qualified_name)
        ]

        if candidates:
            return _Outcome(candidates)

        for binding, qualified_name in matches:
            receiver = qualified_name.rpartition(".")[0]
            if not receiver:
                # `module.f()` where the module does not define `f`.
                return _Outcome([], REASON_IMPORT_TARGET_MISSING)
            if index.find_in_file(binding.target_file, receiver):
                # A known class without that method: probably inherited.
                return _Outcome([], REASON_NO_DEFINITION)

        # `module.obj.method()` or `imported_obj.method()`: unknown type.
        return _Outcome([], REASON_UNKNOWN_RECEIVER)

    @staticmethod
    def _module_call_prefix(binding: ImportBinding) -> str:
        """The text a call through this module binding starts with.

        `import a.b.c` binds `a`, but `a` itself is the package, so only
        `a.b.c.f()` reaches a.b.c. With an alias (`import a.b as ab`, or
        `from a import b`) calls are written `ab.f()` / `b.f()`.
        """
        first_segment = binding.imported_name.split(".")[0]
        if "." in binding.imported_name and binding.local_name == first_segment:
            return binding.imported_name
        return binding.local_name

    @staticmethod
    def _imported_name(call: FunctionCall, index: SymbolIndex) -> _Outcome | None:
        """A bare name bound by ``from module import name``.

        Returns ``None`` when no symbol import binds the name, so lexical lookup
        applies next. When several imports bind the name and only one of them
        reaches a definition, the call is ambiguous: which import wins depends on
        control flow.
        """
        bindings = [
            binding
            for binding in index.import_bindings_by_file.get(call.file_path, [])
            if binding.local_name == call.callee and not binding.is_module_import
        ]

        if not bindings:
            return None

        candidates = [
            symbol
            for binding in bindings
            for symbol in index.find_in_file(binding.target_file, binding.imported_name)
        ]

        if len(bindings) > 1 and len(candidates) == 1:
            # The name is imported more than once: which import wins depends
            # on control flow, so do not guess.
            return _Outcome([], REASON_AMBIGUOUS)

        return _Outcome(candidates, REASON_IMPORT_TARGET_MISSING)

    @staticmethod
    def _lexical_definition(call: FunctionCall, index: SymbolIndex) -> list[Symbol]:
        """Resolve a bare-name call to a function or class in the same file.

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
        definitions = [
            symbol
            for symbol in file_symbols
            if symbol.name == call.callee
            and symbol.entity_type in ("function", "class")
        ]

        scopes: list[str | None] = []
        scope = call.caller
        while scope:
            if scope not in class_scopes:
                scopes.append(scope)
            scope = scope.rpartition(".")[0]
        scopes.append(None)

        for scope in scopes:
            candidates = [symbol for symbol in definitions if symbol.parent == scope]
            if candidates:
                return candidates

        return []

    @staticmethod
    def _is_external_name(file_path: str, name: str, index: SymbolIndex) -> bool:
        """Whether `name` is bound in this file by an import that did not
        resolve to a repository module."""
        resolved_names = {
            binding.local_name
            for binding in index.import_bindings_by_file.get(file_path, [])
        }

        for import_entity in index.imports_by_file.get(file_path, []):
            for imported in import_entity.imported_names:
                if import_entity.module:
                    local_name = imported.alias or imported.name
                else:
                    local_name = imported.alias or imported.name.split(".")[0]

                if local_name == name and name not in resolved_names:
                    return True

        return False

    @staticmethod
    def _hints(call: FunctionCall, index: SymbolIndex) -> list[Symbol]:
        """Same-named repository symbols that might be the target.

        Recorded on unresolved calls as hints for agents, never as facts.
        """
        name = call.callee.rsplit(".", 1)[-1]
        attribute_call = "." in call.callee

        return [
            symbol
            for symbol in index.find_by_name(name)
            if (symbol.entity_type == "method") == attribute_call
        ]
