"""Tests des fixtures T02 : jeu de données, ressources et corpus, hors réseau.

Un faux serveur JMAP (`httpx.MockTransport`) sert de session et d'API : on vérifie que
`corpus.seed` produit exactement les scénarios du cahier des charges, sans Stalwart réel.
"""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from cryptography.fernet import Fernet

from fixtures import assets, corpus, dataset, pilot, settings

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

    async def ensure_account(self, address, password, *, description=None, reset_password=True):
        self.calls.append((address, password, reset_password))
        return f"id-{address}"

    async def ensure_submission_listener(self, port=587):
        self.listeners.append(port)
        return True


@pytest.fixture()
def pilot_env(monkeypatch):
    """Identifiants de pilote explicites, sur un domaine public de recette."""
    for name in settings.PILOT_REQUIRED:
        monkeypatch.setenv(name, f"valeur-{name}")
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "PILOT_DOMAIN", "hotel-pilote.pierre-ai.fr")
    monkeypatch.setattr(settings, "PILOT_HOTEL_NAME", "Hôtel Pilote")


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
    assert [mailbox.address for mailbox in pilote.mailboxes] == [
        "contact@hotel-pilote.pierre-ai.fr",
        "reservations@hotel-pilote.pierre-ai.fr",
        "direction@hotel-pilote.pierre-ai.fr",
    ]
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
    # site (aucun site existant, slug libre), puis les trois boîtes.
    cur = RecordingCursor(rows=[(1,), (5,), (6,), None, None, (10,), (11,), (12,)])
    connection = FakeConnection(cur)
    admin = FakeAdmin()
    journal: list[str] = []

    asyncio.run(pilot.provision(connection, admin, log=journal.append))

    # Les trois boîtes du site existent, sans jamais rejouer leur mot de passe.
    assert [call[0] for call in admin.calls] == [
        "contact@hotel-pilote.pierre-ai.fr",
        "reservations@hotel-pilote.pierre-ai.fr",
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
    # La direction est admin de son hôtel et ses trois boîtes lui sont rattachées.
    assert (
        "UPDATE users SET org_role = %s, access_migrated_at ="
        " COALESCE(access_migrated_at, NOW()) WHERE id = %s",
        ("admin", 6),
    ) in cur.queries
    assert [
        params for sql, params in cur.queries
        if sql.startswith("INSERT INTO user_mailboxes")
    ] == [(6, 10), (6, 11), (6, 12)]
    assert connection.commits == 1
    # Le relais sortant (587, STARTTLS) est garanti à chaque provisionnement.
    assert admin.listeners == [587]
    assert journal[-1].startswith("✅")


def _admin_with(objects, record):
    """`StalwartAdmin` dont l'API de gestion est remplacée par des doublures."""
    from app.services.stalwart_admin import StalwartAdmin

    admin = StalwartAdmin(httpx.AsyncClient(), "recovery", "secret", SESSION_URL)

    async def fake_objects(object_type):
        assert object_type == "NetworkListener"
        return objects

    async def fake_call(method, **arguments):
        record.append((method, arguments))
        return {}

    admin._objects = fake_objects
    admin.admin_call = fake_call
    return admin


def test_ensure_submission_listener_creates_on_587():
    record: list = []
    admin = _admin_with([{"bind": {"[::]:465": True}}, {"bind": {"[::]:25": True}}], record)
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
    admin = _admin_with([{"bind": {"[::]:587": True}}], record)
    assert asyncio.run(admin.ensure_submission_listener()) is False
    assert all(method != "x:NetworkListener/set" for method, _ in record)
