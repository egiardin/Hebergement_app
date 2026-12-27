"""Tests — gestion des boîtes mail par organisation (Stalwart simulé).

On exerce **le service métier et ses routes** (console Pierre `/api/admin`,
« Gérer mon hôtel » `/api/hotel`) sur un dépôt en mémoire et un **provisionneur
Stalwart simulé** : aucune base PostgreSQL, aucun serveur JMAP externe.

Ce qui relève de l'atomicité réelle (deux créations concurrentes pour la dernière
place) et des accès directs Stalwart est vérifié séparément sur PostgreSQL réel
(`tests/test_migration_pg.py`) — voir la recette de livraison.
"""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app import access, deps
from app.main import app as fastapi_app
from app.security import create_access_token

FERNET_KEY = Fernet.generate_key()


class FakeProvisioner:
    """Provisionneur Stalwart simulé : enregistre les appels, peut échouer."""

    def __init__(self):
        self.created: dict[str, str] = {}
        self.suspended: list[str] = []
        self.reactivated: list[str] = []
        self.removed: list[str] = []
        self.fail = False

    async def ensure_account(self, address, password, *, description=None, reset_password=False):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self.created[address] = password
        return {"id": address}

    async def suspend_account(self, address):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self.suspended.append(address)
        return True

    async def reactivate_account(self, address, password):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self.reactivated.append(address)
        self.created[address] = password
        return True

    async def remove_account(self, address):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self.removed.append(address)
        return True


@pytest.fixture()
def provisioner():
    return FakeProvisioner()


@pytest.fixture()
def mail_client(client, provisioner):
    """Client HTTP dont le provisionnement Stalwart est simulé."""
    fastapi_app.dependency_overrides[deps.get_provisioner] = lambda: provisioner
    fastapi_app.dependency_overrides[deps.get_mail_cipher] = lambda: Fernet(FERNET_KEY)
    yield client


def _header(user, *, org_id=None, impersonating=False):
    return {
        "Authorization": (
            f"Bearer {create_access_token(user, org_id=org_id, impersonating=impersonating)}"
        )
    }


def _member(repo, user_id, org_id, *, org_role="member", permissions=()):
    org = repo.get_org(org_id) or {}
    user = {
        "id": user_id,
        "email": f"membre{user_id}@org{org_id}.localhost",
        "full_name": f"Membre {user_id}",
        "role": "client",
        "org_role": org_role,
        "status": "active",
        "session_epoch": 1,
        "org_id": org_id,
        "org_name": org.get("name"),
        "domain": org.get("domain"),
        "plan": org.get("plan"),
        "password_hash": "hash",
    }
    repo.add_user(user)
    repo.grants[user_id] = set()
    repo.user_permissions[user_id] = set(permissions)
    return user


def _set_quota(repo, org_id, quota):
    repo.orgs[org_id]["mailbox_quota"] = quota


# --- Console Pierre : lecture, quota ---------------------------------------

def test_admin_lists_mailboxes_with_usage(mail_client, admin_user):
    resp = mail_client.get("/api/admin/organizations/1/mailboxes", headers=_header(admin_user))
    assert resp.status_code == 200
    data = resp.json()
    assert data["organization"] == {"id": 1, "name": "Hôtel A", "domain": "hotel-a.localhost"}
    assert data["mailbox_domain"] == "hotel-a.localhost"
    assert [box["state"] for box in data["mailboxes"]] == ["active", "active", "active"]
    assert data["usage"] == {"used": 3, "quota": None}
    assert data["capacity"] == "platform"


def test_admin_sets_quota_only_if_platform_admin(mail_client, admin_user, client_user):
    resp = mail_client.put(
        "/api/admin/organizations/1/mailbox-quota",
        json={"quota": 5},
        headers=_header(admin_user),
    )
    assert resp.status_code == 200
    assert resp.json() == {"org_id": 1, "mailbox_quota": 5}

    forbidden = mail_client.put(
        "/api/admin/organizations/1/mailbox-quota",
        json={"quota": 9},
        headers=_header(client_user),
    )
    assert forbidden.status_code == 403


