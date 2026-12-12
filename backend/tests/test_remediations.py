"""Remediations, from the report to the stored diff: API, agent and limits.

The LLM is scripted; the clone and the files are real. Test runs are real in
``test_fix_ends_awaiting_review`` only, because they are slow.
"""

import asyncio
import importlib
import uuid

import pytest
from agent_fakes import FakeChatModel, FakeGraph, ai
from fastapi.testclient import TestClient
from pydantic import SecretStr
from remediation_fakes import (
    CODE,
    EXISTING_TEST,
    FIXED,
    NEW_TEST,
    REGRESSION_TEST,
    TEST_DATABASE_URL,
    create_repository,
    run_tests_in_process,
    snapshot,
    use_own_interpreter,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from incidentops_api import api
from incidentops_api.agents import coding_agent
from incidentops_api.core.config import BASE_DIR, get_settings
from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.main import app
from incidentops_api.models import Incident, Investigation, Remediation
from incidentops_api.services import remediation_service
from incidentops_api.services.remediation_service import (
    create_remediation,
    fail_interrupted_remediations,
    remediate_if_confident,
)

TOTAL = {
    "kind": "Function",
    "symbol_id": "orders:total",
    "qualified_name": "total",
    "file": CODE,
    "start_line": 1,
    "end_line": 2,
    "signature": "def total(prices)",
}

READ = ai(calls=[("read_file", {"path": CODE})])
WRITE_FIX = ("write_file", {"path": CODE, "content": FIXED})
WRITE_TEST = ("write_file", {"path": NEW_TEST, "content": REGRESSION_TEST})
RUN = ("run_tests", {})


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture
def client(sessions):
    def override_get_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = lambda: sessions
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def repository(request, tmp_path, monkeypatch):
    """The configured target repository, with remediation switched on."""
    use_own_interpreter(monkeypatch)
    if not request.node.get_closest_marker("real_test_run"):
        run_tests_in_process(monkeypatch)
    repository = create_repository(tmp_path / "shop")
    settings = get_settings()
    monkeypatch.setattr(settings, "evidence_repo_path", repository)
    monkeypatch.setattr(settings, "workspace_dir", tmp_path / "workspaces")
    monkeypatch.setattr(settings, "lab_test_database_url", SecretStr(TEST_DATABASE_URL))

    async def graph_queries():
        return FakeGraph(TOTAL)

    monkeypatch.setattr(remediation_service, "graph_queries", graph_queries)
    return repository


@pytest.fixture
def script_llm(monkeypatch):
    def script(*replies):
        model = FakeChatModel(messages=iter(replies))
        for module in (api, coding_agent, remediation_service):
            monkeypatch.setattr(module, "get_llm", lambda: model)
        return model

    return script


@pytest.fixture
def investigation_id(sessions):
    return add_investigation(sessions)


def add_investigation(sessions, **changes):
    values = {
        "status": "completed",
        "category": "code",
        "confidence": 0.9,
        "root_cause": "total() adds 1.",
        "report": {
            "function_to_change": {
                "file": CODE,
                "function": "total",
                "symbol_id": "orders:total",
                "verified": True,
            },
            "evidence": [],
            "suggested_actions": ["Remove the + 1."],
            "stop_reason": "finished",
        },
        "findings": [],
        **changes,
    }
    with sessions() as db:
        incident = Incident(title="Wrong total", handled_by="agents")
        db.add(incident)
        db.flush()
        investigation = Investigation(incident_id=incident.id, **values)
        db.add(investigation)
        db.commit()
        return investigation.id


def remediate(client, investigation_id):
    """Start a remediation and return it finished: ``TestClient`` runs
    background tasks before it returns.
    """
    started = client.post(f"/api/v1/investigations/{investigation_id}/remediations")
    assert started.status_code == 202, started.text
    assert started.json()["status"] == "running"
    return client.get(f"/api/v1/remediations/{started.json()['id']}").json()


@pytest.mark.real_test_run
def test_fix_ends_awaiting_review(client, repository, script_llm, investigation_id):
    before = snapshot(repository)
    model = script_llm(
        ai(calls=[("read_symbol_source", {"symbol_id": "orders:total"})]),
        READ,
        ai(calls=[WRITE_FIX, WRITE_TEST, RUN]),
    )

    result = remediate(client, investigation_id)

    assert result["status"] == "awaiting_review", result["error"]
    assert result["error"] is None
    assert result["attempts"] == 1
    assert result["branch"].startswith("incidentops/fix-")
    assert result["base_commit"]
    assert result["pr_url"] is None
    assert result["tokens_total"] == 360
    assert "-    return sum(prices) + 1" in result["diff"]
    assert NEW_TEST in result["diff"]
    assert result["test_results"]["passed"]
    assert result["test_results"]["regression_tests"] == [NEW_TEST]
    assert result["test_results"]["fails_without_fix"]
    assert snapshot(repository) == before

    task = model.prompts[0][1].content
    assert "total() adds 1." in task
    assert EXISTING_TEST in task

    steps = client.get(f"/api/v1/remediations/{result['id']}/steps").json()
    assert [step["name"] for step in steps if step["kind"] == "tool"] == [
        "read_symbol_source",
        "read_file",
        "write_file",
        "write_file",
        "run_tests",
    ]
    listed = client.get(f"/api/v1/investigations/{investigation_id}/remediations")
    assert [item["id"] for item in listed.json()] == [result["id"]]


def test_failed_tests_go_back_to_the_agent(
    client, repository, script_llm, investigation_id
):
    wrong = ("write_file", {"path": CODE, "content": FIXED.replace("sum", "max")})
    model = script_llm(
        READ,
        ai(calls=[wrong, WRITE_TEST, RUN]),
        ai(calls=[WRITE_FIX, RUN]),
    )

    result = remediate(client, investigation_id)

    assert result["status"] == "awaiting_review"
    assert result["attempts"] == 2
    assert "is 3, not 5" in model.prompts[2][-1].content


def test_gives_up_after_two_retries(client, repository, script_llm, investigation_id):
    def wrong(number):
        content = FIXED.replace("sum(prices)", f"-{number}")
        return ("write_file", {"path": CODE, "content": content})

    script_llm(
        READ,
        ai(calls=[wrong(1), WRITE_TEST, RUN]),
        ai(calls=[wrong(2), RUN]),
        ai(calls=[wrong(3), RUN]),
    )

    result = remediate(client, investigation_id)

    assert result["status"] == "failed"
    assert result["error"] == "The tests did not pass in 3 runs"
    assert result["attempts"] == 3
    assert "return -3" in result["diff"]
    assert not result["test_results"]["passed"]


def test_tests_run_even_if_the_agent_only_claims_to_be_done(
    client, repository, script_llm, investigation_id
):
    model = script_llm(
        ai("It is fixed."),
        READ,
        ai(calls=[WRITE_FIX]),
        ai("Done."),
        ai(calls=[WRITE_TEST]),
        ai("Done."),
    )

    result = remediate(client, investigation_id)

    assert "Nothing is fixed yet" in model.prompts[1][-1].content
    assert "regression test is missing" in model.prompts[4][-1].content
    assert result["status"] == "awaiting_review"
    assert result["attempts"] == 1


def test_guardrail_errors_go_back_to_the_agent(
    client, repository, script_llm, investigation_id
):
    model = script_llm(
        ai(
            calls=[
                ("write_file", {"path": EXISTING_TEST, "content": "x = 1\n"}),
                ("run_shell", {"command": "ls"}),
                ("write_file", {"path": CODE}),
            ]
        ),
        READ,
        ai(calls=[WRITE_FIX, WRITE_TEST, RUN]),
    )

    result = remediate(client, investigation_id)

    errors = [message.content for message in model.prompts[1][-3:]]
    assert "existing test file" in errors[0]
    assert "no tool 'run_shell'" in errors[1]
    assert "content" in errors[2]
    assert result["status"] == "awaiting_review"


def test_empty_reply_is_asked_again(client, repository, script_llm, investigation_id):
    script_llm(ai("\n"), READ, ai(calls=[WRITE_FIX, WRITE_TEST, RUN]))

    assert remediate(client, investigation_id)["status"] == "awaiting_review"


def test_token_budget_ends_the_run(
    client, repository, script_llm, investigation_id, monkeypatch
):
    monkeypatch.setattr(get_settings(), "remediation_token_budget", 200)
    script_llm(READ, ai(calls=[WRITE_FIX]))

    result = remediate(client, investigation_id)

    assert result["status"] == "failed"
    assert "token budget" in result["error"]
    # The requested write was not executed.
    assert result["diff"] is None


def test_step_limit_ends_the_run(
    client, repository, script_llm, investigation_id, monkeypatch
):
    monkeypatch.setattr(coding_agent, "MAX_LLM_CALLS", 2)
    script_llm(READ, ai(calls=[WRITE_FIX, WRITE_TEST]))

    result = remediate(client, investigation_id)

    assert result["status"] == "failed"
    assert "step limit" in result["error"]


def test_llm_failure_is_stored(
    client, repository, script_llm, investigation_id, monkeypatch
):
    monkeypatch.setattr(coding_agent, "RETRY_INTERVAL_SECONDS", 0.01)
    script_llm(*[ConnectionError("no answer")] * 3)

    result = remediate(client, investigation_id)

    assert result["status"] == "failed"
    assert result["error"] == "ConnectionError: no answer"
    assert result["base_commit"]


def test_uncommitted_code_is_not_fixed(
    client, repository, script_llm, investigation_id
):
    script_llm()
    (repository / CODE).write_text("def total(prices):\n    return 0\n")

    result = remediate(client, investigation_id)

    assert result["status"] == "failed"
    assert "uncommitted changes" in result["error"]


def test_only_one_active_remediation(client, repository, script_llm, investigation_id):
    script_llm(READ, ai(calls=[WRITE_FIX, WRITE_TEST, RUN]))
    remediate(client, investigation_id)

    again = client.post(f"/api/v1/investigations/{investigation_id}/remediations")

    assert again.status_code == 409
    assert "already has a remediation" in again.json()["detail"]


def test_a_failed_remediation_can_be_tried_again(
    client, repository, script_llm, investigation_id, sessions
):
    with sessions() as db:
        failed = create_remediation(db, investigation_id)
        failed.status = "failed"
        db.commit()
    script_llm(READ, ai(calls=[WRITE_FIX, WRITE_TEST, RUN]))

    assert remediate(client, investigation_id)["status"] == "awaiting_review"


def test_reports_without_a_code_defect_are_refused(
    client, repository, script_llm, sessions
):
    script_llm()
    for changes in ({"category": "infrastructure"}, {"report": None}):
        investigation_id = add_investigation(sessions, **changes)
        response = client.post(
            f"/api/v1/investigations/{investigation_id}/remediations"
        )
        assert response.status_code == 409


def test_unknown_ids(client, repository, script_llm):
    script_llm()
    unknown = uuid.uuid4()

    for path in (
        f"investigations/{unknown}/remediations",
        f"remediations/{unknown}",
        f"remediations/{unknown}/steps",
    ):
        assert client.get(f"/api/v1/{path}").status_code == 404
    assert (
        client.post(f"/api/v1/investigations/{unknown}/remediations").status_code == 404
    )


@pytest.mark.parametrize(
    ("setting", "value", "problem"),
    [
        ("workspace_dir", None, "WORKSPACE_DIR is not configured"),
        ("workspace_dir", BASE_DIR / "workspaces", "must be outside"),
        ("lab_test_database_url", None, "LAB_TEST_DATABASE_URL is not configured"),
        (
            "lab_test_database_url",
            SecretStr("postgresql+psycopg://lab:pw@localhost:5434/incidentops_lab"),
            "test database",
        ),
    ],
)
def test_missing_or_unsafe_configuration(
    client,
    repository,
    script_llm,
    investigation_id,
    monkeypatch,
    setting,
    value,
    problem,
):
    script_llm()
    monkeypatch.setattr(get_settings(), setting, value)

    response = client.post(f"/api/v1/investigations/{investigation_id}/remediations")

    assert response.status_code == 503
    assert problem in response.json()["detail"]
    assert "pw" not in response.json()["detail"]


def test_workspace_inside_the_target_repository_is_refused(
    client, repository, script_llm, investigation_id, monkeypatch
):
    script_llm()
    monkeypatch.setattr(get_settings(), "workspace_dir", repository / "workspaces")

    response = client.post(f"/api/v1/investigations/{investigation_id}/remediations")

    assert response.status_code == 503
    assert "must be outside" in response.json()["detail"]


def remediations(sessions):
    with sessions() as db:
        return db.query(Remediation).all()


def test_confident_report_starts_the_agent(repository, script_llm, sessions):
    script_llm(READ, ai(calls=[WRITE_FIX, WRITE_TEST, RUN]))

    asyncio.run(remediate_if_confident(add_investigation(sessions), sessions))

    assert [row.status for row in remediations(sessions)] == ["awaiting_review"]


@pytest.mark.parametrize(
    "changes",
    [
        {"confidence": 0.5},
        {"category": "configuration"},
        {"status": "failed", "category": None, "confidence": None, "report": None},
    ],
)
def test_other_reports_do_not_start_the_agent(
    repository, script_llm, sessions, changes
):
    script_llm()

    asyncio.run(
        remediate_if_confident(add_investigation(sessions, **changes), sessions)
    )

    assert remediations(sessions) == []


@pytest.mark.parametrize(
    "changes", [{"handled_by": "human"}, {"handled_by": None}, {"status": "resolved"}]
)
def test_coding_agent_needs_human_approval(
    client, repository, script_llm, sessions, investigation_id, changes
):
    """Also when a human takes over while the investigation runs."""
    script_llm()
    with sessions() as db:
        db.query(Incident).update(changes)
        db.commit()

    asyncio.run(remediate_if_confident(investigation_id, sessions))
    response = client.post(f"/api/v1/investigations/{investigation_id}/remediations")

    assert response.status_code == 409
    assert remediations(sessions) == []


def test_no_automatic_start_without_configuration(script_llm, sessions):
    script_llm()

    asyncio.run(remediate_if_confident(add_investigation(sessions), sessions))

    assert remediations(sessions) == []


def test_running_an_investigation_is_followed_by_the_gate(
    client, script_llm, sessions, monkeypatch
):
    """The order matters: the gate reads the report the investigation stored."""
    script_llm()
    calls = []

    def record(name):
        async def task(investigation_id, session_factory):
            calls.append((name, investigation_id))

        return task

    monkeypatch.setattr(api, "run_investigation", record("investigate"))
    monkeypatch.setattr(api, "remediate_if_confident", record("remediate"))
    investigation_id = add_investigation(sessions, status="pending", report=None)

    client.post(f"/api/v1/investigations/{investigation_id}/run")

    assert calls == [("investigate", investigation_id), ("remediate", investigation_id)]


def test_interrupted_remediations_are_failed(repository, sessions, investigation_id):
    with sessions() as db:
        create_remediation(db, investigation_id)

    assert fail_interrupted_remediations(sessions) == 1

    (row,) = remediations(sessions)
    assert (row.status, row.error) == ("failed", "interrupted")


def test_startup_fails_interrupted_remediations(monkeypatch):
    main = importlib.import_module("incidentops_api.main")
    called = []
    monkeypatch.setattr(
        main, "fail_interrupted_remediations", lambda factory: called.append(1) or 1
    )

    with TestClient(app):
        pass

    assert called == [1]
