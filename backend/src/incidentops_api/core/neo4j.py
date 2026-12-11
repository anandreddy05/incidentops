from neo4j import AsyncDriver, AsyncGraphDatabase

from incidentops_api.core.config import get_settings


class Neo4jConnection:
    def __init__(self) -> None:
        self._driver: AsyncDriver | None = None

    async def connect(self) -> None:
        settings = get_settings()

        if not settings.neo4j_password:
            raise RuntimeError("NEO4J_PASSWORD is not configured")

        self._driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(
                settings.neo4j_username,
                settings.neo4j_password.get_secret_value(),
            ),
        )

        try:
            await self._driver.verify_connectivity()
        except Exception:
            await self._driver.close()
            self._driver = None
            raise

    async def close(self) -> None:
        if self._driver is not None:
            await self._driver.close()
            self._driver = None

    @property
    def driver(self) -> AsyncDriver:
        if self._driver is None:
            raise RuntimeError("Neo4j driver has not been initialized")

        return self._driver


neo4j_connection = Neo4jConnection()
