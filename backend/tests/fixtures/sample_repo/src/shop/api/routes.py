"""HTTP routes for orders."""

from fastapi import APIRouter

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.post(
    "/checkout",
    status_code=201,
)
async def checkout(payload: dict) -> dict:
    """Place an order from the cart.

    Returns the created order.
    """
    return payload


@router.get("")
def list_orders() -> list[dict]:
    return []
