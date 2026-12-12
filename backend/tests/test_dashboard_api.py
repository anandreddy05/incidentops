"""Endpoints made for the dashboard: report snippets and the metrics summary."""

import uuid

import pytest
from agent_fakes import CHECKOUT, FakeGraph
from fastapi.testclient import TestClient
from neo4j.exceptions import ServiceUnavailable
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db
from incidentops_api.main import app
from incidentops_api.models import Incident, Investigation
from incidentops_api.services import investigation_service

SOURCE = "def checkout(user_id):\n    return cart.user"
TOTAL = {**CHECKOUT, "symbol_id": "app.orders:total", "qualified_name": "total"}


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture
def client(sessions):
    def override_get_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def use_graph(monkeypatch):
    def use(graph):
        async def graph_queries():
            return graph

        monkeypatch.setattr(investigation_service, "_graph_queries", graph_queries)

    return use


def add_investigation(sessions, **values):
    with sessions() as db:
        incident = Incident(title="HTTP 500")
        db.add(incident)
        db.flush()
        investigation = Investigation(
            incident_id=incident.id, **{"findings": [], **values}
        )
        db.add(investigation)
        db.commit()
        return investigation.id


def code(symbol_id, verified=True):
    return {
        "kind": "code",
        "note": "n",
        "symbol_id": symbol_id,
        "file": "app/orders.py",
        "verified": verified,
    }


def report(*evidence, change="app.orders:checkout"):
    return {
        "function_to_change": {
            "file": "app/orders.py",
            "function": "checkout",
            "symbol_id": change,
            "verified": change is not None,
        },
        "evidence": list(evidence),
        "suggested_actions": [],
        "stop_reason": "finished",
    }


def snippets(client, investigation_id):
    return client.get(f"/api/v1/investigations/{investigation_id}/snippets")


def test_snippets_of_the_verified_symbols(client, sessions, use_graph):
    use_graph(FakeGraph(CHECKOUT, TOTAL, source=SOURCE))
    investigation_id = add_investigation(
        sessions,
        report=report(
            code("app.orders:total"),
            code("app.orders:checkout"),  # also the function to change
            code("app.orders:gone"),  # no longer in the graph
            {"kind": "event", "event_id": "1", "note": "n", "verified": True},
        ),
    )

    response = snippets(client, investigation_id)

    assert response.status_code == 200
    first, second = response.json()
    assert first == {
        "symbol_id": "app.orders:checkout",
        "file": "app/orders.py",
        "start_line": 10,
        "end_line": 40,
        "source": SOURCE,
        "truncated": False,
    }
    assert second["symbol_id"] == "app.orders:total"


def test_unverified_symbols_are_not_read(client, sessions, use_graph):
    use_graph(FakeGraph(CHECKOUT, source=SOURCE))
    investigation_id = add_investigation(
        sessions,
        report=report(code("app.orders:checkout", verified=False), change=None),
    )

    assert snippets(client, investigation_id).json() == []


def test_long_source_is_cut_at_a_whole_line(client, sessions, use_graph, monkeypatch):
    monkeypatch.setattr(investigation_service, "MAX_SNIPPET_CHARS", 30)
    use_graph(FakeGraph(CHECKOUT, source=SOURCE))
    investigation_id = add_investigation(sessions, report=report())

    (snippet,) = snippets(client, investigation_id).json()

    assert snippet["source"] == "def checkout(user_id):"
    assert snippet["truncated"] is True


def test_unreadable_file_is_left_out(client, sessions, use_graph):
    class Gone(FakeGraph):
        async def get_source(self, symbol_id):
            raise FileNotFoundError(symbol_id)

    use_graph(Gone(CHECKOUT))
    investigation_id = add_investigation(sessions, report=report())

    assert snippets(client, investigation_id).json() == []


def test_snippets_need_the_graph(client, sessions, use_graph):
    investigation_id = add_investigation(sessions, report=report())
    without_report = add_investigation(sessions)

    # conftest reports Neo4j as down.
    assert snippets(client, investigation_id).status_code == 503
    assert snippets(client, without_report).json() == []
    assert snippets(client, uuid.uuid4()).status_code == 404

    class Lost(FakeGraph):
        async def get_source(self, symbol_id):
            raise ServiceUnavailable("connection lost")

    use_graph(Lost(CHECKOUT))
    assert snippets(client, investigation_id).status_code == 503


def test_metrics_summary(client, sessions):
    usage = [
        ("completed", "code", 100, 0.5, 1_000),
        ("needs_review", "infrastructure", 300, 0.0, 3_000),  # no prices set
        ("failed", None, 200, 1.5, 2_000),
        ("failed", None, None, None, None),  # interrupted
        ("pending", None, None, None, None),
    ]
    for status, category, tokens, cost, latency in usage:
        add_investigation(
            sessions,
            status=status,
            category=category,
            tokens_total=tokens,
            cost_total=cost,
            latency_ms=latency,
        )

    response = client.get("/api/v1/metrics/summary")

    assert response.status_code == 200
    assert response.json() == {
        "investigations": 5,
        "by_status": {"completed": 1, "needs_review": 1, "failed": 2, "pending": 1},
        "by_category": {"code": 1, "infrastructure": 1},
        "measured_runs": 3,
        "tokens_total": 600,
        "tokens_avg": 200.0,
        "priced_runs": 2,
        "cost_total": 2.0,
        "cost_avg": 1.0,
        "latency_ms_p50": 2_000,
        "latency_ms_p95": 3_000,
    }


def test_metrics_summary_without_investigations(client):
    summary = client.get("/api/v1/metrics/summary").json()

    assert summary["investigations"] == summary["tokens_total"] == 0
    assert summary["by_status"] == summary["by_category"] == {}
    assert summary["tokens_avg"] is summary["cost_total"] is None
    assert summary["latency_ms_p50"] is None
