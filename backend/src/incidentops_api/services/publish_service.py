"""Publishing an approved fix: a branch on GitHub and a pull request.

This is the only code that sends anything to the target's remote. It starts with
the recorded approval (:func:`load_approved_fix`), and what it pushes is the
approved diff from the database, applied to a fresh clone. The agent's workspace
is not used: the model's tests ran there and could have left git hooks or
settings behind, which would run with the token.

Only the fix's own branch is pushed, never with force. Nothing is merged.
"""

import asyncio
import base64
import hashlib
import re
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote

import httpx
from fastapi.concurrency import run_in_threadpool
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.core.config import get_settings
from incidentops_api.models import Approval, Incident, Investigation, Remediation
from incidentops_api.services.remediation_service import remediation_config
from incidentops_api.services.workspace import run_git

API_URL = "https://api.github.com"
TIMEOUT_SECONDS = 30.0

MAX_TITLE_CHARS = 100
MAX_TEXT_CHARS = 2_000

_REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
# The branches ``create_remediation`` names.
_FIX_BRANCH = re.compile(r"incidentops/fix-[0-9a-f]{8}")


class PublishError(RuntimeError):
    """GitHub refused a request, or the fix cannot go there."""


@dataclass(frozen=True)
class GitHubConfig:
    """Where fixes are published."""

    repository: str
    token: SecretStr

    @property
    def remote_url(self) -> str:
        return f"https://github.com/{self.repository}.git"


def github_config() -> GitHubConfig:
    """The checked configuration.

    Raises:
        ValueError: ``LAB_REPO`` or ``GITHUB_TOKEN`` is missing, or ``LAB_REPO``
            is not ``owner/name``.
    """
    settings = get_settings()
    if not settings.lab_repo:
        raise ValueError("LAB_REPO is not configured")
    if not _REPOSITORY.fullmatch(settings.lab_repo):
        raise ValueError("LAB_REPO must have the form owner/name")
    if settings.github_token is None or not settings.github_token.get_secret_value():
        raise ValueError("GITHUB_TOKEN is not configured")
    return GitHubConfig(settings.lab_repo, settings.github_token)


def diff_hash(diff: str) -> str:
    """Identifies a change in :class:`Approval`."""
    return hashlib.sha256(diff.encode()).hexdigest()


@dataclass(frozen=True)
class ApprovedFix:
    """What gets published."""

    branch: str
    base_commit: str
    diff: str
    timestamp: int
    title: str
    body: str


def _plain(text: str | None, limit: int) -> str:
    """Text from the model or from telemetry for GitHub: cut, and without
    mentions, because ``@app.get`` would notify the user ``app``.
    """
    return (text or "").strip()[:limit].replace("@", "@\u200b")


def _body(investigation: Investigation, remediation: Remediation) -> str:
    target = (investigation.report or {}).get("function_to_change") or {}
    results = remediation.test_results or {}
    lines = [
        "**Root cause, according to the AI investigation:** "
        + _plain(investigation.root_cause, MAX_TEXT_CHARS),
        "",
    ]
    if target:
        lines += [f"**It names:** `{target['function']}` in `{target['file']}`", ""]
    lines += [
        f"**Tests:** {results.get('tests', 0)} ran in IncidentOps and passed.",
        "",
        "New tests, which fail without the fix:",
        *(f"- `{name}`" for name in results.get("regression_tests", [])),
        "",
        "Written by the IncidentOps coding agent and approved by a human.",
        "",
        f"Remediation `{remediation.id}`",
    ]
    return "\n".join(lines)


def load_approved_fix(db: Session, remediation_id: uuid.UUID) -> ApprovedFix:
    """The fix to publish, if a human approved exactly this change.

    Raises:
        LookupError: The remediation does not exist.
        PermissionError: There is no approval of the stored diff, or the branch
            is not one of a fix.
    """
    remediation = db.get(Remediation, remediation_id)
    if remediation is None:
        raise LookupError("Remediation not found")
    approval = remediation.diff and db.scalar(
        select(Approval.id)
        .where(
            Approval.remediation_id == remediation_id,
            Approval.decision == "approve",
            Approval.diff_sha256 == diff_hash(remediation.diff),
        )
        .limit(1)
    )
    if not approval or remediation.status != "approved":
        raise PermissionError("No human approved this change")
    if not _FIX_BRANCH.fullmatch(remediation.branch):
        raise PermissionError(f"Not the branch of a fix: {remediation.branch}")
    investigation = db.get(Investigation, remediation.investigation_id)
    incident = db.get(Incident, investigation.incident_id)
    title = " ".join(_plain(incident.title, MAX_TITLE_CHARS).split())
    return ApprovedFix(
        branch=remediation.branch,
        base_commit=remediation.base_commit,
        diff=remediation.diff,
        timestamp=int(remediation.created_at.timestamp()),
        title=f"fix: {title}",
        body=_body(investigation, remediation),
    )


