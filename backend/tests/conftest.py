import pytest

from incidentops_api.core.neo4j import neo4j_connection


@pytest.fixture(autouse=True)
def neo4j_unavailable(request, monkeypatch):
    """Run tests as if Neo4j were down, so the suite never needs Docker.

    Tests that need a real Neo4j are marked ``neo4j`` and keep the real
    connection.
    """
    if request.node.get_closest_marker("neo4j"):
        return

    async def unavailable() -> bool:
        return False

    monkeypatch.setattr(neo4j_connection, "try_connect", unavailable)
