"""Tests — Section 5 : migration 003 et transactions sur **PostgreSQL 16 réel**.

Deux familles de garanties, impossibles à établir avec le `FakeRepo` :

1. **Migration des accès** (`003_hotel_accounts_permissions.sql`) : reprise des
   accès effectifs d'avant bascule (règles 1 à 6), précontrôles bloquants,
   idempotence — un rejeu **préserve** les révocations et modifications faites
   après le premier passage (marqueur `users.access_migrated_at`).
2. **Atomicité des écritures** : la création d'un compte **et** de ses droits
   réussissent ou s'annulent ensemble ; une invitation n'est consommée qu'une fois.

Isolation : chaque test crée un **schéma jetable** dans la base pointée et le
supprime à la fin — aucun effet de bord, rejouable.

Exécution (un serveur PostgreSQL 16 joignable) — conteneur jetable, sans toucher
à `docker-compose.yml` :

    docker run -d --rm --name pierre_pg_mig \\
        -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=supersecret_local \\
        -e POSTGRES_DB=hebergeur_ia -p 55432:5432 postgres:16-alpine
    TEST_DATABASE_URL=postgresql://admin:supersecret_local@localhost:55432/hebergeur_ia \\
        pytest services/api/tests/test_migration_pg.py

Si aucun serveur n'est joignable, le module est **ignoré** (suite verte hors
infrastructure).
"""
import asyncio
import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest
from cryptography.fernet import Fernet

from app import access
from app.config import DATABASE_URL
from app.db import InvitationConflict, OrgArchived, PgRepo
from app.services import mailboxes as mailbox_service, organizations
from app.services.stalwart_admin import AccountConflict
from fixtures import dataset, mailboxes, pilot, settings

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or DATABASE_URL
MIGRATION_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "003_hotel_accounts_permissions.sql"
)
MIGRATION_002_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "002_dashboard_site_events.sql"
)
MIGRATION_005_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "005_platform_organizations.sql"
)
MIGRATION_006_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "006_organization_mailboxes.sql"
)
MIGRATION_007_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "007_mailbox_operations.sql"
)
MIGRATION_008_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "008_mailbox_permission_reference.sql"
)
MIGRATION_009_PATH = os.path.join(
    os.path.dirname(__file__), "..", "migrations", "009_workspace_invitations.sql"
)

CLIENT_PERMISSIONS = {
    "dashboard.read",
    "analytics.read",
    "documents.read",
    "mail.read",
    "mail.send",
    "mail.manage",
}

# Base gelée (`db/init.sql`) : uniquement les tables touchées par la migration et
# les mesures de préservation (documents/analytics). On ne modifie pas le fichier.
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
CREATE TABLE documents (
    id           SERIAL PRIMARY KEY,
    org_id       INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    doc_type     TEXT NOT NULL CHECK (doc_type IN ('weekly_report', 'invoice')),
    title        TEXT NOT NULL,
    period_start DATE,
    period_end   DATE,
    file_path    TEXT NOT NULL,
    amount_cents INTEGER,
    status       TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('ready', 'paid', 'pending')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE bot_hits (
    id           BIGSERIAL PRIMARY KEY,
    domain       TEXT NOT NULL,
    ts           TIMESTAMPTZ NOT NULL,
    path         TEXT NOT NULL,
    bot_name     TEXT NOT NULL,
    bot_category TEXT NOT NULL,
    hit_type     TEXT NOT NULL DEFAULT 'crawl',
    referer      TEXT NOT NULL DEFAULT '',
    bytes_sent   INTEGER NOT NULL DEFAULT 0,
    status       SMALLINT NOT NULL,
    latency_ms   REAL NOT NULL
);
"""


def _migration_sql() -> str:
    with open(MIGRATION_PATH, encoding="utf-8") as handle:
        return handle.read()


def _apply_migration(conn) -> None:
    """Chaîne réelle de bascule des accès hôtel : `003`, `005`, `006` **puis** `007`.

    `005` ajoute l'état d'organisation et le rôle porté par l'invitation ; `006`
    ajoute le quota de boîtes (`organizations.mailbox_quota`) et l'état des
    boîtes (`mailboxes.state`) ; `007` ajoute la **preuve de propriété**
    (`mailboxes.stalwart_account_id`) et le **jeton d'opération**
    (`mailboxes.op_token`, compare-and-set des retours tardifs) ainsi que l'état
    `suspending`. Le dépôt (`PgRepo`) dépend des quatre, donc la chaîne appliquée
    par ces tests reflète l'ordre de production. Les migrations sont idempotentes
    et rejouables.
    """
    with conn.cursor() as cur:
        cur.execute(_migration_sql())
    _apply_005(conn)
    _apply_006(conn)
    _apply_007(conn)
    _apply_008(conn)
    _apply_009(conn)


def _apply_005(conn) -> None:
    """Applique `005` (état d'organisation réversible + rôle d'invitation)."""
    with open(MIGRATION_005_PATH, encoding="utf-8") as handle:
        sql = handle.read()
    with conn.cursor() as cur:
        cur.execute(sql)


def _apply_006(conn) -> None:
    """Applique `006` (quota de boîtes par organisation + état des boîtes)."""
    with open(MIGRATION_006_PATH, encoding="utf-8") as handle:
        sql = handle.read()
    with conn.cursor() as cur:
        cur.execute(sql)


def _apply_007(conn) -> None:
    """Applique `007` (preuve de propriété + jeton d'opération + état `suspending`)."""
    with open(MIGRATION_007_PATH, encoding="utf-8") as handle:
        sql = handle.read()
    with conn.cursor() as cur:
        cur.execute(sql)


def _apply_008(conn) -> None:
    """Applique `008` (état de référence des permissions avant suspension)."""
    with open(MIGRATION_008_PATH, encoding="utf-8") as handle:
        sql = handle.read()
    with conn.cursor() as cur:
        cur.execute(sql)


def _apply_009(conn) -> None:
    """Applique `009` (invitations Workspace : type, login, durée, échéance d'accès)."""
    with open(MIGRATION_009_PATH, encoding="utf-8") as handle:
        sql = handle.read()
    with conn.cursor() as cur:
        cur.execute(sql)


def _apply_002(conn) -> None:
    """Applique `002` (sites/site_events) — l'ordre réel de la préproduction."""
    with open(MIGRATION_002_PATH, encoding="utf-8") as handle:
        sql = handle.read()
    with conn.cursor() as cur:
        cur.execute(sql)


@pytest.fixture()
def pg():
    """Connexion à un schéma jetable isolé (tables de base créées)."""
    try:
        conn = psycopg2.connect(TEST_DATABASE_URL, connect_timeout=3)
    except psycopg2.OperationalError:
        pytest.skip("PostgreSQL 16 injoignable : test de migration ignoré.")

    conn.autocommit = True
    schema = f"acct_mig_{uuid.uuid4().hex[:10]}"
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


@pytest.fixture()
def pg_conn_factory(pg):
    """Ouvre d'autres connexions au **même schéma jetable** que `pg`.

    Sert à provoquer deux transactions concurrentes. Ces connexions ne sont
    **pas** en autocommit : deux `INSERT` simultanés pour la même adresse (hôtel,
    e-mail) se bloquent puis l'un échoue sur l'index unique partiel — la
    contrainte réelle, impossible à reproduire avec le `FakeRepo`.
    """
    connections = []

    def make():
        with pg.cursor() as cur:
            cur.execute("SHOW search_path")
            schema = cur.fetchone()[0]
        conn = psycopg2.connect(TEST_DATABASE_URL, connect_timeout=3)
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute(f"SET search_path TO {schema}")
        conn.commit()
        connections.append(conn)
        return conn

    try:
        yield make
    finally:
        for conn in connections:
            conn.close()


def _seed(conn) -> None:
    """Copie représentative : hôtel avec boîtes, hôtel sans boîte, compte sans
    rattachement (ancien « propriétaire »), compte mono-boîte, admin Pierre."""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO organizations (id, name, domain, plan) VALUES "
            "(1, 'Hôtel A', 'hotel-a.localhost', 'heberge'),"
            "(2, 'Resto B', 'resto-b.localhost', 'analyse')"
        )
        cur.execute(
            "INSERT INTO mailboxes (id, org_id, address, display_name, stalwart_principal,"
            " credentials_encrypted) VALUES "
            "(1, 1, 'contact@hotel-a.localhost', 'Réception', 'contact@hotel-a.localhost', 'x'),"
            "(2, 1, 'resa@hotel-a.localhost', 'Réservations', 'resa@hotel-a.localhost', 'x'),"
            "(3, 1, 'direction@hotel-a.localhost', 'Direction', 'direction@hotel-a.localhost', 'x')"
        )
        cur.execute(
            "INSERT INTO users (id, org_id, email, password_hash, full_name, role) VALUES "
            "(1, NULL, 'admin@pierre-ai.fr', 'hash-admin', 'Enzo', 'admin'),"
            "(2, 1, 'proprietaire@hotel-a.localhost', 'hash-2', 'Propriétaire', 'client'),"
            "(3, 1, 'reception@hotel-a.localhost', 'hash-3', 'Réception', 'client'),"
            "(4, 2, 'resto@resto-b.localhost', 'hash-4', 'Resto', 'client')"
        )
        # Compte 3 : déjà limité à une boîte (rattachement explicite).
        cur.execute("INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (3, 1)")
        cur.execute(
            "INSERT INTO documents (org_id, doc_type, title, file_path)"
            " VALUES (1, 'invoice', 'Facture', '/tmp/f.pdf')"
        )
        cur.execute(
            "INSERT INTO bot_hits (domain, ts, path, bot_name, bot_category, status, latency_ms)"
            " VALUES ('hotel-a.localhost', NOW(), '/', 'OpenAI', 'search_bot', 200, 1.0)"
        )


def _visible_before(conn, user_id: int, org_id) -> set:
    """Accès **effectif d'avant bascule** : rattachements s'ils existent, sinon
    toutes les boîtes de l'hôtel (ancien « propriétaire »)."""
    with conn.cursor() as cur:
        cur.execute("SELECT mailbox_id FROM user_mailboxes WHERE user_id = %s", (user_id,))
        links = {row[0] for row in cur.fetchall()}
        if links:
            return links
        if org_id is None:
            return set()
        cur.execute("SELECT id FROM mailboxes WHERE org_id = %s", (org_id,))
        return {row[0] for row in cur.fetchall()}


def _links(conn, user_id: int) -> set:
    with conn.cursor() as cur:
        cur.execute("SELECT mailbox_id FROM user_mailboxes WHERE user_id = %s", (user_id,))
        return {row[0] for row in cur.fetchall()}


def _permissions(conn, user_id: int) -> set:
    with conn.cursor() as cur:
        cur.execute("SELECT permission FROM user_permissions WHERE user_id = %s", (user_id,))
        return {row[0] for row in cur.fetchall()}


# --- 1. Base neuve ----------------------------------------------------------

def test_migration_applies_to_a_fresh_database(pg):
    _apply_migration(pg)

    with pg.cursor() as cur:
        for table in ("user_permissions", "access_audit", "invitations", "mail_outbox"):
            cur.execute("SELECT to_regclass(%s)", (table,))
            assert cur.fetchone()[0] == table, table
        cur.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'users'"
        )
        columns = {row[0] for row in cur.fetchall()}
    assert {"org_role", "status", "session_epoch", "access_migrated_at"} <= columns


