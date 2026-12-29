#!/usr/bin/env python3
"""Anime Lineart-First subject locking, uniform recess, and single-source outline ribbon.

Why this module exists:
Generic foreground matting (BiRefNet/SAM/MatAnyone) outputs soft alpha blobs whose edges
drift +-1..3 px non-uniformly relative to anime ink outlines. Uniform dilate/erode cannot
fix uneven distance, and drawing an outline over a drifted mask creates double-line splits.

Lineart-First Single-Source C(s) pipeline:
1. Extract anime ink ridge map L(x, y) fusing luminance dark-valleys + CIELAB chromatic
   gradients (detects both black ink and colored studio lineart, e.g. brown/purple/pink).
2. Close micro-gaps and partition flat cel interiors strictly inside lineart barriers.
3. Score cel regions strictly by INTERIOR overlap with a coarse subject prior (never using
   the prior's drifted edges). Resolve barrier pixels by medial-axis distance between
   selected character interiors and background interiors -> locks 100% onto centerline C(s).
4. Derive BOTH outputs from the exact same C(s):
   - Uniformly recessed mask (-recess_px via subpixel signed distance transform) -> \\iclip.
   - Optional single-source shape outline ribbon (Layer +N \\p1, K-clustered raw ink colors,
     320x320 spatial tiles for libass cache safety) centered on C(s) -> zero double-line.
"""

from __future__ import annotations

import math
from typing import Any, Sequence


def _cv2_np():
    try:
        import cv2  # type: ignore[import-not-found]
        import numpy as np  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(f"object_clip_lineart requires opencv-python and numpy: {exc}") from exc
    return cv2, np


def _normalize_u8_mask(mask: Any) -> Any:
    _, np = _cv2_np()
    arr = np.asarray(mask)
    if arr.ndim == 3:
        arr = arr[:, :, 0]
    return ((arr > 127).astype(np.uint8)) * 255


def _bgr_to_ass_color(b: float, g: float, r: float) -> str:
    bi = max(0, min(255, int(round(b))))
    gi = max(0, min(255, int(round(g))))
    ri = max(0, min(255, int(round(r))))
    return f"&H{bi:02X}{gi:02X}{ri:02X}&"


