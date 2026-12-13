"""Remediation runs: ``running | revising → awaiting_review | failed``.

The coding agent works on an investigation's defect in its own clone of the
target repository. It starts when a report passes the confidence gate
(:func:`remediate_if_confident`) or when a human asks for it
(``POST /api/v1/investigations/{id}/remediations``), and in both cases only if a
human approved the agents for the incident. The result is a diff in the
database; nothing is committed or pushed. The agent then pauses: its state is in
PostgreSQL, so a rejection can resume it after a restart. The review itself is in
:mod:`incidentops_api.services.review_service`.
"""

import asyncio
import logging
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.concurrency import run_in_threadpool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.agents.coding_agent import build_coding_graph, initial_message
from incidentops_api.core.checkpoints import open_checkpointer
from incidentops_api.core.config import BASE_DIR, get_settings
from incidentops_api.core.llm import get_llm
from incidentops_api.models import Investigation, Remediation
from incidentops_api.schemas.investigation import StoredReport
from incidentops_api.schemas.remediation import RemediationStopReason
from incidentops_api.services.decision_service import require_approval
from incidentops_api.services.investigation_context import InvestigationContext
from incidentops_api.services.investigation_service import (
    INTERRUPTED,
    MAX_ERROR_LENGTH,
    graph_queries,
    passes_remediation_gate,
)
from incidentops_api.services.remediation_context import (
    MAX_ATTEMPTS,
    RemediationContext,
)
from incidentops_api.services.step_recorder import (
    RUN_REMEDIATION,
    StepRecorder,
    run_usage,
)
from incidentops_api.services.workspace import (
    Workspace,
    check_test_database,
    has_uncommitted_changes,
)

logger = logging.getLogger(__name__)

RUN_TIMEOUT_SECONDS = 3_600

STOP_ERRORS: dict[RemediationStopReason, str] = {
    "attempts_used": f"The tests did not pass in {MAX_ATTEMPTS} runs",
    "token_budget": "The token budget was used up before the tests passed",
    "step_limit": "The step limit was reached before the tests passed",
}


@dataclass(frozen=True)
class RemediationConfig:
    """The settings a remediation cannot do without."""

    repository: Path
    workspace_dir: Path
    test_database_url: str


def remediation_config() -> RemediationConfig:
    """The checked configuration.

    Raises:
        ValueError: Something is missing, the workspace directory is inside one
            of the two repositories, or the database is not a test database.
    """
    settings = get_settings()
    repository = settings.evidence_repo_path
    if repository is None or not repository.is_dir():
        raise ValueError("EVIDENCE_REPO_PATH is not configured or is not a directory")
    if settings.workspace_dir is None:
        raise ValueError("WORKSPACE_DIR is not configured")
    if settings.lab_test_database_url is None:
        raise ValueError("LAB_TEST_DATABASE_URL is not configured")
    workspace_dir = settings.workspace_dir.resolve()
    for inside in (repository.resolve(), BASE_DIR.parent):
        if workspace_dir.is_relative_to(inside):
            raise ValueError(f"WORKSPACE_DIR must be outside {inside}")
    url = settings.lab_test_database_url.get_secret_value()
    check_test_database(url)
    return RemediationConfig(repository.resolve(), workspace_dir, url)


def create_remediation(db: Session, investigation_id: uuid.UUID) -> Remediation:
    """Insert a ``running`` remediation and commit.

    Any ``code`` report qualifies, also one that failed the confidence gate:
    the caller is a human who decided so, or has checked the gate.

    Raises:
        LookupError: The investigation does not exist.
        PermissionError: No human approved the agents for the incident.
        ValueError: It has no ``code`` report, it has a remediation that is not
            failed or rejected, or remediation is not configured.
    """
    investigation = db.get(Investigation, investigation_id)
    if investigation is None:
        raise LookupError("Investigation not found")
    require_approval(db, investigation.incident_id)
    if investigation.report is None or investigation.category != "code":
        raise ValueError("Only investigations that report a code defect can be fixed")
    remediation_id = uuid.uuid4()
    remediation = Remediation(
        id=remediation_id,
        investigation_id=investigation_id,
        status="running",
        branch=f"incidentops/fix-{remediation_id.hex[:8]}",
        workspace_path=str(remediation_config().workspace_dir / str(remediation_id)),
    )
    db.add(remediation)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ValueError("The investigation already has a remediation") from exc
    db.refresh(remediation)
    return remediation


