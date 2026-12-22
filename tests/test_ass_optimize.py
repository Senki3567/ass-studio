import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / 'scripts'))
import ass_optimize
from ass_tools import Document

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 320
PlayResY: 180
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,24,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _ts(ms):
    cs = ms // 10
    s, cs = divmod(cs, 100)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def _dlg(layer, start_ms, end_ms, text, actor='', style='Default', effect=''):
    return f'Dialogue: {layer},{_ts(start_ms)},{_ts(end_ms)},{style},{actor},0,0,0,{effect},{text}\n'


class AssOptimizeTests(unittest.TestCase):
    def test_merges_jittered_blurred_mask_over_50pct(self):
        lines = [HEADER, 'Comment: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,keep-comment\n']
        jitter = [0.0, 0.14, -0.10, 0.16, -0.12, 0.08, -0.15, 0.12, -0.08, 0.10] * 2
        for i, dx in enumerate(jitter):
            lines.append(_dlg(0, i * 40, (i + 1) * 40, f'{{\\an7\\blur2.0\\pos({100.0 + dx:.2f},60)\\p1}}m 0 0 l 40 0 l 40 20 l 0 20', actor='Mask'))
        doc = Document(''.join(lines).encode('utf-8'))
        new_bytes, report, _ = ass_optimize.optimize_document(doc, max_px_err=0.25)

        self.assertEqual(report['mode'], 'near-lossless')
        self.assertEqual(report['dialogues_before'], 20)
        self.assertGreaterEqual(report['dialogue_reduction_pct'], 50.0)
        self.assertLessEqual(report['max_pos_err_px'], 0.25)
        out_doc = Document(new_bytes)
        comments = [e for e in out_doc.events.values() if e.kind == 'Comment']
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0].data()['Text'], 'keep-comment')

    def test_guard1_exact_non_positional_and_animated_tags(self):
        cases = [
            ('{\\blur2\\pos(100,100)\\t(0,40,\\alpha&HFF&)}A', '{\\blur2\\pos(100,100)\\t(0,40,\\alpha&HFF&)}A', 'animated_tag'),
            ('{\\blur2\\move(100,100,100.1,100)}A', '{\\blur2\\move(100,100,100.1,100)}A', 'animated_tag'),
            ('{\\blur2\\pos(100,100)\\fad(10,10)}A', '{\\blur2\\pos(100,100)\\fad(10,10)}A', 'animated_tag'),
            ('{\\blur2\\pos(100,100)\\1c&H0000FF&}A', '{\\blur2\\pos(100,100)\\1c&H0001FF&}A', 'non_positional_equality'),
            ('{\\blur2\\pos(100,100)\\alpha&H10&}A', '{\\blur2\\pos(100,100)\\alpha&H11&}A', 'non_positional_equality'),
            ('{\\blur2.0\\pos(100,100)}A', '{\\blur2.1\\pos(100,100)}A', 'non_positional_equality'),
        ]
        for t0, t1, expected_reason in cases:
            doc = Document((HEADER + _dlg(0, 0, 40, t0) + _dlg(0, 40, 80, t1)).encode('utf-8'))
            _, rep, _ = ass_optimize.optimize_document(doc, max_px_err=0.25)
            self.assertEqual(rep['dialogues_after'], 2, f'Should not merge {t0} / {t1}')
            self.assertGreater(rep['refused_by_guard'].get(expected_reason, 0), 0, f'{expected_reason}: {rep}')

    def test_guard2_explicit_and_auto_exclusions(self):
        lines = [
            HEADER,
            _dlg(0, 0, 40, '{\\blur2\\pos(100,100)}A', actor='KeepMe'),
            _dlg(0, 40, 80, '{\\blur2\\pos(100,100)}A', actor='KeepMe'),
            _dlg(7, 0, 40, '{\\blur2\\pos(100,100)}B', actor='Mask'),
            _dlg(7, 40, 80, '{\\blur2\\pos(100,100)}B', actor='Mask'),
            _dlg(1, 0, 40, '{\\blur2\\pos(100,100)\\p1}m 0 0 l 10 0 l 10 10', actor='Shape'),
            _dlg(1, 40, 80, '{\\blur2\\pos(100,100)\\p1}m 0 0 l 11 0 l 10 10', actor='Shape'),
            _dlg(2, 0, 40, '{\\blur2\\fnGrain\\pos(100.0,100)}g', actor='Grain'),
            _dlg(2, 40, 80, '{\\blur2\\fnGrain\\pos(100.1,100)}g', actor='Grain'),
        ]
        doc = Document(''.join(lines).encode('utf-8'))
        _, rep, _ = ass_optimize.optimize_document(doc, max_px_err=0.25, keep_fbf_actor='^Keep', keep_fbf_layer=[7, 9])
        self.assertEqual(rep['dialogues_after'], 8)
        self.assertEqual(rep['refused_by_guard']['keep_fbf_actor'], 2)
        self.assertEqual(rep['refused_by_guard']['keep_fbf_layer'], 2)
        self.assertGreater(rep['refused_by_guard']['changing_text_or_shape'], 0)
        self.assertGreater(rep['refused_by_guard']['auto_exclude_grain'], 0)

    def test_guard3_corner_displacement_refuses_frz_and_fscx_drift(self):
        shape = 'm 0 0 l 400 0 l 400 100 l 0 100'
        for t0, t1 in (
            (f'{{\\an5\\blur2\\pos(500,500)\\frz0\\p1}}{shape}', f'{{\\an5\\blur2\\pos(500,500)\\frz1.0\\p1}}{shape}'),
            (f'{{\\an5\\blur2\\pos(500,500)\\fscx100\\p1}}{shape}', f'{{\\an5\\blur2\\pos(500,500)\\fscx102\\p1}}{shape}'),
        ):
            doc = Document((HEADER + _dlg(0, 0, 40, t0) + _dlg(0, 40, 80, t1)).encode('utf-8'))
            _, rep, _ = ass_optimize.optimize_document(doc, max_px_err=0.25)
            self.assertEqual(rep['dialogues_after'], 2)
            self.assertGreater(rep['refused_by_guard'].get('corner_displacement', 0), 0, rep)

    def test_guard4_paired_clip_sync_snaps_grain_to_held_mask(self):
        lines = [
            HEADER,
            # Mask layer 0: jitters (100.0, 200.0), (100.2, 200.0), (100.1, 200.0) -> centroid (100.1, 200.0)
            _dlg(0, 0, 40, '{\\blur2.0\\pos(100.0,200.0)\\p1}m 0 0 l 50 0 l 50 50', actor='Mask'),
            _dlg(0, 40, 80, '{\\blur2.0\\pos(100.2,200.0)\\p1}m 0 0 l 50 0 l 50 50', actor='Mask'),
            _dlg(0, 80, 120, '{\\blur2.0\\pos(100.1,200.0)\\p1}m 0 0 l 50 0 l 50 50', actor='Mask'),
            # Grain layer 1: changing text every frame, clipped in lockstep with mask (+offset -50, -50)
            _dlg(1, 0, 40, '{\\clip(50.0,150.0,100.0,200.0)}G1', actor='Grain'),
            _dlg(1, 40, 80, '{\\clip(50.2,150.0,100.2,200.0)}G2', actor='Grain'),
            _dlg(1, 80, 120, '{\\clip(50.1,150.0,100.1,200.0)}G3', actor='Grain'),
        ]
        doc = Document(''.join(lines).encode('utf-8'))
        new_bytes, rep, _ = ass_optimize.optimize_document(doc, max_px_err=0.25)
        self.assertEqual(rep['dialogues_after'], 4)  # 1 merged mask + 3 grain
        self.assertEqual(rep['paired_clips_synced'], 2)
        out_doc = Document(new_bytes)
        grain_texts = [e.data()['Text'] for e in out_doc.events.values() if e.data()['Name'] == 'Grain']
        for gt in grain_texts:
            self.assertIn('\\clip(50.1,150', gt)

    def test_guard4_paired_vector_clip_and_cli_flags(self):
        lines = [
            HEADER,
            _dlg(0, 0, 40, '{\\blur2.0\\pos(100,200)\\p1}m 0 0 l 20 0 l 20 20', actor='Mask'),
            _dlg(0, 40, 80, '{\\blur2.0\\pos(100.2,200)\\p1}m 0 0 l 20 0 l 20 20', actor='Mask'),
            # Scaled vector clip (scale=3 -> 4x) in lockstep with mask
            _dlg(1, 0, 40, '{\\clip(3,m 400 800 l 480 800 l 480 880)}G1', actor='Grain'),
            _dlg(1, 40, 80, '{\\clip(3,m 400.8 800 l 480.8 800 l 480.8 880)}G2', actor='Grain'),
            _dlg(9, 0, 40, '{\\blur2.0\\pos(10,10)}L9', actor='Other'),
            _dlg(9, 40, 80, '{\\blur2.0\\pos(10,10)}L9', actor='Other'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'in.ass'
            dst = root / 'out.ass'
            src.write_text(''.join(lines), encoding='utf-8')
            proc = subprocess.run(
                [
                    sys.executable, str(SKILL_ROOT / 'scripts' / 'ass_optimize.py'),
                    '--input', str(src), '--output', str(dst),
                    '--keep-fbf-actor', '^Grain$', '--keep-fbf-layer', '9',
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep['paired_clips_synced'], 2)
            self.assertEqual(rep['dialogues_after'], 5)  # 1 merged mask + 2 grain + 2 L9
            out_doc = Document.read(dst)
            for e in out_doc.events.values():
                if e.data()['Name'] == 'Grain':
                    self.assertIn('\\clip(3,m 400.4 800 l 480.4 800 l 480.4 880)', e.data()['Text'])

    def test_guard5_sharpness_and_smooth_pan_judder(self):
        # Sharp \blur0 smooth pan (0.15px/frame over 6 frames) -> refused
        pan_sharp = [HEADER] + [_dlg(0, i * 40, (i + 1) * 40, f'{{\\blur0\\pos({100 + 0.15 * i:.2f},60)}}S') for i in range(6)]
        _, rep_ps, _ = ass_optimize.optimize_document(Document(''.join(pan_sharp).encode('utf-8')), max_px_err=0.25)
        self.assertEqual(rep_ps['dialogues_after'], 6)

        # Blurred \blur2 smooth pan -> refused by smooth_pan_judder
        pan_blur = [HEADER] + [_dlg(0, i * 40, (i + 1) * 40, f'{{\\blur2.0\\pos({100 + 0.15 * i:.2f},60)}}S') for i in range(6)]
        _, rep_pb, _ = ass_optimize.optimize_document(Document(''.join(pan_blur).encode('utf-8')), max_px_err=0.25)
        self.assertEqual(rep_pb['dialogues_after'], 6)
        self.assertGreater(rep_pb['refused_by_guard'].get('smooth_pan_judder', 0), 0)

        # Sharp \blur0 jitter -> refused when max_px_err > 0.10
        jit_sharp = [HEADER] + [_dlg(0, i * 40, (i + 1) * 40, f'{{\\blur0\\pos({100 + (0.15 if i % 2 else 0):.2f},60)}}S') for i in range(4)]
        _, rep_js, _ = ass_optimize.optimize_document(Document(''.join(jit_sharp).encode('utf-8')), max_px_err=0.25)
        self.assertEqual(rep_js['dialogues_after'], 4)
        self.assertGreater(rep_js['refused_by_guard'].get('sharpness_blur', 0), 0)

        # Sharp \blur0 tiny jitter with max_px_err=0.08 (<= 0.10) -> allowed
        jit_tiny = [HEADER] + [_dlg(0, i * 40, (i + 1) * 40, f'{{\\blur0\\pos({100 + (0.05 if i % 2 else 0):.2f},60)}}S') for i in range(4)]
        _, rep_jt, _ = ass_optimize.optimize_document(Document(''.join(jit_tiny).encode('utf-8')), max_px_err=0.08)
        self.assertEqual(rep_jt['dialogues_after'], 1)

        # Sharp \blur0 static (0px diff) -> allowed even with max_px_err=0.25
        static_sharp = [HEADER] + [_dlg(0, i * 40, (i + 1) * 40, '{\\blur0\\pos(100,60)}S') for i in range(4)]
        _, rep_st, _ = ass_optimize.optimize_document(Document(''.join(static_sharp).encode('utf-8')), max_px_err=0.25)
        self.assertEqual(rep_st['dialogues_after'], 1)

    @unittest.skipUnless(
        importlib.util.find_spec('numpy') is not None and importlib.util.find_spec('PIL') is not None,
        'requires optional numpy and Pillow for --verify-rgba',
    )
    def test_cli_verify_rgba_pass_and_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'in.ass'
            dst = root / 'out.ass'
            dst_fail = root / 'out_fail.ass'
            jitter = [0.0, 0.16, -0.14, 0.18, -0.12, 0.10, -0.16, 0.14]
            lines = [HEADER] + [
                _dlg(0, i * 40, (i + 1) * 40, f'{{\\an7\\blur3.0\\pos({100 + dx:.2f},50)\\p1}}m 0 0 l 120 0 l 120 80 l 0 80')
                for i, dx in enumerate(jitter)
            ]
            src.write_text(''.join(lines), encoding='utf-8')

            proc = subprocess.run(
                [
                    sys.executable, str(SKILL_ROOT / 'scripts' / 'ass_optimize.py'),
                    '--input', str(src), '--output', str(dst),
                    '--max-px-err', '0.25',
                    '--verify-rgba', '--ref-res', '320x180', '--max-mae', '1.0',
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep['mode'], 'near-lossless')
            self.assertTrue(rep['verification']['passed'])
            self.assertGreater(rep['verification']['sample_count'], 0)
            self.assertLessEqual(rep['verification']['max_mae_255'], 1.0)
            self.assertLess(rep['dialogues_after'], rep['dialogues_before'])

            # Ultra-tight threshold should fail verification with exit code 3.
            proc_fail = subprocess.run(
                [
                    sys.executable, str(SKILL_ROOT / 'scripts' / 'ass_optimize.py'),
                    '--input', str(src), '--output', str(dst_fail),
                    '--max-px-err', '0.25',
                    '--verify-rgba', '--ref-res', '320x180', '--max-mae', '0.000001',
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_fail.returncode, 3, proc_fail.stderr + proc_fail.stdout)
            rep_fail = json.loads(proc_fail.stdout)
            self.assertFalse(rep_fail['verification']['passed'])

            # Refuse overwriting input or existing output without --force.
            proc_ow = subprocess.run(
                [sys.executable, str(SKILL_ROOT / 'scripts' / 'ass_optimize.py'), '--input', str(src), '--output', str(src)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_ow.returncode, 2)
            proc_ex = subprocess.run(
                [sys.executable, str(SKILL_ROOT / 'scripts' / 'ass_optimize.py'), '--input', str(src), '--output', str(dst)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_ex.returncode, 2)

    def test_minify_lossless_and_advisories(self):
        long_draw = 'm 0 0 l 100 0 l 100 100 l 0 100 l 50 50 l 0 0'
        lines = [
            HEADER,
            _dlg(0, 0, 1000, '{\\an7}{\\bord0\\shad0\\1c&H00112233&\\clip(m 10 20 l 110 20 l 110 80 l 10 80)}Hello'),
            _dlg(0, 1000, 2000, '{\\k20}{\\k30}Karaoke'),
            _dlg(0, 2000, 3000, '{\\be2\\shad1.5}Warn'),
        ] + [
            _dlg(0, 3000 + i * 40, 3000 + (i + 1) * 40, f'{{\\an7\\p1}}   {long_draw}   ')
            for i in range(6)
        ]
        doc = Document(''.join(lines).encode('utf-8'))
        new_doc, rep = ass_optimize.minify_document(doc)
        self.assertEqual(rep['blocks_merged'], 1)  # Karaoke blocks not merged
        self.assertEqual(rep['hex_shortened'], 1)
        self.assertEqual(rep['style_tags_stripped'], 2)  # \bord0 and \shad0 match Default
        self.assertEqual(rep['rect_clips_downgraded'], 1)
        self.assertEqual(rep['drawings_cleaned'], 6)
        self.assertIn('\\clip(10,20,110,80)', new_doc.raw.decode('utf-8'))
        self.assertIn('{\\k20}{\\k30}Karaoke', new_doc.raw.decode('utf-8'))
        self.assertEqual(len(rep['advisories']['be_tag_lines']), 1)
        self.assertEqual(len(rep['advisories']['fractional_shadow_lines']), 1)
        self.assertEqual(len(rep['advisories']['ass2ttf_candidates']), 1)

    def test_minify_preserves_zero_discontinuity_fansub_tricks(self):
        lines = [
            HEADER,
            _dlg(0, 0, 1000, '{\\ko0\\shad0.0001\\4c&H0000FF&}ShadowTrick1'),
            _dlg(0, 1000, 2000, '{\\1a&HFF&\\shad0.0000001\\4c&H00FF00&}ShadowTrickTiny'),
            _dlg(0, 2000, 3000, '{\\bord0.0000001\\blur3}TinyBordBlur'),
        ]
        doc = Document(''.join(lines).encode('utf-8'))
        new_doc, rep = ass_optimize.minify_document(doc)
        out = new_doc.raw.decode('utf-8')
        self.assertEqual(rep['style_tags_stripped'], 0)
        self.assertIn('\\ko0\\shad0.0001', out)
        self.assertIn('\\shad0.0000001', out)
        self.assertIn('\\bord0.0000001', out)

    def test_factor_styles_lossless(self):
        lines = [HEADER] + [
            _dlg(0, i * 40, (i + 1) * 40, f'{{\\fnDejaVu Sans\\fs42\\bord0\\shad0\\an7\\pos({100 + i},50)}}S')
            for i in range(15)
        ]
        doc = Document(''.join(lines).encode('utf-8'))
        new_doc, rep = ass_optimize.factor_styles(doc)
        self.assertEqual(rep['styles_created'], 1)
        self.assertEqual(rep['events_updated'], 15)
        self.assertGreater(rep['bytes_saved'], 0)
        self.assertIn('Default_opt1', new_doc.styles)
        self.assertEqual(new_doc.styles['Default_opt1']['Fontname'], 'DejaVu Sans')
        self.assertEqual(new_doc.styles['Default_opt1']['Fontsize'], '42')

    def test_split_islands_libass_pixel_exact_and_preserves_holes(self):
        # Disjoint sparse islands with blur -> must split & match 0 pixel diff in libass.
        sparse_line = _dlg(
            0, 0, 2000,
            '{\\an7\\pos(100,50)\\blur2\\p1}m 10 20 l 50 20 l 50 60 l 10 60 m 300 200 l 340 200 l 340 240 l 300 240'
        )
        # Nested hole contour -> bboxes overlap -> must NOT split.
        hole_line = _dlg(
            0, 2000, 4000,
            '{\\an7\\pos(100,50)\\blur2\\p1}m 0 0 l 200 0 l 200 200 l 0 200 m 50 50 l 50 150 l 150 150 l 150 50'
        )
        doc = Document((HEADER + sparse_line + hole_line).encode('utf-8'))
        new_doc, rep = ass_optimize.split_drawing_islands(doc)
        self.assertEqual(rep['events_split'], 1)
        self.assertEqual(rep['islands_created'], 2)
        self.assertGreater(rep['bbox_area_reduction_pct'], 80.0)

        # Verify bit-exact libass output at t=1000ms and massive bitmap_area drop.
        from libass_render import Renderer
        r1 = Renderer((640, 360), (640, 360), [])
        r2 = Renderer((640, 360), (640, 360), [])
        try:
            r1.load(doc.raw); r2.load(new_doc.raw)
            h1, m1 = r1.render(1000)
            h2, m2 = r2.render(1000)
            self.assertLess(m2['bitmap_area_pixels'], m1['bitmap_area_pixels'] // 5)
            def _dump(head):
                buf = bytearray(640 * 360)
                c = head
                while c:
                    z = c.contents
                    for y in range(z.h):
                        yy = z.y + y
                        if 0 <= yy < 360:
                            for x in range(z.w):
                                xx = z.x + x
                                if 0 <= xx < 640:
                                    v = z.bitmap[y * z.stride + x]
                                    if v and v > buf[yy * 640 + xx]:
                                        buf[yy * 640 + xx] = v
                    c = z.next
                return buf
            self.assertEqual(_dump(h1), _dump(h2))
        finally:
            r1.close(); r2.close()

    def test_fit_move_rdp_and_blending_order_guard(self):
        # Smooth 10-frame linear pan -> compresses to 1 \move segment.
        pan_lines = [HEADER] + [
            _dlg(0, i * 40, (i + 1) * 40, f'{{\\an7\\pos({100.0 + i * 2.5:.2f},{50.0 + i * 1.0:.2f})}}Pan')
            for i in range(10)
        ]
        doc = Document(''.join(pan_lines).encode('utf-8'))
        new_doc, rep, _ = ass_optimize.fit_move_trajectories(doc, max_px_err=0.15)
        self.assertEqual(rep['segments_created'], 1)
        self.assertEqual(rep['lines_removed'], 9)
        self.assertLessEqual(rep['max_fit_err_px'], 0.05)
        self.assertIn('\\move(100,50,122.5,59,20,380)', new_doc.raw.decode('utf-8'))

        # Intervening overlapping event on same layer must block merging across it.
        blocked_lines = [
            HEADER,
            _dlg(0, 0, 40, '{\\an7\\pos(100,50)}A'),
            _dlg(0, 40, 80, '{\\an7\\pos(102,50)}A'),
            _dlg(0, 0, 200, '{\\an7\\pos(100,50)}Blocker'),
            _dlg(0, 80, 120, '{\\an7\\pos(104,50)}A'),
            _dlg(0, 120, 160, '{\\an7\\pos(106,50)}A'),
        ]
        _, rep_b, _ = ass_optimize.fit_move_trajectories(Document(''.join(blocked_lines).encode('utf-8')), max_px_err=0.15)
        self.assertEqual(rep_b['segments_created'], 0)

    def test_libass_render_hotspot_and_overdraw(self):
        with tempfile.TemporaryDirectory() as tmp:
            ass_p = Path(tmp) / 'hot.ass'
            lines = [
                HEADER,
                _dlg(1, 0, 2000, '{\\an7\\pos(10,10)\\p1}m 0 0 l 20 0 l 20 20 l 0 20'),
                _dlg(2, 0, 2000, '{\\an7\\pos(10,10)\\blur4\\p1}m 0 0 l 400 0 l 400 200 l 0 200'),
            ]
            ass_p.write_text(''.join(lines), encoding='utf-8')
            proc = subprocess.run(
                [
                    sys.executable, str(SKILL_ROOT / 'scripts' / 'libass_render.py'),
                    str(ass_p), '--size', '640x360', '--times-ms', '1000',
                    '--summary-stats', '--hotspot-by', 'layer', '--compact',
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            rep = json.loads(proc.stdout)
            self.assertGreater(rep['summary_stats']['peak_overdraw_ratio'], 0.0)
            self.assertGreater(rep['summary_stats']['peak_single_bitmap_area_pixels'], 80000)
            self.assertEqual(rep['hotspots'][0]['group'], '2')
            self.assertEqual(rep['hotspots'][1]['group'], '1')

    def test_cli_positional_input_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'pos_in.ass'
            dst = root / 'pos_out.ass'
            src.write_text(HEADER + _dlg(0, 0, 1000, '{\\an7}{\\bord0}Hi'), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SKILL_ROOT / 'scripts' / 'ass_optimize.py'), str(src), '--minify', '--output', str(dst)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertTrue(dst.exists())


if __name__ == '__main__':
    unittest.main()
