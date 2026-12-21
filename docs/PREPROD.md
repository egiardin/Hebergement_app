# Préproduction Pierre — rendre la recette reproductible

Ce document couvre la mise en préproduction de l'application Pierre et du site de
l'hôtel pilote. Il décrit **d'abord une recette locale** (reproductible depuis un
clone propre), puis la **configuration préproduction**, les **valeurs DNS à
publier** et la **restauration validée**.

Rappel AGENTS.md — trois fichiers sont protégés et **ne sont pas modifiés** par ce
lot : `.env`, `docker-compose.yml`, `db/init.sql`. Toute personnalisation passe
par des **fichiers de surcharge** Compose (`docker-compose.web.yml`,
`docker-compose.preprod.yml`) et par des **variables d'environnement** injectées
dans le Caddyfile (substitution native `{$VAR:défaut}`).

Deux adresses publiques, **utilisées partout** dans ce guide :

| Adresse | Rôle |
| --- | --- |
| `app-test.hotel-ai.com` | Application Pierre (SPA + API `/api/*`) |
| `hotel-pilote.hotel-ai.com` | Site de l'hôtel pilote (balise de mesure) |

Le domaine rattaché à l'**hôtel pilote** est `hotel-pilote.hotel-ai.com`. La clé
de collecte en découle, `site-hotel-pilote-hotel-ai-com` (règle
`site-<domaine-en-slug>`), et les adresses des boîtes de l'hôtel pilote sont en
`…@hotel-pilote.hotel-ai.com`.

---

## 1. Recette locale reproductible depuis un clone propre

Caddy sert le **build React** (SPA) et garde `/api/*` vers FastAPI : une erreur
API reste une réponse API, jamais une page HTML.

```bash
# Depuis la racine du dépôt, sur un clone neuf (aucun node_modules requis)
docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build
```

`up --build` construit le front **dans la pile** : le service `web-build`
(`build: ./services/web`) exécute le `npm run build` de Vite dans l'image, puis
copie son `dist/` dans le volume `web_dist`, monté en lecture seule par Caddy sur
`/srv/app`. Caddy ne démarre qu'**après** la fin réussie du build
(`depends_on: web-build: service_completed_successfully`). Rien à installer sur
l'hôte, `services/web/dist` n'a **pas** besoin d'exister au préalable.

Deux adresses locales (`.localhost` résout vers 127.0.0.1 sans réglage DNS) :

| Adresse | Rôle |
| --- | --- |
| http://app.localhost:8080 | Application Pierre (build React + API) |
| http://hotel-a.localhost:8080 | Site de l'hôtel pilote (balise de mesure) |

Contrôles effectués sur la pile locale (`curl` avec `Host:` pour simuler le
navigateur) :

| Requête | Attendu | Obtenu |
| --- | --- | --- |
| `GET /`, `/dashboard`, `/messagerie`, `/invitation/<jeton>`, `/mon-hotel` | `200 text/html` | ✅ |
| `GET /assets/index-*.js` | `200 text/javascript` | ✅ |
| `GET /api/health` | `200 application/json` | ✅ |
| `GET /api/auth/me` (sans jeton) | `401 application/json` | ✅ |
| `GET /api/inconnu` | `404 application/json` | ✅ |

Les liens directs (`/dashboard`, `/messagerie`, `/invitation/:token`) ouvrent la
bonne page, **y compris après connexion** : le repli SPA (`try_files {path}
/index.html`) est évalué **après** le bloc `/api/*`, donc il ne capture jamais une
route d'API.

### Balise de mesure injectée par Caddy

Le site hôtel porte une balise `pierre-measure.js` dont la clé et l'endpoint sont
injectés par le module Caddy `templates` (`{{env "…"}}`) depuis les variables du
service Caddy. En recette locale :

```html
<script src="/pierre-measure.js"
        data-site-key="site-hotel-a-localhost"
        data-endpoint="http://app.localhost:8080/api/dashboard/collect" defer></script>
```

