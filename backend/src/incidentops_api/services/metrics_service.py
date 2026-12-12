"""Health metrics of the target service, read from its Prometheus.

The PromQL is fixed here: the agent picks nothing but whether to look.
"""

import asyncio
import math
from datetime import datetime
from typing import Any

import httpx

TIMEOUT_SECONDS = 5.0
WINDOW_MINUTES = 5

# The values of one snapshot that a report can cite as evidence.
METRICS = (
    "target_up",
    "up_ratio",
    "requests",
    "server_errors",
    "error_rate",
    "p95_latency_seconds",
)


class MetricsUnavailableError(RuntimeError):
    """Prometheus cannot be queried."""


def _growth(selector: str) -> str:
    """PromQL for how much each counter series grew within the window.

    ``increase()`` misses the first error of a route: its series is born with
    the value 1 and never grows. Here a series without an earlier sample, or
    with a lower value than before (a restart), counts in full.
    """
    window = f"{WINDOW_MINUTES}m"
    latest = f"last_over_time({selector}[{window}])"
    earlier = f"last_over_time({selector}[{window}] offset {window})"
    return f"(({latest} - {earlier}) >= 0 or {latest})"


def build_queries(job: str) -> dict[str, str]:
    """The PromQL of each metric Prometheus computes, for one scrape job."""
    escaped = job.replace("\\", "\\\\").replace('"', '\\"')
    selector = f'job="{escaped}"'
    errors = f'http_requests_total{{{selector},status_code=~"5.."}}'
    buckets = _growth(f"http_request_duration_seconds_bucket{{{selector}}}")
    return {
        "target_up": f"min(up{{{selector}}})",
        "up_ratio": f"avg(avg_over_time(up{{{selector}}}[{WINDOW_MINUTES}m]))",
        "requests": f"sum({_growth(f'http_requests_total{{{selector}}}')})",
        "server_errors": f"sum({_growth(errors)})",
        "p95_latency_seconds": f"histogram_quantile(0.95, sum by (le) ({buckets}))",
    }


class PrometheusMetrics:
    """Read-only client for the metrics of one Prometheus scrape job.

    Args:
        url: Base URL of Prometheus.
        job: The ``job`` label of the service.
        transport: Replaces the network in tests.
    """

    def __init__(
        self, url: str, job: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.url = url.rstrip("/")
        self.job = job
        self._transport = transport

    async def snapshot(self, at: datetime) -> dict[str, Any]:
        """The :data:`METRICS` over the ``WINDOW_MINUTES`` before ``at``.

        A metric without data is ``None``.

        Raises:
            MetricsUnavailableError: Prometheus is unreachable or answers with
                an error.
        """
        queries = build_queries(self.job)
        try:
            async with httpx.AsyncClient(
                timeout=TIMEOUT_SECONDS, transport=self._transport
            ) as client:
                results = await asyncio.gather(
                    *(self._query(client, query, at) for query in queries.values())
                )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, LookupError) as exc:
            raise MetricsUnavailableError(
                f"Prometheus cannot be queried ({type(exc).__name__}). "
                "This says nothing about the health of the service"
            ) from exc

        values: dict[str, Any] = dict(zip(queries, results, strict=True))
        if values["target_up"] is not None:
            values["target_up"] = values["target_up"] == 1
        if values["requests"] is not None:
            # No 5xx series at all means no errors, not missing data.
            values["server_errors"] = values["server_errors"] or 0.0
        values["error_rate"] = (
            round(values["server_errors"] / values["requests"], 4)
            if values["requests"]
            else None
        )
        return {name: values[name] for name in METRICS}

    async def _query(
        self, client: httpx.AsyncClient, query: str, at: datetime
    ) -> float | None:
        """The single value of an instant query, or ``None`` without data."""
        response = await client.get(
            f"{self.url}/api/v1/query",
            params={"query": query, "time": at.timestamp()},
        )
        response.raise_for_status()
        result = response.json()["data"]["result"]
        if not result:
            return None
        value = float(result[0]["value"][1])
        return round(value, 4) if math.isfinite(value) else None
