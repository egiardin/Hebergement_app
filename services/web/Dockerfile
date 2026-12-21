# Build du SPA React (Vite) — image **artefact** uniquement.
#
# Le service `web-build` (overlays `docker-compose.web.yml` et
# `docker-compose.preprod.yml`) recopie le `dist/` produit ici dans le volume
# partagé `web_dist`, monté en lecture seule par Caddy sur `/srv/app`.
#
# Conséquence : `docker compose … up --build` construit l'application React
# **depuis un clone propre**, sans dépendre d'un Node installé sur l'hôte ni d'un
# `services/web/dist` préexistant.
FROM node:22-alpine
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build
