"""The human review of a fix: rejection with a revision, approval and publishing.

The LLM and GitHub's API are fakes. Git is real: the fix is pushed to a local
bare repository in place of GitHub.
"""

import asyncio
import json
import shutil
import uuid
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import httpx
import psycopg
import pytest
from agent_fakes import ai
from pydantic import SecretStr
from remediation_fakes import (
    CODE,
    FIXED,
    NEW_TEST,
    READ,
    REGRESSION_TEST,
    RUN,
    WRITE_FIX,
    WRITE_TEST,
    add_investigation,
    git,
    remediate,
    snapshot,
)
from sqlalchemy.engine import make_url

from incidentops_api.core import checkpoints
from incidentops_api.core.config import get_settings
from incidentops_api.models import Approval, Incident, Remediation
from incidentops_api.services import publish_service, remediation_service
from incidentops_api.services.publish_service import (
    GitHubClient,
    GitHubConfig,
    PublishError,
    diff_hash,
    publish,
)
from incidentops_api.services.remediation_service import fail_interrupted_remediations

TOKEN = "github-secret"
FIX = ai(calls=[WRITE_FIX, WRITE_TEST, RUN])
COMMENT = "Use a start value."
REVISED = FIXED.replace("sum(prices)", "sum(prices, 0)")
REVISE = ai(calls=[("write_file", {"path": CODE, "content": REVISED}), RUN])


class FakeGitHub:
    """GitHub's API for one repository whose files are in ``remote``."""

    def __init__(self, remote):
        self.remote = remote
        self.requests = []
        self.pull_requests = []
        # Status of the next answer to a POST, once.
        self.fail_with = None

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path.removeprefix("/repos/owner/shop")
        if path.endswith("/"):
            # Like the real API, also for the repository itself.
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "":
            return httpx.Response(200, json={"default_branch": "main"})
        if path.startswith("/compare/"):
            branch, _, commit = path.removeprefix("/compare/").partition("...")
            known = git(self.remote, "rev-list", branch).split()
            if commit not in known:
                return httpx.Response(404, json={"message": "Not Found"})
            status = "identical" if commit == known[0] else "behind"
            return httpx.Response(200, json={"status": status})
        assert path == "/pulls"
        if request.method == "GET":
            return httpx.Response(200, json=self.pull_requests)
        if self.fail_with:
            status, self.fail_with = self.fail_with, None
            return httpx.Response(status, json={"message": "Try later"})
        url = "https://github.com/owner/shop/pull/7"
        self.pull_requests.append({"html_url": url, **json.loads(request.content)})
        return httpx.Response(201, json=self.pull_requests[-1])


@pytest.fixture
def github(repository, tmp_path, monkeypatch):
    """Publishing switched on, with a local repository in place of GitHub."""
    remote = tmp_path / "github.git"
    git(tmp_path, "clone", "--quiet", "--bare", str(repository), str(remote))
    fake = FakeGitHub(remote)
    monkeypatch.setattr(get_settings(), "lab_repo", "owner/shop")
    monkeypatch.setattr(get_settings(), "github_token", SecretStr(TOKEN))
    monkeypatch.setattr(GitHubConfig, "remote_url", str(remote))
    monkeypatch.setattr(
        publish_service,
        "GitHubClient",
        partial(GitHubClient, transport=httpx.MockTransport(fake)),
    )
    return fake


@pytest.fixture
def fix_id(client, repository, script_llm, investigation_id):
    """A fix that awaits review."""
    script_llm(READ, FIX)
    result = remediate(client, investigation_id)
    assert result["status"] == "awaiting_review", result["error"]
    return result["id"]


def decide(client, fix_id, decision, **body):
    """Decide and return the remediation after the background work."""
    response = client.post(f"/api/v1/remediations/{fix_id}/{decision}", json=body)
    assert response.status_code == 202, response.text
    return client.get(f"/api/v1/remediations/{fix_id}").json()


def approvals(sessions):
    with sessions() as db:
        return db.query(Approval).order_by(Approval.created_at).all()


def change(sessions, fix_id, **values):
    with sessions() as db:
        db.query(Remediation).filter_by(id=uuid.UUID(fix_id)).update(values)
        db.commit()


