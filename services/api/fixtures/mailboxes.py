"""Gestion opérateur des **boîtes d'un hôtel** : préparation, ajout, rejeu.

Une boîte se crée en **deux temps** — le compte de messagerie dans Stalwart
(l'authentification du courrier) et la ligne `mailboxes` rattachée à **un** hôtel
dans Pierre (la source de vérité). Ce module tient les deux ensemble et applique
les mêmes garanties qu'un déploiement réel :

* **idempotent** : rejouer la commande ne crée aucun doublon ; l'identifiant d'une
  boîte déjà en service n'est **jamais** réécrit (`credentials_encrypted` posé
  seulement s'il manque, mot de passe Stalwart préservé) ;
* **borné à un hôtel** : une adresse déjà rattachée à **un autre** hôtel est
  **refusée** au lieu d'être déplacée silencieusement ;
* **une boîte nouvelle n'ouvre aucun droit** : elle devient disponible pour
  attribution depuis Pierre (« Gérer mon hôtel ») — un membre ne la reçoit pas
  tant qu'on ne la lui attribue pas.

La liste est saisie par l'opérateur (`dataset.parse_mailboxes`) : les adresses
sont validées et le domaine de l'hôtel est appliqué automatiquement.
"""

from __future__ import annotations

from . import dataset, settings


def resolve_org_id(cur, domain: str) -> int:
    """Identifiant de l'hôtel (`organizations.id`) pour un domaine, ou arrêt nommé."""
    cur.execute("SELECT id FROM organizations WHERE domain = %s", (domain.strip().lower(),))
    row = cur.fetchone()
    if row is None:
        raise SystemExit(f"Aucun hôtel pour le domaine « {domain} » : prépare-le d'abord.")
    return row[0]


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
    en service.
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
        await admin.ensure_account(
            mailbox.address,
            password,
            description=f"{mailbox.display_name} — {domain}",
            reset_password=False,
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


__all__ = ["resolve_org_id", "ensure_hotel_mailboxes", "provision"]
