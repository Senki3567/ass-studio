#!/usr/bin/env bash
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CUSTOM_DST=""
ALL_TARGETS=0
TARGETS_CSV=""
DRY_RUN=0
WITH_AGENTS=0
WITH_COLAB=0
FULL_SYNC=0
GEMINI_ZIP=""
AGY_PLUGIN_DST=""
AGY_PLUGIN_EXPLICIT=0

ALL_NAMED_TARGETS=(claude codex opencode antigravity-ide antigravity-cli)

usage() {
  cat <<'EOF'
Usage: bash scripts/sync_skill.sh [OPTIONS] [CUSTOM_DST]

Sync the ass-studio skill repository to supported harnesses/IDEs:
  claude           -> ~/.claude/skills/ass-studio (and ~/.claude/agents/ with --with-agents)
  codex            -> ~/.agents/skills/ass-studio (plus ~/.codex/skills/ass-studio if ~/.codex exists)
  opencode         -> ~/.config/opencode/skills/ass-studio (and ~/.config/opencode/agents/ with --with-agents)
  antigravity-ide  -> ~/.gemini/config/skills/ass-studio
  antigravity-cli  -> ~/.gemini/antigravity-cli/skills/ass-studio

By default, auto-detects existing harness directories on this machine and syncs the lean core
(excluding tests/, evals/, references/archive/, references/evals/, colab_workers/, colab_*.py,
agents/claude|opencode, models/**/*.onnx, .git/, __pycache__/, .venv/).

Options:
  --targets <csv>   Comma-separated target list (e.g., claude,codex,opencode)
  --all-targets     Sync all 5 targets even if parent directories do not exist yet
  --with-agents     Also install the 3 read-only subagents (copies only those 3 files; never deletes your other agents)
  --with-colab      Include scripts/colab_bridge.py, colab_*_worker.py, colab_workers/, and Colab docs
  --full            Full sync including tests/, evals/, colab, references/archive/, references/evals/
  --antigravity-plugin [p]
                    Sync full native Antigravity plugin bundle (skill + 4 agents + MCP + hooks; default: ~/.gemini/config/plugins/ass-studio)
  --gemini-zip [p]  Package a zip for Gemini cloud (default: dist/ass-studio.zip, hard cap <= 100 files)
  --dry-run         Run pre-flight checks and print sync plan without writing to disk
  -h, --help        Show this help message
EOF
}

