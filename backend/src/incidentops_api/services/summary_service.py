"""Summaries for tiered reading (plan Step 6): one or two sentences per
function, class and module, stored on its graph node.

Sources, in order:

1. A useful docstring (first paragraph, at least :data:`MIN_DOCSTRING_WORDS`
   words): ``summary_source: "docstring"``. Source-derived, no LLM call.
2. A cached LLM summary for the same ``(kind, source_hash)`` in Postgres
   (``code_summaries``): ``summary_source: "llm"``, no LLM call.
3. A new LLM summary, cached afterwards: ``summary_source: "llm"``.

Functions and classes are summarized from their source (cut to
``SUMMARY_MAX_SOURCE_CHARS``); modules from their docstring and the
signatures and summaries of their top-level definitions, so modules come
last. Every node with a summary also gets ``summary_source_hash`` (the
``source_hash`` it was built from) and, for LLM summaries, ``summary_model``.

A failed LLM call leaves that node without a summary and is not cached, so
the next ingestion retries it. Nothing here raises for LLM errors; they are
counted in :class:`SummaryStats`.
"""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.core.llm import compute_cost
from incidentops_api.graph.builder import GraphData
from incidentops_api.models import CodeSummary

logger = logging.getLogger(__name__)

SOURCE_DOCSTRING = "docstring"
SOURCE_LLM = "llm"

MIN_DOCSTRING_WORDS = 4
MAX_SUMMARY_CHARS = 400
MAX_MODULE_DEFINITIONS = 40
ATTEMPTS = 2
RETRY_DELAY_SECONDS = 1.0
MAX_ERROR_LENGTH = 300

SYSTEM_PROMPT = (
    "You summarize Python code for an index that engineers and an "
    "incident-investigation agent search. Reply with one or two plain "
    "sentences, at most 50 words, saying what the code does. Mention side "
    "effects (database writes, HTTP calls, errors it raises) only when the "
    "code has them. No preamble, no markdown, do not repeat the signature."
)

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")


class ChatModel(Protocol):
    """What the summarizer needs from a LangChain chat model."""

    async def ainvoke(self, input: list[BaseMessage]) -> Any: ...


@dataclass
class SummaryStats:
    """Outcome of one summary run, stored in the ingestion's ``stats``."""

    enabled: bool = True
    model: str | None = None
    nodes: int = 0
    from_docstring: int = 0
    from_cache: int = 0
    generated: int = 0
    failed: int = 0
    # Nodes with nothing to summarize (empty modules) or skipped because the
    # LLM is unavailable.
    without_summary: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    llm_seconds: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["cost_usd"] = round(self.cost_usd, 6)
        data["llm_seconds"] = round(self.llm_seconds, 2)
        return data


@dataclass
class _Target:
    kind: str  # "function", "class" or "module"
    row: dict[str, Any]
    prompt: str = ""
    children: list[dict[str, Any]] = field(default_factory=list)


def docstring_summary(docstring: str | None) -> str | None:
    """First paragraph of a docstring, on one line, if it says enough.

    ``None`` when there is no docstring or its first paragraph has fewer than
    :data:`MIN_DOCSTRING_WORDS` words (for example ``"Helper."``).
    """
    if not docstring:
        return None
    paragraph = docstring.strip().split("\n\n", 1)[0]
    text = _WHITESPACE.sub(" ", paragraph).strip()
    if len(text.split()) < MIN_DOCSTRING_WORDS:
        return None
    return _cut(text)


def clean_summary(text: str) -> str:
    """Model output as one plain line: reasoning tags, markdown emphasis and
    surrounding quotes removed, cut to :data:`MAX_SUMMARY_CHARS`."""
    text = _THINK.sub("", text)
    text = text.replace("**", "").replace("`", "")
    text = _WHITESPACE.sub(" ", text).strip().strip("\"'").strip()
    return _cut(text)


def _cut(text: str) -> str:
    if len(text) <= MAX_SUMMARY_CHARS:
        return text
    return text[: MAX_SUMMARY_CHARS - 1].rstrip() + "…"


def _message_text(message: Any) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):  # content blocks
        content = " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content)


