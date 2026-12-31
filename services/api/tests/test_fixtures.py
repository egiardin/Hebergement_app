"""Tests des fixtures T02 : jeu de données, ressources et corpus, hors réseau.

Un faux serveur JMAP (`httpx.MockTransport`) sert de session et d'API : on vérifie que
`corpus.seed` produit exactement les scénarios du cahier des charges, sans Stalwart réel.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import re
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

from app.services.stalwart_admin import (
    RELAY_ROUTE_DESCRIPTION,
    AccountConflict,
)
from fixtures import assets, corpus, dataset, mailboxes, pilot, settings

SESSION_URL = "http://jmap.test/jmap/session"
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
ACCOUNT = "acct"

SESSION = {
    "capabilities": {CORE: {"maxObjectsInGet": 500, "maxSizeUpload": 50_000_000}, MAIL: {}},
    "primaryAccounts": {MAIL: ACCOUNT},
    "apiUrl": "http://jmap.test/jmap/",
    "uploadUrl": "http://jmap.test/jmap/upload/{accountId}/",
    "downloadUrl": "http://jmap.test/jmap/download/{accountId}/{blobId}/{name}?accept={type}",
}


class FakeJmap:
    """Serveur JMAP minimal, avec un magasin de messages par compte."""

    def __init__(self) -> None:
        self.stores: dict[str, dict] = {}
        self.counter = 0
        self.uploads: list[tuple[str, int]] = []
        # Nombre de `Email/set` porteurs de `create` : sert à vérifier que le lot
        # volumineux regroupe ses écritures (T21) au lieu d'écrire message par message.
        self.email_set_creates = 0

    def store(self, address: str) -> dict:
        return self.stores.setdefault(
            address,
            {
                "folders": {
                    "inbox": {"id": f"{address}-inbox", "name": "Inbox", "role": "inbox"},
                    "drafts": {"id": f"{address}-drafts", "name": "Drafts", "role": "drafts"},
                },
                "emails": {},
            },
        )

    def _next_id(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"

    @staticmethod
    def _address(request: httpx.Request) -> str:
        header = request.headers.get("authorization", "")
        token = header.split(" ", 1)[1] if " " in header else ""
        try:
            user, _, _ = base64.b64decode(token).decode().partition(":")
        except Exception:  # noqa: BLE001 — identifiant illisible dans un test
            return "unknown"
        return user

    def messages(self, address: str) -> list[dict]:
        return list(self.store(address)["emails"].values())

    def _mailboxes(self, store: dict) -> list[dict]:
        return [*store["folders"].values()]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=SESSION)

        address = self._address(request)
        store = self.store(address)
        if "/upload/" in request.url.path:
            self.uploads.append((address, len(request.content)))
            return httpx.Response(
                200,
                json={
                    "accountId": ACCOUNT,
                    "blobId": self._next_id("blob"),
                    "type": request.headers.get("content-type", "application/octet-stream"),
                    "size": len(request.content),
                },
            )

        payload = json.loads(request.content)
        responses = []
        for method, arguments, call_id in payload["methodCalls"]:
            responses.append([method, self._dispatch(store, method, arguments), call_id])
        return httpx.Response(200, json={"methodResponses": responses})

    def _dispatch(self, store: dict, method: str, arguments: dict) -> dict:
        base = {"accountId": ACCOUNT}
        if method == "Mailbox/get":
            return {**base, "list": self._mailboxes(store)}
        if method == "Mailbox/set":
            created = {}
            for key, fields in (arguments.get("create") or {}).items():
                folder = {"id": self._next_id("label"), "name": fields["name"], "role": None}
                store["folders"][folder["id"]] = folder
                created[key] = {"id": folder["id"]}
            return {**base, "created": created}
        if method == "Email/query":
            mailbox = arguments["filter"]["inMailbox"]
            ids = [
                message_id
                for message_id, message in store["emails"].items()
                if message["mailboxIds"].get(mailbox)
            ]
            return {**base, "ids": ids, "queryState": "q"}
        if method == "Email/set":
            created, destroyed = {}, {}
            if arguments.get("create"):
                self.email_set_creates += 1
            for key, message in (arguments.get("create") or {}).items():
                message_id = self._next_id("mail")
                store["emails"][message_id] = message
                created[key] = {"id": message_id}
            for message_id in arguments.get("destroy") or []:
                store["emails"].pop(message_id, None)
                destroyed[message_id] = None
            return {**base, "created": created, "destroyed": destroyed}
        raise AssertionError(f"Méthode JMAP inattendue : {method}")


def _seed(bulk: int = 0):
    server = FakeJmap()

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(server.handler)) as http:
            return await corpus.seed(
                http, log=lambda *_: None, bulk=bulk, session_url=SESSION_URL
            )

    return server, asyncio.run(scenario())


# --- Jeu de données ----------------------------------------------------------------

def test_dataset_matches_specification():
    assert [org.name for org in dataset.ORGANIZATIONS] == ["Hôtel A", "Hôtel B"]
    assert len(dataset.HOTEL_A.mailboxes) == 3
    assert len(dataset.HOTEL_B.mailboxes) == 1
    assert dataset.mailbox_addresses() == [
        "contact@hotel-a.localhost",
        "reservations@hotel-a.localhost",
        "direction@hotel-a.localhost",
        "direction@hotel-b.localhost",
    ]
    assert dataset.CAPTURE_ADDRESS == "boite@capture.localhost"
    assert sum(mailbox.is_default for org in dataset.ORGANIZATIONS for mailbox in org.mailboxes) == 2


def test_build_message_sets_thread_and_body():
    message = corpus.build_message(
        mailbox_ids={"mb-inbox": True},
        sender=corpus.Contact("a@b.fr", "Alice"),
        to=[corpus.Contact("c@d.fr")],
        subject="Bonjour",
        text="texte",
        html="<p>html</p>",
        message_id="m1@pierre.localhost",
        in_reply_to=["m0@pierre.localhost"],
        keywords={"$draft": True},
    )
    assert message["keywords"] == {"$seen": True, "$draft": True}
    assert message["messageId"] == ["m1@pierre.localhost"]
    assert message["references"] == ["m0@pierre.localhost"]
    assert message["textBody"] == [{"partId": "text", "type": "text/plain"}]
    assert message["htmlBody"] == [{"partId": "html", "type": "text/html"}]
    assert message["bodyValues"]["html"] == {"value": "<p>html</p>"}


# --- Ressources binaires -----------------------------------------------------------

def test_banner_png_is_valid():
    png = assets.banner_png(8, 4)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png.endswith(b"IEND\xae\x42\x60\x82")


def test_contract_pdf_has_offsets():
    pdf = assets.contract_pdf()
    assert pdf.startswith(b"%PDF-1.4")
    assert pdf.rstrip().endswith(b"%%EOF")
    xref = pdf.index(b"xref\n0 ")
    header = pdf[xref:].split(b"\n")[1]
    assert header == b"0 6"


# --- Corpus ------------------------------------------------------------------------

def test_empty_mailbox_stays_empty():
    server, _ = _seed()
    assert server.messages("direction@hotel-a.localhost") == []


def test_identical_subjects_without_link():
    server, _ = _seed()
    invoices = [m for m in server.messages("contact@hotel-a.localhost") if m["subject"] == "Facture"]
    assert len(invoices) == 2
    assert all("references" not in message for message in invoices)
    assert {message["messageId"][0] for message in invoices} == {
        "facture-a@pierre.localhost",
        "facture-b@pierre.localhost",
    }


def test_thread_has_multiple_replies():
    server, _ = _seed()
    thread = [
        m for m in server.messages("contact@hotel-a.localhost")
        if m["subject"].endswith("Question sur le petit-déjeuner")
    ]
    assert len(thread) == 3
    root = "petit-dejeuner-1@pierre.localhost"
    assert all(root in message.get("references", []) for message in thread[1:])


def test_inline_image_pdf_and_labels():
    server, _ = _seed()
    messages = server.messages("contact@hotel-a.localhost")
    with_inline = [m for m in messages if any(a.get("disposition") == "inline" for a in m.get("attachments", []))]
    assert len(with_inline) == 1
    assert f"cid:{assets.INLINE_IMAGE_CID}" in with_inline[0]["bodyValues"]["html"]["value"]
    with_pdf = [m for m in messages if any(a["type"] == "application/pdf" for a in m.get("attachments", []))]
    assert len(with_pdf) == 1

    labeled = [m for m in messages if len(m["mailboxIds"]) == 3]  # inbox + les deux libellés
    assert len(labeled) == 1
    label_ids = set(labeled[0]["mailboxIds"]) - {f"contact@hotel-a.localhost-inbox"}
    assert len(label_ids) == 2


def test_draft_is_created():
    server, _ = _seed()
    drafts = [m for m in server.messages("contact@hotel-a.localhost") if m["keywords"].get("$draft")]
    assert len(drafts) == 1


def test_other_org_and_bulk():
    server, report = _seed(bulk=25)
    assert len(server.messages("direction@hotel-b.localhost")) == 1
    assert report.created_total == 12 + 25
    assert sum(1 for m in server.messages("contact@hotel-a.localhost") if m["subject"].startswith("Lot")) == 25


def test_bulk_seed_groups_creations():
    """Le lot volumineux regroupe ses écritures (T21), bien moins qu'un appel par message."""
    server, report = _seed(bulk=250)
    assert report.created_total == 12 + 250
    # Scénarios + paquets de `BULK_BATCH` : très en deçà des 250 appels d'un envoi unitaire.
    assert server.email_set_creates <= 25


# --- Provisionnement du pilote public ----------------------------------------------

