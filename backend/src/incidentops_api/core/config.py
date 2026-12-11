from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[3]
ENV_FILE = BASE_DIR.parent / ".env"


class Settings(BaseSettings):
    app_name: str = "IncidentOps API"
    environment: str = "development"
    log_level: str = "INFO"

    database_url: str = (
        "postgresql+psycopg://incidentops:change_me@localhost:5435/incidentops"
    )
    # Neo4j configuration
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: SecretStr | None = None
    evidence_repo_path: Path | None = None

    # LLM configuration
    llm_provider: str = "sarvam"
    llm_model: str = "sarvam-105b"

    sarvam_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None

    # Token prices in USD per 1,000 tokens, used to compute the cost of LLM calls.
    llm_input_cost_per_1k: float = 0.0
    llm_output_cost_per_1k: float = 0.0

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