# --- 2. Copie peuplée : comparaison avant/après ----------------------------

def test_migration_preserves_effective_access(pg):
    _seed(pg)
    before = {
        2: _visible_before(pg, 2, 1),
        3: _visible_before(pg, 3, 1),
        4: _visible_before(pg, 4, 2),
    }
    assert before == {2: {1, 2, 3}, 3: {1}, 4: set()}

    with pg.cursor() as cur:
        cur.execute("SELECT id, password_hash FROM users ORDER BY id")
        passwords = dict(cur.fetchall())

    _apply_migration(pg)

    # Aucun compte ne perd un accès qu'il avait : rattachements explicites égaux.
    after = {2: _links(pg, 2), 3: _links(pg, 3), 4: _links(pg, 4)}
    assert after == before

    # Droits effectifs repris pour les clients ; admin Pierre : aucun droit stocké.
    assert _permissions(pg, 2) == CLIENT_PERMISSIONS
    assert _permissions(pg, 3) == CLIENT_PERMISSIONS
    assert _permissions(pg, 4) == CLIENT_PERMISSIONS
    assert _permissions(pg, 1) == set()

    # Identifiants, mots de passe hachés et données de module préservés.
    with pg.cursor() as cur:
        cur.execute("SELECT id, password_hash FROM users ORDER BY id")
        assert dict(cur.fetchall()) == passwords
        cur.execute("SELECT COUNT(*) FROM documents")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT COUNT(*) FROM bot_hits")
        assert cur.fetchone()[0] == 1
        # Tous les comptes traités sont marqués (rejeu idempotent).
        cur.execute("SELECT COUNT(*) FROM users WHERE access_migrated_at IS NULL")
        assert cur.fetchone()[0] == 0


# --- 3. Rejeu : révocations et modifications préservées --------------------

def test_replay_keeps_revocations_and_new_mailboxes(pg):
    _seed(pg)
    _apply_migration(pg)

    # Après la bascule : révocation d'un droit et retrait d'une boîte, puis
    # création d'une nouvelle boîte dans l'hôtel.
    with pg.cursor() as cur:
        cur.execute(
            "DELETE FROM user_permissions WHERE user_id = 2 AND permission = 'mail.send'"
        )
        cur.execute("DELETE FROM user_mailboxes WHERE user_id = 2 AND mailbox_id = 3")
        cur.execute(
            "INSERT INTO mailboxes (id, org_id, address, display_name, stalwart_principal,"
            " credentials_encrypted) VALUES (4, 1, 'nouvelle@hotel-a.localhost',"
            " 'Nouvelle', 'nouvelle@hotel-a.localhost', 'x')"
        )

    _apply_migration(pg)  # rejeu

    # La révocation tient ; la nouvelle boîte n'est **pas** ré-attribuée.
    assert _permissions(pg, 2) == CLIENT_PERMISSIONS - {"mail.send"}
    assert _links(pg, 2) == {1, 2}
    # Les comptes déjà migrés ne sont pas retraités.
    assert _links(pg, 3) == {1}


def test_replay_keeps_accounts_created_after_the_cutover(pg):
    """Un compte créé **après** la bascule n'est jamais repris par un rejeu.

    C'est le point bloquant : un invité limité au Dashboard, sans boîte, ne doit
    pas hériter des droits historiques ni de toutes les boîtes de son hôtel
    lorsqu'un rejeu de 003 se produit.
    """
    _seed(pg)
    _apply_migration(pg)

    # Les comptes de `_seed` sont insérés avec des id explicites : on aligne la
    # séquence pour que la création applicative ci-dessous n'entre pas en conflit.
    with pg.cursor() as cur:
        cur.execute(
            "SELECT setval(pg_get_serial_sequence('users', 'id'), (SELECT MAX(id) FROM users))"
        )

    # Compte créé après la bascule par le chemin applicatif : marqueur posé à la
    # création (`access_migrated_at`), droits explicites, **zéro** boîte.
    repo = PgRepo(pg)
    guest = repo.create_user_with_access(
        org_id=1,
        email="invite@hotel-a.localhost",
        password_hash="hash-invite",
        full_name="Invité",
        role="client",
        permissions=["dashboard.read"],
        mailbox_ids=[],
    )

    _apply_migration(pg)  # rejeu

    # Droits et boîtes **inchangés** : aucune reprise du rattrapage historique.
    assert _permissions(pg, guest["id"]) == {"dashboard.read"}
    assert _links(pg, guest["id"]) == set()
    with pg.cursor() as cur:
        cur.execute("SELECT access_migrated_at FROM users WHERE id = %s", (guest["id"],))
        assert cur.fetchone()[0] is not None  # marqueur posé dès la création


# --- 4. Précontrôles bloquants ---------------------------------------------

def test_precheck_blocks_client_without_hotel(pg):
    _seed(pg)
    with pg.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, org_id, email, password_hash, full_name, role)"
            " VALUES (5, NULL, 'orphelin@nowhere.localhost', 'hash-5', 'Orphelin', 'client')"
        )

    with pytest.raises(psycopg2.Error):
        _apply_migration(pg)

    # Transaction annulée : rien n'a été écrit (pas même les colonnes ajoutées).
    with pg.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.columns"
            " WHERE table_name = 'users' AND column_name = 'org_role'"
        )
        assert cur.fetchone()[0] == 0


def test_precheck_blocks_incoherent_mailbox_link(pg):
    _seed(pg)
    with pg.cursor() as cur:
        cur.execute(
            "INSERT INTO mailboxes (id, org_id, address, display_name, stalwart_principal,"
            " credentials_encrypted) VALUES (9, 2, 'b@resto-b.localhost', 'B',"
            " 'b@resto-b.localhost', 'x')"
        )
        # Boîte de l'hôtel 2 rattachée à un compte de l'hôtel 1 : incohérent.
        cur.execute("INSERT INTO user_mailboxes (user_id, mailbox_id) VALUES (2, 9)")

    with pytest.raises(psycopg2.Error):
        _apply_migration(pg)


# --- 5. Atomicité des écritures --------------------------------------------

def test_create_user_with_access_rolls_back_on_failure(pg):
    _apply_migration(pg)
    with pg.cursor() as cur:
        cur.execute(
            "INSERT INTO organizations (id, name, domain) VALUES (1, 'Hôtel A', 'hotel-a.localhost')"
        )
    repo = PgRepo(pg)

    def boom(*_args, **_kwargs):
        raise RuntimeError("écriture des droits impossible")

    # On capture le **descripteur** (`staticmethod`), jamais la fonction liée :
    # le restaurer tel quel préserve le contrat pour les tests suivants.
    original = PgRepo.__dict__["_write_access"]
    PgRepo._write_access = staticmethod(boom)
    try:
        with pytest.raises(RuntimeError):
            repo.create_user_with_access(
                org_id=1,
                email="atomique@hotel-a.localhost",
                password_hash="hash-x",
                full_name="Atomique",
                role="client",
                permissions=["dashboard.read"],
                mailbox_ids=[1],
            )
    finally:
        PgRepo._write_access = original

    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM users WHERE email = 'atomique@hotel-a.localhost'")
        assert cur.fetchone()[0] == 0  # aucun compte actif
        cur.execute(
            "SELECT COUNT(*) FROM user_permissions p JOIN users u ON u.id = p.user_id"
            " WHERE u.email = 'atomique@hotel-a.localhost'"
        )
        assert cur.fetchone()[0] == 0  # aucun droit partiel


def test_invitation_acceptance_is_single_use(pg):
    _apply_migration(pg)
    repo = PgRepo(pg)
    with pg.cursor() as cur:
        cur.execute("INSERT INTO organizations (id, name, domain) VALUES (1, 'Hôtel A', 'hotel-a.localhost')")
        cur.execute(
            "INSERT INTO mailboxes (id, org_id, address, display_name, stalwart_principal,"
            " credentials_encrypted) VALUES (1, 1, 'contact@hotel-a.localhost', 'Réception',"
            " 'contact@hotel-a.localhost', 'x')"
        )
        cur.execute(
            "INSERT INTO invitations (org_id, email, token_hash, permissions, mailbox_ids,"
            " expires_at) VALUES (1, 'collab@hotel-a.localhost', 'hash-token',"
            " ARRAY['dashboard.read'], ARRAY[1], NOW() + INTERVAL '1 day')"
        )

    created = repo.accept_invitation(
        token_hash="hash-token",
        email="collab@hotel-a.localhost",
        password_hash="hash-new",
        full_name="Collab",
        mailbox_ids=[1],
    )
    assert created is not None
    assert created["permissions"] == ["dashboard.read"]
    assert created["mailbox_ids"] == [1]

    # Seconde validation : jeton déjà consommé → aucun second compte.
    again = repo.accept_invitation(
        token_hash="hash-token",
        email="collab@hotel-a.localhost",
        password_hash="hash-new",
        full_name="Collab",
        mailbox_ids=[1],
    )
    assert again is None

    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM users WHERE email = 'collab@hotel-a.localhost'")
        assert cur.fetchone()[0] == 1


# --- 6. Invitations : expiration et concurrence ----------------------------

def _org_one(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO organizations (id, name, domain) VALUES (1, 'Hôtel A', 'hotel-a.localhost')"
        )


def _future(days: int = 7) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


def test_expired_invitation_is_closed_and_replaced(pg):
    """Réinviter une adresse dont l'invitation a expiré doit réussir.

    L'index unique partiel ne tient pas compte de l'échéance : sans la clôture,
    l'ancienne ligne **expirée** bloquerait la nouvelle (500). La clôture et
    l'insertion se font dans la même transaction.
    """
    _apply_migration(pg)
    _org_one(pg)
    with pg.cursor() as cur:
        cur.execute(
            "INSERT INTO invitations (org_id, email, token_hash, permissions, mailbox_ids,"
            " expires_at) VALUES (1, 'collab@hotel-a.localhost', 'old-token',"
            " ARRAY['dashboard.read'], ARRAY[]::int[], NOW() - INTERVAL '1 day')"
        )

    repo = PgRepo(pg)
    created = repo.create_invitation(
        org_id=1,
        email="collab@hotel-a.localhost",
        token_hash="new-token",
        permissions=["dashboard.read", "mail.read"],
        mailbox_ids=[],
        expires_at=_future(),
    )
    assert created["email"] == "collab@hotel-a.localhost"

    with pg.cursor() as cur:
        # L'ancienne invitation expirée est **fermée** (révoquée).
        cur.execute("SELECT revoked_at FROM invitations WHERE token_hash = 'old-token'")
        assert cur.fetchone()[0] is not None
        # Une seule invitation reste en attente pour l'adresse.
        cur.execute(
            "SELECT COUNT(*) FROM invitations WHERE org_id = 1 AND email = 'collab@hotel-a.localhost'"
            " AND consumed_at IS NULL AND revoked_at IS NULL"
        )
        assert cur.fetchone()[0] == 1


