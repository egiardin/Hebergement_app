-- 006 — Gestion des boîtes mail par organisation (quota + état des boîtes).
--
-- Deux besoins distincts et complémentaires :
--
--   1. **Quota** : chaque organisation porte un **nombre maximal de boîtes**
--      (`organizations.mailbox_quota`). `NULL` = quota **non réglé** : le
--      libre-service reste **fermé** (un admin d'établissement ne peut pas créer
--      de boîte) jusqu'au **réglage explicite** par l'admin Pierre. Une valeur
--      `>= 0` ouvre la création bornée. Pierre, lui, n'est **jamais** borné.
--
--   2. **État des boîtes** : une boîte peut être `active`, `suspended` ou, le
--      temps d'un provisionnement Stalwart, `provisioning`/`failed`. Une boîte
--      **suspendue occupe une place** ; une création **en cours réserve une
--      place** ; une **suppression** (destruction de la ligne) **libère** la
--      place. L'**usage** d'une organisation = `COUNT(*)` de ses lignes
--      `mailboxes`, tous états confondus : c'est cette valeur qui est comparée au
--      quota.
--
-- `db/init.sql` (base gelée) n'est **pas** modifié. Migration **additive**,
-- **idempotente** et **rejouable** (`ADD COLUMN IF NOT EXISTS`, contraintes CHECK
-- conditionnelles) : les boîtes **existantes** (provisionnées par l'opérateur ou
-- les fixtures) gardent `state = 'active'` (valeur par défaut) et continuent de
-- fonctionner ; aucun rattachement (`user_mailboxes`) ni identifiant chiffré
-- n'est touché.
--
-- Application manuelle, une seule fois :
--   psql -v ON_ERROR_STOP=1 --single-transaction -f 006_organization_mailboxes.sql

-- ---------------------------------------------------------------------------
-- 1. Quota de boîtes par organisation (`NULL` = libre-service fermé)
-- ---------------------------------------------------------------------------
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS mailbox_quota INTEGER;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'organizations_mailbox_quota_check') THEN
        ALTER TABLE organizations ADD CONSTRAINT organizations_mailbox_quota_check
            CHECK (mailbox_quota IS NULL OR mailbox_quota >= 0);
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 2. État d'une boîte + horodatages de provisionnement/suspension
-- ---------------------------------------------------------------------------
-- `state` :
--   * `provisioning` — place **réservée** en base, compte Stalwart en cours de
--                      création (compte déjà la place) ;
--   * `active`       — boîte en service, lisible et expéditrice ;
--   * `suspended`    — boîte **suspendue** : les messages, brouillons et
--                      rattachements sont **conservés**, mais la consultation et
--                      les envois sont **bloqués** (y compris Stalwart — les
--                      identifiants de la boîte sont révoqués). Elle **occupe**
--                      toujours sa place ;
--   * `failed`       — le provisionnement Stalwart a échoué ou n'a pas répondu :
--                      la place reste **réservée**, l'état est **explicite** et
--                      **reprenable** (une relance ne duplique pas la boîte).
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS state TEXT NOT NULL DEFAULT 'active';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'mailboxes_state_check') THEN
        ALTER TABLE mailboxes ADD CONSTRAINT mailboxes_state_check
            CHECK (state IN ('provisioning', 'active', 'suspended', 'failed'));
    END IF;
END $$;

ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS provisioned_at TIMESTAMPTZ;
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS suspended_at TIMESTAMPTZ;
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS last_error TEXT;

-- Index de lecture par organisation et état (liste de gestion, comptage).
CREATE INDEX IF NOT EXISTS idx_mailboxes_org_state ON mailboxes (org_id, state);
