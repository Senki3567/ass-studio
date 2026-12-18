#!/usr/bin/env python3
"""Geometry and wipe primitives for ASS vector drawings (P1.2 + P2.1).

Library + thin CLI. Zero new mandatory pip dependencies: uses NumPy and OpenCV
(already in requirements.txt). Optional `shapely` is strictly lazy-imported
inside the `boolean` handler with an actionable error message and optional
`--fallback-raster` OpenCV mask mode.

Subcommands:
  normalize       Shift an ASS drawing to [0..w]x[0..h] (xmin == 0, ymin == 0).
  mask-to-ass     Convert a raster mask image into an ASS drawing (RETR_CCOMP).
  clip-halfplane  Clip an ASS drawing against half-plane a*x + b*y + c >= 0.
  feathered-wipe  Generate N disjoint tilted parallelogram \\clip strips.
  boolean         Union/difference/intersection/xor of two ASS drawings.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
from typing import Iterable, Sequence

# Ensure sibling scripts/ imports work regardless of invocation cwd.
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from motion_studio import parse_ass_drawing_commands, transform_ass_drawing

_TOKEN_RE = re.compile(r"[mnlbspc]|-?\d+(?:\.\d+)?", re.IGNORECASE)
_CMD_TOKENS = frozenset({"m", "n", "l", "b", "s", "p", "c"})
_BOOL_OPS = ("union", "difference", "intersection", "xor")
_MAX_RASTER_PIXELS = 64_000_000


# ---------------------------------------------------------------------------
# Lazy third-party loaders
# ---------------------------------------------------------------------------

def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("shape_ops requires numpy in this Python interpreter") from exc
    return np


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("shape_ops requires opencv-python (cv2) for this operation") from exc
    return cv2


# ---------------------------------------------------------------------------
# Low-level ASS drawing & polygon helpers
# ---------------------------------------------------------------------------

def _scale_factor(p_scale: int) -> float:
    scale_int = int(p_scale)
    if scale_int < 1 or scale_int > 4:
        raise ValueError(f"p_scale must be an integer in 1..4, got {p_scale!r}")
    return float(1 << (scale_int - 1))


def fmt_num(value: float, precision: int = 2) -> str:
    """Format a coordinate cleanly, avoiding '-0' and bare '-' tokens."""
    if not math.isfinite(value):
        raise ValueError(f"Non-finite coordinate: {value!r}")
    if precision <= 0:
        iv = int(round(value))
        return "0" if iv == 0 else str(iv)
    rounded = round(float(value), precision)
    if rounded == 0.0:
        return "0"
    text = f"{rounded:.{precision}f}".rstrip("0").rstrip(".")
    if text in ("", "-", "-0"):
        return "0"
    return text


def _sanitize_drawing_tokens(drawing_str: str) -> str:
    """Normalize any '-' or '-0' tokens emitted by upstream transform_ass_drawing."""
    if not drawing_str:
        return ""
    tokens = drawing_str.split()
    cleaned = ["0" if tok in ("-", "-0") else tok for tok in tokens]
    return " ".join(cleaned)


def _expand_implicit_drawing(drawing_str: str) -> tuple[str, list[tuple[float, float]]]:
    """Expand ASS implicit repeated coordinate lists into explicit commands.

    `motion_studio.parse_ass_drawing_commands` expects one coordinate group per
    command token and ignores coords attached to `s`/`p`. Expanding first lets
    us reuse `parse_ass_drawing_commands` cleanly without mutating
    `motion_studio.py`, while also returning all `(x, y)` pairs (including
    `s`/`p` spline control points) for exact bounding-box computation.
    """
    raw_tokens = _TOKEN_RE.findall(drawing_str or "")
    expanded: list[str] = []
    all_pts: list[tuple[float, float]] = []
    active_cmd: str | None = None
    i = 0
    n = len(raw_tokens)

    while i < n:
        tok = raw_tokens[i].lower()
        if tok in _CMD_TOKENS:
            active_cmd = tok
            if tok == "c":
                expanded.append("c")
                i += 1
                continue
            i += 1
            if tok in ("s", "p"):
                expanded.append(tok)
                # Consume all following coordinate pairs for B-spline commands.
                while i + 1 < n and raw_tokens[i].lower() not in _CMD_TOKENS:
                    x = float(raw_tokens[i])
                    y = float(raw_tokens[i + 1])
                    all_pts.append((x, y))
                    expanded.extend([raw_tokens[i], raw_tokens[i + 1]])
                    i += 2
                continue
            continue

        if active_cmd in ("m", "n"):
            if i + 1 >= n or raw_tokens[i + 1].lower() in _CMD_TOKENS:
                raise ValueError("Odd number of coordinates in ASS drawing command")
            x = float(raw_tokens[i])
            y = float(raw_tokens[i + 1])
            all_pts.append((x, y))
            expanded.extend([active_cmd, raw_tokens[i], raw_tokens[i + 1]])
            # Subsequent implicit pairs after m/n are line-to per ASS convention.
            active_cmd = "l"
            i += 2
        elif active_cmd == "l":
            if i + 1 >= n or raw_tokens[i + 1].lower() in _CMD_TOKENS:
                raise ValueError("Odd number of coordinates in ASS drawing command")
            x = float(raw_tokens[i])
            y = float(raw_tokens[i + 1])
            all_pts.append((x, y))
            expanded.extend(["l", raw_tokens[i], raw_tokens[i + 1]])
            i += 2
        elif active_cmd == "b":
            if i + 5 >= n or any(raw_tokens[i + k].lower() in _CMD_TOKENS for k in range(6)):
                raise ValueError("Cubic Bezier 'b' command requires 6 coordinates per segment")
            for k in (0, 2, 4):
                all_pts.append((float(raw_tokens[i + k]), float(raw_tokens[i + k + 1])))
            expanded.append("b")
            expanded.extend(raw_tokens[i:i + 6])
            i += 6
        else:
            # Stray coordinate before any command token.
            i += 1

    return " ".join(expanded), all_pts


def signed_area(ring: Sequence[tuple[float, float]]) -> float:
    """Shoelace signed area in (x, y) coordinates.

    Positive matches CCW in y-up (CW in screen y-down) and
    `shapely.geometry.polygon.orient(poly, sign=1.0)`.
    """
    n = len(ring)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return 0.5 * acc


def orient_ring(
    ring: Sequence[tuple[float, float]],
    positive: bool = True,
) -> list[tuple[float, float]]:
    """Return ring oriented so signed_area > 0 (positive=True) or < 0 (False)."""
    pts = list(ring)
    area = signed_area(pts)
    if (positive and area < 0.0) or (not positive and area > 0.0):
        pts.reverse()
    return pts


def _dedup_ring(
    pts: Iterable[tuple[float, float]],
    tol: float = 1e-9,
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for x, y in pts:
        if not out or math.hypot(x - out[-1][0], y - out[-1][1]) > tol:
            out.append((float(x), float(y)))
    while len(out) >= 2 and math.hypot(out[-1][0] - out[0][0], out[-1][1] - out[0][1]) <= tol:
        out.pop()
    return out


def _flatten_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int,
) -> list[tuple[float, float]]:
    steps = max(2, int(steps))
    out: list[tuple[float, float]] = []
    x0, y0 = p0
    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3
    for k in range(1, steps + 1):
        t = k / steps
        mt = 1.0 - t
        mt2 = mt * mt
        t2 = t * t
        x = mt2 * mt * x0 + 3.0 * mt2 * t * x1 + 3.0 * mt * t2 * x2 + t2 * t * x3
        y = mt2 * mt * y0 + 3.0 * mt2 * t * y1 + 3.0 * mt * t2 * y2 + t2 * t * y3
        out.append((x, y))
    return out


def drawing_to_polygons(
    drawing_str: str,
    p_scale: int = 1,
    bezier_steps: int = 12,
) -> list[list[tuple[float, float]]]:
    """Parse an ASS drawing string into closed polygon rings in pixel coordinates."""
    if not drawing_str or not drawing_str.strip():
        return []
    factor = _scale_factor(p_scale)
    expanded, _ = _expand_implicit_drawing(drawing_str)
    commands = parse_ass_drawing_commands(expanded)
    rings: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []

    def flush() -> None:
        nonlocal current
        cleaned = _dedup_ring(current)
        if len(cleaned) >= 3:
            rings.append(cleaned)
        current = []

    for item in commands:
        cmd = item["cmd"]
        pts = item["pts"]
        if cmd in ("m", "n"):
            flush()
            if pts:
                current.append((pts[0][0] / factor, pts[0][1] / factor))
        elif cmd == "l":
            if not pts:
                continue
            pt = (pts[0][0] / factor, pts[0][1] / factor)
            current.append(pt)
        elif cmd == "b":
            if len(pts) < 3 or not current:
                continue
            p0 = current[-1]
            p1 = (pts[0][0] / factor, pts[0][1] / factor)
            p2 = (pts[1][0] / factor, pts[1][1] / factor)
            p3 = (pts[2][0] / factor, pts[2][1] / factor)
            current.extend(_flatten_cubic(p0, p1, p2, p3, bezier_steps))
        elif cmd == "c":
            flush()
    flush()
    return rings


def polygons_to_ass(
    polygons: Sequence[Sequence[tuple[float, float]]],
    scale: int = 1,
    precision: int = 2,
) -> str:
    """Serialize closed polygon rings (in pixel space) to an ASS drawing string.

    Returns an empty string for empty or degenerate input (never 'm ').
    """
    factor = _scale_factor(scale)
    parts: list[str] = []
    for ring in polygons:
        scaled = [(float(x) * factor, float(y) * factor) for x, y in ring]
        if precision <= 0:
            quant = [(float(int(round(x))), float(int(round(y)))) for x, y in scaled]
            dedup = _dedup_ring(quant, tol=1e-9)
        else:
            quant = [(round(x, precision), round(y, precision)) for x, y in scaled]
            dedup = _dedup_ring(quant, tol=1e-9)
        if len(dedup) < 3:
            continue
        x0, y0 = dedup[0]
        parts.append("m")
        parts.append(fmt_num(x0, precision))
        parts.append(fmt_num(y0, precision))
        parts.append("l")
        for x, y in dedup[1:]:
            parts.append(fmt_num(x, precision))
            parts.append(fmt_num(y, precision))
    return " ".join(parts)


# ---------------------------------------------------------------------------
# 1. normalize
# ---------------------------------------------------------------------------

def normalize_drawing(
    drawing_str: str,
    p_scale: int = 1,
    precision: int = 2,
) -> dict:
    """Shift an ASS drawing so its bounding box starts strictly at (0, 0).

    Returns JSON-serializable dict with `drawing`, `dx`, `dy`, `w`, `h`,
    `center: [bx, by]` (in pixel space, divided by `2^(p_scale - 1)`), and
    `empty`. Placing the normalized drawing with `\\an5\\pos(px + bx*sx, py + by*sy)`
    matches the original drawing rendered with `\\an7\\pos(px, py)`.
    """
    factor = _scale_factor(p_scale)
    expanded, all_pts = _expand_implicit_drawing(drawing_str)
    # Also parse via motion_studio to validate standard commands.
    parse_ass_drawing_commands(expanded)
    if not all_pts:
        return {
            "schema": "ass-studio.shape-normalize.v1",
            "drawing": "",
            "dx": 0.0,
            "dy": 0.0,
            "w": 0.0,
            "h": 0.0,
            "center": [0.0, 0.0],
            "p_scale": int(p_scale),
            "empty": True,
        }

    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    xmin = min(xs)
    ymin = min(ys)
    xmax = max(xs)
    ymax = max(ys)

    dx = xmin / factor
    dy = ymin / factor
    w = (xmax - xmin) / factor
    h = (ymax - ymin) / factor
    bx = dx + w * 0.5
    by = dy + h * 0.5

    matrix = [
        [1.0, 0.0, -dx],
        [0.0, 1.0, -dy],
        [0.0, 0.0, 1.0],
    ]
    shifted = transform_ass_drawing(
        drawing_str,
        matrix,
        p_scale=int(p_scale),
        precision=int(precision),
    )
    shifted = _sanitize_drawing_tokens(shifted)
    return {
        "schema": "ass-studio.shape-normalize.v1",
        "drawing": shifted,
        "dx": float(dx),
        "dy": float(dy),
        "w": float(w),
        "h": float(h),
        "center": [float(bx), float(by)],
        "p_scale": int(p_scale),
        "empty": False,
    }


# ---------------------------------------------------------------------------
# 2. mask-to-ass
# ---------------------------------------------------------------------------

def mask_to_ass(
    mask,
    epsilon: float = 1.0,
    scale: int = 1,
    threshold: int = 127,
    invert: bool = False,
    min_area: float = 1.0,
    precision: int = 0,
    channel: str = "auto",
) -> dict:
    """Convert a 2D/3D raster mask array into an ASS drawing preserving winding.

    Uses `cv2.findContours(RETR_CCOMP)` + `approxPolyDP`. Outer contours are
    oriented with `signed_area > 0` and hole contours with `signed_area < 0`,
    matching `shapely.geometry.polygon.orient(poly, sign=1.0)`.
    """
    np = _numpy()
    cv2 = _cv2()
    scale_int = int(scale)
    if scale_int not in (1, 2, 3):
        raise ValueError(f"mask-to-ass --scale must be 1, 2, or 3, got {scale!r}")

    arr = np.asarray(mask)
    if arr.ndim == 0 or arr.size == 0:
        return {
            "schema": "ass-studio.mask-to-ass.v1",
            "drawing": "",
            "scale": scale_int,
            "contour_count": 0,
            "outer_count": 0,
            "hole_count": 0,
            "width": 0,
            "height": 0,
            "empty": True,
        }
    if arr.ndim == 2:
        gray = arr
    elif arr.ndim == 3:
        if channel == "alpha":
            if arr.shape[2] < 4:
                raise ValueError("Requested --channel alpha on image without alpha channel")
            gray = arr[:, :, 3]
        elif channel == "gray":
            gray = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_BGR2GRAY) if arr.shape[2] >= 3 else arr[:, :, 0]
        else:  # auto
            if arr.shape[2] == 4:
                alpha = arr[:, :, 3]
                if int(alpha.min()) != int(alpha.max()):
                    gray = alpha
                else:
                    gray = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_BGR2GRAY)
            elif arr.shape[2] == 3:
                gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
            else:
                gray = arr[:, :, 0]
    else:
        raise ValueError(f"Unsupported mask array dimensions: {arr.ndim}")

    height, width = int(gray.shape[0]), int(gray.shape[1])
    if gray.dtype == np.bool_:
        binary = gray.astype(np.uint8) * 255
    else:
        gray_u8 = np.clip(gray, 0, 255).astype(np.uint8)
        binary = (gray_u8 > int(threshold)).astype(np.uint8) * 255
    if invert:
        binary = 255 - binary

    contours, hierarchy = cv2.findContours(binary, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if not contours or hierarchy is None:
        return {
            "schema": "ass-studio.mask-to-ass.v1",
            "drawing": "",
            "scale": scale_int,
            "contour_count": 0,
            "outer_count": 0,
            "hole_count": 0,
            "width": width,
            "height": height,
            "empty": True,
        }

    hier = hierarchy[0]
    rings: list[list[tuple[float, float]]] = []
    outer_count = 0
    hole_count = 0

    for idx, cnt in enumerate(contours):
        if len(cnt) < 3:
            continue
        approx = cv2.approxPolyDP(cnt, float(epsilon), True) if float(epsilon) > 0.0 else cnt
        if len(approx) < 3:
            continue
        pts = [(float(pt[0][0]), float(pt[0][1])) for pt in approx]
        pts = _dedup_ring(pts)
        if len(pts) < 3:
            continue
        area = abs(signed_area(pts))
        if area < float(min_area):
            continue
        parent = int(hier[idx][3])
        is_outer = parent == -1
        oriented = orient_ring(pts, positive=is_outer)
        rings.append(oriented)
        if is_outer:
            outer_count += 1
        else:
            hole_count += 1

    drawing = polygons_to_ass(rings, scale=scale_int, precision=int(precision))
    return {
        "schema": "ass-studio.mask-to-ass.v1",
        "drawing": drawing,
        "scale": scale_int,
        "contour_count": outer_count + hole_count,
        "outer_count": outer_count,
        "hole_count": hole_count,
        "width": width,
        "height": height,
        "empty": drawing == "",
    }


def mask_file_to_ass(path: str | Path, **kwargs) -> dict:
    cv2 = _cv2()
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Could not read mask image: {path}")
    return mask_to_ass(img, **kwargs)


# ---------------------------------------------------------------------------
# 3. clip-halfplane (Sutherland-Hodgman)
# ---------------------------------------------------------------------------

def clip_polygon_halfplane(
    polygon: Sequence[tuple[float, float]],
    a: float,
    b: float,
    c: float,
    eps: float = 1e-12,
) -> list[tuple[float, float]]:
    """Clip a single polygon against the half-plane `a*x + b*y + c >= 0`.

    Pure Python Sutherland-Hodgman clipper. Returns an empty list if clipped
    away or collapsed to a degenerate (<3 vertices / zero-area) polygon.
    """
    a_f = float(a)
    b_f = float(b)
    c_f = float(c)
    if math.hypot(a_f, b_f) < 1e-15:
        raise ValueError("Half-plane normal (a, b) must be non-zero")
    if len(polygon) < 3:
        return []

    def dist(pt: tuple[float, float]) -> float:
        return a_f * pt[0] + b_f * pt[1] + c_f

    def intersect(
        s: tuple[float, float],
        e: tuple[float, float],
        ds: float,
        de: float,
    ) -> tuple[float, float]:
        denom = ds - de
        if abs(denom) < 1e-18:
            return s
        t = max(0.0, min(1.0, ds / denom))
        return (s[0] + t * (e[0] - s[0]), s[1] + t * (e[1] - s[1]))

    out: list[tuple[float, float]] = []
    n = len(polygon)
    for i in range(n):
        s = (float(polygon[i][0]), float(polygon[i][1]))
        e = (float(polygon[(i + 1) % n][0]), float(polygon[(i + 1) % n][1]))
        ds = dist(s)
        de = dist(e)
        s_in = ds >= -eps
        e_in = de >= -eps
        if s_in and e_in:
            out.append(e)
        elif s_in and not e_in:
            out.append(intersect(s, e, ds, de))
        elif not s_in and e_in:
            out.append(intersect(s, e, ds, de))
            out.append(e)

    cleaned = _dedup_ring(out, tol=1e-9)
    if len(cleaned) < 3 or abs(signed_area(cleaned)) < 1e-9:
        return []
    return cleaned


def clip_drawing_halfplane(
    drawing_str: str,
    a: float,
    b: float,
    c: float,
    p_scale: int = 1,
    precision: int = 2,
    bezier_steps: int = 12,
) -> dict:
    """Clip all subpaths of an ASS drawing against `a*x + b*y + c >= 0`."""
    if math.hypot(float(a), float(b)) < 1e-15:
        raise ValueError("Half-plane normal (a, b) must be non-zero")
    rings = drawing_to_polygons(drawing_str, p_scale=p_scale, bezier_steps=bezier_steps)
    clipped: list[list[tuple[float, float]]] = []
    total_area = 0.0
    for ring in rings:
        res = clip_polygon_halfplane(ring, a, b, c)
        if res:
            clipped.append(res)
            total_area += abs(signed_area(res))
    drawing = polygons_to_ass(clipped, scale=p_scale, precision=precision)
    return {
        "schema": "ass-studio.shape-clip-halfplane.v1",
        "drawing": drawing,
        "polygon_count": len(clipped) if drawing else 0,
        "area": float(total_area) if drawing else 0.0,
        "plane": [float(a), float(b), float(c)],
        "p_scale": int(p_scale),
        "empty": drawing == "",
    }


# ---------------------------------------------------------------------------
# 4. feathered-wipe
# ---------------------------------------------------------------------------

def _default_smooth_ramp(bands: int) -> list[float]:
    """Smoothstep opacity ramp in (0, 1) evaluated at strip centers."""
    ramp: list[float] = []
    for k in range(bands):
        u = (k + 0.5) / bands
        ramp.append(u * u * (3.0 - 2.0 * u))
    return ramp


def _opacity_to_ass_alpha(opacity: float) -> str:
    alpha_byte = int(round((1.0 - max(0.0, min(1.0, float(opacity)))) * 255.0))
    return f"&H{alpha_byte:02X}&"


def feathered_wipe(
    angle_deg: float,
    pos: float,
    width: float,
    bands: int,
    alpha_ramp: Sequence[float] | None = None,
    span: float = 4000.0,
    origin: tuple[float, float] = (0.0, 0.0),
    scale: int = 1,
    precision: int = 2,
) -> dict:
    """Generate N disjoint tilted parallelogram `\\clip` strips across `width`.

    The normal unit vector is `n = (cos(angle), sin(angle))`, and the tangent is
    `t = (-sin(angle), cos(angle))`. The feather band spans
    `[pos - width/2, pos + width/2]` along `n` (measured from `origin`), split
    into `bands` equal-width strips extending `[-span, +span]` along `t`.

    Also emits `solid_clip` covering `[pos + width/2, pos + width/2 + span]`
    (the fully opaque region beyond the feather zone, strictly disjoint from the
    N strips).
    """
    bands_int = int(bands)
    width_f = float(width)
    span_f = float(span)
    pos_f = float(pos)
    scale_int = int(scale)
    _scale_factor(scale_int)

    if bands_int < 1:
        raise ValueError(f"bands must be >= 1, got {bands!r}")
    if width_f <= 0.0:
        raise ValueError(f"width must be > 0, got {width!r}")
    if span_f <= 0.0:
        raise ValueError(f"span must be > 0, got {span!r}")

    if alpha_ramp is None:
        ramp = _default_smooth_ramp(bands_int)
    else:
        ramp = [float(v) for v in alpha_ramp]
        if len(ramp) != bands_int:
            raise ValueError(
                f"alpha_ramp length ({len(ramp)}) must match bands ({bands_int})"
            )
        for v in ramp:
            if v < 0.0 or v > 1.0:
                raise ValueError(f"alpha_ramp values must be in [0.0, 1.0], got {v!r}")

    theta = math.radians(float(angle_deg))
    nx = math.cos(theta)
    ny = math.sin(theta)
    tx = -ny
    ty = nx
    ox, oy = float(origin[0]), float(origin[1])

    def make_quad(d0: float, d1: float) -> list[tuple[float, float]]:
        return [
            (ox + d0 * nx - span_f * tx, oy + d0 * ny - span_f * ty),
            (ox + d1 * nx - span_f * tx, oy + d1 * ny - span_f * ty),
            (ox + d1 * nx + span_f * tx, oy + d1 * ny + span_f * ty),
            (ox + d0 * nx + span_f * tx, oy + d0 * ny + span_f * ty),
        ]

    start_d = pos_f - 0.5 * width_f
    step = width_f / bands_int
    strips: list[dict] = []

    for k in range(bands_int):
        d0 = start_d + k * step
        d1 = start_d + (k + 1) * step
        quad = make_quad(d0, d1)
        drawing = polygons_to_ass([quad], scale=scale_int, precision=int(precision))
        opacity = ramp[k]
        ass_alpha = _opacity_to_ass_alpha(opacity)
        clip_tag = f"\\clip({scale_int},{drawing})"
        strips.append({
            "index": k,
            "d0": float(d0),
            "d1": float(d1),
            "opacity": float(opacity),
            "ass_alpha": ass_alpha,
            "drawing": drawing,
            "clip": clip_tag,
            "tag": f"\\1a{ass_alpha}{clip_tag}",
            "polygon": [[p[0], p[1]] for p in quad],
        })

    solid_quad = make_quad(pos_f + 0.5 * width_f, pos_f + 0.5 * width_f + span_f)
    solid_drawing = polygons_to_ass([solid_quad], scale=scale_int, precision=int(precision))
    return {
        "schema": "ass-studio.feathered-wipe.v1",
        "angle_deg": float(angle_deg),
        "pos": pos_f,
        "width": width_f,
        "bands": bands_int,
        "span": span_f,
        "origin": [ox, oy],
        "scale": scale_int,
        "strips": strips,
        "solid_drawing": solid_drawing,
        "solid_clip": f"\\clip({scale_int},{solid_drawing})",
    }


# ---------------------------------------------------------------------------
# 5. boolean (P2.1 — strictly lazy shapely + optional cv2 raster fallback)
# ---------------------------------------------------------------------------

def _rings_to_shapely(rings: Sequence[Sequence[tuple[float, float]]]):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    if not rings:
        return Polygon()
    outers: list[Polygon] = []
    holes: list[Polygon] = []
    for ring in rings:
        if len(ring) < 3:
            continue
        area = signed_area(ring)
        if abs(area) < 1e-9:
            continue
        poly = Polygon(ring)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            continue
        if area > 0.0:
            outers.append(poly)
        else:
            holes.append(poly)

    if not outers and holes:
        # Caller passed only negatively oriented rings; treat as solid shapes.
        return unary_union(holes)
    geom = unary_union(outers) if outers else Polygon()
    if holes and not geom.is_empty:
        geom = geom.difference(unary_union(holes))
    return geom


def _extract_shapely_polygons(geom) -> list:
    from shapely.geometry import Polygon

    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if hasattr(geom, "geoms"):
        out: list = []
        for sub in geom.geoms:
            out.extend(_extract_shapely_polygons(sub))
        return out
    return []


def _boolean_shapely(
    rings_a: Sequence[Sequence[tuple[float, float]]],
    rings_b: Sequence[Sequence[tuple[float, float]]],
    op: str,
) -> list[list[tuple[float, float]]]:
    # Strictly lazy import so shapely stays optional.
    from shapely.geometry.polygon import orient

    geom_a = _rings_to_shapely(rings_a)
    geom_b = _rings_to_shapely(rings_b)

    if op == "union":
        res = geom_a.union(geom_b)
    elif op == "difference":
        res = geom_a.difference(geom_b)
    elif op == "intersection":
        res = geom_a.intersection(geom_b)
    elif op == "xor":
        res = geom_a.symmetric_difference(geom_b)
    else:
        raise ValueError(f"Unsupported boolean op: {op!r}")

    out_rings: list[list[tuple[float, float]]] = []
    for poly in _extract_shapely_polygons(res):
        if poly.is_empty or poly.area < 1e-9:
            continue
        # ALWAYS enforce winding: exterior signed_area > 0, holes < 0.
        oriented = orient(poly, sign=1.0)
        ext = list(oriented.exterior.coords)[:-1]
        if len(ext) >= 3:
            out_rings.append([(float(x), float(y)) for x, y in ext])
        for interior in oriented.interiors:
            hole = list(interior.coords)[:-1]
            if len(hole) >= 3:
                out_rings.append([(float(x), float(y)) for x, y in hole])
    return out_rings


def _boolean_raster(
    rings_a: Sequence[Sequence[tuple[float, float]]],
    rings_b: Sequence[Sequence[tuple[float, float]]],
    op: str,
    raster_scale: float = 2.0,
    raster_epsilon: float = 0.5,
    raster_pad: int = 4,
) -> list[list[tuple[float, float]]]:
    np = _numpy()
    cv2 = _cv2()

    all_pts = [pt for ring in (*rings_a, *rings_b) for pt in ring]
    if not all_pts:
        return []
    rscale = float(raster_scale)
    if rscale <= 0.0:
        raise ValueError(f"raster_scale must be > 0, got {raster_scale!r}")

    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    xmin = math.floor(min(xs)) - int(raster_pad)
    ymin = math.floor(min(ys)) - int(raster_pad)
    xmax = math.ceil(max(xs)) + int(raster_pad)
    ymax = math.ceil(max(ys)) + int(raster_pad)

    w = max(1, int(math.ceil((xmax - xmin) * rscale)) + 1)
    h = max(1, int(math.ceil((ymax - ymin) * rscale)) + 1)
    if w * h > _MAX_RASTER_PIXELS:
        raise ValueError(
            f"Raster fallback canvas {w}x{h} exceeds safety cap ({_MAX_RASTER_PIXELS} px); "
            "lower --raster-scale or install shapely."
        )

    def rasterize(rings):
        mask = np.zeros((h, w), dtype=np.uint8)
        if not rings:
            return mask
        polys = [
            np.rint(
                np.array([[(x - xmin) * rscale, (y - ymin) * rscale] for x, y in ring], dtype=np.float64)
            ).astype(np.int32)
            for ring in rings
            if len(ring) >= 3
        ]
        if polys:
            # fillPoly with all rings uses even-odd fill, honoring holes.
            cv2.fillPoly(mask, polys, 255)
        return mask

    ma = rasterize(rings_a)
    mb = rasterize(rings_b)

    if op == "union":
        res = cv2.bitwise_or(ma, mb)
    elif op == "difference":
        res = cv2.bitwise_and(ma, cv2.bitwise_not(mb))
    elif op == "intersection":
        res = cv2.bitwise_and(ma, mb)
    elif op == "xor":
        res = cv2.bitwise_xor(ma, mb)
    else:
        raise ValueError(f"Unsupported boolean op: {op!r}")

    contours, hierarchy = cv2.findContours(res, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if not contours or hierarchy is None:
        return []

    hier = hierarchy[0]
    eps_scaled = float(raster_epsilon) * rscale
    out_rings: list[list[tuple[float, float]]] = []
    for idx, cnt in enumerate(contours):
        if len(cnt) < 3:
            continue
        approx = cv2.approxPolyDP(cnt, eps_scaled, True) if eps_scaled > 0.0 else cnt
        if len(approx) < 3:
            continue
        pts = [
            (float(pt[0][0]) / rscale + xmin, float(pt[0][1]) / rscale + ymin)
            for pt in approx
        ]
        pts = _dedup_ring(pts)
        if len(pts) < 3 or abs(signed_area(pts)) < 1e-6:
            continue
        is_outer = int(hier[idx][3]) == -1
        out_rings.append(orient_ring(pts, positive=is_outer))
    return out_rings


def boolean_op(
    drawing_a: str,
    drawing_b: str,
    op: str,
    p_scale: int = 1,
    precision: int = 2,
    bezier_steps: int = 12,
    fallback_raster: bool = False,
    raster_scale: float = 2.0,
    raster_epsilon: float = 0.5,
    raster_pad: int = 4,
) -> dict:
    """Compute a 2D boolean operation on two ASS drawings.

    Uses `shapely` if installed (with forced `orient(poly, sign=1.0)` winding).
    Raises `ImportError` with `pip install shapely` guidance otherwise unless
    `fallback_raster=True`, which uses OpenCV mask boolean + `RETR_CCOMP`.
    """
    if op not in _BOOL_OPS:
        raise ValueError(f"op must be one of {_BOOL_OPS}, got {op!r}")
    _scale_factor(p_scale)

    rings_a = drawing_to_polygons(drawing_a, p_scale=p_scale, bezier_steps=bezier_steps)
    rings_b = drawing_to_polygons(drawing_b, p_scale=p_scale, bezier_steps=bezier_steps)

    backend = "shapely"
    try:
        out_rings = _boolean_shapely(rings_a, rings_b, op)
    except ImportError as exc:
        if not fallback_raster:
            raise ImportError(
                "shapely is required for analytical boolean operations. "
                "Install it with: pip install shapely "
                "(or pass --fallback-raster to use OpenCV mask boolean)."
            ) from exc
        backend = "raster"
        out_rings = _boolean_raster(
            rings_a,
            rings_b,
            op,
            raster_scale=raster_scale,
            raster_epsilon=raster_epsilon,
            raster_pad=raster_pad,
        )

    drawing = polygons_to_ass(out_rings, scale=p_scale, precision=precision)
    return {
        "schema": "ass-studio.shape-boolean.v1",
        "op": op,
        "backend": backend,
        "drawing": drawing,
        "polygon_count": len(out_rings) if drawing else 0,
        "p_scale": int(p_scale),
        "empty": drawing == "",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _emit_json(payload: dict, output: str | None) -> None:
    text = json.dumps(payload, indent=2)
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Geometry and wipe primitives for ASS vector drawings (P1.2 + P2.1)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_norm = sub.add_parser("normalize", help="Shift ASS drawing to [0..w]x[0..h] (xmin=ymin=0)")
    p_norm.add_argument("--drawing", required=True, help="ASS drawing string")
    p_norm.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_norm.add_argument("--precision", type=int, default=2)
    p_norm.add_argument("--output", help="Optional output JSON path")

    p_mask = sub.add_parser("mask-to-ass", help="Convert raster mask image to ASS drawing")
    p_mask.add_argument("--input", required=True, help="Path to mask image (PNG/BMP/etc.)")
    p_mask.add_argument("--epsilon", type=float, default=1.0, help="approxPolyDP epsilon in pixels")
    p_mask.add_argument("--scale", type=int, default=1, choices=[1, 2, 3], help="ASS \\p scale (1|2|3)")
    p_mask.add_argument("--threshold", type=int, default=127, help="Binarization threshold 0..255")
    p_mask.add_argument("--invert", action="store_true", help="Invert mask before extracting contours")
    p_mask.add_argument("--min-area", type=float, default=1.0, help="Minimum contour area in px^2")
    p_mask.add_argument("--precision", type=int, default=0, help="Decimal precision after scaling")
    p_mask.add_argument("--channel", choices=["auto", "gray", "alpha"], default="auto")
    p_mask.add_argument("--output", help="Optional output JSON path")

    p_clip = sub.add_parser("clip-halfplane", help="Clip ASS drawing against a*x + b*y + c >= 0")
    p_clip.add_argument("--drawing", required=True, help="ASS drawing string")
    p_clip.add_argument("--a", type=float, required=True, help="Half-plane x coefficient")
    p_clip.add_argument("--b", type=float, required=True, help="Half-plane y coefficient")
    p_clip.add_argument("--c", type=float, required=True, help="Half-plane constant offset")
    p_clip.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_clip.add_argument("--precision", type=int, default=2)
    p_clip.add_argument("--bezier-steps", type=int, default=12)
    p_clip.add_argument("--output", help="Optional output JSON path")

    p_wipe = sub.add_parser("feathered-wipe", help="Generate N disjoint tilted parallelogram \\clip strips")
    p_wipe.add_argument("--angle", type=float, required=True, help="Wipe normal angle in degrees")
    p_wipe.add_argument("--pos", type=float, required=True, help="Feather center offset along normal (px)")
    p_wipe.add_argument("--width", type=float, required=True, help="Total feather width (px)")
    p_wipe.add_argument("--bands", type=int, required=True, help="Number of disjoint strips")
    p_wipe.add_argument(
        "--alpha-ramp",
        help="Comma-separated opacities in [0,1] (length == bands); default smoothstep",
    )
    p_wipe.add_argument("--span", type=float, default=4000.0, help="Half-length along wipe tangent (px)")
    p_wipe.add_argument("--origin", nargs=2, type=float, default=[0.0, 0.0], metavar=("OX", "OY"))
    p_wipe.add_argument("--scale", type=int, default=1, choices=[1, 2, 3])
    p_wipe.add_argument("--precision", type=int, default=2)
    p_wipe.add_argument("--output", help="Optional output JSON path")

    p_bool = sub.add_parser("boolean", help="Boolean op on two ASS drawings (optional shapely)")
    p_bool.add_argument("--op", required=True, choices=list(_BOOL_OPS))
    p_bool.add_argument("--a", required=True, help="First ASS drawing string")
    p_bool.add_argument("--b", required=True, help="Second ASS drawing string")
    p_bool.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_bool.add_argument("--precision", type=int, default=2)
    p_bool.add_argument("--bezier-steps", type=int, default=12)
    p_bool.add_argument(
        "--fallback-raster",
        action="store_true",
        help="Fall back to OpenCV mask boolean when shapely is not installed",
    )
    p_bool.add_argument("--raster-scale", type=float, default=2.0)
    p_bool.add_argument("--raster-epsilon", type=float, default=0.5)
    p_bool.add_argument("--output", help="Optional output JSON path")

    args = parser.parse_args(argv)
    try:
        if args.command == "normalize":
            result = normalize_drawing(
                args.drawing, p_scale=args.p_scale, precision=args.precision
            )
        elif args.command == "mask-to-ass":
            result = mask_file_to_ass(
                args.input,
                epsilon=args.epsilon,
                scale=args.scale,
                threshold=args.threshold,
                invert=args.invert,
                min_area=args.min_area,
                precision=args.precision,
                channel=args.channel,
            )
        elif args.command == "clip-halfplane":
            result = clip_drawing_halfplane(
                args.drawing,
                a=args.a,
                b=args.b,
                c=args.c,
                p_scale=args.p_scale,
                precision=args.precision,
                bezier_steps=args.bezier_steps,
            )
        elif args.command == "feathered-wipe":
            ramp = None
            if args.alpha_ramp is not None:
                ramp = [float(part.strip()) for part in args.alpha_ramp.split(",") if part.strip() != ""]
            result = feathered_wipe(
                angle_deg=args.angle,
                pos=args.pos,
                width=args.width,
                bands=args.bands,
                alpha_ramp=ramp,
                span=args.span,
                origin=(args.origin[0], args.origin[1]),
                scale=args.scale,
                precision=args.precision,
            )
        elif args.command == "boolean":
            result = boolean_op(
                args.a,
                args.b,
                op=args.op,
                p_scale=args.p_scale,
                precision=args.precision,
                bezier_steps=args.bezier_steps,
                fallback_raster=args.fallback_raster,
                raster_scale=args.raster_scale,
                raster_epsilon=args.raster_epsilon,
            )
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    except (ValueError, ImportError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    _emit_json(result, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