def test_admin_rejects_invalid_quota(mail_client, admin_user):
    resp = mail_client.put(
        "/api/admin/organizations/1/mailbox-quota",
        json={"quota": -1},
        headers=_header(admin_user),
    )
    assert resp.status_code == 422


# --- Console Pierre : création (jamais bornée, mais comptée) ----------------

def test_admin_creates_beyond_quota_and_counts(mail_client, admin_user, fake_repo, provisioner):
    _set_quota(fake_repo, 1, 1)  # usage (3) déjà au-dessus du quota
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news", "display_name": "Annonces"},
        headers=_header(admin_user),
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["address"] == "news@hotel-a.localhost"
    assert created["state"] == "active"
    assert provisioner.created["news@hotel-a.localhost"]
    # La boîte de Pierre **compte** dans l'usage de l'organisation.
    assert fake_repo.count_org_mailboxes(1) == 4


def test_admin_create_builds_address_from_org_domain(mail_client, admin_user):
    resp = mail_client.post(
        "/api/admin/organizations/2/mailboxes",
        json={"local_part": "Contact"},
        headers=_header(admin_user),
    )
    assert resp.status_code == 201
    assert resp.json()["address"] == "contact@resto-b.localhost"


def test_admin_create_rejects_domain_in_local_part(mail_client, admin_user):
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "x@autre.fr"},
        headers=_header(admin_user),
    )
    assert resp.status_code == 422


def test_create_does_not_grant_read_access(mail_client, admin_user, fake_repo):
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "compta"},
        headers=_header(admin_user),
    )
    created_id = resp.json()["id"]
    # Le créateur ne reçoit **aucun** rattachement automatique.
    assert all(created_id not in grants for grants in fake_repo.grants.values())


# --- « Gérer mon hôtel » : borné au quota ----------------------------------

def test_hotel_admin_blocked_when_quota_reached(mail_client, client_user, fake_repo):
    _set_quota(fake_repo, 1, 3)  # usage = 3
    resp = mail_client.post(
        "/api/hotel/mailboxes",
        json={"local_part": "news"},
        headers=_header(client_user),
    )
    assert resp.status_code == 409


def test_hotel_self_service_closed_until_quota_set(mail_client, client_user):
    resp = mail_client.post(
        "/api/hotel/mailboxes",
        json={"local_part": "news"},
        headers=_header(client_user),
    )
    assert resp.status_code == 409


def test_hotel_admin_creates_within_quota(mail_client, client_user, fake_repo):
    _set_quota(fake_repo, 1, 5)
    resp = mail_client.post(
        "/api/hotel/mailboxes",
        json={"local_part": "news"},
        headers=_header(client_user),
    )
    assert resp.status_code == 201
    assert resp.json()["address"] == "news@hotel-a.localhost"
    assert fake_repo.count_org_mailboxes(1) == 4


def test_hotel_scope_rejects_foreign_organization(mail_client, client_user):
    resp = mail_client.get(
        "/api/hotel/mailboxes", params={"org_id": 2}, headers=_header(client_user)
    )
    assert resp.status_code == 403


def test_member_without_right_is_forbidden(mail_client, fake_repo):
    member = _member(fake_repo, 50, 1, permissions=[access.MAIL_READ])
    resp = mail_client.get("/api/hotel/mailboxes", headers=_header(member))
    assert resp.status_code == 403


def test_assistance_session_keeps_quota_restriction(mail_client, admin_user, fake_repo):
    _set_quota(fake_repo, 1, 3)
    headers = _header(admin_user, org_id=1, impersonating=True)
    assert mail_client.get("/api/hotel/mailboxes", headers=headers).status_code == 200
    created = mail_client.post(
        "/api/hotel/mailboxes", json={"local_part": "news"}, headers=headers
    )
    # L'assistance reste bornée à l'hôtel : quota atteint ⇒ 409 (pas de dépassement).
    assert created.status_code == 409


# --- Suspension / réactivation ---------------------------------------------

