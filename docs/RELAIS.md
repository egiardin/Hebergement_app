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
- Dernier commit : **`ef51d5e`** « feat(mail): T15 — mettre en attente, ignorer et gérer la rétention ».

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
- **PROCHAIN LOT : T16 — « Préférences personnelles, identités et dossiers avancés »** :
  brancher nom affiché / couleur / signature sur le réglage **de chaque adresse** (la
  `PATCH /mail/accounts/{id}/settings` existe déjà LOT 3/T16 partiel) ; préférences de densité,
  panneau de lecture, progression après action, raccourcis, durée d'annulation, mode conversation,
  langue/fuseau selon les capacités ; vues « non lus d'abord », « suivis d'abord », importants,
  sections/catégories quand leurs critères sont définis (documenter la règle de classement Pierre +
  comportement après correction manuelle). Critère : préférences **par utilisateur** (deux membres
  d'une même organisation ne se marchent pas dessus), modifier la signature de `reservation@` laisse
  intacte `contact@`, persistance après reconnexion, rendu en **vue unifiée**. Source [8].
- **Puis** T17 → T20 (filtres/modèles/contacts/répondeur, sync/hors-ligne, clavier/accessibilité,
  fonctions étendues), puis **T21** (durcissement/perf) et **T22** (recette + relais).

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
(§5.11 T12, §5.12 T13, §5.13 T14, §5.14 T15), puis proposer un **plan détaillé pour T16**
avant d'écrire du code.

### Suite immédiate — T16 (pistes à trancher avec le propriétaire)

- **Préférences par utilisateur** : le critère de recette exige que deux membres d'une **même
  organisation** gardent des préférences **distinctes**. Décider du stockage : côté **serveur**
  (nouvelle table/colonne ⇒ migration, `db/init.sql` gelé, validation requise) **ou** côté
  **navigateur** (`localStorage` par `user.id`, comme les brouillons T11) — trancher avec le
  propriétaire.
- **Périmètre des préférences** : densité, panneau de lecture (volet), progression après action,
  raccourcis, **durée d'annulation** (réutiliser le barème T14), mode conversation, langue/fuseau.
  Distinguer ce qui est **affichage client** (immédiat) de ce qui touche le **serveur**.
- **Identités** : `PATCH /mail/accounts/{id}/settings` (nom affiché, couleur, signature) existe
  déjà — vérifier l'**indépendance par adresse** (modifier `reservation@` ne touche pas `contact@`)
  et le rendu en **vue unifiée**.
- **Vues « non lus d'abord » / « suivis d'abord » / importants / catégories** : définir les
  critères d'abord (tri client ? filtre JMAP ?) ; pour les **catégories**, documenter la règle de
  classement Pierre **et** le comportement après **correction manuelle** dans `docs/MAIL.md`.
- **Preuves** : préférences persistées après reconnexion, deux utilisateurs isolés, signature par
  adresse, rendu unifié, corpus de référence classé.
