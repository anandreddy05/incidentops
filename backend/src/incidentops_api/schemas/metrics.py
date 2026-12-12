"""Response body for the metrics summary."""

from pydantic import BaseModel


class MetricsSummaryResponse(BaseModel):
    """Outcomes and usage of all investigations.

    ``by_status`` and ``by_category`` count every investigation; those without a
    category (not finished, failed, or older than the agent) are left out of
    ``by_category``. Tokens, cost and latency cover only ``measured_runs``, the
    agent runs that ended, including failed ones. They are ``null`` when there
    is nothing to measure. Cost covers the ``priced_runs`` only, because runs
    made without token prices have a recorded cost of 0.
    """

    investigations: int
    by_status: dict[str, int]
    by_category: dict[str, int]
    measured_runs: int
    tokens_total: int
    tokens_avg: float | None
    priced_runs: int
    cost_total: float | None
    cost_avg: float | None
    latency_ms_p50: int | None
    latency_ms_p95: int | None