def _symbol_prompt(kind: str, row: dict[str, Any], source: str, limit: int) -> str:
    if len(source) > limit:
        source = source[:limit] + "\n# … (truncated)"
    return (
        f"Kind: {kind}\n"
        f"Symbol: {row['symbol_id']}\n"
        f"File: {row['file']}\n\n"
        f"```python\n{source}\n```"
    )


def _module_prompt(row: dict[str, Any], children: list[dict[str, Any]]) -> str | None:
    lines = [
        "Kind: module",
        f"Module: {row.get('module') or row['path']}",
        f"File: {row['path']}",
    ]
    if row.get("docstring"):
        lines.append(f"Docstring: {row['docstring']}")
    if children:
        lines.append("Top-level definitions:")
        for child in children[:MAX_MODULE_DEFINITIONS]:
            summary = child.get("summary")
            lines.append(
                f"- {child['signature']}" + (f": {summary}" if summary else "")
            )
        if len(children) > MAX_MODULE_DEFINITIONS:
            lines.append(f"- … and {len(children) - MAX_MODULE_DEFINITIONS} more")
    elif not row.get("docstring"):
        return None  # Nothing to summarize (for example an empty __init__.py).
    return "\n".join(lines)


def _apply(row: dict[str, Any], summary: str, source: str, model: str | None) -> None:
    row["summary"] = summary
    row["summary_source"] = source
    row["summary_source_hash"] = row.get("source_hash")
    if model is not None:
        row["summary_model"] = model


def load_cached(
    session_factory: sessionmaker[Session], keys: set[tuple[str, str]]
) -> dict[tuple[str, str], CodeSummary]:
    """Cached summaries for ``(kind, source_hash)`` keys. Blocking."""
    if not keys:
        return {}
    hashes = {source_hash for _, source_hash in keys}
    with session_factory() as db:
        rows = db.scalars(
            select(CodeSummary).where(CodeSummary.source_hash.in_(hashes))
        ).all()
        db.expunge_all()
    return {
        (row.kind, row.source_hash): row
        for row in rows
        if (row.kind, row.source_hash) in keys
    }


def save_cached(
    session_factory: sessionmaker[Session], summaries: list[CodeSummary]
) -> None:
    """Store new summaries, skipping keys another run stored meanwhile. Blocking."""
    if not summaries:
        return
    with session_factory() as db:
        existing = {
            (row.kind, row.source_hash)
            for row in db.scalars(
                select(CodeSummary).where(
                    CodeSummary.source_hash.in_({s.source_hash for s in summaries})
                )
            )
        }
        for summary in summaries:
            key = (summary.kind, summary.source_hash)
            if key not in existing:
                db.add(summary)
                existing.add(key)
        db.commit()