class RecordingCursor:
    """Curseur factice qui retient les requêtes ; `rows` pilote les `fetchone`."""

    def __init__(self, row=(1,), rows=None) -> None:
        self.queries: list[tuple[str, object]] = []
        self._row = row
        self._rows = list(rows) if rows is not None else None

    def execute(self, sql, params=None):
        self.queries.append((" ".join(sql.split()), params))

    def executemany(self, sql, params_seq):
        # Enregistré ligne par ligne, comme `execute` : les assertions restent
        # lisibles (`ON CONFLICT DO NOTHING` par boîte rattachée).
        for params in params_seq:
            self.execute(sql, params)

    def fetchone(self):
        if self._rows is None:
            return self._row
        return self._rows.pop(0) if self._rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, cursor: RecordingCursor) -> None:
        self._cursor = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class FakeAdmin:
    """Administration Stalwart factice : retient les comptes et l'option de mot de passe."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []
        self.listeners: list[int] = []
        self.relays: list[dict] = []

    async def identify_account(self, address, password):
        # Lecture seule : aucun compte prouvé par le secret dans ce faux.
        return None

    async def ensure_account(
        self, address, password, *, description=None, reset_password=True, expected_id=None
    ):
        self.calls.append((address, password, reset_password))
        return f"id-{address}"

    async def ensure_submission_listener(self, port=587):
        self.listeners.append(port)
        return True

    async def ensure_outbound_relay(self, **options):
        self.relays.append(options)
        # Le singleton réel porte une règle sortante **précédente** : on la restitue
        # à l'appelant comme le ferait Stalwart (capture **avant** écriture).
        on_previous = options.get("on_previous")
        if on_previous is not None:
            on_previous({"else": "'mx'"})
        return True


@pytest.fixture()
def pilot_env(monkeypatch):
    """Identifiants de pilote explicites, sur un domaine public de recette."""
    for name in settings.PILOT_REQUIRED:
        monkeypatch.setenv(name, f"valeur-{name}")
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "PILOT_DOMAIN", "hotel-pilote.pierre-ai.fr")
    monkeypatch.setattr(settings, "PILOT_HOTEL_NAME", "Hôtel Pilote")
    monkeypatch.setattr(
        settings, "PILOT_MAILBOXES", "reservation:Réception,direction:Direction"
    )
    monkeypatch.setattr(settings, "RELAY_HOST", "")


def test_mask_dsn_hides_password():
    masked = settings.mask_dsn(
        "postgresql://admin:supersecret_local@postgres:5432/hebergeur_ia"
    )
    assert masked == "postgresql://admin:***@postgres:5432/hebergeur_ia"
    assert "supersecret_local" not in masked


def test_mask_dsn_without_credentials_is_unchanged():
    assert settings.mask_dsn("postgresql://postgres:5432/hebergeur_ia") == (
        "postgresql://postgres:5432/hebergeur_ia"
    )


def test_pilot_env_refuses_missing_credentials(monkeypatch):
    for name in settings.PILOT_REQUIRED:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as exception:
        settings.pilot_env()
    message = str(exception.value)
    # L'arrêt nomme précisément ce qui manque, et ne retombe sur aucun défaut.
    assert "PILOT_ADMIN_EMAIL" in message
    assert "PILOT_MAILBOX_PASSWORD" in message


def test_pilot_env_reads_credentials(pilot_env):
    values = settings.pilot_env()
    assert values["PILOT_ADMIN_EMAIL"] == "valeur-PILOT_ADMIN_EMAIL"
    assert set(values) == set(settings.PILOT_REQUIRED)


def test_pilot_dataset_uses_public_domain(pilot_env):
    pilote = pilot.load()
    assert pilote.domain == "hotel-pilote.pierre-ai.fr"
    assert pilote.hotel_name == "Hôtel Pilote"
    assert pilote.admin_email == "valeur-PILOT_ADMIN_EMAIL"
    assert pilote.org_admin_email == "valeur-PILOT_CLIENT_EMAIL"
    # La liste est **configurable** : la recette démarre sur `reservation@` et
    # `direction@`, sans `contact@`.
    assert [mailbox.address for mailbox in pilote.mailboxes] == [
        "reservation@hotel-pilote.pierre-ai.fr",
        "direction@hotel-pilote.pierre-ai.fr",
    ]
    assert [mailbox.display_name for mailbox in pilote.mailboxes] == [
        "Réception",
        "Direction",
    ]
    assert pilote.mailboxes[0].is_default is True
    assert sum(mailbox.is_default for mailbox in pilote.mailboxes) == 1


def test_replay_does_not_rewrite_user_password():
    cur = RecordingCursor()
    dataset.upsert_user(cur, 1, "a@b.fr", "secret", "A", "client", preserve_password=True)
    sql = cur.queries[-1][0]
    assert "password_hash = EXCLUDED.password_hash" not in sql
    assert "full_name = EXCLUDED.full_name" in sql


def test_default_upsert_rewrites_user_password():
    cur = RecordingCursor()
    dataset.upsert_user(cur, 1, "a@b.fr", "secret", "A", "client")
    assert "password_hash = EXCLUDED.password_hash" in cur.queries[-1][0]


def test_credentials_written_only_when_missing():
    cur = RecordingCursor()
    dataset.set_credentials(cur, 5, "jeton", only_if_missing=True)
    sql, params = cur.queries[-1]
    assert "credentials_encrypted IS NULL" in sql
    assert params == ("jeton", 5)


def test_credentials_rewritten_by_default():
    cur = RecordingCursor()
    dataset.set_credentials(cur, 5, "jeton")
    assert "IS NULL" not in cur.queries[-1][0]


def test_site_key_matches_migration_rule():
    # Même dérivation que la migration 002 (domaine en slug, préfixé `site-`).
    assert dataset.site_key("hotel-pilote.pierre-ai.fr") == "site-hotel-pilote-pierre-ai-fr"
    assert dataset.site_key("Hotel.A.Localhost") == "site-hotel-a-localhost"


def test_ensure_site_attaches_derived_key():
    cur = RecordingCursor(rows=[None, None])
    key = dataset.ensure_site(cur, 5, "hotel-pilote.pierre-ai.fr")
    assert key == "site-hotel-pilote-pierre-ai-fr"
    assert cur.queries[-1] == (
        "INSERT INTO sites (org_id, domain, site_key) VALUES (%s, %s, %s)",
        (5, "hotel-pilote.pierre-ai.fr", "site-hotel-pilote-pierre-ai-fr"),
    )


def test_ensure_site_is_idempotent():
    cur = RecordingCursor(rows=[("site-deja-la",)])
    assert dataset.ensure_site(cur, 5, "hotel-pilote.pierre-ai.fr") == "site-deja-la"
    assert all("INSERT INTO sites" not in sql for sql, _ in cur.queries)


def test_ensure_site_suffixes_collision():
    cur = RecordingCursor(rows=[None, (1,), None])
    key = dataset.ensure_site(cur, 5, "hotel.a.localhost")
    assert key == "site-hotel-a-localhost-2"


def test_pilot_provision_preserves_existing_passwords(pilot_env):
    # fetchone successifs : admin, organisation, direction, puis le rattachement du
    # site (aucun site existant, slug libre), puis les deux boîtes (propriétaire
    # absent, identifiant, puis preuve/secret), puis l'état de la direction (neuve).
    cur = RecordingCursor(
        rows=[(1,), (5,), (6,), None, None, None, (10,), None, None, (11,), None, (None,)]
    )
    connection = FakeConnection(cur)
    admin = FakeAdmin()
    journal: list[str] = []

    asyncio.run(pilot.provision(connection, admin, log=journal.append))

    # Les deux boîtes du site existent, sans jamais rejouer leur mot de passe.
    assert [call[0] for call in admin.calls] == [
        "reservation@hotel-pilote.pierre-ai.fr",
        "direction@hotel-pilote.pierre-ai.fr",
    ]
    assert all(call[2] is False for call in admin.calls)
    # Le site de collecte est rattaché avec la clé dérivée du domaine public.
    assert (
        "INSERT INTO sites (org_id, domain, site_key) VALUES (%s, %s, %s)",
        (5, "hotel-pilote.pierre-ai.fr", "site-hotel-pilote-pierre-ai-fr"),
    ) in cur.queries
    # Aucun mot de passe utilisateur n'est réécrit (super-admin et direction inclus).
    assert all(
        "password_hash = EXCLUDED.password_hash" not in sql for sql, _ in cur.queries
    )
    assert all(
        "IS NULL" in sql for sql, _ in cur.queries if sql.startswith("UPDATE mailboxes")
    )
    # La direction est admin de son hôtel et ses deux boîtes lui sont rattachées.
    assert (
        "UPDATE users SET org_role = %s, access_migrated_at ="
        " COALESCE(access_migrated_at, NOW()) WHERE id = %s",
        ("admin", 6),
    ) in cur.queries
    assert [
        params for sql, params in cur.queries
        if sql.startswith("INSERT INTO user_mailboxes")
    ] == [(6, 10), (6, 11)]
    assert connection.commits == 1
    # Le relais sortant (587, STARTTLS) est garanti à chaque provisionnement.
    assert admin.listeners == [587]
    assert journal[-1].startswith("✅")


def test_pilot_replay_preserves_direction_grants(pilot_env):
    # Direction **déjà** provisionnée (marqueur posé) : le rejeu ne réattribue
    # aucune boîte ni aucun rôle (les droits retirés depuis Pierre restent retirés).
    cur = RecordingCursor(
        rows=[(1,), (5,), (6,), ("site-deja-la",), None, (10,), None, None, (11,), None,
              ("2026-01-01",)]
    )
    connection = FakeConnection(cur)
    admin = FakeAdmin()
    journal: list[str] = []

    asyncio.run(pilot.provision(connection, admin, log=journal.append))

    assert all(
        "INSERT INTO user_mailboxes" not in sql for sql, _ in cur.queries
    )
    assert all(
        "UPDATE users SET org_role" not in sql for sql, _ in cur.queries
    )
    assert any("préservés" in line for line in journal)


def test_pilot_provision_configures_outbound_relay(pilot_env, monkeypatch):
    monkeypatch.setattr(settings, "RELAY_HOST", "smtp.relay.test")
    monkeypatch.setattr(settings, "RELAY_USER", "pierre")
    monkeypatch.setattr(settings, "RELAY_DOMAINS", ("hotel-pilote.pierre-ai.fr",))
    cur = RecordingCursor(
        rows=[(1,), (5,), (6,), None, None, None, (10,), None, None, (11,), None, (None,)]
    )
    admin = FakeAdmin()
    journal: list[str] = []

    asyncio.run(pilot.provision(FakeConnection(cur), admin, log=journal.append))

    assert admin.relays and admin.relays[0]["host"] == "smtp.relay.test"
    # La route référence le **nom** de la variable, jamais une valeur de secret.
    assert admin.relays[0]["password_variable"] == "PIERRE_RELAY_PASSWORD"
    # Le relais est **limité aux domaines activés** (distincts de l'expéditeur des
    # invitations) : ils sont transmis au provisionnement.
    assert admin.relays[0]["domains"] == ("hotel-pilote.pierre-ai.fr",)
    relay_log = next(line for line in journal if "Relais sortant" in line)
    assert "présent" in relay_log
    assert "PIERRE_RELAY_PASSWORD" in relay_log  # le nom, pas la valeur
    assert "hotel-pilote.pierre-ai.fr" in relay_log  # domaines activés journalisés
    # La règle sortante **précédente** est conservée pour une restauration explicite :
    # la route MX directe reste disponible après la sélection du relais.
    restore_log = next(line for line in journal if "précédente" in line)
    assert "restore_outbound_route" in restore_log
    assert "'mx'" in restore_log


# --- Raccordement du super-admin à l'organisation Pierre ---------------------------
# Constat de revue 5 : le login **déployé** est rattaché à l'organisation Pierre et
# à **sa** boîte explicite par une commande **séparée** et **rejouable** — jamais un
# effet de bord du provisionnement, et un rejeu ne défait rien.


@pytest.fixture()
def pierre_env(monkeypatch):
    """Login déployé + boîte explicite, sur le domaine public de recette."""
    monkeypatch.setenv("PIERRE_ADMIN_EMAIL", "admin@pierre-ai.fr")
    monkeypatch.setenv("PIERRE_ADMIN_MAILBOX", "contact@pierre-ai.fr")
    monkeypatch.setenv("PILOT_MAILBOX_PASSWORD", "motdepasse-boite")
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "PIERRE_DOMAIN", "pierre-ai.fr")
    monkeypatch.setattr(settings, "PIERRE_ORG_NAME", "Pierre")


def test_attach_super_admin_binds_the_existing_login(pierre_env):
    # fetchone successifs : l'état du login existant (7, sans organisation, admin),
    # l'organisation Pierre (5), puis la boîte (propriétaire absent, identifiant,
    # preuve/secret).
    cur = RecordingCursor(rows=[(7, None, "admin"), (5,), None, (20,), None])
    connection = FakeConnection(cur)
    admin = FakeMailboxAdmin()
    journal: list[str] = []

    result = asyncio.run(pilot.attach_super_admin(connection, admin, log=journal.append))

    assert result == {"user_id": 7, "org_id": 5, "mailbox_ids": [20]}
    # Le login est rattaché à l'organisation Pierre **sans** toucher au reste.
    assert ("UPDATE users SET org_id = %s WHERE id = %s", (5, 7)) in cur.queries
    # La boîte explicite du login est créée puis rattachée (jamais un mot de passe
    # réécrit : la boîte, si elle existe déjà, garde ses identifiants).
    assert [address for address, _ in admin.calls] == ["contact@pierre-ai.fr"]
    assert all(reset is False for _, reset in admin.calls)
    assert ("INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING") in [sql for sql, _ in cur.queries]
    assert (7, 20) in [params for sql, params in cur.queries if sql.startswith("INSERT INTO user_mailboxes")]
    # Ni mot de passe ni rôle ne sont réécrits : identité et rôle global préservés.
    assert all("password_hash" not in sql for sql, _ in cur.queries)
    assert all("org_role" not in sql for sql, _ in cur.queries)
    assert connection.commits == 1


def test_attach_super_admin_refuses_an_unknown_login(pierre_env):
    # Le login déployé est absent : on n'en fabrique pas un second.
    cur = RecordingCursor(rows=[None])
    admin = FakeMailboxAdmin()
    with pytest.raises(SystemExit) as excinfo:
        asyncio.run(pilot.attach_super_admin(FakeConnection(cur), admin, log=lambda *_: None))
    assert "introuvable" in str(excinfo.value)
    # Aucune organisation, aucune boîte, aucun compte n'a été créé.
    assert admin.calls == []
    assert all("INSERT INTO organizations" not in sql for sql, _ in cur.queries)
    assert all("user_mailboxes" not in sql for sql, _ in cur.queries)


def test_attach_super_admin_refuses_a_non_super_admin(pierre_env):
    """Un compte **client** n'est jamais pris pour le super-admin déployé."""
    cur = RecordingCursor(rows=[(7, None, "client")])
    admin = FakeMailboxAdmin()
    with pytest.raises(SystemExit) as excinfo:
        asyncio.run(pilot.attach_super_admin(FakeConnection(cur), admin, log=lambda *_: None))
    assert "super-admin" in str(excinfo.value)
    # Rien n'est créé, ni organisation, ni boîte, ni rattachement.
    assert admin.calls == []
    assert all("INSERT INTO organizations" not in sql for sql, _ in cur.queries)
    assert all("user_mailboxes" not in sql for sql, _ in cur.queries)
    assert all("UPDATE users SET org_id" not in sql for sql, _ in cur.queries)


