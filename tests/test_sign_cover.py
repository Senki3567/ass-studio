#!/usr/bin/env python3
"""Unit and integration tests for scripts/sign_cover.py."""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sign_cover  # noqa: E402


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "sign_cover.py"), *args],
        capture_output=True,
        text=True,
    )


def _save_png(path: Path, bgr: np.ndarray) -> Path:
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise RuntimeError(f"Failed to encode test PNG: {path}")
    path.write_bytes(buf.tobytes())
    return path


def _make_flat_sign(
    w: int = 640,
    h: int = 360,
    bg_bgr: tuple[int, int, int] = (220, 230, 238),
    text_bgr: tuple[int, int, int] = (25, 25, 35),
    text: str = "OPEN",
    blur_sigma: float = 0.0,
    outline_bgr: tuple[int, int, int] | None = None,
) -> np.ndarray:
    img = np.full((h, w, 3), bg_bgr, dtype=np.uint8)
    org = (170, 210)
    if outline_bgr is not None:
        # Build an exact dilated border mask (avoids OpenCV putText LINE_AA thickness quirk).
        glyph = np.zeros((h, w), dtype=np.uint8)
        cv2.putText(glyph, text, org, cv2.FONT_HERSHEY_SIMPLEX, 2.5, 255, 7, cv2.LINE_8)
        outer = cv2.dilate(glyph, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
        img[outer > 0] = outline_bgr
        img[glyph > 0] = text_bgr
    else:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, 2.5, text_bgr, 7, cv2.LINE_AA)
    if blur_sigma > 0.0:
        img = cv2.GaussianBlur(img, (0, 0), sigmaX=blur_sigma, sigmaY=blur_sigma)
    return img


def _make_gradient_sign(
    w: int = 640,
    h: int = 360,
    c0_bgr: tuple[int, int, int] = (200, 90, 40),
    c1_bgr: tuple[int, int, int] = (60, 200, 240),
    vertical: bool = False,
) -> np.ndarray:
    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    ys = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    u = ys if vertical else xs
    u3 = np.broadcast_to(u[:, :, None], (h, w, 3))
    a = np.asarray(c0_bgr, dtype=np.float32)[None, None, :]
    b = np.asarray(c1_bgr, dtype=np.float32)[None, None, :]
    img = np.clip(a * (1.0 - u3) + b * u3, 0, 255).astype(np.uint8)
    cv2.putText(img, "MENU", (190, 205), cv2.FONT_HERSHEY_SIMPLEX, 2.3, (250, 250, 250), 8, cv2.LINE_AA)
    return img


