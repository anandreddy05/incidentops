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
    incident_id: uuid.UUID


class InvestigationResponse(BaseModel):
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