def branches(github):
    return git(github.remote, "branch", "--format=%(refname:short)").split()


# Rejection


def test_rejection_with_a_comment_is_revised(client, sessions, fix_id, script_llm):
    before = client.get(f"/api/v1/remediations/{fix_id}").json()
    model = script_llm(REVISE)

    result = decide(client, fix_id, "reject", comment=COMMENT, actor="Sam")

    assert result["status"] == "awaiting_review", result["error"]
    assert result["review_rounds"] == 1
    assert "sum(prices, 0)" in result["diff"]
    assert NEW_TEST in result["diff"]
    assert result["attempts"] == 2
    assert result["tokens_total"] == 360
    assert result["base_commit"] == before["base_commit"]
    # The agent goes on in the same conversation.
    prompt = model.prompts[0]
    assert COMMENT in prompt[-1].content
    assert "total() adds 1." in prompt[1].content
    (row,) = approvals(sessions)
    assert (row.decision, row.comment, row.actor) == ("reject", COMMENT, "Sam")
    assert row.diff_sha256 == diff_hash(before["diff"])
    steps = client.get(f"/api/v1/remediations/{fix_id}/steps").json()
    assert [step["seq"] for step in steps] == list(range(1, len(steps) + 1))


def test_at_most_two_revisions(client, fix_id, script_llm, investigation_id):
    script_llm(
        REVISE,
        ai(calls=[WRITE_FIX, RUN]),
        # Of the remediation that starts over.
        READ,
        FIX,
    )
    for rounds in (1, 2):
        result = decide(client, fix_id, "reject", comment=COMMENT)
        assert (result["status"], result["review_rounds"]) == (
            "awaiting_review",
            rounds,
        )

    result = decide(client, fix_id, "reject", comment=COMMENT)

    assert (result["status"], result["review_rounds"]) == ("rejected", 2)
    assert remediate(client, investigation_id)["status"] == "awaiting_review"


def test_rejection_without_a_comment_is_final(client, sessions, fix_id, script_llm):
    async def saved_state():
        async with remediation_service.open_checkpointer() as checkpointer:
            return await checkpointer.aget_tuple(
                {"configurable": {"thread_id": fix_id}}
            )

    script_llm()
    assert asyncio.run(saved_state())

    assert decide(client, fix_id, "reject", comment="  ")["status"] == "rejected"

    assert asyncio.run(saved_state()) is None
    assert [row.decision for row in approvals(sessions)] == ["reject"]
    for decision in ("reject", "approve"):
        response = client.post(f"/api/v1/remediations/{fix_id}/{decision}")
        assert response.status_code in (409, 503)


def test_an_unchanged_fix_is_no_revision(client, fix_id, script_llm):
    model = script_llm(ai("It is fine as it is."), ai(calls=[RUN]), REVISE)

    result = decide(client, fix_id, "reject", comment=COMMENT)

    for prompt in model.prompts[1:]:
        assert "still the one that was rejected" in prompt[-1].content
    assert result["status"] == "awaiting_review"
    assert "sum(prices, 0)" in result["diff"]


def test_limits_are_per_round(client, fix_id, script_llm, monkeypatch):
    # The first round used 240 tokens.
    monkeypatch.setattr(get_settings(), "remediation_token_budget", 241)
    script_llm(ai(calls=[RUN]), REVISE)

    result = decide(client, fix_id, "reject", comment=COMMENT)

    assert result["status"] == "awaiting_review", result["error"]


def test_a_revision_can_fail(client, fix_id, script_llm, investigation_id):
    wrong = [
        ("write_file", {"path": CODE, "content": FIXED.replace("sum(prices)", text)})
        for text in ("1", "2", "3")
    ]
    script_llm(*[ai(calls=[write, RUN]) for write in wrong])

    result = decide(client, fix_id, "reject", comment=COMMENT)

    assert result["status"] == "failed"
    assert result["attempts"] == 4


def test_a_workspace_changed_since_the_review_is_not_revised(
    client, fix_id, script_llm
):
    script_llm()
    workspace = client.get(f"/api/v1/remediations/{fix_id}").json()["workspace_path"]
    Path(workspace, CODE).write_text("import os\n", encoding="utf-8")

    result = decide(client, fix_id, "reject", comment=COMMENT)

    assert result["status"] == "failed"
    assert "changed since the review" in result["error"]


