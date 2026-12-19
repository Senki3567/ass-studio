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
        base_grid = [[[i * 50.0, j * 30.0] for j in range(4)] for i in range(4)]
        bent_grid = [[[i * 50.0, j * 30.0 + (25.0 if i in (1, 2) else 0.0)] for j in range(4)] for i in range(4)]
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

            # Check displacement tracked (+12, +4) across 4 steps
            p0 = rep_lk["frames"][0]["dst_points"][5]
            p4 = rep_lk["frames"][4]["dst_points"][5]
            self.assertAlmostEqual(p4[0] - p0[0], 12.0, delta=2.0)
            self.assertAlmostEqual(p4[1] - p0[1], 4.0, delta=2.0)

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
            self.assertEqual(json.loads(ps.stdout)["schema"], "ass-studio.cli-schema.v1")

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


if __name__ == "__main__":
    unittest.main()
