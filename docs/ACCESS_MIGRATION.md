# Migration 003 — Comptes et permissions hôtel

**Fichier** : `services/api/migrations/003_hotel_accounts_permissions.sql`
**Prérequis** : `db/init.sql` (base gelée) + migrations `001`, `002` déjà appliquées.
**Nature** : idempotente et **rejouable** (colonne marqueur `users.access_migrated_at`).

## 1. Changement de sémantique majeur

| | Ancien code | Nouveau code (après 003) |
|---|---|---|
| Ratachements de boîtes d'un compte | Liste vide = **propriétaire** : voit **toutes** les boîtes de l'organisation | Liste vide = **zéro boîte** accessible |
| Rôle d'hôtel | Absent | `users.org_role` (`admin` / `member`), **distinct** des permissions |
| Permissions | Implicites (rôle) | **Explicites** pour un membre (`user_permissions`) |
| Révocation de session | Absente | `users.session_epoch` (un JWT porte l'`epoch`) |

La migration rend **explicites** les accès effectifs d'avant bascule pour que
**rien ne soit perdu** (règles 1 à 6 ci-dessous). `db/init.sql` n'est **pas** modifié.

## 2. Précontrôle (lecture seule, sur une copie de base)

À exécuter **avant** la bascule, sur une **copie** de la base de production, pour
établir la liste des accès effectifs sous l'ancien code. **Aucune donnée
personnelle** n'est nécessaire (identifiants internes et comptes suffisent).

```sql
-- a) Comptes clients et leurs rattachements de boîtes (état « avant »).
SELECT u.id                                AS user_id,
       u.org_id,
       u.email,
       COUNT(um.mailbox_id)                AS links_before,
       COALESCE(array_agg(um.mailbox_id ORDER BY um.mailbox_id)
                FILTER (WHERE um.mailbox_id IS NOT NULL), '{}') AS mailboxes_before
  FROM users u
  LEFT JOIN user_mailboxes um ON um.user_id = u.id
 WHERE u.role = 'client'
 GROUP BY u.id, u.org_id, u.email
 ORDER BY u.id;

-- b) Anomalies bloquantes (la migration les refusera) :
SELECT id FROM users WHERE role = 'client' AND org_id IS NULL;
SELECT DISTINCT um.user_id, um.mailbox_id
  FROM user_mailboxes um
  JOIN users u     ON u.id = um.user_id
  JOIN mailboxes m ON m.id = um.mailbox_id
 WHERE u.org_id IS DISTINCT FROM m.org_id;

-- c) Rapport avant/après « boîtes vues » (sans données personnelles) :
--    l'ancien code voyait, pour un compte sans rattachement, TOUTES les boîtes
--    de son hôtel : reproduire ce calcul pour comparaison après bascule.
SELECT u.id AS user_id, u.org_id,
       CASE WHEN COUNT(um.mailbox_id) = 0
            THEN (SELECT COUNT(*) FROM mailboxes m WHERE m.org_id = u.org_id)
            ELSE COUNT(um.mailbox_id) END AS effective_mailboxes_before
  FROM users u
  LEFT JOIN user_mailboxes um ON um.user_id = u.id
 WHERE u.role = 'client'
 GROUP BY u.id, u.org_id
 ORDER BY u.id;
```

## 3. Application

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 --single-transaction \
  -f services/api/migrations/003_hotel_accounts_permissions.sql
```

`--single-transaction` (`-1`) est **indispensable** : le fichier est envoyé à
PostgreSQL en plusieurs ordres, et sans transaction englobante un précontrôle qui
échoue **après** un `ALTER TABLE` ou un `CREATE TABLE` laisserait ces écritures
validées (migration à moitié appliquée). Enveloppés dans une seule transaction,
tous les ordres sont **annulés ensemble** dès qu'un précontrôle lève une exception.

La migration exécute elle-même **deux précontrôles bloquants** (compte client sans
hôtel ; rattachement de boîte incohérent) : en cas d'anomalie, elle **échoue** et
**rien n'est écrit** (transaction annulée). Elle réalise ensuite le backfill
**idempotent** :

1. **Compte déjà limité à ≥1 boîte** → ces rattachements valides sont conservés.
2. **Compte existant à zéro rattachement** → on recrée **explicitement** toutes les
   boîtes de son hôtel (ce qu'il voyait avant) ; hôtel **sans boîte** → **zéro** lien.
   Les boîtes créées **après** la bascule relèvent d'une attribution explicite.
3. **Comptes clients existants** → droits effectifs repris sur Dashboard, Analytics,
   Documents et actions mail courantes (`dashboard.read`, `analytics.read`,
   `documents.read`, `mail.read`, `mail.send`, `mail.manage`).
4. **Anciens comptes « propriétaire » (liste vide)** → accès mail préservé, statut
   **client** conservé ; toute promotion admin d'hôtel se fait par **désignation explicite**.
5. **Admins Pierre** (`role='admin'`) → comptes et accès global préservés ; **aucune**
   permission stockée (leurs droits dérivent du rôle).
6. **Comptes clients sans hôtel / rattachements incohérents** → **rapport de
   précontrôle** et **blocage** de la bascule tant que l'anomalie n'est pas corrigée.
7. **Comptes créés *après* la bascule** (invitation acceptée, création par l'admin)
   → **hors rattrapage** : `create_user_with_access`/`accept_invitation` posent le
   marqueur `access_migrated_at` **dès la création**, donc un rejeu ne les touche
   pas. Un invité limité au Dashboard, avec zéro boîte, **reste** limité au
   Dashboard avec zéro boîte (il n'obtient ni les droits historiques, ni une boîte).

Sont **préservés** : identifiants de compte, mots de passe hachés, boîtes et données
de module. Les **sessions existantes** restent valides (l'`epoch` initial vaut `1`).

## 4. Contrôles post-bascule

```sql
-- Aucun compte non traité :
SELECT COUNT(*) FROM users WHERE access_migrated_at IS NULL;   -- attendu : 0

-- Aucune permission stockée pour un admin d'hôtel ou un admin Pierre (invariant) :
SELECT u.id FROM users u
  JOIN user_permissions p ON p.user_id = u.id
 WHERE u.role = 'admin' OR u.org_role = 'admin';               -- attendu : 0

-- Comparaison des accès effectifs (boîtes) avant / après : doit être identique.
SELECT u.id AS user_id, u.org_id, COUNT(um.mailbox_id) AS links_after
  FROM users u LEFT JOIN user_mailboxes um ON um.user_id = u.id
 WHERE u.role = 'client' GROUP BY u.id, u.org_id ORDER BY u.id;
```

Attendu : chaque compte client retrouve **exactement** ses accès d'avant bascule
(Dashboard / Analytics / Documents / Messagerie) ; les comptes à zéro boîte d'un
hôtel **sans** boîte restent à zéro ; aucun admin Pierre n'a de permission stockée.

## 5. Traitement des anomalies

- **Compte client sans hôtel** : rattacher le compte à un hôtel (`org_id`) **avant**
  la bascule, puis relancer.
- **Rattachement incohérent** (boîte hors de l'hôtel du compte) : corriger
  `user_mailboxes` (retirer ou réattribuer le lien) **avant** la bascule.
- La migration est **bloquante** : tant qu'une anomalie subsiste, **ne pas** mettre
  en production — sinon des droits à préserver ne pourraient pas être établis.

## 6. Ordre de déploiement

1. **Sauvegarde** de la base (`pg_dump`).
2. Appliquer **003** sur une **copie**, exécuter le **précontrôle** (§2) et la
   **comparaison** avant/après, corriger les anomalies.
3. Appliquer **003** en production (une seule fois).
4. Déployer le **code** (API + web) qui applique les nouvelles règles.
5. Exécuter les **contrôles post-bascule** (§4).

> La migration peut être appliquée **avant** le code : l'ancien code continue de
> fonctionner (les liens explicites remplacent l'ancien « propriétaire »).

## 7. Rollback

⚠️ **L'ancien code interprète une liste de boîtes vide comme un accès complet**
(toutes les boîtes de l'organisation). Un rollback **code uniquement** (sans
revenir sur les données) rétablirait donc un comportement **plus large** que prévu
pour les comptes restés à zéro lien.

Marche arrière sûre :

1. **Revenir au code précédent** *et* aux données précédentes : restaurer la
   **sauvegarde** prise en §6.1 (les colonnes `org_role`, `status`, `session_epoch`,
   `user_permissions`, `access_audit`, `invitations`, `mail_outbox` disparaissent
   avec la restauration).
2. **Ne jamais** revenir au seul code précédent sur des données migrées sans avoir
   d'abord vérifié qu'aucun compte client n'a **zéro** rattachement de boîte
   (sinon il recouvrerait l'accès à **toutes** les boîtes de son hôtel).

## 8. Rejeu (idempotence)

Relancer la migration **après** le premier passage est **sans danger** : seuls les
comptes **historiques** à `access_migrated_at IS NULL` sont traités. Les
**révocations** et les **modifications de droits faites après** le premier passage
sont **préservées**, une **nouvelle boîte** créée après la bascule n'est **pas**
automatiquement attribuée, et un **compte créé après la bascule** n'est **jamais
repris** (il porte le marqueur dès sa création). Des tests le vérifient sur
**PostgreSQL 16 réel** (`services/api/tests/test_migration_pg.py`).
