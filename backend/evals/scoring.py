"""Scoring: compare reports with the expected answers and add up a scorecard."""

import math
from collections.abc import Sequence
from typing import Any

from evals.scenarios import Scenario


def blamed_location(report: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """File and function that a stored report says have to change."""
    blamed = (report or {}).get("function_to_change")
    return (blamed["file"], blamed["function"]) if blamed else (None, None)


def score(
    scenario: Scenario, category: str | None, file: str | None, function: str | None
) -> dict[str, bool | None]:
    """Which parts of a report are right. ``None``: does not apply.

    A code bug reported under another category counts as wrong in file and
    function too, whatever code the report cites.
    """
    category_correct = category == scenario.category
    if scenario.file is None:
        return {
            "category_correct": category_correct,
            "file_correct": None,
            "function_correct": None,
        }
    file_correct = category_correct and file == scenario.file
    return {
        "category_correct": category_correct,
        "file_correct": file_correct,
        "function_correct": file_correct and function == scenario.function,
    }


def percentile(values: Sequence[float], percent: float) -> float | None:
    """Nearest-rank percentile: always one of the values."""
    if not values:
        return None
    rank = max(1, math.ceil(percent / 100 * len(values)))
    return sorted(values)[rank - 1]


def _share(runs: Sequence[dict[str, Any]], key: str) -> dict[str, Any]:
    """Correct and total over the runs the question applies to."""
    answers = [run[key] for run in runs if run[key] is not None]
    return {"correct": sum(answers), "total": len(answers)}


def scorecard(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Accuracy, and usage per investigation. Failed runs count as wrong."""
    tokens = [run["input_tokens"] + run["output_tokens"] for run in runs]
    latencies = [run["latency_ms"] for run in runs]
    return {
        "runs": len(runs),
        "failed": sum(run["status"] == "failed" for run in runs),
        "category": _share(runs, "category_correct"),
        "file": _share(runs, "file_correct"),
        "function": _share(runs, "function_correct"),
        "tokens_mean": round(sum(tokens) / len(runs)),
        "tokens_p50": percentile(tokens, 50),
        "tokens_p95": percentile(tokens, 95),
        "input_tokens_total": sum(run["input_tokens"] for run in runs),
        "output_tokens_total": sum(run["output_tokens"] for run in runs),
        "cost_usd_total": sum(run["cost_usd"] for run in runs),
        "latency_ms_p50": percentile(latencies, 50),
        "latency_ms_p95": percentile(latencies, 95),
    }
