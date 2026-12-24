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


# ---------------------------------------------------------------------------
# 2b. Pure-Python Subpixel Marching Squares + Schneider Cubic Bezier Mask-to-ASS
# ---------------------------------------------------------------------------

def _point_in_ring(pt: tuple[float, float], ring: Sequence[tuple[float, float]]) -> bool:
    """Ray-casting point-in-polygon test for outer/hole nesting parity."""
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) if abs(yj - yi) > 1e-12 else 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _point_seg_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-12:
        return math.hypot(pt[0] - ax, pt[1] - ay)
    t = max(0.0, min(1.0, ((pt[0] - ax) * dx + (pt[1] - ay) * dy) / denom))
    px, py = ax + t * dx, ay + t * dy
    return math.hypot(pt[0] - px, pt[1] - py)


def _rdp_simplify_open(pts: Sequence[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) <= 2 or eps <= 0.0:
        return list(pts)
    stack = [(0, len(pts) - 1)]
    keep = [False] * len(pts)
    keep[0] = True
    keep[-1] = True
    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 <= 1:
            continue
        max_d = -1.0
        max_i = -1
        a, b = pts[i0], pts[i1]
        for k in range(i0 + 1, i1):
            d = _point_seg_dist(pts[k], a, b)
            if d > max_d:
                max_d = d
                max_i = k
        if max_d > eps and max_i > i0:
            keep[max_i] = True
            stack.append((i0, max_i))
            stack.append((max_i, i1))
    return [pts[i] for i in range(len(pts)) if keep[i]]


def adaptive_simplify_ring(
    ring: Sequence[tuple[float, float]],
    *,
    fine_epsilon: float = 0.6,
    coarse_epsilon: float | None = None,
    sign_roi: Sequence[float] | None = None,
    margin_px: float = 8.0,
) -> list[tuple[float, float]]:
    """Simplify a closed ring with tight accuracy inside `sign_roi` and coarse simplification outside."""
    pts = _dedup_ring([(float(p[0]), float(p[1])) for p in ring])
    if len(pts) < 4:
        return pts
    coarse = float(coarse_epsilon) if coarse_epsilon is not None else max(float(fine_epsilon) * 3.5, 3.0)
    if sign_roi is None or len(sign_roi) != 4:
        simp = _rdp_simplify_open(pts + [pts[0]], float(fine_epsilon))
        return _dedup_ring(simp[:-1] if len(simp) > 1 else simp)

    rx, ry, rw, rh = [float(v) for v in sign_roi]
    x0, y0 = rx - float(margin_px), ry - float(margin_px)
    x1, y1 = rx + rw + float(margin_px), ry + rh + float(margin_px)

    def _in_focus(p: tuple[float, float]) -> bool:
        return (x0 <= p[0] <= x1) and (y0 <= p[1] <= y1)

    flags = [_in_focus(p) for p in pts]
    if all(flags):
        simp = _rdp_simplify_open(pts + [pts[0]], float(fine_epsilon))
        return _dedup_ring(simp[:-1] if len(simp) > 1 else simp)
    if not any(flags):
        simp = _rdp_simplify_open(pts + [pts[0]], coarse)
        return _dedup_ring(simp[:-1] if len(simp) > 1 else simp)

    # Rotate ring so index 0 sits at a focus/non-focus transition boundary
    start = 0
    for i in range(len(pts)):
        if flags[i] != flags[i - 1]:
            start = i
            break
    rot_pts = pts[start:] + pts[:start]
    rot_flags = flags[start:] + flags[:start]

    out: list[tuple[float, float]] = []
    i = 0
    n = len(rot_pts)
    while i < n:
        cur_flag = rot_flags[i]
        j = i
        while j < n and rot_flags[j] == cur_flag:
            j += 1
        # Include the following boundary vertex so runs stitch cleanly
        seg = rot_pts[i:j] + [rot_pts[j % n]]
        eps_use = float(fine_epsilon) if cur_flag else coarse
        simp = _rdp_simplify_open(seg, eps_use)
        out.extend(simp[:-1])
        i = j
    return _dedup_ring(out)


def marching_squares_contours(
    grid: Sequence[Sequence[float]],
    *,
    level: float = 0.5,
) -> list[list[tuple[float, float]]]:
    """Pure-Python subpixel Marching Squares iso-contour extractor.

    Accepts a 2D list or NumPy array of floats/uint8. Pads by 1 zero pixel on all
    sides so shapes touching image edges close cleanly into closed loops, returning
    closed polylines in pixel coordinates `(x, y)`.
    """
    h = len(grid)
    if h == 0:
        return []
    w = len(grid[0])
    if w == 0:
        return []

    # Build padded float grid of size (h + 2) x (w + 2) with 0.0 border
    # Pixel (x, y) in original coordinates sits at padded cell (y + 1, x + 1).
    pad: list[list[float]] = [[0.0] * (w + 2)]
    for y in range(h):
        row_in = grid[y]
        pad.append([0.0] + [float(row_in[x]) for x in range(w)] + [0.0])
    pad.append([0.0] * (w + 2))

    # Lookup table of cell edge pairs: edges 0=top, 1=right, 2=bottom, 3=left
    # Bits: b0=TL(x,y), b1=TR(x+1,y), b2=BR(x+1,y+1), b3=BL(x,y+1)
    _MS_CASES: dict[int, tuple[tuple[int, int], ...]] = {
        1: ((3, 0),),
        2: ((0, 1),),
        3: ((3, 1),),
        4: ((1, 2),),
        5: ((3, 2), (1, 0)),
        6: ((0, 2),),
        7: ((3, 2),),
        8: ((2, 3),),
        9: ((2, 0),),
        10: ((0, 3), (2, 1)),
        11: ((2, 1),),
        12: ((1, 3),),
        13: ((1, 0),),
        14: ((0, 3),),
    }

    def _interp(v0: float, v1: float) -> float:
        d = v1 - v0
        if abs(d) < 1e-9:
            return 0.5
        return max(0.0, min(1.0, (level - v0) / d))

    # Quantized endpoint key for O(1) segment stitching
    def _ekey(pt: tuple[float, float]) -> tuple[int, int]:
        return (int(round(pt[0] * 1000.0)), int(round(pt[1] * 1000.0)))

    adj: dict[tuple[int, int], list[tuple[tuple[int, int], tuple[float, float]]]] = {}
    pts_by_key: dict[tuple[int, int], tuple[float, float]] = {}

    ph = h + 2
    pw = w + 2
    for py in range(ph - 1):
        row0 = pad[py]
        row1 = pad[py + 1]
        for px in range(pw - 1):
            v0 = row0[px]      # TL
            v1 = row0[px + 1]  # TR
            v2 = row1[px + 1]  # BR
            v3 = row1[px]      # BL
            idx = (1 if v0 >= level else 0) | (2 if v1 >= level else 0) | (4 if v2 >= level else 0) | (8 if v3 >= level else 0)
            if idx == 0 or idx == 15:
                continue
            # Map padded cell top-left to pixel-center coordinates so image pixel (x,y)
            # sits at (x+0.5, y+0.5) and transitions align cleanly to integer pixel edges [0..w, 0..h].
            ox = float(px) - 0.5
            oy = float(py) - 0.5
            edges: dict[int, tuple[float, float]] = {
                0: (ox + _interp(v0, v1), oy),
                1: (ox + 1.0, oy + _interp(v1, v2)),
                2: (ox + _interp(v3, v2), oy + 1.0),
                3: (ox, oy + _interp(v0, v3)),
            }
            # Disambiguate saddle cases 5 & 10 using cell center average
            pairs = _MS_CASES[idx]
            if idx == 5 and 0.25 * (v0 + v1 + v2 + v3) >= level:
                pairs = ((3, 0), (1, 2))
            elif idx == 10 and 0.25 * (v0 + v1 + v2 + v3) >= level:
                pairs = ((0, 1), (2, 3))
            for e_a, e_b in pairs:
                pa = (max(0.0, min(float(w), edges[e_a][0])), max(0.0, min(float(h), edges[e_a][1])))
                pb = (max(0.0, min(float(w), edges[e_b][0])), max(0.0, min(float(h), edges[e_b][1])))
                ka, kb = _ekey(pa), _ekey(pb)
                if ka == kb:
                    continue
                pts_by_key[ka] = pa
                pts_by_key[kb] = pb
                adj.setdefault(ka, []).append((kb, pb))
                adj.setdefault(kb, []).append((ka, pa))

    visited_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    loops: list[list[tuple[float, float]]] = []
    for start_k in list(adj.keys()):
        for nxt_k, _ in adj[start_k]:
            ek = (start_k, nxt_k) if start_k <= nxt_k else (nxt_k, start_k)
            if ek in visited_edges:
                continue
            visited_edges.add(ek)
            chain = [pts_by_key[start_k], pts_by_key[nxt_k]]
            prev_k = start_k
            cur_k = nxt_k
            while cur_k != start_k:
                moved = False
                for cand_k, cand_pt in adj.get(cur_k, ()):
                    if cand_k == prev_k and len(adj.get(cur_k, ())) > 1:
                        continue
                    cek = (cur_k, cand_k) if cur_k <= cand_k else (cand_k, cur_k)
                    if cek in visited_edges:
                        continue
                    visited_edges.add(cek)
                    prev_k = cur_k
                    cur_k = cand_k
                    if cur_k != start_k:
                        chain.append(cand_pt)
                    moved = True
                    break
                if not moved:
                    break
            cleaned = _dedup_ring(chain, tol=1e-4)
            if len(cleaned) >= 3:
                loops.append(cleaned)
    return loops


def _rings_to_ass_bezier(
    rings: Sequence[Sequence[tuple[float, float]]],
    *,
    scale: int = 2,
    precision: int = 0,
    max_err: float = 0.75,
    cusp_angle_deg: float = 38.0,
) -> str:
    """Serialize closed rings into smooth ASS cubic Bezier `m ... b ...` paths via Schneider (1990)."""
    from bezier_fit import _fit_cubic_bezier_schneider

    factor = _scale_factor(scale)
    parts: list[str] = []
    for ring in rings:
        pts = _dedup_ring([(float(x), float(y)) for x, y in ring], tol=1e-4)
        if len(pts) < 3:
            continue
        closed = pts + [pts[0]]
        curves = _fit_cubic_bezier_schneider(
            closed,
            max_err=max(0.15, float(max_err)),
            cusp_angle_deg=float(cusp_angle_deg),
        )
        if not curves:
            continue
        p_start = curves[0][0]
        parts.extend(["m", fmt_num(p_start[0] * factor, precision), fmt_num(p_start[1] * factor, precision)])
        # Emit compact runs of `l` (collinear/short) and `b` (curved) segments
        cur_cmd = ""
        for p0, p1, p2, p3 in curves:
            # Check if cubic is nearly straight (< 0.25 px deviation) -> emit cheaper `l`
            d1 = _point_seg_dist(p1, p0, p3)
            d2 = _point_seg_dist(p2, p0, p3)
            if max(d1, d2) < 0.25:
                if cur_cmd != "l":
                    parts.append("l")
                    cur_cmd = "l"
                parts.extend([fmt_num(p3[0] * factor, precision), fmt_num(p3[1] * factor, precision)])
            else:
                if cur_cmd != "b":
                    parts.append("b")
                    cur_cmd = "b"
                parts.extend([
                    fmt_num(p1[0] * factor, precision), fmt_num(p1[1] * factor, precision),
                    fmt_num(p2[0] * factor, precision), fmt_num(p2[1] * factor, precision),
                    fmt_num(p3[0] * factor, precision), fmt_num(p3[1] * factor, precision),
                ])
    return " ".join(parts)


def mask_to_ass_bezier(
    mask,
    *,
    epsilon: float = 0.8,
    scale: int = 2,
    threshold: int = 127,
    invert: bool = False,
    min_area: float = 1.0,
    precision: int = 0,
    channel: str = "auto",
    sign_roi: Sequence[float] | None = None,
    outside_epsilon: float | None = None,
    cusp_angle_deg: float = 38.0,
) -> dict:
    """Pure-Python/NumPy subpixel Marching Squares + Schneider cubic Bezier mask vectorizer.

    Extracts subpixel iso-contours at `threshold` directly from continuous alpha/probability
    maps (eliminating 1px integer stair-stepping), assigns outer/hole winding via nesting
    parity, optionally applies sign-ROI adaptive precision, and fits cubic Bezier `b` paths.
    """
    scale_int = int(scale)
    if scale_int not in (1, 2, 3, 4):
        raise ValueError(f"mask-to-ass --scale must be 1..4, got {scale!r}")

    # Convert either NumPy array or plain nested Python sequence into 2D float grid in [0..255]
    if hasattr(mask, "ndim"):
        np = _numpy()
        arr = np.asarray(mask)
        if arr.ndim == 0 or arr.size == 0:
            return {
                "schema": "ass-studio.mask-to-ass.v1",
                "backend": "bezier",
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
            if channel == "alpha" and arr.shape[2] >= 4:
                gray = arr[:, :, 3]
            elif channel == "auto" and arr.shape[2] == 4 and int(arr[:, :, 3].min()) != int(arr[:, :, 3].max()):
                gray = arr[:, :, 3]
            else:
                gray = arr[:, :, 0] if arr.shape[2] == 1 else (
                    0.114 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.299 * arr[:, :, 2]
                )
        else:
            raise ValueError(f"Unsupported mask array dimensions: {arr.ndim}")
        height, width = int(gray.shape[0]), int(gray.shape[1])
        gmax = float(gray.max()) if gray.size else 0.0
        if gray.dtype == np.bool_:
            grid_arr = gray.astype(np.float32) * 255.0
        elif gmax <= 1.0 and str(gray.dtype).startswith("float"):
            grid_arr = np.clip(gray.astype(np.float32) * 255.0, 0.0, 255.0)
        else:
            grid_arr = np.clip(gray.astype(np.float32), 0.0, 255.0)
        if invert:
            grid_arr = 255.0 - grid_arr
        grid_2d = grid_arr.tolist()
    else:
        rows = list(mask)
        height = len(rows)
        width = len(rows[0]) if height > 0 else 0
        if height == 0 or width == 0:
            return {
                "schema": "ass-studio.mask-to-ass.v1",
                "backend": "bezier",
                "drawing": "",
                "scale": scale_int,
                "contour_count": 0,
                "outer_count": 0,
                "hole_count": 0,
                "width": 0,
                "height": 0,
                "empty": True,
            }
        gmax = max(float(v) for row in rows for v in row)
        mult = 255.0 if gmax <= 1.0 else 1.0
        grid_2d = [
            [(255.0 - float(v) * mult) if invert else (float(v) * mult) for v in row]
            for row in rows
        ]

    level = float(threshold) + 0.5
    raw_loops = marching_squares_contours(grid_2d, level=level)
    kept_loops: list[tuple[list[tuple[float, float]], float]] = []
    for lp in raw_loops:
        area = abs(signed_area(lp))
        if area < float(min_area):
            continue
        kept_loops.append((lp, area))

    if not kept_loops:
        return {
            "schema": "ass-studio.mask-to-ass.v1",
            "backend": "bezier",
            "drawing": "",
            "scale": scale_int,
            "contour_count": 0,
            "outer_count": 0,
            "hole_count": 0,
            "width": width,
            "height": height,
            "empty": True,
        }

    # Sort largest area first and assign outer/hole winding by containment depth parity
    kept_loops.sort(key=lambda item: item[1], reverse=True)
    oriented_rings: list[list[tuple[float, float]]] = []
    outer_count = 0
    hole_count = 0
    for idx, (lp, _area) in enumerate(kept_loops):
        probe_pt = lp[0]
        depth = 0
        for j in range(idx):
            if _point_in_ring(probe_pt, kept_loops[j][0]):
                depth += 1
        is_outer = (depth % 2 == 0)
        simp = adaptive_simplify_ring(
            lp,
            fine_epsilon=max(0.2, float(epsilon) * 0.5),
            coarse_epsilon=outside_epsilon,
            sign_roi=sign_roi,
        )
        if len(simp) < 3 or abs(signed_area(simp)) < float(min_area):
            continue
        oriented = orient_ring(simp, positive=is_outer)
        oriented_rings.append(oriented)
        if is_outer:
            outer_count += 1
        else:
            hole_count += 1

    drawing = _rings_to_ass_bezier(
        oriented_rings,
        scale=scale_int,
        precision=int(precision),
        max_err=max(0.25, float(epsilon)),
        cusp_angle_deg=float(cusp_angle_deg),
    )
    return {
        "schema": "ass-studio.mask-to-ass.v1",
        "backend": "bezier",
        "drawing": drawing,
        "scale": scale_int,
        "contour_count": outer_count + hole_count,
        "outer_count": outer_count,
        "hole_count": hole_count,
        "width": width,
        "height": height,
        "empty": drawing == "",
    }


def _vtracer_file_to_ass(
    path: str | Path,
    scale: int = 1,
    precision: int = 2,
    colormode: str = "binary",
    hierarchical: str = "cutout",
    filter_speckle: int = 4,
    corner_threshold: int = 60,
    path_precision: int = 2,
) -> dict:
    """Trace a raster mask image into smooth cubic Bezier ASS paths via optional `vtracer`."""
    try:
        import vtracer  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "vtracer is required for --backend vtracer. Install with: pip install vtracer"
        ) from exc
    import tempfile
    from craft_bridge import _extract_svg_paths_with_translate, parse_svg_path_advanced

    scale_int = int(scale)
    factor = _scale_factor(scale_int)
    with tempfile.TemporaryDirectory(prefix="ass-vtracer-") as tmp:
        svg_out = Path(tmp) / "traced.svg"
        vtracer.convert_image_to_svg_py(
            str(path),
            str(svg_out),
            colormode=colormode,
            hierarchical=hierarchical,
            mode="spline",
            filter_speckle=int(filter_speckle),
            corner_threshold=int(corner_threshold),
            path_precision=int(path_precision),
        )
        svg_text = svg_out.read_text(encoding="utf-8")
    path_entries = _extract_svg_paths_with_translate(svg_text)
    ass_parts = []
    for d, tx_val, ty_val in path_entries:
        part = parse_svg_path_advanced(
            d,
            scale_x=factor,
            scale_y=factor,
            offset_x=tx_val * factor,
            offset_y=ty_val * factor,
            decimals=int(precision),
        ).strip()
        if part:
            ass_parts.append(part)
    drawing = " ".join(ass_parts)
    return {
        "schema": "ass-studio.mask-to-ass.v1",
        "backend": "vtracer",
        "hierarchical": hierarchical,
        "drawing": drawing,
        "scale": scale_int,
        "contour_count": len(ass_parts),
        "outer_count": len(ass_parts),
        "hole_count": 0,
        "empty": drawing == "",
    }


def mask_file_to_ass(path: str | Path, backend: str = "opencv", **kwargs) -> dict:
    if backend not in ("opencv", "bezier", "vtracer", "auto"):
        raise ValueError(
            f"Unsupported mask-to-ass backend: {backend!r} (choose opencv, bezier, vtracer, or auto)"
        )
    if backend in ("vtracer", "auto"):
        try:
            return _vtracer_file_to_ass(
                path,
                scale=kwargs.get("scale", 1),
                precision=kwargs.get("precision", 2),
            )
        except ImportError:
            if backend == "vtracer":
                raise
    cv2 = _cv2()
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"Could not read mask image: {path}")
    if backend == "bezier":
        return mask_to_ass_bezier(img, **kwargs)
    opencv_kwargs = {
        k: v for k, v in kwargs.items()
        if k not in ("sign_roi", "outside_epsilon", "cusp_angle_deg")
    }
    res = mask_to_ass(img, **opencv_kwargs)
    res["backend"] = "opencv"
    return res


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


