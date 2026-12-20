#!/usr/bin/env python3
"""Unit tests for Track 1: curved, spherical, bicubic FBF & non-rigid surface adhesion."""
from __future__ import annotations

import ctypes.util
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import motion_studio  # noqa: E402
import surface_warp  # noqa: E402


SAMPLE_MASTER_ASS = (
    "\ufeff[Script Info]\r\n"
    "Title: Surface Test Master\r\n"
    "ScriptType: v4.00+\r\n"
    "PlayResX: 1920\r\n"
    "PlayResY: 1080\r\n"
    "LayoutResX: 1920\r\n"
    "LayoutResY: 1080\r\n"
    "ScaledBorderAndShadow: yes\r\n\r\n"
    "[V4+ Styles]\r\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
    "Alignment, MarginL, MarginR, MarginV, Encoding\r\n"
    "Style: Default,Arial,64,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1\r\n\r\n"
    "[Events]\r\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n"
    "Dialogue: 0,0:00:00.00,0:00:01.00,Default,DLG:Hero,0,0,0,,Xin chào.\r\n\r\n"
    "[Aegisub Extradata]\r\n"
    "Data: 1,a-mo,e{\"note\":\"keep-me\"}\r\n"
)


class TestSurfaceWarpProjection(unittest.TestCase):
    def test_cylinder_vector_and_per_char_with_rotation_culling_and_shading(self):
        # Vector cylinder with FBF yaw sweep and Lambert shading
        spec = {
            "surface": "cylinder",
            "render_mode": "vector",
            "slug": "bottle_label",
            "drawing": "m 0 0 l 180 0 180 40 0 40 c",
            "center": [960.0, 540.0],
            "radius": 200.0,
            "yaw_deg": [
                {"time_ms": 0, "value": -25.0},
                {"time_ms": 200, "value": 25.0},
            ],
            "lambert_shading": True,
            "ambient": 0.4,
            "base_color_rgb": [240, 220, 200],
            "start_ms": 0,
            "end_ms": 250,
            "fps": 20.0,
            "max_cmds_per_frame": 600,
        }
        res = surface_warp.project_surface_sequence(spec)
        self.assertEqual(res["schema"], "ass-studio.surface-project.v1")
        self.assertEqual(res["actor"], "SURF:bottle_label.fill")
        self.assertEqual(res["group_key"], "03_SURFACE")
        self.assertGreaterEqual(res["event_count"], 4)
        self.assertEqual(res["culled_count"], 0)
        self.assertLessEqual(res["max_cmd_count"], 600)
        # Straight horizontal edges on cylinder bend into cubic Beziers
        self.assertIn(" b ", res["lines"][0])
        self.assertIn("\\1c&H", res["lines"][0])
        # First frame (yaw=-25) and last frame (yaw=+25) must differ
        self.assertNotEqual(res["lines"][0], res["lines"][-1])

        # Extreme yaw (>110 deg) should be culled on back hemisphere
        cull_spec = dict(spec, yaw_deg=120.0, start_ms=0, end_ms=100)
        res_cull = surface_warp.project_surface_sequence(cull_spec)
        self.assertEqual(res_cull["event_count"], 0)
        self.assertGreater(res_cull["culled_count"], 0)

        # Per-char mode with limb fade and Vietnamese text
        pc_spec = {
            "surface": "cylinder",
            "render_mode": "per-char",
            "slug": "arm_tattoo",
            "text": "ÁO",
            "fontsize": 48.0,
            "center": [600.0, 400.0],
            "radius": 100.0,
            "yaw_deg": 0.0,
            "start_ms": 0,
            "end_ms": 100,
            "fps": 10.0,
        }
        res_pc = surface_warp.project_surface_sequence(pc_spec)
        self.assertEqual(res_pc["actor"], "SURF:arm_tattoo.char")
        self.assertEqual(res_pc["event_count"], 2)
        self.assertIn("\\pos(", res_pc["lines"][0])
        self.assertIn("\\fscx", res_pc["lines"][0])
        # Off-center characters should foreshorten slightly horizontally
        self.assertLess(res_pc["events"][0]["fscx"], 100.0)

    def test_sphere_ellipsoid_squash_stretch_and_carrier_track(self):
        with tempfile.TemporaryDirectory() as td:
            tr_p = Path(td) / "carrier.json"
            tr_p.write_text(json.dumps({
                "frames": [
                    {
                        "frame_index_0based": 0,
                        "matrix_reference_to_current": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                    },
                    {
                        "frame_index_0based": 1,
                        "matrix_reference_to_current": [[1.0, 0.0, 50.0], [0.0, 1.0, -20.0], [0.0, 0.0, 1.0]],
                    },
                ]
            }), encoding="utf-8")

            spec = {
                "surface": "sphere",
                "render_mode": "per-char",
                "chars": [{"char": "O", "x": 0.0, "y": 0.0}],
                "center": [500.0, 300.0],
                "radius_x": 160.0,
                "radius_y": 140.0,
                "radius_z": 160.0,
                "pitch_deg": [{"time_ms": 0, "value": 0.0}, {"time_ms": 50, "value": 15.0}],
                "scale_x": [{"time_ms": 0, "value": 1.0}, {"time_ms": 50, "value": 1.2}],
                "carrier_track_json": str(tr_p),
                "frames": [
                    {"frame_index": 0, "time_ms": 0, "end_ms": 50},
                    {"frame_index": 1, "time_ms": 50, "end_ms": 100},
                ],
            }
            res = surface_warp.project_surface_sequence(spec)
            self.assertEqual(res["event_count"], 2)
            p0 = res["events"][0]["pos"]
            p1 = res["events"][1]["pos"]
            self.assertAlmostEqual(p0[0], 500.0, delta=0.5)
            self.assertAlmostEqual(p0[1], 300.0, delta=0.5)
            # Carrier shifts (+50, -20)
            self.assertAlmostEqual(p1[0], 550.0, delta=0.5)
            self.assertAlmostEqual(p1[1], 280.0, delta=0.5)

    def test_bicubic_fbf_interpolates_4x4_patch_keyframes(self):
        # Row-major grid_4x4[row=v_idx][col=u_idx]
        base_grid = [[[u * 50.0, v * 30.0] for u in range(4)] for v in range(4)]
        bent_grid = [[[u * 50.0, v * 30.0 + (25.0 if u in (1, 2) else 0.0)] for u in range(4)] for v in range(4)]
        spec = {
            "surface": "bicubic_fbf",
            "render_mode": "vector",
            "drawing": "m 0 0 l 150 0 150 90 0 90 c",
            "grid_keyframes": [
                {"time_ms": 0, "grid_4x4": base_grid},
                {"time_ms": 100, "grid_4x4": bent_grid},
            ],
            "frames": [
                {"frame_index": 0, "time_ms": 0, "end_ms": 50},
                {"frame_index": 1, "time_ms": 50, "end_ms": 100},
                {"frame_index": 2, "time_ms": 100, "end_ms": 150},
            ],
        }
        res = surface_warp.project_surface_sequence(spec)
        self.assertEqual(res["event_count"], 3)
        self.assertNotIn(" b ", res["lines"][0])  # flat grid -> straight edges
        self.assertIn(" b ", res["lines"][1])     # midpoint interpolated -> curved
        self.assertIn(" b ", res["lines"][2])     # peak bent -> curved

    def test_bicubic_row_major_corners_u_v_alignment(self):
        # Distinct coordinates per control point in row-major [row=v][col=u]
        grid = np.array([
            [[u * 100.0 + 10.0, v * 60.0 + 5.0] for u in range(4)]
            for v in range(4)
        ], dtype=float)
        # Override corners with unmistakable asymmetric markers
        grid[0, 0] = [11.0, 22.0]   # top-left (u=0, v=0)
        grid[0, 3] = [333.0, 44.0]  # top-right (u=1, v=0)
        grid[3, 0] = [55.0, 666.0]  # bottom-left (u=0, v=1)
        grid[3, 3] = [777.0, 888.0] # bottom-right (u=1, v=1)
        self.assertEqual(surface_warp._eval_bicubic_4x4(0.0, 0.0, grid), (11.0, 22.0))
        self.assertEqual(surface_warp._eval_bicubic_4x4(1.0, 0.0, grid), (333.0, 44.0))
        self.assertEqual(surface_warp._eval_bicubic_4x4(0.0, 1.0, grid), (55.0, 666.0))
        self.assertEqual(surface_warp._eval_bicubic_4x4(1.0, 1.0, grid), (777.0, 888.0))

    def test_cadence_stretches_last_frame_to_clip_end(self):
        # 6 frames of 42ms each -> clip ends at 252ms; cadence=2 selects frames 0, 2, 4.
        # Last selected frame (frame 4, start=168) must hold to 252ms instead of flashing 42ms (210ms).
        raw_frames = [{"frame_index": i, "time_ms": i * 42, "end_ms": (i + 1) * 42} for i in range(6)]
        sched = surface_warp._resolve_frame_schedule({"frames": raw_frames, "cadence": 2})
        self.assertEqual([f["frame_index"] for f in sched], [0, 2, 4])
        self.assertEqual(sched[0]["end_ms"], 84)
        self.assertEqual(sched[1]["end_ms"], 168)
        self.assertEqual(sched[2]["time_ms"], 168)
        self.assertEqual(sched[2]["end_ms"], 252)

        # Also verify cadence=3 on 6 frames holds frame 3 (126ms) to 252ms
        sched3 = surface_warp._resolve_frame_schedule({"frames": raw_frames, "cadence": 3})
        self.assertEqual([f["frame_index"] for f in sched3], [0, 3])
        self.assertEqual(sched3[-1]["end_ms"], 252)


