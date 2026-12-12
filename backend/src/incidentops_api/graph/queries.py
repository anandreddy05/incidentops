"""Read-only queries over one repository's subgraph, for the agents.

Symbols are addressed by canonical symbol ID (`<module>:<qualified_name>`,
the ID stored in Postgres evidence); the `<repo>:` prefix of graph IDs is
added and removed here. Results are plain dicts ("overviews": signature,
docstring, summary, location) so agents read cheap first. Only
`get_source` reads code, from the repository checkout, read-only.
"""

import re
from pathlib import Path
from typing import Any, Literal

from neo4j import AsyncDriver

from incidentops_api.graph.builder import search_words, symbol_node_id
from incidentops_api.graph.writer import FULLTEXT_INDEX

Direction = Literal["callers", "callees", "imports", "imported_by"]
MAX_DEPTH = 2
MAX_LIMIT = 100

_OVERVIEW_FIELDS = (
    "symbol_id",
    "name",
    "qualified_name",
    "module",
    "file",
    "start_line",
    "end_line",
    "signature",
    "docstring",
    "summary",
    "summary_source",
    "decorators",
    "routes",
    "is_method",
    "is_async",
    "shadowed",
)

_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')


def _overview(node: Any) -> dict[str, Any]:
    """Agent-facing view of a node: ``kind`` plus the :data:`_OVERVIEW_FIELDS` it
    has. File nodes give only path, module, docstring and summary. Never source code.
    """
    properties = dict(node)
    kind = next(
        (label for label in ("Function", "Class", "File") if label in node.labels),
        None,
    )
    if kind == "File":
        return {
            "kind": kind,
            "file": properties.get("path"),
            "module": properties.get("module"),
            "docstring": properties.get("docstring"),
            "summary": properties.get("summary"),
            "summary_source": properties.get("summary_source"),
        }
    overview = {"kind": kind}
    overview.update(
        {field: properties[field] for field in _OVERVIEW_FIELDS if field in properties}
    )
    return overview


def lucene_query(text: str) -> str:
    """Escape user text for the full-text index and add identifier words,
    so `checkout_order` also matches `checkout` and `order`."""
    terms = [_LUCENE_SPECIAL.sub(r"\\\1", term) for term in text.split()]
    words = search_words(text).split()
    return " ".join(dict.fromkeys(term for term in [*terms, *words] if term))


