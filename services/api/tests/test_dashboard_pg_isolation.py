"""Tests — Section 6 : isolation des lectures SQL de `GET /api/dashboard/summary`.

Ces tests s'exécutent sur une base **PostgreSQL 16 réelle** avec le **vrai
`PgRepo`** (aucun faux dépôt) : ils reproduisent la panne d'une source SQL à
l'endroit exact où elle se produit — dans la transaction de la connexion
partagée par la requête.

Objet : sous psycopg2 (autocommit désactivé), une lecture en erreur **avorte la
transaction** de la connexion. Sans rétablissement, la lecture suivante de
l'**autre** source échoue à son tour (« current transaction is aborted »). La
route doit pourtant rester servie (200) et n'affaiblir que les cartes de la
source fautive :

- `site_events` illisible → les trois cartes Audience indisponibles, la carte IA
  **avec ses données** ;
- `bot_hits` illisible → la carte IA indisponible, les trois cartes Audience
  **disponibles**.

Isolation : chaque exécution crée un **schéma jetable** (isolé de `public`) dans
la base pointée, et le supprime à la fin — aucun effet de bord, test rejouable.

Exécution (un serveur PostgreSQL 16 doit être joignable) — par exemple un
conteneur jetable, sans toucher à `docker-compose.yml` :

    docker run -d --rm --name pierre_pg_iso \\
        -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=supersecret_local \\
        -e POSTGRES_DB=hebergeur_ia -p 55432:5432 postgres:16-alpine
    TEST_DATABASE_URL=postgresql://admin:supersecret_local@localhost:55432/hebergeur_ia \\
        pytest services/api/tests/test_dashboard_pg_isolation.py

Si aucun serveur n'est joignable, le module est **ignoré** (comme les tests live
de la messagerie) : la suite reste verte hors infrastructure.
"""
import os
import uuid

import psycopg2
import pytest
from fastapi.testclient import TestClient

from app.config import DATABASE_URL
from app.db import PgRepo
from app.deps import get_current_user, get_repo
from app.main import app as fastapi_app

# Base de test isolée : `TEST_DATABASE_URL` si fournie, sinon la base applicative.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or DATABASE_URL

# Utilisateur simulé : on n'exerce que la lecture des sources du Dashboard, pas
# l'authentification (les tables `users`/`mailboxes` ne sont pas nécessaires).
# Lot 9 : `/api/dashboard/summary` exige désormais `dashboard.read`, porté par le
# profil résolu — le membre simulé doit donc détenir ce droit.
USER = {
    "id": 2,
    "email": "direction@hotel-a.localhost",
    "full_name": "Direction Hôtel A",
    "role": "client",
    "org_id": 1,
    "org_name": "Hôtel A",
    "domain": "hotel-a.localhost",
    "plan": "heberge",
    "org_role": "member",
    "permissions": ["dashboard.read"],
    "impersonating": False,
}

# Tables minimales utilisées par le Dashboard (colonnes strictement nécessaires).
DDL = """
CREATE TABLE IF NOT EXISTS organizations (
    id     SERIAL PRIMARY KEY,
    name   TEXT NOT NULL,
    domain TEXT UNIQUE NOT NULL,
    plan   TEXT NOT NULL DEFAULT 'analyse'
);
CREATE TABLE IF NOT EXISTS sites (
    id       SERIAL PRIMARY KEY,
    org_id   INTEGER NOT NULL,
    domain   TEXT NOT NULL UNIQUE,
    site_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS site_events (
    id           BIGSERIAL PRIMARY KEY,
    domain       TEXT NOT NULL,
    session_id   TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    action       TEXT,
    path         TEXT NOT NULL DEFAULT '/',
    referer      TEXT NOT NULL DEFAULT '',
    utm_source   TEXT NOT NULL DEFAULT '',
    utm_medium   TEXT NOT NULL DEFAULT '',
    utm_campaign TEXT NOT NULL DEFAULT '',
    event_key    TEXT NOT NULL,
    occurred_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    received_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT site_events_key_unique UNIQUE (domain, event_key)
);
CREATE TABLE IF NOT EXISTS bot_hits (
    id           BIGSERIAL PRIMARY KEY,
    domain       TEXT NOT NULL,
    ts           TIMESTAMPTZ NOT NULL,
    path         TEXT NOT NULL,
    bot_name     TEXT NOT NULL,
    bot_category TEXT NOT NULL,
    hit_type     TEXT NOT NULL DEFAULT 'crawl',
    status       SMALLINT NOT NULL
);
"""