En préproduction, la même balise reçoit la clé du domaine pilote
(`site-hotel-pilote-hotel-ai-com`) et l'endpoint public
(`https://app-test.hotel-ai.com/api/dashboard/collect`).

> Piège connu : le module `templates` interprète `{{ … }}` **partout** dans le
> corps servi, y compris dans les **commentaires HTML**. Une accolade littérale
> non valide dans un commentaire fait échouer Caddy (HTTP 500, sortie vide) ; les
> commentaires du `index.html` du site pilote n'en contiennent donc aucune.

**Clic réel vérifié au navigateur.** Un clic « Appeler » puis un clic
« Réserver » sur `http://hotel-a.localhost:8080/` font **augmenter le compteur**
du Dashboard (`call` 4 → 5, `book` 5 → 6). L'envoi part **sans identifiant**
(`fetch(..., { credentials: "omit", keepalive: true })`) : c'est la seule forme
compatible avec le CORS ouvert (`Access-Control-Allow-Origin: *`) de la route
`POST /api/dashboard/collect`, sans jeton. Un second clic de la **même session
d'onglet** ne recompte pas — c'est la **déduplication d'idempotence** du serveur
(même `session_id`), comportement attendu.

---

## 2. Configuration préproduction — deux adresses HTTPS

```bash
export PREPROD_JWT_SECRET="$(openssl rand -hex 32)"
export PREPROD_MAIL_CREDENTIALS_KEY="$(python3 -c \
  'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export PREPROD_STALWART_RECOVERY_ADMIN="recovery:$(openssl rand -hex 24)"

docker compose -f docker-compose.yml -f docker-compose.preprod.yml up -d --build
```

- **Build React depuis un clone propre** : même service `web-build` que §1
  (image dédiée, `dist/` publié dans le volume `web_dist`), Caddy ne démarre
  qu'après succès du build. Aucun `npm run build` manuel n'est nécessaire.
- **Adresses** : `docker-compose.preprod.yml` injecte dans Caddy
  - `PIERRE_APP_ADDRESS` (défaut `app-test.hotel-ai.com`)
  - `PIERRE_HOTEL_ADDRESS` (défaut `hotel-pilote.hotel-ai.com`)
  - `PIERRE_SITE_KEY` (défaut `site-hotel-pilote-hotel-ai-com`)
  - `PIERRE_COLLECT_ENDPOINT` (défaut `https://app-test.hotel-ai.com/api/dashboard/collect`)
- **Profil public — aucune exposition directe** : l'API (`8001`) et Stalwart
  (`8090`) sont **retirés** de la publication (`ports: !override []`). Seul Caddy
  publie **80 et 443** (TCP + UDP/QUIC). L'API est jointe via `/api/*`, Stalwart
  reste interne au réseau Compose.
- **Secrets propres à la préprod** : `PREPROD_JWT_SECRET`,
  `PREPROD_MAIL_CREDENTIALS_KEY` et `PREPROD_STALWART_RECOVERY_ADMIN` sont
  **obligatoires** (arrêt de Compose avec message si absents) ; aucune valeur de
  développement (`dev-pierre-…`, `recovery:RecoveryDev123!`) n'est réutilisée.
- **Invitations publiques** : `INVITE_BASE_URL` (défaut
  `https://app-test.hotel-ai.com`) fait ouvrir les liens d'invitation sur
  l'application publique.
- Caddy obtient et **renouvelle automatiquement** les certificats Let's Encrypt
  dès que le DNS public pointe vers la machine et que 80/443 sont joignables.

Les adresses restent surchargeables au lancement, sans toucher aux fichiers
protégés :

```bash
PIERRE_APP_ADDRESS=app-test.hotel-ai.com PIERRE_HOTEL_ADDRESS=hotel-pilote.hotel-ai.com \
  docker compose -f docker-compose.yml -f docker-compose.preprod.yml up -d --build
```

> Reste à livrer **séparément** (branche dédiée) : correctif **XSS** de la réponse
> et du transfert d'e-mails, et **masquage des jetons d'invitation** dans les
> logs.

