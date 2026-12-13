"""Eval scenarios: a failure with a known cause.

``scenarios/<name>/`` holds ``events.json`` (telemetry recorded from the lab
while it failed), ``metrics.json`` (the fixture behind the faked Prometheus),
``expected.json`` (the right answer) and, for code bugs, ``bug.patch`` and
``hidden_test.py``, which checks a fix and is never shown to an agent.
"""

import json
import shutil
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from itertools import cycle
from pathlib import Path
from typing import Any

from incidentops_api.schemas.investigation import ReportCategory
from incidentops_api.services.metrics_service import PrometheusMetrics

SCENARIOS_DIR = Path(__file__).parent / "scenarios"

# The lab commit the patches and the line numbers in the stack traces belong to.
LAB_COMMIT = "b67aced"

# In the order in which ``InvestigationContext.get_metrics`` takes them.
SNAPSHOTS = ("before_incident", "during_incident", "now")


@dataclass(frozen=True)
class Scenario:
    """One scenario. ``file``, ``function``, ``patch`` and ``hidden_test`` are only
    set for code bugs; ``function`` is the qualified name of the function to change.
    """

    name: str
    category: ReportCategory
    file: str | None
    function: str | None
    events: list[dict[str, Any]]
    metrics: dict[str, dict[str, Any]]
    patch: Path | None
    hidden_test: Path | None = None


def load_scenario(directory: Path) -> Scenario:
    def read(name: str) -> Any:
        return json.loads((directory / name).read_text(encoding="utf-8"))

    expected = read("expected.json")
    patch = directory / "bug.patch"
    hidden_test = directory / "hidden_test.py"
    return Scenario(
        name=directory.name,
        category=expected["category"],
        file=expected.get("file"),
        function=expected.get("function"),
        events=read("events.json"),
        metrics=read("metrics.json"),
        patch=patch if patch.is_file() else None,
        hidden_test=hidden_test if hidden_test.is_file() else None,
    )


def load_scenarios(names: list[str] | None = None) -> list[Scenario]:
    """The named scenarios, or all of them.

    Raises:
        LookupError: There is no scenario of that name.
    """
    available = {path.name: path for path in sorted(SCENARIOS_DIR.iterdir())}
    if unknown := set(names or []) - set(available):
        raise LookupError(
            f"Unknown scenario: {', '.join(sorted(unknown))}. "
            f"Available: {', '.join(available)}"
        )
    return [load_scenario(available[name]) for name in names or available]


class FixtureMetrics(PrometheusMetrics):
    """The faked Prometheus: a scenario's snapshots, whatever the time."""

    def __init__(self, snapshots: dict[str, dict[str, Any]], job: str) -> None:
        super().__init__(url="", job=job)
        self._snapshots = cycle([snapshots[name] for name in SNAPSHOTS])

    async def snapshot(self, at: datetime) -> dict[str, Any]:
        return dict(next(self._snapshots))


def _git(*args: str | Path) -> None:
    subprocess.run(["git", *map(str, args)], check=True, capture_output=True, text=True)


def _remove(directory: Path) -> None:
    """Delete a clone; git's object files are read-only, which Windows refuses."""

    def make_writable(function, path, error):
        Path(path).chmod(stat.S_IWRITE)
        function(path)

    shutil.rmtree(directory, onexc=make_writable)


@contextmanager
def patched_clone(
    lab: Path, patch: Path | None, commit: str = LAB_COMMIT
) -> Iterator[Path]:
    """A temporary clone of the lab at ``commit`` with the bug committed on top:
    the coding agent works on the last commit. The directory around the clone is
    temporary too and may be used for more files of the run.

    The lab checkout is only read. The clone shares no files with it
    (``--no-hardlinks``), and its name does not tell the agent the scenario.

    Raises:
        subprocess.CalledProcessError: The lab has no such commit, or the patch
            does not apply to it.
    """
    parent = Path(tempfile.mkdtemp(prefix="incidentops-evals-"))
    try:
        clone = parent / f"lab-eval-{uuid.uuid4().hex[:8]}"
        # LF endings everywhere, so patches apply and summaries are reused
        # whatever the machine's git configuration.
        _git(
            *("clone", "--no-hardlinks", "--no-checkout"),
            *("-c", "core.autocrlf=false", lab, clone),
        )
        _git("-C", clone, "checkout", "--detach", commit)
        if patch:
            _git("-C", clone, "apply", "--index", patch)
            _git(
                *("-C", clone, "-c", "user.name=Lab"),
                *("-c", "user.email=lab@example.invalid"),
                # The message must not tell that this is a planted bug.
                *("commit", "--quiet", "--no-verify", "-m", "chore: update services"),
            )
        yield clone
    finally:
        _remove(parent)
