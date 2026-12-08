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
- Dernier commit : **`dff2320`** « feat(mail): T13 — envoi unique et état honnête ».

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
- **PROCHAIN LOT : T14 — « Annuler ou programmer un envoi »** : délai configurable 5/10/20/30 s
  avec annulation au clavier, retenue **réelle** de la remise côté serveur pendant le délai,
  envoi programmé (fuseau explicite, liste, annulation, modification, retour au brouillon).
  Capacité native de mise en attente **si Stalwart la fournit** (`EmailSubmission` / `holdUntil` à
  **vérifier**), sinon file persistante avec verrouillage et reprise ; documenter l'articulation
  avec le `201` de l'envoi immédiat **avant** de brancher l'interface. Sources [5–6].
- **Puis** T15 → T20 (mise en attente/rétention, préférences/identités, filtres/modèles/contacts,
  sync/hors-ligne, clavier/accessibilité, fonctions étendues), puis **T21** (durcissement/perf) et
  **T22** (recette + relais).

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
(§5.11 T12, §5.12 T13), puis proposer un **plan détaillé pour T14** avant d'écrire du code.

### Suite immédiate — T14 (pistes à trancher avec le propriétaire)

- **Vérifier d'abord** sur Stalwart 1.2.4 la capacité de mise en attente (`EmailSubmission/set`
  et une éventuelle propriété `holdUntil`) ; décider **capacité native** vs **file persistante**
  (table + worker) — attention : `db/init.sql` est **gelé**, toute migration exige validation.
- **Articulation avec le `201` immédiat** de T13 : ne pas casser l'idempotence (`client_key` +
  trace `Message-ID`) ; le délai d'annulation doit retenir la remise **côté serveur**, pas
  seulement masquer un bouton.
- **Front** : délai 5/10/20/30 s, annulation au clavier, vue « Programmés » (distincte de
  « En attente » de T15), retour au brouillon.
