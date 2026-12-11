from pathlib import Path

from incidentops_api.code_intelligence.modules import ModuleIndexer
from incidentops_api.code_intelligence.parser import PythonParser
from incidentops_api.code_intelligence.symbols import SymbolResolver


def test_builds_symbol_index():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
def create_order(order):
    return order
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    symbols = index.find_by_name("create_order")

    assert len(symbols) == 1
    assert symbols[0].entity_type == "function"
    assert symbols[0].file_path == "orders.py"


def test_indexes_multiple_files():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    validate_order(order)
""",
        "orders.py",
    )

    validators = parser.parse_source(
        b"""
def validate_order(order):
    return True
""",
        "validators.py",
    )

    index = SymbolResolver().build_index([orders, validators])

    assert len(index.find_by_name("create_order")) == 1
    assert len(index.find_by_name("validate_order")) == 1


def test_resolves_cross_file_function_call():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    validate_order(order)
""",
        "orders.py",
    )

    validators = parser.parse_source(
        b"""
def validate_order(order):
    return True
""",
        "validators.py",
    )

    index = SymbolResolver().build_index([orders, validators])

    assert len(index.resolved_calls) == 1

    call = index.resolved_calls[0]

    assert call.is_resolved is False
    assert call.caller == "create_order"
    assert call.callee == "validate_order"
    assert call.resolved_symbol is None


def test_preserves_ambiguous_calls():
    parser = PythonParser()

    first = parser.parse_source(
        b"def validate_order(order):\n    pass",
        "first.py",
    )

    second = parser.parse_source(
        b"def validate_order(order):\n    pass",
        "second.py",
    )

    caller = parser.parse_source(
        b"def create_order(order):\n    validate_order(order)",
        "orders.py",
    )

    index = SymbolResolver().build_index([first, second, caller])

    call = index.resolved_calls[0]

    assert call.is_resolved is False
    assert call.resolved_symbol is None


def test_indexes_class_methods():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def create_order(self):
        pass
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    methods = index.find_by_name("create_order")

    assert len(methods) == 1
    assert methods[0].entity_type == "method"
    assert methods[0].qualified_name == "OrderService.create_order"


def test_resolves_imported_function_call():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    return order
""",
        "app/services/orders.py",
    )

    routes = parser.parse_source(
        b"""
from app.services.orders import create_order

def handler():
    create_order({})
""",
        "app/api/routes.py",
    )

    parse_results = [orders, routes]

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/api/routes.py"),
        ],
    )

    index = SymbolResolver().build_index(
        parse_results,
        module_index,
    )

    call = next(call for call in index.resolved_calls if call.callee == "create_order")

    assert call.is_resolved is True
    assert call.resolved_symbol.name == "create_order"
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_aliased_import_call():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    return order
""",
        "app/services/orders.py",
    )

    routes = parser.parse_source(
        b"""
from app.services.orders import create_order as create

def handler():
    create({})
""",
        "app/api/routes.py",
    )

    parse_results = [orders, routes]

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/api/routes.py"),
        ],
    )

    index = SymbolResolver().build_index(
        parse_results,
        module_index,
    )

    call = next(call for call in index.resolved_calls if call.callee == "create")

    assert call.is_resolved is True
    assert call.callee == "create"
    assert call.resolved_symbol.name == "create_order"
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_correct_function_when_names_are_duplicated():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    return order
""",
        "app/services/orders.py",
    )

    users = parser.parse_source(
        b"""
def create_order(user):
    return user
""",
        "app/services/users.py",
    )

    routes = parser.parse_source(
        b"""
from app.services.orders import create_order

def handler():
    create_order({})
