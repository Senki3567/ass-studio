"""Loss-preserving ASS field-edit contracts; no language or visual claims."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import ass_tools


FIXTURE_TEXT = """[Script Info]\r
Title: Roundtrip fixture\r
[Unknown Section]\r
Keep: exactly,including,commas\r
[V4+ Styles]\r
Format: Name, Fontname, Fontsize\r
Style: Main,Arial,42\r
[Events]\r
Format: Layer, Start, End, Style, Actor, MarginL, MarginR, MarginV, Effect, Text\r
Comment: 0,0:00:01.00,0:00:02.00,Main,template,0000,0000,0000,kara,template line\r
Dialogue: 1,0:00:02.00,0:00:04.00,Main,A,0000,0000,0000,,Hello, with commas\r
Dialogue: 2,0:00:02.00,0:00:04.00,Main,A,0000,0000,0000,,Hello, with commas\r
"""
FIXTURE = b'\xef\xbb\xbf' + FIXTURE_TEXT.encode('utf-8')


class AssToolsContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ass tools test ')
        self.root = Path(self.temp.name)
        self.source = self.root / 'source file.ass'
        self.source.write_bytes(FIXTURE)
        self.doc = ass_tools.Document.read(self.source)
        self.events = list(self.doc.events.values())

    def tearDown(self):
        self.temp.cleanup()

    def plan(self, event, allowed, updates, expect_updates=None, baseline=None):
        row = event.data()
        expect = {key: row[key] for key in ('Start', 'End', 'Style', 'Name', 'Text')}
        if expect_updates:
            expect.update(expect_updates)
        data = {
            'baseline_sha256': baseline or self.doc.sha256,
            'allowed_fields': allowed,
            'edits': [{'line': event.line, 'kind': event.kind, 'expect': expect, 'set': updates}],
        }
        path = self.root / 'plan.json'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return path

    def test_no_edit_roundtrip_is_byte_identical(self):
        self.assertEqual(self.doc.serialize(), FIXTURE)
        self.assertEqual(self.doc.bom, b'\xef\xbb\xbf')
        self.assertTrue(all(line.endswith('\r\n') for line in self.doc.lines))
        self.assertEqual(self.doc.events[self.events[0].line].data()['Name'], 'template')

    def test_name_only_patch_preserves_every_other_byte_and_event_kind(self):
        event = self.events[1]
        output = self.root / 'candidate.ass'
        result = ass_tools.patch(self.source, self.plan(event, ['Actor'], {'Actor': 'Speaker VI'}), output)
        self.assertTrue(result['scope_pass'])
        self.assertEqual(result['event_changes'], [{'line': event.line, 'kind': 'Dialogue', 'fields': ['Name']}])
        after = ass_tools.Document.read(output)
        self.assertEqual(after.events[self.events[0].line].kind, 'Comment')
        for index, (before_line, after_line) in enumerate(zip(self.doc.lines, after.lines), 1):
            if index != event.line:
                self.assertEqual(before_line, after_line)

    def test_text_may_contain_commas_and_duplicate_row_remains_distinct(self):
        event = self.events[1]
        output = self.root / 'text candidate.ass'
        value = 'Xin chào, vẫn giữ, nhiều dấu phẩy'
        ass_tools.patch(self.source, self.plan(event, ['Text'], {'Text': value}), output)
        after = ass_tools.Document.read(output)
        self.assertEqual(after.events[event.line].data()['Text'], value)
        self.assertEqual(after.events[self.events[2].line].data()['Text'], 'Hello, with commas')

    def test_unapproved_field_is_rejected(self):
        event = self.events[1]
        with self.assertRaisesRegex(ValueError, 'unapproved'):
            ass_tools.patch(self.source, self.plan(event, ['Name'], {'Text': 'No'}), self.root / 'bad.ass')

    def test_stale_baseline_hash_is_rejected(self):
        event = self.events[1]
        with self.assertRaisesRegex(ValueError, 'Baseline SHA256 differs'):
            ass_tools.patch(self.source, self.plan(event, ['Name'], {'Name': 'B'}, baseline='0' * 64), self.root / 'bad.ass')

    def test_wrong_expected_identity_is_rejected(self):
        event = self.events[1]
        with self.assertRaisesRegex(ValueError, 'Expected Text differs'):
            ass_tools.patch(self.source, self.plan(event, ['Name'], {'Name': 'B'}, {'Text': 'wrong row'}), self.root / 'bad.ass')

    def test_comma_in_non_text_field_is_rejected(self):
        event = self.events[1]
        with self.assertRaisesRegex(ValueError, 'Comma is invalid in Effect'):
            ass_tools.patch(self.source, self.plan(event, ['Effect'], {'Effect': 'one,two'}), self.root / 'bad.ass')

    def test_source_output_alias_is_rejected(self):
        event = self.events[1]
        before = hashlib.sha256(self.source.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, 'distinct candidate'):
            ass_tools.patch(self.source, self.plan(event, ['Name'], {'Name': 'B'}), self.source)
        self.assertEqual(before, hashlib.sha256(self.source.read_bytes()).hexdigest())



    def test_lint_tags_detects_trailing_backslash_duplicate_pos_and_nested_t(self):
        bad_text = r"{\pos(100,200)\pos(300,400)\opacity50\t(0,200,\t(0,100,\blur2))\}Xin chào"
        res = ass_tools.lint_event_text(bad_text)
        issue_kinds = {item["issue"] for item in res["issues"]}
        self.assertIn("trailing_backslash_before_brace_close", issue_kinds)
        self.assertIn("duplicate_singleton_tag_in_block", issue_kinds)
        self.assertIn("hallucinated_override_tag", issue_kinds)
        self.assertIn("nested_transform_tag", issue_kinds)
        self.assertEqual(res["visible_text"], "Xin chào")

    def test_timing_qc_respects_1_to_n_cluster_immunity_and_flags_cut_bleed(self):
        sample_ass = """[Script Info]
