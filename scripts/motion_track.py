#!/usr/bin/env python3
"""Hybrid CV planar tracker (PyrLK + ECC) emitting ass-studio.motion.v1 JSON.

Requires NumPy and OpenCV (cv2). Separate from motion_fit.py (which never tracks
images) so emitted tracks can be fed directly into motion_studio.py probe/compile.
"""
import argparse
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re
import sys

IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp'}
MIN_POINTS = {'translation': 1, 'euclidean': 2, 'affine': 3, 'homography': 4}
MODES = ('pyrlk', 'ecc', 'hybrid')
CHANNELS = ('gray', 'r-g', 'lab-l')


def _deps():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise ValueError('motion_track requires numpy and opencv-python (cv2)') from exc
    return cv2, np


def parse_roi(value):
    if isinstance(value, (list, tuple)) and len(value) == 4:
        parts = [float(v) for v in value]
    else:
        try:
            parts = [float(tok.strip()) for tok in str(value).split(',')]
        except ValueError as exc:
            raise ValueError(f'Invalid --roi {value!r}; expected x,y,w,h') from exc
        if len(parts) != 4:
            raise ValueError(f'Invalid --roi {value!r}; expected x,y,w,h')
    if not all(math.isfinite(v) for v in parts):
        raise ValueError('ROI values must be finite numbers')
    x, y, w, h = parts
    if w <= 0 or h <= 0:
        raise ValueError('ROI width and height must be positive')
    return (x, y, w, h)


def clamp_roi(roi, width, height, min_size=4):
    """Clamp (x, y, w, h) safely to [0, width] x [0, height].

    Returns ((x0, y0, w_out, h_out), clamped_bool).
    """
    x, y, w, h = roi
    raw_x0, raw_y0 = x, y
    raw_x1, raw_y1 = x + w, y + h
    if raw_x1 <= 0 or raw_y1 <= 0 or raw_x0 >= width or raw_y0 >= height:
        raise ValueError(f'ROI {list(roi)} lies completely outside frame bounds {width}x{height}')
    x0 = max(0, int(math.floor(raw_x0)))
    y0 = max(0, int(math.floor(raw_y0)))
    x1 = min(width, int(math.ceil(raw_x1)))
    y1 = min(height, int(math.ceil(raw_y1)))
    if x1 - x0 < min_size or y1 - y0 < min_size:
        raise ValueError(
            f'Clamped ROI {(x0, y0, x1 - x0, y1 - y0)} is smaller than minimum {min_size}x{min_size} px'
        )
    clamped = (x0 != raw_x0 or y0 != raw_y0 or x1 != raw_x1 or y1 != raw_y1)
    return (x0, y0, x1 - x0, y1 - y0), clamped


def _pts_from_record(rec, fallback_fps):
    for key in ('pts_time_text', 'pts_time_s'):
        if key in rec and rec[key] is not None:
            try:
                val = float(Decimal(str(rec[key])) * 1000)
                if math.isfinite(val):
                    return val
            except (InvalidOperation, ValueError):
                pass
    if 'pts_ms_rounded' in rec and rec['pts_ms_rounded'] is not None:
        return float(rec['pts_ms_rounded'])
    if 'pts_ms' in rec and rec['pts_ms'] is not None:
        return float(rec['pts_ms'])
    return float(int(rec['frame_index_0based']) * (1000.0 / fallback_fps))


