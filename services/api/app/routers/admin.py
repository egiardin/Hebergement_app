"""Section 4 — Admin Pierre & Impersonation.

Ces routes sont réservées à l'**admin Pierre** en session normale
(`require_admin` = `require_platform_admin`) : une session d'assistance (Jetons
d'impersonation) en est **exclue**. C'est ici que Pierre désigne explicitement
le **premier administrateur d'un hôtel** (`org_role`), distinct des permissions
de données.

La création d'un compte et l'enregistrement de ses droits sont **une seule
transaction** (`create_user_with_access`) : elles réussissent ensemble ou sont
annulées ensemble.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import access, validation
from ..db import PgRepo
from ..deps import get_repo, require_admin
from ..security import create_access_token, hash_password, impersonation_expires_minutes
from ..services import organizations

router = APIRouter()

# Droits accordés par défaut à un membre créé par Pierre (jamais `hotel.manage`,
# qui relève d'une désignation d'administrateur d'hôtel).
DEFAULT_MEMBER_PERMISSIONS = list(access.DELEGABLE_PERMISSIONS)


class NewUser(BaseModel):
    email: str
    password: str
    full_name: str
    mailbox_ids: list[int] = Field(default_factory=list)
    permissions: list[str] | None = None
    org_role: str = access.ORG_ROLE_MEMBER


class MailboxGrants(BaseModel):
    mailbox_ids: list[int] = Field(default_factory=list)


class OrgRoleUpdate(BaseModel):
    org_role: str


class NewOrganization(BaseModel):
    name: str
    domain: str
    plan: str = "analyse"


class OrganizationUpdate(BaseModel):
    name: str
    domain: str
    plan: str


class AdminInvite(BaseModel):
    email: str
    full_name: str = ""


def _service(call):
    """Traduit une erreur métier du service en réponse HTTP explicite."""
    try:
        return call()
    except organizations.OrganizationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/organizations")
def list_organizations(
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    return _service(lambda: organizations.list_organizations(repo, user, days=7))


@router.post("/organizations", status_code=201)
def create_organization(
    body: NewOrganization,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Crée une organisation (hôtel, restaurant **ou Pierre elle-même**).

    Aucun compte ni rattachement n'est créé : le créateur ne reçoit **aucun**
    accès automatique. `409` si le domaine est déjà pris, `422` si l'entrée est
    invalide.
    """
    return _service(
        lambda: organizations.create_organization(
            repo, user, name=body.name, domain=body.domain, plan=body.plan
        )
    )


