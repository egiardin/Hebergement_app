# RELAIS — prompt de reprise du chantier webmail

**Usage.** Ce fichier contient l'ordre de mission à transmettre à l'agent qui reprend le
chantier « webmail Pierre Workspace » (TRAE). Le coller dans une **nouvelle session** pour
repartir d'un contexte léger (chaque tour d'une session longue coûte plus cher à mesure que
l'historique s'allonge). Tenir ce fichier à jour à la fin de chaque lot : état d'avancement,
prochain lot, commit courant.

---

## Ordre de mission

Tu reprends le chantier « webmail Pierre Workspace » (TRAE). Objectif : implémenter le webmail
complet en français, Gmail Web comme référence de comportement, à partir du cahier des charges
`/Users/enzo/Downloads/TRAE-Cahier-Webmail-Pierre.md` (lots **T01 → T22**).

### Dépôt

- `/Users/enzo/Desktop/mon-hebergeur-ia` · branche `feat/lots-3-4-jmap-pdf`.
- Dernier commit de code : **`1ddd206`** « feat(mail): T21 — droits, portée des blobs, purge de cache
  et diagnostic (tranche C) » ; prompt de relais précédent : **`b9dbfe3`**.
- **T22 — recette de bout en bout + passage de relais : FAIT.** **Chantier T01 → T22 complet.**
- **T17 complet** (tranches A/B/C/D) : `aeafd0a` (A), `e2d9378` (B), `7fff70d` (C/D).
- **T18 complet** (tranches A/B) : `abbb91f` (A, synchronisation + reconnexion), `29f998f`
  (B, mode hors connexion).
- **T19 (raccourcis clavier / accessibilité / confort de lecture)** : **FAIT et committé**
  (`4369f3f` ; `./scripts/verify.sh` vert : 204 passés, 1 ignoré, build **70 modules**).
- **T20 — fonctions étendues** : **FAIT** — **tranche A livrée** (`bdcdf3d`) : recherche avancée
  restante (`older_than`/`newer_than`), importance (`$important`), téléchargement de l'original
  (`.eml`), transfert en pièce jointe, notifications bureau (opt-in, onglet requis), import/export
  de filtres (§5.22). **Clôture** : registre individuel par fonction + spécifications des
  intégrations externes (§5.23) — alias, MDN, délégation, traduction en `dépendance ouverte`,
  catégories `à faire` (non engagées). Base gelée intacte. `./scripts/verify.sh` vert : **215
  passés, 1 ignoré**, build **70 modules**.
- **T21 — durcir, mesurer, vérifier les droits** : **FAIT** (3 tranches) — `1fe234d` (A,
  robustesse réseau + journalisation agrégée), `a941fd7` (B, harnais de performance + budget
  reproductible), `1ddd206` (C, droits / portée des blobs / purge de cache / diagnostic).
  **Base gelée intacte** ; `./scripts/verify.sh` vert (**219 passés, 1 ignoré**, build **70
  modules**).
- **T22 — recette E2E + passage de relais : FAIT** — matrice des **15 parcours** (`MAIL.md`
  §5.27), checklist manuelle, environnement réinitialisé + live E2E horodatés, bilan exact
  (suite **219 passés / 0 échoué / 1 ignoré**, live **1 passed**, build **70 modules**),
  procédures de clone propre / reprise worker / diagnostic de soumission. **Aucun code modifié**,
  **aucune dépendance** ajoutée (pas de Playwright). **Chantier complet.**

### Règles du dépôt (AGENTS.md) — à respecter strictement

1. **Lire avant de coder** : `AGENTS.md`, `docs/PROGRESS.md`, `docs/API_CONTRACT.md`,
   `docs/MAIL.md`, `db/init.sql`, `docs/DESIGN_TOKENS.css`.
2. **Ne modifier que les fichiers du lot en cours.** Ne jamais toucher `.env`,
   `docker-compose.yml`, `db/init.sql` sans validation explicite.
3. **Respecter le contrat** : noms de routes et champs JSON de `docs/API_CONTRACT.md` (contrat
   v1 = référence). Tout changement d'API implique **ensemble** : contrat + implémentation +
   client + tests.
