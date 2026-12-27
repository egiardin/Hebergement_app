"""Tests du routeur mail — Stalwart/JMAP entièrement simulé (hors réseau).

On remplace la dépendance `get_mail` par un `MailContext` construit sur un
`httpx.MockTransport` et un dépôt en mémoire : aucun accès réseau, aucune base
PostgreSQL, aucun serveur JMAP externe.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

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
        "urn:ietf:params:jmap:submission": {},
        "urn:ietf:params:jmap:sieve": {},
        "urn:ietf:params:jmap:vacationresponse": {},
    },
    "primaryAccounts": {"urn:ietf:params:jmap:mail": "c"},
    "apiUrl": "https://localhost:8443/jmap/",
    "uploadUrl": "https://localhost:8443/jmap/upload/{accountId}/",
    "downloadUrl": "https://localhost:8443/jmap/download/{accountId}/{blobId}/{name}?accept={type}",
    "eventSourceUrl": (
        "https://localhost:8443/jmap/eventsource/"
        "?types={types}&closeafter={closeafter}&ping={ping}"
    ),
}

FOLDERS = [
    {"id": "f-inbox", "name": "Boîte de réception", "role": "inbox", "unreadEmails": 2, "totalEmails": 5},
    {"id": "f-sent", "name": "Envoyés", "role": "sent", "unreadEmails": 0, "totalEmails": 3},
    {"id": "f-drafts", "name": "Brouillons", "role": "drafts", "unreadEmails": 0, "totalEmails": 1},
    {"id": "f-junk", "name": "Indésirables", "role": "junk", "unreadEmails": 1, "totalEmails": 2},
    {"id": "f-trash", "name": "Corbeille", "role": "trash", "unreadEmails": 0, "totalEmails": 1},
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
            "signature_photo_file_id": None,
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
        # Dépôt technique : aucun droit résolu (le contrôle d'accès n'est pas
        # exercé ici — il l'est par les tests dédiés aux permissions).
        self.permissions = None
        self.privileged = False
        # Boîtes retirées du login **en cours de session** (retrait de droit) :
        # elles restent listées (le compte est actif) mais deviennent invisibles.
        self.invisible: set[int] = set()

    def require(self, permission):
        return None

    def has_permission(self, permission):
        return True

    def list(self):
        return self._mailboxes

    def is_visible(self, mailbox_id):
        """Revalide l'accès à une **boîte précise** (voir `MailContext.mailbox_visible`)."""
        return mailbox_id not in self.invisible

    def update_settings(self, mailbox_id, values):
        self.updated = (mailbox_id, dict(values))

    def set_signature_photo(self, mailbox_id, file_id):
        """Pose/retire la photo d'une boîte (comme `MailRepository`)."""
        if mailbox_id in self.invisible:
            raise mail_router.fail(404, "Cette boîte de messagerie est introuvable.")
        self.updated = (mailbox_id, {"signature_photo_file_id": file_id})
        for row in self._mailboxes:
            if row["id"] == mailbox_id:
                row["signature_photo_file_id"] = file_id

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


# --- T06 : simulation JMAP complète (Email/query, Thread/get, Email/get, Email/set) ---

def basic_principal(request: httpx.Request) -> str:
    """Adresse (principal Stalwart) portée par l'en-tête Basic : identifie la boîte."""
    _, _, token = request.headers.get("authorization", "").partition(" ")
    return base64.b64decode(token).decode("utf-8").split(":", 1)[0]


def jmap_timestamp(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def message_row(
    message_id: str,
    thread_id: str,
    folder: str,
    received_at: str,
    *,
    subject: str | None = None,
    preview: str | None = None,
    keywords: dict | None = None,
    has_attachment: bool = False,
    sender: list | None = None,
) -> dict:
    return {
        "id": message_id,
        "threadId": thread_id,
        "receivedAt": received_at,
        "subject": subject if subject is not None else f"Sujet {message_id}",
        "preview": preview if preview is not None else f"Aperçu {message_id}",
        "from": sender or [{"name": "Alice", "email": "alice@example.com"}],
        "keywords": {"$seen": True} if keywords is None else keywords,
        "hasAttachment": has_attachment,
        "mailboxIds": {folder: True},
    }


def detail_row(
    message_id: str,
    thread_id: str,
    folder: str,
    received_at: str,
    *,
    subject: str = "Sujet",
    text: str | None = None,
    html: str | None = None,
    to: list | None = None,
    cc: list | None = None,
    reply_to: list | None = None,
    message_id_header: list | None = None,
    references: list | None = None,
    attachments: list | None = None,
) -> dict:
    """Message enrichi des propriétés de détail (corps, en-têtes RFC, pièces jointes).

    `message_id_header` alimente la construction des réponses (`inReplyTo` /
    `references`) ; `html` sert à éprouver l'assainissement côté lecture.
    """
    row = message_row(message_id, thread_id, folder, received_at, subject=subject)
    row["sentAt"] = received_at
    row["to"] = to if to is not None else [{"name": "Bob", "email": "bob@example.com"}]
    row["cc"] = cc or []
    row["htmlBody"] = [{"partId": "h", "type": "text/html"}]
    row["textBody"] = [{"partId": "t", "type": "text/plain"}]
    row["bodyValues"] = {
        "h": {"value": html if html is not None else f"<p>{subject}</p>"},
        "t": {"value": text if text is not None else subject},
    }
    row["attachments"] = attachments or []
    if reply_to is not None:
        row["replyTo"] = reply_to
    if message_id_header is not None:
        row["messageId"] = message_id_header
    if references is not None:
        row["references"] = references
    return row


def address_haystack(message: dict, *fields: str) -> str:
    return " ".join(
        f"{part.get('name', '')} {part.get('email', '')}"
        for field in fields
        for part in message.get(field) or []
    )


def matches_filter(message: dict, condition: dict) -> bool:
    """Évalue un filtre JMAP sur un message (sous-ensemble utilisé par le routeur)."""
    if not condition:
        return True
    operator = condition.get("operator")
    if operator:
        conditions = condition.get("conditions") or []
        if operator == "AND":
            return all(matches_filter(message, item) for item in conditions)
        if operator == "OR":
            return any(matches_filter(message, item) for item in conditions)
        if operator == "NOT":
            return not any(matches_filter(message, item) for item in conditions)
        raise AssertionError(f"opérateur non simulé : {operator}")
    if "inMailbox" in condition:
        return condition["inMailbox"] in (message.get("mailboxIds") or {})
    if "hasKeyword" in condition:
        return bool((message.get("keywords") or {}).get(condition["hasKeyword"]))
    if "notKeyword" in condition:
        return not (message.get("keywords") or {}).get(condition["notKeyword"])
    if "hasAttachment" in condition:
        return bool(message.get("hasAttachment")) == condition["hasAttachment"]
    if "after" in condition:
        return jmap_timestamp(message["receivedAt"]) > jmap_timestamp(condition["after"])
    if "before" in condition:
        return jmap_timestamp(message["receivedAt"]) < jmap_timestamp(condition["before"])
    if "from" in condition:
        return condition["from"].casefold() in address_haystack(message, "from").casefold()
    if "to" in condition:
        return condition["to"].casefold() in address_haystack(message, "to").casefold()
    if "cc" in condition:
        return condition["cc"].casefold() in address_haystack(message, "cc").casefold()
    if "bcc" in condition:
        return condition["bcc"].casefold() in address_haystack(message, "bcc").casefold()
    if "subject" in condition:
        return condition["subject"].casefold() in (message.get("subject") or "").casefold()
    if "body" in condition:
        return condition["body"].casefold() in (message.get("preview") or "").casefold()
    if "text" in condition:
        haystack = " ".join((
            message.get("subject", ""),
            message.get("preview", ""),
            address_haystack(message, "from", "to", "cc", "bcc"),
        )).casefold()
        return condition["text"].casefold() in haystack
    if "header" in condition:
        name, value = condition["header"][0], condition["header"][1]
        prefix = f"header:{name}:"
        for key, stored in message.items():
            if key.startswith(prefix):
                values = stored if isinstance(stored, list) else [stored]
                if value in values:
                    return True
        return False
    raise AssertionError(f"filtre non simulé : {condition}")


def mailbox_list(messages: list[dict]) -> list[dict]:
    """Compteurs recalculés depuis les messages : les actions les font bouger."""
    result = []
    for folder in FOLDERS:
        members = [m for m in messages if folder["id"] in (m.get("mailboxIds") or {})]
        unread = sum(1 for m in members if not (m.get("keywords") or {}).get("$seen"))
        result.append({**folder, "unreadEmails": unread, "totalEmails": len(members)})
    return result


def query_result(messages: list[dict], arguments: dict) -> dict:
    matched = [m for m in messages if matches_filter(m, arguments.get("filter") or {})]
    matched.sort(key=lambda m: (-jmap_timestamp(m["receivedAt"]), m["id"]))
    if arguments.get("collapseThreads"):
        seen: set[str] = set()
        collapsed = []
        for message in matched:
            if message["threadId"] in seen:
                continue
            seen.add(message["threadId"])
            collapsed.append(message)
        matched = collapsed
    total = len(matched)
    position = arguments.get("position") or 0
    limit = arguments.get("limit")
    window = matched[position:] if limit is None else matched[position:position + limit]
    return {"ids": [m["id"] for m in window], "total": total, "queryState": "q1"}


def thread_list(messages: list[dict], arguments: dict) -> list[dict]:
    by_thread: dict[str, list[str]] = defaultdict(list)
    for message in sorted(messages, key=lambda m: (jmap_timestamp(m["receivedAt"]), m["id"])):
        by_thread[message["threadId"]].append(message["id"])
    return [
        {"id": thread_id, "emailIds": by_thread[thread_id]}
        for thread_id in arguments.get("ids") or []
        if thread_id in by_thread
    ]


def email_list(messages: list[dict], arguments: dict) -> list[dict]:
    index = {m["id"]: m for m in messages}
    properties = arguments.get("properties")
    result = []
    for message_id in arguments.get("ids") or []:
        message = index.get(message_id)
        if message is None:
            continue
        if properties:
            result.append({key: message[key] for key in properties if key in message})
        else:
            result.append(dict(message))
    return result


def apply_patch(message: dict, patch: dict) -> None:
    for key, value in patch.items():
        if key.startswith("keywords/"):
            keyword = key.split("/", 1)[1]
            keywords = message.setdefault("keywords", {})
            if value is None:
                keywords.pop(keyword, None)
            else:
                keywords[keyword] = value
        elif key == "mailboxIds":
            message["mailboxIds"] = dict(value)
        else:
            raise AssertionError(f"champ non simulé : {key}")


def set_result(messages: list[dict], arguments: dict) -> dict:
    index = {m["id"]: m for m in messages}
    updated = {}
    for message_id, patch in (arguments.get("update") or {}).items():
        message = index.get(message_id)
        if message is None:
            continue
        apply_patch(message, patch)
        updated[message_id] = {}
    return updated


def create_result(store: dict[str, list[dict]], principal: str, arguments: dict,
                  seq: list[int]) -> dict:
    """Crée les messages (`Email/set create`) avec des identifiants uniques.

    Un compteur partagé par principal évite deux créations successives — par
    exemple deux enregistrements de brouillon — ne reçoivent le même identifiant.
    """
    created = {}
    for key, payload in (arguments.get("create") or {}).items():
        seq[0] += 1
        new_id = f"created-{seq[0]}"
        # Un message créé reste interrogeable (`Email/query` le trie) : on lui
        # donne comme Stalwart une date de réception et un fil.
        entry = {
            **payload,
            "id": new_id,
            "receivedAt": "2026-12-09T00:00:00Z",
            "threadId": f"t-{new_id}",
        }
        store.setdefault(principal, []).append(entry)
        created[key] = {"id": new_id}
    return created


def submission_timing(payload: dict) -> tuple[str, str]:
    """`(sendAt, undoStatus)` d'une soumission d'après ses paramètres SMTP.

    `HOLDUNTIL`/`HOLDFOR` (RFC 4865) retiennent la remise : Stalwart calcule alors
    un `sendAt` futur et laisse la soumission `pending` (annulable). Sans retenue,
    la remise part aussitôt (`undoStatus: final`).
    """
    parameters = (
        ((payload.get("envelope") or {}).get("mailFrom") or {}).get("parameters") or {}
    )
    now = datetime.now(timezone.utc)
    if "HOLDUNTIL" in parameters:
        return parameters["HOLDUNTIL"], "pending"
    if "HOLDFOR" in parameters:
        moment = now + timedelta(seconds=int(parameters["HOLDFOR"]))
        return moment.isoformat().replace("+00:00", "Z"), "pending"
    return now.isoformat().replace("+00:00", "Z"), "final"


def submission_set_result(state: dict[str, list[dict]], store: dict[str, list[dict]],
                          principal: str, arguments: dict, seq: list[int],
                          *, cannot_unsend: bool = False) -> dict:
    """Simule `EmailSubmission/set` : création (retenue éventuelle) ou annulation.

    Une soumission créée est mémorisée dans `state` pour être listée et annulée ;
    le correctif `onSuccessUpdateEmail` est appliqué au message comme Stalwart.
    `cannot_unsend` simule une annulation trop tardive : la remise est déjà partie.
    """
    created: dict = {}
    updated: dict = {}
    not_updated: dict = {}
    for key, payload in (arguments.get("create") or {}).items():
        seq[0] += 1
        submission_id = f"submission-{seq[0]}"
        email_id = payload.get("emailId")
        send_at, undo = submission_timing(payload)
        state.setdefault(principal, []).append({
            "id": submission_id,
            "identityId": payload.get("identityId"),
            "emailId": email_id,
            "threadId": f"t-{email_id}",
            "sendAt": send_at,
            "undoStatus": undo,
        })
        created[key] = {
            "id": submission_id, "emailId": email_id,
            "sendAt": send_at, "undoStatus": undo,
        }
        patch = (arguments.get("onSuccessUpdateEmail") or {}).get(f"#{key}")
        if not email_id or not patch:
            continue
        for message in store.get(principal, []):
            if message.get("id") == email_id:
                apply_patch(message, patch)
    for submission_id, patch in (arguments.get("update") or {}).items():
        if cannot_unsend:
            not_updated[submission_id] = {"type": "cannotUnsend"}
            continue
        record = next(
            (item for item in state.get(principal, []) if item["id"] == submission_id),
            None,
        )
        if record is None:
            not_updated[submission_id] = {"type": "notFound"}
            continue
        if patch.get("undoStatus") == "canceled":
            record["undoStatus"] = "canceled"
        updated[submission_id] = {}
    result: dict = {"created": created, "updated": updated}
    if not_updated:
        result["notUpdated"] = not_updated
    return result


def destroy_result(store: dict[str, list[dict]], principal: str, arguments: dict) -> list:
    targets = set(arguments.get("destroy") or [])
    store[principal] = [
        message for message in store.get(principal, []) if message["id"] not in targets
    ]
    return sorted(targets)


def label_row(label_id: str, name: str, parent_id: str | None = None, **extra) -> dict:
    """Une boîte JMAP sans rôle standard : la représentation d'un libellé."""
    return {
        "id": label_id,
        "name": name,
        "role": None,
        "parentId": parent_id,
        "unreadEmails": 0,
        "totalEmails": 0,
        "isSubscribed": True,
        **extra,
    }


def mailbox_set_result(store: list[dict], messages: list[dict], seq: list[int],
                       arguments: dict) -> dict:
    """Exécute `Mailbox/set` sur les libellés d'une boîte, avec les règles Stalwart.

    Une boîte ayant encore des enfants est refusée (`mailboxHasChild`) ; une boîte
    dont un message ne tiendrait plus aucun rattachement est refusée
    (`mailboxHasEmail`). Détruire un libellé encore référencé par un message qui
    appartient **aussi** à un autre dossier le retire simplement du message.
    """
    index = {folder["id"]: folder for folder in store}
    result: dict = {
        "created": {}, "updated": {}, "destroyed": [],
        "notCreated": {}, "notUpdated": {}, "notDestroyed": {},
    }
    for key, payload in (arguments.get("create") or {}).items():
        seq[0] += 1
        new_id = f"lbl-{seq[0]}"
        entry = label_row(new_id, payload["name"], payload.get("parentId"))
        # Une boîte créée peut porter un rôle standard (ex. `snoozed` = « En
        # attente », T15) : on le conserve tel que Stalwart le ferait.
        if payload.get("role"):
            entry["role"] = payload["role"]
        store.append(entry)
        index[new_id] = entry
        result["created"][key] = {"id": new_id}
    for label_id, patch in (arguments.get("update") or {}).items():
        folder = index.get(label_id)
        if folder is None:
            result["notUpdated"][label_id] = {"type": "notFound"}
            continue
        if "name" in patch:
            folder["name"] = patch["name"]
        if "parentId" in patch:
            folder["parentId"] = patch["parentId"]
        result["updated"][label_id] = {}
    for label_id in (arguments.get("destroy") or []):
        folder = index.get(label_id)
        if folder is None:
            result["notDestroyed"][label_id] = {"type": "notFound"}
            continue
        if any(item.get("parentId") == label_id for item in store):
            result["notDestroyed"][label_id] = {"type": "mailboxHasChild"}
            continue
        if any(set(message.get("mailboxIds") or {}) == {label_id} for message in messages):
            result["notDestroyed"][label_id] = {"type": "mailboxHasEmail"}
            continue
        for message in messages:
            (message.get("mailboxIds") or {}).pop(label_id, None)
        store.remove(folder)
        del index[label_id]
        result["destroyed"].append(label_id)
    return result


def sieve_set_result(store: list[dict], arguments: dict, seq: list[int]) -> dict:
    """Simule `SieveScript/set` : création, mise à jour, destruction.

    Comme Stalwart, la destruction d'un script encore **actif** est refusée
    (`sieveIsActive`) : il faut d'abord le désactiver (`update isActive: false`).
    """
    created: dict = {}
    updated: dict = {}
    destroyed: list = []
    not_updated: dict = {}
    not_destroyed: dict = {}
    index = {script["id"]: script for script in store}
    for key, payload in (arguments.get("create") or {}).items():
        seq[0] += 1
        script_id = f"script-{seq[0]}"
        entry = {
            "id": script_id,
            "name": payload.get("name"),
            "blobId": payload.get("blobId"),
            "isActive": bool(payload.get("isActive")),
        }
        store.append(entry)
        index[script_id] = entry
        created[key] = {"id": script_id}
    for script_id, patch in (arguments.get("update") or {}).items():
        script = index.get(script_id)
        if script is None:
            not_updated[script_id] = {"type": "notFound"}
            continue
        for field in ("blobId", "name", "isActive"):
            if field in patch:
                script[field] = patch[field]
        updated[script_id] = {}
    for script_id in arguments.get("destroy") or []:
        script = index.get(script_id)
        if script is None:
            not_destroyed[script_id] = {"type": "notFound"}
            continue
        if script.get("isActive"):
            not_destroyed[script_id] = {"type": "sieveIsActive"}
            continue
        store.remove(script)
        destroyed.append(script_id)
    result: dict = {"created": created, "updated": updated, "destroyed": destroyed}
    if not_updated:
        result["notUpdated"] = not_updated
    if not_destroyed:
        result["notDestroyed"] = not_destroyed
    return result


# Synchronisation (T18) : états simulés par type JMAP. `SYNC_STATES` est l'état
# courant (`Foo/get`), `SYNC_NEXT` celui qu'annonce `Foo/changes` ; `Email` bouge
# par défaut. Le corps SSE porte un type suivi (`Email`, `Mailbox`), un type
# inconnu (`Foo`, à filtrer) et un événement `ping` (commentaire de maintien).
SYNC_STATES = {"Mailbox": "mb1", "Email": "e1", "Thread": "t1", "EmailSubmission": "s1"}
SYNC_NEXT = {"Mailbox": "mb2", "Email": "e2", "Thread": "t2", "EmailSubmission": "s2"}
EVENTS_BODY = (
    ": écoute\n\n"
    "event: state\n"
    'data: {"@type":"StateChange","changed":{"c":{"Email":"e2","Mailbox":"mb2","Foo":"x"}}}\n\n'
    "event: ping\n"
    "data: {}\n\n"
)


def mail_transport(store: dict[str, list[dict]], *, failing: set[str] | None = None,
                   records: list | None = None,
                   labels: dict[str, list[dict]] | None = None,
                   submission_status: int | None = None,
                   submissions: list | None = None,
                   submission_state: dict[str, list[dict]] | None = None,
                   sieve_state: dict[str, list[dict]] | None = None,
                   vacation_state: dict[str, dict] | None = None,
                   cannot_unsend: bool = False,
                   resync_types: set[str] | None = None,
                   push: bool = True) -> httpx.MockTransport:
    """Transport JMAP simulé et *état* par boîte (`store`), routé par principal.

    `failing` nomme les adresses injoignables : leurs requêtes lèvent une erreur
    de connexion, ce qui permet d'éprouver l'indisponibilité partielle.
    `labels` porte les libellés mutables d'une boîte (`Mailbox/set`), créés au fil
    du test comme le ferait Stalwart.
    `submission_status` force le code HTTP de `EmailSubmission/set` : une erreur
    5xx simule une issue **incertaine** (le serveur a peut-être accepté).
    `submissions` recueille les messages *effectivement* soumis (une remise
    acceptée) : c'est le compteur des remises.
    `submission_state` conserve les soumissions créées (listables, annulables) ;
    `cannot_unsend` fait échouer une annulation comme si la remise était partie.
    `sieve_state` porte les scripts Sieve mutables par boîte (T17), avec leurs
    blobs en mémoire pour l'aller-retour `upload`/`download`.
    `vacation_state` porte le singleton `VacationResponse` mutable par boîte (T17).
    `resync_types` fait répondre `cannotCalculateChanges` au `Foo/changes` d'un
    type (état trop ancien, T18) ; `push` retiré de la session ⇒ pas de flux
    d'événements (`eventSourceUrl` absent), pour éprouver le repli en sondage.
    """
    log = records if records is not None else []
    failing = failing or set()
    labels = labels if labels is not None else {}
    state = submission_state if submission_state is not None else {}
    scripts = sieve_state if sieve_state is not None else {}
    vacations = vacation_state if vacation_state is not None else {}
    resync = resync_types or set()
    session = SESSION if push else {
        key: value for key, value in SESSION.items() if key != "eventSourceUrl"
    }
    blobs: dict[str, str] = {}
    seq = [0]
    email_seq = [0]
    submission_seq = [0]
    sieve_seq = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(request)
        if "/eventsource/" in request.url.path:
            return httpx.Response(
                200, content=EVENTS_BODY.encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )
        if "/download/" in request.url.path:
            blob_id = request.url.path.split("/download/", 1)[1].split("/")[1]
            return httpx.Response(200, content=blobs.get(blob_id, "").encode("utf-8"))
        if request.method == "GET":
            return httpx.Response(200, json=session)
        principal = basic_principal(request)
        if principal in failing:
            raise httpx.ConnectError("boîte injoignable", request=request)
        if "/upload/" in request.url.path:
            sieve_seq[0] += 1
            blob_id = f"blob-{sieve_seq[0]}"
            blobs[blob_id] = request.content.decode("utf-8")
            return httpx.Response(200, json={
                "accountId": "c",
                "blobId": blob_id,
                "type": request.headers.get("content-type", "application/octet-stream"),
                "size": len(request.content),
            })
        payload = json.loads(request.content)
        method, arguments, _ = payload["methodCalls"][0]
        messages = store.get(principal, [])
        if method.endswith("/changes"):
            type_name = method.split("/", 1)[0]
            if type_name in resync:
                return jmap_ok("error", {"type": "cannotCalculateChanges"})
            result = {
                "accountId": "c",
                "oldState": SYNC_STATES.get(type_name, "s1"),
                "newState": SYNC_NEXT.get(type_name, "s2"),
                "hasMoreChanges": False,
            }
            if type_name == "Email":
                result["updated"] = ["m1"]
            else:
                result["created"] = []
                result["updated"] = []
                result["destroyed"] = []
            return jmap_ok(method, result)
        if method == "SieveScript/get":
            listing = [
                {key: item.get(key) for key in ("id", "name", "blobId", "isActive")}
                for item in scripts.get(principal, [])
            ]
            return jmap_ok("SieveScript/get", {
                "accountId": "c", "list": listing, "state": "sv1",
            })
        if method == "SieveScript/set":
            result = sieve_set_result(
                scripts.setdefault(principal, []), arguments, sieve_seq
            )
            return jmap_ok("SieveScript/set", {"accountId": "c", **result})
        if method == "Identity/get":
            return jmap_ok("Identity/get", {
                "accountId": "c", "list": [{"id": "identity-1", "email": principal}],
            })
        if method == "VacationResponse/get":
            item = vacations.get(principal) or {
                "id": "singleton", "isEnabled": False, "fromDate": None,
                "toDate": None, "subject": None, "textBody": None, "htmlBody": None,
            }
            return jmap_ok("VacationResponse/get", {
                "accountId": "c", "state": "va1", "list": [dict(item)], "notFound": [],
            })
        if method == "VacationResponse/set":
            update = (arguments.get("update") or {}).get("singleton")
            if update is None:
                return jmap_ok("VacationResponse/set", {
                    "accountId": "c", "updated": {},
                    "notUpdated": {"singleton": {"type": "invalidProperties"}},
                })
            current = vacations.setdefault(principal, {"id": "singleton"})
            for field in (
                "isEnabled", "fromDate", "toDate", "subject", "textBody", "htmlBody",
            ):
                if field in update:
                    current[field] = update[field]
            return jmap_ok("VacationResponse/set", {
                "accountId": "c", "oldState": "va1", "newState": "va2",
                "updated": {"singleton": None},
            })
        if method == "Mailbox/get":
            listing = mailbox_list(messages) + labels.get(principal, [])
            return jmap_ok("Mailbox/get", {
                "accountId": "c", "list": listing, "state": SYNC_STATES["Mailbox"],
            })
        if method == "Mailbox/set":
            result = mailbox_set_result(
                labels.setdefault(principal, []), messages, seq, arguments
            )
            return jmap_ok("Mailbox/set", {"accountId": "c", **result})
        if method == "Email/query":
            return jmap_ok("Email/query", {"accountId": "c", **query_result(messages, arguments)})
        if method == "Thread/get":
            return jmap_ok("Thread/get", {
                "accountId": "c", "list": thread_list(messages, arguments), "state": "t1",
            })
        if method == "Email/get":
            return jmap_ok("Email/get", {
                "accountId": "c", "list": email_list(messages, arguments), "state": "e1",
            })
        if method == "Email/set":
            result = {"accountId": "c", "updated": set_result(messages, arguments)}
            if arguments.get("create"):
                result["created"] = create_result(store, principal, arguments, email_seq)
            if arguments.get("destroy"):
                result["destroyed"] = destroy_result(store, principal, arguments)
            return jmap_ok("Email/set", result)
        if method == "EmailSubmission/set":
            if submission_status is not None:
                return httpx.Response(submission_status)
            result = submission_set_result(
                state, store, principal, arguments, submission_seq,
                cannot_unsend=cannot_unsend,
            )
            if submissions is not None:
                for item in (arguments.get("create") or {}).values():
                    submissions.append(item.get("emailId"))
            return jmap_ok("EmailSubmission/set", {"accountId": "c", **result})
        if method == "EmailSubmission/query":
            wanted = (arguments.get("filter") or {}).get("undoStatus")
            ids = [
                item["id"] for item in state.get(principal, [])
                if wanted is None or item["undoStatus"] == wanted
            ]
            return jmap_ok("EmailSubmission/query", {
                "accountId": "c", "ids": ids, "total": len(ids), "queryState": "s1",
            })
        if method == "EmailSubmission/get":
            kept = {item["id"]: item for item in state.get(principal, [])}
            listing = [
                kept[i] for i in (arguments.get("ids") or []) if i in kept
            ]
            return jmap_ok("EmailSubmission/get", {
                "accountId": "c", "list": listing, "state": "s1",
            })
        return httpx.Response(500)

    return httpx.MockTransport(handler)


_REAL_HTTP_CLIENT = mail_router.http_client


class MailHarness:
    def __init__(self, repository):
        self.repository = repository
        self._clients = []

    def _context(self, transport: httpx.MockTransport) -> MailContext:
        http = httpx.AsyncClient(transport=transport)
        self._clients.append(http)
        return MailContext(self.repository, http)

    def _wire(self, transport: httpx.MockTransport) -> None:
        fastapi_app.dependency_overrides[mail_router.get_repository] = lambda: self.repository
        # Le téléchargement d'une pièce jointe ouvre son propre client HTTP (il
        # doit vivre plus longtemps que la dépendance, pour le flux). On le
        # raccorde au même transport simulé que le reste de la messagerie.
        mail_router.http_client = lambda: self._context(transport).http

    def install(self, transport: httpx.MockTransport) -> TestClient:
        context = self._context(transport)
        fastapi_app.dependency_overrides[mail_router.get_mail] = lambda: context
        self._wire(transport)
        return TestClient(fastapi_app)

    def install_per_request(self, transport: httpx.MockTransport) -> TestClient:
        """Comme `install`, mais un `MailContext` neuf par requête (caches vidés)."""

        def override():
            yield self._context(transport)

        fastapi_app.dependency_overrides[mail_router.get_mail] = override
        self._wire(transport)
        return TestClient(fastapi_app)



@pytest.fixture()
def mail_app(monkeypatch):
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", FERNET_KEY.decode("ascii"))
    harness = MailHarness(FakeMailRepository(mailbox_rows()))
    yield harness
    fastapi_app.dependency_overrides.clear()
    mail_router.http_client = _REAL_HTTP_CLIENT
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

def organization_row(
    mailbox_id: int, org_id: int, address: str, display_name: str, state: str = "active"
) -> dict:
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
        "state": state,
    }


