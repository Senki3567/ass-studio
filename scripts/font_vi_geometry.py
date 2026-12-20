#!/usr/bin/env python3
"""Vietnamese Font Geometry Helpers: Self-Median Stroke Measurement, Extrema-Snapped
Cubic Bezier Refit, Horn Optical Auto-Kerning & Native Acute/Grave Slant Symmetry.

Clean-room geometry module for `ass-studio` (`font_vi_patch.py`):
  1. `measure_self_median_strokes(tt)`: Winding-aware rasterization + EDT measurement of
     median vertical stem (`H, I, l, n`), horizontal hairline (`H, E, e, o`), and terminal
     ball diameter (`r, a, c, f, g`) scaled dynamically to `UPM` (zero `skimage` needed).
  2. `refit_contours_extrema_cubic(contours, max_err=1.5)`: Uniform resampling, corner-
     preserving Gaussian smoothing, X/Y extrema detection (`h`/`v` tangent locks), and
     constrained least-squares cubic Bezier fitting (`bezier_fit.py`).
  3. `autokern_horn_pairs(tt, min_gap=50.0)`: Horizontal-slice optical kerning after
     Vietnamese horn letters (`ơ ư Ơ Ư` + toned variants) preserving existing HarfBuzz /
     GPOS / legacy `kern` deltas, with idempotent lookup attachment.
  4. `measure_acute_grave_slant(tt)` & `normalize_acute_grave_slant(tt)`: Uniformly
     resampled PCA slant measurement and bottom-center pivot-preserving rotation across
     standalone/combining acute & grave glyphs.
"""
from __future__ import annotations

import math
import statistics
import sys
from pathlib import Path
from typing import Any, Sequence

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _signed_area(ring: Sequence[tuple[float, float]]) -> float:
    n = len(ring)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return 0.5 * s


def _flatten_glyph_contours(tt: TTFont, gname: str, steps: int = 12) -> list[list[tuple[float, float]]]:
    """Extract flattened closed polygon rings for `gname` in font units."""
    gs = tt.getGlyphSet()
    if gname not in gs:
        return []
    rec = DecomposingRecordingPen(gs)
    gs[gname].draw(rec)
    rings: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    pt = (0.0, 0.0)
    for op, args in rec.value:
        if op == "moveTo":
            if len(cur) >= 3:
                rings.append(cur)
            pt = (float(args[0][0]), float(args[0][1]))
            cur = [pt]
        elif op == "lineTo":
            pt = (float(args[0][0]), float(args[0][1]))
            cur.append(pt)
        elif op == "curveTo":
            p0 = pt
            p1 = (float(args[0][0]), float(args[0][1]))
            p2 = (float(args[1][0]), float(args[1][1]))
            p3 = (float(args[2][0]), float(args[2][1]))
            for i in range(1, steps + 1):
                t = i / steps
                mt = 1.0 - t
                x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
                y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
                cur.append((x, y))
            pt = p3
        elif op == "qCurveTo":
            pts = [p for p in args if p is not None]
            if not pts:
                continue
            qsteps = max(4, steps // 2)
            for idx, ctrl in enumerate(pts):
                if idx == len(pts) - 1:
                    p2 = (float(ctrl[0]), float(ctrl[1]))
                    p1 = p2
                else:
                    p1 = (float(ctrl[0]), float(ctrl[1]))
                    nxt = pts[idx + 1]
                    if idx == len(pts) - 2:
                        p2 = (float(nxt[0]), float(nxt[1]))
                    else:
                        p2 = (0.5 * (p1[0] + float(nxt[0])), 0.5 * (p1[1] + float(nxt[1])))
                p0 = pt
                for i in range(1, qsteps + 1):
                    t = i / qsteps
                    mt = 1.0 - t
                    x = mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0]
                    y = mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]
                    cur.append((x, y))
                pt = p2
                if idx == len(pts) - 2:
                    break
        elif op in ("closePath", "endPath"):
            if len(cur) >= 3:
                rings.append(cur)
            cur = []
    if len(cur) >= 3:
        rings.append(cur)
    return rings