def test_attach_super_admin_refuses_to_move_a_client_account(pierre_env):
    """Un login déjà rattaché à une **autre** organisation n'est pas déplacé."""
    cur = RecordingCursor(rows=[(7, 9, "admin"), (5,)])
    admin = FakeMailboxAdmin()
    with pytest.raises(SystemExit) as excinfo:
        asyncio.run(pilot.attach_super_admin(FakeConnection(cur), admin, log=lambda *_: None))
    assert "déplace aucun compte" in str(excinfo.value)
    assert admin.calls == []
    assert all("user_mailboxes" not in sql for sql, _ in cur.queries)
    assert all("UPDATE users SET org_id" not in sql for sql, _ in cur.queries)


def test_attach_super_admin_replay_is_non_destructive(pierre_env):
    """Un rejeu réutilise le login, l'organisation et la boîte ; aucune boîte
    retirée n'est **réattribuée** et rien n'est dupliqué."""
    first_cur = RecordingCursor(rows=[(7, None, "admin"), (5,), None, (20,)])
    # Le login est **déjà** rattaché à l'organisation Pierre (id 5) : c'est un rejeu.
    second_cur = RecordingCursor(rows=[(7, 5, "admin"), (5,), None, (20,)])

    asyncio.run(pilot.attach_super_admin(FakeConnection(first_cur), FakeMailboxAdmin(), log=lambda *_: None))
    asyncio.run(pilot.attach_super_admin(FakeConnection(second_cur), FakeMailboxAdmin(), log=lambda *_: None))

    # Premier rattachement : la boîte explicite est attribuée.
    assert (7, 20) in [
        params for sql, params in first_cur.queries if sql.startswith("INSERT INTO user_mailboxes")
    ]
    # Rejeu : le login n'est jamais recréé et **aucune** boîte n'est réattribuée
    # (une boîte retirée depuis Pierre resterait retirée).
    assert all("INSERT INTO users" not in sql for sql, _ in second_cur.queries)
    assert all("user_mailboxes" not in sql for sql, _ in second_cur.queries)


def test_pierre_env_refuses_missing_credentials(monkeypatch):
    for name in settings.PIERRE_REQUIRED:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as exception:
        settings.pierre_env()
    message = str(exception.value)
    assert "PIERRE_ADMIN_EMAIL" in message
    assert "PIERRE_ADMIN_MAILBOX" in message


# --- Configuration du relais (relay_env) -------------------------------------------

def test_relay_env_none_without_host(monkeypatch):
    monkeypatch.setattr(settings, "RELAY_HOST", "")
    assert settings.relay_env() is None


def test_relay_env_requires_credentials_when_host_set(monkeypatch):
    monkeypatch.setattr(settings, "RELAY_HOST", "smtp.relay.test")
    monkeypatch.setattr(settings, "RELAY_USER", "")
    monkeypatch.setattr(settings, "RELAY_PASSWORD_VAR", "")
    with pytest.raises(SystemExit) as exception:
        settings.relay_env()
    message = str(exception.value)
    # L'arrêt nomme précisément ce qui manque : identifiant et **nom** du secret.
    assert "PREPROD_RELAY_USER" in message
    assert "PREPROD_RELAY_PASSWORD_VAR" in message


def test_relay_env_returns_aligned_config(monkeypatch):
    monkeypatch.setattr(settings, "RELAY_HOST", "smtp.relay.test")
    monkeypatch.setattr(settings, "RELAY_PORT", 465)
    monkeypatch.setattr(settings, "RELAY_USER", "pierre")
    monkeypatch.setattr(settings, "RELAY_PASSWORD_VAR", "PIERRE_RELAY_PASSWORD")
    monkeypatch.setattr(settings, "RELAY_NAME", "smarthost")
    monkeypatch.setattr(settings, "RELAY_IMPLICIT_TLS", True)
    monkeypatch.setattr(settings, "RELAY_DOMAINS", ("hotel-pilote.pierre-ai.fr",))
    assert settings.relay_env() == {
        "host": "smtp.relay.test",
        "port": 465,
        "user": "pierre",
        "password_var": "PIERRE_RELAY_PASSWORD",
        "name": "smarthost",
        "implicit_tls": True,
        "domains": ("hotel-pilote.pierre-ai.fr",),
    }


def test_relay_env_requires_the_activated_domains(monkeypatch):
    """Un relais configuré **sans domaine activé** arrête l'opérateur.

    Sans liste `RELAY_DOMAINS` (`PREPROD_RELAY_DOMAINS`), la stratégie sortante
    enverrait **tout** le courrier distant au relais — la validation refuse donc
    cette configuration avant toute écriture.
    """
    monkeypatch.setattr(settings, "RELAY_HOST", "smtp.relay.test")
    monkeypatch.setattr(settings, "RELAY_USER", "pierre")
    monkeypatch.setattr(settings, "RELAY_PASSWORD_VAR", "PIERRE_RELAY_PASSWORD")
    monkeypatch.setattr(settings, "RELAY_DOMAINS", ())
    with pytest.raises(SystemExit) as exception:
        settings.relay_env()
    assert "PREPROD_RELAY_DOMAINS" in str(exception.value)


def test_relay_secret_name_matches_preprod_injection(monkeypatch):
    """Le nom du secret référencé par la route == le nom injecté dans Stalwart.

    Sans surcharge d'environnement, la route référencée par le provisionnement
    (`settings.RELAY_PASSWORD_VAR`) est **exactement** la variable que
    `docker-compose.preprod.yml` injecte dans le service Stalwart, et elle est
    alimentée par `PREPROD_RELAY_PASSWORD` (valeur **hors Git**).
    """
    monkeypatch.delenv("PREPROD_RELAY_PASSWORD_VAR", raising=False)
    referenced = settings.RELAY_PASSWORD_VAR  # défaut, sans surcharge
    assert referenced == "PIERRE_RELAY_PASSWORD"

    root = Path(__file__).resolve().parents[3]
    compose = (root / "docker-compose.preprod.yml").read_text(encoding="utf-8")
    stalwart = compose.split("stalwart:", 1)[1]
    # La variable est présente sous **ce** nom, alimentée par le secret hors Git.
    assert f"{referenced}: ${{PREPROD_RELAY_PASSWORD" in stalwart


def _admin_with(
    objects_by_type,
    record=None,
    *,
    refuse_route_update=False,
    refuse_route_create=False,
    refuse_strategy_update=False,
):
    """`StalwartAdmin` dont l'API de gestion est remplacée par des doublures.

    `objects_by_type` associe un type d'objet JMAP (`NetworkListener`, `MtaRoute`,
    `MtaOutboundStrategy`…) à la liste d'objets rendue par `_objects`. Le singleton
    `MtaOutboundStrategy` est lu par `/get` (jamais `/query`, qui répondrait
    `unknownMethod`) et **modifié en place** par `/set update`, comme le ferait
    Stalwart : la **relecture de confirmation** voit donc la règle réellement
    écrite. `record` retient les appels `x:<Type>/get` et `x:<Type>/set` ;
    `refuse_route_update` fait refuser l'écriture de la **route** (`MtaRoute`),
    `refuse_route_create` sa **création** (nom pris entre la lecture et l'écriture)
    et `refuse_strategy_update` celle de la **stratégie sortante** — l'un comme
    l'autre renvoie un `notUpdated`/`notCreated` (refus **certain**, échec).
    """
    from app.services.stalwart_admin import StalwartAdmin

    admin = StalwartAdmin(httpx.AsyncClient(), "recovery", "secret", SESSION_URL)
    record = record if record is not None else []

    async def fake_objects(object_type):
        return objects_by_type.get(object_type, [])

    async def fake_call(method, **arguments):
        record.append((method, arguments))
        if method == "x:MtaOutboundStrategy/get":
            return {"list": objects_by_type.get("MtaOutboundStrategy", [])}
        if method == "x:MtaOutboundStrategy/set":
            update = arguments.get("update") or {}
            if refuse_strategy_update:
                return {"notUpdated": {target: {"type": "serverFail"} for target in update}}
            for target, patch in update.items():
                for strategy in objects_by_type.setdefault("MtaOutboundStrategy", []):
                    if strategy.get("id") == target:
                        strategy.update(patch)
            return {"updated": {target: None for target in update}}
        if method == "x:MtaRoute/set":
            create = arguments.get("create") or {}
            update = arguments.get("update") or {}
            if create:
                # Le nom a pu être pris **entre** la lecture et l'écriture : Stalwart
                # refuse alors la création (`notCreated`), route existante intacte.
                if refuse_route_create:
                    return {"notCreated": {key: {"type": "serverFail"} for key in create}}
                # La création **matérialise** la route : une réactivation ultérieure
                # la relit et la met à jour sans doublon.
                for key, fields in create.items():
                    route = {"id": f"created-{key}", **fields}
                    objects_by_type.setdefault("MtaRoute", []).append(route)
                return {"created": {key: {"id": f"created-{key}"} for key in create}}
            if refuse_route_update:
                return {"notUpdated": {target: {"type": "serverFail"} for target in update}}
            # `name` est en **lecture seule** chez Stalwart : un `update` qui le
            # renvoie est refusé en bloc (`invalidPatch`). La doublure reproduit ce
            # refus, sans quoi un patch interdit passerait inaperçu.
            for target, patch in update.items():
                if "name" in patch:
                    return {"notUpdated": {target: {"type": "invalidPatch"}}}
            for target, patch in update.items():
                for route in objects_by_type.setdefault("MtaRoute", []):
                    if route.get("id") == target:
                        route.update(patch)
            return {"created": {}, "updated": {target: None for target in update}}
        return {}

    admin._objects = fake_objects
    admin.admin_call = fake_call
    return admin


