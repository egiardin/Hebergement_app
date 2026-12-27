"""Tests — Section 4 : Admin & Impersonation."""
import re

from app import access
from app.main import app as fastapi_app
from app.routers import mail as mail_router
from app.security import create_access_token
from app.mailer import hash_token


def _header(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def _member(repo, user_id, org_id, *, org_role="member", permissions=(), mailbox_ids=(), email=None):
    """Ajoute un collaborateur au faux dépôt (mêmes champs qu'une session résolue)."""
    org = repo.get_org(org_id) or {}
    user = {
        "id": user_id,
        "email": email or f"user{user_id}@org{org_id}.localhost",
        "full_name": f"Collaborateur {user_id}",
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
    repo.grants[user_id] = set(mailbox_ids)
    repo.user_permissions[user_id] = set(permissions)
    return user


def _outbox_token(repo, index: int = -1) -> str:
    """Extrait le jeton du lien d'activation déposé dans la boîte de capture.

    Le canal `outbox` est la boîte de capture des tests : le lien y est écrit en
    clair (comme le ferait un vrai e-mail), jamais renvoyé par l'API.
    """
    body = repo.outbox[index]["body"]
    match = re.search(r"/invitation/(\S+)", body)
    assert match is not None, "lien d'activation introuvable dans la boîte de capture"
    return match.group(1)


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


def test_create_user_invites_without_password_or_secret(client, admin_user, fake_repo):
    """Créer un compte = l'**inviter** : aucun mot de passe, aucun jeton renvoyé."""
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={
            "email": "reception@hotel-a.localhost",
            "full_name": "Réception Hôtel A",
            "mailbox_ids": [1],
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] == "reception@hotel-a.localhost"
    assert body["mailbox_ids"] == [1]
    assert body["state"] == "pending"
    # L'opérateur ne reçoit **aucun** secret d'activation : seul le statut d'envoi.
    assert "invitation_url" not in body
    assert "token" not in body
    assert body["delivery"]["status"] == "captured"
    # Le compte n'existe pas encore : il naîtra à l'acceptation.
    assert fake_repo.get_user_by_email("reception@hotel-a.localhost") is None
    # Le jeton n'existe en clair que dans le canal d'envoi (boîte de capture) ;
    # la base n'en garde que l'empreinte hachée.
    invitation = next(iter(fake_repo.invitations.values()))
    assert invitation["token_hash"] == hash_token(_outbox_token(fake_repo))


def test_create_user_rejects_duplicate_email(client, admin_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={"email": "direction@hotel-a.localhost", "full_name": "Dup"},
    )
    assert resp.status_code == 409


def test_create_user_rejects_foreign_mailbox(client, admin_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(admin_user),
        json={
            "email": "x@hotel-a.localhost",
            "full_name": "X",
            "mailbox_ids": [9],
        },
    )
    assert resp.status_code == 422


def test_create_user_requires_admin(client, client_user):
    resp = client.post(
        "/api/admin/organizations/1/users",
        headers=_header(client_user),
        json={"email": "y@hotel-a.localhost", "full_name": "Y"},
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


# --- Console Administration Pierre : organisations -------------------------
# Pierre est modélisée comme une **organisation ordinaire** : mêmes routes, mêmes
# règles. Le créateur d'une organisation ne reçoit **aucun** rattachement.


def test_list_organizations_includes_the_state(client, admin_user):
    resp = client.get("/api/admin/organizations", headers=_header(admin_user))
    assert resp.status_code == 200
    assert all(org["status"] == "active" for org in resp.json())


def test_create_organization_grants_no_automatic_attachment(client, admin_user, fake_repo):
    users_before = set(fake_repo.users_by_id)
    grants_before = {uid: set(ids) for uid, ids in fake_repo.grants.items()}

    resp = client.post(
        "/api/admin/organizations",
        headers=_header(admin_user),
        json={"name": "Pierre", "domain": "pierre-ai.fr", "plan": "heberge"},
    )
    assert resp.status_code == 201
    org = resp.json()
    assert org["status"] == "active"
    assert org["domain"] == "pierre-ai.fr"

    # Le créateur ne reçoit ni compte, ni boîte : l'accès se donne ensuite.
    assert set(fake_repo.users_by_id) == users_before
    assert {uid: set(ids) for uid, ids in fake_repo.grants.items()} == grants_before
    # L'acte est journalisé : acteur, organisation, action.
    assert any(
        event["action"] == "organization_created" and event["org_id"] == org["id"]
        for event in fake_repo.access_events
    )


def test_create_organization_normalizes_domain_and_rejects_invalid(client, admin_user):
    ok = client.post(
        "/api/admin/organizations",
        headers=_header(admin_user),
        json={"name": "Nouveau", "domain": "https://Nouveau.Example.fr/", "plan": "analyse"},
    )
    assert ok.status_code == 201
    assert ok.json()["domain"] == "nouveau.example.fr"

    bad = client.post(
        "/api/admin/organizations",
        headers=_header(admin_user),
        json={"name": "Bad", "domain": "pas un domaine", "plan": "analyse"},
    )
    assert bad.status_code == 422


def test_create_organization_rejects_a_duplicate_domain(client, admin_user):
    resp = client.post(
        "/api/admin/organizations",
        headers=_header(admin_user),
        json={"name": "Copie", "domain": "hotel-a.localhost", "plan": "heberge"},
    )
    assert resp.status_code == 409


def test_update_organization_and_reject_a_foreign_domain(client, admin_user, fake_repo):
    updated = client.put(
        "/api/admin/organizations/2",
        headers=_header(admin_user),
        json={"name": "Resto B (rénové)", "domain": "resto-b.localhost", "plan": "heberge"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Resto B (rénové)"
    assert updated.json()["plan"] == "heberge"
    assert any(
        event["action"] == "organization_updated" and event["org_id"] == 2
        for event in fake_repo.access_events
    )

    conflict = client.put(
        "/api/admin/organizations/2",
        headers=_header(admin_user),
        json={"name": "Resto B", "domain": "hotel-a.localhost", "plan": "analyse"},
    )
    assert conflict.status_code == 409


def test_update_or_archive_unknown_organization(client, admin_user):
    assert (
        client.put(
            "/api/admin/organizations/999",
            headers=_header(admin_user),
            json={"name": "X", "domain": "x.localhost", "plan": "analyse"},
        ).status_code
        == 404
    )
    assert client.post(
        "/api/admin/organizations/999/archive", headers=_header(admin_user)
    ).status_code == 404


# --- Invitation du premier administrateur ----------------------------------


def test_invite_the_first_admin_of_an_organization(client, admin_user, fake_repo):
    resp = client.post(
        "/api/admin/organizations/1/invitations",
        headers=_header(admin_user),
        json={"email": "Patron@hotel-a.localhost", "full_name": "Patron"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] == "patron@hotel-a.localhost"  # normalisée
    assert body["org_role"] == "admin"
    assert body["state"] == "pending"
    assert body["delivery"]["status"] == "captured"
    # Aucun secret d'activation renvoyé à l'opérateur.
    assert "invitation_url" not in body
    # Le rôle visé est porté par l'invitation, pas par un rattachement.
    invitation = next(iter(fake_repo.invitations.values()))
    assert invitation["org_role"] == "admin"
    # Seule l'empreinte (sha256) du jeton est stockée, jamais le jeton en clair.
    assert invitation["token_hash"] == hash_token(_outbox_token(fake_repo))


def test_accepting_the_admin_invitation_creates_a_hotel_admin(client, admin_user, fake_repo):
    client.post(
        "/api/admin/organizations/1/invitations",
        headers=_header(admin_user),
        json={"email": "patron@hotel-a.localhost", "full_name": "Patron"},
    )
    token = _outbox_token(fake_repo)

    accepted = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "motdepasse", "full_name": "Patron"},
    )
    assert accepted.status_code == 201
    user = accepted.json()["user"]
    assert user["org_role"] == "admin"
    # Un administrateur d'hôtel tire ses droits de son rôle : rien n'est stocké.
    assert set(user["permissions"]) == set(access.ALL_PERMISSIONS)
    assert user["hotel_admin"] is True
    assert user["landing"] == "/dashboard"

    # Le jeton est à **usage unique** : une seconde acceptation est refusée.
    replay = client.post(
        f"/api/invitations/{token}/accept",
        json={"password": "autre-motdepasse", "full_name": "Patron"},
    )
    assert replay.status_code in (404, 409, 410)


def test_invite_unknown_organization(client, admin_user):
    resp = client.post(
        "/api/admin/organizations/999/invitations",
        headers=_header(admin_user),
        json={"email": "x@nowhere.localhost"},
    )
    assert resp.status_code == 404


# --- Archivage / réactivation (réversible) ---------------------------------


def test_archive_then_reactivate_is_reversible(client, admin_user, fake_repo):
    archived = client.post(
        "/api/admin/organizations/1/archive", headers=_header(admin_user)
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert archived.json()["archived_at"] is not None
    # Rien n'est supprimé : l'état seul change, les comptes et boîtes restent.
    assert fake_repo.get_org(1)["status"] == "archived"
    assert any(
        event["action"] == "organization_archived" for event in fake_repo.access_events
    )

    # Idempotent : réarchiver ne change rien.
    again = client.post("/api/admin/organizations/1/archive", headers=_header(admin_user))
    assert again.status_code == 200
    assert again.json()["status"] == "archived"

    # Une organisation archivée refuse les nouvelles invitations.
    refused = client.post(
        "/api/admin/organizations/1/invitations",
        headers=_header(admin_user),
        json={"email": "collab@hotel-a.localhost"},
    )
    assert refused.status_code == 409

    reactivated = client.post(
        "/api/admin/organizations/1/reactivate", headers=_header(admin_user)
    )
    assert reactivated.status_code == 200
    assert reactivated.json()["status"] == "active"
    assert reactivated.json()["archived_at"] is None
    assert any(
        event["action"] == "organization_reactivated" for event in fake_repo.access_events
    )

    # Réactivée : l'invitation redevient possible.
    ok = client.post(
        "/api/admin/organizations/1/invitations",
        headers=_header(admin_user),
        json={"email": "collab@hotel-a.localhost"},
    )
    assert ok.status_code == 201


# --- Permissions par module (console Administration Pierre) -----------------
# Constat de revue 4 : Pierre affiche et règle les permissions d'un **membre**,
# en réutilisant le catalogue et le service existants. Les droits d'un
# administrateur d'hôtel, eux, **dérivent de son rôle** (non réglables ici).


def test_organization_access_exposes_catalog_and_effective_permissions(
    client, admin_user, fake_repo
):
    _member(fake_repo, 40, 1, permissions=["dashboard.read"])
    _member(fake_repo, 41, 1, org_role="admin")

    body = client.get(
        "/api/admin/organizations/1/access", headers=_header(admin_user)
    ).json()

    assert {entry["key"] for entry in body["catalog"]} == set(access.DELEGABLE_PERMISSIONS)
    assert body["permission_labels"]["dashboard.read"] == "Consulter le Dashboard"

    member = next(u for u in body["users"] if u["id"] == 40)
    assert member["permissions"] == ["dashboard.read"]  # droits explicites
    assert member["effective_permissions"] == ["dashboard.read"]  # droits effectifs

    hotel_admin = next(u for u in body["users"] if u["id"] == 41)
    # Droits dérivés du rôle : rien n'est stocké, tout est effectif.
    assert hotel_admin["permissions"] == []
    assert set(hotel_admin["effective_permissions"]) == set(access.ALL_PERMISSIONS)


def test_set_member_permissions_takes_effect_on_an_open_session(
    client, admin_user, fake_repo
):
    member = _member(
        fake_repo, 40, 1, permissions=["dashboard.read", "documents.read"]
    )
    headers = _header(member)
    assert client.get("/api/documents", headers=headers).status_code == 200

    # Pierre retire le droit Documents, alors que la session est **déjà ouverte**.
    resp = client.put(
        "/api/admin/users/40/access",
        headers=_header(admin_user),
        json={"permissions": ["dashboard.read"], "mailbox_ids": []},
    )
    assert resp.status_code == 200
    assert resp.json()["effective_now"] is True

    # Le retrait prend effet à la requête suivante, sans reconnexion ; le droit
    # conservé reste actif.
    assert client.get("/api/documents", headers=headers).status_code == 403
    assert client.get("/api/dashboard/summary", headers=headers).status_code == 200

    # L'acte est journalisé (acteur, action, cible).
    assert any(
        event["action"] == "permissions_updated"
        and event["actor_user_id"] == admin_user["id"]
        and event["target_user_id"] == 40
        for event in fake_repo.access_events
    )


def test_set_permissions_refuses_a_hotel_admin(client, admin_user, fake_repo):
    """Les droits d'un admin d'hôtel relèvent de son rôle : refus explicite (403)."""
    _member(fake_repo, 41, 1, org_role="admin")
    resp = client.put(
        "/api/admin/users/41/access",
        headers=_header(admin_user),
        json={"permissions": ["dashboard.read"], "mailbox_ids": []},
    )
    assert resp.status_code == 403


def test_set_permissions_refuses_a_mailbox_of_another_organization(
    client, admin_user, fake_repo
):
    _member(fake_repo, 40, 1)
    resp = client.put(
        "/api/admin/users/40/access",
        headers=_header(admin_user),
        json={"permissions": ["dashboard.read"], "mailbox_ids": [9]},  # boîte du Resto B
    )
    assert resp.status_code == 422


def test_set_permissions_rejects_an_unknown_permission(client, admin_user, fake_repo):
    _member(fake_repo, 40, 1)
    resp = client.put(
        "/api/admin/users/40/access",
        headers=_header(admin_user),
        json={"permissions": ["root.everything"], "mailbox_ids": []},
    )
    assert resp.status_code == 422


# --- Rôles et permissions ---------------------------------------------------


def test_promote_a_member_to_hotel_admin(client, admin_user, fake_repo):
    _member(fake_repo, 30, 1)
    resp = client.put(
        "/api/admin/users/30/org-role",
        headers=_header(admin_user),
        json={"org_role": "admin"},
    )
    assert resp.status_code == 200
    assert resp.json()["org_role"] == "admin"


def test_the_last_hotel_admin_cannot_be_demoted(client, admin_user, fake_repo):
    # Le client (id 2) est le seul administrateur de l'hôtel 1.
    resp = client.put(
        "/api/admin/users/2/org-role",
        headers=_header(admin_user),
        json={"org_role": "member"},
    )
    assert resp.status_code == 409


# --- Isolation inter-organisations -----------------------------------------


def test_cannot_attach_a_mailbox_from_another_organization(client, admin_user, fake_repo):
    _member(fake_repo, 20, 2)  # collaborateur du Resto B
    resp = client.put(
        "/api/admin/users/20/mailboxes",
        headers=_header(admin_user),
        json={"mailbox_ids": [1]},  # boîte de l'Hôtel A
    )
    assert resp.status_code == 422


class _MailDb:
    """Connexion simulée pour `MailRepository.list()` (aucun JMAP contacté)."""

    def __init__(self, rows, grants):
        self._rows = rows
        self._grants = grants

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def cursor(self, **_kwargs):
        return _MailCursor(self)


class _MailCursor:
    def __init__(self, database):
        self._database = database
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=()):
        statement = " ".join(sql.split())
        if "FROM user_mailboxes" in statement:
            self._rows = [
                (mid,)
                for mid in sorted(self._database._grants.get(params[0], set()))
            ]
        elif "FROM mailboxes" in statement:
            self._rows = [row for row in self._database._rows if row["org_id"] == params[0]]
        else:
            raise AssertionError(f"Requête non simulée : {statement}")

    def fetchall(self):
        return list(self._rows)


_CLIENT_MAILBOXES = [
    {
        "id": 1,
        "org_id": 1,
        "address": "contact@hotel-a.localhost",
        "display_name": "Réception",
        "color_tag": "#18181b",
        "signature_html": "",
        "signature_photo_file_id": None,
        "stalwart_principal": "contact@hotel-a.localhost",
        "credentials_encrypted": "x",
        "is_default": True,
    },
    {
        "id": 2,
        "org_id": 1,
        "address": "direction@hotel-a.localhost",
        "display_name": "Direction",
        "color_tag": "#18181b",
        "signature_html": "",
        "signature_photo_file_id": None,
        "stalwart_principal": "direction@hotel-a.localhost",
        "credentials_encrypted": "x",
        "is_default": False,
    },
]


def test_impersonating_assistance_cannot_read_the_client_mailboxes(client, admin_user):
    """Une session d'assistance ne lit **que** les boîtes rattachées à son login.

    L'admin Pierre n'a aucun rattachement dans l'hôtel : il administre les clients
    (routes `/api/admin`) mais ne voit aucune de leurs boîtes, même privilégié.
    """
    token = create_access_token(admin_user, org_id=1, impersonating=True)
    db = _MailDb(rows=_CLIENT_MAILBOXES, grants={})
    fastapi_app.dependency_overrides[mail_router.get_db] = lambda: db
    try:
        resp = client.get(
            "/api/mail/accounts", headers={"Authorization": f"Bearer {token}"}
        )
    finally:
        fastapi_app.dependency_overrides.pop(mail_router.get_db, None)
    assert resp.status_code == 200
    assert resp.json() == []


def test_platform_admin_only_sees_explicitly_granted_boxes():
    """Le cumul « admin global + boîte attribuée » ne donne pas les boîtes des clients."""
    # Aucune boîte rattachée : même privilégié, zéro boîte visible.
    empty = _MailDb(rows=_CLIENT_MAILBOXES, grants={})
    repository = mail_router.MailRepository(
        empty, 1, user_id=1, permissions=list(access.ALL_PERMISSIONS), privileged=True
    )
    assert repository.list() == []

    # Une seule boîte attribuée : c'est la seule visible.
    granted = _MailDb(rows=_CLIENT_MAILBOXES, grants={1: {2}})
    repository = mail_router.MailRepository(
        granted, 1, user_id=1, permissions=list(access.ALL_PERMISSIONS), privileged=True
    )
    assert [row["id"] for row in repository.list()] == [2]


# --- Raccordement du super-admin à l'organisation Pierre (constat 5) --------
# La commande opérateur `fixtures admin` rattache le **login déployé** à
# l'organisation Pierre (une organisation ordinaire) et à **sa** boîte explicite.
# Le **même** login sert alors aux deux usages — administrer les clients
# (`/api/admin`) et lire **sa** boîte Pierre — sans jamais les confondre ni
# recevoir de rattachement automatique.

_PIERRE_ORG = {
    "id": 3,
    "name": "Pierre",
    "domain": "pierre-ai.fr",
    "plan": "heberge",
    "status": "active",
    "archived_at": None,
}

_PIERRE_MAILBOX = {
    "id": 50,
    "org_id": 3,
    "address": "contact@pierre-ai.fr",
    "display_name": "Contact Pierre",
    "color_tag": "#18181b",
    "signature_html": "",
    "signature_photo_file_id": None,
    "stalwart_principal": "contact@pierre-ai.fr",
    "credentials_encrypted": "x",
    "is_default": True,
}


def _bind_pierre_login(repo, admin_user):
    """Reproduit l'effet de `fixtures admin` : le **même** login rattaché à Pierre
    et à **sa** boîte explicite (aucun compte fabriqué, aucun mot de passe touché)."""
    repo.orgs[_PIERRE_ORG["id"]] = dict(_PIERRE_ORG)
    repo.org_mailboxes[_PIERRE_ORG["id"]] = [dict(_PIERRE_MAILBOX)]
    repo.add_user({**admin_user, "org_id": _PIERRE_ORG["id"]})
    repo.grants[admin_user["id"]] = {_PIERRE_MAILBOX["id"]}
    return repo


def test_the_pierre_login_administers_clients_and_reads_only_its_own_box(
    client, admin_user, fake_repo
):
    _bind_pierre_login(fake_repo, admin_user)
    headers = _header(admin_user)

    # 1) Le même login **administre les clients** (routes Pierre).
    orgs = client.get("/api/admin/organizations", headers=headers)
    assert orgs.status_code == 200
    assert _PIERRE_ORG["name"] in {org["name"] for org in orgs.json()}

    # 2) ...et **consulte sa** boîte Pierre, jamais celles d'un client, même en
    #    cumul « admin global + boîte attribuée » (le login ne voit que sa boîte).
    db = _MailDb(
        rows=[_PIERRE_MAILBOX, *_CLIENT_MAILBOXES],
        grants={admin_user["id"]: {_PIERRE_MAILBOX["id"]}},
    )
    repository = mail_router.MailRepository(
        db,
        _PIERRE_ORG["id"],
        user_id=admin_user["id"],
        permissions=list(access.ALL_PERMISSIONS),
        privileged=True,
    )
    assert [row["address"] for row in repository.list()] == ["contact@pierre-ai.fr"]


def test_the_pierre_login_cannot_be_granted_a_client_mailbox(client, admin_user, fake_repo):
    """La boîte explicite d'un client ne se rattache jamais au login Pierre (422)."""
    _bind_pierre_login(fake_repo, admin_user)
    resp = client.put(
        f"/api/admin/users/{admin_user['id']}/access",
        headers=_header(admin_user),
        json={"permissions": [], "mailbox_ids": [_CLIENT_MAILBOXES[0]["id"]]},
    )
    assert resp.status_code == 422


def test_impersonation_assistance_cannot_administrer_pierre(client, admin_user, fake_repo):
    """Une session d'assistance n'ouvre **jamais** `/api/admin` (403)."""
    _bind_pierre_login(fake_repo, admin_user)
    token = create_access_token(admin_user, org_id=_PIERRE_ORG["id"], impersonating=True)
    resp = client.get(
        "/api/admin/organizations", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403
