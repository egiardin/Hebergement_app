"""Tests — Section 5 : comptes et permissions hôtel (HTTP, faux dépôt).

Ces tests exercent les routes réelles (contrôle d'accès centralisé dans
`deps.get_current_user` / `require_permission` / `require_hotel_manage`) sur le
`FakeRepo` en mémoire : isolation entre deux hôtels, délégation bornée, garde du
dernier administrateur, invitations et révocation. Aucune base PostgreSQL n'est
requise ; les tests sur base réelle (migration, transaction) sont ailleurs.
"""
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet

from app import mailer
from app.main import app as fastapi_app
from app.routers import hotel as hotel_router
from app.routers import mail as mail_router
from app.security import create_access_token, hash_password
from app.services import invitations
from app.services.stalwart_admin import AccountConflict


def _header(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def _outbox_token(repo, index: int = -1) -> str:
    """Lit le lien d'activation dans la **boîte de capture** (canal d'envoi).

    Les réponses de gestion ne portent plus ni lien ni jeton : le seul endroit
    où le lien apparaît est le message remis au destinataire.
    """
    body = repo.outbox[index]["body"]
    match = re.search(r"/invitation/(\S+)", body)
    assert match is not None, "lien d'activation introuvable dans la boîte de capture"
    return match.group(1)


def _member(
    repo,
    user_id: int,
    org_id: int,
    *,
    org_role: str = "member",
    permissions=(),
    mailbox_ids=(),
    email: str | None = None,
    status: str = "active",
) -> dict:
    """Ajoute un collaborateur au faux dépôt et renvoie son enregistrement.

    Comme `PgRepo.get_user_by_id`, l'hôtel est joint : `domain`/`org_name`/`plan`
    sont portés par la session (le résumé Analytics/Dashboard est scopé au domaine).
    """
    org = repo.get_org(org_id) or {}
    user = {
        "id": user_id,
        "email": email or f"user{user_id}@hotel.localhost",
        "full_name": f"Collaborateur {user_id}",
        "role": "client",
        "org_role": org_role,
        "status": status,
        "session_epoch": 1,
        "org_id": org_id,
        "org_name": org.get("name"),
        "domain": org.get("domain"),
        "plan": org.get("plan"),
        "password_hash": hash_password("motdepasse"),
    }
    repo.add_user(user)
    repo.grants[user_id] = set(mailbox_ids)
    repo.user_permissions[user_id] = set(permissions)
    return user


def _external(email: str, **extra) -> dict:
    """Payload d'une invitation **externe** : type explicite + durée positive.

    Depuis la revue, `kind` est **obligatoire** à la création : les tests qui
    visaient l'ancien « parcours historique » (sans type) passent désormais par le
    parcours **externe** (adresse = login = destination), qui exige une durée.
    """
    return {"kind": "external", "duration_days": 30, "email": email, **extra}


# --- Isolation entre deux hôtels -------------------------------------------

def test_hotel_admin_overview_is_bounded_to_its_hotel(client, fake_repo):
    admin_b = _member(fake_repo, 10, 2, org_role="admin", email="direction@resto-b.localhost")

    own = client.get("/api/hotel", headers=_header(admin_b))
    assert own.status_code == 200
    assert own.json()["organization"]["id"] == 2

    # Demander explicitement un autre hôtel est refusé (portée bornée).
    foreign = client.get("/api/hotel?org_id=1", headers=_header(admin_b))
    assert foreign.status_code == 403


def test_hotel_admin_cannot_touch_member_of_other_hotel(client, fake_repo):
    admin_b = _member(fake_repo, 10, 2, org_role="admin")
    _member(fake_repo, 11, 1)  # membre de l'hôtel A

    resp = client.put(
        "/api/hotel/members/11/access",
        headers=_header(admin_b),
        json={"permissions": ["dashboard.read"], "mailbox_ids": []},
    )
    assert resp.status_code == 404


def test_invitation_rejects_mailbox_of_other_hotel(client, fake_repo):
    resp = client.post(
        "/api/hotel/invitations",
        headers=_header(fake_repo.get_user_by_id(2)),
        json=_external("nouveau@hotel-a.localhost", mailbox_ids=[9]),
    )
    assert resp.status_code == 422


def test_impersonation_of_hotel_a_cannot_administer_hotel_b(client, admin_user):
    token = create_access_token(admin_user, org_id=1, impersonating=True)
    headers = {"Authorization": f"Bearer {token}"}

    own = client.get("/api/hotel", headers=headers)
    assert own.status_code == 200
    assert own.json()["organization"]["id"] == 1

    foreign = client.get("/api/hotel?org_id=2", headers=headers)
    assert foreign.status_code == 403


def test_platform_admin_must_choose_the_hotel(client, admin_user):
    assert client.get("/api/hotel", headers=_header(admin_user)).status_code == 400

    chosen = client.get("/api/hotel?org_id=1", headers=_header(admin_user))
    assert chosen.status_code == 200
    assert chosen.json()["organization"]["id"] == 1
    assert chosen.json()["actor"]["platform_admin"] is True


# --- Délégation bornée & garde du dernier administrateur -------------------

def test_hotel_admin_cannot_delegate_a_permission_it_does_not_hold(client, fake_repo):
    _member(fake_repo, 11, 1)
    # `hotel.manage` n'est pas délégable : l'administration d'hôtel se désigne.
    resp = client.put(
        "/api/hotel/members/11/access",
        headers=_header(fake_repo.get_user_by_id(2)),
        json={"permissions": ["hotel.manage"], "mailbox_ids": []},
    )
    assert resp.status_code == 403


def test_hotel_admin_cannot_modify_own_access(client, fake_repo):
    resp = client.put(
        "/api/hotel/members/2/access",
        headers=_header(fake_repo.get_user_by_id(2)),
        json={"permissions": ["mail.read"], "mailbox_ids": []},
    )
    assert resp.status_code == 409


def test_cannot_modify_another_hotel_admin(client, fake_repo):
    _member(fake_repo, 12, 1, org_role="admin")
    resp = client.put(
        "/api/hotel/members/12/access",
        headers=_header(fake_repo.get_user_by_id(2)),
        json={"permissions": [], "mailbox_ids": []},
    )
    assert resp.status_code == 403


def test_cannot_demote_the_last_hotel_admin(client, admin_user, fake_repo):
    # Le client (id 2) est le seul administrateur de l'hôtel 1.
    resp = client.put(
        "/api/admin/users/2/org-role",
        headers=_header(admin_user),
        json={"org_role": "member"},
    )
    assert resp.status_code == 409


def test_demoting_an_admin_is_allowed_when_another_remains(client, admin_user, fake_repo):
    _member(fake_repo, 12, 1, org_role="admin")
    resp = client.put(
        "/api/admin/users/2/org-role",
        headers=_header(admin_user),
        json={"org_role": "member"},
    )
    assert resp.status_code == 200
    assert resp.json()["org_role"] == "member"


# --- Remplacement des droits d'un membre -----------------------------------

def test_member_access_empty_mailboxes_means_zero(client, fake_repo):
    _member(fake_repo, 11, 1, permissions=["mail.read"], mailbox_ids=[1, 2])
    resp = client.put(
        "/api/hotel/members/11/access",
        headers=_header(fake_repo.get_user_by_id(2)),
        json={"permissions": ["mail.read"], "mailbox_ids": []},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mailbox_ids"] == []
    assert body["effective_now"] is True
    assert fake_repo.grants[11] == set()


def test_member_access_takes_effect_on_the_next_request(client, fake_repo):
    member = _member(fake_repo, 11, 1, permissions=[], mailbox_ids=[])
    headers = _header(member)

    # Aucun droit : le module Dashboard est refusé.
    assert client.get("/api/dashboard/summary", headers=headers).status_code == 403

    client.put(
        "/api/hotel/members/11/access",
        headers=_header(fake_repo.get_user_by_id(2)),
        json={"permissions": ["dashboard.read"], "mailbox_ids": []},
    )
    # Droits relus en base : le droit prend effet sans reconnexion.
    assert client.get("/api/dashboard/summary", headers=headers).status_code == 200


# --- Permissions réelles ----------------------------------------------------

def test_dashboard_only_member_cannot_reach_mail_or_documents(client, fake_repo):
    member = _member(fake_repo, 11, 1, permissions=["dashboard.read"], mailbox_ids=[1])
    headers = _header(member)

    assert client.get("/api/dashboard/summary", headers=headers).status_code == 200
    assert client.get("/api/documents", headers=headers).status_code == 403
    assert client.get("/api/documents/1/download", headers=headers).status_code == 403

    fastapi_app.dependency_overrides[mail_router.get_db] = lambda: object()
    try:
        assert client.get("/api/mail/accounts", headers=headers).status_code == 403
    finally:
        fastapi_app.dependency_overrides.pop(mail_router.get_db, None)


def test_read_only_member_cannot_send(client, fake_repo):
    member = _member(fake_repo, 11, 1, permissions=["mail.read"], mailbox_ids=[1])

    fastapi_app.dependency_overrides[mail_router.get_db] = lambda: object()
    try:
        resp = client.post(
            "/api/mail/send",
            headers=_header(member),
            json={"mailbox_id": 1},
        )
    finally:
        fastapi_app.dependency_overrides.pop(mail_router.get_db, None)
    assert resp.status_code == 403


def test_mail_repository_shows_only_granted_boxes():
    """Un login rattaché à `contact@` ne voit que cette boîte (vue unifiée)."""
    db = _MailboxDb(
        rows=[
            {"id": 1, "org_id": 1, "address": "contact@hotel-a.localhost"},
            {"id": 2, "org_id": 1, "address": "reservations@hotel-a.localhost"},
        ],
        grants={5: {1}},
    )
    visible = mail_router.MailRepository(db, 1, user_id=5).list()
    assert [row["id"] for row in visible] == [1]


def test_mail_repository_without_grant_sees_nothing():
    """Nouveau sens (migration 003) : zéro rattachement = zéro boîte."""
    db = _MailboxDb(
        rows=[{"id": 1, "org_id": 1, "address": "contact@hotel-a.localhost"}],
        grants={},
    )
    assert mail_router.MailRepository(db, 1, user_id=5).list() == []


# --- Invitations ------------------------------------------------------------

def test_invitation_stores_only_a_hashed_token_and_captures_the_mail(client, fake_repo):
    resp = client.post(
        "/api/hotel/invitations",
        headers=_header(fake_repo.get_user_by_id(2)),
        json=_external(
            "Nouveau@hotel-a.localhost",
            full_name="Nouveau",
            permissions=["dashboard.read"],
            mailbox_ids=[1],
        ),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] == "nouveau@hotel-a.localhost"  # normalisée
    assert body["delivery"]["status"] == "captured"
    # La réponse de gestion ne porte ni lien ni jeton : seul l'état et le
    # statut d'envoi sont rendus à l'opérateur.
    assert "invitation_url" not in body
    assert "token" not in body

    token = _outbox_token(fake_repo)
    invitation = next(iter(fake_repo.invitations.values()))
    # Seule l'empreinte est stockée : la base ne permet pas de reconstruire le lien.
    assert invitation["token_hash"] == mailer.hash_token(token)
    assert invitation["token_hash"] != token
    assert fake_repo.outbox[0]["to_address"] == "nouveau@hotel-a.localhost"


def test_duplicate_pending_invitation_is_refused(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    payload = _external("collab@hotel-a.localhost", permissions=["mail.read"])

    assert client.post("/api/hotel/invitations", headers=admin, json=payload).status_code == 201
    again = client.post("/api/hotel/invitations", headers=admin, json=payload)
    assert again.status_code == 409


def test_invitation_after_expiry_is_created_again(client, fake_repo):
    """Une invitation **expirée** ne bloque plus l'adresse : on peut réinviter."""
    admin = _header(fake_repo.get_user_by_id(2))
    payload = _external("collab@hotel-a.localhost", permissions=["mail.read"])

    first = client.post("/api/hotel/invitations", headers=admin, json=payload)
    assert first.status_code == 201
    # L'ancienne invitation dépasse son échéance.
    stale = fake_repo.invitations[first.json()["id"]]
    stale["expires_at"] = datetime.now(timezone.utc) - timedelta(hours=1)

    again = client.post("/api/hotel/invitations", headers=admin, json=payload)
    assert again.status_code == 201
    # L'ancienne est fermée, la nouvelle reste en attente.
    assert stale["revoked_at"] is not None
    assert again.json()["state"] == "pending"


def test_invitation_refuses_an_existing_account(client, fake_repo):
    resp = client.post(
        "/api/hotel/invitations",
        headers=_header(fake_repo.get_user_by_id(2)),
        json=_external("direction@hotel-a.localhost"),
    )
    assert resp.status_code == 409


def test_invitation_acceptance_creates_an_account_with_rights(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external(
            "collab@hotel-a.localhost",
            full_name="Collab",
            permissions=["dashboard.read"],
            mailbox_ids=[1],
        ),
    ).json()
    token = _outbox_token(fake_repo)

    opened = client.get(f"/api/invitations/{token}")
    assert opened.status_code == 200
    assert opened.json()["email"] == "collab@hotel-a.localhost"

    accepted = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Collab"},
    )
    assert accepted.status_code == 201
    user = accepted.json()["user"]
    assert user["email"] == "collab@hotel-a.localhost"
    assert user["org_role"] == "member"
    assert user["permissions"] == ["dashboard.read"]
    # Page d'arrivée = première page autorisée (dashboard seul).
    assert user["landing"] == "/dashboard"
    assert [module["key"] for module in user["modules"]] == ["dashboard"]

    # Le jeton est à usage unique : la seconde ouverture est refusée.
    assert client.get(f"/api/invitations/{token}").status_code == 410
    replay = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Collab"},
    )
    assert replay.status_code == 410


def test_acceptance_with_only_an_unrouted_right_has_no_landing(client, fake_repo):
    """Un droit sans écran (Documents) ne peut pas servir de page d'arrivée."""
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external(
            "compta@hotel-a.localhost",
            full_name="Compta",
            permissions=["documents.read"],
            mailbox_ids=[],
        ),
    ).json()
    token = _outbox_token(fake_repo)

    accepted = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Compta"},
    )
    assert accepted.status_code == 201
    user = accepted.json()["user"]
    # Le droit est conservé, mais son écran n'existe pas encore : `landing` reste
    # nul et l'interface affiche l'écran « aucun module disponible ».
    assert user["permissions"] == ["documents.read"]
    assert [module["key"] for module in user["modules"]] == ["documents"]
    assert user["landing"] is None


