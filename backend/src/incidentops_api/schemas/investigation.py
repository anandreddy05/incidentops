"""Investigation reports, and request and response bodies for investigations."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

InvestigationStatus = Literal[
    "pending",
    "running",
    "completed",
    "failed",
]

ReportCategory = Literal["code", "infrastructure", "configuration", "unknown"]

# Why the agent stopped gathering evidence and wrote its report.
StopReason = Literal["finished", "token_budget", "step_limit"]


class ReportEvidence(BaseModel):
    """One piece of evidence, as cited by the agent.

    The field descriptions are part of the schema the LLM sees.
    """

    kind: Literal["code", "event"]
    note: str = Field(description="What this shows, in one sentence")
    symbol_id: str | None = Field(
        default=None,
        description="For code: the symbol_id exactly as returned by a tool",
    )
    file: str | None = Field(
        default=None, description="For code: the file path as returned by a tool"
    )
    line: int | None = Field(
        default=None, description="For code: the line number that matters most"
    )
    event_id: str | None = Field(
        default=None,
        description="For event: the event_id exactly as returned by a tool",
    )


class InvestigationReport(BaseModel):
    """Submit the final report of the incident investigation."""

    category: ReportCategory = Field(
        description="Where the cause is; see the category rules"
    )
    root_cause: str = Field(
        min_length=1,
        description=(
            "One or two sentences. For category code, name the faulty file and function"
        ),
    )
    confidence: float = Field(
        ge=0,
        le=1,
        description="How well the evidence supports root_cause, from 0 to 1",
    )
    evidence: list[ReportEvidence] = Field(
        description=(
            "Evidence for root_cause. For category code, the first item is the "
            "function that has to change"
        )
    )
    suggested_actions: list[str] = Field(description="Short, actionable next steps")


class StoredEvidence(ReportEvidence):
    """Evidence after the backend checked its reference.

    ``verified`` means the cited symbol is in the knowledge graph at that file
    and line, or the cited event belongs to the incident. It says nothing
    about whether ``note``, which is the LLM's claim, is right.
    """

    verified: bool


class StoredReport(BaseModel):
    """The ``investigations.report`` JSON. Category, root cause and confidence
    are columns of their own.
    """

    evidence: list[StoredEvidence]
    suggested_actions: list[str]
    stop_reason: StopReason


class InvestigationCreate(BaseModel):
    """Body for creating an investigation. Unused: the API takes the incident ID
    from the URL path.
    """

    incident_id: uuid.UUID


class InvestigationResponse(BaseModel):
    """An investigation and its result.

    The report fields (``category`` to ``report``) are set once the run is
    ``completed``, ``error`` once it ``failed``. Token and cost totals cover
    the LLM calls recorded in the run's steps. ``summary`` and ``findings``
    are only filled on runs older than the agent.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    incident_id: uuid.UUID
    status: InvestigationStatus
    category: ReportCategory | None
    root_cause: str | None
    confidence: float | None
    report: StoredReport | None
    error: str | None
    tokens_total: int | None
    cost_total: float | None
    latency_ms: int | None
    summary: str | None
    findings: list
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
