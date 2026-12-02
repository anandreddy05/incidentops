import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from incidentops_api.api import router as incidents_router
from incidentops_api.core.config import get_settings
from incidentops_api.core.logging import configure_logging

settings = get_settings()
configure_logging(settings.log_level)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("IncidentOps API starting")
    yield
    logger.info("IncidentOps API shutting down")


app = FastAPI(
    title=settings.app_name,
    description="AI-powered incident investigation and resolution platform",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(incidents_router)


@app.get("/health", tags=["Health"])
def health_check() -> dict[str, str]:
    logger.info("Health check requested")
    return {"status": "ok"}