def test_pending_invitation_conflict_is_raised(pg):
    """Une invitation **réellement en attente** bloque la suivante (409 côté routeur)."""
    _apply_migration(pg)
    _org_one(pg)
    repo = PgRepo(pg)
    common = dict(
        org_id=1,
        email="collab@hotel-a.localhost",
        permissions=["dashboard.read"],
        mailbox_ids=[],
        expires_at=_future(),
    )
    repo.create_invitation(token_hash="hash-1", **common)

    with pytest.raises(InvitationConflict):
        repo.create_invitation(token_hash="hash-2", **common)

    with pg.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM invitations WHERE org_id = 1"
            " AND consumed_at IS NULL AND revoked_at IS NULL"
        )
        assert cur.fetchone()[0] == 1


def test_concurrent_invitation_creation_yields_a_single_pending(pg, pg_conn_factory):
    """Deux demandes simultanées pour la même adresse : une seule passe.

    Deux transactions concurrentes (pas d'autocommit) reproduisent la course
    réelle : l'une insère, l'autre se heurte à l'index unique et reçoit
    `InvitationConflict`. Le résultat est donc toujours un 201 et un 409 — jamais
    deux invitations en attente.
    """
    _apply_migration(pg)
    _org_one(pg)

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def attempt(conn, token_hash):
        repo = PgRepo(conn)
        barrier.wait()  # départ synchronisé, course réelle sur l'index
        try:
            repo.create_invitation(
                org_id=1,
                email="collab@hotel-a.localhost",
                token_hash=token_hash,
                permissions=["dashboard.read"],
                mailbox_ids=[],
                expires_at=_future(),
            )
            outcomes.append("created")
        except InvitationConflict:
            outcomes.append("conflict")
        except BaseException as exc:  # pragma: no cover - signalé pour diagnostic
            errors.append(exc)

    conn_a = pg_conn_factory()
    conn_b = pg_conn_factory()
    threads = [
        threading.Thread(target=attempt, args=(conn_a, "hash-a")),
        threading.Thread(target=attempt, args=(conn_b, "hash-b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sorted(outcomes) == ["conflict", "created"]
    with pg.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM invitations WHERE org_id = 1"
            " AND consumed_at IS NULL AND revoked_at IS NULL"
        )
        assert cur.fetchone()[0] == 1


# --- 7. Provisionnement du pilote sur base neuve (002 puis 003) -------------

def test_pilot_direction_keeps_dashboard_hotel_and_mailboxes_on_fresh_db(pg):
    """Le premier compte du pilote (« direction ») doit être **admin de son hôtel**.

    Sur une base neuve, dans l'ordre réel de la préproduction
    (`002` → `003` → provisionnement du pilote), la direction doit :

    * atteindre le **Dashboard** (droit dérivé du rôle, page d'arrivée réellement
      livrée — pas un module sans écran) ;
    * pouvoir **gérer son hôtel** (« Gérer mon hôtel ») ;
    * accéder à **ses boîtes**, rattachées explicitement (une liste vide vaudrait
      zéro boîte).

    Et ces droits doivent **rester corrects après un rejeu de `003`** : la
    direction est née après la bascule, le backfill ne doit jamais la reprendre.
    """
    _apply_002(pg)
    _apply_migration(pg)

    domain = settings.PILOT_DOMAIN
    with pg.cursor() as cur:
        org_id = dataset.upsert_org(cur, settings.PILOT_HOTEL_NAME, domain, "heberge")
        dataset.upsert_user(
            cur, None, "pilote-admin@pierre-ai.fr", "secret-admin",
            "Administrateur Pierre", "admin", preserve_password=True,
        )
        org_admin_id = dataset.upsert_user(
            cur, org_id, f"direction@{domain}", "secret-direction",
            f"Direction {settings.PILOT_HOTEL_NAME}", "client", preserve_password=True,
        )
        mailbox_ids = [
            dataset.upsert_mailbox(cur, org_id, mailbox)
            for mailbox in (
                dataset.Mailbox(f"contact@{domain}", "Réception", "#18181b", True),
                dataset.Mailbox(f"reservations@{domain}", "Réservations", "#0f766e"),
                dataset.Mailbox(f"direction@{domain}", "Direction", "#7c3aed"),
            )
        ]
        # Même appel que `pilot.provision` : la direction devient admin d'hôtel.
        dataset.grant_hotel_admin(cur, org_admin_id, mailbox_ids)

    repo = PgRepo(pg)
    user = repo.get_user_by_id(org_admin_id)
    # Session résolue comme `deps.get_current_user` (rôle lu en base, droits dérivés).
    session = {
        "id": user["id"],
        "role": user["role"],
        "org_id": user["org_id"],
        "org_role": user["org_role"],
    }
    session["permissions"] = access.permissions_for(session)

    # Dashboard : le droit est accordé **et** c'est la page d'arrivée livrée.
    assert access.DASHBOARD_READ in session["permissions"]
    assert access.landing_path(session) == "/dashboard"
    # « Gérer mon hôtel » : un admin d'hôtel le peut, et le module est ouvert.
    assert access.can_manage_hotel(session) is True
    assert access.HOTEL_MANAGE in session["permissions"]
    assert "/mon-hotel" in [module["path"] for module in access.modules_for(session)]
    # Ses boîtes : rattachements explicites, exactement celles du pilote.
    assert _links(pg, org_admin_id) == set(mailbox_ids)

    # Rejeu de 003 : la direction n'est pas reprise par le backfill ; ses droits et
    # ses boîtes restent exactement ceux posés par le provisionnement.
    _apply_migration(pg)
    assert repo.get_user_by_id(org_admin_id)["org_role"] == access.ORG_ROLE_ADMIN
    assert _links(pg, org_admin_id) == set(mailbox_ids)
    assert _permissions(pg, org_admin_id) == set()  # droits dérivés du rôle, rien stocké


# --- 8. Rejeu du provisionnement pilote : rôle et boîtes non rétablis ---------


class _FakeStalwart:
    """Administration Stalwart **simulée** : le provisionnement réel est joué sur
    PostgreSQL (002 → 003 → `fixtures pilot`), sans contacter Stalwart."""

    def __init__(self) -> None:
        self.accounts: list[tuple[str, bool]] = []
        self.listeners: list[int] = []

    async def identify_account(self, address, password):
        # Lecture seule : aucune preuve par le secret dans cette simulation de pilote.
        return None

    async def ensure_account(
        self, address, password, *, description=None, reset_password=True, expected_id=None
    ):
        self.accounts.append((address, reset_password))
        return expected_id or f"id-{address}"

    async def ensure_submission_listener(self, port=587):
        self.listeners.append(port)
        return True


@pytest.fixture()
def pilot_pg_env(monkeypatch):
    """Identifiants de pilote explicites, comme `fixtures pilot` en préprod."""
    monkeypatch.setenv("PILOT_ADMIN_EMAIL", "pilote-admin@pierre-ai.fr")
    monkeypatch.setenv("PILOT_ADMIN_PASSWORD", "secret-admin")
    monkeypatch.setenv("PILOT_CLIENT_EMAIL", "direction@hotel-pilote.pierre-ai.fr")
    monkeypatch.setenv("PILOT_CLIENT_PASSWORD", "secret-direction")
    monkeypatch.setenv("PILOT_MAILBOX_PASSWORD", "secret-boite")
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "PILOT_DOMAIN", "hotel-pilote.pierre-ai.fr")
    monkeypatch.setattr(settings, "PILOT_HOTEL_NAME", "Hôtel Pilote")
    monkeypatch.setattr(
        settings, "PILOT_MAILBOXES", "reservation:Réception,direction:Direction"
    )
    monkeypatch.setattr(settings, "RELAY_HOST", "")


def _provision_pilot(pg) -> _FakeStalwart:
    admin = _FakeStalwart()
    asyncio.run(pilot.provision(pg, admin, log=lambda *_: None))
    return admin


def _user_id(pg, email: str) -> int:
    with pg.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE email = %s", (email,))
        return cur.fetchone()[0]


def _org_id(pg, domain: str) -> int:
    with pg.cursor() as cur:
        cur.execute("SELECT id FROM organizations WHERE domain = %s", (domain,))
        return cur.fetchone()[0]


def _mailbox_id(pg, address: str) -> int:
    with pg.cursor() as cur:
        cur.execute("SELECT id FROM mailboxes WHERE address = %s", (address,))
        return cur.fetchone()[0]


def test_pilot_replay_keeps_demoted_direction_member_and_revoked_mailbox(pg, pilot_pg_env):
    """Rejeu après retrait du rôle admin : rôle et boîtes **préservés**.

    La direction est provisionnée (admin d'hôtel), puis **repassée « membre »** et
    **amputée d'une boîte** depuis Pierre. Un rejeu de `fixtures pilot` doit la
    **laisser membre** et **ne pas** lui réattribuer la boîte retirée : le fait
    qu'elle ne soit plus admin d'hôtel ne doit plus servir à la considérer comme
    « jamais provisionnée ».
    """
    _apply_002(pg)
    _apply_migration(pg)
    _provision_pilot(pg)

    domain = settings.PILOT_DOMAIN
    direction_email = f"direction@{domain}"
    direction_id = _user_id(pg, direction_email)
    org_id = _org_id(pg, domain)
    reservation_id = _mailbox_id(pg, f"reservation@{domain}")
    direction_mailbox_id = _mailbox_id(pg, f"direction@{domain}")

    with pg.cursor() as cur:
        # Un **deuxième** admin d'hôtel reste en place après la rétrogradation.
        second_admin_id = dataset.upsert_user(
            cur, org_id, f"second-admin@{domain}", "secret-second",
            "Second Admin", "client", preserve_password=True,
        )
        dataset.grant_hotel_admin(cur, second_admin_id, [])
        # La direction est repassée « membre » et perd une boîte.
        cur.execute(
            "UPDATE users SET org_role = %s WHERE id = %s",
            (access.ORG_ROLE_MEMBER, direction_id),
        )
        cur.execute(
            "DELETE FROM user_mailboxes WHERE user_id = %s AND mailbox_id = %s",
            (direction_id, direction_mailbox_id),
        )

    # Rejeu **réel** de l'entrée de provisionnement du pilote.
    _provision_pilot(pg)

    with pg.cursor() as cur:
        cur.execute(
            "SELECT org_role, access_migrated_at FROM users WHERE id = %s", (direction_id,)
        )
        org_role, marker = cur.fetchone()
    # Le rôle retiré n'est **pas** rétabli ; le marqueur reste posé.
    assert org_role == access.ORG_ROLE_MEMBER
    assert marker is not None
    # La boîte retirée n'est **pas** réattribuée ; l'autre reste rattachée.
    assert _links(pg, direction_id) == {reservation_id}
    # Le second admin d'hôtel est intact.
    with pg.cursor() as cur:
        cur.execute("SELECT org_role FROM users WHERE id = %s", (second_admin_id,))
        assert cur.fetchone()[0] == access.ORG_ROLE_ADMIN


def test_mailboxes_add_seminaires_is_idempotent_without_granting(pg, pilot_pg_env):
    """`fixtures mailboxes` ajoute **une seule** boîte, sans ouvrir de droit.

    Rejouer la commande ne crée aucun doublon, ne réécrit pas les identifiants des
    boîtes déjà en service et n'ajoute **aucun** accès automatique.
    """
    _apply_002(pg)
    _apply_migration(pg)
    _provision_pilot(pg)

    domain = settings.PILOT_DOMAIN
    org_id = _org_id(pg, domain)

    with pg.cursor() as cur:
        cur.execute(
            "SELECT id, credentials_encrypted FROM mailboxes WHERE org_id = %s", (org_id,)
        )
        credentials_before = dict(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM user_mailboxes")
        links_before = cur.fetchone()[0]

    admin = _FakeStalwart()
    spec = "seminaires:Séminaires"
    # Application, puis **rejeu** de la même commande.
    asyncio.run(mailboxes.provision(pg, admin, domain=domain, spec=spec, log=lambda *_: None))
    asyncio.run(mailboxes.provision(pg, admin, domain=domain, spec=spec, log=lambda *_: None))

    seminaires_address = f"seminaires@{domain}"
    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM mailboxes WHERE address = %s", (seminaires_address,))
        assert cur.fetchone()[0] == 1  # une seule boîte, pas de doublon
        cur.execute(
            "SELECT id, credentials_encrypted FROM mailboxes WHERE org_id = %s", (org_id,)
        )
        credentials_after = dict(cur.fetchall())
        cur.execute("SELECT COUNT(*) FROM user_mailboxes")
        links_after = cur.fetchone()[0]
    seminaires_id = _mailbox_id(pg, seminaires_address)

    # Les identifiants des boîtes déjà en service sont **inchangés** (toujours valides).
    for mailbox_id, encrypted in credentials_before.items():
        assert credentials_after[mailbox_id] == encrypted
    # La nouvelle boîte a bien reçu ses identifiants chiffrés.
    assert credentials_after[seminaires_id] not in (None, "", "<a-chiffrer>")
    # Aucun mot de passe Stalwart remis à zéro, aucun accès automatique ajouté.
    assert admin.accounts and all(reset is False for _, reset in admin.accounts)
    assert links_after == links_before


# --- 9. Migration 005 : console Administration Pierre (organisations) -------


def test_migration_005_is_additive_and_keeps_existing_accounts(pg):
    """`005` ajoute l'état d'organisation **sans rien déplacer ni supprimer**.

    Les organisations et comptes existants sont intacts (identité et mots de
    passe hachés préservés) ; chacune des organisations reçoit l'état `active`
    par défaut ; le rejeu est idempotent. Compatible avec les comptes déjà en
    base (aucune reprise rétroactive).
    """
    _seed(pg)
    with pg.cursor() as cur:
        cur.execute("SELECT id, name, domain, plan FROM organizations ORDER BY id")
        orgs_before = cur.fetchall()
        cur.execute("SELECT id, email, password_hash, role FROM users ORDER BY id")
        users_before = cur.fetchall()

    _apply_migration(pg)  # 003 puis 005 — ordre de production

    with pg.cursor() as cur:
        # Rien n'a bougé : ni organisations, ni comptes (identité et mot de passe).
        cur.execute("SELECT id, name, domain, plan FROM organizations ORDER BY id")
        assert cur.fetchall() == orgs_before
        cur.execute("SELECT id, email, password_hash, role FROM users ORDER BY id")
        assert cur.fetchall() == users_before
        # État posé : `active` par défaut, jamais archivé.
        cur.execute("SELECT status, archived_at FROM organizations ORDER BY id")
        assert cur.fetchall() == [("active", None), ("active", None)]
        cur.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'organizations'"
        )
        columns = {row[0] for row in cur.fetchall()}
    assert {"status", "archived_at"} <= columns

    # Rejeu : idempotent, l'état ne change pas.
    _apply_migration(pg)
    with pg.cursor() as cur:
        cur.execute("SELECT status, archived_at FROM organizations ORDER BY id")
        assert cur.fetchall() == [("active", None), ("active", None)]


def test_migration_005_archive_is_reversible_and_journalized(pg):
    """L'archivage ne supprime rien, reste contraint et se réactive."""
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)

    # Un état hors vocabulaire est refusé par la contrainte CHECK.
    with pg.cursor() as cur, pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute("UPDATE organizations SET status = 'supprime' WHERE id = 1")

    archived = repo.set_org_status(1, "archived", actor_user_id=1)
    assert archived["status"] == "archived"
    assert archived["archived_at"] is not None
    # Rien n'est supprimé : comptes et boîtes de l'organisation restent en place.
    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM users WHERE org_id = 1")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT COUNT(*) FROM mailboxes WHERE org_id = 1")
        assert cur.fetchone()[0] == 3
        # L'acte est journalisé : acteur, organisation, action.
        cur.execute(
            "SELECT actor_user_id, action FROM access_audit"
            " WHERE org_id = 1 ORDER BY id DESC LIMIT 1"
        )
        assert cur.fetchone() == (1, "organization_archived")

    reactivated = repo.set_org_status(1, "active", actor_user_id=1)
    assert reactivated["status"] == "active"
    assert reactivated["archived_at"] is None
    with pg.cursor() as cur:
        cur.execute(
            "SELECT action FROM access_audit WHERE org_id = 1 ORDER BY id DESC LIMIT 1"
        )
        assert cur.fetchone()[0] == "organization_reactivated"