def _drawing_to_pathops(drawing_str: str, p_scale: int = 1):
    """Convert an ASS drawing directly into a skia-pathops Path preserving cubic Beziers."""
    import pathops  # type: ignore[import-not-found]

    factor = _scale_factor(p_scale)
    expanded, _ = _expand_implicit_drawing(drawing_str)
    cmds = parse_ass_drawing_commands(expanded)
    path = pathops.Path()
    pen = path.getPen()
    started = False
    for item in cmds:
        cmd = item["cmd"]
        pts = [(p[0] / factor, p[1] / factor) for p in item["pts"]]
        if cmd in ("m", "n"):
            if started:
                pen.closePath()
            if pts:
                pen.moveTo(pts[0])
                started = True
        elif cmd == "l" and pts:
            if not started:
                pen.moveTo(pts[0])
                started = True
            else:
                pen.lineTo(pts[0])
        elif cmd == "b" and len(pts) >= 3:
            if not started:
                pen.moveTo(pts[0])
                started = True
            pen.curveTo(pts[0], pts[1], pts[2])
        elif cmd == "c":
            if started:
                pen.closePath()
                started = False
    if started:
        pen.closePath()
    return path


def _pathops_to_ass(path, p_scale: int = 1, precision: int = 2) -> tuple[str, int]:
    """Serialize a skia-pathops Path back to an ASS drawing string preserving `b` curves."""
    import pathops  # type: ignore[import-not-found]

    factor = _scale_factor(p_scale)
    parts: list[str] = []
    contour_count = 0
    cur_pt = (0.0, 0.0)
    start_pt = (0.0, 0.0)
    for verb, pts in path:
        if verb == pathops.PathVerb.MOVE:
            contour_count += 1
            x, y = pts[0]
            cur_pt = (float(x), float(y))
            start_pt = cur_pt
            parts.extend(["m", fmt_num(x * factor, precision), fmt_num(y * factor, precision)])
        elif verb == pathops.PathVerb.LINE:
            x, y = pts[0]
            cur_pt = (float(x), float(y))
            parts.extend(["l", fmt_num(x * factor, precision), fmt_num(y * factor, precision)])
        elif verb == pathops.PathVerb.QUAD:
            # Exact quadratic (cur_pt, p1, p2) -> cubic (c1, c2, p2) degree elevation
            p0 = cur_pt
            p1 = (float(pts[0][0]), float(pts[0][1]))
            p2 = (float(pts[1][0]), float(pts[1][1]))
            c1 = (p0[0] + (2.0 / 3.0) * (p1[0] - p0[0]), p0[1] + (2.0 / 3.0) * (p1[1] - p0[1]))
            c2 = (p2[0] + (2.0 / 3.0) * (p1[0] - p2[0]), p2[1] + (2.0 / 3.0) * (p1[1] - p2[1]))
            cur_pt = p2
            parts.extend([
                "b",
                fmt_num(c1[0] * factor, precision), fmt_num(c1[1] * factor, precision),
                fmt_num(c2[0] * factor, precision), fmt_num(c2[1] * factor, precision),
                fmt_num(p2[0] * factor, precision), fmt_num(p2[1] * factor, precision),
            ])
        elif verb == pathops.PathVerb.CUBIC:
            (x1, y1), (x2, y2), (x3, y3) = pts[0], pts[1], pts[2]
            cur_pt = (float(x3), float(y3))
            parts.extend([
                "b",
                fmt_num(x1 * factor, precision), fmt_num(y1 * factor, precision),
                fmt_num(x2 * factor, precision), fmt_num(y2 * factor, precision),
                fmt_num(x3 * factor, precision), fmt_num(y3 * factor, precision),
            ])
        elif verb == pathops.PathVerb.CLOSE:
            cur_pt = start_pt
            parts.append("c")
    return " ".join(parts), contour_count


