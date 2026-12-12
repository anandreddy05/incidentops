"""What the investigation tools can read: scope, size caps, evidence checks."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from agent_fakes import CHECKOUT, FakeGraph, FakeMetrics, report_args
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from incidentops_api.db.base import Base
from incidentops_api.models import Incident, TelemetryEvent
from incidentops_api.schemas.investigation import InvestigationReport, ReportEvidence
from incidentops_api.services import investigation_context
from incidentops_api.services.investigation_context import (
    MAX_EVENT_GROUPS,
    MAX_NEIGHBORS,
    MAX_SOURCE_CHARS,
    MAX_TEXT_CHARS,
    GraphUnavailableError,
    InvestigationContext,
)
from incidentops_api.services.metrics_service import MetricsUnavailableError
from incidentops_api.tools.investigation_tools import build_investigation_tools

FRAMES = [
    {"file": "app/api.py", "line": 5, "function": "checkout_order"},
    {"file": "app/orders.py", "line": 22, "function": "checkout"},
]


@pytest.fixture
def sessions():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


def add_incident(sessions, *attributes, fingerprint="f", message="HTTP 500"):
    """An incident with one event per attributes dict. Returns its ID and the
    event IDs."""
    with sessions() as db:
        incident = Incident(title="Checkout fails", fingerprint=fingerprint)
        incident.description = "Orders are broken"
        db.add(incident)
        db.flush()
        events = [
            TelemetryEvent(
                event_type="http.server.error",
                service="shop",
                message=message,
                attributes=item,
                incident_id=incident.id,
            )
            for item in attributes
        ]
        db.add_all(events)
        db.commit()
        return incident.id, [str(event.id) for event in events]


def error(**changes):
    return {
        "route": "/orders/checkout",
        "status_code": 500,
        "exception_type": "AttributeError",
        "stack_frames": [{"file": "C:/raw.py", "line": 1}],
        "normalized_stack_frames": FRAMES,
        **changes,
    }


def test_repeated_events_are_merged(sessions):
    incident_id, event_ids = add_incident(
        sessions,
        error(request_id="1"),
        error(request_id="2"),
        error(exception_type="KeyError"),
    )
    _, other_ids = add_incident(sessions, error(exception_type="OtherIncident"))
    context = InvestigationContext(sessions, incident_id, None)

    events = asyncio.run(context.get_events())

    by_type = {event["exception_type"]: event for event in events}
    assert set(by_type) == {"AttributeError", "KeyError"}
    merged = by_type["AttributeError"]
    assert merged["occurrences"] == 2
    assert merged["event_id"] in event_ids[:2]
    assert merged["stack_frames"] == FRAMES
    assert "C:/raw.py" not in str(events)
    assert other_ids[0] not in str(events)


def test_events_are_capped(sessions):
    incident_id, _ = add_incident(
        sessions,
        *[error(exception_message=f"{n}" * 5_000) for n in range(20, 40)],
    )
    context = InvestigationContext(sessions, incident_id, None)

    events = asyncio.run(context.get_events())

    assert len(events) == MAX_EVENT_GROUPS
    assert all(len(e["exception_message"]) <= MAX_TEXT_CHARS + 1 for e in events)


def test_incident_description_only_for_manual_incidents(sessions):
    grouped, _ = add_incident(sessions)
    manual, _ = add_incident(sessions, fingerprint=None)

    def load(incident_id):
        context = InvestigationContext(sessions, incident_id, None)
        return asyncio.run(context.get_incident())

    assert "description" not in load(grouped)
    assert load(manual)["description"] == "Orders are broken"
    with pytest.raises(LookupError):
        load(uuid.uuid4())


def test_frames_are_mapped_to_symbols_innermost_first(sessions):
    incident_id, _ = add_incident(sessions, error(), error())
    context = InvestigationContext(sessions, incident_id, FakeGraph(CHECKOUT))

    innermost, outer = asyncio.run(context.find_symbols_for_frames())

    assert innermost["frame"] == FRAMES[1]
    assert innermost["symbol"] == {
        "kind": "Function",
        "symbol_id": "app.orders:checkout",
        "file": "app/orders.py",
        "start_line": 10,
        "end_line": 40,
        "signature": "def checkout(user_id)",
        "summary": "Turns a cart into an order.",
    }
    assert outer == {"frame": FRAMES[0], "symbol": None}


def test_source_is_numbered_and_capped(sessions):
    graph = FakeGraph(CHECKOUT, source="def checkout(user_id):\n    return 1")
    context = InvestigationContext(sessions, uuid.uuid4(), graph)

    result = asyncio.run(context.read_symbol_source("app.orders:checkout"))
    assert result["source"] == "10: def checkout(user_id):\n11:     return 1"
    assert "truncated" not in result

    graph.source = "\n".join(["x = 1" * 20] * 1_000)
    result = asyncio.run(context.read_symbol_source("app.orders:checkout"))
    assert len(result["source"]) <= MAX_SOURCE_CHARS
    assert result["truncated"].endswith("of 1000 lines")


def test_neighbors_are_overviews_and_capped(sessions):
    graph = FakeGraph(
        CHECKOUT, neighbors=[{**CHECKOUT, "distance": 1, "lines": [3]}] * 50
    )
    context = InvestigationContext(sessions, uuid.uuid4(), graph)

    neighbors = asyncio.run(context.get_neighbors("app.orders:checkout", "callers"))

    assert len(neighbors) == MAX_NEIGHBORS
    assert neighbors[0]["lines"] == [3]
    assert "source" not in neighbors[0]


def test_unknown_symbols_are_errors_not_empty_results(sessions):
    context = InvestigationContext(sessions, uuid.uuid4(), FakeGraph(CHECKOUT))

    assert asyncio.run(context.get_neighbors("app.orders:checkout", "callers")) == []
    for call in (
        context.get_neighbors("nope", "callers"),
        context.get_symbol_overview("nope"),
        context.read_symbol_source("nope"),
    ):
        with pytest.raises(LookupError, match="nope"):
            asyncio.run(call)


def test_without_a_graph_only_grep_reads_code(sessions, monkeypatch):
    match = {"file": "app/orders.py", "line": 22, "snippet": "cart.user"}
    monkeypatch.setattr(
        investigation_context, "search_source_code", lambda query, limit: [match]
    )
    context = InvestigationContext(sessions, uuid.uuid4(), None)

    with pytest.raises(GraphUnavailableError, match="grep_repository"):
        asyncio.run(context.search_symbols("checkout"))
    assert asyncio.run(context.grep_repository("cart")) == [match]


def test_evidence_is_verified_and_completed(sessions):
    incident_id, (event_id,) = add_incident(sessions, error())
    _, (foreign_event,) = add_incident(sessions, error())
    context = InvestigationContext(sessions, incident_id, FakeGraph(CHECKOUT))

    def check(graph_context=context, **fields):
        item = ReportEvidence(note="n", **fields)
        return asyncio.run(graph_context.verify_evidence([item]))[0]

    by_symbol = check(kind="code", symbol_id="app.orders:checkout", line=22)
    assert (by_symbol.verified, by_symbol.file) == (True, "app/orders.py")
    by_line = check(kind="code", file="app/orders.py", line=22)
    assert (by_line.verified, by_line.symbol_id) == (True, "app.orders:checkout")

    assert check(kind="event", event_id=event_id).verified
    for invented in (
        {"kind": "code", "symbol_id": "app.orders:refund"},
        {"kind": "code", "symbol_id": "app.orders:checkout", "line": 99},
        {"kind": "code", "symbol_id": "app.orders:checkout", "file": "app/x.py"},
        {"kind": "code", "file": "app/orders.py"},
        {"kind": "event", "event_id": foreign_event},
        {"kind": "event", "event_id": "not-a-uuid"},
        {"kind": "event"},
    ):
        assert not check(**invented).verified, invented

    no_graph = InvestigationContext(sessions, incident_id, None)
    assert not check(no_graph, kind="code", symbol_id="app.orders:checkout").verified


def test_function_to_change_is_looked_up(sessions):
    context = InvestigationContext(sessions, uuid.uuid4(), FakeGraph(CHECKOUT))

    def check(file, function, category="code", graph_context=context):
        report = InvestigationReport(
            **report_args(
                category=category, file_to_change=file, function_to_change=function
            )
        )
        return asyncio.run(graph_context.verify_function(report))

    for name in ("checkout", "checkout()", "app.orders:checkout"):
        found = check("app/orders.py", name)
        assert (found.verified, found.function) == (True, "checkout")
        assert found.symbol_id == "app.orders:checkout"

    # A wrong name is kept, so a human can still see what was meant.
    for file, function in (("app/orders.py", "refund"), ("app/x.py", "checkout")):
        missing = check(file, function)
        assert (missing.file, missing.function) == (file, function)
        assert (missing.verified, missing.symbol_id) == (False, None)
    no_graph = InvestigationContext(sessions, uuid.uuid4(), None)
    assert not check("app/orders.py", "checkout", graph_context=no_graph).verified

    # Left blank, the rest of the report is still worth keeping.
    assert check("app/orders.py", "").function is None
    assert check("", "") is None
    assert check("app/orders.py", "checkout", category="infrastructure") is None


def test_tools_cannot_choose_an_incident(sessions):
    context = InvestigationContext(sessions, uuid.uuid4(), None)
    tools = {tool.name: tool for tool in build_investigation_tools(context)}

    assert set(tools) == {
        "get_incident_events",
        "find_symbols_for_frames",
        "query_metrics",
        "search_symbols",
        "get_symbol_overview",
        "get_neighbors",
        "read_symbol_source",
        "grep_repository",
    }
    assert all("incident_id" not in tool.args for tool in tools.values())
    assert tools["get_incident_events"].args == {}
    assert tools["query_metrics"].args == {}


def set_period(sessions, incident_id, created, received):
    with sessions() as db:
        db.get(Incident, incident_id).created_at = created
        for event in db.query(TelemetryEvent).filter_by(incident_id=incident_id):
            event.received_at = received
        db.commit()


def test_metrics_cover_the_time_of_the_incident(sessions):
    incident_id, _ = add_incident(sessions, error())
    created = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    newest = datetime(2026, 12, 1, 10, 7, tzinfo=UTC)
    set_period(sessions, incident_id, created, newest)
    metrics = FakeMetrics(target_up=True, error_rate=0.5)
    context = InvestigationContext(sessions, incident_id, None, metrics)

    result = asyncio.run(context.get_metrics())

    before, during, now = metrics.times
    assert (before, during) == (created, newest + timedelta(seconds=30))
    assert datetime.now(UTC) - now < timedelta(minutes=1)
    assert result["during_incident"]["at"] == "2026-12-01T10:07:30+00:00"
    assert result["during_incident"]["error_rate"] == 0.5
    assert result["now"]["p95_latency_seconds"] is None


def test_metrics_are_never_read_in_the_future(sessions):
    incident_id, _ = add_incident(sessions, error())
    just_now = datetime.now(UTC)
    set_period(sessions, incident_id, just_now, just_now)
    metrics = FakeMetrics(target_up=True)

    asyncio.run(
        InvestigationContext(sessions, incident_id, None, metrics).get_metrics()
    )

    _, during, now = metrics.times
    assert during == now


def test_missing_metrics_are_an_error_not_an_outage(sessions):
    incident_id, _ = add_incident(sessions, error())

    for metrics, message in (
        (None, "No Prometheus is configured"),
        (FakeMetrics(), "no data for job 'shop'"),
    ):
        context = InvestigationContext(sessions, incident_id, None, metrics)
        with pytest.raises(MetricsUnavailableError, match=message):
            asyncio.run(context.get_metrics())


def test_metric_evidence_must_have_been_seen(sessions):
    incident_id, _ = add_incident(sessions, error())
    metrics = FakeMetrics(target_up=False, requests=0.0)
    context = InvestigationContext(sessions, incident_id, None, metrics)

    def check(metric):
        item = ReportEvidence(kind="metric", metric=metric, note="n")
        stored = asyncio.run(context.verify_evidence([item]))[0]
        return stored.verified, stored.value

    # Not queried yet, so the agent cannot know it.
    assert check("during_incident.target_up") == (False, None)

    asyncio.run(context.get_metrics())

    # Falsy values are values too.
    assert check("during_incident.target_up") == (True, False)
    assert check("now.requests") == (True, 0)
    for invented in ("now.p95_latency_seconds", "now.cpu", "target_up", None):
        assert check(invented) == (False, None)
