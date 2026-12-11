from incidentops_api.code_intelligence.parser import (
    ImportedSymbol,
    PythonParser,
)


def test_extracts_functions_and_parameters():
    source = b"""
def create_order(order_id, customer_id):
    return order_id
"""
    result = PythonParser().parse_source(source, "orders.py")

    assert len(result.entities) == 1

    function = result.entities[0]
    assert function.name == "create_order"
    assert function.entity_type == "function"
    assert function.parameters == ["order_id", "customer_id"]


def test_extracts_classes_and_methods():
    source = b"""
class OrderService:
    def calculate_total(self, items):
        return sum(items)
"""
    result = PythonParser().parse_source(source, "orders.py")

    assert len(result.entities) == 2

    cls, method = result.entities

    assert cls.name == "OrderService"
    assert cls.entity_type == "class"

    assert method.name == "calculate_total"
    assert method.entity_type == "method"
    assert method.parent == "OrderService"


def test_extracts_async_functions():
    source = b"""
async def fetch_order(order_id):
    return order_id
"""
    result = PythonParser().parse_source(source)

    function = result.entities[0]

    assert function.name == "fetch_order"
    assert function.is_async is True


def test_extracts_imports():
    source = b"""
import os
from fastapi import FastAPI
"""
    result = PythonParser().parse_source(source)

    assert len(result.imports) == 2

    # import os
    assert result.imports[0].imported_names == [ImportedSymbol(name="os")]

    # from fastapi import FastAPI
    assert result.imports[1].module == "fastapi"
    assert result.imports[1].imported_names == [ImportedSymbol(name="FastAPI")]


def test_preserves_source_locations():
    source = b"""
def first():
    pass


def second():
    pass
"""
    result = PythonParser().parse_source(source, "sample.py")

    first, second = result.entities

    assert first.start_line == 2
    assert second.start_line == 6


def test_detects_syntax_errors():
    source = b"""
def broken(
    return 42
"""
    result = PythonParser().parse_source(source)

    assert result.has_errors is True


def test_preserves_source_code():
    source = b"""
def hello():
    return "world"
"""
    result = PythonParser().parse_source(source)

    assert 'return "world"' in result.entities[0].source_code


def test_extracts_function_calls():
    source = b"""
def create_order(order):
    validate_order(order)
    save_order(order)


def validate_order(order):
    check_inventory(order)
"""

    result = PythonParser().parse_source(source)

    calls = {(call.caller, call.callee) for call in result.calls}

    assert ("create_order", "validate_order") in calls
    assert ("create_order", "save_order") in calls
    assert ("validate_order", "check_inventory") in calls


def test_extracts_nested_function_calls():
    source = b"""
def create_order():
    def validate_order():
        check_inventory()

    validate_order()
"""

    result = PythonParser().parse_source(source)

    calls = {(call.caller, call.callee) for call in result.calls}

    assert ("create_order", "validate_order") in calls
    assert (
        "create_order.validate_order",
        "check_inventory",
    ) in calls


def test_extracts_method_calls():
    source = b"""
class OrderService:
    def create_order(self):
        self.validate_order()

    def validate_order(self):
        pass
"""

    result = PythonParser().parse_source(source)

    calls = {(call.caller, call.callee) for call in result.calls}

    assert (
        "OrderService.create_order",
        "self.validate_order",
    ) in calls


def test_extracts_import_aliases():
    source = b"""
from validators import validate_order as validate
import pandas as pd
"""
    result = PythonParser().parse_source(source)

    assert len(result.imports) == 2

    from_import = result.imports[0]
    assert from_import.module == "validators"
    assert from_import.imported_names == [
        ImportedSymbol(
            name="validate_order",
            alias="validate",
        )
    ]

    regular_import = result.imports[1]
    assert regular_import.imported_names == [
        ImportedSymbol(
            name="pandas",
            alias="pd",
        )
    ]


def test_extracts_relative_imports():
    source = b"""
from .validators import validate_order
from ..services.orders import create_order
"""
    result = PythonParser().parse_source(source)

    assert len(result.imports) == 2

    first = result.imports[0]
    assert first.module == ".validators"
    assert first.is_relative is True
    assert first.imported_names == [ImportedSymbol(name="validate_order")]

    second = result.imports[1]
    assert second.module == "..services.orders"
    assert second.is_relative is True
    assert second.imported_names == [ImportedSymbol(name="create_order")]


def test_extracts_wildcard_imports():
    source = b"""
from validators import *
"""
    result = PythonParser().parse_source(source)

    assert len(result.imports) == 1

    imported = result.imports[0]
    assert imported.module == "validators"
    assert imported.imported_names == [ImportedSymbol(name="*")]


def test_extracts_nested_class_inside_function():
    source = b"""
def outer():
    class Inner:
        def process(self):
            pass
"""

    result = PythonParser().parse_source(source, "example.py")

    inner = next(entity for entity in result.entities if entity.name == "Inner")
    process = next(entity for entity in result.entities if entity.name == "process")

    assert inner.parent == "outer"
    assert process.parent == "Inner"


def test_extracts_nested_function_hierarchy():
    source = b"""
def outer():
    def inner():
        def process():
            pass
"""

    result = PythonParser().parse_source(source, "example.py")

    process = next(entity for entity in result.entities if entity.name == "process")

    assert process.parent == "outer.inner"


def test_extracts_decorator_calls():
    source = b"""
@register_route(load_config())
def handler():
    pass
"""

    result = PythonParser().parse_source(source, "example.py")

    callees = {call.callee for call in result.calls}

    assert "register_route" in callees
    assert "load_config" in callees


def test_extracts_calls_in_default_arguments():
    source = b"""
def create_order(config=load_config()):
    pass
"""

    result = PythonParser().parse_source(source, "example.py")

    assert any(call.callee == "load_config" for call in result.calls)
