"""Hidden check of the fix: the product list, its pages and its total."""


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


def test_pages_and_total(client, admin_token):
    admin = admin_token()
    ids = {product(client, admin, f"HIDDEN-{number}") for number in range(3)}

    first = client.get("/api/v1/products", params={"limit": 2})
    rest = client.get("/api/v1/products", params={"skip": 2, "limit": 2})

    assert (first.status_code, rest.status_code) == (200, 200)
    assert (len(first.json()["items"]), len(rest.json()["items"])) == (2, 1)
    assert first.json()["total"] == rest.json()["total"] == 3
    assert {i["id"] for i in first.json()["items"] + rest.json()["items"]} == ids


def test_empty_list(client):
    response = client.get("/api/v1/products")

    assert response.status_code == 200
    assert (response.json()["items"], response.json()["total"]) == ([], 0)
