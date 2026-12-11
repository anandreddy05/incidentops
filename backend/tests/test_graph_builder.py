"""Analysis → graph rows, on the fixture repository. No Neo4j needed."""

from pathlib import Path

import pytest

from incidentops_api.code_intelligence.analyzer import RepositoryAnalyzer
from incidentops_api.graph.builder import build_graph, search_words
from incidentops_api.graph.queries import lucene_query

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"
REPO = "sample"


@pytest.fixture(scope="module")
def graph():
    analysis = RepositoryAnalyzer().analyze(SAMPLE_REPO)
    return build_graph(analysis, REPO, commit_sha="abc123")


def by_id(rows):
    return {row["id"]: row for row in rows}


def edges(rows):
    return {(row["from"], row["to"]) for row in rows}


def test_counts(graph):
    assert graph.counts == {
        "files": 11,
        "classes": 1,
        "functions": 15,
        "contains": 11,
        "defines": 16,
        "imports": 7,
        "calls": 12,
    }
    assert graph.shadowed_definitions == 1


def test_repository_node(graph):
    assert graph.repository["id"] == REPO
    assert graph.repository["commit_sha"] == "abc123"
    assert Path(graph.repository["path"]) == SAMPLE_REPO.resolve()


def test_file_nodes_use_repo_relative_paths(graph):
    files = by_id(graph.files)
    routes = files["sample:src/shop/api/routes.py"]
    assert routes["path"] == "src/shop/api/routes.py"
    assert routes["module"] == "shop.api.routes"
    assert routes["docstring"] == "HTTP routes for orders."
    assert files["sample:tests/test_orders.py"]["module"] is None


def test_function_node_properties(graph):
    checkout = by_id(graph.functions)["sample:shop.api.routes:checkout"]
    assert checkout["symbol_id"] == "shop.api.routes:checkout"
    assert checkout["file"] == "src/shop/api/routes.py"
    assert (checkout["start_line"], checkout["end_line"]) == (12, 17)
    assert checkout["signature"] == "async def checkout(payload: dict) -> dict"
    assert checkout["docstring"].startswith("Place an order")
    assert checkout["routes"] == ["POST /orders/checkout"]
    assert checkout["is_async"] is True
    assert checkout["is_method"] is False
    assert checkout["source_hash"]
    assert checkout["search_name"] == "checkout"

    method = by_id(graph.functions)[
        "sample:shop.services.order_service:OrderService.create"
    ]
    assert method["is_method"] is True
    assert method["search_name"] == "order service create"


def test_redefinition_keeps_last_definition_canonical(graph):
    functions = by_id(graph.functions)
    canonical = functions["sample:shop.api.helpers:check"]
    shadowed = functions["sample:shop.api.helpers:check@L5"]

    assert canonical["start_line"] == 9
    assert canonical["shadowed"] is False
    assert shadowed["start_line"] == 5
    assert shadowed["shadowed"] is True


def test_defines_edges(graph):
    defines = edges(graph.defines)
    service = "sample:shop.services.order_service:OrderService"

    assert ("sample:src/shop/services/order_service.py", service) in defines
    assert (service, f"{service}.create") in defines
    assert (service, f"{service}.validate") in defines
    # Methods hang off their class, not the file.
    assert (
        "sample:src/shop/services/order_service.py",
        f"{service}.create",
    ) not in defines
    # Every symbol is defined exactly once.
    assert len({row["to"] for row in graph.defines}) == len(graph.defines)


def test_imports_edges_are_file_to_file_with_line(graph):
    imports = {(row["from"], row["to"]): row for row in graph.imports}
    edge = imports[
        ("sample:src/shop/api/orders.py", "sample:src/shop/services/order_service.py")
    ]
    assert edge["line"] == 4
    assert edge["names"] == ["OrderService", "place_order"]
    assert edge["source"] == "static"
    # `import json` is outside the repository: no edge.
    assert all(row["to"].startswith("sample:src/") for row in graph.imports)


def test_calls_edges_are_resolved_static_facts(graph):
    calls = {(row["from"], row["to"]): row for row in graph.calls}
    handler = "sample:shop.api.orders:create_order_handler"

    assert set(calls) >= {
        (handler, "sample:shop.api.helpers:parse"),
        (handler, "sample:shop.services.order_service:place_order"),
        (handler, "sample:shop.services.order_service:OrderService"),
        (
            "sample:shop.services.order_service:persist",
            "sample:shop.core.config:get_settings",
        ),
    }
    edge = calls[(handler, "sample:shop.api.helpers:parse")]
    assert edge["line"] == 16
    assert edge["file"] == "src/shop/api/orders.py"
    assert edge["source"] == "static"
    assert edge["confidence"] == 1.0
    assert edge["to_label"] == "Function"
    assert (
        calls[(handler, "sample:shop.services.order_service:OrderService")]["to_label"]
        == "Class"
    )

    # Ambiguous (`check` is defined twice) and unknown-receiver
    # (`service.create`) calls are not facts.
    targets = {to for _, to in calls}
    assert "sample:shop.api.helpers:check" not in targets
    assert (
        handler,
        "sample:shop.services.order_service:OrderService.create",
    ) not in calls


def test_build_is_deterministic():
    analysis = RepositoryAnalyzer().analyze(SAMPLE_REPO)
    first = build_graph(analysis, REPO)
    second = build_graph(analysis, REPO)
    assert (first.files, first.classes, first.functions) == (
        second.files,
        second.classes,
        second.functions,
    )
    assert (first.defines, first.imports, first.calls) == (
        second.defines,
        second.imports,
        second.calls,
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("OrderService.create_order", "order service create order"),
        ("checkout_order", "checkout order"),
        ("HTTPClient", "httpclient"),
        ("parseJSON2Body", "parse json2 body"),
    ],
)
def test_search_words(text, expected):
    assert search_words(text) == expected


def test_lucene_query_escapes_and_adds_identifier_words():
    assert lucene_query("checkout_order") == "checkout_order checkout order"
    assert lucene_query("a:b (c)") == r"a\:b \(c\) a b c"
    assert lucene_query("   ") == ""
