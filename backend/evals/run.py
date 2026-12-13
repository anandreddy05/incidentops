"""Run the eval scenarios and print a scorecard::

    uv run python -m evals.run [--baseline naive | --fix] [--scenario NAME]
                               [--repeat N]

Calls the live LLM, which costs money, and needs Neo4j. For each scenario the
lab is cloned and patched, the clone is ingested into the graph as a repository
of its own, the recorded events are posted and the agent investigates. Clone and
subgraph are deleted afterwards. With ``--fix`` only the code bugs run, the coding
agent goes on after every confident report, and its fix is checked with a hidden
test (:mod:`evals.fixes`); nothing is pushed. Incidents, traces and the summary cache go to
an SQLite file of the evals, never to the operational database.
"""

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.concurrency import run_in_threadpool
from langgraph.checkpoint.memory import InMemorySaver
from neo4j import AsyncDriver
from sqlalchemy import Engine, create_engine, inspect, text, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateColumn

from evals.fixes import check_fix, lab_test_database
from evals.naive import NAIVE_PROMPT, build_naive_tools
from evals.scenarios import (
    LAB_COMMIT,
    FixtureMetrics,
    Scenario,
    load_scenarios,
    patched_clone,
)
from evals.scoring import (
    blamed_location,
    remediation_scorecard,
    score,
    scorecard,
)
from incidentops_api.api import ingest_event
from incidentops_api.core.config import get_settings
from incidentops_api.core.llm import get_llm
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.base import Base
from incidentops_api.graph.writer import delete_repository
from incidentops_api.models import (
    Incident,
    Investigation,
    Remediation,
    RepositoryIngestion,
)
from incidentops_api.schemas.event import TelemetryEventCreate
from incidentops_api.services.decision_service import decide
from incidentops_api.services.ingestion_service import repository_name, run_ingestion
from incidentops_api.services.investigation_service import (
    AgentSetup,
    claim_investigation,
    run_investigation,
)
from incidentops_api.services.remediation_service import (
    create_remediation,
    run_remediation,
)
from incidentops_api.services.step_recorder import (
    RUN_INVESTIGATION,
    RUN_REMEDIATION,
    list_steps,
)
from incidentops_api.services.workspace import WorkspaceError

EVALS_DIR = Path(__file__).parent
DATABASE = EVALS_DIR / ".cache" / "evals.db"
RESULTS_DIR = EVALS_DIR / "results"

GRAPH = "graph"
NAIVE = "naive"
FIX = "fix"


def _add_missing_columns(engine: Engine) -> None:
    """Bring an older file up to the current models, which Alembic does not do
    for SQLite: keeps the summary cache and the traces of past runs.
    """
    inspector = inspect(engine)
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name not in existing:
                    definition = CreateColumn(column).compile(engine)
                    connection.execute(
                        text(f'ALTER TABLE "{table.name}" ADD COLUMN {definition}')
                    )


def open_database(path: Path = DATABASE) -> sessionmaker[Session]:
    """Sessions on the evals' own database, created or updated if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    _add_missing_columns(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def agent_setup(agent: str, scenario: Scenario) -> AgentSetup:
    """The real agent or the baseline, on the scenario's metrics."""
    metrics = FixtureMetrics(scenario.metrics, get_settings().prometheus_job)
    if agent == NAIVE:
        return AgentSetup(build_naive_tools, NAIVE_PROMPT, metrics)
    return AgentSetup(metrics=metrics)


async def ingest(
    clone: Path, sessions: sessionmaker[Session], driver: AsyncDriver
) -> dict[str, Any]:
    """Write the clone's graph and return the ingestion's stats.

    Raises:
        RuntimeError: The ingestion failed.
    """
    with sessions() as db:
        row = RepositoryIngestion(
            repository=repository_name(clone), repository_path=str(clone)
        )
        db.add(row)
        db.commit()
        ingestion_id = row.id
    await run_ingestion(ingestion_id, sessions, driver, clone)
    with sessions() as db:
        row = db.get(RepositoryIngestion, ingestion_id)
        if row.status != "completed":
            raise RuntimeError(f"Ingestion {row.status}: {row.error}")
        return row.stats


