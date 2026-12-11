import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db
from incidentops_api.main import app


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(bind=engine)

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture(autouse=True)
def stub_source_search(monkeypatch):
    monkeypatch.setattr(
        "incidentops_api.services.investigation_service.search_source_code",
        lambda query, max_results=10: [],
    )


def create_incident(client):
    response = client.post(
        "/api/v1/incidents",
        json={
            "title": "Investigation test incident",
            "description": "Created for investigation testing",
            "severity": "high",
            "source": "test",
        },
    )

    assert response.status_code == 201
    return response.json()["id"]


def create_investigation(client, incident_id):
    response = client.post(f"/api/v1/incidents/{incident_id}/investigations")

    assert response.status_code == 201
    return response.json()["id"]


def test_investigation_with_no_events_reports_missing_telemetry(client):
    incident_id = create_incident(client)
    investigation_id = create_investigation(client, incident_id)

    response = client.post(f"/api/v1/investigations/{investigation_id}/run")

    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "completed"
    assert data["incident_id"] == incident_id

    assert any(finding["type"] == "missing_telemetry" for finding in data["findings"])


def test_investigation_includes_http_500_evidence(client):
    event_payload = {
        "event_type": "http.server.error",
        "service": "investigation-test-service",
        "environment": "test",
        "severity": "error",
        "message": "Test HTTP 500 error",
        "attributes": {
            "method": "GET",
            "path": "/test-investigation",
            "route": "/test-investigation",
            "status_code": 500,
        },
    }

    first_event = client.post(
        "/api/v1/events",
        json=event_payload,
    )
    assert first_event.status_code == 201

    second_event = client.post(
        "/api/v1/events",
        json=event_payload,
    )
    assert second_event.status_code == 201

    incidents_response = client.get("/api/v1/incidents")
    assert incidents_response.status_code == 200

    incidents = incidents_response.json()
    matching_incidents = [
        incident
        for incident in incidents
        if incident["source"] == "investigation-test-service"
        or "investigation-test-service" in incident["title"]
    ]

    # The telemetry ingestion endpoint creates an incident
    # automatically for HTTP 500 events.
    assert matching_incidents

    incident_id = matching_incidents[0]["id"]
    investigation_id = create_investigation(client, incident_id)

    response = client.post(f"/api/v1/investigations/{investigation_id}/run")

    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "completed"

    http_finding = next(
        finding for finding in data["findings"] if finding["type"] == "http_5xx"
    )

    assert len(http_finding["evidence_event_ids"]) == 2
    assert len(http_finding["evidence"]) == 2

    for evidence in http_finding["evidence"]:
        assert evidence["event_type"] == "http.server.error"
        assert evidence["service"] == "investigation-test-service"
        assert evidence["attributes"]["status_code"] == 500
        assert evidence["attributes"]["route"] == "/test-investigation"
        assert evidence["received_at"] is not None

        # occurred_at is optional; serialization must not crash.
        assert evidence["occurred_at"] is None


def test_completed_investigation_cannot_run_again(client):
    incident_id = create_incident(client)
    investigation_id = create_investigation(client, incident_id)

    first_response = client.post(f"/api/v1/investigations/{investigation_id}/run")
    assert first_response.status_code == 200

    second_response = client.post(f"/api/v1/investigations/{investigation_id}/run")

    assert second_response.status_code == 409


def test_investigation_includes_source_code_evidence(
    client,
    monkeypatch,
):
    source_match = {
        "file": "src/app.py",
        "line": 42,
        "snippet": "raise RuntimeError('database unavailable')",
    }

    def fake_source_search(query, max_results=10):
        if query == "Investigation test incident":
            return [source_match]
        return []

    monkeypatch.setattr(
        "incidentops_api.services.investigation_service.search_source_code",
        fake_source_search,
    )

    incident_id = create_incident(client)
    investigation_id = create_investigation(client, incident_id)

    response = client.post(f"/api/v1/investigations/{investigation_id}/run")

    assert response.status_code == 200

    data = response.json()

    source_finding = next(
        finding
        for finding in data["findings"]
        if finding["type"] == "source_code_evidence"
    )

    assert source_finding["evidence"] == [source_match]
    assert data["root_cause"] is None
