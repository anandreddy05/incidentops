"""Checks of the coding agent's fixes with tests that it never sees.

Check the hidden tests themselves, without an LLM: each must fail with the bug
and pass without it::

    uv run python -m evals.fixes [--scenario NAME]

Needs ``LAB_TEST_DATABASE_URL``; the lab's tests delete all data in it.
"""

import argparse
import sys
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from evals.scenarios import LAB_COMMIT, Scenario, load_scenarios, patched_clone
from incidentops_api.core.config import get_settings
from incidentops_api.services.workspace import (
    Workspace,
    check_test_database,
    run_git,
)

HIDDEN_TEST = "backend/tests/test_hidden_fix.py"
MAX_OUTPUT_CHARS = 3_000


def lab_test_database() -> str:
    """The configured test database.

    Raises:
        ValueError: It is not configured or not clearly a test database.
    """
    url = get_settings().lab_test_database_url
    if url is None:
        raise ValueError("LAB_TEST_DATABASE_URL is not configured")
    check_test_database(url.get_secret_value())
    return url.get_secret_value()


def check_fix(source: Path, diff: str | None, hidden_test: Path) -> dict[str, Any]:
    """Apply ``diff`` to the last commit of ``source`` in a fresh clone and run
    the repository's own tests there, then the hidden test.

    Not in the agent's workspace: its tests ran there and could have left
    something behind. The agent's own new tests are not run either.

    Raises:
        ValueError: The test database is not configured.
        WorkspaceError: The clone cannot be set up or the diff does not apply.
    """
    settings = get_settings()
    root = source.parent / f"check-{uuid.uuid4().hex[:8]}"
    workspace = Workspace.create(
        source,
        root,
        "check",
        test_database_url=lab_test_database(),
        max_files=settings.remediation_max_files,
        test_timeout=settings.remediation_test_timeout_seconds,
    )
    if diff:
        patch = source.parent / f"{root.name}.patch"
        patch.write_bytes(diff.encode())
        run_git(root, "apply", "--whitespace=nowarn", str(patch))
    workspace.install()

    own = [
        name
        for name in workspace.test_files
        if PurePosixPath(name).name.startswith("test_")
    ]
    suite = workspace.run_pytest(own)
    (root / HIDDEN_TEST).write_bytes(hidden_test.read_bytes())
    hidden = workspace.run_pytest([HIDDEN_TEST])
    result = {
        "suite_passed": suite.exit_code == 0 and bool(suite.passed),
        "hidden_passed": hidden.exit_code == 0 and bool(hidden.passed),
        "suite_tests": len(suite.outcomes),
        "hidden_tests": len(hidden.outcomes),
    }
    failed = [
        run.output[-MAX_OUTPUT_CHARS:] for run in (suite, hidden) if run.exit_code != 0
    ]
    return {**result, "output": "\n\n".join(failed) or None}


def check_hidden_test(scenario: Scenario, lab: Path, commit: str = LAB_COMMIT) -> bool:
    """Whether the hidden test fails with the bug and passes without it. Prints
    a line, and the output if something is wrong.
    """
    results = []
    for patch in (scenario.patch, None):
        with patched_clone(lab, patch, commit) as clone:
            results.append(check_fix(clone, None, scenario.hidden_test))
    bug, healthy = results
    valid = (
        bug["hidden_tests"] > 0
        and not bug["hidden_passed"]
        and healthy["hidden_passed"]
        and healthy["suite_passed"]
    )
    print(
        f"{scenario.name:<30} with bug: hidden "
        f"{'passes' if bug['hidden_passed'] else 'fails'}, own suite "
        f"{'passes' if bug['suite_passed'] else 'fails'}; without: hidden "
        f"{'passes' if healthy['hidden_passed'] else 'fails'}, own suite "
        f"{'passes' if healthy['suite_passed'] else 'fails'}"
        f"  {'ok' if valid else 'INVALID'}",
        flush=True,
    )
    if not valid:
        print(bug["output"], healthy["output"], sep="\n\n")
    return valid


def main() -> int:
    parser = argparse.ArgumentParser(prog="evals.fixes", description=__doc__)
    parser.add_argument(
        "--scenario", action="append", metavar="NAME", help="only this one; repeatable"
    )
    args = parser.parse_args()
    lab = get_settings().evidence_repo_path
    if lab is None or not lab.is_dir():
        parser.error("EVIDENCE_REPO_PATH must be the incidentops-lab checkout")
    try:
        lab_test_database()
        scenarios = load_scenarios(args.scenario)
    except (LookupError, ValueError) as exc:
        parser.error(str(exc))
    valid = [check_hidden_test(item, lab) for item in scenarios if item.hidden_test]
    return 0 if all(valid) else 1


if __name__ == "__main__":
    sys.exit(main())
