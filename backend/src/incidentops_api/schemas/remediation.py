"""Remediations: the coding agent's result, the human review and the API response."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RemediationStatus = Literal[
    "running",
    "awaiting_review",
    "revising",
    "approved",
    "pr_opened",
    "rejected",
    "failed",
]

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


class FixApproval(BaseModel):
    """``actor`` is what the caller says; there is no login to check it."""

    model_config = ConfigDict(str_strip_whitespace=True)

    actor: str | None = Field(default=None, max_length=100)


class FixRejection(FixApproval):
    """With a ``comment`` the agent revises the fix, without one it is dropped."""

    comment: str | None = Field(default=None, max_length=4_000)


class RemediationResponse(BaseModel):
    """A remediation and its result.

    ``diff`` and ``test_results`` are set once the run ended, also for a
    ``failed`` one that got that far. ``diff`` applies to ``base_commit``.
    ``review_rounds`` counts the revisions asked for. ``error`` next to
    ``awaiting_review`` says why an approved fix could not be published.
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
    review_rounds: int
    pr_url: str | None
    error: str | None
    tokens_total: int | None
    cost_total: float | None
    latency_ms: int | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
