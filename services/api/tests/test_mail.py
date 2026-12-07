"""Tests du routeur mail — Stalwart/JMAP entièrement simulé (hors réseau).

On remplace la dépendance `get_mail` par un `MailContext` construit sur un
`httpx.MockTransport` et un dépôt en mémoire : aucun accès réseau, aucune base
PostgreSQL, aucun serveur JMAP externe.
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app as fastapi_app
from app.routers import mail as mail_router
from app.routers.mail import MailContext

MAIL_PASSWORD = "HotelTest123!"
FERNET_KEY = Fernet.generate_key()
ENCRYPTED_PASSWORD = Fernet(FERNET_KEY).encrypt(MAIL_PASSWORD.encode()).decode("ascii")

# Session Stalwart réelle : endpoints annoncés sur l'origine publique injoignable.
SESSION = {
    "capabilities": {
        "urn:ietf:params:jmap:core": {"maxObjectsInGet": 500, "maxSizeUpload": 50000000},
        "urn:ietf:params:jmap:mail": {},
    },
    "primaryAccounts": {"urn:ietf:params:jmap:mail": "c"},
    "apiUrl": "https://localhost:8443/jmap/",
    "uploadUrl": "https://localhost:8443/jmap/upload/{accountId}/",
    "downloadUrl": "https://localhost:8443/jmap/download/{accountId}/{blobId}/{name}?accept={type}",
}

FOLDERS = [
    {"id": "f-inbox", "name": "Boîte de réception", "role": "inbox", "unreadEmails": 2, "totalEmails": 5},
    {"id": "f-sent", "name": "Envoyés", "role": "sent", "unreadEmails": 0, "totalEmails": 3},
    {"id": "f-drafts", "name": "Brouillons", "role": "drafts", "unreadEmails": 0, "totalEmails": 1},
    {"id": "f-archive", "name": "Archive", "role": None, "unreadEmails": 0, "totalEmails": 4},
]

ADDRESSES = [
    "contact@hotel-a.localhost",
    "reservations@hotel-a.localhost",
    "direction@hotel-a.localhost",
]


def mailbox_rows() -> list[dict]:
    return [
        {
            "id": index,
            "address": address,
            "display_name": display_name,
            "color_tag": color,
            "signature_html": "",
            "stalwart_principal": address,
            "credentials_encrypted": ENCRYPTED_PASSWORD,
            "is_default": index == 1,
        }
        for index, (address, display_name, color) in enumerate(
            zip(
                ADDRESSES,
                ("Réception", "Réservations", "Direction"),
                ("#568B47", "#103d2c", "#252722"),
            ),
            start=1,
        )
    ]


class FakeMailRepository:
    """Dépôt de messagerie en mémoire (interface de `MailRepository`)."""

    def __init__(self, mailboxes):
        self._mailboxes = mailboxes
        self.updated = None

    def list(self):
        return self._mailboxes

    def update_settings(self, mailbox_id, values):
        self.updated = (mailbox_id, dict(values))

    @asynccontextmanager
    async def serialize_draft(self, mailbox_id, draft_id):
        yield


def jmap_ok(method: str, result: dict) -> httpx.Response:
    return httpx.Response(200, json={"methodResponses": [[method, result, "0"]]})


def jmap_transport(records: list | None = None):
    """Transport JMAP simulé : GET session puis réponses Mailbox/get et Email/set."""
    log = records if records is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=SESSION)
        payload = json.loads(request.content)
        method, arguments, _ = payload["methodCalls"][0]
        if method == "Mailbox/get":
            return jmap_ok("Mailbox/get", {"accountId": "c", "list": [dict(f) for f in FOLDERS]})
        if method == "Email/set":
            updated = {message_id: {} for message_id in (arguments.get("update") or {})}
            return jmap_ok("Email/set", {"accountId": "c", "updated": updated})
        return httpx.Response(500)

    return httpx.MockTransport(handler)


class MailHarness:
    def __init__(self, repository):
        self.repository = repository
        self._clients = []

    def install(self, transport: httpx.MockTransport) -> TestClient:
        http = httpx.AsyncClient(transport=transport)
        self._clients.append(http)
        context = MailContext(self.repository, http)
        fastapi_app.dependency_overrides[mail_router.get_mail] = lambda: context
        fastapi_app.dependency_overrides[mail_router.get_repository] = lambda: self.repository
        return TestClient(fastapi_app)


@pytest.fixture()
def mail_app(monkeypatch):
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", FERNET_KEY.decode("ascii"))
    harness = MailHarness(FakeMailRepository(mailbox_rows()))
    yield harness
    fastapi_app.dependency_overrides.clear()
    for http in harness._clients:
        asyncio.run(http.aclose())


def test_accounts_lists_boxes_with_inbox_unread(mail_app):
    client = mail_app.install(jmap_transport())
    response = client.get("/api/mail/accounts")
    assert response.status_code == 200
    boxes = response.json()
    assert [box["address"] for box in boxes] == ADDRESSES
    assert all(box["unread_count"] == 2 for box in boxes)
    assert [box["is_default"] for box in boxes] == [True, False, False]


def test_folders_requires_a_single_mailbox_id(mail_app):
    client = mail_app.install(jmap_transport())
    assert client.get("/api/mail/folders").status_code == 422


def test_folders_single_mailbox_maps_roles(mail_app):
    client = mail_app.install(jmap_transport())
    response = client.get("/api/mail/folders", params={"mailbox_id": 1})
    assert response.status_code == 200
    folders = response.json()
    inbox = next(folder for folder in folders if folder["role"] == "inbox")
    assert inbox == {
        "id": "f-inbox",
        "name": "Boîte de réception",
        "role": "inbox",
        "unread_count": 2,
        "total_count": 5,
    }
    assert any(folder["role"] == "custom" for folder in folders)


def test_folders_unified_aggregates_every_mailbox(mail_app):
    client = mail_app.install(jmap_transport())
    response = client.get("/api/mail/folders", params={"mailbox_id": "all"})
    assert response.status_code == 200
    folders = response.json()
    inbox = next(folder for folder in folders if folder["role"] == "inbox")
    assert inbox["unread_count"] == 6  # 2 non-lus x 3 boîtes
    assert inbox["total_count"] == 15  # 5 messages x 3 boîtes
    custom_ids = [folder["id"] for folder in folders if folder["role"] == "custom"]
    assert custom_ids == ["1:f-archive", "2:f-archive", "3:f-archive"]


def test_connection_error_maps_to_502(mail_app):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("stalwart injoignable", request=request)

    client = mail_app.install(httpx.MockTransport(handler))
    response = client.get("/api/mail/accounts")
    assert response.status_code == 502
    assert response.json()["detail"] == "Le serveur de messagerie n’a pas pu traiter la demande."


def test_patch_message_sends_email_set(mail_app):
    records: list = []
    client = mail_app.install(jmap_transport(records))
    response = client.patch(
        "/api/mail/messages/m1",
        json={"mailbox_id": 1, "is_unread": False, "is_starred": True},
    )
    assert response.status_code == 204
    method, arguments, _ = json.loads(records[-1].content)["methodCalls"][0]
    assert method == "Email/set"
    assert arguments["update"]["m1"] == {
        "keywords/$seen": True,
        "keywords/$flagged": True,
    }


def test_patch_settings_validates_color_and_updates(mail_app):
    client = mail_app.install(jmap_transport())
    bad = client.patch("/api/mail/accounts/1/settings", json={"color_tag": "bleu"})
    assert bad.status_code == 422

    ok = client.patch(
        "/api/mail/accounts/1/settings",
        json={"display_name": "  Réception  ", "color_tag": "#103d2c"},
    )
    assert ok.status_code == 204
    assert mail_app.repository.updated == (
        1,
        {"display_name": "Réception", "color_tag": "#103d2c"},
    )


# --- T03 : isolation des comptes (organisation / boîte / pièce jointe) --------

def organization_row(mailbox_id: int, org_id: int, address: str, display_name: str) -> dict:
    """Ligne de `mailboxes` telle que la renvoie le dépôt, rattachée à une organisation."""
    return {
        "id": mailbox_id,
        "org_id": org_id,
        "address": address,
        "display_name": display_name,
        "color_tag": "#568B47",
        "signature_html": "",
        "stalwart_principal": address,
        "credentials_encrypted": ENCRYPTED_PASSWORD,
        "is_default": mailbox_id == 1,
    }


class FakeCursor:
    """Curseur psycopg2 minimal : ne simule que les deux requêtes de `MailRepository`."""

    def __init__(self, database: "FakeDatabase"):
        self._database = database
        self.rowcount = 0
        self._rows: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql: str, params: tuple = ()) -> None:
        statement = " ".join(sql.split())
        if statement.startswith("SELECT") and "FROM mailboxes" in statement:
            org_id = params[0]
            self._rows = [
                dict(row) for row in self._database.mailboxes if row["org_id"] == org_id
            ]
            self.rowcount = len(self._rows)
        elif statement.startswith("UPDATE mailboxes"):
            mailbox_id, org_id = params[-2], params[-1]
            self.rowcount = sum(
                1
                for row in self._database.mailboxes
                if row["id"] == mailbox_id and row["org_id"] == org_id
            )
        else:
            raise AssertionError(f"Requête non simulée par FakeCursor : {statement}")

    def fetchall(self) -> list[dict]:
        return list(self._rows)


class FakeDatabase:
    """Connexion PostgreSQL simulée, limitée aux requêtes réellement utilisées par `MailRepository`."""

    def __init__(self, mailboxes: list[dict]):
        self.mailboxes = mailboxes

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self, **_kwargs):
        return FakeCursor(self)

    def rollback(self):
        pass


TWO_ORGANIZATIONS = [
    organization_row(1, 1, "contact@hotel-a.localhost", "Réception"),
    organization_row(2, 1, "reservations@hotel-a.localhost", "Réservations"),
    organization_row(9, 2, "direction@hotel-b.localhost", "Direction B"),
]


def test_repository_list_is_scoped_to_organization():
    """Une lecture ne doit jamais remonter les boîtes d'une autre organisation."""
    database = FakeDatabase(TWO_ORGANIZATIONS)
    assert [row["id"] for row in mail_router.MailRepository(database, 1).list()] == [1, 2]
    assert [row["id"] for row in mail_router.MailRepository(database, 2).list()] == [9]