def extract_lineart_ridge_map(
    frame_bgr: Any,
    *,
    clean_ref_bgr: Any | None = None,
    ignore_mask: Any | None = None,
    colored_ink_weight: float = 0.65,
    blackhat_kernel: int = 7,
    static_diff_thresh: float = 14.0,
) -> Any:
    """Extract normalized float32 [0, 1] anime lineart ridge map L(x, y).

    Combines luminance dark-stroke blackhat + Scharr edge magnitude with CIELAB
    chromatic gradients so colored studio lineart (brown/purple/pink) is captured
    alongside traditional black ink.
    """
    cv2, np = _cv2_np()
    img = np.asarray(frame_bgr, dtype=np.uint8)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(3, int(blackhat_kernel) | 1)
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, se)

    # Multi-channel gradient magnitude (Scharr captures crisp 1-2px ink transitions).
    gx = cv2.Scharr(gray, cv2.CV_32F, 1, 0) / 16.0
    gy = cv2.Scharr(gray, cv2.CV_32F, 0, 1) / 16.0
    grad_luma = cv2.magnitude(gx, gy)

    bh_norm = np.clip(blackhat / 48.0, 0.0, 1.0)
    gl_norm = np.clip(grad_luma / 64.0, 0.0, 1.0)
    luma_ridge = np.maximum(bh_norm, 0.72 * gl_norm)

    # Chromatic gradient in CIELAB for colored anime lineart (e.g., brown/purple ink on light hair).
    cw = max(0.0, float(colored_ink_weight))
    if cw > 0.0:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
        a_ch, b_ch = lab[:, :, 1], lab[:, :, 2]
        ga = cv2.magnitude(cv2.Scharr(a_ch, cv2.CV_32F, 1, 0), cv2.Scharr(a_ch, cv2.CV_32F, 0, 1)) / 16.0
        gb = cv2.magnitude(cv2.Scharr(b_ch, cv2.CV_32F, 1, 0), cv2.Scharr(b_ch, cv2.CV_32F, 0, 1)) / 16.0
        chroma_grad = np.hypot(ga, gb)
        # Also detect dark-chroma strokes via small 3x3 morphological gradient on Lab a/b.
        se3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        ma = cv2.morphologyEx(a_ch, cv2.MORPH_GRADIENT, se3)
        mb = cv2.morphologyEx(b_ch, cv2.MORPH_GRADIENT, se3)
        chroma_morph = np.hypot(ma, mb)
        chroma_ridge = np.maximum(np.clip(chroma_grad / 36.0, 0.0, 1.0), np.clip(chroma_morph / 24.0, 0.0, 1.0))
        ridge = np.maximum(luma_ridge, np.clip(cw * chroma_ridge, 0.0, 1.0))
    else:
        ridge = luma_ridge

    if clean_ref_bgr is not None:
        ref = np.asarray(clean_ref_bgr, dtype=np.uint8)
        if ref.ndim == 2:
            ref = cv2.cvtColor(ref, cv2.COLOR_GRAY2BGR)
        elif ref.ndim == 3 and ref.shape[2] == 4:
            ref = ref[:, :, :3]
        if ref.shape[:2] != img.shape[:2]:
            ref = cv2.resize(ref, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_LINEAR)
        diff_max = np.max(np.abs(img.astype(np.int16) - ref.astype(np.int16)), axis=2)
        static_bg = diff_max <= float(static_diff_thresh)
        ridge = np.where(static_bg, ridge * 0.12, ridge)

    if ignore_mask is not None:
        ign = _normalize_u8_mask(ignore_mask)
        if ign.shape[:2] != img.shape[:2]:
            ign = cv2.resize(ign, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)
        ridge = np.where(ign > 127, 0.0, ridge)

    return np.clip(ridge, 0.0, 1.0).astype(np.float32)


def _auto_ridge_threshold(ridge_map: Any) -> float:
    _, np = _cv2_np()
    nz = ridge_map[ridge_map > 0.06]
    if nz.size < 16:
        return 0.22
    p45 = float(np.percentile(nz, 45))
    return max(0.18, min(0.45, p45))


