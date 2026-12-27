"""« Gérer mon hôtel » — comptes, droits, invitations et révocations (admin d'hôtel).

Toutes les routes de ce module sont bornées à **un seul hôtel** :

- l'admin d'hôtel (et une session d'assistance) agit sur son organisation ;
- l'admin Pierre choisit explicitement l'hôtel (`org_id`) — il reste le seul à
  pouvoir désigner un administrateur d'hôtel (routes `/api/admin`).

Un admin d'hôtel ne délègue que des droits qu'il possède lui-même
(`access.delegable`) et des boîtes de **son** hôtel. Les changement de droits
sont écrits côté serveur : ils prennent effet à la requête suivante de la
personne concernée, sans attendre sa reconnexion (sauf révocation, qui invalide
sa session ouverte).
"""
from __future__ import annotations

from datetime import datetime, timezone

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import access, mailer, validation
from ..db import InvitationConflict, OrgArchived, PgRepo
from ..deps import (
    get_mail_cipher,
    get_provisioner,
    get_repo,
    hotel_scope,
    require_hotel_manage,
)
from ..services import mailboxes, organizations

router = APIRouter()

INVITATION_PENDING = "pending"


class InvitationCreate(BaseModel):
    email: str
    full_name: str = ""
    permissions: list[str] = Field(default_factory=list)
    mailbox_ids: list[int] = Field(default_factory=list)


class AccessUpdate(BaseModel):
    permissions: list[str] = Field(default_factory=list)
    mailbox_ids: list[int] = Field(default_factory=list)


class NewMailbox(BaseModel):
    """Création d'une boîte : **partie locale** seule (le domaine est côté serveur)."""

    local_part: str
    display_name: str = ""


class MailboxDelete(BaseModel):
    confirm: bool = False


