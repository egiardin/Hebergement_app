# Brief de développement — Dashboard « Pierre Workspace » (V1 livré)

> Document de référence du Dashboard **V1**.
> Le prompt de mission a **remplacé le périmètre des cartes** décrit dans la
> première version de ce brief (qui agrégait GEO / Documents / Messagerie) : la
> V1 livrée porte sur les **visites du site hôtel**, les **visites avec action**,
> la **provenance** et les **services IA**.
> Stack imposée : React + Vite + Tailwind, **JavaScript pur (pas de TypeScript)**,
> FastAPI, PostgreSQL, Stalwart.

---

## 1. Navigation et périodes

- **Barre latérale** : « Dashboard » est placé **au-dessus** de « Messagerie »
  (`services/web/src/shell/AppShell.jsx`, `DESTINATIONS`).
- **Route** : `/dashboard`, route **protégée de premier niveau**, sœur de
  `/messagerie` (`services/web/src/App.jsx`).
- **Nom de l'hôtel** affiché en en-tête, avec un **sélecteur de période commun à
  toutes les cartes** :
  - **7 j** — sept derniers jours complets (**défaut**) ;
  - **1 mois** — un mois glissant, de date à date ;
  - **3 mois** — trois mois glissants, de date à date.
- **Bornes exactes** calculées **côté serveur** dans le fuseau de l'hôtel
  (`DEFAULT_TIMEZONE`, défaut `Europe/Paris`) et affichées sous le sélecteur.
- **Comparaison** avec la fenêtre précédente de même durée **quand elle est
  couverte** (`period.compare`) ; sinon la mention l'indique.
- **Couverture partielle** signalée par une pastille quand la mesure a commencé
  après le début de la période (`period.coverage === "partial"`).
- **Dernière sélection gagnante** : chaque appel porte un identifiant de requête ;
  une réponse ancienne est ignorée (et la requête précédente est annulée).
- Sélecteur **accessible au clavier** (boutons `aria-pressed`, groupe libellé) et
  **lisible sur mobile** (barre d'en-tête repliable).

## 2. Les quatre cartes

### A. Visites du site
- **Définition** : nombre de **sessions humaines mesurées** = `session_id`
  **distincts** sur la période.
- **Top 3 des pages après l'accueil** : pages autres que `/`, classées par nombre
  de **sessions distinctes** qui les ont ouvertes.
- Comparaison avec la période précédente (`delta`).

### B. Visites avec action
- **Définition** : sessions ayant réalisé **au moins une action**, et **part** de
  ces sessions dans les visites mesurées.
- **Trois lignes** comptées en **sessions distinctes** par action :
  - **Formulaire de contact** — *envoi confirmé par le serveur du formulaire* ;
  - **Appeler** — *clic sur le lien téléphonique* ;
  - **Réserver** — *clic vers le moteur de réservation*.
- **Chevauchement (expliqué dans l'interface)** : une session qui appelle **et**
  réserve compte **une fois** dans le total et **une fois dans chacune** des deux
  lignes ; le total est donc ≤ la somme des lignes.
- **Honnêteté de la mesure** : pour le pilote, « Appeler » et « Réserver »
  **s'arrêtent au clic** (libellés « clic sur le lien téléphonique » / « clic vers
  le moteur de réservation »).

### C. Provenance des visiteurs
- Pour chaque canal : **visites**, **part** du total et **visites avec action**,
  triés par **volume de visites**.
- **Neuf canaux** : Moteurs de recherche · Fiche Google et cartes · Comparateurs et
  sites de voyage · Réseaux sociaux et créateurs · Publicités · Sites partenaires et
  médias · E-mails et messageries · Supports physiques · Accès direct ou origine
  inconnue.
- **Une seule source par session**, décidée à son entrée par priorité :
  1. **marquage de campagne reconnu** (`utm_*`), puis
  2. **référent externe reconnu**, puis
  3. **« Accès direct ou origine inconnue »**.
- Règles particulières :
  - une **publicité Instagram** identifiée (`utm_medium=cpc`) va dans **Publicités** ;
  - un **lien dédié de la fiche Google** (`utm_medium=gmb`) va dans **Fiche Google
    et cartes** ; une arrivée Google **générique** reste **Moteurs de recherche**
    (un simple référent Google ne suffit pas à identifier la fiche) ;
  - une **navigation interne** (référent = le site lui-même) n'est pas une
    provenance externe → **direct** ;
  - le **détail gratuit/payant** de Google Hotels est conservé (`paid_sessions`).
- **Total des canaux = total des visites** (garanti : une source par session).

### D. Services IA et contenus demandés
- Réutilise les **logs Caddy** et les données du **collecteur** (table `bot_hits`).
- **Services observés** : nom, nombre de **requêtes**, catégorie.
- **Top 3 des contenus demandés** avec **réponse réussie** (HTTP < 400).
- **Classement** : par sujet lorsque chaque fiche a sa propre URL ; sinon par
  **page**. Les **ressources techniques** (`/robots.txt`, `/sitemap.xml`, `.css`,
  `.js`, images…) sont **écartées**.
- **Catégories** distinguées quand la signature le permet : **recherche**,
  **accès déclenché par un utilisateur**, **entraînement**.

## 3. Séparation des modules

| Élément | Emplacement | Rôle |
|---|---|---|
| Page Dashboard (période, composition) | `services/web/src/pages/DashboardPage.jsx` | Sélectionne la période, appelle le résumé, compose les cartes |
| Catalogue des cartes | `services/web/src/lib/dashboardCards.js` | **Identifiants stables** + ordre par défaut (V2 : préférences par utilisateur/hôtel) |
| Protection de rendu | `services/web/src/components/ErrorBoundary.jsx` | Isole le rendu de **chaque module** ; barre latérale hors zone d'erreur |
| Moteur métier (pur) | `services/api/app/dashboard.py` | Périodes, attribution de source, comptages, classement IA (réutilisable par le récapitulatif hebdomadaire) |
| Routeur | `services/api/app/routers/dashboard.py` | `GET /api/dashboard/summary` (protégé), `POST /api/dashboard/collect` (public) |
| Accès base | `services/api/app/db.py` | `PgRepo` : seul propriétaire de PostgreSQL |
| Module de mesure | `caddy/sites/hotel-a/pierre-measure.js` | Mesure côté site public, en arrière-plan, réutilisable |

**Le serveur calcule les métriques et applique les permissions.** Les règles de
comptage sont **centralisées** dans `app/dashboard.py` (pas de recalcul dans le
client) pour que le Dashboard **et** le futur **récapitulatif hebdomadaire**
réutilisent les mêmes résultats.

## 4. Règles de période et de provenance (résumé)

- Périodes calculées côté serveur, fenêtre terminée **aujourd'hui à minuit**
  (journée incomplète exclue) ; bornes précédentes de même durée calculées pour la
  comparaison.
- `coverage ∈ full | partial | none` ; `none` = *source à connecter*.
- Une **seule** source par session ; priorité marquage → référent → direct.

## 5. Brancher un nouveau site hôtel

1. Copier `caddy/sites/hotel-a/pierre-measure.js` à la racine du nouveau site.
2. Ajouter en fin de `body` :
   `<script src="/pierre-measure.js" data-site-key="site-<domaine-en-slug>"
   data-endpoint="<api>/api/dashboard/collect" defer></script>`.
   La clé est **dérivée du domaine** côté serveur (`hotel-a.localhost` →
   `site-hotel-a-localhost`), donc stable d'une installation à l'autre.
3. Marquer les actions : `<a href="tel:…">` (Appeler, détecté), 
   `<a data-pierre-action="book">` (Réserver), et appeler
   `window.pierreMeasure.formConfirmed()` **après confirmation du serveur** du
   formulaire de contact.
4. Rattacher le site à l'hôtel **côté serveur** (table `sites`, clé → `org_id` et
   `domain`) — jamais côté navigateur.