def test_migration_005_invitation_carries_the_first_admin_role(pg):
    """`005` : l'invitation porte `org_role` ; l'activation crée un admin d'hôtel.

    Aucune permission n'est stockée : l'admin d'hôtel tire ses droits de son rôle.
    """
    _seed(pg)
    _apply_migration(pg)
    # `_seed` insère des id explicites : on aligne la séquence pour que la
    # création applicative ci-dessous n'entre pas en conflit.
    with pg.cursor() as cur:
        cur.execute(
            "SELECT setval(pg_get_serial_sequence('users', 'id'), (SELECT MAX(id) FROM users))"
        )
    repo = PgRepo(pg)

    created = repo.create_invitation(
        org_id=2,
        email="patron@resto-b.localhost",
        token_hash="hash-admin-invite",
        permissions=[],
        mailbox_ids=[],
        expires_at=_future(),
        org_role="admin",
    )
    assert created["org_role"] == "admin"

    accepted = repo.accept_invitation(
        token_hash="hash-admin-invite",
        email="patron@resto-b.localhost",
        password_hash="hash-patron",
        full_name="Patron",
        mailbox_ids=[],
    )
    assert accepted["org_role"] == access.ORG_ROLE_ADMIN
    assert _permissions(pg, accepted["id"]) == set()  # droits dérivés du rôle


# --- 10. Verrouillage du domaine sur PostgreSQL (constat de revue 2) --------

_ACTOR = {"id": 1, "email": "admin@pierre-ai.fr", "role": "admin", "impersonating": False}


def _measured_hotel(pg) -> None:
    """Établissement « vivant » : site, boîtes et **visite mesurée** (historique)."""
    _seed(pg)            # organisations, boîtes, compte admin, un hit IA
    _apply_002(pg)       # amorce un `site` par organisation (clé de collecte)
    _apply_migration(pg)  # 003 puis 005 — ordre de production
    with pg.cursor() as cur:
        cur.execute(
            """
            INSERT INTO site_events
                (domain, session_id, event_type, path, event_key, occurred_at)
            VALUES ('hotel-a.localhost', 'S1', 'pageview', '/chambres',
                    'pg-lock-1', NOW() - INTERVAL '2 days')
            """
        )


def test_domain_is_locked_while_the_establishment_has_history(pg):
    """Changer le domaine d'un établissement rattaché est refusé en **409**.

    Le domaine indexe le site, les boîtes et l'historique mesuré : le changer
    orphelinerait ces dépendances. Le **nom** et la **formule** restent, eux,
    modifiables, et l'établissement continue de fonctionner après le refus.
    """
    _measured_hotel(pg)
    repo = PgRepo(pg)

    deps = repo.org_domain_dependencies(1, "hotel-a.localhost")
    assert deps["sites"] >= 1
    assert deps["mailboxes"] == 3
    assert deps["measurements"] >= 1  # la visite mesurée compte

    with pytest.raises(organizations.OrganizationError) as exc:
        organizations.update_organization(
            repo, _ACTOR, 1,
            name="Hôtel A (rénové)", domain="nouveau.localhost", plan="heberge",
        )
    assert exc.value.status == 409

    # Nom et formule restent modifiables sur le **même** domaine.
    renamed = organizations.update_organization(
        repo, _ACTOR, 1,
        name="Hôtel A (rénové)", domain="hotel-a.localhost", plan="analyse",
    )
    assert renamed["name"] == "Hôtel A (rénové)"
    assert renamed["plan"] == "analyse"

    # L'historique mesuré est intact : l'établissement continue de fonctionner.
    with pg.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM bot_hits WHERE domain = 'hotel-a.localhost'")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT COUNT(*) FROM site_events WHERE domain = 'hotel-a.localhost'")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT domain FROM organizations WHERE id = 1")
        assert cur.fetchone()[0] == "hotel-a.localhost"


def test_domain_change_is_allowed_without_dependencies_and_rejects_duplicates(pg):
    """Sans dépendance : le domaine est modifiable ; un doublon reste refusé."""
    _measured_hotel(pg)
    repo = PgRepo(pg)
    # `_seed` insère des id explicites : on aligne la séquence pour que la
    # création applicative ci-dessous n'entre pas en conflit.
    with pg.cursor() as cur:
        cur.execute(
            "SELECT setval(pg_get_serial_sequence('organizations', 'id'),"
            " (SELECT MAX(id) FROM organizations))"
        )

    created = organizations.create_organization(
        repo, _ACTOR, name="Nouveau", domain="nouveau.localhost", plan="analyse"
    )
    assert repo.org_domain_dependencies(created["id"], "nouveau.localhost") == {
        "sites": 0, "mailboxes": 0, "measurements": 0,
    }

    updated = organizations.update_organization(
        repo, _ACTOR, created["id"],
        name="Nouveau (rénové)", domain="autre.localhost", plan="heberge",
    )
    assert updated["domain"] == "autre.localhost"
    assert updated["plan"] == "heberge"

    # Contrôle des doublons : reprendre le domaine d'un autre est refusé (409).
    with pytest.raises(organizations.OrganizationError) as exc:
        organizations.update_organization(
            repo, _ACTOR, created["id"],
            name="Nouveau", domain="hotel-a.localhost", plan="analyse",
        )
    assert exc.value.status == 409


