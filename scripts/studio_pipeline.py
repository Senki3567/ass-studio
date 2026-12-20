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
    except (ValueError, OSError, KeyError) as exc:
        return agent_io.emit_error("pipeline_error", str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
