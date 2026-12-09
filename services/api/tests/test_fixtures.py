"""Tests des fixtures T02 : jeu de données, ressources et corpus, hors réseau.

Un faux serveur JMAP (`httpx.MockTransport`) sert de session et d'API : on vérifie que
`corpus.seed` produit exactement les scénarios du cahier des charges, sans Stalwart réel.
"""

from __future__ import annotations

import asyncio
import base64
import json

import httpx

from fixtures import assets, corpus, dataset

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
