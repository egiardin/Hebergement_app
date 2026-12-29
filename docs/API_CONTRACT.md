# Contrat API — Pierre Workspace (v1)

Base URL : `/api`
Auth : JWT dans header `Authorization: Bearer <token>` (sauf `/api/auth/login`).
Format d'erreur standard : `{ "detail": "Message clair en français" }`.

## 1. Auth, rôles et permissions (Lot 2 — TRAE ; Comptes et permissions hôtel — TRAE)
- `POST /api/auth/login`
  - Body : `{ "email": "string", "password": "string" }`
  - Réponse 200 : `{ "access_token": "jwt", "token_type": "bearer", "user": { ...objet « user » ci-dessous... } }`
  - Erreurs : **401** identifiants incorrects ; **403** compte désactivé **ou accès expiré** (collaborateur externe à l'échéance — compte, boîtes et historique conservés).
- `GET /api/auth/me`
  - Réponse 200 : l'objet « user » ci-dessous (l'identité et les droits sont **relus en base** à chaque requête).

### Objet « user » (réponse de login et de `/auth/me`)
```json
{
  "id": 1, "email": "lea@hotel-a.fr", "full_name": "Léa",
  "role": "client | admin", "org_id": 1, "org_name": "Hôtel A",
  "domain": "hotel-a.fr", "plan": "heberge|analyse",
  "org_role": "admin | member", "status": "active | disabled",
  "permissions": ["dashboard.read", "mail.read", "..."],
  "modules": [{ "key": "dashboard", "path": "/dashboard", "permission": "dashboard.read" }],
  "landing": "/dashboard",
  "hotel_admin": false, "platform_admin": false, "impersonating": false,
  "access_expires_at": null
}
```
- `access_expires_at` : **échéance d'accès** d'un **collaborateur externe** (`null` = sans terme). Elle borne la connexion et les requêtes **des sessions déjà ouvertes** (relue en base à chaque requête). Le client s'en sert aussi pour **ne pas servir** la copie hors connexion après l'échéance **et** pour **fermer la session ouverte sans réseau** : à l'échéance, un minuteur local ferme et purge la session comme une déconnexion (une conversation déjà à l'écran disparaît, retour à la connexion **sans 401**), y compris pour un onglet laissé en arrière-plan (réévalué au retour au premier plan). Le refus serveur (connexion et requêtes des sessions expirées) reste en place.
- `modules` et `landing` découlent des droits **résolus côté serveur** : le menu
  de l'interface n'en est qu'une **représentation**. `modules` liste tous les
  modules ouverts par les droits ; `landing` = première page **réellement livrée**
  (écran d'arrivée après connexion), `null` si aucune. Un droit dont l'écran
  n'existe pas encore côté React (`analytics.read`, `documents.read`) ouvre bien la
  permission, mais n'est **jamais** une page d'arrivée : l'interface affiche alors
  l'écran « Aucun module disponible » plutôt que de renvoyer vers une route
  inexistante (`access.DELIVERED_MODULES`).

### Trois niveaux de rôle (indépendants)
| Niveau | Détection | Portée |
|---|---|---|
| **admin Pierre** | `role = "admin"` **sans** impersonation | Accès global (toutes les organisations) |
| **admin d'hôtel** | `role = "client"` + `org_role = "admin"` | **Un seul** hôtel (`org_id`), tous les droits de son hôtel, y compris « Gérer mon hôtel » |
| **membre d'hôtel** | `role = "client"` + `org_role = "member"` | Uniquement les permissions **explicites** stockées ; aucune par défaut |

> Le rôle n'est **jamais** déduit du nom, de l'adresse e-mail ni du nombre de
> boîtes. Il est **désigné** (admin Pierre) ou **délégué** (admin d'hôtel vers un membre).

### Permissions (source unique : `services/api/app/access.py`)
- `dashboard.read` — consulter le Dashboard hôtelier (§6).
- `analytics.read` — consulter le résumé Analytics (§2).
- `documents.read` — consulter et télécharger les documents PDF (§3).
- `mail.read` — lire les messages et lister les boîtes (§5).
- `mail.send` — écrire et envoyer des messages (§5).
- `mail.manage` — gérer messages, réglages, libellés, filtres (§5).
- `hotel.manage` — « Gérer mon hôtel » (§8) : **non délégable** par un admin d'hôtel.
- `admin.global` — dérivé du rôle admin Pierre, **jamais stocké**.

Un admin Pierre (session normale) et un admin d'hôtel détiennent **toutes** les
permissions de leur portée ; un membre ne détient que celles stockées dans
`user_permissions`. Chaque route protégée déclare la permission qu'elle exige et
le serveur renvoie **403** « Ton accès ne couvre pas cette fonction. » sinon.

## 2. Analytics GEO (Lot 2 — TRAE)
- Permission : `analytics.read` sur le résumé ; `admin.global` (admin Pierre) sur l'export.
- `GET /api/analytics/summary?days=7&domain=` *(paramètre `domain` réservé au rôle `admin`)*
  - Réponse 200 :
    ```json
    {
      "domain": "hotel-a.localhost",
      "days": 7,
      "kpi": {
        "geo_score": 90,
        "ai_visits": 42,
        "crawls": 25,
        "live_fetches": 12,
        "human_referrals": 5,
        "blocked_scrapers": 18,
        "errors_404": 1,
        "avg_latency_ms": 6.2,
        "bytes_ai": 154200
      },
      "by_bot": [{ "bot_name": "OpenAI", "hits": 20 }],
      "timeline": [{ "day": "2026-12-07", "crawls": 5, "live_fetches": 3, "referrals": 1 }],
      "top_pages": [{ "domain": "hotel-a.localhost", "path": "/", "hits": 15, "live_hits": 4, "human_clicks": 2 }],
      "alerts_404": [{ "domain": "hotel-a.localhost", "path": "/tarifs", "bot_name": "Claude", "hits": 1 }],
      "geo_files": { "/llms.txt": 2, "/robots.txt": 4, "/sitemap.xml": 1 }
    }
    ```
- `GET /api/analytics/export.csv?days=30&domain=` *(rôle `admin` uniquement)* -> renvoie `text/csv`.

## 3. Documents PDF : Comptes rendus & Factures (Lot 2 — TRAE)
- Permission : `documents.read`.
- `GET /api/documents?doc_type=weekly_report|invoice`
  - Réponse 200 : `[{ "id": 1, "doc_type": "weekly_report", "title": "Bilan semaine 49", "period_start": "2026-11-30", "period_end": "2026-12-06", "amount_cents": null, "status": "ready", "created_at": "2026-12-07T08:00:00Z" }]`
- `GET /api/documents/{id}/download?inline=true|false` -> stream `application/pdf` (vérifie que `doc.org_id == user.org_id` ou `role == admin`).

## 4. Admin Pierre & Impersonation (Lot 2 — TRAE ; droits d'accès Lot 8 — TRAE ; désignation d'admin d'hôtel — TRAE ; console Administration Pierre / organisations — TRAE)
Toutes ces routes exigent l'**admin Pierre en session normale** (`admin.global`) :
une session d'assistance (JWT d'impersonation) en est **exclue** (403).

Pierre est modélisée comme une **organisation ordinaire** (création, modification, archivage/réactivation, invitation de son premier admin : mêmes routes, mêmes règles, aucune branche « spéciale Pierre »).

- `GET /api/admin/organizations` -> liste toutes les organisations + nb de boîtes mail + nb de hits 7j + **état** + **verrouillage du domaine**.
  - Réponse 200 : `[{ "id", "name", "domain", "plan", "status": "active|archived", "archived_at": null|ISO8601, "mailbox_count", "hits_7d", "domain_locked": bool, "domain_lock_reasons": [string] }]`. Pierre est une organisation **ordinaire** de cette liste. `domain_locked` vaut `true` dès que l'organisation a un **site, des boîtes ou des mesures** rattachés ; `domain_lock_reasons` en donne les motifs lisibles (voir `PUT` ci-dessous).
- `POST /api/admin/organizations` -> crée une organisation (hôtel, restaurant **ou Pierre elle-même**, même table, mêmes règles).
  - Corps : `{ "name", "domain", "plan": "heberge|analyse" }` (`plan` défaut `analyse`). Le domaine est **normalisé** (`https://Nouveau.Example.fr/` ⇒ `nouveau.example.fr`).
  - Le créateur **ne reçoit aucun rattachement automatique** : ni compte, ni boîte (l'accès se donne ensuite, explicitement).
  - Réponses : `201` `{ "id", "name", "domain", "plan", "status", "archived_at" }` ; `409` domaine déjà pris ; `422` nom vide, domaine invalide ou formule inconnue.
- `PUT /api/admin/organizations/{org_id}` -> modifie l'identité d'une organisation. Même corps que la création (`name`, `domain`, `plan` requis).
  - **Le nom et la formule restent modifiables** en toutes circonstances. Le **domaine** ne se change que si l'organisation n'a **aucune dépendance** : un **site**, des **boîtes** ou des **mesures historiques** rattachés sont indexés sur le domaine, et le changer les orphelinerait. Une tentative de changement verrouillé est refusée en **409 explicite** nommant les motifs (« cette organisation a un site web rattaché, des boîtes e-mail, … ») ; l'interface l'affiche pour expliquer **pourquoi**. Sans dépendance, le domaine se modifie librement (contrôle des **doublons** : 409 si déjà pris par une autre organisation).
  - Réponses : `200` (organisation à jour) ; `404` introuvable ; `409` domaine déjà pris par une **autre** organisation **ou** domaine verrouillé par des dépendances ; `422` entrée invalide.
- `POST /api/admin/organizations/{org_id}/archive` -> **archive** l'organisation : **réversible**, rien n'est supprimé (comptes, boîtes, droits et historiques conservés). Idempotent. Une organisation archivée reste **lisible** mais **n'accepte ni création ni renvoi d'invitation, ni activation d'un lien déjà émis** (`409`). Le contrôle est **centralisé** (`organizations.ensure_invitable`) et s'applique à **tous** les parcours d'invitation : console Pierre, « Gérer mon hôtel » et assistance. Une invitation **en attente est suspendue** pendant l'archivage — sa **date d'expiration ne change pas** ; après réactivation, elle n'est **utilisable que si elle est encore valide**.
  - **Contrôle transactionnel** : l'état de l'organisation est relu **dans la même transaction** que l'écriture d'invitation (création, rotation ou consommation), sous **verrou de ligne** (`SELECT … FOR UPDATE` sur `organizations`). L'archivage prend ce même verrou : si l'archivage est **validé en premier**, l'opération d'invitation concurrente est **refusée en `409`** et **annulée** — aucun jeton n'est consommé, aucune invitation ni aucun compte n'est écrit ; l'échéance de l'invitation en attente est **préservée**.
  - Réponses : `200` `{ ..., "status": "archived", "archived_at": ISO8601 }` ; `404` introuvable.
- `POST /api/admin/organizations/{org_id}/reactivate` -> **réactive** une organisation archivée (retour à `active`, `archived_at` effacé). Idempotent.
  - Réponses : `200` `{ ..., "status": "active", "archived_at": null }` ; `404` introuvable.
- `POST /api/admin/organizations/{org_id}/invitations` -> **invite l'administrateur** d'une organisation (premier admin). Réutilise le circuit d'invitation (`§7`) : jeton à usage unique, expirant, stocké **haché**. L'invitation porte `org_role = "admin"` : l'activation crée **directement un admin d'hôtel** (droits dérivés du rôle, aucune permission stockée, aucun rattachement de boîte). **Le client choisit son mot de passe** à l'activation, par le lien reçu.
  - Corps : `{ "email", "full_name"? }`.
  - Réponses : `201` `{ "id", "email", "full_name", "org_role": "admin", "permissions": [], "mailbox_ids": [], "state": "pending", "expires_at": ISO8601, "delivery": { "channel", "status", "recipient", "error" } }` — **aucun secret d'activation** n'est renvoyé : le jeton/lien reste **uniquement** dans le canal d'envoi (le lien est visible dans le e-mail), la réponse ne porte que le **statut d'envoi** ; `404` organisation introuvable ; `409` organisation archivée, adresse déjà prise ou invitation déjà en attente ; `422` e-mail invalide.
- `POST /api/admin/impersonate/{org_id}` -> renvoie un nouveau JWT **temporaire** scopé sur `org_id` (`"impersonating": true`, expiration plus courte). La session d'assistance est bornée à cet hôtel et **refusée** sur les routes d'administration globale ci-dessus. **Elle ne donne accès à aucune boîte** : l'admin Pierre ne voit que les boîtes **explicitement rattachées** à son propre login (une liste vide vaut zéro boîte), même privilégié.
- `GET /api/admin/organizations/{org_id}/access` -> état des accès : `{ "organization": {...}, "mailboxes": [{ "id", "address", "display_name" }], "catalog": [{ "key", "label" }], "permission_labels": { "<permission>": "<libellé>" }, "users": [{ "id", "email", "full_name", "role", "org_role", "status", "permissions", "effective_permissions", "mailbox_ids": [int] }] }`.
  - `catalog` et `permission_labels` **proviennent du serveur** (`access.catalog()` / `access.PERMISSION_LABELS`) : l'interface affiche exactement le catalogue de permissions par module (dashboard, lecture/envoi/gestion messagerie, boîtes attribuées, …) sans liste codée en dur.
  - `permissions` = droits **explicites** (stockés) ; `effective_permissions` = droits **effectifs** : ceux d'un **membre** se limitent à ses droits explicites, ceux d'un **administrateur d'hôtel** sont **dérivés de son rôle** (aucun stockage). Les deux sont lisibles côte à côte pour distinguer un droit accordé d'un droit hérité du rôle.
  - **Une liste de boîtes vide vaut zéro boîte accessible** (nouveau sens ; l'ancien « propriétaire voit toutes les boîtes » n'existe plus, voir la migration 003 et `docs/ACCESS_MIGRATION.md`).
- `PUT /api/admin/users/{user_id}/access` -> règle les **permissions par module** **et** les boîtes d'un **membre**. Corps : `{ "permissions": [string], "mailbox_ids": [int] }` (remplacement **transactionnel** et **journalisé** : `permissions_updated`, acteur + cible).
  - Réutilise le **service métier existant** (`repo.set_user_access`, le même que « Gérer mon hôtel ») : le changement prend effet **à la requête suivante**, y compris sur une **session déjà ouverte** (les droits sont relus en base à chaque requête).
  - Réponses : `200` `{ "id", "permissions", "mailbox_ids", "effective_now": true }` ; `404` compte inconnu ; **403** si la cible est un **administrateur d'hôtel** (ses droits **dérivent de son rôle** : il faut d'abord retirer son rôle) ; `422` permission hors catalogue ou adresse **hors de l'organisation** de la cible.
- `POST /api/admin/organizations/{org_id}/users` -> **invite** un compte d'organisation — **le client choisit son mot de passe**. C'est l'**ancien point d'entrée** de la console Pierre, désormais **aligné** sur le circuit d'invitation (`§7`) : un jeton à **usage unique**, expirant et stocké **haché** part par le canal d'envoi, et la réponse ne porte **aucun secret d'activation** (seulement le **statut d'envoi**).
  - Corps : `{ "email", "full_name", "mailbox_ids": [int], "permissions": [string]?, "org_role": "member|admin"? }` — **plus de mot de passe** (c'est le client qui le choisit à l'activation).
  - `org_role: "admin"` **désigne** le premier (ou un suivant) administrateur de l'hôtel ; défaut `member`. Un admin d'hôtel ne reçoit **aucune** permission stockée (droits dérivés du rôle).
  - `permissions` absent ⇒ droits par défaut des membres (`DELEGABLE_PERMISSIONS`) ; une permission hors catalogue ⇒ **422**.
  - Réponses : `201` `{ "id", "email", "full_name", "org_role", "permissions", "mailbox_ids", "state": "pending", "expires_at": ISO8601, "delivery": {...} }` (**aucun jeton ni lien**) ; `409` e-mail déjà utilisé **ou** organisation archivée ; `422` (e-mail/nom invalide, rôle d'hôtel invalide, permission inconnue, ou adresse hors organisation).
- `PUT /api/admin/users/{user_id}/mailboxes` -> remplace les adresses autorisées d'un compte. Corps : `{ "mailbox_ids": [int] }`. **Liste vide = zéro boîte.** Réponses : `200` `{ "id", "mailbox_ids" }`, `404` compte inconnu, `422` adresse hors organisation.
- `PUT /api/admin/users/{user_id}/org-role` -> **désigne ou retire** un administrateur d'hôtel (`org_role`). Corps : `{ "org_role": "admin|member" }`. Réponses : `200` `{ "id", "email", "org_id", "org_role" }`, `404` compte inconnu, `422` rôle invalide, **409** si l'on retire le rôle au **dernier** administrateur de l'hôtel (protection contre la suppression du dernier admin).

### Boîtes mail d'une organisation (console Pierre)

Gestion des boîtes d'une organisation par l'**admin Pierre** : il agit sur **toute** organisation, **crée au-delà du quota** (capacité `platform` : jamais borné) et est le **seul** à régler le quota. Chaque boîte qu'il crée **compte** dans l'usage. Le domaine autorisé est **résolu côté serveur** depuis l'organisation : le formulaire ne fournit que la **partie locale** (jamais un domaine). Toute opération est journalisée (`access_audit` : `mailbox_created`/`mailbox_suspended`/`mailbox_reactivated`/`mailbox_deleted`, acteur + organisation + adresse).

- `GET /api/admin/organizations/{org_id}/mailboxes` -> boîtes, **états** et **usage**.
  - Réponse 200 : `{ "organization": { "id", "name", "domain" }, "mailbox_domain": string, "mailboxes": [{ "id", "org_id", "address", "display_name", "state", "created_at", "provisioned_at", "suspended_at", "last_error" }], "usage": { "used": int, "quota": int|null }, "capacity": "platform" }`.
  - `mailbox_domain` est le domaine **autorisé** (celui de l'organisation) ; l'interface l'affiche comme suffixe fixe `@<domaine>` à côté de la partie locale.
  - `usage.used` compte **toutes** les boîtes de l'organisation (**tous états confondus**) ; `usage.quota` à `null` = **libre-service fermé**. `capacity: "platform"` : la création n'est **pas** bornée.
  - Erreurs : `404` organisation introuvable ; `403` appelant sans droit.
- `POST /api/admin/organizations/{org_id}/mailboxes` -> **crée une boîte** (réservation **atomique** de la place + provisionnement Stalwart).
  - Corps : `{ "local_part": string, "display_name": string? }`. L'adresse est construite côté serveur (`<local_part>@<domaine de l'organisation>`).
  - Réponse `201` : vue d'une boîte (`mailbox_json` ci-dessus, `state` = `active`).
  - **Dépassement Pierre** : la création n'est **jamais** refusée pour quota (capacité `platform`) ; la place reste comptée dans `usage`.
  - **Atomicité** : la place est réservée sous **verrou de ligne** de l'organisation (`SELECT … FOR UPDATE`). Deux créations concurrentes pour la **dernière** place (côté établissement) donnent **une seule** réussite.
  - **Reprise** : si Stalwart échoue ou répond trop tard, la boîte passe à `failed` (place **réservée**, état **explicite** et **reprenable**) et la réponse est **502** ; une relance sur la **même** adresse réutilise la **ligne** existante (pas de doublon, la place n'est **pas** libérée).
  - Erreurs : `404` organisation introuvable ; `409` adresse déjà utilisée **ou** organisation **archivée** ; `422` partie locale invalide ; `502` échec Stalwart (place conservée).
- `POST /api/admin/organizations/{org_id}/mailboxes/{mailbox_id}/suspend` -> **suspend** une boîte. L'**état en base** fait foi : la consultation, l'envoi **et** la réception sont **bloqués immédiatement**, **y compris pour une session déjà ouverte** ; les **accès directs Stalwart** sont coupés (mot de passe révoqué). **Messages, brouillons et rattachements sont conservés** ; la boîte **occupe toujours sa place**. Idempotent (une boîte déjà suspendue est rendue telle quelle).
  - **Suspension vérifiable en deux temps** : la boîte passe d'abord à `suspending` (blocage Pierre **déjà acquis**) le temps de couper Stalwart, puis à `suspended` **seulement** si la coupure est **confirmée**. Un échec ou une réponse non confirmée laisse l'état à `suspending` (**coupure reprenable**) et répond **502** : relancer la **même** route `suspend` rappelle réellement Stalwart **sans** remettre la boîte en service. `suspending` (coupure en attente/en échec) se distingue donc d'une suspension **confirmée** (`suspended`).
  - Réponse `200` : vue de la boîte (`state` = `suspended`). Erreurs : `404` boîte hors de cette organisation ou introuvable ; `403` sans droit (ou **session d'assistance**) ; `409` compte distant **non géré par Pierre** (la boîte **reste bloquée** côté Pierre, le compte tiers n'est **pas** coupé) ; `502` coupure **non confirmée** (état `suspending` conservé).
- `POST /api/admin/organizations/{org_id}/mailboxes/{mailbox_id}/reactivate` -> **réactive** une boîte suspendue (ou `failed`/`provisioning`) avec un **mot de passe neuf**. Idempotent. La réactivation d'une boîte **déjà comptée** reste possible **même si le quota a été abaissé sous l'usage courant**. Les **messages et brouillons conservés** redeviennent accessibles.
  - Réponse `200` : vue de la boîte (`state` = `active`). Erreurs : `404`, `403` (sans droit ou **assistance**), `409` compte distant non géré par Pierre, `502` (échec Stalwart, état conservé pour reprise).
- `POST /api/admin/organizations/{org_id}/mailboxes/{mailbox_id}/delete` -> **supprime définitivement** une boîte.
  - Corps : `{ "confirm": true }` — la suppression est **irréversible**, `confirm` **faux ou absent** ⇒ **422**.
  - L'accès est coupé (compte Stalwart **retiré**) **avant** la destruction de la ligne ; les **rattachements** (`user_mailboxes`) partent **en cascade**. La place n'est **libérée qu'après confirmation de la destruction du compte distant** — ou vérification fiable de son **absence**. Sur un `notDestroyed`, une réponse **expirée** ou une destruction non vérifiable, la **réservation et les rattachements sont conservés** (place non libérée) et la réponse est **502** : l'opération reste **reprenable**.
  - Réponse `200` : `{ "id", "address", "state": "deleted", "message_impact": string }`. `message_impact` est le texte d'impact affiché **avant** confirmation : « La boîte est retirée du serveur de messagerie : ses messages, brouillons et rattachements sont définitivement perdus. … Cette action est irréversible. »
  - Erreurs : `404`, `403` (sans droit ou **assistance**), `409` (compte distant non géré par Pierre : **jamais** détruit), `422` (confirmation absente), `502` (destruction **non confirmée**, place conservée).
- `PUT /api/admin/organizations/{org_id}/mailbox-quota` -> **règle le quota** (nombre maximal de boîtes) — **Pierre seul**.
  - Corps : `{ "quota": int|null }`. `null` **referme le libre-service** (les créations d'établissement sont refusées en `409 reason=self_service_closed`, les boîtes existantes continuent de fonctionner). Abaisser le quota **sous** l'usage courant ne touche **pas** les boîtes existantes (seules les **nouvelles** créations sont bloquées, `reason=quota_reached`).
  - Réponse `200` : `{ "org_id", "mailbox_quota": int|null }`. Erreurs : `403` (pas admin Pierre), `404` organisation introuvable, `422` quota négatif ou non entier.

#### Modèle commun (migrations 006 & 007, états, permissions, erreurs)

- **Migration** `006_organization_mailboxes.sql` (additive, idempotente, rejouable ; `db/init.sql` **non** modifié) : `organizations.mailbox_quota INTEGER` (CHECK `NULL OR >= 0`) ; `mailboxes.state TEXT NOT NULL DEFAULT 'active'` (CHECK `provisioning|active|suspended|failed`), `provisioned_at`, `suspended_at`, `last_error` ; index `idx_mailboxes_org_state (org_id, state)`. Les **boîtes existantes** (provisionnées par l'opérateur ou les fixtures) gardent `state = 'active'` et continuent de fonctionner ; aucun rattachement (`user_mailboxes`) ni identifiant chiffré n'est touché. Le **provisionnement opérateur** reste inchangé et ses boîtes **comptent** dans l'usage.
- **Migration** `007_mailbox_operations.sql` (additive, idempotente, rejouable ; `db/init.sql` **non** modifié) : `mailboxes.stalwart_account_id TEXT` (**preuve de propriété** — identifiant du compte Stalwart créé par Pierre) ; `mailboxes.op_token TEXT NOT NULL DEFAULT ''` (**jeton d'opération** : compare-and-set) ; CHECK d'état **élargi** à `suspending`. Les boîtes existantes gardent `state = 'active'` ; aucune donnée perdue.
- **États** : `provisioning` (place **réservée**, compte Stalwart en cours de création) → `active` (en service) ; `suspending` (blocage Pierre **acquis**, coupure Stalwart **en attente ou en échec** — intermédiaire **reprenable**) ; `suspended` (coupure **confirmée** : messages/brouillons/rattachements **conservés**, consultation, envoi et réception **bloqués**) ; `failed` (échec ou réponse tardive de Stalwart : place **réservée**, état **explicite** et **reprenable**, relance **sans duplication**). **L'usage** = nombre de lignes `mailboxes` de l'organisation, **tous états confondus** : une boîte `suspending`/`suspended` **occupe** une place, une création **en cours** en **réserve** une, une **suppression** en **libère** une (seulement après confirmation de la destruction distante).
- **Concurrence (constats 1 & 2)** : toute opération qui **parle à Stalwart** (création, reprise, suspension, réactivation, suppression) **réclame la boîte** en y posant un **jeton unique** (`op_token`) et n'applique son résultat en base **que si le jeton est toujours le sien** : un **retour tardif** ne peut **jamais** écraser un état plus récent. La **preuve de propriété** (`stalwart_account_id`) est vérifiée **avant toute** modification ou destruction : si l'adresse **existe déjà** dans Stalwart et que Pierre ne peut **pas** prouver qu'il gère ce compte, un **409** est renvoyé **sans toucher** à ses identifiants ni à ses messages. Une **reprise** réutilise la **même** réservation et le **même** identifiant chiffré : le mot de passe enregistré dans Pierre correspond **toujours** à celui posé dans Stalwart.
- **Permissions** (contrôle **côté serveur**, à **chaque** opération, dans le service métier — hérité par le futur MCP) : **admin Pierre** en **session normale** ⇒ capacité `platform` (toute organisation, **jamais** borné, **seul** à régler le quota) ; **admin d'établissement** ⇒ capacité `hotel` (**sa** propre organisation, **bornée** au quota). Une **session d'assistance** (admin Pierre impersonné, borné à un hôtel) est **en lecture seule** sur les boîtes : toute **mutation** (création, suspension, réactivation, suppression) est **refusée en 403**, même si l'organisation affichée correspond et que le quota le permettrait. Un **membre** sans droit est refusé (**403**). Le **créateur** d'une boîte ne reçoit **aucun** rattachement automatique — **créer une boîte ne donne aucun droit de la lire**.
- **Erreurs** : `403` sans droit / hors périmètre / **session d'assistance** sur une mutation ; `404` organisation ou boîte introuvable (ou boîte d'une **autre** organisation sur les routes d'administration) ; `409` quota atteint (`reason=quota_reached`), libre-service fermé (`reason=self_service_closed`), adresse déjà utilisée, organisation **archivée**, ou **adresse existante sur Stalwart non gérée par Pierre** (compte tiers : **rien** n'est modifié) ; `422` partie locale invalide, quota invalide, ou confirmation de suppression absente ; `502` échec Stalwart (état conservé, place non libérée, reprenable).

### Raccordement du super-admin à l'organisation Pierre (commande opérateur)

Le login **déployé** du super-admin est rattaché à l'organisation Pierre (une organisation **ordinaire**) et à **sa** boîte explicite par une commande **séparée**, **rejouable** et **jamais automatique** — aucun provisionnement ne la déclenche :

```
python3 -m fixtures admin   # services/api
```

- **Identifiants vérifiés côté serveur** : `PIERRE_ADMIN_EMAIL` (le login **existant**) et `PIERRE_ADMIN_MAILBOX` (l'adresse de sa boîte) sont **requis** ; `PIERRE_ORG_NAME`/`PIERRE_DOMAIN`/`PIERRE_PLAN` fixent l'organisation Pierre. Un identifiant manquant **arrête** la commande en le nommant.
- **Le compte doit exister** : la commande **rattache** le login déployé, elle n'en crée **aucun** (login introuvable ⇒ arrêt explicite). Elle **préserve l'identité, le mot de passe et le rôle global** (aucun `password_hash`, aucun rôle réécrit).
- **Un rejeu ne défait rien** : l'organisation et la boîte sont réutilisées (`ON CONFLICT DO NOTHING`), le rattachement de boîte est **non destructif** — une boîte retirée depuis Pierre le reste.
- Le **même** login cumule alors deux usages **indépendants** : il **administre les clients** (`/api/admin/*`) **et** **consulte sa boîte Pierre** (jamais une boîte cliente : ses boîtes visibles se limitent à ses **rattachements explicites**). Une session d'assistance, elle, est **refusée** sur `/api/admin/*` (403).

### Rapprochement des boîtes déjà en service (commande opérateur)

La migration `007` laisse `stalwart_account_id` **vide** sur les boîtes créées **avant** elle (boîtes de fixture ou d'opérateur, `state = 'active'`). La **preuve de propriété** manque alors pour ces boîtes : une opération ultérieure qui exige de **prouver** que Pierre gère le compte distant (suspension, réactivation, suppression) les signalerait en **409**. Une commande opérateur **explicite**, **rejouable** et **vérifiable** la rétablit **sans rien détruire** :

```
python3 -m fixtures reconcile [--domain <domaine> | --org-id <id>] [--dry-run]
```

- **Preuve fiable — jamais la seule adresse** : la commande **déchiffre** le secret **déjà enregistré** (`credentials_encrypted`) et l'**essaie** sur Stalwart (`identify_account`, session JMAP + `primaryAccounts`) — le compte est **reconnu comme celui de Pierre** si **ce** secret l'ouvre, et alors seulement `stalwart_account_id` est posé. Une **adresse identique ne suffit pas**.
- **Ambiguïté signalée, service préservé** : un compte **tiers** (le secret prévu ne l'ouvre pas) ou un secret **illisible** (clé absente/erronée) n'est **jamais** rattaché de force — la boîte est **listée « à traiter manuellement »** avec sa raison et **continue de fonctionner** (état et rattachements intacts).
- **Aucun secret réécrit, aucun message touché** : la commande ne change **ni** le mot de passe Stalwart **ni** `credentials_encrypted`, et ne modifie **aucun** message, brouillon ni rattachement. Elle n'**écrit que la preuve**.
- **Rejouable** : un second passage ne retraite plus les boîtes déjà rapprochées (`WHERE stalwart_account_id IS NULL`) et se contente de confirmer. `--dry-run` examine **sans écrire**.
- **Périmètre** : `--domain <domaine>` (ou `--org-id <id>`) borne l'examen à une organisation ; sans option, **toutes** les boîtes sans preuve sont examinées. La logique vit dans le **service métier partagé** (`services/mailboxes.reconcile_mailboxes`), réutilisable par le futur MCP ; le **rejeu** des fixtures `pilot`/`mailboxes` applique **les mêmes garde-fous**.
- **Panne circonscrite** : un échec de **lecture** Stalwart sur une boîte n'interrompt **pas** le lot — la boîte est signalée (« échec : … »), les autres continuent, et un **rejeu** la reprend. Rapport renvoyé : `{ "checked", "reconciled", "ambiguous", "dry_run" }` (aucun secret, aucun identifiant distant).

### Reprise des opérations (état réel, identifiant prévu)

Une opération qui **parle à Stalwart** peut ne pas recevoir sa réponse (timeout, arrêt, réponse perdue) : la base conserve alors un état **explicite** et **reprenable**, jamais un état incohérent.

- **Prise en charge relue après réservation** : une opération **réclame** la boîte par un jeton unique (`op_token`) **puis relit son état** avant d'agir ; l'état lu (et non celui mémorisé avant l'attente du verrou) fait foi. Un **retour tardif** n'écrase **jamais** un état plus récent (compare-and-set strict).
- **Création dont la confirmation s'est perdue** : le compte est **réellement créé** dans Stalwart mais l'API n'a pas reçu la réponse (état `failed`, réponse **502**). À la **relance**, le compte créé est **reconnu par une preuve vérifiable** (le **secret prévu** ouvre le compte → `stalwart_account_id` retrouvé), la **même réservation** et le **même identifiant chiffré** sont **réutilisés** : la boîte redevient `active` **sans intervention SQL manuelle** et **sans rester bloquée en 409**. Si la preuve **manque** (compte introuvable, tiers), l'état explicite est **conservé** et documenté.
- **Suspension confirmée** : la coupure est **confirmée par JMAP** pour l'**ID visé** (champ `permissions` : `disabledPermissions` `authenticate`/`emailSend`/`emailReceive`). Dans `updated`, une entrée à **valeur `null` confirme** la modification (RFC 8620). Réponse **vide, ambiguë ou refusée** ⇒ état **`suspending`** (blocage Pierre **acquis**, coupure **reprenable**) ; la relance rappelle Stalwart **sans remettre la boîte en service**. La **réactivation** restaure les accès prévus **sans écraser** les autres permissions du compte.
- **Suppression** : la **place et les rattachements** ne sont libérés **qu'après** destruction **confirmée** du compte distant (ou **absence vérifiée**). Sinon l'état est conservé (place non libérée) et la réponse est **502** — l'opération reste **reprenable**. Un **compte tiers préexistant n'est jamais détruit** (409).

## 5. Messagerie JMAP Multi-Comptes (Lot 3 — ChatGPT ; permissions & photo de signature — TRAE)
Header ou paramètre obligatoire sur les routes boîte : `?mailbox_id=<id>` ou `?mailbox_id=all` (boîte unifiée).

- **Permissions** (exigées à chaque requête) : `mail.read` pour lire (listes, fils,
  dossiers, libellés, synchro, pièces jointes) ; `mail.send` pour envoyer,
  répondre, transférer et gérer les envois retenus ; `mail.manage` pour muter les
  messages et régler la boîte (réglages, libellés, filtres, répondeur, actions de
  masse). Un droit manquant ⇒ **403**.
- **Périmètre des boîtes** : un compte ne voit que les boîtes **explicitement
  rattachées** (une liste vide vaut **zéro boîte** — plus de « propriétaire »).
  Une boîte non rattachée ⇒ **404**. L'admin Pierre (session normale) et la
  session d'assistance restent bornés par le rôle, pas par les rattachements.
- **Révocation en cours de flux** : un droit `mail.read` retiré ou un compte
  désactivé **interrompt** l'alimentation d'un flux déjà ouvert (`session_revoked`
  relu en base à chaque émission).

- `GET /api/mail/accounts`
  - Réponse 200 : `[{ "id": 1, "address": "contact@hotel-a.fr", "display_name": "Réception", "color_tag": "#18181b", "unread_count": 3, "signature_html": "<p>...</p>", "signature_photo": { "eligible": true, "file_id": "1AbC…", "preview_url": "/api/mail/accounts/1/signature-photo" }, "is_default": true }]`
  - `signature_photo` : réglage **photo de signature** de l'adresse, **ouvert à toutes les organisations** (équipe Pierre **et** hôtels). `eligible` vaut `true` dès que l'identité de service Drive est configurée côté serveur ; sinon `eligible: false`, `file_id: null` et **aucune** `preview_url` — le réglage est alors **absent**. `file_id` est la **référence du fichier Drive** (résolue côté serveur, jamais fournie par le client), `preview_url` l'aperçu servi par l'API (jamais l'URL Drive). `preview_url` n'est présente que si la boîte a une **photo active**.
- `GET /api/mail/folders?mailbox_id=1`
  - Réponse 200 : `[{ "id": "inbox_id", "name": "Boîte de réception", "role": "inbox|snoozed|sent|drafts|trash|junk|custom|starred|all-mail|scheduled", "unread_count": 3, "total_count": 42 }]`
  - « En attente » (`role: "snoozed"`) est un **dossier JMAP réel** (rôle standard `snoozed`) créé au premier usage : un fil mis en attente y est rangé et quitte la Réception. Il est absent tant qu'aucun fil n'a été mis en attente.
  - `retention_days` (entier) est ajouté aux dossiers **purgés** (`trash`, `junk`) : c'est la rétention appliquée par Stalwart (`expungeTrashAfter`, `MAIL_RETENTION_DAYS` = 30 par défaut). **Indicatif** — la purge reste décidée par le serveur.
  - Vues virtuelles (pas de dossier JMAP réel) : `role: "starred"` (Suivis, keyword `$flagged`), `role: "all-mail"` (Tous les messages, tout sauf Corbeille et Indésirables) et `role: "scheduled"` (Programmés, envois retenus — T14). Leur `id` est stable (`"starred"` / `"all-mail"` / `"scheduled"`) et leurs compteurs valent `null`.
  - Ordre de navigation garanti : `inbox`, `snoozed`, `starred`, `sent`, `drafts`, `scheduled`, `all-mail`, `junk`, `trash`, puis les dossiers `custom`. La vue `scheduled` n'apparaît qu'en **mono-boîte** (une remise est propre à un compte Stalwart), jamais en vue unifiée.
- `GET /api/mail/threads?mailbox_id=1&folder_id=inbox_id&q=&page=1&limit=30`
  - `folder_id` accepte un dossier réel, une vue virtuelle (`starred`, `all-mail`) ou, en vue unifiée, `<mailbox_id>:<folder_id>` pour un dossier d'une adresse précise.
  - Réponse 200 : `{ "total": 42, "items": [{ "thread_id": "t1", "mailbox_id": 1, "subject": "Réservation groupe", "snippet": "Bonjour...", "from": { "name": "Marc", "email": "marc@ex.fr" }, "date": "2026-12-07T10:15:00Z", "is_unread": true, "is_starred": false, "is_muted": false, "snoozed_until": null, "expires_at": null, "has_attachments": true, "message_count": 2, "labels": ["Réservations"] }], "unavailable": [] }`
  - `total` compte des **fils** (conversations) ; `message_count` donne le nombre de **messages** du fil. En vue unifiée, `thread_id` est préfixé `"<mailbox_id>:"` et `total` est la somme des fils de chaque adresse disponible.
  - `is_muted` : fil **ignoré** (`$muted`, T15) — une réponse y reste rattachée sans alerter. `snoozed_until` : échéance ISO de la mise en attente (`null` si le fil n'est pas en attente). `expires_at` : purge automatique estimée d'un fil en Corbeille/Indésirables (`null` sinon, T15).
  - `unavailable` : boîtes momentanément injoignables (vue unifiée uniquement), `[{ "mailbox_id": 3, "kind": "unavailable", "reason": "..." }]`. Une sélection mono-boîte en échec renvoie une erreur HTTP au lieu de `unavailable`.

- `GET /api/mail/threads/{thread_id}?mailbox_id=1`
  - Réponse 200 : `{ "thread_id": "t1", "subject": "...", "messages": [{ "id": "m1", "from": {...}, "to": [...], "cc": [...], "reply_to": [...], "date": "...", "html_body": "...", "text_body": "...", "is_unread": false, "expires_at": null, "attachments": [{ "blob_id": "b1", "name": "devis.pdf", "type": "application/pdf", "size": 45120, "cid": null, "inline": false }] }] }`
  - `reply_to` : en-tête `Reply-To` du message résolu côté serveur (`[]` s'il est absent). Le client l'utilise en priorité sur `from` pour adresser une réponse.
  - `cid` + `inline` : une pièce jointe incorporée porte son `cid` (identifiant `Content-ID`) et `inline: true` ; le client résout alors les `src="cid:<cid>"` du corps vers cette pièce (T12). `inline` vaut `false` pour une pièce jointe classique.
  - `expires_at` : échéance de purge estimée pour un message en Corbeille/Indésirables (`null` sinon, T15).
- `POST /api/mail/send`
  - Body (multipart/form-data ou JSON + blob_ids) : `{ "mailbox_id": 1, "to": ["client@ex.fr"], "cc": [], "bcc": [], "subject": "...", "html_body": "...", "in_reply_to": null, "draft_id": null, "client_key": "uuid", "attachment_ids": [], "inline_ids": [], "undo_delay": 5, "send_at": null }`
  - `inline_ids` : sous-ensemble de `attachment_ids` inséré dans le corps (`disposition: inline`, référencé par `cid:` dans le HTML) plutôt qu'en pièce jointe classique (T12).
  - Envoi **retenu côté serveur** (T14) : `undo_delay` (secondes, ∈ `5/10/20/30`) retient la remise le temps d'une annulation au clavier, `send_at` (ISO 8601 **à fuseau explicite**, ex. `2026-12-10T08:00:00Z`) programme la remise. Les deux sont **exclusifs** ; aucun des deux ⇒ envoi immédiat. Délai hors barème, date naïve ou passée ⇒ **422**.
  - Limites de transport : **413** si un fichier dépasse `MAIL_MAX_ATTACHMENT_BYTES` ou si le total dépasse `MAIL_MAX_ATTACHMENTS_BYTES` (défaut 50 Mo). Le message d'erreur nomme la limite (« Le message dépasse 50 Mo… »).
  - `client_key` : clé d'idempotence **stable par intention d'envoi**, fournie par le client (obligatoire pour un envoi ; laisser vide ou invalide → **422**). Le serveur en dérive un `Message-ID` déterministe, trace durable de la soumission : deux envois portant la **même** clé ne produisent qu'**une seule remise** — un rejeu retrouve le message au lieu d'en créer un second.
  - Validation serveur : destinataires (**422** si une adresse est invalide) et identité d'envoi (**422** si aucune `Identity` ne correspond à l'adresse de la boîte — identité absente, et non panne passagère).
  - Réponse 201 : `{ "message_id": "m2", "status": "accepted" }` — accepté par le serveur (remise engagée, dossier Envoyés renseigné).
  - Réponse **201** d'un envoi **retenu** (T14) : `{ "message_id": "m2", "status": "scheduled", "submission_id": "s1", "send_at": "2026-12-10T08:00:00Z", "can_cancel": true, "delay_seconds": 5 }`. La remise est **différée côté serveur** (la copie n'est pas encore partie) ; `delay_seconds` vaut `null` pour une remise programmée. Le client peut annuler jusqu'à l'échéance via `POST /api/mail/scheduled/{submission_id}`.
  - **202** `{ "message_id": "m2", "status": "uncertain", "detail": "L’envoi n’a pas pu être confirmé…" }` : issue **incertaine** (réponse perdue après acceptation, timeout, 5xx). Le message et sa trace sont **conservés**. Un nouvel envoi de la **même** `client_key` est **réconcilié** avant toute soumission (jamais de seconde remise aveugle) : il resoumet le message en attente ou confirme l'acceptation.
- `POST /api/mail/drafts` -> sauvegarde ou met à jour un brouillon (auto-save 10s).
  - Même body que `POST /api/mail/send` (`client_key` accepté mais ignoré pour un brouillon). `draft_id` (facultatif) remplace le brouillon précédent : l'identifiant d'application reste stable, le serveur en crée un nouveau et détruit l'ancien sous verrou (`ifInState`).
  - Réponse 200 : `{ "draft_id": "m1", "status": "saved" }`
  - **409** si une autre sauvegarde a remplacé le brouillon entre-temps (« La boîte a changé pendant l’opération. ») : le client conserve sa copie locale et repasse en « à reprendre ».
- `GET /api/mail/scheduled?mailbox_id=1` — envois **retenus** de la boîte (T14) : remises programmées ou dans leur délai d'annulation. Mono-boîte uniquement.
  - Réponse 200 : `{ "items": [{ "submission_id": "s1", "message_id": "m2", "thread_id": "t1", "subject": "...", "to": [{ "name": "Marc", "email": "marc@ex.fr" }], "send_at": "2026-12-10T08:00:00Z", "can_cancel": true }] }`, trié par `send_at` croissant.
- `POST /api/mail/scheduled/{submission_id}` — agit sur un envoi retenu (T14).
  - Body : `{ "mailbox_id": 1, "action": "cancel|reschedule", "send_at": null }`.
  - `cancel` annule la remise et **replace le message dans Brouillons** (il redevient modifiable) → `{ "message_id": "m2", "status": "canceled" }`. `reschedule` annule puis recrée la remise à `send_at` (fuseau explicite) → réponse `scheduled` ci-dessus.
  - **404** si la soumission est introuvable ; **409** si la remise est déjà partie (`cannotUnsend`) ; **422** si `reschedule` sans date valide.
- `PATCH /api/mail/messages/{message_id}`
  - Body : `{ "mailbox_id": 1, "is_unread": false, "is_starred": true, "move_to_folder_id": null }`
- `POST /api/mail/messages/actions` — commande métier unique de la sélection, des menus et du fil (T08).
  - Body : `{ "action": "read|unread|star|unstar|archive|inbox|trash|restore|spam|unspam|delete|label|unlabel|snooze|unsnooze|mute|unmute|undo", "mailbox_id": 1 | "all", "threads": [{ "mailbox_id": 1, "thread_id": "t1" }], "messages": [{ "mailbox_id": 1, "message_id": "m1" }], "scope": { "folder_id": "inbox_id", "q": "" }, "states": [{ "mailbox_id": 1, "message_id": "m1", "is_unread": true, "is_starred": false, "mailbox_ids": ["inbox_id"] }], "label_id": "l1", "until": "2026-12-10T08:00:00Z" }`
  - `label_id` ne sert qu'à `label`/`unlabel` ; `until` ne sert qu'à `snooze` : **requis** pour cette action, **strictement futur** et **à fuseau explicite** (sinon **422**). Ignoré ailleurs.
  - Cibles : `threads` (sélection / ligne / fil), `messages` (message précis) ou `scope` (dossier + recherche) résolu **côté serveur au moment de la confirmation** (« tous les résultats »).
  - Réponse 200 : `{ "action": "archive", "results": [{ "mailbox_id": 1, "status": "ok|partial|error", "count": 12, "failed": 0, "kind": "unavailable", "reason": "..." }], "undo": [{ "mailbox_id": 1, "message_id": "m1", "is_unread": true, "is_starred": false, "mailbox_ids": ["inbox_id"] }] }`
  - Chaque boîte est traitée séparément : une adresse en échec devient une entrée `results` (`status: "error"`) sans bloquer les autres. `undo` porte l'état antérieur exact de chaque message modifié ; `action: "undo"` avec `states` le rétablit à l'identique.
- `POST /api/mail/attachments` (multipart form-data, champ `file` unique) -> `{ "blob_id": "b1", "name": "...", "size": 1234, "type": "image/png" }`
  - `mailbox_id` (champ de formulaire) cible la boîte ; `inline=true` marque le dépôt comme image incorporée et fait apparaître un `cid` dans la réponse (égal à `blob_id`) : le client insère alors `cid:<cid>` dans le corps (T12).
  - `blob_id` est une **référence signée** scellant compte, nom, type et taille : le client la transmet telle quelle.
  - **413** si le fichier dépasse `MAIL_MAX_ATTACHMENT_BYTES` (défaut 50 Mo) ; **415** hors multipart ; **422** si le champ `file` est absent ou multiple.
- `GET /api/mail/attachments/{blob_id}?mailbox_id=1[&inline=1]` -> flux du fichier (`Content-Disposition: inline` et `Content-Type` réel si `inline=1` pour un format de la liste blanche image/PDF/texte, `attachment` sinon) ; **404** si la référence ne concerne pas la boîte.
- `PATCH /api/mail/accounts/{mailbox_id}/settings`
  - Body : `{ "display_name": "Direction Hôtel A", "signature_html": "<p>Cordialement...</p>", "color_tag": "#0f766e" }`
  - Réglages **propres à l'adresse** : modifier une adresse est **sans effet** sur les autres (la signature de `reservation@` ne touche pas `contact@`). `display_name` non vide, `color_tag` au format `#RRGGBB` (sinon **422**). `signature_html` sert de bloc de signature à la rédaction (T10). Réponse **204**.
  - **La photo de signature ne passe pas par ici** : elle s'**ajoute**, se **remplace** ou se **retire** via `POST`/`DELETE …/signature-photo` (voir ci-dessous). Sous `mail.manage`, boîte **revérifiée** dans le périmètre du login (**404** sinon).
  - Les préférences **personnelles** d'affichage (tri de la liste : `standard` / `unread` / `starred`) ne passent pas par l'API : elles sont conservées **côté client, par utilisateur** (T16).
- `POST /api/mail/accounts/{mailbox_id}/signature-photo` — **ajoute ou remplace** la photo de signature depuis l'ordinateur (multipart `file` uniquement). Sous `mail.manage` **et** accès à cette boîte (**404** sinon).
  - Le navigateur **envoie le fichier** et **ne fournit aucun identifiant Drive** : l'API résout le dossier de destination depuis la **session** (un dossier `org-<id>` par organisation, sous le dossier racine privé du Drive partagé) et la boîte autorisée. Le **format réel** (magic bytes PNG/JPEG, jamais le type MIME annoncé) et la **taille** sont revérifiés.
  - **Une photo active par boîte.** Un remplacement réussi met l'ancien original à la **corbeille** du Drive (jamais de suppression définitive) ; en cas d'**échec du dépôt**, l'ancienne photo **reste active** (rien n'a changé).
  - Réponse 200 : `{ "file_id": "1AbC…", "preview_url": "/api/mail/accounts/1/signature-photo", "name": "signature.png", "size": 2048, "type": "image/png" }`. **415** hors multipart ; **422** si le champ `file` est absent ou multiple, si la photo est vide ou hors PNG/JPEG ; **413** au-delà de la borne ; erreur Drive traduite en réponse HTTP explicite.
- `DELETE /api/mail/accounts/{mailbox_id}/signature-photo` — **retire** la photo active de la boîte. Sous `mail.manage` **et** accès à cette boîte.
  - L'enregistrement (`NULL`) précède la mise à la **corbeille** : la référence est détachée même si Drive est momentanément indisponible, et l'original reste **récupérable** dans la corbeille du Drive. Opération **idempotente** : une boîte sans photo répond **204**.
  - Réponse **204**. **404** si la boîte n'est pas visible dans le périmètre.
- `GET /api/mail/accounts/{mailbox_id}/signature-photo` — **aperçu** de la photo de signature (octets lus par l'identité de service autorisée).
  - Le client charge cet aperçu **avec la session** (jamais en `src` nu : un GET sans en-tête `Authorization` renverrait **401**), puis en fait une URL d'objet locale, libérée à la fermeture ou au changement de boîte. Sert l'aperçu dans les **réglages** et la **rédaction**, sans jamais exposer le dossier Drive.
  - Réponse 200 : flux image (`Content-Type` réel, `Content-Disposition: inline`, `Cache-Control: private, no-store`). **404** si la boîte n'est pas visible dans le périmètre, si la fonctionnalité n'est pas configurée ou si la boîte n'a pas de photo.
- `POST /api/mail/accounts/{mailbox_id}/signature-photo/prepare` — **prépare** la photo comme image **incorporée** (`inline` + `cid`), **une seule fois par rédaction**. Sous `mail.send` (même droit que l'envoi), boîte **revérifiée** dans le périmètre (**404** sinon).
  - Réponse 200 : `{ "blob_id": "b1", "cid": "b1", "name": "signature.png", "size": 2048, "type": "image/png" }`. Le client renvoie `blob_id` dans `attachment_ids` **et** `inline_ids`, et insère `cid:<cid>` dans le corps : le destinataire voit alors la photo **par le message**, sans accès au dossier Drive. **404** si la fonctionnalité n'est pas configurée ou si la boîte n'a pas de photo ; erreur Drive traduite en réponse HTTP explicite (le client propose « Réessayer » ou « Envoyer sans photo »).
  - **Reprise d'un brouillon** : après fermeture ou actualisation, le corps est conservé et la **référence valide déjà préparée** (`blob_id` + `cid`) est **réutilisée** — pas de second dépôt. Une réponse tardive reste associée à sa rédaction et à sa boîte ; si Drive échoue, « Réessayer » relance la préparation, « Envoyer sans photo » retire l'image en **conservant le texte, la signature écrite et les autres pièces jointes**.
  - **Configuration Drive** (aucune valeur en dur, tout par l'environnement ; l'identité de service est un **secret d'exécution**) : `SIGNATURE_PHOTO_DRIVE_FOLDER_ID` (dossier **racine privé** du Drive partagé où sont créés les sous-dossiers d'organisation) et `SIGNATURE_PHOTO_DRIVE_CREDENTIALS` (JSON du compte de service) **ou** `SIGNATURE_PHOTO_DRIVE_CREDENTIALS_FILE` (chemin d'un secret **monté**, prioritaire) ; `SIGNATURE_PHOTO_MAX_BYTES` (borne de taille de l'original). Sans dossier racine **et** identité, la fonctionnalité est **absente** : aucun réglage photo n'est exposé et la messagerie fonctionne normalement.
  - **Mise en service (ordre)** : `docker compose -f docker-compose.yml -f docker-compose.signature-drive.yml` (surcharge **optionnelle** qui transmet les paramètres Drive à l'API et **monte** le compte de service en secret). Ensuite : **1)** sauvegarde de la base ; **2)** application de `services/api/migrations/004_signature_photo.sql` (idempotente) ; **3)** redémarrage de l'API ; **4)** build web.
- `GET /api/mail/labels?mailbox_id=1` — libellés de la boîte (union des adresses, ids préfixés `"<mailbox_id>:"`, en vue unifiée).
  - Réponse 200 : `[{ "id": "l1", "name": "Clients", "parent_id": null, "color": "#568b47", "unread_count": 2, "total_count": 12 }]`
  - Un libellé est une boîte JMAP sans rôle standard ; `parent_id` porte l'imbrication. La **couleur est déduite du nom** (Stalwart n'en persiste aucune) : stable, jamais modifiable.
- `POST /api/mail/labels?mailbox_id=1` — crée un libellé (`mailbox_id` obligatoire, pas de vue unifiée).
  - Body : `{ "name": "Clients", "parent_id": null }`
  - Réponse 201 : objet libellé ci-dessus. Nom obligatoire (espaces retirés) ; **409** si un libellé de même nom existe déjà au même niveau ; **404** si `parent_id` est introuvable ; **422** si le nom est vide.
- `PATCH /api/mail/labels/{label_id}?mailbox_id=1` — renomme ou (dé)imbrique ; réponse 204.
  - Body : `{ "name": "Clients 2026" }` (renommage) et/ou `{ "move": true, "parent_id": "l0" }` (déplacement ; `parent_id: null` replace à la racine).
  - **422** si le nom est vide, ou si le libellé est placé sous lui-même ou un de ses descendants.
- `DELETE /api/mail/labels/{label_id}?mailbox_id=1` — supprime le libellé **et ses sous-libellés** en **préservant les messages**.
  - Réponse 200 : `{ "deleted": 3, "preserved": 5 }` (`deleted` = boîtes supprimées ; `preserved` = messages replacés, dont le libellé était le dernier rattachement, vers la Réception/Archives).
- `POST /api/mail/messages/actions` — actions `label` et `unlabel` :
  - Body : `{ "action": "label", "label_id": "l1", "threads": [{ "mailbox_id": 1, "thread_id": "t1" }] }`
  - Applique/retire le libellé à **tous les messages** du fil. Retirer le dernier rattachement d'un message est refusé (le message reste dans son libellé). Libellé absent d'une boîte ⇒ cette adresse renvoie `kind: "notFound"` dans `results`, les autres aboutissent.
- `POST /api/mail/messages/actions` — actions `snooze`, `unsnooze`, `mute` et `unmute` (T15) :
  - Body : `{ "action": "snooze", "until": "2026-12-10T08:00:00Z", "threads": [{ "mailbox_id": 1, "thread_id": "t1" }] }`
  - `snooze` **met en attente** le fil jusqu'à `until` : le fil quitte la Réception et rejoint le dossier réel « En attente » (`role: "snoozed"`, créé au premier usage). Il en revient **automatiquement** à l'échéance (tâche de fond serveur). L'échéance est reprise dans `snoozed_until` (`GET /mail/threads`).
  - `unsnooze` **réactive** immédiatement : retour en Réception, échéance effacée (utile aussi pour un fil **réveillé par une réponse** arrivée avant l'échéance).
  - `mute` marque le fil **ignoré** (`$muted`) et l'archive : les réponses ultérieures n'apparaissent plus dans la Réception ; `unmute` rétablit l'annonce. `is_muted` est exposé dans `GET /mail/threads`.
  - Les quatre actions suivent le traitement par boîte du contrat §5 : une adresse en échec devient une entrée `results` (`status: "error"`) sans bloquer les autres.
- `GET /api/mail/filters?mailbox_id=1` — règles de classement de la boîte (T17).
  - Réponse 200 : `{ "rules": [ { "id": "r1", "name": "Factures", "enabled": true, "match": "all", "conditions": [ { "field": "subject", "op": "contains", "value": "facture" } ], "actions": [ { "type": "move", "value": "f-archive" } ] } ] }`
  - **Mono-boîte obligatoire** (`mailbox_id` précis, `"all"` refusé en **422**) : une règle appartient à **une** adresse — une règle de `contact@` n'existe pas sur `reservations@`.
  - `field` ∈ `from` · `to` · `cc` · `subject` · `body` · `size_over` · `size_under` ; `op` ∈ `contains` · `is` · `not_contains` · `not_is` (sans objet pour une taille). `match` ∈ `all` · `any` (ET / OU des critères). `action.type` ∈ `move` · `label` · `mark_read` · `star` · `delete` · `forward` (`value` = identifiant de dossier/libellé pour `move`/`label`, adresse pour `forward`, vide sinon).
- `PUT /api/mail/filters?mailbox_id=1` — enregistre **l'ensemble** des règles (tableau vide ⇒ le script est retiré, le classement cesse).
  - Body : `{ "rules": [ ... ] }` (mêmes objets que ci-dessus ; `id` optionnel, attribué si absent).
  - Réponse 200 : `{ "rules": [...] }` — règles **normalisées** (identifiants, opérateurs et valeurs résolus). **422** si un critère ou une action est invalide (champ inconnu, dossier visé introuvable, adresse de transfert invalide, ensemble vide de critères/actions).
  - Persistance **serveur** : les règles vivent dans un **script Sieve unique actif** (Stalwart, RFC 9661) — le classement s'exécute **à l'arrivée, navigateur fermé**. **503** (`sieveUnavailable`) si la boîte n'offre pas la capacité `urn:ietf:params:jmap:sieve`.
- `POST /api/mail/filters/preview?mailbox_id=1` — aperçu **sans aucune écriture**.
  - Body : `{ "rules": [ ... ], "sample": 20 }` (`sample` entre 1 et 100, sinon **422**). Les règles soumises n'ont pas à être enregistrées.
  - Réponse 200 : `{ "messages": [ { "message_id": "m1", "thread_id": "t1", "subject": "...", "from": "alice@example.com", "matched_rule_ids": ["r1"], "actions": [ { "type": "move", "value": "f-archive", "target": "Archive" } ] } ] }` — messages de la Réception (les plus récents d'abord), règles **activées** qu'ils déclenchent.
- `POST /api/mail/filters/apply?mailbox_id=1` — applique les règles **enregistrées** aux messages **déjà reçus** (rétroactif).
  - Body : `{ "limit": 200 }` (entre 1 et 1000 messages examinés, sinon **422**).
  - Réponse 200 : `{ "scanned": 42, "matched": 5, "applied": 4 }` (`scanned` examinés, `matched` correspondants, `applied` effectivement modifiés). Sans règle enregistrée : `{ "scanned": 0, "matched": 0, "applied": 0 }`. `forward` s'applique à l'arrivée uniquement (pas d'équivalent rétroactif).
- `GET /api/mail/filters/blocks?mailbox_id=1` — expéditeurs bloqués de la boîte (T17, tranche C).
  - Réponse 200 : `{ "blocks": [ { "id": "b1", "scope": "address", "value": "spam@example.com" }, { "id": "b2", "scope": "domain", "value": "promo.example.net" } ] }`
  - `scope` ∈ `address` (adresse exacte) · `domain` (domaine entier, valeur **sans `@`**). **Mono-boîte obligatoire** (`mailbox_id` précis, `"all"` refusé en **422**) : un blocage est propre à une adresse.
- `PUT /api/mail/filters/blocks?mailbox_id=1` — enregistre **l'ensemble** des expéditeurs bloqués (tableau vide ⇒ plus aucun blocage).
  - Body : `{ "blocks": [ ... ] }` (mêmes objets ; `id` optionnel, attribué si absent).
  - Réponse 200 : `{ "blocks": [...] }` — liste **normalisée** (adresses abaissées en minuscules, domaines sans `@`). **422** si une valeur est vide, une adresse invalide ou un domaine invalide.
  - Effet **serveur** : un message entrant d'un expéditeur bloqué est **rejeté à l'arrivée** (`discard` Sieve, avant tout classement). Le blocage vit dans le **même script Sieve actif** que les règles : **503** (`sieveUnavailable`) si la boîte n'offre pas `urn:ietf:params:jmap:sieve`. Enregistrer les blocages **préserve** les règles, et inversement.
- `GET /api/mail/vacation?mailbox_id=1` — répondeur d'absence de la boîte (T17, tranche B).
  - Réponse 200 : `{ "vacation": { "is_enabled": false, "from_date": null, "to_date": null, "subject": "", "text_body": "", "html_body": "" } }`
  - **Mono-boîte obligatoire** (`mailbox_id` précis, `"all"` refusé en **422**) : le répondeur est un **singleton propre à une adresse**. **503** (`vacationUnavailable`) si la boîte n'offre pas la capacité `urn:ietf:params:jmap:vacationresponse`.
  - Persistance **serveur** native Stalwart (RFC 9073 `VacationResponse/get|set`) : la réponse part **côté serveur, navigateur fermé**. Les champs nuls sont ramenés à `""` dans la réponse.
- `PUT /api/mail/vacation?mailbox_id=1` — active/désactive le répondeur et fixe bornes et message.
  - Body : `{ "is_enabled": true, "from_date": "2026-12-10T08:00:00Z", "to_date": "2026-12-20T08:00:00Z", "subject": "Absence", "text_body": "Je suis absent…", "html_body": "" }`
  - `is_enabled` **obligatoire**. Quand il est à `true` : `subject` et au moins un corps (`text_body` ou `html_body`) non vides (sinon **422**) ; les bornes `from_date`/`to_date` sont **optionnelles** (sans borne, le répondeur court sans limite) ; **fuseau explicite exigé** sur les dates (sinon **422** « Indique un fuseau horaire explicite… ») et `from_date` doit précéder `to_date` (sinon **422**). Les dates sont normalisées en UTC.
  - Quand `is_enabled` est à `false` : le répondeur est désactivé et bornes et message sont effacés.
  - Réponse 200 : le même objet `{ "vacation": { ... } }` que `GET`, relu après écriture. **Mono-boîte obligatoire** (**422**), **503** `vacationUnavailable`.
  - **Garde-fou anti-boucle** : Stalwart applique la RFC 3834 — aucune réponse automatique n'est envoyée à un message déjà marqué `Auto-Submitted: auto-replied` (aucune protection applicative requise).
- `GET /api/mail/sync/state?mailbox_id=1` — états JMAP courants de la boîte (T18).
  - Réponse 200 : `{ "states": { "Mailbox": "mb1", "Email": "e1", "Thread": "t1", "EmailSubmission": "s1" } }`
  - **Mono-boîte obligatoire** (`mailbox_id` précis, `"all"` refusé en **422**) : une synchronisation est propre à **une** adresse (un compte Stalwart). Ce sont les **états de départ** du rattrapage ; le client les mémorise **localement, par utilisateur et par adresse**.
- `POST /api/mail/sync/changes?mailbox_id=1` — rattrapage depuis les états connus du client (T18).
  - Body : `{ "states": { "Mailbox": "mb1", "Email": "e1", "Thread": "t1", "EmailSubmission": "s1" } }`
  - Réponse 200 : `{ "states": { "Mailbox": "mb2", "Email": "e2", "Thread": "t2", "EmailSubmission": "s2" }, "changed": { "Mailbox": false, "Email": true, "Thread": false, "EmailSubmission": false }, "resync": [] }`
  - `states` = **nouveaux** états à mémoriser ; `changed` = types ayant bougé depuis l'état fourni ; `resync` = types dont l'état est **trop ancien** (`cannotCalculateChanges` ⇒ le client recharge la vue entière). Un type **absent** du body est simplement **amorcé** (nouvel état, `changed: false`) : le premier appel n'entraîne aucun rafraîchissement.
  - **Mono-boîte obligatoire** (422 sur `"all"`).
- `GET /api/mail/sync/events?mailbox_id=1` — flux **SSE** des changements de la boîte (T18) : push natif Stalwart (`eventSourceUrl`, RFC 8620 §7.3) relayé par l'API.
  - Réponse `text/event-stream` : une trame `data: { "changed": { "Email": "e2", ... } }` par événement d'état (types suivis **uniquement**), plus des commentaires `: ping` de maintien. Le client s'y abonne en **`fetch`** (le jeton voyage dans l'en-tête `Authorization`, qu'`EventSource` ne permet pas de poser).
  - **503** (`pushUnavailable`) si la boîte n'annonce pas d'`eventSourceUrl` ; toute coupure du flux est traitée côté client comme un **repli vers le sondage**. **Mono-boîte obligatoire** (422 sur `"all"`).

## 6. Dashboard hôtelier V1 (mission temporaire — TRAE)

Le Dashboard est une brique **sœur** de la messagerie : routes de premier niveau,
modules et données propres, **aucune dépendance** à `MailProvider`, `/api/mail`
ou Stalwart. Il lit deux sources : les **visites humaines** mesurées sur le site
de l'hôtel (table `site_events`) et le trafic **des services IA** déjà collecté
(table `bot_hits`).

### Périmètre des hôtels (identique à §2)
- Rôle `client` : borné à l'organisation de son JWT (`domain` interdit → **403**).
- Rôle `admin` **hors impersonation** : doit choisir un hôtel (`?domain=`), sinon **400**.
- Rôle `admin` **en impersonation** : borné à l'organisation impersonnée.

### Périodes
Quatre valeurs acceptées (toute autre → **422**), bornes calculées **côté serveur**
dans le fuseau de l'hôtel (`DEFAULT_TIMEZONE`, défaut `Europe/Paris`) :
- `7d` — **sept derniers jours complets** (défaut) ;
- `1m` — un mois glissant, de date à date ;
- `3m` — trois mois glissants, de date à date ;
- `today` — « **Aujourd'hui · en direct** » : la **journée en cours**, de 0 h à
  **maintenant**. Seule fenêtre **non terminée**, **granularité horaire**
  (`granularity: "hour"`, `live: true`), rafraîchie en continu par le client.

Les trois périodes **historiques** se terminent **aujourd'hui à minuit** (la
journée en cours, incomplète, n'est pas comptée) et sont de **granularité
journalière** (`granularity: "day"`, `live: false`). `coverage` vaut `full`,
`partial` (la mesure a commencé après le début de la période) ou `none` (aucune
mesure reçue : *source à connecter*). `compare` n'est `true` que si la fenêtre
**précédente de même durée** est entièrement couverte ; il est **toujours
`false`** pour `today` (une journée partielle ne se compare pas honnêtement à la
veille complète). Sinon `previous_sessions`/`delta` sont absents.

### `GET /api/dashboard/summary?period=7d|1m|3m|today[&domain=<slug>]`
Réponse 200 :

```json
{
  "scope": { "role": "client", "org_id": 1, "hotel": "Hôtel A",
             "domain": "hotel-a.localhost", "impersonating": false },
  "period": { "key": "7d", "label": "7 derniers jours",
              "start": "2026-12-03T00:00:00Z", "end": "2026-12-10T00:00:00Z",
              "previous_start": "2026-11-26T00:00:00Z", "previous_end": "2026-12-03T00:00:00Z",
              "days": 7, "timezone": "Europe/Paris",
              "granularity": "day", "live": false,
              "coverage": "full|partial|none", "compare": true },
  "cards": {
    "visits":  { "status": "ok", "sessions": 3,
                 "top_pages": [ { "path": "/chambres", "sessions": 2 } ],
                 "previous_sessions": 1, "delta": 2,
                 "series": { "unit": "visites", "granularity": "day",
                             "totals": { "visits": 3, "action_visits": 2 },
                             "points": [
                               { "day": "2026-12-03", "covered": true,  "visits": 2, "action_visits": 1 },
                               { "day": "2026-12-04", "covered": true,  "visits": 1, "action_visits": 1 },
                               { "day": "2026-12-05", "covered": false, "visits": null, "action_visits": null } ] } },
    "actions": { "status": "ok", "action_sessions": 2, "share": 0.6667,
                 "sessions": 3,
                 "lines": [ { "action": "call", "label": "Appeler",
                              "measure": "clic sur le lien téléphonique", "sessions": 1 },
                            { "action": "book", "label": "Réserver",
                              "measure": "clic vers le moteur de réservation", "sessions": 1 },
                            { "action": "form", "label": "Formulaire envoyé",
                              "measure": "envoi confirmé par le serveur du formulaire", "sessions": 1 } ],
                 "overlap_note": "Une même visite peut cumuler plusieurs actions…" },
    "sources": { "status": "ok", "total_sessions": 3,
                 "channels": [ { "channel": "ai", "label": "Visites issues d'une IA",
                                 "sessions": 1, "share": 0.3333,
                                 "action_sessions": 1, "paid_sessions": 0,
                                 "actions_by_type": { "book": 1, "call": 0 } },
                               { "channel": "search_engines", "label": "Moteurs de recherche",
                                 "sessions": 2, "share": 0.6667,
                                 "action_sessions": 1, "paid_sessions": 0 } ] },
    "ai":      { "status": "ok",
                 "services": [ { "name": "OpenAI", "category": "search",
                                 "category_label": "recherche", "requests": 20 } ],
                 "top_content": [ { "path": "/tarifs", "requests": 10, "ok": 8,
                                    "services": ["OpenAI"] } ],
                 "category_labels": { "search": "recherche", "user": "accès utilisateur",
                                      "training": "entraînement" } }
  },
  "generated_at": "2026-12-10T08:00:00Z"
}
```

- Chaque carte porte son propre `status` (`ok` | `unavailable`) : **la panne d'une
  source n'invalide pas les autres cartes** (`_card`, côté serveur), **dans les
  deux sens** — une lecture audience en échec laisse la carte IA disponible, et
  réciproquement. La **couverture** (première mesure reçue) est lue séparément :
  si elle échoue, `coverage` retombe à `none` **sans** faire tomber les cartes.
- **Visites (A)** : `sessions` = `session_id` **distincts** ; `top_pages` = top 3
  des pages **après l'accueil**, classées par nombre de sessions distinctes.
- **Série (A, champ `series`)** : `granularity` suit la période — un **point par
  jour** sur les périodes historiques (`points[].day` au format `AAAA-MM-JJ`) ou
  un **point par heure** sur `today` (`points[].hour` au format `HH:00` et
  `points[].slot` en ISO), dans le fuseau de l'hôtel ; deux séries `visits` et
  `action_visits`. Les sessions sont **dédupliquées par point** ; les totaux de la
  période sont fournis **séparément** dans `totals` (une session à cheval sur deux
  points compte une fois par point, une seule fois au total — la somme des points
  n'est donc pas le total). Un point **antérieur à la première mesure observée**
  porte `covered: false` et des valeurs `null` (non couvert) ; un point **couvert
  sans activité** porte `0`. `unit` vaut « visites ». **Mode direct** : sur
  `today`, la série s'**allonge** au fil de la journée (un point de 0 h à l'heure
  courante, borne courante incluse). Champ **rétro-compatible** : ajouté à la
  carte sans modifier les champs existants ; la série suit la panne de la source
  audience (carte `visits` → `unavailable`), la carte IA restant indépendante.
- **Actions (B)** : `action_sessions` = sessions ayant au moins **une** action ;
  `share` = part de ces sessions dans les visites. Les `lines` comptent chaque
  action en sessions distinctes. **Chevauchement assumé** : une session qui
  appelle *et* réserve compte une fois dans le total et une fois dans **chaque**
  ligne (le total ≤ somme des lignes). Les libellés décrivent le signal
  réellement observé : pour le pilote, « Appeler » et « Réserver » **s'arrêtent
  au clic**.
- **Provenance (C)** : une **seule** source par session, décidée à son entrée par
  priorité — **marquage de campagne reconnu**, puis **référent externe reconnu**,
  puis « Accès direct ou origine inconnue ». Le total des canaux est **toujours
  égal** au total des visites. `paid_sessions` conserve le détail payant de
  Google Hotels / campagnes lorsqu'un marquage le fournit.
  - **Visites issues d'une IA** (`channel: "ai"`) : provenance reconnue sur une
    **liste explicite** d'assistants (ChatGPT, Claude, Perplexity) — valeurs
    `utm_source` (`chatgpt.com`, `claude.ai`, `perplexity.ai`…) **ou** hôtes
    référents. La comparaison porte sur le **véritable nom d'hôte** (jamais une
    sous-chaîne de l'URL) : `chatgpt.com.exemple.fr` n'est **pas** reconnu comme
    IA. Évaluée **après** les campagnes déjà reconnues, elle **ne change pas**
    leur priorité. La ligne provient **uniquement** des **événements d'audience**
    (`site_events`) : elle **ne lit pas** `bot_hits` et **ne déduit rien** du
    User-Agent ; la carte « Services IA » (D) garde son circuit.
  - La ligne `ai` porte en plus un champ **rétro-compatible**
    `actions_by_type` (`{ "book", "call" }`) : le nombre de **sessions** de ce
    canal ayant cliqué vers le **moteur de réservation** (`book`) ou le
    **téléphone** (`call`). Chaque session compte **une fois par type** (deux
    clics « Réserver » = une visite) et **une fois** dans `action_sessions` si
    elle a réservé **et/ou** appelé. Le référent est lu sous le nom **`referer`**
    (colonne renvoyée par PostgreSQL), harmonisé avec le classificateur.
- **Services IA (D)** : `services` = services observés (nom, catégorie, requêtes) ;
  `top_content` = top 3 des contenus servis avec **réponse réussie** (HTTP < 400),
  ressources techniques écartées. `category` distingue `search` (recherche),
  `user` (accès utilisateur) et `training` (entraînement) quand la signature
  disponible le permet.

### `POST /api/dashboard/collect` — collecte publique
Appelée par le **module de mesure** embarqué dans le site de l'hôtel. Le
rattachement site → hôtel est fait **côté serveur** (clé publique → organisation) ;
le client ne fournit **jamais** de `domain`.

- Body : `{ "events": [ { "site_key": "site-hotel-a-localhost", "session_id": "…",
  "event_type": "pageview|action", "action": "form|call|book|null",
  "path": "/", "referer": "", "utm_source": "", "utm_medium": "",
  "utm_campaign": "", "event_key": "…", "occurred_at": "ISO 8601" } ] }`
- Réponse **202** : `{ "accepted": 6, "received": 6 }` (`accepted` = lignes
  réellement insérées ; une **réémission** de même `event_key` est ignorée).
- **CORS** : le module s'exécute sur le domaine de l'hôtel (origine différente de
  l'API). `OPTIONS /api/dashboard/collect` (→ **204**) et la réponse **202**
  portent `Access-Control-Allow-Origin: *` (route publique, sans identifiants).
- Codes : **404** clé de site inconnue ; **413** lot > `DASHBOARD_MAX_BATCH` (50) ;
  **429** débit > `DASHBOARD_RATE_PER_MINUTE` (600/min, sur l'horodatage
  **serveur**) ; **422** action sans nature, lot mélangeant **plusieurs clés de
  site** (tentative d'attribution à un autre hôtel), ou corps invalide ;
  **403** origine (`Origin`, à défaut `Referer`) étrangère au domaine du site de
  la clé.
- **Rattachement serveur, même pour un événement isolé** : chaque événement est
  attribué à l'hôtel de **son** `site_key` (table `sites`), et à lui seul. Une
  page **du domaine du site** qui présente la clé de B alimente donc B, jamais A.
  Depuis l'**origine d'un autre hôtel** (ex. A), un lot — **même réduit à un seul
  événement** — portant la clé de B est **refusé (403) avant toute écriture** :
  il n'alimente ni A, ni B. Sans origine exploitable (appel hors navigateur), le
  rattachement reste fait par la clé. Le client ne fournit jamais de `domain`.
- **Déduplication** : contrainte `UNIQUE (domain, event_key)` ; `event_key`
  fourni par le site, sinon dérivé. **Contenu des formulaires jamais transmis** :
  seul l'événement `action=form` est envoyé, **après confirmation du serveur** du
  formulaire.

### Brancher un site hôtel (module de mesure)
Le module réutilisable est `caddy/sites/hotel-a/pierre-measure.js`. Pour un
nouvel hôtel : copier le fichier à la racine du site, puis ajouter en fin de
`body` une balise `<script src="/pierre-measure.js" data-site-key="site-<domaine-en-slug>"
data-endpoint="<api>/api/dashboard/collect" defer>`. La clé est **dérivée du
domaine** côté serveur (`hotel-a.localhost` → `site-hotel-a-localhost`) : elle
reste valable d'une installation à l'autre. L'amorçage (`002_…sql`) est
idempotent et **sans collision** : deux domaines distincts produisant le même
slug (`hotel.a.localhost`, `hotel-a.localhost`) reçoivent des clés **suffixées**
(`-2`, `-3`, …), et une base **déjà migrée** n'est jamais réécrite — les clés et
les données existantes sont préservées. Le module respecte « Do Not
Track » et l'opposition du visiteur (arrêt **immédiat** des envois dès
l'opposition), envoie en arrière-plan (`sendBeacon`) et n'enregistre jamais le
contenu des formulaires.

### Liens à marquer (provenance)
- **Fiche Google et cartes** : liens sortants avec `utm_medium=gmb` (ou
  `utm_source=google_business`) ; une arrivée Google **générique** reste
  « Moteurs de recherche » (un simple référent Google ne suffit pas à
  identifier la fiche).
- **Campagnes payantes** : `utm_medium=cpc` (ou `ppc`, `paid`, `ads`,
  `display`…) ; une publicité Instagram identifiée va dans **Publicités**.
  Google Hotels conserve le détail gratuit/payant via `utm_medium=hotels` (payant)
  ou `gmb` (gratuit).
- **QR codes / supports physiques** : `utm_medium=qr` (ou `utm_source=qr`).
- **Réseaux sociaux** : `utm_medium=social` ou `utm_source=instagram|facebook|tiktok|linkedin`.

## 7. Invitations (Comptes et permissions hôtel — TRAE)
Une invitation réserve un accès : **elle est liée à un destinataire, un hôtel et un
jeu de droits**. Le jeton est à **usage unique**, **expirant** (`INVITE_TTL_HOURS`,
défaut 72 h) et stocké **haché** (`sha256`) — la base ne permet pas de reconstruire
un lien. Ces deux routes sont **publiques** (aucune session).

- `GET /api/invitations/{token}` — ouverture du lien (remplit le formulaire).
  - Réponse 200 : `{ "email": "...", "full_name": "...", "organization": { "id": 1, "name": "Hôtel A" }, "permissions": ["..."], "expires_at": "...", "kind": "staff|external", "login": "..." }`. `login` est le **login de connexion** du futur compte : pour un **salarié**, c'est son login professionnel (`prenom.nom@domaine-de-l-hôtel`) **distinct** de l'adresse qui a reçu le mail ; pour un **externe**, destination et login coïncident. Le parcours d'activation reste **unique** (même jeton à usage unique, haché, expirant).
  - Erreurs : **404** jeton inconnu ou vide ; **410** invitation déjà utilisée, révoquée ou expirée (levée explicite).
- `POST /api/invitations/{token}/accept` — activation : consomme le jeton **et**
  crée le compte avec ses droits **dans une seule transaction**
  (`PgRepo.accept_invitation`). La première validation choisit le mot de passe.
  - Corps : `{ "password": "string", "full_name": "string"? }`.
  - Le périmètre de l'**invitant** est **revérifié** juste avant l'activation : si
    son droit d'administrer l'hôtel a disparu (compte désactivé, rôle retiré), ⇒ **403**.
  - Réponse 201 : `{ "access_token", "token_type", "user": { ...objet « user » §1... } }` (connexion immédiate).
  - Erreurs : **404** jeton inconnu ; **410** jeton non valable ; **409** l'adresse a
    déjà un compte (ou jeton consommé par une validation concurrente), ou
    l'**organisation a été archivée** pendant l'activation (la consommation est
    **annulée** : aucun compte créé, le lien reste non consommé) ; **422** mot
    de passe invalide.
  - Une invitation peut porter `org_role = "admin"` (invitation du **premier admin** d'une organisation, voir §4) : l'activation crée alors un **admin d'hôtel** (droits dérivés du rôle, **aucune** permission stockée) ; défaut `member`.
  - Une invitation **externe** (`kind = "external"`) porte une **durée d'accès** (jours et/ou mois **calendaires**, **bornée** à 2 ans, voir §8) : l'échéance (`access_expires_at`) est calculée **au moment de l'activation** et posée sur le compte. À l'échéance, la connexion et les requêtes des sessions **déjà ouvertes** sont refusées ; boîtes et historique sont **conservés**. Côté **client**, l'échéance ferme en plus la **session ouverte localement** (voir §1), même hors connexion.

## 8. Gérer mon hôtel (Comptes et permissions hôtel — TRAE)
Routes de gestion d'**un seul** hôtel. Permission : `hotel.manage` (admin d'hôtel,
admin Pierre ou session d'assistance bornée). L'admin Pierre **choisit** l'hôtel
via `?org_id=<id>` (sinon **400**) ; un admin d'hôtel est borné à **son** hôtel
(un `org_id` fourni qui ne correspond pas ⇒ **403**). Une **session
d'assistance** reste **en lecture seule** sur les **boîtes** : les mutations
(§ « Boîtes mail de l'hôtel ») répondent **403** (jamais un droit d'écriture
hérité du rôle porté par le jeton).

- `GET /api/hotel[?org_id=<id>]` — vue d'ensemble.
  - Réponse 200 : `{ "organization": { "id", "name", "domain" }, "actor": { "id", "email", "org_role", "permissions", "platform_admin", "impersonating" }, "mailboxes": [{ "id", "address", "display_name" }], "members": [{ "id", "email", "full_name", "org_role", "status", "permissions", "mailbox_ids", "access_expires_at" }], "invitations": [{ ...ci-dessous... }], "catalog": [{ "key", "label" }], "audit": [...] }`.
  - `members[].access_expires_at` : échéance d'accès d'un **collaborateur externe** (`null` = sans terme) ; l'interface affiche « Accès jusqu'au … » et garde la révocation anticipée.
  - Une liste `mailbox_ids` vide chez un membre = **zéro boîte** (message d'interface « Aucune boîte attribuée »).

### Invitations au Workspace : salarié de l'hôtel ou collaborateur externe
Une invitation de « Gérer mon hôtel » distingue **deux profils**, avec **un seul
parcours d'activation** par e-mail (§7). Le champ `kind` est **obligatoire** et
vaut `staff` (**salarié de l'hôtel**) ou `external` (**collaborateur externe**) ;
toute autre valeur **ou son absence** ⇒ **422** (aucune invitation créée, aucun
mail envoyé). Les invitations **historiques** déjà émises restent valides et le
parcours du **premier admin** en `/admin` (§4) n'emprunte **pas** cette route :
il conserve son comportement inchangé.

- `POST /api/hotel/invitations[?org_id=<id>]` — crée une invitation et tente de l'envoyer (statut 201).
  - Corps : `{ "kind": "staff|external", "email", "first_name"?, "last_name"?, "login_local_part"?, "full_name"?, "permissions": [string], "mailbox_ids": [int], "duration_days"?, "duration_months"?, "create_mailbox"? }`.
  - **Salarié de l'hôtel** (`kind = "staff"`) : `first_name`/`last_name` **exigés** ; `email` est son **adresse personnelle** (seule destination du mail) ; le compte se connecte avec son **login professionnel** au domaine de l'hôtel. Le **login** est `login_local_part@domaine-de-l-hôtel` ; le **domaine est résolu côté serveur** (`login_local_part` par défaut dérivé du nom : accents et noms composés normalisés, `Léa Le Gall` → `lea.le-gall`). En cas d'**homonyme**, la partie avant le `@` est suffixée automatiquement ; un `login_local_part` **explicitement** fourni et déjà pris ⇒ **409** avec une variante libre proposée.
  - **Collaborateur externe** (`kind = "external"`) : `email` sert **à la fois** de destination et de login ; **aucune boîte n'est créée**. `duration_days` et/ou `duration_months` doivent être **positifs** (au moins l'un des deux) **et bornés** : jours et mois calendaires sont validés **ensemble** contre une limite de **2 ans** (`MAX_ACCESS_DURATION_DAYS = 730`, un mois compté **30 jours**, `add_months` bornant au dernier jour du mois cible). Hors borne ⇒ **422** (aucune invitation, aucun mail). La durée **commence à l'activation** (voir §7).
  - Boîte de l'hôtel (`kind = "staff"` **et** `create_mailbox`) : réutilise le **provisionnement Stalwart** et le **quota** de l'hôtel (mêmes erreurs que § « Boîtes mail de l'hôtel »). La boîte est créée **avant** l'envoi ; un **quota plein** (**409**) ou un **échec Stalwart** (**502**) refuse **toute** l'opération (aucune invitation, aucun e-mail). Une boîte **existante** se rattache simplement via `mailbox_ids`.
  - Un admin d'hôtel ne délègue que des droits qu'il **possède** (`403` sinon) et des boîtes de **son** hôtel (`422` sinon).
  - Réponse 201 : `{ "id", "kind", "email", "login", "delivery_email", "full_name", "permissions", "mailbox_ids", "duration_days", "duration_months", "state": "pending", "expires_at", "created_at", "delivery_status", "delivery_error", "invited_by", "delivery": { "channel": "outbox|smtp", "status": "captured|sent|failed", "recipient", "error" } }`.
    - `email` = **login du compte** ; `delivery_email` = adresse qui **reçoit** le mail (l'adresse personnelle d'un salarié ; repli sur le login pour un externe). `duration_days`/`duration_months` portent la durée d'accès d'un externe.
    - La réponse ne porte **aucun lien ni jeton** (aligné sur la console Pierre, §4) : seul l'**état de l'invitation** et son **statut d'envoi** sont rendus.
    - Le destinataire reçoit le lien d'activation par le **canal d'envoi configuré** (message de la boîte d'envoi en mode `outbox`, e-mail en `smtp`) ; pour un **salarié**, le mail part vers son **adresse personnelle** et rappelle son **login professionnel**.
    - `delivery` rapporte honnêtement l'état d'envoi ; un **échec** (`failed`) **n'annule pas** l'invitation (elle reste en attente et peut être relancée).
    - L'envoi en mode `smtp` est **détaché de la boucle d'événements** de l'API (exécuté en **pool de threads**) avec un **délai d'attente borné** (`SMTP_TIMEOUT_SECONDS`, défaut **15 s**, plancher **1 s**) : une **autre requête API** reste servie pendant l'envoi. La **relance** ci-dessous émet un **nouveau lien**, **invalide l'ancien** et ne crée **aucun doublon** ; le lien d'activation reste **dans le mail**.
  - Erreurs : **409** login déjà porté par un compte Pierre (message distinct selon qu'il est déjà rattaché à cet hôtel ou à un autre), une invitation est **déjà en attente** pour cette adresse, login de salarié explicitement pris (variante proposée), ou l'**hôtel a été archivé** (annulation : rien n'est écrit) ; **422** `kind` absent ou inconnu, adresse invalide, prénom/nom manquant, durée d'externe non positive **ou hors borne (2 ans)**, ou boîte hors hôtel ; **403** droit non délégable.
- `POST /api/hotel/invitations/preview[?org_id=<id>]` — **aperçu avant envoi**, **sans rien écrire**.
  - Corps : `{ "kind": "staff|external", "email", "first_name"?, "last_name"?, "login_local_part"? }`.
  - Réponse 200 : `{ "kind", "recipient", "login", "login_local_part", "adjusted" }`. `recipient` = adresse qui recevra le mail ; `login` = login de connexion ; `adjusted` = login ajusté côté serveur pour éviter un doublon. Pour un externe, `recipient` et `login` coïncident.
- `POST /api/hotel/invitations/{id}/resend[?org_id=<id>]` — relance : nouvel envoi, **nouveau jeton** (l'invitation en cours est conservée). Repart vers la **bonne adresse** (personnelle pour un salarié, le login pour un externe) **sans créer de doublon**. Réponses identiques à la création (**aucun lien ni jeton** ; l'ancien jeton est invalidé par la rotation). **404** invitation inconnue ; **409** invitation non ré-envoyable (déjà utilisée, révoquée, expirée) **ou hôtel archivé** (rotation annulée, l'ancien lien reste tel quel).
- `POST /api/hotel/invitations/{id}/revoke[?org_id=<id>]` — révoque une invitation en attente. Réponse 200 : `{ "id", "state": "revoked" }`. **404** si introuvable, déjà utilisée ou déjà révoquée.
- `PUT /api/hotel/members/{user_id}/access[?org_id=<id>]` — règle les droits et les boîtes d'un membre (**remplacement complet**).
  - Corps : `{ "permissions": [string], "mailbox_ids": [int] }`. Le changement est **écrit en base** et prend effet à la requête suivante du membre.
  - Réponse 200 : objet membre + `"effective_now": true`.
  - Erreurs : **404** collaborateur introuvable dans l'hôtel ; **409** auto-modification refusée ; **403** cible administrateur d'hôtel (ses droits relèvent de l'admin Pierre), ou droit non délégable ; **422** boîte hors hôtel.
- `POST /api/hotel/members/{user_id}/disable[?org_id=<id>]` — **révoque l'accès** : sessions invalidées (incrément de `session_epoch`), compte, boîtes et historiques **conservés**. Réponse 200 : `{ "id", "status": "disabled", "session_revoked": true }`. **409** auto-révocation ; **403** si la cible est un admin d'hôtel.
- `POST /api/hotel/members/{user_id}/enable[?org_id=<id>]` — réactive un accès. Réponse 200 : `{ "id", "status": "active" }`.

### Boîtes mail de l'hôtel

L'**admin d'établissement** gère les boîtes de **sa** propre organisation, sur **son** domaine ; la **création est bornée au quota** (`409` si atteint ou **libre-service fermé**). Le domaine autorisé est **résolu côté serveur** : le formulaire ne fournit que la **partie locale**. Mêmes **états**, **usage**, **contrôle serveur**, **concurrence** et **journalisation** que la console Pierre (voir §4) ; la seule différence est la **capacité** : `capacity: "hotel"` (bornée), contre `"platform"` pour Pierre (jamais borné). Une **session d'assistance** ne peut **que consulter** ces boîtes : toute mutation ci-dessous répond **403**.

- `GET /api/hotel/mailboxes[?org_id=<id>]` — boîtes, **états** et **usage**. Réponse 200 : même objet que §4 (`organization`, `mailbox_domain`, `mailboxes`, `usage: { used, quota }`), avec `capacity: "hotel"`. `usage.quota` à `null` = **libre-service fermé** (l'interface affiche « libre-service fermé » au lieu de « n sur quota »).
  - Erreurs : `400` (admin Pierre sans `org_id`), `403` (admin d'hôtel visant un autre hôtel).
- `POST /api/hotel/mailboxes[?org_id=<id>]` — **crée une boîte** sur le domaine de l'hôtel (réservation **atomique** + provisionnement Stalwart).
  - Corps : `{ "local_part": string, "display_name": string? }`. Réponse `201` : vue de la boîte (`state` = `active`).
  - **Refus au quota** : `409` — motif `quota_reached` (quota atteint) ou `self_service_closed` (quota **non réglé**). Deux créations concurrentes pour la **dernière** place ⇒ **une seule** réussite.
  - Erreurs : `409` adresse déjà utilisée, organisation archivée, **ou adresse existante sur Stalwart non gérée par Pierre** (compte tiers : rien n'est modifié) ; `403` **session d'assistance** ; `422` partie locale invalide ; `502` échec Stalwart (place conservée, états `failed`/`provisioning` **reprenables**).
- `POST /api/hotel/mailboxes/{mailbox_id}/suspend[?org_id=<id>]` — **suspend** une boîte de l'hôtel : données **conservées**, consultation/envoi/réception **bloqués** (état en base, y compris **session déjà ouverte**). Suspension **en deux temps** comme §4 : `suspending` (blocage acquis, coupure Stalwart en attente) puis `suspended` (coupure **confirmée**) ; échec ⇒ **502** avec état `suspending` **reprenable** (relancer `suspend`, sans repasser la boîte en service). Réponse `200` : vue de la boîte (`state` = `suspended`). Erreurs : `404` boîte hors hôtel ou introuvable ; `403` sans droit ou **assistance** ; `409` compte distant non géré par Pierre ; `502` coupure non confirmée.
- `POST /api/hotel/mailboxes/{mailbox_id}/reactivate[?org_id=<id>]` — **réactive** (mot de passe neuf). La réactivation d'une boîte **déjà comptée** reste possible **même quota abaissé sous l'usage** ; messages et brouillons conservés retrouvés. Réponse `200` : vue de la boîte (`state` = `active`). Erreurs : `404`, `403` (sans droit ou **assistance**), `409`, `502`.
- `POST /api/hotel/mailboxes/{mailbox_id}/delete[?org_id=<id>]` — **supprime définitivement** après **confirmation explicite** (`{ "confirm": true }`, sinon **422**). Compte Stalwart **retiré**, rattachements en **cascade**, place **libérée uniquement après confirmation de la destruction** ; destruction non confirmée (`notDestroyed`, réponse expirée) ⇒ **502** avec réservation **conservée**, reprenable ; compte distant non géré par Pierre ⇒ **409**, jamais détruit. Réponse `200` : `{ "id", "address", "state": "deleted", "message_impact": string }`. Erreurs : `404`, `403` (sans droit ou **assistance**), `409`, `422`, `502`.

### Journalisation (`access_audit`)
Qui a invité, modifié ou révoqué un accès, pour quel hôtel, à quelle date. Aucun
jeton ni secret n'y est écrit (seule l'empreinte de l'invitation est stockée).