def test_ensure_submission_listener_creates_on_587():
    record: list = []
    admin = _admin_with(
        {"NetworkListener": [{"bind": {"[::]:465": True}}, {"bind": {"[::]:25": True}}]},
        record,
    )
    assert asyncio.run(admin.ensure_submission_listener()) is True
    method, arguments = record[-1]
    assert method == "x:NetworkListener/set"
    created = arguments["create"]["new"]
    assert created["bind"] == {"[::]:587": True}
    assert created["protocol"] == "smtp"
    assert created["useTls"] is True
    assert created["implicitTls"] is False


def test_ensure_submission_listener_is_idempotent():
    record: list = []
    admin = _admin_with({"NetworkListener": [{"bind": {"[::]:587": True}}]}, record)
    assert asyncio.run(admin.ensure_submission_listener()) is False
    assert all(method != "x:NetworkListener/set" for method, _ in record)


# --- Liste configurable des boîtes -------------------------------------------------

def test_parse_mailboxes_applies_domain_and_names():
    parsed = dataset.parse_mailboxes("reservation:Réception, direction", "hotel-pilote.pierre-ai.fr")
    assert [m.address for m in parsed] == [
        "reservation@hotel-pilote.pierre-ai.fr",
        "direction@hotel-pilote.pierre-ai.fr",
    ]
    assert [m.display_name for m in parsed] == ["Réception", "Direction"]
    assert parsed[0].is_default is True
    assert parsed[1].is_default is False


def test_parse_mailboxes_keeps_explicit_domain_and_normalizes():
    parsed = dataset.parse_mailboxes("Seminaires@Exemple.FR", "hotel-pilote.pierre-ai.fr")
    assert parsed[0].address == "seminaires@exemple.fr"
    # Nom affiché par défaut : la partie locale capitalisée.
    assert parsed[0].display_name == "Seminaires"


def test_parse_mailboxes_rejects_duplicates():
    with pytest.raises(SystemExit):
        dataset.parse_mailboxes("direction, direction", "hotel-pilote.pierre-ai.fr")


def test_parse_mailboxes_rejects_invalid_address():
    with pytest.raises(SystemExit):
        dataset.parse_mailboxes("pas-une-adresse@", "hotel-pilote.pierre-ai.fr")


def test_parse_mailboxes_requires_at_least_one():
    with pytest.raises(SystemExit):
        dataset.parse_mailboxes("  ,  ", "hotel-pilote.pierre-ai.fr")


# --- Boîtes d'un hôtel : création, ajout, rejeu, cross-hôtel ------------------------

class FakeMailboxAdmin:
    """Retient les comptes créés, distingue création / remise à zéro, porte la preuve."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.identifications: list[tuple[str, str]] = []
        # Preuve repassée à Stalwart pour chaque appel (identifiant déjà enregistré
        # ou retrouvé par le secret) — `None` si aucune preuve.
        self.expected_ids: list[str | None] = []
        # Comptes prouvés par le secret prévu : `address -> identifiant distant`.
        self.proofs: dict[str, str] = {}

    async def identify_account(self, address, password):
        self.identifications.append((address, password))
        return self.proofs.get(address)

    async def ensure_account(
        self, address, password, *, description=None, reset_password=True, expected_id=None
    ):
        self.calls.append((address, reset_password))
        self.expected_ids.append(expected_id)
        return expected_id or f"id-{address}"


def _mailboxes(name: str, domain: str):
    return dataset.parse_mailboxes(name, domain)


def test_ensure_hotel_mailboxes_creates_without_touching_passwords():
    # Par boîte : owner absent, identifiant, puis preuve/secret (aucun ici).
    cur = RecordingCursor(rows=[None, (10,), None, None, (11,), None])
    admin = FakeMailboxAdmin()
    ids = asyncio.run(
        mailboxes.ensure_hotel_mailboxes(
            cur,
            admin,
            org_id=5,
            domain="hotel-pilote.pierre-ai.fr",
            mailboxes=_mailboxes("reservation:Réception,direction", "hotel-pilote.pierre-ai.fr"),
            password="secret",
            token="jeton",
            log=lambda *_: None,
        )
    )
    assert ids == [10, 11]
    # Les mots de passe d'une boîte en service ne sont jamais réécrits.
    assert all(reset is False for _, reset in admin.calls)
    # Les identifiants chiffrés ne sont posés que s'ils manquent (rejeu non destructif).
    assert all(
        "IS NULL" in sql for sql, _ in cur.queries if sql.startswith("UPDATE mailboxes")
    )


def test_ensure_hotel_mailboxes_refuses_foreign_mailbox():
    # La première boîte appartient déjà à un **autre** hôtel (org 9).
    cur = RecordingCursor(rows=[(9,)])
    admin = FakeMailboxAdmin()
    with pytest.raises(SystemExit) as excinfo:
        asyncio.run(
            mailboxes.ensure_hotel_mailboxes(
                cur,
                admin,
                org_id=5,
                domain="hotel-pilote.pierre-ai.fr",
                mailboxes=_mailboxes("reservation", "hotel-pilote.pierre-ai.fr"),
                password="secret",
                token="jeton",
                log=lambda *_: None,
            )
        )
    assert "autre hôtel" in str(excinfo.value)
    # Aucun compte n'a été créé pour la boîte refusée.
    assert admin.calls == []


def test_mailboxes_provision_adds_without_granting(pilot_env):
    # resolve_org_id → org 5 ; puis owner absent, identifiant, preuve/secret (aucun).
    cur = RecordingCursor(rows=[(5,), None, (12,), None])
    connection = FakeConnection(cur)
    admin = FakeMailboxAdmin()
    ids = asyncio.run(
        mailboxes.provision(
            connection,
            admin,
            domain="hotel-pilote.pierre-ai.fr",
            spec="seminaires:Séminaires",
            log=lambda *_: None,
        )
    )
    assert ids == [12]
    assert [address for address, _ in admin.calls] == ["seminaires@hotel-pilote.pierre-ai.fr"]
    # Aucun droit n'est ouvert : la commande d'ajout ne touche pas `user_mailboxes`
    # ni `users` — la boîte reste à attribuer depuis Pierre.
    assert all("user_mailboxes" not in sql for sql, _ in cur.queries)
    assert all("UPDATE users" not in sql for sql, _ in cur.queries)
    assert connection.commits == 1


def test_ensure_hotel_mailboxes_records_the_confirmed_account_id():
    """L'identifiant distant **confirmé** est enregistré dès la création.

    La boîte devient gérable depuis la console au provisionnement, **sans** passage
    supplémentaire par `fixtures reconcile`.
    """
    # Par boîte : owner absent, identifiant, puis preuve/secret (aucun ici).
    cur = RecordingCursor(rows=[None, (10,), None])
    admin = FakeMailboxAdmin()
    ids = asyncio.run(
        mailboxes.ensure_hotel_mailboxes(
            cur,
            admin,
            org_id=5,
            domain="hotel-pilote.pierre-ai.fr",
            mailboxes=_mailboxes("reservation", "hotel-pilote.pierre-ai.fr"),
            password="secret",
            token="jeton",
            log=lambda *_: None,
        )
    )
    assert ids == [10]
    assert admin.expected_ids == [None]  # aucune preuve préalable : création
    # L'identifiant rendu par Stalwart est enregistré pour la boîte créée.
    stored = [
        params
        for sql, params in cur.queries
        if sql.startswith("UPDATE mailboxes SET stalwart_account_id")
    ]
    assert stored == [("id-reservation@hotel-pilote.pierre-ai.fr", 10)]


def test_ensure_hotel_mailboxes_replay_keeps_id_and_secret():
    """Rejeu : la preuve déjà enregistrée est repassée telle quelle.

    Même identifiant distant, même secret (jamais réinitialisé) : la boîte en
    service n'est ni recréée ni écrasée.
    """
    existing_id = "id-reservation@hotel-pilote.pierre-ai.fr"
    # Par boîte : owner absent, identifiant, puis l'identifiant déjà enregistré
    # (preuve en base) accompagné de son identifiant chiffré.
    cur = RecordingCursor(rows=[None, (10,), (existing_id, "jeton-deja-la")])
    admin = FakeMailboxAdmin()
    ids = asyncio.run(
        mailboxes.ensure_hotel_mailboxes(
            cur,
            admin,
            org_id=5,
            domain="hotel-pilote.pierre-ai.fr",
            mailboxes=_mailboxes("reservation", "hotel-pilote.pierre-ai.fr"),
            password="secret",
            token="jeton",
            log=lambda *_: None,
        )
    )
    assert ids == [10]
    # La preuve enregistrée est repassée à Stalwart ; aucun mot de passe réécrit.
    assert admin.expected_ids == [existing_id]
    assert admin.calls == [("reservation@hotel-pilote.pierre-ai.fr", False)]
    # Le secret n'est **pas** sondé (preuve déjà en main) et l'enregistrement de
    # l'identifiant n'écrit **que s'il manque** (rejeu non destructif).
    assert admin.identifications == []
    assert all(
        "IS NULL" in sql for sql, _ in cur.queries if sql.startswith("UPDATE mailboxes")
    )


class FreshMailboxCursor(RecordingCursor):
    """Répond `(1,)` partout, sauf la preuve d'une boîte **neuve** (aucune en base)."""

    def __init__(self) -> None:
        super().__init__(row=(1,))
        self._last = ""

    def execute(self, sql, params=None):
        self._last = " ".join(sql.split())
        super().execute(sql, params)

    def fetchone(self):
        if self._last.startswith("SELECT stalwart_account_id, credentials_encrypted"):
            return None
        return self._row


