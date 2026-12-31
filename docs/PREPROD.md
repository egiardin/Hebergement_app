# Préproduction Pierre — rendre la recette reproductible

Ce document couvre la mise en préproduction de l'application Pierre et du site de
l'hôtel fictif. Il décrit **d'abord une recette locale reproductible depuis un
clone propre**, puis la **configuration préproduction** (secrets générés **une
fois**), les **valeurs DNS à publier** et la **restauration validée**.

Rappel AGENTS.md — trois fichiers sont protégés et **ne sont pas modifiés** par ce
lot : `.env`, `docker-compose.yml`, `db/init.sql`. Toute personnalisation passe
par des **fichiers de surcharge** Compose (`docker-compose.web.yml`,
`docker-compose.preprod.yml`) et par des **variables d'environnement** injectées
dans le Caddyfile (substitution native `{$VAR:défaut}`).

Les adresses publiques, **utilisées partout** dans ce guide, vivent sous le
domaine `pierre-ai.fr` :

| Adresse | Rôle |
| --- | --- |
| `app-test.pierre-ai.fr` | Application Pierre (SPA + API `/api/*`) — adresse de recette |
| `hotel-pilote.pierre-ai.fr` | Site de l'hôtel fictif **et** domaine de son courrier (sous-domaine de recette **dédié**) |
| `app.pierre-ai.fr` | Adresse commerciale **prévue** : hors de ce profil, rien n'est publié pour elle |

Le domaine rattaché à l'**hôtel fictif** est `hotel-pilote.pierre-ai.fr`. La clé
de collecte en découle, `site-hotel-pilote-pierre-ai-fr` (règle
`site-<domaine-en-slug>`, migration 002), et les adresses des boîtes de l'hôtel
sont en `…@hotel-pilote.pierre-ai.fr`. Le **courrier** de recette est porté par ce
**sous-domaine dédié** : la réception SMTP est sur `hotel-pilote.pierre-ai.fr`, donc
les enregistrements MX de `pierre-ai.fr` (courrier **existant**, à préserver) ne
sont **pas touchés**. Les entrées DNS seront **publiées manuellement** (§3).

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
| http://hotel-a.localhost:8080 | Site de l'hôtel (balise de mesure) |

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
(`site-hotel-pilote-pierre-ai-fr`) et l'endpoint public
(`https://app-test.pierre-ai.fr/api/dashboard/collect`).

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

### Démarrage prouvé depuis un clone propre (environnement → pilote)

Le parcours ci-dessous a été **exécuté** sur un clone neuf (`/tmp/pierre-clone/app`,
branche `feat/preprod-reproductible`, **HEAD `ef3fe4c`**), **sans** `node_modules`
ni `dist` préalables. Toute la pile est montée **hors dépôt**, avec un projet
Compose dédié, pour ne pas toucher la pile de développement :

```bash
# 1. Environnement de recette (hors dépôt) : identifiants postgres, clé de
#    chiffrement, compte de secours Stalwart, secrets préprod et identifiants du
#    pilote. Aucune valeur de développement n'est réutilisée.
#    (écrit dans .env du clone — jamais affiché)

# 2. Montage de la pile (build React inclus), projet `pierre-pilote`
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  up -d --build postgres stalwart api web-build
```

`docker compose … config` confirme les valeurs effectives : `PIERRE_APP_ADDRESS:
app-test.pierre-ai.fr`, `PIERRE_HOTEL_ADDRESS: hotel-pilote.pierre-ai.fr`,
`PIERRE_SITE_KEY: site-hotel-pilote-pierre-ai-fr`, `SMTP_PORT: "587"`,
`STALWART_ADMIN_URL: http://stalwart:8080/jmap/session` ; seules les publications
**80/443** (Caddy) et **25** (réception SMTP du sous-domaine de recette) restent,
volumes `pierre-pilote_*`.

| Étape | Preuve observée |
| --- | --- |
| **Build React** | `✔ build React publié dans le volume web_dist` ; le volume contient `index.html` + `assets/` |
| **Migrations 002 puis 003** | appliquées `exit 0` chacune, **rejouées** `exit 0` (idempotent), `grep -ci error` = `0` ; **12 tables** attendues présentes |
| **Hôtel fictif + admin** | `👤 Super-admin Pierre prêt (id=3) : admin@pierre-ai.fr` · `🏨 Hôtel Pilote prêt (id=2) : hotel-pilote.pierre-ai.fr` · `🌐 Site de collecte rattaché : site-hotel-pilote-pierre-ai-fr` · `📬 Boîte prête` ×2 (`reservation@` / `direction@hotel-pilote.pierre-ai.fr`) — liste `PILOT_MAILBOXES`, **sans `contact@`** |

Le pilote se provisionne **depuis le réseau interne** (aucun port publié), en
passant les identifiants par l'environnement — **jamais** sur la ligne de commande :

```bash
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  run --rm -T --env-from-file .env api python -m fixtures pilot
# → 🔌 Provisionnement du pilote (PostgreSQL : postgresql://pilot:***@postgres:5432/hebergeur_ia)
# → 📮 Écouteur de soumission (587, STARTTLS) créé — redémarrer Stalwart …
# → ✅ Pilote prêt — rejeu idempotent, mots de passe existants préservés

# Le relais sortant est lié au **démarrage** : on redémarre Stalwart **une fois**
# pour ouvrir 587 (voir §2 — relais sortant).
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  restart stalwart
```

Quatre garanties vérifiées sur cette même pile :

- **Refus des identifiants manquants** — sans les variables `PILOT_*` :
  `Provisionnement du pilote : identifiants propres au pilote requis (aucun mot de
  passe de développement n'est réutilisé) — manquants : PILOT_ADMIN_EMAIL,
  PILOT_ADMIN_PASSWORD, PILOT_CLIENT_EMAIL, PILOT_CLIENT_PASSWORD,
  PILOT_MAILBOX_PASSWORD`, `exit=1`.
- **Rejeu non destructif** — empreintes **inchangées** entre deux passages :
  `md5(mots de passe utilisateurs) = 6598f464fa64611a7a35ee168ee6d62a`,
  `md5(identifiants chiffrés des boîtes) = 1790f9d1e64d27f8f3223fc7fbdba07a` ;
  l'hôtel, son site et les boîtes ne sont pas recréés.
- **Chaîne PostgreSQL masquée** — toutes les traces affichent
  `postgresql://pilot:***@postgres:5432/hebergeur_ia` (`fixtures.settings.mask_dsn`),
  jamais le mot de passe.
- **Relais sortant garanti (587)** — le provisionnement crée, si absent,
  l'écouteur SMTP de **soumission** sur 587 (STARTTLS) via l'API d'administration
  Stalwart (`ensure_submission_listener`, **idempotent** : un second passage ne
  recrée rien). Sur une pile réelle : `créé => True` puis `rejeu => False` ; après
  redémarrage, `587` **écoute** et une soumission authentifiée
  (`smtplib` + `starttls` + `login`) est **acceptée** (`OK`).

La pile jetable a ensuite été retirée proprement (`docker compose -p pierre-pilote
… down -v`).

### Stalwart sur un volume neuf — sortir du *mode bootstrap* (une fois)

Sur une pile **neuve**, le volume `/etc/stalwart` est **vide** : Stalwart 1.2.4
démarre alors en **mode bootstrap** —

```
WARN Server started in bootstrap mode (server.bootstrap-mode)
     No configuration file was found. Port 8080 is open for initial setup.
```

— et le compte `STALWART_RECOVERY_ADMIN` ne peut **que lire** : toute écriture
d'administration échoue en `JMAPError: forbidden`, alors même que le conteneur est
`healthy`. **Correctif, à faire une fois** : écrire le fichier de magasin dans le
volume `stalwart_config`, puis redémarrer le service.

```bash
# Fichier de magasin RocksDb lu par Stalwart au démarrage
cat > /tmp/stalwart-config.json <<'JSON'
{"@type":"RocksDb","path":"/var/lib/stalwart/","blobSize":4096,"bufferSize":134217728,"poolWorkers":null,"cacheSize":null}
JSON
docker cp /tmp/stalwart-config.json hebergeur_stalwart:/etc/stalwart/config.json
docker restart hebergeur_stalwart
# Après redémarrage : l'administration écrit normalement (domaines, comptes).
```

Ce n'est **pas** un `while healthy` ni un simple `docker restart` qui débloquent :
c'est bien la **présence du fichier** `config.json`. Il vit ensuite dans le volume
`${PROJET}_stalwart_config`, capturé par `scripts/backup.sh` (§5).

---

## 2. Configuration préproduction — secrets générés **une fois**

```bash
export PREPROD_JWT_SECRET="$(openssl rand -hex 32)"
export PREPROD_MAIL_CREDENTIALS_KEY="$(python3 -c \
  'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export PREPROD_STALWART_RECOVERY_ADMIN="recovery:$(openssl rand -hex 24)"
export PREPROD_SMTP_USER="pierre-invitations@hotel-pilote.pierre-ai.fr"
export PREPROD_SMTP_PASSWORD="$(openssl rand -hex 24)"

docker compose -f docker-compose.yml -f docker-compose.preprod.yml up -d --build
```

- **Secrets générés une fois, puis conservés.** `PREPROD_JWT_SECRET` (signature
  des jetons), `PREPROD_MAIL_CREDENTIALS_KEY` (chiffrement Fernet des identifiants
  de boîtes) et `PREPROD_STALWART_RECOVERY_ADMIN` (compte d'administration
  Stalwart) sont **obligatoires** : Compose s'arrête avec un message si l'un
  manque. `PREPROD_STALWART_RECOVERY_ADMIN` est fourni **au conteneur Stalwart
  et à l'API** : le provisionneur de l'API (création, suspension, réactivation,
  suppression des boîtes) s'authentifie ainsi directement auprès de Stalwart. Un
  profil où cette variable manque **échoue avant** la moindre réservation de
  place. Ces valeurs se génèrent **une seule fois** et se **conservent**
  (gestionnaire de secrets) : les régénérer rend illisibles les jetons déjà émis
  et les identifiants de boîtes déjà chiffrés. Aucune valeur de développement
  (`dev-pierre-…`, `recovery:RecoveryDev123!`) n'est réutilisée. **Aucune valeur
  n'est écrite dans le dépôt** : les paramètres sont documentés ici **sans leur
  contenu**.
- **Identifiants propres au pilote** (`PILOT_ADMIN_EMAIL` / `PILOT_ADMIN_PASSWORD`,
  `PILOT_CLIENT_EMAIL` / `PILOT_CLIENT_PASSWORD`, `PILOT_MAILBOX_PASSWORD`) : **requis**
  au provisionnement ; les fixtures locales (`prepare` / `corpus` / `reset`) restent
  séparées et conservent leurs mots de passe de démonstration.
- **Liste des boîtes configurable** — `PILOT_MAILBOXES` (défaut
  `reservation:Réception,direction:Direction`) fixe les adresses **et** les noms
  affichés ; le domaine de l'hôtel (`hotel-pilote.pierre-ai.fr`) est appliqué aux
  parties locales, **sans `contact@`**. La première boîte de la liste est la boîte
  **par défaut**. Voir la commande exacte en §7.0.
