# Audit d'architecture — Hébergeur IA « Pierre Workspace »

> **Mission** : audit en profondeur (lecture seule) du dépôt et de l'infrastructure, messagerie incluse, pour décider sur quelles bases développer le **Dashboard**.
> **Date** : 2026-12-10 · **Mode** : lecture seule (aucun fichier de code, compose, `.env` ou `db/init.sql` modifié).
> **Livrables** : ce rapport + [DASHBOARD_BRIEF.md](DASHBOARD_BRIEF.md).

---

## 0. Verdict décisionnel (à lire en premier)

Réponses aux 5 questions demandées.

**1. L'architecture fonctionne-t-elle aujourd'hui ?**
Le **cœur produit fonctionne et est prouvé** : API FastAPI, PostgreSQL, Stalwart (JMAP + SMTP) et le collecteur GEO tournent ensemble sous Caddy ; la messagerie est livrée de bout en bout (T01→T22) et la suite de tests est verte (**232 passés / 1 ignoré**, exécuté dans cette mission). **Mais l'assemblage de production est incomplet** : le frontend React n'est **ni servi par Caddy ni empaqueté** (aucun `Dockerfile` web, `app.localhost` ne route que `/api/*`). Autrement dit : **le backend est opérationnel, la couche de présentation web ne l'est pas hors poste de développement**.

**2. Quels services sont réellement déployables indépendamment ?**
Au niveau **processus/conteneurs** : `caddy`, `postgres`, `collector`, `api`, `stalwart` démarrent et se mettent à l'échelle séparément (`docker-compose.yml`). Au niveau **données** : **non**. `api` et `collector` **partagent la même base PostgreSQL** et le collecteur **écrit directement** dans `bot_hits` sans passer par l'API — c'est un **couplage par base partagée**, pas une frontière de service.

**3. Quels onglets sont cloisonnés, et à quel niveau ?**
- **Messagerie** : **cloisonnée** au niveau données et autorisations (isolation par organisation **et** par boîte via `MailRepository`, un point unique côté serveur). Frontend **partiel** (un seul `MailProvider` porte liste de portée + fil ouvert).
- **Administration / Accès messagerie** : **cloisonnée** côté serveur (`require_admin` = 403) ; **partiel** côté frontend (garde dans `AdminPage`, pas dans le routeur).
- **Dashboard** : **n'existe pas** (Lot 5 non coché). Les briques **Analytics GEO** et **Documents/PDF** existent en API mais **n'ont aucun onglet frontend**.

