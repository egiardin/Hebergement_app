#!/usr/bin/env bash
set -e

echo "1/4 Vérification Docker Compose..."
docker compose config > /dev/null

echo "2/4 Vérification syntaxe Python..."
find services mcp_server -name "*.py" -not -path "*/.venv/*" -exec python3 -m py_compile {} +

echo "3/4 Vérification tests API / Build Web (si présents)..."
if [ -d "services/api/tests" ]; then
  pytest services/api/tests
fi
if [ -f "services/web/package.json" ]; then
  (cd services/web && npm run build)
fi

echo "4/4 Vérification des tests de régression du front..."
if [ -f "services/web/package.json" ]; then
  (cd services/web && npm test)
fi

echo "✅ Vérification complète réussie."