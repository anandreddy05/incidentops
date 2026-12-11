import importlib

import pytest
from fastapi.testclient import TestClient

from incidentops_api.main import app

# The package also exports a stub function named `main`, so import the
# module explicitly.
main = importlib.import_module("incidentops_api.main")


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_health_degraded_when_neo4j_unavailable(client, monkeypatch) -> None:
    monkeypatch.setattr(main, "check_postgres", lambda: True)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "degraded",
        "dependencies": {"postgresql": "healthy", "neo4j": "unavailable"},
    }


def test_health_healthy_when_all_dependencies_up(client, monkeypatch) -> None:
    async def neo4j_up() -> bool:
        return True

    monkeypatch.setattr(main, "check_postgres", lambda: True)
    monkeypatch.setattr(main, "check_neo4j", neo4j_up)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "dependencies": {"postgresql": "healthy", "neo4j": "healthy"},
    }


def test_health_unhealthy_when_postgres_down(client, monkeypatch) -> None:
    monkeypatch.setattr(main, "check_postgres", lambda: False)

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"
    assert response.json()["dependencies"]["postgresql"] == "unhealthy"


def test_app_starts_without_neo4j(client) -> None:
    assert main.neo4j_connection.is_connected is False
