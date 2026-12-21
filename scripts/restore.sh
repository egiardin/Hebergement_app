#!/usr/bin/env bash
# Restauration Pierre à partir d'une sauvegarde produite par `scripts/backup.sh`.
#
# La pile est **arrêtée** (conteneurs retirés, volumes conservés) avant de
# réécrire les volumes et la base : la restauration remplace intégralement l'état.
# À la fin, la base est relancée pour appliquer le dump, puis la pile complète est
# redémarrée (sauf si `SKIP_START=1`).
#
# Usage :  ./scripts/restore.sh backups/<horodatage>
#
# Réglages (surchargables par variables d'environnement) :
#   COMPOSE_PROJECT_NAME  nom du projet Docker (défaut : dossier courant)
#   COMPOSE               commande Compose à utiliser (défaut : `docker compose`)
#   PG_CONTAINER          conteneur PostgreSQL (défaut : hebergeur_postgres)
#   DOCUMENTS_DIR         dossier des PDF      (défaut : data/documents)
#   SKIP_START            =1 pour ne pas redémarrer la pile à la fin
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP="${1:?Usage : ./scripts/restore.sh <dossier-de-sauvegarde>}"
[ -d "$BACKUP" ] || { echo "Dossier introuvable : $BACKUP" >&2; exit 1; }
BACKUP_ABS="$(cd "$BACKUP" && pwd)"
PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$PWD")}"
COMPOSE="${COMPOSE:-docker compose}"
PG_CONTAINER="${PG_CONTAINER:-hebergeur_postgres}"
DOCS_DIR="${DOCUMENTS_DIR:-data/documents}"
mkdir -p "$DOCS_DIR"
DOCS_ABS="$(cd "$DOCS_DIR" && pwd)"

echo "Sauvegarde    : $BACKUP"
echo "Projet Docker : $PROJECT"

echo "⚠️  Arrêt de la pile (volumes conservés)…"
$COMPOSE down

echo "1/3 Restauration des volumes Stalwart"
for vol in stalwart_config stalwart_data; do
  docker run --rm -v "${PROJECT}_${vol}:/dst" -v "$BACKUP_ABS:/src:ro" alpine \
    sh -c "rm -rf /dst/* /dst/.[!.]* 2>/dev/null; tar xzf /src/${vol}.tgz -C /dst"
  echo "    $vol restauré"
done

echo "2/3 Restauration des documents PDF"
docker run --rm -v "$DOCS_ABS:/dst" -v "$BACKUP_ABS:/src:ro" alpine \
  sh -c "rm -rf /dst/* /dst/.[!.]* 2>/dev/null; tar xzf /src/documents.tgz -C /dst"

echo "3/3 Restauration PostgreSQL"
$COMPOSE up -d postgres >/dev/null
for _ in $(seq 1 30); do
  docker exec "$PG_CONTAINER" sh -c 'pg_isready -q -U "$POSTGRES_USER"' && break
  sleep 1
done
docker exec "$PG_CONTAINER" sh -c \
  'dropdb --if-exists -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker exec -i "$PG_CONTAINER" sh -c \
  'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner' < "$BACKUP/postgres.dump"

if [ "${SKIP_START:-0}" = "1" ]; then
  echo "SKIP_START=1 : pile non redémarrée (PostgreSQL seul est en marche)."
else
  echo "Redémarrage de la pile complète…"
  $COMPOSE up -d
fi

echo "✓ Restauration terminée."
