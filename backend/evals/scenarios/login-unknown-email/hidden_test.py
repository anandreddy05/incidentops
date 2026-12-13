"""Hidden check of the fix: an unknown email is refused like a wrong password."""

ACCOUNT = {"email": "hidden@example.com", "password": "HiddenPassword123!"}


def login(client, **changes):
    return client.post("/api/v1/auth/login", json={**ACCOUNT, **changes})


def test_unknown_email_looks_like_a_wrong_password(client):
    client.post("/api/v1/auth/register", json={**ACCOUNT, "full_name": "Hidden"})

    unknown = login(client, email="nobody@example.com")
    wrong = login(client, password="WrongPassword123!")

    assert (unknown.status_code, wrong.status_code) == (401, 401)
    # Otherwise the answer tells who has an account.
    assert unknown.json() == wrong.json()


def test_known_email_still_works(client):
    client.post("/api/v1/auth/register", json={**ACCOUNT, "full_name": "Hidden"})

    assert login(client, email="Hidden@Example.com").status_code == 200
