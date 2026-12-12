"""Integration tests against a real Neo4j (marked `neo4j`).

Skipped when Neo4j is unreachable. They write the fixture repository
under its own repository ID and delete it afterwards, so they never touch
an ingested target repository.
"""

import asyncio
from pathlib import Path

import pytest
from neo4j import AsyncGraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from incidentops_api.code_intelligence.analyzer import RepositoryAnalyzer
from incidentops_api.core.config import get_settings
from incidentops_api.graph import writer
from incidentops_api.graph.builder import build_graph
from incidentops_api.graph.queries import GraphQueryService

pytestmark = pytest.mark.neo4j

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"
REPO = "pytest-sample-repo"

# Set after the first failed connection, so later tests skip at once.
_unavailable: list[str] = []


def run_with_driver(scenario):
    """Run `scenario(driver)` on a fresh driver; skip if Neo4j is down."""
    settings = get_settings()
    if settings.neo4j_password is None:
        pytest.skip("NEO4J_PASSWORD is not configured")
    if _unavailable:
        pytest.skip(f"Neo4j unavailable: {_unavailable[0]}")

    async def main():
        driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_username, settings.neo4j_password.get_secret_value()),
            connection_timeout=3.0,
        )
        try:
            try:
                await driver.verify_connectivity()
            except (DriverError, Neo4jError, OSError) as exc:
                return ("skip", str(exc))
            try:
                return ("ok", await scenario(driver))
            finally:
                await writer.delete_repository(driver, REPO)
        finally:
            await driver.close()

    outcome, value = asyncio.run(main())
    if outcome == "skip":
        _unavailable.append(value)
        pytest.skip(f"Neo4j unavailable: {value}")
    return value


@pytest.fixture(scope="module")
def graph():
    return build_graph(RepositoryAnalyzer().analyze(SAMPLE_REPO), REPO)


def test_reingest_is_idempotent(graph):
    async def scenario(driver):
        first = await writer.write_graph(driver, graph)
        second = await writer.write_graph(driver, graph)
        records, _, _ = await driver.execute_query(
            "MATCH (n {repository: $repo}) RETURN n.id AS id, count(*) AS copies "
            "ORDER BY copies DESC LIMIT 1",
            repo=REPO,
        )
        return first, second, records[0]["copies"]

    first, second, max_copies = run_with_driver(scenario)

    expected = {"repositories": 1, **graph.counts}
    assert first == expected
    assert second == expected
    assert max_copies == 1


def test_queries(graph):
    async def scenario(driver):
        await writer.write_graph(driver, graph)
        service = GraphQueryService(driver, REPO)
        return {
            "callers": await service.get_neighbors(
                "shop.core.config:get_settings", "callers"
            ),
            "callers_2": await service.get_neighbors(
                "shop.core.config:get_settings", "callers", depth=2
            ),
            "callees": await service.get_neighbors(
                "shop.services.order_service:OrderService.create", "callees"
            ),
            "imports": await service.get_neighbors(
                "shop.api.orders:create_order_handler", "imports"
            ),
            "imported_by": await service.get_neighbors(
                "shop.core.config:get_settings", "imported_by"
            ),
            "frame": await service.find_symbol_at(
                "src/shop/services/order_service.py", 7
            ),
            "frame_class_body": await service.find_symbol_at(
                "src/shop/services/order_service.py", 4
            ),
            "frame_shadowed": await service.find_symbol_at(
                "src/shop/api/helpers.py", 6
            ),
            "no_frame": await service.find_symbol_at("src/shop/main.py", 3),
            "search": await service.search_symbols("checkout"),
            "search_words": await service.search_symbols("order service"),
            "search_docstring": await service.search_symbols("cart"),
            "overview": await service.get_overview("shop.api.routes:checkout"),
            "missing": await service.get_overview("shop.nope:missing"),
            "source": await service.get_source("shop.core.config:get_settings"),
        }

    result = run_with_driver(scenario)

    def ids(rows):
        return [row.get("symbol_id") or row.get("file") for row in rows]

    # Direct callers of get_settings, from three files.
    assert ids(result["callers"]) == [
        "shop.api.orders:create_order_handler",
        "shop.main:create_app",
        "shop.services.order_service:persist",
    ]
    assert all(row["distance"] == 1 for row in result["callers"])
    assert result["callers"][0]["lines"] == [17]

    # Depth 2 adds callers of callers, nearest first.
    depth_2 = {row["symbol_id"]: row["distance"] for row in result["callers_2"]}
    assert depth_2["shop.services.order_service:persist"] == 1
    assert depth_2["shop.services.order_service:OrderService.create"] == 2
    assert depth_2["tests/test_orders.py:test_create_order"] == 2
    assert [row["distance"] for row in result["callers_2"]] == sorted(
        row["distance"] for row in result["callers_2"]
    )

    assert ids(result["callees"]) == [
        "shop.services.order_service:OrderService.validate",
        "shop.services.order_service:persist",
    ]

    assert ids(result["imports"]) == [
        "src/shop/api/helpers.py",
        "src/shop/core/config.py",
        "src/shop/services/order_service.py",
    ]
    assert ids(result["imported_by"]) == [
        "src/shop/api/orders.py",
        "src/shop/main.py",
        "src/shop/services/order_service.py",
    ]

    # Stack frame → innermost symbol.
    assert result["frame"]["symbol_id"] == (
        "shop.services.order_service:OrderService.create"
    )
    assert result["frame_class_body"]["symbol_id"] == (
        "shop.services.order_service:OrderService"
    )
    assert result["frame_class_body"]["kind"] == "Class"
    assert result["frame_shadowed"]["symbol_id"] == "shop.api.helpers:check@L5"
    assert result["frame_shadowed"]["shadowed"] is True
    assert result["no_frame"] is None

    assert ids(result["search"])[0] == "shop.api.routes:checkout"
    assert ids(result["search_words"])[0] == "shop.services.order_service:OrderService"
    assert ids(result["search_docstring"]) == ["shop.api.routes:checkout"]

    overview = result["overview"]
    assert overview["kind"] == "Function"
    assert overview["signature"] == "async def checkout(payload: dict) -> dict"
    assert overview["routes"] == ["POST /orders/checkout"]
    assert result["missing"] is None

    assert result["source"]["source"] == "def get_settings():\n    return {}"
    assert result["source"]["start_line"] == 1