def segment_cel_regions_lineart_first(
    ridge_map: Any,
    prior_mask: Any,
    *,
    ridge_thresh: float | None = None,
    gap_close_px: int = 2,
    min_interior_overlap: float = 0.55,
    min_region_px: int = 12,
) -> dict[str, Any]:
    """Lock subject boundary strictly onto anime lineart centerlines C(s).

    Coarse `prior_mask` (from PhotoCraft, EffectCraft, BiRefNet, or SAM) is used ONLY
    to score cel region INTERIORS; its drifted boundary is never copied as the contour.
    """
    cv2, np = _cv2_np()
    ridge = np.asarray(ridge_map, dtype=np.float32)
    prior_u8 = _normalize_u8_mask(prior_mask)
    h, w = ridge.shape[:2]
    if prior_u8.shape[:2] != (h, w):
        prior_u8 = cv2.resize(prior_u8, (w, h), interpolation=cv2.INTER_NEAREST)
        prior_u8 = ((prior_u8 > 127).astype(np.uint8)) * 255

    prior_bin = prior_u8 > 127
    if not np.any(prior_bin):
        return {
            "centerline_mask": np.zeros((h, w), dtype=np.uint8),
            "ridge_thresh": float(ridge_thresh if ridge_thresh is not None else 0.22),
            "lineart_fallback": False,
            "selected_regions": 0,
            "total_regions": 0,
        }

    eff_thr = float(ridge_thresh) if ridge_thresh is not None else _auto_ridge_threshold(ridge)
    barriers = (ridge >= eff_thr).astype(np.uint8) * 255

    gc = max(0, int(gap_close_px))
    if gc > 0:
        se_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * gc + 1, 2 * gc + 1))
        barriers = cv2.morphologyEx(barriers, cv2.MORPH_CLOSE, se_close)

    # Partition flat cel interiors strictly enclosed by lineart barriers.
    interiors = cv2.bitwise_not(barriers)
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(interiors, connectivity=4)

    # If the frame has no closed lineart partitioning (e.g., pure glow/blur frame), fallback cleanly.
    if num_labels <= 2:
        return {
            "centerline_mask": prior_u8.copy(),
            "ridge_thresh": round(eff_thr, 4),
            "lineart_fallback": True,
            "selected_regions": 0,
            "total_regions": max(0, int(num_labels - 1)),
        }

    # True O(H*W) vectorized interior-only overlap scoring via 1D LUT (zero per-CC full-frame scans).
    flat_labels = labels.ravel()
    areas = np.bincount(flat_labels, minlength=num_labels).astype(np.float64)
    prior_hits = np.bincount(flat_labels, weights=prior_bin.ravel().astype(np.float64), minlength=num_labels)

    valid_mask = areas >= float(min_region_px)
    valid_mask[0] = False
    overlap = prior_hits / np.maximum(1.0, areas)
    sel_bool = valid_mask & (overlap >= float(min_interior_overlap))
    bg_bool = valid_mask & (~sel_bool)

    selected_count = int(np.count_nonzero(sel_bool))
    total_valid = int(np.count_nonzero(valid_mask))

    if selected_count == 0 or not np.any(bg_bool):
        return {
            "centerline_mask": prior_u8.copy(),
            "ridge_thresh": round(eff_thr, 4),
            "lineart_fallback": True,
            "selected_regions": int(selected_count),
            "total_regions": int(total_valid),
        }

    fg_lut = np.zeros(num_labels, dtype=np.uint8)
    bg_lut = np.zeros(num_labels, dtype=np.uint8)
    fg_lut[sel_bool] = 255
    bg_lut[bg_bool] = 255
    fg_interior = fg_lut[labels]
    bg_interior = bg_lut[labels]

    # Medial-axis barrier assignment: every ink barrier pixel is assigned to FG iff
    # dist(p, fg_interior) <= dist(p, bg_interior). The resulting outer boundary sits
    # mathematically on the exact centerline C(s) of the outer anime ink stroke, while
    # internal ink strokes (between two FG cel regions) are automatically absorbed.
    dt_fg = cv2.distanceTransform(cv2.bitwise_not(fg_interior), cv2.DIST_L2, 5)
    dt_bg = cv2.distanceTransform(cv2.bitwise_not(bg_interior), cv2.DIST_L2, 5)
    centerline_mask = np.where(
        fg_interior > 0,
        255,
        np.where(
            bg_interior > 0,
            0,
            np.where(dt_fg <= dt_bg, 255, 0),
        ),
    ).astype(np.uint8)

    # Absorb tiny unassigned sub-min_region_px flecks strictly surrounded by FG via O(H*W) 1D LUT.
    inv_cl = cv2.bitwise_not(centerline_mask)
    n_holes, hole_labels, hole_stats, _ = cv2.connectedComponentsWithStats(inv_cl, connectivity=4)
    if n_holes > 1:
        fill_lut = np.zeros(n_holes, dtype=np.bool_)
        for hid in range(1, n_holes):
            ha = int(hole_stats[hid, cv2.CC_STAT_AREA])
            if ha >= int(min_region_px):
                continue
            x0 = int(hole_stats[hid, cv2.CC_STAT_LEFT])
            y0 = int(hole_stats[hid, cv2.CC_STAT_TOP])
            hw = int(hole_stats[hid, cv2.CC_STAT_WIDTH])
            hh = int(hole_stats[hid, cv2.CC_STAT_HEIGHT])
            if x0 > 0 and y0 > 0 and (x0 + hw) < w and (y0 + hh) < h:
                fill_lut[hid] = True
        if np.any(fill_lut):
            centerline_mask[fill_lut[hole_labels]] = 255

    return {
        "centerline_mask": centerline_mask,
        "ridge_thresh": round(eff_thr, 4),
        "lineart_fallback": False,
        "selected_regions": int(selected_count),
        "total_regions": int(total_valid),
    }


