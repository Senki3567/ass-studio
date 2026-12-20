#!/usr/bin/env python3
"""Pure-stdlib unit tests verifying P0-P3 architectural audit refactorings."""
from __future__ import annotations

import json
import os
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


SAMPLE_ASS_WITH_FONTS = (
    "[Script Info]\n"
    "ScriptType: v4.00+\n"
    "PlayResX: 1920\n"
    "PlayResY: 1080\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
    "[Fonts]\n"
    "fontname: Test.ttf\n"
    "[Events] uuencoded payload line must stay inside [Fonts]\n"
    "[V4+ Styles] another uuencode line\n\n"
    "[Events]\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:01.00,0:00:03.00,Default,Hero,0,0,0,,Xin chào thế giới!\n"
    "Dialogue: 0,0:00:03.50,0:00:05.50,Default,Hero,0,0,0,,Hôm nay trời rất đẹp.\n"
)


class TestCommonAndAgentIO(unittest.TestCase):
    def test_common_parsers_oklab_atomic_write_and_suspects(self):
        import _common

        self.assertEqual(_common.parse_roi("10,20,300,200"), (10.0, 20.0, 300.0, 200.0))
        self.assertEqual(_common.clamp_roi((10, 20, 300, 200), 100, 80), (10, 20, 90, 60))
        self.assertEqual(_common.parse_play_res("1920x1080"), (1920, 1080))
        self.assertEqual(_common.format_ass_time(3661230), "1:01:01.23")
        self.assertEqual(_common.format_ass_bgr(255, 16, 32), "&H2010FF&")

        # OKLab roundtrip
        rgb_in = (210, 95, 48)
        L, a, b = _common.rgb_to_oklab(*rgb_in)
        r2, g2, b2 = _common.oklab_to_rgb(L, a, b)
        self.assertLessEqual(abs(r2 - rgb_in[0]), 1)
        self.assertLessEqual(abs(g2 - rgb_in[1]), 1)
        self.assertLessEqual(abs(b2 - rgb_in[2]), 1)

        # Atomic write & load_cuts_ms
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cuts.json"
            _common.atomic_write_text(p, json.dumps({"cuts_ms": [1200, 4800, 9600]}))
            self.assertEqual(_common.load_cuts_ms(p), [1200, 4800, 9600])

        # Ranked suspect_items helper
        raw = [
            _common.make_suspect_item("f1", code="low", score=0.2),
            _common.make_suspect_item("f2", code="high", score=0.9),
            _common.make_suspect_item("f3", code="med", score=0.5),
        ]
        ranked = _common.sort_suspect_items(raw, max_items=2)
        self.assertEqual([x["id"] for x in ranked], ["f2", "f3"])

    def test_agent_io_nested_truncations_and_filter_args(self):
        import argparse
        import agent_io

        p = argparse.ArgumentParser()
        agent_io.add_filter_args(p)
        ns = p.parse_args(["--only-suspects", "--max-items", "7"])
        self.assertTrue(ns.only_suspects)
        self.assertEqual(ns.max_items, 7)

        payload = {
            "section": {
                "suspect_items": [{"id": f"s{i}", "score": i} for i in range(10)],
            },
            "matrix": [[i for i in range(10)]],
        }
        compacted = agent_io.compact_payload(payload, max_items=3)
        self.assertEqual(len(compacted["section"]["suspect_items"]), 3)
        self.assertEqual(compacted["section"]["suspect_items_total"], 10)
        self.assertEqual(compacted["section"]["suspect_items_truncated"], 7)
        self.assertIn("_nested_truncations", compacted)
        self.assertEqual(compacted["_nested_truncations"][0]["total"], 10)


