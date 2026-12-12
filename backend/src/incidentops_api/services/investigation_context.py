"""What an investigation may read: one incident's telemetry, the target
service's metrics, and the target repository's code through the knowledge graph.

The agent's tools (:mod:`incidentops_api.tools.investigation_tools`) are thin
wrappers around :class:`InvestigationContext`. Scope and size limits are
enforced here, not in the prompt: the incident is fixed when the context is
created, everything is read-only, and every result is capped.
"""

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.concurrency import run_in_threadpool
from neo4j.exceptions import DriverError, Neo4jError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.graph.queries import Direction, GraphQueryService
from incidentops_api.models import Incident, TelemetryEvent
from incidentops_api.schemas.investigation import (
    FunctionToChange,
    InvestigationReport,
    ReportEvidence,
    StoredEvidence,
)
from incidentops_api.services.evidence_service import search_source_code
from incidentops_api.services.metrics_service import (
    METRICS,
    WINDOW_MINUTES,
    MetricsUnavailableError,
    PrometheusMetrics,
)

logger = logging.getLogger(__name__)

MAX_EVENTS_READ = 200
MAX_EVENT_GROUPS = 10
MAX_FRAMES = 15
MAX_SEARCH_RESULTS = 8
MAX_NEIGHBORS = 15
MAX_GREP_RESULTS = 10
MAX_TEXT_CHARS = 500
MAX_SOURCE_CHARS = 12_000

# An event is sent before its request is counted and scraped, so the metrics
# "during" an incident are read a little after its newest event.
METRICS_DELAY = timedelta(seconds=30)

# Event attributes the agent sees. Raw ``stack_frames`` are left out: the
# normalized ones point at code the graph knows.
EVENT_ATTRIBUTES = (
    "method",
    "route",
    "path",
    "status_code",
    "exception_type",
    "exception_message",
)

# Overview fields an agent can act on; the rest repeats them or is bookkeeping.
OVERVIEW_FIELDS = (
    "kind",
    "symbol_id",
    "file",
    "start_line",
    "end_line",
    "signature",
    "docstring",
    "summary",
    "decorators",
    "routes",
    "distance",
    "lines",
)


class GraphUnavailableError(RuntimeError):
    """The knowledge graph cannot be queried."""


def _cut(value: Any) -> Any:
    """Cap a string; leave other values alone."""
    if isinstance(value, str) and len(value) > MAX_TEXT_CHARS:
        return value[:MAX_TEXT_CHARS] + "…"
    return value


def compact_overview(overview: dict[str, Any]) -> dict[str, Any]:
    """An overview without empty fields, with long texts cut."""
    return {
        field: _cut(overview[field])
        for field in OVERVIEW_FIELDS
        if overview.get(field) not in (None, "", [])
    }


