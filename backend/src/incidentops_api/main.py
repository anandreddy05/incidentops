import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from sqlalchemy import text

from incidentops_api.api import router as incidents_router
from incidentops_api.core.config import get_settings
from incidentops_api.core.logging import configure_logging
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.session import engine

settings = get_settings()
configure_logging(settings.log_level)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("IncidentOps API starting")

    try:
        await neo4j_connection.connect()
        logger.info("Neo4j connection established")

        yield

    except Exception:
        logger.exception("Application startup or runtime failed")
        raise

    finally:
        await neo4j_connection.close()
        logger.info("Neo4j connection closed")
        logger.info("IncidentOps API shutting down")


app = FastAPI(
    title=settings.app_name,
    description="AI-powered incident investigation and resolution platform",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(incidents_router)


@app.get("/health", tags=["Health"])
async def health_check() -> dict:
    dependencies = {}

    # PostgreSQL health check
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        dependencies["postgresql"] = "healthy"
    except Exception:
        logger.exception("PostgreSQL health check failed")
        dependencies["postgresql"] = "unhealthy"

    # Neo4j health check
    try:
        async with neo4j_connection.driver.session() as session:
            await session.run("RETURN 1")
        dependencies["neo4j"] = "healthy"
    except Exception:
        logger.exception("Neo4j health check failed")
        dependencies["neo4j"] = "unhealthy"

    is_healthy = all(value == "healthy" for value in dependencies.values())

    if not is_healthy:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": "unhealthy",
                "dependencies": dependencies,
            },
        )

    return {
        "status": "healthy",
        "dependencies": dependencies,
    }