def list_remediations(db: Session, investigation_id: uuid.UUID) -> list[Remediation]:
    """An investigation's remediations, newest first."""
    return list(
        db.scalars(
            select(Remediation)
            .where(Remediation.investigation_id == investigation_id)
            .order_by(Remediation.created_at.desc())
        )
    )


def fail_interrupted_remediations(session_factory: sessionmaker[Session]) -> int:
    """Clean up after a previous process; see
    :func:`~.investigation_service.fail_interrupted_investigations`.

    Remediations whose agent was working are marked failed. A fix that was being
    published awaits review again: approving it once more is safe. Paused ones
    are left alone.
    """
    with session_factory() as db:
        failed = db.execute(
            update(Remediation)
            .where(Remediation.status.in_(("running", "revising")))
            .values(status="failed", error=INTERRUPTED, completed_at=datetime.now(UTC))
        )
        unpublished = db.execute(
            update(Remediation)
            .where(Remediation.status == "approved")
            .values(
                status="awaiting_review",
                error="Publishing was interrupted; approve the fix again",
            )
        )
        db.commit()
        return failed.rowcount + unpublished.rowcount


def _load(
    session_factory: sessionmaker[Session], remediation_id: uuid.UUID
) -> tuple[Remediation, Investigation]:
    with session_factory() as db:
        remediation = db.get(Remediation, remediation_id)
        if remediation is None:
            raise LookupError(f"Remediation {remediation_id} not found")
        return remediation, db.get(Investigation, remediation.investigation_id)


def _finish(
    session_factory: sessionmaker[Session],
    remediation_id: uuid.UUID,
    elapsed_ms: int,
    **values: Any,
) -> None:
    """Store a run's outcome, with the usage its recorded steps add up to. Usage
    and latency include the earlier review rounds.
    """
    with session_factory() as db:
        remediation = db.get(Remediation, remediation_id)
        if remediation is None:
            raise LookupError(f"Remediation {remediation_id} not found")
        tokens, cost = run_usage(db, RUN_REMEDIATION, remediation_id)
        remediation.tokens_total = tokens
        remediation.cost_total = cost
        remediation.latency_ms = (remediation.latency_ms or 0) + elapsed_ms
        remediation.completed_at = datetime.now(UTC)
        for key, value in values.items():
            setattr(remediation, key, value)
        db.commit()


def _open_workspace(remediation: Remediation, report: StoredReport) -> Workspace:
    """Clone the target repository and install its dependencies.

    Raises:
        ValueError: The configuration is invalid, or the file to change has
            uncommitted changes: the clone would hold other code than the one
            that was investigated.
        WorkspaceError: A command failed.
    """
    config = remediation_config()
    settings = get_settings()
    target = report.function_to_change
    if (
        target
        and target.verified
        and has_uncommitted_changes(config.repository, target.file)
    ):
        raise ValueError(
            f"{target.file} has uncommitted changes in the local checkout. The fix "
            "is based on the last commit, so commit them first"
        )
    workspace = Workspace.create(
        config.repository,
        Path(remediation.workspace_path),
        remediation.branch,
        test_database_url=config.test_database_url,
        max_files=settings.remediation_max_files,
        test_timeout=settings.remediation_test_timeout_seconds,
    )
    workspace.install()
    return workspace


def _reopen_workspace(remediation: Remediation) -> Workspace:
    """The workspace as the human reviewed it; see :meth:`Workspace.reopen`."""
    config = remediation_config()
    settings = get_settings()
    return Workspace.reopen(
        Path(remediation.workspace_path),
        remediation.base_commit,
        remediation.diff,
        test_database_url=config.test_database_url,
        max_files=settings.remediation_max_files,
        test_timeout=settings.remediation_test_timeout_seconds,
    )


async def forget_agent(remediation_id: uuid.UUID) -> None:
    """Delete the agent's saved state, once nothing can resume it any more: it
    holds every file the agent read. The trace in ``agent_steps`` stays. Never
    raises.
    """
    try:
        async with open_checkpointer() as checkpointer:
            await checkpointer.adelete_thread(str(remediation_id))
    except Exception:
        logger.exception("Could not delete the agent state of %s", remediation_id)


