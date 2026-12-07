#!/usr/bin/env bash
set -e

echo "1/3 Vérification Docker Compose..."
docker compose config > /dev/null

echo "2/3 Vérification syntaxe Python..."
find services mcp_server -name "*.py" -not -path "*/.venv/*" -exec python3 -m py_compile {} +

echo "3/3 Vérification tests API / Build Web (si présents)..."
if [ -d "services/api/tests" ]; then
  pytest services/api/tests
fi
if [ -f "services/web/package.json" ]; then
  (cd services/web && npm run build)
fi

echo "✅ Vérification complète réussie."