def derive_uniform_recessed_mask(
    centerline_mask: Any,
    *,
    recess_px: float = 1.0,
    supersample: int = 2,
) -> Any:
    """Offset `centerline_mask` uniformly by `recess_px` via tight-ROI subpixel Euclidean SDF.

    - `recess_px > 0`: uniform INWARD recess (strips AA halo/old-BG bleed evenly).
    - `recess_px < 0`: uniform OUTWARD expansion.
    - `recess_px == 0`: returns a copy of `centerline_mask`.

    Computes the SDF strictly inside the padded bounding box of the foreground so
    subpixel `supersample=2` remains fast and accurate even on 1440p/4K frames.
    """
    cv2, np = _cv2_np()
    mask_u8 = _normalize_u8_mask(centerline_mask)
    if abs(float(recess_px)) < 1e-6 or not np.any(mask_u8):
        return mask_u8.copy()

    h, w = mask_u8.shape[:2]
    ys, xs = np.where(mask_u8 > 127)
    pad = int(math.ceil(abs(float(recess_px)))) + 4
    x0 = max(0, int(xs.min()) - pad)
    y0 = max(0, int(ys.min()) - pad)
    x1 = min(w, int(xs.max()) + 1 + pad)
    y1 = min(h, int(ys.max()) + 1 + pad)
    roi = mask_u8[y0:y1, x0:x1]
    rh, rw = roi.shape[:2]

    ss = max(1, min(4, int(supersample)))
    # Cap supersampled ROI only if ROI itself exceeds ~24 MP; still keeps ss=2 on typical 4K characters.
    while ss > 1 and (rw * ss * rh * ss) > (6144 * 4096):
        ss -= 1

    if ss > 1:
        up = cv2.resize(roi, (rw * ss, rh * ss), interpolation=cv2.INTER_LINEAR)
        up_bin = (up >= 127).astype(np.uint8)
    else:
        up_bin = (roi >= 127).astype(np.uint8)

    dist_thr = abs(float(recess_px)) * float(ss)
    if recess_px > 0.0:
        dt = cv2.distanceTransform(up_bin, cv2.DIST_L2, 5)
        out_up = (dt > dist_thr).astype(np.uint8) * 255
    else:
        dt = cv2.distanceTransform(1 - up_bin, cv2.DIST_L2, 5)
        # At ss=1, ensure non-zero outward offsets (<1.0 px) still expand by 1px instead of becoming no-op.
        eff_thr = max(1.0, dist_thr) if ss == 1 else dist_thr
        out_up = np.where((up_bin > 0) | (dt <= eff_thr), 255, 0).astype(np.uint8)

    if ss > 1:
        roi_out = cv2.resize(out_up, (rw, rh), interpolation=cv2.INTER_AREA)
        roi_out = ((roi_out >= 127).astype(np.uint8)) * 255
    else:
        roi_out = out_up

    full_out = np.zeros((h, w), dtype=np.uint8)
    full_out[y0:y1, x0:x1] = roi_out
    return full_out


