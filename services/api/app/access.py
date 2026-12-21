"""Catalogue des permissions et résolution des droits — « Comptes et permissions hôtel ».

Trois niveaux sont distingués, volontairement indépendants les uns des autres :

- **admin Pierre** : `role = 'admin'` sans impersonation. Accès global.
- **admin d'hôtel** : `role = 'client'` + `org_role = 'admin'`. Tous les droits de
  son organisation, y compris « Gérer mon hôtel » (délégation).
- **membre d'hôtel** : les seuls droits **explicitement** accordés (`user_permissions`).

Le rôle d'hôtel n'est **jamais** déduit du nom, de l'adresse e-mail ni du nombre
de boîtes attribuées : il est désigné (admin Pierre) ou accordé (délégation), et
seul le serveur en décide.

Ce module est la **source unique** des noms de permissions : les routeurs, la
migration SQL et l'interface lisent les mêmes constantes.
"""
from __future__ import annotations

from typing import Iterable, Mapping

# --- Permissions -----------------------------------------------------------
# Lecture des données
DASHBOARD_READ = "dashboard.read"
ANALYTICS_READ = "analytics.read"
DOCUMENTS_READ = "documents.read"
# Messagerie : lire / envoyer / gérer (messages, réglages, filtres, libellés)
MAIL_READ = "mail.read"
MAIL_SEND = "mail.send"
MAIL_MANAGE = "mail.manage"
# Administration de l'hôtel (« Gérer mon hôtel ») : inviter, régler, révoquer.
HOTEL_MANAGE = "hotel.manage"

# Permissions qu'un admin d'hôtel peut déléguer à un membre. `hotel.manage` en
# est exclu : la délégation de l'administration d'hôtel se fait par désignation.
DELEGABLE_PERMISSIONS: tuple[str, ...] = (
    DASHBOARD_READ,
    ANALYTICS_READ,
    DOCUMENTS_READ,
    MAIL_READ,
    MAIL_SEND,
    MAIL_MANAGE,
)

# Toutes les permissions persistables (membre ou admin d'hôtel).
ALL_PERMISSIONS: tuple[str, ...] = DELEGABLE_PERMISSIONS + (HOTEL_MANAGE,)

# Permissions jamais stockées : elles découlent du rôle (admin Pierre).
PLATFORM_PERMISSION = "admin.global"

# --- Rôles -----------------------------------------------------------------
ROLE_PLATFORM_ADMIN = "admin"
ROLE_CLIENT = "client"

ORG_ROLE_ADMIN = "admin"
ORG_ROLE_MEMBER = "member"

STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"

# Modules du Workspace et permission qui les ouvre : l'interface en dérive son
# menu (le menu n'est qu'une **représentation** des droits renvoyés par l'API).
MODULES: tuple[dict[str, str], ...] = (
    {"key": "dashboard", "path": "/dashboard", "permission": DASHBOARD_READ},
    {"key": "messagerie", "path": "/messagerie", "permission": MAIL_READ},
    {"key": "analytics", "path": "/analytics", "permission": ANALYTICS_READ},
    {"key": "documents", "path": "/documents", "permission": DOCUMENTS_READ},
    {"key": "hotel", "path": "/mon-hotel", "permission": HOTEL_MANAGE},
)

# Modules **réellement livrés** par l'interface : une route React existe pour
# leur `path` (voir `services/web/src/App.jsx`). Les autres entrées de `MODULES`
# (Analytics, Documents) restent des **droits** servis par l'API, mais leur écran
# n'existe pas encore : la page d'arrivée ne doit **jamais** y renvoyer, sinon le
# navigateur boucle sur la route catch-all. Le menu, lui, ignore déjà une clé non
# livrée (voir `destinationsFromModules`).
DELIVERED_MODULES: frozenset[str] = frozenset({"dashboard", "messagerie", "hotel"})

ADMIN_SECTION = {"key": "admin", "path": "/admin", "permission": PLATFORM_PERMISSION}

# Raccourcis d'affichage pour le catalogue renvoyé à l'interface (« Gérer mon hôtel »).
PERMISSION_LABELS: dict[str, str] = {
    DASHBOARD_READ: "Consulter le Dashboard",
    ANALYTICS_READ: "Consulter le résumé Analytics",
    DOCUMENTS_READ: "Consulter les documents (PDF)",
    MAIL_READ: "Lire les messages",
    MAIL_SEND: "Écrire et envoyer des messages",
    MAIL_MANAGE: "Gérer les messages et les réglages",
    HOTEL_MANAGE: "Gérer mon hôtel",
}


