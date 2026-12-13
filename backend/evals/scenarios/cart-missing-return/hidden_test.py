"""Hidden check of the fix: a new customer can fill a cart, and keeps it."""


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


def test_first_item_of_a_new_customer(client, admin_token):
    product_id = product(client, admin_token())
    headers = customer(client)

    assert add_to_cart(client, headers, product_id, 2)["total_items"] == 2

    cart = client.get("/api/v1/cart", headers=headers).json()
    assert [item["quantity"] for item in cart["items"]] == [2]
    assert cart["total_price"] == "39.98"


def test_later_items_go_to_the_same_cart(client, admin_token):
    admin = admin_token()
    first, second = product(client, admin), product(client, admin, "HIDDEN-2")
    headers = customer(client)

    add_to_cart(client, headers, first, 1)
    assert add_to_cart(client, headers, second, 3)["total_items"] == 4


def test_customers_have_carts_of_their_own(client, admin_token):
    product_id = product(client, admin_token())
    one, other = customer(client), customer(client, "other@example.com")

    add_to_cart(client, one, product_id, 2)
    add_to_cart(client, other, product_id, 5)

    assert client.get("/api/v1/cart", headers=one).json()["total_items"] == 2