def _boolean_pathops(drawing_a: str, drawing_b: str, op: str, p_scale: int, precision: int) -> tuple[str, int]:
    import pathops  # type: ignore[import-not-found]

    op_map = {
        "union": pathops.PathOp.UNION,
        "difference": pathops.PathOp.DIFFERENCE,
        "intersection": pathops.PathOp.INTERSECTION,
        "xor": pathops.PathOp.XOR,
    }
    pa = _drawing_to_pathops(drawing_a, p_scale=p_scale)
    pb = _drawing_to_pathops(drawing_b, p_scale=p_scale)
    res = pathops.op(pa, pb, op_map[op], fix_winding=True)
    res.simplify()
    return _pathops_to_ass(res, p_scale=p_scale, precision=precision)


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
    backend: str = "auto",
) -> dict:
    """Compute a 2D boolean operation on two ASS drawings.

    Backend selection (`backend='auto'`):
      1. `skia-pathops` (`pathops`) if installed — preserves exact cubic `b` Bezier curves.
      2. `shapely` if installed — analytical polygon boolean with forced winding.
      3. OpenCV mask raster boolean when `fallback_raster=True` or `backend='raster'`.
    """
    if op not in _BOOL_OPS:
        raise ValueError(f"op must be one of {_BOOL_OPS}, got {op!r}")
    if backend not in ("auto", "pathops", "shapely", "raster"):
        raise ValueError(f"Unsupported boolean backend: {backend!r}")
    _scale_factor(p_scale)

    if backend in ("auto", "pathops"):
        try:
            drawing, poly_count = _boolean_pathops(drawing_a, drawing_b, op, p_scale=p_scale, precision=precision)
            return {
                "schema": "ass-studio.shape-boolean.v1",
                "op": op,
                "backend": "pathops",
                "drawing": drawing,
                "polygon_count": poly_count if drawing else 0,
                "p_scale": int(p_scale),
                "empty": drawing == "",
            }
        except ImportError:
            if backend == "pathops":
                raise ImportError(
                    "skia-pathops is required for --backend pathops. Install with: pip install skia-pathops"
                )

    rings_a = drawing_to_polygons(drawing_a, p_scale=p_scale, bezier_steps=bezier_steps)
    rings_b = drawing_to_polygons(drawing_b, p_scale=p_scale, bezier_steps=bezier_steps)

    used_backend = "shapely"
    if backend == "raster":
        used_backend = "raster"
        out_rings = _boolean_raster(
            rings_a, rings_b, op,
            raster_scale=raster_scale, raster_epsilon=raster_epsilon, raster_pad=raster_pad,
        )
    else:
        try:
            out_rings = _boolean_shapely(rings_a, rings_b, op)
        except ImportError as exc:
            if not fallback_raster:
                raise ImportError(
                    "skia-pathops or shapely is required for analytical boolean operations. "
                    "Install with: pip install skia-pathops shapely "
                    "(or pass --fallback-raster to use OpenCV mask boolean)."
                ) from exc
            used_backend = "raster"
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
        "backend": used_backend,
        "drawing": drawing,
        "polygon_count": len(out_rings) if drawing else 0,
        "p_scale": int(p_scale),
        "empty": drawing == "",
    }


