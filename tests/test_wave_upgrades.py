#!/usr/bin/env python3
"""Comprehensive verification suite for Waves 1-4 upgrades across ass-studio.

Runs cleanly on bare Python 3.11+ standard library (plus ffmpeg where available),
with targeted unit tests and mocked optional-backend checks for CPU/ONNX modules.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ass_optimize
import ass_tools
import colab_vector_worker
import craft_bridge
import depctrl_craft
import font_pack
import libass_render
import motion_studio
import motion_track
import occlusion_clip
import shape_ops
import shot_detect
import video_frames
import visual_evidence


SAMPLE_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans,52,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,36,1
Style: Sign,Inter,48,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,2,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


class TestWave1LibassVideoVisual(unittest.TestCase):
    def test_libass_message_classification_and_diagnostics(self):
        self.assertEqual(
            libass_render._classify_libass_message(
                4, "fontselect: Using default font family: (FooFont, 400, 0) -> DejaVu Sans"
            ),
            "font_fallback",
        )
        self.assertEqual(
            libass_render._classify_libass_message(
                2, "Glyph 0x1EC7 not found, selecting one more font for (Inter, 400, 0)"
            ),
            "missing_glyph",
        )
        self.assertEqual(
            libass_render._classify_libass_message(1, "Severe parse warning"),
            "warning",
        )
        # Verify diagnostics() deduplication directly on a lightweight dummy instance.
        r = object.__new__(libass_render.Renderer)
        r.messages = [
            {"level": 4, "kind": "font_fallback", "message": "fontselect: fallback A"},
            {"level": 4, "kind": "font_fallback", "message": "fontselect: fallback A"},
            {"level": 2, "kind": "missing_glyph", "message": "glyph 0x1EC7 not found"},
            {"level": 1, "kind": "warning", "message": "bad style"},
        ]
        diag = r.diagnostics()
        self.assertEqual(diag["font_fallbacks"], ["fontselect: fallback A"])
        self.assertEqual(diag["missing_glyphs"], ["glyph 0x1EC7 not found"])
        self.assertEqual(diag["warnings"], ["bad style"])
        self.assertEqual(diag["total_captured_messages"], 4)

    def test_hdr_probe_and_tonemap_vf(self):
        pq_meta = {
            "streams": [{
                "codec_type": "video",
                "color_space": "bt2020nc",
                "color_primaries": "bt2020",
                "color_transfer": "smpte2084",
                "pix_fmt": "yuv420p10le",
            }]
        }
        info = video_frames.probe_color_info(pq_meta)
        self.assertTrue(info["is_hdr"])
        self.assertEqual(info["hdr_standard"], "PQ")

        vf_off, warn_off = video_frames.build_hdr_tonemap_vf(info, tonemap="off")
        self.assertIsNone(vf_off)
        self.assertTrue(any("HDR PQ" in w for w in warn_off))

        vf_full, warn_full = video_frames.build_hdr_tonemap_vf(
            info, tonemap="auto", npl=150, available_filters={"zscale", "tonemap"}
        )
        self.assertIn("zscale=t=linear:npl=150", vf_full)
        self.assertIn("tonemap=hable:desat=0", vf_full)
        self.assertEqual(warn_full, [])

        vf_fb, warn_fb = video_frames.build_hdr_tonemap_vf(
            info, tonemap="auto", available_filters={"tonemap"}
        )
        self.assertIn("tonemap=hable:desat=0", vf_fb)
        self.assertTrue(any("lacks zscale" in w for w in warn_fb))

        sdr_info = video_frames.probe_color_info({
            "streams": [{"codec_type": "video", "color_primaries": "bt709", "color_transfer": "bt709"}]
        })
        self.assertFalse(sdr_info["is_hdr"])
        vf_sdr, warn_sdr = video_frames.build_hdr_tonemap_vf(sdr_info, tonemap="auto")
        self.assertIsNone(vf_sdr)
        self.assertEqual(warn_sdr, [])

    def test_oklab_and_wcag_math_and_motion_trail_parser(self):
        L_black, _, _ = visual_evidence.rgb_to_oklab(0, 0, 0)
        L_white, _, _ = visual_evidence.rgb_to_oklab(255, 255, 255)
        self.assertAlmostEqual(L_black, 0.0, places=4)
        self.assertAlmostEqual(L_white, 1.0, places=4)
        self.assertAlmostEqual(visual_evidence.wcag_contrast_ratio((255, 255, 255), (0, 0, 0)), 21.0, places=2)

        pair = visual_evidence.oklab_pair_metrics((255, 255, 255), (20, 20, 20))
        self.assertGreater(pair["delta_L"], 0.8)
        self.assertGreater(pair["wcag_ratio"], 15.0)

        # Verify motion trail parsing for JSON list and track report format
        with tempfile.TemporaryDirectory() as tmp:
            p_list = Path(tmp) / "trail.json"
            p_list.write_text(json.dumps([[10, 20], [30, 40], [50, 60]]), encoding="utf-8")
            pts = visual_evidence._parse_motion_trail_points(p_list)
            self.assertEqual(len(pts), 3)
            self.assertEqual(pts[0], (10.0, 20.0))

            p_track = Path(tmp) / "track.json"
            p_track.write_text(json.dumps({
                "roi_used": [100, 100, 40, 20],
                "frames": [
                    {"matrix_reference_to_frame": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]},
                    {"matrix_reference_to_frame": [[1, 0, 15], [0, 1, -5], [0, 0, 1]]},
                ],
            }), encoding="utf-8")
            pts2 = visual_evidence._parse_motion_trail_points(p_track)
            self.assertEqual(len(pts2), 2)
            self.assertAlmostEqual(pts2[0][0], 120.0)
            self.assertAlmostEqual(pts2[1][0], 135.0)
            self.assertAlmostEqual(pts2[1][1], 105.0)


class TestWave1AssToolsAndFontPack(unittest.TestCase):
    def test_lint_tags_new_rules_and_security_cve(self):
        with tempfile.TemporaryDirectory() as tmp:
            ass_path = Path(tmp) / "bad.ass"
            content = (
                "[Script Info]\n"
                "ScriptType: v4.00+\n"
                "PlayResX: 1920\n"
                "PlayResY: 1080\n"
                "Automation Scripts: evil.lua\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Box,Arial,40,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,4,2,0,2,20,20,20,-1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:01.00,0:00:03.00,Box,,0,0,0,,{\\p1}l 10 10 20 20{\\p0}\n"
                "Dialogue: 0,0:00:03.00,0:00:05.00,Box,,0,0,0,,{\\move(0,0,100,100,-50,200)}Slide\n"
                "Dialogue: 0,0:00:05.00,0:00:07.00,Box,,0,0,0,,{\\fay0.2}Tiếng Việt\n"
            )
            ass_path.write_bytes(content.encode("utf-8") + b"\x00")
            doc = ass_tools.Document.read(ass_path)
            rep = ass_tools.lint_document_tags(doc)
            doc_kinds = {i["issue"] for i in rep["document_issues"]}
            ev_kinds = {iss["issue"] for f in rep["findings"] for iss in f["issues"]}

            self.assertIn("security_nul_byte", doc_kinds)
            self.assertIn("security_automation_header", doc_kinds)
            self.assertIn("portability_borderstyle_4", doc_kinds)
            self.assertIn("portability_encoding_negative", doc_kinds)

            self.assertIn("drawing_missing_leading_m", ev_kinds)
            self.assertIn("invalid_move_timestamps", ev_kinds)
            self.assertIn("fay_vietnamese_diacritic_cluster", ev_kinds)

    def test_series_audit_fail_on_style_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            ep1 = Path(tmp) / "ep01.ass"
            ep2 = Path(tmp) / "ep02.ass"
            ep1.write_text(SAMPLE_ASS_HEADER + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,A\n", encoding="utf-8")
            ep2.write_text(
                SAMPLE_ASS_HEADER.replace("Noto Sans,52", "Noto Sans,64")
                + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,B\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "ass_tools.py"), "series-audit", str(ep1), str(ep2), "--fail-on-style-conflict"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            data = json.loads(proc.stdout)
            self.assertIn("Default", data["style_divergences_across_episodes"])

    def test_sync_fbf_rounding_floor_vs_midframe(self):
        with tempfile.TemporaryDirectory() as tmp:
            ass_in = Path(tmp) / "in.ass"
            ass_in.write_text(
                SAMPLE_ASS_HEADER
                + "Dialogue: 0,0:00:00.00,0:00:00.04,Sign,trk,0,0,0,,{\\pos(100,100)}A\n"
                + "Dialogue: 0,0:00:00.04,0:00:00.08,Sign,trk,0,0,0,,{\\pos(102,100)}A\n",
                encoding="utf-8",
            )
            doc = ass_tools.Document.read(ass_in)
            out_floor = Path(tmp) / "floor.ass"
            out_mid = Path(tmp) / "mid.ass"
            r_floor = ass_tools.sync_fbf_document(doc, offset_frames=1, fps=24000 / 1001, target_style="Sign", output_path=out_floor, rounding="floor")
            r_mid = ass_tools.sync_fbf_document(doc, offset_frames=1, fps=24000 / 1001, target_style="Sign", output_path=out_mid, rounding="midframe")
            self.assertEqual(r_floor["rounding"], "floor")
            self.assertEqual(r_mid["rounding"], "midframe")
            self.assertEqual(r_floor["synced_events"], 2)
            self.assertEqual(r_mid["synced_events"], 2)
            # Frame 1 floor = 4cs (0:00:00.04); midframe between frame 0 & 1 = 2cs (0:00:00.02)
            self.assertIn("0:00:00.04", out_floor.read_text(encoding="utf-8"))
            self.assertIn("0:00:00.02", out_mid.read_text(encoding="utf-8"))

    def test_font_pack_collect_chars_and_contours(self):
        ass_text = (
            SAMPLE_ASS_HEADER
            + "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Tiếng Việt\\N{\\fnInter}Bảng{\\p1}m 0 0 l 10 10{\\p0}\n"
        )
        doc = ass_tools.Document(ass_text.encode("utf-8"))
        chars = font_pack.collect_ass_font_chars(doc)
        self.assertIn("Noto Sans", chars)
        self.assertIn("Inter", chars)
        self.assertIn("ế", chars["Noto Sans"])
        # NFD decomposed combining marks are preserved for HarfBuzz Vietnamese shaping
        self.assertIn("\u0302", chars["Noto Sans"])
        self.assertIn("ả", chars["Inter"])
        # \p1 drawing commands must NOT pollute character set
        self.assertNotIn("m", chars["Inter"])

        contours = font_pack.parse_ass_drawing_contours("m 0 0 l 100 0 100 50 b 50 70 20 70 0 50 c")
        self.assertEqual(len(contours), 1)
        self.assertEqual(contours[0]["start"], (0.0, 0.0))
        self.assertEqual(len(contours[0]["ops"]), 3)
        self.assertEqual(contours[0]["ops"][-1][0], "C")


class TestWave1AssOptimizePruneAndCoalesce(unittest.TestCase):
    def test_prune_invisible_static_and_coalesce_gradients(self):
        ass_text = (
            SAMPLE_ASS_HEADER
            # Zero duration (pruned)
            + "Dialogue: 0,0:00:01.00,0:00:01.00,Default,,0,0,0,,Zero\n"
            # Empty text (pruned)
            + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\pos(100,100)}\n"
            # Inverted zero-area clip (pruned)
            + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\clip(100,100,100,200)}Clipped\n"
            # Fully transparent without \t (pruned)
            + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\alpha&HFF&}Ghost\n"
            # Transparent start WITH \t reveal (MUST BE KEPT)
            + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\alpha&HFF&\\t(0,300,\\alpha&H00&)}Reveal\n"
            # 3 adjacent identical-color gradient strips (coalesce to 1) + 1 different color (kept separate)
            + "Dialogue: 1,0:00:02.00,0:00:05.00,Sign,,0,0,0,,{\\pos(500,500)\\1c&H112233&\\clip(100,100,300,102)}SIGN\n"
            + "Dialogue: 1,0:00:02.00,0:00:05.00,Sign,,0,0,0,,{\\pos(500,500)\\1c&H112233&\\clip(100,102,300,104)}SIGN\n"
            + "Dialogue: 1,0:00:02.00,0:00:05.00,Sign,,0,0,0,,{\\pos(500,500)\\1c&H112233&\\clip(100,104,300,106)}SIGN\n"
            + "Dialogue: 1,0:00:02.00,0:00:05.00,Sign,,0,0,0,,{\\pos(500,500)\\1c&H445566&\\clip(100,106,300,108)}SIGN\n"
        )
        doc = ass_tools.Document(ass_text.encode("utf-8"))
        pruned_doc, p_rep = ass_optimize.prune_invisible_events(doc, mode="static")
        self.assertEqual(p_rep["removed_count"], 4)
        self.assertEqual(p_rep["backend_used"], "static")
        remaining_texts = [ev.data()["Text"] for ev in pruned_doc.events.values()]
        self.assertTrue(any("Reveal" in t for t in remaining_texts))

        coal_doc, c_rep = ass_optimize.coalesce_gradient_lines(pruned_doc)
        self.assertEqual(c_rep["strips_removed"], 2)
        self.assertEqual(c_rep["coalesced_groups"], 1)
        coal_texts = [ev.data()["Text"] for ev in coal_doc.events.values()]
        self.assertTrue(any("\\clip(100,100,300,106)" in t for t in coal_texts))
        self.assertTrue(any("&H445566&" in t for t in coal_texts))


class TestWave1DepCtrlCraftAndMotionStudio(unittest.TestCase):
    def test_clip_gradient_coalesce_reduces_strips(self):
        # Nearly identical stops produce identical quantized BGR across adjacent strips
        spec = {
            "text": "TEST",
            "bounds": [0, 0, 200, 100],
            "colors_rgb": [[100, 100, 100], [102, 102, 102]],
            "step_px": 5,
            "axis": "vertical",
        }
        res_raw = motion_studio.generate_clip_gradient(spec, coalesce=False)
        res_coal = motion_studio.generate_clip_gradient(spec, coalesce=True)
        self.assertEqual(len(res_raw["lines"]), 20)
        self.assertLess(len(res_coal["lines"]), 10)
        self.assertEqual(res_coal["coalesced_strips_removed"], 20 - len(res_coal["lines"]))

    def test_all_11_depctrl_primitives(self):
        # 1. Magic gradient
        mg = depctrl_craft.generate_magic_gradient({
            "bounds": [100, 100, 500, 300],
            "colors_rgb": [[255, 255, 255], [200, 120, 40], [20, 30, 80]],
            "angle_deg": 45,
        })
        self.assertEqual(mg["layer_count"], 3)
        self.assertTrue(all("\\blur" in ln for ln in mg["lines"][1:]))

        # 2. GradientByChar (Vietnamese diacritic safe)
        gc = depctrl_craft.generate_gradient_by_char({
            "text": "Việt Nam",
            "colors_rgb": [[255, 220, 100], [220, 50, 50]],
            "border_colors_rgb": [[0, 0, 0], [40, 10, 10]],
        })
        self.assertEqual(gc["grapheme_count"], 7)  # space skipped
        self.assertIn("ệ", gc["styled_text"])
        self.assertIn("\\3c&H", gc["styled_text"])

        # 3. Phantom Reveal
        ph = depctrl_craft.generate_phantom_reveal({
            "text": "Xin chào",
            "start_ms": 0,
            "end_ms": 800,
            "direction": "center",
        })
        self.assertEqual(ph["step_count"], 8)
        self.assertIn("\\alpha&HFF&", ph["lines"][0])
        self.assertNotIn("\\alpha&HFF&", ph["lines"][-1])

        # 4. Double Border + Glow
        db = depctrl_craft.generate_double_border({
            "text": "SIGN",
            "glow": {"bord": 10, "blur": 12, "alpha": 120, "rgb": [0, 200, 255]},
        })
        self.assertEqual(db["layer_count"], 3)
        self.assertTrue(db["has_glow"])

        # 5. 3D Extrude
        ex = depctrl_craft.generate_extrude_3d({
            "text": "TITLE",
            "pos": [960, 540],
            "xshad": 6,
            "yshad": 6,
            "steps": 6,
        })
        self.assertEqual(ex["layer_count"], 7)

        # 6. FBF-ifier (Line2Fbf)
        fbf = depctrl_craft.bake_line_to_fbf({
            "text": "{\\move(100,200,300,200)\\fad(100,100)\\fscx100\\t(0,500,\\fscx150)}Move",
            "start_ms": 0,
            "end_ms": 500,
            "fps": 20.0,
        })
        self.assertEqual(fbf["frame_count"], 10)
        self.assertTrue(fbf["baked_move"])
        self.assertTrue(fbf["baked_fad"])
        self.assertEqual(fbf["baked_t_count"], 1)
        for ln in fbf["lines"]:
            self.assertNotIn("\\move(", ln)
            self.assertNotIn("\\fad(", ln)
            self.assertNotIn("\\t(", ln)
            self.assertIn("\\pos(", ln)

        # 7. FBF Transform
        ft = depctrl_craft.fbf_transform({
            "lines": fbf["lines"][:5],
            "easing": "ease-out",
            "properties": {"frz": [0, 30], "1c": [[255, 0, 0], [0, 0, 255]]},
        })
        self.assertEqual(ft["count"], 5)
        self.assertIn("\\frz30", ft["lines"][-1])

        # 8. Cascade & Bounce
        cas = depctrl_craft.generate_cascade_or_bounce({"mode": "cascade", "text": "ABC", "stagger_ms": 50})
        self.assertEqual(cas["element_count"], 3)
        bnc = depctrl_craft.generate_cascade_or_bounce({"mode": "bounce", "duration_ms": 500, "fps": 20, "bounces": 2})
        self.assertGreaterEqual(bnc["frame_count"], 10)

        # 9. Velocity Motion Blur (blur & directional ghosts)
        mb = depctrl_craft.inject_velocity_motion_blur({"lines": fbf["lines"], "shutter_scale": 0.4})
        self.assertEqual(mb["output_count"], len(fbf["lines"]))
        self.assertTrue(any("\\blur" in ln for ln in mb["lines"]))
        mb_g = depctrl_craft.inject_velocity_motion_blur({"lines": fbf["lines"][:3], "ghost_samples": 2})
        self.assertEqual(mb_g["output_count"], 3 * 5)

        # 10. Perspective Resample
        rs = depctrl_craft.resample_perspective_tags({
            "src_res": [1280, 720],
            "dst_res": [1920, 1080],
            "pos": [640, 360],
            "fs": 40,
            "preserve_aspect": True,
        })
        self.assertAlmostEqual(rs["pos"][0], 960.0)
        self.assertAlmostEqual(rs["pos"][1], 540.0)
        self.assertAlmostEqual(rs["fs"], 60.0)

        # 11. Align & Distribute
        ad = depctrl_craft.align_distribute_events({
            "mode": "distribute-h",
            "items": [
                {"id": "a", "pos": [100, 200], "size": [40, 20], "an": 7},
                {"id": "b", "pos": [160, 200], "size": [40, 20], "an": 7},
                {"id": "c", "pos": [300, 200], "size": [40, 20], "an": 7},
            ],
        })
        xs = [it["pos"][0] for it in ad["items"]]
        self.assertAlmostEqual(xs[0], 100.0)
        self.assertAlmostEqual(xs[1], 200.0)
        self.assertAlmostEqual(xs[2], 300.0)

    def test_motion_studio_cli_smoke_depctrl(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec_p = Path(tmp) / "spec.json"
            spec_p.write_text(json.dumps({"text": "HELLO", "colors_rgb": [[255, 255, 255], [0, 128, 255]]}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "motion_studio.py"), "gradient-by-char", str(spec_p)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["schema"], "ass-studio.gradient-by-char.v1")


class TestWave2VectorAndSvg(unittest.TestCase):
    def test_shape_ops_merge_flip_offset_stroke_pure_python(self):
        sq = "m 0 0 l 100 0 100 100 0 100"
        merged = shape_ops.merge_drawings([
            {"drawing": sq, "pos": [0, 0]},
            {"drawing": sq, "pos": [150, 20]},
        ], normalize=True)
        self.assertFalse(merged["empty"])
        self.assertIn("m 150 20", merged["drawing"])

        flipped = shape_ops.flip_mask(sq, frame_box=[0, 0, 1920, 1080])
        self.assertEqual(flipped["contour_count"], 2)
        rings = shape_ops.drawing_to_polygons(flipped["drawing"])
        self.assertEqual(len(rings), 2)
        # Outer frame box positive winding, inner cutout negative winding
        self.assertGreater(shape_ops.signed_area(rings[0]), 0.0)
        self.assertLess(shape_ops.signed_area(rings[1]), 0.0)

        inflated = shape_ops.offset_drawing(sq, delta=10.0)
        self.assertFalse(inflated["empty"])
        inf_rings = shape_ops.drawing_to_polygons(inflated["drawing"])
        self.assertGreater(abs(shape_ops.signed_area(inf_rings[0])), 100 * 100)

        deflated = shape_ops.offset_drawing(sq, delta=-10.0)
        self.assertFalse(deflated["empty"])
        def_rings = shape_ops.drawing_to_polygons(deflated["drawing"])
        self.assertLess(abs(shape_ops.signed_area(def_rings[0])), 100 * 100)

        # Open polyline stroke -> closed ribbon polygon (never auto-closed wedge)
        ribbon = shape_ops.stroke_to_outline("m 0 0 l 100 0 100 100", width=10.0)
        self.assertFalse(ribbon["empty"])
        self.assertEqual(ribbon["polygon_count"], 1)
        rib_rings = shape_ops.drawing_to_polygons(ribbon["drawing"])
        self.assertGreater(abs(shape_ops.signed_area(rib_rings[0])), 1500.0)

    def test_boolean_pathops_missing_raises_actionable_error(self):
        with mock.patch.dict(sys.modules, {"pathops": None}):
            with self.assertRaises(ImportError) as ctx:
                shape_ops.boolean_op("m 0 0 l 10 0 10 10 0 10", "m 5 5 l 15 5 15 15 5 15", "union", backend="pathops")
            self.assertIn("skia-pathops", str(ctx.exception))

    def test_craft_bridge_svg_arc_and_optional_backends_fallback(self):
        # SVG circular arc A -> ASS cubic Bezier `b`
        ass_arc = craft_bridge.parse_svg_path_advanced("M 100 0 A 100 100 0 0 1 0 100")
        self.assertIn("m 100 0", ass_arc)
        self.assertIn(" b ", f" {ass_arc} ")
        self.assertTrue(ass_arc.endswith("0 100"))

        svg_xml = '<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 L 50 0 L 50 50 Z"/></svg>'
        with mock.patch.dict(sys.modules, {"svgelements": None, "picosvg": None, "picosvg.svg": None}):
            conv = craft_bridge.convert_svg_to_ass(svg_xml, parser_mode="auto", normalize_svg=True)
            self.assertEqual(conv["parser_used"], "regex")
            self.assertIn("m 0 0 l 50 0 l 50 50 c", conv["drawing"])
            self.assertTrue(any("picosvg" in w for w in conv["warnings"]))
            self.assertTrue(any("svgelements" in w for w in conv["warnings"]))


class TestWave3TrackOcclusionShotAndColab(unittest.TestCase):
    def test_motion_track_extrapolation_and_reanchor_graceful(self):
        # Constant velocity pan: dx = 4*t, dy = -2*t
        frames = [
            {
                "frame_index_0based": i,
                "pts_ms": i * 40.0,
                "diverged": False,
                "matrix_reference_to_frame": [[1.0, 0.0, 4.0 * i], [0.0, 1.0, -2.0 * i], [0.0, 0.0, 1.0]],
            }
            for i in range(10, 16)
        ]
        rep = {"frames": frames}
        ext = motion_track.extrapolate_track_report(rep, start_frames=2, end_frames=3, max_degree=2)
        self.assertEqual(len(ext["frames"]), 11)
        by_idx = {f["frame_index_0based"]: f for f in ext["frames"]}
        # Frame 8 should have tx = 32, ty = -16
        self.assertAlmostEqual(by_idx[8]["matrix_reference_to_frame"][0][2], 32.0, places=3)
        self.assertAlmostEqual(by_idx[8]["matrix_reference_to_frame"][1][2], -16.0, places=3)
        self.assertEqual(by_idx[8]["status"], "extrapolated")
        # Frame 18 should have tx = 72, ty = -36
        self.assertAlmostEqual(by_idx[18]["matrix_reference_to_frame"][0][2], 72.0, places=3)
        self.assertAlmostEqual(by_idx[18]["matrix_reference_to_frame"][1][2], -36.0, places=3)

        # Missing ONNX model returns graceful warning (no crash)
        mat, warn = motion_track._try_onnx_reanchor(None, None, None, "homography", "/nonexistent/xfeat.onnx")
        self.assertIsNone(mat)
        self.assertIn("not found", warn)

    def test_occlusion_clip_pure_python_iclip_builder(self):
        caps = occlusion_clip.probe_capabilities("/nonexistent/isnetis.onnx")
        self.assertFalse(caps["ready"])
        self.assertFalse(caps["model_exists"])

        lines = occlusion_clip.build_iclip_dialogue_lines(
            [
                {"pts_ms": 0.0, "drawing": ""},
                {"pts_ms": 40.0, "drawing": "m 10 10 l 50 10 50 50 10 50"},
                {"pts_ms": 80.0, "drawing": ""},
            ],
            base_text="{\\an5\\pos(100,100)}SIGN",
            style="Sign",
            layer=2,
        )
        self.assertEqual(len(lines), 3)
        self.assertNotIn("\\iclip", lines[0])
        self.assertIn("\\iclip(m 10 10 l 50 10 50 50 10 50)", lines[1])
        self.assertNotIn("\\iclip", lines[2])

    def test_shot_detect_parser_live_ffmpeg_and_alass_isolation(self):
        sample_log = (
            "[Parsed_scdet_0 @ 0x1] lavfi.scd.score: 42.150, lavfi.scd.time: 1.500\n"
            "[Parsed_scdet_0 @ 0x1] lavfi.scd.score: 65.000, lavfi.scd.time: 3.250\n"
        )
        parsed = shot_detect.parse_ffmpeg_scdet_output(sample_log)
        self.assertEqual([c["time_ms"] for c in parsed], [1500, 3250])

        # External alass missing raises actionable FileNotFoundError
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(FileNotFoundError) as ctx:
                shot_detect.run_alass_sync("ref.mkv", "in.ass", "out.ass")
            self.assertIn("alass", str(ctx.exception))

        # Live ffmpeg synthetic 2-scene video test (1s black -> 1s bright white = 1 hard cut at ~1000ms)
        if shutil.which("ffmpeg"):
            with tempfile.TemporaryDirectory() as tmp:
                vid = Path(tmp) / "cut.mp4"
                cmd = [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=160x90:r=24:d=1",
                    "-f", "lavfi", "-i", "color=c=white:s=160x90:r=24:d=1",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                    "-map", "[v]", "-pix_fmt", "yuv420p", str(vid),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                det = shot_detect.detect_shots_ffmpeg(vid, threshold=10.0)
                self.assertEqual(det["backend"], "ffmpeg_scdet")
                self.assertGreaterEqual(det["cut_count"], 1)
                self.assertTrue(any(850 <= ms <= 1150 for ms in det["cuts_ms"]), f"Got cuts: {det['cuts_ms']}")

    def test_colab_vector_worker_prepare_and_import_svg(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_dir = Path(tmp) / "imgs"
            svg_dir = Path(tmp) / "svgs"
            img_dir.mkdir()
            svg_dir.mkdir()
            (img_dir / "emblem.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (svg_dir / "emblem.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 L 20 0 L 20 20 Z"/></svg>',
                encoding="utf-8",
            )
            man_path = Path(tmp) / "manifest.json"
            manifest = colab_vector_worker.prepare_batch_manifest(img_dir, man_path)
            self.assertEqual(manifest["count"], 1)
            self.assertEqual(manifest["items"][0]["expected_svg"], "emblem.svg")
            self.assertTrue(man_path.is_file())

            imp = colab_vector_worker.import_svg_dir_to_ass(svg_dir)
            self.assertEqual(imp["count"], 1)
            self.assertIn("m 0 0 l 20 0 l 20 20 c", imp["items"][0]["drawing"])


class TestSelfAuditRegressions(unittest.TestCase):
    def test_fay_vietnamese_lint_tracks_reset_and_zero_scope(self):
        # Active \fay on Vietnamese text MUST trigger
        hit = ass_tools.lint_event_text("{\\fay0.2}Tiếng Việt")["issues"]
        self.assertTrue(any(i["issue"] == "fay_vietnamese_diacritic_cluster" for i in hit))

        # \fay reset to 0 before Vietnamese text must NOT trigger
        clean_zero = ass_tools.lint_event_text("{\\fay0.2}ASCII{\\fay0}Tiếng Việt")["issues"]
        self.assertFalse(any(i["issue"] == "fay_vietnamese_diacritic_cluster" for i in clean_zero))

        # \r reset before Vietnamese text must NOT trigger
        clean_reset = ass_tools.lint_event_text("{\\fay0.2}ASCII{\\r}Tiếng Việt")["issues"]
        self.assertFalse(any(i["issue"] == "fay_vietnamese_diacritic_cluster" for i in clean_reset))

    def test_fbf_transform_replaces_existing_pos_without_duplicate_tag(self):
        lines = [
            "Dialogue: 0,0:00:00.00,0:00:00.04,Sign,,0,0,0,,{\\an5\\pos(100,200)}SIGN",
            "Dialogue: 0,0:00:00.04,0:00:00.08,Sign,,0,0,0,,{\\an5\\pos(100,200)}SIGN",
            "Dialogue: 0,0:00:00.08,0:00:00.12,Sign,,0,0,0,,{\\an5\\pos(100,200)}SIGN",
        ]
        res = depctrl_craft.fbf_transform({
            "lines": lines,
            "easing": "linear",
            "properties": {"pos": [[100, 200], [300, 400]]},
        })
        self.assertEqual(res["count"], 3)
        for ln in res["lines"]:
            text_field = ln.split(",", 9)[9]
            self.assertEqual(text_field.count("\\pos("), 1, text_field)
            issues = ass_tools.lint_event_text(text_field)["issues"]
            self.assertEqual(issues, [], f"Unexpected lint issues in {text_field}: {issues}")
        self.assertIn("\\pos(300,400)", res["lines"][-1])

    def test_prune_invisible_pixel_mode_keeps_dialogue_before_trailing_fonts(self):
        ass_with_fonts = (
            SAMPLE_ASS_HEADER
            + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,VisibleLine\n"
            + "Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,BlankLine\n"
            + "\n[Fonts]\nfontname: fake.ttf\nAAAA\n"
        )
        doc = ass_tools.Document(ass_with_fonts.encode("utf-8"))
        loaded_payloads = []

        class _FakeRenderer:
            def __init__(self, width=1920, height=1080, font_dirs=None):
                self.current_text = ""

            def load(self, content):
                self.current_text = content.decode("utf-8") if isinstance(content, (bytes, bytearray)) else Path(content).read_text(encoding="utf-8")
                loaded_payloads.append(self.current_text)

            def inspect_frame(self, t_ms):
                visible = "VisibleLine" in self.current_text
                return {"has_visible_pixels": visible, "visible_pixel_count": 120 if visible else 0}

            def close(self):
                pass

        with mock.patch("libass_render.Renderer", _FakeRenderer):
            out_doc, rep = ass_optimize.prune_invisible_events(doc, mode="pixel")

        self.assertEqual(rep["backend_used"], "pixel+static")
        self.assertEqual(rep["removed_count"], 1)
        self.assertEqual(len(loaded_payloads), 2)
        for payload in loaded_payloads:
            idx_events = payload.index("[Events]")
            idx_dlg = payload.index("Dialogue:")
            idx_fonts = payload.index("[Fonts]")
            self.assertLess(idx_events, idx_dlg)
            self.assertLess(idx_dlg, idx_fonts)
        remaining = [ev.data()["Text"] for ev in out_doc.events.values()]
        self.assertEqual(remaining, ["VisibleLine"])

    def test_colab_remote_endpoint_rejects_unsafe_schemes_and_metadata_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "logo.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")
            for bad_url in (
                "file:///etc/passwd",
                "ftp://example.com/upload",
                "http://169.254.169.254/latest/meta-data/",
                "http://metadata.google.internal/computeMetadata/v1/",
            ):
                with self.assertRaises(ValueError, msg=f"Should reject {bad_url}"):
                    colab_vector_worker.call_remote_endpoint(img, bad_url)

    def test_font_pack_prefix_sanitization(self):
        self.assertEqual(font_pack._sanitize_filename_prefix("ep01_sub"), "ep01_sub")
        self.assertEqual(font_pack._sanitize_filename_prefix("../../ep01/sub"), "ep01_sub")
        with self.assertRaises(ValueError):
            font_pack._sanitize_filename_prefix("../..")

    def test_pathops_quad_to_cubic_degree_elevation(self):
        import types

        class _FakeVerb:
            MOVE = "MOVE"
            LINE = "LINE"
            QUAD = "QUAD"
            CUBIC = "CUBIC"
            CLOSE = "CLOSE"

        class _FakePath:
            def __iter__(self):
                # Quadratic Bezier from (0,0) with control (30,60) to (90,0)
                # Exact cubic control points: cp1 = (20, 40), cp2 = (50, 40)
                return iter([
                    (_FakeVerb.MOVE, ((0.0, 0.0),)),
                    (_FakeVerb.QUAD, ((30.0, 60.0), (90.0, 0.0))),
                    (_FakeVerb.CLOSE, ()),
                ])

        fake_mod = types.SimpleNamespace(PathVerb=_FakeVerb)
        with mock.patch.dict(sys.modules, {"pathops": fake_mod}):
            drawing, contours = shape_ops._pathops_to_ass(_FakePath())
        self.assertEqual(contours, 1)
        self.assertIn("b 20 40 50 40 90 0", drawing)

    def test_visual_evidence_ruler_grid_optional_arg_and_readability_threshold(self):
        import inspect
        sig = inspect.signature(visual_evidence.readability_check)
        self.assertAlmostEqual(sig.parameters["min_delta_l"].default, 0.35)

        captured = []

        def _fake_make_sheet(*args, **kwargs):
            captured.append(kwargs.get("ruler_grid"))
            return {"sheet": "sheet.png", "scaffold_sheet": "sheet_scaffold.png", "panels": []}

        with mock.patch.object(visual_evidence, "make_sheet", side_effect=_fake_make_sheet):
            rc1 = visual_evidence.main(["sheet", "f.json", "--output", "o", "--ruler-grid"])
            rc2 = visual_evidence.main(["sheet", "f.json", "--output", "o", "--ruler-grid", "64"])
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertEqual(captured, [100, 64])

    def test_fbf_bake_and_motion_blur_do_not_leave_overriding_duplicate_tags(self):
        # \fscx100 and \alpha&H10& must not remain after baked tags and override them in libass
        baked = depctrl_craft.bake_line_to_fbf({
            "text": "{\\an5\\alpha&H10&\\fscx100\\move(0,0,200,0)\\fad(100,100)\\t(0,500,\\fscx150)}Move",
            "start_ms": 0,
            "end_ms": 500,
            "fps": 20.0,
        })
        for ln in baked["lines"]:
            text_field = ln.split(",", 9)[9]
            self.assertEqual(text_field.count("\\fscx"), 1, text_field)
            self.assertEqual(text_field.count("\\alpha"), 1, text_field)
        # Last frame should be close to 150, not overwritten back to 100
        self.assertNotIn("\\fscx100}", baked["lines"][-1])

        # Motion blur replaces pre-existing \blur rather than prepending before it
        blur_in = [
            "Dialogue: 0,0:00:00.00,0:00:00.04,Sign,,0,0,0,,{\\an5\\pos(100,100)\\blur0.5\\alpha&H10&}X",
            "Dialogue: 0,0:00:00.04,0:00:00.08,Sign,,0,0,0,,{\\an5\\pos(140,100)\\blur0.5\\alpha&H10&}X",
        ]
        mb = depctrl_craft.inject_velocity_motion_blur({"lines": blur_in, "shutter_scale": 0.25})
        for ln in mb["lines"]:
            text_field = ln.split(",", 9)[9]
            self.assertEqual(text_field.count("\\blur"), 1, text_field)
            self.assertNotIn("\\blur0.5", text_field)

        # Ghost mode replaces pre-existing \alpha rather than letting it override ghost translucency
        mbg = depctrl_craft.inject_velocity_motion_blur({"lines": blur_in, "ghost_samples": 1})
        for ln in mbg["lines"]:
            text_field = ln.split(",", 9)[9]
            self.assertEqual(text_field.count("\\alpha"), 1, text_field)
            self.assertNotIn("\\alpha&H10&", text_field)

        # Invalid alignment raises ValueError
        with self.assertRaises(ValueError):
            depctrl_craft.align_distribute_events({
                "mode": "center",
                "items": [{"pos": [10, 10], "size": [20, 20], "an": 10}],
            })

    def test_craft_bridge_long_inline_svg_and_single_quotes(self):
        # >300 char inline SVG XML with single-quoted d='...' must not trigger Path.exists() OSError
        pad_comment = "<!-- " + ("x" * 400) + " -->"
        svg_xml = f"<svg xmlns='http://www.w3.org/2000/svg'>{pad_comment}<path d='M 0 0 L 40 0 L 40 20 Z'/></svg>"
        with mock.patch.dict(sys.modules, {"svgelements": None}):
            conv = craft_bridge.convert_svg_to_ass(svg_xml, parser_mode="auto")
        self.assertIn("m 0 0 l 40 0 l 40 20 c", conv["drawing"])

    def test_shot_detect_fallback_resets_probability_threshold(self):
        seen_thresh = []

        def _fake_ffmpeg(video, threshold=10.0, start_s=None, duration_s=None):
            seen_thresh.append(threshold)
            return {"schema": "ass-studio.shot-detect.v1", "backend": "ffmpeg_scdet", "cuts_ms": [], "cuts": [], "cut_count": 0}

        with mock.patch.object(shot_detect, "detect_shots_ffmpeg", side_effect=_fake_ffmpeg):
            rc = shot_detect.main(["detect", "dummy.mkv", "--model", "/nonexistent/transnet.onnx", "--threshold", "0.5"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen_thresh, [10.0])

    def test_studio_check_reports_optional_modules_and_capabilities(self):
        import studio_check
        env = studio_check.inspect_environment(probe=False)
        self.assertEqual(env["schema"], "ass-studio.environment.v1")
        for key in ("uharfbuzz", "vtracer", "svgelements", "picosvg", "pathops", "pyclipr", "shapely"):
            self.assertIn(key, env["optional_modules"])
        for cap in ("vietnamese_gpos_shaping", "bezier_tracing_vtracer", "svg_full_parser", "external_alass_sync"):
            self.assertIn(cap, env["capabilities"])


class TestExhaustiveHardening(unittest.TestCase):
    def test_vtracer_translate_transform_preserved(self):
        import types
        fake_vtracer = types.ModuleType("vtracer")

        def _fake_convert(in_path, out_svg, **_kwargs):
            Path(out_svg).write_text(
                '<svg xmlns="http://www.w3.org/2000/svg">'
                '<path transform="translate(100,50)" d="M 0 0 L 20 0 L 20 20 Z"/>'
                "<path transform='translate(10, 5)' d='M 0 0 L 5 5 Z'/>"
                "</svg>",
                encoding="utf-8",
            )

        fake_vtracer.convert_image_to_svg_py = _fake_convert
        with tempfile.TemporaryDirectory() as tmp:
            dummy_png = Path(tmp) / "mask.png"
            dummy_png.write_bytes(b"\x89PNG\r\n\x1a\n")
            with mock.patch.dict(sys.modules, {"vtracer": fake_vtracer}):
                res1 = shape_ops.mask_file_to_ass(dummy_png, backend="vtracer", scale=1, precision=1)
                res2 = shape_ops.mask_file_to_ass(dummy_png, backend="vtracer", scale=2, precision=1)
        self.assertEqual(res1["contour_count"], 2)
        self.assertIn("m 100 50 l 120 50 l 120 70 c", res1["drawing"])
        self.assertIn("m 10 5 l 15 10 c", res1["drawing"])
        # scale=2 multiplies coords and translates by 2^(2-1)=2
        self.assertIn("m 200 100 l 240 100 l 240 140 c", res2["drawing"])
        self.assertIn("m 20 10 l 30 20 c", res2["drawing"])

    def test_craft_bridge_all_svg_commands_minus_zero_and_truncated(self):
        # Every SVG path command M/m/L/l/H/h/V/v/C/c/S/s/Q/q/T/t/A/a/Z/z
        d_full = (
            "M 0 0 L 10 0 l 5 5 H 20 h 5 V 15 v 5 "
            "C 25 25 30 25 35 20 c 5 0 5 5 10 5 "
            "S 55 30 60 25 s 5 -5 10 0 "
            "Q 75 10 80 25 q 5 10 10 0 "
            "T 100 25 t 10 0 "
            "A 10 10 0 0 1 120 25 a 5 5 0 0 0 10 0 Z"
        )
        out = craft_bridge.parse_svg_path_advanced(d_full, decimals=2)
        self.assertTrue(out.startswith("m 0 0 l 10 0"))
        self.assertIn(" b ", out)
        self.assertTrue(out.endswith(" c"))
        # -0.0001 must never become "-" or "-0"
        zero_out = craft_bridge.parse_svg_path_advanced("M -0.0001 -0.0004 L -0.0001 10", decimals=2)
        self.assertEqual(zero_out, "m 0 0 l 0 10")
        # Truncated paths raise ValueError cleanly (never IndexError)
        for bad in ("M 10", "L 5", "H", "V", "C 1 2 3 4", "S 1 2", "Q 1 2 3", "T 1", "A 10 10 0 0 1"):
            with self.assertRaises(ValueError, msg=bad):
                craft_bridge.parse_svg_path_advanced(bad)
        # Regex SVG fallback preserves transform="translate(30,40)"
        svg_tr = '<svg><path transform="translate(30,40)" d="M 0 0 L 10 0 Z"/></svg>'
        with mock.patch.dict(sys.modules, {"svgelements": None}):
            conv = craft_bridge.convert_svg_to_ass(svg_tr, parser_mode="auto", scale_x=2.0, scale_y=2.0, offset_x=5.0, offset_y=7.0)
        self.assertEqual(conv["drawing"], "m 65 87 l 85 87 c")

    def test_lint_fay_named_reset_and_order_and_animated(self):
        cases = [
            (r"{\fay0.2}Tiếng Việt", True),
            (r"{\fay0.2\r}Tiếng Việt", False),
            (r"{\fay0.2\rDefault}Tiếng Việt", False),
            (r"{\rDefault\fay0.2}Tiếng Việt", True),
            (r"{\t(0,300,\fay0.2)}Tiếng Việt", True),
            (r"{\t(0,300,\fay0.2)\r}Tiếng Việt", False),
            (r"{\fay0.2\t(0,300,\fay0)}Tiếng Việt", True),
            (r"{\fay0.2}a{\rSign}Tiếng Việt", False),
        ]
        for text, expected in cases:
            res = ass_tools.lint_event_text(text)
            got = any(i["issue"] == "fay_vietnamese_diacritic_cluster" for i in res["issues"])
            self.assertEqual(got, expected, f"Failed for {text!r}: {res['issues']}")

    def test_all_depctrl_primitives_pass_ass_lint_with_vietnamese_and_edge_cases(self):
        # Collect emitted Dialogue lines across all 11 depctrl primitives (with Vietnamese text) and lint every line
        emitted_lines = []
        emitted_lines.extend(depctrl_craft.generate_magic_gradient({
            "text": "Tiếng Việt\\NHai dòng",
            "bounds": [100, 100, 500, 300],
            "colors_rgb": [[255, 255, 255], [200, 120, 40], [20, 30, 80]],
            "angle_deg": 45,
        })["lines"])
        gc = depctrl_craft.generate_gradient_by_char({
            "text": "Tiếng Việt",
            "colors_rgb": [[255, 220, 100], [220, 50, 50]],
            "border_colors_rgb": [[0, 0, 0], [40, 10, 10]],
        })
        emitted_lines.append(f"Dialogue: 0,0:00:00.00,0:00:02.00,Sign,,0,0,0,,{gc['styled_text']}")
        emitted_lines.extend(depctrl_craft.generate_phantom_reveal({
            "text": "Tiếng Việt",
            "start_ms": 0,
            "end_ms": 800,
            "direction": "center",
        })["lines"])
        emitted_lines.extend(depctrl_craft.generate_double_border({
            "text": "Tiếng Việt",
            "glow": {"bord": 10, "blur": 12, "alpha": 120, "rgb": [0, 200, 255]},
        })["lines"])
        emitted_lines.extend(depctrl_craft.generate_extrude_3d({
            "text": "Tiếng Việt",
            "pos": [960, 540],
            "xshad": 6,
            "yshad": 6,
            "steps": 4,
        })["lines"])
        fbf = depctrl_craft.bake_line_to_fbf({
            "text": "{\\an5\\move(100,200,300,200)\\fad(40,40)\\fscx100\\t(0,160,\\fscx130)}Tiếng Việt",
            "start_ms": 0,
            "end_ms": 160,
            "fps": 25.0,
        })
        emitted_lines.extend(fbf["lines"])
        emitted_lines.extend(depctrl_craft.fbf_transform({
            "lines": fbf["lines"],
            "easing": "ease-out",
            "properties": {"pos": [[100, 100], [200, 150]], "frz": [0, 15]},
        })["lines"])
        emitted_lines.extend(depctrl_craft.generate_cascade_or_bounce({
            "mode": "cascade", "text": "Việt", "stagger_ms": 50,
        })["lines"])
        bnc = depctrl_craft.generate_cascade_or_bounce({
            "mode": "bounce", "text": "Việt", "duration_ms": 200, "fps": 25.0, "bounces": 2,
        })
        for fr in bnc["frames"]:
            emitted_lines.append(
                f"Dialogue: 0,0:00:00.00,0:00:00.04,Sign,,0,0,0,,{{{fr['ass_tag_snippet']}}}Việt"
            )
        emitted_lines.extend(depctrl_craft.inject_velocity_motion_blur({
            "lines": [
                "Dialogue: 0,0:00:00.00,0:00:00.04,Sign,,0,0,0,,{\\an5\\pos(100,100)\\blur0.5}Tiếng Việt",
                "Dialogue: 0,0:00:00.04,0:00:00.08,Sign,,0,0,0,,{\\an5\\pos(130,100)\\blur0.5}Tiếng Việt",
            ],
            "shutter_scale": 0.25,
        })["lines"])
        # Verify resample_perspective_tags and align_distribute_events
        rs = depctrl_craft.resample_perspective_tags({
            "src_res": [1280, 720],
            "dst_res": [1920, 1080],
            "pos": [640, 360],
            "org": [640, 360],
            "frx": 15.0,
            "fry": -10.0,
            "frz": 5.0,
            "fs": 48.0,
            "bord": 2.0,
        })
        self.assertEqual(rs["pos"], [960.0, 540.0])
        aligned = depctrl_craft.align_distribute_events({
            "mode": "distribute-v",
            "items": [
                {"id": "a", "pos": [100, 100], "size": [80, 30], "an": 5},
                {"id": "b", "pos": [100, 140], "size": [80, 30], "an": 5},
                {"id": "c", "pos": [100, 260], "size": [80, 30], "an": 5},
            ],
        })
        self.assertEqual(aligned["count"], 3)
        self.assertAlmostEqual(aligned["items"][1]["pos"][1], 180.0, places=2)

        self.assertGreater(len(emitted_lines), 25)
        for ln in emitted_lines:
            parts = ln.split(",", 9)
            self.assertEqual(len(parts), 10, ln)
            dur = ass_tools.timestamp_ms(parts[2]) - ass_tools.timestamp_ms(parts[1])
            lint = ass_tools.lint_event_text(parts[9], duration_ms=dur)
            hard_issues = [
                it for it in lint["issues"]
                if it["issue"] in (
                    "hallucinated_override_tag",
                    "duplicate_singleton_tag_in_block",
                    "nested_transform_tag",
                    "unclosed_override_brace",
                    "trailing_backslash_before_brace_close",
                    "fbf_restart_tag",
                )
            ]
            self.assertEqual(hard_issues, [], f"Lint failure on {ln}: {hard_issues}")

    def test_harfbuzz_gpos_mock_shaping_in_text_to_shape(self):
        import types
        import motion_studio

        class _FakeGlyph:
            def __init__(self, pts):
                self._pts = pts

            def draw(self, pen):
                pen.moveTo(self._pts[0])
                for p in self._pts[1:]:
                    pen.lineTo(p)
                pen.closePath()

        class _FakeGlyphSet(dict):
            pass

        class _FakeTTFont:
            def __init__(self, _path, fontNumber=0):
                self._gs = _FakeGlyphSet({
                    "a": _FakeGlyph([(0, 0), (500, 0), (500, 500), (0, 500)]),
                    "acutecomb": _FakeGlyph([(0, 600), (100, 600), (100, 700), (0, 700)]),
                })
                self._order = [".notdef", "a", "acutecomb"]

            def __contains__(self, key):
                return key in ("head", "hhea", "hmtx")

            def __getitem__(self, key):
                if key == "head":
                    return types.SimpleNamespace(unitsPerEm=1000)
                if key == "hhea":
                    return types.SimpleNamespace(ascent=800, descent=-200)
                if key == "hmtx":
                    return {"a": (600, 0), "acutecomb": (0, 0)}
                raise KeyError(key)

            def getGlyphSet(self):
                return self._gs

            def getGlyphOrder(self):
                return self._order

            def getBestCmap(self):
                return {ord("a"): "a"}

            def close(self):
                pass

        fake_ttlib = types.ModuleType("fontTools.ttLib")
        fake_ttlib.TTFont = _FakeTTFont
        fake_ttlib.TTCollection = object

        class _FakeBasePen:
            def __init__(self, glyphSet):
                self.glyphSet = glyphSet

            def moveTo(self, pt):
                self._moveTo(pt)

            def lineTo(self, pt):
                self._lineTo(pt)

            def curveTo(self, *pts):
                self._curveToOne(*pts)

            def closePath(self):
                self._closePath()

        fake_basepen = types.ModuleType("fontTools.pens.basePen")
        fake_basepen.BasePen = _FakeBasePen
        fake_pens = types.ModuleType("fontTools.pens")
        fake_pens.basePen = fake_basepen
        fake_ft = types.ModuleType("fontTools")
        fake_ft.ttLib = fake_ttlib
        fake_ft.pens = fake_pens

        class _FakeHBBuffer:
            def add_str(self, _s):
                pass

            def guess_segment_properties(self):
                pass

            @property
            def glyph_infos(self):
                return [
                    types.SimpleNamespace(codepoint=1, cluster=0),
                    types.SimpleNamespace(codepoint=2, cluster=0),
                ]

            @property
            def glyph_positions(self):
                return [
                    types.SimpleNamespace(x_advance=600, y_advance=0, x_offset=0, y_offset=0),
                    types.SimpleNamespace(x_advance=0, y_advance=0, x_offset=-200, y_offset=100),
                ]

        fake_hb = types.ModuleType("uharfbuzz")
        fake_hb.Blob = types.SimpleNamespace(from_file_path=lambda p: b"blob")
        fake_hb.Face = lambda blob, idx=0: ("face", idx)
        fake_hb.Font = lambda face: types.SimpleNamespace(scale=(1000, 1000))
        fake_hb.Buffer = _FakeHBBuffer
        fake_hb.shape = lambda font, buf, features=None: None

        with tempfile.TemporaryDirectory() as tmp:
            fake_ttf = Path(tmp) / "fake.ttf"
            fake_ttf.write_bytes(b"OTTO")
            with mock.patch.dict(sys.modules, {
                "fontTools": fake_ft,
                "fontTools.ttLib": fake_ttlib,
                "fontTools.pens": fake_pens,
                "fontTools.pens.basePen": fake_basepen,
                "uharfbuzz": fake_hb,
            }):
                res = motion_studio.text_to_ass_shape(
                    "a\u0301", str(fake_ttf), fontsize=100.0, shaper="harfbuzz", anchor="an7"
                )
        self.assertEqual(res["shaper_used"], "uharfbuzz")
        self.assertAlmostEqual(res["advance_width_px"], 60.0, places=2)
        # Base glyph at x=0..50; combining mark shifted by pen_x=600 + x_offset=-200 => 400 units => 40px!
        # And y_offset=+100 shifts y up from 600..700 to 700..800 => screen y = (800 - 700)*0.1 = 10 to 0!
        self.assertIn("m 40 10", res["drawing"])

    def test_font_pack_subset_collision_and_ass2ttf_mock(self):
        import types
        import font_pack

        fake_subset = types.ModuleType("fontTools.subset")
        fake_subset.Options = lambda **kw: types.SimpleNamespace(**kw)

        class _FakeSubsetter:
            def __init__(self, options=None):
                self.options = options

            def populate(self, text="", unicodes=None):
                self.text = text
                self.unicodes = unicodes

            def subset(self, font):
                font.subsetted = True

        fake_subset.Subsetter = _FakeSubsetter

        class _FakeFontObj:
            def __init__(self, path):
                self.path = path
                self.subsetted = False

            def __contains__(self, key):
                return False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.close()
                return False

            def save(self, out_path):
                Path(out_path).write_bytes(b"SUBSETTED_FONT")

            def close(self):
                pass

        fake_ttlib = types.ModuleType("fontTools.ttLib")
        fake_ttlib.TTFont = _FakeFontObj
        fake_ft = types.ModuleType("fontTools")
        fake_ft.ttLib = fake_ttlib
        fake_ft.subset = fake_subset

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            ass_p = tmp_p / "sample.ass"
            ass_p.write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,MyFont,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n"
                "Style: Alt,AltFont,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,Xin chào\n"
                "Dialogue: 0,0:00:00.00,0:00:02.00,Alt,,0,0,0,,Thế giới\n",
                encoding="utf-8",
            )
            f1 = tmp_p / "dir1" / "SameName.ttf"
            f2 = tmp_p / "dir2" / "SameName.ttf"
            f1.parent.mkdir()
            f2.parent.mkdir()
            f1.write_bytes(b"A" * 100)
            f2.write_bytes(b"B" * 100)
            out_dir = tmp_p / "out_fonts"

            with mock.patch.dict(sys.modules, {
                "fontTools": fake_ft,
                "fontTools.ttLib": fake_ttlib,
                "fontTools.subset": fake_subset,
            }), mock.patch.object(
                font_pack,
                "_index_font_files",
                return_value={"myfont": [f1], "altfont": [f2]},
            ):
                rep = font_pack.subset_fonts_for_ass(
                    ass_p,
                    [tmp_p],
                    out_dir,
                    rename_prefix="../../escape/",
                )
            self.assertEqual(len(rep["subsetted"]), 2)
            out_paths = [Path(x["output"]) for x in rep["subsetted"]]
            # Both must stay strictly inside out_dir and have distinct filenames
            self.assertEqual(len({p.name for p in out_paths}), 2)
            for p in out_paths:
                self.assertTrue(p.exists())
                self.assertTrue(p.resolve().is_relative_to(out_dir.resolve()))

    def test_live_ffmpeg_shot_detect_and_timing_qc_and_video_frames(self):
        if shutil.which("ffmpeg") is None:
            self.skipTest("ffmpeg binary not installed")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            vid = tmp_p / "cut_test.mp4"
            # Generate a 1.5s video: 0..0.75s black, 0.75..1.5s white (clean hard scene cut at 750ms)
            gen = subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=160x90:r=20:d=0.75",
                    "-f", "lavfi", "-i", "color=c=white:s=160x90:r=20:d=0.75",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                    "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid),
                ],
                capture_output=True, text=True, check=False,
            )
            if gen.returncode != 0:
                self.skipTest(f"ffmpeg libx264 unavailable: {gen.stderr.strip()}")

            # 1. Run shot_detect.py CLI on real video -> cuts.json
            cuts_json = tmp_p / "cuts.json"
            sd = subprocess.run(
                [sys.executable, str(SCRIPTS / "shot_detect.py"), "detect", str(vid), "--threshold", "10", "--out", str(cuts_json)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(sd.returncode, 0, sd.stderr)
            cuts_data = json.loads(cuts_json.read_text(encoding="utf-8"))
            self.assertGreaterEqual(cuts_data["cut_count"], 1)
            self.assertTrue(any(600 <= c <= 900 for c in cuts_data["cuts_ms"]), cuts_data["cuts_ms"])

            # 2. Run ass_tools.py timing-qc --bleed-scene-cuts cuts.json on an ASS line bleeding across 750ms
            ass_p = tmp_p / "bleed.ass"
            ass_p.write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.10,0:00:00.85,Default,,0,0,0,,Line bleeding past scene cut\n",
                encoding="utf-8",
            )
            tqc = subprocess.run(
                [sys.executable, str(SCRIPTS / "ass_tools.py"), "timing-qc", str(ass_p), "--bleed-scene-cuts", str(cuts_json)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(tqc.returncode, 0, tqc.stderr)
            tqc_out = json.loads(tqc.stdout)
            self.assertTrue(
                any(iss.get("type") in ("cut_bleed_start", "cut_bleed_end") for iss in tqc_out.get("issues", [])),
                tqc_out,
            )

            # 3. Run video_frames.py on real video
            frames_dir = tmp_p / "frames"
            vf = subprocess.run(
                [sys.executable, str(SCRIPTS / "video_frames.py"), str(vid), "--frames", "0", "15", "--output", str(frames_dir)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(vf.returncode, 0, vf.stderr)
            self.assertTrue((frames_dir / "frames.json").exists())

    def test_end_to_end_real_cli_invocations(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # 1. motion_studio double-border CLI
            spec_db = tmp_p / "db.json"
            spec_db.write_text(json.dumps({
                "text": "Biển hiệu",
                "glow": {"bord": 10, "blur": 12, "alpha": 120, "rgb": [0, 200, 255]},
            }), encoding="utf-8")
            p1 = subprocess.run(
                [sys.executable, str(SCRIPTS / "motion_studio.py"), "double-border", str(spec_db)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertEqual(len(json.loads(p1.stdout)["lines"]), 3)

            # 2. motion_studio magic-gradient CLI
            spec_mg = tmp_p / "mg.json"
            spec_mg.write_text(json.dumps({
                "bounds": [800, 500, 1120, 580],
                "colors_rgb": [[255, 0, 0], [0, 0, 255]],
                "angle_deg": 0,
            }), encoding="utf-8")
            p2 = subprocess.run(
                [sys.executable, str(SCRIPTS / "motion_studio.py"), "magic-gradient", str(spec_mg)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertEqual(len(json.loads(p2.stdout)["lines"]), 2)

            # 3. motion_studio clip-gradient --coalesce CLI
            spec_cg = tmp_p / "cg.json"
            spec_cg.write_text(json.dumps({
                "text": "SIGN",
                "bounds": [100, 100, 500, 200],
                "colors_rgb": [[100, 100, 100], [102, 102, 102]],
                "step_px": 5,
                "axis": "vertical",
            }), encoding="utf-8")
            p3 = subprocess.run(
                [sys.executable, str(SCRIPTS / "motion_studio.py"), "clip-gradient", str(spec_cg), "--coalesce"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p3.returncode, 0, p3.stderr)
            self.assertLess(len(json.loads(p3.stdout)["lines"]), 10)

            # 4. shape_ops merge-drawings & flip-mask CLI
            merge_spec = tmp_p / "merge.json"
            merge_spec.write_text(json.dumps({
                "items": [
                    {"drawing": "m 0 0 l 10 0 l 10 10", "pos": [0, 0]},
                    {"drawing": "m 0 0 l 10 0 l 10 10", "pos": [20, 0]},
                ]
            }), encoding="utf-8")
            p4 = subprocess.run(
                [sys.executable, str(SCRIPTS / "shape_ops.py"), "merge-drawings", "--spec", str(merge_spec)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p4.returncode, 0, p4.stderr)
            self.assertEqual(json.loads(p4.stdout)["input_count"], 2)

            p5 = subprocess.run(
                [sys.executable, str(SCRIPTS / "shape_ops.py"), "flip-mask", "--drawing", "m 10 10 l 20 10 l 20 20"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p5.returncode, 0, p5.stderr)
            self.assertIn("drawing", json.loads(p5.stdout))

            # 5. craft_bridge svg-to-ass CLI on real SVG file with translate
            svg_f = tmp_p / "sign.svg"
            svg_f.write_text('<svg><path transform="translate(10,20)" d="M 0 0 L 5 0 L 5 5 Z"/></svg>', encoding="utf-8")
            p6 = subprocess.run(
                [sys.executable, str(SCRIPTS / "craft_bridge.py"), "svg-to-ass", str(svg_f), "--format", "clip"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p6.returncode, 0, p6.stderr)
            self.assertEqual(p6.stdout.strip(), r"\clip(m 10 20 l 15 20 l 15 25 c)")

            # 6. ass_optimize prune-invisible CLI
            ass_f = tmp_p / "prune.ass"
            ass_f.write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\\alpha&HFF&}Hidden\n"
                "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Visible\n",
                encoding="utf-8",
            )
            out_ass = tmp_p / "pruned.ass"
            p7 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS / "ass_optimize.py"),
                    "--input", str(ass_f), "--output", str(out_ass),
                    "--prune-invisible", "--prune-mode", "static", "--coalesce-gradients",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p7.returncode, 0, p7.stderr)
            self.assertEqual(json.loads(p7.stdout)["prune_invisible"]["removed_count"], 1)
            self.assertNotIn("Hidden", out_ass.read_text(encoding="utf-8"))

            # 7. occlusion_clip check & studio_check CLI
            p8 = subprocess.run(
                [sys.executable, str(SCRIPTS / "occlusion_clip.py"), "check"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p8.returncode, 0, p8.stderr)
            self.assertEqual(json.loads(p8.stdout)["schema"], "ass-studio.occlusion-clip-check.v1")

            p9 = subprocess.run(
                [sys.executable, str(SCRIPTS / "studio_check.py")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p9.returncode, 0, p9.stderr)
            self.assertEqual(json.loads(p9.stdout)["schema"], "ass-studio.environment.v1")


if __name__ == "__main__":
    unittest.main()