def test_resend_rotates_the_token_and_invalidates_the_old_link(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost"),
    ).json()
    old_token = _outbox_token(fake_repo)

    resent = client.post(
        f"/api/hotel/invitations/{created['id']}/resend", headers=admin
    ).json()
    # La relance non plus ne rend ni lien ni jeton : le nouveau lien part par le
    # canal d'envoi (dernier message de la boîte de capture).
    assert "invitation_url" not in resent
    assert "token" not in resent
    new_token = _outbox_token(fake_repo)

    assert new_token != old_token
    assert client.get(f"/api/invitations/{old_token}").status_code == 404
    assert client.get(f"/api/invitations/{new_token}").status_code == 200


def test_invitation_link_stays_in_the_sending_channel_for_every_actor(
    client, admin_user, fake_repo
):
    """Création **et** renvoi vus de la console Pierre, d'un compte d'établissement
    et d'une session d'assistance : aucune réponse ne porte de lien ni de jeton ;
    le destinataire active via la boîte de capture ; l'ancien lien est invalidé."""
    assistance = {
        "Authorization": f"Bearer {create_access_token(admin_user, org_id=1, impersonating=True)}"
    }
    actors = {
        "console": (_header(admin_user), {"org_id": 1}),
        "etablissement": (_header(fake_repo.get_user_by_id(2)), {}),
        "assistance": (assistance, {"org_id": 1}),
    }
    for name, (headers, params) in actors.items():
        created = client.post(
            "/api/hotel/invitations",
            headers=headers,
            params=params,
            json=_external(f"{name}@hotel-a.localhost", permissions=["dashboard.read"]),
        )
        assert created.status_code == 201, name
        body = created.json()
        assert body["delivery"]["status"] == "captured", name
        assert "invitation_url" not in body, name
        assert "token" not in body, name

        old_token = _outbox_token(fake_repo)
        resent = client.post(
            f"/api/hotel/invitations/{body['id']}/resend", headers=headers, params=params
        )
        assert resent.status_code == 200, name
        assert "invitation_url" not in resent.json(), name
        assert "token" not in resent.json(), name
        new_token = _outbox_token(fake_repo)

        # Renvoi = nouveau jeton : l'ancien lien ne fonctionne plus.
        assert new_token != old_token, name
        assert client.get(f"/api/invitations/{old_token}").status_code == 404, name
        assert client.get(f"/api/invitations/{new_token}").status_code == 200, name

        # Le destinataire active avec le lien reçu par le canal d'envoi.
        accepted = client.post(
            f"/api/invitations/{new_token}/accept",
            json={"password": "motdepasse", "full_name": name},
        )
        assert accepted.status_code == 201, name
        assert accepted.json()["user"]["email"] == f"{name}@hotel-a.localhost", name


