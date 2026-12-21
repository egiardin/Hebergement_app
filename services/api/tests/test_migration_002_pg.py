"""Tests — migration 002 et 003 sur **PostgreSQL 16 réel** : couverture de `002`.

La migration `002_dashboard_site_events.sql` crée les tables `sites` et
`site_events` et **amorce** un site par organisation (clé de collecte **dérivée
du domaine**). Elle doit être :

* appliquable sur une **base neuve** (après `db/init.sql`) ;
* appliquable sur une **copie peuplée** (comptes et accès **préservés**) ;
* **idempotente** — un rejeu ne réécrit ni les clés existantes, ni les
  événements déjà collectés ;
* **sans collision** — deux domaines distincts produisant le même « slug »
  reçoivent des clés suffixées (`-2`, `-3`, …).

La couverture de la migration `003` vit dans `test_migration_pg.py`. Ce module
comble le volet `002` demandé par le lot « préproduction reproductible ».

Isolation : chaque test crée un **schéma jetable** et le supprime à la fin.
Exécution (un serveur PostgreSQL 16 joignable) :

    docker run -d --rm --name pierre_pg_mig \\
        -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=supersecret_local \\
        -e POSTGRES_DB=hebergeur_ia -p 55432:5432 postgres:16-alpine
    TEST_DATABASE_URL=postgresql://admin:supersecret_local@localhost:55432/hebergeur_ia \\
        pytest services/api/tests/test_migration_002_pg.py

Si aucun serveur n'est joignable, le module est **ignoré** (suite verte hors
infrastructure).
"""
import os
import uuid

import psycopg2
import pytest

from app.config import DATABASE_URL

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or DATABASE_URL
MIGRATION_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "002_dashboard_site_events.sql"
)

# Base gelée (`db/init.sql`) : uniquement les tables touchées par 002 et les
# mesures de préservation (comptes, rattachements de boîtes).
BASE_DDL = """
CREATE TABLE organizations (
    id     SERIAL PRIMARY KEY,
    name   TEXT NOT NULL,
    domain TEXT UNIQUE NOT NULL,
    plan   TEXT NOT NULL DEFAULT 'analyse' CHECK (plan IN ('heberge', 'analyse')),
    stripe_customer_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE users (
    id            SERIAL PRIMARY KEY,
    org_id        INTEGER REFERENCES organizations(id) ON DELETE CASCADE,
    email         TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name     TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'client' CHECK (role IN ('client', 'admin')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE mailboxes (
    id                    SERIAL PRIMARY KEY,
    org_id                INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    address               TEXT UNIQUE NOT NULL,
    display_name          TEXT NOT NULL,
    color_tag             TEXT NOT NULL DEFAULT '#18181b',
    signature_html        TEXT NOT NULL DEFAULT '',
    stalwart_principal    TEXT NOT NULL,
    credentials_encrypted TEXT NOT NULL,
    is_default            BOOLEAN NOT NULL DEFAULT FALSE,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE user_mailboxes (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, mailbox_id)
);
"""


def _migration_sql() -> str:
    with open(MIGRATION_PATH, encoding="utf-8") as handle:
        return handle.read()


