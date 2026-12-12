"""PostgreSQL models: the operational store.

Timestamps are timezone-aware. Schema changes go through Alembic migrations
in ``backend/migrations``; see docs/architecture/data-model.md.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from incidentops_api.db.base import Base


class Incident(Base):
    """A problem worth investigating, created manually or from 5xx telemetry.

    Telemetry events with the same ``fingerprint`` (see
    :func:`~incidentops_api.services.telemetry_service.compute_fingerprint`) join
    the newest incident with that fingerprint that is still ``open`` or
    ``investigating``; once it is resolved or closed, the next matching event
    opens a new incident. Manual incidents have no fingerprint, so no events
    join them. ``updated_at`` is refreshed on every ORM update.

    ``handled_by`` is a human's decision: ``human`` or ``agents``, ``NULL`` until
    someone decided. No agent runs unless it is ``agents``; see
    :mod:`incidentops_api.services.decision_service`.
    """

    __tablename__ = "incidents"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="open",
    )

    severity: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="medium",
    )

    source: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="unknown",
    )

    fingerprint: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )

    event_count: Mapped[int] = mapped_column(
        default=1,
        server_default="1",
        nullable=False,
    )

    handled_by: Mapped[str | None] = mapped_column(String(10), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class TelemetryEvent(Base):
    """One event received from an instrumented service.

    Stored as received, plus ``normalized_stack_frames`` in ``attributes`` when
    stack frames were sent. ``incident_id`` is set only for events grouped into
    an incident, and becomes ``NULL`` if that incident is deleted.
    ``occurred_at`` is the sender's time, ``received_at`` the database's.
    """

    __tablename__ = "telemetry_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    service: Mapped[str] = mapped_column(String(100), nullable=False)
    environment: Mapped[str] = mapped_column(
        String(50), nullable=False, default="development"
    )
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="error")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attributes: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="SET NULL"),
        nullable=True,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Investigation(Base):
    """One analysis run of an incident, and its result.

    Created ``pending``, ``running`` while the agent works, then ``completed``
    with the report or ``failed`` with ``error``; runs cut off by a restart
    become ``failed`` with ``interrupted`` at the next startup. ``summary`` and
    ``findings`` were written by the rule-based runs that preceded the agent.
    Deleted with its incident (``ON DELETE CASCADE``).
    """

    __tablename__ = "investigations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        server_default="pending",
    )

    summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    root_cause: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # "code", "infrastructure", "configuration" or "unknown".
    category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    # ``StoredReport``: evidence, suggested actions and why the agent stopped.
    report: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Sums over the run's ``agent_steps``; latency is the whole run's duration.
    tokens_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_total: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    findings: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Remediation(Base):
    """One run of the coding agent: a proposed fix for an investigation's defect.

    ``running`` while the agent works in its own clone, then
    ``awaiting_review`` with a diff whose tests passed, or ``failed`` with
    ``error``; a failed run keeps the diff and test results it got to. The
    review leads to ``approved`` (being published) and ``pr_opened``, to
    ``revising`` and back to ``awaiting_review``, or to ``rejected``. Nothing
    leaves the clone without an :class:`Approval`. An investigation has at most
    one remediation that is not failed or rejected. Deleted with its investigation (``ON DELETE CASCADE``); the
    clone in ``workspace_path`` stays on disk.
    """

    __tablename__ = "remediations"
    __table_args__ = (
        # Two simultaneous requests must not both start an agent.
        Index(
            "uq_remediations_active",
            "investigation_id",
            unique=True,
            postgresql_where=text("status NOT IN ('failed', 'rejected')"),
            sqlite_where=text("status NOT IN ('failed', 'rejected')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("investigations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="running",
        server_default="running",
    )

    branch: Mapped[str] = mapped_column(String(100), nullable=False)
    workspace_path: Mapped[str] = mapped_column(Text, nullable=False)
    # Commit of the target repository that the diff applies to.
    base_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    diff: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ``TestResults`` of the last test run.
    test_results: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    # Test runs, each on changed code, over all review rounds.
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Revisions asked for by a human.
    review_rounds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    pr_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Sums over the run's ``agent_steps``; latency is the whole run's duration.
    tokens_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_total: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Approval(Base):
    """A human's decision on a proposed fix: the audit trail of the review.

    Never updated. ``diff_sha256`` identifies the change that was reviewed, so
    an approval cannot be used for a later revision. ``actor`` is what the
    caller said; there is no login yet.
    """

    __tablename__ = "approvals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    remediation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("remediations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # "approve" or "reject".
    decision: Mapped[str] = mapped_column(String(10), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor: Mapped[str | None] = mapped_column(String(100), nullable=True)
    diff_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class RepositoryIngestion(Base):
    """One run of repository analysis into the knowledge graph.

    The graph itself lives in Neo4j; this row records the run's status,
    the commit it saw, and the counts read back from the graph.
    """

    __tablename__ = "repository_ingestions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    repository: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    repository_path: Mapped[str] = mapped_column(Text, nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        server_default="pending",
    )

    stats: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class CodeSummary(Base):
    """Cache of LLM summaries of code, keyed by what they were built from.

    The graph is rewritten on every ingestion, so summaries cannot live only
    on Neo4j nodes. A summary is reused while the ``source_hash`` of its
    function, class (``Symbol.source_hash``) or module file (SHA-256 of the
    file) is unchanged, so an unchanged repository costs no LLM calls. Not
    tied to a repository: identical code gets one summary. Only
    LLM-generated summaries are stored; docstring summaries are derived on
    every ingestion. Tokens, cost and latency of the generating call are
    kept for cost reporting.
    """

    __tablename__ = "code_summaries"
    __table_args__ = (UniqueConstraint("kind", "source_hash"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    # "function", "class" or "module".
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)

    model: Mapped[str] = mapped_column(String(100), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class AgentStep(Base):
    """One LLM or tool call made by an agent run: the execution trace.

    Written by :class:`~incidentops_api.services.step_recorder.StepRecorder`
    when the call ends. ``run_id`` is the ID of an investigation
    (``run_type`` ``investigation``), a remediation (``remediation``) or a
    repository ingestion (``summary``); it is not a foreign key because the target table depends on ``run_type``,
    so steps outlive a deleted run.
    """

    __tablename__ = "agent_steps"
    # Also the index for reading one run's steps in order.
    __table_args__ = (UniqueConstraint("run_type", "run_id", "seq"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    run_type: Mapped[str] = mapped_column(String(20), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Order in which the run's calls started, from 1. Can have gaps.
    seq: Mapped[int] = mapped_column(Integer, nullable=False)

    # "llm" or "tool".
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    # Model name or tool name.
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Truncated; ``output`` is NULL when the call raised.
    input: Mapped[str] = mapped_column(Text, nullable=False)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)

    # NULL for tools, and for LLM calls whose usage is unknown.
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)

    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # When the call ended.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
