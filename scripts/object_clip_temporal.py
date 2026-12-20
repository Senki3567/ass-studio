#!/usr/bin/env python3
"""Temporal mask smoothing, cadence grouping, classical segmentation & adaptive vectorization.

Extracted from `object_clip.py` for modularity; all symbols are re-exported by `object_clip`.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}


def _cv2_np():
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    return cv2, np


def _drawing_stats(*args, **kwargs) -> dict[str, Any]:
    from object_clip import _drawing_stats as _impl
    return _impl(*args, **kwargs)


def _discover_mask_frames(
    *,
    masks_manifest: str | Path | None = None,
    masks_dir: str | Path | None = None,
    frames_dir: str | Path | None = None,
    fps: float = 24000.0 / 1001.0,
) -> list[dict[str, Any]]:
    """Resolve mask PNG files paired with frame indices and PTS timestamps."""
    from motion_track import discover_frames

    frame_meta: dict[int, dict[str, Any]] = {}
    if frames_dir is not None:
        for rec in discover_frames(frames_dir, fallback_fps=fps):
            frame_meta[int(rec["frame_index_0based"])] = rec

    out: list[dict[str, Any]] = []
    if masks_manifest is not None:
        mp = Path(masks_manifest).resolve()
        if not mp.is_file():
            raise FileNotFoundError(f"Mask manifest not found: {mp}")
        doc = json.loads(mp.read_text(encoding="utf-8"))
        entries = doc.get("masks", doc.get("frames", []))
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"No mask entries found in manifest: {mp}")
        for idx, item in enumerate(entries):
            fi = int(item.get("frame_index_0based", item.get("frame_index", idx)))
            raw_path = item.get("mask_png") or item.get("mask") or item.get("file")
            if not raw_path:
                raise ValueError(f"Mask entry {idx} missing mask_png/file path")
            fp = Path(raw_path)
            if not fp.is_absolute():
                fp = (mp.parent / fp).resolve()
            if not fp.is_file():
                raise FileNotFoundError(f"Mask PNG not found: {fp}")
            raw_alpha = item.get("alpha_png") or item.get("alpha")
            alpha_fp: Path | None = None
            if raw_alpha:
                cand_a = Path(raw_alpha)
                if not cand_a.is_absolute():
                    cand_a = (mp.parent / cand_a).resolve()
                if cand_a.is_file():
                    alpha_fp = cand_a
            if "pts_ms" in item and item["pts_ms"] is not None:
                pts_ms = float(item["pts_ms"])
            elif fi in frame_meta:
                pts_ms = float(frame_meta[fi]["pts_ms"])
            else:
                pts_ms = float(fi * (1000.0 / max(1e-6, fps)))
            out.append({
                "frame_index_0based": fi,
                "pts_ms": pts_ms,
                "mask_file": str(fp),
                "alpha_file": str(alpha_fp) if alpha_fp is not None else None,
                "frame_file": str(frame_meta[fi]["file"]) if fi in frame_meta else None,
            })
        out.sort(key=lambda r: r["frame_index_0based"])
        return out

    if masks_dir is not None:
        md = Path(masks_dir).resolve()
        if not md.is_dir():
            raise ValueError(f"Masks directory does not exist: {md}")
        imgs = [p for p in md.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTS]
        if not imgs:
            raise ValueError(f"No mask images found in {md}")
        imgs.sort(key=lambda p: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.stem)])
        for idx, img_p in enumerate(imgs):
            fi = idx
            pts_ms = float(frame_meta[fi]["pts_ms"]) if fi in frame_meta else float(fi * (1000.0 / max(1e-6, fps)))
            out.append({
                "frame_index_0based": fi,
                "pts_ms": pts_ms,
                "mask_file": str(img_p.resolve()),
                "frame_file": str(frame_meta[fi]["file"]) if fi in frame_meta else None,
            })
        return out

    raise ValueError("backend=masks requires --masks-manifest or --masks-dir")


def _mask_iou(a, b) -> float:
    import numpy as np

    ba = a > 127
    bb = b > 127
    inter = int(np.logical_and(ba, bb).sum())
    union = int(np.logical_or(ba, bb).sum())
    if union == 0:
        return 1.0
    return float(inter) / float(union)


def _clamp_roi(roi: tuple[int, int, int, int], w: int, h: int) -> tuple[int, int, int, int]:
    rx, ry, rw, rh = roi
    x0 = max(0, min(w - 1, rx))
    y0 = max(0, min(h - 1, ry))
    x1 = max(x0 + 1, min(w, rx + rw))
    y1 = max(y0 + 1, min(h, ry + rh))
    return (x0, y0, x1 - x0, y1 - y0)


def _morph_mask(mask, *, open_k: int = 0, close_k: int = 0, dilate_px: int = 0, erode_px: int = 0):
    cv2, _ = _cv2_np()
    out = mask
    if open_k > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * open_k + 1, 2 * open_k + 1))
        out = cv2.morphologyEx(out, cv2.MORPH_OPEN, k)
    if close_k > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * close_k + 1, 2 * close_k + 1))
        out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, k)
    if erode_px > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))
        out = cv2.erode(out, k, iterations=1)
    if dilate_px > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1))
        out = cv2.dilate(out, k, iterations=1)
    return out


def _fill_mask_holes(mask):
    """Fill interior holes via 1px-padded flood-fill while preserving concave outer corners."""
    cv2, np = _cv2_np()
    bin_m = (mask > 127).astype(np.uint8) * 255
    if int(bin_m.sum()) == 0:
        return bin_m
    h, w = bin_m.shape[:2]
    padded = np.zeros((h + 2, w + 2), dtype=np.uint8)
    padded[1:h + 1, 1:w + 1] = bin_m
    ff_mask = np.zeros((h + 4, w + 4), dtype=np.uint8)
    flooded = padded.copy()
    cv2.floodFill(flooded, ff_mask, (0, 0), 255)
    holes = cv2.bitwise_not(flooded[1:h + 1, 1:w + 1])
    return cv2.bitwise_or(bin_m, holes)


def _filter_connected_components(
    mask,
    *,
    min_area: float = 16.0,
    track_cc: bool = False,
    prev_mask=None,
    seed_points: Sequence[tuple[float, float]] | None = None,
    seed_roi: tuple[int, int, int, int] | None = None,
):
    """Remove speckles `< min_area` and optionally keep only component(s) matching seed/prev."""
    cv2, np = _cv2_np()
    binary = (mask > 127).astype(np.uint8)
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if n_labels <= 1:
        return np.zeros_like(mask, dtype=np.uint8)

    keep: set[int] = set()
    candidates: list[int] = []
    for lbl in range(1, n_labels):
        area = float(stats[lbl, cv2.CC_STAT_AREA])
        if area >= float(min_area):
            candidates.append(lbl)
    if not candidates:
        return np.zeros_like(mask, dtype=np.uint8)

    if not track_cc:
        keep.update(candidates)
    else:
        if prev_mask is not None and int((prev_mask > 127).sum()) > 0:
            prev_bin = prev_mask > 127
            best_lbl, best_ov = None, 0
            for lbl in candidates:
                ov = int(np.logical_and(labels == lbl, prev_bin).sum())
                if ov > best_ov:
                    best_ov = ov
                    best_lbl = lbl
            if best_lbl is not None and best_ov > 0:
                keep.add(best_lbl)
        if not keep and seed_points:
            mh, mw = labels.shape
            for px, py in seed_points:
                ix, iy = int(round(px)), int(round(py))
                if 0 <= ix < mw and 0 <= iy < mh:
                    lbl = int(labels[iy, ix])
                    if lbl in candidates:
                        keep.add(lbl)
        if not keep and seed_roi is not None:
            rx, ry, rw, rh = _clamp_roi(seed_roi, labels.shape[1], labels.shape[0])
            roi_labels = labels[ry:ry + rh, rx:rx + rw]
            best_lbl, best_ov = None, 0
            for lbl in candidates:
                ov = int((roi_labels == lbl).sum())
                if ov > best_ov:
                    best_ov = ov
                    best_lbl = lbl
            if best_lbl is not None and best_ov > 0:
                keep.add(best_lbl)
        if not keep:
            # Fallback: largest component meeting min_area.
            largest = max(candidates, key=lambda l: int(stats[l, cv2.CC_STAT_AREA]))
            keep.add(largest)

    out = np.isin(labels, list(keep)).astype(np.uint8) * 255
    return out


def _compute_dis_flow(prev_gray, cur_gray):
    """Compute dense optical flow (prev -> cur) using DISOpticalFlow with Farneback fallback."""
    cv2, np = _cv2_np()
    try:
        dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        return dis.calc(prev_gray, cur_gray, None)
    except Exception:
        return cv2.calcOpticalFlowFarneback(
            prev_gray, cur_gray, None, 0.5, 3, 15, 3, 5, 1.2, 0
        )


def _warp_array_by_flow(src_arr, flow_src_to_dst, *, is_binary: bool = False):
    """Warp `src_arr` into destination frame using backward remap or inverted forward flow.

    `flow_dst_to_src` maps destination pixel `(x, y)` to source `(x + fx, y + fy)`.
    """
    cv2, np = _cv2_np()
    h, w = src_arr.shape[:2]
    grid_x, grid_y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    map_x = (grid_x + flow_src_to_dst[:, :, 0]).astype(np.float32)
    map_y = (grid_y + flow_src_to_dst[:, :, 1]).astype(np.float32)
    interp = cv2.INTER_NEAREST if is_binary else cv2.INTER_LINEAR
    return cv2.remap(src_arr, map_x, map_y, interpolation=interp, borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def _detect_cadence_groups(
    imgs_bgr: list[Any],
    *,
    roi: tuple[int, int, int, int] | None = None,
    diff_thresh: float = 2.5,
) -> tuple[list[int], list[int], dict[str, Any]]:
    """Detect held anime frames (1s/2s/3s) on ROI to prevent vector boiling and cut compute.

    Returns `(unique_indices, frame_to_unique_pos, summary_dict)`.
    """
    cv2, np = _cv2_np()
    n = len(imgs_bgr)
    if n == 0:
        return [], [], {"unique_count": 0, "total_frames": 0, "held_ratio": 0.0, "estimated_cadence": 1}
    h, w = imgs_bgr[0].shape[:2]
    if roi is not None:
        rx, ry, rw, rh = _clamp_roi(roi, w, h)
    else:
        rx, ry, rw, rh = 0, 0, w, h

    unique_indices: list[int] = [0]
    frame_to_unique_pos: list[int] = [0]
    prev_gray = cv2.cvtColor(imgs_bgr[0][ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY).astype(np.float32)
    diffs: list[float] = [0.0]
    p99_thresh = max(18.0, float(diff_thresh) * 6.0)
    for i in range(1, n):
        cur_gray = cv2.cvtColor(imgs_bgr[i][ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY).astype(np.float32)
        abs_diff = np.abs(cur_gray - prev_gray)
        mad = float(np.mean(abs_diff))
        p99 = float(np.percentile(abs_diff, 99.0))
        diffs.append(round(mad, 3))
        if mad >= float(diff_thresh) or p99 >= p99_thresh:
            unique_indices.append(i)
            frame_to_unique_pos.append(len(unique_indices) - 1)
            prev_gray = cur_gray
        else:
            frame_to_unique_pos.append(len(unique_indices) - 1)

    uniq_cnt = len(unique_indices)
    ratio = float(n) / max(1, uniq_cnt)
    est_cadence = max(1, int(round(ratio)))
    return unique_indices, frame_to_unique_pos, {
        "total_frames": n,
        "unique_count": uniq_cnt,
        "held_frame_count": n - uniq_cnt,
        "held_ratio": round(float(n - uniq_cnt) / max(1, n), 4),
        "estimated_cadence": est_cadence,
        "diff_thresh": float(diff_thresh),
    }


def _temporal_smooth_masks(
    masks: list[Any],
    window: int = 1,
    cut_iou: float = 0.05,
    *,
    frames_bgr: list[Any] | None = None,
    flow_warp: bool = True,
) -> list[Any]:
    """Motion-compensated (DIS flow-warped) temporal smoothing over odd window, resetting at cuts.

    When `frames_bgr` is provided and `flow_warp=True`, neighboring masks are warped onto the
    center frame via dense DIS optical flow before voting/blending so fast-moving thin anime
    hands/swords/hair are preserved instead of erased by static-pixel majority voting.
    """
    cv2, np = _cv2_np()

    w = int(window)
    if w <= 1 or len(masks) < 3:
        return masks
    if w % 2 == 0:
        w += 1
    half = w // 2
    n = len(masks)
    cut_after = [False] * n
    for i in range(n - 1):
        a_on = int((masks[i] > 127).sum()) > 0
        b_on = int((masks[i + 1] > 127).sum()) > 0
        if a_on and b_on and _mask_iou(masks[i], masks[i + 1]) < float(cut_iou):
            cut_after[i] = True

    grays = None
    if flow_warp and frames_bgr is not None and len(frames_bgr) == n:
        grays = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) for im in frames_bgr]

    smoothed: list[Any] = []
    for i in range(n):
        lo = i
        for _ in range(half):
            if lo == 0 or cut_after[lo - 1]:
                break
            lo -= 1
        hi = i
        for _ in range(half):
            if hi >= n - 1 or cut_after[hi]:
                break
            hi += 1
        if hi - lo + 1 < 3:
            smoothed.append(masks[i])
            continue
        warped_list = []
        weights = []
        for j in range(lo, hi + 1):
            wt = 1.5 if j == i else 1.0
            if j == i or grays is None:
                warped_list.append(masks[j].astype(np.float32))
            else:
                # Flow from frame i -> frame j gives backward remap coordinates to pull mask[j] into frame i
                flow_i_to_j = _compute_dis_flow(grays[i], grays[j])
                wm = _warp_array_by_flow(masks[j].astype(np.float32), flow_i_to_j, is_binary=False)
                warped_list.append(wm)
            weights.append(wt)
        w_sum = sum(weights)
        acc = np.zeros_like(warped_list[0], dtype=np.float32)
        for wm, wt in zip(warped_list, weights):
            acc += wm * wt
        avg = acc / max(1e-6, w_sum)
        # Preserve soft alpha if input masks contain non-binary shades, else binarize cleanly
        is_soft = bool(((masks[i] > 0) & (masks[i] < 255)).any())
        if is_soft:
            smoothed.append(np.clip(np.rint(avg), 0, 255).astype(np.uint8))
        else:
            smoothed.append((avg >= 127.5).astype(np.uint8) * 255)
    return smoothed


def _segment_grabcut_sequence(
    records: list[dict[str, Any]],
    roi: tuple[int, int, int, int],
    *,
    points: Sequence[tuple[float, float]] = (),
    neg_points: Sequence[tuple[float, float]] = (),
    ref_frame: int = 0,
    iters: int = 5,
    imgs_bgr: list[Any] | None = None,
) -> list[Any]:
    cv2, np = _cv2_np()
    if not (0 <= ref_frame < len(records)):
        raise ValueError(f"ref_frame {ref_frame} out of range [0..{len(records) - 1}]")
    if imgs_bgr is not None and len(imgs_bgr) == len(records):
        imgs = imgs_bgr
    else:
        imgs = []
        for rec in records:
            bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
            if bgr is None:
                raise ValueError(f"Could not decode frame: {rec['file']}")
            imgs.append(bgr)

    h, w = imgs[0].shape[:2]
    rx, ry, rw, rh = _clamp_roi(roi, w, h)
    # Crop GrabCut + DIS optical flow to a padded ROI window for 15-30x speedup and cleaner local GMMs
    pad = max(32, int(round(0.25 * max(rw, rh))))
    cx0 = max(0, rx - pad)
    cy0 = max(0, ry - pad)
    cx1 = min(w, rx + rw + pad)
    cy1 = min(h, ry + rh + pad)
    cw, ch = max(1, cx1 - cx0), max(1, cy1 - cy0)
    local_roi = (rx - cx0, ry - cy0, rw, rh)
    local_pts = [(px - cx0, py - cy0) for px, py in points]
    local_neg = [(px - cx0, py - cy0) for px, py in neg_points]
    seed_r = max(3, min(6, min(rw, rh) // 40))

    n = len(imgs)
    crop_masks: list[Any] = [None] * n

    def _run_gc(bgr_crop, init_rect, prev_mask=None, use_seeds=False):
        gc_mask = np.zeros((ch, cw), np.uint8)
        bgd_model = np.zeros((1, 65), np.float64)
        fgd_model = np.zeros((1, 65), np.float64)
        if prev_mask is not None and int((prev_mask > 127).sum()) >= 25:
            gc_mask[:] = cv2.GC_PR_BGD
            gc_mask[prev_mask > 127] = cv2.GC_PR_FGD
            # Adaptive distance-transform sure_fg preserves thin <5px hair spikes instead of eroding them away
            dist = cv2.distanceTransform((prev_mask > 127).astype(np.uint8), cv2.DIST_L2, 5)
            sure_fg = (dist >= 3.0).astype(np.uint8) * 255
            dl_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
            loose_fg = cv2.dilate(prev_mask, dl_k, iterations=1)
            gc_mask[loose_fg == 0] = cv2.GC_BGD
            if int((sure_fg > 127).sum()) >= 10:
                gc_mask[sure_fg > 127] = cv2.GC_FGD
            mode = cv2.GC_INIT_WITH_MASK
        else:
            lx, ly, lrw, lrh = _clamp_roi(init_rect, cw, ch)
            gc_mask[:] = cv2.GC_BGD
            gc_mask[ly:ly + lrh, lx:lx + lrw] = cv2.GC_PR_FGD
            if use_seeds and (local_pts or local_neg):
                for px, py in local_pts:
                    ix, iy = int(round(px)), int(round(py))
                    if 0 <= ix < cw and 0 <= iy < ch:
                        cv2.circle(gc_mask, (ix, iy), seed_r, int(cv2.GC_FGD), -1)
                for px, py in local_neg:
                    ix, iy = int(round(px)), int(round(py))
                    if 0 <= ix < cw and 0 <= iy < ch:
                        cv2.circle(gc_mask, (ix, iy), seed_r, int(cv2.GC_BGD), -1)
                mode = cv2.GC_INIT_WITH_MASK
            else:
                mode = cv2.GC_INIT_WITH_RECT
        if mode == cv2.GC_INIT_WITH_RECT:
            cv2.grabCut(bgr_crop, gc_mask, _clamp_roi(init_rect, cw, ch), bgd_model, fgd_model, iters, mode)
        else:
            has_fg = bool(((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)).any())
            has_bg = bool(((gc_mask == cv2.GC_BGD) | (gc_mask == cv2.GC_PR_BGD)).any())
            if not (has_fg and has_bg):
                return np.zeros((ch, cw), dtype=np.uint8)
            cv2.grabCut(bgr_crop, gc_mask, None, bgd_model, fgd_model, max(2, iters - 1), mode)
        return np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)

    def _warp_mask_by_dis(prev_crop, cur_crop, prev_mask):
        """Non-rigid dense DIS optical-flow propagation on cropped ROI window."""
        if int((prev_mask > 127).sum()) < 10:
            return prev_mask
        g_prev = cv2.cvtColor(prev_crop, cv2.COLOR_BGR2GRAY)
        g_cur = cv2.cvtColor(cur_crop, cv2.COLOR_BGR2GRAY)
        flow_cur_to_prev = _compute_dis_flow(g_cur, g_prev)
        warped = _warp_array_by_flow(prev_mask, flow_cur_to_prev, is_binary=True)
        prev_area = int((prev_mask > 127).sum())
        warped_area = int((warped > 127).sum())
        if warped_area >= max(10, int(0.15 * prev_area)):
            return warped
        ys, xs = np.nonzero(prev_mask > 127)
        step = max(1, xs.size // 200)
        p0 = np.stack([xs[::step], ys[::step]], axis=1).astype(np.float32).reshape(-1, 1, 2)
        p1, st, _ = cv2.calcOpticalFlowPyrLK(g_prev, g_cur, p0, None, winSize=(21, 21), maxLevel=3)
        good = st.reshape(-1) == 1
        if int(good.sum()) < 4:
            return prev_mask
        disp = p1.reshape(-1, 2)[good] - p0.reshape(-1, 2)[good]
        dx, dy = float(np.median(disp[:, 0])), float(np.median(disp[:, 1]))
        M = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]], dtype=np.float32)
        return cv2.warpAffine(prev_mask, M, (cw, ch), flags=cv2.INTER_NEAREST, borderValue=0)

    crops = [im[cy0:cy1, cx0:cx1] for im in imgs]
    crop_masks[ref_frame] = _run_gc(crops[ref_frame], local_roi, prev_mask=None, use_seeds=True)
    for i in range(ref_frame + 1, n):
        shifted = _warp_mask_by_dis(crops[i - 1], crops[i], crop_masks[i - 1])
        crop_masks[i] = _run_gc(crops[i], local_roi, prev_mask=shifted)
    for i in range(ref_frame - 1, -1, -1):
        shifted = _warp_mask_by_dis(crops[i + 1], crops[i], crop_masks[i + 1])
        crop_masks[i] = _run_gc(crops[i], local_roi, prev_mask=shifted)

    masks: list[Any] = []
    for cm in crop_masks:
        full_m = np.zeros((h, w), dtype=np.uint8)
        full_m[cy0:cy1, cx0:cx1] = cm
        masks.append(full_m)
    return masks


def _segment_color_sequence(
    records: list[dict[str, Any]],
    *,
    target_rgb: tuple[int, int, int] | None = None,
    points: Sequence[tuple[float, float]] = (),
    neg_points: Sequence[tuple[float, float]] = (),
    ref_frame: int = 0,
    roi: tuple[int, int, int, int] | None = None,
    color_space: str = "lab",
    color_tol: float = 22.0,
    include_outline: bool = False,
    outline_px: int = 3,
    imgs_bgr: list[Any] | None = None,
) -> list[Any]:
    cv2, np = _cv2_np()
    if imgs_bgr is not None and len(imgs_bgr) == len(records):
        imgs = imgs_bgr
    else:
        imgs = []
        for rec in records:
            bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
            if bgr is None:
                raise ValueError(f"Could not decode frame: {rec['file']}")
            imgs.append(bgr)

    h, w = imgs[0].shape[:2]
    ref_idx = max(0, min(len(imgs) - 1, int(ref_frame)))
    ref_im = imgs[ref_idx]

    cs = str(color_space).lower()
    if cs not in ("lab", "hsv", "bgr"):
        raise ValueError(f"Unsupported --color-space {color_space!r}; choose lab, hsv, or bgr")

    def _to_cs_pixel(bgr_u8):
        px = np.uint8([[bgr_u8]])
        if cs == "lab":
            return cv2.cvtColor(px, cv2.COLOR_BGR2Lab)[0, 0].astype(np.float32)
        if cs == "hsv":
            return cv2.cvtColor(px, cv2.COLOR_BGR2HSV)[0, 0].astype(np.float32)
        return px[0, 0].astype(np.float32)

    def _sample_point_bgr(im, px: float, py: float):
        ix = max(0, min(w - 1, int(round(px))))
        iy = max(0, min(h - 1, int(round(py))))
        return im[iy, ix]

    # Multi-seed positive palette: keep each seed distinct (min-distance) so cel-shaded
    # lit + shadowed regions are both matched instead of averaged into an unused midpoint.
    pos_seeds: list[Any] = []
    if target_rgb is not None:
        pos_seeds.append(_to_cs_pixel([target_rgb[2], target_rgb[1], target_rgb[0]]))
    for px, py in points:
        pos_seeds.append(_to_cs_pixel(_sample_point_bgr(ref_im, px, py)))
    if not pos_seeds:
        raise ValueError("backend=color requires --target-rgb or --points to sample color")

    neg_seeds: list[Any] = [_to_cs_pixel(_sample_point_bgr(ref_im, px, py)) for px, py in neg_points]

    def _min_dist_to_seeds(arr, seeds):
        best = None
        for sv in seeds:
            if cs == "hsv":
                dh = np.abs(arr[:, :, 0] - sv[0])
                dh = np.minimum(dh, 180.0 - dh) * 2.0
                ds = arr[:, :, 1] - sv[1]
                dv = arr[:, :, 2] - sv[2]
                d = np.sqrt(dh * dh + ds * ds + dv * dv)
            else:
                d = np.linalg.norm(arr - sv, axis=2)
            best = d if best is None else np.minimum(best, d)
        return best

    roi_mask = None
    if roi is not None:
        rx, ry, rw, rh = _clamp_roi(roi, w, h)
        roi_mask = np.zeros((h, w), dtype=np.uint8)
        roi_mask[ry:ry + rh, rx:rx + rw] = 255

    out_px = max(1, int(outline_px))
    out_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * out_px + 1, 2 * out_px + 1)) if include_outline else None
    surr_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)) if include_outline else None

    masks: list[Any] = []
    for bgr in imgs:
        if cs == "lab":
            arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2Lab).astype(np.float32)
        elif cs == "hsv":
            arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
        else:
            arr = bgr.astype(np.float32)
        pos_dist = _min_dist_to_seeds(arr, pos_seeds)
        cond = pos_dist <= float(color_tol)
        neg_dist = None
        if neg_seeds:
            neg_dist = _min_dist_to_seeds(arr, neg_seeds)
            cond = cond & (pos_dist < neg_dist)
        m = cond.astype(np.uint8) * 255
        if roi_mask is not None:
            m = cv2.bitwise_and(m, roi_mask)

        # Optional anime cel-outline capture: absorb adjacent dark ink strokes (<= outline_px)
        # that are locally darker than both the surrounding plate and foreground fill without
        # leaking into bright background wood/paper or negative-seeded ink.
        if include_outline and out_k is not None and int((m > 127).sum()) > 0:
            band = cv2.bitwise_and(cv2.dilate(m, out_k, iterations=1), cv2.bitwise_not(m))
            if roi_mask is not None:
                band = cv2.bitwise_and(band, roi_mask)
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
            local_bright = cv2.dilate(gray, surr_k, iterations=1)
            fg_med = float(np.median(gray[m > 127]))
            is_dark_line = (gray <= (local_bright - 15.0)) & ((gray <= fg_med - 6.0) | (gray < 140.0))
            if neg_dist is not None:
                is_dark_line = is_dark_line & (neg_dist >= max(10.0, float(color_tol) * 0.55))
            outline_m = ((band > 0) & is_dark_line).astype(np.uint8) * 255
            m = cv2.bitwise_or(m, outline_m)

        masks.append(m)
    return masks


def _segment_diff_sequence(
    records: list[dict[str, Any]],
    *,
    clean_plate: str | Path | None = None,
    ref_frame: int = 0,
    diff_thresh: float = 24.0,
    roi: tuple[int, int, int, int] | None = None,
) -> list[Any]:
    cv2, np = _cv2_np()
    imgs = []
    for rec in records:
        bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"Could not decode frame: {rec['file']}")
        imgs.append(bgr)

    h, w = imgs[0].shape[:2]
    if clean_plate is not None:
        cp = cv2.imread(str(clean_plate), cv2.IMREAD_COLOR)
        if cp is None:
            raise ValueError(f"Could not read --clean-plate: {clean_plate}")
        if cp.shape[:2] != (h, w):
            raise ValueError(f"--clean-plate size {cp.shape[1]}x{cp.shape[0]} != frame size {w}x{h}")
        bg = cp.astype(np.float32)
    else:
        if not (0 <= ref_frame < len(imgs)):
            raise ValueError(f"ref_frame {ref_frame} out of range [0..{len(imgs) - 1}]")
        bg = imgs[ref_frame].astype(np.float32)

    roi_mask = None
    if roi is not None:
        rx, ry, rw, rh = _clamp_roi(roi, w, h)
        roi_mask = np.zeros((h, w), dtype=np.uint8)
        roi_mask[ry:ry + rh, rx:rx + rw] = 255

    masks: list[Any] = []
    for bgr in imgs:
        diff = np.linalg.norm(bgr.astype(np.float32) - bg, axis=2)
        m = (diff >= float(diff_thresh)).astype(np.uint8) * 255
        if roi_mask is not None:
            m = cv2.bitwise_and(m, roi_mask)
        masks.append(m)
    return masks


def _vectorize_mask_adaptive(
    mask,
    *,
    epsilon: float = 1.5,
    max_vertices: int = 240,
    p_scale: int = 1,
    min_area: float = 16.0,
    vector_backend: str = "opencv",
    tmp_dir: Path | None = None,
    alpha_mask=None,
    threshold: int = 127,
    sign_roi: tuple[float, float, float, float] | None = None,
    outside_epsilon: float | None = None,
    smooth_contour: float = 0.0,
) -> dict[str, Any]:
    """Vectorize a binary or continuous-alpha uint8 mask to ASS drawing enforcing a vertex budget."""
    import cv2
    from shape_ops import mask_file_to_ass, mask_to_ass, mask_to_ass_bezier

    if vector_backend in ("vtracer", "auto"):
        try:
            if tmp_dir is not None:
                tp = tmp_dir / "_vtracer_tmp.png"
                cv2.imwrite(str(tp), mask)
                res = mask_file_to_ass(tp, backend=vector_backend, scale=p_scale, epsilon=epsilon, min_area=min_area, precision=0)
                if res.get("backend") == "vtracer":
                    st = _drawing_stats(res.get("drawing", ""), p_scale=p_scale)
                    res["vertex_count"] = st["vertex_count"]
                    res["epsilon_used"] = float(epsilon)
                    res["bbox"] = st["bbox"]
                    return res
        except ImportError:
            if vector_backend == "vtracer":
                raise

    if vector_backend == "bezier":
        src = alpha_mask if alpha_mask is not None else mask
        if float(smooth_contour) > 0.0 and src is not None:
            import numpy as np
            sigma = max(0.3, min(6.0, float(smooth_contour)))
            # Sub-pixel continuous iso-contour smoothing eliminates 1px raster staircase before Marching Squares + Bezier
            src = np.clip(cv2.GaussianBlur(src.astype(np.float32), (0, 0), sigmaX=sigma, sigmaY=sigma), 0, 255).astype(np.uint8)
        eps_used = max(0.25, float(epsilon))
        best_res: dict[str, Any] | None = None
        best_stats: dict[str, Any] | None = None
        for _ in range(8):
            vec = mask_to_ass_bezier(
                src,
                epsilon=eps_used,
                scale=p_scale,
                threshold=int(threshold),
                min_area=min_area,
                precision=0,
                sign_roi=sign_roi,
                outside_epsilon=outside_epsilon,
            )
            st = _drawing_stats(vec.get("drawing", ""), p_scale=p_scale)
            best_res = vec
            best_stats = st
            if max_vertices <= 0 or st["vertex_count"] <= max_vertices or not vec.get("drawing"):
                break
            eps_used = max(0.5, eps_used * 1.45)
        assert best_res is not None and best_stats is not None
        best_res["backend"] = "bezier"
        best_res["vertex_count"] = best_stats["vertex_count"]
        best_res["epsilon_used"] = round(eps_used, 3)
        best_res["bbox"] = best_stats["bbox"]
        return best_res

    eps = max(0.0, float(epsilon))
    best_res = None
    best_stats = None
    eps_used = eps
    for _ in range(8):
        vec = mask_to_ass(mask, epsilon=eps_used, scale=p_scale, threshold=int(threshold), min_area=min_area, precision=0)
        st = _drawing_stats(vec.get("drawing", ""), p_scale=p_scale)
        best_res = vec
        best_stats = st
        if max_vertices <= 0 or st["vertex_count"] <= max_vertices or not vec.get("drawing"):
            break
        eps_used = max(0.5, eps_used * 1.45)

    assert best_res is not None and best_stats is not None
    best_res["backend"] = "opencv"
    best_res["vertex_count"] = best_stats["vertex_count"]
    best_res["epsilon_used"] = round(eps_used, 3)
    best_res["bbox"] = best_stats["bbox"]
    return best_res


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "object_clip_temporal.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/object_clip.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
