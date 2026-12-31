"""Service métier « Organisations » — console Administration Pierre.

Ce module porte **toute** la logique d'administration des organisations. Les
routes HTTP (`routers/admin.py`) n'en sont qu'une **traduction** (corps JSON →
appel, `OrganizationError` → `HTTPException`), et le futur outil MCP
(`onboard_client`, lot 7) le réutilisera **sans passer par HTTP**. Une seule
implémentation, donc, pour trois appelants : l'interface, l'API et l'agent.

Pierre est modélisée comme une **organisation ordinaire** : ce service ne
distingue aucune organisation « spéciale ». Le même login Enzo cumule les
opérations globales (`admin.global`) et l'accès à sa **boîte attribuée** dans
l'organisation Pierre — deux choses indépendantes.

------------------------------------------------------------------------------
Entrées / sorties
------------------------------------------------------------------------------
Toutes les fonctions prennent :

* ``repo``  : un dépôt (`PgRepo`, ou un double en test) exposant les méthodes
  d'organisation et d'invitation ;
* ``actor`` : la **session** de l'appelant (dict : ``id``, ``role``,
  ``impersonating``…) telle que produite par ``deps.get_current_user``.

et renvoient des dicts **sérialisables** (déjà mis en forme pour l'API) :
``{"id", "name", "domain", "plan", "status", "archived_at"}`` pour une
organisation, plus la charge propre à chaque opération.

------------------------------------------------------------------------------
Permissions
------------------------------------------------------------------------------
Chaque fonction exige ``admin.global`` (admin Pierre **en session normale**,
jamais une session d'assistance) : ``access.is_platform_admin(actor)``. La
vérification est faite **ici**, pas dans le routeur, pour que le futur MCP en
hérite.

------------------------------------------------------------------------------
États
------------------------------------------------------------------------------
* Organisation : ``active`` (défaut) ou ``archived``. L'**archivage est
  réversible** et n'efface rien (comptes, boîtes, droits, historiques). Une
  organisation archivée reste **lisible** mais n'accepte plus de nouvelle
  invitation tant qu'elle n'est pas réactivée. ``archive``/``reactivate`` sont
  **idempotents** (rejouer une transition déjà faite ne change rien).
* Invitation : ``pending`` (seul état produit ici) — l'activation et les états
  ``consumed``/``revoked``/``expired`` vivent dans ``routers/invitations.py``.

------------------------------------------------------------------------------
Journalisation
------------------------------------------------------------------------------
Chaque écriture est journalisée dans ``access_audit`` (**acteur, organisation,
action, horodatage** ; aucun jeton ni secret) : ``organization_created``,
``organization_updated``, ``organization_archived``, ``organization_reactivated``
et, via le dépôt, ``invitation_created``.

------------------------------------------------------------------------------
Erreurs
------------------------------------------------------------------------------
``OrganizationError(status, detail)`` — le ``status`` reprend la sémantique HTTP
pour une traduction directe :

* **403** : l'appelant n'est pas admin Pierre (session normale) ;
* **404** : organisation introuvable ;
* **409** : domaine déjà pris, organisation archivée à l'invitation, ou
  invitation déjà en attente pour l'adresse ;
* **422** : nom vide, domaine invalide, formule inconnue, e-mail invalide.
"""
from __future__ import annotations

from .. import access, mailer, validation
from ..db import InvitationConflict, OrgArchived, OrgConflict

# --- États et constantes ---------------------------------------------------
ORG_ACTIVE = "active"
ORG_ARCHIVED = "archived"
ORG_STATES: tuple[str, ...] = (ORG_ACTIVE, ORG_ARCHIVED)

# Formules d'organisation (contrainte CHECK de `organizations.plan`).
PLANS: tuple[str, ...] = ("heberge", "analyse")

INVITATION_PENDING = "pending"

# Motifs lisibles du **verrouillage du domaine** (pour l'interface et l'API) :
# le domaine est indexé sur le site, les boîtes et les mesures historiques ; le
# changer orphelinerait ces dépendances.
DOMAIN_DEPENDENCY_LABELS = {
    "sites": "un site web rattaché",
    "mailboxes": "des boîtes e-mail",
    "measurements": "des mesures d'audience historiques",
}


