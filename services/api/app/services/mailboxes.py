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
(service) ; ``suspending`` (suspension demandée : accès Pierre **déjà bloqué**,
coupure Stalwart **en attente ou en échec** — jamais remise en service, relance
possible) → ``suspended`` (suspension **confirmée**) ; ``failed``
(provisionnement Stalwart en échec ou sans réponse : place réservée, état
**reprenable**).

------------------------------------------------------------------------------
Concurrence et retours tardifs
------------------------------------------------------------------------------
Chaque opération sur une boîte **existante** prend un **verrou par boîte**
(`PgRepo.try_mailbox_guard`, verrou consultatif PostgreSQL) qui **sérialise** les
mutations d'une même boîte : le temps de l'appel Stalwart, une seconde mutation de
la même boîte **attend** au lieu d'atteindre le serveur en parallèle. L'attente se
fait par **tentatives non bloquantes** rendant la main à la boucle d'événements,
donc elle sérialise aussi bien deux requêtes d'un worker API **mono-processus** que
deux **processus API** distincts — sans jamais figer l'API. L'état est **relu sous
le verrou** avant toute écriture.

En complément, chaque opération pose un **jeton d'opération**
(`mailboxes.op_token`, migration 007) par **compare-and-set strict** : le jeton
courant doit encore être celui lu, sinon l'opération n'est **pas** prise en charge
(un seul appelant réussit). Une écriture n'est appliquée que si le jeton est
**encore le sien** : un **retour tardif** d'une opération plus ancienne — réponse
Stalwart arrivée après qu'une autre opération a pris la main — est donc **sans
effet**. La **preuve de propriété** (`stalwart_account_id`) est vérifiée contre le
compte distant **avant** toute modification : un compte Stalwart que Pierre ne peut
pas prouver gérer n'est **jamais** modifié (ni identifiants, ni messages) — la
réponse est un **409**.

Après un **timeout**, un **arrêt du processus** ou une réponse perdue, la
réservation locale est **conservée** (`provisioning`/`failed`/`suspending`) et le
secret **prévu** reste chiffré en base : une **relance** de la même opération
reprend son état, **réutilise le même identifiant chiffré**, et réaffirme le même
secret dans Stalwart — aucune intervention SQL manuelle n'est nécessaire.

------------------------------------------------------------------------------
Erreurs
------------------------------------------------------------------------------
``MailboxError(status, detail)`` — le ``status`` reprend la sémantique HTTP :

* **403** : appelant sans droit (membre, autre organisation, hors périmètre) ou
  **session d'assistance** sur une **mutation** (création, suspension,
  réactivation, suppression — lecture seule en assistance) ;
* **404** : organisation ou boîte introuvable ;
* **409** : quota atteint, libre-service fermé, adresse déjà utilisée,
  organisation archivée, ou **compte Stalwart non maîtrisé** ;
* **422** : partie locale invalide, quota invalide ;
* **502** : échec du provisionnement Stalwart (état explicite et reprenable).
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from contextlib import asynccontextmanager

from .. import access, validation
from ..db import MailboxConflict, OrgArchived, QuotaExceeded
from .stalwart_admin import AccountConflict

logger = logging.getLogger(__name__)

# États d'une boîte (contrainte CHECK des migrations 006/007).
PROVISIONING = "provisioning"
ACTIVE = "active"
SUSPENDING = "suspending"
SUSPENDED = "suspended"
FAILED = "failed"
MAILBOX_STATES: tuple[str, ...] = (
    PROVISIONING,
    ACTIVE,
    SUSPENDING,
    SUSPENDED,
    FAILED,
)

# États depuis lesquels un provisionnement peut être (re)lancé sans doublon.
RESUMABLE_STATES = (PROVISIONING, FAILED)

# États depuis lesquels une **nouvelle création** de la même adresse reprend la
# réservation existante : un **échec confirmé** (`failed`). Un état `provisioning`
# signale une opération **en vol** (ou un processus mort) : une seconde création
# concurrente ne doit **pas** lui voler son jeton d'opération (elle répond un
# conflit), la reprise explicite passant par « Reprendre » (`reactivate`).
CREATE_RESUMABLE_STATES = (FAILED,)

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

# Message d'un conflit d'opération : une autre mutation de la même boîte a pris la
# main entre la lecture et la pose du jeton (compare-and-set).
OPERATION_BUSY = (
    "La boîte a changé depuis le début de l'opération ; recharge et réessaie."
)

