"""Agent observability: one ``agent_steps`` row per LLM and tool call.

:class:`StepRecorder` is a LangChain callback handler, so it traces any
LangGraph graph, chain or chat model without changes to them::

    recorder = StepRecorder(session_factory, RUN_INVESTIGATION, investigation.id)
    graph.invoke(state, config={"callbacks": [recorder]})

Recording never breaks the run it observes: a step that cannot be stored is
logged and dropped. Enforcement (the token budget of Step 8) must therefore use
the run's own state, not these rows.
"""

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.outputs import LLMResult
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from incidentops_api.core.llm import compute_cost
from incidentops_api.models import AgentStep

logger = logging.getLogger(__name__)

RUN_INVESTIGATION = "investigation"
RUN_SUMMARY = "summary"
RUN_REMEDIATION = "remediation"

KIND_LLM = "llm"
KIND_TOOL = "tool"

MAX_TEXT_CHARS = 4_000
MAX_ERROR_CHARS = 2_000
MAX_NAME_CHARS = 200


def truncate(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    """Cut ``text`` to at most ``limit`` characters by dropping its middle.

    Both ends are kept: an LLM call's input starts with the system prompt and
    ends with the newest messages, and the newest messages are what changed.
    NUL characters are removed because PostgreSQL text cannot store them.
    """
    text = text.replace("\x00", "")
    if len(text) <= limit:
        return text
    marker = f"\n… [truncated, {len(text)} characters in total] …\n"
    keep = limit - len(marker)
    head = keep // 2
    return text[:head] + marker + text[len(text) - (keep - head) :]


def _to_text(value: Any) -> str:
    """``value`` as text: strings unchanged, anything else as JSON."""
    if isinstance(value, str):
        return value
    return json.dumps(value, default=str, ensure_ascii=False)


def _message_text(message: BaseMessage) -> str:
    """A message's content, plus the tool calls it requests."""
    parts = []
    # Providers may send blank content ("\n") along with tool calls.
    if message.content and (text := _to_text(message.content).strip()):
        parts.append(text)
    for call in getattr(message, "tool_calls", None) or []:
        parts.append(f"tool_call {call['name']}({_to_text(call['args'])})")
    # Calls whose arguments were not valid JSON; they never reach a tool.
    for call in getattr(message, "invalid_tool_calls", None) or []:
        parts.append(f"invalid_tool_call {call.get('name')}({call.get('args')})")
    return "\n".join(parts)


def _error_text(error: BaseException) -> str:
    return truncate(f"{type(error).__name__}: {error}", MAX_ERROR_CHARS)


def _usage(result: LLMResult) -> dict[str, int] | None:
    """Tokens reported by the provider, or ``None`` when it reported none."""
    reported = [
        usage
        for generations in result.generations
        for generation in generations
        if (
            usage := getattr(
                getattr(generation, "message", None), "usage_metadata", None
            )
        )
    ]
    if not reported:
        return None
    return {
        key: sum(int(usage.get(key) or 0) for usage in reported)
        for key in ("input_tokens", "output_tokens")
    }


@dataclass
class _OpenStep:
    """A call that has started but not ended."""

    position: int
    kind: str
    name: str
    input: str
    started: float


class StepRecorder(BaseCallbackHandler):
    """Writes the LLM and tool calls of one run to ``agent_steps``.

    A row is inserted when its call ends, in a transaction of its own, so a
    run's steps are visible while it is still going. ``seq`` follows the order
    in which calls *started*. A recorder for a run that already has steps (a
    resumed run) continues after them. Calls cut off by a process crash leave
    no row, only a gap in ``seq``.

    Callbacks arrive from several threads (LangGraph runs parallel tool calls
    in a thread pool, and async runs call this handler in an executor), so
    state and writes are guarded by a lock.

    Args:
        session_factory: Sessions for the inserts; independent of the caller's.
        run_type: ``investigation``, ``remediation`` or ``summary``: what
            ``run_id`` refers to.
        run_id: ID of the investigation, remediation or repository ingestion.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        run_type: str,
        run_id: uuid.UUID,
    ) -> None:
        self.session_factory = session_factory
        self.run_type = run_type
        self.run_id = run_id
        self._lock = threading.Lock()
        self._open: dict[uuid.UUID, _OpenStep] = {}
        self._started = 0
        # Highest ``seq`` the run had before this recorder; read on first write.
        self._offset: int | None = None

    # LLM calls

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: uuid.UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        text = "\n\n".join(
            f"[{message.type}]\n{_message_text(message)}"
            for batch in messages
            for message in batch
        )
        self._start(run_id, KIND_LLM, _model_name(serialized, metadata, kwargs), text)

    def on_llm_start(
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: uuid.UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._start(
            run_id,
            KIND_LLM,
            _model_name(serialized, metadata, kwargs),
            "\n\n".join(prompts),
        )

    def on_llm_end(
        self, response: LLMResult, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        output = "\n\n".join(
            _message_text(generation.message)
            if hasattr(generation, "message")
            else generation.text
            for generations in response.generations
            for generation in generations
        )
        self._end(run_id, output=output, usage=_usage(response))

    def on_llm_error(
        self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        self._end(run_id, error=_error_text(error))

    # Tool calls

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: uuid.UUID,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        name = (serialized or {}).get("name") or kwargs.get("name") or "tool"
        text = input_str if inputs is None else _to_text(inputs)
        self._start(run_id, KIND_TOOL, name, text)

    def on_tool_end(self, output: Any, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        if not isinstance(output, ToolMessage):
            self._end(run_id, output=_to_text(output))
            return
        text = _to_text(output.content)
        # A tool that handles its own errors ends normally with status "error".
        error = truncate(text, MAX_ERROR_CHARS) if output.status == "error" else None
        self._end(run_id, output=text, error=error)

    def on_tool_error(
        self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        self._end(run_id, error=_error_text(error))

    # Storage

    def _start(self, call_id: uuid.UUID, kind: str, name: str, text: str) -> None:
        with self._lock:
            self._started += 1
            self._open[call_id] = _OpenStep(
                position=self._started,
                kind=kind,
                name=name[:MAX_NAME_CHARS],
                input=truncate(text),
                started=time.perf_counter(),
            )

    def _end(
        self,
        call_id: uuid.UUID,
        output: str | None = None,
        usage: dict[str, int] | None = None,
        error: str | None = None,
    ) -> None:
        ended = time.perf_counter()
        with self._lock:
            step = self._open.pop(call_id, None)
            if step is None:
                return
            try:
                self._insert(step, ended, output, usage, error)
            # Losing a trace row must not fail the run, whatever the cause.
            except Exception:
                logger.exception(
                    "Could not record %s step %s of %s %s",
                    step.kind,
                    step.name,
                    self.run_type,
                    self.run_id,
                )

    def _insert(
        self,
        step: _OpenStep,
        ended: float,
        output: str | None,
        usage: dict[str, int] | None,
        error: str | None,
    ) -> None:
        with self.session_factory() as db:
            if self._offset is None:
                self._offset = (
                    db.scalar(
                        select(func.max(AgentStep.seq)).where(
                            AgentStep.run_type == self.run_type,
                            AgentStep.run_id == self.run_id,
                        )
                    )
                    or 0
                )
            db.add(
                AgentStep(
                    run_type=self.run_type,
                    run_id=self.run_id,
                    seq=self._offset + step.position,
                    kind=step.kind,
                    name=step.name,
                    input=step.input,
                    output=None if output is None else truncate(output),
                    input_tokens=usage["input_tokens"] if usage else None,
                    output_tokens=usage["output_tokens"] if usage else None,
                    cost_usd=compute_cost(usage) if usage else None,
                    latency_ms=round((ended - step.started) * 1000),
                    error=error,
                )
            )
            db.commit()


def _model_name(
    serialized: dict[str, Any] | None,
    metadata: dict[str, Any] | None,
    kwargs: dict[str, Any],
) -> str:
    """The model's name (``sarvam-105b``), else the name of its class."""
    return str(
        (metadata or {}).get("ls_model_name")
        or (serialized or {}).get("name")
        or kwargs.get("name")
        or "llm"
    )


def run_usage(db: Session, run_type: str, run_id: uuid.UUID) -> tuple[int, float]:
    """Total tokens (input plus output) and cost in USD of one run's steps."""
    tokens, cost = db.execute(
        select(
            func.coalesce(func.sum(AgentStep.input_tokens), 0)
            + func.coalesce(func.sum(AgentStep.output_tokens), 0),
            func.coalesce(func.sum(AgentStep.cost_usd), 0.0),
        ).where(AgentStep.run_type == run_type, AgentStep.run_id == run_id)
    ).one()
    return int(tokens), float(cost)


def list_steps(db: Session, run_type: str, run_id: uuid.UUID) -> list[AgentStep]:
    """Steps of one run, in the order their calls started."""
    return list(
        db.scalars(
            select(AgentStep)
            .where(AgentStep.run_type == run_type, AgentStep.run_id == run_id)
            .order_by(AgentStep.seq)
        )
    )
