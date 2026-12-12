#!/usr/bin/env bash
# Cài đặt và đồng bộ 7 companion skills bổ trợ cho ASS Studio trên nhiều thiết bị/harness.
# Đọc nguồn sự thật duy nhất từ companion-skills.json trong repo ass-studio.

set -euo pipefail

SKILL_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="${SKILL_ROOT}/companion-skills.json"

MODE="install"
DRY_RUN=0
TARGET="all"
ONLY_CSV=""
QC_DIR="${HOME}/.local/share/ass-studio/companions/qc-skill"
REMOTION_TMP=""

usage() {
  cat <<'EOF'
Usage: bash scripts/install_companion_skills.sh [OPTIONS]

Quản lý và cài đặt 7 companion skills được khai báo trong companion-skills.json.

Options:
  --list                 Liệt kê đầy đủ 7 companion skills, vai trò và lệnh cài
  --dry-run              Chỉ in các lệnh sẽ chạy, không thay đổi hệ thống
  --target <harness>     Đích cài: gemini | claude | codex | cursor | opencode | all (mặc định: all)
  --only <id1,id2,...>   Chỉ cài một tập con theo id trong companion-skills.json
  --qc-dir <path>        Thư mục clone/cài kajisho5/qc-skill (mặc định: ~/.local/share/ass-studio/companions/qc-skill)
  -h, --help             Hiển thị hướng dẫn này

Ví dụ:
  bash scripts/install_companion_skills.sh --list
  bash scripts/install_companion_skills.sh --dry-run --target all
  bash scripts/install_companion_skills.sh --target claude --only motion-design-skills,canvas-design
EOF
}

require_arg() {
  if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
    echo "ERROR: Thiếu giá trị cho $1" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list)
      MODE="list"
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --target)
      require_arg "$@"
      TARGET="$2"
      shift 2
      ;;
    --only)
      require_arg "$@"
      ONLY_CSV="$2"
      shift 2
      ;;
    --qc-dir)
      require_arg "$@"
      QC_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Tham số không hợp lệ: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -f "$MANIFEST" ]]; then
  echo "ERROR: Không tìm thấy manifest: $MANIFEST" >&2
  exit 1
fi

case "$TARGET" in
  gemini|claude|codex|cursor|opencode|all) ;;
  *)
    echo "ERROR: --target phải thuộc {gemini, claude, codex, cursor, opencode, all}, nhận: $TARGET" >&2
    exit 2
    ;;
esac

