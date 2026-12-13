"""The eval harness: scenarios, scoring, the naive baseline and a full run with
a fake LLM. The agent's real quality is measured by ``python -m evals.run``.
"""

import asyncio
import subprocess
from pathlib import Path

import pytest
from agent_fakes import FakeChatModel, ai, ai_report
from pydantic import SecretStr
from remediation_fakes import (
    BROKEN,
    CODE,
    FIXED,
    READ,
    RUN,
    TEST_DATABASE_URL,
    WRITE_FIX,
    WRITE_TEST,
    add_investigation,
    create_repository,
    use_own_interpreter,
)
from sqlalchemy import select, text

from evals import run as evals_run
from evals.fixes import check_fix, check_hidden_test, lab_test_database
from evals.naive import NAIVE_PROMPT, build_naive_tools, read_repository_file
from evals.scenarios import (
    SNAPSHOTS,
    FixtureMetrics,
    Scenario,
    load_scenarios,
    patched_clone,
)
from evals.scoring import (
    blamed_location,
    percentile,
    remediation_scorecard,
    score,
    scorecard,
)
from incidentops_api.agents import investigation_agent
from incidentops_api.agents.investigation_agent import SYSTEM_PROMPT
from incidentops_api.core.config import get_settings
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.graph import writer
from incidentops_api.services.investigation_context import InvestigationContext
from incidentops_api.services.metrics_service import METRICS

SOURCE = """\
def price(item):
    return item.price


def total(items):
    return sum(price(item) for item in items)
"""
PATCH = """\
--- a/shop/orders.py
+++ b/shop/orders.py
@@ -1,5 +1,5 @@
 def price(item):
-    return item.price
+    return item.cost
 
 
 def total(items):
"""


def git(repo, *args):
    completed = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


@pytest.fixture
def lab(tmp_path):
    """A small stand-in for the lab: a git repository with one commit."""
    repo = tmp_path / "lab"
    (repo / "shop").mkdir(parents=True)
    (repo / "shop" / "__init__.py").write_text("")
    (repo / "shop" / "orders.py").write_text(SOURCE, newline="\n")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    return repo


@pytest.fixture
def scenario(tmp_path):
    patch = tmp_path / "bug.patch"
    patch.write_text(PATCH, newline="\n")
    frame = {"file": "/srv/app/shop/orders.py", "line": 2, "function": "price"}
    return Scenario(
        name="wrong-attribute",
        category="code",
        file="shop/orders.py",
        function="price",
        events=[
            {
                "event_type": "http.server.error",
                "service": "shop",
                "message": "HTTP 500",
                "attributes": {
                    "status_code": 500,
                    "route": "/orders",
                    "exception_type": "AttributeError",
                    "stack_frames": [frame],
                },
            }
        ],
        metrics={name: dict.fromkeys(METRICS, 1.0) for name in SNAPSHOTS},
        patch=patch,
    )


def code_evidence(**fields):
    empty = {"symbol_id": None, "file": None, "line": None}
    return {"kind": "code", "note": "n", **empty, **fields}


# Scenarios


def test_the_scenarios_are_complete():
    scenarios = load_scenarios()

    categories = [scenario.category for scenario in scenarios]
    assert categories.count("code") == 6
    assert set(categories) == {"code", "infrastructure", "configuration"}
    for scenario in scenarios:
        is_code = scenario.category == "code"
        assert (scenario.patch is not None) == is_code
        assert bool(scenario.file and scenario.function) == is_code
        assert (scenario.hidden_test is not None) == is_code
        assert set(scenario.metrics) == set(SNAPSHOTS)
        assert all(set(values) == set(METRICS) for values in scenario.metrics.values())
        for event in scenario.events:
            assert event["attributes"]["status_code"] == 500
            assert event["attributes"]["stack_frames"]
        if is_code:
            # Otherwise the patch changes a different file than the answer.
            assert f"+++ b/{scenario.file}" in scenario.patch.read_text()


def test_unknown_scenarios_are_refused():
    with pytest.raises(LookupError, match="nope"):
        load_scenarios(["nope"])


def test_patched_clone_leaves_the_lab_alone_and_is_deleted(lab, scenario):
    head = git(lab, "rev-parse", "HEAD")

    with patched_clone(lab, scenario.patch, head) as clone:
        assert "item.cost" in (clone / "shop" / "orders.py").read_text()
        # The path must not give the answer away.
        assert scenario.name not in str(clone)
        # The coding agent clones the last commit, so the bug has to be in it.
        assert git(clone, "status", "--porcelain") == ""
        assert "item.cost" in git(clone, "show", "HEAD:shop/orders.py")

    assert not clone.parent.exists()
    assert (lab / "shop" / "orders.py").read_text() == SOURCE
    assert git(lab, "status", "--porcelain") == ""


