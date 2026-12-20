#!/usr/bin/env python3
"""Inverse-Forward Motion Engine for ASS Studio (Probe, Curve Fit, and Declarative ASS Compiler).

Provides three core subcommands:
  1. probe: Extract quantitative temporal/spatial/photometric signals from a frame manifest + ROI
            (optionally rectifying surface motion via a motion_fit.py track.json) to detect animation
            cadence (1s/2s/3s), phase boundaries, foreground bbox/centroid evolution, alpha/luminance
            progression, and directional edge spread (blur vs directional motion blur).
  2. fit-curve: Fit normalized timing curves (linear, power/ASS accel, cubic-bezier, spring/overshoot,
            step/hold) to measured property series and output ASS multi-segment \t approximations.
  3. compile: Remotion-style Declarative Motion IR compiler that takes timeline phases, surface track,
            parametric curves, and dual clocks (timeline vs content/lyric onsets) and compiles
            deterministically into native multi-segment \t events or Frame-by-Frame (FBF) ASS events
            without ever restarting \t/\fad per frame.
"""
import argparse
from decimal import Decimal, ROUND_FLOOR
import json
import math
from pathlib import Path
import sys


def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise ValueError('motion_studio requires NumPy in this Python interpreter') from exc
    return np


def _imaging():
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError('motion_studio probe requires Pillow in this Python interpreter') from exc
    return Image


def _path_from(value, parent):
    p = Path(value)
    return p.resolve() if p.is_absolute() else (parent / p).resolve()


