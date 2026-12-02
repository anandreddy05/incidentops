import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class IncidentCreate(BaseModel):
    title: str
    description: str | None = None
    severity: str = "medium"
    source: str = "unknown"
    

class IncidentUpdate(BaseModel):
    status: Literal["open", "investigating", "resolved", "closed"] | None = None


class IncidentResponse(BaseModel):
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