def _as_utc(value: datetime) -> datetime:
    """SQLite, used in tests, returns timestamps without a timezone."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _frames(event: TelemetryEvent) -> list[dict[str, Any]]:
    """The innermost repository frames of an event, outermost first."""
    frames = (event.attributes or {}).get("normalized_stack_frames") or []
    return frames[-MAX_FRAMES:]


def _event_view(event: TelemetryEvent) -> dict[str, Any]:
    """The parts of an event that are the same for every repeat of it."""
    attributes = event.attributes or {}
    view = {
        "event_type": event.event_type,
        "service": event.service,
        "environment": event.environment,
        "severity": event.severity,
        "message": _cut(event.message),
    }
    view.update(
        {
            key: _cut(attributes[key])
            for key in EVENT_ATTRIBUTES
            if attributes.get(key) is not None
        }
    )
    view["stack_frames"] = _frames(event)
    return view


class InvestigationContext:
    """Read-only access to one incident and the code behind it.

    Args:
        session_factory: Sessions for the Postgres reads.
        incident_id: The only incident whose events can be read.
        graph: Query service of the target repository, or ``None`` when Neo4j
            is unavailable; the symbol methods then raise
            :class:`GraphUnavailableError`.
        metrics: Metrics of the target service, or ``None`` when no Prometheus
            is configured.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        incident_id: uuid.UUID,
        graph: GraphQueryService | None,
        metrics: PrometheusMetrics | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.incident_id = incident_id
        self._graph = graph
        self._metrics = metrics
        # What the agent was shown, by "<snapshot>.<metric>".
        self._seen_metrics: dict[str, bool | float] = {}

    @property
    def graph(self) -> GraphQueryService:
        """The graph queries.

        Raises:
            GraphUnavailableError: Neo4j was unavailable when the run started.
        """
        if self._graph is None:
            raise GraphUnavailableError(
                "The knowledge graph is unavailable; only grep_repository can read code"
            )
        return self._graph

    # Telemetry

    def _load_incident(self) -> dict[str, Any]:
        with self.session_factory() as db:
            incident = db.get(Incident, self.incident_id)
            if incident is None:
                raise LookupError("Incident not found")
            # With a fingerprint the description only repeats the newest event.
            description = None if incident.fingerprint else incident.description
            return {
                "title": incident.title,
                "severity": incident.severity,
                "source": incident.source,
                "event_count": incident.event_count,
                **({"description": _cut(description)} if description else {}),
            }

    def _load_events(self) -> list[TelemetryEvent]:
        """The incident's newest events, newest first."""
        with self.session_factory() as db:
            return list(
                db.scalars(
                    select(TelemetryEvent)
                    .where(TelemetryEvent.incident_id == self.incident_id)
                    .order_by(TelemetryEvent.received_at.desc(), TelemetryEvent.id)
                    .limit(MAX_EVENTS_READ)
                )
            )

    async def get_incident(self) -> dict[str, Any]:
        """Title, severity, source and event count of the incident.

        Raises:
            LookupError: The incident does not exist.
        """
        return await run_in_threadpool(self._load_incident)

    async def get_events(self) -> list[dict[str, Any]]:
        """The incident's events, newest first, with repeats merged.

        Events that differ only in ID and time are one item with the newest
        ``event_id`` and the number of ``occurrences``. At most
        ``MAX_EVENT_GROUPS`` items, from the newest ``MAX_EVENTS_READ`` events.
        """
        groups: dict[str, dict[str, Any]] = {}
        for event in await run_in_threadpool(self._load_events):
            view = _event_view(event)
            key = json.dumps(view, sort_keys=True, default=str)
            seen_at = (event.occurred_at or event.received_at).isoformat()
            group = groups.setdefault(
                key,
                {
                    "event_id": str(event.id),
                    "occurrences": 0,
                    "last_seen": seen_at,
                    **view,
                },
            )
            group["occurrences"] += 1
            group["first_seen"] = seen_at
        return list(groups.values())[:MAX_EVENT_GROUPS]

    # Metrics

    def _incident_period(self) -> tuple[datetime, datetime]:
        """When the incident was created and when its newest event arrived."""
        with self.session_factory() as db:
            incident = db.get(Incident, self.incident_id)
            if incident is None:
                raise LookupError("Incident not found")
            newest = db.scalar(
                select(func.max(TelemetryEvent.received_at)).where(
                    TelemetryEvent.incident_id == self.incident_id
                )
            )
            return _as_utc(incident.created_at), _as_utc(newest or incident.created_at)

    async def get_metrics(self) -> dict[str, Any]:
        """Health metrics of the service before and during the incident, and now.

        Raises:
            MetricsUnavailableError: Prometheus is not configured, cannot be
                queried, or has no data on the service.
        """
        if self._metrics is None:
            raise MetricsUnavailableError("No Prometheus is configured")
        started, newest = await run_in_threadpool(self._incident_period)
        now = datetime.now(UTC)
        times = {
            "before_incident": started,
            "during_incident": min(newest + METRICS_DELAY, now),
            "now": now,
        }
        snapshots = {
            name: await self._metrics.snapshot(at) for name, at in times.items()
        }
        seen = {
            f"{name}.{metric}": snapshot[metric]
            for name, snapshot in snapshots.items()
            for metric in METRICS
            if snapshot[metric] is not None
        }
        if not seen:
            raise MetricsUnavailableError(
                f"Prometheus has no data for job {self._metrics.job!r}. "
                "This says nothing about the health of the service"
            )
        self._seen_metrics.update(seen)
        return {
            "job": self._metrics.job,
            "window_minutes": WINDOW_MINUTES,
            **{
                name: {"at": times[name].isoformat(timespec="seconds"), **snapshot}
                for name, snapshot in snapshots.items()
            },
        }

    # Code, through the graph

    async def find_symbols_for_frames(self) -> list[dict[str, Any]]:
        """Each distinct stack frame of the events with the overview of the
        function or class that contains it (``None`` if the graph has none).

        Newest event first; within an event the innermost frame, where the
        exception was raised, comes first.
        """
        graph = self.graph
        frames: dict[tuple[str, int], dict[str, Any]] = {}
        for event in await run_in_threadpool(self._load_events):
            for frame in reversed(_frames(event)):
                frames.setdefault((frame["file"], frame["line"]), frame)

        results = []
        for (file, line), frame in list(frames.items())[:MAX_FRAMES]:
            symbol = await graph.find_symbol_at(file, line)
            results.append(
                {"frame": frame, "symbol": compact_overview(symbol) if symbol else None}
            )
        return results

    async def search_symbols(self, query: str) -> list[dict[str, Any]]:
        """Best full-text matches on symbol names, docstrings and summaries."""
        matches = await self.graph.search_symbols(query, limit=MAX_SEARCH_RESULTS)
        return [compact_overview(match) for match in matches]

    async def get_symbol_overview(self, symbol_id: str) -> dict[str, Any]:
        """Signature, docstring, summary and location of one symbol.

        Raises:
            LookupError: The graph has no such symbol.
        """
        overview = await self.graph.get_overview(symbol_id)
        if overview is None:
            raise LookupError(f"Unknown symbol_id: {symbol_id}")
        return compact_overview(overview)

    async def get_neighbors(
        self, symbol_id: str, direction: Direction, depth: int = 1
    ) -> list[dict[str, Any]]:
        """Overviews, never source, of a symbol's callers, callees or imports.

        Raises:
            LookupError: The graph has no such symbol.
            ValueError: Unknown ``direction`` or ``depth`` out of range.
        """
        neighbors = await self.graph.get_neighbors(
            symbol_id, direction, depth, limit=MAX_NEIGHBORS
        )
        if not neighbors:
            # Tell "no neighbors" apart from a wrong ID.
            await self.get_symbol_overview(symbol_id)
        return [compact_overview(neighbor) for neighbor in neighbors]

    async def read_symbol_source(self, symbol_id: str) -> dict[str, Any]:
        """Source of one symbol with line numbers, cut at whole lines to at
        most ``MAX_SOURCE_CHARS``.

        Raises:
            LookupError: The graph has no such symbol.
            ValueError: The symbol's file is outside the repository.
            OSError: The file cannot be read.
        """
        symbol = await self.graph.get_source(symbol_id)
        if symbol is None:
            raise LookupError(f"Unknown symbol_id: {symbol_id}")

        numbered: list[str] = []
        size = 0
        lines = symbol["source"].splitlines()
        for number, line in enumerate(lines, start=symbol["start_line"]):
            text = f"{number}: {line}"
            size += len(text) + 1
            if size > MAX_SOURCE_CHARS:
                break
            numbered.append(text)
        result = {**symbol, "source": "\n".join(numbered)}
        if len(numbered) < len(lines):
            result["truncated"] = f"first {len(numbered)} of {len(lines)} lines"
        return result

    async def grep_repository(self, query: str) -> list[dict[str, Any]]:
        """Lines of the repository's Python files that contain ``query``."""
        return await run_in_threadpool(search_source_code, query, MAX_GREP_RESULTS)

    # Evidence

    async def verify_evidence(
        self, evidence: list[ReportEvidence]
    ) -> list[StoredEvidence]:
        """Check that what the agent cites exists, and complete its location.

        A bad reference or an unavailable graph does not raise: the item is
        kept and marked ``verified: False``.
        """
        event_ids = await run_in_threadpool(self._event_ids)
        checked = []
        for item in evidence:
            if item.kind == "event":
                fields = {"verified": item.event_id in event_ids}
            elif item.kind == "metric":
                value = self._seen_metrics.get(item.metric or "")
                fields = {"verified": value is not None, "value": value}
            else:
                try:
                    fields = await self._check_code(item)
                except (GraphUnavailableError, DriverError, Neo4jError) as exc:
                    logger.warning("Could not verify code evidence: %s", exc)
                    fields = {"verified": False}
            checked.append(StoredEvidence(**{**item.model_dump(), **fields}))
        return checked

    async def verify_function(
        self, report: InvestigationReport
    ) -> FunctionToChange | None:
        """Look up the function a code report wants changed, and add its symbol ID.

        Like :meth:`verify_evidence`, never raises for a wrong name or an
        unavailable graph: the function is kept and marked ``verified: False``.
        ``None`` for other categories, or if the report names no file.
        """
        file = report.file_to_change.strip()
        # Agents that see symbol IDs like to give the whole ID, <module>:<name>.
        name = report.function_to_change.strip().removesuffix("()").rpartition(":")[2]
        if report.category != "code" or not file:
            return None
        symbol = None
        if name:
            try:
                symbol = await self.graph.find_symbol_named(file, name)
            except (GraphUnavailableError, DriverError, Neo4jError) as exc:
                logger.warning("Could not verify the function to change: %s", exc)
        if symbol is None:
            return FunctionToChange(file=file, function=name or None, verified=False)
        return FunctionToChange(
            file=symbol["file"],
            function=symbol["qualified_name"],
            symbol_id=symbol["symbol_id"],
            verified=True,
        )

    def _event_ids(self) -> set[str]:
        with self.session_factory() as db:
            return {
                str(event_id)
                for event_id in db.scalars(
                    select(TelemetryEvent.id).where(
                        TelemetryEvent.incident_id == self.incident_id
                    )
                )
            }

    async def _check_code(self, item: ReportEvidence) -> dict[str, Any]:
        """``verified``, plus the symbol and file from the graph if it has them."""
        symbol = None
        if item.symbol_id:
            symbol = await self.graph.get_overview(item.symbol_id)
        elif item.file and item.line:
            symbol = await self.graph.find_symbol_at(item.file, item.line)
        if symbol is None:
            return {"verified": False}

        same_file = item.file in (None, symbol["file"])
        in_range = (
            item.line is None or symbol["start_line"] <= item.line <= symbol["end_line"]
        )
        if not (same_file and in_range):
            return {"verified": False}
        return {
            "verified": True,
            "symbol_id": symbol["symbol_id"],
            "file": symbol["file"],
        }
