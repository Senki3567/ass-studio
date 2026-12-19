"""Tests for P1.3 extensions in scripts/visual_evidence.py."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
CLI = [sys.executable, str(SCRIPTS / 'visual_evidence.py')]
sys.path.insert(0, str(SCRIPTS))
import visual_evidence as visual


def _run(*args):
    return subprocess.run(CLI + list(args), capture_output=True, text=True)


def _write_ass(path, events, playres=(320, 180), sbs='yes'):
    pw, ph = playres
    lines = [
        '[Script Info]',
        'ScriptType: v4.00+',
        f'PlayResX: {pw}',
        f'PlayResY: {ph}',
        f'ScaledBorderAndShadow: {sbs}',
        '',
        '[V4+ Styles]',
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding',
        'Style: Default,Arial,24,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1',
        '',
        '[Events]',
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text',
    ] + list(events)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def _make_test_video(path, size=(160, 90), duration=0.5, fps=24, matrix='bt709'):
    path.parent.mkdir(parents=True, exist_ok=True)
    if matrix == 'bt601':
        cs, cp, ct = 'smpte170m', 'smpte170m', 'smpte170m'
    elif matrix == 'bt709':
        cs, cp, ct = 'bt709', 'bt709', 'bt709'
    else:
        cs = cp = ct = None
    cmd = [
        'ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error',
        '-f', 'lavfi', '-i', f'color=c=#305080:s={size[0]}x{size[1]}:r={fps}:d={duration}',
        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '18', '-preset', 'ultrafast',
    ]
    if cs:
        cmd += ['-colorspace', cs, '-color_primaries', cp, '-color_trc', ct, '-color_range', 'tv']
    cmd += ['-y', str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)


class VisualEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ass_ve_test_')
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_compare_roi_xywh_and_legacy_ltrb(self):
        a = np.zeros((100, 120, 4), dtype=np.uint8)
        a[:, :, 3] = 255
        b = a.copy()
        # Paint a 20x10 patch at x=30..50, y=40..50
        b[40:50, 30:50, 0] = 100
        pa, pb = self.root / 'a.png', self.root / 'b.png'
        Image.fromarray(a).save(pa)
        Image.fromarray(b).save(pb)

        # New xywh CLI form
        proc = _run('compare', str(pa), str(pb), '--roi', '30,40,20,10', '--output', str(self.root / 'xywh'))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep['native_crop_box'], [30, 40, 50, 50])
        self.assertEqual(rep['changed_pixels'], 200)
        self.assertNotIn('hf_grain', rep)
        self.assertNotIn('native_crop', rep)

        # Legacy 4-int LTRB CLI form (before positionals too)
        proc2 = _run('compare', '--roi', '30', '40', '50', '50', str(pa), str(pb), '--output', str(self.root / 'ltrb'))
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        rep2 = json.loads(proc2.stdout)
        self.assertEqual(rep2['native_crop_box'], [30, 40, 50, 50])
        self.assertEqual(rep2['changed_pixels'], 200)

        # Outside patch -> 0 changed pixels
        proc3 = _run('compare', str(pa), str(pb), '--roi', '0,0,20,20', '--output', str(self.root / 'zero'))
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        self.assertEqual(json.loads(proc3.stdout)['changed_pixels'], 0)

        # Invalid zero-width ROI
        bad = _run('compare', str(pa), str(pb), '--roi', '10,10,0,10', '--output', str(self.root / 'bad'))
        self.assertEqual(bad.returncode, 2)

    def test_compare_hf_grain_synthetic_noise_parity(self):
        rng = np.random.default_rng(42)
        base = np.full((160, 160, 3), 128.0, dtype=np.float32)
        # Add known white noise (sigma=12) everywhere in `before`
        noise_bg = rng.normal(0.0, 12.0, size=base.shape).astype(np.float32)
        img_before = np.clip(base + noise_bg, 0, 255).astype(np.uint8)
        # In `after`, keep background noise but flatten ROI [50:110, 50:110] to smooth constant
        img_after = img_before.copy()
        img_after[50:110, 50:110] = 128
        pa, pb = self.root / 'noisy.png', self.root / 'flat_roi.png'
        Image.fromarray(img_before).save(pa)
        Image.fromarray(img_after).save(pb)

        rep = visual.compare_images(pa, pb, self.root / 'out', roi='50,50,60,60', hf_grain=True)
        hf = rep['hf_grain']
        self.assertAlmostEqual(hf['sigma'], 1.5)
        self.assertGreater(hf['bg_ring_pixels'], 0)
        # Before: ROI and background ring share same noise distribution -> ratio ~ 1.0
        self.assertGreater(hf['before']['roi_std'], 5.0)
        self.assertGreater(hf['before']['bg_ring_std'], 5.0)
        self.assertAlmostEqual(hf['before']['roi_to_bg_ratio'], 1.0, delta=0.25)
        # After: flattened ROI has much lower HF std than background ring
        self.assertLess(hf['after']['roi_std'], 0.35 * hf['before']['roi_std'])
        self.assertLess(hf['after_to_before_ratio'], 0.35)
        self.assertLess(hf['delta_roi_std'], 0.0)

        # Full-frame ROI -> empty background ring handled cleanly without NaN/crash
        rep_full = visual.compare_images(pa, pb, self.root / 'full', hf_grain=True)
        self.assertEqual(rep_full['hf_grain']['bg_ring_pixels'], 0)
        self.assertIsNone(rep_full['hf_grain']['before']['bg_ring_std'])
        self.assertIn('warning', rep_full['hf_grain'])

    def test_compare_native_crop_panel_and_preflight(self):
        a = np.full((600, 960, 3), 40, dtype=np.uint8)
        b = a.copy()
        b[100:160, 200:280] = (200, 50, 50)
        pa, pb = self.root / 'big_a.png', self.root / 'big_b.png'
        Image.fromarray(a).save(pa)
        Image.fromarray(b).save(pb)

        crop_png = self.root / 'nested' / 'native_panel.png'
        proc = _run('compare', str(pa), str(pb), '--roi', '200,100,80,60',
                    '--native-crop', str(crop_png), '--output', str(self.root / 'cmp'))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertTrue(crop_png.is_file())
        self.assertEqual(rep['native_crop']['native_crop_size'], [80, 60])
        self.assertEqual(rep['native_crop']['overview_size'], [480, 300])
        with Image.open(crop_png) as panel:
            self.assertEqual(list(panel.size), rep['native_crop']['panel_size'])
            # Native 1:1 crop row must contain exact 80x60 tile (unscaled)
            self.assertGreaterEqual(panel.width, 480 * 2)
            self.assertGreaterEqual(panel.height, 300 + 60)

        # Preflight refuses overwriting existing native_crop without --force
        proc_dup = _run('compare', str(pa), str(pb), '--roi', '200,100,80,60',
                        '--native-crop', str(crop_png), '--output', str(self.root / 'cmp2'))
        self.assertEqual(proc_dup.returncode, 2)

    def test_seam_check_detects_clean_and_broken_boundaries(self):
        ass = self.root / 'seam.ass'
        _write_ass(ass, [
            # Seamless handoff at 1000ms (identical rectangle)
            r'Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\an7\pos(100,60)\p1}m 0 0 l 80 0 80 40 0 40{\p0}',
            r'Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\an7\pos(100,60)\p1}m 0 0 l 80 0 80 40 0 40{\p0}',
            # 1-frame jump at 2000ms (shifts 40px right)
            r'Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,{\an7\pos(140,60)\p1}m 0 0 l 80 0 80 40 0 40{\p0}',
            # Gap before 3500ms (disappears at 3480ms, gone at 3515ms -> Wait: vanishes at 3000ms)
        ])
        report_json = self.root / 'seam_report.json'
        proc = _run('seam-check', str(ass), '--boundaries-ms', '1000,2000',
                    '--window-ms', '15', '--size', '320x180', '--roi', '90,50,150,60',
                    '--max-mae', '0.5', '--report', str(report_json))
        # Boundary 2000 fails -> exit code 3, JSON still written
        self.assertEqual(proc.returncode, 3, proc.stderr)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep['schema'], 'ass-studio.seam-check.v1')
        self.assertFalse(rep['passed'])
        self.assertEqual(rep['failed_boundaries_ms'], [2000])
        self.assertTrue(rep['boundaries'][0]['passed'])
        self.assertAlmostEqual(rep['boundaries'][0]['roi_mae'], 0.0)
        self.assertFalse(rep['boundaries'][1]['passed'])
        self.assertGreater(rep['boundaries'][1]['roi_mae'], rep['boundaries'][1]['full_frame_mae'])
        self.assertTrue(report_json.is_file())

        # Space-separated list with only clean boundary -> exit code 0
        proc_ok = _run('seam-check', str(ass), '--boundaries-ms', '1000', '500',
                       '--window-ms', '10', '--size', '320x180')
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertTrue(json.loads(proc_ok.stdout)['passed'])

        # Boundary smaller than window_ms clamps t_before to 0
        rep_clamp = visual.seam_check(ass, [5], window_ms=20, size=(320, 180))
        self.assertEqual(rep_clamp['boundaries'][0]['t_before_ms'], 0)
        self.assertTrue(rep_clamp['boundaries'][0]['clamped_before'])

    def test_blur_calib_monotonicity_scaling_overlap_and_inversion(self):
        rep = visual.blur_calib(
            [2, 4, 8, 16], playres=(640, 360), size=(640, 360),
            scaled_border='yes', bar_width=160, target_sigma=10.0,
        )
        self.assertEqual(rep['schema'], 'ass-studio.blur-calib.v1')
        widths = [s['w10_90_px'] for s in rep['samples']]
        sigmas = [s['sigma_px'] for s in rep['samples']]
        # Strictly monotonically increasing
        for a, b in zip(widths, widths[1:]):
            self.assertGreater(b, a)
        # Empirically W_10->90 / blur is around 2.1-2.2 and sigma / blur around 0.83-0.86
        self.assertGreater(rep['median_w10_90_per_blur'], 1.9)
        self.assertLess(rep['median_w10_90_per_blur'], 2.4)
        self.assertAlmostEqual(rep['samples'][2]['sigma_px'], rep['samples'][2]['w10_90_px'] / 2.5631, places=4)
        # No tail overlap on 160px bar at blur<=16
        self.assertFalse(any(s['tail_overlap_warning'] for s in rep['samples']))
        # Inversion: sigma=10.0 lies between blur=8 (~6.8) and blur=16 (~13.5)
        inv = rep['target_sigma_inversion']
        self.assertFalse(inv['extrapolated'])
        self.assertGreater(inv['recommended_blur'], 8.0)
        self.assertLess(inv['recommended_blur'], 16.0)

        # Verify inversion round-trip matches target sigma within 0.35 px
        check = visual.blur_calib([inv['recommended_blur']], playres=(640, 360), size=(640, 360), bar_width=160)
        self.assertAlmostEqual(check['samples'][0]['sigma_px'], 10.0, delta=0.35)

        # Resolution scaling: playres 640x360 -> size 320x180 (storage=playres) halves blur width
        rep_half = visual.blur_calib([16], playres=(640, 360), size=(320, 180), scaled_border='yes', bar_width=160)
        ratio = rep_half['samples'][0]['w10_90_px'] / rep['samples'][-1]['w10_90_px']
        self.assertAlmostEqual(ratio, 0.5, delta=0.05)

        # ScaledBorderAndShadow='no' vs storage_size=size (native render storage) preserves 1:1 blur in libass
        rep_no = visual.blur_calib([16], playres=(640, 360), size=(320, 180),
                                   scaled_border='no', storage_size=(320, 180), bar_width=160)
        self.assertEqual(rep_no['scaled_border_and_shadow'], 'no')
        self.assertAlmostEqual(rep_no['samples'][0]['w10_90_px'] / rep['samples'][-1]['w10_90_px'], 1.0, delta=0.08)

        # Thin-stroke opposing-tail overlap triggers warning (peak < 95%)
        rep_thin = visual.blur_calib([25], playres=(640, 360), size=(640, 360), bar_width=32)
        self.assertTrue(rep_thin['samples'][0]['tail_overlap_warning'])
        self.assertLess(rep_thin['samples'][0]['peak_fraction'], 0.95)
        self.assertTrue(any('tail overlap' in w for w in rep_thin['warnings']))

        # Extrapolation when target_sigma exceeds measured range
        rep_ext = visual.blur_calib([4, 8], playres=(640, 360), size=(640, 360), bar_width=160, target_sigma=20.0)
        self.assertTrue(rep_ext['target_sigma_inversion']['extrapolated'])
        self.assertGreater(rep_ext['target_sigma_inversion']['recommended_blur'], 20.0)

        # CLI with --report
        out_json = self.root / 'blur.json'
        proc = _run('blur-calib', '--blurs', '4,8', '--playres', '320x180', '--size', '320x180',
                    '--bar-width', '80', '--report', str(out_json))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out_json.is_file())

    def test_preview_burn_special_chars_color_tags_and_audit(self):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            self.skipTest('ffmpeg/ffprobe unavailable')
        tricky = self.root / '[SubGroup] Ep 01 (1080p) & special'
        tricky.mkdir()
        video = tricky / '[raw] test & video.mp4'
        ass = tricky / '[sub] test & line.ass'
        out = tricky / '[out] burned & preview.mp4'
        crop_out = tricky / '[audit] strip & view.png'
        _make_test_video(video, size=(160, 90), duration=0.4, fps=24, matrix='bt709')
        _write_ass(ass, [
            r'Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\an7\pos(40,20)\1c&H0000FF&\p1}m 0 0 l 80 0 80 50 0 50{\p0}',
        ], playres=(160, 90))

        before_tmp = set(Path(tempfile.gettempdir()).glob('ass_preview_*'))
        proc = _run('preview-burn', str(ass), '--video', str(video), '--out', str(out),
                    '--audit-frames', '0,3', '--crop-out', str(crop_out), '--matrix', 'auto')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        after_tmp = set(Path(tempfile.gettempdir()).glob('ass_preview_*'))
        # No leaked temp symlink directories
        self.assertEqual(before_tmp, after_tmp)

        rep = json.loads(proc.stdout)
        self.assertEqual(rep['schema'], 'ass-studio.preview-burn.v1')
        self.assertEqual(rep['applied_in_matrix'], 'bt709')
        self.assertEqual(rep['applied_out_matrix'], 'bt709')
        self.assertEqual(rep['warnings'], [])
        self.assertTrue(out.is_file())
        self.assertTrue(crop_out.is_file())
        self.assertEqual(len(rep['audit_frames']), 2)
        # Red rectangle was burned onto blue background -> non-zero diff
        self.assertGreater(rep['audit_frames'][0]['mae_rgb_255'], 5.0)

        # Verify output color tags via ffprobe
        import video_frames
        meta = video_frames.probe(out)
        v0 = [s for s in meta['streams'] if s.get('codec_type') == 'video'][0]
        self.assertEqual(v0.get('color_space'), 'bt709')
        self.assertEqual(v0.get('color_primaries'), 'bt709')
        self.assertEqual(v0.get('color_transfer'), 'bt709')
        self.assertEqual(v0.get('color_range'), 'tv')

        # BT.601 source with forced --matrix bt709 emits mismatch warning
        vid601 = self.root / 'src601.mp4'
        out601 = self.root / 'out601.mp4'
        _make_test_video(vid601, size=(128, 72), duration=0.2, fps=24, matrix='bt601')
        rep601 = visual.preview_burn(ass, vid601, out601, matrix='bt709')
        self.assertEqual(rep601['detected_color']['normalized_matrix'], 'bt601')
        self.assertTrue(any('mismatch' in w.lower() for w in rep601['warnings']))

        # BT.601 source with --matrix auto selects bt601 input and warns
        out601_auto = self.root / 'out601_auto.mp4'
        rep601_auto = visual.preview_burn(ass, vid601, out601_auto, matrix='auto')
        self.assertEqual(rep601_auto['applied_in_matrix'], 'bt601')
        self.assertTrue(any('bt.601' in w.lower() for w in rep601_auto['warnings']))

        # Preflight blocks overwriting without --force
        with self.assertRaises(ValueError):
            visual.preview_burn(ass, video, out, force=False)

        # Uses setparams (FFmpeg 7.1+ safe) and logs ffmpeg_version & range
        self.assertIn('setparams=', rep601['filter_vf'])
        self.assertEqual(rep601['applied_in_range'], 'tv')
        self.assertIn('ffmpeg_version', rep601)

    def test_make_sheet_tolerates_1ms_pts_rounding_on_23976fps(self):
        raw_a = self.root / 'raw_32.png'
        raw_b = self.root / 'raw_38.png'
        ov_a = self.root / 'render_1335.png'
        ov_b = self.root / 'render_1585.png'
        ov_exact = self.root / 'render_1334.png'
        Image.new('RGB', (160, 90), (20, 20, 20)).save(raw_a)
        Image.new('RGB', (160, 90), (30, 30, 30)).save(raw_b)
        Image.new('RGBA', (160, 90), (255, 0, 0, 128)).save(ov_a)
        Image.new('RGBA', (160, 90), (0, 255, 0, 128)).save(ov_b)
        Image.new('RGBA', (160, 90), (0, 0, 255, 128)).save(ov_exact)

        manifest = self.root / 'frames.json'
        manifest.write_text(json.dumps({
            'frames': [
                {'frame_index_0based': 32, 'pts_time_text': '1.334667', 'pts_ms_rounded': 1335, 'file': 'raw_32.png'},
                {'frame_index_0based': 38, 'pts_time_text': '1.584917', 'pts_ms_rounded': 1585, 'file': 'raw_38.png'},
            ]
        }), encoding='utf-8')

        # Render report uses rounded ms (1335, 1585) while frame_time() floors to 1334, 1584
        render_1ms = self.root / 'render_1ms.json'
        render_1ms.write_text(json.dumps({
            'samples': [
                {'time_ms': 1335, 'png': 'render_1335.png'},
                {'time_ms': 1585, 'png': 'render_1585.png'},
            ]
        }), encoding='utf-8')
        rep = visual.make_sheet(manifest, self.root / 'sheet_1ms', render_report=render_1ms)
        self.assertTrue(Path(rep['sheet']).is_file())
        comp_panels = [p for p in rep['panels'] if p['panel'] == 'candidate composite']
        self.assertEqual([p['ass_render_time_matched_ms'] for p in comp_panels], [1335, 1585])
        self.assertEqual([p['ass_render_time_delta_ms'] for p in comp_panels], [1, 1])

        # Exact match is preferred when both 1334 and 1335 exist
        render_exact = self.root / 'render_exact.json'
        render_exact.write_text(json.dumps({
            'samples': [
                {'time_ms': 1334, 'png': 'render_1334.png'},
                {'time_ms': 1335, 'png': 'render_1335.png'},
                {'time_ms': 1585, 'png': 'render_1585.png'},
            ]
        }), encoding='utf-8')
        rep_ex = visual.make_sheet(manifest, self.root / 'sheet_exact', render_report=render_exact)
        p0 = [p for p in rep_ex['panels'] if p['frame_index_0based'] == 32 and p['panel'] == 'candidate composite'][0]
        self.assertEqual(p0['ass_render_time_matched_ms'], 1334)
        self.assertNotIn('ass_render_time_delta_ms', p0)

        # >= 2ms mismatch still fails fast
        render_2ms = self.root / 'render_2ms.json'
        render_2ms.write_text(json.dumps({
            'samples': [
                {'time_ms': 1336, 'png': 'render_1335.png'},
                {'time_ms': 1585, 'png': 'render_1585.png'},
            ]
        }), encoding='utf-8')
        with self.assertRaises(ValueError):
            visual.make_sheet(manifest, self.root / 'sheet_2ms', render_report=render_2ms)


if __name__ == '__main__':
    unittest.main()
