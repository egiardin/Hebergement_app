-- 003 — Comptes et permissions hôtel.
--
-- Chaque personne a son propre compte Pierre, rattaché à **un** hôtel. Les
-- permissions de lecture et de consultation de boîte deviennent **explicites**
-- et rattachées au contexte de l'hôtel ; le rôle d'administration de l'hôtel
-- (`org_role`) reste **distinct** des permissions de données.
--
-- Changement de sémantique majeur : **une liste de boîtes vide vaut zéro boîte**.
-- L'ancien code interprétait zéro rattachement comme « propriétaire voit toutes
-- les boîtes de son organisation » ; la migration rend explicites les accès
-- effectifs d'avant bascule pour que **rien ne soit perdu** (règles 1 à 6).
--
-- `db/init.sql` (base gelée) n'est pas modifié. Migration **idempotente** et
-- **rejouable** : les révocations et modifications faites après le premier
-- passage sont préservées (colonne marqueur `users.access_migrated_at`).
--
-- Ordre d'exécution : précontrôle → lecture seule (documenté dans
-- `docs/ACCESS_MIGRATION.md`), puis application de ce fichier, une seule fois.

-- ---------------------------------------------------------------------------
-- 1. Colonnes de rôle, d'état et de portée de session sur `users`
-- ---------------------------------------------------------------------------
ALTER TABLE users ADD COLUMN IF NOT EXISTS org_role TEXT NOT NULL DEFAULT 'member';
ALTER TABLE users ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';
ALTER TABLE users ADD COLUMN IF NOT EXISTS session_epoch INTEGER NOT NULL DEFAULT 1;
-- Marqueur de migration : renseigné pour chaque compte traité par le backfill.
-- Sur un rejeu, un compte déjà marqué est **ignoré** (les révocations et
-- modifications postérieures restent intactes).
--
-- IMPORTANT : tout compte **créé après** la bascule (via `create_user_with_access`
-- ou `accept_invitation`) porte ce marqueur **dès sa création**. Il n'est donc
-- jamais repris par un rejeu : un nouveau compte garde exactement les droits et
-- les boîtes qu'on lui a explicitement attribués, sans hériter des droits
-- historiques ni de toutes les boîtes de son hôtel.
ALTER TABLE users ADD COLUMN IF NOT EXISTS access_migrated_at TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_org_role_check') THEN
        ALTER TABLE users ADD CONSTRAINT users_org_role_check
            CHECK (org_role IN ('admin', 'member'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_status_check') THEN
        ALTER TABLE users ADD CONSTRAINT users_status_check
            CHECK (status IN ('active', 'disabled'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_users_org_role ON users (org_id, org_role);

-- ---------------------------------------------------------------------------
-- 2. Permissions explicites d'un membre (`user_permissions`)
-- ---------------------------------------------------------------------------
-- L'admin Pierre et l'admin d'hôtel **n'ont aucune ligne** ici : leurs droits
-- découlent de leur rôle, seul le serveur en décide. Un membre n'a que ce qui
-- est stocké ; aucune permission stockée = aucun droit.
CREATE TABLE IF NOT EXISTS user_permissions (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    permission TEXT NOT NULL,
    granted_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, permission)
);

-- ---------------------------------------------------------------------------
-- 3. Journal des modifications d'accès (`access_audit`)
-- ---------------------------------------------------------------------------
-- Qui a invité, modifié ou révoqué un accès, pour quel hôtel et à quelle date.
-- Aucun jeton ni secret n'y est écrit (les invitations ne stockent que le haché).
CREATE TABLE IF NOT EXISTS access_audit (
    id             BIGSERIAL PRIMARY KEY,
    org_id         INTEGER REFERENCES organizations(id) ON DELETE SET NULL,
    actor_user_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    action         TEXT NOT NULL,
    target_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    details        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_access_audit_org ON access_audit (org_id, id DESC);

-- ---------------------------------------------------------------------------
-- 4. Invitations (`invitations`)
-- ---------------------------------------------------------------------------
-- Lien à usage unique et expirant ; seule l'empreinte sha256 du jeton est
-- stockée (`token_hash`). L'activation consomme le jeton et crée le compte avec
-- ses droits dans une **seule transaction** (voir `PgRepo.accept_invitation`).
CREATE TABLE IF NOT EXISTS invitations (
    id              SERIAL PRIMARY KEY,
    org_id          INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email           TEXT NOT NULL,
    full_name       TEXT NOT NULL DEFAULT '',
    token_hash      TEXT NOT NULL UNIQUE,
    permissions     TEXT[] NOT NULL DEFAULT '{}',
    mailbox_ids     INTEGER[] NOT NULL DEFAULT '{}',
    expires_at      TIMESTAMPTZ NOT NULL,
    consumed_at     TIMESTAMPTZ,
    revoked_at      TIMESTAMPTZ,
    delivery_status TEXT NOT NULL DEFAULT 'pending',
    delivery_error  TEXT,
    last_sent_at    TIMESTAMPTZ,
    invited_by      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_invitations_org ON invitations (org_id, id DESC);
-- Une seule invitation **en attente** par (hôtel, adresse) : la contrainte
-- partielle ne bloque ni les invitations consommées, ni les invitations
-- révoquées ou expirées (l'adresse peut alors être réinvitée).
CREATE UNIQUE INDEX IF NOT EXISTS idx_invitations_pending_email
    ON invitations (org_id, email)
    WHERE consumed_at IS NULL AND revoked_at IS NULL;

-- ---------------------------------------------------------------------------
-- 5. Boîte de capture des invitations (`mail_outbox`)
-- ---------------------------------------------------------------------------
-- Canal transactionnel par défaut (`INVITE_MAIL_MODE=outbox`) : le message est
-- écrit en base, lisible par l'API — c'est la boîte de capture des tests. Le
-- canal `smtp` (recette) utilise aussi `INVITE_CAPTURE_ADDRESS`.
CREATE TABLE IF NOT EXISTS mail_outbox (
    id         BIGSERIAL PRIMARY KEY,
    to_address TEXT NOT NULL,
    subject    TEXT NOT NULL,
    body       TEXT NOT NULL,
    error      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ---------------------------------------------------------------------------
-- 6. Backfill des accès existants (règles 1 à 6)
-- ---------------------------------------------------------------------------
-- Précontrôle bloquant d'abord : si une anomalie empêche d'établir les droits à
-- préserver, la migration **échoue** (transaction annulée, rien n'est écrit) —
-- « Bloque la mise en service si une anomalie empêche d'établir les droits à
-- préserver. ». Sinon, les accès effectifs d'avant bascule sont **repris
-- explicitement** : aucun compte ne perd un accès qu'il avait.
DO $$
DECLARE
    client_permissions TEXT[] := ARRAY[
        'dashboard.read', 'analytics.read', 'documents.read',
        'mail.read', 'mail.send', 'mail.manage'
    ];
    anomalies TEXT;
    rec       RECORD;
    linked    INTEGER;
BEGIN
    -- Précontrôle (bloquant) — compte client sans hôtel.
    SELECT string_agg('#' || id, ', ' ORDER BY id) INTO anomalies
      FROM users WHERE role = 'client' AND org_id IS NULL;
    IF anomalies IS NOT NULL THEN
        RAISE EXCEPTION
            'Précontrôle 003 : comptes clients sans hôtel (org_id NULL) : %. '
            'Rattache-les à un hôtel ou corrige-les avant la bascule.', anomalies;
    END IF;

    -- Précontrôle (bloquant) — rattachement de boîte incohérent (boîte d'un autre hôtel).
    SELECT string_agg(DISTINCT '#' || um.user_id || '→#' || um.mailbox_id, ', ') INTO anomalies
      FROM user_mailboxes um
      JOIN users u     ON u.id = um.user_id
      JOIN mailboxes m ON m.id = um.mailbox_id
     WHERE u.org_id IS DISTINCT FROM m.org_id;
    IF anomalies IS NOT NULL THEN
        RAISE EXCEPTION
            'Précontrôle 003 : rattachements incohérents (boîte hors de l''hôtel) : %. '
            'Corrige-les avant la bascule.', anomalies;
    END IF;

    -- Backfill — uniquement les comptes **historiques pas encore migrés**
    -- (`access_migrated_at IS NULL`). Les comptes créés après la bascule portent
    -- déjà ce marqueur : ils sont donc exclus du rattrapage.
    FOR rec IN
        SELECT id, org_id, role
          FROM users
         WHERE access_migrated_at IS NULL
         ORDER BY id
    LOOP
        IF rec.role = 'client' THEN
            -- Règles 1/2/4 : rattachements explicites de boîtes.
            --   * déjà limité à ≥1 boîte → ces rattachements valides sont conservés ;
            --   * zéro rattachement → on recrée explicitement ce qu'il voyait
            --     (toutes les boîtes de son hôtel) ; hôtel sans boîte → zéro.
            SELECT COUNT(*) INTO linked FROM user_mailboxes WHERE user_id = rec.id;
            IF linked = 0 THEN
                INSERT INTO user_mailboxes (user_id, mailbox_id)
                SELECT rec.id, m.id FROM mailboxes m WHERE m.org_id = rec.org_id
                ON CONFLICT DO NOTHING;
            END IF;

            -- Règle 3 : droits effectifs repris (Dashboard, Analytics, Documents,
            -- actions messagerie). L'administration d'hôtel n'est **pas** déduite :
            -- elle se fait par désignation explicite (règle 4).
            INSERT INTO user_permissions (user_id, permission)
            SELECT rec.id, p FROM unnest(client_permissions) AS p
            ON CONFLICT DO NOTHING;
        END IF;
        -- Règle 5 : les admins Pierre (role='admin') ne reçoivent aucune
        -- permission stockée — leur accès global reste porté par le rôle.

        UPDATE users SET access_migrated_at = NOW() WHERE id = rec.id;
    END LOOP;
END $$;
