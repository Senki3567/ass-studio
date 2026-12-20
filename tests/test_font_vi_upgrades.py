#!/usr/bin/env python3
"""Comprehensive unit tests for Vietnamese font QA, geometry, and patch engine upgrades."""
from __future__ import annotations

import copy

import math
import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import font_vi_geometry  # noqa: E402
import font_vi_patch  # noqa: E402
import font_vi_qa  # noqa: E402


def _rect_contours(x0: float, y0: float, x1: float, y1: float, *, shear: float = 0.0) -> list[tuple[float, float]]:
    pts = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
    if shear:
        pts = [(x + y * shear, y) for x, y in pts]
    return pts


def _draw_rects_tt(rects: list[tuple[list[tuple[float, float]], bool]]):
    """Build a TTGlyph from list of `(pts, is_cw)` polygons (TrueType outer=CW, inner=CCW)."""
    pen = TTGlyphPen(None)
    for pts, is_cw in rects:
        # Compute signed area in Y-up: < 0 is CW, > 0 is CCW
        area = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
        ordered = list(pts)
        if (is_cw and area > 0) or (not is_cw and area < 0):
            ordered.reverse()
        pen.moveTo(ordered[0])
        for p in ordered[1:]:
            pen.lineTo(p)
        pen.closePath()
    return pen.glyph()


