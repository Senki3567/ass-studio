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


if __name__ == '__main__':
    unittest.main()