def _make_textured_sign(w: int = 640, h: int = 360) -> tuple[np.ndarray, np.ndarray]:
    # Bold multi-stripe + checker texture behind dark text
    yy, xx = np.mgrid[0:h, 0:w]
    stripe = ((xx // 20 + yy // 20) % 2).astype(np.uint8)
    clean = np.empty((h, w, 3), dtype=np.uint8)
    clean[stripe == 0] = (170, 195, 225)
    clean[stripe == 1] = (115, 140, 185)
    # Add distinct horizontal accent band for multi-color K-means quantization
    clean[150:190, :] = np.where((xx[150:190, :] // 24) % 2 == 0, 235, 95)[:, :, None].repeat(3, axis=2)
    img = clean.copy()
    cv2.putText(img, "SALE", (190, 210), cv2.FONT_HERSHEY_SIMPLEX, 2.5, (20, 15, 15), 9, cv2.LINE_AA)
    return img, clean


def _make_tilted_quad_board(w: int = 640, h: int = 360) -> tuple[np.ndarray, np.ndarray]:
    img = np.full((h, w, 3), (45, 55, 70), dtype=np.uint8)
    # Draw distinct tilted board in center
    corners = np.array([
        [160.0, 95.0],   # TL
        [490.0, 130.0],  # TR
        [465.0, 265.0],  # BR
        [140.0, 230.0],  # BL
    ], dtype=np.float32)
    cv2.fillConvexPoly(img, np.round(corners).astype(np.int32), (232, 236, 240))
    # Draw rotated text aligned with top edge angle
    board = np.zeros_like(img)
    txt_layer = np.zeros((h, w, 3), dtype=np.uint8)
    cv2.putText(txt_layer, "CAFE", (215, 198), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (255, 255, 255), 7, cv2.LINE_AA)
    M = cv2.getRotationMatrix2D((315.0, 180.0), -6.5, 1.0)
    rot_mask = cv2.warpAffine(txt_layer[:, :, 0], M, (w, h)) > 127
    img[rot_mask] = (25, 30, 45)
    _ = board
    return img, corners


def _make_occluder_scene(w: int = 400, h: int = 240) -> np.ndarray:
    img = np.full((h, w, 3), (235, 230, 220), dtype=np.uint8)
    # Left-side dark sleeve/column occluder with slightly sloped edge
    poly = np.array([[0, 0], [110, 0], [145, h - 1], [0, h - 1]], dtype=np.int32)
    cv2.fillConvexPoly(img, poly, (35, 45, 75))
    return img


class TestSignCoverZeroDep(unittest.TestCase):
    def test_schema_compact_and_help_without_heavy_deps(self):
        # Block cv2, numpy, PIL imports to prove strict lazy-loading
        blocker = (
            "import sys, runpy; "
            "sys.modules['cv2']=None; sys.modules['numpy']=None; sys.modules['PIL']=None; "
            "sys.argv=['sign_cover.py','--schema','--compact']; "
            "runpy.run_path('scripts/sign_cover.py', run_name='__main__')"
        )
        proc = subprocess.run([sys.executable, "-c", blocker], cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data["command"], "sign_cover.py")
        self.assertEqual(set(data["subcommands"]), {"probe", "reconstruct", "snap-mask"})

        for sub in ("probe", "reconstruct", "snap-mask"):
            sp = _run_cli(sub, "--schema", "--compact")
            self.assertEqual(sp.returncode, 0, sp.stderr)
            sdata = json.loads(sp.stdout)
            self.assertEqual(sdata["command"], f"sign_cover.py {sub}")

        help_proc = _run_cli("--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("probe", help_proc.stdout)
        self.assertIn("reconstruct", help_proc.stdout)
        self.assertIn("snap-mask", help_proc.stdout)


class TestSignCoverAlgorithms(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_flat_sign_probe_blur_outline_and_reconstruct(self):
        img = _make_flat_sign(bg_bgr=(220, 230, 238), text_bgr=(25, 25, 35))
        p = _save_png(self.td / "flat.png", img)
        mask_p = self.td / "text_mask.png"

        proc = _run_cli("probe", str(p), "--roi", "140,120,300,120", "--out-mask", str(mask_p), "--compact")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema"], "ass-studio.sign-cover-probe.v1")
        self.assertFalse(data["empty"])
        self.assertEqual(data["background_model"]["surface_class"], "flat")
        self.assertEqual(data["background_model"]["recommended_mode"], "flat")
        self.assertEqual(data["background_model"]["flat_ass"], "&HDCE6EE&")
        self.assertIsNotNone(data["source_typography"]["fill_ass"])
        self.assertIsNone(data["source_typography"]["border_ass"])
        self.assertTrue(mask_p.is_file())
        m = cv2.imdecode(np.fromfile(str(mask_p), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertGreater(int(np.sum(m > 0)), 300)

        # Outlined text should detect border_ass & positive estimated_bord_px
        outlined = _make_flat_sign(
            bg_bgr=(210, 215, 220),
            text_bgr=(245, 245, 245),
            outline_bgr=(20, 20, 180),
        )
        po = _save_png(self.td / "outlined.png", outlined)
        proco = _run_cli("probe", str(po), "--roi", "140,115,310,130", "--compact")
        self.assertEqual(proco.returncode, 0, proco.stderr)
        do = json.loads(proco.stdout)
        self.assertIsNotNone(do["source_typography"]["border_ass"])
        self.assertGreater(do["source_typography"]["estimated_bord_px"], 0.5)

        # Blurred text should yield measurably higher edge_spread_px and estimated_blur
        sharp_p = _save_png(self.td / "sharp.png", _make_flat_sign(blur_sigma=0.0))
        blur_p = _save_png(self.td / "blur.png", _make_flat_sign(blur_sigma=2.5))
        d_sharp = json.loads(_run_cli("probe", str(sharp_p), "--roi", "140,120,300,120", "--compact").stdout)
        d_blur = json.loads(_run_cli("probe", str(blur_p), "--roi", "140,120,300,120", "--compact").stdout)
        self.assertGreater(
            d_blur["source_typography"]["edge_spread_px"],
            d_sharp["source_typography"]["edge_spread_px"] + 2.0,
        )
        self.assertGreater(d_blur["source_typography"]["estimated_blur"], 1.5)

        # Reconstruct flat -> exactly 1 crisp \p1 cover line
        out_ass = self.td / "flat_cover.ass"
        rproc = _run_cli("reconstruct", str(p), "--roi", "140,120,300,120", "--mode", "auto", "--output", str(out_ass), "--compact")
        self.assertEqual(rproc.returncode, 0, rproc.stderr)
        rdata = json.loads(rproc.stdout)
        self.assertEqual(rdata["schema"], "ass-studio.sign-cover-reconstruct.v1")
        self.assertEqual(rdata["mode_used"], "flat")
        self.assertEqual(rdata["line_count"], 1)
        self.assertIn("\\p1", rdata["lines"][0])
        self.assertTrue(out_ass.is_file())
        self.assertIn("[Events]", out_ass.read_text(encoding="utf-8"))

    def test_linear_gradient_sign_probe_and_reconstruct(self):
        img = _make_gradient_sign(vertical=False)
        p = _save_png(self.td / "grad.png", img)

        proc = _run_cli("probe", str(p), "--roi", "140,115,340,130", "--compact")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        bg = data["background_model"]
        self.assertEqual(bg["surface_class"], "linear_gradient")
        self.assertEqual(bg["recommended_mode"], "gradient")
        self.assertLess(bg["grad_rmse"], 5.0)
        self.assertGreater(bg["flat_rmse"], bg["grad_rmse"] * 3.0)
        self.assertTrue(bg["c0_ass"].startswith("&H") and bg["c1_ass"].startswith("&H"))
        # Horizontal gradient should point near 0 or +/-180 deg
        ang_dist_horiz = min(abs(bg["angle_deg"]), abs(abs(bg["angle_deg"]) - 180.0))
        self.assertLess(ang_dist_horiz, 10.0)

        rproc = _run_cli("reconstruct", str(p), "--roi", "140,115,340,130", "--mode", "auto", "--compact")
        self.assertEqual(rproc.returncode, 0, rproc.stderr)
        rdata = json.loads(rproc.stdout)
        self.assertEqual(rdata["mode_used"], "gradient")
        self.assertGreaterEqual(rdata["line_count"], 2)
        self.assertIn("magic-grad", rdata["lines"][0])
        self.assertIn("\\clip(", rdata["lines"][0])

    def test_textured_sign_inpaint_vector_patch_and_cleanplate_crop(self):
        img, clean = _make_textured_sign()
        p = _save_png(self.td / "tex.png", img)
        cp = _save_png(self.td / "tex_clean.png", clean)
        crop_out = self.td / "crop.png"
        ass_out = self.td / "tex.ass"

        proc = _run_cli("probe", str(p), "--roi", "150,120,320,120", "--compact")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["background_model"]["surface_class"], "textured")
        self.assertEqual(data["background_model"]["recommended_mode"], "vector-patch")

        # Fallback TELEA inpaint + export cleanplate crop
        rproc = _run_cli(
            "reconstruct", str(p),
            "--roi", "150,120,320,120",
            "--mode", "auto",
            "--colors", "5",
            "--seam-bord", "0.4",
            "--export-cleanplate-crop", str(crop_out),
            "--output", str(ass_out),
            "--compact",
        )
        self.assertEqual(rproc.returncode, 0, rproc.stderr)
        rdata = json.loads(rproc.stdout)
        self.assertEqual(rdata["mode_used"], "vector-patch")
        self.assertEqual(rdata["cleanplate_source"], "cv2.INPAINT_TELEA")
        self.assertGreaterEqual(rdata["line_count"], 2)
        self.assertTrue(crop_out.is_file())
        self.assertTrue(ass_out.is_file())
        self.assertIn("\\bord0.4", rdata["lines"][1])
        self.assertIn("\\clip(", rdata["lines"][1])

        # External cleanplate path
        rproc2 = _run_cli(
            "reconstruct", str(p),
            "--roi", "150,120,320,120",
            "--mode", "vector-patch",
            "--cleanplate", str(cp),
            "--colors", "4",
            "--compact",
        )
        self.assertEqual(rproc2.returncode, 0, rproc2.stderr)
        rdata2 = json.loads(rproc2.stdout)
        self.assertTrue(rdata2["cleanplate_source"].startswith("external:"))
        self.assertGreaterEqual(rdata2["line_count"], 2)

    def test_tilted_quad_board_detection_and_corner_order(self):
        img, gt_corners = _make_tilted_quad_board()
        p = _save_png(self.td / "quad.png", img)

        proc = _run_cli("probe", str(p), "--roi", "80,50,480,260", "--compact")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        qc = data["quad_corners"]
        self.assertIsNotNone(qc)
        self.assertEqual(len(qc), 4)
        for i in range(4):
            err = math.hypot(qc[i][0] - gt_corners[i, 0], qc[i][1] - gt_corners[i, 1])
            self.assertLess(err, 4.0, f"Corner {i} off by {err:.2f}px: {qc[i]} vs {gt_corners[i]}")
        # min_area_rect should report non-zero rotation close to tilted text
        self.assertGreater(abs(data["min_area_rect"]["frz_deg"]), 2.0)

    def test_snap_mask_side_seed_modes_recess_and_max_vertices(self):
        img = _make_occluder_scene()
        p = _save_png(self.td / "occ.png", img)

        # --side left --mode iclip
        ps = _run_cli(
            "snap-mask", str(p),
            "--roi", "0,0,260,240",
            "--side", "left",
            "--mode", "iclip",
            "--recess-px", "0.8",
            "--max-vertices", "12",
            "--compact",
        )
        self.assertEqual(ps.returncode, 0, ps.stderr)
        ds = json.loads(ps.stdout)
        self.assertEqual(ds["schema"], "ass-studio.snap-mask.v1")
        self.assertFalse(ds["empty"])
        self.assertLessEqual(ds["vertex_count"], 12)
        self.assertGreater(ds["edge_confidence"], 0.65)
        self.assertTrue(ds["tag"].startswith("{\\iclip(1,m "))
        self.assertTrue(ds["tag"].endswith(")}"))

        # Check top-right corner of occluder (x~110) recessed slightly inward (<= 110.2)
        top_xs = [pt[0] for pt in ds["polygon"] if pt[1] < 10.0 and pt[0] > 40.0]
        self.assertTrue(top_xs)
        self.assertLess(abs(max(top_xs) - 109.2), 3.0)

        # --seed x,y --mode clip
        pseed = _run_cli(
            "snap-mask", str(p),
            "--roi", "0,0,260,240",
            "--seed", "40,120",
            "--mode", "clip",
            "--compact",
        )
        self.assertEqual(pseed.returncode, 0, pseed.stderr)
        dseed = json.loads(pseed.stdout)
        self.assertEqual(dseed["anchor"], "seed")
        self.assertTrue(dseed["tag"].startswith("{\\clip(1,m "))

        # --mode drawing
        pdraw = _run_cli(
            "snap-mask", str(p),
            "--roi", "0,0,260,240",
            "--side", "left",
            "--mode", "drawing",
            "--compact",
        )
        self.assertEqual(pdraw.returncode, 0, pdraw.stderr)
        ddraw = json.loads(pdraw.stdout)
        self.assertTrue(ddraw["tag"].startswith("m "))
        self.assertNotIn("{", ddraw["tag"])

    def test_play_res_scaling(self):
        img = _make_flat_sign(w=640, h=360, blur_sigma=2.0)
        p = _save_png(self.td / "scale.png", img)

        d_native = json.loads(_run_cli("probe", str(p), "--roi", "140,120,300,120", "--compact").stdout)
        d_1080 = json.loads(_run_cli("probe", str(p), "--roi", "140,120,300,120", "--play-res", "1920x1080", "--compact").stdout)

        self.assertEqual(d_1080["play_res"], [1920, 1080])
        for i in range(4):
            self.assertAlmostEqual(d_1080["text_bbox"][i], d_native["text_bbox"][i] * 3.0, delta=0.1)
        # Physics: W_{10->90} ≈ 2.13 * blur * (RenderH / PlayResY) -> blur scales 3x when PlayResY is 3x RenderH
        self.assertAlmostEqual(
            d_1080["source_typography"]["estimated_blur"],
            d_native["source_typography"]["estimated_blur"] * 3.0,
            delta=0.05,
        )

        ds = json.loads(_run_cli(
            "snap-mask", str(_save_png(self.td / "occ_s.png", _make_occluder_scene())),
            "--roi", "0,0,260,240",
            "--side", "left",
            "--play-res", "800x480",
            "--compact",
        ).stdout)
        self.assertEqual(ds["play_res"], [800, 480])
        self.assertGreater(ds["bbox"][2], 250.0)

    def test_edge_cases_and_safety(self):
        # Blank uniform image (empty text detection)
        blank = np.full((120, 200, 3), (128, 128, 128), dtype=np.uint8)
        pb = _save_png(self.td / "blank.png", blank)
        db = json.loads(_run_cli("probe", str(pb), "--compact").stdout)
        self.assertTrue(db["empty"])
        self.assertIsNone(db["quad_corners"])
        self.assertEqual(db["background_model"]["surface_class"], "flat")

        # Tiny ROI
        dt = json.loads(_run_cli("probe", str(pb), "--roi", "10,10,2,2", "--compact").stdout)
        self.assertTrue(dt["empty"])
        ds_tiny = json.loads(_run_cli("snap-mask", str(pb), "--roi", "10,10,2,2", "--side", "left", "--compact").stdout)
        self.assertTrue(ds_tiny["empty"])
        self.assertEqual(ds_tiny["vertex_count"], 0)

        # Refuse overwriting source image in place
        bad = _run_cli("probe", str(pb), "--out-mask", str(pb), "--force", "--compact")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("invalid_argument", bad.stderr)

        # Refuse overwriting existing output without --force
        existing = self.td / "exists.ass"
        existing.write_text("dummy", encoding="utf-8")
        no_force = _run_cli("reconstruct", str(pb), "--output", str(existing), "--compact")
        self.assertEqual(no_force.returncode, 2)
        self.assertIn("output_exists", no_force.stderr)
        with_force = _run_cli("reconstruct", str(pb), "--output", str(existing), "--force", "--compact")
        self.assertEqual(with_force.returncode, 0, with_force.stderr)

        # \an5 origin normalization helper
        norm = sign_cover.normalize_drawing_an5([[50, 80], [150, 80], [150, 120], [50, 120]])
        self.assertEqual(norm["w"], 100.0)
        self.assertEqual(norm["h"], 40.0)
        self.assertEqual(norm["cx"], 100.0)
        self.assertEqual(norm["cy"], 100.0)
        self.assertTrue(norm["drawing"].startswith("m 0 0 l 100 0 100 40 0 40"))


if __name__ == "__main__":
    unittest.main()
