# Guide — Comptes et permissions hôtel

Chaque personne a **son propre compte Pierre**, rattaché à **un seul hôtel**. Les
droits (modules consultables, boîtes accessibles) sont décidés **côté serveur** et
relus en base à **chaque requête** : le menu de l'interface n'est qu'une
représentation de ces droits.

Ce document résume les **trois niveaux de rôle**, la **matrice rôle → action**, le
**chemin pour désigner le premier administrateur d'un hôtel** et la **procédure
d'invitation / révocation**. Le détail des routes et des champs se trouve dans
[API_CONTRACT.md](./API_CONTRACT.md) (§1, §7, §8).

## 1. Trois niveaux de rôle

| Niveau | Comment on le reconnaît | Portée |
|---|---|---|
| **admin Pierre** | `role = "admin"` **sans** impersonation | Global : toutes les organisations, désignation des admins d'hôtel |
| **admin d'hôtel** | `role = "client"` + `org_role = "admin"` | **Un seul** hôtel : tous les droits de son hôtel, « Gérer mon hôtel » inclus |
| **membre d'hôtel** | `role = "client"` + `org_role = "member"` | Uniquement les permissions **explicitement** accordées (`user_permissions`) ; aucune par défaut |

Deux notions **indépendantes** :

- Le **rôle d'hôtel** (`org_role`) : qui administre l'hôtel.
- Les **permissions de données** : ce qu'on peut consulter ou faire (Dashboard,
  Messagerie, Documents…).

Un nom, une adresse e-mail ou un nombre de boîtes **ne déterminent jamais** un
rôle. Le rôle est **désigné** (admin Pierre) ou **délégué** (admin d'hôtel).

## 2. Permissions disponibles

| Permission | Ouvre | Délégable par un admin d'hôtel |
|---|---|---|
| `dashboard.read` | Dashboard hôtelier (§6) | oui |
| `analytics.read` | Résumé Analytics (§2) | oui |
| `documents.read` | Documents PDF (§3) | oui |
| `mail.read` | Lire les messages, lister les boîtes (§5) | oui |
| `mail.send` | Écrire, répondre, envoyer (§5) | oui |
| `mail.manage` | Gérer messages, réglages, libellés, filtres (§5) | oui |
| `hotel.manage` | « Gérer mon hôtel » (§8) | **non** |
| `admin.global` | Administration Pierre (§4) | **non** (dérivé du rôle, jamais stocké) |

> **Règle de délégation** : un admin d'hôtel ne peut déléguer que des droits qu'il
> **possède** et des boîtes de **son** hôtel (sinon 403 / 422). `hotel.manage`
> s'obtient par **désignation** (admin Pierre), jamais par délégation.

## 3. Matrice rôle → action

| Action | admin Pierre | admin d'hôtel | membre |
|---|---|---|---|
| Voir n'importe quel hôtel | oui (choix `?org_id=`) | non (son hôtel) | non |
| Session d'assistance bornée à un hôtel | émet le jeton | — | — |
| Administration globale (`/api/admin/*`) | oui | non | non |
| Désigner/retirer un admin d'hôtel | oui | non | non |
| « Gérer mon hôtel » (inviter, régler, révoquer) | oui | oui | non |
| Modifier ses **propres** droits | — | non (409) | non (409) |
| Modifier les droits d'un **admin d'hôtel** | oui | non (403) | non |
| Révoquer un accès (désactiver) | oui | oui (membres de son hôtel) | non |
| Consulter les modules accordés | tous | tous | selon `permissions` |

## 4. Chemin — désigner le premier administrateur d'un hôtel

Un hôtel sans administrateur ne peut pas être géré depuis « Gérer mon hôtel » :
la **première** désignation se fait par l'**admin Pierre**, depuis la console
Administration (`/admin`).

1. Admin Pierre : `POST /api/admin/organizations/{org_id}/invitations` avec
   `{ "email", "full_name"? }` — l'invitation porte `org_role: "admin"`. **Le
   client choisit son mot de passe** à l'activation, par le lien qu'il reçoit.
   L'opérateur ne voit que le **statut d'envoi** (jamais le lien).
2. Ce compte devient **admin d'hôtel** : à sa connexion, il voit le module
   « Gérer mon hôtel » et peut à son tour **inviter** des membres et régler leurs droits.
3. Les administrateurs suivants : même route, ou
   `PUT /api/admin/users/{user_id}/org-role`.
4. Protection : retirer le rôle au **dernier** admin d'un hôtel est refusé (**409**).

**Permissions par module (`/admin`)** : l'admin Pierre règle les droits d'un
**membre** via `PUT /api/admin/users/{user_id}/access`
(`{ "permissions": [...], "mailbox_ids": [...] }`) — au minimum
dashboard, lire/envoyer/gérer la messagerie et les **boîtes attribuées**. La
console lit le **catalogue serveur** (`GET …/access` → `catalog`,
`permission_labels`) et affiche, côte à côte, les **permissions explicites**
(`permissions`) et les **droits dérivés du rôle** (`effective_permissions`) :
ceux d'un **admin d'hôtel** ne se règlent pas ici (**403** — il faut d'abord
retirer son rôle). Le changement prend effet **à la requête suivante**, y compris
sur une session déjà ouverte.

**Archivage et invitations** : une organisation **archivée** refuse **toute**
création ou renvoi d'invitation, quel que soit le parcours (console Pierre,
« Gérer mon hôtel », assistance) — le contrôle est **centralisé** et vérifié côté
serveur à l'écriture **et** à l'acceptation. Une invitation **en attente** est
**suspendue** pendant l'archivage ; après réactivation, elle n'est **utilisable
que si elle est encore valide** (sa date d'expiration n'est pas modifiée).

