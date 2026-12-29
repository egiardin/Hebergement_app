"""Canal d'envoi des invitations + jetons à usage unique.

Trois responsabilités, volontairement isolées :

1. **Jeton** : émis en clair une seule fois (pour construire le lien), stocké
   **haché** en base (`sha256`) — la base ne permet pas de reconstruire un lien.
2. **Envoi** : canal transactionnel configurable (`INVITE_MAIL_MODE`) :
   `outbox` (par défaut : le message est écrit en base, lisible par l'API — c'est
   la boîte de capture des tests) ou `smtp` (relais configuré par l'environnement,
   avec `INVITE_CAPTURE_ADDRESS` pour rediriger toute invitation vers une boîte
   de capture en recette).
3. **État d'envoi** : un échec est rapporté fidèlement (jamais silencieux) et
   n'empêche pas une relance : l'invitation reste en cours, seul le jeton change.

Aucun jeton ni secret n'est écrit dans les journaux : les traces ne portent que
l'identifiant d'invitation, le destinataire de capture et le statut.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import smtplib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

logger = logging.getLogger(__name__)

MODE_OUTBOX = "outbox"
MODE_SMTP = "smtp"

TOKEN_BYTES = 32
INVITATION_TTL_HOURS = int(os.environ.get("INVITE_TTL_HOURS", "72"))
DEFAULT_INVITE_BASE_URL = "http://localhost:5173"


def mail_mode() -> str:
    mode = (os.environ.get("INVITE_MAIL_MODE") or MODE_OUTBOX).strip().lower()
    return mode if mode in (MODE_OUTBOX, MODE_SMTP) else MODE_OUTBOX


def capture_address() -> str:
    return (os.environ.get("INVITE_CAPTURE_ADDRESS") or "").strip()


def smtp_timeout() -> float:
    """Délai d'attente **borné** de l'envoi SMTP (secondes), lu à l'appel.

    Par défaut 15 s : l'appel SMTP ne peut pas bloquer indéfiniment un relais
    injoignable. Ajustable par `SMTP_TIMEOUT_SECONDS` (recette : serveur lent)."""
    try:
        return max(1.0, float(os.environ.get("SMTP_TIMEOUT_SECONDS", "15")))
    except (TypeError, ValueError):
        return 15.0


def invite_base_url() -> str:
    return (os.environ.get("INVITE_BASE_URL") or DEFAULT_INVITE_BASE_URL).rstrip("/")


# --- Jetons ----------------------------------------------------------------
def issue_token() -> tuple[str, str]:
    """Renvoie `(jeton en clair, empreinte sha256)` ; seul le haché est persisté."""
    token = secrets.token_urlsafe(TOKEN_BYTES)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def invitation_expiry(hours: int | None = None) -> datetime:
    delay = INVITATION_TTL_HOURS if hours is None else hours
    return datetime.now(timezone.utc) + timedelta(hours=delay)


def invitation_url(token: str) -> str:
    return f"{invite_base_url()}/invitation/{token}"


def invitation_email(
    org_name: str,
    url: str,
    expires_at: datetime,
    *,
    login: str | None = None,
    kind: str = "external",
) -> tuple[str, str]:
    """Message d'invitation.

    Pour un **salarié** (`kind="staff"`), le message part vers son **adresse
    personnelle** et **rappelle le login professionnel** avec lequel il se
    connectera (distinct de l'adresse de réception). Pour un **externe**, son
    adresse est à la fois la destination et le login : aucune mention séparée.
    """
    subject = f"Ton accès à {org_name} sur Pierre"
    expires = expires_at.astimezone(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    if kind == "staff" and login:
        intro = (
            f"Un accès à l'espace Pierre de {org_name} t'a été réservé.\n"
            f"Ton login professionnel sera : {login}\n\n"
            f"Ouvre ce lien pour choisir ton mot de passe : {url}\n"
        )
    else:
        intro = (
            f"Un accès à l'espace Pierre de {org_name} t'a été réservé.\n"
            f"Ouvre ce lien pour choisir ton mot de passe : {url}\n"
        )
    body = (
        f"Bonjour,\n\n"
        f"{intro}\n"
        f"Ce lien est personnel, valable une seule fois, et expire le {expires}.\n"
        f"S'il n'est pas pour toi, ignore ce message : aucun compte n'est créé "
        f"tant que le formulaire n'est pas validé.\n"
    )
    return subject, body


# --- Envoi -----------------------------------------------------------------
@dataclass
class Delivery:
    channel: str
    status: str  # captured | sent | failed
    recipient: str
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "channel": self.channel,
            "status": self.status,
            "recipient": self.recipient,
            "error": self.error,
        }


def deliver(repo, to_address: str, subject: str, body: str) -> Delivery:
    """Remet le message par le canal configuré, sans jamais lever d'exception :
    l'état est renvoyé à l'appelant, qui le persiste sur l'invitation."""
    mode = mail_mode()
    if mode == MODE_OUTBOX:
        try:
            repo.insert_outbox_message(to_address, subject, body)
        except Exception as exc:  # noqa: BLE001 — l'état est rapporté à l'appelant
            logger.warning("Écriture de l'invitation dans la boîte de capture impossible")
            return Delivery(MODE_OUTBOX, "failed", to_address, type(exc).__name__)
        return Delivery(MODE_OUTBOX, "captured", to_address)

    recipient = capture_address() or to_address
    try:
        _send_smtp(recipient, subject, body)
    except Exception as exc:  # noqa: BLE001 — pas de secret dans le message d'erreur
        logger.warning("Envoi SMTP de l'invitation en échec (%s)", type(exc).__name__)
        return Delivery(MODE_SMTP, "failed", recipient, type(exc).__name__)
    return Delivery(MODE_SMTP, "sent", recipient)


def _send_smtp(recipient: str, subject: str, body: str) -> None:
    host = os.environ.get("SMTP_HOST", "")
    if not host:
        raise RuntimeError("SMTP_HOST absent")
    port = int(os.environ.get("SMTP_PORT", "25"))
    sender = os.environ.get("SMTP_FROM", "invitations@pierre-ai.fr")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    with smtplib.SMTP(host, port, timeout=smtp_timeout()) as client:
        if os.environ.get("SMTP_STARTTLS", "").lower() in ("1", "true", "yes"):
            client.starttls()
        user = os.environ.get("SMTP_USER", "")
        if user:
            client.login(user, os.environ.get("SMTP_PASSWORD", ""))
        client.send_message(message)
