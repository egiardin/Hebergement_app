"""Tests — gestion des boîtes mail par organisation (Stalwart simulé).

On exerce **le service métier et ses routes** (console Pierre `/api/admin`,
« Gérer mon hôtel » `/api/hotel`) sur un dépôt en mémoire et un **provisionneur
Stalwart simulé** : aucune base PostgreSQL, aucun serveur JMAP externe.

Ce qui relève de l'atomicité réelle (deux créations concurrentes pour la dernière
place) et des accès directs Stalwart est vérifié séparément sur PostgreSQL réel
(`tests/test_migration_pg.py`) — voir la recette de livraison.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest
from cryptography.fernet import Fernet

from app import access, deps
from app.main import app as fastapi_app
from app.security import create_access_token
from app.services import mailboxes as service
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
        # État de **référence** des permissions conservé par adresse, et dernière
        # référence passée à la réactivation (pour vérifier qu'on ne réactive que
        # ce que la suspension avait ajouté).
        self.references: dict[str, dict] = {}
        self.last_reactivate_reference: dict | None = None
        self.fail = False
        # Réponse **perdue** après une création **réellement exécutée** : le compte
        # distant existe, mais l'API ne reçoit pas la réponse.
        self.lose_create_response = False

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
        if self.lose_create_response:
            # Le compte est bien créé côté Stalwart ; seule la **réponse** s'est perdue.
            self.lose_create_response = False
            raise RuntimeError("réponse perdue après création")
        return current

    async def identify_account(self, address, password):
        """Preuve **par le secret prévu** : le compte est le nôtre si ce secret l'ouvre.

        Une **adresse identique ne suffit pas** : un secret différent (compte tiers)
        ne reconnaît rien. Aucune écriture, rien n'est modifié.
        """
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        if self.accounts.get(address) is None:
            return None
        return self.accounts[address] if self.created.get(address) == password else None

    async def suspend_account(
        self, address, *, expected_id=None, reference=None, on_reference=None
    ):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self._owned(address, expected_id)
        # État de **référence** figé avant la première écriture distante : le
        # service le transmet via `on_reference` pour qu'il soit conservé en base.
        if reference is None:
            reference = {"@type": "Inherit"}
            if on_reference is not None:
                on_reference(reference)
        self.references[address] = reference
        self.created.pop(address, None)
        self.suspended.append(address)
        return True

    async def reactivate_account(
        self, address, password, *, expected_id=None, reference=None
    ):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        self._owned(address, expected_id)
        self.last_reactivate_reference = reference
        self.references.pop(address, None)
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


# --- Alias de boîte : formats acceptés / refusés ---------------------------

@pytest.mark.parametrize(
    "local_part, expected",
    [
        ("accueil", "accueil@hotel-a.localhost"),
        ("resa.2026", "resa.2026@hotel-a.localhost"),
        ("first-last", "first-last@hotel-a.localhost"),
        ("user_name", "user_name@hotel-a.localhost"),
        ("a.b.c", "a.b.c@hotel-a.localhost"),
        ("Accueil", "accueil@hotel-a.localhost"),  # minuscules conservées
        ("  news  ", "news@hotel-a.localhost"),  # espaces de bord retirés
        ("a", "a@hotel-a.localhost"),
        ("x" * 64, f"{'x' * 64}@hotel-a.localhost"),  # 64 caractères : borne haute
    ],
)
def test_create_accepts_valid_alias(mail_client, admin_user, provisioner, local_part, expected):
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": local_part},
        headers=_header(admin_user),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["address"] == expected
    assert provisioner.created.get(expected)


@pytest.mark.parametrize(
    "local_part",
    [
        "",  # vide
        "   ",  # espaces seuls (retirés) → vide
        "a b",  # espace interne
        "a@b",  # arobase
        "a..b",  # points consécutifs
        ".abc",  # point au début
        "abc.",  # point à la fin
        "a.b..c",  # point répété au milieu
        "a!b",  # caractère hors jeu autorisé
        "café",  # accent (non ASCII)
        "x" * 65,  # 65 caractères : au-delà de la borne
    ],
)
def test_create_rejects_invalid_alias_before_quota_or_stalwart(
    mail_client, admin_user, fake_repo, provisioner, local_part
):
    """Alias invalide → **422 avant** toute réservation de quota ou appel Stalwart."""
    before = fake_repo.count_org_mailboxes(1)
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": local_part},
        headers=_header(admin_user),
    )
    assert resp.status_code == 422, repr(local_part)
    # Aucune place réservée et aucun compte créé côté Stalwart.
    assert fake_repo.count_org_mailboxes(1) == before
    assert provisioner.created == {}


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


def test_reactivation_reuses_the_secret_kept_by_pierre(mail_client, admin_user, fake_repo, provisioner):
    """La réactivation **ne change pas** le secret conservé par Pierre.

    La suspension n'efface plus l'identifiant chiffré : la réactivation réaffirme
    **le même** secret, celui que Pierre détient — les données et les accès prévus
    sont restaurés.
    """
    cipher = Fernet(FERNET_KEY)
    address = "contact@hotel-a.localhost"
    password = "secret-conserve-par-pierre"
    row = fake_repo._find_mailbox(1)
    row["stalwart_account_id"] = "id-contact"
    row["credentials_encrypted"] = cipher.encrypt(password.encode()).decode()
    provisioner.accounts[address] = "id-contact"

    mail_client.post("/api/admin/organizations/1/mailboxes/1/suspend", headers=_header(admin_user))
    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user)
    )
    assert resp.status_code == 200
    assert resp.json()["state"] == "active"
    assert provisioner.reactivated == [address]
    # Le mot de passe posé dans Stalwart est **exactement** celui que Pierre détient.
    assert provisioner.created[address] == password
    stored = cipher.decrypt(fake_repo.get_mailbox(1)["credentials_encrypted"].encode()).decode()
    assert stored == password


def test_reactivation_finalization_failure_keeps_the_reference_and_the_pre_existing_refusal(
    mail_client, admin_user, fake_repo, provisioner
):
    """Panne **injectée** entre la confirmation Stalwart et la validation PostgreSQL.

    La finalisation est **une seule** transaction : si elle échoue, **rien** n'est
    validé — la boîte reste ``suspended`` et la référence de permissions reste
    **intacte**. Après relance, la boîte redevient ``active`` en repassant
    **exactement** la même référence à Stalwart : la levée ne lève **que** les
    coupures ajoutées par la suspension, donc le refus ``emailSend`` **préexistant**
    (présent dans la référence) est conservé.
    """
    cipher = Fernet(FERNET_KEY)
    address = "contact@hotel-a.localhost"
    password = "secret-conserve-par-pierre"
    # Refus **préexistant** : `emailSend` était déjà coupé avant la suspension.
    reference = {
        "@type": "Merge",
        "disabledPermissions": {"emailSend": True, "otherFeature": True},
    }
    row = fake_repo._find_mailbox(1)
    row["state"] = "suspended"
    row["stalwart_account_id"] = "id-contact"
    row["credentials_encrypted"] = cipher.encrypt(password.encode()).decode()
    row["permissions_before_suspend"] = json.dumps(reference)
    provisioner.accounts[address] = "id-contact"

    # Panne injectée : la transaction de finalisation échoue **une** fois, **après**
    # la confirmation Stalwart (l'appel distant a bien eu lieu) et **avant** toute
    # écriture PostgreSQL.
    original = fake_repo.finalize_mailbox_reactivation
    calls = {"n": 0}

    def failing(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("panne injectée : échec avant le commit PostgreSQL")
        return original(*args, **kwargs)

    fake_repo.finalize_mailbox_reactivation = failing

    failed = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user)
    )
    assert failed.status_code == 502
    # Rien n'a été validé : état inchangé, référence **intacte** (relance possible).
    assert fake_repo.get_mailbox(1)["state"] == "suspended"
    assert fake_repo.get_mailbox(1)["permissions_before_suspend"] == json.dumps(reference)
    # La confirmation Stalwart avait bien eu lieu, avec la référence d'origine.
    assert provisioner.last_reactivate_reference == reference

    # Relance : la transaction aboutit ; la boîte redevient `active`.
    reloaded = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user)
    )
    assert reloaded.status_code == 200
    assert reloaded.json()["state"] == "active"
    # La **même** référence (portant le refus `emailSend` préexistant) est repassée
    # à Stalwart : la levée ne lève que nos coupures — `emailSend` reste refusé.
    assert provisioner.last_reactivate_reference == reference
    assert provisioner.last_reactivate_reference["disabledPermissions"]["emailSend"] is True
    assert fake_repo.get_mailbox(1)["permissions_before_suspend"] is None


def test_reactivation_without_a_reliable_reference_is_refused_and_signalled(
    mail_client, admin_user, fake_repo, provisioner
):
    """Boîte suspendue **sans** référence fiable : réactivation **refusée** et **signalée**.

    On ne peut pas distinguer nos coupures d'un refus **préexistant** : on refuse la
    levée automatique plutôt que de risquer de lever un refus d'origine indéterminée.
    La boîte reste bloquée, l'état et la référence sont **inchangés**, et le cas est
    **journalisé** (journal d'audit).
    """
    cipher = Fernet(FERNET_KEY)
    address = "contact@hotel-a.localhost"
    row = fake_repo._find_mailbox(1)
    row["state"] = "suspended"
    row["stalwart_account_id"] = "id-contact"
    row["credentials_encrypted"] = cipher.encrypt(b"peu-importe").decode()
    row["permissions_before_suspend"] = None  # ancienne boîte : référence absente
    provisioner.accounts[address] = "id-contact"

    resp = mail_client.post(
        "/api/admin/organizations/1/mailboxes/1/reactivate", headers=_header(admin_user)
    )
    assert resp.status_code == 409
    # Aucune levée, aucune écriture distante : la boîte reste telle quelle.
    assert fake_repo.get_mailbox(1)["state"] == "suspended"
    assert fake_repo.get_mailbox(1)["permissions_before_suspend"] is None
    assert provisioner.reactivated == []
    # Le cas est **signalé** dans le journal d'audit.
    actions = [event["action"] for event in fake_repo.access_events]
    assert "mailbox_reactivation_refused_no_reference" in actions


# --- Concurrence : sérialisation des mutations d'une même boîte ------------

def _run_concurrently(attempts):
    """Exécute `attempts` (fonctions sans argument) **en parallèle**, départ synchronisé.

    Chaque tentative tourne dans son **propre fil** (et sa propre boucle asyncio) :
    c'est la condition pour éprouver le **verrou par boîte** qui sérialise les
    mutations entre appelants (même depuis deux processus API).
    """
    barrier = threading.Barrier(len(attempts))
    outcomes: list = []
    errors: list[BaseException] = []

    def runner(fn):
        barrier.wait()  # départ synchronisé : course réelle sur la boîte
        try:
            outcomes.append(fn())
        except BaseException as exc:  # noqa: BLE001 - signalé pour diagnostic
            errors.append(exc)

    threads = [threading.Thread(target=runner, args=(fn,)) for fn in attempts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes, errors


def test_two_concurrent_reactivations_leave_an_accessible_box(
    mail_client, admin_user, fake_repo, provisioner
):
    """Deux réactivations **concurrentes** : la boîte finit `active`, accessible, secret conservé.

    Le verrou par boîte **sérialise** les deux : la seconde relit un état déjà
    `active` et devient une lecture. Aucune n'écrase le compte Stalwart en parallèle.
    """
    cipher = Fernet(FERNET_KEY)
    address = "contact@hotel-a.localhost"
    password = "secret-conserve-par-pierre"
    row = fake_repo._find_mailbox(1)
    row["state"] = "suspended"
    row["stalwart_account_id"] = "id-contact"
    row["credentials_encrypted"] = cipher.encrypt(password.encode()).decode()
    # Une boîte **suspendue** porte toujours son état de référence (migration 008).
    row["permissions_before_suspend"] = json.dumps({"@type": "Inherit"})
    provisioner.accounts[address] = "id-contact"
    provisioner.created[address] = password

    def reactivate():
        return asyncio.run(
            service.reactivate_mailbox(fake_repo, provisioner, cipher, admin_user, 1)
        )["state"]

    outcomes, errors = _run_concurrently([reactivate, reactivate])

    assert errors == []
    assert outcomes == ["active", "active"]  # les deux rendent un état cohérent
    assert fake_repo.get_mailbox(1)["state"] == "active"
    stored = cipher.decrypt(fake_repo.get_mailbox(1)["credentials_encrypted"].encode()).decode()
    assert stored == password                    # le secret de Pierre est conservé
    assert provisioner.created[address] == password  # et reste celui de Stalwart


def test_concurrent_delete_and_reactivation_stay_consistent(
    mail_client, admin_user, fake_repo, provisioner
):
    """Suppression **concurrente** avec une réactivation : jamais d'état incohérent.

    Selon l'ordre, la suppression ou la réactivation gagne — mais la place et le
    compte distant restent toujours **cohérents** : une boîte absente localement a
    bien son compte distant retiré ; une boîte présente n'a **pas** été supprimée.
    """
    cipher = Fernet(FERNET_KEY)
    address = "contact@hotel-a.localhost"
    password = "secret-conserve-par-pierre"
    row = fake_repo._find_mailbox(1)
    row["state"] = "suspended"
    row["stalwart_account_id"] = "id-contact"
    row["credentials_encrypted"] = cipher.encrypt(password.encode()).decode()
    row["permissions_before_suspend"] = json.dumps({"@type": "Inherit"})
    provisioner.accounts[address] = "id-contact"

    def delete():
        try:
            asyncio.run(
                service.delete_mailbox(fake_repo, provisioner, admin_user, 1, confirm=True)
            )
            return "deleted"
        except service.MailboxError as exc:
            return f"delete:{exc.status}"

    def reactivate():
        try:
            asyncio.run(
                service.reactivate_mailbox(fake_repo, provisioner, cipher, admin_user, 1)
            )
            return "reactivated"
        except service.MailboxError as exc:
            return f"reactivate:{exc.status}"

    outcomes, errors = _run_concurrently([delete, reactivate])

    assert errors == []
    final = fake_repo.get_mailbox(1)
    if final is None:
        # La suppression a gagné : le compte distant est bien retiré (place libérée).
        assert address in provisioner.removed
        assert address not in provisioner.accounts
    else:
        # La réactivation a gagné : la boîte est active et **pas** supprimée.
        assert final["state"] == "active"
        assert address not in provisioner.removed
        assert address in provisioner.accounts


def test_concurrent_reactivations_on_one_event_loop_do_not_deadlock(
    mail_client, admin_user, fake_repo
):
    """Deux réactivations concurrentes sur **une seule** boucle d'événements.

    Un worker API **mono-processus** sert toutes les requêtes sur la **même**
    boucle : le verrou par boîte ne doit donc **jamais** bloquer le thread. Avec un
    verrou bloquant, la seconde requête figerait la boucle pendant que la première
    attend Stalwart — les deux s'interbloqueraient (panne totale du worker). On
    exige ici que les deux aboutissent : l'une réactive, l'autre **relit** un état
    déjà `active`.
    """
    cipher = Fernet(FERNET_KEY)
    address = "contact@hotel-a.localhost"
    password = "secret-conserve-par-pierre"
    row = fake_repo._find_mailbox(1)
    row["state"] = "suspended"
    row["stalwart_account_id"] = "id-contact"
    row["credentials_encrypted"] = cipher.encrypt(password.encode()).decode()
    row["permissions_before_suspend"] = json.dumps({"@type": "Inherit"})

    class SlowProvisioner(FakeProvisioner):
        """Comme Stalwart : la réactivation **suspend** (attend le réseau)."""

        async def reactivate_account(
            self, address, password, *, expected_id=None, reference=None
        ):
            await asyncio.sleep(0.05)
            return await super().reactivate_account(
                address, password, expected_id=expected_id, reference=reference
            )

    slow = SlowProvisioner()
    slow.accounts[address] = "id-contact"

    done: dict = {}

    async def two_concurrent():
        done["results"] = await asyncio.gather(
            service.reactivate_mailbox(fake_repo, slow, cipher, admin_user, 1),
            service.reactivate_mailbox(fake_repo, slow, cipher, admin_user, 1),
        )

    # Un verrou bloquant figerait la boucle : le fil ne rendrait jamais la main.
    # On borne donc l'attente (`join`) pour **échouer** au lieu de suspendre la suite.
    worker = threading.Thread(target=lambda: asyncio.run(two_concurrent()), daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "boucle d'événements figée : verrou bloquant (interblocage)"
    assert [r["state"] for r in done["results"]] == ["active", "active"]
    assert fake_repo.get_mailbox(1)["state"] == "active"
    stored = cipher.decrypt(fake_repo.get_mailbox(1)["credentials_encrypted"].encode()).decode()
    assert stored == password
    assert slow.created[address] == password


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


def test_create_with_lost_confirmation_is_recovered_with_the_same_secret(
    mail_client, admin_user, fake_repo, provisioner
):
    """Stalwart crée le compte mais l'API ne reçoit **pas** la réponse.

    À la reprise, Pierre **reconnaît** le compte créé par cette opération grâce au
    **secret prévu** (preuve vérifiable) : la boîte redevient `active` **sans
    intervention SQL manuelle**, avec le **même** secret prévu — et sans rester
    bloquée en 409.
    """
    cipher = Fernet(FERNET_KEY)
    provisioner.lose_create_response = True
    failed = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    assert failed.status_code == 502
    row = fake_repo.get_mailbox_by_address("news@hotel-a.localhost")
    assert row["state"] == "failed"
    intended = cipher.decrypt(row["credentials_encrypted"].encode()).decode()
    # Le compte existe bel et bien sur le serveur (création exécutée, réponse perdue).
    assert provisioner.accounts["news@hotel-a.localhost"] == "id-news@hotel-a.localhost"
    assert provisioner.created["news@hotel-a.localhost"] == intended

    # Reprise : le compte est **reconnu par le secret prévu** (aucun nouveau secret).
    retried = mail_client.post(
        "/api/admin/organizations/1/mailboxes",
        json={"local_part": "news"},
        headers=_header(admin_user),
    )
    assert retried.status_code == 201
    assert retried.json()["id"] == row["id"]      # même réservation
    assert retried.json()["state"] == "active"
    stored = fake_repo.get_mailbox_by_address("news@hotel-a.localhost")
    assert cipher.decrypt(stored["credentials_encrypted"].encode()).decode() == intended
    assert provisioner.created["news@hotel-a.localhost"] == intended


# --- Rapprochement des boîtes déjà en service (migration 007) ---------------
# Cible l'organisation 2 (sans boîte) pour isoler le rapprochement des boîtes
# déjà posées par la fixture sur l'organisation 1.

def _legacy_mailbox(fake_repo, *, mailbox_id, address, token, org_id=2):
    """Boîte **en service avant** la migration 007 : secret posé, preuve absente."""
    box = {
        "id": mailbox_id,
        "org_id": org_id,
        "address": address,
        "display_name": address.split("@")[0],
        "state": "active",
        "created_at": None,
        "provisioned_at": None,
        "suspended_at": None,
        "last_error": None,
        "stalwart_account_id": None,
        "op_token": "",
        "credentials_encrypted": token,
    }
    fake_repo.org_mailboxes.setdefault(org_id, []).append(box)
    return box


def test_reconcile_records_the_proof_and_preserves_everything_else(fake_repo, provisioner):
    """Preuve **prouvée par le secret prévu** : l'identifiant est enregistré, rien d'autre.

    Le rapprochement ne réinitialise **aucun** secret et ne touche ni l'état, ni les
    messages, ni les rattachements : la seule écriture est `stalwart_account_id`.
    """
    cipher = Fernet(FERNET_KEY)
    password = "secret-prevu"
    token = cipher.encrypt(password.encode()).decode()
    _legacy_mailbox(fake_repo, mailbox_id=77, address="ancienne@resto-b.localhost", token=token)
    provisioner.accounts["ancienne@resto-b.localhost"] = "id-ancienne"
    provisioner.created["ancienne@resto-b.localhost"] = password

    report = asyncio.run(service.reconcile_mailboxes(fake_repo, provisioner, cipher, org_id=2))

    assert report["checked"] == 1
    assert report["ambiguous"] == []
    assert report["reconciled"] == [
        {
            "id": 77,
            "address": "ancienne@resto-b.localhost",
            "org_id": 2,
            "stalwart_account_id": "id-ancienne",
        }
    ]
    stored = fake_repo.get_mailbox(77)
    assert stored["stalwart_account_id"] == "id-ancienne"
    assert stored["credentials_encrypted"] == token  # aucun secret réinitialisé

    # **Rejouable** : un second passage ne retrouve plus la boîte.
    again = asyncio.run(service.reconcile_mailboxes(fake_repo, provisioner, cipher, org_id=2))
    assert again["checked"] == 0


def test_reconcile_signals_an_unproven_account_without_touching_it(fake_repo, provisioner):
    """Secret différent du compte distant (compte tiers) : **ambigu**, rien écrit.

    Une **adresse identique ne suffit pas** : le compte est **laissé en l'état** et
    **signalé** — la boîte continue de fonctionner.
    """
    cipher = Fernet(FERNET_KEY)
    token = cipher.encrypt(b"secret-prevu").decode()
    _legacy_mailbox(fake_repo, mailbox_id=78, address="tiers@resto-b.localhost", token=token)
    # Le compte distant existe mais est ouvert par **un autre** secret.
    provisioner.accounts["tiers@resto-b.localhost"] = "compte-tiers"
    provisioner.created["tiers@resto-b.localhost"] = "un-autre-secret"

    report = asyncio.run(service.reconcile_mailboxes(fake_repo, provisioner, cipher, org_id=2))

    assert report["reconciled"] == []
    assert len(report["ambiguous"]) == 1
    assert report["ambiguous"][0]["id"] == 78
    assert report["ambiguous"][0]["reason"]
    assert fake_repo.get_mailbox(78)["stalwart_account_id"] is None
    assert provisioner.accounts["tiers@resto-b.localhost"] == "compte-tiers"


def test_reconcile_circumscribes_a_stalwart_read_failure(fake_repo, provisioner):
    """Panne de lecture Stalwart : **circonscrite** à chaque boîte, sans interruption."""
    cipher = Fernet(FERNET_KEY)
    token = cipher.encrypt(b"secret-prevu").decode()
    _legacy_mailbox(fake_repo, mailbox_id=79, address="panne@resto-b.localhost", token=token)
    _legacy_mailbox(fake_repo, mailbox_id=80, address="ok@resto-b.localhost", token=token)
    provisioner.fail = True  # toute lecture échoue

    report = asyncio.run(service.reconcile_mailboxes(fake_repo, provisioner, cipher, org_id=2))

    assert report["checked"] == 2
    assert report["reconciled"] == []
    assert len(report["ambiguous"]) == 2
    assert all("échec" in entry["reason"] for entry in report["ambiguous"])


def test_reconcile_dry_run_writes_nothing(fake_repo, provisioner):
    """`dry_run=True` rend le rapport de ce qui **serait** fait, sans écrire."""
    cipher = Fernet(FERNET_KEY)
    password = "secret-prevu"
    token = cipher.encrypt(password.encode()).decode()
    _legacy_mailbox(fake_repo, mailbox_id=81, address="simul@resto-b.localhost", token=token)
    provisioner.accounts["simul@resto-b.localhost"] = "id-simul"
    provisioner.created["simul@resto-b.localhost"] = password

    report = asyncio.run(
        service.reconcile_mailboxes(fake_repo, provisioner, cipher, org_id=2, dry_run=True)
    )

    assert report["dry_run"] is True
    assert len(report["reconciled"]) == 1
    assert fake_repo.get_mailbox(81)["stalwart_account_id"] is None  # aucune écriture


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
