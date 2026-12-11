from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class InvestigationState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]

    investigation_id: str
    incident_id: str
    incident_context: dict

    evidence: list[dict]
    final_report: dict | None