class FakeCursor:
    """Curseur psycopg2 minimal : ne simule que les requêtes de `MailRepository`."""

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
        if statement.startswith("SELECT") and "SELECT state FROM mailboxes" in statement:
            mailbox_id, org_id = params[0], params[1]
            match = next(
                (
                    row
                    for row in self._database.mailboxes
                    if row["id"] == mailbox_id and row["org_id"] == org_id
                ),
                None,
            )
            self._rows = [{"state": match.get("state", "active")}] if match else []
            self.rowcount = len(self._rows)
        elif statement.startswith("SELECT") and "FROM user_mailboxes" in statement:
            user_id = params[0]
            self._rows = [(mailbox_id,) for mailbox_id in sorted(self._database.grants.get(user_id, set()))]
            self.rowcount = len(self._rows)
        elif statement.startswith("SELECT") and "FROM mailboxes" in statement:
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

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeDatabase:
    """Connexion PostgreSQL simulée, limitée aux requêtes réellement utilisées par `MailRepository`."""

    def __init__(self, mailboxes: list[dict], grants: dict | None = None):
        self.mailboxes = mailboxes
        # Rattachements `user_id -> {mailbox_id}` pour le filtrage par droits (Lot 8).
        self.grants = grants or {}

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


def test_get_repository_carries_the_login():
    """Le dépôt porte l'identifiant du login pour borner les boîtes visibles (Lot 8)."""
    database = FakeDatabase([])
    repository = mail_router.get_repository(user={"id": 42, "org_id": 7}, db=database)
    assert repository.user_id == 42


def test_repository_list_filters_by_grants():
    """Un login rattaché à certaines adresses ne voit que celles-ci (Lot 8)."""
    database = FakeDatabase(TWO_ORGANIZATIONS, grants={5: {1}})
    assert [row["id"] for row in mail_router.MailRepository(database, 1, user_id=5).list()] == [1]


def test_repository_list_without_grants_is_empty():
    """Nouveau sens (migration 003) : une liste de rattachements **vide vaut zéro
    boîte**. L'ancien « propriétaire voit toutes les boîtes de l'organisation »
    n'existe plus : l'accès se donne par attribution explicite."""
    database = FakeDatabase(TWO_ORGANIZATIONS, grants={})
    assert mail_router.MailRepository(database, 1, user_id=5).list() == []


def test_repository_update_settings_hidden_mailbox_is_not_found():
    """Un réglage ne peut pas viser une adresse non rattachée au login."""
    database = FakeDatabase(TWO_ORGANIZATIONS, grants={5: {1}})
    repository = mail_router.MailRepository(database, 1, user_id=5)
    with pytest.raises(HTTPException) as excinfo:
        repository.update_settings(2, {"display_name": "Réservations"})
    assert excinfo.value.status_code == 404


# --- Suspension : une boîte non active n'est plus consultable ni expéditrice --

SUSPENDED_ORG = [
    organization_row(1, 1, "contact@hotel-a.localhost", "Réception"),
    organization_row(2, 1, "reservations@hotel-a.localhost", "Réservations", state="suspended"),
]


def test_repository_list_hides_non_active_mailboxes():
    """Une boîte suspendue disparaît de la messagerie (consultation et envois bloqués)."""
    database = FakeDatabase(SUSPENDED_ORG)
    assert [row["id"] for row in mail_router.MailRepository(database, 1).list()] == [1]


def test_repository_is_visible_requires_active_state():
    """`is_visible` refuse une boîte suspendue : un flux ouvert cesse d'être alimenté."""
    database = FakeDatabase(SUSPENDED_ORG, grants={5: {1, 2}})
    repository = mail_router.MailRepository(database, 1, user_id=5)
    assert repository.is_visible(1) is True
    assert repository.is_visible(2) is False


def test_repository_is_visible_rejects_foreign_mailbox():
    """Une boîte hors organisation n'est jamais visible, même active."""
    database = FakeDatabase(TWO_ORGANIZATIONS)
    assert mail_router.MailRepository(database, 1).is_visible(9) is False


def test_pending_suspension_blocks_access_immediately():
    """Suspension **en cours** (`suspending`) : la boîte est déjà coupée côté Pierre.

    La liste des boîtes et la revalidation d'un flux ouvert (`is_visible`) la
    retirent **immédiatement**, sans attendre la confirmation Stalwart.
    """
    rows = [
        organization_row(1, 1, "contact@hotel-a.localhost", "Réception"),
        organization_row(2, 1, "resa@hotel-a.localhost", "Réservations", state="suspending"),
    ]
    database = FakeDatabase(rows, grants={5: {1, 2}})
    repository = mail_router.MailRepository(database, 1, user_id=5)
    assert repository.is_visible(2) is False
    assert [row["id"] for row in repository.list()] == [1]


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
        reference = context.attachment_ref(1, "b1", "devis.pdf", "application/pdf", 45120)
        assert context.resolve_attachment(reference, 1)[0] == 1
        assert context.resolve_attachment(reference, 1)[4] == 45120
        with pytest.raises(HTTPException) as excinfo:
            context.resolve_attachment(reference, 2)
        assert excinfo.value.status_code == 404
    finally:
        asyncio.run(http.aclose())