class Summarizer:
    """Fills ``summary`` properties on a :class:`GraphData` before it is written.

    Args:
        llm: Chat model, or ``None`` to use docstrings and the cache only.
        model_name: Recorded as ``summary_model`` and in the cache.
        load: ``load_cached``-like function; called once per run.
        save: ``save_cached``-like function; called once per run.
        concurrency: Parallel LLM calls.
        max_source_chars: Source longer than this is cut before prompting.
    """

    def __init__(
        self,
        llm: ChatModel | None,
        model_name: str,
        load: Callable[[set[tuple[str, str]]], dict[tuple[str, str], CodeSummary]],
        save: Callable[[list[CodeSummary]], None],
        concurrency: int = 4,
        max_source_chars: int = 4_000,
        disabled_reason: str | None = None,
    ) -> None:
        self.llm = llm
        self.model_name = model_name
        self.load = load
        self.save = save
        self.semaphore = asyncio.Semaphore(max(1, concurrency))
        self.max_source_chars = max_source_chars
        self.stats = SummaryStats(
            enabled=llm is not None,
            model=model_name if llm is not None else None,
            error=disabled_reason,
        )
        self._new: list[CodeSummary] = []

    async def summarize(self, graph: GraphData) -> SummaryStats:
        """Summarize every Class, Function and File node of ``graph`` in place."""
        symbols = [_Target("class", row) for row in graph.classes] + [
            _Target("function", row) for row in graph.functions
        ]
        for target in symbols:
            target.prompt = _symbol_prompt(
                target.kind,
                target.row,
                graph.sources.get(target.row["id"], ""),
                self.max_source_chars,
            )

        by_id = {row["id"]: row for row in (*graph.classes, *graph.functions)}
        children: dict[str, list[dict[str, Any]]] = {}
        for edge in graph.defines:
            if edge["from_label"] == "File" and edge["to"] in by_id:
                children.setdefault(edge["from"], []).append(by_id[edge["to"]])
        modules = [
            _Target("module", row, children=children.get(row["id"], []))
            for row in graph.files
        ]

        self.stats.nodes = len(symbols) + len(modules)
        keys = {
            (target.kind, target.row["source_hash"])
            for target in (*symbols, *modules)
            if target.row.get("source_hash")
        }
        cache = await asyncio.to_thread(self.load, keys)

        await self._run(symbols, cache)
        for target in modules:
            target.prompt = _module_prompt(target.row, target.children) or ""
        await self._run(modules, cache)

        await asyncio.to_thread(self.save, self._new)
        return self.stats

    async def _run(
        self, targets: list[_Target], cache: dict[tuple[str, str], CodeSummary]
    ) -> None:
        pending = []
        for target in targets:
            row = target.row
            from_docstring = docstring_summary(row.get("docstring"))
            if from_docstring:
                _apply(row, from_docstring, SOURCE_DOCSTRING, None)
                self.stats.from_docstring += 1
                continue
            cached = cache.get((target.kind, row.get("source_hash") or ""))
            if cached is not None:
                _apply(row, cached.summary, SOURCE_LLM, cached.model)
                self.stats.from_cache += 1
                continue
            if self.llm is None or not target.prompt:
                self.stats.without_summary += 1
                continue
            pending.append(target)

        await asyncio.gather(*(self._generate(target) for target in pending))

    async def _generate(self, target: _Target) -> None:
        async with self.semaphore:
            for attempt in range(1, ATTEMPTS + 1):
                started = time.perf_counter()
                try:
                    message = await self.llm.ainvoke(
                        [SystemMessage(SYSTEM_PROMPT), HumanMessage(target.prompt)]
                    )
                # Provider SDKs raise their own error types; any failure only
                # costs this node its summary.
                except Exception as exc:  # noqa: BLE001
                    self.stats.llm_calls += 1
                    self.stats.llm_seconds += time.perf_counter() - started
                    if attempt < ATTEMPTS:
                        await asyncio.sleep(RETRY_DELAY_SECONDS)
                        continue
                    self._fail(target, f"{type(exc).__name__}: {exc}")
                    return
                latency = time.perf_counter() - started
                break

        usage = getattr(message, "usage_metadata", None) or {}
        input_tokens = int(usage.get("input_tokens", 0) or 0)
        output_tokens = int(usage.get("output_tokens", 0) or 0)
        cost = compute_cost(usage)
        self.stats.llm_calls += 1
        self.stats.llm_seconds += latency
        self.stats.input_tokens += input_tokens
        self.stats.output_tokens += output_tokens
        self.stats.cost_usd += cost

        summary = clean_summary(_message_text(message))
        if not summary:
            finish = (getattr(message, "response_metadata", None) or {}).get(
                "finish_reason"
            )
            self._fail(
                target,
                "output token limit reached before the answer"
                if finish == "length"
                else "empty summary",
            )
            return

        _apply(target.row, summary, SOURCE_LLM, self.model_name)
        self.stats.generated += 1
        if target.row.get("source_hash"):
            self._new.append(
                CodeSummary(
                    kind=target.kind,
                    source_hash=target.row["source_hash"],
                    summary=summary,
                    model=self.model_name,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost,
                    latency_ms=round(latency * 1000),
                )
            )

    def _fail(self, target: _Target, error: str) -> None:
        self.stats.failed += 1
        if self.stats.error is None:
            self.stats.error = error[:MAX_ERROR_LENGTH]
        name = target.row.get("symbol_id") or target.row.get("path")
        logger.warning("Summary of %s %s failed: %s", target.kind, name, error)
