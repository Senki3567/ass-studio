#!/usr/bin/env python3
"""Unit tests for scripts/blur_match.py (P0 video-driven ASS blur matcher)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "blur_match.py"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


class BlurMatchTests(unittest.TestCase):
    def test_schema_zero_dep(self) -> None:
        res = subprocess.run(
            [sys.executable, str(SCRIPT), "--schema", "--compact"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["command"], "blur_match.py")
        self.assertEqual(data["output_schema"], "ass-studio.blur-match.v1")

    def test_synthetic_focus_pull_recovery(self) -> None:
        try:
            import numpy as np
            from PIL import Image, ImageFilter
        except ImportError:
            self.skipTest("numpy/Pillow not available")

        import blur_match

        # Create textured checkerboard + fine lines (128x128)
        yy, xx = np.mgrid[0:128, 0:128]
        pattern = (((xx // 4 + yy // 4) % 2) * 200 + ((xx % 3 == 0) * 55)).astype(np.uint8)
        base_img = Image.fromarray(np.stack([pattern, pattern, pattern], axis=-1), mode="RGB")

        # Focus pull: sharp (0) -> blurry (4.0) -> sharp (0) across 15 frames
        sigmas = [0.0, 0.0, 0.5, 1.0, 1.8, 2.6, 3.4, 4.0, 3.4, 2.6, 1.8, 1.0, 0.5, 0.0, 0.0]
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td)
            for idx, sigma in enumerate(sigmas):
                im = base_img.filter(ImageFilter.GaussianBlur(radius=sigma)) if sigma > 0 else base_img
                im.save(fdir / f"f_{idx:03d}.png")

            res = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--frames-dir", str(fdir),
                    "--point", "64,64",
                    "--radius", "16",
                    "--max-blur", "4.0",
                    "--smooth", "1",
                    "--mode", "continuous",
                    "--output", str(fdir / "report.json"),
                    "--compact",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            summary = json.loads(res.stdout)
            self.assertTrue(summary["ok"])
            self.assertIn("\\blur", summary["transform"])
            self.assertIn("\\t(", summary["transform"])
            self.assertEqual(summary["frame_count"], len(sigmas))
            self.assertLess(summary["keyframe_count"], len(sigmas))

            report = json.loads((fdir / "report.json").read_text(encoding="utf-8"))
            bv = report["blur_values"]
            # Peak blur at middle frame (idx 7) must be strictly higher than sharp endpoints
            self.assertGreater(bv[7], bv[0] + 2.0)
            self.assertGreater(bv[7], bv[-1] + 2.0)

        # Also verify discrete mode spike removal directly
        curve = blur_match.build_blur_curve(
            scores=[1.0, 1.0, 0.2, 1.0, 1.0, 0.1, 0.1, 0.1],
            times_ms=[0, 42, 83, 125, 167, 208, 250, 292],
            max_blur=3.0,
            step=0.5,
            smooth=1,
            min_run=2,
            transition_ms=40,
            mode="discrete",
        )
        # Single-frame spike at idx 2 should be suppressed by min_run=2
        self.assertEqual(curve["transform"].count("\\t("), 1)


if __name__ == "__main__":
    unittest.main()