class TestAssToolsAndMCP(unittest.TestCase):
    def test_document_locate_sections_shields_fonts_uuencode(self):
        import ass_tools

        lines = SAMPLE_ASS_WITH_FONTS.splitlines()
        ranges = ass_tools.Document.locate_sections(lines)
        by_name = {sec["name"]: sec for sec in ranges}
        self.assertIn("fonts", by_name)
        self.assertIn("events", by_name)
        self.assertEqual(lines[by_name["events"]["start"]].strip(), "[Events]")

        doc = ass_tools.Document(SAMPLE_ASS_WITH_FONTS.encode("utf-8"))
        self.assertEqual(len(doc.events), 2)

    def test_sync_fbf_custom_format_columns_and_anti_overwrite(self):
        custom_ass = (
            "[Script Info]\nScriptType: v4.00+\n\n"
            "[Events]\n"
            "Format: Layer, Name, Start, End, Style, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,ActorA,0:00:01.00,0:00:02.00,Default,0,0,0,,Hello\n"
        )
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.ass"
            out = Path(td) / "out.ass"
            src.write_text(custom_ass, encoding="utf-8")
            out.write_text("existing", encoding="utf-8")

            # Must refuse overwrite without --force
            p_no = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "sync-fbf", str(src), "--offset-frames", "24", "--output", str(out)],
                capture_output=True, text=True,
            )
            self.assertEqual(p_no.returncode, 2)
            self.assertEqual(out.read_text(encoding="utf-8"), "existing")

            # Succeeds with --force and shifts Start/End at indices 2,3 (not 1,2)
            p_yes = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "sync-fbf", str(src), "--offset-frames", "24", "--output", str(out), "--force", "--compact"],
                capture_output=True, text=True, check=True,
            )
            rep = json.loads(p_yes.stdout)
            self.assertEqual(rep["synced_events"], 1)
            synced_txt = out.read_text(encoding="utf-8")
            self.assertIn("Dialogue: 0,ActorA,0:00:02.00,0:00:03.00,Default", synced_txt)

    def test_mcp_six_tools_subs_routing_and_error_truncation(self):
        import ass_studio_mcp

        self.assertEqual(
            set(ass_studio_mcp.TOOL_CATALOG.keys()),
            {"ass_qc", "ass_edit", "ass_visual", "ass_motion", "ass_font", "ass_colab"},
        )
        for sub_act in ("subs_search", "subs_anime", "subs_episode", "subs_download"):
            self.assertIn(sub_act, ass_studio_mcp.TOOL_CATALOG["ass_edit"]["actions"])

        # Long stderr/stdout from CLI must be capped <= 4100 chars
        fake_proc = mock.MagicMock(returncode=1, stdout="A" * 10000, stderr="B" * 10000)
        with mock.patch("subprocess.run", return_value=fake_proc):
            res = json.loads(ass_studio_mcp._run_cli("ass_tools.py", ["inspect", "x.ass"]))
        self.assertFalse(res["ok"])
        self.assertLessEqual(len(res["stdout"]), 4100)
        self.assertLessEqual(len(res["stderr"]), 4100)
        self.assertTrue(res.get("stdout_truncated"))
        self.assertTrue(res.get("stderr_truncated"))


