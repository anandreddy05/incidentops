"""Write a repository's subgraph to Neo4j.

Re-ingest replaces the repository's whole subgraph in one write
transaction (delete, then create), so running it twice gives the same
graph and no duplicates. The schema (constraints and indexes) is created
idempotently before the write.
"""

from typing import Any

from neo4j import AsyncDriver, AsyncManagedTransaction

from incidentops_api.graph.builder import GraphData

NODE_LABELS = ("Repository", "File", "Class", "Function")
SYMBOL_LABELS = ("Class", "Function")
FULLTEXT_INDEX = "symbol_text"

SCHEMA_STATEMENTS = [
    *(
        f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS "
        f"FOR (n:{label}) REQUIRE n.id IS UNIQUE"
        for label in NODE_LABELS
    ),
    *(
        f"CREATE INDEX {label.lower()}_file IF NOT EXISTS FOR (n:{label}) ON (n.file)"
        for label in SYMBOL_LABELS
    ),
    *(
        f"CREATE INDEX {label.lower()}_repository IF NOT EXISTS "
        f"FOR (n:{label}) ON (n.repository)"
        for label in ("File", *SYMBOL_LABELS)
    ),
    (
        f"CREATE FULLTEXT INDEX {FULLTEXT_INDEX} IF NOT EXISTS "
        "FOR (n:Class|Function) "
        "ON EACH [n.name, n.search_name, n.docstring, n.summary]"
    ),
]


async def ensure_schema(driver: AsyncDriver) -> None:
    """Create the constraints and indexes in :data:`SCHEMA_STATEMENTS` if missing.

    Idempotent (``IF NOT EXISTS``). The unique ``id`` constraints also index
    ``id``, which the edge ``MATCH`` clauses rely on.
    """
    # Schema changes cannot share a transaction with data writes.
    # "Already exists" notifications are expected on every run; silence them.
    async with driver.session(notifications_min_severity="OFF") as session:
        for statement in SCHEMA_STATEMENTS:
            await session.run(statement)


async def _delete_repository(tx: AsyncManagedTransaction, repository: str) -> None:
    """Detach-delete all of a repository's nodes, and so their edges, inside ``tx``."""
    for label in ("Function", "Class", "File"):
        await tx.run(
            f"MATCH (n:{label} {{repository: $repository}}) DETACH DELETE n",
            repository=repository,
        )
    await tx.run(
        "MATCH (r:Repository {id: $repository}) DETACH DELETE r",
        repository=repository,
    )


def _by_labels(
    rows: list[dict[str, Any]], from_label: str | None = None
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Group edge rows by endpoint labels, so every MATCH uses an ID index.
    Labels come from the builder, never from user input."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = (from_label or row["from_label"], row["to_label"])
        groups.setdefault(key, []).append(row)
    return groups


async def _replace(tx: AsyncManagedTransaction, graph: GraphData) -> None:
    """Delete the repository's subgraph and create it again from ``graph``.

    Runs inside one write transaction, so readers see the old subgraph or the
    new one, never a mix. Edges are created with ``MATCH`` on both endpoints:
    an edge whose endpoint is missing is skipped silently, which shows up as a
    difference between written and expected counts.
    """
    repository = graph.repository["id"]
    await _delete_repository(tx, repository)

    await tx.run(
        "CREATE (r:Repository) SET r = $properties", properties=graph.repository
    )
    await tx.run(
        """
        MATCH (r:Repository {id: $repository})
        UNWIND $rows AS row
        CREATE (f:File) SET f = row
        CREATE (r)-[:CONTAINS]->(f)
        """,
        repository=repository,
        rows=graph.files,
    )
    for label, rows in (("Class", graph.classes), ("Function", graph.functions)):
        await tx.run(
            f"UNWIND $rows AS row CREATE (n:{label}) SET n = row",
            rows=rows,
        )

    for (source, target), rows in _by_labels(graph.defines).items():
        await tx.run(
            f"""
            UNWIND $rows AS row
            MATCH (a:{source} {{id: row.from}})
            MATCH (b:{target} {{id: row.to}})
            CREATE (a)-[:DEFINES]->(b)
            """,
            rows=rows,
        )

    await tx.run(
        """
        UNWIND $rows AS row
        MATCH (a:File {id: row.from})
        MATCH (b:File {id: row.to})
        CREATE (a)-[:IMPORTS {line: row.line, names: row.names,
                              source: row.source}]->(b)
        """,
        rows=graph.imports,
    )

    for (source, target), rows in _by_labels(graph.calls, "Function").items():
        await tx.run(
            f"""
            UNWIND $rows AS row
            MATCH (a:{source} {{id: row.from}})
            MATCH (b:{target} {{id: row.to}})
            CREATE (a)-[:CALLS {{file: row.file, line: row.line, lines: row.lines,
                                source: row.source,
                                confidence: row.confidence}}]->(b)
            """,
            rows=rows,
        )


async def write_graph(driver: AsyncDriver, graph: GraphData) -> dict[str, int]:
    """Replace the repository's subgraph. Returns counts read back from Neo4j.

    The driver may retry the managed transaction on transient errors; that is
    safe because it starts by deleting the subgraph. The ingestion stores
    these counts next to :attr:`GraphData.counts`, so a shortfall is visible.
    """
    await ensure_schema(driver)
    async with driver.session() as session:
        await session.execute_write(_replace, graph)
    return await count_repository(driver, graph.repository["id"])


async def count_repository(driver: AsyncDriver, repository: str) -> dict[str, int]:
    """Node and relationship counts of one repository's subgraph."""
    records, _, _ = await driver.execute_query(
        """
        OPTIONAL MATCH (r:Repository {id: $repository})
        CALL (r) {
            OPTIONAL MATCH (r)-[c:CONTAINS]->(:File) RETURN count(c) AS contains
        }
        CALL () {
            OPTIONAL MATCH (f:File {repository: $repository}) RETURN count(f) AS files
        }
        CALL () {
            OPTIONAL MATCH (c:Class {repository: $repository})
            RETURN count(c) AS classes
        }
        CALL () {
            OPTIONAL MATCH (f:Function {repository: $repository})
            RETURN count(f) AS functions
        }
        CALL () {
            OPTIONAL MATCH ()-[d:DEFINES]->(b:Class|Function {repository: $repository})
            RETURN count(d) AS defines
        }
        CALL () {
            OPTIONAL MATCH (:File {repository: $repository})-[i:IMPORTS]->()
            RETURN count(i) AS imports
        }
        CALL () {
            OPTIONAL MATCH (:Function {repository: $repository})-[c:CALLS]->()
            RETURN count(c) AS calls
        }
        RETURN count(r) AS repositories, contains, files, classes, functions,
               defines, imports, calls
        """,
        repository=repository,
    )
    record: dict[str, Any] = records[0].data()
    return {key: int(value) for key, value in record.items()}


async def delete_repository(driver: AsyncDriver, repository: str) -> None:
    """Remove a repository's subgraph (used by tests)."""
    async with driver.session() as session:
        await session.execute_write(_delete_repository, repository)