class GraphQueryService:
    """Read-only queries scoped to one repository of the shared graph.

    Queries are routed to readers. Lookups return ``None`` or an empty list
    when nothing matches.

    Args:
        driver: Connected async Neo4j driver.
        repository: Repository ID, the checkout's directory name.
    """

    def __init__(self, driver: AsyncDriver, repository: str) -> None:
        self.driver = driver
        self.repository = repository

    def _node_id(self, symbol_id: str) -> str:
        """Graph ID of a canonical symbol ID in this repository."""
        return symbol_node_id(self.repository, symbol_id)

    async def _query(self, cypher: str, **parameters: Any) -> list[Any]:
        """Run a read query and return its records."""
        records, _, _ = await self.driver.execute_query(
            cypher, parameters, routing_="r"
        )
        return records

    async def find_symbol_at(self, file: str, line: int) -> dict[str, Any] | None:
        """Innermost Function or Class in `file` (repository-relative POSIX)
        whose lines contain `line`. Maps a stack frame to a symbol."""
        records = await self._query(
            """
            CALL () {
                MATCH (s:Function {file: $file}) RETURN s
                UNION
                MATCH (s:Class {file: $file}) RETURN s
            }
            WITH s
            WHERE s.repository = $repository
              AND s.start_line <= $line AND $line <= s.end_line
            RETURN s
            ORDER BY s.end_line - s.start_line ASC, s.start_line DESC
            LIMIT 1
            """,
            file=file,
            line=line,
            repository=self.repository,
        )
        return _overview(records[0]["s"]) if records else None

    async def find_symbol_named(self, file: str, name: str) -> dict[str, Any] | None:
        """The Function or Class called ``name`` in ``file``.

        ``name`` is a qualified name (``Class.method``), or a plain name if only
        one symbol of the file has it. ``None`` if there is no match or the
        plain name is ambiguous.
        """
        records = await self._query(
            """
            CALL () {
                MATCH (s:Function {file: $file}) RETURN s
                UNION
                MATCH (s:Class {file: $file}) RETURN s
            }
            WITH s
            WHERE s.repository = $repository
              AND (s.qualified_name = $name OR s.name = $name)
              AND NOT coalesce(s.shadowed, false)
            RETURN s
            """,
            file=file,
            name=name,
            repository=self.repository,
        )
        symbols = [record["s"] for record in records]
        exact = [symbol for symbol in symbols if symbol["qualified_name"] == name]
        matches = exact or symbols
        return _overview(matches[0]) if len(matches) == 1 else None

    async def search_symbols(self, text: str, limit: int = 10) -> list[dict[str, Any]]:
        """Full-text search over names, docstrings and summaries.

        Each result is an overview plus its Lucene ``score``, best first.
        ``limit`` is clamped to 1..``MAX_LIMIT``; blank text returns ``[]``.
        """
        query = lucene_query(text)
        if not query:
            return []
        records = await self._query(
            """
            CALL db.index.fulltext.queryNodes($index, $query)
            YIELD node, score
            WHERE node.repository = $repository
            RETURN node, score
            ORDER BY score DESC, node.id
            LIMIT $limit
            """,
            index=FULLTEXT_INDEX,
            query=query,
            repository=self.repository,
            limit=min(max(limit, 1), MAX_LIMIT),
        )
        return [
            {**_overview(record["node"]), "score": record["score"]}
            for record in records
        ]

    async def get_overview(self, symbol_id: str) -> dict[str, Any] | None:
        """Overview of one symbol by canonical ID, or ``None`` if it is absent."""
        records = await self._query(
            "MATCH (s:Function|Class {id: $id}) RETURN s",
            id=self._node_id(symbol_id),
        )
        return _overview(records[0]["s"]) if records else None

    async def get_neighbors(
        self,
        symbol_id: str,
        direction: Direction = "callers",
        depth: int = 1,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Callers or callees up to `depth` (≤ 2) hops, nearest first, or the
        files the symbol's file imports / is imported by.

        Each result is an overview plus ``distance`` (hops on the shortest
        path) and ``lines``: the call-site lines of the edge that reaches the
        neighbor, or the import line. Import neighbors are File overviews at
        distance 1. ``limit`` is clamped to 1..``MAX_LIMIT``.

        Raises:
            ValueError: Unknown ``direction``, or ``depth`` outside
                1..``MAX_DEPTH``.
        """
        if direction not in ("callers", "callees", "imports", "imported_by"):
            raise ValueError(f"Unknown direction: {direction}")
        if not 1 <= depth <= MAX_DEPTH:
            raise ValueError(f"depth must be between 1 and {MAX_DEPTH}")
        limit = min(max(limit, 1), MAX_LIMIT)

        if direction in ("imports", "imported_by"):
            arrow = "-[r:IMPORTS]->" if direction == "imports" else "<-[r:IMPORTS]-"
            records = await self._query(
                f"""
                MATCH (s:Function|Class {{id: $id}})
                MATCH (f:File {{repository: $repository, path: s.file}})
                MATCH (f){arrow}(n:File)
                RETURN n, 1 AS distance, [r.line] AS lines
                ORDER BY n.path
                LIMIT $limit
                """,
                id=self._node_id(symbol_id),
                repository=self.repository,
                limit=limit,
            )
        else:
            # Depth is validated above; Cypher cannot parameterize it.
            pattern = (
                f"<-[:CALLS*1..{depth}]-"
                if direction == "callers"
                else f"-[:CALLS*1..{depth}]->"
            )
            records = await self._query(
                f"""
                MATCH (s:Function|Class {{id: $id}})
                MATCH path = (s){pattern}(n)
                WHERE n <> s
                WITH n, path ORDER BY length(path)
                WITH n, collect(path)[0] AS shortest
                RETURN n, length(shortest) AS distance,
                       last(relationships(shortest)).lines AS lines
                ORDER BY distance, n.id
                LIMIT $limit
                """,
                id=self._node_id(symbol_id),
                limit=limit,
            )

        return [
            {
                **_overview(record["n"]),
                "distance": record["distance"],
                "lines": record["lines"],
            }
            for record in records
        ]

    async def get_source(self, symbol_id: str) -> dict[str, Any] | None:
        """Full source of one symbol, read from the repository checkout.
        Read-only; refuses paths that leave the repository.

        Returns ``None`` when the symbol is not in the graph. Lines are cut
        from the file as it is now, so they are wrong if the file changed
        since the last ingestion.

        Raises:
            ValueError: The symbol's file resolves outside the repository.
            OSError: The file cannot be read.
        """
        records = await self._query(
            """
            MATCH (s:Function|Class {id: $id})
            MATCH (r:Repository {id: $repository})
            RETURN s, r.path AS root
            """,
            id=self._node_id(symbol_id),
            repository=self.repository,
        )
        if not records:
            return None

        symbol = records[0]["s"]
        root = Path(records[0]["root"]).resolve()
        path = (root / symbol["file"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Symbol file is outside the repository: {path}")

        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        start, end = symbol["start_line"], symbol["end_line"]
        return {
            "symbol_id": symbol["symbol_id"],
            "file": symbol["file"],
            "start_line": start,
            "end_line": end,
            "source": "\n".join(lines[start - 1 : end]),
        }
