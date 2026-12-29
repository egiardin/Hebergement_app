"""Invitations — ouverture du lien (public) et activation du compte.

Deux routes **publiques** (aucune session) :

- `GET /api/invitations/{token}` : valide le jeton et renvoie de quoi afficher le
  formulaire (adresse, nom, hôtel). Un jeton inconnu, expiré, révoqué ou déjà
  utilisé est refusé explicitement.
- `POST /api/invitations/{token}/accept` : consomme le jeton **et** crée le
  compte avec ses droits, dans une seule transaction (`PgRepo.accept_invitation`).
  Le périmètre de l'invitant est **revérifié** juste avant l'activation : si son
  droit d'administrer l'hôtel a disparu entre-temps, l'activation est refusée.
"""
from __future__ import annotations

from datetime import datetime, timezone

import psycopg2
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import access, mailer, validation
from ..db import OrgArchived, PgRepo
from ..deps import get_repo
from ..security import create_access_token, hash_password
from ..services import invitations, organizations
from .auth import public_user, session_user

router = APIRouter()


class AcceptRequest(BaseModel):
    password: str
    full_name: str = ""


def _state(invitation: dict, now: datetime) -> str:
    if invitation.get("consumed_at") is not None:
        return "consumed"
    if invitation.get("revoked_at") is not None:
        return "revoked"
    expires_at = invitation.get("expires_at")
    if expires_at is not None and expires_at <= now:
        return "expired"
    return "pending"


def _reject(state: str) -> HTTPException:
    return HTTPException(
        status_code=410,
        detail={
            "consumed": "Cette invitation a déjà été utilisée.",
            "revoked": "Cette invitation a été révoquée.",
            "expired": "Cette invitation a expiré. Demande-en une nouvelle.",
        }.get(state, "Cette invitation n'est plus valable."),
    )


def _load(repo: PgRepo, token: str) -> dict:
    if not token:
        raise HTTPException(status_code=404, detail="Invitation introuvable.")
    invitation = repo.get_invitation_by_token_hash(mailer.hash_token(token))
    if invitation is None:
        raise HTTPException(status_code=404, detail="Invitation introuvable.")
    state = _state(invitation, datetime.now(timezone.utc))
    if state != "pending":
        raise _reject(state)
    # État de l'organisation revérifié **au moment de l'ouverture et de
    # l'acceptation** : une invitation **en attente** reste suspendue tant que
    # l'organisation est archivée, sans changer sa date d'expiration. Après
    # réactivation, elle redevient utilisable si elle est encore valide.
    try:
        organizations.ensure_invitable(repo, invitation["org_id"])
    except organizations.OrganizationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
    return invitation


def _inviter_covers(repo: PgRepo, invitation: dict) -> bool:
    """L'invitant doit toujours pouvoir administrer l'hôtel visé."""
    inviter_id = invitation.get("invited_by")
    if inviter_id is None:
        return False
    inviter = repo.get_user_by_id(inviter_id)
    if inviter is None or (inviter.get("status") or access.STATUS_ACTIVE) != access.STATUS_ACTIVE:
        return False
    if access.is_platform_admin(inviter):
        return True
    return (
        inviter.get("org_id") == invitation["org_id"]
        and inviter.get("org_role") == access.ORG_ROLE_ADMIN
    )


@router.get("/{token}")
def open_invitation(token: str, repo: PgRepo = Depends(get_repo)):
    invitation = _load(repo, token)
    org = repo.get_org(invitation["org_id"]) or {}
    kind = invitation.get("kind") or invitations.KIND_EXTERNAL
    # `email` est le **login du compte** avec lequel la personne se connectera
    # (adresse professionnelle d'un salarié, ou son propre e-mail pour un externe).
    return {
        "email": invitation["email"],
        "kind": kind,
        "login": invitation.get("login") or invitation["email"],
        "full_name": invitation.get("full_name") or "",
        "organization": {"id": org.get("id"), "name": org.get("name")},
        "permissions": list(invitation.get("permissions") or []),
        "expires_at": invitation.get("expires_at"),
    }


@router.post("/{token}/accept", status_code=201)
def accept_invitation(
    token: str,
    body: AcceptRequest,
    repo: PgRepo = Depends(get_repo),
):
    invitation = _load(repo, token)
    if not _inviter_covers(repo, invitation):
        raise HTTPException(
            status_code=403,
            detail="L'autorisation de la personne qui t'a invité n'est plus valable.",
        )

    error = validation.password_error(body.password)
    if error:
        raise HTTPException(status_code=422, detail=error)

    full_name = (body.full_name or "").strip() or invitation.get("full_name") or ""
    permissions = [
        value
        for value in (invitation.get("permissions") or [])
        if value in access.DELEGABLE_PERMISSIONS
    ]
    # Durée d'accès d'un **collaborateur externe** : l'échéance est calculée
    # **maintenant**, au moment de l'activation (jamais à la création). Pour un
    # salarié (aucune durée), l'échéance reste nulle : accès sans terme.
    access_expires_at = invitations.access_expiry(
        invitation.get("duration_days") or 0,
        invitation.get("duration_months") or 0,
    )

    try:
        created = repo.accept_invitation(
            token_hash=mailer.hash_token(token),
            email=invitation["email"],
            password_hash=hash_password(body.password),
            full_name=full_name,
            mailbox_ids=list(invitation.get("mailbox_ids") or []),
            access_expires_at=access_expires_at,
        )
    except psycopg2.errors.UniqueViolation:
        # L'adresse a été rattachée à un compte entre l'invitation et l'activation.
        raise HTTPException(
            status_code=409,
            detail="Cette adresse a déjà un compte Pierre. Utilise « mot de passe oublié ».",
        )
    except OrgArchived:
        # L'organisation a été archivée dans l'intervalle : la consommation du
        # jeton est annulée (aucun compte créé, le lien reste non consommé).
        raise HTTPException(
            status_code=409,
            detail="Cette organisation est archivée : l'activation est suspendue.",
        )

    if created is None:
        # Le jeton a été consommé par une validation concurrente.
        raise HTTPException(status_code=409, detail="Cette invitation vient d'être utilisée.")

    created["permissions"] = permissions
    token_value = create_access_token(created)
    return {
        "access_token": token_value,
        "token_type": "bearer",
        "user": public_user(session_user(repo, created)),
    }
