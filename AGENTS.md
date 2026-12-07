# Règles du projet — Pierre Workspace

## Stack officielle
- Reverse proxy & anti-bot : Caddy 2 (`caddy/Caddyfile`)
- Base de données : PostgreSQL 16 (`db/init.sql`)
- Collecteur logs GEO : Python (`services/collector/`)
- Backend API : FastAPI Python (`services/api/`)
- Mail backend : Stalwart Mail Server en JMAP + relais SMTP
- Frontend : React + Vite + Tailwind (`services/web/`)
- Admin IA : MCP v2 (`mcp_server/server.py`, classe `MCPServer`)

## Règles strictes pour tout agent
1. Avant de coder, lis `docs/PROGRESS.md` et `docs/API_CONTRACT.md`.
2. Ne modifie que les fichiers explicitement demandés pour le lot en cours.
3. Ne modifie jamais `.env`, `docker-compose.yml` ou `db/init.sql` sans validation explicite.
4. Respecte strictement les noms de routes et champs JSON de `docs/API_CONTRACT.md`.
5. Avant de terminer une tâche, exécute `./scripts/verify.sh` et corrige toute erreur jusqu'à obtenir 0 erreur.
6. À la fin du lot, mets à jour la section "Journal des passages de relais" dans `docs/PROGRESS.md` (5 lignes max).