def test_revoked_invitation_is_refused(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost"),
    ).json()
    token = _outbox_token(fake_repo)

    revoked = client.post(f"/api/hotel/invitations/{created['id']}/revoke", headers=admin)
    assert revoked.status_code == 200
    assert client.get(f"/api/invitations/{token}").status_code == 410


def test_delivery_failure_is_reported_and_resend_recovers(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    fake_repo.outbox_failure = True
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost"),
    ).json()
    assert created["delivery"]["status"] == "failed"
    assert created["delivery"]["error"]

    fake_repo.outbox_failure = False
    resent = client.post(
        f"/api/hotel/invitations/{created['id']}/resend", headers=admin
    ).json()
    assert resent["delivery"]["status"] == "captured"


def test_acceptance_refused_when_the_inviter_lost_its_rights(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost"),
    ).json()
    token = _outbox_token(fake_repo)

    # L'invitant perd son administration d'hôtel avant l'activation.
    fake_repo.users_by_id[2]["org_role"] = "member"

    resp = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Collab"},
    )
    assert resp.status_code == 403


# --- Archivage : l'invitation suit l'état de l'hôtel -----------------------

def _archive(client, admin_user, org_id: int = 1):
    return client.post(
        f"/api/admin/organizations/{org_id}/archive", headers=_header(admin_user)
    )


