import array
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import ttProgram

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import cel_font


def _build_synthetic_ttf(path: Path, upem: int = 1000, with_hinting: bool = True, family: str = "SynthTest") -> None:
    fb = FontBuilder(upem, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A", "O"])
    fb.setupCharacterMap({0x20: "space", 0x41: "A", 0x4F: "O"})

    scale = upem / 1000.0

    def sc(x, y):
        return (int(round(x * scale)), int(round(y * scale)))

    # .notdef empty box
    pen_nd = TTGlyphPen(None)
    pen_nd.moveTo(sc(50, 0))
    pen_nd.lineTo(sc(450, 0))
    pen_nd.lineTo(sc(450, 700))
    pen_nd.lineTo(sc(50, 700))
    pen_nd.closePath()

    # space empty
    pen_sp = TTGlyphPen(None)

    # A simple rectangle
    pen_a = TTGlyphPen(None)
    pen_a.moveTo(sc(100, 0))
    pen_a.lineTo(sc(500, 0))
    pen_a.lineTo(sc(500, 700))
    pen_a.lineTo(sc(100, 700))
    pen_a.closePath()

    # O outer + inner hole (2 contours)
    pen_o = TTGlyphPen(None)
    pen_o.moveTo(sc(100, 0))
    pen_o.lineTo(sc(600, 0))
    pen_o.lineTo(sc(600, 700))
    pen_o.lineTo(sc(100, 700))
    pen_o.closePath()
    pen_o.moveTo(sc(220, 120))
    pen_o.lineTo(sc(220, 580))
    pen_o.lineTo(sc(480, 580))
    pen_o.lineTo(sc(480, 120))
    pen_o.closePath()

    fb.setupGlyf({
        ".notdef": pen_nd.glyph(),
        "space": pen_sp.glyph(),
        "A": pen_a.glyph(),
        "O": pen_o.glyph(),
    })
    fb.setupHorizontalMetrics({
        ".notdef": (int(round(500 * scale)), int(round(50 * scale))),
        "space": (int(round(300 * scale)), 0),
        "A": (int(round(600 * scale)), int(round(100 * scale))),
        "O": (int(round(700 * scale)), int(round(100 * scale))),
    })
    fb.setupHorizontalHeader(ascent=int(round(800 * scale)), descent=int(round(-200 * scale)))
    fb.setupNameTable({
        "familyName": family,
        "styleName": "Regular",
        "uniqueFontIdentifier": f"{family}-Regular-1.0",
        "fullName": f"{family} Regular",
        "psName": f"{family}-Regular",
        "version": "Version 1.0",
    })
    fb.setupOS2()
    fb.setupPost()

    tt = fb.font
    if with_hinting:
        prep = newTable("prep")
        prep.program = ttProgram.Program()
        prep.program.fromAssembly(["PUSHB[ ]", "0", "POP[ ]"])
        tt["prep"] = prep

        fpgm = newTable("fpgm")
        fpgm.program = ttProgram.Program()
        fpgm.program.fromAssembly(["PUSHB[ ]", "1", "POP[ ]"])
        tt["fpgm"] = fpgm

        cvt = newTable("cvt ")
        cvt.values = array.array("h", [0, 100, 200])
        tt["cvt "] = cvt

    tt.save(str(path))
    tt.close()


def _build_synthetic_otf(path: Path) -> None:
    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({0x41: "A"})

    pen_nd = T2CharStringPen(500, None)
    pen_nd.moveTo((50, 0))
    pen_nd.lineTo((450, 0))
    pen_nd.lineTo((450, 700))
    pen_nd.lineTo((50, 700))
    pen_nd.closePath()

    pen_a = T2CharStringPen(600, None)
    pen_a.moveTo((100, 0))
    pen_a.lineTo((500, 0))
    pen_a.lineTo((500, 700))
    pen_a.lineTo((100, 700))
    pen_a.closePath()

    fb.setupCFF(
        psName="SynthOTF-Regular",
        fontInfo={"FullName": "SynthOTF Regular", "FamilyName": "SynthOTF"},
        charStringsDict={".notdef": pen_nd.getCharString(), "A": pen_a.getCharString()},
        privateDict={},
    )
    fb.setupHorizontalMetrics({".notdef": (500, 50), "A": (600, 100)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "SynthOTF", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.save(str(path))


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "cel_font.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class CelFontTests(unittest.TestCase):
    def test_generate_all_off_curve_deterministic_and_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "in.ttf"
            out1 = root / "out1.ttf"
            out2 = root / "out2.ttf"
            out_diff = root / "out_diff.ttf"
            _build_synthetic_ttf(src, upem=1000, with_hinting=True, family="KiteDemo")

            rep1 = cel_font.generate_cel_font(
                src, out1, wobble_px=0.5, step_px=2.0, ref_fontsize=100,
                family_suffix=" Cel", seed=42, strip_hinting=True,
            )
            cel_font.generate_cel_font(
                src, out2, wobble_px=0.5, step_px=2.0, ref_fontsize=100,
                family_suffix=" Cel", seed=42, strip_hinting=True,
            )
            cel_font.generate_cel_font(
                src, out_diff, wobble_px=0.5, step_px=2.0, ref_fontsize=100,
                family_suffix=" Cel", seed=99, strip_hinting=False,
            )

            self.assertEqual(rep1["units_per_em"], 1000)
            self.assertAlmostEqual(rep1["units_per_px"], 10.0)
            self.assertAlmostEqual(rep1["wobble_units"], 5.0)
            self.assertEqual(rep1["glyphs_perturbed"], 3)  # .notdef, A, O
            self.assertEqual(rep1["glyphs_empty_skipped"], 1)  # space
            self.assertEqual(set(rep1["stripped_tables"]), {"prep", "cvt ", "fpgm"})

            tt1 = TTFont(str(out1))
            tt2 = TTFont(str(out2))
            tt_d = TTFont(str(out_diff))
            try:
                # Hinting stripped when requested, kept otherwise
                for tag in ("prep", "cvt ", "fpgm"):
                    self.assertNotIn(tag, tt1)
                    self.assertIn(tag, tt_d)

                # All perturbed contours are strictly all-off-curve (flag bit 0 == 0)
                for gname in (".notdef", "A", "O"):
                    g1 = tt1["glyf"][gname]
                    g2 = tt2["glyf"][gname]
                    gd = tt_d["glyf"][gname]
                    self.assertGreater(g1.numberOfContours, 0)
                    self.assertTrue(all((f & 1) == 0 for f in g1.flags))
                    self.assertEqual(list(g1.coordinates), list(g2.coordinates))
                    self.assertNotEqual(list(g1.coordinates), list(gd.coordinates))

                # O preserves 2 contours (outer + hole)
                self.assertEqual(tt1["glyf"]["O"].numberOfContours, 2)

                # space stays empty
                self.assertEqual(tt1["glyf"]["space"].numberOfContours, 0)

                # name table IDs 1, 2, 3, 4, 6, 16, 17 present & updated on Windows (3, 1, 0x0409)
                nt = tt1["name"]
                for nid in (1, 2, 3, 4, 6, 16, 17):
                    rec = nt.getName(nid, 3, 1, 0x0409)
                    self.assertIsNotNone(rec, f"Missing nameID {nid}")
                self.assertEqual(nt.getName(1, 3, 1, 0x0409).toUnicode(), "KiteDemo Cel")
                self.assertEqual(nt.getName(2, 3, 1, 0x0409).toUnicode(), "Regular")
                self.assertIn("seed42", nt.getName(3, 3, 1, 0x0409).toUnicode())
                self.assertEqual(nt.getName(4, 3, 1, 0x0409).toUnicode(), "KiteDemo Cel Regular")
                self.assertEqual(nt.getName(6, 3, 1, 0x0409).toUnicode(), "KiteDemoCel-Regular")
                self.assertEqual(nt.getName(16, 3, 1, 0x0409).toUnicode(), "KiteDemo Cel")
                self.assertEqual(nt.getName(17, 3, 1, 0x0409).toUnicode(), "Regular")
            finally:
                tt1.close()
                tt2.close()
                tt_d.close()

    def test_upem_parameterization_scales_linearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_1k = root / "in1k.ttf"
            src_2k = root / "in2k.ttf"
            out_1k = root / "out1k.ttf"
            out_2k = root / "out2k.ttf"
            _build_synthetic_ttf(src_1k, upem=1000, with_hinting=False)
            _build_synthetic_ttf(src_2k, upem=2048, with_hinting=False)

            r1 = cel_font.generate_cel_font(src_1k, out_1k, wobble_px=0.5, step_px=4.0, ref_fontsize=120, seed=7)
            r2 = cel_font.generate_cel_font(src_2k, out_2k, wobble_px=0.5, step_px=4.0, ref_fontsize=120, seed=7)

            self.assertAlmostEqual(r1["wobble_units"], 0.5 * 1000.0 / 120.0)
            self.assertAlmostEqual(r2["wobble_units"], 0.5 * 2048.0 / 120.0)
            self.assertAlmostEqual(r2["units_per_px"] / r1["units_per_px"], 2048.0 / 1000.0)

            # Same contour point count (step_px is in ref-fontsize pixels, invariant to UPEM)
            t1, t2 = TTFont(str(out_1k)), TTFont(str(out_2k))
            try:
                c1 = len(t1["glyf"]["A"].coordinates)
                c2 = len(t2["glyf"]["A"].coordinates)
                self.assertEqual(c1, c2)
            finally:
                t1.close()
                t2.close()

    def test_rejects_cff_otf_with_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            otf = root / "in.otf"
            out = root / "out.ttf"
            _build_synthetic_otf(otf)

            proc = _run_cli(str(otf), "--out", str(out))
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("glyf", proc.stderr)
            self.assertIn("CFF", proc.stderr)

    def test_cli_end_to_end_and_unicode_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "in.ttf"
            out = root / "out.ttf"
            _build_synthetic_ttf(src, upem=1000, with_hinting=True, family="Test")

            proc = _run_cli(
                str(src), "--out", str(out),
                "--wobble-px", "0.45", "--step-px", "2.0", "--ref-fontsize", "120",
                "--family-suffix", " Việt", "--seed", "12", "--strip-hinting",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(out.is_file())
            self.assertEqual(data["names"]["1"], "Test Việt")
            self.assertEqual(data["stripped_tables"], ["prep", "cvt ", "fpgm"])


if __name__ == "__main__":
    unittest.main()