# ---------------------------------------------------------------------------
# 6. DepCtrl Vector Craft & Wave 2 Offset / Stroke-to-Outline (pyclipr + fallback)
# ---------------------------------------------------------------------------

def merge_drawings(
    items: Sequence[dict],
    p_scale: int = 1,
    precision: int = 2,
    normalize: bool = False,
) -> dict:
    """Combine multiple ASS \\p drawings with optional (x, y) offsets into one drawing (l0.MergeDrawings).

    Each item is `{"drawing": str, "pos": [dx, dy]}` (pos defaults to [0, 0]).
    """
    _scale_factor(p_scale)
    parts: list[str] = []
    for it in items:
        drw = str(it.get("drawing", "")).strip()
        if not drw:
            continue
        pos = it.get("pos", [0.0, 0.0])
        dx, dy = float(pos[0]), float(pos[1])
        if abs(dx) > 1e-9 or abs(dy) > 1e-9:
            mat = [[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]]
            shifted = _sanitize_drawing_tokens(
                transform_ass_drawing(drw, mat, p_scale=int(p_scale), precision=int(precision))
            )
            parts.append(shifted)
        else:
            parts.append(drw)
    merged = " ".join(p for p in parts if p)
    norm_info = None
    if normalize and merged:
        norm_info = normalize_drawing(merged, p_scale=p_scale, precision=precision)
        merged = norm_info["drawing"]
    res = {
        "schema": "ass-studio.merge-drawings.v1",
        "input_count": len(items),
        "p_scale": int(p_scale),
        "drawing": merged,
        "empty": merged == "",
    }
    if norm_info is not None:
        res["normalized"] = norm_info
    return res


def flip_mask(
    drawing_str: str,
    frame_box: Sequence[float] | None = None,
    p_scale: int = 1,
    precision: int = 2,
    bezier_steps: int = 12,
) -> dict:
    """Reverse contour winding of an ASS mask drawing; optionally wrap in an outer frame box
    with opposite winding to punch hollow holes (unanimated Masquerade Flip Mask)."""
    _scale_factor(p_scale)
    rings = drawing_to_polygons(drawing_str, p_scale=p_scale, bezier_steps=bezier_steps)
    flipped = [list(reversed(r)) for r in rings if len(r) >= 3]
    if frame_box is not None:
        x0, y0, x1, y1 = [float(v) for v in frame_box]
        if x1 <= x0 or y1 <= y0:
            raise ValueError("frame_box [x0, y0, x1, y1] must satisfy x1 > x0 and y1 > y0")
        outer = orient_ring([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], positive=True)
        # Ensure holes have opposite (negative) winding relative to outer frame box.
        holes = [orient_ring(r, positive=False) for r in rings if len(r) >= 3]
        out_rings = [outer] + holes
    else:
        out_rings = flipped
    drawing = polygons_to_ass(out_rings, scale=p_scale, precision=precision)
    return {
        "schema": "ass-studio.flip-mask.v1",
        "p_scale": int(p_scale),
        "has_frame_box": frame_box is not None,
        "contour_count": len(out_rings),
        "drawing": drawing,
        "empty": drawing == "",
    }


def _offset_polygon_pure(ring: Sequence[tuple[float, float]], delta: float, miter_limit: float = 2.5) -> list[tuple[float, float]]:
    """Pure-Python miter/bevel offset for a simple closed polygon (zero-dep fallback)."""
    n = len(ring)
    if n < 3 or abs(delta) < 1e-9:
        return list(ring)
    # Orient ring to positive signed area (CCW in math coords; outward normal points right of edge)
    pts = orient_ring(ring, positive=True)
    # Compute unit outward normals for each edge (p_i -> p_{i+1})
    normals: list[tuple[float, float]] = []
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        ln = math.hypot(dx, dy)
        if ln < 1e-12:
            normals.append((0.0, 0.0))
        else:
            # For positive signed_area ring, outward normal is (dy/ln, -dx/ln)
            normals.append((dy / ln, -dx / ln))

    out: list[tuple[float, float]] = []
    for i in range(n):
        n_prev = normals[(i - 1) % n]
        n_curr = normals[i]
        bx = n_prev[0] + n_curr[0]
        by = n_prev[1] + n_curr[1]
        blen = math.hypot(bx, by)
        if blen < 1e-9:
            out.append((pts[i][0] + n_curr[0] * delta, pts[i][1] + n_curr[1] * delta))
            continue
        bx /= blen
        by /= blen
        cos_half = max(0.15, n_curr[0] * bx + n_curr[1] * by)
        miter_scale = min(float(miter_limit), 1.0 / cos_half)
        out.append((pts[i][0] + bx * delta * miter_scale, pts[i][1] + by * delta * miter_scale))
    cleaned = _dedup_ring(out, tol=1e-6)
    if len(cleaned) < 3:
        return []
    # Reject inverted collapse on extreme negative deflate
    if delta < 0.0 and signed_area(cleaned) <= 1e-6:
        return []
    return cleaned


