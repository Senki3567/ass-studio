#!/usr/bin/env python3
"""Executable deterministic Golden Eval suite for ASS Studio.

Covers 11 core regression & multi-model reliability contracts:
  1. field_edit_effect_only
  2. layoutres_3d_trap
  3. schema_self_heal
  4. tps_cloth_warp_budget
  5. visual_metrics_som
  6. mcp_and_colab_contract
  7. agent_first_primitives
  8. multi_surface_agent_loop (flat perspective board, dark curved spline_fbf + all-unique-sheet, passing occluder)
  9. hybrid_85_15_delta_loop (keyframe-select + universal suspect_frames + delta --override-frames byte-identity)
  10. localization_kfx_organize_stdlib
  11. font_profiles_and_colab_hygiene
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_io  # noqa: E402


def _eval_field_edit_effect_only() -> dict[str, Any]:
    import ass_tools

    src = FIXTURES_DIR / "golden_ep.ass"
    raw = src.read_bytes()
    doc = ass_tools.Document.read(src)
    events = list(doc.events.values())
    target = events[1]  # Dialogue 1
    row = target.data()
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        cand = td_p / "cand.ass"
        plan_ok = td_p / "plan_ok.json"
        plan_ok.write_text(json.dumps({
            "baseline_sha256": doc.sha256,
            "allowed_fields": ["Effect"],
            "edits": [{
                "line": target.line,
                "kind": target.kind,
                "expect": {k: row[k] for k in ("Start", "End", "Style", "Name", "Text")},
                "set": {"Effect": "checked_ok"},
            }],
        }, ensure_ascii=False), encoding="utf-8")
        p_ok = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "patch", str(src), str(plan_ok), "--output", str(cand), "--compact"],
            capture_output=True, text=True, check=True,
        )
        res_ok = json.loads(p_ok.stdout)
        assert res_ok["scope_pass"] is True
        after = ass_tools.Document.read(cand)
        assert after.bom == doc.bom
        assert after.events[events[0].line].kind == "Comment"
        assert after.events[events[2].line].data()["Text"] == events[2].data()["Text"]

        # Verify stale baseline returns structured self-healing JSON error
        plan_bad = td_p / "plan_bad.json"
        plan_bad.write_text(json.dumps({
            "baseline_sha256": "0" * 64,
            "allowed_fields": ["Effect"],
            "edits": [],
        }), encoding="utf-8")
        p_bad = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "patch", str(src), str(plan_bad), "--output", str(td_p / "bad.ass")],
            capture_output=True, text=True,
        )
        assert p_bad.returncode == 2
        err = json.loads(p_bad.stderr)
        assert err["ok"] is False and err["error"]["code"] == "stale_baseline_sha256"
        assert err["error"]["field_path"] == "$.baseline_sha256"
        assert "hint" in err["error"]
    return {"baseline_bytes": len(raw), "scope_pass": True, "stale_hash_rejected": True}


def _eval_layoutres_3d_trap() -> dict[str, Any]:
    import ass_tools
    import studio_pipeline

    ass_bad = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Sign,Arial,48\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Sign,S,0,0,0,,{\\frx25\\fry-15\\org(960,540)}3D SIGN\n"
    )
    ass_good = ass_bad.replace("PlayResY: 1080\n", "PlayResY: 1080\nLayoutResX: 1920\nLayoutResY: 1080\nScaledBorderAndShadow: yes\n")
    doc_bad = ass_tools.Document(ass_bad.encode("utf-8"))
    doc_good = ass_tools.Document(ass_good.encode("utf-8"))
    g_bad = studio_pipeline._check_3d_layoutres_guard(doc_bad, strict=True)
    g_good = studio_pipeline._check_3d_layoutres_guard(doc_good, strict=True)
    assert g_bad["status"] == "FAIL" and set(g_bad["missing_headers"]) == {"LayoutResX", "LayoutResY", "ScaledBorderAndShadow"}
    assert g_good["status"] == "PASS"

    cli_strict_fail_verified = False
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "v.mp4"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x180:d=0.2:r=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)],
                capture_output=True, check=True,
            )
            bad_p = td_p / "bad3d.ass"
            bad_p.write_text(ass_bad, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "visual-qa", str(bad_p), "--video", str(vid), "--frames", "0", "--strict-3d-headers", "--out-dir", str(td_p / "out"), "--compact"],
                capture_output=True, text=True,
            )
            assert proc.returncode == 3
            rep = json.loads(proc.stdout)
            assert rep["verdict"] == "FAIL" and "layoutres_3d_warning" in rep
            cli_strict_fail_verified = True
    return {"guard_bad_status": g_bad["status"], "guard_good_status": g_good["status"], "cli_strict_fail_verified": cli_strict_fail_verified}


def _eval_schema_self_heal() -> dict[str, Any]:
    targets = [
        ["ass_tools.py", "patch", "--schema", "--compact"],
        ["studio_pipeline.py", "visual-qa", "--schema", "--compact"],
        ["motion_studio.py", "compile", "--schema", "--compact"],
        ["motion_studio.py", "tps-warp", "--schema", "--compact"],
        ["motion_studio.py", "per-char-warp", "--schema", "--compact"],
        ["motion_studio.py", "fold-shading", "--schema", "--compact"],
        ["colab_bridge.py", "run", "--schema", "--compact"],
    ]
    checked = []
    for args in targets:
        proc = subprocess.run([sys.executable, str(SCRIPTS_DIR / args[0]), *args[1:]], capture_output=True, text=True, check=True)
        parsed = json.loads(proc.stdout)
        assert parsed.get("schema") == "ass-studio.cli-schema.v1"
        assert "minimal_example" in parsed
        checked.append(f"{args[0]} {args[1]}")

    # Also test missing-arg self-healing error on motion_studio.py
    p_err = subprocess.run([sys.executable, str(SCRIPTS_DIR / "motion_studio.py"), "tps-warp"], capture_output=True, text=True)
    assert p_err.returncode == 2
    err = json.loads(p_err.stderr)
    assert err["ok"] is False and "schema_cmd" in err["error"]
    return {"schemas_checked": len(checked), "commands": checked}


def _eval_tps_cloth_warp_budget() -> dict[str, Any]:
    from PIL import Image, ImageDraw
    import motion_studio

    # 1. Chained `l` + adaptive subdivision curves straight horizontal edge under wave warp
    grid = [[[i * 50.0, j * 25.0] for j in range(4)] for i in range(4)]
    grid[1][0][1] -= 18.0
    grid[2][0][1] += 18.0
    warped_sub = motion_studio.deform_drawing_envelope("m 0 0 l 150 0 150 75 0 75 c", grid, max_curve_err=0.5, subdivide=True)
    assert " b " in warped_sub, f"Expected adaptive subdivision to emit Bezier curves, got: {warped_sub}"
    assert warped_sub.startswith("m ") and warped_sub.endswith(" c")

    # 2. TPS warp with cadence=2 across 4 frames + budget warning
    src_pts = [[0.0, 0.0], [100.0, 0.0], [100.0, 60.0], [0.0, 60.0], [50.0, 0.0], [50.0, 60.0]]
    frames = []
    for i in range(4):
        shift = i * 4.0
        dst_pts = [[x, y + (shift if x == 50.0 else 0.0)] for x, y in src_pts]
        frames.append({"time_ms": i * 42, "end_ms": (i + 1) * 42, "dst_points": dst_pts, "visibility": [1] * len(src_pts)})
    tps_res = motion_studio.generate_tps_warp_sequence({
        "drawing": "m 0 0 l 100 0 100 60 0 60 c",
        "src_points": src_pts,
        "frames": frames,
        "cadence": 2,
        "max_cmds_per_frame": 600,
    })
    assert tps_res["event_count"] == 2 and tps_res["cadence_applied"] == 2
    assert not tps_res["budget_exceeded"]
    tps_tight = motion_studio.generate_tps_warp_sequence({
        "drawing": "m 0 0 l 100 0 100 60 0 60 c",
        "src_points": src_pts,
        "frames": frames[:1],
        "max_cmds_per_frame": 2,
    })
    assert tps_tight["budget_exceeded"] is True

    # 3. Per-char Jacobian warp
    pcw = motion_studio.generate_per_char_warp({
        "text": "VẢI",
        "x0": 15.0, "y0": 30.0, "char_advance_px": 25.0,
        "src_points": src_pts,
        "frames": frames[:2],
        "cadence": 1,
    })
    assert pcw["event_count"] == 6  # 3 chars x 2 frames
    assert all("\\pos(" in ev["ass_line"] and "\\frz" in ev["ass_line"] for ev in pcw["events"])

    # 4. Fold shading strip + shadow-layer
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "cloth.png"
        im = Image.new("RGB", (120, 80), (220, 220, 220))
        dr = ImageDraw.Draw(im)
        dr.rectangle((40, 0, 80, 79), fill=(110, 110, 110))  # shadow fold valley
        im.save(fp)
        fs_strip = motion_studio.generate_fold_shading({"frame_png": str(fp), "roi": [0, 0, 120, 80], "mode": "strip", "bands": 6, "text": "FOLD"})
        fs_shad = motion_studio.generate_fold_shading({"frame_png": str(fp), "roi": [0, 0, 120, 80], "mode": "shadow-layer", "warped_drawing": "m 20 10 l 100 10 100 70 20 70 c"})
        assert fs_strip["strip_count"] >= 2
        assert fs_shad["shadow_contours"] >= 1 and fs_shad["boolean_intersected"] is True and len(fs_shad["lines"]) == 1

    return {"tps_events": tps_res["event_count"], "per_char_events": pcw["event_count"], "fold_strips": fs_strip["strip_count"]}


def _eval_visual_metrics_som() -> dict[str, Any]:
    from PIL import Image, ImageDraw
    import visual_evidence

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        a_p = td_p / "a.png"
        b_p = td_p / "b.png"
        som_p = td_p / "marks.json"
        out_p = td_p / "diff"

        ia = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(ia).rectangle((30, 40, 70, 70), fill=(240, 240, 240, 255))
        ia.save(a_p)

        ib = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(ib).rectangle((35, 37, 75, 67), fill=(240, 180, 160, 255))
        ib.save(b_p)

        som_p.write_text(json.dumps([
            {"id": "Q1", "x": 35, "y": 37},
            {"id": "S1", "x": 35, "y": 37, "w": 40, "h": 30},
        ]), encoding="utf-8")

        rep = visual_evidence.compare_images(a_p, b_p, out_p, ruler_grid=32, som_marks=som_p, force=True)
        m = rep["metrics"]
        assert abs(m["shift_px"]["dx"] - 5.0) <= 0.25, m
        assert abs(m["shift_px"]["dy"] - (-3.0)) <= 0.25, m
        assert 0.5 < m["iou_mask"] < 0.9, m
        assert m["delta_e_oklab_p95"] > 0.05, m
        assert (out_p / "scaffold.png").is_file()
        assert rep["scaffold"]["som_marks_count"] == 2
        return m


def _eval_mcp_and_colab_contract() -> dict[str, Any]:
    import ass_studio_mcp
    import colab_bridge

    assert set(ass_studio_mcp.TOOL_CATALOG.keys()) == {"ass_qc", "ass_edit", "ass_visual", "ass_motion", "ass_font", "ass_colab"}
    qc_out = json.loads(ass_studio_mcp.dispatch_ass_qc("probe_env"))
    assert qc_out.get("schema") == "ass-studio.environment.v1"
    bad_out = json.loads(ass_studio_mcp.dispatch_ass_qc("bogus_action"))
    assert bad_out["ok"] is False and bad_out["error"]["code"] == "invalid_action"

    workers = sorted(colab_bridge.WORKER_REGISTRY.keys())
    for w in workers:
        plan = colab_bridge.cmd_run(w, mode="ephemeral", gpu="T4", dry_run=True)
        assert plan["dry_run"] is True and plan["mode"] == "ephemeral"
        assert Path(plan["worker_script"]).is_file()
    return {"mcp_tools": len(ass_studio_mcp.TOOL_CATALOG), "colab_workers_verified": workers}


def _eval_agent_first_primitives() -> dict[str, Any]:
    """Case 7: Agent-First primitives (ruler-crop, 0-based rebasing, direct frames.json, Layer A/B/D --schema)."""
    import motion_track
    import surface_warp
    import visual_evidence
    from PIL import Image
    import numpy as np

    schema_checks = [
        ("video_frames.py", ["--schema", "--compact"]),
        ("visual_evidence.py", ["ruler-crop", "--schema", "--compact"]),
        ("visual_evidence.py", ["preview-burn", "--schema", "--compact"]),
        ("scan_layout_overflow.py", ["--schema", "--compact"]),
        ("shape_ops.py", ["normalize", "--schema", "--compact"]),
        ("ass_optimize.py", ["--schema", "--compact"]),
        ("studio_check.py", ["--schema", "--compact"]),
        ("font_vi_patch.py", ["plan", "--schema", "--compact"]),
        ("font_db.py", ["match-font", "--schema", "--compact"]),
        ("typesetting_fonts.py", ["search", "--schema", "--compact"]),
        ("font_pack.py", ["subset", "--schema", "--compact"]),
        ("cel_font.py", ["--schema", "--compact"]),
        ("ocr_worker.py", ["preflight", "--schema", "--compact"]),
        ("kfx_inspect.py", ["--schema", "--compact"]),
        ("typesetting_subs.py", ["search", "--schema", "--compact"]),
        ("motion_fit.py", ["--schema", "--compact"]),
        ("craft_bridge.py", ["check", "--schema", "--compact"]),
        ("alignment/sub_align.py", ["preflight", "--schema", "--compact"]),
    ]
    for script, args in schema_checks:
        p = subprocess.run([sys.executable, str(SCRIPTS_DIR / script), *args], capture_output=True, text=True, check=True)
        d = json.loads(p.stdout)
        assert d.get("schema") == "ass-studio.cli-schema.v1", f"Unexpected schema for {script}: {d}"

    # Verify internal module emits structured internal_module pointer when executed directly
    p_int = subprocess.run([sys.executable, str(SCRIPTS_DIR / "surface_warp_mesh.py")], capture_output=True, text=True)
    assert p_int.returncode == 2 and json.loads(p_int.stderr)["error"]["code"] == "internal_module"

    with tempfile.TemporaryDirectory(prefix="eval_af_") as td:
        td_p = Path(td)
        # 1-based ffmpeg export rebasing -> 0-based across motion_track & surface_warp
        f1 = td_p / "one_based"
        f1.mkdir()
        for idx in (1, 2, 3):
            arr = np.full((40, 60, 3), (200, 40, 10), dtype=np.uint8)
            Image.fromarray(arr).save(f1 / f"frame_{idx:04d}.png")
        mt_recs = motion_track.discover_frames(f1, fallback_fps=24.0)
        sw_recs = surface_warp._load_frame_records(f1, fps=24.0)
        assert [r["frame_index_0based"] for r in mt_recs] == [0, 1, 2]
        assert [r["frame_index_0based"] for r in sw_recs] == [0, 1, 2]

        # Direct frames.json manifest path accepted
        mf = f1 / "frames.json"
        mf.write_text(json.dumps({"frames": [{"frame_index_0based": 0, "pts_time_s": 0.0, "file": "frame_0001.png"}]}), encoding="utf-8")
        mf_recs = motion_track.discover_frames(mf, fallback_fps=24.0)
        assert len(mf_recs) == 1 and mf_recs[0]["frame_index_0based"] == 0

        # ruler-crop native coordinate & ASS &HBBGGRR& sampling
        ruler_out = td_p / "ruler.png"
        rc_rep = visual_evidence.ruler_crop(f1 / "frame_0001.png", ruler_out, roi="5,5,50,30", zoom=2, sample_points="20,20", force=True)
        assert rc_rep["schema"] == "ass-studio.ruler-crop.v1"
        assert rc_rep["samples"][0]["ass_color"] == "&H0A28C8&"
        assert ruler_out.is_file()

    return {
        "schemas_verified": len(schema_checks),
        "internal_module_guard": True,
        "rebased_1based_to_0based": True,
        "direct_manifest_supported": True,
        "ruler_crop_ass_color": "&H0A28C8&",
    }


def _eval_multi_surface_agent_loop() -> dict[str, Any]:
    """Case 8: 3 distinct surface types — flat board, dark curved surface (spline_fbf + all-unique-sheet), and passing occluder."""
    import motion_studio
    import object_clip
    import surface_warp
    import surface_warp_diagnose
    import visual_evidence
    from PIL import Image, ImageDraw

    # Surface 1: Flat perspective board -> quad-to-ass3d
    quad = [(320.0, 210.0), (620.0, 180.0), (660.0, 310.0), (300.0, 330.0)]
    q3d = motion_studio.solve_ass_perspective_quad(quad, ref_w=240.0, ref_h=100.0)
    assert q3d["z_plane_residual"] < 1e-3, q3d
    assert "\\frx" in q3d["ass_tag_block"] and "\\fry" in q3d["ass_tag_block"]

    # Surface 2: Dark curved/folded surface -> spline_fbf proposal with kink -> gate FAIL -> hand-edit -> PASS + all-unique-sheet
    kinked_pts = [[100.0, 200.0], [200.0, 195.0], [300.0, 198.0], [320.0, 290.0]]
    kink_deg = surface_warp._compute_centerline_endpoint_bend_deg(kinked_pts)
    assert kink_deg > 55.0, f"Expected kink > 55 deg, got {kink_deg}"
    gate_bad = surface_warp_diagnose.evaluate_surface_quality_gate(
        {"max_endpoint_bend_deg": kink_deg, "max_center_drift_px": 12.0},
    )
    assert gate_bad["status"] == "FAIL", gate_bad

    # Hand-edited smooth 4-point control curve across 3 unique frames
    smooth_frames = [
        {"frame_index_0based": 0, "time_ms": 0, "end_ms": 80, "control_points": [[60.0, 100.0], [130.0, 86.0], [200.0, 86.0], [270.0, 102.0]], "height_px": 34.0},
        {"frame_index_0based": 2, "time_ms": 80, "end_ms": 160, "control_points": [[62.0, 98.0], [132.0, 82.0], [202.0, 84.0], [272.0, 100.0]], "height_px": 34.0},
        {"frame_index_0based": 4, "time_ms": 160, "end_ms": 240, "control_points": [[64.0, 96.0], [134.0, 80.0], [204.0, 82.0], [274.0, 98.0]], "height_px": 34.0},
    ]
    max_fixed_bend = max(surface_warp._compute_centerline_endpoint_bend_deg(f["control_points"]) for f in smooth_frames)
    gate_ok = surface_warp_diagnose.evaluate_surface_quality_gate(
        {"max_endpoint_bend_deg": max_fixed_bend, "max_center_drift_px": 4.0},
    )
    assert gate_ok["status"] == "PASS", gate_ok

    spline_rep = surface_warp.project_surface_sequence({
        "surface": "spline_fbf",
        "render_mode": "vector",
        "drawing": "m 0 0 l 120 0 120 30 0 30 c",
        "height_px": 34.0,
        "lock_shot_height": True,
        "anchor": "center",
        "scale_mode": "uniform_height",
        "spline_basis": "natural_cubic",
        "frames": smooth_frames,
    })
    assert spline_rep["event_count"] == 3 and spline_rep["culled_count"] == 0

    all_unique_sheets_built = 0
    with tempfile.TemporaryDirectory(prefix="eval_multi_surf_") as td:
        td_p = Path(td)
        # Optionally verify all-unique-sheet end-to-end when ffmpeg/ffprobe are present
        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            vid = td_p / "dark_curve.mp4"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=#1b1d24:s=320x180:d=0.25:r=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)],
                capture_output=True, check=True,
            )
            ass_p = td_p / "spline.ass"
            ass_lines = [
                "[Script Info]",
                "ScriptType: v4.00+",
                "PlayResX: 320",
                "PlayResY: 180",
                "LayoutResX: 320",
                "LayoutResY: 180",
                "ScaledBorderAndShadow: yes",
                "",
                "[V4+ Styles]",
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
                "Style: Default,Arial,24,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,7,0,0,0,1",
                "",
                "[Events]",
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
                *[ev["ass_line"] for ev in spline_rep["events"]],
            ]
            ass_p.write_text("\n".join(ass_lines) + "\n", encoding="utf-8")
            sheet_p = td_p / "all_unique.png"
            pb = visual_evidence.preview_burn(
                ass_p, vid,
                all_unique_sheet=sheet_p,
                frame_range=(0, 4),
                cadence_thresh=0.0,
                roi="30,40,260,100",
                max_panels_per_sheet=6,
                sheet_cols=2,
                force=True,
            )
            assert len(pb["all_unique_sheets"]) >= 1 and Path(pb["all_unique_sheets"][0]).is_file()
            all_unique_sheets_built = len(pb["all_unique_sheets"])

        # Surface 3: Sign with passing foreground occluder via unified object_clip.py
        p_det = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "detect", "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        assert json.loads(p_det.stdout)["schema"] == "ass-studio.cli-schema.v1"

        occ_dir = td_p / "occ_frames"
        occ_dir.mkdir()
        for idx in range(3):
            im = Image.new("RGB", (160, 100), (230, 230, 230))
            dr = ImageDraw.Draw(im)
            # Red foreground hand passing across the sign
            x0 = 40 + idx * 15
            dr.rectangle((x0, 20, x0 + 36, 80), fill=(210, 35, 35))
            im.save(occ_dir / f"frame_{idx:04d}.png")

        occ_ass = td_p / "sign.ass"
        occ_ass.write_text(
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 160\nPlayResY: 100\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Sign,Arial,20\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.00,0:00:00.13,Sign,SIGN:board,0,0,0,,{\\pos(80,50)}BOARD\n",
            encoding="utf-8",
        )
        masks_p = td_p / "masks.json"
        clipped_p = td_p / "sign_clipped.ass"
        subprocess.run([
            sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "segment",
            "--frames-dir", str(occ_dir), "--backend", "color",
            "--target-rgb", "#D22323", "--color-tol", "25",
            "--ass", str(occ_ass), "--output", str(masks_p), "--compact",
        ], capture_output=True, text=True, check=True)
        subprocess.run([
            sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "apply",
            "--ass", str(occ_ass), "--masks", str(masks_p),
            "--mode", "iclip", "--output", str(clipped_p), "--compact",
        ], capture_output=True, text=True, check=True)
        clipped_txt = clipped_p.read_text(encoding="utf-8")
        assert "\\iclip(" in clipped_txt
        assert not (SCRIPTS_DIR / "occlusion_clip.py").exists()

    return {
        "surface1_flat_z_residual": round(float(q3d["z_plane_residual"]), 6),
        "surface2_kink_caught_deg": round(float(kink_deg), 2),
        "surface2_fixed_bend_deg": round(float(max_fixed_bend), 2),
        "surface2_spline_events": spline_rep["event_count"],
        "surface2_all_unique_sheets": all_unique_sheets_built,
        "surface3_unified_object_clip_iclip": True,
    }


def _eval_hybrid_85_15_delta_loop() -> dict[str, Any]:
    """Case 9: Hybrid 85/15 workflow — keyframe-select, universal suspect_frames screening, and delta --override-frames."""
    import surface_warp

    # Build a smooth 24-frame curved-surface sequence (oscillating slight bow + linear drift)
    clean_frames = []
    for i in range(24):
        t = i / 23.0
        dx = i * 2.0
        dy = 12.0 * math.sin(2.0 * math.pi * t)
        bow = 14.0 + 10.0 * math.cos(2.0 * math.pi * t)
        pts = [
            [round(100.0 + dx, 2), round(220.0 + dy, 2)],
            [round(180.0 + dx, 2), round(220.0 + dy - bow * 0.75, 2)],
            [round(260.0 + dx, 2), round(220.0 + dy - bow, 2)],
            [round(340.0 + dx, 2), round(220.0 + dy - bow * 0.75, 2)],
            [round(420.0 + dx, 2), round(220.0 + dy, 2)],
        ]
        clean_frames.append({
            "frame_index": i,
            "time_ms": i * 42,
            "end_ms": (i + 1) * 42,
            "control_points": pts,
            "height_px": 40.0,
        })

    # Step 1: Pure geometric keyframe-select condenses 24 dense frames to 5-8 extremum keyframes
    kf_doc = surface_warp.select_spline_keyframes(
        {"frames": clean_frames, "height_px": 40.0, "spline_basis": "natural_cubic"},
        min_keyframes=5,
        max_keyframes=8,
        error_tol_px=4.0,
        control_points_count=5,
    )
    kf_count = len(kf_doc["spline_keyframes"])
    assert 5 <= kf_count <= 8, f"Expected 5..8 keyframes, got {kf_count}"
    assert len(kf_doc["frames"]) == 24
    assert kf_doc["selection_summary"]["compression_ratio"] <= 0.35

    # Step 2: Inject 2 realistic outliers (8.3% of frames): f=8 sharp endpoint bend, f=17 midpoint & arc jump
    corrupted_frames = [json.loads(json.dumps(f)) for f in clean_frames]
    corrupted_frames[8]["control_points"][-1] = [
        corrupted_frames[8]["control_points"][-2][0] + 10.0,
        corrupted_frames[8]["control_points"][-2][1] + 95.0,
    ]
    corrupted_frames[17]["control_points"] = [
        [p[0] + 75.0, p[1] - 65.0] for p in corrupted_frames[17]["control_points"]
    ]
    corrupted_frames[17]["control_points"][-1][0] += 180.0

    with tempfile.TemporaryDirectory(prefix="eval_hybrid85_") as td:
        td_p = Path(td)
        spec_p = td_p / "spec.json"
        spec_p.write_text(json.dumps({
            "surface": "spline_fbf",
            "render_mode": "vector",
            "drawing": "m 0 0 l 120 0 120 30 0 30 c",
            "height_px": 40.0,
            "lock_shot_height": True,
            "anchor": "center",
            "scale_mode": "uniform_height",
            "spline_basis": "natural_cubic",
            "roi": [80, 120, 420, 220],
            "frames": corrupted_frames,
        }), encoding="utf-8")

        cand1_ass = td_p / "cand1.ass"
        p1 = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "spline-fbf", str(spec_p), "--output-ass", str(cand1_ass), "--compact"],
            capture_output=True, text=True, check=True,
        )
        rep1 = json.loads(p1.stdout)
        suspect_ids_1 = [s["f"] for s in rep1.get("suspect_frames", [])]
        assert suspect_ids_1 == [8, 17], f"Expected suspect_frames [8, 17], got {rep1.get('suspect_frames')}"
        assert rep1.get("zoom_audit_cmd") and "--audit-frames 8,17" in rep1["zoom_audit_cmd"] and str(cand1_ass) in rep1["zoom_audit_cmd"]
        assert "events" not in rep1 and "lines" not in rep1  # compact omits full dump when --output-ass is given

        # Step 3: Patch ONLY the 2 suspect frames via --override-frames delta JSON (8.3% patch budget)
        delta_p = td_p / "delta.json"
        delta_p.write_text(json.dumps({
            "override_frames": [
                {"frame_index": 8, "control_points": clean_frames[8]["control_points"], "height_px": 40.0},
                {"frame_index": 17, "control_points": clean_frames[17]["control_points"], "height_px": 40.0},
            ]
        }), encoding="utf-8")
        cand2_ass = td_p / "cand2.ass"
        p2 = subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "spline-fbf", str(spec_p),
                "--override-frames", str(delta_p), "--output-ass", str(cand2_ass), "--compact",
            ],
            capture_output=True, text=True, check=True,
        )
        rep2 = json.loads(p2.stdout)
        assert rep2.get("suspect_frames") == [], f"Expected 0 suspects after delta patch, got {rep2.get('suspect_frames')}"
        assert rep2.get("override_count") == 2
        assert rep2.get("override_ratio", 1.0) <= 0.15
        assert rep2.get("quality_gate", {}).get("status") == "PASS"

        # Verify all 22 untouched frames emit byte-identical Dialogue lines
        lines1 = [ln for ln in cand1_ass.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
        lines2 = [ln for ln in cand2_ass.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
        assert len(lines1) == 24 and len(lines2) == 24
        unchanged = [i for i in range(24) if lines1[i] == lines2[i]]
        changed = [i for i in range(24) if lines1[i] != lines2[i]]
        assert changed == [8, 17], f"Expected only frames [8, 17] to change, got {changed}"
        assert len(unchanged) == 22

    return {
        "keyframes_selected": kf_count,
        "compression_ratio": kf_doc["selection_summary"]["compression_ratio"],
        "initial_suspect_frames": suspect_ids_1,
        "post_delta_suspect_frames": rep2.get("suspect_frames"),
        "override_ratio": rep2.get("override_ratio"),
        "untouched_byte_identical_frames": len(unchanged),
    }


def _eval_localization_kfx_organize_stdlib() -> dict[str, Any]:
    """Case 10: Pure-stdlib localization, KFX inspection, OCR uuencode shield, and ASS organization."""
    import ass_organize
    import ocr_worker
    from alignment import ass_parser, sub_align

    sample_ass = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1920\n"
        "PlayResY: 1080\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n"
        "Style: OP,Arial,44,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1\n\n"
        "[Fonts]\n"
        "fontname: FakeFont.ttf\n"
        "[Events] fake uuencode line that must not break parser\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Comment: 0,0:00:01.00,0:00:03.00,OP,,0,0,0,template line,{\\pos($x,$y)}!retime(\"line\",0,0)!\n"
        "Comment: 0,0:00:01.00,0:00:03.00,OP,,0,0,0,karaoke,{\\k50}A{\\k50}B\n"
        "Dialogue: 0,0:00:04.00,0:00:06.00,Default,Hero,0,0,0,,Xin chào thế giới!\n"
        "Dialogue: 0,0:00:06.50,0:00:08.50,Default,Hero,0,0,0,,Hôm nay trời đẹp quá.\n"
    )
    with tempfile.TemporaryDirectory(prefix="eval_loc_kfx_") as td:
        td_p = Path(td)
        ep_p = td_p / "ep.ass"
        ep_p.write_text(sample_ass, encoding="utf-8")

        # 1. Alignment parser & OCR parser both shield [Fonts] uuencode lines
        parsed_align = ass_parser.parse_ass(str(ep_p))
        assert len(parsed_align.dialogue_cues) == 2
        ocr_cues, _, is_ass, _ = ocr_worker.parse_sub_file(str(ep_p))
        assert is_ass and len(ocr_cues) == 2

        # 2. KFX inspect CLI with --only-suspects
        p_kfx = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "kfx_inspect.py"), str(ep_p), "--only-suspects", "--compact"],
            capture_output=True, text=True, check=True,
        )
        kfx_rep = json.loads(p_kfx.stdout)
        assert "suspect_items" in kfx_rep and kfx_rep["counts"]["component"] == 1 and kfx_rep["counts"]["explicit_source"] == 1

        # 3. Organize + strict lint via CLI
        org_p = td_p / "ep_org.ass"
        p_org = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), "organize", str(ep_p), "--output", str(org_p), "--force", "--compact"],
            capture_output=True, text=True, check=True,
        )
        org_res = json.loads(p_org.stdout)
        assert org_p.is_file() and org_res.get("payload_multiset_match") is True, org_res
        p_lint = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), "lint", str(org_p), "--strict", "--compact"],
            capture_output=True, text=True, check=True,
        )
        lint_res = json.loads(p_lint.stdout)
        assert lint_res.get("status") == "PASS", lint_res

        # 4. Alignment sanitize-sync CLI
        al_data_p = td_p / "ep_data.json"
        subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "alignment" / "sub_align.py"),
                "sanitize-sync", "--en-file", str(ep_p), "--vi-file", str(ep_p),
                "--out-data", str(al_data_p), "--offset", "none",
            ],
            capture_output=True, text=True, check=True,
        )
        al_rep = json.loads(al_data_p.read_text(encoding="utf-8"))
        assert len(al_rep["eng_lines"]) == 2 and len(al_rep["vie_lines"]) == 2

    return {
        "uuencode_shield_dialogues": len(parsed_align.dialogue_cues),
        "kfx_components": kfx_rep["counts"]["component"],
        "organize_lint": lint_res["status"],
        "align_eng_lines": len(al_rep["eng_lines"]),
    }


def _eval_font_profiles_and_colab_hygiene() -> dict[str, Any]:
    """Case 11: Pure-stdlib font_vi_profiles validation, outline utils, and Colab ASS_WORKER_ARGS safety."""
    import font_outline_utils
    import font_vi_profiles

    recipe = font_vi_profiles.default_recipe()
    font_vi_profiles.apply_set_kv(recipe, "marks.acute.sx=1.15")
    assert abs(recipe["marks"]["acute"]["sx"] - 1.15) < 1e-6

    typo_rejected = False
    try:
        font_vi_profiles.apply_set_kv(recipe, "marks.acute.sxx=1.15")
    except ValueError as exc:
        typo_rejected = "sxx" in str(exc) or "Unknown" in str(exc)
    assert typo_rejected, "Expected apply_set_kv to reject unknown key with ValueError"

    # Outline utils area & resampling on a 100x50 rectangle (perimeter 300)
    sq = [(0.0, 0.0), (100.0, 0.0), (100.0, 50.0), (0.0, 50.0)]
    area = abs(font_outline_utils.signed_area(sq))
    assert abs(area - 5000.0) < 1e-6
    resampled = font_outline_utils.resample_closed_contour(sq, 25.0)
    assert len(resampled) == 12

    # Malformed ASS_WORKER_ARGS must exit 2 cleanly without Python traceback
    env = dict(os.environ)
    env["ASS_WORKER_ARGS"] = "{not-valid-json"
    p_bad = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "colab_workers" / "audio_align_worker.py")],
        env=env, capture_output=True, text=True,
    )
    assert p_bad.returncode == 2 and "Traceback" not in p_bad.stderr
    err_payload = json.loads(p_bad.stderr)
    assert err_payload["error"]["code"] == "invalid_worker_args"

    return {
        "typo_rejected": typo_rejected,
        "square_area": area,
        "resampled_pts": len(resampled),
        "malformed_worker_args_exit": p_bad.returncode,
    }


CASES: list[tuple[str, Callable[[], dict[str, Any]]]] = [
    ("field_edit_effect_only", _eval_field_edit_effect_only),
    ("layoutres_3d_trap", _eval_layoutres_3d_trap),
    ("schema_self_heal", _eval_schema_self_heal),
    ("tps_cloth_warp_budget", _eval_tps_cloth_warp_budget),
    ("visual_metrics_som", _eval_visual_metrics_som),
    ("mcp_and_colab_contract", _eval_mcp_and_colab_contract),
    ("agent_first_primitives", _eval_agent_first_primitives),
    ("multi_surface_agent_loop", _eval_multi_surface_agent_loop),
    ("hybrid_85_15_delta_loop", _eval_hybrid_85_15_delta_loop),
    ("localization_kfx_organize_stdlib", _eval_localization_kfx_organize_stdlib),
    ("font_profiles_and_colab_hygiene", _eval_font_profiles_and_colab_hygiene),
]


def _is_missing_optional_dep_error(exc: Exception) -> bool:
    if isinstance(exc, ModuleNotFoundError):
        return True
    msg = str(exc).lower()
    markers = (
        "requires numpy",
        "needs numpy",
        "no module named",
        "requires pillow",
        "requires opencv",
        "requires fonttools",
        "requires shapely",
    )
    return any(m in msg for m in markers)


def run_eval_suite(case_filter: list[str] | None = None) -> dict[str, Any]:
    selected = [(name, fn) for name, fn in CASES if not case_filter or name in case_filter]
    results = []
    passed = 0
    failed = 0
    unknown = 0
    for name, fn in selected:
        t0 = time.monotonic()
        try:
            detail = fn()
            status = "PASS"
            passed += 1
            err_msg = None
            reason = None
        except Exception as exc:
            detail = {}
            err_msg = f"{type(exc).__name__}: {exc}"
            if _is_missing_optional_dep_error(exc):
                status = "UNKNOWN"
                unknown += 1
                reason = "missing_optional_dependency"
            else:
                status = "FAIL"
                failed += 1
                reason = None
        results.append({
            "case": name,
            "status": status,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "details": detail,
            **({"reason": reason} if reason else {}),
            **({"error": err_msg} if err_msg else {}),
        })
    total = len(results)
    executed = passed + failed
    return {
        "schema": "ass-studio.eval-report.v1",
        "suite": "deterministic",
        "total": total,
        "executed": executed,
        "passed": passed,
        "failed": failed,
        "unknown": unknown,
        "coverage": round(executed / total, 4) if total else 0.0,
        "pass_rate": round(passed / executed, 4) if executed else 0.0,
        "cases": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("deterministic",), default="deterministic")
    parser.add_argument("--case", action="append", default=[], help="Optional specific case name (repeatable)")
    parser.add_argument("--output", help="Optional JSON report path")
    parser.add_argument("--strict", action="store_true", help="Return non-zero when any case is UNKNOWN or FAIL")
    agent_io.add_compact_arg(parser)
    args = parser.parse_args(argv)

    rep = run_eval_suite(args.case or None)
    out_p = Path(args.output).resolve() if args.output else None
    if out_p is not None:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    agent_io.emit_json(rep, compact=args.compact, report_path=out_p, max_items=20)
    ok = rep["failed"] == 0 and (not args.strict or rep["unknown"] == 0)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