PlayResX: 1920
PlayResY: 1080
[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Default,Arial,48
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:01.25,Default,Ichika,0,0,0,,Câu mở đầu nối tiếp...
Dialogue: 0,0:00:01.30,0:00:03.00,Default,Ichika,0,0,0,,phần hai của cùng lượt nói.
Dialogue: 0,0:00:05.00,0:00:05.20,Default,Kaito,0,0,0,,Chớp!
Dialogue: 0,0:00:05.26,0:00:07.05,Default,Remon,0,0,0,,Câu này kết thúc sát cảnh cắt.
"""
        doc = ass_tools.Document(sample_ass.encode("utf-8"))
        report = ass_tools.audit_timing(doc, styles="Default", cuts_ms=[7000])
        self.assertEqual(report["continuation_clusters_count"], 1)
        types_by_line = [(i["line"], i["type"]) for i in report["issues"]]
        # Line 9 (0:00:01.00 -> 0:00:01.25) is 250ms and has 50ms gap to line 10,
        # but because it is in a 1:N cluster for Ichika, neither flash_cue nor micro_gap is raised!
        self.assertNotIn((9, "flash_cue"), types_by_line)
        self.assertNotIn((9, "micro_gap"), types_by_line)
        # Line 11 (Kaito -> Remon) has both flash_cue (200ms) and micro_gap (60ms)
        self.assertIn((11, "flash_cue"), types_by_line)
        self.assertIn((11, "micro_gap"), types_by_line)
        # Line 12 ends at 7050ms, bleeding 50ms past the 7000ms cut
        self.assertIn((12, "cut_bleed_end"), types_by_line)

    def test_series_audit_detects_cross_episode_style_divergence(self):
        ep1 = self.root / "ep01.ass"
        ep2 = self.root / "ep02.ass"
        ep1.write_text(FIXTURE_TEXT, encoding="utf-8")
        ep2.write_text(FIXTURE_TEXT.replace("Style: Main,Arial,42", "Style: Main,Arial,54"), encoding="utf-8")
        report = ass_tools.audit_series([ep1, ep2])
        self.assertIn("Main", report["style_divergences_across_episodes"])
        self.assertEqual(report["episode_count"], 2)


if __name__ == '__main__':
    unittest.main()

class TestSyncFBF(unittest.TestCase):
    def test_sync_fbf_theorem_coverage(self):
        # Fixture with FBF line of duration 10ms (0.01s)
        text = """[Script Info]\r
Title: FBF Test\r
ScriptType: v4.00+\r
PlayResX: 1920\r
PlayResY: 1080\r
\r
[V4+ Styles]\r
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\r
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\r
\r
[Events]\r
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r
Dialogue: 0,0:00:00.00,0:00:00.01,Default,,0,0,0,,Frame 0\r
Dialogue: 0,0:00:00.04,0:00:00.05,Default,,0,0,0,,Frame 1\r
"""
        with tempfile.TemporaryDirectory() as td:
            in_p = Path(td) / "in.ass"
            out_p = Path(td) / "out.ass"
            in_p.write_bytes(text.encode('utf-8'))
            
            doc = ass_tools.Document.read(str(in_p))
            res = ass_tools.sync_fbf_document(doc, offset_frames=3711, output_path=str(out_p))
            self.assertEqual(res['synced_events'], 2)
            
            out_doc = ass_tools.Document.read(str(out_p))
            # Verify frame 0: 3711 * 1001 / 24000 = 154.779625s -> pts_ms = 154780 ms -> st_cs = 15478 -> 2:34.78
            ev0 = out_doc.events[13]
            self.assertEqual(ev0.data()["Start"], "0:02:34.78")
            self.assertEqual(ev0.data()["End"], "0:02:34.79")
            ev1 = out_doc.events[14]
            self.assertEqual(ev1.data()['Start'], '0:02:34.82')
            self.assertEqual(ev1.data()['End'], '0:02:34.83')

            # Verify custom FPS (e.g. 25.0 fps: 100 frames = 4.00s)
            out_25 = Path(td) / "out25.ass"
            ass_tools.sync_fbf_document(doc, offset_frames=100, fps=25.0, output_path=str(out_25))
            doc_25 = ass_tools.Document.read(str(out_25))
            self.assertEqual(doc_25.events[13].data()['Start'], '0:00:04.00')


class TestP0LintAndStyleFingerprint(unittest.TestCase):
    HEADER = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,48\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    def _doc(self, *lines):
        return ass_tools.Document((self.HEADER + "\n".join(lines) + "\n").encode("utf-8"))

    def test_an5_nonzero_origin_positive_negative_and_rotation(self):
        # Positive non-zero origin
        r_pos = ass_tools.lint_event_text(r"{\an5\p1}m 10 20 l 50 60{\p0}")
        an5_pos = [i for i in r_pos["issues"] if i["issue"] == "an5_nonzero_origin"]
        self.assertEqual(len(an5_pos), 1)
        self.assertEqual(an5_pos[0]["bbox_origin"], [10.0, 20.0])
        self.assertEqual(an5_pos[0]["severity"], "warning")

        # Negative non-zero origin
        r_neg = ass_tools.lint_event_text(r"{\an5\p1}m -5 0 l 50 50{\p0}")
        an5_neg = [i for i in r_neg["issues"] if i["issue"] == "an5_nonzero_origin"]
        self.assertEqual(len(an5_neg), 1)
        self.assertEqual(an5_neg[0]["bbox_origin"], [-5.0, 0.0])

        # \frx / \fry / \frz without \an5
        for tag in (r"\frx15", r"\fry-20", r"\frz30"):
            with self.subTest(tag=tag):
                r_rot = ass_tools.lint_event_text(f"{{{tag}\\p1}}m 3 4 l 20 20{{\\p0}}")
                self.assertIn("an5_nonzero_origin", {i["issue"] for i in r_rot["issues"]})

        # Clean: normalized origin (including split across vertices) and plain \an7
        for clean in (
            r"{\an5\p1}m 0 0 l 50 50{\p0}",
            r"{\an5\p1}m 0 10 l 10 0 l 20 20{\p0}",
            r"{\an7\p1}m 10 20 l 30 40{\p0}",
            r"{\p1}m 10 20 l 30 40{\p0\frz30}Text",
        ):
            with self.subTest(clean=clean):
                r_ok = ass_tools.lint_event_text(clean)
                self.assertNotIn("an5_nonzero_origin", {i["issue"] for i in r_ok["issues"]})

    def test_fbf_restart_tag_threshold(self):
        r40 = ass_tools.lint_event_text(r"{\t(0,200,\blur2)}A", duration_ms=40)
        self.assertIn("fbf_restart_tag", {i["issue"] for i in r40["issues"]})
        r50 = ass_tools.lint_event_text(r"{\fad(100,100)}A", duration_ms=50)
        self.assertIn("fbf_restart_tag", {i["issue"] for i in r50["issues"]})
        r51 = ass_tools.lint_event_text(r"{\t(0,200,\blur2)}A", duration_ms=51)
        self.assertNotIn("fbf_restart_tag", {i["issue"] for i in r51["issues"]})
        r_none = ass_tools.lint_event_text(r"{\t(0,200,\blur2)}A")
        self.assertNotIn("fbf_restart_tag", {i["issue"] for i in r_none["issues"]})

        doc = self._doc(r"Dialogue: 0,0:00:01.00,0:00:01.04,Default,FBF,0,0,0,,{\fad(50,50)}Frame")
        rep = ass_tools.lint_document_tags(doc)
        self.assertEqual(rep["events_with_issues_count"], 1)
        self.assertEqual(rep["findings"][0]["issues"][0]["issue"], "fbf_restart_tag")

    def test_move_velocity_jump_advisory_and_exit_zero(self):
        import io
        from contextlib import redirect_stdout

        doc = self._doc(
            # 100 px/s -> 300 px/s (3.0x accel) -> 60 px/s (0.2x = 5.0x decel)
            r"Dialogue: 0,0:00:00.00,0:00:01.00,Default,Title,0,0,0,,{\move(0,0,100,0)}A",
            r"Dialogue: 0,0:00:01.00,0:00:02.00,Default,Title,0,0,0,,{\move(100,0,400,0)}A",
            r"Dialogue: 0,0:00:02.00,0:00:03.00,Default,Title,0,0,0,,{\move(400,0,460,0)}A",
            # Different actor, same time, smooth 1.5x -> no warning
            r"Dialogue: 0,0:00:00.00,0:00:01.00,Default,Other,0,0,0,,{\move(0,0,100,0)}B",
            r"Dialogue: 0,0:00:01.00,0:00:02.00,Default,Other,0,0,0,,{\move(100,0,250,0)}B",
            # Stationary segment -> no ZeroDivisionError
            r"Dialogue: 0,0:00:05.00,0:00:06.00,Default,Hold,0,0,0,,{\move(10,10,10,10)}C",
            r"Dialogue: 0,0:00:06.00,0:00:07.00,Default,Hold,0,0,0,,{\move(10,10,200,10)}C",
        )
        rep = ass_tools.lint_document_tags(doc, max_vel_ratio=2.0)
        jumps = [i for f in rep["findings"] for i in f["issues"] if i["issue"] == "move_velocity_jump"]
        self.assertEqual(len(jumps), 2)
        self.assertTrue(all(j["advisory"] is True and j["severity"] == "warning" for j in jumps))

        # Raising threshold suppresses the 3.0x jump, leaving only 5.0x decel
        rep_hi = ass_tools.lint_document_tags(doc, max_vel_ratio=4.0)
        jumps_hi = [i for f in rep_hi["findings"] for i in f["issues"] if i["issue"] == "move_velocity_jump"]
        self.assertEqual(len(jumps_hi), 1)
        self.assertAlmostEqual(jumps_hi[0]["velocity_ratio"], 0.2, places=3)

        # CLI must stay exit 0 (advisory warning never hard-fails)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "move.ass"
            p.write_bytes(doc.raw)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ass_tools.main(["lint-tags", str(p), "--max-vel-ratio", "2.0"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["events_with_issues_count"], 2)

            # Invalid threshold returns 2
            with redirect_stdout(io.StringIO()):
                rc_bad = ass_tools.main(["lint-tags", str(p), "--max-vel-ratio", "0"])
            self.assertEqual(rc_bad, 2)

    def test_compare_style_fingerprint_detects_dropped_tags(self):
        before = self._doc(
            r"Dialogue: 0,0:00:00.00,0:00:02.00,Default,Sign,0,0,0,,{\shad0.001\1a&HFF&\3a&HFF&\4c&H112233&\blur2}Hi"
        )
        after = self._doc(
            r"Dialogue: 0,0:00:00.00,0:00:02.00,Default,Sign,0,0,0,,{\shad0\1a&Hff&\blur1.5}Hi"
        )
        # Default compare must NOT alter output fields
        plain = ass_tools.compare(before, after)
        self.assertNotIn("style_fingerprint_diff", plain)

        # With style_fingerprint=True
        diff = ass_tools.compare(before, after, style_fingerprint=True)
        fp = diff["style_fingerprint_diff"]
        self.assertEqual(fp["dropped_tags"], [r"\3a&HFF&", r"\4c&H112233&", r"\blur2", r"\shad0.001"])
        self.assertEqual(fp["added_tags"], [r"\blur1.5", r"\shad0"])
        self.assertIsNone(diff["scope_pass"])

    def test_lint_tags_strict_exit_code(self):
        import io
        from contextlib import redirect_stdout

        clean_doc = self._doc(r"Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\blur1}Clean")
        warn_doc = self._doc(r"Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\an5\p1}m -10 -5 l 10 -5 10 5")
        err_doc = self._doc(r"Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\blur1 unclosed")

        with tempfile.TemporaryDirectory() as td:
            p_clean = Path(td) / "clean.ass"
            p_warn = Path(td) / "warn.ass"
            p_err = Path(td) / "err.ass"
            p_clean.write_bytes(clean_doc.raw)
            p_warn.write_bytes(warn_doc.raw)
            p_err.write_bytes(err_doc.raw)

            with redirect_stdout(io.StringIO()):
                self.assertEqual(ass_tools.main(["lint-tags", str(p_clean), "--strict"]), 0)
                self.assertEqual(ass_tools.main(["lint-tags", str(p_warn)]), 0)
                self.assertEqual(ass_tools.main(["lint-tags", str(p_warn), "--strict"]), 2)
                self.assertEqual(ass_tools.main(["lint-tags", str(p_err)]), 0)
                self.assertEqual(ass_tools.main(["lint-tags", str(p_err), "--strict"]), 2)

    def test_timing_qc_nfc_normalizes_vietnamese_nfd(self):
        import unicodedata
        nfc_text = unicodedata.normalize("NFC", "Tiếng Việt đậm dấu")
        nfd_text = unicodedata.normalize("NFD", "Tiếng Việt đậm dấu")
        self.assertGreater(len(nfd_text), len(nfc_text))
        # 15 visible NFC chars over 0.5s -> 30 CPS (> 22)
        doc_nfc = self._doc(f"Dialogue: 0,0:00:00.00,0:00:00.50,Default,,0,0,0,,{nfc_text}")
        doc_nfd = self._doc(f"Dialogue: 0,0:00:00.00,0:00:00.50,Default,,0,0,0,,{nfd_text}")
        rep_nfc = ass_tools.audit_timing(doc_nfc, max_cps=22.0)
        rep_nfd = ass_tools.audit_timing(doc_nfd, max_cps=22.0)
        cps_nfc = [i for i in rep_nfc["issues"] if i["type"] == "high_cps"]
        cps_nfd = [i for i in rep_nfd["issues"] if i["type"] == "high_cps"]
        self.assertEqual(len(cps_nfc), 1)
        self.assertEqual(len(cps_nfd), 1)
        self.assertEqual(cps_nfc[0]["cps"], cps_nfd[0]["cps"])

    def test_timing_qc_skips_non_dialogue_actor_prefixes_by_default(self):
        events = [
            "Dialogue: 0,0:00:00.00,0:00:00.04,Default,CLIP:hands.mask,0,0,0,,Mask layer",
            "Dialogue: 1,0:00:00.00,0:00:00.04,Default,CLIP:hands.mask,0,0,0,,Mask layer 2",
            "Dialogue: 0,0:00:00.10,0:00:00.14,Default,SURF:towel.text,0,0,0,,Surf text",
            "Dialogue: 0,0:00:00.20,0:00:00.24,Default,SIGN:board.hdr,0,0,0,,Sign text",
            "Dialogue: 0,0:00:00.30,0:00:00.34,Default,FX:glow,0,0,0,,Fx text",
            "Dialogue: 0,0:00:00.40,0:00:00.44,Default,FOLD:04_CLIP,0,0,0,,Fold text",
            "Dialogue: 0,0:00:00.50,0:00:00.54,Default,SRC:hands,0,0,0,,Backup",
            "Dialogue: 0,0:00:00.60,0:00:00.64,Default,NOTE:qc,0,0,0,,Note",
            "Dialogue: 0,0:00:01.00,0:00:01.10,Default,Ichika,0,0,0,,Xin chào các bạn!",
        ]
        doc = self._doc(*events)
        rep = ass_tools.audit_timing(doc)
        self.assertEqual(rep["skipped_non_dialogue_count"], 8)
        self.assertEqual(rep["dialogue_cues_evaluated"], 1)
        ichika_line = next(ev.line for ev in doc.events.values() if ev.data().get("Name") == "Ichika")
        self.assertTrue(rep["issues"])
        self.assertTrue(all(i["line"] == ichika_line for i in rep["issues"]))

        rep_all = ass_tools.audit_timing(doc, include_non_dialogue=True)
        self.assertEqual(rep_all["skipped_non_dialogue_count"], 0)
        self.assertEqual(rep_all["dialogue_cues_evaluated"], 9)
        self.assertIn("same_speaker_overlap", [i["type"] for i in rep_all["issues"]])

    def test_font_audit_skips_unused_styles_and_checks_fc_match(self):
        from unittest import mock

        sample = """[Script Info]
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: UnusedDefault,Arial,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,10,10,10,1
Style: MissingFont,NoSuchFamilyXYZ999,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,10,10,10,1
Style: InstalledFont,TestRealFont,48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:02.00,MissingFont,A,0,0,0,,ABC
Dialogue: 0,0:00:02.00,0:00:04.00,InstalledFont,A,0,0,0,,ABC
"""
        doc = ass_tools.Document(sample.encode("utf-8"))
        with tempfile.TemporaryDirectory() as td:
            fake_ttf = Path(td) / "TestRealFont.ttf"
            fake_ttf.write_bytes(b"")
            fallback_ttf = Path(td) / "NotoSans.ttf"
            fallback_ttf.write_bytes(b"")

            def fake_run(cmd, **kwargs):
                fam = cmd[-1]
                if fam == "TestRealFont":
                    return mock.Mock(returncode=0, stdout=f"TestRealFont\t{fake_ttf}\n")
                # Simulate fontconfig returning a fallback font for unknown family
                return mock.Mock(returncode=0, stdout=f"Noto Sans\t{fallback_ttf}\n")

            fake_tt = {"cmap": mock.Mock(tables=[mock.Mock(isUnicode=lambda: True, cmap={ord("A"): "A", ord("B"): "B", ord("C"): "C"})]),
                       "name": mock.Mock(names=[mock.Mock(nameID=1, toUnicode=lambda: "TestRealFont")])}
            fake_ttlib = mock.MagicMock(TTFont=mock.Mock(return_value=fake_tt), TTCollection=mock.Mock())
            fake_ft = mock.MagicMock(ttLib=fake_ttlib)
            with mock.patch("shutil.which", return_value="/usr/bin/fc-match"), \
                 mock.patch("subprocess.run", side_effect=fake_run), \
                 mock.patch.dict(sys.modules, {"fontTools": fake_ft, "fontTools.ttLib": fake_ttlib}):
                rep = ass_tools.audit_fonts(doc, font_dirs=[])

        by_family = {row["requested_family"]: row for row in rep["font_checks"]}
        self.assertEqual(by_family["Arial"]["status"], "unused")
        self.assertEqual(by_family["Arial"]["used_char_count"], 0)
        self.assertEqual(by_family["NoSuchFamilyXYZ999"]["status"], "unverified_or_missing_in_font_dir")
        self.assertEqual(by_family["TestRealFont"]["status"], "ok")
        self.assertEqual(by_family["TestRealFont"]["matched_sources"], ["fc-match:TestRealFont.ttf"])

    def test_wave1_community_lint_fixes(self):
        import subprocess

        # 1. No-op \fad(0,0) on FBF should NOT trigger fbf_restart_tag, whereas \fad(10,0) SHOULD.
        fbf_noop = [
            f"Dialogue: 0,0:00:0{i//10}.{i%10*4:02d},0:00:0{(i+1)//10}.{(i+1)%10*4:02d},Default,Sign,0,0,0,,{{\\pos({100+i},200)\\fad(0,0)}}A"
            for i in range(6)
        ]
        rep_noop = ass_tools.lint_document_tags(self._doc(*fbf_noop))
        codes_noop = [iss["issue"] for f in rep_noop["findings"] for iss in f["issues"]]
        self.assertNotIn("fbf_restart_tag", codes_noop)

        fbf_real = [
            f"Dialogue: 0,0:00:0{i//10}.{i%10*4:02d},0:00:0{(i+1)//10}.{(i+1)%10*4:02d},Default,Sign,0,0,0,,{{\\pos({100+i},200)\\fad(10,0)}}A"
            for i in range(6)
        ]
        rep_real = ass_tools.lint_document_tags(self._doc(*fbf_real))
        codes_real = [iss["issue"] for f in rep_real["findings"] for iss in f["issues"]]
        self.assertIn("fbf_restart_tag", codes_real)

        # 2. Bare argument-less numeric tag (e.g. \blur before \bord0) triggers empty_numeric_tag_arg warning.
        doc_empty = self._doc("Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\\blur0.8\\blur\\bord0}Test")
        rep_empty = ass_tools.lint_document_tags(doc_empty)
        codes_empty = [iss["issue"] for f in rep_empty["findings"] for iss in f["issues"]]
        self.assertIn("empty_numeric_tag_arg", codes_empty)

        # 3. Unrelated lyric lines with different visible text should NOT trigger move_velocity_jump.
        doc_lyrics = self._doc(
            "Dialogue: 0,0:00:00.00,0:00:02.00,Default,ED,0,0,0,,{\\move(100,100,120,100)}First lyric line",
            "Dialogue: 0,0:00:02.00,0:00:04.00,Default,ED,0,0,0,,{\\move(120,100,900,100)}Second unrelated lyric",
        )
        rep_lyrics = ass_tools.lint_document_tags(doc_lyrics)
        codes_lyrics = [iss["issue"] for f in rep_lyrics["findings"] for iss in f["issues"]]
        self.assertNotIn("move_velocity_jump", codes_lyrics)

        # 4. Advisory-only findings should NOT fail `lint-tags --strict` (exit code 0).
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "advisory_only.ass"
            doc_adv = self._doc(
                "Dialogue: 0,0:00:00.00,0:00:02.00,Default,ED,0,0,0,,{\\move(100,100,120,100)}Same",
                "Dialogue: 0,0:00:02.00,0:00:04.00,Default,ED,0,0,0,,{\\move(120,100,900,100)}Same",
            )
            p.write_bytes(doc_adv.serialize())
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "ass_tools.py"), "lint-tags", str(p), "--strict"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            all_issues = [iss for f in data["findings"] for iss in f["issues"]]
            self.assertIn("move_velocity_jump", [iss["issue"] for iss in all_issues])
            self.assertTrue(all(iss.get("advisory") for iss in all_issues))

        # 5. Empty \clip() / \iclip() and inverted \t(t1 > t2) trigger warnings (mined from SobsPlease/Commie).
        doc_clip_t = self._doc(
            "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\\clip()\\t(905,0,1,\\c&HFFEC8D&)}Test",
            "Dialogue: 0,0:00:02.00,0:00:04.00,Default,,0,0,0,,{\\t(190,190,\\c&HFFFFFF&)}ValidSnap",
        )
        rep_ct = ass_tools.lint_document_tags(doc_clip_t)
        codes_ct = [iss["issue"] for f in rep_ct["findings"] for iss in f["issues"]]
        self.assertIn("empty_clip_arg", codes_ct)
        self.assertIn("inverted_t_interval", codes_ct)
        self.assertEqual(rep_ct["events_with_issues_count"], 1)  # \t(190,190,...) equal t1==t2 is valid snap

    def test_round3_redos_and_community_lint_rules(self):
        import time

        # 1. Unclosed \t( with long payload and nested parens must NOT ReDoS (< 0.2s) and flags unclosed_transform_tag.
        unclosed = (
            "{\\bord1\\shad0\\blur4\\3c&HF3C98B&\\frz205\\move(353,28,249,-36)"
            "\\t(0,1650,0.2,\\fscx102\\fscy102\\frx-2094\\fry-1901\\frz-2411\\fad(0,200)\\p1}m 0 0 l 7 8"
        )
        t0 = time.perf_counter()
        res = ass_tools.lint_event_text(unclosed)
        dt = time.perf_counter() - t0
        self.assertLess(dt, 0.2, f"Unclosed \\t( took {dt:.3f}s (possible ReDoS)")
        self.assertIn("unclosed_transform_tag", [i["issue"] for i in res["issues"]])

        # 2. Parenthesized scalar numeric tag (e.g. \fsp(25.7,1) mined from Fusoku Subs) triggers warning.
        res_par = ass_tools.lint_event_text("{\\blur0.8\\fsp(25.7,1)\\fs120}KO")
        self.assertIn("parenthesized_scalar_arg", [i["issue"] for i in res_par["issues"]])

        # 3. Malformed hex color/alpha tags missing H (\3a&85&, \alpha&FF&) or double & (&H85&&) trigger warning.
        res_hex = ass_tools.lint_event_text("{\\3a&85&\\alpha&FF&\\c&H123456&&}Title")
        hex_issues = [i for i in res_hex["issues"] if i["issue"] == "malformed_hex_tag"]
        self.assertEqual(len(hex_issues), 3)

        # Valid hex color/alpha tags must NOT trigger malformed_hex_tag.
        res_ok = ass_tools.lint_event_text("{\\3a&H85&\\alpha&HFF&\\c&H123456&}Title")
        self.assertNotIn("malformed_hex_tag", [i["issue"] for i in res_ok["issues"]])


