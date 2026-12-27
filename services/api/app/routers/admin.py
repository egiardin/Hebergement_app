"""Section 4 — Admin Pierre & Impersonation.

Ces routes sont réservées à l'**admin Pierre** en session normale
(`require_admin` = `require_platform_admin`) : une session d'assistance (Jetons
d'impersonation) en est **exclue**. C'est ici que Pierre désigne explicitement
le **premier administrateur d'un hôtel** (`org_role`), distinct des permissions
de données.

Créer un compte revient toujours à l'**inviter** : **le client choisit son mot
de passe** à l'activation, et l'opérateur ne voit que le **statut d'envoi**
(jamais le jeton ni le lien). Les rôles, permissions par module et boîtes d'un
membre se règlent sur le compte déjà créé (`/access`, `/org-role`).
"""
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import access
from ..db import PgRepo
from ..deps import get_mail_cipher, get_provisioner, get_repo, require_admin
from ..security import create_access_token, impersonation_expires_minutes
from ..services import mailboxes, organizations

router = APIRouter()

# Droits accordés par défaut à un membre créé par Pierre (jamais `hotel.manage`,
# qui relève d'une désignation d'administrateur d'hôtel).
DEFAULT_MEMBER_PERMISSIONS = list(access.DELEGABLE_PERMISSIONS)


class NewUser(BaseModel):
    email: str
    full_name: str
    mailbox_ids: list[int] = Field(default_factory=list)
    permissions: list[str] | None = None
    org_role: str = access.ORG_ROLE_MEMBER


class MailboxGrants(BaseModel):
    mailbox_ids: list[int] = Field(default_factory=list)


class AccessUpdate(BaseModel):
    permissions: list[str] = Field(default_factory=list)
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


class NewMailbox(BaseModel):
    """Création d'une boîte : **partie locale** seule (le domaine est côté serveur)."""

    local_part: str
    display_name: str = ""


class MailboxDelete(BaseModel):
    confirm: bool = False


class MailboxQuotaUpdate(BaseModel):
    quota: int | None = None


def _service(call):
    """Traduit une erreur métier du service en réponse HTTP explicite."""
    try:
        return call()
    except organizations.OrganizationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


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

    Le client choisit son mot de passe à l'activation. Le lien d'activation part
    par le **canal d'envoi** (boîte de capture ou SMTP) : la réponse ne porte
    **aucun secret**, seulement le **statut d'envoi**.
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
    """État des accès d'une organisation : logins, droits, boîtes, rôle d'hôtel.

    Chaque login porte ses **permissions explicites** (`permissions`, stockées)
    **et** ses **droits effectifs** (`effective_permissions`) : un membre se
    limite à ses droits explicites, un administrateur d'hôtel les dérive de son
    rôle. `catalog` liste les permissions délégables avec leurs libellés, pour
    que l'interface reflète exactement le catalogue serveur.
    """
    org = _org(repo, org_id)
    users = []
    for member in repo.list_org_users(org_id):
        granted = list(member.get("permissions") or [])
        users.append(
            {
                **member,
                "effective_permissions": access.permissions_for(
                    {
                        "role": member.get("role"),
                        "org_role": member.get("org_role"),
                        "org_id": org_id,
                        "permissions": granted,
                    },
                    granted,
                ),
            }
        )
    return {
        "organization": {"id": org["id"], "name": org["name"], "domain": org["domain"]},
        "mailboxes": repo.list_org_mailboxes(org_id),
        "catalog": access.catalog(),
        "permission_labels": access.PERMISSION_LABELS,
        "users": users,
    }


