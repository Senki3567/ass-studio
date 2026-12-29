#!/usr/bin/env python3
"""Unit tests for Anime Lineart-First clipping, single-source outline ribbon, and expanded MCP recipes."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import cv2  # type: ignore[import-not-found]
    import numpy as np  # type: ignore[import-not-found]
    HAS_CV = True
except ImportError:
    HAS_CV = False

import object_clip_lineart as ocl  # noqa: E402


def _make_synthetic_anime_frame(
    w: int = 320,
    h: int = 240,
    ink_bgr: tuple[int, int, int] = (20, 20, 25),
    fill_bgr: tuple[int, int, int] = (220, 200, 245),
    bg_bgr: tuple[int, int, int] = (240, 240, 240),
    thickness: int = 3,
):
    """Draw a cel-shaded character silhouette with crisp closed ink outline + true interior mask."""
    img = np.full((h, w, 3), bg_bgr, dtype=np.uint8)
    true_mask = np.zeros((h, w), dtype=np.uint8)
    pts = np.array(
        [[110, 60], [210, 55], [245, 130], [200, 195], [120, 190], [80, 125]],
        dtype=np.int32,
    )
    cv2.fillPoly(img, [pts], fill_bgr)
    cv2.polylines(img, [pts], isClosed=True, color=ink_bgr, thickness=thickness, lineType=cv2.LINE_AA)
    cv2.fillPoly(true_mask, [pts], 255)
    return img, true_mask


@unittest.skipUnless(HAS_CV, "requires opencv-python and numpy")
class TestAnimeLineartFirstClipping(unittest.TestCase):
    def test_lineart_first_locks_to_ink_centerline_despite_drifted_prior(self):
        img, true_mask = _make_synthetic_anime_frame(ink_bgr=(18, 18, 22))
        # Simulate a matting prior that drifts unevenly (+4px shift in x, -3px shift in y).
        M = np.float32([[1, 0, 4], [0, 1, -3]])
        drifted_prior = cv2.warpAffine(true_mask, M, (img.shape[1], img.shape[0]), flags=cv2.INTER_NEAREST)

        ridge = ocl.extract_lineart_ridge_map(img)
        res = ocl.segment_cel_regions_lineart_first(ridge, drifted_prior, gap_close_px=2)
        self.assertFalse(res["lineart_fallback"])
        self.assertGreaterEqual(res["selected_regions"], 1)

        cl_mask = res["centerline_mask"]
        unif = ocl.evaluate_lineart_uniformity(cl_mask, ridge, ridge_thresh=res["ridge_thresh"])
        self.assertEqual(unif["status"], "PASS", f"Expected PASS uniformity, got {unif}")
        self.assertLessEqual(unif["offset_std_px"], 0.6)
        self.assertGreaterEqual(unif["on_ridge_pct"], 95.0)

        # IoU with ground-truth cel silhouette should exceed 0.96 despite drifted prior.
        inter = int(np.logical_and(cl_mask > 127, true_mask > 127).sum())
        union = int(np.logical_or(cl_mask > 127, true_mask > 127).sum())
        iou = inter / max(1, union)
        self.assertGreaterEqual(iou, 0.96, f"Expected IoU >= 0.96, got {iou:.4f}")

    def test_colored_studio_lineart_detection(self):
        # Studio Bind-style warm brown/purple colored ink on soft pink hair (moderate luma contrast).
        img, true_mask = _make_synthetic_anime_frame(
            ink_bgr=(85, 75, 145),
            fill_bgr=(195, 170, 235),
            bg_bgr=(245, 242, 238),
            thickness=3,
        )
        ridge = ocl.extract_lineart_ridge_map(img, colored_ink_weight=0.75)
        res = ocl.segment_cel_regions_lineart_first(ridge, true_mask, gap_close_px=2)
        self.assertFalse(res["lineart_fallback"])
        unif = ocl.evaluate_lineart_uniformity(res["centerline_mask"], ridge, ridge_thresh=res["ridge_thresh"])
        self.assertEqual(unif["status"], "PASS", f"Colored ink uniformity failed: {unif}")

    def test_uniform_recess_and_single_source_tiled_outline_ribbon(self):
        img, true_mask = _make_synthetic_anime_frame(ink_bgr=(35, 30, 80), thickness=4)
        recessed = ocl.derive_uniform_recessed_mask(true_mask, recess_px=1.5, supersample=2)
        self.assertLess(int((recessed > 127).sum()), int((true_mask > 127).sum()))
        # Recessed mask must stay strictly inside centerline_mask.
        outside_leak = int(np.logical_and(recessed > 127, true_mask <= 127).sum())
        self.assertEqual(outside_leak, 0)

        ribbon_events = ocl.build_single_source_outline_ribbon(
            true_mask,
            img,
            outer_px=0.8,
            inner_px=1.2,
            palette_k=4,
            blur=0.55,
            tile_px=128,
            layer=6,
            play_res=(1920, 1080),
            p_scale=2,
        )
        self.assertGreater(len(ribbon_events), 0)
        for ev in ribbon_events:
            self.assertEqual(ev["layer"], 6)
            self.assertTrue(ev["color_ass"].startswith("&H") and ev["color_ass"].endswith("&"))
            self.assertIn("\\p2}", ev["text"])
            self.assertIn("m ", ev["drawing"])

    def test_inward_normals_small_contours_no_index_error(self):
        # Regression test for Onimai L1563 crash when len(pts) == 6 and window == 3.
        for n in (0, 2, 3, 4, 6, 12):
            pts = [(float(i * 10), float((i % 3) * 10)) for i in range(n)]
            normals = ocl.compute_inward_normals(pts, window=4)
            self.assertEqual(len(normals), n)

    def test_object_clip_cli_segment_and_apply_with_lineart_and_ribbon(self):
        import object_clip

        with tempfile.TemporaryDirectory(prefix="test_lf_clip_") as td:
            td_p = Path(td)
            f_dir = td_p / "frames"
            m_dir = td_p / "priors"
            f_dir.mkdir()
            m_dir.mkdir()

            img, true_mask = _make_synthetic_anime_frame()
            M = np.float32([[1, 0, 3], [0, 1, -2]])
            drifted = cv2.warpAffine(true_mask, M, (img.shape[1], img.shape[0]), flags=cv2.INTER_NEAREST)
            for i in range(3):
                cv2.imwrite(str(f_dir / f"frame_{i:04d}.png"), img)
                cv2.imwrite(str(m_dir / f"mask_{i:04d}.png"), drifted)

            ass_in = td_p / "in.ass"
            ass_in.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 240\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Arial,24,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:00.20,Default,SIGN:logo,0,0,0,,{\\an5\\pos(160,120)}TEST\n",
                encoding="utf-8",
            )

            seg = object_clip.run_segment(
                frames_dir=f_dir,
                backend="masks",
                masks_dir=m_dir,
                play_res=(320, 240),
                fps=24.0,
                lineart_first=True,
                recess_px=1.0,
                emit_outline_ribbon=True,
                ribbon_tile_px=128,
            )
            self.assertEqual(seg["frame_count"], 3)
            self.assertTrue(seg["params"]["lineart_first"])
            self.assertGreater(len(seg["frames"][0].get("outline_ribbon_events", [])), 0)
            self.assertEqual(seg["frames"][0]["lineart_uniformity"]["status"], "PASS")

            ass_out = td_p / "out.ass"
            rep = object_clip.apply_object_clip(
                ass_in,
                seg,
                ass_out,
                mode="iclip",
                slug="mahiro",
                emit_outline_ribbon=True,
                force=True,
            )
            self.assertGreater(rep["ribbon_event_count"], 0)
            out_text = ass_out.read_text(encoding="utf-8")
            self.assertIn("\\iclip(", out_text)
            self.assertIn("CLIP:mahiro.ribbon", out_text)


class TestCraftBridgeRecipesAndHikariSub(unittest.TestCase):
    def test_expanded_recipes_and_check_schema(self):
        p_list = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "recipe", "list", "--compact"],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(p_list.stdout)
        self.assertEqual(data["status"], "OK")
        tasks = {r["task"] for r in data["recipes"]}
        for expected in (
            "pc_subject_clip",
            "pc_lineart_extract",
            "pc_cleanplate_inpaint",
            "ec_object_matte_clip",
            "ec_video_cleanplate",
            "hikari_typeset_verify",
            "hikari_karaoke_fx",
            "hikari_timing_qc_mux",
            "vc_clip_offset_ribbon",
            "vc_batch_trace_fbf",
            "pc_direct_vector_clip",
            "pc_channel_border_isolate",
            "ec_puppet_warp_rig",
            "ec_camera_3d_solve",
            "ec_text_animator_kfx",
        ):
            self.assertIn(expected, tasks)
            p_one = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "recipe", expected, "--compact"],
                capture_output=True, text=True, check=True,
            )
            one = json.loads(p_one.stdout)
            self.assertEqual(one["status"], "OK")
            self.assertTrue(one.get("mcp_steps"))

        p_chk = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "check", "--compact"],
            capture_output=True, text=True, check=True,
        )
        chk = json.loads(p_chk.stdout)
        self.assertIn("HikariSub", chk)
        self.assertIn("PhotoCraft", chk)
        self.assertIn("EffectCraft", chk)
        self.assertIn("VectorCraft", chk)


if __name__ == "__main__":
    unittest.main()
