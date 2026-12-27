"""Routes de messagerie du Workspace, limitées à l'organisation du JWT."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import heapq
import hmac
import json
import logging
import os
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.headerregistry import Address
from itertools import islice
from typing import Any
from urllib.parse import quote

import httpx
import psycopg2
from anyio import CancelScope
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from psycopg2.extras import RealDictCursor
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.responses import JSONResponse, Response, StreamingResponse

from app import access
from app.config import (
    MAIL_MAX_ATTACHMENT_BYTES,
    MAIL_MAX_ATTACHMENTS_BYTES,
    MAIL_RETENTION_DAYS,
    MAIL_SNOOZE_POLL_SECONDS,
    SIGNATURE_PHOTO_DRIVE_CREDENTIALS,
    SIGNATURE_PHOTO_DRIVE_FOLDER_ID,
    SIGNATURE_PHOTO_MAX_BYTES,
)
from app.db import get_connection
from app.deps import get_current_user, get_db
from app.services import mail_rules, mail_search
from app.services.drive import DrivePhotoStore, SignaturePhotoError, detect_image
from app.services.jmap_client import (
    DEFAULT_SESSION_URL,
    JMAP_ID,
    SYNC_TYPES,
    JMAPClient,
    JMAPError,
)
from app.services.mail_rules import RulesError
from app.services.mail_search import SearchError, UnknownTarget

logger = logging.getLogger(__name__)

FOLDER_NAMES = {
    "inbox": "Boîte de réception",
    "snoozed": "En attente",
    "sent": "Envoyés",
    "drafts": "Brouillons",
    "trash": "Corbeille",
    "junk": "Indésirables",
}
# Mise en attente (T15) : Stalwart 1.2.4 n'a pas de snooze natif. On marque le
# message d'un mot-clé `$snoozed` portant l'échéance (`$snoozed-until:<iso-z>`,
# valeur minusculée par Stalwart) et on le range dans le dossier réel de rôle
# `snoozed`. Le réveil (retour en réception à l'échéance) est assuré par une
# tâche de fond (voir `snooze_wakeup_loop`).
SNOOZE_ROLE = "snoozed"
SNOOZE_KEYWORD = "$snoozed"
SNOOZE_UNTIL_PREFIX = "$snoozed-until:"
# Ignorer (T15) : fil archivé et marqué `$muted` ; une nouvelle réponse arrive en
# réception mais reste hors de la vue « non lus » tant que le fil est ignoré.
MUTED_KEYWORD = "$muted"
# Importance (T20) : marque un fil comme important (`$important`, façon Gmail),
# sans changement de schéma — c'est un mot-clé JMAP comme `$flagged`.
IMPORTANT_KEYWORD = "$important"
# Dossiers soumis à la rétention de Stalwart : l'API en affiche l'échéance.
RETENTION_ROLES = frozenset({"trash", "junk"})
# Clé du verrou consultatif PostgreSQL protégeant la tâche de fond de réveil : un
# seul processus réveille les fils « En attente » à la fois (plusieurs workers
# peuvent tourner ; le verrou évite les réveils concurrents).
SNOOZE_LOCK_KEY = 0x7765626D  # « webm »
# Vues virtuelles : des filtres de recherche, pas des dossiers JMAP réels.
# `starred` = messages marqués d'une étoile ; `all-mail` = tout sauf Corbeille et
# Indésirables. Leurs identifiants publics sont stables et suffisent à router `/threads`.
VIRTUAL_FOLDERS = {
    "starred": "Suivis",
    "all-mail": "Tous les messages",
}
# Vues de navigation sans dossier JMAP ni source de fils : « Programmés » liste les
# envois retenus (T14), servis par une route dédiée (`/scheduled`) et non `/threads`.
NAV_VIEWS = {"scheduled": "Programmés"}
# Ordre d'affichage de la navigation : rôles standard et vues virtuelles entrelacés.
# « En attente » (rôle `snoozed`) suit la Réception ; absent tant qu'aucun fil n'a
# été mis en attente (le dossier est créé au premier usage).
FOLDER_ORDER = ["inbox", "snoozed", "starred", "sent", "drafts", "scheduled", "all-mail", "junk", "trash"]
# Délais d'annulation proposés pour un envoi retenu (secondes) — cf. Gmail.
UNDO_DELAYS = (5, 10, 20, 30)
# Commandes métier uniques de la sélection, des menus de ligne/clavier et du fil.
# `undo` (rétablir l'état antérieur) est traité à part : il porte des états, pas des cibles.
# `label`/`unlabel` appliquent ou retirent un libellé (`label_id`) sur les cibles.
# `snooze`/`unsnooze` mettent en attente / réactivent ; `mute`/`unmute` ignorent /
# réactivent (T15).
MASS_ACTIONS = frozenset({
    "read", "unread", "star", "unstar", "important", "unimportant",
    "archive", "inbox", "trash", "restore", "spam", "unspam", "delete",
    "label", "unlabel", "snooze", "unsnooze", "mute", "unmute",
})
# Couleur des libellés : Stalwart n'en persiste aucune, on la déduit du nom pour
# qu'elle soit stable, identique d'un appareil à l'autre, sans changer le schéma.
LABEL_PALETTE = (
    "#568b47", "#103d2c", "#b45309", "#9d174d",
    "#1d4ed8", "#0f766e", "#7c3aed", "#c2410c",
)
# Rôles JMAP visés par l'opérateur `in:` du parseur de recherche.
IN_ROLES = {
    "inbox": "inbox", "reception": "inbox", "réception": "inbox",
    "sent": "sent", "envoyes": "sent", "envoyés": "sent",
    "drafts": "drafts", "brouillons": "drafts",
    "trash": "trash", "corbeille": "trash", "deleted": "trash",
    "junk": "junk", "spam": "junk", "indesirables": "junk", "indésirables": "junk",
    "archive": "archive", "archives": "archive",
    "snoozed": "snoozed", "en-attente": "snoozed", "attente": "snoozed",
}
SUMMARY_PROPERTIES = [
    "id", "threadId", "receivedAt", "subject", "preview", "from",
    "keywords", "hasAttachment", "mailboxIds",
]
DETAIL_PROPERTIES = [
    "id", "from", "to", "cc", "replyTo", "receivedAt", "sentAt", "subject",
    "keywords", "htmlBody", "textBody", "bodyValues", "attachments", "mailboxIds",
]
SETTINGS_FIELDS = (
    "display_name",
    "signature_html",
    "color_tag",
)
ARRAY_FIELDS = {"to", "cc", "bcc", "attachment_ids", "inline_ids"}
MIME_TYPE = re.compile(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+")
MAX_JMAP_INT = (1 << 53) - 1
MAX_MAILBOX_ID = (1 << 31) - 1


def fail(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


# Traduction d'un échec JMAP en réponse HTTP française. Partagée par le
# gestionnaire de route et par la vue unifiée, qui doit signaler quelle adresse
# est indisponible sans faire échouer toute la page.
JMAP_ERRORS = {
    "notFound": (404, "L’élément demandé est introuvable."),
    "notDraft": (409, "Ce message n’est plus un brouillon."),
    "stateMismatch": (409, "La boîte a changé pendant l’opération."),
    "tooLarge": (413, "Le fichier ou le message est trop volumineux."),
    "overQuota": (409, "Le quota de la boîte est atteint."),
    "forbidden": (403, "Cette opération est interdite sur la boîte."),
    "blobNotFound": (422, "Une pièce jointe a expiré ou est introuvable."),
    "invalidProperties": (422, "Stalwart a refusé le contenu du message."),
    "invalidRecipients": (422, "Stalwart a refusé les destinataires."),
    "noRecipients": (422, "Indique au moins un destinataire."),
    "unsupportedFilter": (422, "Ce filtre de recherche est indisponible."),
    "rateLimit": (503, "Le serveur de messagerie est temporairement occupé."),
    "timeout": (504, "Le serveur de messagerie a mis trop de temps à répondre."),
    "submissionUncertain": (
        502,
        "L’envoi n’a pas pu être confirmé. Vérifie les messages envoyés "
        "avant de réessayer.",
    ),
    # Une identité d'envoi absente n'est pas une panne passagère : le réessai ne
    # la fera pas apparaître. On la signale comme un contenu inexploitable.
    "identityMissing": (422, "Aucune identité d’envoi ne correspond à cette adresse."),
    # L'annulation n'est possible que tant que la remise est en attente : une fois
    # partie, Stalwart refuse et l'écran l'annonce plutôt que de mentir.
    "cannotUnsend": (409, "Ce message est déjà parti : il ne peut plus être annulé."),
    # Règles de classement (T17) : une boîte sans capacité Sieve ou un script
    # actif que Stalwart refuse de supprimer avant désactivation.
    "sieveUnavailable": (503, "Les règles de classement sont indisponibles sur cette boîte."),
    "sieveIsActive": (409, "Le script de règles est actif : désactive-le avant de le supprimer."),
    # Répondeur d'absence (T17) : boîte sans capacité `vacationresponse`.
    "vacationUnavailable": (503, "Le répondeur d’absence est indisponible sur cette boîte."),
    # Synchronisation (T18) : boîte sans flux d'événements (`eventSourceUrl`).
    "pushUnavailable": (503, "La synchronisation en temps réel est indisponible sur cette boîte."),
}


def jmap_error_status(kind: str) -> tuple[int, str]:
    return JMAP_ERRORS.get(
        kind, (502, "Le serveur de messagerie n’a pas pu traiter la demande.")
    )


class MailRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise fail(422, "Les paramètres de messagerie sont invalides.") from exc
            except psycopg2.Error as exc:
                logger.warning("Erreur PostgreSQL pour la messagerie (%s)", exc.pgcode)
                raise fail(503, "La messagerie est temporairement indisponible.") from exc
            except JMAPError as exc:
                status, detail = jmap_error_status(exc.kind)
                raise fail(status, detail) from exc
            except RulesError as exc:
                raise fail(422, str(exc)) from exc

        return route


router = APIRouter(prefix="/api/mail", tags=["mail"], route_class=MailRoute)


def _require_mail_permission(permissions, permission: str) -> None:
    """Contrôle d'accès centralisé de la messagerie.

    `permissions` est le jeu de droits **résolu de la session** ; `None` désigne un
    appel technique (fixtures, dépôt hors requête) qui n'est pas filtré — le vrai
    chemin HTTP le porte toujours.
    """
    if permissions is None:
        return
    if permission not in permissions:
        raise fail(403, "Ton accès ne couvre pas cette action de messagerie.")


class MailRepository:
    def __init__(
        self,
        db,
        org_id: int,
        user_id: int | None = None,
        permissions=None,
        privileged: bool = False,
    ):
        self.db = db
        self.org_id = org_id
        # Lot 8 : identifiant du login courant. `None` (appels techniques, fixtures)
        # laisse l'accès borné à l'organisation, sans filtrage par personne.
        self.user_id = user_id
        # Droits résolus de la session : `None` = appel technique (non filtré).
        self.permissions = None if permissions is None else list(permissions)
        # Session privilégiée (admin Pierre ou assistance) : ses droits ne
        # dépendent pas des permissions stockées.
        self.privileged = privileged

    def require(self, permission: str) -> None:
        _require_mail_permission(self.permissions, permission)

    def has_permission(self, permission: str) -> bool:
        return self.permissions is None or permission in self.permissions

    def list(self) -> list[dict[str, Any]]:
        with self.db, self.db.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT id, address, display_name, color_tag, signature_html,
                       signature_photo_file_id,
                       stalwart_principal, credentials_encrypted, is_default, state
                  FROM mailboxes
                 WHERE org_id = %s
                 ORDER BY is_default DESC, id
                """,
                (self.org_id,),
            )
            rows = [dict(row) for row in cursor.fetchall()]
        # Seules les boîtes **actives** sont consultables et expéditrices : une
        # boîte suspendue (ou en cours de provisionnement, ou en échec) disparaît
        # de la messagerie, y compris pour une session déjà ouverte. Ses messages,
        # brouillons et rattachements restent en place — rien n'est supprimé.
        rows = [row for row in rows if (row.get("state") or "active") == "active"]
        if self.user_id is None:
            # Appel technique : accès borné à l'organisation, non filtré par personne.
            return rows
        granted = self.granted_mailbox_ids()
        # Nouveau sens (migration 003) : une liste de rattachements vide vaut
        # **zéro boîte**. Aucun accès explicite = aucune boîte visible ; l'ancien
        # « propriétaire voit toutes les boîtes » n'existe plus.
        return [row for row in rows if row["id"] in granted]

    def granted_mailbox_ids(self) -> set[int]:
        """Boîtes explicitement rattachées à `self.user_id` (**vide = zéro boîte**)."""
        with self.db.cursor() as cursor:
            cursor.execute(
                "SELECT mailbox_id FROM user_mailboxes WHERE user_id = %s",
                (self.user_id,),
            )
            return {row[0] for row in cursor.fetchall()}

    def mailbox_state(self, mailbox_id: int) -> str | None:
        """État d'une boîte **dans l'organisation** (`None` si hors périmètre)."""
        with self.db.cursor() as cursor:
            cursor.execute(
                "SELECT state FROM mailboxes WHERE id = %s AND org_id = %s",
                (mailbox_id, self.org_id),
            )
            row = cursor.fetchone()
        if row is None:
            return None
        return row["state"] if isinstance(row, Mapping) else row[0]

    def is_visible(self, mailbox_id: int) -> bool:
        """La boîte est visible par ce login (mêmes règles que `list`).

        Une boîte **non active** (suspendue, en cours de provisionnement ou en
        échec) cesse d'être visible : la revalidation d'un flux déjà ouvert
        (`mailbox_visible`) coupe alors la consultation et les envois.
        """
        if self.user_id is not None and mailbox_id not in self.granted_mailbox_ids():
            return False
        return self.mailbox_state(mailbox_id) == "active"

    def session_revoked(self) -> bool:
        """Revalide l'accès **avant d'émettre** sur un flux déjà ouvert.

        Un compte désactivé, supprimé, ou privé du droit de lire cesse d'être
        alimenté. Relecture en base à chaque vérification : l'état fait foi.
        """
        if self.user_id is None or self.permissions is None:
            return False
        with self.db.cursor() as cursor:
            cursor.execute("SELECT status FROM users WHERE id = %s", (self.user_id,))
            row = cursor.fetchone()
        if row is None:
            return True
        status = row["status"] if isinstance(row, Mapping) else row[0]
        if (status or access.STATUS_ACTIVE) != access.STATUS_ACTIVE:
            return True
        if self.privileged:
            # Admin Pierre / assistance : les droits dérivent du rôle, pas des
            # permissions stockées (seul l'état du compte compte).
            return False
        with self.db.cursor() as cursor:
            cursor.execute(
                "SELECT permission FROM user_permissions WHERE user_id = %s",
                (self.user_id,),
            )
            granted = [
                row["permission"] if isinstance(row, Mapping) else row[0]
                for row in cursor.fetchall()
            ]
        return access.MAIL_READ not in granted

    def update_settings(self, mailbox_id: int, values: dict[str, Any]) -> None:
        if not self.is_visible(mailbox_id):
            raise fail(404, "Cette boîte de messagerie est introuvable.")
        columns = [field for field in SETTINGS_FIELDS if field in values]
        assignments = ", ".join(f"{column} = %s" for column in columns)
        params = [values[column] for column in columns]
        with self.db, self.db.cursor() as cursor:
            cursor.execute(
                f"""
                UPDATE mailboxes
                   SET {assignments}
                 WHERE id = %s AND org_id = %s
                """,
                (*params, mailbox_id, self.org_id),
            )
            if cursor.rowcount != 1:
                raise fail(404, "Cette boîte de messagerie est introuvable.")

    def set_signature_photo(self, mailbox_id: int, file_id: str | None) -> None:
        """Pose (`file_id`) ou retire (`None`) la photo de signature d'une boîte.

        Une seule photo **active** par boîte expéditrice : la colonne porte la
        référence de l'original courant (ou `NULL`). L'identifiant Drive n'est
        **jamais** transmis par le client : il provient d'un dépôt fait par l'API.
        """
        if not self.is_visible(mailbox_id):
            raise fail(404, "Cette boîte de messagerie est introuvable.")
        with self.db, self.db.cursor() as cursor:
            cursor.execute(
                """
                UPDATE mailboxes
                   SET signature_photo_file_id = %s
                 WHERE id = %s AND org_id = %s
                """,
                (file_id, mailbox_id, self.org_id),
            )
            if cursor.rowcount != 1:
                raise fail(404, "Cette boîte de messagerie est introuvable.")

    def _lock_draft(self, mailbox_id: int, draft_id: str) -> None:
        with self.db.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s, hashtext(%s))",
                (mailbox_id, draft_id),
            )

    @asynccontextmanager
    async def serialize_draft(self, mailbox_id: int, draft_id: str | None):
        if draft_id is None:
            yield
            return
        try:
            await run_in_threadpool(self._lock_draft, mailbox_id, draft_id)
            yield
        finally:
            with CancelScope(shield=True):
                await run_in_threadpool(self.db.rollback)


