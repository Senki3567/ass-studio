#!/usr/bin/env python3
"""Fast-exit Antigravity lifecycle guard for ASS Studio.

Events handled (protojson camelCase stdin/stdout):
- PreToolUse (write/edit): asks before mutating an existing baseline .ass/.ssa
  in place (allows new files, work/tmp scratch, and explicit candidate suffixes).
- PostToolUse (write/edit): runs a fast lint-tags check on edited .ass/.ssa
  files (<= 2 MB) and records any FAIL status in scratch state without
  clobbering the tool result.
- PreInvocation: fast-exits unless a pending lint FAIL exists for the current
  conversation, then injects a concise systemMessage once.
- Stop: if an edited .ass/.ssa file still has an unresolved lint FAIL and
  continuationActive is false, requests one continuation pass.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ASS_EXTS = {".ass", ".ssa"}
SAFE_DIR_PARTS = {"work", "tmp", "scratch", "candidates", "out", "output"}
CANDIDATE_MARKERS = (
    ".cand.",
    ".candidate.",
    ".patched.",
    ".out.",
    ".vi.",
    ".from-jp.",
    ".work.",
    ".tmp.",
    ".bak.",
)
MAX_LINT_BYTES = 2 * 1024 * 1024


def _emit(obj: dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    return 0


def _extract_target_path(args: dict[str, Any], cwd: str) -> Path | None:
    if not isinstance(args, dict):
        return None
    raw = (
        args.get("Path")
        or args.get("TargetFile")
        or args.get("path")
        or args.get("file_path")
        or args.get("filePath")
    )
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute() and cwd:
        p = Path(cwd) / p
    return p


def _is_ass_path(p: Path | None) -> bool:
    return p is not None and p.suffix.lower() in ASS_EXTS


def _is_candidate_or_scratch(p: Path, cwd: str = "") -> bool:
    rel_parts: tuple[str, ...] = ()
    if cwd:
        try:
            rel_parts = p.resolve().relative_to(Path(cwd).resolve()).parts[:-1]
        except ValueError:
            rel_parts = p.parts[:-1]
    else:
        rel_parts = p.parts[:-1]
    parts_lower = {part.lower() for part in rel_parts}
    if parts_lower & SAFE_DIR_PARTS:
        return True
    name_lower = p.name.lower()
    if any(marker in name_lower for marker in CANDIDATE_MARKERS):
        return True
    try:
        if any(p.parent.glob(f"{p.name}.bak*")):
            return True
    except OSError:
        pass
    return False


def _state_path(payload: dict[str, Any]) -> Path:
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        base = Path(art_dir) / "scratch"
    else:
        base = Path(tempfile.gettempdir()) / "ass_studio_hooks"
    return base / ".ass_studio_hook_state.json"


def _load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except OSError:
        pass


def _find_ass_tools() -> Path | None:
    plugin_root = os.environ.get("PLUGIN_ROOT", "").strip()
    candidates = []
    if plugin_root:
        candidates.append(Path(plugin_root) / "skills" / "ass-studio" / "scripts" / "ass_tools.py")
    here = Path(__file__).resolve()
    candidates.extend([
        here.parent.parent / "skills" / "ass-studio" / "scripts" / "ass_tools.py",
        here.parent.parent.parent / "scripts" / "ass_tools.py",
    ])
    for c in candidates:
        if c.is_file():
            return c
    return None


def _handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    cwd = str(payload.get("cwd") or "")
    target = _extract_target_path(tc.get("args") or {}, cwd)
    if not _is_ass_path(target):
        return {}
    assert target is not None
    if not target.exists():
        return {}
    if _is_candidate_or_scratch(target, cwd):
        return {}
    return {
        "decision": "ask",
        "reason": (
            f"ASS Studio guard: direct edit on existing baseline '{target.name}'. "
            "Prefer writing a candidate file (e.g. under work/ or *.cand.ass) and verifying via ass_tools.py compare."
        ),
    }


def _handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("error"):
        return {}
    tc = payload.get("toolCall") or {}
    target = _extract_target_path(tc.get("args") or {}, str(payload.get("cwd") or ""))
    if not _is_ass_path(target):
        return {}
    assert target is not None
    if not target.is_file():
        return {}
    try:
        if target.stat().st_size > MAX_LINT_BYTES:
            return {}
    except OSError:
        return {}

    ass_tools = _find_ass_tools()
    if ass_tools is None:
        return {}

    conv_id = str(payload.get("conversationId") or "default")
    st_path = _state_path(payload)
    state = _load_state(st_path)
    conv_state = state.setdefault(conv_id, {"lint_failures": {}})
    failures: dict[str, Any] = conv_state.setdefault("lint_failures", {})
    key = str(target)

    try:
        proc = subprocess.run(
            [sys.executable, str(ass_tools), "lint-tags", str(target), "--compact"],
            capture_output=True,
            text=True,
            timeout=4,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        raw = (proc.stdout or "").strip()
        summary = ""
        is_fail = False
        if raw:
            parsed = json.loads(raw)
            ev_issues = int(parsed.get("events_with_issues_count") or 0)
            doc_issues = int(parsed.get("document_issues_count") or 0)
            status = str(parsed.get("status") or "").upper()
            if ev_issues > 0 or doc_issues > 0 or status == "FAIL":
                is_fail = True
                sample = ""
                findings = parsed.get("findings") or []
                if findings and isinstance(findings[0], dict):
                    first = findings[0]
                    iss_list = [i.get("issue") for i in (first.get("issues") or []) if isinstance(i, dict)]
                    sample = f" (e.g. L{first.get('line')}: {','.join(str(x) for x in iss_list[:2])})"
                summary = f"events_with_issues={ev_issues}, document_issues={doc_issues}{sample}"
        elif proc.returncode != 0:
            is_fail = True
            summary = f"lint-tags rc={proc.returncode}"

        if is_fail:
            failures[key] = {"summary": summary, "notified": False}
        else:
            failures.pop(key, None)
        _save_state(st_path, state)
    except Exception:
        pass
    return {}


def _handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    st_path = _state_path(payload)
    if not st_path.is_file():
        return {}
    conv_id = str(payload.get("conversationId") or "default")
    state = _load_state(st_path)
    failures = (state.get(conv_id) or {}).get("lint_failures") or {}
    pending = [(fp, info) for fp, info in failures.items() if not info.get("notified")]
    if not pending:
        return {}
    lines = ["[ASS Studio PostToolUse lint-tags FAIL]"]
    for fp, info in pending[:5]:
        lines.append(f"- {Path(fp).name}: {info.get('summary', 'FAIL')}")
        info["notified"] = True
    lines.append("Fix tag syntax errors and re-run lint-tags before delivering.")
    _save_state(st_path, state)
    return {
        "injectSteps": [
            {"systemMessage": {"systemMessage": "\n".join(lines)}}
        ]
    }


def _handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("continuationActive"):
        return {}
    if payload.get("terminationReason") != "NO_TOOL_CALL":
        return {}
    st_path = _state_path(payload)
    if not st_path.is_file():
        return {}
    conv_id = str(payload.get("conversationId") or "default")
    state = _load_state(st_path)
    failures = (state.get(conv_id) or {}).get("lint_failures") or {}
    if not failures:
        return {}
    names = ", ".join(Path(fp).name for fp in list(failures.keys())[:3])
    return {
        "decision": "continue",
        "reason": f"ASS Studio guard: unresolved lint-tags FAIL on {names}. Fix or report explicitly before stopping.",
    }


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return _emit({})
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return _emit({})
        event = payload.get("hookEventName")
        if event == "PreToolUse":
            return _emit(_handle_pre_tool_use(payload))
        if event == "PostToolUse":
            return _emit(_handle_post_tool_use(payload))
        if event == "PreInvocation":
            return _emit(_handle_pre_invocation(payload))
        if event == "Stop":
            return _emit(_handle_stop(payload))
        return _emit({})
    except Exception:
        return _emit({})


if __name__ == "__main__":
    raise SystemExit(main())
