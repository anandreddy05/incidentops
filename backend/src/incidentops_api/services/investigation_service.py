"""Investigation runs: ``pending → running → completed | needs_review | failed``.

``POST /api/v1/investigations/{id}/run`` claims the investigation and starts
:func:`run_investigation` in the background, which runs the agent and stores
its report. Only reports that pass :func:`passes_remediation_gate` end as
``completed``.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi.concurrency import run_in_threadpool
from langchain_core.tools import BaseTool
from neo4j.exceptions import DriverError, Neo4jError
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.agents.investigation_agent import (
    SYSTEM_PROMPT,
    build_investigation_graph,
    initial_message,
)
from incidentops_api.core.config import get_settings
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.graph.queries import GraphQueryService
from incidentops_api.models import Investigation
from incidentops_api.schemas.investigation import (
    CodeSnippet,
    ReportCategory,
    StopReason,
    StoredReport,
)
from incidentops_api.services.decision_service import require_approval
from incidentops_api.services.ingestion_service import repository_name
from incidentops_api.services.investigation_context import (
    GraphUnavailableError,
    InvestigationContext,
)
from incidentops_api.services.metrics_service import PrometheusMetrics
from incidentops_api.services.step_recorder import (
    RUN_INVESTIGATION,
    StepRecorder,
    run_usage,
)
from incidentops_api.tools.investigation_tools import build_investigation_tools

logger = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 2_000
RUN_TIMEOUT_SECONDS = 900
MAX_SNIPPET_CHARS = 40_000
INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class AgentSetup:
    """What the agent works with. The evals replace parts of it: ``metrics``
    with fixture data, and tools and prompt for the naive baseline.

    ``metrics`` of ``None`` means the Prometheus from the settings.
    """

    build_tools: Callable[[InvestigationContext], list[BaseTool]] = (
        build_investigation_tools
    )
    system_prompt: str = SYSTEM_PROMPT
    metrics: PrometheusMetrics | None = None


def passes_remediation_gate(
    category: ReportCategory | None,
    confidence: float | None,
    stop_reason: StopReason | None,
) -> bool:
    """Whether a report goes on to remediation without a further human decision.

    Only a defect in the code, with a confidence of at least
    ``REMEDIATION_MIN_CONFIDENCE``. A run cut off by a limit never passes,
    because its confidence rests on an unfinished search.
    """
    return (
        category == "code"
        and confidence is not None
        and confidence >= get_settings().remediation_min_confidence
        and stop_reason == "finished"
    )


def claim_investigation(db: Session, investigation_id: uuid.UUID) -> Investigation:
    """Move a pending investigation to ``running`` and commit.

    One conditional update, so of two simultaneous requests only one succeeds.

    Raises:
        LookupError: The investigation does not exist.
        PermissionError: No human approved the agents for the incident.
        ValueError: The investigation is not ``pending``; each runs once.
    """
    investigation = db.get(Investigation, investigation_id)
    if investigation is None:
        raise LookupError("Investigation not found")
    require_approval(db, investigation.incident_id)
    claimed = db.execute(
        update(Investigation)
        .where(Investigation.id == investigation_id, Investigation.status == "pending")
        .values(status="running", started_at=datetime.now(UTC))
    )
    db.commit()
    if claimed.rowcount == 0:
        raise ValueError("Only pending investigations can be run")
    db.refresh(investigation)
    return investigation


def fail_interrupted_investigations(session_factory: sessionmaker[Session]) -> int:
    """Mark investigations left ``running`` by a previous process as failed.

    Runs live in the API process, so at startup none can still be going. This
    assumes a single API process per database. Returns the number of rows.
    """
    with session_factory() as db:
        result = db.execute(
            update(Investigation)
            .where(Investigation.status == "running")
            .values(status="failed", error=INTERRUPTED, completed_at=datetime.now(UTC))
        )
        db.commit()
        return result.rowcount


def _cited_symbols(report: StoredReport) -> list[str]:
    """Verified symbols of a report, the function to change first."""
    cited = [report.function_to_change] if report.function_to_change else []
    cited += [item for item in report.evidence if item.kind == "code"]
    return list(
        dict.fromkeys(
            item.symbol_id for item in cited if item.verified and item.symbol_id
        )
    )


async def read_report_snippets(report: StoredReport) -> list[CodeSnippet]:
    """Source of the code a report refers to, for showing it to a human.

    Only symbols that the backend verified when it stored the report are read.
    Symbols that are no longer in the graph, or whose file is gone, are left
    out.

    Raises:
        GraphUnavailableError: Neo4j cannot be queried.
    """
    symbol_ids = _cited_symbols(report)
    if not symbol_ids:
        return []
    graph = await graph_queries()
    if graph is None:
        raise GraphUnavailableError("The knowledge graph is unavailable")

    snippets = []
    for symbol_id in symbol_ids:
        try:
            symbol = await graph.get_source(symbol_id)
        except (DriverError, Neo4jError) as exc:
            raise GraphUnavailableError("The knowledge graph is unavailable") from exc
        except (OSError, ValueError) as exc:
            logger.warning("Could not read the source of %s: %s", symbol_id, exc)
            continue
        if symbol is None:
            continue
        source = symbol["source"]
        truncated = len(source) > MAX_SNIPPET_CHARS
        if truncated:
            # Whole lines only.
            source = source[:MAX_SNIPPET_CHARS].rpartition("\n")[0]
        snippets.append(
            CodeSnippet(**{**symbol, "source": source}, truncated=truncated)
        )
    return snippets


def _load(db: Session, investigation_id: uuid.UUID) -> Investigation:
    investigation = db.get(Investigation, investigation_id)
    if investigation is None:
        raise LookupError(f"Investigation {investigation_id} not found")
    return investigation


def _incident_of(
    session_factory: sessionmaker[Session], investigation_id: uuid.UUID
) -> uuid.UUID:
    with session_factory() as db:
        return _load(db, investigation_id).incident_id


def _finish(
    session_factory: sessionmaker[Session],
    investigation_id: uuid.UUID,
    **values: Any,
) -> None:
    """Store a run's outcome, with the usage its recorded steps add up to."""
    with session_factory() as db:
        investigation = _load(db, investigation_id)
        tokens, cost = run_usage(db, RUN_INVESTIGATION, investigation_id)
        investigation.tokens_total = tokens
        investigation.cost_total = cost
        investigation.completed_at = datetime.now(UTC)
        for key, value in values.items():
            setattr(investigation, key, value)
        db.commit()


