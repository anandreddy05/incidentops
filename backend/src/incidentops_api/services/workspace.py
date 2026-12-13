"""The coding agent's workspace: a separate clone of the target repository.

Everything the agent may do to files is decided here, in code:

- Only files inside the clone can be read or written.
- Only Python files can be written, so no build, CI or settings files, and at
  most ``max_files`` of them.
- Existing test files cannot be changed; new ``test_*.py`` files can be added.
- The only commands are fixed ones: ``git``, ``uv sync`` and ``pytest``.

The local checkout is only read. The clone shares no files with it and has no
remote, so nothing can be pushed from it by accident.

Running the tests executes code that the model wrote, with the rights of this
process. The commands get a minimal environment without IncidentOps' secrets,
but there is no operating-system sandbox.
"""

import ast
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

from sqlalchemy.engine import make_url

from incidentops_api.code_intelligence.parser import PythonParser
from incidentops_api.schemas.remediation import TestResults

# Directory of the target repository that holds pyproject.toml and the tests.
PROJECT_DIR = "backend"

GIT_TIMEOUT_SECONDS = 120
SETUP_TIMEOUT_SECONDS = 600
MAX_READ_CHARS = 40_000
MAX_WRITE_CHARS = 100_000
MAX_OUTPUT_CHARS = 6_000

# What git, uv and Python need to work. Everything else, such as API keys and
# the operational database's URL, is not passed on.
KEPT_VARIABLES = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "LANG",
    "LC_ALL",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)

# Left behind by uv and pytest, never part of a fix.
IGNORED = (".venv/", "__pycache__/", ".pytest_cache/", ".ruff_cache/")

# No hidden names (.git, .venv, .github), ``..``, drive letters, NTFS streams
# or short names.
_PATH_PART = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?")

# All workspaces share the one test database.
_TEST_LOCK = threading.Lock()


class WorkspaceError(RuntimeError):
    """The workspace cannot be set up or a command in it failed."""


def is_test_file(path: str) -> bool:
    """Whether a repository-relative path belongs to the tests."""
    posix = PurePosixPath(path.lower())
    return (
        any(part in ("test", "tests") for part in posix.parts[:-1])
        or posix.name == "conftest.py"
        or posix.name.startswith("test_")
        or posix.name.endswith("_test.py")
    )


def check_test_database(url: str) -> None:
    """Refuse a database that is not clearly for tests: the target's test suite
    deletes everything in it.

    Raises:
        ValueError: The database's name does not contain ``test``.
    """
    database = make_url(url).database or ""
    if "test" not in database.lower():
        raise ValueError(
            "LAB_TEST_DATABASE_URL must name a test database (with 'test' in its "
            f"name), because the tests delete its data; got {database!r}"
        )


def _environment(**extra: str) -> dict[str, str]:
    kept = {name: os.environ[name] for name in KEPT_VARIABLES if name in os.environ}
    return {**kept, **extra}


def _kill_tree(process: subprocess.Popen) -> None:
    """Kill a process and its children; pytest runs as a child of the venv's
    launcher on Windows.
    """
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _run(
    command: list[str], cwd: Path, timeout: float, env: dict[str, str]
) -> tuple[int | None, str]:
    """Exit code (``None`` after a timeout) and output of a command."""
    # A file, not a pipe: a surviving child would keep a pipe open forever.
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=sys.platform != "win32",
        )
        try:
            exit_code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            exit_code = None
        output.seek(0)
        text = output.read().decode("utf-8", errors="replace")
    return exit_code, text


def run_git(directory: Path, *args: str, **variables: str) -> str:
    """Output of a git command, run with the given extra environment variables.

    Raises:
        WorkspaceError: The command failed.
    """
    # No optional locks: ``git status`` would otherwise refresh the index of
    # the local checkout, which must not be written.
    exit_code, output = _run(
        ["git", "--no-optional-locks", "-c", "core.quotepath=off", *args],
        directory,
        GIT_TIMEOUT_SECONDS,
        _environment(GIT_TERMINAL_PROMPT="0", **variables),
    )
    if exit_code != 0:
        raise WorkspaceError(f"git {args[0]} failed: {output.strip()[-500:]}")
    return output


