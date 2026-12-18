import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / 'scripts'))
import motion_studio
import motion_track


def _make_textured_image(width=240, height=180, seed=7):
    rng = np.random.default_rng(seed)
    base = rng.integers(30, 225, (height, width, 3), dtype=np.uint8)
    base = cv2.GaussianBlur(base, (5, 5), 1.4)
    cv2.rectangle(base, (50, 40), (170, 130), (220, 80, 60), 2)
    cv2.circle(base, (110, 85), 24, (60, 200, 180), -1)
    cv2.line(base, (60, 50), (160, 120), (245, 240, 220), 2)
    cv2.line(base, (60, 120), (160, 50), (30, 40, 50), 2)
    for cx, cy in ((75, 65), (145, 65), (75, 105), (145, 105), (110, 55), (110, 115)):
        cv2.circle(base, (cx, cy), 5, (250, 250, 250), -1)
        cv2.circle(base, (cx, cy), 2, (20, 20, 20), -1)
    return base


def _rigid_matrix(dx, dy, angle_deg, center=(120.0, 90.0)):
    """3x3 matrix mapping reference -> current (CW positive in Y-down coords)."""
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    cx, cy = center
    rot = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    t_neg = np.array([[1.0, 0.0, -cx], [0.0, 1.0, -cy], [0.0, 0.0, 1.0]], dtype=np.float64)
    t_pos = np.array([[1.0, 0.0, cx + dx], [0.0, 1.0, cy + dy], [0.0, 0.0, 1.0]], dtype=np.float64)
    return t_pos @ rot @ t_neg


def _corner_mae(m_est, m_true, roi):
    x, y, w, h = roi
    pts = np.array([[x, y, 1], [x + w, y, 1], [x + w, y + h, 1], [x, y + h, 1]], dtype=np.float64)
    p_est = (pts @ m_est.T)
    p_est = p_est[:, :2] / p_est[:, 2:3]
    p_true = (pts @ m_true.T)
    p_true = p_true[:, :2] / p_true[:, 2:3]
    return float(np.mean(np.linalg.norm(p_est - p_true, axis=1)))