def _apply_migration(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(_migration_sql())


@pytest.fixture()
def pg():
    try:
        conn = psycopg2.connect(TEST_DATABASE_URL, connect_timeout=3)
    except psycopg2.OperationalError:
        pytest.skip("PostgreSQL 16 injoignable : test de migration 002 ignoré.")

    conn.autocommit = True
    schema = f"site_mig_{uuid.uuid4().hex[:10]}"
    with conn.cursor() as cur:
        cur.execute(f'CREATE SCHEMA "{schema}"')
        cur.execute(f'SET search_path TO "{schema}"')
        cur.execute(BASE_DDL)
    try:
        yield conn
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA "{schema}" CASCADE')
        conn.close()


def _orgs(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT id, domain, site_key FROM sites ORDER BY id")
        return {row[0]: (row[1], row[2]) for row in cur.fetchall()}


# --- 1. Base neuve : un site amorcé par organisation ------------------------

def test_002_on_fresh_database_seeds_one_site_per_org(pg):
    with pg.cursor() as cur:
        cur.execute(
            "INSERT INTO organizations (id, name, domain, plan) VALUES "
            "(1, 'Hôtel A', 'hotel-a.localhost', 'heberge'),"
            "(2, 'Resto B', 'resto-b.localhost', 'analyse')"
        )

    _apply_migration(pg)

    with pg.cursor() as cur:
        for table in ("sites", "site_events"):
            cur.execute("SELECT to_regclass(%s)", (table,))
            assert cur.fetchone()[0] == table, table
    sites = _orgs(pg)
    assert sites[1][1] == "site-hotel-a-localhost"
    assert sites[2][1] == "site-resto-b-localhost"


# --- 2. Copie peuplée : comptes et accès préservés --------------------------

def test_002_preserves_accounts_and_access(pg):
    with pg.cursor() as cur:
        cur.execute("INSERT INTO organizations (id, name, domain) VALUES (1, 'Hôtel A', 'hotel-a.localhost')")
        cur.execute(
            "INSERT INTO mailboxes (id, org_id, address, display_name, stalwart_principal,"
            " credentials_encrypted) VALUES (1, 1, 'contact@hotel-a.localhost', 'Réception',"
            " 'contact@hotel-a.localhost', 'x')"
        )
        cur.execute(
            "INSERT INTO users (id, org_id, email, password_hash, full_name, role) VALUES "
            "(1, NULL, 'admin@pierre-ai.fr', 'hash-admin', 'Enzo', 'admin'),"
            "(2, 1, 'reception@hotel-a.localhost', 'hash-2', 'Réception', 'client')"
        )
        cur.execute("INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (2, 1)")
        cur.execute("SELECT id, password_hash FROM users ORDER BY id")
        passwords_before = dict(cur.fetchall())

    _apply_migration(pg)

    with pg.cursor() as cur:
        cur.execute("SELECT id, password_hash FROM users ORDER BY id")
        assert dict(cur.fetchall()) == passwords_before  # identifiants et hachés intacts
        cur.execute("SELECT user_id, mailbox_id FROM user_mailboxes")
        assert cur.fetchall() == [(2, 1)]  # rattachements préservés
        cur.execute("SELECT COUNT(*) FROM mailboxes")
        assert cur.fetchone()[0] == 1


# --- 3. Rejeu : clés et événements préservés --------------------------------

def test_002_replay_preserves_keys_and_events(pg):
    with pg.cursor() as cur:
        cur.execute("INSERT INTO organizations (id, name, domain) VALUES (1, 'Hôtel A', 'hotel-a.localhost')")
    _apply_migration(pg)

    # Après la bascule : une clé ajustée à la main et un événement déjà collecté.
    with pg.cursor() as cur:
        cur.execute("UPDATE sites SET site_key = 'site-cle-personnalisee' WHERE domain = 'hotel-a.localhost'")
        cur.execute(
            "INSERT INTO site_events (domain, session_id, event_type, path, event_key)"
            " VALUES ('hotel-a.localhost', 's1', 'pageview', '/', 'e1')"
        )

    _apply_migration(pg)  # rejeu

    assert _orgs(pg)[1][1] == "site-cle-personnalisee"  # clé NON réécrite
    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM sites")
        assert cur.fetchone()[0] == 1  # aucun site dupliqué
        cur.execute("SELECT COUNT(*) FROM site_events")
        assert cur.fetchone()[0] == 1  # événement préservé


# --- 4. Collision de « slug » : clés suffixées ------------------------------

def test_002_slug_collision_gets_suffix(pg):
    with pg.cursor() as cur:
        # Deux domaines distincts qui se replient sur le même slug.
        cur.execute(
            "INSERT INTO organizations (id, name, domain) VALUES "
            "(1, 'Hôtel A (point)', 'hotel.a.localhost'),"
            "(2, 'Hôtel A (tiret)', 'hotel-a.localhost')"
        )

    _apply_migration(pg)

    keys = {domain: key for _id, (domain, key) in _orgs(pg).items()}
    assert keys["hotel.a.localhost"] == "site-hotel-a-localhost"
    assert keys["hotel-a.localhost"] == "site-hotel-a-localhost-2"

    # Un rejeu ne change rien (les deux clés existent déjà).
    _apply_migration(pg)
    keys_after = {domain: key for _id, (domain, key) in _orgs(pg).items()}
    assert keys_after == keys