5. La migration versionnée `services/api/migrations/002_dashboard_site_events.sql`
   crée `sites` + `site_events` et rattache les organisations existantes.

> Le module **respecte « Do Not Track »** et l'opposition du visiteur, envoie en
> **arrière-plan** (`sendBeacon`, repli `fetch(keepalive)`) et **ne transmet jamais
> le contenu des formulaires**.

## 6. Ajouter une carte

1. **Serveur** : ajouter le calcul dans `app/dashboard.py` (fonction courte et
   nommée), puis l'exposer dans `cards` du `summary` (`app/routers/dashboard.py`),
   **enveloppé par `_card(...)`** pour l'isolation de panne.
2. **Contrat** : décrire les champs dans `docs/API_CONTRACT.md` §6.
3. **Client** :
   - ajouter une entrée `{ id, title }` avec **identifiant stable** dans
     `services/web/src/lib/dashboardCards.js` ;
   - enregistrer un composant de carte dans `RENDERERS` (`DashboardPage.jsx`) et
     gérer ses états : **chargement**, **zéro mesuré**, **source à connecter**,
     **panne** (`status: "unavailable"`).
4. **Tests** : ajouter le cas dans `services/api/tests/test_dashboard.py`, puis
   `./scripts/verify.sh`.

## 7. États à gérer (obligatoire)

Pour **chaque** carte : **chargement** (squelette), **zéro mesuré** (message
explicite, distinct de l'erreur), **source à connecter** (`coverage: "none"`),
**panne** (« Indisponible » + Réessayer, sans bloquer les autres cartes).

## 8. Isolation avec la messagerie

- Dashboard et Messagerie sont des routes **sœurs** ; le Dashboard n'importe ni
  `MailProvider`, ni `/api/mail`, ni quoi que ce soit de Stalwart.
- La **barre latérale** est rendue **hors** des zones d'erreur ; la protection est
  posée **par module** (`AppShell`, clé = premier segment de route : réarmée au
  changement de module, **pas** au changement de dossier). Un module qui échoue
  n'emporte ni la barre latérale ni les autres modules, et à l'intérieur d'un même
  module l'état local (brouillons de la messagerie) **survit** aux changements de
  sous-route.
- Si une source échoue, les cartes des autres sources **restent lisibles**
  (`_card` côté serveur, `status: "unavailable"` côté client).

## 9. Critères d'acceptation (V1)

1. Dashboard **au-dessus** de Messagerie ; `/dashboard` accessible en direct.
2. Le sélecteur met à jour **toutes** les cartes ; la **dernière sélection gagne**.
3. Comptage : 3 sessions (A : 2× Réserver + 1× Appeler ; B : formulaire confirmé ;
   C : page) → **3 visites**, **2 visites avec action**, **1 par ligne** ; une
   réémission **ne recompte pas**.
4. Provenance : une source par session ; **total des canaux = total des visites**.
5. Couverture : `full` / `partial` / `none` signalée.
6. Panne partielle : une carte « Indisponible » n'affecte pas les autres.
7. Tests hors réseau verts (`pytest services/api/tests`) ; `npm run build` vert.
8. Contrat (`API_CONTRACT.md` §6) et ce brief à jour.

**Ne pas** : modifier `db/init.sql`, `.env`, `docker-compose.yml` sans validation
explicite ; introduire TypeScript ; casser l'isolation par `org_id`.