# --- 11. Raccordement du super-admin à Pierre : rejeu non destructif ---------


@pytest.fixture()
def pierre_pg_env(monkeypatch):
    """Raccordement du super-admin **déployé** à l'organisation Pierre.

    Le login « Enzo » est le **même** compte que le super-admin du pilote
    (`PILOT_ADMIN_EMAIL`) : c'est bien lui que `fixtures admin` rattache à Pierre.
    """
    monkeypatch.setenv("PIERRE_ADMIN_EMAIL", "pilote-admin@pierre-ai.fr")
    monkeypatch.setenv("PIERRE_ADMIN_MAILBOX", "contact@pierre-ai.fr")
    monkeypatch.setenv("PILOT_MAILBOX_PASSWORD", "secret-boite")
    monkeypatch.setenv("MAIL_CREDENTIALS_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "PIERRE_DOMAIN", "pierre-ai.fr")
    monkeypatch.setattr(settings, "PIERRE_ORG_NAME", "Pierre")


def test_admin_and_pilot_replays_keep_pierre_org_and_removed_mailbox(
    pg, pilot_pg_env, pierre_pg_env
):
    """Chaîne complète : pilote → rattachement Pierre → retrait → rejeux.

    Après le **premier rattachement** du super-admin à Pierre, sa boîte explicite
    est retirée depuis la console. Un rejeu de `fixtures admin` ne la **réattribue
    pas**, et un rejeu de `fixtures pilot` **conserve** l'organisation Pierre du
    compte (son `org_id` n'est jamais ramené à `NULL` par le provisionnement du
    super-admin). L'identité, le mot de passe et le rôle sont préservés, et aucun
    compte ni boîte d'un client n'est déplacé.
    """
    _apply_002(pg)
    _apply_migration(pg)
    _provision_pilot(pg)

    admin_email = "pilote-admin@pierre-ai.fr"
    super_admin_id = _user_id(pg, admin_email)
    with pg.cursor() as cur:
        cur.execute("SELECT password_hash FROM users WHERE id = %s", (super_admin_id,))
        password_before = cur.fetchone()[0]

    # 1) Premier rattachement explicite à l'organisation Pierre.
    asyncio.run(pilot.attach_super_admin(pg, _FakeStalwart(), log=lambda *_: None))

    pierre_org_id = _org_id(pg, settings.PIERRE_DOMAIN)
    admin_mailbox_id = _mailbox_id(pg, "contact@pierre-ai.fr")
    with pg.cursor() as cur:
        cur.execute("SELECT org_id, role FROM users WHERE id = %s", (super_admin_id,))
        assert cur.fetchone() == (pierre_org_id, "admin")
    assert _links(pg, super_admin_id) == {admin_mailbox_id}

    # 2) Retrait **explicite** de la boîte depuis la console Pierre.
    with pg.cursor() as cur:
        cur.execute(
            "DELETE FROM user_mailboxes WHERE user_id = %s AND mailbox_id = %s",
            (super_admin_id, admin_mailbox_id),
        )

    # 3) Rejeu de `fixtures admin` : la boîte retirée n'est **pas** réattribuée.
    asyncio.run(pilot.attach_super_admin(pg, _FakeStalwart(), log=lambda *_: None))
    assert _links(pg, super_admin_id) == set()

    # 4) Rejeu de `fixtures pilot` : l'organisation Pierre est **conservée**.
    _provision_pilot(pg)

    with pg.cursor() as cur:
        cur.execute(
            "SELECT id, org_id, role, password_hash FROM users WHERE email = %s",
            (admin_email,),
        )
        user_id_after, org_id_after, role_after, password_after = cur.fetchone()
    assert user_id_after == super_admin_id   # identifiant préservé
    assert org_id_after == pierre_org_id     # organisation Pierre conservée
    assert role_after == "admin"             # rôle global préservé
    assert password_after == password_before  # mot de passe préservé
    assert _links(pg, super_admin_id) == set()  # boîte toujours retirée

    # Aucun compte ni boîte d'un client n'a été déplacé : la direction du pilote est
    # restée dans son hôtel, avec ses boîtes.
    domain = settings.PILOT_DOMAIN
    direction_id = _user_id(pg, f"direction@{domain}")
    pilot_org_id = _org_id(pg, domain)
    with pg.cursor() as cur:
        cur.execute("SELECT org_id FROM users WHERE id = %s", (direction_id,))
        assert cur.fetchone()[0] == pilot_org_id
    assert _links(pg, direction_id) == {
        _mailbox_id(pg, f"reservation@{domain}"),
        _mailbox_id(pg, f"direction@{domain}"),
    }


# --- 12. Archivage dans la transaction d'invitation (constat de revue 4) ----

def test_archive_committed_first_refuses_every_invitation_write(pg, pg_conn_factory):
    """Ordre 1 — l'archivage est validé **en premier**.

    L'état de l'organisation est vérifié **dans la même transaction** que
    l'écriture. Avec deux connexions, on archive sur une connexion (validée) puis
    on tente, sur une seconde connexion (transaction réelle, sans autocommit), la
    création, la rotation et la consommation d'une invitation : chacune reçoit
    `OrgArchived` et **n'écrit rien** — aucune invitation, l'ancien jeton intact,
    aucun compte créé. L'échéance de l'invitation d'origine est **préservée** à
    l'archivage comme à la réactivation.
    """
    _apply_migration(pg)
    _seed(pg)
    # `_seed` insère des id explicites : on aligne la séquence pour que la
    # création applicative du compte (activation du lien) n'entre pas en conflit.
    with pg.cursor() as cur:
        cur.execute(
            "SELECT setval(pg_get_serial_sequence('users', 'id'), (SELECT MAX(id) FROM users))"
        )
    repo = PgRepo(pg)

    # Invitation « historique » émise pendant que l'organisation est active.
    created = repo.create_invitation(
        org_id=1,
        email="collab@hotel-a.localhost",
        token_hash="tok-keep",
        permissions=["dashboard.read"],
        mailbox_ids=[],
        expires_at=_future(),
    )
    with pg.cursor() as cur:
        cur.execute("SELECT expires_at FROM invitations WHERE id = %s", (created["id"],))
        original_expiry = cur.fetchone()[0]

    # Archivage sur une **autre** connexion, validé avant toute écriture.
    conn_archive = pg_conn_factory()
    PgRepo(conn_archive).set_org_status(1, "archived", actor_user_id=1)

    conn_inv = pg_conn_factory()
    repo_inv = PgRepo(conn_inv)
    with pytest.raises(OrgArchived):
        repo_inv.create_invitation(
            org_id=1,
            email="autre@hotel-a.localhost",
            token_hash="tok-new",
            permissions=[],
            mailbox_ids=[],
            expires_at=_future(),
        )
    with pytest.raises(OrgArchived):
        repo_inv.rotate_invitation_token(created["id"], "tok-rotated", _future())
    with pytest.raises(OrgArchived):
        repo_inv.accept_invitation(
            token_hash="tok-keep",
            email="collab@hotel-a.localhost",
            password_hash="hash-collab",
            full_name="Collab",
            mailbox_ids=[],
        )

    with pg.cursor() as cur:
        # Aucune invitation ajoutée (la création refusée n'a rien écrit).
        cur.execute("SELECT COUNT(*) FROM invitations WHERE org_id = 1")
        assert cur.fetchone()[0] == 1
        cur.execute(
            "SELECT token_hash, consumed_at, expires_at FROM invitations WHERE id = %s",
            (created["id"],),
        )
        token_hash, consumed_at, expiry = cur.fetchone()
        assert token_hash == "tok-keep"       # rotation non appliquée
        assert consumed_at is None            # jeton non consommé
        assert expiry == original_expiry      # échéance préservée
        # Aucun compte créé par la consommation refusée.
        cur.execute("SELECT COUNT(*) FROM users WHERE email = 'collab@hotel-a.localhost'")
        assert cur.fetchone()[0] == 0

    # Réactivation : l'échéance initiale reste inchangée et le lien redevient
    # utilisable tant qu'il n'a pas expiré (aucune prolongation à la réactivation).
    PgRepo(conn_archive).set_org_status(1, "active", actor_user_id=1)
    with pg.cursor() as cur:
        cur.execute("SELECT expires_at FROM invitations WHERE id = %s", (created["id"],))
        assert cur.fetchone()[0] == original_expiry
    accepted = repo_inv.accept_invitation(
        token_hash="tok-keep",
        email="collab@hotel-a.localhost",
        password_hash="hash-collab",
        full_name="Collab",
        mailbox_ids=[],
    )
    assert accepted is not None


def test_invitation_lock_first_makes_the_archive_wait(pg, pg_conn_factory):
    """Ordre 2 — l'écriture d'invitation est validée **en premier**.

    Une transaction d'invitation tient le verrou de ligne d'organisation (même
    instruction que `PgRepo._lock_org_for_write`). L'archivage concurrent, sur une
    seconde connexion, **attend** la fin de cette transaction avant de
    s'appliquer : le verrou sérialise les deux écritures, ce qui supprime
    l'intervalle entre la lecture de l'état et l'écriture.
    """
    _apply_migration(pg)
    _seed(pg)

    # Connexion 1 : une écriture d'invitation « en cours » tient le verrou.
    holder = pg_conn_factory()
    with holder.cursor() as cur:
        assert PgRepo._lock_org_for_write(cur, 1) == "active"

    conn_archive = pg_conn_factory()
    ready = threading.Event()
    done = threading.Event()

    def archive():
        ready.set()
        PgRepo(conn_archive).set_org_status(1, "archived", actor_user_id=1)
        done.set()

    thread = threading.Thread(target=archive)
    thread.start()
    ready.wait()               # l'archivage est sur le point de s'exécuter
    # Tant que le verrou d'invitation est tenu, l'archivage ne peut pas aboutir.
    assert not done.wait(0.5)
    with pg.cursor() as cur:
        cur.execute("SELECT status FROM organizations WHERE id = 1")
        assert cur.fetchone()[0] == "active"   # rien n'a été validé

    # L'invitation valide : le verrou est libéré, l'archivage se poursuit.
    holder.commit()
    thread.join(5)
    assert done.is_set() and not thread.is_alive()
    with pg.cursor() as cur:
        cur.execute("SELECT status FROM organizations WHERE id = 1")
        assert cur.fetchone()[0] == "archived"


# --- 13. Gestion des boîtes mail (migration 006) sur PostgreSQL réel --------
#
# Le `FakeRepo` (tests/test_mailboxes.py) couvre la logique ; ici, on vérifie ce
# que seul PostgreSQL apporte : la **réservation atomique** de la place (verrou
# d'organisation) pour la dernière place, la **libération** de la place après
# suppression (cascade des rattachements) et la **cohérence** quota/usage. Le
# provisionnement Stalwart est **simulé** (aucune pile Stalwart contactée).

_PIERRE = {"id": 1, "email": "admin@pierre-ai.fr", "role": "admin", "impersonating": False}


class _StubProvisioner:
    """Provisionnement Stalwart **simulé** : enregistre les appels, pannable.

    Reproduit la **preuve de propriété** de `StalwartAdmin` : un compte distant
    **connu** du simulateur (`accounts`) n'est modifié que si `expected_id`
    correspond — sinon `AccountConflict` (l'appelant ne touche ni identifiants ni
    messages). Un compte créé par le simulateur entre dans `accounts`.
    """

    def __init__(self) -> None:
        self.accounts: dict[str, str] = {}   # adresse -> identifiant distant
        self.passwords: dict[str, str] = {}  # adresse -> dernier secret posé
        self.suspended: list[str] = []
        self.reactivated: list[str] = []
        self.removed: list[str] = []
        # État de **référence** des permissions conservé par adresse, et dernière
        # référence passée à la réactivation.
        self.references: dict[str, dict] = {}
        self.last_reactivate_reference: dict | None = None
        self.fail_create = False
        self.fail_remove = False
        # Création **réellement exécutée** dont la réponse se perd : le compte
        # distant existe, mais l'appelant ne reçoit pas la réponse.
        self.lose_response = False

    def seed(self, address: str, *, account_id: str | None = None) -> None:
        """Prépare un compte **déjà présent** dans Stalwart (compte tiers/préexistant)."""
        self.accounts[address] = account_id or f"id-{address}"

    def _owned(self, address: str, expected_id: str | None) -> None:
        """Preuve de propriété : un compte trouvé **sans** preuve (`expected_id`
        absent) ou d'un autre identifiant n'est pas le nôtre ⇒ `AccountConflict`."""
        current = self.accounts.get(address)
        if current is not None and (expected_id is None or current != expected_id):
            raise AccountConflict(address)

    async def ensure_account(
        self, address, password, *, description=None, reset_password=True, expected_id=None
    ):
        if self.fail_create:
            raise RuntimeError("Stalwart indisponible")
        current = self.accounts.get(address)
        if current is not None:
            # Compte déjà présent : sans preuve de propriété, on n'y touche pas.
            if expected_id is None or current != expected_id:
                raise AccountConflict(address)
        else:
            current = f"id-{address}"
            self.accounts[address] = current
        if reset_password:
            self.passwords[address] = password
        if self.lose_response:
            # Le compte est bien créé côté Stalwart ; seule la **réponse** s'est perdue.
            self.lose_response = False
            raise RuntimeError("réponse perdue après création")
        return current

    async def identify_account(self, address, password):
        """Preuve **par le secret prévu** : le compte est le nôtre si ce secret l'ouvre.

        Aucune écriture : un compte absent, tiers (secret différent) ou suspendu
        (secret effacé) ne rend **rien** — le rapprochement restera ambigu.
        """
        if self.accounts.get(address) is None:
            return None
        return self.accounts[address] if self.passwords.get(address) == password else None

    async def suspend_account(
        self, address, *, expected_id=None, reference=None, on_reference=None
    ):
        self._owned(address, expected_id)
        # État de **référence** figé avant la première écriture distante.
        if reference is None:
            reference = {"@type": "Inherit"}
            if on_reference is not None:
                on_reference(reference)
        self.references[address] = reference
        self.passwords.pop(address, None)
        self.suspended.append(address)
        return True

    async def reactivate_account(
        self, address, password, *, expected_id=None, reference=None
    ):
        self._owned(address, expected_id)
        self.last_reactivate_reference = reference
        self.references.pop(address, None)
        self.passwords[address] = password
        self.reactivated.append(address)
        return True

    async def remove_account(self, address, *, expected_id=None):
        if self.fail_remove:
            raise RuntimeError("Stalwart indisponible")
        self._owned(address, expected_id)
        self.accounts.pop(address, None)
        self.passwords.pop(address, None)
        self.removed.append(address)
        return True


def _cipher():
    return Fernet(Fernet.generate_key())


def _align_mailbox_sequence(pg) -> None:
    """`_seed` insère des id explicites : on aligne la séquence pour les INSERT
    applicatifs (`reserve_mailbox`) et éviter tout conflit de clé."""
    with pg.cursor() as cur:
        cur.execute(
            "SELECT setval(pg_get_serial_sequence('mailboxes', 'id'),"
            " (SELECT MAX(id) FROM mailboxes))"
        )


def _hotel_admin(pg, user_id: int = 2) -> dict:
    """Désigne un **admin d'établissement** (rôle client + `org_role = admin`)."""
    with pg.cursor() as cur:
        cur.execute("UPDATE users SET org_role = 'admin' WHERE id = %s", (user_id,))
        cur.execute("SELECT org_id FROM users WHERE id = %s", (user_id,))
        org_id = cur.fetchone()[0]
    return {
        "id": user_id,
        "role": "client",
        "org_id": org_id,
        "org_role": "admin",
        "impersonating": False,
    }


def _used(pg, org_id: int) -> int:
    """Usage d'une organisation : nombre de lignes `mailboxes` (tous états)."""
    return PgRepo(pg).count_org_mailboxes(org_id)


def test_usage_is_displayed_and_platform_admin_creates_beyond_quota(pg):
    """Pierre crée **au-delà** du quota ; chaque boîte qu'il crée **compte**.

    Le quota est d'abord réglé **sous** l'usage courant (3 boîtes pour un quota de
    1) : les boîtes existantes continuent de fonctionner, l'**usage** les compte
    toujours, et une création d'établissement reste bloquée. Pierre, lui, n'est
    **jamais** borné (capacité ``platform``) — et sa boîte entre dans l'usage.
    """
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)

    # Quota réglé **sous** l'usage courant (3 boîtes) : libre-service borné.
    mailbox_service.set_quota(repo, _PIERRE, 1, 1)
    listed = mailbox_service.list_mailboxes(repo, _PIERRE, 1)
    assert listed["usage"] == {"used": 3, "quota": 1}   # « 3 sur 1 »
    assert listed["mailbox_domain"] == "hotel-a.localhost"
    assert len(listed["mailboxes"]) == 3
    assert listed["capacity"] == "platform"

    # Pierre crée au-delà du quota : autorisé, et la boîte **compte** dans l'usage.
    created = asyncio.run(
        mailbox_service.create_mailbox(
            repo, _StubProvisioner(), _cipher(), _PIERRE, 1,
            local_part="Commercial", display_name="Commercial",
        )
    )
    assert created["address"] == "commercial@hotel-a.localhost"
    assert created["state"] == "active"
    assert repo.count_org_mailboxes(1) == 4
    assert mailbox_service.usage(repo, 1) == {"used": 4, "quota": 1}

    # L'établissement reste borné : sa création est refusée (409).
    hotel = _hotel_admin(pg)
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(
                repo, _StubProvisioner(), _cipher(), hotel, 1, local_part="resa2"
            )
        )
    assert exc.value.status == 409
    assert repo.count_org_mailboxes(1) == 4  # aucune place consommée


