-- 1. Organisations (hôtels / restaurants clients)
CREATE TABLE IF NOT EXISTS organizations (
    id                 SERIAL PRIMARY KEY,
    name               TEXT NOT NULL,
    domain             TEXT UNIQUE NOT NULL,
    plan               TEXT NOT NULL DEFAULT 'analyse' CHECK (plan IN ('heberge', 'analyse')),
    stripe_customer_id TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Utilisateurs du Workspace (clients + super-admin Enzo)
CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    org_id        INTEGER REFERENCES organizations(id) ON DELETE CASCADE,
    email         TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name     TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'client' CHECK (role IN ('client', 'admin')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Boîtes mail rattachées à une organisation (ex. 3 adresses pour un hôtel)
CREATE TABLE IF NOT EXISTS mailboxes (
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

-- 3.1 Droits d'accès par boîte (Lot 8) : un login ne voit que les adresses qui lui
--     sont rattachées. Aucun rattachement pour un utilisateur = accès complet à son
--     organisation (propriétaire) ; dès qu'un rattachement existe, il est restrictif.
CREATE TABLE IF NOT EXISTS user_mailboxes (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, mailbox_id)
);

-- 4. Archives PDF (comptes rendus du lundi + factures)
CREATE TABLE IF NOT EXISTS documents (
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

CREATE INDEX IF NOT EXISTS idx_documents_org_type
    ON documents (org_id, doc_type, created_at DESC);

-- 5. Trafic bots IA & clics humains (alimenté par services/collector)
CREATE TABLE IF NOT EXISTS bot_hits (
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

CREATE INDEX IF NOT EXISTS idx_bot_hits_domain_ts
    ON bot_hits (domain, ts DESC);