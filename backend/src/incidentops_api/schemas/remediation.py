"""Remediations: the coding agent's result and the API response."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

# Approval and pull request states follow in plan Step 13.
RemediationStatus = Literal["running", "awaiting_review", "failed"]

# Why the coding agent stopped.
RemediationStopReason = Literal[
    "tests_passed", "attempts_used", "token_budget", "step_limit"
]


class TestResults(BaseModel):
    """Outcome of one run of the target repository's test suite.

    ``passed`` means that the whole suite passed and that every new test file
    has a test that passes with the fix and fails without it.
    ``fails_without_fix`` is ``None`` if that was not checked: the suite did not
    pass, or the run is from before the check existed. ``output`` is the end of
    pytest's output, of the run without the fix if that one was the problem.
    """

    # Keeps pytest from collecting this class.
    __test__ = False

    passed: bool
    timed_out: bool = False
    exit_code: int | None
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    regression_tests: list[str]
    fails_without_fix: bool | None = None
    problem: str | None = None
    output: str
    duration_ms: int


class RemediationResponse(BaseModel):
    """A remediation and its result.

    ``diff`` and ``test_results`` are set once the run ended, also for a
    ``failed`` one that got that far. ``diff`` applies to ``base_commit``.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    investigation_id: uuid.UUID
    status: RemediationStatus
    branch: str
    workspace_path: str
    base_commit: str | None
    diff: str | None
    test_results: TestResults | None
    attempts: int
    pr_url: str | None
    error: str | None
    tokens_total: int | None
    cost_total: float | None
    latency_ms: int | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
