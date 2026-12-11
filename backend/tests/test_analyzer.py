from incidentops_api.code_intelligence.analyzer import RepositoryAnalyzer


def create_file(root, relative_path, content="# test\n"):
    file_path = root / relative_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")


def test_analyzer_detects_source_root_and_builds_indexes(tmp_path):
    create_file(tmp_path, "src/app/__init__.py")
    create_file(
        tmp_path,
        "src/app/main.py",
        "def main():\n    return 42\n",
    )

    result = RepositoryAnalyzer().analyze(tmp_path)

    assert result.total_files == 2
    assert result.parsed_files == 2
    assert [root.path for root in result.project_structure.source_roots] == ["src"]
    assert result.module_index.find_by_name("app.main") is not None
    assert result.symbol_index is not None
    assert "main" in result.symbol_index.symbols


def test_analyzer_supports_multiple_source_roots(tmp_path):
    create_file(tmp_path, "backend/src/app/__init__.py")
    create_file(
        tmp_path,
        "backend/src/app/main.py",
        "def backend_main():\n    return True\n",
    )
    create_file(tmp_path, "worker/src/tasks/__init__.py")
    create_file(
        tmp_path,
        "worker/src/tasks/runner.py",
        "def run_task():\n    return True\n",
    )

    result = RepositoryAnalyzer().analyze(tmp_path)

    assert {root.path for root in result.project_structure.source_roots} == {
        "backend/src",
        "worker/src",
    }

    assert result.module_index.find_by_name("app.main") is not None
    assert result.module_index.find_by_name("tasks.runner") is not None


def test_analyzer_supports_manual_source_root_override(tmp_path):
    create_file(tmp_path, "custom/app/__init__.py")
    create_file(
        tmp_path,
        "custom/app/main.py",
        "def main():\n    return True\n",
    )

    result = RepositoryAnalyzer().analyze(
        tmp_path,
        source_root="custom",
    )

    assert [root.path for root in result.project_structure.source_roots] == ["custom"]
    assert result.module_index.find_by_name("app.main") is not None


def test_analyzer_rejects_external_manual_source_root(tmp_path):
    outside_root = tmp_path.parent / "outside_source"
    outside_root.mkdir(exist_ok=True)

    try:
        import pytest

        with pytest.raises(ValueError, match="inside the repository"):
            RepositoryAnalyzer().analyze(
                tmp_path,
                source_root=outside_root,
            )
    finally:
        outside_root.rmdir()


def test_analyzer_handles_empty_repository(tmp_path):
    result = RepositoryAnalyzer().analyze(tmp_path)

    assert result.total_files == 0
    assert result.parsed_files == 0
    assert result.project_structure.source_roots == []
    assert len(result.module_index.modules) == 0
    assert len(result.symbol_index.symbols) == 0