def _reactivate(client, admin_user, org_id: int = 1):
    return client.post(
        f"/api/admin/organizations/{org_id}/reactivate", headers=_header(admin_user)
    )


def test_archived_hotel_blocks_creation_and_resend(client, admin_user, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost"),
    )
    assert created.status_code == 201
    invitation_id = created.json()["id"]

    assert _archive(client, admin_user).status_code == 200

    # Création bloquée (contrôle central d'état).
    blocked = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("autre@hotel-a.localhost"),
    )
    assert blocked.status_code == 409
    # Renvoi bloqué.
    resend = client.post(
        f"/api/hotel/invitations/{invitation_id}/resend", headers=admin
    )
    assert resend.status_code == 409


def test_archived_hotel_suspends_a_pending_invitation_then_reactivates(
    client, admin_user, fake_repo
):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost", permissions=["dashboard.read"]),
    ).json()
    token = _outbox_token(fake_repo)
    expires_before = fake_repo.invitations[created["id"]]["expires_at"]

    assert _archive(client, admin_user).status_code == 200

    # Suspendue pendant l'archivage : ouverture **et** acceptation refusées.
    assert client.get(f"/api/invitations/{token}").status_code == 409
    assert client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Collab"},
    ).status_code == 409
    # La date d'expiration est **inchangée** : l'archivage ne la prolonge pas.
    assert fake_repo.invitations[created["id"]]["expires_at"] == expires_before

    assert _reactivate(client, admin_user).status_code == 200

    # Réactivée et encore valide : l'invitation redevient utilisable.
    assert client.get(f"/api/invitations/{token}").status_code == 200
    accepted = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Collab"},
    )
    assert accepted.status_code == 201


def test_reactivation_does_not_revive_an_expired_invitation(
    client, admin_user, fake_repo
):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json=_external("collab@hotel-a.localhost"),
    ).json()
    token = _outbox_token(fake_repo)

    assert _archive(client, admin_user).status_code == 200
    # L'échéance est franchie pendant l'archivage.
    fake_repo.invitations[created["id"]]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    )
    assert _reactivate(client, admin_user).status_code == 200

    # « Utilisable seulement si encore valide » : expirée, elle reste refusée.
    assert client.get(f"/api/invitations/{token}").status_code == 410