---

## 3. Valeurs DNS exactes à créer

À créer chez le gestionnaire DNS de **hotel-ai.com**. Remplacer `IP_PUBLIQUE`
par l'adresse IPv4 du serveur qui héberge la pile.

| Type | Nom (hôte) | Valeur | TTL | Rôle |
| --- | --- | --- | --- | --- |
| A | `app-test` | `IP_PUBLIQUE` | 300 | Application Pierre (HTTPS) |
| A | `hotel-pilote` | `IP_PUBLIQUE` | 300 | Site de l'hôtel pilote (HTTPS) |
| AAAA (optionnel) | `app-test` | `IPv6_PUBLIQUE` | 300 | si le serveur est en IPv6 |
| AAAA (optionnel) | `hotel-pilote` | `IPv6_PUBLIQUE` | 300 | idem |

Les noms complets à créer sont donc **`app-test.hotel-ai.com`** et
**`hotel-pilote.hotel-ai.com`** (type `A`, valeur `IP_PUBLIQUE`).

Contrôles après publication :

```bash
dig +short app-test.hotel-ai.com       # doit renvoyer IP_PUBLIQUE
dig +short hotel-pilote.hotel-ai.com   # doit renvoyer IP_PUBLIQUE
curl -I https://app-test.hotel-ai.com       # 200 + certificat valide (Let's Encrypt)
curl -I https://hotel-pilote.hotel-ai.com   # 200 + certificat valide
```

### Courrier (à publier aussi pour le test mail réel)

Le test mail entrant/sortant sur le domaine **public** exige en plus les
enregistrements du service de messagerie (non posés par ce lot — à rejouer) :

| Type | Nom | Valeur | Rôle |
| --- | --- | --- | --- |
| MX | `hotel-ai.com` (ou sous-domaine) | `mail.hotel-ai.com` (priorité 10) | réception SMTP |
| A | `mail` | `IP_PUBLIQUE` | serveur SMTP/IMAP Stalwart |
| TXT | `hotel-ai.com` | `v=spf1 mx -all` | SPF |
| TXT | `_dmarc.hotel-ai.com` | `v=DMARC1; p=quarantine; rua=mailto:admin@hotel-ai.com` | DMARC |
| TXT | `<sélecteur>._domainkey.hotel-ai.com` | clé DKIM publiée par Stalwart | DKIM |

---

## 4. Migrations 002 puis 003

Deux migrations, **dans cet ordre**, après `db/init.sql` :

| Ordre | Fichier | Contenu |
| --- | --- | --- |
| 1 | `services/api/migrations/002_dashboard_site_events.sql` | `sites` (rattache une clé de collecte à un hôtel) + `site_events` (sessions humaines). Amorçage idempotent, clé dérivée du domaine avec suffixe anti-collision (`-2`, `-3`…). |
| 2 | `services/api/migrations/003_hotel_accounts_permissions.sql` | `org_role`/`status`/`session_epoch`/`access_migrated_at`, tables `user_permissions`/`access_audit`/`invitations`/`mail_outbox`, **backfill** des accès existants (règles 1-6), **précontrôles bloquants**. |

