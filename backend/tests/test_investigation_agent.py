"""The investigation graph with a scripted model: loop, limits, report."""

import asyncio

import pytest
from agent_fakes import FakeChatModel, ai, ai_report
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool

from incidentops_api.agents import investigation_agent
from incidentops_api.agents.investigation_agent import (
    MAX_LLM_CALLS,
    MAX_TOOL_CALLS_PER_TURN,
    InvalidReportError,
    build_investigation_graph,
)
from incidentops_api.core.config import get_settings


@pytest.fixture
def calls():
    return []


def run(monkeypatch, calls, *replies):
    """Run the graph on the replies. Returns the final state and the model."""

    @tool
    async def lookup(name: str) -> str:
        """Look up a symbol."""
        calls.append(name)
        if name == "missing":
            raise LookupError("Unknown symbol_id: missing")
        return f"source of {name}"

    model = FakeChatModel(messages=iter(replies))
    monkeypatch.setattr(investigation_agent, "get_llm", lambda: model)
    graph = build_investigation_graph([lookup])
    state = asyncio.run(graph.ainvoke({"messages": [HumanMessage("Why?")]}))
    return state, model


def lookup(*names, tokens=(100, 20)):
    return ai(calls=[("lookup", {"name": name}) for name in names], tokens=tokens)


def test_loop_ends_with_a_structured_report(monkeypatch, calls):
    state, model = run(
        monkeypatch, calls, lookup("checkout"), ai("It is checkout."), ai_report()
    )

    assert calls == ["checkout"]
    assert state["report"].category == "code"
    assert state["report"].confidence == 0.9
    assert state["stop_reason"] == "finished"
    assert state["llm_calls"] == 3
    assert state["tokens_used"] == 360
    # The tool result reached the model, and the report was forced.
    assert model.prompts[1][-1].content == "source of checkout"
    assert model.bound[1][1]["tool_choice"] == "InvestigationReport"
    for _, options in model.bound:
        assert options["max_tokens"] == 8192
        assert options["reasoning_effort"] == "low"


def test_token_budget_forces_the_report(monkeypatch, calls):
    monkeypatch.setattr(get_settings(), "investigation_token_budget", 1_000)

    state, model = run(
        monkeypatch,
        calls,
        lookup("a", tokens=(500, 20)),
        lookup("b", "c", tokens=(600, 20)),
        ai_report(category="unknown", confidence=0.2),
    )

    # The second reply went over the budget, so its tool calls never ran...
    assert calls == ["a"]
    assert state["stop_reason"] == "token_budget"
    assert state["report"].category == "unknown"
    # ...but each got an answer, which providers require.
    *_, first, second, instruction = model.prompts[-1]
    assert isinstance(first, ToolMessage) and isinstance(second, ToolMessage)
    assert {first.tool_call_id, second.tool_call_id} == {"call-0", "call-1"}
    assert "token budget" in instruction.content


def test_budget_counts_calls_without_reported_usage(monkeypatch, calls):
    monkeypatch.setattr(get_settings(), "investigation_token_budget", 100)

    state, _ = run(monkeypatch, calls, lookup("a", tokens=None), ai_report())

    assert calls == []
    assert state["stop_reason"] == "token_budget"


def test_step_limit_forces_the_report(monkeypatch, calls):
    replies = [lookup(str(n), tokens=(1, 1)) for n in range(MAX_LLM_CALLS)]

    state, _ = run(monkeypatch, calls, *replies, ai_report())

    assert state["stop_reason"] == "step_limit"
    assert len(calls) == MAX_LLM_CALLS - 1


def test_tool_calls_per_turn_are_capped(monkeypatch, calls):
    names = [str(n) for n in range(MAX_TOOL_CALLS_PER_TURN + 5)]

    run(monkeypatch, calls, lookup(*names), ai("done"), ai_report())

    assert sorted(calls) == sorted(names[:MAX_TOOL_CALLS_PER_TURN])


def test_tool_errors_go_back_to_the_model(monkeypatch, calls):
    state, model = run(
        monkeypatch,
        calls,
        lookup("missing"),
        ai(calls=[("lookup", {})]),  # arguments do not match the schema
        ai(calls=[("no_such_tool", {})]),
        ai("done"),
        ai_report(),
    )

    failed, invalid, unknown = (prompt[-1] for prompt in model.prompts[1:4])
    assert failed.content == "Error: LookupError: Unknown symbol_id: missing"
    assert failed.status == invalid.status == unknown.status == "error"
    assert "no_such_tool" in unknown.content
    assert state["stop_reason"] == "finished"


def test_empty_reply_is_asked_again(monkeypatch, calls):
    state, model = run(
        monkeypatch, calls, ai("\n"), lookup("a"), ai("done"), ai_report()
    )

    assert calls == ["a"]
    assert "empty" in model.prompts[1][-1].content
    assert state["llm_calls"] == 4


def test_invalid_report_is_corrected(monkeypatch, calls):
    state, model = run(
        monkeypatch,
        calls,
        ai("done"),
        ai_report(confidence=7),
        ai("Here is my report in prose."),
        ai_report(confidence=0.7),
    )

    assert state["report"].confidence == 0.7
    assert "confidence" in model.prompts[2][-1].content
    assert "did not call" in model.prompts[3][-1].content
    assert state["llm_calls"] == 4
    assert state["tokens_used"] == 480


def test_code_report_must_name_the_function_to_change(monkeypatch, calls):
    state, model = run(
        monkeypatch,
        calls,
        ai("done"),
        ai_report(function_to_change=None),
        ai_report(),
    )

    assert "function_to_change is required" in model.prompts[2][-1].content
    assert state["report"].function_to_change.function == "checkout"


def test_other_reports_have_no_function_to_change(monkeypatch, calls):
    state, _ = run(monkeypatch, calls, ai("done"), ai_report(category="infrastructure"))

    assert state["report"].function_to_change is None


def test_run_fails_without_a_valid_report(monkeypatch, calls):
    with pytest.raises(InvalidReportError):
        run(monkeypatch, calls, ai("done"), *[ai_report(category="bug")] * 3)


def test_llm_errors_are_retried_twice(monkeypatch, calls):
    class ProviderError(Exception):
        pass

    monkeypatch.setattr(investigation_agent, "RETRY_INTERVAL_SECONDS", 0.01)

    state, _ = run(
        monkeypatch, calls, *[ProviderError("busy")] * 2, ai("done"), ai_report()
    )
    assert state["report"].category == "code"

    with pytest.raises(ProviderError):
        run(monkeypatch, calls, *[ProviderError("down")] * 3)
