import importlib

import pytest

from incidentops_api.core import llm as llm_module
from incidentops_api.core.config import get_settings
from incidentops_api.core.neo4j import neo4j_connection


@pytest.fixture(autouse=True)
def neo4j_unavailable(request, monkeypatch):
    """Run tests as if Neo4j were down, so the suite never needs Docker.

    Tests that need a real Neo4j are marked ``neo4j`` and keep the real
    connection.
    """
    if request.node.get_closest_marker("neo4j"):
        return

    async def unavailable() -> bool:
        return False

    monkeypatch.setattr(neo4j_connection, "try_connect", unavailable)


@pytest.fixture(autouse=True)
def no_startup_cleanup(monkeypatch):
    """Starting the app in a test must not touch the configured database.

    The lifespan marks interrupted runs as failed through the real
    ``SessionLocal``, which dependency overrides do not replace.
    """
    # The package also exports a function named `main`.
    main = importlib.import_module("incidentops_api.main")
    monkeypatch.setattr(main, "fail_interrupted_investigations", lambda factory: 0)
    monkeypatch.setattr(main, "fail_interrupted_remediations", lambda factory: 0)


@pytest.fixture(autouse=True)
def remediation_unconfigured(monkeypatch):
    """No test starts the coding agent by accident (the root ``.env`` may
    configure it); tests that need it set these themselves.
    """
    monkeypatch.setattr(get_settings(), "workspace_dir", None)
    monkeypatch.setattr(get_settings(), "lab_test_database_url", None)


@pytest.fixture(autouse=True)
def llm_unavailable(request, monkeypatch):
    """No test calls the real LLM by accident (the root ``.env`` may hold a key).

    API keys are removed, so ``get_llm()`` raises ``ValueError``. Tests marked
    ``live`` keep the real provider; tests that need a model inject a fake.
    """
    if request.node.get_closest_marker("live"):
        return

    settings = get_settings()
    monkeypatch.setattr(settings, "sarvam_api_key", None)
    monkeypatch.setattr(settings, "openai_api_key", None)
    # A model cached earlier would bypass the missing keys. Nothing is cached
    # afterwards: without keys `get_llm()` raises, and failures are not cached.
    llm_module.get_llm.cache_clear()


def pytest_addoption(parser):
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="run tests marked live (they call the real LLM provider)",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip_live = pytest.mark.skip(reason="calls the live LLM; run with --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)
