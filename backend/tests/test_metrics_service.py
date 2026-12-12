"""Prometheus metrics: queries, parsing, and missing data versus real zeros."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from incidentops_api.services.metrics_service import (
    METRICS,
    MetricsUnavailableError,
    PrometheusMetrics,
    build_queries,
)

AT = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def snapshot(values, requests=None):
    """Read a snapshot from a Prometheus that answers with ``values``, keyed by
    metric. A metric left out has no data.
    """
    metric_of = {query: name for name, query in build_queries("shop").items()}

    def answer(request):
        if requests is not None:
            requests.append(request)
        value = values.get(metric_of[request.url.params["query"]])
        result = [] if value is None else [{"metric": {}, "value": [0, value]}]
        return httpx.Response(
            200, json={"status": "success", "data": {"result": result}}
        )

    client = PrometheusMetrics(
        "http://prometheus:9090/", "shop", httpx.MockTransport(answer)
    )
    return asyncio.run(client.snapshot(AT))


def test_snapshot_at_the_requested_time():
    requests = []
    result = snapshot(
        {
            "target_up": "1",
            "up_ratio": "0.98333",
            "requests": "8",
            "server_errors": "6",
            "p95_latency_seconds": "4.75",
        },
        requests,
    )

    assert result == {
        "target_up": True,
        "up_ratio": 0.9833,
        "requests": 8,
        "server_errors": 6,
        "error_rate": 0.75,
        "p95_latency_seconds": 4.75,
    }
    assert tuple(result) == METRICS
    for request in requests:
        assert request.method == "GET"
        assert str(request.url).startswith("http://prometheus:9090/api/v1/query?")
        assert float(request.url.params["time"]) == AT.timestamp()


def test_missing_data_is_none_but_no_errors_is_zero():
    assert set(snapshot({}).values()) == {None}

    healthy = snapshot({"target_up": "1", "requests": "4"})
    assert healthy["server_errors"] == healthy["error_rate"] == 0

    idle = snapshot({"target_up": "0", "requests": "0", "p95_latency_seconds": "NaN"})
    assert idle["target_up"] is False
    assert idle["error_rate"] is idle["p95_latency_seconds"] is None


def test_job_label_is_escaped():
    for query in build_queries('a"} or vector(1) #').values():
        assert 'job="a\\"} or vector(1) #"' in query


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.Response(400, json={"status": "error"}),
        httpx.Response(200, text="<html>a login page</html>"),
        httpx.Response(200, json={"status": "success"}),
    ],
)
def test_failures_are_not_reported_as_an_outage(answer):
    def respond(request):
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = PrometheusMetrics("http://p", "shop", httpx.MockTransport(respond))

    with pytest.raises(MetricsUnavailableError, match="nothing about the health"):
        asyncio.run(client.snapshot(AT))