# Message d'un **refus de réactivation** faute de référence de permissions fiable.
# Une suspension **antérieure** à l'enregistrement de l'état de référence (migration
# 008) ne permet pas de distinguer nos coupures d'un refus **déjà** posé avant la
# suspension : on refuse la levée automatique plutôt que de risquer de lever un refus
# préexistant (l'origine des restrictions présentes est **indéterminable**).
REACTIVATION_REFERENCE_MISSING = (
    "Référence des permissions absente pour cette boîte suspendue : la réactivation "
    "automatique est refusée pour ne pas lever une restriction préexistante. "
    "La boîte reste bloquée ; une intervention manuelle est requise."
)


class MailboxError(Exception):
    """Erreur métier destinée à l'appelant (routeur HTTP ou futur MCP)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --- Contrôles serveur -----------------------------------------------------
def _capacity(actor: dict, org_id: int, *, write: bool = False) -> str:
    """Autorise l'accès aux boîtes de `org_id` et renvoie la **capacité**.

    Le contrôle est fait **ici**, pas dans le routeur, pour que le futur MCP en
    hérite : l'organisation, le rôle et le périmètre sont vérifiés côté serveur à
    **chaque** opération. Une session d'assistance garde les restrictions d'un
    admin d'établissement (capacité ``hotel``, bornée à son organisation).

    ``write=True`` pour une **mutation** (création, suspension, réactivation,
    suppression) : une **session d'assistance** y est **refusée** en **403**, même
    si l'organisation affichée correspond et que son quota autoriserait la
    création. L'assistance est **en lecture seule** ; ni l'admin Pierre en
    assistance, ni le rôle porté par le jeton ne redonnent le droit d'écrire.
    """
    if write and access.is_impersonation(actor):
        raise MailboxError(
            403, "Session d'assistance : la gestion des boîtes y est en lecture seule."
        )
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


def _scoped_mailbox(
    repo, actor: dict, mailbox_id: int, org_id: int | None = None, *, write: bool = False
) -> dict:
    """Charge une boîte et vérifie **côté serveur** le périmètre de l'appelant.

    - boîte introuvable → **404** ;
    - boîte hors de `org_id` (chemin d'administration) → **404** ;
    - organisation/rôle hors périmètre → **403** ; ``write=True`` refuse la
      **session d'assistance** sur toute **mutation** (constat « mutations en
      assistance »).
    """
    mailbox = repo.get_mailbox(mailbox_id)
    if mailbox is None:
        raise MailboxError(404, "Boîte introuvable.")
    if org_id is not None and mailbox.get("org_id") != org_id:
        raise MailboxError(404, "Cette boîte ne fait pas partie de cette organisation.")
    _capacity(actor, mailbox.get("org_id"), write=write)
    return mailbox


def resolve_address(domain: str, local_part: str) -> str:
    """Construit l'adresse **côté serveur** : le client ne fournit que la partie locale.

    Le domaine autorisé vient de l'**organisation** (jamais du formulaire) : un
    client ne peut donc pas déclarer un domaine hors périmètre. La partie locale
    est normalisée (minuscules, espaces de bord retirés) puis **validée avant
    toute réservation de quota ou appel Stalwart** : 1 à 64 caractères parmi
    lettres, chiffres, points, tirets et soulignés ; un `@`, un espace interne,
    un autre caractère ou un point au début, à la fin ou répété sont refusés.
    """
    local = validation.normalize_mailbox_local(local_part)
    problem = validation.mailbox_local_error(local)
    if problem:
        raise MailboxError(422, problem)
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


def _decrypt(cipher, token: str | None) -> str | None:
    """Rend le mot de passe clair d'un identifiant chiffré, ou `None` si illisible."""
    if not token:
        return None
    try:
        return cipher.decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:
        return None


def _new_password() -> str:
    return secrets.token_urlsafe(24)


def _new_op_token() -> str:
    """Jeton **unique** d'opération (compare-and-set) — jamais exposé au client."""
    return secrets.token_urlsafe(24)


def _stored_reference(raw: str | None) -> dict | None:
    """État de **référence** des permissions conservé en base, ou `None`.

    Lit le bloc `permissions` **sérialisé avant** la première écriture distante de
    la suspension (migration 008). Une valeur absente ou illisible est traitée comme
    « aucune référence » : la réactivation applique alors son repli documenté.
    """
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


# Cadence d'attente du **verrou par boîte** et plafond d'attente. L'attente se fait
# par **tentatives non bloquantes** (`pg_try_advisory_lock`) entrecoupées d'un
# `await asyncio.sleep` : la boucle d'événements reste libre et la requête en attente
# ne peut donc pas figer le worker API.
GUARD_POLL_SECONDS = 0.05
GUARD_WAIT_SECONDS = 30.0


