from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from incidentops_api.models import Incident, TelemetryEvent


def get_incident_context(
    db: Session,
    incident_id: UUID,
) -> dict:
    """Retrieve incident details and its associated telemetry events."""

    incident = db.get(Incident, incident_id)

    if incident is None:
        raise LookupError("Incident not found")

    statement = (
        select(TelemetryEvent)
        .where(TelemetryEvent.incident_id == incident.id)
        .order_by(TelemetryEvent.occurred_at.asc())
        .limit(100)
    )

    events = list(db.scalars(statement).all())

    return {
        "incident": {
            "id": str(incident.id),
            "title": incident.title,
            "description": incident.description,
            "status": incident.status,
            "severity": incident.severity,
            "source": incident.source,
            "event_count": incident.event_count,
        },
        "events": [
            {
                "event_id": str(event.id),
                "event_type": event.event_type,
                "service": event.service,
                "environment": event.environment,
                "severity": event.severity,
                "message": event.message,
                "occurred_at": (
                    event.occurred_at.isoformat() if event.occurred_at else None
                ),
                "attributes": event.attributes or {},
            }
            for event in events
        ],
        "retrieved_at": datetime.now().isoformat(),
        "event_limit": 100,
    }

