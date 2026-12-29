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
    """Discover frames from frames.json manifest (or direct manifest path) if present, else sorted images."""
    target = Path(frames_dir).resolve()
    if target.is_file() and target.suffix.lower() == '.json':
        manifest = target
        folder = target.parent
    elif target.is_dir():
        folder = target
        manifest = folder / 'frames.json'
    else:
        raise ValueError(f'Frames directory or manifest does not exist: {target}')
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

        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        try:
            import agent_io as _aio
            ordered_imgs, indices, _rebased = _aio.normalize_frame_indices_0based(imgs)
        except Exception:
            def _nat_key(p):
                return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r'(\d+)', p.stem)]

            ordered_imgs = sorted(imgs, key=_nat_key)
            extracted = []
            for p in ordered_imgs:
                nums = re.findall(r'\d+', p.stem)
                extracted.append(int(nums[-1]) if nums else None)
            if all(v is not None for v in extracted) and len(set(extracted)) == len(extracted):
                if extracted == list(range(1, len(ordered_imgs) + 1)):
                    indices = list(range(len(ordered_imgs)))
                else:
                    indices = extracted
            else:
                indices = list(range(len(ordered_imgs)))
        for idx, p in zip(indices, ordered_imgs):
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


def compute_dis_occlusion_mask(prev_gray, cur_gray, fb_thresh=2.0):
    """Build a valid-pixel mask (255=background/consistent, 0=occluded/moving foreground)
    using OpenCV built-in DISOpticalFlow forward-backward consistency (zero extra deps).
    """
    cv2, np = _deps()
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    f_fwd = dis.calc(prev_gray, cur_gray, None)
    f_bwd = dis.calc(cur_gray, prev_gray, None)
    h, w = prev_gray.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    map_x = np.clip(xx + f_fwd[:, :, 0], 0, w - 1)
    map_y = np.clip(yy + f_fwd[:, :, 1], 0, h - 1)
    bwd_warped = cv2.remap(f_bwd, map_x, map_y, cv2.INTER_LINEAR)
    fb_err = np.linalg.norm(f_fwd + bwd_warped, axis=2)
    valid = (fb_err <= float(fb_thresh)).astype(np.uint8) * 255
    return valid


_ONNX_SESSION_CACHE: dict[tuple[str, int], object] = {}


def _try_onnx_reanchor(ref_img, cur_img, roi_used, model, onnx_path, ransac_thresh=2.0):
    """Optional CPU ONNX sparse keypoint re-anchor (XFeat / ALIKED-LightGlue style).

    Strictly lazy-imports `onnxruntime`. Expects an ONNX matcher model taking two
    normalized float32 images (1, 1, H, W) or (1, 3, H, W) and returning matched
    keypoints `(kpts0, kpts1)` or `(matches, kpts0, kpts1)`. Falls back cleanly
    with an actionable warning if `onnxruntime` or the model file is unavailable.
    """
    if not onnx_path:
        return None, None
    p = Path(onnx_path)
    if not p.is_file():
        return None, f'ONNX re-anchor model not found: {p}'
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]
    except ImportError:
        return None, 'onnxruntime not installed; skipped --reanchor-onnx (install with: pip install onnxruntime)'
    cv2, np = _deps()
    try:
        cache_key = (str(p.resolve()), p.stat().st_mtime_ns)
        sess = _ONNX_SESSION_CACHE.get(cache_key)
        if sess is None:
            sess = ort.InferenceSession(str(p), providers=['CPUExecutionProvider'])
            _ONNX_SESSION_CACHE[cache_key] = sess
        inputs = sess.get_inputs()
        if len(inputs) < 2:
            return None, f'Unsupported ONNX re-anchor signature (expected >=2 image inputs, got {len(inputs)})'

        def _prep(gray, spec):
            shape = spec.shape
            ch = int(shape[1]) if len(shape) == 4 and isinstance(shape[1], int) else 1
            th = int(shape[2]) if len(shape) == 4 and isinstance(shape[2], int) and shape[2] > 0 else gray.shape[0]
            tw = int(shape[3]) if len(shape) == 4 and isinstance(shape[3], int) and shape[3] > 0 else gray.shape[1]
            resized = cv2.resize(gray, (tw, th), interpolation=cv2.INTER_AREA)
            arr = resized.astype(np.float32) / 255.0
            if ch == 3:
                arr = np.stack([arr, arr, arr], axis=0)
            else:
                arr = arr[None, :, :]
            return arr[None, :, :, :], (gray.shape[1] / float(tw), gray.shape[0] / float(th))

        in0, (sx0, sy0) = _prep(ref_img, inputs[0])
        in1, (sx1, sy1) = _prep(cur_img, inputs[1])
        outs = sess.run(None, {inputs[0].name: in0, inputs[1].name: in1})
        if len(outs) < 2:
            return None, 'ONNX re-anchor returned fewer than 2 tensors'
        raw0, raw1 = outs[0], outs[1]
        if len(outs) >= 3 and np.asarray(outs[0]).dtype.kind in ('i', 'u') and np.asarray(outs[1]).ndim >= 2:
            matches_idx = np.asarray(outs[0]).reshape(-1, 2)
            all_k0 = np.asarray(outs[1], dtype=np.float64).reshape(-1, 2)
            all_k1 = np.asarray(outs[2], dtype=np.float64).reshape(-1, 2)
            valid = (
                (matches_idx[:, 0] >= 0) & (matches_idx[:, 0] < len(all_k0)) &
                (matches_idx[:, 1] >= 0) & (matches_idx[:, 1] < len(all_k1))
            )
            matches_idx = matches_idx[valid]
            k0 = all_k0[matches_idx[:, 0]].copy()
            k1 = all_k1[matches_idx[:, 1]].copy()
        else:
            a0 = np.asarray(raw0, dtype=np.float64)
            a1 = np.asarray(raw1, dtype=np.float64)
            if a0.size % 2 != 0 or a1.size % 2 != 0:
                return None, 'ONNX re-anchor output tensors do not have even coordinate counts'
            k0 = a0.reshape(-1, 2).copy()
            k1 = a1.reshape(-1, 2).copy()
        if len(k0) < MIN_POINTS[model] or len(k0) != len(k1):
            return None, f'ONNX re-anchor returned insufficient matches ({len(k0)})'
        k0[:, 0] *= sx0
        k0[:, 1] *= sy0
        k1[:, 0] *= sx1
        k1[:, 1] *= sy1
        # Filter matches inside reference ROI (with generous 24px margin)
        rx, ry, rw, rh = roi_used
        in_roi = (
            (k0[:, 0] >= rx - 24) & (k0[:, 0] <= rx + rw + 24) &
            (k0[:, 1] >= ry - 24) & (k0[:, 1] <= ry + rh + 24)
        )
        if int(in_roi.sum()) >= MIN_POINTS[model]:
            k0, k1 = k0[in_roi], k1[in_roi]
        mat, inliers = _fit_pyrlk_model(k0, k1, model, ransac_thresh)
        if mat is None or inliers < MIN_POINTS[model]:
            return None, f'ONNX re-anchor RANSAC failed ({inliers} inliers)'
        return mat, None
    except Exception as exc:
        return None, f'ONNX re-anchor error: {exc}'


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


