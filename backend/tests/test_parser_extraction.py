"""Step 3: docstrings, signatures, decorators, source hashes and FastAPI
routes, extracted for tiered reading."""

import hashlib

from incidentops_api.code_intelligence.parser import PythonParser, RouteInfo


def parse(source: str):
    return PythonParser().parse_source(source.encode(), "app.py")


def entity(result, name):
    matches = [e for e in result.entities if e.name == name]
    assert len(matches) == 1, matches
    return matches[0]


# --- docstrings -------------------------------------------------------------


def test_extracts_module_class_and_function_docstrings():
    result = parse(
        '''"""Order module."""

class OrderService:
    """Creates orders.

        Indented detail.
    """

    def create(self):
        """Create one."""
        return 1


def helper():
    # a comment before the docstring is still allowed
    r"""Raw \\d docstring."""
'''
    )

    assert result.module_docstring == "Order module."
    assert entity(result, "OrderService").docstring == (
        "Creates orders.\n\nIndented detail."
    )
    assert entity(result, "create").docstring == "Create one."
    assert entity(result, "helper").docstring == "Raw \\d docstring."


def test_non_docstrings_are_ignored():
    result = parse(
        '''import os
"""Not a module docstring: not the first statement."""

def f_string():
    f"""{os.name}"""

def bytes_literal():
    b"""bytes"""

def later():
    x = 1
    """Not first."""

def empty():
    """"""
'''
    )

    assert result.module_docstring is None
    for name in ("f_string", "bytes_literal", "later", "empty"):
        assert entity(result, name).docstring is None, name


# --- signatures -------------------------------------------------------------


def test_builds_clean_function_signatures():
    result = parse(
        """
async def create(
    self,
    payload: OrderCreate,  # the request body
    /,
    *,
    retries: int = 3,
    **extra,
) -> Order | None:
    pass

def plain(a, *args):
    pass
"""
    )

    create = entity(result, "create")
    assert create.signature == (
        "async def create(self, payload: OrderCreate, /, *, retries: int = 3, "
        "**extra) -> Order | None"
    )
    assert create.return_annotation == "Order | None"

    plain = entity(result, "plain")
    assert plain.signature == "def plain(a, *args)"
    assert plain.return_annotation is None


def test_builds_class_signatures_with_bases():
    result = parse(
        """
class Plain:
    pass

class Order(Base, metaclass=Meta):
    pass
"""
    )

    assert entity(result, "Plain").signature == "class Plain"
    assert entity(result, "Order").signature == "class Order(Base, metaclass=Meta)"


# --- decorators and source hashes -------------------------------------------


def test_extracts_decorators_in_order():
    result = parse(
        """
class Service:
    @staticmethod
    @cache(
        maxsize=10,
    )
    def build():
        pass

    def undecorated(self):
        pass
"""
    )

    assert entity(result, "build").decorators == ["staticmethod", "cache(maxsize=10)"]
    assert entity(result, "undecorated").decorators == []


def test_source_hash_covers_the_decorated_definition():
    source = """
@retry
def work():
    return 1
"""
    work = entity(parse(source), "work")

    decorated = "@retry\ndef work():\n    return 1"
    assert work.source_hash == hashlib.sha256(decorated.encode()).hexdigest()

    # Stable across parses, changes when the body or a decorator changes.
    assert entity(parse(source), "work").source_hash == work.source_hash
    changed_body = parse(source.replace("return 1", "return 2"))
    assert entity(changed_body, "work").source_hash != work.source_hash
    changed_decorator = parse(source.replace("@retry", "@retry(3)"))
    assert entity(changed_decorator, "work").source_hash != work.source_hash


def test_source_hash_ignores_location():
    source = "def work():\n    return 1\n"
    moved = "\n\n\n" + source

    assert (
        entity(parse(source), "work").source_hash
        == entity(parse(moved), "work").source_hash
    )


# --- FastAPI routes ---------------------------------------------------------


def test_extracts_routes_with_same_file_router_prefix():
    result = parse(
        """
from fastapi import APIRouter, FastAPI

router = APIRouter(prefix="/orders", tags=["Orders"])
app = FastAPI()

@router.post(
    "/checkout",
    response_model=Order,
)
async def checkout():
    pass

@router.get("")
def list_orders():
    pass

@router.get(path="/{order_id}")
def get_order(order_id: int):
    pass

@app.get("/health")
@app.head("/health")
def health():
    pass

@router.api_route("/sync", methods=["post", "PUT"])
def sync():
    pass
"""
    )

    assert entity(result, "checkout").routes == [
        RouteInfo(method="POST", path="/orders/checkout", router="router")
    ]
    assert entity(result, "checkout").routes[0].route == "POST /orders/checkout"
    assert [r.route for r in entity(result, "list_orders").routes] == ["GET /orders"]
    assert [r.route for r in entity(result, "get_order").routes] == [
        "GET /orders/{order_id}"
    ]
    assert [r.route for r in entity(result, "health").routes] == [
        "GET /health",
        "HEAD /health",
    ]
    assert [r.route for r in entity(result, "sync").routes] == [
        "POST /orders/sync",
        "PUT /orders/sync",
    ]


def test_routes_are_not_guessed():
    result = parse(
        """
from fastapi import APIRouter
from .other import imported_router

PREFIX = "/dyn"
dynamic = APIRouter(prefix=PREFIX)
router = APIRouter()
cache = object()

@imported_router.get("/x")
def unknown_receiver():
    pass

@dynamic.get("/x")
def dynamic_prefix():
    pass

@router.get(f"/{PREFIX}")
def dynamic_path():
    pass

@cache.get("/x")
def not_a_router():
    pass

@router.middleware("http")
def not_a_route_method():
    pass

class Views:
    @router.get("/x")
    def method(self):
        pass
"""
    )

    for name in (
        "unknown_receiver",
        "dynamic_prefix",
        "dynamic_path",
        "not_a_router",
        "not_a_route_method",
        "method",
    ):
        assert entity(result, name).routes == [], name

    # The decorator text is kept even when no route is recorded.
    assert entity(result, "unknown_receiver").decorators == [
        'imported_router.get("/x")'
    ]
