"""Scoring: compare reports with the expected answers and add up a scorecard."""

from collections.abc import Sequence
from typing import Any

from evals.scenarios import Scenario
from incidentops_api.services.usage_service import percentile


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


def _share(runs: Sequence[dict[str, Any]], key: str) -> dict[str, Any]:
    """Correct and total over the runs the question applies to."""
    answers = [run[key] for run in runs if run[key] is not None]
    return {"correct": sum(answers), "total": len(answers)}


def _usage(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Tokens, cost and latency of at least one run."""
    tokens = [run["input_tokens"] + run["output_tokens"] for run in runs]
    latencies = [run["latency_ms"] for run in runs]
    return {
        "tokens_mean": round(sum(tokens) / len(runs)),
        "tokens_p50": percentile(tokens, 50),
        "tokens_p95": percentile(tokens, 95),
        "input_tokens_total": sum(run["input_tokens"] for run in runs),
        "output_tokens_total": sum(run["output_tokens"] for run in runs),
        "cost_usd_total": sum(run["cost_usd"] for run in runs),
        "latency_ms_p50": percentile(latencies, 50),
        "latency_ms_p95": percentile(latencies, 95),
    }


def scorecard(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Accuracy, and usage per investigation. Failed runs count as wrong."""
    return {
        "runs": len(runs),
        "failed": sum(run["status"] == "failed" for run in runs),
        "category": _share(runs, "category_correct"),
        "file": _share(runs, "file_correct"),
        "function": _share(runs, "function_correct"),
        **_usage(runs),
    }


def remediation_scorecard(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Fix success out of all runs, so a fix that was never started or that the
    agent gave up on counts as wrong; usage per started remediation.

    ``hidden_test`` is the fix success. Only fixes that were ready for review
    count, because no other reaches a human; ``given_up_but_right`` is the number
    of the others whose code passes both the hidden and the existing tests.
    """
    fixes = [run["remediation"] for run in runs if run["remediation"]]

    ready = [fix for fix in fixes if fix["status"] == "awaiting_review"]

    def share(correct: int) -> dict[str, int]:
        return {"correct": correct, "total": len(runs)}

    return {
        "started": share(len(fixes)),
        "proposed": share(len(ready)),
        "hidden_test": share(sum(fix["hidden_passed"] for fix in ready)),
        "existing_suite": share(sum(fix["suite_passed"] for fix in ready)),
        "given_up_but_right": sum(
            fix["hidden_passed"] and fix["suite_passed"]
            for fix in fixes
            if fix["status"] != "awaiting_review"
        ),
        **(
            {
                "attempts_mean": sum(fix["attempts"] for fix in fixes) / len(fixes),
                **_usage(fixes),
            }
            if fixes
            else {}
        ),
    }
