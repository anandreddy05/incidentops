"""Request and response bodies for incidents."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class IncidentCreate(BaseModel):
    """A manually created incident. ``severity`` and ``source`` are free text."""

    title: str
    description: str | None = None
    severity: str = "medium"
    source: str = "unknown"


class IncidentUpdate(BaseModel):
    """Partial update: only the fields sent change. Only ``status`` is editable."""

    status: Literal["open", "investigating", "resolved", "closed"] | None = None


class IncidentResponse(BaseModel):
    """An incident. ``event_count`` counts the events grouped into it (``1`` for a
    manually created incident).
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    description: str | None
    status: str
    severity: str
    source: str
    event_count: int
    created_at: datetime
    updated_at: datetime
