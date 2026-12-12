"""The coding agent's clone: what can be read, written and run in it."""

import os
import time

import pytest
from remediation_fakes import (
    BROKEN,
    CODE,
    EXISTING_TEST,
    FIXED,
    NEW_TEST,
    REGRESSION_TEST,
    TEST_DATABASE_URL,
    create_repository,
    git,
    snapshot,
    use_own_interpreter,
)

from incidentops_api.services.workspace import (
    Workspace,
    WorkspaceError,
    check_test_database,
    has_uncommitted_changes,
    is_test_file,
    keep_blank_lines,
)


@pytest.fixture
def source(tmp_path):
    return create_repository(tmp_path / "shop")


@pytest.fixture
def open_workspace(source, tmp_path, monkeypatch):
    use_own_interpreter(monkeypatch)

    def create(max_files=5, test_timeout=60):
        return Workspace.create(
            source,
            tmp_path / "workspaces" / "one",
            "incidentops/fix-1",
            test_database_url=TEST_DATABASE_URL,
            max_files=max_files,
            test_timeout=test_timeout,
        )

    return create


@pytest.fixture
def workspace(open_workspace):
    return open_workspace()


def fix(workspace, test=REGRESSION_TEST):
    workspace.read_file(CODE)
    workspace.write_file(CODE, FIXED)
    workspace.write_file(NEW_TEST, test)


def test_clone_has_its_own_branch_and_no_remote(workspace, source):
    assert git(workspace.root, "branch", "--show-current").strip() == (
        "incidentops/fix-1"
    )
    assert git(workspace.root, "remote") == ""
    assert workspace.base_commit == git(source, "rev-parse", "HEAD").strip()


def test_existing_directory_is_not_reused(open_workspace):
    open_workspace()

    with pytest.raises(WorkspaceError, match="exists already"):
        open_workspace()


def test_fix_gives_a_diff_and_leaves_the_checkout_alone(workspace, source):
    before = snapshot(source)
    fix(workspace)

    results = workspace.run_tests()
    diff = workspace.diff()

    assert results.passed
    assert (results.tests, results.failures) == (2, 0)
    assert results.regression_tests == [NEW_TEST]
    assert "-    return sum(prices) + 1\n+    return sum(prices)\n" in diff
    assert f"+++ b/{NEW_TEST}" in diff
    assert snapshot(source) == before
    # The patch is complete: it turns the original into the fix.
    (source.parent / "fix.patch").write_text(diff, encoding="utf-8", newline="\n")
    git(source, "apply", "../fix.patch")
    assert (source / CODE).read_text(encoding="utf-8") == FIXED
    assert (source / NEW_TEST).read_text(encoding="utf-8") == REGRESSION_TEST


OUTSIDE = [
    "../shop/backend/src/orders.py",
    "backend/../../outside.py",
    "/etc/passwd.py",
    "C:/Windows/evil.py",
    "..\\outside.py",
    ".git/hooks/evil.py",
    "backend/.venv/evil.py",
    ".github/evil.py",
    "GIT~1/evil.py",
    "backend/src/orders.py:stream.py",
    "backend/src./orders.py",
    "",
]


def test_paths_outside_the_code_are_refused(workspace):
    for path in OUTSIDE:
        with pytest.raises(PermissionError):
            workspace.write_file(path, "x = 1\n")
        with pytest.raises(PermissionError):
            workspace.read_file(path)


def test_links_out_of_the_workspace_are_refused(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, workspace.root / "link", target_is_directory=True)
    except OSError:
        pytest.skip("no right to create symbolic links")

    with pytest.raises(PermissionError, match="Outside the workspace"):
        workspace.write_file("link/evil.py", "x = 1\n")

    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("path", ["backend/pyproject.toml", "README.md", "ci.yml"])
def test_only_python_files_can_be_written(workspace, path):
    with pytest.raises(PermissionError, match="Only Python"):
        workspace.write_file(path, "x = 1\n")