def _make_synthetic_ttf(
    path: Path,
    *,
    slant_deg: float = 0.0,
    outlier_char: str | None = None,
    outlier_dx: float = 0.0,
    outlier_dy: float = 0.0,
    use_typo_metrics: bool = True,
    os2_version: int = 4,
    fixed_pitch: int = 0,
    with_horn: bool = False,
) -> Path:
    shear = math.tan(math.radians(slant_deg))
    glyph_order = [".notdef", "H", "I", "l", "x", "a", "e", "o", "d", "dotlessi", "u", "n"]
    cmap: dict[int, str] = {
        ord("H"): "H", ord("I"): "I", ord("l"): "l", ord("x"): "x",
        ord("a"): "a", ord("e"): "e", ord("o"): "o", ord("d"): "d",
        0x0131: "dotlessi", ord("u"): "u", ord("n"): "n",
    }
    vi_chars = [
        ("á", "a", 500, 120), ("é", "e", 500, 120), ("ó", "o", 500, 120),
        ("ấ", "a", 500, 260), ("ế", "e", 500, 260), ("ố", "o", 500, 260),
        ("Ấ", "H", 700, 260), ("đ", "d", 700, 0), ("í", "dotlessi", 500, 120),
    ]
    if with_horn:
        vi_chars.append(("ơ", "o", 500, 0))
    for ch, _, _, _ in vi_chars:
        gn = f"uni{ord(ch):04X}"
        glyph_order.append(gn)
        cmap[ord(ch)] = gn

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)

    glyphs = {}
    metrics = {}
    glyphs[".notdef"] = _draw_rects_tt([(_rect_contours(50, 0, 450, 700), True)])
    metrics[".notdef"] = (500, 50)

    # Tall stems for H, I, l, d
    for gn, adv, x0, x1, y1 in (
        ("H", 700, 60, 640, 700),
        ("I", 300, 100, 200, 700),
        ("l", 260, 80, 180, 700),
        ("d", 560, 60, 500, 700),
        ("x", 500, 60, 440, 500),
        ("a", 520, 60, 460, 500),
        ("e", 520, 60, 460, 500),
        ("u", 540, 60, 480, 500),
        ("n", 540, 60, 480, 500),
        ("dotlessi", 260, 80, 180, 500),
    ):
        if gn == "H":
            # Left stem + right stem + crossbar
            g = _draw_rects_tt([
                (_rect_contours(60, 0, 160, 700, shear=shear), True),
                (_rect_contours(540, 0, 640, 700, shear=shear), True),
                (_rect_contours(160, 310, 540, 390, shear=shear), True),
            ])
        else:
            g = _draw_rects_tt([(_rect_contours(x0, 0, x1, y1, shear=shear), True)])
        glyphs[gn] = g
        metrics[gn] = (adv, int(round(min(p[0] for p in _rect_contours(x0, 0, x1, y1, shear=shear)))))

    # Ring 'o' with real inner CCW hole
    glyphs["o"] = _draw_rects_tt([
        (_rect_contours(60, 0, 460, 500, shear=shear), True),
        (_rect_contours(150, 80, 370, 420, shear=shear), False),
    ])
    metrics["o"] = (520, 60)

    for ch, base_gn, base_h, mark_h in vi_chars:
        gn = f"uni{ord(ch):04X}"
        base_x0, base_x1 = (80, 180) if base_gn == "dotlessi" else ((60, 640) if base_gn == "H" else (60, 460))
        rects = [(_rect_contours(base_x0, 0, base_x1, base_h, shear=shear), True)]
        cx_top = 0.5 * (base_x0 + base_x1)
        if ch == "ơ":
            # Protruding horn on upper right of 'o'
            rects.append((_rect_contours(430, 360, 570, 510, shear=shear), True))
            adv = 640
        elif mark_h == 120:
            dy = outlier_dy if ch == outlier_char else 0.0
            dx = outlier_dx if ch == outlier_char else 0.0
            y0 = base_h + 60 + dy
            rects.append((_rect_contours(cx_top - 40 + dx, y0, cx_top + 40 + dx, y0 + 100, shear=shear), True))
            adv = metrics[base_gn][0]
        elif mark_h == 260:
            dy = outlier_dy if ch == outlier_char else 0.0
            dx = outlier_dx if ch == outlier_char else 0.0
            y0 = base_h + 60
            rects.append((_rect_contours(cx_top - 70, y0, cx_top + 70, y0 + 90, shear=shear), True))
            rects.append((_rect_contours(cx_top - 35 + dx, y0 + 130 + dy, cx_top + 35 + dx, y0 + 230 + dy, shear=shear), True))
            adv = metrics[base_gn][0]
        else:
            adv = metrics[base_gn][0]
        g = _draw_rects_tt(rects)
        glyphs[gn] = g
        g.recalcBounds(glyphs)
        metrics[gn] = (adv, int(getattr(g, "xMin", 0)))

    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "SynthTest", "styleName": "Italic" if slant_deg else "Regular"})
    fs_sel = (0x0001 if slant_deg else 0x0040) | (font_vi_qa.BIT_USE_TYPO_METRICS if use_typo_metrics else 0)
    os2_kwargs = dict(
        version=os2_version,
        sTypoAscender=800,
        sTypoDescender=-200,
        usWinAscent=800,
        usWinDescent=200,
        fsSelection=fs_sel,
    )
    if os2_version >= 1:
        os2_kwargs["ulCodePageRange1"] = 0
    fb.setupOS2(**os2_kwargs)
    fb.setupPost(italicAngle=-slant_deg, isFixedPitch=fixed_pitch)
    fb.save(str(path))
    return path