- **Relais sortant Stalwart → prestataire SMTP** — `PREPROD_RELAY_HOST` (vide =
  route MX par défaut **intacte**), `PREPROD_RELAY_PORT` (défaut `587`),
  `PREPROD_RELAY_IMPLICIT_TLS` (défaut `false` = STARTTLS), `PREPROD_RELAY_USER`,
  `PREPROD_RELAY_PASSWORD_VAR` (défaut `PIERRE_RELAY_PASSWORD`),
  `PREPROD_RELAY_NAME` (défaut `brevo-hotel-pilote`, **route dédiée**) et
  `PREPROD_RELAY_DOMAINS` (CSV, vide par
  défaut). **Aucun secret dans le dépôt** : le mot de passe est lu par **Stalwart**
  dans sa **propre** variable d'environnement (`PIERRE_RELAY_PASSWORD`), renseignée
  au déploiement. Le relais n'est **pas** appliqué à **tout** le courrier distant :
  seuls les **domaines activés** (`PREPROD_RELAY_DOMAINS`) **et** un expéditeur
  **authentifié côté serveur** y sont acheminés ; la remise **locale** reste
  prioritaire et **tout autre cas** garde la règle précédente (route MX directe par
  défaut). Voir §7.4.
- **Build React depuis un clone propre** : même service `web-build` que §1
  (image dédiée, `dist/` publié dans le volume `web_dist`), Caddy ne démarre
  qu'après succès du build. Aucun `npm run build` manuel n'est nécessaire.
- **Adresses** : `docker-compose.preprod.yml` injecte dans Caddy
  - `PIERRE_APP_ADDRESS` (défaut `app-test.pierre-ai.fr`)
  - `PIERRE_HOTEL_ADDRESS` (défaut `hotel-pilote.pierre-ai.fr`)
  - `PIERRE_SITE_KEY` (défaut `site-hotel-pilote-pierre-ai-fr`)
  - `PIERRE_COLLECT_ENDPOINT` (défaut `https://app-test.pierre-ai.fr/api/dashboard/collect`)
- **Profil public — API, PostgreSQL et administration Stalwart sur le réseau
  interne.** L'API (`8001`) et l'administration Stalwart (`8090`) sont **retirés**
  de la publication (`ports: !override []`) ; PostgreSQL n'est **jamais** publié.
  Caddy publie **80 et 443** (TCP + UDP/QUIC) ; le courrier publie la **réception
  SMTP** `25` du sous-domaine de recette (`ports: !override ["25:25"]`). Le
  **relais sortant 587** et l'**administration Stalwart 8080** restent **internes**
  au réseau Compose — l'API joint le relais par `stalwart:587`, et le
  provisionnement du pilote passe par `docker compose … run` (§1), jamais par un
  port ouvert.
- **Invitations publiques — envoi réel par le relais sortant.** `INVITE_BASE_URL`
  (défaut `https://app-test.pierre-ai.fr`) fait ouvrir les liens d'invitation sur
  l'application publique ; `INVITE_MAIL_MODE=smtp` active l'**envoi réel** (au lieu
  de la boîte de capture `outbox` de développement) via le **relais SMTP sortant de
  Stalwart** : `SMTP_HOST=stalwart`, `SMTP_PORT=587`, `SMTP_STARTTLS=true`,
  `SMTP_FROM=invitations@pierre-ai.fr` (expéditeur **historique** des hôtels **non
  activés**), `SMTP_USER` / `SMTP_PASSWORD` **requis** — l'adresse du **pilote**
  `invitations@hotel-pilote.pierre-ai.fr` provient d'`INVITE_SENDER_DOMAINS`
  (voir ci-dessous et §7.7). Le relais écoute sur **587 (submission + STARTTLS)**
  à l'intérieur du réseau Compose : **aucun port 587 n'est publié sur l'hôte**.
  L'écouteur 587 est **créé par le provisionnement du pilote** (§1) — Stalwart ne
  l'ouvre pas par défaut — puis activé par un **redémarrage** de Stalwart.
- **Expéditeur d'invitation par hôtel — résolu côté serveur.** `INVITE_SENDER_DOMAINS`
  (CSV, vide par défaut) liste les domaines des hôtels **explicitement activés** :
  eux seuls envoient sous **leur** adresse
  `<INVITE_SENDER_LOCAL_PART>@<domaine>` (`INVITE_SENDER_LOCAL_PART` défaut
  `invitations` → `invitations@hotel-pilote.pierre-ai.fr`). **Tout autre hôtel**
  garde l'expéditeur **historique** (`SMTP_FROM`, défaut `invitations@pierre-ai.fr`) :
  une invitation de l'hôtel A n'est **jamais** émise sous l'identité d'un autre. Le
  choix est appliqué au **premier admin**, aux **invitations d'équipe** et aux
  **relances**, **entièrement côté serveur** (aucun champ d'expéditeur dans l'API).
  Voir §7.7.
- Caddy obtient et **renouvelle automatiquement** les certificats Let's Encrypt
  dès que le DNS public pointe vers la machine et que 80/443 sont joignables.

> **Le relais sortant 587 — état réel et correctif.** Une sonde des ports de
> Stalwart (pile réelle, `/proc/net/tcp`) ouvre **25, 443, 465, 993, 995, 4190,
> 8080** et **refuse 110, 143 et 587** : la configuration par défaut de Stalwart
> n'expose **pas** de *listener* **submission** sur 587 — elle ne fournit que
> `submissions` sur **465** (TLS implicite), que `smtplib` (`SMTP`+`starttls`) ne
> sait pas utiliser tel quel. Le provisionnement du pilote **crée donc l'écouteur
> 587** (`StalwartAdmin.ensure_submission_listener`, STARTTLS, **idempotent**),
> puis **un redémarrage de Stalwart** le rend actif (les écouteurs sont liés au
> démarrage, pas à chaud). Après redémarrage, `587` **écoute** et une soumission
> authentifiée (`contact@…` → `boite@…`) est **acceptée**. Le port reste **interne**
> au réseau Compose (aucune règle NSG, §3).

Les adresses restent surchargeables au lancement, sans toucher aux fichiers
protégés :

```bash
PIERRE_APP_ADDRESS=app-test.pierre-ai.fr PIERRE_HOTEL_ADDRESS=hotel-pilote.pierre-ai.fr \
  docker compose -f docker-compose.yml -f docker-compose.preprod.yml up -d --build
```

> Le durcissement **mail** (citation en texte échappé des e-mails reçus, anciens
> brouillons et signatures assainis, images distantes bloquées par défaut) et le
> **masquage des jetons d'invitation** dans les logs sont livrés **séparément**,
> dans leur propre branche / PR (`fix/mail-security`), pour garder ce lot lisible.

---

## 3. Valeurs DNS exactes à créer

À créer chez le gestionnaire DNS de **pierre-ai.fr** (publication **manuelle**).
Remplacer `IP_PUBLIQUE` par l'adresse IPv4 du serveur qui héberge la pile.

| Type | Nom (hôte) | Valeur | TTL | Rôle |
| --- | --- | --- | --- | --- |
| A | `app-test` | `IP_PUBLIQUE` | 300 | Application Pierre (HTTPS) |
| A | `hotel-pilote` | `IP_PUBLIQUE` | 300 | Site de l'hôtel fictif (HTTPS) |
| AAAA (optionnel) | `app-test` | `IPv6_PUBLIQUE` | 300 | si le serveur est en IPv6 |
| AAAA (optionnel) | `hotel-pilote` | `IPv6_PUBLIQUE` | 300 | idem |

Les noms complets à créer sont donc **`app-test.pierre-ai.fr`** et
**`hotel-pilote.pierre-ai.fr`** (type `A`, valeur `IP_PUBLIQUE`).

Contrôles après publication :

```bash
dig +short app-test.pierre-ai.fr       # doit renvoyer IP_PUBLIQUE
dig +short hotel-pilote.pierre-ai.fr   # doit renvoyer IP_PUBLIQUE
curl -I https://app-test.pierre-ai.fr       # 200 + certificat valide (Let's Encrypt)
curl -I https://hotel-pilote.pierre-ai.fr   # 200 + certificat valide
```

### Courrier du sous-domaine de recette (à publier aussi pour le test mail réel)

Le courrier de recette vit sur le **sous-domaine dédié**
**`hotel-pilote.pierre-ai.fr`** : sa **réception SMTP** est portée par ce
sous-domaine, donc le **courrier existant de `pierre-ai.fr`** (son MX racine) est
**préservé** — aucun enregistrement de `pierre-ai.fr` n'est modifié par ce lot.
Les enregistrements ci-dessous ne concernent **que** le sous-domaine de recette :

| Type | Nom | Valeur | Rôle |
| --- | --- | --- | --- |
| MX | `hotel-pilote.pierre-ai.fr` | `mail.hotel-pilote.pierre-ai.fr` (priorité 10) | réception SMTP du sous-domaine (**maintenue vers Stalwart**) |
| A | `mail.hotel-pilote.pierre-ai.fr` | `IP_PUBLIQUE` | serveur SMTP/IMAP Stalwart |
| TXT | `hotel-pilote.pierre-ai.fr` | `v=spf1 include:<spf-brevo> mx -all` | SPF — `include` = valeur **générée par Brevo** (**voir ci-dessous**) |
| TXT | `_dmarc.hotel-pilote.pierre-ai.fr` | valeur DMARC **générée par Brevo** (défaut `v=DMARC1; p=quarantine; rua=mailto:…`) | DMARC |
| TXT | `<sélecteur-brevo>._domainkey.hotel-pilote.pierre-ai.fr` | clé DKIM **publique générée par Brevo** | DKIM |

**Valeurs DNS : reprendre celles générées par Brevo, une par une.** Pour le
domaine `hotel-pilote.pierre-ai.fr`, la console Brevo (Senders & IP ›
Domaines › *authentifier un domaine*) génère trois enregistrements **à recopier
tels quels** dans la zone du sous-domaine — il ne s'agit **pas** de valeurs
génériques :

1. le **code d'authentification** Brevo (souvent un `TXT` de vérification à publier
   d'abord) ;
2. la clé **DKIM** publique et **son sélecteur** propres au domaine ;
3. l'`include` **SPF** que Brevo fournit pour **ce** domaine — c'est **cette**
   valeur qui remplace `<spf-brevo>` ci-dessus.

Ne **pas** ajouter d'`include` SPF générique « relais » : l'ancienne instruction
`v=spf1 include:<relais> mx -all` (un `include` indifférencié) ne correspond à
aucune valeur Brevo et est **retirée**. `mx` couvre la **réception** du
sous-domaine ; l'`include` Brevo couvre son **émission**. Le **MX du pilote reste
dirigé vers Stalwart** (`mail.hotel-pilote.pierre-ai.fr`) : Brevo n'intervient
qu'en **émission** (`587`, §7.4), jamais en réception.

**DKIM / DMARC.** Brevo **signe** le courrier du domaine : sa clé **publique** se
publie en `TXT <sélecteur-brevo>._domainkey.hotel-pilote.pierre-ai.fr` (la clé
**privée** reste chez Brevo). Publier aussi la **politique DMARC** fournie par
Brevo. L'**alignement** repose sur DKIM : un `dkim=pass` aligné satisfait DMARC
même lorsque le `Return-Path` est réécrit par le relais. Ces entrées ne concernent
**que** le sous-domaine de recette `hotel-pilote.pierre-ai.fr` : le SPF/DKIM/DMARC
de `pierre-ai.fr` (courrier **existant**) n'est **pas** modifié — l'`include` Brevo
**n'est pas** ajouté à la zone racine.