def _with_gaps(text: str) -> list[tuple[int, str]]:
    """The lines that are not blank, each with the number of blank lines before."""
    lines, gap = [], 0
    for line in text.splitlines():
        if line.strip():
            lines.append((gap, line.rstrip()))
            gap = 0
        else:
            gap += 1
    return lines


def keep_blank_lines(original: str, content: str) -> str:
    """``content`` with the blank lines of ``original`` around unchanged lines.

    Models tend to drop blank lines when they repeat a whole file, which buries
    a one-line fix in a diff of the whole file. Only blank lines and trailing
    spaces differ from ``content``.
    """
    old, new = _with_gaps(original), _with_gaps(content)
    blocks = SequenceMatcher(
        None, [line for _, line in old], [line for _, line in new], autojunk=False
    ).get_matching_blocks()
    gaps = [gap for gap, _ in new]
    for block in blocks:
        for offset in range(block.size):
            before = old[block.a + offset][0]
            position = block.b + offset
            # Next to a change the model may have added blank lines on purpose.
            gaps[position] = before if offset else max(before, gaps[position])
    return "".join(
        "\n" * gap + line + "\n" for gap, (_, line) in zip(gaps, new, strict=True)
    )


def has_uncommitted_changes(source: Path, file: str) -> bool:
    """Whether a file of the local checkout differs from its last commit."""
    return bool(run_git(source, "status", "--porcelain", "--", file).strip())


@dataclass(frozen=True)
class PytestRun:
    """One pytest run. ``exit_code`` is ``None`` after a timeout."""

    exit_code: int | None
    output: str
    outcomes: dict[tuple[str, str], set[str]]

    @property
    def passed(self) -> set[tuple[str, str]]:
        return {
            test
            for test, tags in self.outcomes.items()
            if not tags & {"failure", "error", "skipped"}
        }

    @property
    def failed(self) -> set[tuple[str, str]]:
        return {
            test for test, tags in self.outcomes.items() if tags & {"failure", "error"}
        }