4. **Avant de terminer** : exécuter `./scripts/verify.sh` et corriger jusqu'à 0 erreur.
5. **Fin de lot** : entrée de **5 lignes max** dans le « Journal des passages de relais » de
   `docs/PROGRESS.md` (+ détails dans `docs/MAIL.md`).
6. **Demander l'autorisation explicite** du propriétaire **avant tout `git commit`**.

### État d'avancement (au 2026-12-09)

- **T01–T04** : référence + circuit technique — **FAIT**.
- **T05** : navigation / présentation Pierre — **livré**, sauf les « preuves visuelles »
  (captures déterministes 390/768/1440 px, zoom 200 %, navigation clavier) : décision différée,
  à trancher.
- **T06–T09** : listes/compteurs, lecture de fil, sélection + classement + déplacement +
  annulation, libellés + recherche — **FAIT**.
- **T10** : rédiger, répondre, transférer — **FAIT** (commit `82833e1`).
- **T11** : sauvegarde et reprise des brouillons — **FAIT** (commit `53d45f5`).
- **T12** : pièces jointes de bout en bout — **FAIT** (commit `ca4c759`).
- **T13** : envoi unique et état honnête — **FAIT** (commit `dff2320`).
- **T14** : annuler ou programmer un envoi — **FAIT** (commit `e2dd34e`) : mise en attente
  **native** (FUTURERELEASE `HOLDFOR`/`HOLDUNTIL`, `maxDelayedSend` 30 j, base gelée intacte),
  `POST /mail/send` → **201 `scheduled`**, `GET /mail/scheduled`, `POST /mail/scheduled/{id}`
  (`cancel` → Brouillons / `reschedule`) ; front : barème 5/10/20/30 s, annulation clavier,
  vue **Programmés** dédiée. Idempotence T13 préservée.
- **T15** : mettre en attente, ignorer et gérer la rétention — **FAIT** (commit `ef51d5e`) :
  Stalwart **n'a pas de snooze natif** → mots-clés JMAP `$snoozed` / `$snoozed-until:<iso-z>` +
  dossier **réel** « En attente » (`role: "snoozed"`) ; réveil par **tâche de fond** (`lifespan`,
  verrou advisory, reprise après redémarrage, navigateur fermé OK) ; actions `snooze`/`unsnooze`/
  `mute`/`unmute` ; rétention Stalwart (30 j) exposée **indicative** ; front `SnoozeMenu` + badges.
- **T16** : préférences personnelles, identités et tri — **FAIT** (commit `ab496b7`) :
  fenêtre **Réglages** (engrenage dans le rail) → identités **par adresse** (nom affiché / couleur /
  signature) via `PATCH /mail/accounts/{id}/settings` ; préférences **personnelles** en
  `localStorage` indexé par `user.id` (`lib/prefs.js`) ; **tri** de liste stable (plus récent /
  non lus d'abord / suivis d'abord). Base gelée, vue unifiée préservée.
- **T17 — « Filtres, modèles, contacts et réponses automatiques »** : périmètre arbitré avec le
  propriétaire en tranches. **Tranche A — FAIT** (règles de classement Sieve) : écran de règles
  (critères + actions cumulables + activation + ordre), **prévisualisation** sans écriture,
  **application rétroactive** bornée, persistance **serveur** dans un **script Sieve unique actif**
  par boîte (`SieveScript/get|set`, RFC 9661) — classement **navigateur fermé**, **isolation par
  boîte** (`contact@` ≠ `reservations@`), **aucune migration** (liste des règles embarquée dans un
  commentaire du script, **base gelée** intacte). Routes `GET/PUT /mail/filters`,
  `POST /mail/filters/preview`, `POST /mail/filters/apply` (`routers/mail.py`) ; moteur pur +
  accès Stalwart `services/api/app/services/mail_rules.py` ; capacité `sieve` dans `jmap_client`.
  Front : `services/web/src/lib/filters.js`, `RulesDialog.jsx`, bouton « Règles et filtres » du rail.