def catalog() -> list[dict[str, str]]:
    """Catalogue des permissions délégables, dans l'ordre d'affichage."""
    return [
        {"key": key, "label": PERMISSION_LABELS.get(key, key)}
        for key in DELEGABLE_PERMISSIONS
    ]


def is_platform_admin(user: Mapping | None) -> bool:
    """Admin Pierre opérant en session normale (jamais une session d'assistance)."""
    if not user:
        return False
    return user.get("role") == ROLE_PLATFORM_ADMIN and not user.get("impersonating")


def is_impersonation(user: Mapping | None) -> bool:
    return bool(user) and bool(user.get("impersonating"))


def is_hotel_admin(user: Mapping | None) -> bool:
    """Admin d'un établissement : rôle client + rattachement à une organisation."""
    if not user:
        return False
    return (
        user.get("org_role") == ORG_ROLE_ADMIN
        and user.get("org_id") is not None
        and user.get("role") in (ROLE_CLIENT, ROLE_PLATFORM_ADMIN)
    )


def can_manage_hotel(user: Mapping | None) -> bool:
    """Un admin d'hôtel, un admin Pierre ou une assistance bornée à un hôtel."""
    if not user:
        return False
    if is_platform_admin(user) or is_impersonation(user):
        return True
    return is_hotel_admin(user)


def permissions_for(user: Mapping | None, granted: Iterable[str] = ()) -> list[str]:
    """Droits effectifs : rôle d'abord, rattachements explicites pour un membre.

    - admin Pierre (session normale) et admin d'hôtel : toutes les permissions ;
    - assistance (impersonation) : toutes les permissions de l'hôtel, mais **pas**
      l'administration globale (voir `is_platform_admin`, qui la refuse) ;
    - membre : strictement les permissions stockées, filtrées sur le catalogue.

    `granted` porte les permissions stockées relues en base. S'il est omis, on
    retombe sur la clé `permissions` déjà présente sur `user` (session résolue) —
    ainsi `permissions_for` accepte la même forme que `has_permission`/`modules_for`.
    """
    if not user:
        return []
    if is_platform_admin(user) or can_manage_hotel(user):
        return list(ALL_PERMISSIONS)
    stored = list(granted) or list(user.get("permissions") or [])
    allowed = set(ALL_PERMISSIONS)
    return sorted({value for value in stored if value in allowed})


def has_permission(user: Mapping | None, permission: str) -> bool:
    """Test unitaire, sur les droits **déjà résolus** portés par la session."""
    if permission == PLATFORM_PERMISSION:
        return is_platform_admin(user)
    if not user:
        return False
    return permission in (user.get("permissions") or [])


def delegable(actor: Mapping | None, wanted: Iterable[str]) -> list[str]:
    """Permissions que `actor` peut effectivement déléguer (jamais au-delà des siennes)."""
    if not actor:
        return []
    owned = set(actor.get("permissions") or [])
    return sorted({value for value in wanted if value in DELEGABLE_PERMISSIONS and value in owned})


def modules_for(user: Mapping | None) -> list[dict[str, str]]:
    """Modules autorisés, dans l'ordre d'affichage du menu (dérivés des droits serveur)."""
    if not user:
        return []
    allowed = [
        module for module in MODULES if has_permission(user, module["permission"])
    ]
    if is_platform_admin(user):
        allowed = list(MODULES)
    return allowed


def landing_path(user: Mapping | None) -> str | None:
    """Première page autorisée **réellement livrée** (écran d'arrivée après connexion).

    Un droit dont l'écran n'existe pas encore (Analytics, Documents) ouvre bien la
    permission correspondante, mais ne peut pas servir de page d'arrivée : on rend
    alors `None`, et l'interface affiche l'écran « aucun module disponible » plutôt
    que de renvoyer vers une route inexistante.
    """
    if not user:
        return None
    if is_platform_admin(user):
        return "/dashboard"
    for module in modules_for(user):
        if module["key"] in DELIVERED_MODULES:
            return module["path"]
    return None