async def _remediate(
    remediation_id: uuid.UUID,
    session_factory: sessionmaker[Session],
    comment: str | None,
    checkpointer: BaseCheckpointSaver | None,
    values: dict[str, Any],
) -> None:
    """Run the agent, or resume it with a reviewer's comment. Fills ``values``
    with the columns to store as it goes, so that a run that raises keeps what it
    got to.
    """
    remediation, investigation = await run_in_threadpool(
        _load, session_factory, remediation_id
    )
    report = StoredReport.model_validate(investigation.report)
    if comment is None:
        workspace = await run_in_threadpool(_open_workspace, remediation, report)
        values["base_commit"] = workspace.base_commit
    else:
        workspace = await run_in_threadpool(_reopen_workspace, remediation)

    graph = await graph_queries()
    context = RemediationContext(
        workspace, graph, reviewed_diff=None if comment is None else remediation.diff
    )
    incident = InvestigationContext(session_factory, investigation.incident_id, graph)
    task = {
        "incident": await incident.get_incident(),
        "events": await incident.get_events(),
        "investigation": {
            "root_cause": investigation.root_cause,
            **report.model_dump(
                mode="json", exclude={"stop_reason"}, exclude_none=True
            ),
        },
        "existing_test_files": workspace.test_files,
    }
    recorder = StepRecorder(session_factory, RUN_REMEDIATION, remediation_id)
    config = {
        "callbacks": [recorder],
        "configurable": {"thread_id": str(remediation_id)},
        # Two graph steps per LLM call, and the limits are the graph's own.
        "recursion_limit": 100,
    }
    try:
        async with (
            open_checkpointer() if checkpointer is None else nullcontext(checkpointer)
        ) as saver:
            agent = build_coding_graph(context, saver)
            if comment is None:
                start = {"messages": [initial_message(task)]}
            elif (await agent.aget_state(config)).interrupts:
                start = Command(resume=comment)
            else:
                raise LookupError("The agent's saved state is missing")
            # Returns at the pause for the review, or when a limit is reached.
            state = await agent.ainvoke(start, config)
    finally:
        values["attempts"] = remediation.attempts + context.attempts
        if context.results:
            values["test_results"] = context.results.model_dump(mode="json")
    values["diff"] = await run_in_threadpool(workspace.diff) or None

    reason = state["stop_reason"]
    if reason == "tests_passed":
        values["status"] = "awaiting_review"
    else:
        values.update(status="failed", error=STOP_ERRORS[reason])


async def run_remediation(
    remediation_id: uuid.UUID,
    session_factory: sessionmaker[Session],
    comment: str | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> None:
    """Background task for a new (``running``) remediation, or with ``comment``
    for one that a human rejected (``revising``). The agent's state is saved in
    PostgreSQL; the evals pass a ``checkpointer`` of their own, which they also
    clean up.

    Never raises: any failure, including a run longer than
    ``RUN_TIMEOUT_SECONDS``, is stored as ``failed`` with the exception type
    and message. The workspace is kept in every case.
    """
    started = time.perf_counter()
    values: dict[str, Any] = {}
    try:
        async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
            await _remediate(
                remediation_id, session_factory, comment, checkpointer, values
            )
    except Exception as exc:
        logger.exception("Remediation %s failed", remediation_id)
        # PostgreSQL text cannot store NUL characters.
        error = f"{type(exc).__name__}: {exc}".replace("\x00", "")
        values.update(status="failed", error=error[:MAX_ERROR_LENGTH])

    values["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
    try:
        await run_in_threadpool(_finish, session_factory, remediation_id, **values)
    except Exception:
        logger.exception("Could not store the outcome of %s", remediation_id)
    if values["status"] == "failed" and checkpointer is None:
        await forget_agent(remediation_id)


def _create_if_confident(
    investigation_id: uuid.UUID, session_factory: sessionmaker[Session]
) -> uuid.UUID | None:
    """A new remediation's ID, if the report passes the gate, the agents are
    still approved and remediation is configured.
    """
    with session_factory() as db:
        investigation = db.get(Investigation, investigation_id)
        # Not ``completed``: runs from before the gate have that status too.
        if investigation is None or not passes_remediation_gate(
            investigation.category,
            investigation.confidence,
            (investigation.report or {}).get("stop_reason"),
        ):
            return None
        try:
            # The human may have taken over during the investigation.
            require_approval(db, investigation.incident_id)
            remediation_config()
            get_llm()
        except (PermissionError, ValueError, ImportError) as exc:
            logger.info("No automatic remediation: %s", exc)
            return None
        return create_remediation(db, investigation_id).id


async def remediate_if_confident(
    investigation_id: uuid.UUID, session_factory: sessionmaker[Session]
) -> None:
    """Background task after an investigation: start the coding agent if the
    report passes the confidence gate. Never raises.
    """
    try:
        remediation_id = await run_in_threadpool(
            _create_if_confident, investigation_id, session_factory
        )
    except Exception:
        logger.exception("Could not start a remediation of %s", investigation_id)
        return
    if remediation_id is not None:
        await run_remediation(remediation_id, session_factory)
