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
from app.services.stalwart_admin import AccountConflict

FERNET_KEY = Fernet.generate_key()


class FakeProvisioner:
    """Provisionneur Stalwart simulé : enregistre les appels, peut échouer.

    Reproduit la **preuve de propriété** (`stalwart_account_id`) : un compte
    distant **connu** (`accounts`) n'est modifié que si `expected_id` correspond,
    sinon `AccountConflict` — l'appelant ne touche ni identifiants ni messages.
    Un compte forgé par le simulateur entre dans `accounts`.
    """

    def __init__(self):
        self.accounts: dict[str, str] = {}
        self.created: dict[str, str] = {}
        self.suspended: list[str] = []
        self.reactivated: list[str] = []
        self.removed: list[str] = []
        self.fail = False

    def seed(self, address, *, account_id=None):
        """Prépare un compte **déjà présent** dans Stalwart (compte tiers/préexistant)."""
        self.accounts[address] = account_id or f"id-{address}"

    def _owned(self, address, expected_id):
        """Preuve de propriété : un compte trouvé **sans** preuve (`expected_id`
        absent) ou d'un autre identifiant n'est pas le nôtre ⇒ `AccountConflict`."""
        current = self.accounts.get(address)
        if current is not None and (expected_id is None or current != expected_id):
            raise AccountConflict(address)

    async def ensure_account(
        self, address, password, *, description=None, reset_password=False, expected_id=None
    ):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        current = self.accounts.get(address)
        if current is not None:
            # Compte déjà présent : sans preuve de propriété, on n'y touche pas.
            if expected_id is None or current != expected_id:
                raise AccountConflict(address)
        else:
            current = f"id-{address}"
            self.accounts[address] = current
        self.created[address] = password
        return current

    async def suspend_account(self, address, *, expected_id=None):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self._owned(address, expected_id)
        self.created.pop(address, None)
        self.suspended.append(address)
        return True

    async def reactivate_account(self, address, password, *, expected_id=None):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self._owned(address, expected_id)
        self.created[address] = password
        self.reactivated.append(address)
        return True

    async def remove_account(self, address, *, expected_id=None):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self._owned(address, expected_id)
        self.accounts.pop(address, None)
        self.created.pop(address, None)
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


def test_assistance_session_is_read_only(mail_client, admin_user, fake_repo):
    """Session d'assistance : **lecture seule** — toute mutation est refusée en 403.

    Le refus vient du **service** (pas du quota) : même avec un quota large qui
    autoriserait la création, la mutation est bloquée en assistance.
    """
    _set_quota(fake_repo, 1, 9)  # quota large : le refus ne vient pas du quota
    headers = _header(admin_user, org_id=1, impersonating=True)
    assert mail_client.get("/api/hotel/mailboxes", headers=headers).status_code == 200

    mutations = (
        ("/api/hotel/mailboxes", {"local_part": "news"}),
        ("/api/hotel/mailboxes/1/suspend", None),
        ("/api/hotel/mailboxes/1/reactivate", None),
        ("/api/hotel/mailboxes/1/delete", {"confirm": True}),
    )
    for path, body in mutations:
        resp = mail_client.post(path, json=body, headers=headers)
        assert resp.status_code == 403, path
    # Aucune ligne créée ni supprimée : la gestion est restée inchangée.
    assert fake_repo.count_org_mailboxes(1) == 3


def test_assistance_cannot_reach_the_platform_console(mail_client, admin_user):
    """L'assistance n'ouvre **pas** la console Pierre (réservée à la session normale)."""
    headers = _header(admin_user, org_id=1, impersonating=True)
    resp = mail_client.post("/api/admin/organizations/1/mailboxes/1/suspend", headers=headers)
    assert resp.status_code == 403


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


def test_suspend_failure_keeps_the_box_blocked_and_resumable(
    mail_client, admin_user, fake_repo, provisioner
):
    """Coupure Stalwart en échec : la boîte reste **bloquée** (`suspending`) et reprenable.

    L'accès Pierre est coupé **immédiatement** (état intermédiaire), mais la
    suspension n'est **pas** confirmée (502). Une relance qui réussit bascule à
    `suspended` — sans jamais remettre la boîte en service entre-temps.
    """
    provisioner.fail = True
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user)
    )
    assert resp.status_code == 502
    assert fake_repo.get_mailbox(1)["state"] == "suspending"
    assert fake_repo.count_org_mailboxes(1) == 3  # la place reste prise

    provisioner.fail = False
    retried = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user)
    )
    assert retried.status_code == 200
    assert retried.json()["state"] == "suspended"
    assert provisioner.suspended == ["contact@hotel-a.localhost"]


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


