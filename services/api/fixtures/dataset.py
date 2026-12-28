"""Définition et provisionnement du jeu de données de test (tâche T02).

Le provisionnement écrit dans PostgreSQL (organisations, utilisateurs, boîtes) et crée les
comptes correspondants dans Stalwart, puis chiffre le mot de passe déterministe de chaque
boîte en base (`mailboxes.credentials_encrypted`), exactement comme la route mail le
déchiffre. PostgreSQL sert de source de vérité pour l'organisation ; Stalwart pour
l'authentification du courrier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app import access, validation
from app.security import hash_password
from app.services.stalwart_admin import StalwartAdmin

from . import settings

# Palette des étiquettes de couleur : la **première** boîte (celle par défaut)
# reçoit la première teinte, les suivantes tournent dans l'ordre.
DEFAULT_MAILBOX_COLORS = ("#18181b", "#0f766e", "#7c3aed", "#b45309", "#0369a1", "#be123c")


@dataclass(frozen=True)
class Mailbox:
    address: str
    display_name: str
    color_tag: str
    is_default: bool = False


@dataclass(frozen=True)
class Organization:
    name: str
    domain: str
    plan: str
    client_email: str
    client_password: str
    client_name: str
    mailboxes: tuple[Mailbox, ...]


ADMIN_EMAIL = "admin@pierre-ai.fr"
ADMIN_PASSWORD = "admin1234"

# Domaine de chaque hôtel, surchargeable (« rattache le domaine réel du site à
# l'hôtel pilote ») : en préproduction, `FIXTURE_HOTEL_A_DOMAIN=hotel-pilote.pierre-ai.fr`
# fait dériver la clé de collecte `site-hotel-pilote-pierre-ai-fr` et les boîtes
# `…@hotel-pilote.pierre-ai.fr`. Les valeurs par défaut (`*.localhost`) gardent la
# recette locale inchangée.
HOTEL_A_DOMAIN = settings.HOTEL_A_DOMAIN
HOTEL_B_DOMAIN = settings.HOTEL_B_DOMAIN

HOTEL_A = Organization(
    name="Hôtel A",
    domain=HOTEL_A_DOMAIN,
    plan="heberge",
    client_email=f"direction@{HOTEL_A_DOMAIN}",
    client_password="hotel1234",
    client_name="Direction Hôtel A",
    mailboxes=(
        Mailbox(f"contact@{HOTEL_A_DOMAIN}", "Réception", "#18181b", True),
        Mailbox(f"reservations@{HOTEL_A_DOMAIN}", "Réservations", "#0f766e"),
        Mailbox(f"direction@{HOTEL_A_DOMAIN}", "Direction", "#7c3aed"),
    ),
)

HOTEL_B = Organization(
    name="Hôtel B",
    domain=HOTEL_B_DOMAIN,
    plan="analyse",
    client_email=f"direction@{HOTEL_B_DOMAIN}",
    client_password="hotelB1234",
    client_name="Direction Hôtel B",
    mailboxes=(
        Mailbox(f"direction@{HOTEL_B_DOMAIN}", "Direction", "#b45309", True),
    ),
)

ORGANIZATIONS = (HOTEL_A, HOTEL_B)

# Destinataire local de test : boîte de capture hors organisations, cible des envois.
CAPTURE_ADDRESS = "boite@capture.localhost"
CAPTURE_DESCRIPTION = "Boîte de capture des envois de test"


def mailbox_addresses() -> list[str]:
    return [mailbox.address for org in ORGANIZATIONS for mailbox in org.mailboxes]


def parse_mailboxes(spec: str, domain: str) -> tuple[Mailbox, ...]:
    """Analyse une liste de boîtes « adresse[:Nom affiché], ... » pour un domaine.

    Le format, volontairement court, est celui d'une commande opérateur :

    * `reservation` ou `reservation@hotel-pilote.pierre-ai.fr` →
      `reservation@<domain>` (le domaine de l'hôtel est appliqué s'il manque) ;
    * le **nom affiché** suit `:` (défaut : la partie locale capitalisée) ;
    * l'adresse est **validée par `app.validation`** (même règle que l'API :
      invitations, comptes) et normalisée en minuscules ; un **doublon** est
      refusé ;
    * la **première** boîte de la liste est la boîte **par défaut**.

    Toute anomalie arrête l'opérateur avec un message précis (`SystemExit`),
    comme `settings.pilot_env()` : rien n'est créé tant que la liste n'est pas
    valide.
    """
    entries = [chunk.strip() for chunk in (spec or "").split(",")]
    entries = [chunk for chunk in entries if chunk]
    if not entries:
        raise SystemExit("Aucune boîte demandée : renseigne au moins une adresse.")

    mailboxes: list[Mailbox] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        local, _, name = entry.partition(":")
        address = local.strip()
        if "@" not in address:
            address = f"{address}@{domain}"
        address = validation.normalize_email(address)
        error = validation.email_error(address)
        if error:
            raise SystemExit(f"Boîte invalide « {entry} » : {error}")
        if address in seen:
            raise SystemExit(f"Boîte en double dans la liste : {address}")
        seen.add(address)
        display = name.strip() or address.split("@", 1)[0].replace(".", " ").capitalize()
        mailboxes.append(
            Mailbox(
                address,
                display,
                DEFAULT_MAILBOX_COLORS[index % len(DEFAULT_MAILBOX_COLORS)],
                index == 0,
            )
        )
    return tuple(mailboxes)


# --- Accès PostgreSQL -------------------------------------------------------------


def upsert_org(cur, name: str, domain: str, plan: str) -> int:
    cur.execute(
        """
        INSERT INTO organizations (name, domain, plan)
        VALUES (%s, %s, %s)
        ON CONFLICT (domain) DO UPDATE SET name = EXCLUDED.name, plan = EXCLUDED.plan
        RETURNING id
        """,
        (name, domain, plan),
    )
    return cur.fetchone()[0]


def upsert_user(
    cur,
    org_id,
    email: str,
    password: str,
    full_name: str,
    role: str,
    *,
    preserve_password: bool = False,
) -> int:
    """Crée ou met à jour un utilisateur.

    `preserve_password=True` laisse **intact** le mot de passe déjà en base : un
    rejeu de provisionnement (recette du pilote public) ne remet donc jamais un
    mot de passe à sa valeur d'origine, et ne casse pas un compte dont le mot de
    passe a été changé depuis.

    `org_id` ne **remplace jamais** un rattachement existant par `NULL`
    (`COALESCE`) : un rejeu qui déclare le super-admin « sans organisation »
    (`org_id=None`) **conserve** l'organisation à laquelle il a été rattaché
    depuis (par ex. l'organisation Pierre) — un premier rattachement explicite
    est ainsi distingué d'un rejeu non destructif.
    """
    password_update = "" if preserve_password else "password_hash = EXCLUDED.password_hash,"
    cur.execute(
        f"""
        INSERT INTO users (org_id, email, password_hash, full_name, role)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (email) DO UPDATE SET
            org_id = COALESCE(EXCLUDED.org_id, users.org_id),
            {password_update}
            full_name = EXCLUDED.full_name,
            role = EXCLUDED.role
        RETURNING id
        """,
        (org_id, email, hash_password(password), full_name, role),
    )
    return cur.fetchone()[0]


def upsert_mailbox(cur, org_id: int, mailbox: Mailbox) -> int:
    cur.execute(
        """
        INSERT INTO mailboxes
            (org_id, address, display_name, color_tag, signature_html,
             stalwart_principal, credentials_encrypted, is_default)
        VALUES (%s, %s, %s, %s, '', %s, '<a-chiffrer>', %s)
        ON CONFLICT (address) DO UPDATE SET
            org_id = EXCLUDED.org_id,
            display_name = EXCLUDED.display_name,
            color_tag = EXCLUDED.color_tag,
            is_default = EXCLUDED.is_default
        RETURNING id
        """,
        (org_id, mailbox.address, mailbox.display_name, mailbox.color_tag,
         mailbox.address, mailbox.is_default),
    )
    return cur.fetchone()[0]


def mailbox_owner_org(cur, address: str) -> int | None:
    """Hôtel (`org_id`) auquel une boîte est **déjà** rattachée, ou `None` si neuve.

    Sert à **refuser** le rattachement d'une boîte qui appartient à un autre
    hôtel : sans ce contrôle, l'`ON CONFLICT (address) DO UPDATE` de
    `upsert_mailbox` déplacerait silencieusement la boîte d'une organisation à
    l'autre.
    """
    cur.execute("SELECT org_id FROM mailboxes WHERE address = %s", (address,))
    row = cur.fetchone()
    return row[0] if row else None


def set_credentials(cur, mailbox_id: int, token: str, *, only_if_missing: bool = False) -> None:
    """Pose les identifiants chiffrés d'une boîte.

    `only_if_missing=True` n'écrit que sur une boîte qui n'en a pas encore (ligne
    créée par `upsert_mailbox`, marquée `<a-chiffrer>`) : un rejeu préserve alors
    les identifiants d'une boîte déjà en service.
    """
    condition = (
        " AND (credentials_encrypted IS NULL OR credentials_encrypted = '<a-chiffrer>')"
        if only_if_missing
        else ""
    )
    cur.execute(
        f"UPDATE mailboxes SET credentials_encrypted = %s WHERE id = %s{condition}",
        (token, mailbox_id),
    )


def mailbox_account(cur, mailbox_id: int):
    """Preuve et secret d'une boîte déjà en base : `(stalwart_account_id, chiffré)`.

    Sert au **rapprochement** des boîtes provisionnées **avant** la migration 007 :
    sans identifiant enregistré, on rapproche par le **secret** déjà chiffré (voir
    `mailboxes.ensure_hotel_mailboxes`). Renvoie `None` si la boîte n'existe pas.
    """
    cur.execute(
        "SELECT stalwart_account_id, credentials_encrypted FROM mailboxes WHERE id = %s",
        (mailbox_id,),
    )
    return cur.fetchone()


def set_stalwart_account_id(cur, mailbox_id: int, account_id: str) -> None:
    """Enregistre la **preuve de rattachement** d'une boîte, **sans rien d'autre**.

    N'écrit que `stalwart_account_id` **et seulement s'il manque** (`IS NULL`) : ni
    le secret, ni l'état, ni les messages, ni les rattachements. **Rejouable** : un
    rapprochement déjà appliqué n'a plus d'effet.
    """
    cur.execute(
        "UPDATE mailboxes SET stalwart_account_id = %s"
        " WHERE id = %s AND stalwart_account_id IS NULL",
        (account_id, mailbox_id),
    )


def stored_password(token: str | None) -> str | None:
    """Mot de passe clair déjà chiffré pour une boîte, ou `None` si illisible.

    La valeur `'<a-chiffrer>'` pose la ligne d'une boîte **neuve** (voir
    `upsert_mailbox`) : elle ne porte aucun secret. Un jeton illisible (clé de
    chiffrement tournée, valeur corrompue) rend `None`.
    """
    if not token or token == "<a-chiffrer>":
        return None
    try:
        return settings.cipher().decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:
        return None


async def proven_account_id(cur, admin, *, mailbox_id: int, address: str) -> str | None:
    """Identifiant Stalwart **prouvé** d'une boîte : enregistré, ou retrouvé par le secret.

    Preuve de propriété : l'identifiant **déjà enregistré** (`stalwart_account_id`,
    migration 007), ou, à défaut, une session JMAP ouverte avec le **secret prévu**
    de la boîte (`StalwartAdmin.identify_account`). Un identifiant retrouvé par le
    secret est **enregistré** (rapprochement rejouable). Une **adresse identique
    seule ne suffit jamais** : sans preuve, on rend `None` — aucun compte tiers
    n'est adopté ni supprimé.
    """
    record = mailbox_account(cur, mailbox_id) or ()
    stored_account_id = record[0] if record else None
    if stored_account_id is not None:
        return stored_account_id
    password = stored_password(record[1] if record else None)
    if password is None:
        return None
    proven = await admin.identify_account(address, password)
    if proven is not None:
        set_stalwart_account_id(cur, mailbox_id, proven)
    return proven


def is_provisioned(cur, user_id: int) -> bool:
    """Le compte a-t-il **déjà** été provisionné (marqueur posé) ?

    Sert au **rejeu** du pilote : `grant_hotel_admin` ne doit **ni** reposer le
    rôle, **ni** réattribuer les boîtes d'un compte déjà provisionné — sans quoi un
    rejeu **rétablirait** un rôle ou une boîte que l'opérateur a retirés depuis
    Pierre. Le marqueur `access_migrated_at` est posé à la **première** attribution
    (et par la migration 003 pour les comptes historiques) : sa **seule présence**
    signe un compte déjà provisionné.

    Le **rôle courant** n'entre **pas** dans la décision : une direction
    volontairement repassée « membre » depuis Pierre reste un compte provisionné,
    et un rejeu doit **la laisser membre** — sa promotion éventuelle est une action
    **explicite** dans Admin Pierre, jamais un effet de bord du provisionnement.
    """
    cur.execute("SELECT access_migrated_at FROM users WHERE id = %s", (user_id,))
    row = cur.fetchone()
    return row is not None and row[0] is not None


def grant_hotel_admin(cur, user_id: int, mailbox_ids: list[int]) -> None:
    """Fait d'un compte l'**admin de son hôtel** et lui rattache **ses** boîtes.

    C'est le rôle attendu pour le premier compte du pilote (« direction ») : sans
    lui, le compte reste un **membre** avec **zéro** permission, **zéro** boîte et
    donc **aucune** page d'arrivée — un identifiant sans accès à Pierre.

    * `org_role = 'admin'` : les droits (Dashboard, « Gérer mon hôtel »,
      messagerie…) découlent du **rôle** (`access.permissions_for`), jamais d'une
      liste stockée — c'est la règle du lot « Comptes et permissions hôtel ».
    * les boîtes sont rattachées **explicitement** dans `user_mailboxes` (une liste
      vide vaut zéro boîte) ; un rattachement déjà présent n'est **pas** réécrit
      (rejeu non destructif).
    * `access_migrated_at` est posé s'il manque : un compte né **après** la bascule
      ne doit jamais être repris par le backfill d'un rejeu de la migration 003.
    """
    cur.execute(
        "UPDATE users SET org_role = %s,"
        " access_migrated_at = COALESCE(access_migrated_at, NOW())"
        " WHERE id = %s",
        (access.ORG_ROLE_ADMIN, user_id),
    )
    attach_mailboxes(cur, user_id, mailbox_ids)


def attach_mailboxes(cur, user_id: int, mailbox_ids: list[int]) -> None:
    """Rattache **explicitement** des boîtes à un login.

    L'écriture est idempotente pour un lien **déjà présent** (`ON CONFLICT DO
    NOTHING`) : rattacher deux fois la même boîte ne la duplique pas. Ce n'est en
    revanche **pas** cette fonction qui protège un **retrait** : l'appeler après un
    retrait rétablirait le lien. La distinction entre le **premier rattachement
    explicite** et un **rejeu** se fait donc en amont (voir
    `pilot.attach_super_admin`) — on ne l'appelle **qu'à** ce premier rattachement.
    Une liste vide ne touche à rien.
    """
    if not mailbox_ids:
        return
    cur.executemany(
        "INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (%s, %s)"
        " ON CONFLICT DO NOTHING",
        [(user_id, mailbox_id) for mailbox_id in mailbox_ids],
    )


def find_user_state(cur, email: str):
    """État du login **existant** : `(id, org_id, role)`, ou `None` s'il est absent.

    Le raccordement du super-admin **rattache un login déjà déployé** : il lui faut
    son identifiant (ne jamais le recréer), son **organisation actuelle** — pour
    distinguer un **premier rattachement explicite** (`org_id` encore vide ou
    différent) d'un **rejeu** (déjà rattaché) — et son **rôle global** (n'accepter
    qu'un super-admin). Un login absent doit arrêter l'opérateur, pas fabriquer un
    compte parallèle.
    """
    cur.execute(
        "SELECT id, org_id, role FROM users WHERE email = %s", (email.strip().lower(),)
    )
    return cur.fetchone()


def attach_user_to_org(cur, user_id: int, org_id: int) -> None:
    """Rattache un login **existant** à une organisation.

    N'écrit **que** `org_id` : l'identité, le mot de passe et les rôles (global et
    d'hôtel) sont **préservés** — un rejeu ne défait donc rien.
    """
    cur.execute("UPDATE users SET org_id = %s WHERE id = %s", (org_id, user_id))


def site_key(domain: str) -> str:
    """Clé de collecte dérivée du domaine — **même règle** que la migration 002."""
    return "site-" + re.sub(r"[^a-z0-9]+", "-", domain.strip().lower())


def ensure_site(cur, org_id: int, domain: str) -> str:
    """Rattache un site (clé de collecte) à une organisation, comme la migration 002.

    La migration 002 amorce les sites des organisations **déjà** en base. Un hôtel
    créé **après** la migration — c'est le cas du pilote, provisionné après les
    migrations — n'en a aucun : sans ce rattachement, la balise de mesure du site
    serait refusée par la collecte (`get_site_by_key` ne trouverait rien).

    Idempotent : la clé déjà attribuée est rendue telle quelle ; une collision de
    « slug » est suffixée (`-2`, `-3`, …) sans jamais reprendre une clé existante.
    """
    cur.execute("SELECT site_key FROM sites WHERE domain = %s", (domain,))
    existing = cur.fetchone()
    if existing is not None:
        return existing[0]

    base = site_key(domain)
    candidate, suffix = base, 2
    while True:
        cur.execute("SELECT 1 FROM sites WHERE site_key = %s", (candidate,))
        if cur.fetchone() is None:
            break
        candidate, suffix = f"{base}-{suffix}", suffix + 1
    cur.execute(
        "INSERT INTO sites (org_id, domain, site_key) VALUES (%s, %s, %s)",
        (org_id, domain, candidate),
    )
    return candidate


def clear_organizations(conn) -> int:
    """Supprime les organisations du jeu de données (les boîtes et utilisateurs suivent)."""
    domains = [org.domain for org in ORGANIZATIONS]
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM organizations WHERE domain = ANY(%s)", (domains,)
        )
        removed = cur.rowcount
    conn.commit()
    return removed


# --- Provisionnement --------------------------------------------------------------


async def _proven_id_for_removal(conn, admin, address: str) -> str | None:
    """Identifiant distant **prouvé** d'une adresse du jeu, ou `None` (rien de prouvé).

    Pour une boîte du jeu, on réutilise la preuve partagée (`proven_account_id`) ;
    pour la boîte de capture (hors table `mailboxes`), on ne reconnaît le compte que
    si le **mot de passe de capture prévu** l'ouvre. Dans tous les cas, une adresse
    identique seule ne prouve **rien** : le compte est laissé en l'état.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM mailboxes WHERE address = %s", (address,))
        row = cur.fetchone()
        if row is not None:
            return await proven_account_id(cur, admin, mailbox_id=row[0], address=address)
    return await admin.identify_account(address, settings.CAPTURE_PASSWORD)


async def _clear_stalwart(conn, admin, log) -> None:
    for address in [*mailbox_addresses(), CAPTURE_ADDRESS]:
        account_id = await _proven_id_for_removal(conn, admin, address)
        if account_id is None:
            # Aucune preuve de propriété : on ne supprime **jamais** sur la seule
            # égalité d'adresse — un compte tiers reste intact.
            continue
        try:
            removed = await admin.remove_account(address, expected_id=account_id)
        except AccountConflict:
            continue
        if removed:
            log(f"   Stalwart : compte {address} supprimé")
    # Les domaines doivent être vides avant d'être supprimés.
    for org in ORGANIZATIONS:
        if org.domain != HOTEL_A.domain and await admin.remove_domain(org.domain):
            log(f"   Stalwart : domaine {org.domain} supprimé")
    if await admin.remove_domain("capture.localhost"):
        log("   Stalwart : domaine capture.localhost supprimé")


async def ensure_capture_mailbox(admin, *, log=print) -> str:
    """Garantit la boîte de **capture** (hors table `mailboxes`), **rejouable**.

    Sa preuve de propriété **ne peut pas** venir de la base : sur un **rejeu**, on
    ouvre une session JMAP avec le **secret de capture configuré**
    (`settings.CAPTURE_PASSWORD`). S'il ouvre le compte distant, son identifiant est
    la preuve et le compte est **réutilisé** tel quel — **secret et messages
    préservés**. Un compte **absent** est créé. Un compte **homonyme** ouvert par un
    **autre** secret n'est **pas** prouvé : `ensure_account` lève `AccountConflict`
    et le compte trouvé reste **intact**.
    """
    capture_id = await admin.identify_account(CAPTURE_ADDRESS, settings.CAPTURE_PASSWORD)
    account_id = await admin.ensure_account(
        CAPTURE_ADDRESS,
        settings.CAPTURE_PASSWORD,
        description=CAPTURE_DESCRIPTION,
        reset_password=False,
        expected_id=capture_id,
    )
    log(f"🧪 Destinataire de capture prêt : {CAPTURE_ADDRESS}")
    return account_id


async def prepare(conn, admin: StalwartAdmin, *, reset: bool = False, log=print) -> None:
    """Rend le jeu de données disponible et reproductible. Idempotent."""
    if reset:
        await _clear_stalwart(conn, admin, log)
        removed = clear_organizations(conn)
        log(f"♻️  Réinitialisation : {removed} organisation(s) supprimée(s) en base")

    token = settings.cipher().encrypt(settings.MAILBOX_PASSWORD.encode("utf-8")).decode("ascii")
    try:
        with conn.cursor() as cur:
            admin_id = upsert_user(
                cur, None, ADMIN_EMAIL, ADMIN_PASSWORD, "Enzo (Super Admin)", "admin"
            )
            log(f"👤 Super-admin prêt (id={admin_id}) : {ADMIN_EMAIL}")

            for org in ORGANIZATIONS:
                org_id = upsert_org(cur, org.name, org.domain, org.plan)
                upsert_user(
                    cur, org_id, org.client_email, org.client_password,
                    org.client_name, "client",
                )
                log(f"🏨 {org.name} prête (id={org_id}) : {org.domain}")
                for mailbox in org.mailboxes:
                    mailbox_id = upsert_mailbox(cur, org_id, mailbox)
                    # Preuve de propriété **avant** toute écriture : l'identifiant
                    # déjà enregistré, ou le compte reconnu par le **secret prévu**
                    # (une adresse identique ne suffit pas) — jamais un compte tiers.
                    expected_id = await proven_account_id(
                        cur, admin, mailbox_id=mailbox_id, address=mailbox.address
                    )
                    account_id = await admin.ensure_account(
                        mailbox.address,
                        settings.MAILBOX_PASSWORD,
                        description=f"{mailbox.display_name} — {org.name}",
                        reset_password=False,
                        expected_id=expected_id,
                    )
                    # L'identifiant **confirmé** est enregistré dès la création : la
                    # boîte est gérable depuis la console sans `fixtures reconcile`.
                    set_stalwart_account_id(cur, mailbox_id, account_id)
                    set_credentials(cur, mailbox_id, token)
                    log(f"📬 Boîte prête (id={mailbox_id}) : {mailbox.address}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # Boîte de **capture** : hors table `mailboxes`, sa preuve vient du **secret de
    # capture configuré** (voir `ensure_capture_mailbox`), jamais de la base.
    await ensure_capture_mailbox(admin, log=log)