def test_repository_update_settings_rejects_foreign_mailbox():
    """La mutation porte sur `(id, org_id)` : une boîte hors organisation est introuvable."""
    database = FakeDatabase(TWO_ORGANIZATIONS)
    repository = mail_router.MailRepository(database, 1)
    with pytest.raises(HTTPException) as excinfo:
        repository.update_settings(9, {"display_name": "Direction B"})
    assert excinfo.value.status_code == 404
    repository.update_settings(1, {"display_name": "Réception"})  # boîte de l'organisation : OK


def test_get_repository_requires_an_organization():
    """Un porteur de jeton sans organisation ne peut pas accéder à la messagerie."""
    with pytest.raises(HTTPException) as excinfo:
        mail_router.get_repository(user={"id": 1, "org_id": None}, db=object())
    assert excinfo.value.status_code == 403


def test_get_repository_binds_the_user_organization():
    database = FakeDatabase([])
    repository = mail_router.get_repository(user={"id": 1, "org_id": 7}, db=database)
    assert isinstance(repository, mail_router.MailRepository)
    assert repository.org_id == 7
    assert repository.db is database


def test_mailbox_outside_organization_is_invisible(mail_app):
    """Le dépôt simulé ne rend que les boîtes de l'organisation : un id étranger vaut introuvable."""
    client = mail_app.install(jmap_transport())
    assert client.get("/api/mail/folders", params={"mailbox_id": 99}).status_code == 404
    assert client.get("/api/mail/threads", params={"mailbox_id": 99}).status_code == 404


