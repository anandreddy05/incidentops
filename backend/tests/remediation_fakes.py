"""A small target repository with a defect, for the coding agent's tests."""

import atexit
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

from incidentops_api.schemas.remediation import TestResults
from incidentops_api.services.workspace import Workspace

CODE = "backend/src/orders.py"
EXISTING_TEST = "backend/tests/test_orders.py"
NEW_TEST = "backend/tests/test_total_regression.py"

BROKEN = "def total(prices):\n    return sum(prices) + 1\n\n\ndef count(prices):\n    return len(prices)\n"
FIXED = BROKEN.replace(" + 1", "")
REGRESSION_TEST = (
    "from orders import total\n\n\ndef test_total():\n    assert total([2, 3]) == 5\n"
)

TEST_DATABASE_URL = "postgresql+psycopg://lab:secret@localhost:5434/lab_test"


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def create_repository(directory):
    """A committed repository laid out like the lab."""
    shutil.copytree(_template(), directory)
    return directory


@cache
def _template():
    """Made once, because git commands are slow on Windows."""
    directory = Path(tempfile.mkdtemp(prefix="incidentops-tests-")) / "template"
    atexit.register(shutil.rmtree, directory.parent, ignore_errors=True)
    files = {
        CODE: BROKEN,
        EXISTING_TEST: (
            "from orders import count\n\n\n"
            "def test_count():\n    assert count([1, 2]) == 2\n"
        ),
        "backend/tests/conftest.py": "",
        "backend/pyproject.toml": (
            '[tool.pytest.ini_options]\npythonpath = ["src"]\ntestpaths = ["tests"]\n'
            # Plugins of this environment that take seconds to load.
            'addopts = "-p no:langsmith_plugin -p no:anyio"\n'
        ),
        "README.md": "shop\n",
    }
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    git(directory.parent, "init", "--quiet", "--initial-branch=main", str(directory))
    git(directory, "config", "core.autocrlf", "false")
    git(directory, "add", ".")
    git(
        directory,
        *("-c", "user.name=Test", "-c", "user.email=test@example.com"),
        *("commit", "--quiet", "-m", "initial"),
    )
    return directory


def snapshot(directory):
    """Every file of a directory with its content, ``.git`` included."""
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def use_own_interpreter(monkeypatch):
    """Skip ``uv sync``; run the workspace's tests with this environment."""
    monkeypatch.setattr(Workspace, "install", lambda self: None)
    monkeypatch.setattr(Workspace, "python", sys.executable)


def run_tests_in_process(monkeypatch):
    """Replace the slow test run: calls ``test_total`` of the new test file on
    the current code. ``test_workspace.py`` covers the real run.
    """

    def run_tests(workspace):
        code = (workspace.root / CODE).read_text(encoding="utf-8")
        test = REGRESSION_TEST.partition("\n\n\n")[2]
        output = ""
        try:
            namespace = {}
            exec(code + "\n\n" + test, namespace)  # noqa: S102
            namespace["test_total"]()
        except AssertionError:
            output = f"total([2, 3]) is {namespace['total']([2, 3])}, not 5"
        return TestResults(
            passed=not output,
            exit_code=int(bool(output)),
            regression_tests=[NEW_TEST],
            output=output,
            duration_ms=1,
        )

    monkeypatch.setattr(Workspace, "run_tests", run_tests)