class TestMeshTrackAndAdhere(unittest.TestCase):
    def _make_synthetic_frames(self, frames_dir: Path, n_frames: int = 5):
        import cv2
        frames_dir.mkdir(parents=True, exist_ok=True)
        # Textured patch inside ROI so both PyrLK and DIS have strong gradients
        base = np.full((140, 220, 3), 30, dtype=np.uint8)
        rng = np.random.default_rng(7)
        noise = rng.integers(60, 220, size=(70, 120, 3), dtype=np.uint8)
        base[35:105, 50:170] = cv2.GaussianBlur(noise, (5, 5), 1.0)
        records = []
        for idx in range(n_frames):
            dx = float(idx * 3.0)
            dy = float(idx * 1.0)
            m = np.float32([[1.0, 0.0, dx], [0.0, 1.0, dy]])
            img = cv2.warpAffine(base, m, (220, 140), borderValue=(30, 30, 30))
            fp = frames_dir / f"f_{idx:03d}.png"
            cv2.imwrite(str(fp), img)
            records.append({"frame_index_0based": idx, "pts_ms_rounded": idx * 42, "file": fp.name})
        (frames_dir / "frames.json").write_text(json.dumps({"frames": records}), encoding="utf-8")

    def test_mesh_track_pyrlk_dis_and_quality_diagnostics(self):
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            self._make_synthetic_frames(fdir, n_frames=5)
            out_pyrlk = Path(td) / "mesh_pyrlk.json"
            rep_lk = surface_warp.run_mesh_track(
                frames_dir=fdir, roi="55,40,100,60", grid="4x4",
                backend="pyrlk", smooth_window=3, cadence=2, out_json=out_pyrlk, force=True,
            )
            self.assertEqual(rep_lk["schema"], "ass-studio.mesh-track.v1")
            self.assertEqual(rep_lk["backend"], "cv2_pyrlk_cpu")
            self.assertEqual(len(rep_lk["src_points"]), 16)
            self.assertGreater(rep_lk["quality"]["min_visible_ratio"], 0.8)
            self.assertEqual(rep_lk["quality"]["jacobian_inversions_total"], 0)
            self.assertTrue(out_pyrlk.is_file())

            # Cadence=2 honors emission stepping: frames [0, 2, 4] (5 frames -> frame 4 ends at clip end 210ms)
            self.assertEqual([f["frame_index"] for f in rep_lk["frames"]], [0, 2, 4])
            self.assertEqual(rep_lk["frames"][0]["end_ms"], rep_lk["frames"][1]["time_ms"])
            self.assertEqual(rep_lk["frames"][0]["end_ms"] - rep_lk["frames"][0]["time_ms"], 84)
            self.assertEqual(rep_lk["frames"][-1]["end_ms"], 210)

            # Even frame count (6 frames, cadence=2 -> [0, 2, 4]): last emitted frame 4 stretches to 252ms (84ms)
            fdir6 = Path(td) / "frames6"
            self._make_synthetic_frames(fdir6, n_frames=6)
            rep_lk6 = surface_warp.run_mesh_track(
                frames_dir=fdir6, roi="55,40,100,60", grid="3x3",
                backend="pyrlk", smooth_window=1, cadence=2,
            )
            self.assertEqual([f["frame_index"] for f in rep_lk6["frames"]], [0, 2, 4])
            self.assertEqual(rep_lk6["frames"][-1]["end_ms"] - rep_lk6["frames"][-1]["time_ms"], 84)

            # Check displacement tracked (+12, +4) across 4 steps
            p0 = rep_lk["frames"][0]["dst_points"][5]
            p4 = rep_lk["frames"][-1]["dst_points"][5]
            self.assertAlmostEqual(p4[0] - p0[0], 12.0, delta=2.0)
            self.assertAlmostEqual(p4[1] - p0[1], 4.0, delta=2.0)

            # --range START END slices inclusively for multi-shot clips
            rep_rng = surface_warp.run_mesh_track(
                frames_dir=fdir, roi="55,40,100,60", grid="3x3",
                backend="pyrlk", smooth_window=1, cadence=1, frame_range=(1, 3),
            )
            self.assertEqual(rep_rng["range"], [1, 3])
            self.assertEqual([f["frame_index"] for f in rep_rng["frames"]], [1, 2, 3])

            # Invalid range rejected
            with self.assertRaises(ValueError):
                surface_warp.run_mesh_track(frames_dir=fdir, roi="55,40,100,60", frame_range=(4, 2))
            with self.assertRaises(ValueError):
                surface_warp.run_mesh_track(frames_dir=fdir, roi="55,40,100,60", frame_range=(99, 120))

            rep_dis = surface_warp.run_mesh_track(
                frames_dir=fdir, roi="55,40,100,60", grid="3x3", backend="dis", smooth_window=1,
            )
            self.assertEqual(rep_dis["backend"], "cv2_dis_cpu")
            self.assertGreater(rep_dis["quality"]["min_visible_ratio"], 0.8)

            # Inverted grid triggers cotracker3_colab recommendation
            inv_pts = np.array([
                [[0, 0], [10, 0], [0, 10], [10, 10]],
                [[10, 0], [0, 0], [10, 10], [0, 10]],  # flipped X
            ], dtype=float)
            inv_vis = np.ones((2, 4), dtype=float)
            q_inv = surface_warp._analyze_mesh_quality(inv_pts, inv_vis, 2, 2)
            self.assertGreater(q_inv["jacobian_inversions_total"], 0)
            self.assertEqual(q_inv["recommended_backend"], "cotracker3_colab")

    def test_mesh_track_auto_dis_rescues_previously_lost_point(self):
        import cv2
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            self._make_synthetic_frames(fdir, n_frames=4)
            records = surface_warp._load_frame_records(fdir)
            src_pts = [[70.0, 55.0], [110.0, 55.0]]

            real_lk = cv2.calcOpticalFlowPyrLK
            call_count = {"n": 0}

            def _spike_first_step_lk(prev_g, cur_g, p0, next_p, **kwargs):
                call_count["n"] += 1
                p1, st, err = real_lk(prev_g, cur_g, p0, next_p, **kwargs)
                # Force point 0 to fail PyrLK on step 0->1 (calls 1 & 2 are fwd/bwd for frame 0->1)
                if call_count["n"] <= 2:
                    st = st.copy()
                    st[0, 0] = 0
                return p1, st, err

            # Verify pyrlk permanently kills point 0 after step 0->1, while auto rescues it with DIS
            with mock.patch.object(cv2, "calcOpticalFlowPyrLK", side_effect=_spike_first_step_lk):
                _, vis_lk, _ = surface_warp._track_grid_local(records, src_pts, 0, backend="pyrlk", fb_thresh=1.5)
            self.assertEqual(vis_lk[1, 0], 0.0)
            self.assertEqual(vis_lk[2, 0], 0.0)

            call_count["n"] = 0
            real_dis_create = cv2.DISOpticalFlow_create
            dis_call = {"n": 0}

            class _SpikeThenHealDIS:
                def __init__(self, inner):
                    self._inner = inner

                def calc(self, a, b, flow):
                    dis_call["n"] += 1
                    res = self._inner.calc(a, b, flow)
                    # Corrupt DIS flow on frame 0->1 (calls 1 & 2) so point 0 is killed at frame 1,
                    # then let real DIS run on frame 1->2 to prove rescue of a previously dead point!
                    if dis_call["n"] <= 2:
                        bad = res.copy()
                        bad[50:60, 65:75] = 200.0
                        return bad
                    return res

            with mock.patch.object(cv2, "calcOpticalFlowPyrLK", side_effect=_spike_first_step_lk), mock.patch.object(
                cv2, "DISOpticalFlow_create", side_effect=lambda preset: _SpikeThenHealDIS(real_dis_create(preset))
            ):
                pts_auto, vis_auto, label_auto = surface_warp._track_grid_local(
                    records, src_pts, 0, backend="auto", fb_thresh=1.5
                )
            self.assertEqual(vis_auto[1, 0], 0.0)  # killed at frame 1
            self.assertEqual(vis_auto[2, 0], 1.0)  # rescued by DIS at frame 2!
            self.assertEqual(vis_auto[3, 0], 1.0)
            self.assertEqual(label_auto, "cv2_pyrlk_dis_hybrid_cpu")
            # Advected seed keeps rescued coordinate close to true +6,+2 displacement at frame 2
            self.assertAlmostEqual(float(pts_auto[2, 0, 0] - src_pts[0][0]), 6.0, delta=3.0)
            self.assertAlmostEqual(float(pts_auto[2, 0, 1] - src_pts[0][1]), 2.0, delta=3.0)

    def test_adhere_aligns_origin_text_into_screen_roi_and_shade_fbf(self):
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            self._make_synthetic_frames(fdir, n_frames=4)
            mesh_p = Path(td) / "mesh.json"
            # Synthetic mesh positioned far from (0,0) at ROI [500, 300, 200, 80]
            src_pts = [
                [500.0, 300.0], [600.0, 300.0], [700.0, 300.0],
                [500.0, 380.0], [600.0, 380.0], [700.0, 380.0],
            ]
            dst_shifted = [[x + 20.0, y + (8.0 if x == 600.0 else 0.0)] for x, y in src_pts]
            mesh_doc = {
                "schema": "ass-studio.mesh-track.v1",
                "roi": [500.0, 300.0, 200.0, 80.0],
                "cadence": 1,
                "src_points": src_pts,
                "frames": [
                    {"frame_index": 0, "time_ms": 0, "end_ms": 42, "dst_points": src_pts, "visibility": [1] * 6},
                    {"frame_index": 1, "time_ms": 42, "end_ms": 84, "dst_points": dst_shifted, "visibility": [1] * 6},
                ],
            }
            mesh_p.write_text(json.dumps(mesh_doc), encoding="utf-8")

            # Glyph starts near (0,0) — regression test for TPS coordinate mismatch!
            res = surface_warp.adhere_surface_sequence({
                "mode": "tps",
                "slug": "flag_sign",
                "drawing": "m 0 0 l 80 0 80 20 0 20 c",
                "mesh_track_json": str(mesh_p),
                "fit_mode": "fit",
            })
            self.assertEqual(res["schema"], "ass-studio.surface-adhere.v1")
            self.assertEqual(res["actor"], "SURF:flag_sign.fill")
            self.assertEqual(res["event_count"], 2)
            # Extract warped drawing coordinates from frame 0 and confirm inside ROI [500..700]x[300..380]
            drw0 = res["lines"][0].split("}")[1].split("{")[0]
            cmds0 = motion_studio._expand_drawing_commands(drw0)
            xs0 = [p[0] for c in cmds0 for p in c["pts"]]
            ys0 = [p[1] for c in cmds0 for p in c["pts"]]
            self.assertGreaterEqual(min(xs0), 499.0)
            self.assertLessEqual(max(xs0), 701.0)
            self.assertGreaterEqual(min(ys0), 299.0)
            self.assertLessEqual(max(ys0), 381.0)

            # motion_studio.generate_tps_warp_sequence with align_to_roi='fit' also aligns cleanly
            ms_res = motion_studio.generate_tps_warp_sequence({
                "drawing": "m 0 0 l 80 0 80 20 0 20 c",
                "mesh_track_json": str(mesh_p),
                "align_to_roi": "fit",
            })
            ms_drw0 = ms_res["lines"][0].split("}")[1].split("{")[0]
            ms_xs = [p[0] for c in motion_studio._expand_drawing_commands(ms_drw0) for p in c["pts"]]
            self.assertGreaterEqual(min(ms_xs), 499.0)
            self.assertLessEqual(max(ms_xs), 701.0)

            # Per-char adhere with real font metrics (if LiberationSans present)
            font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
            pc_res = surface_warp.adhere_surface_sequence({
                "mode": "per-char",
                "slug": "cheek_text",
                "text": "Ái",
                "font": font_path if Path(font_path).exists() else None,
                "fontsize": 48.0,
                "mesh_track_json": str(mesh_p),
                "fit_mode": "fit",
            })
            self.assertEqual(pc_res["actor"], "SURF:cheek_text.char")
            self.assertEqual(pc_res["event_count"], 4)  # 2 chars x 2 frames
            if Path(font_path).exists():
                self.assertTrue(pc_res["alignment"]["used_font_metrics"])

            # FBF fold shading across frames
            sh_res = surface_warp.generate_fold_shading_fbf({
                "frames_manifest": str(fdir / "frames.json"),
                "roi": [50, 35, 120, 70],
                "mode": "strip",
                "axis": "x",
                "bands": 4,
                "base_color_rgb": [230, 230, 230],
                "slug": "shirt",
                "cadence": 2,
                "text": "ÁO",
            })
            self.assertEqual(sh_res["schema"], "ass-studio.fold-shading-fbf.v1")
            self.assertEqual(sh_res["actor"], "SURF:shirt.shade")
            self.assertEqual(sh_res["frame_count"], 2)
            self.assertGreaterEqual(sh_res["event_count"], 2)


