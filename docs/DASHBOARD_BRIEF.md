# Brief de développement — Dashboard « Pierre Workspace »

> Document **autonome** : à copier tel quel dans une nouvelle demande TRAE.
> Prérequis issus de l'audit : [AUDIT_ARCHITECTURE.md](AUDIT_ARCHITECTURE.md) (constats **B1/B2/B3**).
> Stack imposée : React + Vite + Tailwind, **JavaScript pur (pas de TypeScript)**, FastAPI, PostgreSQL, Stalwart.

---

## 1. Objectif & périmètre V1

Construire un **écran d'accueil synthétique** (« Dashboard ») dans le Workspace existant, premier onglet après connexion, qui agrège en lecture seule **trois briques déjà présentes côté serveur** : **Analytics GEO**, **Documents (comptes rendus / factures)**, **Messagerie**. Aucune écriture, aucune nouvelle donnée, aucune modification de `db/init.sql`, `.env` ni `docker-compose.yml`.

**Hors périmètre V1** : personnalisation des widgets, export, alertes temps réel, édition. (À noter comme suites.)

---

## 2. Rôles, vision et décisions permises

Rôles **déjà présents** : `admin` (super admin, `org_id = null`) et `client` (rattaché à une organisation). Voir [docs/API_CONTRACT.md](API_CONTRACT.md) §4.