def test_clone_is_deleted_when_the_patch_does_not_apply(lab, tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    patch = tmp_path / "other.patch"
    patch.write_text(PATCH.replace("item.price", "item.amount"), newline="\n")

    with (
        pytest.raises(subprocess.CalledProcessError),
        patched_clone(lab, patch, "HEAD"),
    ):
        pass

    assert not list(tmp_path.glob("incidentops-evals-*"))


def test_fixture_metrics_reach_the_agent_by_snapshot(tmp_path, scenario):
    sessions = evals_run.open_database(tmp_path / "evals.db")
    with sessions() as db:
        event = evals_run.TelemetryEventCreate(**scenario.events[0])
        incident_id = evals_run.ingest_event(event, db).incident_id
    snapshots = {
        name: dict.fromkeys(METRICS, float(index))
        for index, name in enumerate(SNAPSHOTS)
    }
    context = InvestigationContext(
        sessions, incident_id, None, FixtureMetrics(snapshots, "shop")
    )

    for _ in range(2):
        result = asyncio.run(context.get_metrics())
        assert [result[name]["requests"] for name in SNAPSHOTS] == [0.0, 1.0, 2.0]


def test_an_older_database_gets_the_new_columns(tmp_path):
    path = tmp_path / "evals.db"
    with evals_run.open_database(path)() as db:
        db.add(evals_run.Incident(title="old"))
        db.flush()
        db.execute(text("ALTER TABLE incidents DROP COLUMN handled_by"))
        db.commit()

    with evals_run.open_database(path)() as db:
        (incident,) = db.scalars(select(evals_run.Incident))
        assert (incident.title, incident.handled_by) == ("old", None)


# Scoring


def test_blamed_location_is_the_function_to_change():
    blamed = {"file": "app/orders.py", "function": "checkout", "verified": True}
    evidence = [code_evidence(file="app/main.py", line=3)]

    assert blamed_location({"function_to_change": blamed, "evidence": evidence}) == (
        "app/orders.py",
        "checkout",
    )
    assert blamed_location({"function_to_change": None, "evidence": evidence}) == (
        None,
        None,
    )
    assert blamed_location(None) == (None, None)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (("code", "shop/orders.py", "price"), (True, True, True)),
        (("code", "shop/orders.py", "total"), (True, True, False)),
        (("code", "shop/cart.py", "price"), (True, False, False)),
        (("unknown", "shop/orders.py", "price"), (False, False, False)),
        ((None, None, None), (False, False, False)),
    ],
)
def test_score_of_a_code_bug(scenario, answer, expected):
    assert tuple(score(scenario, *answer).values()) == expected


def test_root_cause_location_does_not_apply_to_other_failures():
    (scenario,) = load_scenarios(["database-down"])

    assert score(scenario, "infrastructure", None, None) == {
        "category_correct": True,
        "file_correct": None,
        "function_correct": None,
    }


def test_percentile_is_one_of_the_values():
    assert percentile([], 50) is None
    assert percentile([30, 10, 20], 50) == 20
    assert percentile([30, 10, 20], 95) == 30
    assert percentile(list(range(1, 101)), 95) == 95


def test_scorecard_counts_failed_runs_as_wrong():
    run = {"input_tokens": 90, "output_tokens": 10, "cost_usd": 0.5, "latency_ms": 100}
    right = {"category_correct": True, "file_correct": True, "function_correct": False}
    not_code = {
        "category_correct": True,
        "file_correct": None,
        "function_correct": None,
    }
    card = scorecard(
        [
            {**run, **right, "status": "completed"},
            {**run, **not_code, "status": "needs_review"},
            {**run, **dict.fromkeys(right, False), "status": "failed"},
        ]
    )

    assert card["category"] == {"correct": 2, "total": 3}
    assert card["file"] == {"correct": 1, "total": 2}
    assert card["function"] == {"correct": 0, "total": 2}
    assert card["failed"] == 1
    assert card["tokens_mean"] == 100
    assert card["cost_usd_total"] == 1.5
    assert "2/3 (67%)" in evals_run.format_scorecard(card)


# Fixes

