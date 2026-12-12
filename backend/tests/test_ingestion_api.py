"""`POST /api/v1/repositories/ingest`: status in Postgres (SQLite here),
graph writing faked. Writing to real Neo4j is in test_graph_neo4j.py."""

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from incidentops_api.core import llm as llm_module
from incidentops_api.core.config import get_settings
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.graph import writer
from incidentops_api.main import app
from incidentops_api.services.step_recorder import RUN_SUMMARY, list_steps

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


@pytest.fixture
def client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = lambda: TestingSessionLocal
    monkeypatch.setattr(get_settings(), "evidence_repo_path", SAMPLE_REPO)

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


class FakeDriver:
    async def close(self) -> None:
        pass


@pytest.fixture
def fake_neo4j(monkeypatch):
    """Neo4j 'connected'; `write_graph` records the graph instead of writing."""
    written = []

    async def connected() -> bool:
        return True

    async def fake_write_graph(driver, graph):
        written.append(graph)
        return {"repositories": 1, **graph.counts}

    monkeypatch.setattr(neo4j_connection, "try_connect", connected)
    monkeypatch.setattr(neo4j_connection, "_driver", FakeDriver())
    monkeypatch.setattr(writer, "write_graph", fake_write_graph)
    return written


def test_ingest_runs_in_background_and_records_status(client, fake_neo4j):
    response = client.post("/api/v1/repositories/ingest")

    assert response.status_code == 202
    body = response.json()
    assert body["repository"] == "sample_repo"
    assert body["status"] == "pending"
    assert Path(body["repository_path"]) == SAMPLE_REPO.resolve()

    # TestClient runs background tasks before returning.
    status = client.get(f"/api/v1/repositories/ingestions/{body['id']}").json()
    assert status["status"] == "completed", status["error"]
    assert status["started_at"] and status["completed_at"]
    assert status["stats"]["functions"] == 15
    assert status["stats"]["calls"] == 12
    assert status["stats"]["shadowed_definitions"] == 1
    assert status["stats"]["expected"]["files"] == 11
    # No API key in tests: docstring summaries only, reason recorded.
    summaries = status["stats"]["summaries"]
    assert summaries["enabled"] is False
    assert "SARVAM_API_KEY" in summaries["error"]
    assert summaries["from_docstring"] == 2
    assert summaries["llm_calls"] == 0

    assert len(fake_neo4j) == 1
    assert fake_neo4j[0].repository["id"] == "sample_repo"


def test_second_ingest_reuses_cached_summaries(client, fake_neo4j, monkeypatch):
    from test_summary_service import FakeLLM

    llm = FakeLLM()
    monkeypatch.setattr(llm_module, "get_llm", lambda: llm)

    first_id = client.post("/api/v1/repositories/ingest").json()["id"]
    first = client.get(f"/api/v1/repositories/ingestions/{first_id}").json()
    summaries = first["stats"]["summaries"]
    assert first["status"] == "completed", first["error"]
    assert summaries["enabled"] is True
    assert summaries["failed"] == 0
    assert summaries["llm_calls"] == summaries["generated"] > 0
    assert summaries["input_tokens"] == 100 * summaries["llm_calls"]
    # Summary calls get their own output cap and, on Sarvam, low reasoning.
    assert llm.bound == {"max_tokens": 8192, "reasoning_effort": "low"}
    calls = len(llm.prompts)
    graph = fake_neo4j[0]
    assert all(row["summary"] for row in (*graph.classes, *graph.functions))

    second_id = client.post("/api/v1/repositories/ingest").json()["id"]
    second = client.get(f"/api/v1/repositories/ingestions/{second_id}").json()
    summaries = second["stats"]["summaries"]
    assert summaries["llm_calls"] == 0
    assert summaries["from_cache"] == first["stats"]["summaries"]["generated"]
    assert len(llm.prompts) == calls
    assert all(row["summary"] for row in fake_neo4j[1].functions)


def test_summary_llm_calls_are_traced(client, fake_neo4j, monkeypatch):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    model = GenericFakeChatModel(
        messages=iter(lambda: AIMessage("Does one thing in the shop."), None)
    )
    monkeypatch.setattr(llm_module, "get_llm", lambda: model)

    run_id = client.post("/api/v1/repositories/ingest").json()["id"]
    run = client.get(f"/api/v1/repositories/ingestions/{run_id}").json()
    assert run["status"] == "completed", run["error"]

    with app.dependency_overrides[get_session_factory]()() as db:
        steps = list_steps(db, RUN_SUMMARY, uuid.UUID(run_id))
    calls = run["stats"]["summaries"]["llm_calls"]
    assert [step.seq for step in steps] == list(range(1, calls + 1))
    assert calls > 0
    assert all(step.output == "Does one thing in the shop." for step in steps)


def test_ingest_failure_is_recorded(client, fake_neo4j, monkeypatch):
    async def broken(driver, graph):
        raise RuntimeError("graph write failed")

    monkeypatch.setattr(writer, "write_graph", broken)

    body = client.post("/api/v1/repositories/ingest").json()
    status = client.get(f"/api/v1/repositories/ingestions/{body['id']}").json()

    assert status["status"] == "failed"
    assert status["error"] == "RuntimeError: graph write failed"
    assert status["completed_at"]


def test_ingest_without_neo4j_returns_503(client):
    response = client.post("/api/v1/repositories/ingest")

    assert response.status_code == 503
    assert response.json()["detail"] == "Neo4j is unavailable"


def test_ingest_without_repository_path_returns_503(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "evidence_repo_path", None)

    response = client.post("/api/v1/repositories/ingest")

    assert response.status_code == 503
    assert "EVIDENCE_REPO_PATH" in response.json()["detail"]


def test_unknown_ingestion_returns_404(client):
    response = client.get(
        "/api/v1/repositories/ingestions/00000000-0000-0000-0000-000000000000"
    )
    assert response.status_code == 404
