"""Process-wide SQLAlchemy engine and session factory for PostgreSQL.

Both are built once, at import time, from ``DATABASE_URL``. ``pool_pre_ping``
tests a pooled connection before handing it out, so connections dropped by a
Postgres restart are replaced instead of failing a request. Sessions are
synchronous (psycopg 3); async code calls them through ``run_in_threadpool``.
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from incidentops_api.core.config import get_settings

settings = get_settings()

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)
