-- 005 — Console Administration Pierre : organisations.
--
-- Une organisation (hôtel, restaurant **ou Pierre elle-même**) devient une entité
-- administrable : on peut la **créer**, la **modifier**, l'**archiver** puis la
-- **réactiver**. Pierre est modélisée comme une **organisation ordinaire** : la
-- même table, les mêmes règles, aucune colonne ni branche « spéciale Pierre ».
--
-- `db/init.sql` (base gelée) n'est pas modifié. Migration **additive**,
-- **idempotente** et **rejouable** (`ADD COLUMN IF NOT EXISTS`, contrainte CHECK
-- conditionnelle) : les organisations **existantes** gardent l'état `active`
-- (valeur par défaut) — rien n'est perdu et un rejeu ne change rien.
--
-- `status` :
--   * `active`   — état normal, l'organisation peut être administrée et invitée ;
--   * `archived` — organisation **archivée**, mais **réversible** :
--                  l'archivage n'efface rien (comptes, boîtes, droits et
--                  historiques conservés) ; on la réactive en repassant à
--                  `active`. Une organisation archivée reste **lisible** (elle
--                  apparaît dans la liste avec son état) mais n'accepte plus de
--                  nouvelle invitation tant qu'elle n'est pas réactivée.
--
-- Aucune donnée utilisateur n'est déplacée ni supprimée : la migration ne fait
-- qu'ajouter l'état. Le provisionnement Caddy/Stalwart et la purge relèvent du
-- lot suivant.
--
-- Application manuelle, une seule fois :
--   psql -v ON_ERROR_STOP=1 --single-transaction -f 005_platform_organizations.sql

-- ---------------------------------------------------------------------------
-- 1. État d'organisation (réversible) + horodatage d'archivage
-- ---------------------------------------------------------------------------
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'organizations_status_check') THEN
        ALTER TABLE organizations ADD CONSTRAINT organizations_status_check
            CHECK (status IN ('active', 'archived'));
    END IF;
END $$;

-- Index de lecture de la liste administrable (état → identifiant).
CREATE INDEX IF NOT EXISTS idx_organizations_status ON organizations (status, id);

-- ---------------------------------------------------------------------------
-- 2. Rôle d'hôtel porté par l'invitation (inviter le « premier admin »)
-- ---------------------------------------------------------------------------
-- Pierre (ou l'admin d'un hôtel) peut inviter **l'administrateur** d'une
-- organisation : l'invitation porte alors `org_role = 'admin'`, et l'activation
-- crée le compte directement **administrateur d'hôtel** (droits dérivés du rôle,
-- aucune permission stockée). Valeur par défaut `member` : les invitations
-- existantes et celles des membres ne changent pas de comportement.
ALTER TABLE invitations ADD COLUMN IF NOT EXISTS org_role TEXT NOT NULL DEFAULT 'member';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'invitations_org_role_check') THEN
        ALTER TABLE invitations ADD CONSTRAINT invitations_org_role_check
            CHECK (org_role IN ('admin', 'member'));
    END IF;
END $$;
