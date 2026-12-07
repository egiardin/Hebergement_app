"""Seed de développement : 1 super-admin + 1 hôtel de test (3 boîtes mail).

Usage (depuis services/api) :
    DATABASE_URL=postgresql://admin:supersecret_local@localhost:5432/hebergeur_ia python seed.py

Idempotent : peut être relancé sans créer de doublons.
"""
import sys

import psycopg2

from app.config import DATABASE_URL
from app.security import hash_password

ADMIN_EMAIL = "admin@pierre-ai.fr"
ADMIN_PASSWORD = "admin1234"

ORG_NAME = "Hôtel A"
ORG_DOMAIN = "hotel-a.localhost"
ORG_PLAN = "heberge"

CLIENT_EMAIL = "direction@hotel-a.localhost"
CLIENT_PASSWORD = "hotel1234"

MAILBOXES = [
    ("contact@hotel-a.localhost", "Réception", "#18181b", True),
    ("reservations@hotel-a.localhost", "Réservations", "#0f766e", False),
    ("direction@hotel-a.localhost", "Direction", "#7c3aed", False),
]


def upsert_org(cur, name, domain, plan):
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


def upsert_user(cur, org_id, email, password, full_name, role):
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


def upsert_mailbox(cur, org_id, address, display_name, color_tag, is_default):
    cur.execute(
        """
        INSERT INTO mailboxes
            (org_id, address, display_name, color_tag, signature_html,
             stalwart_principal, credentials_encrypted, is_default)
        VALUES (%s, %s, %s, %s, '', %s, %s, %s)
        ON CONFLICT (address) DO UPDATE SET
            display_name = EXCLUDED.display_name,
            color_tag = EXCLUDED.color_tag,
            is_default = EXCLUDED.is_default
        RETURNING id
        """,
        (
            org_id,
            address,
            display_name,
            color_tag,
            address,
            "<a-chiffrer-lot-1>",
            is_default,
        ),
    )
    return cur.fetchone()[0]


def main():
    print(f"🔌 Connexion à {DATABASE_URL} ...")
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            admin_id = upsert_user(cur, None, ADMIN_EMAIL, ADMIN_PASSWORD, "Enzo (Super Admin)", "admin")
            print(f"👤 Admin prêt (id={admin_id}) : {ADMIN_EMAIL} / {ADMIN_PASSWORD}")

            org_id = upsert_org(cur, ORG_NAME, ORG_DOMAIN, ORG_PLAN)
            print(f"🏨 Organisation prête (id={org_id}) : {ORG_NAME} ({ORG_DOMAIN})")

            client_id = upsert_user(cur, org_id, CLIENT_EMAIL, CLIENT_PASSWORD, "Direction Hôtel A", "client")
            print(f"👤 Client prêt (id={client_id}) : {CLIENT_EMAIL} / {CLIENT_PASSWORD}")

            for address, display_name, color_tag, is_default in MAILBOXES:
                mailbox_id = upsert_mailbox(cur, org_id, address, display_name, color_tag, is_default)
                print(f"📬 Boîte mail prête (id={mailbox_id}) : {address} ({display_name})")

        conn.commit()
        print("✅ Seed terminé.")
    except Exception as exc:  # noqa: BLE001 — affichage d'erreur lisible pour l'opérateur
        conn.rollback()
        print(f"❌ Échec du seed : {exc}", file=sys.stderr)
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
