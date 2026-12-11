from functools import lru_cache

from incidentops_api.core.config import get_settings


@lru_cache
def get_llm():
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
