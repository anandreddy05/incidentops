"""HTTP API under ``/api/v1``: incidents, telemetry intake, investigations,
remediations, metrics and repository ingestion.

Handlers are synchronous, so FastAPI runs them in its thread pool, except
``ingest_repository`` and ``list_investigation_snippets``, which need the async
Neo4j driver. Each request gets
its own session from :func:`get_db` and commits explicitly.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.core.config import get_settings
from incidentops_api.core.llm import get_llm
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.models import (
    AgentStep,
    Incident,
    Investigation,
    Remediation,
    RepositoryIngestion,
    TelemetryEvent,
)
from incidentops_api.schemas.agent_step import AgentStepResponse
from incidentops_api.schemas.event import (
    TelemetryEventCreate,
    TelemetryEventResponse,
)
from incidentops_api.schemas.incident import (
    IncidentCreate,
    IncidentDecision,
    IncidentResponse,
    IncidentUpdate,
)
from incidentops_api.schemas.investigation import (
    CodeSnippet,
    InvestigationResponse,
    StoredReport,
)
from incidentops_api.schemas.metrics import MetricsSummaryResponse
from incidentops_api.schemas.remediation import (
    FixApproval,
    FixRejection,
    RemediationResponse,
)
from incidentops_api.schemas.repository import RepositoryIngestionResponse
from incidentops_api.services.decision_service import decide
from incidentops_api.services.ingestion_service import (
    repository_name,
    run_ingestion,
)
from incidentops_api.services.investigation_context import GraphUnavailableError
from incidentops_api.services.investigation_service import (
    claim_investigation,
    read_report_snippets,
    run_investigation,
)
from incidentops_api.services.publish_service import github_config
from incidentops_api.services.remediation_service import (
    create_remediation,
    forget_agent,
    list_remediations,
    remediate_if_confident,
    remediation_config,
    run_remediation,
)
from incidentops_api.services.review_service import (
    approve_fix,
    publish_fix,
    reject_fix,
)
from incidentops_api.services.step_recorder import (
    RUN_INVESTIGATION,
    RUN_REMEDIATION,
    list_steps,
)
from incidentops_api.services.telemetry_service import (
    compute_fingerprint,
    normalize_event_attributes,
)
from incidentops_api.services.usage_service import summarize_investigations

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
    """Create an incident manually. It has no fingerprint, so telemetry is never
    grouped into it.
    """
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
    """List incidents, newest first, with optional exact-match filters.

    ``service`` filters on ``source``, which holds the service name for
    incidents created from telemetry.
    """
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
    """Return one incident; ``404`` if it does not exist."""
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
    """Change an incident's status; ``404`` if it does not exist.

    Once an incident is ``resolved`` or ``closed``, matching telemetry opens a
    new incident instead of joining it.
    """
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


@router.post("/incidents/{incident_id}/decision", response_model=IncidentResponse)
def decide_incident(
    incident_id: uuid.UUID,
    decision: IncidentDecision,
    db: Annotated[Session, Depends(get_db)],
) -> Incident:
    """Record the human's decision: ``human`` fixes it, or ``agents`` may work on
    it. Starts nothing by itself.

    ``agents`` approves both the investigation and the coding agent that follows
    a confident ``code`` report. ``human`` also takes an incident back: no agent
    starts after it, a running one finishes. ``404`` if the incident does not
    exist, ``409`` if it is resolved or closed.
    """
    try:
        return decide(db, incident_id, decision.handled_by)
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
    "/events",
    response_model=TelemetryEventResponse,
    status_code=status.HTTP_201_CREATED,
)
def ingest_event(
    event_data: TelemetryEventCreate,
    db: Annotated[Session, Depends(get_db)],
) -> TelemetryEvent:
    """Store a telemetry event and, for server errors, group it into an incident.

    Stack frames in ``attributes`` are first normalized to repository-relative
    paths (see :mod:`incidentops_api.services.telemetry_service`). When
    ``attributes.status_code`` is an integer from 500 to 599, the event joins the
    newest ``open`` or ``investigating`` incident with the same fingerprint,
    whose ``event_count`` goes up by one and whose description is rebuilt from
    this event. Without such an incident a new ``high`` severity one is created.
    Other events are stored without an incident. The event and the incident are
    committed together.
    """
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
    """List an incident's events, most recently received first; ``404`` if the
    incident does not exist.
    """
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
    """Create a ``pending`` investigation for an incident; ``404`` if the incident
    does not exist. It runs only when ``POST /investigations/{id}/run`` is
    called.
    """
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
    """List an incident's investigations, newest first; ``404`` if the incident
    does not exist.
    """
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


@router.get(
    "/investigations/{investigation_id}",
    response_model=InvestigationResponse,
)
def get_investigation(
    investigation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> Investigation:
    """Return an investigation's status and report; ``404`` if it does not
    exist.
    """
    investigation = db.get(Investigation, investigation_id)

    if investigation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Investigation not found",
        )

    return investigation


@router.post(
    "/investigations/{investigation_id}/run",
    response_model=InvestigationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_investigation(
    investigation_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> Investigation:
    """Start the investigation agent in the background.

    Responds ``202`` with the ``running`` investigation; poll
    ``GET /investigations/{id}`` for the report and ``/steps`` for progress.
    A report that passes the confidence gate also starts the coding agent, if
    remediation is configured; see ``GET /investigations/{id}/remediations``.
    ``404`` if the investigation does not exist, ``409`` if it is not
    ``pending`` or no human approved the agents for the incident
    (``POST /incidents/{id}/decision``), ``503`` if no LLM is configured (it then stays ``pending``).
    """
    try:
        get_llm()
    except (ValueError, ImportError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"The LLM is not available: {exc}",
        ) from exc

    try:
        investigation = claim_investigation(db, investigation_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (PermissionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    # Background tasks run one after the other.
    background_tasks.add_task(run_investigation, investigation_id, session_factory)
    background_tasks.add_task(remediate_if_confident, investigation_id, session_factory)

    return investigation


@router.get(
    "/investigations/{investigation_id}/steps",
    response_model=list[AgentStepResponse],
)
def list_investigation_steps(
    investigation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> list[AgentStep]:
    """Trace of an investigation: its LLM and tool calls, in the order they
    started; ``404`` if the investigation does not exist.

    Steps appear as they finish, so a running investigation can be polled.
    """
    if db.get(Investigation, investigation_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Investigation not found",
        )

    return list_steps(db, RUN_INVESTIGATION, investigation_id)


@router.get(
    "/investigations/{investigation_id}/snippets",
    response_model=list[CodeSnippet],
)
async def list_investigation_snippets(
    investigation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> list[CodeSnippet]:
    """Source of the function to change and of the code cited as evidence.

    Takes no file or symbol parameter: only verified symbols of this report are
    readable. Empty without a report; ``404`` if the investigation does not
    exist, ``503`` if code has to be read and Neo4j is unavailable.
    """
    investigation = await run_in_threadpool(db.get, Investigation, investigation_id)

    if investigation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Investigation not found",
        )

    if investigation.report is None:
        return []

    try:
        return await read_report_snippets(
            StoredReport.model_validate(investigation.report)
        )
    except GraphUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.post(
    "/investigations/{investigation_id}/remediations",
    response_model=RemediationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_remediation(
    investigation_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> Remediation:
    """Start the coding agent on a code defect, in the background.

    For reports that did not pass the confidence gate, or to try again after a
    failure. Responds ``202`` with the ``running`` remediation; poll
    ``GET /remediations/{id}``. ``404`` if the investigation does not exist,
    ``409`` if it has no code report, already has a remediation that is not
    failed or rejected, or no human approved the agents for the incident, ``503`` if the LLM, the workspace directory or
    the test database is not configured.
    """
    try:
        get_llm()
        remediation_config()
    except (ValueError, ImportError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Remediation is not available: {exc}",
        ) from exc

    try:
        remediation = create_remediation(db, investigation_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (PermissionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    background_tasks.add_task(run_remediation, remediation.id, session_factory)

    return remediation


@router.get(
    "/investigations/{investigation_id}/remediations",
    response_model=list[RemediationResponse],
)
def list_investigation_remediations(
    investigation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> list[Remediation]:
    """List an investigation's remediations, newest first; ``404`` if the
    investigation does not exist.
    """
    if db.get(Investigation, investigation_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Investigation not found",
        )

    return list_remediations(db, investigation_id)


@router.get("/remediations/{remediation_id}", response_model=RemediationResponse)
def get_remediation(
    remediation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> Remediation:
    """Return a remediation's status, diff and test results; ``404`` if it does
    not exist.
    """
    remediation = db.get(Remediation, remediation_id)

    if remediation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Remediation not found",
        )

    return remediation


@router.post(
    "/remediations/{remediation_id}/approve",
    response_model=RemediationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def approve_remediation(
    remediation_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    body: FixApproval | None = None,
) -> Remediation:
    """Record a human's approval of the fix, then push its branch and open a pull
    request in the background.

    Responds ``202`` with the ``approved`` remediation; poll
    ``GET /remediations/{id}`` until it is ``pr_opened``, or ``awaiting_review``
    again with the ``error`` that stopped it. ``404`` if it does not exist,
    ``409`` if it does not await review, ``503`` if publishing is not configured
    (nothing is recorded then).
    """
    try:
        remediation_config()
        github_config()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Fixes cannot be published: {exc}",
        ) from exc

    try:
        remediation = approve_fix(db, remediation_id, body.actor if body else None)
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

    background_tasks.add_task(publish_fix, remediation_id, session_factory)

    return remediation


@router.post(
    "/remediations/{remediation_id}/reject",
    response_model=RemediationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def reject_remediation(
    remediation_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    body: FixRejection | None = None,
) -> Remediation:
    """Record a human's rejection of the fix.

    With a ``comment`` the agent revises it in the background (``revising``, then
    ``awaiting_review`` or ``failed``), at most twice. Without one, or after the
    second revision, the fix is ``rejected`` for good. ``404`` if the remediation
    does not exist, ``409`` if it does not await review or the agents are no
    longer approved for the incident, ``503`` if a comment is given and the LLM
    or the coding agent is not configured (nothing is recorded then).
    """
    body = body or FixRejection()
    if body.comment:
        try:
            get_llm()
            remediation_config()
        except (ValueError, ImportError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Remediation is not available: {exc}",
            ) from exc

    try:
        remediation = reject_fix(db, remediation_id, body.comment, body.actor)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (PermissionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if remediation.status == "revising":
        background_tasks.add_task(
            run_remediation, remediation_id, session_factory, body.comment
        )
    else:
        background_tasks.add_task(forget_agent, remediation_id)

    return remediation


@router.get(
    "/remediations/{remediation_id}/steps",
    response_model=list[AgentStepResponse],
)
def list_remediation_steps(
    remediation_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
) -> list[AgentStep]:
    """Trace of a remediation: its LLM and tool calls, in the order they
    started; ``404`` if the remediation does not exist.
    """
    if db.get(Remediation, remediation_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Remediation not found",
        )

    return list_steps(db, RUN_REMEDIATION, remediation_id)


@router.get("/metrics/summary", response_model=MetricsSummaryResponse)
def get_metrics_summary(
    db: Annotated[Session, Depends(get_db)],
) -> MetricsSummaryResponse:
    """Outcomes, tokens, cost and latency over all investigations."""
    return summarize_investigations(db)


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
    from settings, never from the request.

    Responds ``202`` with the ``pending`` run; poll
    ``GET /repositories/ingestions/{id}`` for its outcome. ``503`` when the
    path is not configured or Neo4j is unavailable. The repository is only
    read."""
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
        """Insert the pending ingestion row. Blocking; runs in the thread pool."""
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
    """Return the status and stats of one ingestion run; ``404`` if unknown."""
    ingestion = db.get(RepositoryIngestion, ingestion_id)

    if ingestion is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ingestion not found",
        )

    return ingestion
