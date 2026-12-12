"""Step 6 summaries: docstring first, then the cache, then the LLM (faked)."""

import asyncio
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from incidentops_api.code_intelligence.analyzer import RepositoryAnalyzer
from incidentops_api.core import llm as llm_module
from incidentops_api.core.config import Settings
from incidentops_api.db.base import Base
from incidentops_api.graph.builder import build_graph
from incidentops_api.models import CodeSummary
from incidentops_api.services import summary_service
from incidentops_api.services.summary_service import (
    Summarizer,
    clean_summary,
    docstring_summary,
    load_cached,
    save_cached,
)

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


class FakeLLM:
    """Answers every prompt with a summary naming the symbol; can fail."""

    def __init__(self, fail_on: str | None = None, fail_times: int = 99) -> None:
        self.prompts: list[str] = []
        self.fail_on = fail_on
        self.fail_times = fail_times
        self.bound: dict = {}

    def bind(self, **options):
        self.bound = options
        return self

    def with_config(self, **config):
        return self

    async def ainvoke(self, messages):
        prompt = messages[-1].content
        self.prompts.append(prompt)
        if self.fail_on and self.fail_on in prompt and self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("rate limited")
        subject = prompt.splitlines()[1]
        return AIMessage(
            content=f"\n<think>reasoning</think> Summary of {subject}. ",
            usage_metadata={
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
            },
        )


class MemoryCache:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], CodeSummary] = {}

    def load(self, keys):
        return {key: row for key, row in self.rows.items() if key in keys}

    def save(self, rows):
        for row in rows:
            self.rows.setdefault((row.kind, row.source_hash), row)


@pytest.fixture
def analysis():
    return RepositoryAnalyzer().analyze(SAMPLE_REPO)


def summarize(analysis, llm, cache, **kwargs):
    graph = build_graph(analysis, "sample_repo")
    summarizer = Summarizer(llm, "fake-model", cache.load, cache.save, **kwargs)
    stats = asyncio.run(summarizer.summarize(graph))
    return graph, stats


def nodes(graph):
    return {row["id"]: row for row in (*graph.classes, *graph.functions, *graph.files)}


@pytest.fixture(autouse=True)
def priced(monkeypatch):
    settings = Settings(llm_input_cost_per_1k=0.5, llm_output_cost_per_1k=2.0)
    monkeypatch.setattr(llm_module, "get_settings", lambda: settings)
    monkeypatch.setattr(summary_service, "RETRY_DELAY_SECONDS", 0)


def test_docstring_summary_needs_enough_words():
    assert docstring_summary(None) is None
    assert docstring_summary("Helper.") is None
    assert docstring_summary("Place an order.") is None
    assert (
        docstring_summary("Place an order\nfrom the cart.\n\nRaises KeyError.")
        == "Place an order from the cart."
    )
    long = docstring_summary("word " * 200)
    assert len(long) == summary_service.MAX_SUMMARY_CHARS
    assert long.endswith("…")


def test_clean_summary_strips_reasoning_markup_and_quotes():
    assert (
        clean_summary('\n<think>hmm\nok</think> "Creates **an** `Order`.\n" ')
        == "Creates an Order."
    )
    assert clean_summary("<think>only reasoning</think>") == ""


def test_every_symbol_gets_a_summary_with_provenance(analysis):
    graph, stats = summarize(analysis, FakeLLM(), MemoryCache())
    by_id = nodes(graph)

    for row in (*graph.classes, *graph.functions):
        assert row["summary"], row["id"]
        assert row["summary_source"] in ("docstring", "llm")
        assert row["summary_source_hash"] == row["source_hash"]

    checkout = by_id["sample_repo:shop.api.routes:checkout"]
    assert checkout["summary"] == "Place an order from the cart."
    assert checkout["summary_source"] == "docstring"
    assert "summary_model" not in checkout

    persist = by_id["sample_repo:shop.services.order_service:persist"]
    assert persist["summary_source"] == "llm"
    assert persist["summary_model"] == "fake-model"
    assert persist["summary"] == (
        "Summary of Symbol: shop.services.order_service:persist."
    )

    routes = by_id["sample_repo:src/shop/api/routes.py"]
    assert routes["summary"] == "HTTP routes for orders."
    assert routes["summary_source"] == "docstring"

    assert stats.nodes == len(by_id)
    assert stats.failed == 0
    assert stats.from_docstring + stats.generated + stats.without_summary == stats.nodes


def test_tokens_and_cost_are_recorded(analysis):
    _, stats = summarize(analysis, FakeLLM(), MemoryCache())

    assert stats.llm_calls == stats.generated > 0
    assert stats.input_tokens == 100 * stats.llm_calls
    assert stats.output_tokens == 20 * stats.llm_calls
    # 100 in at $0.5/1k + 20 out at $2/1k = $0.09 per call.
    assert stats.cost_usd == pytest.approx(0.09 * stats.llm_calls)
    assert stats.as_dict()["model"] == "fake-model"


def test_modules_are_summarized_from_their_definitions(analysis):
    llm = FakeLLM()
    graph, _ = summarize(analysis, llm, MemoryCache())

    service = nodes(graph)["sample_repo:src/shop/services/order_service.py"]
    assert service["summary_source"] == "llm"
    prompt = next(
        p for p in llm.prompts if "Kind: module" in p and "order_service" in p
    )
    # Signatures with the summaries made just before, not source code.
    assert "- class OrderService: Summary of Symbol:" in prompt
    assert "- def persist(data): Summary of Symbol:" in prompt
    assert "return" not in prompt


