#!/usr/bin/env python3
"""Shared glyph outline flattening, winding, and resampling helpers for ASS Studio font tools.

Internal helper module — used across `font_vi_geometry.py`, `font_vi_qa.py`, `cel_font.py`, and `font_vi_patch.py`.
Pure Python stdlib (no required numpy/fontTools at import time).
"""

from __future__ import annotations

import math
from pathlib import Path
import sys
from typing import Iterable, Sequence

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import _common

Point2D = tuple[float, float]


def signed_area(pts: Sequence[Point2D]) -> float:
    """Shoelace signed area of a closed 2D polygon (>0 CCW, <0 CW in Y-up coords)."""
    n = len(pts)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return 0.5 * acc


def is_cw(pts: Sequence[Point2D]) -> bool:
    """Return True if contour has clockwise winding in standard Y-up font coordinates."""
    return signed_area(pts) < 0.0


def ensure_winding(pts: Sequence[Point2D], *, clockwise: bool = True) -> list[Point2D]:
    """Return a copy of `pts` oriented CW (`clockwise=True`) or CCW (`clockwise=False`)."""
    out = [(float(x), float(y)) for x, y in pts]
    if len(out) < 3:
        return out
    currently_cw = signed_area(out) < 0.0
    if currently_cw != clockwise:
        out.reverse()
    return out


def flatten_quad(p0: Point2D, p1: Point2D, p2: Point2D, steps: int = 8) -> list[Point2D]:
    """Flatten a quadratic Bezier segment into `steps` polyline endpoints (excluding p0)."""
    n = max(1, int(steps))
    out: list[Point2D] = []
    for k in range(1, n + 1):
        t = k / n
        mt = 1.0 - t
        x = mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0]
        y = mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1]
        out.append((x, y))
    return out


def flatten_cubic(p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, steps: int = 10) -> list[Point2D]:
    """Flatten a cubic Bezier segment into `steps` polyline endpoints (excluding p0)."""
    n = max(1, int(steps))
    out: list[Point2D] = []
    for k in range(1, n + 1):
        t = k / n
        mt = 1.0 - t
        x = (mt ** 3) * p0[0] + 3.0 * (mt ** 2) * t * p1[0] + 3.0 * mt * (t ** 2) * p2[0] + (t ** 3) * p3[0]
        y = (mt ** 3) * p0[1] + 3.0 * (mt ** 2) * t * p1[1] + 3.0 * mt * (t ** 2) * p2[1] + (t ** 3) * p3[1]
        out.append((x, y))
    return out


def resample_closed_contour(pts: Sequence[Point2D], step: float) -> list[Point2D]:
    """Resample a closed contour uniformly at approximately `step` units per segment."""
    clean = [(float(x), float(y)) for x, y in pts]
    if len(clean) < 3 or step <= 0:
        return clean
    seg_lens: list[float] = []
    total = 0.0
    n = len(clean)
    for i in range(n):
        p0 = clean[i]
        p1 = clean[(i + 1) % n]
        d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        seg_lens.append(d)
        total += d
    if total <= 1e-9:
        return clean
    count = max(3, int(round(total / step)))
    spacing = total / count
    out: list[Point2D] = []
    seg_idx = 0
    seg_start = 0.0
    for k in range(count):
        target = k * spacing
        while seg_idx < n - 1 and seg_start + seg_lens[seg_idx] < target:
            seg_start += seg_lens[seg_idx]
            seg_idx += 1
        d = seg_lens[seg_idx]
        p0 = clean[seg_idx]
        p1 = clean[(seg_idx + 1) % n]
        t = 0.0 if d <= 1e-9 else max(0.0, min(1.0, (target - seg_start) / d))
        out.append((p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t))
    return out


def rings_bbox(rings: Iterable[Sequence[Point2D]]) -> tuple[float, float, float, float] | None:
    """Compute `(xmin, ymin, xmax, ymax)` across a collection of 2D point rings."""
    xs: list[float] = []
    ys: list[float] = []
    for ring in rings:
        for x, y in ring:
            xs.append(float(x))
            ys.append(float(y))
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


if __name__ == "__main__":
    _common.fail_internal_module("font_outline_utils.py", "python3 scripts/font_vi_patch.py --schema --compact")
