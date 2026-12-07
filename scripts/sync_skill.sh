#!/usr/bin/env bash
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DST="${1:-${HOME}/.gemini/config/skills/ass-studio}"

mkdir -p "$DST"
rsync -a --delete \
  --exclude '.git' \
  --exclude '__pycache__' \
  --exclude '.venv' \
  --exclude '*.bak.*' \
  "$SRC/" "$DST/"

echo "Synced $SRC -> $DST"
python3 "$DST/scripts/font_db.py" stats >/dev/null && echo "OK: font_db.py DB ready"
python3 "$DST/scripts/font_vi_patch.py" --list-profiles >/dev/null && echo "OK: font_vi_patch.py M7.1 ready"