def test_assistance_session_cannot_invite_into_an_archived_hotel(
    client, admin_user, fake_repo
):
    assert _archive(client, admin_user).status_code == 200
    token = create_access_token(admin_user, org_id=1, impersonating=True)
    resp = client.post(
        "/api/hotel/invitations?org_id=1",
        headers={"Authorization": f"Bearer {token}"},
        json=_external("collab@hotel-a.localhost"),
    )
    assert resp.status_code == 409


# --- Révocation d'accès -----------------------------------------------------

def test_disabling_a_member_revokes_its_open_session(client, fake_repo):
    member = _member(fake_repo, 11, 1, permissions=["dashboard.read"], mailbox_ids=[1])
    headers = _header(member)
    assert client.get("/api/dashboard/summary", headers=headers).status_code == 200

    disabled = client.post(
        "/api/hotel/members/11/disable", headers=_header(fake_repo.get_user_by_id(2))
    )
    assert disabled.status_code == 200
    assert disabled.json()["session_revoked"] is True

    # Le jeton déjà émis est refusé : la portée de session a changé.
    assert client.get("/api/dashboard/summary", headers=headers).status_code == 401


# --- Petite connexion simulée pour `MailRepository` ------------------------

class _MailboxDb:
    """Connexion simulée : ne sert qu'à `MailRepository.list()`/`granted_mailbox_ids`."""

    def __init__(self, rows, grants):
        self._rows = rows
        self._grants = grants

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self, **_kwargs):
        return _MailboxCursor(self)


class _MailboxCursor:
    def __init__(self, database: _MailboxDb):
        self._database = database
        self._rows: list = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql: str, params: tuple = ()) -> None:
        statement = " ".join(sql.split())
        if "FROM user_mailboxes" in statement:
            self._rows = [
                (mailbox_id,)
                for mailbox_id in sorted(self._database._grants.get(params[0], set()))
            ]
        elif "FROM mailboxes" in statement:
            self._rows = [row for row in self._database._rows if row["org_id"] == params[0]]
        else:
            raise AssertionError(f"Requête non simulée : {statement}")

    def fetchall(self):
        return list(self._rows)


# --- Invitations Workspace : salarié / collaborateur externe (migration 009) ---
#
# Deux profils : un **salarié** (prénom + nom + adresse personnelle ; login
# `prenom.nom@domaine-de-l-hôtel` résolu côté serveur, invitation envoyée à
# l'adresse personnelle) et un **collaborateur externe** (adresse = login =
# destination, durée positive exigée, accès qui expire à l'échéance).

_FERNET_KEY = Fernet.generate_key()


class _FakeStalwart:
    """Provisionneur Stalwart simulé (création de compte idempotente)."""

    def __init__(self):
        self.accounts: dict[str, str] = {}
        self.fail = False

    async def ensure_account(
        self, address, password, *, description=None, reset_password=False, expected_id=None
    ):
        if self.fail:
            raise RuntimeError("Stalwart indisponible")
        current = self.accounts.get(address)
        if current is not None and (expected_id is None or current != expected_id):
            raise AccountConflict(address)
        current = current or f"id-{address}"
        self.accounts[address] = current
        return current

    async def identify_account(self, address, password):
        return None


def _fake_stalwart(provisioner):
    """Rend un `stalwart_provisioner()` de remplacement (sans configuration réelle)."""

    @asynccontextmanager
    async def _ctx():
        yield provisioner

    return _ctx


def test_staff_invitation_targets_the_personal_address_and_keeps_the_pro_login(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    resp = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "staff",
            "email": "Camille.Dupont@gmail.com",
            "first_name": "Camille",
            "last_name": "Dupont",
            "permissions": ["mail.read"],
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == "staff"
    # `email`/`login` = login du compte ; `delivery_email` = adresse personnelle.
    assert body["email"] == "camille.dupont@hotel-a.localhost"
    assert body["login"] == "camille.dupont@hotel-a.localhost"
    assert body["delivery_email"] == "camille.dupont@gmail.com"

    # L'invitation part **uniquement** vers l'adresse personnelle et rappelle le login pro.
    assert fake_repo.outbox[0]["to_address"] == "camille.dupont@gmail.com"
    assert "camille.dupont@hotel-a.localhost" in fake_repo.outbox[0]["body"]

    token = _outbox_token(fake_repo)
    accepted = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Camille Dupont"},
    )
    assert accepted.status_code == 201
    # La connexion se fait avec le **login professionnel**, pas l'adresse personnelle.
    assert accepted.json()["user"]["email"] == "camille.dupont@hotel-a.localhost"
    stored = fake_repo.get_user_by_email("camille.dupont@hotel-a.localhost")
    # Un salarié n'a pas d'échéance : accès sans terme.
    assert stored["access_expires_at"] is None


def test_staff_login_resolves_accents_and_composed_names(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "staff",
            "email": "lea.perso@gmail.com",
            "first_name": "Léa",
            "last_name": "Le Gall",
        },
    ).json()
    # Accents retirés, espace du nom composé remplacé par un tiret.
    assert created["login"] == "lea.le-gall@hotel-a.localhost"


