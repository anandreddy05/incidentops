"""Request and response bodies for investigations."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

InvestigationStatus = Literal[
    "pending",
    "running",
    "completed",
    "failed",
]


class InvestigationCreate(BaseModel):
    """Body for creating an investigation. Unused: the API takes the incident ID
    from the URL path.
    """

    incident_id: uuid.UUID


class InvestigationResponse(BaseModel):
    """An investigation and its result.

    ``findings`` is a list of dicts with ``type``, ``description``,
    ``evidence_event_ids`` and, except for ``missing_telemetry``, ``evidence``.
    The rule-based run never sets ``root_cause``.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: uuid.UUID
    status: InvestigationStatus
    summary: str | None
    root_cause: str | None
    findings: list
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
