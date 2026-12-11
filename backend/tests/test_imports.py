from pathlib import Path

from incidentops_api.code_intelligence.imports import ImportResolver
from incidentops_api.code_intelligence.modules import ModuleIndexer
from incidentops_api.code_intelligence.parser import PythonParser
from incidentops_api.code_intelligence.symbols import ImportBinding


def test_resolves_direct_import():
    parser = PythonParser()

    source = parser.parse_source(
        b"from app.services.orders import create_order",
        "app/api/routes.py",
    )

    target_file = Path("app/services/orders.py")

    index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/api/routes.py"),
            target_file,
        ],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={"app/api/routes.py": source.imports},
        module_index=index,
    )

    assert bindings["app/api/routes.py"] == [
        ImportBinding(
            local_name="create_order",
            imported_name="create_order",
            module_name="app.services.orders",
            target_file="app/services/orders.py",
        )
    ]


def test_preserves_import_alias():
    parser = PythonParser()

    source = parser.parse_source(
        b"from app.services.orders import create_order as create",
        "app/api/routes.py",
    )

    index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/api/routes.py"),
            Path("app/services/orders.py"),
        ],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={"app/api/routes.py": source.imports},
        module_index=index,
    )

    binding = bindings["app/api/routes.py"][0]

    assert binding.local_name == "create"
    assert binding.imported_name == "create_order"


def test_ignores_external_imports():
    parser = PythonParser()

    source = parser.parse_source(
        b"from fastapi import FastAPI",
        "app/main.py",
    )

    index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={"app/main.py": source.imports},
        module_index=index,
    )

    assert bindings["app/main.py"] == []


def test_ignores_wildcard_imports():
    parser = PythonParser()

    source = parser.parse_source(
        b"from app.services.orders import *",
        "app/api/routes.py",
    )

    index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/api/routes.py"),
            Path("app/services/orders.py"),
        ],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={"app/api/routes.py": source.imports},
        module_index=index,
    )

    assert bindings["app/api/routes.py"] == []


def test_resolves_relative_module():
    result = ImportResolver.resolve_relative_module(
        current_module="incidentops_lab_api.api.routes.orders",
        relative_module="...services.order_service",
    )

    assert result == "incidentops_lab_api.services.order_service"


def test_resolves_single_dot_import():
    result = ImportResolver.resolve_relative_module(
        current_module="incidentops_lab_api.services.orders",
        relative_module=".validators",
    )

    assert result == "incidentops_lab_api.services.validators"


def test_resolves_parent_package_import():
    result = ImportResolver.resolve_relative_module(
        current_module="incidentops_lab_api.api.routes.orders",
        relative_module="..schemas.order",
    )

    assert result == "incidentops_lab_api.api.schemas.order"


def test_rejects_relative_import_beyond_package_root():
    result = ImportResolver.resolve_relative_module(
        current_module="incidentops_lab_api.api.routes.orders",
        relative_module=".....outside",
    )

    assert result is None


def test_build_bindings_resolves_relative_import():
    parser = PythonParser()

    importing_file = "app/api/routes/orders.py"
    target_file = Path("app/services/order_service.py")

    source = parser.parse_source(
        b"from ...services.order_service import create_order",
        importing_file,
    )

    index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path(importing_file),
            target_file,
        ],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={importing_file: source.imports},
        module_index=index,
    )

    assert bindings[importing_file] == [
        ImportBinding(
            local_name="create_order",
            imported_name="create_order",
            module_name="app.services.order_service",
            target_file="app/services/order_service.py",
        )
    ]


def test_resolves_aliased_module_import():
    from pathlib import Path

    from incidentops_api.code_intelligence.modules import ModuleIndexer
    from incidentops_api.code_intelligence.parser import PythonParser

    parser = PythonParser()

    source = parser.parse_source(
        b"import app.services.orders as orders",
        "app/api/routes.py",
    )

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/api/routes.py"),
        ],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={"app/api/routes.py": source.imports},
        module_index=module_index,
    )

    binding = bindings["app/api/routes.py"][0]

    assert binding.local_name == "orders"
    assert binding.imported_name == "app.services.orders"
    assert binding.module_name == "app.services.orders"
    assert binding.target_file == "app/services/orders.py"
    assert binding.is_module_import is True


def test_resolves_unaliased_dotted_module_import():
    from incidentops_api.code_intelligence.modules import (
        ModuleIndexer,
    )
    from incidentops_api.code_intelligence.parser import PythonParser

    source = b"""
import app.services.orders

def handler():
    app.services.orders.create_order({})
"""

    result = PythonParser().parse_source(
        source,
        "app/api/routes.py",
    )

    source_files = [
        "app/services/orders.py",
        "app/api/routes.py",
    ]

    module_index = ModuleIndexer().build_index(
        repository_path=".",
        source_files=source_files,
    )

    bindings = ImportResolver().build_bindings(
        {"app/api/routes.py": result.imports},
        module_index,
    )

    assert len(bindings["app/api/routes.py"]) == 1
    assert bindings["app/api/routes.py"][0].local_name == "app"
    assert bindings["app/api/routes.py"][0].target_file == "app/services/orders.py"


def test_resolves_relative_import_from_package_initializer():
    parser = PythonParser()

    source = parser.parse_source(
        b"from .services import orders",
        "app/__init__.py",
    )

    index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/__init__.py"),
            Path("app/services/__init__.py"),
        ],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={"app/__init__.py": source.imports},
        module_index=index,
    )

    assert bindings["app/__init__.py"][0].module_name == "app.services"
    assert bindings["app/__init__.py"][0].target_file == "app/services/__init__.py"


def test_ignores_ambiguous_module_import(tmp_path):
    parser = PythonParser()

    importing_file = "app/main.py"
    source = parser.parse_source(
        b"from services.orders import create_order",
        importing_file,
    )

    (tmp_path / "project_a").mkdir()
    (tmp_path / "project_b").mkdir()

    source_files = [
        "project_a/services/__init__.py",
        "project_a/services/orders.py",
        "project_b/services/__init__.py",
        "project_b/services/orders.py",
        importing_file,
    ]

    index = ModuleIndexer().build_index(
        repository_path=tmp_path,
        source_files=source_files,
        source_roots=["project_a", "project_b"],
    )

    bindings = ImportResolver().build_bindings(
        imports_by_file={importing_file: source.imports},
        module_index=index,
    )

    assert bindings[importing_file] == []