def discover_frames(frames_dir, fallback_fps=24000.0 / 1001.0):
    """Discover frames from frames.json manifest if present, else sorted images."""
    folder = Path(frames_dir).resolve()
    if not folder.is_dir():
        raise ValueError(f'Frames directory does not exist: {folder}')
    manifest = folder / 'frames.json'
    records = []
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding='utf-8'))
        for rec in data.get('frames', []):
            idx = int(rec['frame_index_0based'])
            fpath = Path(rec['file'])
            if not fpath.is_absolute():
                fpath = (folder / fpath).resolve()
            if not fpath.is_file():
                raise ValueError(f'Manifest frame file missing: {fpath}')
            records.append({
                'frame_index_0based': idx,
                'pts_ms': _pts_from_record(rec, fallback_fps),
                'file': fpath,
            })
        if not records:
            raise ValueError(f'Manifest {manifest} contains no frames')
        records.sort(key=lambda r: r['frame_index_0based'])
    else:
        imgs = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
        if not imgs:
            raise ValueError(f'No image frames found in {folder}')

        def _nat_key(p):
            return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r'(\d+)', p.stem)]

        imgs.sort(key=_nat_key)
        extracted = []
        for p in imgs:
            nums = re.findall(r'\d+', p.stem)
            extracted.append(int(nums[-1]) if nums else None)
        if all(v is not None for v in extracted) and len(set(extracted)) == len(extracted):
            indices = extracted
        else:
            indices = list(range(len(imgs)))
        for idx, p in zip(indices, imgs):
            records.append({
                'frame_index_0based': int(idx),
                'pts_ms': float(idx * (1000.0 / fallback_fps)),
                'file': p.resolve(),
            })
        records.sort(key=lambda r: r['frame_index_0based'])
    if len({r['frame_index_0based'] for r in records}) != len(records):
        raise ValueError('Duplicate frame_index_0based values in frame list')
    return records


def extract_channel(bgr, channel):
    cv2, np = _deps()
    if channel == 'gray':
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    if channel == 'r-g':
        return np.clip(
            bgr[:, :, 2].astype(np.int16) - bgr[:, :, 1].astype(np.int16), 0, 255
        ).astype(np.uint8)
    if channel == 'lab-l':
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)[:, :, 0]
    raise ValueError(f'Unsupported channel: {channel}')


def _load_frame_channel(path, channel, expected_size=None):
    cv2, _ = _deps()
    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError(f'Failed to decode image: {path}')
    h, w = bgr.shape[:2]
    if expected_size is not None and (w, h) != expected_size:
        raise ValueError(f'Mixed frame dimensions: expected {expected_size}, got {(w, h)} at {path}')
    return extract_channel(bgr, channel), (w, h)


def _project_points(matrix, pts):
    _, np = _deps()
    arr = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
    hom = np.c_[arr, np.ones(len(arr), dtype=np.float64)] @ matrix.T
    denom = hom[:, 2:3]
    if np.any(np.abs(denom) < 1e-10):
        raise ValueError('Projective singularity while transforming points')
    return hom[:, :2] / denom


def _roi_corners(roi):
    x, y, w, h = roi
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def _warped_roi_mask(roi, matrix, width, height):
    cv2, np = _deps()
    mask = np.zeros((height, width), dtype=np.uint8)
    try:
        corners = _project_points(matrix, _roi_corners(roi))
    except ValueError:
        return mask
    poly = np.rint(corners).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillConvexPoly(mask, poly, 255)
    return mask


