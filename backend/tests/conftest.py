import importlib
from contextlib import asynccontextmanager

import pytest
from agent_fakes import FakeChatModel, FakeGraph
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from remediation_fakes import (
    TEST_DATABASE_URL,
    TOTAL,
    add_investigation,
    create_repository,
    run_tests_in_process,
    use_own_interpreter,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from incidentops_api import api
from incidentops_api.agents import coding_agent
from incidentops_api.core import llm as llm_module
from incidentops_api.core.config import get_settings
from incidentops_api.core.neo4j import neo4j_connection
from incidentops_api.db.base import Base
from incidentops_api.db.dependencies import get_db, get_session_factory
from incidentops_api.main import app
from incidentops_api.services import remediation_service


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
    # Nor does any test publish something on GitHub.
    monkeypatch.setattr(get_settings(), "lab_repo", None)
    monkeypatch.setattr(get_settings(), "github_token", None)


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


# Remediations: used by test_remediations.py and test_reviews.py; other files
# define their own `client`.


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture
def client(sessions):
    def override_get_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = lambda: sessions
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def repository(request, tmp_path, monkeypatch):
    """The configured target repository, with remediation switched on."""
    use_own_interpreter(monkeypatch)
    if not request.node.get_closest_marker("real_test_run"):
        run_tests_in_process(monkeypatch)
    repository = create_repository(tmp_path / "shop")
    settings = get_settings()
    monkeypatch.setattr(settings, "evidence_repo_path", repository)
    monkeypatch.setattr(settings, "workspace_dir", tmp_path / "workspaces")
    monkeypatch.setattr(settings, "lab_test_database_url", SecretStr(TEST_DATABASE_URL))

    async def graph_queries():
        return FakeGraph(TOTAL)

    monkeypatch.setattr(remediation_service, "graph_queries", graph_queries)
    checkpointer = InMemorySaver()

    @asynccontextmanager
    async def open_checkpointer():
        yield checkpointer

    monkeypatch.setattr(remediation_service, "open_checkpointer", open_checkpointer)
    return repository


@pytest.fixture
def script_llm(monkeypatch):
    def script(*replies):
        model = FakeChatModel(messages=iter(replies))
        for module in (api, coding_agent, remediation_service):
            monkeypatch.setattr(module, "get_llm", lambda: model)
        return model

    return script


@pytest.fixture
def investigation_id(sessions):
    return add_investigation(sessions)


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
