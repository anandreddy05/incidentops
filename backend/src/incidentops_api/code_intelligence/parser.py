from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_python as tspython
from tree_sitter import Language, Node, Parser

PYTHON_LANGUAGE = Language(tspython.language())


@dataclass
class CodeEntity:
    name: str
    entity_type: str
    file_path: str
    start_line: int
    end_line: int
    source_code: str
    parameters: list[str] = field(default_factory=list)
    parent: str | None = None
    is_async: bool = False


@dataclass
class ImportedSymbol:
    name: str
    alias: str | None = None


@dataclass
class ImportEntity:
    module: str
    imported_names: list[ImportedSymbol]
    file_path: str
    start_line: int
    end_line: int
    is_relative: bool = False


@dataclass
class FunctionCall:
    caller: str | None
    callee: str
    file_path: str
    line: int
    column: int


@dataclass
class ParseResult:
    file_path: str
    language: str
    entities: list[CodeEntity]
    imports: list[ImportEntity]
    calls: list[FunctionCall]
    has_errors: bool


class PythonParser:
    def __init__(self) -> None:
        self.parser = Parser(PYTHON_LANGUAGE)

    def parse_file(self, file_path: str | Path) -> ParseResult:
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
        tree = self.parser.parse(source_bytes)

        entities: list[CodeEntity] = []
        imports: list[ImportEntity] = []
        calls: list[FunctionCall] = []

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

        # 1. Extract classes
        if node.type == "class_definition":
            class_name = self._get_node_text(
                node.child_by_field_name("name"),
                source_bytes,
            )

            qualified_class_name = (
                f"{parent_class}.{class_name}" if parent_class else class_name
            )

            entities.append(
                self._create_entity(
                    node=node,
                    name=class_name,
                    entity_type="class",
                    source_bytes=source_bytes,
                    file_path=file_path,
                    parent=parent_class or current_function,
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

            qualified_name = name

            parameters = self._extract_parameters(
                node.child_by_field_name("parameters"),
                source_bytes,
            )

            entities.append(
                self._create_entity(
                    node=node,
                    name=name,
                    entity_type="method" if parent_class else "function",
                    source_bytes=source_bytes,
                    file_path=file_path,
                    parameters=parameters,
                    parent=parent_class or current_function,
                    is_async=any(child.type == "async" for child in node.children),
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
    ) -> CodeEntity:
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
        )

    def _extract_parameters(
        self,
        parameters_node: Node | None,
        source_bytes: bytes,
    ) -> list[str]:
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
        if node is None:
            return ""

        return source_bytes[node.start_byte : node.end_byte].decode(
            "utf-8", errors="replace"
        )
