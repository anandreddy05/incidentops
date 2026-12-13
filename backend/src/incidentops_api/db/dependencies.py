"""FastAPI dependencies that provide database sessions."""

from collections.abc import Generator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.db.session import SessionLocal


def get_db() -> Generator[Session]:
    """Yield one session per request and close it when the request ends.

    Nothing is committed here: handlers commit explicitly, and closing a session
    with an uncommitted transaction rolls it back.
    """
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


# Closed when the handler returns. By default FastAPI would close it only after
# the request's background tasks, so an agent run would hold a connection and an
# open transaction until it ends. LangGraph's first-time setup waits for all open
# transactions (``CREATE INDEX CONCURRENTLY``), so a fix would never start.
DatabaseSession = Annotated[Session, Depends(get_db, scope="function")]


def get_session_factory() -> sessionmaker[Session]:
    """Session factory for background work that outlives the request."""
    return SessionLocal