def open_investigation(
    scenario: Scenario, sessions: sessionmaker[Session]
) -> uuid.UUID:
    """Post the scenario's events as the lab would, and claim an investigation
    of the incident they open.
    """
    with sessions() as db:
        # Events join an open incident with the same fingerprint, so incidents
        # of earlier runs must not be open.
        db.execute(update(Incident).values(status="closed"))
        db.commit()
        incidents = {
            ingest_event(TelemetryEventCreate(**event), db).incident_id
            for event in scenario.events
        }
        if len(incidents) != 1 or None in incidents:
            raise ValueError(f"Events of {scenario.name} must form one incident")
        incident_id = incidents.pop()
        # Whoever runs the evals approves the agent.
        decide(db, incident_id, "agents")
        investigation = Investigation(
            incident_id=incident_id, status="pending", findings=[]
        )
        db.add(investigation)
        db.commit()
        return claim_investigation(db, investigation.id).id


async def investigate(
    scenario: Scenario,
    agent: str,
    sessions: sessionmaker[Session],
) -> dict[str, Any]:
    """One investigation, scored: a row of the results file."""
    investigation_id = open_investigation(scenario, sessions)
    await run_investigation(investigation_id, sessions, agent_setup(agent, scenario))

    with sessions() as db:
        row = db.get(Investigation, investigation_id)
        steps = list_steps(db, RUN_INVESTIGATION, investigation_id)
    file, function = blamed_location(row.report)
    return {
        "scenario": scenario.name,
        "investigation_id": str(investigation_id),
        "status": row.status,
        "expected": {
            "category": scenario.category,
            "file": scenario.file,
            "function": scenario.function,
        },
        "category": row.category,
        "file": file,
        "function": function,
        **score(scenario, row.category, file, function),
        "confidence": row.confidence,
        "root_cause": row.root_cause,
        "report": row.report,
        "error": row.error,
        "input_tokens": sum(step.input_tokens or 0 for step in steps),
        "output_tokens": sum(step.output_tokens or 0 for step in steps),
        "cost_usd": row.cost_total or 0.0,
        "latency_ms": row.latency_ms,
        "llm_calls": sum(step.kind == "llm" for step in steps),
        "tools": [step.name for step in steps if step.kind == "tool"],
    }


async def remediate(
    run: dict[str, Any],
    scenario: Scenario,
    clone: Path,
    sessions: sessionmaker[Session],
) -> dict[str, Any] | None:
    """What the coding agent made of a scored investigation, or ``None`` if its
    report did not pass the confidence gate.

    A change the agent gave up on is checked too: the code can be right and only
    its regression test wrong. ``check_error`` says why a check could not be run.
    """
    # The status of a new run is ``completed`` only if it passed the gate.
    if run["status"] != "completed":
        return None
    with sessions() as db:
        remediation_id = create_remediation(db, uuid.UUID(run["investigation_id"])).id
    # Nobody reviews the fix, so the agent's state need not outlive the run.
    await run_remediation(remediation_id, sessions, checkpointer=InMemorySaver())

    with sessions() as db:
        row = db.get(Remediation, remediation_id)
        steps = list_steps(db, RUN_REMEDIATION, remediation_id)
    check: dict[str, Any] = {"hidden_passed": False, "suite_passed": False}
    if row.diff:
        try:
            check = await run_in_threadpool(
                check_fix, clone, row.diff, scenario.hidden_test
            )
        except WorkspaceError as exc:
            check["check_error"] = str(exc)
    return {
        "remediation_id": str(remediation_id),
        "status": row.status,
        "error": row.error,
        **check,
        "attempts": row.attempts,
        "input_tokens": sum(step.input_tokens or 0 for step in steps),
        "output_tokens": sum(step.output_tokens or 0 for step in steps),
        "cost_usd": row.cost_total or 0.0,
        "latency_ms": row.latency_ms,
        "llm_calls": sum(step.kind == "llm" for step in steps),
        "tools": [step.name for step in steps if step.kind == "tool"],
        "diff": row.diff,
        "test_results": row.test_results,
    }


