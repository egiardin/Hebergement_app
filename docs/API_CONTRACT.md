# Contrat API — Pierre Workspace (v1)

Base URL : `/api`
Auth : JWT dans header `Authorization: Bearer <token>` (sauf `/api/auth/login`).
Format d'erreur standard : `{ "detail": "Message clair en français" }`.

## 1. Auth & Contexte (Lot 2 — TRAE)
- `POST /api/auth/login`
  - Body : `{ "email": "string", "password": "string" }`
  - Réponse 200 : `{ "access_token": "jwt", "token_type": "bearer", "user": { "id": 1, "email": "...", "full_name": "...", "role": "client|admin", "org_id": 1, "org_name": "Hôtel A", "domain": "hotel-a.fr", "plan": "heberge|analyse" } }`
- `GET /api/auth/me`
  - Réponse 200 : objet `user` ci-dessus + `"impersonating": false`.

## 2. Analytics GEO (Lot 2 — TRAE)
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
- `GET /api/documents?doc_type=weekly_report|invoice`
  - Réponse 200 : `[{ "id": 1, "doc_type": "weekly_report", "title": "Bilan semaine 49", "period_start": "2026-11-30", "period_end": "2026-12-06", "amount_cents": null, "status": "ready", "created_at": "2026-12-07T08:00:00Z" }]`
- `GET /api/documents/{id}/download?inline=true|false` -> stream `application/pdf` (vérifie que `doc.org_id == user.org_id` ou `role == admin`).

## 4. Admin & Impersonation (Lot 2 — TRAE ; droits d'accès Lot 8 — TRAE)
- `GET /api/admin/organizations` -> liste toutes les organisations + nb de boîtes mail + nb de hits 7j.
- `POST /api/admin/impersonate/{org_id}` -> renvoie un nouveau JWT temporaire scopé sur `org_id` avec `"impersonating": true`.
- `GET /api/admin/organizations/{org_id}/access` -> état des accès : `{ "organization": {...}, "mailboxes": [{ "id", "address", "display_name" }], "users": [{ "id", "email", "full_name", "role", "mailbox_ids": [int] }] }`. `mailbox_ids` vide = login propriétaire (voit toutes les boîtes de l'organisation).
- `POST /api/admin/organizations/{org_id}/users` -> crée un login `client` rattaché à l'organisation. Corps : `{ "email", "password", "full_name", "mailbox_ids": [int] }`. Réponses : `201` `{ "id", "email", "full_name", "role", "mailbox_ids" }`, `409` e-mail déjà utilisé, `422` (e-mail/mot de passe/nom invalide, ou adresse hors organisation).
- `PUT /api/admin/users/{user_id}/mailboxes` -> remplace les adresses autorisées d'un login. Corps : `{ "mailbox_ids": [int] }` (vide = propriétaire). Réponses : `200` `{ "id", "mailbox_ids" }`, `404` login inconnu, `422` adresse hors organisation. Ces routes exigent le rôle `admin` (sinon `403`).

## 5. Messagerie JMAP Multi-Comptes (Lot 3 — ChatGPT)
Header ou paramètre obligatoire sur les routes boîte : `?mailbox_id=<id>` ou `?mailbox_id=all` (boîte unifiée).

- `GET /api/mail/accounts`
  - Réponse 200 : `[{ "id": 1, "address": "contact@hotel-a.fr", "display_name": "Réception", "color_tag": "#18181b", "unread_count": 3, "signature_html": "<p>...</p>", "is_default": true }]`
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
  - Les préférences **personnelles** d'affichage (tri de la liste : `standard` / `unread` / `starred`) ne passent pas par l'API : elles sont conservées **côté client, par utilisateur** (T16).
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
Trois valeurs acceptées (toute autre → **422**), bornes calculées **côté serveur**
dans le fuseau de l'hôtel (`DEFAULT_TIMEZONE`, défaut `Europe/Paris`) :
- `7d` — **sept derniers jours complets** (défaut) ;
- `1m` — un mois glissant, de date à date ;
- `3m` — trois mois glissants, de date à date.

La fenêtre se termine **aujourd'hui à minuit** (la journée en cours, incomplète,
n'est pas comptée). `coverage` vaut `full`, `partial` (la mesure a commencé après
le début de la période) ou `none` (aucune mesure reçue : *source à connecter*).
`compare` n'est `true` que si la fenêtre **précédente de même durée** est
entièrement couverte (sinon `previous_sessions`/`delta` sont absents).

### `GET /api/dashboard/summary?period=7d|1m|3m[&domain=<slug>]`
Réponse 200 :

```json
{
  "scope": { "role": "client", "org_id": 1, "hotel": "Hôtel A",
             "domain": "hotel-a.localhost", "impersonating": false },
  "period": { "key": "7d", "label": "7 derniers jours",
              "start": "2026-12-03T00:00:00Z", "end": "2026-12-10T00:00:00Z",
              "previous_start": "2026-11-26T00:00:00Z", "previous_end": "2026-12-03T00:00:00Z",
              "days": 7, "timezone": "Europe/Paris",
              "coverage": "full|partial|none", "compare": true },
  "cards": {
    "visits":  { "status": "ok", "sessions": 3,
                 "top_pages": [ { "path": "/chambres", "sessions": 2 } ],
                 "previous_sessions": 1, "delta": 2 },
    "actions": { "status": "ok", "action_sessions": 2, "share": 0.6667,
                 "sessions": 3,
                 "lines": [ { "action": "form", "label": "Formulaire de contact",
                              "measure": "envoi confirmé par le serveur du formulaire",
                              "sessions": 1 } ],
                 "overlap_note": "Une même visite peut cumuler plusieurs actions…" },
    "sources": { "status": "ok", "total_sessions": 3,
                 "channels": [ { "channel": "search_engines", "label": "Moteurs de recherche",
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
