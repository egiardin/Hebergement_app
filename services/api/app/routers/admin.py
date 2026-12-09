"""Section 4 — Admin & Impersonation."""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import PgRepo
from ..deps import get_repo, require_admin
from ..security import create_access_token, hash_password, impersonation_expires_minutes

router = APIRouter()

# Adresse e-mail suffisamment stricte pour un login Workspace (pas de RFC complète).
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PASSWORD_MIN_LENGTH = 8


class NewUser(BaseModel):
    email: str
    password: str
    full_name: str
    mailbox_ids: list[int] = Field(default_factory=list)


class MailboxGrants(BaseModel):
    mailbox_ids: list[int] = Field(default_factory=list)


@router.get("/organizations")
def list_organizations(
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    return repo.list_orgs_with_stats(days=7)


@router.post("/impersonate/{org_id}")
def impersonate(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    org = repo.get_org(org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Organisation introuvable.")

    minutes = impersonation_expires_minutes()
    token = create_access_token(
        user,
        org_id=org_id,
        impersonating=True,
        expires_minutes=minutes,
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": minutes * 60,
        "impersonating": True,
        "org": {
            "id": org["id"],
            "name": org["name"],
            "domain": org["domain"],
            "plan": org["plan"],
        },
    }


# --- Droits d'accès par boîte (Lot 8) -------------------------------------
# Un login d'organisation ne voit que les boîtes qui lui sont rattachées ; sans
# rattachement, il est propriétaire et voit toutes les boîtes de son organisation.


def _org(repo: PgRepo, org_id: int) -> dict:
    org = repo.get_org(org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Organisation introuvable.")
    return org


def _grantable(repo: PgRepo, org_id: int, mailbox_ids: list[int]) -> list[int]:
    """Valide que les boîtes visées appartiennent bien à l'organisation."""
    allowed = {mailbox["id"] for mailbox in repo.list_org_mailboxes(org_id)}
    wanted = sorted(set(mailbox_ids))
    if any(mailbox_id not in allowed for mailbox_id in wanted):
        raise HTTPException(
            status_code=422,
            detail="Une adresse ne fait pas partie de cette organisation.",
        )
    return wanted


@router.get("/organizations/{org_id}/access")
def organization_access(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """État des accès d'une organisation : logins, boîtes et rattachements."""
    org = _org(repo, org_id)
    return {
        "organization": {"id": org["id"], "name": org["name"], "domain": org["domain"]},
        "mailboxes": repo.list_org_mailboxes(org_id),
        "users": repo.list_org_users(org_id),
    }


@router.post("/organizations/{org_id}/users", status_code=201)
def create_organization_user(
    org_id: int,
    body: NewUser,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Crée un login rattaché à une organisation, avec ses adresses autorisées."""
    _org(repo, org_id)
    email = body.email.strip().lower()
    if not EMAIL_PATTERN.match(email):
        raise HTTPException(status_code=422, detail="L’adresse e-mail est invalide.")
    if len(body.password) < PASSWORD_MIN_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"Le mot de passe doit faire au moins {PASSWORD_MIN_LENGTH} caractères.",
        )
    full_name = body.full_name.strip()
    if not full_name:
        raise HTTPException(status_code=422, detail="Le nom complet est requis.")
    if repo.get_user_by_email(email) is not None:
        raise HTTPException(status_code=409, detail="Cette adresse e-mail est déjà utilisée.")

    mailbox_ids = _grantable(repo, org_id, body.mailbox_ids)
    created = repo.create_user(org_id, email, hash_password(body.password), full_name, "client")
    if mailbox_ids:
        repo.set_user_mailboxes(created["id"], mailbox_ids)
    return {**created, "mailbox_ids": mailbox_ids}


@router.put("/users/{user_id}/mailboxes")
def set_user_mailboxes(
    user_id: int,
    body: MailboxGrants,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Remplace les adresses autorisées d'un login (liste vide = propriétaire)."""
    target = repo.get_user_by_id(user_id)
    if target is None or target.get("org_id") is None:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
    mailbox_ids = _grantable(repo, target["org_id"], body.mailbox_ids)
    repo.set_user_mailboxes(user_id, mailbox_ids)
    return {"id": user_id, "mailbox_ids": mailbox_ids}
