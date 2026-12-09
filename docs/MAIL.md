# Messagerie Pierre Workspace — référence, contrat et suivi

Document de travail du chantier webmail (ordre de mission TRAE). Il porte la matrice de
suivi demandée, la référence fonctionnelle Gmail, l'état du contrat API v1 et les écarts
constatés. Les détails de mise en œuvre restent dans le code et les tests.

- Branche : `feat/lots-3-4-jmap-pdf`
- Dernière mise à jour : 2026-12-09

## 0. Rattachement aux lots

| Lot | Contenu | État |
|---|---|---|
| Lot 2 | Backend core FastAPI (auth, analytics, documents, admin) | livré |
| Lot 3 | Frontière backend JMAP (`jmap_client.py`, `routers/mail.py`) | livré |
| Lot 5 | Coquille front Workspace | coquille reconstruite (T05) |
| Lot 6a–6d | Webmail Pierre | 6a livré (T05) ; 6b livré (T05–T07) ; 6c–6d à venir |

Le lot 3 fournit la frontière backend JMAP ; le lot 6 la consomme. Les travaux Reporter,
PDF et GEO restent hors du chantier messagerie.

## 1. Versions verrouillées (vérifiées le 2026-12-08)

| Composant | Version | Source de vérité |
|---|---|---|
| PostgreSQL | 16-alpine | `docker-compose.yml` |
| Caddy | 2-alpine | `docker-compose.yml` |
| Stalwart | **1.2.4** (image `stalwartlabs/stalwart:latest`) | `docker exec hebergeur_stalwart stalwart --version` |
| FastAPI / uvicorn | non épinglées | `services/api/requirements.txt` |
| httpx, cryptography, PyJWT, passlib[bcrypt], psycopg2-binary, pytest | non épinglées | `services/api/requirements.txt` |
| Python (hôte) | 3.15.2 | `python3 --version` |
| Node / npm (hôte) | v26.10.0 / 11.19.1 | `node --version` |
| React | 18.3.1 | `services/web/package-lock.json` |
| react-router-dom | 6.26.2 | `services/web/package-lock.json` |
| Vite | 5.4.8 | `services/web/package-lock.json` |
| Tailwind CSS | 3.4.13 | `services/web/package-lock.json` |

JavaScript (pas de TypeScript) : la vérification stricte TS ne s'applique donc pas.

## 2. Capacités réelles de Stalwart 1.2.4

Session lue sur `GET http://stalwart:8080/jmap/session` (et via Caddy `https://localhost:8443/jmap/session`, HTTP 200).

| Capacité annoncée | Usage prévu | Tâche |
|---|---|---|
| `urn:ietf:params:jmap:core` | requêtes, upload, limites | socle |
| `urn:ietf:params:jmap:mail` | Email, Mailbox, Thread | T05–T09 |
| `urn:ietf:params:jmap:submission` | `Identity/get`, `EmailSubmission/set` | T13 |
| `urn:ietf:params:jmap:sieve` (impl. Stalwart v1.0.0) | règles serveur | T17 |
| `urn:ietf:params:jmap:vacationresponse` | répondeur d'absence | T17 |
| `urn:ietf:params:jmap:mdn` | accusés de lecture | T20 |
| `urn:ietf:params:jmap:websocket` (`supportsPush: true`) | push temps réel | T18 |
| `urn:ietf:params:jmap:emailpush`, `webpush-vapid` | notifications | T20 |
| `urn:ietf:params:jmap:mail:share` | boîtes partagées / délégation | T20 |
| `urn:ietf:params:jmap:builtin:quota`, `blob`, `principals`, `calendars`, `contacts`, `filenode`, `metadata` | quota, blobs, annuaire | T12, T20 |

Limites `core` réellement annoncées :

- `maxSizeUpload` = 50 000 000 octets (50 Mo) → borne des pièces jointes (T12).
- `maxObjectsInGet` = 500, `maxObjectsInSet` = 500 → pagination interne déjà gérée par `JMAPClient._get`.
- `maxCallsInRequest` = 16, `maxConcurrentRequests` = 4, `maxConcurrentUpload` = 4.
- Collations : `i;ascii-numeric`, `i;ascii-casemap`, `i;unicode-casemap`.

**Écart à noter.** Aucune capacité « envoi programmé » n'apparaît séparément dans la session :
la mise en attente native devra être recherchée dans `EmailSubmission` (propriété de type
`holdUntil`) et vérifiée sur l'instance avant toute activation d'interface (T14).

## 3. T01 — Référence fonctionnelle Gmail

### 3.1 Conditions de recensement

- Aide officielle Gmail, **langue `hl=fr`**, **interface ordinateur** (plateforme Desktop).
- Type de compte : Gmail standard ; les fonctions propres à Google Workspace sont signalées.
- Date de consultation : **2026-12-08**.
- Les comportements dépendants d'une édition ou d'un service Google restent marqués « dépendance ouverte » (§6).

### 3.2 Parcours de référence

| # | Parcours | Geste initial | État visible | Effet persistant | Annulation | Cas d'erreur | Source |
|---|---|---|---|---|---|---|---|
| 1 | Lire une conversation | Ouvrir une ligne de la liste | Réponses groupées, **le plus récent en bas** | Fil conservé ; un nouvel objet crée une nouvelle conversation ; regroupement stoppé au-delà de 100 messages | Retour à la liste | Deux messages d'objet identique mais sans en-tête de référence lié **restent séparés** | [1] |
| 2 | Densité de la liste | Paramètres → Configuration rapide → Densité | Lignes plus ou moins hautes | Préférence persistante par utilisateur | Rechoisir une densité | — | [1] |
| 3 | Mode Conversation | Paramètres → Général | Messages séparés ou groupés | Change la lecture et la portée des libellés | Réactivation | Libellé appliqué seulement aux messages existants en mode conversation | [1][2] |
| 4 | Créer un libellé | Libellés → Nouveau libellé | Libellé dans la colonne gauche | Persistant, **imbrication possible**, jusqu'à 5 000 libellés | Renommer / supprimer | Supprimer un message le retire **de tous les libellés** | [2] |
| 5 | Archiver | Cocher puis **Archiver** (raccourci `E`) | Disparaît de la réception | Retrouvable dans **Tous les messages** ; **réapparaît en réception si on y répond** | « Placer dans la boîte de réception » | Recherche `in:archive` | [2] |
| 6 | Supprimer / restaurer | Cocher puis **Supprimer** | Déplacé vers **Corbeille** | Restaurable **jusqu'à 30 jours**, puis suppression définitive | Restaurer depuis la corbeille | **Un brouillon supprimé n'est pas récupérable depuis la corbeille** ; « Vider la corbeille » | [3] |
| 7 | Rechercher | Barre de recherche | Liste filtrée | Aucun (requête) | Effacer la requête | Opérateur inconnu → traité comme texte libre ou sans résultat selon le cas | [4] |
| 8 | Envoyer | Nouveau message → **Envoyer** | Bandeau « Message envoyé » + **Annuler** | Message dans Envoyés | **Annuler** pendant le délai configurable | Destinataire invalide refusé | [5] |
| 9 | Programmer un envoi | Flèche à côté d'Envoyer → **Programmer l'envoi** | Message dans **Envois programmés** | Remise à l'échéance, fuseau explicite, **100 envois programmés max** | Annuler l'envoi → **redevient un brouillon** | Envoi possible quelques minutes après l'heure prévue | [6] |
| 10 | Mettre en attente | Action de mise en attente sur un fil | Disparaît jusqu'à l'échéance | Retour en réception à l'échéance ; répondre avant échéance peut le réactiver | Annuler la mise en attente | Recherche `in:snoozed` | [7] |
| 11 | Types de boîte de réception | Paramètres → Boîte de réception | Sections par défaut, non lus d'abord, suivis d'abord, importants d'abord, priorité | Préférence persistante | Revenir à « Par défaut » | Critères de classement propres à Gmail | [8] |
| 12 | Paramètres personnels | Paramètres | Densité, panneau de lecture, signature, raccourcis, délai d'annulation | Persistant par utilisateur | — | — | [8] |
| 13 | Règles et filtres | Paramètres → Filtres | Critères + actions | Classement à l'arrivée, y compris navigateur fermé | Désactiver la règle | Conflit entre règles | [11] |
| 14 | Raccourcis clavier | Paramètres → Raccourcis → Activer | `?` ouvre la boîte des raccourcis | Préférence persistante ; **désactivés par défaut** ; personnalisables | Désactiver | Non compatibles avec tous les claviers/langues ; une touche = une action | [12] |

Opérateurs de recherche relevés pour T09 (source [4]) : `from:`, `to:`, `cc:`, `bcc:`,
`subject:`, `after:`, `before:`, `older:`, `newer:`, `older_than:`, `newer_than:`, `OR`,
`{ }`, `AND`/`ET`, `-`, `AROUND`, `label:`, `category:`, `has:attachment`, `has:youtube`,
`has:drive`, `has:document`, `has:spreadsheet`, `has:presentation`, `list:`, `filename:`,
`"expression exacte"`, `( )`, `in:anywhere`, `in:archive`, `in:snoozed`, `is:muted`,
`is:important`, `is:starred`, `is:unread`, `is:read`, `has:*-star`, `has:*-bang`,
`deliveredto:`, `size:`, `larger:`, `smaller:`, `+mot`, `rfc822msgid`, `has:userlabels`,
`has:nouserlabels`, `header:`.

### 3.3 Sources

Consultées le 2026-12-08 (aide Google, `hl=fr`) :

1. Conversations et ordre des réponses — https://support.google.com/mail/answer/5900?hl=fr
2. Libellés — https://support.google.com/mail/answer/118708?hl=fr · Archiver — https://support.google.com/mail/answer/6576?hl=fr
3. Suppression et restauration — https://support.google.com/mail/answer/7401?hl=fr
4. Opérateurs de recherche — https://support.google.com/mail/answer/7190?hl=fr
5. Destinataires, envoi et délai d'annulation — https://support.google.com/mail/answer/2819488?hl=fr
6. Programmation d'un envoi (Desktop) — https://support.google.com/mail/answer/9214606?hl=fr&co=GENIE.Platform%3DDesktop
12. Raccourcis clavier (Desktop) — https://support.google.com/mail/answer/6594?hl=fr&co=GENIE.Platform%3DDesktop

