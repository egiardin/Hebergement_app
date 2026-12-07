# État d'avancement — Pierre Workspace

## Lots
- [x] Socle initial : Docker (Caddy, PostgreSQL, Collector, Reporter, MCP v2)
- [x] Lot 0 : Contrats (`docs/DESIGN_TOKENS.css`)
- [ ] Lot 1 : Infra Stalwart Mail (JMAP) + Relais SMTP [Gemini]
- [ ] Lot 2 : Backend Core FastAPI (Auth, Analytics GEO, Documents, Admin) [TRAE]
- [ ] Lot 3 : Module Mail JMAP Backend (`jmap_client.py` + `routers/mail.py`) [ChatGPT]
- [ ] Lot 4 : Templates PDF WeasyPrint (Compte rendu lundi + Facture) [ChatGPT]
- [ ] Lot 5 : Frontend Workspace (Coquille DA pierre-ai.fr + Dashboard + PDF) [TRAE]
- [ ] Lot 6 : Frontend Webmail façon Gmail (6a -> 6d) [TRAE]
- [ ] Lot 7 : Automatisation MCP `onboard_client` + Packaging Prod VPS [Gemini]

## Journal des passages de relais (du plus récent au plus ancien)
- **2026-12-08 [TRAE]** : T05 livré — frontend webmail reconstruit (lot 6a) dans `services/web/` (React + Vite + Tailwind, code par module) : coquille Workspace, connexion, sélecteur de boîte + vue unifiée, dossiers, liste pleine largeur, lecture (HTML assaini), rédaction flottante (autosauvegarde 10 s, pièces jointes). Identité Pierre, pas de copie Gmail. `npm run build` vert ; proxy dev vérifié (login 200, `/auth/me`, `/mail/accounts`, 401 sans jeton) ; `./scripts/verify.sh` vert (54 passés, 1 ignoré, build web inclus).
- **2026-12-08 [TRAE]** : T04 livré — tranche verticale prouvée de bout en bout sur pile réelle via `services/api/tests/test_e2e_mail.py` (live, opt-in `MAIL_E2E=1`) : Réception → lecture d'un message réel → réponse depuis l'adresse d'origine → brouillon → refus d'envoi (brouillon conservé) → envoi `201` → Envoyés (une copie, fil regroupé) → réception chez `boite@capture.localhost`. Découverte : Stalwart regroupe les fils par objet normalisé. `./scripts/verify.sh` vert (54 passés, 1 ignoré) ; test navigateur reporté à T05.
- **2026-12-08 [TRAE]** : T03 livré — contrat API v1 §5 revalidé au routeur (routes, champs, codes conformes) ; isolation des comptes verrouillée par 9 tests hors réseau (`services/api/tests/test_mail.py`) : lecture/mutation bornées à `org_id`, org absente → 403, boîte hors org → 404, portée query/header → 422, pièce jointe liée à sa boîte → 404, bout en bout HTTP sur dépôt réel, aucun secret journalisé. `./scripts/verify.sh` vert (54 tests).
- **2026-12-08 [TRAE]** : T02 livré — paquet `services/api/fixtures` (settings/dataset/corpus/assets/CLI) : 2 organisations, 3+1 adresses, capture `boite@capture.localhost`, corpus de 12 messages (boîte vide, « Facture » identiques sans lien, fil à 3 réponses, texte, HTML accentué + citation, libellés `Urgent`/`Clients`, brouillon, image intégrée, PDF), lot volumineux à la demande. `seed.py` réduit à une délégation ; `STALWART_RECOVERY_ADMIN` ajouté (dev). `./scripts/verify.sh` vert (45 tests) ; corpus confirmé via l'API, isolation A/B OK.
- **2026-12-08 [TRAE]** : Chantier webmail ouvert (T01–T03). Référence Gmail recensée (aide fr, desktop, 2026-12-08), capacités Stalwart 1.2.4 relevées (upload 50 Mo, `submission`, `sieve`, `vacationresponse`, `mdn`, websocket push), contrat v1 §5 comparé au routeur (conforme). Nouveau `docs/MAIL.md` : matrice de suivi et écarts. Point de départ : 35 tests verts, `./scripts/verify.sh` OK.
- **2026-12-08 [TRAE]** : Incident à connaître : les sources non commitées du lot 5 (`services/web/src`, configs Vite/Tailwind) ont été perdues ; seuls `dist/`, `node_modules/` et `package-lock.json` subsistent. Backend, routeur mail, tests et migration récupérés depuis git et l'image api puis commités (`8399a83`) ; le frontend sera reconstruit en lot 6a–6d.
- **2026-12-07 [Gemini]** : Mise en place du Mini-Harness Git (`AGENTS.md`, `docs/PROGRESS.md`, `scripts/verify.sh`, `scripts/brief.sh`). Prochaine étape : figer le Lot 0 (`db/init.sql`, `API_CONTRACT.md`, `DESIGN_TOKENS.css`).