def test_self_service_is_closed_until_the_quota_is_set(pg):
    """Organisations existantes : libre-service **fermé** tant que le quota est `None`.

    Un établissement ne peut pas créer de boîte (`mailbox_quota IS NULL`) ; Pierre
    le peut, et sa création **compte** ; dès que le quota est réglé, l'établissement
    crée dans la limite.
    """
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    hotel = _hotel_admin(pg)

    # Quota non réglé (organisations existantes) : libre-service fermé.
    assert repo.get_org(1)["mailbox_quota"] is None
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(
                repo, _StubProvisioner(), _cipher(), hotel, 1, local_part="resa2"
            )
        )
    assert exc.value.status == 409
    assert repo.count_org_mailboxes(1) == 3

    # Pierre n'est pas borné : il crée malgré le libre-service fermé.
    asyncio.run(
        mailbox_service.create_mailbox(
            repo, _StubProvisioner(), _cipher(), _PIERRE, 1, local_part="direction2"
        )
    )
    assert repo.count_org_mailboxes(1) == 4

    # Réglage explicite : l'établissement crée à nouveau, dans la limite.
    mailbox_service.set_quota(repo, _PIERRE, 1, 5)
    created = asyncio.run(
        mailbox_service.create_mailbox(
            repo, _StubProvisioner(), _cipher(), hotel, 1, local_part="resa2"
        )
    )
    assert created["state"] == "active"
    assert mailbox_service.usage(repo, 1) == {"used": 5, "quota": 5}