def test_tampered_attachment_reference_is_rejected(mail_app):
    """Modifier la charge utile sans resigner casse le sceau HMAC : référence invalide (422)."""
    http = httpx.AsyncClient(transport=jmap_transport())
    context = MailContext(FakeMailRepository(mailbox_rows()), http)
    try:
        reference = context.attachment_ref(1, "b1", "devis.pdf", "application/pdf", 45120)
        _, tag = reference.split(".")
        forged_payload = json.dumps(
            [2, "b1", "devis.pdf", "application/pdf", 45120],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        forged = f"{base64.urlsafe_b64encode(forged_payload).rstrip(b'=').decode('ascii')}.{tag}"
        with pytest.raises(HTTPException) as excinfo:
            context.resolve_attachment(forged, "all")
        assert excinfo.value.status_code == 422
    finally:
        asyncio.run(http.aclose())


def test_routes_bind_the_repository_to_the_token_organization(monkeypatch):
    """Bout en bout HTTP : le dépôt réel est construit depuis l'organisation du jeton."""
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", FERNET_KEY.decode("ascii"))
    # Les boîtes sont attribuées explicitement au login (liste vide = zéro boîte).
    database = FakeDatabase(TWO_ORGANIZATIONS, grants={1: {1, 2}})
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


# --- T06 : listes, vues, compteurs -------------------------------------------

CONTACT = "contact@hotel-a.localhost"
RESERVATIONS = "reservations@hotel-a.localhost"
DIRECTION = "direction@hotel-a.localhost"


def test_folders_expose_virtual_views_in_order(mail_app):
    """La navigation intercale « Suivis », « Programmés » et « Tous les messages »
    entre les dossiers standard (T14 : « Programmés » s'ajoute après Brouillons)."""
    client = mail_app.install(jmap_transport())
    folders = client.get("/api/mail/folders", params={"mailbox_id": 1}).json()
    assert [folder["role"] for folder in folders] == [
        "inbox", "starred", "sent", "drafts", "scheduled", "all-mail", "junk",
        "trash", "custom",
    ]
    starred = next(folder for folder in folders if folder["role"] == "starred")
    assert starred == {
        "id": "starred",
        "name": "Suivis",
        "role": "starred",
        "unread_count": None,
        "total_count": None,
    }
    scheduled = next(folder for folder in folders if folder["role"] == "scheduled")
    assert scheduled == {
        "id": "scheduled",
        "name": "Programmés",
        "role": "scheduled",
        "unread_count": None,
        "total_count": None,
    }


def test_all_mail_view_excludes_trash_and_junk(mail_app):
    store = {
        CONTACT: [
            message_row("m-inbox", "t-inbox", "f-inbox", "2026-12-07T10:00:00Z"),
            message_row("m-sent", "t-sent", "f-sent", "2026-12-07T09:00:00Z"),
            message_row("m-junk", "t-junk", "f-junk", "2026-12-07T08:00:00Z"),
            message_row("m-trash", "t-trash", "f-trash", "2026-12-07T07:00:00Z"),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": "all-mail"}
    ).json()
    assert body["total"] == 2
    assert [item["thread_id"] for item in body["items"]] == ["t-inbox", "t-sent"]


def test_starred_view_keeps_only_flagged_messages(mail_app):
    store = {
        CONTACT: [
            message_row(
                "m-star", "t-star", "f-inbox", "2026-12-07T10:00:00Z",
                keywords={"$seen": True, "$flagged": True},
            ),
            message_row("m-plain", "t-plain", "f-inbox", "2026-12-07T09:00:00Z"),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": "starred"}
    ).json()
    assert body["total"] == 1
    assert [item["thread_id"] for item in body["items"]] == ["t-star"]
    assert body["items"][0]["is_starred"] is True


def test_total_counts_threads_not_messages(mail_app):
    """`total` compte des fils ; `message_count` expose le nombre de messages."""
    store = {
        CONTACT: [
            message_row("h-1", "thread-h", "f-inbox", "2026-12-07T09:00:00Z"),
            message_row("h-2", "thread-h", "f-inbox", "2026-12-07T10:00:00Z"),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["message_count"] == 2


def test_unified_order_is_stable_on_equal_dates(mail_app):
    """À date égale, le départage par boîte garde un ordre unifié déterministe."""
    store = {
        CONTACT: [message_row("m-1", "t-1", "f-inbox", "2026-12-07T10:00:00Z")],
        RESERVATIONS: [message_row("m-2", "t-2", "f-inbox", "2026-12-07T10:00:00Z")],
        DIRECTION: [message_row("m-3", "t-3", "f-inbox", "2026-12-07T10:00:00Z")],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads", params={"mailbox_id": "all"}).json()
    assert [item["mailbox_id"] for item in body["items"]] == [1, 2, 3]
    assert [item["thread_id"] for item in body["items"]] == ["1:t-1", "2:t-2", "3:t-3"]


def test_unified_pagination_spans_accounts(mail_app):
    store = {
        CONTACT: [
            message_row("a-1", "ta-1", "f-inbox", "2026-12-07T10:00:00Z"),
            message_row("a-2", "ta-2", "f-inbox", "2026-12-07T08:00:00Z"),
        ],
        RESERVATIONS: [
            message_row("b-1", "tb-1", "f-inbox", "2026-12-07T09:00:00Z"),
            message_row("b-2", "tb-2", "f-inbox", "2026-12-07T07:00:00Z"),
        ],
        DIRECTION: [
            message_row("c-1", "tc-1", "f-inbox", "2026-12-07T06:00:00Z"),
        ],
    }
    client = mail_app.install(mail_transport(store))

    def page(number):
        return client.get(
            "/api/mail/threads",
            params={"mailbox_id": "all", "page": number, "limit": 2},
        ).json()

    first, second, third = page(1), page(2), page(3)
    assert first["total"] == second["total"] == third["total"] == 5
    merged = [item["thread_id"] for item in first["items"] + second["items"] + third["items"]]
    assert merged == ["1:ta-1", "2:tb-1", "1:ta-2", "2:tb-2", "3:tc-1"]


def test_read_action_updates_folder_counters(mail_app):
    store = {
        CONTACT: [
            message_row("u-1", "tu-1", "f-inbox", "2026-12-07T10:00:00Z", keywords={}),
        ],
    }
    client = mail_app.install_per_request(mail_transport(store))

    def inbox_unread():
        folders = client.get("/api/mail/folders", params={"mailbox_id": 1}).json()
        return next(folder["unread_count"] for folder in folders if folder["role"] == "inbox")

    assert inbox_unread() == 1
    read = client.patch(
        "/api/mail/messages/u-1", json={"mailbox_id": 1, "is_unread": False}
    )
    assert read.status_code == 204
    assert inbox_unread() == 0


def test_unified_reports_unavailable_mailbox(mail_app):
    store = {
        CONTACT: [message_row("x-1", "tx-1", "f-inbox", "2026-12-07T10:00:00Z")],
        RESERVATIONS: [message_row("y-1", "ty-1", "f-inbox", "2026-12-07T09:00:00Z")],
    }
    client = mail_app.install(
        mail_transport(store, failing={DIRECTION})
    )
    body = client.get("/api/mail/threads", params={"mailbox_id": "all"}).json()
    assert body["total"] == 2
    assert [item["mailbox_id"] for item in body["items"]] == [1, 2]
    assert body["unavailable"] == [{
        "mailbox_id": 3,
        "kind": "unavailable",
        "reason": "Le serveur de messagerie n’a pas pu traiter la demande.",
    }]


def test_single_mailbox_unavailable_fails_the_page(mail_app):
    store = {CONTACT: [message_row("x-1", "tx-1", "f-inbox", "2026-12-07T10:00:00Z")]}
    client = mail_app.install(mail_transport(store, failing={CONTACT}))
    response = client.get("/api/mail/threads", params={"mailbox_id": 1})
    assert response.status_code == 502
    assert response.json()["detail"] == "Le serveur de messagerie n’a pas pu traiter la demande."


# --- T07 : lire un fil et agir sur le bon message ----------------------------

def test_thread_detail_returns_messages_oldest_first(mail_app):
    store = {
        CONTACT: [
            detail_row("m-late", "th-1", "f-inbox", "2026-12-07T11:00:00Z",
                       subject="Réservation", html="<p>récent</p>", text="récent"),
            detail_row("m-early", "th-1", "f-inbox", "2026-12-07T09:00:00Z",
                       subject="Réservation", html="<p>ancien</p>", text="ancien"),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads/th-1", params={"mailbox_id": 1}).json()
    assert body["thread_id"] == "th-1"
    assert body["subject"] == "Réservation"
    assert [message["id"] for message in body["messages"]] == ["m-early", "m-late"]
    assert body["messages"][0]["html_body"] == "<p>ancien</p>"
    assert body["messages"][0]["text_body"] == "ancien"
    assert body["messages"][0]["to"] == [{"name": "Bob", "email": "bob@example.com"}]


def test_thread_detail_keeps_accents_and_malformed_html_for_the_reader(mail_app):
    """Le backend ne réécrit pas le corps : accents et HTML mal formé arrivent tels quels."""
    store = {
        CONTACT: [
            detail_row(
                "m-accent", "th-2", "f-inbox", "2026-12-07T10:00:00Z",
                subject="Félicitations",
                text="Réponse accentuée, s'il vous plaît : été, à, ç",
                html='<p>Bonjour <b>gras <i>cassé</p>été<img src="cid:absent">',
            ),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads/th-2", params={"mailbox_id": 1}).json()
    message = body["messages"][0]
    assert message["text_body"] == "Réponse accentuée, s'il vous plaît : été, à, ç"
    assert message["html_body"] == '<p>Bonjour <b>gras <i>cassé</p>été<img src="cid:absent">'


def test_reply_uses_the_selected_message_reference(mail_app):
    """Répondre au premier message d'un fil en utilise les destinataires et la référence."""
    store = {
        CONTACT: [
            detail_row("first", "th-3", "f-inbox", "2026-12-07T09:00:00Z",
                       message_id_header=["<first@ex.fr>"], references=[]),
            detail_row("second", "th-3", "f-inbox", "2026-12-07T11:00:00Z",
                       message_id_header=["<second@ex.fr>"], references=["<first@ex.fr>"]),
        ],
    }
    records: list = []
    client = mail_app.install(mail_transport(store, records=records))

    def created_for(message_id):
        response = client.post("/api/mail/drafts", json={
            "mailbox_id": 1,
            "to": ["alice@example.com"],
            "subject": "Re: Réservation",
            "html_body": "<p>merci</p>",
            "in_reply_to": message_id,
        })
        assert response.status_code == 200
        for request in reversed(records):
            method, arguments, _ = json.loads(request.content)["methodCalls"][0]
            if method == "Email/set" and "create" in arguments:
                return arguments["create"]["draft"]
        raise AssertionError("aucun brouillon créé")

    first = created_for("first")
    assert first["inReplyTo"] == ["<first@ex.fr>"]
    assert first["references"] == ["<first@ex.fr>"]

    second = created_for("second")
    assert second["inReplyTo"] == ["<second@ex.fr>"]
    assert second["references"] == ["<first@ex.fr>", "<second@ex.fr>"]


def test_same_subject_without_thread_link_stays_separate(mail_app):
    store = {
        CONTACT: [
            detail_row("a", "thread-a", "f-inbox", "2026-12-07T10:00:00Z", subject="Facture"),
            detail_row("b", "thread-b", "f-inbox", "2026-12-07T09:00:00Z", subject="Facture"),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert body["total"] == 2
    assert [item["thread_id"] for item in body["items"]] == ["thread-a", "thread-b"]


# --- T08 : sélection, classement, déplacement et annulation ------------------

def labeled_row(message_id, thread_id, mailbox_ids, received_at, *, keywords=None):
    """Message portant plusieurs libellés (`mailboxIds`) à la fois."""
    row = message_row(
        message_id, thread_id, next(iter(mailbox_ids)), received_at, keywords=keywords
    )
    row["mailboxIds"] = dict(mailbox_ids)
    return row


def test_mass_archive_keeps_other_labels(mail_app):
    """Archiver retire la réception mais conserve les autres libellés : le message
    disparaît de Réception et reste dans Tous les messages."""
    store = {
        CONTACT: [
            labeled_row("m1", "t1", {"f-inbox": True, "f-clients": True}, "2026-12-07T10:00:00Z"),
        ],
    }
    client = mail_app.install_per_request(mail_transport(store))
    body = client.post("/api/mail/messages/actions", json={
        "action": "archive",
        "threads": [{"mailbox_id": 1, "thread_id": "t1"}],
    }).json()

    assert body["action"] == "archive"
    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    assert store[CONTACT][0]["mailboxIds"] == {"f-clients": True}

    inbox = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert inbox["total"] == 0
    all_mail = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": "all-mail"}
    ).json()
    assert all_mail["total"] == 1
    assert all_mail["items"][0]["thread_id"] == "t1"


def test_undo_restores_heterogeneous_initial_state(mail_app):
    """L'annulation rétablit chaque message dans son propre état antérieur : lu/non lu,
    étoilé, et ses libellés d'origine — pas un état uniforme."""
    store = {
        CONTACT: [
            labeled_row("m1", "t1", {"f-inbox": True, "f-clients": True},
                        "2026-12-07T10:00:00Z", keywords={}),
            labeled_row("m2", "t2", {"f-inbox": True, "f-other": True},
                        "2026-12-07T09:00:00Z", keywords={"$seen": True, "$flagged": True}),
        ],
    }
    client = mail_app.install_per_request(mail_transport(store))
    archive = client.post("/api/mail/messages/actions", json={
        "action": "archive",
        "threads": [
            {"mailbox_id": 1, "thread_id": "t1"},
            {"mailbox_id": 1, "thread_id": "t2"},
        ],
    }).json()

    assert archive["results"] == [{"mailbox_id": 1, "status": "ok", "count": 2, "failed": 0}]
    assert {m["id"]: m["mailboxIds"] for m in store[CONTACT]} == {
        "m1": {"f-clients": True},
        "m2": {"f-other": True},
    }
    assert archive["undo"] == [
        {"mailbox_id": 1, "message_id": "m1", "is_unread": True, "is_starred": False,
         "mailbox_ids": ["f-clients", "f-inbox"], "keywords": []},
        {"mailbox_id": 1, "message_id": "m2", "is_unread": False, "is_starred": True,
         "mailbox_ids": ["f-inbox", "f-other"], "keywords": ["$flagged", "$seen"]},
    ]

    undone = client.post("/api/mail/messages/actions", json={
        "action": "undo", "states": archive["undo"],
    }).json()
    assert undone["action"] == "undo"
    assert undone["results"] == [{"mailbox_id": 1, "status": "ok", "count": 2, "failed": 0}]

    restored = {m["id"]: m for m in store[CONTACT]}
    assert restored["m1"]["mailboxIds"] == {"f-inbox": True, "f-clients": True}
    assert restored["m1"]["keywords"] == {}
    assert restored["m2"]["mailboxIds"] == {"f-inbox": True, "f-other": True}
    assert restored["m2"]["keywords"] == {"$seen": True, "$flagged": True}


def test_mass_action_reports_each_mailbox(mail_app):
    """Une adresse injoignable n'empêche pas les autres d'aboutir : bilan par adresse."""
    store = {
        CONTACT: [message_row("a-1", "ta-1", "f-inbox", "2026-12-07T10:00:00Z", keywords={})],
        RESERVATIONS: [message_row("b-1", "tb-1", "f-inbox", "2026-12-07T09:00:00Z", keywords={})],
    }
    client = mail_app.install_per_request(mail_transport(store, failing={RESERVATIONS}))
    body = client.post("/api/mail/messages/actions", json={
        "action": "read",
        "threads": [
            {"mailbox_id": 1, "thread_id": "ta-1"},
            {"mailbox_id": 2, "thread_id": "tb-1"},
        ],
    }).json()

    assert body["results"] == [
        {"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0},
        {"mailbox_id": 2, "status": "error", "kind": "unavailable",
         "reason": "Le serveur de messagerie n’a pas pu traiter la demande.",
         "count": 0, "failed": 1},
    ]
    assert store[CONTACT][0]["keywords"]["$seen"] is True
    assert store[RESERVATIONS][0]["keywords"] == {}


def test_scope_resolves_every_matching_message_at_confirmation(mail_app):
    """« Tous les résultats » est figé côté serveur : la recherche est résolue en un
    ensemble de messages au moment de l'action, pas page par page."""
    store = {
        CONTACT: [
            message_row("s-1", "ts-1", "f-inbox", "2026-12-07T10:00:00Z",
                        subject="Facture 1", keywords={}),
            message_row("s-2", "ts-2", "f-inbox", "2026-12-07T09:00:00Z",
                        subject="Facture 2", keywords={}),
            message_row("s-3", "ts-3", "f-inbox", "2026-12-07T08:00:00Z",
                        subject="Autre", keywords={}),
        ],
    }
    client = mail_app.install_per_request(mail_transport(store))
    body = client.post("/api/mail/messages/actions", json={
        "action": "read",
        "mailbox_id": 1,
        "scope": {"folder_id": "f-inbox", "q": "Facture"},
    }).json()

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 2, "failed": 0}]
    state = {m["id"]: m["keywords"] for m in store[CONTACT]}
    assert state["s-1"].get("$seen") is True
    assert state["s-2"].get("$seen") is True
    assert state["s-3"] == {}


def test_list_becomes_empty_after_last_action(mail_app):
    """Après la dernière action, la page courante se vide sans laisser de ligne fantôme."""
    store = {
        CONTACT: [message_row("only", "t-only", "f-inbox", "2026-12-07T10:00:00Z")],
    }
    client = mail_app.install_per_request(mail_transport(store))
    assert client.get("/api/mail/threads", params={"mailbox_id": 1}).json()["total"] == 1

    body = client.post("/api/mail/messages/actions", json={
        "action": "trash",
        "threads": [{"mailbox_id": 1, "thread_id": "t-only"}],
    }).json()
    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]

    inbox = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert inbox["total"] == 0
    assert inbox["items"] == []
    trash = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": "f-trash"}
    ).json()
    assert trash["total"] == 1


def test_delete_destroys_messages_permanently(mail_app):
    """La suppression définitive détruit réellement les messages et n'est pas annulable."""
    store = {
        CONTACT: [message_row("d-1", "td-1", "f-trash", "2026-12-07T10:00:00Z")],
    }
    client = mail_app.install_per_request(mail_transport(store))
    body = client.post("/api/mail/messages/actions", json={
        "action": "delete",
        "threads": [{"mailbox_id": 1, "thread_id": "td-1"}],
    }).json()

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    assert body["undo"] == []
    assert store[CONTACT] == []


# --- T09 : libellés et recherche ---------------------------------------------

def test_create_label_trims_name_and_derives_color(mail_app):
    labels: dict[str, list] = {}
    client = mail_app.install_per_request(mail_transport({}, labels=labels))
    response = client.post(
        "/api/mail/labels", params={"mailbox_id": 1}, json={"name": "  Clients  "}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Clients"
    assert body["parent_id"] is None
    assert body["color"] == mail_router.label_color("Clients")
    assert labels[CONTACT][0]["name"] == "Clients"


def test_create_label_rejects_duplicate_at_same_level(mail_app):
    client = mail_app.install_per_request(mail_transport({}, labels={}))
    assert client.post(
        "/api/mail/labels", params={"mailbox_id": 1}, json={"name": "Clients"}
    ).status_code == 201
    duplicate = client.post(
        "/api/mail/labels", params={"mailbox_id": 1}, json={"name": "clients"}
    )
    assert duplicate.status_code == 409


def test_create_label_under_a_missing_parent_is_not_found(mail_app):
    client = mail_app.install_per_request(mail_transport({}, labels={}))
    response = client.post(
        "/api/mail/labels",
        params={"mailbox_id": 1},
        json={"name": "Enfant", "parent_id": "lbl-99"},
    )
    assert response.status_code == 404


def test_labels_endpoint_excludes_standard_folders(mail_app):
    labels = {CONTACT: [label_row("lbl-1", "Clients")]}
    client = mail_app.install(mail_transport({}, labels=labels))
    body = client.get("/api/mail/labels", params={"mailbox_id": 1}).json()
    ids = [item["id"] for item in body]
    assert "f-inbox" not in ids
    assert "lbl-1" in ids


def test_rename_then_nest_a_label(mail_app):
    labels: dict[str, list] = {CONTACT: []}
    client = mail_app.install_per_request(mail_transport({}, labels=labels))
    first = client.post(
        "/api/mail/labels", params={"mailbox_id": 1}, json={"name": "Clients"}
    ).json()
    second = client.post(
        "/api/mail/labels", params={"mailbox_id": 1}, json={"name": "Pro"}
    ).json()

    renamed = client.patch(
        f"/api/mail/labels/{second['id']}", params={"mailbox_id": 1},
        json={"name": "Pro Plus"},
    )
    assert renamed.status_code == 204
    nested = client.patch(
        f"/api/mail/labels/{second['id']}", params={"mailbox_id": 1},
        json={"parent_id": first["id"], "move": True},
    )
    assert nested.status_code == 204

    listing = {
        item["id"]: item
        for item in client.get("/api/mail/labels", params={"mailbox_id": 1}).json()
    }
    assert listing[second["id"]]["name"] == "Pro Plus"
    assert listing[second["id"]]["parent_id"] == first["id"]


def test_label_cannot_be_nested_under_its_own_descendant(mail_app):
    client = mail_app.install_per_request(mail_transport({}, labels={CONTACT: []}))
    parent = client.post(
        "/api/mail/labels", params={"mailbox_id": 1}, json={"name": "A"}
    ).json()
    child = client.post(
        "/api/mail/labels", params={"mailbox_id": 1},
        json={"name": "B", "parent_id": parent["id"]},
    ).json()
    response = client.patch(
        f"/api/mail/labels/{parent['id']}", params={"mailbox_id": 1},
        json={"parent_id": child["id"], "move": True},
    )
    assert response.status_code == 422


def test_delete_label_preserves_messages(mail_app):
    """Supprimer un libellé ne perd aucun message : les orphelins rejoignent la
    Réception, les autres survivent avec leurs libellés restants."""
    store = {
        CONTACT: [
            labeled_row("only", "t-only", {"lbl-1": True}, "2026-12-07T10:00:00Z"),
            labeled_row("both", "t-both", {"f-inbox": True, "lbl-1": True},
                        "2026-12-07T09:00:00Z"),
        ],
    }
    labels = {CONTACT: [label_row("lbl-1", "Clients")]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))

    body = client.delete("/api/mail/labels/lbl-1", params={"mailbox_id": 1}).json()
    assert body == {"deleted": 1, "preserved": 1}
    state = {message["id"]: set(message["mailboxIds"]) for message in store[CONTACT]}
    assert state["only"] == {"f-inbox"}
    assert state["both"] == {"f-inbox"}
    assert labels[CONTACT] == []


def test_delete_label_removes_descendants_deepest_first(mail_app):
    """Stalwart refuse de supprimer une boîte ayant des enfants : l'ordre compte."""
    labels = {CONTACT: [
        label_row("lbl-1", "A"),
        label_row("lbl-2", "A/B", parent_id="lbl-1"),
        label_row("lbl-3", "A/B/C", parent_id="lbl-2"),
    ]}
    client = mail_app.install_per_request(mail_transport({}, labels=labels))
    body = client.delete("/api/mail/labels/lbl-1", params={"mailbox_id": 1}).json()
    assert body == {"deleted": 3, "preserved": 0}
    assert labels[CONTACT] == []


def test_label_and_unlabel_actions_update_mailbox_ids(mail_app):
    store = {CONTACT: [message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z")]}
    labels = {CONTACT: [label_row("lbl-1", "Clients")]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))

    def run(action):
        return client.post("/api/mail/messages/actions", json={
            "action": action, "label_id": "lbl-1",
            "threads": [{"mailbox_id": 1, "thread_id": "t1"}],
        }).json()

    assert run("label")["results"] == [
        {"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}
    ]
    assert set(store[CONTACT][0]["mailboxIds"]) == {"f-inbox", "lbl-1"}
    assert run("unlabel")["results"] == [
        {"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}
    ]
    assert set(store[CONTACT][0]["mailboxIds"]) == {"f-inbox"}


def test_unlabel_never_orphans_a_message(mail_app):
    """Un message doit garder au moins une boîte : retirer son dernier libellé
    ne le laisse pas sans rattachement."""
    store = {CONTACT: [labeled_row("m1", "t1", {"lbl-1": True}, "2026-12-07T10:00:00Z")]}
    labels = {CONTACT: [label_row("lbl-1", "Clients")]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))
    body = client.post("/api/mail/messages/actions", json={
        "action": "unlabel", "label_id": "lbl-1",
        "threads": [{"mailbox_id": 1, "thread_id": "t1"}],
    }).json()
    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 0, "failed": 0}]
    assert set(store[CONTACT][0]["mailboxIds"]) == {"lbl-1"}


def test_search_covers_the_whole_mailbox_beyond_the_page(mail_app):
    """Le total reflète la boîte entière, pas seulement la page affichée."""
    store = {CONTACT: [
        message_row(f"m-{index}", f"t-{index}", "f-inbox",
                    f"2026-12-07T0{index}:00:00Z", subject="Facture")
        for index in range(1, 6)
    ]}
    client = mail_app.install(mail_transport(store))
    body = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "q": "Facture", "limit": 2}
    ).json()
    assert body["total"] == 5
    assert len(body["items"]) == 2


def test_search_by_label_hits_only_labeled_messages(mail_app):
    store = {CONTACT: [
        labeled_row("m1", "t1", {"f-inbox": True, "lbl-1": True}, "2026-12-07T10:00:00Z"),
        message_row("m2", "t2", "f-inbox", "2026-12-07T09:00:00Z"),
    ]}
    labels = {CONTACT: [label_row("lbl-1", "Clients")]}
    client = mail_app.install(mail_transport(store, labels=labels))
    body = client.get("/api/mail/threads", params={
        "mailbox_id": 1, "folder_id": "f-inbox", "q": 'label:"Clients"',
    }).json()
    assert body["total"] == 1
    assert body["items"][0]["thread_id"] == "t1"


def test_search_works_inside_spam(mail_app):
    """La recherche porte aussi sur Indésirables et Corbeille, sans les mélanger."""
    store = {CONTACT: [
        message_row("m-junk", "t-junk", "f-junk", "2026-12-07T10:00:00Z",
                    subject="Gagnez un voyage"),
        message_row("m-inbox", "t-inbox", "f-inbox", "2026-12-07T09:00:00Z",
                    subject="Gagnez un voyage"),
    ]}
    client = mail_app.install(mail_transport(store))
    junk = client.get(
        "/api/mail/threads",
        params={"mailbox_id": 1, "folder_id": "f-junk", "q": "Gagnez"},
    ).json()
    assert junk["total"] == 1
    assert junk["items"][0]["thread_id"] == "t-junk"


def test_search_applies_negation_and_or(mail_app):
    store = {CONTACT: [
        message_row("m-a", "t-a", "f-inbox", "2026-12-07T10:00:00Z",
                    sender=[{"name": "Alice", "email": "alice@ex.fr"}]),
        message_row("m-b", "t-b", "f-inbox", "2026-12-07T09:00:00Z",
                    sender=[{"name": "Bob", "email": "bob@ex.fr"}]),
    ]}
    client = mail_app.install(mail_transport(store))
    without_alice = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "q": "-from:alice@ex.fr"}
    ).json()
    assert [item["thread_id"] for item in without_alice["items"]] == ["t-b"]

    either = client.get(
        "/api/mail/threads",
        params={"mailbox_id": 1, "q": "from:alice@ex.fr OR from:bob@ex.fr"},
    ).json()
    assert either["total"] == 2


def test_search_matches_accented_quoted_expression(mail_app):
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                    subject="Félicitations pour votre séjour"),
        message_row("m2", "t2", "f-inbox", "2026-12-07T09:00:00Z", subject="Facture"),
    ]}
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads", params={
        "mailbox_id": 1, "q": '"Félicitations pour votre séjour"',
    }).json()
    assert body["total"] == 1
    assert body["items"][0]["thread_id"] == "t1"


