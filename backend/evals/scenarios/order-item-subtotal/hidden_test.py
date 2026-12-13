"""Hidden check of the fix: the subtotal of an order item, wherever it is shown."""

from decimal import Decimal


def customer(client, email="hidden@example.com"):
    """Headers of a newly registered customer."""
    account = {"email": email, "password": "HiddenPassword123!"}
    client.post("/api/v1/auth/register", json={**account, "full_name": "Hidden"})
    token = client.post("/api/v1/auth/login", json=account).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def product(client, admin, sku="HIDDEN-1", price="19.99", stock=10):
    response = client.post(
        "/api/v1/products",
        headers={"Authorization": f"Bearer {admin}"},
        json={
            "name": f"Product {sku}",
            "description": "For a hidden test",
            "sku": sku,
            "price": price,
            "stock_quantity": stock,
            "category": "Hidden",
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def add_to_cart(client, headers, product_id, quantity):
    response = client.post(
        "/api/v1/cart/items",
        headers=headers,
        json={"product_id": product_id, "quantity": quantity},
    )
    assert response.status_code == 200
    return response.json()


def test_subtotals_in_every_order_response(client, admin_token):
    product_id = product(client, admin_token())
    headers = customer(client)
    add_to_cart(client, headers, product_id, 3)

    placed = client.post("/api/v1/orders/checkout", headers=headers)
    assert placed.status_code == 200
    listed = client.get("/api/v1/orders", headers=headers)
    assert listed.status_code == 200
    single = client.get(f"/api/v1/orders/{placed.json()['id']}", headers=headers)
    assert single.status_code == 200

    for order in (placed.json(), *listed.json(), single.json()):
        (item,) = order["items"]
        assert Decimal(item["subtotal"]) == Decimal("59.97")
        assert Decimal(item["unit_price"]) == Decimal("19.99")
