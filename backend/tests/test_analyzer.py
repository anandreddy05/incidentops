from pathlib import Path

import pytest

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


# ---------------------------------------------------------------------------
# Cross-file resolution on a multi-file fixture repository (tests/fixtures).
# ---------------------------------------------------------------------------

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


@pytest.fixture(scope="module")
def sample_analysis():
    return RepositoryAnalyzer().analyze(SAMPLE_REPO)


def find_call(analysis, file_path, caller, callee):
    matches = [
        call
        for call in analysis.symbol_index.resolved_calls
        if call.file_path == file_path
        and call.caller == caller
        and call.callee == callee
    ]
    assert len(matches) == 1, (file_path, caller, callee, matches)
    return matches[0]


def test_all_paths_are_repository_relative_posix(sample_analysis):
    index = sample_analysis.symbol_index
    paths = {
        symbol.file_path for symbols in index.symbols.values() for symbol in symbols
    }
    paths |= {call.file_path for call in index.resolved_calls}
    paths |= {
        binding.target_file
        for bindings in index.import_bindings_by_file.values()
        for binding in bindings
    }
    paths |= {result.file_path for result in sample_analysis.parse_results}

    assert "src/shop/api/orders.py" in paths
    for path in paths:
        assert not Path(path).is_absolute(), path
        assert "\\" not in path, path
        assert (SAMPLE_REPO / path).is_file(), path


def test_symbols_have_canonical_module_qualified_ids(sample_analysis):
    index = sample_analysis.symbol_index

    create = index.find_by_id("shop.services.order_service:OrderService.create")
    assert create is not None
    assert create.module == "shop.services.order_service"
    assert create.file_path == "src/shop/services/order_service.py"
    assert create.entity_type == "method"

    assert index.find_by_id("shop.core.config:get_settings") is not None

    # Files outside every source root fall back to their path.
    test = index.find_by_id("tests/test_orders.py:test_create_order")
    assert test is not None
    assert test.module is None


@pytest.mark.parametrize(
    ("file_path", "caller", "callee", "expected_id"),
    [
        # `import a.b.c` then `a.b.c.f()`
        (
            "src/shop/main.py",
            "create_app",
            "shop.core.config.get_settings",
            "shop.core.config:get_settings",
        ),
        # `from pkg import submodule` then `submodule.f()`
        (
            "src/shop/main.py",
            "create_app",
            "orders.register",
            "shop.api.orders:register",
        ),
        # `from . import submodule` (relative)
        (
            "src/shop/api/orders.py",
            "create_order_handler",
            "helpers.parse",
            "shop.api.helpers:parse",
        ),
        # `from ..core import config` (relative, two levels)
        (
            "src/shop/api/orders.py",
            "create_order_handler",
            "config.get_settings",
            "shop.core.config:get_settings",
        ),
        # `from ..x import Class` then `Class.method()`
        (
            "src/shop/api/orders.py",
            "create_order_handler",
            "OrderService.validate",
            "shop.services.order_service:OrderService.validate",
        ),
        # `from ..x import Class` then `Class()`
        (
            "src/shop/api/orders.py",
            "create_order_handler",
            "OrderService",
            "shop.services.order_service:OrderService",
        ),
        # `from ..x import f as alias` then `alias()`
        (
            "src/shop/api/orders.py",
            "create_order_handler",
            "place",
            "shop.services.order_service:place_order",
        ),
        # absolute `from a.b import f`
        (
            "src/shop/services/order_service.py",
            "persist",
            "get_settings",
            "shop.core.config:get_settings",
        ),
        # same file: `self.method()` and a module-level function
        (
            "src/shop/services/order_service.py",
            "OrderService.create",
            "self.validate",
            "shop.services.order_service:OrderService.validate",
        ),
        (
            "src/shop/services/order_service.py",
            "OrderService.create",
            "persist",
            "shop.services.order_service:persist",
        ),
        # from a file outside the source roots into the package
        (
            "tests/test_orders.py",
            "test_create_order",
            "create_order_handler",
            "shop.api.orders:create_order_handler",
        ),
    ],
)
def test_resolves_cross_file_and_same_file_calls(
    sample_analysis, file_path, caller, callee, expected_id
):
    call = find_call(sample_analysis, file_path, caller, callee)

    assert call.is_resolved, call
    assert call.resolved_symbol.id == expected_id
    assert call.unresolved_reason is None
    assert call.candidates == []


