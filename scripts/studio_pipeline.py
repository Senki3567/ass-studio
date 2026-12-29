#!/usr/bin/env python3
"""One-shot composite pipeline runner for ass-studio (token-saving agent automation).

Combines multi-step QC, Visual QA, and Series QC loops into a single invocation:
  - qc:        lint-tags + timing-qc + font-audit + optional layout-overflow + optional compare
  - visual-qa: video_frames (cache-aware) + libass_render + visual_evidence sheet (+ readability-check)
  - series-qc: series-audit + per-episode qc summary

Follows UNKNOWN != PASS and verifier != author: never mutates master ASS files.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _common
agent_io = _common.load_agent_io()
import re
import ass_tools


_3D_TAG_RE = re.compile(r"\\(?:frx|fry|org)\b")

_PIPELINE_SCHEMAS: dict[str, dict[str, Any]] = {
    "qc": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py qc",
        "description": "One-shot technical QC gate (lint-tags + timing-qc + font-audit + layout-overflow + optional compare).",
        "required_args": ["ass"],
        "optional_flags": ["--font-dir", "--cuts-json", "--cuts-ms", "--styles", "--compare-baseline", "--allowed-fields", "--skip-overflow", "--out-dir", "--strict", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py qc ep.ass --font-dir Fonts/ --out-dir qc_out/ --compact",
    },
    "visual-qa": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py visual-qa",
        "description": "One-shot frame extraction + libass RGBA render + sheet/scaffold + 3D LayoutRes guard + readability check.",
        "required_args": ["ass", "--video", "--frames", "--out-dir"],
        "optional_flags": ["--font-dir", "--size", "--tonemap", "--ruler-grid", "--som-marks", "--roi", "--ring-px", "--strict-3d-headers", "--force", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py visual-qa ep.ass --video v.mkv --frames 0 24 --out-dir vqa/ --compact",
    },
    "series-qc": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py series-qc",
        "description": "Multi-episode consistency audit + per-episode technical QC.",
        "required_args": ["ass_files"],
        "optional_flags": ["--font-dir", "--styles", "--out-dir", "--with-overflow", "--fail-on-style-conflict", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py series-qc ep01.ass ep02.ass --out-dir series_qc/ --compact",
    },
    "organize": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py organize",
        "description": "Thin wrapper delegating to ass_organize.py for canonical Actor taxonomy and Aegisub _aegi_folddata grouping.",
        "required_args": ["ass", "--output"],
        "optional_flags": ["--nest-subgroups", "--fold-style", "--lang", "--preserve-dialogue-actor", "--no-preserve-dialogue-actor", "--protect-groups", "--encoding", "--lint", "--force", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py organize ep.ass --output ep.organized.ass --nest-subgroups --lint --compact",
    },
    "deliver-gate": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py deliver-gate",
        "description": "Unified pre-delivery gate combining QC (or --reuse-qc when SHA-256 matches), FBF/fold audit, hostile-style independence check, optional mpv-probe color check, and output-profile export.",
        "required_args": ["ass"],
        "optional_flags": ["--mode", "--output-profile", "--paste-out", "--baseline", "--allowed-fields", "--reuse-qc", "--font-dir", "--video", "--times", "--roi", "--fps", "--pts-json", "--verify-render", "--out-dir", "--strict", "--force", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py deliver-gate sign.ass --mode sign --output-profile paste-snippet --strict --compact",
    },
    "sign-probe": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py sign-probe",
        "description": "One-shot pre-typesetting measurement: extract start/mid/end frames + programmatic sign_cover.probe JSON (+ optional --with-ruler debug crop and mpv-probe).",
        "required_args": ["--video", "--frames", "--out-dir"],
        "optional_flags": ["--roi", "--zoom", "--grid-step", "--points", "--with-ruler", "--ass", "--tonemap", "--force", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py sign-probe --video v.mkv --frames 100 120 140 --roi 400,200,500,300 --out-dir probe/ --compact",
    },
    "sign-prepare": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py sign-prepare",
        "description": "One-shot sign authoring pipeline: span-detect + frame extract + sign_cover probe/reconstruct + libass --fit-box + candidate.ass + preview-burn --diagnose + visual_gate.",
        "required_args": ["--video", "--out-dir"],
        "optional_flags": ["--start-s", "--end-s", "--frames", "--roi", "--text", "--font", "--style", "--mode", "--play-res", "--font-dir", "--output", "--colors", "--seam-bord", "--pad-px", "--tonemap", "--zoom", "--force", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py sign-prepare --video v.mkv --start-s 10.0 --end-s 14.0 --roi 400,200,500,300 --text \"BIỂN HIỆU\" --out-dir prep/ --compact",
    },
    "span-detect": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "studio_pipeline.py span-detect",
        "description": "Single-pass O(N) bounded-memory frame scan detecting appear/steady/fade-out/disappear frames, flash/cut spikes, and animation cadence (1s/2s/3s).",
        "required_args": ["--video", "--start-s", "--end-s"],
        "optional_flags": ["--roi", "--diff-thresh", "--flash-luma-jump", "--fps", "--compact"],
        "minimal_example": "python3 scripts/studio_pipeline.py span-detect --video v.mkv --start-s 10.0 --end-s 14.0 --roi 400,200,500,300 --compact",
    },
}


def _check_3d_layoutres_guard(doc: Any, *, strict: bool = False) -> dict[str, Any]:
    """Detect missing LayoutResX/Y or ScaledBorderAndShadow when 3D tags (\\frx/\\fry/\\org) are used."""
    uses_3d = False
    sample_lines: list[int] = []
    for ev in doc.events.values():
        txt = ev.data().get("Text", "")
        for blk in re.findall(r"\{([^}]*)\}", txt):
            if _3D_TAG_RE.search(blk):
                uses_3d = True
                if len(sample_lines) < 5:
                    sample_lines.append(ev.line)
                break
    info_lower = {str(k).casefold(): str(v).strip() for k, v in getattr(doc, "info", {}).items()}
    required = ("LayoutResX", "LayoutResY", "ScaledBorderAndShadow")
    missing = [h for h in required if not info_lower.get(h.casefold())]
    if not uses_3d:
        return {"status": "PASS", "uses_3d_tags": False, "missing_headers": []}
    if not missing:
        return {"status": "PASS", "uses_3d_tags": True, "missing_headers": [], "sample_lines": sample_lines}
    return {
        "status": "FAIL" if strict else "WARN",
        "uses_3d_tags": True,
        "missing_headers": missing,
        "sample_lines": sample_lines,
        "hint": "Copy full [Script Info] (including LayoutResX/Y and ScaledBorderAndShadow) from master ASS; temporary test renders without them severely distort \\frx/\\fry/\\org 3D perspective.",
    }


def _load_cuts_ms(cuts_json: str | None, cuts_ms: list[int] | None) -> list[int] | None:
    merged = _common.load_cuts_ms(cuts_json, cuts_ms)
    return merged if merged else None


def _classify_lint_issues(lint_res: dict[str, Any]) -> tuple[int, int]:
    """Return (error_count, warning_count) from lint_document_tags report."""
    errors = 0
    warnings = 0
    for entry in lint_res.get("findings", []):
        for iss in entry.get("issues", []):
            sev = iss.get("severity", "error")
            if sev == "warning" or iss.get("advisory"):
                warnings += 1
            else:
                errors += 1
    for top in lint_res.get("document_issues", []):
        sev = top.get("severity", "error")
        if sev == "warning" or top.get("advisory"):
            warnings += 1
        else:
            errors += 1
    return errors, warnings


def run_qc(
    ass_path: str | Path,
    *,
    font_dirs: list[str] | None = None,
    cuts_json: str | None = None,
    cuts_ms: list[int] | None = None,
    styles: list[str] | None = None,
    max_vel_ratio: float = 2.0,
    compare_baseline: str | None = None,
    allowed_fields: list[str] | None = None,
    skip_overflow: bool = False,
    style_prefix: str = "Dial",
    out_dir: str | Path | None = None,
    report_filename: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run all read-only technical QC checks on a single ASS file in one pass.

    Returns (summary_report, full_report).
    """
    src = Path(ass_path).resolve()
    doc = ass_tools.Document.read(src)
    inv = doc.inventory()
    undefined_styles = inv.get("undefined_styles", [])
    cuts = _load_cuts_ms(cuts_json, cuts_ms)

    # 1. Tag & document lint (kind=format, basis=requirement for errors / guidance for warnings)
    lint_full = ass_tools.lint_document_tags(doc, max_vel_ratio=max_vel_ratio)
    lint_errors, lint_warnings = _classify_lint_issues(lint_full)
    if undefined_styles:
        lint_warnings += len(undefined_styles)
    lint_status = "FAIL" if lint_errors > 0 else ("WARN" if lint_warnings > 0 else "PASS")

    # 2. Timing QC (kind=judgement, basis=guidance)
    styles_csv = ",".join(styles) if isinstance(styles, (list, tuple)) else styles
    timing_full = ass_tools.audit_timing(doc, styles=styles_csv, cuts_ms=cuts)
    timing_issues = timing_full.get("issues", [])
    timing_status = "WARN" if timing_issues else "PASS"

    # 3. Font audit (kind=format, basis=requirement for missing fonts/glyphs when font_dirs given)
    font_full = ass_tools.audit_fonts(doc, font_dirs=font_dirs or [])
    fonttools_ok = bool(font_full.get("fonttools_available"))
    font_checks = font_full.get("font_checks", [])
    missing_fonts = [
        fc.get("requested_family")
        for fc in font_checks
        if fc.get("status") == "unverified_or_missing_in_font_dir"
    ]
    missing_glyphs = [
        {"font": fc.get("requested_family"), "glyphs": fc.get("missing_glyphs", [])}
        for fc in font_checks
        if fc.get("missing_glyphs")
    ]
    embedded_errors = [
        ef for ef in font_full.get("embedded_fonts", [])
        if ef.get("error") or ef.get("valid_sfnt_signature") is False
    ]
    if embedded_errors:
        font_status = "FAIL"
    elif not fonttools_ok:
        font_status = "UNKNOWN"
    elif missing_glyphs or (font_dirs and missing_fonts):
        font_status = "FAIL"
    elif missing_fonts:
        font_status = "WARN"
    else:
        font_status = "PASS"

    # 4. Layout overflow via libass (optional; UNKNOWN != PASS if libass missing)
    overflow_full: dict[str, Any]
    if skip_overflow:
        overflow_status = "UNKNOWN"
        overflow_full = {"status": "UNKNOWN", "reason": "skipped by --skip-overflow"}
    else:
        try:
            import scan_layout_overflow

            ov_items, ov_prx, ov_pry = scan_layout_overflow.scan_overflows(
                str(src),
                font_dir=(font_dirs if font_dirs else None),
                style_prefix=style_prefix,
            )
            overflow_full = {
                "status": "WARN" if ov_items else "PASS",
                "play_res": [ov_prx, ov_pry],
                "overflow_count": len(ov_items),
                "overflows": ov_items,
            }
            overflow_status = overflow_full["status"]
        except Exception as exc:
            overflow_status = "UNKNOWN"
            overflow_full = {"status": "UNKNOWN", "reason": f"libass layout scan unavailable: {exc}"}

    # 5. Optional baseline compare (kind=format, basis=requirement for disallowed diffs)
    compare_full = None
    compare_status = None
    compare_disallowed_count = 0
    if compare_baseline:
        before_doc = ass_tools.Document.read(compare_baseline)
        compare_full = ass_tools.compare(
            before_doc,
            doc,
            allowed_fields=allowed_fields,
            style_fingerprint=True,
        )
        unauth = compare_full.get("unauthorized_field_changes", [])
        struct = compare_full.get("structural_changes", [])
        compare_disallowed_count = len(unauth) + len(struct)
        if compare_full.get("scope_pass") is False:
            compare_status = "FAIL"
        elif struct:
            compare_status = "WARN"
        else:
            compare_status = "PASS"

    # Overall verdict aggregation
    statuses = [lint_status, timing_status, font_status]
    if compare_status is not None:
        statuses.append(compare_status)
    if overflow_status in ("FAIL", "WARN"):
        statuses.append(overflow_status)

    unknown_checks = [
        name
        for name, st in (
            ("lint_tags", lint_status),
            ("timing_qc", timing_status),
            ("font_audit", font_status),
            ("layout_overflow", overflow_status),
            *( [("compare_baseline", compare_status)] if compare_status is not None else [] ),
        )
        if st == "UNKNOWN"
    ]
    if "FAIL" in statuses:
        verdict = "FAIL"
    elif "WARN" in statuses:
        verdict = "WARN"
    elif unknown_checks:
        verdict = "PASS_WITH_UNKNOWN"
    else:
        verdict = "PASS"

    top_issues: list[dict[str, Any]] = []
    for ustyle in undefined_styles[:4]:
        top_issues.append({
            "check": "inventory",
            "kind": "format",
            "basis": "guidance",
            "line": None,
            "issue": f"undefined_style:{ustyle}",
        })
    for top in lint_full.get("document_issues", [])[:4]:
        top_issues.append({
            "check": "lint-tags",
            "kind": "format",
            "basis": "guidance" if (top.get("severity") == "warning" or top.get("advisory")) else "requirement",
            "line": top.get("line"),
            "issue": top.get("issue"),
        })
    for entry in lint_full.get("findings", [])[:8]:
        for iss in entry.get("issues", [])[:2]:
            top_issues.append({
                "check": "lint-tags",
                "kind": "format",
                "basis": "guidance" if (iss.get("severity") == "warning" or iss.get("advisory")) else "requirement",
                "line": entry.get("line"),
                "issue": iss.get("issue"),
            })
    for iss in timing_issues[:6]:
        top_issues.append({
            "check": "timing-qc",
            "kind": "judgement",
            "basis": "guidance",
            "line": iss.get("line"),
            "issue": iss.get("type"),
        })
    for mf in missing_fonts[:4]:
        if fonttools_ok:
            top_issues.append({
                "check": "font-audit",
                "kind": "format",
                "basis": "requirement" if font_dirs else "guidance",
                "line": None,
                "issue": f"missing_font:{mf}",
            })
    for mg in missing_glyphs[:4]:
        top_issues.append({
            "check": "font-audit",
            "kind": "format",
            "basis": "requirement",
            "line": None,
            "issue": f"missing_glyphs:{mg['font']}({len(mg['glyphs'])})",
        })
    if compare_status == "FAIL":
        top_issues.append({
            "check": "compare_baseline",
            "kind": "format",
            "basis": "requirement",
            "line": None,
            "issue": f"scope_pass=False ({compare_disallowed_count} disallowed/structural changes)",
        })

    full_report = {
        "schema": "ass-studio.pipeline-qc.v1",
        "ass": str(src),
        "sha256": doc.sha256,
        "verdict": verdict,
        **({"unknown_checks": unknown_checks} if unknown_checks else {}),
        "checks": {
            "lint_tags": {
                "status": lint_status,
                "errors": lint_errors,
                "warnings": lint_warnings,
                "undefined_styles": undefined_styles,
                "detail": lint_full,
            },
            "timing_qc": {"status": timing_status, "issue_count": len(timing_issues), "detail": timing_full},
            "font_audit": {
                "status": font_status,
                "fonttools_available": fonttools_ok,
                "missing_fonts": len(missing_fonts),
                "missing_glyphs": len(missing_glyphs),
                "embedded_errors": len(embedded_errors),
                "detail": font_full,
            },
            "layout_overflow": {"status": overflow_status, "detail": overflow_full},
            **({"compare_baseline": {"status": compare_status, "disallowed_count": compare_disallowed_count, "detail": compare_full}} if compare_full is not None else {}),
        },
    }

    report_file = None
    if out_dir is not None:
        out_p = Path(out_dir).resolve()
        out_p.mkdir(parents=True, exist_ok=True)
        fname = report_filename or f"{src.stem}.qc_report.json"
        report_file = out_p / fname
        report_file.write_text(json.dumps(full_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "schema": "ass-studio.pipeline-qc.v1",
        "ass": str(src),
        "sha256": doc.sha256,
        "verdict": verdict,
        **({"unknown_checks": unknown_checks} if unknown_checks else {}),
        "checks": {
            "lint_tags": {
                "status": lint_status,
                "errors": lint_errors,
                "warnings": lint_warnings,
                **({"undefined_styles": undefined_styles} if undefined_styles else {}),
            },
            "timing_qc": {"status": timing_status, "issue_count": len(timing_issues)},
            "font_audit": {
                "status": font_status,
                "fonttools_available": fonttools_ok,
                "missing_fonts": len(missing_fonts),
                "missing_glyphs": len(missing_glyphs),
                **({"missing_font_names": missing_fonts[:6]} if (fonttools_ok and missing_fonts) else {}),
            },
            "layout_overflow": {
                "status": overflow_status,
                **({"overflow_count": overflow_full.get("overflow_count", 0)} if overflow_status != "UNKNOWN" else {"reason": overflow_full.get("reason")}),
            },
            **(
                {
                    "compare_baseline": {
                        "status": compare_status,
                        "disallowed_count": compare_disallowed_count,
                        **(
                            {"dropped_tags": compare_full.get("style_fingerprint_diff", {}).get("dropped_tags", [])}
                            if compare_full.get("style_fingerprint_diff", {}).get("dropped_tags")
                            else {}
                        ),
                    }
                }
                if compare_full is not None
                else {}
            ),
        },
        "top_issues": top_issues[:10],
        **({"full_report": str(report_file)} if report_file is not None else {}),
    }
    return summary, full_report


def _infer_video_size(frame_report: dict[str, Any], fallback: tuple[int, int] = (1920, 1080)) -> tuple[int, int]:
    """Infer native video (width, height) from ffprobe metadata in frames.json."""
    streams = frame_report.get("probe", {}).get("streams", [])
    for stream in streams:
        if stream.get("codec_type") == "video":
            w = int(stream.get("width") or 0)
            h = int(stream.get("height") or 0)
            if w > 0 and h > 0:
                return (w, h)
    return fallback


def run_visual_qa(
    ass_path: str | Path,
    *,
    video_path: str | Path,
    frames: list[int],
    out_dir: str | Path,
    font_dirs: list[str] | None = None,
    size: tuple[int, int] | None = None,
    tonemap: str = "auto",
    ruler_grid: int | None = 100,
    som_marks: str | Path | None = None,
    roi: str | None = None,
    ring_px: int = 6,
    strict_3d_headers: bool = False,
    force: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run cache-aware frame extraction -> libass RGBA render -> sheet (+ scaffold) -> optional readability check."""
    import video_frames

    ass_p = Path(ass_path).resolve()
    doc = ass_tools.Document.read(ass_p)
    layoutres_guard = _check_3d_layoutres_guard(doc, strict=strict_3d_headers)
    vid_p = Path(video_path).resolve()
    if not vid_p.is_file():
        raise ValueError(f"Video does not exist: {vid_p}")
    vid_stat = vid_p.stat()
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    frames_dir = out_p / "frames"
    rgba_dir = out_p / "rgba"
    evidence_dir = out_p / "evidence"

    req_frames = sorted(set(int(f) for f in frames))
    frames_json = frames_dir / "frames.json"
    reused_frames = False
    if frames_json.is_file() and not force:
        try:
            cached = json.loads(frames_json.read_text(encoding="utf-8"))
            cached_idxs = {int(r["frame_index_0based"]) for r in cached.get("frames", [])}
            same_source = (
                cached.get("source") == str(vid_p)
                and cached.get("source_bytes") == vid_stat.st_size
                and cached.get("source_mtime_ns") == vid_stat.st_mtime_ns
                and cached.get("tonemap_requested") == tonemap
            )
            if same_source and set(req_frames).issubset(cached_idxs) and all(Path(r["file"]).is_file() for r in cached.get("frames", [])):
                frame_report = cached
                reused_frames = True
        except Exception:
            reused_frames = False

    if not reused_frames:
        frame_report = video_frames.extract(vid_p, req_frames, frames_dir, force=True, tonemap=tonemap)

    selected_records = [r for r in frame_report.get("frames", []) if int(r["frame_index_0based"]) in set(req_frames)]
    sheet_manifest_path = frames_json
    if len(selected_records) != len(frame_report.get("frames", [])):
        active_manifest = dict(frame_report)
        active_manifest["frames"] = selected_records
        sheet_manifest_path = out_p / "active_frames.json"
        sheet_manifest_path.write_text(json.dumps(active_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Preserve order while deduplicating timestamps so visual_evidence.make_sheet never sees duplicate keys.
    times_ms: list[int] = []
    seen_ts: set[int] = set()
    for r in selected_records:
        ts = int(r["pts_ms_rounded"])
        if ts not in seen_ts:
            seen_ts.add(ts)
            times_ms.append(ts)

    render_size = size if size is not None else _infer_video_size(frame_report)
    effective_ruler_grid = ruler_grid if (ruler_grid is not None and ruler_grid > 0) else None

    render_status = "PASS"
    render_reason = None
    render_report_path = out_p / "render.json"
    diagnostics: dict[str, Any] = {"font_fallbacks": [], "missing_glyphs": [], "warnings": []}
    samples: list[dict[str, Any]] = []

    try:
        import libass_render

        content = "".join(doc.lines).encode("utf-8")
        renderer = libass_render.Renderer(render_size, render_size, font_dirs or [])
        try:
            renderer.load(content)
            rgba_dir.mkdir(parents=True, exist_ok=True)
            for i, ts in enumerate(times_ms):
                head, sample = renderer.render(ts)
                png_out = rgba_dir / f"render_{i:04d}_{ts}.png"
                renderer.png(head, png_out)
                sample["png"] = str(png_out.resolve())
                samples.append(sample)
            diagnostics = renderer.diagnostics()
        finally:
            renderer.close()

        render_doc = {
            "ass": str(ass_p),
            "ass_sha256": doc.sha256,
            "size": list(render_size),
            "diagnostics": diagnostics,
            "summary_stats": libass_render.summarize_samples(samples),
            "samples": samples,
        }
        render_report_path.write_text(json.dumps(render_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if diagnostics.get("font_fallbacks") or diagnostics.get("missing_glyphs"):
            render_status = "FAIL"
    except Exception as exc:
        render_status = "UNKNOWN"
        render_reason = f"libass RGBA render unavailable: {exc}"

    sheet_info: dict[str, Any] = {"status": "UNKNOWN", "reason": render_reason or "not run"}
    readability_info: dict[str, Any] | None = None

    readability_full: dict[str, Any] | None = None
    if render_status != "UNKNOWN":
        try:
            import visual_evidence

            sheet_res = visual_evidence.make_sheet(
                sheet_manifest_path,
                evidence_dir,
                render_report=render_report_path,
                ruler_grid=effective_ruler_grid,
                som_marks=som_marks,
                force=True,
            )
            sheet_info = {
                "status": "PASS",
                "sheet": sheet_res.get("sheet"),
                "scaffold_sheet": sheet_res.get("scaffold_sheet"),
                "panels": len(sheet_res.get("panels", [])),
            }
        except Exception as exc:
            sheet_info = {"status": "UNKNOWN", "reason": f"visual_evidence unavailable: {exc}"}

        if sheet_info.get("status") == "PASS" and roi and samples and selected_records:
            try:
                import visual_evidence

                sample_by_ts = {int(s.get("time_ms", -1)): s for s in samples if s.get("png")}
                per_frame_rd: list[dict[str, Any]] = []
                for idx_rec, rec in enumerate(selected_records):
                    ts_rec = int(rec["pts_ms_rounded"])
                    smp = sample_by_ts.get(ts_rec) or (samples[idx_rec] if idx_rec < len(samples) else None)
                    if not smp or not smp.get("png"):
                        continue
                    rd = visual_evidence.readability_check(
                        smp["png"],
                        rec["file"],
                        roi=roi,
                        ring_px=ring_px,
                    )
                    per_frame_rd.append({
                        "frame_index_0based": int(rec["frame_index_0based"]),
                        "passed": bool(rd.get("passed")),
                        "effective_delta_l": rd.get("effective_delta_l"),
                        "worst_ring_delta_l": rd.get("worst_ring_delta_l"),
                        "warnings": rd.get("warnings", []),
                    })
                if per_frame_rd:
                    all_passed = all(item["passed"] for item in per_frame_rd)
                    eff_vals = [float(item["effective_delta_l"]) for item in per_frame_rd if item["effective_delta_l"] is not None]
                    ring_vals = [float(item["worst_ring_delta_l"]) for item in per_frame_rd if item["worst_ring_delta_l"] is not None]
                    worst_item = min(
                        per_frame_rd,
                        key=lambda x: (
                            x["effective_delta_l"] if x["effective_delta_l"] is not None else float("inf"),
                            x["worst_ring_delta_l"] if x["worst_ring_delta_l"] is not None else float("inf"),
                        ),
                    )
                    merged_warnings: list[str] = []
                    for item in per_frame_rd:
                        for w in item["warnings"]:
                            if w not in merged_warnings:
                                merged_warnings.append(w)
                    readability_info = {
                        "status": "PASS" if all_passed else "WARN",
                        "frames_checked": len(per_frame_rd),
                        "worst_frame_index": worst_item["frame_index_0based"],
                        "effective_delta_l": min(eff_vals) if eff_vals else None,
                        "worst_ring_delta_l": min(ring_vals) if ring_vals else None,
                        "warnings": merged_warnings,
                    }
                    readability_full = {**readability_info, "per_frame": per_frame_rd}
            except Exception as exc:
                readability_info = {"status": "UNKNOWN", "reason": f"readability_check failed: {exc}"}
                readability_full = dict(readability_info)

    if render_status == "FAIL" or layoutres_guard.get("status") == "FAIL":
        verdict = "FAIL"
    elif (
        render_status == "UNKNOWN"
        or sheet_info.get("status") == "UNKNOWN"
        or (readability_info is not None and readability_info.get("status") == "UNKNOWN")
    ):
        verdict = "UNKNOWN"
    elif (readability_info and readability_info.get("status") == "WARN") or layoutres_guard.get("status") == "WARN":
        verdict = "WARN"
    else:
        verdict = "PASS"

    full_report = {
        "schema": "ass-studio.pipeline-visual-qa.v1",
        "ass": str(ass_p),
        "video": str(vid_p),
        "verdict": verdict,
        "render_size": list(render_size),
        "frames_reused_from_cache": reused_frames,
        "frames_json": str(sheet_manifest_path),
        "frame_count": len(selected_records),
        "guards": {"layoutres_3d": layoutres_guard},
        "render": {
            "status": render_status,
            "reason": render_reason,
            "render_json": str(render_report_path) if render_report_path.exists() else None,
            "diagnostics": diagnostics,
        },
        "evidence": sheet_info,
        **({"readability": readability_full} if readability_full is not None else {}),
    }
    report_path = out_p / "visual_qa_report.json"
    report_path.write_text(json.dumps(full_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "schema": "ass-studio.pipeline-visual-qa.v1",
        "verdict": verdict,
        "render_size": list(render_size),
        "frames_reused": reused_frames,
        "frame_count": len(selected_records),
        "sheet": sheet_info.get("sheet"),
        "scaffold_sheet": sheet_info.get("scaffold_sheet"),
        "font_fallbacks": len(diagnostics.get("font_fallbacks", [])),
        "missing_glyphs": len(diagnostics.get("missing_glyphs", [])),
        **({"layoutres_3d_warning": layoutres_guard} if layoutres_guard.get("status") != "PASS" else {}),
        **({"render_reason": render_reason} if render_reason else {}),
        **({"readability": readability_info} if readability_info is not None else {}),
        "full_report": str(report_path),
    }
    return summary, full_report


def run_series_qc(
    ass_paths: list[str | Path],
    *,
    font_dirs: list[str] | None = None,
    styles: list[str] | None = None,
    skip_overflow: bool = True,
    out_dir: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run cross-episode series-audit + per-episode qc in a single pass."""
    resolved = [Path(p).resolve() for p in ass_paths]
    series_audit = ass_tools.audit_series([str(p) for p in resolved])

    per_ep_summaries = []
    failing_eps = []
    stem_counts: dict[str, int] = {}
    for ep in resolved:
        stem_counts[ep.stem] = stem_counts.get(ep.stem, 0) + 1

    for idx, ep in enumerate(resolved, start=1):
        rep_name = f"{idx:02d}_{ep.stem}.qc_report.json" if stem_counts[ep.stem] > 1 else f"{ep.stem}.qc_report.json"
        ep_sum, _ = run_qc(
            ep,
            font_dirs=font_dirs,
            styles=styles,
            skip_overflow=skip_overflow,
            out_dir=out_dir,
            report_filename=rep_name,
        )
        per_ep_summaries.append(ep_sum)
        if ep_sum["verdict"] in ("FAIL", "WARN"):
            failing_eps.append({
                "ass": ep.name,
                "verdict": ep_sum["verdict"],
                "lint_errors": ep_sum["checks"]["lint_tags"]["errors"],
                "lint_warnings": ep_sum["checks"]["lint_tags"]["warnings"],
                "timing_issues": ep_sum["checks"]["timing_qc"]["issue_count"],
                "missing_fonts": ep_sum["checks"]["font_audit"]["missing_fonts"],
            })

    style_divs = series_audit.get("style_divergences_across_episodes", {})
    header_mismatches: list[str] = []
    if len(series_audit.get("play_res_distribution", {})) > 1:
        header_mismatches.append("play_res_mismatch")
    if len(series_audit.get("ycbcr_matrix_distribution", {})) > 1:
        header_mismatches.append("ycbcr_matrix_mismatch")

    series_unknown_checks: list[str] = []
    for e in per_ep_summaries:
        for chk in e.get("unknown_checks", []):
            if chk not in series_unknown_checks:
                series_unknown_checks.append(chk)

    has_ep_fail = any(e["verdict"] == "FAIL" for e in per_ep_summaries)
    if has_ep_fail or style_divs:
        verdict = "FAIL"
    elif header_mismatches or failing_eps:
        verdict = "WARN"
    elif series_unknown_checks or any(e["verdict"] == "PASS_WITH_UNKNOWN" for e in per_ep_summaries):
        verdict = "PASS_WITH_UNKNOWN"
    else:
        verdict = "PASS"

    full_report = {
        "schema": "ass-studio.pipeline-series-qc.v1",
        "episode_count": len(resolved),
        "verdict": verdict,
        **({"unknown_checks": series_unknown_checks} if series_unknown_checks else {}),
        "series_audit": series_audit,
        "episodes": per_ep_summaries,
    }
    report_file = None
    if out_dir is not None:
        out_p = Path(out_dir).resolve()
        out_p.mkdir(parents=True, exist_ok=True)
        report_file = out_p / "series_qc_report.json"
        report_file.write_text(json.dumps(full_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "schema": "ass-studio.pipeline-series-qc.v1",
        "episode_count": len(resolved),
        "verdict": verdict,
        **({"unknown_checks": series_unknown_checks} if series_unknown_checks else {}),
        "style_conflicts": len(style_divs),
        "conflicting_styles": sorted(style_divs.keys()),
        "header_mismatches": header_mismatches,
        "episodes_with_issues": failing_eps,
        **({"full_report": str(report_file)} if report_file is not None else {}),
    }
    return summary, full_report


def run_organize(
    ass_path: str | Path,
    output_path: str | Path,
    *,
    nest_subgroups: bool = False,
    fold_style: str = "aegisub",
    lang: str = "vi",
    preserve_dialogue_actor: bool = True,
    protect_groups: list[str] | None = None,
    encoding: str | None = None,
    run_lint: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Thin delegation wrapper to ass_organize.organize_document (+ optional lint_organization)."""
    import ass_organize

    res = ass_organize.organize_document(
        ass_path,
        output_path,
        nest_subgroups=nest_subgroups,
        fold_style=fold_style,
        lang=lang,
        preserve_dialogue_actor=preserve_dialogue_actor,
        protect_groups=protect_groups or [],
        encoding=encoding,
        force=force,
    )
    if run_lint:
        out_doc = ass_tools.Document.read(output_path, encoding=encoding)
        res["lint"] = ass_organize.lint_organization(out_doc)
    return res


def run_deliver_gate(
    ass_path: str,
    *,
    mode: str = "auto",
    output_profile: str = "candidate-file",
    paste_out: str | None = None,
    baseline: str | None = None,
    allowed_fields: list[str] | None = None,
    reuse_qc: str | None = None,
    font_dirs: list[str] | None = None,
    video_path: str | None = None,
    times_sec: list[float] | None = None,
    roi: str | None = None,
    fps: float | None = None,
    pts_json: str | None = None,
    verify_render: bool = False,
    out_dir: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Unified pre-delivery gate for ASS deliverables (sign / dialogue / karaoke / auto)."""
    doc = ass_tools.Document.read(ass_path)
    resolved_mode = mode
    if resolved_mode == "auto":
        sign_like = 0
        total_dial = 0
        for ev in doc.events.values():
            if ev.kind != "Dialogue":
                continue
            total_dial += 1
            if re.search(r"\\(?:pos|move|p[1-9]|org|fr[xyz])\b", ev.data().get("Text", "")):
                sign_like += 1
        resolved_mode = "sign" if (total_dial > 0 and sign_like >= max(1, total_dial // 2)) else "dialogue"

    qc_reused = False
    qc_summary: dict[str, Any] | None = None
    if reuse_qc:
        rq_p = Path(reuse_qc).resolve()
        if rq_p.is_file():
            try:
                rq_data = json.loads(rq_p.read_text(encoding="utf-8"))
                rq_sha = rq_data.get("sha256") or rq_data.get("input_sha256")
                if rq_sha and str(rq_sha) == str(doc.sha256) and "verdict" in rq_data:
                    qc_summary = rq_data
                    qc_reused = True
            except (OSError, json.JSONDecodeError):
                qc_summary = None
    if qc_summary is None:
        qc_summary, _qc_full = run_qc(
            ass_path,
            font_dirs=font_dirs,
            compare_baseline=baseline,
            allowed_fields=allowed_fields,
            skip_overflow=(resolved_mode == "sign"),
            out_dir=out_dir,
        )
    checks: dict[str, Any] = {
        "qc": {
            "status": qc_summary.get("verdict", "UNKNOWN"),
            "unknown_checks": qc_summary.get("unknown_checks", []),
            "reused": qc_reused,
        }
    }
    blockers: list[dict[str, Any]] = []
    unknown_checks: list[str] = list(qc_summary.get("unknown_checks", []))
    if qc_summary.get("verdict") == "FAIL":
        blockers.append({"check": "qc", "reason": "technical_qc_failed"})

    if resolved_mode in ("sign", "karaoke"):
        fbf_res = ass_tools.audit_fbf(doc, fps=fps, pts_json=pts_json)
        checks["fbf_audit"] = {
            "status": fbf_res["status"],
            "fbf_runs_count": fbf_res["fbf_runs_count"],
            "overlaps": len(fbf_res["overlaps"]),
            "micro_gaps": len(fbf_res["micro_gaps"]),
            "midpoint_violations": len(fbf_res["midpoint_violations"]),
            "fold_issues": len(fbf_res["fold_issues"]),
            "blank_actor_fbf": len(fbf_res["blank_actor_fbf_lines"]),
            "protected_micro_lines": len(fbf_res["protected_micro_value_lines"]),
        }
        if fbf_res["status"] == "FAIL":
            blockers.append({"check": "fbf_audit", "reason": "fbf_boundary_or_fold_error"})

        st_res = ass_tools.audit_style_independence(
            doc,
            verify_render=verify_render,
            font_dirs=font_dirs,
        )
        checks["style_torture"] = {
            "status": st_res["status"],
            "events_checked": st_res["events_checked"],
            "static_issues_count": st_res["static_issues_count"],
            "render_check": st_res["render_check"],
        }
        if st_res["status"] == "FAIL":
            blockers.append({"check": "style_torture", "reason": "style_independence_failed"})
        elif st_res["status"] == "UNKNOWN":
            unknown_checks.append("style_torture_render")

    if video_path:
        import visual_evidence
        mpv_res = visual_evidence.mpv_probe(
            ass_path,
            video_path,
            times_sec=times_sec or [0.0],
            roi=roi,
            out_dir=out_dir,
            font_dir=(font_dirs[0] if font_dirs else None),
            force=force,
        )
        checks["mpv_probe"] = {
            "status": mpv_res.get("status", "UNKNOWN"),
            "reason": mpv_res.get("reason"),
            "samples_count": len(mpv_res.get("samples", [])),
        }
        if mpv_res.get("status") == "UNKNOWN":
            unknown_checks.append("mpv_probe")
    elif output_profile == "visual-review":
        checks["mpv_probe"] = {"status": "UNKNOWN", "reason": "video_not_provided"}
        unknown_checks.append("mpv_probe")

    profile_out: dict[str, Any] = {"profile": output_profile}
    if output_profile == "paste-snippet":
        ev_lines = [ev.render(ev.values).rstrip("\r\n") for ev in doc.events.values()]
        profile_out["event_lines_count"] = len(ev_lines)
        if paste_out:
            p_out = Path(paste_out).resolve()
            if p_out.exists() and not force:
                raise ValueError(f"Paste snippet output already exists: {p_out} (pass --force to overwrite)")
            p_out.parent.mkdir(parents=True, exist_ok=True)
            p_out.write_text("\n".join(ev_lines) + ("\n" if ev_lines else ""), encoding="utf-8")
            profile_out["paste_file"] = str(p_out)

    verdict = "FAIL" if blockers else ("UNKNOWN" if unknown_checks and output_profile == "visual-review" else "PASS")
    return {
        "schema": "ass-studio.deliver-gate.v1",
        "ass": str(Path(ass_path).resolve()),
        "sha256": doc.sha256,
        "mode": resolved_mode,
        "verdict": verdict,
        "blockers": blockers,
        "unknown_checks": sorted(set(unknown_checks)),
        "checks": checks,
        "delivery": profile_out,
    }


def run_sign_probe(
    video_path: str,
    frames: list[int],
    out_dir: str,
    *,
    roi: str | None = None,
    zoom: int = 3,
    grid_step: int = 0,
    points: str | None = None,
    with_ruler: bool = False,
    ass_path: str | None = None,
    tonemap: str = "auto",
    force: bool = False,
) -> dict[str, Any]:
    """Extract start/mid/end frames + programmatic sign_cover.probe JSON (+ optional debug ruler-crop / mpv-probe)."""
    out_p = Path(out_dir).resolve()
    frames_dir = out_p / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = frames_dir / "frames.json"

    vid_p = Path(video_path).resolve()
    if not vid_p.is_file():
        raise FileNotFoundError(f"Video file not found: {vid_p}")

    ordered_frames = sorted(set(int(f) for f in frames))
    if not ordered_frames:
        raise ValueError("sign-probe requires at least one 0-based frame index")

    vf_cmd = [
        sys.executable, str(SCRIPTS_DIR / "video_frames.py"),
        str(vid_p), "--frames", *[str(f) for f in ordered_frames],
        "--output", str(frames_dir), "--tonemap", tonemap, "--compact",
    ]
    if force:
        vf_cmd.append("--force")
    vf_proc = subprocess.run(vf_cmd, capture_output=True, text=True)
    if vf_proc.returncode != 0:
        return {
            "schema": "ass-studio.sign-probe.v1",
            "status": "UNKNOWN",
            "reason": "frame_extraction_failed",
            "stderr": (vf_proc.stderr or vf_proc.stdout)[-400:],
        }

    frame_entries = []
    if manifest_path.is_file():
        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        frame_entries = mf.get("frames", [])
    else:
        for p_png in sorted(frames_dir.glob("*.png")):
            frame_entries.append({"path": str(p_png)})

    cover_probes = []
    ruler_outputs = []
    import sign_cover
    import visual_evidence
    want_ruler = bool(with_ruler or points)
    pick_indices = [0] if len(frame_entries) <= 1 else sorted({0, len(frame_entries) // 2, len(frame_entries) - 1})
    for idx in pick_indices:
        fr = frame_entries[idx]
        img_path = fr.get("path") or fr.get("file")
        if not img_path:
            continue
        img_p = Path(img_path)
        if not img_p.is_absolute():
            img_p = (frames_dir / img_p).resolve()
        if not img_p.is_file():
            continue
        try:
            cp_res, _cp_state = sign_cover._probe_image(img_p, roi_str=roi, force=force)
            cover_probes.append({"frame_slot": idx, "image": str(img_p), **cp_res})
        except Exception as exc:
            cover_probes.append({"frame_slot": idx, "status": "UNKNOWN", "reason": f"{type(exc).__name__}: {exc}"})
        if want_ruler:
            rc_out = out_p / f"ruler_f{idx:02d}.png"
            try:
                rc_rep = visual_evidence.ruler_crop(
                    str(img_p), str(rc_out), roi=roi, zoom=zoom, grid_step=grid_step,
                    sample_points=points, force=force,
                )
                ruler_outputs.append({"frame_slot": idx, "ruler_png": str(rc_out), "samples": rc_rep.get("samples", [])})
            except Exception as exc:
                ruler_outputs.append({"frame_slot": idx, "status": "UNKNOWN", "reason": f"{type(exc).__name__}: {exc}"})

    mpv_res = None
    if ass_path and frame_entries:
        first_pts = frame_entries[0].get("pts_time")
        t_sec = float(first_pts) if first_pts is not None else 0.0
        mpv_res = visual_evidence.mpv_probe(
            ass_path, str(vid_p), times_sec=[t_sec], roi=roi, out_dir=str(out_p / "mpv"), force=force,
        )

    ok_probe = any("text_bbox" in p for p in cover_probes) or any("ruler_png" in r for r in ruler_outputs)
    return {
        "schema": "ass-studio.sign-probe.v1",
        "status": "PASS" if ok_probe else "UNKNOWN",
        "video": str(vid_p),
        "frames_requested": ordered_frames,
        "manifest": str(manifest_path) if manifest_path.is_file() else None,
        "cover_probes": cover_probes,
        "ruler_crops": ruler_outputs,
        **({"mpv_probe": mpv_res} if mpv_res is not None else {}),
    }


def _fmt_ass_ts_ms(ms: float) -> str:
    cs = max(0, int(round(float(ms) / 10.0)))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def run_sign_prepare(
    video_path: str,
    out_dir: str,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
    frames: list[int] | None = None,
    roi: str | None = None,
    text: str | None = None,
    font_name: str = "Arial",
    style_name: str = "Default",
    mode: str = "auto",
    play_res: str | None = None,
    font_dirs: list[str] | None = None,
    output_ass: str | None = None,
    colors: int = 8,
    seam_bord: float = 0.35,
    pad_px: int = 4,
    tonemap: str = "auto",
    zoom: int = 2,
    force: bool = False,
) -> dict[str, Any]:
    """One-shot sign authoring pipeline: span-detect -> frame -> cover probe/reconstruct -> fit-box -> candidate.ass -> preview-burn --diagnose."""
    vid_p = Path(video_path).resolve()
    if not vid_p.is_file():
        raise FileNotFoundError(f"Video file not found: {vid_p}")
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    frames_dir = out_p / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    cand_ass_p = Path(output_ass).resolve() if output_ass else (out_p / "candidate.ass")
    if cand_ass_p.exists() and not force:
        raise FileExistsError(f"Candidate ASS already exists: {cand_ass_p} (pass --force to overwrite)")

    span_info: dict[str, Any] | None = None
    start_ms = 0.0
    end_ms = 5000.0
    if start_s is not None and end_s is not None:
        span_info = run_span_detect(str(vid_p), float(start_s), float(end_s), roi=roi)
        if span_info.get("appear_ms") is not None:
            start_ms = float(span_info["appear_ms"])
        else:
            start_ms = float(start_s) * 1000.0
        if span_info.get("disappear_ms") is not None and float(span_info["disappear_ms"]) > start_ms:
            end_ms = float(span_info["disappear_ms"])
        else:
            end_ms = max(start_ms + 100.0, float(end_s) * 1000.0)
        cand_frame = span_info.get("steady_start_frame")
        if cand_frame is None:
            cand_frame = span_info.get("appear_frame")
        anchor_frame = int(cand_frame) if cand_frame is not None else 0
    elif frames:
        ordered = sorted(set(int(f) for f in frames))
        anchor_frame = ordered[len(ordered) // 2]
        start_ms = 0.0
        end_ms = 5000.0
    else:
        raise ValueError("sign-prepare requires either --start-s/--end-s or --frames")

    extract_frames = sorted(set(([int(f) for f in frames] if frames else []) + [anchor_frame]))
    vf_cmd = [
        sys.executable, str(SCRIPTS_DIR / "video_frames.py"),
        str(vid_p), "--frames", *[str(f) for f in extract_frames],
        "--output", str(frames_dir), "--tonemap", tonemap, "--compact",
    ]
    if force:
        vf_cmd.append("--force")
    vf_proc = subprocess.run(vf_cmd, capture_output=True, text=True)
    if vf_proc.returncode != 0:
        return {
            "schema": "ass-studio.sign-prepare.v1",
            "status": "UNKNOWN",
            "reason": "frame_extraction_failed",
            "stderr": (vf_proc.stderr or vf_proc.stdout)[-400:],
        }

    manifest_path = frames_dir / "frames.json"
    anchor_png: Path | None = None
    if manifest_path.is_file():
        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        for fr in mf.get("frames", []):
            fi = fr.get("frame_index_0based")
            fp = fr.get("path") or fr.get("file")
            if fp:
                cand_p = Path(fp) if Path(fp).is_absolute() else (frames_dir / fp).resolve()
                if fi == anchor_frame and cand_p.is_file():
                    anchor_png = cand_p
                    break
                if anchor_png is None and cand_p.is_file():
                    anchor_png = cand_p
    if anchor_png is None:
        pngs = sorted(frames_dir.glob("*.png"))
        if not pngs:
            return {"schema": "ass-studio.sign-prepare.v1", "status": "UNKNOWN", "reason": "no_extracted_frames"}
        anchor_png = pngs[0]

    import sign_cover
    import libass_render
    import visual_evidence

    start_str = _fmt_ass_ts_ms(start_ms)
    end_str = _fmt_ass_ts_ms(max(start_ms + 10.0, end_ms))
    rec_ns = argparse.Namespace(
        image=str(anchor_png),
        roi=roi,
        mode=mode,
        cleanplate=None,
        colors=int(colors),
        seam_bord=float(seam_bord),
        play_res=play_res,
        start=start_str,
        end=end_str,
        style=style_name,
        layer=0,
        pad_px=int(pad_px),
        export_cleanplate_crop=None,
        output=None,
        force=force,
    )
    rec = sign_cover._reconstruct_sign(rec_ns)
    probe = rec.get("probe", {})
    pw, ph = probe.get("play_res", [1920, 1080])
    img_w, img_h = probe.get("image_size", [pw, ph])
    lines = list(rec.get("lines") or [])

    fit_res: dict[str, Any] | None = None
    text_bbox = probe.get("text_bbox")
    typo = probe.get("source_typography") or {}
    if text and text_bbox and len(text_bbox) == 4 and text_bbox[2] >= 2 and text_bbox[3] >= 2:
        fit_res = libass_render.fit_text_box(
            tuple(float(v) for v in text_bbox),
            text,
            font_name,
            an=5,
            fsp="auto",
            play_res=(int(pw), int(ph)),
            font_dirs=tuple(font_dirs or ()),
        )
        px, py = fit_res["recommended_pos"]
        fs = fit_res["recommended_fs"]
        fsp = fit_res.get("recommended_fsp", 0.0)
        fill_ass = typo.get("fill_ass") or "&HFFFFFF&"
        bord_ass = typo.get("border_ass")
        est_bord = float(typo.get("estimated_bord_px") or 0.0) if bord_ass else 0.0
        est_blur = float(typo.get("estimated_blur") or 0.0)
        mar = probe.get("min_area_rect") or {}
        frz = float(mar.get("frz_deg") or 0.0)
        tags = [f"\\an5\\pos({px:.1f},{py:.1f})\\fn{font_name}\\fs{fs:.1f}\\fsp{fsp:.2f}\\1c{fill_ass}"]
        if bord_ass and est_bord > 0.0:
            tags.append(f"\\3c{bord_ass}\\bord{est_bord:.2f}")
        else:
            tags.append("\\bord0")
        tags.append("\\shad0")
        if abs(frz) > 0.3:
            tags.append(f"\\frz{frz:.2f}")
        if est_blur > 0.0:
            tags.append(f"\\blur{est_blur:.2f}")
        lines.append(f"Dialogue: 1,{start_str},{end_str},{style_name},SIGN:text,0,0,0,,{{{''.join(tags)}}}{text}")

    ass_header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {int(pw)}",
        f"PlayResY: {int(ph)}",
        f"LayoutResX: {int(pw)}",
        f"LayoutResY: {int(ph)}",
        "ScaledBorderAndShadow: yes",
        "WrapStyle: 2",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: {style_name},{font_name},48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *lines,
    ]
    cand_ass_p.parent.mkdir(parents=True, exist_ok=True)
    cand_ass_p.write_text("\n".join(ass_header) + "\n", encoding="utf-8")

    qa_png = out_p / "qa_2x.png"
    burn_roi = roi or (
        f"{int(max(0, text_bbox[0] - 12))},{int(max(0, text_bbox[1] - 12))},"
        f"{int(min(img_w - max(0, text_bbox[0] - 12), text_bbox[2] + 24))},"
        f"{int(min(img_h - max(0, text_bbox[1] - 12), text_bbox[3] + 24))}"
        if text_bbox and len(text_bbox) == 4 and text_bbox[2] >= 2 and text_bbox[3] >= 2
        else None
    )
    # Note: target_box only meaningful for leak/bbox when text_bbox is in image pixels
    tb_str = (
        f"{int(round(text_bbox[0] * (img_w / max(1, pw))))},{int(round(text_bbox[1] * (img_h / max(1, ph))))},"
        f"{int(round(text_bbox[2] * (img_w / max(1, pw))))},{int(round(text_bbox[3] * (img_h / max(1, ph))))}"
        if (text and text_bbox and len(text_bbox) == 4 and text_bbox[2] >= 2 and text_bbox[3] >= 2)
        else None
    )
    burn_res = None
    diagnostics = None
    visual_gate = None
    try:
        burn_res = visual_evidence.preview_burn(
            str(cand_ass_p),
            str(vid_p),
            font_dir=(font_dirs[0] if font_dirs else None),
            audit_frames=[anchor_frame],
            crop_out=str(qa_png),
            tonemap=tonemap,
            roi=burn_roi,
            zoom=int(zoom),
            target_box=tb_str,
            diagnose=True,
            force=force,
        )
        diagnostics = burn_res.get("diagnostics")
        visual_gate = burn_res.get("visual_gate")
    except Exception as exc:
        visual_gate = {"status": "UNKNOWN", "reasons": [f"{type(exc).__name__}: {exc}"], "next_action": "Inspect candidate ASS and re-run preview-burn."}

    return {
        "schema": "ass-studio.sign-prepare.v1",
        "status": "PASS",
        "video": str(vid_p),
        "anchor_frame": anchor_frame,
        "span": span_info,
        "probe": probe,
        "reconstruct_summary": {
            "mode_used": rec.get("mode_used"),
            "surface_class": rec.get("surface_class"),
            "cleanplate_source": rec.get("cleanplate_source"),
            "line_count": rec.get("line_count"),
            "blur_px": rec.get("blur_px"),
        },
        "fit_box": fit_res,
        "candidate_ass": str(cand_ass_p),
        "qa_2x_png": str(qa_png) if qa_png.is_file() else None,
        "diagnostics": diagnostics,
        "visual_gate": visual_gate,
    }


def _parse_fps_ratio(text: str | None) -> float | None:
    if not text:
        return None
    s = str(text).strip()
    if "/" in s:
        num_s, den_s = s.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if den > 0 and num > 0:
                return num / den
        except ValueError:
            return None
    try:
        val = float(s)
        return val if val > 0 else None
    except ValueError:
        return None


def _parse_yavg_file(path: Path) -> list[float]:
    vals: list[float] = []
    if not path.is_file():
        return vals
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "lavfi.signalstats.YAVG=" in line:
            _, rhs = line.split("lavfi.signalstats.YAVG=", 1)
            try:
                vals.append(float(rhs.strip()))
            except ValueError:
                continue
    return vals


def _classify_cadence(consec_diffs: list[float], indices: list[int], change_thresh: float) -> str:
    """Estimate animation cadence ('1s', '2s', '3s', or 'static') from frame-to-frame diffs."""
    if len(indices) < 2:
        return "static"
    change_positions = [i for i in indices if i > 0 and consec_diffs[i] >= change_thresh]
    if len(change_positions) < 2:
        return "static"
    gaps = [b - a for a, b in zip(change_positions, change_positions[1:]) if b > a]
    if not gaps:
        return "static"
    gaps.sort()
    med_gap = gaps[len(gaps) // 2]
    if med_gap <= 1:
        return "1s"
    if med_gap == 2:
        return "2s"
    if med_gap == 3:
        return "3s"
    return "static"


def run_span_detect(
    video_path: str,
    start_s: float,
    end_s: float,
    *,
    roi: str | None = None,
    diff_thresh: float = 2.5,
    flash_luma_jump: float = 45.0,
    fps_override: float | None = None,
) -> dict[str, Any]:
    """Single-pass O(N) bounded-memory frame scan for sign lifespan, flashes, cuts, and cadence."""
    import math
    import os
    import subprocess
    import tempfile
    import numpy as np
    import video_frames

    vid_p = Path(video_path).resolve()
    if not vid_p.is_file():
        raise FileNotFoundError(f"Video file not found: {vid_p}")
    start_s = float(start_s)
    end_s = float(end_s)
    if not (math.isfinite(start_s) and math.isfinite(end_s)) or start_s < 0.0 or end_s <= start_s:
        raise ValueError("Require finite 0 <= start_s < end_s")
    diff_thresh = max(0.1, float(diff_thresh))
    flash_luma_jump = max(1.0, float(flash_luma_jump))

    meta = video_frames.probe(vid_p)
    v_streams = [
        s for s in meta.get("streams", [])
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    if not v_streams:
        raise ValueError("No video stream found in input video")
    v0 = v_streams[0]
    vid_w = int(v0.get("width", 0))
    vid_h = int(v0.get("height", 0))
    if vid_w <= 0 or vid_h <= 0:
        raise ValueError("Video stream has invalid dimensions")
    probed_fps = _parse_fps_ratio(v0.get("avg_frame_rate")) or _parse_fps_ratio(v0.get("r_frame_rate")) or 24.0
    fps = float(fps_override) if (fps_override is not None and float(fps_override) > 0) else probed_fps
    duration_s = end_s - start_s
    start_frame = int(round(start_s * fps))

    # Parse & clip ROI if given.
    crop_roi: tuple[int, int, int, int] | None = None
    if roi is not None:
        rx, ry, rw, rh = (int(round(v)) for v in agent_io.parse_roi_xywh(roi))
        x0 = max(0, min(vid_w - 1, rx))
        y0 = max(0, min(vid_h - 1, ry))
        x1 = max(x0 + 1, min(vid_w, rx + rw))
        y1 = max(y0 + 1, min(vid_h, ry + rh))
        crop_roi = (x0, y0, x1 - x0, y1 - y0)

    consec_diffs: list[float] = []
    base_diffs: list[float] = []
    mean_ys: list[float] = []

    use_split_yavg = crop_roi is not None and (vid_w * vid_h > 640 * 360)
    with tempfile.TemporaryDirectory(prefix="ass_span_detect_") as td:
        td_p = Path(td)
        ext = vid_p.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", vid_p.suffix) else ".mp4"
        vid_link = td_p / f"in{ext}"
        os.symlink(vid_p, vid_link)
        yavg_path = td_p / "yavg.txt"

        if use_split_yavg and crop_roi is not None:
            rx, ry, rw, rh = crop_roi
            out_w, out_h = rw, rh
            fc = (
                f"[0:v:{int(v0.get('index', 0))}]split=2[g][r];"
                f"[g]scale=160:90,format=yuv420p,signalstats,"
                f"metadata=print:key=lavfi.signalstats.YAVG:file=yavg.txt,nullsink;"
                f"[r]crop={rw}:{rh}:{rx}:{ry},format=rgb24[out]"
            )
            cmd = [
                "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
                "-ss", f"{start_s:.6f}", "-t", f"{duration_s:.6f}",
                "-i", vid_link.name,
                "-filter_complex", fc,
                "-map", "[out]",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ]
        elif crop_roi is not None:
            # Small frames: stream full native RGB24 for exact global mean_Y + exact ROI crop in memory.
            out_w, out_h = vid_w, vid_h
            cmd = [
                "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
                "-ss", f"{start_s:.6f}", "-t", f"{duration_s:.6f}",
                "-i", vid_link.name,
                "-map", f"0:{int(v0.get('index', 0))}",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ]
        else:
            if vid_w > 320:
                out_w = 320
                out_h = max(2, int(round(vid_h * (320.0 / vid_w) / 2.0)) * 2)
                vf = f"scale={out_w}:{out_h},format=rgb24"
            else:
                out_w, out_h = vid_w, vid_h
                vf = "format=rgb24"
            cmd = [
                "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
                "-ss", f"{start_s:.6f}", "-t", f"{duration_s:.6f}",
                "-i", vid_link.name,
                "-map", f"0:{int(v0.get('index', 0))}",
                "-vf", vf,
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ]

        frame_bytes = out_w * out_h * 3
        proc = subprocess.Popen(cmd, cwd=td_p, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        baseline_arr: np.ndarray | None = None
        prev_arr: np.ndarray | None = None
        stderr_out = b""
        try:
            assert proc.stdout is not None
            while True:
                chunks: list[bytes] = []
                got = 0
                while got < frame_bytes:
                    chunk = proc.stdout.read(frame_bytes - got)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    got += len(chunk)
                if got < frame_bytes:
                    break
                buf = b"".join(chunks) if len(chunks) > 1 else chunks[0]
                frame = np.frombuffer(buf, dtype=np.uint8).reshape(out_h, out_w, 3)

                if not use_split_yavg:
                    my = (
                        0.2126 * float(frame[:, :, 0].mean())
                        + 0.7152 * float(frame[:, :, 1].mean())
                        + 0.0722 * float(frame[:, :, 2].mean())
                    )
                    mean_ys.append(my)

                if crop_roi is not None and not use_split_yavg:
                    rx, ry, rw, rh = crop_roi
                    roi_f = frame[ry:ry + rh, rx:rx + rw].astype(np.float32)
                else:
                    roi_f = frame.astype(np.float32)

                if baseline_arr is None:
                    baseline_arr = roi_f.copy()
                    prev_arr = roi_f
                    consec_diffs.append(0.0)
                    base_diffs.append(0.0)
                else:
                    assert prev_arr is not None
                    consec_diffs.append(float(np.mean(np.abs(roi_f - prev_arr))))
                    base_diffs.append(float(np.mean(np.abs(roi_f - baseline_arr))))
                    prev_arr = roi_f
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                stderr_out = proc.stderr.read()
                proc.stderr.close()
            rc = proc.wait()

        if rc != 0:
            raise ValueError(f"ffmpeg span-detect failed (exit {rc}): {stderr_out.decode('utf-8', errors='replace')[-600:]}")

        if use_split_yavg:
            parsed_y = _parse_yavg_file(yavg_path)
            if len(parsed_y) >= len(base_diffs):
                mean_ys = parsed_y[:len(base_diffs)]
            else:
                pad_val = parsed_y[-1] if parsed_y else 0.0
                mean_ys = parsed_y + [pad_val] * (len(base_diffs) - len(parsed_y))

    n = len(base_diffs)
    if n == 0:
        return {
            "schema": "ass-studio.span-detect.v1",
            "appear_frame": None,
            "appear_ms": None,
            "steady_start_frame": None,
            "fade_out_start_frame": None,
            "disappear_frame": None,
            "disappear_ms": None,
            "cut_frames": [],
            "flash_frames": [],
            "cadence": "static",
            "sample_count": 0,
        }

    # Classify flash spikes (jump + return within 1..5 frames) vs persistent cuts.
    flash_local: set[int] = set()
    cut_local: set[int] = set()
    cut_diff_thresh = max(28.0, diff_thresh * 8.0)
    i = 1
    while i < n:
        dy = mean_ys[i] - mean_ys[i - 1]
        if abs(dy) >= flash_luma_jump:
            # Look ahead up to 5 frames for return near pre-jump luma.
            pre_y = mean_ys[i - 1]
            ret_idx = None
            for k in range(i + 1, min(n, i + 6)):
                if abs(mean_ys[k] - pre_y) <= max(8.0, 0.45 * abs(dy)):
                    ret_idx = k
                    break
            if ret_idx is not None:
                for f_k in range(i, ret_idx):
                    flash_local.add(f_k)
                i = ret_idx + 1
                continue
            cut_local.add(i)
            i += 1
            continue
        # Non-luma-spike full-frame cut (only reliable when roi is None).
        if crop_roi is None and consec_diffs[i] >= cut_diff_thresh:
            cut_local.add(i)
        i += 1

    # Find active span (excluding flash frames).
    active_idxs = [idx for idx in range(n) if idx not in flash_local and base_diffs[idx] >= diff_thresh]
    if not active_idxs:
        return {
            "schema": "ass-studio.span-detect.v1",
            "appear_frame": None,
            "appear_ms": None,
            "steady_start_frame": None,
            "fade_out_start_frame": None,
            "disappear_frame": None,
            "disappear_ms": None,
            "cut_frames": [start_frame + idx for idx in sorted(cut_local)],
            "flash_frames": [start_frame + idx for idx in sorted(flash_local)],
            "cadence": "static",
            "sample_count": n,
        }

    first_active = active_idxs[0]
    last_active = active_idxs[-1]
    disappear_local = (last_active + 1) if (last_active + 1 < n) else last_active

    # Determine steady plateau threshold from high percentile of active non-flash base_diffs.
    active_vals = sorted(base_diffs[idx] for idx in active_idxs)
    p90_idx = min(len(active_vals) - 1, int(round(0.90 * (len(active_vals) - 1))))
    peak_diff = active_vals[p90_idx]
    plateau_thresh = max(diff_thresh, 0.90 * peak_diff)

    steady_idxs = [idx for idx in active_idxs if base_diffs[idx] >= plateau_thresh]
    if steady_idxs:
        steady_start_local = steady_idxs[0]
        last_steady_local = steady_idxs[-1]
        fade_out_local = (last_steady_local + 1) if last_steady_local < last_active else None
    else:
        steady_start_local = first_active
        last_steady_local = last_active
        fade_out_local = None

    # Estimate cadence inside steady span first (excluding flash/cut); fall back to active span.
    cad_change_thresh = max(1.0, diff_thresh * 0.5)
    steady_window = [idx for idx in range(steady_start_local, last_steady_local + 1) if idx not in flash_local and idx not in cut_local]
    cadence = _classify_cadence(consec_diffs, steady_window, cad_change_thresh)
    if cadence == "static":
        active_window = [idx for idx in range(first_active, last_active + 1) if idx not in flash_local and idx not in cut_local]
        cadence = _classify_cadence(consec_diffs, active_window, cad_change_thresh)

    def _to_ms(local_idx: int) -> float:
        return round(((start_frame + local_idx) / fps) * 1000.0, 2)

    return {
        "schema": "ass-studio.span-detect.v1",
        "appear_frame": start_frame + first_active,
        "appear_ms": _to_ms(first_active),
        "steady_start_frame": start_frame + steady_start_local,
        "fade_out_start_frame": (start_frame + fade_out_local) if fade_out_local is not None else None,
        "disappear_frame": start_frame + disappear_local,
        "disappear_ms": _to_ms(disappear_local),
        "cut_frames": [start_frame + idx for idx in sorted(cut_local)],
        "flash_frames": [start_frame + idx for idx in sorted(flash_local)],
        "cadence": cadence,
        "sample_count": n,
    }


def _parse_size(val: str) -> tuple[int, int]:
    try:
        return _common.parse_play_res(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _collect_qc_suspects(summary: dict[str, Any]) -> list[dict[str, Any]]:
    suspects: list[dict[str, Any]] = []
    for name, chk in (summary.get("checks") or {}).items():
        st = str(chk.get("status", "UNKNOWN")).upper()
        if st in ("FAIL", "WARN", "UNKNOWN"):
            sev = "error" if st == "FAIL" else ("warn" if st == "WARN" else "info")
            score = 1.0 if st == "FAIL" else (0.7 if st == "WARN" else 0.4)
            suspects.append(_common.make_suspect_item(
                name,
                severity=sev,
                code=f"qc_{name}_{st.lower()}",
                score=score,
                evidence=chk,
                suggested_action=f"Inspect {name} in full_report or rerun targeted CLI",
            ))
    return _common.sort_suspect_items(suspects)


def _normalize_allowed_fields(raw_vals: list[str] | str | None) -> list[str] | None:
    if not raw_vals:
        return None
    if isinstance(raw_vals, str):
        raw_vals = [raw_vals]
    out = [tok.strip() for item in raw_vals for tok in str(item).split(",") if tok.strip()]
    return out or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_qc = sub.add_parser("qc", help="One-shot technical QC gate for a single ASS file")
    p_qc.add_argument("ass", nargs="?", help="Path to .ass file")
    p_qc.add_argument("--font-dir", action="append", default=[], help="Font directory (repeatable)")
    p_qc.add_argument("--cuts-json", help="Scene cuts JSON from shot_detect.py")
    p_qc.add_argument("--cuts-ms", type=int, nargs="*", help="Explicit scene cut timestamps in ms")
    p_qc.add_argument("--styles", help="Comma-separated style names for timing-qc")
    p_qc.add_argument("--max-vel-ratio", type=float, default=2.0)
    p_qc.add_argument("--compare-baseline", help="Optional baseline .ass for field diff check")
    p_qc.add_argument("--allowed-fields", nargs="+", help="Allowed changed fields for baseline compare (comma or space separated)")
    p_qc.add_argument("--skip-overflow", action="store_true", help="Skip libass layout overflow scan")
    p_qc.add_argument("--style-prefix", default="Dial", help="Style prefix for layout overflow scan")
    p_qc.add_argument("--out-dir", help="Directory to write full JSON report")
    p_qc.add_argument("--strict", action="store_true", help="Exit 3 on FAIL verdict")
    agent_io.add_compact_arg(p_qc)
    agent_io.add_schema_arg(p_qc)
    _common.add_suspect_flags(p_qc)

    p_vqa = sub.add_parser("visual-qa", help="One-shot frame extract + libass render + visual sheet + readability")
    p_vqa.add_argument("ass", nargs="?", help="Path to .ass file")
    p_vqa.add_argument("--video", help="Source video path")
    p_vqa.add_argument("--frames", type=int, nargs="+", help="0-based native frame indices")
    p_vqa.add_argument("--font-dir", action="append", default=[], help="Font directory (repeatable)")
    p_vqa.add_argument("--size", type=_parse_size, default=None, help="Render size WIDTHxHEIGHT (default: auto from video)")
    p_vqa.add_argument("--tonemap", choices=("off", "auto"), default="auto")
    p_vqa.add_argument("--ruler-grid", type=int, default=100, help="Scaffold ruler grid step in px (0 to disable)")
    p_vqa.add_argument("--som-marks", help="Optional JSON file of Set-of-Mark annotations for scaffold sheet")
    p_vqa.add_argument("--roi", help="Optional X,Y,W,H ROI for OKLab readability-check")
    p_vqa.add_argument("--ring-px", type=int, default=6)
    p_vqa.add_argument("--strict-3d-headers", action="store_true", help="FAIL visual-qa if 3D tags are used without LayoutResX/Y or ScaledBorderAndShadow")
    p_vqa.add_argument("--out-dir", help="Output directory for frames, renders, sheet and report")
    p_vqa.add_argument("--force", action="store_true", help="Force re-extraction even if frames cache exists")
    agent_io.add_compact_arg(p_vqa)
    agent_io.add_schema_arg(p_vqa)
    _common.add_suspect_flags(p_vqa)

    p_ser = sub.add_parser("series-qc", help="One-shot multi-episode series-audit + per-episode QC")
    p_ser.add_argument("ass_files", nargs="*", help="Episode .ass files")
    p_ser.add_argument("--font-dir", action="append", default=[], help="Font directory (repeatable)")
    p_ser.add_argument("--styles", help="Comma-separated style names for timing-qc")
    p_ser.add_argument("--out-dir", help="Directory to write full JSON reports")
    p_ser.add_argument("--with-overflow", action="store_true", help="Also run libass layout overflow scan per episode")
    p_ser.add_argument("--fail-on-style-conflict", action="store_true", help="Exit 3 when conflicts or FAIL detected")
    agent_io.add_compact_arg(p_ser)
    agent_io.add_schema_arg(p_ser)
    _common.add_suspect_flags(p_ser)

    p_org = sub.add_parser("organize", help="Organize ASS events into canonical Actor labels and Aegisub folds")
    p_org.add_argument("ass", nargs="?", help="Input .ass file")
    p_org.add_argument("--output", help="Output candidate .ass file (must differ from input)")
    p_org.add_argument("--nest-subgroups", action="store_true", help="Create nested sub-folds per sign/surface/clip/song")
    p_org.add_argument("--fold-style", choices=("aegisub", "comment-only"), default="aegisub")
    p_org.add_argument("--lang", choices=("vi", "en"), default="vi")
    p_org.add_argument(
        "--preserve-dialogue-actor",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Keep existing bare speaker names on Dialogue events (default: true)",
    )
    p_org.add_argument("--protect-groups", nargs="*", default=[], help="Group keys to leave byte-for-byte untouched")
    p_org.add_argument("--encoding", help="Explicit input/output encoding")
    p_org.add_argument("--lint", action="store_true", help="Also run ass_organize.lint on the organized output")
    p_org.add_argument("--force", action="store_true", help="Allow overwriting an existing output candidate")
    agent_io.add_compact_arg(p_org)
    agent_io.add_schema_arg(p_org)

    p_gate = sub.add_parser("deliver-gate", help="Unified pre-delivery gate (QC + FBF/fold + style-torture + optional mpv-probe + output profile)")
    p_gate.add_argument("ass", nargs="?", help="Path to candidate .ass file")
    p_gate.add_argument("--mode", choices=("auto", "sign", "dialogue", "karaoke"), default="auto")
    p_gate.add_argument("--output-profile", choices=("candidate-file", "paste-snippet", "visual-review"), default="candidate-file")
    p_gate.add_argument("--paste-out", help="Optional output file path for header-free paste-snippet lines")
    p_gate.add_argument("--baseline", help="Optional baseline .ass for scope/hash comparison")
    p_gate.add_argument("--allowed-fields", nargs="+", help="Allowed changed fields for baseline compare")
    p_gate.add_argument("--reuse-qc", help="Optional prior qc JSON report; reused when sha256 matches candidate ASS")
    p_gate.add_argument("--font-dir", action="append", default=[], help="Font directory (repeatable)")
    p_gate.add_argument("--video", help="Optional source video path for mpv-probe verification")
    p_gate.add_argument("--times", type=float, nargs="+", help="Timestamps in seconds for mpv-probe")
    p_gate.add_argument("--roi", help="Optional ROI X,Y,W,H for mpv-probe")
    p_gate.add_argument("--fps", type=float, default=None, help="Optional FPS for FBF midpoint check")
    p_gate.add_argument("--pts-json", help="Optional frames.json for VFR-safe FBF midpoint check")
    p_gate.add_argument("--verify-render", action="store_true", help="Run hostile-style libass render torture check")
    p_gate.add_argument("--out-dir", help="Optional output directory for reports and mpv PNGs")
    p_gate.add_argument("--strict", action="store_true", help="Exit 3 on FAIL verdict")
    p_gate.add_argument("--force", action="store_true", help="Allow overwriting existing outputs")
    agent_io.add_compact_arg(p_gate)
    agent_io.add_schema_arg(p_gate)

    p_sp = sub.add_parser("sign-probe", help="One-shot pre-typesetting frame extract + sign_cover probe JSON (+ optional debug --with-ruler / mpv-probe)")
    p_sp.add_argument("--video", help="Source video path")
    p_sp.add_argument("--frames", type=int, nargs="+", help="0-based native frame indices (e.g. start mid end)")
    p_sp.add_argument("--out-dir", help="Output directory for extracted frames and optional ruler crops")
    p_sp.add_argument("--roi", help="Optional ROI X,Y,W,H for sign_cover probe and mpv-probe")
    p_sp.add_argument("--zoom", type=int, default=3)
    p_sp.add_argument("--grid-step", type=int, default=0)
    p_sp.add_argument("--points", help="Optional semicolon-separated x,y points (enables debug ruler-crop)")
    p_sp.add_argument("--with-ruler", action="store_true", help="Emit debug ruler-crop PNGs (off by default to save tokens)")
    p_sp.add_argument("--ass", help="Optional existing .ass file for companion mpv-probe measurement")
    p_sp.add_argument("--tonemap", choices=("off", "auto"), default="auto")
    p_sp.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_sp)
    agent_io.add_schema_arg(p_sp)

    p_prep = sub.add_parser("sign-prepare", help="One-shot sign pipeline: span-detect -> extract -> cover probe/reconstruct -> fit-box -> candidate.ass -> preview-burn --diagnose")
    p_prep.add_argument("--video", help="Source video path")
    p_prep.add_argument("--start-s", type=float, default=None, help="Start timestamp in seconds (runs span-detect)")
    p_prep.add_argument("--end-s", type=float, default=None, help="End timestamp in seconds (runs span-detect)")
    p_prep.add_argument("--frames", type=int, nargs="+", help="Optional explicit 0-based frame indices")
    p_prep.add_argument("--roi", help="Rough ROI X,Y,W,H around the sign")
    p_prep.add_argument("--text", help="Optional Vietnamese replacement text to auto-fit via libass --fit-box")
    p_prep.add_argument("--font", default="Arial", help="Font family name for --text (default: Arial)")
    p_prep.add_argument("--style", default="Default", help="Style name (default: Default)")
    p_prep.add_argument("--mode", choices=("auto", "flat", "gradient", "vector-patch"), default="auto")
    p_prep.add_argument("--play-res", help="Optional PlayRes WxH (defaults to video frame size)")
    p_prep.add_argument("--font-dir", action="append", default=[], help="Font directory (repeatable)")
    p_prep.add_argument("--out-dir", help="Output directory for candidate.ass, frames, and qa_2x.png")
    p_prep.add_argument("--output", help="Optional explicit output candidate .ass path")
    p_prep.add_argument("--colors", type=int, default=8)
    p_prep.add_argument("--seam-bord", type=float, default=0.35)
    p_prep.add_argument("--pad-px", type=int, default=4)
    p_prep.add_argument("--tonemap", choices=("off", "auto"), default="auto")
    p_prep.add_argument("--zoom", type=int, default=2)
    p_prep.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_prep)
    agent_io.add_schema_arg(p_prep)

    p_sd = sub.add_parser("span-detect", help="Single-pass O(N) bounded-memory scan for appear/steady/fade-out/disappear frames, flash/cut spikes, and cadence")
    p_sd.add_argument("--video", help="Source video path")
    p_sd.add_argument("--start-s", type=float, help="Start timestamp in seconds")
    p_sd.add_argument("--end-s", type=float, help="End timestamp in seconds")
    p_sd.add_argument("--roi", help="Optional ROI X,Y,W,H for sign diff measurement")
    p_sd.add_argument("--diff-thresh", type=float, default=2.5, help="RGB L1 diff threshold (0..255) for active sign detection (default 2.5)")
    p_sd.add_argument("--flash-luma-jump", type=float, default=45.0, help="Global mean_Y jump threshold for flash/cut spike detection (default 45.0)")
    p_sd.add_argument("--fps", type=float, default=None, help="Optional FPS override (auto-probed via ffprobe if omitted)")
    agent_io.add_compact_arg(p_sd)
    agent_io.add_schema_arg(p_sd)

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and "--schema" in raw_argv and set(raw_argv).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "studio_pipeline.py",
                "subcommands": list(sub.choices.keys()),
                "minimal_example": "python3 scripts/studio_pipeline.py qc ep.ass --out-dir qc_out --compact",
            },
            compact=("--compact" in raw_argv),
        )

    args = parser.parse_args(argv)
    try:
        if getattr(args, "schema", False) and args.command in _PIPELINE_SCHEMAS:
            return agent_io.emit_schema(_PIPELINE_SCHEMAS[args.command], compact=args.compact)

        max_it = getattr(args, "max_items", None)
        only_susp = bool(getattr(args, "only_suspects", False))

        if args.command == "qc":
            if not args.ass:
                return agent_io.emit_error(
                    "missing_ass_path",
                    "qc requires an <ass> file path",
                    field_path="$.ass",
                    hint="Pass path to an .ass file or inspect usage with --schema.",
                    schema_cmd="python3 scripts/studio_pipeline.py qc --schema",
                )
            styles = [s.strip() for s in args.styles.split(",") if s.strip()] if args.styles else None
            allowed = _normalize_allowed_fields(args.allowed_fields)
            summary, full = run_qc(
                args.ass,
                font_dirs=args.font_dir,
                cuts_json=args.cuts_json,
                cuts_ms=args.cuts_ms,
                styles=styles,
                max_vel_ratio=args.max_vel_ratio,
                compare_baseline=args.compare_baseline,
                allowed_fields=allowed,
                skip_overflow=args.skip_overflow,
                style_prefix=args.style_prefix,
                out_dir=args.out_dir,
            )
            suspect_items = _collect_qc_suspects(summary)
            summary["suspect_items"] = suspect_items
            full["suspect_items"] = suspect_items
            if only_susp:
                payload = {
                    "schema": summary.get("schema"),
                    "verdict": summary.get("verdict"),
                    "suspect_items": suspect_items[:max_it] if max_it else suspect_items,
                    **({"full_report": summary["full_report"]} if "full_report" in summary else {}),
                }
            else:
                payload = summary if agent_io.is_compact(args.compact) else full
            emit_kw = {"compact": args.compact}
            if max_it is not None:
                emit_kw["max_items"] = max_it
            agent_io.emit_json(payload, **emit_kw)
            if args.strict and summary["verdict"] == "FAIL":
                return 3
            return 0

        if args.command == "visual-qa":
            if not args.ass or not args.video or not args.frames or not args.out_dir:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "visual-qa requires <ass>, --video, --frames, and --out-dir",
                    field_path="$",
                    hint="Provide all 4 required inputs or run --schema to see an example.",
                    schema_cmd="python3 scripts/studio_pipeline.py visual-qa --schema",
                )
            summary, full = run_visual_qa(
                args.ass,
                video_path=args.video,
                frames=args.frames,
                out_dir=args.out_dir,
                font_dirs=args.font_dir,
                size=args.size,
                tonemap=args.tonemap,
                ruler_grid=args.ruler_grid,
                som_marks=args.som_marks,
                roi=args.roi,
                ring_px=args.ring_px,
                strict_3d_headers=args.strict_3d_headers,
                force=args.force,
            )
            vqa_suspects: list[dict[str, Any]] = []
            if summary.get("layoutres_3d_warning"):
                vqa_suspects.append(_common.make_suspect_item(
                    "layoutres_3d_guard",
                    severity="error" if args.strict_3d_headers else "warn",
                    code="missing_3d_headers",
                    score=1.0,
                    evidence=summary["layoutres_3d_warning"],
                    suggested_action="Copy full [Script Info] including LayoutResX/Y and ScaledBorderAndShadow",
                ))
            summary["suspect_items"] = vqa_suspects
            full["suspect_items"] = vqa_suspects
            if only_susp:
                payload = {
                    "schema": summary.get("schema"),
                    "verdict": summary.get("verdict"),
                    "suspect_items": vqa_suspects[:max_it] if max_it else vqa_suspects,
                    **({"full_report": summary["full_report"]} if "full_report" in summary else {}),
                }
            else:
                payload = summary if agent_io.is_compact(args.compact) else full
            emit_kw = {"compact": args.compact}
            if max_it is not None:
                emit_kw["max_items"] = max_it
            agent_io.emit_json(payload, **emit_kw)
            return 3 if summary["verdict"] == "FAIL" else 0

        if args.command == "series-qc":
            if not args.ass_files:
                return agent_io.emit_error(
                    "missing_ass_files",
                    "series-qc requires one or more .ass file paths",
                    field_path="$.ass_files",
                    hint="Pass two or more episode .ass files or run --schema.",
                    schema_cmd="python3 scripts/studio_pipeline.py series-qc --schema",
                )
            styles = [s.strip() for s in args.styles.split(",") if s.strip()] if args.styles else None
            summary, full = run_series_qc(
                args.ass_files,
                font_dirs=args.font_dir,
                styles=styles,
                skip_overflow=not args.with_overflow,
                out_dir=args.out_dir,
            )
            ser_suspects: list[dict[str, Any]] = []
            for st_name in summary.get("conflicting_styles") or []:
                ser_suspects.append(_common.make_suspect_item(
                    f"style:{st_name}", severity="error", code="style_conflict", score=1.0,
                    suggested_action=f"Harmonize Style {st_name!r} across episodes",
                ))
            for hm in summary.get("header_mismatches") or []:
                ser_suspects.append(_common.make_suspect_item(
                    f"header:{hm}", severity="warn", code=str(hm), score=0.85,
                    suggested_action="Standardize [Script Info] header across episodes",
                ))
            summary["suspect_items"] = ser_suspects
            full["suspect_items"] = ser_suspects
            if only_susp:
                payload = {
                    "schema": summary.get("schema"),
                    "verdict": summary.get("verdict"),
                    "suspect_items": ser_suspects[:max_it] if max_it else ser_suspects,
                    **({"full_report": summary["full_report"]} if "full_report" in summary else {}),
                }
            else:
                payload = summary if agent_io.is_compact(args.compact) else full
            emit_kw = {"compact": args.compact}
            if max_it is not None:
                emit_kw["max_items"] = max_it
            agent_io.emit_json(payload, **emit_kw)
            if args.fail_on_style_conflict and summary["verdict"] == "FAIL":
                return 3
            return 0

        if args.command == "organize":
            if not args.ass or not args.output:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "organize requires <ass> and --output <candidate.ass>",
                    field_path="$",
                    hint="Provide input and output paths or run --schema.",
                    schema_cmd="python3 scripts/studio_pipeline.py organize --schema",
                )
            res = run_organize(
                args.ass,
                args.output,
                nest_subgroups=args.nest_subgroups,
                fold_style=args.fold_style,
                lang=args.lang,
                preserve_dialogue_actor=args.preserve_dialogue_actor,
                protect_groups=args.protect_groups,
                encoding=args.encoding,
                run_lint=args.lint,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact)
            if not res.get("payload_multiset_match"):
                return 2
            if args.lint and res.get("lint", {}).get("status") != "PASS":
                return 2
            return 0

        if args.command == "deliver-gate":
            if not args.ass:
                return agent_io.emit_error(
                    "missing_ass_path",
                    "deliver-gate requires an <ass> file path",
                    field_path="$.ass",
                    hint="Pass path to a candidate .ass file or run --schema.",
                    schema_cmd="python3 scripts/studio_pipeline.py deliver-gate --schema",
                )
            allowed = _normalize_allowed_fields(args.allowed_fields)
            res = run_deliver_gate(
                args.ass,
                mode=args.mode,
                output_profile=args.output_profile,
                paste_out=args.paste_out,
                baseline=args.baseline,
                allowed_fields=allowed,
                reuse_qc=args.reuse_qc,
                font_dirs=args.font_dir,
                video_path=args.video,
                times_sec=args.times,
                roi=args.roi,
                fps=args.fps,
                pts_json=args.pts_json,
                verify_render=args.verify_render,
                out_dir=args.out_dir,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact)
            if args.strict and res.get("verdict") == "FAIL":
                return 3
            return 0

        if args.command == "sign-probe":
            if not args.video or not args.frames or not args.out_dir:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "sign-probe requires --video, --frames, and --out-dir",
                    field_path="$",
                    hint="Pass --video, --frames, and --out-dir or run --schema.",
                    schema_cmd="python3 scripts/studio_pipeline.py sign-probe --schema",
                )
            res = run_sign_probe(
                args.video,
                args.frames,
                args.out_dir,
                roi=args.roi,
                zoom=args.zoom,
                grid_step=args.grid_step,
                points=args.points,
                with_ruler=args.with_ruler,
                ass_path=args.ass,
                tonemap=args.tonemap,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact)
            return 0

        if args.command == "sign-prepare":
            if not args.video or not args.out_dir:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "sign-prepare requires --video and --out-dir",
                    field_path="$",
                    hint="Pass --video, --out-dir, and either --start-s/--end-s or --frames.",
                    schema_cmd="python3 scripts/studio_pipeline.py sign-prepare --schema",
                )
            res = run_sign_prepare(
                args.video,
                args.out_dir,
                start_s=args.start_s,
                end_s=args.end_s,
                frames=args.frames,
                roi=args.roi,
                text=args.text,
                font_name=args.font,
                style_name=args.style,
                mode=args.mode,
                play_res=args.play_res,
                font_dirs=args.font_dir,
                output_ass=args.output,
                colors=args.colors,
                seam_bord=args.seam_bord,
                pad_px=args.pad_px,
                tonemap=args.tonemap,
                zoom=args.zoom,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact)
            return 0

        if args.command == "span-detect":
            if not args.video or args.start_s is None or args.end_s is None:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "span-detect requires --video, --start-s, and --end-s",
                    field_path="$",
                    hint="Pass --video, --start-s, and --end-s or run --schema.",
                    schema_cmd="python3 scripts/studio_pipeline.py span-detect --schema",
                )
            res = run_span_detect(
                args.video,
                args.start_s,
                args.end_s,
                roi=args.roi,
                diff_thresh=args.diff_thresh,
                flash_luma_jump=args.flash_luma_jump,
                fps_override=args.fps,
            )
            agent_io.emit_json(res, compact=args.compact)
            return 0
    except (ValueError, OSError, KeyError) as exc:
        return agent_io.emit_error("pipeline_error", str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
