#!/usr/bin/env bash
# Sauvegarde complète Pierre — reproductible, sur pile locale comme en préprod.
#
# Trois sauvegardes cohérentes entre elles, horodatées dans un même dossier :
#   1. PostgreSQL      → `postgres.dump`   (pg_dump « custom », relisible par pg_restore)
#   2. Boîtes Stalwart → `stalwart_config.tgz` + `stalwart_data.tgz` (volumes Docker)
#   3. Documents PDF   → `documents.tgz`   (dossier `data/documents`)
#
# Usage :  ./scripts/backup.sh [dossier-de-sortie]
# Défaut : backups/<horodatage>/
#
# Réglages (surchargables par variables d'environnement) :
#   COMPOSE_PROJECT_NAME  nom du projet Docker (défaut : dossier courant)
#   PG_CONTAINER          conteneur PostgreSQL (défaut : hebergeur_postgres)
#   DOCUMENTS_DIR         dossier des PDF      (défaut : data/documents)
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$PWD")}"
PG_CONTAINER="${PG_CONTAINER:-hebergeur_postgres}"
DOCS_DIR="${DOCUMENTS_DIR:-data/documents}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="${1:-backups/$STAMP}"
mkdir -p "$OUT"
OUT_ABS="$(cd "$OUT" && pwd)"

echo "Projet Docker : $PROJECT"
echo "Sortie        : $OUT"

echo "1/3 PostgreSQL → postgres.dump"
docker exec "$PG_CONTAINER" sh -c \
  'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner' > "$OUT/postgres.dump"
echo "    $(du -h "$OUT/postgres.dump" | cut -f1)"

echo "2/3 Boîtes Stalwart → stalwart_config.tgz + stalwart_data.tgz"
for vol in stalwart_config stalwart_data; do
  docker run --rm -v "${PROJECT}_${vol}:/src:ro" -v "$OUT_ABS:/dst" alpine \
    sh -c "tar czf /dst/${vol}.tgz -C /src ."
  echo "    ${vol}.tgz"
done

echo "3/3 Documents PDF → documents.tgz"
mkdir -p "$DOCS_DIR"
DOCS_ABS="$(cd "$DOCS_DIR" && pwd)"
docker run --rm -v "$DOCS_ABS:/src:ro" -v "$OUT_ABS:/dst" alpine \
  sh -c "tar czf /dst/documents.tgz -C /src ."

cat > "$OUT/MANIFEST" <<EOF
Pierre Workspace — sauvegarde $STAMP
projet=$PROJECT
postgres.dump        PostgreSQL (pg_dump --format=custom)
stalwart_config.tgz  volume ${PROJECT}_stalwart_config
stalwart_data.tgz    volume ${PROJECT}_stalwart_data
documents.tgz        dossier $DOCS_DIR
EOF

echo "✓ Sauvegarde terminée : $OUT"