def test_prepare_records_the_confirmed_account_id(pilot_env):
    """`fixtures prepare` enregistre l'identifiant **confirmé** de chaque boîte.

    La boîte du jeu de démonstration est gérable depuis la console dès le
    provisionnement, sans passage par `fixtures reconcile`.
    """
    cur = FreshMailboxCursor()
    admin = FakeAdmin()
    asyncio.run(dataset.prepare(FakeConnection(cur), admin, log=lambda *_: None))

    stored = [
        params
        for sql, params in cur.queries
        if sql.startswith("UPDATE mailboxes SET stalwart_account_id")
    ]
    assert [account_id for account_id, _ in stored] == [
        "id-contact@hotel-a.localhost",
        "id-reservations@hotel-a.localhost",
        "id-direction@hotel-a.localhost",
        "id-direction@hotel-b.localhost",
    ]
    # Le mot de passe d'une boîte n'est **jamais** réécrit (rejeu non destructif) —
    # boîtes du jeu **comme** boîte de capture (hors table `mailboxes`).
    assert all(reset is False for _, _, reset in admin.calls)


class CaptureAdmin:
    """Stalwart factice qui **prouve** l'identité d'un compte par son secret.

    Reproduit `StalwartAdmin` : `identify_account` n'ouvre un compte que si le
    **secret fourni** est celui du compte distant ; `ensure_account` ne touche un
    compte **présent** que si `expected_id` correspond — sinon `AccountConflict`
    (le compte restant **intact**). Un compte **absent** est créé avec le secret.
    """

    def __init__(self, *, accounts=None, passwords=None) -> None:
        self.accounts: dict[str, str] = dict(accounts or {})
        self.passwords: dict[str, str] = dict(passwords or {})
        self.created: list[str] = []
        self.reused: list[tuple[str, bool]] = []
        self.conflicts: list[str] = []

    async def identify_account(self, address, password):
        if self.accounts.get(address) is not None and self.passwords.get(address) == password:
            return self.accounts[address]
        return None

    async def ensure_account(
        self, address, password, *, description=None, reset_password=True, expected_id=None
    ):
        current = self.accounts.get(address)
        if current is not None:
            if expected_id is None or current != expected_id:
                self.conflicts.append(address)
                raise AccountConflict(address)
            self.reused.append((address, reset_password))
            return current
        self.accounts[address] = f"id-{address}"
        self.passwords[address] = password
        self.created.append(address)
        return self.accounts[address]


def test_capture_mailbox_is_created_then_reused_across_replays():
    """Capture : créée à la première passe, **réutilisée à l'identique** en rejeu.

    Le **même** compte, le **même** secret et (donc) les messages sont conservés :
    `identify_account` ouvre le compte avec le **secret configuré**, son identifiant
    sert de preuve, et `ensure_account` ne réinitialise **jamais** le secret d'un
    compte en service.
    """
    admin = CaptureAdmin()
    pwd = settings.CAPTURE_PASSWORD

    created = asyncio.run(dataset.ensure_capture_mailbox(admin, log=lambda *_: None))
    assert created == f"id-{dataset.CAPTURE_ADDRESS}"
    assert admin.created == [dataset.CAPTURE_ADDRESS]
    assert admin.passwords[dataset.CAPTURE_ADDRESS] == pwd

    # **Deux** rejeux : aucun conflit, aucune recréation, secret intact.
    for _ in range(2):
        again = asyncio.run(dataset.ensure_capture_mailbox(admin, log=lambda *_: None))
        assert again == created
    assert admin.created == [dataset.CAPTURE_ADDRESS]         # une seule création
    assert admin.conflicts == []
    assert admin.passwords[dataset.CAPTURE_ADDRESS] == pwd
    assert all(reset is False for _, reset in admin.reused)   # secret jamais réécrit


def test_capture_mailbox_homonym_with_another_secret_is_signalled_and_kept():
    """Compte **homonyme** (même adresse, **autre** secret) : conflit, compte **intact**.

    Le secret de capture ne l'ouvre pas ⇒ aucune preuve ⇒ `ensure_account` lève
    `AccountConflict` et **ne modifie ni** le secret **ni** l'identifiant du compte
    trouvé.
    """
    admin = CaptureAdmin(
        accounts={dataset.CAPTURE_ADDRESS: "id-tiers"},
        passwords={dataset.CAPTURE_ADDRESS: "un-autre-secret"},
    )
    with pytest.raises(AccountConflict):
        asyncio.run(dataset.ensure_capture_mailbox(admin, log=lambda *_: None))
    assert admin.conflicts == [dataset.CAPTURE_ADDRESS]
    assert admin.accounts[dataset.CAPTURE_ADDRESS] == "id-tiers"       # intact
    assert admin.passwords[dataset.CAPTURE_ADDRESS] == "un-autre-secret"
    assert admin.created == []


class FakeResetAdmin:
    """Administration Stalwart factice pour la **réinitialisation** du jeu.

    `remove_account` reproduit la **preuve de propriété** : sans `expected_id`
    (ou avec un identifiant différent de celui du compte distant), elle lève
    `AccountConflict` et **ne supprime rien**.
    """

    def __init__(self, *, accounts, proofs=None) -> None:
        self.accounts: dict[str, str] = dict(accounts)
        self.proofs: dict[str, str] = proofs or {}
        self.removed: list[str] = []
        self.conflicts: list[str] = []

    async def identify_account(self, address, password):
        return self.proofs.get(address)

    async def remove_account(self, address, *, expected_id=None):
        current = self.accounts.get(address)
        if current is None:
            return True
        if expected_id is None or current != expected_id:
            self.conflicts.append(address)
            raise AccountConflict(address)
        self.accounts.pop(address)
        self.removed.append(address)
        return True

    async def remove_domain(self, name):
        return False


class KeyedCursor(RecordingCursor):
    """Curseur qui répond **par clé** (adresse ou identifiant de boîte).

    `_clear_stalwart` interroge les boîtes une à une : on veut des réponses
    déterministes par adresse, pas une file de lignes dans l'ordre.
    """

    def __init__(self, by_address, by_id) -> None:
        super().__init__(rows=[])
        self.by_address = by_address  # adresse -> identifiant de boîte
        self.by_id = by_id            # identifiant -> (stalwart_account_id, chiffré)
        self._row = None

    def execute(self, sql, params=None):
        flat = " ".join(sql.split())
        self.queries.append((flat, params))
        if flat.startswith("SELECT id FROM mailboxes WHERE address"):
            value = self.by_address.get(params[0])
            self._row = (value,) if value is not None else None
        elif flat.startswith("SELECT stalwart_account_id, credentials_encrypted"):
            self._row = self.by_id.get(params[0])
        else:
            self._row = None

    def fetchone(self):
        return self._row


def test_reset_removes_only_proven_accounts(pilot_env):
    """`fixtures reset` : un compte n'est retiré que sur **preuve de propriété**.

    Trois situations éprouvées sur le jeu de démonstration jetable :

    * identifiant distant **déjà enregistré** ⇒ supprimé avec cette preuve ;
    * identifiant retrouvé par le **secret prévu** ⇒ supprimé ;
    * ni identifiant ni secret exploitable ⇒ **laissé en l'état** (un compte tiers
      de même adresse n'est **jamais** supprimé sur la seule égalité d'adresse).
    """
    token = settings.cipher().encrypt(settings.MAILBOX_PASSWORD.encode("utf-8")).decode("ascii")
    cur = KeyedCursor(
        by_address={
            "contact@hotel-a.localhost": 10,
            "reservations@hotel-a.localhost": 11,
            "direction@hotel-a.localhost": 12,
            "direction@hotel-b.localhost": 13,
        },
        by_id={
            10: ("id-contact", None),   # preuve déjà enregistrée
            11: (None, token),          # preuve retrouvée par le secret prévu
            12: (None, None),           # aucune preuve exploitable
            13: (None, None),           # aucune preuve exploitable
        },
    )
    admin = FakeResetAdmin(
        accounts={
            "contact@hotel-a.localhost": "id-contact",
            "reservations@hotel-a.localhost": "id-resa",
            "direction@hotel-a.localhost": "id-dir",
            "direction@hotel-b.localhost": "id-hotel-b",
            "boite@capture.localhost": "id-capture",
        },
        # La preuve par le secret n'ouvre que les comptes attendus.
        proofs={
            "reservations@hotel-a.localhost": "id-resa",
            "boite@capture.localhost": "id-capture",
        },
    )

    asyncio.run(dataset._clear_stalwart(FakeConnection(cur), admin, lambda *_: None))

    assert admin.removed == [
        "contact@hotel-a.localhost",
        "reservations@hotel-a.localhost",
        "boite@capture.localhost",
    ]
    # Comptes non prouvés : jamais supprimés, jamais adoptés (aucun conflit levé
    # car on ne tente même pas la suppression).
    assert "direction@hotel-a.localhost" in admin.accounts
    assert "direction@hotel-b.localhost" in admin.accounts
    assert admin.conflicts == []


def test_reconcile_subcommand_parses_scope_and_dry_run():
    """La commande `fixtures reconcile` accepte un périmètre et un mode simulation."""
    from fixtures import __main__ as cli

    args = cli._parser().parse_args(
        ["reconcile", "--domain", "hotel-a.localhost", "--dry-run"]
    )
    assert args.command == "reconcile"
    assert args.domain == "hotel-a.localhost"
    assert args.org_id is None
    assert args.dry_run is True

    scoped = cli._parser().parse_args(["reconcile", "--org-id", "2"])
    assert scoped.org_id == 2
    assert scoped.domain is None
    assert scoped.dry_run is False

    # Sans périmètre : **toutes** les boîtes sans preuve sont examinées.
    bare = cli._parser().parse_args(["reconcile"])
    assert bare.domain is None and bare.org_id is None


def test_is_provisioned_uses_marker_only():
    """Le marqueur `access_migrated_at` **seul** signe un compte déjà provisionné.

    Le **rôle courant** ne doit **plus** entrer dans la décision : une direction
    repassée « membre » depuis Pierre reste un compte provisionné — un rejeu ne
    doit donc ni lui rendre le rôle admin, ni lui réattribuer ses boîtes.
    """
    fresh = RecordingCursor(rows=[(None,)])
    assert dataset.is_provisioned(fresh, 6) is False

    provisioned = RecordingCursor(rows=[("2026-01-01",)])
    assert dataset.is_provisioned(provisioned, 6) is True
    # La seule colonne lue est le marqueur : le rôle n'est **jamais** consulté.
    assert "access_migrated_at" in provisioned.queries[-1][0]
    assert "org_role" not in provisioned.queries[-1][0]


# --- Route sortante vers le prestataire SMTP ---------------------------------------

