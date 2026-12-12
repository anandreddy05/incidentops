"""LLM provider abstraction.

Code that needs a chat model gets it from :func:`get_llm` instead of importing
a provider SDK, so the provider is a configuration choice.
"""

from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from incidentops_api.core.config import get_settings


@lru_cache
def get_llm():
    """Build the chat model selected by ``LLM_PROVIDER`` and ``LLM_MODEL``.

    Supports ``sarvam`` (the default, via ``langchain-sarvam``) and ``openai``.
    Provider packages are imported lazily, so only the selected one has to be
    installed. Temperature is 0 for repeatable output. The model is cached for
    the life of the process; a failed call is not cached.

    Raises:
        ValueError: The provider is unknown or its API key is not configured.
    """
    settings = get_settings()
    provider = settings.llm_provider.lower()

    if provider == "sarvam":
        from langchain_sarvam import ChatSarvam

        if not settings.sarvam_api_key:
            raise ValueError("SARVAM_API_KEY is not configured")

        return ChatSarvam(
            model=settings.llm_model,
            temperature=0,
            api_key=settings.sarvam_api_key,
        )

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is not configured")

        return ChatOpenAI(
            model=settings.llm_model,
            temperature=0,
            api_key=settings.openai_api_key,
        )

    raise ValueError(f"Unsupported LLM provider: {provider}")


def call_options(max_tokens: int, reasoning_effort: str) -> dict[str, Any]:
    """Per-call options to bind to the model from :func:`get_llm`.

    ``max_tokens`` caps the output, including reasoning. ``reasoning_effort`` is
    sent to Sarvam only; empty means the provider default.
    """
    options: dict[str, Any] = {"max_tokens": max_tokens}
    if reasoning_effort and get_settings().llm_provider.lower() == "sarvam":
        options["reasoning_effort"] = reasoning_effort
    return options


def compute_cost(usage_metadata: Mapping[str, Any] | None) -> float:
    """Cost in USD of one LLM call, from its LangChain ``usage_metadata``.

    Prices come from ``LLM_INPUT_COST_PER_1K`` and ``LLM_OUTPUT_COST_PER_1K``.
    Missing usage counts as zero tokens.
    """
    if not usage_metadata:
        return 0.0
    settings = get_settings()
    input_tokens = usage_metadata.get("input_tokens", 0) or 0
    output_tokens = usage_metadata.get("output_tokens", 0) or 0
    return (
        input_tokens * settings.llm_input_cost_per_1k
        + output_tokens * settings.llm_output_cost_per_1k
    ) / 1000