def test_a_revision_needs_the_approval_of_the_agents(
    client, sessions, fix_id, script_llm
):
    script_llm()
    with sessions() as db:
        db.query(Incident).update({"handled_by": "human"})
        db.commit()

    response = client.post(
        f"/api/v1/remediations/{fix_id}/reject", json={"comment": COMMENT}
    )

    assert response.status_code == 409
    assert approvals(sessions) == []
    assert decide(client, fix_id, "reject")["status"] == "rejected"


# Approval


def test_approval_opens_a_pull_request(client, sessions, repository, github, fix_id):
    before = snapshot(repository)
    main = git(github.remote, "rev-parse", "main")
    # Publishing does not depend on the directory the model's tests ran in.
    fix = client.get(f"/api/v1/remediations/{fix_id}").json()
    shutil.rmtree(
        fix["workspace_path"],
        onexc=lambda remove, path, _: (Path(path).chmod(0o700), remove(path)),
    )

    result = decide(client, fix_id, "approve", actor="Sam")

    assert result["status"] == "pr_opened", result["error"]
    assert result["pr_url"] == "https://github.com/owner/shop/pull/7"
    branch = result["branch"]
    assert git(github.remote, "show", f"{branch}:{CODE}") == FIXED
    assert git(github.remote, "show", f"{branch}:{NEW_TEST}") == REGRESSION_TEST
    assert git(github.remote, "rev-parse", f"{branch}~1") == main
    assert git(github.remote, "rev-parse", "main") == main
    assert sorted(branches(github)) == sorted(["main", branch])
    (pull_request,) = github.pull_requests
    assert (pull_request["head"], pull_request["base"]) == (branch, "main")
    assert "total() adds 1." in pull_request["body"]
    assert github.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"
    (row,) = approvals(sessions)
    assert (row.decision, row.actor) == ("approve", "Sam")
    assert row.diff_sha256 == diff_hash(fix["diff"])
    assert snapshot(repository) == before
    assert not list(get_settings().workspace_dir.glob("publish-*"))
    assert client.post(f"/api/v1/remediations/{fix_id}/approve").status_code == 409


def test_nothing_is_published_without_an_approval(sessions, github, fix_id):
    """Neither without a record nor with one for an earlier diff."""
    change(sessions, fix_id, status="approved")
    with sessions() as db:
        for decision, diff in (("approve", "an earlier diff"), ("reject", None)):
            current = db.get(Remediation, uuid.UUID(fix_id)).diff
            db.add(
                Approval(
                    remediation_id=uuid.UUID(fix_id),
                    decision=decision,
                    diff_sha256=diff_hash(diff or current),
                )
            )
        db.commit()

    with pytest.raises(PermissionError, match="No human approved"):
        asyncio.run(publish(uuid.UUID(fix_id), sessions))

    assert github.requests == []
    assert branches(github) == ["main"]


def test_only_the_branch_of_a_fix_is_pushed(client, sessions, github, fix_id):
    change(sessions, fix_id, branch="main")

    result = decide(client, fix_id, "approve")

    assert result["status"] == "awaiting_review"
    assert "Not the branch of a fix" in result["error"]
    assert github.requests == []


def test_unpublished_commits_are_not_pushed_along(client, github, fix_id, repository):
    """The fix is based on a local commit that GitHub does not have."""
    # The remote as it was before the commit the fix is based on.
    main = git(github.remote, "rev-parse", "main").strip()
    tree = git(github.remote, "rev-parse", "main^{tree}").strip()
    other = git(
        github.remote,
        *("-c", "user.name=T", "-c", "user.email=t@example.com"),
        *("commit-tree", tree, "-m", "other"),
    ).strip()
    git(github.remote, "update-ref", "refs/heads/main", other)

    result = decide(client, fix_id, "approve")

    assert result["status"] == "awaiting_review"
    assert "Is it pushed to main?" in result["error"]
    assert branches(github) == ["main"]

    git(github.remote, "update-ref", "refs/heads/main", main)
    assert decide(client, fix_id, "approve")["status"] == "pr_opened"


