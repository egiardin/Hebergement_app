"""Service métier « Boîtes mail » — gestion par organisation (console Pierre **et**
« Gérer mon hôtel »).

Ce module porte **toute** la logique de gestion des boîtes : créer, suspendre,
réactiver, supprimer, régler le quota. Les routes HTTP (`routers/admin.py`,
`routers/hotel.py`) n'en sont qu'une **traduction** (corps JSON → appel,
`MailboxError` → `HTTPException`), et le futur outil MCP le réutilisera **sans
passer par HTTP**. Une seule implémentation, donc, pour trois appelants.

------------------------------------------------------------------------------
Droits et quotas
------------------------------------------------------------------------------
* **Admin Pierre** (session normale) : gère les boîtes de **toute** organisation
  et crée **au-delà** de son quota (capacité ``platform`` : jamais borné). Chaque
  boîte qu'il crée **compte** dans l'usage de l'organisation. **Lui seul** peut
  régler le quota.
* **Admin d'établissement** (ou **session d'assistance**) : gère les boîtes de
  **sa** propre organisation (capacité ``hotel``), bornée au quota. La création
  est refusée en **409** quand le quota est atteint ou **non réglé** (libre-service
  fermé).
* Une boîte **suspendue** occupe une place ; une création **en cours** en
  réserve une ; une **suppression** en libère une. L'usage est le nombre de lignes
  `mailboxes` de l'organisation, **tous états confondus**.
* Le **créateur d'une boîte ne reçoit aucun rattachement** : la boîte devient
  simplement disponible pour attribution depuis les écrans de gestion.

------------------------------------------------------------------------------
États d'une boîte (`mailboxes.state`)
------------------------------------------------------------------------------
``provisioning`` (place réservée, compte en cours de création) → ``active``
(service) ; ``suspended`` (suspendue : messages/rattachements conservés, accès et
envois bloqués) ; ``failed`` (provisionnement Stalwart en échec ou sans réponse :
place réservée, état **reprenable**).

------------------------------------------------------------------------------
Erreurs
------------------------------------------------------------------------------
``MailboxError(status, detail)`` — le ``status`` reprend la sémantique HTTP :

* **403** : appelant sans droit (membre, autre organisation, hors périmètre) ;
* **404** : organisation ou boîte introuvable ;
* **409** : quota atteint, libre-service fermé, adresse déjà utilisée,
  organisation archivée ;
* **422** : partie locale invalide, quota invalide ;
* **502** : échec du provisionnement Stalwart (état explicite et reprenable).
"""
from __future__ import annotations

import secrets

from .. import access, validation
from ..db import MailboxConflict, OrgArchived, QuotaExceeded

# États d'une boîte (contrainte CHECK de la migration 006).
PROVISIONING = "provisioning"
ACTIVE = "active"
SUSPENDED = "suspended"
FAILED = "failed"
MAILBOX_STATES: tuple[str, ...] = (PROVISIONING, ACTIVE, SUSPENDED, FAILED)

# Capacités d'action : `platform` = admin Pierre (jamais borné) ; `hotel` = borné.
CAPACITY_PLATFORM = "platform"
CAPACITY_HOTEL = "hotel"

# Motifs lisibles d'un refus de quota (409).
QUOTA_MESSAGES = {
    "self_service_closed": (
        "La création de boîtes est fermée pour cet établissement : "
        "l'administration Pierre doit d'abord régler le quota."
    ),
    "quota_reached": (
        "Le nombre maximal de boîtes de cet établissement est atteint."
    ),
}

DELETE_IMPACT = (
    "La boîte est retirée du serveur de messagerie : ses messages, brouillons et "
    "rattachements sont définitivement perdus. Les personnes qui y avaient accès "
    "ne la voient plus. Cette action est irréversible."
)


