import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TelemetryEventCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=100)
    service: str = Field(min_length=1, max_length=100)
    environment: str = Field(default="development", max_length=50)
    severity: str = Field(default="error", max_length=20)
    message: str = Field(min_length=1)
    occurred_at: datetime | None = None
    attributes: dict = Field(default_factory=dict)


class TelemetryEventResponse(BaseModel):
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
