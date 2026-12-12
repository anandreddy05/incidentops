"""Investigation API: a run in the background, from claim to stored report."""

import asyncio
import importlib
import uuid

import pytest
from agent_fakes import (
    CHECKOUT,
    FakeChatModel,
    FakeGraph,
    FakeMetrics,
    ai,
    ai_report,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from incidentops_api import api
from incidentops_api.agents import investigation_agent
from incidentops_api.core.config import get_settings
from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.main import app
from incidentops_api.models import Investigation
from incidentops_api.services import investigation_service
from incidentops_api.services.investigation_service import (
    claim_investigation,
    fail_interrupted_investigations,
    passes_remediation_gate,
)


@pytest.fixture
def sessions(tmp_path):
    """Sessions with a connection each, as in production.

    A run uses several threads at once: tools read while the recorder writes.
    On the single shared connection of an in-memory database, closing one
    session rolls back what another has not committed yet.
    """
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
    app.dependency_overrides[get_session_factory] = lambda: sessions

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture
def script_llm(monkeypatch):
    """A function that sets the LLM's replies and returns the fake model."""

    def script(*replies):
        model = FakeChatModel(messages=iter(replies))
        monkeypatch.setattr(api, "get_llm", lambda: model)
        monkeypatch.setattr(investigation_agent, "get_llm", lambda: model)
        return model

    return script


@pytest.fixture
def agent(script_llm, monkeypatch):
    """``script_llm``, with a fake knowledge graph."""

    async def graph_queries():
        return FakeGraph(CHECKOUT, source="def checkout(user_id):")

    monkeypatch.setattr(investigation_service, "graph_queries", graph_queries)
    return script_llm


def create_investigation(client):
    """An investigation of an incident with one event. Returns both IDs."""
    event = client.post(
        "/api/v1/events",
        json={
            "event_type": "http.server.error",
            "service": "shop",
            "message": "HTTP 500",
            "attributes": {"status_code": 500, "route": "/orders/checkout"},
        },
    )
    assert event.status_code == 201
    incident_id = client.get("/api/v1/incidents").json()[0]["id"]
    decided = client.post(
        f"/api/v1/incidents/{incident_id}/decision", json={"handled_by": "agents"}
    )
    assert decided.status_code == 200
    created = client.post(f"/api/v1/incidents/{incident_id}/investigations")
    assert created.status_code == 201
    assert created.json()["status"] == "pending"
    return created.json()["id"], event.json()["id"]


def start(client, investigation_id):
    return client.post(f"/api/v1/investigations/{investigation_id}/run")


def get(client, investigation_id):
    response = client.get(f"/api/v1/investigations/{investigation_id}")
    assert response.status_code == 200
    return response.json()


def test_run_stores_the_report_and_its_trace(client, agent, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_input_cost_per_1k", 1.0)
    monkeypatch.setattr(get_settings(), "llm_output_cost_per_1k", 2.0)
    investigation_id, event_id = create_investigation(client)
    agent(
        ai(
            calls=[
                ("get_incident_events", {}),
                ("read_symbol_source", {"symbol_id": "app.orders:checkout"}),
            ]
        ),
        ai("checkout is wrong"),
        ai_report(
            evidence=[
                {
                    "kind": "code",
                    "symbol_id": "app.orders:checkout",
                    "line": 22,
                    "note": "Reads cart.user",
                },
                {"kind": "event", "event_id": event_id, "note": "HTTP 500"},
                {"kind": "code", "symbol_id": "app.made:up", "note": "Invented"},
            ]
        ),
    )

    response = start(client, investigation_id)

    assert response.status_code == 202
    assert response.json()["status"] == "running"

    # TestClient runs background tasks before returning.
    result = get(client, investigation_id)
    assert result["status"] == "completed", result["error"]
    assert result["category"] == "code"
    assert "app/orders.py" in result["root_cause"]
    assert result["confidence"] == 0.9
    assert result["error"] is None
    assert result["started_at"] and result["completed_at"]
    report = result["report"]
    assert report["suggested_actions"] == ["Fix the attribute name."]
    assert report["stop_reason"] == "finished"
    assert [item["verified"] for item in report["evidence"]] == [True, True, False]
    assert report["evidence"][0]["file"] == "app/orders.py"
    assert report["function_to_change"] == {
        "file": "app/orders.py",
        "function": "checkout",
        "symbol_id": "app.orders:checkout",
        "verified": True,
    }

    steps = client.get(f"/api/v1/investigations/{investigation_id}/steps").json()
    assert [step["kind"] for step in steps] == ["llm", "tool", "tool", "llm", "llm"]
    assert {steps[1]["name"], steps[2]["name"]} == {
        "get_incident_events",
        "read_symbol_source",
    }
    assert event_id in steps[3]["input"]
    assert result["tokens_total"] == 360
    assert result["cost_total"] == pytest.approx(0.42)
    assert result["latency_ms"] >= 0


def test_empty_results_reach_the_model_as_text(client, agent):
    investigation_id, _ = create_investigation(client)
    symbol = {"symbol_id": "app.orders:checkout", "direction": "callers"}
    model = agent(
        # The event has no stack frames and the symbol no callers.
        ai(calls=[("find_symbols_for_frames", {}), ("get_neighbors", symbol)]),
        ai("nothing found"),
        ai_report(),
    )

    start(client, investigation_id)

    assert [m.content for m in model.prompts[1][-2:]] == ["No results"] * 2


def test_infrastructure_report_needs_review(client, agent, monkeypatch):
    metrics = FakeMetrics(target_up=True, error_rate=1.0)
    monkeypatch.setattr(investigation_service, "_metrics", lambda: metrics)
    investigation_id, event_id = create_investigation(client)
    model = agent(
        ai(calls=[("query_metrics", {})]),
        ai("The database is down"),
        ai_report(
            category="infrastructure",
            root_cause="PostgreSQL refuses connections.",
            confidence=0.95,
            evidence=[
                {
                    "kind": "metric",
                    "metric": "during_incident.error_rate",
                    "note": "Every request fails",
                },
                {"kind": "event", "event_id": event_id, "note": "HTTP 500"},
            ],
            suggested_actions=["Start PostgreSQL."],
        ),
    )

    start(client, investigation_id)

    result = get(client, investigation_id)
    assert result["status"] == "needs_review", result["error"]
    assert result["category"] == "infrastructure"
    assert result["report"]["function_to_change"] is None
    assert result["report"]["suggested_actions"] == ["Start PostgreSQL."]
    metric, event = result["report"]["evidence"]
    assert (metric["verified"], metric["value"]) == (True, 1.0)
    assert (event["verified"], event["value"]) == (True, None)
    assert '"error_rate": 1.0' in model.prompts[1][-1].content


@pytest.mark.parametrize(
    ("category", "confidence", "stop_reason", "passes"),
    [
        ("code", 0.7, "finished", True),
        ("code", 0.69, "finished", False),
        ("code", 0.95, "token_budget", False),
        ("code", 0.95, "step_limit", False),
        ("infrastructure", 0.95, "finished", False),
        ("configuration", 0.95, "finished", False),
        ("unknown", 0.95, "finished", False),
        (None, None, None, False),  # rows from before the agent
    ],
)
def test_remediation_gate(category, confidence, stop_reason, passes, monkeypatch):
    monkeypatch.setattr(get_settings(), "remediation_min_confidence", 0.7)

    assert passes_remediation_gate(category, confidence, stop_reason) is passes


def test_metrics_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "prometheus_url", "")
    assert investigation_service._metrics() is None


def test_failed_run_records_error_and_usage(client, agent):
    investigation_id, _ = create_investigation(client)
    agent(ai(calls=[("get_incident_events", {})]), ValueError("bad\x00 key"))

    assert start(client, investigation_id).status_code == 202

    result = get(client, investigation_id)
    assert result["status"] == "failed"
    assert result["error"] == "ValueError: bad key"
    assert result["report"] is result["root_cause"] is None
    assert result["tokens_total"] == 120
    assert result["completed_at"]


def test_run_that_takes_too_long_fails(client, agent, monkeypatch):
    async def hang(*args):
        await asyncio.sleep(60)

    monkeypatch.setattr(investigation_service, "RUN_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(investigation_service, "_investigate", hang)
    investigation_id, _ = create_investigation(client)
    agent()

    start(client, investigation_id)

    result = get(client, investigation_id)
    assert result["status"] == "failed"
    assert result["error"].startswith("TimeoutError")


def test_investigation_runs_only_once(client, agent):
    investigation_id, _ = create_investigation(client)
    agent(ai("done"), ai_report())

    assert start(client, investigation_id).status_code == 202
    assert start(client, investigation_id).status_code == 409
    assert get(client, investigation_id)["status"] == "completed"


def test_run_works_without_neo4j(client, script_llm):
    # conftest reports Neo4j as down.
    model = script_llm(
        ai(calls=[("search_symbols", {"query": "checkout"})]),
        ai("no graph"),
        ai_report(category="unknown", confidence=0.1),
    )
    investigation_id, _ = create_investigation(client)

    start(client, investigation_id)

    assert get(client, investigation_id)["status"] == "needs_review"
    assert "knowledge graph is unavailable" in model.prompts[1][-1].content


def test_without_an_llm_the_investigation_stays_pending(client):
    investigation_id, _ = create_investigation(client)

    response = start(client, investigation_id)

    assert response.status_code == 503
    assert "SARVAM_API_KEY" in response.json()["detail"]
    assert get(client, investigation_id)["status"] == "pending"


def test_unknown_investigation_is_404(client, agent):
    agent()
    unknown = uuid.uuid4()
    assert start(client, unknown).status_code == 404
    assert client.get(f"/api/v1/investigations/{unknown}").status_code == 404


def test_interrupted_runs_are_failed(client, sessions):
    interrupted, _ = create_investigation(client)
    pending, _ = create_investigation(client)
    with sessions() as db:
        claim_investigation(db, uuid.UUID(interrupted))

    assert fail_interrupted_investigations(sessions) == 1

    result = get(client, interrupted)
    assert (result["status"], result["error"]) == ("failed", "interrupted")
    assert get(client, pending)["status"] == "pending"


def test_startup_cleans_up_and_survives_a_missing_database(monkeypatch):
    # The package also exports a function named `main`.
    main = importlib.import_module("incidentops_api.main")
    seen = []

    def cleanup(session_factory):
        seen.append(session_factory)
        raise OperationalError("UPDATE", {}, Exception("connection refused"))

    monkeypatch.setattr(main, "fail_interrupted_investigations", cleanup)

    with TestClient(app):
        pass

    assert seen == [main.SessionLocal]


def test_rows_from_rule_based_runs_are_still_readable(client, sessions):
    investigation_id, _ = create_investigation(client)
    with sessions() as db:
        row = db.get(Investigation, uuid.UUID(investigation_id))
        row.status = "completed"
        row.summary = "Rule-based analysis"
        row.findings = [{"type": "event_summary"}]
        db.commit()

    result = get(client, investigation_id)
    assert result["findings"] == [{"type": "event_summary"}]
    assert result["report"] is result["category"] is None
