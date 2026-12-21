# Préproduction Pierre — rendre la recette reproductible

Ce document couvre la mise en préproduction de l'application Pierre et du site de
l'hôtel pilote. Il décrit **d'abord une recette locale** (reproductible sur toute
machine de développement), puis la **configuration préproduction** et les
**valeurs DNS à publier**.

Rappel AGENTS.md — trois fichiers sont protégés et **ne sont pas modifiés** par ce
lot : `.env`, `docker-compose.yml`, `db/init.sql`. Toute personnalisation passe
par des **fichiers de surcharge** Compose (`docker-compose.web.yml`,
`docker-compose.preprod.yml`) et par des **variables d'environnement** injectées
dans le Caddyfile (substitution native `{$VAR:défaut}`).

---

## 1. Recette locale reproductible

Caddy sert le **build React** (SPA) et garde `/api/*` vers FastAPI : une erreur
API reste une réponse API, jamais une page HTML.

```bash
# Depuis la racine du dépôt
cd services/web && npm run build && cd ../..        # produit services/web/dist
docker compose -f docker-compose.yml -f docker-compose.web.yml up -d
```

Deux adresses locales (`.localhost` résout vers 127.0.0.1 sans réglage DNS) :

| Adresse | Rôle |
| --- | --- |
| http://app.localhost:8080 | Application Pierre (build React + API) |
| http://hotel-a.localhost:8080 | Site de l'hôtel pilote (messagerie de mesure) |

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

---

## 2. Configuration préproduction — deux adresses HTTPS

```bash
docker compose -f docker-compose.yml -f docker-compose.preprod.yml up -d --build
```

- `docker-compose.preprod.yml` publie **80 et 443** (TCP + UDP/QUIC), monte le
  build React (`services/web/dist`) sur `/srv/app` et injecte les deux adresses
  dans Caddy :
  - `PIERRE_APP_ADDRESS` (défaut `app.pierre-ai.fr`)
  - `PIERRE_HOTEL_ADDRESS` (défaut `hotel-a.pierre-ai.fr`)
- Caddy obtient et **renouvelle automatiquement** les certificats Let's Encrypt
  dès que le DNS public pointe vers la machine et que 80/443 sont joignables.
- Les adresses sont surchargeables au lancement, sans toucher aux fichiers
  protégés :

```bash
PIERRE_APP_ADDRESS=app.pierre-ai.fr PIERRE_HOTEL_ADDRESS=hotel-a.pierre-ai.fr \
  docker compose -f docker-compose.yml -f docker-compose.preprod.yml up -d --build
```

---

## 3. Valeurs DNS à publier manuellement

À créer chez le gestionnaire DNS de **pierre-ai.fr**. Remplacer `IP_PUBLIQUE`
par l'adresse IPv4 du serveur qui héberge la pile.

| Type | Nom (hôte) | Valeur | TTL | Rôle |
| --- | --- | --- | --- | --- |
| A | `app` | `IP_PUBLIQUE` | 300 | Application Pierre (HTTPS) |
| A | `hotel-a` | `IP_PUBLIQUE` | 300 | Site de l'hôtel pilote (HTTPS) |
| AAAA (optionnel) | `app` | `IPv6_PUBLIQUE` | 300 | si le serveur est en IPv6 |
| AAAA (optionnel) | `hotel-a` | `IPv6_PUBLIQUE` | 300 | idem |

Contrôles après publication :

```bash
dig +short app.pierre-ai.fr
dig +short hotel-a.pierre-ai.fr        # doivent renvoyer IP_PUBLIQUE
curl -I https://app.pierre-ai.fr       # 200 + certificat valide (Let's Encrypt)
curl -I https://hotel-a.pierre-ai.fr   # 200 + certificat valide
```

### Courrier (à publier aussi pour le test mail réel)

Le test mail entrant/sortant sur le domaine **public** exige en plus les
enregistrements du service de messagerie (non posés par ce lot — à rejouer) :

| Type | Nom | Valeur | Rôle |
| --- | --- | --- | --- |
| MX | `pierre-ai.fr` (ou sous-domaine) | `mail.pierre-ai.fr` (priorité 10) | réception SMTP |
| A | `mail` | `IP_PUBLIQUE` | serveur SMTP/IMAP Stalwart |
| TXT | `pierre-ai.fr` | `v=spf1 mx -all` | SPF |
| TXT | `_dmarc.pierre-ai.fr` | `v=DMARC1; p=quarantine; rua=mailto:admin@pierre-ai.fr` | DMARC |
| TXT | `<sélecteur>._domainkey.pierre-ai.fr` | clé DKIM publiée par Stalwart | DKIM |

---

## 4. Migrations 002 puis 003

Deux migrations, **dans cet ordre**, après `db/init.sql` :

| Ordre | Fichier | Contenu |
| --- | --- | --- |
| 1 | `services/api/migrations/002_dashboard_site_events.sql` | `sites` (rattache une clé de collecte à un hôtel) + `site_events` (sessions humaines). Amorçage idempotent, clé dérivée du domaine avec suffixe anti-collision (`-2`, `-3`…). |
| 2 | `services/api/migrations/003_hotel_accounts_permissions.sql` | `org_role`/`status`/`session_epoch`/`access_migrated_at`, tables `user_permissions`/`access_audit`/`invitations`/`mail_outbox`, **backfill** des accès existants (règles 1-6), **précontrôles bloquants**. |

Application (transactionnelle) :

```bash
docker exec -i hebergeur_postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction' \
  < services/api/migrations/002_dashboard_site_events.sql
docker exec -i hebergeur_postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction' \
  < services/api/migrations/003_hotel_accounts_permissions.sql
```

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
- `scripts/restore.sh <dossier>` — arrête la pile, réécrit les volumes et la
  base, puis redémarre (sauf `SKIP_START=1`).

Réglages surchargeables : `COMPOSE_PROJECT_NAME`, `PG_CONTAINER`,
`DOCUMENTS_DIR`, `COMPOSE`.

### Recette « pile jetable » (rejouée)

Sur une pile isolée (projet Compose dédié, volumes `${PROJET}_*`), avec des
témoins déposés dans les trois volets :

```bash
COMPOSE_PROJECT_NAME=pierre_jetable ./scripts/backup.sh /tmp/pierre_backup   # 5 artefacts
# … destruction des témoins …
COMPOSE_PROJECT_NAME=pierre_jetable \
  COMPOSE="docker compose -p pierre_jetable -f docker-compose.yml -f /tmp/disposable.yml" \
  ./scripts/restore.sh /tmp/pierre_backup
```

**Résultat** : après restauration, les **trois** témoins sont retrouvés —
ligne PostgreSQL, fichier dans le volume des boîtes Stalwart (`stalwart_data`),
et PDF dans `data/documents` — et les volumes de configuration Stalwart
(`stalwart_config`) sont réécrits à l'identique.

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

- **DNS** : propagation des enregistrements A/AAAA (§3) ; `dig` = `IP_PUBLIQUE`.
- **Certificats** : émission Let's Encrypt ; `curl -I` renvoie `200` sur
  `https://app.pierre-ai.fr` et `https://hotel-a.pierre-ai.fr`.
- **Courrier réel** : enregistrements MX/SPF/DKIM/DMARC (§3) puis test mail
  entrant/sortant depuis/vers une adresse externe.
- **Navigateur** : parcours complet au clic (lien direct `/dashboard`,
  `/messagerie`, `/invitation/:token` après connexion) — le script pilote couvre
  déjà le niveau API ; le pilotage navigateur reste manuel (pas d'outil
  d'automatisation navigateur dans le projet).