def test_resolved_calls_carry_the_caller_symbol(sample_analysis):
    call = find_call(
        sample_analysis, "src/shop/api/orders.py", "create_order_handler", "place"
    )

    assert call.caller_symbol.id == "shop.api.orders:create_order_handler"


@pytest.mark.parametrize(
    ("file_path", "caller", "callee", "reason", "candidate_ids"),
    [
        # stdlib module
        ("src/shop/api/orders.py", "create_order_handler", "json.dumps",
         "external_import", []),
        # builtin
        ("src/shop/api/helpers.py", "parse", "dict", "no_definition", []),
        # local variable of unknown type: same-named methods kept as hints
        ("src/shop/api/orders.py", "create_order_handler", "service.create",
         "unknown_receiver", ["shop.services.order_service:OrderService.create"]),
        # method not defined on the class (inherited or missing)
        ("src/shop/services/order_service.py", "OrderService.create",
         "self.audit", "no_definition", []),
        # two definitions in the same scope
        ("src/shop/api/helpers.py", "run_check", "check", "ambiguous",
         ["shop.api.helpers:check", "shop.api.helpers:check"]),
    ],
)  # fmt: skip
def test_unresolved_calls_keep_reason_and_candidates(
    sample_analysis, file_path, caller, callee, reason, candidate_ids
):
    call = find_call(sample_analysis, file_path, caller, callee)

    assert not call.is_resolved
    assert call.unresolved_reason == reason
    assert [symbol.id for symbol in call.candidates] == candidate_ids


def test_redefinition_is_reported_as_duplicate_id(sample_analysis):
    index = sample_analysis.symbol_index

    assert set(index.duplicate_ids) == {"shop.api.helpers:check"}
    assert index.find_by_id("shop.api.helpers:check") is None


def test_sample_repository_resolution_counts(sample_analysis):
    calls = sample_analysis.symbol_index.resolved_calls
    resolved = [call for call in calls if call.is_resolved]
    cross_file = [
        call for call in resolved if call.resolved_symbol.file_path != call.file_path
    ]

    assert len(cross_file) == 9
    assert all(
        call.unresolved_reason is not None for call in calls if not call.is_resolved
    )


def test_flat_repository_without_packages_still_gets_module_ids(tmp_path):
    create_file(tmp_path, "util.py", "def helper():\n    return 1\n")
    create_file(
        tmp_path,
        "main.py",
        "from util import helper\n\n\ndef main():\n    return helper()\n",
    )

    result = RepositoryAnalyzer().analyze(tmp_path)

    assert result.project_structure.source_roots == []
    assert result.module_index.find_by_name("util") is not None

    call = find_call(result, "main.py", "main", "helper")
    assert call.resolved_symbol.id == "util:helper"


def test_symbols_carry_tiered_reading_fields(sample_analysis):
    index = sample_analysis.symbol_index

    checkout = index.find_by_id("shop.api.routes:checkout")
    assert checkout is not None
    assert checkout.signature == "async def checkout(payload: dict) -> dict"
    assert checkout.docstring == (
        "Place an order from the cart.\n\nReturns the created order."
    )
    assert checkout.decorators == ('router.post("/checkout", status_code=201)',)
    assert [route.route for route in checkout.routes] == ["POST /orders/checkout"]
    assert len(checkout.source_hash) == 64

    list_orders = index.find_by_id("shop.api.routes:list_orders")
    assert [route.route for route in list_orders.routes] == ["GET /orders"]
    assert list_orders.docstring is None

    validate = index.find_by_id("shop.services.order_service:OrderService.validate")
    assert validate.decorators == ("staticmethod",)
    assert validate.routes == ()

    module_docstrings = {
        result.file_path: result.module_docstring
        for result in sample_analysis.parse_results
    }
    assert module_docstrings["src/shop/api/routes.py"] == "HTTP routes for orders."
    assert module_docstrings["src/shop/main.py"] is None