- **T17 — tranche B — FAIT** (commit `e2d9378`) : **répondeur d'absence** (singleton natif Stalwart
  `urn:ietf:params:jmap:vacationresponse`, RFC 9073 `VacationResponse/get|set`) — **dates bornées**
  (`from_date`/`to_date` **optionnelles**, fuseau explicite exigé, normalisées UTC, `from < to`),
  **désactivation** effaçant bornes et message, **mono-boîte** (isolation par adresse).
  **Anti-boucle prouvé natif** : Stalwart applique la **RFC 3834** (aucune réponse à un message
  `Auto-Submitted: auto-replied`) → **aucune protection applicative**. **Aucune migration**
  (**base gelée** intacte). Backend : `jmap_client` (`VACATION` + `vacation_response`/
  `set_vacation_response`), `routers/mail.py` (`GET/PUT /mail/vacation`, modèle `VacationPatch`,
  **503** `vacationUnavailable`, **422** objet/message vide, date sans fuseau ou `from >= to`).
  Front : section « Répondeur d'absence » de `PreferencesDialog.jsx` (un formulaire par adresse).
  Docs : `API_CONTRACT.md` §5, `MAIL.md` §5.17/§6, `PROGRESS.md`. Tests : transport simulé
  `VacationResponse` + **8 intégration** (`pytest -k vacation`).
- **T17 — tranches C/D — FAIT** (commit `7fff70d`) : **C — blocage d'expéditeur** : `discard` Sieve
  dans le **même script actif** que les règles (commentaire dédié `# pierre-blocks-v1:`), portée
  **adresse exacte + domaine**, **mono-boîte**, appliqué **à l'arrivée, avant tout classement** ;
  routes `GET/PUT /mail/filters/blocks`, `mail_rules.py` étendu (`normalize_blocks`/`parse_blocks`/
  `save_blocks`), section « Expéditeurs bloqués » de `RulesDialog.jsx` ; règles et blocages **se
  préservent mutuellement** ; **aucune migration**. **D — modèles + suggestions** : modèles de
  réponse gérés dans **Réglages** (`lib/templates.js`, `localStorage` par `user.id`) et insérés
  **au curseur** depuis la rédaction ; suggestions de destinataires **bornées** aux adresses de
  l'organisation (`accounts`) + correspondants récents (`threads.items[].from`, `lib/recipients.js`),
  saisie libre toujours possible. Docs : `API_CONTRACT.md` §5, `MAIL.md` §5.18/§6/§8. Tests :
  **7 intégration** blocage (`pytest -k block`). **T17 complet** (tranches A/B/C/D).
