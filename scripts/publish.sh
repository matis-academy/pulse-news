#!/usr/bin/env bash
# Commit and push data/news.json if it changed
set -euo pipefail
git add data/news.json
if git diff --staged --quiet; then
  echo "Nothing to commit."
  exit 0
fi
git commit -q -m "$1 ($(date -u +'%Y-%m-%d %H:%M UTC'))"
git pull -q --rebase
git push -q