def test_a_failed_publication_can_be_repeated(client, sessions, github, fix_id):
    github.fail_with = 502

    result = decide(client, fix_id, "approve")

    assert result["status"] == "awaiting_review"
    assert "502" in result["error"]
    assert "Try later" in result["error"]
    assert TOKEN not in result["error"]
    assert result["branch"] in branches(github)

    result = decide(client, fix_id, "approve")

    assert (result["status"], result["error"]) == ("pr_opened", None)
    assert [row.decision for row in approvals(sessions)] == ["approve", "approve"]


def test_an_open_pull_request_is_reused(client, github, fix_id):
    github.pull_requests = [{"html_url": "https://github.com/owner/shop/pull/3"}]

    assert decide(client, fix_id, "approve")["pr_url"].endswith("/pull/3")
    assert [request.method for request in github.requests] == ["GET"] * 3


@pytest.mark.parametrize(
    ("setting", "value"),
    [("lab_repo", None), ("lab_repo", "shop"), ("github_token", None)],
)
def test_approval_needs_the_github_configuration(
    client, sessions, github, fix_id, monkeypatch, setting, value
):
    monkeypatch.setattr(get_settings(), setting, value)

    response = client.post(f"/api/v1/remediations/{fix_id}/approve")

    assert response.status_code == 503
    assert setting.upper() in response.json()["detail"]
    assert approvals(sessions) == []


def test_mentions_are_defused():
    assert "@app" not in publish_service._plain("@app.get is missing", 100)


def test_a_diverged_commit_is_refused():
    def answer(request):
        return httpx.Response(200, json={"status": "diverged"})

    async def check():
        config = GitHubConfig("owner/shop", SecretStr(TOKEN))
        async with GitHubClient(config, httpx.MockTransport(answer)) as client:
            await client.require_published("a" * 40, "main")

    with pytest.raises(PublishError, match="not on main"):
        asyncio.run(check())


def test_unknown_remediation(client, github, script_llm):
    script_llm()
    for decision in ("approve", "reject"):
        response = client.post(f"/api/v1/remediations/{uuid.uuid4()}/{decision}")
        assert response.status_code == 404


# Restart


def test_startup_leaves_paused_fixes_alone(client, sessions, github, fix_id):
    assert fail_interrupted_remediations(sessions) == 0

    change(sessions, fix_id, status="approved")
    assert fail_interrupted_remediations(sessions) == 1

    result = client.get(f"/api/v1/remediations/{fix_id}").json()
    assert result["status"] == "awaiting_review"
    assert "interrupted" in result["error"]
    assert decide(client, fix_id, "approve")["status"] == "pr_opened"


@pytest.mark.postgres
def test_paused_agent_is_resumed_from_postgres(
    client, repository, script_llm, sessions, monkeypatch
):
    """With the real checkpointer. Each run has its own connection, graph and
    context, so nothing but the database connects the two rounds.
    """
    url = make_url(get_settings().database_url)
    admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        admin = psycopg.connect(admin_url, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    name = f"incidentops_pytest_{uuid.uuid4().hex[:8]}"
    test_url = url.set(database=name).render_as_string(hide_password=False)

    @asynccontextmanager
    async def open_checkpointer():
        async with checkpoints.open_checkpointer(test_url) as checkpointer:
            yield checkpointer

    monkeypatch.setattr(remediation_service, "open_checkpointer", open_checkpointer)
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            script_llm(READ, FIX)
            first = remediate(client, add_investigation(sessions))
            assert first["status"] == "awaiting_review", first["error"]
            model = script_llm(REVISE)

            result = decide(client, first["id"], "reject", comment=COMMENT)

            assert result["status"] == "awaiting_review", result["error"]
            assert "sum(prices, 0)" in result["diff"]
            assert len(model.prompts[0]) > 5

            assert decide(client, first["id"], "reject")["status"] == "rejected"
            with psycopg.connect(
                make_url(test_url)
                .set(drivername="postgresql")
                .render_as_string(hide_password=False)
            ) as connection:
                left = connection.execute("SELECT count(*) FROM checkpoints").fetchone()
            assert left == (0,)
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