- **T18 — tranche A — FAIT** (commit `abbb91f`) : **synchronisation et reconnexion**. Suivi de
  **quatre états JMAP** (`Mailbox`/`Email`/`Thread`/`EmailSubmission`) lus **à vide**
  (`Foo/get` `ids: []`) ; **rattrapage** `Foo/changes` depuis les états du client, un état **trop
  ancien** (`cannotCalculateChanges`) déclenchant un **rechargement complet**. **Push natif**
  `eventSourceUrl` (SSE, RFC 8620 §7.3) **relayé** par l'API. Backend `routers/mail.py` :
  `GET /mail/sync/state`, `POST /mail/sync/changes`, `GET /mail/sync/events` (**503**
  `pushUnavailable` si la boîte n'annonce pas de flux, **422** en vue unifiée) ; `jmap_client`
  (`SYNC_TYPES`, `_state`/`states`/`changes`, `event_source_url`/`stream_events`). Front :
  `services/web/src/lib/sync.js` (états `localStorage`, clé `pierre.workspace.sync`, **par
  utilisateur puis par adresse**) ; `MailProvider` — `reconcileScope` (rattrapage **mono-boîte**,
  un appel par adresse en vue unifiée, rechargement conditionnel des dossiers + fils), **push** lu
  en **`fetch`** (jeton en en-tête `Authorization`, `getReader`), **réveils**
  `focus`/`online`/visibilité + **sondage de secours 30 s**, verrou anti-empilement. **Aucune
  migration** (base gelée intacte). Docs : `API_CONTRACT.md` §5, `MAIL.md` §5.19/§6. Tests :
  **8 intégration** sync (transport SSE simulé) → suite API **204 passés, 1 ignoré** ; build 66
  modules.
- **T18 — tranche B — FAIT** (commit `29f998f`) : **mode hors connexion** — **front seul**, aucune
  route ni migration (**base gelée** intacte). `services/web/src/lib/offline.js` : base **IndexedDB**
  `pierre.workspace.offline` (stores `cache`/`queue`), cloisonnement **utilisateur → organisation →
  adresse**, repli **mémoire** (« appareil partagé »), bornes **30 j / 200 Mo** avec purge **LRU**,
  cache des **listes/fils/PJ**, file d'actions (`action`/`patch`/`draft`) et `purgeUser`.
  `MailProvider` : `setSession` par utilisateur/réglage, lecture **hors connexion** (listes + fil
  ouvert), **rejeu** de la file au retour du réseau (`online`/réveil/sondage ; 4xx abandonné, panne
  réseau conservée), mise en file des actions de classement (`runAction`), des correctifs de message
  (`patchMessage`) et des **brouillons** (`saveCompose`, envoi **exclu**), état `offline`
  (local / en attente). `attachments.js` (repli PJ), `AuthProvider` (purge à la **déconnexion**),
  `Icon.CloudOff`, `prefs.js` (`offline`/`sharedDevice`, **opt-in**). UI : section **Hors connexion**
  des Réglages, bandeau de fraîcheur (`MailPage`), statut « en attente réseau » du brouillon
  (`ComposeWindow`). Docs : `MAIL.md` §5.19/§5.20/§6/§8. Build **67 modules** ; `./scripts/verify.sh`
  → **204 passés, 1 ignoré**. **T18 complet** (tranches A/B).
- **T19 — FAIT** (commit `4369f3f`) : **clavier, accessibilité et confort de
  lecture** (cible WCAG 2.2 AA), **front seul**, aucune route ni migration (**base gelée** intacte).
  `lib/shortcuts.js` (schéma « lettres seules » type Gmail, `isTypingTarget`, `modalOpen`,
  `moveThreadFocus`) et `lib/focus.js` (`useFocusScope` : entrée + **retour** du focus, piège Tab,
  flèches des `menuitem`, Échap) ; `prefs.js` (`shortcuts` **actif par défaut** et désactivable,
  `density`) ; `MailProvider` expose `openReply`/`openForward` (commandes partagées boutons ↔
  raccourcis). Raccourcis globaux dans `MailPage` (j/k, c, /, e, r, a, f, z, ?, u, Échap)
  **neutralisés** pendant une saisie ou un dialogue modal, laissant à la ligne focalisée ses lettres
  (`x/e/s/u/#`) ; panneau d'aide « ? » (`ShortcutsHelp`) **et** section « Raccourcis et
  accessibilité » des Réglages ; focus câblé sur menus, tiroirs (messagerie + Workspace), dialogues,
  confirmation, aperçu et **rédaction** (non modale) ; `index.css` : anneau `:focus-visible` global,
  `prefers-reduced-motion`, `scroll-margin`, densité ; lignes de conversation décrites et régions
  `role="status"`. Docs : `MAIL.md` §5.21/§6/§8. Build **70 modules** ; `./scripts/verify.sh` →
  **204 passés, 1 ignoré**. **T19 complet**.
- **T20 — fonctions étendues** : **FAIT** (tranche A `bdcdf3d` + clôture registre/spécifications
  `ff1f2f5`) — recherche avancée restante, importance, téléchargement de l'original, transfert en
  pièce jointe, notifications bureau, import/export de filtres (§5.22) ; registre individuel +
  spécifications des intégrations externes (§5.23).
- **T21 — durcissement, performances, droits** : **FAIT** — `1fe234d` (A), `a941fd7` (B),
  `1ddd206` (C) ; voir §« Dépôt » ci-dessus.
- **CHANTIER COMPLET : T01 → T22 livrés.**

### Architecture et fichiers clés

- **Backend FastAPI** : `services/api/app/routers/mail.py` (routes),
  `services/api/app/services/jmap_client.py` (client JMAP : `Email/set`, `Email/get`,
  `EmailSubmission/set`, `Identity/get`…), PostgreSQL 16, Stalwart JMAP, relais SMTP.
- **Front React + Vite + Tailwind, JavaScript pur (pas de TypeScript)** :
  `services/web/src/mail/MailProvider.jsx` (source de vérité, composition/brouillons),
  `ComposeWindow.jsx`, `ThreadReader.jsx` ; `services/web/src/lib/` : `api.js` (client HTTP +
  token dans `localStorage` `pierre.workspace.token`), `compose.js` (`parseRecipients`,
  `replyRecipients`…), `drafts.js` (copie locale des brouillons, clé `localStorage`
  `pierre.workspace.drafts`, TTL 7 j).
- **Jalon brouillons (T11)** : garantie serveur = `ifInState` + verrou `pg_advisory_xact_lock`
  par brouillon (lot 3) ; côté client : identifiant d'application stable `compose-<n>`,
  enregistrements sérialisés (jeton d'ordre), copie locale **séparée** de la version confirmée
  (`draftId`), conflit **409 → « à reprendre »**. **Ne pas casser ce comportement.**
- **Jalon envoi (T13)** : tout envoi porte une `client_key` (obligatoire, **422** sinon) dont le
  serveur dérive une trace durable `Message-ID = <client_key@domaine>` posée à la création
  (`header:Message-ID:asMessageIds`, RFC 8621 §4.6) ; **avant toute resoumission**, réconciliation
  `Email/query` sur `header:Message-ID` (`$draft` ⇒ reprise, Envoyés ⇒ `accepted`) ; verrou
  `pg_advisory_xact_lock` sur la trace ; succès **201 `accepted`**, **202 `uncertain`** (réponse
  perdue / timeout / 5xx) sans rejeu aveugle. Côté client : `clientKey` persistant (compose +
  `localStorage`), garde `sendTrackers`, état `uncertain` + « Revérifier l’envoi ». **Ne pas
  casser cette idempotence.**
- **Jalon envoi différé (T14)** : `POST /mail/send` accepte `undo_delay` (5/10/20/30 s) **ou**
  `send_at` (fuseau explicite) ; mise en attente **native** Stalwart via `EmailSubmission/set`
  `mailFrom.parameters` `HOLDFOR`/`HOLDUNTIL` (FUTURERELEASE) — le message reste en Brouillons tant
  qu'il n'est pas remis. Réponse **201 `scheduled`** (`submission_id`, `send_at`, `can_cancel`,
  `delay_seconds`). `GET /mail/scheduled?mailbox_id=1` (dossier virtuel `scheduled`, **mono-boîte
  uniquement**) ; `POST /mail/scheduled/{submission_id}` (`cancel` → Brouillons, `reschedule`) ;
  **404** inconnu / **409** `cannotUnsend` (déjà parti) / **422** fuseau naïf ou passé. Front :
  `ComposeWindow` (barème « Annuler après » + panneau `datetime-local` → `toISOString()`),
  `UndoSendToast` (décompte réel, annulation clic + touche « z », Échap), `ScheduledList`.
  **Ne pas casser ces routes ni l'idempotence T13.**

### Vérification — important

- **Backend** : `python3 -m pytest services/api/tests` (tests hors réseau via
  `httpx.MockTransport` ; fichier principal `services/api/tests/test_mail.py` ; le test E2E réel
  nécessite `MAIL_E2E=1`).
- **Front** : **pas de runner de test** (pas de Vitest) → la seule vérification est
  `npm run build` (dans `services/web`). Ne pas inventer de framework de test.
- **Global** : `./scripts/verify.sh` = `docker compose config` + `py_compile` + `pytest` +
  `npm run build`. Lancer le complet **une fois en fin de lot** ; pendant l'itération, préférer
  `pytest -k ...` seul.

### Méthode (efficacité tokens)

- **Session courte par lot** : l'historique long renchérit chaque tour.
- Lire en `Grep` / `Read` **ciblé** (plages de lignes) ; éviter de relire les gros fichiers en
  entier. Pour l'exploration large, déléguer à un sous-agent « search » qui ne renvoie qu'un
  résumé.
- Style de commit du dépôt : `feat(mail): TXX — <résumé>`. **Committer uniquement après accord.**
- Pour chaque lot, reprendre les sections **« À faire »** et **« À vérifier »** du cahier : la
  livraison doit couvrir les deux, preuves à l'appui.

### Démarrage

Commencer par lire `AGENTS.md` + `docs/PROGRESS.md` + `docs/API_CONTRACT.md` + `docs/MAIL.md`
(§5.11 T12 … **§5.27 T22**). Le chantier **T01 → T22 est complet** ; toute reprise consiste à
**rejouer la recette** (§5.27 « Reprise de l'acceptation sur un clone propre ») ou à **poursuivre
une dépendance ouverte** (§5.23), pas à rouvrir un lot livré.

### Suite immédiate — chantier clos (T01 → T22)

- **T22** : **FAIT** — recette de bout en bout + passage de relais (`MAIL.md` §5.27). Matrice des
  **15 parcours**, checklist manuelle (pas de runner navigateur), environnement **réinitialisé**
  (`fixtures reset`, 12 messages, **02:13:22Z**) + **live E2E** `MAIL_E2E=1` (**1 passed**,
  **02:13:31Z**). **Bilan exact** : suite API **219 passés / 0 échoué / 1 ignoré**, build
  **70 modules**, parcours navigateur **non exécutés**. **Aucun code modifié**, **aucune
  dépendance** ajoutée.
- **T19** : **FAIT et committé** (`4369f3f`). **Ne pas casser** : schéma de raccourcis
  « lettres seules » **actif par défaut et désactivable** (`prefs.shortcuts`), séparation
  édition de texte / commandes globales (`isTypingTarget`, `modalOpen`), hook de focus unique
  `useFocusScope` (entrée + retour du focus, piège Tab, flèches des menus, Échap), anneau
  `:focus-visible`, `prefers-reduced-motion`, densité.
- **T20** : **FAIT** — **tranche A livrée** (`bdcdf3d`) : recherche avancée restante, importance
  (`$important`), téléchargement de l'original (`.eml`), transfert en pièce jointe, notifications
  bureau (opt-in, onglet requis), import/export de filtres (§5.22). **Clôture** : **registre
  individuel par fonction** + **spécifications des intégrations externes** (§5.23) — alias /
  identités multiples, accusés de lecture (MDN), délégation, traduction en `dépendance ouverte` ;
  catégories `à faire` (réalisables en mots-clés JMAP, non engagées). Intégrations externes
  (contacts, agenda, Drive, Chat/Meet, tâches, rédaction assistée, publipostage, confidentiel)
  spécifiées (service requis, autorisations, données échangées, révocation, limites) mais **non
  branchées** ; produit livré **sans contrôle mort**. **T20 complet** (clôture `ff1f2f5`).
- **T21** : **FAIT** (`1fe234d` A, `a941fd7` B, `1ddd206` C) — robustesse réseau + journalisation
  agrégée (§5.24) ; harnais de performance + budget reproductible sur 10 000 messages (§5.25) ;
  droits, portée des blobs (HMAC), purge de cache et diagnostic (§5.26). **Base gelée intacte.**
  **T22 livré** (recette E2E + passage de relais, §5.27).
- **Ne pas casser** (T17/T18) : isolation par boîte, persistance dans le **script Sieve unique**
  (règles et blocages cohabitent), **répondeur borné mono-boîte** (fuseau/`from < to`, anti-boucle
  natif RFC 3834) ; rattrapage par états (`Foo/changes`, reset sur `cannotCalculateChanges`), push
  SSE lu en `fetch`, repli sondage 30 s, isolation **par adresse**, états **locaux par
  utilisateur** ; cache hors connexion **opt-in** cloisonné **utilisateur → organisation →
  adresse**, **file d'actions** de classement + brouillons (envoi **exclu**), réglage « appareil
  partagé », purge à la déconnexion, indicateur « local / en attente réseau » ; jalons
  envoi/brouillons (idempotence T13, verrous T11).
- **Preuves acquises à conserver** : classement **navigateur fermé**, isolation **boîte A ≠ B**,
  prévisualisation **sans écriture**, répondeur borné + anti-boucle, blocage effectif, modèle
  inséré puis modifié, **rattrapage déclenché par un changement externe** (sans rechargement
  inutile), **reset complet** sur état trop ancien, **lecture hors connexion** (listes/fils/PJ),
  **rejeu de la file d'actions** à la reconnexion, parcours **clavier** sans souris
  (recherche → ouverture → réponse → pièce jointe → envoi).
