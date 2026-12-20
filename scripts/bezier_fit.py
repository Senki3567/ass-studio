#!/usr/bin/env python3
"""Pure-Python 2D cubic Bezier fitting (Philip J. Schneider, Graphics Gems 1990).

Shared by `surface_warp.py` (post-warp drawing refit) and `shape_ops.py`
(`mask_to_ass_bezier`) with zero third-party dependencies.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

# ---------------------------------------------------------------------------
# 2a. Post-Warp Cubic Bezier Refit (Philip J. Schneider, Graphics Gems 1990)
# ---------------------------------------------------------------------------

def _v2_sub(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] - b[0], a[1] - b[1])


def _v2_add(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] + b[0], a[1] + b[1])


def _v2_scale(a: tuple[float, float], s: float) -> tuple[float, float]:
    return (a[0] * s, a[1] * s)


def _v2_dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _v2_len(a: tuple[float, float]) -> float:
    return math.hypot(a[0], a[1])


def _v2_norm(a: tuple[float, float]) -> tuple[float, float]:
    l = math.hypot(a[0], a[1])
    if l <= 1e-12:
        return (0.0, 0.0)
    return (a[0] / l, a[1] / l)


def _eval_cubic_pt(bez: Sequence[tuple[float, float]], t: float) -> tuple[float, float]:
    mt = 1.0 - t
    b0 = mt * mt * mt
    b1 = 3.0 * mt * mt * t
    b2 = 3.0 * mt * t * t
    b3 = t * t * t
    return (
        b0 * bez[0][0] + b1 * bez[1][0] + b2 * bez[2][0] + b3 * bez[3][0],
        b0 * bez[0][1] + b1 * bez[1][1] + b2 * bez[2][1] + b3 * bez[3][1],
    )


def _eval_cubic_d1(bez: Sequence[tuple[float, float]], t: float) -> tuple[float, float]:
    mt = 1.0 - t
    d0 = _v2_sub(bez[1], bez[0])
    d1 = _v2_sub(bez[2], bez[1])
    d2 = _v2_sub(bez[3], bez[2])
    c0, c1, c2 = 3.0 * mt * mt, 6.0 * mt * t, 3.0 * t * t
    return (c0 * d0[0] + c1 * d1[0] + c2 * d2[0], c0 * d0[1] + c1 * d1[1] + c2 * d2[1])


def _eval_cubic_d2(bez: Sequence[tuple[float, float]], t: float) -> tuple[float, float]:
    mt = 1.0 - t
    a = _v2_sub(_v2_sub(bez[2], bez[1]), _v2_sub(bez[1], bez[0]))
    b = _v2_sub(_v2_sub(bez[3], bez[2]), _v2_sub(bez[2], bez[1]))
    c0, c1 = 6.0 * mt, 6.0 * t
    return (c0 * a[0] + c1 * b[0], c0 * a[1] + c1 * b[1])


def _chord_length_params(pts: Sequence[tuple[float, float]]) -> list[float]:
    u = [0.0]
    for i in range(1, len(pts)):
        u.append(u[-1] + _v2_len(_v2_sub(pts[i], pts[i - 1])))
    total = u[-1]
    if total <= 1e-12:
        n = max(1, len(pts) - 1)
        return [i / float(n) for i in range(len(pts))]
    return [v / total for v in u]


def _generate_cubic_from_tangents(
    pts: Sequence[tuple[float, float]],
    u: Sequence[float],
    t_hat1: tuple[float, float],
    t_hat2: tuple[float, float],
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]:
    p0, p3 = pts[0], pts[-1]
    c00 = c01 = c11 = x0 = x1 = 0.0
    for pt, t in zip(pts, u):
        mt = 1.0 - t
        b0 = mt * mt * mt
        b1 = 3.0 * mt * mt * t
        b2 = 3.0 * mt * t * t
        b3 = t * t * t
        a1 = _v2_scale(t_hat1, b1)
        a2 = _v2_scale(t_hat2, b2)
        c00 += _v2_dot(a1, a1)
        c01 += _v2_dot(a1, a2)
        c11 += _v2_dot(a2, a2)
        base_x = (b0 + b1) * p0[0] + (b2 + b3) * p3[0]
        base_y = (b0 + b1) * p0[1] + (b2 + b3) * p3[1]
        tmp = (pt[0] - base_x, pt[1] - base_y)
        x0 += _v2_dot(a1, tmp)
        x1 += _v2_dot(a2, tmp)
    det_c0_c1 = c00 * c11 - c01 * c01
    det_c0_x = c00 * x1 - c01 * x0
    det_x_c1 = x0 * c11 - x1 * c01
    alpha_l = 0.0 if abs(det_c0_c1) < 1e-12 else (det_x_c1 / det_c0_c1)
    alpha_r = 0.0 if abs(det_c0_c1) < 1e-12 else (det_c0_x / det_c0_c1)
    seg_len = _v2_len(_v2_sub(p3, p0))
    eps = 1e-6 * max(1.0, seg_len)
    max_alpha = max(seg_len * 1.25, 1.0)
    if alpha_l < eps or alpha_r < eps or alpha_l > max_alpha or alpha_r > max_alpha:
        alpha_l = alpha_r = seg_len / 3.0
    p1 = _v2_add(p0, _v2_scale(t_hat1, alpha_l))
    p2 = _v2_add(p3, _v2_scale(t_hat2, alpha_r))
    return (p0, p1, p2, p3)


def _fit_cubic_recursive(
    pts: Sequence[tuple[float, float]],
    t_hat1: tuple[float, float],
    t_hat2: tuple[float, float],
    max_err_sq: float,
    depth: int = 0,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]]:
    n = len(pts)
    if n == 2:
        dist = _v2_len(_v2_sub(pts[1], pts[0])) / 3.0
        return [(pts[0], _v2_add(pts[0], _v2_scale(t_hat1, dist)), _v2_add(pts[1], _v2_scale(t_hat2, dist)), pts[1])]

    u = _chord_length_params(pts)
    bez = _generate_cubic_from_tangents(pts, u, t_hat1, t_hat2)

    def _max_err(cur_bez, cur_u) -> tuple[float, int]:
        max_d = 0.0
        split_i = n // 2
        for i in range(1, n - 1):
            q = _eval_cubic_pt(cur_bez, cur_u[i])
            d2 = (q[0] - pts[i][0]) ** 2 + (q[1] - pts[i][1]) ** 2
            if d2 >= max_d:
                max_d = d2
                split_i = i
        return max_d, split_i

    err_sq, split_idx = _max_err(bez, u)
    if err_sq <= max_err_sq or depth >= 8:
        return [bez]

    # Up to 4 Newton-Raphson reparameterization passes when moderately close
    if err_sq < max(4.0 * max_err_sq, max_err_sq + 4.0):
        for _ in range(4):
            u_new = list(u)
            for i in range(1, n - 1):
                q = _eval_cubic_pt(bez, u[i])
                q1 = _eval_cubic_d1(bez, u[i])
                q2 = _eval_cubic_d2(bez, u[i])
                diff = _v2_sub(q, pts[i])
                num = _v2_dot(diff, q1)
                den = _v2_dot(q1, q1) + _v2_dot(diff, q2)
                if abs(den) > 1e-12:
                    u_new[i] = max(0.0, min(1.0, u[i] - num / den))
            u = u_new
            bez = _generate_cubic_from_tangents(pts, u, t_hat1, t_hat2)
            err_sq, split_idx = _max_err(bez, u)
            if err_sq <= max_err_sq:
                return [bez]

    # Split at point of worst error
    split_idx = max(1, min(n - 2, split_idx))
    v_left = _v2_sub(pts[split_idx - 1], pts[split_idx])
    v_right = _v2_sub(pts[split_idx], pts[split_idx + 1])
    t_center = _v2_norm(_v2_add(v_left, v_right))
    if t_center == (0.0, 0.0):
        t_center = _v2_norm(_v2_sub(pts[split_idx - 1], pts[split_idx + 1]))
    t_center_neg = (-t_center[0], -t_center[1])
    left_c = _fit_cubic_recursive(pts[:split_idx + 1], t_hat1, t_center, max_err_sq, depth + 1)
    right_c = _fit_cubic_recursive(pts[split_idx:], t_center_neg, t_hat2, max_err_sq, depth + 1)
    return left_c + right_c


def _fit_cubic_bezier_schneider(
    points: Sequence[Sequence[float]],
    *,
    max_err: float = 0.6,
    cusp_angle_deg: float = 35.0,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Fit minimal cubic Bezier chain to an ordered 2D polyline (Schneider 1990), splitting at sharp cusps."""
    pts: list[tuple[float, float]] = []
    for p in points:
        pt = (float(p[0]), float(p[1]))
        if not pts or _v2_len(_v2_sub(pt, pts[-1])) > 1e-6:
            pts.append(pt)
    if len(pts) < 2:
        return []
    if len(pts) == 2:
        p0, p1 = pts[0], pts[1]
        return [(p0, (p0[0] + (p1[0] - p0[0]) / 3.0, p0[1] + (p1[1] - p0[1]) / 3.0),
                 (p0[0] + 2.0 * (p1[0] - p0[0]) / 3.0, p0[1] + 2.0 * (p1[1] - p0[1]) / 3.0), p1)]

    # Split polyline at sharp turning angles (corners/cusps)
    cos_thresh = math.cos(math.radians(max(5.0, min(175.0, float(cusp_angle_deg)))))
    split_indices = [0]
    for i in range(1, len(pts) - 1):
        d_prev = _v2_norm(_v2_sub(pts[i], pts[i - 1]))
        d_next = _v2_norm(_v2_sub(pts[i + 1], pts[i]))
        if _v2_dot(d_prev, d_next) < cos_thresh:
            split_indices.append(i)
    split_indices.append(len(pts) - 1)

    err_sq = max(1e-6, float(max_err) ** 2)
    curves: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    for s0, s1 in zip(split_indices[:-1], split_indices[1:]):
        seg = pts[s0:s1 + 1]
        if len(seg) < 2:
            continue
        t1 = _v2_norm(_v2_sub(seg[1], seg[0]))
        t2 = _v2_norm(_v2_sub(seg[-2], seg[-1]))
        curves.extend(_fit_cubic_recursive(seg, t1, t2, err_sq))
    return curves


