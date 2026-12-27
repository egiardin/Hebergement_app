"""Gestion opérateur des **boîtes d'un hôtel** : préparation, ajout, rejeu.

Une boîte se crée en **deux temps** — le compte de messagerie dans Stalwart
(l'authentification du courrier) et la ligne `mailboxes` rattachée à **un** hôtel
dans Pierre (la source de vérité). Ce module tient les deux ensemble et applique
les mêmes garanties qu'un déploiement réel :

* **idempotent** : rejouer la commande ne crée aucun doublon ; l'identifiant d'une
  boîte déjà en service n'est **jamais** réécrit (`credentials_encrypted` posé
  seulement s'il manque, mot de passe Stalwart préservé) ;
* **rattachement prouvé** : un compte distant déjà présent n'est adopté que sur une
  **preuve** (identifiant déjà enregistré, ou **secret prévu** qui ouvre bien le
  compte). Une **adresse identique ne suffit pas** : un compte tiers n'est
  **jamais** écrasé — l'opérateur est arrêté pour le traiter à la main ;
* **borné à un hôtel** : une adresse déjà rattachée à **un autre** hôtel est
  **refusée** au lieu d'être déplacée silencieusement ;
* **une boîte nouvelle n'ouvre aucun droit** : elle devient disponible pour
  attribution depuis Pierre (« Gérer mon hôtel ») — un membre ne la reçoit pas
  tant qu'on ne la lui attribue pas.

La liste est saisie par l'opérateur (`dataset.parse_mailboxes`) : les adresses
sont validées et le domaine de l'hôtel est appliqué automatiquement.
"""

from __future__ import annotations

from app.db import PgRepo
from app.services import mailboxes as service
from app.services.stalwart_admin import AccountConflict

from . import dataset, settings


def resolve_org_id(cur, domain: str) -> int:
    """Identifiant de l'hôtel (`organizations.id`) pour un domaine, ou arrêt nommé."""
    cur.execute("SELECT id FROM organizations WHERE domain = %s", (domain.strip().lower(),))
    row = cur.fetchone()
    if row is None:
        raise SystemExit(f"Aucun hôtel pour le domaine « {domain} » : prépare-le d'abord.")
    return row[0]


def _stored_password(token: str | None) -> str | None:
    """Mot de passe clair déjà chiffré pour une boîte, ou `None` si illisible.

    La valeur `'<a-chiffrer>'` pose la ligne d'une boîte **neuve** (voir
    `dataset.upsert_mailbox`) : elle ne porte aucun secret. Un jeton illisible (clé
    de chiffrement tournée, valeur corrompue) rend `None` : le rapprochement
    restera **ambigu** plutôt que d'écraser un compte.
    """
    if not token or token == "<a-chiffrer>":
        return None
    try:
        return settings.cipher().decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:
        return None


async def _ensure_account_with_proof(
    cur,
    admin,
    *,
    mailbox_id: int,
    address: str,
    display_name: str,
    password: str,
    domain: str,
) -> str:
    """Garantit le compte Stalwart d'une boîte en **prouvant la propriété**.

    Le compte distant n'est adopté que sur une **preuve** :

    * l'identifiant déjà enregistré (`stalwart_account_id`, migration 007) ; ou,
    * à défaut, le **secret prévu** déjà chiffré pour la boîte : une session JMAP
      ouverte avec ce mot de passe qui rend un compte prouve que c'est le nôtre
      (`StalwartAdmin.identify_account`). L'identifiant retrouvé est alors
      **enregistré** — un rapprochement **rejouable** qui n'écrit rien d'autre.

    Une **adresse identique seule ne suffit pas** : un compte présent non prouvé
    arrête l'opérateur (`SystemExit`) — il est **laissé en l'état**, à traiter.
    Aucun secret n'est réinitialisé (`reset_password=False`), aucun message,
    brouillon ou rattachement n'est touché.
    """
    record = dataset.mailbox_account(cur, mailbox_id) or ()
    stored_account_id = record[0] if record else None
    stored_token = record[1] if record else None

    expected_id = stored_account_id
    if expected_id is None:
        stored_password = _stored_password(stored_token)
        if stored_password is not None:
            expected_id = await admin.identify_account(address, stored_password)
            if expected_id is not None:
                dataset.set_stalwart_account_id(cur, mailbox_id, expected_id)

    try:
        return await admin.ensure_account(
            address,
            password,
            description=f"{display_name} — {domain}",
            reset_password=False,
            expected_id=expected_id,
        )
    except AccountConflict:
        raise SystemExit(
            f"La boîte « {address} » existe déjà sur le serveur de messagerie mais "
            "n'est pas reconnue comme gérée par Pierre (adresse identique, preuve "
            "absente) : elle est laissée en l'état, à traiter manuellement."
        )