class OrganizationError(Exception):
    """Erreur métier destinée à l'appelant (routeur HTTP ou futur MCP)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --- Garde et validation ---------------------------------------------------
def _require_platform_admin(actor: dict) -> None:
    if not access.is_platform_admin(actor):
        raise OrganizationError(403, "Accès réservé à l'administration Pierre.")


def _organization(repo, org_id: int) -> dict:
    org = repo.get_org(org_id)
    if org is None:
        raise OrganizationError(404, "Organisation introuvable.")
    return org


def _identity(name: str, domain: str, plan: str) -> tuple[str, str, str]:
    """Nom + domaine + formule normalisés, ou ``OrganizationError(422)``."""
    name = (name or "").strip()
    if not name:
        raise OrganizationError(422, "Le nom de l'organisation est requis.")
    domain = validation.normalize_domain(domain)
    error = validation.domain_error(domain)
    if error:
        raise OrganizationError(422, error)
    if plan not in PLANS:
        raise OrganizationError(422, "Formule invalide (heberge ou analyse).")
    return name, domain, plan


def organization_json(org: dict) -> dict:
    """Vue publique d'une organisation (état compris, jamais de secret)."""
    return {
        "id": org["id"],
        "name": org["name"],
        "domain": org["domain"],
        "plan": org["plan"],
        "status": org.get("status") or ORG_ACTIVE,
        "archived_at": org.get("archived_at"),
    }


# --- Lecture ---------------------------------------------------------------
def domain_lock_reasons(repo, org_id: int, domain: str) -> list[str]:
    """Raisons (lisibles) qui **lient une organisation à son domaine**.

    Le domaine d'une organisation qui porte un site, des boîtes ou des mesures
    historiques ne peut pas être changé : ces dépendances sont indexées sur le
    domaine et deviendraient orphelines. Liste vide = changement autorisé.
    """
    counts = repo.org_domain_dependencies(org_id, domain)
    return [
        label for key, label in DOMAIN_DEPENDENCY_LABELS.items() if counts.get(key)
    ]


def list_organizations(repo, actor: dict, days: int = 7) -> list[dict]:
    """Liste administrable : identité, **état** et statistiques d'usage.

    Entrées : ``actor`` (admin.global) ; ``days`` (fenêtre des hits, 7 par défaut).
    Sortie  : ``[{id, name, domain, plan, status, archived_at, mailbox_count,
    hits_7d, domain_locked, domain_lock_reasons}]`` — le domaine verrouillé est
    signalé à l'interface avec ses motifs.
    """
    _require_platform_admin(actor)
    rows = []
    for org in repo.list_orgs_with_stats(days=days):
        reasons = domain_lock_reasons(repo, org["id"], org["domain"])
        rows.append(
            {
                **organization_json(org),
                "mailbox_count": org.get("mailbox_count", 0),
                "hits_7d": org.get("hits_7d", 0),
                "domain_locked": bool(reasons),
                "domain_lock_reasons": reasons,
            }
        )
    return rows


def get_organization(repo, actor: dict, org_id: int) -> dict:
    """Vue détaillée d'une organisation (état compris). Erreur 404 si absente."""
    _require_platform_admin(actor)
    return organization_json(_organization(repo, org_id))


# --- Écriture --------------------------------------------------------------
def create_organization(repo, actor: dict, *, name: str, domain: str, plan: str) -> dict:
    """Crée une organisation (état ``active``).

    Le **créateur ne reçoit aucun rattachement automatique** : ni compte, ni
    boîte. L'accès se donne ensuite, explicitement, par invitation ou désignation.

    Erreurs : 422 (nom/domaine/formule), 409 (domaine déjà pris).
    """
    _require_platform_admin(actor)
    name, domain, plan = _identity(name, domain, plan)
    try:
        org = repo.create_org(name=name, domain=domain, plan=plan, actor_user_id=actor["id"])
    except OrgConflict:
        raise OrganizationError(409, "Ce domaine est déjà rattaché à une organisation.")
    return organization_json(org)