def test_search_date_bounds(mail_app):
    store = {CONTACT: [
        message_row("old", "t-old", "f-inbox", "2026-12-06T10:00:00Z"),
        message_row("new", "t-new", "f-inbox", "2026-12-08T10:00:00Z"),
    ]}
    client = mail_app.install(mail_transport(store))
    body = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "q": "after:2026-12-07"}
    ).json()
    assert body["total"] == 1
    assert body["items"][0]["thread_id"] == "t-new"


def test_unknown_label_in_single_mailbox_fails_the_search(mail_app):
    store = {CONTACT: [message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z")]}
    client = mail_app.install(mail_transport(store))
    response = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "q": 'label:"Absent"'}
    )
    assert response.status_code == 422


def test_unified_search_skips_mailboxes_missing_the_target(mail_app):
    """Un libellé n'existe que dans une adresse : les autres ne renvoient rien mais
    ne font pas échouer la vue unifiée."""
    store = {
        CONTACT: [labeled_row("c-1", "tc-1", {"f-inbox": True, "lbl-1": True},
                              "2026-12-07T10:00:00Z")],
        RESERVATIONS: [message_row("r-1", "tr-1", "f-inbox", "2026-12-07T09:00:00Z")],
        DIRECTION: [message_row("d-1", "td-1", "f-inbox", "2026-12-07T08:00:00Z")],
    }
    labels = {CONTACT: [label_row("lbl-1", "Clients")]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))
    body = client.get("/api/mail/threads", params={
        "mailbox_id": "all", "q": 'label:"Clients"',
    }).json()
    assert body["total"] == 1
    assert body["items"][0]["thread_id"] == "1:tc-1"
    assert body["unavailable"] == []


# --- T10 : rédiger, répondre, transférer -------------------------------------

def created_message(records: list) -> dict:
    """Message le plus récent envoyé à `Email/set` (`create`)."""
    for request in reversed(records):
        method, arguments, _ = json.loads(request.content)["methodCalls"][0]
        if method == "Email/set" and arguments.get("create"):
            return next(iter(arguments["create"].values()))
    raise AssertionError("aucun message créé")


def test_thread_detail_exposes_reply_to(mail_app):
    """Le détail de fil expose `Reply-To` : l'interface peut y répondre quand il
    diffère de l'expéditeur d'origine."""
    store = {
        CONTACT: [
            detail_row(
                "m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                reply_to=[{"name": "Support", "email": "support@ex.fr"}],
            ),
        ],
    }
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads/t1", params={"mailbox_id": 1}).json()
    assert body["messages"][0]["reply_to"] == [
        {"name": "Support", "email": "support@ex.fr"}
    ]


def test_thread_detail_reply_to_is_empty_when_absent(mail_app):
    store = {CONTACT: [detail_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z")]}
    client = mail_app.install(mail_transport(store))
    body = client.get("/api/mail/threads/t1", params={"mailbox_id": 1}).json()
    assert body["messages"][0]["reply_to"] == []


def test_compose_keeps_multiple_recipients_and_copies(mail_app):
    """Plusieurs destinataires, Cc et Cci traversent la rédaction jusqu'au brouillon."""
    store = {CONTACT: [detail_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z")]}
    records: list = []
    client = mail_app.install(mail_transport(store, records=records))
    response = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr", "bob@ex.fr"],
        "cc": ["copie@ex.fr"],
        "bcc": ["cache@ex.fr"],
        "subject": "Réunion",
        "html_body": "<p>Bonjour</p>",
    })
    assert response.status_code == 200
    created = created_message(records)
    assert created["to"] == [{"email": "alice@ex.fr"}, {"email": "bob@ex.fr"}]
    assert created["cc"] == [{"email": "copie@ex.fr"}]
    assert created["bcc"] == [{"email": "cache@ex.fr"}]


def test_compose_rejects_an_invalid_recipient(mail_app):
    store = {CONTACT: [detail_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z")]}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "to": ["pas-une-adresse"],
        "subject": "x",
        "html_body": "",
    })
    assert response.status_code == 422
    assert "invalide" in response.json()["detail"]


def test_forward_carries_the_original_attachment(mail_app):
    """Transférer prépare les pièces jointes : la référence du fil est acceptée
    telle quelle par la rédaction et rejoint le brouillon avec son nom et son type."""
    store = {CONTACT: [detail_row(
        "m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
        attachments=[{"blobId": "blob-1", "name": "devis.pdf",
                      "type": "application/pdf", "size": 45120}],
    )]}
    records: list = []
    client = mail_app.install(mail_transport(store, records=records))
    detail = client.get("/api/mail/threads/t1", params={"mailbox_id": 1}).json()
    reference = detail["messages"][0]["attachments"][0]["blob_id"]

    response = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "subject": "Fwd: Devis",
        "html_body": "<p>Transféré</p>",
        "attachment_ids": [reference],
    })
    assert response.status_code == 200
    created = created_message(records)
    assert created["attachments"] == [
        {"blobId": "blob-1", "name": "devis.pdf", "type": "application/pdf",
         "disposition": "attachment"}
    ]


# --- T11 : sauvegarde et reprise des brouillons ------------------------------

def draft_ids(store: dict[str, list[dict]], principal: str) -> list[str]:
    """Identifiants des messages encore marqués `$draft` pour une boîte."""
    return [
        message["id"]
        for message in store.get(principal, [])
        if (message.get("keywords") or {}).get("$draft")
    ]


def test_sending_a_draft_discards_the_saved_copy(mail_app):
    """Après un envoi réussi, le brouillon confirmé est retiré : une sauvegarde
    ancienne (ici déjà enregistrée) ne fait pas réapparaître le brouillon."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))

    saved = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Brouillon",
        "html_body": "<p>premier jet</p>",
    })
    assert saved.status_code == 200
    draft_id = saved.json()["draft_id"]
    assert draft_ids(store, CONTACT) == [draft_id]

    sent = client.post("/api/mail/send", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Brouillon",
        "html_body": "<p>version finale</p>",
        "draft_id": draft_id,
        "client_key": "intent-draft",
    })
    assert sent.status_code == 201
    assert sent.json()["status"] == "accepted"

    # Plus aucun brouillon, et un seul message rangé dans les Envoyés.
    assert draft_ids(store, CONTACT) == []
    sent_box = [
        message
        for message in store[CONTACT]
        if "f-sent" in (message.get("mailboxIds") or {})
    ]
    assert len(sent_box) == 1
    assert sent_box[0]["id"] == sent.json()["message_id"]


def test_each_draft_save_replaces_the_previous_one(mail_app):
    """L'identifiant d'application reste stable : chaque enregistrement remplace
    le brouillon précédent, qui ne s'accumule pas côté serveur."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))

    first = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "to": ["bob@ex.fr"],
        "subject": "Note",
        "html_body": "<p>v1</p>",
    }).json()["draft_id"]
    second = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "to": ["bob@ex.fr"],
        "subject": "Note",
        "html_body": "<p>v2</p>",
        "draft_id": first,
    }).json()["draft_id"]

    assert first != second
    assert draft_ids(store, CONTACT) == [second]


# --- T13 : envoi unique et état honnête --------------------------------------

def sent_messages(store: dict[str, list[dict]], principal: str) -> list[dict]:
    """Messages rangés dans les Envoyés d'une boîte."""
    return [
        message
        for message in store.get(principal, [])
        if "f-sent" in (message.get("mailboxIds") or {})
    ]


def test_sending_requires_an_idempotency_key(mail_app):
    """Sans clé d'idempotence, l'envoi est refusé : le serveur ne peut alors pas
    garantir qu'un réessai ne produira pas une seconde remise."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Sans clé",
        "html_body": "<p>x</p>",
    })
    assert response.status_code == 422
    assert store[CONTACT] == []


def test_send_rejects_an_invalid_recipient(mail_app):
    """Un destinataire invalide est refusé côté serveur, avant toute création."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json={
        "mailbox_id": 1,
        "to": ["pas-une-adresse"],
        "subject": "x",
        "html_body": "",
        "client_key": "intent-bad-recipient",
    })
    assert response.status_code == 422
    assert store[CONTACT] == []


def test_one_intent_is_delivered_once(mail_app):
    """La même intention (même clé) envoyée deux fois ne produit qu'une remise et
    une seule copie dans Envoyés : le rejeu est réconcilié, pas rejoué."""
    store = {CONTACT: []}
    submissions: list = []
    client = mail_app.install(mail_transport(store, submissions=submissions))
    body = {
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Unique",
        "html_body": "<p>x</p>",
        "client_key": "intent-1",
    }
    first = client.post("/api/mail/send", json=body)
    assert first.status_code == 201
    assert first.json()["status"] == "accepted"

    second = client.post("/api/mail/send", json=body)
    assert second.status_code == 201
    assert second.json()["status"] == "accepted"
    assert second.json()["message_id"] == first.json()["message_id"]

    assert len(submissions) == 1
    assert len(sent_messages(store, CONTACT)) == 1