# --- Helpers ---------------------------------------------------------------
def _org(repo: PgRepo, org_id: int) -> dict:
    org = repo.get_org(org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Hôtel introuvable.")
    return org


def _ensure_invitable(repo: PgRepo, org_id: int) -> dict:
    """Contrôle **central** d'état (partagé avec la console Pierre et l'assistance).

    Une organisation archivée bloque la **création** et le **renvoi** d'une
    invitation : le message d'erreur (409) invite à réactiver l'hôtel.
    """
    try:
        return organizations.ensure_invitable(repo, org_id)
    except organizations.OrganizationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


def _member(repo: PgRepo, org_id: int, user_id: int) -> dict:
    target = repo.get_user_by_id(user_id)
    if target is None or target.get("org_id") != org_id:
        raise HTTPException(status_code=404, detail="Ce collaborateur est introuvable.")
    return target


def _grantable_mailboxes(repo: PgRepo, org_id: int, mailbox_ids: list[int]) -> list[int]:
    allowed = {mailbox["id"] for mailbox in repo.list_org_mailboxes(org_id)}
    wanted = sorted(set(mailbox_ids))
    if any(mailbox_id not in allowed for mailbox_id in wanted):
        raise HTTPException(
            status_code=422,
            detail="Une boîte ne fait pas partie de cet hôtel.",
        )
    return wanted


def _delegated(actor: dict, permissions: list[str]) -> list[str]:
    wanted = sorted(set(permissions))
    granted = access.delegable(actor, wanted)
    if len(granted) != len(wanted):
        raise HTTPException(
            status_code=403,
            detail="Tu ne peux déléguer que des droits que tu possèdes.",
        )
    return wanted


def _invitation_state(invitation: dict, now: datetime) -> str:
    if invitation.get("consumed_at") is not None:
        return "consumed"
    if invitation.get("revoked_at") is not None:
        return "revoked"
    expires_at = invitation.get("expires_at")
    if expires_at is not None and expires_at <= now:
        return "expired"
    return INVITATION_PENDING


def _invitation_json(invitation: dict, now: datetime) -> dict:
    return {
        "id": invitation["id"],
        "email": invitation["email"],
        "full_name": invitation.get("full_name") or "",
        "permissions": list(invitation.get("permissions") or []),
        "mailbox_ids": list(invitation.get("mailbox_ids") or []),
        "state": _invitation_state(invitation, now),
        "expires_at": invitation.get("expires_at"),
        "created_at": invitation.get("created_at"),
        "delivery_status": invitation.get("delivery_status"),
        "delivery_error": invitation.get("delivery_error"),
        "invited_by": invitation.get("invited_by_email"),
    }


def _member_json(member: dict) -> dict:
    return {
        "id": member["id"],
        "email": member["email"],
        "full_name": member["full_name"],
        "org_role": member.get("org_role") or access.ORG_ROLE_MEMBER,
        "status": member.get("status") or access.STATUS_ACTIVE,
        "permissions": list(member.get("permissions") or []),
        "mailbox_ids": sorted(member.get("mailbox_ids") or []),
    }


# --- Vue d'ensemble --------------------------------------------------------
@router.get("")
def overview(
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Collaborateurs, invitations, boîtes, catalogue des droits et journal."""
    scope = hotel_scope(actor, org_id)
    org = _org(repo, scope)
    now = datetime.now(timezone.utc)
    return {
        "organization": {"id": org["id"], "name": org["name"], "domain": org["domain"]},
        "actor": {
            "id": actor["id"],
            "email": actor["email"],
            "org_role": actor.get("org_role"),
            "permissions": list(actor.get("permissions") or []),
            "platform_admin": bool(actor.get("platform_admin")),
            "impersonating": bool(actor.get("impersonating")),
        },
        "mailboxes": repo.list_org_mailboxes(scope),
        "members": [_member_json(member) for member in repo.list_org_users(scope)],
        "invitations": [
            _invitation_json(invitation, now) for invitation in repo.list_org_invitations(scope)
        ],
        "catalog": access.catalog(),
        "audit": repo.list_access_events(scope),
    }


# --- Invitations -----------------------------------------------------------
@router.post("/invitations", status_code=201)
def create_invitation(
    body: InvitationCreate,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    scope = hotel_scope(actor, org_id)
    org = _ensure_invitable(repo, scope)

    email = validation.normalize_email(body.email)
    error = validation.email_error(email)
    if error:
        raise HTTPException(status_code=422, detail=error)

    existing = repo.get_user_by_email(email)
    if existing is not None:
        detail = (
            "Cette adresse a déjà un compte Pierre : attribue-lui des droits au lieu de l'inviter."
            if existing.get("org_id") == scope
            else "Cette adresse est déjà rattachée à un autre hôtel."
        )
        raise HTTPException(status_code=409, detail=detail)

    now = datetime.now(timezone.utc)
    permissions = _delegated(actor, body.permissions)
    mailbox_ids = _grantable_mailboxes(repo, scope, body.mailbox_ids)
    full_name = (body.full_name or "").strip()

    token, token_hash = mailer.issue_token()
    expires_at = mailer.invitation_expiry()
    try:
        created = repo.create_invitation(
            org_id=scope,
            email=email,
            token_hash=token_hash,
            permissions=permissions,
            mailbox_ids=mailbox_ids,
            expires_at=expires_at,
            invited_by=actor["id"],
            full_name=full_name,
        )
    except InvitationConflict:
        # Une invitation **réellement en attente** existe déjà (l'ancienne
        # invitation expirée, elle, a été fermée dans la même transaction).
        raise HTTPException(
            status_code=409,
            detail="Une invitation est déjà en attente pour cette adresse.",
        )
    except OrgArchived:
        # Archivage validé par une transaction concurrente entre le pré-contrôle
        # et l'écriture : rien n'est écrit.
        raise HTTPException(
            status_code=409,
            detail="Cet hôtel est archivé : réactive-le avant d'inviter.",
        )

    url = mailer.invitation_url(token)
    subject, message = mailer.invitation_email(org["name"], url, expires_at)
    delivery = mailer.deliver(repo, email, subject, message)
    repo.mark_invitation_delivery(created["id"], delivery.status, delivery.error)

    # Aligné sur la console Pierre : la réponse ne porte **aucun lien ni jeton**
    # (seule l'empreinte est stockée). Le destinataire reçoit le lien par le
    # canal d'envoi configuré ; l'API ne rend que l'état et le statut d'envoi.
    return {
        **_invitation_json(created, now),
        "delivery": delivery.as_dict(),
    }


@router.post("/invitations/{invitation_id}/resend")
def resend_invitation(
    invitation_id: int,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Relance : nouvel envoi, nouveau jeton — l'invitation en cours est conservée."""
    scope = hotel_scope(actor, org_id)
    org = _ensure_invitable(repo, scope)
    invitation = repo.get_invitation(invitation_id, scope)
    if invitation is None:
        raise HTTPException(status_code=404, detail="Invitation introuvable.")

    now = datetime.now(timezone.utc)
    state = _invitation_state(invitation, now)
    if state != INVITATION_PENDING:
        raise HTTPException(
            status_code=409,
            detail={
                "consumed": "Cette invitation a déjà été utilisée.",
                "revoked": "Cette invitation a été révoquée.",
                "expired": "Cette invitation a expiré : crée-en une nouvelle.",
            }[state],
        )

    token, token_hash = mailer.issue_token()
    expires_at = mailer.invitation_expiry()
    try:
        repo.rotate_invitation_token(invitation_id, token_hash, expires_at)
    except OrgArchived:
        # Archivage validé en premier : la rotation est annulée, l'ancien lien
        # reste tel quel.
        raise HTTPException(
            status_code=409,
            detail="Cet hôtel est archivé : réactive-le avant de relancer.",
        )

    url = mailer.invitation_url(token)
    subject, message = mailer.invitation_email(org["name"], url, expires_at)
    delivery = mailer.deliver(repo, invitation["email"], subject, message)
    repo.mark_invitation_delivery(invitation_id, delivery.status, delivery.error)
    repo.log_access_event(
        scope, actor["id"], "invitation_resent", None, {"invitation_id": invitation_id}
    )

    refreshed = repo.get_invitation(invitation_id, scope) or invitation
    # Comme à la création : aucun lien ni jeton dans la réponse (le nouveau lien
    # part par le canal d'envoi, l'ancien jeton est déjà invalidé par la rotation).
    return {
        **_invitation_json(refreshed, now),
        "delivery": delivery.as_dict(),
    }


@router.post("/invitations/{invitation_id}/revoke")
def revoke_invitation(
    invitation_id: int,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    scope = hotel_scope(actor, org_id)
    _org(repo, scope)
    if not repo.revoke_invitation(invitation_id, scope, actor["id"]):
        raise HTTPException(
            status_code=404,
            detail="Invitation introuvable ou déjà utilisée (ou déjà révoquée).",
        )
    return {"id": invitation_id, "state": "revoked"}


# --- Droits des collaborateurs --------------------------------------------
@router.put("/members/{user_id}/access")
def update_member_access(
    user_id: int,
    body: AccessUpdate,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Règle les droits et les boîtes d'un collaborateur (remplacement complet)."""
    scope = hotel_scope(actor, org_id)
    target = _member(repo, scope, user_id)
    if target["id"] == actor["id"]:
        raise HTTPException(status_code=409, detail="Tu ne peux pas modifier ton propre accès.")
    if (target.get("org_role") or access.ORG_ROLE_MEMBER) == access.ORG_ROLE_ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Les droits d'un administrateur d'hôtel relèvent de l'administration Pierre.",
        )

    permissions = _delegated(actor, body.permissions)
    mailbox_ids = _grantable_mailboxes(repo, scope, body.mailbox_ids)
    updated = repo.set_user_access(
        user_id, permissions, mailbox_ids, actor_user_id=actor["id"]
    )
    # Les droits sont relus en base : la personne les voit à sa requête suivante.
    return {**_member_json({**target, **updated}), "effective_now": True}


@router.post("/members/{user_id}/disable")
def disable_member(
    user_id: int,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Révoque l'accès : sessions invalidées, compte, boîtes et historiques conservés."""
    scope = hotel_scope(actor, org_id)
    target = _member(repo, scope, user_id)
    if target["id"] == actor["id"]:
        raise HTTPException(status_code=409, detail="Tu ne peux pas révoquer ton propre accès.")
    if (target.get("org_role") or access.ORG_ROLE_MEMBER) == access.ORG_ROLE_ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Révoquer un administrateur d'hôtel relève de l'administration Pierre.",
        )
    result = repo.set_user_status(user_id, access.STATUS_DISABLED, actor_user_id=actor["id"])
    return {"id": user_id, "status": result["status"], "session_revoked": True}


@router.post("/members/{user_id}/enable")
def enable_member(
    user_id: int,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    scope = hotel_scope(actor, org_id)
    _member(repo, scope, user_id)
    result = repo.set_user_status(user_id, access.STATUS_ACTIVE, actor_user_id=actor["id"])
    return {"id": user_id, "status": result["status"]}


# --- Boîtes mail de l'hôtel -----------------------------------------------
# L'admin d'établissement (ou une **session d'assistance**) gère les boîtes de
# **sa** propre organisation, sur **son** domaine. La création est bornée au quota
# (`409` si atteint ou libre-service fermé). Le domaine autorisé est résolu côté
# serveur : le formulaire ne fournit que la partie locale.


def _mailbox_service(call):
    try:
        return call()
    except mailboxes.MailboxError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


async def _mailbox_service_async(call):
    try:
        return await call()
    except mailboxes.MailboxError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/mailboxes")
def list_hotel_mailboxes(
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Boîtes de l'hôtel, leur **état** et l'**usage** « n sur quota »."""
    scope = hotel_scope(actor, org_id)
    return _mailbox_service(lambda: mailboxes.list_mailboxes(repo, actor, scope))


@router.post("/mailboxes", status_code=201)
async def create_hotel_mailbox(
    body: NewMailbox,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
    cipher: Fernet = Depends(get_mail_cipher),
):
    """Crée une boîte sur le domaine de l'hôtel — **409 au quota atteint**."""
    scope = hotel_scope(actor, org_id)
    return await _mailbox_service_async(
        lambda: mailboxes.create_mailbox(
            repo,
            provisioner,
            cipher,
            actor,
            scope,
            local_part=body.local_part,
            display_name=body.display_name,
        )
    )


@router.post("/mailboxes/{mailbox_id}/suspend")
async def suspend_hotel_mailbox(
    mailbox_id: int,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
):
    """Suspend une boîte de l'hôtel : accès et envois bloqués, données conservées."""
    scope = hotel_scope(actor, org_id)
    return await _mailbox_service_async(
        lambda: mailboxes.suspend_mailbox(repo, provisioner, actor, mailbox_id, org_id=scope)
    )


@router.post("/mailboxes/{mailbox_id}/reactivate")
async def reactivate_hotel_mailbox(
    mailbox_id: int,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
    cipher: Fernet = Depends(get_mail_cipher),
):
    """Réactive une boîte suspendue avec un **mot de passe neuf**."""
    scope = hotel_scope(actor, org_id)
    return await _mailbox_service_async(
        lambda: mailboxes.reactivate_mailbox(
            repo, provisioner, cipher, actor, mailbox_id, org_id=scope
        )
    )


@router.post("/mailboxes/{mailbox_id}/delete")
async def delete_hotel_mailbox(
    mailbox_id: int,
    body: MailboxDelete,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
):
    """Supprime **définitivement** une boîte après **confirmation explicite** (`confirm`)."""
    scope = hotel_scope(actor, org_id)
    return await _mailbox_service_async(
        lambda: mailboxes.delete_mailbox(
            repo, provisioner, actor, mailbox_id, confirm=body.confirm, org_id=scope
        )
    )
