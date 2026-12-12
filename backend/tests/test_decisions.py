"""The human decision on an incident, and that no agent starts without it."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from incidentops_api import api
from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.main import app


@pytest.fixture
def started(monkeypatch):
    """Investigations that reached the background task."""
    calls = []

    async def run(investigation_id, session_factory):
        calls.append(str(investigation_id))

    async def remediate(investigation_id, session_factory):
        pass

    monkeypatch.setattr(api, "get_llm", lambda: None)
    monkeypatch.setattr(api, "run_investigation", run)
    monkeypatch.setattr(api, "remediate_if_confident", remediate)
    return calls


@pytest.fixture
def client(tmp_path, started):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = lambda: sessions
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture
def incident(client):
    """An incident as an error of a monitored service opens it."""
    client.post(
        "/api/v1/events",
        json={
            "event_type": "http.server.error",
            "service": "shop",
            "message": "HTTP 500",
            "attributes": {"status_code": 500, "route": "/orders"},
        },
    )
    (incident,) = client.get("/api/v1/incidents").json()
    return incident


def decide(client, incident, handled_by):
    return client.post(
        f"/api/v1/incidents/{incident['id']}/decision",
        json={"handled_by": handled_by},
    )


def set_status(client, incident, status):
    path = f"/api/v1/incidents/{incident['id']}"
    assert client.patch(path, json={"status": status}).status_code == 200


def run(client, incident):
    """Create an investigation and try to run it; returns its ID and the reply."""
    path = f"/api/v1/incidents/{incident['id']}/investigations"
    investigation_id = client.post(path).json()["id"]
    return investigation_id, client.post(
        f"/api/v1/investigations/{investigation_id}/run"
    )


def test_a_new_error_waits_for_a_human(client, incident, started):
    assert (incident["status"], incident["handled_by"]) == ("open", None)

    investigation_id, response = run(client, incident)

    assert response.status_code == 409
    assert "A human must approve" in response.json()["detail"]
    investigation = client.get(f"/api/v1/investigations/{investigation_id}").json()
    assert investigation["status"] == "pending"
    assert started == []


def test_approval_lets_the_agents_start(client, incident, started):
    decided = decide(client, incident, "agents").json()

    assert decided["handled_by"] == "agents"
    assert decided["decided_at"]
    assert decided["status"] == "investigating"
    # The decision alone starts nothing.
    assert started == []

    investigation_id, response = run(client, incident)

    assert response.status_code == 202
    assert started == [investigation_id]


def test_a_human_can_take_the_incident(client, incident, started):
    decide(client, incident, "agents")
    assert decide(client, incident, "human").json()["handled_by"] == "human"

    assert run(client, incident)[1].status_code == 409
    assert started == []


def test_finished_incidents_need_no_decision(client, incident, started):
    decide(client, incident, "agents")
    set_status(client, incident, "resolved")

    response = decide(client, incident, "agents")
    assert response.status_code == 409
    assert "resolved" in response.json()["detail"]
    assert run(client, incident)[1].status_code == 409
    assert started == []

    set_status(client, incident, "open")
    assert decide(client, incident, "agents").status_code == 200


def test_invalid_decisions(client, incident):
    assert decide(client, incident, "nobody").status_code == 422
    assert decide(client, {"id": uuid.uuid4()}, "human").status_code == 404
