from collections.abc import Generator

from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.db.session import SessionLocal


def get_db() -> Generator[Session]:
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def get_session_factory() -> sessionmaker[Session]:
    """Session factory for background work that outlives the request."""
    return SessionLocal
