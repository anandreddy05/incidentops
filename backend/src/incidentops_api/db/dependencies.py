"""FastAPI dependencies that provide database sessions."""

from collections.abc import Generator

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


def get_session_factory() -> sessionmaker[Session]:
    """Session factory for background work that outlives the request."""
    return SessionLocal
