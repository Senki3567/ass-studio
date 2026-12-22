import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ass_tools
import studio_pipeline
import visual_evidence


CLEAN_SIGN_ASS = """[Script Info]
Title: Sign Gate Test
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
LayoutResX: 1920
LayoutResY: 1080
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:00.00,Default,SECTION,0,0,0,_aegi_folddata:1;0,=== SIGN ===
Dialogue: 0,0:00:01.00,0:00:01.04,Default,Sign_Text,0,0,0,,{\\an5\\pos(960,540)\\fnArial\\fs60\\i0\\u0\\s0\\fe1\\bord0\\shad0\\c&HFFFFFF&}TEST
Dialogue: 0,0:00:01.04,0:00:01.08,Default,Sign_Text,0,0,0,,{\\an5\\pos(960,540)\\fnArial\\fs60\\i0\\u0\\s0\\fe1\\bord0\\shad0.0001\\4a&H00&\\ko0\\c&HFFFFFF&}TEST
Comment: 0,0:00:00.00,0:00:00.00,Default,SECTION,0,0,0,_aegi_folddata:-1,=== END SIGN ===
"""

BROKEN_SIGN_ASS = """[Script Info]
Title: Broken Sign
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:00.00,Default,SECTION,0,0,0,_aegi_folddata:1;0,=== UNCLOSED ===
Dialogue: 0,0:00:01.00,0:00:01.05,Default,,0,0,0,,{\\pos(960,540)}MISSING OVERRIDES
Dialogue: 0,0:00:01.04,0:00:01.08,Default,,0,0,0,,{\\pos(960,540)}OVERLAP
"""


class TestDeliveryGates(unittest.TestCase):
    def test_style_torture_static_pass_and_fail(self):
        with tempfile.TemporaryDirectory() as td:
            clean_p = Path(td) / "clean.ass"
            bad_p = Path(td) / "bad.ass"
            clean_p.write_text(CLEAN_SIGN_ASS, encoding="utf-8")
            bad_p.write_text(BROKEN_SIGN_ASS, encoding="utf-8")

            res_ok = ass_tools.audit_style_independence(ass_tools.Document.read(str(clean_p)))
            self.assertEqual(res_ok["status"], "PASS")
            self.assertEqual(res_ok["events_checked"], 2)
            self.assertEqual(res_ok["static_issues_count"], 0)

            res_bad = ass_tools.audit_style_independence(ass_tools.Document.read(str(bad_p)))
            self.assertEqual(res_bad["status"], "FAIL")
            self.assertEqual(res_bad["static_issues_count"], 2)
            self.assertIn("\\an", res_bad["findings"][0]["missing_tags"])
            self.assertIn("\\fe", res_bad["findings"][0]["missing_tags"])

    def test_fbf_audit_pass_and_fail_and_micro_values(self):
        with tempfile.TemporaryDirectory() as td:
            clean_p = Path(td) / "clean.ass"
            bad_p = Path(td) / "bad.ass"
            clean_p.write_text(CLEAN_SIGN_ASS, encoding="utf-8")
            bad_p.write_text(BROKEN_SIGN_ASS, encoding="utf-8")

            ok = ass_tools.audit_fbf(ass_tools.Document.read(str(clean_p)))
            self.assertEqual(ok["status"], "PASS")
            self.assertEqual(ok["fbf_runs_count"], 1)
            self.assertEqual(len(ok["overlaps"]), 0)
            self.assertEqual(len(ok["fold_issues"]), 0)
            self.assertEqual(len(ok["protected_micro_value_lines"]), 1)

            bad = ass_tools.audit_fbf(ass_tools.Document.read(str(bad_p)))
            self.assertEqual(bad["status"], "FAIL")
            self.assertEqual(len(bad["overlaps"]), 1)
            self.assertEqual(len(bad["fold_issues"]), 1)
            self.assertEqual(len(bad["blank_actor_fbf_lines"]), 2)

    def test_mpv_probe_unknown_when_mpv_missing(self):
        with tempfile.TemporaryDirectory() as td:
            ass_p = Path(td) / "clean.ass"
            vid_p = Path(td) / "dummy.mkv"
            ass_p.write_text(CLEAN_SIGN_ASS, encoding="utf-8")
            vid_p.write_bytes(b"fake")
            with mock.patch("shutil.which", return_value=None):
                res = visual_evidence.mpv_probe(str(ass_p), str(vid_p), times_sec=[1.0])
            self.assertEqual(res["schema"], "ass-studio.mpv-probe.v1")
            self.assertEqual(res["status"], "UNKNOWN")
            self.assertEqual(res["reason"], "mpv_not_installed")

    def test_deliver_gate_sign_pass_and_paste_snippet(self):
        with tempfile.TemporaryDirectory() as td:
            ass_p = Path(td) / "clean.ass"
            paste_p = Path(td) / "paste.txt"
            ass_p.write_text(CLEAN_SIGN_ASS, encoding="utf-8")

            res = studio_pipeline.run_deliver_gate(
                str(ass_p),
                mode="sign",
                output_profile="paste-snippet",
                paste_out=str(paste_p),
            )
            self.assertEqual(res["schema"], "ass-studio.deliver-gate.v1")
            self.assertEqual(res["verdict"], "PASS")
            self.assertEqual(res["checks"]["fbf_audit"]["status"], "PASS")
            self.assertEqual(res["checks"]["style_torture"]["status"], "PASS")
            snippet = paste_p.read_text(encoding="utf-8")
            self.assertNotIn("[Script Info]", snippet)
            self.assertIn("Dialogue: 0,0:00:01.00,0:00:01.04", snippet)

    def test_deliver_gate_cli_strict_fail_and_schemas(self):
        with tempfile.TemporaryDirectory() as td:
            bad_p = Path(td) / "bad.ass"
            bad_p.write_text(BROKEN_SIGN_ASS, encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "studio_pipeline.py"),
                    "deliver-gate",
                    str(bad_p),
                    "--mode",
                    "sign",
                    "--strict",
                    "--compact",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 3)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["verdict"], "FAIL")
            self.assertGreaterEqual(len(payload["blockers"]), 2)

        for cmd in (
            [sys.executable, str(SCRIPTS_DIR / "visual_evidence.py"), "mpv-probe", "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "style-torture", "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "fbf-audit", "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "deliver-gate", "--schema", "--compact"],
        ):
            p = subprocess.run(cmd, capture_output=True, text=True, check=True)
            data = json.loads(p.stdout)
            self.assertEqual(data["schema"], "ass-studio.cli-schema.v1")


if __name__ == "__main__":
    unittest.main()
