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


def test_create_incident(client):
    response = client.post(
        "/api/v1/incidents",
        json={
            "title": "Test incident",
            "description": "Created during automated testing",
            "severity": "high",
            "source": "test",
        },
    )

    assert response.status_code == 201

    data = response.json()
    assert data["title"] == "Test incident"
    assert data["severity"] == "high"
    assert data["status"] == "open"


def test_list_incidents(client):
    client.post(
        "/api/v1/incidents",
        json={
            "title": "Incident for list test",
            "description": "Testing the list endpoint",
            "severity": "medium",
            "source": "test",
        },
    )

    response = client.get("/api/v1/incidents")

    assert response.status_code == 200

    incidents = response.json()
    assert len(incidents) == 1
    assert incidents[0]["title"] == "Incident for list test"


def test_get_incident_by_id(client):
    create_response = client.post(
        "/api/v1/incidents",
        json={
            "title": "Incident detail test",
            "description": "Testing get by ID",
            "severity": "high",
            "source": "test",
        },
    )

    incident_id = create_response.json()["id"]

    response = client.get(f"/api/v1/incidents/{incident_id}")

    assert response.status_code == 200
    assert response.json()["id"] == incident_id
    assert response.json()["title"] == "Incident detail test"


def test_update_incident_status(client):
    create_response = client.post(
        "/api/v1/incidents",
        json={
            "title": "Incident status test",
            "description": "Testing status update",
            "severity": "medium",
            "source": "test",
        },
    )

    incident_id = create_response.json()["id"]

    response = client.patch(
        f"/api/v1/incidents/{incident_id}",
        json={"status": "investigating"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "investigating"


def test_get_nonexistent_incident_returns_404(client):
    incident_id = "00000000-0000-0000-0000-000000000000"

    response = client.get(f"/api/v1/incidents/{incident_id}")

    assert response.status_code == 404
    assert response.json()["detail"] == "Incident not found"


def test_ingest_telemetry_event(client):
    response = client.post(
        "/api/v1/events",
        json={
            "event_type": "http.server.error",
            "service": "incidentops-lab",
            "environment": "development",
            "severity": "error",
            "message": "Checkout API returned HTTP 500",
            "attributes": {
                "path": "/orders/test-order-id",
                "method": "GET",
                "status_code": 500,
            },
        },
    )

    assert response.status_code == 201

    data = response.json()
    assert data["event_type"] == "http.server.error"
    assert data["service"] == "incidentops-lab"
    assert data["severity"] == "error"
    assert data["attributes"]["status_code"] == 500
    assert data["id"] is not None
    assert data["received_at"] is not None


def test_ingest_invalid_telemetry_event_returns_422(client):
    response = client.post(
        "/api/v1/events",
        json={
            "event_type": "",
            "service": "incidentops-lab",
            "message": "",
        },
    )

    assert response.status_code == 422


@pytest.fixture
def lab_repo(tmp_path, monkeypatch):
    from incidentops_api import api
    from incidentops_api.core.config import Settings

    root = tmp_path / "lab"
    service = root / "backend/src/shop_api/services/orders.py"
    service.parent.mkdir(parents=True)
    service.write_text("def checkout():\n    raise ValueError\n")
    settings = Settings(evidence_repo_path=root)
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    return root


def _error_event(lab_repo, exception_type, route="/api/v1/orders/checkout"):
    return {
        "event_type": "http.server.error",
        "service": "incidentops-lab",
        "message": "HTTP 500 response from IncidentOps Lab",
        "attributes": {
            "route": route,
            "status_code": 500,
            "exception_type": exception_type,
            "exception_message": "boom",
            "stack_frames": [
                {
                    "file": "/usr/lib/python3.13/site-packages/starlette/routing.py",
                    "line": 74,
                    "function": "app",
                },
                {
                    "file": str(lab_repo / "backend/src/shop_api/services/orders.py"),
                    "line": 2,
                    "function": "checkout",
                },
            ],
        },
    }


def test_ingested_event_carries_normalized_frames(client, lab_repo):
    response = client.post("/api/v1/events", json=_error_event(lab_repo, "ValueError"))

    assert response.status_code == 201
    attributes = response.json()["attributes"]
    assert attributes["normalized_stack_frames"] == [
        {
            "file": "backend/src/shop_api/services/orders.py",
            "line": 2,
            "function": "checkout",
        }
    ]
    assert len(attributes["stack_frames"]) == 2

    incidents = client.get("/api/v1/incidents").json()
    assert len(incidents) == 1
    assert incidents[0]["title"] == "incidentops-lab: HTTP 500 error (ValueError)"
    assert "site-packages" not in incidents[0]["description"]
    assert "normalized_stack_frames" in incidents[0]["description"]

    events = client.get(f"/api/v1/incidents/{incidents[0]['id']}/events").json()
    assert events[0]["attributes"]["normalized_stack_frames"][0]["function"] == (
        "checkout"
    )


def test_different_exceptions_on_one_route_create_different_incidents(client, lab_repo):
    client.post("/api/v1/events", json=_error_event(lab_repo, "ValueError"))
    client.post("/api/v1/events", json=_error_event(lab_repo, "ValueError"))
    client.post("/api/v1/events", json=_error_event(lab_repo, "KeyError"))

    incidents = client.get("/api/v1/incidents").json()
    counts = {incident["title"]: incident["event_count"] for incident in incidents}
    assert counts == {
        "incidentops-lab: HTTP 500 error (ValueError)": 2,
        "incidentops-lab: HTTP 500 error (KeyError)": 1,
    }