class Workspace:
    """One clone, on its own branch. Open it with :meth:`create`, or with
    :meth:`reopen` to go on after a review.

    Blocking; call it through ``run_in_threadpool``.
    """

    def __init__(
        self,
        root: Path,
        *,
        test_database_url: str,
        max_files: int,
        test_timeout: float,
    ) -> None:
        self.root = root.resolve()
        self.max_files = max_files
        self.test_timeout = test_timeout
        self._test_database_url = test_database_url
        self.base_commit = run_git(self.root, "rev-parse", "HEAD").strip()
        self._base_files = set(
            filter(
                None,
                run_git(self.root, "ls-tree", "-r", "-z", "--name-only", "HEAD").split(
                    "\0"
                ),
            )
        )
        # Files read completely or written here, so safe to overwrite.
        self._known: set[str] = set()
        self._written: set[str] = set()

    @classmethod
    def create(
        cls,
        source: Path,
        root: Path,
        branch: str,
        *,
        test_database_url: str,
        max_files: int,
        test_timeout: float,
    ) -> "Workspace":
        """Clone the last commit of ``source`` into ``root``, on a new branch.

        Raises:
            ValueError: The test database is not a test database.
            WorkspaceError: Cloning failed or ``root`` exists.
        """
        check_test_database(test_database_url)
        if root.exists():
            raise WorkspaceError(f"The workspace exists already: {root}")
        root.parent.mkdir(parents=True, exist_ok=True)
        run_git(
            root.parent,
            *("clone", "--quiet", "--no-hardlinks"),
            # LF as in the commit, so the diff has no line-ending changes.
            *("-c", "core.autocrlf=false", str(source.resolve()), str(root)),
        )
        run_git(root, "remote", "remove", "origin")
        run_git(root, "checkout", "--quiet", "-b", branch)
        with (root / ".git" / "info" / "exclude").open("a", encoding="utf-8") as file:
            file.write("\n" + "\n".join(IGNORED) + "\n")
        return cls(
            root,
            test_database_url=test_database_url,
            max_files=max_files,
            test_timeout=test_timeout,
        )

    @classmethod
    def reopen(
        cls,
        root: Path,
        base_commit: str,
        reviewed_diff: str,
        *,
        test_database_url: str,
        max_files: int,
        test_timeout: float,
    ) -> "Workspace":
        """Open an existing workspace again, to revise the change in it.

        Raises:
            ValueError: The test database is not a test database.
            WorkspaceError: The workspace is gone, or it no longer holds exactly
                the change that was reviewed.
        """
        check_test_database(test_database_url)
        if not (root / ".git").is_dir():
            raise WorkspaceError(f"The workspace does not exist any more: {root}")
        workspace = cls(
            root,
            test_database_url=test_database_url,
            max_files=max_files,
            test_timeout=test_timeout,
        )
        # Safe to count as written: the comparison shows that these files are
        # what the guardrails let through before the review.
        workspace._written = workspace._git_status()
        # The agent wrote them completely, so it knows their content.
        workspace._known = set(workspace._written)
        if workspace.base_commit != base_commit or workspace.diff() != reviewed_diff:
            raise WorkspaceError("The workspace was changed since the review")
        return workspace

    def install(self) -> None:
        """Install the locked dependencies into the clone's own environment.

        Raises:
            WorkspaceError: uv is missing or the installation failed.
        """
        uv = shutil.which("uv")
        if uv is None:
            raise WorkspaceError("uv is not installed")
        exit_code, output = _run(
            [uv, "sync", "--frozen", "--quiet"],
            self.root / PROJECT_DIR,
            SETUP_TIMEOUT_SECONDS,
            _environment(),
        )
        if exit_code != 0:
            raise WorkspaceError(f"uv sync failed: {output.strip()[-1000:]}")

    @property
    def python(self) -> str:
        """The interpreter of the clone's own environment."""
        name = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        return str(self.root / PROJECT_DIR / ".venv" / name)

    # Files

    def _resolve(self, path: str) -> str:
        """The repository-relative POSIX path of ``path``, with links and, on
        Windows, letter case resolved.

        Raises:
            PermissionError: The path leaves the workspace or has a part that is
                not allowed.
        """
        relative = PurePosixPath(path.strip().replace("\\", "/"))
        if not relative.parts or not all(
            _PATH_PART.fullmatch(part) for part in relative.parts
        ):
            raise PermissionError(
                f"Not allowed: {path!r}. Use a path relative to the repository root, "
                "such as backend/src/package/module.py"
            )
        target = (self.root / relative).resolve()
        if not target.is_relative_to(self.root):
            raise PermissionError(f"Outside the workspace: {path!r}")
        return target.relative_to(self.root).as_posix()

    @property
    def test_files(self) -> list[str]:
        """The repository's own Python test files."""
        return sorted(
            path
            for path in self._base_files
            if path.endswith(".py") and is_test_file(path)
        )

    def read_file(self, path: str) -> str:
        """Content of one file of the repository, cut at ``MAX_READ_CHARS``.

        Raises:
            PermissionError: The path is not allowed.
            FileNotFoundError: The repository has no such file.
        """
        name = self._resolve(path)
        if name not in self._base_files | self._written:
            raise FileNotFoundError(f"The repository has no file {path!r}")
        content = (self.root / name).read_text(encoding="utf-8", errors="replace")
        if len(content) > MAX_READ_CHARS:
            return content[:MAX_READ_CHARS] + "\n[cut: the file is too long]"
        self._known.add(name)
        return content

    def read_symbol(self, file: str, qualified_name: str) -> dict[str, str | int]:
        """Source of a function or class as it is now in the workspace.

        Found by name, because edits move the line numbers of the graph.

        Raises:
            PermissionError: The path is not allowed.
            LookupError: The file or the symbol is not there.
        """
        name = self._resolve(file)
        if name not in self._base_files | self._written:
            raise LookupError(f"The workspace has no file {file!r}")
        parsed = PythonParser().parse_source((self.root / name).read_bytes(), name)
        matches = [
            entity
            for entity in parsed.entities
            if ".".join(filter(None, (entity.parent, entity.name))) == qualified_name
        ]
        if not matches:
            raise LookupError(f"{file} has no {qualified_name!r}")
        # Of several definitions the last one is in effect.
        symbol = matches[-1]
        return {
            "file": name,
            "start_line": symbol.start_line,
            "end_line": symbol.end_line,
            "source": symbol.source_code[:MAX_READ_CHARS],
        }

    def write_file(self, path: str, content: str) -> str:
        """Create or replace one Python file; returns its path. Blank lines of an
        existing file are kept, see :func:`keep_blank_lines`.

        Raises:
            PermissionError: A guardrail forbids it; see the module's docstring.
            ValueError: The content is too long or not valid Python.
        """
        name = self._resolve(path)
        if not name.endswith(".py"):
            raise PermissionError(f"Only Python files can be written, not {path!r}")
        exists = name in self._base_files
        if is_test_file(name):
            if exists:
                raise PermissionError(
                    f"{name} is an existing test file and cannot be changed. Put the "
                    "regression test in a new file"
                )
            if not PurePosixPath(name).name.startswith("test_"):
                raise PermissionError("New files in the tests must be named test_*.py")
        if exists and name not in self._known:
            raise PermissionError(
                f"Call read_file on {name} first: write_file replaces the whole file"
            )
        if len({*self._written, name}) > self.max_files:
            raise PermissionError(f"At most {self.max_files} files can be changed")
        if len(content) > MAX_WRITE_CHARS:
            raise ValueError("The content is too long")
        target = self.root / name
        if exists:
            base = run_git(self.root, "show", f"{self.base_commit}:{name}")
            content = keep_blank_lines(base, content)
        try:
            ast.parse(content)
        except SyntaxError as exc:
            raise ValueError(f"Not written, invalid Python: {exc}") from exc

        newline = "\r\n" if exists and b"\r\n" in target.read_bytes() else "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        text = content.replace("\r\n", "\n").rstrip("\n") + "\n"
        target.write_text(text, encoding="utf-8", newline=newline)
        self._written.add(name)
        self._known.add(name)
        return name

    # Result

    def _git_status(self) -> set[str]:
        """Files that differ from the checked out commit, new ones included."""
        status = run_git(
            self.root,
            *("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"),
        )
        return {entry[3:] for entry in status.split("\0") if entry}

    def changed_files(self) -> list[str]:
        """Files that differ from the base commit, according to git.

        Raises:
            PermissionError: Something other than ``write_file`` changed a file,
                for example a test that the model wrote.
        """
        changed = self._git_status()
        if unexpected := changed - self._written:
            raise PermissionError(
                "Files were changed without write_file: "
                + ", ".join(sorted(unexpected)[:10])
            )
        return sorted(changed)

    def diff(self) -> str:
        """The change as a patch against ``base_commit``, with new files.

        Stages the changed files; nothing is committed.

        Raises:
            PermissionError: See :meth:`changed_files`.
        """
        files = self.changed_files()
        if not files:
            return ""
        run_git(self.root, "add", "--", *files)
        return run_git(
            self.root,
            *("diff", "--cached", "--no-color", "--no-ext-diff", self.base_commit),
        )

    def run_tests(self) -> TestResults:
        """Run the repository's whole test suite and, if it passes, the new tests
        again without the fix: a regression test must fail there.

        One run at a time. The fix is put back before this returns.
        """
        changed = self.changed_files()
        new_tests = [name for name in changed if is_test_file(name)]
        fix = {
            name: (self.root / name).read_bytes()
            for name in changed
            if not is_test_file(name)
        }
        with _TEST_LOCK:
            started = time.perf_counter()
            suite = self.run_pytest()
            problem = self._suite_problem(suite, new_tests)
            output = suite.output
            fails_without_fix = None
            if problem is None:
                without = self._pytest_without(fix, new_tests)
                problem = self._regression_problem(suite, without, new_tests)
                fails_without_fix = problem is None
                if problem:
                    output = without.output
            duration_ms = round((time.perf_counter() - started) * 1000)
        return TestResults(
            passed=problem is None,
            timed_out=suite.exit_code is None,
            exit_code=suite.exit_code,
            tests=len(suite.outcomes),
            failures=sum("failure" in tags for tags in suite.outcomes.values()),
            errors=sum("error" in tags for tags in suite.outcomes.values()),
            skipped=sum("skipped" in tags for tags in suite.outcomes.values()),
            regression_tests=new_tests,
            fails_without_fix=fails_without_fix,
            problem=problem,
            output=output[-MAX_OUTPUT_CHARS:],
            duration_ms=duration_ms,
        )

    def run_pytest(self, files: Sequence[str] = ()) -> PytestRun:
        """Run the whole suite, or only the given repository-relative files."""
        with tempfile.TemporaryDirectory() as reports:
            report = Path(reports) / "junit.xml"
            exit_code, output = _run(
                [
                    self.python,
                    *("-m", "pytest", "-q", "--tb=short", "--color=no"),
                    *("-p", "no:cacheprovider", "-o", "junit_family=xunit1"),
                    f"--junitxml={report}",
                    *(str(self.root / name) for name in files),
                ],
                self.root / PROJECT_DIR,
                self.test_timeout,
                self._test_environment(),
            )
            # PostgreSQL text cannot store NUL characters.
            output = output.replace("\r\n", "\n").replace("\x00", "").strip()
            return PytestRun(exit_code, output, _read_report(report))

    def _pytest_without(self, fix: dict[str, bytes], tests: list[str]) -> PytestRun:
        """Run the new tests on the base commit's code, then put ``fix`` back."""
        try:
            for name in fix.keys() - self._base_files:
                (self.root / name).unlink(missing_ok=True)
            if known := sorted(fix.keys() & self._base_files):
                run_git(
                    self.root,
                    *("restore", f"--source={self.base_commit}", "--worktree"),
                    *("--", *known),
                )
            return self.run_pytest(tests)
        finally:
            for name, content in fix.items():
                (self.root / name).write_bytes(content)

    def _suite_problem(self, suite: PytestRun, new_tests: list[str]) -> str | None:
        if suite.exit_code is None:
            return f"The tests did not finish within {self.test_timeout:g} seconds"
        if suite.exit_code != 0:
            return "The test suite failed"
        if not new_tests:
            return "There is no regression test"
        passed = {file for file, _ in suite.passed}
        if not_run := [name for name in new_tests if name not in passed]:
            return f"No test ran and passed in {', '.join(not_run)}"
        return None

    def _regression_problem(
        self, suite: PytestRun, without: PytestRun, new_tests: list[str]
    ) -> str | None:
        if without.exit_code is None:
            return (
                "Without the fix, the regression test did not finish within "
                f"{self.test_timeout:g} seconds"
            )
        # The same test must pass with the fix and fail without it. A file that
        # cannot be imported without the fix has no such test: it would "fail"
        # for any new name it imports.
        proven = {file for file, _ in suite.passed & without.failed}
        if missing := [name for name in new_tests if name not in proven]:
            return (
                "The suite passes, but no test fails without the fix in "
                f"{', '.join(missing)}. A regression test must repeat the request or "
                "call that failed in the incident, and import only names that exist "
                "without the fix. The output is from the run without the fix"
            )
        return None

    def _test_environment(self) -> dict[str, str]:
        """Settings of the target application for its tests: the test database
        only, and no traces to its collector.
        """
        return _environment(
            DATABASE_URL=self._test_database_url,
            TEST_DATABASE_URL=self._test_database_url,
            JWT_SECRET_KEY="only-for-tests-in-an-incidentops-workspace",
            OTEL_SDK_DISABLED="true",
            PYTHONIOENCODING="utf-8",
            PYTHONUNBUFFERED="1",
            PYTHONDONTWRITEBYTECODE="1",
        )


def _read_report(report: Path) -> dict[tuple[str, str], set[str]]:
    """Outcome of every test in a JUnit report: its file (repository-relative)
    and name, with the tags ``failure``, ``error`` and ``skipped`` that apply.
    Empty without a readable report.
    """
    try:
        root = ElementTree.parse(report).getroot()
    except (OSError, ElementTree.ParseError):
        return {}
    return {
        (
            f"{PROJECT_DIR}/{case.get('file', '').replace(chr(92), '/')}",
            f"{case.get('classname')}::{case.get('name')}",
        ): {child.tag for child in case}
        for case in root.iter("testcase")
    }
