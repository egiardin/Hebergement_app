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
from starlette.concurrency import run_in_threadpool

from .. import access, mailer, validation
from ..db import InvitationConflict, OrgArchived, PgRepo
from ..deps import (
    get_mail_cipher,
    get_provisioner,
    get_repo,
    hotel_scope,
    require_hotel_manage,
    stalwart_provisioner,
)
from ..services import invitations, mailboxes, organizations

router = APIRouter()

INVITATION_PENDING = "pending"


class InvitationCreate(BaseModel):
    """Corps d'invitation « Gérer mon hôtel ».

    `kind` est **obligatoire** à la création (`staff` ou `external`) : les
    nouvelles invitations portent toujours un type explicite. Pour un **salarié**,
    `email` est son **adresse personnelle** et le login est dérivé ; pour un
    **externe**, `email` sert de destination **et** de login et une **durée
    positive** est exigée. Les comptes existants et les invitations **déjà
    émises** (sans type, historique) restent utilisables.
    """

    kind: str | None = None
    email: str = ""
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    login_local_part: str = ""
    permissions: list[str] = Field(default_factory=list)
    mailbox_ids: list[int] = Field(default_factory=list)
    duration_days: int = 0
    duration_months: int = 0
    create_mailbox: bool = False
    mailbox_local_part: str = ""


