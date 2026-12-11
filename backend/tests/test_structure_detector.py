from pathlib import Path

from incidentops_api.code_intelligence.structure_detector import (
    PythonProjectStructureDetector,
)


def create_file(root: Path, relative_path: str) -> None:
    file_path = root / relative_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("# test file\n", encoding="utf-8")


def detect(root: Path):
    source_files = [path.relative_to(root).as_posix() for path in root.rglob("*.py")]

    return PythonProjectStructureDetector().detect(root, source_files)


def test_detects_single_source_root_with_multiple_packages(tmp_path):
    create_file(tmp_path, "src/app/__init__.py")
    create_file(tmp_path, "src/app/main.py")
    create_file(tmp_path, "src/services/__init__.py")
    create_file(tmp_path, "src/services/orders.py")

    result = detect(tmp_path)

    assert [root.path for root in result.source_roots] == ["src"]
    assert len(result.packages) == 2
    assert len(result.modules) == 4


def test_nested_packages_do_not_become_separate_source_roots(tmp_path):
    create_file(tmp_path, "src/app/__init__.py")
    create_file(tmp_path, "src/app/main.py")
    create_file(tmp_path, "src/app/services/__init__.py")
    create_file(tmp_path, "src/app/services/orders.py")

    result = detect(tmp_path)

    assert [root.path for root in result.source_roots] == ["src"]
    assert len(result.modules) == 4


def test_detects_multiple_independent_source_roots(tmp_path):
    create_file(tmp_path, "backend/src/app/__init__.py")
    create_file(tmp_path, "backend/src/app/main.py")
    create_file(tmp_path, "worker/src/tasks/__init__.py")
    create_file(tmp_path, "worker/src/tasks/runner.py")

    result = detect(tmp_path)

    assert {root.path for root in result.source_roots} == {
        "backend/src",
        "worker/src",
    }
    assert len(result.modules) == 4
    assert any("Multiple possible" in warning for warning in result.warnings)


def test_standalone_files_are_reported_as_warnings(tmp_path):
    create_file(tmp_path, "src/app/__init__.py")
    create_file(tmp_path, "src/app/main.py")
    create_file(tmp_path, "scripts/check.py")

    result = detect(tmp_path)

    assert [root.path for root in result.source_roots] == ["src"]
    assert len(result.modules) == 2
    assert any("outside detected packages" in warning for warning in result.warnings)


def test_empty_repository_returns_empty_structure(tmp_path):
    result = PythonProjectStructureDetector().detect(tmp_path, [])

    assert result.source_roots == []
    assert result.packages == []
    assert result.modules == []
    assert any("No Python source roots" in warning for warning in result.warnings)


def test_rejects_files_outside_repository(tmp_path):
    outside_file = tmp_path.parent / "outside.py"
    outside_file.write_text("# outside\n", encoding="utf-8")

    try:
        result = PythonProjectStructureDetector().detect(
            tmp_path,
            [outside_file],
        )

        assert result.source_roots == []
        assert result.packages == []
        assert result.modules == []
    finally:
        outside_file.unlink(missing_ok=True)