def offset_drawing(
    drawing_str: str,
    delta: float,
    join_type: str = "round",
    end_type: str = "polygon",
    p_scale: int = 1,
    precision: int = 2,
    bezier_steps: int = 12,
    miter_limit: float = 2.0,
) -> dict:
    """Inflate (delta > 0) or deflate (delta < 0) an ASS drawing (ILL.Shapery Offset).

    Backend priority:
      1. Optional lazy-imported `pyclipr` (Clipper2 exact integer offset).
      2. Optional lazy-imported `shapely` (`buffer`).
      3. Built-in pure-Python miter/bevel polygon offset fallback.
    """
    _scale_factor(p_scale)
    rings = drawing_to_polygons(drawing_str, p_scale=p_scale, bezier_steps=bezier_steps)
    if not rings:
        return {
            "schema": "ass-studio.shape-offset.v1",
            "backend": "none",
            "delta": float(delta),
            "drawing": "",
            "polygon_count": 0,
            "empty": True,
        }

    out_rings: list[list[tuple[float, float]]] = []
    backend = "pure_python"
    warnings: list[str] = []

    try:
        import pyclipr  # type: ignore[import-not-found]

        join_map = {
            "round": pyclipr.JoinType.Round,
            "miter": pyclipr.JoinType.Miter,
            "square": pyclipr.JoinType.Square,
        }
        end_map = {
            "polygon": pyclipr.EndType.Polygon,
            "round": pyclipr.EndType.Round,
            "square": pyclipr.EndType.Square,
            "butt": pyclipr.EndType.Butt,
        }
        po = pyclipr.ClipperOffset()
        po.scaleFactor = 1000.0
        po.miterLimit = float(miter_limit)
        po.addPaths(rings, join_map.get(join_type, pyclipr.JoinType.Round), end_map.get(end_type, pyclipr.EndType.Polygon))
        res_paths = po.execute(float(delta))
        for path in res_paths:
            pts = [(float(p[0]), float(p[1])) for p in path]
            pts = _dedup_ring(pts)
            if len(pts) >= 3:
                out_rings.append(pts)
        backend = "pyclipr"
    except ImportError:
        try:
            from shapely.geometry.polygon import orient

            join_style = {"round": 1, "miter": 2, "square": 3}.get(join_type, 1)
            geom = _rings_to_shapely(rings)
            buffered = geom.buffer(float(delta), join_style=join_style, mitre_limit=float(miter_limit))
            for poly in _extract_shapely_polygons(buffered):
                if poly.is_empty or poly.area < 1e-9:
                    continue
                oriented = orient(poly, sign=1.0)
                ext = [(float(x), float(y)) for x, y in list(oriented.exterior.coords)[:-1]]
                if len(ext) >= 3:
                    out_rings.append(ext)
                for interior in oriented.interiors:
                    hole = [(float(x), float(y)) for x, y in list(interior.coords)[:-1]]
                    if len(hole) >= 3:
                        out_rings.append(hole)
            backend = "shapely"
        except ImportError:
            warnings.append("pyclipr and shapely not installed; used pure-Python miter polygon offset fallback")
            for ring in rings:
                is_outer = signed_area(ring) >= 0.0
                eff_delta = float(delta) if is_outer else -float(delta)
                res_ring = _offset_polygon_pure(ring, eff_delta, miter_limit=miter_limit)
                if res_ring:
                    out_rings.append(orient_ring(res_ring, positive=is_outer))
            backend = "pure_python"

    drawing = polygons_to_ass(out_rings, scale=p_scale, precision=precision)
    res = {
        "schema": "ass-studio.shape-offset.v1",
        "backend": backend,
        "delta": float(delta),
        "join_type": join_type,
        "p_scale": int(p_scale),
        "polygon_count": len(out_rings) if drawing else 0,
        "drawing": drawing,
        "empty": drawing == "",
    }
    if warnings:
        res["warnings"] = warnings
    return res


def stroke_to_outline(
    drawing_str: str,
    width: float,
    join_type: str = "round",
    end_type: str = "round",
    p_scale: int = 1,
    precision: int = 2,
    bezier_steps: int = 12,
) -> dict:
    """Expand an open (or closed) ASS path stroke into a closed filled outline polygon
    so `libass` never auto-closes open strokes into unwanted wedges.

    Uses optional `pyclipr` (Clipper2 open-path offset) when installed, with a pure-Python
    ribbon expansion fallback when unavailable.
    """
    half_w = float(width) * 0.5
    if half_w <= 0.0:
        raise ValueError("stroke width must be > 0")
    factor = _scale_factor(p_scale)
    expanded, _ = _expand_implicit_drawing(drawing_str)
    cmds = parse_ass_drawing_commands(expanded)
    polylines: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    for item in cmds:
        cmd = item["cmd"]
        pts = [(p[0] / factor, p[1] / factor) for p in item["pts"]]
        if cmd in ("m", "n"):
            if len(cur) >= 2:
                polylines.append(cur)
            cur = [pts[0]] if pts else []
        elif cmd == "l" and pts:
            cur.append(pts[0])
        elif cmd == "b" and len(pts) >= 3 and cur:
            cur.extend(_flatten_cubic(cur[-1], pts[0], pts[1], pts[2], bezier_steps))
        elif cmd == "c":
            if len(cur) >= 2:
                cur.append(cur[0])
                polylines.append(cur)
            cur = []
    if len(cur) >= 2:
        polylines.append(cur)

    if not polylines:
        return {
            "schema": "ass-studio.stroke-to-outline.v1",
            "backend": "none",
            "width": float(width),
            "drawing": "",
            "polygon_count": 0,
            "empty": True,
        }

    out_rings: list[list[tuple[float, float]]] = []
    backend = "pure_python"
    warnings: list[str] = []
    try:
        import pyclipr  # type: ignore[import-not-found]

        join_map = {"round": pyclipr.JoinType.Round, "miter": pyclipr.JoinType.Miter, "square": pyclipr.JoinType.Square}
        end_map = {"round": pyclipr.EndType.Round, "square": pyclipr.EndType.Square, "butt": pyclipr.EndType.Butt}
        po = pyclipr.ClipperOffset()
        po.scaleFactor = 1000.0
        po.addPaths(polylines, join_map.get(join_type, pyclipr.JoinType.Round), end_map.get(end_type, pyclipr.EndType.Round))
        for path in po.execute(half_w):
            pts = _dedup_ring([(float(p[0]), float(p[1])) for p in path])
            if len(pts) >= 3:
                out_rings.append(pts)
        backend = "pyclipr"
    except ImportError:
        warnings.append("pyclipr not installed; used pure-Python ribbon stroke expansion fallback")
        for pl in polylines:
            left_pts: list[tuple[float, float]] = []
            right_pts: list[tuple[float, float]] = []
            m = len(pl)
            for i in range(m):
                if i == 0:
                    dx, dy = pl[1][0] - pl[0][0], pl[1][1] - pl[0][1]
                elif i == m - 1:
                    dx, dy = pl[-1][0] - pl[-2][0], pl[-1][1] - pl[-2][1]
                else:
                    dx1, dy1 = pl[i][0] - pl[i - 1][0], pl[i][1] - pl[i - 1][1]
                    dx2, dy2 = pl[i + 1][0] - pl[i][0], pl[i + 1][1] - pl[i][1]
                    l1, l2 = max(1e-9, math.hypot(dx1, dy1)), max(1e-9, math.hypot(dx2, dy2))
                    dx, dy = dx1 / l1 + dx2 / l2, dy1 / l1 + dy2 / l2
                ln = math.hypot(dx, dy)
                if ln < 1e-9:
                    nx, ny = 0.0, 1.0
                else:
                    nx, ny = -dy / ln, dx / ln
                left_pts.append((pl[i][0] + nx * half_w, pl[i][1] + ny * half_w))
                right_pts.append((pl[i][0] - nx * half_w, pl[i][1] - ny * half_w))
            ribbon = _dedup_ring(left_pts + list(reversed(right_pts)))
            if len(ribbon) >= 3:
                out_rings.append(orient_ring(ribbon, positive=True))
        backend = "pure_python"

    drawing = polygons_to_ass(out_rings, scale=p_scale, precision=precision)
    res = {
        "schema": "ass-studio.stroke-to-outline.v1",
        "backend": backend,
        "width": float(width),
        "p_scale": int(p_scale),
        "polygon_count": len(out_rings) if drawing else 0,
        "drawing": drawing,
        "empty": drawing == "",
    }
    if warnings:
        res["warnings"] = warnings
    return res


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _get_agent_io():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        return _common.load_agent_io()
    except ImportError:
        class _AgentIOFallback:
            @staticmethod
            def add_compact_arg(p):
                p.add_argument("--compact", action="store_true", help="Emit compact JSON summary")
            @staticmethod
            def add_schema_arg(p):
                p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")
            @staticmethod
            def is_compact(flag=False):
                import os as _os
                return bool(flag) or _os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")
            @classmethod
            def emit_json(cls, data, *, compact=False, max_items=10, report_path=None, stream=None):
                out = stream if stream is not None else sys.stdout
                sep = (",", ":") if cls.is_compact(compact) else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep), file=out)
            @classmethod
            def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                cls.emit_json(schema_dict, compact=compact, stream=stream)
                return 0
        return _AgentIOFallback


