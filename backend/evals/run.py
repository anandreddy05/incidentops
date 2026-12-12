"""Run the eval scenarios and print a scorecard::

    uv run python -m evals.run [--baseline naive] [--scenario NAME] [--repeat N]

Calls the live LLM, which costs money, and needs Neo4j. For each scenario the
lab is cloned and patched, the clone is ingested into the graph as a repository
of its own, the recorded events are posted and the agent investigates. Clone and
subgraph are deleted afterwards. Incidents, traces and the summary cache go to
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

from neo4j import AsyncDriver
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session, sessionmaker

from evals.naive import NAIVE_PROMPT, build_naive_tools
from evals.scenarios import (
    LAB_COMMIT,
    FixtureMetrics,
    Scenario,
    load_scenarios,
    patched_clone,
)
from evals.scoring import blamed_location, score, scorecard
from incidentops_api.api import ingest_event
from incidentops_api.core.config import get_settings
from incidentops_api.core.llm import get_llm
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.base import Base
from incidentops_api.graph.queries import GraphQueryService
from incidentops_api.graph.writer import delete_repository
from incidentops_api.models import Incident, Investigation, RepositoryIngestion
from incidentops_api.schemas.event import TelemetryEventCreate
from incidentops_api.services.ingestion_service import repository_name, run_ingestion
from incidentops_api.services.investigation_service import (
    AgentSetup,
    claim_investigation,
    run_investigation,
)
from incidentops_api.services.step_recorder import RUN_INVESTIGATION, list_steps

EVALS_DIR = Path(__file__).parent
DATABASE = EVALS_DIR / ".cache" / "evals.db"
RESULTS_DIR = EVALS_DIR / "results"

GRAPH = "graph"
NAIVE = "naive"


def open_database(path: Path = DATABASE) -> sessionmaker[Session]:
    """Sessions on the evals' own database, created if missing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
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
        investigation = Investigation(
            incident_id=incidents.pop(), status="pending", findings=[]
        )
        db.add(investigation)
        db.commit()
        return claim_investigation(db, investigation.id).id


async def investigate(
    scenario: Scenario,
    agent: str,
    sessions: sessionmaker[Session],
    graph: GraphQueryService,
) -> dict[str, Any]:
    """One investigation, scored: a row of the results file."""
    investigation_id = open_investigation(scenario, sessions)
    await run_investigation(investigation_id, sessions, agent_setup(agent, scenario))

    with sessions() as db:
        row = db.get(Investigation, investigation_id)
        steps = list_steps(db, RUN_INVESTIGATION, investigation_id)
    evidence = row.report["evidence"] if row.report else []
    file, function = await blamed_location(evidence, graph)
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

    While it runs, ``EVIDENCE_REPO_PATH`` is the patched clone. The baseline's
    clone is ingested too, but only to score it.
    """
    settings = get_settings()
    configured = settings.evidence_repo_path
    with patched_clone(lab, scenario.patch, commit) as clone:
        settings.evidence_repo_path = clone
        repository = repository_name(clone)
        try:
            stats = await ingest(clone, sessions, driver)
            graph = GraphQueryService(driver, repository)
            runs = [
                await investigate(scenario, agent, sessions, graph)
                for _ in range(repeat)
            ]
        finally:
            settings.evidence_repo_path = configured
            await delete_repository(driver, repository)
    return stats["summaries"], runs


def format_run(run: dict[str, Any]) -> str:
    """One line of the console output."""
    marks = {True: "yes", False: "NO", None: "-"}
    tokens = run["input_tokens"] + run["output_tokens"]
    return (
        f"{run['scenario']:<30} {run['category'] or 'failed':<15} "
        f"{marks[run['category_correct']]:<9} {marks[run['file_correct']]:<5} "
        f"{marks[run['function_correct']]:<9} {tokens:>7} "
        f"{run['latency_ms'] / 1000:>6.1f}s  {run['status']}"
    )


HEADER = (
    f"{'scenario':<30} {'category':<15} {'category?':<9} {'file?':<5} "
    f"{'function?':<9} {'tokens':>7} {'time':>7}  status"
)


def format_scorecard(card: dict[str, Any]) -> str:
    """The scorecard as printed."""

    def share(key: str) -> str:
        correct, total = card[key]["correct"], card[key]["total"]
        percent = f" ({correct / total:.0%})" if total else ""
        return f"{correct}/{total}{percent}"

    return "\n".join(
        [
            f"Category accuracy    {share('category')}",
            f"Root cause: file     {share('file')}",
            f"Root cause: function {share('function')}",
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
            f"Failed runs          {card['failed']}/{card['runs']}",
        ]
    )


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

    Raises:
        RuntimeError: Neo4j is unavailable.
    """
    settings = get_settings()
    started_at = datetime.now(UTC)
    sessions = open_database()
    if not await neo4j_connection.try_connect():
        raise RuntimeError("Neo4j is unavailable")
    print(HEADER)
    summaries: dict[str, Any] = {}
    runs: list[dict[str, Any]] = []
    try:
        for scenario in scenarios:
            summaries[scenario.name], scored = await run_scenario(
                scenario, agent, repeat, lab, sessions, neo4j_connection.driver
            )
            runs += scored
            for run in scored:
                print(format_run(run), flush=True)
    finally:
        await neo4j_connection.close()
    return {
        "agent": agent,
        "started_at": started_at.isoformat(timespec="seconds"),
        "model": f"{settings.llm_provider}/{settings.llm_model}",
        "token_budget": settings.investigation_token_budget,
        "incidentops_commit": _head_commit(),
        "lab_commit": LAB_COMMIT,
        "repeat": repeat,
        "scorecard": scorecard(runs),
        "runs": runs,
        # What ingestion spent on new summaries; not part of the scorecard.
        "ingestion_summaries": summaries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(prog="evals.run", description=__doc__)
    parser.add_argument(
        "--baseline", choices=[NAIVE], help="run this baseline instead of the agent"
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
        get_llm()
    except (LookupError, ValueError) as exc:
        parser.error(str(exc))

    agent = args.baseline or GRAPH
    result = asyncio.run(evaluate(scenarios, agent, args.repeat, lab))

    RESULTS_DIR.mkdir(exist_ok=True)
    started = datetime.fromisoformat(result["started_at"])
    path = RESULTS_DIR / f"{started:%Y%m%dT%H%M%SZ}-{agent}.json"
    path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"\n{format_scorecard(result['scorecard'])}\n\nSaved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