def _poly_fit_1d_pure(xs, ys, deg):
    """Pure-Python Vandermonde least-squares polynomial fit (no numpy required)."""
    n = len(xs)
    d = min(max(1, int(deg)), max(1, n - 1))
    # Center x around mean for numerical stability
    mx = sum(xs) / float(n)
    xc = [x - mx for x in xs]
    m = d + 1
    # Build normal equations (V^T V) c = V^T y
    ata = [[0.0] * m for _ in range(m)]
    aty = [0.0] * m
    for x, y in zip(xc, ys):
        pows = [1.0] * (2 * d + 1)
        for k in range(1, 2 * d + 1):
            pows[k] = pows[k - 1] * x
        for r in range(m):
            aty[r] += pows[r] * y
            for c in range(m):
                ata[r][c] += pows[r + c]
    # Small ridge for conditioning
    for r in range(m):
        ata[r][r] += 1e-10
    # Gaussian elimination with partial pivoting
    aug = [ata[r][:] + [aty[r]] for r in range(m)]
    for col in range(m):
        piv = max(range(col, m), key=lambda r: abs(aug[r][col]))
        aug[col], aug[piv] = aug[piv], aug[col]
        denom = aug[col][col]
        if abs(denom) < 1e-14:
            return mx, [sum(ys) / float(n)]
        for r in range(col + 1, m):
            factor = aug[r][col] / denom
            for c in range(col, m + 1):
                aug[r][c] -= factor * aug[col][c]
    coeffs = [0.0] * m
    for r in range(m - 1, -1, -1):
        s = aug[r][m] - sum(aug[r][c] * coeffs[c] for c in range(r + 1, m))
        coeffs[r] = s / aug[r][r]
    return mx, coeffs


def _poly_eval_1d_pure(mx, coeffs, x):
    dx = x - mx
    acc = 0.0
    p = 1.0
    for c in coeffs:
        acc += c * p
        p *= dx
    return acc