def push_fix(
    fix: ApprovedFix, source: Path, directory: Path, github: GitHubConfig
) -> None:
    """Commit the fix on its base commit in a temporary clone of ``source`` under
    ``directory``, and push it to its own branch.

    The same fix always gives the same commit, so a push can be repeated.

    Raises:
        WorkspaceError: A git command failed, for example because the branch
            exists with other commits.
    """
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="publish-", dir=directory, ignore_cleanup_errors=True
    ) as temporary:
        clone, patch = Path(temporary) / "clone", Path(temporary) / "fix.patch"
        run_git(
            Path(temporary),
            *("clone", "--quiet", "--no-hardlinks", "--no-checkout"),
            *("-c", "core.autocrlf=false", str(source), str(clone)),
        )
        run_git(clone, "remote", "remove", "origin")
        run_git(clone, "checkout", "--quiet", "-B", fix.branch, fix.base_commit)
        # Bytes, so that Windows line endings inside the diff stay as they are.
        patch.write_bytes(fix.diff.encode())
        run_git(clone, "apply", "--index", "--whitespace=nowarn", str(patch))
        date = f"{fix.timestamp} +0000"
        identity = {
            f"GIT_{role}_{key}": value
            for role in ("AUTHOR", "COMMITTER")
            for key, value in (
                ("NAME", "IncidentOps"),
                ("EMAIL", "incidentops@example.invalid"),
                ("DATE", date),
            )
        }
        run_git(
            clone,
            *("commit", "--quiet", "--no-gpg-sign", "-m", fix.title),
            **identity,
        )
        run_git(
            clone,
            *("push", "--quiet", github.remote_url),
            f"HEAD:refs/heads/{fix.branch}",
            **_credentials(github.token),
        )


def _credentials(token: SecretStr) -> dict[str, str]:
    """Git settings as environment variables, so that the token is neither on
    the command line nor on disk. No other credentials of this computer are used.
    """
    basic = base64.b64encode(f"x-access-token:{token.get_secret_value()}".encode())
    options = (
        ("credential.helper", ""),
        (
            "http.https://github.com/.extraheader",
            f"Authorization: Basic {basic.decode()}",
        ),
    )
    variables = {"GIT_CONFIG_COUNT": str(len(options))}
    for index, (key, value) in enumerate(options):
        variables[f"GIT_CONFIG_KEY_{index}"] = key
        variables[f"GIT_CONFIG_VALUE_{index}"] = value
    return variables


class GitHubClient:
    """The few GitHub API calls publishing needs.

    Args:
        config: Repository and token.
        transport: Replaces the network in tests.
    """

    def __init__(
        self, config: GitHubConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._repository = config.repository
        self._client = httpx.AsyncClient(
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {config.token.get_secret_value()}",
                "User-Agent": "incidentops",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=TIMEOUT_SECONDS,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **options: Any) -> Any:
        # Not httpx's `base_url`: it would end the repository's own URL in a
        # slash, which GitHub answers with 404.
        url = f"{API_URL}/repos/{self._repository}{path}"
        response = await self._client.request(method, url, **options)
        if not response.is_success:
            try:
                message = response.json()["message"]
            except (ValueError, LookupError, TypeError):
                message = response.reason_phrase
            raise PublishError(
                f"GitHub answered {response.status_code} to {method} "
                f"{self._repository}{path}: {message}"
            )
        return response.json()

    async def default_branch(self) -> str:
        return (await self._request("GET", ""))["default_branch"]

    async def require_published(self, commit: str, branch: str) -> None:
        """Check that a commit is on a branch of the repository. Otherwise
        pushing a fix would also publish the local commits below it, which
        nobody approved.

        Raises:
            PublishError: It is not there.
        """
        try:
            comparison = await self._request(
                "GET", f"/compare/{quote(branch, safe='')}...{commit}"
            )
            published = comparison["status"] in ("identical", "behind")
        except PublishError as exc:
            raise PublishError(
                f"Could not find commit {commit[:8]}, which the fix is based on, on "
                f"GitHub. Is it pushed to {branch}? ({exc})"
            ) from exc
        if not published:
            raise PublishError(
                f"The fix is based on commit {commit[:8]}, which is not on {branch} "
                f"of {self._repository}. Push it there first"
            )

    async def open_pull_request(self, fix: ApprovedFix, base: str) -> str:
        """URL of the fix's pull request; an open one is reused."""
        owner = self._repository.partition("/")[0]
        existing = await self._request(
            "GET",
            "/pulls",
            params={"head": f"{owner}:{fix.branch}", "base": base, "state": "open"},
        )
        pull_request = (
            existing[0]
            if existing
            else await self._request(
                "POST",
                "/pulls",
                json={
                    "title": fix.title,
                    "head": fix.branch,
                    "base": base,
                    "body": fix.body,
                },
            )
        )
        return pull_request["html_url"]


def _load(
    session_factory: sessionmaker[Session], remediation_id: uuid.UUID
) -> ApprovedFix:
    with session_factory() as db:
        return load_approved_fix(db, remediation_id)


async def publish(
    remediation_id: uuid.UUID, session_factory: sessionmaker[Session]
) -> str:
    """Push an approved fix and open its pull request; returns its URL. Can be
    repeated after a failure.

    Raises:
        PermissionError: No human approved this change.
        PublishError: GitHub refused, or lacks the commit the fix is based on.
        ValueError: The configuration is incomplete.
        WorkspaceError: A git command failed.
        httpx.HTTPError: GitHub cannot be reached.
    """
    fix = await run_in_threadpool(_load, session_factory, remediation_id)
    config = remediation_config()
    github = github_config()
    async with GitHubClient(github) as client:
        base = await client.default_branch()
        if fix.branch == base:
            raise PermissionError("The default branch is never pushed to")
        await client.require_published(fix.base_commit, base)
        await asyncio.to_thread(
            push_fix, fix, config.repository, config.workspace_dir, github
        )
        return await client.open_pull_request(fix, base)