def _refit_warped_drawing_commands(
    cmds: list[dict[str, Any]],
    *,
    max_err: float = 0.6,
    cusp_angle_deg: float = 35.0,
    scale_f: float = 1.0,
) -> list[dict[str, Any]]:
    """Compress densely subdivided warped ASS drawing commands via Schneider cubic Bezier refit.

    Preserves exact subpath boundaries (`m`, `c`) and sharp cusps (`cusp_angle_deg`),
    and never increases command count on any subpath.
    """
    if len(cmds) <= 4:
        return cmds

    # Group into subpaths starting at 'm'
    subpaths: list[list[dict[str, Any]]] = []
    cur_sp: list[dict[str, Any]] = []
    for c in cmds:
        if c["cmd"] == "m" and cur_sp:
            subpaths.append(cur_sp)
            cur_sp = [c]
        else:
            cur_sp.append(c)
    if cur_sp:
        subpaths.append(cur_sp)

    err_scaled = max(0.05, float(max_err)) * float(scale_f)
    out: list[dict[str, Any]] = []
    for sp in subpaths:
        if len(sp) <= 5 or sp[0]["cmd"] != "m" or not sp[0]["pts"]:
            out.extend(sp)
            continue
        has_close = (sp[-1]["cmd"] == "c")
        body = sp[1:-1] if has_close else sp[1:]
        if len(body) <= 4:
            out.extend(sp)
            continue
        # Sample dense chain of points along the subpath
        chain: list[tuple[float, float]] = [(float(sp[0]["pts"][0][0]), float(sp[0]["pts"][0][1]))]
        valid_body = True
        for seg in body:
            if seg["cmd"] == "l" and len(seg["pts"]) == 1:
                chain.append((float(seg["pts"][0][0]), float(seg["pts"][0][1])))
            elif seg["cmd"] == "b" and len(seg["pts"]) == 3:
                p0 = chain[-1]
                p1 = (float(seg["pts"][0][0]), float(seg["pts"][0][1]))
                p2 = (float(seg["pts"][1][0]), float(seg["pts"][1][1]))
                p3 = (float(seg["pts"][2][0]), float(seg["pts"][2][1]))
                bez = (p0, p1, p2, p3)
                # Sample interior midpoints so refit faithfully tracks curved warped segments
                for t_s in (0.333333, 0.666667, 1.0):
                    chain.append(_eval_cubic_pt(bez, t_s))
            else:
                valid_body = False
                break
        if not valid_body or len(chain) < 4:
            out.extend(sp)
            continue
        fitted = _fit_cubic_bezier_schneider(chain, max_err=err_scaled, cusp_angle_deg=cusp_angle_deg)
        if not fitted or len(fitted) >= len(body):
            out.extend(sp)
            continue
        refit_sp: list[dict[str, Any]] = [{"cmd": "m", "pts": [[fitted[0][0][0], fitted[0][0][1]]]}]
        line_tol = max(1e-3, 0.05 * err_scaled)
        for p0, p1, p2, p3 in fitted:
            chord = _v2_sub(p3, p0)
            chord_len = _v2_len(chord)
            is_straight = chord_len <= 1e-6
            if not is_straight:
                ux, uy = chord[0] / chord_len, chord[1] / chord_len
                d1 = abs((p1[0] - p0[0]) * (-uy) + (p1[1] - p0[1]) * ux)
                d2 = abs((p2[0] - p0[0]) * (-uy) + (p2[1] - p0[1]) * ux)
                t1 = (p1[0] - p0[0]) * ux + (p1[1] - p0[1]) * uy
                t2 = (p2[0] - p0[0]) * ux + (p2[1] - p0[1]) * uy
                if d1 <= line_tol and d2 <= line_tol and 0.0 <= t1 <= chord_len and 0.0 <= t2 <= chord_len:
                    is_straight = True
            if is_straight:
                refit_sp.append({"cmd": "l", "pts": [[p3[0], p3[1]]]})
            else:
                refit_sp.append({"cmd": "b", "pts": [[p1[0], p1[1]], [p2[0], p2[1]], [p3[0], p3[1]]]})
        if has_close:
            refit_sp.append({"cmd": "c", "pts": []})
        out.extend(refit_sp)
    return out


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "bezier_fit.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/shape_ops.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
