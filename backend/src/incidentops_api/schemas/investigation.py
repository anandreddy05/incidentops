"""Investigation reports, and request and response bodies for investigations."""

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

InvestigationStatus = Literal[
    "pending",
    "running",
    "completed",
    "needs_review",
    "failed",
]

ReportCategory = Literal["code", "infrastructure", "configuration", "unknown"]

# Why the agent stopped gathering evidence and wrote its report.
StopReason = Literal["finished", "token_budget", "step_limit"]


class ReportEvidence(BaseModel):
    """One piece of evidence, as cited by the agent.

    The field descriptions are part of the schema the LLM sees.
    """

    kind: Literal["code", "event", "metric"]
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
    metric: str | None = Field(
        default=None,
        description=(
            "For metric: snapshot and name as returned by query_metrics, for "
            "example during_incident.error_rate"
        ),
    )


class FunctionToChange(BaseModel):
    """Where the code has to be fixed, as named by the agent.

    Separate from the evidence, whose items often start with the place of the
    crash. The field descriptions are part of the schema the LLM sees.
    """

    file: str = Field(description="The file path as returned by a tool")
    function: str | None = Field(
        description=(
            "Name of the function, with its class for a method (Class.method); "
            "null if the code to change is outside any function"
        )
    )


class InvestigationReport(BaseModel):
    """Submit the final report of the incident investigation."""

    category: ReportCategory = Field(
        description="Where the cause is; see the category rules"
    )
    root_cause: str = Field(
        min_length=1,
        description=(
            "One or two sentences. For category code, name the faulty file and "
            "function; otherwise name the component or setting that failed and how"
        ),
    )
    function_to_change: FunctionToChange | None = Field(
        default=None,
        description=(
            "Required for category code, otherwise null. The function whose "
            "source contains the defect and has to be edited. This is not "
            "always where the exception was raised: if that function only "
            "received bad data, name the one that produced it"
        ),
    )
    confidence: float = Field(
        ge=0,
        le=1,
        description="How well the evidence supports root_cause, from 0 to 1",
    )
    evidence: list[ReportEvidence] = Field(description="Evidence for root_cause")
    suggested_actions: list[str] = Field(
        description=(
            "Short, actionable next steps. Unless the category is code: what an "
            "operator should check or restore first, not code changes"
        )
    )

    @model_validator(mode="after")
    def _function_to_change_matches_category(self) -> Self:
        """Code reports must name the function; for others there is none."""
        if self.category != "code":
            self.function_to_change = None
        elif self.function_to_change is None:
            raise ValueError("function_to_change is required for category code")
        return self


class StoredEvidence(ReportEvidence):
    """Evidence after the backend checked its reference.

    ``verified`` means the cited symbol is in the knowledge graph at that file
    and line, the cited event belongs to the incident, or the cited metric was
    returned to the agent. It says nothing about whether ``note``, which is the
    LLM's claim, is right. ``value`` is the cited metric's value as Prometheus
    reported it.
    """

    verified: bool
    value: bool | float | None = None


class StoredFunctionToChange(FunctionToChange):
    """The function to change after the backend looked it up.

    ``verified`` means the knowledge graph has this function in this file;
    ``function`` is then its qualified name. It does not mean that the defect
    really is there.
    """

    symbol_id: str | None = None
    verified: bool


class StoredReport(BaseModel):
    """The ``investigations.report`` JSON. Category, root cause and confidence
    are columns of their own. ``function_to_change`` is set for category
    ``code``; reports stored before the field existed do not have it.
    """

    function_to_change: StoredFunctionToChange | None = None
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
    ``completed`` (may go on to remediation) or ``needs_review`` (a human
    decides), ``error`` once it ``failed``. Token and cost totals cover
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
