#!/usr/bin/env python3
"""Unified 6-Mega-Tool MCP Server wrapping ASS Studio's 0-dep Python CLIs.

Run via `uv run --with mcp python3 scripts/ass_studio_mcp.py` (no system pip install needed).
Also supports standalone `--help` and `--list-tools` without `mcp` installed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import _common
    agent_io = _common.load_agent_io()
except ImportError:
    try:
        import agent_io
    except ImportError:
        class _MinimalAgentIO:
            @staticmethod
            def add_compact_arg(p): p.add_argument("--compact", action="store_true", default=False)
            @staticmethod
            def add_schema_arg(p): p.add_argument("--schema", action="store_true", default=False)
            @staticmethod
            def is_compact(flag=False): return bool(flag)
            @classmethod
            def emit_json(cls, data, *, compact=False, **_kw):
                print(json.dumps(data, ensure_ascii=False, indent=None if compact else 2, separators=(",", ":") if compact else None))
            @staticmethod
            def emit_error(code, message, *, exit_code=2, **_kw):
                print(json.dumps({"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)
                return int(exit_code)
        agent_io = _MinimalAgentIO

_MAX_ERR_OUTPUT_CHARS = 4000


TOOL_CATALOG: dict[str, dict[str, Any]] = {
    "ass_qc": {
        "description": "Technical QC, unified deliver-gate, series audit, span_detect (single-pass appear/disappear/flash/cadence), tag lint, timing QC, font audit, hostile-style torture, FBF/fold audit, KFX inspect, diff compare, and environment probe.",
        "actions": ["qc", "deliver_gate", "series_qc", "span_detect", "lint_tags", "timing_qc", "font_audit", "style_torture", "fbf_audit", "kfx_inspect", "compare", "probe_env"],
    },
    "ass_edit": {
        "description": "Inspect ASS, field-scoped patch, sync FBF, optimize FBF/gradients, subset fonts, compile ass2ttf, organize Actor taxonomy & folds, run local audio_timing (SubWave waveform/Lazy retime/smart-split), or run EN-VI sub_align / ocr_worker.",
        "actions": [
            "inspect", "patch", "sync_fbf", "optimize", "font_subset", "ass2ttf", "mux_preflight",
            "organize", "organize_wrap", "organize_lint", "inspect_folds", "strip_folds",
            "audio_timing", "sub_align", "ocr_worker",
        ],
    },
    "ass_visual": {
        "description": "Visual QA pipeline, 1-shot sign_prepare, deterministic cover_probe/cover_reconstruct/snap_mask (sign_cover.py), fit_box (in-memory libass binary search), mpv-probe/preview-burn with numeric diagnostics & visual_gate, OKLab readability, seam check, blur_match, and debug fallback ruler-crop (prefer hikarisub MCP visual_sample_frame_color/typeset_check/media_burn_clip after search_tools when connected).",
        "actions": ["visual_qa", "sign_probe", "sign_prepare", "cover_probe", "cover_reconstruct", "snap_mask", "fit_box", "mpv_probe", "ruler_crop", "compare", "readability", "seam_check", "blur_calib", "blur_match", "preview_burn"],
    },
    "ass_motion": {
        "description": "ASS-core motion/clip bridges: craft_recipe (27 verified HikariSub & ArtCraft MCP playbooks — call FIRST), craft_bridge (VectorCraft SVG/font-assist, PhotoCraft mask->ASS, EffectCraft keyframes/masks/cornerpin/audio-kfx/render-compare, HikariSub check), object_clip (Anime Lineart-First C(s) & --emit-outline-ribbon), sdf_matcap, surface_warp, shape_ops, and headless fallbacks (probe/fit_curve/compile/quad3d/track with --emit-ass — prefer EffectCraft/HikariSub MCP when connected).",
        "actions": ["probe", "fit_curve", "compile", "quad3d", "track", "shape_ops", "envelope_warp", "tps_warp", "per_char_warp", "fold_shading", "surface_warp", "object_clip", "craft_bridge", "craft_recipe", "sdf_matcap"],
    },
    "ass_font": {
        "description": "FontDB inspect/search/match-font/match-image/match-glyphs/match-attrs/embed-fontrec and M7.1 Vietnamese font patch/verify/tweak.",
        "actions": ["inspect", "search", "match_font", "match_image", "match_glyphs", "match_attrs", "embed_fontrec", "vi_patch", "verify", "tweak"],
    },
    "ass_colab": {
        "description": "Quota-aware Google Colab GPU/CPU offload (status, start_gpu, stop, audio, mesh_track, roto, cleanplate, depth_surface, ocr_sr, sign_scan, curved_text, param_opt, embed, font_vlm, vector).",
        "actions": ["status", "start_gpu", "stop", "run_audio", "run_mesh_track", "run_roto", "run_cleanplate", "run_depth_surface", "run_ocr_sr", "run_sign_scan", "run_curved_text", "run_param_opt", "run_embed", "run_font_vlm", "run_vector"],
    },
}


def _err_json(code: str, message: str, *, field_path: str | None = None, hint: str | None = None, valid_actions: list[str] | None = None) -> str:
    err: dict[str, Any] = {"code": code, "message": message}
    if field_path is not None:
        err["field_path"] = field_path
    if hint is not None:
        err["hint"] = hint
    if valid_actions is not None:
        err["valid_actions"] = valid_actions
    return json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":"))


def _require_action(tool_name: str, action: str) -> str | None:
    allowed = TOOL_CATALOG[tool_name]["actions"]
    if action not in allowed:
        return _err_json(
            "invalid_action",
            f"{tool_name}: unsupported action {action!r}",
            field_path="$.action",
            hint=f"Choose one of {allowed}.",
            valid_actions=allowed,
        )
    return None


_CLI_PYTHON_CACHE: str | None = None


def _resolve_cli_python() -> str:
    """Resolve a Python interpreter with project dependencies (numpy/PIL) when launched inside an isolated `uv run --with mcp` env."""
    global _CLI_PYTHON_CACHE
    if _CLI_PYTHON_CACHE:
        return _CLI_PYTHON_CACHE
    override = os.environ.get("ASS_STUDIO_PYTHON", "").strip()
    if override and Path(override).is_file():
        _CLI_PYTHON_CACHE = override
        return _CLI_PYTHON_CACHE
    if importlib.util.find_spec("numpy") is not None:
        _CLI_PYTHON_CACHE = sys.executable
        return _CLI_PYTHON_CACHE

    cur_real = os.path.realpath(sys.executable)
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(p: Path | str) -> None:
        sp = str(p)
        if not sp or not Path(sp).is_file() or not os.access(sp, os.X_OK):
            return
        rp = os.path.realpath(sp)
        if rp == cur_real or rp in seen or "/.cache/uv/" in rp:
            return
        seen.add(rp)
        candidates.append(sp)

    _add(SCRIPTS_DIR.parent / ".venv" / "bin" / "python3")
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry:
            _add(Path(entry) / "python3")
    for fallback in ("/usr/bin/python3", "/usr/local/bin/python3"):
        _add(fallback)

    for cand in candidates:
        try:
            chk = subprocess.run([cand, "-c", "import numpy"], capture_output=True, timeout=5, check=False)
            if chk.returncode == 0:
                _CLI_PYTHON_CACHE = cand
                return cand
        except (OSError, subprocess.TimeoutExpired):
            continue

    _CLI_PYTHON_CACHE = candidates[0] if candidates else sys.executable
    return _CLI_PYTHON_CACHE


def _truncate_text(text: str, limit: int = _MAX_ERR_OUTPUT_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"... [truncated {len(text) - limit} chars]", True


def _run_cli(script_name: str, argv: list[str], *, compact: bool = True, inject_compact_flag: bool = True) -> str:
    script_path = (SCRIPTS_DIR / script_name).resolve()
    scripts_root = SCRIPTS_DIR.resolve()
    if not script_path.is_file() or scripts_root not in script_path.parents:
        return _err_json("missing_script", f"Sibling script not found: {script_name}")
    cmd = [_resolve_cli_python(), str(script_path), *argv]
    if compact and inject_compact_flag:
        if "--" in cmd:
            sep_idx = cmd.index("--")
            if "--compact" not in cmd[:sep_idx]:
                cmd.insert(sep_idx, "--compact")
        elif "--compact" not in cmd:
            cmd.append("--compact")
    env = dict(os.environ)
    if compact:
        env["ASS_STUDIO_COMPACT"] = "1"
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode == 0:
        if stdout:
            try:
                parsed = json.loads(stdout)
                return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
            except json.JSONDecodeError:
                out_c, trunc = _truncate_text(stdout)
                return json.dumps({"ok": True, "stdout": out_c, "stdout_truncated": trunc, "returncode": 0}, ensure_ascii=False, separators=(",", ":"))
        return json.dumps({"ok": True, "returncode": 0}, ensure_ascii=False, separators=(",", ":"))
    stderr_c, stderr_trunc = _truncate_text(stderr)
    stdout_c, stdout_trunc = _truncate_text(stdout)
    if stdout:
        try:
            parsed = json.loads(stdout)
            if isinstance(parsed, dict):
                parsed.setdefault("ok", False)
                parsed.setdefault("returncode", proc.returncode)
                if stderr_c:
                    parsed.setdefault("stderr", stderr_c)
                    if stderr_trunc:
                        parsed.setdefault("stderr_truncated", True)
                return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            pass
    if stderr:
        try:
            parsed_err = json.loads(stderr)
            if isinstance(parsed_err, dict):
                parsed_err.setdefault("returncode", proc.returncode)
                return json.dumps(parsed_err, ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            pass
    err_payload: dict[str, Any] = {"ok": False, "returncode": proc.returncode, "stderr": stderr_c, "stdout": stdout_c}
    if stderr_trunc:
        err_payload["stderr_truncated"] = True
    if stdout_trunc:
        err_payload["stdout_truncated"] = True
    return json.dumps(err_payload, ensure_ascii=False, separators=(",", ":"))


def dispatch_ass_qc(
    action: str,
    ass_path: str | None = None,
    ass_files: list[str] | None = None,
    font_dirs: list[str] | None = None,
    cuts_json: str | None = None,
    cuts_ms: list[int] | None = None,
    styles: str | None = None,
    max_vel_ratio: float = 2.0,
    compare_baseline: str | None = None,
    allowed_fields: list[str] | None = None,
    skip_overflow: bool = False,
    with_overflow: bool = False,
    style_prefix: str = "Dial",
    out_dir: str | None = None,
    strict: bool = False,
    before_path: str | None = None,
    after_path: str | None = None,
    style_fingerprint: bool = False,
    probe: bool = False,
    mode: str = "auto",
    output_profile: str = "candidate-file",
    paste_out: str | None = None,
    video_path: str | None = None,
    times_sec: list[float] | None = None,
    roi: str | list[int] | None = None,
    fps: float | None = None,
    pts_json: str | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    diff_thresh: float | None = None,
    flash_luma_jump: float | None = None,
    verify_render: bool = False,
    force: bool = False,
    compact: bool = True,
) -> str:
    bad = _require_action("ass_qc", action)
    if bad:
        return bad
    if action == "probe_env":
        argv = ["--probe"] if probe else []
        return _run_cli("studio_check.py", argv, compact=compact)
    if action == "qc":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for qc", field_path="$.ass_path")
        argv = ["qc", ass_path]
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if cuts_json:
            argv.extend(["--cuts-json", cuts_json])
        if cuts_ms:
            argv.extend(["--cuts-ms", *[str(x) for x in cuts_ms]])
        if styles:
            argv.extend(["--styles", styles])
        argv.extend(["--max-vel-ratio", str(max_vel_ratio)])
        if compare_baseline:
            argv.extend(["--compare-baseline", compare_baseline])
        if allowed_fields:
            argv.extend(["--allowed-fields", *allowed_fields])
        if skip_overflow:
            argv.append("--skip-overflow")
        if style_prefix:
            argv.extend(["--style-prefix", style_prefix])
        if out_dir:
            argv.extend(["--out-dir", out_dir])
        if strict:
            argv.append("--strict")
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    if action == "series_qc":
        if not ass_files:
            return _err_json("missing_arg", "ass_files is required for series_qc", field_path="$.ass_files")
        argv = ["series-qc", *ass_files]
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if styles:
            argv.extend(["--styles", styles])
        if out_dir:
            argv.extend(["--out-dir", out_dir])
        if with_overflow:
            argv.append("--with-overflow")
        if strict:
            argv.append("--fail-on-style-conflict")
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    if action == "span_detect":
        if not video_path or start_s is None or end_s is None:
            return _err_json("missing_arg", "video_path, start_s, and end_s are required for span_detect", field_path="$")
        argv = ["span-detect", "--video", video_path, "--start-s", str(start_s), "--end-s", str(end_s)]
        roi_s = _coerce_roi_str(roi)
        if roi_s:
            argv.extend(["--roi", roi_s])
        if diff_thresh is not None:
            argv.extend(["--diff-thresh", str(diff_thresh)])
        if flash_luma_jump is not None:
            argv.extend(["--flash-luma-jump", str(flash_luma_jump)])
        if fps is not None:
            argv.extend(["--fps", str(fps)])
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    if action == "lint_tags":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for lint_tags", field_path="$.ass_path")
        argv = ["lint-tags", ass_path, "--max-vel-ratio", str(max_vel_ratio)]
        if strict:
            argv.append("--strict")
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "timing_qc":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for timing_qc", field_path="$.ass_path")
        argv = ["timing-qc", ass_path]
        if styles:
            argv.extend(["--styles", styles])
        if cuts_json:
            argv.extend(["--bleed-scene-cuts", cuts_json])
        if cuts_ms:
            argv.extend(["--cuts-ms", *[str(x) for x in cuts_ms]])
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "font_audit":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for font_audit", field_path="$.ass_path")
        argv = ["font-audit", ass_path]
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "deliver_gate":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for deliver_gate", field_path="$.ass_path")
        argv = ["deliver-gate", ass_path, "--mode", mode, "--output-profile", output_profile]
        if paste_out:
            argv.extend(["--paste-out", paste_out])
        if compare_baseline:
            argv.extend(["--baseline", compare_baseline])
        if allowed_fields:
            argv.extend(["--allowed-fields", *allowed_fields])
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if video_path:
            argv.extend(["--video", video_path])
        if times_sec:
            argv.extend(["--times", *[str(t) for t in times_sec]])
        roi_s = _coerce_roi_str(roi)
        if roi_s:
            argv.extend(["--roi", roi_s])
        if fps is not None:
            argv.extend(["--fps", str(fps)])
        if pts_json:
            argv.extend(["--pts-json", pts_json])
        if verify_render:
            argv.append("--verify-render")
        if out_dir:
            argv.extend(["--out-dir", out_dir])
        if strict:
            argv.append("--strict")
        if force:
            argv.append("--force")
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    if action == "style_torture":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for style_torture", field_path="$.ass_path")
        argv = ["style-torture", ass_path]
        if verify_render:
            argv.append("--verify-render")
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if strict:
            argv.append("--strict")
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "fbf_audit":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for fbf_audit", field_path="$.ass_path")
        argv = ["fbf-audit", ass_path]
        if fps is not None:
            argv.extend(["--fps", str(fps)])
        if pts_json:
            argv.extend(["--pts-json", pts_json])
        if strict:
            argv.append("--strict")
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "kfx_inspect":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for kfx_inspect", field_path="$.ass_path")
        return _run_cli("kfx_inspect.py", [ass_path], compact=compact)
    # compare
    if not before_path or not after_path:
        return _err_json("missing_arg", "before_path and after_path are required for compare", field_path="$.before_path")
    argv = ["compare", before_path, after_path]
    if allowed_fields:
        argv.extend(["--allowed-fields", *allowed_fields])
    if style_fingerprint:
        argv.append("--style-fingerprint")
    return _run_cli("ass_tools.py", argv, compact=compact)


def dispatch_ass_edit(
    action: str,
    ass_path: str | None = None,
    plan_path: str | None = None,
    output_path: str | None = None,
    offset_frames: int | None = None,
    fps: float = 24000 / 1001,
    rounding: str = "floor",
    style: str | None = None,
    font_dirs: list[str] | None = None,
    out_dir: str | None = None,
    rename_prefix: str | None = None,
    shapes_json: str | None = None,
    family: str | None = None,
    upem: int = 1000,
    prune_invisible: bool = False,
    coalesce_gradients: bool = False,
    max_px_err: float = 0.25,
    verify_rgba: bool = False,
    report_path: str | None = None,
    nest_subgroups: bool = False,
    fold_style: str = "aegisub",
    lang: str = "vi",
    preserve_dialogue_actor: bool = True,
    group: str | None = None,
    title: str | None = None,
    lines: str | None = None,
    collapsed: bool = True,
    query: str | None = None,
    aid: int | str | None = None,
    eid: int | str | None = None,
    fid: int | str | None = None,
    strict: bool = False,
    extra_args: list[str] | None = None,
    force: bool = False,
    compact: bool = True,
) -> str:
    bad = _require_action("ass_edit", action)
    if bad:
        return bad
    if action == "inspect":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for inspect", field_path="$.ass_path")
        return _run_cli("ass_tools.py", ["inspect", ass_path], compact=compact)
    if action == "patch":
        if not ass_path or not plan_path or not output_path:
            return _err_json("missing_arg", "ass_path, plan_path, and output_path are required for patch", field_path="$")
        argv = ["patch", ass_path, plan_path, "--output", output_path]
        if force:
            argv.append("--force")
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "sync_fbf":
        if not ass_path or offset_frames is None or not output_path:
            return _err_json("missing_arg", "ass_path, offset_frames, and output_path are required for sync_fbf", field_path="$")
        argv = ["sync-fbf", ass_path, "--offset-frames", str(offset_frames), "--fps", str(fps), "--rounding", rounding, "--output", output_path]
        if style:
            argv.extend(["--style", style])
        if force:
            argv.append("--force")
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "font_subset":
        if not ass_path or not font_dirs or not out_dir:
            return _err_json("missing_arg", "ass_path, font_dirs, and out_dir are required for font_subset", field_path="$")
        argv = ["font-subset", ass_path, "--out-dir", out_dir]
        for fd in font_dirs:
            argv.extend(["--font-dir", fd])
        if rename_prefix:
            argv.extend(["--rename-prefix", rename_prefix])
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "ass2ttf":
        if not shapes_json or not family or not output_path:
            return _err_json("missing_arg", "shapes_json, family, and output_path are required for ass2ttf", field_path="$")
        argv = ["ass2ttf", "--shapes-json", shapes_json, "--family", family, "--output", output_path, "--upem", str(upem)]
        if force:
            argv.append("--force")
        return _run_cli("ass_tools.py", argv, compact=compact)
    if action == "organize":
        if not ass_path or not output_path:
            return _err_json("missing_arg", "ass_path and output_path are required for organize", field_path="$")
        argv = ["organize", ass_path, "--output", output_path, "--fold-style", fold_style, "--lang", lang]
        if nest_subgroups:
            argv.append("--nest-subgroups")
        argv.append("--preserve-dialogue-actor" if preserve_dialogue_actor else "--no-preserve-dialogue-actor")
        if force:
            argv.append("--force")
        return _run_cli("ass_organize.py", argv, compact=compact)
    if action == "organize_wrap":
        if not ass_path or not output_path or not group or not title or not lines:
            return _err_json("missing_arg", "ass_path, output_path, group, title, and lines (START:END) are required for organize_wrap", field_path="$")
        argv = ["wrap", ass_path, "--output", output_path, "--group", group, "--title", title, "--lines", lines, "--fold-style", fold_style]
        argv.append("--collapsed" if collapsed else "--expanded")
        if force:
            argv.append("--force")
        return _run_cli("ass_organize.py", argv, compact=compact)
    if action == "organize_lint":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for organize_lint", field_path="$.ass_path")
        argv = ["lint", ass_path]
        if strict:
            argv.append("--strict")
        return _run_cli("ass_organize.py", argv, compact=compact)
    if action == "inspect_folds":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for inspect_folds", field_path="$.ass_path")
        return _run_cli("ass_organize.py", ["inspect-folds", ass_path], compact=compact)
    if action == "strip_folds":
        if not ass_path or not output_path:
            return _err_json("missing_arg", "ass_path and output_path are required for strip_folds", field_path="$")
        argv = ["strip-folds", ass_path, "--output", output_path]
        if force:
            argv.append("--force")
        return _run_cli("ass_organize.py", argv, compact=compact)
    if action == "mux_preflight":
        if not ass_path:
            return _err_json("missing_arg", "ass_path is required for mux_preflight", field_path="$.ass_path")
        argv = ["mux-preflight", ass_path]
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("font_pack.py", argv, compact=compact)
    if action == "audio_timing":
        argv = list(extra_args or [])
        if not argv:
            return _err_json("missing_arg", "extra_args is required for audio_timing (e.g. ['waveform', 'ep.mkv', '--output', 'ep.waveform.json'])", field_path="$.extra_args")
        return _run_cli("audio_timing.py", argv, compact=compact)
    if action == "sub_align":
        argv = list(extra_args or [])
        if not argv:
            return _err_json("missing_arg", "extra_args is required for sub_align (e.g. ['--schema'])", field_path="$.extra_args")
        return _run_cli("alignment/sub_align.py", argv, compact=compact)
    if action == "ocr_worker":
        argv = list(extra_args or [])
        if not argv:
            return _err_json("missing_arg", "extra_args is required for ocr_worker (e.g. ['preflight', '--schema'])", field_path="$.extra_args")
        return _run_cli("ocr_worker.py", argv, compact=compact)
    # optimize
    if not ass_path or not output_path:
        return _err_json("missing_arg", "ass_path and output_path are required for optimize", field_path="$")
    argv = ["--input", ass_path, "--output", output_path, "--max-px-err", str(max_px_err)]
    if prune_invisible:
        argv.append("--prune-invisible")
    if coalesce_gradients:
        argv.append("--coalesce-gradients")
    if verify_rgba:
        argv.append("--verify-rgba")
    for fd in font_dirs or []:
        argv.extend(["--font-dir", fd])
    if report_path:
        argv.extend(["--report", report_path])
    if force:
        argv.append("--force")
    return _run_cli("ass_optimize.py", argv, compact=compact)


def _coerce_str_tokens(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [t.strip() for t in val.replace(";", ",").split(",") if t.strip() != ""]
    if isinstance(val, (int, float)):
        return [str(val)]
    out: list[str] = []
    for item in val:
        for t in str(item).split(","):
            t = t.strip()
            if t != "":
                out.append(t)
    return out


def _coerce_roi_str(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        return ",".join(str(v) for v in val)
    return str(val)


def dispatch_ass_visual(
    action: str,
    ass_path: str | None = None,
    video_path: str | None = None,
    frames: list[int] | str | None = None,
    out_dir: str | None = None,
    before_png: str | None = None,
    after_png: str | None = None,
    overlay_png: str | None = None,
    background_png: str | None = None,
    font_dirs: list[str] | None = None,
    size: str | None = None,
    tonemap: str = "auto",
    ruler_grid: int | None = 100,
    som_marks: str | None = None,
    roi: str | list[int] | None = None,
    ring_px: int = 6,
    strict_3d_headers: bool = False,
    boundaries_ms: list[int] | str | None = None,
    window_ms: int = 15,
    max_mae: float = 0.5,
    blurs: list[float] | str | None = None,
    playres: str = "1920x1080",
    play_res: str | None = None,
    target_sigma: float | None = None,
    out_video: str | None = None,
    matrix: str = "auto",
    image_path: str | None = None,
    output_path: str | None = None,
    points: str | None = None,
    zoom: int | None = None,
    grid_step: int = 0,
    patch_radius: int = 2,
    audit_frames: list[int] | str | None = None,
    crop_out: str | None = None,
    times_sec: list[float] | None = None,
    expected_color: str | None = None,
    target_box: str | list[int] | None = None,
    diagnose: bool = False,
    pad_px: int | None = None,
    out_mask: str | None = None,
    mode: str | None = None,
    cleanplate_path: str | None = None,
    colors: int | None = None,
    seam_bord: float | None = None,
    start: str | None = None,
    end: str | None = None,
    style: str | None = None,
    layer: int | None = None,
    export_cleanplate_crop: str | None = None,
    seed: str | list[float] | None = None,
    side: str | None = None,
    recess_px: float | None = None,
    max_vertices: int | None = None,
    fit_box: str | list[int] | None = None,
    fit_text: str | None = None,
    fit_font: str | None = None,
    fit_style: str | None = None,
    fit_an: int | None = None,
    fit_fsp: str | float | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    text: str | None = None,
    font_name: str | None = None,
    with_ruler: bool = False,
    extra_args: list[str] | None = None,
    force: bool = False,
    compact: bool = True,
) -> str:
    bad = _require_action("ass_visual", action)
    if bad:
        return bad
    roi_str = _coerce_roi_str(roi)
    eff_play_res = play_res or playres
    if action == "visual_qa":
        frame_tokens = _coerce_str_tokens(frames)
        if not ass_path or not video_path or not frame_tokens or not out_dir:
            return _err_json("missing_arg", "ass_path, video_path, frames, and out_dir are required for visual_qa", field_path="$")
        argv = ["visual-qa", ass_path, "--video", video_path, "--frames", *[str(int(f)) for f in frame_tokens], "--out-dir", out_dir, "--tonemap", tonemap, "--ring-px", str(ring_px)]
        if size:
            argv.extend(["--size", size])
        if ruler_grid is not None:
            argv.extend(["--ruler-grid", str(ruler_grid)])
        if som_marks:
            argv.extend(["--som-marks", som_marks])
        if roi_str:
            argv.extend(["--roi", roi_str])
        if strict_3d_headers:
            argv.append("--strict-3d-headers")
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if force:
            argv.append("--force")
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    if action == "compare":
        if not before_png or not after_png or not out_dir:
            return _err_json("missing_arg", "before_png, after_png, and out_dir are required for compare", field_path="$")
        argv = ["compare", before_png, after_png, "--output", out_dir]
        if roi_str:
            argv.extend(["--roi", roi_str])
        else:
            argv.append("--auto-roi")
        if ruler_grid is not None:
            argv.extend(["--ruler-grid", str(ruler_grid)])
        if som_marks:
            argv.extend(["--som-marks", som_marks])
        if force:
            argv.append("--force")
        return _run_cli("visual_evidence.py", argv, compact=compact)
    if action == "readability":
        if not overlay_png or not background_png:
            return _err_json("missing_arg", "overlay_png and background_png are required for readability", field_path="$")
        argv = ["readability-check", overlay_png, background_png, "--ring-px", str(ring_px)]
        if roi_str:
            argv.extend(["--roi", roi_str])
        return _run_cli("visual_evidence.py", argv, compact=compact)
    if action == "seam_check":
        b_tokens = _coerce_str_tokens(boundaries_ms)
        if not ass_path or not b_tokens:
            return _err_json("missing_arg", "ass_path and boundaries_ms are required for seam_check", field_path="$")
        argv = ["seam-check", ass_path, "--boundaries-ms", *[str(int(b)) for b in b_tokens], "--window-ms", str(window_ms), "--size", size or "1920x1080", "--max-mae", str(max_mae)]
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if roi_str:
            argv.extend(["--roi", roi_str])
        if force:
            argv.append("--force")
        return _run_cli("visual_evidence.py", argv, compact=compact)
    if action == "blur_calib":
        blur_tokens = _coerce_str_tokens(blurs)
        if not blur_tokens:
            return _err_json("missing_arg", "blurs is required for blur_calib", field_path="$.blurs")
        argv = ["blur-calib", "--blurs", *[str(float(b)) for b in blur_tokens], "--play-res", eff_play_res, "--size", size or eff_play_res]
        if target_sigma is not None:
            argv.extend(["--target-sigma", str(target_sigma)])
        if force:
            argv.append("--force")
        return _run_cli("visual_evidence.py", argv, compact=compact)
    if action == "blur_match":
        argv = list(extra_args or [])
        if video_path and "--video" not in argv:
            argv.extend(["--video", video_path])
        if output_path and "--output" not in argv:
            argv.extend(["--output", output_path])
        if not argv:
            return _err_json("missing_arg", "extra_args is required for blur_match (e.g. ['--frames-dir', 'frames/', '--point', '640,360'])", field_path="$.extra_args")
        return _run_cli("blur_match.py", argv, compact=compact)
    if action == "ruler_crop":
        if not image_path or not output_path:
            return _err_json("missing_arg", "image_path and output_path are required for ruler_crop", field_path="$")
        argv = ["ruler-crop", image_path, "--output", output_path, "--patch-radius", str(patch_radius)]
        if roi_str:
            argv.extend(["--roi", roi_str])
        if zoom is not None:
            argv.extend(["--zoom", str(zoom)])
        if grid_step:
            argv.extend(["--grid-step", str(grid_step)])
        if points:
            argv.extend(["--points", points])
        if force:
            argv.append("--force")
        return _run_cli("visual_evidence.py", argv, compact=compact)
    if action == "sign_prepare":
        if not video_path or not out_dir:
            return _err_json("missing_arg", "video_path and out_dir are required for sign_prepare", field_path="$")
        argv = ["sign-prepare", "--video", video_path, "--out-dir", out_dir, "--tonemap", tonemap]
        if start_s is not None:
            argv.extend(["--start-s", str(start_s)])
        if end_s is not None:
            argv.extend(["--end-s", str(end_s)])
        f_tokens = _coerce_str_tokens(frames)
        if f_tokens:
            argv.extend(["--frames", *[str(int(f)) for f in f_tokens]])
        if roi_str:
            argv.extend(["--roi", roi_str])
        if text:
            argv.extend(["--text", text])
        if font_name:
            argv.extend(["--font", font_name])
        if style:
            argv.extend(["--style", style])
        if mode:
            argv.extend(["--mode", mode])
        if play_res:
            argv.extend(["--play-res", play_res])
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        if output_path:
            argv.extend(["--output", output_path])
        if colors is not None:
            argv.extend(["--colors", str(colors)])
        if seam_bord is not None:
            argv.extend(["--seam-bord", str(seam_bord)])
        if pad_px is not None:
            argv.extend(["--pad-px", str(pad_px)])
        if zoom is not None:
            argv.extend(["--zoom", str(zoom)])
        if force:
            argv.append("--force")
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    if action == "cover_probe":
        if not image_path:
            return _err_json("missing_arg", "image_path is required for cover_probe", field_path="$.image_path")
        argv = ["probe", image_path]
        if roi_str:
            argv.extend(["--roi", roi_str])
        if play_res:
            argv.extend(["--play-res", play_res])
        if pad_px is not None:
            argv.extend(["--pad-px", str(pad_px)])
        if out_mask:
            argv.extend(["--out-mask", out_mask])
        if force:
            argv.append("--force")
        return _run_cli("sign_cover.py", argv, compact=compact)
    if action == "cover_reconstruct":
        if not image_path:
            return _err_json("missing_arg", "image_path is required for cover_reconstruct", field_path="$.image_path")
        argv = ["reconstruct", image_path]
        if roi_str:
            argv.extend(["--roi", roi_str])
        if mode:
            argv.extend(["--mode", mode])
        if cleanplate_path:
            argv.extend(["--cleanplate", cleanplate_path])
        if colors is not None:
            argv.extend(["--colors", str(colors)])
        if seam_bord is not None:
            argv.extend(["--seam-bord", str(seam_bord)])
        if play_res:
            argv.extend(["--play-res", play_res])
        if start:
            argv.extend(["--start", start])
        if end:
            argv.extend(["--end", end])
        if style:
            argv.extend(["--style", style])
        if layer is not None:
            argv.extend(["--layer", str(layer)])
        if pad_px is not None:
            argv.extend(["--pad-px", str(pad_px)])
        if export_cleanplate_crop:
            argv.extend(["--export-cleanplate-crop", export_cleanplate_crop])
        if output_path:
            argv.extend(["--output", output_path])
        if force:
            argv.append("--force")
        return _run_cli("sign_cover.py", argv, compact=compact)
    if action == "snap_mask":
        if not image_path:
            return _err_json("missing_arg", "image_path is required for snap_mask", field_path="$.image_path")
        argv = ["snap-mask", image_path]
        if roi_str:
            argv.extend(["--roi", roi_str])
        seed_str = _coerce_roi_str(seed)
        if seed_str:
            argv.extend(["--seed", seed_str])
        if side:
            argv.extend(["--side", side])
        if mode:
            argv.extend(["--mode", mode])
        if recess_px is not None:
            argv.extend(["--recess-px", str(recess_px)])
        if max_vertices is not None:
            argv.extend(["--max-vertices", str(max_vertices)])
        if play_res:
            argv.extend(["--play-res", play_res])
        return _run_cli("sign_cover.py", argv, compact=compact)
    if action == "fit_box":
        box_str = _coerce_roi_str(fit_box)
        if not box_str or not fit_text:
            return _err_json("missing_arg", "fit_box and fit_text are required for fit_box", field_path="$")
        argv = ["--fit-box", box_str, "--fit-text", fit_text]
        if fit_font:
            argv.extend(["--fit-font", fit_font])
        if fit_style:
            argv.extend(["--fit-style", fit_style])
        if fit_an is not None:
            argv.extend(["--fit-an", str(fit_an)])
        if fit_fsp is not None:
            argv.extend(["--fit-fsp", str(fit_fsp)])
        if play_res:
            argv.extend(["--play-res", play_res])
        for fd in font_dirs or []:
            argv.extend(["--font-dir", fd])
        return _run_cli("libass_render.py", argv, compact=compact)
    if action == "mpv_probe":
        if not ass_path or not video_path:
            return _err_json("missing_arg", "ass_path and video_path are required for mpv_probe", field_path="$")
        argv = ["mpv-probe", ass_path, "--video", video_path]
        if times_sec:
            argv.extend(["--times", *[str(t) for t in times_sec]])
        if roi_str:
            argv.extend(["--roi", roi_str])
        tb_str = _coerce_roi_str(target_box)
        if tb_str:
            argv.extend(["--target-box", tb_str])
        if diagnose:
            argv.append("--diagnose")
        if out_dir:
            argv.extend(["--out-dir", out_dir])
        if font_dirs:
            argv.extend(["--font-dir", font_dirs[0]])
        if expected_color:
            argv.extend(["--expected-color", expected_color])
        if force:
            argv.append("--force")
        return _run_cli("visual_evidence.py", argv, compact=compact)
    if action == "sign_probe":
        frame_tokens = _coerce_str_tokens(frames)
        if not video_path or not frame_tokens or not out_dir:
            return _err_json("missing_arg", "video_path, frames, and out_dir are required for sign_probe", field_path="$")
        argv = ["sign-probe", "--video", video_path, "--frames", *[str(int(f)) for f in frame_tokens], "--out-dir", out_dir, "--tonemap", tonemap]
        if roi_str:
            argv.extend(["--roi", roi_str])
        if zoom is not None:
            argv.extend(["--zoom", str(zoom)])
        if grid_step:
            argv.extend(["--grid-step", str(grid_step)])
        if points:
            argv.extend(["--points", points])
        if with_ruler:
            argv.append("--with-ruler")
        if ass_path:
            argv.extend(["--ass", ass_path])
        if force:
            argv.append("--force")
        return _run_cli("studio_pipeline.py", argv, compact=compact)
    # preview_burn
    if not ass_path or not video_path or (not out_video and not crop_out):
        return _err_json("missing_arg", "ass_path, video_path, and out_video (or crop_out) are required for preview_burn", field_path="$")
    argv = ["preview-burn", ass_path, "--video", video_path, "--matrix", matrix, "--tonemap", tonemap]
    if out_video:
        argv.extend(["--out", out_video])
    if font_dirs:
        argv.extend(["--font-dir", font_dirs[0]])
    audit_tokens = _coerce_str_tokens(audit_frames)
    if audit_tokens:
        argv.extend(["--audit-frames", ",".join(str(int(f)) for f in audit_tokens)])
    if crop_out:
        argv.extend(["--crop-out", crop_out])
    if roi_str:
        argv.extend(["--roi", roi_str])
    if zoom is not None:
        argv.extend(["--zoom", str(zoom)])
    if grid_step:
        argv.extend(["--grid-step", str(grid_step)])
    tb_str = _coerce_roi_str(target_box)
    if tb_str:
        argv.extend(["--target-box", tb_str])
    if diagnose:
        argv.append("--diagnose")
    if force:
        argv.append("--force")
    return _run_cli("visual_evidence.py", argv, compact=compact)


def dispatch_ass_motion(
    action: str,
    spec_json: str | None = None,
    manifest_path: str | None = None,
    input_json: str | None = None,
    frames_dir: str | None = None,
    roi: str | None = None,
    track_path: str | None = None,
    bg_color: list[float] | None = None,
    ass_offset_ms: int = 0,
    quad: list[float] | None = None,
    ref_size: list[float] | None = None,
    org: list[float] | None = None,
    camera_dist: float = 312.5,
    drawing: str | None = None,
    grid_json: str | None = None,
    subcmd: str | None = None,
    extra_args: list[str] | None = None,
    output_path: str | None = None,
    output_ass: str | None = None,
    output_report: str | None = None,
    force: bool = False,
    compact: bool = True,
) -> str:
    bad = _require_action("ass_motion", action)
    if bad:
        return bad
    if action == "probe":
        if not manifest_path or not output_path:
            return _err_json("missing_arg", "manifest_path and output_path are required for probe", field_path="$")
        argv = ["probe", manifest_path, "--output", output_path, "--ass-offset-ms", str(ass_offset_ms)]
        if roi:
            parts = [p.strip() for p in roi.replace(",", " ").split() if p.strip()]
            if len(parts) == 4:
                argv.extend(["--roi", *parts])
        if track_path:
            argv.extend(["--track", track_path])
        if bg_color and len(bg_color) == 3:
            argv.extend(["--bg-color", *[str(c) for c in bg_color]])
        if force:
            argv.append("--force")
        return _run_cli("motion_studio.py", argv, compact=compact)
    if action == "fit_curve":
        if not input_json or not output_path:
            return _err_json("missing_arg", "input_json and output_path are required for fit_curve", field_path="$")
        argv = ["fit-curve", input_json, "--output", output_path]
        if force:
            argv.append("--force")
        return _run_cli("motion_studio.py", argv, compact=compact)
    if action == "compile":
        if not spec_json or not output_report:
            return _err_json("missing_arg", "spec_json and output_report are required for compile", field_path="$")
        argv = ["compile", spec_json, "--output-report", output_report]
        if output_ass:
            argv.extend(["--output-ass", output_ass])
        if force:
            argv.append("--force")
        return _run_cli("motion_studio.py", argv, compact=compact)
    if action == "quad3d":
        if not quad or len(quad) != 8:
            return _err_json("missing_arg", "quad (8 floats TLX..BLY) is required for quad3d", field_path="$.quad")
        argv = ["quad-to-ass3d", "--quad", *[str(v) for v in quad], "--camera-dist", str(camera_dist)]
        if ref_size and len(ref_size) == 2:
            argv.extend(["--ref-size", str(ref_size[0]), str(ref_size[1])])
        if org and len(org) == 2:
            argv.extend(["--org", str(org[0]), str(org[1])])
        if output_path:
            argv.extend(["--output", output_path])
        return _run_cli("motion_studio.py", argv, compact=compact)
    if action == "track":
        if not frames_dir or not roi:
            return _err_json("missing_arg", "frames_dir and roi are required for track", field_path="$")
        cli_args = ["--frames-dir", frames_dir, "--roi", roi]
        if output_path:
            cli_args.extend(["--out", output_path])
        if force:
            cli_args.append("--force")
        if extra_args:
            cli_args.extend(extra_args)
        return _run_cli("motion_track.py", cli_args, compact=compact)
    if action == "shape_ops":
        if not subcmd:
            return _err_json("missing_arg", "subcmd (e.g. offset, boolean, mask-to-ass) is required for shape_ops", field_path="$.subcmd")
        cli_args = [subcmd, *(extra_args or [])]
        return _run_cli("shape_ops.py", cli_args, compact=compact, inject_compact_flag=False)
    if action == "envelope_warp":
        if not drawing or not grid_json:
            return _err_json("missing_arg", "drawing and grid_json are required for envelope_warp", field_path="$")
        argv = ["envelope-warp", "--drawing", drawing, "--grid-json", grid_json]
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("motion_studio.py", argv, compact=compact)
    if action == "surface_warp":
        allowed_sub = ("diagnose", "mesh-track", "auto-ribbon", "project", "adhere", "shade-fbf")
        if not subcmd or subcmd not in allowed_sub:
            return _err_json("missing_arg", f"subcmd ({', '.join(allowed_sub)}) is required for surface_warp", field_path="$.subcmd")
        argv = [subcmd]
        if spec_json and subcmd not in ("diagnose", "mesh-track", "auto-ribbon"):
            argv.append(spec_json)
        if output_ass and subcmd not in ("diagnose", "mesh-track", "auto-ribbon"):
            argv.extend(["--output-ass", output_ass])
        if output_path:
            argv.extend(["--output", output_path])
        if force:
            argv.append("--force")
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("surface_warp.py", argv, compact=compact)
    if action == "object_clip":
        allowed_sub = ("probe", "discover", "segment", "apply", "qa", "safe-zones")
        if not subcmd or subcmd not in allowed_sub:
            return _err_json("missing_arg", f"subcmd ({', '.join(allowed_sub)}) is required for object_clip", field_path="$.subcmd")
        argv = [subcmd]
        if output_path and subcmd in ("segment", "apply", "safe-zones"):
            argv.extend(["--output", output_path])
        if force and subcmd in ("discover", "segment", "apply", "qa"):
            argv.append("--force")
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("object_clip.py", argv, compact=compact)
    if action == "craft_recipe":
        argv = ["recipe", subcmd or "list"]
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("craft_bridge.py", argv, compact=compact)
    if action == "craft_bridge":
        allowed_sub = (
            "check", "svg-to-ass", "mask-to-ass", "extract-keyframes",
            "extract-masks", "extract-cornerpin", "extract-audio-kfx",
            "font-assist", "recipe", "keyframes-to-ass", "render-compare",
        )
        if not subcmd or subcmd not in allowed_sub:
            return _err_json("missing_arg", f"subcmd ({', '.join(allowed_sub)}) is required for craft_bridge", field_path="$.subcmd")
        argv = [subcmd]
        if output_path and subcmd in ("extract-keyframes", "render-compare"):
            argv.extend(["--output", output_path])
        elif output_path and subcmd in ("svg-to-ass", "mask-to-ass", "extract-masks", "extract-cornerpin", "extract-audio-kfx"):
            argv.extend(["--out", output_path])
        elif output_path and subcmd == "font-assist":
            argv.extend(["--out-font", output_path])
        if force and subcmd in ("svg-to-ass", "mask-to-ass", "extract-masks", "extract-cornerpin", "extract-audio-kfx"):
            argv.append("--force")
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("craft_bridge.py", argv, compact=compact)
    if action == "sdf_matcap":
        allowed_sub = ("render", "sample-floor", "floor-clamp")
        if not subcmd or subcmd not in allowed_sub:
            return _err_json("missing_arg", f"subcmd ({', '.join(allowed_sub)}) is required for sdf_matcap", field_path="$.subcmd")
        argv = [subcmd]
        if output_path and subcmd in ("render", "floor-clamp"):
            argv.extend(["--out", output_path])
        if force and subcmd in ("render", "floor-clamp"):
            argv.append("--force")
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("sdf_matcap.py", argv, compact=compact)
    # tps_warp | per_char_warp | fold_shading
    cli_subcmd = {"tps_warp": "tps-warp", "per_char_warp": "per-char-warp", "fold_shading": "fold-shading"}[action]
    if not spec_json:
        return _err_json("missing_arg", f"spec_json is required for {action}", field_path="$.spec_json")
    argv = [cli_subcmd, spec_json]
    if output_ass:
        argv.extend(["--output-ass", output_ass])
    if output_path:
        argv.extend(["--output", output_path])
    if force:
        argv.append("--force")
    if extra_args:
        argv.extend(extra_args)
    return _run_cli("motion_studio.py", argv, compact=compact)


def dispatch_ass_font(
    action: str,
    font_path: str | None = None,
    ass_path: str | None = None,
    query: str | None = None,
    image_path: str | None = None,
    text: str | None = None,
    style: str | None = None,
    scope: str = "sign",
    profile: str = "auto",
    recipe_path: str | None = None,
    set_overrides: str | None = None,
    out_dir: str | None = None,
    out_font: str | None = None,
    out_sheet: str | None = None,
    out_bord4: str | None = None,
    orig_font: str | None = None,
    patched_font: str | None = None,
    remote: bool = False,
    verify_libass: bool = False,
    attrs_json: str | None = None,
    preset: str | None = None,
    canonical_only: bool = False,
    min_vi_craft: float | None = None,
    script: str | None = None,
    scripts: str | list[str] | None = None,
    crop: str | list[int] | None = None,
    rotate: float | None = None,
    color: str | None = None,
    color_range: float | None = None,
    threshold: int | None = None,
    invert: bool = False,
    mode: str | None = None,
    vi_only: bool = False,
    anime_role: str | None = None,
    extra_args: list[str] | None = None,
    compact: bool = True,
) -> str:
    bad = _require_action("ass_font", action)
    if bad:
        return bad
    if action == "inspect":
        if not font_path:
            return _err_json("missing_arg", "font_path (or family) is required for inspect", field_path="$.font_path")
        return _run_cli("font_db.py", ["inspect", font_path], compact=compact, inject_compact_flag=False)
    if action == "search":
        argv = ["search"]
        if query:
            argv.extend(["--vibe", query])
        if text:
            argv.extend(["--text", text])
        if style:
            argv.extend(["--style", style])
        if anime_role:
            argv.extend(["--anime-role", anime_role])
        if canonical_only:
            argv.append("--canonical-only")
        if min_vi_craft is not None:
            argv.extend(["--min-vi-craft", str(min_vi_craft)])
        if verify_libass:
            argv.append("--verify-libass")
        return _run_cli("font_db.py", argv, compact=compact, inject_compact_flag=False)
    if action == "match_font":
        if not font_path:
            return _err_json("missing_arg", "font_path is required for match_font", field_path="$.font_path")
        argv = ["match-font", font_path]
        if text:
            argv.extend(["--text", text])
        if canonical_only:
            argv.append("--canonical-only")
        if min_vi_craft is not None:
            argv.extend(["--min-vi-craft", str(min_vi_craft)])
        if remote:
            argv.append("--remote")
        if out_sheet:
            argv.extend(["--contact-sheet", out_sheet])
        if verify_libass:
            argv.append("--verify-libass")
        return _run_cli("font_db.py", argv, compact=compact, inject_compact_flag=False)
    if action == "match_image":
        if not image_path:
            return _err_json("missing_arg", "image_path is required for match_image", field_path="$.image_path")
        argv = ["match-image", image_path]
        crop_str = _coerce_roi_str(crop)
        if crop_str:
            argv.extend(["--crop", crop_str])
        if rotate is not None:
            argv.extend(["--rotate", str(rotate)])
        if color:
            argv.extend(["--color", color])
        if color_range is not None:
            argv.extend(["--color-range", str(color_range)])
        if threshold is not None:
            argv.extend(["--threshold", str(threshold)])
        if invert:
            argv.append("--invert")
        if mode:
            argv.extend(["--mode", mode])
        if text:
            argv.extend(["--text", text])
        if script:
            argv.extend(["--script", script])
        if canonical_only:
            argv.append("--canonical-only")
        if min_vi_craft is not None:
            argv.extend(["--min-vi-craft", str(min_vi_craft)])
        if remote:
            argv.append("--remote")
        if out_sheet:
            argv.extend(["--contact-sheet", out_sheet])
        if verify_libass:
            argv.append("--verify-libass")
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("font_db.py", argv, compact=compact, inject_compact_flag=False)
    if action == "embed_fontrec":
        argv = ["embed-fontrec"]
        if scripts is not None:
            scripts_str = (
                ",".join(str(s).strip() for s in scripts if str(s).strip())
                if isinstance(scripts, (list, tuple))
                else str(scripts).strip()
            )
            if scripts_str:
                argv.extend(["--scripts", scripts_str])
        if vi_only:
            argv.append("--vi-only")
        if extra_args:
            argv.extend(extra_args)
        return _run_cli("font_db.py", argv, compact=compact, inject_compact_flag=False)
    if action == "match_glyphs":
        glyph_args = list(extra_args or [])
        if not glyph_args:
            return _err_json("missing_arg", "extra_args with --glyph CHAR=PATH is required for match_glyphs", field_path="$.extra_args")
        argv = ["match-glyphs", *glyph_args]
        if text:
            argv.extend(["--text", text])
        if canonical_only:
            argv.append("--canonical-only")
        if min_vi_craft is not None:
            argv.extend(["--min-vi-craft", str(min_vi_craft)])
        if out_sheet:
            argv.extend(["--contact-sheet", out_sheet])
        if verify_libass:
            argv.append("--verify-libass")
        return _run_cli("font_db.py", argv, compact=compact, inject_compact_flag=False)
    if action == "match_attrs":
        if not attrs_json and not preset:
            return _err_json("missing_arg", "attrs_json or preset is required for match_attrs", field_path="$")
        argv = ["match-attrs"]
        if attrs_json:
            argv.extend(["--attrs", attrs_json])
        if preset:
            argv.extend(["--preset", preset])
        if text:
            argv.extend(["--text", text])
        if canonical_only:
            argv.append("--canonical-only")
        if min_vi_craft is not None:
            argv.extend(["--min-vi-craft", str(min_vi_craft)])
        if out_sheet:
            argv.extend(["--contact-sheet", out_sheet])
        if verify_libass:
            argv.append("--verify-libass")
        return _run_cli("font_db.py", argv, compact=compact, inject_compact_flag=False)
    if action == "vi_patch":
        if not font_path:
            return _err_json("missing_arg", "font_path is required for vi_patch", field_path="$.font_path")
        argv = ["patch", font_path, "--scope", scope, "--profile", profile]
        if ass_path:
            argv.extend(["--ass", ass_path])
        if style:
            argv.extend(["--style", style])
        if text:
            argv.extend(["--text", text])
        if out_dir:
            argv.extend(["--out-dir", out_dir])
        if out_font:
            argv.extend(["--out-font", out_font])
        if recipe_path:
            argv.extend(["--save-recipe", recipe_path])
        return _run_cli("font_vi_patch.py", argv, compact=compact, inject_compact_flag=False)
    if action == "verify":
        if not orig_font or not patched_font:
            return _err_json("missing_arg", "orig_font and patched_font are required for verify", field_path="$")
        argv = ["verify", orig_font, patched_font]
        if text:
            argv.extend(["--text", text])
        if out_sheet:
            argv.extend(["--out-sheet", out_sheet])
        if out_bord4:
            argv.extend(["--out-bord4", out_bord4])
        return _run_cli("font_vi_patch.py", argv, compact=compact, inject_compact_flag=False)
    # tweak
    if not recipe_path:
        return _err_json("missing_arg", "recipe_path is required for tweak", field_path="$.recipe_path")
    argv = ["tweak", recipe_path, "--rebuild"]
    if set_overrides:
        argv.extend(["--set", set_overrides])
    if out_font:
        argv.extend(["--out-font", out_font])
    if text:
        argv.extend(["--text", text])
    if out_sheet:
        argv.extend(["--verify-sheet", out_sheet])
    if out_bord4:
        argv.extend(["--verify-bord4", out_bord4])
    return _run_cli("font_vi_patch.py", argv, compact=compact, inject_compact_flag=False)


def dispatch_ass_colab(
    action: str,
    session: str = "ass-gpu",
    gpu: str = "T4",
    mode: str = "ephemeral",
    worker_args: list[str] | None = None,
    drive_cache: str | None = None,
    dry_run: bool = False,
    compact: bool = True,
) -> str:
    bad = _require_action("ass_colab", action)
    if bad:
        return bad
    resolved_cache = drive_cache or os.environ.get("ASS_STUDIO_COLAB_CACHE", "/content/drive/MyDrive/ass_studio_cache/models")
    if action == "status":
        return _run_cli("colab_bridge.py", ["status"], compact=compact)
    if action == "start_gpu":
        argv = ["start", "--session", session, "--gpu", gpu, "--drive-cache", resolved_cache]
        if dry_run:
            argv.append("--dry-run")
        return _run_cli("colab_bridge.py", argv, compact=compact)
    if action == "stop":
        argv = ["stop", "--session", session]
        if dry_run:
            argv.append("--dry-run")
        return _run_cli("colab_bridge.py", argv, compact=compact)
    worker_map = {
        "run_audio": "audio",
        "run_mesh_track": "mesh-track",
        "run_roto": "roto",
        "run_cleanplate": "cleanplate",
        "run_depth_surface": "depth-surface",
        "run_ocr_sr": "ocr-sr",
        "run_sign_scan": "sign-scan",
        "run_curved_text": "curved-text",
        "run_param_opt": "param-opt",
        "run_embed": "embed",
        "run_font_vlm": "font-vlm",
        "run_vector": "vector",
    }
    worker = worker_map[action]
    argv = ["run", worker, "--mode", mode, "--gpu", gpu, "--session", session, "--drive-cache", resolved_cache]
    if dry_run:
        argv.append("--dry-run")
    if worker_args:
        argv.append("--")
        argv.extend(worker_args)
    return _run_cli("colab_bridge.py", argv, compact=compact)


def create_mcp_server():
    """Instantiate MCPServer (mcp 2.x) or FastMCP (mcp 1.x) exposing the 6 ASS Studio mega-tools."""
    try:
        from mcp.server.mcpserver import MCPServer as _ServerCls
    except ImportError:
        from mcp.server.fastmcp import FastMCP as _ServerCls

    mcp2 = _ServerCls("ass-studio")
    dispatch_map = (
        ("ass_qc", dispatch_ass_qc),
        ("ass_edit", dispatch_ass_edit),
        ("ass_visual", dispatch_ass_visual),
        ("ass_motion", dispatch_ass_motion),
        ("ass_font", dispatch_ass_font),
        ("ass_colab", dispatch_ass_colab),
    )
    for tool_name, handler in dispatch_map:
        mcp2.tool(name=tool_name, description=TOOL_CATALOG[tool_name]["description"])(handler)
    return mcp2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-tools", action="store_true", help="Print the 6 domain mega-tools and actions as JSON and exit 0")
    if hasattr(agent_io, "add_schema_arg"):
        agent_io.add_schema_arg(parser)
    else:
        parser.add_argument("--schema", action="store_true", default=False)
    agent_io.add_compact_arg(parser)
    args = parser.parse_args(argv)

    if getattr(args, "schema", False):
        agent_io.emit_json(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "ass_studio_mcp.py",
                "required_args": [],
                "optional_flags": ["--list-tools", "--schema", "--compact"],
                "tools": sorted(TOOL_CATALOG.keys()),
                "actions_by_tool": {k: v["actions"] for k, v in TOOL_CATALOG.items()},
                "minimal_example": "python3 scripts/ass_studio_mcp.py --list-tools --compact",
            },
            compact=args.compact,
            max_items=50,
        )
        return 0

    if args.list_tools:
        agent_io.emit_json(
            {"schema": "ass-studio.mcp-catalog.v1", "tools": TOOL_CATALOG},
            compact=args.compact,
            max_items=50,
        )
        return 0

    try:
        server = create_mcp_server()
    except ImportError as exc:
        return agent_io.emit_error(
            "mcp_package_missing",
            f"mcp FastMCP package is unavailable in this Python environment: {exc}",
            hint="Start server via: uv run --with mcp python3 scripts/ass_studio_mcp.py",
        )
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