def extrapolate_track_report(report, start_frames=0, end_frames=0, max_degree=2, window=12):
    """Extrapolate motion_track report matrices across start/end boundary frames
    (PhosCity.ExtrapolateTracking equivalent, pure Python, works without numpy).

    Fits per-element polynomial (linear or quadratic, capped by `max_degree`) over up to
    `window` nearest fitted frames and appends/prepends synthetic `extrapolated` frame entries.
    """
    frames = list(report.get('frames', []))
    valid = [f for f in frames if not f.get('diverged') and f.get('matrix_reference_to_frame') is not None]
    if len(valid) < 2:
        raise ValueError('Need at least 2 valid fitted frames to extrapolate track')
    valid.sort(key=lambda f: int(f['frame_index_0based']))
    # Infer frame index step & pts step
    dts = [
        float(b['pts_ms']) - float(a['pts_ms'])
        for a, b in zip(valid, valid[1:])
        if int(b['frame_index_0based']) == int(a['frame_index_0based']) + 1
    ]
    pts_step = sorted(dts)[len(dts) // 2] if dts else (1000.0 / (24000.0 / 1001.0))

    def _fit_edge(edge_frames, target_indices):
        xs = [float(f['frame_index_0based']) for f in edge_frames]
        deg = min(max(1, int(max_degree)), max(1, len(xs) - 1))
        elem_fits = [[None] * 3 for _ in range(3)]
        for r in range(3):
            for c in range(3):
                ys = [float(f['matrix_reference_to_frame'][r][c]) for f in edge_frames]
                elem_fits[r][c] = _poly_fit_1d_pure(xs, ys, deg)
        anchor = edge_frames[0] if target_indices[0] < xs[0] else edge_frames[-1]
        a_idx = int(anchor['frame_index_0based'])
        a_pts = float(anchor['pts_ms'])
        out = []
        for idx in target_indices:
            mat = [[_poly_eval_1d_pure(*elem_fits[r][c], float(idx)) for c in range(3)] for r in range(3)]
            if abs(mat[2][2]) > 1e-10:
                s = mat[2][2]
                mat = [[v / s for v in row] for row in mat]
            out.append({
                'segment': anchor.get('segment', 'default'),
                'frame_index_0based': int(idx),
                'pts_ms': round(a_pts + (idx - a_idx) * pts_step, 4),
                'file': None,
                'matrix_reference_to_frame': mat,
                'status': 'extrapolated',
                'is_reference': False,
                'method_used': f'extrapolated_deg{deg}',
                'diverged': False,
                'ecc_fallback': False,
                'stitched': False,
                'warnings': ['Synthetically extrapolated beyond tracked boundary'],
                'review_reasons': ['Extrapolated frame'],
            })
        return out

    added_start = []
    added_end = []
    if int(start_frames) > 0:
        first_idx = int(valid[0]['frame_index_0based'])
        edge = valid[:max(2, int(window))]
        targets = [first_idx - int(start_frames) + k for k in range(int(start_frames))]
        added_start = _fit_edge(edge, targets)
    if int(end_frames) > 0:
        last_idx = int(valid[-1]['frame_index_0based'])
        edge = valid[-max(2, int(window)):]
        targets = [last_idx + 1 + k for k in range(int(end_frames))]
        added_end = _fit_edge(edge, targets)

    merged = sorted(added_start + frames + added_end, key=lambda f: int(f['frame_index_0based']))
    out_rep = dict(report)
    out_rep['frames'] = merged
    out_rep['extrapolation'] = {
        'start_frames_added': len(added_start),
        'end_frames_added': len(added_end),
        'max_degree': int(max_degree),
    }
    return out_rep


def color_track_frames(frames_dir, roi, ring_px=0, target_tag='1c', fallback_fps=24000.0 / 1001.0):
    """Sample ambient median BGR and relative luminance inside ROI (or surrounding ring)
    across video frames to emit FBF lighting/color-matched ASS tags (Zahuczky Color Tracking).
    """
    cv2, np = _deps()
    roi_req = parse_roi(roi)
    records = discover_frames(frames_dir, fallback_fps=fallback_fps)
    samples = []
    width = height = None
    roi_used = None
    for rec in records:
        bgr = cv2.imread(str(rec['file']), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f'Failed to decode image: {rec["file"]}')
        h, w = bgr.shape[:2]
        if width is None:
            width, height = w, h
            roi_used, _ = clamp_roi(roi_req, width, height)
        x0, y0, rw, rh = roi_used
        if int(ring_px) > 0:
            rp = int(ring_px)
            ox0, oy0 = max(0, x0 - rp), max(0, y0 - rp)
            ox1, oy1 = min(w, x0 + rw + rp), min(h, y0 + rh + rp)
            patch = bgr[oy0:oy1, ox0:ox1]
            mask = np.ones(patch.shape[:2], dtype=bool)
            mask[(y0 - oy0):(y0 - oy0 + rh), (x0 - ox0):(x0 - ox0 + rw)] = False
            pixels = patch[mask] if mask.any() else patch.reshape(-1, 3)
        else:
            pixels = bgr[y0:y0 + rh, x0:x0 + rw].reshape(-1, 3)
        med = np.median(pixels, axis=0)
        b_v, g_v, r_v = int(round(float(med[0]))), int(round(float(med[1]))), int(round(float(med[2])))
        luma = round(0.2126 * r_v + 0.7152 * g_v + 0.0722 * b_v, 3)
        ass_bgr = f'&H{b_v:02X}{g_v:02X}{r_v:02X}&'
        samples.append({
            'frame_index_0based': rec['frame_index_0based'],
            'pts_ms': rec['pts_ms'],
            'rgb': [r_v, g_v, b_v],
            'luma_709': luma,
            'ass_bgr': ass_bgr,
            'ass_tag': f'\\{target_tag}{ass_bgr}',
        })
    return {
        'schema': 'ass-studio.color-track.v1',
        'frames_dir': str(Path(frames_dir).resolve()),
        'roi': list(roi_used) if roi_used else list(roi_req),
        'ring_px': int(ring_px),
        'target_tag': target_tag,
        'frame_count': len(samples),
        'frames': samples,
    }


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
    occlusion_guard=False,
    reanchor_onnx=None,
):
    """Track ROI across all frames outward from ref_frame. Returns ass-studio.motion.v1 dict."""
    cv2, np = _deps()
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
                if occlusion_guard:
                    try:
                        occ_valid = compute_dis_occlusion_mask(anchor_img, cur_img)
                        guarded_mask = cv2.bitwise_and(anchor_mask, occ_valid)
                        # Only replace mask if enough non-occluded area remains.
                        if int((guarded_mask > 0).sum()) >= 64:
                            anchor_mask = guarded_mask
                        else:
                            warnings.append('Occlusion guard masked almost entire ROI; fell back to full ROI mask')
                    except Exception as occ_exc:
                        warnings.append(f'Occlusion guard skipped: {occ_exc}')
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

            # Optional CPU ONNX re-anchor fallback when ECC correlation < 0.75 or tracking failed.
            if reanchor_onnx and (m_best is None or (ecc_cc is not None and ecc_cc < 0.75)):
                m_onnx, onnx_warn = _try_onnx_reanchor(
                    ref_img, cur_img, roi_used, model, reanchor_onnx, ransac_thresh=max(1.5, ransac_thresh)
                )
                if onnx_warn:
                    warnings.append(onnx_warn)
                elif m_onnx is not None:
                    _, onnx_mae, onnx_ov = _compute_mae(ref_img, cur_img, roi_used, m_onnx)
                    _, cur_mae, _ = _compute_mae(ref_img, cur_img, roi_used, m_best)
                    if onnx_ov >= 0.25 and (m_best is None or onnx_mae < cur_mae):
                        m_best = m_onnx
                        method_used = 'onnx_reanchor'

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

            vel_px = None
            if not diverged and m_best is not None:
                try:
                    c_ref = np.array([[roi_used[0] + roi_used[2] * 0.5, roi_used[1] + roi_used[3] * 0.5]], dtype=np.float64)
                    p_prev = _project_points(anchor_m, c_ref)[0]
                    p_cur = _project_points(m_best, c_ref)[0]
                    vel_px = round(float(np.linalg.norm(p_cur - p_prev)) / max(1, gap_from_anchor), 4)
                except Exception:
                    vel_px = None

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
                'velocity_px_per_frame': vel_px,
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
    suspect_items = []
    for r in results:
        st = r.get('status')
        if st in ('diverged', 'failed', 'needs_review') or r.get('diverged'):
            sev = 'error' if (st == 'failed' or r.get('diverged')) else 'warning'
            score = 1.0 if st == 'failed' else (0.9 if r.get('diverged') else 0.6)
            if r.get('warped_mae') is not None:
                score = round(score + min(0.5, float(r['warped_mae']) / 50.0), 4)
            suspect_items.append({
                'kind': f'track_{st}',
                'severity': sev,
                'score': score,
                'frame': r.get('frame_index_0based'),
                'warped_mae': r.get('warped_mae'),
                'raw_mae': r.get('raw_mae'),
                'ecc_fallback': bool(r.get('ecc_fallback')),
                'message': f"frame {r.get('frame_index_0based')}: {st} (warped_mae={r.get('warped_mae')})",
            })
    suspect_items.sort(key=lambda x: (-float(x.get('score', 0.0)), int(x.get('frame') or 0)))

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
        'suspect_items': suspect_items,
        'skipped_points': [],
        'unmeasured_frame_intervals': gaps,
        'warnings': top_warnings,
        'summary': summary,
        'limits': (
            'Automated planar CV tracking (PyrLK/ECC). warped_mae < raw_mae is a photometric '
            'sanity check only, not proof of semantic accuracy; inspect diverged and needs_review frames.'
        ),
    }