def test_uncertain_submission_is_reported_without_blind_resend(mail_app):
    """Une soumission non confirmée (5xx) rend un état incertain (202) et garde la
    trace : le message reste en place, prêt à être réconcilié."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store, submission_status=500))
    response = client.post("/api/mail/send", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Incertain",
        "html_body": "<p>x</p>",
        "client_key": "intent-uncertain",
    })
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "uncertain"
    assert body["message_id"]
    assert draft_ids(store, CONTACT) == [body["message_id"]]


def test_uncertain_intent_is_reconciled_on_next_attempt(mail_app):
    """Après un incertain, un nouvel essai de la même intention réconcilie l'état :
    le message en attente est soumis (une seule remise), jamais dupliqué."""
    store = {CONTACT: []}
    submissions: list = []
    flaky = {"fail": True}
    inner = mail_transport(store, submissions=submissions)

    def handler(request: httpx.Request) -> httpx.Response:
        if flaky["fail"] and request.method == "POST":
            names = [name for name, _, _ in json.loads(request.content)["methodCalls"]]
            if "EmailSubmission/set" in names:
                return httpx.Response(500)
        return inner.handler(request)

    client = mail_app.install(httpx.MockTransport(handler))
    body = {
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Reprise",
        "html_body": "<p>x</p>",
        "client_key": "intent-resume",
    }
    first = client.post("/api/mail/send", json=body)
    assert first.status_code == 202

    flaky["fail"] = False
    second = client.post("/api/mail/send", json=body)
    assert second.status_code == 201
    assert second.json()["status"] == "accepted"
    assert second.json()["message_id"] == first.json()["message_id"]

    assert len(submissions) == 1
    assert len(sent_messages(store, CONTACT)) == 1
    assert draft_ids(store, CONTACT) == []


def test_missing_sending_identity_is_reported_as_unprocessable(mail_app):
    """Aucune identité d'envoi pour cette adresse : 422 (contenu inexploitable),
    pas une panne passagère que le réessai ferait disparaître."""
    store = {CONTACT: []}
    inner = mail_transport(store)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            name = json.loads(request.content)["methodCalls"][0][0]
            if name == "Identity/get":
                return jmap_ok("Identity/get", {"accountId": "c", "list": []})
        return inner.handler(request)

    client = mail_app.install(httpx.MockTransport(handler))
    response = client.post("/api/mail/send", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Sans identité",
        "html_body": "<p>x</p>",
        "client_key": "intent-no-identity",
    })
    assert response.status_code == 422
    assert store[CONTACT] == []


# --- T14 : annuler ou programmer un envoi ------------------------------------

def send_body(**overrides) -> dict:
    """Corps d'envoi minimal valide, surchargeable champ par champ."""
    body = {
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Retenu",
        "html_body": "<p>x</p>",
        "client_key": "intent-hold",
    }
    body.update(overrides)
    return body


def held_sends(store: dict[str, list[dict]], principal: str) -> list[dict]:
    """Messages dont le `$draft` a été retiré et rangés dans les Envoyés."""
    return [
        message
        for message in store.get(principal, [])
        if "f-sent" in (message.get("mailboxIds") or {})
    ]


def test_undo_delay_holds_delivery_server_side(mail_app):
    """Un délai d'annulation **retient la remise côté serveur** : la réponse annonce
    un envoi `scheduled` encore annulable, pas un envoi déjà parti."""
    store = {CONTACT: []}
    submissions: list = []
    client = mail_app.install(mail_transport(store, submissions=submissions))
    response = client.post("/api/mail/send", json=send_body(undo_delay=10))
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "scheduled"
    assert body["submission_id"]
    assert body["can_cancel"] is True
    assert body["delay_seconds"] == 10
    assert body["send_at"]
    assert len(submissions) == 1
    assert len(held_sends(store, CONTACT)) == 1


def test_undo_delay_must_be_an_allowed_step(mail_app):
    """Seuls 5, 10, 20 ou 30 secondes sont proposés : toute autre valeur est refusée."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json=send_body(undo_delay=7))
    assert response.status_code == 422
    assert store[CONTACT] == []


def test_undo_delay_and_schedule_are_exclusive(mail_app):
    """On ne peut pas demander à la fois un délai d'annulation et une date programmée."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json=send_body(
        undo_delay=5, send_at="2030-01-01T09:00:00+01:00",
    ))
    assert response.status_code == 422
    assert store[CONTACT] == []


def test_scheduled_send_requires_an_explicit_timezone(mail_app):
    """« demain 9 h » sans fuseau est ambiguous : la date d'envoi est refusée."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json=send_body(send_at="2030-01-01T09:00:00"))
    assert response.status_code == 422
    assert store[CONTACT] == []


def test_scheduled_send_must_be_in_the_future(mail_app):
    """Une date passée n'est pas une programmation."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json=send_body(
        send_at="2000-01-01T09:00:00+00:00",
    ))
    assert response.status_code == 422
    assert store[CONTACT] == []


def test_scheduled_send_normalises_timezone_to_utc(mail_app):
    """Une date avec fuseau explicite est programmée et **normalisée en UTC** avant
    d'être confiée au serveur (`HOLDUNTIL`)."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post("/api/mail/send", json=send_body(
        send_at="2030-01-01T09:00:00+01:00",
    ))
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "scheduled"
    assert body["send_at"] == "2030-01-01T08:00:00Z"
    assert body["can_cancel"] is True


def test_scheduled_list_shows_held_sends(mail_app):
    """La vue « Programmés » liste les envois retenus, avec leur destinataire et
    leur échéance."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    client.post("/api/mail/send", json=send_body(subject="Programmé", undo_delay=20))
    response = client.get("/api/mail/scheduled", params={"mailbox_id": 1})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["submission_id"]
    assert item["subject"] == "Programmé"
    assert item["to"] == [{"name": "", "email": "alice@ex.fr"}]
    assert item["can_cancel"] is True
    assert item["send_at"]


def test_scheduled_list_is_scoped_to_one_mailbox(mail_app):
    """Une remise est propre à un compte : la vue exige une boîte précise."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.get("/api/mail/scheduled")
    assert response.status_code == 422


def test_scheduled_cancel_returns_the_message_to_drafts(mail_app):
    """Annuler un envoi retenu le **replace dans Brouillons** : il redevient
    modifiable, et la remise disparaît de la vue."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    sent = client.post("/api/mail/send", json=send_body(undo_delay=30)).json()
    response = client.post(
        f"/api/mail/scheduled/{sent['submission_id']}",
        json={"action": "cancel", "mailbox_id": 1},
    )
    assert response.status_code == 200
    assert response.json() == {"message_id": sent["message_id"], "status": "canceled"}
    message = next(m for m in store[CONTACT] if m["id"] == sent["message_id"])
    assert "f-drafts" in message["mailboxIds"]
    assert "f-sent" not in message["mailboxIds"]
    assert (message.get("keywords") or {}).get("$draft") is True
    assert client.get("/api/mail/scheduled", params={"mailbox_id": 1}).json() == {"items": []}


def test_cancelling_a_submission_already_sent_conflicts(mail_app):
    """Une remise déjà partie ne peut plus être annulée : Stalwart répond
    `cannotUnsend` et l'écran l'annonce en **409**, sans laisser croire à un échec
    passager."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store, cannot_unsend=True))
    sent = client.post("/api/mail/send", json=send_body(undo_delay=5)).json()
    response = client.post(
        f"/api/mail/scheduled/{sent['submission_id']}",
        json={"action": "cancel", "mailbox_id": 1},
    )
    assert response.status_code == 409
    assert "déjà parti" in response.json()["detail"]


def test_scheduled_reschedule_moves_the_deadline(mail_app):
    """Replanifier annule la remise en attente et en crée une nouvelle : la vue ne
    montre que la date retenue."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    sent = client.post("/api/mail/send", json=send_body(undo_delay=20)).json()
    response = client.post(
        f"/api/mail/scheduled/{sent['submission_id']}",
        json={"action": "reschedule", "mailbox_id": 1, "send_at": "2030-06-01T12:00:00+02:00"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "scheduled"
    assert body["send_at"] == "2030-06-01T10:00:00Z"
    assert body["submission_id"] != sent["submission_id"]
    items = client.get("/api/mail/scheduled", params={"mailbox_id": 1}).json()["items"]
    assert len(items) == 1
    assert items[0]["send_at"] == "2030-06-01T10:00:00Z"


def test_acting_on_an_unknown_submission_is_not_found(mail_app):
    """Un identifiant de remise inconnu rend 404, pas une erreur serveur."""
    store = {CONTACT: []}
    client = mail_app.install(mail_transport(store))
    response = client.post(
        "/api/mail/scheduled/submission-inconnue",
        json={"action": "cancel", "mailbox_id": 1},
    )
    assert response.status_code == 404


# --- T12 : pièces jointes de bout en bout ------------------------------------

def attachment_transport(store, blobs=None, *, upload_status=201, records=None):
    """Transport JMAP étendu au dépôt (`upload`) et à la lecture (`download`).

    Les octets déposés sont conservés par identifiant de blob et restitués tels
    quels à la lecture : la comparaison d'octets est donc réelle, de bout en
    bout. `upload_status` force le code de réponse du dépôt (limite Stalwart,
    interruption) ; les autres requêtes sont déléguées au transport JMAP standard.
    """
    blobs = blobs if blobs is not None else {}
    inner = mail_transport(store, records=records)

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/jmap/upload/"):
            if upload_status != 201:
                return httpx.Response(upload_status, json={"type": "error"})
            body = await request.aread()
            mime = request.headers.get("content-type", "application/octet-stream")
            blob_id = f"blob-{len(blobs) + 1}"
            blobs[blob_id] = (body, mime)
            return httpx.Response(201, json={
                "accountId": "c", "blobId": blob_id, "type": mime, "size": len(body),
            })
        if path.startswith("/jmap/download/"):
            blob_id = path.split("/")[4]
            body, mime = blobs[blob_id]
            return httpx.Response(200, content=body, headers={"Content-Type": mime})
        return inner.handler(request)

    return httpx.MockTransport(handler)


def upload_attachment(client, data: bytes, *, name="fichier.bin", mime="application/octet-stream", **fields):
    """Dépose un fichier sur `POST /mail/attachments` et renvoie la réponse."""
    return client.post(
        "/api/mail/attachments",
        data={"mailbox_id": "1", **fields},
        files={"file": (name, data, mime)},
    )


def test_attachment_upload_then_download_returns_identical_bytes(mail_app):
    """Les octets déposés sont restitués à l'identique, avec le bon type."""
    client = mail_app.install(attachment_transport({CONTACT: []}))
    payload = b"%PDF-1.4 devis hotel 0123456789"
    uploaded = upload_attachment(client, payload, name="devis.pdf", mime="application/pdf")
    assert uploaded.status_code == 200
    body = uploaded.json()
    assert body["size"] == len(payload)
    assert body["type"] == "application/pdf"
    assert "cid" not in body

    downloaded = client.get(
        f"/api/mail/attachments/{body['blob_id']}", params={"mailbox_id": 1}
    )
    assert downloaded.status_code == 200
    assert downloaded.content == payload
    assert downloaded.headers["content-type"] == "application/pdf"
    assert downloaded.headers["content-disposition"].startswith("attachment")


def test_attachment_upload_keeps_accented_name(mail_app):
    """Un nom accentué traverse le dépôt sans être altéré."""
    client = mail_app.install(attachment_transport({CONTACT: []}))
    uploaded = upload_attachment(
        client, b"plan", name="Plan d'accès été.pdf", mime="application/pdf"
    )
    assert uploaded.json()["name"] == "Plan d'accès été.pdf"


def test_empty_attachment_is_accepted(mail_app):
    """Politique explicite : un fichier vide est accepté (comme Gmail)."""
    client = mail_app.install(attachment_transport({CONTACT: []}))
    uploaded = upload_attachment(client, b"", name="vide.txt", mime="text/plain")
    assert uploaded.status_code == 200
    assert uploaded.json()["size"] == 0


def test_oversized_attachment_is_rejected_before_upload(mail_app, monkeypatch):
    """La limite par fichier est refusée franchement (413) sans contacter Stalwart."""
    monkeypatch.setattr(mail_router, "MAIL_MAX_ATTACHMENT_BYTES", 8)
    client = mail_app.install(attachment_transport({CONTACT: []}))
    uploaded = upload_attachment(client, b"0123456789", name="gros.bin")
    assert uploaded.status_code == 413
    assert "dépasse" in uploaded.json()["detail"]


def test_stalwart_upload_limit_is_surfaced(mail_app):
    """La limite réelle de Stalwart (413 à l'upload) remonte telle quelle."""
    client = mail_app.install(attachment_transport({CONTACT: []}, upload_status=413))
    uploaded = upload_attachment(client, b"trop gros", name="gros.bin")
    assert uploaded.status_code == 413


def test_attachment_upload_interruption_is_reported(mail_app):
    """Une coupure pendant le dépôt donne une erreur serveur, sans pièce jointe créée."""
    client = mail_app.install(attachment_transport({CONTACT: []}, upload_status=500))
    uploaded = upload_attachment(client, b"data", name="x.bin")
    assert uploaded.status_code == 502


def test_attachment_download_from_another_mailbox_is_not_found(mail_app):
    """La référence scelle le compte : la même référence est introuvable ailleurs."""
    client = mail_app.install(attachment_transport({CONTACT: []}))
    reference = upload_attachment(client, b"secret", name="d.pdf", mime="application/pdf").json()["blob_id"]
    assert client.get(
        f"/api/mail/attachments/{reference}", params={"mailbox_id": 2}
    ).status_code == 404


def test_attachment_is_rendered_inline_only_for_previewable_types(mail_app):
    """`inline=true` rend l'aperçu possible, mais jamais pour un type non sûr."""
    client = mail_app.install(attachment_transport({CONTACT: []}))
    image = upload_attachment(client, b"png", name="logo.png", mime="image/png").json()["blob_id"]
    inline = client.get(f"/api/mail/attachments/{image}", params={"mailbox_id": 1, "inline": "true"})
    assert inline.headers["content-disposition"].startswith("inline")

    page = upload_attachment(client, b"<b>x</b>", name="page.html", mime="text/html").json()["blob_id"]
    forced = client.get(f"/api/mail/attachments/{page}", params={"mailbox_id": 1, "inline": "true"})
    assert forced.headers["content-disposition"].startswith("attachment")


def test_two_attachments_with_the_same_name_are_both_kept(mail_app):
    """Deux fichiers de même nom restent deux pièces jointes distinctes."""
    store = {CONTACT: []}
    records: list = []
    client = mail_app.install(attachment_transport(store, records=records))
    references = [
        upload_attachment(client, data, name="contrat.pdf", mime="application/pdf").json()["blob_id"]
        for data in (b"premier", b"second")
    ]
    assert references[0] != references[1]

    saved = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "subject": "Deux contrats",
        "html_body": "<p>x</p>",
        "attachment_ids": references,
    })
    assert saved.status_code == 200
    parts = created_message(records)["attachments"]
    assert [part["name"] for part in parts] == ["contrat.pdf", "contrat.pdf"]
    assert len({part["blobId"] for part in parts}) == 2


def test_total_attachment_limit_is_enforced_at_save(mail_app, monkeypatch):
    """Le total (transport) est refusé avant tout envoi au serveur de messagerie."""
    monkeypatch.setattr(mail_router, "MAIL_MAX_ATTACHMENTS_BYTES", 10)
    store = {CONTACT: []}
    client = mail_app.install(attachment_transport(store))
    references = [
        upload_attachment(client, b"A" * 8, name="a.bin").json()["blob_id"],
        upload_attachment(client, b"B" * 8, name="b.bin").json()["blob_id"],
    ]
    response = client.post("/api/mail/send", json={
        "mailbox_id": 1,
        "to": ["alice@ex.fr"],
        "subject": "Trop lourd",
        "html_body": "<p>x</p>",
        "attachment_ids": references,
        "client_key": "intent-heavy",
    })
    assert response.status_code == 413
    assert "total" in response.json()["detail"]
    assert store[CONTACT] == []  # rien n'a été créé côté serveur


def test_inline_image_is_marked_inline_with_cid(mail_app):
    """Une image déposée en `inline` rejoint le corps (disposition inline + cid)."""
    store = {CONTACT: []}
    records: list = []
    client = mail_app.install(attachment_transport(store, records=records))
    image = upload_attachment(
        client, b"\x89PNG", name="logo.png", mime="image/png", inline="true"
    ).json()
    assert image["cid"]

    saved = client.post("/api/mail/drafts", json={
        "mailbox_id": 1,
        "subject": "Avec image",
        "html_body": f'<p><img src="cid:{image["cid"]}"></p>',
        "attachment_ids": [image["blob_id"]],
        "inline_ids": [image["blob_id"]],
    })
    assert saved.status_code == 200
    part = created_message(records)["attachments"][0]
    assert part["disposition"] == "inline"
    assert part["cid"] == image["cid"]


def test_thread_detail_exposes_inline_attachment_cid(mail_app):
    """La lecture expose `cid`/`inline` : le client peut résoudre les images incorporées."""
    store = {CONTACT: [detail_row(
        "m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
        attachments=[{
            "blobId": "blob-1", "name": "logo.png", "type": "image/png",
            "size": 1234, "disposition": "inline", "cid": "abc@ex.fr",
        }],
    )]}
    client = mail_app.install(mail_transport(store))
    parts = client.get(
        "/api/mail/threads/t1", params={"mailbox_id": 1}
    ).json()["messages"][0]["attachments"]
    assert parts[0]["cid"] == "abc@ex.fr"
    assert parts[0]["inline"] is True
    assert parts[0]["size"] == 1234


# --- T15 : mise en attente, silence et rétention ------------------------------

def snoozed_label(label_id: str = "f-snoozed", name: str = "En attente") -> dict:
    """Dossier « En attente » déjà présent (rôle `snoozed`) dans une boîte."""
    return {**label_row(label_id, name), "role": "snoozed"}


def archive_label(label_id: str = "f-archived", name: str = "Archivés") -> dict:
    """Dossier d'archive à rôle standard (destination du silence / archivage)."""
    return {**label_row(label_id, name), "role": "archive"}


def future_until(days: int = 1) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def action(client, action: str, **payload) -> dict:
    return client.post("/api/mail/messages/actions", json={"action": action, **payload}).json()


def test_folders_flag_retention_on_trash_and_junk(mail_app):
    """La Corbeille et les Indésirables exposent leur rétention ; les autres non."""
    client = mail_app.install(jmap_transport())
    folders = client.get("/api/mail/folders", params={"mailbox_id": 1}).json()
    by_role = {folder["role"]: folder for folder in folders}
    assert by_role["trash"]["retention_days"] == mail_router.MAIL_RETENTION_DAYS
    assert by_role["junk"]["retention_days"] == mail_router.MAIL_RETENTION_DAYS
    assert "retention_days" not in by_role["inbox"]


def test_expires_at_is_exposed_only_for_purged_folders(mail_app):
    """L'échéance de purge est calculée depuis `receivedAt`, Corbeille et Indésirables."""
    store = {
        CONTACT: [
            message_row("t-1", "tt-1", "f-trash", "2026-12-07T10:00:00Z"),
            message_row("i-1", "ti-1", "f-inbox", "2026-12-07T10:00:00Z"),
        ],
    }
    client = mail_app.install_per_request(mail_transport(store))
    trash = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": "f-trash"}
    ).json()
    assert trash["items"][0]["expires_at"] == "2027-01-06T10:00:00Z"
    inbox = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert inbox["items"][0]["expires_at"] is None