class InvitationPreview(BaseModel):
    """Aperçu avant envoi : adresse qui recevra le mail et login de connexion."""

    kind: str = invitations.KIND_EXTERNAL
    email: str = ""
    first_name: str = ""
    last_name: str = ""
    login_local_part: str = ""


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
    """Vue publique d'une invitation.

    `email` est le **login du compte** ; `delivery_email` est l'adresse qui
    **reçoit** l'e-mail (l'adresse personnelle d'un salarié ; repli sur le login
    pour un externe, où destination et login coïncident). `duration_days` et
    `duration_months` portent la durée d'accès d'un externe (elle **commence à
    l'activation**).
    """
    kind = invitation.get("kind") or invitations.KIND_EXTERNAL
    login = invitation.get("login") or invitation["email"]
    delivery_email = invitation.get("delivery_email") or invitation["email"]
    return {
        "id": invitation["id"],
        "kind": kind,
        "email": invitation["email"],
        "login": login,
        "delivery_email": delivery_email,
        "full_name": invitation.get("full_name") or "",
        "permissions": list(invitation.get("permissions") or []),
        "mailbox_ids": list(invitation.get("mailbox_ids") or []),
        "duration_days": invitation.get("duration_days") or 0,
        "duration_months": invitation.get("duration_months") or 0,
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
        # Échéance d'accès d'un **collaborateur externe** (`null` = sans terme) :
        # elle borne la connexion et les requêtes des sessions ouvertes.
        "access_expires_at": member.get("access_expires_at"),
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
def _invitation_error(call):
    """Traduit une erreur métier du service `invitations` en réponse HTTP."""
    try:
        return call()
    except invitations.InvitationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


def _account_conflict(repo: PgRepo, scope: int, address: str) -> None:
    """Refuse d'inviter une adresse qui porte déjà un compte (login du compte)."""
    existing = repo.get_user_by_email(address)
    if existing is None:
        return
    detail = (
        "Cette adresse a déjà un compte Pierre : attribue-lui des droits au lieu de l'inviter."
        if existing.get("org_id") == scope
        else "Cette adresse est déjà rattachée à un autre hôtel."
    )
    raise HTTPException(status_code=409, detail=detail)


@router.post("/invitations", status_code=201)
async def create_invitation(
    body: InvitationCreate,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Crée une invitation : **salarié** de l'hôtel ou **collaborateur externe**.

    `kind` est **obligatoire** (`staff`/`external`) : une nouvelle invitation porte
    toujours un type explicite, sinon **422**. Un **salarié** part vers son adresse
    personnelle et se connecte avec son login professionnel (domaine résolu côté
    serveur) ; un **externe** reçoit le mail sur son adresse habituelle, qui lui
    sert aussi de login, et doit avoir une **durée positive** bornée (voir
    `invitations.duration_error`). Les parcours **sans type** restent réservés aux
    invitations **déjà émises** (historique) et à la console Pierre (`/admin`).
    """
    scope = hotel_scope(actor, org_id)
    org = _ensure_invitable(repo, scope)
    now = datetime.now(timezone.utc)

    kind = _invitation_error(lambda: invitations.normalize_kind(body.kind))

    if kind == invitations.KIND_STAFF:
        first = (body.first_name or "").strip()
        last = (body.last_name or "").strip()
        if not first or not last:
            raise HTTPException(422, "Renseigne le prénom et le nom du salarié.")
        delivery_email = validation.normalize_email(body.email)
        if validation.email_error(delivery_email):
            raise HTTPException(422, "Saisis une adresse personnelle valide.")
        # Domaine autorisé **résolu côté serveur** : le formulaire ne fournit que
        # la partie avant le @. Un login explicitement pris est refusé (409) avec
        # une variante libre ; un login dérivé du nom est suffixé automatiquement.
        login = _invitation_error(
            lambda: invitations.resolve_login(
                repo,
                scope,
                org["domain"],
                desired_local=body.login_local_part,
                first_name=first,
                last_name=last,
            )
        )
        full_name = f"{first} {last}"
    else:
        # Collaborateur **externe** : l'adresse est à la fois destination et login.
        login = validation.normalize_email(body.email)
        if validation.email_error(login):
            raise HTTPException(422, "Saisis une adresse e-mail valide.")
        delivery_email = None
        full_name = (body.full_name or "").strip()
        # Durée **positive et bornée** (jours + mois validés **ensemble**), refusée
        # avant toute écriture ou envoi : aucun mail, aucune invitation créée.
        duration_problem = invitations.duration_error(
            body.duration_days, body.duration_months
        )
        if duration_problem:
            raise HTTPException(422, duration_problem)

    _account_conflict(repo, scope, login)

    permissions = _delegated(actor, body.permissions)
    mailbox_ids = _grantable_mailboxes(repo, scope, body.mailbox_ids)

    # Boîte de l'hôtel demandée pour un **salarié** : provisionnée (Stalwart +
    # quota) **avant** l'envoi. Un quota plein ou un échec Stalwart refuse toute
    # l'opération : aucune invitation, aucun e-mail. Stalwart n'est résolu **qu'ici**
    # (une invitation sans boîte n'exige pas que la messagerie soit configurée).
    created_mailbox_id = None
    mailbox_local_part = None
    if kind == invitations.KIND_STAFF and body.create_mailbox:
        local_part = login.split("@", 1)[0]

        async def _provision(local_part=local_part):
            async with stalwart_provisioner() as provisioner:
                return await mailboxes.create_mailbox(
                    repo,
                    provisioner,
                    get_mail_cipher(),
                    actor,
                    scope,
                    local_part=local_part,
                    display_name=full_name,
                )

        mailbox = await _mailbox_service_async(_provision)
        created_mailbox_id = mailbox["id"]
        mailbox_local_part = local_part
        mailbox_ids = sorted(set([*mailbox_ids, created_mailbox_id]))

    token, token_hash = mailer.issue_token()
    expires_at = mailer.invitation_expiry()
    try:
        created = repo.create_invitation(
            org_id=scope,
            email=login,
            token_hash=token_hash,
            permissions=permissions,
            mailbox_ids=mailbox_ids,
            expires_at=expires_at,
            invited_by=actor["id"],
            full_name=full_name,
            kind=kind,
            login=login if kind == invitations.KIND_STAFF else None,
            delivery_email=delivery_email if kind == invitations.KIND_STAFF else None,
            duration_days=body.duration_days if kind == invitations.KIND_EXTERNAL else 0,
            duration_months=body.duration_months if kind == invitations.KIND_EXTERNAL else 0,
            mailbox_local_part=mailbox_local_part,
            created_mailbox_id=created_mailbox_id,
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

    # Le salarié reçoit le message sur son **adresse personnelle** ; l'externe,
    # sur l'adresse qui sert aussi de login.
    recipient = delivery_email or login
    url = mailer.invitation_url(token)
    subject, message = mailer.invitation_email(
        org["name"],
        url,
        expires_at,
        login=login if kind == invitations.KIND_STAFF else None,
        kind=kind,
    )
    # L'envoi (SMTP **bloquant** en mode relais) est sorti de la boucle
    # d'événements : une requête API concurrente reste servie pendant l'envoi.
    # Le délai d'attente est **borné** côté `mailer` (`SMTP_TIMEOUT_SECONDS`).
    # L'expéditeur est **résolu côté serveur à partir de l'organisation** : une
    # invitation de l'hôtel A part sous l'expéditeur autorisé de A, jamais un autre.
    sender = mailer.sender_for_org(org)
    delivery = await run_in_threadpool(
        mailer.deliver, repo, recipient, subject, message, sender=sender
    )
    repo.mark_invitation_delivery(created["id"], delivery.status, delivery.error)

    # Aligné sur la console Pierre : la réponse ne porte **aucun lien ni jeton**
    # (seule l'empreinte est stockée). Le destinataire reçoit le lien par le
    # canal d'envoi configuré ; l'API ne rend que l'état et le statut d'envoi.
    return {
        **_invitation_json(created, now),
        "delivery": delivery.as_dict(),
    }


@router.post("/invitations/preview")
def preview_invitation(
    body: InvitationPreview,
    org_id: int | None = None,
    actor: dict = Depends(require_hotel_manage),
    repo: PgRepo = Depends(get_repo),
):
    """Aperçu **avant envoi** : adresse qui recevra le mail et login de connexion.

    N'écrit rien. Pour un **salarié**, le login est dérivé du nom (domaine résolu
    côté serveur) et `adjusted` signale qu'un homonyme a été évité ; pour un
    **externe**, destination et login coïncident.
    """
    scope = hotel_scope(actor, org_id)
    org = _org(repo, scope)
    kind = _invitation_error(lambda: invitations.normalize_kind(body.kind))

    if kind == invitations.KIND_STAFF:
        first = (body.first_name or "").strip()
        last = (body.last_name or "").strip()
        if not first or not last:
            raise HTTPException(422, "Renseigne le prénom et le nom pour proposer un login.")
        recipient = validation.normalize_email(body.email)
        if validation.email_error(recipient):
            raise HTTPException(422, "Saisis une adresse personnelle valide.")
        suggestion = _invitation_error(
            lambda: invitations.suggest_login(
                repo,
                scope,
                org["domain"],
                desired_local=body.login_local_part,
                first_name=first,
                last_name=last,
            )
        )
        return {
            "kind": kind,
            "recipient": recipient,
            "login": suggestion["login"],
            "login_local_part": suggestion["local_part"],
            "adjusted": suggestion["adjusted"],
        }

    address = validation.normalize_email(body.email)
    if validation.email_error(address):
        raise HTTPException(422, "Saisis une adresse e-mail valide.")
    return {
        "kind": kind,
        "recipient": address,
        "login": address,
        "login_local_part": address.split("@", 1)[0],
        "adjusted": False,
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
    subject, message = mailer.invitation_email(
        org["name"],
        url,
        expires_at,
        login=invitation.get("login") if (invitation.get("kind") == invitations.KIND_STAFF) else None,
        kind=invitation.get("kind") or invitations.KIND_EXTERNAL,
    )
    # Une relance repart vers la **bonne adresse** (personnelle pour un salarié,
    # le login lui-même pour un externe) sans créer de doublon.
    recipient = invitation.get("delivery_email") or invitation["email"]
    delivery = mailer.deliver(
        repo, recipient, subject, message, sender=mailer.sender_for_org(org)
    )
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
