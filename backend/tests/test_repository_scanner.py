
from pathlib import Path

import pytest

from incidentops_api.code_intelligence.repository import RepositoryScanner


def test_scanner_discovers_source_files(tmp_path: Path):
    (tmp_path / "main.py").write_text("print('hello')")
    (tmp_path / "README.md").write_text("# Project")

    files = RepositoryScanner(tmp_path).scan()

    assert len(files) == 1
    assert files[0].path == "main.py"
    assert files[0].extension == ".py"


def test_scanner_respects_gitignore(tmp_path: Path):
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    (tmp_path / "main.py").write_text("print('hello')")
    (tmp_path / "ignored.py").write_text("print('ignored')")

    files = RepositoryScanner(tmp_path).scan()

    assert [file.path for file in files] == ["main.py"]


def test_scanner_ignores_dependency_directories(tmp_path: Path):
    venv = tmp_path / ".venv"
    venv.mkdir()
    (venv / "package.py").write_text("print('dependency')")

    (tmp_path / "main.py").write_text("print('application')")

    files = RepositoryScanner(tmp_path).scan()

    assert [file.path for file in files] == ["main.py"]


def test_scanner_skips_large_files(tmp_path: Path):
    (tmp_path / "large.py").write_text("x" * 100)

    files = RepositoryScanner(
        tmp_path,
        max_file_size_bytes=50,
    ).scan()

    assert files == []


def test_scanner_rejects_missing_directory(tmp_path: Path):
    missing = tmp_path / "missing"

    with pytest.raises(NotADirectoryError):
        RepositoryScanner(missing)


def test_scanner_returns_sorted_paths(tmp_path: Path):
    (tmp_path / "zebra.py").write_text("")
    (tmp_path / "alpha.py").write_text("")

    files = RepositoryScanner(tmp_path).scan()

    assert [file.path for file in files] == [
        "alpha.py",
        "zebra.py",
    ]
