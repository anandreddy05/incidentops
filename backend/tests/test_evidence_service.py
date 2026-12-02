from types import SimpleNamespace

from incidentops_api.services import evidence_service


def test_search_source_code_returns_matching_line_and_path(
    tmp_path,
    monkeypatch,
):
    source_file = tmp_path / "src" / "app.py"
    source_file.parent.mkdir()
    source_file.write_text(
        "def handler():\n    request_id = 'abc'\n    return request_id\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        evidence_service,
        "get_settings",
        lambda: SimpleNamespace(evidence_repo_path=tmp_path),
    )

    results = evidence_service.search_source_code("request_id")

    assert len(results) == 2
    assert results[0] == {
        "file": "src/app.py",
        "line": 2,
        "snippet": "request_id = 'abc'",
    }
    assert results[1]["line"] == 3


def test_search_source_code_ignores_non_python_and_excluded_dirs(
    tmp_path,
    monkeypatch,
):
    source_file = tmp_path / "app.py"
    source_file.write_text("incident error\n", encoding="utf-8")

    ignored_dir = tmp_path / "__pycache__"
    ignored_dir.mkdir()
    ignored_file = ignored_dir / "cached.py"
    ignored_file.write_text("incident error\n", encoding="utf-8")

    markdown_file = tmp_path / "README.md"
    markdown_file.write_text("incident error\n", encoding="utf-8")

    monkeypatch.setattr(
        evidence_service,
        "get_settings",
        lambda: SimpleNamespace(evidence_repo_path=tmp_path),
    )

    results = evidence_service.search_source_code("incident error")

    assert len(results) == 1
    assert results[0]["file"] == "app.py"


def test_search_source_code_returns_empty_when_repo_not_configured(
    monkeypatch,
):
    monkeypatch.setattr(
        evidence_service,
        "get_settings",
        lambda: SimpleNamespace(evidence_repo_path=None),
    )

    assert evidence_service.search_source_code("request_id") == []


def test_search_source_code_respects_max_results(
    tmp_path,
    monkeypatch,
):
    source_file = tmp_path / "app.py"
    source_file.write_text(
        "error_one\nerror_two\nerror_three\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        evidence_service,
        "get_settings",
        lambda: SimpleNamespace(evidence_repo_path=tmp_path),
    )

    results = evidence_service.search_source_code("error", max_results=2)

    assert len(results) == 2
