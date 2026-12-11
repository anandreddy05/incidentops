"""Connection to Neo4j, the shared knowledge graph.

One async driver per process, held by :data:`neo4j_connection`. Short
timeouts keep startup and ``/health`` responsive when Neo4j is down.
"""

import logging

from neo4j import AsyncDriver, AsyncGraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from incidentops_api.core.config import get_settings

logger = logging.getLogger(__name__)

# Keep startup and health checks fast when Neo4j is down.
CONNECTION_TIMEOUT_SECONDS = 3.0
ACQUISITION_TIMEOUT_SECONDS = 5.0


class Neo4jConnection:
    """Process-wide async Neo4j driver.

    Neo4j is optional at runtime: incident intake works without it.
    Callers check ``is_connected`` (or use ``try_connect``) instead of
    assuming the driver exists.
    """

    def __init__(self) -> None:
        self._driver: AsyncDriver | None = None

    @property
    def is_connected(self) -> bool:
        """Whether a driver exists.

        Reflects the last successful connect, not live health; ``/health`` verifies
        connectivity again.
        """
        return self._driver is not None

    async def connect(self) -> None:
        """Create the driver and verify that Neo4j answers.

        Does not check for an existing driver; callers normally use
        :meth:`try_connect`, which skips connecting when already connected. On
        failure the new driver is closed, the error propagates and the connection
        stays as it was.

        Raises:
            RuntimeError: ``NEO4J_PASSWORD`` is not configured.
            neo4j.exceptions.DriverError: Neo4j is unreachable or rejects the
                credentials (``Neo4jError`` and ``OSError`` are possible too).
        """
        settings = get_settings()

        if not settings.neo4j_password:
            raise RuntimeError("NEO4J_PASSWORD is not configured")

        driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(
                settings.neo4j_username,
                settings.neo4j_password.get_secret_value(),
            ),
            connection_timeout=CONNECTION_TIMEOUT_SECONDS,
            connection_acquisition_timeout=ACQUISITION_TIMEOUT_SECONDS,
        )

        try:
            await driver.verify_connectivity()
        except Exception:
            await driver.close()
            raise

        self._driver = driver

    async def try_connect(self) -> bool:
        """Connect if not connected. Returns whether a driver is available.

        Never raises for an unreachable or misconfigured Neo4j: the error is
        logged as a warning and ``False`` returned, so callers can degrade.
        """
        if self.is_connected:
            return True

        try:
            await self.connect()
        except (DriverError, Neo4jError, OSError, RuntimeError) as exc:
            logger.warning("Neo4j unavailable: %s", exc)
            return False

        return True

    async def close(self) -> None:
        """Close the driver, if any. Safe to call when disconnected."""
        if self._driver is not None:
            await self._driver.close()
            self._driver = None

    @property
    def driver(self) -> AsyncDriver:
        """The connected driver.

        Raises:
            RuntimeError: Not connected; check :attr:`is_connected` first.
        """
        if self._driver is None:
            raise RuntimeError("Neo4j driver has not been initialized")

        return self._driver


neo4j_connection = Neo4jConnection()
