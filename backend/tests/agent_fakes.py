"""Fakes shared by the agent tests: a scripted chat model and a graph."""

from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from pydantic import Field

from incidentops_api.services.metrics_service import METRICS


class FakeChatModel(GenericFakeChatModel):
    """Replays messages; accepts tools; raises the exceptions it is given.

    ``prompts`` holds the messages of every call, ``bound`` the arguments of
    every ``bind_tools``.
    """

    prompts: list[Any] = Field(default_factory=list)
    bound: list[Any] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound.append((tools, kwargs))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(list(messages))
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


def report_args(**changes):
    return {
        "category": "code",
        "root_cause": "checkout() in app/orders.py reads a misspelled attribute.",
        "file_to_change": "app/orders.py",
        "function_to_change": "checkout",
        "confidence": 0.9,
        "evidence": [],
        "suggested_actions": ["Fix the attribute name."],
        **changes,
    }


def ai_report(tokens=(100, 20), **changes):
    """The model's answer when it is forced to submit the report."""
    return ai(calls=[("InvestigationReport", report_args(**changes))], tokens=tokens)


class FakeGraph:
    """``GraphQueryService`` over a dict of overviews."""

    def __init__(self, *symbols, neighbors=(), source=""):
        self.symbols = {symbol["symbol_id"]: symbol for symbol in symbols}
        self.neighbors = list(neighbors)
        self.source = source
        self.limits = []

    async def find_symbol_at(self, file, line):
        for symbol in self.symbols.values():
            if (
                symbol["file"] == file
                and symbol["start_line"] <= line <= symbol["end_line"]
            ):
                return symbol
        return None

    async def find_symbol_named(self, file, name):
        for symbol in self.symbols.values():
            if symbol["file"] == file and symbol["qualified_name"] == name:
                return symbol
        return None

    async def get_overview(self, symbol_id):
        return self.symbols.get(symbol_id)

    async def search_symbols(self, text, limit):
        self.limits.append(limit)
        return list(self.symbols.values())[:limit]

    async def get_neighbors(self, symbol_id, direction, depth, limit):
        self.limits.append(limit)
        return self.neighbors[:limit]

    async def get_source(self, symbol_id):
        symbol = self.symbols.get(symbol_id)
        if symbol is None:
            return None
        return {
            "symbol_id": symbol_id,
            "file": symbol["file"],
            "start_line": symbol["start_line"],
            "end_line": symbol["end_line"],
            "source": self.source,
        }


class FakeMetrics:
    """``PrometheusMetrics`` with the same snapshot at any time.

    ``times`` holds the requested times.
    """

    job = "shop"

    def __init__(self, **values):
        self.values = {name: None for name in METRICS} | values
        self.times = []

    async def snapshot(self, at):
        self.times.append(at)
        return dict(self.values)


CHECKOUT = {
    "kind": "Function",
    "symbol_id": "app.orders:checkout",
    "name": "checkout",
    "qualified_name": "checkout",
    "module": "app.orders",
    "file": "app/orders.py",
    "start_line": 10,
    "end_line": 40,
    "signature": "def checkout(user_id)",
    "docstring": None,
    "summary": "Turns a cart into an order.",
    "routes": [],
    "is_async": False,
}