class TestSurfaceWarpCLIAndPreservation(unittest.TestCase):
    def test_cli_schema_compact_errors_and_template_preservation(self):
        script = str(SCRIPTS_DIR / "surface_warp.py")
        for sub in ("mesh-track", "project", "adhere", "shade-fbf"):
            ps = subprocess.run(
                [sys.executable, script, sub, "--schema", "--compact"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(ps.stdout.strip().splitlines()), 1)
            sch = json.loads(ps.stdout)
            self.assertEqual(sch["schema"], "ass-studio.cli-schema.v1")
            if sub == "mesh-track":
                self.assertIn("--range", sch["optional_flags"])
            if sub == "project":
                for key in (
                    "grid_keyframes", "prefix_tags", "base_color_rgb", "ambient",
                    "light_dir", "max_curve_err", "max_cmds_per_frame", "layer", "style",
                ):
                    self.assertIn(key, sch["spec_fields"])

        # Structured stderr error JSON on missing args
        pe = subprocess.run(
            [sys.executable, script, "project"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(pe.returncode, 2)
        err = json.loads(pe.stderr)
        self.assertFalse(err["ok"])
        self.assertEqual(err["error"]["code"], "missing_spec_json")

        # Template preservation (BOM, CRLF, LayoutResX/Y, ScaledBorderAndShadow, non-fold extradata)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            master = td_p / "master.ass"
            master.write_bytes(SAMPLE_MASTER_ASS.encode("utf-8"))
            master_hash = master.read_bytes()

            spec_p = td_p / "spec.json"
            spec_p.write_text(json.dumps({
                "surface": "cylinder",
                "render_mode": "vector",
                "slug": "can",
                "drawing": "m 0 0 l 120 0 120 30 0 30 c",
                "center": [960, 540],
                "radius": 180,
                "yaw_deg": 10.0,
                "start_ms": 0,
                "end_ms": 100,
                "fps": 10.0,
            }), encoding="utf-8")

            out_ass = td_p / "candidate.ass"
            out_rep = td_p / "report.json"
            proc = subprocess.run(
                [
                    sys.executable, script, "project", str(spec_p),
                    "--template-ass", str(master),
                    "--output-ass", str(out_ass),
                    "--output", str(out_rep),
                    "--fold-title", "Can Label",
                    "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
            compact_data = json.loads(proc.stdout)
            self.assertIn("full_report", compact_data)
            # Master untouched
            self.assertEqual(master.read_bytes(), master_hash)

            out_bytes = out_ass.read_bytes()
            self.assertTrue(out_bytes.startswith(b"\xef\xbb\xbf"))
            out_txt = out_bytes[3:].decode("utf-8")
            self.assertIn("\r\n", out_txt)
            self.assertIn("LayoutResX: 1920", out_txt)
            self.assertIn("ScaledBorderAndShadow: yes", out_txt)
            self.assertIn("keep-me", out_txt)
            self.assertIn("SURF:can.fill", out_txt)
            self.assertIn("FOLD:03_SURFACE", out_txt)
            self.assertIn("_aegi_folddata", out_txt)

            # Refuse overwrite without --force
            pf = subprocess.run(
                [sys.executable, script, "project", str(spec_p), "--output-ass", str(out_ass)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(pf.returncode, 2)

            # Verify shade-fbf --compact strips raw lines list while keeping line_count + output_ass
            import cv2
            fdir = td_p / "shade_frames"
            fdir.mkdir()
            img = np.full((80, 160, 3), 180, dtype=np.uint8)
            cv2.imwrite(str(fdir / "f_000.png"), img)
            cv2.imwrite(str(fdir / "f_001.png"), img)
            (fdir / "frames.json").write_text(json.dumps({
                "frames": [
                    {"frame_index_0based": 0, "pts_ms_rounded": 0, "file": "f_000.png"},
                    {"frame_index_0based": 1, "pts_ms_rounded": 42, "file": "f_001.png"},
                ]
            }), encoding="utf-8")
            shade_spec = td_p / "shade_spec.json"
            shade_spec.write_text(json.dumps({
                "frames_manifest": str(fdir / "frames.json"),
                "roi": [10, 10, 120, 40],
                "mode": "strip",
                "axis": "x",
                "bands": 4,
                "base_color_rgb": [220, 220, 220],
                "text": "ÁO",
            }), encoding="utf-8")
            shade_ass = td_p / "shade_out.ass"
            pshade = subprocess.run(
                [sys.executable, script, "shade-fbf", str(shade_spec), "--output-ass", str(shade_ass), "--compact"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(pshade.stdout.strip().splitlines()), 1)
            shade_json = json.loads(pshade.stdout)
            self.assertNotIn("lines", shade_json)
            self.assertGreaterEqual(shade_json["line_count"], 2)
            self.assertEqual(shade_json["output_ass"], str(shade_ass.resolve()))

            # Verify mesh-track CLI accepts --range
            pmt = subprocess.run(
                [
                    sys.executable, script, "mesh-track",
                    "--frames-dir", str(fdir), "--roi", "20,20,80,40",
                    "--grid", "3x3", "--range", "0", "1", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            mt_json = json.loads(pmt.stdout)
            self.assertEqual(mt_json["range"], [0, 1])

            # Optional libass render smoke test
            if ctypes.util.find_library("ass"):
                import libass_render
                renderer = libass_render.Renderer((1920, 1080), (1920, 1080), [])
                try:
                    renderer.load(out_bytes)
                    _, _ = renderer.render(50)
                finally:
                    renderer.close()

    def test_write_ass_output_strips_trailing_newlines_and_inserts_extradata_in_section(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fake_wrapped = [
                "Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:03_SURFACE,0,0,0,fold_open,{=1}=== Bottle (1) ===\n",
                "Dialogue: 0,0:00:00.00,0:00:00.04,Default,SURF:bottle.fill,0,0,0,,test\r\n",
                "Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:03_SURFACE,0,0,0,fold_close,{=2}=== /Bottle ===\n",
            ]
            fake_extra = [
                "Data: 1,_aegi_folddata,e0;1;1\n",
                "Data: 2,_aegi_folddata,e1;1;1\r\n",
            ]
            out_lines = td_p / "lines_only.ass"
            with mock.patch.object(
                surface_warp,
                "_wrap_ass_lines_with_fold",
                return_value=(fake_wrapped, fake_extra, "ass_organize_aegisub"),
            ):
                surface_warp._write_ass_output(
                    out_lines,
                    ["Dialogue: 0,0:00:00.00,0:00:00.04,Default,SURF:bottle.fill,0,0,0,,test"],
                    fold_title="Bottle",
                )
            txt = out_lines.read_text(encoding="utf-8")
            self.assertNotIn("\n\nData:", txt)
            ev_block, ed_block = txt.split("\n\n[Aegisub Extradata]\n")
            self.assertNotIn("\n\n", ev_block)
            self.assertNotIn("\n\n", ed_block.rstrip("\n"))

            # Verify fallback template append inserts inside [Aegisub Extradata] before [Fonts]
            tpl_p = td_p / "tpl_fonts.ass"
            tpl_p.write_text(
                "[Script Info]\nScriptType: v4.00+\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:01.00,Default,DLG:A,0,0,0,,Hi\n\n"
                "[Aegisub Extradata]\nData: 1,a-mo,e{}\n\n"
                "[Fonts]\nfontname: FakeFont.ttf\n",
                encoding="utf-8",
            )
            out_tpl = td_p / "out_tpl.ass"
            with mock.patch.dict(sys.modules, {"ass_organize": None}), mock.patch.object(
                surface_warp,
                "_wrap_ass_lines_with_fold",
                return_value=(fake_wrapped, fake_extra, "comment_only_fallback"),
            ):
                surface_warp._write_ass_output(
                    out_tpl,
                    ["Dialogue: 0,0:00:00.00,0:00:00.04,Default,SURF:bottle.fill,0,0,0,,test"],
                    template_ass=tpl_p,
                    fold_title="Bottle",
                )
            tpl_txt = out_tpl.read_text(encoding="utf-8")
            ed_pos = tpl_txt.index("[Aegisub Extradata]")
            data_pos = tpl_txt.index("_aegi_folddata")
            fonts_pos = tpl_txt.index("[Fonts]")
            self.assertLess(ed_pos, data_pos)
            self.assertLess(data_pos, fonts_pos)


class TestDenseMeshRibbonAndAutoRibbon(unittest.TestCase):
    def test_dense_mesh_catmull_rom_and_bilinear_accuracy(self):
        # 3x16 S-wave dense mesh in row-major [row=v][col=u]
        nu, nv = 16, 3
        grid = np.zeros((nv, nu, 2), dtype=float)
        for iv in range(nv):
            for iu in range(nu):
                x = 100.0 + iu * 40.0
                y = 200.0 + iv * 35.0 + 30.0 * math.sin(2.0 * math.pi * iu / (nu - 1))
                grid[iv, iu] = [x, y]

        # Exact node interpolation for both catmull_rom and bilinear
        for mode in ("catmull_rom", "bilinear"):
            for iv in (0, 1, 2):
                for iu in (0, 5, 10, 15):
                    px, py = surface_warp._eval_dense_mesh(iu / (nu - 1), iv / (nv - 1), grid, interp=mode)
                    self.assertAlmostEqual(px, grid[iv, iu, 0], delta=1e-6)
                    self.assertAlmostEqual(py, grid[iv, iu, 1], delta=1e-6)

        # Catmull-Rom mid-segment should smoothly follow S-wave peak better than flat linear chord
        spec = {
            "surface": "dense_mesh",
            "render_mode": "vector",
            "slug": "swave_banner",
            "drawing": "m 0 0 l 600 0 600 70 0 70 c",
            "grid_mesh": grid.tolist(),
            "interp": "catmull_rom",
            "max_curve_err": 0.8,
            "start_ms": 0,
            "end_ms": 80,
            "fps": 25.0,
        }
        res = surface_warp.project_surface_sequence(spec)
        self.assertEqual(res["surface"], "dense_mesh")
        self.assertEqual(res["event_count"], 2)
        self.assertIn(" b ", res["lines"][0])
        self.assertLessEqual(res["max_cmd_count"], 600)

    def test_ribbon_fbf_arc_length_and_height_regularization(self):
        # Deep U-curve with wild 2.5x height spike on right half (like Cut B sleeve/fold bug)
        nu = 25
        xs = np.linspace(200.0, 1000.0, nu)
        ys_c = 400.0 + 180.0 * np.sin(np.linspace(0.0, math.pi, nu))
        heights = np.full((nu,), 100.0, dtype=float)
        heights[15:20] = 250.0  # 2.5x balloon spike!
        top = np.stack([xs, ys_c - 0.5 * heights], axis=1)
        bot = np.stack([xs, ys_c + 0.5 * heights], axis=1)

        rtable = surface_warp._build_ribbon_table(
            {"top": top, "bottom": bot},
            height_mode="regularized",
            height_smooth=0.22,
            max_height_ratio=1.20,
            normal_mode="perpendicular",
        )
        # Strict height ratio cap guaranteed!
        h_ratio = float(np.max(rtable["height"]) / np.min(rtable["height"]))
        self.assertLessEqual(h_ratio, 1.20 + 1e-6)

        # Arc-length uniformity: equal Δs steps yield equal Euclidean arc-chord spacing
        L = rtable["length"]
        pts = [surface_warp._eval_ribbon_point(rtable, u * L, 0.0) for u in np.linspace(0.0, 1.0, 9)]
        dists = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(8)]
        cv_step = float(np.std(dists) / np.mean(dists))
        self.assertLess(cv_step, 0.03)

        # Test projection via ribbon_fbf preserves smooth non-ballooned height across a wide bar
        spec = {
            "surface": "ribbon_fbf",
            "render_mode": "vector",
            "drawing": "m 0 0 l 700 0 700 80 0 80 c",
            "ribbon_keyframes": [{"time_ms": 0, "top": top.tolist(), "bottom": bot.tolist()}],
            "height_mode": "regularized",
            "max_height_ratio": 1.20,
            "fit_mode": "stretch",
            "max_curve_err": 1.0,
            "frames": [{"frame_index": 0, "time_ms": 0, "end_ms": 42}],
        }
        res = surface_warp.project_surface_sequence(spec)
        self.assertEqual(res["event_count"], 1)
        self.assertIn(" b ", res["lines"][0])

    def test_unified_auto_chunking_preserves_holes_and_zero_uv_seam(self):
        # Build 6 synthetic letter-like squares along x=0..600 where letters 0 & 3 contain INNER HOLES!
        # Using a tight max_cmds_per_frame forces splitting across multiple events while keeping
        # each hole bound to its outer contour and every chunk warped by the exact same surface.
        parts = []
        for idx in range(6):
            x0 = idx * 110
            # Outer CW square
            parts.append(f"m {x0} 0 l {x0 + 80} 0 {x0 + 80} 80 {x0} 80 c")
            if idx in (0, 3):
                # Inner CCW hole inside outer square
                parts.append(f"m {x0 + 20} 20 l {x0 + 20} 60 {x0 + 60} 60 {x0 + 60} 20 c")
        drawing = " ".join(parts)

        comps = surface_warp._split_drawing_into_components(drawing, p_scale=1)
        # Must yield EXACTLY 6 components (holes merged with letters 0 & 3, NOT split into 8!)
        self.assertEqual(len(comps), 6)
        self.assertEqual(len([c for c in comps[0]["cmds"] if c["cmd"] == "m"]), 2)
        self.assertEqual(len([c for c in comps[3]["cmds"] if c["cmd"] == "m"]), 2)

        # Curved ribbon that forces adaptive subdivision > max_cmds_per_frame=35
        nu = 17
        xs = np.linspace(100.0, 900.0, nu)
        ys = 350.0 + 90.0 * np.sin(np.linspace(0.0, 2.0 * math.pi, nu))
        top = np.stack([xs, ys - 45.0], axis=1)
        bot = np.stack([xs, ys + 45.0], axis=1)

        spec_chunked = {
            "surface": "ribbon_fbf",
            "render_mode": "vector",
            "drawing": drawing,
            "ribbon_keyframes": [{"time_ms": 0, "top": top.tolist(), "bottom": bot.tolist()}],
            "height_mode": "constant",
            "fit_mode": "stretch",
            "max_curve_err": 0.4,
            "max_cmds_per_frame": 45,
            "auto_chunk": True,
            "frames": [{"frame_index": 0, "time_ms": 0, "end_ms": 100}],
        }
        spec_unified = dict(spec_chunked, max_cmds_per_frame=2000, auto_chunk=False)
        res_c = surface_warp.project_surface_sequence(spec_chunked)
        res_u = surface_warp.project_surface_sequence(spec_unified)

        self.assertGreater(res_c["event_count"], 1)
        self.assertEqual(res_c["chunked_frame_count"], 1)
        self.assertTrue(all(ev["cmd_count"] <= 45 for ev in res_c["events"]))
        # Every chunk's bounding box must sit inside the unified drawing's bounding box (zero UV jump/seam!)
        u_draw = res_u["lines"][0].split("}", 1)[1].split("{\\p0}", 1)[0]
        ub = surface_warp._compute_drawing_bbox(u_draw, p_scale=1)
        assert ub is not None
        for ev in res_c["events"]:
            c_draw = ev["ass_line"].split("}", 1)[1].split("{\\p0}", 1)[0]
            cb = surface_warp._compute_drawing_bbox(c_draw, p_scale=1)
            assert cb is not None
            self.assertGreaterEqual(cb[0], ub[0] - 0.5)
            self.assertGreaterEqual(cb[1], ub[1] - 0.5)
            self.assertLessEqual(cb[2], ub[2] + 0.5)
            self.assertLessEqual(cb[3], ub[3] + 0.5)

    def test_auto_ribbon_synthetic_cadence_dedup_paint_over_and_project_roundtrip(self):
        import cv2
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fdir = td_p / "frames"
            fdir.mkdir()
            W, H = 640, 360
            records = []
            # 9 frames with 3s anime cadence: 3 unique cloth shapes, each held 3 frames!
            for idx in range(9):
                shape_id = idx // 3
                img = np.full((H, W, 3), (120, 175, 220), dtype=np.uint8)  # warm sky background
                xs = np.linspace(80, 560, 40)
                phase = shape_id * 0.9
                ys_c = 180.0 + 35.0 * np.sin(np.linspace(0.0, 2.0 * math.pi, 40) + phase)
                half_h = np.full((40,), 42.0)
                half_h[28:34] = 72.0  # local sleeve/fold bump
                top_pts = np.stack([xs, ys_c - half_h], axis=1)
                bot_pts = np.stack([xs, ys_c + half_h], axis=1)
                poly = np.vstack([top_pts, bot_pts[::-1]]).astype(np.int32)
                cv2.fillPoly(img, [poly], (250, 250, 252))
                # Draw dark ink strokes strictly inside cloth
                for k in range(5, 35, 5):
                    pt1 = (int(xs[k]), int(ys_c[k] - 12))
                    pt2 = (int(xs[k] + 10), int(ys_c[k] + 12))
                    cv2.line(img, pt1, pt2, (40, 40, 45), 4)
                fp = fdir / f"f_{idx:03d}.png"
                cv2.imwrite(str(fp), img)
                records.append({"frame_index_0based": idx, "pts_ms_rounded": idx * 42, "file": fp.name})

            manifest = fdir / "frames.json"
            manifest.write_text(json.dumps({"frames": records}), encoding="utf-8")

            out_json = td_p / "auto_ribbon.json"
            qa_png = td_p / "qa_sheet.png"
            patch_ass = td_p / "patch.ass"
            script = str(SCRIPTS_DIR / "surface_warp.py")

            # Verify --schema works for auto-ribbon
            ps = subprocess.run([sys.executable, script, "auto-ribbon", "--schema", "--compact"], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(ps.stdout)["output_schema"], "ass-studio.auto-ribbon.v1")

            proc = subprocess.run(
                [
                    sys.executable, script, "auto-ribbon",
                    "--frames-dir", str(fdir), "--frames-json", str(manifest),
                    "--range", "0", "8", "--roi", "40,40,560,280",
                    "--mask-mode", "auto", "--cols", "20",
                    "--height-mode", "regularized", "--max-height-ratio", "1.20",
                    "--paint-over", "--paint-over-ass", str(patch_ass),
                    "--qa-sheet", str(qa_png),
                    "--output", str(out_json),
                    "--slug", "synth_towel", "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            summary = json.loads(proc.stdout.strip())
            self.assertEqual(summary["schema"], "ass-studio.auto-ribbon.v1")
            self.assertEqual(summary["metrics"]["raw_frame_count"], 9)
            self.assertEqual(summary["metrics"]["unique_frame_count"], 3)
            self.assertEqual(summary["metrics"]["detected_cadence_median"], 3.0)
            self.assertLessEqual(summary["metrics"]["max_height_ratio_reg"], 1.20 + 1e-3)
            self.assertEqual(summary["metrics"]["empty_frame_count"], 0)
            self.assertTrue(out_json.is_file())
            self.assertTrue(qa_png.is_file())
            self.assertTrue(patch_ass.is_file())
            self.assertGreater(summary["paint_over"]["line_count"], 0)

            # Verify direct round-trip into project --surface ribbon_fbf via ribbon_json
            proj_spec = {
                "surface": "ribbon_fbf",
                "render_mode": "vector",
                "slug": "synth_towel",
                "drawing": "m 0 0 l 400 0 400 40 0 40 c",
                "ribbon_json": str(out_json),
                "fit_mode": "fit",
                "max_curve_err": 1.0,
            }
            proj_res = surface_warp.project_surface_sequence(proj_spec)
            self.assertEqual(proj_res["event_count"], 3)
            # Default timing_mode="midpoint": frame transitions snap to 10ms centisecond midpoints
            self.assertEqual(proj_res["events"][0]["time_ms"], 0)
            self.assertEqual(proj_res["events"][0]["end_ms"], 100)  # round(0.5*(84+126)/10)*10
            self.assertEqual(proj_res["events"][1]["time_ms"], 100)
            self.assertEqual(proj_res["events"][2]["time_ms"], 230)  # round(0.5*(210+252)/10)*10
            self.assertEqual(proj_res["events"][2]["end_ms"], 380)   # round((336+42)/10)*10
            ar_doc = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(ar_doc["extract_mode"], "medial")
            self.assertEqual(ar_doc["timing_mode"], "midpoint")
            self.assertEqual(ar_doc["frames"][0]["pts_ms"], 0)
            self.assertEqual(ar_doc["frames"][1]["pts_ms"], 126)
            self.assertEqual(ar_doc["frames"][2]["pts_ms"], 252)

    def test_auto_ribbon_medial_deep_u_shape_vs_columns(self):
        import cv2
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fdir = td_p / "frames"
            fdir.mkdir()
            W, H = 800, 600
            # Synthetic deep U-shaped cloth banner: semicircle arc from -80° to +80°
            # Outer radius 300, inner radius 210 (thickness 90px) -> vertical columns near
            # the two upward arms slice the tilted ends and shoot outside the U-mask!
            cx, cy = 400.0, 170.0
            r_in, r_out = 210.0, 300.0
            angles = np.linspace(math.radians(170.0), math.radians(10.0), 80)  # left arm -> belly -> right arm
            outer = np.stack([cx + r_out * np.cos(angles), cy + r_out * np.sin(angles)], axis=1)
            inner = np.stack([cx + r_in * np.cos(angles[::-1]), cy + r_in * np.sin(angles[::-1])], axis=1)
            poly = np.vstack([outer, inner]).astype(np.int32)
            img = np.full((H, W, 3), (120, 180, 230), dtype=np.uint8)
            cv2.fillPoly(img, [poly], (252, 252, 253))
            mask = np.zeros((H, W), dtype=np.uint8)
            cv2.fillPoly(mask, [poly], 1)
            fp = fdir / "f_000.png"
            cv2.imwrite(str(fp), img)
            (fdir / "frames.json").write_text(
                json.dumps({"frames": [{"frame_index_0based": 0, "pts_ms_rounded": 0, "file": fp.name}]}),
                encoding="utf-8",
            )

            res_med = surface_warp.run_auto_ribbon(
                frames_dir=fdir, roi=(40, 60, 720, 480),
                mask_mode="bright-cloth", extract_mode="medial",
                trim_ends=0.05, cols=24, max_height_ratio=1.20,
            )
            self.assertEqual(res_med["metrics"]["empty_frame_count"], 0)
            ctr = np.asarray(res_med["frames"][0]["centerline"], dtype=float)
            top = np.asarray(res_med["frames"][0]["top"], dtype=float)
            bot = np.asarray(res_med["frames"][0]["bottom"], dtype=float)
            # 100% of medial centerline points must lie strictly inside the U-mask
            inside = [
                bool(mask[max(0, min(H - 1, int(round(y)))), max(0, min(W - 1, int(round(x))))] > 0)
                for x, y in ctr
            ]
            self.assertTrue(all(inside), f"Medial centerline left U-mask: {sum(inside)}/{len(inside)} inside")
            # Must curve UP toward both arms (endpoints markedly higher than belly center)
            y_left, y_mid, y_right = float(ctr[0, 1]), float(ctr[len(ctr) // 2, 1]), float(ctr[-1, 1])
            self.assertLess(y_left, y_mid - 120.0)
            self.assertLess(y_right, y_mid - 120.0)
            # Left arm must be to the left of right arm (L->R oriented)
            self.assertLess(float(ctr[0, 0]), float(ctr[-1, 0]) - 300.0)
            # Top curve lies inside inner concavity (closer to arc center than bottom curve)
            r_top_mid = math.hypot(float(top[len(top) // 2, 0] - cx), float(top[len(top) // 2, 1] - cy))
            r_bot_mid = math.hypot(float(bot[len(bot) // 2, 0] - cx), float(bot[len(bot) // 2, 1] - cy))
            self.assertLess(r_top_mid, r_bot_mid - 50.0)

            # Compare radial accuracy against true concentric arc radii (r_in=210, r_out=300)
            r_top_err_med = float(np.max(np.abs(np.linalg.norm(top - [cx, cy], axis=1) - r_in)))
            r_bot_err_med = float(np.max(np.abs(np.linalg.norm(bot - [cx, cy], axis=1) - r_out)))
            self.assertLess(r_top_err_med, 6.0)
            self.assertLess(r_bot_err_med, 6.0)
            self.assertLess(res_med["metrics"]["max_height_ratio_raw"], 1.10)

            # Contrast with legacy columns mode: vertical slicing blows out radial & thickness accuracy
            res_col = surface_warp.run_auto_ribbon(
                frames_dir=fdir, roi=(40, 60, 720, 480),
                mask_mode="bright-cloth", extract_mode="columns",
                cols=24, max_height_ratio=1.20,
            )
            top_col = np.asarray(res_col["frames"][0]["top"], dtype=float)
            r_top_err_col = float(np.max(np.abs(np.linalg.norm(top_col - [cx, cy], axis=1) - r_in)))
            self.assertGreater(r_top_err_col, 25.0)
            self.assertGreater(res_col["metrics"]["max_height_ratio_raw"], 1.50)

    def test_auto_ribbon_midpoint_timing_23976fps(self):
        # Exact 24000/1001 fps PTS where floor(pts_ms/10) landed 10ms late on f111 & f117
        fps = 24000.0 / 1001.0
        recs = [
            {"frame_index": i, "time_ms": int(round(i * 1000.0 / fps)), "end_ms": int(round((i + 1) * 1000.0 / fps))}
            for i in range(120)
        ]
        # Verify raw rounded PTS for f111=4630 (>4629.625) and f117=4880 (>4879.875)
        self.assertEqual(recs[111]["time_ms"], 4630)
        self.assertEqual(recs[117]["time_ms"], 4880)
        b111 = surface_warp._midpoint_boundary_ms(recs[110]["time_ms"], recs[111]["time_ms"])
        b117 = surface_warp._midpoint_boundary_ms(recs[116]["time_ms"], recs[117]["time_ms"])
        self.assertEqual(b111, 4610)
        self.assertEqual(b117, 4860)
        self.assertEqual(surface_warp._format_ass_time(b111), "0:00:04.61")
        self.assertEqual(surface_warp._format_ass_time(b117), "0:00:04.86")
        # Boundary must sit strictly between prev real PTS and current real PTS
        for fi, bnd in ((39, surface_warp._midpoint_boundary_ms(recs[38]["time_ms"], recs[39]["time_ms"])), (111, b111), (117, b117)):
            self.assertGreater(float(bnd), (fi - 1) * 1000.0 / fps)
            self.assertLessEqual(float(bnd), fi * 1000.0 / fps)

        # Verify _resolve_frame_schedule(timing_mode="midpoint") with a frames.json manifest
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            manifest = td_p / "frames.json"
            manifest.write_text(
                json.dumps({
                    "frames": [
                        {"frame_index_0based": i, "pts_ms_rounded": int(round(i * 1000.0 / fps)), "file": f"f_{i:03d}.png"}
                        for i in range(119)
                    ]
                }),
                encoding="utf-8",
            )
            sched = surface_warp._resolve_frame_schedule({"frames_manifest": str(manifest), "fps": fps, "timing_mode": "midpoint"})
            self.assertEqual(sched[0]["time_ms"], 0)
            self.assertEqual(sched[111]["time_ms"], 4610)
            self.assertEqual(sched[117]["time_ms"], 4860)

    def test_adhere_mls_rigid_preserves_distances_and_angles(self):
        # 1. Exact rigid transform invariance: R(35 deg) * p + t
        src = np.array([[100.0, 100.0], [300.0, 100.0], [300.0, 200.0], [100.0, 200.0]])
        theta = math.radians(35.0)
        rot = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
        trans = np.array([150.0, -40.0])
        dst_rigid = (src @ rot.T) + trans
        for qpt in ([150.0, 130.0], [220.0, 170.0], [200.0, 150.0]):
            expected = (np.asarray(qpt) @ rot.T) + trans
            got = np.asarray(surface_warp._mls_warp_point(qpt, src, dst_rigid, mode="rigid"))
            np.testing.assert_allclose(got, expected, atol=1e-6)

        # 2. Control-point interpolation accuracy
        dst_stretch = np.array([[100.0, 100.0], [500.0, 100.0], [500.0, 200.0], [100.0, 200.0]])
        for pi, qi in zip(src, dst_stretch):
            got_i = np.asarray(surface_warp._mls_warp_point(pi, src, dst_stretch, mode="rigid"))
            np.testing.assert_allclose(got_i, qi, atol=1e-6)

        # 3. Rigid vs Similarity under uniform 2x scale + rotation:
        #    Rigid keeps distance from weighted centroid ||f_r(v) - q*|| == ||v - p*||;
        #    Similarity scales it by exact factor 2.0.
        dst_sim = (src @ (2.0 * rot.T)) + trans
        v_test = np.array([210.0, 145.0])
        diff = src - v_test
        w = 1.0 / (np.sum(diff * diff, axis=1) + 1e-12)
        p_star = np.sum(w[:, None] * src, axis=0) / np.sum(w)
        q_star_sim = np.sum(w[:, None] * dst_sim, axis=0) / np.sum(w)
        fr_pt = np.asarray(surface_warp._mls_warp_point(v_test, src, dst_sim, mode="rigid"))
        fs_pt = np.asarray(surface_warp._mls_warp_point(v_test, src, dst_sim, mode="similarity"))
        self.assertAlmostEqual(
            float(np.linalg.norm(fr_pt - q_star_sim)),
            float(np.linalg.norm(v_test - p_star)),
            places=5,
        )
        self.assertAlmostEqual(
            float(np.linalg.norm(fs_pt - q_star_sim)),
            2.0 * float(np.linalg.norm(v_test - p_star)),
            places=5,
        )

        # 4. End-to-end adhere_surface_sequence(mode="mls_rigid")
        spec = {
            "mode": "mls_rigid",
            "slug": "mls_cloth",
            "drawing": "m 0 0 l 100 0 100 40 0 40 c",
            "roi": [100, 100, 200, 100],
            "src_points": src.tolist(),
            "frames": [
                {"frame_index": 0, "time_ms": 0, "end_ms": 42, "dst_points": src.tolist()},
                {"frame_index": 1, "time_ms": 42, "end_ms": 84, "dst_points": dst_rigid.tolist()},
            ],
            "fit_mode": "fit",
            "max_curve_err": 1.0,
        }
        res = surface_warp.adhere_surface_sequence(spec)
        self.assertEqual(res["schema"], "ass-studio.surface-adhere.v1")
        self.assertEqual(res["mode"], "mls_rigid")
        self.assertEqual(res["event_count"], 2)
        self.assertNotEqual(res["lines"][0], res["lines"][1])
        self.assertIn("SURF:mls_cloth.fill", res["lines"][0])

    def test_adhere_delaunay_affine_reproduction_occlusion_and_numpy_fallback(self):
        # 3x3 regular grid tests co-circular tie breaking in pure-NumPy Bowyer-Watson
        xs = [100.0, 200.0, 300.0]
        ys = [100.0, 200.0, 300.0]
        src = np.array([[x, y] for y in ys for x in xs], dtype=float)
        # Known non-trivial affine transform A * p + t
        aff = np.array([[1.15, -0.25], [0.20, 0.90]], dtype=float)
        trans = np.array([45.0, -18.0], dtype=float)
        dst = (src @ aff.T) + trans

        # Verify BOTH scipy (if installed) and pure-NumPy Bowyer-Watson fallback
        tris_scipy, backend_s = surface_warp._build_delaunay_triangles(src, use_scipy=True)
        tris_np, backend_n = surface_warp._build_delaunay_triangles(src, use_scipy=False)
        self.assertEqual(backend_n, "numpy_bowyer_watson")
        self.assertEqual(tris_np.shape[0], 8)  # 3x3 grid = 4 quads = 8 triangles
        if backend_s == "scipy":
            self.assertEqual(tris_scipy.shape[0], 8)

        # Exact affine reproduction for interior points & smooth bounded fallback outside hull
        for tris in (tris_scipy, tris_np):
            for pt in ([137.0, 163.0], [250.0, 225.0], [180.0, 275.0], [200.0, 200.0]):
                expected = (np.asarray(pt) @ aff.T) + trans
                got, occ = surface_warp._delaunay_warp_point(pt, src, dst, tris)
                self.assertFalse(occ)
                np.testing.assert_allclose(got, expected, atol=1e-6)
            # Slightly outside hull: must stay finite and bounded (clamped barycentric on hull edge)
            out_pt, _ = surface_warp._delaunay_warp_point([305.0, 150.0], src, dst, tris)
            self.assertTrue(all(math.isfinite(v) for v in out_pt))
            expected_edge = (np.array([300.0, 150.0]) @ aff.T) + trans
            np.testing.assert_allclose(out_pt, expected_edge, atol=1e-5)

        # Visibility occlusion guard: mark center vertex (index 4) invisible -> skips 4-6 incident triangles
        # and reports occluded_vertex_ratio > 0 with NO cross-fold rubber stretching from occluded vertex
        dst_wild = dst.copy()
        dst_wild[4] = [9999.0, -9999.0]  # occluded garbage spike must NEVER affect warped points!
        vis_occ = [1, 1, 1, 1, 0, 1, 1, 1, 1]
        spec = {
            "mode": "delaunay",
            "use_scipy": False,
            "slug": "dl_cloth",
            "drawing": "m 0 0 l 120 0 120 120 0 120 c",
            "roi": [120, 120, 160, 160],
            "src_points": src.tolist(),
            "frames": [
                {"frame_index": 0, "time_ms": 0, "end_ms": 42, "dst_points": dst.tolist(), "visibility": [1] * 9},
                {"frame_index": 1, "time_ms": 42, "end_ms": 84, "dst_points": dst_wild.tolist(), "visibility": vis_occ},
            ],
            "fit_mode": "fit",
            "max_curve_err": 1.0,
        }
        res = surface_warp.adhere_surface_sequence(spec)
        self.assertEqual(res["schema"], "ass-studio.surface-adhere.v1")
        self.assertEqual(res["mode"], "delaunay")
        self.assertEqual(res["event_count"], 2)
        self.assertIn("SURF:dl_cloth.fill", res["lines"][0])
        self.assertEqual(res["delaunay_stats"]["backend"], "numpy_bowyer_watson")
        self.assertLess(res["events"][1]["visible_triangles"], res["events"][0]["visible_triangles"])
        # Confirm no garbage coordinates leaked from occluded vertex 4
        self.assertNotIn("9999", res["lines"][1])
        self.assertNotIn("-9999", res["lines"][1])
        self.assertGreaterEqual(res["delaunay_stats"]["occluded_vertex_ratio"], 0.0)

    def test_project_depth_mesh_hemisphere_culling_and_oklab_shading(self):
        # Synthetic front-facing hemisphere ass-studio.surface-depth.v1 JSON
        # Convention: toward_camera_pos_z (nz > 0 toward camera)
        nv, nu = 15, 25
        radius = 200.0
        cx, cy = 960.0, 540.0
        pts_2d = np.zeros((nv, nu, 2), dtype=float)
        normals = np.zeros((nv, nu, 3), dtype=float)
        for iv in range(nv):
            lat = -0.35 + (iv / (nv - 1)) * 0.70
            for iu in range(nu):
                # Sweep longitude from -88 deg to +88 deg so extreme flanks graze nz < 0.10
                lon = math.radians(-88.0 + (iu / (nu - 1)) * 176.0)
                nx = math.cos(lat) * math.sin(lon)
                ny = math.sin(lat)
                nz = math.cos(lat) * math.cos(lon)
                pts_2d[iv, iu] = [cx + radius * nx, cy + radius * ny]
                normals[iv, iu] = [nx, ny, nz]

        depth_doc = {
            "schema": "ass-studio.surface-depth.v1",
            "normal_convention": "toward_camera_pos_z",
            "backend": "external_depth_png",
            "video_width": 1920,
            "video_height": 1080,
            "play_res_x": 1920,
            "play_res_y": 1080,
            "intrinsics": {"fx": 1200.0, "fy": 1200.0, "cx": 960.0, "cy": 540.0},
            "grid_shape": [nv, nu],
            "roi": [760, 340, 400, 400],
            "frames": [
                {
                    "frame_index": 0,
                    "time_ms": 0,
                    "end_ms": 42,
                    "pts_2d": pts_2d.tolist(),
                    "normals": normals.tolist(),
                    "visibility": np.ones((nv, nu), dtype=float).tolist(),
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            dj = Path(td) / "depth.json"
            dj.write_text(json.dumps(depth_doc), encoding="utf-8")

            # 1. per-char mode with directional light from the RIGHT (+x) + normal culling
            res_pc = surface_warp.project_surface_sequence({
                "surface": "depth_mesh",
                "render_mode": "per-char",
                "depth_json": str(dj),
                "text": "ABCDEFGHIJK",
                "u_range": [0.0, 1.0],
                "v_range": [0.4, 0.6],
                "normal_cull_cos": 0.25,
                "shading": True,
                "light_dir": [0.85, 0.0, 0.52],
                "ambient": 0.25,
                "base_color_rgb": [240, 240, 240],
                "slug": "dm_hemi",
            })
            self.assertEqual(res_pc["surface"], "depth_mesh")
            self.assertGreater(res_pc["culled_count"], 0)  # edge chars culled at grazing angle
            self.assertGreater(len(res_pc["events"]), 3)
            # Rightmost lit char must have higher Lambertian value & distinct \1c from leftmost char
            left_ev = min(res_pc["events"], key=lambda e: e["pos"][0])
            right_ev = max(res_pc["events"], key=lambda e: e["pos"][0])
            self.assertGreater(right_ev["lambert"], left_ev["lambert"])
            self.assertIn("\\1c&H", left_ev["ass_line"])
            self.assertIn("\\1c&H", right_ev["ass_line"])
            self.assertNotEqual(
                left_ev["ass_line"].split("\\1c")[1][:9],
                right_ev["ass_line"].split("\\1c")[1][:9],
            )

            # 2. Vector mode with 3 separate horizontal contours -> center kept, shaded differently
            multi_box = (
                "m -180 -20 l -140 -20 -140 20 -180 20 "
                "m -20 -20 l 20 -20 20 20 -20 20 "
                "m 140 -20 l 180 -20 180 20 140 20"
            )
            res_vec = surface_warp.project_surface_sequence({
                "surface": "depth_mesh",
                "render_mode": "vector",
                "depth_frames": depth_doc["frames"],
                "drawing": multi_box,
                "u_range": [0.02, 0.98],
                "v_range": [0.35, 0.65],
                "normal_cull_cos": 0.10,
                "shading": True,
                "light_dir": [0.85, 0.0, 0.52],
                "ambient": 0.25,
                "base_color_rgb": [240, 240, 240],
                "slug": "dm_vec",
            })
            self.assertEqual(res_vec["event_count"], 3)
            self.assertGreater(res_vec["events"][2]["lambert"], res_vec["events"][0]["lambert"])

            # 3. Direct local CPU depth_png convenience mode (synthetic 16-bit hemisphere Z-depth)
            import cv2
            h_png, w_png = 200, 200
            yg, xg = np.mgrid[0:h_png, 0:w_png]
            dx_n = (xg - 100.0) / 70.0
            dy_n = (yg - 100.0) / 70.0
            r2 = dx_n * dx_n + dy_n * dy_n
            # Hemisphere bulge toward camera -> smaller Z at center, larger Z outward
            z_hemi = np.where(r2 < 1.0, 120.0 - 50.0 * np.sqrt(np.maximum(0.0, 1.0 - r2)), 120.0)
            z_u16 = np.clip((z_hemi / 200.0) * 65535.0, 0, 65535).astype(np.uint16)
            dp = Path(td) / "hemi_depth.png"
            cv2.imwrite(str(dp), z_u16)
            res_png = surface_warp.project_surface_sequence({
                "surface": "depth_mesh",
                "render_mode": "per-char",
                "depth_png": str(dp),
                "depth_scale": 200.0,
                "fx": 160.0,
                "fy": 160.0,
                "roi": [30, 30, 140, 140],
                "text": "ABCDE",
                "shading": True,
                "light_dir": [0.8, 0.0, 0.6],
                "frames": [{"frame_index": 0, "time_ms": 0, "end_ms": 42}],
                "slug": "dm_png",
            })
            self.assertEqual(res_png["event_count"], 5)
            # Apex char near center should face almost directly toward camera (nz > 0.9)
            mid_ev = res_png["events"][2]
            self.assertGreater(mid_ev["nz_cam"], 0.90)
            # Right flank should have stronger shading under +x light than left flank
            self.assertGreater(res_png["events"][-1]["lambert"], res_png["events"][0]["lambert"])

    def test_auto_ribbon_sparkle_bridge_guard_and_qa_header_strip(self):
        import cv2
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            fdir.mkdir()
            h, w = 260, 420
            # Build 3 frames of a clean horizontal white cloth ribbon at y=[140..200]
            # Frame 1 adds a bright sky blob at y=[0..35] connected by a 2px vertical sparkle bridge!
            recs = []
            for i in range(3):
                img = np.full((h, w, 3), 25, dtype=np.uint8)
                # Slightly shift x per frame so cadence dedup keeps all 3 unique
                x0, x1 = 40 + i * 6, 360 + i * 6
                cv2.rectangle(img, (x0, 140), (x1, 200), (242, 242, 242), -1)
                if i == 1:
                    # Bright sky blob touching y=0..35
                    cv2.rectangle(img, (170, 0), (235, 35), (245, 245, 245), -1)
                    # Thin 2px vertical sparkle bridge connecting ribbon (y=140) to sky blob (y=35)
                    cv2.rectangle(img, (200, 35), (201, 140), (245, 245, 245), -1)
                fp = fdir / f"frame_{i:06d}.png"
                cv2.imwrite(str(fp), img)
                recs.append({"frame_index_0based": i, "pts_ms_rounded": i * 42, "file": str(fp)})

            manifest = fdir / "frames.json"
            manifest.write_text(json.dumps({"frames": recs}), encoding="utf-8")
            qa_png = Path(td) / "qa.png"

            res = surface_warp.run_auto_ribbon(
                frames_dir=fdir,
                frames_json=manifest,
                roi=(0, 0, w, h),
                mask_mode="bright-cloth",
                extract_mode="medial",
                bridge_open_px=5,
                cols=16,
                cloth_lum_min=200,
                cloth_sat_max=15,
                qa_sheet=qa_png,
                force=True,
            )
            self.assertEqual(res["metrics"]["unique_frame_count"], 3)
            # Frame 1 medial spine MUST stay inside the ribbon [140..200], zero spike to y=10..35!
            f1 = res["frames"][1]
            ys_ctr = [p[1] for p in f1["centerline"]]
            self.assertGreater(min(ys_ctr), 145.0)
            self.assertLess(max(ys_ctr), 195.0)
            # QA sheet must add dedicated black header strip ABOVE each tile (height > tile height)
            qa_img = cv2.imread(str(qa_png))
            self.assertIsNotNone(qa_img)
            self.assertEqual(res["qa_sheet"]["header_height_px"], 38)
            tile_w = 320
            expected_tile_h = max(90, int(round(tile_w * h / float(w))))
            self.assertEqual(qa_img.shape[0], expected_tile_h + 38)


    def test_diagnose_runs_without_importlib_nameerror(self):
        """Regression guard: surface_warp_diagnose must import importlib.util before find_spec('cv2')."""
        import cv2
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            fdir.mkdir()
            recs = []
            for i in range(6):
                img = np.full((180, 320, 3), (40, 80, 120), dtype=np.uint8)
                shift = (i // 2) * 10
                cv2.rectangle(img, (40 + shift, 60), (240 + shift, 120), (245, 245, 245), -1)
                cv2.putText(img, "TEST", (80 + shift, 102), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
                fp = fdir / f"frame_{i:06d}.png"
                cv2.imwrite(str(fp), img)
                recs.append({"frame_index_0based": i, "pts_ms_rounded": i * 42, "file": str(fp)})
            manifest = fdir / "frames.json"
            manifest.write_text(json.dumps({"frames": recs}), encoding="utf-8")

            diag = surface_warp.run_diagnose_surface(
                frames_dir=fdir,
                frames_json=manifest,
                roi=(20, 30, 280, 120),
            )
            self.assertEqual(diag["schema"], "ass-studio.surface-diagnose.v1")
            self.assertIn("tier", diag["routing"])
            self.assertIn("nonrigid_residual_px", diag["metrics"])

    def test_auto_ribbon_deformation_metrics_and_collapse_gate(self):
        """Verify bend_ratio/sag_depth metrics and FAIL quality gate on frame collapse."""
        import cv2
        import numpy as np

        # 1. Direct quality gate check on collapsed_frame_count
        gate_fail = surface_warp.evaluate_surface_quality_gate({
            "collapsed_frame_count": 2,
            "collapsed_frames": [39, 69],
            "arc_len_min_ratio": 0.42,
            "height_min_ratio": 0.48,
        })
        self.assertEqual(gate_fail["status"], "FAIL")
        self.assertTrue(any(i["code"] == "ribbon_frame_collapse" for i in gate_fail["issues"]))

        # 2. Curved U-ribbon produces bend_ratio > 1.15 and sag_depth_max_px > 25
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            fdir.mkdir()
            w, h = 400, 260
            recs = []
            for i in range(3):
                img = np.full((h, w, 3), (45, 75, 115), dtype=np.uint8)
                xs = np.linspace(50, 350, 40)
                amp = 75.0 if i == 1 else 5.0
                ys = 90.0 + amp * np.sin(np.pi * (xs - 50.0) / 300.0)
                pts = np.stack([xs, ys], axis=1).astype(np.int32)
                cv2.polylines(img, [pts], False, (248, 248, 248), 36, cv2.LINE_AA)
                fp = fdir / f"frame_{i:06d}.png"
                cv2.imwrite(str(fp), img)
                recs.append({"frame_index_0based": i, "pts_ms_rounded": i * 42, "file": str(fp)})
            manifest = fdir / "frames.json"
            manifest.write_text(json.dumps({"frames": recs}), encoding="utf-8")

            res = surface_warp.run_auto_ribbon(
                frames_dir=fdir,
                frames_json=manifest,
                roi=(0, 0, w, h),
                mask_mode="bright-cloth",
                extract_mode="medial",
                cols=16,
                force=True,
            )
            self.assertGreater(res["metrics"]["bend_ratio_max"], 1.10)
            self.assertGreater(res["metrics"]["sag_depth_max_px"], 25.0)
            self.assertEqual(res["metrics"]["collapsed_frame_count"], 0)
            self.assertEqual(res["quality_gate"]["status"], "PASS")

    def test_expand_cloth_mask_for_paint_decoupled_from_strict_geometry(self):
        """Soft-shaded fold is added to paint-over mask without mutating strict geometry mask."""
        import numpy as np
        import surface_warp_ribbon as swr

        h, w = 160, 260
        img = np.full((h, w, 3), (80, 120, 160), dtype=np.uint8)
        # Main bright white cloth (lum=245, sat=0)
        img[40:120, 80:220] = (245, 245, 245)
        # Adjacent soft-shaded fold on left (lum=188, sat=2)
        img[40:120, 50:80] = (188, 188, 190)

        strict_m, _ = swr._extract_bright_cloth_mask(img, (0, 0, w, h), lum_min=205.0, sat_max=12.0)
        paint_m = swr._expand_cloth_mask_for_paint(img, (0, 0, w, h), strict_m, lum_min=205.0, sat_max=12.0)

        # Strict geometry mask should exclude the shaded fold (x=55..75)
        self.assertLess(float(strict_m[50:110, 55:75].mean()), 0.15)
        # Paint-over mask should cover the shaded fold while preserving strict_m unchanged
        self.assertGreater(float(paint_m[50:110, 55:75].mean()), 0.85)
        self.assertLess(float(strict_m[50:110, 55:75].mean()), 0.15)

    def test_diagnose_aspect_ratio_guard_prevents_2d_panel_ribbon_misroute(self):
        """Compact 2D white panel (aspect ratio ~1.25 < 2.0) must NOT auto-route to ribbon_fbf."""
        import surface_warp_diagnose as swd

        rec_card = swd._recommend_surface_strategy(
            {
                "bright_cloth_ratio": 0.50,
                "bright_cloth_aspect_ratio": 1.25,
                "nonrigid_residual_px": 18.0,
                "max_motion_px": 40.0,
                "flat_cel_ratio": 0.90,
                "texture_density": 0.015,
            },
            surface_hint="auto",
        )
        self.assertEqual(rec_card["tier"], "severe_nonrigid")

        rec_ribbon = swd._recommend_surface_strategy(
            {
                "bright_cloth_ratio": 0.25,
                "bright_cloth_aspect_ratio": 2.8,
                "nonrigid_residual_px": 16.0,
                "max_motion_px": 35.0,
                "flat_cel_ratio": 0.85,
                "texture_density": 0.02,
            },
            surface_hint="auto",
        )
        self.assertEqual(rec_ribbon["tier"], "ribbon_fbf")

    def test_text_to_ass_shape_multiline_newline_stacking(self):
        r"""motion_studio.text_to_ass_shape splits on \N and stacks lines vertically."""
        import motion_studio as ms

        font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if not Path(font_path).is_file():
            self.skipTest("DejaVuSans-Bold.ttf not installed")
        one = ms.text_to_ass_shape("Kei", font_path, fontsize=48.0, normalize_origin=True)
        two = ms.text_to_ass_shape(r"Hội trưởng\NKei", font_path, fontsize=48.0, normalize_origin=True)
        self.assertGreater(two["bbox_size_px"][1], one["bbox_size_px"][1] * 1.8)

    def test_paint_over_catches_dark_colored_maroon_ink(self):
        """_make_crease_preserving_paint_over erases dark maroon ink (sat ~54) on off-white card."""
        import numpy as np
        import surface_warp_ribbon as swr

        img = np.full((160, 240, 3), (230, 228, 242), dtype=np.uint8)
        # Maroon stroke block inside card (BGR = 34, 30, 84 -> lum=49, sat=54)
        img[60:100, 90:150] = (34, 30, 84)
        mask = np.ones((160, 240), dtype=np.uint8)
        lines, poly_cnt, _ = swr._make_crease_preserving_paint_over(
            img, (0, 0, 240, 160), mask, t0=0, t1=42, actor="SURF:test.patch",
            ink_lum_max=145.0, ink_sat_max=35.0,
        )
        self.assertGreaterEqual(poly_cnt, 1)
        self.assertGreaterEqual(len(lines), 1)

if __name__ == "__main__":
    unittest.main()