**4. Problèmes bloquants pour le Dashboard vs reportables ?**
- **Bloquants (avant d'ouvrir le Dashboard)** : (a) frontend non servi/empaqueté en production ; (b) aucun point d'entrée « Dashboard » dans la navigation ; (c) aucune API d'agrégation multi-services.
- **Reportables (après le premier écran)** : absence de CI ; MCP non déployé ; absence de migrations versionnées exécutables ; réplica PostgreSQL / sauvegardes non outillées dans le dépôt ; N+1 potentiels sur les indicateurs d'organisation.

**5. Plus petite série de changements pour démarrer le Dashboard sur bases solides ?**
1. **Servir le frontend** : ajouter un service `web` (build Vite → fichiers statiques) + route Caddy `/` → `web` (mini, dépend de la décision de packaging).
2. **Point d'entrée navigation** : ajouter une entrée `Dashboard` dans `DESTINATIONS` (`AppShell.jsx`) et une route dans `App.jsx`.
3. **API d'agrégation en lecture** : un `GET /api/dashboard/summary` qui **compose** les services existants (analytics, documents, mail) **sans** traverser les frontières d'autorisation — frontend 1 appel, serveur N appels internes.
4. **Garde de route** alignée sur `AdminPage` (défense en profondeur) — optionnel mais recommandé.
5. **Brancher** les deux briques déjà prêtes (Analytics GEO, Documents) comme premiers widgets, puis ajouter les indicateurs messagerie.

Détail des constats, preuves et ordre de réalisation en **§5**.

---

## 1. Cartographie de l'architecture réelle

### 1.1 Topologie (navigateur → proxy → services → données)

```mermaid
flowchart LR
  User[Navigateur] -->|HTTP| Caddy

  Caddy -->|"app.localhost  /api/*"| API["api (FastAPI :8000)"]
  Caddy -->|"hotel-a / resto-b .localhost"| Sites["caddy/sites (statique)"]
  Caddy -->|"localhost:8443  tls internal"| Stalwart["stalwart (JMAP :8080)"]

  API -->|"SQL (psycopg2)"| PG[("PostgreSQL 16")]
  API -->|"JMAP + SMTP"| Stalwart

  Collector["collector (Python)"] -->|"tail"| Log[/"/var/log/caddy/access.log"/]
  Collector -->|"INSERT bot_hits"| PG

  MCPServer["mcp_server (hôte, non déployé)"] -.->|"écrit + reload"| Caddy

  FE["Front React/Vite (dist/)"] x-.-x|"NON servi en prod"| Caddy
```

- **Points d'entrée** : Caddy (`:80`/`:443`, dev `:8080`/`:8443`) est l'unique entrée. L'API est aussi joignable en direct sur `:8001` (dev) — `docker-compose.yml`.
- **Routes Caddy** : sites statiques `hotel-a.localhost`/`resto-b.localhost`, JMAP sur `https://localhost:8443`, API sur `http://app.localhost` **uniquement pour `/api/*`** ([Caddyfile](../../caddy/Caddyfile#L45-L49)).
- **API** : FastAPI `Pierre Workspace API` 1.0.0, routeurs `auth`, `analytics`, `documents`, `admin`, `mail`, health `GET /api/health` ([main.py](../../services/api/app/main.py)).
- **Données** : PostgreSQL (métadonnées) + Stalwart (messages) — voir §1.3.

### 1.2 Réel / mocks / incomplet

| Élément | État réel |
|---|---|
| API FastAPI + routers | **Réel**, montés, testés hors réseau |
| PostgreSQL (schéma `init.sql`) | **Réel** ; pas de runner de migrations (un seul `.sql` sous `services/api/migrations/`) |
| Stalwart JMAP/SMTP | **Réel** ; capacité source de vérité des messages |
| Collecteur GEO | **Réel** (tail log + INSERT), non testé unitairement |
| Frontend React | **Réel en dev** (`npm run dev`, proxy Vite `/api` → `:8001`) ; **non empaqueté/servi en prod** |
| Dashboard | **Manquant** (Lot 5 non coché, `docs/PROGRESS.md`) |
| Onglets Analytics / Documents | **API réelle**, **aucun écran frontend** |
| `mcp_server` | **Code réel**, **non conteneurisé, non référencé** par compose/scripts |
| CI | **Absente** (aucun `.github/workflows`, `.gitlab-ci.yml`) |

### 1.3 Flux métier de bout en bout

- **Authentification** : `POST /api/auth/login` → JWT HS256 (claims `sub`, `email`, `role`, `org_id`, `impersonating`, `iat`, `exp`), expiration `JWT_EXPIRE_MINUTES` = 720 ; mot de passe bcrypt ([security.py](../../services/api/app/security.py), [config.py](../../services/api/app/config.py)). L'impersonation admin produit un JWT scopé `org_id`, expiration 60 min.
- **Sélection compte/projet** : l'`org_id` du JWT borne toutes les lectures ; le frontend choisit une boîte parmi `GET /api/mail/accounts`. **Un seul backend possède la DB** (`PgRepo`, [db.py](../../services/api/app/db.py#L41)).
- **Déploiement de ressources IA** : pas de « déploiement » applicatif exposé ; les sites statiques sont servis par Caddy et l'ajout de site se fait par le **MCP** `add_client_site` (écriture Caddyfile + reload) — **non branché**. Les ressources GEO (collecteur) alimentent `bot_hits`.
- **Messagerie** : `réception` = Stalwart (dossier JMAP) → API `GET /api/mail/threads` ; `envoi` = `POST /api/mail/send` avec **idempotence** (`client_key` → `Message-ID` déterministe + verrou `pg_advisory_xact_lock`) ; **push** SSE relayé depuis Stalwart (`GET /api/mail/sync/events`).

### 1.4 Preuves : code / manifestes / test local / reste à vérifier en prod

- **Montré par le code** : isolation mail en un point — [mail.py](../../services/api/app/routers/mail.py#L217-L261) (`MailRepository.list`, `granted_mailbox_ids`, `is_visible`).
- **Montré par les manifestes** : 5 services ([docker-compose.yml](../../docker-compose.yml)) ; surcharges de ports prod ([docker-compose.prod.yml](../../docker-compose.prod.yml)) ; **aucun service `web`**.
- **Prouvé par test local (cette mission)** : suite API hors réseau, **232 passés / 1 ignoré** (voir §4.6).
- **Reste à vérifier en production** : comportement réel de Stalwart sous charge, rotation des secrets, sauvegarde/restauration PostgreSQL, comportement Caddy TLS public.

---

## 2. Degré d'indépendance des services

Service par service (`docker-compose.yml`) :

| Service | Démarrage | Livraison/màj | Redimensionnement | Restauration | Propriétaire des données |
|---|---|---|---|---|---|
| `caddy` | Indépendant | Indépendant | Indépendant | Routeurs = config versionnée | Logs (`/var/log/caddy/access.log`) |
| `postgres` | Indépendant (init.sql) | Indépendant | Vertical surtout | **SPOF**, pas de replica dans le dépôt | **Toutes** les métadonnées |
| `collector` | `depends_on` pg+caddy | Indépendant | Plusieurs instances → inserts concurrents (auto-commit) | Sans état | **Écrit `bot_hits` directement** |
| `api` | `depends_on` pg+stalwart | Indépendant | Horizontal **possible** (worker snooze protégé par verrou consultatif) | Sans état | Lit/écrit métadonnées ; **ne possède pas** les messages |
| `stalwart` | Indépendant | Indépendant | Vertical | **À définir** (données messages) | **Source de vérité des messages** |

**Couplages observés**
- **Base partagée** entre `api` et `collector` : le collecteur fait `INSERT INTO bot_hits` en direct ([collector.py](../../services/collector/collector.py)) — toute évolution du schéma `bot_hits` impacte **deux** services sans contrat.
- **`api` → `stalwart`** : dépendance de flux (JMAP) forte mais **via un client unique** (`jmap_client.py`) — frontière correcte.
- **Aucun import inter-domaines** entre routers (auth/analytics/documents/admin/mail) : ils partagent seulement `deps`/`db`.
- **Aucune dépendance circulaire** détectée.
- **Effet d'une panne** : Stalwart indisponible ⇒ l'API `mail` répond en erreur/post `503` (dégradation bornée au domaine mail) ; PostgreSQL indisponible ⇒ **tout s'arrête** (API + collecteur + auth).

**Verdict global** : **monolithe modulaire** côté application (une API, une base, des modules par domaine bien séparés), présenté sous forme de **services conteneurisés** mais **fortement couplés par la base**. Ce n'est **pas** une architecture microservices.

Par domaine :
- **Auth** : cloisonné (module autonome). **Analytics** : partiel (lit des tables partagées). **Documents** : cloisonné (table + fichiers). **Mail** : cloisonné fonctionnellement, dépend de Stalwart. **Infra** : hybride (conteneurs séparés, données partagées).

---

## 3. Audit de chaque onglet / sous-onglet (5 dimensions)

Verdicts : **cloisonné** · **partiel** · **couplé** · **à vérifier**.

| Onglet / sous-onglet | Frontend | Logique métier | Données | Autorisations | Exploitation |
|---|---|---|---|---|---|
| **Workspace — coquille** (`AppShell`) | cloisonné | partiel (sélecteur de brique statique) | — | partiel | partiel |
| **Messagerie — navigation/portée** (`MailRail`, `AccountSwitcher`) | partiel (1 `MailProvider`) | cloisonné | cloisonné (org+boîte) | cloisonné | partiel |
| **Messagerie — dossiers** (`FolderList`) | cloisonné | cloisonné | cloisonné | cloisonné | partiel |
| **Messagerie — liste** (`ThreadList`) | cloisonné | cloisonné | cloisonné | cloisonné | partiel |
| **Messagerie — lecture de fil** (`ThreadReader`) | cloisonné | cloisonné | cloisonné | cloisonné | partiel |
| **Messagerie — rédaction** (`ComposeWindow`) | cloisonné | cloisonné | cloisonné | cloisonné | partiel |
| **Messagerie — libellés** (`LabelPicker`) | cloisonné | cloisonné | cloisonné | cloisonné | partiel |
| **Messagerie — recherche (+ avancée)** | cloisonné | cloisonné (parseur partagé) | cloisonné | cloisonné | partiel |
| **Messagerie — programmés** (`ScheduledList`) | cloisonné | cloisonné (FUTURERELEASE) | cloisonné | cloisonné | **à vérifier** (worker Stalwart) |
| **Messagerie — en attente** (`SnoozeMenu`) | cloisonné | cloisonné (mots-clés + boucle) | cloisonné | cloisonné | **à vérifier** (verrou advisory) |
| **Messagerie — règles/filtres** (`RulesDialog`) | cloisonné | cloisonné (Sieve serveur) | cloisonné | cloisonné | partiel |
| **Messagerie — répondeur d'absence** | cloisonné | cloisonné (RFC 9073) | cloisonné | cloisonné | partiel |
| **Messagerie — réglages/préférences** | cloisonné | cloisonné (prefs locales) | cloisonné | cloisonné | partiel |
| **Messagerie — hors connexion** (`offline.js`) | cloisonné | cloisonné | cloisonné (IndexedDB) | cloisonné | à vérifier |
| **Messagerie — synchronisation/push** (`sync.js`) | cloisonné | cloisonné | cloisonné | cloisonné | **à vérifier** (SSE/relais) |
| **Administration — Accès messagerie** (`AdminPage`) | **partiel** (garde dans la page, pas le routeur) | cloisonné | cloisonné | cloisonné (`require_admin` 403) | partiel |
| **Dashboard** | **absent** | **absent** | **absent** | **absent** | **absent** |
| **Analytics GEO** (API seule) | **absent** | cloisonné (API) | partiel (tables partagées) | cloisonné | partiel |
| **Documents / PDF** (API seule) | **absent** | cloisonné (API) | cloisonné | cloisonné | partiel |

**Lecture** : la **messagerie est le seul onglet réellement vertical et cloisonné de bout en bout**. Les onglets « Analytics » et « Documents » existent **côté serveur mais sans écran**, et le **Dashboard est à construire**.

---

## 4. Fiabilité de l'hébergeur et de la messagerie

### 4.1 Cycle de vie des déploiements
- Caddy reload à chaud via le MCP (`add_client_site`) — **non branché** en prod.
- Pas de pipeline de build/déploiement versionné (pas d'image `web`, pas de CI).

### 4.2 Isolation des charges / quotas / stockage / réseau
- **Quotas** : limites de pièces jointes `MAIL_MAX_ATTACHMENT_BYTES` / `MAIL_MAX_ATTACHMENTS_BYTES` = 50 Mo ; rétention `MAIL_RETENTION_DAYS` = 30 (indicative, adossée à Stalwart).
- **Stockage** : métadonnées PG, messages Stalwart, documents PDF sur disque (`DOCUMENTS_DIR`, `FileResponse`).
- **Réseau** : `api → stalwart` par HTTP JMAP ; push SSE relayé ; `http_client` avec `trust_env=False`, limites 16 connexions.

### 4.3 Flux envoi / réception
- **Envoi** : `client_key` **obligatoire** (422 sinon) → `Message-ID = <client_key@domaine>` déterministe → recherche `Email/query` `header:Message-ID` avant reprise → verrou `pg_advisory_xact_lock` → états `saved`/`sending`/`accepted`(201)/`error`/**`uncertain`(202)**. **Anti-doublons prouvé** (T13).
- **Envoi programmé** : RFC 4865 FUTURERELEASE via `HOLDFOR`/`HOLDUNTIL` (pas de `sendAt` de 1ᵉʳ niveau).
- **Réception** : Stalwart (source de vérité) ; le front lit via l'API ; rattrapage par états JMAP (`Foo/changes`), reset complet sur `cannotCalculateChanges`.
- **Séparation par compte** : garantie **côté serveur** en un point (`MailRepository`).

### 4.4 Secrets / journaux / métriques / migrations / sauvegardes
- **Secrets** : `JWT_SECRET` **« masqué »**, `MAIL_CREDENTIALS_KEY` (Fernet) **« masqué »**, `STALWART_RECOVERY_ADMIN` **« masqué »**, `DATABASE_URL` **« masquée »**. Credentials mail chiffrés **Fernet** dans `mailboxes.credentials_encrypted`.
- **Journaux** : `jmap_client._log_call` (méthode, chemin, résultat, durée — jamais requête ni en-têtes) ; logs Caddy JSON.
- **Métriques** : pas d'exporteur Prometheus/OpenTelemetry dans le dépôt.
- **Migrations** : un seul fichier `services/api/migrations/001_analytics_event_columns.sql` ; **pas de runner** (schéma porté par `db/init.sql`, « base gelée »).
- **Sauvegardes/restauration** : **non outillées dans le dépôt** (ni dump planifié, ni script de restauration). **Restauration Stalwart non spécifiée**.

### 4.5 SPOF et goulots
- **PostgreSQL** = SPOF (instance unique, pas de réplica).
- **Stalwart** = SPOF côté messagerie (messages).
- Worker `snooze_wakeup_loop` **unique par processus** mais **protégé par verrou consultatif** → redimensionnement `api` sûr.
- Aucun cache applicatif partagé ; agrégations analytics potentiellement coûteuses (N+1 par organisation dans `list_orgs_with_stats`).

### 4.6 Tests disponibles — commandes, résultats, couverture (cette mission)

**Configuration contrôlée avant exécution** : tests **hors réseau** par conception — `services/api/conftest.py` injecte un `FakeRepo` via `app.dependency_overrides[get_repo]` et un `TestClient` ; le transport JMAP est simulé par `httpx.MockTransport`. **Aucun PostgreSQL ni Docker requis**. Le test live `test_e2e_mail.py` est **désactivé par défaut** (`skipif MAIL_E2E != "1"`). Pas de `pytest.ini`/`pyproject.toml`/`setup.cfg` — configuration minimale.

Inventaire : 9 fichiers, 233 définitions de test.

| Fichier | Tests |
|---|---|
| `test_mail.py` | 152 |
| `test_mail_search.py` | 30 |
| `test_admin.py` | 13 |
| `test_fixtures.py` | 11 |
| `test_documents.py` | 8 |
| `test_jmap_client.py` | 7 |
| `test_auth.py` | 6 |
| `test_analytics.py` | 5 |
| `test_e2e_mail.py` | 1 (live, opt-in) |

**Commande exécutée** (lecture seule, environnement isolé, données de test) :

```
python3 -m pytest services/api/tests -q
```

**Résultat** : `232 passed, 1 skipped, 29 warnings in 27.50s` (le skip = E2E live). Avertissements = dépréciations Pydantic v1 (`class Config`, `.dict()`) et `httpx`/`starlette` — **non bloquants**.

**Couverture des parcours critiques** : auth (login/impersonation/403 admin), analytics (résumé/export CSV + garde domaine), documents (portée org + téléchargement), admin (création user, rattachement boîtes, 409/422), **mail** (isolation A/B, envoi idempotent, programmation, snooze, filtres/blocage, répondeur, sync, pièces jointes, droits par boîte).

**Non couvert** : frontend (**aucun runner de test** — pas de Vitest ; seule vérification = `npm run build`) ; `collector.py` ; `mcp_server` ; `stalwart_admin.py` ; parcours navigateur (checklist manuelle uniquement, cf. `docs/MAIL.md` §5.27).

---

## 5. Constats priorisés

Chaque constat : **chemin:ligne → preuve → impact → correctif → vérification**. Effort : **S/M/L** (taille, pas durée).

### Bloquants pour le Dashboard

**B1 — Le frontend n'est ni servi par Caddy ni empaqueté (production)**
- Preuve : [caddy/Caddyfile#L45-L49](../../caddy/Caddyfile#L45-L49) (`app.localhost` ne route que `/api/*`) ; **aucun `Dockerfile`** sous `services/web` (seuls `services/api/Dockerfile` et `services/collector/Dockerfile` existent) ; **aucun service `web`** dans `docker-compose.yml`.
- Impact : impossible de livrer/accéder au Dashboard (ni à la messagerie) hors poste dev. **Bootstrap produit incomplet.**
- Correctif : ajouter un service `web` (build Vite multi-étapes → servir `dist/`), et une route Caddy `http://app.localhost { root * dist; try_files {path} /index.html; file_server }` + conserver `handle /api/*`.
- Vérification : `docker compose up` puis charger `http://app.localhost` → SPA servie, `/api/health` OK.
- Effort : **M**.

**B2 — Aucun point d'entrée « Dashboard » dans la navigation**
- Preuve : `DESTINATIONS = [{ to: "/messagerie", … }]` ([AppShell.jsx](../../services/web/src/shell/AppShell.jsx)) ; routes limitées à `messagerie`/`admin` ([App.jsx](../../services/web/src/App.jsx)).
- Impact : aucune surface d'accueil synthétique ; l'utilisateur atterrit toujours dans la messagerie.
- Correctif : ajouter `{ to: "/dashboard", label: "Dashboard", Icon: … }` + une route `dashboard` dans `App.jsx`.
- Vérification : l'entrée apparaît dans la barre latérale ; l'URL `/dashboard` rend l'écran.
- Effort : **S**.

**B3 — Aucune API d'agrégation pour le Dashboard**
- Preuve : l'API expose analytics/documents/mail **séparément** (`main.py` monte 5 routers) sans endpoint multi-domaines ; aucune route `/dashboard`.
- Impact : un Dashboard devrait sinon orchestrer N appels côté client, en réimplémentant des règles d'autorisation.
- Correctif : `GET /api/dashboard/summary` (serveur) qui compose les services existants **en respectant les frontières** (`require_admin`/`org_id`), et renvoie un payload prêt à afficher.
- Vérification : test hors réseau (FakeRepo étendu) + appel manuel.
- Effort : **M**.

### Non bloquants

**N1 — Garde d'administration dans la page, pas dans le routeur**
- Preuve : route `admin` nue dans [App.jsx](../../services/web/src/App.jsx) ; garde dans [AdminPage.jsx#L61](../../services/web/src/pages/AdminPage.jsx#L61) (`if (!isAdmin) return <Navigate …/>`). Les données restent protégées côté serveur (`require_admin`).
- Impact : faible (défense en profondeur) ; un rendu transitoire est possible.
- Correctif : composant `RequireAdmin` au niveau routeur.
- Effort : **S**.

**N2 — Couplage par base partagée (`collector` ↔ `api`)**
- Preuve : `INSERT INTO bot_hits` en direct ([collector.py](../../services/collector/collector.py)) ; table dans `db/init.sql`.
- Impact : toute évolution de `bot_hits` touche deux services sans contrat.
- Correctif (au choix) : documenter la table comme **contrat** ; ou faire écrire le collecteur via l'API.
- Effort : **S** (doc) / **M** (API).

**N3 — Absence de CI**
- Preuve : aucun `.github/workflows` ni `.gitlab-ci.yml`. Vérification manuelle via `./scripts/verify.sh` ([verify.sh](../../scripts/verify.sh)).
- Impact : la suite (`232` tests) et le build ne sont pas garantis à chaque changement.
- Correctif : pipeline minimal `pytest` + `npm run build`.
- Effort : **S**.

**N4 — `mcp_server` non déployé ni branché**
- Preuve : [mcp_server/server.py](../../mcp_server/server.py) (3 outils, dont `add_client_site` qui **écrit le Caddyfile** et reload Caddy) ; absent de `docker-compose.yml` et des scripts.
- Impact : fonctionnalité d'admin IA **inutilisée en prod** ; `add_client_site` est un **point de modification d'infra** à sécuriser avant activation.
- Effort : **M**.

**N5 — Pas de sauvegarde/restauration outillée ; PostgreSQL = SPOF**
- Preuve : aucun script de dump/restore dans le dépôt ; `postgres` = instance unique (`docker-compose.yml`).
- Impact : perte de données possible ; restauration non testée.
- Correctif : dump planifié + procédure de restauration documentée et **répétée sur clone**.
- Effort : **M**.

**N6 — Migrations non versionnées exécutables**
- Preuve : `services/api/migrations/001_analytics_event_columns.sql` isolé ; schéma porté par `db/init.sql` (modification interdite sans validation).
- Impact : évolution de schéma manuelle, risque de dérive.
- Effort : **M**.

**N7 — Le test live E2E n'est pas dans le socle CI**
- Preuve : [test_e2e_mail.py#L26-L29](../../services/api/tests/test_e2e_mail.py#L26-L29) (`MAIL_E2E=1` requis, pile démarrée + fixtures chargées).
- Impact : le parcours réel n'est pas vérifié automatiquement.
- Correctif : job CI dédié « live » (non requis à chaque commit).
- Effort : **M**.

### Ordre de réalisation (dépendances)

1. **B1** (servir le frontend) — prérequis de tout.
2. **B2** (entrée navigation) — dépend de B1 pour être visible.
3. **B3** (API d'agrégation) — parallélisable avec B2.
4. **N1** (garde routeur) — petit, à faire avec B2.
5. **N3** (CI) — parallèle.
6. **N2, N5, N6, N7** — durcissement après le premier écran.
7. **N4** (MCP) — chantier séparé (sécuriser avant activation).

---

## 6. Brief de développement du Dashboard

→ Document autonome et copiable : **[DASHBOARD_BRIEF.md](DASHBOARD_BRIEF.md)**.

---

## Annexe — périmètre de l'audit

**Couvert** : `docker-compose.yml`/`.prod.yml`, `caddy/Caddyfile`, `db/init.sql`, `services/api/**` (config, deps, security, db, routers, services, fixtures, migrations, tests), `services/collector/`, `mcp_server/`, `services/web/src/**` (routes, shell, pages, mail, lib), `docs/**`, `scripts/verify.sh`.
**Non couvert / à vérifier en prod** : comportement réel de Stalwart sous charge, TLS public, rotation des secrets, sauvegarde/restauration effective, parcours navigateur (checklist manuelle `docs/MAIL.md` §5.27).
**Données sensibles** : secrets et identifiants remplacés par « masqué » ; les jeux de données cités sont ceux des fixtures (données synthétiques `@localhost`).