@pytest.mark.parametrize("path", [EXISTING_TEST, "backend/tests/conftest.py"])
def test_existing_tests_cannot_be_changed(workspace, path):
    original = workspace.read_file(path)

    with pytest.raises(PermissionError, match="existing test file"):
        workspace.write_file(path, "x = 1\n")

    assert workspace.read_file(path) == original


def test_letter_case_does_not_get_around_the_test_rule(workspace):
    """On Windows and macOS both names are the same file."""
    path = EXISTING_TEST.replace("test_orders", "TEST_Orders")
    if not (workspace.root / path).exists():
        pytest.skip("case-sensitive file system")

    with pytest.raises(PermissionError, match="existing test file"):
        workspace.write_file(path, "x = 1\n")


def test_new_test_support_files_are_refused(workspace):
    with pytest.raises(PermissionError, match="test_"):
        workspace.write_file("backend/tests/unit/conftest.py", "x = 1\n")


def test_new_tests_can_be_rewritten(workspace):
    workspace.write_file(NEW_TEST, "x = 1\n")
    workspace.write_file(NEW_TEST, REGRESSION_TEST)

    assert workspace.read_file(NEW_TEST) == REGRESSION_TEST


def test_number_of_changed_files_is_limited(open_workspace):
    workspace = open_workspace(max_files=2)
    fix(workspace)

    with pytest.raises(PermissionError, match="At most 2"):
        workspace.write_file("backend/src/third.py", "x = 1\n")
    workspace.write_file(CODE, FIXED)


def test_a_file_must_be_read_before_it_is_replaced(workspace):
    with pytest.raises(PermissionError, match="read_file"):
        workspace.write_file(CODE, FIXED)


def test_invalid_python_is_not_written(workspace):
    workspace.read_file(CODE)

    with pytest.raises(ValueError, match="invalid Python"):
        workspace.write_file(CODE, "def total(:\n")

    assert workspace.read_file(CODE) == BROKEN


