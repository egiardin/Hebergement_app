"""Définition et provisionnement du jeu de données de test (tâche T02).

Le provisionnement écrit dans PostgreSQL (organisations, utilisateurs, boîtes) et crée les
comptes correspondants dans Stalwart, puis chiffre le mot de passe déterministe de chaque
boîte en base (`mailboxes.credentials_encrypted`), exactement comme la route mail le
déchiffre. PostgreSQL sert de source de vérité pour l'organisation ; Stalwart pour
l'authentification du courrier.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.security import hash_password
from app.services.stalwart_admin import StalwartAdmin

from . import settings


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

HOTEL_A = Organization(
    name="Hôtel A",
    domain="hotel-a.localhost",
    plan="heberge",
    client_email="direction@hotel-a.localhost",
    client_password="hotel1234",
    client_name="Direction Hôtel A",
    mailboxes=(
        Mailbox("contact@hotel-a.localhost", "Réception", "#18181b", True),
        Mailbox("reservations@hotel-a.localhost", "Réservations", "#0f766e"),
        Mailbox("direction@hotel-a.localhost", "Direction", "#7c3aed"),
    ),
)

HOTEL_B = Organization(
    name="Hôtel B",
    domain="hotel-b.localhost",
    plan="analyse",
    client_email="direction@hotel-b.localhost",
    client_password="hotelB1234",
    client_name="Direction Hôtel B",
    mailboxes=(
        Mailbox("direction@hotel-b.localhost", "Direction", "#b45309", True),
    ),
)

ORGANIZATIONS = (HOTEL_A, HOTEL_B)

# Destinataire local de test : boîte de capture hors organisations, cible des envois.
CAPTURE_ADDRESS = "boite@capture.localhost"
CAPTURE_DESCRIPTION = "Boîte de capture des envois de test"


def mailbox_addresses() -> list[str]:
    return [mailbox.address for org in ORGANIZATIONS for mailbox in org.mailboxes]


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


def upsert_user(cur, org_id, email: str, password: str, full_name: str, role: str) -> int:
    cur.execute(
        """
        INSERT INTO users (org_id, email, password_hash, full_name, role)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (email) DO UPDATE SET
            org_id = EXCLUDED.org_id,
            password_hash = EXCLUDED.password_hash,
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


def set_credentials(cur, mailbox_id: int, token: str) -> None:
    cur.execute(
        "UPDATE mailboxes SET credentials_encrypted = %s WHERE id = %s",
        (token, mailbox_id),
    )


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


async def _clear_stalwart(admin: StalwartAdmin, log) -> None:
    for address in [*mailbox_addresses(), CAPTURE_ADDRESS]:
        if await admin.remove_account(address):
            log(f"   Stalwart : compte {address} supprimé")
    # Les domaines doivent être vides avant d'être supprimés.
    for org in ORGANIZATIONS:
        if org.domain != HOTEL_A.domain and await admin.remove_domain(org.domain):
            log(f"   Stalwart : domaine {org.domain} supprimé")
    if await admin.remove_domain("capture.localhost"):
        log("   Stalwart : domaine capture.localhost supprimé")


async def prepare(conn, admin: StalwartAdmin, *, reset: bool = False, log=print) -> None:
    """Rend le jeu de données disponible et reproductible. Idempotent."""
    if reset:
        await _clear_stalwart(admin, log)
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
                    await admin.ensure_account(
                        mailbox.address,
                        settings.MAILBOX_PASSWORD,
                        description=f"{mailbox.display_name} — {org.name}",
                    )
                    set_credentials(cur, mailbox_id, token)
                    log(f"📬 Boîte prête (id={mailbox_id}) : {mailbox.address}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    await admin.ensure_account(
        CAPTURE_ADDRESS, settings.CAPTURE_PASSWORD, description=CAPTURE_DESCRIPTION
    )
    log(f"🧪 Destinataire de capture prêt : {CAPTURE_ADDRESS}")