**Super-admin rattaché à Pierre** : le login **déployé** du super-admin est
rattaché à l'organisation Pierre (une organisation ordinaire) et à **sa** boîte
explicite par la commande **rejouable** `python -m fixtures admin`
(voir `API_CONTRACT.md` §4). Le **même** login **administre les clients**
(`/api/admin`) et **consulte sa boîte Pierre** ; il ne voit **jamais** une boîte
cliente (ses boîtes visibles se limitent à ses rattachements explicites).

## 5. Procédure — inviter / régler / révoquer

### Inviter une personne
- L'invitation part de « Gérer mon hôtel » (`POST /api/hotel/invitations`).
- L'adresse invitée doit **déjà être utilisée par la personne** (une invitation =
  un e-mail). L'adresse **ne doit pas** déjà avoir de compte Pierre : sinon
  **409** (« attribue-lui des droits au lieu de l'inviter »).
- Une seule invitation **en attente** par adresse et par hôtel.
- Le lien est **à usage unique**, **expirant** (72 h par défaut) ; le jeton est
  stocké **haché**. La première validation choisit le mot de passe.
- Un **échec d'envoi** est rapporté fidèlement (`delivery.status = "failed"`)
  sans annuler l'invitation : on peut **relancer** (nouveau jeton).

### Régler les droits
- `PUT /api/hotel/members/{user_id}/access` remplace **tout** le jeu de droits et
  les boîtes d'un membre. Effet **immédiat** côté serveur (requête suivante).
- Boîtes : **une liste vide vaut zéro boîte accessible** (message « Aucune boîte
  attribuée »). Un membre sans boîte rattachée ne voit aucune messagerie.

### Révoquer
- `POST /api/hotel/members/{user_id}/disable` : la **session ouverte est
  invalidée** (le JWT porte une portée de session `epoch` incrémentée à la
  désactivation), le compte, ses boîtes et ses **historiques sont conservés**.
  Un flux mail déjà ouvert cesse d'exposer ses données.
- Retirer/révoquer un **admin d'hôtel** relève de l'**admin Pierre**.
- Réactivation : `POST /api/hotel/members/{user_id}/enable`.

## 6. Câblage des futurs modules

Le catalogue `services/api/app/access.py` est la **source unique** :

1. Ajouter la permission dans `access.py` (`*_READ`…), l'ajouter à
   `DELEGABLE_PERMISSIONS` si elle est délégable, et à `MODULES` avec son chemin.
2. Protéger les routes serveur : `Depends(require_permission(access.MA_Permission))`.
3. L'interface lit `modules` / `permissions` renvoyés par l'API : **rien à coder
   côté menu** — il se dérive des droits.

> Tant qu'un module listé dans `MODULES` n'a **pas de route React**, son `key`
> reste absent de `access.DELIVERED_MODULES` : le droit est bien accordé, mais il
> ne peut servir ni de page d'arrivée (`landing`) ni d'onglet au menu. Livrer
> l'écran, c'est ajouter sa route dans `services/web/src/App.jsx`, puis son `key`
> dans `DELIVERED_MODULES` — Analytics et Documents sont dans ce cas aujourd'hui.

> Hors périmètre de ce lot (chantiers séparés) : clés d'accès, MCP, WhatsApp,
> provisioning Stalwart, onglet Comptabilité.
