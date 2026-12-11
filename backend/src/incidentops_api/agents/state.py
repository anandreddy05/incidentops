"""State of the LangGraph investigation agent."""

from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class InvestigationState(TypedDict):
    """State passed between the nodes of the investigation graph.

    ``messages`` uses LangGraph's ``add_messages`` reducer: nodes return new
    messages, which are appended instead of replacing the list. The other keys
    are carried unchanged; the current graph reads only ``messages``.
    """

    messages: Annotated[list[BaseMessage], add_messages]

    investigation_id: str
    incident_id: str
    incident_context: dict

    evidence: list[dict]
    final_report: dict | None