Reste à consulter pour compléter la matrice : [7] mise en attente
(https://support.google.com/a/users/answer/9259770), [8] types de boîte et paramètres
(https://support.google.com/mail/answer/18522, `/6562`), [11] règles et filtres
(https://support.google.com/mail/answer/6579), [13] WCAG 2.2, [15] assertions Playwright.

## 4. T02 — Jeu de données et circuit de test (livré)

Le jeu de données est unifié dans le paquet `services/api/fixtures/` (source de vérité
unique) et piloté par une commande reproductible et réinitialisable.

Structure :

| Module | Rôle |
|---|---|
| `fixtures/settings.py` | réglages lus dans l'environnement (mots de passe, URLs de session, clé Fernet) |
| `fixtures/dataset.py` | organisations, utilisateurs et boîtes ; provisionnement PostgreSQL + comptes Stalwart |
| `fixtures/corpus.py` | scénarios de courrier, purge, import JMAP, libellés, lot volumineux |
| `fixtures/assets.py` | image intégrée (PNG) et PDF générés, sans dépendance externe |
| `fixtures/__main__.py` | CLI `prepare`, `corpus`, `reset` |

Cible du cahier — état livré :

- **Deux organisations** : Hôtel A (`hotel-a.localhost`) et Hôtel B (`hotel-b.localhost`).
- **Trois adresses dans l'Hôtel A** (`contact@`, `reservations@`, `direction@`) et **une dans
  l'Hôtel B** (`direction@hotel-b.localhost`).
- Corpus (12 messages) : boîte vide (**Direction Hôtel A**), deux messages « Facture » de même
  sujet **sans lien** (fils distincts), fil « Question sur le petit-déjeuner » **à trois
  messages**, un mail **texte**, un **HTML accentué avec citation**, deux **libellés**
  (`Urgent`, `Clients`), un **brouillon**, une **image intégrée** (`cid:`), un **PDF**.
- **Destinataire local de capture** : `boite@capture.localhost` (hors organisations).
- **Lot volumineux** généré à la demande (`corpus --bulk N`).
- Rejouable : `corpus` purge d'abord les boîtes concernées ; `reset` recrée les comptes.

Preuve d'exécution sur l'environnement de test (2026-12-08) : `reset` provisionne les 2
organisations, 3 + 1 boîtes et la capture, puis remplit 12 messages ; via l'API,
`direction@hotel-a.localhost` voit 10 messages / 8 fils en Réception (dont le fil à 3
messages et deux « Facture » séparés), les libellés `Clients`/`Urgent` et un brouillon ;
`direction@hotel-b.localhost` ne voit que son message (isolation entre organisations).

Notes d'implémentation :

- L'authentification des boîtes utilise le mot de passe déterministe `HotelTest123!`, chiffré
  Fernet (`MAIL_CREDENTIALS_KEY`) dans `mailboxes.credentials_encrypted`, conformément à
  `routers/mail.py`.
- Le provisionnement des comptes passe par l'API de gestion Stalwart (`urn:stalwart:jmap`) via
  `app/services/stalwart_admin.py` et le compte de secours `STALWART_RECOVERY_ADMIN`
  (dev uniquement, voir `docker-compose.yml`).
- L'ancien `services/api/seed.py` délègue désormais à `fixtures` (compatibilité) : plus de
  double définition des données.


## 5. T03 — Comparaison du contrat v1

Comparaison `docs/API_CONTRACT.md` §5 ↔ `services/api/app/routers/mail.py` ↔ attendu du cahier.

| Route | Contrat | Routeur | Verdict |
|---|---|---|---|
| `GET /mail/accounts` | `id, address, display_name, color_tag, unread_count, signature_html, is_default` | conforme | ✅ |
| `GET /mail/folders?mailbox_id=` | `id, name, role, unread_count, total_count` | conforme | ✅ |
| `GET /mail/threads` | `{total, items}` + champs ligne | `{total, items}` conforme | ✅ |
| `GET /mail/threads/{id}` | `thread_id, subject, messages[]` | conforme | ✅ |
| `POST /mail/send` | 201 `{message_id, status:"sent"}` | `status_code=201`, `{"message_id":…,"status":"sent"}` | ✅ |
| `POST /mail/drafts` | autosauvegarde 10 s | renvoie `{"draft_id":…,"status":"saved"}` ; le client réutilise `draft_id` | ✅ (à documenter côté client) |
| `PATCH /mail/messages/{id}` | 204, préserve les autres propriétés | `status_code=204` | ✅ |
| `POST /mail/attachments` | multipart → `{blob_id,name,size}` | conforme, refuse un content-type non multipart (415) | ✅ |
| `GET /mail/attachments/{blob_id}` | flux pour la boîte autorisée | conforme | ✅ |
| `PATCH /mail/accounts/{id}/settings` | 204 | `status_code=204` | ✅ |
| Portée | `?mailbox_id=` ou `all`, ou header | lit **query et header** `mailbox_id`, refuse une contradiction (422) | ✅ |
| Vue unifiée | paire `(mailbox_id, thread_id)` | `thread_id` préfixé `mailbox_id:thread_id` en mode unifié | ✅ |

Écarts et points à figer :

- `labels` proviennent des mots-clés JMAP et sont triés par `casefold` : à confirmer contre
  la sémantique Gmail des libellés (T09).
- Aucune route de libellés (créer/renommer/couleur/imbriquer) n'existe : **extension à
  spécifier** avant T09 (droits, états, tests de compatibilité).
- Aucune route pour les opérations groupées, la mise en attente ou l'envoi programmé :
  extensions à spécifier en T08/T14/T15.

### 5.1 Isolation des comptes (T03 — livré)

Chaque lecture ou mutation est bornée à l'organisation portée par le jeton, puis à la boîte
sélectionnée. Les garanties sont vérifiées hors réseau par 9 tests ajoutés à
`services/api/tests/test_mail.py` (54 tests au total) :

| Garantie | Mécanisme serveur | Test |
|---|---|---|
| Lecture bornée à l'organisation | `MailRepository.list()` filtre `WHERE org_id = %s` | `test_repository_list_is_scoped_to_organization` |
| Mutation bornée à l'organisation | `UPDATE … WHERE id = %s AND org_id = %s`, `rowcount != 1 → 404` | `test_repository_update_settings_rejects_foreign_mailbox` |
| Organisation obligatoire | `get_repository` → `403` si `org_id` absent | `test_get_repository_requires_an_organization` |
| Dépôt lié au jeton | `get_repository` construit `MailRepository(db, user.org_id)` | `test_get_repository_binds_the_user_organization` |
| Boîte hors organisation invisible | `MailContext.row()` → `404` | `test_mailbox_outside_organization_is_invisible` |
| Portée unique et cohérente | `mailbox_selector` refuse une contradiction query/header → `422` | `test_mailbox_selector_rejects_contradictory_scope` |
| Pièce jointe liée à sa boîte | `resolve_attachment` (HMAC + `mailbox_id == selector`) → `404` | `test_attachment_reference_is_bound_to_its_mailbox` |
| Bout en bout HTTP | dépôt réel construit depuis le jeton (org A) ; boîte de l'org B → `404` | `test_routes_bind_the_repository_to_the_token_organization` |
| Aucun secret journalisé | aucun mot de passe (clair ou chiffré) dans les journaux | `test_mail_routes_never_log_credentials` |

### 5.2 Tranche verticale (T04 — livré)

Circuit réel prouvé de bout en bout : React (T05) → FastAPI → Stalwart → destinataire de
capture, avec données persistées. Le test est **live** et opt-in (`MAIL_E2E=1`) pour garder
`./scripts/verify.sh` entièrement hors réseau ; il exige la pile démarrée et le jeu de
données chargé.

`services/api/tests/test_e2e_mail.py` (`test_vertical_slice_reception_to_sent_with_capture`)
déroule, chaque étape relue via l'API :

| Étape | Geste | Vérification |
|---|---|---|
| 1 | Ouvrir Réception, lire le fil « Confirmation de réservation — Chambre 12 » | expéditeur réel `claire.dubois@example.com` relu dans le détail du fil |
| 2 | Répondre depuis l'adresse d'origine, enregistrer le brouillon | `POST /mail/drafts` → `{draft_id, status:"saved"}` |
| 3 | Envoyer à une adresse invalide | `POST /mail/send` → `422` ; le brouillon reste dans Brouillons (retrouvé par marqueur `q=`) |
| 4 | Envoyer au destinataire local | `POST /mail/send` → `201 {status:"sent"}` |
| 5 | Recharger les Envoyés | 1 seule copie, `from.email` = adresse d'origine, fil regroupant l'original et la réponse (`message_count >= 2`) ; brouillon consommé |
| 6 | Lire la boîte de capture | `boite@capture.localhost` reçoit 1 message du bon expéditeur (via JMAP direct) |

Note de mise en œuvre : Stalwart regroupe les fils par **objet normalisé** (retrait de
`Re:`/`Fwd:`), pas uniquement par `references`/`inReplyTo`. Le marqueur unique du test est
donc placé **dans le corps** pour que l'objet demeure une vraie réponse `Re: …` et que la
remise rejoigne le fil d'origine. Le test navigateur React sera branché en T05, lorsque le
frontend aura été reconstruit.

### 5.3 Frontend webmail — lot 6a (T05 — livré)

Le frontend `services/web/` (source perdue) est reconstruit en React + Vite + Tailwind,
**prêt par module**. Aucune copie du design Gmail : identité visuelle Pierre
(`docs/DESIGN_TOKENS.css` — DM Sans, vert `#568B47`), comportement inspiré de Gmail Web.

Structure modulaire :

| Module | Rôle |
|---|---|
| `src/lib/api.js` | client HTTP unique (`/api`), jeton JWT, normalisation `{detail}` |
| `src/lib/format.js` | dates, initiales, tailles, destinataires |
| `src/lib/sanitize.js` | assainissement du HTML de message (retrait scripts/`on*`/`javascript:`) |
| `src/auth/AuthProvider.jsx` | session : jeton + `/auth/me`, connexion/déconnexion |
| `src/shell/AppShell.jsx` | cadre Workspace (navigation, bloc utilisateur) |
| `src/pages/LoginPage.jsx` | connexion (identité Pierre) |
| `src/mail/MailProvider.jsx` | état du webmail : comptes, dossiers, conversations, rédaction |
| `src/mail/AccountSwitcher.jsx` | sélection de boîte + vue unifiée « Toutes les boîtes » |
| `src/mail/FolderList.jsx` | dossiers par rôle (Réception, Envoyés, Brouillons, Corbeille…) |
| `src/mail/ThreadList.jsx` | liste pleine largeur (non-lu, étoile, pièces jointes, libellés, pagination, recherche) |
| `src/mail/ThreadReader.jsx` | lecture du fil, citations, pièces jointes, répondre, marquer non lu |
| `src/mail/ComposeWindow.jsx` | rédaction **flottante** bas-droite, autosauvegarde 10 s, pièces jointes |

Périmètre 6a livré : coquille + navigation, liste pleine largeur, lecture, rédaction
flottante (nouvelle réponse et brouillon). Écarts conscients : étoile de la liste en
**indicateur** (le contrat n'expose pas de mutation au niveau du fil) ; mise en attente,
archives, libellés éditables, envoi programmé et raccourcis restent en 6b–6d.

Vérification : `npm run build` (Vite) vert ; parcours réel via le proxy de développement
(`vite` → API 8001) — connexion `200`, `/auth/me`, `/mail/accounts` (3 adresses de l'Hôtel A),
`/mail/accounts` sans jeton → `401`. `./scripts/verify.sh` inclut désormais la construction
du web.

### 5.4 Webmail — lot 6b : consultation, classement et lecture avancée (T05–T07)

Le lot 6b approfondit l'interface webmail sur trois axes (navigation/URL, responsive,
listes et lecture), **sans toucher au backend** : le contrat §5 et les routes `/mail/*` sont
inchangés. Cinq sous-lots, chacun livré dans un module dédié.

#### 6b.1 — Navigation pilotée par l'URL

La source de vérité du webmail est désormais **l'URL** (`/messagerie/:mailboxId?/:folderId?`
+ paramètres `q`, `thread`, `page`), dans `src/App.jsx` (une seule route à segments
optionnels) et `src/mail/MailProvider.jsx`. `MailProvider` reste monté entre deux URL, donc
les brouillons survivent aux changements de vue ; le bouton retour, les liens profonds et le
rechargement fonctionnent.

| Élément d'URL | Lecture | Écriture |
|---|---|---|
| `:mailboxId` | `"all"` (vue unifiée) ou entier ≥ 1 ; sinon ignoré | `selectMailbox(id)` |
| `:folderId` | décodé `decodeURIComponent` (dossier custom `8:9` → `8%3A9`) | `selectFolder(id)` |
| `q` | recherche texte de la portée | `setQuery` (`replace`, remet `page` à 1) |
| `thread` | conversation ouverte | `openThread` / `closeThread` |
| `page` | page de liste (≥ 1) | `goToPage` |

Sans boîte dans l'URL : redirection `replace` vers la boîte par défaut ; sans dossier :
vers la Réception. Correspondance de route vérifiée avec `matchRoutes` (react-router 6.30.6).

#### 6b.2 — Responsive (deux barres latérales, tiroirs, lecture pleine page)

`src/pages/MailPage.jsx` et `src/shell/AppShell.jsx` :

- **Sélecteur de brique** (`AppShell`) : colonne statique sur grand écran, **tiroir glissant** avec
  voile sur petit écran ; largeur resserrée (208 px).
- **Navigation messagerie** (`MailRail`) : colonne statique voisine sur grand écran, **tiroir
  glissant** sur petit écran (bouton dans le bandeau mobile `lg:hidden` de la messagerie),
  refermé à toute navigation.
- **Lecture pleine page** (T23, §5.28) : la messagerie n'affiche **que la liste** ; ouvrir une
  conversation la remplace par le lecteur, un bouton retour revient à la liste.
- **Rédaction plein écran** sur petit écran (`ComposeWindow` : `max-lg:fixed max-lg:inset-0`).

#### 6b.3 — Listes, compteurs et états

`src/mail/ThreadList.jsx` : repère de compte (pastille `color_tag` + libellé) sur chaque
ligne **en vue unifiée seulement**, compteur de fil (`message_count > 1`), indicateur non-lu
et pièces jointes, pied « Fin de la liste. », et états vides distincts (chargement /
« Aucun résultat pour « … » » / « Aucune conversation dans ce dossier. »).

#### 6b.4 — Lecture avancée

`src/mail/ThreadReader.jsx` (+ `src/lib/sanitize.js`, `src/index.css`) : messages du plus
ancien au plus récent, **dernier message déplié** à l'ouverture, précédents **repliés** avec
aperçu cliquable ; **citations repliées** (`collapseQuotes` → `<details>/<summary>` natifs,
`.mail-quote`) ; bascule **HTML / texte brut** ; **impression** limitée au volet
(`.print-area` + `@media print`) ; pièces jointes téléchargeables ; HTML toujours **assaini**.

Vérification : `npm run build` vert (51 modules, CSS 19,30 ko, JS 210,89 ko) ;
`./scripts/verify.sh` vert (54 passés, 1 ignoré). Reste à traiter en 6c–6d : opérateurs de
recherche (T09), libellés éditables, mise en attente, envoi programmé, raccourcis clavier.

### 5.5 Listes, vues et compteurs (T06 — livré)

Backend (`app/routers/mail.py`, `app/services/jmap_client.py`) :

- **Vues virtuelles** `starred` (Suivis, filtre `hasKeyword $flagged`) et `all-mail`
  (Tous les messages, `AND(NOT inMailbox corbeille, NOT inMailbox indésirables)`), exposées
  par `GET /mail/folders` dans l'ordre `inbox, starred, sent, drafts, all-mail, junk, trash`
  puis dossiers `custom`, compteurs `null`. `email_query` accepte désormais un filtre JMAP
  déjà construit (dossier → `inMailbox`, vue virtuelle → opérateurs), combiné à `q` par `AND`.
- **Sources de fils** : dataclass `ThreadSource` (boîte + filtre JMAP + test d'appartenance)
  unifie dossiers réels et vues virtuelles ; `thread_sources` renvoie `(sources, unavailable)`.
- **Tri unifié stable** : `candidate_order = (-receivedAt, mailbox_id)` fusionné par
  `heapq.merge` ; `thread_id` préfixé `mailbox_id:` en mode `all` ; pagination appliquée
  après fusion (`position=0`, `count=offset+page_size`).
- **Indisponibilité partielle** : en vue `all`, l'échec de lecture d'une adresse (dossiers,
  requête ou résumés) est capté (`asyncio.gather(..., return_exceptions=True)`) et remonté
  dans `unavailable: [{mailbox_id, kind, reason}]` sans faire échouer la page ; une
  sélection mono-boîte en échec renvoie une erreur HTTP.
- **Fils vs messages** : `total` compte les fils ; `message_count` porte le nombre de messages.

Frontend : `FolderList.jsx` (icônes `Star`/`AllMail`, vues virtuelles) et `ThreadList.jsx`
(`UnavailableBanner` nommant l'adresse en panne + « Réessayer » ; états de chargement
nuancés « Chargement… » / « Actualisation… »).

Vérification : `services/api/tests/test_mail.py` — transport JMAP simulé étendu à
`Email/query`, `Thread/get`, `Email/get`, `Email/set` (état + compteurs dynamiques) ;
12 tests T06 (vues virtuelles, exclusion corbeille/spam, `$flagged`, départage stable,
pagination unifiée 3 comptes, compteur après action, `unavailable`, mono-boîte en échec).
`python3 -m pytest services/api/tests/test_mail.py` : 25 passés.

### 5.6 Lecture d'un fil et action sur le bon message (T07 — livré)

Backend (`app/routers/mail.py`) :

- `GET /mail/threads/{id}` renvoie les messages **du plus ancien au plus récent**
  (ordre `Thread/get.emailIds`), avec en-têtes détaillés (`from`/`to`/`cc`/`date`),
  corps `html_body`/`text_body` et pièces jointes. Le backend **ne réécrit pas** le
  corps : accents et HTML mal formé traversent tels quels, l'assainissement est côté lecture.
- **Répondre au bon message** : `POST /mail/drafts|send` avec `in_reply_to = <id JMAP du
  message visé>` résout, côté serveur, le `Message-ID` et les `references` **de ce
  message** (`inReplyTo = [messageId]`, `references = références + messageId`, dédupliqué).
  Le frontend transmet l'identifiant du message cliqué : répondre au **premier** message
  d'un fil long utilise donc ses propres destinataires et sa référence.
- **Fils vs objet** : deux messages au même objet **sans** lien de référence restent
  deux fils distincts (`threadId` fourni par Stalwart, pas de regroupement par objet).

Frontend (`lib/sanitize.js`, `mail/ThreadReader.jsx`) — politique de contenu :

- **Images distantes bloquées par défaut** (pas de fuite de lecture vers l'expéditeur) :
  le `src` distant est retiré et l'image marquée `data-blocked-remote` jusqu'à action
  explicite « Afficher les images » du bandeau de message.
- **Images incorporées** `cid:` non résolues supprimées (pas d'icône brisée) ;
- **Liens** ouverts dans un nouvel onglet avec `rel="noopener noreferrer"` ;
- **Contenu intégré** (`iframe`, `object`, `embed`, formulaires, `script`) retiré ;
  HTML mal formé toléré par le parseur DOM.
- Affichage **message par message** déjà assuré par le volet de lecture (cartes
  dépliables) ; le mode conversation activable/désactivable relève des préférences (T16).

Vérification : 4 tests T07 dans `test_mail.py` (ordre ancien→récent, accents + HTML mal
formé conservés, réponse au 1ᵉʳ/2ᵈ message utilisant sa référence, même objet sans lien =
2 fils). `python3 -m pytest services/api/tests/test_mail.py` : 29 passés ; `npm run build`
vert (51 modules).

### 5.7 Sélection, classement, déplacement et annulation (T08 — livré)

Commande métier unique `POST /mail/messages/actions` : la barre d'actions, le menu « … »
d'une ligne, le menu clavier et les boutons du fil passent tous par elle. Le frontend
n'envoie jamais un patch différent selon la surface.

- **Sélection** : case par ligne, case « sélectionner la page » (`indeterminate` sur
  sélection partielle), et extension explicite « Sélectionner les N conversations
  correspondant à cette vue » quand la page est entièrement cochée. Changer de dossier,
  de recherche ou de page vide la sélection (on n'agit jamais sur une ligne invisible).
- **Actions couvertes** : lu / non lu, étoile / sans étoile, archiver, retour en réception,
  corbeille, restaurer, indésirable, non indésirable, suppression définitive (confirmation
  de niveau supérieur, irréversible). Le bouton « Annuler » restaure l'état antérieur.
- **Archiver un message à plusieurs libellés** : l'action retire la Réception et
  **conserve les autres `mailboxIds`** (le message reste sous ses libellés et dans
  « Tous les messages » ; repli sur le dossier Archive s'il n'avait plus de libellé).
- **Annulation fidèle** : chaque action renvoie, par message, son état antérieur exact
  (`is_unread`, `is_starred`, `mailbox_ids`). `action: "undo"` rétablit un état **hétérogène**
  (messages lus/non lus et étoilés/non étoilés mêlés) à l'identique.
- **« Tous les résultats » figé côté serveur** : le périmètre (`folder_id` + `q`) est résolu
  *au moment de la confirmation* en un ensemble de messages (`Email/query`, `collapseThreads=false`),
  indépendamment de ce que le client affiche.
- **Bilan par adresse** : chaque boîte est traitée séparément (`asyncio.gather(return_exceptions=True)`).
  Une adresse injoignable produit une entrée `results` en `error` (avec `kind`/`reason`) tandis
  que les autres aboutissent ; la boîte en panne reste intacte. Le bandeau front nomme les
  adresses en échec et propose « Annuler ».
- **Page vidée** : après la dernière action d'une page, la liste se recharge et affiche l'état
  vide ; la suppression définitive ne renvoie aucun `undo`.

Vérification : 6 tests T08 dans `test_mail.py` (archivage à libellés multiples, annulation
d'états hétérogènes, bilan par adresse avec une boîte en panne, résolution serveur du
périmètre « tous les résultats », page vide après la dernière action, suppression définitive).
`python3 -m pytest services/api/tests/test_mail.py` : 35 passés ; `npm run build` vert.

### 5.8 Libellés et recherche (T09 — livré)

#### Libellés

Un libellé Pierre est une **boîte JMAP sans rôle standard** (`role: null`), imbriquée par
`parentId`. Stalwart ne persiste **aucune couleur** : la couleur est **déduite du nom**
(`sha256(name.casefold())` → palette stable de 8 teintes), donc identique côté serveur et
côté client sans stockage supplémentaire.

| Route | Effet |
|---|---|
| `GET /mail/labels?mailbox_id=` | libellés (union des adresses en vue unifiée, ids préfixés) |
| `POST /mail/labels` (201) | crée `{name, parent_id?}` ; nom obligatoire (trim), **unicité** insensible à la casse au même niveau (409), parent validé (404) |
| `PATCH /mail/labels/{id}` (204) | renomme (`{name}`) ou déplace (`{move:true, parent_id}`) ; refus de placer un libellé sous lui-même ou un descendant (422) |
| `DELETE /mail/labels/{id}` | supprime le libellé **et ses descendants** ; réponse `{deleted, preserved}` |

- **Imbrication** : `parent_id` porte l'arbre ; la suppression détruit du plus profond au plus
  haut (Stalwart refuse une boîte ayant encore des enfants : `mailboxHasChild`).
- **Préservation des messages** : à la suppression, les messages dont le libellé était le
  **dernier rattachement** sont d'abord replacés dans la Réception (ou l'Archive) ; Stalwart
  retire ensuite le libellé des messages qui subsistent ailleurs. Un message n'est jamais
  laissé orphelin (au moins une boîte reste obligatoire).
- **Appliquer / retirer** : `POST /mail/messages/actions` avec `action: label|unlabel` et
  `label_id`. Retirer le **dernier** rattachement est **refusé** (le message reste dans son
  libellé). Le libellé est propre à chaque adresse : absent d'une boîte, cette boîte le
  signale dans son bilan `results`, les autres aboutissent.
- **Application à tout un fil** : la commande résout le fil en **tous ses messages**
  (`Thread/get.emailIds`) et applique le libellé à chacun d'eux. Les **réponses ultérieures
  ne sont pas étiquetées automatiquement** (pas de propagation « à la Gmail » dans ce lot).
- **Frontend** : `FolderList.jsx` affiche la section « Libellés » (arbre, pastille de couleur,
  compteur) avec création/renommage/sous-libellé/déplacement à la racine/suppression ;
  `ThreadList.jsx` colore les puces de libellé et propose l'étiquetage depuis la barre de
  sélection et le menu de ligne.

#### Recherche

Un **parseur unique** (`app/services/mail_search.py`) est partagé par la barre de saisie
libre et par le formulaire avancé : `parse()` analyse la requête, `build_query()` reconstruit
la requête du formulaire, `to_jmap()` la traduit en filtre `Email/query`. La saisie libre et
le formulaire produisent donc **la même requête**, donc les mêmes identifiants de résultats
(prouvé par les tests du module).

- **Grammaire livrée** : texte libre, `"expression entre guillemets"`, `from:`, `to:`, `cc:`,
  `bcc:`, `subject:`, `body:`, `label:`, `in:`, `is:read|unread|starred`, `has:attachment`,
  `after:`, `before:`, négation `-terme`, opérateur `OR`, ET implicite. Un opérateur inconnu
  (`category:x`) est **conservé comme texte libre** (comportement Gmail) plutôt que de faire
  échouer la recherche.
- **Bornes, fuseaux, dossiers** : une date seule (`AAAA-MM-JJ` ou `AAAA/MM/JJ`) est
  interprétée à `00:00:00` **UTC** ; une horodate explicite est convertie en UTC ; `after` est
  **inclusif** et `before` **exclusif** (RFC 8621). `in:anywhere|all|tous|partout` = aucune
  contrainte de dossier. Les dossiers couverts sont ceux de la boîte (Réception, Envoyés,
  Brouillons, Archives, Indésirables, Corbeille) et les libellés, via `in:`/`label:` ;
  `label:` et `in:` sont résolus **par boîte**, une cible absente valant 422 en mono-boîte et
  écartant simplement l'adresse en vue unifiée.
- **Portée** : la recherche porte sur la **boîte complète**, pas seulement la page affichée
  (`Email/query` + `collapseThreads` + `calculate_total`), `q` étant combiné par `AND` au
  dossier courant.

**`filename:`** est **reconnu mais indisponible** (422 explicite) : Stalwart 1.2.4 n'expose
aucun filtre par nom de pièce jointe (`unsupportedFilter`). Inventaire des autres opérateurs
Gmail officiels et de leur prise en charge :

| Opérateur Gmail | Prise en charge | Comportement Pierre |
|---|---|---|
| texte libre, `"expression"` | ✅ | recherche plein texte |
| `from:` `to:` `cc:` `bcc:` `subject:` `body:` | ✅ | filtre JMAP homonyme |
| `label:` | ✅ | résolu par nom (espaces via guillemets) |
| `in:` (`inbox`/`sent`/`drafts`/`trash`/`junk`/`spam`/`archive`/`anywhere`) | ✅ | dossier ou libellé ; `anywhere` = tout |
| `is:read` `is:unread` `is:starred` | ✅ | `$seen` / `$flagged` |
| `has:attachment` | ✅ | `hasAttachment` |
| `after:` `before:` | ✅ | dates UTC, `after` inclusif / `before` exclusif |
| `-` négation, `OR`, ET implicite | ✅ | `NOT` / `OR` / `AND` |
| `filename:` | ⚠️ reconnu, **indisponible** | 422 (Stalwart `unsupportedFilter`) |
| `category:`, `is:important`, `is:muted` | ✗ | replié en texte libre (non interprété) |
| `older:` `newer:` `older_than:` `newer_than:` | ✗ | texte libre (non livré) |
| `size:` `larger:` `smaller:` | ✗ | texte libre (non livré) |
| `{ }` `( )` `AROUND`, `+mot` | ✗ | texte libre (non livré) |
| `has:drive` `has:document` `has:spreadsheet` `has:presentation` `has:youtube` | ✗ | sans objet (pas de Drive) |
| `deliveredto:` `list:` `header:` `rfc822msgid` `has:userlabels` | ✗ | texte libre (non livré) |

Vérification : `services/api/tests/test_mail_search.py` (22 tests du parseur : texte, accents,
expression citée, ET/OR/négation, dates et fuseaux, `filename:` refusé, équivalence
texte ↔ formulaire, mapping JMAP) et 18 tests d'intégration T09 dans `test_mail.py`
(création/unicité/parent, section `GET /labels` sans dossiers standard, renommage + imbrication,
interdiction d'imbriquer sous un descendant, suppression préservant les messages, suppression en
profondeur d'abord, `label`/`unlabel`, non-orphelinage, recherche sur la boîte entière au-delà
de la page, par libellé, dans les indésirables, négation + `OR`, expression accentuée citée,
bornes de dates, libellé inconnu en mono-boîte, cible absente en vue unifiée). `npm run build`
vert.

### 5.9 Rédiger, répondre, transférer (T10 — livré)

Aucune route nouvelle : `POST /mail/send`, `POST /mail/drafts` et le champ `in_reply_to` du
lot 3 portent déjà envoi, brouillon et réponse. Le seul enrichissement serveur est l'exposition
de l'en-tête `Reply-To` dans le détail de fil (`reply_to`, §5 du contrat), résolu depuis le
message sélectionné.

#### Éditeur de composition

`ComposeWindow.jsx` (réécrit en T10) offre **plusieurs compositions simultanées** (fenêtres
flottantes empilées, dock), **réduction**, **agrandissement** (plein écran mobile) et
**fermeture avec conservation du brouillon** (l'autosauvegarde 10 s du lot 6a reste en place).

- **Expéditeur** : sélecteur « De » parmi les adresses de l'organisation, **modifiable en
  composition neuve**, **figé** pour une réponse ou un transfert (l'adresse d'origine de la
  conversation est imposée).
- **Destinataires** : À / Cc / Cci, **plusieurs adresses par champ** — `parseRecipients`
  découpe sur virgule, point-virgule et retour ligne, nettoie les espaces et ignore les entrées
  vides ; le **collage en bloc** d'une liste est donc accepté sans qu'une entrée vide ne casse
  l'envoi. Une adresse invalide est refusée par le serveur (**422**).
- **Objet et corps** : objet simple ; corps **riche** (gras, italique, souligné, lien, liste à
  puces, liste numérotée) via `document.execCommand`, **annuler / rétablir**, et bascule
  **texte simple ↔ HTML** (`textToHtml` convertit le texte au retour en HTML). L'éditeur n'est
  **pas contrôlé** : le DOM n'est réécrit qu'au montage ou au changement de mode, ce qui
  préserve le curseur.
- **Signature** : le bloc de signature de l'adresse (`signature_html`) est ajouté **une seule
  fois, à l'ouverture** de la composition ; les éditions ultérieures du corps ne le
  dupliquent pas.

#### Envoi : répondre, répondre à tous, transférer

`lib/compose.js` (logique pure, testée hors rendu) :

- **Répondre** : destinataire = `Reply-To` **s'il est présent**, sinon `from`. Un seul
  destinataire.
- **Répondre à tous** : reprend `to` + `cc`, **retire les adresses propres** de l'utilisateur
  (les comptes de l'organisation) et **déduplique** (une adresse déjà en À n'est pas répétée en
  Cc) ; le `Cc` est affiché automatiquement si non vide.
- **Transférer** : objet préfixé `Fwd:` (`replySubject` n'ajoute le préfixe qu'une fois),
  citation de l'original (`quoteForward`, en-tête « ---------- Message transféré ---------- »)
  et **pièces jointes d'origine repréparées** — la référence signée HMAC du fil rejoint
  directement `attachment_ids`.
- La réponse construit `inReplyTo` / `references` **côté serveur** depuis le message
  sélectionné (mécanisme T07) : la réponse reste **attachée au bon fil**. Le client transmet
  `in_reply_to = <id JMAP du message>` et la citation de ce message précis.

#### En-têtes et corps cohérents

Le destinataire réel reçoit les bons en-têtes (`To`/`Cc`/`Reply-To`) et un corps **texte et
HTML cohérents** : `Email/set` écrit `textBody` et `htmlBody` ; à l'envoi, `EmailSubmission/set`
place la copie dans **Envoyés**, retire `$draft` et marque `$seen`.

Vérification : 5 tests d'intégration T10 dans `test_mail.py` (`reply_to` exposé / vide,
plusieurs destinataires et copies (À/Cc/Cci) transmis au `Email/set`, adresse invalide → 422,
la pièce jointe d'origine rejoint le brouillon de transfert). `npm run build` vert.

### 5.10 Sauvegarde et reprise des brouillons (T11 — livré)

Aucune route nouvelle : la garantie serveur du lot 3 (`ifInState` + verrou
`pg_advisory_xact_lock` par brouillon) reste la **référence de version** ; T11 apporte ce qui
manquait côté client — reprise, sérialisation et états honnêtes.

#### Identifiant stable et copie locale

- **Identifiant d'application stable** (`compose-<n>`, `emptyCompose`) : une composition garde la
  même clé tant qu'elle vit, même si l'identifiant JMAP du brouillon (`draftId`) change à chaque
  enregistrement.
- **Copie locale récupérable** (`lib/drafts.js`, `localStorage` `pierre.workspace.drafts`) :
  écrite **avant** chaque aller-retour réseau, sous la clé d'application. Elle est **séparée de
  la version confirmée par le serveur** (`draftId`) et survit au rechargement.
- **Durée et purge** : `LOCAL_DRAFT_TTL_MS` = **7 jours**, purge **à la lecture**
  (`listLocalDrafts`) des copies périmées ; purge immédiate après un **envoi réussi**
  (`clearLocalDraft`).

#### Sérialisation et réponses dans le désordre

- Les enregistrements d'une **même composition** sont **sérialisés** : une édition pendant une
  requête en vol déclenche un **nouvel enregistrement à la fin du premier**, jamais une requête
  doublée (aucun brouillon résiduel).
- Chaque requête porte un **jeton d'ordre** ; une réponse **tardive** est **ignorée** au lieu
  d'écraser un état plus récent.
- Un **409** (une autre sauvegarde a remplacé le brouillon — conflit, par exemple entre deux
  onglets) passe la composition en état **« à reprendre »** : la copie locale est conservée, un
  bouton **Reprendre** relance l'enregistrement.

#### Rythme, fermeture et envoi

- **Rythme du contrat** : autosauvegarde toutes les 10 s (`AUTOSAVE_MS`).
- **Tentative immédiate** à la **réduction** et à la **fermeture** : `closeCompose` écrit la copie
  locale avant de retirer la fenêtre.
- **États visibles** : « Enregistrement… » (saving), « Enregistré » (saved), « à reprendre »
  (conflict) ; toute édition de contenu après une confirmation repasse « à sauvegarder ».
- **Envoi pendant une sauvegarde** : `sendCompose` **attend** l'enregistrement en vol, envoie avec
  le `draftId` confirmé (le brouillon intermédiaire est bien remplacé), puis **purge la copie
  locale** — une sauvegarde ancienne ne peut plus faire réapparaître le brouillon.
- **Reprise au chargement** : les copies locales encore valides réapparaissent avec leur
  identifiant stable, pour repartir de la dernière version écrite.

Vérification : 2 tests d'intégration T11 dans `test_mail.py` (un envoi avec `draft_id` retire le
brouillon confirmé et range une seule copie dans Envoyés ; deux enregistrements successifs
remplacent le brouillon précédent — transport JMAP simulé étendu à `Identity/get` et
`EmailSubmission/set` avec `onSuccessUpdateEmail`, identifiants de création uniques).
`npm run build` vert.

### 5.11 Pièces jointes de bout en bout (T12 — livré)

Objectif : joindre, suivre, retirer, reprendre et relire des pièces jointes sans jamais mentir
sur leur état, jusqu'aux limites réelles du serveur.

#### Limites réelles (fichier et total)

- `MAIL_MAX_ATTACHMENT_BYTES` (fichier, défaut **50 Mo**) et `MAIL_MAX_ATTACHMENTS_BYTES`
  (total du message, défaut **50 Mo**) sont lues au démarrage (`app/config.py`) — mêmes valeurs
  que `maxSizeUpload` de Stalwart.
- Le dépôt (`POST /mail/attachments`) et l'envoi (`POST /mail/send`) répondent **413** en nommant
  la limite (`size_limit_label` : « 50 Mo » pour une limite ronde, sinon la valeur en octets). Un
  dépassement **total** est refusé **avant** tout envoi JMAP.

#### Références signées et association

- `blob_id` est un **jeton HMAC** scellant `(mailbox_id, blobId, nom, type, taille)` : le client
  ne l'interprète jamais, il le transmet tel quel ; `resolve_attachment` refuse une référence
  émise pour une **autre boîte** (404).
- Chaque pièce est associée à sa **composition** (clé d'application `att-<n>`) et déposée pour le
  **compte** de la fenêtre : un brouillon reprise locale ne réémet que les pièces **déposées**
  (`done`), jamais un `File` en mémoire.

#### Dépôt côté client (glisser-déposer, progression, annulation, reprise)

- Sélecteur **multi-fichiers** (« Joindre »), bouton **« Insérer une image »** (éditeur enrichi)
  et **glisser-déposer** sur toute la fenêtre : les **images** vont dans le corps, les autres
  fichiers en pièces jointes classiques.
- Dépôt **asynchrone découplé** de la liste (`XMLHttpRequest` pour la progression réelle,
  `AbortController` pour l'annulation) : états `uploading` (barre + pourcentage), `error`,
  `canceled`, `done` ; actions **Aperçu**, **Annuler**, **Réessayer**, **Retirer** par pièce.
- Fichiers de **même nom** : chaque pièce porte une clé stable distincte, aucune collision.

#### Images incorporées (inline complet)

- Le dépôt `inline=true` renvoie un `cid` (= `blobId`) ; le client insère `<img src="cid:…">`
  dans le corps dès que le dépôt aboutit.
- À l'envoi, `inline_ids` (sous-ensemble de `attachment_ids`) marque ces blobs `disposition:
  inline` (partie rattachée au corps, pas une pièce jointe classique).
- À la lecture, le détail de fil expose `cid` + `inline` ; `sanitize.js` **résout** les
  `src="cid:…"` vers la pièce correspondante (flux authentifié → URL d'objet locale) et retire
  celles restées sans correspondance.

#### Aperçu et téléchargement

- Aperçu par **surcouche** pour la liste blanche sûre — **image, PDF, texte brut** (miroir exact
  de `can_inline` côté API) ; téléchargement par **flux authentifié** (l'en-tête `Authorization`
  ne peut pas être porté par une simple balise `<a download>`), enregistré sous son nom d'origine.

#### Envoyer pendant un dépôt

- Comportement **explicite** : `sendCompose` **attend** tous les dépôts en vol
  (`Promise.allSettled`) puis envoie ; si une pièce est en échec, annulée ou en cours, l'envoi est
  **bloqué** avec un message clair (« relance-la, annule-la ou retire-la ») plutôt que de
  l'omettre silencieusement.

Vérification : 13 tests d'intégration T12 dans `test_mail.py` (octets identiques au dépôt et au
téléchargement, nom accentué, fichier vide, 413 fichier, 413 Stalwart, 502 interruption, 404
autre boîte, `inline` sélectif, deux noms identiques, 413 total, image incorporée `cid`,
exposition `cid`/`inline`/`size`). `npm run build` vert.

### 5.12 Envoi unique et état honnête (T13 — livré)

#### Clé d'idempotence et trace durable

- Un envoi porte une `client_key` **stable par intention**, fournie par le client. Le serveur en
  dérive un `Message-ID` déterministe `<client_key@domaine>`, posé sur le message à la création
  (`header:Message-ID:asMessageIds`, RFC 8621 §4.6 — la propriété `messageId` est immuable). C'est la
  **trace durable** de la soumission.
- Avant **toute** nouvelle soumission, le serveur **réconcilie** : `Email/query` (filtre
  `header:Message-ID`) retrouve un message portant cette trace. Encore `$draft` ⇒ la soumission
  précédente n'a pas abouti et est reprise sur **ce** message ; déjà rangé dans Envoyés ⇒ l'envoi est
  confirmé (`accepted`). Jamais de seconde remise aveugle.
- Les envois d'une même intention sont **sérialisés** (verrou `pg_advisory_xact_lock` sur la trace) :
  double clic et double onglet ne créent pas deux messages. Le client ajoute une garde (`sendTrackers`)
  qui ne relance pas un envoi déjà en vol.

#### États et validation serveur

- États distincts : brouillon (`saved`), en cours (`sending`), **accepté par le serveur** (`accepted`,
  201), échec (`error`), **incertain** (`uncertain`, 202).
- Validation serveur : destinataires (**422** si une adresse est invalide) et identité d'envoi
  (**422** si aucune `Identity` ne correspond à l'adresse de la boîte — identité absente, non panne
  passagère).
- **202 incertain** : réponse perdue, timeout ou 5xx alors que l'acceptation est possible. Le message
  et sa trace restent en place ; l'interface l'annonce honnêtement (« a peut-être été accepté ») avec
  l'action « Revérifier l'envoi » qui rejoue la **même** intention (réconciliation).

#### Rejet ultérieur par le relais (DSN)

- Un rejet par le relais **après** acceptation (rebond asynchrone, DSN) **n'est pas** traité dans ce
  lot : à ce stade la remise est engagée au niveau SMTP ; le rejet arrive ensuite dans la boîte de
  l'expéditeur (message de rebond), pas dans la réponse HTTP. La réponse `accepted` ne concerne donc
  que l'acceptation par le serveur, jamais la livraison finale. Le suivi des DSN (état « rejeté ») est
  reporté (T20).

Vérification : 6 tests d'intégration T13 dans `test_mail.py` (clé manquante ⇒ 422, une seule remise
par intention, incertain 202 sans rejeu, réconciliation après incertain, identité absente ⇒ 422,
destinataire invalide ⇒ 422) ; filtre `header` simulé dans le transport de test. `npm run build` vert.

### 5.13 Annuler ou programmer un envoi (T14 — livré)

#### Mise en attente **native** (Stalwart) — base gelée

- Délai d'annulation et envoi programmé reposent sur la mise en attente **native** de Stalwart :
  `EmailSubmission/set` avec `envelope.mailFrom.parameters` portant `HOLDFOR` (délai) ou
  `HOLDUNTIL` (date), extension `FUTURERELEASE` (RFC 4865) annoncée par la session
  (`maxDelayedSend` = 2 592 000 s ≈ 30 j). **Aucune migration worker/file** : `db/init.sql` reste gelé.
- La remise est **réellement retenue côté serveur** (le message n'est pas encore parti), pas un
  simple bouton masqué : la soumission renvoie `sendAt` et `undoStatus: "pending"`.

#### Contrat

- `POST /api/mail/send` accepte `undo_delay` (∈ `5/10/20/30` s) **ou** `send_at` (ISO à **fuseau
  explicite**), **exclusifs** ; réponse **201 `scheduled`** (`submission_id`, `send_at`,
  `can_cancel`, `delay_seconds`). L'idempotence T13 est **préservée** (même `client_key`).
- `GET /api/mail/scheduled?mailbox_id=` liste les remises en attente, triées par `send_at`.
- `POST /api/mail/scheduled/{submission_id}` : `cancel` (annule **et replace le message dans
  Brouillons**) ; `reschedule` (annule puis recrée à la nouvelle date). Remise déjà partie ⇒
  **409** (`cannotUnsend`).

#### Front

- `ComposeWindow.jsx` : barème « Annuler après 5/10/20/30 s » et panneau « Programmer l'envoi »
  (date-heure locale convertie en instant à fuseau, raccourcis Ce soir / Demain 8 h / Lundi 8 h).
- Vue **« Programmés »** (dossier virtuel `scheduled`, **mono-boîte uniquement**) rendue par
  `ScheduledList.jsx` : liste, échéance, annuler, replanifier. Distincte de « En attente » (T15).
- Après un envoi retenu par un délai, une annonce (`UndoSendToast`) affiche le **décompte réel** et
  permet l'annulation au **clavier** (« z ») ou au clic ; à zéro, la remise part et l'annonce disparaît.

Vérification : 11 tests d'intégration T14 dans `test_mail.py` (retenue réelle côté serveur, barème,
exclusivité délai/date, fuseau explicite et futur requis, normalisation UTC, liste, portée par boîte,
annulation → Brouillons, `cannotUnsend`, replanification, 404). `npm run build` vert.

### 5.14 Mise en attente, silence et rétention (T15 — livré)

#### Mécanique — mots-clés + dossier réel (Stalwart 1.2.4 n'a pas de snooze natif)

- **Mise en attente d'un fil** : l'application pose deux mots-clés JMAP sur **tous les messages**
  du fil — `$snoozed` (présence) et `$snoozed-until:<iso-z>` (échéance, instant à **fuseau
  explicite**) — puis déplace le fil dans le dossier réel **« En attente »** (`role: "snoozed"`,
  créé au premier usage). Stalwart minuscule les mots-clés (`$snoozed-until:2026-12-10t08:00:00z`)
  mais `hasKeyword` reste insensible à la casse.
- **Retour automatique** : une **tâche de fond** du service API (`lifespan`, boucle
  `snooze_wakeup_loop`, cadence `MAIL_SNOOZE_POLL_SECONDS` = 60 s) cherche les fils dont
  l'échéance est passée et les **réactive** (retrait des mots-clés, retour en Réception). Elle est
  protégée par un **verrou consultatif PostgreSQL** (`pg_try_advisory_lock`, clé `SNOOZE_LOCK_KEY`)
  : un seul processus balaie, les **réveils simultanés** ne se doublent pas. La boucle **reprend
  après redémarrage** (l'échéance vit dans les mots-clés, pas en mémoire) ; **le navigateur peut
  être fermé**, le réveil reste serveur.
- **Réponse avant l'échéance** : une réponse arrivant dans le fil réveillé ailleurs retombe en
  Réception ; l'utilisateur peut **Réactiver maintenant** (`unsnooze`) pour effacer l'échéance sans
  attendre.
- **Ignorer / réactiver** : `mute` pose `$muted` et **archive** le fil — les réponses ultérieures
  n'apparaissent plus dans la Réception (déduction serveur, `reconcile_muted`) ; `unmute` rétablit
  l'annonce. C'est le « Mute » de Gmail, sans règle de filtre.
- **Vues distinctes** : « En attente » est un **dossier JMAP réel** (`role: "snoozed"`, rendu par
  `ThreadList`) ; « Programmés » (T14) reste un **dossier virtuel mono-boîte** (`ScheduledList`).
  Un fil mis en attente **quitte la Réception** et n'apparaît pas dans « Programmés ».

#### Rétention — vérifiée, exposée comme **indicative**

- Politique réelle Stalwart : `expungeTrashAfter` = 2 592 000 000 ms (**30 j**) sur Corbeille et
  Indésirables → `MAIL_RETENTION_DAYS` = 30. Les dossiers purgés (`trash`, `junk`) portent
  `retention_days` dans `GET /mail/folders` ; chaque message expose `expires_at`. Le bandeau de
  dossier et le badge « Expire le … » le disent **explicitement indicatif** : c'est **Stalwart qui
  décide** la purge, l'application ne la garantit pas.

#### Contrat

- `POST /api/mail/messages/actions` : `snooze` (avec `until`, **strictement futur** et **à fuseau
  explicite**, sinon **422**), `unsnooze`, `mute`, `unmute`. `GET /mail/threads` expose `is_muted`,
  `snoozed_until`, `expires_at`.

#### Front

- `SnoozeMenu.jsx` : raccourcis **Ce soir (18 h) / Demain (8 h) / Ce week-end (samedi 8 h) / Lundi
  prochain (8 h)** + « Choisir une date… » (`datetime-local` converti en instant via
  `isoFromLocalInput`). Les raccourcis déjà passés sont **omis** (jamais d'échéance dans le passé).
- `ThreadList`/`ThreadReader` : badges « En attente jusqu'au … », « Ignoré », « Expire le … » ;
  entrée de menu conditionnelle « Mettre en attente » / « Modifier la mise en attente » selon
  `snoozed_until`. `mute`/`snooze` **retirent le fil de la vue courante** (comme archiver/supprimer).

#### Écart avec Gmail (assumé)

- Stalwart **n'a pas de snooze natif** : on le simule par mots-clés + dossier (`role: "snoozed"`) +
  tâche de fond — là où Gmail le fait côté serveur Google, **sans** dossier « En attente » visible
  dans la navigation (le nôtre est un vrai dossier, donc **inspectable**).
- **Pas de « réveil à une réponse »** propre à Gmail en une seule action : ici, une réponse ramène
  le fil en Réception par le jeu normal des mots-clés ; « Ignorer » est un `$muted` + archivage,
  **sans** moteur de règles (règles/filtres = T17).
- La **rétention** est celle de Stalwart (30 j, indicative), pas la rétention Gmail (Corbeille 30 j
  mais Spam 30 j configurables côté Google) — l'application **affiche** l'échéance sans la piloter.

Vérification : backend T15 vert (actions `snooze`/`unsnooze`/`mute`/`unmute`, dossier `snoozed`,
réveil par tâche de fond, rétention exposée) ; `npm run build` vert.

### 5.15 Préférences personnelles, identités et tri (T16 — livré)

#### Portée de ce lot

- **Identités par adresse** : la fenêtre **Réglages** (`PreferencesDialog.jsx`, entrée « Réglages »
  dans le rail de navigation) branche enfin l'endpoint serveur
  `PATCH /mail/accounts/{id}/settings` — **nom affiché**, **couleur** et **signature** de chaque
  adresse. Les adresses sont **indépendantes** : enregistrer `reservation@` ne touche pas
  `contact@` (persisté dans la table `mailboxes`, par `mailbox_id`).
- **Préférences personnelles** : tri de la liste des conversations — **Plus récent d'abord**
  (défaut, ordre serveur), **Non lus d'abord**, **Suivis d'abord**. Réglable depuis la fenêtre
  Réglages **et** par un sélecteur compact dans l'en-tête de liste.

#### Stockage — local, **par utilisateur**

- Les préférences d'affichage vivent dans le stockage local (`lib/prefs.js`, clé
  `pierre.workspace.prefs`), indexées par **identifiant d'utilisateur** : deux membres d'une même
  organisation sur un même poste gardent des réglages **distincts** (critère de recette), et ils
  **survivent à la reconnexion**. La base reste **gelée** (`db/init.sql` intact) — décision du
  propriétaire : pas de nouvelle table serveur pour ce lot.
- Le **tri est stable** (`sortThreads`) : à critère égal (tous lus, ou tous non suivis), l'ordre du
  serveur (date décroissante) est conservé — le rendu en **vue unifiée** reste cohérent.

#### Écart avec Gmail (assumé)

- Gmail persiste les préférences **côté serveur** (compte Google) ; ici, pour ne pas toucher la base
  gelée, l'affichage est réglé **par navigateur**. Conséquence : les préférences ne suivent pas d'un
  poste à l'autre (les **identités**, elles, suivent car elles sont en base).
- Le cahier mentionne d'autres préférences (densité, panneau de lecture, durée d'annulation,
  mode conversation, langue/fuseau) et les vues « importants » / « catégories » : **hors périmètre
  de ce lot** (arbitrage avec le propriétaire), à reprendre plus tard. La règle de classement des
  catégories et son comportement après correction manuelle restent à définir.

Vérification : `npm run build` vert (61 modules) ; backend inchangé (`PATCH .../settings` déjà en
place et testé).

### 5.16 Règles de classement — filtres Sieve (T17 — tranche A)

#### Portée livrée (tranche A arbitrée avec le propriétaire)

- **Écran des règles** : `RulesDialog.jsx`, ouvert par « Règles et filtres » dans le rail (actif
  seulement quand **une adresse** est sélectionnée — une règle appartient à une boîte). Cartes de
  règles : nom, activation, mode « toutes / au moins une », critères et actions cumulables, ordre
  ↑↓, suppression. Enregistrer / **Aperçu** / **Appliquer aux messages reçus**.
- **Persistance serveur** : les règles vivent dans un **script Sieve unique actif** de la boîte
  (Stalwart, `SieveScript/get|set`, RFC 9661, nom `Pierre — règles`). Le classement s'exécute donc
  **à l'arrivée, navigateur fermé**. **Aucune migration** : la liste structurée est embarquée dans
  un commentaire du script (JSON base64, préfixe `# pierre-rules-v1:`) et relue au chargement
  (**base gelée** intacte).
- **Application rétroactive** (`POST /filters/apply`, bornée) et **prévisualisation**
  (`POST /filters/preview`, **aucune écriture**) via le même évaluateur pur en mémoire.
- **Isolation par boîte** : chaque script est propre à une adresse ; une règle de `contact@`
  n'agit **pas** sur `reservations@`.

#### Modèle de critères et d'actions

- Critères : `from` · `to` · `cc` · `subject` · `body` · `size_over` · `size_under`, opérateurs
  `contains` · `is` · `not_contains` · `not_is`. Actions : `move` (déplacement exclusif),
  `label` (reste en réception), `mark_read`, `star`, `delete` (→ Corbeille), `forward`.
- **Ordre** : les règles sont évaluées dans l'ordre de l'écran ; **toutes** celles qui correspondent
  s'appliquent (actions cumulées : un `move` fixe le rangement, un `label` ajoute un rattachement).
- `body` **déclare** l'extension Sieve `body` (sinon `invalidSieve`) ; `fileinto` cible le **nom**
  de la boîte (Stalwart en anglais), l'application rétroactive cible son **identifiant JMAP** — les
  deux tables sont préparées par `filter_targets`.

#### Écart avec Gmail (assumé)

- Persistance dans un **script Sieve** plutôt qu'en base : choix contraint par la **base gelée**
  (pas de table `mail_rules`). Conséquence : le **script actif est unique par boîte** et un script
  tiers portant un autre nom n'est **pas** touché.
- Reportés : le **répondeur d'absence** (`vacationresponse`, RFC 9073) est désormais **livré**
  (**tranche B**, voir §5.17) ; le **blocage d'expéditeur**, les **modèles** de réponse et les
  **suggestions de destinataires** bornées au périmètre sont désormais **livrés** (**tranches C/D**,
  voir §5.18). Le `body` de la prévisualisation s'appuie sur l'**aperçu** du message (pas de
  téléchargement du corps complet).

Vérification : `pytest services/api/tests/test_mail.py -k "filters or preview or apply"`
(17 tests) ; `python3 -m py_compile` des trois fichiers backend ; `npm run build`.

### 5.17 Répondeur d'absence (T17 — tranche B)

#### Portée livrée

- **Écran** : section « Répondeur d'absence » de la fenêtre **Réglages** (`PreferencesDialog.jsx`,
  engrenage du rail) — un formulaire **par adresse** : case d'activation, bornes « Début / Fin »
  (`datetime-local`, **optionnelles**), objet et message, bouton d'activation/désactivation.
- **Persistance serveur** : le répondeur est un **singleton natif** Stalwart exposé par la capacité
  `urn:ietf:params:jmap:vacationresponse` (RFC 9073 `VacationResponse/get|set`). La réponse part
  donc **côté serveur, navigateur fermé**. **Aucune migration** (**base gelée** intacte) : rien
  n'est écrit en base — l'état vit dans le compte de messagerie.

#### Bornes et garde-fou

- **Dates bornées** : `from_date` / `to_date` encadrent la période d'absence et sont **optionnelles**.
  Un **fuseau explicite** est exigé à la saisie (sinon **422**), les dates sont **normalisées en
  UTC**, et `from_date` doit précéder `to_date` (sinon **422**). Sans bornes, le répondeur court
  tant qu'il reste activé.
- **Désactivation propre** : couper le répondeur efface bornes et message, laissant l'état
  `isEnabled: false` (bordures à `null`).
- **Anti-boucle (garde-fou)** : Stalwart applique la **RFC 3834** — il **ne renvoie pas** de
  réponse automatique à un message déjà marqué `Auto-Submitted: auto-replied`. **Vérifié en live** :
  aucune protection applicative n'est nécessaire côté Pierre. Le formulaire le rappelle en note.
- **Isolation par boîte** : le répondeur est propre à **une adresse** ; activer celui de `contact@`
  n'agit **pas** sur `reservations@`.

#### Écart avec Gmail (assumé)

- Gmail expose un répondeur par compte ; ici il est **par adresse** (mono-boîte obligatoire) et
  **natif Stalwart** (pas de table `mail_rules`), cohérent avec la contrainte de **base gelée**.

Vérification : `pytest services/api/tests/test_mail.py -k vacation` (**8 tests**) ;
`python3 -m py_compile` des fichiers backend ; `npm run build`.

### 5.18 Blocage d'expéditeur, modèles et suggestions (T17 — tranches C/D)

#### Blocage d'expéditeur (tranche C)

- **Écran** : section « Expéditeurs bloqués » de `RulesDialog.jsx` — liste de blocages, portée
  **adresse exacte** ou **domaine entier**, ajout/retrait, bouton « Enregistrer les blocages ».
- **Effet** : un message entrant d'un expéditeur bloqué est **rejeté à l'arrivée** (`discard` Sieve,
  **avant** tout classement). **Persistance serveur** dans le **même script Sieve actif** que les
  règles (commentaire dédié `# pierre-blocks-v1:`) : **aucune migration** (**base gelée** intacte),
  un seul script actif par boîte. Enregistrer les blocages **préserve** les règles, et inversement.
- **Normalisation** : adresses abaissées en minuscules, domaine sans `@` ; doublon `(portée, valeur)`
  refusé (**422**). **Mono-boîte obligatoire** ; **isolation par adresse** (comme les règles).

#### Modèles de réponse (tranche D)

- **Réglages** : section « Modèles de réponse » (`PreferencesDialog.jsx`) — nom, objet (optionnel),
  corps ; ajout/édition/suppression. **Persistance client** (`localStorage`, clé par `user.id`),
  comme les préférences (T16) : rien n'est envoyé au serveur (**base gelée**).
- **Insertion** : bouton « Modèle » de la fenêtre de rédaction — l'objet du modèle est repris
  (s'il est renseigné) et le corps est posé **au curseur** (éditeur enrichi ou texte simple). Le
  contenu inséré reste **éditable** : c'est un point de départ, jamais un verrou.

#### Suggestions de destinataires (tranche D)

- **Bornées au périmètre autorisé** : uniquement les **adresses de l'organisation** et les
  **correspondants récents** (expéditeurs des conversations chargées). Aucune adresse extérieure
  arbitraire n'est proposée. Choisir une suggestion remplace le fragment en cours de frappe et
  laisse une virgule pour enchaîner ; la **saisie libre** reste toujours possible (jamais de blocage).

Vérification : `pytest services/api/tests/test_mail.py -k "block or build_script or filters"` ;
`npm run build`.

### 5.19 Synchronisation, reconnexion (T18 — tranche A)

#### Fraîcheur des vues — états JMAP + push

- **Types suivis** : `Mailbox` (dossiers, libellés, compteurs), `Email` (messages et mots-clés
  étoile/lu), `Thread` (fils) et `EmailSubmission` (envois retenus). Un état se lit **à vide**
  (`Foo/get` à `ids: []`) : connaître l'état ne charge aucun objet.
- **Rattrapage** : le client mémorise ses états (`localStorage`, clé `pierre.workspace.sync`,
  **par utilisateur puis par adresse**) et demande `POST /mail/sync/changes` au réveil. Le serveur
  répond `states` (nouveaux états), `changed` (types ayant bougé) et `resync` (types **trop
  anciens** : `cannotCalculateChanges` ⇒ rechargement complet de la vue). Un type absent du body est
  **amorcé** : le premier appel ne rafraîchit rien.
- **Push natif** : `GET /mail/sync/events` relaie le flux `eventSourceUrl` de Stalwart (SSE,
  RFC 8620 §7.3). Le navigateur s'abonne en **`fetch`** (le jeton voyage dans l'en-tête
  `Authorization`, qu'`EventSource` ne permet pas de poser). Le relais ne transmet que les **types
  suivis**, sous forme `data: {"changed": {...}}` ; les `ping` du serveur deviennent des
  commentaires de maintien.

#### Reconnexion et repli

- **Réveils** : au retour au premier plan (`focus`), à la reconnexion réseau (`online`), au
  changement de visibilité et par **sondage de secours toutes les 30 s**, le client lance le **même
  rattrapage**. Flux coupé, proxy sans SSE ou boîte sans `eventSourceUrl` (**503**
  `pushUnavailable`) : le sondage prend le relais, sans intervention.
- **Un seul rattrapage à la fois** (verrou client) : push, réveil et sondage ne s'empilent pas.
- **Vue unifiée** : chaque adresse est interrogée séparément (la synchronisation est **mono-boîte**).

Écart avec Gmail (assumé) : SSE natif Stalwart uniquement (pas de canal de push binaire
sélectionnable). Le **mode hors connexion** — cache local, file d'actions, indicateur « local /
en attente réseau » — est livré dans la **tranche B** (§5.20).

Vérification : `pytest services/api/tests/test_mail.py -k sync` ; `npm run build`.

### 5.20 Mode hors connexion (T18 — tranche B)

#### Périmètre et activation

- **Opt-in** : rien n'est conservé localement tant que l'interrupteur **Réglages → Hors connexion**
  n'est pas activé (préférence locale, **par utilisateur**).
- **Cloisonnement** : le cache est isolé **utilisateur → organisation → adresse** (base IndexedDB
  `pierre.workspace.offline`). Deux comptes d'un même poste ne partagent jamais rien ; un changement
  de compte ou la déconnexion **purge** ce qui appartenait au précédent.
- **Appareil partagé** : quand ce réglage est actif, la copie locale vit **en mémoire seulement** —
  elle est vidée à la fermeture de l'onglet, rien n'est écrit sur le disque.

#### Ce qui est conservé

- **Listes de conversations** (dossier, page, recherche) et **fils ouverts** : la lecture se poursuit
  hors connexion, signalée par l'**indicateur « local »**.
- **Pièces jointes déjà ouvertes** : contenu binaire conservé (aperçu et téléchargement hors réseau).
- **File d'actions** : marquer lu/non lu, étoile, libellés, archive, déplacement, mise en attente et
  **sauvegarde de brouillon**. Les **envois** ne sont **jamais** mis en file : la remise reste
  explicite et idempotente (T13).
- **Bornes** : 30 jours et 200 Mo, avec purge des usages les plus anciens (**LRU**). Un bouton
  **Vider le cache** efface immédiatement cache et file.

#### Fraîcheur et rejeu

- **Indicateur** : un bandeau signale « Messages affichés depuis la copie locale » et « N actions en
  attente réseau » ; une action de classement mise en file l'annonce dans le bilan, un brouillon
  « en attente réseau » dans sa fenêtre de rédaction.
- **Rejeu** : au retour du réseau (`online`, réveil, sondage), la file part **dans l'ordre**. Un refus
  définitif (4xx) est abandonné ; une panne réseau laisse l'action en file pour un nouvel essai.
- **Architecture** : tout est **front** (IndexedDB) — **aucune route ni migration** nouvelle ; le
  contrat d'API reste inchangé.

Écart avec Gmail (assumé) : le contenu conservé se limite à ce qui a **déjà été ouvert** (pas de
préchargement d'une fenêtre glissante) ; l'**envoi** hors connexion n'est pas proposé.

Vérification : `npm run build` (seule vérification front).

### 5.21 Clavier, accessibilité et confort de lecture (T19 — livré)

Tout est **front** : **aucune route ni migration** (base gelée intacte). Cible **WCAG 2.2 AA**.

#### Raccourcis clavier (type Gmail, activés par défaut)

- Schéma « lettres seules » : `j`/`k` (conversation suivante/précédente), `Entrée` (ouvrir),
  `u` (revenir à la liste), `c` (nouveau message), `/` (aller à la recherche), `?` (aide),
  `e` (archiver), `r`/`a`/`f` (répondre / répondre à tous / transférer), `z` (annuler la
  dernière action). La ligne focalisée garde ses propres commandes : `x`, `e`, `s`, `u`, `#`,
  `Suppr`.
- **Activables / désactivables** dans **Réglages → Raccourcis et accessibilité**
  (`prefs.shortcuts`, préférence **locale par utilisateur**). Aucune commande globale ne se
  déclenche pendant une saisie (champ de formulaire ou éditeur de texte), ni quand un dialogue
  modal est ouvert, ni avec `Ctrl`/`Cmd`/`Alt`.
- **Aide intégrée** : panneau « ? » (`ShortcutsHelp.jsx`) déclenché par la touche `?` **et**
  depuis les Réglages ; il se nomme, se ferme sur `Échap` et **rend le focus** à son déclencheur.

#### Gestion du focus (menus, tiroirs, rédaction, dialogues)

- Un hook unique `useFocusScope` (`lib/focus.js`) assure, pour chaque surface qui prend la main :
  **entrée du focus** (point d'entrée désigné le cas échéant), **piège à tabulation** (dialogues,
  tiroirs), **navigation par flèches** des `menuitem` (menus), **fermeture sur `Échap`** et
  **retour du focus au déclencheur** à la fermeture.
- Surfaces couvertes : menus de ligne, sélecteur de boîtes, sélecteur de libellés, mise en
  attente, menu de modèles de la rédaction, tiroir de navigation (messagerie et coquille
  Workspace), fenêtres Réglages et Règles, confirmation de suppression, aperçu de pièce jointe,
  panneau d'aide.
- **Fenêtre de rédaction** : non modale (elle flotte au-dessus de la boîte) → **pas de piège**,
  le focus entre par le champ « À » et `Échap` y est **laissé passer**. Après suppression d'une
  ligne, le focus est reposé **en tête de liste** (la ligne visée ayant disparu).
- **Noms accessibles** : contrôles d'icône nommés (`aria-label`), lignes de conversation décrites
  (expéditeur, objet, date, non-lu), régions **live** (`role="status"`) pour le bilan d'action,
  l'envoi retenu et le statut de sauvegarde/envoi de la rédaction.

#### Confort de lecture

- **Densité des listes** : « Confortable » (défaut) ou « Compacte » (`prefs.density`), appliquée
  par une classe sur la racine de l'espace de travail.
- **Mouvement réduit** : `@media (prefers-reduced-motion: reduce)` neutralise animations et
  transitions (dont les repères animés), sur le réglage du système.
- **Focus visible** : anneau de focus global (`:focus-visible`) sur liens, boutons, champs,
  résumés et éléments `tabindex`.

Vérification : `npm run build` (seule vérification front) ; parcours clavier
recherche → ouverture → réponse → pièce jointe → envoi à recette manuelle (VoiceOver/Safari ou
NVDA/Firefox).

### 5.22 Fonctions étendues — message & confort (T20, tranche A — livré)

Périmètre arbitré : **« message & confort »**. Base **gelée** intacte (aucune migration).

#### Recherche avancée restante (compléments T09)

Le parseur unique `mail_search.py` et son miroir client `lib/mailSearch.js` couvrent désormais
**toute** la grammaire du formulaire : états étendus (`is:read|unread|starred|important|muted|snoozed`,
`has:attachment`), bornes de **taille** (`larger:`/`smaller:`, unités K/M/G ; `size:` = alias de
`larger:`) et d'**ancienneté relative** (`older_than:`/`newer_than:`, unités `d/m/y` → bornes absolues
`before:`/`after:`). L'ordre canonique de la requête reconstruite reste significatif
(`larger, smaller, older_than, newer_than, is:…`) : saisie libre et formulaire produisent les **mêmes
critères**. `AdvancedSearch.jsx` expose les nouveaux champs et cases.

#### Importance (façon Gmail, `$important`)

- Marquer / ne plus marquer important depuis la **barre d'actions**, le **menu de ligne** et la
  **barre du fil** (icône fanion) ; actions `important`/`unimportant` de
  `POST /mail/messages/actions`.
- C'est un **mot-clé JMAP** (`$important`) posé sur tous les messages du fil — **aucune colonne ni
  migration** (base gelée). `is_important` est exposé par `GET /mail/threads` et le détail de fil ;
  une pastille « Important » le signale dans la liste.
- Notable : `is:important` **recherche** au niveau de la boîte entière (le mot-clé est un critère
  `Email/query` natif).

#### Télécharger l'original (`.eml`)

`GET /mail/messages/{message_id}/source?mailbox_id=` (mono-boîte) restitue les **octets RFC 5322**
tels que reçus (`Email/get` → propriété `blobId`, RFC 8621 §4.1.1) en tant que `message/rfc822` avec
`Content-Disposition: attachment` et un nom dérivé de l'objet (`source_filename`). Front :
`downloadMessageSource()` (`lib/attachments.js`) puis bouton « Télécharger l’original » sur chaque
message déplié.

#### Transférer en pièce jointe

Le message d'origine est joint **tel quel** (`.eml`, `message/rfc822`) à une nouvelle composition
(objet `Fwd:`, corps vide). Front : `openForwardAsAttachment()` récupère l'octet-source par le flux
authentifié, le dépose comme une pièce jointe ordinaire (`POST /mail/attachments`) puis le rattache —
**même chemin d'envoi** que les autres pièces, aucun schéma nouveau.

#### Notifications bureau (opt-in)

Préférence **locale par utilisateur** (`prefs.notifications`, **désactivée par défaut**) et section
« Notifications bureau » des Réglages : le navigateur demande son autorisation à l'activation
(`Notification.requestPermission()`). L'alerte est émise à la fin d'un chargement, pour les fils
**non lus réellement nouveaux** de la portée affichée (la première liste d'une portée sert de
référence — pas de fausse alerte à l'ouverture, au changement de dossier, de page ou de recherche).
Un clic ramène au webmail et ouvre le fil.
**Écart expliqué** : Stalwart n'expose pas d'abonnement **push VAPID** (`webpush` non supporté) → la
notification s'appuie sur la synchronisation déjà en place (SSE + sondage 30 s) et l'onglet doit
rester ouvert.

#### Import / export de filtres

Depuis l'écran **Règles et filtres** : **Exporter** télécharge les règles courantes en `.json` au
format strict du contrat (`{ "rules": [ … ] }`) ; **Importer** relit un tel fichier, **remplace** les
règles de l'éditeur (rien n'est envoyé au serveur avant « Enregistrer ») et refuse sans rien changer
un fichier hors format. Le fichier exporté est donc réimportable tel quel sur une autre adresse.

#### Dépendances ouvertes et fonctions restantes

Le **registre individuel** de ces fonctions (statut, écart avec Gmail) et les **spécifications des
intégrations externes** figurent au **§5.23**.

Vérification : `npm run build` (seule vérification front) ; côté API, 3 tests d'intégration et
l'extension du parseur (`test_mail_search.py`).

### 5.23 Registre des fonctions restantes et intégrations externes (T20)

Le cahier T20 (« À vérifier ») demande **un statut individuel par fonction** et, pour les
intégrations externes, leurs **spécifications** (service requis, autorisations, données échangées,
mode de révocation, limites observables). Aucune des fonctions ci-dessous n'est **branchée** : le
produit livré ne présente donc **aucun contrôle mort** (seuls les boutons réellement opérants sont
affichés). Base **gelée** intacte.

#### Fonctions Gmail encore découvertes — statut

| Fonction | Réalisable sur la pile ? | Statut | Motif / écart |
|---|---|---|---|
| Alias / identités multiples (envoyer « en tant que » une autre adresse) | non en l'état | dépendance ouverte | `Identity/get` (lot 3) expose les identités **existantes** ; **créer** un alias « send as » relève de la configuration serveur (administrateur/domaine), pas de l'API messagerie. T16 a livré nom/couleur/signature **par adresse existante** |
| Catégories (onglets Primaire / Social / Promotions / Mises à jour / Forums) | oui (mots-clés JMAP) | à faire | réalisable comme l'importance (`$important`), via des mots-clés `$category-*` et un filtrage `Email/query` ; **non engagé** (relève d'un arbitrage tranche B), aucune UI livrée |
| Accusés de lecture (MDN) | à confirmer | dépendance ouverte | la session Stalwart 1.2.4 **annonce** `urn:ietf:params:jmap:mdn`, mais aucune route d'implémentation n'est engagée dans ce lot ; le comportement réel (demande, émission, journal) reste **à confirmer** avant tout engagement |
| Délégation / boîtes partagées | non | dépendance ouverte | Stalwart 1.2.4 n'expose pas `mail:share` (§2) |
| Traduction | non (service externe) | dépendance ouverte | requiert un moteur tiers → voir « Intégrations externes » |
| Modèles de réponse | oui | livré (T17) | déjà livré (tranche D, §5.18) ; rappel du cahier T20 |
| Transfert en pièce jointe · Télécharger l'original · Import / export de filtres · Notifications bureau · Importance · Recherche avancée restante | oui | livré (tranche A) | voir §5.22 |

#### Intégrations externes — spécifications (dépendance ouverte)

Toutes **hors pile** : aucun adaptateur n'est branché, aucun contrôle n'est présenté dans le
produit. Chaque ligne fixe le **service requis**, les **autorisations**, les **données échangées**,
le **mode de révocation** et les **limites observables**, pour décision produit ultérieure [14].

| Intégration | Service requis | Autorisations | Données échangées | Révocation | Limites observables |
|---|---|---|---|---|---|
| Contacts externes | API People (Google) / CardDAV | OAuth 2.0, portée contacts (lecture, ou lecture-écriture) | noms, adresses, photos — pour l'autocomplétion des destinataires | révocation du jeton OAuth chez le fournisseur + purge du cache local | quota et latence de l'API ; correspondance partielle ; les suggestions restent, sans intégration, **bornées à l'organisation** (§5.18) |
| Agenda et invitations | API Calendar (Google) / CalDAV + iTIP/iMIP | OAuth 2.0, portée agenda ; envoi d'invitations via le relais | événements (date, participants, RSVP) | révocation OAuth ; une invitation déjà remise chez le destinataire **n'est pas rappelable** | fuseaux et récurrences ; fusion des réponses ; la capacité `calendars` est **annoncée** mais non branchée par la pile |
| Fichiers Drive | API Drive (Google) | OAuth 2.0, portée Drive (fichier ou dossier) | dépôt d'une pièce jointe vers Drive, insertion d'un **lien de partage** à la place de l'octet | révocation OAuth ; retrait du partage côté Drive (l'octet déjà copié chez le destinataire ne revient pas) | taille de fichier, quotas, permissions de partage ; la pièce jointe classique (T12) reste le chemin **livré** |
| Chat / Meet | API Chat / Meet (Google) | OAuth 2.0, portées Chat/Meet | message de chat depuis un fil, création d'un lien de réunion | révocation OAuth | disponibilité selon l'édition Workspace ; hors périmètre messagerie |
| Tâches | API Tasks (Google) | OAuth 2.0, portée tasks | création d'une tâche à partir d'un message | révocation OAuth | synchronisation bidirectionnelle non couverte |
| Rédaction / réponse assistée | modèle génératif externe (LLM) | clé d'API / OAuth du fournisseur ; **envoi du contenu du message** au service | corps du message (et contexte du fil) transmis pour générer une proposition | retrait de la clé ; le contenu déjà transmis **n'est pas rappelable** | confidentialité : le contenu sort du périmètre produit ; qualité et coût variables ; **jamais activé par défaut** |
| Publipostage | service d'envoi en masse (SMTP/API) | identifiants du relais ; **consentement** des destinataires | liste de destinataires + corps personnalisé | arrêt de la campagne ; désabonnement côté destinataire | débit du relais, conformité (RGPD / anti-spam), réputation d'expédition ; distinct de l'envoi unitaire **idempotent** (T13) |
| Mode confidentiel | politique d'accès **côté destinataire** (service tiers) | n/a (repose sur un service tiers) | message à accès restreint (expiration, code) | — | exige une **vraie** politique d'accès et de révocation **testée chez le destinataire** ; sans cela, un bouton « confidentiel » ne peut pas être présenté honnêtement |

**Décision produit en attente** pour l'ensemble : **brancher** (adaptateur + test de bout en bout
sur compte autorisé) ou **retirer** de la cible. Tant qu'aucune n'est branchée, **aucun contrôle**
ne les expose.

### 5.24 Robustesse réseau et journalisation (T21, tranche A)

Le cahier T21 (« À faire ») exige des **erreurs et délais réseau explicites**, des **logs**
portant identifiants/durées/résultats, et l'**annulation des requêtes obsolètes**. La tranche A
traite ces trois points sans toucher au contrat ni à la base (gelée).

**Délai réseau explicite (front).** `lib/api.js` (`request`, `downloadBlob`) combine le `signal`
de l'appelant avec une **minuterie** (`withTimeout`, `REQUEST_TIMEOUT_MS` = 30 s, surchargeable par
appel) :
- expiration → `ApiError(408, "Le serveur n'a pas répondu dans le délai imparti (30 s).")` ;
- annulation volontaire → `AbortError` **transmis tel quel** (les appelants l'ignorent ou la gèrent) ;
- échec de transport générique → `ApiError(0, "Le serveur est injoignable (réseau).")`.

Ainsi l'interface ne reste plus indéfiniment en attente : toute panne réseau devient une erreur
lisible, distincte d'une annulation.

**Annulation des requêtes obsolètes (front).** Les deux chargements de `MailProvider` —
liste de la portée courante et fil ouvert — portent un `AbortController` **interrompu à la
sortie d'effet**. Changer de dossier, de recherche, de page ou de fil annule la requête en vol :
sa réponse ne peut plus écraser la vue courante (le garde-fou `active` reste en place pour les
réponses déjà reçues).

**Journal JMAP agrégé (backend).** `jmap_client._request` consigne chaque appel via `_log_call` :
méthode, **chemin** de l'URL (jamais la requête ni les en-têtes), **résultat** (`ok`, `timeout`,
`unavailable`, `authentication`, `forbidden`, `notFound`, `tooLarge`, `rateLimit`, `httpError`) et
**durée** mesurée (`perf_counter`). Format d'une ligne :
`jmap POST /jmap/ outcome=ok status=200 duration_ms=12.4`. Couvert par les tests
`test_request_calls_are_logged_with_outcome_and_duration` et
`test_failed_request_is_logged_with_error_outcome`.

> Pagination serveur et « aucun appel par ligne » (§T21) sont **déjà** en place : `PAGE_SIZE = 30`,
> un seul `GET /mail/threads?...page=N&limit=30` par page, sans requête par ligne — confirmé par le
> harnais de performance (tranche B, §5.25). Droits, portée des blobs, purge de cache et diagnostic
> sont livrés (tranche C, §5.26).

### 5.25 Harnais de performance et budget (T21, tranche B)

Le cahier T21 (« À vérifier ») demande des **mesures sur 10 000 messages synthétiques**
(premier affichage, recherche, ouverture de fil, navigation), des **p50/p95**, un **budget
reproductible comparé**, et la confirmation de la **pagination serveur** sans appel par ligne.
La tranche B livre un harnais **opt-in**, hors `verify.sh` (il exige la pile démarrée et un
corpus chargé).

**Corpus volumineux.** `python -m fixtures corpus --bulk N` charge le lot. Stalwart limite le
débit des écritures trop rapprochées (`rateLimit` → HTTP 429) : le lot est donc **créé par
paquets** (`BULK_BATCH = 100` messages par `Email/set`, une clé `m<n>` par message) au lieu d'un
appel par message, avec **reprise à délai doublant** sur `rateLimit` (`_email_set`, `corpus.py`).
Charger 10 000 messages passe d'un échec immédiat à ~6 s. Garde-fou :
`test_bulk_seed_groups_creations` (250 messages ⇒ bien moins d'`Email/set` que de messages).

**Harnais.** `services/api/perf.py` (client `httpx` async) se connecte à l'API, résout la boîte
et la Réception, puis mesure :

| Opération | Requête |
|---|---|
| `premier_affichage` | `GET /mail/threads?...page=1&limit=30` |
| `recherche` | `GET /mail/threads?...&q=…` |
| `ouverture_fil` | `GET /mail/threads/{id}` du 1ᵉʳ fil |
| `navigation` | `GET /mail/threads?...page=2` |

Pour chaque opération il rapporte **p50 / p95 / p99** et le **nombre d'appels API** compté côté
client (hook d'événements `httpx`) : l'invariant « **aucun appel par ligne** » se vérifie par
**1 appel API par opération** (une page de 30 lignes). Le **coût JMAP** d'une page est compté
dans les journaux du conteneur api (delta de lignes `outcome=`, §5.24) — **6 appels JMAP par
page** (1 `GET /jmap/session` + 5 `POST /jmap/`), sans appel par ligne.

**Budget reproductible.** `services/api/perf_budget.json` fixe, par opération, un **plafond de
p95** (ms) et le **nombre d'appels API** attendu, plus `jmap_calls_per_page_max`. Les seuils sont
des plafonds sur pile locale (10 000 messages) avec marge : une mesure au-delà signale une
régression. Exécution : `./scripts/perf.sh` (mesure le corpus courant) ou
`./scripts/perf.sh --seed 10000` (recharge le corpus + 10 000 messages puis mesure). Le harnais
**rejoue hors échantillon** toute réponse `503` (serveur occupé, `rateLimit`) et en affiche le
nombre : la limite de débit de Stalwart n'est pas confondue avec la latence de l'opération.

> Résultat de référence (10 000 messages, 60 itérations) : p95 ≈ 40–55 ms par opération, **1
> appel API** partout, **6 appels JMAP** par page — sous budget (p95 ≤ 1500–2000 ms). Les
> vérifications de droits, la portée des blobs et la purge de cache sont livrées (tranche C,
> §5.26).

### 5.26 Droits, portée des blobs, purge de cache et diagnostic (T21, tranche C)

La tranche C clôt T21 : elle **revérifie** les droits et la portée des données, **documente le
diagnostic** d'une boîte indisponible et d'un envoi incertain (« À faire »), et consigne la
**relecture finale du diff** (« À vérifier »).

#### Droits — rôle, organisation, boîte

- **Rôle admin / client** : `require_admin` (`deps.py`) réserve `/api/admin/*`, l'agrégat
  multi-organisations (`/api/analytics/summary`) et l'export CSV au rôle `admin` ; un porteur
  client reçoit **403** (`test_non_admin_forbidden`, `test_export_csv_is_admin_only`).
  L'impersonation (`POST /api/admin/impersonate/{org_id}`) émet un **JWT temporaire** portant
  `org_id` + `impersonating` : `get_current_user` recale l'**organisation**, jamais le rôle
  (`test_impersonate_scopes_token`).
- **Portée organisation / boîte** : `MailRepository` est construit sur l'`org_id` du jeton ; toute
  lecture (`list`) et mutation (`update_settings`) filtre sur `(id, org_id)`. Une boîte d'une autre
  organisation est **introuvable** (404), sans distinguer « inexistante » de « hors périmètre »
  (`test_repository_list_is_scoped_to_organization`,
  `test_repository_update_settings_rejects_foreign_mailbox`,
  `test_mailbox_outside_organization_is_invisible`,
  `test_routes_bind_the_repository_to_the_token_organization`). Un sélecteur contradictoire
  (`mailbox_id` **et** `x-mailbox-id` divergents) est refusé (**422**,
  `test_mailbox_selector_rejects_contradictory_scope`) ; un jeton **sans organisation** est refusé
  (**403**, `test_get_repository_requires_an_organization`).

#### Portée des pièces jointes (référence signée)

`attachment_ref` scelle en **HMAC-SHA256** (`_attachment_key`, dérivée de `MAIL_CREDENTIALS_KEY`)
la liste `[mailbox_id, blob_id, nom, type, taille]`. À la résolution (`resolve_attachment`) :

- le **sceau** est revérifié (`hmac.compare_digest`) : une charge utile modifiée sans resigner est
  **refusée** (**422**, `test_tampered_attachment_reference_is_rejected`) ;
- le `mailbox_id` **scellé** est comparé au sélecteur : une référence émise pour une boîte ne lit
  jamais le blob depuis une autre (**404**, `test_attachment_reference_is_bound_to_its_mailbox`).

Nom, type et taille sont donc **non falsifiables** par le client. L'identifiant JMAP brut reste
accepté, mais **sans taille** et rattaché au sélecteur courant.

#### Purge du cache (front)

`purgeUser(userId)` (`lib/offline.js`) efface **cache et file** de l'utilisateur, en mémoire comme
dans IndexedDB. Il est déclenché à la **déconnexion** (`AuthProvider.logout`, avec
`forgetSyncStates`) et quand le mode hors connexion est **désactivé** ou l'appareil passé en
**partagé** (`MailProvider`, effet de session). Aucune donnée d'un utilisateur ne survit à sa
session.

#### Diagnostic — boîte indisponible

Symptôme : une adresse (ou toutes) ne répond pas ; en vue unifiée la liste signale un
`unavailable[]`, en mono-boîte l'appel échoue.

1. `docker compose ps` : le service `stalwart` répond-il `healthy` ?
2. `docker compose logs api --no-color | grep ' outcome='` (§5.24) : filtrer sur
   `outcome=unavailable` (session JMAP injoignable) ou `outcome=timeout` (délai) ; le chemin
   (`/jmap/session`, `/jmap/`) et la durée bornent la cause.
3. `outcome=authentication` / `forbidden` ⇒ identifiants de la boîte (Fernet) ou droits Stalwart —
   **pas** une panne réseau : ne pas rejouer en boucle.
4. `outcome=rateLimit` (API **503**) ⇒ **débit** : espacer et rejouer plus tard, ne pas confondre
   avec une panne.
5. La liste unifiée **isole** l'échec par adresse (les autres restent lisibles) ; « Réessayer »
   relance la seule adresse fautive.

#### Diagnostic — envoi incertain

Symptôme : `POST /mail/send` répond **202 `uncertain`** (réponse perdue, timeout ou 5xx alors que
l'acceptation est possible). Le message et sa **trace** (`client_key` + `Message-ID`) restent en
place.

1. Ne **jamais** renvoyer à l'aveugle : une seconde remise créerait un doublon.
2. `POST /mail/send` avec la **même** `client_key` **réconcilie** (verrou advisory par intention) :
   le serveur recherche la trace avant toute resoumission. Le front « Revérifier l'envoi » rejoue
   cette même intention (§5.12).
3. `accepted` (201) = accepté par le serveur, **pas** livré ; un rejet ultérieur du relais (DSN)
   arrive en rebond dans la boîte, hors de la réponse HTTP.

#### Relecture finale du diff

Le diff T21 (tranches A–C) est relu : **aucune** route ni migration ajoutée (**base gelée**
intacte), **aucune dépendance** nouvelle, pas de duplication introduite (le regroupement des
écritures de seed et le rejeu 503 sont chacun centralisés : `_email_set`, `_retry`/`measure`).
Code mort retiré : les opérations du harnais (`op_*`) ne portent plus que les paramètres
réellement utilisés.

### 5.27 Recette de bout en bout et passage de relais (T22 — livré)

T22 rejoue la **recette minimale de bout en bout** du cahier (15 parcours) sur un
**environnement de test réinitialisé**, combine les niveaux de test réellement présents dans le
dépôt, et livre le **passage de relais**.

#### Décision — recette sans runner navigateur

Le dépôt **n'embarque aucun runner de test navigateur** : `services/web` ne propose que
`npm run build` (pas de Vitest, pas de Playwright). Conformément à l'arbitrage retenu, **aucune
dépendance n'est ajoutée** : les parcours sont prouvés par les **tests existants** (unitaires,
contrats, intégration JMAP simulé, tranche verticale **live** sur le Stalwart de test) et
complétés par une **checklist manuelle** pour ce qui n'est observable qu'à l'écran (mise en page,
focus clavier, tactilité). La matrice plus bas relie chaque parcours à sa preuve.

#### Environnement et preuves horodatées

Résultats produits le **2026-12-09** (UTC) sur la pile locale `docker compose` (Caddy 2,
PostgreSQL 16, Stalwart 1.2.4 `healthy`, FastAPI, React/Vite). Plateforme : macOS, Python 3.15.2,
Node 26.10.0, Docker 29.10.1.

| Étape | Commande | Résultat observé | Horodatage (UTC) |
|---|---|---|---|
| Réinitialisation | `docker compose run --rm -e STALWART_ADMIN_URL=… -e STALWART_SESSION_URL=… api python -m fixtures reset` | 2 org. supprimées ; super-admin id=1 ; Hôtel A id=7 ; corpus **12 messages** | 02:13:18 → **02:13:22** |
| Tranche verticale live | `MAIL_E2E=1 python3 -m pytest services/api/tests/test_e2e_mail.py` | **1 passed** (Réception → réponse → brouillon → refus → envoi → Envoyés → capture) | 02:13:25 → **02:13:31** |
| Tests API (hors réseau) | `pytest services/api/tests` (via `./scripts/verify.sh`) | **219 passed, 1 skipped** | **02:12** |
| Construction web | `npm run build` (via `./scripts/verify.sh`) | **70 modules**, `index-*.js` 349,42 kB (gzip 101,80 kB) | **02:12** |

#### Matrice de couverture (recette minimale)

Statuts : `auto` = prouvé par test automatisé ; `auto+manuel` = test automatisé **et** point
manuel ; `manuel` = observable seulement à l'écran (pas de runner navigateur).

| # | Parcours (cahier) | Niveau | Preuve automatisée | Statut |
|---|---|---|---|---|
| 1 | Trois adresses — vue unifiée, lire un fil de Réservation et répondre | E2E live + intégration | `test_vertical_slice_reception_to_sent_with_capture`, `test_folders_unified_aggregates_every_mailbox`, `test_unified_pagination_spans_accounts` | auto+manuel |
| 2 | Tri global — dates croisées dans les 3 comptes puis pagination | intégration | `test_unified_order_is_stable_on_equal_dates`, `test_unified_pagination_spans_accounts` | auto |
| 3 | Brouillon — accent, PJ, Cci, réduire, recharger, reprendre | intégration | `test_each_draft_save_replaces_the_previous_one`, `test_compose_keeps_multiple_recipients_and_copies`, `test_attachment_upload_then_download_returns_identical_bytes`, `test_attachment_upload_keeps_accented_name` | auto+manuel |
| 4 | Action sur un fil — archiver multilabellisé, 2 libellés, annuler | intégration | `test_mass_archive_keeps_other_labels`, `test_undo_restores_heterogeneous_initial_state`, `test_label_and_unlabel_actions_update_mailbox_ids` | auto |
| 5 | Corbeille et spam — déplacer, restaurer, isoler un autre mail | intégration | `test_folders_flag_retention_on_trash_and_junk`, `test_all_mail_view_excludes_trash_and_junk`, `test_delete_destroys_messages_permanently`, `test_search_works_inside_spam` | auto |
| 6 | Recherche globale — PDF d'un expéditeur, expression citée, > 1 page | intégration | `test_search_covers_the_whole_mailbox_beyond_the_page`, `test_search_matches_accented_quoted_expression`, `test_keywords_and_attachment_map_to_jmap` | auto |
| 7 | Envoi/annulation — double-clic Envoyer, annuler, envoyer une fois | intégration | `test_one_intent_is_delivered_once`, `test_undo_delay_holds_delivery_server_side`, `test_sending_a_draft_discards_the_saved_copy` | auto |
| 8 | Programmation — planifier, fermer, redémarrer le service | intégration + natif | `test_scheduled_send_normalises_timezone_to_utc`, `test_scheduled_list_shows_held_sends`, `test_scheduled_reschedule_moves_the_deadline` | auto+manuel |
| 9 | Échec partiel — adresse indisponible en action unifiée | intégration | `test_mass_action_reports_each_mailbox`, `test_unified_reports_unavailable_mailbox`, `test_single_mailbox_unavailable_fails_the_page` | auto |
| 10 | Confidentialité — changer de session, ancien lien | intégration + revue | `test_mailbox_outside_organization_is_invisible`, `test_mailbox_selector_rejects_contradictory_scope`, `test_routes_bind_the_repository_to_the_token_organization`, `test_mail_routes_never_log_credentials` ; purge `purgeUser` (§5.26) | auto |
| 11 | Accessibilité — répondre, joindre, envoyer, revenir au clavier | manuel + build | `npm run build` (§5.21) | manuel |
| 12 | Contrat de lecture — `is_unread:false`, fil reste non lu, compteur | intégration | `test_read_action_updates_folder_counters`, `test_patch_message_sends_email_set` | auto |
| 13 | Impersonation — admin → Hôtel A, `/auth/me` + comptes | intégration | `test_impersonate_scopes_token`, `test_me_returns_user_not_impersonating` | auto |
| 14 | Format de transport — PDF/CSV/PJ en flux, `detail` en français | intégration | `test_original_message_downloads_as_eml`, `test_attachment_upload_then_download_returns_identical_bytes`, `test_export_csv_is_admin_only`, `test_oversized_attachment_is_rejected_before_upload` | auto |
| 15 | Régression générale — tests messagerie + `./scripts/verify.sh` | suite | `./scripts/verify.sh` | auto |

#### Checklist manuelle (parcours sans runner navigateur)

À rejouer sur un navigateur (Chromium, Firefox, Safari), pile démarrée et fixtures chargées
(`fixtures reset`) ; aucune donnée client.

- [ ] **Trois adresses** — sélecteur → « Toutes les adresses », lire un fil de Réservation,
      répondre : le repère de compte est lisible et le fil reste rattaché à son adresse.
- [ ] **Brouillon** — écrire un accent, joindre un PDF, ajouter une Cci, réduire, recharger
      l'onglet, reprendre : corps, compte, destinataires et octets identiques au brouillon.
- [ ] **Clavier (WCAG 2.2)** — `c` composer → « À », Tab jusqu'aux destinataires, joindre,
      envoyer, Échap → retour à la liste : focus visible à chaque étape, annonce de résultat.
- [ ] **Tactile / petit écran** — rail replié, tiroir, rédaction plein écran, dépôt d'une pièce
      jointe au doigt.
- [ ] **Programmation** — programmer à +2 min, fermer l'onglet, rouvrir : le message reste dans
      « Programmés » ; à l'échéance, copie dans Envoyés et réception chez le destinataire de capture.

Ces points sont **à rejouer manuellement** (pas de test automatisé dans le dépôt) ; ils ne
constituent pas une preuve de passage ce lot.

#### Bilan exact des tests

| Catégorie | Passés | Échoués | Ignorés | Non exécutés |
|---|---|---|---|---|
| Suite API hors réseau | **219** | 0 | **1** | 0 |
| Tranche verticale live (`MAIL_E2E=1`) | **1** | 0 | 0 | 0 |
| Build front (`npm run build`) | **1** (70 modules) | 0 | 0 | 0 |
| Parcours navigateur (Chromium/Firefox/WebKit, tactile, Safari) | 0 | 0 | 0 | **5 groupes** (checklist manuelle) |

Le **1 ignoré** est la tranche verticale live elle-même, désactivée hors `MAIL_E2E=1` pour que
`./scripts/verify.sh` reste entièrement hors réseau. **Aucun échec.**

#### Limites et décisions ouvertes

- **Pas de runner navigateur** : les parcours visuels (Chromium/Firefox/WebKit, texte, tactile,
  Safari) restent couverts par la **checklist manuelle** ; décision assumée de **ne pas ajouter
  Playwright** (aucune dépendance nouvelle).
- **Pas de capture d'écran de référence** produite ce lot (aucun outillage de capture) : les
  preuves sont les **résultats horodatés** et le contenu des tests.
- Compatibilité inter-lots (PDF, analytics) couverte par `./scripts/verify.sh`.

#### Reprise de l'acceptation sur un clone propre

```bash
git clone <dépôt> && cd mon-hebergeur-ia
cp .env.example .env                       # MAIL_CREDENTIALS_KEY, STALWART_RECOVERY_ADMIN…
docker compose up -d                       # Caddy, PostgreSQL, Stalwart, Collector, API, Web
docker compose ps                          # stalwart doit être « healthy »
docker compose run --rm \
  -e STALWART_ADMIN_URL=http://stalwart:8080/jmap/session \
  -e STALWART_SESSION_URL=http://stalwart:8080/jmap/session \
  api python -m fixtures reset             # corpus 12 messages rejouable
MAIL_E2E=1 python3 -m pytest services/api/tests/test_e2e_mail.py -q   # 1 passed
./scripts/verify.sh                        # 219 passed, 1 skipped
```

#### Reprendre un worker en panne

- **Aucun worker de remise** : annulation et programmation sont **natives** Stalwart
  (FUTURERELEASE, §5.13) — un redémarrage du service **ne perd pas l'échéance**.
- Seul traitement de fond : la **boucle de réveil des mises en attente** (`snooze_wakeup_loop`,
  `lifespan`, §5.14), protégée par un **verrou consultatif** `pg_try_advisory_lock` (plusieurs
  instances ne se doublent pas) et **reprise après redémarrage** (l'échéance vit dans les
  mots-clés JMAP, pas en mémoire). Redémarrer l'API suffit.

#### Diagnostiquer une soumission

1. **201 `accepted`** = accepté par le serveur de messagerie, **pas** livré.
2. **202 `uncertain`** : réponse perdue, timeout ou 5xx. Ne **jamais** renvoyer à l'aveugle ;
   rejouer la **même `client_key`** réconcilie la trace `Message-ID` avant toute resoumission
   (§5.12).
3. **201 `scheduled`** : retenu côté serveur jusqu'à `send_at` ; `GET /mail/scheduled`,
   `POST /mail/scheduled/{id}` (`cancel`/`reschedule` ; **409** `cannotUnsend` si déjà parti).
4. Un rejet **ultérieur** du relais revient en **rebond (DSN)** dans la boîte, hors réponse HTTP.
5. Journaux : `docker compose logs api --no-color | grep ' outcome='` (§5.24, §5.26).

### 5.28 Deux barres latérales distinctes et lecture pleine page (T23 — livré)

Refonte de **présentation** demandée par le propriétaire, **sans toucher à la logique métier** :
**deux** barres latérales distinctes (le **sélecteur de brique** du Workspace, puis la
**navigation de la messagerie** — jamais fusionnées), la **boîte de réception seule** à l'écran,
l'ouverture d'un message en **pleine page** (façon Gmail) et une **page fixe** (aucun défilement
de la page entière).

- **Première barre — sélecteur de brique** (`src/shell/AppShell.jsx`) : marque, **destinations**
  de premier niveau (`DESTINATIONS` — Messagerie, et demain dashboard / facturation) et pied de
  page utilisateur. Cliquer une destination **change de section**. Ajouter une brique = **une
  entrée** dans `DESTINATIONS` **et une route** dans `App.jsx` ; les briques restent
  **indépendantes**. Largeur resserrée (**`w-[208px]`**, contre 248 auparavant).
- **Seconde barre — navigation de la messagerie** (`src/pages/MailPage.jsx`, `MailRail`) :
  rédaction, sélecteur de boîte, « Règles et filtres », dossiers et libellés. Elle est **propre à
  la brique** : la messagerie apporte sa colonne, le cadre n'a pas à la connaître. Colonne fixe
  sur grand écran, **tiroir glissant** sur petit écran.
- **Barre d'outils de la liste** (`src/mail/ThreadList.jsx`) : **Rafraîchir** *avant* la barre de
  recherche, recherche **raccourcie** (`max-w-[420px]`), **Filtre** (recherche avancée) après la
  recherche, puis l'icône **Réglages** repoussée **tout à droite** (`ml-auto`) — qui ouvre
  `PreferencesDialog`. L'en-tête « Webmail · Messagerie / Conversation » du cadre est **supprimé**
  (seul un bandeau mobile, `lg:hidden`, subsiste pour ouvrir le tiroir de messagerie).
- **Messagerie = liste seule** : plus de volet liste+lecteur côte à côte. Ouvrir un fil
  (`?thread=`) affiche `ThreadReader` **en pleine page** ; la flèche de retour (`closeThread`)
  revient à la liste. Changer de dossier ou d'adresse **referme** le fil (l'URL ciblée ne porte
  plus `thread`).
- **Page fixe** : `overflow-hidden` sur la racine du cadre et sur `<main>` ; le défilement reste
  **interne** aux zones (liste, lecture, barres latérales).
- **Libellés** : le bouton « + » devant « Libellés » (`FolderList`, `LabelSection`) reste la
  création à la racine. **Accroches préservées** : `data-thread-row`, `data-search-input`,
  `data-drawer-close`, `role="dialog"`/`aria-modal`, focus (`useFocusScope`).

## 6. Matrice de suivi

Statuts : `livré` · `partiel` · `à faire` · `dépendance ouverte`.

| Fonction | Source | Comportement observable attendu | Action serveur | Test | Statut | Écart |
|---|---|---|---|---|---|---|
| Liste de réception | [1] | Lignes triées par date, indicateurs, étoile, pièces jointes, non-lu | `GET /mail/threads` | T06 | livré | liste, compteurs et états livrés (6b) ; étoile **indicative** (pas de mutation au niveau du fil) |
| Vues de dossiers | [1] | Réception, Suivis, Envoyés, Brouillons, Tous les messages, Spam, Corbeille | `GET /mail/folders`, `GET /mail/threads?folder_id=` | T06 | livré | dossiers standard + vues virtuelles `starred`/`all-mail`/`scheduled` (Programmés, T14, mono-boîte) ; **En attente** (T15) = dossier réel `role: "snoozed"`, absent tant qu'aucun fil n'y est rangé |
| Vue unifiée 3 adresses | [1] | Repère de compte sur chaque ligne, tri global stable, provenance conservée | `?mailbox_id=all` | T06 | livré | `thread_id` préfixé `mailbox_id:`, départage stable `(-date, mailbox_id)`, pagination unifiée |
| Indisponibilité partielle | [1] | Une adresse en panne ne bloque pas la liste ; signalée, reprise possible | `?mailbox_id=all` → `unavailable[]` | T06 | livré | bandeau front avec adresse + « Réessayer » ; mono-boîte en échec ⇒ erreur HTTP |
| Fils vs messages | contrat §5 | `total` = fils ; `message_count` = messages du fil | `GET /mail/threads` | T06 | livré | distinction exposée au contrat §5 |
| Isolation organisation / boîte | contrat §5 | Aucune lecture ni mutation ne franchit l'organisation ni la boîte du jeton | `org_id` + `mailbox_id` (query/header) | T03 | livré | — |
| Circuit vertical Réception→Envoi | [1][5] | Lire, répondre, sauver le brouillon, envoyer, retrouver dans Envoyés et chez le destinataire | chaîne `/mail/*` sur Stalwart | T04 | livré | test navigateur automatisé à ajouter (6b) |
| Lecture d'un fil | [1] | Plus ancien → plus récent, dernier ouvert, citations repliées, HTML assaini | `GET /mail/threads/{id}` | T07 | livré | image distante bloquée par défaut, `cid:` **résolu** vers sa pièce (T12) sinon supprimé, liens `noopener`, contenu intégré retiré, accents/HTML mal formé lisibles ; répondre au bon message (référence résolue serveur) |
| Répondre au bon message | [1] | La réponse au 1ᵉʳ message d'un fil utilise ses destinataires et sa référence | `in_reply_to` → `Email/get`(messageId/references) | T07 | livré | `Reply-To` (en-tête) pris en compte depuis T10 |
| Archives | [2] | Retiré de Réception, présent dans Tous les messages, réapparaît si réponse | `POST /mail/messages/actions` (`archive`) | T08 | livré | autres libellés conservés ; repli sur le dossier Archive si le message n'avait plus de libellé |
| Sélection & actions de masse | [2] | Sélection simple/multiple/page/tous-résultats ; lu, étoile, archive, réception, corbeille, spam, suppression + annulation | `POST /mail/messages/actions` | T08 | livré | commande unique pour barre, menus (souris + clavier) et fil ; périmètre « tous les résultats » figé serveur |
| Libellés | [2] | Création, couleur, imbrication, application, préservation à la suppression | `GET/POST/PATCH/DELETE /mail/labels`, `actions label/unlabel` | T09 | livré | couleur **déduite du nom** (Stalwart n'en persiste aucune) ; suppression préserve les messages et retire les sous-libellés ; réponses ultérieures non étiquetées automatiquement |
| Corbeille / restauration | [3] | Restaurable 30 j ; brouillon non récupérable | `POST /mail/messages/actions` (`trash`/`restore`/`undo`) | T08 | livré | rétention réelle Stalwart **vérifiée** (`expungeTrashAfter` = 30 j) et exposée comme **indicative** (`retention_days`, `expires_at`, T15) |
| Recherche + opérateurs | [4] | Texte et formulaire donnent les mêmes identifiants | `q` (parseur `mail_search`) | T09 | livré | grammaire T09 livrée (texte, guillemets, `from/to/cc/subject/label/in/is/has/after/before`, négation, `OR`) ; `filename:` reconnu mais indisponible (422) ; autres opérateurs Gmail repliés en texte libre (§5.8) |
| Rédaction riche | [1][5] | Identité d'envoi, À/Cc/Cci, objet, corps riche, signature | `POST /mail/send` | T10 | livré | éditeur multi-fenêtres (réduction, agrandissement, brouillon conservé à la fermeture), mise en forme (gras/italique/souligné/lien/listes, annuler/rétablir), texte simple ↔ HTML, collage de plusieurs destinataires (virgule/point-virgule/retour ligne), signature appliquée une seule fois à l'ouverture ; édition de la signature par adresse = T16 |
| Répondre / répondre à tous | [1] | Réponse au bon message, `Reply-To` prioritaire, à tous = To+Cc dédupliqué sans adresses propres | `in_reply_to` → `Email/get`, `POST /mail/send` | T10 | livré | `Reply-To` exposé dans le détail de fil (`reply_to`) ; répondre à tous retire les identités de l'organisation et dédoublonne |
| Transférer | [1] | Objet `Fwd:`, citation de l'original et pièces jointes d'origine repréparées | `POST /mail/send` (`attachment_ids`) | T10 | livré | la référence signée HMAC du fil est réutilisée telle quelle ; préfixe `Fwd:` ajouté une seule fois |
| Brouillons | contrat §5 | Identifiant stable, sauvegarde au rythme du contrat, états « enregistrement/enregistré/à reprendre », reprise après rechargement | `POST /mail/drafts` | T11 | livré | copie locale récupérable séparée de la version serveur (`localStorage`, TTL 7 j, purge à l'envoi), enregistrements sérialisés + jeton d'ordre, tentative immédiate à la réduction/fermeture, envoi qui attend la sauvegarde en vol ; conflit (409) → « à reprendre » |
| Pièces jointes | contrat §5 | Upload (multi-fichiers, glisser-déposer), retrait, progression, annulation/reprise, aperçu (image/PDF/texte), téléchargement, images incorporées, limites fichier/total | `POST/GET /mail/attachments`, `inline_ids` | T12 | livré | dépôt asynchrone (progression réelle, annulation/reprise), aperçu sûr en surcouche, téléchargement authentifié, `cid:` résolu au fil, 413 nommant la limite, envoi qui attend les dépôts |
| Envoi unique / état honnête | [9][10] | Une seule remise, états brouillon→accepté→incertain | `EmailSubmission/set` | T13 | livré | `client_key` + trace `Message-ID`, réconciliation avant resoumission ; DSN reporté (T20) |
| Annuler / programmer | [5][6] | Délai 5/10/20/30 s, programmation avec fuseau | `EmailSubmission/set` (`HOLDFOR`/`HOLDUNTIL`) | T14 | livré | mise en attente **native** Stalwart (FUTURERELEASE, `maxDelayedSend` 30 j) : retenue réelle côté serveur, pas de worker ni migration ; vue « Programmés » mono-boîte |
| Mise en attente | [7] | Retour en réception à l'échéance | `POST /mail/messages/actions` (`snooze`/`unsnooze`/`mute`/`unmute`) | T15 | livré | pas de snooze natif Stalwart : mots-clés `$snoozed`/`$snoozed-until:<iso>` + dossier réel `role: "snoozed"` + tâche de fond (verrou advisory, reprise après redémarrage) ; réponses ramenées par le jeu normal des mots-clés (pas de « réveil à une réponse » Gmail dédié) ; rétention affichée **indicative** |
| Identités et signature | [8] | Signature par adresse, indépendante entre adresses | `PATCH /mail/accounts/{id}/settings` | T16 | livré | fenêtre **Réglages** livrée : nom affiché, couleur et signature **par adresse** (indépendantes, persistées en base) |
| Préférences personnelles | [8] | Réglages d'affichage isolés par utilisateur, persistants | client (`localStorage`, par `user.id`) | T16 | livré | **tri** de liste (plus récent / non lus d'abord / suivis d'abord) ; stockage **local** (base gelée) → ne suit pas d'un poste à l'autre ; autres préférences (densité, volet, mode conversation, langue/fuseau) et vues importants/catégories **hors périmètre de ce lot** |
| Règles / filtres | [11] | Classement à l'arrivée, navigateur fermé | `sieve` (`SieveScript/get\|set`) | T17 | livré | **tranche A livrée** : écran de règles + prévisualisation sans écriture + application rétroactive + isolation par boîte, persistées dans un **script Sieve actif unique** (base gelée). **tranche B livrée** : répondeur d'absence (§5.17). **tranche C livrée** : blocage d'expéditeur dans le **même script** (§5.18). **tranche D livrée** : modèles (client) et suggestions bornées (§5.18) |
| Blocage d'expéditeur | [11] | Blocage effectif à l'arrivée, par adresse ou domaine, désactivable | `sieve` `discard` (`SieveScript/get\|set`) | T17 | livré | **même script Sieve actif** que les règles (commentaire `# pierre-blocks-v1:`, **aucune migration**), portée **adresse exacte + domaine**, **mono-boîte** ; réglages et règles **se préservent mutuellement** ; retirer une entrée rétablit la réception |
| Modèles de réponse | [11] | Modèle inséré dans une rédaction puis modifiable | client (`localStorage`, par `user.id`) | T17 | livré | gestion dans **Réglages** (nom/objet/corps), insertion **au curseur** depuis la rédaction (objet repris, corps éditable) ; **client** comme les préférences (base gelée) → ne suit pas d'un poste à l'autre |
| Suggestions de destinataires | [11] | Suggestions limitées au périmètre autorisé | client (données `accounts` + `threads` déjà chargées) | T17 | livré | **adresses de l'organisation + correspondants récents** uniquement, jamais d'adresse extérieure arbitraire ; la saisie libre reste toujours possible |
| Répondeur d'absence | [11] | Activation serveur, dates bornées, anti-boucle, désactivation | `VacationResponse/get\|set` | T17 | livré | singleton **natif** Stalwart (RFC 9073), **mono-boîte**, bornes optionnelles en UTC (fuseau explicite exigé), désactivation effaçant bornes + message ; **anti-boucle natif** (RFC 3834, aucune réponse à `Auto-Submitted: auto-replied`) ; base gelée intacte |
| Synchronisation / reconnexion | cahier §T18 | Vue rafraîchie après un changement venu d'ailleurs, sans rechargement inutile ; resynchronisation complète si l'état est trop ancien | états JMAP + `GET /mail/sync/state` · `POST /mail/sync/changes` · `GET /mail/sync/events` | T18 | livré | **tranche A** (§5.19) : rattrapage par états (`Mailbox`/`Email`/`Thread`/`EmailSubmission`), push **SSE natif** relayé (jeton en en-tête → `fetch`, jamais `EventSource`), **repli sondage 30 s** + réveils `focus`/`online`/visibilité, **reset complet** sur `cannotCalculateChanges`, isolation **par adresse**, états **locaux par utilisateur**. **tranche B** (§5.20) : cache **opt-in** IndexedDB isolé **utilisateur → organisation → adresse**, listes/fils/**PJ** conservés, **file d'actions** de classement + brouillon rejouée à la reconnexion (envoi **exclu**), bornes **30 j / 200 Mo** (purge LRU), réglage **appareil partagé** (cache en mémoire), indicateur « local / en attente réseau », **purge** à la déconnexion |
| Raccourcis clavier | [12] | Navigation, composer, archiver, annuler | client | T19 | livré | schéma « lettres seules » façon Gmail **activé par défaut**, **désactivable** en Réglages (WCAG 2.2 SC 2.1.4), aide intégrée par « ? » **et** dans les Réglages ; les commandes globales se taisent pendant une saisie, un dialogue modal ou avec Ctrl/Cmd/Alt (§5.21) |
| Accessibilité clavier (WCAG 2.2 AA) | cahier §T19 | Focus visible, piège/retour de focus, noms de contrôles, régions live | client | T19 | livré | hook unique `useFocusScope` (menus, tiroirs, rédaction, dialogues) ; ligne de conversation décrite ; régions `role="status"` ; fenêtre de rédaction non modale (pas de piège) ; focus reposé en tête de liste après suppression (§5.21) |
| Confort de lecture | cahier §T19 | Densité, mouvement réduit, focus visible | client | T19 | livré | densité « Confortable »/« Compacte » (Réglages), `prefers-reduced-motion` respecté, anneau `:focus-visible` global (§5.21) |
| Recherche avancée étendue | [4] | Taille, ancienneté relative et états étendus au formulaire comme à la saisie | `q` (parseur `mail_search`) | T20 | livré | `larger`/`smaller` (K/M/G), `older_than`/`newer_than` (d/m/y → bornes absolues), `is:important/muted/snoozed`, `has:attachment` ; ordre canonique partagé formulaire ↔ saisie (§5.22) |
| Importance | [2] | Marquer comme important, visible dans la liste, recherche `is:important` | `POST /mail/messages/actions` (`important`/`unimportant`) | T20 | livré | mot-clé JMAP `$important` sur tous les messages du fil (**aucune migration**) ; `is_important` exposé par la liste et le détail ; pastille + boutons barre d'actions, menu de ligne et barre du fil |
| Télécharger l'original | [1] | Restituer le message tel que reçu (`.eml`, RFC 5322) | `GET /mail/messages/{id}/source` | T20 | livré | `blobId` JMAP → flux `message/rfc822`, `Content-Disposition: attachment`, nom dérivé de l'objet ; **mono-boîte** (vue unifiée non éligible) |
| Transférer en pièce jointe | [1] | Joindre le message d'origine (`.eml`) à une nouvelle composition | `POST /mail/attachments` + `POST /mail/send` | T20 | livré | l'octet-source est déposé comme une pièce jointe ordinaire (objet `Fwd:`, corps vide) — même chemin d'envoi que les autres pièces |
| Notifications bureau | [13] | Alerte à l'arrivée de nouveaux messages | client (`Notification` API) | T20 | livré | **opt-in** (autorisation à l'activation), alerte sur les fils non lus **réellement nouveaux** de la portée affichée ; **écart** : pas de push VAPID Stalwart → l'onglet doit rester ouvert (§5.22) |
| Import / export de filtres | [11] | Exporter puis réimporter les règles | client (`{ "rules": […] }`) | T20 | livré | export `.json` du format du contrat, import **remplaçant l'éditeur** (envoi serveur seulement au « Enregistrer »), fichier hors format refusé sans changement (§5.22) |
| Alias / identités multiples | [8] | Envoyer « en tant que » une autre adresse | — | T20 | dépendance ouverte | `Identity/get` n'expose que les identités **existantes** ; créer un alias relève de la configuration serveur (administrateur/domaine), pas de l'API messagerie (§5.23) |
| Catégories | [2] | Onglets Primaire / Social / Promotions / Mises à jour / Forums, classement | `POST /mail/messages/actions` (`$category-*`) | T20 | à faire | réalisable en mots-clés JMAP comme l'importance ; **non engagé** (arbitrage tranche B), aucune UI livrée (§5.23) |
| Accusés de lecture (MDN) | [8] | Demander / honorer un accusé de lecture | `urn:ietf:params:jmap:mdn` | T20 | dépendance ouverte | capacité **annoncée** par Stalwart 1.2.4 mais non engagée ; comportement réel (demande, émission, journal) à confirmer (§5.23) |
| Traduction | [14] | Traduire un message reçu | service externe | T20 | dépendance ouverte | hors pile, moteur tiers requis (voir intégrations externes, §5.23) |
| Délégation / boîtes partagées | [2] | — | — | T20 | dépendance ouverte | Stalwart 1.2.4 n'expose pas `mail:share` ; à statuer (§5.23) |
| Functions Google (Drive, Chat, Meet…) | [14] | — | — | T20 | dépendance ouverte | hors pile ; spécifications détaillées et décision produit en attente (§5.23) |

## 7. Commandes

```bash
# Lancer la pile
docker compose up -d

# État des services
docker compose ps

# Jeu de données de test (T02) — provisionne PG + comptes Stalwart
docker compose run --rm \
  -e STALWART_ADMIN_URL=http://stalwart:8080/jmap/session \
  -e STALWART_SESSION_URL=http://stalwart:8080/jmap/session \
  api python -m fixtures reset          # prepare --reset puis corpus
# Variantes : `python -m fixtures prepare` (idempotent),
#             `python -m fixtures corpus --bulk 200` (lot volumineux à la demande)

# Tests API (hors réseau, JMAP simulé)
pytest services/api/tests

# Tranche verticale live (T04) — pile démarrée + fixtures chargées
MAIL_E2E=1 python3 -m pytest services/api/tests/test_e2e_mail.py -q

# Harnais de performance (T21) — pile démarrée ; recharge le corpus puis mesure
./scripts/perf.sh                  # mesure sur le corpus courant
./scripts/perf.sh --seed 10000     # réinjecte le corpus + 10 000 messages puis mesure

# Webmail (frontend) — développement et construction
cd services/web && npm install
npm run dev            # http://localhost:5173, proxy /api → http://localhost:8001
npm run build          # construction de production (utilisée par verify.sh)

# Vérification projet complète
./scripts/verify.sh
```

Comptes de test du jeu de données : `admin@pierre-ai.fr` / `admin1234` (admin),
`direction@hotel-a.localhost` / `hotel1234` (client Hôtel A),
`direction@hotel-b.localhost` / `hotelB1234` (client Hôtel B). Mot de passe des boîtes :
`HotelTest123!`.

## 8. Journal

- **2026-12-08** : référence T01 établie (versions, capacités Stalwart 1.2.4, parcours Gmail) ;
  contrat v1 §5 comparé au routeur et validé ; point de départ des tests relevé (35 verts) ;
  documentation créée dans `docs/MAIL.md`. Écarts consignés : adresse manquante sur la
  seconde organisation, corpus et destinataire de capture absents, extensions API libellés /
  opérations groupées / envoi différé à spécifier, `holdUntil` à vérifier.
- **2026-12-08 (T02)** : paquet `fixtures` livré (2 organisations, 3 + 1 adresses, capture
  `boite@capture.localhost`, corpus de 12 messages couvrant tous les cas, lot volumineux à la
  demande) ; `seed.py` réduit à une délégation ; `STALWART_RECOVERY_ADMIN` ajouté au service
  Stalwart (dev) pour provisionner par script. Tests hors réseau (10) et `./scripts/verify.sh`
  verts (45 tests) ; corpus vérifié de bout en bout via l'API, isolation Hôtel A / Hôtel B
  confirmée.
- **2026-12-08 (T03)** : contraction du contrat v1 §5 revalidée (routes, champs, code de
  statut conformes, voir §5) ; isolation des comptes verrouillée par 9 tests hors réseau
  (`services/api/tests/test_mail.py`) : lecture et mutation bornées à `org_id`, organisation
  obligatoire (403), boîte hors organisation introuvable (404), portée query/header cohérente
  (422), pièce jointe liée à sa boîte (404), bout en bout HTTP sur dépôt réel, absence de
  secret dans les journaux. `./scripts/verify.sh` vert (54 tests).
- **2026-12-08 (T04)** : tranche verticale prouvée de bout en bout sur pile réelle —
  `services/api/tests/test_e2e_mail.py` (live, opt-in `MAIL_E2E=1`) traverse Réception →
  lecture → réponse depuis l'adresse d'origine → brouillon → refus d'envoi (brouillon
  conservé) → envoi `201` → Envoyés (une seule copie, fil regroupé) → réception chez
  `boite@capture.localhost`. Découverte : Stalwart regroupe les fils par objet normalisé
  (`Re:`/`Fwd:` retiré). `./scripts/verify.sh` vert (54 passés, 1 ignoré). Test navigateur
  reporté à T05 (frontend à reconstruire).
- **2026-12-08 (T05)** : frontend webmail reconstruit (lot 6a) dans `services/web/` — React +
  Vite + Tailwind, code découpé par module (client API, session, coquille Workspace,
  connexion, état du webmail, sélecteur de boîte + vue unifiée, dossiers, liste pleine
  largeur, lecture avec HTML assaini, rédaction flottante avec autosauvegarde 10 s et
  pièces jointes). Identité visuelle Pierre, aucun copiage du design Gmail. `npm run build`
  vert ; parcours réel via le proxy de développement confirmé (login 200, `/auth/me`,
  `/mail/accounts` 3 adresses, 401 sans jeton) ; `./scripts/verify.sh` vert (54 passés,
  1 ignoré, build web inclus).
- **2026-12-08 (6b)** : UI webmail approfondie (lot 6b, T05–T07), sans changement de backend.
  Navigation pilotée par l'URL (`/messagerie/:mailboxId?/:folderId?` + `q`/`thread`/`page`,
  retour et liens profonds, brouillons préservés) ; responsive (rail rétractable, tiroir
  mobile, volet de lecture optionnel, rédaction plein écran) ; listes (repère de compte en
  vue unifiée, compteurs, états vides) ; lecture avancée (dernier message ouvert, précédents
  repliés, citations repliées, texte brut, impression, pièces jointes, HTML assaini).
  `npm run build` vert (51 modules) ; `./scripts/verify.sh` vert (54 passés, 1 ignoré).
- **2026-12-08 (T06)** : listes, vues et compteurs. Vues virtuelles `starred` (Suivis) et
  `all-mail` (Tous les messages, hors Corbeille/Indésirables) exposées par `/mail/folders`
  dans un ordre de navigation garanti ; `email_query` accepte un filtre JMAP construit ;
  tri unifié stable (`-date, mailbox_id`) conservant `mailbox_id` ; indisponibilité partielle
  d'une adresse remontée dans `unavailable[]` sans casser la page (mono-boîte en échec ⇒
  erreur HTTP) ; distinction fils (`total`) / messages (`message_count`) portée au contrat §5.
  Transport JMAP simulé étendu (`Email/query`, `Thread/get`, `Email/get`, `Email/set`) ;
  12 tests T06 (`test_mail.py` : 25 passés). `./scripts/verify.sh` vert.
- **2026-12-08 (T09)** : libellés et recherche. Libellés = boîtes JMAP sans rôle (imbrication
  `parentId`, couleur **déduite du nom**, Stalwart n'en persistant aucune) ; routes
  `GET/POST/PATCH/DELETE /mail/labels` (unicité par niveau, refus de s'imbriquer sous un
  descendant, suppression **préservant les messages** et retirant les sous-libellés du plus
  profond au plus haut) ; `label`/`unlabel` dans la commande d'actions (jamais d'orphelin,
  réponse ultérieure non étiquetée). Parseur unique `mail_search.py` partagé par la saisie
  libre et le formulaire avancé (`parse`/`build_query`/`to_jmap`) : texte, guillemets,
  `from/to/cc/bcc/subject/body/label/in/is/has/after/before`, négation, `OR` ; `filename:`
  reconnu mais indisponible (422) ; opérateurs Gmail non couverts repliés en texte libre
  (§5.8). Frontend : section « Libellés » éditable dans `FolderList.jsx`, puces colorées et
  étiquetage dans `ThreadList.jsx`, formulaire de recherche avancée (`AdvancedSearch.jsx` +
  `lib/mailSearch.js`). Tests : `test_mail_search.py` (22) + 18 intégration T09 ;
  `python3 -m pytest` vert (113 passés, 1 ignoré) ; `npm run build` vert.
- **2026-12-08 (T10)** : rédiger, répondre, transférer. Sans route nouvelle : `POST /mail/send`,
  `POST /mail/drafts` et `in_reply_to` (lot 3) suffisent ; seul ajout serveur = `reply_to`
  (en-tête `Reply-To`) exposé dans le détail de fil, résolu depuis le message sélectionné.
  `ComposeWindow.jsx` réécrit : sélecteur d'expéditeur (modifiable en neuf, figé en réponse/
  transfert), À/Cc/Cci multi-destinataires (collage virgule/point-virgule/retour ligne),
  mise en forme riche (`execCommand` : gras/italique/souligné/lien/listes, annuler/rétablir),
  texte simple ↔ HTML, signature appliquée une seule fois à l'ouverture, plusieurs
  compositions/réduction/agrandissement/brouillon conservé. `lib/compose.js` : `parseRecipients`,
  `replyRecipients` (`Reply-To` prioritaire ; à tous = To+Cc dédupliqué moins les adresses
  propres), `replySubject`, `textToHtml`, `quoteReply`, `quoteForward`. `ThreadReader.jsx` :
  boutons Répondre / Répondre à tous / Transférer (en-tête et carte). Tests : 5 intégration T10
  dans `test_mail.py` (58 passés) ; `npm run build` vert (54 modules).
- **2026-12-08 (T11)** : sauvegarde et reprise des brouillons. Sans route nouvelle : la garantie
  serveur (`ifInState` + verrou `pg_advisory_xact_lock` par brouillon, lot 3) reste la référence
  de version ; T11 complète le client. `lib/drafts.js` (nouveau) : copie locale récupérable dans
  `localStorage` (`pierre.workspace.drafts`), clé = identifiant d'application stable
  (`compose-<n>`), **séparée de la version confirmée** (`draftId`), TTL 7 j, purge à la lecture
  et après envoi réussi. `MailProvider.jsx` : référence synchrone des compositions,
  enregistrements **sérialisés** par brouillon (jeton d'ordre → réponse tardive ignorée, édition
  pendant une requête ⇒ reprise en fin de cycle), copie locale écrite avant chaque aller-retour,
  **tentative immédiate à la réduction/fermeture**, **envoi qui attend la sauvegarde en vol** puis
  purge la copie locale, **reprise au chargement**, conflit 409 → « à reprendre ».
  `ComposeWindow.jsx` : états visibles « Enregistrement… / Enregistré / à reprendre » + bouton
  Reprendre. Transport JMAP simulé étendu (`Identity/get`, `EmailSubmission/set` +
  `onSuccessUpdateEmail`, identifiants de création uniques). Tests : 2 intégration T11 dans
  `test_mail.py` (60 passés) ; `npm run build` vert (55 modules).
- **2026-12-08 (T12)** : pièces jointes de bout en bout. Backend : limites réelles lues au
  démarrage (`MAIL_MAX_ATTACHMENT_BYTES` / `MAIL_MAX_ATTACHMENTS_BYTES`, défaut 50 Mo) → **413**
  nommant la limite (« 50 Mo »), dépôt `inline=true` renvoyant un `cid`, `inline_ids` à l'envoi,
  détail de fil exposant `cid`/`inline`/`size`, téléchargement `inline=1` avec `Content-Type` réel
  et `Content-Disposition` cohérent, `bodyProperties` JMAP étendus (`cid`, `disposition`).
  Frontend : `lib/attachments.js` (aperçu image/PDF/texte, téléchargement authentifié, `cidToken`),
  `lib/api.js` (`uploadFile` via XHR + progression, `downloadBlob`), `AttachmentPreview.jsx`
  (surcouche) ; `MailProvider.jsx` (dépôt asynchrone, progression, annulation `AbortController`,
  nouvelle tentative, envoi qui **attend** les dépôts puis **bloque** si une pièce est en
  échec/annulée) ; `ComposeWindow.jsx` (multi-fichiers, glisser-déposer avec surbrillance, puces
  progression/aperçu/annuler/réessayer/retirer, bouton « Insérer une image », insertion
  `cid:` au curseur) ; `ThreadReader.jsx` + `sanitize.js` (téléchargement authentifié, résolution
  des images incorporées). Harnais de test raccordé à `http_client` (le GET de téléchargement
  ouvre son propre client) ; `python-multipart` ajouté aux dépendances. Tests : 13 intégration T12
  dans `test_mail.py` (72 passés) ; suite complète 132 passés, 1 ignoré ; `npm run build` vert.
- **2026-12-09 (T13)** : envoi unique et état honnête (§5.12). `client_key` obligatoire → trace
  durable `Message-ID = <client_key@domaine>` posée à la création (`header:Message-ID:asMessageIds`) ;
  réconciliation `Email/query` (filtre `header:Message-ID`) **avant toute** resoumission (jamais de
  seconde remise) ; envois d'une même intention sérialisés (`pg_advisory_xact_lock`) ; états
  `saved`/`sending`/**`accepted` (201)**/`error`/**`uncertain` (202)**. Front : `newClientKey()`,
  garde `sendTrackers` (anti double-clic), état incertain visible + « Revérifier l'envoi »,
  `clientKey` persisté (`lib/drafts.js`). DSN (rejet ultérieur du relais) documenté, suivi reporté T20.
  Tests : 6 intégration T13.
- **2026-12-09 (T14)** : annuler ou programmer un envoi (§5.13). Mise en attente **native** Stalwart
  (`EmailSubmission/set` + `HOLDFOR`/`HOLDUNTIL`, extension `FUTURERELEASE`, `maxDelayedSend` 30 j) :
  la remise est **réellement retenue côté serveur**, sans worker ni migration (`db/init.sql` gelé).
  `POST /mail/send` accepte `undo_delay` (5/10/20/30 s) **ou** `send_at` (fuseau explicite, exclusifs)
  → **201 `scheduled`** ; `GET /mail/scheduled` (mono-boîte, tri par `send_at`) ; `POST
  /mail/scheduled/{id}` : `cancel` (→ Brouillons) / `reschedule`, **409** `cannotUnsend` si déjà parti.
  Vue virtuelle `scheduled` « Programmés ». Front : `ComposeWindow` (barème d'annulation + panneau
  « Programmer l'envoi »), `ScheduledList.jsx`, `UndoSendToast` (décompte réel + annulation clavier « z »).
  Idempotence T13 préservée. Tests : 11 intégration T14 ; suite complète 150 passés, 1 ignoré ;
  `npm run build` vert.
- **2026-12-09 (T17 — tranche A)** : règles de classement (filtres Sieve, §5.16). Écran `RulesDialog`,
  critères/actions cumulables, aperçu **sans écriture**, application **rétroactive** bornée, isolation
  **par boîte**. Persistance dans un **script Sieve actif unique** (`SieveScript/get|set`, RFC 9661) :
  classement **navigateur fermé** ; liste embarquée dans un commentaire (JSON base64) ⇒ **aucune
  migration** (base gelée). `jmap_client` : capacité `sieve` + méthodes `SieveScript` ; `mail_rules.py`
  (moteur pur + accès Stalwart) ; routes `GET/PUT /mail/filters`, `POST /mail/filters/preview|apply`.
  Front : `lib/filters.js`, `RulesDialog.jsx`, bouton du rail, `api.put`. Reportés (tranches B/C/D) :
  répondeur d'absence, blocage d'expéditeur, modèles, suggestions de destinataires. Tests : transport
  Sieve simulé + 17 intégration.
- **2026-12-09 (T17 — tranches B/C/D)** : suite de T17.
  **B — répondeur d'absence** (§5.17) : singleton **natif** Stalwart `VacationResponse/get|set`
  (RFC 9073, capacité `urn:ietf:params:jmap:vacationresponse`), **mono-boîte**, bornes optionnelles
  (fuseau explicite exigé, normalisées UTC), désactivation effaçant bornes + message ; anti-boucle
  **natif** (RFC 3834). Routes `GET/PUT /mail/vacation` (**503** `vacationUnavailable`) ; section
  « Répondeur d'absence » de `PreferencesDialog.jsx`. **Aucune migration** (base gelée).
  **C — blocage d'expéditeur** (§5.18) : `discard` Sieve dans le **même script actif** que les règles
  (commentaire dédié `# pierre-blocks-v1:`), portée **adresse exacte + domaine**, **mono-boîte** ;
  routes `GET/PUT /mail/filters/blocks` ; section « Expéditeurs bloqués » de `RulesDialog.jsx` ;
  `mail_rules.py` étendu (`normalize_blocks`, `parse_blocks`, `save_blocks`, `build_script` à deux
  jeux d'entrées). **D — modèles et suggestions** (§5.18) : modèles de réponse gérés dans **Réglages**
  et insérés **au curseur** depuis la rédaction (`lib/templates.js`, `localStorage` par `user.id`) ;
  suggestions de destinataires **bornées** (adresses de l'organisation + correspondants récents,
  `lib/recipients.js`). Tests : 7 intégration blocage (`test_mail.py`), transport Sieve simulé ;
  `npm run build` vert.
- **2026-12-09 (T18 — tranche A)** : synchronisation et reconnexion (§5.19). **Backend** : `jmap_client`
  expose les **états JMAP** (`Foo/get` à `ids: []`) et le **rattrapage** (`Foo/changes`), un état trop
  ancien (`cannotCalculateChanges`) étant signalé pour **reset complet** ; `event_source_url` +
  `stream_events` relaient le flux `eventSourceUrl` (SSE, RFC 8620 §7.3). `routers/mail.py` :
  `GET /mail/sync/state`, `POST /mail/sync/changes`, `GET /mail/sync/events` (**503**
  `pushUnavailable` si la boîte n'annonce pas de flux ; **422** en vue unifiée). **Front** :
  `lib/sync.js` (états en `localStorage`, clé `pierre.workspace.sync`, **par utilisateur puis par
  adresse**) ; `MailProvider` — `reconcileScope` (rattrapage **mono-boîte**, un appel par adresse en
  vue unifiée, rechargement conditionnel des dossiers et des fils), **push** lu en `fetch` avec jeton
  en en-tête (`getReader`, découpe des trames `\n\n`), **réveils** `focus`/`online`/visibilité +
  **sondage 30 s**, verrou anti-empilement. **Aucune migration** (**base gelée** intacte). Docs :
  `API_CONTRACT.md` §5, `MAIL.md` §5.19/§6. Tests : 8 intégration (`test_mail.py`, transport SSE
  simulé) → suite API 204 passés, 1 ignoré ; `npm run build` vert (66 modules).
- **2026-12-09 (T18 — tranche B)** : mode hors connexion (§5.20). **Front seul** — aucune route ni
  migration (**base gelée** intacte). `lib/offline.js` : base **IndexedDB** `pierre.workspace.offline`
  (stores `cache`/`queue`), cloisonnement **utilisateur → organisation → adresse**, répli **mémoire**
  (appareil partagé), bornes **30 j / 200 Mo** avec purge **LRU**, cache des **listes/fils/PJ**, file
  d'actions (`action`/`patch`/`draft`) et `purgeUser`. `MailProvider` : `setSession` à chaque
  changement d'utilisateur/réglage, **rejeu** de la file au retour du réseau (4xx abandonné, panne
  réseau conservée et retentée), lecture **hors connexion** des listes et du fil (repli cache), mise
  en file des actions de classement, des correctifs de message et des **brouillons** (envoi **exclu**),
  état `offline` (local / en attente). `attachments.js` : cache + repli des pièces jointes.
  `AuthProvider` : purge à la **déconnexion**. `Icon.CloudOff` ; `prefs.js` : `offline`/`sharedDevice`
  (**opt-in**). UI : section **Hors connexion** des Réglages (interrupteur, appareil partagé,
  occupation, **Vider le cache**), bandeau de fraîcheur, statut « en attente réseau » du brouillon.
  Docs : `MAIL.md` §5.19/§5.20/§6. `npm run build` vert (**67 modules**), `./scripts/verify.sh` →
  204 passés, 1 ignoré.
- **2026-12-09 (T19)** : clavier, accessibilité et confort de lecture (§5.21). **Front seul** —
  aucune route ni migration (**base gelée** intacte). `lib/shortcuts.js` (schéma « lettres
  seules », `isTypingTarget`, `modalOpen`, `moveThreadFocus`, groupes d'aide) et `lib/focus.js`
  (`useFocusScope` : entrée de focus, piège Tab, flèches des `menuitem`, `Échap`, retour du focus
  au déclencheur) ; `prefs.js` : `shortcuts` (**actif par défaut**, désactivable) et `density`.
  `MailProvider` expose `openReply`/`openForward` (commandes partagées boutons ↔ raccourcis).
  `MailPage` : gestionnaire global des commandes (j/k, c, /, e, r, a, f, z, ?, u, Échap) qui
  s'efface pendant une saisie, un dialogue modal ou avec un modificateur, et laisse à la ligne
  focalisée ses lettres propres. `ShortcutsHelp.jsx` (panneau d'aide « ? ») ; focus câblé sur
  `MailRail`, `AppShell`, `PreferencesDialog`, `RulesDialog`, `AttachmentPreview`, `ConfirmDelete`,
  `ThreadRow`/`SnoozeMenu`/`RowMenu`/`LabelPicker`/`AccountSwitcher`/menu de modèles de
  `ComposeWindow` (rédaction non modale : pas de piège, `Échap` laissé passer, focus sur « À ») ;
  section **Raccourcis et accessibilité** des Réglages ; `index.css` : anneau `:focus-visible`
  global, `prefers-reduced-motion`, `scroll-margin`, densité ; lignes de conversation décrites et
  régions `role="status"` (statut de sauvegarde/envoi de la rédaction). `npm run build` vert
  (**70 modules**), `./scripts/verify.sh` → 204 passés, 1 ignoré.
- **2026-12-09 (T20 — tranche A)** : fonctions étendues « message & confort » (§5.22). **Base gelée**
  intacte : l'importance est le **mot-clé JMAP** `$important` (aucune migration). **Recherche avancée
  restante** : `FORM_RELATIVES` (`older_than`/`newer_than`) ajouté au parseur serveur unique
  `mail_search.py` et à son miroir `lib/mailSearch.js` (`SIZES`/`RELATIVES`/`IS_VALUES` étendus).
  **Importance** : `IMPORTANT_KEYWORD`, `MASS_ACTIONS` étendu, `is_important` dans `summaries()`/
  `get_thread()`, `action_patch` `important`/`unimportant` ; icône `Icon.Flag`, bouton de barre de fil,
  menu de ligne et barre d'actions (`ThreadReader.jsx`/`ThreadList.jsx`). **Télécharger l'original** :
  `Email/get` `blobId` → `GET /mail/messages/{id}/source` (`message/rfc822`, `AttachmentResponse`),
  helpers `attachments.js` (`fetchMessageSource`/`downloadMessageSource`). **Transférer en pièce
  jointe** : l'octet-source est déposé comme pièce ordinaire (`MailProvider.openForwardAsAttachment`,
  chemin `attachment_ids` de `Compose`). **Notifications bureau** : opt-in `prefs.notifications` +
  `NotificationsSection` (autorisation navigateur), alerte à la fin d'un chargement sur les fils non
  lus **nouveaux** par portée (SSE + sondage ; **onglet requis**, Stalwart n'expose pas de push VAPID
  — écart expliqué). **Import/export de filtres** : format strict `{ rules: [...] }` via
  `rulesPayload`, import **remplaçant** l'éditeur sans écriture serveur (`RulesDialog.jsx`), icône
  `Icon.Upload`/`Icon.Bell`. **Dépendances ouvertes** (non engagées) : délégation `mail:share`,
  alias/identités, MDN, catégories, traduction, intégrations externes. Tests : `test_mail_search.py`
  étendu (`older_than`/`newer_than`) + 3 intégration `test_mail.py`. `npm run build` vert (**70
  modules**), `./scripts/verify.sh` → **215 passés, 1 ignoré**.
- **2026-12-09 (T20 — clôture)** : **registre + spécifications** (§5.23), documentation seule,
  **base gelée** intacte, aucune route ni migration. Registre **individuel par fonction** pour les
  fonctions Gmail encore découvertes : alias / identités multiples et accusés de lecture (MDN) en
  **dépendance ouverte** (`Identity/get` n'expose que les identités existantes ; MDN annoncé mais
  non engagé), catégories en **à faire** (réalisables en mots-clés JMAP `$category-*`, non
  engagées), traduction en dépendance ouverte ; modèles rappelés **livrés** (T17). **Spécifications
  des intégrations externes** (contacts, agenda et invitations, Drive, Chat/Meet, tâches, rédaction
  assistée, publipostage, mode confidentiel) avec service requis, autorisations, données échangées,
  mode de révocation et limites observables. Produit livré : **aucun contrôle mort** (seuls les
  boutons réellement opérants sont présentés). `./scripts/verify.sh` → **215 passés, 1 ignoré**.
- **2026-12-09 (T21 — tranche A)** : robustesse réseau et journalisation (§5.24). **Aucune route ni
  migration** (**base gelée** intacte). **Front** : `lib/api.js` gagne un **délai réseau explicite**
  (`REQUEST_TIMEOUT_MS` = 30 s, `withTimeout` combinant le `signal` appelant et une minuterie) sur
  `request`/`downloadBlob` → expiration `ApiError(408)`, annulation `AbortError` transmise telle
  quelle, panne réseau `ApiError(0)`. Les deux chargements de `MailProvider` (liste, fil) portent un
  `AbortController` **interrompu à la sortie d'effet** : une requête obsolète est **annulée**.
  **Backend** : `jmap_client._request` consigne chaque appel (`_log_call`) — méthode, chemin, résultat
  (`ok`/`timeout`/`unavailable`/statut) et durée (`perf_counter`) — sans journaliser requête ni
  en-têtes. Tests : 2 nouveaux (`test_jmap_client.py`) sur le journal ok/échec. `npm run build` vert
  (**70 modules**), `./scripts/verify.sh` → **217 passés, 1 ignoré**.
- **2026-12-09 (T21 — tranche B)** : harnais de performance + budget reproductible (§5.25).
  **Aucune route ni migration** (**base gelée** intacte). `services/api/perf.py` mesure
  `premier_affichage`, `recherche`, `ouverture_fil` et `navigation` (p50/p95/p99, appels API côté
  client, appels JMAP par page via les journaux) et compare au budget `perf_budget.json`
  (`jmap_calls_per_page_max` resserré à **8**, observé **6**). `scripts/perf.sh` recharge le corpus
  puis mesure. Blocage levé : le lot volumineux créait un `Email/set` par message → `rateLimit`
  Stalwart ; `corpus.py` **regroupe désormais par paquets** (`BULK_BATCH = 100`) avec reprise à
  délai doublant (10 000 messages : échec immédiat → ~6 s). Le harnais **rejoue hors échantillon**
  les `503` (serveur occupé). Référence : 10 000 messages, p95 ≈ 40–55 ms/opération, **1 appel API**
  et **6 appels JMAP** par page, sous budget. Tests : `test_bulk_seed_groups_creations` ajouté.
  `./scripts/verify.sh` → **218 passés, 1 ignoré**.
- **2026-12-09 (T21 — tranche C)** : droits, portée des blobs, purge de cache et diagnostic
  (§5.26), **T21 clos**. **Aucune route ni migration** (**base gelée** intacte). **Revue** des
  droits (rôle `admin`/client 403, org/boîte bornées, sélecteur contradictoire 422, impersonation
  qui recale l'organisation sans le rôle), de la portée des pièces jointes (référence HMAC-SHA256
  scellant `[mailbox_id, blob_id, nom, type, taille]`) et de la purge de cache front
  (`purgeUser` à la déconnexion / désactivation / appareil partagé). **Test ajouté** :
  `test_tampered_attachment_reference_is_rejected` (charge utile modifiée sans resigner ⇒ **422**).
  **Diagnostic documenté** : boîte indisponible (filtrer les journaux sur `outcome=`) et envoi
  incertain (`202 uncertain`, réconciliation par `client_key`, pas de remise aveugle). **Relecture
  finale du diff** : paramètres morts retirés des `op_*` de `perf.py`, aucune dépendance nouvelle.
  `./scripts/verify.sh` → **219 passés, 1 ignoré**.
- **2026-12-09 (T22)** : recette de bout en bout et passage de relais (§5.27). **Aucune route ni
  migration** (**base gelée** intacte), **aucune dépendance** nouvelle. Environnement
  **réinitialisé** (`fixtures reset`, 02:13:18 → **02:13:22** UTC, corpus **12 messages**)
  puis **tranche verticale live** (`MAIL_E2E=1`, **1 passed**, 02:13:25 → **02:13:31**). Les
  **15 parcours** de la recette minimale sont reliés chacun à sa preuve (matrice §5.27) :
  automatisés par les tests existants, complétés d'une **checklist manuelle** pour l'écran
  (pas de runner navigateur — décision de ne pas ajouter Playwright). **Bilan exact** : suite API
  **219 passés, 0 échoué, 1 ignoré** ; live **1 passé** ; build **70 modules** ; parcours
  navigateur **non exécutés** (manuel). Procédure de **reprise sur clone propre**, de **reprise
  d'un worker** (aucun worker de remise — natif Stalwart ; réveil `snooze` avec verrou advisory)
  et de **diagnostic de soumission** (`accepted`/`uncertain`/`scheduled`) documentées.
- **2026-12-09 (T23)** : **deux barres latérales distinctes** et lecture pleine page (§5.28).
  **Front seul** — aucune route ni migration (**base gelée** intacte), **aucune logique métier**
  touchée. La **première** barre (`AppShell`) reste le **sélecteur de brique** (`DESTINATIONS`
  extensibles : messagerie, demain dashboard / facturation), resserrée à **208 px** ; la
  **seconde** (`MailRail`) est la **navigation de la messagerie** — les deux ne sont **pas**
  fusionnées. En-tête « Webmail · Messagerie » **supprimé** ; barre d'outils de la liste
  réordonnée (Rafraîchir avant la recherche, recherche raccourcie, Filtre après, **Réglages**
  tout à droite). Messagerie = **liste seule** ; ouvrir un fil l'affiche **en pleine page**
  (retour par `closeThread`). Page **fixe** (`overflow-hidden`, défilement interne). Accroches
  DOM conservées (`data-thread-row`, `data-search-input`, `data-drawer-close`, `role="dialog"`).
  `./scripts/verify.sh` → **219 passés, 1 ignoré**, build **70 modules**.

