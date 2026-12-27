-- 004 — Photo de signature (Drive) par boîte.
--
-- Une boîte peut porter la **référence** d'une photo de signature hébergée dans
-- un dossier Google Drive privé dédié — l'**identifiant Drive** du fichier, et
-- non l'image elle-même. La copie envoyée est incorporée au message par le
-- circuit des pièces jointes `inline` (Content-ID) ; la référence en base n'est
-- que le pointeur vers l'original.
--
-- Colonne **additive**, **nullable** : les boîtes existantes gardent `NULL`
-- (aucune photo). Migration **indépendante** et **rejouable**
-- (`ADD COLUMN IF NOT EXISTS`) — relancer ce fichier ne change rien.
--
-- `db/init.sql` (base gelée) n'est pas modifié. Application manuelle, une seule
-- fois : `psql -v ON_ERROR_STOP=1 --single-transaction -f 004_signature_photo.sql`.

ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS signature_photo_file_id TEXT;
