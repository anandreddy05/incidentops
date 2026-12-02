import uuid
from datetime import UTC, datetime

from incidentops_api.models import Incident, Investigation, TelemetryEvent
from sqlalchemy import select
from sqlalchemy.orm import Session


def serialize_event(event: TelemetryEvent) -> dict:
    return {
        "event_id": str(event.id),
        "event_type": event.event_type,
        "service": event.service,
        "environment": event.environment,
        "severity": event.severity,
        "message": event.message,
        "occurred_at": (event.occurred_at.isoformat() if event.occurred_at else None),
        "received_at": (event.received_at.isoformat() if event.received_at else None),
        "attributes": event.attributes or {},
    }


def run_investigation(
    db: Session,
    investigation_id: uuid.UUID,
) -> Investigation:
    investigation = db.get(Investigation, investigation_id)

    if investigation is None:
        raise LookupError("Investigation not found")

    if investigation.status != "pending":
        raise ValueError("Only pending investigations can be run")

    incident = db.get(Incident, investigation.incident_id)

    if incident is None:
        raise LookupError("Incident not found")

    statement = (
        select(TelemetryEvent)
        .where(TelemetryEvent.incident_id == incident.id)
        .order_by(TelemetryEvent.occurred_at.asc())
    )

    events = list(db.scalars(statement).all())

    investigation.status = "running"
    investigation.started_at = datetime.now(UTC)

    findings = []

    if not events:
        findings.append(
            {
                "type": "missing_telemetry",
                "description": "No telemetry events were found for this incident.",
                "evidence_event_ids": [],
            }
        )
    else:
        findings.append(
            {
                "type": "event_summary",
                "description": (
                    f"Found {len(events)} telemetry event(s) linked to this incident."
                ),
                "evidence_event_ids": [str(event.id) for event in events],
                "evidence": [serialize_event(event) for event in events],
            }
        )

        route_errors = {}

        for event in events:
            attributes = event.attributes or {}
            status_code = attributes.get("status_code")

            if type(status_code) is int and status_code >= 500:
                route = attributes.get("route") or attributes.get("path") or "unknown"

                key = (route, status_code)

                if key not in route_errors:
                    route_errors[key] = []

                route_errors[key].append(event)

        for (route, status_code), matching_events in route_errors.items():
            findings.append(
                {
                    "type": "http_5xx",
                    "description": (
                        f"Observed {len(matching_events)} HTTP "
                        f"{status_code} error event(s) on route {route}."
                    ),
                    "evidence_event_ids": [str(event.id) for event in matching_events],
                    "evidence": [serialize_event(event) for event in matching_events],
                }
            )

    investigation.findings = findings
    investigation.summary = (
        f"Rule-based analysis reviewed {len(events)} telemetry "
        f"event(s) for incident '{incident.title}'."
    )

    # This first version identifies symptoms, not the underlying cause.
    investigation.root_cause = None

    investigation.status = "completed"
    investigation.completed_at = datetime.now(UTC)

    db.commit()
    db.refresh(investigation)

    return investigation
