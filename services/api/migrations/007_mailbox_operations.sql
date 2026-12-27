-- 007 — Fiabiliser les opérations Stalwart sur les boîtes mail.
--
-- Trois ajouts, tous **additifs** et **idempotents** (`db/init.sql` n'est pas
-- modifié ; les boîtes existantes gardent `state = 'active'`) :
--
--   1. **Preuve de propriété distante** (`mailboxes.stalwart_account_id`) :
--      identifiant du compte Stalwart créé par Pierre. Il permet, avant toute
--      modification ou destruction, de **vérifier la correspondance** avec le
--      compte trouvé côté serveur. Sans identifiant enregistré (compte distant
--      préexistant), Pierre **ne peut pas** prouver qu'il gère ce compte : un
--      conflit est renvoyé et **rien** n'est modifié (ni identifiants, ni
--      messages).
--
--   2. **Jeton d'opération** (`mailboxes.op_token`) : chaque opération qui parle
--      à Stalwart (création, reprise, suspension, réactivation, suppression)
--      réclame la boîte en y posant un jeton **unique**, puis n'applique son
--      résultat en base que si le jeton est **toujours le sien**. Un **retour
--      tardif** (réponse arrivée après qu'une opération plus récente a pris la
--      main) ne peut donc **jamais** écraser un état plus récent.
--
--   3. **État `suspending`** : la suspension locale (blocage immédiat de la
--      consultation et des envois) est acquise dès que l'état est posé ; la
--      coupure des **accès directs** Stalwart (révocation du mot de passe) peut
--      être **en attente** ou **en échec**. `suspending` distingue cet état
--      intermédiaire **reprenable** de la suspension **confirmée** (`suspended`).
--      Une boîte `suspending` reste **bloquée** (jamais `active`) et occupe sa
--      place ; une relance rappelle Stalwart **sans** repasser la boîte en service.
--
-- Application manuelle, une seule fois :
--   psql -v ON_ERROR_STOP=1 --single-transaction -f 007_mailbox_operations.sql

-- ---------------------------------------------------------------------------
-- 1. Preuve de propriété distante + jeton d'opération
-- ---------------------------------------------------------------------------
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS stalwart_account_id TEXT;
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS op_token TEXT NOT NULL DEFAULT '';

-- ---------------------------------------------------------------------------
-- 2. État `suspending` — élargit la contrainte CHECK de la migration 006
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'mailboxes_state_check'
          AND pg_get_constraintdef(oid) NOT LIKE '%suspending%'
    ) THEN
        ALTER TABLE mailboxes DROP CONSTRAINT mailboxes_state_check;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'mailboxes_state_check'
    ) THEN
        ALTER TABLE mailboxes ADD CONSTRAINT mailboxes_state_check
            CHECK (state IN ('provisioning', 'active', 'suspending', 'suspended', 'failed'));
    END IF;
END $$;