def test_suspend_keeps_row_and_usage(mail_client, admin_user, fake_repo, provisioner):
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user)
    )
    assert resp.status_code == 200
    assert resp.json()["state"] == "suspended"
    assert provisioner.suspended == ["contact@hotel-a.localhost"]
    # La ligne est conservée : une boîte suspendue **occupe** une place.
    assert fake_repo.count_org_mailboxes(1) == 3
    assert fake_repo.get_mailbox(1)["state"] == "suspended"


def test_suspend_stalwart_failure_still_blocks(mail_client, admin_user, provisioner):
    provisioner.fail = True
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user)
    )
    assert resp.status_code == 200
    assert resp.json()["state"] == "suspended"


def test_reactivate_uses_a_fresh_password(mail_client, admin_user, fake_repo, provisioner):
    mail_client.post("/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user))
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user)
    )
    assert resp.status_code == 200
    assert resp.json()["state"] == "active"
    assert provisioner.reactivated == ["contact@hotel-a.localhost"]
    assert provisioner.created["contact@hotel-a.localhost"]


def test_reactivation_allowed_even_below_usage(mail_client, admin_user, fake_repo):
    mail_client.post("/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user))
    _set_quota(fake_repo, 1, 0)  # quota abaissé sous l'usage
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user)
    )
    assert resp.status_code == 200


def test_suspend_foreign_mailbox_is_not_found(mail_client, client_user):
    resp = mail_client.post(
        "/api/hotel/mailboxes/9/suspend", headers=_header(client_user)
    )
    assert resp.status_code == 404


# --- Suppression définitive -------------------------------------------------

def test_delete_requires_explicit_confirmation(mail_client, admin_user, fake_repo):
    refused = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/delete",
        json={"confirm": False},
        headers=_header(admin_user),
    )
    assert refused.status_code == 422
    assert fake_repo.count_org_mailboxes(1) == 3

    confirmed = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/delete",
        json={"confirm": True},
        headers=_header(admin_user),
    )
    assert confirmed.status_code == 200
    body = confirmed.json()
    assert body["state"] == "deleted"
    assert body["address"] == "contact@hotel-a.localhost"
    assert body["message_impact"]


def test_delete_frees_a_place(mail_client, client_user, fake_repo):
    mail_client.post(
        "/api/hotel/mailboxes/1/delete", json={"confirm": True}, headers=_header(client_user)
    )
    assert fake_repo.count_org_mailboxes(1) == 2


# --- Échec / reprise du provisionnement Stalwart ---------------------------

def test_create_failure_keeps_a_resumable_placeholder(mail_client, admin_user, fake_repo, provisioner):
    provisioner.fail = True
    failed = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    assert failed.status_code == 502
    # La place reste **réservée** et l'état est **explicite**.
    placeholder = fake_repo.get_mailbox_by_address("news@hotel-a.localhost")
    assert placeholder["state"] == "failed"
    assert fake_repo.count_org_mailboxes(1) == 4

    provisioner.fail = False
    retried = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    assert retried.status_code == 201
    # Une relance **ne duplique pas** la boîte ni ne libère la place.
    assert retried.json()["id"] == placeholder["id"]
    assert fake_repo.count_org_mailboxes(1) == 4


def test_delete_stalwart_failure_keeps_the_place(mail_client, admin_user, fake_repo, provisioner):
    provisioner.fail = True
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/delete",
        json={"confirm": True},
        headers=_header(admin_user),
    )
    assert resp.status_code == 502
    # La suppression a échoué : la boîte et sa place sont **conservées**.
    assert fake_repo.count_org_mailboxes(1) == 3


# --- Journal d'audit --------------------------------------------------------

def test_actions_are_journalised(mail_client, admin_user, fake_repo):
    mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    actions = {event["action"] for event in fake_repo.access_events}
    assert "mailbox_created" in actions
    assert "mailbox_reserved" in actions

    mail_client.post("/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user))
    mail_client.post("/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user))
    mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/delete",
        json={"confirm": True},
        headers=_header(admin_user),
    )
    actions = {event["action"] for event in fake_repo.access_events}
    assert {"mailbox_suspended", "mailbox_reactivated", "mailbox_deleted"} <= actions
