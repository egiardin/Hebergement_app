#!/usr/bin/env bash
# Restauration Pierre à partir d'une sauvegarde produite par `scripts/backup.sh`.
#
# **Rien n'est effacé avant validation.** Une première phase (non destructive)
# vérifie que la sauvegarde est exploitable et que la cible existe :
#   1. présence des artefacts (`postgres.dump`, `stalwart_*.tgz`, `documents.tgz`) ;
#   2. **dump PostgreSQL lisible** (`pg_restore --list`, sans écrire) ;
#   3. **archives lisibles** (`tar tzf` : intégrité gzip, sans extraire) ;
#   4. **cible présente** (volumes Docker + PostgreSQL joignable).
# Ce n'est qu'ensuite que la pile est **arrêtée** et les contenus cibles remplacés.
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

# --- 0. Validation (aucun effacement) ---------------------------------------
echo "0/4 Validation de la sauvegarde et de la cible (avant tout effacement)"

for artifact in postgres.dump stalwart_config.tgz stalwart_data.tgz documents.tgz; do
  [ -f "$BACKUP_ABS/$artifact" ] || { echo "Artefact manquant : $artifact" >&2; exit 1; }
done
echo "    artefacts présents"

# Dump PostgreSQL lisible (lecture du catalogue seul, aucune écriture).
docker run --rm -v "$BACKUP_ABS:/src:ro" postgres:16-alpine \
  pg_restore --list /src/postgres.dump >/dev/null \
  || { echo "Dump illisible : pg_restore --list a échoué." >&2; exit 1; }
echo "    postgres.dump lisible (pg_restore --list)"

# Archives lisibles (intégrité gzip, sans extraire).
for archive in stalwart_config stalwart_data documents; do
  docker run --rm -v "$BACKUP_ABS:/src:ro" alpine \
    tar tzf "/src/${archive}.tgz" >/dev/null \
    || { echo "Archive illisible : ${archive}.tgz" >&2; exit 1; }
done
echo "    archives lisibles (tar tzf)"

# Cible présente : volumes Docker attendus + PostgreSQL joignable.
for vol in stalwart_config stalwart_data; do
  docker volume inspect "${PROJECT}_${vol}" >/dev/null 2>&1 \
    || { echo "Volume cible absent : ${PROJECT}_${vol}" >&2; exit 1; }
done
$COMPOSE up -d postgres >/dev/null
for _ in $(seq 1 30); do
  docker exec "$PG_CONTAINER" sh -c 'pg_isready -q -U "$POSTGRES_USER"' && break
  sleep 1
done
docker exec "$PG_CONTAINER" sh -c 'pg_isready -q -U "$POSTGRES_USER"' \
  || { echo "PostgreSQL cible non joignable ($PG_CONTAINER)." >&2; exit 1; }
echo "    cible présente (volumes ${PROJECT}_stalwart_* + PostgreSQL joignable)"

# --- 1. Remplacement (destructif) -------------------------------------------
echo "⚠️  Validation OK — arrêt de la pile (volumes conservés)…"
$COMPOSE down

echo "2/4 Restauration des volumes Stalwart"
for vol in stalwart_config stalwart_data; do
  docker run --rm -v "${PROJECT}_${vol}:/dst" -v "$BACKUP_ABS:/src:ro" alpine \
    sh -c "rm -rf /dst/* /dst/.[!.]* 2>/dev/null; tar xzf /src/${vol}.tgz -C /dst"
  echo "    $vol restauré"
done

echo "3/4 Restauration des documents PDF"
docker run --rm -v "$DOCS_ABS:/dst" -v "$BACKUP_ABS:/src:ro" alpine \
  sh -c "rm -rf /dst/* /dst/.[!.]* 2>/dev/null; tar xzf /src/documents.tgz -C /dst"

echo "4/4 Restauration PostgreSQL"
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