def test_windows_line_endings_are_kept(source, open_workspace):
    (source / CODE).write_text(BROKEN, encoding="utf-8", newline="\r\n")
    git(source, "add", CODE)
    git(
        source,
        *("-c", "user.name=Test", "-c", "user.email=test@example.com"),
        *("commit", "--quiet", "-m", "CRLF"),
    )
    workspace = open_workspace()
    workspace.read_file(CODE)

    workspace.write_file(CODE, FIXED)

    changed = [
        line
        for line in workspace.diff().split("\n")
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    assert changed == [
        "-    return sum(prices) + 1\r",
        "+    return sum(prices)\r",
    ]


def test_dropped_blank_lines_are_restored():
    original = (
        "import a\n\n\ndef f():\n    x = 1\n\n    save(x)\n\n\ndef g():\n    return 2\n"
    )
    rewritten = (
        "import a\n\ndef f():\n    x = 1\n    save(x)\n    return x\n"
        "def g():\n    return 2\n"
    )

    assert keep_blank_lines(original, rewritten) == original.replace(
        "save(x)\n", "save(x)\n    return x\n"
    )
    assert keep_blank_lines(original, original) == original


def test_blank_lines_around_new_code_are_kept():
    original = "def f():\n    return 1\n"
    extended = "import a\n\n\ndef f():\n    return 1\n\n\ndef g():\n    return 2\n"

    assert keep_blank_lines(original, extended) == extended


def test_symbol_source_is_the_current_one(workspace):
    workspace.read_file(CODE)
    workspace.write_file(CODE, "import math\n\n\n" + FIXED)

    symbol = workspace.read_symbol(CODE, "count")

    assert symbol["start_line"] == 8
    assert symbol["source"] == "def count(prices):\n    return len(prices)"
    with pytest.raises(LookupError):
        workspace.read_symbol(CODE, "missing")


def test_failing_suite(workspace):
    fix(workspace, REGRESSION_TEST.replace("== 5", "== 6"))

    results = workspace.run_tests()

    assert not results.passed
    assert results.failures == 1
    assert "assert 5 == 6" in results.output


def test_a_regression_test_that_does_not_run_does_not_count(workspace):
    fix(
        workspace,
        "import pytest\n\n\n@pytest.mark.skip\ndef test_total():\n    pass\n",
    )

    results = workspace.run_tests()

    assert results.exit_code == 0
    assert not results.passed
    assert "No test ran and passed" in results.problem


def test_a_regression_test_must_fail_without_the_fix(workspace):
    fix(
        workspace,
        "from orders import count\n\n\ndef test_total():\n    assert count([2]) == 1\n",
    )

    results = workspace.run_tests()

    assert results.exit_code == 0
    assert results.fails_without_fix is False
    assert not results.passed
    assert "no test fails without the fix" in results.problem
    # The fix is back.
    assert (workspace.root / CODE).read_text(encoding="utf-8") == FIXED

    workspace.write_file(NEW_TEST, REGRESSION_TEST)
    results = workspace.run_tests()
    assert results.passed, results.output
    assert results.fails_without_fix
    assert (workspace.root / CODE).read_text(encoding="utf-8") == FIXED


def test_a_failed_import_without_the_fix_proves_nothing(workspace):
    """A test of a new helper fails without the fix, whatever the defect is."""
    helper = "backend/src/helper.py"
    workspace.write_file(helper, "def add(prices):\n    return sum(prices)\n")
    fix(
        workspace,
        "from helper import add\n\n\ndef test_add():\n    assert add([2, 3]) == 5\n",
    )

    results = workspace.run_tests()

    assert results.fails_without_fix is False
    assert "import only names" in results.problem
    assert "ModuleNotFoundError" in results.output
    assert workspace.changed_files() == sorted([helper, CODE, NEW_TEST])


def test_hanging_tests_are_stopped(open_workspace):
    workspace = open_workspace(test_timeout=3)
    fix(workspace, "import time\n\n\ndef test_total():\n    time.sleep(120)\n")

    started = time.perf_counter()
    results = workspace.run_tests()

    assert time.perf_counter() - started < 30
    assert results.timed_out
    assert not results.passed


def test_tests_get_the_test_database_and_no_secrets(workspace, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://operational")
    fix(
        workspace,
        "import os\n\nfrom orders import total\n\n\ndef test_total():\n"
        "    assert total([2, 3]) == 5\n"
        "    assert 'SARVAM_API_KEY' not in os.environ\n"
        f"    assert os.environ['DATABASE_URL'] == {TEST_DATABASE_URL!r}\n",
    )

    results = workspace.run_tests()

    assert results.passed, results.output


def test_files_changed_by_the_tests_are_noticed(workspace):
    """Tests run with full rights, so the result is checked again."""
    fix(
        workspace,
        "from pathlib import Path\n\n\ndef test_total():\n"
        "    Path(__file__).with_name('conftest.py').write_text('x = 1')\n",
    )
    workspace.run_tests()

    with pytest.raises(PermissionError, match="conftest.py"):
        workspace.diff()


def test_uncommitted_changes_of_the_checkout(source):
    assert not has_uncommitted_changes(source, CODE)

    (source / CODE).write_text(FIXED, encoding="utf-8")

    assert has_uncommitted_changes(source, CODE)
    assert not has_uncommitted_changes(source, EXISTING_TEST)


def test_only_test_databases_are_accepted():
    check_test_database(TEST_DATABASE_URL)
    with pytest.raises(ValueError, match="test database"):
        check_test_database(
            "postgresql+psycopg://lab:pw@localhost:5434/incidentops_lab"
        )


def test_is_test_file():
    assert is_test_file("backend/tests/helpers.py")
    assert is_test_file("backend/src/test_orders.py")
    assert is_test_file("conftest.py")
    assert not is_test_file("backend/src/contest.py")
    assert not is_test_file(CODE)
