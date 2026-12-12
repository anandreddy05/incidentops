"""State of the LangGraph investigation agent."""

from operator import add
from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

from incidentops_api.schemas.investigation import InvestigationReport, StopReason


class InvestigationState(TypedDict, total=False):
    """State passed between the nodes of the investigation graph.

    A run starts with ``messages`` only. ``tokens_used`` (input plus output)
    and ``llm_calls`` add up over the run; the limits are enforced on them.
    ``report`` and ``stop_reason`` are set by the last node.
    """

    messages: Annotated[list[BaseMessage], add_messages]
    tokens_used: Annotated[int, add]
    llm_calls: Annotated[int, add]
    report: InvestigationReport
    stop_reason: StopReason