def test_staff_homonym_login_is_auto_suffixed(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    payload = {"kind": "staff", "first_name": "Léa", "last_name": "Le Gall"}

    first = client.post(
        "/api/hotel/invitations", headers=admin, json={**payload, "email": "a@gmail.com"}
    ).json()
    second = client.post(
        "/api/hotel/invitations", headers=admin, json={**payload, "email": "b@gmail.com"}
    ).json()
    assert first["login"] == "lea.le-gall@hotel-a.localhost"
    assert second["login"] == "lea.le-gall2@hotel-a.localhost"


def test_staff_explicit_login_already_taken_is_refused_with_a_variant(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    # « direction » porte déjà un compte : on refuse en proposant la variante libre.
    resp = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "staff",
            "email": "doublon@gmail.com",
            "first_name": "Direction",
            "last_name": "Bis",
            "login_local_part": "direction",
        },
    )
    assert resp.status_code == 409
    assert "direction2@hotel-a.localhost" in resp.json()["detail"]


def test_external_invitation_requires_a_positive_duration(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    missing = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={"kind": "external", "email": "presta@agence.fr"},
    )
    assert missing.status_code == 422
    negative = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={"kind": "external", "email": "presta@agence.fr", "duration_days": -1},
    )
    assert negative.status_code == 422


def test_new_invitation_requires_an_explicit_kind(client, fake_repo):
    """Revue B — `kind` est **obligatoire** à la création (nouvelle invitation)."""
    admin = _header(fake_repo.get_user_by_id(2))
    resp = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={"email": "sans-type@hotel-a.localhost", "duration_days": 30},
    )
    assert resp.status_code == 422
    # Message lisible rappelant les deux types possibles.
    assert "sala" in resp.json()["detail"].lower()
    # Rien n'est écrit ni envoyé.
    assert fake_repo.invitations == {}
    assert fake_repo.outbox == []


def test_external_duration_beyond_the_bound_is_refused_before_sending(client, fake_repo):
    """Revue C — durée (jours + mois validés **ensemble**) bornée ⇒ 422, sans envoi.

    La borne est ~2 ans : les mois comptent pour 30 jours. `24 mois + 11 jours`
    (= 731 j) dépasse `MAX_ACCESS_DURATION_DAYS`, donc rien n'est écrit ni envoyé.
    """
    admin = _header(fake_repo.get_user_by_id(2))
    resp = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "external",
            "email": "trop-long@agence.fr",
            "duration_months": 24,
            "duration_days": 11,
        },
    )
    assert resp.status_code == 422
    assert "2 ans" in resp.json()["detail"]
    assert fake_repo.invitations == {}
    assert fake_repo.outbox == []


def test_external_duration_mixing_months_and_days_is_accepted(client, fake_repo):
    """Revue C — une durée qui **combine** mois calendaires et jours reste acceptée."""
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "external",
            "email": "mixte@agence.fr",
            "duration_months": 1,
            "duration_days": 15,
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert body["duration_months"] == 1
    assert body["duration_days"] == 15


def test_duration_bound_constants():
    """Revue C — la borne est **documentée** et appliquée (jours + mois ensemble)."""
    assert invitations.duration_error(730, 0) is None  # exactement la borne
    assert invitations.duration_error(731, 0) is not None
    assert invitations.duration_error(10, 24) is None  # 24×30 + 10 = 730
    assert invitations.duration_error(11, 24) is not None  # 731 ⇒ hors borne
    assert invitations.duration_error(0, 0) is not None  # durée positive exigée


def test_access_expiry_clamps_month_end_and_combines_months_and_days():
    """Revue C — l'échéance borne la fin de mois et combine mois + jours."""
    start = datetime(2026, 1, 31, 12, 0, tzinfo=timezone.utc)
    # 31 janvier + 1 mois → 28 février (clamp), puis + 10 jours → 10 mars.
    assert invitations.access_expiry(10, 1, start=start) == datetime(
        2026, 3, 10, 12, 0, tzinfo=timezone.utc
    )
    # Aucune durée ⇒ accès sans terme.
    assert invitations.access_expiry(0, 0, start=start) is None


def test_smtp_timeout_is_bounded(monkeypatch):
    """Revue D — le délai d'attente SMTP est **borné** et lisible à l'appel."""
    monkeypatch.setenv("SMTP_TIMEOUT_SECONDS", "3")
    assert mailer.smtp_timeout() == 3.0
    monkeypatch.setenv("SMTP_TIMEOUT_SECONDS", "0")
    assert mailer.smtp_timeout() == 1.0  # plancher : jamais nul
    monkeypatch.delenv("SMTP_TIMEOUT_SECONDS", raising=False)
    assert mailer.smtp_timeout() == 15.0


def test_external_invitation_expires_and_blocks_login_and_open_sessions(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))
    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "external",
            "email": "Presta@Agence.fr",
            "permissions": ["dashboard.read"],
            "duration_days": 3,
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert body["kind"] == "external"
    # Adresse = destination **et** login ; aucune boîte mail n'est créée.
    assert body["email"] == "presta@agence.fr"
    assert body["login"] == "presta@agence.fr"
    assert body["delivery_email"] == "presta@agence.fr"
    assert body["duration_days"] == 3
    assert fake_repo.count_org_mailboxes(1) == 3
    assert fake_repo.outbox[0]["to_address"] == "presta@agence.fr"

    token = _outbox_token(fake_repo)
    accepted = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Presta"},
    )
    assert accepted.status_code == 201
    stored = fake_repo.get_user_by_email("presta@agence.fr")
    # L'échéance est calculée **à l'activation**, pas à la création.
    assert stored["access_expires_at"] is not None
    assert stored["access_expires_at"] > datetime.now(timezone.utc)

    headers = _header(stored)
    assert client.get("/api/auth/me", headers=headers).status_code == 200

    # Échéance atteinte : la connexion **et** les requêtes de la session ouverte
    # sont refusées, sans attendre une reconnexion.
    stored["access_expires_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    refused = client.post(
        "/api/auth/login",
        json={"email": "presta@agence.fr", "password": "motdepasse"},
    )
    assert refused.status_code == 403