async def ensure_hotel_mailboxes(
    cur,
    admin,
    *,
    org_id: int,
    domain: str,
    mailboxes: tuple[dataset.Mailbox, ...],
    password: str,
    token: str,
    log=print,
) -> list[int]:
    """Crée (ou rattache) les boîtes demandées à **cet** hôtel, dans l'ordre.

    Renvoie la liste des identifiants, dans l'ordre de la liste d'entrée — c'est
    elle qui alimente le rattachement explicite de la direction. Un rejeu rend les
    **mêmes** identifiants et préserve les identifiants chiffrés des boîtes déjà
    en service. Le rattachement Stalwart passe par une **preuve** (voir
    `_ensure_account_with_proof`) : ni secret réinitialisé, ni compte tiers écrasé.
    """
    mailbox_ids: list[int] = []
    for mailbox in mailboxes:
        owner = dataset.mailbox_owner_org(cur, mailbox.address)
        if owner is not None and owner != org_id:
            raise SystemExit(
                f"La boîte « {mailbox.address} » est déjà rattachée à un autre hôtel "
                f"(org_id={owner}) : rattachement refusé."
            )
        mailbox_id = dataset.upsert_mailbox(cur, org_id, mailbox)
        await _ensure_account_with_proof(
            cur,
            admin,
            mailbox_id=mailbox_id,
            address=mailbox.address,
            display_name=mailbox.display_name,
            password=password,
            domain=domain,
        )
        dataset.set_credentials(cur, mailbox_id, token, only_if_missing=True)
        mailbox_ids.append(mailbox_id)
        log(f"📬 Boîte prête (id={mailbox_id}) : {mailbox.address}")
    return mailbox_ids


async def provision(
    conn,
    admin,
    *,
    domain: str,
    spec: str,
    log=print,
) -> list[int]:
    """Ajoute les boîtes `spec` à l'hôtel déjà préparé pour `domain`.

    C'est l'entrée de la commande opérateur `fixtures mailboxes` : elle **ne
    prépare rien d'autre** que les boîtes demandées. Elle **n'ouvre aucun droit**
    (ni direction, ni membre) : une boîte créée ici devient disponible pour
    attribution depuis Pierre. Rejouable : un rejeu rend les **mêmes**
    identifiants et préserve les boîtes déjà en service.
    """
    domain = domain.strip().lower()
    mailboxes = dataset.parse_mailboxes(spec, domain)
    password = settings.new_mailbox_password()
    token = settings.cipher().encrypt(password.encode("utf-8")).decode("ascii")
    try:
        with conn.cursor() as cur:
            org_id = resolve_org_id(cur, domain)
            mailbox_ids = await ensure_hotel_mailboxes(
                cur,
                admin,
                org_id=org_id,
                domain=domain,
                mailboxes=mailboxes,
                password=password,
                token=token,
                log=log,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return mailbox_ids


async def reconcile(
    conn,
    admin,
    *,
    domain: str | None = None,
    org_id: int | None = None,
    dry_run: bool = False,
    log=print,
) -> dict:
    """Rapproche les boîtes **déjà en service** d'un identifiant Stalwart manquant.

    Entrée de la commande opérateur `fixtures reconcile` : les boîtes créées
    **avant** la colonne `stalwart_account_id` (migration 007) n'en portent pas.
    Le rapprochement rétablit cette **preuve** en réutilisant la logique partagée
    (`app.services.mailboxes.reconcile_mailboxes`) : session JMAP ouverte avec le
    **secret prévu** de la boîte, identifiant **enregistré** seulement s'il est
    **prouvé** — **aucun** secret réinitialisé, **aucun** message, brouillon ou
    rattachement modifié.

    Le périmètre est **borné** : `domain` (résolu en `org_id`) ou `org_id` ciblent
    un hôtel ; sans l'un ni l'autre, **toutes** les boîtes sans preuve sont
    examinées. `dry_run=True` n'écrit rien et rend le rapport de ce qui **serait**
    fait. **Rejouable** : un second passage ne retrouve plus les boîtes rapprochées.

    **Ambiguité** (secret illisible, compte tiers, absent ou suspendu) ⇒ la boîte
    est signalée dans `ambiguous` et **laissée en service**, à traiter manuellement.
    Une panne de lecture Stalwart reste **circonscrite** à la boîte concernée.

    Renvoie le rapport `{"checked", "reconciled", "ambiguous", "dry_run"}`.
    """
    repo = PgRepo(conn)
    if domain is not None:
        with conn.cursor() as cur:
            org_id = resolve_org_id(cur, domain)
    try:
        report = await service.reconcile_mailboxes(
            repo,
            admin,
            settings.cipher(),
            org_id=org_id,
            dry_run=dry_run,
            log=log,
        )
        if not dry_run:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    return report


__all__ = ["resolve_org_id", "ensure_hotel_mailboxes", "provision", "reconcile"]