HIDDEN_TEST = (
    "from orders import total\n\n\ndef test_empty():\n    assert total([]) == 0\n"
)
WRONG_FIX = BROKEN.replace("+ 1", "+ (not prices)")


def diff_to(repository, content):
    """The change that turns the broken code into ``content``, as a patch."""
    original = (repository / CODE).read_bytes()
    (repository / CODE).write_text(content, newline="\n")
    # Not `git()`, which strips the final newline a patch needs.
    diff = subprocess.run(
        ["git", "-C", str(repository), "diff"], check=True, capture_output=True
    ).stdout.decode()
    (repository / CODE).write_bytes(original)
    return diff


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """The broken repository of the coding agent's tests, checked for real but
    without ``uv sync``.
    """
    use_own_interpreter(monkeypatch)
    monkeypatch.setattr(
        get_settings(), "lab_test_database_url", SecretStr(TEST_DATABASE_URL)
    )
    return create_repository(tmp_path / "shop")


@pytest.fixture
def hidden_test(tmp_path):
    path = tmp_path / "hidden_test.py"
    path.write_text(HIDDEN_TEST)
    return path


def test_check_fix_runs_the_hidden_test_on_the_fixed_code(shop, hidden_test):
    right = check_fix(shop, diff_to(shop, FIXED), hidden_test)
    wrong = check_fix(shop, diff_to(shop, WRONG_FIX), hidden_test)

    assert (right["hidden_passed"], right["suite_passed"]) == (True, True)
    assert right["output"] is None
    # The repository's own tests do not notice this one.
    assert (wrong["hidden_passed"], wrong["suite_passed"]) == (False, True)
    assert "test_empty" in wrong["output"]
    assert git(shop, "status", "--porcelain") == ""


def test_check_fix_notices_a_broken_existing_test(shop, hidden_test):
    broken = FIXED.replace("len(prices)", "0")

    result = check_fix(shop, diff_to(shop, broken), hidden_test)

    assert (result["hidden_passed"], result["suite_passed"]) == (True, False)


def test_a_hidden_test_must_fail_with_the_bug(shop, tmp_path, hidden_test, scenario):
    patch = tmp_path / "shop.patch"
    (shop / CODE).write_text(FIXED, newline="\n")
    git(shop, "commit", "-qam", "healthy")
    patch.write_text(diff_to(shop, BROKEN), newline="\n")
    fields = {**vars(scenario), "patch": patch, "hidden_test": hidden_test}

    assert check_hidden_test(Scenario(**fields), shop, "HEAD")

    hidden_test.write_text("def test_nothing():\n    pass\n")
    assert not check_hidden_test(Scenario(**fields), shop, "HEAD")


def test_checks_need_a_test_database(monkeypatch):
    with pytest.raises(ValueError, match="not configured"):
        lab_test_database()
    monkeypatch.setattr(
        get_settings(), "lab_test_database_url", SecretStr("postgresql://h/shop")
    )
    with pytest.raises(ValueError, match="must name a test database"):
        lab_test_database()


def test_remediate_runs_the_coding_agent_and_checks_its_fix(
    repository, sessions, script_llm, hidden_test, scenario
):
    script_llm(READ, ai(calls=[WRITE_FIX, WRITE_TEST, RUN]))
    run = {
        "status": "completed",
        "investigation_id": str(add_investigation(sessions)),
    }
    scenario = Scenario(**{**vars(scenario), "hidden_test": hidden_test})

    fix = asyncio.run(evals_run.remediate(run, scenario, repository, sessions))

    assert (fix["status"], fix["error"]) == ("awaiting_review", None)
    assert (fix["hidden_passed"], fix["suite_passed"]) == (True, True)
    assert fix["attempts"] == 1
    assert fix["input_tokens"] > 0
    assert fix["llm_calls"] == 2
    assert "+    return sum(prices)" in fix["diff"]


def test_remediate_respects_the_confidence_gate(sessions, scenario, tmp_path):
    run = {"status": "needs_review"}

    assert asyncio.run(evals_run.remediate(run, scenario, tmp_path, sessions)) is None