async def run_scenario(
    scenario: Scenario,
    agent: str,
    repeat: int,
    lab: Path,
    sessions: sessionmaker[Session],
    driver: AsyncDriver,
    commit: str = LAB_COMMIT,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Ingestion stats and scored runs of one scenario.

    While it runs, ``EVIDENCE_REPO_PATH`` is the patched clone, and the coding
    agent works next to it. The baseline's clone is ingested too, but only to check
    the functions and evidence it reports.
    """
    settings = get_settings()
    configured = settings.evidence_repo_path, settings.workspace_dir
    with patched_clone(lab, scenario.patch, commit) as clone:
        settings.evidence_repo_path = clone
        settings.workspace_dir = clone.parent / "ws"
        repository = repository_name(clone)
        try:
            stats = await ingest(clone, sessions, driver)
            runs = []
            for _ in range(repeat):
                run = await investigate(scenario, agent, sessions)
                if agent == FIX:
                    run["remediation"] = await remediate(run, scenario, clone, sessions)
                runs.append(run)
        finally:
            settings.evidence_repo_path, settings.workspace_dir = configured
            await delete_repository(driver, repository)
    return stats["summaries"], runs


def format_run(run: dict[str, Any]) -> str:
    """One line of the console output."""
    marks = {True: "yes", False: "NO", None: "-"}
    tokens = run["input_tokens"] + run["output_tokens"]
    line = (
        f"{run['scenario']:<30} {run['category'] or 'failed':<15} "
        f"{marks[run['category_correct']]:<9} {marks[run['file_correct']]:<5} "
        f"{marks[run['function_correct']]:<9} {tokens:>7} "
        f"{run['latency_ms'] / 1000:>6.1f}s  {run['status']}"
    )
    if "remediation" not in run:
        return line
    fix = run["remediation"]
    if fix is None:
        return f"{line}\n    fix: not started"
    tokens = fix["input_tokens"] + fix["output_tokens"]
    return (
        f"{line}\n    fix: {fix['status']}, hidden test "
        f"{marks[fix['hidden_passed']]}, existing tests {marks[fix['suite_passed']]}, "
        f"{fix['attempts']} test runs, {tokens} tokens, "
        f"{fix['latency_ms'] / 1000:.1f}s"
        + "".join(
            f"\n    {fix[key]}" for key in ("error", "check_error") if fix.get(key)
        )
    )


HEADER = (
    f"{'scenario':<30} {'category':<15} {'category?':<9} {'file?':<5} "
    f"{'function?':<9} {'tokens':>7} {'time':>7}  status"
)


def _format_share(share: dict[str, int]) -> str:
    correct, total = share["correct"], share["total"]
    return f"{correct}/{total}" + (f" ({correct / total:.0%})" if total else "")


def _format_usage(card: dict[str, Any]) -> list[str]:
    return [
        (
            f"Tokens               mean {card['tokens_mean']}, "
            f"p50 {card['tokens_p50']}, p95 {card['tokens_p95']}"
        ),
        (
            f"Cost                 ${card['cost_usd_total']:.4f} "
            f"({card['input_tokens_total']} in, "
            f"{card['output_tokens_total']} out)"
        ),
        (
            f"Latency              p50 {card['latency_ms_p50'] / 1000:.1f}s, "
            f"p95 {card['latency_ms_p95'] / 1000:.1f}s"
        ),
    ]


def format_scorecard(card: dict[str, Any]) -> str:
    """The scorecard as printed."""
    lines = [
        f"Category accuracy    {_format_share(card['category'])}",
        f"Root cause: file     {_format_share(card['file'])}",
        f"Root cause: function {_format_share(card['function'])}",
        *_format_usage(card),
        f"Failed runs          {card['failed']}/{card['runs']}",
    ]
    if fixes := card.get("remediation"):
        lines += [
            "",
            "Fixes",
            f"Coding agent started {_format_share(fixes['started'])}",
            f"Ready for review     {_format_share(fixes['proposed'])}",
            f"Hidden test passes   {_format_share(fixes['hidden_test'])}",
            f"Existing tests pass  {_format_share(fixes['existing_suite'])}",
            f"Given up, code right {fixes['given_up_but_right']}",
        ]
        if fixes["started"]["correct"]:
            lines += [
                f"Test runs per fix    mean {fixes['attempts_mean']:.1f}",
                *_format_usage(fixes),
            ]
    return "\n".join(lines)


def _head_commit() -> str | None:
    """Commit of IncidentOps, with ``-dirty`` for uncommitted changes."""
    described = subprocess.run(
        ["git", "-C", str(EVALS_DIR), "describe", "--always", "--dirty"],
        capture_output=True,
        text=True,
        check=False,
    )
    return described.stdout.strip() or None


async def evaluate(
    scenarios: list[Scenario], agent: str, repeat: int, lab: Path
) -> dict[str, Any]:
    """Run the scenarios one after the other; returns the results file's content.
    The file is written after every scenario, so a run that is cut off keeps what
    it paid for; ``scenarios`` in it tells which ones are done.

    Raises:
        RuntimeError: Neo4j is unavailable.
    """
    settings = get_settings()
    started_at = datetime.now(UTC)
    sessions = open_database()
    if not await neo4j_connection.try_connect():
        raise RuntimeError("Neo4j is unavailable")
    summaries: dict[str, Any] = {}
    runs: list[dict[str, Any]] = []
    commit = _head_commit()

    def result() -> dict[str, Any]:
        return {
            "agent": agent,
            "started_at": started_at.isoformat(timespec="seconds"),
            "model": f"{settings.llm_provider}/{settings.llm_model}",
            "token_budget": settings.investigation_token_budget,
            "remediation_token_budget": settings.remediation_token_budget,
            "incidentops_commit": commit,
            "lab_commit": LAB_COMMIT,
            "scenarios": f"{len(summaries)}/{len(scenarios)}",
            "repeat": repeat,
            "scorecard": {
                **scorecard(runs),
                **(
                    {"remediation": remediation_scorecard(runs)} if agent == FIX else {}
                ),
            },
            "runs": runs,
            # What ingestion spent on new summaries; not part of the scorecard.
            "ingestion_summaries": summaries,
        }

    print(HEADER, flush=True)
    try:
        for scenario in scenarios:
            summaries[scenario.name], scored = await run_scenario(
                scenario, agent, repeat, lab, sessions, neo4j_connection.driver
            )
            runs += scored
            for run in scored:
                print(format_run(run), flush=True)
            save(result())
    finally:
        await neo4j_connection.close()
    return result()


def results_path(result: dict[str, Any]) -> Path:
    started = datetime.fromisoformat(result["started_at"])
    return RESULTS_DIR / f"{started:%Y%m%dT%H%M%SZ}-{result['agent']}.json"


def save(result: dict[str, Any]) -> None:
    RESULTS_DIR.mkdir(exist_ok=True)
    results_path(result).write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="evals.run", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--baseline", choices=[NAIVE], help="run this baseline instead of the agent"
    )
    mode.add_argument(
        "--fix",
        action="store_true",
        help="code bugs only: let the coding agent fix them and check the fixes; "
        "needs LAB_TEST_DATABASE_URL",
    )
    parser.add_argument(
        "--scenario", action="append", metavar="NAME", help="only this one; repeatable"
    )
    parser.add_argument(
        "--repeat", type=int, default=1, metavar="N", help="investigations per scenario"
    )
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")

    logging.basicConfig(level=logging.ERROR)
    lab = get_settings().evidence_repo_path
    if lab is None or not lab.is_dir():
        parser.error("EVIDENCE_REPO_PATH must be the incidentops-lab checkout")
    try:
        scenarios = load_scenarios(args.scenario)
        if args.fix:
            lab_test_database()
            scenarios = [item for item in scenarios if item.hidden_test]
            if not scenarios:
                raise ValueError("--fix needs a scenario with a code bug")
        get_llm()
    except (LookupError, ValueError) as exc:
        parser.error(str(exc))

    agent = FIX if args.fix else args.baseline or GRAPH
    result = asyncio.run(evaluate(scenarios, agent, args.repeat, lab))

    print(f"\n{format_scorecard(result['scorecard'])}\n\nSaved {results_path(result)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