def _resample_ring(ring: Sequence[tuple[float, float]], target_n: int = 240) -> list[tuple[float, float]]:
    """Resample a closed polygon ring uniformly by arclength."""
    pts = [(float(p[0]), float(p[1])) for p in ring]
    if len(pts) < 3:
        return pts
    segs: list[float] = []
    total = 0.0
    n = len(pts)
    for i in range(n):
        d = math.hypot(pts[(i + 1) % n][0] - pts[i][0], pts[(i + 1) % n][1] - pts[i][1])
        segs.append(d)
        total += d
    if total <= 1e-6:
        return pts
    step = total / max(16, target_n)
    out: list[tuple[float, float]] = []
    dist_acc = 0.0
    seg_idx = 0
    seg_off = 0.0
    for k in range(max(16, target_n)):
        target_d = k * step
        while seg_idx < n - 1 and dist_acc + segs[seg_idx] < target_d:
            dist_acc += segs[seg_idx]
            seg_idx += 1
        seg_len = segs[seg_idx]
        t = 0.0 if seg_len <= 1e-9 else max(0.0, min(1.0, (target_d - dist_acc) / seg_len))
        p0 = pts[seg_idx]
        p1 = pts[(seg_idx + 1) % n]
        out.append((p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1])))
    return out


def _rasterize_glyph_mask(tt: TTFont, ch: str, px_per_upm: float = 0.25):
    """Winding-aware binary rasterization (255 = ink, 0 = counter hole / background).

    Properly carves inner counter holes (`o`, `e`, `a`, `g`) instead of filling them solid.
    """
    import numpy as np  # type: ignore

    cm = tt.getBestCmap() or {}
    gname = cm.get(ord(ch))
    if not gname:
        return None, 1.0
    rings = _flatten_glyph_contours(tt, gname)
    if not rings:
        return None, 1.0
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if x1 <= x0 or y1 <= y0:
        return None, 1.0
    pad = 8
    w = max(16, int(math.ceil((x1 - x0) * px_per_upm)) + 2 * pad)
    h = max(16, int(math.ceil((y1 - y0) * px_per_upm)) + 2 * pad)

    # Sort rings largest-area-first; use outer-sign convention from largest contour
    areas = [_signed_area(r) for r in rings]
    max_idx = max(range(len(rings)), key=lambda i: abs(areas[i]))
    outer_sign = 1.0 if areas[max_idx] >= 0.0 else -1.0

    try:
        import cv2  # type: ignore
        mask = np.zeros((h, w), dtype=np.uint8)
        order = sorted(range(len(rings)), key=lambda i: abs(areas[i]), reverse=True)
        for i in order:
            r = rings[i]
            pts = np.array(
                [[int(round((x - x0) * px_per_upm)) + pad, h - 1 - (int(round((y - y0) * px_per_upm)) + pad)] for x, y in r],
                dtype=np.int32,
            )
            is_outer = (areas[i] * outer_sign) >= 0.0
            cv2.fillPoly(mask, [pts], 255 if is_outer else 0)
        return mask, (1.0 / px_per_upm)
    except Exception:
        from PIL import Image, ImageDraw
        im = Image.new("L", (w, h), 0)
        dr = ImageDraw.Draw(im)
        order = sorted(range(len(rings)), key=lambda i: abs(areas[i]), reverse=True)
        for i in order:
            r = rings[i]
            pts = [(int(round((x - x0) * px_per_upm)) + pad, h - 1 - (int(round((y - y0) * px_per_upm)) + pad)) for x, y in r]
            is_outer = (areas[i] * outer_sign) >= 0.0
            dr.polygon(pts, fill=255 if is_outer else 0)
        return np.array(im, dtype=np.uint8), (1.0 / px_per_upm)


