"""Tree-sitter parsing of Python source into definitions, imports and calls.

Purely syntactic and deterministic: no code is imported or executed, and
names are not resolved here (see :mod:`.symbols`). Lines and columns are
1-based.
"""

import ast
import hashlib
import inspect
import re
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_python as tspython
from tree_sitter import Language, Node, Parser

PYTHON_LANGUAGE = Language(tspython.language())

# Decorator methods on a FastAPI app or router that register a route.
ROUTE_DECORATOR_METHODS = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "delete": "DELETE",
    "head": "HEAD",
    "options": "OPTIONS",
    "trace": "TRACE",
    "websocket": "WEBSOCKET",
}

# Constructors whose module-level instances are route receivers.
ROUTER_CONSTRUCTORS = {"APIRouter", "FastAPI"}


@dataclass(frozen=True)
class RouteInfo:
    """A FastAPI route registered by a decorator on a handler.

    `path` includes the prefix of the router it is registered on when that
    router is created in the same file (`APIRouter(prefix="/orders")`).
    Prefixes added elsewhere (`app.include_router(router, prefix="/api/v1")`)
    are not applied.
    """

    method: str
    path: str
    router: str

    @property
    def route(self) -> str:
        """Route string, for example `POST /orders/checkout`."""
        return f"{self.method} {self.path}"


@dataclass
class CodeEntity:
    """A class, function or method definition found in a file.

    ``parent`` is the qualified name of the enclosing class or function
    (``None`` at module level). ``source_code`` and the line range cover the
    ``def`` or ``class`` statement without its decorators, while
    ``source_hash`` (SHA-256) also covers the decorators, so changing a
    decorator changes the hash. ``signature`` is the header on one line, such as
    ``async def f(a: int) -> str`` or ``class C(Base)``.
    """

    name: str
    entity_type: str
    file_path: str
    start_line: int
    end_line: int
    source_code: str
    parameters: list[str] = field(default_factory=list)
    parent: str | None = None
    is_async: bool = False
    docstring: str | None = None
    signature: str = ""
    return_annotation: str | None = None
    decorators: list[str] = field(default_factory=list)
    routes: list[RouteInfo] = field(default_factory=list)
    source_hash: str = ""


@dataclass
class ImportedSymbol:
    """One name in an import: ``name`` as written (dotted for ``import a.b``, ``*``
    for a star import) and its ``as`` alias.
    """

    name: str
    alias: str | None = None


@dataclass
class ImportEntity:
    """One import statement. ``module`` is empty for ``import x`` and holds the
    source module of ``from x import y``, with leading dots when relative.
    """

    module: str
    imported_names: list[ImportedSymbol]
    file_path: str
    start_line: int
    end_line: int
    is_relative: bool = False


@dataclass
class FunctionCall:
    """A call expression, unresolved.

    ``callee`` is the text of the called expression (``self.save``,
    ``orders.create``). ``caller`` is the qualified name of the enclosing
    function or method, or ``None`` when the call is not inside one. Calls in
    decorators and default values belong to the scope around the definition.
    """

    caller: str | None
    callee: str
    file_path: str
    line: int
    column: int


@dataclass
class ParseResult:
    """Everything extracted from one file. ``has_errors`` is set when Tree-sitter
    had to recover from syntax errors; extraction is then partial.
    """

    file_path: str
    language: str
    entities: list[CodeEntity]
    imports: list[ImportEntity]
    calls: list[FunctionCall]
    has_errors: bool
    module_docstring: str | None = None
    # SHA-256 of the whole file, so module summaries are rebuilt only when
    # the file changes.
    source_hash: str = ""