def update_organization(
    repo, actor: dict, org_id: int, *, name: str, domain: str, plan: str
) -> dict:
    """Modifie l'identité d'une organisation (nom, domaine, formule).

    **Le nom et la formule restent modifiables** ; le **domaine** ne l'est que
    si l'organisation n'a aucune dépendance (site, boîtes, mesures). Sinon la
    modification est refusée (**409**) pour ne pas orpheliner l'historique.

    Erreurs : 404 (introuvable), 422 (entrée invalide), 409 (domaine déjà pris
    par une **autre** organisation, ou domaine verrouillé par des dépendances).
    """
    _require_platform_admin(actor)
    current = _organization(repo, org_id)
    name, domain, plan = _identity(name, domain, plan)
    if domain != current["domain"]:
        reasons = domain_lock_reasons(repo, org_id, current["domain"])
        if reasons:
            raise OrganizationError(
                409,
                "Le domaine est verrouillé : cette organisation a "
                + ", ".join(reasons)
                + ". Tu peux modifier le nom et la formule, mais pas le domaine.",
            )
    try:
        org = repo.update_org(
            org_id=org_id, name=name, domain=domain, plan=plan, actor_user_id=actor["id"]
        )
    except OrgConflict:
        raise OrganizationError(409, "Ce domaine est déjà rattaché à une autre organisation.")
    except KeyError:
        raise OrganizationError(404, "Organisation introuvable.")
    return organization_json(org)


def archive_organization(repo, actor: dict, org_id: int) -> dict:
    """Archive une organisation — **réversible**, rien n'est supprimé.

    Idempotent : archiver une organisation déjà archivée ne change rien.
    Erreurs : 404 (introuvable).
    """
    _require_platform_admin(actor)
    org = _organization(repo, org_id)
    if (org.get("status") or ORG_ACTIVE) == ORG_ARCHIVED:
        return organization_json(org)
    return organization_json(
        repo.set_org_status(org_id, ORG_ARCHIVED, actor_user_id=actor["id"])
    )


def reactivate_organization(repo, actor: dict, org_id: int) -> dict:
    """Réactive une organisation archivée (retour à ``active``).

    Idempotent : réactiver une organisation déjà active ne change rien.
    Erreurs : 404 (introuvable).
    """
    _require_platform_admin(actor)
    org = _organization(repo, org_id)
    if (org.get("status") or ORG_ACTIVE) == ORG_ACTIVE:
        return organization_json(org)
    return organization_json(
        repo.set_org_status(org_id, ORG_ACTIVE, actor_user_id=actor["id"])
    )


def _grantable_mailboxes(repo, org_id: int, mailbox_ids) -> list[int]:
    """Valide que les boîtes visées appartiennent bien à l'organisation."""
    allowed = {mailbox["id"] for mailbox in repo.list_org_mailboxes(org_id)}
    wanted = sorted(set(mailbox_ids or []))
    if any(mailbox_id not in allowed for mailbox_id in wanted):
        raise OrganizationError(422, "Une adresse ne fait pas partie de cette organisation.")
    return wanted


def _permissions(wanted) -> list[str]:
    """Permissions délégables demandées, ou toutes par défaut (jamais `hotel.manage`)."""
    if wanted is None:
        return list(access.DELEGABLE_PERMISSIONS)
    unknown = sorted(set(wanted) - set(access.DELEGABLE_PERMISSIONS))
    if unknown:
        raise OrganizationError(422, f"Droits inconnus : {', '.join(unknown)}.")
    return sorted(set(wanted))


def ensure_invitable(repo, org_id: int) -> dict:
    """Contrôle **central** d'état avant toute invitation ou activation.

    Une organisation archivée n'accepte **ni création ni renvoi** d'invitation,
    **ni activation** d'un lien déjà émis, quel que soit le parcours (console
    Pierre, « Gérer mon hôtel », assistance). Renvoie l'organisation si elle est
    active.

    Erreurs : 404 (introuvable), 409 (archivée).
    """
    org = _organization(repo, org_id)
    if (org.get("status") or ORG_ACTIVE) == ORG_ARCHIVED:
        raise OrganizationError(
            409, "Cette organisation est archivée : réactive-la avant d'inviter."
        )
    return org