def test_ensure_outbound_relay_creates_route_and_selects_it():
    record: list = []
    admin = _admin_with(
        {
            "MtaRoute": [],
            "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
        },
        record,
    )
    created = asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp.relay.test",
            port=587,
            username="pierre",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    assert created is True

    route_call = next(args for method, args in record if method == "x:MtaRoute/set")
    fields = route_call["create"]["new"]
    assert fields["@type"] == "Relay"
    assert fields["host"] == "smtp.relay.test"
    assert fields["port"] == 587
    assert fields["protocol"] == "smtp"
    assert fields["implicitTls"] is False
    # Le secret n'est pas une valeur : Stalwart lit SA variable d'environnement.
    assert fields["auth"] == {
        "@type": "Basic",
        "username": "pierre",
        "secret": {"@type": "EnvironmentVariable", "variableName": "PIERRE_RELAY_PASSWORD"},
    }

    strategy_call = next(
        args for method, args in record if method == "x:MtaOutboundStrategy/set"
    )
    expression = strategy_call["update"]["singleton"]["route"]
    # La remise **locale** reste prioritaire ; le relais n'est sélectionné que pour
    # un expéditeur **authentifié** d'un domaine **activé** ; tout autre cas suit la
    # règle précédente (`else` = route MX directe).
    assert expression["match"]["0"] == {
        "if": "is_local_domain(rcpt_domain)",
        "then": "'local'",
    }
    assert expression["match"]["1"] == {
        "if": "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'",
        "then": "'smarthost'",
    }
    assert expression["else"] == "'mx'"


def test_outbound_route_expression_keeps_one_branch_per_domain():
    """Chaque domaine activé porte **sa** branche ; la locale reste en tête."""
    from app.services.stalwart_admin import StalwartAdmin

    expression = StalwartAdmin._relay_route_expression(
        "smarthost",
        domains=["hotel-pilote.pierre-ai.fr", "autre-hotel.pierre-ai.fr"],
        previous_route=None,
    )
    assert expression["match"]["0"]["then"] == "'local'"
    assert expression["match"]["1"] == {
        "if": "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'",
        "then": "'smarthost'",
    }
    assert expression["match"]["2"] == {
        "if": "source == 'authenticated' && sender_domain == 'autre-hotel.pierre-ai.fr'",
        "then": "'smarthost'",
    }
    assert expression["else"] == "'mx'"


def test_outbound_route_expression_refuses_a_malformed_domain():
    """Un domaine hors forme est refusé **avant** d'être inséré dans l'expression."""
    from app.services.stalwart_admin import StalwartAdmin

    with pytest.raises(ValueError):
        StalwartAdmin._relay_route_expression(
            "smarthost", domains=["hotel pilote"], previous_route=None
        )


# --- Routage sortant : la route **sélectionnée** selon le contexte d'enveloppe -------
# La règle de relais est une **expression** Stalwart évaluée par le serveur : on la
# vérifie ici en évaluant ses branches pour chaque contexte — remise **locale**,
# domaine **activé** (relais), autre hôtel (règle précédente), expéditeur **non
# authentifié**. Le relais n'est retenu que sur l'**identité SMTP validée côté
# serveur** (`source == 'authenticated'`) **et** le domaine de l'**enveloppe**.


def _route_for(expression, *, rcpt_domain, sender_domain, source, local_domains):
    """Route **sélectionnée** par une expression sortante, pour un contexte donné.

    Reproduit l'évaluation Stalwart : la **première** branche dont la condition est
    vraie l'emporte, sinon la règle `else`. Seules les deux formes de condition
    produites par `_relay_route_expression` sont reconnues — une condition inconnue
    fait **échouer** le test plutôt que de passer silencieusement.
    """

    def holds(condition: str) -> bool:
        if condition == "is_local_domain(rcpt_domain)":
            return rcpt_domain in local_domains
        match = re.fullmatch(
            r"source == '([^']*)' && sender_domain == '([^']*)'", condition
        )
        if match is None:
            raise AssertionError(f"condition de route inconnue : {condition!r}")
        return source == match.group(1) and sender_domain == match.group(2)

    branches = sorted(expression["match"].items(), key=lambda item: int(item[0]))
    for _, branch in branches:
        if holds(branch["if"]):
            return branch["then"]
    return expression["else"]


def _pilot_route_expression():
    from app.services.stalwart_admin import StalwartAdmin

    return StalwartAdmin._relay_route_expression(
        "smarthost", domains=["hotel-pilote.pierre-ai.fr"], previous_route=None
    )


def test_route_selects_the_relay_for_the_activated_hotel():
    """Hôtel **activé** vers l'extérieur → relais Brevo."""
    expression = _pilot_route_expression()
    assert _route_for(
        expression,
        rcpt_domain="gmail.com",
        sender_domain="hotel-pilote.pierre-ai.fr",
        source="authenticated",
        local_domains={"hotel-pilote.pierre-ai.fr"},
    ) == "'smarthost'"


def test_route_keeps_the_previous_rule_for_another_hotel():
    """Autre hôtel vers l'extérieur → règle précédente (MX direct), jamais le relais.

    On vérifie la route **sélectionnée** par l'expression, **indépendamment** de la
    possibilité de livrer en direct sur le port 25.
    """
    expression = _pilot_route_expression()
    selected = _route_for(
        expression,
        rcpt_domain="outlook.com",
        sender_domain="hotel-b.localhost",
        source="authenticated",
        local_domains={"hotel-pilote.pierre-ai.fr", "hotel-b.localhost"},
    )
    assert selected == "'mx'"


def test_route_keeps_local_delivery_first():
    """Destinataire **hébergé** → remise locale, même pour l'hôtel activé."""
    expression = _pilot_route_expression()
    assert _route_for(
        expression,
        rcpt_domain="hotel-pilote.pierre-ai.fr",
        sender_domain="hotel-pilote.pierre-ai.fr",
        source="authenticated",
        local_domains={"hotel-pilote.pierre-ai.fr"},
    ) == "'local'"


def test_route_ignores_an_unauthenticated_sender():
    """Un expéditeur **non authentifié** ne sélectionne **pas** le relais.

    Un simple en-tête `From` — ou un message entrant usurpant le domaine pilote
    (`source` ≠ `authenticated` : `unauthenticated`, `dmarc_pass`, `unknown`…) —
    reste sur la règle précédente. Seul un expéditeur SMTP **validé côté serveur**
    ouvre le relais.
    """
    expression = _pilot_route_expression()
    for source in ("unauthenticated", "dmarc_pass", "unknown", "autogenerated"):
        assert _route_for(
            expression,
            rcpt_domain="gmail.com",
            sender_domain="hotel-pilote.pierre-ai.fr",
            source=source,
            local_domains={"hotel-pilote.pierre-ai.fr"},
        ) == "'mx'"


def _branch_for(expression, holds):
    """Route **sélectionnée** : première branche dont ``holds(condition)`` est vraie.

    Généralise ``_route_for`` : ``holds`` reçoit la **chaîne** de condition, ce qui
    permet d'évaluer aussi les règles **personnalisées** d'une stratégie reprise.
    Une condition absente de ``holds`` lève (le test échoue au lieu de deviner).
    """
    branches = sorted(expression["match"].items(), key=lambda item: int(item[0]))
    for _, branch in branches:
        if holds(branch["if"]):
            return branch["then"]
    return expression["else"]


def _previous_route_with_custom_rules():
    return {
        "match": {
            "0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"},
            "1": {
                "if": "sender_domain == 'partenaire.test'",
                "then": "'route-partenaire'",
            },
            "2": {"if": "rcpt_domain == 'groupe.test'", "then": "'route-groupe'"},
        },
        "else": "'passerelle-fallback'",
    }


def test_ensure_outbound_relay_preserves_custom_rules_for_out_of_scope_messages():
    """Régression : l'activation **n'écrase pas** une stratégie personnalisée.

    Une stratégie qui porte **plusieurs règles conditionnelles** et un `else` **non
    standard** doit continuer à sélectionner **ces mêmes routes** tant que Brevo est
    actif, pour tout message **hors** du périmètre Brevo — la remise locale reste
    prioritaire et le relais ne prend que le pilote **authentifié** vers
    l'extérieur. Ce test **échoue sur `e25726b`**, dont l'activation ne conservait
    que le `else` et faisait disparaître les règles conditionnelles d'origine.
    """
    record: list = []
    admin = _admin_with(
        {
            "MtaRoute": [],
            "MtaOutboundStrategy": [
                {"id": "singleton", "route": _previous_route_with_custom_rules()}
            ],
        },
        record,
    )
    asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp.relay.test",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    call = next(args for method, args in record if method == "x:MtaOutboundStrategy/set")
    expression = call["update"]["singleton"]["route"]

    # Ordre des branches : locale, Brevo, **puis** les règles d'origine telles quelles.
    ordered = [
        branch
        for _, branch in sorted(expression["match"].items(), key=lambda item: int(item[0]))
    ]
    assert [branch["then"] for branch in ordered] == [
        "'local'",
        "'smarthost'",
        "'route-partenaire'",
        "'route-groupe'",
    ]
    assert expression["else"] == "'passerelle-fallback'"

    base = {
        "is_local_domain(rcpt_domain)": False,
        "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'": False,
        "sender_domain == 'partenaire.test'": False,
        "rcpt_domain == 'groupe.test'": False,
    }
    # Hors périmètre Brevo → la route **d'avant** est toujours retenue.
    assert _branch_for(
        expression, {**base, "sender_domain == 'partenaire.test'": True}.__getitem__
    ) == "'route-partenaire'"
    assert _branch_for(
        expression, {**base, "rcpt_domain == 'groupe.test'": True}.__getitem__
    ) == "'route-groupe'"
    assert _branch_for(expression, base.__getitem__) == "'passerelle-fallback'"
    # Remise locale prioritaire, et pilote authentifié vers l'extérieur → Brevo.
    assert _branch_for(
        expression, {**base, "is_local_domain(rcpt_domain)": True}.__getitem__
    ) == "'local'"
    assert _branch_for(
        expression,
        {
            **base,
            "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'": True,
        }.__getitem__,
    ) == "'smarthost'"


def test_relay_route_expression_replaces_a_stale_brevo_branch():
    """Réactivation : une **seule** série de branches Brevo, sans toucher à l'opérateur.

    La branche Brevo d'un **ancien** domaine (liste changée) est remplacée ; les
    règles conditionnelles de l'opérateur restent **intactes**.
    """
    from app.services.stalwart_admin import StalwartAdmin

    previous = {
        "match": {
            "0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"},
            "1": {
                "if": "source == 'authenticated' && sender_domain == 'ancien.pierre-ai.fr'",
                "then": "'smarthost'",
            },
            "2": {
                "if": "sender_domain == 'partenaire.test'",
                "then": "'route-partenaire'",
            },
        },
        "else": "'mx'",
    }
    expression = StalwartAdmin._relay_route_expression(
        "smarthost", domains=["hotel-pilote.pierre-ai.fr"], previous_route=previous
    )
    ordered = [
        branch
        for _, branch in sorted(expression["match"].items(), key=lambda item: int(item[0]))
    ]
    # Une **seule** branche Brevo, sur le domaine courant : l'ancienne a disparu.
    assert [branch["if"] for branch in ordered if branch["then"] == "'smarthost'"] == [
        "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'"
    ]
    # La règle de l'opérateur est conservée.
    assert [branch["then"] for branch in ordered] == [
        "'local'",
        "'smarthost'",
        "'route-partenaire'",
    ]