resolve_harness_dirs() {
  case "$TARGET" in
    gemini)   echo "${HOME}/.gemini/config/skills" ;;
    claude)   echo "${HOME}/.claude/skills" ;;
    codex)
      echo "${HOME}/.codex/skills"
      if [[ -d "${HOME}/.agents" ]]; then
        echo "${HOME}/.agents/skills"
      fi
      ;;
    cursor)   echo "${HOME}/.cursor/skills" ;;
    opencode) echo "${HOME}/.config/opencode/skills" ;;
    all)
      local dirs=()
      for d in \
        "${HOME}/.gemini/config/skills" \
        "${HOME}/.claude/skills" \
        "${HOME}/.codex/skills" \
        "${HOME}/.agents/skills" \
        "${HOME}/.config/opencode/skills" \
        "${HOME}/.cursor/skills"; do
        if [[ -d "$(dirname "$d")" ]]; then
          dirs+=("$d")
        fi
      done
      if [[ ${#dirs[@]} -eq 0 ]]; then
        dirs=("${HOME}/.gemini/config/skills")
      fi
      printf '%s\n' "${dirs[@]}"
      ;;
  esac
}

resolve_skills_agents() {
  case "$TARGET" in
    gemini)   echo "antigravity" ;;
    claude)   echo "claude-code" ;;
    codex)    echo "codex" ;;
    cursor)   echo "cursor" ;;
    opencode) echo "opencode" ;;
    all)
      local agents=()
      [[ -d "${HOME}/.gemini/config" ]] && agents+=("antigravity")
      [[ -d "${HOME}/.claude" ]] && agents+=("claude-code")
      [[ -d "${HOME}/.codex" || -d "${HOME}/.agents" ]] && agents+=("codex")
      [[ -d "${HOME}/.config/opencode" ]] && agents+=("opencode")
      [[ -d "${HOME}/.cursor" ]] && agents+=("cursor")
      if [[ ${#agents[@]} -eq 0 ]]; then
        agents=("antigravity")
      fi
      printf '%s\n' "${agents[@]}"
      ;;
  esac
}

if [[ "$MODE" == "list" ]]; then
  python3 - "$MANIFEST" <<'PY'
import json, sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
skills = data.get("skills", [])
print(f"ASS Studio Companion Skills Manifest ({data.get('schema')} v{data.get('version')}) — {len(skills)} skills\n")
for idx, s in enumerate(skills, 1):
    roles = ", ".join(s.get("ass_studio_roles", []))
    print(f"[{idx}] {s['id']}  ({s['name']})")
    print(f"    Layer  : {s['layer']} | Roles: {roles}")
    print(f"    Repo   : {s['repo_url']}")
    print(f"    Install: {s['install']['command']}")
    if s['install'].get('verify_command'):
        print(f"    Verify : {s['install']['verify_command']}")
    print()
PY
  exit 0
fi

run_cmd() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    printf '+'
    printf ' %q' "$@"
    printf '\n'
    "$@" </dev/null
  fi
}

should_include() {
  local id="$1"
  if [[ -z "$ONLY_CSV" ]]; then
    return 0
  fi
  IFS=',' read -r -a wanted <<< "$ONLY_CSV"
  for item in "${wanted[@]}"; do
    if [[ "$item" == "$id" ]]; then
      return 0
    fi
  done
  return 1
}

mapfile -t HARNESS_DIRS < <(resolve_harness_dirs)
mapfile -t SKILLS_AGENTS < <(resolve_skills_agents)

echo "=== ASS Studio Companion Skills Installer ==="
echo "Manifest : $MANIFEST"
echo "Target   : $TARGET"
echo "Dry-run  : $DRY_RUN"
echo "Dirs     : ${HARNESS_DIRS[*]}"
echo "Agents   : ${SKILLS_AGENTS[*]}"
echo

if [[ "$DRY_RUN" -eq 0 ]]; then
  command -v git >/dev/null 2>&1 || { echo "ERROR: Thiếu git trên PATH." >&2; exit 1; }
fi

run_npx_skills_cmd() {
  local cmd_str="$1"
  local -a base_cmd
  read -r -a base_cmd <<< "$cmd_str"
  if [[ "${base_cmd[0]:-}" == "npx" ]]; then
    run_cmd npx --yes "${base_cmd[@]:1}" -g -y -a "${SKILLS_AGENTS[@]}"
  else
    run_cmd "${base_cmd[@]}" -g -y -a "${SKILLS_AGENTS[@]}"
  fi
}

install_one() {
  local id="$1"
  local method="$2"
  local cmd="$3"
  local repo="$4"
  local skill_path="$5"

  echo "--- [$id] ($method) ---"
  case "$method" in
    npx_skills)
      if [[ "$DRY_RUN" -eq 0 ]] && ! command -v npx >/dev/null 2>&1; then
        echo "WARN: Không có npx trên PATH; bỏ qua $id (có thể cài thủ công từ $repo)." >&2
        return 0
      fi
      run_npx_skills_cmd "$cmd"
      ;;
    npx_skills_or_git)
      if command -v npx >/dev/null 2>&1 || [[ "$DRY_RUN" -eq 1 ]]; then
        run_npx_skills_cmd "$cmd"
      else
        REMOTION_TMP="$(mktemp -d)"
        run_cmd git clone --depth 1 "$repo" "$REMOTION_TMP/repo"
        for hdir in "${HARNESS_DIRS[@]}"; do
          run_cmd mkdir -p "$hdir"
          run_cmd cp -r "$REMOTION_TMP/repo/$skill_path" "$hdir/"
        done
        rm -rf "$REMOTION_TMP"
      fi
      ;;
    npx_cli)
      if [[ "$DRY_RUN" -eq 0 ]] && ! command -v npx >/dev/null 2>&1; then
        echo "WARN: Không có npx trên PATH; bỏ qua $id (cài thủ công từ $repo)." >&2
        return 0
      fi
      for hdir in "${HARNESS_DIRS[@]}"; do
        run_cmd mkdir -p "$hdir"
        run_cmd npx --yes ffmpeg-skill --dir "$hdir"
      done
      run_cmd npx --yes ffmpeg-skill doctor
      ;;
    git_pip)
      local qc_venv="${QC_DIR}/.venv"
      run_cmd mkdir -p "$(dirname "$QC_DIR")"
      if [[ -d "$QC_DIR/.git" ]]; then
        run_cmd git -C "$QC_DIR" pull --ff-only
      else
        run_cmd git clone "$repo" "$QC_DIR"
      fi
      if [[ "$DRY_RUN" -eq 1 ]] || [[ ! -x "${qc_venv}/bin/python3" ]]; then
        run_cmd python3 -m venv "$qc_venv"
      fi
      run_cmd "${qc_venv}/bin/pip" install -e "$QC_DIR"
      run_cmd mkdir -p "${HOME}/.local/bin"
      if [[ "$DRY_RUN" -eq 1 ]] || [[ -x "${qc_venv}/bin/qc" ]]; then
        run_cmd ln -sfn "${qc_venv}/bin/qc" "${HOME}/.local/bin/qc"
        if [[ "$DRY_RUN" -eq 0 && ":${PATH}:" != *":${HOME}/.local/bin:"* ]]; then
          echo "NOTE: Hãy thêm '${HOME}/.local/bin' vào PATH để gọi trực tiếp lệnh 'qc'."
        fi
      else
        echo "WARN: Không tìm thấy ${qc_venv}/bin/qc để tạo symlink." >&2
      fi
      for hdir in "${HARNESS_DIRS[@]}"; do
        run_cmd mkdir -p "$hdir/$id"
        run_cmd cp "$QC_DIR/SKILL.md" "$hdir/$id/SKILL.md"
      done
      ;;
    *)
      echo "WARN: Không nhận diện install method '$method' cho $id; chạy lệnh mặc định." >&2
      local -a fallback_cmd
      read -r -a fallback_cmd <<< "$cmd"
      run_cmd "${fallback_cmd[@]}"
      ;;
  esac
  echo
}

while IFS=$'\t' read -r -u 3 s_id s_method s_cmd s_repo s_path; do
  if should_include "$s_id"; then
    install_one "$s_id" "$s_method" "$s_cmd" "$s_repo" "$s_path"
  fi
done 3< <(python3 - "$MANIFEST" <<'PY'
import json, sys
from pathlib import Path
data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for s in data.get("skills", []):
    print("\t".join([
        s["id"],
        s["install"]["method"],
        s["install"]["command"],
        s["repo_url"],
        s.get("skill_path") or "",
    ]))
PY
)

echo "Hoàn tất quy trình companion skills (dry-run=$DRY_RUN)."
