"""Prototype LangGraph investigation agent: an LLM loop with one tool.

Not wired into the API: ``POST /api/v1/investigations/{id}/run`` runs the
rule-based :mod:`incidentops_api.services.investigation_service`. This graph
has no token budget or checkpointing. To record its LLM and tool calls, invoke
it with a :class:`~incidentops_api.services.step_recorder.StepRecorder` in
``config["callbacks"]``.
"""

from langchain_core.messages import SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from incidentops_api.agents.state import InvestigationState
from incidentops_api.core.llm import get_llm
from incidentops_api.tools.source_code_tools import search_repository

SYSTEM_PROMPT = """
You are an experienced Site Reliability Engineering investigator.

Your job is to investigate production incidents using the evidence
provided to you.

Rules:
1. Analyze the supplied incident context carefully.
2. Use search_repository when source-code evidence is needed.
3. Never invent telemetry, logs, code or evidence.
4. Clearly distinguish observed facts from hypotheses.
5. Never claim a root cause without supporting evidence.
6. Never modify source code, databases or production systems.
7. Never execute remediation actions.
8. Return a concise, evidence-backed investigation report.
"""

tools = [search_repository]


def build_investigation_graph():
    """Compile the agent graph, which alternates ``agent`` and ``tools`` nodes.

    The ``agent`` node calls the configured LLM, with :data:`tools` bound, on
    :data:`SYSTEM_PROMPT` plus the conversation. ``tools_condition`` routes to
    the ``tools`` node when the reply requests tool calls and ends the run when
    it does not. The prompt's rules are guidance only; what the agent can do is
    limited by its tools (here, read-only repository search).

    Raises:
        ValueError: From :func:`get_llm`, when the LLM is not configured.
    """
    llm = get_llm()
    llm_with_tools = llm.bind_tools(tools)

    def agent_node(state: InvestigationState):
        """Call the model on the system prompt plus the conversation so far."""
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            *state["messages"],
        ]

        response = llm_with_tools.invoke(messages)

        return {"messages": [response]}

    builder = StateGraph(InvestigationState)

    builder.add_node("agent", agent_node)
    builder.add_node("tools", ToolNode(tools))

    builder.add_edge(START, "agent")

    builder.add_conditional_edges(
        "agent",
        tools_condition,
        {
            "tools": "tools",
            END: END,
        },
    )

    builder.add_edge("tools", "agent")

    return builder.compile()