def compute_inward_normals(pts: Sequence[Sequence[float]], window: int = 3) -> list[tuple[float, float]]:
    """Compute smooth unit inward normals along a closed 2D polygon safely (zero IndexError on small rings)."""
    n = len(pts)
    if n < 3:
        return [(0.0, 0.0) for _ in range(n)]
    # Determine orientation via shoelace signed area (y-down screen coords: area > 0 => clockwise).
    area2 = 0.0
    for i in range(n):
        x0, y0 = float(pts[i][0]), float(pts[i][1])
        x1, y1 = float(pts[(i + 1) % n][0]), float(pts[(i + 1) % n][1])
        area2 += x0 * y1 - x1 * y0
    sign = 1.0 if area2 >= 0.0 else -1.0

    k = max(1, min(int(window), (n - 1) // 2))
    normals: list[tuple[float, float]] = []
    for i in range(n):
        p_prev = pts[(i - k) % n]
        p_next = pts[(i + k) % n]
        tx = float(p_next[0]) - float(p_prev[0])
        ty = float(p_next[1]) - float(p_prev[1])
        mag = math.hypot(tx, ty)
        if mag < 1e-9:
            normals.append((0.0, 0.0))
        else:
            # In y-down coords, clockwise tangent (tx, ty) has inward normal (-ty, tx).
            nx = sign * (-ty / mag)
            ny = sign * (tx / mag)
            normals.append((nx, ny))
    return normals


def _mask_to_ass_drawing(
    mask_u8: Any,
    *,
    scale_x: float,
    scale_y: float,
    p_scale: int = 2,
    epsilon: float = 0.9,
    min_area: float = 6.0,
    offset: tuple[int, int] = (0, 0),
) -> tuple[str, int]:
    """Vectorize a binary mask (or tile slice with `offset`) into an ASS `\\p{p_scale}` polygon drawing."""
    cv2, np = _cv2_np()
    contours, _ = cv2.findContours(mask_u8, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE, offset=offset)
    if not contours:
        return "", 0
    mult = float(1 << max(0, int(p_scale) - 1))
    parts: list[str] = []
    total_verts = 0
    for cnt in contours:
        area = float(cv2.contourArea(cnt))
        if area < float(min_area):
            continue
        approx = cv2.approxPolyDP(cnt, float(epsilon), True)
        if approx is None or len(approx) < 3:
            continue
        pts = approx.reshape(-1, 2)
        coords: list[str] = []
        for idx, (x, y) in enumerate(pts):
            sx = int(round(float(x) * scale_x * mult))
            sy = int(round(float(y) * scale_y * mult))
            coords.append(f"m {sx} {sy}" if idx == 0 else f"l {sx} {sy}")
        parts.append(" ".join(coords))
        total_verts += len(pts)
    return " ".join(parts), total_verts


def _sample_peak_ridge_colors(img_bgr: Any, ys: Any, xs: Any, ridge_map: Any | None = None) -> Any:
    """Sample real BGR ink pixels at the peak lineart ridge in each 3x3 neighborhood.

    Avoids per-channel `cv2.erode` (which fabricates non-existent colors and breaks bright/white ink).
    """
    _, np = _cv2_np()
    h, w = img_bgr.shape[:2]
    if ridge_map is None:
        return img_bgr[ys, xs].astype(np.float32)

    best_score = np.full(ys.shape[0], -1.0, dtype=np.float32)
    best_y = ys.copy()
    best_x = xs.copy()
    for dy in (-1, 0, 1):
        ny = np.clip(ys + dy, 0, h - 1)
        for dx in (-1, 0, 1):
            nx = np.clip(xs + dx, 0, w - 1)
            sc = ridge_map[ny, nx]
            better = sc > best_score
            best_score = np.where(better, sc, best_score)
            best_y = np.where(better, ny, best_y)
            best_x = np.where(better, nx, best_x)
    return img_bgr[best_y, best_x].astype(np.float32)


def build_single_source_outline_ribbon(
    centerline_mask: Any,
    raw_frame_bgr: Any,
    *,
    outer_px: float = 0.8,
    inner_px: float = 1.1,
    palette_k: int = 8,
    blur: float = 0.55,
    tile_px: int = 320,
    layer: int = 6,
    play_res: tuple[int, int] | None = None,
    p_scale: int = 2,
    epsilon: float = 0.9,
    min_area: float = 6.0,
    supersample: int = 2,
    ridge_map: Any | None = None,
) -> list[dict[str, Any]]:
    """Build spatially tiled Layer N `\\p` outline ribbon events centered strictly on C(s).

    Uses a Signed Distance Field band `[-outer_px, +inner_px]` around `centerline_mask`
    so sharp hair tips and corners never fold/self-intersect and double-line splitting is
    mathematically impossible. Samples real ink pixels at peak ridge locations along C(s),
    clusters into <= palette_k colors, and partitions into `tile_px x tile_px` tiles.
    """
    cv2, np = _cv2_np()
    cl_u8 = _normalize_u8_mask(centerline_mask)
    if not np.any(cl_u8):
        return []

    img = np.asarray(raw_frame_bgr, dtype=np.uint8)
    h, w = cl_u8.shape[:2]
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.ndim == 3 and img.shape[2] == 4:
        img = img[:, :, :3]
    if img.shape[:2] != (h, w):
        img = cv2.resize(img, (w, h), interpolation=cv2.INTER_LINEAR)

    outer_m = derive_uniform_recessed_mask(cl_u8, recess_px=-abs(float(outer_px)), supersample=supersample)
    inner_m = derive_uniform_recessed_mask(cl_u8, recess_px=abs(float(inner_px)), supersample=supersample)
    ribbon_mask = cv2.bitwise_and(outer_m, cv2.bitwise_not(inner_m))

    ys, xs = np.where(ribbon_mask > 127)
    if ys.size < max(8, int(min_area)):
        return []

    # Sample real BGR pixel at peak ridge response in 3x3 neighborhood (works for dark, colored, and bright/white ink).
    eff_ridge = ridge_map
    if eff_ridge is None:
        eff_ridge = extract_lineart_ridge_map(img, colored_ink_weight=0.65)
    elif eff_ridge.shape[:2] != (h, w):
        eff_ridge = cv2.resize(eff_ridge, (w, h), interpolation=cv2.INTER_LINEAR)
    samples = _sample_peak_ridge_colors(img, ys, xs, ridge_map=eff_ridge)
    se3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

    k_req = max(1, min(int(palette_k), int(len(samples))))
    if k_req == 1:
        centers = np.mean(samples, axis=0, keepdims=True)
        pixel_labels = np.zeros(len(samples), dtype=np.int32)
    else:
        # Subsample for fast deterministic k-means if ribbon has huge pixel count.
        max_km = 20000
        if len(samples) > max_km:
            step = max(1, len(samples) // max_km)
            fit_samples = samples[::step]
        else:
            fit_samples = samples
        uniq_cnt = len(np.unique(fit_samples.astype(np.uint8), axis=0))
        k_eff = max(1, min(k_req, uniq_cnt))
        if k_eff == 1:
            centers = np.mean(samples, axis=0, keepdims=True)
            pixel_labels = np.zeros(len(samples), dtype=np.int32)
        else:
            criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 25, 0.5)
            cv2.setRNGSeed(42)
            _, _, centers = cv2.kmeans(
                fit_samples, k_eff, None, criteria, 3, cv2.KMEANS_PP_CENTERS
            )
            # Sort centers by luminance for deterministic output ordering.
            order = np.argsort(centers[:, 0] * 0.114 + centers[:, 1] * 0.587 + centers[:, 2] * 0.299)
            centers = centers[order]
            # Assign every ribbon pixel to nearest cluster center.
            dists = np.sum((samples[:, None, :] - centers[None, :, :]) ** 2, axis=2)
            pixel_labels = np.argmin(dists, axis=1).astype(np.int32)

    # Smooth label map spatially inside the ribbon to avoid 1px checkerboard color fragmentation.
    label_img = np.full((h, w), -1, dtype=np.int16)
    label_img[ys, xs] = pixel_labels.astype(np.int16)

    pr_w, pr_h = play_res if play_res is not None else (w, h)
    scale_x = float(pr_w) / max(1.0, float(w))
    scale_y = float(pr_h) / max(1.0, float(h))
    t_sz = max(64, int(tile_px))
    eff_p = max(1, min(4, int(p_scale)))
    blur_s = f"{float(blur):.2f}".rstrip("0").rstrip(".") or "0"

    events: list[dict[str, Any]] = []
    for c_idx in range(len(centers)):
        c_mask = (label_img == c_idx).astype(np.uint8) * 255
        if not np.any(c_mask):
            continue
        # Light 3x3 close merges adjacent 1px ink dots of the same cluster along the arc.
        c_mask = cv2.bitwise_and(cv2.morphologyEx(c_mask, cv2.MORPH_CLOSE, se3), ribbon_mask)
        col_ass = _bgr_to_ass_color(centers[c_idx][0], centers[c_idx][1], centers[c_idx][2])

        # Partition into spatial tiles so libass never allocates one giant 1920x1080 bitmap.
        c_ys, c_xs = np.where(c_mask > 127)
        if c_ys.size < int(min_area):
            continue
        tx0, tx1 = int(c_xs.min()) // t_sz, int(c_xs.max()) // t_sz
        ty0, ty1 = int(c_ys.min()) // t_sz, int(c_ys.max()) // t_sz

        for ty in range(ty0, ty1 + 1):
            y_start = ty * t_sz
            y_end = min(h, y_start + t_sz)
            for tx in range(tx0, tx1 + 1):
                x_start = tx * t_sz
                x_end = min(w, x_start + t_sz)
                sub = c_mask[y_start:y_end, x_start:x_end]
                if int((sub > 127).sum()) < int(min_area):
                    continue
                drawing, v_cnt = _mask_to_ass_drawing(
                    sub,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    p_scale=eff_p,
                    epsilon=epsilon,
                    min_area=min_area,
                    offset=(x_start, y_start),
                )
                if not drawing:
                    continue
                text = (
                    f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c{col_ass}\\1a&H00&"
                    f"\\blur{blur_s}\\p{eff_p}}}{drawing}{{\\p0}}"
                )
                events.append({
                    "layer": int(layer),
                    "color_ass": col_ass,
                    "color_index": int(c_idx),
                    "tile": [int(tx), int(ty)],
                    "vertex_count": int(v_cnt),
                    "p_scale": int(eff_p),
                    "blur": float(blur),
                    "drawing": drawing,
                    "text": text,
                })
    return events


def evaluate_lineart_uniformity(
    mask: Any,
    ridge_map: Any,
    *,
    ridge_thresh: float | None = None,
    max_std_px: float = 0.85,
    max_p95_px: float = 2.0,
) -> dict[str, Any]:
    """Measure distance uniformity between a clip mask boundary and real anime lineart ridges."""
    cv2, np = _cv2_np()
    mask_u8 = _normalize_u8_mask(mask)
    ridge = np.asarray(ridge_map, dtype=np.float32)
    h, w = mask_u8.shape[:2]
    if ridge.shape[:2] != (h, w):
        ridge = cv2.resize(ridge, (w, h), interpolation=cv2.INTER_LINEAR)

    se3 = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    boundary = cv2.bitwise_xor(mask_u8, cv2.erode(mask_u8, se3))
    by, bx = np.where(boundary > 127)
    if by.size == 0:
        return {
            "status": "EMPTY",
            "boundary_pixels": 0,
            "offset_mean_px": None,
            "offset_std_px": None,
            "offset_p95_px": None,
            "on_ridge_pct": None,
        }

    eff_thr = float(ridge_thresh) if ridge_thresh is not None else _auto_ridge_threshold(ridge)
    ridge_bin = (ridge >= eff_thr).astype(np.uint8)
    if not np.any(ridge_bin):
        return {
            "status": "NO_RIDGE",
            "boundary_pixels": int(by.size),
            "offset_mean_px": None,
            "offset_std_px": None,
            "offset_p95_px": None,
            "on_ridge_pct": None,
        }

    dt_ridge = cv2.distanceTransform(1 - ridge_bin, cv2.DIST_L2, 5)
    dists = dt_ridge[by, bx].astype(np.float64)
    mean_d = float(np.mean(dists))
    std_d = float(np.std(dists))
    p95_d = float(np.percentile(dists, 95))
    on_ridge_pct = float(np.mean(dists <= 1.5) * 100.0)
    ok = (std_d <= float(max_std_px)) and (p95_d <= float(max_p95_px))

    return {
        "status": "PASS" if ok else "WARN",
        "boundary_pixels": int(by.size),
        "offset_mean_px": round(mean_d, 3),
        "offset_std_px": round(std_d, 3),
        "offset_p95_px": round(p95_d, 3),
        "on_ridge_pct": round(on_ridge_pct, 2),
        "non_uniform_clip": not ok,
    }