@pytest.fixture(scope="module")
def pg_schema():
    """Crée un schéma jetable isolé et ses tables ; le supprime en sortie."""
    try:
        conn = psycopg2.connect(TEST_DATABASE_URL, connect_timeout=3)
    except psycopg2.OperationalError:
        pytest.skip("PostgreSQL 16 injoignable : test d'isolation SQL ignoré.")

    conn.autocommit = True
    schema = f"dash_iso_{uuid.uuid4().hex[:10]}"
    with conn.cursor() as cur:
        cur.execute(f'CREATE SCHEMA "{schema}"')
        cur.execute(f'SET search_path TO "{schema}"')
        cur.execute(DDL)
    try:
        yield conn, schema
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA "{schema}" CASCADE')
        conn.close()


@pytest.fixture()
def dashboard(pg_schema):
    """Client HTTP lié à la base réelle : `get_repo` = nouvelle connexion par
    requête (comme en production), `get_current_user` simulé."""
    conn, schema = pg_schema
    _seed(conn)

    def repo_factory():
        request_conn = psycopg2.connect(TEST_DATABASE_URL, connect_timeout=3)
        with request_conn.cursor() as cur:
            cur.execute(f'SET search_path TO "{schema}"')
        request_conn.commit()
        try:
            yield PgRepo(request_conn)
        finally:
            request_conn.close()

    fastapi_app.dependency_overrides[get_repo] = repo_factory
    fastapi_app.dependency_overrides[get_current_user] = lambda: dict(USER)
    try:
        with TestClient(fastapi_app) as client:
            yield client, conn
    finally:
        fastapi_app.dependency_overrides.clear()


def _seed(conn) -> None:
    """Un événement d'audience **et** un contenu IA servie, tous deux dans la
    période 7 j — chaque source a ainsi de quoi être vérifiée « avec données »."""
    with conn.cursor() as cur:
        cur.execute("TRUNCATE organizations, sites, site_events, bot_hits RESTART IDENTITY CASCADE")
        cur.execute(
            "INSERT INTO organizations (id, name, domain, plan)"
            " VALUES (1, 'Hôtel A', 'hotel-a.localhost', 'heberge')"
        )
        cur.execute(
            "INSERT INTO sites (org_id, domain, site_key)"
            " VALUES (1, 'hotel-a.localhost', 'site-hotel-a-localhost')"
        )
        cur.execute(
            """
            INSERT INTO site_events
                (domain, session_id, event_type, action, path, event_key, occurred_at)
            VALUES ('hotel-a.localhost', 'S1', 'pageview', NULL, '/chambres',
                    'pg-audience-1', NOW() - INTERVAL '2 days')
            """
        )
        cur.execute(
            """
            INSERT INTO bot_hits
                (domain, ts, path, bot_name, bot_category, hit_type, status)
            VALUES ('hotel-a.localhost', NOW() - INTERVAL '1 day', '/tarifs',
                    'OpenAI', 'search_bot', 'crawl', 200)
            """
        )


def _rename(conn, old: str, new: str) -> None:
    """Rend `old` illisible en le renommant (échec « relation does not exist »)."""
    with conn.cursor() as cur:
        cur.execute(f'ALTER TABLE "{old}" RENAME TO "{new}"')


def _summary(client) -> dict:
    resp = client.get("/api/dashboard/summary?period=7d")
    assert resp.status_code == 200
    return resp.json()


def test_site_events_unreadable_keeps_the_ai_card(dashboard):
    # `site_events` devient illisible : la première lecture SQL échoue et avorte
    # la transaction. La source IA (bot_hits) doit malgré tout rester lisible.
    client, conn = dashboard

    baseline = _summary(client)
    assert baseline["cards"]["visits"]["status"] == "ok"
    assert baseline["cards"]["ai"]["status"] == "ok"

    _rename(conn, "site_events", "site_events_hidden")
    try:
        body = _summary(client)
    finally:
        _rename(conn, "site_events_hidden", "site_events")

    for card in ("visits", "actions", "sources"):
        assert body["cards"][card]["status"] == "unavailable", card
    ai = body["cards"]["ai"]
    assert ai["status"] == "ok"
    assert ai["top_content"][0]["path"] == "/tarifs"


def test_bot_hits_unreadable_keeps_the_audience_cards(dashboard):
    # Sens inverse : `bot_hits` illisible. Les trois cartes Audience (site_events)
    # restent disponibles et exactes.
    client, conn = dashboard

    _rename(conn, "bot_hits", "bot_hits_hidden")
    try:
        body = _summary(client)
    finally:
        _rename(conn, "bot_hits_hidden", "bot_hits")

    assert body["cards"]["ai"]["status"] == "unavailable"
    visits = body["cards"]["visits"]
    assert visits["status"] == "ok"
    assert visits["sessions"] == 1
    assert body["cards"]["actions"]["status"] == "ok"
    assert body["cards"]["sources"]["status"] == "ok"
    assert body["cards"]["sources"]["total_sessions"] == 1
