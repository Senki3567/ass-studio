#!/usr/bin/env python3
"""Unit tests for Track A: surface_depth_worker.py + colab_bridge depth-surface registration."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
WORKERS_DIR = SCRIPTS_DIR / "colab_workers"
WORKER_PATH = WORKERS_DIR / "surface_depth_worker.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(WORKERS_DIR) not in sys.path:
    sys.path.insert(0, str(WORKERS_DIR))

import colab_bridge  # noqa: E402
import surface_depth_worker as sdw  # noqa: E402


def _make_perspective_sphere_depth(h: int, w: int, fx: float, fy: float, cx: float, cy: float, zc: float, radius: float):
    """Exact ray-sphere front-hemisphere depth map Z(v, u) + ground-truth camera-facing normals."""
    import numpy as np

    u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    xn = (u - cx) / fx
    yn = (v - cy) / fy
    a = xn ** 2 + yn ** 2 + 1.0
    b = -2.0 * zc
    c = zc ** 2 - radius ** 2
    disc = b ** 2 - 4.0 * a * c
    z = np.full((h, w), zc + radius, dtype=np.float64)
    hit = disc > 0.0
    z[hit] = (-b - np.sqrt(disc[hit])) / (2.0 * a[hit])

    x = xn * z
    y = yn * z
    gt = np.stack([x / radius, y / radius, (zc - z) / radius], axis=-1)
    # Away from grazing silhouette rim
    inner = disc > (0.25 * (4.0 * zc ** 2 - 4.0 * (zc ** 2 - radius ** 2)))
    return z, gt, inner


class TestSurfaceDepthGeometry(unittest.TestCase):
    def test_depth_to_point_cloud_exact(self):
        import numpy as np

        z = np.full((60, 80), 4.0, dtype=np.float64)
        p3 = sdw.depth_to_point_cloud(z, fx=200.0, fy=100.0, cx=40.0, cy=30.0)
        self.assertEqual(p3.shape, (60, 80, 3))
        np.testing.assert_allclose(p3[30, 40], [0.0, 0.0, 4.0], atol=1e-9)
        np.testing.assert_allclose(p3[30, 60], [0.4, 0.0, 4.0], atol=1e-9)
        np.testing.assert_allclose(p3[45, 40], [0.0, 0.6, 4.0], atol=1e-9)

    def test_hemisphere_normals_apex_and_flanks(self):
        import numpy as np

        h, w = 240, 320
        fx = fy = 400.0
        cx, cy = w * 0.5, h * 0.5
        z, gt, inner = _make_perspective_sphere_depth(h, w, fx, fy, cx, cy, zc=500.0, radius=150.0)

        for sigma in (0.0, 1.0):
            nrm = sdw.normal_map_from_depth(z, fx, fy, smooth_sigma=sigma, cx=cx, cy=cy)
            self.assertEqual(nrm.shape, (h, w, 3))
            # Unit length
            lengths = np.linalg.norm(nrm[inner], axis=-1)
            np.testing.assert_allclose(lengths, 1.0, atol=1e-6)
            # Front-facing nz > 0
            self.assertTrue(np.all(nrm[inner, 2] > 0.0))
            # Apex ~(0, 0, 1)
            np.testing.assert_allclose(nrm[h // 2, w // 2], [0.0, 0.0, 1.0], atol=0.01)
            # Right flank (+x, 0, +z), Bottom flank (0, +y, +z)
            self.assertGreater(nrm[h // 2, w // 2 + 60, 0], 0.25)
            self.assertGreater(nrm[h // 2 + 60, w // 2, 1], 0.25)
            err = np.linalg.norm(nrm[inner] - gt[inner], axis=-1)
            self.assertLess(float(err.max()), 0.05, f"sigma={sigma} max_err={err.max()}")

        # Verify pure-NumPy Gaussian fallback produces identical accurate normals without cv2
        with mock.patch("surface_depth_worker._try_cv2", return_value=None):
            nrm_np = sdw.normal_map_from_depth(z, fx, fy, smooth_sigma=1.0, cx=cx, cy=cy)
        err_np = np.linalg.norm(nrm_np[inner] - gt[inner], axis=-1)
        self.assertLess(float(err_np.max()), 0.05)

    def test_tilted_plane_uniform_normal(self):
        import numpy as np

        h, w = 180, 240
        fx = fy = 320.0
        cx, cy = w * 0.5, h * 0.5
        sx, sy, z0 = 0.4, -0.25, 400.0
        u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
        xn = (u - cx) / fx
        yn = (v - cy) / fy
        z = z0 / (1.0 - sx * xn - sy * yn)

        gt = np.array([sx, sy, 1.0], dtype=np.float64)
        gt /= np.linalg.norm(gt)

        nrm = sdw.normal_map_from_depth(z, fx, fy, smooth_sigma=1.0, cx=cx, cy=cy)
        interior = nrm[12:-12, 12:-12]
        err = np.linalg.norm(interior - gt[None, None, :], axis=-1)
        self.assertLess(float(err.max()), 0.01)
        self.assertTrue(np.all(interior[..., 2] > 0.0))

    def test_disparity_inversion_closer_is_smaller_z(self):
        import numpy as np
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "disp.png"
            # Left half bright (high disparity = close), right half dark (low disparity = far)
            arr = np.zeros((32, 64), dtype=np.uint8)
            arr[:, :32] = 240
            arr[:, 32:] = 20
            Image.fromarray(arr, mode="L").save(p)
            z = sdw._read_depth_image(p, depth_convention="disparity", z_near=1.0, z_far=5.0)
            self.assertLess(float(z[:, :32].mean()), float(z[:, 32:].mean()))
            self.assertGreater(float(z.min()), 0.99)
            self.assertLess(float(z.max()), 5.01)


class TestSurfaceDepthCLIAndBridge(unittest.TestCase):
    def test_external_depth_png_end_to_end_schema_playres_timing_and_mask(self):
        import numpy as np
        from PIL import Image

        h, w = 240, 320
        fx = fy = 400.0
        cx, cy = w * 0.5, h * 0.5
        z_sphere, _, _ = _make_perspective_sphere_depth(h, w, fx, fy, cx, cy, zc=500.0, radius=120.0)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            depth_dir = td_p / "depths"
            mask_dir = td_p / "masks"
            preview_dir = td_p / "normals_qa"
            depth_dir.mkdir()
            mask_dir.mkdir()

            # Encode raw metric depth directly into 16-bit PNG (scale=0.01 => 380..620 -> 38000..62000)
            u16 = np.clip(np.round(z_sphere * 100.0), 0, 65535).astype(np.uint16)
            frame_entries = []
            # Include 23.976fps PTS around f108/f111/f114 to verify midpoint snapping (f111: 4630 -> 4610ms)
            pts_samples = [(108, 4504.5), (111, 4629.625), (114, 4754.75), (117, 4879.875)]
            for idx, pts_ms in pts_samples:
                fp = depth_dir / f"depth_{idx:06d}.png"
                Image.fromarray(u16, mode="I;16").save(fp)
                m = np.full((h, w), 255, dtype=np.uint8)
                # Zero out left strip to verify mask visibility filtering
                m[:, :120] = 0
                Image.fromarray(m, mode="L").save(mask_dir / f"mask_{idx:06d}.png")
                frame_entries.append({
                    "frame_index_0based": idx,
                    "pts_ms_rounded": round(pts_ms),
                    "file": fp.name,
                })
            manifest_p = depth_dir / "frames.json"
            manifest_p.write_text(json.dumps({"frames": frame_entries}), encoding="utf-8")

            out_json = td_p / "surface_depth.json"
            proc = subprocess.run(
                [
                    sys.executable, str(WORKER_PATH),
                    "--backend", "external_depth_png",
                    "--depth-dir", str(manifest_p),
                    "--mask-dir", str(mask_dir),
                    "--roi", "100,60,120,120",
                    "--grid", "5x4",
                    "--play-res", "1920x1080",
                    "--fx", str(fx), "--fy", str(fy),
                    "--cx", str(cx), "--cy", str(cy),
                    "--depth-scale", "0.01",
                    "--smooth-sigma", "1.0",
                    "--range", "108", "117",
                    "--cadence", "1",
                    "--timing-mode", "midpoint",
                    "--normal-preview-dir", str(preview_dir),
                    "--out-json", str(out_json),
                    "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep["status"], "PASS")
            self.assertEqual(rep["schema"], "ass-studio.surface-depth.v1")
            self.assertEqual(rep["normal_convention"], "toward_camera_pos_z")
            self.assertEqual(rep["frame_count"], 4)

            doc = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "ass-studio.surface-depth.v1")
            self.assertEqual(doc["normal_convention"], "toward_camera_pos_z")
            self.assertEqual(doc["backend"], "external_depth_png")
            self.assertEqual(doc["video_width"], w)
            self.assertEqual(doc["video_height"], h)
            self.assertEqual(doc["play_res_x"], 1920)
            self.assertEqual(doc["play_res_y"], 1080)
            self.assertEqual(doc["grid_shape"], [4, 5])  # [Nv, Nu]
            self.assertEqual(doc["roi"], [100.0, 60.0, 120.0, 120.0])
            self.assertEqual(doc["intrinsics"], {"fx": 400.0, "fy": 400.0, "cx": 160.0, "cy": 120.0})

            f1 = doc["frames"][1]
            self.assertEqual(f1["frame_index"], 111)
            # Midpoint of 4505 and 4630 is 4567.5 -> 4570ms (snapped early, never late!)
            self.assertLessEqual(f1["time_ms"], 4620)
            self.assertEqual(len(f1["pts_2d"]), 4)
            self.assertEqual(len(f1["pts_2d"][0]), 5)
            self.assertEqual(len(f1["pts_3d"][0][0]), 3)
            self.assertEqual(len(f1["normals"][0][0]), 3)
            self.assertEqual(len(f1["depth_grid"]), 4)
            self.assertEqual(len(f1["visibility"]), 4)

            # Check PlayRes scaling: x=100 in 320w => 600 in 1920w; y=60 in 240h => 270 in 1080h
            self.assertAlmostEqual(f1["pts_2d"][0][0][0], 600.0, delta=0.05)
            self.assertAlmostEqual(f1["pts_2d"][0][0][1], 270.0, delta=0.05)
            self.assertAlmostEqual(f1["pts_2d"][3][4][0], 1320.0, delta=0.05)
            self.assertAlmostEqual(f1["pts_2d"][3][4][1], 810.0, delta=0.05)

            # Leftmost column u=0 is at x=100 (<120 mask cutoff) -> visibility 0; u>=1 (x>=130) -> visibility 1
            self.assertEqual(f1["visibility"][1][0], 0)
            self.assertEqual(f1["visibility"][1][2], 1)

            # Check normals unit length and front-facing nz > 0
            for row in f1["normals"]:
                for nx, ny, nz in row:
                    self.assertAlmostEqual(math.sqrt(nx * nx + ny * ny + nz * nz), 1.0, delta=1e-3)
                    self.assertGreater(nz, 0.0)

            # Normal preview PNG apex check (~128, 128, 255)
            prev_files = sorted(preview_dir.glob("normals_*.png"))
            self.assertEqual(len(prev_files), 4)
            prev_arr = np.asarray(Image.open(prev_files[0]))
            np.testing.assert_allclose(prev_arr[h // 2, w // 2], [128, 128, 255], atol=4)

            # Also verify --cadence 2 keeps 2 frames
            out_c2 = td_p / "surface_depth_c2.json"
            subprocess.run(
                [
                    sys.executable, str(WORKER_PATH),
                    "--backend", "external_depth_png",
                    "--depth-dir", str(manifest_p),
                    "--cadence", "2",
                    "--out-json", str(out_c2),
                    "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(json.loads(out_c2.read_text(encoding="utf-8"))["frames"]), 2)

    def test_schema_env_compact_errors_and_dav2_unknown(self):
        # --schema --compact exits 0
        p_s = subprocess.run(
            [sys.executable, str(WORKER_PATH), "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(len(p_s.stdout.strip().splitlines()), 1)
        schema_doc = json.loads(p_s.stdout)
        self.assertEqual(schema_doc["schema"], "ass-studio.cli-schema.v1")
        self.assertEqual(schema_doc["output_schema"], "ass-studio.surface-depth.v1")
        self.assertEqual(schema_doc["normal_convention"], "toward_camera_pos_z")

        # Missing --out-json emits structured stderr JSON and exits 2
        p_err = subprocess.run(
            [sys.executable, str(WORKER_PATH)],
            capture_output=True, text=True,
        )
        self.assertEqual(p_err.returncode, 2)
        err_doc = json.loads(p_err.stderr)
        self.assertFalse(err_doc["ok"])
        self.assertEqual(err_doc["error"]["code"], "missing_required_arguments")

        # ASS_STUDIO_COMPACT=1 respected + honest UNKNOWN when torch/transformers unavailable
        with tempfile.TemporaryDirectory() as td:
            out_j = Path(td) / "dav2.json"
            with mock.patch("surface_depth_worker._probe_dav2_backend", return_value={"torch": False, "transformers": False}):
                unk = sdw.run_surface_depth(backend="depth_anything_v2", out_json=out_j)
            self.assertEqual(unk["status"], "UNKNOWN")
            self.assertEqual(unk["normal_convention"], "toward_camera_pos_z")
            self.assertIn("external_depth_png", unk["reason"])

            env = dict(os.environ)
            env["ASS_STUDIO_COMPACT"] = "1"
            p_env = subprocess.run(
                [sys.executable, str(WORKER_PATH), "--schema"],
                capture_output=True, text=True, check=True, env=env,
            )
            self.assertEqual(len(p_env.stdout.strip().splitlines()), 1)

    def test_standalone_without_agent_io(self):
        import numpy as np
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            isolated_worker = td_p / "surface_depth_worker.py"
            shutil.copy2(WORKER_PATH, isolated_worker)
            self.assertFalse((td_p / "agent_io.py").exists())

            p_s = subprocess.run(
                [sys.executable, str(isolated_worker), "--schema", "--compact"],
                capture_output=True, text=True, check=True, cwd=str(td_p),
            )
            self.assertEqual(len(p_s.stdout.strip().splitlines()), 1)
            self.assertEqual(json.loads(p_s.stdout)["output_schema"], "ass-studio.surface-depth.v1")

            p_e = subprocess.run(
                [sys.executable, str(isolated_worker)],
                capture_output=True, text=True, cwd=str(td_p),
            )
            self.assertEqual(p_e.returncode, 2)
            self.assertFalse(json.loads(p_e.stderr)["ok"])

            depth_dir = td_p / "d"
            depth_dir.mkdir()
            Image.fromarray(np.full((24, 32), 30000, dtype=np.uint16), mode="I;16").save(depth_dir / "f000.png")
            out_j = td_p / "out.json"
            p_run = subprocess.run(
                [
                    sys.executable, str(isolated_worker),
                    "--backend", "external_depth_png",
                    "--depth-dir", str(depth_dir),
                    "--grid", "3x3",
                    "--out-json", str(out_j),
                    "--compact",
                ],
                capture_output=True, text=True, check=True, cwd=str(td_p),
            )
            self.assertEqual(json.loads(p_run.stdout)["status"], "PASS")
            self.assertEqual(json.loads(out_j.read_text(encoding="utf-8"))["schema"], "ass-studio.surface-depth.v1")

    def test_colab_bridge_registers_depth_surface(self):
        self.assertIn("depth-surface", colab_bridge.WORKER_REGISTRY)
        plan = colab_bridge.cmd_run(
            "depth-surface",
            mode="ephemeral",
            gpu="T4",
            worker_args=["--frames-dir", "frames/", "--out-json", "surface_depth.json"],
            dry_run=True,
        )
        self.assertEqual(plan["worker"], "depth-surface")
        self.assertTrue(plan["worker_script"].endswith("surface_depth_worker.py"))
        self.assertIn("--cache-dir", plan["forwarded_args"])
        self.assertEqual(plan["commands"][0][1:4], ["run", "--gpu", "T4"])


if __name__ == "__main__":
    unittest.main()