def get_repository(
    user=Depends(get_current_user), db=Depends(get_db)
) -> MailRepository:
    org_id = user.get("org_id") if isinstance(user, Mapping) else getattr(user, "org_id", None)
    if org_id is None:
        raise fail(403, "Sélectionne une organisation pour accéder à sa messagerie.")
    # Lot 8 : le login courant borne les boîtes visibles (droits par adresse).
    user_id = user.get("id") if isinstance(user, Mapping) else getattr(user, "id", None)
    # Droits résolus de la session : ils portent l'accès par onglet (`mail.read`,
    # `mail.send`, `mail.manage`). Une session technique (dépôt sans droits) reste
    # bornée à l'organisation, sans filtrage par personne.
    permissions = user.get("permissions") if isinstance(user, Mapping) else None
    privileged = (
        bool(user.get("platform_admin") or user.get("impersonating"))
        if isinstance(user, Mapping)
        else False
    )
    repository = MailRepository(db, org_id, user_id, permissions, privileged)
    # Contrôle central : la messagerie exige au minimum le droit de lire.
    repository.require(access.MAIL_READ)
    return repository


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=5.0),
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        trust_env=False,
    )


def filename(value: str | None) -> str:
    name = (value or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(char for char in name if char.isprintable())[:255].strip()
    return name if name and name not in {".", ".."} else "piece-jointe"


def media_type(value: str | None) -> str:
    value = (value or "").split(";", 1)[0].strip().lower()
    return value if MIME_TYPE.fullmatch(value) else "application/octet-stream"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), b"-_", validate=True)


def photo_failure(exc: SignaturePhotoError) -> HTTPException:
    """Traduction d'un échec de lecture Drive en réponse HTTP française."""
    status, detail = {
        "unavailable": (
            503, "La bibliothèque de photos est momentanément indisponible."
        ),
        "notFound": (404, "Cette photo est introuvable dans le dossier autorisé."),
        "forbidden": (
            403,
            "Cette photo n’est pas accessible avec l’identité de lecture autorisée.",
        ),
        "unsupported": (422, "La photo doit être au format PNG ou JPEG."),
        "tooLarge": (413, "Cette photo dépasse la taille autorisée."),
        "invalid": (422, "La référence de photo est invalide."),
    }.get(exc.kind, (502, "La photo de signature n’a pas pu être lue."))
    return fail(status, detail)


def build_photo_store(http: httpx.AsyncClient) -> DrivePhotoStore | None:
    """Magasin Drive depuis la configuration d'exécution, ou `None` si absent."""
    return DrivePhotoStore.from_json(
        http,
        SIGNATURE_PHOTO_DRIVE_CREDENTIALS,
        folder_id=SIGNATURE_PHOTO_DRIVE_FOLDER_ID,
        max_bytes=SIGNATURE_PHOTO_MAX_BYTES,
    )