@asynccontextmanager
async def _mailbox_guard(repo, mailbox_id: int):
    """**Sérialise** les mutations d'une boîte **sans jamais figer la boucle asyncio**.

    Prend le verrou consultatif PostgreSQL par boîte (`PgRepo.try_mailbox_guard`)
    pour toute la durée de l'opération — **appel Stalwart compris**. Un second
    appelant de la **même** boîte **attend** la fin du premier avant de relire son
    état (une réactivation déjà satisfaite devient alors une simple lecture).

    L'attente se fait par **tentatives non bloquantes** rendant la main à la boucle
    (`await asyncio.sleep`) : indispensable pour une API **mono-processus**, où un
    `pg_advisory_lock` bloquant **interbloquerait** deux requêtes d'une même boîte.
    Le verrou étant **côté PostgreSQL**, il sérialise aussi bien deux requêtes du
    même worker que deux **processus API** distincts ; il est relâché dans tous les
    cas à la fermeture de la connexion (fin de requête, arrêt brutal compris).

    Le dépassement du plafond d'attente renvoie un **409** reprenable, jamais un
    état incohérent.
    """
    waited = 0.0
    while not repo.try_mailbox_guard(mailbox_id):
        if waited >= GUARD_WAIT_SECONDS:
            raise MailboxError(409, OPERATION_BUSY)
        await asyncio.sleep(GUARD_POLL_SECONDS)
        waited += GUARD_POLL_SECONDS
    try:
        yield
    finally:
        repo.release_mailbox_guard(mailbox_id)


def _intended_password(cipher, stored: str | None) -> tuple[str, str]:
    """Mot de passe **prévu** pour une opération : réutilise l'existant, sinon en forge un.

    Renvoie ``(mot de passe clair, identifiant chiffré)``. Une **reprise**
    réutilise le **même** identifiant chiffré que l'opération initiale : le secret
    enregistré dans Pierre correspond alors **toujours** à celui posé dans
    Stalwart, même si la première réponse s'est perdue.
    """
    existing = _decrypt(cipher, stored)
    if existing is not None:
        return existing, stored  # type: ignore[return-value]
    password = _new_password()
    return password, _encrypt(cipher, password)


async def _recover_account(
    provisioner, address: str, password: str, expected_id: str | None
) -> str | None:
    """Reconnaît un compte créé par une opération **dont la réponse s'est perdue**.

    Preuve **par le secret prévu** (voir `StalwartAdmin.identify_account`) : une
    adresse identique **ne suffit pas**, on exige que l'authentification avec le
    mot de passe **prévu** pour cette boîte ouvre bien un compte, et on rend son
    identifiant. Un compte **tiers** (autre mot de passe) n'est donc **jamais**
    reconnu. Si la base porte déjà un identifiant (`expected_id` fourni), il n'y a
    rien à récupérer : le compte distant qui ne correspond pas n'est pas le nôtre.
    """
    if expected_id is not None:
        return None
    return await provisioner.identify_account(address, password)


