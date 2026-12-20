#!/usr/bin/env python3
"""Regression tests for P0/P1/P2 complex-surface upgrades (pure-Python + optional NumPy)."""
from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
WORKERS_DIR = SCRIPTS_DIR / "colab_workers"

for p in (str(SCRIPTS_DIR), str(WORKERS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import ass_studio_mcp as mcp_mod
import mesh_track_roto_worker as mtr_worker
import ocr_sr_sign_scan_worker as ocr_worker
import surface_depth_worker as sd_worker
import surface_warp as sw

HAS_NUMPY = importlib.util.find_spec("numpy") is not None


def _run_py(script: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestSchneiderBezierRefit(unittest.TestCase):
    """P0: Pure-Python Schneider (1990) post-warp cubic Bezier refitter."""

    def test_smooth_cubic_arc_compresses_within_tolerance(self) -> None:
        # Sample 41 points along a known cubic Bezier curve
        p0 = (0.0, 0.0)
        p1 = (40.0, 90.0)
        p2 = (120.0, 90.0)
        p3 = (160.0, 0.0)
        pts = []
        for i in range(41):
            t = i / 40.0
            mt = 1.0 - t
            x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
            y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
            pts.append([x, y])

        cubics = sw._fit_cubic_bezier_schneider(pts, max_err=0.6, cusp_angle_deg=35.0)
        self.assertGreaterEqual(len(cubics), 1)
        self.assertLessEqual(len(cubics), 3, f"Expected <=3 cubics for smooth arc, got {len(cubics)}")
        # Endpoints must match exactly
        self.assertAlmostEqual(cubics[0][0][0], p0[0], places=3)
        self.assertAlmostEqual(cubics[0][0][1], p0[1], places=3)
        self.assertAlmostEqual(cubics[-1][3][0], p3[0], places=3)
        self.assertAlmostEqual(cubics[-1][3][1], p3[1], places=3)

    def test_sharp_corner_cusp_is_preserved(self) -> None:
        # L-shaped polyline with sharp 90-degree corner at (100, 0)
        pts = [[float(i * 10), 0.0] for i in range(11)] + [[100.0, float(i * 10)] for i in range(1, 11)]
        cubics = sw._fit_cubic_bezier_schneider(pts, max_err=0.5, cusp_angle_deg=35.0)
        # Corner vertex (100, 0) must appear as an exact cubic boundary endpoint
        endpoints = [c[3] for c in cubics]
        has_corner = any(math.hypot(ep[0] - 100.0, ep[1] - 0.0) < 1e-3 for ep in endpoints)
        self.assertTrue(has_corner, f"Sharp 90-deg corner lost; endpoints={endpoints}")

    def test_refit_warped_drawing_commands_reduces_dense_polyline(self) -> None:
        # Closed rounded loop approximated by 60 line segments
        cmds = [{"cmd": "m", "pts": [[100.0, 50.0]]}]
        for i in range(1, 61):
            ang = 2.0 * math.pi * i / 60.0
            cmds.append({"cmd": "l", "pts": [[50.0 + 50.0 * math.cos(ang), 50.0 + 30.0 * math.sin(ang)]]})
        cmds.append({"cmd": "c", "pts": []})

        refitted = sw._refit_warped_drawing_commands(cmds, max_err=0.6, cusp_angle_deg=35.0, scale_f=1.0)
        self.assertEqual(refitted[0]["cmd"], "m")
        self.assertEqual(refitted[-1]["cmd"], "c")
        self.assertLess(len(refitted), len(cmds) // 3, f"Expected >3x compression: {len(cmds)} -> {len(refitted)}")
        self.assertTrue(any(c["cmd"] == "b" for c in refitted))

    def test_refit_emits_lines_for_subdivided_straight_edges(self) -> None:
        # Subdivided rectangle: 4 straight edges with 10 points each -> should compress to 4 'l' segments
        cmds = [{"cmd": "m", "pts": [[0.0, 0.0]]}]
        for i in range(1, 11):
            cmds.append({"cmd": "l", "pts": [[float(i * 10), 0.0]]})
        for i in range(1, 11):
            cmds.append({"cmd": "l", "pts": [[100.0, float(i * 10)]]})
        for i in range(1, 11):
            cmds.append({"cmd": "l", "pts": [[100.0 - float(i * 10), 100.0]]})
        for i in range(1, 11):
            cmds.append({"cmd": "l", "pts": [[0.0, 100.0 - float(i * 10)]]})
        cmds.append({"cmd": "c", "pts": []})

        refitted = sw._refit_warped_drawing_commands(cmds, max_err=0.5, cusp_angle_deg=35.0, scale_f=1.0)
        body = refitted[1:-1]
        self.assertEqual(len(body), 4, f"Expected 4 edges for rectangle, got {body}")
        self.assertTrue(all(c["cmd"] == "l" for c in body), f"Expected straight 'l' commands, got {body}")


class TestCelShadowParams(unittest.TestCase):
    """P0: Canonical cel_* schema keys + legacy alias normalization and ASS alpha polarity."""

    def test_canonical_and_legacy_cel_shadow_params(self) -> None:
        defaults = sw._resolve_cel_shadow_params({})
        self.assertEqual(defaults["cel_levels"], 2)
        self.assertAlmostEqual(defaults["shadow_alpha"], (1.0 - 0.38) * 255.0, places=2)
        self.assertAlmostEqual(defaults["blur"], 0.6, places=2)
        self.assertEqual(defaults["min_area_px"], 24)
        self.assertAlmostEqual(defaults["approx_eps"], 1.5, places=2)

        canon = sw._resolve_cel_shadow_params({
            "cel_levels": 3,
            "cel_shadow_opacity": 0.60,
            "cel_blur": 0.8,
            "cel_min_area": 40,
            "cel_contour_epsilon": 1.2,
        })
        self.assertEqual(canon["cel_levels"], 3)
        self.assertAlmostEqual(canon["shadow_alpha"], 0.40 * 255.0, places=2)
        self.assertAlmostEqual(canon["blur"], 0.8, places=2)
        self.assertEqual(canon["min_area_px"], 40)
        self.assertAlmostEqual(canon["approx_eps"], 1.2, places=2)

        legacy = sw._resolve_cel_shadow_params({
            "shadow_alpha": 110.0,
            "blur": 0.4,
            "min_area_px": 16,
            "approx_eps": 2.2,
        })
        self.assertAlmostEqual(legacy["shadow_alpha"], 110.0, places=2)
        self.assertAlmostEqual(legacy["blur"], 0.4, places=2)
        self.assertEqual(legacy["min_area_px"], 16)
        self.assertAlmostEqual(legacy["approx_eps"], 2.2, places=2)


class TestQualityGateAndDiagnose(unittest.TestCase):
    """P2: Deterministic quality gate and Stage-0 surface routing."""

    def test_quality_gate_pass_warn_fail(self) -> None:
        ok = sw.evaluate_surface_quality_gate({
            "jacobian_inversions_total": 0,
            "min_visible_ratio": 0.92,
            "uv_stretch_p95": 1.12,
            "temporal_jitter_rms_px": 0.6,
            "max_cmd_count": 320,
            "budget_exceeded": False,
        })
        self.assertEqual(ok["status"], "PASS")
        self.assertEqual(ok["issues"], [])

        warn = sw.evaluate_surface_quality_gate({
            "min_visible_ratio": 0.58,
            "uv_stretch_p95": 1.42,
            "budget_exceeded": True,
            "max_cmd_count": 640,
        })
        self.assertEqual(warn["status"], "WARN")
        self.assertTrue(any("refit_bezier" in h for h in warn["hints"]))

        fail = sw.evaluate_surface_quality_gate({
            "jacobian_inversions_total": 3,
            "uv_stretch_p95": 1.90,
            "temporal_jitter_rms_px": 4.2,
        })
        self.assertEqual(fail["status"], "FAIL")
        self.assertGreaterEqual(len(fail["issues"]), 3)
        self.assertTrue(any("arap-iters" in h for h in fail["hints"]))

        dj_warn = sw.evaluate_surface_quality_gate({"culled_depth_jump_ratio": 0.35})
        self.assertEqual(dj_warn["status"], "WARN")
        self.assertTrue(any(i["code"] == "high_depth_jump_culling" for i in dj_warn["issues"]))

    def test_surface_strategy_routing_cases(self) -> None:
        # 1. Flat cel-shaded cloth with large motion -> AllTracker + cel-shadow
        r_cloth = sw._recommend_surface_strategy(
            {"flat_cel_ratio": 0.85, "max_motion_px": 25.0, "nonrigid_residual_px": 5.5, "detected_cadence_median": 2.0},
            surface_hint="cloth",
            roi=[100, 80, 300, 160],
        )
        self.assertEqual(r_cloth["tier"], "severe_nonrigid")
        self.assertEqual(r_cloth["recommended_backend"], "alltracker_colab")
        self.assertEqual(r_cloth["shading_recommendation"], "cel-shadow")
        self.assertEqual(r_cloth["recommended_cadence"], 2)

        # 2. Complex 3D armor -> depth_mesh + MoGe-2
        r_3d = sw._recommend_surface_strategy({}, surface_hint="armor", roi=[50, 50, 200, 200])
        self.assertEqual(r_3d["tier"], "depth_mesh")
        self.assertEqual(r_3d["recommended_backend"], "moge2_colab")
        self.assertIn("moge2", r_3d["command_template"])

        # 3. Ribbon on colored cloth (low bright_cloth_ratio) -> source-text mode
        r_rib = sw._recommend_surface_strategy({"bright_cloth_ratio": 0.01}, surface_hint="ribbon", roi=[10, 20, 400, 120])
        self.assertEqual(r_rib["tier"], "ribbon_fbf")
        self.assertIn("--mask-mode source-text", r_rib["command_template"])

    def test_diagnose_cli_runs_gracefully_without_cv2(self) -> None:
        proc = _run_py(
            SCRIPTS_DIR / "surface_warp.py",
            ["diagnose", "--surface-hint", "sphere", "--roi", "100,80,200,200", "--compact"],
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["schema"], "ass-studio.surface-diagnose.v1")
        self.assertEqual(data["pixel_analysis_status"], "UNKNOWN")
        self.assertEqual(data["routing"]["tier"], "spherical_3d")


class TestSchemasAndColabUnknownGraceful(unittest.TestCase):
    """P1 & P2: Schema alignment and honest UNKNOWN fallback on Colab workers + MCP."""

    def test_surface_warp_schemas_align_with_help(self) -> None:
        for subcmd in ("diagnose", "mesh-track", "auto-ribbon", "project", "adhere", "shade-fbf"):
            sp = _run_py(SCRIPTS_DIR / "surface_warp.py", [subcmd, "--schema", "--compact"])
            self.assertEqual(sp.returncode, 0, f"{subcmd} --schema failed: {sp.stderr}")
            schema = json.loads(sp.stdout.strip())
            hp = _run_py(SCRIPTS_DIR / "surface_warp.py", [subcmd, "--help"])
            self.assertEqual(hp.returncode, 0)
            for flag in schema.get("optional_flags", []):
                self.assertIn(flag, hp.stdout, f"{subcmd}: schema flag {flag} missing from --help")

    def test_colab_workers_schema_and_unknown_backends(self) -> None:
        # 1. surface_depth_worker --schema & UNKNOWN GPU backends
        sd_sc = _run_py(WORKERS_DIR / "surface_depth_worker.py", ["--schema", "--compact"])
        self.assertEqual(sd_sc.returncode, 0, sd_sc.stderr)
        sd_data = json.loads(sd_sc.stdout.strip())
        for b in ("moge2", "video_depth_anything", "normalcrafter", "lotus2"):
            self.assertIn(b, sd_data["backends"])

        with tempfile.TemporaryDirectory() as td:
            out_json = Path(td) / "out.json"
            for b in ("moge2", "video_depth_anything", "normalcrafter", "lotus2"):
                probe = sd_worker._probe_backend(b)
                if not probe["available"]:
                    res = sd_worker.run_surface_depth(backend=b, out_json=out_json, frames_dir=td)
                    self.assertEqual(res["status"], "UNKNOWN")
                    self.assertEqual(res["backend"], b)
                    self.assertTrue(res["missing_deps"])

        # 2. mesh_track_roto_worker --schema & UNKNOWN trackers/MatAnyone
        mt_sc = _run_py(WORKERS_DIR / "mesh_track_roto_worker.py", ["--schema", "--compact"])
        self.assertEqual(mt_sc.returncode, 0, mt_sc.stderr)
        mt_data = json.loads(mt_sc.stdout.strip())
        self.assertIn("alltracker", mt_data["tracker_backends"])
        self.assertIn("spatracker2", mt_data["tracker_backends"])
        self.assertIn("matanyone", mt_data["roto_backends"])

        with tempfile.TemporaryDirectory() as td:
            frames_dir = Path(td) / "frames"
            frames_dir.mkdir()
            # Minimal dummy frame file (never opened because backend probe fails first)
            (frames_dir / "000001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            out_dir = Path(td) / "out"
            rep_at = mtr_worker.run_mesh_track_roto(
                task="both",
                tracker_backend="alltracker",
                roto_backend="matanyone",
                frames_dir=frames_dir,
                roi="0,0,100,100",
                out_dir=out_dir,
            )
            self.assertEqual(rep_at["mesh_track"]["status"], "UNKNOWN")
            self.assertEqual(rep_at["roto"]["status"], "UNKNOWN")

        # 3. ocr_sr_sign_scan_worker curved-text --schema, UNKNOWN & pure-Python rail converter
        ocr_sc = _run_py(WORKERS_DIR / "ocr_sr_sign_scan_worker.py", ["--schema", "--compact"])
        self.assertEqual(ocr_sc.returncode, 0, ocr_sc.stderr)
        ocr_data = json.loads(ocr_sc.stdout.strip())
        self.assertIn("curved-text", ocr_data["tasks"])

        rails = ocr_worker._polygon_to_ribbon_rails(
            [[0, 10], [50, 5], [100, 10], [100, 40], [50, 35], [0, 40]],
            cols=12,
        )
        self.assertIsNotNone(rails)
        self.assertEqual(len(rails["top"]), 12)
        self.assertEqual(len(rails["bottom"]), 12)
        self.assertAlmostEqual(rails["height"][0], 30.0, places=1)

        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "frames"
            in_dir.mkdir()
            (in_dir / "000001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            rep_ct = ocr_worker.run_curved_text_ribbon(
                input_dir=in_dir,
                out_dir=Path(td) / "out",
                curved_backend="deepsolo",
                cols=16,
            )
            self.assertEqual(rep_ct["schema"], "ass-studio.auto-ribbon.v1")
            self.assertEqual(rep_ct["status"], "UNKNOWN")

        # 4. Schema optional_flags parity against --help across all 3 upgraded Colab workers
        for wname in ("surface_depth_worker.py", "mesh_track_roto_worker.py", "ocr_sr_sign_scan_worker.py"):
            wpath = WORKERS_DIR / wname
            w_sc = _run_py(wpath, ["--schema", "--compact"])
            self.assertEqual(w_sc.returncode, 0, f"{wname} --schema failed: {w_sc.stderr}")
            w_data = json.loads(w_sc.stdout.strip())
            w_hp = _run_py(wpath, ["--help"])
            self.assertEqual(w_hp.returncode, 0, f"{wname} --help failed: {w_hp.stderr}")
            for flag in w_data.get("optional_flags", []):
                self.assertIn(flag, w_hp.stdout, f"{wname}: schema flag {flag} missing from --help")

        # 5. colab_bridge.py registers curved-text worker and builds dry-run plan
        cb = _run_py(
            SCRIPTS_DIR / "colab_bridge.py",
            ["run", "curved-text", "--dry-run", "--compact", "--", "--input-dir", "frames/", "--out-dir", "out/"],
        )
        self.assertEqual(cb.returncode, 0, cb.stderr)
        cb_data = json.loads(cb.stdout.strip())
        self.assertEqual(cb_data["worker"], "curved-text")
        self.assertIn("--task", cb_data["forwarded_args"])
        self.assertIn("curved-text", cb_data["forwarded_args"])

        # 6. ocr_sr_sign_scan_worker._load_frame_entries preserves frames.json PTS timestamps
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td)
            (fdir / "f000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (fdir / "f001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            manifest = fdir / "frames.json"
            manifest.write_text(
                json.dumps({
                    "frames": [
                        {"frame_index_0based": 10, "pts_ms_rounded": 417, "file": "f000.png"},
                        {"frame_index_0based": 11, "pts_ms_rounded": 459, "file": "f001.png"},
                    ]
                }),
                encoding="utf-8",
            )
            entries = ocr_worker._load_frame_entries(manifest)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0]["frame_index"], 10)
            self.assertEqual(entries[0]["time_ms"], 417)
            self.assertEqual(entries[1]["time_ms"], 459)

    def test_mcp_surface_warp_diagnose_dispatch(self) -> None:
        raw = mcp_mod.dispatch_ass_motion(
            action="surface_warp",
            subcmd="diagnose",
            extra_args=["--surface-hint", "armor", "--roi", "10,20,100,80"],
            compact=True,
        )
        data = json.loads(raw)
        self.assertEqual(data["schema"], "ass-studio.surface-diagnose.v1")
        self.assertEqual(data["routing"]["tier"], "depth_mesh")
        self.assertEqual(data["routing"]["recommended_backend"], "moge2_colab")


@unittest.skipUnless(HAS_NUMPY, "numpy required for numeric geometry tests")
class TestNumpyGeometryUpgrades(unittest.TestCase):
    """P0 numeric upgrades verified when numpy is installed."""

    def test_geodesic_uv_and_depth_jump_culling(self) -> None:
        import numpy as np

        nv, nu = 5, 9
        xs = np.linspace(-1.0, 1.0, nu)
        ys = np.linspace(-0.5, 0.5, nv)
        xx, yy = np.meshgrid(xs, ys)
        zz = 2.0 + 0.5 * (xx**2)
        # Inject a background depth jump on the rightmost column
        zz[:, -1] = 8.0
        pts_3d = np.stack([xx, yy, zz], axis=-1)
        lut = sw._build_depth_geodesic_uv(pts_3d=pts_3d, depth_jump_thresh=0.12)
        self.assertIsNotNone(lut)
        self.assertEqual(lut["u_cum"].shape, (nv, nu))
        self.assertEqual(lut["v_cum"].shape, (nv, nu))
        self.assertEqual(lut["jump_quads"].shape, (nv - 1, nu - 1))
        self.assertTrue(bool(lut["jump_quads"][:, -1].all()))
        self.assertFalse(bool(lut["jump_quads"][:, 0].any()))
        # Foreground u_cum must NOT be crushed by the z=2 -> z=8 background depth cliff
        self.assertGreater(float(lut["u_cum"][2, -2]), 0.70)

    def test_arap_jacobi_reduces_stretch_and_preserves_zoom(self) -> None:
        import numpy as np

        nx, ny = 4, 4
        src = [[100.0 + ix * 30.0, 100.0 + iy * 30.0] for iy in range(ny) for ix in range(nx)]
        pts = np.zeros((3, nx * ny, 2), dtype=float)
        vis = np.ones((3, nx * ny), dtype=float)
        pts[0] = np.asarray(src, dtype=float)
        pts[1] = np.asarray(src, dtype=float)
        # Perturb an interior vertex heavily to create local stretch on frame 1
        pts[1, 5] += np.array([22.0, -18.0])
        # Frame 2: pure 1.5x isotropic camera zoom (must NOT shrink under ARAP or trigger stretch warnings)
        pts[2] = np.asarray(src, dtype=float) * 1.5
        q_before = sw._analyze_mesh_quality(pts, vis, nx, ny, src_points=src)
        reg = sw._regularize_mesh_arap_jacobi(pts, vis, src, nx, ny, ref_idx=0, iters=10, weight=0.45)
        q_after = sw._analyze_mesh_quality(reg, vis, nx, ny, src_points=src)
        self.assertLess(q_after["uv_stretch_max"], q_before["uv_stretch_max"])
        # Verify frame 2 (pure 1.5x zoom) is preserved accurately
        self.assertTrue(np.allclose(reg[2], pts[2], atol=1e-3))
        q_zoom_only = sw._analyze_mesh_quality(pts[[0, 2]], vis[[0, 2]], nx, ny, src_points=src)
        self.assertAlmostEqual(q_zoom_only["uv_stretch_p95"], 1.0, places=3)

    def test_stabilize_depth_sequence_reduces_flicker_and_guards_flat_plane(self) -> None:
        import numpy as np

        base = np.linspace(1.5, 3.5, 16 * 16, dtype=np.float64).reshape(16, 16)
        seq = [base, base * 1.25 + 0.4, base * 0.85 - 0.2, base * 1.15 + 0.1]
        stab, stats = sd_worker.stabilize_depth_sequence(seq, mode="global_roi", roi=[2, 2, 12, 12])
        self.assertEqual(len(stab), len(seq))
        self.assertLess(stats["depth_temporal_jitter_rms"], stats["depth_temporal_jitter_rms_raw"])

        # Flat-plane guard: zero IQR reference must shift cleanly without bogus 0.5x rescaling
        flat0 = np.full((16, 16), 2.0, dtype=np.float64)
        flat1 = np.full((16, 16), 2.6, dtype=np.float64)
        flat1[0, 0] = 2.62
        stab_f, _ = sd_worker.stabilize_depth_sequence([flat0, flat1], mode="global_roi", roi=[2, 2, 12, 12])
        self.assertAlmostEqual(float(np.median(stab_f[1])), 2.0, places=4)


if __name__ == "__main__":
    unittest.main()
