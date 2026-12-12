"""Agent tracing (plan Step 7): graph runs with a fake chat model must leave
the expected ``agent_steps`` rows."""

import asyncio
import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from incidentops_api.agents import investigation_agent
from incidentops_api.core.config import get_settings
from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db
from incidentops_api.main import app
from incidentops_api.services.step_recorder import (
    MAX_TEXT_CHARS,
    RUN_INVESTIGATION,
    RUN_SUMMARY,
    StepRecorder,
    list_steps,
    truncate,
)


class FakeChatModel(GenericFakeChatModel):
    """Replays messages; accepts tools; raises the exceptions it is given."""

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        upcoming = next(self.messages)
        if isinstance(upcoming, Exception):
            raise upcoming
        self.messages = iter([upcoming, *self.messages])
        return super()._generate(messages, stop, run_manager, **kwargs)


def ai(content="", calls=(), tokens=(100, 20)):
    return AIMessage(
        content=content,
        tool_calls=[
            {"name": name, "args": args, "id": f"call-{index}"}
            for index, (name, args) in enumerate(calls)
        ],
        usage_metadata=tokens
        and {
            "input_tokens": tokens[0],
            "output_tokens": tokens[1],
            "total_tokens": sum(tokens),
        },
    )


@pytest.fixture
def sessions():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture
def prices(monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_input_cost_per_1k", 1.0)
    monkeypatch.setattr(get_settings(), "llm_output_cost_per_1k", 2.0)


def steps_of(sessions, run_id, run_type=RUN_INVESTIGATION):
    with sessions() as db:
        return list_steps(db, run_type, run_id)


def investigation_graph(monkeypatch, *messages):
    """The real investigation graph, with the model and the grep faked."""
    model = FakeChatModel(messages=iter(messages))
    monkeypatch.setattr(investigation_agent, "get_llm", lambda: model)
    monkeypatch.setattr(
        "incidentops_api.tools.source_code_tools.search_source_code",
        lambda query, max_results: [{"file": "app/orders.py", "line": 7}],
    )
    return investigation_agent.build_investigation_graph()


def run(graph, recorder, text="Why does checkout fail?"):
    return graph.invoke(
        {"messages": [HumanMessage(text)]}, config={"callbacks": [recorder]}
    )


def tool_graph(*tools):
    """A graph that only executes the tool calls of its input message."""
    builder = StateGraph(MessagesState)
    builder.add_node("tools", ToolNode(list(tools), handle_tool_errors=True))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    return builder.compile()


def test_graph_run_records_llm_and_tool_steps(sessions, prices, monkeypatch):
    graph = investigation_graph(
        monkeypatch,
        # Sarvam sends a bare newline as the content of a tool-calling reply.
        ai("\n", calls=[("search_repository", {"query": "checkout"})]),
        ai("Root cause: orders.py", tokens=(200, 50)),
    )
    run_id = uuid.uuid4()

    run(graph, StepRecorder(sessions, RUN_INVESTIGATION, run_id))

    first, search, last = steps_of(sessions, run_id)
    assert [step.seq for step in (first, search, last)] == [1, 2, 3]
    assert [step.kind for step in (first, search, last)] == ["llm", "tool", "llm"]

    assert "[system]" in first.input
    assert "[human]\nWhy does checkout fail?" in first.input
    assert first.output == 'tool_call search_repository({"query": "checkout"})'
    assert (first.input_tokens, first.output_tokens) == (100, 20)
    assert first.cost_usd == pytest.approx(0.14)

    assert search.name == "search_repository"
    assert search.input == '{"query": "checkout"}'
    assert "app/orders.py" in search.output
    assert search.input_tokens is search.output_tokens is search.cost_usd is None

    assert "app/orders.py" in last.input  # the tool result went to the model
    assert last.output == "Root cause: orders.py"
    assert last.cost_usd == pytest.approx(0.3)

    for step in (first, search, last):
        assert step.error is None
        assert step.latency_ms >= 0
        assert step.created_at is not None


def test_async_graph_run_records_steps(sessions):
    async def agent(state):
        model = FakeChatModel(messages=iter([ai("done")]))
        return {"messages": [await model.ainvoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("agent", agent)
    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)
    run_id = uuid.uuid4()
    recorder = StepRecorder(sessions, RUN_INVESTIGATION, run_id)

    asyncio.run(
        builder.compile().ainvoke(
            {"messages": [HumanMessage("hi")]}, config={"callbacks": [recorder]}
        )
    )

    (step,) = steps_of(sessions, run_id)
    assert (step.kind, step.output) == ("llm", "done")


def test_llm_error_is_recorded_and_still_raised(sessions, monkeypatch):
    graph = investigation_graph(monkeypatch, RuntimeError("rate limited"))
    run_id = uuid.uuid4()

    with pytest.raises(RuntimeError, match="rate limited"):
        run(graph, StepRecorder(sessions, RUN_INVESTIGATION, run_id))

    (step,) = steps_of(sessions, run_id)
    assert step.kind == "llm"
    assert step.error == "RuntimeError: rate limited"
    assert step.output is None
    assert step.input_tokens is None


def test_tool_error_is_recorded_when_the_graph_handles_it(sessions):
    @tool
    def broken(query: str) -> str:
        """Always fails."""
        raise ValueError("no such symbol")

    run_id = uuid.uuid4()
    result = tool_graph(broken).invoke(
        {"messages": [ai(calls=[("broken", {"query": "x"})])]},
        config={"callbacks": [StepRecorder(sessions, RUN_INVESTIGATION, run_id)]},
    )

    assert result["messages"][-1].status == "error"
    (step,) = steps_of(sessions, run_id)
    assert (step.kind, step.name) == ("tool", "broken")
    assert step.error == "ValueError: no such symbol"


def test_tool_returning_an_error_message_is_an_error_step(sessions):
    run_id, call_id = uuid.uuid4(), uuid.uuid4()
    recorder = StepRecorder(sessions, RUN_INVESTIGATION, run_id)

    recorder.on_tool_start({"name": "lookup"}, "x", run_id=call_id)
    recorder.on_tool_end(
        ToolMessage("not found", tool_call_id="1", status="error"), run_id=call_id
    )

    (step,) = steps_of(sessions, run_id)
    assert step.output == step.error == "not found"


def test_parallel_tool_calls_each_get_a_step(sessions):
    # Passes only if all the calls are open at the same time.
    barrier = threading.Barrier(4, timeout=10)

    @tool
    def lookup(number: int) -> str:
        """Echo a number."""
        barrier.wait()
        return f"result {number}"

    run_id = uuid.uuid4()
    tool_graph(lookup).invoke(
        {"messages": [ai(calls=[("lookup", {"number": n}) for n in range(4)])]},
        config={"callbacks": [StepRecorder(sessions, RUN_INVESTIGATION, run_id)]},
    )

    steps = steps_of(sessions, run_id)
    assert [step.seq for step in steps] == [1, 2, 3, 4]
    # Each output belongs to its own input.
    assert {(step.input, step.output) for step in steps} == {
        (f'{{"number": {n}}}', f"result {n}") for n in range(4)
    }


def test_resumed_run_continues_the_sequence(sessions, monkeypatch):
    run_id = uuid.uuid4()
    for answer in ("first", "second"):
        graph = investigation_graph(monkeypatch, ai(answer))
        run(graph, StepRecorder(sessions, RUN_INVESTIGATION, run_id))
    # Another run type with the same ID is a separate trace.
    graph = investigation_graph(monkeypatch, ai("summary"))
    run(graph, StepRecorder(sessions, RUN_SUMMARY, run_id))

    steps = steps_of(sessions, run_id)
    assert [(step.seq, step.output) for step in steps] == [(1, "first"), (2, "second")]
    (summary,) = steps_of(sessions, run_id, RUN_SUMMARY)
    assert summary.seq == 1


def test_missing_usage_is_unknown_not_zero(sessions, monkeypatch):
    graph = investigation_graph(monkeypatch, ai("ok", tokens=None))
    run_id = uuid.uuid4()

    run(graph, StepRecorder(sessions, RUN_INVESTIGATION, run_id))

    (step,) = steps_of(sessions, run_id)
    assert step.input_tokens is step.output_tokens is step.cost_usd is None


def test_storage_failure_does_not_break_the_run(monkeypatch, caplog):
    def no_database():
        raise ConnectionError("database is down")

    graph = investigation_graph(monkeypatch, ai("still answered"))

    result = run(graph, StepRecorder(no_database, RUN_INVESTIGATION, uuid.uuid4()))

    assert result["messages"][-1].content == "still answered"
    assert "Could not record llm step" in caplog.text


def test_long_input_is_truncated_in_the_middle(sessions, monkeypatch):
    graph = investigation_graph(monkeypatch, ai("y" * 10_000))
    run_id = uuid.uuid4()

    run(
        graph,
        StepRecorder(sessions, RUN_INVESTIGATION, run_id),
        text="x" * 10_000 + " newest",
    )

    (step,) = steps_of(sessions, run_id)
    assert len(step.input) == len(step.output) == MAX_TEXT_CHARS
    assert step.input.startswith("[system]")
    assert step.input.endswith("newest")
    assert "[truncated, " in step.input


def test_truncate_removes_nul_characters():
    assert truncate("a\x00b") == "ab"


@pytest.fixture
def client(sessions):
    def override_get_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_steps_endpoint_returns_the_trace(client, sessions, monkeypatch):
    incident = client.post("/api/v1/incidents", json={"title": "Checkout fails"})
    created = client.post(f"/api/v1/incidents/{incident.json()['id']}/investigations")
    investigation_id = created.json()["id"]
    url = f"/api/v1/investigations/{investigation_id}/steps"
    assert client.get(url).json() == []

    graph = investigation_graph(
        monkeypatch,
        ai(calls=[("search_repository", {"query": "checkout"})]),
        ai("Root cause: orders.py"),
    )
    recorder = StepRecorder(sessions, RUN_INVESTIGATION, uuid.UUID(investigation_id))
    run(graph, recorder)

    response = client.get(url)
    assert response.status_code == 200
    body = response.json()
    assert [(step["seq"], step["kind"]) for step in body] == [
        (1, "llm"),
        (2, "tool"),
        (3, "llm"),
    ]
    assert body[0]["input_tokens"] == 100
    assert body[1]["name"] == "search_repository"
    assert body[1]["cost_usd"] is None
    assert body[2]["output"] == "Root cause: orders.py"


def test_steps_of_unknown_investigation_returns_404(client):
    response = client.get(f"/api/v1/investigations/{uuid.uuid4()}/steps")
    assert response.status_code == 404