def test_invitation_preview_shows_recipient_and_login_without_writing(client, fake_repo):
    admin = _header(fake_repo.get_user_by_id(2))

    staff = client.post(
        "/api/hotel/invitations/preview",
        headers=admin,
        json={
            "kind": "staff",
            "email": "lea.perso@gmail.com",
            "first_name": "Léa",
            "last_name": "Le Gall",
        },
    )
    assert staff.status_code == 200
    assert staff.json() == {
        "kind": "staff",
        "recipient": "lea.perso@gmail.com",
        "login": "lea.le-gall@hotel-a.localhost",
        "login_local_part": "lea.le-gall",
        "adjusted": False,
    }

    external = client.post(
        "/api/hotel/invitations/preview",
        headers=admin,
        json={"kind": "external", "email": "presta@agence.fr"},
    )
    assert external.status_code == 200
    assert external.json()["recipient"] == external.json()["login"] == "presta@agence.fr"

    # Un aperçu n'écrit rien : aucune invitation, aucun envoi.
    assert fake_repo.invitations == {}
    assert fake_repo.outbox == []


def test_staff_invitation_can_provision_a_mailbox(client, fake_repo, monkeypatch):
    provisioner = _FakeStalwart()
    monkeypatch.setattr(hotel_router, "stalwart_provisioner", _fake_stalwart(provisioner))
    monkeypatch.setattr(hotel_router, "get_mail_cipher", lambda: Fernet(_FERNET_KEY))
    fake_repo.orgs[1]["mailbox_quota"] = 10
    admin = _header(fake_repo.get_user_by_id(2))

    created = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "staff",
            "email": "camille@gmail.com",
            "first_name": "Camille",
            "last_name": "Dupont",
            "create_mailbox": True,
        },
    )
    assert created.status_code == 201
    mailbox = next(
        box
        for box in fake_repo.list_org_mailboxes(1)
        if box["address"] == "camille.dupont@hotel-a.localhost"
    )
    # La boîte provisionnée est rattachée à l'invitation et confirmée avant l'envoi.
    assert mailbox["id"] in created.json()["mailbox_ids"]
    assert "camille.dupont@hotel-a.localhost" in provisioner.accounts
    assert fake_repo.outbox[0]["to_address"] == "camille@gmail.com"


def test_staff_invitation_refuses_when_the_quota_is_full(client, fake_repo, monkeypatch):
    provisioner = _FakeStalwart()
    monkeypatch.setattr(hotel_router, "stalwart_provisioner", _fake_stalwart(provisioner))
    monkeypatch.setattr(hotel_router, "get_mail_cipher", lambda: Fernet(_FERNET_KEY))
    fake_repo.orgs[1]["mailbox_quota"] = 3  # déjà 3 boîtes
    admin = _header(fake_repo.get_user_by_id(2))

    resp = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "staff",
            "email": "camille@gmail.com",
            "first_name": "Camille",
            "last_name": "Dupont",
            "create_mailbox": True,
        },
    )
    assert resp.status_code == 409
    # Rien n'est envoyé, aucune invitation, aucune boîte créée.
    assert fake_repo.outbox == []
    assert fake_repo.invitations == {}
    assert fake_repo.count_org_mailboxes(1) == 3


def test_staff_invitation_refuses_when_stalwart_fails(client, fake_repo, monkeypatch):
    provisioner = _FakeStalwart()
    provisioner.fail = True
    monkeypatch.setattr(hotel_router, "stalwart_provisioner", _fake_stalwart(provisioner))
    monkeypatch.setattr(hotel_router, "get_mail_cipher", lambda: Fernet(_FERNET_KEY))
    fake_repo.orgs[1]["mailbox_quota"] = 10
    admin = _header(fake_repo.get_user_by_id(2))

    resp = client.post(
        "/api/hotel/invitations",
        headers=admin,
        json={
            "kind": "staff",
            "email": "camille@gmail.com",
            "first_name": "Camille",
            "last_name": "Dupont",
            "create_mailbox": True,
        },
    )
    assert resp.status_code == 502
    assert fake_repo.outbox == []
    assert fake_repo.invitations == {}


# --- Expéditeur d'invitation par organisation (Brevo SMTP) ------------------
def _capture_senders(monkeypatch) -> list:
    """Enveloppe `mailer.deliver` pour relever l'expéditeur **résolu côté serveur**.

    Le mode `outbox` ne stocke pas l'expéditeur : c'est l'argument passé à
    `deliver` qui porte le choix, on l'observe donc au passage.
    """
    captured: list = []
    original = mailer.deliver

    def wrapped(repo, to_address, subject, body, *, sender=None):
        captured.append(sender)
        return original(repo, to_address, subject, body, sender=sender)

    monkeypatch.setattr(mailer, "deliver", wrapped)
    return captured