def invite_member(
    repo,
    actor: dict,
    org_id: int,
    *,
    email: str,
    full_name: str = "",
    permissions: list[str] | None = None,
    mailbox_ids: list[int] | None = None,
    org_role: str = access.ORG_ROLE_MEMBER,
) -> dict:
    """Invite un compte d'organisation — **le client choisit son mot de passe**.

    Un seul circuit pour la console Pierre, l'API et le futur MCP : jeton à
    **usage unique**, expirant, stocké **haché**. Le lien d'activation part par le
    **canal d'envoi** (`mailer.deliver` : boîte de capture ou SMTP) et n'est
    **jamais renvoyé à l'opérateur**, qui ne voit que le **statut d'envoi**.

    ``org_role='admin'`` désigne un administrateur d'hôtel (aucune permission
    stockée : les droits dérivent du rôle) ; ``member`` reçoit les permissions
    délégables demandées (toutes par défaut). Les boîtes visées doivent
    appartenir à l'organisation.

    Erreurs : 403 (pas admin Pierre), 404 (organisation introuvable), 409
    (organisation archivée, adresse déjà prise, invitation déjà en attente), 422
    (e-mail, rôle, permission ou adresse invalide).
    """
    _require_platform_admin(actor)
    org = ensure_invitable(repo, org_id)
    if org_role not in (access.ORG_ROLE_ADMIN, access.ORG_ROLE_MEMBER):
        raise OrganizationError(422, "Rôle d'hôtel invalide.")

    email = validation.normalize_email(email)
    error = validation.email_error(email)
    if error:
        raise OrganizationError(422, error)
    if repo.get_user_by_email(email) is not None:
        raise OrganizationError(409, "Cette adresse a déjà un compte Pierre.")

    allowed = _grantable_mailboxes(repo, org_id, mailbox_ids)
    # Un administrateur d'hôtel tire tous ses droits de son rôle : on ne stocke
    # aucune permission pour lui (invariant « droits dérivés du rôle »).
    stored_permissions = (
        [] if org_role == access.ORG_ROLE_ADMIN else _permissions(permissions)
    )

    token, token_hash = mailer.issue_token()
    expires_at = mailer.invitation_expiry()
    try:
        created = repo.create_invitation(
            org_id=org_id,
            email=email,
            token_hash=token_hash,
            permissions=stored_permissions,
            mailbox_ids=allowed,
            expires_at=expires_at,
            invited_by=actor["id"],
            full_name=(full_name or "").strip(),
            org_role=org_role,
        )
    except InvitationConflict:
        raise OrganizationError(409, "Une invitation est déjà en attente pour cette adresse.")
    except OrgArchived:
        # Archivage validé par une transaction concurrente entre le pré-contrôle
        # et l'écriture : la création est annulée (aucune invitation écrite).
        raise OrganizationError(
            409, "Cette organisation est archivée : réactive-la avant d'inviter."
        )

    url = mailer.invitation_url(token)
    subject, message = mailer.invitation_email(org["name"], url, expires_at)
    # Expéditeur **résolu côté serveur à partir de l'organisation** : l'invitation
    # du premier admin comme celle d'un membre part sous l'expéditeur autorisé de
    # **cette** organisation (hôtel non activé : expéditeur historique).
    delivery = mailer.deliver(repo, email, subject, message, sender=mailer.sender_for_org(org))
    repo.mark_invitation_delivery(created["id"], delivery.status, delivery.error)

    # Aucun secret d'activation dans la réponse : le jeton/lien reste dans le
    # canal d'envoi. L'opérateur ne voit que le statut d'envoi.
    return {
        "id": created["id"],
        "email": created["email"],
        "full_name": created.get("full_name") or "",
        "org_role": org_role,
        "permissions": stored_permissions,
        "mailbox_ids": allowed,
        "state": INVITATION_PENDING,
        "expires_at": expires_at,
        "delivery": delivery.as_dict(),
    }


def invite_admin(
    repo,
    actor: dict,
    org_id: int,
    *,
    email: str,
    full_name: str = "",
) -> dict:
    """Invite l'**administrateur** d'une organisation (premier admin).

    Raccourci de :func:`invite_member` avec ``org_role='admin'`` et **aucun**
    rattachement de boîte : l'invité n'administre pas les boîtes par défaut. Le
    jeton/lien reste dans le canal d'envoi (seul le statut est renvoyé).
    """
    return invite_member(
        repo,
        actor,
        org_id,
        email=email,
        full_name=full_name,
        permissions=[],
        mailbox_ids=[],
        org_role=access.ORG_ROLE_ADMIN,
    )
