"""Rule-based investigation, run by ``POST /api/v1/investigations/{id}/run``.

Reports symptoms found in an incident's telemetry plus text matches in the
target repository. Uses no LLM and no knowledge graph, and never names a
root cause.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from incidentops_api.models import Incident, Investigation, TelemetryEvent
from incidentops_api.services.evidence_service import search_source_code


def serialize_event(event: TelemetryEvent) -> dict:
    """JSON-safe view of an event, embedded as evidence in findings."""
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
    """Run a pending investigation synchronously and store its findings.

    Findings, in order:

    - ``missing_telemetry`` when the incident has no events, otherwise
      ``event_summary`` listing every event;
    - one ``http_5xx`` per (route, status code) pair among events whose integer
      ``status_code`` is 500 or more;
    - ``source_code_evidence`` when the text search finds matches for the
      incident title, event messages or event routes (at most 5 per query and
      20 in total, without duplicates).

    Everything is committed once at the end, with status ``completed`` and
    ``root_cause`` left ``None``. If anything fails before that commit, nothing
    is stored and the investigation stays ``pending``.

    Args:
        db: Session to load the investigation with and commit in.
        investigation_id: ID of the investigation to run.

    Returns:
        The refreshed, completed investigation.

    Raises:
        LookupError: The investigation or its incident does not exist.
        ValueError: The investigation is not ``pending``; each runs once.
    """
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
    # Search source code for evidence related to the incident.
    search_queries = [incident.title]

    for event in events:
        if event.message:
            search_queries.append(event.message)

        attributes = event.attributes or {}
        route = attributes.get("route") or attributes.get("path")

        if route:
            search_queries.append(str(route))

    source_matches = []
    seen_matches = set()

    for query in search_queries:
        matches = search_source_code(query, max_results=5)

        for match in matches:
            match_key = (
                match["file"],
                match["line"],
                match["snippet"],
            )

            if match_key in seen_matches:
                continue

            seen_matches.add(match_key)
            source_matches.append(match)

            if len(source_matches) >= 20:
                break

        if len(source_matches) >= 20:
            break

    if source_matches:
        findings.append(
            {
                "type": "source_code_evidence",
                "description": (
                    f"Found {len(source_matches)} matching source-code "
                    "line(s) in the configured repository."
                ),
                "evidence_event_ids": [],
                "evidence": source_matches,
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