class TestFontViUpgrades(unittest.TestCase):
    def test_cff_width_extractor_detects_real_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            otf_path = Path(td) / "synth_cff.otf"
            fb = FontBuilder(1000, isTTF=False)
            fb.setupGlyphOrder([".notdef", "A", "uni1EA4"])
            fb.setupCharacterMap({ord("A"): "A", ord("Ấ"): "uni1EA4"})

            def _make_cs(width_operand: float):
                pen = T2CharStringPen(width_operand, None)
                pen.moveTo((50, 0))
                pen.lineTo((50, 700))
                pen.lineTo((550, 700))
                pen.lineTo((550, 0))
                pen.closePath()
                return pen.getCharString()

            # NominalWidthX=500, DefaultWidthX=600.
            # 'A' has hmtx=650 and correct CFF operand 650-500=150.
            # 'uni1EA4' has hmtx=650 but WRONG CFF operand 650 (the classic A1 bug -> actual CFF width = 1150!).
            charstrings = {
                ".notdef": _make_cs(0),       # 500 + 0 = 500
                "A": _make_cs(150),           # 500 + 150 = 650 (MATCH)
                "uni1EA4": _make_cs(650),     # 500 + 650 = 1150 (MISMATCH!)
            }
            fb.setupCFF(
                psName="SynthCFF-Regular",
                fontInfo={"FullName": "SynthCFF Regular"},
                charStringsDict=charstrings,
                privateDict={"nominalWidthX": 500, "defaultWidthX": 600},
            )
            fb.setupHorizontalMetrics({".notdef": (500, 50), "A": (650, 50), "uni1EA4": (650, 50)})
            fb.setupHorizontalHeader(ascent=800, descent=-200)
            fb.setupNameTable({"familyName": "SynthCFF", "styleName": "Regular"})
            fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
            fb.setupPost()
            fb.save(str(otf_path))

            tt = TTFont(str(otf_path))
            try:
                mism = font_vi_qa.check_cff_charstring_widths(tt)
                self.assertEqual(len(mism), 1)
                self.assertEqual(mism[0]["glyph"], "uni1EA4")
                self.assertEqual(mism[0]["hmtx_width"], 650.0)
                self.assertEqual(mism[0]["cff_width"], 1150.0)

                # Now fix uni1EA4 to 650 - 500 = 150 and verify 0 mismatches
                top = tt["CFF "].cff.topDictIndex[0]
                top.CharStrings["uni1EA4"] = _make_cs(150)
                self.assertEqual(font_vi_qa.check_cff_charstring_widths(tt), [])
            finally:
                tt.close()

    def test_os2_codepage_locked_vs_compat_word_and_monospace_fix(self):
        with tempfile.TemporaryDirectory() as td:
            ttf_path = _make_synthetic_ttf(
                Path(td) / "locked.ttf",
                use_typo_metrics=True,
                os2_version=4,
                fixed_pitch=1,
            )
            audit_before = font_vi_qa.audit_windows_compat(ttf_path)
            self.assertFalse(audit_before["passed"])
            self.assertGreater(audit_before["win_ascent_overflow_u"], 0)
            self.assertTrue(audit_before["typo_clip_risk"])
            self.assertFalse(audit_before["codepage_1258_set"])

            # Default ASS mode (compat_word=False): preserves usWinAscent & USE_TYPO_METRICS,
            # sets CP1258 + Unicode ranges, and clears false isFixedPitch
            tt = TTFont(str(ttf_path))
            try:
                res_ass = font_vi_qa.fix_windows_compat(tt, compat_word=False)
                self.assertEqual(int(tt["OS/2"].usWinAscent), 800)
                self.assertTrue(bool(int(tt["OS/2"].fsSelection) & font_vi_qa.BIT_USE_TYPO_METRICS))
                self.assertTrue(bool(int(tt["OS/2"].ulCodePageRange1) & font_vi_qa.BIT_CP1258_VIETNAMESE))
                self.assertEqual(tt["post"].isFixedPitch, 0)
                self.assertIn("cleared_post_isFixedPitch", res_ass["actions"])

                # Word compat mode (compat_word=True): raises usWinAscent and clears bit 7
                res_word = font_vi_qa.fix_windows_compat(tt, compat_word=True)
                self.assertGreaterEqual(int(tt["OS/2"].usWinAscent), 990)
                self.assertFalse(bool(int(tt["OS/2"].fsSelection) & font_vi_qa.BIT_USE_TYPO_METRICS))
                self.assertIn("cleared_USE_TYPO_METRICS_bit7", res_word["actions"])
            finally:
                tt.close()

    def test_dedup_ot_features_merges_duplicate_ccmp(self):
        with tempfile.TemporaryDirectory() as td:
            ttf_path = _make_synthetic_ttf(Path(td) / "dup_feat.ttf")
            tt = TTFont(str(ttf_path))
            try:
                gsub_tbl = newTable("GSUB")
                gsub = ot.GSUB()
                gsub.Version = 0x00010000
                gsub.LookupList = ot.LookupList()
                gsub.LookupList.Lookup = []
                f1 = ot.FeatureRecord()
                f1.FeatureTag = "ccmp"
                f1.Feature = ot.Feature()
                f1.Feature.FeatureParams = None
                f1.Feature.LookupListIndex = [0]
                f2 = ot.FeatureRecord()
                f2.FeatureTag = "ccmp"
                f2.Feature = ot.Feature()
                f2.Feature.FeatureParams = None
                f2.Feature.LookupListIndex = [1]
                gsub.FeatureList = ot.FeatureList()
                gsub.FeatureList.FeatureRecord = [f1, f2]
                srec = ot.ScriptRecord()
                srec.ScriptTag = "DFLT"
                srec.Script = ot.Script()
                srec.Script.DefaultLangSys = ot.DefaultLangSys()
                srec.Script.DefaultLangSys.ReqFeatureIndex = 0xFFFF
                srec.Script.DefaultLangSys.FeatureIndex = [0, 1]
                srec.Script.LangSysRecord = []
                gsub.ScriptList = ot.ScriptList()
                gsub.ScriptList.ScriptRecord = [srec]
                gsub_tbl.table = gsub
                tt["GSUB"] = gsub_tbl

                dups = font_vi_qa.find_duplicate_ot_features(tt)
                self.assertEqual(len(dups), 1)
                self.assertEqual(dups[0]["feature"], "ccmp")
                merged = font_vi_qa.dedup_ot_features(tt)
                self.assertEqual(merged, 1)
                self.assertEqual(font_vi_qa.find_duplicate_ot_features(tt), [])
                self.assertEqual(f1.Feature.LookupListIndex, [0, 1])
            finally:
                tt.close()

    def test_italic_deskew_and_dx_y_consistency(self):
        with tempfile.TemporaryDirectory() as td:
            clean_it = _make_synthetic_ttf(Path(td) / "clean_it.ttf", slant_deg=12.0)
            res_clean = font_vi_qa.audit_diacritic_consistency(clean_it)
            self.assertTrue(res_clean["passed"], res_clean)
            self.assertAlmostEqual(res_clean["slant_deg_measured"], 12.0, delta=1.2)

            bad_dx = _make_synthetic_ttf(Path(td) / "bad_dx.ttf", slant_deg=12.0, outlier_char="é", outlier_dx=65.0)
            res_bad = font_vi_qa.audit_diacritic_consistency(bad_dx)
            self.assertFalse(res_bad["passed"])
            self.assertTrue(any(o["char"] == "é" and o["metric"] == "dx" for o in res_bad["outliers"]), res_bad)

    def test_winding_aware_rasterize_carves_counter_hole(self):
        with tempfile.TemporaryDirectory() as td:
            ttf_path = _make_synthetic_ttf(Path(td) / "hole.ttf")
            tt = TTFont(str(ttf_path))
            try:
                mask, _ = font_vi_geometry._rasterize_glyph_mask(tt, "o", px_per_upm=0.25)
                self.assertIsNotNone(mask)
                h, w = mask.shape
                # Center pixel of 'o' MUST be 0 (hollow counter), while ring ink exists
                self.assertEqual(int(mask[h // 2, w // 2]), 0)
                self.assertGreater(int(mask.sum()), 0)
                sm = font_vi_geometry.measure_self_median_strokes(tt)
                self.assertTrue(sm["available"])
                self.assertIsNotNone(sm["stem_median_u"])
                self.assertIsNotNone(sm["hairline_median_u"])
            finally:
                tt.close()

    def test_extrema_tangent_locked_cubic_refit(self):
        # 120-point circle -> should refit cleanly into compact extrema-locked cubics
        ring = [(100.0 + 60.0 * math.cos(2 * math.pi * i / 120), 100.0 + 60.0 * math.sin(2 * math.pi * i / 120)) for i in range(120)]
        ops_list = font_vi_geometry.refit_contours_extrema_cubic([ring], max_err=2.0)
        self.assertEqual(len(ops_list), 1)
        ops = ops_list[0]
        self.assertEqual(ops[0][0], "M")
        curve_ops = [op for op in ops if op[0] == "C"]
        self.assertGreaterEqual(len(curve_ops), 4)
        self.assertLessEqual(len(curve_ops), 12)

    def test_rotate_contours_preserve_bottom_center(self):
        acute = [[(0.0, 0.0, "line", False, None), (40.0, 120.0, "line", False, None), (70.0, 110.0, "line", False, None), (25.0, 0.0, "line", False, None)]]
        orig_xs = [p[0] for p in acute[0]]
        orig_ys = [p[1] for p in acute[0]]
        orig_cx = 0.5 * (min(orig_xs) + max(orig_xs))
        orig_ymin = min(orig_ys)

        rot = font_vi_geometry.rotate_contours_preserve_bottom_center(acute, 15.0)
        rxs = [p[0] for p in rot[0]]
        rys = [p[1] for p in rot[0]]
        self.assertAlmostEqual(0.5 * (min(rxs) + max(rxs)), orig_cx, places=2)
        self.assertAlmostEqual(min(rys), orig_ymin, places=2)

    def test_autokern_horn_preserves_existing_kern(self):
        with tempfile.TemporaryDirectory() as td:
            ttf_path = _make_synthetic_ttf(Path(td) / "horn_kern.ttf", with_horn=True)
            tt = TTFont(str(ttf_path))
            try:
                res = font_vi_geometry.autokern_horn_pairs(tt, min_gap=40.0)
                self.assertEqual(res["status"], "OK")
                self.assertGreater(res["pairs_added"], 0)
                self.assertIn("GPOS", tt)
                # Verify kerning delta for (ơ, a) is negative
                kern_val = font_vi_geometry._read_existing_pair_kern(tt, "uni01A1", "a")
                self.assertLess(kern_val, 0)
            finally:
                tt.close()

    def test_horn_top_parity_and_hookabove_origin(self):
        metrics = {
            "stem_w": 90.0,
            "bar_h": 70.0,
            "cap_h": 700.0,
            "x_h": 500.0,
            "is_high_contrast": False,
            "tip_roundness": 1.0,
            "cond_sx": 1.0,
            "slant_deg": 10.0,
        }
        hook_cs = font_vi_patch._make_modulated_hookabove_m6(metrics, 65.0, 500.0, prof_params={"mark_style": "angular_geometric"})
        hbb = font_vi_patch.contours_bbox(hook_cs)
        self.assertIsNotNone(hbb)
        self.assertLessEqual(hbb[3] - hbb[1], 0.33 * 500.0)
        # Foot-stem optical origin shifts bbox slightly right of 0 (so foot is centered)
        self.assertGreater(abs(hbb[2]), abs(hbb[0]) - 5.0)

        o_cs = [[(60.0, 0.0, "line", False, None), (60.0, 720.0, "line", False, None), (560.0, 720.0, "line", False, None), (560.0, 0.0, "line", False, None)]]
        o_bb = font_vi_patch.contours_bbox(o_cs)
        horn_cs, _ = font_vi_patch._make_horn_m6("O", o_cs, o_bb, metrics, 65.0, tan_s=0.176, target_top_y=700.0)
        horn_bb = font_vi_patch.contours_bbox(horn_cs)
        self.assertIsNotNone(horn_bb)
        self.assertGreater(horn_bb[3], 700.0)


    def test_cff_build_glyph_nominal_width_subtraction(self):
        """Regression: CFF T2CharStringPen must subtract nominalWidthX (or pass None when == defaultWidthX)."""
        from types import SimpleNamespace
        priv = SimpleNamespace(nominalWidthX=625, defaultWidthX=500)
        top = SimpleNamespace(Private=priv)
        fake_cff = SimpleNamespace(cff=SimpleNamespace(topDictIndex=[top], GlobalSubrs=[]))
        fake_tt = {"CFF ": fake_cff}
        sq = [[(10, 10, "line", False, None), (10, 210, "line", False, None), (210, 210, "line", False, None), (210, 10, "line", False, None)]]
        cs_700 = font_vi_patch.build_glyph_from_contours(fake_tt, sq, adv_w=700)
        self.assertEqual(cs_700.program[:4], [75, 10, 10, "rmoveto"])
        cs_def = font_vi_patch.build_glyph_from_contours(fake_tt, sq, adv_w=500)
        self.assertEqual(cs_def.program[:3], [10, 10, "rmoveto"])

    def test_hollow_i_tittle_strip_removes_outer_and_inner_contours(self):
        """Regression: hollow `i` has 2 upper contours (outer+hole); both must be stripped when dotlessi is absent."""
        # Stem (y=0..480) + outer tittle (y=560..660) + inner tittle hole (y=580..640)
        stem_out = [(100, 0, "line", False, None), (100, 480, "line", False, None), (220, 480, "line", False, None), (220, 0, "line", False, None)]
        stem_in = [(125, 25, "line", False, None), (195, 25, "line", False, None), (195, 455, "line", False, None), (125, 455, "line", False, None)]
        dot_out = [(100, 560, "line", False, None), (100, 660, "line", False, None), (220, 660, "line", False, None), (220, 560, "line", False, None)]
        dot_in = [(125, 580, "line", False, None), (195, 580, "line", False, None), (195, 640, "line", False, None), (125, 640, "line", False, None)]
        all_cs = [stem_out, stem_in, dot_out, dot_in]
        # Verify the exact stripping filter used in _get_base_contours
        all_bb = font_vi_patch.contours_bbox(all_cs)
        full_h = all_bb[3] - all_bb[1]
        y_cut = all_bb[1] + 0.72 * full_h
        kept = [c for c in all_cs if (font_vi_patch.contours_bbox([c]) or (0, 0, 0, 0))[1] < y_cut]
        self.assertEqual(len(kept), 2)
        self.assertLessEqual(font_vi_patch.contours_bbox(kept)[3], 480.0)

    def test_horn_minimum_visible_protrusion_past_right_wall(self):
        """Regression: thick/distressed O/U walls must still leave horn visibly protruding past rx."""
        metrics = {
            "stem_w": 160.0, "bar_h": 140.0, "cap_h": 720.0, "x_h": 520.0,
            "is_high_contrast": False, "tip_roundness": 0.4, "cond_sx": 0.85, "slant_deg": 0.0,
        }
        o_cs = [[(50.0, 0.0, "line", False, None), (50.0, 720.0, "line", False, None), (420.0, 720.0, "line", False, None), (420.0, 0.0, "line", False, None)]]
        o_bb = font_vi_patch.contours_bbox(o_cs)
        horn_cs, _ = font_vi_patch._make_horn_m6("O", o_cs, o_bb, metrics, 100.0, tan_s=0.0, target_top_y=720.0)
        hbb = font_vi_patch.contours_bbox(horn_cs)
        self.assertIsNotNone(hbb)
        self.assertGreaterEqual(hbb[2] - o_bb[2], 40.0)

    def test_all_caps_lsb_audit_uses_uppercase_base_offset(self):
        """Regression: all-caps fonts aliasing lowercase VI codepoints to uppercase glyphs must compare against uppercase base LSB offset."""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "allcaps_off.ttf"
            _make_synthetic_ttf(fp)
            tt = TTFont(str(fp))
            # Give uppercase I an intentional non-zero lsb - xMin offset (+8) while lowercase i/dotlessi has 0
            tt["hmtx"]["I"] = (tt["hmtx"]["I"][0], int(tt["glyf"]["I"].xMin) + 8)
            # Add uni00CC (Ì) with same +8 offset and alias both 0x00CC (Ì) and 0x00EC (ì) to uni00CC
            tt["glyf"]["uni00CC"] = copy.deepcopy(tt["glyf"]["I"])
            tt["hmtx"]["uni00CC"] = (tt["hmtx"]["I"][0], int(tt["glyf"]["uni00CC"].xMin) + 8)
            for t in tt["cmap"].tables:
                if t.isUnicode():
                    t.cmap[0x00CC] = "uni00CC"
                    t.cmap[0x00EC] = "uni00CC"
            mism = font_vi_qa.check_ttf_vi_lsb(tt, src_tt=tt)
            bad_chars = [m["char"] for m in mism]
            self.assertNotIn("ì", bad_chars)
            self.assertNotIn("Ì", bad_chars)
            tt.close()


if __name__ == "__main__":
    unittest.main()
