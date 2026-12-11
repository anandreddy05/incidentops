"""LLM provider checks.

The ``live`` tests call the configured provider (``LLM_PROVIDER``) and cost
money. They are skipped unless pytest runs with ``--live``:

    uv run pytest tests/test_llm.py --live -v -s
"""

from typing import Literal

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from incidentops_api.core import llm as llm_module
from incidentops_api.core.config import Settings


@tool
def get_symbol_overview(symbol_id: str) -> str:
    """Return the signature and docstring of a code symbol, given its ID."""
    return (
        "def create(self, payload: OrderCreate) -> Order\n"
        "Create an order. Raises KeyError when the product does not exist."
    )


class IncidentReport(BaseModel):
    category: Literal["code", "infrastructure", "configuration", "unknown"]
    root_cause: str = Field(description="One or two sentences")
    confidence: float = Field(ge=0, le=1)


def assert_usage(message) -> None:
    usage = message.usage_metadata
    print("usage:", usage)
    assert usage is not None
    assert usage["input_tokens"] > 0
    assert usage["output_tokens"] > 0
    assert usage["total_tokens"] == usage["input_tokens"] + usage["output_tokens"]


@pytest.fixture
def live_llm():
    llm_module.get_llm.cache_clear()
    yield llm_module.get_llm()
    llm_module.get_llm.cache_clear()


@pytest.mark.live
def test_live_tool_call_round_trip(live_llm):
    llm = live_llm.bind_tools([get_symbol_overview])
    messages = [
        HumanMessage(
            "Use the get_symbol_overview tool to look up the symbol "
            "'incidentops_lab_api.services.orders:OrderService.create', "
            "then say in one sentence what it does."
        )
    ]

    first = llm.invoke(messages)
    print("tool_calls:", first.tool_calls)
    assert_usage(first)
    assert len(first.tool_calls) >= 1
    call = first.tool_calls[0]
    assert call["name"] == "get_symbol_overview"
    assert "OrderService.create" in call["args"]["symbol_id"]

    messages += [
        first,
        ToolMessage(get_symbol_overview.invoke(call["args"]), tool_call_id=call["id"]),
    ]
    second = llm.invoke(messages)
    print("answer:", second.content)
    assert_usage(second)
    assert not second.tool_calls
    assert "order" in second.content.lower()


@pytest.mark.live
def test_live_structured_output(live_llm):
    structured = live_llm.with_structured_output(IncidentReport, include_raw=True)

    result = structured.invoke(
        "Classify this incident. The orders API returns HTTP 500. Every request "
        "fails with psycopg.OperationalError: connection to server at "
        "'postgres' port 5432 failed: Connection refused. No code was deployed."
    )

    print("parsed:", result["parsed"])
    assert result["parsing_error"] is None
    assert isinstance(result["parsed"], IncidentReport)
    assert_usage(result["raw"])


def test_compute_cost_uses_configured_prices(monkeypatch):
    settings = Settings(llm_input_cost_per_1k=0.5, llm_output_cost_per_1k=2.0)
    monkeypatch.setattr(llm_module, "get_settings", lambda: settings)

    cost = llm_module.compute_cost(
        {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500}
    )

    assert cost == pytest.approx(0.5 + 1.0)


def test_compute_cost_without_usage_is_zero(monkeypatch):
    settings = Settings(llm_input_cost_per_1k=0.5, llm_output_cost_per_1k=2.0)
    monkeypatch.setattr(llm_module, "get_settings", lambda: settings)

    assert llm_module.compute_cost(None) == 0.0
    assert llm_module.compute_cost({}) == 0.0


def test_get_llm_rejects_unknown_provider(monkeypatch):
    monkeypatch.setattr(llm_module, "get_settings", lambda: Settings(llm_provider="x"))
    llm_module.get_llm.cache_clear()
    try:
        with pytest.raises(ValueError, match="Unsupported LLM provider"):
            llm_module.get_llm()
    finally:
        llm_module.get_llm.cache_clear()
