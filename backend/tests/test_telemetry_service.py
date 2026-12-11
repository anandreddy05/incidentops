from pathlib import Path

import pytest

from incidentops_api.services.telemetry_service import (
    compute_fingerprint,
    normalize_event_attributes,
    normalize_path,
    normalize_stack_frames,
)

SERVICE_FILE = "backend/src/shop_api/services/orders.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "lab"
    (root / "backend/src/shop_api/services").mkdir(parents=True)
    (root / SERVICE_FILE).write_text("def checkout():\n    pass\n")
    (root / "backend/src/shop_api/main.py").write_text("")
    return root


def test_absolute_path_under_repo_root_becomes_relative(repo):
    absolute = str(repo / SERVICE_FILE)
    assert normalize_path(absolute, repo) == SERVICE_FILE


def test_windows_path_with_backslashes_and_other_case(repo):
    windows_path = str(repo / SERVICE_FILE).replace("/", "\\").upper()
    root_upper = Path(str(repo).upper())
    result = normalize_path(windows_path, root_upper)
    assert result is not None
    assert result.casefold() == SERVICE_FILE.casefold()
    assert "\\" not in result


def test_raw_windows_path_against_posix_style_setting():
    assert (
        normalize_path(
            r"D:\incidentops-lab\backend\src\app\x.py", Path("D:/incidentops-lab")
        )
        == "backend/src/app/x.py"
    )


def test_container_path_matched_by_suffix(repo):
    assert normalize_path("/app/backend/src/shop_api/services/orders.py", repo) == (
        SERVICE_FILE
    )
    # A different layout below the root is not guessed: the suffix must be a
    # path from the repository root.
    assert normalize_path("/srv/src/shop_api/services/orders.py", repo) is None


@pytest.mark.parametrize(
    "path",
    [
        "/usr/lib/python3.13/site-packages/starlette/routing.py",
        r"D:\lab\backend\.venv\Lib\site-packages\fastapi\routing.py",
        "/usr/lib/python3/dist-packages/x.py",
        "<frozen runpy>",
        "",
    ],
)
def test_library_frames_are_dropped(repo, path):
    assert normalize_path(path, repo) is None


def test_venv_inside_repo_is_dropped(repo):
    venv_file = repo / "backend/.venv/Lib/site-packages/fastapi/routing.py"
    venv_file.parent.mkdir(parents=True)
    venv_file.write_text("")
    assert normalize_path(str(venv_file), repo) is None


def test_stdlib_and_unknown_files_are_dropped(repo):
    assert normalize_path("C:/Python313/Lib/asyncio/tasks.py", repo) is None
    assert normalize_path("/somewhere/else/unknown.py", repo) is None


def test_traversal_is_rejected(repo):
    assert normalize_path("/x/../../etc/passwd", repo) is None


def test_no_repo_root_drops_everything():
    assert normalize_path("/app/src/x.py", None) is None


def test_normalize_stack_frames_keeps_order_and_skips_malformed(repo):
    raw = [
        {"file": "/venv/lib/site-packages/starlette/routing.py", "line": 5},
        {
            "file": str(repo / "backend/src/shop_api/main.py"),
            "line": 3,
            "function": "handler",
        },
        {"file": str(repo / SERVICE_FILE), "line": 2, "function": "checkout"},
        {"file": str(repo / SERVICE_FILE), "line": "2"},
        {"line": 4},
        "not a frame",
    ]
    assert normalize_stack_frames(raw, repo) == [
        {"file": "backend/src/shop_api/main.py", "line": 3, "function": "handler"},
        {"file": SERVICE_FILE, "line": 2, "function": "checkout"},
    ]


def test_normalize_stack_frames_ignores_non_list(repo):
    assert normalize_stack_frames({"file": "x"}, repo) == []


def test_normalize_event_attributes_keeps_raw_frames(repo):
    raw = [{"file": str(repo / SERVICE_FILE), "line": 2, "function": "checkout"}]
    attributes = {"status_code": 500, "stack_frames": raw}
    result = normalize_event_attributes(attributes, repo)
    assert result["stack_frames"] == raw
    assert result["normalized_stack_frames"] == [
        {"file": SERVICE_FILE, "line": 2, "function": "checkout"}
    ]
    assert "normalized_stack_frames" not in attributes


def test_normalize_event_attributes_without_frames_is_unchanged(repo):
    attributes = {"status_code": 500}
    assert normalize_event_attributes(attributes, repo) == {"status_code": 500}


def test_fingerprint_separates_exception_types():
    base = {"route": "/api/v1/orders/checkout"}
    value_error = compute_fingerprint(
        "lab", "dev", {**base, "exception_type": "ValueError"}
    )
    key_error = compute_fingerprint(
        "lab", "dev", {**base, "exception_type": "KeyError"}
    )
    assert value_error != key_error
    assert value_error == compute_fingerprint(
        "lab", "dev", {**base, "exception_type": "ValueError", "path": "/other"}
    )


def test_fingerprint_without_exception_type_is_unchanged():
    import hashlib

    expected = hashlib.sha256(b"lab|dev|/api/v1/orders").hexdigest()
    assert compute_fingerprint("lab", "dev", {"route": "/api/v1/orders"}) == expected
    assert (
        compute_fingerprint(
            "lab", "dev", {"route": "/api/v1/orders", "exception_type": ""}
        )
        == expected
    )


def test_fingerprint_falls_back_to_path_then_unknown():
    assert compute_fingerprint("lab", "dev", {"path": "/p"}) != compute_fingerprint(
        "lab", "dev", {}
    )