def test_empty_modules_get_no_summary_and_no_call(analysis):
    llm = FakeLLM()
    graph, stats = summarize(analysis, llm, MemoryCache())

    empty = [
        row
        for row in graph.files
        if row["path"].endswith("__init__.py") and "summary" not in row
    ]
    assert empty
    assert stats.without_summary == len(empty)
    assert not any(row["path"] in p for row in empty for p in llm.prompts)


def test_second_run_uses_the_cache_and_makes_no_llm_calls(analysis):
    cache = MemoryCache()
    first_graph, first = summarize(analysis, FakeLLM(), cache)
    assert len(cache.rows) == first.generated

    llm = FakeLLM()
    second_graph, second = summarize(analysis, llm, cache)

    assert llm.prompts == []
    assert second.llm_calls == 0
    assert second.from_cache == first.generated
    assert second.input_tokens == second.output_tokens == 0
    assert {k: v.get("summary") for k, v in nodes(second_graph).items()} == {
        k: v.get("summary") for k, v in nodes(first_graph).items()
    }


def test_changed_source_hash_regenerates_only_that_symbol(analysis):
    cache = MemoryCache()
    summarize(analysis, FakeLLM(), cache)

    graph = build_graph(analysis, "sample_repo")
    persist = nodes(graph)["sample_repo:shop.services.order_service:persist"]
    persist["source_hash"] = "changed"
    llm = FakeLLM()
    stats = asyncio.run(
        Summarizer(llm, "fake-model", cache.load, cache.save).summarize(graph)
    )

    assert stats.llm_calls == 1
    assert "order_service:persist" in llm.prompts[0]
    assert ("function", "changed") in cache.rows


def test_failed_call_is_retried_then_left_uncached(analysis):
    cache = MemoryCache()
    llm = FakeLLM(fail_on="order_service:persist")
    graph, stats = summarize(analysis, llm, cache)

    persist = nodes(graph)["sample_repo:shop.services.order_service:persist"]
    assert "summary" not in persist
    assert stats.failed == 1
    assert stats.error == "RuntimeError: rate limited"
    assert sum("order_service:persist" in p for p in llm.prompts) == 2
    assert ("function", persist["source_hash"]) not in cache.rows

    # The next run retries it.
    retry = FakeLLM()
    _, stats = summarize(analysis, retry, cache)
    assert stats.llm_calls == 1
    assert stats.failed == 0


def test_a_transient_failure_succeeds_on_retry(analysis):
    llm = FakeLLM(fail_on="order_service:persist", fail_times=1)
    graph, stats = summarize(analysis, llm, MemoryCache())

    assert stats.failed == 0
    assert nodes(graph)["sample_repo:shop.services.order_service:persist"]["summary"]


class TruncatedLLM:
    """Spends the whole output budget on reasoning, like Sarvam at 2,048 tokens."""

    async def ainvoke(self, messages):
        return AIMessage(
            content="",
            response_metadata={"finish_reason": "length"},
            usage_metadata={
                "input_tokens": 10,
                "output_tokens": 2048,
                "total_tokens": 2058,
            },
        )


def test_reasoning_that_exhausts_the_output_limit_is_a_named_failure(analysis):
    _, stats = summarize(analysis, TruncatedLLM(), MemoryCache())

    assert stats.generated == 0
    assert stats.failed == stats.llm_calls > 0
    assert stats.output_tokens == 2048 * stats.llm_calls
    assert stats.error == "output token limit reached before the answer"


def test_without_llm_only_docstrings_are_used(analysis):
    graph = build_graph(analysis, "sample_repo")
    cache = MemoryCache()
    stats = asyncio.run(
        Summarizer(
            None, "fake-model", cache.load, cache.save, disabled_reason="no key"
        ).summarize(graph)
    )

    assert stats.enabled is False
    assert stats.model is None
    assert stats.error == "no key"
    assert stats.llm_calls == 0
    assert stats.from_docstring == 2
    assert stats.without_summary == stats.nodes - 2


def test_long_source_is_cut_before_prompting(analysis):
    llm = FakeLLM()
    summarize(analysis, llm, MemoryCache(), max_source_chars=10)

    prompt = next(p for p in llm.prompts if "order_service:OrderService" in p)
    assert "# … (truncated)" in prompt


def test_postgres_cache_round_trip():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)

    def row(kind, source_hash, summary):
        return CodeSummary(
            kind=kind, source_hash=source_hash, summary=summary, model="m"
        )

    save_cached(factory, [row("function", "h1", "one"), row("class", "h1", "cls")])
    # Saving an existing key again keeps the first summary, no duplicate.
    save_cached(factory, [row("function", "h1", "again"), row("module", "h2", "m")])

    with factory() as db:
        assert db.scalar(select(func.count()).select_from(CodeSummary)) == 3

    cached = load_cached(factory, {("function", "h1"), ("module", "h2")})
    assert {key: value.summary for key, value in cached.items()} == {
        ("function", "h1"): "one",
        ("module", "h2"): "m",
    }
    assert load_cached(factory, set()) == {}
    engine.dispose()
