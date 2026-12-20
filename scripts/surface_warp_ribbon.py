#!/usr/bin/env python3
"""Automated dense ribbon extraction, medial skeleton, paint-over & QA pipeline.

Extracted from `surface_warp.py` for modularity; all symbols are re-exported by `surface_warp`.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _sw():
    import surface_warp as sw
    return sw


SURFACE_GROUP_KEY = "surface_warp"


def _cv2(*args, **kwargs):
    return _sw()._cv2(*args, **kwargs)


def _numpy(*args, **kwargs):
    return _sw()._numpy(*args, **kwargs)


def _load_frame_records(*args, **kwargs):
    return _sw()._load_frame_records(*args, **kwargs)


def _parse_roi(*args, **kwargs):
    return _sw()._parse_roi(*args, **kwargs)


def _preflight_write(*args, **kwargs):
    return _sw()._preflight_write(*args, **kwargs)


def _build_ribbon_table(*args, **kwargs):
    return _sw()._build_ribbon_table(*args, **kwargs)


def _format_ass_time(*args, **kwargs):
    return _sw()._format_ass_time(*args, **kwargs)


def _midpoint_boundary_ms(*args, **kwargs):
    return _sw()._midpoint_boundary_ms(*args, **kwargs)


def _regularize_ribbon_heights(*args, **kwargs):
    return _sw()._regularize_ribbon_heights(*args, **kwargs)


def _resolve_actor(*args, **kwargs):
    return _sw()._resolve_actor(*args, **kwargs)


def _sanitize_slug(*args, **kwargs):
    return _sw()._sanitize_slug(*args, **kwargs)


def _smooth_1d_gaussian(*args, **kwargs):
    return _sw()._smooth_1d_gaussian(*args, **kwargs)


def _write_ass_output(*args, **kwargs):
    return _sw()._write_ass_output(*args, **kwargs)


def evaluate_surface_quality_gate(*args, **kwargs):
    return _sw().evaluate_surface_quality_gate(*args, **kwargs)


def detect_suspect_frames(*args, **kwargs):
    return _sw().detect_suspect_frames(*args, **kwargs)


# ---------------------------------------------------------------------------
# 5. Automated Dense Ribbon Pipeline (`auto-ribbon`: dedup + extract + QA)
# ---------------------------------------------------------------------------

def _detect_cadence_unique_indices(grays_roi: list[Any], diff_thresh: float = 2.5) -> tuple[list[int], list[float]]:
    """Deduplicate static anime holds inside ROI via mean abs pixel diff against last unique frame.

    Returns (unique_positions, step_diffs) where `unique_positions` indexes into `grays_roi`.
    """
    np = _numpy()
    if not grays_roi:
        return [], []
    thresh = max(0.0, float(diff_thresh))
    unique_pos = [0]
    step_diffs: list[float] = [0.0]
    ref = grays_roi[0].astype(np.float32)
    for i in range(1, len(grays_roi)):
        cur = grays_roi[i].astype(np.float32)
        d = float(np.mean(np.abs(cur - ref)))
        step_diffs.append(round(d, 4))
        if d >= thresh:
            unique_pos.append(i)
            ref = cur
    return unique_pos, step_diffs


def _extract_bright_cloth_mask(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    *,
    lum_min: float = 200.0,
    sat_max: float = 16.0,
):
    """Extract bright low-saturation cloth banner mask inside ROI with internal holes filled."""
    cv2 = _cv2()
    np = _numpy()
    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    b, g, r = sub[:, :, 0].astype(np.int16), sub[:, :, 1].astype(np.int16), sub[:, :, 2].astype(np.int16)
    lum = (b + g + r) / 3.0
    sat = np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r)
    raw = ((lum >= float(lum_min)) & (sat <= float(sat_max))).astype(np.uint8)
    # Break thin 1-2px sparkle/cloud bridges before connected component selection
    opened = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    num_lbl, labels, stats, centroids = cv2.connectedComponentsWithStats(opened, connectivity=8)
    if num_lbl <= 1:
        return np.zeros((rh, rw), dtype=np.uint8), {"fill_ratio": 0.0, "border_touch_ratio": 0.0, "component_count": 0}

    roi_area = max(1.0, float(rw * rh))
    rcx, rcy = 0.5 * rw, 0.5 * rh
    diag = math.hypot(rw, rh)
    best_lbl = 0
    best_score = -1.0
    for lbl in range(1, num_lbl):
        area = float(stats[lbl, cv2.CC_STAT_AREA])
        if area < max(40.0, roi_area * 0.01):
            continue
        x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
        y0 = int(stats[lbl, cv2.CC_STAT_TOP])
        w0 = int(stats[lbl, cv2.CC_STAT_WIDTH])
        h0 = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        touches = (
            (1 if x0 <= 1 else 0)
            + (1 if y0 <= 1 else 0)
            + (1 if x0 + w0 >= rw - 1 else 0)
            + (1 if y0 + h0 >= rh - 1 else 0)
        )
        cx, cy = float(centroids[lbl, 0]), float(centroids[lbl, 1])
        dist_norm = math.hypot(cx - rcx, cy - rcy) / max(1.0, diag)
        border_pen = 0.35 if touches >= 3 else (0.75 if touches == 2 else 1.0)
        score = area * max(0.25, 1.0 - 0.65 * dist_norm) * border_pen
        if score > best_score:
            best_score = score
            best_lbl = lbl

    if best_lbl == 0:
        return np.zeros((rh, rw), dtype=np.uint8), {"fill_ratio": 0.0, "border_touch_ratio": 0.0, "component_count": num_lbl - 1}

    comp = (labels == best_lbl).astype(np.uint8)
    # Keep ribbon geometry mask strict (no soft-shadow grow here) so adjacent bright sleeves/skin
    # never pull medial-axis endpoints downward. Soft-shadow fold coverage is applied exclusively
    # in `_expand_cloth_mask_for_paint` when erasing shaded ink strokes.
    # Close small notches caused by ink touching cloth edge, then fill interior ink holes
    closed = cv2.morphologyEx(comp, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros((rh, rw), dtype=np.uint8)
    if cnts:
        largest = max(cnts, key=cv2.contourArea)
        cv2.drawContours(filled, [largest], -1, 1, thickness=cv2.FILLED)

    perim_n = max(1, 2 * (rw + rh))
    border_px = (
        int(filled[0, :].sum())
        + int(filled[-1, :].sum())
        + int(filled[:, 0].sum())
        + int(filled[:, -1].sum())
    )
    fill_ratio = float(filled.sum()) / roi_area
    border_touch_ratio = float(border_px) / float(perim_n)
    return filled, {
        "fill_ratio": round(fill_ratio, 4),
        "border_touch_ratio": round(border_touch_ratio, 4),
        "component_count": int(num_lbl - 1),
    }


def _expand_cloth_mask_for_paint(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    strict_mask,
    *,
    lum_min: float = 200.0,
    sat_max: float = 16.0,
):
    """Hysteresis-grow strict cloth mask into adjacent soft-shaded cloth folds for paint-over only.

    Prevents shaded-fold ink (e.g. a kanji sitting on a light-grey crease near the cloth edge)
    from being missed by paint-over, without altering medial-axis ribbon geometry.
    """
    cv2 = _cv2()
    np = _numpy()
    if strict_mask is None or int(strict_mask.sum()) < 40:
        return strict_mask
    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    b, g, r = sub[:, :, 0].astype(np.int16), sub[:, :, 1].astype(np.int16), sub[:, :, 2].astype(np.int16)
    lum = (b + g + r) / 3.0
    sat = np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r)

    soft_lum = max(155.0, float(lum_min) - 30.0)
    soft_sat = min(32.0, float(sat_max) + 14.0)
    # Restrict hysteresis grow to a local ~35px collar around strict_mask so it covers
    # shaded cloth folds at the edge without bleeding into background/sleeves.
    collar = cv2.dilate(
        strict_mask.astype(np.uint8),
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (71, 71)),
    )
    soft_raw = ((lum >= soft_lum) & (sat <= soft_sat) & (collar > 0)).astype(np.uint8)
    n_soft, lbl_soft, _, _ = cv2.connectedComponentsWithStats(soft_raw, connectivity=8)
    if n_soft <= 1:
        return strict_mask
    seed_labels = np.unique(lbl_soft[strict_mask > 0])
    seed_labels = seed_labels[seed_labels > 0]
    if len(seed_labels) == 0:
        return strict_mask
    grown = np.isin(lbl_soft, seed_labels).astype(np.uint8)
    seed_area = max(1, int(strict_mask.sum()))
    if int(grown.sum()) > int(seed_area * 1.55):
        return strict_mask
    closed = cv2.morphologyEx(grown, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return strict_mask
    filled = np.zeros((rh, rw), dtype=np.uint8)
    largest = max(cnts, key=cv2.contourArea)
    cv2.drawContours(filled, [largest], -1, 1, thickness=cv2.FILLED)
    return np.maximum(strict_mask.astype(np.uint8), filled)


def _extract_ink_band_mask(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    *,
    lum_max: float = 135.0,
    sat_max: float = 35.0,
    min_comp_area: int = 20,
):
    """Extract dark low-saturation ink stroke mask inside ROI (filters tiny isolated specks)."""
    cv2 = _cv2()
    np = _numpy()
    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    b, g, r = sub[:, :, 0].astype(np.int16), sub[:, :, 1].astype(np.int16), sub[:, :, 2].astype(np.int16)
    lum = (b + g + r) / 3.0
    sat = np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r)
    raw = ((lum < float(lum_max)) & (sat < float(sat_max))).astype(np.uint8)
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(raw, connectivity=8)
    clean = np.zeros((rh, rw), dtype=np.uint8)
    for lbl in range(1, num_lbl):
        if int(stats[lbl, cv2.CC_STAT_AREA]) >= int(min_comp_area):
            clean[labels == lbl] = 1
    fill_ratio = float(clean.sum()) / max(1.0, float(rw * rh))
    return clean, {"fill_ratio": round(fill_ratio, 4), "component_count": max(0, int(num_lbl - 1))}


def _extract_source_text_mask(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    *,
    min_comp_area: int = 18,
):
    """Extract curved source-text band mask on ANY background color/pattern via multi-scale top-hat/black-hat."""
    cv2 = _cv2()
    np = _numpy()
    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    lab = cv2.cvtColor(sub, cv2.COLOR_BGR2LAB)
    l_ch = lab[:, :, 0]
    a_ch = lab[:, :, 1]
    b_ch = lab[:, :, 2]

    # Multi-scale black-hat (dark text on bright/colored cloth) + top-hat (bright text on dark/colored cloth)
    bh_resp = np.zeros_like(l_ch, dtype=np.uint8)
    th_resp = np.zeros_like(l_ch, dtype=np.uint8)
    chroma_resp = np.zeros_like(l_ch, dtype=np.uint8)
    for ksz in (11, 21):
        kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksz, ksz))
        bh_resp = np.maximum(bh_resp, cv2.morphologyEx(l_ch, cv2.MORPH_BLACKHAT, kern))
        th_resp = np.maximum(th_resp, cv2.morphologyEx(l_ch, cv2.MORPH_TOPHAT, kern))
        ca = np.maximum(
            cv2.morphologyEx(a_ch, cv2.MORPH_TOPHAT, kern),
            cv2.morphologyEx(a_ch, cv2.MORPH_BLACKHAT, kern),
        )
        cb = np.maximum(
            cv2.morphologyEx(b_ch, cv2.MORPH_TOPHAT, kern),
            cv2.morphologyEx(b_ch, cv2.MORPH_BLACKHAT, kern),
        )
        chroma_resp = np.maximum(chroma_resp, np.maximum(ca, cb))

    bh_score = float(np.percentile(bh_resp, 98.5))
    th_score = float(np.percentile(th_resp, 98.5))
    if bh_score >= th_score:
        resp = np.maximum(bh_resp, (chroma_resp * 0.7).astype(np.uint8))
        polarity = "dark_on_light"
    else:
        resp = np.maximum(th_resp, (chroma_resp * 0.7).astype(np.uint8))
        polarity = "light_on_dark"

    if int(resp.max()) < 16:
        return np.zeros((rh, rw), dtype=np.uint8), {
            "fill_ratio": 0.0,
            "component_count": 0,
            "stroke_polarity": polarity,
        }

    otsu_t, _ = cv2.threshold(resp, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    eff_t = max(18.0, float(otsu_t))
    raw = (resp >= eff_t).astype(np.uint8)

    roi_area = float(max(1, rw * rh))
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(raw, connectivity=8)
    strokes = np.zeros((rh, rw), dtype=np.uint8)
    kept = 0
    for lbl in range(1, num_lbl):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if area < int(min_comp_area) or area > int(0.45 * roi_area):
            continue
        strokes[labels == lbl] = 1
        kept += 1

    if kept == 0:
        return strokes, {"fill_ratio": 0.0, "component_count": 0, "stroke_polarity": polarity}

    # Bridge inter-character gaps into a single coherent curved text ribbon
    k_close = max(9, min(31, int(round(min(rw, rh) * 0.08)) | 1))
    band = cv2.morphologyEx(
        strokes,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_close, k_close)),
    )
    cnts, _ = cv2.findContours(band, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros((rh, rw), dtype=np.uint8)
    if cnts:
        largest = max(cnts, key=cv2.contourArea)
        cv2.drawContours(filled, [largest], -1, 1, thickness=cv2.FILLED)
    fill_ratio = float(filled.sum()) / roi_area
    return filled, {
        "fill_ratio": round(fill_ratio, 4),
        "component_count": kept,
        "stroke_polarity": polarity,
    }


def _load_external_mask_roi(
    mask_path: str | Path,
    img_shape: tuple[int, int],
    roi_xywh: tuple[int, int, int, int],
):
    """Load an external binary/alpha mask PNG (SAM2 / MatAnyone / user roto) cropped to ROI."""
    cv2 = _cv2()
    np = _numpy()
    h, w = img_shape
    rx, ry, rw, rh = roi_xywh
    raw = cv2.imread(str(mask_path), cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise ValueError(f"Failed to read external mask: {mask_path}")
    if raw.ndim == 3:
        gray = raw[:, :, 3] if raw.shape[2] == 4 else cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY)
    else:
        gray = raw
    if gray.shape[:2] != (h, w):
        gray = cv2.resize(gray, (w, h), interpolation=cv2.INTER_NEAREST)
    sub = (gray[ry:ry + rh, rx:rx + rw] >= 128).astype(np.uint8)
    fill_ratio = float(sub.sum()) / max(1.0, float(rw * rh))
    return sub, {
        "fill_ratio": round(fill_ratio, 4),
        "mask_file": str(mask_path),
    }


def _index_external_masks(mask_dir: str | Path, records: list[dict[str, Any]]) -> dict[int, Path]:
    """Resolve external masks from a directory of PNGs or a `roto_manifest.json` keyed by frame_index."""
    p = Path(mask_dir).resolve()
    by_idx: dict[int, Path] = {}
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        entries = data.get("masks") or data.get("frames") or []
        for idx, ent in enumerate(entries):
            mp_str = ent.get("mask_png") or ent.get("file") or ent.get("path")
            if not mp_str:
                continue
            mp = Path(mp_str)
            if not mp.is_absolute():
                mp = (p.parent / mp).resolve()
            f_idx = int(ent.get("frame_index", ent.get("frame_index_0based", idx)))
            by_idx[f_idx] = mp
        return by_idx
    if not p.is_dir():
        raise ValueError(f"External mask_dir does not exist: {p}")
    manifest = p / "roto_manifest.json"
    if manifest.is_file():
        return _index_external_masks(manifest, records)
    files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"})
    for f in files:
        m = re.search(r"(\d+)(?=\.[^.]+$)", f.name)
        if m:
            by_idx[int(m.group(1))] = f.resolve()
    if len(files) == len(records) and not any(int(r["frame_index"]) in by_idx for r in records):
        for r, f in zip(records, files):
            by_idx[int(r["frame_index"])] = f.resolve()
    return by_idx


def _zhang_suen_thin(binary_mask):
    """Pure-NumPy vectorized Zhang-Suen thinning returning 0/1 uint8 8-connected skeleton."""
    np = _numpy()
    skel = np.pad((binary_mask > 0).astype(np.uint8), 1, mode="constant", constant_values=0)
    for _ in range(256):
        changed = False
        for step in (0, 1):
            p2 = skel[:-2, 1:-1]
            p3 = skel[:-2, 2:]
            p4 = skel[1:-1, 2:]
            p5 = skel[2:, 2:]
            p6 = skel[2:, 1:-1]
            p7 = skel[2:, :-2]
            p8 = skel[1:-1, :-2]
            p9 = skel[:-2, :-2]
            p1 = skel[1:-1, 1:-1]
            b = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9
            a = (
                ((p2 == 0) & (p3 == 1)).astype(np.uint8)
                + ((p3 == 0) & (p4 == 1)).astype(np.uint8)
                + ((p4 == 0) & (p5 == 1)).astype(np.uint8)
                + ((p5 == 0) & (p6 == 1)).astype(np.uint8)
                + ((p6 == 0) & (p7 == 1)).astype(np.uint8)
                + ((p7 == 0) & (p8 == 1)).astype(np.uint8)
                + ((p8 == 0) & (p9 == 1)).astype(np.uint8)
                + ((p9 == 0) & (p2 == 1)).astype(np.uint8)
            )
            if step == 0:
                cond = (
                    (p1 == 1) & (b >= 2) & (b <= 6) & (a == 1)
                    & ((p2 * p4 * p6) == 0) & ((p4 * p6 * p8) == 0)
                )
            else:
                cond = (
                    (p1 == 1) & (b >= 2) & (b <= 6) & (a == 1)
                    & ((p2 * p4 * p8) == 0) & ((p2 * p6 * p8) == 0)
                )
            if bool(np.any(cond)):
                p1[cond] = 0
                changed = True
        if not changed:
            break
    return skel[1:-1, 1:-1]


def _skeleton_geodesic_path(
    skel,
    *,
    scale: float = 1.0,
    roi_origin: tuple[float, float] = (0.0, 0.0),
    prev_endpoints: tuple[tuple[float, float], tuple[float, float]] | None = None,
):
    """Find weighted 8-connected geodesic spine on a binary skeleton (2-pass Dijkstra diameter).

    When `prev_endpoints` is provided (screen coords of previous valid frame's start/end),
    chooses among significant skeleton endpoint pairs (`length >= 0.70 * diameter`) to prevent
    jumping onto transient T-junction leaks (e.g. sky sparkles merging into cloth top edge)
    and prevents 180-degree start/end flips across frames.
    """
    import heapq

    cv2 = _cv2()
    np = _numpy()
    num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats((skel > 0).astype(np.uint8), connectivity=8)
    if num_lbl <= 1:
        return None
    # Pick largest skeleton connected component
    best_lbl = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    ys, xs = np.where(labels == best_lbl)
    k = int(ys.size)
    if k < 2:
        return None

    h, w = skel.shape
    idx_grid = np.full((h, w), -1, dtype=np.int32)
    idx_grid[ys, xs] = np.arange(k, dtype=np.int32)
    sqrt2 = math.sqrt(2.0)
    nbrs = (
        (-1, -1, sqrt2), (-1, 0, 1.0), (-1, 1, sqrt2),
        (0, -1, 1.0),                  (0, 1, 1.0),
        (1, -1, sqrt2),  (1, 0, 1.0),  (1, 1, sqrt2),
    )

    def _dijkstra(src: int):
        dist = np.full((k,), np.inf, dtype=float)
        prev = np.full((k,), -1, dtype=np.int32)
        dist[src] = 0.0
        pq: list[tuple[float, int]] = [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u]:
                continue
            uy, ux = int(ys[u]), int(xs[u])
            for dy, dx, wt in nbrs:
                ny, nx = uy + dy, ux + dx
                if 0 <= ny < h and 0 <= nx < w:
                    v = int(idx_grid[ny, nx])
                    if v >= 0:
                        nd = d + wt
                        if nd < dist[v]:
                            dist[v] = nd
                            prev[v] = u
                            heapq.heappush(pq, (nd, v))
        far = int(np.argmax(dist))
        return far, dist, prev

    def _reconstruct(prev_arr, dst: int):
        seq = []
        cur = int(dst)
        while cur != -1:
            seq.append([float(xs[cur]), float(ys[cur])])
            cur = int(prev_arr[cur])
        return np.asarray(seq[::-1], dtype=float)

    def _to_scr(pt_xy: tuple[float, float]) -> tuple[float, float]:
        return (
            (float(pt_xy[0]) + 0.5) / scale - 0.5 + roi_origin[0],
            (float(pt_xy[1]) + 0.5) / scale - 0.5 + roi_origin[1],
        )

    # 2-pass Dijkstra for exact weighted geodesic diameter
    u0, _, _ = _dijkstra(0)
    v0, dist_u0, prev_u0 = _dijkstra(u0)
    diam = float(dist_u0[v0])
    if diam < 1.0:
        return None
    best_path = _reconstruct(prev_u0, v0)

    if prev_endpoints is not None:
        # Collect degree-1 skeleton leaf tips (plus diameter endpoints)
        deg = np.zeros((k,), dtype=np.int32)
        for i in range(k):
            uy, ux = int(ys[i]), int(xs[i])
            cnt = 0
            for dy, dx, _ in nbrs:
                ny, nx = uy + dy, ux + dx
                if 0 <= ny < h and 0 <= nx < w and idx_grid[ny, nx] >= 0:
                    cnt += 1
            deg[i] = cnt
        tips = set(int(i) for i in np.where(deg == 1)[0])
        tips.add(u0)
        tips.add(v0)
        # Bound Dijkstra fan-out if a noisy skeleton has many tiny leaves
        tip_list = sorted(tips, key=lambda idx: float(dist_u0[idx]), reverse=True)
        if len(tip_list) > 12:
            # Keep diameter ends + evenly spread/furthest extreme tips
            selected = {u0, v0}
            for t in tip_list:
                selected.add(t)
                if len(selected) >= 8:
                    break
            for fn in (np.argmin, np.argmax):
                selected.add(int(tip_list[int(fn(xs[tip_list]))]))
                selected.add(int(tip_list[int(fn(ys[tip_list]))]))
            tip_list = sorted(selected)

        if len(tip_list) >= 2:
            ps, pe = prev_endpoints
            min_len = 0.70 * diam
            best_score = float("inf")
            best_pair: tuple[int, int] | None = None
            dcache: dict[int, tuple[Any, Any]] = {u0: (dist_u0, prev_u0)}
            for ti in range(len(tip_list)):
                a = tip_list[ti]
                if a not in dcache:
                    _, da, pa = _dijkstra(a)
                    dcache[a] = (da, pa)
                da, _ = dcache[a]
                sa = _to_scr((float(xs[a]), float(ys[a])))
                for tj in range(ti + 1, len(tip_list)):
                    b = tip_list[tj]
                    length = float(da[b])
                    if length < min_len:
                        continue
                    sb = _to_scr((float(xs[b]), float(ys[b])))
                    # Evaluate both orientations a->b and b->a against previous frame endpoints
                    c_ab = math.hypot(sa[0] - ps[0], sa[1] - ps[1]) + math.hypot(sb[0] - pe[0], sb[1] - pe[1])
                    c_ba = math.hypot(sb[0] - ps[0], sb[1] - ps[1]) + math.hypot(sa[0] - pe[0], sa[1] - pe[1])
                    if c_ab <= c_ba:
                        score = c_ab - 0.15 * length
                        pair = (a, b)
                    else:
                        score = c_ba - 0.15 * length
                        pair = (b, a)
                    if score < best_score:
                        best_score = score
                        best_pair = pair
            if best_pair is not None:
                a, b = best_pair
                _, pa = dcache[a]
                best_path = _reconstruct(pa, b)

    # Orient consistently
    s_scr = _to_scr((best_path[0, 0], best_path[0, 1]))
    e_scr = _to_scr((best_path[-1, 0], best_path[-1, 1]))
    if prev_endpoints is not None:
        ps, pe = prev_endpoints
        keep = math.hypot(s_scr[0] - ps[0], s_scr[1] - ps[1]) + math.hypot(e_scr[0] - pe[0], e_scr[1] - pe[1])
        flip = math.hypot(e_scr[0] - ps[0], e_scr[1] - ps[1]) + math.hypot(s_scr[0] - pe[0], s_scr[1] - pe[1])
        if flip < keep:
            best_path = best_path[::-1].copy()
    else:
        if (s_scr[0] > e_scr[0]) or (abs(s_scr[0] - e_scr[0]) < 1e-6 and s_scr[1] > e_scr[1]):
            best_path = best_path[::-1].copy()
    return best_path


def _apply_sparkle_bridge_guard(m_bin, *, bridge_open_px: int = 5):
    """Sever thin bright sparkle bridges connecting cloth to sky blobs before skeletonization.

    Applies adaptive elliptical morphological opening (`max(bridge_open_px, min(19, ~0.12*max_dist))`),
    then retains only the connected component intersecting the core eroded mask so thin ribbons
    stay intact while detached sky blobs are dropped completely.
    """
    cv2 = _cv2()
    np = _numpy()
    orig_sum = int(m_bin.sum())
    if bridge_open_px <= 0 or orig_sum < 40:
        return m_bin
    dist0 = cv2.distanceTransform(m_bin, cv2.DIST_L2, 5)
    max_d = float(dist0.max())
    if max_d < 4.0:
        return m_bin
    k_adapt = min(19, max(3, int(round(max_d * 0.12)) | 1))
    k_open = max(int(bridge_open_px) | 1, k_adapt)
    if k_open < 3 or k_open >= int(max_d * 1.5):
        return m_bin
    kern_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_open, k_open))
    opened = cv2.morphologyEx(m_bin, cv2.MORPH_OPEN, kern_open)
    n_cc, lbl, stats, _ = cv2.connectedComponentsWithStats(opened, connectivity=8)
    if n_cc <= 1:
        return m_bin

    # Keep CC(s) intersecting the core eroded mask (guarantees main ribbon survives, sky blobs drop)
    k_core = max(3, min(15, int(round(max_d * 0.35)) | 1))
    core = cv2.erode(m_bin, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_core, k_core)))
    if int(core.sum()) >= 16:
        hits = np.unique(lbl[core > 0])
        hits = [int(h) for h in hits if h > 0]
        if hits:
            best_h = max(hits, key=lambda h: int(stats[h, cv2.CC_STAT_AREA]))
            kept = (lbl == best_h).astype(np.uint8)
        else:
            best_h = max(range(1, n_cc), key=lambda h: int(stats[h, cv2.CC_STAT_AREA]))
            kept = (lbl == best_h).astype(np.uint8)
    else:
        best_h = max(range(1, n_cc), key=lambda h: int(stats[h, cv2.CC_STAT_AREA]))
        kept = (lbl == best_h).astype(np.uint8)

    if int(kept.sum()) < max(20, int(0.25 * orig_sum)):
        return m_bin
    return kept


def _extract_ribbon_medial(
    mask_roi,
    roi_xywh: tuple[int, int, int, int],
    *,
    cols: int = 24,
    spatial_smooth: float = 1.2,
    trim_ends: float = 0.06,
    prev_endpoints: tuple[tuple[float, float], tuple[float, float]] | None = None,
    max_skel_dim: int = 240,
    bridge_open_px: int = 5,
) -> tuple[Any, Any, int, tuple[tuple[float, float], tuple[float, float]], float] | None:
    """Extract curved ribbon via intrinsic medial axis (Zhang-Suen skeleton + geodesic spine + normal rays).

    Handles deeply curved U-shaped cloths, vertical arms, and tilted banners where vertical
    column slicing (`x = const`) shoots horizontally off the ribbon ends.
    Returns `(top_pts_scr, bot_pts_scr, valid_cols, (start_scr, end_scr), raw_jitter_rms)` or `None`.
    """
    cv2 = _cv2()
    np = _numpy()
    rx, ry, rw, rh = roi_xywh
    m_bin = (mask_roi > 0).astype(np.uint8)
    total_px = int(m_bin.sum())
    if total_px < 20 or rw < 4 or rh < 4:
        return None

    # Thin-bridge guard: sever 1-8px sparkle bridges into bright sky blobs before skeletonization
    m_bin = _apply_sparkle_bridge_guard(m_bin, bridge_open_px=bridge_open_px)

    # Distance transform on full-res mask (for noise-safe ray fallback & adaptive smoothing guard)
    dist_full = cv2.distanceTransform(m_bin, cv2.DIST_L2, 5)
    max_dist = float(dist_full.max())
    if max_dist < 1.0:
        return None

    # Downsample mask for fast, smooth Zhang-Suen skeletonization (~10-25ms per 1520x1040 ROI)
    scale = min(1.0, float(max_skel_dim) / float(max(rw, rh)))
    cw = max(8, int(round(rw * scale)))
    ch = max(8, int(round(rh * scale)))
    eff_scale = 0.5 * (cw / float(rw) + ch / float(rh))
    small_f = cv2.resize(m_bin.astype(np.float32), (cw, ch), interpolation=cv2.INTER_AREA)
    # Light blur suppresses boundary staircase spurs on thick masks without erasing thin ribbons
    if max_dist * eff_scale >= 3.0:
        small_f = cv2.GaussianBlur(small_f, (0, 0), 1.4)
    small_bin = (small_f >= 0.35 if max_dist * eff_scale < 3.0 else small_f >= 0.5).astype(np.uint8)

    # Bridge disconnected components (e.g. ink-band characters) so skeleton spans the whole ribbon
    ray_mask = m_bin
    num_cc, _, cc_stats, _ = cv2.connectedComponentsWithStats(small_bin, connectivity=8)
    if num_cc > 2:
        tot_s = max(1, int(small_bin.sum()))
        largest_s = int(np.max(cc_stats[1:, cv2.CC_STAT_AREA]))
        if largest_s < 0.75 * tot_s:
            for k_rad in (5, 9, 15, 21):
                kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_rad, k_rad))
                bridged = cv2.morphologyEx(small_bin, cv2.MORPH_CLOSE, kern)
                nc2, _, st2, _ = cv2.connectedComponentsWithStats(bridged, connectivity=8)
                if nc2 >= 2 and int(np.max(st2[1:, cv2.CC_STAT_AREA])) >= 0.75 * max(1, int(bridged.sum())):
                    small_bin = bridged
                    # Also bridge full-res ray mask so rays hit outer band edges rather than inter-glyph gaps
                    rk = max(3, int(round(k_rad / max(1e-3, eff_scale))) | 1)
                    rk = min(rk, 61)
                    ray_mask = cv2.morphologyEx(
                        m_bin, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (rk, rk))
                    )
                    break
                small_bin = bridged

    skel = _zhang_suen_thin(small_bin)
    path_c = _skeleton_geodesic_path(
        skel, scale=eff_scale, roi_origin=(float(rx), float(ry)), prev_endpoints=prev_endpoints
    )
    if path_c is None or path_c.shape[0] < 2:
        return None

    # Map coarse pixel centers back to full ROI coordinates
    path_roi = (path_c + 0.5) / eff_scale - 0.5
    path_roi[:, 0] = np.clip(path_roi[:, 0], 0.0, float(rw - 1))
    path_roi[:, 1] = np.clip(path_roi[:, 1], 0.0, float(rh - 1))

    # Smooth raw centerline path before arc-length resampling (removes pixel stair-stepping)
    n_path = path_roi.shape[0]
    if n_path >= 5:
        sigma_pre = max(1.0, 0.025 * n_path)
        path_sm = _smooth_1d_gaussian(path_roi, sigma_pre)
    else:
        path_sm = path_roi.copy()

    # Prune sharp corner-Y / sleeve-branch kinks (>52 deg bend while thickness drops) and
    # extend straight along the clean interior tangent inside `ray_mask`. Smooth U-curves
    # turn gently (<30 deg per 0.35*r window) and are preserved untouched.
    if path_sm.shape[0] >= 14:
        segs_pre = np.linalg.norm(np.diff(path_sm, axis=0), axis=1)
        mean_seg = max(0.5, float(np.mean(segs_pre)))
        ix_p = np.clip(np.round(path_sm[:, 0]).astype(np.int32), 0, rw - 1)
        iy_p = np.clip(np.round(path_sm[:, 1]).astype(np.int32), 0, rh - 1)
        d_along = dist_full[iy_p, ix_p]
        p60_dist = max(4.0, float(np.percentile(d_along, 60)))
        win = max(3, min(path_sm.shape[0] // 5, int(round(0.35 * p60_dist / mean_seg))))
        if path_sm.shape[0] >= 3 * win + 2:
            mid_lo = path_sm.shape[0] // 4
            mid_hi = max(mid_lo + 1, (3 * path_sm.shape[0]) // 4)
            anchor = mid_lo + int(np.argmax(d_along[mid_lo:mid_hi]))

            def _turn_deg(v_in, v_out) -> float:
                n1 = float(np.linalg.norm(v_in))
                n2 = float(np.linalg.norm(v_out))
                if n1 < 1e-6 or n2 < 1e-6:
                    return 0.0
                cos_a = max(-1.0, min(1.0, float(np.dot(v_in, v_out)) / (n1 * n2)))
                return math.degrees(math.acos(cos_a))

            def _extend_along_tangent(origin_xy, unit_dir_xy, max_ext: float):
                ext_pts = []
                step_px = max(2.0, mean_seg)
                dist_traveled = 0.0
                cur = np.asarray(origin_xy, dtype=float)
                while dist_traveled + step_px <= max_ext:
                    nxt = cur + unit_dir_xy * step_px
                    px, py = int(round(float(nxt[0]))), int(round(float(nxt[1])))
                    if px < 0 or px >= rw or py < 0 or py >= rh or ray_mask[py, px] == 0:
                        break
                    ext_pts.append(nxt)
                    cur = nxt
                    dist_traveled += step_px
                return ext_pts

            left_cut = 0
            for i in range(max(win, anchor - win), win - 1, -1):
                v_in = path_sm[i] - path_sm[min(path_sm.shape[0] - 1, i + win)]
                v_out = path_sm[i - win] - path_sm[i]
                if _turn_deg(v_in, v_out) > 52.0 and float(np.min(d_along[i - win:i + 1])) < 0.90 * p60_dist:
                    left_cut = i
                    break

            right_cut = path_sm.shape[0] - 1
            for i in range(min(path_sm.shape[0] - 1 - win, anchor + win), path_sm.shape[0] - win):
                v_in = path_sm[i] - path_sm[max(0, i - win)]
                v_out = path_sm[i + win] - path_sm[i]
                if _turn_deg(v_in, v_out) > 52.0 and float(np.min(d_along[i:i + win + 1])) < 0.90 * p60_dist:
                    right_cut = i
                    break

            if left_cut < right_cut - 2 and (left_cut > 0 or right_cut < path_sm.shape[0] - 1):
                core = path_sm[left_cut:right_cut + 1]
                pieces = [core]
                max_ext_len = max(p60_dist * 2.2, 20.0)
                if left_cut > 0:
                    ti = min(core.shape[0] - 1, win)
                    td = core[0] - core[ti]
                    tn = float(np.linalg.norm(td))
                    if tn > 1e-6:
                        l_ext = _extend_along_tangent(core[0], td / tn, max_ext_len)
                        if l_ext:
                            pieces.insert(0, np.asarray(l_ext[::-1], dtype=float))
                if right_cut < path_sm.shape[0] - 1:
                    ti = max(0, core.shape[0] - 1 - win)
                    td = core[-1] - core[ti]
                    tn = float(np.linalg.norm(td))
                    if tn > 1e-6:
                        r_ext = _extend_along_tangent(core[-1], td / tn, max_ext_len)
                        if r_ext:
                            pieces.append(np.asarray(r_ext, dtype=float))
                path_sm = np.vstack(pieces)

    # Exact cumulative arc-length along smoothed spine
    seg = np.linalg.norm(np.diff(path_sm, axis=0), axis=1)
    s_cum = np.concatenate([[0.0], np.cumsum(seg)])
    total_len = float(s_cum[-1])
    if total_len < max(4.0, float(cols) * 0.5):
        return None

    # Trim ends to stay inside usable banner body (avoids corner-Y forks & pinched hand tips)
    trim = max(0.0, min(0.35, float(trim_ends)))
    s_lo = trim * total_len
    s_hi = (1.0 - trim) * total_len
    if s_hi - s_lo < max(4.0, float(cols) * 0.5):
        s_lo, s_hi = 0.0, total_len

    n_cols = int(cols)
    s_sample = np.linspace(s_lo, s_hi, n_cols)
    ctr_roi = np.stack([
        np.interp(s_sample, s_cum, path_sm[:, 0]),
        np.interp(s_sample, s_cum, path_sm[:, 1]),
    ], axis=1)

    # Record raw unsmoothed centerline jitter RMS (in px) before optional spatial_smooth
    raw_s_sample = np.linspace(s_lo, s_hi, n_cols)
    raw_seg = np.linalg.norm(np.diff(path_roi, axis=0), axis=1)
    raw_scum = np.concatenate([[0.0], np.cumsum(raw_seg)])
    if float(raw_scum[-1]) > 1e-4:
        r_lo = trim * float(raw_scum[-1])
        r_hi = (1.0 - trim) * float(raw_scum[-1])
        rs = np.linspace(r_lo, r_hi, n_cols) if r_hi > r_lo else raw_s_sample
        ctr_unsm = np.stack([
            np.interp(rs, raw_scum, path_roi[:, 0]),
            np.interp(rs, raw_scum, path_roi[:, 1]),
        ], axis=1)
        raw_jitter_rms = _centerline_jitter_rms(ctr_unsm)
    else:
        raw_jitter_rms = 0.0

    # Record endpoints BEFORE ray recentering for stable next-frame tracking
    endpoints_scr = (
        (float(ctr_roi[0, 0] + rx), float(ctr_roi[0, 1] + ry)),
        (float(ctr_roi[-1, 0] + rx), float(ctr_roi[-1, 1] + ry)),
    )

    # Compute smooth unit tangents and "up" normals (screen coords y-down: (ty, -tx) points up for L->R)
    tang = np.zeros_like(ctr_roi)
    tang[0] = ctr_roi[1] - ctr_roi[0]
    tang[-1] = ctr_roi[-1] - ctr_roi[-2]
    if n_cols > 2:
        tang[1:-1] = ctr_roi[2:] - ctr_roi[:-2]
    tang = tang / np.maximum(1e-9, np.linalg.norm(tang, axis=1, keepdims=True))
    n_up = np.stack([tang[:, 1], -tang[:, 0]], axis=1)
    n_up = _smooth_1d_gaussian(n_up, max(0.0, float(spatial_smooth) * 0.8))
    n_up = n_up / np.maximum(1e-9, np.linalg.norm(n_up, axis=1, keepdims=True))
    if float(np.median(n_up[:, 1])) > 0.0:
        n_up = -n_up

    # Cast perpendicular rays along +n_up and -n_up inside full-res ray_mask
    max_ray = int(math.ceil(math.hypot(rw, rh)))
    d_top = np.zeros((n_cols,), dtype=float)
    d_bot = np.zeros((n_cols,), dtype=float)
    valid_cols = 0

    def _cast_ray(ox: float, oy: float, dx: float, dy: float) -> float:
        # Step 1px until leaving mask; stop at first outside pixel
        prev_in = 0.0
        for step in range(1, max_ray + 1):
            px = int(round(ox + dx * step))
            py = int(round(oy + dy * step))
            if px < 0 or px >= rw or py < 0 or py >= rh or ray_mask[py, px] == 0:
                return prev_in
            prev_in = float(step)
        return prev_in

    for i in range(n_cols):
        cx, cy = float(ctr_roi[i, 0]), float(ctr_roi[i, 1])
        ix = max(0, min(rw - 1, int(round(cx))))
        iy = max(0, min(rh - 1, int(round(cy))))
        dt = _cast_ray(cx, cy, float(n_up[i, 0]), float(n_up[i, 1]))
        db = _cast_ray(cx, cy, -float(n_up[i, 0]), -float(n_up[i, 1]))
        d_local = max(1.5, float(dist_full[iy, ix]))
        if dt < 1.0 or db < 1.0:
            # Fallback to local distance transform if centerline nudged near mask edge
            if dt < 1.0:
                dt = d_local
            if db < 1.0:
                db = d_local
        else:
            valid_cols += 1
        d_top[i] = max(1.0, dt)
        d_bot[i] = max(1.0, db)

    # Guard against one-sided mask leaks (e.g. bright sky sparkle merging into top cloth edge)
    # On clean ribbons, d_top ~= d_bot so min(d_top, d_bot) matches the true half-thickness.
    med_clean = max(1.5, float(np.median(np.minimum(d_top, d_bot))))
    d_top_c = np.minimum(d_top, np.maximum(med_clean * 1.40, d_bot * 1.40))
    d_bot_c = np.minimum(d_bot, np.maximum(med_clean * 1.40, d_top * 1.40))

    top_roi = ctr_roi + d_top_c[:, None] * n_up
    bot_roi = ctr_roi - d_bot_c[:, None] * n_up

    if float(spatial_smooth) > 0.0:
        top_roi = _smooth_1d_gaussian(top_roi, float(spatial_smooth))
        bot_roi = _smooth_1d_gaussian(bot_roi, float(spatial_smooth))

    top_pts = top_roi + np.array([float(rx), float(ry)], dtype=float)
    bot_pts = bot_roi + np.array([float(rx), float(ry)], dtype=float)
    return top_pts, bot_pts, max(valid_cols, 1), endpoints_scr, raw_jitter_rms


def _sample_dense_ribbon_from_mask(
    mask_roi,
    roi_xywh: tuple[int, int, int, int],
    *,
    cols: int = 24,
    q_low: float = 2.0,
    q_high: float = 98.0,
    spatial_smooth: float = 1.2,
) -> tuple[Any, Any, int] | None:
    """Sample dense `cols`-column top/bottom curves across a binary ROI mask."""
    np = _numpy()
    rx, ry, _, _ = roi_xywh
    ys_all, xs_all = np.where(mask_roi > 0)
    if xs_all.size < 20:
        return None
    x_min = int(np.percentile(xs_all, 0.5))
    x_max = int(np.percentile(xs_all, 99.5))
    if x_max - x_min < max(4, cols):
        return None

    col_xs = np.linspace(float(x_min), float(x_max), int(cols))
    half_win = max(2.0, float(x_max - x_min) / max(1.0, float(cols) * 1.8))
    y_top = np.full((int(cols),), np.nan, dtype=float)
    y_bot = np.full((int(cols),), np.nan, dtype=float)

    valid_count = 0
    for i, xc in enumerate(col_xs):
        sel = ys_all[(xs_all >= xc - half_win) & (xs_all <= xc + half_win)]
        if sel.size >= 3:
            y_top[i] = float(np.percentile(sel, q_low))
            y_bot[i] = float(np.percentile(sel, q_high))
            if y_bot[i] - y_top[i] >= 1.0:
                valid_count += 1
            else:
                y_top[i] = np.nan
                y_bot[i] = np.nan

    if valid_count < max(3, int(cols) // 4):
        return None

    valid_idx = np.where(np.isfinite(y_top) & np.isfinite(y_bot))[0]
    all_idx = np.arange(int(cols))
    y_top = np.interp(all_idx, valid_idx, y_top[valid_idx])
    y_bot = np.interp(all_idx, valid_idx, y_bot[valid_idx])

    if float(spatial_smooth) > 0.0:
        y_top = _smooth_1d_gaussian(y_top, float(spatial_smooth))
        y_bot = _smooth_1d_gaussian(y_bot, float(spatial_smooth))

    # Guarantee strictly ordered top < bottom
    mid = 0.5 * (y_top + y_bot)
    half_h = np.maximum(1.5, 0.5 * (y_bot - y_top))
    y_top = mid - half_h
    y_bot = mid + half_h

    top_pts = np.stack([col_xs + float(rx), y_top + float(ry)], axis=1)
    bot_pts = np.stack([col_xs + float(rx), y_bot + float(ry)], axis=1)
    return top_pts, bot_pts, valid_count


def _centerline_jitter_rms(centerline) -> float:
    """RMS second-difference (px) measuring high-frequency kinkiness along a polyline."""
    np = _numpy()
    c = np.asarray(centerline, dtype=float)
    if c.shape[0] < 3:
        return 0.0
    d2 = c[2:] - 2.0 * c[1:-1] + c[:-2]
    mags = np.linalg.norm(d2, axis=1)
    return float(np.sqrt(np.mean(mags * mags)))


def _make_crease_preserving_paint_over(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    cloth_mask_roi,
    *,
    t0: int,
    t1: int,
    actor: str,
    style: str = "TS_Patch",
    layer: int = 1,
    ink_lum_max: float = 145.0,
    ink_sat_max: float = 35.0,
    dilate_px: int = 4,
    blur: float = 1.8,
) -> tuple[list[str], int, list[Any]]:
    """Detect dark ink strictly inside eroded cloth mask and emit ring-median paint-over ASS lines.

    Preserves neutral grey cloth crease shadows and surrounding hands/hair untouched.
    """
    cv2 = _cv2()
    np = _numpy()
    rx, ry, rw, rh = roi_xywh
    H, W = img_bgr.shape[:2]
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    b, g, r = sub[:, :, 0].astype(np.int16), sub[:, :, 1].astype(np.int16), sub[:, :, 2].astype(np.int16)
    lum = (b + g + r) / 3.0
    sat = np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r)

    # Erode cloth mask slightly so outer cloth outline/hands/sleeves are never painted over
    if cloth_mask_roi is not None and int(cloth_mask_roi.sum()) > 50:
        inner = cv2.erode(cloth_mask_roi.astype(np.uint8), np.ones((5, 5), np.uint8))
        cloth_bg = (lum >= 185) & (sat <= 14) & (cloth_mask_roi > 0)
    else:
        inner = np.ones((rh, rw), dtype=np.uint8)
        cloth_bg = (lum >= 185) & (sat <= 14)

    # Catch both neutral dark ink (lum < ink_lum_max, sat < ink_sat_max) and dark colored ink
    # (e.g. maroon/navy strokes on bright paper: lum < 105, sat < 120) without touching grey creases.
    ink_raw = (
        (
            ((lum < float(ink_lum_max)) & (sat < float(ink_sat_max)))
            | ((lum < min(105.0, float(ink_lum_max))) & (sat < max(120.0, float(ink_sat_max))))
        )
        & (inner > 0)
    ).astype(np.uint8)
    # Remove tiny isolated specks
    k_dil = max(3, int(dilate_px) * 2 + 1)
    ink_dil = cv2.dilate(ink_raw, np.ones((k_dil, k_dil), np.uint8))
    # Preserve grey crease shadows away from ink core
    ink_core = cv2.dilate(ink_raw, np.ones((5, 5), np.uint8)).astype(bool)
    crease_shadow = (lum >= 185) & (lum <= 243) & (sat <= 12) & (~ink_core)
    ink_dil[crease_shadow] = 0

    cnts, _ = cv2.findContours(ink_dil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    buckets: dict[tuple[int, int, int], list[str]] = {}
    polys_screen: list[Any] = []
    poly_count = 0

    for c in cnts:
        if cv2.contourArea(c) < 35.0:
            continue
        approx = cv2.approxPolyDP(c, 2.0, True).reshape(-1, 2)
        if len(approx) < 3:
            continue
        x, y, w, h = cv2.boundingRect(approx)
        pad = 14
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(rw, x + w + pad), min(rh, y + h + pad)
        sub_m = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
        cv2.fillPoly(sub_m, [approx - np.array([x0, y0])], 1)
        ring = cv2.dilate(sub_m, np.ones((11, 11), np.uint8)) - cv2.dilate(sub_m, np.ones((3, 3), np.uint8))
        valid = (ring == 1) & cloth_bg[y0:y1, x0:x1]
        if int(valid.sum()) >= 16:
            med = np.median(sub[y0:y1, x0:x1][valid], axis=0)
        else:
            valid_global = cloth_bg
            med = np.median(sub[valid_global], axis=0) if int(valid_global.sum()) >= 20 else np.array([252.0, 251.0, 253.0])

        key = (
            min(255, int(round(float(med[0]) / 12.0) * 12)),
            min(255, int(round(float(med[1]) / 12.0) * 12)),
            min(255, int(round(float(med[2]) / 12.0) * 12)),
        )
        if sum(key) / 3.0 >= 242.0:
            key = (252, 251, 253)

        pts_scr = approx.astype(np.int32) + np.array([rx, ry], dtype=np.int32)
        pts_scr[:, 0] = np.clip(pts_scr[:, 0], 0, W)
        pts_scr[:, 1] = np.clip(pts_scr[:, 1], 0, H)
        polys_screen.append(pts_scr)
        draw_parts = [f"m {int(pts_scr[0, 0])} {int(pts_scr[0, 1])} l"]
        for px, py in pts_scr[1:]:
            draw_parts.append(f"{int(px)} {int(py)}")
        buckets.setdefault(key, []).append(" ".join(draw_parts))
        poly_count += 1

    lines: list[str] = []
    for (bb, gg, rr), parts in buckets.items():
        # ASS BGR format: &HBBGGRR&
        c_tag = f"&H{bb:02X}{gg:02X}{rr:02X}&"
        lines.append(
            f"Dialogue: {int(layer)},{_format_ass_time(t0)},{_format_ass_time(t1)},"
            f"{style},{actor},0,0,0,,"
            f"{{\\an7\\pos(0,0)\\1c{c_tag}\\bord0\\shad0\\blur{float(blur):.1f}\\p1}}"
            f"{' '.join(parts)}{{\\p0}}"
        )
    return lines, poly_count, polys_screen


def _render_auto_ribbon_qa_sheet(
    unique_frames: list[dict[str, Any]],
    out_png: Path,
    *,
    tile_w: int = 320,
    max_cols: int = 6,
    distortion_heatmap: bool = False,
) -> dict[str, Any]:
    """Render an all-unique-frames QA contact sheet PNG showing extracted ribbon curves & metrics."""
    cv2 = _cv2()
    np = _numpy()
    if not unique_frames:
        raise ValueError("No unique frames to render QA sheet")

    n = len(unique_frames)
    ncols = min(max(1, int(max_cols)), n)
    nrows = int(math.ceil(n / float(ncols)))

    # Read first frame to determine aspect ratio
    sample_img = cv2.imread(unique_frames[0]["_file"])
    if sample_img is None:
        raise ValueError(f"Failed to read frame for QA sheet: {unique_frames[0]['_file']}")
    sh, sw = sample_img.shape[:2]
    tw = max(160, int(tile_w))
    th = max(90, int(round(tw * sh / max(1.0, float(sw)))))
    hdr_h = 38
    row_h = hdr_h + th
    sx = tw / float(sw)
    sy = th / float(sh)

    # Dedicated black header strip ABOVE each tile so y=0..40px top-border defects are never hidden
    sheet = np.full((nrows * row_h, ncols * tw, 3), 24, dtype=np.uint8)
    for idx, uf in enumerate(unique_frames):
        r, c = divmod(idx, ncols)
        img = cv2.imread(uf["_file"])
        if img is None:
            continue
        tile = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)

        if not uf.get("empty", False):
            # Optional faint magenta overlay for paint-over contours
            if uf.get("_paint_polys"):
                ov = tile.copy()
                scaled_polys = [np.round(p * np.array([sx, sy])).astype(np.int32) for p in uf["_paint_polys"]]
                cv2.fillPoly(ov, scaled_polys, (220, 60, 220))
                tile = cv2.addWeighted(ov, 0.25, tile, 0.75, 0)

            top_pts = np.round(np.asarray(uf["top"], dtype=float) * np.array([sx, sy])).astype(np.int32)
            bot_pts = np.round(np.asarray(uf["bottom"], dtype=float) * np.array([sx, sy])).astype(np.int32)
            ctr_pts = np.round(np.asarray(uf["centerline"], dtype=float) * np.array([sx, sy])).astype(np.int32)
            if distortion_heatmap and len(ctr_pts) >= 2 and uf.get("height"):
                h_vals = np.asarray(uf["height"], dtype=float)
                h_med = max(1e-6, float(np.median(h_vals)))
                for k in range(len(ctr_pts) - 1):
                    dev = abs(0.5 * (h_vals[k] + h_vals[k + 1]) / h_med - 1.0)
                    t_err = max(0.0, min(1.0, dev / 0.25))
                    # Green -> Yellow -> Red BGR
                    if t_err <= 0.5:
                        g_c = 230
                        r_c = int(round(460.0 * t_err))
                    else:
                        r_c = 240
                        g_c = int(round(230.0 * (1.0 - (t_err - 0.5) * 2.0)))
                    seg_col = (30, g_c, r_c)
                    cv2.line(tile, tuple(int(v) for v in top_pts[k]), tuple(int(v) for v in top_pts[k + 1]), seg_col, 2, cv2.LINE_AA)
                    cv2.line(tile, tuple(int(v) for v in bot_pts[k]), tuple(int(v) for v in bot_pts[k + 1]), seg_col, 2, cv2.LINE_AA)
                    cv2.line(tile, tuple(int(v) for v in ctr_pts[k]), tuple(int(v) for v in ctr_pts[k + 1]), seg_col, 1, cv2.LINE_AA)
                # Canonical UV tick marks at u = 0, 0.25, 0.5, 0.75, 1.0
                for u_tick in (0.0, 0.25, 0.5, 0.75, 1.0):
                    ki = min(len(ctr_pts) - 1, max(0, int(round(u_tick * (len(ctr_pts) - 1)))))
                    cv2.line(tile, tuple(int(v) for v in top_pts[ki]), tuple(int(v) for v in bot_pts[ki]), (255, 255, 255), 1, cv2.LINE_AA)
            else:
                cv2.polylines(tile, [top_pts], False, (0, 230, 80), 2, cv2.LINE_AA)
                cv2.polylines(tile, [bot_pts], False, (255, 200, 0), 2, cv2.LINE_AA)
                cv2.polylines(tile, [ctr_pts], False, (0, 240, 255), 1, cv2.LINE_AA)
                for k in range(0, len(ctr_pts), max(1, len(ctr_pts) // 6)):
                    cv2.circle(tile, tuple(int(v) for v in ctr_pts[k]), 2, (0, 240, 255), -1)

        header = np.full((hdr_h, tw, 3), (12, 12, 16), dtype=np.uint8)
        label = f"f{uf['frame_index']} [{uf['time_ms']}ms +{uf['hold_frames']}f]"
        if uf.get("empty", False):
            sub_label = "EMPTY"
            color_sub = (0, 80, 255)
        elif uf.get("outlier_fallback"):
            sub_label = f"{uf['outlier_fallback']} h={uf['height_median']:.0f} r={uf['height_ratio_reg']:.2f}"
            color_sub = (0, 200, 255)
        else:
            sub_label = f"{uf['mask_mode_used']} h={uf['height_median']:.0f} r={uf['height_ratio_reg']:.2f}"
            color_sub = (120, 255, 160)
        cv2.putText(header, label, (6, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(header, sub_label, (6, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.38, color_sub, 1, cv2.LINE_AA)

        y0 = r * row_h
        sheet[y0:y0 + hdr_h, c * tw:(c + 1) * tw] = header
        sheet[y0 + hdr_h:y0 + row_h, c * tw:(c + 1) * tw] = tile

    out_png.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_png), sheet)
    return {
        "path": str(out_png),
        "tiles": n,
        "grid": [nrows, ncols],
        "header_height_px": hdr_h,
        "distortion_heatmap": bool(distortion_heatmap),
        "size_px": [ncols * tw, nrows * row_h],
    }


def run_auto_ribbon(
    *,
    frames_dir: str | Path,
    frames_json: str | Path | None = None,
    frame_range: tuple[int, int] | None = None,
    roi: str | Sequence[float] | None = None,
    mask_mode: str = "auto",
    mask_dir: str | Path | None = None,
    extract_mode: str = "medial",
    trim_ends: float = 0.06,
    bridge_open_px: int = 5,
    timing_mode: str = "midpoint",
    cols: int = 24,
    control_points_count: int = 5,
    export_spline_json: str | Path | None = None,
    select_keyframes: bool = False,
    min_keyframes: int = 5,
    max_keyframes: int = 8,
    keyframe_error_tol: float = 4.0,
    diff_thresh: float = 2.5,
    height_mode: str = "regularized",
    height_smooth: float = 0.22,
    max_height_ratio: float = 1.20,
    spatial_smooth: float = 1.2,
    temporal_smooth: int = 1,
    max_temporal_disp_px: float = 14.0,
    cloth_lum_min: float = 205.0,
    cloth_sat_max: float = 12.0,
    ink_lum_max: float = 135.0,
    ink_sat_max: float = 35.0,
    paint_over: bool = False,
    paint_dilate: int = 4,
    paint_blur: float = 1.8,
    paint_layer: int = 1,
    paint_style: str = "TS_Patch",
    slug: str = "ribbon",
    paint_over_ass: str | Path | None = None,
    qa_sheet: str | Path | None = None,
    distortion_heatmap: bool = False,
    out_json: str | Path | None = None,
    template_ass: str | Path | None = None,
    fold_title: str | None = None,
    expanded: bool = False,
    fps: float = 24000.0 / 1001.0,
    force: bool = False,
) -> dict[str, Any]:
    """Run deterministic auto-ribbon extraction: cadence dedup + dense ribbon + metrics + optional paint-over/QA."""
    cv2 = _cv2()
    np = _numpy()
    if mask_mode not in ("auto", "bright-cloth", "ink-band", "source-text", "external"):
        raise ValueError(
            f"Unsupported mask_mode {mask_mode!r} (choose auto, bright-cloth, ink-band, source-text, external)"
        )
    if mask_mode == "external" and not mask_dir:
        raise ValueError("mask_mode='external' requires --mask-dir (directory of PNGs or roto_manifest.json)")
    if extract_mode not in ("medial", "columns"):
        raise ValueError(f"Unsupported extract_mode {extract_mode!r} (choose medial, columns)")
    if timing_mode not in ("midpoint", "raw"):
        raise ValueError(f"Unsupported timing_mode {timing_mode!r} (choose midpoint, raw)")
    trim_f = max(0.0, min(0.35, float(trim_ends)))
    n_cols = int(cols)
    if n_cols < 4:
        raise ValueError(f"cols must be >= 4, got {cols}")

    source_manifest = frames_json if frames_json is not None else frames_dir
    all_records = _load_frame_records(source_manifest, fps=fps)
    # If frames_json lived elsewhere and gave relative paths not found next to it, fallback to frames_dir
    if frames_json is not None:
        base_dir = Path(frames_dir).resolve()
        fixed_recs = []
        for r in all_records:
            fp = Path(r["file"])
            if not fp.is_file() and base_dir.is_dir():
                alt = base_dir / fp.name
                if alt.is_file():
                    r = dict(r)
                    r["file"] = str(alt.resolve())
            fixed_recs.append(r)
        all_records = fixed_recs

    # Build lookup of preceding frame PTS from unfiltered manifest for exact midpoint boundaries
    pts_by_idx = {int(r["frame_index"]): int(r["time_ms"]) for r in all_records}
    records = all_records
    range_out: list[int] | None = None
    if frame_range is not None:
        r_start, r_end = int(frame_range[0]), int(frame_range[1])
        if r_end < r_start:
            raise ValueError(f"Invalid --range {r_start} {r_end}: END must be >= START")
        records = [r for r in all_records if r_start <= int(r["frame_index"]) <= r_end]
        if not records:
            raise ValueError(f"No frames matched inclusive range [{r_start}..{r_end}]")
        range_out = [r_start, r_end]

    # Probe image dimensions from first frame
    first_img = cv2.imread(records[0]["file"])
    if first_img is None:
        raise ValueError(f"Failed to read frame image: {records[0]['file']}")
    img_h, img_w = first_img.shape[:2]

    if roi is not None:
        rx_f, ry_f, rw_f, rh_f = _parse_roi(roi)
        rx = max(0, min(img_w - 2, int(round(rx_f))))
        ry = max(0, min(img_h - 2, int(round(ry_f))))
        rw = max(2, min(img_w - rx, int(round(rw_f))))
        rh = max(2, min(img_h - ry, int(round(rh_f))))
    else:
        rx, ry, rw, rh = 0, 0, img_w, img_h
    roi_xywh = (rx, ry, rw, rh)

    # Phase 1: fast cadence deduplication across ROI
    grays_roi: list[Any] = []
    for rec in records:
        g = cv2.imread(rec["file"], cv2.IMREAD_GRAYSCALE)
        if g is None:
            raise ValueError(f"Failed to read frame image: {rec['file']}")
        if g.shape[:2] != (img_h, img_w):
            raise ValueError(f"Mixed frame dimensions: expected {(img_w, img_h)}, got {(g.shape[1], g.shape[0])} at {rec['file']}")
        grays_roi.append(g[ry:ry + rh, rx:rx + rw])

    unique_pos, step_diffs = _detect_cadence_unique_indices(grays_roi, diff_thresh=diff_thresh)
    default_step = max(1, int(round(1000.0 / max(1e-6, float(fps)))))
    last_fi = int(records[-1]["frame_index"])
    if timing_mode == "midpoint":
        if (last_fi + 1) in pts_by_idx:
            seq_end_ms = _midpoint_boundary_ms(records[-1]["time_ms"], pts_by_idx[last_fi + 1])
        else:
            seq_end_ms = int(round((float(records[-1]["time_ms"]) + default_step) / 10.0) * 10)
    else:
        seq_end_ms = int(records[-1]["time_ms"]) + default_step

    def _frame_start_ms(pos_i: int) -> int:
        rec_i = records[pos_i]
        cur_pts = int(rec_i["time_ms"])
        if timing_mode != "midpoint":
            return cur_pts
        fi = int(rec_i["frame_index"])
        if fi == 0:
            return 0
        if pos_i > 0:
            prev_pts = int(records[pos_i - 1]["time_ms"])
        elif (fi - 1) in pts_by_idx:
            prev_pts = int(pts_by_idx[fi - 1])
        else:
            prev_pts = cur_pts - default_step
        return _midpoint_boundary_ms(prev_pts, cur_pts)

    # Phase 2: dense ribbon extraction per unique frame
    safe_slug = _sanitize_slug(slug)
    patch_actor = _resolve_actor(None, safe_slug, role="patch")
    unique_frames: list[dict[str, Any]] = []
    paint_ass_lines: list[str] = []
    all_raw_h: list[float] = []
    all_reg_h: list[float] = []
    max_ratio_raw = 1.0
    max_ratio_reg = 1.0
    jitter_raw_list: list[float] = []
    jitter_reg_list: list[float] = []
    empty_indices: list[int] = []
    total_paint_polys = 0
    prev_endpoints: tuple[tuple[float, float], tuple[float, float]] | None = None

    ext_mask_map: dict[int, Path] = _index_external_masks(mask_dir, all_records) if mask_dir else {}

    for u_idx, pos in enumerate(unique_pos):
        rec = records[pos]
        raw_pts_ms = int(rec["time_ms"])
        t0 = _frame_start_ms(pos)
        if u_idx + 1 < len(unique_pos):
            next_pos = unique_pos[u_idx + 1]
            t1 = _frame_start_ms(next_pos)
            hold_frames = next_pos - pos
        else:
            t1 = seq_end_ms
            hold_frames = len(records) - pos
        if t1 <= t0:
            t1 = t0 + (10 if timing_mode == "midpoint" else default_step)

        img = cv2.imread(rec["file"])
        if img is None:
            raise ValueError(f"Failed to read frame image: {rec['file']}")

        mode_used = mask_mode
        mask_roi = None
        diag: dict[str, Any] = {}
        cloth_mask_for_paint = None
        f_idx_cur = int(rec["frame_index"])

        if (mask_mode == "external" or (mask_mode == "auto" and ext_mask_map)) and f_idx_cur in ext_mask_map:
            em, e_diag = _load_external_mask_roi(ext_mask_map[f_idx_cur], (img_h, img_w), roi_xywh)
            if mask_mode == "external" or int(em.sum()) >= 40:
                mask_roi = em
                diag = e_diag
                mode_used = "external"
                cloth_mask_for_paint = em

        if mask_roi is None and mask_mode == "source-text":
            stm, st_diag = _extract_source_text_mask(img, roi_xywh)
            mask_roi = stm
            diag = st_diag
            mode_used = "source-text"

        if mask_roi is None and mask_mode in ("auto", "bright-cloth"):
            cm, c_diag = _extract_bright_cloth_mask(
                img, roi_xywh, lum_min=cloth_lum_min, sat_max=cloth_sat_max
            )
            cloth_mask_for_paint = cm
            sane = (
                0.03 <= c_diag["fill_ratio"] <= 0.80
                and c_diag["border_touch_ratio"] < 0.45
                and int(cm.sum()) >= 80
            )
            if mask_mode == "bright-cloth" or sane:
                mask_roi = cm
                diag = c_diag
                mode_used = "bright-cloth"

        if mask_roi is None:
            im, i_diag = _extract_ink_band_mask(
                img, roi_xywh, lum_max=ink_lum_max, sat_max=ink_sat_max
            )
            mask_roi = im
            diag = i_diag
            mode_used = "ink-band"

        q_lo, q_hi = (2.0, 98.0) if mode_used in ("bright-cloth", "external") else (1.0, 99.0)
        med_jitter_raw: float | None = None
        new_endpoints = prev_endpoints

        def _try_sample_mask(cand_mask, ql: float, qh: float):
            if extract_mode == "medial":
                m_res = _extract_ribbon_medial(
                    cand_mask, roi_xywh, cols=n_cols, spatial_smooth=spatial_smooth,
                    trim_ends=trim_f, prev_endpoints=prev_endpoints, bridge_open_px=bridge_open_px,
                )
                if m_res is not None:
                    return (m_res[0], m_res[1], m_res[2]), m_res[3], m_res[4]
                return None, prev_endpoints, None
            s_res = _sample_dense_ribbon_from_mask(
                cand_mask, roi_xywh, cols=n_cols, q_low=ql, q_high=qh, spatial_smooth=spatial_smooth
            )
            return s_res, prev_endpoints, None

        sampled, new_endpoints, med_jitter_raw = _try_sample_mask(mask_roi, q_lo, q_hi)

        # Fallback cascade in auto mode: bright-cloth -> ink-band -> source-text
        if sampled is None and mask_mode == "auto" and mode_used in ("bright-cloth", "external"):
            im, i_diag = _extract_ink_band_mask(
                img, roi_xywh, lum_max=ink_lum_max, sat_max=ink_sat_max
            )
            s_try, ep_try, mj_try = _try_sample_mask(im, 1.0, 99.0)
            if s_try is not None:
                sampled, new_endpoints, med_jitter_raw = s_try, ep_try, mj_try
                mask_roi, diag, mode_used = im, i_diag, "ink-band"

        if sampled is None and mask_mode == "auto" and mode_used != "source-text":
            stm, st_diag = _extract_source_text_mask(img, roi_xywh)
            s_try, ep_try, mj_try = _try_sample_mask(stm, 1.0, 99.0)
            if s_try is not None:
                sampled, new_endpoints, med_jitter_raw = s_try, ep_try, mj_try
                mask_roi, diag, mode_used = stm, st_diag, "source-text"

        if sampled is None:
            empty_indices.append(int(rec["frame_index"]))
            unique_frames.append({
                "frame_index": int(rec["frame_index"]),
                "pts_ms": raw_pts_ms,
                "time_ms": t0,
                "end_ms": t1,
                "hold_frames": int(hold_frames),
                "empty": True,
                "mask_mode_used": mode_used,
                "diagnostics": diag,
                "_file": rec["file"],
            })
            continue

        prev_endpoints = new_endpoints
        top_raw, bot_raw, valid_cols = sampled
        ctr_raw = 0.5 * (top_raw + bot_raw)
        h_raw = np.linalg.norm(bot_raw - top_raw, axis=1)
        h_reg = _regularize_ribbon_heights(
            h_raw,
            mode=height_mode,
            smooth_frac=height_smooth,
            max_height_ratio=max_height_ratio,
        )

        # Compute unsmoothed jitter for comparison (when spatial_smooth > 0)
        if extract_mode == "medial":
            if med_jitter_raw is not None:
                jitter_raw_list.append(med_jitter_raw)
        elif float(spatial_smooth) > 0.0:
            unsampled = _sample_dense_ribbon_from_mask(
                mask_roi, roi_xywh, cols=n_cols, q_low=q_lo, q_high=q_hi, spatial_smooth=0.0
            )
            if unsampled is not None:
                jitter_raw_list.append(_centerline_jitter_rms(0.5 * (unsampled[0] + unsampled[1])))
        jitter_reg_list.append(_centerline_jitter_rms(ctr_raw))

        # Reconstruct regularized top/bottom along perpendicular unit normals so ribbons are kink-free
        rtable = _build_ribbon_table(
            {"centerline": ctr_raw, "height": h_reg},
            height_mode="raw",  # already regularized
            normal_mode="perpendicular",
            dense_samples=max(128, n_cols * 8),
        )
        s_even = np.linspace(0.0, rtable["length"], n_cols)
        ctr_even = np.stack([
            np.interp(s_even, rtable["s_grid"], rtable["center"][:, 0]),
            np.interp(s_even, rtable["s_grid"], rtable["center"][:, 1]),
        ], axis=1)
        nrm_even = np.stack([
            np.interp(s_even, rtable["s_grid"], rtable["normal"][:, 0]),
            np.interp(s_even, rtable["s_grid"], rtable["normal"][:, 1]),
        ], axis=1)
        nrm_even = nrm_even / np.maximum(1e-9, np.linalg.norm(nrm_even, axis=1, keepdims=True))
        h_even = np.interp(s_even, rtable["s_grid"], rtable["height"])
        top_reg = ctr_even - 0.5 * h_even[:, None] * nrm_even
        bot_reg = ctr_even + 0.5 * h_even[:, None] * nrm_even

        r_raw = float(np.max(h_raw) / max(1e-6, float(np.min(h_raw))))
        r_reg = float(np.max(h_even) / max(1e-6, float(np.min(h_even))))
        max_ratio_raw = max(max_ratio_raw, r_raw)
        max_ratio_reg = max(max_ratio_reg, r_reg)
        all_raw_h.extend(float(v) for v in h_raw)
        all_reg_h.extend(float(v) for v in h_even)

        paint_polys_scr: list[Any] = []
        paint_poly_count = 0
        if paint_over:
            paint_mask = None
            if mode_used == "bright-cloth" and cloth_mask_for_paint is not None:
                paint_mask = _expand_cloth_mask_for_paint(
                    img, roi_xywh, cloth_mask_for_paint,
                    lum_min=cloth_lum_min, sat_max=cloth_sat_max,
                )
            elif mode_used == "external":
                paint_mask = cloth_mask_for_paint
            p_lines, paint_poly_count, paint_polys_scr = _make_crease_preserving_paint_over(
                img, roi_xywh, paint_mask,
                t0=t0, t1=t1, actor=patch_actor, style=paint_style, layer=paint_layer,
                ink_lum_max=max(ink_lum_max, 145.0), ink_sat_max=ink_sat_max,
                dilate_px=paint_dilate, blur=paint_blur,
            )
            paint_ass_lines.extend(p_lines)
            total_paint_polys += paint_poly_count

        unique_frames.append({
            "frame_index": int(rec["frame_index"]),
            "pts_ms": raw_pts_ms,
            "time_ms": t0,
            "end_ms": t1,
            "hold_frames": int(hold_frames),
            "empty": False,
            "mask_mode_used": mode_used,
            "valid_cols": int(valid_cols),
            "arc_length_px": round(float(rtable["length"]), 2),
            "height_median": round(float(np.median(h_even)), 2),
            "height_ratio_raw": round(r_raw, 4),
            "height_ratio_reg": round(r_reg, 4),
            "top": [[round(float(x), 2), round(float(y), 2)] for x, y in top_reg],
            "bottom": [[round(float(x), 2), round(float(y), 2)] for x, y in bot_reg],
            "centerline": [[round(float(x), 2), round(float(y), 2)] for x, y in ctr_even],
            "height": [round(float(v), 2) for v in h_even],
            "paint_poly_count": int(paint_poly_count),
            "diagnostics": diag,
            "_file": rec["file"],
            "_mask_roi": mask_roi,
            "_paint_polys": paint_polys_scr,
        })

    # Temporal continuity outlier guard across unique frames:
    # Detect anomalous arc-length (>1.28x neighbor median) OR genuine non-monotonic top-y/centroid
    # spikes (>100px past BOTH adjacent frames — immune to smooth fast cloth wave troughs/peaks).
    # Automatically retry with stronger opening; fall back to `columns` ONLY if strictly better.
    outlier_fallback_frames: list[dict[str, Any]] = []
    valid_uf = [uf for uf in unique_frames if not uf.get("empty", False)]
    if extract_mode == "medial" and len(valid_uf) >= 3:
        orig_arcs = [float(uf["arc_length_px"]) for uf in valid_uf]
        orig_top_y = [float(np.min(np.asarray(uf["top"], dtype=float)[:, 1])) for uf in valid_uf]
        orig_ctr_y = [float(np.mean(np.asarray(uf["centerline"], dtype=float)[:, 1])) for uf in valid_uf]
        for i, uf in enumerate(valid_uf):
            nbr_idx = [j for j in (i - 2, i - 1, i + 1, i + 2) if 0 <= j < len(valid_uf)]
            if not nbr_idx:
                continue
            nbr_arc = float(np.median([orig_arcs[j] for j in nbr_idx]))
            nbr_top = float(np.median([orig_top_y[j] for j in nbr_idx]))
            nbr_ctr = float(np.median([orig_ctr_y[j] for j in nbr_idx]))
            is_interior = 0 < i < len(valid_uf) - 1
            reasons = []
            if nbr_arc > 1.0 and orig_arcs[i] > 1.28 * nbr_arc:
                reasons.append(f"arc_spike({orig_arcs[i]:.1f}>{1.28 * nbr_arc:.1f})")
            if is_interior:
                dt_l = orig_top_y[i] - orig_top_y[i - 1]
                dt_r = orig_top_y[i] - orig_top_y[i + 1]
                top_mid = 0.5 * (orig_top_y[i - 1] + orig_top_y[i + 1])
                if dt_l * dt_r > 0.0 and abs(orig_top_y[i] - top_mid) > 100.0:
                    reasons.append(f"top_y_spike({orig_top_y[i]:.1f} vs {top_mid:.1f})")
                dc_l = orig_ctr_y[i] - orig_ctr_y[i - 1]
                dc_r = orig_ctr_y[i] - orig_ctr_y[i + 1]
                ctr_mid = 0.5 * (orig_ctr_y[i - 1] + orig_ctr_y[i + 1])
                if dc_l * dc_r > 0.0 and abs(orig_ctr_y[i] - ctr_mid) > 100.0:
                    reasons.append(f"ctr_y_spike({orig_ctr_y[i]:.1f} vs {ctr_mid:.1f})")
            if not reasons:
                continue

            m_roi_i = uf.get("_mask_roi")
            if m_roi_i is None:
                continue

            def _cand_metrics(c_arc: float, c_top: float, c_cy: float) -> float:
                arc_pen = max(0.0, (c_arc / max(1.0, nbr_arc)) - 1.0) * 400.0
                if is_interior:
                    top_ref = 0.5 * (orig_top_y[i - 1] + orig_top_y[i + 1])
                    ctr_ref = 0.5 * (orig_ctr_y[i - 1] + orig_ctr_y[i + 1])
                else:
                    top_ref, ctr_ref = nbr_top, nbr_ctr
                return arc_pen + abs(c_top - top_ref) + abs(c_cy - ctr_ref)

            def _score_cand(cand_top, cand_bot) -> tuple[float, float, float, float]:
                c_ctr = 0.5 * (cand_top + cand_bot)
                c_rt = _build_ribbon_table({"centerline": c_ctr, "height": np.linalg.norm(cand_bot - cand_top, axis=1)}, height_mode="raw")
                c_arc = float(c_rt["length"])
                c_top = float(np.min(cand_top[:, 1]))
                c_cy = float(np.mean(c_ctr[:, 1]))
                return _cand_metrics(c_arc, c_top, c_cy), c_arc, c_top, c_cy

            def _ribbon_mask_coverage(top_xy: np.ndarray, bot_xy: np.ndarray) -> float:
                x0_m, y0_m = float(roi_xywh[0]), float(roi_xywh[1])
                mh_m, mw_m = m_roi_i.shape[:2]
                hits = []
                for frac in (0.15, 0.50, 0.85):
                    pts_xy = top_xy + frac * (bot_xy - top_xy)
                    xs_m = np.clip(np.round(pts_xy[:, 0] - x0_m).astype(int), 0, mw_m - 1)
                    ys_m = np.clip(np.round(pts_xy[:, 1] - y0_m).astype(int), 0, mh_m - 1)
                    hits.append(float(np.mean(m_roi_i[ys_m, xs_m] > 0)))
                return min(hits)

            orig_top_arr = np.asarray(uf["top"], dtype=float)
            orig_bot_arr = np.asarray(uf["bottom"], dtype=float)
            orig_hit = _ribbon_mask_coverage(orig_top_arr, orig_bot_arr)
            orig_score = _cand_metrics(orig_arcs[i], orig_top_y[i], orig_ctr_y[i])
            best_score = orig_score
            chosen = None
            action = ""
            has_arc_spike = any(r.startswith("arc_spike") for r in reasons)
            has_ctr_spike = any(r.startswith("ctr_y_spike") for r in reasons)
            ctr_ref_chk = 0.5 * (orig_ctr_y[i - 1] + orig_ctr_y[i + 1]) if is_interior else nbr_ctr
            orig_ctr_err = abs(orig_ctr_y[i] - ctr_ref_chk)

            def _accepts_fallback(cand_score: float, cand_arc: float, cand_cy: float, cand_hit: float, *, strict_arc: bool) -> bool:
                if not (cand_score < best_score - 1.0 and cand_arc <= 1.28 * max(1.0, nbr_arc)):
                    return False
                if cand_hit < orig_hit - 0.03:
                    return False
                if strict_arc and not has_arc_spike and cand_arc > orig_arcs[i] * 1.05:
                    return False
                if strict_arc and has_ctr_spike and not has_arc_spike and abs(cand_cy - ctr_ref_chk) >= orig_ctr_err - 10.0:
                    return False
                return True

            # Step 1: retry medial with stronger morphological opening
            strong_open = min(45, max(int(bridge_open_px) * 2 + 5, 19) | 1)
            m_retry = _extract_ribbon_medial(
                m_roi_i, roi_xywh, cols=n_cols, spatial_smooth=spatial_smooth,
                trim_ends=trim_f, bridge_open_px=strong_open,
            )
            if m_retry is not None:
                r_score, r_arc, _, r_cy = _score_cand(m_retry[0], m_retry[1])
                r_hit = _ribbon_mask_coverage(m_retry[0], m_retry[1])
                if _accepts_fallback(r_score, r_arc, r_cy, r_hit, strict_arc=False):
                    best_score = r_score
                    chosen = (m_retry[0], m_retry[1], m_retry[2])
                    action = f"medial_open_{strong_open}"

            # Step 2: clean fallback to `columns` ONLY if strictly better AND stays on the cloth mask
            # (prevents flattening a genuine deep U-curve trough into a background-crossing chord).
            if chosen is None:
                q_lo_i, q_hi_i = (2.0, 98.0) if uf["mask_mode_used"] in ("bright-cloth", "external") else (1.0, 99.0)
                col_fb = _sample_dense_ribbon_from_mask(
                    m_roi_i, roi_xywh, cols=n_cols, q_low=q_lo_i, q_high=q_hi_i, spatial_smooth=spatial_smooth
                )
                if col_fb is not None:
                    c_score, c_arc, _, c_cy = _score_cand(col_fb[0], col_fb[1])
                    c_hit = _ribbon_mask_coverage(col_fb[0], col_fb[1])
                    if _accepts_fallback(c_score, c_arc, c_cy, c_hit, strict_arc=True):
                        best_score = c_score
                        chosen = col_fb
                        action = "columns_fallback"

            if chosen is not None:
                t_fb, b_fb, vc_fb = chosen
                c_fb = 0.5 * (t_fb + b_fb)
                h_fb_raw = np.linalg.norm(b_fb - t_fb, axis=1)
                h_fb_reg = _regularize_ribbon_heights(
                    h_fb_raw, mode=height_mode, smooth_frac=height_smooth, max_height_ratio=max_height_ratio
                )
                rt_fb = _build_ribbon_table(
                    {"centerline": c_fb, "height": h_fb_reg},
                    height_mode="raw", normal_mode="perpendicular", dense_samples=max(128, n_cols * 8),
                )
                s_ev = np.linspace(0.0, rt_fb["length"], n_cols)
                ce = np.stack([np.interp(s_ev, rt_fb["s_grid"], rt_fb["center"][:, 0]), np.interp(s_ev, rt_fb["s_grid"], rt_fb["center"][:, 1])], axis=1)
                ne = np.stack([np.interp(s_ev, rt_fb["s_grid"], rt_fb["normal"][:, 0]), np.interp(s_ev, rt_fb["s_grid"], rt_fb["normal"][:, 1])], axis=1)
                ne = ne / np.maximum(1e-9, np.linalg.norm(ne, axis=1, keepdims=True))
                he = np.interp(s_ev, rt_fb["s_grid"], rt_fb["height"])
                te = ce - 0.5 * he[:, None] * ne
                be = ce + 0.5 * he[:, None] * ne
                uf["top"] = [[round(float(x), 2), round(float(y), 2)] for x, y in te]
                uf["bottom"] = [[round(float(x), 2), round(float(y), 2)] for x, y in be]
                uf["centerline"] = [[round(float(x), 2), round(float(y), 2)] for x, y in ce]
                uf["height"] = [round(float(v), 2) for v in he]
                uf["valid_cols"] = int(vc_fb)
                uf["arc_length_px"] = round(float(rt_fb["length"]), 2)
                uf["height_median"] = round(float(np.median(he)), 2)
                uf["height_ratio_reg"] = round(float(np.max(he) / max(1e-6, float(np.min(he)))), 4)
                uf["outlier_fallback"] = action
                outlier_fallback_frames.append({
                    "frame_index": int(uf["frame_index"]),
                    "reasons": reasons,
                    "action": action,
                    "orig_arc_px": round(orig_arcs[i], 2),
                    "new_arc_px": uf["arc_length_px"],
                })

    # Optional motion-adaptive temporal smoothing (only blends when frame-to-frame shift is small!)
    ts_win = int(temporal_smooth)
    if ts_win > 1 and len(valid_uf) >= 3:
        half = max(1, ts_win // 2)
        orig_top = [np.asarray(uf["top"], dtype=float) for uf in valid_uf]
        orig_bot = [np.asarray(uf["bottom"], dtype=float) for uf in valid_uf]
        orig_ctr = [np.asarray(uf["centerline"], dtype=float) for uf in valid_uf]
        for i, uf in enumerate(valid_uf):
            acc_t = [orig_top[i]]
            acc_b = [orig_bot[i]]
            for off in range(-half, half + 1):
                j = i + off
                if off == 0 or j < 0 or j >= len(valid_uf):
                    continue
                shift = float(np.median(np.linalg.norm(orig_ctr[j] - orig_ctr[i], axis=1)))
                if shift <= float(max_temporal_disp_px):
                    acc_t.append(orig_top[j])
                    acc_b.append(orig_bot[j])
            if len(acc_t) > 1:
                nt = np.mean(acc_t, axis=0)
                nb = np.mean(acc_b, axis=0)
                nc = 0.5 * (nt + nb)
                nh = np.linalg.norm(nb - nt, axis=1)
                uf["top"] = [[round(float(x), 2), round(float(y), 2)] for x, y in nt]
                uf["bottom"] = [[round(float(x), 2), round(float(y), 2)] for x, y in nb]
                uf["centerline"] = [[round(float(x), 2), round(float(y), 2)] for x, y in nc]
                uf["height"] = [round(float(v), 2) for v in nh]

    hold_counts = [int(uf["hold_frames"]) for uf in unique_frames]
    h_cv_raw = float(np.std(all_raw_h) / max(1e-6, float(np.mean(all_raw_h)))) if all_raw_h else 0.0
    h_cv_reg = float(np.std(all_reg_h) / max(1e-6, float(np.mean(all_reg_h)))) if all_reg_h else 0.0

    qa_info = None
    if qa_sheet:
        qa_p = _preflight_write(qa_sheet, [frames_json, template_ass], force=force)
        qa_info = _render_auto_ribbon_qa_sheet(
            unique_frames,
            qa_p,
            distortion_heatmap=distortion_heatmap,
        )

    paint_ass_info = None
    if paint_over and paint_over_ass:
        p_ass = _preflight_write(paint_over_ass, [frames_json, template_ass], force=force)
        paint_ass_info = _write_ass_output(
            p_ass,
            paint_ass_lines,
            template_ass=template_ass,
            fold_title=fold_title or f"{safe_slug} patch",
            group_key=SURFACE_GROUP_KEY,
            collapsed=not expanded,
        )

    # Measure per-frame surface bending deformation, endpoint hook angle, center drift & compact spline control_points
    sw_mod = _sw()
    cp_count = max(3, min(9, int(control_points_count)))
    frame_arcs: list[tuple[int, float]] = []
    frame_hmeds: list[tuple[int, float]] = []
    bend_ratios: list[float] = []
    sag_depths: list[float] = []
    endpoint_bends: list[tuple[int, float]] = []
    frame_midpoints: list[tuple[int, Any]] = []
    for uf in unique_frames:
        if uf.get("empty"):
            continue
        fi_u = int(uf["frame_index"])
        ctr_u = uf.get("centerline") or []
        arc_u = float(uf.get("arc_length_px") or 0.0)
        hm_u = float(uf.get("height_median") or 0.0)
        if arc_u > 0.0:
            frame_arcs.append((fi_u, arc_u))
        if hm_u > 0.0:
            frame_hmeds.append((fi_u, hm_u))
        if len(ctr_u) >= 2:
            c_arr = np.asarray(ctr_u, dtype=float)
            uf["control_points"] = sw_mod._fit_control_points_from_centerline(c_arr, n_points=cp_count)
            uf["height_px"] = round(hm_u, 2)
            ep_bend = float(sw_mod._compute_centerline_endpoint_bend_deg(c_arr))
            uf["endpoint_bend_deg"] = round(ep_bend, 2)
            endpoint_bends.append((fi_u, ep_bend))
            mid_pt = c_arr[len(c_arr) // 2]
            frame_midpoints.append((fi_u, mid_pt))
        if len(ctr_u) >= 3:
            c_arr = np.asarray(ctr_u, dtype=float)
            p0, p1 = c_arr[0], c_arr[-1]
            chord_v = p1 - p0
            chord_len = float(np.linalg.norm(chord_v))
            if chord_len > 1e-3:
                br = float(arc_u / chord_len) if arc_u > 0.0 else 1.0
                bend_ratios.append(br)
                rel = c_arr - p0
                cross = np.abs(rel[:, 0] * chord_v[1] - rel[:, 1] * chord_v[0]) / chord_len
                sag = float(np.max(cross))
                sag_depths.append(sag)
                uf["bend_ratio"] = round(br, 4)
                uf["sag_depth_px"] = round(sag, 2)

    # Cross-frame center drift vs adjacent-frame midpoint interpolation (detects sudden center slippage)
    center_drifts: list[tuple[int, float]] = []
    if len(frame_midpoints) >= 3:
        mp_by_fi: dict[int, float] = {}
        for idx_m in range(1, len(frame_midpoints) - 1):
            fi_m, pt_cur = frame_midpoints[idx_m]
            pt_interp = 0.5 * (frame_midpoints[idx_m - 1][1] + frame_midpoints[idx_m + 1][1])
            drift_px = float(np.linalg.norm(pt_cur - pt_interp))
            center_drifts.append((fi_m, drift_px))
            mp_by_fi[fi_m] = round(drift_px, 2)
        for uf in unique_frames:
            if not uf.get("empty") and int(uf["frame_index"]) in mp_by_fi:
                uf["center_drift_px"] = mp_by_fi[int(uf["frame_index"])]

    shot_med_arc = float(np.median([v for _, v in frame_arcs])) if frame_arcs else 0.0
    shot_med_h = float(np.median([v for _, v in frame_hmeds])) if frame_hmeds else 0.0
    collapsed_frames: list[int] = []
    arc_min_ratio = 1.0
    h_min_ratio = 1.0
    if len(frame_arcs) >= 3 and shot_med_arc > 1e-3:
        arc_ratios = [(fi, v / shot_med_arc) for fi, v in frame_arcs]
        arc_min_ratio = min(r for _, r in arc_ratios)
        for fi, r in arc_ratios:
            if r < 0.65 and fi not in collapsed_frames:
                collapsed_frames.append(fi)
    if len(frame_hmeds) >= 3 and shot_med_h > 1e-3:
        h_ratios = [(fi, v / shot_med_h) for fi, v in frame_hmeds]
        h_min_ratio = min(r for _, r in h_ratios)
        for fi, r in h_ratios:
            if r < 0.60 and fi not in collapsed_frames:
                collapsed_frames.append(fi)
    collapsed_frames.sort()
    endpoint_bend_frames = [fi for fi, ang in endpoint_bends if ang > 35.0]
    max_ep_bend = max((ang for _, ang in endpoint_bends), default=0.0)
    max_ctr_drift = max((d for _, d in center_drifts), default=0.0)
    center_drift_frames = [fi for fi, d in center_drifts if d > 85.0]

    # Strip internal image paths/numpy arrays before serializing JSON
    clean_frames = [{k: v for k, v in uf.items() if not k.startswith("_")} for uf in unique_frames]
    metrics = {
        "raw_frame_count": len(records),
        "unique_frame_count": len(unique_frames),
        "dedup_ratio": round(len(unique_frames) / max(1.0, float(len(records))), 4),
        "detected_cadence_median": round(float(np.median(hold_counts)), 2) if hold_counts else 0.0,
        "height_cv_raw": round(h_cv_raw, 4),
        "height_cv_reg": round(h_cv_reg, 4),
        "max_height_ratio_raw": round(max_ratio_raw, 4),
        "max_height_ratio_reg": round(max_ratio_reg, 4),
        "centerline_jitter_raw_px": round(float(np.mean(jitter_raw_list)), 3) if jitter_raw_list else None,
        "centerline_jitter_px": round(float(np.mean(jitter_reg_list)), 3) if jitter_reg_list else 0.0,
        "bend_ratio_p95": round(float(np.percentile(bend_ratios, 95)), 4) if bend_ratios else 1.0,
        "bend_ratio_max": round(float(max(bend_ratios)), 4) if bend_ratios else 1.0,
        "sag_depth_max_px": round(float(max(sag_depths)), 2) if sag_depths else 0.0,
        "max_endpoint_bend_deg": round(float(max_ep_bend), 2),
        "endpoint_bend_frames": endpoint_bend_frames,
        "max_center_drift_px": round(float(max_ctr_drift), 2),
        "center_drift_frames": center_drift_frames,
        "arc_len_min_ratio": round(float(arc_min_ratio), 4),
        "height_min_ratio": round(float(h_min_ratio), 4),
        "collapsed_frame_count": len(collapsed_frames),
        "collapsed_frames": collapsed_frames,
        "empty_frame_count": len(empty_indices),
        "empty_frames": empty_indices,
        "outlier_fallback_count": len(outlier_fallback_frames),
    }
    suspect_info = detect_suspect_frames(clean_frames, roi=[rx, ry, rw, rh])
    doc: dict[str, Any] = {
        "schema": "ass-studio.auto-ribbon.v1",
        "slug": safe_slug,
        "image_size": [img_w, img_h],
        "roi": [rx, ry, rw, rh],
        "mask_mode": mask_mode,
        "mask_dir": str(Path(mask_dir).resolve()) if mask_dir else None,
        "extract_mode": extract_mode,
        "trim_ends": round(trim_f, 4),
        "bridge_open_px": int(bridge_open_px),
        "timing_mode": timing_mode,
        "cols": n_cols,
        "control_points_count": cp_count,
        "diff_thresh": float(diff_thresh),
        "height_mode": height_mode,
        "height_smooth": float(height_smooth),
        "max_height_ratio": float(max_height_ratio),
        "spatial_smooth": float(spatial_smooth),
        "temporal_smooth": ts_win,
        "metrics": metrics,
        "quality_gate": evaluate_surface_quality_gate(metrics),
        "suspect_frames": suspect_info["suspect_frames"],
        "zoom_audit_cmd": suspect_info["zoom_audit_cmd"],
        "outlier_fallback_frames": outlier_fallback_frames,
        "frames": clean_frames,
    }
    if range_out is not None:
        doc["range"] = range_out
    if export_spline_json:
        sp_out = _preflight_write(export_spline_json, [frames_json, template_ass], force=force)
        spline_doc = {
            "schema": "ass-studio.spline-fbf.v1",
            "surface": "spline_fbf",
            "slug": safe_slug,
            "image_size": [img_w, img_h],
            "roi": [rx, ry, rw, rh],
            "anchor": "center",
            "scale_mode": "uniform_height",
            "spline_basis": "natural_cubic",
            "height_px": round(shot_med_h, 2) if shot_med_h > 0.0 else 80.0,
            "control_points_count": cp_count,
            "frames": [
                {
                    "frame_index": int(cf["frame_index"]),
                    "time_ms": int(cf["time_ms"]),
                    "end_ms": int(cf["end_ms"]),
                    "control_points": cf["control_points"],
                    "height_px": cf["height_px"],
                }
                for cf in clean_frames
                if not cf.get("empty") and cf.get("control_points")
            ],
        }
        if select_keyframes and len(spline_doc["frames"]) >= 2:
            spline_doc = sw_mod.select_spline_keyframes(
                spline_doc,
                min_keyframes=min_keyframes,
                max_keyframes=max_keyframes,
                error_tol_px=keyframe_error_tol,
                control_points_count=cp_count,
            )
        sp_out.write_text(json.dumps(spline_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        doc["spline_proposal"] = {
            "output": str(sp_out),
            "frame_count": len(spline_doc["frames"]),
            "control_points_count": cp_count,
            "shot_height_px": spline_doc["height_px"],
        }
        if "selection_summary" in spline_doc:
            doc["spline_proposal"]["keyframe_selection"] = spline_doc["selection_summary"]
    if paint_over:
        doc["paint_over"] = {
            "enabled": True,
            "actor": patch_actor,
            "line_count": len(paint_ass_lines),
            "poly_count": total_paint_polys,
            "ass_output": paint_ass_info,
        }
    if qa_info is not None:
        doc["qa_sheet"] = qa_info
    if out_json:
        out_p = _preflight_write(out_json, [frames_json, template_ass], force=force)
        out_p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        doc["output"] = str(out_p)
    return doc


if __name__ == "__main__":
    import sys as _sys
    print(json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "surface_warp_ribbon.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/surface_warp.py auto-ribbon --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
