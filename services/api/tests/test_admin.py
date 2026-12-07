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