Application (transactionnelle, lecture du SQL par l'entrée standard) :

```bash
docker exec -i hebergeur_postgres sh -c \
  'psql -v ON_ERROR_STOP=1 --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' \
  < services/api/migrations/002_dashboard_site_events.sql
docker exec -i hebergeur_postgres sh -c \
  'psql -v ON_ERROR_STOP=1 --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' \
  < services/api/migrations/003_hotel_accounts_permissions.sql
```

`-v ON_ERROR_STOP=1` interrompt au premier `SQLSTATE` non rattrapé (le `-i` de
`docker exec` fournit le flux lu par `-f -`), et `--single-transaction` fait
revenir toute la migration si une instruction échoue.

### Tests (PostgreSQL 16 réel)

Les deux migrations sont testées sur une **base neuve** et une **copie peuplée**,
avec un schéma jetable par test (aucun effet de bord, rejouable). Un serveur
PostgreSQL 16 jetable suffit :

```bash
docker run -d --rm --name pierre_pg_mig \
  -e POSTGRES_USER=admin -e POSTGRES_PASSWORD=supersecret_local \
  -e POSTGRES_DB=hebergeur_ia -p 55432:5432 postgres:16-alpine

TEST_DATABASE_URL=postgresql://admin:supersecret_local@localhost:55432/hebergeur_ia \
  python3 -m pytest services/api/tests/test_migration_002_pg.py \
                   services/api/tests/test_migration_pg.py -q
```

**Résultat observé : `15 passed`** (4 pour la 002, 11 pour la 003), dont :

- **base neuve** : un site et une organisation créés proprement ;
- **copie peuplée** : les comptes, hachés de mot de passe et rattachements
  **avant** migration sont **identiques après** (ids préservés) ;
- **rejeu** : ré-exécuter une migration ne réécrit ni les clés de site, ni les
  événements, et **préserve** les révocations et modifications faites après le
  premier passage (marqueur `access_migrated_at`) ;
- **collision de slug** : `hotel.a.localhost` → `site-hotel-a-localhost`,
  `hotel-a.localhost` → `site-hotel-a-localhost-2` (contrainte `UNIQUE` tenue).

---

## 5. Sauvegarde & restauration (PostgreSQL, boîtes Stalwart, PDF)

Deux scripts à la racine :

- `scripts/backup.sh [dossier]` — produit, sous `backups/<horodatage>/` :
  `postgres.dump` (`pg_dump --format=custom`), `stalwart_config.tgz`,
  `stalwart_data.tgz` (volumes Docker des boîtes) et `documents.tgz` (PDF), plus
  un `MANIFEST`.
- `scripts/restore.sh <dossier>` — **valide d'abord, efface ensuite**. Une phase
  **0/4 non destructive** vérifie (`pg_restore --list`, `tar tzf` sur les trois
  archives, présence des volumes cibles + `pg_isready`) **avant** tout `down`,
  tout effacement et toute écriture. Ce n'est qu'après validation que la pile est
  arrêtée, les volumes base/Stalwart/PDF remplacés, puis la pile redémarrée (sauf
  `SKIP_START=1`).

Réglages surchargeables : `COMPOSE_PROJECT_NAME`, `PG_CONTAINER`,
`DOCUMENTS_DIR`, `COMPOSE`, `SKIP_START`.

### Recette « pile jetable » (rejouée)

Sur une pile isolée (projet Compose dédié `pierre_jetable`, volumes
`${PROJET}_*`, noms de conteneurs et ports dédiés pour ne pas entrer en conflit
avec une pile déjà lancée) :

```bash
COMPOSE_PROJECT_NAME=mon-hebergeur-ia ./scripts/backup.sh /tmp/pierre_backup   # 5 artefacts
# … destruction des témoins …
COMPOSE_PROJECT_NAME=pierre_jetable \
  PG_CONTAINER=pierre_jetable_postgres \
  COMPOSE="docker compose -p pierre_jetable -f docker-compose.yml -f /tmp/disposable.yml" \
  ./scripts/restore.sh /tmp/pierre_backup
```

La phase 0/4 affiche `postgres.dump lisible`, `archives lisibles` et `cible
présente` **avant** le message d'avertissement d'arrêt. Sortie observée :

```
0/4 Validation de la sauvegarde et de la cible (avant tout effacement)
    artefacts présents
    postgres.dump lisible (pg_restore --list)
    archives lisibles (tar tzf)
    cible présente (volumes pierre_jetable_stalwart_* + PostgreSQL joignable)
⚠️  Validation OK — arrêt de la pile (volumes conservés)…
```

**Contrôle négatif** : sur une archive volontairement corrompue
(`stalwart_data.tgz` tronqué), le script **s'arrête en 0/4** (`exit 1`,
`Archive illisible : stalwart_data.tgz`) **avant** tout `down` et tout
effacement — la pile cible reste intacte.

