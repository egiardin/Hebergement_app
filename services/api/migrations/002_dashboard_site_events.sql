-- 002 — Dashboard hôtelier V1 : rattachement site <-> hôtel et sessions humaines.
--
-- Le collecteur GEO (`services/collector`) ne classe que les robots IA (`bot_hits`).
-- Cette migration ajoute :
--   1. `sites`       : rattache la clé publique de collecte d'un site à son
--                      organisation (l'hôtel). La clé est un identifiant public,
--                      embarqué dans le module de mesure ; le serveur s'en sert
--                      pour retrouver le domaine côté serveur (jamais le client).
--   2. `site_events` : une ligne par événement de session humaine (vue de page ou
--                      action). L'attribution d'une source unique par session et
--                      tous les comptages sont faits par l'API (`app/dashboard.py`).
--
-- Idempotente : ré-exécutable sur une base neuve (après `db/init.sql`) comme sur
-- une base existante. `db/init.sql` (base gelée) n'est pas modifié.

CREATE TABLE IF NOT EXISTS sites (
    id         SERIAL PRIMARY KEY,
    org_id     INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    domain     TEXT NOT NULL,
    site_key   TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (domain),
    UNIQUE (site_key)
);

CREATE TABLE IF NOT EXISTS site_events (
    id           BIGSERIAL PRIMARY KEY,
    domain       TEXT NOT NULL,                         -- rattachement serveur
    session_id   TEXT NOT NULL,
    event_type   TEXT NOT NULL CHECK (event_type IN ('pageview', 'action')),
    action       TEXT CHECK (action IN ('form', 'call', 'book')),
    path         TEXT NOT NULL DEFAULT '/',
    referer      TEXT NOT NULL DEFAULT '',
    utm_source   TEXT NOT NULL DEFAULT '',
    utm_medium   TEXT NOT NULL DEFAULT '',
    utm_campaign TEXT NOT NULL DEFAULT '',
    event_key    TEXT NOT NULL,                         -- clé d'idempotence (réémissions)
    occurred_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),     -- horodatage de l'événement (client)
    received_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),     -- horodatage de réception (serveur, borne le débit)
    CONSTRAINT site_events_key_unique UNIQUE (domain, event_key),
    CONSTRAINT site_events_action_required
        CHECK (event_type <> 'action' OR action IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_site_events_domain_ts
    ON site_events (domain, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_site_events_domain_session
    ON site_events (domain, session_id);
CREATE INDEX IF NOT EXISTS idx_site_events_domain_received
    ON site_events (domain, received_at DESC);

-- Amorçage : un site par organisation **pas encore rattachée**. La clé de collecte
-- est **dérivée du domaine** (stable et lisible, ex. `hotel-a.localhost` →
-- `site-hotel-a-localhost`) ; elle ne dépend donc **pas** de l'`id` de
-- l'organisation (qui varie d'une installation à l'autre) : la même balise
-- `<script data-site-key="…">` reste valable après ré-amorçage ou migration.
--
-- Deux garanties recherchées :
--   * **clés existantes préservées** : on ne touche jamais à une organisation qui
--     possède déjà un site — un rejeu sur une base déjà migrée n'écrit rien ;
--   * **aucune collision** : deux domaines distincts peuvent produire le même
--     « slug » (ex. `hotel.a.localhost` et `hotel-a.localhost` se replient tous
--     deux en `site-hotel-a-localhost`). La clé est alors suffixée (`-2`, `-3`, …)
--     jusqu'à être libre, sans jamais reprendre une clé déjà attribuée.
-- Un simple `INSERT … ON CONFLICT (domain) DO NOTHING` ne suffit pas : il ne
-- couvre pas la contrainte `UNIQUE (site_key)` et ferait échouer tout le lot.
DO $$
DECLARE
    org       RECORD;
    base_key  TEXT;
    candidate TEXT;
    suffix    INTEGER;
BEGIN
    FOR org IN
        SELECT o.id, o.domain
        FROM organizations o
        WHERE NOT EXISTS (SELECT 1 FROM sites s WHERE s.domain = o.domain)
        ORDER BY o.id
    LOOP
        base_key := 'site-' || regexp_replace(lower(org.domain), '[^a-z0-9]+', '-', 'g');
        candidate := base_key;
        suffix := 2;
        WHILE EXISTS (SELECT 1 FROM sites s WHERE s.site_key = candidate) LOOP
            candidate := base_key || '-' || suffix;
            suffix := suffix + 1;
        END LOOP;
        INSERT INTO sites (org_id, domain, site_key)
        VALUES (org.id, org.domain, candidate)
        ON CONFLICT (domain) DO NOTHING;
    END LOOP;
END $$;
