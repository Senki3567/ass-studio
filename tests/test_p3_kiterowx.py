#!/usr/bin/env python3
"""Unit tests for P3 additions: font_pack mux-preflight, ass_tools drawing hardening, shape_ops texture-fill."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


SAMPLE_ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,MissingTestFontXYZ,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Hello world
"""


class P3KiterowxTests(unittest.TestCase):
    def test_ass_tools_drawing_scale_and_control_bytes(self) -> None:
        import ass_tools

        res_scale = ass_tools.lint_event_text("{\\p12}m 0 0 l 10 0 10 10{\\p0}")
        codes = {i["issue"] for i in res_scale["issues"]}
        self.assertIn("drawing_scale_out_of_range", codes)

        res_ctrl = ass_tools.lint_event_text("Hello\x07world")
        codes_ctrl = {i["issue"] for i in res_ctrl["issues"]}
        self.assertIn("event_control_bytes", codes_ctrl)

    def test_font_pack_mux_preflight_missing_font(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ass_p = d / "ep.ass"
            ass_p.write_text(SAMPLE_ASS, encoding="utf-8")
            res = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts" / "font_pack.py"),
                    "mux-preflight", str(ass_p),
                    "--font-dir", str(d),
                    "--video", str(d / "ep.mkv"),
                    "--output-mkv", str(d / "out.mkv"),
                    "--compact",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertEqual(out["schema"], "ass-studio.mux-preflight.v1")
            self.assertFalse(out["executed"])
            self.assertIn("MissingTestFontXYZ", out["missing_fonts"])
            self.assertIn(out["status"], ("FAIL", "UNKNOWN"))

    def test_shape_ops_texture_fill(self) -> None:
        r_schema = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "shape_ops.py"), "texture-fill", "--schema", "--compact"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(r_schema.returncode, 0, r_schema.stderr)
        sdata = json.loads(r_schema.stdout)
        self.assertEqual(sdata["command"], "shape_ops.py texture-fill")

        res = subprocess.run(
            [
                sys.executable, str(ROOT / "scripts" / "shape_ops.py"),
                "texture-fill",
                "--base", "m 0 0 l 100 0 100 100 0 100",
                "--texture", "m -20 20 l 120 20 120 40 -20 40",
                "--compact",
            ],
            capture_output=True, text=True, check=False,
        )
        if res.returncode != 0 and ("pyclipper" in res.stderr or "shapely" in res.stderr):
            self.skipTest("Neither pyclipper nor shapely installed")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["operation"], "texture-fill")
        self.assertIn("m ", out["drawing"])


if __name__ == "__main__":
    unittest.main()