class MailContext:
    def __init__(self, repository: MailRepository, http: httpx.AsyncClient):
        self.repository = repository
        self.http = http
        # Droits résolus de la session (portés par le dépôt) : `None` pour un
        # dépôt technique (fixtures) — le contrôle d'accès est alors neutralisé.
        self._permissions = getattr(repository, "permissions", None)
        self._rows: dict[int, dict[str, Any]] | None = None
        self._clients: dict[int, JMAPClient] = {}
        self._folder_cache: dict[int, list[dict[str, Any]]] = {}
        self._fernet: Fernet | None = None
        self._attachment_key: bytes | None = None
        self._photo_store: DrivePhotoStore | None = None
        self._photo_ready = False

    def photo_store(self) -> DrivePhotoStore | None:
        """Magasin Drive de la photo de signature (construit une fois, ou `None`)."""
        if not self._photo_ready:
            self._photo_store = build_photo_store(self.http)
            self._photo_ready = True
        return self._photo_store

    def photo_eligible(self) -> bool:
        """La photo est-elle disponible pour **cette** session ?

        La fonctionnalité est **ouverte à toutes les organisations** (équipe
        Pierre **et** hôtels). Elle est disponible dès que l'identité de service
        Drive est configurée (dossier racine privé + compte de service) : sans
        elle, la fonctionnalité est **absente** et aucun réglage n'est exposé.
        """
        return self.photo_store() is not None

    async def org_folder(self) -> str:
        """Identifiant du dossier Drive de l'organisation **de la session**.

        Un dossier par organisation, retrouvé (ou créé) sous le dossier racine
        privé du Drive partagé. Le nom (`org-<id>`) est dérivé de l'organisation
        **de la session** — le client ne fournit **aucun** identifiant Drive.
        """
        store = self.photo_store()
        if store is None:
            raise fail(503, "La bibliothèque de photos est momentanément indisponible.")
        try:
            return await store.folder(f"org-{self.repository.org_id}")
        except SignaturePhotoError as exc:
            raise photo_failure(exc) from exc

    def require(self, permission: str) -> None:
        """Contrôle d'accès centralisé pour une action de messagerie (envoi, gestion)."""
        _require_mail_permission(self._permissions, permission)

    def revoked(self) -> bool:
        """Vrai si l'accès a été révoqué depuis l'ouverture (compte/flux déjà ouverts)."""
        checker = getattr(self.repository, "session_revoked", None)
        return bool(checker()) if checker else False

    def mailbox_visible(self, mailbox_id: int) -> bool:
        """La **boîte précise** est-elle encore accessible ?

        `revoked()` ne contrôle que l'état du compte et le droit de lire général :
        un **retrait de la boîte** pendant une session ouverte laisse le compte
        actif et le droit de lire intact. Un flux déjà ouvert doit donc revérifier
        l'accès à la boîte visée, pas seulement le droit de lire.
        """
        checker = getattr(self.repository, "is_visible", None)
        return bool(checker(mailbox_id)) if checker else True

    async def rows(self) -> dict[int, dict[str, Any]]:
        if self._rows is None:
            rows = await run_in_threadpool(self.repository.list)
            self._rows = {row["id"]: row for row in rows}
        return self._rows

    async def row(self, mailbox_id: int) -> dict[str, Any]:
        row = (await self.rows()).get(mailbox_id)
        if row is None:
            raise fail(404, "Cette boîte de messagerie est introuvable.")
        return row

    async def scoped_row(self, mailbox_id: int) -> dict[str, Any]:
        """Comme `row`, mais **revérifie la boîte précise** dans le périmètre du login.

        `list()` filtre déjà par rattachement, mais un **retrait de boîte en cours
        de session** (ou un dépôt technique non filtré) doit rester sans accès :
        la visibilité est donc revérifiée, comme pour les flux ouverts.
        """
        row = await self.row(mailbox_id)
        if not self.mailbox_visible(mailbox_id):
            raise fail(404, "Cette boîte de messagerie est introuvable.")
        return row

    def _load_key(self) -> None:
        if self._fernet is not None:
            return
        try:
            key = os.environ["MAIL_CREDENTIALS_KEY"].encode("ascii")
            fernet = Fernet(key)
            attachment_key = hmac.digest(
                base64.urlsafe_b64decode(key), b"workspace-mail-attachment-v1", "sha256"
            )
        except (KeyError, ValueError, UnicodeError, binascii.Error) as exc:
            raise fail(503, "La clé de chiffrement de la messagerie est indisponible.") from exc
        self._fernet = fernet
        self._attachment_key = attachment_key

    async def client(self, mailbox_id: int) -> JMAPClient:
        if mailbox_id not in self._clients:
            row = await self.row(mailbox_id)
            self._load_key()
            try:
                encrypted = row["credentials_encrypted"].encode("ascii")
                password = self._fernet.decrypt(encrypted).decode("utf-8")
            except (InvalidToken, UnicodeError) as exc:
                raise fail(503, "Les identifiants de cette boîte sont indisponibles.") from exc
            self._clients[mailbox_id] = JMAPClient(
                self.http,
                row["stalwart_principal"],
                password,
                os.getenv("JMAP_SESSION_URL", DEFAULT_SESSION_URL),
                os.getenv("JMAP_ENDPOINT_ORIGIN") or None,
            )
        return self._clients[mailbox_id]

    async def folders(self, mailbox_id: int) -> list[dict[str, Any]]:
        if mailbox_id not in self._folder_cache:
            self._folder_cache[mailbox_id] = await (await self.client(mailbox_id)).folders()
        return self._folder_cache[mailbox_id]

    def invalidate_folders(self, mailbox_id: int) -> None:
        """Oublie les dossiers d'une boîte après création/renommage/suppression."""
        self._folder_cache.pop(mailbox_id, None)

    def attachment_ref(
        self, mailbox_id: int, blob_id: str, name: str, mime: str, size: int
    ) -> str:
        """Référence signée d'une pièce jointe : scelle compte, nom, type et taille.

        La taille est scellée dans la référence (et donc non falsifiable) pour que
        la limite **totale** d'un message soit vérifiable à l'enregistrement, sans
        relire le fichier.
        """
        self._load_key()
        payload = json.dumps(
            [mailbox_id, blob_id, filename(name), media_type(mime), max(int(size), 0)],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        tag = hmac.digest(self._attachment_key, payload, hashlib.sha256)
        return f"{b64(payload)}.{b64(tag)}"

    def resolve_attachment(
        self, reference: str, selector: int | str
    ) -> tuple[int, str, str, str, int]:
        if JMAP_ID.fullmatch(reference):
            if selector == "all":
                raise fail(422, "Utilise l’identifiant fourni par la boîte unifiée.")
            # Identifiant JMAP brut : la taille n'est pas connue côté application.
            return selector, reference, "piece-jointe", "application/octet-stream", 0

        self._load_key()
        try:
            if len(reference) > 4096:
                raise ValueError
            encoded, tag = reference.split(".")
            payload = unb64(encoded)
            expected = hmac.digest(self._attachment_key, payload, hashlib.sha256)
            if not hmac.compare_digest(unb64(tag), expected):
                raise ValueError
            mailbox_id, blob_id, name, mime, size = json.loads(payload)
            if type(mailbox_id) is not int or not JMAP_ID.fullmatch(blob_id):
                raise ValueError
            if type(size) is not int or size < 0:
                raise ValueError
        except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
            raise fail(422, "L’identifiant de la pièce jointe est invalide.") from exc
        if selector != "all" and mailbox_id != selector:
            raise fail(404, "Cette pièce jointe est introuvable dans la boîte sélectionnée.")
        return mailbox_id, blob_id, name, mime, size


async def get_mail(repository: MailRepository = Depends(get_repository)):
    async with http_client() as http:
        yield MailContext(repository, http)


class StrictBody(BaseModel):
    class Config:
        extra = "forbid"


class Compose(StrictBody):
    mailbox_id: StrictInt | StrictStr | None = None
    to: list[StrictStr] = Field(default_factory=list)
    cc: list[StrictStr] = Field(default_factory=list)
    bcc: list[StrictStr] = Field(default_factory=list)
    subject: StrictStr = ""
    html_body: StrictStr = ""
    in_reply_to: StrictStr | None = None
    draft_id: StrictStr | None = None
    # Clé d'idempotence **stable par intention d'envoi** : deux envois portant la
    # même clé ne produisent qu'une seule remise (tél SOUMISSION). Le serveur en
    # dérive un `Message-ID` déterministe qui sert de trace durable.
    client_key: StrictStr | None = None
    attachment_ids: list[StrictStr] = Field(default_factory=list)
    # Sous-ensemble de `attachment_ids` à insérer dans le corps (`cid:`) plutôt
    # qu'en pièce jointe classique : images incorporées.
    inline_ids: list[StrictStr] = Field(default_factory=list)
    # Envoi retenu (T14) : soit un délai d'annulation (`undo_delay`, secondes) soit
    # une date de remise future (`send_at`, ISO 8601 **avec fuseau explicite**).
    # Les deux sont exclusifs ; aucun des deux ⇒ envoi immédiat (T13).
    undo_delay: StrictInt | None = None
    send_at: StrictStr | None = None


class ScheduledAction(StrictBody):
    mailbox_id: StrictInt | StrictStr | None = None
    action: StrictStr
    send_at: StrictStr | None = None


class MessagePatch(StrictBody):
    mailbox_id: StrictInt | StrictStr | None = None
    is_unread: StrictBool | None = None
    is_starred: StrictBool | None = None
    move_to_folder_id: StrictStr | None = None


class SettingsPatch(StrictBody):
    display_name: StrictStr | None = None
    signature_html: StrictStr | None = None
    color_tag: StrictStr | None = None


class ThreadTarget(StrictBody):
    mailbox_id: StrictInt
    thread_id: StrictStr


class MessageTarget(StrictBody):
    mailbox_id: StrictInt
    message_id: StrictStr


class ActionScope(StrictBody):
    """Périmètre « tous les résultats » : dossier et recherche, résolus côté serveur."""

    folder_id: StrictStr | None = None
    q: StrictStr = ""


class RestoreState(StrictBody):
    """État antérieur d'un message, tel que le renvoie une action (pour annuler)."""

    mailbox_id: StrictInt
    message_id: StrictStr
    is_unread: StrictBool
    is_starred: StrictBool
    mailbox_ids: list[StrictStr] = Field(default_factory=list)
    # Tous les mots-clés d'origine (étoile, lu, mise en attente, ignoré) : une
    # annulation rétablit aussi l'échéance ou le silence (T15).
    keywords: list[StrictStr] = Field(default_factory=list)


class MassAction(StrictBody):
    action: StrictStr
    mailbox_id: StrictInt | StrictStr | None = None
    threads: list[ThreadTarget] = Field(default_factory=list)
    messages: list[MessageTarget] = Field(default_factory=list)
    scope: ActionScope | None = None
    states: list[RestoreState] = Field(default_factory=list)
    mailbox_ids: list[StrictInt] | None = None
    label_id: StrictStr | None = None
    # Échéance de la mise en attente (`snooze`) : date ISO 8601 avec fuseau
    # explicite, dans le futur (T15).
    until: StrictStr | None = None


class LabelCreate(StrictBody):
    name: StrictStr
    parent_id: StrictStr | None = None


class LabelPatch(StrictBody):
    name: StrictStr | None = None
    parent_id: StrictStr | None = None
    move: StrictBool = False


class FilterCondition(StrictBody):
    field: StrictStr
    op: StrictStr = "contains"
    value: StrictStr = ""


class FilterAction(StrictBody):
    type: StrictStr
    value: StrictStr = ""


class FilterRule(StrictBody):
    id: StrictStr | None = None
    name: StrictStr
    enabled: StrictBool = True
    match: StrictStr = "all"
    conditions: list[FilterCondition] = Field(default_factory=list)
    actions: list[FilterAction] = Field(default_factory=list)


class FiltersPayload(StrictBody):
    rules: list[FilterRule] = Field(default_factory=list)


class FiltersPreview(StrictBody):
    rules: list[FilterRule] = Field(default_factory=list)
    sample: StrictInt = 20


class FiltersApply(StrictBody):
    limit: StrictInt = 200


class FilterBlock(StrictBody):
    id: StrictStr | None = None
    scope: StrictStr = "address"
    value: StrictStr


class FiltersBlocksPayload(StrictBody):
    blocks: list[FilterBlock] = Field(default_factory=list)


class VacationPatch(StrictBody):
    """Réglage du répondeur d'absence : activation, bornes et message.

    `is_enabled` est obligatoire (l'écran envoie toujours l'état complet) ; les
    bornes sont **optionnelles** et, si fournies, exigent un fuseau explicite.
    """

    is_enabled: StrictBool
    from_date: StrictStr | None = None
    to_date: StrictStr | None = None
    subject: StrictStr | None = None
    text_body: StrictStr | None = None
    html_body: StrictStr | None = None


def positive_integer(value: str, field: str, maximum: int) -> int:
    if (
        len(value) > len(str(maximum))
        or not re.fullmatch(r"[1-9][0-9]*", value)
        or int(value) > maximum
    ):
        raise fail(422, f"Le paramètre {field} doit être un entier positif valide.")
    return int(value)


def mailbox_selector(
    request: Request, supplied: str | int | None = None, *, unified: bool = True
) -> int | str:
    candidates = request.query_params.getlist("mailbox_id")
    candidates.extend(request.headers.getlist("x-mailbox-id"))
    candidates.extend(request.headers.getlist("mailbox_id"))
    if supplied is not None:
        candidates.append(str(supplied))
    if not candidates or len(set(candidates)) != 1:
        raise fail(422, "Indique une seule valeur cohérente pour mailbox_id.")
    value = candidates[0]
    if value == "all":
        if not unified:
            raise fail(422, "Sélectionne une boîte précise pour cette opération.")
        return value
    return positive_integer(value, "mailbox_id", MAX_MAILBOX_ID)


def jmap_id(value: str) -> str:
    if not JMAP_ID.fullmatch(value):
        raise fail(422, "L’identifiant de messagerie est invalide.")
    return value


async def parallel(*operations):
    results = await asyncio.gather(*operations, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return results


def label_color(name: str) -> str:
    """Couleur stable d'un libellé, déduite de son nom (Stalwart n'en persiste aucune)."""
    digest = hashlib.sha256(name.casefold().encode("utf-8")).digest()
    return LABEL_PALETTE[digest[0] % len(LABEL_PALETTE)]


def is_label(folder: Mapping[str, Any]) -> bool:
    """Un libellé est une boîte JMAP sans rôle standard (imbrication par `parentId`).

    `archive` porte un rôle JMAP standard (dossier Archive) : ce n'est pas un libellé.
    """
    role = folder.get("role")
    return role not in FOLDER_NAMES and role != "archive"


def folder_json(folder: dict[str, Any], public_id: str) -> dict[str, Any]:
    role = folder.get("role")
    item = {
        "id": public_id,
        "name": folder["name"],
        "role": role if role in FOLDER_NAMES else "custom",
        "unread_count": folder["unreadEmails"],
        "total_count": folder["totalEmails"],
    }
    if is_label(folder):
        # Un libellé se colore et s'imbrique ; un dossier standard, non.
        item["parent_id"] = folder.get("parentId")
        item["color"] = label_color(folder["name"])
    return item


def label_json(folder: dict[str, Any], mailbox_id: int | None = None) -> dict[str, Any]:
    """Vue d'un libellé ; en vue unifiée, identifiants préfixés par la boîte."""
    prefix = "" if mailbox_id is None else f"{mailbox_id}:"
    parent = folder.get("parentId")
    return {
        "id": f"{prefix}{folder['id']}",
        "name": folder["name"],
        "parent_id": f"{prefix}{parent}" if parent else None,
        "color": label_color(folder["name"]),
        "unread_count": folder.get("unreadEmails", 0),
        "total_count": folder.get("totalEmails", 0),
    }


def select_label(folders: list[dict[str, Any]], label_id: str) -> dict[str, Any]:
    folder = select_folder(folders, label_id)
    if folder is None or not is_label(folder):
        raise fail(404, "Ce libellé est introuvable.")
    return folder


def label_descendants(folders: list[dict[str, Any]], root_id: str) -> list[str]:
    """Libellés à supprimer avec `root_id` : lui-même et tous ses descendants.

    Renvoyés du plus profond au plus haut, pour satisfaire `Mailbox/set`, qui refuse
    de supprimer une boîte ayant encore des enfants.
    """
    children: dict[str | None, list[str]] = defaultdict(list)
    for folder in folders:
        if is_label(folder):
            children[folder.get("parentId")].append(folder["id"])
    ordered: list[str] = []
    stack = [(root_id, 0)]
    while stack:
        current, depth = stack.pop()
        ordered.append((current, depth))
        for child in children.get(current, ()):
            stack.append((child, depth + 1))
    ordered.sort(key=lambda item: item[1], reverse=True)
    return [label_id for label_id, _ in ordered]


def role_folder(folders: list[dict[str, Any]], role: str) -> dict[str, Any] | None:
    return next((folder for folder in folders if folder.get("role") == role), None)


def select_folder(
    folders: list[dict[str, Any]], folder_id: str
) -> dict[str, Any] | None:
    return next((folder for folder in folders if folder["id"] == folder_id), None)


def addresses(values: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    return [
        {"name": address.get("name") or "", "email": address["email"]}
        for address in values or []
    ]


def sender(message: dict[str, Any]) -> dict[str, str]:
    return next(iter(addresses(message.get("from"))), {"name": "", "email": ""})


def unread(message: dict[str, Any]) -> bool:
    return not (message.get("keywords") or {}).get("$seen", False)


def signature_photo_json(mail: MailContext, row: Mapping[str, Any]) -> dict[str, Any]:
    """Réglage « photo de signature » d'une boîte tel qu'exposé au client.

    `eligible` vaut **faux** quand l'identité de service Drive n'est pas
    configurée : le réglage est alors **absent** (aucune référence, aucune URL
    d'aperçu). La référence Drive n'est jamais exposée — seule une URL d'aperçu
    interne (`file_id` masqué) est renvoyée.
    """
    eligible = mail.photo_eligible()
    file_id = row.get("signature_photo_file_id") if eligible else None
    payload: dict[str, Any] = {"eligible": eligible, "file_id": file_id or None}
    if file_id:
        payload["preview_url"] = f"/api/mail/accounts/{row['id']}/signature-photo"
    return payload


@router.get("/accounts")
async def accounts(mail: MailContext = Depends(get_mail)):
    rows = await mail.rows()
    folder_lists = await parallel(*(mail.folders(mailbox_id) for mailbox_id in rows))
    result = []
    for row, folders in zip(rows.values(), folder_lists):
        inbox = role_folder(folders, "inbox")
        result.append({
            "id": row["id"],
            "address": row["address"],
            "display_name": row["display_name"],
            "color_tag": row["color_tag"],
            "unread_count": inbox["unreadEmails"] if inbox else 0,
            "signature_html": row["signature_html"],
            "signature_photo": signature_photo_json(mail, row),
            "is_default": row["is_default"],
        })
    return result


@router.get("/folders")
async def list_folders(request: Request, mail: MailContext = Depends(get_mail)):
    selector = mailbox_selector(request)
    if selector != "all":
        folders = await mail.folders(selector)
        by_role = {
            folder["role"]: folder_json(folder, folder["id"])
            for folder in folders
            if folder.get("role") in FOLDER_NAMES
        }
        custom = [
            folder_json(folder, folder["id"])
            for folder in folders
            if folder.get("role") not in FOLDER_NAMES
        ]
        return with_retention(ordered_folders(by_role, scheduled=True) + custom)

    rows = await mail.rows()
    folder_lists = await parallel(*(mail.folders(mailbox_id) for mailbox_id in rows))
    standard: dict[str, dict[str, Any]] = {}
    custom = []
    for mailbox_id, folders in zip(rows, folder_lists):
        for folder in folders:
            role = folder.get("role")
            if role in FOLDER_NAMES:
                item = standard.setdefault(role, {
                    "id": role,
                    "name": FOLDER_NAMES[role],
                    "role": role,
                    "unread_count": 0,
                    "total_count": 0,
                })
                item["unread_count"] += folder["unreadEmails"]
                item["total_count"] += folder["totalEmails"]
            else:
                custom.append(folder_json(folder, f"{mailbox_id}:{folder['id']}"))
    return with_retention(ordered_folders(standard) + custom)


def with_retention(folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annote les dossiers purgés (Corbeille, Indésirables) de leur rétention (T15).

    L'échéance est **indicative** : la purge est faite par Stalwart
    (`expungeTrashAfter`). On l'expose pour que l'écran ne promette pas plus que
    ce que le serveur tient.
    """
    for folder in folders:
        if folder.get("role") in RETENTION_ROLES:
            folder["retention_days"] = MAIL_RETENTION_DAYS
    return folders


def retention_folder_ids(folders: list[dict[str, Any]]) -> frozenset[str]:
    """Identifiants des dossiers soumis à la purge automatique."""
    return frozenset(
        folder["id"] for role in RETENTION_ROLES
        if (folder := role_folder(folders, role)) is not None
    )


def retention_expiry(
    message: dict[str, Any], folder_ids: frozenset[str]
) -> str | None:
    """Date de purge estimée d'un message, si un de ses dossiers purge.

    Calculée à partir de `receivedAt` : c'est l'affichage honnête de la politique
    réelle, pas une promesse de l'application (Stalwart décide).
    """
    if not folder_ids or not (set(message.get("mailboxIds") or {}) & folder_ids):
        return None
    received_at = message.get("receivedAt")
    if not received_at:
        return None
    moment = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    expires = moment + timedelta(days=MAIL_RETENTION_DAYS)
    return expires.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def ordered_folders(
    by_role: dict[str, dict[str, Any]], *, scheduled: bool = False
) -> list[dict[str, Any]]:
    """Navigation ordonnée : vues virtuelles (Suivis, Tous les messages) intercalées.

    `scheduled` n'apparaît qu'en vue mono-boîte : « Programmés » est propre à une
    adresse (une remise est passée pour un compte Stalwart précis), la vue unifiée
    ne peut pas l'agréger.
    """
    views = dict(VIRTUAL_FOLDERS)
    if scheduled:
        views.update(NAV_VIEWS)
    result = []
    for role in FOLDER_ORDER:
        if role in views:
            result.append({
                "id": role,
                "name": views[role],
                "role": role,
                "unread_count": None,
                "total_count": None,
            })
        elif role in by_role:
            result.append(by_role[role])
    return result


def labels_of(folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [folder for folder in folders if is_label(folder)]


@router.get("/labels")
async def list_labels(request: Request, mail: MailContext = Depends(get_mail)):
    """Libellés de la boîte (ou union des adresses en vue unifiée).

    Un libellé est une boîte JMAP sans rôle standard ; l'imbrication passe par
    `parent_id` et la couleur est déduite du nom (Stalwart n'en persiste aucune).
    """
    selector = mailbox_selector(request)
    if selector != "all":
        folders = await mail.folders(selector)
        return [label_json(folder) for folder in labels_of(folders)]

    rows = await mail.rows()
    folder_lists = await parallel(*(mail.folders(mailbox_id) for mailbox_id in rows))
    result = []
    for mailbox_id, folders in zip(rows, folder_lists):
        result.extend(label_json(folder, mailbox_id) for folder in labels_of(folders))
    return result


@router.post("/labels", status_code=201)
async def create_label(
    body: LabelCreate, request: Request, mail: MailContext = Depends(get_mail)
):
    # Gérer les libellés/réglages de la boîte exige `mail.manage`.
    mail.require(access.MAIL_MANAGE)
    selector = mailbox_selector(request, unified=False)
    name = body.name.strip()
    if not name:
        raise fail(422, "Le nom du libellé est obligatoire.")
    parent = jmap_id(body.parent_id) if body.parent_id else None
    folders = await mail.folders(selector)
    if parent is not None:
        select_label(folders, parent)
    if any(
        folder["name"].casefold() == name.casefold()
        and (folder.get("parentId") or None) == parent
        for folder in labels_of(folders)
    ):
        raise fail(409, "Un libellé de ce nom existe déjà à cet emplacement.")
    created = await (await mail.client(selector)).create_label(name, parent)
    mail.invalidate_folders(selector)
    return label_json({
        "id": created["id"], "name": name, "parentId": parent,
        "unreadEmails": 0, "totalEmails": 0,
    })


@router.patch("/labels/{label_id}", status_code=204)
async def update_label(
    label_id: str,
    body: LabelPatch,
    request: Request,
    mail: MailContext = Depends(get_mail),
):
    """Renomme ou (dé)imbrique un libellé sans toucher aux messages."""
    mail.require(access.MAIL_MANAGE)
    selector = mailbox_selector(request, unified=False)
    target = jmap_id(label_id)
    folders = await mail.folders(selector)
    select_label(folders, target)

    name = None
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise fail(422, "Le nom du libellé est obligatoire.")

    parent = None
    if body.move:
        parent = jmap_id(body.parent_id) if body.parent_id else None
        if parent is not None:
            select_label(folders, parent)
            if parent == target or parent in label_descendants(folders, target):
                raise fail(422, "Un libellé ne peut pas être placé sous lui-même.")

    await (await mail.client(selector)).update_label(
        target, name=name, parent_id=parent, move=body.move
    )
    mail.invalidate_folders(selector)


async def label_messages(
    client: JMAPClient, label_ids: list[str]
) -> list[str]:
    """Messages rattachés à au moins un de ces libellés (état figé à cet instant)."""
    conditions = [{"inMailbox": label_id} for label_id in label_ids]
    query_filter: dict[str, Any] = (
        conditions[0]
        if len(conditions) == 1
        else {"operator": "OR", "conditions": conditions}
    )
    ids: list[str] = []
    while True:
        result = await client.email_query(
            query_filter, None, len(ids), 200,
            calculate_total=False, collapse_threads=False,
        )
        batch = result["ids"]
        if not batch:
            break
        ids.extend(batch)
        if len(batch) < 200:
            break
    return ids


@router.delete("/labels/{label_id}")
async def delete_label(
    label_id: str, request: Request, mail: MailContext = Depends(get_mail)
):
    """Supprime un libellé et ses sous-libellés **en préservant les messages**.

    Les messages dont le libellé était le dernier point de rattachement sont
    d'abord replacés dans la Réception (ou l'Archive) ; Stalwart retire ensuite le
    libellé des messages qui subsistent ailleurs. Les boîtes sont détruites du plus
    profond au plus haut, car une boîte ayant encore des enfants est refusée.
    """
    mail.require(access.MAIL_MANAGE)
    selector = mailbox_selector(request, unified=False)
    client = await mail.client(selector)
    folders = await mail.folders(selector)
    target = jmap_id(label_id)
    select_label(folders, target)

    doomed = label_descendants(folders, target)
    doomed_set = set(doomed)
    messages = await client.emails(
        await label_messages(client, doomed), ["id", "mailboxIds"]
    )
    fallback = role_folder(folders, "inbox") or role_folder(folders, "archive")
    updates: dict[str, dict[str, Any]] = {}
    for message_id, message in messages.items():
        mailboxes = dict(message.get("mailboxIds") or {})
        if set(mailboxes) - doomed_set:
            continue  # le message survit ailleurs : rien à faire
        if fallback is None:
            raise fail(
                409,
                "Des messages n’appartiennent qu’à ce libellé et aucun dossier ne "
                "peut les accueillir.",
            )
        mailboxes[fallback["id"]] = True
        updates[message_id] = {"mailboxIds": mailboxes}
    if updates:
        outcome = await client.patch_emails(updates)
        if any(outcome.get(message_id) for message_id in updates):
            raise JMAPError("invalidProperties")

    destroyed = await client.destroy_mailboxes(doomed)
    failed = next((kind for kind in destroyed.values() if kind), None)
    if failed is not None:
        raise JMAPError(failed)
    mail.invalidate_folders(selector)
    return {"deleted": len(doomed), "preserved": len(updates)}


def folder_source(mailbox_id: int, folder_id: str) -> "ThreadSource":
    return ThreadSource(
        mailbox_id=mailbox_id,
        query_filter={"inMailbox": folder_id},
        matches=lambda message, fid=folder_id: bool(
            (message.get("mailboxIds") or {}).get(fid)
        ),
    )


def virtual_source(
    mailbox_id: int, folders: list[dict[str, Any]], view: str
) -> "ThreadSource":
    """Construit la source d'une vue virtuelle (`starred`, `all-mail`)."""
    if view == "starred":
        return ThreadSource(
            mailbox_id=mailbox_id,
            query_filter={"hasKeyword": "$flagged"},
            matches=lambda message: bool((message.get("keywords") or {}).get("$flagged")),
        )

    excluded = frozenset(
        folder["id"]
        for role in ("trash", "junk")
        if (folder := role_folder(folders, role)) is not None
    )
    conditions = [
        {"operator": "NOT", "conditions": [{"inMailbox": folder_id}]}
        for folder_id in sorted(excluded)
    ]
    if not conditions:
        query_filter: dict[str, Any] = {}
    elif len(conditions) == 1:
        query_filter = conditions[0]
    else:
        query_filter = {"operator": "AND", "conditions": conditions}
    return ThreadSource(
        mailbox_id=mailbox_id,
        query_filter=query_filter,
        matches=lambda message, ids=excluded: not any(
            (message.get("mailboxIds") or {}).get(folder_id) for folder_id in ids
        ),
    )


def build_source(
    mailbox_id: int, folders: list[dict[str, Any]], target: str
) -> "ThreadSource | None":
    """Source pour un rôle standard ou une vue virtuelle ; `None` si le rôle manque."""
    if target in VIRTUAL_FOLDERS:
        return virtual_source(mailbox_id, folders, target)
    folder = role_folder(folders, target)
    return None if folder is None else folder_source(mailbox_id, folder["id"])


async def thread_sources(
    mail: MailContext, selector: int | str, folder_id: str | None
) -> tuple[list["ThreadSource"], list[dict[str, Any]]]:
    """Sources de fils de la sélection, avec les boîtes momentanément indisponibles.

    En vue unifiée, l'échec de lecture des dossiers d'une adresse ne doit pas
    faire tomber toute la page : elle est signalée et les autres adresses
    alimentent la liste. Une sélection mono-boîte, elle, échoue franchement.
    """
    if selector != "all":
        folders = await mail.folders(selector)
        if folder_id in VIRTUAL_FOLDERS:
            return [virtual_source(selector, folders, folder_id)], []
        folder = select_folder(folders, folder_id) if folder_id else role_folder(folders, "inbox")
        if folder is None:
            raise fail(404, "Le dossier demandé est introuvable.")
        return [folder_source(selector, folder["id"])], []

    if folder_id and ":" in folder_id:
        account, local_id = folder_id.split(":", 1)
        mailbox_id = positive_integer(account, "folder_id", MAX_MAILBOX_ID)
        folders = await mail.folders(mailbox_id)
        local_id = jmap_id(local_id)
        if select_folder(folders, local_id) is None:
            raise fail(404, "Le dossier demandé est introuvable.")
        return [folder_source(mailbox_id, local_id)], []

    target = folder_id or "inbox"
    if target not in FOLDER_NAMES and target not in VIRTUAL_FOLDERS:
        raise fail(404, "Le dossier demandé est introuvable.")
    rows = await mail.rows()
    attempts = await asyncio.gather(*(
        mail.folders(mailbox_id) for mailbox_id in rows
    ), return_exceptions=True)
    sources = []
    unavailable: list[dict[str, Any]] = []
    for mailbox_id, attempt in zip(rows, attempts):
        if isinstance(attempt, BaseException):
            if not isinstance(attempt, JMAPError):
                raise attempt
            unavailable.append(unavailable_entry(mailbox_id, attempt.kind))
            continue
        source = build_source(mailbox_id, attempt, target)
        if source is not None:
            sources.append(source)
    return sources, unavailable


def parse_search(text: str) -> mail_search.Node:
    """Analyse la requête libre ; toute erreur du parseur devient un `422`."""
    try:
        return mail_search.parse(text)
    except SearchError as exc:
        raise fail(422, str(exc)) from exc


def search_resolver(folders: list[dict[str, Any]]):
    """Résout `in:`/`label:` vers l'identifiant JMAP dans une boîte donnée.

    Un opérateur `label:` porte sur les boîtes sans rôle, `in:` accepte un rôle
    standard (`inbox`, `sent`…), un dossier ou un libellé nommé. Une cible absente
    lève `UnknownTarget` : le routeur décide alors d'échouer (boîte unique) ou
    d'ignorer l'adresse (vue unifiée).
    """
    by_role: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for folder in folders:
        role = folder.get("role")
        if role in FOLDER_NAMES or role == "archive":
            by_role.setdefault(role, folder["id"])
        elif is_label(folder):
            by_name.setdefault(folder["name"].casefold(), folder["id"])

    def resolve(kind: str, name: str) -> str:
        key = name.casefold()
        folder_id = by_name.get(key)
        if kind == "in" and folder_id is None:
            role = IN_ROLES.get(key)
            folder_id = by_role.get(role) if role else None
        if folder_id is None:
            label = "dossier" if kind == "in" else "libellé"
            raise UnknownTarget(f"Le {label} « {name} » est introuvable.")
        return folder_id

    return resolve


async def source_search_filter(
    mail: MailContext, mailbox_id: int, node: mail_search.Node
) -> dict[str, Any] | None:
    """Filtre JMAP de la recherche pour une boîte ; `None` si la requête est vide."""
    query = mail_search.to_jmap(node, search_resolver(await mail.folders(mailbox_id)))
    return query or None


async def search_filters(
    mail: MailContext, sources: list["ThreadSource"], text: str
) -> tuple[list["ThreadSource"], list[dict[str, Any] | None], list[dict[str, Any]]]:
    """Filtre de recherche JMAP de chaque source, résolu dans sa propre boîte.

    Un libellé ou un dossier se nomme différemment d'une adresse à l'autre : le
    filtre est donc construit **par boîte**. Une cible (`in:`, `label:`) absente
    d'une boîte l'écarte (aucun résultat pour cette adresse) ; sur une boîte unique,
    elle fait échouer la recherche (`422`) pour que l'utilisateur sache que son
    critère ne vise rien. Renvoie `(sources retenues, filtres alignés, indisponibles)`.
    """
    if not text.strip():
        return sources, [None] * len(sources), []
    node = parse_search(text)
    attempts = await asyncio.gather(*(
        source_search_filter(mail, source.mailbox_id, node) for source in sources
    ), return_exceptions=True)
    if len(sources) == 1:
        attempt = attempts[0]
        if isinstance(attempt, UnknownTarget):
            raise fail(422, str(attempt))
        if isinstance(attempt, BaseException):
            raise attempt
        return sources, [attempt], []

    kept: list["ThreadSource"] = []
    filters: list[dict[str, Any] | None] = []
    dropped: list[dict[str, Any]] = []
    for source, attempt in zip(sources, attempts):
        if isinstance(attempt, UnknownTarget):
            continue  # cible absente de cette boîte : l'adresse ne renvoie rien
        if isinstance(attempt, JMAPError):
            dropped.append(unavailable_entry(source.mailbox_id, attempt.kind))
            continue
        if isinstance(attempt, BaseException):
            raise attempt
        kept.append(source)
        filters.append(attempt)
    return kept, filters, dropped


async def thread_candidates(
    mail: MailContext,
    source: "ThreadSource",
    search_filter: dict[str, Any] | None,
    position: int,
    count: int,
) -> tuple[int, list[tuple[int, dict[str, Any]]]]:
    client = await mail.client(source.mailbox_id)
    total = None
    query_state = None
    ids: list[str] = []
    while len(ids) < count:
        result = await client.email_query(
            source.query_filter,
            search_filter,
            position + len(ids),
            min(200, count - len(ids)),
            calculate_total=total is None,
        )
        if total is None:
            total = result["total"]
            query_state = result["queryState"]
        elif query_state != result["queryState"]:
            raise JMAPError("stateMismatch")

        batch = result["ids"]
        if not batch:
            break
        ids.extend(batch)
        if position + len(ids) >= total:
            break

    messages = await client.emails(ids, SUMMARY_PROPERTIES)
    if len(messages) != len(ids):
        raise JMAPError("stateMismatch")
    return total, [(source.mailbox_id, messages[message_id]) for message_id in ids]


@dataclass(frozen=True)
class ThreadSource:
    """Une source de fils : une boîte, un filtre JMAP et un test d'appartenance.

    Un dossier réel s'exprime par `{inMailbox: <dossier>}` et l'appartenance d'un
    message à ce dossier ; une vue virtuelle (`Suivis`, `Tous les messages`) par
    un filtre d'opérateurs et un prédicat sur le message.
    """

    mailbox_id: int
    query_filter: dict[str, Any]
    matches: Callable[[dict[str, Any]], bool]


def candidate_order(entry: tuple[int, dict[str, Any]]) -> tuple[float, int]:
    mailbox_id, message = entry
    received = datetime.fromisoformat(message["receivedAt"].replace("Z", "+00:00"))
    return -received.timestamp(), mailbox_id


async def summaries(
    mail: MailContext,
    source: "ThreadSource",
    heads: list[dict[str, Any]],
    *,
    unified: bool,
) -> dict[str, dict[str, Any]]:
    mailbox_id = source.mailbox_id
    client = await mail.client(mailbox_id)
    threads = await client.threads([head["threadId"] for head in heads])
    if len(threads) != len(heads):
        raise JMAPError("stateMismatch")
    members = await client.emails(
        [message_id for thread in threads.values() for message_id in thread["emailIds"]],
        ["id", "keywords", "hasAttachment", "mailboxIds"],
    )
    folders = await mail.folders(mailbox_id)
    folder_names = {
        folder["id"]: folder["name"]
        for folder in folders
        if folder.get("role") not in FOLDER_NAMES
    }
    retention_ids = retention_folder_ids(folders)

    result = {}
    for head in heads:
        thread_id = head["threadId"]
        message_ids = threads[thread_id]["emailIds"]
        if head["id"] not in message_ids or any(mid not in members for mid in message_ids):
            raise JMAPError("stateMismatch")
        messages = [members[message_id] for message_id in message_ids]
        in_folder = [message for message in messages if source.matches(message)]
        if not in_folder:
            raise JMAPError("stateMismatch")

        labels = set()
        for message in messages:
            labels.update(
                folder_names[key] for key in (message.get("mailboxIds") or {})
                if key in folder_names
            )
            labels.update(
                key for key in (message.get("keywords") or {})
                if not key.startswith("$")
            )
        deadlines = [
            moment for message in messages
            if (moment := snooze_deadline(message)) is not None
        ]
        result[thread_id] = {
            "thread_id": f"{mailbox_id}:{thread_id}" if unified else thread_id,
            "mailbox_id": mailbox_id,
            "subject": head.get("subject") or "",
            "snippet": head.get("preview") or "",
            "from": sender(head),
            "date": head["receivedAt"],
            "is_unread": any(unread(message) for message in in_folder),
            "is_starred": any(
                (message.get("keywords") or {}).get("$flagged", False)
                for message in in_folder
            ),
            "is_muted": any(
                (message.get("keywords") or {}).get(MUTED_KEYWORD, False)
                for message in messages
            ),
            "is_important": any(
                (message.get("keywords") or {}).get(IMPORTANT_KEYWORD, False)
                for message in messages
            ),
            "snoozed_until": (
                min(deadlines).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                if deadlines else None
            ),
            "expires_at": retention_expiry(head, retention_ids),
            "has_attachments": any(message.get("hasAttachment") for message in messages),
            "message_count": len(message_ids),
            "labels": sorted(labels, key=str.casefold),
        }
    return result


@router.get("/threads")
async def list_threads(
    request: Request,
    folder_id: str | None = None,
    q: str = "",
    page: str = "1",
    limit: str = "30",
    mail: MailContext = Depends(get_mail),
):
    selector = mailbox_selector(request)
    page_number = positive_integer(page, "page", MAX_JMAP_INT)
    page_size = positive_integer(limit, "limit", MAX_JMAP_INT)
    offset = (page_number - 1) * page_size
    if offset + page_size > MAX_JMAP_INT:
        raise fail(422, "La page demandée dépasse la plage de pagination.")

    sources, unavailable = await thread_sources(mail, selector, folder_id)
    if not sources:
        return {"total": 0, "items": [], "unavailable": unavailable}

    # La recherche porte sur la boîte entière (pas seulement la page affichée) :
    # le filtre est construit puis appliqué par `Email/query` à chaque source.
    sources, filters, dropped = await search_filters(mail, sources, q)
    unavailable.extend(dropped)
    if not sources:
        return {"total": 0, "items": [], "unavailable": unavailable}

    merge_accounts = len(sources) > 1
    position = 0 if merge_accounts else offset
    count = offset + page_size if merge_accounts else page_size

    # En vue unifiée, l'indisponibilité d'une adresse ne doit pas faire échouer
    # toute la page : on collecte les échecs pour les signaler précisément.
    attempts = await asyncio.gather(*(
        thread_candidates(mail, source, search_filter, position, count)
        for source, search_filter in zip(sources, filters)
    ), return_exceptions=True)

    batches = []
    for source, attempt in zip(sources, attempts):
        if isinstance(attempt, BaseException):
            if not isinstance(attempt, JMAPError):
                raise attempt
            unavailable.append(unavailable_entry(source.mailbox_id, attempt.kind))
        else:
            batches.append(attempt)
    if not merge_accounts and not batches:
        # Une boîte unique indisponible fait échouer la page (aucun repli possible).
        raise next(attempt for attempt in attempts if isinstance(attempt, BaseException))

    total = sum(batch_total for batch_total, _ in batches)
    if merge_accounts:
        merged = heapq.merge(*(entries for _, entries in batches), key=candidate_order)
        chosen = list(islice(merged, offset, offset + page_size))
    else:
        chosen = batches[0][1]

    by_account = defaultdict(list)
    for mailbox_id, head in chosen:
        by_account[mailbox_id].append(head)

    source_by_mailbox = {source.mailbox_id: source for source in sources}
    summaries_attempts = await asyncio.gather(*(
        summaries(mail, source_by_mailbox[mailbox_id], heads, unified=selector == "all")
        for mailbox_id, heads in by_account.items()
    ), return_exceptions=True)

    grouped: dict[int, dict[str, Any]] = {}
    for mailbox_id, attempt in zip(by_account, summaries_attempts):
        if isinstance(attempt, BaseException):
            if not isinstance(attempt, JMAPError):
                raise attempt
            if not any(entry["mailbox_id"] == mailbox_id for entry in unavailable):
                unavailable.append(unavailable_entry(mailbox_id, attempt.kind))
        else:
            grouped[mailbox_id] = attempt

    return {
        "total": total,
        "items": [
            grouped[mailbox_id][head["threadId"]]
            for mailbox_id, head in chosen
            if mailbox_id in grouped
        ],
        "unavailable": unavailable,
    }


def unavailable_entry(mailbox_id: int, kind: str) -> dict[str, Any]:
    return {
        "mailbox_id": mailbox_id,
        "kind": kind,
        "reason": jmap_error_status(kind)[1],
    }


def body_text(message: dict[str, Any], field: str) -> str:
    values = message.get("bodyValues") or {}
    return "\n".join(
        values.get(part.get("partId"), {}).get("value", "")
        for part in message.get(field) or []
    )


@router.get("/threads/{thread_id}")
async def get_thread(
    thread_id: str, request: Request, mail: MailContext = Depends(get_mail)
):
    selector = mailbox_selector(request)
    local_id = thread_id
    if ":" in thread_id:
        owner, local_id = thread_id.split(":", 1)
        mailbox_id = positive_integer(owner, "thread_id", MAX_MAILBOX_ID)
        if selector != "all" and selector != mailbox_id:
            raise fail(404, "Cette conversation est introuvable dans la boîte sélectionnée.")
    elif selector != "all":
        mailbox_id = selector
    else:
        raise fail(422, "Utilise l’identifiant de conversation fourni par la boîte unifiée.")

    local_id = jmap_id(local_id)
    client = await mail.client(mailbox_id)
    thread = (await client.threads([local_id])).get(local_id)
    if thread is None:
        raise fail(404, "Cette conversation est introuvable.")

    ids = thread["emailIds"]
    messages = await client.emails(ids, DETAIL_PROPERTIES, bodies=True)
    if not ids or len(messages) != len(ids):
        raise JMAPError("stateMismatch")

    items = []
    retention_ids = retention_folder_ids(await mail.folders(mailbox_id))
    for message_id in ids:
        message = messages[message_id]
        attachments = []
        for part in message.get("attachments") or []:
            if not part.get("blobId"):
                continue
            name = filename(part.get("name"))
            mime = media_type(part.get("type"))
            size = part.get("size") if isinstance(part.get("size"), int) else 0
            attachments.append({
                "blob_id": mail.attachment_ref(mailbox_id, part["blobId"], name, mime, size),
                "name": name,
                "type": mime,
                "size": size,
                # `cid` + `inline` permettent au client de résoudre les images
                # incorporées (`cid:`) du corps vers leur pièce jointe.
                "cid": part.get("cid") or None,
                "inline": part.get("disposition") == "inline",
            })
        items.append({
            "id": message_id,
            "from": sender(message),
            "to": addresses(message.get("to")),
            "cc": addresses(message.get("cc")),
            "reply_to": addresses(message.get("replyTo")),
            "date": message.get("sentAt") or message["receivedAt"],
            "html_body": body_text(message, "htmlBody"),
            "text_body": body_text(message, "textBody"),
            "is_unread": unread(message),
            "is_important": bool((message.get("keywords") or {}).get(IMPORTANT_KEYWORD)),
            "attachments": attachments,
            # Échéance de purge indicative pour un message en Corbeille/Indésirables.
            "expires_at": retention_expiry(message, retention_ids),
        })
    public_id = f"{mailbox_id}:{local_id}" if selector == "all" else local_id
    return {
        "thread_id": public_id,
        "subject": messages[ids[0]].get("subject") or "",
        "messages": items,
    }


def as_recipients(values: list[str], field: str) -> list[dict[str, str]]:
    recipients = []
    for value in values:
        try:
            address = Address(addr_spec=value.strip())
            if not address.username or not address.domain:
                raise ValueError
        except ValueError as exc:
            raise fail(422, f"Une adresse du champ {field} est invalide.") from exc
        recipients.append({"email": address.addr_spec})
    return recipients


def form_compose(form: FormData) -> tuple[dict[str, Any], list[UploadFile]]:
    payload: dict[str, Any] = {}
    files = []
    for field in form:
        values = form.getlist(field)
        if field in {"files", "file", "attachments"}:
            if any(not isinstance(value, UploadFile) for value in values):
                raise fail(422, "Une pièce jointe multipart est invalide.")
            files.extend(values)
            continue
        if any(not isinstance(value, str) for value in values):
            raise fail(422, f"Le champ {field} est invalide.")
        if field in ARRAY_FIELDS:
            if len(values) == 1 and values[0].lstrip().startswith("["):
                try:
                    values = json.loads(values[0])
                except ValueError as exc:
                    raise fail(422, f"Le champ {field} doit contenir une liste JSON valide.") from exc
            payload[field] = values
        elif len(values) != 1:
            raise fail(422, f"Le champ {field} doit être fourni une seule fois.")
        elif field in {"draft_id", "in_reply_to"} and values[0] in {"", "null"}:
            payload[field] = None
        else:
            payload[field] = values[0]
    return payload, files


def parse_compose(payload: Any) -> Compose:
    try:
        if not isinstance(payload, dict):
            raise ValueError
        return Compose(**payload)
    except (ValidationError, ValueError) as exc:
        raise fail(422, "Le contenu du message est invalide.") from exc


async def upload_file(
    client: JMAPClient, file: UploadFile
) -> tuple[dict[str, Any], str, str]:
    # Limite **par fichier** (miroir de `maxSizeUpload` de Stalwart) : refusée
    # franchement avant l'envoi au serveur. Un fichier vide reste accepté.
    if isinstance(file.size, int) and file.size > MAIL_MAX_ATTACHMENT_BYTES:
        raise fail(
            413,
            f"Cette pièce jointe dépasse {size_limit_label(MAIL_MAX_ATTACHMENT_BYTES)}.",
        )

    async def chunks():
        while chunk := await file.read(64 * 1024):
            yield chunk

    name = filename(file.filename)
    mime = media_type(file.content_type)
    result = await client.upload(chunks(), mime, file.size)
    return result, name, mime


def mime_part(blob_id: str, name: str, mime: str, *, cid: str | None = None) -> dict[str, str]:
    """Partie de message JMAP. `cid` non nul marque une image incorporée
    (`disposition: inline`), référencée par `cid:` dans le HTML du corps."""
    part = {
        "blobId": blob_id,
        "name": name,
        "type": mime,
        "disposition": "inline" if cid else "attachment",
    }
    if cid:
        part["cid"] = cid
    return part


def size_limit_label(limit: int) -> str:
    """« 50 Mo » pour une limite ronde en mégaoctets, sinon la valeur brute."""
    if limit and limit % 1_000_000 == 0:
        return f"{limit // 1_000_000} Mo"
    return f"{limit} octets"


async def prepare_message(
    client: JMAPClient,
    row: dict[str, Any],
    body: Compose,
    draft_folder: str,
    attachments: list[dict[str, str]],
    previous: dict[str, Any],
) -> dict[str, Any]:
    recipients = {field: as_recipients(getattr(body, field), field) for field in ("to", "cc", "bcc")}
    message = {
        "mailboxIds": {draft_folder: True},
        "keywords": {"$draft": True, "$seen": True},
        "from": [{"name": row["display_name"], "email": row["address"]}],
        "subject": body.subject,
        "htmlBody": [{"partId": "html", "type": "text/html"}],
        "bodyValues": {"html": {"value": body.html_body}},
        "attachments": attachments,
    }
    message.update({field: value for field, value in recipients.items() if value})
    if body.in_reply_to is not None:
        message_id = jmap_id(body.in_reply_to)
        parent = (await client.emails([message_id], ["id", "messageId", "references"])).get(message_id)
        if parent is None:
            raise fail(404, "Le message auquel tu réponds est introuvable.")
        parent_ids = parent.get("messageId") or []
        if not parent_ids:
            raise fail(422, "Le message d’origine ne contient pas d’identifiant de réponse.")
        message["inReplyTo"] = [parent_ids[0]]
        message["references"] = list(dict.fromkeys([*(parent.get("references") or []), parent_ids[0]]))
    return message


# Clé d'idempotence d'envoi : **stable par intention**, fournie par le client. On
# la restreint à un jeu sûr pour en dériver un `id-left` de `Message-ID` valide.
SEND_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

UNCERTAIN_DETAIL = (
    "L’envoi n’a pas pu être confirmé : il a peut-être été accepté. "
    "Vérifie les messages envoyés avant de réessayer."
)


def sending_message_id(client_key: str, address: str) -> str:
    """`Message-ID` déterministe d'une intention d'envoi : la **trace durable**.

    Une même clé produit toujours le même identifiant, posé sur le message créé.
    Un envoi rejoué le retrouve (voir `find_by_message_id`) au lieu de produire
    une seconde copie. Le domaine est celui de la boîte émettrice.
    """
    _, _, domain = address.partition("@")
    return f"{client_key}@{domain}"


def uncertain_response(message_id: str) -> JSONResponse:
    """État honnête d'un envoi dont l'issue n'est pas connue (relance possible)."""
    return JSONResponse(
        status_code=202,
        content={"message_id": message_id, "status": "uncertain", "detail": UNCERTAIN_DETAIL},
    )


def scheduled_time(value: str) -> str:
    """Date d'envoi future, **fuseau explicite requis**, normalisée en UTC ISO.

    Un fuseau naïf est refusé : « demain 9 h » n'a de sens qu'avec l'heure du
    voyageur. La date normalisée (`…Z`) part telle quelle dans `HOLDUNTIL`.
    """
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise fail(422, "La date d’envoi est invalide.") from exc
    if moment.tzinfo is None:
        raise fail(422, "Indique un fuseau horaire explicite pour la date d’envoi.")
    if moment <= datetime.now(timezone.utc):
        raise fail(422, "La date d’envoi doit être dans le futur.")
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def snooze_moment(until: str | None) -> datetime:
    """Échéance de réveil d'une mise en attente : **fuseau explicite**, dans le futur."""
    if not until:
        raise fail(422, "Indique une date de réveil pour la mise en attente.")
    try:
        moment = datetime.fromisoformat(until.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise fail(422, "La date de réveil est invalide.") from exc
    if moment.tzinfo is None:
        raise fail(422, "Indique un fuseau horaire explicite pour la date de réveil.")
    if moment <= datetime.now(timezone.utc):
        raise fail(422, "La date de réveil doit être dans le futur.")
    return moment


def snooze_until_keyword(moment: datetime) -> str:
    """Mot-clé d'échéance, en minuscules : Stalwart normalise les mots-clés ainsi,
    ce qui garantit que le correctif d'annulation vise exactement la clé stockée."""
    stamp = moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return f"{SNOOZE_UNTIL_PREFIX}{stamp.lower()}"


def snooze_keywords(message: dict[str, Any]) -> list[str]:
    """Clés d'échéance présentes sur un message (peut en contenir plusieurs)."""
    return [
        key for key in (message.get("keywords") or {})
        if key.lower().startswith(SNOOZE_UNTIL_PREFIX)
    ]


def snooze_deadline(message: dict[str, Any]) -> datetime | None:
    """Échéance portée par un message, ou `None` si absente/illisible."""
    for key in snooze_keywords(message):
        raw = key[len(SNOOZE_UNTIL_PREFIX):]
        try:
            moment = datetime.fromisoformat(raw.upper().replace("Z", "+00:00"))
        except ValueError:
            continue
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return None


def held_delivery(body: Compose) -> tuple[int | None, str | None]:
    """`(hold_for, hold_until)` d'un envoi retenu ; `(None, None)` si immédiat.

    `undo_delay` retient la remise quelques secondes (annulation au clavier) ;
    `send_at` programme une remise à une date future. Exclusifs l'un de l'autre.
    """
    if body.undo_delay is not None and body.send_at is not None:
        raise fail(422, "Choisis soit un délai d’annulation, soit un envoi programmé.")
    if body.undo_delay is not None:
        if body.undo_delay not in UNDO_DELAYS:
            raise fail(422, "Le délai d’annulation doit valoir 5, 10, 20 ou 30 secondes.")
        return body.undo_delay, None
    if body.send_at is not None:
        return None, scheduled_time(body.send_at)
    return None, None


def scheduled_response(
    message_id: str,
    submission: dict[str, Any] | None,
    *,
    hold_for: int | None,
    hold_until: str | None,
) -> dict[str, Any]:
    """État d'un envoi **retenu côté serveur** : remise différée et encore annulable."""
    submission = submission or {}
    return {
        "message_id": message_id,
        "status": "scheduled",
        "submission_id": submission.get("id"),
        "send_at": submission.get("sendAt") or hold_until,
        "can_cancel": (submission.get("undoStatus") or "pending") == "pending",
        "delay_seconds": hold_for if hold_until is None else None,
    }


async def reconcile_submission(
    client: JMAPClient,
    known: dict[str, Any],
    identity_id: str,
    sent_folder_id: str,
) -> dict[str, str] | JSONResponse:
    """Sort d'un envoi dont la trace existe déjà — sans jamais créer de doublon.

    Encore `$draft` ⇒ la soumission précédente n'a pas abouti : on la reprend sur
    **ce** message. Déjà rangé (plus `$draft`) ⇒ l'envoi est accepté. L'incertain
    est rendu tel quel, sans nouvelle soumission aveugle.
    """
    message_id = known["id"]
    if not (known.get("keywords") or {}).get("$draft"):
        return {"message_id": message_id, "status": "accepted"}
    try:
        await client.submit(message_id, identity_id, sent_folder_id)
    except JMAPError as exc:
        if exc.uncertain:
            return uncertain_response(message_id)
        raise
    return {"message_id": message_id, "status": "accepted"}


async def write_message(
    request: Request,
    mail: MailContext,
    body: Compose,
    files: list[UploadFile],
    *,
    send: bool,
) -> dict[str, Any] | JSONResponse:
    mailbox_id = mailbox_selector(request, body.mailbox_id, unified=False)
    if send and not (body.to or body.cc or body.bcc):
        raise fail(422, "Indique au moins un destinataire.")
    # Une clé d'idempotence est exigée pour envoyer : sans elle, deux réessais
    # d'une même intention pourraient produire deux remises.
    if send and not (body.client_key and SEND_KEY.fullmatch(body.client_key)):
        raise fail(422, "L’envoi est impossible : identifiant d’envoi manquant ou invalide.")
    if body.draft_id is not None:
        jmap_id(body.draft_id)
    if body.in_reply_to is not None:
        jmap_id(body.in_reply_to)
    for field in ("to", "cc", "bcc"):
        as_recipients(getattr(body, field), field)

    row = await mail.row(mailbox_id)
    client = await mail.client(mailbox_id)
    folders = await mail.folders(mailbox_id)
    drafts = role_folder(folders, "drafts")
    sent = role_folder(folders, "sent")
    if drafts is None or (send and sent is None):
        raise fail(502, "Stalwart doit fournir les dossiers Brouillons et Envoyés pour cette opération.")
    identity_id = await client.identity_id(row["address"]) if send else None
    # Envoi retenu (T14) : délai d'annulation ou date programmée. Un envoi immédiat
    # rend `(None, None)` — le chemin T13 reste inchangé.
    hold_for, hold_until = held_delivery(body) if send else (None, None)
    # Trace durable de l'intention d'envoi : le `Message-ID` posé sur le message.
    trace = sending_message_id(body.client_key, row["address"]) if send else None
    # Le verrou sérialise une même intention (double clic, double onglet) : deux
    # envois concurrents ne peuvent pas créer chacun leur message.
    lock_key = f"send:{trace}" if send else body.draft_id

    async with mail.repository.serialize_draft(mailbox_id, lock_key):
        # Avant toute nouvelle soumission, on réconcilie : un envoi déjà tracé ne
        # doit jamais produire une seconde copie.
        if send:
            known = await client.find_by_message_id(trace)
            if known is not None:
                return await reconcile_submission(client, known, identity_id, sent["id"])
        previous, state = await client.get_draft(body.draft_id) if body.draft_id else ({}, None)
        existing = {
            part["blobId"]: part for part in previous.get("attachments") or []
            if part.get("blobId")
        }
        inline = set(body.inline_ids)
        attachments = []
        total = 0
        for reference in body.attachment_ids:
            _, blob_id, name, mime, size = mail.resolve_attachment(reference, mailbox_id)
            if JMAP_ID.fullmatch(reference) and blob_id in existing:
                name = filename(existing[blob_id].get("name"))
                mime = media_type(existing[blob_id].get("type"))
                size = existing[blob_id].get("size") or size
            total += max(size, 0)
            # Image incorporée : même blob, rattaché au corps par son `cid`.
            cid = blob_id if reference in inline else None
            attachments.append(mime_part(blob_id, name, mime, cid=cid))
        for file in files:
            total += file.size or 0
        # Limite **totale** du message (transport) : refusée avant tout envoi.
        if total > MAIL_MAX_ATTACHMENTS_BYTES:
            raise fail(
                413,
                "Le total des pièces jointes dépasse "
                f"{size_limit_label(MAIL_MAX_ATTACHMENTS_BYTES)}.",
            )
        for file in files:
            uploaded, name, mime = await upload_file(client, file)
            attachments.append(mime_part(uploaded["blobId"], name, mime))

        message = await prepare_message(
            client, row, body, drafts["id"], attachments, previous
        )
        if send:
            # `messageId` est immuable : on pose l'en-tête à la création (RFC 8621
            # §4.6). C'est la trace qui rend la réconciliation possible.
            message["header:Message-ID:asMessageIds"] = [trace]
        new_id = await client.create_draft(message, if_in_state=state)

        submission = None
        if send:
            try:
                submission = await client.submit(
                    new_id,
                    identity_id,
                    sent["id"],
                    from_address=row["address"],
                    hold_for=hold_for,
                    hold_until=hold_until,
                )
            except JMAPError as exc:
                if exc.uncertain:
                    # Soumission non confirmée : on garde le message et sa trace,
                    # et on l'annonce honnêtement plutôt que de réessayer à l'aveugle.
                    return uncertain_response(new_id)
                await client.discard_draft(new_id)
                raise

        if body.draft_id is not None:
            await client.discard_draft(body.draft_id)

    if send:
        if hold_for is None and hold_until is None:
            return {"message_id": new_id, "status": "accepted"}
        return scheduled_response(
            new_id, submission, hold_for=hold_for, hold_until=hold_until
        )
    return {"draft_id": new_id, "status": "saved"}


async def compose_request(request: Request, mail: MailContext, *, send: bool):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "application/json":
        try:
            payload = await request.json()
        except ValueError as exc:
            raise fail(422, "Le corps JSON est invalide.") from exc
        return await write_message(request, mail, parse_compose(payload), [], send=send)

    if content_type == "multipart/form-data":
        async with request.form() as form:
            payload, files = form_compose(form)
            return await write_message(request, mail, parse_compose(payload), files, send=send)

    raise fail(415, "Utilise application/json ou multipart/form-data.")


@router.post("/send", status_code=201)
async def send_message(request: Request, mail: MailContext = Depends(get_mail)):
    # Envoyer exige `mail.send` : lire sa boîte ne suffit pas à écrire au nom
    # de l'adresse. Le contrôle porte sur la session, pas sur le nom du login.
    mail.require(access.MAIL_SEND)
    return await compose_request(request, mail, send=True)


@router.post("/drafts")
async def save_draft(request: Request, mail: MailContext = Depends(get_mail)):
    # Un brouillon est le premier pas d'un envoi : même droit que `/send`.
    mail.require(access.MAIL_SEND)
    return await compose_request(request, mail, send=False)


@router.get("/scheduled")
async def list_scheduled(request: Request, mail: MailContext = Depends(get_mail)):
    """Envois **retenus** de la boîte : programmés ou dans leur délai d'annulation (T14).

    Une seule adresse à la fois : une remise est propre à un compte Stalwart.
    """
    selector = mailbox_selector(request, unified=False)
    client = await mail.client(selector)
    submissions = await client.pending_submissions()
    if not submissions:
        return {"items": []}
    email_ids = [item["emailId"] for item in submissions if item.get("emailId")]
    messages = await client.emails(
        email_ids, ["id", "threadId", "subject", "to", "receivedAt"]
    )
    items = []
    for submission in submissions:
        message = messages.get(submission.get("emailId")) or {}
        items.append({
            "submission_id": submission["id"],
            "message_id": submission.get("emailId"),
            "thread_id": submission.get("threadId") or message.get("threadId"),
            "subject": message.get("subject") or "",
            "to": addresses(message.get("to")),
            "send_at": submission.get("sendAt"),
            "can_cancel": (submission.get("undoStatus") or "pending") == "pending",
        })
    items.sort(key=lambda item: item.get("send_at") or "")
    return {"items": items}


@router.post("/scheduled/{submission_id}")
async def act_on_scheduled(
    submission_id: str,
    body: ScheduledAction,
    request: Request,
    mail: MailContext = Depends(get_mail),
):
    """Annule ou replanifie un envoi retenu (T14).

    `cancel` annule la remise et **replace le message dans Brouillons** (il redevient
    modifiable) ; `reschedule` annule puis recrée la remise à la nouvelle date.
    L'annulation n'est offerte que tant que la remise est en attente : une fois
    partie, Stalwart répond `cannotUnsend` et l'écran l'annonce (**409**).
    """
    mail.require(access.MAIL_MANAGE)
    selector = mailbox_selector(request, body.mailbox_id, unified=False)
    client = await mail.client(selector)
    target = jmap_id(submission_id)
    submissions = {item["id"]: item for item in await client.pending_submissions()}
    submission = submissions.get(target)
    if submission is None:
        raise fail(404, "Cet envoi programmé est introuvable.")
    email_id = submission.get("emailId")
    if not isinstance(email_id, str):
        raise JMAPError("invalidResponse")

    if body.action == "cancel":
        await client.cancel_submission(target)
        drafts = role_folder(await mail.folders(selector), "drafts")
        if drafts is None:
            raise fail(502, "Stalwart doit fournir le dossier Brouillons pour cette opération.")
        await client.patch_email(
            email_id, {"mailboxIds": {drafts["id"]: True}, "keywords/$draft": True}
        )
        return {"message_id": email_id, "status": "canceled"}

    if body.action == "reschedule":
        if body.send_at is None:
            raise fail(422, "Indique la nouvelle date d’envoi.")
        hold_until = scheduled_time(body.send_at)
        row = await mail.row(selector)
        sent = role_folder(await mail.folders(selector), "sent")
        if sent is None:
            raise fail(502, "Stalwart doit fournir le dossier Envoyés pour cette opération.")
        await client.cancel_submission(target)
        created = await client.submit(
            email_id,
            await client.identity_id(row["address"]),
            sent["id"],
            from_address=row["address"],
            hold_until=hold_until,
        )
        return scheduled_response(email_id, created, hold_for=None, hold_until=hold_until)

    raise fail(422, "Action d’envoi programmé inconnue.")


@router.patch("/messages/{message_id}", status_code=204)
async def patch_message(
    message_id: str,
    body: MessagePatch,
    request: Request,
    mail: MailContext = Depends(get_mail),
):
    # État d'un message (lu, étoile, déplacement) : action de gestion.
    mail.require(access.MAIL_MANAGE)
    mailbox_id = mailbox_selector(request, body.mailbox_id, unified=False)
    client = await mail.client(mailbox_id)
    message_id = jmap_id(message_id)
    patch: dict[str, Any] = {}
    if body.is_unread is not None:
        patch["keywords/$seen"] = None if body.is_unread else True
    if body.is_starred is not None:
        patch["keywords/$flagged"] = True if body.is_starred else None
    if body.move_to_folder_id is not None:
        folder_id = jmap_id(body.move_to_folder_id)
        if select_folder(await mail.folders(mailbox_id), folder_id) is None:
            raise fail(404, "Le dossier de destination est introuvable.")
        patch["mailboxIds"] = {folder_id: True}
    if not patch:
        raise fail(422, "Indique au moins une modification du message.")
    await client.patch_email(message_id, patch)
    return Response(status_code=204)


@router.post("/messages/actions")
async def mass_actions(
    body: MassAction, request: Request, mail: MailContext = Depends(get_mail)
):
    """Commande métier unique derrière la barre d'actions, les menus et le fil.

    Trois façons de désigner les cibles, jamais mélangées à l'insu du serveur :
    une liste de conversations (`threads`), une liste de messages (`messages`),
    ou un périmètre de recherche (`scope`) que le serveur résout *au moment de
    la confirmation*. Chaque boîte est traitée séparément : un échec sur une
    adresse rend un bilan par adresse et laisse les autres aboutir.
    """
    mail.require(access.MAIL_MANAGE)
    action = body.action
    if action == "undo":
        return await restore_action(mail, body)
    if action not in MASS_ACTIONS:
        raise fail(422, "Action inconnue.")
    snooze_keyword = None
    if action == "snooze":
        # L'échéance est validée une seule fois, avant répartition par boîte.
        snooze_keyword = snooze_until_keyword(snooze_moment(body.until))

    plans, errors = await plan_action_targets(mail, request, body)
    if not plans and not errors:
        raise fail(422, "Aucune conversation ne correspond à cette sélection.")
    results, undo = await apply_mass_action(
        mail, action, plans, body.label_id, snooze_keyword
    )
    results.extend(errors)
    return {"action": action, "results": results, "undo": undo}


async def plan_action_targets(
    mail: MailContext, request: Request, body: MassAction
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Répartit la sélection par boîte ; renvoie aussi les adresses déjà en échec.

    Le périmètre « tous les résultats » est *résolu côté serveur au moment de la
    confirmation* : la recherche est figée en un ensemble de messages. Une adresse
    injoignable devient un bilan d'erreur, sans empêcher les autres d'aboutir.
    """
    allowed = None if body.mailbox_ids is None else set(body.mailbox_ids)

    def wanted(mailbox_id: int) -> bool:
        return allowed is None or mailbox_id in allowed

    if body.scope is not None:
        selector = mailbox_selector(request, body.mailbox_id)
        sources, unavailable = await thread_sources(mail, selector, body.scope.folder_id)
        sources, filters, dropped = await search_filters(mail, sources, body.scope.q)
        unavailable.extend(dropped)
        plans = {
            source.mailbox_id: {"source": source, "search_filter": search_filter}
            for source, search_filter in zip(sources, filters)
            if wanted(source.mailbox_id)
        }
        errors = [
            mailbox_error(entry["mailbox_id"], JMAPError(entry["kind"]), 0)
            for entry in unavailable
            if wanted(entry["mailbox_id"])
        ]
        return plans, errors

    plans: dict[int, dict[str, Any]] = {}
    for target in body.threads:
        if wanted(target.mailbox_id):
            plan = plans.setdefault(target.mailbox_id, {"threads": [], "messages": []})
            plan["threads"].append(target.thread_id)
    for target in body.messages:
        if wanted(target.mailbox_id):
            plan = plans.setdefault(target.mailbox_id, {"threads": [], "messages": []})
            plan["messages"].append(jmap_id(target.message_id))
    return plans, []


def local_thread_id(mailbox_id: int, thread_id: str) -> str:
    """Réduit un identifiant public `boîte:fil` à l'identifiant JMAP local."""
    if ":" in thread_id:
        owner, local_id = thread_id.split(":", 1)
        if owner != str(mailbox_id):
            raise fail(404, "Cette conversation est introuvable dans la boîte sélectionnée.")
        return jmap_id(local_id)
    return jmap_id(thread_id)


async def matching_messages(
    mail: MailContext, source: "ThreadSource", search_filter: dict[str, Any] | None
) -> list[str]:
    """Identifiants de tous les messages du périmètre, stabilisés à cet instant."""
    client = await mail.client(source.mailbox_id)
    ids: list[str] = []
    while True:
        result = await client.email_query(
            source.query_filter,
            search_filter,
            len(ids),
            200,
            calculate_total=False,
            collapse_threads=False,
        )
        batch = result["ids"]
        if not batch:
            break
        ids.extend(batch)
        if len(batch) < 200:
            break
    return ids


@dataclass(frozen=True)
class FolderRoles:
    """Identifiants JMAP des dossiers standard qui portent les actions."""

    inbox: str | None
    archive: str | None
    trash: str | None
    junk: str | None
    snoozed: str | None

    @classmethod
    def from_folders(cls, folders: list[dict[str, Any]]) -> "FolderRoles":
        def find(role: str) -> str | None:
            folder = role_folder(folders, role)
            return folder["id"] if folder else None

        return cls(
            find("inbox"), find("archive"), find("trash"), find("junk"),
            find(SNOOZE_ROLE),
        )


async def ensure_snoozed_folder(mail: MailContext, mailbox_id: int) -> str:
    """Identifiant du dossier « En attente », créé au premier usage.

    Stalwart ne fournit pas ce dossier : on le crée à la demande avec le rôle
    `snoozed`, pour que la vue soit un vrai dossier JMAP et non un simple filtre.
    """
    folder = role_folder(await mail.folders(mailbox_id), SNOOZE_ROLE)
    if folder is not None:
        return folder["id"]
    client = await mail.client(mailbox_id)
    created = await client.create_role_mailbox(SNOOZE_ROLE, FOLDER_NAMES[SNOOZE_ROLE])
    mail.invalidate_folders(mailbox_id)
    return created["id"]


def action_patch(
    action: str,
    message: dict[str, Any],
    roles: FolderRoles,
    label_id: str | None = None,
    snooze_keyword: str | None = None,
) -> dict[str, Any] | None:
    """Correctif JMAP de l'action sur un message ; `None` si l'état est déjà bon.

    `mailboxIds` est remplacé en bloc pour les déplacements, et modifié sur place
    pour l'archivage (retirer la réception sans perdre les autres libellés).
    `snooze_keyword` porte l'échéance (`$snoozed-until:<iso>`), calculée une seule
    fois pour toute la sélection.
    """
    mailboxes = dict(message.get("mailboxIds") or {})
    keywords = message.get("keywords") or {}
    if action == "label":
        if label_id in mailboxes:
            return None
        mailboxes[label_id] = True
        return {"mailboxIds": mailboxes}
    if action == "unlabel":
        if label_id not in mailboxes:
            return None
        mailboxes.pop(label_id)
        if not mailboxes:
            # Un message doit appartenir à au moins une boîte : on le conserve
            # dans son dernier libellé plutôt que de le laisser orphelin.
            return None
        return {"mailboxIds": mailboxes}
    if action == "read":
        return {"keywords/$seen": True}
    if action == "unread":
        return {"keywords/$seen": None}
    if action == "star":
        return {"keywords/$flagged": True}
    if action == "unstar":
        return {"keywords/$flagged": None}
    if action == "important":
        return {f"keywords/{IMPORTANT_KEYWORD}": True}
    if action == "unimportant":
        return {f"keywords/{IMPORTANT_KEYWORD}": None}
    if action == "archive":
        if not roles.inbox or roles.inbox not in mailboxes:
            return None
        mailboxes.pop(roles.inbox)
        if not mailboxes:
            if not roles.archive:
                return None
            mailboxes = {roles.archive: True}
        return {"mailboxIds": mailboxes}
    if action == "inbox":
        # « Retour en réception » : la réception s'ajoute aux libellés existants.
        if not roles.inbox:
            raise JMAPError("notFound")
        if roles.inbox in mailboxes:
            return None
        mailboxes[roles.inbox] = True
        return {"mailboxIds": mailboxes}
    if action == "snooze":
        # Mise en attente (T15) : le fil quitte la réception et rejoint le dossier
        # « En attente », marqué de son échéance. Les libellés sont conservés.
        if not roles.snoozed:
            raise JMAPError("notFound")
        if not snooze_keyword:
            raise JMAPError("invalidArguments")
        patch: dict[str, Any] = {
            f"keywords/{SNOOZE_KEYWORD}": True,
            f"keywords/{snooze_keyword}": True,
        }
        if roles.inbox and roles.inbox in mailboxes:
            mailboxes.pop(roles.inbox)
        mailboxes[roles.snoozed] = True
        patch["mailboxIds"] = mailboxes
        return patch
    if action == "unsnooze":
        # Réactivation (T15) : on retire l'échéance et on remet le fil en réception.
        pending = snooze_keywords(message)
        in_snoozed = bool(roles.snoozed and roles.snoozed in mailboxes)
        if not pending and not in_snoozed:
            return None
        patch = {f"keywords/{key}": None for key in pending}
        patch[f"keywords/{SNOOZE_KEYWORD}"] = None
        if in_snoozed and roles.inbox:
            mailboxes.pop(roles.snoozed)
            mailboxes[roles.inbox] = True
            patch["mailboxIds"] = mailboxes
        return patch
    if action == "mute":
        # Ignorer (T15) : le fil est archivé et marqué ; une réponse ultérieure y
        # sera rattachée par déduction serveur (voir `reconcile_muted`).
        if keywords.get(MUTED_KEYWORD):
            return None
        patch = {f"keywords/{MUTED_KEYWORD}": True}
        if roles.inbox and roles.inbox in mailboxes:
            mailboxes.pop(roles.inbox)
            if not mailboxes:
                # Nulle part où archiver : on garde la réception plutôt que de
                # laisser un message orphelin ; le fil reste marqué ignoré.
                mailboxes = {roles.archive: True} if roles.archive else {roles.inbox: True}
            patch["mailboxIds"] = mailboxes
        return patch
    if action == "unmute":
        if not keywords.get(MUTED_KEYWORD):
            return None
        return {f"keywords/{MUTED_KEYWORD}": None}
    destination = {
        "restore": roles.inbox,
        "unspam": roles.inbox,
        "trash": roles.trash,
        "spam": roles.junk,
    }.get(action)
    if destination is None:
        raise fail(422, "Action inconnue.")
    if set(mailboxes) == {destination}:
        return None
    return {"mailboxIds": {destination: True}}


def previous_state(mailbox_id: int, message: dict[str, Any]) -> dict[str, Any]:
    """État public d'un message, suffisant pour le rétablir à l'identique.

    `keywords` porte **tous** les mots-clés (étoile, lu, mise en attente, ignoré)
    pour qu'une annulation rétablisse aussi l'échéance ou le silence d'origine.
    """
    keywords = message.get("keywords") or {}
    return {
        "mailbox_id": mailbox_id,
        "message_id": message["id"],
        "is_unread": not keywords.get("$seen", False),
        "is_starred": bool(keywords.get("$flagged", False)),
        "mailbox_ids": sorted(message.get("mailboxIds") or {}),
        "keywords": sorted(keywords),
    }


async def apply_mass_action(
    mail: MailContext,
    action: str,
    plans: dict[int, dict[str, Any]],
    label_id: str | None = None,
    snooze_keyword: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Exécute l'action sur chaque boîte ; bilan par adresse et état pour annuler."""
    attempts = await asyncio.gather(
        *(
            _mailbox_worker(mail, action, mailbox_id, plan, label_id, snooze_keyword)
            for mailbox_id, plan in plans.items()
        ),
        return_exceptions=True,
    )
    results: list[dict[str, Any]] = []
    undo: list[dict[str, Any]] = []
    for (mailbox_id, plan), attempt in zip(plans.items(), attempts):
        if isinstance(attempt, BaseException):
            if not isinstance(attempt, JMAPError):
                raise attempt
            results.append(mailbox_error(mailbox_id, attempt, len(plan.get("threads") or []) + len(plan.get("messages") or [])))
            continue
        count, failed, states = attempt
        results.append(mailbox_outcome(mailbox_id, count, failed))
        undo.extend(states)
    return results, undo


async def _mailbox_worker(
    mail: MailContext,
    action: str,
    mailbox_id: int,
    plan: dict[str, Any],
    label_id: str | None = None,
    snooze_keyword: str | None = None,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Résout puis applique l'action sur une seule boîte (isolée des autres)."""
    client = await mail.client(mailbox_id)
    ids = {message_id for message_id in plan.get("messages") or []}
    for thread_id in plan.get("threads") or []:
        local_id = local_thread_id(mailbox_id, thread_id)
        thread = (await client.threads([local_id])).get(local_id)
        if thread is None:
            raise JMAPError("notFound")
        ids.update(thread["emailIds"])
    source = plan.get("source")
    if source is not None:
        ids.update(await matching_messages(mail, source, plan.get("search_filter")))
    if not ids:
        return 0, 0, []

    ordered = sorted(ids)
    if action == "delete":
        outcome = await client.destroy_emails(ordered)
        failed = sum(1 for error in outcome.values() if error)
        return len(ordered) - failed, failed, []

    label = None
    if action in {"label", "unlabel"}:
        label = jmap_id(label_id or "")
        folders = await mail.folders(mailbox_id)
        # Le libellé est propre à chaque adresse : absent ici, c'est un échec par boîte.
        if not any(folder["id"] == label and is_label(folder) for folder in folders):
            raise JMAPError("notFound")
    if action == "snooze":
        # Le dossier « En attente » est créé au premier usage (rôle `snoozed`).
        await ensure_snoozed_folder(mail, mailbox_id)

    roles = FolderRoles.from_folders(await mail.folders(mailbox_id))
    messages = await client.emails(ordered, ["id", "keywords", "mailboxIds"])
    updates: dict[str, dict[str, Any]] = {}
    states: list[dict[str, Any]] = []
    for message_id in ordered:
        message = messages.get(message_id)
        if message is None:
            continue
        try:
            patch = action_patch(action, message, roles, label, snooze_keyword)
        except JMAPError:
            continue
        if patch is None:
            continue
        updates[message_id] = patch
        states.append(previous_state(mailbox_id, message))
    if not updates:
        return 0, 0, []

    outcome = await client.patch_emails(updates)
    failed = sum(1 for error in outcome.values() if error)
    applied = [state for state in states if outcome.get(state["message_id"]) is None]
    return len(applied), failed, applied


def mailbox_outcome(mailbox_id: int, count: int, failed: int) -> dict[str, Any]:
    return {
        "mailbox_id": mailbox_id,
        "status": "partial" if failed else "ok",
        "count": count,
        "failed": failed,
    }


def mailbox_error(mailbox_id: int, error: JMAPError, failed: int) -> dict[str, Any]:
    _, reason = jmap_error_status(error.kind)
    return {
        "mailbox_id": mailbox_id,
        "status": "error",
        "kind": error.kind,
        "reason": reason,
        "count": 0,
        "failed": failed,
    }


async def restore_action(mail: MailContext, body: MassAction) -> dict[str, Any]:
    """Rétablit l'état antérieur de chaque message (annulation d'une action)."""
    allowed = None if body.mailbox_ids is None else set(body.mailbox_ids)
    grouped: dict[int, list[RestoreState]] = defaultdict(list)
    for state in body.states:
        if allowed is None or state.mailbox_id in allowed:
            grouped[state.mailbox_id].append(state)
    if not grouped:
        raise fail(422, "Indique au moins un état à rétablir.")

    attempts = await asyncio.gather(
        *(_restore_in_mailbox(mail, mailbox_id, states) for mailbox_id, states in grouped.items()),
        return_exceptions=True,
    )
    results: list[dict[str, Any]] = []
    for (mailbox_id, states), attempt in zip(grouped.items(), attempts):
        if isinstance(attempt, BaseException):
            if not isinstance(attempt, JMAPError):
                raise attempt
            results.append(mailbox_error(mailbox_id, attempt, len(states)))
            continue
        count, failed = attempt
        results.append(mailbox_outcome(mailbox_id, count, failed))
    return {"action": "undo", "results": results, "undo": []}


async def _restore_in_mailbox(
    mail: MailContext, mailbox_id: int, states: list[RestoreState]
) -> tuple[int, int]:
    """Rétablit chaque message dans son état d'origine (dossiers et mots-clés).

    Les mots-clés sont réconciliés en comparant l'état courant à l'état d'origine
    (`state.keywords`) : ceux ajoutés par l'action (`$snoozed`, `$muted`…) sont
    retirés, ceux perdus sont remis. L'annulation d'une mise en attente ou d'un
    silence est ainsi exacte, sans laisser d'échéance fantôme.
    """
    client = await mail.client(mailbox_id)
    wanted = [state for state in states if state.mailbox_ids]
    if not wanted:
        return 0, 0
    ids = [jmap_id(state.message_id) for state in wanted]
    current = await client.emails(ids, ["id", "keywords"])
    updates: dict[str, dict[str, Any]] = {}
    for state in wanted:
        message_id = jmap_id(state.message_id)
        message = current.get(message_id)
        if message is None:
            continue
        now = set((message.get("keywords") or {}).keys())
        previous = set(state.keywords)
        patch: dict[str, Any] = {
            "keywords/$seen": None if state.is_unread else True,
            "keywords/$flagged": True if state.is_starred else None,
            "mailboxIds": {jmap_id(folder_id): True for folder_id in state.mailbox_ids},
        }
        for keyword in now - previous:
            patch[f"keywords/{keyword}"] = None
        for keyword in previous - now:
            patch[f"keywords/{keyword}"] = True
        updates[message_id] = patch
    if not updates:
        return 0, 0
    outcome = await client.patch_emails(updates)
    failed = sum(1 for error in outcome.values() if error)
    return len(updates) - failed, failed


# --- Mise en attente et silence : tâche de fond (T15) ------------------------

async def keyword_message_ids(client: JMAPClient, keyword: str) -> list[str]:
    """Identifiants de tous les messages portant un mot-clé (paginé)."""
    ids: list[str] = []
    while True:
        result = await client.email_query(
            {"hasKeyword": keyword}, None, len(ids), 200,
            calculate_total=False, collapse_threads=False,
        )
        batch = result["ids"]
        if not batch:
            break
        ids.extend(batch)
        if len(batch) < 200:
            break
    return ids


async def wake_snoozed(mail: MailContext) -> int:
    """Réveille les fils « En attente » dont l'échéance est passée (T15).

    Un fil à échéance **revient en réception** : on le sort du dossier « En
    attente », on repose la réception et on efface les mots-clés d'échéance. Un fil
    **déplacé manuellement** (plus dans « En attente ») n'est jamais ramené de
    force : on se contente d'effacer l'échéance caduque. Navigateur fermé : c'est
    le serveur qui réveille, jamais le client.
    """
    now = datetime.now(timezone.utc)
    woken = 0
    for mailbox_id in list(await mail.rows()):
        client = await mail.client(mailbox_id)
        ids = await keyword_message_ids(client, SNOOZE_KEYWORD)
        if not ids:
            continue
        messages = await client.emails(ids, ["id", "keywords", "mailboxIds"])
        folders = await mail.folders(mailbox_id)
        inbox = role_folder(folders, "inbox")
        snoozed = role_folder(folders, SNOOZE_ROLE)
        updates: dict[str, dict[str, Any]] = {}
        for message_id, message in messages.items():
            deadline = snooze_deadline(message)
            if deadline is None or deadline > now:
                continue
            patch: dict[str, Any] = {f"keywords/{SNOOZE_KEYWORD}": None}
            for key in snooze_keywords(message):
                patch[f"keywords/{key}"] = None
            mailboxes = dict(message.get("mailboxIds") or {})
            if snoozed and snoozed["id"] in mailboxes and inbox:
                mailboxes.pop(snoozed["id"])
                mailboxes[inbox["id"]] = True
                patch["mailboxIds"] = mailboxes
            updates[message_id] = patch
        if not updates:
            continue
        outcome = await client.patch_emails(updates)
        woken += sum(1 for error in outcome.values() if error is None)
    return woken


async def reconcile_muted(mail: MailContext) -> int:
    """Rattache une nouvelle réponse à un fil ignoré (T15), par déduction serveur.

    Aucune règle Sieve : à chaque cycle, un message arrivé dans un fil marqué
    `$muted` reçoit le mot-clé et quitte la réception — le fil reste silencieux au
    fil de l'eau, comme le ferait une règle de classement.
    """
    kept = 0
    for mailbox_id in list(await mail.rows()):
        client = await mail.client(mailbox_id)
        ids = await keyword_message_ids(client, MUTED_KEYWORD)
        if not ids:
            continue
        muted = await client.emails(ids, ["id", "threadId"])
        thread_ids = sorted({m["threadId"] for m in muted.values() if m.get("threadId")})
        if not thread_ids:
            continue
        threads = await client.threads(thread_ids)
        members = await client.emails(
            [mid for thread in threads.values() for mid in thread["emailIds"]],
            ["id", "keywords", "mailboxIds"],
        )
        folders = await mail.folders(mailbox_id)
        inbox = role_folder(folders, "inbox")
        archive = role_folder(folders, "archive")
        updates: dict[str, dict[str, Any]] = {}
        for message_id, message in members.items():
            if (message.get("keywords") or {}).get(MUTED_KEYWORD):
                continue
            patch: dict[str, Any] = {f"keywords/{MUTED_KEYWORD}": True}
            mailboxes = dict(message.get("mailboxIds") or {})
            if inbox and inbox["id"] in mailboxes:
                mailboxes.pop(inbox["id"])
                if not mailboxes:
                    mailboxes = (
                        {archive["id"]: True} if archive else {inbox["id"]: True}
                    )
                patch["mailboxIds"] = mailboxes
            updates[message_id] = patch
        if not updates:
            continue
        outcome = await client.patch_emails(updates)
        kept += sum(1 for error in outcome.values() if error is None)
    return kept


class WakeRepository:
    """Dépôt minimal de la tâche de fond : **toutes** les boîtes, toutes orgs."""

    def list(self) -> list[dict[str, Any]]:
        conn = get_connection()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT id, address, display_name, color_tag, signature_html,
                           stalwart_principal, credentials_encrypted, is_default
                      FROM mailboxes
                     ORDER BY id
                    """
                )
                return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()


def _acquire_wakeup_lock(conn) -> bool:
    with conn.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (SNOOZE_LOCK_KEY,))
        return bool(cursor.fetchone()[0])


def _release_wakeup_lock(conn) -> None:
    with conn.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", (SNOOZE_LOCK_KEY,))


async def run_wakeup_cycle() -> None:
    """Un cycle de réveil, protégé par un verrou consultatif PostgreSQL.

    Le verrou est pris sur une connexion dédiée et libéré en fin de cycle : si un
    autre worker le détient, ce cycle est simplement passé (pas de réveil double).
    """
    conn = await run_in_threadpool(get_connection)
    try:
        if not await run_in_threadpool(_acquire_wakeup_lock, conn):
            return
        try:
            async with http_client() as http:
                mail = MailContext(WakeRepository(), http)
                await wake_snoozed(mail)
                await reconcile_muted(mail)
        finally:
            await run_in_threadpool(_release_wakeup_lock, conn)
    finally:
        await run_in_threadpool(conn.close)


async def snooze_wakeup_loop() -> None:
    """Tâche de fond : réveille les fils « En attente » à leur échéance (T15).

    Tourne tant que vit l'application ; au redémarrage elle reprend d'elle-même,
    car les échéances sont **persistées** dans les mots-clés des messages. Un cycle
    en échec est journalisé sans interrompre la boucle. On observe d'abord le
    délai, pour ne pas toucher au serveur de messagerie dès le démarrage.
    """
    while True:
        await asyncio.sleep(max(MAIL_SNOOZE_POLL_SECONDS, 1))
        try:
            await run_wakeup_cycle()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — un cycle raté ne doit pas tuer la boucle
            logger.exception("Échec du cycle de réveil des fils « En attente ».")


@router.post("/attachments")
async def upload_attachment(request: Request, mail: MailContext = Depends(get_mail)):
    # Une pièce jointe ne sert qu'à composer/enregistrer : même droit que l'envoi.
    mail.require(access.MAIL_SEND)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise fail(415, "Utilise multipart/form-data pour déposer un fichier.")
    async with request.form() as form:
        file = form.get("file")
        if not isinstance(file, UploadFile) or len(form.getlist("file")) != 1:
            raise fail(422, "Ajoute un seul fichier au champ file.")
        ids = form.getlist("mailbox_id")
        if len(ids) > 1 or (ids and not isinstance(ids[0], str)):
            raise fail(422, "Le champ mailbox_id est invalide.")
        flags = form.getlist("inline")
        if len(flags) > 1 or (flags and not isinstance(flags[0], str)):
            raise fail(422, "Le champ inline est invalide.")
        inline = bool(flags) and flags[0].strip().lower() in {"1", "true", "yes"}
        mailbox_id = mailbox_selector(request, ids[0] if ids else None, unified=False)
        uploaded, name, mime = await upload_file(await mail.client(mailbox_id), file)
        result = {
            "blob_id": mail.attachment_ref(
                mailbox_id, uploaded["blobId"], name, mime, uploaded["size"]
            ),
            "name": name,
            "size": uploaded["size"],
            # Type réel : le client choisit l'aperçu (image, PDF, texte) dessus.
            "type": mime,
        }
        if inline:
            # `cid` = identifiant du blob : le client insère `cid:<cid>` dans le
            # corps et le serveur le retrouve à l'enregistrement (même blob).
            result["cid"] = uploaded["blobId"]
        return result


def can_inline(mime: str) -> bool:
    """Formats qu'on accepte de rendre en aperçu dans le navigateur.

    Liste blanche stricte : tout le reste reste en téléchargement, même si le
    client demande `inline` (un HTML arbitraire ne doit jamais être rendu).
    """
    return mime.startswith("image/") or mime in {"application/pdf", "text/plain"}


class AttachmentResponse(StreamingResponse):
    def __init__(
        self,
        upstream: httpx.Response,
        http: httpx.AsyncClient,
        name: str,
        mime: str,
        inline: bool = False,
    ):
        self.upstream = upstream
        self.http = http
        disposition = "inline" if inline else "attachment"
        super().__init__(
            upstream.aiter_bytes(),
            media_type=mime,
            headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name, safe='')}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                try:
                    await self.upstream.aclose()
                finally:
                    await self.http.aclose()


@router.get("/attachments/{blob_id}")
async def download_attachment(
    blob_id: str, request: Request, repository: MailRepository = Depends(get_repository)
):
    selector = mailbox_selector(request)
    http = http_client()
    mail = MailContext(repository, http)
    try:
        mailbox_id, local_id, name, mime, _ = mail.resolve_attachment(blob_id, selector)
        inline = (request.query_params.get("inline") or "").lower() in {"1", "true", "yes"}
        client = await mail.client(mailbox_id)
        upstream = await client.download(local_id, name)
        return AttachmentResponse(upstream, http, name, mime, inline and can_inline(mime))
    except BaseException:
        with CancelScope(shield=True):
            await http.aclose()
        raise


def source_filename(subject: str) -> str:
    """Nom du fichier `.eml` d'un message, tiré de son objet (caractères retirés)."""
    base = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", subject or "").strip()
    return f"{(base or 'message')[:120]}.eml"


@router.get("/messages/{message_id}/source")
async def download_message_source(
    message_id: str, request: Request, repository: MailRepository = Depends(get_repository)
):
    """Télécharge le message d'origine (`.eml`, RFC 5322) tel que reçu (T20).

    Flux borné à la boîte du jeton (mono-boîte) : « télécharger l'original » et
    « transférer en pièce jointe » partagent ce même octet-source.
    """
    mailbox_id = mailbox_selector(request, unified=False)
    http = http_client()
    mail = MailContext(repository, http)
    try:
        client = await mail.client(mailbox_id)
        blob_id, subject = await client.message_source(jmap_id(message_id))
        name = source_filename(subject)
        upstream = await client.download(blob_id, name)
        return AttachmentResponse(upstream, http, name, "message/rfc822")
    except BaseException:
        with CancelScope(shield=True):
            await http.aclose()
        raise


async def _trash_quietly(store: DrivePhotoStore, file_id: str | None) -> None:
    """Met un original remplacé ou retiré à la **corbeille**, sans échouer.

    La corbeille n'est qu'un nettoyage : un échec (fichier déjà absent, Drive
    momentanément indisponible) ne doit **pas** remonter — la référence en base
    fait foi et la purge réelle reste celle de Google (30 jours). L'original
    reste donc **récupérable** depuis la corbeille du Drive.
    """
    if not file_id:
        return
    try:
        await store.trash(file_id)
    except SignaturePhotoError:
        logger.warning("Photo de signature %s non mise à la corbeille.", file_id)


@router.patch("/accounts/{mailbox_id}/settings", status_code=204)
async def patch_settings(
    mailbox_id: str,
    body: SettingsPatch,
    mail: MailContext = Depends(get_mail),
):
    account_id = positive_integer(mailbox_id, "mailbox_id", MAX_MAILBOX_ID)
    # Modifier les réglages d'une boîte exige `mail.manage` (et une boîte visible).
    mail.require(access.MAIL_MANAGE)
    # La boîte doit exister **et être visible** dans le périmètre du login (404 sinon).
    await mail.scoped_row(account_id)
    values = body.dict(exclude_unset=True)
    if not values or any(value is None for value in values.values()):
        raise fail(422, "Indique au moins un réglage avec une valeur non nulle.")
    if "display_name" in values:
        name = values["display_name"].strip()
        if not name or not name.isprintable():
            raise fail(422, "Le nom d’affichage est invalide.")
        values["display_name"] = name
    if "color_tag" in values and not re.fullmatch(r"#[0-9A-Fa-f]{6}", values["color_tag"]):
        raise fail(422, "La couleur doit être au format #RRGGBB.")
    await run_in_threadpool(mail.repository.update_settings, account_id, values)
    return Response(status_code=204)


@router.post("/accounts/{mailbox_id}/signature-photo")
async def set_signature_photo(
    mailbox_id: str, request: Request, mail: MailContext = Depends(get_mail)
):
    """Ajoute, **remplace** ou retire la photo de signature d'une boîte.

    Le navigateur **envoie le fichier** (PNG/JPEG) et ne fournit **aucun**
    identifiant Drive : le dossier de destination est résolu **côté serveur**
    depuis la session (organisation) et la boîte autorisée. Le format réel
    (magic bytes) et la taille sont revérifiés. Une seule photo **active** par
    boîte. En cas d'échec du dépôt, la photo **précédente est conservée** ; un
    remplacement réussi met l'ancien original à la **corbeille** du Drive.
    """
    # Gérer la photo d'une boîte relève de la gestion des adresses.
    mail.require(access.MAIL_MANAGE)
    account_id = positive_integer(mailbox_id, "mailbox_id", MAX_MAILBOX_ID)
    row = await mail.scoped_row(account_id)
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "multipart/form-data"
    ):
        raise fail(415, "Utilise multipart/form-data pour déposer une photo.")
    async with request.form() as form:
        file = form.get("file")
        if not isinstance(file, UploadFile) or len(form.getlist("file")) != 1:
            raise fail(422, "Ajoute un seul fichier au champ file.")
        # Borne **avant** lecture : Starlette annonce la taille reçue sur
        # `UploadFile.size`. On refuse un fichier trop gros sans le matérialiser
        # entièrement en mémoire (`await file.read()`). La taille réelle est
        # revérifiée après lecture (filet si la taille annoncée était absente).
        declared = getattr(file, "size", None)
        if declared is not None and declared > SIGNATURE_PHOTO_MAX_BYTES:
            raise fail(413, "Cette photo dépasse la taille autorisée.")
        data = await file.read()
        name = filename(file.filename)
    if not data:
        raise fail(422, "La photo est vide.")
    # Format réel déduit des octets (jamais du type MIME annoncé par le client).
    mime = detect_image(data)
    if mime is None:
        raise fail(422, "La photo doit être au format PNG ou JPEG.")
    if len(data) > SIGNATURE_PHOTO_MAX_BYTES:
        raise fail(413, "Cette photo dépasse la taille autorisée.")
    store = mail.photo_store()
    folder_id = await mail.org_folder()
    previous = row.get("signature_photo_file_id")
    try:
        file_id = await store.upload(folder_id, name, data, mime)
    except SignaturePhotoError as exc:
        # Dépôt raté : rien n'a changé, la photo précédente reste active.
        raise photo_failure(exc) from exc
    try:
        await run_in_threadpool(mail.repository.set_signature_photo, account_id, file_id)
    except BaseException:
        # Référence non enregistrée : on ne laisse pas d'orphelin et l'ancienne
        # photo reste en place.
        await _trash_quietly(store, file_id)
        raise
    if previous and previous != file_id:
        await _trash_quietly(store, previous)
    return {
        "file_id": file_id,
        "preview_url": f"/api/mail/accounts/{account_id}/signature-photo",
        "name": name,
        "size": len(data),
        "type": mime,
    }


@router.delete("/accounts/{mailbox_id}/signature-photo", status_code=204)
async def remove_signature_photo(
    mailbox_id: str, mail: MailContext = Depends(get_mail)
):
    """Retire la photo de signature d'une boîte (original mis à la **corbeille**).

    L'enregistrement (`NULL`) précède la mise à la corbeille : la référence est
    détachée même si Drive est momentanément indisponible, et l'original reste
    **récupérable** dans la corbeille du Drive (jamais de suppression définitive).
    """
    mail.require(access.MAIL_MANAGE)
    account_id = positive_integer(mailbox_id, "mailbox_id", MAX_MAILBOX_ID)
    row = await mail.scoped_row(account_id)
    previous = row.get("signature_photo_file_id")
    if not previous:
        return Response(status_code=204)
    await run_in_threadpool(mail.repository.set_signature_photo, account_id, None)
    store = mail.photo_store()
    if store is not None:
        await _trash_quietly(store, previous)
    return Response(status_code=204)


@router.get("/accounts/{mailbox_id}/signature-photo")
async def read_signature_photo(
    mailbox_id: str, mail: MailContext = Depends(get_mail)
):
    """Aperçu de la photo de signature (octets lus par l'identité autorisée).

    Sert l'**aperçu local** du navigateur (réglages et rédaction), sans exposer
    le dossier Drive. Boîte et organisation sont revérifiées : une boîte non
    visible, une fonctionnalité non configurée ou une boîte sans photo répond
    **404**. Le client HTTP suit le cycle de vie de `get_mail` : il est fermé par
    la dépendance, **après une lecture réussie comme après un échec**.
    """
    account_id = positive_integer(mailbox_id, "mailbox_id", MAX_MAILBOX_ID)
    row = await mail.scoped_row(account_id)
    file_id = row.get("signature_photo_file_id")
    if not mail.photo_eligible() or not file_id:
        raise fail(404, "Aucune photo de signature pour cette adresse.")
    store = mail.photo_store()
    try:
        photo = await store.fetch(file_id)
    except SignaturePhotoError as exc:
        raise photo_failure(exc) from exc
    return Response(
        photo.data,
        media_type=photo.mime_type,
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/accounts/{mailbox_id}/signature-photo/prepare")
async def prepare_signature_photo(
    mailbox_id: str, mail: MailContext = Depends(get_mail)
):
    """Prépare la photo de la boîte comme image **incorporée** (`inline`, `cid`).

    Le dépôt est fait **une fois** par rédaction : le client renvoie la référence
    obtenue dans `attachment_ids` **et** `inline_ids`, et insère `cid:<cid>` dans
    le corps — le destinataire voit alors la photo par le message, sans accès au
    dossier Drive.
    """
    # Composer avec la photo relève de l'envoi : même droit que `/send`.
    mail.require(access.MAIL_SEND)
    account_id = positive_integer(mailbox_id, "mailbox_id", MAX_MAILBOX_ID)
    row = await mail.scoped_row(account_id)
    file_id = row.get("signature_photo_file_id")
    if not mail.photo_eligible() or not file_id:
        raise fail(404, "Aucune photo de signature pour cette adresse.")
    store = mail.photo_store()
    try:
        photo = await store.fetch(file_id)
    except SignaturePhotoError as exc:
        raise photo_failure(exc) from exc
    client = await mail.client(account_id)

    async def chunks():
        yield photo.data

    uploaded = await client.upload(chunks(), photo.mime_type, len(photo.data))
    return {
        "blob_id": mail.attachment_ref(
            account_id, uploaded["blobId"], photo.name, photo.mime_type, uploaded["size"]
        ),
        "cid": uploaded["blobId"],
        "name": photo.name,
        "size": uploaded["size"],
        "type": photo.mime_type,
    }


# --------------------------------------------------------------------------- #
# Règles de classement (T17) : filtres Sieve propres à une boîte
# --------------------------------------------------------------------------- #


async def filter_targets(request: Request, mail: MailContext) -> dict[str, Any]:
    """Cibles d'action d'une boîte : noms (Sieve) et identifiants (rétroactif).

    `fileinto` de Sieve attend le **nom** de la boîte, tandis que l'application
    rétroactive (`Email/set`) attend son **identifiant JMAP** : on prépare les deux
    tables à partir de la même liste de dossiers.
    """
    selector = mailbox_selector(request, unified=False)
    folders = await mail.folders(selector)
    return {
        "selector": selector,
        "folders": folders,
        "folder_names": {folder["id"]: folder["name"] for folder in folders},
        "role_names": {
            folder["role"]: folder["name"]
            for folder in folders
            if folder.get("role")
        },
        "folder_ids": {folder["id"]: folder["id"] for folder in folders},
        "role_ids": {
            folder["role"]: folder["id"]
            for folder in folders
            if folder.get("role")
        },
    }


def rules_of(body_rules: list[FilterRule]) -> list[dict[str, Any]]:
    return [rule.dict() for rule in body_rules]


def blocks_of(body_blocks: list[FilterBlock]) -> list[dict[str, Any]]:
    return [block.dict() for block in body_blocks]


@router.get("/filters")
async def list_filters(request: Request, mail: MailContext = Depends(get_mail)):
    """Règles enregistrées de la boîte (« [] » si l'interface n'en a créé aucune).

    Les règles vivent dans un script Sieve unique actif, propre à l'adresse : une
    règle posée sur `contact@` n'existe pas sur `reservations@`.
    """
    targets = await filter_targets(request, mail)
    client = await mail.client(targets["selector"])
    return {"rules": await mail_rules.load(client)}


@router.put("/filters")
async def save_filters(
    body: FiltersPayload, request: Request, mail: MailContext = Depends(get_mail)
):
    """Enregistre l'ensemble des règles et **active** le script de classement.

    Une liste vide retire le script (le classement cesse). La réponse renvoie les
    règles normalisées, identifiants attribués compris.
    """
    mail.require(access.MAIL_MANAGE)
    targets = await filter_targets(request, mail)
    rules = mail_rules.normalize(
        rules_of(body.rules), targets["folder_names"], targets["role_names"]
    )
    client = await mail.client(targets["selector"])
    await mail_rules.save(
        client, rules, targets["folder_names"], targets["role_names"]
    )
    return {"rules": rules}


@router.post("/filters/preview")
async def preview_filters(
    body: FiltersPreview, request: Request, mail: MailContext = Depends(get_mail)
):
    """Aperçu **sans écriture** : règles déclenchées par les derniers messages.

    Les règles soumises n'ont pas besoin d'être enregistrées au préalable.
    """
    if not 1 <= body.sample <= 100:
        raise fail(422, "L’échantillon doit être compris entre 1 et 100 messages.")
    targets = await filter_targets(request, mail)
    rules = mail_rules.normalize(
        rules_of(body.rules), targets["folder_names"], targets["role_names"]
    )
    inbox = role_folder(targets["folders"], "inbox")
    if inbox is None:
        raise fail(409, "Cette boîte n’a pas de dossier de réception.")
    messages = await mail_rules.preview(
        await mail.client(targets["selector"]), rules, inbox["id"], body.sample,
        targets["folder_names"], targets["role_names"],
    )
    return {"messages": messages}


@router.post("/filters/apply")
async def apply_filters(
    body: FiltersApply, request: Request, mail: MailContext = Depends(get_mail)
):
    """Applique les règles **enregistrées** aux messages déjà reçus (rétroactif).

    Borné par `limit` (nombre de messages les plus récents examinés).
    """
    if not 1 <= body.limit <= 1000:
        raise fail(422, "La limite doit être comprise entre 1 et 1000 messages.")
    mail.require(access.MAIL_MANAGE)
    targets = await filter_targets(request, mail)
    client = await mail.client(targets["selector"])
    rules = await mail_rules.load(client)
    if not rules:
        return {"scanned": 0, "matched": 0, "applied": 0}
    inbox = role_folder(targets["folders"], "inbox")
    if inbox is None:
        raise fail(409, "Cette boîte n’a pas de dossier de réception.")
    return await mail_rules.apply(
        client, rules, inbox["id"], body.limit,
        targets["folder_ids"], targets["role_ids"],
    )


@router.get("/filters/blocks")
async def list_blocked_senders(request: Request, mail: MailContext = Depends(get_mail)):
    """Expéditeurs bloqués de la boîte (« [] » si aucun).

    Comme les règles, la liste est **propre à une adresse** : elle vit dans le
    même script Sieve actif et s'applique à l'arrivée, navigateur fermé.
    """
    targets = await filter_targets(request, mail)
    client = await mail.client(targets["selector"])
    return {"blocks": await mail_rules.load_blocks(client)}


@router.put("/filters/blocks")
async def save_blocked_senders(
    body: FiltersBlocksPayload, request: Request, mail: MailContext = Depends(get_mail)
):
    """Enregistre la liste des expéditeurs bloqués (adresse exacte ou domaine).

    Un expéditeur bloqué est rejeté à l'arrivée (`discard`). La réponse renvoie la
    liste **normalisée** (adresses abaissées, domaines sans `@`). Les règles de
    classement enregistrées sont préservées.
    """
    mail.require(access.MAIL_MANAGE)
    targets = await filter_targets(request, mail)
    blocks = mail_rules.normalize_blocks(blocks_of(body.blocks))
    client = await mail.client(targets["selector"])
    await mail_rules.save_blocks(
        client, blocks, targets["folder_names"], targets["role_names"]
    )
    return {"blocks": blocks}


# --------------------------------------------------------------------------- #
# Répondeur d'absence (T17) : singleton `VacationResponse` (RFC 9073)
# --------------------------------------------------------------------------- #


def vacation_json(item: Mapping[str, Any]) -> dict[str, Any]:
    """Vue publique du répondeur ; champs absents ramenés à la chaîne vide."""
    return {
        "is_enabled": bool(item.get("isEnabled")),
        "from_date": item.get("fromDate"),
        "to_date": item.get("toDate"),
        "subject": item.get("subject") or "",
        "text_body": item.get("textBody") or "",
        "html_body": item.get("htmlBody") or "",
    }


def vacation_bound(value: str, label: str) -> tuple[datetime, str]:
    """Borne du répondeur : **fuseau explicite requis**, normalisée en UTC ISO.

    Une heure flottante n'a pas de sens pour une réponse automatique qui court sur
    plusieurs jours : le fuseau est obligatoire, comme pour un envoi programmé. La
    date normalisée (`…Z`) repart telle quelle dans `fromDate`/`toDate`.
    """
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise fail(422, f"La date de {label} du répondeur est invalide.") from exc
    if moment.tzinfo is None:
        raise fail(422, "Indique un fuseau horaire explicite pour les dates du répondeur.")
    moment = moment.astimezone(timezone.utc)
    return moment, moment.isoformat().replace("+00:00", "Z")


async def vacation_client(request: Request, mail: MailContext) -> JMAPClient:
    """Client de la boîte choisie : le répondeur est propre à **une** adresse."""
    return await mail.client(mailbox_selector(request, unified=False))


@router.get("/vacation")
async def read_vacation(request: Request, mail: MailContext = Depends(get_mail)):
    """Répondeur d'absence de la boîte (mono-boîte) ; désactivé par défaut."""
    client = await vacation_client(request, mail)
    return {"vacation": vacation_json(await client.vacation_response())}


@router.put("/vacation")
async def write_vacation(
    body: VacationPatch, request: Request, mail: MailContext = Depends(get_mail)
):
    """Active ou désactive le répondeur d'absence, avec bornes et message.

    **Désactiver** efface aussi bornes et contenu : la boîte repart nette, sans
    réponse résiduelle. Le **garde-fou anti-boucle** est natif : Stalwart ne
    répond pas à un message `Auto-Submitted: auto-replied` (RFC 3834), donc deux
    répondeurs ne peuvent pas s'entre-répondre.
    """
    mail.require(access.MAIL_MANAGE)
    client = await vacation_client(request, mail)
    if body.is_enabled:
        subject = (body.subject or "").strip()
        text_body = (body.text_body or "").strip()
        html_body = (body.html_body or "").strip()
        if not subject:
            raise fail(422, "Indique un objet pour le répondeur d’absence.")
        if not text_body and not html_body:
            raise fail(422, "Indique un message pour le répondeur d’absence.")
        from_moment, from_date = (
            vacation_bound(body.from_date, "début") if body.from_date else (None, None)
        )
        to_moment, to_date = (
            vacation_bound(body.to_date, "fin") if body.to_date else (None, None)
        )
        if from_moment and to_moment and from_moment >= to_moment:
            raise fail(422, "La fin du répondeur doit suivre son début.")
        patch: dict[str, Any] = {
            "isEnabled": True,
            "fromDate": from_date,
            "toDate": to_date,
            "subject": subject,
            "textBody": text_body or None,
            "htmlBody": html_body or None,
        }
    else:
        patch = {
            "isEnabled": False,
            "fromDate": None,
            "toDate": None,
            "subject": None,
            "textBody": None,
            "htmlBody": None,
        }
    await client.set_vacation_response(patch)
    return {"vacation": vacation_json(await client.vacation_response())}


# --- Synchronisation (T18) : fraîcheur des vues (états JMAP et push) --------- #
# On suit les états JMAP de la boîte affichée. Le client mémorise `states` et,
# après une reconnexion ou un événement de push, demande le **rattrapage**
# (`/sync/changes`) : on ne recharge une vue que si un type suivi a bougé, et une
# **resynchronisation complète** est imposée quand l'état est trop ancien. Toute
# la synchronisation est **mono-boîte** (une adresse = un compte Stalwart) ; la
# vue unifiée interroge chaque adresse.

class SyncChanges(BaseModel):
    """États connus du client, par type JMAP (`Mailbox`, `Email`…)."""

    states: dict[str, StrictStr] = Field(default_factory=dict)


async def sync_client(request: Request, mail: MailContext) -> JMAPClient:
    """Client de la boîte choisie : la synchronisation est propre à une adresse."""
    return await mail.client(mailbox_selector(request, unified=False))


@router.get("/sync/state")
async def read_sync_state(request: Request, mail: MailContext = Depends(get_mail)):
    """États JMAP de la boîte (mono-boîte) : point de départ du rattrapage."""
    client = await sync_client(request, mail)
    return {"states": await client.states()}


@router.post("/sync/changes")
async def read_sync_changes(
    body: SyncChanges, request: Request, mail: MailContext = Depends(get_mail)
):
    """Rattrapage depuis des états connus ; `resync` impose un rechargement complet."""
    client = await sync_client(request, mail)
    return await client.changes(body.states)


@router.get("/sync/events")
async def read_sync_events(request: Request, mail: MailContext = Depends(get_mail)):
    """Flux SSE des changements de la boîte : push natif Stalwart relayé.

    Le navigateur s'y abonne en `fetch` (le jeton voyage dans l'en-tête
    `Authorization`, qu'`EventSource` ne permet pas de poser). Chaque événement
    porte la carte des types ayant changé ; toute coupure est traitée côté client
    comme un repli vers le sondage. La disponibilité du flux est vérifiée **avant**
    d'ouvrir la réponse : une boîte sans `eventSourceUrl` répond **503**
    (`pushUnavailable`) et le client bascule immédiatement en sondage.
    """
    mailbox_id = mailbox_selector(request, unified=False)
    client = await mail.client(mailbox_id)
    url = await client.event_source_url(list(SYNC_TYPES))

    async def relay():
        # Un premier commentaire ouvre le flux sans le fermer (SSE).
        yield ": connecté\n\n"
        try:
            async for event, payload in client.stream_events(url):
                # Revalidation avant **d'émettre** : un flux déjà ouvert cesse de
                # livrer dès que l'accès est révoqué (désactivation ou retrait du
                # droit de lire) **ou** que la boîte précise est retirée du login.
                if mail.revoked() or not mail.mailbox_visible(mailbox_id):
                    return
                if event != "state":
                    yield ": ping\n\n"
                    continue
                changed: dict[str, str] = {}
                try:
                    data = json.loads(payload)
                except ValueError:
                    data = {}
                for group in (data.get("changed") or {}).values():
                    if not isinstance(group, dict):
                        continue
                    for name, state in group.items():
                        if name in SYNC_TYPES and isinstance(state, str):
                            changed[name] = state
                body = json.dumps({"changed": changed}, separators=(",", ":"))
                yield f"data: {body}\n\n"
        except (JMAPError, httpx.HTTPError):
            # Fin de flux : le client se reconnecte ou bascule en sondage.
            return

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )