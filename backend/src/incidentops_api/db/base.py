"""Declarative base shared by every SQLAlchemy model."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class of all ORM models.

    Its metadata is Alembic's autogenerate target (``migrations/env.py``) and is
    used by the API tests to create the schema in SQLite.
    """