def test_snooze_moves_thread_to_waiting_folder_with_deadline(mail_app):
    """Mettre en attente crée le dossier « En attente », range le fil et pose l'échéance."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z", keywords={}),
    ]}
    client = mail_app.install_per_request(mail_transport(store))
    until = future_until(2)
    body = action(
        client, "snooze", until=until,
        threads=[{"mailbox_id": 1, "thread_id": "t1"}],
    )

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    deadline = mail_router.snooze_until_keyword(mail_router.snooze_moment(until))
    message = store[CONTACT][0]
    assert message["keywords"]["$snoozed"] is True
    assert message["keywords"][deadline] is True
    assert "f-inbox" not in message["mailboxIds"]

    folders = client.get("/api/mail/folders", params={"mailbox_id": 1}).json()
    snoozed = next(folder for folder in folders if folder["role"] == "snoozed")
    assert snoozed["name"] == "En attente"
    assert message["mailboxIds"][snoozed["id"]] is True
    # sorti de la réception, présent dans « En attente » avec son échéance
    assert client.get("/api/mail/threads", params={"mailbox_id": 1}).json()["total"] == 0
    waiting = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": snoozed["id"]}
    ).json()
    assert waiting["total"] == 1
    assert waiting["items"][0]["snoozed_until"] is not None


def test_snooze_requires_an_explicit_future_deadline(mail_app):
    """Sans date, sans fuseau ou déjà passée, la mise en attente est refusée."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z", keywords={}),
    ]}
    client = mail_app.install_per_request(mail_transport(store))
    target = {"threads": [{"mailbox_id": 1, "thread_id": "t1"}]}

    assert client.post(
        "/api/mail/messages/actions", json={"action": "snooze", **target}
    ).status_code == 422
    naive = client.post("/api/mail/messages/actions", json={
        "action": "snooze", "until": "2030-01-01T09:00:00", **target,
    })
    assert naive.status_code == 422
    assert "fuseau" in naive.json()["detail"]
    assert client.post("/api/mail/messages/actions", json={
        "action": "snooze", "until": "2020-01-01T09:00:00+00:00", **target,
    }).status_code == 422

    assert store[CONTACT][0]["mailboxIds"] == {"f-inbox": True}
    assert store[CONTACT][0]["keywords"] == {}


def test_unsnooze_returns_thread_to_inbox_and_clears_deadline(mail_app):
    """Réactiver ramène le fil en réception et retire l'échéance."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z", keywords={}),
    ]}
    labels = {CONTACT: [snoozed_label()]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))
    action(
        client, "snooze", until=future_until(1),
        threads=[{"mailbox_id": 1, "thread_id": "t1"}],
    )
    body = action(client, "unsnooze", threads=[{"mailbox_id": 1, "thread_id": "t1"}])

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    message = store[CONTACT][0]
    assert message["mailboxIds"] == {"f-inbox": True}
    assert message["keywords"] == {}


def test_undo_restores_state_before_snooze(mail_app):
    """L'annulation d'une mise en attente rétablit réception et mots-clés d'origine."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                    keywords={"$seen": True}),
    ]}
    labels = {CONTACT: [snoozed_label()]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))
    snoozed = action(
        client, "snooze", until=future_until(1),
        threads=[{"mailbox_id": 1, "thread_id": "t1"}],
    )
    assert snoozed["undo"][0]["keywords"] == ["$seen"]

    undone = action(client, "undo", states=snoozed["undo"])
    assert undone["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    message = store[CONTACT][0]
    assert message["mailboxIds"] == {"f-inbox": True}
    assert message["keywords"] == {"$seen": True}


def test_mute_archives_thread_and_marks_it_silent(mail_app):
    """Ignorer archive le fil et le marque `$muted` ; il quitte la réception."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                    keywords={"$seen": True}),
    ]}
    labels = {CONTACT: [archive_label()]}
    client = mail_app.install_per_request(mail_transport(store, labels=labels))
    body = action(client, "mute", threads=[{"mailbox_id": 1, "thread_id": "t1"}])

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    message = store[CONTACT][0]
    assert message["keywords"]["$muted"] is True
    assert message["mailboxIds"] == {"f-archived": True}
    assert client.get("/api/mail/threads", params={"mailbox_id": 1}).json()["total"] == 0
    listed = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "folder_id": "all-mail"}
    ).json()
    assert listed["items"][0]["is_muted"] is True


def test_mute_without_archive_keeps_thread_in_inbox(mail_app):
    """Sans dossier d'archive, ignorer marque le fil mais ne l'orpheline pas."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                    keywords={"$seen": True}),
    ]}
    client = mail_app.install_per_request(mail_transport(store))
    body = action(client, "mute", threads=[{"mailbox_id": 1, "thread_id": "t1"}])

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    message = store[CONTACT][0]
    assert message["keywords"]["$muted"] is True
    assert message["mailboxIds"] == {"f-inbox": True}


def test_unmute_clears_silence_marker(mail_app):
    """Réactiver un fil ignoré retire le marqueur de silence."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                    keywords={"$muted": True, "$seen": True}),
    ]}
    client = mail_app.install_per_request(mail_transport(store))
    body = action(client, "unmute", messages=[{"mailbox_id": 1, "message_id": "m1"}])

    assert body["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    assert "$muted" not in store[CONTACT][0]["keywords"]


def test_reconcile_muted_marks_a_new_reply(mail_app):
    """Une réponse arrivée dans un fil ignoré est rattachée par déduction serveur."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-archived", "2026-12-07T10:00:00Z",
                    keywords={"$muted": True, "$seen": True}),
        message_row("m2", "t1", "f-inbox", "2026-12-08T10:00:00Z", keywords={}),
    ]}
    labels = {CONTACT: [archive_label()]}
    context = mail_app._context(mail_transport(store, labels=labels))
    assert asyncio.run(mail_router.reconcile_muted(context)) == 1

    by_id = {message["id"]: message for message in store[CONTACT]}
    assert by_id["m2"]["keywords"]["$muted"] is True
    assert by_id["m2"]["mailboxIds"] == {"f-archived": True}


def test_wake_returns_overdue_thread_to_inbox(mail_app):
    """À l'échéance, le fil quitte « En attente » et revient en réception."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-snoozed", "2026-12-07T10:00:00Z", keywords={
            "$snoozed": True, "$snoozed-until:2020-01-01t00:00:00z": True,
        }),
    ]}
    labels = {CONTACT: [snoozed_label()]}
    context = mail_app._context(mail_transport(store, labels=labels))
    assert asyncio.run(mail_router.wake_snoozed(context)) == 1

    message = store[CONTACT][0]
    assert message["mailboxIds"] == {"f-inbox": True}
    assert message["keywords"] == {}


def test_wake_keeps_future_deadline_pending(mail_app):
    """Une échéance encore à venir ne réveille rien."""
    key = mail_router.snooze_until_keyword(mail_router.snooze_moment(future_until(3)))
    store = {CONTACT: [
        message_row("m1", "t1", "f-snoozed", "2026-12-07T10:00:00Z",
                    keywords={"$snoozed": True, key: True}),
    ]}
    labels = {CONTACT: [snoozed_label()]}
    context = mail_app._context(mail_transport(store, labels=labels))
    assert asyncio.run(mail_router.wake_snoozed(context)) == 0

    message = store[CONTACT][0]
    assert message["mailboxIds"] == {"f-snoozed": True}
    assert message["keywords"]["$snoozed"] is True


def test_wake_only_clears_deadline_when_thread_moved_manually(mail_app):
    """Un fil déplacé à la main n'est pas ramené de force : seule l'échéance caduque part."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-clients", "2026-12-07T10:00:00Z", keywords={
            "$snoozed": True, "$snoozed-until:2020-01-01t00:00:00z": True,
        }),
    ]}
    labels = {CONTACT: [snoozed_label()]}
    context = mail_app._context(mail_transport(store, labels=labels))
    assert asyncio.run(mail_router.wake_snoozed(context)) == 1

    message = store[CONTACT][0]
    assert message["mailboxIds"] == {"f-clients": True}
    assert message["keywords"] == {}


def test_wakeup_cycle_skips_when_lock_is_held(mail_app, monkeypatch):
    """Un second worker ne réveille pas les mêmes fils : le verrou est respecté."""
    closed: list[str] = []

    class FakeConn:
        def close(self) -> None:
            closed.append("close")

    monkeypatch.setattr(mail_router, "get_connection", lambda: FakeConn())
    monkeypatch.setattr(mail_router, "_acquire_wakeup_lock", lambda conn: False)
    monkeypatch.setattr(
        mail_router, "_release_wakeup_lock", lambda conn: closed.append("release")
    )

    async def forbidden(_mail):
        raise AssertionError("ne doit pas réveiller sans le verrou")

    monkeypatch.setattr(mail_router, "wake_snoozed", forbidden)
    asyncio.run(mail_router.run_wakeup_cycle())
    assert closed == ["close"]


def test_lifespan_starts_and_cancels_the_wakeup_loop(monkeypatch):
    """Le démarrage lance la tâche de fond ; l'arrêt l'annule proprement."""
    import app.main as main_module

    state = {"started": False, "cancelled": False}

    async def fake_loop() -> None:
        state["started"] = True
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setattr(main_module, "snooze_wakeup_loop", fake_loop)

    async def run() -> None:
        async with main_module.lifespan(main_module.app):
            await asyncio.sleep(0)
            assert state["started"] is True

    asyncio.run(run())
    assert state["cancelled"] is True


# --- T20 : fonctions étendues (message & confort, Tranche A) ------------------

def test_importance_is_a_keyword_reflected_in_the_list(mail_app):
    """Marquer important pose `$important` ; la liste l'expose et le retrait l'efface."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z", keywords={}),
    ]}
    client = mail_app.install_per_request(mail_transport(store))

    marked = action(client, "important", threads=[{"mailbox_id": 1, "thread_id": "t1"}])
    assert marked["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    assert store[CONTACT][0]["keywords"]["$important"] is True
    listed = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert listed["items"][0]["is_important"] is True

    cleared = action(client, "unimportant", threads=[{"mailbox_id": 1, "thread_id": "t1"}])
    assert cleared["results"] == [{"mailbox_id": 1, "status": "ok", "count": 1, "failed": 0}]
    assert "$important" not in store[CONTACT][0]["keywords"]
    after = client.get("/api/mail/threads", params={"mailbox_id": 1}).json()
    assert after["items"][0]["is_important"] is False


def test_search_by_importance_goes_through_the_whole_mailbox(mail_app):
    """`is:important` (requête tapée) est résolu côté serveur et restreint la liste."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-07T10:00:00Z",
                    keywords={"$important": True}),
        message_row("m2", "t2", "f-inbox", "2026-12-07T09:00:00Z", keywords={}),
    ]}
    client = mail_app.install_per_request(mail_transport(store))
    body = client.get(
        "/api/mail/threads", params={"mailbox_id": 1, "q": "is:important"}
    ).json()
    assert [item["thread_id"] for item in body["items"]] == ["t1"]
    assert body["items"][0]["is_important"] is True


def test_original_message_downloads_as_eml(mail_app):
    """« Télécharger l'original » restitue les octets RFC 5322, servis en `message/rfc822`."""
    original = b"From: Alice <alice@example.com>\r\nSubject: Devis\r\n\r\nBonjour\r\n"
    row = message_row(
        "m1", "t1", "f-inbox", "2026-12-07T10:00:00Z", subject="Devis / hiver"
    )
    row["blobId"] = "blob-original"
    client = mail_app.install(
        attachment_transport({CONTACT: [row]}, {"blob-original": (original, "message/rfc822")})
    )

    response = client.get("/api/mail/messages/m1/source", params={"mailbox_id": 1})
    assert response.status_code == 200
    assert response.content == original
    assert response.headers["content-type"].startswith("message/rfc822")
    assert response.headers["content-disposition"].startswith("attachment")
    assert "Devis" in response.headers["content-disposition"]
    assert response.headers["content-disposition"].endswith(".eml")


# --- T17 : règles de classement (filtres Sieve) -------------------------------

def filter_rule(rule_id: str = "r1", **overrides) -> dict:
    """Règle de classement bien formée, ajustable par test."""
    rule = {
        "id": rule_id,
        "name": f"Règle {rule_id}",
        "enabled": True,
        "match": "all",
        "conditions": [{"field": "subject", "op": "contains", "value": "facture"}],
        "actions": [{"type": "move", "value": "f-archive"}],
    }
    rule.update(overrides)
    return rule


def test_filters_start_empty_for_each_mailbox(mail_app):
    """Une boîte neuve n'a aucune règle : l'interface n'en a jamais créé."""
    client = mail_app.install(mail_transport({}, sieve_state={}))
    response = client.get("/api/mail/filters", params={"mailbox_id": 1})
    assert response.status_code == 200
    assert response.json() == {"rules": []}


def test_filters_require_a_single_mailbox(mail_app):
    """Une règle appartient à une adresse : la vue unifiée est refusée."""
    client = mail_app.install(mail_transport({}, sieve_state={}))
    assert client.get("/api/mail/filters").status_code == 422
    assert client.get(
        "/api/mail/filters", params={"mailbox_id": "all"}
    ).status_code == 422


def test_saving_filters_activates_and_reads_back_the_script(mail_app):
    """Enregistrer active un script Sieve unique, relu ensuite à l'identique."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    rules = [filter_rule()]
    response = client.put(
        "/api/mail/filters", params={"mailbox_id": 1}, json={"rules": rules}
    )
    assert response.status_code == 200
    saved = response.json()["rules"]
    assert saved[0]["id"] == "r1"
    assert saved[0]["conditions"] == [
        {"field": "subject", "op": "contains", "value": "facture"}
    ]
    assert saved[0]["actions"] == [{"type": "move", "value": "f-archive"}]

    scripts = sieve_state[CONTACT]
    assert len(scripts) == 1
    assert scripts[0]["name"] == mail_router.mail_rules.RULES_NAME
    assert scripts[0]["isActive"] is True

    reread = client.get("/api/mail/filters", params={"mailbox_id": 1}).json()["rules"]
    assert reread == saved


def test_saving_filters_reuses_the_active_script(mail_app):
    """Un second enregistrement met à jour le script au lieu d'en empiler un."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule()]})
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule(name="Règle modifiée")]})
    assert len(sieve_state[CONTACT]) == 1
    reread = client.get("/api/mail/filters", params={"mailbox_id": 1}).json()["rules"]
    assert reread[0]["name"] == "Règle modifiée"


def test_filters_are_isolated_per_mailbox(mail_app):
    """Une règle posée sur `contact@` n'existe pas sur `reservations@`."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule()]})
    assert client.get(
        "/api/mail/filters", params={"mailbox_id": 1}
    ).json()["rules"]
    assert client.get(
        "/api/mail/filters", params={"mailbox_id": 2}
    ).json()["rules"] == []
    assert CONTACT in sieve_state
    assert RESERVATIONS not in sieve_state


def test_empty_rules_remove_the_script(mail_app):
    """Une liste vide retire le script : le classement cesse à l'arrivée."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule()]})
    assert len(sieve_state[CONTACT]) == 1

    response = client.put("/api/mail/filters", params={"mailbox_id": 1},
                          json={"rules": []})
    assert response.status_code == 200
    assert response.json() == {"rules": []}
    assert sieve_state[CONTACT] == []


def test_invalid_filter_is_refused(mail_app):
    """Critère inconnu, cible absente ou règle incomplète : 422 sans écriture."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))

    unknown_field = filter_rule(
        conditions=[{"field": "nope", "op": "contains", "value": "x"}]
    )
    assert client.put(
        "/api/mail/filters", params={"mailbox_id": 1},
        json={"rules": [unknown_field]},
    ).status_code == 422

    missing_target = filter_rule(actions=[{"type": "move", "value": "f-missing"}])
    assert client.put(
        "/api/mail/filters", params={"mailbox_id": 1},
        json={"rules": [missing_target]},
    ).status_code == 422

    no_condition = filter_rule(conditions=[])
    assert client.put(
        "/api/mail/filters", params={"mailbox_id": 1},
        json={"rules": [no_condition]},
    ).status_code == 422

    bad_forward = filter_rule(actions=[{"type": "forward", "value": "pas-une-adresse"}])
    assert client.put(
        "/api/mail/filters", params={"mailbox_id": 1},
        json={"rules": [bad_forward]},
    ).status_code == 422

    # Rien n'a été enregistré.
    assert sieve_state.get(CONTACT) is None


def test_preview_matches_without_writing(mail_app):
    """L'aperçu évalue les derniers messages reçus sans rien enregistrer."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z", subject="Facture mars"),
        message_row("m2", "t2", "f-inbox", "2026-12-07T10:00:00Z", subject="Bonjour"),
    ]}
    sieve_state: dict = {}
    client = mail_app.install(mail_transport(store, sieve_state=sieve_state))
    response = client.post(
        "/api/mail/filters/preview", params={"mailbox_id": 1},
        json={"rules": [filter_rule()], "sample": 10},
    )
    assert response.status_code == 200
    by_id = {item["message_id"]: item for item in response.json()["messages"]}
    assert by_id["m1"]["matched_rule_ids"] == ["r1"]
    assert by_id["m1"]["actions"] == [
        {"type": "move", "value": "f-archive", "target": "Archive"}
    ]
    assert by_id["m2"]["matched_rule_ids"] == []

    # Aucune écriture : ni script Sieve ni modification de message.
    assert sieve_state == {}
    assert store[CONTACT][0]["mailboxIds"] == {"f-inbox": True}


