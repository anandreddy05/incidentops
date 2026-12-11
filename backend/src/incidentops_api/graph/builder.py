"""Turn a `RepositoryAnalysis` into graph nodes and edges.

Pure and deterministic: no Neo4j here, so the mapping is testable without
Docker. Every edge comes from Tree-sitter output (`source: "static"`).
Unresolved and ambiguous calls are not edges (they are never facts).
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from incidentops_api.code_intelligence.analyzer import RepositoryAnalysis
from incidentops_api.code_intelligence.symbols import Symbol

SOURCE_STATIC = "static"

_WORD_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[^A-Za-z0-9]+")


@dataclass
class GraphData:
    """Everything written for one repository, as plain property maps."""

    repository: dict[str, Any]
    files: list[dict[str, Any]] = field(default_factory=list)
    classes: list[dict[str, Any]] = field(default_factory=list)
    functions: list[dict[str, Any]] = field(default_factory=list)
    defines: list[dict[str, Any]] = field(default_factory=list)
    imports: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    # Definitions shadowed by a later one with the same ID (see `_node_ids`).
    shadowed_definitions: int = 0
    # Source code of each Class/Function node, by graph ID. Input for LLM
    # summaries (Step 6); never written to Neo4j.
    sources: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def counts(self) -> dict[str, int]:
        """Rows per node and edge kind, as expected after the write.

        Same keys as :func:`~incidentops_api.graph.writer.count_repository` except
        ``repositories``. ``contains`` equals ``files``: one ``CONTAINS`` edge per
        file.
        """
        return {
            "files": len(self.files),
            "classes": len(self.classes),
            "functions": len(self.functions),
            "contains": len(self.files),
            "defines": len(self.defines),
            "imports": len(self.imports),
            "calls": len(self.calls),
        }


def file_node_id(repository: str, path: str) -> str:
    """Graph ID of a File node: ``<repository>:<path>``."""
    return f"{repository}:{path}"


def symbol_node_id(repository: str, symbol_id: str) -> str:
    """Graph ID of a Class or Function node: ``<repository>:<symbol_id>``.

    The repository prefix keeps IDs unique when several repositories share the
    graph; :mod:`incidentops_api.graph.queries` adds and strips it.
    """
    return f"{repository}:{symbol_id}"


def search_words(qualified_name: str) -> str:
    """Split `OrderService.create_order` into `order service create order`
    so the full-text index matches the words inside identifiers."""
    return " ".join(
        word.lower() for word in _WORD_BOUNDARY.split(qualified_name) if word
    )


def _symbol_key(symbol: Symbol) -> tuple[str, int, str]:
    """Identity of one definition, distinct even when two definitions share an ID."""
    return (symbol.file_path, symbol.start_line, symbol.qualified_name)


def _node_ids(analysis: RepositoryAnalysis, repository: str) -> dict[tuple, str]:
    """Graph ID of every symbol.

    A name defined twice in one scope has one canonical ID. The last
    definition gets it, because that is the one Python binds at runtime.
    Earlier ones get `<canonical>@L<start_line>` so stack frames that land
    in them still map to a node, and they are marked `shadowed`.
    """
    index = analysis.symbol_index
    ids: dict[tuple, str] = {}

    for symbol_id, symbols in index.symbols_by_id.items():
        ordered = sorted(symbols, key=lambda symbol: symbol.start_line)
        for symbol in ordered[:-1]:
            ids[_symbol_key(symbol)] = symbol_node_id(
                repository, f"{symbol_id}@L{symbol.start_line}"
            )
        ids[_symbol_key(ordered[-1])] = symbol_node_id(repository, symbol_id)

    return ids


def build_graph(
    analysis: RepositoryAnalysis,
    repository: str,
    commit_sha: str | None = None,
) -> GraphData:
    """Map an analysis to the nodes and edges of one repository's subgraph.

    - ``File``: every parsed Python file, with its module name and docstring.
    - ``Class`` and ``Function``: every definition, with signature, docstring,
      ``source_hash`` and decorators; functions also get routes, ``is_method``
      and ``is_async``. Methods and nested functions are ``Function`` nodes.
    - ``DEFINES``: from the innermost enclosing symbol, else from the file.
    - ``IMPORTS``: file to file, one edge per pair, with the first import line
      and every imported name. Self-imports and imports of files that are not
      in the graph are dropped.
    - ``CALLS``: only calls resolved to exactly one symbol, and only from a
      ``Function`` (calls at module or class-body level have no caller node).
      One edge per caller/callee pair, with every call-site line.

    Rows are sorted, so the same analysis gives the same rows apart from the
    ``ingested_at`` timestamp.

    Raises:
        ValueError: The analysis has no symbol or module index.
    """
    index = analysis.symbol_index
    module_index = analysis.module_index
    if index is None or module_index is None:
        raise ValueError("Analysis has no symbol or module index")

    graph = GraphData(
        repository={
            "id": repository,
            "name": repository,
            "path": analysis.repository_path,
            "commit_sha": commit_sha,
            "ingested_at": datetime.now(UTC).isoformat(),
        }
    )

    # Files: every parsed Python file.
    file_ids: dict[str, str] = {}
    for result in sorted(analysis.parse_results, key=lambda r: r.file_path):
        module = module_index.find_by_file(result.file_path)
        node_id = file_node_id(repository, result.file_path)
        file_ids[result.file_path] = node_id
        graph.files.append(
            {
                "id": node_id,
                "repository": repository,
                "path": result.file_path,
                "module": module.name if module is not None else None,
                "docstring": result.module_docstring,
                "source_hash": result.source_hash,
                "has_parse_errors": result.has_errors,
            }
        )

    # Symbols.
    ids = _node_ids(analysis, repository)
    labels: dict[str, str] = {}
    all_symbols = sorted(
        (symbol for symbols in index.symbols_by_file.values() for symbol in symbols),
        key=lambda symbol: (symbol.file_path, symbol.start_line, symbol.end_line),
    )

    for symbol in all_symbols:
        node_id = ids[_symbol_key(symbol)]
        properties = {
            "id": node_id,
            "repository": repository,
            "symbol_id": node_id.removeprefix(f"{repository}:"),
            "name": symbol.name,
            "qualified_name": symbol.qualified_name,
            "search_name": search_words(symbol.qualified_name),
            "module": symbol.module,
            "file": symbol.file_path,
            "start_line": symbol.start_line,
            "end_line": symbol.end_line,
            "signature": symbol.signature,
            "docstring": symbol.docstring,
            "source_hash": symbol.source_hash,
            "decorators": list(symbol.decorators),
            "shadowed": node_id != symbol_node_id(repository, symbol.id),
        }
        if properties["shadowed"]:
            graph.shadowed_definitions += 1
        graph.sources[node_id] = symbol.source_code

        if symbol.entity_type == "class":
            labels[node_id] = "Class"
            graph.classes.append(properties)
        else:
            labels[node_id] = "Function"
            properties["is_method"] = symbol.entity_type == "method"
            properties["is_async"] = symbol.signature.startswith("async ")
            properties["routes"] = [route.route for route in symbol.routes]
            graph.functions.append(properties)

        parent = _parent_id(symbol, index.find_by_file(symbol.file_path), ids)
        graph.defines.append(
            {
                "from": parent or file_ids[symbol.file_path],
                "from_label": labels[parent] if parent else "File",
                "to": node_id,
                "to_label": labels[node_id],
            }
        )

    # Imports: file to file, one edge per pair, first line kept.
    for source_file, bindings in sorted(index.import_bindings_by_file.items()):
        seen: dict[str, dict[str, Any]] = {}
        for binding in bindings:
            target = file_ids.get(binding.target_file)
            if target is None or binding.target_file == source_file:
                continue
            edge = seen.get(target)
            if edge is None:
                seen[target] = {
                    "from": file_ids[source_file],
                    "to": target,
                    "line": binding.line,
                    "names": [binding.imported_name],
                    "source": SOURCE_STATIC,
                }
            else:
                edge["line"] = min(edge["line"], binding.line)
                if binding.imported_name not in edge["names"]:
                    edge["names"].append(binding.imported_name)
        graph.imports.extend(seen.values())

    # Calls: resolved only, from a Function. One edge per caller/callee pair
    # with every call-site line.
    calls: dict[tuple[str, str], dict[str, Any]] = {}
    for call in index.resolved_calls:
        if call.resolved_symbol is None or call.caller_symbol is None:
            continue
        caller = ids[_symbol_key(call.caller_symbol)]
        callee = ids[_symbol_key(call.resolved_symbol)]
        if labels.get(caller) != "Function":
            continue
        edge = calls.get((caller, callee))
        if edge is None:
            calls[(caller, callee)] = {
                "from": caller,
                "to": callee,
                "to_label": labels[callee],
                "file": call.file_path,
                "line": call.line,
                "lines": [call.line],
                "source": SOURCE_STATIC,
                "confidence": 1.0,
            }
        else:
            edge["lines"] = sorted({*edge["lines"], call.line})
            edge["line"] = edge["lines"][0]
    graph.calls = sorted(calls.values(), key=lambda e: (e["from"], e["to"]))

    return graph


def _parent_id(
    symbol: Symbol,
    file_symbols: list[Symbol],
    ids: dict[tuple, str],
) -> str | None:
    """The innermost symbol in the same file that encloses this one."""
    if symbol.parent is None:
        return None

    enclosing = [
        candidate
        for candidate in file_symbols
        if candidate.qualified_name == symbol.parent
        and candidate.start_line <= symbol.start_line
        and candidate.end_line >= symbol.end_line
        and candidate is not symbol
    ]
    if not enclosing:
        return None

    innermost = max(enclosing, key=lambda candidate: candidate.start_line)
    return ids[_symbol_key(innermost)]