""",
        "app/api/routes.py",
    )

    parse_results = [orders, users, routes]

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/services/users.py"),
            Path("app/api/routes.py"),
        ],
    )

    index = SymbolResolver().build_index(
        parse_results,
        module_index,
    )

    call = next(call for call in index.resolved_calls if call.callee == "create_order")

    assert call.is_resolved is True
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_relative_imported_function_call():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    return order
""",
        "app/services/orders.py",
    )

    routes = parser.parse_source(
        b"""
from ..services.orders import create_order

def handler():
    create_order({})
""",
        "app/api/routes.py",
    )

    parse_results = [orders, routes]

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/api/routes.py"),
        ],
    )

    index = SymbolResolver().build_index(
        parse_results,
        module_index,
    )

    call = next(call for call in index.resolved_calls if call.callee == "create_order")

    assert call.is_resolved is True
    assert call.resolved_symbol.name == "create_order"
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_module_qualified_function_call():
    parser = PythonParser()

    orders = parser.parse_source(
        b"""
def create_order(order):
    return order
""",
        "app/services/orders.py",
    )

    routes = parser.parse_source(
        b"""
import app.services.orders as orders

def handler():
    orders.create_order({})
""",
        "app/api/routes.py",
    )

    parse_results = [orders, routes]

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/api/routes.py"),
        ],
    )

    index = SymbolResolver().build_index(
        parse_results,
        module_index,
    )

    call = next(
        call for call in index.resolved_calls if call.callee == "orders.create_order"
    )

    assert call.is_resolved is True
    assert call.callee == "orders.create_order"
    assert call.resolved_symbol.name == "create_order"
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_unaliased_dotted_module_call():
    from incidentops_api.code_intelligence.modules import ModuleIndexer
    from incidentops_api.code_intelligence.parser import PythonParser

    parser = PythonParser()

    orders = parser.parse_source(
        b"def create_order(order):\n    return order\n",
        "app/services/orders.py",
    )

    routes = parser.parse_source(
        b"import app.services.orders\n\ndef handler():\n    app.services.orders.create_order({})\n",
        "app/api/routes.py",
    )

    module_index = ModuleIndexer().build_index(
        repository_path=".",
        source_files=[
            "app/services/orders.py",
            "app/api/routes.py",
        ],
    )

    index = SymbolResolver().build_index(
        [orders, routes],
        module_index,
    )

    call = next(
        call
        for call in index.resolved_calls
        if call.callee == "app.services.orders.create_order"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.name == "create_order"
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_same_file_function_call():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
def create_order(order):
    validate_order(order)

def validate_order(order):
    return True
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call for call in index.resolved_calls if call.callee == "validate_order"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.name == "validate_order"
    assert call.resolved_symbol.file_path == "orders.py"


def test_does_not_fallback_to_same_file_when_import_exists():
    parser = PythonParser()

    external = parser.parse_source(
        b"def create_order(order):\n    return order",
        "app/services/orders.py",
    )

    routes = parser.parse_source(
        b"""
from app.services.orders import create_order

def create_order(order):
    return order

def handler():
    create_order({})
""",
        "app/api/routes.py",
    )

    module_index = ModuleIndexer().build_index(
        repository_path=Path("."),
        source_files=[
            Path("app/services/orders.py"),
            Path("app/api/routes.py"),
        ],
    )

    index = SymbolResolver().build_index(
        [external, routes],
        module_index,
    )

    call = next(call for call in index.resolved_calls if call.callee == "create_order")

    assert call.is_resolved is True
    assert call.resolved_symbol.file_path == "app/services/orders.py"


def test_resolves_instance_method_call():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def create_order(self):
        self.validate_order()

    def validate_order(self):
        pass
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call for call in index.resolved_calls if call.callee == "self.validate_order"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.name == "validate_order"
    assert call.resolved_symbol.qualified_name == "OrderService.validate_order"
    assert call.resolved_symbol.file_path == "orders.py"


def test_does_not_resolve_instance_method_from_another_class():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def create_order(self):
        self.validate_order()

class PaymentService:
    def validate_order(self):
        pass
""",
        "services.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call for call in index.resolved_calls if call.callee == "self.validate_order"
    )

    assert call.is_resolved is False


def test_resolves_class_qualified_method_call():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def validate_order(self):
        pass

def handler():
    OrderService.validate_order()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call
        for call in index.resolved_calls
        if call.callee == "OrderService.validate_order"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == "OrderService.validate_order"


def test_does_not_resolve_ambiguous_class_qualified_method():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def validate_order(self):
        pass

class OrderService:
    def validate_order(self):
        pass

def handler():
    OrderService.validate_order()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call
        for call in index.resolved_calls
        if call.callee == "OrderService.validate_order"
    )

    assert call.is_resolved is False


def test_does_not_resolve_object_attribute_as_class_method():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def validate_order(self):
        pass

def handler():
    orders = get_order_service()
    orders.validate_order()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call for call in index.resolved_calls if call.callee == "orders.validate_order"
    )

    assert call.is_resolved is False


def test_resolves_method_in_nested_class():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    class Validator:
        def validate(self):
            pass

    def process(self):
        Validator.validate()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call for call in index.resolved_calls if call.callee == "Validator.validate"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == ("OrderService.Validator.validate")


def test_resolves_fully_qualified_nested_class_method():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    class Validator:
        def validate(self):
            pass

def handler():
    OrderService.Validator.validate()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call
        for call in index.resolved_calls
        if call.callee == "OrderService.Validator.validate"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == ("OrderService.Validator.validate")


def test_resolves_class_qualified_method_from_module_scope():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
class OrderService:
    def validate_order(self):
        pass

OrderService.validate_order()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(
        call
        for call in index.resolved_calls
        if call.callee == "OrderService.validate_order"
    )

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == ("OrderService.validate_order")


def test_resolves_function_call_in_same_scope():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
def handler():
    def process():
        pass

    process()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(call for call in index.resolved_calls if call.callee == "process")

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == "handler.process"


def test_does_not_resolve_function_from_unrelated_scope():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
def first():
    def process():
        pass

def second():
    process()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(call for call in index.resolved_calls if call.callee == "process")

    assert call.is_resolved is False


def test_resolves_module_level_function_call():
    parser = PythonParser()

    result = parser.parse_source(
        b"""
def process():
    pass

process()
""",
        "orders.py",
    )

    index = SymbolResolver().build_index([result])

    call = next(call for call in index.resolved_calls if call.callee == "process")

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == "process"


def test_resolves_function_from_enclosing_scope():
    source = """
def outer():
    def helper():
        return True

    def inner():
        helper()
"""

    result = PythonParser().parse_source(source.encode(), "scopes.py")
    index = SymbolResolver().build_index([result])

    call = next(call for call in index.resolved_calls if call.callee == "helper")

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == "outer.helper"


def test_does_not_resolve_function_from_unrelated_nested_scope():
    source = """
def first():
    def helper():
        return True

def second():
    helper()
"""

    result = PythonParser().parse_source(source.encode(), "scopes.py")
    index = SymbolResolver().build_index([result])

    call = next(call for call in index.resolved_calls if call.callee == "helper")

    assert call.is_resolved is False
    assert call.resolved_symbol is None


def test_resolves_nearest_function_when_name_is_shadowed():
    source = """
def process():
    return "module"

def outer():
    def process():
        return "local"

    def inner():
        process()
"""

    result = PythonParser().parse_source(source.encode(), "scopes.py")
    index = SymbolResolver().build_index([result])

    call = next(call for call in index.resolved_calls if call.callee == "process")

    assert call.is_resolved is True
    assert call.resolved_symbol.qualified_name == "outer.process"