def test_preview_skips_disabled_rules(mail_app):
    """Une règle désactivée ne participe pas à l'aperçu."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z", subject="Facture mars"),
    ]}
    client = mail_app.install(mail_transport(store, sieve_state={}))
    response = client.post(
        "/api/mail/filters/preview", params={"mailbox_id": 1},
        json={"rules": [filter_rule(enabled=False)], "sample": 10},
    )
    assert response.json()["messages"][0]["matched_rule_ids"] == []


def test_preview_rejects_out_of_range_sample(mail_app):
    """L'échantillon d'aperçu est borné (1 à 100)."""
    client = mail_app.install(mail_transport({}, sieve_state={}))
    for sample in (0, 101):
        assert client.post(
            "/api/mail/filters/preview", params={"mailbox_id": 1},
            json={"rules": [filter_rule()], "sample": sample},
        ).status_code == 422


def test_apply_without_saved_rules_does_nothing(mail_app):
    """Sans règle enregistrée, l'application rétroactive ne touche à rien."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z", subject="Facture"),
    ]}
    client = mail_app.install(mail_transport(store, sieve_state={}))
    response = client.post(
        "/api/mail/filters/apply", params={"mailbox_id": 1}, json={"limit": 10}
    )
    assert response.json() == {"scanned": 0, "matched": 0, "applied": 0}
    assert store[CONTACT][0]["mailboxIds"] == {"f-inbox": True}


def test_apply_is_retroactive_and_bounded(mail_app):
    """Appliquer range les messages déjà reçus, dans la limite demandée."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z", subject="Facture mars"),
        message_row("m2", "t2", "f-inbox", "2026-12-07T10:00:00Z", subject="Bonjour"),
    ]}
    sieve_state: dict = {}
    client = mail_app.install(mail_transport(store, sieve_state=sieve_state))
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule()]})
    response = client.post(
        "/api/mail/filters/apply", params={"mailbox_id": 1}, json={"limit": 50}
    )
    assert response.status_code == 200
    assert response.json() == {"scanned": 2, "matched": 1, "applied": 1}
    by_id = {message["id"]: message for message in store[CONTACT]}
    assert by_id["m1"]["mailboxIds"] == {"f-archive": True}
    assert by_id["m2"]["mailboxIds"] == {"f-inbox": True}


def test_apply_respects_the_limit(mail_app):
    """Seuls les `limit` messages les plus récents sont examinés."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z", subject="Facture 1"),
        message_row("m2", "t2", "f-inbox", "2026-12-07T10:00:00Z", subject="Facture 2"),
    ]}
    client = mail_app.install(mail_transport(store, sieve_state={}))
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule()]})
    response = client.post(
        "/api/mail/filters/apply", params={"mailbox_id": 1}, json={"limit": 1}
    )
    assert response.json() == {"scanned": 1, "matched": 1, "applied": 1}
    by_id = {message["id"]: message for message in store[CONTACT]}
    assert by_id["m1"]["mailboxIds"] == {"f-archive": True}
    assert by_id["m2"]["mailboxIds"] == {"f-inbox": True}


def test_apply_marks_matching_messages_and_flags_them(mail_app):
    """Combinaison d'actions : lire, étoiler et ranger un message déjà reçu."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z",
                    subject="Facture mars", keywords={}),
    ]}
    client = mail_app.install(mail_transport(store, sieve_state={}))
    client.put("/api/mail/filters", params={"mailbox_id": 1}, json={"rules": [
        filter_rule(actions=[
            {"type": "move", "value": "f-archive"},
            {"type": "mark_read", "value": ""},
            {"type": "star", "value": ""},
        ]),
    ]})
    body = client.post(
        "/api/mail/filters/apply", params={"mailbox_id": 1}, json={"limit": 10}
    ).json()
    assert body == {"scanned": 1, "matched": 1, "applied": 1}
    message = store[CONTACT][0]
    assert message["mailboxIds"] == {"f-archive": True}
    assert message["keywords"] == {"$seen": True, "$flagged": True}


def test_apply_can_send_a_match_to_trash(mail_app):
    """L'action « Supprimer » range les messages correspondants dans la corbeille."""
    store = {CONTACT: [
        message_row("m1", "t1", "f-inbox", "2026-12-08T10:00:00Z", subject="Facture"),
    ]}
    client = mail_app.install(mail_transport(store, sieve_state={}))
    client.put("/api/mail/filters", params={"mailbox_id": 1}, json={"rules": [
        filter_rule(actions=[{"type": "delete", "value": ""}]),
    ]})
    body = client.post(
        "/api/mail/filters/apply", params={"mailbox_id": 1}, json={"limit": 10}
    ).json()
    assert body["applied"] == 1
    assert store[CONTACT][0]["mailboxIds"] == {"f-trash": True}


def test_apply_rejects_out_of_range_limit(mail_app):
    """La borne de l'application rétroactive est validée (1 à 1000)."""
    client = mail_app.install(mail_transport({}, sieve_state={}))
    for limit in (0, 1001):
        assert client.post(
            "/api/mail/filters/apply", params={"mailbox_id": 1}, json={"limit": limit}
        ).status_code == 422


# --- T17 : blocage d'expéditeur (Sieve `discard`) ----------------------------


def filter_block(scope: str = "address", value: str = "spam@example.com",
                 block_id: str | None = None) -> dict:
    """Entrée de blocage bien formée, ajustable par test."""
    block = {"scope": scope, "value": value}
    if block_id is not None:
        block["id"] = block_id
    return block


def test_blocked_senders_start_empty(mail_app):
    """Une boîte neuve n'a aucun expéditeur bloqué."""
    client = mail_app.install(mail_transport({}, sieve_state={}))
    response = client.get("/api/mail/filters/blocks", params={"mailbox_id": 1})
    assert response.status_code == 200
    assert response.json() == {"blocks": []}


def test_blocked_senders_require_a_single_mailbox(mail_app):
    """Le blocage appartient à une adresse : la vue unifiée est refusée."""
    client = mail_app.install(mail_transport({}, sieve_state={}))
    assert client.get("/api/mail/filters/blocks").status_code == 422
    assert client.get(
        "/api/mail/filters/blocks", params={"mailbox_id": "all"}
    ).status_code == 422


def test_blocking_a_sender_activates_the_script(mail_app):
    """Bloquer un expéditeur active le script Sieve et normalise la liste."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    response = client.put(
        "/api/mail/filters/blocks", params={"mailbox_id": 1},
        json={"blocks": [
            filter_block("address", "Spam@Example.com"),
            filter_block("domain", "@promo.example.net"),
        ]},
    )
    assert response.status_code == 200
    blocks = response.json()["blocks"]
    assert blocks[0] == {"id": "b1", "scope": "address", "value": "spam@example.com"}
    assert blocks[1] == {"id": "b2", "scope": "domain", "value": "promo.example.net"}

    scripts = sieve_state[CONTACT]
    assert len(scripts) == 1
    assert scripts[0]["name"] == mail_router.mail_rules.RULES_NAME
    assert scripts[0]["isActive"] is True

    reread = client.get(
        "/api/mail/filters/blocks", params={"mailbox_id": 1}
    ).json()["blocks"]
    assert reread == blocks


def test_blocked_senders_are_isolated_per_mailbox(mail_app):
    """Un expéditeur bloqué sur `contact@` ne l'est pas sur `reservations@`."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    client.put("/api/mail/filters/blocks", params={"mailbox_id": 1},
               json={"blocks": [filter_block()]})
    assert client.get(
        "/api/mail/filters/blocks", params={"mailbox_id": 1}
    ).json()["blocks"]
    assert client.get(
        "/api/mail/filters/blocks", params={"mailbox_id": 2}
    ).json()["blocks"] == []
    assert CONTACT in sieve_state
    assert RESERVATIONS not in sieve_state


def test_blocks_and_rules_share_one_script(mail_app):
    """Règles et blocages vivent dans le même script sans se détruire."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    client.put("/api/mail/filters", params={"mailbox_id": 1},
               json={"rules": [filter_rule()]})
    client.put("/api/mail/filters/blocks", params={"mailbox_id": 1},
               json={"blocks": [filter_block()]})
    assert len(sieve_state[CONTACT]) == 1  # un seul script actif

    assert client.get(
        "/api/mail/filters", params={"mailbox_id": 1}
    ).json()["rules"][0]["id"] == "r1"
    assert client.get(
        "/api/mail/filters/blocks", params={"mailbox_id": 1}
    ).json()["blocks"][0]["value"] == "spam@example.com"

    # Retirer les règles laisse les blocages en place.
    client.put("/api/mail/filters", params={"mailbox_id": 1}, json={"rules": []})
    assert client.get(
        "/api/mail/filters/blocks", params={"mailbox_id": 1}
    ).json()["blocks"]
    # Retirer aussi les blocages retire le script.
    client.put("/api/mail/filters/blocks", params={"mailbox_id": 1},
               json={"blocks": []})
    assert sieve_state[CONTACT] == []


def test_invalid_block_is_refused(mail_app):
    """Adresse, domaine, type ou doublon invalides : 422 sans écriture."""
    sieve_state: dict = {}
    client = mail_app.install(mail_transport({}, sieve_state=sieve_state))
    for payload in (
        [filter_block("address", "pas-une-adresse")],
        [filter_block("domain", "pas de domaine")],
        [filter_block("scope-inconnu", "x@y.fr")],
        [filter_block("address", "a@b.fr"), filter_block("address", "A@B.fr")],
    ):
        assert client.put(
            "/api/mail/filters/blocks", params={"mailbox_id": 1},
            json={"blocks": payload},
        ).status_code == 422
    assert sieve_state.get(CONTACT) is None  # rien n'a été enregistré


def test_build_script_discards_before_classifying():
    """Le script généré rejette l'expéditeur bloqué **avant** le classement."""
    engine = mail_router.mail_rules
    folder_names = {"f-archive": "Archive"}
    rules = engine.normalize([filter_rule()], folder_names, {})
    blocks = engine.normalize_blocks([
        filter_block("address", "spam@example.com"),
        filter_block("domain", "promo.example.net"),
    ])
    script = engine.build_script(rules, blocks, folder_names, {})
    assert 'address :is "from" "spam@example.com"' in script
    assert 'address :domain :is "from" "promo.example.net"' in script
    assert "discard;" in script and "stop;" in script
    assert script.index("# --- Expéditeurs bloqués") < script.index(
        "# --- Règles de classement"
    )
    # Script auto-descriptif : les deux commentaires sont relus à l'identique.
    assert engine.parse_blocks(script) == blocks
    assert engine.parse_script(script) == rules


# --- T17 : répondeur d'absence (VacationResponse, RFC 9073) -------------------


def test_vacation_defaults_to_disabled(mail_app):
    """Une boîte neuve a un répondeur désactivé, sans contenu résiduel."""
    client = mail_app.install(mail_transport({}, vacation_state={}))
    response = client.get("/api/mail/vacation", params={"mailbox_id": 1})
    assert response.status_code == 200
    assert response.json() == {"vacation": {
        "is_enabled": False, "from_date": None, "to_date": None,
        "subject": "", "text_body": "", "html_body": "",
    }}


def test_vacation_requires_a_single_mailbox(mail_app):
    """Un répondeur appartient à une adresse : la vue unifiée est refusée."""
    client = mail_app.install(mail_transport({}, vacation_state={}))
    assert client.get("/api/mail/vacation").status_code == 422
    assert client.get(
        "/api/mail/vacation", params={"mailbox_id": "all"}
    ).status_code == 422


def test_vacation_enable_round_trip_normalizes_dates(mail_app):
    """Activer fixe bornes et message ; les dates reviennent normalisées en UTC."""
    vacation_state: dict = {}
    client = mail_app.install(mail_transport({}, vacation_state=vacation_state))
    response = client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={
            "is_enabled": True,
            "from_date": "2026-12-10T09:00:00+01:00",
            "to_date": "2026-12-20T18:00:00+01:00",
            "subject": "Absent du bureau",
            "text_body": "Je reviens le 20 décembre.",
        },
    )
    assert response.status_code == 200
    vacation = response.json()["vacation"]
    assert vacation["is_enabled"] is True
    assert vacation["from_date"] == "2026-12-10T08:00:00Z"
    assert vacation["to_date"] == "2026-12-20T17:00:00Z"
    assert vacation["subject"] == "Absent du bureau"

    reread = client.get(
        "/api/mail/vacation", params={"mailbox_id": 1}
    ).json()["vacation"]
    assert reread == vacation
    assert vacation_state[CONTACT]["isEnabled"] is True


def test_vacation_rejects_missing_subject_or_message(mail_app):
    """Objet et message sont obligatoires pour activer : 422 sans écriture."""
    vacation_state: dict = {}
    client = mail_app.install(mail_transport({}, vacation_state=vacation_state))
    assert client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "", "text_body": "Coucou"},
    ).status_code == 422
    assert client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "Absence", "text_body": ""},
    ).status_code == 422
    assert vacation_state.get(CONTACT) is None


def test_vacation_rejects_naive_date_and_bad_order(mail_app):
    """Les bornes exigent un fuseau explicite et un ordre début < fin."""
    vacation_state: dict = {}
    client = mail_app.install(mail_transport({}, vacation_state=vacation_state))
    assert client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "Absence", "text_body": "Coucou",
              "from_date": "2026-12-10T09:00:00"},
    ).status_code == 422
    assert client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "Absence", "text_body": "Coucou",
              "from_date": "2026-12-20T09:00:00Z",
              "to_date": "2026-12-10T09:00:00Z"},
    ).status_code == 422
    assert vacation_state.get(CONTACT) is None


def test_vacation_runs_without_bounds(mail_app):
    """Sans bornes, le répondeur court jusqu'à sa désactivation."""
    client = mail_app.install(mail_transport({}, vacation_state={}))
    vacation = client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "Absence", "text_body": "Coucou"},
    ).json()["vacation"]
    assert vacation["is_enabled"] is True
    assert vacation["from_date"] is None
    assert vacation["to_date"] is None


def test_vacation_disable_clears_bounds_and_message(mail_app):
    """Désactiver efface bornes et contenu : aucune réponse résiduelle."""
    vacation_state: dict = {}
    client = mail_app.install(mail_transport({}, vacation_state=vacation_state))
    client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "Absence", "text_body": "Coucou",
              "from_date": "2026-12-10T09:00:00Z",
              "to_date": "2026-12-20T09:00:00Z"},
    )
    response = client.put(
        "/api/mail/vacation", params={"mailbox_id": 1}, json={"is_enabled": False}
    )
    assert response.status_code == 200
    assert response.json()["vacation"] == {
        "is_enabled": False, "from_date": None, "to_date": None,
        "subject": "", "text_body": "", "html_body": "",
    }
    assert vacation_state[CONTACT]["isEnabled"] is False
    assert vacation_state[CONTACT]["subject"] is None


def test_vacation_is_isolated_per_mailbox(mail_app):
    """Le répondeur de `contact@` n'existe pas sur `reservations@`."""
    vacation_state: dict = {}
    client = mail_app.install(mail_transport({}, vacation_state=vacation_state))
    client.put(
        "/api/mail/vacation", params={"mailbox_id": 1},
        json={"is_enabled": True, "subject": "Absence", "text_body": "Coucou"},
    )
    assert client.get(
        "/api/mail/vacation", params={"mailbox_id": 1}
    ).json()["vacation"]["is_enabled"] is True
    assert client.get(
        "/api/mail/vacation", params={"mailbox_id": 2}
    ).json()["vacation"]["is_enabled"] is False
    assert CONTACT in vacation_state
    assert RESERVATIONS not in vacation_state


# --- T18 : synchronisation, reconnexion (états JMAP et push) ------------------


def test_sync_state_returns_tracked_types(mail_app):
    """`/sync/state` expose un état par type suivi : point de départ du rattrapage."""
    client = mail_app.install(mail_transport({}))
    response = client.get("/api/mail/sync/state", params={"mailbox_id": 1})
    assert response.status_code == 200
    states = response.json()["states"]
    assert set(states) == {"Mailbox", "Email", "Thread", "EmailSubmission"}
    assert all(isinstance(value, str) and value for value in states.values())


def test_sync_state_requires_a_single_mailbox(mail_app):
    """La synchronisation est propre à une adresse : la vue unifiée est refusée."""
    client = mail_app.install(mail_transport({}))
    assert client.get("/api/mail/sync/state").status_code == 422
    assert client.get(
        "/api/mail/sync/state", params={"mailbox_id": "all"}
    ).status_code == 422


