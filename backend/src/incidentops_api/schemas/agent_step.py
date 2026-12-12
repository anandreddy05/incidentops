"""Response body for agent execution traces."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class AgentStepResponse(BaseModel):
    """One LLM or tool call of a run.

    ``input`` and ``output`` are truncated. Token counts and cost are ``null``
    for tool calls and when the provider reported no usage.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    seq: int
    kind: Literal["llm", "tool"]
    name: str
    input: str
    output: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    latency_ms: int
    error: str | None
    created_at: datetime