@router.put("/organizations/{org_id}")
def update_organization(
    org_id: int,
    body: OrganizationUpdate,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Modifie l'identité d'une organisation (nom, domaine, formule)."""
    return _service(
        lambda: organizations.update_organization(
            repo, user, org_id, name=body.name, domain=body.domain, plan=body.plan
        )
    )


@router.post("/organizations/{org_id}/archive")
def archive_organization(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Archive une organisation (**réversible**, rien n'est supprimé)."""
    return _service(lambda: organizations.archive_organization(repo, user, org_id))


@router.post("/organizations/{org_id}/reactivate")
def reactivate_organization(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Réactive une organisation archivée."""
    return _service(lambda: organizations.reactivate_organization(repo, user, org_id))


@router.post("/organizations/{org_id}/invitations", status_code=201)
def invite_organization_admin(
    org_id: int,
    body: AdminInvite,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Invite l'**administrateur** d'une organisation (premier admin).

    Le client choisit son mot de passe à l'activation. `invitation_url` n'est
    montré **qu'ici** (seule l'empreinte du jeton est stockée).
    """
    return _service(
        lambda: organizations.invite_admin(
            repo, user, org_id, email=body.email, full_name=body.full_name
        )
    )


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


# --- Droits d'accès par boîte et par module -------------------------------
# Un login d'organisation ne voit que les boîtes qui lui sont rattachées : une
# liste vide vaut **zéro boîte** (changement de sens par rapport à l'ancien
# « propriétaire », corrigé par la migration 003).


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


def _permissions(wanted: list[str] | None) -> list[str]:
    if wanted is None:
        return list(DEFAULT_MEMBER_PERMISSIONS)
    unknown = sorted(set(wanted) - set(access.DELEGABLE_PERMISSIONS))
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Droits inconnus : {', '.join(unknown)}.",
        )
    return sorted(set(wanted))


@router.get("/organizations/{org_id}/access")
def organization_access(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """État des accès d'une organisation : logins, droits, boîtes, rôle d'hôtel."""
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
    """Crée un compte d'hôtel **avec ses droits**, en une seule transaction.

    `org_role: "admin"` désigne explicitement le premier administrateur de
    l'hôtel (ou un suivant) ; le rôle par défaut est « membre ».
    """
    _org(repo, org_id)
    email = validation.normalize_email(body.email)
    error = validation.email_error(email)
    if error:
        raise HTTPException(status_code=422, detail=error)
    error = validation.password_error(body.password)
    if error:
        raise HTTPException(status_code=422, detail=error)
    full_name = (body.full_name or "").strip()
    if not full_name:
        raise HTTPException(status_code=422, detail="Le nom complet est requis.")
    if body.org_role not in (access.ORG_ROLE_ADMIN, access.ORG_ROLE_MEMBER):
        raise HTTPException(status_code=422, detail="Rôle d'hôtel invalide.")
    if repo.get_user_by_email(email) is not None:
        raise HTTPException(status_code=409, detail="Cette adresse e-mail est déjà utilisée.")

    mailbox_ids = _grantable(repo, org_id, body.mailbox_ids)
    # Un administrateur d'hôtel tire tous ses droits de son rôle : on ne stocke
    # aucune permission pour lui (invariant « droits dérivés du rôle »).
    permissions = (
        [] if body.org_role == access.ORG_ROLE_ADMIN else _permissions(body.permissions)
    )

    created = repo.create_user_with_access(
        org_id=org_id,
        email=email,
        password_hash=hash_password(body.password),
        full_name=full_name,
        role=access.ROLE_CLIENT,
        permissions=permissions,
        mailbox_ids=mailbox_ids,
        org_role=body.org_role,
        actor_user_id=user["id"],
    )
    return {
        "id": created["id"],
        "email": created["email"],
        "full_name": created["full_name"],
        "role": created["role"],
        "org_role": created.get("org_role"),
        "permissions": permissions,
        "mailbox_ids": mailbox_ids,
    }


@router.put("/users/{user_id}/mailboxes")
def set_user_mailboxes(
    user_id: int,
    body: MailboxGrants,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Remplace les adresses autorisées d'un login. Liste vide = **zéro boîte**."""
    target = repo.get_user_by_id(user_id)
    if target is None or target.get("org_id") is None:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
    mailbox_ids = _grantable(repo, target["org_id"], body.mailbox_ids)
    repo.set_user_access(user_id, repo.list_user_permissions(user_id), mailbox_ids,
                         actor_user_id=user["id"], action="mailboxes_updated")
    return {"id": user_id, "mailbox_ids": mailbox_ids}


@router.put("/users/{user_id}/org-role")
def set_org_role(
    user_id: int,
    body: OrgRoleUpdate,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Désigne ou retire un **administrateur d'hôtel** (admin Pierre uniquement).

    Protège contre la suppression accidentelle du **dernier** administrateur :
    retirer le rôle d'admin au dernier admin d'un hôtel est refusé (409).
    """
    if body.org_role not in (access.ORG_ROLE_ADMIN, access.ORG_ROLE_MEMBER):
        raise HTTPException(status_code=422, detail="Rôle d'hôtel invalide.")
    target = repo.get_user_by_id(user_id)
    if target is None or target.get("org_id") is None:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
    current = target.get("org_role") or access.ORG_ROLE_MEMBER
    if current == access.ORG_ROLE_ADMIN and body.org_role != access.ORG_ROLE_ADMIN:
        if repo.count_org_admins(target["org_id"]) <= 1:
            raise HTTPException(
                status_code=409,
                detail="Impossible de retirer le dernier administrateur de cet hôtel.",
            )
    result = repo.set_org_role(user_id, body.org_role, actor_user_id=user["id"])
    return {
        "id": result["id"],
        "email": result["email"],
        "org_id": result["org_id"],
        "org_role": result["org_role"],
    }