async def graph_queries() -> GraphQueryService | None:
    """Query service of the target repository, or ``None`` without Neo4j."""
    repository_path = get_settings().evidence_repo_path
    if repository_path is None or not await neo4j_connection.try_connect():
        logger.warning("Investigating without the knowledge graph")
        return None
    return GraphQueryService(neo4j_connection.driver, repository_name(repository_path))


def _metrics() -> PrometheusMetrics | None:
    """Metrics of the target service, or ``None`` without ``PROMETHEUS_URL``."""
    settings = get_settings()
    if not settings.prometheus_url:
        return None
    return PrometheusMetrics(settings.prometheus_url, settings.prometheus_job)


async def _investigate(
    investigation_id: uuid.UUID,
    session_factory: sessionmaker[Session],
    setup: AgentSetup,
) -> dict[str, Any]:
    """Run the agent and return the columns that hold its report and status."""
    incident_id = await run_in_threadpool(
        _incident_of, session_factory, investigation_id
    )
    context = InvestigationContext(
        session_factory,
        incident_id,
        await graph_queries(),
        setup.metrics or _metrics(),
    )
    agent = build_investigation_graph(setup.build_tools(context), setup.system_prompt)
    recorder = StepRecorder(session_factory, RUN_INVESTIGATION, investigation_id)

    state = await agent.ainvoke(
        {"messages": [initial_message(await context.get_incident())]},
        config={"callbacks": [recorder]},
    )

    report = state["report"]
    stored = StoredReport(
        function_to_change=await context.verify_function(report),
        evidence=await context.verify_evidence(report.evidence),
        suggested_actions=report.suggested_actions,
        stop_reason=state["stop_reason"],
    )
    passes = passes_remediation_gate(
        report.category, report.confidence, stored.stop_reason
    )
    return {
        "status": "completed" if passes else "needs_review",
        "category": report.category,
        "root_cause": report.root_cause.strip(),
        "confidence": report.confidence,
        "report": stored.model_dump(mode="json"),
    }


async def run_investigation(
    investigation_id: uuid.UUID,
    session_factory: sessionmaker[Session],
    setup: AgentSetup = AgentSetup(),
) -> None:
    """Background task for a claimed (``running``) investigation.

    Never raises: any failure, including a run longer than
    ``RUN_TIMEOUT_SECONDS``, is stored as ``failed`` with the exception type
    and message. Tokens, cost and latency are stored for failed runs too. If
    storing the outcome fails, that is logged and the row stays ``running``
    until the next startup.
    """
    started = time.perf_counter()
    try:
        async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
            values = await _investigate(investigation_id, session_factory, setup)
    except Exception as exc:
        logger.exception("Investigation %s failed", investigation_id)
        # PostgreSQL text cannot store NUL characters.
        error = f"{type(exc).__name__}: {exc}".replace("\x00", "")
        values = {"status": "failed", "error": error[:MAX_ERROR_LENGTH]}

    values["latency_ms"] = round((time.perf_counter() - started) * 1000)
    try:
        await run_in_threadpool(_finish, session_factory, investigation_id, **values)
    except Exception:
        logger.exception("Could not store the outcome of %s", investigation_id)