@router.post("/organizations/{org_id}/users", status_code=201)
def create_organization_user(
    org_id: int,
    body: NewUser,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Invite un compte d'organisation — **le client choisit son mot de passe**.

    Ancien point d'entrée de la console Pierre, désormais aligné sur le circuit
    d'**invitation** : l'opérateur ne choisit **aucun** mot de passe, un lien
    d'activation à usage unique part par le canal d'envoi. La réponse ne porte
    **aucun secret** — uniquement le **statut d'envoi**.

    `org_role: "admin"` désigne explicitement l'administrateur de l'hôtel ; le
    rôle par défaut est « membre ». Les boîtes visées doivent appartenir à
    l'organisation.
    """
    return _service(
        lambda: organizations.invite_member(
            repo,
            user,
            org_id,
            email=body.email,
            full_name=body.full_name,
            permissions=body.permissions,
            mailbox_ids=body.mailbox_ids,
            org_role=body.org_role,
        )
    )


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


@router.put("/users/{user_id}/access")
def set_user_permissions(
    user_id: int,
    body: AccessUpdate,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Règle les **permissions par module** et les boîtes d'un **membre**.

    Réutilise le même service que « Gérer mon hôtel » (`set_user_access`) : le
    remplacement est transactionnel et **journalisé** (`permissions_updated`).
    Les droits prennent effet à la requête suivante du membre, y compris sur une
    session déjà ouverte (les permissions sont relues en base à chaque requête).

    Les droits d'un administrateur d'hôtel **dérivent de son rôle** : on refuse
    de les régler ici (403) — il faut d'abord retirer son rôle. Les boîtes visées
    doivent appartenir à son organisation (422 sinon).
    """
    target = repo.get_user_by_id(user_id)
    if target is None or target.get("org_id") is None:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
    if (target.get("org_role") or access.ORG_ROLE_MEMBER) == access.ORG_ROLE_ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Les droits d'un administrateur d'hôtel dérivent de son rôle.",
        )
    permissions = _permissions(body.permissions)
    mailbox_ids = _grantable(repo, target["org_id"], body.mailbox_ids)
    updated = repo.set_user_access(
        user_id,
        permissions,
        mailbox_ids,
        actor_user_id=user["id"],
        action="permissions_updated",
    )
    return {**updated, "effective_now": True}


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


# --- Boîtes mail d'une organisation (console Pierre) ----------------------
# Pierre gère les boîtes de **toute** organisation, crée **au-delà** du quota
# (capacité `platform`) et est le **seul** à régler ce quota. Le domaine autorisé
# est résolu côté serveur : le formulaire ne fournit que la partie locale.


@router.get("/organizations/{org_id}/mailboxes")
def list_org_mailboxes(
    org_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Boîtes d'une organisation, leur **état** et l'**usage** « n sur quota »."""
    return _mailbox_service(lambda: mailboxes.list_mailboxes(repo, user, org_id))


@router.post("/organizations/{org_id}/mailboxes", status_code=201)
async def create_org_mailbox(
    org_id: int,
    body: NewMailbox,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
    cipher: Fernet = Depends(get_mail_cipher),
):
    """Crée une boîte dans une organisation (réservation atomique + provisionnement).

    L'adresse est construite **côté serveur** à partir de la partie locale et du
    domaine de l'organisation. Pierre n'est **jamais** borné par le quota ; la
    boîte compte toutefois dans l'usage. `409` si l'adresse est prise, `502` si
    Stalwart échoue (état explicite et reprenable).
    """
    return await _mailbox_service_async(
        lambda: mailboxes.create_mailbox(
            repo,
            provisioner,
            cipher,
            user,
            org_id,
            local_part=body.local_part,
            display_name=body.display_name,
        )
    )


@router.post("/organizations/{org_id}/mailboxes/{mailbox_id}/suspend")
async def suspend_org_mailbox(
    org_id: int,
    mailbox_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
):
    """Suspend une boîte : accès et envois bloqués, messages/rattachements conservés."""
    return await _mailbox_service_async(
        lambda: mailboxes.suspend_mailbox(repo, provisioner, user, mailbox_id, org_id=org_id)
    )


@router.post("/organizations/{org_id}/mailboxes/{mailbox_id}/reactivate")
async def reactivate_org_mailbox(
    org_id: int,
    mailbox_id: int,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
    cipher: Fernet = Depends(get_mail_cipher),
):
    """Réactive une boîte suspendue avec un **mot de passe neuf**."""
    return await _mailbox_service_async(
        lambda: mailboxes.reactivate_mailbox(
            repo, provisioner, cipher, user, mailbox_id, org_id=org_id
        )
    )


@router.post("/organizations/{org_id}/mailboxes/{mailbox_id}/delete")
async def delete_org_mailbox(
    org_id: int,
    mailbox_id: int,
    body: MailboxDelete,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
    provisioner=Depends(get_provisioner),
):
    """Supprime **définitivement** une boîte après **confirmation explicite** (`confirm`)."""
    return await _mailbox_service_async(
        lambda: mailboxes.delete_mailbox(
            repo, provisioner, user, mailbox_id, confirm=body.confirm, org_id=org_id
        )
    )


@router.put("/organizations/{org_id}/mailbox-quota")
def set_org_mailbox_quota(
    org_id: int,
    body: MailboxQuotaUpdate,
    user: dict = Depends(require_admin),
    repo: PgRepo = Depends(get_repo),
):
    """Règle le **nombre maximal de boîtes** d'une organisation (Pierre seul).

    `quota = null` referme le libre-service ; abaisser le quota sous l'usage
    courant ne touche pas les boîtes existantes.
    """
    return _mailbox_service(lambda: mailboxes.set_quota(repo, user, org_id, body.quota))
