#!/usr/bin/env python3
"""Comprehensive unittest contracts for scripts/ass_organize.py (Track 3)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ass_organize  # noqa: E402
import ass_tools  # noqa: E402


RICH_ASS_TEXT = (
    "[Script Info]\r\n"
    "Title: Rich Org Fixture\r\n"
    "ScriptType: v4.00+\r\n"
    "PlayResX: 1920\r\n"
    "PlayResY: 1080\r\n"
    "LayoutResX: 1920\r\n"
    "LayoutResY: 1080\r\n"
    "ScaledBorderAndShadow: yes\r\n"
    "\r\n"
    "[Aegisub Project Garbage]\r\n"
    "Audio File: ep01.mkv\r\n"
    "Active Line: 4\r\n"
    "\r\n"
    "[V4+ Styles]\r\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
    "Alignment, MarginL, MarginR, MarginV, Encoding\r\n"
    "Style: Default,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1\r\n"
    "Style: Episode,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1\r\n"
    "Style: ShopSign,Arial,52,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,20,1\r\n"
    "Style: OP_Romaji,Arial,44,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,20,1\r\n"
    "Style: ED_VI,Arial,44,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,20,1\r\n"
    "\r\n"
    "[Fonts]\r\n"
    "fontname: fake_font.ttf\r\n"
    "[0123456789012345678901234567890123456789012345678901234567890123456789012345678]\r\n"
    "\r\n"
    "[Events]\r\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n"
    "Comment: 0,0:00:00.00,0:00:01.00,Default,tmpl,0,0,0,kara,template line\r\n"
    "Dialogue: 0,0:00:01.00,0:00:03.00,Default,Ichika,0,0,0,,Chào buổi sáng!\r\n"
    "Dialogue: 0,0:00:02.00,0:00:04.00,Episode,Kaito,0,0,0,,Chúc ngủ ngon.\r\n"
    "Dialogue: 1,0:00:02.00,0:00:05.00,ShopSign,store_a,0,0,0,,{=5}{\\pos(100,100)}Cửa hàng sách\r\n"
    "Dialogue: 1,0:00:02.00,0:00:05.00,ShopSign,store_a,0,0,0,,{\\pos(100,100)}Lớp 2 cùng Layer\r\n"
    "Dialogue: 2,0:00:05.00,0:00:05.04,Default,SURF:bottle.fill,0,0,0,,{\\p1}m 0 0 l 10 0 10 10\r\n"
    "Dialogue: 3,0:00:06.00,0:00:06.04,Default,CLIP:pillar.mask,0,0,0,,{\\iclip(m 0 0 l 20 0 20 20)}Text\r\n"
    "Dialogue: 0,0:00:10.00,0:00:13.00,OP_Romaji,,0,0,0,,{\\k50}Ki{\\k50}mi\r\n"
    "Dialogue: 0,0:00:10.00,0:00:13.00,ED_VI,,0,0,0,,Tạm biệt nhé\r\n"
    "Comment: 0,0:00:01.00,0:00:03.00,Default,reviewer,0,0,0,qc,CẦN NGHE lại câu này\r\n"
    "Comment: 0,0:00:06.00,0:00:08.00,Default,SRC:pillar,0,0,0,backup,Original sign backup\r\n"
    "\r\n"
    "[Aegisub Extradata]\r\n"
    "Data: 5,a-mo,e{\"scale\"#3A100#2C\"ok\"#3Atrue}\r\n"
)
RICH_ASS_BYTES = b"\xef\xbb\xbf" + RICH_ASS_TEXT.encode("utf-8")


class TestActorTaxonomyAPI(unittest.TestCase):
    def test_make_and_parse_actor_roundtrip(self):
        cases = [
            ("DLG", "Ichika", None, "DLG:Ichika", "01_DIALOGUE"),
            ("dialogue", "Narrator", None, "DLG:Narrator", "01_DIALOGUE"),
            ("SIGN", "road_sign", "base", "SIGN:road_sign.base", "02_SIGNS"),
            ("surface", "bottle_label", "fill", "SURF:bottle_label.fill", "03_SURFACE"),
            ("SURF", "shirt", "shade", "SURF:shirt.shade", "03_SURFACE"),
            ("mask", "pillar", "mask", "CLIP:pillar.mask", "04_CLIP"),
            ("OP", "romaji", None, "OP:romaji", "05_SONGS"),
            ("ED", "vi", None, "ED:vi", "05_SONGS"),
            ("INS", "track01", "vi", "INS:track01.vi", "05_SONGS"),
            ("fx", "particles", None, "FX:particles", "06_FX"),
            ("qc", "qc", None, "NOTE:qc", "07_NOTES"),
            ("source", "pillar", None, "SRC:pillar", "07_NOTES"),
        ]
        for cat, slug, role, expected, expected_group in cases:
            with self.subTest(expected=expected):
                built = ass_organize.make_actor(cat, slug, role)
                self.assertEqual(built, expected)
                parsed = ass_organize.parse_actor(built)
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed["group_key"], expected_group)
                self.assertFalse(parsed["is_fold"])

    def test_make_actor_fold_and_invalid_inputs(self):
        f_top = ass_organize.make_actor("FOLD", "03_SURFACE")
        self.assertEqual(f_top, "FOLD:03_SURFACE")
        p_top = ass_organize.parse_actor(f_top)
        self.assertTrue(p_top["is_fold"])
        self.assertEqual(p_top["group_key"], "03_SURFACE")

        f_sub = ass_organize.make_actor("FOLD", "03_SURFACE", "bottle")
        self.assertEqual(f_sub, "FOLD:03_SURFACE/bottle")
        p_sub = ass_organize.parse_actor(f_sub)
        self.assertTrue(p_sub["is_fold"])
        self.assertEqual(p_sub["role"], "bottle")

        for bad in (
            ("UNKNOWN", "x", None),
            ("SIGN", "bad,comma", None),
            ("SIGN", "bad\nline", None),
            ("SIGN", "bad.dot", None),
            ("SIGN", "x", "bad,role"),
            ("SIGN", "", None),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ass_organize.make_actor(*bad)

    def test_inline_string_codec_matches_aegisub_spec(self):
        raw = '{"style":"Alt","text":"a|b#c"}'
        enc = ass_organize.inline_string_encode(raw)
        self.assertEqual(enc, '{"style"#3A"Alt"#2C"text"#3A"a#7Cb#23c"}')
        self.assertEqual(ass_organize.inline_string_decode(enc), raw)
        # Semicolon MUST remain literal for _aegi_folddata
        self.assertEqual(ass_organize.inline_string_encode("0;1;42"), "0;1;42")

    def test_extradata_marker_attach_and_selective_remove(self):
        self.assertEqual(ass_organize.attach_extradata_id("Hello", 10), "{=10}Hello")
        self.assertEqual(ass_organize.attach_extradata_id("{=5}Hello", 10), "{=5=10}Hello")
        self.assertEqual(ass_organize.attach_extradata_id("{=5=10}Hello", 10), "{=5=10}Hello")
        self.assertEqual(ass_organize.remove_extradata_ids("{=5=10}Hello", {10}), "{=5}Hello")
        self.assertEqual(ass_organize.remove_extradata_ids("{=10}Hello", {10}), "Hello")
        self.assertEqual(ass_organize.remove_extradata_ids("{\\pos(1,2)}Hello", {10}), "{\\pos(1,2)}Hello")


class TestFoldWrapAndAppendAPI(unittest.TestCase):
    def test_wrap_lines_in_fold_exact_aegisub_format(self):
        wrapped, extra = ass_organize.wrap_lines_in_fold(
            ["Dialogue: 2,0:00:01.00,0:00:01.04,Default,SURF:can.fill,0,0,0,,{\\p1}m 0 0 l 5 5"],
            fold_name="Can Label",
            group_key="03_SURFACE",
            fold_id=7,
            open_extradata_id=10,
            close_extradata_id=11,
            collapsed=True,
            style="Default",
            newline="\r\n",
        )
        self.assertEqual(len(wrapped), 3)
        self.assertTrue(wrapped[0].startswith("Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:03_SURFACE,0,0,0,fold_open,{=10}=== Can Label (1) ==="))
        self.assertTrue(wrapped[2].startswith("Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:03_SURFACE,0,0,0,fold_close,{=11}=== /Can Label ==="))
        self.assertTrue(all(ln.endswith("\r\n") for ln in wrapped))
        self.assertEqual(extra, [
            "Data: 10,_aegi_folddata,e0;1;7\r\n",
            "Data: 11,_aegi_folddata,e1;1;7\r\n",
        ])

    def test_append_folded_block_to_doc_preserves_header_fonts_extradata_and_bom(self):
        doc = ass_tools.Document(RICH_ASS_BYTES)
        new_lines = [
            "Dialogue: 3,0:00:08.00,0:00:08.04,Default,SURF:cheek.fill,0,0,0,,{\\p1}m 0 0 l 12 12",
            "Dialogue: 3,0:00:08.00,0:00:08.04,Default,SURF:cheek.shade,0,0,0,,{\\p1}m 0 0 l 12 12",
        ]
        out_bytes = ass_organize.append_folded_block_to_doc(
            doc,
            new_lines,
            fold_name="Cheek Warp",
            group_key="03_SURFACE",
            collapsed=True,
        )
        self.assertTrue(out_bytes.startswith(b"\xef\xbb\xbf"))
        after = ass_tools.Document(out_bytes)
        inv = after.inventory()
        # No undefined or duplicate extradata IDs; non-fold a-mo (id=5) kept untouched
        self.assertEqual(inv["extradata"]["duplicate_ids"], [])
        self.assertEqual(inv["extradata"]["undefined_referenced_ids"], [])
        self.assertEqual(inv["extradata"]["defined_count"], 3)
        self.assertIn("Data: 5,a-mo,e{\"scale\"#3A100#2C\"ok\"#3Atrue}\r\n", out_bytes.decode("utf-8-sig"))
        # Fresh IDs MUST be > 5
        self.assertIn("Data: 6,_aegi_folddata,e0;1;1\r\n", out_bytes.decode("utf-8-sig"))
        self.assertIn("Data: 7,_aegi_folddata,e1;1;1\r\n", out_bytes.decode("utf-8-sig"))
        # [Script Info] + [Fonts] + CRLF intact
        self.assertEqual(after.info["LayoutResX"], "1920")
        self.assertEqual(after.info["ScaledBorderAndShadow"], "yes")
        self.assertEqual(len(after.embedded_fonts), 1)
        self.assertTrue(all(ln.endswith("\r\n") for ln in after.lines))
        # Events inserted strictly inside [Events], NOT after [Aegisub Extradata]
        self.assertEqual(after.warnings, [])
        # Lint passes with 0 errors
        lint_res = ass_organize.lint_organization(after)
        self.assertEqual(lint_res["error_count"], 0)
        self.assertEqual(lint_res["fold_count"], 1)


class TestOrganizeRoundtripAndLint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ass_org_test_")
        self.root = Path(self.tmp.name)
        self.src = self.root / "input.ass"
        self.src.write_bytes(RICH_ASS_BYTES)

    def tearDown(self):
        self.tmp.cleanup()

    def test_organize_full_nesting_idempotent_and_strip_roundtrip(self):
        out1 = self.root / "org1.ass"
        out2 = self.root / "org2.ass"
        stripped = self.root / "stripped.ass"

        res1 = ass_organize.organize_document(
            self.src, out1, nest_subgroups=True, fold_style="aegisub", lang="vi"
        )
        self.assertTrue(res1["payload_multiset_match"])
        self.assertTrue(res1["bom_preserved"])
        self.assertEqual(res1["extradata_after"]["duplicate_ids"], [])
        self.assertEqual(res1["extradata_after"]["undefined_referenced_ids"], [])

        # All 7 groups present in exact order!
        group_keys = [g["group_key"] for g in res1["groups"]]
        self.assertEqual(group_keys, list(ass_organize.GROUP_ORDER))

        doc1 = ass_tools.Document.read(out1)
        self.assertEqual(doc1.warnings, [])
        self.assertEqual(len(doc1.embedded_fonts), 1)
        self.assertEqual(doc1.info["LayoutResX"], "1920")
        self.assertTrue(all(ln.endswith("\r\n") for ln in doc1.lines))
        # Non-fold extradata preserved intact on both section and event
        raw1 = out1.read_bytes().decode("utf-8-sig")
        self.assertIn('Data: 5,a-mo,e{"scale"#3A100#2C"ok"#3Atrue}', raw1)
        self.assertIn("{=5}{\\pos(100,100)}Cửa hàng sách", raw1)

        # Style "Episode" MUST stay in 01_DIALOGUE (no false OP match!)
        # Same-layer sign lines MUST stay in original relative order!
        sign_texts = [
            ev.data()["Text"]
            for ev in doc1.events.values()
            if ev.data()["Name"].startswith("SIGN:")
        ]
        self.assertEqual(
            sign_texts,
            ["{=5}{\\pos(100,100)}Cửa hàng sách", "{\\pos(100,100)}Lớp 2 cùng Layer"],
        )
        dlg_texts = [
            ev.data()["Text"]
            for ev in doc1.events.values()
            if ev.kind == "Dialogue" and ev.data()["Name"] in ("Ichika", "Kaito")
        ]
        self.assertEqual(dlg_texts, ["Chào buổi sáng!", "Chúc ngủ ngon."])

        # Lint organized output MUST be PASS (0 errors, 0 warnings)
        lint_res = ass_organize.lint_organization(doc1)
        self.assertEqual(lint_res["status"], "PASS", f"Unexpected lint issues: {lint_res['issues']}")
        self.assertEqual(lint_res["error_count"], 0)
        self.assertEqual(lint_res["warning_count"], 0)

        # Idempotent: organizing organized file yields byte-identical output!
        res2 = ass_organize.organize_document(
            out1, out2, nest_subgroups=True, fold_style="aegisub", lang="vi"
        )
        self.assertTrue(res2["payload_multiset_match"])
        self.assertEqual(out1.read_bytes(), out2.read_bytes())

        # Strip folds restores non-fold extradata and exact event multiset
        strip_res = ass_organize.strip_folds(out1, stripped)
        self.assertTrue(strip_res["payload_multiset_match"])
        self.assertEqual(strip_res["removed_fold_extradata_ids"], res1["extradata_after"]["defined_count"] - 1)
        doc_s = ass_tools.Document.read(stripped)
        self.assertEqual(doc_s.inventory()["extradata"]["defined_count"], 1)
        self.assertEqual(doc_s.inventory()["extradata"]["undefined_referenced_ids"], [])
        self.assertIn("Data: 5,a-mo,", stripped.read_bytes().decode("utf-8-sig"))

    def test_organize_comment_only_en_and_no_preserve_dialogue(self):
        out = self.root / "comment_only.ass"
        res = ass_organize.organize_document(
            self.src,
            out,
            fold_style="comment-only",
            lang="en",
            preserve_dialogue_actor=False,
        )
        self.assertTrue(res["payload_multiset_match"])
        raw = out.read_bytes().decode("utf-8-sig")
        self.assertNotIn("_aegi_folddata", raw)
        self.assertIn("[01 | DIALOGUE] Dialogue", raw)
        self.assertIn("DLG:Ichika", raw)
        self.assertIn("DLG:Kaito", raw)
        doc = ass_tools.Document.read(out)
        lint_strict = ass_organize.lint_organization(doc, strict_dialogue_actor=True)
        self.assertEqual(lint_strict["status"], "PASS", f"Unexpected strict lint: {lint_strict['issues']}")

    def test_organize_protect_groups_keeps_dialogue_raw_bytes(self):
        out = self.root / "protected.ass"
        ass_organize.organize_document(
            self.src,
            out,
            preserve_dialogue_actor=False,
            protect_groups=["01_DIALOGUE"],
        )
        raw = out.read_bytes().decode("utf-8-sig")
        # Protected dialogue stays bare Ichika / Kaito even with preserve_dialogue_actor=False
        self.assertIn("Dialogue: 0,0:00:01.00,0:00:03.00,Default,Ichika,0,0,0,,Chào buổi sáng!\r\n", raw)
        self.assertIn("Dialogue: 0,0:00:02.00,0:00:04.00,Episode,Kaito,0,0,0,,Chúc ngủ ngon.\r\n", raw)
        self.assertNotIn("DLG:Ichika", raw)

    def test_wrap_line_range_subcommand_logic(self):
        out = self.root / "wrapped.ass"
        # Find the physical line numbers of SURF and CLIP events
        doc = ass_tools.Document.read(self.src)
        surf_line = next(ln for ln, ev in doc.events.items() if "SURF:bottle.fill" in ev.data()["Name"])
        clip_line = next(ln for ln, ev in doc.events.items() if "CLIP:pillar.mask" in ev.data()["Name"])
        res = ass_organize.wrap_line_range(
            self.src, out, group_key="03_SURFACE", title="Bottle+Pillar",
            line_start=surf_line, line_end=clip_line, collapsed=True,
        )
        self.assertEqual(res["wrapped_line_count"], 2)
        insp = ass_organize.inspect_folds(ass_tools.Document.read(out))
        self.assertEqual(insp["fold_count"], 1)
        self.assertEqual(insp["folds"][0]["event_count"], 2)
        self.assertEqual(insp["status"], "PASS")

    def test_lint_detects_corrupt_folds_and_actor_violations(self):
        bad_ass = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,48\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:01_DIALOGUE,0,0,0,fold_open,{=1=2}Bad dual boundary\n"
            "Dialogue: 0,0:00:01.00,0:00:02.00,Default,FOLD:01_DIALOGUE,0,0,0,,{=3}Fold actor on dialogue\n"
            "Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:02_SIGNS,0,0,0,fold_open,{=4}Crossing open\n"
            "Comment: 0,0:00:00.00,0:00:00.00,Default,FOLD:01_DIALOGUE,0,0,0,fold_close,{=5}Crossing close\n"
            "Dialogue: 0,0:00:03.00,0:00:04.00,Default,Ichika,0,0,0,,{=99}Undefined ref\n"
            "\n"
            "[Aegisub Extradata]\n"
            "Data: 1,_aegi_folddata,e0;1;1\n"
            "Data: 2,_aegi_folddata,e1;1;1\n"
            "Data: 3,_aegi_folddata,e0;1;2\n"
            "Data: 4,_aegi_folddata,e0;1;3\n"
            "Data: 5,_aegi_folddata,e1;1;2\n"
            "Data: 5,_aegi_folddata,e1;1;2\n"
            "Data: 8,_aegi_folddata,e0;1;9\n"
        )
        doc = ass_tools.Document(bad_ass.encode("utf-8"))
        rep = ass_organize.lint_organization(doc, strict_dialogue_actor=True)
        self.assertEqual(rep["status"], "FAIL")
        issue_names = {i["issue"] for i in rep["issues"]}
        for expected in (
            "multiple_fold_markers_on_same_line",
            "fold_actor_on_dialogue_event",
            "crossing_or_mismatched_fold",
            "undefined_extradata_reference",
            "duplicate_extradata_id",
            "orphan_fold_extradata_id",
            "dialogue_carries_fold_extradata",
            "noncanonical_actor",
        ):
            self.assertIn(expected, issue_names, f"Missing expected issue {expected!r} in {issue_names}")

    def test_cli_schema_compact_errors_overwrite_guard_and_standalone(self):
        out = self.root / "cli_out.ass"
        # --schema exits 0 on all subcommands
        for sub in ("organize", "wrap", "lint", "inspect-folds", "strip-folds"):
            p = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), sub, "--schema", "--compact"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p.stdout.strip().splitlines()), 1)
            self.assertEqual(json.loads(p.stdout)["schema"], "ass-studio.cli-schema.v1")

        # Non-overwrite guard returns exit 2 + 1-line JSON error on stderr
        p_ow = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), "organize", str(self.src), "--output", str(self.src)],
            capture_output=True, text=True,
        )
        self.assertEqual(p_ow.returncode, 2)
        self.assertEqual(json.loads(p_ow.stderr)["ok"], False)

        # Env var ASS_STUDIO_COMPACT=1
        env = dict(os.environ, ASS_STUDIO_COMPACT="1")
        p_org = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), "organize", str(self.src), "--output", str(out), "--nest-subgroups"],
            capture_output=True, text=True, check=True, env=env,
        )
        self.assertEqual(len(p_org.stdout.strip().splitlines()), 1)
        self.assertTrue(json.loads(p_org.stdout)["payload_multiset_match"])

        p_lint = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), "lint", str(out), "--strict"],
            capture_output=True, text=True, check=True, env=env,
        )
        self.assertEqual(json.loads(p_lint.stdout)["status"], "PASS")

        p_insp = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_organize.py"), "inspect-folds", str(out)],
            capture_output=True, text=True, check=True, env=env,
        )
        self.assertEqual(json.loads(p_insp.stdout)["fold_count"], 12)  # 7 top + 5 nested (1 sign + 1 surf + 1 clip + 2 song)

        # Standalone fallback without agent_io.py (only ass_tools.py + ass_organize.py)
        iso_dir = self.root / "isolated_scripts"
        iso_dir.mkdir()
        shutil.copyfile(SCRIPTS_DIR / "ass_tools.py", iso_dir / "ass_tools.py")
        shutil.copyfile(SCRIPTS_DIR / "ass_organize.py", iso_dir / "ass_organize.py")
        p_iso = subprocess.run(
            [sys.executable, str(iso_dir / "ass_organize.py"), "lint", str(out), "--compact"],
            cwd=str(self.root),
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(len(p_iso.stdout.strip().splitlines()), 1)
        self.assertEqual(json.loads(p_iso.stdout)["status"], "PASS")

    def test_nested_fold_ids_monotonic_outer_before_inner_and_no_trailing_space(self):
        out = self.root / "monotonic.ass"
        ass_organize.organize_document(
            self.src, out, nest_subgroups=True, fold_style="aegisub", lang="vi"
        )
        doc = ass_tools.Document.read(out)
        fold_lines = [ln.rstrip("\r\n") for ln in doc.lines if ",FOLD:" in ln]
        self.assertTrue(fold_lines)
        for ln in fold_lines:
            self.assertEqual(ln, ln.rstrip(" \t"), f"Trailing whitespace in fold line: {ln!r}")

        secs = ass_organize._locate_sections(doc.lines)
        ext_sec = next(s for s in secs if s["name"] == "aegisub extradata")
        ext_entries = {
            e["id"]: e for e in ass_organize._parse_extradata_entries(doc.lines, ext_sec) if e["is_fold"]
        }
        import re as _re
        marker_re = _re.compile(r"\{=(\d+)\}")
        seen_outer: dict[str, tuple[int, int]] = {}
        for ev in doc.events.values():
            row = ev.data()
            actor = row.get("Name", "")
            if not actor.startswith("FOLD:") or row.get("Effect") != "fold_open":
                continue
            m = marker_re.match(row.get("Text", ""))
            self.assertIsNotNone(m)
            eid = int(m.group(1))
            fid = ext_entries[eid]["fold_info"]["fold_id"]
            gkey = actor[len("FOLD:"):]
            if "/" not in gkey:
                seen_outer[gkey] = (eid, fid)
            else:
                parent = gkey.split("/", 1)[0]
                self.assertIn(parent, seen_outer)
                parent_eid, parent_fid = seen_outer[parent]
                self.assertLess(parent_eid, eid, f"Outer {parent} eid should precede inner {gkey}")
                self.assertLess(parent_fid, fid, f"Outer {parent} fold_id should precede inner {gkey}")


if __name__ == "__main__":
    unittest.main()