### Ports Azure nécessaires (groupe de sécurité réseau / NSG)

| Port | Protocole | Usage | Exposition |
| --- | --- | --- | --- |
| 80 | TCP | redirection HTTP → HTTPS + `http-01` Let's Encrypt | public |
| 443 | TCP | application + site (HTTPS) | public |
| 443 | UDP | HTTP/3 (QUIC) | public |
| 25 | TCP | réception SMTP du sous-domaine de recette | public |
| 587 | TCP | **relais SMTP sortant** (submission + STARTTLS) | **interne seulement** (aucune règle NSG) |
| 465 / 993 / 995 | TCP | SMTP implicite / IMAPS / POP3S (facultatif) | selon besoin |
| 4190 | TCP | ManageSieve (facultatif) | selon besoin |
| 8000 / 8080 / 5432 | TCP | API, administration Stalwart, PostgreSQL | **jamais publiés** (réseau interne Compose) |

---

## 4. Migrations 002 puis 003

Deux migrations, **dans cet ordre**, après `db/init.sql` :

| Ordre | Fichier | Contenu |
| --- | --- | --- |
| 1 | `services/api/migrations/002_dashboard_site_events.sql` | `sites` (rattache une clé de collecte à un hôtel) + `site_events` (sessions humaines). Amorçage idempotent, clé dérivée du domaine avec suffixe anti-collision (`-2`, `-3`…). |
| 2 | `services/api/migrations/003_hotel_accounts_permissions.sql` | `org_role`/`status`/`session_epoch`/`access_migrated_at`, tables `user_permissions`/`access_audit`/`invitations`/`mail_outbox`, **backfill** des accès existants (règles 1-6), **précontrôles bloquants**. |

> **Ordre important.** La migration 002 amorce les sites **des organisations déjà
> en base** : un hôtel provisionné **après** la migration n'a **aucun** site. La
> création de l'hôtel fictif et de son site passe donc par `fixtures pilot`
> (`dataset.ensure_site`), qui rattache explicitement le domaine
> `hotel-pilote.pierre-ai.fr` → `site-hotel-pilote-pierre-ai-fr`.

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
revenir toute la migration si une instruction échoue. Sur un **clone propre**, les
deux migrations ont été **appliquées puis rejouées** sans erreur (§1).

### Ordre des migrations (005 → 008)

Les migrations livrées **après** 002/003 s'appliquent **dans l'ordre croissant**
des préfixes, chacune **additive**, **idempotente** et **rejouable**
(`db/init.sql` **non** modifié) :