def _emit_json(payload: dict, output: str | None, compact: bool = False) -> None:
    agent_io = _get_agent_io()
    if output:
        Path(output).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        if agent_io.is_compact(compact):
            agent_io.emit_json(payload, compact=True, report_path=output)
    else:
        agent_io.emit_json(payload, compact=compact)


def round_corners(
    drawing: str,
    radius: float,
    *,
    mode: str = "absolute",
    p_scale: int = 1,
    precision: int = 2,
) -> dict:
    """Round or chamfer polygon corners of an ASS drawing (ILL RoundingPath port).
    Clamps tangent length to min(len1, len2)/2 so oversized radii never self-intersect.
    """
    if mode not in ("absolute", "relative", "chamfer"):
        raise ValueError(f"Unsupported round-corners mode: {mode!r}")
    r_val = float(radius)
    if r_val < 0:
        raise ValueError("radius must be non-negative")
    scale_mul = float(1 << (int(p_scale) - 1))
    polys = drawing_to_polygons(drawing, p_scale=p_scale)
    if not polys:
        raise ValueError("No valid polygon contours found in drawing")
    parts: list[str] = []
    rounded_vertices = 0
    for ring in polys:
        pts = list(ring)
        if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6:
            pts.pop()
        n = len(pts)
        if n < 3:
            continue
        contour_cmds: list[str] = []
        first_pt: tuple[float, float] | None = None
        for i in range(n):
            p_prev = pts[(i - 1) % n]
            p_curr = pts[i]
            p_next = pts[(i + 1) % n]
            v1x, v1y = p_prev[0] - p_curr[0], p_prev[1] - p_curr[1]
            v2x, v2y = p_next[0] - p_curr[0], p_next[1] - p_curr[1]
            len1 = math.hypot(v1x, v1y)
            len2 = math.hypot(v2x, v2y)
            if len1 < 1e-6 or len2 < 1e-6:
                continue
            u1x, u1y = v1x / len1, v1y / len1
            u2x, u2y = v2x / len2, v2y / len2
            cos_a = max(-1.0, min(1.0, u1x * u2x + u1y * u2y))
            ang = math.acos(cos_a)
            if r_val == 0.0 or ang < 1e-3 or abs(math.pi - ang) < 1e-3:
                px, py = p_curr[0] * scale_mul, p_curr[1] * scale_mul
                if first_pt is None:
                    first_pt = (px, py)
                    contour_cmds.append(f"m {fmt_num(px, precision)} {fmt_num(py, precision)}")
                else:
                    contour_cmds.append(f"l {fmt_num(px, precision)} {fmt_num(py, precision)}")
                continue
            tan_half = abs(math.tan(ang / 2.0))
            if mode == "relative":
                seg = min(len1, len2) * min(0.5, r_val)
            else:
                seg = min(r_val / max(1e-9, tan_half), min(len1, len2) * 0.5)
            psx, psy = (p_curr[0] + u1x * seg) * scale_mul, (p_curr[1] + u1y * seg) * scale_mul
            pex, pey = (p_curr[0] + u2x * seg) * scale_mul, (p_curr[1] + u2y * seg) * scale_mul
            if first_pt is None:
                first_pt = (psx, psy)
                contour_cmds.append(f"m {fmt_num(psx, precision)} {fmt_num(psy, precision)}")
            else:
                contour_cmds.append(f"l {fmt_num(psx, precision)} {fmt_num(psy, precision)}")
            if mode == "chamfer":
                contour_cmds.append(f"l {fmt_num(pex, precision)} {fmt_num(pey, precision)}")
            else:
                arc_ang = math.pi - ang
                r_eff = seg * tan_half
                k = 0.551915024494 if abs(arc_ang - math.pi / 2.0) < 1e-4 else (4.0 / 3.0) * math.tan(arc_ang / 4.0)
                handle = r_eff * k * scale_mul
                c1x, c1y = psx - u1x * handle, psy - u1y * handle
                c2x, c2y = pex - u2x * handle, pey - u2y * handle
                contour_cmds.append(
                    f"b {fmt_num(c1x, precision)} {fmt_num(c1y, precision)} "
                    f"{fmt_num(c2x, precision)} {fmt_num(c2y, precision)} "
                    f"{fmt_num(pex, precision)} {fmt_num(pey, precision)}"
                )
            rounded_vertices += 1
        if contour_cmds:
            parts.append(" ".join(contour_cmds))
    return {
        "schema": "ass-studio.round-corners.v1",
        "mode": mode,
        "radius": r_val,
        "p_scale": int(p_scale),
        "contours": len(parts),
        "rounded_vertices": rounded_vertices,
        "drawing": " ".join(parts),
    }


def _bezier_ellipse_cmd(cx: float, cy: float, rx: float, ry: float, *, reverse: bool = False, precision: int = 2) -> str:
    k = 0.5522847498
    kx, ky = rx * k, ry * k
    if not reverse:
        # Clockwise in screen Y-down coordinates
        pts = [
            ((cx, cy - ry), (cx + kx, cy - ry), (cx + rx, cy - ky), (cx + rx, cy)),
            ((cx + rx, cy), (cx + rx, cy + ky), (cx + kx, cy + ry), (cx, cy + ry)),
            ((cx, cy + ry), (cx - kx, cy + ry), (cx - rx, cy + ky), (cx - rx, cy)),
            ((cx - rx, cy), (cx - rx, cy - ky), (cx - kx, cy - ry), (cx, cy - ry)),
        ]
    else:
        # Counter-clockwise (opposite winding hole for libass nonzero rule)
        pts = [
            ((cx, cy - ry), (cx - kx, cy - ry), (cx - rx, cy - ky), (cx - rx, cy)),
            ((cx - rx, cy), (cx - rx, cy + ky), (cx - kx, cy + ry), (cx, cy + ry)),
            ((cx, cy + ry), (cx + kx, cy + ry), (cx + rx, cy + ky), (cx + rx, cy)),
            ((cx + rx, cy), (cx + rx, cy - ky), (cx + kx, cy - ry), (cx, cy - ry)),
        ]
    sx, sy = pts[0][0]
    cmds = [f"m {fmt_num(sx, precision)} {fmt_num(sy, precision)}"]
    for _, c1, c2, p2 in pts:
        cmds.append(
            f"b {fmt_num(c1[0], precision)} {fmt_num(c1[1], precision)} "
            f"{fmt_num(c2[0], precision)} {fmt_num(c2[1], precision)} "
            f"{fmt_num(p2[0], precision)} {fmt_num(p2[1], precision)}"
        )
    return " ".join(cmds)


