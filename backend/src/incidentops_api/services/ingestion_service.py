"""Repository ingestion: analyze the target repository and replace its
subgraph in Neo4j. Runs in the background; status lives in Postgres.

Read-only towards the repository: it is scanned and parsed, and
`git rev-parse HEAD` records the commit. Nothing is written to it.
"""

import logging
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi.concurrency import run_in_threadpool
from neo4j import AsyncDriver
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.code_intelligence.analyzer import RepositoryAnalyzer
from incidentops_api.core import llm as llm_module
from incidentops_api.core.config import get_settings
from incidentops_api.graph import writer
from incidentops_api.graph.builder import GraphData, build_graph
from incidentops_api.models import RepositoryIngestion
from incidentops_api.services.step_recorder import RUN_SUMMARY, StepRecorder
from incidentops_api.services.summary_service import (
    Summarizer,
    SummaryStats,
    load_cached,
    save_cached,
)

logger = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 2_000


def repository_name(path: Path) -> str:
    """The graph's repository ID: the checkout's directory name."""
    return Path(path).resolve().name


def read_commit_sha(path: Path) -> str | None:
    """SHA of the checkout's ``HEAD`` commit.

    ``None`` when ``git`` is missing, the path is not a repository, or the
    command takes longer than 10 seconds.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() or None


def _update(
    session_factory: sessionmaker[Session],
    ingestion_id: uuid.UUID,
    **values: object,
) -> None:
    """Set columns on an ingestion row and commit, in a session of its own.

    Blocking; called through ``run_in_threadpool``. Each update commits on its
    own so that ``GET /repositories/ingestions/{id}`` sees progress while the run
    continues.

    Raises:
        LookupError: The row does not exist.
    """
    with session_factory() as db:
        ingestion = db.get(RepositoryIngestion, ingestion_id)
        if ingestion is None:
            raise LookupError(f"Ingestion {ingestion_id} not found")
        for key, value in values.items():
            setattr(ingestion, key, value)
        db.commit()


def _analyze(path: Path, repository: str):
    """Analyze the repository and map the result to graph rows.

    Blocking and CPU/disk bound; called in a worker thread.
    """
    commit_sha = read_commit_sha(path)
    analysis = RepositoryAnalyzer().analyze(path)
    return build_graph(analysis, repository, commit_sha=commit_sha)


async def summarize_graph(
    graph: GraphData,
    session_factory: sessionmaker[Session],
    ingestion_id: uuid.UUID,
) -> SummaryStats:
    """Add summaries to the graph's nodes (plan Step 6).

    Without a usable LLM (``SUMMARIES_ENABLED=false`` or no API key) only
    docstrings and cached summaries are used; the reason is in the stats.
    Every LLM call is recorded in ``agent_steps`` under ``ingestion_id``.
    """
    settings = get_settings()
    llm = None
    reason = None
    if not settings.summaries_enabled:
        reason = "summaries disabled (SUMMARIES_ENABLED=false)"
    else:
        try:
            llm = llm_module.get_llm()
        except (ValueError, ImportError) as exc:
            reason = f"LLM unavailable: {type(exc).__name__}: {exc}"
        else:
            options: dict[str, object] = {"max_tokens": settings.summary_max_tokens}
            if (
                settings.llm_provider.lower() == "sarvam"
                and settings.summary_reasoning_effort
            ):
                options["reasoning_effort"] = settings.summary_reasoning_effort
            recorder = StepRecorder(session_factory, RUN_SUMMARY, ingestion_id)
            llm = llm.bind(**options).with_config(callbacks=[recorder])

    summarizer = Summarizer(
        llm,
        settings.llm_model,
        load=lambda keys: load_cached(session_factory, keys),
        save=lambda rows: save_cached(session_factory, rows),
        concurrency=settings.summary_concurrency,
        max_source_chars=settings.summary_max_source_chars,
        disabled_reason=reason,
    )
    return await summarizer.summarize(graph)


async def run_ingestion(
    ingestion_id: uuid.UUID,
    session_factory: sessionmaker[Session],
    driver: AsyncDriver,
    repository_path: Path,
) -> None:
    """Background task. Never raises: failures are recorded on the row.

    Summaries are added before the write (:func:`summarize_graph`); their
    counts, tokens and cost are in ``stats["summaries"]``.

    Moves the row from ``pending`` to ``running``, then to ``completed`` (with
    ``commit_sha`` and ``stats``) or ``failed`` (with ``error``: exception type
    and message, cut to ``MAX_ERROR_LENGTH``). The graph is replaced in one
    transaction, so a failure before or during the write leaves the previous
    subgraph in place. If recording the failure fails too, that is only
    logged and the row can stay ``running``.
    """
    repository = repository_name(repository_path)
    try:
        await run_in_threadpool(
            _update,
            session_factory,
            ingestion_id,
            status="running",
            started_at=datetime.now(UTC),
        )
        # Scanning and parsing are CPU and disk bound; keep them off the loop.
        graph = await run_in_threadpool(_analyze, repository_path, repository)
        # Summaries go on the rows before the write, so the graph is never
        # visible without them.
        summaries = await summarize_graph(graph, session_factory, ingestion_id)
        counts = await writer.write_graph(driver, graph)
        stats = {
            **counts,
            "shadowed_definitions": graph.shadowed_definitions,
            "expected": graph.counts,
            "summaries": summaries.as_dict(),
        }
        await run_in_threadpool(
            _update,
            session_factory,
            ingestion_id,
            status="completed",
            commit_sha=graph.repository["commit_sha"],
            stats=stats,
            completed_at=datetime.now(UTC),
        )
        logger.info("Ingested %s into the graph: %s", repository, counts)
    except Exception as exc:
        logger.exception("Ingestion %s failed", ingestion_id)
        try:
            await run_in_threadpool(
                _update,
                session_factory,
                ingestion_id,
                status="failed",
                error=f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH],
                completed_at=datetime.now(UTC),
            )
        except Exception:
            logger.exception("Could not record failure of ingestion %s", ingestion_id)