def test_relay_route_expression_keeps_a_branch_reusing_the_relay_name():
    """Une règle **opérateur** qui réutilise le nom du relais est **préservée**.

    Seules les branches portant **notre** condition Brevo sont remplacées : une
    règle personnalisée pointant vers le **même nom de route** avec une autre
    condition reste en place.
    """
    from app.services.stalwart_admin import StalwartAdmin

    previous = {
        "match": {
            "0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"},
            "1": {"if": "sender_domain == 'partenaire.test'", "then": "'smarthost'"},
        },
        "else": "'mx'",
    }
    expression = StalwartAdmin._relay_route_expression(
        "smarthost", domains=["hotel-pilote.pierre-ai.fr"], previous_route=previous
    )
    ordered = [
        branch
        for _, branch in sorted(expression["match"].items(), key=lambda item: int(item[0]))
    ]
    assert [branch["then"] for branch in ordered] == ["'local'", "'smarthost'", "'smarthost'"]
    assert ordered[1]["if"] == (
        "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'"
    )
    assert ordered[2]["if"] == "sender_domain == 'partenaire.test'"


def test_ensure_outbound_relay_updates_existing_route():
    record: list = []
    admin = _admin_with(
        {
            "MtaRoute": [
                {
                    "id": "r1",
                    "name": "smarthost",
                    "host": "ancien.test",
                    "description": RELAY_ROUTE_DESCRIPTION,
                }
            ],
            "MtaOutboundStrategy": [{"id": "singleton"}],
        },
        record,
    )
    created = asyncio.run(
        admin.ensure_outbound_relay(
            host="nouveau.test",
            username="",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    assert created is False
    route_call = next(args for method, args in record if method == "x:MtaRoute/set")
    assert route_call["update"]["r1"]["host"] == "nouveau.test"
    # Sans identifiant, l'authentification est explicitement `None`.
    assert route_call["update"]["r1"]["auth"] == {"@type": "None"}


def test_ensure_outbound_relay_reactivation_never_rewrites_the_read_only_name():
    """Régression : réactiver un relais **existant** ne réécrit pas `name`.

    Côté Stalwart, `MtaRoute.name` est en **lecture seule** : un `update` qui le
    renvoie est refusé **en bloc** (`invalidPatch: Cannot modify read-only
    property`) et la réactivation échoue alors qu'elle devait seulement remplacer
    les réglages. Le patch ne porte donc que les champs **mutables** ; la route
    réutilisée — y compris si une **autre** route de l'opérateur portait déjà ce
    nom — garde le sien. Ce test **échoue sur `e25726b`**, dont le patch incluait
    `name` et se faisait refuser.
    """
    record: list = []
    admin = _admin_with(
        {
            "MtaRoute": [
                {
                    "id": "r1",
                    "name": "smarthost",
                    "host": "ancien.test",
                    "description": RELAY_ROUTE_DESCRIPTION,
                }
            ],
            "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
        },
        record,
    )
    created = asyncio.run(
        admin.ensure_outbound_relay(
            host="nouveau.test",
            username="",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    assert created is False
    route_call = next(args for method, args in record if method == "x:MtaRoute/set")
    patch = route_call["update"]["r1"]
    # Le nom (lecture seule) n'est **jamais** renvoyé : sinon Stalwart refuse le patch.
    assert "name" not in patch
    # Les champs **mutables**, eux, sont bien appliqués.
    assert patch["host"] == "nouveau.test"


def test_ensure_outbound_relay_requires_host_name_and_domains():
    admin = _admin_with({"MtaRoute": [], "MtaOutboundStrategy": []})
    with pytest.raises(ValueError):
        asyncio.run(
            admin.ensure_outbound_relay(
                host="", password_variable="X", name="smarthost", domains=["a.test"]
            )
        )
    with pytest.raises(ValueError):
        asyncio.run(
            admin.ensure_outbound_relay(
                host="h.test", password_variable="X", name="", domains=["a.test"]
            )
        )
    # Sans domaine **activé**, aucun relais : sinon tout le distant partirait au relais.
    with pytest.raises(ValueError):
        asyncio.run(
            admin.ensure_outbound_relay(
                host="h.test", password_variable="X", name="smarthost", domains=[]
            )
        )


def test_outbound_strategy_is_read_by_get_never_by_query():
    """Le singleton est lu par `/get` sur `singleton` : `/query` répondrait `unknownMethod`.

    C'est la correction du bug `unknownMethod` : la **lecture précède** toujours la
    mise à jour et vise l'identifiant fixe, jamais une interrogation de liste.
    """
    record: list = []
    admin = _admin_with(
        {"MtaRoute": [], "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}]},
        record,
    )
    asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp.relay.test",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    reads = [args for method, args in record if method == "x:MtaOutboundStrategy/get"]
    assert reads and reads[0]["ids"] == ["singleton"]
    # Aucune interrogation par `/query` du singleton (méthode inexistante).
    assert all("MtaOutboundStrategy/query" not in method for method, _ in record)


def test_ensure_outbound_relay_captures_the_previous_route():
    """`on_previous` reçoit la règle `route` **d'avant** la sélection du relais.

    C'est cette règle que l'appelant conserve pour une restauration explicite : la
    remise MX directe redevient alors sélectionnable.
    """
    previous: list = []
    admin = _admin_with(
        {
            "MtaRoute": [],
            "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
        }
    )
    asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp.relay.test",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
            on_previous=previous.append,
        )
    )
    assert previous == [{"else": "'mx'"}]


def test_ensure_outbound_relay_stops_when_the_singleton_is_missing():
    """Sans stratégie lisible, l'activation **s'arrête** avant toute route créée.

    Le singleton est un prérequis : son absence lève une erreur **explicite** et
    aucune route `MtaRoute` n'est écrite — rien n'est laissé à moitié posé.
    """
    from app.services.jmap_client import JMAPError

    record: list = []
    admin = _admin_with({"MtaRoute": [], "MtaOutboundStrategy": []}, record)
    with pytest.raises(JMAPError):
        asyncio.run(
            admin.ensure_outbound_relay(
                host="smtp.relay.test",
                password_variable="PIERRE_RELAY_PASSWORD",
                name="smarthost",
                domains=["hotel-pilote.pierre-ai.fr"],
                on_previous=lambda *_: None,
            )
        )
    assert all(method != "x:MtaRoute/set" for method, _ in record)


def test_restore_outbound_route_reinstalls_local_then_direct_mx():
    """La restauration réinstalle la remise **locale** puis la route **MX directe**."""
    from app.services.stalwart_admin import DEFAULT_OUTBOUND_ROUTE

    record: list = []
    admin = _admin_with(
        {
            "MtaOutboundStrategy": [
                {"id": "singleton", "route": {"else": "'smarthost'", "match": {}}}
            ]
        },
        record,
    )
    asyncio.run(admin.restore_outbound_route())
    call = next(args for method, args in record if method == "x:MtaOutboundStrategy/set")
    expression = call["update"]["singleton"]["route"]
    assert expression == DEFAULT_OUTBOUND_ROUTE
    assert expression["else"] == "'mx'"
    assert expression["match"]["0"] == {
        "if": "is_local_domain(rcpt_domain)",
        "then": "'local'",
    }


def test_restore_outbound_route_accepts_an_explicit_expression():
    """La restauration peut réinstaller une expression **explicite** conservée."""
    record: list = []
    admin = _admin_with(
        {"MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'smarthost'"}}]},
        record,
    )
    expression = {"else": "'mx'"}
    asyncio.run(admin.restore_outbound_route(expression))
    call = next(args for method, args in record if method == "x:MtaOutboundStrategy/set")
    assert call["update"]["singleton"]["route"] == expression


def test_restore_outbound_route_requires_the_singleton():
    """Sans stratégie lisible, la restauration **échoue** au lieu d'écrire à l'aveugle."""
    from app.services.jmap_client import JMAPError

    admin = _admin_with({"MtaOutboundStrategy": []})
    with pytest.raises(JMAPError):
        asyncio.run(admin.restore_outbound_route())


def test_restore_outbound_route_reinstalls_the_captured_custom_rule():
    """La règle **personnalisée** capturée (règles conditionnelles **et** `else`) est
    réinstallée **exactement**, sans normalisation."""
    original_route = _previous_route_with_custom_rules()
    strategy = {"id": "singleton", "route": original_route}
    objects = {"MtaRoute": [], "MtaOutboundStrategy": [strategy]}
    admin = _admin_with(objects)

    previous: list = []
    asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp.relay.test",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="smarthost",
            domains=["hotel-pilote.pierre-ai.fr"],
            on_previous=previous.append,
        )
    )
    assert previous == [original_route]
    asyncio.run(admin.restore_outbound_route(previous[0]))
    # L'expression restaurée est **celle conservée**, sans normalisation.
    assert objects["MtaOutboundStrategy"][0]["route"] == original_route


def test_select_route_stops_when_the_singleton_is_missing():
    """Sans singleton, `_select_route` échoue **sans** écrire de règle."""
    from app.services.jmap_client import JMAPError

    record: list = []
    admin = _admin_with({"MtaOutboundStrategy": []}, record)
    with pytest.raises(JMAPError):
        asyncio.run(
            admin._select_route(
                "smarthost", domains=["hotel-pilote.pierre-ai.fr"], strategy=None
            )
        )
    assert all(method != "x:MtaOutboundStrategy/set" for method, _ in record)


def test_select_route_confirms_by_reading_back():
    """L'activation **relit** la stratégie et vérifie la règle effective."""
    record: list = []
    strategy = {"id": "singleton", "route": {"else": "'mx'"}}
    admin = _admin_with({"MtaOutboundStrategy": [strategy]}, record)
    asyncio.run(
        admin._select_route(
            "smarthost", domains=["hotel-pilote.pierre-ai.fr"], strategy=strategy
        )
    )
    # Une écriture unique, puis une **relecture** de confirmation.
    assert [m for m, _ in record].count("x:MtaOutboundStrategy/set") == 1
    assert "x:MtaOutboundStrategy/get" in [m for m, _ in record]
    assert strategy["route"]["match"]["1"]["then"] == "'smarthost'"


def test_select_route_treats_a_refused_update_as_failure():
    """`notUpdated` est un **échec** : la règle refusée n'est pas confirmée."""
    from app.services.jmap_client import JMAPError

    strategy = {"id": "singleton", "route": {"else": "'mx'"}}
    admin = _admin_with(
        {"MtaOutboundStrategy": [strategy]}, refuse_strategy_update=True
    )
    with pytest.raises(JMAPError) as excinfo:
        asyncio.run(
            admin._select_route(
                "smarthost", domains=["hotel-pilote.pierre-ai.fr"], strategy=strategy
            )
        )
    assert "notUpdated" in str(excinfo.value)
    # La règle effective reste inchangée (aucune modification annoncée).
    assert strategy["route"] == {"else": "'mx'"}