require_arg() {
  if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
    echo "ERROR: Missing value for $1" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --targets)
      require_arg "$@"
      TARGETS_CSV="$2"
      shift 2
      ;;
    --all-targets)
      ALL_TARGETS=1
      shift
      ;;
    --with-agents)
      WITH_AGENTS=1
      shift
      ;;
    --with-colab)
      WITH_COLAB=1
      shift
      ;;
    --full)
      FULL_SYNC=1
      shift
      ;;
    --antigravity-plugin)
      AGY_PLUGIN_EXPLICIT=1
      if [[ $# -ge 2 && -n "${2:-}" && "${2:-}" != -* ]]; then
        AGY_PLUGIN_DST="$2"
        shift 2
      else
        AGY_PLUGIN_DST="${HOME}/.gemini/config/plugins/ass-studio"
        shift
      fi
      ;;
    --gemini-zip)
      if [[ $# -ge 2 && -n "${2:-}" && "${2:-}" != -* ]]; then
        GEMINI_ZIP="$2"
        shift 2
      else
        GEMINI_ZIP="$SRC/dist/ass-studio.zip"
        shift
      fi
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "ERROR: Invalid option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ -n "$CUSTOM_DST" ]]; then
        echo "ERROR: Only one CUSTOM_DST is accepted: $1" >&2
        exit 2
      fi
      CUSTOM_DST="$1"
      shift
      ;;
  esac
done

# Pre-flight integrity gate (runs in both real and --dry-run modes)
SKILL_MD="$SRC/SKILL.md"
if [[ ! -f "$SKILL_MD" ]]; then
  echo "ERROR: Missing $SKILL_MD" >&2
  exit 2
fi
SKILL_BYTES="$(wc -c < "$SKILL_MD" | tr -d '[:space:]')"
if (( SKILL_BYTES > 16384 )); then
  echo "ERROR: SKILL.md exceeded 16384-byte budget (current: ${SKILL_BYTES} bytes)" >&2
  exit 2
fi
PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile "$SRC/scripts/_common.py" "$SRC/scripts/ass_core.py" "$SRC/scripts/studio_pipeline.py" "$SRC/scripts/agent_io.py" "$SRC/scripts/colab_bridge.py" "$SRC/scripts/colab_vector_worker.py" "$SRC/scripts/ass_studio_mcp.py" "$SRC/scripts/craft_bridge.py" "$SRC/scripts/sdf_matcap.py" "$SRC/scripts/bezier_fit.py" "$SRC"/scripts/surface_warp*.py "$SRC"/scripts/object_clip*.py "$SRC/scripts/ass_organize.py" "$SRC/scripts/font_render.py" "$SRC/scripts/font_outline_utils.py" "$SRC"/scripts/font_vi_*.py "$SRC"/scripts/colab_workers/*.py "$SRC/agents/antigravity/hooks/ass_guard.py"
echo "PREFLIGHT OK: SKILL.md=${SKILL_BYTES}B (<=16384B), core+Track1-3+MCP+Colab scripts compiled"

if [[ -n "$GEMINI_ZIP" ]]; then
  PYTHONDONTWRITEBYTECODE=1 python3 - "$SRC" "$GEMINI_ZIP" "$DRY_RUN" "$WITH_COLAB" <<'PY'
import pathlib, sys, zipfile

src = pathlib.Path(sys.argv[1]).resolve()
out_zip = pathlib.Path(sys.argv[2])
if not out_zip.is_absolute():
    out_zip = (pathlib.Path.cwd() / out_zip).resolve()
dry_run = sys.argv[3] == "1"
with_colab = sys.argv[4] == "1"

excluded_dirs = {
    ".git", "__pycache__", ".venv", ".cache", "work", "tmp", ".aistudio", "public",
    "dist", "data", "tests", "evals",
}
excluded_prefixes = (
    "references/archive/",
    "references/evals/",
    "agents/antigravity/",
    "agents/claude/",
    "agents/opencode/",
)
excluded_files = {
    ".gitignore", ".gitattributes", "README.md", "SETUP.md", "AGENTS.md",
    "agents/openai.yaml", "scripts/sync_skill.sh",
}
if not with_colab:
    excluded_prefixes = excluded_prefixes + ("scripts/colab_workers/",)
    excluded_files = excluded_files | {
        "scripts/colab_bridge.py",
        "scripts/colab_embed_worker.py",
        "scripts/colab_vector_worker.py",
        "references/typeset-motion/colab-gpu-offload.md",
    }

files = []
for p in sorted(src.rglob("*")):
    if not p.is_file():
        continue
    rel = p.relative_to(src).as_posix()
    parts = set(p.relative_to(src).parts)
    if parts & excluded_dirs:
        continue
    if rel in excluded_files or any(rel.startswith(pref) for pref in excluded_prefixes):
        continue
    if p.suffix in {".pyc", ".pyo", ".onnx"} or ".bak." in p.name:
        continue
    files.append((rel, p))

if len(files) > 100:
    sys.stderr.write(f"ERROR: Gemini zip exceeded 100-file limit ({len(files)}/100)\n")
    sys.exit(2)

if dry_run:
    print(f"[DRY-RUN] Gemini zip: {out_zip} (files={len(files)}/100)")
    sys.exit(0)

out_zip.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for rel, p in files:
        zf.write(p, arcname=rel)
size_kb = (out_zip.stat().st_size + 1023) // 1024
print(f"GEMINI-ZIP OK: {out_zip} (files={len(files)}/100, size={size_kb}KB)")
PY
  exit 0
fi

validate_target_name() {
  local name="$1"
  case "$name" in
    claude|codex|opencode|antigravity-ide|antigravity-cli) return 0 ;;
    *)
      echo "ERROR: Invalid target: '$name' (supported: ${ALL_NAMED_TARGETS[*]})" >&2
      exit 2
      ;;
  esac
}

resolve_target_paths() {
  local name="$1"
  case "$name" in
    claude)
      echo "${HOME}/.claude/skills/ass-studio"
      ;;
    codex)
      if [[ -z "$AGY_PLUGIN_DST" || ! -d "${HOME}/.codex" ]]; then
        echo "${HOME}/.agents/skills/ass-studio"
      fi
      if [[ -d "${HOME}/.codex" ]]; then
        echo "${HOME}/.codex/skills/ass-studio"
      fi
      ;;
    opencode)
      echo "${HOME}/.config/opencode/skills/ass-studio"
      ;;
    antigravity-ide)
      echo "${HOME}/.gemini/config/skills/ass-studio"
      ;;
    antigravity-cli)
      echo "${HOME}/.gemini/antigravity-cli/skills/ass-studio"
      ;;
  esac
}

target_parent_exists() {
  local name="$1"
  case "$name" in
    claude) [[ -d "${HOME}/.claude" ]] ;;
    codex) [[ -d "${HOME}/.agents" || -d "${HOME}/.codex" ]] ;;
    opencode) [[ -d "${HOME}/.config/opencode" ]] ;;
    antigravity-ide) [[ -d "${HOME}/.gemini/config" ]] ;;
    antigravity-cli) [[ -d "${HOME}/.gemini/antigravity-cli" ]] ;;
    *) return 1 ;;
  esac
}

check_safe_destination() {
  local dst="$1"
  python3 - "$SRC" "$dst" <<'PY'
import os, sys
src = os.path.realpath(sys.argv[1])
dst = os.path.realpath(os.path.abspath(sys.argv[2]))
if dst == src or dst.startswith(src + os.sep) or src.startswith(dst + os.sep):
    sys.stderr.write(f"ERROR: Unsafe destination path (overlaps or nests with source repo): {dst}\n")
    sys.exit(2)
PY
}

if [[ -n "$CUSTOM_DST" && ( -n "$TARGETS_CSV" || "$ALL_TARGETS" -eq 1 ) ]]; then
  echo "ERROR: Cannot combine CUSTOM_DST with --targets or --all-targets" >&2
  exit 2
fi

SELECTED_NAMES=()
DEST_PATHS=()

add_unique_name() {
  local candidate="$1"
  local existing
  for existing in "${SELECTED_NAMES[@]:-}"; do
    [[ "$existing" == "$candidate" ]] && return 0
  done
  SELECTED_NAMES+=("$candidate")
}

add_unique_dest() {
  local candidate="$1"
  local existing
  for existing in "${DEST_PATHS[@]:-}"; do
    [[ "$existing" == "$candidate" ]] && return 0
  done
  DEST_PATHS+=("$candidate")
}

if [[ -n "$CUSTOM_DST" ]]; then
  add_unique_dest "$CUSTOM_DST"
elif [[ -n "$TARGETS_CSV" ]]; then
  IFS=',' read -r -a RAW_NAMES <<< "$TARGETS_CSV"
  for raw in "${RAW_NAMES[@]}"; do
    trimmed="$(echo "$raw" | tr -d '[:space:]')"
    [[ -z "$trimmed" ]] && continue
    validate_target_name "$trimmed"
    add_unique_name "$trimmed"
  done
  if [[ ${#SELECTED_NAMES[@]} -eq 0 ]]; then
    echo "ERROR: --targets is empty" >&2
    exit 2
  fi
elif [[ "$ALL_TARGETS" -eq 1 ]]; then
  SELECTED_NAMES=("${ALL_NAMED_TARGETS[@]}")
elif [[ "$AGY_PLUGIN_EXPLICIT" -eq 1 ]]; then
  # Explicit --antigravity-plugin without --targets/--all-targets syncs only the plugin bundle
  :
else
  if [[ "$AGY_PLUGIN_EXPLICIT" -eq 0 && -d "${HOME}/.gemini/config/plugins/ass-studio" ]]; then
    AGY_PLUGIN_DST="${HOME}/.gemini/config/plugins/ass-studio"
  fi
  for name in "${ALL_NAMED_TARGETS[@]}"; do
    if [[ "$name" == "antigravity-ide" && -n "$AGY_PLUGIN_DST" ]]; then
      continue
    fi
    if target_parent_exists "$name"; then
      add_unique_name "$name"
    fi
  done
  if [[ ${#SELECTED_NAMES[@]} -eq 0 && -z "$AGY_PLUGIN_DST" ]]; then
    SELECTED_NAMES=(antigravity-ide)
  fi
fi

if [[ ${#SELECTED_NAMES[@]} -gt 0 ]]; then
  for name in "${SELECTED_NAMES[@]}"; do
    while IFS= read -r path_line; do
      [[ -n "$path_line" ]] && add_unique_dest "$path_line"
    done < <(resolve_target_paths "$name")
  done
fi

for DST in "${DEST_PATHS[@]}"; do
  check_safe_destination "$DST"
done
if [[ -n "$AGY_PLUGIN_DST" ]]; then
  check_safe_destination "$AGY_PLUGIN_DST"
fi

RSYNC_EXCLUDES=(
  --exclude '/.git'
  --exclude '__pycache__'
  --exclude '*.pyc'
  --exclude '/.venv'
  --exclude '/.cache'
  --exclude '/work'
  --exclude '/tmp'
  --exclude '*.bak.*'
  --exclude '*.onnx'
  --exclude '/.aistudio'
  --exclude '/public'
  --exclude '/dist'
)

if [[ "$FULL_SYNC" -eq 0 ]]; then
  RSYNC_EXCLUDES+=(
    --exclude '/tests'
    --exclude '/evals'
    --exclude '/references/archive'
    --exclude '/references/evals'
    --exclude '/agents/antigravity'
    --exclude '/agents/claude'
    --exclude '/agents/opencode'
    --exclude '/.gitignore'
    --exclude '/.gitattributes'
    --exclude '/README.md'
    --exclude '/SETUP.md'
    --exclude '/scripts/sync_skill.sh'
    --exclude '/data'
  )
  if [[ "$WITH_COLAB" -eq 0 ]]; then
    RSYNC_EXCLUDES+=(
      --exclude '/scripts/colab_workers'
      --exclude '/scripts/colab_bridge.py'
      --exclude '/scripts/colab_embed_worker.py'
      --exclude '/scripts/colab_vector_worker.py'
      --exclude '/references/typeset-motion/colab-gpu-offload.md'
    )
  fi
fi

sync_one_dir() {
  local dst="$1"
  local mode_label="lean"
  if [[ "$FULL_SYNC" -eq 1 ]]; then
    mode_label="full"
  elif [[ "$WITH_COLAB" -eq 1 ]]; then
    mode_label="lean+colab"
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[DRY-RUN] Sync skill (${mode_label}): $SRC -> $dst"
    return 0
  fi
  mkdir -p "$dst"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete --delete-excluded "${RSYNC_EXCLUDES[@]}" "$SRC/" "$dst/"
  else
    rm -rf "$dst"
    mkdir -p "$dst"
    cp -R "$SRC/." "$dst/"
    rm -rf "$dst/.git" "$dst/.venv" "$dst/.cache" "$dst/work" "$dst/tmp" "$dst/.aistudio" "$dst/public" "$dst/dist"
    find "$dst" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
    find "$dst" -type f \( -name '*.pyc' -o -name '*.bak.*' -o -name '*.onnx' \) -delete 2>/dev/null || true
    if [[ "$FULL_SYNC" -eq 0 ]]; then
      rm -rf "$dst/tests" "$dst/evals" "$dst/references/archive" "$dst/references/evals" \
             "$dst/agents/antigravity" "$dst/agents/claude" "$dst/agents/opencode" "$dst/data"
      rm -f "$dst/.gitignore" "$dst/.gitattributes" "$dst/README.md" "$dst/SETUP.md" "$dst/scripts/sync_skill.sh"
      if [[ "$WITH_COLAB" -eq 0 ]]; then
        rm -rf "$dst/scripts/colab_workers"
        rm -f "$dst/scripts/colab_bridge.py" "$dst/scripts/colab_embed_worker.py" \
              "$dst/scripts/colab_vector_worker.py" "$dst/references/typeset-motion/colab-gpu-offload.md"
      fi
    fi
  fi
  echo "Synced $SRC -> $dst (${mode_label})"
}

sync_agents_for() {
  local kind="$1"
  local src_dir=""
  local dst_dir=""
  case "$kind" in
    claude)
      src_dir="$SRC/agents/claude"
      dst_dir="${HOME}/.claude/agents"
      ;;
    opencode)
      src_dir="$SRC/agents/opencode"
      dst_dir="${HOME}/.config/opencode/agents"
      ;;
    *)
      return 0
      ;;
  esac

  if [[ ! -d "$src_dir" ]]; then
    echo "WARN: Missing $src_dir" >&2
    return 0
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[DRY-RUN] Sync read-only agents ($kind): $src_dir/*.md -> $dst_dir/"
    return 0
  fi

  mkdir -p "$dst_dir"
  for f in "$src_dir"/*.md; do
    [[ -f "$f" ]] || continue
    cp -f "$f" "$dst_dir/$(basename "$f")"
  done
  echo "Synced read-only agents ($kind) -> $dst_dir/"
}

sync_antigravity_plugin() {
  local plugin_dst="$1"
  local tpl="$SRC/agents/antigravity"
  if [[ ! -d "$tpl" ]]; then
    echo "ERROR: Missing $tpl" >&2
    exit 2
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[DRY-RUN] Sync Antigravity plugin: $tpl + skill(lean) -> $plugin_dst"
    return 0
  fi
  mkdir -p "$plugin_dst/agents" "$plugin_dst/assets" "$plugin_dst/hooks"
  cp -f "$tpl/plugin.json" "$plugin_dst/plugin.json"
  cp -f "$tpl/README.md" "$plugin_dst/README.md"
  cp -f "$tpl/hooks.json" "$plugin_dst/hooks.json"
  cp -f "$tpl/assets/logo.svg" "$plugin_dst/assets/logo.svg"
  cp -f "$tpl/hooks/ass_guard.py" "$plugin_dst/hooks/ass_guard.py"
  chmod +x "$plugin_dst/hooks/ass_guard.py"
  rm -f "$plugin_dst/agents"/*.md
  for f in "$tpl/agents"/*.md; do
    [[ -f "$f" ]] || continue
    cp -f "$f" "$plugin_dst/agents/$(basename "$f")"
  done
  sync_one_dir "$plugin_dst/skills/ass-studio"

  local mcp_script="$plugin_dst/skills/ass-studio/scripts/ass_studio_mcp.py"
  local py_bin
  py_bin="$(command -v python3 || echo python3)"
  local uv_bin
  uv_bin="$(command -v uv || true)"
  PYTHONDONTWRITEBYTECODE=1 python3 - "$plugin_dst/mcp_config.json" "$mcp_script" "$py_bin" "$uv_bin" <<'PY'
import json, pathlib, sys
out_path, mcp_script, py_bin, uv_bin = sys.argv[1:5]
if uv_bin:
    server = {
        "command": uv_bin,
        "args": ["run", "--with", "mcp", "python3", mcp_script],
        "env": {
            "ASS_STUDIO_PYTHON": py_bin,
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    }
else:
    server = {
        "command": py_bin,
        "args": [mcp_script],
        "env": {
            "ASS_STUDIO_PYTHON": py_bin,
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    }
pathlib.Path(out_path).write_text(
    json.dumps({"mcpServers": {"ass-studio": server}}, indent=2) + "\n",
    encoding="utf-8",
)
PY
  echo "Synced Antigravity plugin -> $plugin_dst (skill + 4 agents + MCP + hooks)"
}

for DST in "${DEST_PATHS[@]}"; do
  sync_one_dir "$DST"
done

if [[ -n "$AGY_PLUGIN_DST" ]]; then
  sync_antigravity_plugin "$AGY_PLUGIN_DST"
fi

if [[ "$WITH_AGENTS" -eq 1 ]]; then
  if [[ -n "$CUSTOM_DST" ]]; then
    echo "NOTE: --with-agents applies only to claude/opencode targets (ignored with CUSTOM_DST)."
  else
    for name in "${SELECTED_NAMES[@]}"; do
      if [[ "$name" == "claude" || "$name" == "opencode" ]]; then
        sync_agents_for "$name"
      fi
    done
  fi
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "DRY-RUN COMPLETE: ${#DEST_PATHS[@]} skill destination(s) checked."
  exit 0
fi

PRIMARY_DST="${DEST_PATHS[0]:-${AGY_PLUGIN_DST}/skills/ass-studio}"
COMPILE_LIST=(
  "$PRIMARY_DST/scripts/_common.py"
  "$PRIMARY_DST/scripts/studio_pipeline.py"
  "$PRIMARY_DST/scripts/agent_io.py"
  "$PRIMARY_DST/scripts/ass_studio_mcp.py"
  "$PRIMARY_DST/scripts/craft_bridge.py"
  "$PRIMARY_DST/scripts/sdf_matcap.py"
  "$PRIMARY_DST/scripts/bezier_fit.py"
  "$PRIMARY_DST"/scripts/surface_warp*.py
  "$PRIMARY_DST"/scripts/object_clip*.py
  "$PRIMARY_DST/scripts/ass_organize.py"
  "$PRIMARY_DST/scripts/font_render.py"
  "$PRIMARY_DST/scripts/font_outline_utils.py"
  "$PRIMARY_DST"/scripts/font_vi_*.py
)
if [[ -f "$PRIMARY_DST/scripts/colab_bridge.py" ]]; then
  COMPILE_LIST+=("$PRIMARY_DST/scripts/colab_bridge.py")
fi
if [[ -d "$PRIMARY_DST/scripts/colab_workers" ]]; then
  COMPILE_LIST+=("$PRIMARY_DST"/scripts/colab_workers/*.py)
fi
PYTHONDONTWRITEBYTECODE=1 python3 - "${COMPILE_LIST[@]}" <<'PY'
import pathlib, py_compile, sys, tempfile
with tempfile.TemporaryDirectory(prefix="ass_sync_compile_") as td:
    td_p = pathlib.Path(td)
    for idx, src in enumerate(sys.argv[1:]):
        py_compile.compile(src, cfile=str(td_p / f"{idx}_{pathlib.Path(src).name}.pyc"), doraise=True)
PY
PYTHONDONTWRITEBYTECODE=1 python3 "$PRIMARY_DST/scripts/font_db.py" stats >/dev/null 2>&1 && echo "OK: font_db.py DB ready" || echo "NOTE: font_db.py DB is not initialized on this machine"
PYTHONDONTWRITEBYTECODE=1 python3 "$PRIMARY_DST/scripts/font_vi_patch.py" --list-profiles >/dev/null 2>&1 && echo "OK: font_vi_patch.py M7.1 ready" || echo "NOTE: font_vi_patch.py is not ready on this machine"
SYNC_FILES="$(find "$PRIMARY_DST" -type f | wc -l | tr -d '[:space:]')"
SYNC_KB="$(du -sk "$PRIMARY_DST" | awk '{print $1}')"
echo "POST-SYNC OK: $PRIMARY_DST (files=${SYNC_FILES}, size=${SYNC_KB}KB)"
if [[ "$FULL_SYNC" -eq 0 && "$WITH_COLAB" -eq 0 ]]; then
  if (( SYNC_FILES > 100 || SYNC_KB >= 5120 )); then
    echo "WARN: Lean core sync exceeded budget (files=${SYNC_FILES}/100, size=${SYNC_KB}KB/5120KB)" >&2
  fi
fi