class PythonParser:
    """Extracts definitions, imports, calls, docstrings and FastAPI routes from
    Python source with Tree-sitter.

    Not thread-safe: it keeps the router names of the file being parsed between
    calls. Use one instance per thread.
    """

    def __init__(self) -> None:
        self.parser = Parser(PYTHON_LANGUAGE)
        # Route receivers of the file being parsed (set by parse_source).
        self._router_prefixes: dict[str, str] = {}

    def parse_file(self, file_path: str | Path) -> ParseResult:
        """Parse a file from disk. Its path is recorded as given (POSIX form), so pass
        a repository-relative path to get paths that match the graph.
        """
        file_path = Path(file_path)
        source_bytes = file_path.read_bytes()

        return self.parse_source(
            source_bytes=source_bytes,
            file_path=file_path.as_posix(),
        )

    def parse_source(
        self,
        source_bytes: bytes,
        file_path: str = "<memory>",
    ) -> ParseResult:
        """Parse source bytes. ``file_path`` only labels the results.

        Invalid syntax does not raise; it sets ``has_errors``. Router assignments
        are collected before the walk, so routes are found even when the decorated
        handler comes before the router's definition in the file.
        """
        tree = self.parser.parse(source_bytes)

        entities: list[CodeEntity] = []
        imports: list[ImportEntity] = []
        calls: list[FunctionCall] = []

        self._router_prefixes = self._find_router_prefixes(tree.root_node, source_bytes)

        self._visit(
            node=tree.root_node,
            source_bytes=source_bytes,
            file_path=file_path,
            entities=entities,
            imports=imports,
            calls=calls,
        )

        return ParseResult(
            file_path=file_path,
            language="python",
            entities=entities,
            imports=imports,
            calls=calls,
            has_errors=tree.root_node.has_error,
            module_docstring=self._extract_docstring(tree.root_node),
            source_hash=hashlib.sha256(source_bytes).hexdigest(),
        )

    def _visit(
        self,
        node: Node,
        source_bytes: bytes,
        file_path: str,
        entities: list[CodeEntity],
        imports: list[ImportEntity],
        calls: list[FunctionCall],
        parent_class: str | None = None,
        current_function: str | None = None,
    ) -> None:
        """Walk the syntax tree depth first, collecting definitions, imports and calls.

        ``parent_class`` is the qualified name of the class whose body is being
        visited, ``current_function`` that of the enclosing function, which is the
        scope recorded on calls. Inside a function body ``parent_class`` is reset,
        so definitions there get the function as their parent and are not methods.
        """

        # 1. Extract classes
        if node.type == "class_definition":
            class_name = self._get_node_text(
                node.child_by_field_name("name"),
                source_bytes,
            )

            qualified_class_name = (
                f"{parent_class}.{class_name}" if parent_class else class_name
            )

            bases = self._extract_parameters(
                node.child_by_field_name("superclasses"),
                source_bytes,
            )
            signature = f"class {class_name}"
            if bases:
                signature += f"({', '.join(_clean(base) for base in bases)})"

            entities.append(
                self._create_entity(
                    node=node,
                    name=class_name,
                    entity_type="class",
                    source_bytes=source_bytes,
                    file_path=file_path,
                    parent=parent_class or current_function,
                    signature=signature,
                )
            )

            body = node.child_by_field_name("body")

            if body:
                for child in body.named_children:
                    self._visit(
                        node=child,
                        source_bytes=source_bytes,
                        file_path=file_path,
                        entities=entities,
                        imports=imports,
                        calls=calls,
                        parent_class=qualified_class_name,
                        current_function=current_function,
                    )

            return

        # 2. Extract functions and methods
        if node.type == "function_definition":
            name = self._get_node_text(
                node.child_by_field_name("name"),
                source_bytes,
            )

            parameters = self._extract_parameters(
                node.child_by_field_name("parameters"),
                source_bytes,
            )

            is_async = any(child.type == "async" for child in node.children)
            return_node = node.child_by_field_name("return_type")
            return_annotation = (
                _clean(self._get_node_text(return_node, source_bytes))
                if return_node is not None
                else None
            )
            signature = (
                f"{'async ' if is_async else ''}def {name}"
                f"({', '.join(_clean(parameter) for parameter in parameters)})"
            )
            if return_annotation:
                signature += f" -> {return_annotation}"

            entities.append(
                self._create_entity(
                    node=node,
                    name=name,
                    entity_type="method" if parent_class else "function",
                    source_bytes=source_bytes,
                    file_path=file_path,
                    parameters=parameters,
                    parent=parent_class or current_function,
                    is_async=is_async,
                    signature=signature,
                    return_annotation=return_annotation,
                    # Routes are registered at module level only, where the
                    # router prefixes are known.
                    find_routes=parent_class is None and current_function is None,
                )
            )

            body = node.child_by_field_name("body")

            # 1. Visit decorators, parameters, annotations and other
            # expressions outside the function body.
            for child in node.named_children:
                if child == body:
                    continue

                self._visit(
                    node=child,
                    source_bytes=source_bytes,
                    file_path=file_path,
                    entities=entities,
                    imports=imports,
                    calls=calls,
                    parent_class=parent_class,
                    current_function=current_function,
                )

            # 2. Visit the function body using the new function context.
            if body:
                for child in body.named_children:
                    self._visit(
                        node=child,
                        source_bytes=source_bytes,
                        file_path=file_path,
                        entities=entities,
                        imports=imports,
                        calls=calls,
                        parent_class=None,
                        current_function=(
                            f"{current_function}.{name}"
                            if current_function
                            else (f"{parent_class}.{name}" if parent_class else name)
                        ),
                    )

            return

        # 3. Extract function calls
        if node.type == "call":
            function_node = node.child_by_field_name("function")

            if function_node:
                callee = self._get_node_text(
                    function_node,
                    source_bytes,
                )

                calls.append(
                    FunctionCall(
                        caller=current_function,
                        callee=callee,
                        file_path=file_path,
                        line=node.start_point.row + 1,
                        column=node.start_point.column + 1,
                    )
                )

        # 4. Extract imports
        if node.type == "import_statement":
            imports.append(
                self._extract_import(
                    node,
                    source_bytes,
                    file_path,
                )
            )

        elif node.type == "import_from_statement":
            imports.append(
                self._extract_import_from(
                    node,
                    source_bytes,
                    file_path,
                )
            )

        # 5. Traverse remaining syntax nodes
        for child in node.named_children:
            self._visit(
                node=child,
                source_bytes=source_bytes,
                file_path=file_path,
                entities=entities,
                imports=imports,
                calls=calls,
                parent_class=parent_class,
                current_function=current_function,
            )

    def _create_entity(
        self,
        node: Node,
        name: str,
        entity_type: str,
        source_bytes: bytes,
        file_path: str,
        parameters: list[str] | None = None,
        parent: str | None = None,
        is_async: bool = False,
        signature: str = "",
        return_annotation: str | None = None,
        find_routes: bool = False,
    ) -> CodeEntity:
        """Build a :class:`CodeEntity` for a class or function node.

        Routes are extracted from its decorators only when ``find_routes`` is set,
        which the caller does for module-level functions.
        """
        # Decorators belong to the definition: they are part of its hash.
        decorator_nodes: list[Node] = []
        hashed_node = node
        if node.parent is not None and node.parent.type == "decorated_definition":
            hashed_node = node.parent
            decorator_nodes = [
                child for child in node.parent.children if child.type == "decorator"
            ]

        decorators = [
            _clean(self._get_node_text(decorator, source_bytes).lstrip("@").strip())
            for decorator in decorator_nodes
        ]
        routes = (
            [
                route
                for decorator in decorator_nodes
                for route in self._extract_routes(decorator, source_bytes)
            ]
            if find_routes
            else []
        )

        return CodeEntity(
            name=name,
            entity_type=entity_type,
            file_path=file_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            source_code=source_bytes[node.start_byte : node.end_byte].decode(
                "utf-8", errors="replace"
            ),
            parameters=parameters or [],
            parent=parent,
            is_async=is_async,
            docstring=self._extract_docstring(node.child_by_field_name("body")),
            signature=signature,
            return_annotation=return_annotation,
            decorators=decorators,
            routes=routes,
            source_hash=hashlib.sha256(
                source_bytes[hashed_node.start_byte : hashed_node.end_byte]
            ).hexdigest(),
        )

    @staticmethod
    def _extract_docstring(body: Node | None) -> str | None:
        """Docstring of a module or a class/function body: its first
        statement, if that is a plain string literal (not an f-string or
        bytes). Cleaned like `inspect.cleandoc`."""
        if body is None:
            return None

        first = next(
            (child for child in body.named_children if child.type != "comment"),
            None,
        )
        if (
            first is None
            or first.type != "expression_statement"
            or first.named_child_count != 1
            or first.named_children[0].type not in ("string", "concatenated_string")
        ):
            return None

        literal = first.named_children[0].text.decode("utf-8", errors="replace")
        try:
            value = ast.literal_eval(literal)
        except (ValueError, SyntaxError):
            return None

        if not isinstance(value, str):
            return None

        return inspect.cleandoc(value) or None

    def _find_router_prefixes(self, root: Node, source_bytes: bytes) -> dict[str, str]:
        """Module-level `name = APIRouter(...)` / `FastAPI(...)` assignments,
        mapped to the router's literal `prefix` ("" when absent). Only these
        names are treated as route receivers."""
        prefixes: dict[str, str] = {}

        for statement in root.named_children:
            if statement.type != "expression_statement":
                continue
            assignment = (
                statement.named_children[0] if statement.named_children else None
            )
            if assignment is None or assignment.type != "assignment":
                continue

            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if left is None or left.type != "identifier":
                continue
            if right is None or right.type != "call":
                continue

            constructor = self._get_node_text(
                right.child_by_field_name("function"), source_bytes
            ).rsplit(".", 1)[-1]
            if constructor not in ROUTER_CONSTRUCTORS:
                continue

            prefix = ""
            arguments = right.child_by_field_name("arguments")
            if constructor == "APIRouter" and arguments is not None:
                prefix_value = _keyword_literal(arguments, "prefix", source_bytes)
                if prefix_value is _NOT_LITERAL:
                    # Dynamic prefix: the full path is unknown, so routes
                    # on this router are not recorded.
                    continue
                prefix = prefix_value or ""

            prefixes[self._get_node_text(left, source_bytes)] = prefix

        return prefixes

    def _extract_routes(self, decorator: Node, source_bytes: bytes) -> list[RouteInfo]:
        """Routes from a `@router.<method>("/path")` or
        `@router.api_route("/path", methods=[...])` decorator, where
        `router` is an app or router created in the same file."""
        call = next(
            (child for child in decorator.named_children if child.type == "call"),
            None,
        )
        if call is None:
            return []

        function = call.child_by_field_name("function")
        arguments = call.child_by_field_name("arguments")
        if function is None or function.type != "attribute" or arguments is None:
            return []

        receiver = self._get_node_text(
            function.child_by_field_name("object"), source_bytes
        )
        attribute = self._get_node_text(
            function.child_by_field_name("attribute"), source_bytes
        )
        prefix = self._router_prefixes.get(receiver)
        if prefix is None:
            return []

        if attribute in ROUTE_DECORATOR_METHODS:
            methods = [ROUTE_DECORATOR_METHODS[attribute]]
        elif attribute == "api_route":
            methods_value = _keyword_literal(arguments, "methods", source_bytes)
            if methods_value is None:
                methods = ["GET"]  # FastAPI's default
            elif isinstance(methods_value, (list, tuple, set)) and all(
                isinstance(method, str) for method in methods_value
            ):
                methods = sorted({method.upper() for method in methods_value})
            else:
                return []
        else:
            return []

        positional = [
            child
            for child in arguments.named_children
            if child.type not in ("keyword_argument", "comment")
        ]
        path: object
        if positional:
            path = _literal(positional[0], source_bytes)
        else:
            path = _keyword_literal(arguments, "path", source_bytes)
        if not isinstance(path, str):
            return []

        return [
            RouteInfo(method=method, path=prefix + path, router=receiver)
            for method in methods
        ]

    def _extract_parameters(
        self,
        parameters_node: Node | None,
        source_bytes: bytes,
    ) -> list[str]:
        """Source text of each parameter or base class, comments excluded."""
        if parameters_node is None:
            return []

        return [
            self._get_node_text(child, source_bytes)
            for child in parameters_node.named_children
            if child.type != "comment"
        ]

    def _extract_import(
        self,
        node: Node,
        source_bytes: bytes,
        file_path: str,
    ) -> ImportEntity:
        """``import a.b, c as d`` as an :class:`ImportEntity` with an empty
        ``module``."""
        imported_names: list[ImportedSymbol] = []

        for child in node.named_children:
            if child.type == "dotted_name":
                imported_names.append(
                    ImportedSymbol(
                        name=self._get_node_text(child, source_bytes),
                    )
                )

            elif child.type == "aliased_import":
                name_node = child.child_by_field_name("name")
                alias_node = child.child_by_field_name("alias")

                imported_names.append(
                    ImportedSymbol(
                        name=self._get_node_text(name_node, source_bytes),
                        alias=self._get_node_text(alias_node, source_bytes) or None,
                    )
                )

        return ImportEntity(
            module="",
            imported_names=imported_names,
            file_path=file_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
        )

    def _extract_import_from(
        self,
        node: Node,
        source_bytes: bytes,
        file_path: str,
    ) -> ImportEntity:
        """``from m import a, b as c`` (or ``*``) as an :class:`ImportEntity`,
        ``is_relative`` when ``m`` starts with a dot.
        """
        module_node = node.child_by_field_name("module_name")

        module = self._get_node_text(
            module_node,
            source_bytes,
        )

        imported_names: list[ImportedSymbol] = []

        for child in node.named_children:
            if child == module_node:
                continue

            if child.type == "dotted_name":
                imported_names.append(
                    ImportedSymbol(
                        name=self._get_node_text(child, source_bytes),
                    )
                )

            elif child.type == "aliased_import":
                name_node = child.child_by_field_name("name")
                alias_node = child.child_by_field_name("alias")

                imported_names.append(
                    ImportedSymbol(
                        name=self._get_node_text(name_node, source_bytes),
                        alias=self._get_node_text(alias_node, source_bytes) or None,
                    )
                )

            elif child.type == "wildcard_import":
                imported_names.append(ImportedSymbol(name="*"))

        return ImportEntity(
            module=module,
            imported_names=imported_names,
            file_path=file_path,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            is_relative=module.startswith("."),
        )

    @staticmethod
    def _get_node_text(
        node: Node | None,
        source_bytes: bytes,
    ) -> str:
        """Source text of a node, or an empty string for ``None``."""
        if node is None:
            return ""

        return source_bytes[node.start_byte : node.end_byte].decode(
            "utf-8", errors="replace"
        )


_NOT_LITERAL = object()
"""Marker: the expression is present but not a Python literal."""


def _literal(node: Node, source_bytes: bytes) -> object:
    """The value of a literal expression node, or `_NOT_LITERAL`."""
    text = source_bytes[node.start_byte : node.end_byte].decode(
        "utf-8", errors="replace"
    )
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return _NOT_LITERAL


def _keyword_literal(arguments: Node, keyword: str, source_bytes: bytes) -> object:
    """The literal value of `keyword=...` in an argument list: `None` when
    the keyword is absent, `_NOT_LITERAL` when its value is not a literal."""
    for child in arguments.named_children:
        if child.type != "keyword_argument":
            continue
        name = child.child_by_field_name("name")
        value = child.child_by_field_name("value")
        if name is not None and value is not None and name.text == keyword.encode():
            return _literal(value, source_bytes)
    return None


def _clean(text: str) -> str:
    """Collapse a multi-line expression to one line, for signatures and
    decorators: `f(\n    a,\n    b,\n)` becomes `f(a, b)`."""
    text = re.sub(r"\s*\n\s*", " ", text)
    text = re.sub(r"([(\[{]) ", r"\1", text)
    return re.sub(r",? ([)\]}])", r"\1", text)