class MotionTrackTests(unittest.TestCase):
    def test_hybrid_euclidean_accuracy_and_warped_mae(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_bgr = _make_textured_image(240, 180, seed=11)
            roi = (60, 45, 110, 85)
            ref_idx = 3
            # Known shifts and rotations relative to ref_idx=3.
            true_mats = {}
            for i in range(7):
                dt = i - ref_idx
                dx = 2.3 * dt
                dy = -1.1 * dt
                ang = 0.8 * dt
                m = _rigid_matrix(dx, dy, ang, center=(120.0, 90.0))
                true_mats[i] = m
                if dt == 0:
                    img = ref_bgr
                else:
                    img = cv2.warpAffine(ref_bgr, m[:2], (240, 180), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
                cv2.imwrite(str(root / f'frame_{i:06d}.png'), img)

            report = motion_track.track_sequence(
                frames_dir=root, roi=roi, ref_frame=ref_idx, mode='hybrid', model='euclidean', channel='gray'
            )
            self.assertEqual(report['schema'], 'ass-studio.motion.v1')
            self.assertEqual(report['summary']['diverged'], 0)
            self.assertEqual(report['summary']['total_frames'], 7)
            for row in report['frames']:
                idx = row['frame_index_0based']
                self.assertFalse(row['diverged'], f'frame {idx} diverged: {row}')
                m_est = np.asarray(row['matrix_reference_to_frame'], dtype=np.float64)
                err = _corner_mae(m_est, true_mats[idx], roi)
                self.assertLess(err, 0.15, f'frame {idx} corner MAE {err:.4f} >= 0.15px')
                if idx != ref_idx:
                    self.assertLess(row['warped_mae'], row['raw_mae'])

    def test_pyrlk_ecc_channels_and_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_bgr = _make_textured_image(200, 160, seed=23)
            roi = (45, 35, 100, 80)
            m_true = _rigid_matrix(3.2, -1.7, 0.0, center=(100.0, 80.0))
            cur_bgr = cv2.warpAffine(ref_bgr, m_true[:2], (200, 160), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
            cv2.imwrite(str(root / 'f0.png'), ref_bgr)
            cv2.imwrite(str(root / 'f1.png'), cur_bgr)

            for mode in ('pyrlk', 'ecc', 'hybrid'):
                for model in ('translation', 'affine', 'homography'):
                    rep = motion_track.track_sequence(root, roi, 0, mode=mode, model=model, channel='gray')
                    f1 = rep['frames'][1]
                    self.assertFalse(f1['diverged'], f'{mode}/{model} diverged: {f1}')
                    m_est = np.asarray(f1['matrix_reference_to_frame'], dtype=np.float64)
                    self.assertLess(_corner_mae(m_est, m_true, roi), 0.35, f'{mode}/{model}')

            for ch in ('r-g', 'lab-l'):
                rep = motion_track.track_sequence(root, roi, 0, mode='hybrid', model='translation', channel=ch)
                self.assertFalse(rep['frames'][1]['diverged'], f'channel {ch}')

    def test_occluded_frame_flagged_and_stitched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_bgr = _make_textured_image(220, 170, seed=31)
            roi = (55, 40, 100, 80)
            rng = np.random.default_rng(99)
            m_f3 = _rigid_matrix(4.5, 1.5, 0.0, center=(110.0, 85.0))
            for i in range(4):
                if i == 0:
                    img = ref_bgr
                elif i == 1:
                    m = _rigid_matrix(1.5, 0.5, 0.0, center=(110.0, 85.0))
                    img = cv2.warpAffine(ref_bgr, m[:2], (220, 170), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
                elif i == 2:
                    # Total occlusion / whiteout + noise.
                    img = rng.integers(0, 255, ref_bgr.shape, dtype=np.uint8)
                else:
                    img = cv2.warpAffine(ref_bgr, m_f3[:2], (220, 170), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
                cv2.imwrite(str(root / f'frame_{i:06d}.png'), img)

            rep = motion_track.track_sequence(root, roi, 0, mode='hybrid', model='translation')
            self.assertTrue(rep['frames'][2]['diverged'])
            self.assertEqual(rep['frames'][2]['status'], 'diverged')
            self.assertFalse(rep['frames'][3]['diverged'])
            self.assertTrue(rep['frames'][3]['stitched'])
            m_est = np.asarray(rep['frames'][3]['matrix_reference_to_frame'], dtype=np.float64)
            self.assertLess(_corner_mae(m_est, m_f3, roi), 0.25)

    def test_ecc_error_fallback_to_pyrlk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_bgr = _make_textured_image(200, 160, seed=41)
            roi = (45, 35, 100, 80)
            m_true = _rigid_matrix(2.5, -1.0, 0.5, center=(100.0, 80.0))
            cur_bgr = cv2.warpAffine(ref_bgr, m_true[:2], (200, 160), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
            cv2.imwrite(str(root / 'f0.png'), ref_bgr)
            cv2.imwrite(str(root / 'f1.png'), cur_bgr)

            with mock.patch.object(cv2, 'findTransformECC', side_effect=cv2.error('Iterations exceeded')):
                rep = motion_track.track_sequence(root, roi, 0, mode='hybrid', model='euclidean')
            f1 = rep['frames'][1]
            self.assertTrue(f1['ecc_fallback'])
            self.assertFalse(f1['diverged'])
            self.assertEqual(f1['status'], 'needs_review')
            self.assertEqual(f1['method_used'], 'pyrlk_fallback')
            self.assertTrue(any('ECC' in w for w in f1['warnings']))

    def test_roi_clamping_and_static_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_bgr = _make_textured_image(120, 100, seed=53)
            cv2.imwrite(str(root / 'f0.png'), ref_bgr)
            cv2.imwrite(str(root / 'f1.png'), ref_bgr)

            rep = motion_track.track_sequence(root, '-15,-10,80,70', 0, mode='hybrid', model='translation')
            self.assertTrue(rep['roi_clamped'])
            self.assertEqual(rep['roi'], [0, 0, 65, 60])
            self.assertFalse(rep['frames'][1]['diverged'])

            with self.assertRaises(ValueError):
                motion_track.track_sequence(root, '500,500,40,40', 0)

    def test_cli_and_motion_studio_probe_and_compile_compat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fdir = root / 'frames'
            fdir.mkdir()
            ref_bgr = _make_textured_image(200, 160, seed=67)
            frames_meta = []
            for i in range(4):
                m = _rigid_matrix(2.0 * i, -0.5 * i, 0.0, center=(100.0, 80.0))
                img = cv2.warpAffine(ref_bgr, m[:2], (200, 160), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
                fname = f'frame_{i:06d}.png'
                cv2.imwrite(str(fdir / fname), img)
                pts = i * 40.0
                frames_meta.append({'frame_index_0based': i, 'pts_time_text': f'{pts / 1000.0:.6f}', 'file': fname})
            manifest = fdir / 'frames.json'
            manifest.write_text(json.dumps({'frames': frames_meta}), encoding='utf-8')
            track_out = root / 'track.json'

            proc = subprocess.run(
                [
                    sys.executable, str(SKILL_ROOT / 'scripts' / 'motion_track.py'),
                    '--frames-dir', str(fdir),
                    '--roi', '45,35,100,80',
                    '--ref-frame', '0',
                    '--mode', 'hybrid',
                    '--model', 'euclidean',
                    '--channel', 'gray',
                    '--out', str(track_out),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertTrue(track_out.is_file())

            # Feed directly into motion_studio.probe_frames
            probe = motion_studio.probe_frames(manifest, roi=[50, 40, 140, 110], track_path=track_out)
            self.assertEqual(probe['schema'], 'ass-studio.motion-probe.v1')
            self.assertEqual(len(probe['frames']), 4)

            # Feed directly into motion_studio.compile_declarative_spec
            spec = {
                'frames_manifest': str(manifest),
                'surface_track': str(track_out),
                'components': [
                    {
                        'id': 'tracked-sign',
                        'layer': 1,
                        'text': 'SIGN',
                        'reference_pos': [100.0, 80.0],
                        'compilation_mode': 'baked_fbf',
                        'start_ms': 0,
                        'end_ms': 160,
                    }
                ],
            }
            spec_path = root / 'spec.json'
            spec_path.write_text(json.dumps(spec), encoding='utf-8')
            compiled = motion_studio.compile_declarative_spec(spec_path)
            self.assertEqual(compiled['schema'], 'ass-studio.compiled-motion.v1')
            self.assertEqual(len(compiled['events']), 4)
            # Last frame should be shifted by ~(+6.0, -1.5) from (100, 80) -> (106, 78.5)
            last_line = compiled['events'][-1]['ass_line']
            import re
            m_pos = re.search(r'\\pos\(([-+]?\d+(?:\.\d+)?),([-+]?\d+(?:\.\d+)?)\)', last_line)
            self.assertIsNotNone(m_pos, last_line)
            self.assertAlmostEqual(float(m_pos.group(1)), 106.0, delta=0.15)
            self.assertAlmostEqual(float(m_pos.group(2)), 78.5, delta=0.15)


if __name__ == '__main__':
    unittest.main()
