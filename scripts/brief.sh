#!/usr/bin/env bash
set -e

{
  echo "=== AGENTS.md ==="
  cat AGENTS.md
  echo -e "\n=== docs/PROGRESS.md ==="
  cat docs/PROGRESS.md
  if [ -f "db/init.sql" ]; then
    echo -e "\n=== db/init.sql ==="
    cat db/init.sql
  fi
  if [ -f "docs/API_CONTRACT.md" ]; then
    echo -e "\n=== docs/API_CONTRACT.md ==="
    cat docs/API_CONTRACT.md
  fi
  if [ -f "docs/DESIGN_TOKENS.css" ]; then
    echo -e "\n=== docs/DESIGN_TOKENS.css ==="
    cat docs/DESIGN_TOKENS.css
  fi
} | pbcopy

echo "📋 Contexte complet copié dans le presse-papiers macOS. Faites Cmd+V dans ChatGPT ou Gemini."