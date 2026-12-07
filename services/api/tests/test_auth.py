"""Tests — Section 1 : Auth & Contexte."""
from app.security import create_access_token


def _header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_login_success(client, client_user):
    resp = client.post(
        "/api/auth/login",
        json={"email": client_user["email"], "password": client_user["password"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["user"]["email"] == client_user["email"]
    assert body["user"]["domain"] == "hotel-a.localhost"
    assert body["user"]["plan"] == "heberge"
    assert "password_hash" not in body["user"]


def test_login_wrong_password(client, client_user):
    resp = client.post(
        "/api/auth/login",
        json={"email": client_user["email"], "password": "mauvais-mot-de-passe"},
    )
    assert resp.status_code == 401
    assert "detail" in resp.json()


def test_login_unknown_email(client):
    resp = client.post(
        "/api/auth/login",
        json={"email": "inconnu@nulle-part.fr", "password": "x"},
    )
    assert resp.status_code == 401


def test_me_requires_authentication(client):
    resp = client.get("/api/auth/me")
    assert resp.status_code == 401


def test_me_rejects_invalid_token(client):
    resp = client.get("/api/auth/me", headers=_header("pas.un.jwt"))
    assert resp.status_code == 401


def test_me_returns_user_not_impersonating(client, client_user):
    token = create_access_token(client_user)
    resp = client.get("/api/auth/me", headers=_header(token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == client_user["email"]
    assert body["org_name"] == "Hôtel A"
    assert body["impersonating"] is False