def test_fix_success_counts_every_run():
    usage = {"input_tokens": 90, "output_tokens": 10, "cost_usd": 0, "latency_ms": 50}

    def fix(status, hidden, suite, attempts):
        return {
            "remediation": {
                **usage,
                "status": status,
                "hidden_passed": hidden,
                "suite_passed": suite,
                "attempts": attempts,
            }
        }

    card = remediation_scorecard(
        [
            fix("awaiting_review", True, True, 1),
            fix("awaiting_review", False, True, 2),
            fix("failed", True, True, 3),
            {"remediation": None},
        ]
    )

    assert card["started"] == {"correct": 3, "total": 4}
    assert card["proposed"] == {"correct": 2, "total": 4}
    assert card["hidden_test"] == {"correct": 1, "total": 4}
    assert card["existing_suite"] == {"correct": 2, "total": 4}
    assert card["given_up_but_right"] == 1
    assert card["attempts_mean"] == 2
    assert card["tokens_mean"] == 100
    assert remediation_scorecard([{"remediation": None}])["started"]["correct"] == 0


# Naive baseline


def test_baseline_has_no_graph_tools():
    names = {tool.name for tool in build_naive_tools(context=None)}

    assert names == {
        "get_incident_events",
        "query_metrics",
        "grep_repository",
        "read_file",
    }
    for graph_tool in ("symbol", "neighbors"):
        assert graph_tool in SYSTEM_PROMPT
        assert graph_tool not in NAIVE_PROMPT


def test_read_file_stays_inside_the_repository(lab, monkeypatch):
    monkeypatch.setattr(get_settings(), "evidence_repo_path", lab)
    (lab.parent / "secret.txt").write_text("secret")

    result = read_repository_file("shop/orders.py")

    assert result["file"] == "shop/orders.py"
    assert result["source"].splitlines()[1] == "2:     return item.price"
    for path in ("../secret.txt", str(lab.parent / "secret.txt"), "shop", "no.py"):
        with pytest.raises(LookupError, match="No such file"):
            read_repository_file(path)


# Full run


@pytest.mark.neo4j
@pytest.mark.parametrize("agent", [evals_run.GRAPH, evals_run.NAIVE])
def test_run_scenario(agent, lab, scenario, tmp_path, monkeypatch):
    """Clone, ingest, post, investigate and score, with a fake LLM."""
    settings = get_settings()
    monkeypatch.setattr(settings, "evidence_repo_path", Path("configured"))
    read, evidence = {
        evals_run.GRAPH: (
            ("read_symbol_source", {"symbol_id": "shop.orders:price"}),
            code_evidence(symbol_id="shop.orders:price"),
        ),
        evals_run.NAIVE: (
            ("read_file", {"file": "shop/orders.py"}),
            code_evidence(file="shop/orders.py", line=2),
        ),
    }[agent]
    replies = [
        ai(calls=[("get_incident_events", {}), read]),
        ai("item.cost does not exist"),
        ai_report(
            file_to_change="shop/orders.py",
            function_to_change="price",
            evidence=[evidence],
        ),
    ]
    # Two runs: the second must not join the incident of the first.
    model = FakeChatModel(messages=iter(replies * 2))
    monkeypatch.setattr(investigation_agent, "get_llm", lambda: model)
    sessions = evals_run.open_database(tmp_path / "evals.db")
    written = []
    delete_repository = writer.delete_repository

    async def delete(driver, repository):
        written.append(await writer.count_repository(driver, repository))
        await delete_repository(driver, repository)
        written.append(await writer.count_repository(driver, repository))

    monkeypatch.setattr(evals_run, "delete_repository", delete)

    async def main():
        # The investigation uses the process-wide connection, so it has to be
        # closed on the event loop it was opened on.
        if not await neo4j_connection.try_connect():
            return None
        try:
            return await evals_run.run_scenario(
                scenario,
                agent,
                2,
                lab,
                sessions,
                neo4j_connection.driver,
                commit="HEAD",
            )
        finally:
            await neo4j_connection.close()

    outcome = asyncio.run(main())
    if outcome is None:
        pytest.skip("Neo4j is unavailable")

    _, runs = outcome
    assert len(runs) == 2
    for result in runs:
        assert result["error"] is None
        assert result["status"] == "completed"
        assert (result["file"], result["function"]) == ("shop/orders.py", "price")
        assert result["function_correct"]
        assert (result["input_tokens"], result["output_tokens"]) == (300, 60)
        assert result["llm_calls"] == 3
        assert sorted(result["tools"]) == sorted(["get_incident_events", read[0]])
    # The agent read the patched code.
    assert "item.cost" in str(model.prompts[1])
    # Both the subgraph and the setting are cleaned up.
    assert [counts["repositories"] for counts in written] == [1, 0]
    assert settings.evidence_repo_path == Path("configured")
