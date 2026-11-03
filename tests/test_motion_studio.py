import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / 'scripts'))
import motion_studio


class MotionStudioTests(unittest.TestCase):
    def test_probe_detects_2s_cadence_and_rectifies_surface_motion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frames_meta = []
            track_frames = []
            for idx in range(6):
                step_2s = idx // 2
                dx_surf = 10 * idx
                dy_surf = 5 * idx
                local_shift = 4 * step_2s

                im = Image.new('RGB', (160, 120), (20, 20, 20))
                draw = ImageDraw.Draw(im)
                x0 = 40 + dx_surf + local_shift
                y0 = 30 + dy_surf
                draw.rectangle([x0, y0, x0 + 20, y0 + 16], fill=(240, 220, 180))
                fname = f'f_{idx:03d}.png'
                im.save(root / fname)

                pts = idx * 41.708
                frames_meta.append({
                    'frame_index_0based': idx,
                    'pts_time_text': f'{pts / 1000.0:.6f}',
                    'file': fname
                })
                track_frames.append({
                    'frame_index_0based': idx,
                    'pts_ms': pts,
                    'matrix_reference_to_current': [
                        [1.0, 0.0, float(dx_surf)],
                        [0.0, 1.0, float(dy_surf)],
                        [0.0, 0.0, 1.0]
                    ]
                })

            manifest_path = root / 'frames.json'
            manifest_path.write_text(json.dumps({'frames': frames_meta}), encoding='utf-8')
            track_path = root / 'track.json'
            track_path.write_text(json.dumps({'segments': [{'frames': track_frames}]}), encoding='utf-8')

            report = motion_studio.probe_frames(
                manifest_path, roi=[20, 15, 100, 75], track_path=track_path
            )
            self.assertEqual(report['estimated_cadence'], '2s')
            c0 = report['frames'][0]['centroid_native']
            c1 = report['frames'][1]['centroid_native']
            c2 = report['frames'][2]['centroid_native']
            self.assertAlmostEqual(c0[0], c1[0], places=2)
            self.assertAlmostEqual(c0[1], c1[1], places=2)
            self.assertGreater(c2[0], c1[0] + 3.0)

    def test_fit_curve_identifies_power_and_spring_overshoot(self):
        times = [0, 100, 200, 300, 400, 500]
        values_pow = [100.0 + 50.0 * ((t / 500.0) ** 0.45) for t in times]
        res_pow = motion_studio.fit_curve_series(times, values_pow)
        self.assertEqual(res_pow['selected_model'], 'power')
        self.assertAlmostEqual(res_pow['selected_easing']['gamma'], 0.45, delta=0.06)
        self.assertEqual(len(res_pow['ass_transform_segments']), 1)

        u_vals = [t / 600.0 for t in [0, 100, 200, 300, 400, 500, 600]]
        spring_norm = motion_studio.evaluate_easing(u_vals, {'type': 'spring', 'damping_ratio': 0.35, 'angular_freq': 10.0})
        values_sp = [200.0 + 100.0 * float(v) for v in spring_norm]
        res_sp = motion_studio.fit_curve_series([0, 100, 200, 300, 400, 500, 600], values_sp)
        self.assertTrue(res_sp['has_overshoot'])
        self.assertEqual(res_sp['selected_model'], 'spring')
        self.assertGreaterEqual(len(res_sp['ass_transform_segments']), 2)

    def test_compile_enforces_dual_clock_and_prevents_fbf_fade_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_spec = {
                'content_clock_onsets': [
                    {'id': 'syl-1', 'sung_start_ms': 1200, 'settled_by_ms': 1350}
                ],
                'components': []
            }
            bad_path = root / 'bad_spec.json'
            bad_path.write_text(json.dumps(bad_spec), encoding='utf-8')
            with self.assertRaises(ValueError):
                motion_studio.compile_declarative_spec(bad_path)

            good_spec = {
                'fbf_interval_ms': [1000, 1200, 50],
                'content_clock_onsets': [
                    {'id': 'syl-1', 'sung_start_ms': 1200, 'settled_by_ms': 1150}
                ],
                'components': [
                    {
                        'id': 'sign-fill',
                        'layer': 2,
                        'style': 'Sign',
                        'text': 'Chữ Việt',
                        'alignment': 5,
                        'reference_pos': [960, 540],
                        'compilation_mode': 'baked_fbf',
                        'start_ms': 1000,
                        'end_ms': 1200,
                        'curves': {
                            'alpha': [
                                {'time_ms': 1000, 'value': 255},
                                {'time_ms': 1200, 'value': 0, 'easing': {'type': 'linear'}}
                            ],
                            'fscx': [
                                {'time_ms': 1000, 'value': 120.0},
                                {'time_ms': 1200, 'value': 100.0, 'easing': {'type': 'power', 'gamma': 0.5}}
                            ]
                        }
                    }
                ]
            }
            spec_path = root / 'good_spec.json'
            spec_path.write_text(json.dumps(good_spec), encoding='utf-8')
            compiled = motion_studio.compile_declarative_spec(spec_path)
            self.assertEqual(compiled['event_count'], 4)
            lines = [e['ass_line'] for e in compiled['events']]
            self.assertIn('\\alpha&HFF&', lines[0])
            self.assertIn('\\alpha&HBF&', lines[1])
            self.assertIn('\\alpha&H80&', lines[2])
            self.assertIn('\\alpha&H40&', lines[3])
            for line in lines:
                self.assertNotIn('\\fad', line)
                self.assertNotIn('\\t(', line)

            out_rep = root / 'compiled_report.json'
            out_ass = root / 'compiled.ass'
            proc = subprocess.run(
                [sys.executable, str(SKILL_ROOT / 'scripts' / 'motion_studio.py'),
                 'compile', str(spec_path), '--output-report', str(out_rep), '--output-ass', str(out_ass)],
                capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(out_ass.exists())


if __name__ == '__main__':
    unittest.main()
