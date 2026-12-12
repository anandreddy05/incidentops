"""Application settings, read from environment variables and the root ``.env``.

``.env`` lives at the repository root (:data:`ENV_FILE`), not in ``backend/``.
Environment variables take precedence over it; unknown keys are ignored.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[3]
ENV_FILE = BASE_DIR.parent / ".env"


class Settings(BaseSettings):
    """Typed configuration. Each field is read from the environment variable of the
    same name in upper case (``database_url`` from ``DATABASE_URL``).

    Notable fields:

    - ``evidence_repo_path``: local checkout of the target repository. It is
      read (grep search, stack-frame normalization, ingestion), never written.
      When unset, those features return nothing or refuse to run.
    - ``neo4j_password``: when unset, Neo4j is treated as unavailable and the
      app runs degraded.
    - ``llm_provider`` and ``llm_model``: the chat model built by
      :func:`incidentops_api.core.llm.get_llm`.
    - ``llm_input_cost_per_1k`` and ``llm_output_cost_per_1k``: USD prices for
      :func:`incidentops_api.core.llm.compute_cost`. They default to 0, so costs
      read 0 until prices are configured.

    Secrets are ``SecretStr`` so they are masked in reprs and logs.
    """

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

    # Code summaries generated during repository ingestion (plan Step 6).
    summaries_enabled: bool = True
    summary_concurrency: int = 4
    summary_max_source_chars: int = 4_000
    # Output cap per summary call; reasoning tokens count against it. Sarvam's
    # default (2,048) was used up by reasoning on large functions, and 4,096
    # still failed on 2 of 192 calls when reasoning ran away.
    summary_max_tokens: int = 8_192
    # Sarvam only: "low" reasons about 3x less than the default on small
    # symbols. Empty means the provider default.
    summary_reasoning_effort: str = "low"

    # Investigation agent (plan Step 8). Input plus output tokens of all LLM calls
    # of one investigation; when reached, the agent must write its report.
    investigation_token_budget: int = 60_000
    # Output cap per LLM call, and Sarvam's reasoning effort, as for summaries.
    investigation_max_output_tokens: int = 8_192
    investigation_reasoning_effort: str = "low"

    # Prometheus that scrapes the target service, and its `job` label there
    # (plan Step 9). An empty URL turns the metrics tool off.
    prometheus_url: str = "http://localhost:9090"
    prometheus_job: str = "incidentops-lab-api"

    # Lowest report confidence with which a code incident may go on to
    # remediation without a human looking at it first.
    remediation_min_confidence: float = Field(default=0.7, ge=0, le=1)

    # Coding agent (plan Step 12). It is off until both are set: the directory
    # for its clones, outside both repositories, and the lab's test database,
    # whose data the lab's test suite deletes.
    workspace_dir: Path | None = None
    lab_test_database_url: SecretStr | None = None
    remediation_max_files: int = Field(default=5, ge=2)
    # Input plus output tokens of all LLM calls of one remediation. With 150,000
    # a live run ended before its third test run.
    remediation_token_budget: int = 250_000
    # Output cap per LLM call. A call can contain a whole file.
    remediation_max_output_tokens: int = 16_384
    remediation_reasoning_effort: str = "low"
    remediation_test_timeout_seconds: int = Field(default=300, gt=0)

    # Where approved fixes go (plan Step 13): the GitHub repository of the lab as
    # ``owner/name``, and a token that may push branches and open pull requests
    # there. Fixes cannot be approved until both are set.
    lab_repo: str | None = None
    github_token: SecretStr | None = None

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings`.

    Cached: the environment and ``.env`` are read on the first call only.
    """
    return Settings()