def test_ensure_outbound_relay_reports_a_refused_route_write():
    """Une écriture de **route** refusée est traitée comme un échec explicite."""
    from app.services.jmap_client import JMAPError

    admin = _admin_with(
        {
            "MtaRoute": [
                {
                    "id": "r1",
                    "name": "smarthost",
                    "host": "ancien.test",
                    "description": RELAY_ROUTE_DESCRIPTION,
                }
            ],
            "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
        },
        refuse_route_update=True,
    )
    with pytest.raises(JMAPError) as excinfo:
        asyncio.run(
            admin.ensure_outbound_relay(
                host="smtp.relay.test",
                password_variable="PIERRE_RELAY_PASSWORD",
                name="smarthost",
                domains=["hotel-pilote.pierre-ai.fr"],
            )
        )
    assert "notUpdated" in str(excinfo.value)


def test_ensure_outbound_relay_stops_on_a_name_collision():
    """Régression : une route **opérateur** homonyme arrête l'activation **avant tout `/set`**.

    L'opérateur peut avoir une route **nommée comme celle que Brevo réclame** (ici
    `brevo-hotel-pilote`), pointant vers un **autre** hôte SMTP, avec une règle qui
    y envoie du courrier. Sans le marqueur de gestion (`description`), cette route
    ne doit **jamais** être réutilisée : sinon la règle continuerait de **nommer**
    la route tout en voyant son courrier partir vers Brevo. L'activation
    **s'arrête** donc sur une erreur qui **nomme** la collision, et la route
    **complète** comme la stratégie sortante restent **exactement** dans leur état
    initial. Ce test **échoue sur `8feaa3e`**, dont l'activation mettait à jour la
    route homonyme (et redirigeait ce courrier).
    """
    from app.services.stalwart_admin import RelayNameConflict

    operator_route = {
        "id": "r-op",
        "name": "brevo-hotel-pilote",
        "host": "smtp.operateur.test",
        "port": 25,
        "protocol": "smtp",
        "description": None,
        "auth": {"@type": "None"},
    }
    operator_route_snapshot = copy.deepcopy(operator_route)
    strategy_route = {
        "match": {
            "0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"},
            "1": {
                "if": "rcpt_domain == 'client.test'",
                "then": "'brevo-hotel-pilote'",
            },
        },
        "else": "'mx'",
    }
    objects = {
        "MtaRoute": [operator_route],
        "MtaOutboundStrategy": [
            {"id": "singleton", "route": copy.deepcopy(strategy_route)}
        ],
    }
    record: list = []
    admin = _admin_with(objects, record)

    with pytest.raises(RelayNameConflict) as excinfo:
        asyncio.run(
            admin.ensure_outbound_relay(
                host="smtp-relay.brevo.com",
                username="pierre",
                password_variable="PIERRE_RELAY_PASSWORD",
                name="brevo-hotel-pilote",
                domains=["hotel-pilote.pierre-ai.fr"],
            )
        )
    # L'erreur **nomme** la route en collision.
    assert "brevo-hotel-pilote" in str(excinfo.value)
    # Aucune écriture : ni route, ni stratégie sortante.
    assert all(method != "x:MtaRoute/set" for method, _ in record)
    assert all(method != "x:MtaOutboundStrategy/set" for method, _ in record)
    # Route **complète** et stratégie sortante **identiques** à l'état initial.
    assert objects["MtaRoute"] == [operator_route_snapshot]
    assert objects["MtaOutboundStrategy"][0]["route"] == strategy_route


def test_ensure_outbound_relay_keeps_the_route_when_creation_is_refused():
    """Nom pris **entre** la lecture et l'écriture : l'erreur est **gardée**.

    La lecture ne voit aucune route au nom demandé (⇒ création), mais Stalwart
    refuserait la création (`notCreated`) parce que le nom a été pris
    **entre-temps** : on **propage** l'erreur, sans toucher la stratégie sortante
    (aucune activation n'a lieu).
    """
    from app.services.jmap_client import JMAPError

    objects = {
        "MtaRoute": [],
        "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
    }
    record: list = []
    admin = _admin_with(objects, record, refuse_route_create=True)

    with pytest.raises(JMAPError) as excinfo:
        asyncio.run(
            admin.ensure_outbound_relay(
                host="smtp-relay.brevo.com",
                username="pierre",
                password_variable="PIERRE_RELAY_PASSWORD",
                name="brevo-hotel-pilote",
                domains=["hotel-pilote.pierre-ai.fr"],
            )
        )
    assert "notCreated" in str(excinfo.value)
    # La route créée entre-temps n'est **pas** touchée par ce provisioning.
    assert objects["MtaRoute"] == []
    assert all(method != "x:MtaOutboundStrategy/set" for method, _ in record)
    assert objects["MtaOutboundStrategy"][0]["route"] == {"else": "'mx'"}


def test_ensure_outbound_relay_under_a_distinct_name_keeps_the_smarthost_relay():
    """Activer `brevo-hotel-pilote` **à côté** d'un relais `smarthost` existant.

    Le relais `smarthost` de l'opérateur (route **et** règle) reste **intact** :
    seul le courrier du domaine pilote, expéditeur **authentifié**, emprunte la
    route Brevo. La règle existante continue de joindre `smarthost`, avec
    **exactement** la même condition.
    """
    smarthost_route = {
        "id": "r-smart",
        "name": "smarthost",
        "host": "smtp.smart.test",
        "description": None,
    }
    smarthost_snapshot = copy.deepcopy(smarthost_route)
    previous_route = {
        "match": {
            "0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"},
            "1": {"if": "sender_domain == 'partenaire.test'", "then": "'smarthost'"},
        },
        "else": "'mx'",
    }
    objects = {
        "MtaRoute": [smarthost_route],
        "MtaOutboundStrategy": [
            {"id": "singleton", "route": copy.deepcopy(previous_route)}
        ],
    }
    record: list = []
    admin = _admin_with(objects, record)

    created = asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp-relay.brevo.com",
            username="pierre",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="brevo-hotel-pilote",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    assert created is True
    # Le relais `smarthost` de l'opérateur n'est **pas** modifié.
    assert smarthost_route == smarthost_snapshot
    route_updates = [
        args["update"]
        for method, args in record
        if method == "x:MtaRoute/set" and "update" in args
    ]
    assert all("r-smart" not in update for update in route_updates)

    expression = objects["MtaOutboundStrategy"][0]["route"]
    base = {
        "is_local_domain(rcpt_domain)": False,
        "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'": False,
        "sender_domain == 'partenaire.test'": False,
    }
    # Courrier **pilote authentifié** → route Brevo dédiée.
    assert _branch_for(
        expression,
        {
            **base,
            "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'": True,
        }.__getitem__,
    ) == "'brevo-hotel-pilote'"
    # La règle existante joint toujours `smarthost`.
    assert _branch_for(
        expression, {**base, "sender_domain == 'partenaire.test'": True}.__getitem__
    ) == "'smarthost'"


def test_ensure_outbound_relay_reactivation_is_idempotent_then_restores():
    """Deux activations : **une** route Brevo, **une** série de branches, puis retour.

    La première activation **crée** la route `brevo-hotel-pilote` ; la seconde la
    **réutilise** (marqueur de gestion) sans en créer une deuxième, et ne laisse
    qu'**une** branche Brevo par domaine activé. La règle précédente, capturée
    avant la première écriture, est réinstallée **à l'identique**.
    """
    objects = {
        "MtaRoute": [],
        "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
    }
    previous: list = []
    admin = _admin_with(objects)

    first = asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp-relay.brevo.com",
            username="pierre",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="brevo-hotel-pilote",
            domains=["hotel-pilote.pierre-ai.fr"],
            on_previous=previous.append,
        )
    )
    second = asyncio.run(
        admin.ensure_outbound_relay(
            host="smtp-relay.brevo.com",
            username="pierre",
            password_variable="PIERRE_RELAY_PASSWORD",
            name="brevo-hotel-pilote",
            domains=["hotel-pilote.pierre-ai.fr"],
        )
    )
    assert (first, second) == (True, False)
    # **Une seule** route Brevo, malgré deux activations.
    brevo_routes = [
        route for route in objects["MtaRoute"] if route.get("name") == "brevo-hotel-pilote"
    ]
    assert len(brevo_routes) == 1
    assert brevo_routes[0]["description"] == RELAY_ROUTE_DESCRIPTION
    # **Une seule** branche Brevo pour le domaine activé.
    expression = objects["MtaOutboundStrategy"][0]["route"]
    brevo_branches = [
        branch
        for _, branch in sorted(expression["match"].items(), key=lambda item: int(item[0]))
        if branch.get("then") == "'brevo-hotel-pilote'"
    ]
    assert brevo_branches == [
        {
            "if": "source == 'authenticated' && sender_domain == 'hotel-pilote.pierre-ai.fr'",
            "then": "'brevo-hotel-pilote'",
        }
    ]
    # Retour arrière : la règle **précédente** est réinstallée exactement.
    assert previous == [{"else": "'mx'"}]
    asyncio.run(admin.restore_outbound_route(previous[0]))
    assert objects["MtaOutboundStrategy"][0]["route"] == previous[0]


def test_relay_name_defaults_to_the_dedicated_brevo_route():
    """Le nom de route **par défaut** du pilote est la route dédiée `brevo-hotel-pilote`.

    Sans surcharge `PREPROD_RELAY_NAME`, le provisionnement vise la route dédiée
    (le `description` de gestion la distingue d'une route homonyme de l'opérateur).
    """
    from app.services.stalwart_admin import DEFAULT_RELAY_NAME

    assert DEFAULT_RELAY_NAME == "brevo-hotel-pilote"
    # `settings.RELAY_NAME` est le défaut : aucune surcharge dans l'environnement de test.
    assert settings.RELAY_NAME == DEFAULT_RELAY_NAME


def test_ensure_outbound_relay_signals_a_leftover_route_when_activation_fails():
    """Route écrite mais activation refusée : l'état effectif est **signalé**.

    La route a été écrite, mais la stratégie n'a pas été confirmée : le message
    distingue explicitement ce qui **reste en place** (`relayLeftoverRoute`).
    """
    from app.services.jmap_client import JMAPError

    admin = _admin_with(
        {
            "MtaRoute": [],
            "MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}],
        },
        refuse_strategy_update=True,
    )
    with pytest.raises(JMAPError) as excinfo:
        asyncio.run(
            admin.ensure_outbound_relay(
                host="smtp.relay.test",
                password_variable="PIERRE_RELAY_PASSWORD",
                name="smarthost",
                domains=["hotel-pilote.pierre-ai.fr"],
            )
        )
    assert "relayLeftoverRoute" in str(excinfo.value)


def test_restore_outbound_route_reports_a_refused_write():
    """Une restauration refusée (`notUpdated`) lève, au lieu d'annoncer un succès."""
    from app.services.jmap_client import JMAPError

    admin = _admin_with(
        {"MtaOutboundStrategy": [{"id": "singleton", "route": {"else": "'mx'"}}]},
        refuse_strategy_update=True,
    )
    with pytest.raises(JMAPError) as excinfo:
        asyncio.run(admin.restore_outbound_route())
    assert "notUpdated" in str(excinfo.value)