| Ordre | Fichier | Contenu |
| --- | --- | --- |
| 3 | `005_platform_organizations.sql` | `organizations.status`/`archived_at`, `invitations.org_role`. |
| 4 | `006_organization_mailboxes.sql` | `organizations.mailbox_quota` + `mailboxes.state` (`provisioning\|active\|suspended\|failed`) et dates. |
| 5 | `007_mailbox_operations.sql` | `mailboxes.stalwart_account_id` (**preuve de propriété**), `op_token` (**jeton d'opération**), CHECK d'état **élargi** à `suspending`. |
| 6 | `008_mailbox_permission_reference.sql` | `mailboxes.permissions_before_suspend` (**état de référence** du bloc `permissions` lu avant la première écriture distante, effacé à la réactivation). |

Application (mêmes garanties que §4 : `ON_ERROR_STOP`, `--single-transaction`,
lecture du SQL par l'entrée standard) :

```bash
for m in 005_platform_organizations 006_organization_mailboxes 007_mailbox_operations 008_mailbox_permission_reference; do
  docker exec -i hebergeur_postgres sh -c \
    'psql -v ON_ERROR_STOP=1 --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' \
    < "services/api/migrations/$m.sql"
done
```

> **Rejeu** : chaque migration est **idempotente** (`IF NOT EXISTS`, backfills
> marqués) — la rejouer ne réécrit ni les états, ni les rattachements, ni les
> mots de passe. Sur un clone propre, appliquer **puis** rejouer sort en `exit 0`
> les deux fois.

### Rapprochement des boîtes déjà en service (après 007)

La 007 laisse `stalwart_account_id` **vide** sur les boîtes **antérieures**
(fixtures, opérateur, `state = 'active'`). La commande **rejouable** ci-dessous
rétablit la **preuve de propriété** — **sans réinitialiser aucun secret** et
**sans toucher** messages, brouillons ni rattachements :

```bash
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  run --rm -T --env-from-file .env api python -m fixtures reconcile \
    --domain hotel-pilote.pierre-ai.fr
# → 🔗 Rapprochement des boîtes déjà en service (hotel-pilote.pierre-ai.fr) …
# → Bilan : N boîte(s) examinée(s), R rapprochée(s), A à traiter manuellement.
```

- **Preuve par le secret prévu**, jamais la seule adresse : le secret **déjà
  enregistré** doit **ouvrir** le compte distant pour que la preuve soit écrite.
- `--dry-run` examine **sans écrire**. `--org-id <id>` remplace `--domain` ;
  sans option, **toutes** les boîtes sans preuve sont examinées.
- Une boîte **ambiguë** (compte **tiers**, secret **illisible**, lecture en
  **échec**) est **signalée** « à traiter manuellement » et **continue de
  fonctionner**. Détails des garde-fous : §4 de `docs/API_CONTRACT.md`.

### Reprise des opérations (états explicites, identifiant prévu)

Une opération qui **parle à Stalwart** peut ne pas recevoir sa réponse (timeout,
arrêt, réponse perdue) : la base conserve un état **explicite** et **reprenable**.
**Aucune intervention SQL manuelle** n'est nécessaire.

- **Relance de la même opération** : recréer / re-suspendre / re-supprimer la
  **même** boîte **reprend** l'opération — **même réservation**, **même
  identifiant chiffré prévu** (le mot de passe de Pierre et celui de Stalwart
  restent **cohérents**), **sans** doublon ni libération indue de la place.
- **Création dont la confirmation s'est perdue** : le compte est **réellement
  créé** mais la réponse n'est pas reçue (état `failed`, réponse **502**) : la
  relance **reconnaît** le compte par **preuve vérifiable** (le secret prévu
  l'ouvre) et remet la boîte en `active` — **sans rester bloquée en 409**.
- **Suspension en cours** : un état **`suspending`** (coupure Stalwart **non
  confirmée**) se **reprend** en relançant la **même** route `suspend` ; la
  relance ne **remet pas** la boîte en service.
- **Suppression incertaine** : la **place** et les **rattachements** ne sont
  libérés **qu'après** destruction **confirmée** (ou **absence fiable**) du
  compte distant ; sinon l'état est conservé (réponse **502**) et reste
  **reprenable**. Un **compte tiers préexistant n'est jamais détruit**.

### Provisionnement — identifiant distant enregistré dès la création

`fixtures pilot` et `fixtures mailboxes` partagent le **même** chemin de
provisionnement (`app/services/mailboxes.py` + `fixtures/dataset.py`) : à la
**création** d'une boîte, l'`id` Stalwart **confirmé** par la réponse JMAP est
**immédiatement** enregistré dans `mailboxes.stalwart_account_id`. La **gestion
console** d'une boîte ainsi créée dispose donc de la **preuve de propriété**
**sans** attendre un `fixtures reconcile`.

- **Rejeu** : relancer la création de la **même** boîte conserve le **même**
  identifiant et le **même** secret (mot de passe de Pierre et de Stalwart
  cohérents) ; messages, brouillons et rattachements sont **préservés** — aucun
  compte n'est recréé.
- **`fixtures reset`** : la remise à zéro du **jeu de démonstration jetable**
  n'est plus bloquée par les boîtes provisionnées. La **suppression** d'un compte
  distant exige toujours une **preuve de propriété** (secret enregistré qui
  ouvre le compte, ou `stalwart_account_id` confirmé) : un compte **adopté** ou
  **détruit** sur la **seule égalité d'adresse** est **refusé**
  (`AccountConflict`, 409) et laissé intact.
- **Boîte de capture rejouable** (`fixtures prepare`) : la boîte de capture
  (`boite@capture.localhost`) reste **hors** de la table `mailboxes` ; sa
  **preuve d'identité** vient du **secret de capture configuré**
  (`settings.CAPTURE_PASSWORD`) — une **session JMAP** est ouverte avec ce secret
  et l'`id` obtenu est comparé au compte visé. Un rejeu **réutilise** le compte
  **confirmé** (`reset_password=False` : secret et messages **préservés**),
  **crée** le compte s'il est **absent**, et **remonte `AccountConflict` (409)**
  si un **homonyme** porte un **autre** secret (compte distant **laissé intact**).

### Permissions Stalwart — préservées après suspension et réactivation

Une **suspension** coupe trois permissions (`authenticate`, `emailReceive`,
`emailSend`) **sans** changer le **mode** du bloc `permissions` (`Inherit`,
`Merge`, `Replace`) ni les **autres** réglages du compte :

- **État de référence** : juste **avant la première écriture distante**, le bloc
  `permissions` **tel que lu** est persisté (`mailboxes.permissions_before_suspend`,
  migration 008). Une **relance** après un **timeout** ou une **réponse ambiguë**
  réutilise **ce même** état, au lieu de relire un bloc **déjà coupé** — la
  référence ne dérive donc jamais.
- **Modes traités** : un compte `Inherit` (« pas de permission personnalisée »)
  reçoit un bloc `Merge` **neuf** (rien à écraser) ; un compte `Merge` **ou**
  `Replace` est patché par **chemin**
  (`permissions/disabledPermissions/<nom>`), ce qui **préserve** le mode et les
  permissions existantes.
- **Réactivation** : Pierre ne lève **que** les coupures qu'il a **lui-même**
  ajoutées ; une permission **déjà refusée** avant la suspension **reste
  refusée**. La référence est alors **effacée**, pour que la **suspension
  suivante** reparte d'un état neuf.
- **Finalisation atomique** : après la **confirmation Stalwart** de
  l'**identifiant visé**, le passage à `active`, l'**effacement** de la
  référence et les **mises à jour locales nécessaires** (identifiants,
  `stalwart_account_id` confirmé) sont validés dans **une seule transaction
  PostgreSQL**, **sous le même `op_token`** (`PgRepo.finalize_mailbox_reactivation`,
  `WHERE id=%s AND op_token=%s`). Si la transaction **échoue**, l'état reste
  **reprenable** et la référence **intacte** (`502`) : une relance rétablit la
  boîte sans **lever** un refus `emailSend` **préexistant**.
- **Référence manquante** : une boîte héritée en `suspending`/`suspended`
  **sans** référence fiable ne déduit **pas** que Pierre a posé tous les refus
  présents ; la réactivation est **refusée** (`409`
  `REACTIVATION_REFERENCE_MISSING`, **journalisée**) et la boîte **laissée
  intacte** — les restrictions d'origine **indéterminée** sont **conservées**.
- **Gardes conservées** : le **verrou par boîte** (`pg_try_advisory_lock`), la
  **garde de propriété** (`stalwart_account_id`) et la **confirmation JMAP** sur
  l'**identifiant visé** s'appliquent à **chaque** écriture.

### Recette de conservation d'une boîte sur Stalwart 1.2.4 réel

> **Distinction réel / simulé.** Les contrôles ci-dessous sont exécutés contre des
> **services réels** — **PostgreSQL 16.16** et **Stalwart Mail Server 1.2.4**
> (pile Compose **isolée**, ports dédiés). Les tests de
> `services/api/tests/` (voir §4) restent des **simulations** en mémoire : ils
> figent les **règles**, pas le dialogue HTTP/JMAP réel. Aucun secret n'est
> reproduit ici.

La recette est **rejouable depuis le dépôt** :
[scripts/recette/lot_conservation.py](../scripts/recette/lot_conservation.py).

#### Prérequis

- une **pile Compose isolée** déjà montée sur un **réseau dédié** : **PostgreSQL 16**
  (conteneur **sain**) et **Stalwart Mail Server 1.2.4** — valeurs par défaut
  `recette-postgres-1` et réseau `recette_default` ;
- l'**image de recette** de l'API construite (`mon-hebergeur-ia-api:latest`) ;
- sur l'hôte : `docker`, `git`, et **Python 3** avec `httpx`, `psycopg2`,
  `cryptography` ;
- le **commit antérieur au lot** extractible depuis le dépôt (défaut
  `a90331ff…`, **avant** la migration 007).

#### Ressources propres à l'exécution et nettoyage

Chaque exécution tire un **identifiant unique** (`RECETTE_RUN_ID`, sinon un
`uuid` court). Toutes les ressources sont alors **propres à l'exécution** : la
**base** (`recette_conservation_<id>`), les **conteneurs** d'API (pré-lot et
courant) et le **répertoire temporaire**. **Aucune base n'est `DROP`pée** au
démarrage.

Un **contrôle préalable** vérifie qu'aucune de ces ressources n'est **déjà
occupée** : dans ce cas le script **s'arrête sans rien modifier**. Le nettoyage
(y compris après un **échec à mi-parcours**) ne retire **que** les ressources que
**cette** exécution a **effectivement créées** — et **jamais** une ressource
**préexistante**, même si l'échec survient **avant** la création des témoins.
Chaque ressource est **enregistrée dès que sa création est confirmée** : la base
et le répertoire le sont **avant** leur initialisation, et un conteneur d'API
**avant** son contrôle de santé (création et démarrage **séparés**, l'
**identifiant Docker** renvoyé servant au nettoyage). La **présence** d'un
conteneur ou d'un répertoire ne vaut donc **jamais** preuve d'appartenance.

Ce comportement est **vérifié** par des **scénarios simulés** : chaque **témoin**
porte un **nom propre à l'exécution**, est **enregistré dès sa création** et
n'est retiré **que** par le registre qui l'a créé. Sont contrôlés : la
**collision** (base, conteneur, répertoire aux **noms de l'exécution**) qui
laisse les témoins **intacts** et **ne déclenche aucune suppression** ; une
**collision précoce** qui laisse **intacts** des conteneurs et répertoires
témoins **préexistants** ; le **nettoyage sélectif** (seules les ressources
**enregistrées** partent) ; et un conteneur **réellement créé** dont le
**contrôle de santé échoue**, **retiré par le chemin normal** (registre de
l'exécution) sans ajout manuel au registre.

#### Commandes

```bash
# Depuis la racine du dépôt — la pile isolée (PostgreSQL 16 + Stalwart 1.2.4)
# doit déjà tourner. Tous les points d'entrée sont paramétrables (RECETTE_*,
# voir l'en-tête du script) ; les défauts visent la pile de recette locale.
RECETTE_PG_CONTAINER=recette-postgres-1 \
RECETTE_NETWORK=recette_default \
python3 scripts/recette/lot_conservation.py

# Rejeu avec un identifiant d'exécution imposé (noms de base/conteneurs/dossier).
RECETTE_RUN_ID=essai1 RECETTE_NETWORK=recette_default \
python3 scripts/recette/lot_conservation.py
```

Le script **crée une base dédiée**, provisionne une **boîte témoin** avec le
**code antérieur**, applique les **migrations du lot**, rejoue le
**rapprochement**, puis **nettoie** ses conteneurs ; aucun secret n'est affiché.

Le scénario rejoue la **montée en charge** du lot : une boîte créée avec la
**version antérieure** (schéma **001→006** : message **livré** par SMTP entrant et
identifié par un **`Message-ID` unique**, **brouillon** enregistré, **attribution**
à un utilisateur), puis les **migrations du lot** (**007→008**) dans l'**ordre
documenté**, un `fixtures reconcile --dry-run`, le **rapprochement réel** et son
**rejeu**. L'**état réel** de la boîte est figé **avant** les migrations
(identifiants stables, compte Stalwart, **dossier observé** du témoin, mot-clé
`$draft`) : **aucune attente figée** (total de messages, témoin supposé dans
`Junk`) n'est utilisée.

#### Codes de sortie

Le script rend un **code non nul** dès que la recette est **interrompue** ou
**incomplète** :

| Situation | Code | Bilan affiché |
| --- | --- | --- |
| Collision (ressource préexistante au nom de l'exécution) | `1` | `Stalwart réel : non exécuté` + `recette interrompue` |
| Exception / échec d'étape **après** les simulations, **avant** les contrôles Stalwart | `1` | simulations vertes + `Stalwart réel : non exécuté` |
| Contrôle **simulé** en échec | `1` | contrôle listé en échec |
| Contrôle **Stalwart réel** en échec, ou **aucun** contrôle réel (`0/0`) | `1` | `non exécuté` |
| Simulations **et** contrôles réels **tous verts** | `0` | `20/20` + `14/14` |

Des **simulations vertes ne suffisent pas** à valider un rejeu réel : un résultat
Stalwart à **`0/0`** est affiché « **non exécuté** » et rend un code non nul.
L'échec est **propagé après le nettoyage** des ressources de l'exécution.

**Échec préalable — observé.** Base `recette_conservation_fail1` rendue
**préexistante** avant l'exécution : les **témoins** de collision échouent dès
leur création, le script **s'arrête**, **`EXIT=1`**, la base préexistante reste
**intacte** ; bilan « Scénarios simulés `0/0` / Stalwart réel : **non exécuté** /
recette interrompue ».

**Échec après simulations — observé.** Commit antérieur **inexistant**
(`RECETTE_PREV_SHA=0000…`) : simulations **`16/16`**, puis « étape "extraction du
code antérieur" échouée (code `128`) », **`EXIT=1`**, bilan « Stalwart réel :
**non exécuté** » ; la base créée par l'exécution est **nettoyée**.

#### Résultat observé (rejeu réel)

**Stalwart réel — `14/14` contrôles réussis** (conservation de la boîte témoin) :

| Contrôle (Stalwart 1.2.4 + PostgreSQL 16 réel) | Attendu | Observé |
| --- | --- | --- |
| Boîte : même `id`/adresse, `active` après rapprochement | conservée | ✅ |
| Boîte rattachée au **même compte Stalwart** | inchangé | ✅ |
| **Secret d'avant migration** : ouvre toujours le **même compte** (session JMAP) | même compte | ✅ |
| Secret enregistré en base **identique** à celui d'avant migration | inchangé | ✅ |
| **Message témoin** (`Message-ID` unique) encore présent | présent | ✅ |
| Contenu du témoin (sujet, aperçu) conservé | conservé | ✅ |
| **Dossier** du témoin inchangé (comparé à l'observé **avant**) | même dossier | ✅ |
| **Même brouillon** présent (id JMAP stable) | présent | ✅ |
| Brouillon porte toujours l'état JMAP **`$draft`** | `$draft` | ✅ |
| Rattachement conservé pour le **même utilisateur** | 1 | ✅ |
| L'utilisateur ouvre la boîte via l'**API Pierre** (**sa propre session**) | 200 | ✅ |
| `fixtures reconcile --dry-run` : **aucune écriture** | aucun changement | ✅ |
| Rapprochement **réel** puis **rejeu** : même état | stable | ✅ |
| La boîte témoin fait partie des **boîtes rapprochées** | incluse | ✅ |

**Scénarios simulés — `20/20` contrôles réussis** (panne, collision, nettoyage
sélectif, secret remplacé, retrait des secrets, code de sortie) — **distincts**
des résultats Stalwart réels :

| Scénario simulé | Attendu | Observé |
| --- | --- | --- |
| Collision base/conteneur/répertoire : arrêt **sans modification** | arrêt | ✅ |
| Les témoins restent **intacts** après le contrôle en échec | intacts | ✅ |
| Un contrôle préalable en échec **ne déclenche aucune suppression** | aucune | ✅ |
| Nettoyage **sélectif** : seules les ressources **enregistrées** sont retirées | sélectif | ✅ |
| Collision **précoce** : conteneurs et répertoires témoins **préexistants** intacts | intacts | ✅ |
| Conteneur **réellement créé** dont la **santé échoue** : nettoyé par le **chemin normal** | nettoyé | ✅ |
| Échec volontaire : nom d'étape et **code de sortie** conservés | lisibles | ✅ |
| Secret **factice** (URL, `stdout`, `stderr`) **absent** de l'erreur et de la trace | retiré | ✅ |
| Diagnostic lisible masquant la valeur sensible (`***`) | masqué | ✅ |
| **Sortie longue** : nom d'étape et code de sortie conservés | lisibles | ✅ |
| Secret **à cheval** sur la troncature : **aucun fragment** dans le diagnostic ni la trace | retiré | ✅ |
| Échec au contrôle préalable (simulations vertes seules) : **code non nul** | non nul | ✅ |
| Recette **interrompue** après simulations vertes : **code non nul** | non nul | ✅ |
| Contrôle **Stalwart réel** en échec : **code non nul** | non nul | ✅ |
| Simulations vertes **et** contrôles réels verts : **code nul** | nul | ✅ |
| Résultat Stalwart à **`0/0`** affiché « **non exécuté** » | non exécuté | ✅ |
| Boîte jetable : le **secret initial** ouvre le compte | ouvre | ✅ |
| Simulation : le secret du compte est **remplacé** | remplacé | ✅ |
| Le **nouveau** secret ouvre le **même** compte | même compte | ✅ |
| Le **secret initial** n'ouvre plus → la recette **échouerait** (détection correcte) | détecté | ✅ |

#### Autres comportements réels observés (autres recettes du lot)

Pendant la suspension, le **message entrant n'est pas remis** (le MTA accuse
`250` au `RCPT` mais la livraison est bloquée par `emailReceive`) : la preuve
retenue est l'**absence du sujet** dans la boîte (`Email/query`), pas un code de
refus — un rejet d'`authenticate` côté JMAP **ne validerait pas** à lui seul le
cas de la connexion **déjà ouverte**.

L'**échec PostgreSQL** de finalisation est injecté **au point exact** — après le
retour de Stalwart, **avant** le `COMMIT` — par un **déclencheur**
`BEFORE UPDATE ON mailboxes` levé sur la **transition** vers `active`, piloté par
une table `recette_fault` (interrupteur). Il est ensuite **retiré** pour rejouer
la relance. Les **pannes injectées** (ce déclencheur, le `monkeypatch` de
`finalize_mailbox_reactivation` dans `test_migration_pg.py`) sont donc
**distinguées** des **comportements réellement observés** sur Stalwart (refus de
soumission SMTP, rétablissement de la réception).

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

**Résultat observé : `16 passed`** (4 pour la 002, 12 pour la 003), dont :

- **base neuve** : un site et une organisation créés proprement ;
- **provisionnement du pilote après 002/003** : la **direction** du pilote est
  créée **admin de son hôtel** et accède au **Dashboard**, à **« Gérer mon
  hôtel »** et à **ses boîtes** (rattachements explicites) ; ces droits **restent
  corrects au rejeu de 003** (le backfill ne reprend pas un compte né après la
  bascule) — droits **dérivés du rôle**, `user_permissions` vide ;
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

> Remarque : sur une pile **neuve**, Stalwart démarre en *mode bootstrap* tant que
> son volume `/etc/stalwart` est vide (§1) ; les volumes sont alors peu peuplés.
> Sur une pile **provisionnée**, `config.json` et le magasin de données vivent bien
> dans `${PROJET}_stalwart_config` et `${PROJET}_stalwart_data`, capturés par
> `backup.sh`.

---

## 6. Recette du pilote

```bash
./scripts/pilot.sh
```

Le script vise l'hôtel fictif (`HOTEL_A_DOMAIN`, défaut `hotel-a.localhost`) et
dérive la clé de collecte du domaine (`SITE_KEY`, défaut
`site-hotel-a-localhost`) : sur le domaine public, poser
`HOTEL_A_DOMAIN=hotel-pilote.pierre-ai.fr` fait collecter et courrier vers le
**domaine réel** de l'hôtel fictif.

**Résultat observé : `15 réussis, 0 échoués`** sur la pile locale (Caddy → FastAPI
→ PostgreSQL/Stalwart) :

1. Connexion **Admin Pierre** (`admin@pierre-ai.fr`).
2. Changement d'**hôtel A / B** (l'admin Pierre choisit l'hôtel — `org_id`).
3. **Invitation** d'un membre dans l'hôtel A puis **activation** via le lien public.
4. Accès du membre **limité à sa seule boîte** (`/api/mail/accounts` → une adresse).
5. **Clic mesuré** depuis le site de l'hôtel (collecte → visible au Dashboard).
6. **Courriel sortant** (contact@) puis **entrant** (reçu dans reservations@).
7. **Dashboard encore consultable pendant un arrêt de Stalwart** (`docker stop`).

> **Provisionnement du pilote — la direction est admin d'hôtel.** `fixtures pilot`
> crée le premier compte du pilote (« direction ») en **admin de son hôtel** et lui
> **rattache explicitement ses boîtes** : sans cela, le compte restait un **membre**
> avec **zéro** permission, **zéro** boîte et **aucune** page d'arrivée — un
> identifiant sans accès. Le test « base neuve » de §4 fige ce comportement
> (Dashboard + « Gérer mon hôtel » + ses boîtes, stables au rejeu de 003).

---

## 7. Courrier pilote — commande exacte et preuve sur le sous-domaine de recette

Cette section fournit la **commande Compose exacte** du mail pilote (**réception
25** + **relais sortant 587**) et une **procédure de preuve reproductible** : une
boîte **externe** reçoit l'**invitation**, puis un **aller-retour** de courrier
external ↔ boîte de l'hôtel est établi. La preuve se joue **sur la préproduction
Azure**, une fois les enregistrements DNS/MX publiés (§3) et le port **25** ouvert
au NSG.

### 7.0 Liste de boîtes configurable — commande exacte

Les boîtes du pilote ne sont **pas figées** : elles se saisissent dans
`PILOT_MAILBOXES`, « `adresse[:Nom affiché], ...` ». Le **domaine de l'hôtel** est
appliqué aux parties locales (`reservation` → `reservation@hotel-pilote.pierre-ai.fr`),
le **nom affiché** suit `:` (défaut : partie locale capitalisée), les adresses sont
**validées** (même règle que l'API) et un **doublon** est **refusé**. La **première**
boîte de la liste est la boîte **par défaut**. Aucune `contact@` n'est ajoutée.

**Exemple de liste de boîtes** (la recette démarre sur ces deux adresses) :

```bash
export PILOT_MAILBOXES="reservation:Réception,direction:Direction"
```

**Commande 1 — préparation d'un hôtel** (crée les boîtes demandées). C'est la
commande de §7.1, avec `PILOT_MAILBOXES` positionnée au préalable :

```bash
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  run --rm -T --env-from-file .env api python -m fixtures pilot
# → 📬 Boîte prête (id=…) : reservation@hotel-pilote.pierre-ai.fr
# → 📬 Boîte prête (id=…) : direction@hotel-pilote.pierre-ai.fr
# → 🔑 Direction admin d'hôtel (id=…) : 2 boîte(s) rattachée(s) — Dashboard, « Gérer mon hôtel » et messagerie ouverts
```

**Commande 2 — ajouter une boîte à un hôtel existant** (`fixtures mailboxes`) :
elle **crée la boîte dans Stalwart** et la **rattache au bon hôtel** dans Pierre,
**sans ouvrir aucun droit** — la boîte devient **disponible pour attribution**
depuis Pierre :

```bash
# Après mise en service : ajouter seminaires@. Le domaine de l'hôtel est appliqué.
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  run --rm -T --env-from-file .env api python -m fixtures mailboxes \
    --domain hotel-pilote.pierre-ai.fr \
    --mailboxes "seminaires:Séminaires"
# → 📬 Boîte prête (id=…) : seminaires@hotel-pilote.pierre-ai.fr
```

**Garanties de la commande d'ajout** (identiques à celles du provisionnement) :

- **rejouable** : un second passage **ne crée pas de doublon** (l'`INSERT … ON
  CONFLICT (address)` met à jour la fiche, ne duplique pas) et **rend le même
  identifiant** ;
- **non destructive** : le **mot de passe** d'une boîte **déjà en service** n'est
  **jamais** réécrit (`ensure_account(reset_password=False)`) et les **identifiants
  chiffrés** ne sont posés que s'ils manquent
  (`set_credentials(only_if_missing=True)`) ;
- **bornée à un hôtel** : une adresse déjà rattachée à **un autre** hôtel est
  **refusée** (`La boîte « … » est déjà rattachée à un autre hôtel … rattachement
  refusé.`) au lieu d'être déplacée silencieusement ;
- **aucun droit ouvert** : ni la direction, ni les membres ne reçoivent la nouvelle
  boîte — elle se donne **depuis Pierre** (voir §7.5, étape E).

**Ce que la commande ne fait pas** : elle n'attribue **aucun** accès. Dans Pierre,
un **rejeu** du provisionnement **préserve** les mots de passe, les **droits
modifiés** (une boîte retirée de la direction reste retirée : le marqueur
`access_migrated_at` signe un compte déjà provisionné) et les boîtes déjà créées.

### 7.1 Commande Compose exacte — réception 25 + relais sortant 587

```bash
# Depuis la racine du dépôt, sur la machine de préproduction.
# 1) Pile préproduction : Caddy publie 80/443, Stalwart publie la réception SMTP 25
#    du sous-domaine de recette ; API, PostgreSQL et administration Stalwart internes.
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  up -d --build

# 2) Provisionnement du pilote : hôtel fictif + ses boîtes + la direction « admin
#    d'hôtel » (Dashboard, « Gérer mon hôtel », ses boîtes) et création **idempotente**
#    de l'écouteur de soumission 587 (STARTTLS). Les identifiants passent par
#    l'environnement — jamais sur la ligne de commande.
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  run --rm -T --env-from-file .env api python -m fixtures pilot
# → 🔑 Direction admin d'hôtel (id=…) : 2 boîte(s) rattachée(s) — Dashboard, « Gérer mon hôtel » et messagerie ouverts
# → 📮 Écouteur de soumission (587, STARTTLS) créé — redémarrer Stalwart …
# → ✅ Pilote prêt — rejeu idempotent, mots de passe existants préservés

# 3) Les écouteurs SMTP sont liés au **démarrage** : un redémarrage active le 587.
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  restart stalwart
```

Contrôle des **publications** (attendu : Caddy `80/443`, Stalwart `25` ; API,
PostgreSQL et administration Stalwart **sans port publié**) :

```bash
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  ps --format 'table {{.Service}}\t{{.Ports}}'
# caddy    0.0.0.0:80->80/tcp, 0.0.0.0:443->443/tcp, 0.0.0.0:443->443/udp
# stalwart 0.0.0.0:25->25/tcp
# api / postgres / web-build : (aucun port)

# Réception joignable depuis l'extérieur, relais **non** publié (interne au Compose) :
nc -zv "$IP_PUBLIQUE" 25      # succeeded
nc -zv "$IP_PUBLIQUE" 587     # refusé / expiré — attendu (587 reste interne)
```

### 7.2 Preuve 1 — une boîte **externe** reçoit l'invitation

`ORG_ID` est l'identifiant de l'hôtel fictif journalisé au provisionnement
(`🏨 Hôtel Pilote prêt (id=…)`) ; `PILOT_ADMIN_PASSWORD` vient du `.env` (§2).
Ces commandes suivent la checklist **A → E** (§7.5) : le **jeton Admin Pierre**
sélectionne l'hôtel, on y **retrouve l'ID de `reservation@`**, puis on crée
l'invitation vers une **adresse externe** fournie par le demandeur.

```bash
BASE=https://app-test.pierre-ai.fr

# Jeton Admin Pierre (identifiants du pilote, jamais affichés).
TOKEN=$(curl -fsS -X POST "$BASE/api/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@pierre-ai.fr","password":"'"$PILOT_ADMIN_PASSWORD"'"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# Vue de l'hôtel : boîtes et membres (récupérer ORG_ID et l'id de reservation@).
curl -fsS "$BASE/api/hotel?org_id=$ORG_ID" -H "Authorization: Bearer $TOKEN" \
  | python3 -m json.tool

# ID de la boîte de l'hôtel qui reçoit l'invitation (reservation@…).
RESERVATION_ID=$(curl -fsS "$BASE/api/hotel?org_id=$ORG_ID" \
  -H "Authorization: Bearer $TOKEN" \
  | python3 -c 'import sys,json
boxes=json.load(sys.stdin)["mailboxes"]
print(next(b["id"] for b in boxes if b["address"].startswith("reservation@")))')
```

Invitation envoyée vers une adresse **hors `pierre-ai.fr`** (le sous-domaine de
recette n'écrit **que** vers le relais sortant, jamais vers sa propre boîte) ;
l'invité ne reçoit **que `reservation@`**, avec `mail.read` + `mail.send` :

```bash
EXTERNAL=recette-externe@…   # adresse externe fournie par le demandeur
curl -fsS -X POST "$BASE/api/hotel/invitations?org_id=$ORG_ID" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"email":"'"$EXTERNAL"'","full_name":"Recette externe",
       "permissions":["mail.read","mail.send"],"mailbox_ids":['"$RESERVATION_ID"']}' \
  | python3 -m json.tool
```

Sortie attendue (201) — `delivery.channel == "smtp"` et `delivery.status == "sent"`
prouvent que le **relais sortant 587** a **accepté** le message (`outbox` =
capture locale, `failed` = échec relayé dans `delivery.error`) :

```json
{
  "id": 7,
  "email": "recette-externe@…",
  "state": "pending",
  "delivery_status": "sent",
  "delivery_error": null,
  "delivery": { "channel": "smtp", "status": "sent",
                "recipient": "recette-externe@…", "error": null },
  "invitation_url": "https://app-test.pierre-ai.fr/invitation/<jeton masqué>"
}
```

> Le **lien d'invitation** et le **jeton** ne sont **jamais restitués en clair** :
> ils s'obtiennent depuis la **boîte externe** qui reçoit le message.

**Identité d'invitation (trajet Pierre → Stalwart).** L'envoi est **authentifié sur
le relais interne** par `SMTP_USER` (compte du relais, §2) et expédie avec
`SMTP_FROM` (`invitations@hotel-pilote.pierre-ai.fr`). Stalwart n'autorise un
compte à envoyer que sous une **identité qui lui appartient** : à vérifier, avant
la recette, que `SMTP_FROM` est bien une **adresse autorisée du compte `SMTP_USER`**
(sinon la soumission est refusée — `identityMissing`/`forbidden`) et que le
`listener` **587 (submission + STARTTLS)** est bien actif (§2, redémarrage). Le
**lien** reçu ouvre l'application publique (`INVITE_BASE_URL`) :
`https://app-test.pierre-ai.fr/invitation/<jeton>`.

**Réception côté boîte externe** : le message arrive depuis
`invitations@hotel-pilote.pierre-ai.fr`, objet « Invitation à Pierre », avec le
lien `invitation_url`. Preuve = message ouvert dans la boîte externe, en-têtes
d'origine montrant les validations d'authentification :

```
Return-Path: <invitations@hotel-pilote.pierre-ai.fr>
Authentication-Results: mx.…; spf=pass …; dkim=pass …; dmarc=pass …
```

### 7.3 Preuve 2 — lire et répondre **depuis `reservation@`** (membre)

**Activation + jeton de membre distinct.** Le lien reçu ouvre
`app-test.pierre-ai.fr/invitation/<jeton>` ; l'activation
(`POST /api/invitations/<jeton>/accept`) **consomme le jeton** et **renvoie un
`access_token` propre au membre** — **distinct** du jeton Admin Pierre. Toute la
suite (§7.3) se joue avec **ce jeton de membre**, **jamais** avec le jeton admin.

```bash
# Activation : choisir le mot de passe du membre, récupérer son jeton.
# (Le jeton d'invitation et le lien complet ne sont jamais restitués.)
INVITE_TOKEN=<jeton de l'invitation, hors restitution>
MEMBER_TOKEN=$(curl -fsS -X POST "$BASE/api/invitations/$INVITE_TOKEN/accept" \
  -H 'Content-Type: application/json' \
  -d '{"password":"'"$RECETTE_MEMBER_PASSWORD"'","full_name":"Recette externe"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# Le membre ne voit QUE la boîte qui lui est attribuée : reservation@.
curl -fsS "$BASE/api/mail/accounts" -H "Authorization: Bearer $MEMBER_TOKEN" \
  | python3 -m json.tool
# → une seule adresse : reservation@hotel-pilote.pierre-ai.fr
```

**Entrant** : depuis la boîte externe, écrire à
`reservation@hotel-pilote.pierre-ai.fr` (nom dans l'objet : `Recette externe`), puis
vérifier la réception côté hôtel **avec le jeton du membre**.

```bash
MAILBOX_ID=$RESERVATION_ID   # id de reservation@hotel-pilote.pierre-ai.fr

curl -fsS "$BASE/api/mail/threads?mailbox_id=$MAILBOX_ID&q=Recette%20externe" \
  -H "Authorization: Bearer $MEMBER_TOKEN" | python3 -m json.tool
# → {"total": 1, "items": [{"from": {"email": "<adresse externe>"}, "subject": "Recette externe", …}], "unavailable": []}
```

**Sortant** — réponse **depuis `reservation@`** vers la boîte externe avec le
**jeton du membre** (`client_key` = clé d'idempotence, obligatoire) :

```bash
curl -fsS -X POST "$BASE/api/mail/send" \
  -H "Authorization: Bearer $MEMBER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"mailbox_id":'"$MAILBOX_ID"',"to":["'"$EXTERNAL"'"],
       "subject":"Re: Recette externe","html_body":"<p>Retour pilote</p>",
       "client_key":"'"$(uuidgen)"'"}' | python3 -m json.tool
# → 201 {"message_id": "m2", "status": "accepted"}
```

**Cloisonnement — `direction@` refusée au membre.** Le membre n'a que
`reservation@` : toute boîte **non rattachée** à l'appelant renvoie **404**
(jamais 403, aucune fuite d'existence) :

```bash
DIRECTION_ID=$(curl -fsS "$BASE/api/hotel?org_id=$ORG_ID" \
  -H "Authorization: Bearer $TOKEN" \
  | python3 -c 'import sys,json
boxes=json.load(sys.stdin)["mailboxes"]
print(next(b["id"] for b in boxes if b["address"].startswith("direction@")))')

curl -sS -o /dev/null -w '%{http_code}\n' \
  "$BASE/api/mail/threads?mailbox_id=$DIRECTION_ID" \
  -H "Authorization: Bearer $MEMBER_TOKEN"
# → 404  (réservation : le membre ne voit que reservation@)
```

> `status: accepted` est un **contrôle intermédiaire** : il prouve que Stalwart a
> **accepté** la soumission, pas que la boîte externe a **reçu** le message. La
> **preuve finale** est le message **reçu dans la boîte externe** (§7.6, étape D).

**Réception côté boîte externe** : la réponse arrive depuis
`reservation@hotel-pilote.pierre-ai.fr`. L'aller-retour est alors établi dans les
deux sens sur le sous-domaine de recette — l'entrant par la **réception 25**
(§7.1), le sortant par le **relais sortant** vers le prestataire SMTP (§7.4).

### 7.4 Relais sortant Stalwart → prestataire SMTP — champs à renseigner

Le trajet **Stalwart → boîte externe** passe par le **prestataire SMTP authentifié**
retenu. Le provisionnement du pilote **crée la route `Relay`** et **sélectionne**
cette route pour le courrier **distant des domaines activés**
(`PREPROD_RELAY_DOMAINS`) dont l'expéditeur est **authentifié côté serveur** ; le
courrier **local** reste remis dans les boîtes du serveur, et **tout le reste** garde
la règle précédente (MX direct) — `StalwartAdmin.ensure_outbound_relay`,
**idempotent**. **Aucune valeur de secret n'est affichée ici** : renseigner les
variables dans `PATH_TO_ENV` sur la **machine serveur** (§2), jamais dans le dépôt.

| Champ (variable) | À renseigner | Exemple / défaut |
| --- | --- | --- |
| **Hôte du prestataire** (`PREPROD_RELAY_HOST`) | nom DNS / IP du serveur SMTP du prestataire | *(vide = route MX par défaut intacte)* |
| **Port** (`PREPROD_RELAY_PORT`) | port SMTP authentifié du prestataire | `587` |
| **TLS implicite** (`PREPROD_RELAY_IMPLICIT_TLS`) | `false` = STARTTLS (587), `true` = TLS implicite (465) | `false` |
| **Utilisateur SMTP** (`PREPROD_RELAY_USER`) | identifiant du relais fourni par le prestataire | — |
| **Mot de passe — variable** (`PREPROD_RELAY_PASSWORD_VAR`) | **nom** de la variable d'environnement lue par Stalwart | `PIERRE_RELAY_PASSWORD` |
| **Nom de la route** (`PREPROD_RELAY_NAME`) | nom de la route `Relay` côté Stalwart (**route dédiée** au pilote) | `brevo-hotel-pilote` |
| **Domaines relayés** (`PREPROD_RELAY_DOMAINS`) | domaines dont le courrier distant passe par le prestataire (CSV) | `hotel-pilote.pierre-ai.fr` (**vide = aucun relais**) |

> **Nom de route réservé — pas de collision silencieuse.** La route créée par le
> provisionnement est **dédiée** au pilote : elle porte une `description` de gestion
> (`pierre:managed-outbound-relay`) qui l'**identifie** — le nom **seul** ne suffit
> **pas**. **Avant tout `/set`** (route ou stratégie sortante), le provisionnement
> vérifie que le nom demandé est **libre** :
> - **nom libre** → la route dédiée est **créée**, puis les branches Brevo activées ;
> - **route reconnue** comme la route gérée (elle porte la `description` de gestion)
>   → **réutilisée idempotemment** (réglages réécrits sans recréer la route ni
>   renvoyer `name`, **en lecture seule** chez Stalwart) ;
> - **route tierce ou provenance ambiguë** (nom déjà pris **sans** la `description`
>   de gestion) → l'activation **s'arrête avant toute écriture** sur une erreur qui
>   **nomme la collision** (`RelayNameConflict`) : la route homonyme et la stratégie
>   sortante restent **intactes**. Une règle de l'opérateur qui pointerait vers cette
>   route **garde donc sa destination** — son courrier **ne part pas** vers Brevo.
>
> Si la création est **refusée** parce que le nom a été pris **entre la lecture et
> l'écriture**, l'erreur est **conservée** et la route existante reste intacte.

Deux secrets **côté serveur** (jamais dans le dépôt) :

1. `PREPROD_RELAY_PASSWORD_VAR` → identifie **quelle** variable Stalwart lira ;
2. cette variable (par défaut `PIERRE_RELAY_PASSWORD`) → porte la **valeur** du mot
   de passe du relais, injectée dans l'environnement du **service Stalwart**.
   Stalwart la lit à l'usage (`SecretKey: EnvironmentVariable`) ; le mot de passe
   **ne transite ni par le provisionnement ni par les journaux**.

**Commande Compose effective — transmettre le secret à Stalwart.** Le **nom**
référencé par la route (variable 1) est **exactement** le **nom injecté** dans le
service **Stalwart** (`PIERRE_RELAY_PASSWORD` par défaut) : les deux viennent du
**même réglage** (`PREPROD_RELAY_PASSWORD_VAR`). La **valeur** vit dans
`PATH_TO_ENV` (hors dépôt) ; le **provisionnement** transmet la **référence** au
nom du secret, Compose injecte la **valeur** sous ce nom :

```bash
# PATH_TO_ENV = fichier d'environnement de la préproduction (hors dépôt).
# 1) valeur du mot de passe du relais sortant (jamais affichée) :
export PREPROD_RELAY_PASSWORD='…'
# 2) (facultatif) nom du secret référencé par la route — aligné sur l'injection :
export PREPROD_RELAY_PASSWORD_VAR=PIERRE_RELAY_PASSWORD

# 3) Démarrage qui transmet EFFECTIVEMENT le secret au conteneur Stalwart :
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  up -d --build

# 4) Preuve de PRÉSENCE, sans sa valeur :
docker compose -p pierre-pilote \
  -f docker-compose.yml -f docker-compose.preprod.yml \
  exec -T stalwart sh -lc 'test -n "$PIERRE_RELAY_PASSWORD" && echo "PIERRE_RELAY_PASSWORD: présent"'
# → PIERRE_RELAY_PASSWORD: présent
```

Compose **exige** la variable : sans `PREPROD_RELAY_PASSWORD`, le démarrage du
**profil pilote** s'arrête sur
`Définir PREPROD_RELAY_PASSWORD (secret du relais sortant) pour la préproduction`.
Le **provisionnement** complète ce garde-fou : un relais configuré
(`PREPROD_RELAY_HOST` non vide) mais un identifiant manquant (`PREPROD_RELAY_USER`
ou le nom du secret) s'arrête **avant toute écriture** —
`Relais sortant configuré (…) mais identifiants manquants — manquants : …` — : la
route n'est **jamais** déclarée utilisable à tort. Un relais **non** configuré
(`PREPROD_RELAY_HOST` vide, recette **locale** sans relais) laisse la route MX par
défaut **intacte**.

**Les deux trajets réellement utilisés par la préprod** — à ne pas confondre :

1. **API → Stalwart (interne, `587`) → Brevo** — *invitations*. L'API (`SMTP_HOST=stalwart`,
   `SMTP_PORT=587`, `SMTP_STARTTLS=true`) ouvre une session **STARTTLS** vers Stalwart,
   s'authentifie (`SMTP_USER`/`SMTP_PASSWORD`), puis Stalwart **router** le message
   distant vers **Brevo** par la route `Relay` (§2, `PREPROD_RELAY_DOMAINS`). Seul le
   **premier** saut est fait par l'API ; le second est fait par Stalwart.
2. **Stalwart → Brevo (`587`, sortant authentifié)** — *courrier des boîtes du pilote*
   (`reservation@`, `direction@`, …). Stalwart ouvre une session **STARTTLS** vers
   `smtp-relay.brevo.com:587` avec le secret du relais (`PIERRE_RELAY_PASSWORD`) et
   remet le message distant à Brevo.

Le trajet **25 entrant** (`Internet → Stalwart`) reste **indépendant** : il porte la
**réception** du sous-domaine (§7.1) et ne passe **jamais** par Brevo.

**STARTTLS : certificat ET nom d'hôte validés, sur les deux trajets.** Pour les deux
sauts ci-dessus, la validation **n'est pas désactivée** :

- **API → Stalwart** : `mailer.starttls_context()` construit un contexte
  `ssl.create_default_context()` — `CERT_REQUIRED` **et** `check_hostname=True` par
  défaut. L'API vérifie donc le **certificat** présenté par Stalwart **et** que son
  **nom** couvre bien l'hôte utilisé (`SMTP_HOST=stalwart`). Un certificat auto-signé
  ou un nom non couvert fait **échouer** l'envoi (jamais de repli silencieux en
  clair) : c'est le comportement attendu, à confirmer en recette.
- **Stalwart → Brevo** : Stalwart valide de même le certificat **et** le nom
  `smtp-relay.brevo.com` sur la session `587` (Brevo présente un certificat valide
  pour ce nom). Une erreur de nom/hôte ou un certificat non couvert laisse le message
  **en file** (§7.6), avec le code SMTP correspondant.

> **À vérifier en recette (bloquant si absent).** Sur la pile de test, contrôler le
> **nom présenté par Stalwart** sur `587` contre `SMTP_HOST` : si le certificat
> présenté **ne couvre pas** ce nom, la règle est de **corriger le nom** (et, si
> besoin, le certificat de la pile de test) **sans désactiver la validation** — jamais
> `check_hostname=False` ni `CERT_NONE`. Consigner ici le résultat des deux
> vérifications (`openssl s_client -starttls smtp -connect stalwart:587` côté interne,
> et `-connect smtp-relay.brevo.com:587` côté Brevo).
>
> **Résultat de recette — trajet API → Stalwart `587` (pile isolée, validé).** Pile de
> test : PostgreSQL 16 + **Stalwart réel** + **API du dépôt**. Le nom résolu en interne
> est **`stalwart`** ; le certificat de la pile **couvre `stalwart`** et son **AC de
> recette** est approuvée par le processus API (`SSL_CERT_FILE`) — la validation
> **reste active** (aucun `CERT_NONE`/`check_hostname=False`). Constaté depuis le
> **conteneur API** :
> - **Sonde STARTTLS** : `EHLO` annonce `starttls` ; `STARTTLS` → **`220 2.0.0 Ready
>   to start TLS`** ; handshake `ssl.create_default_context(cafile=<AC recette>)`
>   **réussi** ⇒ **chaîne *et* nom `stalwart`** validés ; session suivante en
>   **`TLSv1_3`** (`tls.handshake` dans le journal Stalwart).
> - **Chemin réel du mailer** (`mailer.deliver`, `INVITE_MAIL_MODE=smtp`,
>   `SMTP_HOST=stalwart`, `SMTP_PORT=587`, `SMTP_STARTTLS=true`,
>   `SMTP_USER=invitations@hotel-pilote.pierre-ai.fr`) : **authentification réussie**
>   (`auth.success`, `accountName = "invitations@hotel-pilote.pierre-ai.fr"`), message
>   **soumis** puis **ingéré localement** (`message-ingest.ham`, `queueName = "local"`
>   vers `direction@hotel-pilote.pierre-ai.fr`) ⇒ `status: sent`.
> - **Permission d'expédition** : un `From` **non autorisé** (`intrus@pirate.test`) est
>   **refusé** — **`501 5.5.4 You are not allowed to send from this address.`** ⇒ le
>   compte ne peut **pas** usurper une autre adresse ; l'`invitations@…` est bien
>   **autorisée**.
>
> **Trajet Stalwart → Brevo `587`.** `smtp-relay.brevo.com:587` est **joignable** depuis
> la pile de test ; la validation **certificat + nom** y est vérifiée (cf. §7.7). La
> livraison **réelle** vers Gmail/Outlook n'a **pas** pu être confirmée : **prérequis
> absents** (cf. §7.7, « Résultat de recette — Gmail/Outlook »).

Le prestataire doit **autoriser** : les **expéditeurs d'invitation**
(`invitations@hotel-pilote.pierre-ai.fr`) **et** les **adresses des boîtes du
pilote** (`reservation@`, `direction@`, …) en `From`/`Return-Path`. Une fois le
relais posé, un **courrier distant d'un domaine activé** (`PREPROD_RELAY_DOMAINS`,
expéditeur authentifié) doit ressortir par le prestataire : la route `Relay` prend
alors le pas sur la remise MX directe — **et seulement dans ce cas**.

### 7.5 Recette rejouée (A → E)

À jouer **dans cet ordre** sur la préproduction, après §7.1 (et §7.4 pour le
sortant). Chaque étape : **résultat observé** + **preuve** (aucun secret, aucun
lien d'invitation en clair dans la restitution).

- **A. Provisionner `reservation@` et `direction@`** — `fixtures pilot`
  (`PILOT_MAILBOXES="reservation:Réception,direction:Direction"`). **Contrôle** : se
  connecter avec le compte **direction** — il voit le **Dashboard** et **les boîtes
  qui lui sont attribuées** (`GET /api/mail/accounts` → `reservation@`, `direction@`).
- **B. Invitation vers une boîte externe** — avec le **jeton Admin Pierre**,
  `POST /api/hotel/invitations?org_id=…` pour une adresse **externe** fournie, en
  attribuant **uniquement `reservation@`** avec `mail.read` + `mail.send`.
  **Contrôle** : l'invitation est **reçue** dans la boîte externe, le **lien**
  ouvre `app-test.pierre-ai.fr/invitation/<jeton>` et **active** le compte
  (`POST` d'acceptation → `201`, qui **renvoie un jeton de membre distinct**).
  *(Liens d'invitation : jamais restitués en clair.)*
- **C. Entrant vers `reservation@`** — depuis la boîte externe, envoyer un message
  à **objet unique** vers `reservation@hotel-pilote.pierre-ai.fr`. **Contrôle** :
  le message est **reçu** et lisible dans Pierre avec le **jeton du membre** *distinct*
  (obtenu à l'activation) — jamais avec le jeton admin
  (`GET /api/mail/threads?mailbox_id=…&q=<objet unique>`), et **`direction@` est
  refusée** au membre (**404**, cf. §7.3).
- **D. Sortant avec le bon expéditeur** — avec ce **même jeton de membre**, répondre
  depuis `reservation@` vers la boîte externe. **Preuve finale** : le message est
  **reçu** dans la boîte externe avec `From: reservation@hotel-pilote.pierre-ai.fr`.
  *(Le `status: accepted` renvoyé par l'API est un contrôle intermédiaire.)*
- **E. Ajouter `seminaires@` puis rejouer** — `fixtures mailboxes --domain
  hotel-pilote.pierre-ai.fr --mailboxes "seminaires:Séminaires"`, **rejouer** la
  commande. **Contrôles** : **une seule** boîte `seminaires@` créée (pas de
  doublon) ; `reservation@` et `direction@` **fonctionnent toujours** ; le membre
  invité conserve **uniquement `reservation@`** ; une **nouvelle attribution**
  dans Pierre (Ajouter un collaborateur / accès d'un membre → cocher `seminaires@`)
  **ouvre `seminaires@`** au collaborateur sélectionné.

### 7.6 File Stalwart — lire le résultat d'une livraison ou l'erreur

Si un message reste **en attente**, la **file sortante** de Stalwart s'inspecte
dans son **administration** (interne, non publiée — §3) :

- **WebUI** : `Settings › MTA › Outbound › Queue` (à joindre depuis le serveur, via
  un tunnel `ssh -L 8080:localhost:8080 <hôte>` ; l'admin Stalwart **n'est jamais
  publiée**) ;
- **par JMAP** (API de gestion, depuis le réseau interne) : interroger la file
  sortante pour retrouver la **dernière erreur** d'un message
  (`QueueMessage` — code SMTP et texte de rejet du prestataire).

Un message **laissé en file** signale le plus souvent : prestataire **injoignable**
(hôte/port/TLS à vérifier dans §7.4), **authentification refusée** (variable du mot
de passe absente de l'environnement Stalwart), ou **expéditeur non autorisé** par
le prestataire (From/Return-Path à faire whitelister).

> **Contrôles restant à rejouer sur la VM Azure** (hors périmètre rejouable en
> local — DNS publié **manuellement** sur les sous-domaines de recette, §3) :
> - **DNS** : A/AAAA publiés (§3) ; `dig +short app-test.pierre-ai.fr` /
>   `hotel-pilote.pierre-ai.fr` = `IP_PUBLIQUE` ; MX du sous-domaine → l'hôte.
> - **Certificats** : Let's Encrypt ; `curl -I` renvoie `200` sur les deux adresses.
> - **Ports publiés** (§7.1) : `docker compose ps` = Caddy `80/443` (+ UDP), Stalwart
>   `25` **seuls** ; 587 interne, admin Stalwart, PostgreSQL et API directe **non
>   publiés**.
> - **Secret du relais** : présence dans Stalwart **sans sa valeur** (§7.4, étape 4)
>   ; `PREPROD_RELAY_PASSWORD_VAR` **égal au** nom injecté.
> - **Identité SMTP** : `SMTP_FROM` (`invitations@…`) et les boîtes (`reservation@`,
>   `direction@`) **autorisées** en `From`/`Return-Path` par le prestataire (§7.4).
> - **Preuve de bout en bout** (§7.5, A → E) : invitation **reçue** dans la boîte
>   externe, puis réponse **depuis `reservation@`** **reçue dans cette même boîte**.
> - **Navigateur** : parcours complet au clic (liens directs `/dashboard`,
>   `/messagerie`, `/invitation/<jeton>` après connexion) — le clic mesuré a été
>   validé localement (§1) ; le pilotage navigateur reste manuel (aucun outil
>   d'automatisation navigateur dans le projet).

### 7.7 Brevo SMTP — variables VM et recette Gmail/Outlook

Brevo est **sélectionnable par configuration SMTP** : c'est le prestataire du relais
sortant (§7.4), un SMTP `587` **STARTTLS** dont le **certificat et le nom** sont
**validés** (`ssl.create_default_context`). Le mode `outbox` reste le **défaut de
développement** (le message est écrit en base, lisible par l'API) ; l'envoi réel
s'active par `INVITE_MAIL_MODE=smtp`.

**Variables à renseigner sur la VM** (fichier d'environnement, **hors dépôt**) :

| Variable | Rôle | Valeur attendue (Brevo) |
| --- | --- | --- |
| `PREPROD_RELAY_HOST` | serveur SMTP de Brevo | `smtp-relay.brevo.com` |
| `PREPROD_RELAY_PORT` | port authentifié | `587` |
| `PREPROD_RELAY_IMPLICIT_TLS` | STARTTLS sur 587 | `false` |
| `PREPROD_RELAY_USER` | identifiant SMTP Brevo | *(compte Brevo)* |
| `PREPROD_RELAY_PASSWORD_VAR` | **nom** du secret lu par Stalwart | `PIERRE_RELAY_PASSWORD` |
| `PREPROD_RELAY_PASSWORD` | valeur du secret (jamais affichée) | *(hors dépôt)* |
| `PREPROD_RELAY_NAME` | nom de la route sortante (**route dédiée** au pilote) | `brevo-hotel-pilote` |
| **`PREPROD_RELAY_DOMAINS`** | **domaines dont le courrier distant passe par Brevo** (CSV) | `hotel-pilote.pierre-ai.fr` |
| `INVITE_MAIL_MODE` | envoi réel (sinon `outbox`) | `smtp` |
| `INVITE_BASE_URL` | liens d'activation **en préprod** | `https://app-test.pierre-ai.fr` |
| `INVITE_SENDER_DOMAINS` | hôtels **explicitement activés** pour **choisir l'expéditeur** d'invitation (CSV) | `hotel-pilote.pierre-ai.fr` |
| `INVITE_SENDER_LOCAL_PART` | partie locale de l'expéditeur activé | `invitations` |
| `SMTP_HOST` / `SMTP_PORT` | relais **interne** de soumission (§7.4, trajet 1) | `stalwart` / `587` |
| `SMTP_STARTTLS` | STARTTLS + validation du certificat | `true` |
| `SMTP_FROM` | expéditeur **historique** (hôtels non activés) | `invitations@pierre-ai.fr` |
| `SMTP_USER` / `SMTP_PASSWORD` | compte de soumission du relais interne | *(hors dépôt)* |

**Deux réglages distincts — ne pas les confondre.**

- **`PREPROD_RELAY_DOMAINS` — « quels domaines passent par Brevo ».** C'est le seul
  réglage qui **active le relais** : le provisionnement du pilote construit la route
  sortante pour **ces** domaines. Un courrier distant n'est remis à Brevo **que** si
  le **domaine de l'enveloppe de l'expéditeur** y figure **et** que l'expéditeur est
  **authentifié côté serveur** (§2, §7.4). Tout le reste — remise **locale** d'abord,
  puis **route précédente** (MX direct) — reste sur le comportement antérieur, y
  compris les **routes personnalisées** déjà configurées. Sans cette variable
  (vide), **aucun** courrier distant ne part par Brevo.
- **`INVITE_SENDER_DOMAINS` — « qui a le droit d'envoyer sous quel expéditeur ».** Ce
  réglage ne concerne **que le `From` des invitations** : seuls les domaines listés
  envoient depuis `<INVITE_SENDER_LOCAL_PART>@<domaine>`
  (`invitations@hotel-pilote.pierre-ai.fr`) ; **tout autre hôtel** garde l'expéditeur
  **historique** (`SMTP_FROM`). Il **ne** décide **pas** si le courrier passe par
  Brevo : c'est `PREPROD_RELAY_DOMAINS` qui le décide.

> **Sécurité du routage.** La décision s'appuie sur l'**identité SMTP validée côté
> serveur** (`source == 'authenticated'`) **et** le **domaine de l'enveloppe**
> (`sender_domain`) — **pas** sur l'en-tête `From` visible. Un message **entrant**
> usurpant `@hotel-pilote.pierre-ai.fr` (donc **non authentifié**) n'est **jamais**
> routé vers Brevo : il retombe sur la règle précédente. L'envoi **direct par MX**
> reste disponible pour tout ce qui n'est pas explicitement activé.

**Cloisonnement des expéditeurs d'invitation.** `INVITE_SENDER_DOMAINS` pilote le
`From` des invitations pour les **trois parcours** — **premier admin**, **invitation
d'équipe** et **relance** —, **entièrement côté serveur** (l'API ne porte **aucun**
champ d'expéditeur) :

| Parcours | Domaine activé (`invitations@hotel-pilote.pierre-ai.fr`) | Autre hôtel (historique `SMTP_FROM`) |
| --- | --- | --- |
| **Premier admin** | expéditeur du pilote | `invitations@pierre-ai.fr` |
| **Invitation d'équipe** | expéditeur du pilote | `invitations@pierre-ai.fr` |
| **Relance** | expéditeur du pilote | `invitations@pierre-ai.fr` |

Une invitation de l'hôtel A **ne part jamais** sous l'identité d'un autre hôtel.
**Liens d'activation** : `INVITE_BASE_URL=https://app-test.pierre-ai.fr` en préprod
(un lien reçu pointe donc sur l'**environnement de recette** qui a créé
l'invitation) ; le mode `outbox` reste le défaut **de développement**.

**Restauration de la route sortante.** La stratégie `MtaOutboundStrategy` est lue par
son **identifiant** (`singleton`, via `x:MtaOutboundStrategy/get`,
`ids=["singleton"]`), puis mise à jour par `/set update` sur ce même identifiant
(**jamais** par `/set create`). Le provisionnement **relit** la stratégie après
écriture (un `notUpdated` est un **échec**) et conserve une **copie de la règle
précédente** : `StalwartAdmin.restore_outbound_route` réinstalle **exactement**
cette expression — **y compris une règle personnalisée** déjà en place, pas seulement
le défaut `is_local_domain` → `local` / `mx`. Si la **lecture** échoue ou ne renvoie
pas l'objet, l'activation s'arrête **avant toute modification des routes** ; si une
écriture a eu lieu puis que l'activation échoue, l'état **effectif** est relu et tout
**reliquat** est signalé explicitement.

**Recette Gmail / Outlook — à jouer depuis la pile de test.** Domaine
`hotel-pilote.pierre-ai.fr` **déjà authentifié** chez Brevo (§3 : code, DKIM, DMARC
fournis par Brevo — **pas** d'`include` SPF générique), **clé SMTP de test**
disponible et **deux boîtes de test autorisées** (Gmail et Outlook), avec des
**comptes fictifs**. Chaque étape relève : **boîte de réception / indésirables /
rejet / absence**, puis les résultats **SPF / DKIM / DMARC** lus dans les en-têtes
**et l'alignement DMARC avec le `From` visible**.

| Scénario | Boîte | À contrôler | SPF / DKIM / DMARC | Alignement DMARC |
| --- | --- | --- | --- | --- |
| **Invitation — premier admin** | Gmail | reçue sous `invitations@hotel-pilote.pierre-ai.fr` ; le lien ouvre `app-test` et **active** le compte | à relever | à confirmer avec le `From` |
| **Invitation — équipe** | Outlook | idem, compte d'équipe | à relever | à confirmer |
| **Invitation — relance** | les deux (**répartir**) | idem, même adresse ré-invitée | à relever | à confirmer |
| **Message depuis la messagerie Pierre** (`reservation@`) | Gmail / Outlook | reçu ; **passage par Stalwart puis Brevo** confirmé | à relever | à confirmer |
| **Remise locale** (`reservation@ → direction@`) | interne | reçue **sans** quitter Stalwart | n/a | n/a |
| **Hôtel non activé** (domaine hors `PREPROD_RELAY_DOMAINS`) | externe | part par **MX direct**, **pas** Brevo | à relever | à confirmer |

**Distinguer acceptation Brevo ≠ réception boîte.** Le `status: accepted` renvoyé par
l'API **(ou par Stalwart)** prouve seulement que Brevo a **accepté** la soumission
(§7.5, note D) : la **preuve finale** est la **réception effective dans la boîte
destinataire** (tableau ci-dessus). Un message **resté en file** côté Stalwart
s'inspecte par §7.6 (code SMTP et rejet du prestataire).

Utiliser des **objets de test** distincts (un objet unique par scénario) pour
retrouver les messages. **Hors des sorties, du dépôt et de la PR** : clés SMTP,
secrets, **liens d'activation complets** et données personnelles.

> **Si un prérequis manque** (clé SMTP de test, domaine authentifié, certificat ou
> accès aux boîtes Gmail/Outlook) : terminer les vérifications **possibles** et
> **marquer précisément** les scénarios **bloqués**, en distinguant les tests
> **simulés** des livraisons **réelles confirmées**.

**Résultat de recette — Gmail/Outlook (état au lot de revue).**

Prérequis **absents** dans l'environnement de recette : **clé SMTP Brevo de test**,
**domaine `hotel-pilote.pierre-ai.fr` authentifié** chez Brevo, et **deux boîtes de
test autorisées** (Gmail + Outlook). `smtp-relay.brevo.com:587` est **joignable**
(TCP), mais sans **clé** aucune authentification n'est possible ; le port **25**
sortant direct est en outre **refusé** depuis la pile de test
(`ConnectionRefusedError`, Gmail comme Outlook). La **livraison réelle** vers
Gmail/Outlook est donc **BLOQUÉE**.

| Scénario | Test local (pile isolée) | Livraison réelle Gmail/Outlook |
| --- | --- | --- |
| Invitation **premier admin / équipe / relance** | **soumission interne validée** (`587` STARTTLS, `status: sent`, ingéré local) | **BLOQUÉ** (clé/domaine/boîtes absents) |
| **Stalwart choisit Brevo** (message d'un domaine activé) | **vérifié** : route `Relay` **réellement sélectionnée** (relais de test) pour l'expéditeur authentifié du domaine activé | **BLOQUÉ** (relais réel non joignable sans clé) |
| **Remise locale** (`reservation@ → direction@`) | **vérifiée** : `message-ingest.ham`, `queueName = "local"` | n/a |
| **Hôtel non activé** (domaine hors `PREPROD_RELAY_DOMAINS`) | **vérifié** : route **d'origine** conservée (règle conditionnelle / `else` d'origine) | à confirmer sur VM |

Les scénarios ci-dessus (routes sélectionnées, priorité locale, `else` d'origine
préservé, restauration exacte) sont **vérifiés localement** ; les **livraisons
Gmail/Outlook** restent **non confirmées** et doivent être rejouées dès que la clé,
le domaine authentifié et les boîtes de test seront disponibles.