def _ms_to_ass_time(ms):
    """Format milliseconds as ASS H:MM:SS.CC rounded to nearest centisecond."""
    cs_total = max(0, int(round(float(ms) / 10.0)))
    cs = cs_total % 100
    s_total = cs_total // 100
    s = s_total % 60
    m_total = s_total // 60
    m = m_total % 60
    h = m_total // 60
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def _parse_play_res(play_res):
    if not play_res:
        return None
    m = re.match(r'^\s*(\d+)\s*[xX]\s*(\d+)\s*$', str(play_res))
    if not m:
        raise ValueError(f'Invalid --play-res {play_res!r}; expected WxH')
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        raise ValueError(f'Invalid --play-res dimensions: {w}x{h}')
    return (w, h)


def emit_ass_from_track(
    report,
    text='SIGN',
    style='Sign_Track',
    ass_mode='auto',
    play_res=None,
    start_offset_ms=0,
    layer=0,
    extra_tags='',
    linear_tol_px=1.0,
    fallback_fps=24000.0 / 1001.0,
):
    """Compile ass-studio.motion.v1 planar track into ready-to-use ASS document.

    - `native`: single Dialogue line with \\move (or \\pos if static) + constant/linear \\t scale/rot
      (never puts \\pos/\\move inside \\t).
    - `fbf`: CFR midpoint-locked frame-by-frame Dialogue lines.
    - `auto`: chooses `native` for linear translation-only tracks within `linear_tol_px`, else `fbf`.
    """
    if ass_mode not in ('auto', 'native', 'fbf'):
        raise ValueError(f'Invalid --ass-mode {ass_mode!r}; expected auto, native, or fbf')
    valid = [
        f for f in report.get('frames', [])
        if not f.get('diverged') and f.get('matrix_reference_to_frame') is not None
    ]
    if not valid:
        raise ValueError('No valid non-diverged frames available to emit ASS')
    valid.sort(key=lambda f: int(f['frame_index_0based']))

    src_size = report.get('frame_size') or [1920, 1080]
    src_w, src_h = float(src_size[0]), float(src_size[1])
    pr = _parse_play_res(play_res) or (int(round(src_w)), int(round(src_h)))
    sx_res = pr[0] / src_w if src_w > 0 else 1.0
    sy_res = pr[1] / src_h if src_h > 0 else 1.0

    roi = report.get('roi') or [0.0, 0.0, src_w, src_h]
    cx0 = float(roi[0]) + float(roi[2]) * 0.5
    cy0 = float(roi[1]) + float(roi[3]) * 0.5

    samples = []
    has_persp = False
    for f in valid:
        m = f['matrix_reference_to_frame']
        h00, h01, h02 = float(m[0][0]), float(m[0][1]), float(m[0][2])
        h10, h11, h12 = float(m[1][0]), float(m[1][1]), float(m[1][2])
        h20, h21, h22 = float(m[2][0]), float(m[2][1]), float(m[2][2])
        u = h00 * cx0 + h01 * cy0 + h02
        v = h10 * cx0 + h11 * cy0 + h12
        denom = h20 * cx0 + h21 * cy0 + h22
        if abs(denom) < 1e-10:
            continue
        if abs(h20) > 1e-6 or abs(h21) > 1e-6:
            has_persp = True
        px = u / denom
        py = v / denom
        inv_w2 = 1.0 / (denom * denom)
        j00 = (h00 * denom - u * h20) * inv_w2
        j01 = (h01 * denom - u * h21) * inv_w2
        j10 = (h10 * denom - v * h20) * inv_w2
        j11 = (h11 * denom - v * h21) * inv_w2
        sc_x = math.hypot(j00, j10) * 100.0
        sc_y = math.hypot(j01, j11) * 100.0
        # Image coords are Y-down (CW positive); ASS \frz is CCW positive.
        rot_ccw = -math.degrees(math.atan2(j10, j00))
        samples.append({
            'frame': int(f['frame_index_0based']),
            'pts_ms': float(f['pts_ms']),
            'x': px * sx_res,
            'y': py * sy_res,
            'fscx': sc_x,
            'fscy': sc_y,
            'frz': rot_ccw,
        })

    if not samples:
        raise ValueError('No non-singular frames available to emit ASS')

    if len(samples) >= 2:
        dts = [
            b['pts_ms'] - a['pts_ms']
            for a, b in zip(samples, samples[1:])
            if b['pts_ms'] > a['pts_ms']
        ]
        dt_med = sorted(dts)[len(dts) // 2] if dts else (1000.0 / float(fallback_fps))
    else:
        dt_med = 1000.0 / float(fallback_fps)

    # Check linearity / rigidness for auto mode.
    s0, s1 = samples[0], samples[-1]
    t_span = max(1e-6, s1['pts_ms'] - s0['pts_ms'])
    max_pos_err = 0.0
    max_dfrz = 0.0
    max_dsc = 0.0
    for s in samples:
        u = (s['pts_ms'] - s0['pts_ms']) / t_span if len(samples) >= 2 else 0.0
        lx = s0['x'] + (s1['x'] - s0['x']) * u
        ly = s0['y'] + (s1['y'] - s0['y']) * u
        max_pos_err = max(max_pos_err, math.hypot(s['x'] - lx, s['y'] - ly))
        max_dfrz = max(max_dfrz, abs(s['frz'] - s0['frz']))
        max_dsc = max(
            max_dsc,
            abs(s['fscx'] - s0['fscx']) / max(1.0, abs(s0['fscx'])),
            abs(s['fscy'] - s0['fscy']) / max(1.0, abs(s0['fscy'])),
        )

    is_linear_trans = (
        not has_persp
        and max_pos_err <= float(linear_tol_px)
        and max_dfrz <= 0.15
        and max_dsc <= 0.005
    )
    chosen_mode = ('native' if is_linear_trans else 'fbf') if ass_mode == 'auto' else ass_mode
    extra = extra_tags or ''
    if extra and not extra.startswith('\\'):
        extra = '\\' + extra

    events = []
    if chosen_mode == 'native':
        t_start = max(0.0, s0['pts_ms'] + float(start_offset_ms))
        t_end = max(t_start + 10.0, s1['pts_ms'] + dt_med + float(start_offset_ms))
        dur_ms = int(round(t_end - t_start))
        if math.hypot(s1['x'] - s0['x'], s1['y'] - s0['y']) > 0.2 and len(samples) >= 2:
            pos_tag = f"\\move({s0['x']:.2f},{s0['y']:.2f},{s1['x']:.2f},{s1['y']:.2f},0,{dur_ms})"
        else:
            pos_tag = f"\\pos({s0['x']:.2f},{s0['y']:.2f})"
        static_tags = []
        if abs(s0['fscx'] - 100.0) > 0.2 or abs(s0['fscy'] - 100.0) > 0.2:
            static_tags.append(f"\\fscx{s0['fscx']:.2f}\\fscy{s0['fscy']:.2f}")
        if abs(s0['frz']) > 0.05:
            static_tags.append(f"\\frz{s0['frz']:.2f}")
        t_parts = []
        if abs(s1['fscx'] - s0['fscx']) > 0.2:
            t_parts.append(f"\\fscx{s1['fscx']:.2f}")
        if abs(s1['fscy'] - s0['fscy']) > 0.2:
            t_parts.append(f"\\fscy{s1['fscy']:.2f}")
        if abs(s1['frz'] - s0['frz']) > 0.05:
            t_parts.append(f"\\frz{s1['frz']:.2f}")
        t_tag = f"\\t(0,{dur_ms},{''.join(t_parts)})" if t_parts else ''
        tags = f"{{\\an5{pos_tag}{''.join(static_tags)}{t_tag}{extra}}}"
        events.append(
            f'Dialogue: {int(layer)},{_ms_to_ass_time(t_start)},{_ms_to_ass_time(t_end)},{style},,0,0,0,,{tags}{text}'
        )
    else:
        # CFR midpoint frame boundaries so adjacent lines never gap or overlap.
        bounds = [samples[0]['pts_ms'] - dt_med * 0.5]
        for a, b in zip(samples, samples[1:]):
            bounds.append((a['pts_ms'] + b['pts_ms']) * 0.5)
        bounds.append(samples[-1]['pts_ms'] + dt_med * 0.5)
        for i, s in enumerate(samples):
            st_s = _ms_to_ass_time(max(0.0, bounds[i] + float(start_offset_ms)))
            en_s = _ms_to_ass_time(max(0.0, bounds[i + 1] + float(start_offset_ms)))
            if st_s == en_s:
                continue
            tags = (
                f"{{\\an5\\pos({s['x']:.2f},{s['y']:.2f})"
                f"\\fscx{s['fscx']:.2f}\\fscy{s['fscy']:.2f}\\frz{s['frz']:.2f}{extra}}}"
            )
            events.append(f'Dialogue: {int(layer)},{st_s},{en_s},{style},,0,0,0,,{tags}{text}')

    doc = '\n'.join([
        '[Script Info]',
        'ScriptType: v4.00+',
        f'PlayResX: {pr[0]}',
        f'PlayResY: {pr[1]}',
        'ScaledBorderAndShadow: yes',
        'YCbCr Matrix: TV.709',
        '',
        '[V4+ Styles]',
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding',
        f'Style: {style},Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,0,5,10,10,10,1',
        '',
        '[Events]',
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text',
        *events,
        '',
    ])
    return {
        'ass_text': doc,
        'mode_used': chosen_mode,
        'event_count': len(events),
        'play_res': f'{pr[0]}x{pr[1]}',
        'max_pos_err_px': round(max_pos_err, 4),
        'max_rot_delta_deg': round(max_dfrz, 4),
        'max_scale_delta_ratio': round(max_dsc, 6),
        'has_perspective': has_persp,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames-dir', help='Directory of extracted frames (or frames.json)')
    parser.add_argument('--roi', help='Reference ROI as x,y,w,h in native pixels')
    parser.add_argument('--ref-frame', type=int, help='0-based reference frame index')
    parser.add_argument('--mode', choices=MODES, default='hybrid', help='Tracking backend (default: hybrid)')
    parser.add_argument('--model', choices=tuple(MIN_POINTS), default='euclidean', help='Motion model (default: euclidean)')
    parser.add_argument('--channel', choices=CHANNELS, default='gray', help='Tracking channel (default: gray)')
    parser.add_argument('--fb-thresh', type=float, default=0.8, help='Forward-backward LK error threshold px (default: 0.8)')
    parser.add_argument('--ransac-thresh', type=float, default=1.5, help='RANSAC reprojection threshold px (default: 1.5)')
    parser.add_argument('--ecc-iters', type=int, default=200, help='Max ECC iterations (default: 200)')
    parser.add_argument('--ecc-eps', type=float, default=1e-5, help='ECC convergence epsilon (default: 1e-5)')
    parser.add_argument('--fps', type=float, default=24000.0 / 1001.0, help='Fallback FPS if frames.json absent')
    parser.add_argument('--occlusion-guard', action='store_true', help='Mask foreground occluders via DISOpticalFlow FB consistency')
    parser.add_argument('--reanchor-onnx', help='Optional CPU ONNX matcher (XFeat/ALIKED-LightGlue) used when ECC < 0.75')
    parser.add_argument('--extrapolate-start', type=int, default=0, help='Extrapolate N frames before start of track')
    parser.add_argument('--extrapolate-end', type=int, default=0, help='Extrapolate N frames after end of track')
    parser.add_argument('--extrapolate-degree', type=int, default=2, help='Max polynomial degree for boundary extrapolation (default: 2)')
    parser.add_argument('--extrapolate-json', help='Standalone mode: extrapolate an existing track.json without re-tracking')
    parser.add_argument('--color-track', action='store_true', help='Sample median ROI/ring ambient BGR per frame (Zahuczky Color Tracking)')
    parser.add_argument('--ring-px', type=int, default=0, help='Border ring thickness around ROI for --color-track (default: 0)')
    parser.add_argument('--color-tag', default='1c', help='Target ASS color tag for --color-track (default: 1c)')
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        agent_io = _common.load_agent_io()
    except ImportError:
        class _AgentIOFallback:
            @staticmethod
            def add_compact_arg(p):
                p.add_argument('--compact', action='store_true', help='Emit compact JSON summary')
            @staticmethod
            def add_schema_arg(p):
                p.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')
            @staticmethod
            def is_compact(flag=False):
                import os as _os
                return bool(flag) or _os.environ.get('ASS_STUDIO_COMPACT', '').strip().lower() in ('1', 'true', 'yes', 'on')
            @classmethod
            def emit_json(cls, data, *, compact=False, max_items=10, report_path=None, stream=None):
                out = stream if stream is not None else sys.stdout
                sep = (',', ':') if cls.is_compact(compact) else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep), file=out)
            @classmethod
            def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                cls.emit_json(schema_dict, compact=compact, stream=stream)
                return 0
        agent_io = _AgentIOFallback

    parser.add_argument('--override-frames', help='Optional JSON patch file mapping frame_index -> override dict (matrix/status/origin_translation_px)')
    parser.add_argument('--emit-ass', help='Write ready-to-use tracked ASS document directly from planar track')
    parser.add_argument('--text', default='SIGN', help='Dialogue text for --emit-ass (default: SIGN)')
    parser.add_argument('--style', default='Sign_Track', help='ASS Style name for --emit-ass (default: Sign_Track)')
    parser.add_argument('--ass-mode', choices=('auto', 'native', 'fbf'), default='auto', help='ASS emission mode for --emit-ass (default: auto; native \\move/\\t for linear translation, midpoint FBF otherwise)')
    parser.add_argument('--play-res', help='Target PlayRes WxH for --emit-ass (defaults to video frame_size)')
    parser.add_argument('--start-offset-ms', type=int, default=0, help='Timestamp offset in ms for --emit-ass (default: 0)')
    parser.add_argument('--layer', type=int, default=0, help='ASS Layer index for --emit-ass (default: 0)')
    parser.add_argument('--extra-tags', default='', help='Extra ASS override tags appended in --emit-ass')
    parser.add_argument('--linear-tol-px', type=float, default=1.0, help='Max linear deviation (px) for --ass-mode auto native \\move (default: 1.0)')
    parser.add_argument('--only-suspects', action='store_true', default=False, help='Emit only suspect_items and summary to stdout')
    parser.add_argument('--max-items', type=int, default=20, help='Max suspect/frame items printed in compact/filtered stdout (default: 20)')
    parser.add_argument('--out', help='Output track.json path (prints full JSON to stdout if omitted)')
    parser.add_argument('--force', action='store_true', help='Overwrite existing --out file')
    agent_io.add_compact_arg(parser)
    if hasattr(agent_io, 'add_schema_arg'):
        agent_io.add_schema_arg(parser)
    else:
        parser.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')

    _mt_schema = {
        'schema': 'ass-studio.cli-schema.v1',
        'command': 'motion_track.py',
        'description': 'Hybrid CV planar tracker (PyrLK + ECC + occlusion guard) & ambient color tracker emitting ass-studio.motion.v1 JSON.',
        'required_args': ['--frames-dir', '--roi', '--ref-frame (or --color-track / --extrapolate-json)'],
        'optional_flags': ['--mode', '--model', '--channel', '--fb-thresh', '--ransac-thresh', '--ecc-iters', '--ecc-eps', '--fps', '--occlusion-guard', '--reanchor-onnx', '--extrapolate-start', '--extrapolate-end', '--extrapolate-degree', '--extrapolate-json', '--color-track', '--ring-px', '--color-tag', '--emit-ass', '--text', '--style', '--ass-mode', '--play-res', '--start-offset-ms', '--layer', '--extra-tags', '--linear-tol-px', '--out', '--force', '--compact'],
        'minimal_example': 'python3 scripts/motion_track.py --frames-dir frames/ --roi 100,80,400,200 --ref-frame 0 --mode hybrid --model euclidean --out track.json --compact',
    }
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        if hasattr(agent_io, 'emit_schema'):
            return agent_io.emit_schema(_mt_schema, compact=('--compact' in raw_argv))
        agent_io.emit_json(_mt_schema, compact=('--compact' in raw_argv))
        return 0

    args = parser.parse_args(argv)
    if getattr(args, 'schema', False):
        if hasattr(agent_io, 'emit_schema'):
            return agent_io.emit_schema(_mt_schema, compact=args.compact)
        agent_io.emit_json(_mt_schema, compact=args.compact)
        return 0
    try:
        out_path = None
        if args.out:
            out_path = Path(args.out).resolve()
            if out_path.exists() and not args.force:
                raise ValueError(f'Output already exists: {out_path} (use --force to overwrite)')

        if args.extrapolate_json:
            base_report = json.loads(Path(args.extrapolate_json).read_text(encoding='utf-8'))
            report = extrapolate_track_report(
                base_report,
                start_frames=args.extrapolate_start,
                end_frames=args.extrapolate_end,
                max_degree=args.extrapolate_degree,
            )
            emit_info = None
            if args.emit_ass:
                ass_path = Path(args.emit_ass).resolve()
                if ass_path.exists() and not args.force:
                    raise ValueError(f'ASS output already exists: {ass_path} (use --force to overwrite)')
                ass_res = emit_ass_from_track(
                    report, text=args.text, style=args.style, ass_mode=args.ass_mode,
                    play_res=args.play_res, start_offset_ms=args.start_offset_ms,
                    layer=args.layer, extra_tags=args.extra_tags,
                    linear_tol_px=args.linear_tol_px, fallback_fps=args.fps,
                )
                ass_path.parent.mkdir(parents=True, exist_ok=True)
                ass_path.write_text(ass_res['ass_text'], encoding='utf-8')
                emit_info = {k: v for k, v in ass_res.items() if k != 'ass_text'}
                emit_info['path'] = str(ass_path)
            if out_path is not None:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
                payload = {'output': str(out_path), 'extrapolation': report['extrapolation']}
                if emit_info is not None:
                    payload['emit_ass'] = emit_info
                agent_io.emit_json(payload, compact=args.compact, report_path=out_path)
            else:
                if emit_info is not None:
                    report['emit_ass'] = emit_info
                agent_io.emit_json(report, compact=args.compact)
            return 0

        if args.color_track:
            if not args.frames_dir or not args.roi:
                raise ValueError('--color-track requires --frames-dir and --roi')
            report = color_track_frames(
                frames_dir=args.frames_dir,
                roi=args.roi,
                ring_px=args.ring_px,
                target_tag=args.color_tag,
                fallback_fps=args.fps,
            )
            if out_path is not None:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
                agent_io.emit_json({'output': str(out_path), 'frame_count': report['frame_count']}, compact=args.compact, report_path=out_path)
            else:
                agent_io.emit_json(report, compact=args.compact)
            return 0

        if not args.frames_dir or not args.roi or args.ref_frame is None:
            raise ValueError('--frames-dir, --roi, and --ref-frame are required for tracking')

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
            occlusion_guard=args.occlusion_guard,
            reanchor_onnx=args.reanchor_onnx,
        )
        if args.extrapolate_start > 0 or args.extrapolate_end > 0:
            report = extrapolate_track_report(
                report,
                start_frames=args.extrapolate_start,
                end_frames=args.extrapolate_end,
                max_degree=args.extrapolate_degree,
            )
        if args.override_frames:
            ov_raw = json.loads(Path(args.override_frames).read_text(encoding='utf-8'))
            ov_map = ov_raw.get('frames', ov_raw) if isinstance(ov_raw, dict) else {}
            if isinstance(ov_map, dict):
                by_idx = {int(k): v for k, v in ov_map.items() if str(k).lstrip('-').isdigit() and isinstance(v, dict)}
                for row in report.get('frames', []):
                    fidx = row.get('frame_index_0based')
                    if fidx in by_idx:
                        row.update(by_idx[fidx])
                        row['overridden'] = True
        emit_info = None
        if args.emit_ass:
            ass_path = Path(args.emit_ass).resolve()
            if ass_path.exists() and not args.force:
                raise ValueError(f'ASS output already exists: {ass_path} (use --force to overwrite)')
            ass_res = emit_ass_from_track(
                report,
                text=args.text,
                style=args.style,
                ass_mode=args.ass_mode,
                play_res=args.play_res,
                start_offset_ms=args.start_offset_ms,
                layer=args.layer,
                extra_tags=args.extra_tags,
                linear_tol_px=args.linear_tol_px,
                fallback_fps=args.fps,
            )
            ass_path.parent.mkdir(parents=True, exist_ok=True)
            ass_path.write_text(ass_res['ass_text'], encoding='utf-8')
            emit_info = {k: v for k, v in ass_res.items() if k != 'ass_text'}
            emit_info['path'] = str(ass_path)
        max_n = max(1, int(getattr(args, 'max_items', 20)))
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
            stdout_payload = {
                'output': str(out_path),
                'summary': report['summary'],
                'warnings': report['warnings'],
                'suspect_count': len(report.get('suspect_items', [])),
                'suspect_items': report.get('suspect_items', [])[:max_n],
            }
            if emit_info is not None:
                stdout_payload['emit_ass'] = emit_info
            agent_io.emit_json(stdout_payload, compact=args.compact, max_items=max_n, report_path=out_path)
        else:
            if getattr(args, 'only_suspects', False):
                stdout_payload = {
                    'schema': report['schema'],
                    'summary': report['summary'],
                    'suspect_count': len(report.get('suspect_items', [])),
                    'suspect_items': report.get('suspect_items', [])[:max_n],
                    'warnings': report['warnings'],
                }
            elif agent_io.is_compact(args.compact):
                stdout_payload = dict(report)
                stdout_payload['frames'] = [
                    {k: v for k, v in fr.items() if k not in ('file', 'matrix_ref_to_frame', 'homography_ref_to_frame')}
                    for fr in report.get('frames', [])[:max_n]
                ]
                stdout_payload['suspect_items'] = report.get('suspect_items', [])[:max_n]
            else:
                stdout_payload = report
            if emit_info is not None:
                stdout_payload['emit_ass'] = emit_info
            agent_io.emit_json(stdout_payload, compact=args.compact, max_items=max_n)
        s = report['summary']
        return 3 if (s['diverged'] or s['failed'] or s['needs_review']) else 0
    except (ValueError, OSError, KeyError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