def test_sender_defaults_to_the_historical_address(monkeypatch):
    """Un hôtel **non activé** garde l'expéditeur historique de la configuration."""
    monkeypatch.delenv("INVITE_SENDER_DOMAINS", raising=False)
    monkeypatch.delenv("SMTP_FROM", raising=False)
    assert (
        mailer.sender_for_org({"domain": "hotel-a.localhost"})
        == "invitations@pierre-ai.fr"
    )
    # Sans organisation du tout, même repli (mode `outbox` de la config actuelle).
    assert mailer.sender_for_org(None) == "invitations@pierre-ai.fr"


def test_sender_uses_the_activated_domain_and_local_part(monkeypatch):
    """Un hôtel **explicitement activé** envoie sous `<partie-locale>@<domaine>`."""
    monkeypatch.setenv("INVITE_SENDER_DOMAINS", "hotel-pilote.pierre-ai.fr")
    monkeypatch.delenv("INVITE_SENDER_LOCAL_PART", raising=False)
    assert (
        mailer.sender_for_org({"domain": "hotel-pilote.pierre-ai.fr"})
        == "invitations@hotel-pilote.pierre-ai.fr"
    )
    # Un domaine **non listé** retombe sur l'expéditeur historique.
    assert (
        mailer.sender_for_org({"domain": "hotel-a.localhost"})
        == "invitations@pierre-ai.fr"
    )


def test_every_invitation_path_uses_the_hotel_sender(
    client, fake_repo, admin_user, monkeypatch
):
    """Les **trois parcours** d'un hôtel activé partent sous son adresse autorisée.

    Premier admin (console Pierre), invitation d'équipe (espace hôtel) et relance :
    tous résolvent l'expéditeur côté serveur à partir de l'organisation.
    """
    monkeypatch.setenv("INVITE_SENDER_DOMAINS", "hotel-a.localhost")
    senders = _capture_senders(monkeypatch)
    expected = "invitations@hotel-a.localhost"

    # 1) Invitation du **premier admin** → organizations.invite_member.
    assert client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={
            "email": "premier-admin@hotel-a.localhost",
            "full_name": "Premier Admin",
            "org_role": "admin",
        },
    ).status_code == 201

    # 2) Invitation d'**équipe** → hotel.create_invitation.
    created = client.post(
        "/api/hotel/invitations",
        headers=_header(fake_repo.get_user_by_id(2)),
        json=_external("equipe@hotel-a.localhost"),
    )
    assert created.status_code == 201

    # 3) **Relance** → hotel.resend_invitation.
    assert client.post(
        f"/api/hotel/invitations/{created.json()['id']}/resend",
        headers=_header(fake_repo.get_user_by_id(2)),
    ).status_code == 200

    assert senders == [expected, expected, expected]


def test_invitation_senders_are_isolated_between_hotels(client, fake_repo, monkeypatch):
    """Une invitation de l'hôtel A n'utilise que **son** expéditeur autorisé.

    A est activé (sa propre adresse) ; B ne l'est pas (expéditeur historique) :
    aucun hôtel ne peut envoyer sous l'identité d'un autre.
    """
    monkeypatch.setenv("INVITE_SENDER_DOMAINS", "hotel-a.localhost")
    senders = _capture_senders(monkeypatch)
    admin_a = fake_repo.get_user_by_id(2)  # direction@hotel-a.localhost
    admin_b = _member(
        fake_repo, 20, 2, org_role="admin", email="direction@resto-b.localhost"
    )

    assert client.post(
        "/api/hotel/invitations",
        headers=_header(admin_a),
        json=_external("nouveau@hotel-a.localhost"),
    ).status_code == 201
    assert client.post(
        "/api/hotel/invitations",
        headers=_header(admin_b),
        json=_external("nouveau@resto-b.localhost"),
    ).status_code == 201

    assert senders == [
        "invitations@hotel-a.localhost",
        "invitations@pierre-ai.fr",
    ]


def test_starttls_context_validates_the_certificate():
    """Le contexte STARTTLS **valide** le certificat et le nom du relais."""
    import ssl

    context = mailer.starttls_context()
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_smtp_transport_selects_brevo_on_587_with_starttls(monkeypatch):
    """Brevo est sélectionnable par configuration : 587 + STARTTLS + login.

    L'expéditeur **résolu côté serveur** prime sur l'expéditeur historique ; le
    contexte STARTTLS est bien transmis (validation du certificat).
    """
    import ssl

    calls: dict = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            calls["host"] = host
            calls["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            calls["starttls"] = context

        def login(self, user, password):
            calls["login"] = (user, password)

        def send_message(self, message):
            calls["sender"] = message["From"]

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp-relay.brevo.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_STARTTLS", "1")
    monkeypatch.setenv("SMTP_USER", "brevo-user")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")

    mailer._send_smtp(
        "dest@example.com",
        "Sujet",
        "Corps",
        sender="invitations@hotel-pilote.pierre-ai.fr",
    )

    assert calls["host"] == "smtp-relay.brevo.com"
    assert calls["port"] == 587
    assert calls["sender"] == "invitations@hotel-pilote.pierre-ai.fr"
    assert isinstance(calls["starttls"], ssl.SSLContext)
    assert calls["starttls"].verify_mode == ssl.CERT_REQUIRED
    assert calls["login"] == ("brevo-user", "secret")
