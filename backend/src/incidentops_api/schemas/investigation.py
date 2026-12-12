"""Investigation reports, and request and response bodies for investigations."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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
    # Flat and required: the model left out an optional nested object even when
    # told that it was missing.
    file_to_change: str = Field(
        description=(
            "For category code: path of the file that contains the defect, as "
            "returned by a tool. Otherwise an empty string"
        )
    )
    function_to_change: str = Field(
        description=(
            "For category code: name of the function, method or property whose "
            "source contains the defect and has to be edited, with its class if it has one "
            "(Class.method). This is not always where the exception was raised: "
            "if that function only received bad data, name the one that produced "
            "it. Empty string for other categories, or if the code to change is "
            "outside any function"
        )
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


class FunctionToChange(BaseModel):
    """Where the report says the code has to be fixed.

    Separate from the evidence, which often starts with the place of the crash.
    ``verified`` means the knowledge graph has this function in this file;
    ``function`` is then its qualified name. It does not mean that the defect
    really is there. ``function`` is ``None`` if the agent named none.
    """

    file: str
    function: str | None
    symbol_id: str | None = None
    verified: bool


class StoredReport(BaseModel):
    """The ``investigations.report`` JSON. Category, root cause and confidence
    are columns of their own. ``function_to_change`` is only set for
    category ``code``, and missing in reports from before the field existed.
    """

    function_to_change: FunctionToChange | None = None
    evidence: list[StoredEvidence]
    suggested_actions: list[str]
    stop_reason: StopReason


class CodeSnippet(BaseModel):
    """Source of one symbol that a report refers to.

    Read from the target repository's checkout as it is now, not as it was
    during the investigation. ``source`` starts at ``start_line``;
    ``truncated`` means that it ends before ``end_line``.
    """

    symbol_id: str
    file: str
    start_line: int
    end_line: int
    source: str
    truncated: bool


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