| Rôle | Voit | Décisions permises |
|---|---|---|
| **admin** (non impersonné) | **Toutes** les organisations agrégées + liste par organisation | Choisir une organisation (entrer en « vue établissement » via l'impersonation existante `POST /api/admin/impersonate/{org_id}`) ; filtrer par plan/période |
| **admin en impersonation** | **Une seule** organisation (celle impersonnée) | Revenir au niveau hébergeur |
| **client** | **Sa seule** organisation | Aucune décision de périmètre (lecture) ; changer de période |

**Règles d'autorisation à ne jamais contourner** : le `org_id` du JWT borne toute lecture ; l'admin non impersonné est le **seul** à voir plusieurs organisations ; un client ne doit **jamais** pouvoir lire les données d'une autre organisation (comportement prouvé par les tests `test_analytics.py`, `test_documents.py`, `test_admin.py`).

---

## 3. Indicateurs V1 (définition, propriétaire, API, portée, fraîcheur, repli)

Convention : « **existant** » = API déjà en place ; « **à créer** » = à ajouter (endpoint d'agrégation, §4).

### Bloc A — Hébergeur (rôle `admin` uniquement)

| Indicateur | Définition | Service propriétaire | API | Portée | Fraîcheur | Si source indisponible |
|---|---|---|---|---|---|---|
| Nombre d'organisations | Total orgs | `api` / `db.list_orgs_with_stats` | `GET /api/admin/organizations` **existant** | globale | à la requête | bloc « Organisations » = erreur, reste visible |
| Répartition par plan | Compte par `plan` (`heberge`/`analyse`) | `api` | idem (champ `plan`) **existant** | globale | à la requête | idem |
| Boîtes par organisation | `mailbox_count` | `api` / `db` | idem **existant** | globale | à la requête | idem |
| Trafic GEO 7 j par domaine | `crawls`, `live_fetches`, `human_referrals`, `blocked_scrapers`, `errors_404`, `avg_latency_ms`, `geo_score` | `api` / `analytics` | `GET /api/analytics/summary` **existant mais mono-domaine** → **agréger (à créer)** | par domaine | ≈ temps réel (inserts `bot_hits` par le collecteur) | valeur `null` + badge « indisponible » sur la ligne |

### Bloc B — Établissement (rôle `client`, ou admin impersonné)

| Indicateur | Définition | Service propriétaire | API | Portée | Fraîcheur | Si source indisponible |
|---|---|---|---|---|---|---|
| Score GEO | `geo_score` (calcul déterministe, [db.py](../../services/api/app/db.py#L28)) | `api` / `analytics` | `GET /api/analytics/summary` **existant** | domaine de l'org | à la requête | KPI en « — » |
| Visites IA / Crawls / Live fetches / Référents humains | compteurs sur `days` | `api` / `analytics` | idem **existant** | domaine | à la requête | « — » |
| Robots bloqués / Erreurs 404 | compteurs | `api` / `analytics` | idem **existant** | domaine | à la requête | « — » |
| Latence moyenne (ms) / Octets IA | `avg_latency_ms`, `bytes_ai` | `api` / `analytics` | idem **existant** | domaine | à la requête | « — » |
| Robots par nom | `by_bot[]` | `api` / `analytics` | idem **existant** | domaine | à la requête | graphique vide + message |
| Chronologie | `timeline[]` (jour → crawls/live/referrals) | `api` / `analytics` | idem **existant** | domaine | à la requête | graphique vide |
| Pages les plus visitées | `top_pages[]` | `api` / `analytics` | idem **existant** | domaine | à la requête | tableau vide |
| Alertes 404 | `alerts_404[]` | `api` / `analytics` | idem **existant** | domaine | à la requête | liste vide |
| Fichiers GEO | `geo_files` (`/llms.txt`, `/robots.txt`, `/sitemap.xml`) | `api` / `analytics` | idem **existant** | domaine | à la requête | pastilles neutres |
| Documents | Comptes rendus + factures (titre, période, montant, statut) | `api` / `documents` | `GET /api/documents` **existant** ; téléchargement `GET /api/documents/{id}/download` **existant** | org (admin non impersonné = toutes) | `created_at` | liste vide + message |
| Messagerie | Boîtes consultables + volumes (nb messages non lus) | `api` / `mail` | `GET /api/mail/accounts` + `GET /api/mail/folders` **existant** → **synthèse (à créer)** | boîte (org + rattachements) | à la requête | bloc « Messagerie » = erreur isolée |

> **Note d'honnêteté** : `human_referrals`, `bytes_ai`, `live_fetches` proviennent du corpus GEO du collecteur ; si le collecteur n'a jamais tourné sur un domaine, ces valeurs sont **0**, ce n'est pas une panne (état « vide », pas « erreur »).

---

## 4. Agrégation inter-services (recommandation d'architecture)

**Principe** : **un seul point d'entrée serveur**, `GET /api/dashboard/summary`, qui **compose les services existants en interne** (appels Python directs aux fonctions `PgRepo`/`analytics`/`documents`, jamais d'appel HTTP entre conteneurs). Cela :
- respecte les **frontières de données** (une seule application possède PostgreSQL) ;
- applique **une seule fois** les règles d'autorisation (`org_id`, `require_admin`) ;
- évite le N-appels côté client et le risque de contournement des permissions dans le navigateur.

**Contrat proposé** (à valider avec `docs/API_CONTRACT.md`, section nouvelle §6 « Dashboard ») :

```
GET /api/dashboard/summary?days=7[&domain=<slug>]
Authorization: Bearer <JWT>
```

Réponse (schéma indicatif, champs alignés sur les API existantes) :

```json
{
  "scope": { "role": "client|admin", "org_id": 1, "domain": "hotel-a.localhost", "days": 7 },
  "blocks": {
    "organizations": { "status": "ok|empty|unavailable", "data": [ { "id": 1, "name": "Hôtel A", "plan": "heberge", "mailbox_count": 3, "hits_7d": 30 } ] },
    "geo":           { "status": "ok", "data": { "kpi": {...}, "by_bot": [...], "timeline": [...], "top_pages": [...], "alerts_404": [...], "geo_files": {...} } },
    "documents":     { "status": "ok", "data": [ { "id": 1, "doc_type": "invoice", "title": "…", "status": "pending", "amount_cents": 9900 } ] },
    "mail":          { "status": "ok", "data": { "mailboxes": 3, "unread": 2 } }
  },
  "generated_at": "2026-12-10T08:00:00Z"
}
```

**Règles de construction**
- `organizations` **uniquement** si rôle `admin` **et** non impersonné ; sinon `null`.
- `scope.domain` = domaine de l'organisation courante (client, ou admin impersonné) ; calculé **côté serveur** (jamais fourni par le client pour un client).
- Chaque bloc est calculé **indépendamment** et renvoie son propre `status` → **panne partielle isolée**.
- Erreurs : `401` (jeton absent/expiré), `403` (client sans organisation / admin demandant un domaine hors périmètre), `422` (paramètre invalide).

**Frontend** : `DashboardPage.jsx` fait **un seul** appel au résumé, puis rend les widgets. Ajouter l'entrée `{ to: "/dashboard", label: "Dashboard", Icon: … }` dans `DESTINATIONS` ([AppShell.jsx](../../services/web/src/shell/AppShell.jsx)) et la route dans [App.jsx](../../services/web/src/App.jsx) ; garde de route `RequireAuth` (déjà présente), et réutiliser `lib/api.js` (base `/api`, timeouts).

---

## 5. États à gérer (obligatoire)

Pour **chaque** bloc :
- **Chargement** : squelette (skeleton) respectant les tokens de design (`docs/DESIGN_TOKENS.css`), pas de spinner plein écran.
- **Vide** : message explicite et non anxiogène (« Aucune donnée pour cette période », « Aucun document ») — distinct de l'erreur.
- **Panne partielle** : le bloc fautif affiche « Indisponible » + bouton **Réessayer** (relance l'appel du résumé) ; **les autres blocs restent affichés**.
- **Panne globale** : bandeau d'erreur global + Réessayer.
- **Ne pas** bloquer l'écran entier sur l'échec d'un bloc secondaire.

---

## 6. Critères d'acceptation (vérifiables)

1. **Parcours client** : se connecter comme client (`direction@hotel-a.localhost`) → l'onglet Dashboard apparaît ; le score GEO, la chronologie, les documents de l'organisation s'affichent ; le bloc « Organisations » est **absent**.
2. **Isolation** : un client de l'organisation A ne voit **aucune** donnée de l'organisation B (vérifiable par test hors réseau : réutiliser `FakeRepo`/`TestClient` de [conftest.py](../../services/api/conftest.py) et vérifier que les blocs sont bornés à `org_id`).
3. **Parcours admin** : se connecter comme admin → le bloc « Organisations » liste toutes les organisations ; sélectionner une organisation bascule en vue établissement.
4. **Panne partielle** : simuler l'indisponibilité d'une source (ex. `analytics` lève une erreur) → seul le bloc concerné affiche « Indisponible » + Réessayer ; les autres blocs restent corrects.
5. **État vide** : organisation sans trafic → KPI à `0`/« — » avec message « vide », **pas** d'erreur.
6. **Un seul appel réseau** : l'ouverture du Dashboard déclenche **1** requête `GET /api/dashboard/summary` (vérifiable dans l'onglet réseau / journal API).
7. **Tests** : les nouveaux tests du endpoint d'agrégation tournent **hors réseau** (`pytest services/api/tests`, sans PostgreSQL ni Docker) et `python3 -m pytest services/api/tests -q` reste **vert** (≥ 232 passés).
8. **Build** : `npm run build` (dans `services/web`) réussit ; aucun TypeScript introduit.
9. **Contrat** : `docs/API_CONTRACT.md` mis à jour (nouvelle section Dashboard) **en même temps** que l'implémentation et le client, conformément à `AGENTS.md`.

---

## 7. Découpage suggéré (lots)

- **D1 — Servir le frontend en production** (constat B1) : `Dockerfile` web + service compose `web` + route Caddy `/`. *Prérequis.*
- **D2 — Point d'entrée + route + coquille vide** (B2) : entrée navigation, `DashboardPage.jsx`, garde routeur (N1).
- **D3 — Endpoint d'agrégation** (B3) : `GET /api/dashboard/summary` + tests hors réseau + contrat.
- **D4 — Widgets Établissement** : GEO (KPI + graphiques), Documents.
- **D5 — Widgets Hébergeur** : organisations + trafic par domaine (admin).
- **D6 — États & finitions** : vide/panne partielle, tokens de design, accessibilité (clavier, `role="status"`).

**Ne pas** : modifier `db/init.sql`, `.env`, `docker-compose.yml` sans validation explicite ; introduire TypeScript ; casser l'isolation par `org_id`/`user_mailboxes`.