def test_retry_reuses_the_same_recorded_credential(mail_client, admin_user, fake_repo, provisioner):
    """Une reprise réutilise **le même** identifiant chiffré : le secret de Pierre = celui de Stalwart."""
    cipher = Fernet(FERNET_KEY)
    provisioner.fail = True
    mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    placeholder = fake_repo.get_mailbox_by_address("news@hotel-a.localhost")
    intended = cipher.decrypt(placeholder["credentials_encrypted"].encode()).decode("utf-8")

    provisioner.fail = False
    mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    # Le mot de passe posé dans Stalwart est **exactement** celui enregistré dans Pierre.
    assert provisioner.created["news@hotel-a.localhost"] == intended
    stored = fake_repo.get_mailbox_by_address("news@hotel-a.localhost")
    assert cipher.decrypt(stored["credentials_encrypted"].encode()).decode("utf-8") == intended


def test_second_creation_of_a_live_address_is_a_conflict_without_stealing_the_operation(
    mail_client, admin_user, fake_repo, provisioner
):
    """Deux créations **simultanées** pour la même adresse : la seconde est un **conflit**.

    Tant qu'une création est **en vol** (`provisioning`), une seconde demande ne lui
    vole pas son **jeton d'opération** : elle répond **409** et laisse l'opération
    en cours aboutir — sinon la boîte resterait coincée en échec alors que le compte
    distant existe (identifiants introuvables ⇒ irreprenable).
    """
    live = {
        "id": 99,
        "org_id": 1,
        "address": "concurrent@hotel-a.localhost",
        "display_name": "",
        "state": "provisioning",
        "created_at": None,
        "provisioned_at": None,
        "suspended_at": None,
        "last_error": None,
        "stalwart_account_id": None,
        "op_token": "jeton-en-vol",
        "credentials_encrypted": None,
    }
    fake_repo.org_mailboxes.setdefault(1, []).append(live)

    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "concurrent"},
        headers=_header(admin_user),
    )
    assert resp.status_code == 409
    row = fake_repo.get_mailbox(99)
    assert row["op_token"] == "jeton-en-vol"  # le jeton de l'opération en vol est intact
    assert row["state"] == "provisioning"     # l'opération en cours n'est pas écrasée
    assert provisioner.created == {}          # aucune création Stalwart doublée


def test_create_refuses_a_foreign_account_without_touching_it(
    mail_client, admin_user, fake_repo, provisioner
):
    """Adresse déjà présente dans Stalwart sans preuve de propriété : **409**, rien modifié."""
    provisioner.seed("news@hotel-a.localhost", account_id="compte-tiers")
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    assert resp.status_code == 409
    # La réservation reste **reprenable** et le compte tiers n'est pas touché.
    assert fake_repo.get_mailbox_by_address("news@hotel-a.localhost")["state"] == "failed"
    assert provisioner.accounts["news@hotel-a.localhost"] == "compte-tiers"
    assert "news@hotel-a.localhost" not in provisioner.created


def test_suspend_refuses_a_foreign_account(mail_client, admin_user, fake_repo, provisioner):
    """Suspension d'un compte non maîtrisé : **409**, coupure non effectuée, boîte bloquée."""
    created = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    ).json()
    # Le compte distant change d'identifiant (non maîtrisé par Pierre) : refus.
    provisioner.accounts["news@hotel-a.localhost"] = "autre-compte"
    resp = mail_client.post(
        f"/api/admin/organizations/1/mailboxes/{created['id']}/suspend",
        headers=_header(admin_user),
    )
    assert resp.status_code == 409
    assert fake_repo.get_mailbox(created["id"])["state"] == "suspending"
    assert "news@hotel-a.localhost" not in provisioner.suspended


def test_delete_refuses_a_foreign_account_and_keeps_the_place(
    mail_client, admin_user, fake_repo, provisioner
):
    """Suppression d'un compte non maîtrisé : **409**, la boîte et la place sont conservées."""
    created = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    ).json()
    provisioner.accounts["news@hotel-a.localhost"] = "autre-compte"
    resp = mail_client.post(
        f"/api/admin/organizations/1/mailboxes/{created['id']}/delete",
        json={"confirm": True},
        headers=_header(admin_user),
    )
    assert resp.status_code == 409
    assert "news@hotel-a.localhost" not in provisioner.removed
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
