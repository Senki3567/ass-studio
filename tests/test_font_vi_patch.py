"""End-to-end tests for font_vi_patch.py (plan, patch TTF/CFF/vi=0, tweak, verify, export-svg, render-p1)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts" if (ROOT / "scripts").is_dir() else ROOT
VENV_PY = next(
    (
        p for p in (
            ROOT / ".venv/bin/python",
            Path.home() / ".local/share/ass-studio/.venv/bin/python",
        ) if p.exists()
    ),
    None,
)
PY = str(VENV_PY if VENV_PY else sys.executable)
CLI = str(SCRIPTS / "font_vi_patch.py")

LATO_NV = "/home/cuongba956/.local/share/fonts/Lato-Bold_0.ttf"
CABIN_BI_NV = "/home/cuongba956/.local/share/fonts/cabinbolditalic_0_0_0_0_0_0_0_0_0_0_0_0_0_0.ttf"
LIFE_OTF = "/home/cuongba956/.local/share/fonts/LifeLTStd-Bold.otf"
YIKES_NV = "/home/cuongba956/.local/share/fonts/YIKES!.TTF"
CRAYON_NV = "/home/cuongba956/.local/share/fonts/DK Crayon Crumble.ttf"

BODONI_H12 = "/home/cuongba956/.local/share/fonts/aa_amakara_sample.ttf"
BRUSH_H12 = "/home/cuongba956/.local/share/fonts/BRUSHSCI.TTF"
LIBEL_H12 = "/home/cuongba956/.local/share/fonts/domfortresscasual.ttf"
FUTURE_H12 = "/home/cuongba956/.local/share/fonts/Future Earth v2.ttf"
JABJAI_H12 = "/home/cuongba956/.local/share/fonts/happy sans_0.ttf"
GRUNGE_H12 = "/home/cuongba956/.local/share/fonts/28 Days Later.ttf"
FRESHMAN_H12 = "/home/cuongba956/.local/share/fonts/bluestone.ttf"
HAIRLINE_H12 = "/home/cuongba956/.local/share/fonts/cherrycreamsoda.ttf"
BLACKLETTER_H12 = "/home/cuongba956/.local/share/fonts/gothic.ttf"
PIXEL_H12 = "/home/cuongba956/.local/share/fonts/ADDLG___.TTF"
MINION_H12 = "/home/cuongba956/.local/share/fonts/MinionPro-SemiboldCnIt.otf"
THUNDER_NV = "/home/cuongba956/.local/share/fonts/A Love of Thunder.ttf"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import font_vi_patch as fvp  # noqa: E402
import font_db  # noqa: E402
from fontTools.ttLib import TTFont  # noqa: E402


def _run_cli(*args: str) -> dict:
    proc = subprocess.run([PY, CLI, *args], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


class FontViPatchTests(unittest.TestCase):
    def test_plan_routing(self):
        if Path(LATO_NV).exists():
            res = _run_cli("plan", LATO_NV, "--text", "Đêm Hè Rực Rỡ")
            self.assertIn(res["verdict"], ("USE_EXISTING_VI", "GO_SIGN_PATCH"))
            self.assertEqual(res["sfnt"]["outline_format"], "glyf")
        if Path(LIFE_OTF).exists():
            res = _run_cli("plan", LIFE_OTF, "--text", "Đêm Hè Rực Rỡ")
            self.assertEqual(res["sfnt"]["outline_format"], "CFF")
            self.assertIn(res["verdict"], ("CONDITIONAL_SIGN_PATCH", "GO_SIGN_PATCH", "USE_EXISTING_VI"))
        if Path(CRAYON_NV).exists():
            res = _run_cli("plan", CRAYON_NV, "--text", "Đêm Hè Ề")
            self.assertEqual(res["verdict"], "BLOCK_TO_P1_OR_TWIN")

    def test_patch_verify_and_ass_ttf(self):
        if not Path(LATO_NV).exists():
            self.skipTest("Lato-Bold_0.ttf not present")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ass_in = td_p / "in.ass"
            ass_out = td_p / "out.ass"
            # Include NFD text ("De\u0302m") and a [Fonts] section to verify NFC + [Fonts] preservation
            ass_in.write_text(
                "[Script Info]\nScriptType: v4.00+\n\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, Bold, Italic\n"
                "Style: Sign,Lato,60,-1,0\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:03.00,Sign,,0,0,0,,{\\fnLato\\b1}Đe\u0302m He\u0300 Ơ Ư Ề Ặ{\\b0}\n\n"
                "[Fonts]\nfontname: dummy.ttf\n[dummy_uuencode_line]\n",
                encoding="utf-8",
            )
            recipe = td_p / "recipe.json"
            out_font = td_p / "Lato_VI.ttf"
            res = _run_cli(
                "patch", LATO_NV,
                "--ass", str(ass_in), "--style", "Sign",
                "--scope", "sign", "--out-font", str(out_font),
                "--save-recipe", str(recipe), "--patch-ass", str(ass_out),
            )
            self.assertEqual(res["outline_format"], "glyf")
            self.assertTrue(out_font.exists())
            self.assertTrue(recipe.exists())

            ass_txt = ass_out.read_text(encoding="utf-8")
            self.assertIn(res["new_family_name"], ass_txt)
            self.assertIn("Style: Sign," + res["new_family_name"] + ",60,0,0", ass_txt)
            self.assertIn("Đêm Hè Ơ Ư Ề Ặ", ass_txt)
            self.assertIn("[dummy_uuencode_line]", ass_txt)

            ver = _run_cli("verify", LATO_NV, str(out_font), "--text", "HANOI 1995 Đêm Hè Ơ Ư Ề Ặ")
            self.assertTrue(ver["win_locked"])
            self.assertEqual(ver["base_px_diff"], 0)
            self.assertEqual(ver["missing_vi"], [])
            self.assertEqual(ver["collisions"], 0)

    def test_pair6_and_jabjai_3d_hollow_fixes(self):
        txt = "ĐÊM HÈ RỰC RỠ ỔN ÁP Ậ Ằ Ề Ỗ Ự Đ đ Ơ ơ Ư ư Ả Ỉ Ị ớ ừ ự"
        if Path(THUNDER_NV).exists():
            with tempfile.TemporaryDirectory() as td:
                out_p6 = Path(td) / "Thunder_VI.ttf"
                res = _run_cli("patch", THUNDER_NV, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_p6))
                self.assertEqual(res["resolved_profile"], "distressed_textured")
                self.assertNotEqual(res["donor_family"], "parametric_synth")
                ver = _run_cli("verify", THUNDER_NV, str(out_p6), "--text", "HANOI 1995 " + txt)
                self.assertEqual(ver["base_px_diff"], 0)
                self.assertEqual(ver["collisions"], 0)
                tt = TTFont(str(out_p6))
                cm = tt.getBestCmap()
                o_bb = fvp.contours_bbox(fvp.extract_decomposed_contours(tt, cm[ord("Ổ")]))
                h_bb = fvp.contours_bbox(fvp.extract_decomposed_contours(tt, cm[ord("H")]))
                self.assertLessEqual((o_bb[3] - o_bb[1]) / max(1.0, h_bb[3] - h_bb[1]), 1.68)
                tt.close()

        if Path(JABJAI_H12).exists():
            with tempfile.TemporaryDirectory() as td:
                out_j = Path(td) / "Jabjai_VI.ttf"
                res = _run_cli("patch", JABJAI_H12, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_j))
                self.assertEqual(res["resolved_profile"], "hollow_outline")
                self.assertGreater(res.get("hollow_shadow_dx", 0.0), 10.0)
                ver = _run_cli("verify", JABJAI_H12, str(out_j), "--text", "HANOI 1995 " + txt)
                self.assertEqual(ver["base_px_diff"], 0)
                self.assertEqual(ver["collisions"], 0)
                self.assertGreaterEqual(ver["weld_audit"]["Đ"]["ccw"], 1)
                self.assertGreaterEqual(ver["weld_audit"]["Ơ"]["ccw"], 1)
                tt = TTFont(str(out_j))
                cm = tt.getBestCmap()
                o_cs = fvp.extract_decomposed_contours(tt, cm[ord("Ổ")])
                self.assertGreaterEqual(sum(1 for c in o_cs if fvp.signed_area(c) > 0), 2)
                tt.close()

                out_j0 = Path(td) / "Jabjai_Flat_VI.ttf"
                res0 = _run_cli(
                    "patch", JABJAI_H12, "--profile", "hollow_outline",
                    "--set", "hollow_shadow_dx=0", "--set", "hollow_shadow_dy=0",
                    "--scope", "sign", "--text", txt, "--out-font", str(out_j0),
                )
                self.assertEqual(res0["hollow_shadow_dx"], 0.0)
                self.assertEqual(res0["hollow_shadow_dy"], 0.0)
            self.assertEqual(ver["weld_audit"]["Đ"]["cw"], 1)
            self.assertEqual(ver["weld_audit"]["Ư"]["cw"], 1)

    def test_patch_verify_otf_cff(self):
        if not Path(LIFE_OTF).exists():
            self.skipTest("LifeLTStd-Bold.otf not present")
        with tempfile.TemporaryDirectory() as td:
            out_font = Path(td) / "Life_VI.otf"
            txt = "Đêm Hè Rực Rỡ Ơ ơ Ư ư Ề Ậ"
            res = _run_cli("patch", LIFE_OTF, "--scope", "sign", "--text", txt, "--out-font", str(out_font))
            self.assertEqual(res["outline_format"], "CFF")
            ver = _run_cli("verify", LIFE_OTF, str(out_font), "--text", "HANOI 1995 " + txt)
            self.assertTrue(ver["win_locked"])
            self.assertEqual(ver["base_px_diff"], 0)
            self.assertEqual(ver["missing_vi"], [])
            self.assertEqual(ver["collisions"], 0)

    def test_pair6_and_jabjai_3d_hollow_fixes(self):
        txt = "ĐÊM HÈ RỰC RỠ ỔN ÁP Ậ Ằ Ề Ỗ Ự Đ đ Ơ ơ Ư ư Ả Ỉ Ị ớ ừ ự"
        if Path(THUNDER_NV).exists():
            with tempfile.TemporaryDirectory() as td:
                out_p6 = Path(td) / "Thunder_VI.ttf"
                res = _run_cli("patch", THUNDER_NV, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_p6))
                self.assertEqual(res["resolved_profile"], "distressed_textured")
                self.assertNotEqual(res["donor_family"], "parametric_synth")
                ver = _run_cli("verify", THUNDER_NV, str(out_p6), "--text", "HANOI 1995 " + txt)
                self.assertEqual(ver["base_px_diff"], 0)
                self.assertEqual(ver["collisions"], 0)
                tt = TTFont(str(out_p6))
                cm = tt.getBestCmap()
                o_bb = fvp.contours_bbox(fvp.extract_decomposed_contours(tt, cm[ord("Ổ")]))
                h_bb = fvp.contours_bbox(fvp.extract_decomposed_contours(tt, cm[ord("H")]))
                self.assertLessEqual((o_bb[3] - o_bb[1]) / max(1.0, h_bb[3] - h_bb[1]), 1.68)
                tt.close()

        if Path(JABJAI_H12).exists():
            with tempfile.TemporaryDirectory() as td:
                out_j = Path(td) / "Jabjai_VI.ttf"
                res = _run_cli("patch", JABJAI_H12, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_j))
                self.assertEqual(res["resolved_profile"], "hollow_outline")
                self.assertGreater(res.get("hollow_shadow_dx", 0.0), 10.0)
                ver = _run_cli("verify", JABJAI_H12, str(out_j), "--text", "HANOI 1995 " + txt)
                self.assertEqual(ver["base_px_diff"], 0)
                self.assertEqual(ver["collisions"], 0)
                self.assertGreaterEqual(ver["weld_audit"]["Đ"]["ccw"], 1)
                self.assertGreaterEqual(ver["weld_audit"]["Ơ"]["ccw"], 1)
                tt = TTFont(str(out_j))
                cm = tt.getBestCmap()
                o_cs = fvp.extract_decomposed_contours(tt, cm[ord("Ổ")])
                self.assertGreaterEqual(sum(1 for c in o_cs if fvp.signed_area(c) > 0), 2)
                tt.close()

                out_j0 = Path(td) / "Jabjai_Flat_VI.ttf"
                res0 = _run_cli(
                    "patch", JABJAI_H12, "--profile", "hollow_outline",
                    "--set", "hollow_shadow_dx=0", "--set", "hollow_shadow_dy=0",
                    "--scope", "sign", "--text", txt, "--out-font", str(out_j0),
                )
                self.assertEqual(res0["hollow_shadow_dx"], 0.0)
                self.assertEqual(res0["hollow_shadow_dy"], 0.0)

    def test_patch_vi0_and_tweak_roundtrip(self):
        if not Path(YIKES_NV).exists():
            self.skipTest("YIKES!.TTF not present")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            recipe = td_p / "yikes_recipe.json"
            out_font = td_p / "Yikes_VI.ttf"
            txt = "Đêm Hè Ơ Ư Ề ỏ ả"
            _run_cli("patch", YIKES_NV, "--scope", "sign", "--text", txt, "--out-font", str(out_font), "--save-recipe", str(recipe))

            sheet_png = td_p / "sheet.png"
            bord4_png = td_p / "bord4.png"
            tw = _run_cli(
                "tweak", str(recipe),
                "--set", "marks.hookabove.sx=1.15",
                "--set", "glyphs.Ề.dy_tone=30",
                "--set", "global.dcroat_bar_thickness_mult=1.2",
                "--rebuild", "--out-font", str(out_font),
                "--text", "HANOI 1995 " + txt,
                "--verify-sheet", str(sheet_png),
                "--verify-bord4", str(bord4_png),
            )
            self.assertEqual(tw["status"], "recipe_updated")
            self.assertTrue(tw["verify"]["win_locked"])
            self.assertEqual(tw["verify"]["base_px_diff"], 0)
            self.assertEqual(tw["verify"]["collisions"], 0)
            self.assertEqual(tw["verify"]["weld_audit"]["Đ"]["cw"], 1)
            self.assertTrue(sheet_png.exists() and sheet_png.stat().st_size > 1000)
            self.assertTrue(bord4_png.exists() and bord4_png.stat().st_size > 1000)

            r_saved = json.loads(recipe.read_text(encoding="utf-8"))
            self.assertEqual(r_saved["marks"]["hookabove"]["sx"], 1.15)
            self.assertEqual(r_saved["glyphs"]["Ề"]["dy_tone"], 30)
            self.assertEqual(r_saved["global"]["dcroat_bar_thickness_mult"], 1.2)

    def test_export_svg_and_render_p1(self):
        if not Path(LATO_NV).exists():
            self.skipTest("Lato-Bold_0.ttf not present")
        with tempfile.TemporaryDirectory() as td:
            svg_res = _run_cli("export-svg", LATO_NV, "--chars", "H,A", "--out-dir", td)
            self.assertEqual(len(svg_res["exported"]), 2)
            self.assertTrue(Path(svg_res["exported"][0]).exists())
        p1_res = _run_cli("render-p1", LATO_NV, "--text", "HANOI", "--fontsize", "64")
        self.assertTrue(p1_res["drawing"].startswith("{\\p1}m "))
        self.assertGreater(p1_res["width_px"], 50.0)

    def test_list_profiles_and_schema(self):
        res = _run_cli("--list-profiles")
        self.assertEqual(res["schema"], "ass-studio.vi-patch-profiles.v1")
        expected_profiles = {
            "auto", "standard_sans", "high_contrast_serif", "script_italic",
            "condensed_narrow", "wide_heavy_display", "hollow_outline",
            "distressed_textured", "allcaps_compact", "hairline_light",
            "angular_pixel_display",
        }
        self.assertEqual(set(res["profiles"].keys()), expected_profiles)
        for pname in expected_profiles - {"auto"}:
            params = res["profiles"][pname]["params"]
            for key in (
                "stack_layout", "mark_scale_x", "mark_scale_y", "gap_base_mult",
                "gap_stack_mult", "horn_attach", "dcroat_mode", "hollow_mode",
                "texture_mode", "donor_policy", "weight_match_mode", "slant_follow",
                "min_stroke_floor", "eth_verify",
            ):
                self.assertIn(key, params, f"Missing {key} in profile {pname}")

    def test_analyze_font_profile_and_structural_guards(self):
        self.assertEqual(fvp.expected_components("ị", src_i_comps=1), 2)
        self.assertEqual(fvp.expected_components("ị", src_i_comps=2), 3)

        db_path = font_db.resolve_db_path(None)
        cases = [
            (LATO_NV, "standard_sans", False),
            (BODONI_H12, "high_contrast_serif", False),
            (BRUSH_H12, "script_italic", False),
            (LIBEL_H12, "condensed_narrow", False),
            (FUTURE_H12, "wide_heavy_display", False),
            (JABJAI_H12, "hollow_outline", False),
            (GRUNGE_H12, "distressed_textured", False),
            (FRESHMAN_H12, "allcaps_compact", False),
            (HAIRLINE_H12, "hairline_light", True),
            (BLACKLETTER_H12, "angular_pixel_display", False),
            (PIXEL_H12, "angular_pixel_display", False),
            (MINION_H12, "high_contrast_serif", False),
        ]
        for fp, expected_prof, expected_hair in cases:
            if not Path(fp).exists():
                continue
            with tempfile.TemporaryDirectory() as td:
                wp, wi = fvp._prepare_working_sfnt(fp, 0, td)
                tt = TTFont(wp, fontNumber=wi, recalcBBoxes=False)
                meta = fvp._lookup_or_extract_src_meta(fp, 0, db_path)
                metrics = fvp._measure_metrics_m7(tt, wp, wi, src_meta=meta)
                analysis = fvp.analyze_font_profile(tt, metrics, src_meta=meta)
                self.assertEqual(analysis["profile"], expected_prof, f"{Path(fp).name}: {analysis}")
                self.assertEqual(analysis["is_hairline"], expected_hair, f"hairline mismatch on {Path(fp).name}")
                if fp == BLACKLETTER_H12:
                    self.assertTrue(analysis["is_blackletter"])
                    self.assertEqual(metrics["slant_deg"], 0.0)
                    self.assertFalse(fvp._eth_matches_D(tt, tt.getBestCmap() or {}))
                if fp == GRUNGE_H12:
                    self.assertEqual(metrics["slant_deg"], 0.0)
                if fp == PIXEL_H12:
                    self.assertTrue(analysis["is_pixel"])
                    self.assertEqual(analysis["pixel_grid_step"], 100.0)
                if fp == MINION_H12:
                    self.assertLess(metrics["cond_sx"], 0.96)
                if fp == LATO_NV:
                    self.assertTrue(fvp._eth_matches_D(tt, tt.getBestCmap() or {}))
                tt.close()

    def test_cli_profile_set_and_recipe_persistence(self):
        if not Path(LATO_NV).exists():
            self.skipTest("Lato-Bold_0.ttf not present")
        plan_res = _run_cli("plan", LATO_NV, "--profile", "auto", "--set", "stack_layout=compact_side")
        self.assertEqual(plan_res["detected_profile"], "standard_sans")
        self.assertEqual(plan_res["profile_params"]["stack_layout"], "compact_side")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            rec_p = td_p / "rec.json"
            out_f = td_p / "out.ttf"
            txt = "Đêm Ề Ổ"
            res = _run_cli(
                "patch", LATO_NV, "--scope", "sign", "--text", txt,
                "--profile", "condensed_narrow",
                "--set", "mark_scale_x=0.64",
                "--set", "stack_layout=compact_side",
                "--out-font", str(out_f), "--save-recipe", str(rec_p),
            )
            self.assertEqual(res["resolved_profile"], "condensed_narrow")
            saved = json.loads(rec_p.read_text(encoding="utf-8"))
            self.assertEqual(saved["profile"], "condensed_narrow")
            self.assertEqual(saved["resolved_profile"], "condensed_narrow")
            self.assertEqual(saved["profile_overrides"]["mark_scale_x"], 0.64)
            self.assertEqual(saved["profile_params"]["mark_scale_x"], 0.64)
            self.assertEqual(saved["profile_params"]["stack_layout"], "compact_side")

            tw = _run_cli(
                "tweak", str(rec_p),
                "--profile", "standard_sans",
                "--reset", "mark_scale_x",
                "--set", "gap_stack_mult=0.88",
                "--rebuild", "--out-font", str(out_f),
            )
            self.assertEqual(tw["rebuild"]["resolved_profile"], "standard_sans")
            saved2 = json.loads(rec_p.read_text(encoding="utf-8"))
            self.assertEqual(saved2["profile"], "standard_sans")
            self.assertEqual(saved2["resolved_profile"], "standard_sans")
            self.assertNotIn("mark_scale_x", saved2["profile_overrides"])
            self.assertEqual(saved2["profile_params"]["gap_stack_mult"], 0.88)

    def test_m7_extreme_archetypes_verify(self):
        txt = "Đêm Ậ Ằ Ề Ỗ Ự Đ đ Ơ ơ Ư ư ả ỉ ị"
        targets = [
            (JABJAI_H12, "hollow_outline"),
            (HAIRLINE_H12, "hairline_light"),
            (BLACKLETTER_H12, "angular_pixel_display"),
            (PIXEL_H12, "angular_pixel_display"),
        ]
        for fp, expected_prof in targets:
            if not Path(fp).exists():
                continue
            with tempfile.TemporaryDirectory() as td:
                out_f = Path(td) / "out.ttf"
                res = _run_cli("patch", fp, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_f))
                self.assertEqual(res["resolved_profile"], expected_prof)
                ver = _run_cli("verify", fp, str(out_f), "--text", "HANOI 1995 " + txt)
                self.assertTrue(ver["win_locked"], fp)
                self.assertEqual(ver["base_px_diff"], 0, fp)
                self.assertEqual(ver["missing_vi"], [], fp)
                self.assertEqual(ver["fake_cmap"], 0, fp)
                self.assertEqual(ver["collisions"], 0, fp)
                if fp == JABJAI_H12:
                    # Hollow Đ and Ơ must retain interior CCW hollow cutouts
                    self.assertGreaterEqual(ver["weld_audit"]["Đ"]["ccw"], 1)
                    self.assertGreaterEqual(ver["weld_audit"]["Ơ"]["ccw"], 1)

    def test_italic_base_px_diff_zero_regression(self):
        if not Path(CABIN_BI_NV).exists():
            self.skipTest("Cabin Bold Italic not present")
        with tempfile.TemporaryDirectory() as td:
            out_f = Path(td) / "CabinBI_VI.ttf"
            txt = "Đêm Hè Rực Rỡ Ơ ơ Ư ư Ề Ỗ"
            _run_cli("patch", CABIN_BI_NV, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_f))
            ver = _run_cli("verify", CABIN_BI_NV, str(out_f), "--text", "HANOI 1995 " + txt)
            self.assertTrue(ver["win_locked"])
            self.assertEqual(ver["base_px_diff"], 0)
            self.assertEqual(ver["missing_vi"], [])
            self.assertEqual(ver["collisions"], 0)

    def test_pair6_and_jabjai_3d_hollow_fixes(self):
        txt = "ĐÊM HÈ RỰC RỠ ỔN ÁP Ậ Ằ Ề Ỗ Ự Đ đ Ơ ơ Ư ư Ả Ỉ Ị ớ ừ ự"
        if Path(THUNDER_NV).exists():
            with tempfile.TemporaryDirectory() as td:
                out_p6 = Path(td) / "Thunder_VI.ttf"
                res = _run_cli("patch", THUNDER_NV, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_p6))
                self.assertEqual(res["resolved_profile"], "distressed_textured")
                self.assertNotEqual(res["donor_family"], "parametric_synth")
                ver = _run_cli("verify", THUNDER_NV, str(out_p6), "--text", "HANOI 1995 " + txt)
                self.assertEqual(ver["base_px_diff"], 0)
                self.assertEqual(ver["collisions"], 0)
                tt = TTFont(str(out_p6))
                cm = tt.getBestCmap()
                o_bb = fvp.contours_bbox(fvp.extract_decomposed_contours(tt, cm[ord("Ổ")]))
                h_bb = fvp.contours_bbox(fvp.extract_decomposed_contours(tt, cm[ord("H")]))
                self.assertLessEqual((o_bb[3] - o_bb[1]) / max(1.0, h_bb[3] - h_bb[1]), 1.68)
                tt.close()

        if Path(JABJAI_H12).exists():
            with tempfile.TemporaryDirectory() as td:
                out_j = Path(td) / "Jabjai_VI.ttf"
                res = _run_cli("patch", JABJAI_H12, "--profile", "auto", "--scope", "sign", "--text", txt, "--out-font", str(out_j))
                self.assertEqual(res["resolved_profile"], "hollow_outline")
                self.assertGreater(res.get("hollow_shadow_dx", 0.0), 10.0)
                ver = _run_cli("verify", JABJAI_H12, str(out_j), "--text", "HANOI 1995 " + txt)
                self.assertEqual(ver["base_px_diff"], 0)
                self.assertEqual(ver["collisions"], 0)
                self.assertGreaterEqual(ver["weld_audit"]["Đ"]["ccw"], 1)
                self.assertGreaterEqual(ver["weld_audit"]["Ơ"]["ccw"], 1)
                tt = TTFont(str(out_j))
                cm = tt.getBestCmap()
                o_cs = fvp.extract_decomposed_contours(tt, cm[ord("Ổ")])
                self.assertGreaterEqual(sum(1 for c in o_cs if fvp.signed_area(c) > 0), 2)
                tt.close()

                out_j0 = Path(td) / "Jabjai_Flat_VI.ttf"
                res0 = _run_cli(
                    "patch", JABJAI_H12, "--profile", "hollow_outline",
                    "--set", "hollow_shadow_dx=0", "--set", "hollow_shadow_dy=0",
                    "--scope", "sign", "--text", txt, "--out-font", str(out_j0),
                )
                self.assertEqual(res0["hollow_shadow_dx"], 0.0)
                self.assertEqual(res0["hollow_shadow_dy"], 0.0)


if __name__ == "__main__":
    unittest.main()
