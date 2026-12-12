"""Helpers shared by the LangGraph agents."""

from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage

MAX_LLM_ATTEMPTS = 3
MAX_TOOL_ERROR_CHARS = 500
CHARS_PER_TOKEN = 4


def count_tokens(prompt: Sequence[BaseMessage], response: AIMessage) -> int:
    """Tokens of one call, input plus output.

    Estimated from the text when the provider reports no usage, so the budget
    always takes effect.
    """
    if usage := response.usage_metadata:
        return usage["input_tokens"] + usage["output_tokens"]
    characters = sum(
        len(str(message.content)) + len(str(getattr(message, "tool_calls", "")))
        for message in [*prompt, response]
    )
    return characters // CHARS_PER_TOKEN


def tool_error(error: Exception) -> str:
    """Tool failures go back to the model, which can try something else."""
    return f"Error: {type(error).__name__}: {error}"[:MAX_TOOL_ERROR_CHARS]