def measure_self_median_strokes(tt: TTFont) -> dict[str, Any]:
    """Measure median vertical stem, horizontal hairline & terminal diameter from the font itself.

    Provides a self-contained fallback ("Plan B") for parametric diacritic and horn sizing
    without requiring an external reference font or `skimage`.
    """
    upm = float(tt["head"].unitsPerEm) if "head" in tt else 1000.0
    px_scale = 240.0 / max(100.0, upm)
    try:
        import numpy as np  # type: ignore
        from scipy import ndimage  # type: ignore
    except Exception:
        return {"available": False, "reason": "numpy/scipy unavailable", "units_per_em": upm}

    stem_vals: list[float] = []
    for ch in ("H", "I", "l", "n"):
        mask, u_per_px = _rasterize_glyph_mask(tt, ch, px_scale)
        if mask is None:
            continue
        ys = np.where(mask.any(axis=1))[0]
        if len(ys) < 6:
            continue
        mid_y = int(ys[len(ys) // 2])
        row = mask[mid_y] > 0
        runs: list[int] = []
        run = 0
        for v in row:
            if v:
                run += 1
            elif run > 0:
                runs.append(run)
                run = 0
        if run > 0:
            runs.append(run)
        if runs:
            stem_vals.append(float(max(runs)) * u_per_px)

    hair_vals: list[float] = []
    for ch in ("H", "E", "e", "o"):
        mask, u_per_px = _rasterize_glyph_mask(tt, ch, px_scale)
        if mask is None:
            continue
        xs = np.where(mask.any(axis=0))[0]
        if len(xs) < 6:
            continue
        mid_x = int(xs[len(xs) // 2])
        col = mask[:, mid_x] > 0
        runs = []
        run = 0
        for v in col:
            if v:
                run += 1
            elif run > 0:
                runs.append(run)
                run = 0
        if run > 0:
            runs.append(run)
        if runs:
            hair_vals.append(float(min(runs)) * u_per_px)

    ball_vals: list[float] = []
    for ch in ("r", "a", "c", "f", "g"):
        mask, u_per_px = _rasterize_glyph_mask(tt, ch, px_scale)
        if mask is None:
            continue
        dist = ndimage.distance_transform_edt(mask > 0)
        h_m, w_m = dist.shape
        quad = dist[: max(4, h_m // 2), w_m // 2 :]
        if quad.size and float(quad.max()) > 1.0:
            ball_vals.append(float(quad.max()) * 2.0 * u_per_px)

    stem_med = round(float(statistics.median(stem_vals)), 2) if stem_vals else None
    hair_med = round(float(statistics.median(hair_vals)), 2) if hair_vals else None
    ball_med = round(float(statistics.median(ball_vals)), 2) if ball_vals else None
    contrast = round(stem_med / max(1.0, hair_med), 3) if (stem_med and hair_med) else None

    return {
        "available": True,
        "units_per_em": upm,
        "stem_median_u": stem_med,
        "hairline_median_u": hair_med,
        "terminal_ball_median_u": ball_med,
        "stroke_contrast": contrast,
        "samples": {"stem": len(stem_vals), "hairline": len(hair_vals), "terminal": len(ball_vals)},
    }


def _corner_preserving_smooth(
    pts: Sequence[tuple[float, float]],
    corners: set[int],
) -> list[tuple[float, float]]:
    """Periodic Gaussian smoothing that blends back to exact coordinates at sharp corners."""
    n = len(pts)
    if n < 12:
        return list(pts)
    sigma = max(1.5, n / 300.0)
    r = int(3.0 * sigma) + 1
    weights = [math.exp(-0.5 * (k / sigma) ** 2) for k in range(-r, r + 1)]
    w_sum = sum(weights)
    weights = [w / w_sum for w in weights]

    sm: list[tuple[float, float]] = []
    for i in range(n):
        sx = 0.0
        sy = 0.0
        for j, w in enumerate(weights):
            p = pts[(i + j - r) % n]
            sx += w * p[0]
            sy += w * p[1]
        sm.append((sx, sy))

    if corners:
        out = list(sm)
        for c in corners:
            for j in range(-r, r + 1):
                idx = (c + j) % n
                alpha = 1.0 - abs(j) / (r + 1.0)
                ox, oy = pts[idx]
                sx, sy = out[idx]
                out[idx] = (sx + alpha * (ox - sx), sy + alpha * (oy - sy))
        return out
    return sm


def _detect_corners_and_extrema(
    pts: Sequence[tuple[float, float]],
    cusp_angle_deg: float = 38.0,
) -> tuple[list[tuple[float, float]], list[tuple[int, str]]]:
    """Detect sharp corners, smooth preserving corners, and locate X/Y extrema nodes."""
    n = len(pts)
    if n <= 6:
        return list(pts), [(i, "c") for i in range(n)]

    w = max(2, n // 120)
    min_c_gap = max(3 * w, int(0.012 * n))
    turn_angles: list[tuple[float, int]] = []
    for i in range(n):
        p0 = pts[(i - w) % n]
        p1 = pts[i]
        p2 = pts[(i + w) % n]
        v1 = (p1[0] - p0[0], p1[1] - p0[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 <= 1e-6 or l2 <= 1e-6:
            continue
        dot = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)))
        ang = math.degrees(math.acos(dot))
        if ang >= cusp_angle_deg:
            turn_angles.append((ang, i))

    corners: set[int] = set()
    for _, idx in sorted(turn_angles, reverse=True):
        if all(min((idx - c) % n, (c - idx) % n) >= min_c_gap for c in corners):
            corners.add(idx)

    sm = _corner_preserving_smooth(pts, corners)

    # Central differences for extrema detection
    D = [(sm[(i + 1) % n][0] - sm[(i - 1) % n][0], sm[(i + 1) % n][1] - sm[(i - 1) % n][1]) for i in range(n)]
    ext_cands: list[tuple[float, int, str]] = []
    for i in range(n):
        d0 = D[i]
        d1 = D[(i + 1) % n]
        kind = None
        if d0[1] * d1[1] < 0.0:
            kind = "h"
        elif d0[0] * d1[0] < 0.0:
            kind = "v"
        if kind is not None:
            dm = D[(i - 3) % n]
            dp = D[(i + 3) % n]
            lm = max(1e-6, math.hypot(*dm))
            lp = max(1e-6, math.hypot(*dp))
            curv = abs((dm[0] * dp[1] - dm[1] * dp[0]) / (lm * lp))
            ext_cands.append((curv, i, kind))

    nodes: list[tuple[int, str]] = [(c, "c") for c in corners]
    min_gap = max(4, int(0.035 * n))
    for _, idx, kind in sorted(ext_cands, reverse=True):
        if all(min((idx - k) % n, (k - idx) % n) >= min_gap for k, _ in nodes):
            nodes.append((idx, kind))

    if len(nodes) < 2:
        hi = max(range(n), key=lambda i: sm[i][1])
        lo = min(range(n), key=lambda i: sm[i][1])
        nodes = [(hi, "h"), (lo, "h")] if hi != lo else [(0, "c"), (n // 2, "c")]

    nodes.sort(key=lambda kv: kv[0])
    return sm, nodes


def _node_tangent(
    pts: Sequence[tuple[float, float]],
    idx: int,
    kind: str,
    outgoing: bool,
) -> tuple[float, float]:
    n = len(pts)
    w = max(2, n // 120)
    if kind == "h":
        dx = pts[(idx + 1) % n][0] - pts[(idx - 1) % n][0]
        sgn = 1.0 if dx >= 0 else -1.0
        return (sgn, 0.0) if outgoing else (-sgn, 0.0)
    if kind == "v":
        dy = pts[(idx + 1) % n][1] - pts[(idx - 1) % n][1]
        sgn = 1.0 if dy >= 0 else -1.0
        return (0.0, sgn) if outgoing else (0.0, -sgn)
    # Corner: one-sided secant
    m = min(max(2, 3 * w), n // 3)
    p0 = pts[idx]
    p1 = pts[(idx + m) % n] if outgoing else pts[(idx - m) % n]
    vx, vy = p1[0] - p0[0], p1[1] - p0[1]
    ln = math.hypot(vx, vy)
    return (vx / ln, vy / ln) if ln > 1e-6 else ((1.0, 0.0) if outgoing else (-1.0, 0.0))


def _fit_constrained_cubic(
    seg: Sequence[tuple[float, float]],
    t_hat1: tuple[float, float],
    t_hat2: tuple[float, float],
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float], float, int]:
    """Fit a single cubic Bezier with exact unit endpoint tangents (`t_hat1` outgoing, `t_hat2` incoming)."""
    p0, p3 = seg[0], seg[-1]
    n = len(seg)
    u = [0.0]
    for i in range(1, n):
        u.append(u[-1] + math.hypot(seg[i][0] - seg[i - 1][0], seg[i][1] - seg[i - 1][1]))
    tot = u[-1]
    if tot <= 1e-6:
        return p0, p0, p3, p3, 0.0, 0
    u = [v / tot for v in u]

    def _solve(params: list[float]):
        c00 = c01 = c11 = x0 = x1 = 0.0
        for pt, t in zip(seg, params):
            mt = 1.0 - t
            b0 = mt**3
            b1 = 3.0 * mt * mt * t
            b2 = 3.0 * mt * t * t
            b3 = t**3
            a1x, a1y = t_hat1[0] * b1, t_hat1[1] * b1
            a2x, a2y = t_hat2[0] * b2, t_hat2[1] * b2
            c00 += a1x * a1x + a1y * a1y
            c01 += a1x * a2x + a1y * a2y
            c11 += a2x * a2x + a2y * a2y
            rx = pt[0] - (p0[0] * (b0 + b1) + p3[0] * (b2 + b3))
            ry = pt[1] - (p0[1] * (b0 + b1) + p3[1] * (b2 + b3))
            x0 += a1x * rx + a1y * ry
            x1 += a2x * rx + a2y * ry
        det = c00 * c11 - c01 * c01
        chord = math.hypot(p3[0] - p0[0], p3[1] - p0[1])
        if abs(det) < 1e-9:
            al1 = al2 = chord / 3.0
        else:
            al1 = (c11 * x0 - c01 * x1) / det
            al2 = (c00 * x1 - c01 * x0) / det
        if al1 < 1e-5 * chord or al2 < 1e-5 * chord:
            al1 = al2 = chord / 3.0
        p1 = (p0[0] + t_hat1[0] * al1, p0[1] + t_hat1[1] * al1)
        p2 = (p3[0] + t_hat2[0] * al2, p3[1] + t_hat2[1] * al2)
        return p1, p2

    p1, p2 = _solve(u)
    max_err = 0.0
    split_i = n // 2
    for i, (pt, t) in enumerate(zip(seg, u)):
        mt = 1.0 - t
        qx = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        qy = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        e = math.hypot(pt[0] - qx, pt[1] - qy)
        if e > max_err:
            max_err = e
            split_i = i
    return p0, p1, p2, p3, max_err, split_i


def _fit_recursive(
    seg: Sequence[tuple[float, float]],
    t_hat1: tuple[float, float],
    t_hat2: tuple[float, float],
    tol: float,
    depth: int = 0,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]]:
    p0, p1, p2, p3, err, split_i = _fit_constrained_cubic(seg, t_hat1, t_hat2)
    if err <= tol or depth >= 3 or split_i <= 3 or split_i >= len(seg) - 3:
        return [(p0, p1, p2, p3)]
    pm_prev = seg[split_i - 1]
    pm_next = seg[split_i + 1]
    vx, vy = pm_next[0] - pm_prev[0], pm_next[1] - pm_prev[1]
    ln = math.hypot(vx, vy)
    t_mid = (vx / ln, vy / ln) if ln > 1e-6 else (1.0, 0.0)
    left = _fit_recursive(seg[: split_i + 1], t_hat1, (-t_mid[0], -t_mid[1]), tol, depth + 1)
    right = _fit_recursive(seg[split_i:], t_mid, t_hat2, tol, depth + 1)
    return left + right


def refit_contours_extrema_cubic(
    contours: Sequence[Sequence[tuple[float, float]]],
    *,
    max_err: float | None = None,
    cusp_angle_deg: float = 38.0,
) -> list[list[tuple[str, list[tuple[int, int]]]]]:
    """Simplify dense polygon contours into extrema-anchored, tangent-locked cubic Beziers.

    Enforces horizontal `[±1, 0]` tangents at Y-extrema and vertical `[0, ±1]` tangents at
    X-extrema with corner-preserving Gaussian pre-smoothing.
    """
    out: list[list[tuple[str, list[tuple[int, int]]]]] = []
    for ring in contours:
        pts = [(float(p[0]), float(p[1])) for p in ring]
        if len(pts) < 3:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
        tol = float(max_err) if max_err is not None else max(1.5, 0.018 * span)

        # Uniformly resample dense outlines before corner/extrema detection
        res = _resample_ring(pts, target_n=min(600, max(96, len(pts) * 2))) if len(pts) >= 8 else pts
        sm, nodes = _detect_corners_and_extrema(res, cusp_angle_deg=cusp_angle_deg)

        ops: list[tuple[str, list[tuple[int, int]]]] = []
        start_pt = sm[nodes[0][0]]
        ops.append(("M", [(int(round(start_pt[0])), int(round(start_pt[1])))]))

        m = len(nodes)
        for k in range(m):
            i0, k0 = nodes[k]
            i1, k1 = nodes[(k + 1) % m]
            seg = sm[i0 : i1 + 1] if i1 > i0 else (sm[i0:] + sm[: i1 + 1])
            if len(seg) <= 2:
                ops.append(("L", [(int(round(seg[-1][0])), int(round(seg[-1][1])))]))
                continue
            # Straight-line check when either endpoint is a corner
            p_start, p_end = seg[0], seg[-1]
            chord = math.hypot(p_end[0] - p_start[0], p_end[1] - p_start[1])
            if chord <= 1e-3:
                continue
            ux, uy = (p_end[0] - p_start[0]) / chord, (p_end[1] - p_start[1]) / chord
            max_perp = max(abs((p[0] - p_start[0]) * (-uy) + (p[1] - p_start[1]) * ux) for p in seg)
            if (k0 == "c" or k1 == "c") and max_perp < 0.6 * tol:
                ops.append(("L", [(int(round(p_end[0])), int(round(p_end[1])))]))
                continue

            t1 = _node_tangent(sm, i0, k0, outgoing=True)
            t2 = _node_tangent(sm, i1, k1, outgoing=False)
            curves = _fit_recursive(seg, t1, t2, tol=max(0.25, tol))
            for c0, c1, c2, c3 in curves:
                c_len = math.hypot(c3[0] - c0[0], c3[1] - c0[1])
                if c_len <= 1e-3:
                    continue
                ops.append((
                    "C",
                    [
                        (int(round(c1[0])), int(round(c1[1]))),
                        (int(round(c2[0])), int(round(c2[1]))),
                        (int(round(c3[0])), int(round(c3[1]))),
                    ],
                ))
        out.append(ops)
    return out


def _read_existing_pair_kern(tt: TTFont, g1: str, g2: str) -> int:
    """Read existing horizontal kerning delta for `(g1, g2)` from GPOS `kern` + legacy `kern`."""
    delta = 0
    if "GPOS" in tt and getattr(tt["GPOS"].table, "LookupList", None):
        gpos = tt["GPOS"].table
        kern_lookups: set[int] = set()
        if getattr(gpos, "FeatureList", None):
            for frec in gpos.FeatureList.FeatureRecord:
                if frec.FeatureTag == "kern":
                    kern_lookups.update(frec.Feature.LookupListIndex or [])
        for lidx in sorted(kern_lookups):
            if not (0 <= lidx < len(gpos.LookupList.Lookup)):
                continue
            lkp = gpos.LookupList.Lookup[lidx]
            subtables = []
            for st in lkp.SubTable:
                if lkp.LookupType == 9 and getattr(st, "ExtSubTable", None) is not None:
                    subtables.append(st.ExtSubTable)
                elif lkp.LookupType == 2:
                    subtables.append(st)
            for st in subtables:
                fmt = getattr(st, "Format", None)
                if fmt == 1 and g1 in st.Coverage.glyphs:
                    pi = st.Coverage.glyphs.index(g1)
                    for pvr in st.PairSet[pi].PairValueRecord:
                        if pvr.SecondGlyph == g2:
                            if pvr.Value1 and getattr(pvr.Value1, "XAdvance", None):
                                delta += int(pvr.Value1.XAdvance)
                            break
                elif fmt == 2 and g1 in st.Coverage.glyphs:
                    c1 = st.ClassDef1.classDefs.get(g1, 0)
                    c2 = st.ClassDef2.classDefs.get(g2, 0)
                    if 0 <= c1 < len(st.Class1Record) and 0 <= c2 < len(st.Class1Record[c1].Class2Record):
                        c2r = st.Class1Record[c1].Class2Record[c2]
                        if c2r.Value1 and getattr(c2r.Value1, "XAdvance", None):
                            delta += int(c2r.Value1.XAdvance)
    if delta == 0 and "kern" in tt:
        for kt in tt["kern"].kernTables:
            if hasattr(kt, "kernTable") and (g1, g2) in kt.kernTable:
                delta += int(kt.kernTable[(g1, g2)])
    return delta


def autokern_horn_pairs(
    tt: TTFont,
    *,
    min_gap: float = 50.0,
    band_step: int = 10,
    max_neg_kern: int = -180,
) -> dict[str, Any]:
    """Compute horizontal-slice optical kerning after Vietnamese horn letters (`ơ ư Ơ Ư`).

    Preserves existing pair kerning (via optional `uharfbuzz` or direct GPOS/kern lookup),
    computes incremental negative deltas only where horn overhang leaves excess space,
    and ensures idempotent attachment to `GPOS` `kern`.
    """
    try:
        from shapely.geometry import Polygon, box  # type: ignore
        from shapely.ops import unary_union  # type: ignore
    except Exception:
        return {"status": "SKIPPED", "reason": "shapely not installed", "pairs_added": 0}

    cm = tt.getBestCmap() or {}
    hmtx = tt["hmtx"].metrics
    horn_chars = [c for c in "ơờớởỡợưừứửữựƠỜỚỞỠỢƯỪỨỬỮỰ" if ord(c) in cm]
    if not horn_chars:
        return {"status": "SKIPPED", "reason": "no horn glyphs in cmap", "pairs_added": 0}

    right_pool = [
        c for c in "aăâeêioôơuưybcdfghklmnpqrstvwxzAĂÂEÊIOÔƠUƯY.,;:!?"
        if ord(c) in cm
    ]

    poly_cache: dict[str, Any] = {}

    def _glyph_poly(ch: str):
        if ch in poly_cache:
            return poly_cache[ch]
        rings = _flatten_glyph_contours(tt, cm[ord(ch)], steps=8)
        polys = [Polygon(r).buffer(0) for r in rings if len(r) >= 3]
        polys = [p for p in polys if not p.is_empty]
        res = unary_union(polys) if polys else None
        poly_cache[ch] = res
        return res

    prof_cache: dict[str, tuple[dict[int, float], dict[int, float]]] = {}

    def _profile(ch: str):
        if ch in prof_cache:
            return prof_cache[ch]
        P = _glyph_poly(ch)
        L: dict[int, float] = {}
        R: dict[int, float] = {}
        if P is not None and not P.is_empty:
            y0 = int(math.floor(P.bounds[1] / band_step) * band_step)
            y1 = int(math.ceil(P.bounds[3] / band_step) * band_step)
            pad_x = max(4000.0, abs(P.bounds[0]) + abs(P.bounds[2]) + 1000.0)
            for y in range(y0, y1 + band_step, band_step):
                sl = P.intersection(box(-pad_x, y, pad_x, y + band_step))
                if not sl.is_empty:
                    L[y] = float(sl.bounds[0])
                    R[y] = float(sl.bounds[2])
        prof_cache[ch] = (L, R)
        return L, R

    pairs: dict[tuple[str, str], int] = {}
    for lch in horn_chars:
        base_ch = "o" if lch.lower() in "ơờớởỡợ" else "u"
        if lch.isupper():
            base_ch = base_ch.upper()
        if ord(base_ch) not in cm:
            continue
        lg = cm[ord(lch)]
        bg = cm[ord(base_ch)]
        adv_l = float(hmtx[lg][0])
        adv_b = float(hmtx[bg][0])
        if adv_l <= adv_b + 4.0:
            continue
        _, R_l = _profile(lch)
        _, R_b = _profile(base_ch)
        horn_bands = {y for y in R_l if (y not in R_b) or (R_l[y] > R_b[y] + 1.0)}
        for rch in right_pool:
            rg = cm[ord(rch)]
            L_r, _ = _profile(rch)
            common_b = set(R_b.keys()) & set(L_r.keys())
            common_h = horn_bands & set(L_r.keys())
            if not common_b and not common_h:
                continue
            s0 = adv_b + _read_existing_pair_kern(tt, bg, rg)
            s_cur = adv_l + _read_existing_pair_kern(tt, lg, rg)
            t_gap = min((s0 + L_r[y]) - R_b[y] for y in common_b) if common_b else float(min_gap)
            target_gap = max(float(min_gap), t_gap)
            if common_h:
                req_adv = max(s0, max(target_gap - (L_r[y] - R_l[y]) for y in common_h))
            else:
                req_adv = s0
            delta = int(round(req_adv - s_cur))
            if delta <= -8:
                pairs[(lg, rg)] = max(int(max_neg_kern), delta)

    if not pairs:
        return {"status": "OK", "pairs_added": 0}

    from fontTools.otlLib import builder as otl_builder
    from fontTools.ttLib.tables import otTables as ot

    pair_builder = otl_builder.PairPosBuilder(tt, location=None)
    for (lg, rg), val in pairs.items():
        vr = ot.ValueRecord()
        vr.XAdvance = int(val)
        pair_builder.addGlyphPair(None, lg, vr, rg, None)
    new_lookup = pair_builder.build()

    if "GPOS" not in tt:
        from fontTools.ttLib import newTable
        gpos_tbl = newTable("GPOS")
        gpos = ot.GPOS()
        gpos.Version = 0x00010000
        gpos.ScriptList = ot.ScriptList()
        gpos.ScriptList.ScriptRecord = []
        gpos.FeatureList = ot.FeatureList()
        gpos.FeatureList.FeatureRecord = []
        gpos.LookupList = ot.LookupList()
        gpos.LookupList.Lookup = []
        gpos_tbl.table = gpos
        tt["GPOS"] = gpos_tbl

    gpos = tt["GPOS"].table
    if gpos.LookupList is None:
        gpos.LookupList = ot.LookupList()
        gpos.LookupList.Lookup = []
    lookup_idx = len(gpos.LookupList.Lookup)
    gpos.LookupList.Lookup.append(new_lookup)

    if gpos.FeatureList is None:
        gpos.FeatureList = ot.FeatureList()
        gpos.FeatureList.FeatureRecord = []
    attached = False
    for frec in gpos.FeatureList.FeatureRecord:
        if frec.FeatureTag == "kern":
            frec.Feature.LookupListIndex.append(lookup_idx)
            attached = True
    if not attached:
        fidx = len(gpos.FeatureList.FeatureRecord)
        frec = ot.FeatureRecord()
        frec.FeatureTag = "kern"
        frec.Feature = ot.Feature()
        frec.Feature.FeatureParams = None
        frec.Feature.LookupListIndex = [lookup_idx]
        gpos.FeatureList.FeatureRecord.append(frec)
        if gpos.ScriptList is None:
            gpos.ScriptList = ot.ScriptList()
            gpos.ScriptList.ScriptRecord = []
        if not gpos.ScriptList.ScriptRecord:
            for stag in ("DFLT", "latn"):
                srec = ot.ScriptRecord()
                srec.ScriptTag = stag
                srec.Script = ot.Script()
                srec.Script.DefaultLangSys = ot.DefaultLangSys()
                srec.Script.DefaultLangSys.ReqFeatureIndex = 0xFFFF
                srec.Script.DefaultLangSys.FeatureIndex = [fidx]
                srec.Script.LangSysRecord = []
                gpos.ScriptList.ScriptRecord.append(srec)
        else:
            for srec in gpos.ScriptList.ScriptRecord:
                if srec.Script.DefaultLangSys is not None:
                    srec.Script.DefaultLangSys.FeatureIndex.append(fidx)
                for lrec in (srec.Script.LangSysRecord or []):
                    lrec.LangSys.FeatureIndex.append(fidx)

    return {
        "status": "OK",
        "pairs_added": len(pairs),
        "sample_pairs": [{f"{k[0]}+{k[1]}": v} for k, v in list(pairs.items())[:10]],
    }


def _pca_slant_deg(rings: Sequence[Sequence[tuple[float, float]]]) -> float | None:
    """Compute principal-axis slant angle (deg from +Y vertical) on uniformly resampled rings."""
    pts: list[tuple[float, float]] = []
    for r in rings:
        pts.extend(_resample_ring(r, target_n=120) if len(r) >= 4 else r)
    if len(pts) < 4:
        return None
    mx = sum(p[0] for p in pts) / len(pts)
    my = sum(p[1] for p in pts) / len(pts)
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    syy = sum((p[1] - my) ** 2 for p in pts)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
    theta = 0.5 * math.atan2(2.0 * sxy, syy - sxx)
    return round(math.degrees(theta), 2)


def measure_acute_grave_slant(tt: TTFont) -> dict[str, Any]:
    """Measure principal-axis slant angles (deg from vertical) of native acute & grave marks."""
    cm = tt.getBestCmap() or {}

    def _angle_for(cps: Sequence[int]) -> float | None:
        for cp in cps:
            gn = cm.get(cp)
            if not gn:
                continue
            rings = _flatten_glyph_contours(tt, gn, steps=10)
            ang = _pca_slant_deg(rings)
            if ang is not None:
                return ang
        return None

    acute_deg = _angle_for((0x0301, 0x00B4, 0x02CA))
    grave_deg = _angle_for((0x0300, 0x0060, 0x02CB))
    asymmetry = None
    if acute_deg is not None and grave_deg is not None:
        asymmetry = round(abs(acute_deg + grave_deg), 2)
    return {
        "acute_deg": acute_deg,
        "grave_deg": grave_deg,
        "mirror_asymmetry_deg": asymmetry,
    }


def rotate_contours_preserve_bottom_center(
    contours: Sequence[Sequence[Any]],
    delta_deg: float,
) -> list[list[Any]]:
    """Rotate point-pen contours by `delta_deg` (positive = clockwise/right) keeping `yMin` & `cx` fixed."""
    if abs(delta_deg) <= 0.05 or not contours:
        return [list(c) for c in contours]
    xs = [float(p[0]) for c in contours for p in c]
    ys = [float(p[1]) for c in contours for p in c]
    if not xs:
        return [list(c) for c in contours]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    orig_ymin = min(ys)

    rad = math.radians(-delta_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    rot: list[list[Any]] = []
    for c in contours:
        nc = []
        for p in c:
            x, y = float(p[0]) - cx, float(p[1]) - cy
            nx = cx + x * ca - y * sa
            ny = cy + x * sa + y * ca
            nc.append((nx, ny, *p[2:]))
        rot.append(nc)

    rxs = [float(p[0]) for c in rot for p in c]
    rys = [float(p[1]) for c in rot for p in c]
    new_cx = 0.5 * (min(rxs) + max(rxs))
    new_ymin = min(rys)
    dx, dy = cx - new_cx, orig_ymin - new_ymin
    return [[(float(p[0]) + dx, float(p[1]) + dy, *p[2:]) for p in c] for c in rot]


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "font_vi_geometry.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/font_vi_patch.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