class TestFontLocalizationKfxAndSurfaceCore(unittest.TestCase):
    def test_typesetting_subs_mcp_importable_without_mcp_and_lazy_client(self):
        import typesetting_subs_mcp

        self.assertIsNone(typesetting_subs_mcp._CLIENT)
        self.assertTrue(callable(typesetting_subs_mcp.search_anime))
        self.assertTrue(callable(typesetting_subs_mcp.download_subtitle_file))

    def test_font_vi_profiles_and_outline_utils(self):
        import font_vi_profiles
        import font_outline_utils

        recipe = font_vi_profiles.default_recipe()
        resolved_name, params = font_vi_profiles.resolve_profile_params("standard_sans", recipe)
        self.assertEqual(resolved_name, "standard_sans")
        self.assertEqual(params["stack_layout"], "vertical")
        font_vi_profiles.apply_set_kv(recipe, "marks.acute.dx=12")
        self.assertEqual(recipe["marks"]["acute"]["dx"], 12)
        with self.assertRaises(ValueError):
            font_vi_profiles.apply_set_kv(recipe, "marks.acute.bad_key=99")

        flat = font_outline_utils.flatten_cubic((0.0, 0.0), (10.0, 20.0), (30.0, 20.0), (40.0, 0.0), steps=8)
        self.assertEqual(len(flat), 8)
        self.assertEqual(flat[-1], (40.0, 0.0))

    def test_font_vi_ff_ops_cli_guard(self):
        p = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "font_vi_ff_ops.py")],
            capture_output=True, text=True,
        )
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)

    def test_alignment_uuencode_shield_and_patch_delta(self):
        from alignment import ass_parser

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ep = td_p / "ep01.ass"
            ep.write_text(SAMPLE_ASS_WITH_FONTS, encoding="utf-8")
            parsed = ass_parser.parse_ass(str(ep))
            self.assertEqual(len(parsed.dialogue_cues), 2)

            # End-to-end sanitize-sync -> compile-map -> compile-map --patch-delta
            data_p = td_p / "ep01_data.json"
            subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "alignment" / "sub_align.py"),
                    "sanitize-sync", "--en-file", str(ep), "--vi-file", str(ep),
                    "--out-data", str(data_p), "--offset", "none",
                ],
                capture_output=True, text=True, check=True,
            )
            dec1_p = td_p / "decisions1.jsonl"
            dec1_p.write_text(
                json.dumps({"en": 0, "parts": [[0]], "text": "Xin chào thế giới!", "reviewed": True}, ensure_ascii=False) + "\n" +
                json.dumps({"en": 1, "parts": [[1]], "text": "Hôm nay trời rất đẹp.", "reviewed": True}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            base_map = td_p / "base_map.json"
            subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "alignment" / "sub_align.py"),
                    "compile-map", "--in-data", str(data_p), "--in-decisions", str(dec1_p),
                    "--out-map", str(base_map),
                ],
                capture_output=True, text=True, check=True,
            )
            delta_dec_p = td_p / "delta_decisions.jsonl"
            delta_dec_p.write_text(
                json.dumps({"en": 1, "parts": [[1]], "text": "Hôm nay trời đẹp thật!", "reviewed": True}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            out_map = td_p / "patched_map.json"
            p = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "alignment" / "sub_align.py"),
                    "compile-map", "--in-data", str(data_p), "--in-decisions", str(delta_dec_p),
                    "--patch-delta", str(base_map), "--out-map", str(out_map),
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("delta-patched", p.stdout)
            patched = json.loads(out_map.read_text(encoding="utf-8"))
            self.assertEqual(patched["mappings"]["0"]["vi_text"], "Xin chào thế giới!")
            self.assertEqual(patched["mappings"]["1"]["vi_text"], "Hôm nay trời đẹp thật!")

    def test_ocr_worker_crop_filter_and_uuencode_shield(self):
        import ocr_worker

        f_custom = ocr_worker._crop_filter(crop_mode="custom", crop_box="10,20,300,80")
        self.assertTrue(f_custom.startswith("crop=300:80:10:20"), f_custom)
        f_top = ocr_worker._crop_filter(crop_mode="top")
        self.assertTrue(f_top.startswith("crop=in_w:in_h*0.24:0:in_h*0.02"), f_top)

        with tempfile.TemporaryDirectory() as td:
            ep = Path(td) / "ep.ass"
            ep.write_text(SAMPLE_ASS_WITH_FONTS, encoding="utf-8")
            cues, _, is_ass, _ = ocr_worker.parse_sub_file(str(ep))
            self.assertTrue(is_ass)
            self.assertEqual(len(cues), 2)

    def test_kfx_inspect_suspect_items_and_filters(self):
        with tempfile.TemporaryDirectory() as td:
            p_ass = Path(td) / "kfx.ass"
            p_ass.write_text(
                "[Script Info]\nScriptType: v4.00+\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Comment: 0,0:00:01.00,0:00:02.00,OP,,0,0,0,template line,!retime(\"line\",0,0)!text\n"
                "Dialogue: 0,0:00:01.00,0:00:02.00,OP,,0,0,0,fx,rendered\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "kfx_inspect.py"), str(p_ass), "--only-suspects", "--limit", "5", "--compact"],
                capture_output=True, text=True, check=True,
            )
            rep = json.loads(proc.stdout)
            self.assertIn("suspect_items", rep)
            self.assertEqual(rep["counts"]["generated_fx"], 1)

    def test_surface_warp_presets_and_acyclic_imports(self):
        import surface_warp_core

        preset = surface_warp_core.resolve_ribbon_preset("dark_fabric")
        self.assertEqual(preset["preset"], "dark_fabric")
        with self.assertRaises(ValueError):
            surface_warp_core.resolve_ribbon_preset("nonexistent_preset")

        for mod_name in ("surface_warp_diagnose.py", "surface_warp_mesh.py", "surface_warp_ribbon.py"):
            src = (SCRIPTS_DIR / mod_name).read_text(encoding="utf-8")
            self.assertNotIn("def _sw(", src, f"Circular _sw() shim remains in {mod_name}")
            self.assertNotIn("import surface_warp as", src, f"Circular import remains in {mod_name}")

    def test_object_clip_perception_quality_gate_suspect_items(self):
        import object_clip_perception

        frames = [
            {"frame_index_0based": 0, "active": True, "area_px": 5000, "vertex_count": 20, "bbox": [100, 100, 180, 160]},
            {"frame_index_0based": 1, "active": False, "area_px": 0, "vertex_count": 0, "bbox": None},
            {"frame_index_0based": 2, "active": True, "area_px": 5100, "vertex_count": 22, "bbox": [102, 100, 182, 160]},
        ]
        gate = object_clip_perception.evaluate_subject_quality_gate(frames, (1920, 1080))
        self.assertIn("suspect_items", gate)
        self.assertIn("suspect_frames", gate)
        self.assertIn(1, gate["suspect_frames"])
        self.assertTrue(any(item["frame"] == 1 and item["kind"] == "empty_spike" for item in gate["suspect_items"]))

    def test_colab_workers_malformed_ass_worker_args_clean_exit(self):
        workers = [
            SCRIPTS_DIR / "colab_embed_worker.py",
            SCRIPTS_DIR / "colab_vector_worker.py",
            SCRIPTS_DIR / "colab_workers" / "audio_align_worker.py",
            SCRIPTS_DIR / "colab_workers" / "mesh_track_roto_worker.py",
            SCRIPTS_DIR / "colab_workers" / "ocr_sr_sign_scan_worker.py",
            SCRIPTS_DIR / "colab_workers" / "param_opt_worker.py",
            SCRIPTS_DIR / "colab_workers" / "surface_depth_worker.py",
        ]
        env = dict(os.environ)
        env["ASS_WORKER_ARGS"] = "{bad-json"
        for w in workers:
            proc = subprocess.run([sys.executable, str(w)], env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2, f"{w.name} did not return exit 2 on malformed ASS_WORKER_ARGS")
            self.assertNotIn("Traceback", proc.stderr, f"{w.name} leaked traceback on malformed ASS_WORKER_ARGS")

    def test_surface_warp_core_shading_scan_overflow_and_standalone_regressions(self):
        import shutil
        import _common
        import scan_layout_overflow
        import surface_warp_core
        import surface_warp_shading

        # 1. surface_warp_core wrappers match _common signatures
        self.assertEqual(surface_warp_core._format_ass_bgr([255, 16, 32]), "&H2010FF&")
        self.assertEqual(surface_warp_core._fmt_num(1.234, precision=2), "1.23")
        sentinel_img = object()
        with mock.patch.object(_common, "lazy_pil", return_value=(sentinel_img, None, None)):
            self.assertIs(surface_warp_core._pil_image(), sentinel_img)

        # 2. surface_warp_shading OKLab helper unpacks 3-channel args cleanly
        shaded = surface_warp_shading._shade_oklab_rgb([200, 120, 80], 0.8)
        self.assertEqual(len(shaded), 3)
        self.assertTrue(all(isinstance(c, int) and 0 <= c <= 255 for c in shaded))

        # 3. scan_layout_overflow.parse_ass renders events with ev.values
        with tempfile.TemporaryDirectory() as td:
            ep = Path(td) / "ov.ass"
            ep.write_text(SAMPLE_ASS_WITH_FONTS, encoding="utf-8")
            prx, pry, styles, events = scan_layout_overflow.parse_ass(str(ep))
            self.assertEqual((prx, pry), (1920, 1080))
            self.assertIn("Default", styles)
            self.assertEqual(len(events), 2)
            self.assertTrue(events[0]["raw"].startswith("Dialogue:"))

        # 4. Standalone execution without _common.py and agent_io.py
        with tempfile.TemporaryDirectory(prefix="standalone_no_common_") as td:
            iso = Path(td) / "scripts"
            iso.mkdir()
            for name in (
                "cel_font.py", "font_pack.py", "motion_fit.py",
                "typesetting_subs.py", "ocr_worker.py", "craft_bridge.py",
            ):
                shutil.copyfile(SCRIPTS_DIR / name, iso / name)
                p = subprocess.run(
                    [sys.executable, str(iso / name), "--schema", "--compact"],
                    cwd=td, capture_output=True, text=True,
                )
                self.assertEqual(p.returncode, 0, f"{name} standalone failed: {p.stderr}")
                self.assertEqual(json.loads(p.stdout)["schema"], "ass-studio.cli-schema.v1")
            # kfx_inspect requires ass_tools.py sibling, but must still run without _common.py/agent_io.py
            shutil.copyfile(SCRIPTS_DIR / "ass_tools.py", iso / "ass_tools.py")
            shutil.copyfile(SCRIPTS_DIR / "kfx_inspect.py", iso / "kfx_inspect.py")
            p_kfx = subprocess.run(
                [sys.executable, str(iso / "kfx_inspect.py"), "--schema", "--compact"],
                cwd=td, capture_output=True, text=True,
            )
            self.assertEqual(p_kfx.returncode, 0, f"kfx_inspect.py standalone failed: {p_kfx.stderr}")
            self.assertEqual(json.loads(p_kfx.stdout)["schema"], "ass-studio.cli-schema.v1")


if __name__ == "__main__":
    unittest.main()
