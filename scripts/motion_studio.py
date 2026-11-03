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
        track_data = json.loads(Path(track_path).resolve().read_text(encoding='utf-8'))
        for seg in track_data.get('segments', []):
            for fr in seg.get('frames', []):
                if fr.get('matrix_reference_to_current'):
                    track_by_frame[int(fr['frame_index_0based'])] = fr['matrix_reference_to_current']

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


def approximate_curve_as_ass_transforms(t0_ms, t1_ms, v0, v1, easing_spec, segments=1):
    np = _numpy()
    if t1_ms <= t0_ms:
        raise ValueError('Curve end time must be greater than start time')
    k = max(1, int(segments))
    bounds = np.linspace(0.0, 1.0, k + 1)
    result = []
    for i in range(k):
        ua, ub = float(bounds[i]), float(bounds[i + 1])
        ta = int(round(t0_ms + ua * (t1_ms - t0_ms)))
        tb = int(round(t0_ms + ub * (t1_ms - t0_ms)))
        va = float(v0 + evaluate_easing(ua, easing_spec) * (v1 - v0))
        vb = float(v0 + evaluate_easing(ub, easing_spec) * (v1 - v0))
        umid = 0.5 * (ua + ub)
        vmid = float(v0 + evaluate_easing(umid, easing_spec) * (v1 - v0))
        dv = vb - va
        if abs(dv) < 1e-6:
            accel = 1.0
        else:
            ratio = (vmid - va) / dv
            if 0.02 < ratio < 0.98:
                accel = round(max(0.1, min(10.0, math.log(ratio) / math.log(0.5))), 3)
            else:
                accel = 1.0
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

    best_bz, best_bz_rmse = (0.42, 0.0, 0.58, 1.0), 999.0
    for x1 in (0.2, 0.35, 0.5, 0.65, 0.8):
        for y1 in (0.0, 0.15):
            for x2 in (0.2, 0.35, 0.5, 0.65, 0.8):
                for y2 in (0.85, 1.0):
                    pred = _cubic_bezier_eval(u, x1, y1, x2, y2)
                    err = float(np.sqrt(np.mean((v_norm - pred) ** 2)))
                    if err < best_bz_rmse:
                        best_bz_rmse, best_bz = err, (x1, y1, x2, y2)
    candidates.append({
        'model': 'cubic-bezier',
        'easing': {'type': 'cubic-bezier', 'control_points': [round(c, 3) for c in best_bz]},
        'rmse_normalized': round(best_bz_rmse, 5),
        'complexity_penalty': 0.012,
        'recommended_ass_segments': min(max_segments, 2)
    })

    has_overshoot = bool(np.any(v_norm > 1.03) or np.any(v_norm < -0.03))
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
    for seg in data.get('segments', []):
        for fr in seg.get('frames', []):
            if fr.get('matrix_reference_to_current'):
                by_frame[int(fr['frame_index_0based'])] = fr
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
            if dx_kfs or dy_kfs:
                x0 = base_pos[0] + evaluate_keyframes(start_ms, dx_kfs, 0.0)
                y0 = base_pos[1] + evaluate_keyframes(start_ms, dy_kfs, 0.0)
                x1 = base_pos[0] + evaluate_keyframes(end_ms, dx_kfs, 0.0)
                y1 = base_pos[1] + evaluate_keyframes(end_ms, dy_kfs, 0.0)
                all_pos_kfs = dx_kfs + dy_kfs
                t_move_0 = int(round(min(float(k['time_ms']) for k in all_pos_kfs) - start_ms))
                t_move_1 = int(round(max(float(k['time_ms']) for k in all_pos_kfs) - start_ms))
                tags.append(f'\\move({x0:.2f},{y0:.2f},{x1:.2f},{y1:.2f},{max(0, t_move_0)},{max(0, t_move_1)})')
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
    p_comp.add_argument('spec_json', help='Declarative motion spec JSON')
    p_comp.add_argument('--output-ass', help='Optional file to write generated ASS Dialogue lines')
    p_comp.add_argument('--output-report', required=True, help='Output compilation report JSON')
    p_comp.add_argument('--force', action='store_true', help='Overwrite existing outputs')

    args = parser.parse_args(argv)
    try:
        if args.command == 'probe':
            out_path = _preflight(args.output, [args.manifest, args.track], force=args.force)
            report = probe_frames(
                args.manifest, roi=args.roi, track_path=args.track,
                bg_color=args.bg_color, fg_threshold=args.fg_threshold,
                ass_offset_ms=args.ass_offset_ms
            )
            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            print(json.dumps({'output': str(out_path), 'cadence': report['estimated_cadence'], 'frames': len(report['frames'])}))
        elif args.command == 'fit-curve':
            out_path = _preflight(args.output, [args.input_json], force=args.force)
            series = json.loads(Path(args.input_json).read_text(encoding='utf-8'))
            report = fit_curve_series(series['times_ms'], series['values'], max_segments=args.max_segments)
            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            print(json.dumps({'output': str(out_path), 'selected_model': report['selected_model'], 'rmse': report['rmse_normalized']}))
        elif args.command == 'compile':
            out_rep = _preflight(args.output_report, [args.spec_json], force=args.force)
            out_ass = _preflight(args.output_ass, [args.spec_json], force=args.force) if args.output_ass else None
            report = compile_declarative_spec(args.spec_json)
            out_rep.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            if out_ass:
                lines = [ev['ass_line'] for ev in report['events']]
                out_ass.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            print(json.dumps({'output_report': str(out_rep), 'event_count': report['event_count']}))
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
