"""Response body for repository ingestion runs."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

IngestionStatus = Literal["pending", "running", "completed", "failed"]


class RepositoryIngestionResponse(BaseModel):
    """Status of one ingestion run.

    Once completed, ``stats`` holds the node and relationship counts read back
    from Neo4j, ``shadowed_definitions``, and under ``expected`` the counts the
    builder produced, for comparison.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    repository: str
    repository_path: str
    commit_sha: str | None
    status: IngestionStatus
    stats: dict
    error: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
