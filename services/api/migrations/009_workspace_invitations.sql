-- 009 — Invitations au Workspace : « salarié de l'hôtel » et « collaborateur externe ».
--
-- Additive et **rejouable** : chaque instruction est idempotente
-- (`ADD COLUMN IF NOT EXISTS`, contrainte créée seulement si absente). Les
-- invitations et comptes existants ne sont pas modifiés :
--
--   * `kind` vaut `external` par défaut : une invitation historique reste
--     « adresse = login = destination, sans échéance d'accès » — exactement son
--     comportement d'origine ;
--   * `login`/`delivery_email` restent `NULL` pour ces lignes (repli sur
--     `email`), `duration_days`/`duration_months` valent 0 (aucune échéance).
--
-- Aucune donnée n'est supprimée ni déplacée : le parcours du premier admin
-- (`/api/admin/organizations/{id}/invitations`) et les boîtes existantes
-- continuent de fonctionner sans changement.

-- ---------------------------------------------------------------------------
-- 1. Invitations : type, login, adresse de destination, durée d'accès
-- ---------------------------------------------------------------------------
-- `email` désigne désormais le **login du compte** (l'adresse qui servira à se
-- connecter) ; `delivery_email` est l'adresse qui **reçoit l'e-mail** (adresse
-- personnelle d'un salarié, `NULL` pour un externe : la destination est le
-- login lui-même).
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'external';
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS login TEXT;
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS delivery_email TEXT;

-- Durée d'accès demandée pour un **collaborateur externe**, en jours et/ou en
-- mois calendaires. Elle **commence à l'activation** : l'échéance réelle est
-- calculée au moment de la consommation du lien, pas à la création. Cette durée
-- est **distincte** de `expires_at`, qui borne la **validité du lien**.
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS duration_days INTEGER NOT NULL DEFAULT 0;
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS duration_months INTEGER NOT NULL DEFAULT 0;

-- Salarié : boîte créée à la demande de l'admin (partie locale) et référence de
-- la boîte effectivement créée (traçabilité ; la suppression de la boîte ne
-- supprime pas l'invitation).
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS mailbox_local_part TEXT;
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS created_mailbox_id INTEGER
    REFERENCES mailboxes(id) ON DELETE SET NULL;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'invitations_kind_check') THEN
        ALTER TABLE invitations ADD CONSTRAINT invitations_kind_check
            CHECK (kind IN ('staff', 'external'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'invitations_duration_check') THEN
        ALTER TABLE invitations ADD CONSTRAINT invitations_duration_check
            CHECK (duration_days >= 0 AND duration_months >= 0);
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 2. Comptes : échéance d'accès (collaborateur externe)
-- ---------------------------------------------------------------------------
-- `NULL` = aucun terme (comptes historiques, salariés, admins). Une échéance
-- passée fait refuser la connexion **et** les requêtes d'une session déjà
-- ouverte (`deps.get_current_user`), tout en **conservant** compte, boîtes et
-- historique.
ALTER TABLE users ADD COLUMN IF NOT EXISTS access_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_users_access_expires ON users (access_expires_at)
    WHERE access_expires_at IS NOT NULL;
