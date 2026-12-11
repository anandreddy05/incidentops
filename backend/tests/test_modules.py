from pathlib import Path

from incidentops_api.code_intelligence.modules import ModuleIndexer


def create_file(root, relative_path):
    file_path = root / relative_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("# test\n", encoding="utf-8")


def test_indexes_python_module(tmp_path: Path):
    source_root = tmp_path / "src"

    module_file = source_root / "myapp" / "services" / "orders.py"
    module_file.parent.mkdir(parents=True)
    module_file.write_text("def create_order(): pass")

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=[module_file],
        source_root="src",
    )

    module = index.find_by_file("src/myapp/services/orders.py")

    assert module is not None
    assert module.name == "myapp.services.orders"
    assert module.is_package is False


def test_indexes_package_initializer(tmp_path: Path):
    source_root = tmp_path / "src"

    init_file = source_root / "myapp" / "__init__.py"
    init_file.parent.mkdir(parents=True)
    init_file.write_text("")

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=[init_file],
    )

    module = index.find_by_file("src/myapp/__init__.py")

    assert module is not None
    assert module.name == "src.myapp"
    assert module.is_package is True


def test_ignores_files_outside_repository(tmp_path: Path):
    repository = tmp_path / "repository"
    repository.mkdir()

    external_file = tmp_path / "external.py"
    external_file.write_text("")

    index = ModuleIndexer().build_index(
        repository_path=repository,
        source_files=[external_file],
    )

    assert index.modules == {}


def test_build_index_supports_multiple_source_roots(tmp_path):
    from incidentops_api.code_intelligence.modules import ModuleIndexer

    create_file(tmp_path, "backend/src/app/main.py")
    create_file(tmp_path, "worker/src/tasks/runner.py")

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=[
            "backend/src/app/main.py",
            "worker/src/tasks/runner.py",
        ],
        source_roots=["backend/src", "worker/src"],
    )

    assert index.find_by_name("app.main") is not None
    assert index.find_by_name("tasks.runner") is not None
    assert len(index.modules) == 2


def test_build_index_skips_files_matching_overlapping_roots(tmp_path):
    from incidentops_api.code_intelligence.modules import ModuleIndexer

    create_file(tmp_path, "src/app/main.py")

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=["src/app/main.py"],
        source_roots=[".", "src"],
    )

    assert len(index.modules) == 0


def test_build_index_rejects_source_root_outside_repository(tmp_path):
    from incidentops_api.code_intelligence.modules import ModuleIndexer

    outside_root = tmp_path.parent / "outside_source"
    outside_root.mkdir(exist_ok=True)

    try:
        import pytest

        with pytest.raises(ValueError, match="inside the repository"):
            ModuleIndexer().build_index(
                repository_path=tmp_path,
                source_files=[],
                source_roots=[outside_root],
            )
    finally:
        outside_root.rmdir()


def test_duplicate_module_names_are_preserved(tmp_path):
    create_file(tmp_path, "backend/src/app/main.py")
    create_file(tmp_path, "worker/src/app/main.py")

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=[
            "backend/src/app/main.py",
            "worker/src/app/main.py",
        ],
        source_roots=["backend/src", "worker/src"],
    )

    assert index.is_ambiguous("app.main")
    assert index.find_by_name("app.main") is None

    matches = index.find_all_by_name("app.main")

    assert len(matches) == 2
    assert {module.file_path for module in matches} == {
        "backend/src/app/main.py",
        "worker/src/app/main.py",
    }


def test_unique_module_name_lookup_still_works(tmp_path):
    create_file(tmp_path, "src/app/main.py")

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=["src/app/main.py"],
        source_root="src",
    )

    module = index.find_by_name("app.main")

    assert module is not None
    assert module.file_path == "src/app/main.py"
    assert not index.is_ambiguous("app.main")
    assert len(index.find_all_by_name("app.main")) == 1
