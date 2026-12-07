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
- **2026-12-07 [Gemini]** : Mise en place du Mini-Harness Git (`AGENTS.md`, `docs/PROGRESS.md`, `scripts/verify.sh`, `scripts/brief.sh`). Prochaine étape : figer le Lot 0 (`db/init.sql`, `API_CONTRACT.md`, `DESIGN_TOKENS.css`).
