#!/usr/bin/env bash
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CUSTOM_DST=""
WITH_COMPANIONS=0
COMPANION_TARGET="all"

require_arg() {
  if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
    echo "ERROR: Thiếu giá trị cho $1" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-companions)
      WITH_COMPANIONS=1
      shift
      ;;
    --companion-target)
      require_arg "$@"
      COMPANION_TARGET="$2"
      shift 2
      ;;
    *)
      CUSTOM_DST="$1"
      shift
      ;;
  esac
done

if [[ -n "$CUSTOM_DST" ]]; then
  TARGETS=("$CUSTOM_DST")
else
  TARGETS=(
    "${HOME}/.gemini/config/skills/ass-studio"
    "${HOME}/.agents/skills/ass-studio"
    "${HOME}/.claude/skills/ass-studio"
  )
fi

for DST in "${TARGETS[@]}"; do
  mkdir -p "$DST"
  rsync -a --delete \
    --exclude '.git' \
    --exclude '__pycache__' \
    --exclude '.venv' \
    --exclude '*.bak.*' \
    "$SRC/" "$DST/"
  echo "Synced $SRC -> $DST"
done

PRIMARY_DST="${TARGETS[0]}"
python3 "$PRIMARY_DST/scripts/font_db.py" stats >/dev/null 2>&1 && echo "OK: font_db.py DB ready" || echo "NOTE: font_db.py DB chưa khởi tạo trên máy này"
python3 "$PRIMARY_DST/scripts/font_vi_patch.py" --list-profiles >/dev/null 2>&1 && echo "OK: font_vi_patch.py M7.1 ready" || echo "NOTE: font_vi_patch.py chưa sẵn sàng trên máy này"

if [[ -f "$PRIMARY_DST/companion-skills.json" ]]; then
  COMP_COUNT="$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1], encoding="utf-8")).get("skills", [])))' "$PRIMARY_DST/companion-skills.json")"
  echo "OK: companion-skills.json synced ($COMP_COUNT companion skills registered)"
fi

if [[ "$WITH_COMPANIONS" -eq 1 ]]; then
  bash "$PRIMARY_DST/scripts/install_companion_skills.sh" --target "$COMPANION_TARGET"
fi
