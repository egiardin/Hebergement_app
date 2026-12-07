"""Tests du routeur mail — Stalwart/JMAP entièrement simulé (hors réseau).

On remplace la dépendance `get_mail` par un `MailContext` construit sur un
`httpx.MockTransport` et un dépôt en mémoire : aucun accès réseau, aucune base
PostgreSQL, aucun serveur JMAP externe.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.fernet import Fernet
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
