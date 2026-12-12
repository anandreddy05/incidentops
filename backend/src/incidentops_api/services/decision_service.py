"""The human decision on an incident: fix it themselves or approve the agents.

Nothing starts by itself when an error comes in. The one decision covers both
agents: the investigation agent, which classifies the incident, and the coding
agent that follows a confident ``code`` report. Both check it here before they
start, so it also holds for callers that skip the dashboard.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from incidentops_api.models import Incident
from incidentops_api.schemas.incident import Handler

FINISHED = ("resolved", "closed")


def decide(db: Session, incident_id: uuid.UUID, handled_by: Handler) -> Incident:
    """Record who works on an incident and commit. Replaces an earlier decision;
    an ``open`` incident becomes ``investigating``.

    Choosing ``human`` does not stop a running agent, but none starts after it.

    Raises:
        LookupError: The incident does not exist.
        ValueError: It is resolved or closed.
    """
    # Locked, so that it cannot be resolved in between (no effect on SQLite).
    incident = db.get(Incident, incident_id, with_for_update=True)
    if incident is None:
        raise LookupError("Incident not found")
    if incident.status in FINISHED:
        raise ValueError(f"The incident is {incident.status}; open it again first")
    incident.handled_by = handled_by
    incident.decided_at = datetime.now(UTC)
    if incident.status == "open":
        incident.status = "investigating"
    db.commit()
    db.refresh(incident)
    return incident


def require_approval(db: Session, incident_id: uuid.UUID) -> None:
    """Check that agents may work on an incident now.

    Raises:
        PermissionError: No human has handed it to the agents, or it is resolved
            or closed.
    """
    incident = db.get(Incident, incident_id, populate_existing=True)
    if incident is None or incident.handled_by != "agents":
        raise PermissionError("A human must approve the agents for this incident first")
    if incident.status in FINISHED:
        raise PermissionError(f"The incident is {incident.status}")