def vector_gradient(
    mode: str = "box",
    *,
    width: float = 200.0,
    height: float = 100.0,
    steps: int = 8,
    direction: str = "vertical",
    precision: int = 2,
) -> dict:
    """Generate single-layer triangular-sum vector blur gradient (PhosCity VectorGradient port).
    Spaces bars/rings with arithmetic widths [N..1] and gaps [1..N] so \blur yields a linear alpha ramp.
    """
    if mode not in ("box", "rings"):
        raise ValueError(f"Unsupported vector-gradient mode: {mode!r}")
    n = int(steps)
    if n < 1 or width <= 0 or height <= 0:
        raise ValueError("steps >= 1 and width, height > 0 are required")
    tri_sum = n * (n + 1) / 2.0
    parts: list[str] = []
    if mode == "box":
        if direction not in ("vertical", "horizontal"):
            raise ValueError(f"Unsupported direction: {direction!r}")
        span = float(height) if direction == "vertical" else float(width)
        scale = (span / 2.0) / tri_sum
        cursor = 0.0
        for i in range(n):
            bar = (n - i) * scale
            gap = (i + 1) * scale
            if direction == "vertical":
                x0, y0, x1, y1 = 0.0, cursor, float(width), cursor + bar
            else:
                x0, y0, x1, y1 = cursor, 0.0, cursor + bar, float(height)
            parts.append(
                f"m {fmt_num(x0, precision)} {fmt_num(y0, precision)} "
                f"l {fmt_num(x1, precision)} {fmt_num(y0, precision)} "
                f"{fmt_num(x1, precision)} {fmt_num(y1, precision)} "
                f"{fmt_num(x0, precision)} {fmt_num(y1, precision)}"
            )
            cursor += bar + gap
    else:
        cx, cy = float(width) / 2.0, float(height) / 2.0
        scale_x = (cx / 2.0) / tri_sum
        scale_y = (cy / 2.0) / tri_sum
        rx_cur, ry_cur = cx, cy
        for i in range(n):
            bx, by = (n - i) * scale_x, (n - i) * scale_y
            gx, gy = (i + 1) * scale_x, (i + 1) * scale_y
            inner_rx, inner_ry = max(0.0, rx_cur - bx), max(0.0, ry_cur - by)
            parts.append(_bezier_ellipse_cmd(cx, cy, rx_cur, ry_cur, reverse=False, precision=precision))
            if inner_rx > 1e-3 and inner_ry > 1e-3:
                parts.append(_bezier_ellipse_cmd(cx, cy, inner_rx, inner_ry, reverse=True, precision=precision))
            rx_cur, ry_cur = max(0.0, inner_rx - gx), max(0.0, inner_ry - gy)
    return {
        "schema": "ass-studio.vector-gradient.v1",
        "mode": mode,
        "direction": direction if mode == "box" else "radial",
        "steps": n,
        "width": float(width),
        "height": float(height),
        "drawing": " ".join(parts),
    }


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
    p_mask.add_argument(
        "--backend",
        choices=["opencv", "bezier", "vtracer", "auto"],
        default="opencv",
        help="Vectorization backend (default: opencv; bezier uses pure-Python subpixel Marching Squares + Schneider Bezier)",
    )
    p_mask.add_argument("--epsilon", type=float, default=1.0, help="approxPolyDP / Bezier max error in pixels")
    p_mask.add_argument("--scale", type=int, default=1, choices=[1, 2, 3], help="ASS \\p scale (1|2|3)")
    p_mask.add_argument("--threshold", type=int, default=127, help="Binarization / iso-level threshold 0..255")
    p_mask.add_argument("--invert", action="store_true", help="Invert mask before extracting contours")
    p_mask.add_argument("--min-area", type=float, default=1.0, help="Minimum contour area in px^2")
    p_mask.add_argument("--precision", type=int, default=0, help="Decimal precision after scaling")
    p_mask.add_argument("--channel", choices=["auto", "gray", "alpha"], default="auto")
    p_mask.add_argument("--sign-roi", nargs=4, type=float, metavar=("X", "Y", "W", "H"), help="Optional sign ROI for adaptive precision (bezier backend)")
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

    p_bool = sub.add_parser("boolean", help="Boolean op on two ASS drawings (skia-pathops / shapely / raster)")
    p_bool.add_argument("--op", required=True, choices=list(_BOOL_OPS))
    p_bool.add_argument("--a", required=True, help="First ASS drawing string")
    p_bool.add_argument("--b", required=True, help="Second ASS drawing string")
    p_bool.add_argument("--backend", choices=["auto", "pathops", "shapely", "raster"], default="auto")
    p_bool.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_bool.add_argument("--precision", type=int, default=2)
    p_bool.add_argument("--bezier-steps", type=int, default=12)
    p_bool.add_argument(
        "--fallback-raster",
        action="store_true",
        help="Fall back to OpenCV mask boolean when pathops/shapely are not installed",
    )
    p_bool.add_argument("--raster-scale", type=float, default=2.0)
    p_bool.add_argument("--raster-epsilon", type=float, default=0.5)
    p_bool.add_argument("--output", help="Optional output JSON path")

    p_merge = sub.add_parser("merge-drawings", help="Combine multiple ASS \\p drawings with offsets (l0.MergeDrawings)")
    p_merge.add_argument("--spec", required=True, help='JSON file with [{"drawing": "...", "pos": [dx, dy]}, ...]')
    p_merge.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_merge.add_argument("--precision", type=int, default=2)
    p_merge.add_argument("--normalize", action="store_true")
    p_merge.add_argument("--output", help="Optional output JSON path")

    p_flip = sub.add_parser("flip-mask", help="Reverse contour winding and optionally wrap in frame box (Masquerade)")
    p_flip.add_argument("--drawing", required=True, help="ASS drawing string")
    p_flip.add_argument("--frame-box", nargs=4, type=float, metavar=("X0", "Y0", "X1", "Y1"))
    p_flip.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_flip.add_argument("--precision", type=int, default=2)
    p_flip.add_argument("--output", help="Optional output JSON path")

    p_off = sub.add_parser("offset", help="Inflate/deflate ASS drawing (pyclipr / shapely / pure-Python)")
    p_off.add_argument("--drawing", required=True, help="ASS drawing string")
    p_off.add_argument("--delta", type=float, required=True, help="Offset distance in px (>0 inflate, <0 deflate)")
    p_off.add_argument("--join", choices=["round", "miter", "square"], default="round")
    p_off.add_argument("--end", choices=["polygon", "round", "square", "butt"], default="polygon")
    p_off.add_argument("--miter-limit", type=float, default=2.0)
    p_off.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_off.add_argument("--precision", type=int, default=2)
    p_off.add_argument("--output", help="Optional output JSON path")

    p_stk = sub.add_parser("stroke-to-outline", help="Expand open/closed path stroke to closed outline polygon")
    p_stk.add_argument("--drawing", required=True, help="ASS drawing string")
    p_stk.add_argument("--width", type=float, required=True, help="Stroke width in px")
    p_stk.add_argument("--join", choices=["round", "miter", "square"], default="round")
    p_stk.add_argument("--end", choices=["round", "square", "butt"], default="round")
    p_stk.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_stk.add_argument("--precision", type=int, default=2)
    p_stk.add_argument("--output", help="Optional output JSON path")

    p_rc = sub.add_parser("round-corners", help="Round or chamfer ASS polygon corners with safe tangent clamping (ILL RoundingPath)")
    p_rc.add_argument("--drawing", required=True, help="ASS drawing string")
    p_rc.add_argument("--radius", type=float, required=True, help="Corner radius in px (or 0..0.5 ratio for relative mode)")
    p_rc.add_argument("--mode", choices=["absolute", "relative", "chamfer"], default="absolute")
    p_rc.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_rc.add_argument("--precision", type=int, default=2)
    p_rc.add_argument("--output", help="Optional output JSON path")

    p_vg = sub.add_parser("vector-gradient", help="Generate single-layer triangular-sum vector blur gradient (PhosCity VectorGradient)")
    p_vg.add_argument("--mode", choices=["box", "rings"], default="box")
    p_vg.add_argument("--width", type=float, default=200.0)
    p_vg.add_argument("--height", type=float, default=100.0)
    p_vg.add_argument("--steps", type=int, default=8)
    p_vg.add_argument("--direction", choices=["vertical", "horizontal"], default="vertical")
    p_vg.add_argument("--precision", type=int, default=2)
    p_vg.add_argument("--output", help="Optional output JSON path")

    p_tf = sub.add_parser("texture-fill", help="Clip a vector texture ASS drawing inside a base outline drawing (RheaSigns AddTexture)")
    p_tf.add_argument("--base", required=True, help="Target outline/shape ASS drawing")
    p_tf.add_argument("--texture", required=True, help="Vector texture/pattern ASS drawing to clip inside --base")
    p_tf.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_tf.add_argument("--precision", type=int, default=2)
    p_tf.add_argument("--bezier-steps", type=int, default=16)
    p_tf.add_argument("--backend", choices=["auto", "pyclipper", "shapely"], default="auto")
    p_tf.add_argument("--output", help="Optional output JSON path")

    agent_io = _get_agent_io()
    for _sp in sub.choices.values():
        agent_io.add_compact_arg(_sp)
        agent_io.add_schema_arg(_sp)

    _shape_schemas = {
        "normalize": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py normalize",
            "required_args": ["--drawing"],
            "optional_flags": ["--p-scale", "--precision", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py normalize --drawing "m 10 20 l 50 20 50 60 10 60" --compact',
        },
        "mask-to-ass": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py mask-to-ass",
            "required_args": ["--input"],
            "optional_flags": ["--backend", "--epsilon", "--scale", "--threshold", "--invert", "--min-area", "--precision", "--channel", "--sign-roi", "--output", "--compact"],
            "minimal_example": "python3 scripts/shape_ops.py mask-to-ass --input mask.png --backend bezier --scale 2 --compact",
        },
        "clip-halfplane": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py clip-halfplane",
            "required_args": ["--drawing", "--a", "--b", "--c"],
            "optional_flags": ["--p-scale", "--precision", "--bezier-steps", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py clip-halfplane --drawing "m 0 0 l 100 0 100 100 0 100" --a 1 --b 0 --c -50 --compact',
        },
        "feathered-wipe": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py feathered-wipe",
            "required_args": ["--angle", "--pos", "--width", "--bands"],
            "optional_flags": ["--alpha-ramp", "--span", "--origin", "--scale", "--precision", "--output", "--compact"],
            "minimal_example": "python3 scripts/shape_ops.py feathered-wipe --angle 0 --pos 960 --width 80 --bands 6 --compact",
        },
        "boolean": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py boolean",
            "required_args": ["--op", "--a", "--b"],
            "optional_flags": ["--backend", "--p-scale", "--precision", "--bezier-steps", "--fallback-raster", "--raster-scale", "--raster-epsilon", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py boolean --op difference --a "m 0 0 l 100 0 100 100 0 100" --b "m 25 25 l 75 25 75 75 25 75" --compact',
        },
        "merge-drawings": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py merge-drawings",
            "required_args": ["--spec"],
            "optional_flags": ["--p-scale", "--precision", "--normalize", "--output", "--compact"],
            "minimal_example": "python3 scripts/shape_ops.py merge-drawings --spec drawings.json --normalize --compact",
        },
        "flip-mask": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py flip-mask",
            "required_args": ["--drawing"],
            "optional_flags": ["--frame-box", "--p-scale", "--precision", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py flip-mask --drawing "m 10 10 l 90 10 90 90 10 90" --frame-box 0 0 1920 1080 --compact',
        },
        "offset": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py offset",
            "required_args": ["--drawing", "--delta"],
            "optional_flags": ["--join", "--end", "--miter-limit", "--p-scale", "--precision", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py offset --drawing "m 0 0 l 100 0 100 100 0 100" --delta 4 --compact',
        },
        "stroke-to-outline": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py stroke-to-outline",
            "required_args": ["--drawing", "--width"],
            "optional_flags": ["--join", "--end", "--p-scale", "--precision", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py stroke-to-outline --drawing "m 0 0 l 100 0" --width 6 --compact',
        },
        "round-corners": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py round-corners",
            "required_args": ["--drawing", "--radius"],
            "optional_flags": ["--mode", "--p-scale", "--precision", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py round-corners --drawing "m 0 0 l 100 0 100 50 0 50" --radius 10 --compact',
        },
        "vector-gradient": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py vector-gradient",
            "required_args": [],
            "optional_flags": ["--mode", "--width", "--height", "--steps", "--direction", "--precision", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py vector-gradient --mode box --width 200 --height 100 --steps 8 --compact',
        },
        "texture-fill": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shape_ops.py texture-fill",
            "required_args": ["--base", "--texture"],
            "optional_flags": ["--p-scale", "--precision", "--bezier-steps", "--backend", "--output", "--compact"],
            "minimal_example": 'python3 scripts/shape_ops.py texture-fill --base "m 0 0 l 100 0 100 100 0 100" --texture "m 0 10 l 120 10 120 30 0 30 m 0 50 l 120 50 120 70 0 70" --compact',
        },
    }
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    _tail = raw_argv[1:]
    if raw_argv and "--schema" in raw_argv and set(raw_argv).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "shape_ops.py",
                "subcommands": list(sub.choices.keys()),
                "minimal_example": 'python3 scripts/shape_ops.py normalize --drawing "m 0 0 l 100 0 100 50" --compact',
            },
            compact=("--compact" in raw_argv),
        )
    if raw_argv and raw_argv[0] in _shape_schemas and "--schema" in _tail and set(_tail).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(_shape_schemas[raw_argv[0]], compact=("--compact" in _tail))

    args = parser.parse_args(raw_argv)
    if getattr(args, "schema", False) and args.command in _shape_schemas:
        return agent_io.emit_schema(_shape_schemas[args.command], compact=args.compact)
    try:
        if args.command == "normalize":
            result = normalize_drawing(
                args.drawing, p_scale=args.p_scale, precision=args.precision
            )
        elif args.command == "mask-to-ass":
            extra_kw = {}
            if args.backend == "bezier" and args.sign_roi is not None:
                extra_kw["sign_roi"] = tuple(args.sign_roi)
            result = mask_file_to_ass(
                args.input,
                backend=args.backend,
                epsilon=args.epsilon,
                scale=args.scale,
                threshold=args.threshold,
                invert=args.invert,
                min_area=args.min_area,
                precision=args.precision,
                channel=args.channel,
                **extra_kw,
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
                backend=args.backend,
            )
        elif args.command == "merge-drawings":
            raw_spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
            if isinstance(raw_spec, dict):
                items = raw_spec.get("items", raw_spec.get("drawings"))
            else:
                items = raw_spec
            if not isinstance(items, list):
                raise ValueError("merge-drawings --spec must be a JSON list or an object with an 'items' list")
            result = merge_drawings(items, p_scale=args.p_scale, precision=args.precision, normalize=args.normalize)
        elif args.command == "flip-mask":
            result = flip_mask(args.drawing, frame_box=args.frame_box, p_scale=args.p_scale, precision=args.precision)
        elif args.command == "offset":
            result = offset_drawing(
                args.drawing,
                delta=args.delta,
                join_type=args.join,
                end_type=args.end,
                p_scale=args.p_scale,
                precision=args.precision,
                miter_limit=args.miter_limit,
            )
        elif args.command == "stroke-to-outline":
            result = stroke_to_outline(
                args.drawing,
                width=args.width,
                join_type=args.join,
                end_type=args.end,
                p_scale=args.p_scale,
                precision=args.precision,
            )
        elif args.command == "round-corners":
            result = round_corners(
                args.drawing,
                radius=args.radius,
                mode=args.mode,
                p_scale=args.p_scale,
                precision=args.precision,
            )
        elif args.command == "vector-gradient":
            result = vector_gradient(
                mode=args.mode,
                width=args.width,
                height=args.height,
                steps=args.steps,
                direction=args.direction,
                precision=args.precision,
            )
        elif args.command == "texture-fill":
            result = boolean_op(
                args.base,
                args.texture,
                op="intersection",
                p_scale=args.p_scale,
                precision=args.precision,
                bezier_steps=args.bezier_steps,
                backend=args.backend,
            )
            result["operation"] = "texture-fill"
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    except (ValueError, ImportError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    _emit_json(result, args.output, compact=args.compact)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