def _compute_mae(ref_img, cur_img, roi, matrix):
    """Compute (raw_mae, warped_mae, valid_overlap_ratio) inside reference ROI."""
    cv2, np = _deps()
    x0, y0, w, h = roi
    ref_patch = ref_img[y0:y0 + h, x0:x0 + w].astype(np.float32)
    cur_raw_patch = cur_img[y0:y0 + h, x0:x0 + w].astype(np.float32)
    raw_mae = float(np.mean(np.abs(cur_raw_patch - ref_patch)))
    if matrix is None:
        return raw_mae, float('inf'), 0.0
    m = np.asarray(matrix, dtype=np.float64)
    if not np.isfinite(m).all():
        return raw_mae, float('inf'), 0.0
    # Shift matrix so warped output is directly sized (w, h) in ROI local coordinates.
    t_roi = np.array([[1.0, 0.0, float(x0)], [0.0, 1.0, float(y0)], [0.0, 0.0, 1.0]], dtype=np.float64)
    m_roi = m @ t_roi
    is_proj = abs(m_roi[2, 0]) > 1e-12 or abs(m_roi[2, 1]) > 1e-12 or abs(m_roi[2, 2] - 1.0) > 1e-9
    ones = np.full(cur_img.shape[:2], 255, dtype=np.uint8)
    flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    if is_proj:
        warped = cv2.warpPerspective(cur_img, m_roi, (w, h), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        valid = cv2.warpPerspective(ones, m_roi, (w, h), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    else:
        warped = cv2.warpAffine(cur_img, m_roi[:2], (w, h), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        valid = cv2.warpAffine(ones, m_roi[:2], (w, h), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    valid_mask = valid >= 128
    overlap = float(valid_mask.sum()) / float(w * h)
    if overlap <= 0.0:
        return raw_mae, float('inf'), 0.0
    warped_mae = float(np.mean(np.abs(warped[valid_mask].astype(np.float32) - ref_patch[valid_mask])))
    return raw_mae, warped_mae, overlap


def _fit_pyrlk_model(src_pts, dst_pts, model, ransac_thresh):
    cv2, np = _deps()
    n = len(src_pts)
    if n < MIN_POINTS[model]:
        return None, 0
    if model == 'translation':
        diffs = dst_pts - src_pts
        med = np.median(diffs, axis=0)
        err = np.linalg.norm(diffs - med, axis=1)
        inliers = err <= ransac_thresh
        if int(inliers.sum()) < 1:
            return None, 0
        shift = np.median(diffs[inliers], axis=0)
        m = np.eye(3, dtype=np.float64)
        m[0, 2] = float(shift[0])
        m[1, 2] = float(shift[1])
        return m, int(inliers.sum())
    if model == 'euclidean':
        mat, inliers = cv2.estimateAffinePartial2D(
            src_pts, dst_pts, method=cv2.RANSAC,
            ransacReprojThreshold=ransac_thresh, maxIters=2000, confidence=0.995,
        )
        if mat is None or inliers is None or int(inliers.sum()) < 2:
            return None, 0
        mask = inliers.ravel().astype(bool)
        # Project similarity 2x2 to pure rigid SO(2) rotation (scale = 1).
        u, _, vt = np.linalg.svd(mat[:2, :2].astype(np.float64))
        rot = u @ vt
        if np.linalg.det(rot) < 0:
            u[:, -1] *= -1
            rot = u @ vt
        s_mean = src_pts[mask].mean(axis=0)
        d_mean = dst_pts[mask].mean(axis=0)
        m = np.eye(3, dtype=np.float64)
        m[:2, :2] = rot
        m[:2, 2] = d_mean - rot @ s_mean
        return m, int(mask.sum())
    if model == 'affine':
        mat, inliers = cv2.estimateAffine2D(
            src_pts, dst_pts, method=cv2.RANSAC,
            ransacReprojThreshold=ransac_thresh, maxIters=2000, confidence=0.995,
        )
        if mat is None or inliers is None or int(inliers.sum()) < 3:
            return None, 0
        m = np.eye(3, dtype=np.float64)
        m[:2, :] = mat.astype(np.float64)
        if abs(np.linalg.det(m[:2, :2])) < 1e-10:
            return None, 0
        return m, int(inliers.sum())
    if model == 'homography':
        mat, inliers = cv2.findHomography(
            src_pts, dst_pts, method=cv2.RANSAC,
            ransacReprojThreshold=ransac_thresh, maxIters=2000, confidence=0.995,
        )
        if mat is None or inliers is None or int(inliers.sum()) < 4:
            return None, 0
        m = mat.astype(np.float64)
        if abs(m[2, 2]) < 1e-10 or abs(np.linalg.det(m)) < 1e-10:
            return None, 0
        m /= m[2, 2]
        return m, int(inliers.sum())
    raise ValueError(f'Unsupported model: {model}')


def track_pyrlk_pair(src_img, dst_img, src_mask, model, fb_thresh=0.8, ransac_thresh=1.5, init_m=None):
    """Forward/backward PyrLK optical flow + RANSAC planar transform (src -> dst)."""
    cv2, np = _deps()
    min_pts = MIN_POINTS[model]
    p0 = cv2.goodFeaturesToTrack(
        src_img, maxCorners=400, qualityLevel=0.01, minDistance=5, mask=src_mask, blockSize=7
    )
    if p0 is None or len(p0) < min_pts:
        p0 = cv2.goodFeaturesToTrack(
            src_img, maxCorners=400, qualityLevel=0.001, minDistance=3, mask=src_mask, blockSize=7
        )
    if p0 is None or len(p0) < min_pts:
        return None, {'fb_matched_count': 0, 'inlier_count': 0}

    lk_params = dict(
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if init_m is not None:
        try:
            init_pts = _project_points(init_m, p0.reshape(-1, 2)).astype(np.float32).reshape(-1, 1, 2)
            p1, st_fwd, _ = cv2.calcOpticalFlowPyrLK(
                src_img, dst_img, p0, init_pts, flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **lk_params
            )
        except ValueError:
            p1, st_fwd, _ = cv2.calcOpticalFlowPyrLK(src_img, dst_img, p0, None, **lk_params)
    else:
        p1, st_fwd, _ = cv2.calcOpticalFlowPyrLK(src_img, dst_img, p0, None, **lk_params)

    p0_back, st_bwd, _ = cv2.calcOpticalFlowPyrLK(dst_img, src_img, p1, None, **lk_params)
    if p1 is None or p0_back is None or st_fwd is None or st_bwd is None:
        return None, {'fb_matched_count': 0, 'inlier_count': 0}

    fb_err = np.linalg.norm((p0 - p0_back).reshape(-1, 2), axis=1)
    good = (st_fwd.ravel() == 1) & (st_bwd.ravel() == 1) & (fb_err < fb_thresh)
    fb_count = int(good.sum())
    if fb_count < min_pts:
        return None, {'fb_matched_count': fb_count, 'inlier_count': 0}

    src_good = p0[good].reshape(-1, 2).astype(np.float64)
    dst_good = p1[good].reshape(-1, 2).astype(np.float64)
    mat, inliers = _fit_pyrlk_model(src_good, dst_good, model, ransac_thresh)
    return mat, {'fb_matched_count': fb_count, 'inlier_count': inliers}


def refine_ecc(ref_img, cur_img, roi, model, init_m, max_iters=200, eps=1e-5, pad=32):
    """Refine ref -> cur transform on cropped ROI patch via cv2.findTransformECC.

    Returns (matrix_3x3_or_None, cc_or_None, error_str_or_None).
    """
    cv2, np = _deps()
    motion_map = {
        'translation': cv2.MOTION_TRANSLATION,
        'euclidean': cv2.MOTION_EUCLIDEAN,
        'affine': cv2.MOTION_AFFINE,
        'homography': cv2.MOTION_HOMOGRAPHY,
    }
    motion_type = motion_map[model]
    h_img, w_img = cur_img.shape[:2]
    x0, y0, w, h = roi
    ref_patch = ref_img[y0:y0 + h, x0:x0 + w]
    if float(np.std(ref_patch)) < 1e-3:
        return None, None, 'Reference ROI has near-zero intensity variance'

    try:
        proj_corners = _project_points(init_m, _roi_corners(roi))
    except ValueError as exc:
        return None, None, str(exc)

    cx0 = max(0, int(math.floor(proj_corners[:, 0].min())) - pad)
    cy0 = max(0, int(math.floor(proj_corners[:, 1].min())) - pad)
    cx1 = min(w_img, int(math.ceil(proj_corners[:, 0].max())) + pad)
    cy1 = min(h_img, int(math.ceil(proj_corners[:, 1].max())) + pad)
    if cx1 - cx0 < 4 or cy1 - cy0 < 4:
        return None, None, 'Projected ROI lies outside current frame bounds for ECC'
    cur_patch = cur_img[cy0:cy1, cx0:cx1]
    if float(np.std(cur_patch)) < 1e-3:
        return None, None, 'Current ROI patch has near-zero intensity variance'

    t_ref = np.array([[1.0, 0.0, float(x0)], [0.0, 1.0, float(y0)], [0.0, 0.0, 1.0]], dtype=np.float64)
    t_cur = np.array([[1.0, 0.0, float(cx0)], [0.0, 1.0, float(cy0)], [0.0, 0.0, 1.0]], dtype=np.float64)
    t_ref_inv = np.array([[1.0, 0.0, float(-x0)], [0.0, 1.0, float(-y0)], [0.0, 0.0, 1.0]], dtype=np.float64)
    t_cur_inv = np.array([[1.0, 0.0, float(-cx0)], [0.0, 1.0, float(-cy0)], [0.0, 0.0, 1.0]], dtype=np.float64)

    w_local = t_cur_inv @ np.asarray(init_m, dtype=np.float64) @ t_ref
    if model == 'homography':
        if abs(w_local[2, 2]) < 1e-10:
            return None, None, 'Singular initial homography for ECC'
        w_init = (w_local / w_local[2, 2]).astype(np.float32)
    else:
        w_init = w_local[:2, :].astype(np.float32)

    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, int(max_iters), float(eps))
    gauss_size = 5 if min(ref_patch.shape[:2]) >= 10 else 3
    try:
        cc, w_out = cv2.findTransformECC(ref_patch, cur_patch, w_init, motion_type, criteria, None, gauss_size)
    except cv2.error as exc:
        return None, None, f'ECC non-convergence: {exc}'

    if model == 'homography':
        w_full_local = w_out.astype(np.float64)
    else:
        w_full_local = np.eye(3, dtype=np.float64)
        w_full_local[:2, :] = w_out.astype(np.float64)
    m_full = t_cur @ w_full_local @ t_ref_inv
    if abs(m_full[2, 2]) > 1e-10:
        m_full /= m_full[2, 2]
    if not np.isfinite(m_full).all():
        return None, None, 'ECC returned non-finite transform'
    return m_full, float(cc), None


def _max_corner_disp(roi, matrix):
    _, np = _deps()
    if matrix is None:
        return float('inf')
    corners = np.asarray(_roi_corners(roi), dtype=np.float64)
    try:
        moved = _project_points(matrix, corners)
    except ValueError:
        return float('inf')
    return float(np.max(np.linalg.norm(moved - corners, axis=1)))


def _matrix_metadata(matrix, model):
    meta = {}
    if matrix is None:
        return meta
    m = matrix
    if model in ('translation', 'euclidean', 'affine'):
        meta['origin_translation_px'] = [float(m[0, 2]), float(m[1, 2])]
    if model == 'translation':
        meta['scale'] = 1.0
        meta['rotation_clockwise_deg_y_down'] = 0.0
    elif model in ('euclidean', 'affine'):
        meta['scale'] = float(math.hypot(m[0, 0], m[1, 0]))
        meta['rotation_clockwise_deg_y_down'] = float(math.degrees(math.atan2(m[1, 0], m[0, 0])))
    return meta


def track_sequence(
    frames_dir,
    roi,
    ref_frame,
    mode='hybrid',
    model='euclidean',
    channel='gray',
    fb_thresh=0.8,
    ransac_thresh=1.5,
    ecc_iters=200,
    ecc_eps=1e-5,
    fallback_fps=24000.0 / 1001.0,
):
    """Track ROI across all frames outward from ref_frame. Returns ass-studio.motion.v1 dict."""
    _, np = _deps()
    if mode not in MODES:
        raise ValueError(f'Invalid mode {mode!r}; expected one of {MODES}')
    if model not in MIN_POINTS:
        raise ValueError(f'Invalid model {model!r}; expected one of {tuple(MIN_POINTS)}')
    if channel not in CHANNELS:
        raise ValueError(f'Invalid channel {channel!r}; expected one of {CHANNELS}')
    if not math.isfinite(fb_thresh) or fb_thresh <= 0:
        raise ValueError('fb_thresh must be positive and finite')
    if not math.isfinite(ransac_thresh) or ransac_thresh <= 0:
        raise ValueError('ransac_thresh must be positive and finite')
    if not math.isfinite(fallback_fps) or fallback_fps <= 0:
        raise ValueError('fps must be positive and finite')

    roi_req = parse_roi(roi)
    records = discover_frames(frames_dir, fallback_fps=fallback_fps)
    idx_to_pos = {r['frame_index_0based']: i for i, r in enumerate(records)}
    if int(ref_frame) not in idx_to_pos:
        avail = [r['frame_index_0based'] for r in records]
        raise ValueError(f'ref-frame {ref_frame} not found; available range {avail[0]}..{avail[-1]}')
    ref_pos = idx_to_pos[int(ref_frame)]

    ref_img, (width, height) = _load_frame_channel(records[ref_pos]['file'], channel)
    roi_used, roi_clamped = clamp_roi(roi_req, width, height)
    top_warnings = []
    if roi_clamped:
        top_warnings.append(f'ROI clamped from {list(roi_req)} to {list(roi_used)} for frame {width}x{height}')

    ref_mask = _warped_roi_mask(roi_used, np.eye(3, dtype=np.float64), width, height)
    results = [None] * len(records)

    ref_rec = records[ref_pos]
    identity = np.eye(3, dtype=np.float64)
    results[ref_pos] = {
        'segment': 'default',
        'frame_index_0based': ref_rec['frame_index_0based'],
        'pts_ms': ref_rec['pts_ms'],
        'file': str(ref_rec['file']),
        'matrix_reference_to_frame': identity.tolist(),
        'status': 'fitted',
        'is_reference': True,
        'method_used': 'reference',
        'diverged': False,
        'ecc_fallback': False,
        'stitched': False,
        'raw_mae': 0.0,
        'warped_mae': 0.0,
        'valid_overlap_ratio': 1.0,
        'fb_matched_count': None,
        'inlier_count': None,
        'ecc_cc': None,
        'warnings': [],
        'review_reasons': [],
        **_matrix_metadata(identity, model),
    }

    def _run_direction(positions):
        anchor_pos = ref_pos
        anchor_img = ref_img
        anchor_m = identity.copy()
        for pos in positions:
            rec = records[pos]
            cur_img, _ = _load_frame_channel(rec['file'], channel, expected_size=(width, height))
            gap_from_anchor = abs(pos - anchor_pos)
            is_stitch = gap_from_anchor > 1
            warnings = []
            reasons = []
            ecc_fallback = False
            ecc_cc = None
            lk_info = {'fb_matched_count': None, 'inlier_count': None}
            m_pyrlk = None
            pyrlk_mae = float('inf')

            if mode in ('pyrlk', 'hybrid'):
                anchor_mask = _warped_roi_mask(roi_used, anchor_m, width, height)
                m_step, info_step = track_pyrlk_pair(
                    anchor_img, cur_img, anchor_mask, model,
                    fb_thresh=fb_thresh, ransac_thresh=ransac_thresh,
                )
                candidates = []
                if m_step is not None:
                    m_cand = m_step @ anchor_m
                    if abs(m_cand[2, 2]) > 1e-10:
                        m_cand = m_cand / m_cand[2, 2]
                    _, w_mae, ov = _compute_mae(ref_img, cur_img, roi_used, m_cand)
                    if ov >= 0.25:
                        candidates.append((w_mae, m_cand, info_step))
                # On stitch across diverged/occluded frames (or when chained step fails), also try direct ref -> cur.
                if (is_stitch or not candidates) and anchor_pos != ref_pos:
                    m_dir, info_dir = track_pyrlk_pair(
                        ref_img, cur_img, ref_mask, model,
                        fb_thresh=fb_thresh, ransac_thresh=ransac_thresh, init_m=anchor_m,
                    )
                    if m_dir is not None:
                        _, w_mae, ov = _compute_mae(ref_img, cur_img, roi_used, m_dir)
                        if ov >= 0.25:
                            candidates.append((w_mae, m_dir, info_dir))
                if candidates:
                    candidates.sort(key=lambda c: c[0])
                    pyrlk_mae, m_pyrlk, lk_info = candidates[0]
                else:
                    warnings.append('PyrLK failed to find a valid consensus transform')

            m_best = m_pyrlk
            method_used = 'pyrlk' if m_pyrlk is not None else 'none'

            if mode in ('ecc', 'hybrid'):
                init_m = m_pyrlk if m_pyrlk is not None else anchor_m
                m_ecc, cc, ecc_err = refine_ecc(
                    ref_img, cur_img, roi_used, model, init_m, max_iters=ecc_iters, eps=ecc_eps
                )
                if m_ecc is not None:
                    _, ecc_mae, ecc_ov = _compute_mae(ref_img, cur_img, roi_used, m_ecc)
                    if ecc_ov >= 0.25 and (m_pyrlk is None or ecc_mae <= pyrlk_mae + 0.05):
                        m_best = m_ecc
                        ecc_cc = cc
                        method_used = 'hybrid' if m_pyrlk is not None else 'ecc'
                    else:
                        warnings.append(
                            f'ECC refinement degraded MAE ({ecc_mae:.3f} vs PyrLK {pyrlk_mae:.3f}); kept PyrLK'
                        )
                        ecc_fallback = True
                        method_used = 'pyrlk_fallback' if m_pyrlk is not None else 'none'
                else:
                    ecc_fallback = True
                    msg = ecc_err or 'ECC failed'
                    if mode == 'hybrid' and m_pyrlk is not None:
                        warnings.append(f'{msg}; fell back to PyrLK')
                        method_used = 'pyrlk_fallback'
                    else:
                        warnings.append(msg)

            raw_mae, warped_mae, overlap = _compute_mae(ref_img, cur_img, roi_used, m_best)
            diverged = False
            if m_best is None:
                diverged = True
                reasons.append('No transform estimated')
            elif overlap < 0.25:
                diverged = True
                reasons.append(f'ROI overlap ratio {overlap:.3f} < 0.25')
            else:
                disp = _max_corner_disp(roi_used, m_best)
                is_static = raw_mae < 0.25 and warped_mae <= raw_mae + 0.05 and disp < 0.05
                if not is_static and warped_mae >= raw_mae:
                    diverged = True
                    reasons.append(f'warped_MAE ({warped_mae:.3f}) >= raw_MAE ({raw_mae:.3f})')

            if diverged:
                status = 'diverged'
                if m_best is None:
                    m_out = None
                else:
                    m_out = m_best.tolist()
            else:
                if is_stitch:
                    warnings.append(f'Stitched across {gap_from_anchor - 1} diverged frame(s) from frame {records[anchor_pos]["frame_index_0based"]}')
                    reasons.append('Stitched across gap from previous valid anchor')
                if ecc_fallback:
                    reasons.append('ECC fallback to PyrLK')
                status = 'needs_review' if reasons else 'fitted'
                m_out = m_best.tolist()
                anchor_pos = pos
                anchor_img = cur_img
                anchor_m = m_best.copy()

            row = {
                'segment': 'default',
                'frame_index_0based': rec['frame_index_0based'],
                'pts_ms': rec['pts_ms'],
                'file': str(rec['file']),
                'matrix_reference_to_frame': m_out,
                'status': status,
                'is_reference': False,
                'method_used': method_used if not diverged else f'{method_used}_diverged',
                'diverged': diverged,
                'ecc_fallback': ecc_fallback,
                'stitched': bool(is_stitch and not diverged),
                'raw_mae': round(raw_mae, 6),
                'warped_mae': round(warped_mae, 6) if math.isfinite(warped_mae) else None,
                'valid_overlap_ratio': round(overlap, 6),
                'fb_matched_count': lk_info['fb_matched_count'],
                'inlier_count': lk_info['inlier_count'],
                'ecc_cc': round(ecc_cc, 6) if ecc_cc is not None else None,
                'warnings': warnings,
                'review_reasons': reasons,
                **_matrix_metadata(m_best if not diverged else None, model),
            }
            results[pos] = row

    _run_direction(range(ref_pos + 1, len(records)))
    _run_direction(range(ref_pos - 1, -1, -1))

    gaps = []
    for a, b in zip(records, records[1:]):
        if b['frame_index_0based'] > a['frame_index_0based'] + 1:
            gaps.append({
                'segment': 'default',
                'first': a['frame_index_0based'] + 1,
                'last': b['frame_index_0based'] - 1,
            })

    valid_maes = [r['warped_mae'] for r in results if r['warped_mae'] is not None and not r['diverged']]
    summary = {
        'total_frames': len(results),
        'fitted': sum(r['status'] == 'fitted' for r in results),
        'needs_review': sum(r['status'] == 'needs_review' for r in results),
        'diverged': sum(r['diverged'] for r in results),
        'failed': sum(r['status'] == 'failed' for r in results),
        'ecc_fallback': sum(r['ecc_fallback'] for r in results),
        'stitched': sum(r['stitched'] for r in results),
        'mean_warped_mae': round(float(sum(valid_maes) / len(valid_maes)), 6) if valid_maes else None,
        'max_warped_mae': round(float(max(valid_maes)), 6) if valid_maes else None,
    }
    return {
        'schema': 'ass-studio.motion.v1',
        'tracker': 'motion_track',
        'mode': mode,
        'model': model,
        'channel': channel,
        'frames_dir': str(Path(frames_dir).resolve()),
        'ref_frame_index_0based': int(ref_frame),
        'frame_size': [width, height],
        'roi_requested': list(roi_req),
        'roi': list(roi_used),
        'roi_clamped': roi_clamped,
        'coordinate_space': 'native pixels; x right, y down; column-vector matrix reference -> frame',
        'fb_threshold_px': float(fb_thresh),
        'ransac_threshold_px': float(ransac_thresh),
        'frames': results,
        'skipped_points': [],
        'unmeasured_frame_intervals': gaps,
        'warnings': top_warnings,
        'summary': summary,
        'limits': (
            'Automated planar CV tracking (PyrLK/ECC). warped_mae < raw_mae is a photometric '
            'sanity check only, not proof of semantic accuracy; inspect diverged and needs_review frames.'
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames-dir', required=True, help='Directory of extracted frames (or frames.json)')
    parser.add_argument('--roi', required=True, help='Reference ROI as x,y,w,h in native pixels')
    parser.add_argument('--ref-frame', type=int, required=True, help='0-based reference frame index')
    parser.add_argument('--mode', choices=MODES, default='hybrid', help='Tracking backend (default: hybrid)')
    parser.add_argument('--model', choices=tuple(MIN_POINTS), default='euclidean', help='Motion model (default: euclidean)')
    parser.add_argument('--channel', choices=CHANNELS, default='gray', help='Tracking channel (default: gray)')
    parser.add_argument('--fb-thresh', type=float, default=0.8, help='Forward-backward LK error threshold px (default: 0.8)')
    parser.add_argument('--ransac-thresh', type=float, default=1.5, help='RANSAC reprojection threshold px (default: 1.5)')
    parser.add_argument('--ecc-iters', type=int, default=200, help='Max ECC iterations (default: 200)')
    parser.add_argument('--ecc-eps', type=float, default=1e-5, help='ECC convergence epsilon (default: 1e-5)')
    parser.add_argument('--fps', type=float, default=24000.0 / 1001.0, help='Fallback FPS if frames.json absent')
    parser.add_argument('--out', help='Output track.json path (prints full JSON to stdout if omitted)')
    parser.add_argument('--force', action='store_true', help='Overwrite existing --out file')
    args = parser.parse_args(argv)
    try:
        out_path = None
        if args.out:
            out_path = Path(args.out).resolve()
            if out_path.exists() and not args.force:
                raise ValueError(f'Output already exists: {out_path} (use --force to overwrite)')
        report = track_sequence(
            frames_dir=args.frames_dir,
            roi=args.roi,
            ref_frame=args.ref_frame,
            mode=args.mode,
            model=args.model,
            channel=args.channel,
            fb_thresh=args.fb_thresh,
            ransac_thresh=args.ransac_thresh,
            ecc_iters=args.ecc_iters,
            ecc_eps=args.ecc_eps,
            fallback_fps=args.fps,
        )
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
            print(json.dumps({'output': str(out_path), 'summary': report['summary'], 'warnings': report['warnings']}))
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        s = report['summary']
        return 3 if (s['diverged'] or s['failed'] or s['needs_review']) else 0
    except (ValueError, OSError, KeyError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