def _preflight(output_path, input_paths, force=False):
    out = Path(output_path).resolve()
    protected = {Path(p).resolve() for p in input_paths if p is not None}
    if out in protected:
        raise ValueError(f'Output would overwrite input: {out}')
    if out.exists() and not force:
        raise ValueError(f'Output already exists: {out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _frame_pts_ms(record, ass_offset_ms=0):
    if 'pts_time_text' in record:
        val = Decimal(str(record['pts_time_text'])) * 1000
    elif 'pts_time_s' in record:
        val = Decimal(str(record['pts_time_s'])) * 1000
    elif 'pts_ms' in record:
        val = Decimal(str(record['pts_ms']))
    else:
        val = Decimal(str(record['pts_ms_rounded']))
    if not val.is_finite():
        raise ValueError('PTS must be finite')
    ass_ms = int((val + ass_offset_ms).to_integral_value(rounding=ROUND_FLOOR))
    return float(val), ass_ms


def format_ass_time(ms):
    """Format milliseconds into ASS timestamp H:MM:SS.cc using centisecond floor."""
    if ms < 0:
        ms = 0
    total_cs = int(math.floor(ms / 10.0 + 1e-9))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def format_ass_bgr(rgb):
    """Format [R, G, B] (0..255) into ASS &HBBGGRR&."""
    r, g, b = [max(0, min(255, int(round(v)))) for v in rgb]
    return f'&H{b:02X}{g:02X}{r:02X}&'


def format_ass_alpha(alpha_byte):
    """Format ASS alpha byte (0=opaque, 255=transparent) into &HAA&."""
    a = max(0, min(255, int(round(alpha_byte))))
    return f'&H{a:02X}&'


def _warp_patch_to_ref(img_arr, matrix_ref_to_cur, roi):
    """Sample current frame back into reference ROI coordinates using forward ref->cur projection."""
    np = _numpy()
    x0, y0, x1, y1 = roi
    h, w = y1 - y0, x1 - x0
    ys, xs = np.mgrid[y0:y1, x0:x1]
    ones = np.ones_like(xs, dtype=float)
    ref_pts = np.stack([xs, ys, ones], axis=-1).reshape(-1, 3)
    cur_h = ref_pts @ np.asarray(matrix_ref_to_cur, dtype=float).T
    denom = np.where(np.abs(cur_h[:, 2:3]) < 1e-10, 1e-10, cur_h[:, 2:3])
    cur_xy = cur_h[:, :2] / denom
    cx = np.clip(np.rint(cur_xy[:, 0]).astype(int), 0, img_arr.shape[1] - 1)
    cy = np.clip(np.rint(cur_xy[:, 1]).astype(int), 0, img_arr.shape[0] - 1)
    return img_arr[cy, cx].reshape(h, w, -1)


def probe_frames(manifest_path, roi=None, track_path=None, bg_color=None, fg_threshold=25.0, ass_offset_ms=0):
    np = _numpy()
    Image = _imaging()
    manifest_file = Path(manifest_path).resolve()
    data = json.loads(manifest_file.read_text(encoding='utf-8'))
    records = data.get('frames', [])
    if not records:
        raise ValueError('Frame manifest is empty')

    track_by_frame = {}
    if track_path:
        for f_idx, fr in _load_surface_track_map(track_path).items():
            track_by_frame[f_idx] = fr['matrix_reference_to_current']

    samples = []
    prev_patch = None
    native_size = None
    checked_box = None

    for rec in records:
        frame_idx = int(rec['frame_index_0based'])
        pts_ms, ass_ms = _frame_pts_ms(rec, ass_offset_ms)
        img_path = _path_from(rec['file'], manifest_file.parent)
        with Image.open(img_path) as im:
            rgb = im.convert('RGB')
            if native_size is None:
                native_size = rgb.size
                if roi:
                    x0, y0, x1, y1 = roi
                    if not (0 <= x0 < x1 <= native_size[0] and 0 <= y0 < y1 <= native_size[1]):
                        raise ValueError('ROI must be a valid box inside native frame dimensions')
                    checked_box = (int(x0), int(y0), int(x1), int(y1))
                else:
                    checked_box = (0, 0, native_size[0], native_size[1])
            elif rgb.size != native_size:
                raise ValueError('Mixed frame dimensions in manifest')
            arr = np.asarray(rgb, dtype=float)

        x0, y0, x1, y1 = checked_box
        if frame_idx in track_by_frame:
            patch = _warp_patch_to_ref(arr, track_by_frame[frame_idx], checked_box)
            rectified = True
        else:
            patch = arr[y0:y1, x0:x1]
            rectified = False

        if bg_color is not None:
            bg = np.asarray(bg_color, dtype=float)
        else:
            border_pixels = np.concatenate([
                patch[0, :, :], patch[-1, :, :], patch[:, 0, :], patch[:, -1, :]
            ], axis=0)
            bg = np.median(border_pixels, axis=0)

        diff_from_bg = np.linalg.norm(patch - bg, axis=-1)
        fg_mask = diff_from_bg >= fg_threshold
        fg_count = int(fg_mask.sum())

        if fg_count > 0:
            ys, xs = np.nonzero(fg_mask)
            weights = diff_from_bg[ys, xs]
            w_sum = float(weights.sum())
            cx_local = float((xs * weights).sum() / w_sum)
            cy_local = float((ys * weights).sum() / w_sum)
            bbox_native = [
                int(x0 + xs.min()), int(y0 + ys.min()),
                int(x0 + xs.max() + 1), int(y0 + ys.max() + 1)
            ]
            centroid_native = [round(x0 + cx_local, 3), round(y0 + cy_local, 3)]
            q75 = float(np.percentile(weights, 75))
            core_pixels = patch[ys[weights >= q75], xs[weights >= q75]]
            fg_rgb = [round(float(v), 2) for v in np.median(core_pixels, axis=0)]
            visibility_score = round(float(np.clip(q75 / 128.0, 0.0, 1.0)), 4)
        else:
            bbox_native = None
            centroid_native = None
            fg_rgb = None
            visibility_score = 0.0

        luma = 0.2126 * patch[:, :, 0] + 0.7152 * patch[:, :, 1] + 0.0722 * patch[:, :, 2]
        if luma.shape[1] >= 3 and luma.shape[0] >= 3:
            gx = np.abs(luma[:, 2:] - luma[:, :-2]) * 0.5
            gy = np.abs(luma[2:, :] - luma[:-2, :]) * 0.5
            max_gx = float(np.percentile(gx, 99)) if gx.size else 0.0
            max_gy = float(np.percentile(gy, 99)) if gy.size else 0.0
            luma_range = float(np.percentile(luma, 99) - np.percentile(luma, 1))
            edge_spread_x = round(luma_range / max(max_gx, 1.0), 3) if luma_range > 5.0 else 0.0
            edge_spread_y = round(luma_range / max(max_gy, 1.0), 3) if luma_range > 5.0 else 0.0
        else:
            edge_spread_x, edge_spread_y = 0.0, 0.0

        frame_l1_diff = float(np.abs(patch - prev_patch).mean()) if prev_patch is not None else 0.0
        prev_patch = patch

        samples.append({
            'frame_index_0based': frame_idx,
            'pts_ms': round(pts_ms, 3),
            'ass_time_ms': ass_ms,
            'rectified_to_reference': rectified,
            'frame_l1_diff': round(frame_l1_diff, 4),
            'is_hold_frame': bool(frame_l1_diff < 1.2 and len(samples) > 0),
            'fg_pixel_count': fg_count,
            'bbox_native': bbox_native,
            'centroid_native': centroid_native,
            'fg_rgb_estimate': fg_rgb,
            'bg_rgb_estimate': [round(float(v), 2) for v in bg],
            'visibility_progress': visibility_score,
            'edge_spread_px': {'x': edge_spread_x, 'y': edge_spread_y}
        })

    active_changes = [s['frame_index_0based'] for i, s in enumerate(samples) if i == 0 or not s['is_hold_frame']]
    gaps = [b - a for a, b in zip(active_changes[:-1], active_changes[1:])]
    dominant_step = int(round(float(np.median(gaps)))) if gaps else 1
    cadence_label = f'{dominant_step}s' if dominant_step in (1, 2, 3, 4) else f'irregular(median={dominant_step})'

    return {
        'schema': 'ass-studio.motion-probe.v1',
        'manifest': str(manifest_file),
        'native_size': list(native_size),
        'roi': list(checked_box),
        'estimated_cadence': cadence_label,
        'active_change_frames': active_changes,
        'frames': samples
    }


def _cubic_bezier_eval(u, x1, y1, x2, y2):
    np = _numpy()
    u_arr = np.clip(np.asarray(u, dtype=float), 0.0, 1.0)
    s = u_arr.copy()
    for _ in range(12):
        one_s = 1.0 - s
        bx = 3.0 * one_s * one_s * s * x1 + 3.0 * one_s * s * s * x2 + s * s * s - u_arr
        dbx = 3.0 * one_s * one_s * x1 + 6.0 * one_s * s * (x2 - x1) + 3.0 * s * s * (1.0 - x2)
        s = np.clip(s - bx / np.where(np.abs(dbx) < 1e-8, 1e-8, dbx), 0.0, 1.0)
    one_s = 1.0 - s
    return 3.0 * one_s * one_s * s * y1 + 3.0 * one_s * s * s * y2 + s * s * s


def _spring_eval(u, zeta, omega):
    np = _numpy()
    u_arr = np.clip(np.asarray(u, dtype=float), 0.0, 1.0)
    zeta = float(np.clip(zeta, 0.05, 0.99))
    omega = float(max(1.0, omega))
    wd = omega * math.sqrt(1.0 - zeta * zeta)
    raw = 1.0 - np.exp(-zeta * omega * u_arr) * (
        np.cos(wd * u_arr) + (zeta / math.sqrt(1.0 - zeta * zeta)) * np.sin(wd * u_arr)
    )
    end_val = 1.0 - math.exp(-zeta * omega) * (
        math.cos(wd) + (zeta / math.sqrt(1.0 - zeta * zeta)) * math.sin(wd)
    )
    if abs(end_val) < 1e-6:
        end_val = 1.0
    return raw / end_val


def evaluate_easing(u, easing_spec):
    np = _numpy()
    u_scalar = np.isscalar(u)
    u_arr = np.clip(np.asarray(u, dtype=float), 0.0, 1.0)
    if not easing_spec:
        kind = 'linear'
    elif isinstance(easing_spec, str):
        kind = easing_spec
    else:
        kind = easing_spec.get('type', 'linear')

    if kind == 'linear':
        out = u_arr
    elif kind in ('power', 'accel', 'ease-in'):
        gamma = float(easing_spec.get('gamma', easing_spec.get('accel', 1.0))) if isinstance(easing_spec, dict) else 2.0
        out = np.power(u_arr, max(0.05, gamma))
    elif kind == 'ease-out':
        gamma = float(easing_spec.get('gamma', 2.0)) if isinstance(easing_spec, dict) else 2.0
        out = 1.0 - np.power(1.0 - u_arr, max(0.05, gamma))
    elif kind in ('cubic-bezier', 'ease-in-out'):
        if isinstance(easing_spec, dict) and 'control_points' in easing_spec:
            x1, y1, x2, y2 = [float(v) for v in easing_spec['control_points']]
        else:
            x1, y1, x2, y2 = 0.42, 0.0, 0.58, 1.0
        out = _cubic_bezier_eval(u_arr, x1, y1, x2, y2)
    elif kind == 'spring':
        zeta = float(easing_spec.get('damping_ratio', 0.45)) if isinstance(easing_spec, dict) else 0.45
        omega = float(easing_spec.get('angular_freq', 9.5)) if isinstance(easing_spec, dict) else 9.5
        out = _spring_eval(u_arr, zeta, omega)
    elif kind in ('step', 'hold'):
        steps = int(easing_spec.get('steps', 1)) if isinstance(easing_spec, dict) else 1
        if steps <= 1:
            out = np.where(u_arr >= 1.0, 1.0, 0.0)
        else:
            out = np.floor(u_arr * steps) / float(steps)
            out = np.where(u_arr >= 1.0, 1.0, out)
    else:
        raise ValueError(f'Unsupported easing type: {kind}')
    return float(out) if u_scalar else out


def _find_curve_split_bounds(easing_spec, segments):
    np = _numpy()
    k = max(1, int(segments))
    if k == 1:
        return np.array([0.0, 1.0])
    dense_u = np.linspace(0.0, 1.0, 201)
    dense_v = np.asarray(evaluate_easing(dense_u, easing_spec), dtype=float)
    dv = np.diff(dense_v)
    extrema = []
    for idx in range(1, len(dv)):
        if (dv[idx - 1] > 1e-6 and dv[idx] < -1e-6) or (dv[idx - 1] < -1e-6 and dv[idx] > 1e-6):
            extrema.append(float(dense_u[idx]))
    # Keep up to k-1 most prominent extrema (closest to peak deviation)
    if len(extrema) > k - 1:
        extrema = sorted(extrema[:k - 1])
    bounds = sorted(set([0.0, 1.0] + extrema))
    while len(bounds) < k + 1:
        # Subdivide the widest interval
        gaps = [bounds[i + 1] - bounds[i] for i in range(len(bounds) - 1)]
        widest = int(np.argmax(gaps))
        bounds.insert(widest + 1, 0.5 * (bounds[widest] + bounds[widest + 1]))
    return np.asarray(bounds[:k + 1], dtype=float)


def approximate_curve_as_ass_transforms(t0_ms, t1_ms, v0, v1, easing_spec, segments=1):
    np = _numpy()
    if t1_ms <= t0_ms:
        raise ValueError('Curve end time must be greater than start time')
    k = max(1, int(segments))
    bounds = _find_curve_split_bounds(easing_spec, k)
    local_u = np.linspace(0.0, 1.0, 17)[1:-1]
    accel_grid = np.logspace(-1.0, 1.0, 81)
    result = []
    for i in range(len(bounds) - 1):
        ua, ub = float(bounds[i]), float(bounds[i + 1])
        ta = int(round(t0_ms + ua * (t1_ms - t0_ms)))
        tb = int(round(t0_ms + ub * (t1_ms - t0_ms)))
        va = float(v0 + evaluate_easing(ua, easing_spec) * (v1 - v0))
        vb = float(v0 + evaluate_easing(ub, easing_spec) * (v1 - v0))
        dv = vb - va
        if abs(dv) < 1e-6:
            accel = 1.0
        else:
            sample_u = ua + local_u * (ub - ua)
            sample_v = v0 + np.asarray(evaluate_easing(sample_u, easing_spec), dtype=float) * (v1 - v0)
            target_r = np.clip((sample_v - va) / dv, 0.0, 1.0)
            # Multi-point least-squares fit on log-spaced ASS accel grid
            preds = np.power(local_u[:, None], accel_grid[None, :])
            errs = np.mean((preds - target_r[:, None]) ** 2, axis=0)
            accel = round(float(accel_grid[int(np.argmin(errs))]), 3)
        result.append({
            'segment_index': i,
            'start_ms': ta,
            'end_ms': tb,
            'start_value': round(va, 4),
            'end_value': round(vb, 4),
            'ass_accel': accel
        })
    return result


def fit_curve_series(times_ms, values, max_segments=3):
    np = _numpy()
    t = np.asarray(times_ms, dtype=float)
    y = np.asarray(values, dtype=float)
    if len(t) < 3 or len(t) != len(y):
        raise ValueError('Need at least 3 paired (time_ms, value) observations to fit a curve')
    if not np.all(np.diff(t) > 0):
        raise ValueError('Timestamps must be strictly increasing')

    t0, t1 = float(t[0]), float(t[-1])
    v0, v1 = float(y[0]), float(y[-1])
    span_v = v1 - v0
    if abs(span_v) < 1e-8:
        raise ValueError('Start and end values are identical; split at the peak/extremum first')

    u = (t - t0) / (t1 - t0)
    v_norm = (y - v0) / span_v

    candidates = []
    rmse_lin = float(np.sqrt(np.mean((v_norm - u) ** 2)))
    candidates.append({
        'model': 'linear',
        'easing': {'type': 'linear'},
        'rmse_normalized': round(rmse_lin, 5),
        'complexity_penalty': 0.0,
        'recommended_ass_segments': 1
    })

    gammas = np.logspace(-0.8, 0.8, 81)
    best_gamma, best_power_rmse = 1.0, 999.0
    for g in gammas:
        pred = np.power(u, g)
        err = float(np.sqrt(np.mean((v_norm - pred) ** 2)))
        if err < best_power_rmse:
            best_power_rmse, best_gamma = err, float(g)
    candidates.append({
        'model': 'power',
        'easing': {'type': 'power', 'gamma': round(best_gamma, 3)},
        'rmse_normalized': round(best_power_rmse, 5),
        'complexity_penalty': 0.005,
        'recommended_ass_segments': 1
    })

    has_overshoot = bool(np.any(v_norm > 1.03) or np.any(v_norm < -0.03))
    named_beziers = {
        'easeOutExpo': (0.16, 1.0, 0.3, 1.0),
        'easeOutCubic': (0.33, 1.0, 0.68, 1.0),
        'easeOutQuart': (0.25, 1.0, 0.5, 1.0),
        'easeOutQuint': (0.22, 1.0, 0.36, 1.0),
        'easeInCubic': (0.32, 0.0, 0.67, 0.0),
        'easeInExpo': (0.7, 0.0, 0.84, 0.0),
        'easeInOutCubic': (0.65, 0.0, 0.35, 1.0),
        'easeOutBack': (0.34, 1.56, 0.64, 1.0),
    }
    best_bz, best_bz_rmse, best_bz_name = (0.42, 0.0, 0.58, 1.0), 999.0, None
    for name, pts in named_beziers.items():
        pred = _cubic_bezier_eval(u, *pts)
        err = float(np.sqrt(np.mean((v_norm - pred) ** 2)))
        if err < best_bz_rmse:
            best_bz_rmse, best_bz, best_bz_name = err, pts, name
    for x1 in (0.2, 0.35, 0.5, 0.65, 0.8):
        for y1 in (0.0, 0.15):
            for x2 in (0.2, 0.35, 0.5, 0.65, 0.8):
                for y2 in (0.85, 1.0):
                    pred = _cubic_bezier_eval(u, x1, y1, x2, y2)
                    err = float(np.sqrt(np.mean((v_norm - pred) ** 2)))
                    if err < best_bz_rmse:
                        best_bz_rmse, best_bz, best_bz_name = err, (x1, y1, x2, y2), None
    bz_easing = {'type': 'cubic-bezier', 'control_points': [round(c, 3) for c in best_bz]}
    if best_bz_name:
        bz_easing['preset'] = best_bz_name
    bz_has_overshoot = best_bz[1] > 1.0 or best_bz[3] > 1.0 or best_bz[1] < 0.0 or best_bz[3] < 0.0
    candidates.append({
        'model': 'cubic-bezier',
        'easing': bz_easing,
        'rmse_normalized': round(best_bz_rmse, 5),
        'complexity_penalty': 0.008 if (has_overshoot and bz_has_overshoot) else 0.012,
        'recommended_ass_segments': min(max_segments, 2)
    })

    best_sp, best_sp_rmse = (0.45, 9.0), 999.0
    for zeta in np.linspace(0.2, 0.85, 14):
        for omega in np.linspace(5.0, 16.0, 15):
            pred = _spring_eval(u, zeta, omega)
            err = float(np.sqrt(np.mean((v_norm - pred) ** 2)))
            if err < best_sp_rmse:
                best_sp_rmse, best_sp = err, (float(zeta), float(omega))
    candidates.append({
        'model': 'spring',
        'easing': {
            'type': 'spring',
            'damping_ratio': round(best_sp[0], 3),
            'angular_freq': round(best_sp[1], 3)
        },
        'rmse_normalized': round(best_sp_rmse, 5),
        'complexity_penalty': 0.008 if has_overshoot else 0.03,
        'recommended_ass_segments': min(max_segments, 3)
    })

    scored = sorted(candidates, key=lambda c: c['rmse_normalized'] + c['complexity_penalty'])
    winner = scored[0]
    ass_segments = approximate_curve_as_ass_transforms(
        t0, t1, v0, v1, winner['easing'], segments=winner['recommended_ass_segments']
    )

    return {
        'schema': 'ass-studio.curve-fit.v1',
        'time_range_ms': [t0, t1],
        'value_range': [v0, v1],
        'has_overshoot': has_overshoot,
        'selected_model': winner['model'],
        'selected_easing': winner['easing'],
        'rmse_normalized': winner['rmse_normalized'],
        'ass_transform_segments': ass_segments,
        'all_candidates': scored
    }


def evaluate_keyframes(time_ms, keyframes, default_val=0.0):
    if not keyframes:
        return default_val
    kfs = sorted(keyframes, key=lambda k: float(k['time_ms']))
    if time_ms <= float(kfs[0]['time_ms']):
        return kfs[0]['value']
    if time_ms >= float(kfs[-1]['time_ms']):
        return kfs[-1]['value']
    for a, b in zip(kfs[:-1], kfs[1:]):
        ta, tb = float(a['time_ms']), float(b['time_ms'])
        if ta <= time_ms <= tb:
            u = (time_ms - ta) / max(1e-9, tb - ta)
            w = evaluate_easing(u, b.get('easing'))
            va, vb = a['value'], b['value']
            if isinstance(va, list) and isinstance(vb, list):
                return [float(x + w * (y - x)) for x, y in zip(va, vb)]
            return float(va + w * (vb - va))
    return kfs[-1]['value']


def _load_surface_track_map(track_path):
    if not track_path:
        return {}
    data = json.loads(Path(track_path).resolve().read_text(encoding='utf-8'))
    by_frame = {}
    raw_frames = list(data.get('frames', []))
    for seg in data.get('segments', []):
        raw_frames.extend(seg.get('frames', []))
    for fr in raw_frames:
        mat = fr.get('matrix_reference_to_current') or fr.get('matrix_reference_to_frame')
        if not mat:
            continue
        norm = dict(fr)
        norm['matrix_reference_to_current'] = mat
        if 'similarity_parameters' not in norm and ('scale' in norm or 'rotation_clockwise_deg_y_down' in norm):
            norm['similarity_parameters'] = {
                'scale': float(norm.get('scale', 1.0)),
                'rotation_clockwise_deg_y_down': float(norm.get('rotation_clockwise_deg_y_down', 0.0)),
            }
        by_frame[int(fr['frame_index_0based'])] = norm
    return by_frame


def _apply_matrix_2d(matrix, pt):
    x, y = float(pt[0]), float(pt[1])
    m = matrix
    w = m[2][0] * x + m[2][1] * y + m[2][2]
    if abs(w) < 1e-10:
        w = 1e-10
    return ((m[0][0] * x + m[0][1] * y + m[0][2]) / w,
            (m[1][0] * x + m[1][1] * y + m[1][2]) / w)


def _format_override_tag(prop, val):
    if prop == 'fscx':
        return f'\\fscx{val:.2f}'.rstrip('0').rstrip('.')
    if prop == 'fscy':
        return f'\\fscy{val:.2f}'.rstrip('0').rstrip('.')
    if prop == 'frz':
        return f'\\frz{val:.2f}'.rstrip('0').rstrip('.')
    if prop == 'frx':
        return f'\\frx{val:.2f}'.rstrip('0').rstrip('.')
    if prop == 'fry':
        return f'\\fry{val:.2f}'.rstrip('0').rstrip('.')
    if prop == 'fax':
        return f'\\fax{val:.4f}'.rstrip('0').rstrip('.')
    if prop == 'fay':
        return f'\\fay{val:.4f}'.rstrip('0').rstrip('.')
    if prop == 'blur':
        return f'\\blur{max(0.0, val):.2f}'.rstrip('0').rstrip('.')
    if prop == 'bord':
        return f'\\bord{max(0.0, val):.2f}'.rstrip('0').rstrip('.')
    if prop == 'shad':
        return f'\\shad{max(0.0, val):.2f}'.rstrip('0').rstrip('.')
    if prop == 'fsp':
        return f'\\fsp{val:.2f}'.rstrip('0').rstrip('.')
    if prop == 'alpha':
        return f'\\alpha{format_ass_alpha(val)}'
    if prop in ('1a', '2a', '3a', '4a'):
        return f'\\{prop}{format_ass_alpha(val)}'
    if prop in ('c', '1c', '2c', '3c', '4c'):
        tag = 'c' if prop == 'c' else prop
        return f'\\{tag}{format_ass_bgr(val)}'
    return ''


def compile_declarative_spec(spec_path):
    spec_file = Path(spec_path).resolve()
    spec = json.loads(spec_file.read_text(encoding='utf-8'))

    ass_offset_ms = int(spec.get('ass_time_equals_pts_ms_plus', 0))
    track_map = {}
    if spec.get('surface_track'):
        track_map = _load_surface_track_map(_path_from(spec['surface_track'], spec_file.parent))

    frame_timeline = []
    if spec.get('frames_manifest'):
        fm_path = _path_from(spec['frames_manifest'], spec_file.parent)
        fm_data = json.loads(fm_path.read_text(encoding='utf-8'))
        for r in fm_data.get('frames', []):
            pts_ms, ass_ms = _frame_pts_ms(r, ass_offset_ms)
            frame_timeline.append({
                'frame_index_0based': int(r['frame_index_0based']),
                'pts_ms': pts_ms,
                'ass_time_ms': ass_ms
            })
    elif spec.get('fbf_interval_ms'):
        t_start, t_end, step_ms = spec['fbf_interval_ms']
        idx = 0
        cur = float(t_start)
        while cur < float(t_end) - 1e-6:
            frame_timeline.append({
                'frame_index_0based': idx,
                'pts_ms': cur,
                'ass_time_ms': int(math.floor(cur + ass_offset_ms))
            })
            cur += float(step_ms)
            idx += 1

    clock_violations = []
    content_onsets = spec.get('content_clock_onsets', [])
    for item in content_onsets:
        syl_id = item.get('id', 'unnamed')
        sung_start = float(item['sung_start_ms'])
        settled_by = float(item.get('settled_by_ms', sung_start))
        if settled_by > sung_start + 1e-6:
            clock_violations.append({
                'id': syl_id,
                'settled_by_ms': settled_by,
                'sung_start_ms': sung_start,
                'violation_ms': round(settled_by - sung_start, 2)
            })
    if clock_violations and not spec.get('allow_clock_violation', False):
        raise ValueError(f'Dual-clock invariant violated (intro settles after sung_start): {clock_violations}')

    events_out = []
    components = sorted(spec.get('components', []), key=lambda c: int(c.get('layer', 0)))

    for comp in components:
        comp_id = comp['id']
        layer = int(comp.get('layer', 0))
        style = comp.get('style', 'Default')
        actor = comp.get('actor', '')
        effect = comp.get('effect', f'ass-studio:{comp_id}')
        text = comp.get('text', '')
        an = int(comp.get('alignment', 5))
        base_pos = comp.get('reference_pos', [960.0, 540.0])
        mode = comp.get('compilation_mode', spec.get('compilation_mode', 'native_tags'))
        start_ms = float(comp['start_ms'])
        end_ms = float(comp['end_ms'])
        curves = comp.get('curves', {})
        static_tags = comp.get('static_tags', {})

        if mode == 'baked_fbf':
            if not frame_timeline:
                raise ValueError(f'Component {comp_id} uses baked_fbf but no frames_manifest or fbf_interval_ms was supplied')
            comp_frames = [f for f in frame_timeline if start_ms - 1e-6 <= f['pts_ms'] < end_ms - 1e-6]
            if not comp_frames:
                raise ValueError(f'No frames fall inside [{start_ms}, {end_ms}) for component {comp_id}')

            for idx, fr in enumerate(comp_frames):
                t_cur = fr['pts_ms']
                ev_start = fr['ass_time_ms']
                if idx + 1 < len(comp_frames):
                    ev_end = comp_frames[idx + 1]['ass_time_ms']
                else:
                    ev_end = int(math.floor(end_ms + ass_offset_ms))
                if ev_end <= ev_start:
                    ev_end = ev_start + 10

                dx = evaluate_keyframes(t_cur, curves.get('dx', []), 0.0)
                dy = evaluate_keyframes(t_cur, curves.get('dy', []), 0.0)
                local_pt = [base_pos[0] + dx, base_pos[1] + dy]

                f_idx = fr['frame_index_0based']
                track_scale_x, track_scale_y, track_rot = 1.0, 1.0, 0.0
                if f_idx in track_map:
                    tr_entry = track_map[f_idx]
                    screen_pt = _apply_matrix_2d(tr_entry['matrix_reference_to_current'], local_pt)
                    if tr_entry.get('similarity_parameters'):
                        sp = tr_entry['similarity_parameters']
                        track_scale_x = float(sp.get('scale', 1.0))
                        track_scale_y = float(sp.get('scale', 1.0))
                        track_rot = -float(sp.get('rotation_clockwise_deg_y_down', 0.0))
                else:
                    screen_pt = local_pt

                tags = [f'\\an{an}', f'\\pos({screen_pt[0]:.2f},{screen_pt[1]:.2f})']

                for k, v in static_tags.items():
                    t_str = _format_override_tag(k, v)
                    if t_str:
                        tags.append(t_str)

                fscx = evaluate_keyframes(t_cur, curves.get('fscx', []), static_tags.get('fscx', 100.0)) * track_scale_x
                fscy = evaluate_keyframes(t_cur, curves.get('fscy', []), static_tags.get('fscy', 100.0)) * track_scale_y
                frz = evaluate_keyframes(t_cur, curves.get('frz', []), static_tags.get('frz', 0.0)) + track_rot

                if 'fscx' in curves or abs(fscx - 100.0) > 1e-3:
                    tags.append(_format_override_tag('fscx', fscx))
                if 'fscy' in curves or abs(fscy - 100.0) > 1e-3:
                    tags.append(_format_override_tag('fscy', fscy))
                if 'frz' in curves or abs(frz) > 1e-3:
                    tags.append(_format_override_tag('frz', frz))

                for prop in ('frx', 'fry', 'fax', 'fay', 'blur', 'bord', 'shad', 'fsp',
                             'alpha', '1a', '2a', '3a', '4a', 'c', '1c', '2c', '3c', '4c'):
                    if prop in curves:
                        val = evaluate_keyframes(t_cur, curves[prop], static_tags.get(prop, 0.0))
                        tags.append(_format_override_tag(prop, val))

                tag_block = '{' + ''.join(tags) + '}'
                line_str = (
                    f'Dialogue: {layer},{format_ass_time(ev_start)},{format_ass_time(ev_end)},'
                    f'{style},{actor},0,0,0,{effect},{tag_block}{text}'
                )
                events_out.append({
                    'component_id': comp_id,
                    'frame_index_0based': f_idx,
                    'start_ms': ev_start,
                    'end_ms': ev_end,
                    'ass_line': line_str
                })
        else:
            ev_start = int(math.floor(start_ms + ass_offset_ms))
            ev_end = int(math.floor(end_ms + ass_offset_ms))
            tags = [f'\\an{an}']

            dx_kfs = curves.get('dx', [])
            dy_kfs = curves.get('dy', [])
            p_start = [
                base_pos[0] + evaluate_keyframes(start_ms, dx_kfs, 0.0),
                base_pos[1] + evaluate_keyframes(start_ms, dy_kfs, 0.0),
            ]
            p_end = [
                base_pos[0] + evaluate_keyframes(end_ms, dx_kfs, 0.0),
                base_pos[1] + evaluate_keyframes(end_ms, dy_kfs, 0.0),
            ]
            track_frames_sorted = sorted(
                (fr for fr in track_map.values() if start_ms - 1e-6 <= float(fr.get('pts_ms', start_ms)) <= end_ms + 1e-6),
                key=lambda r: int(r['frame_index_0based'])
            ) if track_map else []
            if not track_frames_sorted and track_map:
                track_frames_sorted = [track_map[k] for k in sorted(track_map)]
            if track_frames_sorted:
                p0_screen = _apply_matrix_2d(track_frames_sorted[0]['matrix_reference_to_current'], p_start)
                p1_screen = _apply_matrix_2d(track_frames_sorted[-1]['matrix_reference_to_current'], p_end)
                if math.hypot(p1_screen[0] - p0_screen[0], p1_screen[1] - p0_screen[1]) > 1e-3 or dx_kfs or dy_kfs:
                    t_m0 = 0
                    t_m1 = max(0, int(round(end_ms - start_ms)))
                    tags.append(f'\\move({p0_screen[0]:.2f},{p0_screen[1]:.2f},{p1_screen[0]:.2f},{p1_screen[1]:.2f},{t_m0},{t_m1})')
                else:
                    tags.append(f'\\pos({p0_screen[0]:.2f},{p0_screen[1]:.2f})')
            elif dx_kfs or dy_kfs:
                all_pos_kfs = dx_kfs + dy_kfs
                t_move_0 = int(round(min(float(k['time_ms']) for k in all_pos_kfs) - start_ms))
                t_move_1 = int(round(max(float(k['time_ms']) for k in all_pos_kfs) - start_ms))
                tags.append(f'\\move({p_start[0]:.2f},{p_start[1]:.2f},{p_end[0]:.2f},{p_end[1]:.2f},{max(0, t_move_0)},{max(0, t_move_1)})')
            else:
                tags.append(f'\\pos({base_pos[0]:.2f},{base_pos[1]:.2f})')

            for k, v in static_tags.items():
                t_str = _format_override_tag(k, v)
                if t_str:
                    tags.append(t_str)

            for prop, kfs in curves.items():
                if prop in ('dx', 'dy') or not kfs:
                    continue
                kfs_sorted = sorted(kfs, key=lambda k: float(k['time_ms']))
                init_val = kfs_sorted[0]['value']
                tags.append(_format_override_tag(prop, init_val))

                for a, b in zip(kfs_sorted[:-1], kfs_sorted[1:]):
                    ta, tb = float(a['time_ms']), float(b['time_ms'])
                    va, vb = a['value'], b['value']
                    easing = b.get('easing', {'type': 'linear'})
                    segs = int(b.get('segments', 2 if isinstance(easing, dict) and easing.get('type') in ('cubic-bezier', 'spring') else 1))
                    if isinstance(va, list):
                        rel_a = max(0, int(round(ta - start_ms)))
                        rel_b = max(0, int(round(tb - start_ms)))
                        tags.append(f'\\t({rel_a},{rel_b},{_format_override_tag(prop, vb)})')
                    else:
                        approx = approximate_curve_as_ass_transforms(ta, tb, float(va), float(vb), easing, segments=segs)
                        for seg in approx:
                            rel_a = max(0, int(round(seg['start_ms'] - start_ms)))
                            rel_b = max(0, int(round(seg['end_ms'] - start_ms)))
                            end_tag = _format_override_tag(prop, seg['end_value'])
                            if abs(seg['ass_accel'] - 1.0) > 1e-2:
                                tags.append(f'\\t({rel_a},{rel_b},{seg["ass_accel"]},{end_tag})')
                            else:
                                tags.append(f'\\t({rel_a},{rel_b},{end_tag})')

            tag_block = '{' + ''.join(tags) + '}'
            line_str = (
                f'Dialogue: {layer},{format_ass_time(ev_start)},{format_ass_time(ev_end)},'
                f'{style},{actor},0,0,0,{effect},{tag_block}{text}'
            )
            events_out.append({
                'component_id': comp_id,
                'frame_index_0based': None,
                'start_ms': ev_start,
                'end_ms': ev_end,
                'ass_line': line_str
            })

    return {
        'schema': 'ass-studio.compiled-motion.v1',
        'spec': str(spec_file),
        'event_count': len(events_out),
        'dual_clock_verified': True,
        'events': events_out
    }



def transform_ass_drawing(drawing_str, matrix_3x3, p_scale=1, precision=2):
    """Project an ASS \\p1..\\p4 vector drawing string through a 3x3 homogeneous matrix."""
    import re
    scale = float(1 << (max(1, int(p_scale)) - 1))
    tokens = re.findall(r"[mnlbspc]|-?\d+(?:\.\d+)?", drawing_str)
    out = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("m", "n", "l", "b", "s", "p", "c"):
            out.append(tok)
            i += 1
            continue
        if i + 1 >= len(tokens):
            raise ValueError("Odd number of coordinates in ASS drawing command")
        x_draw = float(tokens[i]) / scale
        y_draw = float(tokens[i + 1]) / scale
        xp, yp = _apply_matrix_2d(matrix_3x3, (x_draw, y_draw))
        xf = xp * scale
        yf = yp * scale
        fmt = f"{{:.{precision}f}}"
        xs = fmt.format(xf).rstrip("0").rstrip(".") if precision > 0 else str(int(round(xf)))
        ys = fmt.format(yf).rstrip("0").rstrip(".") if precision > 0 else str(int(round(yf)))
        out.extend([xs or "0", ys or "0"])
        i += 2
    return " ".join(out)



# ---------------------------------------------------------------------------
# 4. COMMUNITY AUTOMATION ALGORITHMS (quad-to-ass3d, text-to-shape, clip-gradient)
# ---------------------------------------------------------------------------

def solve_ass_perspective_quad(quad_xy, ref_w=200.0, ref_h=100.0, org_xy=None, camera_dist=312.5):
    r"""Decompose a 4-corner planar quad [TL, TR, BR, BL] into exact native ASS 3D tags
    (\an7, \pos, \org, \fscx, \fscy, \fax, \frx, \fry, \frz) following arch.Perspective / libass math.
    """
    np = _numpy()
    q = np.asarray(quad_xy, dtype=float)
    if q.shape != (4, 2):
        raise ValueError("quad_xy must be 4 corners [[x0,y0], [x1,y1], [x2,y2], [x3,y3]] in order TL, TR, BR, BL")
    if ref_w <= 0 or ref_h <= 0:
        raise ValueError("ref_w and ref_h must be positive")
    if org_xy is None:
        ox, oy = float(q[:, 0].mean()), float(q[:, 1].mean())
    else:
        ox, oy = float(org_xy[0]), float(org_xy[1])

    d = float(camera_dist)
    qr = q - np.array([ox, oy])

    V = np.c_[qr, np.full(4, d)]
    A = np.column_stack([V[1], -V[2], V[3]])
    if abs(np.linalg.det(A)) < 1e-9:
        raise ValueError("Degenerate or non-convex quad; cannot solve 3D perspective plane")
    z1, z2, z3 = np.linalg.solve(A, V[0])
    z_raw = np.array([1.0, z1, z2, z3], dtype=float)
    if np.any(z_raw <= 0.05):
        raise ValueError("Quad crosses camera horizon (z <= 0); use transform-shape FBF instead")

    P_cam = z_raw[:, None] * V
    Eu_raw = P_cam[1] - P_cam[0]
    Ev_raw = P_cam[3] - P_cam[0]
    normal = np.cross(Eu_raw, Ev_raw)
    n_len = float(np.linalg.norm(normal))
    if n_len < 1e-9:
        raise ValueError("Collinear quad edges")
    normal /= n_len

    denom = float(np.dot(normal, P_cam[0]))
    if abs(denom) < 1e-9:
        raise ValueError("Plane passes through camera focal point")
    scale_s = (normal[2] * d) / denom
    z = z_raw * scale_s

    P = np.column_stack([z * qr[:, 0], z * qr[:, 1], (z - 1.0) * d])
    Eu = P[1] - P[0]
    Ev = P[3] - P[0]

    e_x = Eu / float(np.linalg.norm(Eu))
    e_y = np.cross(normal, e_x)
    e_y /= float(np.linalg.norm(e_y))
    R = np.column_stack([e_x, e_y, normal])

    sx = -float(np.clip(R[1, 2], -1.0, 1.0))
    ax = math.asin(sx)
    cx = math.cos(ax)
    if abs(cx) > 1e-6:
        ay = math.atan2(R[0, 2], R[2, 2])
        az = math.atan2(R[1, 0], R[1, 1])
    else:
        ay = 0.0
        az = math.atan2(-R[0, 1], R[0, 0])

    frx = -math.degrees(ax)
    fry = -math.degrees(ay)
    frz = -math.degrees(az)

    p0_local = R.T @ P[0]
    eu_local = R.T @ Eu
    ev_local = R.T @ Ev

    pos_x = ox + float(p0_local[0])
    pos_y = oy + float(p0_local[1])

    sx_scale = float(eu_local[0]) / float(ref_w)
    sy_scale = float(ev_local[1]) / float(ref_h)
    fax = (float(ev_local[0]) / float(ref_h)) / sx_scale if abs(sx_scale) > 1e-9 else 0.0

    tag_str = (
        f"\\an7\\pos({pos_x:.2f},{pos_y:.2f})\\org({ox:.2f},{oy:.2f})"
        f"\\fscx{sx_scale * 100.0:.2f}\\fscy{sy_scale * 100.0:.2f}"
        f"\\fax{fax:.4f}\\frx{frx:.2f}\\fry{fry:.2f}\\frz{frz:.2f}"
    )
    return {
        "schema": "ass-studio.perspective-quad.v1",
        "pos": [round(pos_x, 3), round(pos_y, 3)],
        "org": [round(ox, 3), round(oy, 3)],
        "fscx": round(sx_scale * 100.0, 3),
        "fscy": round(sy_scale * 100.0, 3),
        "fax": round(fax, 5),
        "frx": round(frx, 3),
        "fry": round(fry, 3),
        "frz": round(frz, 3),
        "camera_distance": d,
        "z_plane_residual": round(float(abs(p0_local[2])), 6),
        "ass_tag_block": "{" + tag_str + "}"
    }


def text_to_ass_shape(
    text,
    font_path,
    fontsize=64.0,
    spacing=0.0,
    p_scale=1,
    precision=2,
    kern=False,
    normalize_origin=False,
    anchor="an7",
    shaper="auto",
    language="vi",
    line_spacing=1.22,
    align="center",
):
    """Convert a text string (including Vietnamese diacritics) into an exact ASS \\p1..\\p4 vector drawing
    using fontTools glyph outlines and TrueType quadratic-to-cubic Bezier degree elevation (Yutils / ILL equivalent).

    Optional flags (all backward-compatible when omitted):
      - kern: apply horizontal TrueType `kern` table pair adjustments (default False; always enabled in HarfBuzz GPOS).
      - normalize_origin: shift drawing coords so (xmin, ymin) == (0, 0) and emit `bbox_origin` (in px) and `bbox_size_px`.
      - anchor: 'an7' (default) or 'an5'; updates emitted tag and anchor metadata.
      - shaper: 'auto' (use optional lazy-imported uharfbuzz for OpenType GPOS/GSUB mark anchoring when installed,
        else fall back cleanly to cmap/kern), 'harfbuzz' (require uharfbuzz), or 'cmap' (force legacy path).
      - language: OpenType language tag for HarfBuzz shaping (default: 'vi').
    """
    if anchor not in ("an7", "an5"):
        raise ValueError(f"anchor must be 'an7' or 'an5', got {anchor!r}")
    if shaper not in ("auto", "harfbuzz", "cmap"):
        raise ValueError(f"shaper must be 'auto', 'harfbuzz', or 'cmap', got {shaper!r}")
    try:
        from fontTools.ttLib import TTFont, TTCollection
        from fontTools.pens.basePen import BasePen
    except ImportError as exc:
        raise ValueError("text-to-shape requires fontTools in this Python interpreter") from exc

    import re
    import unicodedata

    fpath = Path(font_path).resolve()
    ttc = None
    if fpath.suffix.casefold() == ".ttc":
        ttc = TTCollection(str(fpath))
        tt = ttc.fonts[0]
    else:
        tt = TTFont(str(fpath))

    shaper_used = "cmap"
    shaper_warnings = []
    hb_mod = None
    if shaper in ("auto", "harfbuzz"):
        try:
            import uharfbuzz as hb_mod  # type: ignore[import-not-found]
        except ImportError as exc:
            if shaper == "harfbuzz":
                if ttc is not None:
                    ttc.close()
                else:
                    tt.close()
                raise ValueError(
                    "uharfbuzz is required for --shaper harfbuzz. Install with: pip install uharfbuzz"
                ) from exc
            shaper_warnings.append("uharfbuzz not installed; fell back to cmap/kern shaping (GPOS mark anchoring unavailable)")

    try:
        gset = tt.getGlyphSet()
        cmap = tt.getBestCmap()
        if not cmap:
            raise ValueError(f"No Unicode cmap table found in font: {fpath}")
        upm = float(tt["head"].unitsPerEm)
        ascender = float(tt["hhea"].ascent) if "hhea" in tt else upm * 0.8
        p_mult = float(1 << (max(1, int(p_scale)) - 1))
        scale = (float(fontsize) / upm) * p_mult
        baseline_y = (ascender / upm) * float(fontsize) * p_mult

        class _AssPen(BasePen):
            def __init__(self, gs, ox, oy):
                super().__init__(gs)
                self.ox = ox
                self.oy = oy
                self.raw_cmds = []
                self._curr = (0.0, 0.0)

            def _pt(self, x, y):
                return (self.ox + x * scale, self.oy - y * scale)

            def _moveTo(self, p0):
                self.raw_cmds.append(("m", [self._pt(p0[0], p0[1])]))
                self._curr = p0

            def _lineTo(self, p1):
                self.raw_cmds.append(("l", [self._pt(p1[0], p1[1])]))
                self._curr = p1

            def _curveToOne(self, p1, p2, p3):
                self.raw_cmds.append(("b", [
                    self._pt(p1[0], p1[1]),
                    self._pt(p2[0], p2[1]),
                    self._pt(p3[0], p3[1]),
                ]))
                self._curr = p3

            def _qCurveToOne(self, p1, p2):
                p0 = self._curr
                c1 = (p0[0] + (2.0 / 3.0) * (p1[0] - p0[0]), p0[1] + (2.0 / 3.0) * (p1[1] - p0[1]))
                c2 = (p2[0] + (2.0 / 3.0) * (p1[0] - p2[0]), p2[1] + (2.0 / 3.0) * (p1[1] - p2[1]))
                self._curveToOne(c1, c2, p2)

            def _closePath(self):
                self.raw_cmds.append(("c", []))

        raw_cmds = []
        missing_chars = []
        lines = re.split(r"\\N|\n", str(text))
        line_step = float(fontsize) * float(line_spacing) * p_mult

        hb_font = None
        glyph_order = None
        if hb_mod is not None:
            blob = hb_mod.Blob.from_file_path(str(fpath))
            face = hb_mod.Face(blob, 0)
            hb_font = hb_mod.Font(face)
            glyph_order = tt.getGlyphOrder()
            shaper_used = "uharfbuzz"

        kern_map = {}
        hmtx = {}
        if hb_mod is None:
            if kern and "kern" in tt:
                for kt in tt["kern"].kernTables:
                    if hasattr(kt, "kernTable"):
                        kern_map.update(kt.kernTable)
            hmtx = tt["hmtx"].metrics if "hmtx" in tt else {}

        line_results = []
        max_line_w = 0.0
        for line_idx, line_str in enumerate(lines):
            cx = 0.0
            ly = baseline_y + float(line_idx) * line_step
            l_cmds = []
            if hb_mod is not None and hb_font is not None:
                norm_line = unicodedata.normalize("NFC", line_str)
                buf = hb_mod.Buffer()
                buf.add_str(norm_line)
                buf.guess_segment_properties()
                if language:
                    buf.language = language
                features = {"kern": True, "liga": True, "mark": True, "mkmk": True}
                hb_mod.shape(hb_font, buf, features)
                for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
                    gid = int(info.codepoint)
                    if gid == 0 or gid >= len(glyph_order):
                        cl = int(info.cluster)
                        if 0 <= cl < len(norm_line):
                            missing_chars.append(norm_line[cl])
                        continue
                    gname = glyph_order[gid]
                    ox = cx + float(pos.x_offset) * scale
                    oy = ly - float(pos.y_offset) * scale
                    pen = _AssPen(gset, ox, oy)
                    gset[gname].draw(pen)
                    if pen.raw_cmds:
                        l_cmds.extend(pen.raw_cmds)
                    adv = float(pos.x_advance) * scale
                    cx += adv + (float(spacing) * p_mult if pos.x_advance > 0 else 0.0)
            else:
                prev_gname = None
                for ch in line_str:
                    cp = ord(ch)
                    if cp not in cmap:
                        missing_chars.append(ch)
                        prev_gname = None
                        continue
                    gname = cmap[cp]
                    if prev_gname is not None and (prev_gname, gname) in kern_map:
                        cx += float(kern_map[(prev_gname, gname)]) * scale
                    pen = _AssPen(gset, cx, ly)
                    gset[gname].draw(pen)
                    if pen.raw_cmds:
                        l_cmds.extend(pen.raw_cmds)
                    adv_units = float(hmtx.get(gname, (upm * 0.5, 0))[0])
                    cx += adv_units * scale + float(spacing) * p_mult
                    prev_gname = gname
            line_results.append((cx, l_cmds))
            if cx > max_line_w:
                max_line_w = cx

        for cx, l_cmds in line_results:
            if len(lines) > 1 and align == "center":
                dx = 0.5 * (max_line_w - cx)
            elif len(lines) > 1 and align == "right":
                dx = max_line_w - cx
            else:
                dx = 0.0
            if abs(dx) > 1e-6:
                for cmd, pts in l_cmds:
                    raw_cmds.append((cmd, [(px + dx, py) for px, py in pts]))
            else:
                raw_cmds.extend(l_cmds)
        cursor_x = max_line_w
    finally:
        if ttc is not None:
            ttc.close()
        else:
            tt.close()

    def _fmt_xy(sx, sy):
        if precision <= 0:
            return f"{int(round(sx))} {int(round(sy))}"
        fmt = f"{{:.{precision}f}}"
        xs = fmt.format(sx).rstrip("0").rstrip(".")
        ys = fmt.format(sy).rstrip("0").rstrip(".")
        return f"{'0' if xs in ('', '-') else xs} {'0' if ys in ('', '-') else ys}"

    shift_x = 0.0
    shift_y = 0.0
    raw_xmin = raw_ymin = raw_xmax = raw_ymax = 0.0
    if normalize_origin:
        all_pts = [pt for _, pts in raw_cmds for pt in pts]
        if all_pts:
            raw_xmin = min(p[0] for p in all_pts)
            raw_ymin = min(p[1] for p in all_pts)
            raw_xmax = max(p[0] for p in all_pts)
            raw_ymax = max(p[1] for p in all_pts)
            shift_x, shift_y = raw_xmin, raw_ymin

    all_cmds = []
    for op, pts in raw_cmds:
        if op == "c":
            all_cmds.append("c")
        else:
            coord_str = " ".join(_fmt_xy(px - shift_x, py - shift_y) for px, py in pts)
            all_cmds.append(f"{op} {coord_str}")

    drawing_str = " ".join(all_cmds)
    result = {
        "schema": "ass-studio.text-to-shape.v1",
        "text": text,
        "font": str(fpath),
        "fontsize": fontsize,
        "p_scale": p_scale,
        "anchor": anchor,
        "shaper_used": shaper_used,
        "advance_width_px": round(cursor_x / p_mult, 3),
        "missing_glyphs": missing_chars,
        "drawing": drawing_str,
        "ass_snippet": f"{{\\{anchor}\\p{p_scale}}}{drawing_str}{{\\p0}}"
    }
    if shaper_warnings:
        result["warnings"] = shaper_warnings
    if normalize_origin:
        result["bbox_origin"] = [round(raw_xmin / p_mult, 4), round(raw_ymin / p_mult, 4)]
        result["bbox_size_px"] = [round((raw_xmax - raw_xmin) / p_mult, 4), round((raw_ymax - raw_ymin) / p_mult, 4)]
    return result


def _srgb8_to_oklab(rgb):
    def _lin(c):
        c = max(0.0, min(1.0, float(c) / 255.0))
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _lin(rgb[0]), _lin(rgb[1]), _lin(rgb[2])
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = math.copysign(abs(l) ** (1.0 / 3.0), l), math.copysign(abs(m) ** (1.0 / 3.0), m), math.copysign(abs(s) ** (1.0 / 3.0), s)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def _oklab_to_srgb8(lab):
    L, a, b = lab
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    b_ = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    def _gam(c):
        c = max(0.0, min(1.0, c))
        return 255.0 * (12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055)
    return [_gam(r), _gam(g), _gam(b_)]


def _mix_rgb_space(c_a, c_b, u, space='srgb'):
    if space == 'srgb':
        return [c_a[k] + u * (c_b[k] - c_a[k]) for k in range(3)]
    la, lb = _srgb8_to_oklab(c_a), _srgb8_to_oklab(c_b)
    if space == 'oklch':
        ca = math.hypot(la[1], la[2])
        cb = math.hypot(lb[1], lb[2])
        # Guard against degenerate hue near neutral axis (prevents rainbow banding on grays)
        if ca >= 0.02 and cb >= 0.02:
            ha, hb = math.atan2(la[2], la[1]), math.atan2(lb[2], lb[1])
            dh = (hb - ha + math.pi) % (2.0 * math.pi) - math.pi
            L = la[0] + u * (lb[0] - la[0])
            C = ca + u * (cb - ca)
            H = ha + u * dh
            return _oklab_to_srgb8((L, C * math.cos(H), C * math.sin(H)))
    if space in ('oklab', 'oklch'):
        return _oklab_to_srgb8((
            la[0] + u * (lb[0] - la[0]),
            la[1] + u * (lb[1] - la[1]),
            la[2] + u * (lb[2] - la[2]),
        ))
    raise ValueError(f'Unsupported gradient color space: {space} (choose srgb, oklab, or oklch)')


def generate_clip_gradient(spec, color_space=None, coalesce=None):
    """Generate rectangular strip-sliced ASS gradient lines (Gradient Everything / Colorize equivalent)
    with optional automatic border/shadow layer separation and optional adjacent same-BGR strip coalescing.
    """
    axis = spec.get("axis", "vertical").lower()
    space = (color_space or spec.get("color_space") or spec.get("space") or "srgb").lower()
    if space not in ("srgb", "oklab", "oklch"):
        raise ValueError(f"Unsupported gradient color space: {space} (choose srgb, oklab, or oklch)")
    x0, y0, x1, y1 = [int(round(float(v))) for v in spec["bounds"]]
    if x1 <= x0 or y1 <= y0:
        raise ValueError("Gradient bounds [x0, y0, x1, y1] must have x1 > x0 and y1 > y0")
    step_px = max(1, int(spec.get("step_px", 2)))
    accel = float(spec.get("accel", 1.0))
    colors = spec.get("colors_rgb", [[255, 255, 255], [0, 0, 0]])
    if len(colors) < 2:
        raise ValueError("colors_rgb must contain at least 2 RGB stops")

    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    start_str = format_ass_time(float(spec.get("start_ms", 0)))
    end_str = format_ass_time(float(spec.get("end_ms", 5000)))
    pos = spec.get("pos", [x0, y0])
    an = int(spec.get("alignment", 7))
    text = spec.get("text", "")
    extra_tags = spec.get("extra_tags", "")
    separate_border = bool(spec.get("separate_border_layer", False))
    do_coalesce = bool(spec.get("coalesce", False)) if coalesce is None else bool(coalesce)

    lines_out = []
    fill_layer = layer
    if separate_border:
        # Emit a single unclipped border/shadow underlay with transparent fill (\1a&HFF&)
        bg_tags = f"{{\\an{an}\\pos({pos[0]},{pos[1]})\\1a&HFF&{extra_tags}}}"
        lines_out.append(
            f"Dialogue: {layer},{start_str},{end_str},{style},,0,0,0,ass-studio:grad-border,{bg_tags}{text}"
        )
        fill_layer = layer + 1

    span = (y1 - y0) if axis == "vertical" else (x1 - x0)
    raw_strips = []
    cur = 0
    while cur < span:
        nxt = min(span, cur + step_px)
        u_linear = ((cur + nxt) * 0.5) / float(span)
        u = math.pow(max(0.0, min(1.0, u_linear)), max(0.05, accel))
        # Multi-stop interpolation
        scaled_u = u * (len(colors) - 1)
        seg_idx = min(len(colors) - 2, int(math.floor(scaled_u)))
        local_u = scaled_u - seg_idx
        c_a, c_b = colors[seg_idx], colors[seg_idx + 1]
        rgb = _mix_rgb_space(c_a, c_b, local_u, space=space)
        bgr_tag = format_ass_bgr(rgb)

        if axis == "vertical":
            clip_box = [x0, y0 + cur, x1, y0 + nxt]
        else:
            clip_box = [x0 + cur, y0, x0 + nxt, y1]

        raw_strips.append({"clip": clip_box, "rgb": [round(v, 1) for v in rgb], "ass_bgr": bgr_tag})
        cur = nxt

    if do_coalesce and raw_strips:
        strips = [dict(raw_strips[0], clip=list(raw_strips[0]["clip"]))]
        for st in raw_strips[1:]:
            prev = strips[-1]
            if st["ass_bgr"] == prev["ass_bgr"]:
                if axis == "vertical":
                    prev["clip"][3] = st["clip"][3]
                else:
                    prev["clip"][2] = st["clip"][2]
            else:
                strips.append(dict(st, clip=list(st["clip"])))
    else:
        strips = raw_strips

    border_suppression = "\\bord0\\shad0" if separate_border else ""
    for st in strips:
        clip_box = st["clip"]
        bgr_tag = st["ass_bgr"]
        tag_str = (
            f"{{\\an{an}\\pos({pos[0]},{pos[1]}){border_suppression}"
            f"\\1c{bgr_tag}\\clip({clip_box[0]},{clip_box[1]},{clip_box[2]},{clip_box[3]}){extra_tags}}}"
        )
        line = f"Dialogue: {fill_layer},{start_str},{end_str},{style},,0,0,0,ass-studio:grad-strip,{tag_str}{text}"
        lines_out.append(line)

    result = {
        "schema": "ass-studio.clip-gradient.v1",
        "axis": axis,
        "color_space": space,
        "strip_count": len(strips),
        "total_events": len(lines_out),
        "separate_border_layer": separate_border,
        "coalesced": do_coalesce,
        "raw_strip_count": len(raw_strips),
        "coalesced_strips_removed": len(raw_strips) - len(strips),
        "lines": lines_out
    }
    return result



# ---------------------------------------------------------------------------
# 5. ADVANCED MOTION & TRANSFORM ENGINES
# (Extrapolate Tracking, Wobble/Jitter, Wave, Path Following, Envelope Warping)
# ---------------------------------------------------------------------------

def extrapolate_tracking_series(frames, values, count_extra, direction="end", max_degree=4, circular_center=None):
    """Extrapolate motion tracking values (PhosCity Extrapolate Tracking equivalent)
    using polynomial regression with leave-one-out cross validation or polar extrapolation.
    """
    np = _numpy()
    fr = np.asarray(frames, dtype=float)
    val = np.asarray(values, dtype=float)
    if len(fr) < 3 or len(fr) != len(val):
        raise ValueError("Need at least 3 paired (frame, value) observations to extrapolate")
    n_extra = max(1, int(count_extra))
    step = float(np.median(np.diff(fr))) if len(fr) > 1 else 1.0

    if direction == "start":
        target_frames = np.array([fr[0] - (n_extra - i) * step for i in range(n_extra)])
    else:
        target_frames = np.array([fr[-1] + (i + 1) * step for i in range(n_extra)])

    deg_limit = min(max_degree, len(fr) - 2)
    if deg_limit < 1:
        deg_limit = 1

    best_deg, best_score = 1, 999999.0
    for deg in range(1, deg_limit + 1):
        errors = []
        for fold in range(len(fr)):
            train_idx = [i for i in range(len(fr)) if i != fold]
            try:
                poly = np.polyfit(fr[train_idx], val[train_idx], deg)
                pred = np.polyval(poly, fr[fold])
                errors.append(float((pred - val[fold]) ** 2))
            except (np.linalg.LinAlgError, ValueError):
                continue
        if errors:
            score = float(np.mean(errors))
            if best_score < 1e-8:
                break
            if score < best_score * 0.95:
                best_score, best_deg = score, deg

    poly_final = np.polyfit(fr, val, best_deg)
    extrapolated_vals = np.polyval(poly_final, target_frames)

    return {
        "direction": direction,
        "selected_polynomial_degree": best_deg,
        "cross_validation_mse": round(best_score, 5),
        "target_frames": [round(float(f), 2) for f in target_frames],
        "extrapolated_values": [round(float(v), 3) for v in extrapolated_vals]
    }


def _deterministic_phase(seed, channel, octave):
    import hashlib
    digest = hashlib.sha256(f"{seed}:{channel}:{octave}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return val * 2.0 * math.pi


def _smooth_wiggle_1d(t_s, freq_hz, seed, channel):
    # Frame-addressable multi-octave harmonic sum (pure f(seed, channel, t_s), zero stateful RNG drift)
    octaves = ((1.0, 0.55), (2.0, 0.30), (3.0, 0.15))
    total = 0.0
    for idx, (mult, weight) in enumerate(octaves):
        ph = _deterministic_phase(seed, channel, idx)
        total += weight * math.sin(2.0 * math.pi * freq_hz * mult * t_s + ph)
    return total


def generate_wobble_animation(spec):
    """Generate organic shake, harmonic oscillation, or arrival-anchored inertial overshoot
    as per-frame records.
    """
    mode = spec.get("mode", "damped_harmonic")
    total_frames = max(1, int(spec.get("frames", 24)))
    start_frame = int(spec.get("start_frame", 0))
    fps = float(spec.get("fps", 24.0))
    base_pos = [float(v) for v in spec.get("pos", [960.0, 540.0])]
    amp_x = float(spec.get("amplitude_x", 12.0))
    amp_y = float(spec.get("amplitude_y", 8.0))
    amp_rot = float(spec.get("amplitude_rot_deg", 5.0))
    freq_hz = float(spec.get("freq_hz", 4.0))
    decay = float(spec.get("decay", 2.0))
    seed = int(spec.get("seed", 42))
    loop_period_s = spec.get("loop_period_s")
    if loop_period_s is not None:
        period = float(loop_period_s)
        if period <= 0:
            raise ValueError("loop_period_s must be positive")
        freq_hz = max(1, round(freq_hz * period)) / period
    from_ms = float(spec.get("from_ms", 0.0))
    vel_x = float(spec.get("velocity_x", amp_x * 2.0 * math.pi * max(freq_hz, 1e-6)))
    vel_y = float(spec.get("velocity_y", amp_y * 2.0 * math.pi * max(freq_hz, 1e-6)))
    vel_rot = float(spec.get("velocity_rot_deg", amp_rot * 2.0 * math.pi * max(freq_hz, 1e-6)))

    records = []
    omega = 2.0 * math.pi * freq_hz

    for offset_idx in range(total_frames):
        f_idx = start_frame + offset_idx
        t_s = f_idx / fps
        env = 1.0 if loop_period_s is not None and mode == "camera_shake" else math.exp(-decay * t_s)
        if mode == "damped_harmonic":
            dx = amp_x * env * math.sin(omega * t_s)
            dy = amp_y * env * math.cos(omega * t_s * (1.0 if loop_period_s is not None else 1.3))
            drot = amp_rot * env * math.sin(omega * t_s * (1.0 if loop_period_s is not None else 0.8))
        elif mode == "camera_shake":
            dx = amp_x * env * _smooth_wiggle_1d(t_s, freq_hz, seed, "x")
            dy = amp_y * env * _smooth_wiggle_1d(t_s, freq_hz, seed, "y")
            drot = amp_rot * env * _smooth_wiggle_1d(t_s, freq_hz, seed, "rot")
        elif mode == "inertial_overshoot":
            dt = t_s - (from_ms / 1000.0)
            if dt <= 0.0 or omega <= 1e-9:
                dx = dy = drot = 0.0
            else:
                # A = 1 / (2*pi*f) [seconds] guarantees C1 velocity continuity: d/dt(offset)(0+) == velocity
                scale_s = math.exp(-decay * dt) * math.sin(omega * dt) / omega
                dx = vel_x * scale_s
                dy = vel_y * scale_s
                drot = vel_rot * scale_s
        else:
            raise ValueError(f"Unsupported wobble mode: {mode}")

        cur_pos = [round(base_pos[0] + dx, 2), round(base_pos[1] + dy, 2)]
        records.append({
            "frame_index": f_idx,
            "time_s": round(t_s, 4),
            "pos": cur_pos,
            "frz": round(drot, 2),
            "ass_tag_snippet": f"\\pos({cur_pos[0]},{cur_pos[1]})\\frz{drot:.2f}"
        })

    return {
        "schema": "ass-studio.wobble.v1",
        "mode": mode,
        "freq_hz": round(freq_hz, 6),
        "frames": records
    }


def generate_wave_characters(spec):
    """Generate traveling sinusoidal wave motion across text characters (PhosCity Wave equivalent)
    with automatic tangential rotation (\frz) matching the instantaneous wave slope.
    """
    text = spec["text"]
    base_pos = [float(v) for v in spec.get("pos", [400.0, 500.0])]
    amp_y = float(spec.get("amplitude_y", 16.0))
    wavelength_px = float(spec.get("wavelength_px", 240.0))
    freq_hz = float(spec.get("freq_hz", 2.0))
    time_s = float(spec.get("time_s", 0.0))
    char_advance_px = float(spec.get("char_advance_px", 36.0))
    an = int(spec.get("alignment", 5))

    k = (2.0 * math.pi) / max(1.0, wavelength_px)
    omega = 2.0 * math.pi * freq_hz
    chars_out = []

    for idx, ch in enumerate(text):
        x_char = base_pos[0] + idx * char_advance_px
        phase = k * (idx * char_advance_px) - omega * time_s
        y_char = base_pos[1] + amp_y * math.sin(phase)
        slope = amp_y * k * math.cos(phase)
        frz_deg = math.degrees(math.atan2(slope, 1.0))
        chars_out.append({
            "char": ch,
            "char_index": idx,
            "pos": [round(x_char, 2), round(y_char, 2)],
            "frz": round(frz_deg, 2),
            "ass_tag_block": f"{{\\an{an}\\pos({x_char:.2f},{y_char:.2f})\\frz{frz_deg:.2f}}}"
        })

    return {
        "schema": "ass-studio.wave.v1",
        "text": text,
        "time_s": time_s,
        "characters": chars_out
    }


def parse_ass_drawing_commands(drawing_str):
    """Parse an ASS drawing string into structured contours of commands."""
    import re
    tokens = re.findall(r"[mnlbspc]|-?\d+(?:\.\d+)?", drawing_str)
    commands = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("m", "n", "l"):
            if i + 2 >= len(tokens):
                break
            commands.append({"cmd": tok, "pts": [[float(tokens[i + 1]), float(tokens[i + 2])]]})
            i += 3
        elif tok == "b":
            if i + 6 >= len(tokens):
                break
            commands.append({"cmd": "b", "pts": [
                [float(tokens[i + 1]), float(tokens[i + 2])],
                [float(tokens[i + 3]), float(tokens[i + 4])],
                [float(tokens[i + 5]), float(tokens[i + 6])]
            ]})
            i += 7
        elif tok in ("s", "p", "c"):
            commands.append({"cmd": tok, "pts": []})
            i += 1
        else:
            i += 1
    return commands


def _expand_drawing_commands(drawing_str):
    import re
    tokens = re.findall(r"[mnlbspc]|-?\d+(?:\.\d+)?", drawing_str)
    commands = []
    i = 0
    active_cmd = None
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("m", "n", "l", "b", "s", "p", "c"):
            active_cmd = tok
            i += 1
            if tok in ("s", "p", "c"):
                commands.append({"cmd": tok, "pts": []})
            continue
        if active_cmd in ("m", "n", "l"):
            if i + 1 >= len(tokens):
                break
            commands.append({"cmd": active_cmd, "pts": [[float(tokens[i]), float(tokens[i + 1])]]})
            i += 2
            if active_cmd in ("m", "n"):
                active_cmd = "l"
        elif active_cmd == "b":
            if i + 5 >= len(tokens):
                break
            commands.append({"cmd": "b", "pts": [
                [float(tokens[i]), float(tokens[i + 1])],
                [float(tokens[i + 2]), float(tokens[i + 3])],
                [float(tokens[i + 4]), float(tokens[i + 5])],
            ]})
            i += 6
        else:
            i += 1
    return commands


def evaluate_spline_path(path_drawing_str, samples_count=100):
    """Build an arc-length parameterized table from an ASS vector path for spline path following.
    Respects samples_count, expands implicit repeated l/b commands, and splits multiple m subpaths.
    """
    np = _numpy()
    steps = max(2, int(samples_count))
    cmds = _expand_drawing_commands(path_drawing_str)
    subpaths = []
    curr = None
    cur_poly = []
    cur_tang = []

    def _flush():
        if not cur_poly:
            return
        poly = np.array(cur_poly, dtype=float)
        tang = np.array(cur_tang, dtype=float)
        if len(poly) >= 2:
            diffs = np.diff(poly, axis=0)
            seg_lens = np.linalg.norm(diffs, axis=1)
            cum_lens = np.r_[0.0, np.cumsum(seg_lens)]
            if np.linalg.norm(tang[0]) <= 1e-9 or (len(cur_poly) > 1 and np.allclose(tang[0], [1.0, 0.0])):
                d0 = poly[1] - poly[0]
                if np.linalg.norm(d0) > 1e-9:
                    tang[0] = d0
        else:
            cum_lens = np.array([0.0], dtype=float)
        subpaths.append({
            "polyline": poly,
            "tangents": tang,
            "cum_lens": cum_lens,
            "total_length": float(cum_lens[-1]) if len(cum_lens) else 0.0,
        })

    for c in cmds:
        if c["cmd"] in ("m", "n"):
            _flush()
            curr = np.array(c["pts"][0], dtype=float)
            cur_poly = [curr.copy()]
            cur_tang = [np.array([1.0, 0.0], dtype=float)]
        elif c["cmd"] == "l":
            p_next = np.array(c["pts"][0], dtype=float)
            if curr is None:
                curr = p_next.copy()
                cur_poly = [curr.copy()]
                cur_tang = [np.array([1.0, 0.0], dtype=float)]
                continue
            tang = p_next - curr
            cur_poly.append(p_next.copy())
            cur_tang.append(tang.copy())
            curr = p_next.copy()
        elif c["cmd"] == "b":
            p0 = curr.copy() if curr is not None else np.array([0.0, 0.0], dtype=float)
            p1 = np.array(c["pts"][0], dtype=float)
            p2 = np.array(c["pts"][1], dtype=float)
            p3 = np.array(c["pts"][2], dtype=float)
            for t in np.linspace(1.0 / steps, 1.0, steps):
                pt = (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3
                deriv = 3 * (1 - t) ** 2 * (p1 - p0) + 6 * (1 - t) * t * (p2 - p1) + 3 * t ** 2 * (p3 - p2)
                cur_poly.append(pt)
                cur_tang.append(deriv)
            curr = p3.copy()
    _flush()

    if not subpaths:
        empty = np.zeros((0, 2), dtype=float)
        return {
            "polyline": empty,
            "tangents": empty,
            "cum_lens": np.zeros((0,), dtype=float),
            "total_length": 0.0,
            "subpath_count": 0,
            "subpaths": [],
        }

    primary = subpaths[0]
    return {
        "polyline": primary["polyline"],
        "tangents": primary["tangents"],
        "cum_lens": primary["cum_lens"],
        "total_length": primary["total_length"],
        "subpath_count": len(subpaths),
        "subpaths": subpaths,
    }


def sample_path_at_distance(path_data, distance_px):
    """Sample position [x, y] and tangential angle (\\frz) at an exact arc-length distance."""
    np = _numpy()
    poly = path_data["polyline"]
    tangents = path_data["tangents"]
    cum = path_data["cum_lens"]
    total = path_data["total_length"]
    if total <= 1e-6:
        return [0.0, 0.0], 0.0

    d = float(np.clip(distance_px, 0.0, total))
    idx = int(np.searchsorted(cum, d))
    if idx <= 0:
        pt = poly[0]
        tangent = tangents[0]
    elif idx >= len(cum):
        pt = poly[-1]
        tangent = tangents[-1]
    else:
        d0, d1 = cum[idx - 1], cum[idx]
        u = (d - d0) / max(1e-9, d1 - d0)
        pt = poly[idx - 1] + u * (poly[idx] - poly[idx - 1])
        tangent = (1.0 - u) * tangents[idx - 1] + u * tangents[idx]

    frz = math.degrees(math.atan2(float(tangent[1]), float(tangent[0])))
    return [round(float(pt[0]), 2), round(float(pt[1]), 2)], round(frz, 2)


def animate_along_path(spec):
    """Animate an object or text sequence along an ASS vector spline path with auto-aligned \\frz."""
    path_str = spec["path"]
    path_data = evaluate_spline_path(path_str)
    total_len = path_data["total_length"]
    keyframes = spec.get("keyframes", [{"time_ms": 0, "progress": 0.0}, {"time_ms": 2000, "progress": 1.0}])
    times_ms = spec.get("sample_times_ms", [int(k["time_ms"]) for k in keyframes])

    frames_out = []
    for t_ms in times_ms:
        u_prog = float(evaluate_keyframes(t_ms, [{"time_ms": k["time_ms"], "value": k["progress"], "easing": k.get("easing")} for k in keyframes]))
        dist = u_prog * total_len
        pos, frz = sample_path_at_distance(path_data, dist)
        frames_out.append({
            "time_ms": t_ms,
            "progress": round(u_prog, 4),
            "distance_px": round(dist, 2),
            "pos": pos,
            "frz": frz,
            "ass_tag_snippet": f"\\pos({pos[0]},{pos[1]})\\frz{frz:.2f}"
        })

    return {
        "schema": "ass-studio.path-motion.v1",
        "total_path_length_px": round(total_len, 2),
        "trajectory": frames_out
    }


def _subdivide_cubic_adaptive(p0, c1, c2, p3, warp_fn, scale, max_curve_err, depth, max_depth, budget_counter, max_total_cmds):
    """Recursively bisect cubic Bezier (in native px) when warped curve deviates > max_curve_err at t={0.25,0.5,0.75}."""
    import numpy as _np
    if budget_counter[0] >= max_total_cmds:
        return [{"cmd": "b", "pts": [(c1 * scale).tolist(), (c2 * scale).tolist(), (p3 * scale).tolist()]}]
    wp0 = _np.asarray(warp_fn(p0), dtype=float)
    wc1 = _np.asarray(warp_fn(c1), dtype=float)
    wc2 = _np.asarray(warp_fn(c2), dtype=float)
    wp3 = _np.asarray(warp_fn(p3), dtype=float)
    err = 0.0
    for t in (0.25, 0.5, 0.75):
        mt = 1.0 - t
        b0, b1, b2, b3 = mt ** 3, 3.0 * mt * mt * t, 3.0 * mt * t * t, t ** 3
        pt_src = b0 * p0 + b1 * c1 + b2 * c2 + b3 * p3
        pt_bez = b0 * wp0 + b1 * wc1 + b2 * wc2 + b3 * wp3
        pt_act = _np.asarray(warp_fn(pt_src), dtype=float)
        err = max(err, float(_np.linalg.norm(pt_act - pt_bez)))
    if err > max_curve_err and depth < max_depth and budget_counter[0] + 1 <= max_total_cmds:
        budget_counter[0] += 1  # reserve net +1 command before recursing
        q0 = 0.5 * (p0 + c1)
        q1 = 0.5 * (c1 + c2)
        q2 = 0.5 * (c2 + p3)
        r0 = 0.5 * (q0 + q1)
        r1 = 0.5 * (q1 + q2)
        mid = 0.5 * (r0 + r1)
        left = _subdivide_cubic_adaptive(p0, q0, r0, mid, warp_fn, scale, max_curve_err, depth + 1, max_depth, budget_counter, max_total_cmds)
        right = _subdivide_cubic_adaptive(mid, r1, q2, p3, warp_fn, scale, max_curve_err, depth + 1, max_depth, budget_counter, max_total_cmds)
        return left + right
    return [{"cmd": "b", "pts": [(c1 * scale).tolist(), (c2 * scale).tolist(), (p3 * scale).tolist()]}]


def subdivide_ass_drawing(drawing_str, warp_fn, *, max_curve_err=0.5, max_depth=5, p_scale=1, max_total_cmds=4000):
    """Expand implicit ASS drawing chains and adaptively subdivide l/b segments under warp_fn."""
    np = _numpy()
    scale = float(1 << (max(1, int(p_scale)) - 1))
    cmds = _expand_drawing_commands(drawing_str)
    out = []
    curr = None
    sub_start = None
    err_thresh = max(0.05, float(max_curve_err))
    cmd_cap = max(len(cmds), int(max_total_cmds))
    budget_counter = [len(cmds)]

    def _emit_line_or_curve(p0, p1):
        w0 = np.asarray(warp_fn(p0), dtype=float)
        w1 = np.asarray(warp_fn(p1), dtype=float)
        dev = 0.0
        for t in (0.25, 0.5, 0.75):
            pt = (1.0 - t) * p0 + t * p1
            wt_chord = (1.0 - t) * w0 + t * w1
            wt_act = np.asarray(warp_fn(pt), dtype=float)
            dev = max(dev, float(np.linalg.norm(wt_act - wt_chord)))
        if dev <= err_thresh or max_depth <= 0:
            return [{"cmd": "l", "pts": [(p1 * scale).tolist()]}]
        c1 = p0 + (p1 - p0) / 3.0
        c2 = p0 + (2.0 * (p1 - p0)) / 3.0
        return _subdivide_cubic_adaptive(p0, c1, c2, p1, warp_fn, scale, err_thresh, 0, max_depth, budget_counter, cmd_cap)

    for c in cmds:
        kind = c["cmd"]
        if kind in ("m", "n"):
            pt = np.asarray(c["pts"][0], dtype=float) / scale
            curr = pt.copy()
            sub_start = pt.copy()
            out.append({"cmd": kind, "pts": [(pt * scale).tolist()]})
        elif kind == "l":
            p1 = np.asarray(c["pts"][0], dtype=float) / scale
            if curr is None:
                curr = p1.copy()
                sub_start = p1.copy()
                out.append({"cmd": "m", "pts": [(p1 * scale).tolist()]})
                continue
            out.extend(_emit_line_or_curve(curr, p1))
            curr = p1
        elif kind == "b":
            pts_px = [np.asarray(pt, dtype=float) / scale for pt in c["pts"]]
            if curr is None:
                curr = pts_px[-1].copy()
                out.append({"cmd": "b", "pts": [(pt * scale).tolist() for pt in pts_px]})
                continue
            out.extend(_subdivide_cubic_adaptive(curr, pts_px[0], pts_px[1], pts_px[2], warp_fn, scale, err_thresh, 0, max_depth, budget_counter, cmd_cap))
            curr = pts_px[2]
        elif kind == "c":
            if curr is not None and sub_start is not None and float(np.linalg.norm(curr - sub_start)) > 1e-6 and budget_counter[0] + 1 <= cmd_cap:
                budget_counter[0] += 1
                closing = _emit_line_or_curve(curr, sub_start)
                if len(closing) > 1 or closing[0]["cmd"] == "b":
                    out.extend(closing)
                else:
                    budget_counter[0] -= 1
                curr = sub_start.copy()
            out.append({"cmd": "c", "pts": []})
        else:
            out.append({"cmd": kind, "pts": []})
    return out


def _format_drawing_commands(cmds, precision=2):
    fmt = f"{{:.{precision}f}}"
    def _f(v):
        return fmt.format(float(v)).rstrip("0").rstrip(".") or "0"
    tokens = []
    for c in cmds:
        tokens.append(c["cmd"])
        for pt in c["pts"]:
            tokens.append(f"{_f(pt[0])} {_f(pt[1])}")
    return " ".join(tokens)


def deform_drawing_envelope(drawing_str, grid_4x4, p_scale=1, precision=2, *, max_curve_err=0.5, max_depth=5, subdivide=True):
    """Deform an ASS \\p1..\\p4 vector drawing using a 4x4 bicubic Bezier / Coons patch mesh
    (ILL.EnvelopeDistort / Shapery equivalent) with expanded command chains and adaptive subdivision.
    """
    np = _numpy()
    grid = np.asarray(grid_4x4, dtype=float)
    if grid.shape != (4, 4, 2):
        raise ValueError("grid_4x4 must have shape (4, 4, 2) defining 16 control points")

    scale = float(1 << (max(1, int(p_scale)) - 1))
    cmds = _expand_drawing_commands(drawing_str)
    all_coords = [pt for c in cmds for pt in c["pts"]]
    if not all_coords:
        return drawing_str
    coords_arr = np.array(all_coords, dtype=float) / scale
    min_x, min_y = coords_arr[:, 0].min(), coords_arr[:, 1].min()
    max_x, max_y = coords_arr[:, 0].max(), coords_arr[:, 1].max()
    span_x = max(1e-6, max_x - min_x)
    span_y = max(1e-6, max_y - min_y)

    def _bernstein_3(t_val):
        t = float(np.clip(t_val, 0.0, 1.0))
        return np.array([(1 - t)**3, 3 * (1 - t)**2 * t, 3 * (1 - t) * t**2, t**3])

    def _warp_px(pt_px):
        u = (pt_px[0] - min_x) / span_x
        v = (pt_px[1] - min_y) / span_y
        bu = _bernstein_3(u)
        bv = _bernstein_3(v)
        return np.einsum("i,j,ijk->k", bu, bv, grid)

    if subdivide:
        cmds = subdivide_ass_drawing(drawing_str, _warp_px, max_curve_err=max_curve_err, max_depth=max_depth, p_scale=p_scale)

    warped_cmds = []
    for c in cmds:
        new_pts = [(_warp_px(np.asarray(pt, dtype=float) / scale) * scale).tolist() for pt in c["pts"]]
        warped_cmds.append({"cmd": c["cmd"], "pts": new_pts})
    return _format_drawing_commands(warped_cmds, precision=precision)


def fit_tps_warp(src_pts, dst_pts, *, visibility=None, smoothing=0.0):
    """Fit 2D Thin-Plate Spline warp mapping src_pts (N,2) -> dst_pts (N,2).

    Uses scipy.interpolate.RBFInterpolator if available, else pure-NumPy TPS linear solver.
    """
    np = _numpy()
    src = np.asarray(src_pts, dtype=float)
    dst = np.asarray(dst_pts, dtype=float)
    if src.ndim != 2 or dst.ndim != 2 or src.shape != dst.shape or src.shape[1] != 2:
        raise ValueError("src_pts and dst_pts must have identical shape (N, 2)")
    if len(src) < 4:
        raise ValueError(f"TPS warp requires at least 4 control points (got {len(src)})")

    fallback_used = False
    if visibility is not None:
        vis = np.asarray(visibility, dtype=float)
        if len(vis) != len(src):
            raise ValueError("visibility length must match src_pts length")
        mask = vis >= 0.5
        if int(mask.sum()) >= 4:
            src_fit, dst_fit = src[mask], dst[mask]
        else:
            src_fit, dst_fit = src, dst
            fallback_used = True
    else:
        src_fit, dst_fit = src, dst

    # Deduplicate near-coincident source points (< 1e-4 px) by averaging destination coords
    # to prevent Singular matrix crashes in RBFInterpolator when smoothing == 0.
    uniq_src, uniq_dst = [], []
    for sp, dp in zip(src_fit, dst_fit):
        merged_idx = None
        for ui, usp in enumerate(uniq_src):
            if float(np.hypot(sp[0] - usp[0], sp[1] - usp[1])) < 1e-4:
                merged_idx = ui
                break
        if merged_idx is None:
            uniq_src.append([float(sp[0]), float(sp[1])])
            uniq_dst.append([[float(dp[0]), float(dp[1])]])
        else:
            uniq_dst[merged_idx].append([float(dp[0]), float(dp[1])])
    src_fit = np.asarray(uniq_src, dtype=float)
    dst_fit = np.asarray([np.mean(vals, axis=0) for vals in uniq_dst], dtype=float)
    if len(src_fit) < 4:
        raise ValueError(f"TPS warp requires at least 4 distinct control points (got {len(src_fit)})")

    lam = max(0.0, float(smoothing))
    try:
        from scipy.interpolate import RBFInterpolator  # type: ignore
        rbf = RBFInterpolator(src_fit, dst_fit, kernel="thin_plate_spline", smoothing=lam)

        def _warp_scipy(pts):
            arr = np.asarray(pts, dtype=float)
            single = arr.ndim == 1
            q = arr[None, :] if single else arr
            res = rbf(q)
            return res[0] if single else res

        _warp_scipy.backend = "scipy_rbf"
        _warp_scipy.visible_points = int(len(src_fit))
        _warp_scipy.visibility_fallback = fallback_used
        return _warp_scipy
    except (ImportError, np.linalg.LinAlgError):
        pass

    n = len(src_fit)
    diff = src_fit[:, None, :] - src_fit[None, :, :]
    r2 = np.sum(diff ** 2, axis=-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        k_mat = np.where(r2 > 1e-12, 0.5 * r2 * np.log(r2), 0.0)
    if lam > 0:
        k_mat = k_mat + lam * np.eye(n)
    p_mat = np.column_stack([np.ones(n), src_fit[:, 0], src_fit[:, 1]])
    top = np.hstack([k_mat, p_mat])
    bot = np.hstack([p_mat.T, np.zeros((3, 3), dtype=float)])
    sys_mat = np.vstack([top, bot])
    rhs = np.vstack([dst_fit, np.zeros((3, 2), dtype=float)])
    sol, _, _, _ = np.linalg.lstsq(sys_mat, rhs, rcond=None)
    w_coef = sol[:n]
    a_coef = sol[n:]

    def _warp_numpy(pts):
        arr = np.asarray(pts, dtype=float)
        single = arr.ndim == 1
        q = arr[None, :] if single else arr
        qd = q[:, None, :] - src_fit[None, :, :]
        qr2 = np.sum(qd ** 2, axis=-1)
        with np.errstate(divide="ignore", invalid="ignore"):
            uk = np.where(qr2 > 1e-12, 0.5 * qr2 * np.log(qr2), 0.0)
        qp = np.column_stack([np.ones(len(q)), q[:, 0], q[:, 1]])
        res = uk @ w_coef + qp @ a_coef
        return res[0] if single else res

    _warp_numpy.backend = "numpy_tps"
    _warp_numpy.visible_points = int(len(src_fit))
    _warp_numpy.visibility_fallback = fallback_used
    return _warp_numpy


def warp_drawing_tps(
    drawing_str,
    src_points,
    dst_points,
    *,
    visibility=None,
    max_curve_err=0.5,
    max_depth=5,
    p_scale=1,
    precision=2,
    smoothing=0.0,
    subdivide=True,
):
    """Subdivide and warp an ASS \\p1 drawing through a Thin-Plate Spline correspondence."""
    np = _numpy()
    scale = float(1 << (max(1, int(p_scale)) - 1))
    warp_fn = fit_tps_warp(src_points, dst_points, visibility=visibility, smoothing=smoothing)
    cmds = subdivide_ass_drawing(drawing_str, warp_fn, max_curve_err=max_curve_err, max_depth=max_depth, p_scale=p_scale) if subdivide else _expand_drawing_commands(drawing_str)
    warped_cmds = []
    for c in cmds:
        new_pts = [(np.asarray(warp_fn(np.asarray(pt, dtype=float) / scale), dtype=float) * scale).tolist() for pt in c["pts"]]
        warped_cmds.append({"cmd": c["cmd"], "pts": new_pts})
    return {
        "warped_drawing": _format_drawing_commands(warped_cmds, precision=precision),
        "cmd_count": len(warped_cmds),
        "backend": getattr(warp_fn, "backend", "unknown"),
        "visible_points": getattr(warp_fn, "visible_points", len(src_points)),
        "visibility_fallback": getattr(warp_fn, "visibility_fallback", False),
    }


def _resolve_mesh_frames(spec):
    """Resolve src_points and frames from inline spec or external mesh_track_json."""
    if spec.get("mesh_track_json"):
        mt = json.loads(Path(spec["mesh_track_json"]).read_text(encoding="utf-8"))
        src_pts = spec.get("src_points") or mt["src_points"]
        frames = spec.get("frames") or mt["frames"]
        return src_pts, frames
    return spec["src_points"], spec["frames"]


def generate_tps_warp_sequence(spec):
    """Compile a multi-frame non-rigid TPS warp (cloth/skin) into cadence-locked ASS \\p1 events."""
    if "drawing" in spec and spec["drawing"]:
        base_drawing = spec["drawing"]
    elif "text" in spec and "font" in spec:
        t2s = text_to_ass_shape(
            spec["text"],
            spec["font"],
            fontsize=float(spec.get("fontsize", 64.0)),
            spacing=float(spec.get("spacing", 0.0)),
            p_scale=int(spec.get("p_scale", 1)),
            precision=int(spec.get("precision", 2)),
            kern=bool(spec.get("kern", True)),
            normalize_origin=bool(spec.get("normalize_origin", False)),
            anchor="an7",
        )
        base_drawing = t2s["drawing"]
    else:
        raise ValueError("tps-warp spec requires 'drawing' or ('text' and 'font')")

    src_pts, raw_frames = _resolve_mesh_frames(spec)
    if not raw_frames:
        raise ValueError("tps-warp requires at least 1 frame entry")
    align_mode = spec.get("align_to_roi")
    if align_mode and str(align_mode).lower() != "none":
        import surface_warp
        target_roi = spec.get("src_bbox") or spec.get("roi")
        if not target_roi:
            xs = [float(p[0]) for p in src_pts]
            ys = [float(p[1]) for p in src_pts]
            target_roi = [min(xs), min(ys), max(1.0, max(xs) - min(xs)), max(1.0, max(ys) - min(ys))]
        fit_mode = str(align_mode).lower() if str(align_mode).lower() in ("center", "fit", "stretch") else "fit"
        base_drawing = surface_warp.align_drawing_to_roi(
            base_drawing,
            target_roi,
            fit_mode=fit_mode,
            p_scale=int(spec.get("p_scale", 1)),
            precision=int(spec.get("precision", 2)),
            padding_px=float(spec.get("padding_px", 0.0)),
        )["drawing"]
    cadence = max(1, int(spec.get("cadence", 1)))
    p_scale = int(spec.get("p_scale", 1))
    precision = int(spec.get("precision", 2))
    max_curve_err = float(spec.get("max_curve_err", 0.5))
    max_depth = int(spec.get("max_depth", 5))
    smoothing = float(spec.get("smoothing", 0.0))
    max_cmds = int(spec.get("max_cmds_per_frame", 600))
    style = spec.get("style", "Default")
    layer = int(spec.get("layer", 0))
    actor = spec.get("actor", "tps-warp")
    prefix_tags = spec.get("prefix_tags", "")

    selected = list(raw_frames[::cadence])
    events = []
    warnings = []
    max_seen = 0
    for idx, fr in enumerate(selected):
        t0 = int(fr["time_ms"])
        if idx + 1 < len(selected):
            t1 = int(selected[idx + 1]["time_ms"])
        else:
            t1 = int(fr.get("end_ms", t0 + 42 * cadence))
        if t1 <= t0:
            t1 = t0 + 42
        res = warp_drawing_tps(
            base_drawing,
            src_pts,
            fr["dst_points"],
            visibility=fr.get("visibility"),
            max_curve_err=max_curve_err,
            max_depth=max_depth,
            p_scale=p_scale,
            precision=precision,
            smoothing=smoothing,
        )
        cmd_count = res["cmd_count"]
        max_seen = max(max_seen, cmd_count)
        if cmd_count > max_cmds:
            warnings.append({"time_ms": t0, "issue": "cmd_budget_exceeded", "cmd_count": cmd_count, "limit": max_cmds})
        if res["visibility_fallback"]:
            warnings.append({"time_ms": t0, "issue": "low_visible_points_fallback"})
        line = (
            f"Dialogue: {layer},{format_ass_time(t0)},{format_ass_time(t1)},{style},{actor},0,0,0,,"
            f"{{\\an7\\pos(0,0)\\p{p_scale}{prefix_tags}}}{res['warped_drawing']}{{\\p0}}"
        )
        events.append({
            "time_ms": t0,
            "end_ms": t1,
            "cmd_count": cmd_count,
            "backend": res["backend"],
            "ass_line": line,
        })

    return {
        "schema": "ass-studio.tps-warp.v1",
        "cadence_applied": cadence,
        "event_count": len(events),
        "max_cmd_count": max_seen,
        "max_cmds_per_frame": max_cmds,
        "budget_exceeded": max_seen > max_cmds,
        "warnings": warnings,
        "events": events,
        "lines": [e["ass_line"] for e in events],
    }


def generate_per_char_warp(spec):
    """Decompose local TPS/4x4 Jacobian per grapheme into native ASS \\pos/\\frz/\\fscx/\\fscy/\\fax lines."""
    np = _numpy()
    src_pts, raw_frames = _resolve_mesh_frames(spec)
    if not raw_frames:
        raise ValueError("per-char-warp requires at least 1 frame entry")

    if spec.get("chars"):
        char_items = [{"char": str(c["char"]), "x": float(c["x"]), "y": float(c["y"])} for c in spec["chars"]]
    elif spec.get("text"):
        try:
            import depctrl_craft
            clusters = depctrl_craft.split_graphemes(str(spec["text"]))
        except ImportError:
            clusters = list(str(spec["text"]))
        x0 = float(spec.get("x0", 0.0))
        y0 = float(spec.get("y0", 0.0))
        adv = float(spec.get("char_advance_px", 36.0))
        widths = spec.get("char_widths")
        char_items = []
        cx = x0
        for idx, ch in enumerate(clusters):
            w = float(widths[idx]) if (widths and idx < len(widths)) else adv
            char_items.append({"char": ch, "x": cx + 0.5 * w, "y": y0})
            cx += w
    else:
        raise ValueError("per-char-warp requires 'chars' or 'text'")

    cadence = max(1, int(spec.get("cadence", 1)))
    smoothing = float(spec.get("smoothing", 0.0))
    eps = max(0.25, float(spec.get("jacobian_eps_px", 1.0)))
    style = spec.get("style", "Default")
    layer = int(spec.get("layer", 0))
    actor = spec.get("actor", "per-char-warp")
    prefix_tags = spec.get("prefix_tags", "")

    selected = list(raw_frames[::cadence])
    events = []
    for idx, fr in enumerate(selected):
        t0 = int(fr["time_ms"])
        if idx + 1 < len(selected):
            t1 = int(selected[idx + 1]["time_ms"])
        else:
            t1 = int(fr.get("end_ms", t0 + 42 * cadence))
        if t1 <= t0:
            t1 = t0 + 42
        warp_fn = fit_tps_warp(src_pts, fr["dst_points"], visibility=fr.get("visibility"), smoothing=smoothing)
        for ch_obj in char_items:
            ch = ch_obj["char"]
            if not ch or ch in (" ", "\\N", "\\n", "\\h"):
                continue
            xc, yc = ch_obj["x"], ch_obj["y"]
            pos = np.asarray(warp_fn([xc, yc]), dtype=float)
            dx_p = np.asarray(warp_fn([xc + eps, yc]), dtype=float)
            dx_m = np.asarray(warp_fn([xc - eps, yc]), dtype=float)
            dy_p = np.asarray(warp_fn([xc, yc + eps]), dtype=float)
            dy_m = np.asarray(warp_fn([xc, yc - eps]), dtype=float)
            j0 = (dx_p - dx_m) / (2.0 * eps)
            j1 = (dy_p - dy_m) / (2.0 * eps)
            theta = math.atan2(float(j0[1]), float(j0[0]))
            frz = -math.degrees(theta)
            if abs(frz) < 0.005:
                frz = 0.0
            ct, st = math.cos(theta), math.sin(theta)
            r00 = ct * float(j0[0]) + st * float(j0[1])
            r01 = ct * float(j1[0]) + st * float(j1[1])
            r11 = -st * float(j1[0]) + ct * float(j1[1])
            fscx = max(1.0, 100.0 * abs(r00))
            fscy = max(1.0, 100.0 * abs(r11))
            fax = max(-2.0, min(2.0, r01 / max(1e-6, r00)))
            if abs(fax) < 0.0005:
                fax = 0.0
            tags = (
                f"\\an5\\pos({pos[0]:.2f},{pos[1]:.2f})"
                f"\\frz{frz:.2f}\\fscx{fscx:.1f}\\fscy{fscy:.1f}"
            )
            if abs(fax) >= 0.005:
                tags += f"\\fax{fax:.3f}"
            line = f"Dialogue: {layer},{format_ass_time(t0)},{format_ass_time(t1)},{style},{actor},0,0,0,,{{{tags}{prefix_tags}}}{ch}"
            events.append({
                "time_ms": t0,
                "end_ms": t1,
                "char": ch,
                "pos": [round(float(pos[0]), 2), round(float(pos[1]), 2)],
                "frz": round(frz, 2),
                "fscx": round(fscx, 1),
                "fscy": round(fscy, 1),
                "fax": round(fax, 3),
                "ass_line": line,
            })

    return {
        "schema": "ass-studio.per-char-warp.v1",
        "cadence_applied": cadence,
        "event_count": len(events),
        "events": events,
        "lines": [e["ass_line"] for e in events],
    }


def generate_fold_shading(spec):
    """Estimate underlying cloth/skin fold illumination and emit ASS strip or shadow-layer lines."""
    np = _numpy()
    Image = _imaging()
    frame_path = Path(spec["frame_png"]).resolve()
    if not frame_path.is_file():
        raise ValueError(f"frame_png does not exist: {frame_path}")

    with Image.open(frame_path) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
    h_img, w_img = rgb.shape[:2]
    roi = spec.get("roi") or [0, 0, w_img, h_img]
    rx, ry, rw, rh = [int(round(float(v))) for v in roi]
    rx0 = max(0, min(w_img - 1, rx))
    ry0 = max(0, min(h_img - 1, ry))
    rx1 = max(rx0 + 1, min(w_img, rx + rw))
    ry1 = max(ry0 + 1, min(h_img, ry + rh))

    patch = rgb[ry0:ry1, rx0:rx1].copy()
    inpaint_method = "none"
    if spec.get("text_mask_png"):
        mp = Path(spec["text_mask_png"]).resolve()
        with Image.open(mp) as mim:
            mask_full = np.asarray(mim.convert("L"))
        mask_roi = (mask_full[ry0:ry1, rx0:rx1] > 127).astype("uint8") * 255
        if mask_roi.any():
            try:
                import cv2  # type: ignore
                patch = cv2.inpaint(patch.astype("uint8"), mask_roi, 3, cv2.INPAINT_TELEA).astype(np.float32)
                inpaint_method = "cv2_telea"
            except ImportError:
                inpaint_method = "raw_no_cv2"

    # Rec.709 relative luma field
    luma = 0.2126 * patch[:, :, 0] + 0.7152 * patch[:, :, 1] + 0.0722 * patch[:, :, 2]
    ref_luma = float(spec.get("ref_luma") or max(1.0, float(np.percentile(luma, 75))))
    min_gain = float(spec.get("min_gain", 0.55))
    max_gain = float(spec.get("max_gain", 1.15))
    rel = np.clip(luma / max(1.0, ref_luma), min_gain, max_gain)

    mode = str(spec.get("mode", "strip")).lower()
    style = spec.get("style", "Default")
    layer = int(spec.get("layer", 0))
    t0 = int(spec.get("start_ms", 0))
    t1 = int(spec.get("end_ms", 1000))
    blur = float(spec.get("blur", 1.2))
    text = spec.get("text", "")
    prefix_tags = spec.get("prefix_tags", "")

    if mode == "strip":
        axis = str(spec.get("axis", "x")).lower()
        bands = max(1, int(spec.get("bands", 8)))
        base_rgb = [float(c) for c in spec.get("base_color_rgb", [240, 240, 240])]
        base_lab = _srgb8_to_oklab(base_rgb)
        coalesce_de = float(spec.get("coalesce_delta_e", 0.015))

        raw_strips = []
        span = (rx1 - rx0) if axis == "x" else (ry1 - ry0)
        for b_idx in range(bands):
            s0 = int(round(b_idx * span / bands))
            s1 = int(round((b_idx + 1) * span / bands))
            if s1 <= s0:
                continue
            sub = rel[:, s0:s1] if axis == "x" else rel[s0:s1, :]
            gain = float(np.mean(sub))
            mod_lab = (max(0.0, min(1.0, base_lab[0] * gain)), base_lab[1], base_lab[2])
            mod_rgb = _oklab_to_srgb8(mod_lab)
            box = [rx0 + s0, ry0, rx0 + s1, ry1] if axis == "x" else [rx0, ry0 + s0, rx1, ry0 + s1]
            raw_strips.append({"box": box, "gain": gain, "lab": mod_lab, "rgb": mod_rgb})

        merged = []
        for st in raw_strips:
            if merged and coalesce_de > 0:
                prev = merged[-1]
                de = math.sqrt(sum((a - b) ** 2 for a, b in zip(prev["lab"], st["lab"])))
                if de < coalesce_de:
                    if axis == "x":
                        prev["box"][2] = st["box"][2]
                    else:
                        prev["box"][3] = st["box"][3]
                    continue
            merged.append(st)

        lines = []
        strips_out = []
        for st in merged:
            bx0, by0, bx1, by1 = st["box"]
            bgr = format_ass_bgr(st["rgb"])
            line = (
                f"Dialogue: {layer},{format_ass_time(t0)},{format_ass_time(t1)},{style},fold-strip,0,0,0,,"
                f"{{\\1c{bgr}\\blur{blur:.2f}\\clip({bx0},{by0},{bx1},{by1}){prefix_tags}}}{text}"
            )
            lines.append(line)
            strips_out.append({"box": st["box"], "gain": round(st["gain"], 4), "bgr": bgr})
        return {
            "schema": "ass-studio.fold-shading.v1",
            "mode": "strip",
            "inpaint_method": inpaint_method,
            "strip_count": len(lines),
            "strips": strips_out,
            "lines": lines,
        }

    if mode == "shadow-layer":
        thresh = float(spec.get("shadow_threshold", 0.88))
        shadow_mask = (rel < thresh).astype("uint8") * 255
        shadow_drawings = []
        if shadow_mask.any():
            try:
                import cv2  # type: ignore
                contours, _ = cv2.findContours(shadow_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                for cnt in contours:
                    if cv2.contourArea(cnt) < 4.0:
                        continue
                    eps_dp = 1.5
                    approx = cv2.approxPolyDP(cnt, eps_dp, True)
                    pts = approx.reshape(-1, 2)
                    if len(pts) < 3:
                        continue
                    cmds_str = f"m {int(pts[0][0] + rx0)} {int(pts[0][1] + ry0)} l " + " ".join(
                        f"{int(p[0] + rx0)} {int(p[1] + ry0)}" for p in pts[1:]
                    ) + " c"
                    shadow_drawings.append(cmds_str)
            except ImportError:
                ys, xs = np.where(shadow_mask > 0)
                sx0, sy0, sx1, sy1 = int(xs.min()) + rx0, int(ys.min()) + ry0, int(xs.max()) + rx0 + 1, int(ys.max()) + ry0 + 1
                shadow_drawings.append(f"m {sx0} {sy0} l {sx1} {sy0} {sx1} {sy1} {sx0} {sy1} c")

        combined_shadow = " ".join(shadow_drawings)
        clipped_drawing = combined_shadow
        boolean_used = False
        bool_warnings = []
        if combined_shadow and spec.get("warped_drawing"):
            try:
                import shape_ops
                res_bool = shape_ops.boolean_op(
                    spec["warped_drawing"],
                    combined_shadow,
                    "intersection",
                    fallback_raster=True,
                )
                if res_bool.get("drawing"):
                    clipped_drawing = res_bool["drawing"]
                    boolean_used = True
                else:
                    bool_warnings.append("boolean_intersection_empty_output")
            except (ImportError, ValueError, RuntimeError) as exc:
                bool_warnings.append(f"boolean_intersection_failed: {exc}")

        shadow_alpha = int(spec.get("shadow_alpha", 128))
        shadow_rgb = spec.get("shadow_rgb", [0, 0, 0])
        shadow_bgr = format_ass_bgr(shadow_rgb)
        alpha_tag = format_ass_alpha(shadow_alpha)
        lines = []
        if clipped_drawing:
            lines.append(
                f"Dialogue: {layer},{format_ass_time(t0)},{format_ass_time(t1)},{style},fold-shadow,0,0,0,,"
                f"{{\\an7\\pos(0,0)\\1c{shadow_bgr}\\1a{alpha_tag}\\bord0\\shad0\\blur{blur:.2f}\\p1{prefix_tags}}}{clipped_drawing}{{\\p0}}"
            )
        return {
            "schema": "ass-studio.fold-shading.v1",
            "mode": "shadow-layer",
            "inpaint_method": inpaint_method,
            "shadow_contours": len(shadow_drawings),
            "boolean_intersected": boolean_used,
            "warnings": bool_warnings,
            "drawing": clipped_drawing,
            "lines": lines,
        }

    raise ValueError(f"Unsupported fold-shading mode: {mode!r} (expected 'strip' or 'shadow-layer')")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    p_probe = sub.add_parser('probe', help='Extract quantitative motion/cadence/photometric signals from raw frames')
    p_probe.add_argument('manifest', help='Path to video_frames.py frames.json')
    p_probe.add_argument('--roi', nargs=4, type=int, metavar=('X0', 'Y0', 'X1', 'Y1'), help='Native pixel ROI box')
    p_probe.add_argument('--track', help='Optional motion_fit.py track.json to rectify surface motion')
    p_probe.add_argument('--bg-color', nargs=3, type=float, metavar=('R', 'G', 'B'), help='Explicit background RGB')
    p_probe.add_argument('--fg-threshold', type=float, default=25.0, help='RGB distance threshold for foreground')
    p_probe.add_argument('--ass-offset-ms', type=int, default=0, help='Offset added to PTS for ASS clock')
    p_probe.add_argument('--output', required=True, help='Output JSON path')
    p_probe.add_argument('--force', action='store_true', help='Overwrite existing output')

    p_fit = sub.add_parser('fit-curve', help='Fit normalized timing/easing curve and ASS \\t segments to measured series')
    p_fit.add_argument('input_json', help='JSON file with {"times_ms": [...], "values": [...]}')
    p_fit.add_argument('--max-segments', type=int, default=3, help='Max ASS \\t segments for S-curve/spring')
    p_fit.add_argument('--output', required=True, help='Output JSON report path')
    p_fit.add_argument('--force', action='store_true', help='Overwrite existing output')

    p_comp = sub.add_parser('compile', help='Compile declarative motion spec to ASS events')
    p_comp.add_argument('spec_json', nargs='?', help='Declarative motion spec JSON')
    p_comp.add_argument('--output-ass', help='Optional file to write generated ASS Dialogue lines')
    p_comp.add_argument('--output-report', help='Output compilation report JSON')
    p_comp.add_argument('--force', action='store_true', help='Overwrite existing outputs')

    p_shape = sub.add_parser('transform-shape', help='Project ASS \\p1..\\p4 vector drawing or \\clip path through a 3x3 matrix')
    p_shape.add_argument('--drawing', required=True, help='ASS drawing string (e.g. "m 0 0 l 100 0 100 50 0 50 c")')
    p_shape.add_argument('--matrix', nargs=9, type=float, required=True, help='Row-major 3x3 homogeneous matrix')
    p_shape.add_argument('--p-scale', type=int, default=1, help='ASS \\pN scale exponent (default 1)')
    p_shape.add_argument('--precision', type=int, default=2, help='Decimal precision for output coordinates')
    p_shape.add_argument('--output', help='Optional output JSON path')

    p_quad = sub.add_parser('quad-to-ass3d', help='Decompose a 4-corner planar quad [TL, TR, BR, BL] into native ASS 3D perspective tags')
    p_quad.add_argument('--quad', nargs=8, type=float, required=True, metavar=('TLX', 'TLY', 'TRX', 'TRY', 'BRX', 'BRY', 'BLX', 'BLY'))
    p_quad.add_argument('--ref-size', nargs=2, type=float, default=[200.0, 100.0], metavar=('W', 'H'))
    p_quad.add_argument('--org', nargs=2, type=float, metavar=('OX', 'OY'))
    p_quad.add_argument('--camera-dist', type=float, default=312.5)
    p_quad.add_argument('--output', help='Optional output JSON path')

    p_t2s = sub.add_parser('text-to-shape', help='Convert text + font into exact ASS \\p1 vector drawing paths')
    p_t2s.add_argument('--text', required=True)
    p_t2s.add_argument('--font', required=True, help='Path to .ttf/.otf/.ttc font file')
    p_t2s.add_argument('--fontsize', type=float, default=64.0)
    p_t2s.add_argument('--spacing', type=float, default=0.0)
    p_t2s.add_argument('--p-scale', type=int, default=1)
    p_t2s.add_argument('--precision', type=int, default=2)
    p_t2s.add_argument('--kern', action='store_true', help='Apply TrueType kern table pair adjustments (default: off)')
    p_t2s.add_argument('--normalize-origin', action='store_true', help='Shift drawing coords so (xmin, ymin) == (0, 0) and emit bbox_origin')
    p_t2s.add_argument('--anchor', choices=['an7', 'an5'], default='an7', help='Emitted alignment anchor tag (default: an7)')
    p_t2s.add_argument('--shaper', choices=['auto', 'harfbuzz', 'cmap'], default='auto', help='Glyph shaping backend (default: auto)')
    p_t2s.add_argument('--language', default='vi', help='OpenType language tag for HarfBuzz shaping (default: vi)')
    p_t2s.add_argument('--output', help='Optional output JSON path')

    p_grad = sub.add_parser('clip-gradient', help='Generate rectangular strip-clip gradient ASS lines')
    p_grad.add_argument('spec_json', nargs='?', help='Gradient specification JSON')
    p_grad.add_argument('--space', choices=['srgb', 'oklab', 'oklch'], default=None, help='Interpolation color space (default: srgb)')
    p_grad.add_argument('--coalesce', action='store_true', default=None, help='Merge adjacent identical-BGR strips to cut line count')
    p_grad.add_argument('--output-ass', help='Optional output ASS lines file')
    p_grad.add_argument('--force', action='store_true')

    p_extra = sub.add_parser('extrapolate-track', help='Extrapolate tracking data forwards/backwards using k-fold cross-validated polynomials')
    p_extra.add_argument('series_json', help='JSON with {"frames": [...], "values": [...]}')
    p_extra.add_argument('--count', '--count-extra', dest='count', type=int, default=10, help='Number of extra frames to extrapolate')
    p_extra.add_argument('--direction', choices=['start', 'end'], default='end')
    p_extra.add_argument('--max-degree', type=int, default=4)
    p_extra.add_argument('--output', help='Optional output JSON path')

    p_wobble = sub.add_parser('wobble', help='Generate organic shake, harmonic vibration, or gelatin jiggle')
    p_wobble.add_argument('spec_json', nargs='?', help='Wobble specification JSON')

    p_wave = sub.add_parser('wave', help='Generate traveling wave motion with tangential rotation for characters')
    p_wave.add_argument('spec_json', nargs='?', help='Wave specification JSON')

    p_path = sub.add_parser('path-motion', help='Animate object or text sequence along an arbitrary ASS vector spline path')
    p_path.add_argument('spec_json', nargs='?', help='Path motion specification JSON')

    p_env = sub.add_parser('envelope-warp', help='Deform ASS \\p1 vector drawing using a 4x4 bicubic Bezier mesh')
    p_env.add_argument('--drawing', help='ASS vector drawing string')
    p_env.add_argument('--grid-json', help='JSON file containing a 4x4x2 array of control points')
    p_env.add_argument('--p-scale', type=int, default=1)
    p_env.add_argument('--precision', type=int, default=2)
    p_env.add_argument('--max-curve-err', type=float, default=0.5, help='Max curve deviation px before adaptive subdivision (default: 0.5)')
    p_env.add_argument('--no-subdivide', action='store_true', help='Disable adaptive segment subdivision before 4x4 warp')

    p_tps = sub.add_parser('tps-warp', help='Warp ASS \\p1 vector drawing across frames via Thin-Plate Spline mesh track')
    p_tps.add_argument('spec_json', nargs='?', help='TPS warp specification JSON')
    p_tps.add_argument('--output-ass', help='Optional output ASS lines file')
    p_tps.add_argument('--output', help='Optional output JSON report path')
    p_tps.add_argument('--force', action='store_true')

    p_pcw = sub.add_parser('per-char-warp', help='Decompose local TPS Jacobian into per-character native ASS tags (\\pos/\\frz/\\fscx/\\fscy/\\fax)')
    p_pcw.add_argument('spec_json', nargs='?', help='Per-char warp specification JSON')
    p_pcw.add_argument('--output-ass', help='Optional output ASS lines file')
    p_pcw.add_argument('--output', help='Optional output JSON report path')
    p_pcw.add_argument('--force', action='store_true')

    p_fold = sub.add_parser('fold-shading', help='Generate OKLab fold-luminance strips or shadowed \\p1 overlay for cloth/skin shading')
    p_fold.add_argument('spec_json', nargs='?', help='Fold shading specification JSON')
    p_fold.add_argument('--output-ass', help='Optional output ASS lines file')
    p_fold.add_argument('--output', help='Optional output JSON report path')
    p_fold.add_argument('--force', action='store_true')

    # DepCtrl traditional fansub craft subcommands (delegated to scripts/depctrl_craft.py)
    for cmd_name, cmd_help in (
        ('magic-gradient', '2-3 layer blur/magic-triangle arbitrary-angle gradient (PhosCity.Vector Gradient)'),
        ('gradient-by-char', 'Single-line inline per-grapheme \\1c/\\3c OKLab gradient (lyger/line0)'),
        ('reveal-phantom', 'Layout-preserving phantom-alpha typewriter reveal (petzku.Phantom)'),
        ('double-border', 'Multi-layer double border and core-separated glow (unanimated Blur and Glow)'),
        ('extrude-3d', 'N-layer 3D extruded shadow (unanimated NecrosCopy)'),
        ('fbf-bake', 'Bake \\move, \\fad, and \\t into static per-frame cues (arch.Line2Fbf)'),
        ('fbf-transform', 'Interpolate tags smoothly across an FBF sequence (lyger.FbfTransform)'),
        ('cascade', 'Staggered character cascade transforms or damped bounce physics (l0/myaa)'),
        ('motion-blur', 'Velocity-proportional \\blur or directional ghost layers (Masquerade/Zahuczky)'),
        ('resample-perspective', 'Recalculate 3D perspective tags across PlayRes changes (arch.Resample)'),
        ('align-distribute', 'Align or distribute ASS elements by bounding box (phos.AlignAndDistribute)'),
    ):
        p_dc = sub.add_parser(cmd_name, help=cmd_help)
        p_dc.add_argument('spec_json', nargs='?', help=f'{cmd_name} specification JSON')
        p_dc.add_argument('--output-ass', help='Optional output ASS lines file')
        p_dc.add_argument('--output', help='Optional output JSON report path')
        p_dc.add_argument('--force', action='store_true')

    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import agent_io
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
                if cls.is_compact(compact):
                    print(json.dumps(data, ensure_ascii=False, separators=(',', ':')), file=out)
                else:
                    print(json.dumps(data, indent=2, ensure_ascii=False), file=out)

            @classmethod
            def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                cls.emit_json(schema_dict, compact=compact, max_items=100, stream=stream)
                return 0

            @staticmethod
            def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
                err = {'code': str(code), 'message': str(message)}
                if field_path is not None:
                    err['field_path'] = field_path
                if hint is not None:
                    err['hint'] = hint
                if schema_cmd is not None:
                    err['schema_cmd'] = schema_cmd
                print(json.dumps({'ok': False, 'error': err}, ensure_ascii=False, separators=(',', ':')), file=stream or sys.stderr)
                return int(exit_code)

        agent_io = _AgentIOFallback
    for _sp in sub.choices.values():
        agent_io.add_compact_arg(_sp)
        agent_io.add_schema_arg(_sp)
    _schema_cmds = set(sub.choices.keys())

    COMMAND_SCHEMAS = {
        'compile': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py compile',
            'required_args': ['spec_json', '--output-report'],
            'input_schema': {
                'type': 'object',
                'required': ['phases'],
                'properties': {
                    'ass_time_equals_pts_ms_plus': {'type': 'integer', 'default': 0},
                    'surface_track': {'type': 'string'},
                    'frames_manifest': {'type': 'string'},
                    'phases': {'type': 'array', 'items': {'type': 'object'}},
                },
            },
            'minimal_example': {
                'style': 'Sign', 'layer': 0, 'text': 'SIGN',
                'phases': [{'name': 'in', 'start_ms': 0, 'end_ms': 500, 'mode': 't', 'props': {'pos_x': [100, 200], 'pos_y': [100, 100]}}],
            },
        },
        'clip-gradient': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py clip-gradient',
            'required_args': ['spec_json'],
            'input_schema': {
                'type': 'object',
                'required': ['bounds', 'colors_rgb'],
                'properties': {
                    'bounds': {'type': 'array', 'minItems': 4, 'maxItems': 4},
                    'colors_rgb': {'type': 'array', 'minItems': 2},
                    'axis': {'type': 'string', 'enum': ['vertical', 'horizontal']},
                    'color_space': {'type': 'string', 'enum': ['srgb', 'oklab', 'oklch']},
                    'step_px': {'type': 'integer', 'default': 2},
                },
            },
            'minimal_example': {
                'bounds': [100, 100, 300, 160],
                'colors_rgb': [[255, 220, 120], [180, 60, 40]],
                'axis': 'vertical', 'color_space': 'oklab', 'text': 'TEST',
            },
        },
        'wobble': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py wobble',
            'required_args': ['spec_json'],
            'minimal_example': {'mode': 'damped_harmonic', 'frames': 24, 'fps': 23.976, 'pos': [960, 540], 'amplitude_x': 8, 'amplitude_y': 6},
        },
        'wave': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py wave',
            'required_args': ['spec_json'],
            'minimal_example': {'text': 'WAVE', 'pos': [400, 500], 'amplitude_y': 16, 'wavelength_px': 240, 'freq_hz': 2.0},
        },
        'path-motion': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py path-motion',
            'required_args': ['spec_json'],
            'minimal_example': {'path': 'm 100 100 b 200 50 300 150 400 100', 'keyframes': [{'time_ms': 0, 'progress': 0.0}, {'time_ms': 1000, 'progress': 1.0}]},
        },
        'envelope-warp': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py envelope-warp',
            'required_args': ['--drawing', '--grid-json'],
            'minimal_example': {'drawing': 'm 0 0 l 100 0 100 50 0 50 c', 'grid_4x4': '4x4x2 array of [x, y] control points'},
        },
        'tps-warp': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py tps-warp',
            'required_args': ['spec_json'],
            'input_schema': {
                'type': 'object',
                'required': ['frames'],
                'properties': {
                    'drawing': {'type': 'string'},
                    'text': {'type': 'string'},
                    'font': {'type': 'string'},
                    'src_points': {'type': 'array', 'minItems': 4},
                    'mesh_track_json': {'type': 'string'},
                    'align_to_roi': {'type': 'string', 'enum': ['none', 'center', 'fit', 'stretch']},
                    'src_bbox': {'type': 'array', 'minItems': 4, 'maxItems': 4},
                    'cadence': {'type': 'integer', 'default': 1},
                    'max_curve_err': {'type': 'number', 'default': 0.5},
                    'max_cmds_per_frame': {'type': 'integer', 'default': 600},
                    'frames': {'type': 'array', 'items': {'type': 'object'}},
                },
            },
            'minimal_example': {
                'drawing': 'm 10 10 l 90 10 90 40 10 40 c',
                'src_points': [[0, 0], [100, 0], [100, 50], [0, 50]],
                'cadence': 2,
                'frames': [{'time_ms': 0, 'end_ms': 83, 'dst_points': [[0, 0], [100, 6], [100, 56], [0, 50]]}],
            },
        },
        'per-char-warp': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py per-char-warp',
            'required_args': ['spec_json'],
            'minimal_example': {
                'text': 'ÁO',
                'x0': 20.0, 'y0': 25.0, 'char_advance_px': 30.0,
                'src_points': [[0, 0], [100, 0], [100, 50], [0, 50]],
                'frames': [{'time_ms': 0, 'end_ms': 83, 'dst_points': [[0, 0], [100, 5], [100, 55], [0, 50]]}],
            },
        },
        'fold-shading': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py fold-shading',
            'required_args': ['spec_json'],
            'minimal_example': {
                'frame_png': 'frame_0001.png',
                'roi': [100, 80, 240, 80],
                'mode': 'strip',
                'axis': 'x',
                'bands': 8,
                'base_color_rgb': [240, 240, 240],
                'text': 'SIGN',
            },
        },
        'probe': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py probe',
            'required_args': ['manifest', '--output'],
            'optional_flags': ['--roi', '--track', '--bg-color', '--fg-threshold', '--ass-offset-ms', '--force', '--compact'],
            'minimal_example': 'python3 scripts/motion_studio.py probe frames/frames.json --roi 100 80 600 320 --output probe.json --compact',
        },
        'fit-curve': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py fit-curve',
            'required_args': ['input_json', '--output'],
            'optional_flags': ['--max-segments', '--force', '--compact'],
            'minimal_example': {'times_ms': [0, 250, 500], 'values': [0.0, 0.7, 1.0]},
        },
        'quad-to-ass3d': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py quad-to-ass3d',
            'required_args': ['--quad'],
            'optional_flags': ['--ref-size', '--org', '--camera-dist', '--output', '--compact'],
            'minimal_example': 'python3 scripts/motion_studio.py quad-to-ass3d --quad 100 100 300 100 320 220 90 210 --ref-size 200 100',
        },
        'text-to-shape': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py text-to-shape',
            'required_args': ['--text', '--font'],
            'optional_flags': ['--fontsize', '--spacing', '--p-scale', '--precision', '--kern', '--normalize-origin', '--anchor', '--shaper', '--language', '--output', '--compact'],
            'minimal_example': 'python3 scripts/motion_studio.py text-to-shape --text "Đêm Hè" --font font.ttf --fontsize 64 --shaper auto --kern --normalize-origin --anchor an5',
        },
        'transform-shape': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py transform-shape',
            'required_args': ['--drawing', '--matrix'],
            'optional_flags': ['--p-scale', '--precision', '--output', '--compact'],
            'minimal_example': 'python3 scripts/motion_studio.py transform-shape --drawing "m 0 0 l 100 0 100 50 0 50 c" --matrix 1 0 10 0 1 20 0 0 1',
        },
        'extrapolate-track': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'motion_studio.py extrapolate-track',
            'required_args': ['series_json'],
            'optional_flags': ['--count', '--direction', '--max-degree', '--output', '--compact'],
            'minimal_example': {'frames': [0, 1, 2, 3], 'values': [100.0, 102.0, 104.0, 106.0]},
        },
    }

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    _ms_tail = raw_argv[1:]
    if raw_argv and '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(
            {
                'schema': 'ass-studio.cli-schema.v1',
                'command': 'motion_studio.py',
                'subcommands': list(sub.choices.keys()),
                'minimal_example': 'python3 scripts/motion_studio.py compile motion_spec.json --output-ass events.ass --compact',
            },
            compact=('--compact' in raw_argv),
        )
    if raw_argv and raw_argv[0] in sub.choices and '--schema' in _ms_tail and set(_ms_tail).issubset({'--schema', '--compact'}):
        cname = raw_argv[0]
        schema_payload = COMMAND_SCHEMAS.get(cname) or {
            'schema': 'ass-studio.cli-schema.v1',
            'command': f'motion_studio.py {cname}',
            'required_args': ['spec_json'],
            'minimal_example': {'note': f'Provide spec JSON matching scripts/depctrl_craft.py for {cname}.'},
        }
        return agent_io.emit_schema(schema_payload, compact=('--compact' in _ms_tail))

    args = parser.parse_args(argv)
    try:
        if getattr(args, 'schema', False):
            schema_payload = COMMAND_SCHEMAS.get(args.command) or {
                'schema': 'ass-studio.cli-schema.v1',
                'command': f'motion_studio.py {args.command}',
                'required_args': ['spec_json'],
                'minimal_example': {'note': f'Provide spec JSON matching scripts/depctrl_craft.py for {args.command}.'},
            }
            return agent_io.emit_schema(schema_payload, compact=args.compact)

        if args.command == 'probe':
            out_path = _preflight(args.output, [args.manifest, args.track], force=args.force)
            report = probe_frames(
                args.manifest, roi=args.roi, track_path=args.track,
                bg_color=args.bg_color, fg_threshold=args.fg_threshold,
                ass_offset_ms=args.ass_offset_ms
            )
            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            agent_io.emit_json({'output': str(out_path), 'cadence': report['estimated_cadence'], 'frames': len(report['frames'])}, compact=args.compact, report_path=out_path)
        elif args.command == 'fit-curve':
            out_path = _preflight(args.output, [args.input_json], force=args.force)
            series = json.loads(Path(args.input_json).read_text(encoding='utf-8'))
            report = fit_curve_series(series['times_ms'], series['values'], max_segments=args.max_segments)
            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            agent_io.emit_json({'output': str(out_path), 'selected_model': report['selected_model'], 'rmse': report['rmse_normalized']}, compact=args.compact, report_path=out_path)
        elif args.command == 'compile':
            if not args.spec_json or not args.output_report:
                return agent_io.emit_error(
                    'missing_required_arguments',
                    'compile requires <spec_json> and --output-report <path>',
                    field_path='$',
                    hint='Pass <spec_json> and --output-report, or inspect schema with --schema.',
                    schema_cmd='python3 scripts/motion_studio.py compile --schema',
                )
            out_rep = _preflight(args.output_report, [args.spec_json], force=args.force)
            out_ass = _preflight(args.output_ass, [args.spec_json], force=args.force) if args.output_ass else None
            report = compile_declarative_spec(args.spec_json)
            out_rep.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            if out_ass:
                lines = [ev['ass_line'] for ev in report['events']]
                out_ass.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            agent_io.emit_json({'output_report': str(out_rep), 'event_count': report['event_count']}, compact=args.compact, report_path=out_rep)
        elif args.command == 'transform-shape':
            m = [args.matrix[0:3], args.matrix[3:6], args.matrix[6:9]]
            transformed = transform_ass_drawing(args.drawing, m, p_scale=args.p_scale, precision=args.precision)
            payload = {'p_scale': args.p_scale, 'transformed_drawing': transformed}
            if getattr(args, 'output', None):
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            agent_io.emit_json(payload, compact=args.compact, report_path=getattr(args, 'output', None))
        elif args.command == 'quad-to-ass3d':
            q = [args.quad[0:2], args.quad[2:4], args.quad[4:6], args.quad[6:8]]
            res = solve_ass_perspective_quad(q, ref_w=args.ref_size[0], ref_h=args.ref_size[1], org_xy=args.org, camera_dist=args.camera_dist)
            if getattr(args, 'output', None):
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            agent_io.emit_json(res, compact=args.compact, report_path=getattr(args, 'output', None))
        elif args.command == 'text-to-shape':
            res = text_to_ass_shape(
                args.text, args.font, fontsize=args.fontsize, spacing=args.spacing,
                p_scale=args.p_scale, precision=args.precision,
                kern=args.kern, normalize_origin=args.normalize_origin, anchor=args.anchor,
                shaper=args.shaper, language=args.language,
            )
            if getattr(args, 'output', None):
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            agent_io.emit_json(res, compact=args.compact, report_path=getattr(args, 'output', None))
        elif args.command == 'clip-gradient':
            if not args.spec_json:
                return agent_io.emit_error('missing_spec_json', 'clip-gradient requires <spec_json>', field_path='$.spec_json', schema_cmd='python3 scripts/motion_studio.py clip-gradient --schema')
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8'))
            res = generate_clip_gradient(spec, color_space=args.space, coalesce=args.coalesce)
            if args.output_ass:
                out_p = _preflight(args.output_ass, [args.spec_json], force=args.force)
                out_p.write_text('\n'.join(res['lines']) + '\n', encoding='utf-8')
            agent_io.emit_json(res, compact=args.compact)
        elif args.command == 'extrapolate-track':
            data = json.loads(Path(args.series_json).read_text(encoding='utf-8'))
            res = extrapolate_tracking_series(data['frames'], data['values'], count_extra=args.count, direction=args.direction, max_degree=args.max_degree)
            if getattr(args, 'output', None):
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            agent_io.emit_json(res, compact=args.compact, report_path=getattr(args, 'output', None))
        elif args.command == 'wobble':
            if not args.spec_json:
                return agent_io.emit_error('missing_spec_json', 'wobble requires <spec_json>', field_path='$.spec_json', schema_cmd='python3 scripts/motion_studio.py wobble --schema')
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8'))
            res = generate_wobble_animation(spec)
            agent_io.emit_json(res, compact=args.compact)
        elif args.command == 'wave':
            if not args.spec_json:
                return agent_io.emit_error('missing_spec_json', 'wave requires <spec_json>', field_path='$.spec_json', schema_cmd='python3 scripts/motion_studio.py wave --schema')
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8'))
            res = generate_wave_characters(spec)
            agent_io.emit_json(res, compact=args.compact)
        elif args.command == 'path-motion':
            if not args.spec_json:
                return agent_io.emit_error('missing_spec_json', 'path-motion requires <spec_json>', field_path='$.spec_json', schema_cmd='python3 scripts/motion_studio.py path-motion --schema')
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8'))
            res = animate_along_path(spec)
            agent_io.emit_json(res, compact=args.compact)
        elif args.command == 'envelope-warp':
            if not args.drawing or not args.grid_json:
                return agent_io.emit_error('missing_required_arguments', 'envelope-warp requires --drawing and --grid-json', field_path='$', schema_cmd='python3 scripts/motion_studio.py envelope-warp --schema')
            grid = json.loads(Path(args.grid_json).read_text(encoding='utf-8'))
            res = deform_drawing_envelope(
                args.drawing, grid, p_scale=args.p_scale, precision=args.precision,
                max_curve_err=args.max_curve_err, subdivide=not args.no_subdivide,
            )
            agent_io.emit_json({'warped_drawing': res}, compact=args.compact)
        elif args.command in ('tps-warp', 'per-char-warp', 'fold-shading'):
            if not args.spec_json:
                return agent_io.emit_error('missing_spec_json', f'{args.command} requires <spec_json>', field_path='$.spec_json', schema_cmd=f'python3 scripts/motion_studio.py {args.command} --schema')
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8'))
            if args.command == 'tps-warp':
                res = generate_tps_warp_sequence(spec)
            elif args.command == 'per-char-warp':
                res = generate_per_char_warp(spec)
            else:
                res = generate_fold_shading(spec)
            if getattr(args, 'output_ass', None):
                out_ass = _preflight(args.output_ass, [args.spec_json], force=args.force)
                out_ass.write_text('\n'.join(res.get('lines', [])) + '\n', encoding='utf-8')
            if getattr(args, 'output', None):
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            agent_io.emit_json(res, compact=args.compact, report_path=getattr(args, 'output', None))
        else:
            import depctrl_craft
            dispatch = {
                'magic-gradient': depctrl_craft.generate_magic_gradient,
                'gradient-by-char': depctrl_craft.generate_gradient_by_char,
                'reveal-phantom': depctrl_craft.generate_phantom_reveal,
                'double-border': depctrl_craft.generate_double_border,
                'extrude-3d': depctrl_craft.generate_extrude_3d,
                'fbf-bake': depctrl_craft.bake_line_to_fbf,
                'fbf-transform': depctrl_craft.fbf_transform,
                'cascade': depctrl_craft.generate_cascade_or_bounce,
                'motion-blur': depctrl_craft.inject_velocity_motion_blur,
                'resample-perspective': depctrl_craft.resample_perspective_tags,
                'align-distribute': depctrl_craft.align_distribute_events,
            }
            if args.command not in dispatch:
                raise ValueError(f'Unknown command: {args.command}')
            if not args.spec_json:
                return agent_io.emit_error('missing_spec_json', f'{args.command} requires <spec_json>', field_path='$.spec_json', schema_cmd=f'python3 scripts/motion_studio.py {args.command} --schema')
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8'))
            res = dispatch[args.command](spec)
            if getattr(args, 'output_ass', None):
                out_ass = _preflight(args.output_ass, [args.spec_json], force=args.force)
                lines = res.get('lines') or ([res['line']] if 'line' in res else [])
                out_ass.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            if getattr(args, 'output', None):
                out_p = Path(args.output).resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            agent_io.emit_json(res, compact=args.compact, report_path=getattr(args, 'output', None))
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        schema_cmd = f'python3 scripts/motion_studio.py {args.command} --schema' if args.command in _schema_cmds else None
        return agent_io.emit_error('motion_studio_error', str(exc), schema_cmd=schema_cmd)
    return 0


if __name__ == '__main__':
    sys.exit(main())
