"""Request and response bodies for telemetry events."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TelemetryEventCreate(BaseModel):
    """An event sent by an instrumented service to ``POST /api/v1/events``.

    ``attributes`` is free-form. Keys the backend interprets: ``status_code``
    (an integer from 500 to 599 groups the event into an incident), ``route`` or
    ``path`` and ``exception_type`` (the incident fingerprint), and
    ``stack_frames`` (a list of ``{file, line, function}``, normalized on intake).
    """

    event_type: str = Field(min_length=1, max_length=100)
    service: str = Field(min_length=1, max_length=100)
    environment: str = Field(default="development", max_length=50)
    severity: str = Field(default="error", max_length=20)
    message: str = Field(min_length=1)
    occurred_at: datetime | None = None
    attributes: dict = Field(default_factory=dict)


class TelemetryEventResponse(BaseModel):
    """A stored event. ``attributes`` also holds ``normalized_stack_frames`` when
    the event carried ``stack_frames``.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_type: str
    service: str
    environment: str
    severity: str
    message: str
    occurred_at: datetime | None
    attributes: dict
    received_at: datetime