def test_find_symbol_named(graph):
    orders = "src/shop/services/order_service.py"

    async def scenario(driver):
        await writer.write_graph(driver, graph)
        service = GraphQueryService(driver, REPO)
        return [
            (await service.find_symbol_named(file, name) or {}).get("symbol_id")
            for file, name in (
                (orders, "OrderService.validate"),
                (orders, "validate"),
                (orders, "OrderService"),
                # The later definition wins over the one it shadows.
                ("src/shop/api/helpers.py", "check"),
                (orders, "missing"),
                ("src/shop/main.py", "persist"),
            )
        ]

    assert run_with_driver(scenario) == [
        "shop.services.order_service:OrderService.validate",
        "shop.services.order_service:OrderService.validate",
        "shop.services.order_service:OrderService",
        "shop.api.helpers:check",
        None,
        None,
    ]


def test_neighbors_validate_arguments(graph):
    async def scenario(driver):
        service = GraphQueryService(driver, REPO)
        errors = []
        for kwargs in ({"depth": 3}, {"depth": 0}, {"direction": "sideways"}):
            try:
                await service.get_neighbors("shop.main:create_app", **kwargs)
            except ValueError as exc:
                errors.append(str(exc))
        return errors

    assert len(run_with_driver(scenario)) == 3


def test_summaries_are_stored_and_searchable():
    from test_summary_service import FakeLLM, MemoryCache

    from incidentops_api.services.summary_service import Summarizer

    graph = build_graph(RepositoryAnalyzer().analyze(SAMPLE_REPO), REPO)
    cache = MemoryCache()
    asyncio.run(
        Summarizer(FakeLLM(), "fake-model", cache.load, cache.save).summarize(graph)
    )
    # A word only the LLM summary contains, to prove `summary` is indexed.
    persist = next(row for row in graph.functions if row["name"] == "persist")
    persist["summary"] = "Stores the order in the ledgerbook."

    async def scenario(driver):
        await writer.write_graph(driver, graph)
        service = GraphQueryService(driver, REPO)
        records, _, _ = await driver.execute_query(
            "MATCH (n:Function {repository: $repo}) WHERE n.summary IS NULL "
            "RETURN count(n) AS missing",
            repo=REPO,
        )
        return {
            "missing": records[0]["missing"],
            "overview": await service.get_overview(
                "shop.services.order_service:persist"
            ),
            "search": await service.search_symbols("ledgerbook"),
            "file": await service.get_neighbors(
                "shop.api.orders:create_order_handler", "imports"
            ),
        }

    result = run_with_driver(scenario)

    assert result["missing"] == 0
    assert result["overview"]["summary"] == "Stores the order in the ledgerbook."
    assert result["overview"]["summary_source"] == "llm"
    assert [row["symbol_id"] for row in result["search"]] == [
        "shop.services.order_service:persist"
    ]
    config = next(
        row for row in result["file"] if row["file"] == "src/shop/core/config.py"
    )
    assert config["summary_source"] == "llm"
    assert config["summary"].startswith("Summary of Module: shop.core.config")