def test_sync_changes_reports_moved_type(mail_app):
    """Un type ayant bougé est signalé ; les états neufs sont renvoyés au client."""
    client = mail_app.install(mail_transport({}))
    known = {"Mailbox": "mb1", "Email": "e1", "Thread": "t1", "EmailSubmission": "s1"}
    response = client.post(
        "/api/mail/sync/changes", params={"mailbox_id": 1}, json={"states": known}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["changed"]["Email"] is True
    assert body["changed"]["Thread"] is False
    assert body["resync"] == []
    assert body["states"]["Email"] == "e2"


def test_sync_changes_bootstrap_signals_no_change(mail_app):
    """Sans état connu, on **amorce** : aucun changement signalé (pas de rechargement)."""
    client = mail_app.install(mail_transport({}))
    response = client.post(
        "/api/mail/sync/changes", params={"mailbox_id": 1}, json={"states": {}}
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body["states"]) == {"Mailbox", "Email", "Thread", "EmailSubmission"}
    assert not any(body["changed"].values())
    assert body["resync"] == []


def test_sync_changes_forces_resync_on_stale_state(mail_app):
    """Un état trop ancien (`cannotCalculateChanges`) impose un rechargement complet."""
    client = mail_app.install(mail_transport({}, resync_types={"Email"}))
    response = client.post(
        "/api/mail/sync/changes", params={"mailbox_id": 1},
        json={"states": {"Email": "trop-vieux"}},
    )
    assert response.status_code == 200
    body = response.json()
    assert "Email" in body["resync"]
    assert body["changed"]["Email"] is True
    assert body["states"]["Email"] == "e1"  # état relu, prêt pour le prochain cycle


def test_sync_changes_requires_a_single_mailbox(mail_app):
    """Le rattrapage est mono-boîte : `mailbox_id` précis obligatoire."""
    client = mail_app.install(mail_transport({}))
    assert client.post(
        "/api/mail/sync/changes", json={"states": {}}
    ).status_code == 422
    assert client.post(
        "/api/mail/sync/changes", params={"mailbox_id": "all"}, json={"states": {}}
    ).status_code == 422


def test_sync_events_relays_only_tracked_types(mail_app):
    """Le flux SSE ne relaie que les types suivis, sous forme de trames `data:`."""
    client = mail_app.install(mail_transport({}))
    response = client.get("/api/mail/sync/events", params={"mailbox_id": 1})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    assert ": connecté" in body
    assert '"Email":"e2"' in body
    assert '"Mailbox":"mb2"' in body
    assert "Foo" not in body  # type non suivi écarté


def test_sync_events_degrades_without_push(mail_app):
    """Boîte sans flux d'événements : **503** explicite, le client bascule en sondage."""
    client = mail_app.install(mail_transport({}, push=False))
    response = client.get("/api/mail/sync/events", params={"mailbox_id": 1})
    assert response.status_code == 503


def test_sync_events_closes_when_the_mailbox_is_removed(mail_app):
    """Boîte **retirée** pendant la session : le flux ouvert cesse d'émettre.

    Le compte reste actif et garde le droit de lire — seul l'accès à la boîte
    visée a été ôté. Le flux déjà ouvert doit se refermer sur une revalidation de
    la boîte, pas seulement du droit de lire général.
    """
    mail_app.repository.invisible = {1}
    client = mail_app.install(mail_transport({}))
    response = client.get("/api/mail/sync/events", params={"mailbox_id": 1})
    assert response.status_code == 200
    body = response.text
    assert ": connecté" in body  # le flux s'ouvre…
    assert '"Email"' not in body  # … puis se ferme : plus aucun changement relayé


# --- Photo de signature (Drive partagé, toutes les organisations) -------------

DRIVE_ROOT = "drive-root-0123456789"
DRIVE_PHOTO_ID = "drive-photo-abcdef0123456789"
PHOTO_BYTES = b"\x89PNG\r\n\x1a\n" + b"photo-de-signature" * 4
JPEG_BYTES = b"\xff\xd8\xff" + b"photo-de-signature" * 4


@pytest.fixture(scope="module")
def service_account_json():
    """Compte de service de test : clé RSA réelle (l'assertion JWT est signée)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return json.dumps(
        {
            "client_email": "signature@projet.iam.gserviceaccount.com",
            "private_key": pem,
        }
    )


@pytest.fixture()
def photo_app(monkeypatch, service_account_json):
    """Harness dont l'identité de service Drive est **configurée** (toutes les orgs)."""
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", FERNET_KEY.decode("ascii"))
    monkeypatch.setattr(mail_router, "SIGNATURE_PHOTO_DRIVE_FOLDER_ID", DRIVE_ROOT)
    monkeypatch.setattr(
        mail_router, "SIGNATURE_PHOTO_DRIVE_CREDENTIALS", service_account_json
    )
    monkeypatch.setattr(mail_router, "SIGNATURE_PHOTO_MAX_BYTES", 1_000_000)
    repository = FakeMailRepository(mailbox_rows())
    repository.org_id = 1
    harness = MailHarness(repository)
    yield harness
    fastapi_app.dependency_overrides.clear()
    mail_router.http_client = _REAL_HTTP_CLIENT
    for http in harness._clients:
        asyncio.run(http.aclose())


def with_photo(harness, mailbox_id: int = 1, file_id: str = DRIVE_PHOTO_ID) -> None:
    """Rattache une photo (référence Drive) à une boîte du dépôt simulé."""
    for row in harness.repository.list():
        if row["id"] == mailbox_id:
            row["signature_photo_file_id"] = file_id


def _part_body(raw: bytes) -> bytes:
    """Corps d'une partie multipart (après l'en-tête, sans le CRLF de fin)."""
    _, _, body = raw.partition(b"\r\n\r\n")
    return body[:-2] if body.endswith(b"\r\n") else body


class FakeDrive:
    """Drive partagé simulé : dossier racine, **dossier par organisation**, fichiers.

    Couvre les cinq appels réellement utilisés par l'API : jeton OAuth, recherche
    de dossier (`GET …/files?q=`), création de dossier (`POST …/files`), dépôt d'un
    original (`uploadType=multipart`) et mise à la corbeille (`PATCH trashed`).
    """

    def __init__(self, inner, *, root: str = DRIVE_ROOT):
        self.inner = inner
        self.root = root
        self.folders: dict[str, str] = {}
        self.files: dict[str, dict] = {}
        self.parents: dict[str, list[str]] = {}
        self.requests: list[httpx.Request] = []
        self._seq = 0

    def add_file(
        self,
        file_id: str,
        *,
        data: bytes = PHOTO_BYTES,
        mime: str = "image/png",
        name: str = "signature.png",
        trashed: bool = False,
        parents: list[str] | None = None,
    ) -> None:
        self.files[file_id] = {
            "data": data,
            "mimeType": mime,
            "name": name,
            "trashed": trashed,
        }
        self.parents[file_id] = parents if parents is not None else [self.root]

    def _new_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:016d}"

    def _drive(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/drive/v3/files" and request.method == "GET":
            query = request.url.params.get("q", "")
            name = query.split("name = '", 1)[1].split("'", 1)[0] if "name = '" in query else ""
            folder = self.folders.get(name)
            return httpx.Response(
                200, json={"files": [{"id": folder, "name": name}] if folder else []}
            )
        if path == "/drive/v3/files" and request.method == "POST":
            body = json.loads(request.content)
            folder = self._new_id("folder")
            self.folders[body["name"]] = folder
            return httpx.Response(200, json={"id": folder})
        if path == "/upload/drive/v3/files":
            boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
            parts = request.content.split(b"--" + boundary)
            metadata = json.loads(_part_body(parts[1]).decode("utf-8"))
            data = _part_body(parts[2])
            mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
            file_id = self._new_id("file")
            self.files[file_id] = {
                "data": data,
                "mimeType": mime,
                "name": metadata.get("name", "signature.png"),
                "trashed": False,
            }
            self.parents[file_id] = metadata.get("parents", [])
            return httpx.Response(200, json={"id": file_id})
        if path.startswith("/drive/v3/files/"):
            file_id = path.rsplit("/", 1)[-1]
            entry = self.files.get(file_id)
            if entry is None:
                return httpx.Response(404, json={"error": {"code": 404}})
            if request.method == "PATCH":
                if json.loads(request.content).get("trashed"):
                    entry["trashed"] = True
                return httpx.Response(200, json={"id": file_id})
            if request.url.params.get("alt") == "media":
                return httpx.Response(
                    200, content=entry["data"], headers={"Content-Type": entry["mimeType"]}
                )
            return httpx.Response(
                200,
                json={
                    "id": file_id,
                    "name": entry["name"],
                    "mimeType": entry["mimeType"],
                    "size": str(len(entry["data"])),
                    "trashed": entry["trashed"],
                    "parents": self.parents.get(file_id, []),
                },
            )
        return httpx.Response(404, json={"error": {"code": 404}})

    def transport(self, *, token_status: int = 200) -> httpx.MockTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            host = request.url.host
            if host == "oauth2.googleapis.com":
                if token_status != 200:
                    return httpx.Response(token_status, json={"error": "invalid_grant"})
                return httpx.Response(
                    200, json={"access_token": "jeton", "expires_in": 3600}
                )
            if host == "www.googleapis.com":
                return self._drive(request)
            reply = self.inner.handler(request)
            return await reply if inspect.isawaitable(reply) else reply

        return httpx.MockTransport(handler)

    def trashed(self, file_id: str) -> bool:
        return bool(self.files.get(file_id, {}).get("trashed"))


def photo_client(harness, *, seeded=None, inner=None, token_status: int = 200):
    """Client de test avec un Drive simulé (fichiers pré-déposés, si fournis)."""
    drive = FakeDrive(inner if inner is not None else jmap_transport())
    for file_id, entry in (seeded or {}).items():
        drive.add_file(file_id, **entry)
    client = harness.install(drive.transport(token_status=token_status))
    return client, drive


def test_accounts_hides_the_photo_setting_without_a_drive_identity(mail_app):
    """Sans identité de service Drive, le réglage photo est **absent** partout."""
    client = mail_app.install(jmap_transport())
    boxes = client.get("/api/mail/accounts").json()
    assert all(
        box["signature_photo"] == {"eligible": False, "file_id": None} for box in boxes
    )


def test_accounts_exposes_the_photo_setting_for_every_organisation(photo_app):
    """Identité configurée : **toutes** les boîtes portent l'éligibilité."""
    with_photo(photo_app)
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    boxes = client.get("/api/mail/accounts").json()
    assert boxes[0]["signature_photo"]["eligible"] is True
    assert boxes[0]["signature_photo"]["file_id"] == DRIVE_PHOTO_ID
    assert boxes[0]["signature_photo"]["preview_url"].endswith(
        "/accounts/1/signature-photo"
    )
    # Une boîte sans photo garde l'éligibilité mais aucune référence ni aperçu.
    assert boxes[1]["signature_photo"] == {"eligible": True, "file_id": None}


def test_signature_photo_upload_stores_the_original_in_the_org_folder(photo_app):
    """Un PNG valide est déposé dans le dossier `org-1` et devient la photo active."""
    client, drive = photo_client(photo_app)
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("signature.png", PHOTO_BYTES, "image/png")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == "image/png"
    assert body["size"] == len(PHOTO_BYTES)
    assert body["preview_url"].endswith("/accounts/1/signature-photo")
    # Le dossier de l'organisation a été créé sous la racine, et l'original y est.
    assert "org-1" in drive.folders
    assert drive.parents[body["file_id"]] == [drive.folders["org-1"]]
    assert drive.files[body["file_id"]]["data"] == PHOTO_BYTES
    assert photo_app.repository.updated == (1, {"signature_photo_file_id": body["file_id"]})


def test_signature_photo_upload_accepts_a_jpeg(photo_app):
    """Le format est déduit des **octets** : un JPEG est accepté (`image/jpeg`)."""
    client, drive = photo_client(photo_app)
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("photo.bin", JPEG_BYTES, "application/octet-stream")},
    )
    assert response.status_code == 200
    assert response.json()["type"] == "image/jpeg"
    assert drive.files[response.json()["file_id"]]["mimeType"] == "image/jpeg"


def test_signature_photo_upload_rejects_a_non_image(photo_app):
    """Type réel vérifié : des octets non PNG/JPEG sont refusés (422), rien n'est stocké."""
    client, _ = photo_client(photo_app)
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("photo.png", b"%PDF-1.7 pas une image", "image/png")},
    )
    assert response.status_code == 422
    assert photo_app.repository.updated is None


def test_signature_photo_upload_rejects_an_oversized_original(photo_app, monkeypatch):
    """Au-delà de la borne, la photo est refusée (413) sans contact avec Drive."""
    monkeypatch.setattr(mail_router, "SIGNATURE_PHOTO_MAX_BYTES", 4)
    client, _ = photo_client(photo_app)
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("signature.png", PHOTO_BYTES, "image/png")},
    )
    assert response.status_code == 413
    assert photo_app.repository.updated is None


def test_signature_photo_upload_bounds_the_size_before_reading_the_file(photo_app, monkeypatch):
    """La borne est appliquée **avant** toute lecture du fichier.

    Des octets qui **ne sont pas** une image sont rejetés par la **taille** (413)
    et non par le format (422) : la vérification de taille précède l'inspection du
    contenu, sans jamais matérialiser le fichier en mémoire ni toucher Drive.
    """
    monkeypatch.setattr(mail_router, "SIGNATURE_PHOTO_MAX_BYTES", 4)
    client, drive = photo_client(photo_app)
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("gros.bin", b"%PDF-1.7 ce n'est pas une image", "image/png")},
    )
    assert response.status_code == 413
    assert photo_app.repository.updated is None
    assert drive.requests == []


def test_signature_photo_preview_reuses_the_request_client(photo_app):
    """L'aperçu suit le cycle de vie de `get_mail` : aucun client HTTP n'est créé
    en propre (donc rien à fermer à la main après une lecture réussie)."""
    with_photo(photo_app)
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    assert len(photo_app._clients) == 1
    assert client.get("/api/mail/accounts/1/signature-photo").status_code == 200
    # Un seul client : celui de la requête, fermé par la dépendance.
    assert len(photo_app._clients) == 1


def test_signature_photo_replacement_trashes_the_previous_original(photo_app):
    """Un remplacement réussi met l'ancien original à la **corbeille** du Drive."""
    with_photo(photo_app)
    client, drive = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("nouvelle.jpg", JPEG_BYTES, "image/jpeg")},
    )
    assert response.status_code == 200
    new_id = response.json()["file_id"]
    assert new_id != DRIVE_PHOTO_ID
    assert drive.trashed(DRIVE_PHOTO_ID) is True
    assert photo_app.repository.updated == (1, {"signature_photo_file_id": new_id})


def test_signature_photo_replacement_keeps_the_previous_on_failure(photo_app):
    """Drive indisponible : le remplacement échoue (503), l'ancienne photo reste active."""
    with_photo(photo_app)
    client, drive = photo_client(
        photo_app, seeded={DRIVE_PHOTO_ID: {}}, token_status=500
    )
    response = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("nouvelle.png", PHOTO_BYTES, "image/png")},
    )
    assert response.status_code == 503
    assert drive.trashed(DRIVE_PHOTO_ID) is False
    assert photo_app.repository.updated is None
    assert photo_app.repository.list()[0]["signature_photo_file_id"] == DRIVE_PHOTO_ID


def test_signature_photo_removal_trashes_the_original(photo_app):
    """Retirer la photo détache la référence et met l'original à la corbeille."""
    with_photo(photo_app)
    client, drive = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    response = client.delete("/api/mail/accounts/1/signature-photo")
    assert response.status_code == 204
    assert photo_app.repository.updated == (1, {"signature_photo_file_id": None})
    assert drive.trashed(DRIVE_PHOTO_ID) is True


def test_signature_photo_management_requires_mail_manage(photo_app):
    """Ajouter ou retirer une photo exige `mail.manage` (403 sinon)."""
    photo_app.repository.permissions = ["mail.read"]
    client, _ = photo_client(photo_app)
    uploaded = client.post(
        "/api/mail/accounts/1/signature-photo",
        files={"file": ("signature.png", PHOTO_BYTES, "image/png")},
    )
    assert uploaded.status_code == 403
    assert client.delete("/api/mail/accounts/1/signature-photo").status_code == 403


def test_signature_photo_of_an_out_of_scope_mailbox_is_not_found(photo_app):
    """Une boîte hors du périmètre du login reste inaccessible : **404** partout."""
    with_photo(photo_app, mailbox_id=2)
    photo_app.repository.invisible = {2}
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    assert client.get("/api/mail/accounts/2/signature-photo").status_code == 404
    assert (
        client.post(
            "/api/mail/accounts/2/signature-photo",
            files={"file": ("signature.png", PHOTO_BYTES, "image/png")},
        ).status_code
        == 404
    )
    assert client.delete("/api/mail/accounts/2/signature-photo").status_code == 404


def test_signature_photo_preview_streams_the_original_bytes(photo_app):
    """L'aperçu sert les octets lus par l'identité autorisée, en `inline`."""
    with_photo(photo_app)
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    response = client.get("/api/mail/accounts/1/signature-photo")
    assert response.status_code == 200
    assert response.content == PHOTO_BYTES
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"].startswith("inline")


def test_signature_photo_preview_is_absent_without_a_photo(photo_app):
    """Une boîte sans photo n'a pas d'aperçu (404)."""
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    assert client.get("/api/mail/accounts/1/signature-photo").status_code == 404


def test_signature_photo_preview_degrades_when_drive_is_down(photo_app):
    """Drive indisponible : l'aperçu répond **503** (l'appelant peut réessayer)."""
    with_photo(photo_app)
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}}, token_status=500)
    assert client.get("/api/mail/accounts/1/signature-photo").status_code == 503


def test_prepare_signature_photo_returns_an_inline_cid(photo_app):
    """`prepare` dépose la photo une fois : le message porte `disposition: inline` + `cid`."""
    with_photo(photo_app)
    records: list = []
    drive = FakeDrive(attachment_transport({CONTACT: []}, records=records))
    drive.add_file(DRIVE_PHOTO_ID)
    client = photo_app.install(drive.transport())
    prepared = client.post("/api/mail/accounts/1/signature-photo/prepare")
    assert prepared.status_code == 200
    body = prepared.json()
    assert body["cid"] and body["type"] == "image/png"
    assert body["size"] == len(PHOTO_BYTES)

    saved = client.post(
        "/api/mail/drafts",
        json={
            "mailbox_id": 1,
            "subject": "Avec photo",
            "html_body": f'<p><img src="cid:{body["cid"]}"></p>',
            "attachment_ids": [body["blob_id"]],
            "inline_ids": [body["blob_id"]],
        },
    )
    assert saved.status_code == 200
    part = created_message(records)["attachments"][0]
    assert part["disposition"] == "inline"
    assert part["cid"] == body["cid"]


def test_prepare_signature_photo_is_unavailable_without_a_photo(photo_app):
    """Sans photo pour la boîte, la préparation est introuvable (404)."""
    client, _ = photo_client(photo_app, seeded={DRIVE_PHOTO_ID: {}})
    assert client.post("/api/mail/accounts/1/signature-photo/prepare").status_code == 404


def test_drive_credentials_prefers_the_mounted_secret_file(monkeypatch, tmp_path):
    """Le secret **monté** (fichier) l'emporte sur la valeur inline."""
    from app import config

    secret = tmp_path / "drive-signature.json"
    secret.write_text('{"client_email": "svc@pierre.iam"}', encoding="utf-8")
    monkeypatch.setenv("SIGNATURE_PHOTO_DRIVE_CREDENTIALS_FILE", str(secret))
    monkeypatch.setenv("SIGNATURE_PHOTO_DRIVE_CREDENTIALS", "inline-ignoré")
    assert config._drive_credentials() == '{"client_email": "svc@pierre.iam"}'


def test_drive_credentials_fall_back_to_inline_then_to_nothing(monkeypatch):
    """Sans fichier : valeur inline ; un chemin illisible laisse la fonctionnalité inactive."""
    from app import config

    monkeypatch.delenv("SIGNATURE_PHOTO_DRIVE_CREDENTIALS_FILE", raising=False)
    monkeypatch.setenv("SIGNATURE_PHOTO_DRIVE_CREDENTIALS", "inline-json")
    assert config._drive_credentials() == "inline-json"

    monkeypatch.setenv("SIGNATURE_PHOTO_DRIVE_CREDENTIALS_FILE", "/chemin/inexistant.json")
    assert config._drive_credentials() == ""


