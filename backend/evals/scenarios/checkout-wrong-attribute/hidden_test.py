"""Hidden check of the fix: an order keeps the prices of its products."""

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


def test_checkout_of_two_products(client, admin_token):
    admin = admin_token()
    cheap = product(client, admin, "HIDDEN-1", "19.99")
    expensive = product(client, admin, "HIDDEN-2", "250.50")
    headers = customer(client)
    add_to_cart(client, headers, cheap, 3)
    add_to_cart(client, headers, expensive, 2)

    response = client.post("/api/v1/orders/checkout", headers=headers)

    assert response.status_code == 200
    order = response.json()
    prices = {item["product_id"]: item["unit_price"] for item in order["items"]}
    assert prices == {cheap: "19.99", expensive: "250.50"}
    assert Decimal(order["total_amount"]) == Decimal("560.97")
