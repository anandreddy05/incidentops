"""ASGI application: wiring, lifespan and the ``/health`` endpoint.

Importing this module reads settings and configures JSON logging. Business
routes live in :mod:`incidentops_api.api` under ``/api/v1``.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from incidentops_api.api import router as incidents_router
from incidentops_api.core.config import get_settings
from incidentops_api.core.logging import configure_logging
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.session import SessionLocal, engine
from incidentops_api.services.investigation_service import (
    fail_interrupted_investigations,
)
from incidentops_api.services.remediation_service import (
    fail_interrupted_remediations,
)

settings = get_settings()
configure_logging(settings.log_level)

logger = logging.getLogger(__name__)

NEO4J_HEALTH_TIMEOUT_SECONDS = 3.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Connect to Neo4j on startup and close the driver on shutdown.

    A failed connection does not stop startup: the API serves without graph
    features until a later ``try_connect`` (from ``/health``, ingestion or an
    investigation) succeeds. Investigations and remediations that a previous
    process left unfinished are cleaned up; those that await review stay paused.
    """
    logger.info("IncidentOps API starting")

    try:
        for kind, fail_interrupted in (
            ("investigation", fail_interrupted_investigations),
            ("remediation", fail_interrupted_remediations),
        ):
            interrupted = await run_in_threadpool(fail_interrupted, SessionLocal)
            if interrupted:
                logger.warning("Cleaned up %d interrupted %s(s)", interrupted, kind)
    except SQLAlchemyError:
        # Start anyway, so that /health can report the database as down.
        logger.exception("Could not check for interrupted runs")

    # Neo4j is optional: intake and investigations work without it,
    # and /health reports the graph as unavailable.
    if await neo4j_connection.try_connect():
        logger.info("Neo4j connection established")
    else:
        logger.warning("Starting without Neo4j; knowledge graph features disabled")

    try:
        yield
    finally:
        await neo4j_connection.close()
        logger.info("IncidentOps API shutting down")


app = FastAPI(
    title=settings.app_name,
    description="AI-powered incident investigation and resolution platform",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(incidents_router)


def check_postgres() -> bool:
    """Blocking check; call it off the event loop."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        logger.exception("PostgreSQL health check failed")
        return False

    return True


async def check_neo4j() -> bool:
    """Reconnects if needed, so Neo4j can be started after the API."""
    try:
        async with asyncio.timeout(NEO4J_HEALTH_TIMEOUT_SECONDS):
            if not await neo4j_connection.try_connect():
                return False
            await neo4j_connection.driver.verify_connectivity()
    except TimeoutError:
        logger.warning("Neo4j health check timed out")
        return False
    except Exception:
        logger.exception("Neo4j health check failed")
        return False

    return True


@app.get("/health", tags=["Health"])
async def health_check(response: Response) -> dict:
    """Report the health of the API and its dependencies.

    PostgreSQL is required: when it is down the response is ``503`` with status
    ``unhealthy``. Neo4j is optional: when it is down the status is ``degraded``
    with ``200``. Each check catches its own errors.
    """
    postgres_ok = await run_in_threadpool(check_postgres)
    neo4j_ok = await check_neo4j()

    dependencies = {
        "postgresql": "healthy" if postgres_ok else "unhealthy",
        "neo4j": "healthy" if neo4j_ok else "unavailable",
    }

    if not postgres_ok:
        # PostgreSQL is required; the API cannot serve requests without it.
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        overall = "unhealthy"
    elif not neo4j_ok:
        overall = "degraded"
    else:
        overall = "healthy"

    return {"status": overall, "dependencies": dependencies}
