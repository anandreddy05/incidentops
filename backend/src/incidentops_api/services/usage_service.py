"""Aggregated outcomes and usage of investigations, for the metrics page."""

import math
from collections import Counter
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from incidentops_api.models import Investigation
from incidentops_api.schemas.metrics import MetricsSummaryResponse


def percentile(values: Sequence[float], percent: float) -> float | None:
    """Nearest-rank percentile: always one of the values."""
    if not values:
        return None
    rank = max(1, math.ceil(percent / 100 * len(values)))
    return sorted(values)[rank - 1]


def _average(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize_investigations(db: Session) -> MetricsSummaryResponse:
    """Count all investigations and add up the usage of those that were measured.

    Computed in Python because SQLite, used in tests, has no percentiles.
    """
    rows = db.execute(
        select(
            Investigation.status,
            Investigation.category,
            Investigation.tokens_total,
            Investigation.cost_total,
            Investigation.latency_ms,
        )
    ).all()
    # Latency is stored when an agent run ends. Pending, running, interrupted
    # and rule-based investigations have none.
    measured = [row for row in rows if row.latency_ms is not None]
    tokens = [row.tokens_total or 0 for row in measured]
    costs = [row.cost_total for row in measured if row.cost_total]
    latencies = [row.latency_ms for row in measured]
    return MetricsSummaryResponse(
        investigations=len(rows),
        by_status=Counter(row.status for row in rows),
        by_category=Counter(row.category for row in rows if row.category),
        measured_runs=len(measured),
        tokens_total=sum(tokens),
        tokens_avg=_average(tokens),
        priced_runs=len(costs),
        cost_total=sum(costs) if costs else None,
        cost_avg=_average(costs),
        latency_ms_p50=percentile(latencies, 50),
        latency_ms_p95=percentile(latencies, 95),
    )