def test_two_concurrent_creations_for_the_last_seat_yield_a_single_success(
    pg, pg_conn_factory
):
    """Course réelle pour la **dernière** place : une seule réussite.

    Deux transactions concurrentes (pas d'autocommit) réservent la même dernière
    place. Le verrou d'organisation (`SELECT … FOR UPDATE`) sérialise les deux :
    la seconde, une fois le verrou obtenu, relit l'usage (quota atteint) et
    échoue en 409. Résultat : toujours un 201 et un 409 — jamais deux boîtes.
    """
    _seed(pg)                      # org 1 : 3 boîtes
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    with pg.cursor() as cur:
        # Une seule place disponible : quota = usage + 1.
        cur.execute("UPDATE organizations SET mailbox_quota = 4 WHERE id = 1")
    hotel = _hotel_admin(pg)

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def attempt(conn, local):  # pragma: no cover - exercé via les threads
        repo_i = PgRepo(conn)
        barrier.wait()  # départ synchronisé : course réelle sur la place
        try:
            asyncio.run(
                mailbox_service.create_mailbox(
                    repo_i, _StubProvisioner(), _cipher(), hotel, 1, local_part=local
                )
            )
            outcomes.append("created")
        except mailbox_service.MailboxError as exc:
            outcomes.append(f"error:{exc.status}")
        except BaseException as exc:  # signalé pour diagnostic
            errors.append(exc)

    conn_a = pg_conn_factory()
    conn_b = pg_conn_factory()
    threads = [
        threading.Thread(target=attempt, args=(conn_a, "commercial")),
        threading.Thread(target=attempt, args=(conn_b, "resa2")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sorted(outcomes) == ["created", "error:409"]
    assert _used(pg, 1) == 4  # une seule place consommée


def test_two_concurrent_creations_for_the_same_address_share_a_single_row(
    pg, pg_conn_factory
):
    """Même adresse demandée **deux fois en parallèle** : une seule ligne, jamais de doublon.

    La contrainte `UNIQUE(address)` (et le verrou d'organisation) sérialise les
    deux réservations : la seconde constate l'opération **en vol** (`provisioning`)
    et répond un **conflit** (409) **sans** lui voler son jeton d'opération — la
    première aboutit donc à une boîte `active` unique.
    """
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    with pg.cursor() as cur:
        cur.execute("UPDATE organizations SET mailbox_quota = 9 WHERE id = 1")
    hotel = _hotel_admin(pg)

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def attempt(conn):  # pragma: no cover - exercé via les threads
        repo_i = PgRepo(conn)
        barrier.wait()
        try:
            asyncio.run(
                mailbox_service.create_mailbox(
                    repo_i, _StubProvisioner(), _cipher(), hotel, 1, local_part="commercial"
                )
            )
            outcomes.append("created")
        except mailbox_service.MailboxError as exc:
            outcomes.append(f"error:{exc.status}")
        except BaseException as exc:
            errors.append(exc)

    conn_a = pg_conn_factory()
    conn_b = pg_conn_factory()
    threads = [
        threading.Thread(target=attempt, args=(conn_a,)),
        threading.Thread(target=attempt, args=(conn_b,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sorted(outcomes) == ["created", "error:409"]  # un seul gagnant, jamais deux
    with pg.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM mailboxes WHERE address = %s",
            ("commercial@hotel-a.localhost",),
        )
        assert cur.fetchone()[0] == 1  # une seule boîte pour l'adresse
    assert _used(pg, 1) == 4           # une seule place consommée
    # La création gagnante a bien abouti : la boîte est `active` (jeton non volé).
    assert PgRepo(pg).get_mailbox_by_address("commercial@hotel-a.localhost")["state"] == "active"


def test_foreign_account_on_the_server_is_never_touched(pg):
    """Adresse déjà présente dans Stalwart sans preuve de propriété : **409**, rien modifié.

    Le compte distant existe déjà (compte tiers) : `AccountConflict` survient
    **avant** toute écriture. La réservation locale reste **reprenable** (`failed`)
    et le compte distant — identifiants comme messages — est **intact**.
    """
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()
    address = "commercial@hotel-a.localhost"
    prov.seed(address, account_id="compte-tiers")

    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(
                repo, prov, _cipher(), _PIERRE, 1, local_part="commercial"
            )
        )
    assert exc.value.status == 409
    assert _used(pg, 1) == 4  # place réservée, état reprenable
    assert repo.get_mailbox_by_address(address)["state"] == "failed"
    assert prov.accounts[address] == "compte-tiers"  # compte tiers intact
    assert address not in prov.passwords             # aucun identifiant posé
    assert prov.removed == []                        # aucune modification distante


def test_suspension_confirmation_and_resume(pg):
    """Suspension : l'état ne bascule à `suspended` qu'après confirmation Stalwart.

    Une coupure qui échoue laisse la boîte en `suspending` (bloquée, reprenable) ;
    une relance qui réussit confirme la suspension. La place n'est jamais libérée.
    """
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)

    class FlakyProvisioner(_StubProvisioner):
        def __init__(self):
            super().__init__()
            self.fail_suspend = True

        async def suspend_account(
            self, address, *, expected_id=None, reference=None, on_reference=None
        ):
            if self.fail_suspend:
                raise RuntimeError("Stalwart indisponible")
            return await super().suspend_account(
                address,
                expected_id=expected_id,
                reference=reference,
                on_reference=on_reference,
            )

    prov = FlakyProvisioner()

    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1))
    assert exc.value.status == 502
    # Accès bloqué côté Pierre **dès** la demande : état intermédiaire, jamais en service.
    assert repo.get_mailbox(1)["state"] == "suspending"
    assert _used(pg, 1) == 3  # la place reste prise

    prov.fail_suspend = False
    confirmed = asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1))
    assert confirmed["state"] == "suspended"
    assert prov.suspended == ["contact@hotel-a.localhost"]
    assert _used(pg, 1) == 3


def test_suspension_reference_is_kept_across_a_lost_response(pg):
    """État de **référence** : figé en base **avant** la première écriture distante.

    Une suspension dont l'écriture réussit mais dont la **réponse** se perd laisse
    la référence conservée ; la relance repart de **cette même** référence (le
    même bloc, jamais un nouveau) — la levée ne portera donc que sur nos coupures.
    La réactivation efface la référence pour que la suspension suivante reparte
    d'un état neuf.
    """
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)

    class LostResponseProvisioner(_StubProvisioner):
        """Écriture distante réussie dont la **réponse** se perd (une seule fois)."""

        def __init__(self):
            super().__init__()
            self.lose = True
            self.runs: list[dict | None] = []

        async def suspend_account(
            self, address, *, expected_id=None, reference=None, on_reference=None
        ):
            await super().suspend_account(
                address,
                expected_id=expected_id,
                reference=reference,
                on_reference=on_reference,
            )
            self.runs.append(reference)
            if self.lose:
                self.lose = False
                # La coupure est **réellement** appliquée côté Stalwart ; seule la
                # réponse attendue par Pierre s'est perdue.
                raise RuntimeError("réponse perdue après écriture")
            return True

    prov = LostResponseProvisioner()

    # 1) Première tentative : la réponse se perd, la boîte reste `suspending`.
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1))
    assert exc.value.status == 502
    assert repo.get_mailbox(1)["state"] == "suspending"
    first_stored = repo.get_mailbox(1)["permissions_before_suspend"]
    assert first_stored is not None  # figée **avant** l'écriture distante
    # Premier appel : aucune référence en base, c'est le provisionneur qui la fige.
    assert prov.runs[0] is None

    # 2) Relance : le même état de référence est repassé tel quel.
    confirmed = asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1))
    assert confirmed["state"] == "suspended"
    assert prov.runs[1] == {"@type": "Inherit"}  # référence issue du premier passage
    assert repo.get_mailbox(1)["permissions_before_suspend"] == first_stored

    # 3) Réactivation : la coupure est levée et la référence **effacée**.
    reactivated = asyncio.run(
        mailbox_service.reactivate_mailbox(repo, prov, _cipher(), _PIERRE, 1)
    )
    assert reactivated["state"] == "active"
    assert prov.last_reactivate_reference == {"@type": "Inherit"}
    assert repo.get_mailbox(1)["permissions_before_suspend"] is None


def test_reactivation_finalization_failure_keeps_the_reference_and_the_refusal(pg, monkeypatch):
    """Finalisation atomique : un échec **après** la confirmation Stalwart et **avant**
    la validation PostgreSQL garde l'état **reprenable** et la référence **intacte**.

    Le refus `emailSend` **préexistant** (présent dans la référence d'avant suspension)
    ne doit **jamais** être levé : la relance repart de **cette même** référence et la
    boîte redevient `active` **sans** rendre l'envoi — la levée ne porte que sur nos
    coupures.
    """
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()

    # Boîte **suspendue** par Pierre, avec un refus `emailSend` **préexistant** figé
    # dans la référence et la **preuve de propriété** (identifiant distant attendu).
    reference = {"@type": "Merge", "disabledPermissions": {"emailSend": True}}
    prov.seed("contact@hotel-a.localhost", account_id="id-contact")
    with pg.cursor() as cur:
        cur.execute(
            "UPDATE mailboxes SET state = 'suspended', stalwart_account_id = %s,"
            " permissions_before_suspend = %s WHERE id = 1",
            ("id-contact", json.dumps(reference)),
        )

    # Panne **injectée** : la transaction PostgreSQL de finalisation échoue **une**
    # fois, **après** le retour de Stalwart (la confirmation JMAP est reçue).
    original = PgRepo.finalize_mailbox_reactivation
    calls = {"n": 0}

    def flaky(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("panne PostgreSQL injectée après la confirmation Stalwart")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(PgRepo, "finalize_mailbox_reactivation", flaky)

    # 1) Tentative : Stalwart a confirmé, mais la base n'a **rien** validé (502).
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(mailbox_service.reactivate_mailbox(repo, prov, _cipher(), _PIERRE, 1))
    assert exc.value.status == 502
    assert prov.reactivated == ["contact@hotel-a.localhost"]  # écriture distante confirmée
    row = repo.get_mailbox(1)
    assert row["state"] == "suspended"                       # état reprenable
    assert row["permissions_before_suspend"] == json.dumps(reference)  # référence intacte

    # 2) Relance : la boîte redevient `active`, le refus **préexistant** est conservé.
    reactivated = asyncio.run(
        mailbox_service.reactivate_mailbox(repo, prov, _cipher(), _PIERRE, 1)
    )
    assert reactivated["state"] == "active"
    assert prov.last_reactivate_reference == reference
    assert prov.last_reactivate_reference["disabledPermissions"]["emailSend"] is True
    assert repo.get_mailbox(1)["permissions_before_suspend"] is None

    with pg.cursor() as cur:
        cur.execute("SELECT action FROM access_audit WHERE org_id = 1 ORDER BY id")
        actions = [rec[0] for rec in cur.fetchall()]
    assert actions.count("mailbox_reactivated") == 1  # seule la relance réussie journalise


def test_lowered_quota_keeps_existing_mailboxes_and_allows_reactivation(pg):
    """Quota abaissé **sous** l'usage : les boîtes vivent, la réactivation reste ouverte."""
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    hotel = _hotel_admin(pg)
    prov = _StubProvisioner()

    mailbox_service.set_quota(repo, _PIERRE, 1, 1)  # sous l'usage (3)
    # Les boîtes existantes restent lisibles et fonctionnent.
    assert len(mailbox_service.list_mailboxes(repo, _PIERRE, 1)["mailboxes"]) == 3
    # Toute **nouvelle** création est bloquée pour l'établissement.
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(repo, prov, _cipher(), hotel, 1, local_part="resa2")
        )
    assert exc.value.status == 409

    # Une boîte **déjà comptée** suspendue peut être réactivée : elle occupe
    # toujours sa place, sa réactivation ne consomme rien.
    suspended = asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1))
    assert suspended["state"] == "suspended"
    assert _used(pg, 1) == 3
    reactivated = asyncio.run(
        mailbox_service.reactivate_mailbox(repo, prov, _cipher(), _PIERRE, 1)
    )
    assert reactivated["state"] == "active"
    assert _used(pg, 1) == 3
    assert prov.reactivated == ["contact@hotel-a.localhost"]


def test_suspension_keeps_data_and_deletion_frees_the_seat(pg):
    """Suspension : rien n'est perdu, la place reste prise ; suppression : place libérée."""
    _seed(pg)  # le compte 3 est rattaché à la boîte 1
    _apply_migration(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()

    # Suspension : place toujours occupée, rattachements conservés, accès coupé.
    asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1))
    assert prov.suspended == ["contact@hotel-a.localhost"]
    assert _used(pg, 1) == 3
    assert _links(pg, 3) == {1}
    assert repo.get_mailbox(1)["state"] == "suspended"

    # Suppression sans confirmation : refusée (422), rien ne bouge.
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(mailbox_service.delete_mailbox(repo, prov, _PIERRE, 1, confirm=False))
    assert exc.value.status == 422
    assert _used(pg, 1) == 3

    # Suppression confirmée : place libérée, rattachements nettoyés (cascade).
    result = asyncio.run(mailbox_service.delete_mailbox(repo, prov, _PIERRE, 1, confirm=True))
    assert result["state"] == "deleted"
    assert prov.removed == ["contact@hotel-a.localhost"]
    assert _used(pg, 1) == 2
    assert _links(pg, 3) == set()


