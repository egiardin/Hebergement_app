#!/usr/bin/env bash
# Harnais de performance de la messagerie (T21 — tranche B).
#
# Opt-in : exige la pile démarrée (`docker compose up -d`). Mesure, pour quatre
# opérations du webmail, les latences p50/p95 et les compare au budget
# (`services/api/perf_budget.json`).
#
#   ./scripts/perf.sh                 # mesure le corpus courant
#   ./scripts/perf.sh --seed 10000    # (re)charge le corpus + 10 000 messages puis mesure
#   ./scripts/perf.sh --iterations 50 # plus d'échantillons
#
# Les arguments inconnus sont transmis à `services/api/perf.py` (--api-url, --query…).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

seed=0
passthrough=()
while [ $# -gt 0 ]; do
  case "$1" in
    --seed) seed="${2:?--seed attend un nombre}"; shift 2 ;;
    --seed=*) seed="${1#*=}"; shift ;;
    *) passthrough+=("$1"); shift ;;
  esac
done

if ! docker compose ps --status running --services 2>/dev/null | grep -qx api; then
  echo "❌ La pile n'est pas démarrée : lancez « docker compose up -d »." >&2
  exit 1
fi

if [ "$seed" -gt 0 ]; then
  echo "✉️  Chargement du corpus + lot de $seed message(s) (dans le conteneur api)…"
  docker compose exec -T \
    -e STALWART_SESSION_URL=http://stalwart:8080/jmap/session \
    api python -m fixtures corpus --bulk "$seed"
fi

exec python3 services/api/perf.py "${passthrough[@]+"${passthrough[@]}"}"