class MailboxError(Exception):
    """Erreur métier destinée à l'appelant (routeur HTTP ou futur MCP)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --- Contrôles serveur -----------------------------------------------------
def _capacity(actor: dict, org_id: int) -> str:
    """Autorise la gestion des boîtes de `org_id` et renvoie la **capacité**.

    Le contrôle est fait **ici**, pas dans le routeur, pour que le futur MCP en
    hérite : l'organisation, le rôle et le périmètre sont vérifiés côté serveur à
    **chaque** opération. Une session d'assistance garde les restrictions d'un
    admin d'établissement (capacité ``hotel``, bornée à son organisation).
    """
    if access.is_platform_admin(actor):
        return CAPACITY_PLATFORM
    if access.can_manage_hotel(actor):
        if org_id is None or org_id != actor.get("org_id"):
            raise MailboxError(403, "Cette action est bornée à ton établissement.")
        return CAPACITY_HOTEL
    raise MailboxError(403, "Gestion des boîtes réservée à l'administrateur.")


def _organization(repo, org_id: int) -> dict:
    org = repo.get_org(org_id)
    if org is None:
        raise MailboxError(404, "Organisation introuvable.")
    return org


def _active_organization(repo, org_id: int) -> dict:
    org = _organization(repo, org_id)
    if (org.get("status") or "active") != "active":
        raise MailboxError(
            409, "Cet établissement est archivé : réactive-le avant de gérer ses boîtes."
        )
    return org


def _scoped_mailbox(repo, actor: dict, mailbox_id: int, org_id: int | None = None) -> dict:
    """Charge une boîte et vérifie **côté serveur** le périmètre de l'appelant.

    - boîte introuvable → **404** ;
    - boîte hors de `org_id` (chemin d'administration) → **404** ;
    - organisation/rôle hors périmètre → **403**.
    """
    mailbox = repo.get_mailbox(mailbox_id)
    if mailbox is None:
        raise MailboxError(404, "Boîte introuvable.")
    if org_id is not None and mailbox.get("org_id") != org_id:
        raise MailboxError(404, "Cette boîte ne fait pas partie de cette organisation.")
    _capacity(actor, mailbox.get("org_id"))
    return mailbox


def resolve_address(domain: str, local_part: str) -> str:
    """Construit l'adresse **côté serveur** : le client ne fournit que la partie locale.

    Le domaine autorisé vient de l'**organisation** (jamais du formulaire) : un
    client ne peut donc pas déclarer un domaine hors périmètre. La partie locale
    est normalisée en minuscules et refusée si elle contient un `@` ou un espace.
    """
    local = (local_part or "").strip().lower()
    if not local or "@" in local or any(character.isspace() for character in local):
        raise MailboxError(
            422, "Saisis uniquement la partie avant l'arobase (ex. contact)."
        )
    address = f"{local}@{domain}"
    if validation.email_error(address):
        raise MailboxError(422, "L'adresse de boîte est invalide.")
    return address


def mailbox_json(mailbox: dict) -> dict:
    """Vue publique d'une boîte (état compris, jamais de secret)."""
    return {
        "id": mailbox["id"],
        "org_id": mailbox.get("org_id"),
        "address": mailbox["address"],
        "display_name": mailbox.get("display_name") or "",
        "state": mailbox.get("state") or ACTIVE,
        "created_at": mailbox.get("created_at"),
        "provisioned_at": mailbox.get("provisioned_at"),
        "suspended_at": mailbox.get("suspended_at"),
        "last_error": mailbox.get("last_error"),
    }


# --- Lecture ---------------------------------------------------------------
def list_mailboxes(repo, actor: dict, org_id: int) -> dict:
    """Boîtes d'une organisation, leur **état** et l'**usage** « n sur quota ».

    ``capacity`` dit à l'interface si la création est bornée (``hotel``) ou non
    (``platform``). Le domaine autorisé (`mailbox_domain`) est résolu côté serveur.
    """
    capacity = _capacity(actor, org_id)
    org = _organization(repo, org_id)
    mailboxes = [mailbox_json(mailbox) for mailbox in repo.list_org_mailboxes(org_id)]
    return {
        "organization": {"id": org["id"], "name": org["name"], "domain": org["domain"]},
        "mailbox_domain": org["domain"],
        "mailboxes": mailboxes,
        "usage": {
            "used": repo.count_org_mailboxes(org_id),
            "quota": org.get("mailbox_quota"),
        },
        "capacity": capacity,
    }


def usage(repo, org_id: int) -> dict:
    return {
        "used": repo.count_org_mailboxes(org_id),
        "quota": (_organization(repo, org_id)).get("mailbox_quota"),
    }


# --- Écriture --------------------------------------------------------------
def _log(repo, actor: dict, org_id: int, action: str, address: str) -> None:
    logger = getattr(repo, "log_access_event", None)
    if logger is not None:
        logger(org_id, actor.get("id"), action, None, {"address": address})


def _encrypt(cipher, password: str) -> str:
    return cipher.encrypt(password.encode("utf-8")).decode("ascii")


async def _provision(repo, provisioner, cipher, actor: dict, mailbox_id: int) -> dict:
    """Crée (ou reprend) le compte Stalwart d'une boîte **réservée**.

    Idempotent : une boîte déjà ``active`` est rendue telle quelle (**aucune
    duplication**, aucun nouveau mot de passe). Sur `provisioning`/`failed`, un
    **mot de passe neuf** est posé à chaque relance (`reset_password=True`) pour
    que le secret stocké corresponde **toujours** à celui de Stalwart — même si
    une réponse tardive a créé le compte sans que l'application l'ait su.

    En cas d'échec (ou de réponse trop tardive) de Stalwart, l'état passe à
    ``failed`` avec le motif : la place reste **réservée** et l'opération est
    **reprenable**.
    """
    mailbox = repo.get_mailbox(mailbox_id)
    if mailbox is None:
        raise MailboxError(404, "Boîte introuvable.")
    if (mailbox.get("state") or ACTIVE) == ACTIVE:
        return mailbox_json(mailbox)

    password = secrets.token_urlsafe(24)
    try:
        await provisioner.ensure_account(
            mailbox["address"],
            password,
            description=(mailbox.get("display_name") or None),
            reset_password=True,
        )
    except Exception as exc:  # échec ou réponse tardive : état explicite, reprenable
        repo.set_mailbox_state(mailbox_id, FAILED, last_error=str(exc)[:300])
        raise MailboxError(
            502,
            "La création du compte de messagerie a échoué ; la boîte reste réservée "
            "et peut être relancée.",
        )

    updated = repo.set_mailbox_provisioned(
        mailbox_id, credentials_encrypted=_encrypt(cipher, password)
    ) or mailbox
    _log(repo, actor, updated.get("org_id"), "mailbox_created", updated["address"])
    return mailbox_json(updated)


async def create_mailbox(
    repo,
    provisioner,
    cipher,
    actor: dict,
    org_id: int,
    *,
    local_part: str,
    display_name: str = "",
) -> dict:
    """Crée une boîte : **réservation atomique** de la place, puis provisionnement.

    Le domaine est résolu côté serveur ; la réservation (verrou d'organisation)
    sérialise les créations concurrentes : pour la **dernière** place, deux
    demandes simultanées donnent **une seule** réussite. Une relance sur une
    adresse en ``failed``/``provisioning`` réutilise la **même** ligne (pas de
    doublon, la place n'est pas libérée).

    Erreurs : 403 (sans droit), 404 (organisation introuvable), 409 (quota,
    adresse prise, organisation archivée), 422 (partie locale invalide),
    502 (échec Stalwart).
    """
    capacity = _capacity(actor, org_id)
    _active_organization(repo, org_id)
    org = _organization(repo, org_id)
    address = resolve_address(org["domain"], local_part)
    display_name = (display_name or "").strip()

    try:
        mailbox_id = repo.reserve_mailbox(
            org_id,
            address,
            display_name,
            capacity=capacity,
            actor_user_id=actor.get("id"),
        )
    except MailboxConflict:
        existing = repo.get_mailbox_by_address(address)
        if (
            existing is None
            or existing.get("org_id") != org_id
            or (existing.get("state") or ACTIVE) not in (PROVISIONING, FAILED)
        ):
            raise MailboxError(409, "Cette adresse est déjà utilisée.")
        mailbox_id = existing["id"]
    except QuotaExceeded as exc:
        raise MailboxError(409, QUOTA_MESSAGES.get(exc.reason, "Quota de boîtes atteint."))
    except OrgArchived:
        raise MailboxError(
            409, "Cet établissement est archivé : réactive-le avant de créer une boîte."
        )

    return await _provision(repo, provisioner, cipher, actor, mailbox_id)


async def suspend_mailbox(repo, provisioner, actor: dict, mailbox_id: int, *, org_id=None) -> dict:
    """Suspend une boîte : **l'accès et les envois sont bloqués**, rien n'est perdu.

    Messages, brouillons et rattachements sont **conservés**. L'état est posé en
    base (**source de vérité** : la consultation et les envois sont bloqués
    immédiatement, y compris pour une session déjà ouverte), puis les **accès
    directs Stalwart** sont coupés (mot de passe révoqué). Idempotent.
    """
    mailbox = _scoped_mailbox(repo, actor, mailbox_id, org_id)
    if (mailbox.get("state") or ACTIVE) == SUSPENDED:
        return mailbox_json(mailbox)

    updated = repo.set_mailbox_state(mailbox_id, SUSPENDED) or mailbox
    try:
        await provisioner.suspend_account(mailbox["address"])
    except Exception as exc:
        # La boîte reste suspendue (accès Pierre bloqué) ; la coupure Stalwart
        # est reprenable et son motif est conservé.
        repo.set_mailbox_state(mailbox_id, SUSPENDED, last_error=str(exc)[:300])
    _log(repo, actor, mailbox.get("org_id"), "mailbox_suspended", mailbox["address"])
    return mailbox_json(updated)


async def reactivate_mailbox(
    repo, provisioner, cipher, actor: dict, mailbox_id: int, *, org_id=None
) -> dict:
    """Réactive une boîte suspendue avec un **mot de passe neuf**.

    Une boîte déjà ``active`` est rendue telle quelle (idempotent). La
    réactivation d'une boîte **déjà comptée** reste possible même si le quota a
    été abaissé sous l'usage courant. Erreurs : 403, 404, 502 (échec Stalwart).
    """
    mailbox = _scoped_mailbox(repo, actor, mailbox_id, org_id)
    state = mailbox.get("state") or ACTIVE
    if state == ACTIVE:
        return mailbox_json(mailbox)

    password = secrets.token_urlsafe(24)
    try:
        if state == SUSPENDED:
            await provisioner.reactivate_account(mailbox["address"], password)
        else:
            # `failed`/`provisioning` : on repart du même point que la création.
            await provisioner.ensure_account(
                mailbox["address"],
                password,
                description=(mailbox.get("display_name") or None),
                reset_password=True,
            )
    except Exception as exc:
        repo.set_mailbox_state(mailbox_id, state, last_error=str(exc)[:300])
        raise MailboxError(502, "La réactivation a échoué ; réessaie.")

    repo.set_mailbox_credentials(mailbox_id, credentials_encrypted=_encrypt(cipher, password))
    updated = repo.set_mailbox_state(mailbox_id, ACTIVE) or mailbox
    _log(repo, actor, mailbox.get("org_id"), "mailbox_reactivated", mailbox["address"])
    return mailbox_json(updated)


async def delete_mailbox(
    repo, provisioner, actor: dict, mailbox_id: int, *, confirm: bool, org_id=None
) -> dict:
    """Supprime **définitivement** une boîte, après **confirmation explicite**.

    ``confirm`` doit être vrai : la suppression est **irréversible**. L'accès est
    coupé (compte Stalwart retiré) **avant** la destruction de la ligne : la place
    est **libérée une fois la suppression confirmée** (au retour de la
    transaction). Les rattachements (`user_mailboxes`) partent en cascade.

    Erreurs : 403, 404, 422 (confirmation absente), 502 (échec Stalwart).
    """
    if not confirm:
        raise MailboxError(422, "La suppression exige une confirmation explicite.")
    mailbox = _scoped_mailbox(repo, actor, mailbox_id, org_id)

    try:
        await provisioner.remove_account(mailbox["address"])
    except Exception as exc:
        raise MailboxError(
            502, "La suppression du compte de messagerie a échoué ; réessaie."
        )

    removed = repo.delete_mailbox(mailbox_id, actor_user_id=actor.get("id"))
    if removed is None:
        raise MailboxError(404, "Boîte introuvable.")
    return {
        "id": mailbox_id,
        "address": mailbox["address"],
        "state": "deleted",
        "message_impact": DELETE_IMPACT,
    }


def set_quota(repo, actor: dict, org_id: int, quota: int | None) -> dict:
    """Règle le **nombre maximal de boîtes** d'une organisation — **Pierre seul**.

    ``quota`` `None` referme le libre-service (les créations d'établissement sont
    bloquées, les boîtes existantes continuent de fonctionner). Abaisser le quota
    **sous** l'usage courant ne touche pas les boîtes existantes.

    Erreurs : 403 (pas admin Pierre), 404 (introuvable), 422 (quota invalide).
    """
    if not access.is_platform_admin(actor):
        raise MailboxError(403, "Seule l'administration Pierre peut régler le quota.")
    _organization(repo, org_id)
    if quota is not None and (isinstance(quota, bool) or not isinstance(quota, int) or quota < 0):
        raise MailboxError(422, "Le quota doit être un entier positif ou vide.")
    try:
        repo.set_org_mailbox_quota(org_id, quota, actor_user_id=actor.get("id"))
    except KeyError:
        raise MailboxError(404, "Organisation introuvable.")
    return {"org_id": org_id, "mailbox_quota": quota}