def test_provisioning_failure_is_resumable_without_duplicate(pg):
    """Échec (ou réponse tardive) Stalwart : état `failed`, place réservée, reprise sans doublon."""
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()
    prov.fail_create = True

    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(
                repo, prov, _cipher(), _PIERRE, 1, local_part="nouveau"
            )
        )
    assert exc.value.status == 502
    # Place réservée et état **explicite**.
    assert _used(pg, 1) == 4
    row = repo.get_mailbox_by_address("nouveau@hotel-a.localhost")
    assert row["state"] == "failed"
    first_id = row["id"]

    # Relance : Stalwart répond enfin ; la **même** ligne est reprise (pas de doublon,
    # la place n'a jamais été libérée pendant l'échec).
    prov.fail_create = False
    resumed = asyncio.run(
        mailbox_service.create_mailbox(
            repo, prov, _cipher(), _PIERRE, 1, local_part="nouveau"
        )
    )
    assert resumed["id"] == first_id
    assert resumed["state"] == "active"
    assert _used(pg, 1) == 4


def test_delete_failure_keeps_the_mailbox_and_the_seat(pg):
    """Suppression Stalwart en échec : la boîte (et sa place) sont conservées."""
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()
    prov.fail_remove = True

    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(mailbox_service.delete_mailbox(repo, prov, _PIERRE, 1, confirm=True))
    assert exc.value.status == 502
    assert repo.get_mailbox(1) is not None
    assert _used(pg, 1) == 3


def test_member_and_foreign_scope_are_refused(pg):
    """Contrôles serveur : membre sans droit, autre organisation, domaine hors périmètre."""
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()

    # Membre sans droit : 403.
    member = {"id": 3, "role": "client", "org_id": 1, "org_role": "member"}
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(repo, prov, _cipher(), member, 1, local_part="x")
        )
    assert exc.value.status == 403

    # Admin d'hôtel borné à **son** organisation : agir sur une autre → 403.
    hotel = _hotel_admin(pg)
    with pytest.raises(mailbox_service.MailboxError) as exc:
        mailbox_service.list_mailboxes(repo, hotel, 2)
    assert exc.value.status == 403

    # Boîte d'une autre organisation (chemin d'administration) → 404.
    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, 1, org_id=2))
    assert exc.value.status == 404

    # Le domaine vient de l'**organisation**, jamais du formulaire : déclarer un
    # domaine dans la partie locale est refusé (422).
    with pytest.raises(mailbox_service.MailboxError) as exc:
        mailbox_service.resolve_address("hotel-a.localhost", "x@autre.localhost")
    assert exc.value.status == 422


def test_creator_receives_no_automatic_link_and_operations_are_journalized(pg):
    """Le créateur ne reçoit **aucun** rattachement ; chaque opération est journalisée."""
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    prov = _StubProvisioner()

    created = asyncio.run(
        mailbox_service.create_mailbox(
            repo, prov, _cipher(), _PIERRE, 1, local_part="commercial"
        )
    )
    with pg.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM user_mailboxes WHERE mailbox_id = %s", (created["id"],)
        )
        assert cur.fetchone()[0] == 0

    asyncio.run(mailbox_service.suspend_mailbox(repo, prov, _PIERRE, created["id"]))
    asyncio.run(mailbox_service.reactivate_mailbox(repo, prov, _cipher(), _PIERRE, created["id"]))
    asyncio.run(mailbox_service.delete_mailbox(repo, prov, _PIERRE, created["id"], confirm=True))

    with pg.cursor() as cur:
        cur.execute("SELECT action FROM access_audit WHERE org_id = 1 ORDER BY id")
        actions = [row[0] for row in cur.fetchall()]
    assert actions == [
        "mailbox_reserved",
        "mailbox_created",
        "mailbox_suspended",
        "mailbox_reactivated",
        "mailbox_deleted",
    ]


def test_reconcile_records_the_proof_and_is_replayable(pg):
    """Boîtes d'**avant** la migration 007 : le rapprochement rétablit la preuve.

    Une boîte dont le **secret prévu** ouvre le compte distant est **rattachée**
    (identifiant enregistré) **sans** que son secret soit réinitialisé ; une boîte
    au secret illisible ou dont le compte tiers est ouvert par un **autre** secret
    est **signalée** et **laissée en service**, sans aucune écriture. Rejouable :
    un second passage ne retrouve plus la boîte rapprochée.
    """
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)
    cipher = _cipher()
    prov = _StubProvisioner()
    password = "secret-prevu"

    with pg.cursor() as cur:
        # Boîte 1 : identifiant chiffré **lisible**, compte distant ouvert par ce secret.
        cur.execute(
            "UPDATE mailboxes SET credentials_encrypted = %s WHERE id = 1",
            (cipher.encrypt(password.encode()).decode(),),
        )
        # Boîte 3 : identifiant chiffré lisible, mais le compte distant est ouvert
        # par un **autre** secret (compte tiers) ⇒ preuve absente.
        cur.execute(
            "UPDATE mailboxes SET credentials_encrypted = %s WHERE id = 3",
            (cipher.encrypt(password.encode()).decode(),),
        )
    prov.accounts["contact@hotel-a.localhost"] = "id-contact"
    prov.passwords["contact@hotel-a.localhost"] = password
    prov.accounts["direction@hotel-a.localhost"] = "compte-tiers"
    prov.passwords["direction@hotel-a.localhost"] = "un-autre-secret"
    # Boîte 2 : `_seed` a posé `'x'` (illisible) ⇒ aucune preuve possible.

    report = asyncio.run(mailbox_service.reconcile_mailboxes(repo, prov, cipher, org_id=1))

    assert report["checked"] == 3
    assert [r["id"] for r in report["reconciled"]] == [1]
    assert report["reconciled"][0]["stalwart_account_id"] == "id-contact"
    assert sorted(a["id"] for a in report["ambiguous"]) == [2, 3]

    # Preuve enregistrée ; **secret intact** (aucune réinitialisation).
    box1 = repo.get_mailbox(1)
    assert box1["stalwart_account_id"] == "id-contact"
    assert cipher.decrypt(box1["credentials_encrypted"].encode()).decode() == password
    # Boîtes ambiguës : rien écrit, elles continuent de fonctionner.
    assert repo.get_mailbox(2)["stalwart_account_id"] is None
    assert repo.get_mailbox(3)["stalwart_account_id"] is None
    assert prov.accounts["direction@hotel-a.localhost"] == "compte-tiers"

    # **Rejouable** : un second passage ne retrouve plus la boîte rapprochée.
    again = asyncio.run(mailbox_service.reconcile_mailboxes(repo, prov, cipher, org_id=1))
    assert again["checked"] == 2
    assert again["reconciled"] == []
    assert sorted(a["id"] for a in again["ambiguous"]) == [2, 3]


def test_reconcile_circumscribes_a_read_failure(pg):
    """Panne de lecture Stalwart : **circonscrite** à la boîte, les autres sont traitées."""
    _seed(pg)
    _apply_migration(pg)
    repo = PgRepo(pg)
    cipher = _cipher()
    password = "secret-prevu"
    with pg.cursor() as cur:
        # Toutes les boîtes portent un identifiant chiffré **lisible** : la panne
        # vient uniquement de la lecture Stalwart, jamais d'un secret illisible.
        cur.execute(
            "UPDATE mailboxes SET credentials_encrypted = %s",
            (cipher.encrypt(password.encode()).decode(),),
        )

    class FlakyProvisioner(_StubProvisioner):
        def __init__(self):
            super().__init__()
            self.fail_read = True

        async def identify_account(self, address, password):
            if self.fail_read:
                raise RuntimeError("Stalwart indisponible")
            return await super().identify_account(address, password)

    flaky = FlakyProvisioner()
    flaky.accounts["contact@hotel-a.localhost"] = "id-contact"
    flaky.passwords["contact@hotel-a.localhost"] = password

    report = asyncio.run(
        mailbox_service.reconcile_mailboxes(repo, flaky, cipher, org_id=1)
    )
    # Toutes les lectures échouent : chaque boîte est signalée, aucune n'est perdue.
    assert report["reconciled"] == []
    assert sorted(a["id"] for a in report["ambiguous"]) == [1, 2, 3]
    assert all("échec" in a["reason"] for a in report["ambiguous"])

    # La panne passée, le rapprochement aboutit normalement pour la boîte prouvée.
    flaky.fail_read = False
    recovered = asyncio.run(
        mailbox_service.reconcile_mailboxes(repo, flaky, cipher, org_id=1)
    )
    assert [r["id"] for r in recovered["reconciled"]] == [1]


def test_create_with_lost_confirmation_recovers_the_same_secret(pg):
    """Stalwart crée le compte mais l'API ne reçoit **pas** la réponse.

    À la reprise, Pierre **reconnaît** le compte créé par cette opération grâce au
    **secret prévu** (preuve vérifiable) : la boîte redevient `active` **sans
    intervention SQL manuelle** et **sans rester bloquée en 409**, avec **le même**
    secret — la même réservation et le même identifiant chiffré sont réutilisés.
    """
    _seed(pg)
    _apply_migration(pg)
    _align_mailbox_sequence(pg)
    repo = PgRepo(pg)
    cipher = _cipher()
    prov = _StubProvisioner()
    prov.lose_response = True

    with pytest.raises(mailbox_service.MailboxError) as exc:
        asyncio.run(
            mailbox_service.create_mailbox(
                repo, prov, cipher, _PIERRE, 1, local_part="nouveau"
            )
        )
    assert exc.value.status == 502
    row = repo.get_mailbox_by_address("nouveau@hotel-a.localhost")
    assert row["state"] == "failed"
    intended = cipher.decrypt(row["credentials_encrypted"].encode()).decode()
    # Le compte existe bel et bien sur le serveur (création exécutée, réponse perdue).
    assert prov.accounts["nouveau@hotel-a.localhost"] == "id-nouveau@hotel-a.localhost"
    assert prov.passwords["nouveau@hotel-a.localhost"] == intended

    resumed = asyncio.run(
        mailbox_service.create_mailbox(
            repo, prov, cipher, _PIERRE, 1, local_part="nouveau"
        )
    )
    assert resumed["id"] == row["id"]                      # même réservation
    assert resumed["state"] == "active"
    stored = repo.get_mailbox_by_address("nouveau@hotel-a.localhost")
    assert stored["stalwart_account_id"] == "id-nouveau@hotel-a.localhost"
    assert cipher.decrypt(stored["credentials_encrypted"].encode()).decode() == intended
    assert prov.passwords["nouveau@hotel-a.localhost"] == intended  # aucun nouveau secret
    assert _used(pg, 1) == 4                               # une seule place consommée