async def _provision(
    repo, provisioner, cipher, actor: dict, mailbox_id: int, *, op_token: str
) -> dict:
    """Crée (ou reprend) le compte Stalwart d'une boîte **réservée**.

    Idempotent : une boîte déjà ``active`` est rendue telle quelle (**aucune
    duplication**, aucun nouveau mot de passe). Sur `provisioning`/`failed`, le
    mot de passe **prévu** (celui déjà chiffré pour l'opération, sinon un neuf) est
    réaffirmé dans Stalwart (`reset_password=True`) : le secret stocké correspond
    **toujours** au compte distant — même si une réponse tardive avait créé le
    compte sans que l'application l'ait su.

    **Concurrence** : la modification du compte distant porte la **preuve de
    propriété** (`stalwart_account_id`). Si l'adresse existe déjà dans Stalwart et
    que Pierre ne peut **pas** prouver gérer ce compte, on renvoie un **409** sans
    toucher à ses identifiants ni à ses messages (`AccountConflict`).

    La **confirmation** est rattachée à ``op_token`` : un **retour tardif** (une
    autre opération a pris la main) n'écrase **pas** l'état plus récent.
    """
    mailbox = repo.get_mailbox(mailbox_id)
    if mailbox is None:
        raise MailboxError(404, "Boîte introuvable.")
    if (mailbox.get("state") or ACTIVE) == ACTIVE:
        return mailbox_json(mailbox)

    password, _encrypted = _intended_password(cipher, mailbox.get("credentials_encrypted"))
    expected_id = mailbox.get("stalwart_account_id")
    try:
        account_id = await provisioner.ensure_account(
            mailbox["address"],
            password,
            description=(mailbox.get("display_name") or None),
            reset_password=True,
            expected_id=expected_id,
        )
    except AccountConflict:
        # Compte distant présent mais **non** reconnu par la preuve enregistrée.
        # C'est peut-être le compte créé par une opération **dont la réponse s'est
        # perdue** : on le reconnaît par le **secret prévu** (une adresse identique
        # ne suffit pas). Sans preuve, rien n'est touché : état explicite, 409.
        recovered = await _recover_account(
            provisioner, mailbox["address"], password, expected_id
        )
        if recovered is None:
            repo.set_mailbox_state(
                mailbox_id,
                FAILED,
                op_token=op_token,
                last_error="Adresse déjà présente sur le serveur et non gérée par Pierre.",
            )
            raise MailboxError(
                409,
                "Cette adresse existe déjà sur le serveur de messagerie et n'est pas gérée "
                "par Pierre : elle n'a pas été modifiée.",
            )
        account_id = recovered
    except Exception as exc:  # échec ou réponse tardive : état explicite, reprenable
        repo.set_mailbox_state(mailbox_id, FAILED, op_token=op_token, last_error=str(exc)[:300])
        raise MailboxError(
            502,
            "La création du compte de messagerie a échoué ; la boîte reste réservée "
            "et peut être relancée.",
        )

    updated = repo.set_mailbox_provisioned(
        mailbox_id,
        credentials_encrypted=_encrypt(cipher, password),
        stalwart_account_id=account_id,
        op_token=op_token,
    )
    if updated is None:
        # Retour tardif : une opération plus récente a pris la main — on n'écrase pas.
        return mailbox_json(repo.get_mailbox(mailbox_id) or mailbox)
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
    doublon, la place n'est pas libérée) et le **même identifiant chiffré**.

    Erreurs : 403 (sans droit ou assistance), 404 (organisation introuvable),
    409 (quota, adresse prise, organisation archivée, compte non maîtrisé),
    422 (partie locale invalide), 502 (échec Stalwart).
    """
    capacity = _capacity(actor, org_id, write=True)
    _active_organization(repo, org_id)
    org = _organization(repo, org_id)
    address = resolve_address(org["domain"], local_part)
    display_name = (display_name or "").strip()

    op_token = _new_op_token()
    password = _new_password()
    credentials_encrypted = _encrypt(cipher, password)

    try:
        mailbox_id = repo.reserve_mailbox(
            org_id,
            address,
            display_name,
            capacity=capacity,
            op_token=op_token,
            credentials_encrypted=credentials_encrypted,
            actor_user_id=actor.get("id"),
        )
    except MailboxConflict:
        existing = repo.get_mailbox_by_address(address)
        if (
            existing is None
            or existing.get("org_id") != org_id
            or (existing.get("state") or ACTIVE) not in CREATE_RESUMABLE_STATES
        ):
            raise MailboxError(409, "Cette adresse est déjà utilisée.")
        # Reprise d'un **échec confirmé** : on réutilise la **même** réservation et
        # le **même** identifiant chiffré (jamais un nouveau mot de passe) en
        # prenant un jeton neuf. Une opération **en vol** (`provisioning`) n'est
        # jamais reprise ici : elle garde son jeton, seule une relance explicite
        # (« Reprendre ») la reprend.
        _, credentials_encrypted = _intended_password(
            cipher, existing.get("credentials_encrypted")
        )
        claimed = repo.claim_mailbox_operation(
            existing["id"],
            op_token=op_token,
            expected_token=existing.get("op_token"),
            credentials_encrypted=credentials_encrypted,
        )
        if claimed is None:
            raise MailboxError(409, "Cette adresse est déjà utilisée.")
        mailbox_id = existing["id"]
    except QuotaExceeded as exc:
        raise MailboxError(409, QUOTA_MESSAGES.get(exc.reason, "Quota de boîtes atteint."))
    except OrgArchived:
        raise MailboxError(
            409, "Cet établissement est archivé : réactive-le avant de créer une boîte."
        )

    # Verrou par boîte : la création/réaffirmation du compte Stalwart ne peut pas
    # croiser une autre mutation de la même boîte (y compris d'un autre processus).
    async with _mailbox_guard(repo, mailbox_id):
        return await _provision(
            repo, provisioner, cipher, actor, mailbox_id, op_token=op_token
        )


async def suspend_mailbox(repo, provisioner, actor: dict, mailbox_id: int, *, org_id=None) -> dict:
    """Suspend une boîte : **l'accès et les envois sont bloqués**, rien n'est perdu.

    La boîte est d'abord basculée dans l'état ``suspending`` (**source de vérité**
    côté Pierre) : la consultation, l'envoi et la réception sont coupés
    **immédiatement**, y compris pour une session déjà ouverte. On coupe ensuite
    les **accès Stalwart** (permissions `authenticate`/`emailReceive`/`emailSend`
    désactivées) et l'on confirme par ``suspended`` **seulement** si Stalwart a
    confirmé la modification de l'identifiant visé.

    Si la coupure Stalwart échoue, est refusée ou **n'est pas confirmée**, l'état
    reste ``suspending`` : la coupure est **reprenable** (une relance rappelle
    réellement Stalwart) sans jamais remettre la boîte en service.

    La mutation entière est prise sous le **verrou par boîte** : deux suspensions
    concurrentes (même depuis deux processus API) ne peuvent pas atteindre Stalwart
    en parallèle ; la seconde, une fois le verrou obtenu, relit un état déjà
    ``suspended`` et devient une simple lecture. Idempotent : une boîte déjà
    ``suspended`` est rendue telle quelle.
    Erreurs : 403, 404, 409 (compte non maîtrisé), 502 (coupure non confirmée).
    """
    _scoped_mailbox(repo, actor, mailbox_id, org_id, write=True)
    async with _mailbox_guard(repo, mailbox_id):
        # Relecture **sous verrou** : l'état a pu changer avant l'acquisition.
        mailbox = repo.get_mailbox(mailbox_id)
        if mailbox is None:
            raise MailboxError(404, "Boîte introuvable.")
        if (mailbox.get("state") or ACTIVE) == SUSPENDED:
            return mailbox_json(mailbox)

        # Nouvelle opération : jeton neuf (compare-and-set strict) ⇒ un seul
        # appelant la prend en charge, tout retour tardif antérieur est neutralisé.
        claimed = repo.claim_mailbox_operation(
            mailbox_id, op_token=_new_op_token(), expected_token=mailbox.get("op_token")
        )
        if claimed is None:
            raise MailboxError(409, OPERATION_BUSY)
        op_token = claimed["op_token"]
        address = claimed["address"]

        # 1) Blocage **immédiat** côté Pierre : l'état n'est plus `active`, donc
        #    consultation, envoi et réception sont coupés — y compris session ouverte.
        pending = repo.set_mailbox_state(mailbox_id, SUSPENDING, op_token=op_token)
        if pending is None:
            return mailbox_json(repo.get_mailbox(mailbox_id) or claimed)

        # 2) Coupure des **accès** Stalwart, avec preuve de propriété.
        #
        #    **État de référence** : le bloc `permissions` **lu avant** la première
        #    écriture distante est conservé en base pour que la réactivation ne lève
        #    que les coupures **ajoutées**. Une relance (timeout, réponse ambiguë)
        #    repasse la référence **déjà conservée** à Stalwart : elle garde **ce
        #    même** état au lieu de relire un bloc déjà coupé.
        reference = _stored_reference(claimed.get("permissions_before_suspend"))

        def _remember(snapshot: dict) -> None:
            repo.set_mailbox_permission_reference(
                mailbox_id, json.dumps(snapshot), op_token=op_token
            )

        try:
            await provisioner.suspend_account(
                address,
                expected_id=claimed.get("stalwart_account_id"),
                reference=reference,
                on_reference=_remember,
            )
        except AccountConflict:
            repo.set_mailbox_state(
                mailbox_id,
                SUSPENDING,
                op_token=op_token,
                last_error="Compte du serveur non reconnu comme géré par Pierre.",
            )
            raise MailboxError(
                409,
                "Le compte trouvé sur le serveur de messagerie n'est pas géré par Pierre : "
                "il n'a pas été coupé. La boîte reste bloquée côté Pierre.",
            )
        except Exception as exc:
            # Coupure Stalwart **non confirmée** (refus, réponse vide, ambiguë ou
            # perdue) : la boîte reste `suspending` (accès déjà bloqué côté Pierre,
            # jamais remise en service) et le motif est conservé pour une relance.
            repo.set_mailbox_state(
                mailbox_id, SUSPENDING, op_token=op_token, last_error=str(exc)[:300]
            )
            raise MailboxError(
                502,
                "La coupure du compte de messagerie n'a pas pu être confirmée ; la boîte "
                "reste bloquée et la coupure peut être relancée.",
            )

        # 3) Confirmation : suspension effective (état + date), sous le même jeton.
        updated = repo.set_mailbox_state(mailbox_id, SUSPENDED, op_token=op_token)
        if updated is None:
            return mailbox_json(repo.get_mailbox(mailbox_id) or claimed)
        _log(repo, actor, updated.get("org_id"), "mailbox_suspended", updated["address"])
        return mailbox_json(updated)


async def reactivate_mailbox(
    repo, provisioner, cipher, actor: dict, mailbox_id: int, *, org_id=None
) -> dict:
    """Réactive une boîte (suspendue, en échec ou en cours) avec le **secret prévu**.

    Reprend l'opération **là où elle s'est arrêtée** :

    * ``suspended``/``suspending`` : la **coupure est levée** (permissions
      Stalwart restaurées, autres permissions préservées) et le mot de passe
      **conservé par Pierre** est réaffirmé ; messages et brouillons restent
      **intacts** ;
    * ``failed``/``provisioning`` : on repart du **même** point que la création,
      en **réutilisant** l'identifiant chiffré prévu pour l'opération (aucun
      nouveau secret : une relance reprend le secret prévu).

    La **preuve de propriété** (`stalwart_account_id`) est vérifiée avant toute
    modification : un compte Stalwart non maîtrisé donne un **409** sans être
    touché. Si la base ne porte pas encore d'identifiant mais que le **secret
    prévu** ouvre un compte (création dont la réponse s'est perdue), le compte est
    **reconnu** par cette preuve et rattaché.

    **Finalisation atomique** : après la confirmation Stalwart, la boîte passe à
    ``active`` **et** l'état de référence des permissions est **effacé** dans **une
    seule** transaction PostgreSQL sous le **même jeton d'opération**
    (`PgRepo.finalize_mailbox_reactivation`). Une interruption de l'API entre les
    deux écritures ne peut donc plus laisser une boîte **mi-finalisée** : si la
    transaction échoue, **rien** n'est validé, la **référence reste intacte** et
    l'état reste **reprenable** par une relance.

    **Référence manquante** : une boîte suspendue **sans** référence fiable (suspendue
    avant l'enregistrement, migration 008) voit sa réactivation **refusée** en **409**
    (cas **signalé**) : on ne peut pas distinguer nos coupures d'un refus
    **préexistant**, donc aucune restriction d'origine indéterminée n'est levée et la
    boîte reste bloquée, en attente d'une intervention. Un **retour tardif** ne peut
    pas écraser un état plus récent (jeton d'opération).

    Toute la mutation est prise sous le **verrou par boîte** : deux réactivations
    concurrentes (même depuis deux processus API) n'atteignent pas Stalwart en
    parallèle ; la seconde relit un état déjà ``active`` et devient une lecture.

    Une boîte déjà ``active`` est rendue telle quelle (idempotent). La
    réactivation d'une boîte **déjà comptée** reste possible même si le quota a
    été abaissé sous l'usage courant. Erreurs : 403, 404, 409, 502.
    """
    _scoped_mailbox(repo, actor, mailbox_id, org_id, write=True)
    async with _mailbox_guard(repo, mailbox_id):
        mailbox = repo.get_mailbox(mailbox_id)
        if mailbox is None:
            raise MailboxError(404, "Boîte introuvable.")
        state = mailbox.get("state") or ACTIVE
        if state == ACTIVE:
            return mailbox_json(mailbox)

        claimed = repo.claim_mailbox_operation(
            mailbox_id, op_token=_new_op_token(), expected_token=mailbox.get("op_token")
        )
        if claimed is None:
            raise MailboxError(409, OPERATION_BUSY)
        op_token = claimed["op_token"]
        address = claimed["address"]
        expected_id = claimed.get("stalwart_account_id")
        # État de référence conservé à la suspension : la levée ne portera **que**
        # sur les coupures ajoutées (une permission déjà refusée reste refusée).
        reference = _stored_reference(claimed.get("permissions_before_suspend"))

        # Boîte **suspendue sans référence fiable** : on ne peut pas distinguer nos
        # coupures d'un refus **préexistant**. On **signale** et on **s'arrête** —
        # aucune restriction d'origine indéterminée n'est levée, la boîte reste
        # bloquée telle quelle (intervention requise). L'état et la référence sont
        # **inchangés** : le cas reste signalé et reprenable.
        if state in (SUSPENDING, SUSPENDED) and reference is None:
            logger.warning(
                "Réactivation %s refusée : référence de permissions absente.", address
            )
            _log(
                repo,
                actor,
                claimed.get("org_id"),
                "mailbox_reactivation_refused_no_reference",
                address,
            )
            raise MailboxError(409, REACTIVATION_REFERENCE_MISSING)

        # **Même** identifiant chiffré prévu pour l'opération : la reprise comme la
        # réactivation réutilisent le secret conservé par Pierre (la suspension ne
        # l'efface plus).
        password, credentials_encrypted = _intended_password(
            cipher, claimed.get("credentials_encrypted")
        )

        try:
            if state in RESUMABLE_STATES:
                account_id = await provisioner.ensure_account(
                    address,
                    password,
                    description=(claimed.get("display_name") or None),
                    reset_password=True,
                    expected_id=expected_id,
                )
            else:
                restored = await provisioner.reactivate_account(
                    address, password, expected_id=expected_id, reference=reference
                )
                if restored:
                    account_id = expected_id
                else:
                    # Compte absent (anomalie) : on le recrée plutôt que de laisser
                    # une boîte « active » sans compte.
                    account_id = await provisioner.ensure_account(
                        address,
                        password,
                        description=(claimed.get("display_name") or None),
                        reset_password=True,
                        expected_id=expected_id,
                    )
        except AccountConflict:
            # Preuve enregistrée absente/incohérente : le compte distant est
            # peut-être celui d'une création dont la réponse s'est perdue — on le
            # reconnaît par le **secret prévu** (une adresse identique ne suffit pas).
            recovered = await _recover_account(provisioner, address, password, expected_id)
            if recovered is None:
                repo.set_mailbox_state(
                    mailbox_id,
                    FAILED,
                    op_token=op_token,
                    last_error="Compte du serveur non reconnu comme géré par Pierre.",
                )
                raise MailboxError(
                    409,
                    "Le compte trouvé sur le serveur de messagerie n'est pas géré par Pierre : "
                    "il n'a pas été modifié.",
                )
            account_id = recovered
        except Exception as exc:
            repo.set_mailbox_state(mailbox_id, state, op_token=op_token, last_error=str(exc)[:300])
            raise MailboxError(502, "La réactivation a échoué ; réessaie.")

        # Finalisation **atomique** sous le même jeton : identifiants (secret prévu),
        # effacement de la référence **et** passage à `active` dans **une seule**
        # transaction. Si elle échoue, **rien** n'est validé — la référence reste
        # intacte et l'état reste reprenable (relance possible).
        try:
            updated = repo.finalize_mailbox_reactivation(
                mailbox_id,
                credentials_encrypted=credentials_encrypted,
                op_token=op_token,
                stalwart_account_id=account_id,
            )
        except Exception as exc:
            logger.warning("Réactivation %s : finalisation PostgreSQL échouée.", address)
            raise MailboxError(
                502, "La réactivation n'a pas pu être validée ; réessaie."
            ) from exc
        if updated is None:
            return mailbox_json(repo.get_mailbox(mailbox_id) or claimed)
        _log(repo, actor, updated.get("org_id"), "mailbox_reactivated", updated["address"])
        return mailbox_json(updated)


async def delete_mailbox(
    repo, provisioner, actor: dict, mailbox_id: int, *, confirm: bool, org_id=None
) -> dict:
    """Supprime **définitivement** une boîte, après **confirmation explicite**.

    ``confirm`` doit être vrai : la suppression est **irréversible**. Le compte
    Stalwart est retiré **avant** la destruction de la ligne locale, et la
    **place n'est libérée qu'après confirmation de sa destruction** (absence
    relue). L'opération est rattachée à un jeton : un **retour tardif** ne peut
    pas détruire une boîte qu'une opération plus récente a reprise.

    Si la destruction n'est **pas confirmée** (`notDestroyed`, réponse expirée,
    destruction non vérifiable), la réservation et les rattachements sont
    **conservés** (place non libérée) : l'opération reste reprenable. Un compte
    Stalwart non maîtrisé n'est **jamais** détruit (**409**).

    Erreurs : 403, 404, 409 (compte non maîtrisé), 422 (confirmation absente),
    502 (destruction non confirmée).
    """
    if not confirm:
        raise MailboxError(422, "La suppression exige une confirmation explicite.")
    _scoped_mailbox(repo, actor, mailbox_id, org_id, write=True)

    async with _mailbox_guard(repo, mailbox_id):
        mailbox = repo.get_mailbox(mailbox_id)
        if mailbox is None:
            raise MailboxError(404, "Boîte introuvable.")

        claimed = repo.claim_mailbox_operation(
            mailbox_id, op_token=_new_op_token(), expected_token=mailbox.get("op_token")
        )
        if claimed is None:
            raise MailboxError(409, OPERATION_BUSY)
        op_token = claimed["op_token"]
        address = claimed["address"]

        try:
            await provisioner.remove_account(
                address, expected_id=claimed.get("stalwart_account_id")
            )
        except AccountConflict:
            raise MailboxError(
                409,
                "Le compte trouvé sur le serveur de messagerie n'est pas géré par Pierre : "
                "il n'a pas été supprimé.",
            )
        except Exception as exc:
            # Destruction **non confirmée** : on **conserve** la réservation et les
            # rattachements (place non libérée) ; l'opération reste reprenable.
            repo.set_mailbox_state(
                mailbox_id, claimed.get("state") or ACTIVE, op_token=op_token, last_error=str(exc)[:300]
            )
            raise MailboxError(
                502,
                "La suppression du compte de messagerie n'a pas pu être confirmée ; la boîte "
                "est conservée et peut être relancée.",
            )

        removed = repo.delete_mailbox(mailbox_id, op_token=op_token, actor_user_id=actor.get("id"))
        if removed is None:
            # Retour tardif : une opération plus récente a pris la main — on n'a pas
            # libéré la place.
            raise MailboxError(409, OPERATION_BUSY)
        return {
            "id": mailbox_id,
            "address": address,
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


# --- Rapprochement des boîtes déjà en service ------------------------------
async def reconcile_mailboxes(
    repo, provisioner, cipher, *, org_id: int | None = None, dry_run: bool = False, log=None
) -> dict:
    """Rapproche les boîtes **déjà en service** d'un identifiant Stalwart manquant.

    Les boîtes créées **avant** la colonne `stalwart_account_id` (migration 007)
    n'en portent pas : sans preuve enregistrée, toute mutation ultérieure les
    croirait « non maîtrisées » (409). Cette procédure **explicite**,
    **vérifiable** et **rejouable** rétablit la preuve **sans réinitialiser aucun
    secret** et **sans toucher** à un message, un brouillon ou un rattachement :

    * pour chaque boîte sans identifiant, on ouvre une session JMAP avec le
      **secret prévu** déjà chiffré en base et on lit le compte principal
      (`StalwartAdmin.identify_account`). Une **adresse identique seule ne suffit
      pas** : c'est le **secret** qui prouve que le compte distant est bien celui
      de la boîte ;
    * preuve trouvée ⇒ on **enregistre** l'identifiant (`set_mailbox_account_id`,
      écriture conditionnée à `IS NULL` : rejouable, sans effet sur une boîte déjà
      rapprochée) ;
    * **ambiguïté** (aucun compte prouvé par le secret : secret illisible, compte
      tiers, compte suspendu ou absent) ⇒ la boîte est **signalée** dans
      ``ambiguous`` et **laissée en l'état** : elle continue de fonctionner, aucune
      écriture.

    ``dry_run=True`` n'écrit rien : le rapport dit ce qui **serait** fait. Rejouable
    à volonté : un second passage ne retrouve plus les boîtes rapprochées.

    Une panne de lecture Stalwart reste **circonscrite** à la boîte concernée : elle
    est signalée dans ``ambiguous`` (avec son motif) au lieu d'interrompre le
    rapprochement des autres boîtes.

    Renvoie ``{"checked", "reconciled", "ambiguous", "dry_run"}``.
    """
    rows = repo.list_mailboxes_missing_account(org_id)
    reconciled: list[dict] = []
    ambiguous: list[dict] = []
    for mailbox in rows:
        entry = {"id": mailbox["id"], "address": mailbox["address"], "org_id": mailbox.get("org_id")}
        password = _decrypt(cipher, mailbox.get("credentials_encrypted"))
        if password is None:
            account_id, reason = None, "Secret prévu illisible : aucune preuve possible."
        else:
            try:
                account_id = await provisioner.identify_account(mailbox["address"], password)
            except Exception as exc:  # panne Stalwart : circonscrite à cette boîte
                account_id, reason = None, f"Lecture Stalwart en échec : {str(exc)[:200]}"
            else:
                reason = "Aucun compte prouvé par le secret prévu."
        if account_id is None:
            ambiguous.append({**entry, "reason": reason})
            if log is not None:
                log(
                    f"⚠️  Boîte {mailbox['address']} non rapprochée ({reason}) — "
                    "conservée en service, à traiter manuellement"
                )
            continue
        if not dry_run:
            repo.set_mailbox_account_id(mailbox["id"], account_id)
        reconciled.append({**entry, "stalwart_account_id": account_id})
        if log is not None:
            log(f"🔗 Boîte {mailbox['address']} rapprochée (compte {account_id})")
    return {
        "checked": len(rows),
        "reconciled": reconciled,
        "ambiguous": ambiguous,
        "dry_run": dry_run,
    }
