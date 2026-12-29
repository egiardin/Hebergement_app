"""Invitations au Workspace — service métier des deux types d'invitation.

Depuis ce lot, une invitation de « Gérer mon hôtel » distingue deux profils :

* **salarié de l'hôtel** (`staff`) : on demande prénom, nom et **adresse
  personnelle** ; le **login** proposé est `prenom.nom@domaine-de-l-hôtel`, le
  **domaine étant résolu côté serveur** à partir de l'organisation autorisée.
  L'invitation part **uniquement vers l'adresse personnelle** ; le message
  rappelle le login professionnel, avec lequel la personne se connectera ;
* **collaborateur externe** (`external`) : son **adresse e-mail est à la fois la
  destination et le login**, et l'invitation **ne crée aucune boîte mail**. Sa
  durée d'accès (jours et/ou mois calendaires) **commence à l'activation**.

Ce module porte la logique **pure et partagée** (normalisation, dérivation du
login, durée, échéance) : les routeurs n'en sont qu'une traduction HTTP, et le
futur MCP pourra la réutiliser sans passer par HTTP.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone

from .. import validation

KIND_STAFF = "staff"
KIND_EXTERNAL = "external"
KINDS: tuple[str, ...] = (KIND_STAFF, KIND_EXTERNAL)

# Garde-fou : nombre de variantes d'homonymie essayées avant d'abandonner.
MAX_LOGIN_ATTEMPTS = 1000

# **Borne documentée** de la durée d'accès d'un **collaborateur externe** : environ
# deux ans. Les jours et les mois calendaires sont validés **ensemble** contre une
# même limite ; pour ce contrôle, un **mois compte pour 30 jours** (le calcul réel
# de l'échéance, lui, reste calendaire et borne le jour au dernier du mois cible).
MAX_ACCESS_DURATION_DAYS = 730


class InvitationError(Exception):
    """Erreur métier destinée à l'appelant (routeur HTTP ou futur MCP)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def normalize_kind(value: str | None) -> str:
    kind = (value or "").strip().lower()
    if kind not in KINDS:
        raise InvitationError(
            422, "Type d'invitation inconnu : « salarié » ou « externe »."
        )
    return kind


def duration_error(days: int, months: int) -> str | None:
    """Contrôle de la durée d'accès d'un **collaborateur externe**.

    Valide **ensemble** les jours et les mois calendaires : la durée doit être
    **positive** et ne pas dépasser `MAX_ACCESS_DURATION_DAYS` (~2 ans), les mois
    étant comptés pour 30 jours dans ce contrôle de borne. Renvoie un message
    lisible, ou `None` si la durée est valide."""
    if days < 0 or months < 0:
        return "La durée d'accès doit être positive."
    if days == 0 and months == 0:
        return (
            "Indique une durée positive : un nombre de jours, de mois calendaires, "
            "ou les deux."
        )
    if months * 30 + days > MAX_ACCESS_DURATION_DAYS:
        return (
            "La durée d'accès ne peut pas dépasser 2 ans "
            f"({MAX_ACCESS_DURATION_DAYS} jours, mois comptés 30 jours)."
        )
    return None


def add_months(start: datetime, months: int) -> datetime:
    """Ajoute `months` **mois calendaires** en bornant le jour au dernier du mois
    cible (31 janvier + 1 mois → 28/29 février)."""
    if months == 0:
        return start
    index = start.month - 1 + months
    year = start.year + index // 12
    month = index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return start.replace(year=year, month=month, day=day)


def access_expiry(
    days: int, months: int, start: datetime | None = None
) -> datetime | None:
    """Échéance d'accès d'un externe, calculée **à partir de l'activation**.

    Renvoie `None` quand aucune durée n'est demandée (accès sans terme)."""
    if not days and not months:
        return None
    base = start or datetime.now(timezone.utc)
    return add_months(base, months) + timedelta(days=days)


def login_available(repo, org_id: int, address: str) -> bool:
    """Un login est libre s'il n'est ni un compte existant, ni une invitation en
    attente pour cet hôtel (l'index unique partiel porte sur `(org_id, email)`)."""
    if repo.get_user_by_email(address) is not None:
        return False
    checker = getattr(repo, "has_pending_invitation_email", None)
    return not (checker is not None and checker(org_id, address))


def _next_free_local(repo, org_id: int, domain: str, base: str) -> str:
    candidate = base
    suffix = 1
    while not login_available(repo, org_id, f"{candidate}@{domain}"):
        suffix += 1
        if suffix > MAX_LOGIN_ATTEMPTS:
            raise InvitationError(409, "Impossible de dériver un login libre.")
        candidate = f"{base}{suffix}"
    return candidate


def suggest_login(
    repo, org_id: int, domain: str, *, desired_local: str = "", first_name: str = "", last_name: str = ""
) -> dict:
    """Login proposé pour un **salarié** : `{ local_part, login, adjusted }`.

    Résout les **accents** et les **noms composés** (normalisation), et, en cas
    d'**homonyme** (login déjà pris par un compte ou une invitation en attente),
    renvoie la variante libre **la plus proche** — l'admin peut alors corriger la
    partie avant le `@`."""
    wanted = (desired_local or "").strip().lower()
    if wanted:
        error = validation.login_local_error(wanted)
        if error:
            raise InvitationError(422, error)
        base = wanted
    else:
        base = validation.login_local_part(first_name, last_name)
        if not base:
            raise InvitationError(
                422, "Renseigne le prénom et le nom pour proposer un login."
            )
        error = validation.login_local_error(base)
        if error:
            raise InvitationError(422, "Prénom ou nom invalide pour construire un login.")
    local = _next_free_local(repo, org_id, domain, base)
    return {
        "local_part": local,
        "login": f"{local}@{domain}",
        "adjusted": local != base,
    }


def resolve_login(
    repo, org_id: int, domain: str, *, desired_local: str = "", first_name: str = "", last_name: str = ""
) -> str:
    """Login **complet** (`partie-locale@domaine`) retenu à la création d'une
    invitation de **salarié**.

    Quand l'admin a **explicitement** fixé la partie locale et qu'elle est déjà
    prise, on refuse (`409`) en proposant une variante libre : c'est à l'admin de
    corriger. Sans partie locale fournie, on dérive du nom et on suffixe
    automatiquement les homonymes."""
    if (desired_local or "").strip():
        wanted = desired_local.strip().lower()
        error = validation.login_local_error(wanted)
        if error:
            raise InvitationError(422, error)
        if not login_available(repo, org_id, f"{wanted}@{domain}"):
            free = _next_free_local(repo, org_id, domain, wanted)
            raise InvitationError(
                409,
                f"Le login « {wanted}@{domain} » est déjà pris. "
                f"Essaie « {free}@{domain} » (modifie la partie avant le @).",
            )
        return f"{wanted}@{domain}"
    base = validation.login_local_part(first_name, last_name)
    if not base:
        raise InvitationError(422, "Renseigne le prénom et le nom pour construire le login.")
    return f"{_next_free_local(repo, org_id, domain, base)}@{domain}"
