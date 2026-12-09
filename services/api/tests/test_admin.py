"""Tests — Section 4 : Admin & Impersonation."""
from app.security import create_access_token


def _header(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def test_non_admin_forbidden(client, client_user):
    resp = client.get("/api/admin/organizations", headers=_header(client_user))
    assert resp.status_code == 403


def test_list_organizations_with_stats(client, admin_user):
    resp = client.get("/api/admin/organizations", headers=_header(admin_user))
    assert resp.status_code == 200
    orgs = resp.json()
    assert {org["id"] for org in orgs} == {1, 2}
    hotel = next(org for org in orgs if org["id"] == 1)
    assert hotel["mailbox_count"] == 3
    assert hotel["hits_7d"] == 30


def test_impersonate_unknown_org(client, admin_user):
    resp = client.post("/api/admin/impersonate/999", headers=_header(admin_user))
    assert resp.status_code == 404


def test_impersonate_scopes_token(client, admin_user):
    resp = client.post("/api/admin/impersonate/1", headers=_header(admin_user))
    assert resp.status_code == 200
    body = resp.json()
    assert body["impersonating"] is True
    assert body["org"]["domain"] == "hotel-a.localhost"

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    me_body = me.json()
    assert me_body["impersonating"] is True
    assert me_body["org_id"] == 1
    assert me_body["domain"] == "hotel-a.localhost"
    assert me_body["role"] == "admin"


# --- Droits d'accès par boîte (Lot 8) -------------------------------------


def test_organization_access_lists_users_and_mailboxes(client, admin_user):
    resp = client.get("/api/admin/organizations/1/access", headers=_header(admin_user))
    assert resp.status_code == 200
    body = resp.json()
    assert body["organization"]["domain"] == "hotel-a.localhost"
    assert [m["address"] for m in body["mailboxes"]] == [
        "contact@hotel-a.localhost",
        "reservations@hotel-a.localhost",
        "direction@hotel-a.localhost",
    ]
    assert body["users"][0]["email"] == "direction@hotel-a.localhost"
    assert body["users"][0]["mailbox_ids"] == []


def test_organization_access_unknown_org(client, admin_user):
    resp = client.get("/api/admin/organizations/999/access", headers=_header(admin_user))
    assert resp.status_code == 404


def test_create_user_with_grants(client, admin_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={
            "email": "reception@hotel-a.localhost",
            "password": "motdepasse",
            "full_name": "Réception Hôtel A",
            "mailbox_ids": [1],
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] == "reception@hotel-a.localhost"
    assert body["mailbox_ids"] == [1]

    access = client.get("/api/admin/organizations/1/access", headers=_header(admin_user)).json()
    created = next(u for u in access["users"] if u["email"] == "reception@hotel-a.localhost")
    assert created["mailbox_ids"] == [1]


def test_create_user_rejects_duplicate_email(client, admin_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={"email": "direction@hotel-a.localhost", "password": "motdepasse", "full_name": "Dup"},
    )
    assert resp.status_code == 409


def test_create_user_rejects_foreign_mailbox(client, admin_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={
            "email": "x@hotel-a.localhost",
            "password": "motdepasse",
            "full_name": "X",
            "mailbox_ids": [9],
        },
    )
    assert resp.status_code == 422


def test_create_user_requires_admin(client, client_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(client_user),
        json={"email": "y@hotel-a.localhost", "password": "motdepasse", "full_name": "Y"},
    )
    assert resp.status_code == 403


def test_set_user_mailboxes(client, admin_user):
    resp = client.put(
        "/api/admin/users/2/mailboxes",
        headers=_header(admin_user),
        json={"mailbox_ids": [1, 2]},
    )
    assert resp.status_code == 200
    assert resp.json()["mailbox_ids"] == [1, 2]


def test_set_user_mailboxes_rejects_foreign_mailbox(client, admin_user):
    resp = client.put(
        "/api/admin/users/2/mailboxes",
        headers=_header(admin_user),
        json={"mailbox_ids": [99]},
    )
    assert resp.status_code == 422


def test_set_user_mailboxes_unknown_user(client, admin_user):
    resp = client.put(
        "/api/admin/users/999/mailboxes",
        headers=_header(admin_user),
        json={"mailbox_ids": []},
    )
    assert resp.status_code == 404
