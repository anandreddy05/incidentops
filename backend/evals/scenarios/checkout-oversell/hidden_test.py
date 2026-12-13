"""Hidden check of the fix: nobody can order more than there is in stock."""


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


def set_stock(client, admin, product_id, stock):
    response = client.patch(
        f"/api/v1/products/{product_id}",
        headers={"Authorization": f"Bearer {admin}"},
        json={"stock_quantity": stock},
    )
    assert response.status_code == 200


def stock(client, product_id):
    return client.get(f"/api/v1/products/{product_id}").json()["stock_quantity"]


def test_too_little_stock_for_one_of_two_products(client, admin_token):
    admin = admin_token()
    enough, scarce = product(client, admin), product(client, admin, "HIDDEN-2")
    headers = customer(client)
    add_to_cart(client, headers, enough, 2)
    add_to_cart(client, headers, scarce, 4)
    set_stock(client, admin, scarce, 3)

    response = client.post("/api/v1/orders/checkout", headers=headers)

    assert response.status_code == 409
    assert (stock(client, enough), stock(client, scarce)) == (10, 3)
    assert client.get("/api/v1/cart", headers=headers).json()["total_items"] == 6
    assert client.get("/api/v1/orders", headers=headers).json() == []


def test_the_last_items_can_be_ordered(client, admin_token):
    admin = admin_token()
    product_id = product(client, admin)
    headers = customer(client)
    add_to_cart(client, headers, product_id, 4)
    set_stock(client, admin, product_id, 4)

    response = client.post("/api/v1/orders/checkout", headers=headers)

    assert response.status_code == 200
    assert stock(client, product_id) == 0