def test_mailbox_selector_rejects_contradictory_scope(mail_app):
    client = mail_app.install(jmap_transport())
    response = client.get(
        "/api/mail/folders",
        params={"mailbox_id": 1},
        headers={"x-mailbox-id": "2"},
    )
    assert response.status_code == 422


def test_attachment_reference_is_bound_to_its_mailbox(mail_app):
    http = httpx.AsyncClient(transport=jmap_transport())
    context = MailContext(FakeMailRepository(mailbox_rows()), http)
    try:
        reference = context.attachment_ref(1, "b1", "devis.pdf", "application/pdf")
        assert context.resolve_attachment(reference, 1)[0] == 1
        with pytest.raises(HTTPException) as excinfo:
            context.resolve_attachment(reference, 2)
        assert excinfo.value.status_code == 404
    finally:
        asyncio.run(http.aclose())


def test_routes_bind_the_repository_to_the_token_organization(monkeypatch):
    """Bout en bout HTTP : le dépôt réel est construit depuis l'organisation du jeton."""
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", FERNET_KEY.decode("ascii"))
    database = FakeDatabase(TWO_ORGANIZATIONS)
    fastapi_app.dependency_overrides[mail_router.get_current_user] = (
        lambda: {"id": 1, "org_id": 1}
    )
    fastapi_app.dependency_overrides[mail_router.get_db] = lambda: database
    monkeypatch.setattr(
        mail_router, "http_client", lambda: httpx.AsyncClient(transport=jmap_transport())
    )
    try:
        with TestClient(fastapi_app) as client:
            response = client.get("/api/mail/accounts")
            assert response.status_code == 200
            assert [box["id"] for box in response.json()] == [1, 2]
            # La boîte de l'organisation B reste invisible depuis ce jeton.
            assert client.get("/api/mail/folders", params={"mailbox_id": 9}).status_code == 404
    finally:
        fastapi_app.dependency_overrides.clear()


def test_mail_routes_never_log_credentials(mail_app, caplog):
    client = mail_app.install(jmap_transport())
    with caplog.at_level(logging.DEBUG):
        assert client.get("/api/mail/accounts").status_code == 200
    assert MAIL_PASSWORD not in caplog.text
    assert ENCRYPTED_PASSWORD not in caplog.text
