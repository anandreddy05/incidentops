"""The human review of a proposed fix.

``awaiting_review → approved → pr_opened``, or ``→ revising`` and back, or
``→ rejected``. Every decision is recorded in ``approvals`` in the same
transaction as the change of status. Publishing itself, which checks the record
again, is in :mod:`incidentops_api.services.publish_service`.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.models import Approval, Investigation, Remediation
from incidentops_api.services.decision_service import require_approval
from incidentops_api.services.investigation_service import MAX_ERROR_LENGTH
from incidentops_api.services.publish_service import diff_hash, publish
from incidentops_api.services.remediation_service import forget_agent

logger = logging.getLogger(__name__)

# Revisions per fix.
MAX_REVIEW_ROUNDS = 2


def _awaiting_review(db: Session, remediation_id: uuid.UUID) -> Remediation:
    """The remediation, locked so that it is decided once (no effect on SQLite).

    Raises:
        LookupError: It does not exist.
        ValueError: It does not await review.
    """
    remediation = db.get(Remediation, remediation_id, with_for_update=True)
    if remediation is None:
        raise LookupError("Remediation not found")
    if remediation.status != "awaiting_review":
        raise ValueError(
            f"The remediation is {remediation.status}, not awaiting_review"
        )
    return remediation


def _record(
    db: Session,
    remediation: Remediation,
    status: str,
    decision: str,
    actor: str | None,
    comment: str | None = None,
) -> Remediation:
    db.add(
        Approval(
            remediation_id=remediation.id,
            decision=decision,
            comment=comment,
            actor=actor or None,
            diff_sha256=diff_hash(remediation.diff),
        )
    )
    remediation.status = status
    remediation.error = None
    db.commit()
    db.refresh(remediation)
    return remediation


def approve_fix(
    db: Session, remediation_id: uuid.UUID, actor: str | None = None
) -> Remediation:
    """Record a human's approval of the current diff and commit. The caller then
    starts :func:`publish_fix`.

    Raises:
        LookupError: The remediation does not exist.
        ValueError: It does not await review.
    """
    remediation = _awaiting_review(db, remediation_id)
    return _record(db, remediation, "approved", "approve", actor)


def reject_fix(
    db: Session,
    remediation_id: uuid.UUID,
    comment: str | None = None,
    actor: str | None = None,
) -> Remediation:
    """Record a human's rejection of the current diff and commit.

    With a comment the remediation becomes ``revising``, and the caller resumes
    the agent. Without one, or after ``MAX_REVIEW_ROUNDS`` revisions, it becomes
    ``rejected`` for good.

    Raises:
        LookupError: The remediation does not exist.
        PermissionError: A revision is wanted, but the agents are no longer
            approved for the incident.
        ValueError: The remediation does not await review.
    """
    remediation = _awaiting_review(db, remediation_id)
    if comment and remediation.review_rounds < MAX_REVIEW_ROUNDS:
        investigation = db.get(Investigation, remediation.investigation_id)
        require_approval(db, investigation.incident_id)
        remediation.review_rounds += 1
        status = "revising"
    else:
        status = "rejected"
    return _record(db, remediation, status, "reject", actor, comment or None)


def _store(
    session_factory: sessionmaker[Session],
    remediation_id: uuid.UUID,
    values: dict[str, Any],
) -> None:
    with session_factory() as db:
        remediation = db.get(Remediation, remediation_id)
        for key, value in values.items():
            setattr(remediation, key, value)
        db.commit()


async def publish_fix(
    remediation_id: uuid.UUID, session_factory: sessionmaker[Session]
) -> None:
    """Background task after an approval. Never raises: if publishing fails, the
    fix awaits review again with the ``error``, to be approved once more or
    rejected.
    """
    try:
        url = await publish(remediation_id, session_factory)
        values = {
            "status": "pr_opened",
            "pr_url": url,
            "completed_at": datetime.now(UTC),
        }
    except Exception as exc:
        logger.exception("Could not publish the fix of %s", remediation_id)
        error = f"Not published. {type(exc).__name__}: {exc}".replace("\x00", "")
        values = {"status": "awaiting_review", "error": error[:MAX_ERROR_LENGTH]}
    try:
        await run_in_threadpool(_store, session_factory, remediation_id, values)
    except Exception:
        logger.exception("Could not store the outcome of publishing %s", remediation_id)
        return
    if values["status"] == "pr_opened":
        await forget_agent(remediation_id)