**Résultat** : après restauration, les **trois** témoins sont retrouvés —
ligne PostgreSQL, fichier dans le volume des boîtes Stalwart (`stalwart_data`),
et PDF dans `data/documents` — et les volumes de configuration Stalwart
(`stalwart_config`) sont réécrits à l'identique.

### Recette de bout en bout sur la base restaurée

Après restauration sur la pile jetable, la recette fonctionnelle est rejouée
(API jointe par l'hôte de l'application sur le port publié de la pile jetable) :

1. **Connexion** : `POST /api/auth/login` avec un compte restauré
   (`admin@pierre-ai.fr` puis `direction@hotel-a.localhost`) renvoie `200` +
   jeton — la base restaurée est bien vivante.
2. **Vrai message restauré** : `GET /api/mail/threads?mailbox_id=24` renvoie les
   fils sauvegardés (`total = 5`, ex. `Recette pilote 20261221154837`, de
   `contact@hotel-a.localhost`) — corps et expéditeur intacts après restauration
   des volumes Stalwart.
3. **PDF restauré ouvert depuis Pierre** : `GET /api/documents/{id}/download`
   renvoie `200 application/pdf`, `799` octets, `PDF document, version 1.4, 1
   pages` — le PDF, effacé puis ré-extrait depuis `documents.tgz` (étape 3/4),
   est bien relu par l'application.

> Remarque : sur une pile **neuve**, Stalwart démarre en *mode bootstrap*
> (aucun `config.json`) tant qu'aucun compte n'a été provisionné ; les volumes
> sont alors peu peuplés. Sur une pile **provisionnée**, `config.json` et le
> magasin de données vivent bien dans `${PROJET}_stalwart_config` et
> `${PROJET}_stalwart_data`, capturés par `backup.sh`.

---

## 6. Recette du pilote

```bash
./scripts/pilot.sh
```

Le script vise l'hôtel pilote (`HOTEL_A_DOMAIN`, défaut `hotel-a.localhost`) et
dérive la clé de collecte du domaine (`SITE_KEY`, défaut
`site-hotel-a-localhost`) : sur le domaine public, poser
`HOTEL_A_DOMAIN=hotel-pilote.hotel-ai.com` fait collecter et courrier vers le
**domaine réel** de l'hôtel pilote.

**Résultat observé : `15 réussis, 0 échoués`** sur la pile locale (Caddy → FastAPI
→ PostgreSQL/Stalwart) :

1. Connexion **Admin Pierre** (`admin@pierre-ai.fr`).
2. Changement d'**hôtel A / B** (l'admin Pierre choisit l'hôtel — `org_id`).
3. **Invitation** d'un membre dans l'hôtel A puis **activation** via le lien public.
4. Accès du membre **limité à sa seule boîte** (`/api/mail/accounts` → une adresse).
5. **Clic mesuré** depuis le site de l'hôtel (collecte → visible au Dashboard).
6. **Courriel sortant** (contact@) puis **entrant** (reçu dans reservations@).
7. **Dashboard encore consultable pendant un arrêt de Stalwart** (`docker stop`).

---

## 7. Contrôles restant à rejouer sur le domaine public

- **DNS** : propagation des enregistrements A/AAAA (§3) pour `app-test.hotel-ai.com`
  et `hotel-pilote.hotel-ai.com` ; `dig` = `IP_PUBLIQUE`.
- **Certificats** : émission Let's Encrypt ; `curl -I` renvoie `200` sur
  `https://app-test.hotel-ai.com` et `https://hotel-pilote.hotel-ai.com`.
- **Courrier réel** : enregistrements MX/SPF/DKIM/DMARC (§3) puis test mail
  entrant/sortant depuis/vers une adresse externe.
- **Navigateur** : parcours complet au clic (lien direct `/dashboard`,
  `/messagerie`, `/invitation/:token` après connexion) — le clic mesuré a déjà été
  validé localement au navigateur (§1) ; le pilotage navigateur reste manuel (pas
  d'outil d'automatisation navigateur dans le projet).
