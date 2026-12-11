import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.core.config import get_settings
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.models import (
    Incident,
    Investigation,
    RepositoryIngestion,
    TelemetryEvent,
)
from incidentops_api.schemas.event import (
    TelemetryEventCreate,
    TelemetryEventResponse,
)
from incidentops_api.schemas.incident import (
    IncidentCreate,
    IncidentResponse,
    IncidentUpdate,
)
from incidentops_api.schemas.investigation import (
    InvestigationResponse,
)
from incidentops_api.schemas.repository import RepositoryIngestionResponse
from incidentops_api.services.ingestion_service import (
    repository_name,
    run_ingestion,
)
from incidentops_api.services.investigation_service import (
    run_investigation,
)
from incidentops_api.services.telemetry_service import (
    compute_fingerprint,
    normalize_event_attributes,
)

router = APIRouter(prefix="/api/v1", tags=["IncidentOps"])


@router.post(
    "/incidents",
    response_model=IncidentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_incident(
    incident_data: IncidentCreate,
    db: Annotated[Session, Depends(get_db)],
) -> Incident:
    incident = Incident(**incident_data.model_dump())
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident


@router.get("/incidents", response_model=list[IncidentResponse])
def list_incidents(
    db: Annotated[Session, Depends(get_db)],
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: str | None = None,
    severity: str | None = None,
    service: str | None = None,
) -> list[Incident]:
    statement = select(Incident)

    if status_filter:
        statement = statement.where(Incident.status == status_filter)

    if severity:
        statement = statement.where(Incident.severity == severity)

    if service:
        statement = statement.where(Incident.source == service)

    statement = (
        statement.order_by(Incident.created_at.desc()).offset(offset).limit(limit)
    )

    return list(db.scalars(statement).all())


@router.get("/incidents/{incident_id}", response_model=IncidentResponse)
def get_incident(
    incident_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> Incident:
    incident = db.get(Incident, incident_id)

    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    return incident


@router.patch("/incidents/{incident_id}", response_model=IncidentResponse)
def update_incident(
    incident_id: uuid.UUID,
    incident_data: IncidentUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> Incident:
    incident = db.get(Incident, incident_id)

    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    update_data = incident_data.model_dump(exclude_unset=True)

    for field, value in update_data.items():
        setattr(incident, field, value)

    db.commit()
    db.refresh(incident)

    return incident


@router.post(
    "/events",
    response_model=TelemetryEventResponse,
    status_code=status.HTTP_201_CREATED,
)
def ingest_event(
    event_data: TelemetryEventCreate,
    db: Annotated[Session, Depends(get_db)],
) -> TelemetryEvent:
    attributes = normalize_event_attributes(
        event_data.attributes,
        get_settings().evidence_repo_path,
    )
    event = TelemetryEvent(
        **event_data.model_dump(exclude={"attributes"}),
        attributes=attributes,
    )
    db.add(event)

    status_code = attributes.get("status_code")

    if type(status_code) is int and 500 <= status_code <= 599:
        fingerprint = compute_fingerprint(
            event_data.service,
            event_data.environment,
            attributes,
        )

        statement = (
            select(Incident)
            .where(
                Incident.fingerprint == fingerprint,
                Incident.status.in_(["open", "investigating"]),
            )
            .order_by(Incident.created_at.desc())
        )

        incident = db.scalars(statement).first()

        # Raw frames stay on the event; the normalized ones are enough here.
        description_attributes = {
            key: value for key, value in attributes.items() if key != "stack_frames"
        }
        description = (
            f"{event_data.message}\n"
            f"Event type: {event_data.event_type}\n"
            f"Environment: {event_data.environment}\n"
            f"Attributes: {description_attributes}"
        )

        exception_type = attributes.get("exception_type")
        title = f"{event_data.service}: HTTP {status_code} error"
        if isinstance(exception_type, str) and exception_type:
            title = f"{title} ({exception_type})"

        if incident is None:
            incident = Incident(
                title=title,
                description=description,
                severity="high",
                source=event_data.service,
                fingerprint=fingerprint,
                event_count=1,
            )

            db.add(incident)
            db.flush()
        else:
            incident.event_count += 1
            incident.description = description

        event.incident_id = incident.id

    db.commit()
    db.refresh(event)

    return event


@router.get(
    "/incidents/{incident_id}/events",
    response_model=list[TelemetryEventResponse],
)
def get_incident_events(
    incident_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    limit: int = 20,
    offset: int = 0,
) -> list[TelemetryEvent]:
    incident = db.get(Incident, incident_id)

    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    statement = (
        select(TelemetryEvent)
        .where(TelemetryEvent.incident_id == incident_id)
        .order_by(TelemetryEvent.received_at.desc())
        .offset(offset)
        .limit(limit)
    )

    return list(db.scalars(statement).all())


@router.post(
    "/incidents/{incident_id}/investigations",
    response_model=InvestigationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_investigation(
    incident_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> Investigation:
    incident = db.get(Incident, incident_id)

    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    investigation = Investigation(
        incident_id=incident_id,
        status="pending",
        findings=[],
    )

    db.add(investigation)
    db.commit()
    db.refresh(investigation)

    return investigation


@router.get(
    "/incidents/{incident_id}/investigations",
    response_model=list[InvestigationResponse],
)
def list_investigations(
    incident_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> list[Investigation]:
    incident = db.get(Incident, incident_id)

    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    statement = (
        select(Investigation)
        .where(Investigation.incident_id == incident_id)
        .order_by(Investigation.created_at.desc())
    )

    return list(db.scalars(statement).all())


@router.post(
    "/investigations/{investigation_id}/run",
    response_model=InvestigationResponse,
)
def start_investigation(
    investigation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> Investigation:
    try:
        return run_investigation(db, investigation_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.post(
    "/repositories/ingest",
    response_model=RepositoryIngestionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_repository(
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> RepositoryIngestion:
    """Analyze the configured target repository (`EVIDENCE_REPO_PATH`) and
    replace its subgraph in Neo4j, in the background. The path comes only
    from settings, never from the request."""
    repository_path = get_settings().evidence_repo_path

    if repository_path is None or not repository_path.is_dir():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="EVIDENCE_REPO_PATH is not configured or is not a directory",
        )

    if not await neo4j_connection.try_connect():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Neo4j is unavailable",
        )

    def create() -> RepositoryIngestion:
        ingestion = RepositoryIngestion(
            repository=repository_name(repository_path),
            repository_path=str(repository_path.resolve()),
            status="pending",
            stats={},
        )
        db.add(ingestion)
        db.commit()
        db.refresh(ingestion)
        return ingestion

    ingestion = await run_in_threadpool(create)

    background_tasks.add_task(
        run_ingestion,
        ingestion.id,
        session_factory,
        neo4j_connection.driver,
        repository_path,
    )

    return ingestion


@router.get(
    "/repositories/ingestions/{ingestion_id}",
    response_model=RepositoryIngestionResponse,
)
def get_ingestion(
    ingestion_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> RepositoryIngestion:
    ingestion = db.get(RepositoryIngestion, ingestion_id)

    if ingestion is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ingestion not found",
        )

    return ingestion
