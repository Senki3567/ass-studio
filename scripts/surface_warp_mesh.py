#!/usr/bin/env python3
"""Non-rigid mesh tracking, ARAP regularization, distortion QA & 3D depth-mesh helpers.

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


def _cv2(*args, **kwargs):
    return _sw()._cv2(*args, **kwargs)


def _numpy(*args, **kwargs):
    return _sw()._numpy(*args, **kwargs)


def _load_frame_records(*args, **kwargs):
    return _sw()._load_frame_records(*args, **kwargs)


def _parse_grid(*args, **kwargs):
    return _sw()._parse_grid(*args, **kwargs)


def _parse_roi(*args, **kwargs):
    return _sw()._parse_roi(*args, **kwargs)


def _preflight_write(*args, **kwargs):
    return _sw()._preflight_write(*args, **kwargs)


def _seed_grid_points(*args, **kwargs):
    return _sw()._seed_grid_points(*args, **kwargs)


def _eval_dense_mesh(*args, **kwargs):
    return _sw()._eval_dense_mesh(*args, **kwargs)


def evaluate_surface_quality_gate(*args, **kwargs):
    return _sw().evaluate_surface_quality_gate(*args, **kwargs)


# ---------------------------------------------------------------------------
# 1. Non-Rigid Mesh Tracker (CPU PyrLK + Dense DIS Optical Flow + Health QC)
# ---------------------------------------------------------------------------

def _smooth_grid_tracks(pts_all, vis_all, window: int = 3):
    """Apply visibility-aware symmetric moving-average temporal smoothing per point.

    Uses a symmetric radius clamped to sequence boundaries so endpoints stay
    unbiased on constant-velocity ramps (e.g. [0, 3, 6, 9, 12] stays exact).
    """
    np = _numpy()
    w = int(window)
    if w <= 1:
        return pts_all
    if w % 2 == 0:
        w += 1
    half = w // 2
    n_frames, n_pts, _ = pts_all.shape
    smoothed = pts_all.copy()
    for t in range(n_frames):
        rad = min(half, t, n_frames - 1 - t)
        if rad == 0:
            continue
        t0 = t - rad
        t1 = t + rad + 1
        win_pts = pts_all[t0:t1]
        win_vis = vis_all[t0:t1] > 0.5
        for p_idx in range(n_pts):
            if not (vis_all[t, p_idx] > 0.5):
                continue
            valid_mask = win_vis[:, p_idx]
            if int(valid_mask.sum()) >= 2:
                smoothed[t, p_idx] = np.mean(win_pts[valid_mask, p_idx], axis=0)
    return smoothed


def _estimate_grid_iso_scale(cur_grid, src_grid, vis_grid) -> float:
    """Estimate per-frame median isotropic scale `s_t = median(l_cur / l_0)` over visible grid edges."""
    np = _numpy()
    ny, nx = cur_grid.shape[:2]
    ratios: list[float] = []
    for iy in range(ny):
        for ix in range(nx):
            if not bool(vis_grid[iy, ix]):
                continue
            for dy, dx in ((0, 1), (1, 0)):
                jy, jx = iy + dy, ix + dx
                if jy < ny and jx < nx and bool(vis_grid[jy, jx]):
                    l0 = float(np.linalg.norm(src_grid[jy, jx] - src_grid[iy, ix]))
                    if l0 > 1e-3:
                        l1 = float(np.linalg.norm(cur_grid[jy, jx] - cur_grid[iy, ix]))
                        if l1 > 1e-6:
                            ratios.append(l1 / l0)
    if not ratios:
        return 1.0
    s_med = float(np.median(ratios))
    return max(0.25, min(4.0, s_med))


def _regularize_mesh_arap_jacobi(
    pts_all,
    vis_all,
    src_points: Sequence[Sequence[float]],
    nx: int,
    ny: int,
    *,
    ref_idx: int = 0,
    iters: int = 6,
    weight: float = 0.35,
):
    """Lightweight similarity-invariant Jacobi ARAP edge-length regularization for tracked grids.

    Preserves per-frame isotropic scale `s_t` (so camera zoom/approaching surfaces never shrink)
    while enforcing rest grid edge proportions (4-connected + diagonals) so textureless flat anime
    cel regions resist sliding, anisotropic stretching, or quad foldovers.
    """
    np = _numpy()
    n_iters = max(0, int(iters))
    w_reg = max(0.0, min(0.95, float(weight)))
    if n_iters == 0 or w_reg <= 0.0 or nx < 2 or ny < 2:
        return pts_all
    n_frames, n_pts, _ = pts_all.shape
    if n_pts != nx * ny:
        return pts_all

    src_grid = np.asarray(src_points, dtype=np.float64).reshape(ny, nx, 2)
    # Build rest neighbor offset & length pairs (4-connected + diagonals)
    nbr_offsets = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0), (-1, -1, 0.5), (-1, 1, 0.5), (1, -1, 0.5), (1, 1, 0.5)]
    edges: list[tuple[int, int, int, int, float, float]] = []
    for iy in range(ny):
        for ix in range(nx):
            for dy, dx, ew in nbr_offsets:
                jy, jx = iy + dy, ix + dx
                if 0 <= jy < ny and 0 <= jx < nx:
                    d0 = float(np.linalg.norm(src_grid[iy, ix] - src_grid[jy, jx]))
                    if d0 > 1e-6:
                        edges.append((iy, ix, jy, jx, d0, ew))

    out = np.asarray(pts_all, dtype=np.float64).copy()
    for t in range(n_frames):
        if t == int(ref_idx):
            continue
        cur = out[t].reshape(ny, nx, 2).copy()
        data_anchor = cur.copy()
        vis_g = (np.asarray(vis_all[t], dtype=np.float64).reshape(ny, nx) > 0.5)
        iso_scale = _estimate_grid_iso_scale(cur, src_grid, vis_g)
        for _ in range(n_iters):
            acc = np.zeros_like(cur)
            wsum = np.zeros((ny, nx), dtype=np.float64)
            for iy, ix, jy, jx, d0, ew in edges:
                d_target = d0 * iso_scale
                diff = cur[iy, ix] - cur[jy, jx]
                dist = float(np.linalg.norm(diff))
                if dist > 1e-6:
                    target_pt = cur[jy, jx] + diff * (d_target / dist)
                else:
                    target_pt = cur[jy, jx] + iso_scale * (src_grid[iy, ix] - src_grid[jy, jx])
                # Give slightly higher pull from visible neighbors
                nw = ew * (1.25 if vis_g[jy, jx] else 0.5)
                acc[iy, ix] += nw * target_pt
                wsum[iy, ix] += nw
            valid_w = wsum > 1e-9
            relaxed = np.where(valid_w[..., None], acc / np.maximum(wsum[..., None], 1e-9), cur)
            # Blend: visible vertices keep strong data anchor; occluded vertices follow ARAP relaxation
            alpha = np.where(vis_g, w_reg, min(0.92, max(0.75, w_reg * 2.0)))
            cur = (1.0 - alpha[..., None]) * data_anchor + alpha[..., None] * relaxed
        out[t] = cur.reshape(n_pts, 2)
    return out.astype(pts_all.dtype, copy=False)


def _analyze_mesh_quality(
    pts_all,
    vis_all,
    nx: int,
    ny: int,
    *,
    src_points: Sequence[Sequence[float]] | None = None,
) -> dict[str, Any]:
    """Compute visibility stats, grid-cell Jacobian inversions, ARAP UV stretch, and temporal jitter."""
    np = _numpy()
    n_frames, n_pts, _ = pts_all.shape
    vis_ratios = np.mean(vis_all > 0.5, axis=1) if n_pts else np.zeros((n_frames,))
    min_vis = float(np.min(vis_ratios)) if n_frames else 0.0
    mean_vis = float(np.mean(vis_ratios)) if n_frames else 0.0

    # Check signed area of every quad cell split into 2 triangles (detects mesh foldover/inversion)
    inversions_total = 0
    inversion_frames: list[int] = []
    stretch_ratios: list[float] = []
    src_grid = None
    if src_points is not None and nx >= 2 and ny >= 2 and len(src_points) == nx * ny:
        src_grid = np.asarray(src_points, dtype=np.float64).reshape(ny, nx, 2)
    elif n_frames > 0 and nx >= 2 and ny >= 2 and n_pts == nx * ny:
        src_grid = np.asarray(pts_all[0], dtype=np.float64).reshape(ny, nx, 2)

    if nx >= 2 and ny >= 2 and n_pts == nx * ny:
        for t in range(n_frames):
            frame_inv = 0
            grid = pts_all[t].reshape(ny, nx, 2)
            vgrid = vis_all[t].reshape(ny, nx) > 0.5
            iso_scale = _estimate_grid_iso_scale(grid, src_grid, vgrid) if src_grid is not None else 1.0
            for iy in range(ny - 1):
                for ix in range(nx - 1):
                    if not (vgrid[iy, ix] and vgrid[iy, ix + 1] and vgrid[iy + 1, ix + 1] and vgrid[iy + 1, ix]):
                        continue
                    a = grid[iy, ix]
                    b = grid[iy, ix + 1]
                    c = grid[iy + 1, ix + 1]
                    d = grid[iy + 1, ix]
                    # Screen coords y-down: (b-a) x (d-a) > 0 for healthy CW cell
                    cross1 = float((b[0] - a[0]) * (d[1] - a[1]) - (b[1] - a[1]) * (d[0] - a[0]))
                    cross2 = float((d[0] - c[0]) * (b[1] - c[1]) - (d[1] - c[1]) * (b[0] - c[0]))
                    if cross1 <= 1e-3 or cross2 <= 1e-3:
                        frame_inv += 1
                    if src_grid is not None:
                        sa, sb, sd = src_grid[iy, ix], src_grid[iy, ix + 1], src_grid[iy + 1, ix]
                        l0_h = float(np.linalg.norm(sb - sa)) * iso_scale
                        l0_v = float(np.linalg.norm(sd - sa)) * iso_scale
                        if l0_h > 1e-3:
                            lh = float(np.linalg.norm(b - a))
                            stretch_ratios.append(max(lh / l0_h, l0_h / max(lh, 1e-3)))
                        if l0_v > 1e-3:
                            lv = float(np.linalg.norm(d - a))
                            stretch_ratios.append(max(lv / l0_v, l0_v / max(lv, 1e-3)))
            if frame_inv > 0:
                inversions_total += frame_inv
                inversion_frames.append(t)

    # Temporal second-difference jitter RMS across visible points
    jitter_rms = 0.0
    if n_frames >= 3 and n_pts > 0:
        acc_vals = []
        for t in range(1, n_frames - 1):
            ok = (vis_all[t - 1] > 0.5) & (vis_all[t] > 0.5) & (vis_all[t + 1] > 0.5)
            if bool(np.any(ok)):
                mid = 0.5 * (pts_all[t - 1, ok] + pts_all[t + 1, ok])
                err = np.linalg.norm(pts_all[t, ok] - mid, axis=1)
                acc_vals.extend(err.tolist())
        if acc_vals:
            jitter_rms = float(math.sqrt(float(np.mean(np.square(acc_vals)))))

    uv_stretch_p95 = float(np.percentile(stretch_ratios, 95)) if stretch_ratios else 1.0
    uv_stretch_max = float(np.max(stretch_ratios)) if stretch_ratios else 1.0

    recommended = "local_ok"
    if min_vis < 0.65 or inversions_total > 0 or uv_stretch_p95 > 1.75:
        recommended = "cotracker3_colab"
    return {
        "min_visible_ratio": round(min_vis, 4),
        "mean_visible_ratio": round(mean_vis, 4),
        "jacobian_inversions_total": int(inversions_total),
        "inversion_frame_indices": inversion_frames,
        "uv_stretch_p95": round(uv_stretch_p95, 4),
        "uv_stretch_max": round(uv_stretch_max, 4),
        "temporal_jitter_rms_px": round(jitter_rms, 3),
        "recommended_backend": recommended,
    }


def render_mesh_distortion_qa_sheet(
    mesh_doc: dict[str, Any],
    records: list[dict[str, Any]],
    out_png: Path,
    *,
    tile_w: int = 320,
    max_cols: int = 6,
    max_tiles: int = 24,
) -> dict[str, Any]:
    """Render a mesh distortion QA contact sheet coloring quad edges by ARAP stretch & inversions."""
    cv2 = _cv2()
    np = _numpy()
    frames = mesh_doc.get("frames", [])
    if not frames:
        raise ValueError("mesh_doc contains no frames for QA sheet")
    nx, ny = int(mesh_doc["grid"][0]), int(mesh_doc["grid"][1])
    src_grid = np.asarray(mesh_doc["src_points"], dtype=np.float64).reshape(ny, nx, 2)
    file_by_idx = {int(r["frame_index"]): r["file"] for r in records}

    # Evenly sample up to max_tiles frames
    if len(frames) > max_tiles:
        idxs = np.linspace(0, len(frames) - 1, max_tiles).round().astype(int).tolist()
        sel_frames = [frames[i] for i in dict.fromkeys(idxs)]
    else:
        sel_frames = frames

    sample_file = file_by_idx.get(int(sel_frames[0]["frame_index"]), records[0]["file"])
    sample_img = cv2.imread(sample_file)
    if sample_img is None:
        raise ValueError(f"Failed to read frame for mesh QA sheet: {sample_file}")
    sh, sw = sample_img.shape[:2]
    tw = max(160, int(tile_w))
    th = max(90, int(round(tw * sh / max(1.0, float(sw)))))
    hdr_h = 36
    row_h = hdr_h + th
    sx, sy = tw / float(sw), th / float(sh)

    n = len(sel_frames)
    ncols = min(max(1, int(max_cols)), n)
    nrows = int(math.ceil(n / float(ncols)))
    sheet = np.full((nrows * row_h, ncols * tw, 3), 24, dtype=np.uint8)

    def _stretch_bgr(ratio: float) -> tuple[int, int, int]:
        # 1.0 -> green, 1.35 -> yellow, >=1.75 -> red (BGR)
        t = max(0.0, min(1.0, (ratio - 1.0) / 0.75))
        if t < 0.5:
            u = t * 2.0
            return (40, 230, int(round(40 + 215 * u)))
        u = (t - 0.5) * 2.0
        return (40, int(round(230 * (1.0 - u))), 255)

    for idx, mf in enumerate(sel_frames):
        r, c = divmod(idx, ncols)
        fp = file_by_idx.get(int(mf["frame_index"]))
        img = cv2.imread(fp) if fp else None
        tile = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA) if img is not None else np.zeros((th, tw, 3), dtype=np.uint8)
        grid = np.asarray(mf["dst_points"], dtype=np.float64).reshape(ny, nx, 2)
        vis = np.asarray(mf.get("visibility", [1] * (nx * ny)), dtype=np.float64).reshape(ny, nx) > 0.5

        f_stretches = []
        f_inv = 0
        for iy in range(ny - 1):
            for ix in range(nx - 1):
                pts_q = [grid[iy, ix], grid[iy, ix + 1], grid[iy + 1, ix + 1], grid[iy + 1, ix]]
                v_ok = bool(vis[iy, ix] and vis[iy, ix + 1] and vis[iy + 1, ix + 1] and vis[iy + 1, ix])
                if v_ok:
                    a, b, c_pt, d = pts_q
                    cr1 = float((b[0] - a[0]) * (d[1] - a[1]) - (b[1] - a[1]) * (d[0] - a[0]))
                    cr2 = float((d[0] - c_pt[0]) * (b[1] - c_pt[1]) - (d[1] - c_pt[1]) * (b[0] - c_pt[0]))
                    if cr1 <= 1e-3 or cr2 <= 1e-3:
                        f_inv += 1
                        poly = np.round(np.asarray(pts_q) * np.array([sx, sy])).astype(np.int32)
                        ov = tile.copy()
                        cv2.fillPoly(ov, [poly], (0, 0, 255))
                        tile = cv2.addWeighted(ov, 0.45, tile, 0.55, 0)
        iso_s = _estimate_grid_iso_scale(grid, src_grid, vis)
        for iy in range(ny):
            for ix in range(nx):
                p0 = (int(round(grid[iy, ix, 0] * sx)), int(round(grid[iy, ix, 1] * sy)))
                for dy, dx in ((0, 1), (1, 0)):
                    jy, jx = iy + dy, ix + dx
                    if jy < ny and jx < nx:
                        p1 = (int(round(grid[jy, jx, 0] * sx)), int(round(grid[jy, jx, 1] * sy)))
                        if vis[iy, ix] and vis[jy, jx]:
                            l0 = float(np.linalg.norm(src_grid[jy, jx] - src_grid[iy, ix])) * iso_s
                            l1 = float(np.linalg.norm(grid[jy, jx] - grid[iy, ix]))
                            rat = max(l1 / max(l0, 1e-3), l0 / max(l1, 1e-3))
                            f_stretches.append(rat)
                            col = _stretch_bgr(rat)
                        else:
                            col = (140, 140, 140)
                        cv2.line(tile, p0, p1, col, 1, cv2.LINE_AA)
                if not vis[iy, ix]:
                    cv2.circle(tile, p0, 2, (0, 60, 255), -1)

        p95 = float(np.percentile(f_stretches, 95)) if f_stretches else 1.0
        vis_pct = int(round(100.0 * float(np.mean(vis))))
        header = np.full((hdr_h, tw, 3), (12, 12, 16), dtype=np.uint8)
        cv2.putText(header, f"f{mf['frame_index']} [{mf['time_ms']}ms] vis={vis_pct}%", (6, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (255, 255, 255), 1, cv2.LINE_AA)
        sub_col = (0, 80, 255) if (f_inv > 0 or p95 > 1.75) else ((0, 210, 255) if p95 > 1.35 else (120, 255, 160))
        cv2.putText(header, f"stretch_p95={p95:.2f} inv={f_inv}", (6, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.38, sub_col, 1, cv2.LINE_AA)
        y0 = r * row_h
        sheet[y0:y0 + hdr_h, c * tw:(c + 1) * tw] = header
        sheet[y0 + hdr_h:y0 + row_h, c * tw:(c + 1) * tw] = tile

    out_png.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_png), sheet)
    return {
        "path": str(out_png),
        "tiles": n,
        "grid": [nrows, ncols],
        "size_px": [ncols * tw, nrows * row_h],
    }


def _track_grid_local(
    records: list[dict[str, Any]],
    src_points: list[list[float]],
    ref_idx: int,
    *,
    backend: str = "auto",
    fb_thresh: float = 1.5,
) -> tuple[Any, Any, str]:
    """Track grid points using PyrLK, dense DIS optical flow, or hybrid auto fallback."""
    cv2 = _cv2()
    np = _numpy()
    if backend not in ("auto", "pyrlk", "dis"):
        raise ValueError(f"Unsupported mesh-track backend: {backend!r} (choose auto, pyrlk, or dis)")

    grays = []
    expected_size = None
    for rec in records:
        img = cv2.imread(rec["file"], cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise ValueError(f"Failed to read frame image: {rec['file']}")
        h, w = img.shape[:2]
        if expected_size is None:
            expected_size = (w, h)
        elif (w, h) != expected_size:
            raise ValueError(f"Mixed frame dimensions: expected {expected_size}, got {(w, h)} at {rec['file']}")
        grays.append(img)

    w_img, h_img = expected_size  # type: ignore[misc]
    n_frames = len(grays)
    n_pts = len(src_points)
    pts_all = np.zeros((n_frames, n_pts, 2), dtype=np.float32)
    vis_all = np.zeros((n_frames, n_pts), dtype=np.float32)
    pts_all[ref_idx] = np.asarray(src_points, dtype=np.float32)
    vis_all[ref_idx] = 1.0
    last_good_pts = pts_all[ref_idx].copy()
    last_good_frame = np.full((n_pts,), ref_idx, dtype=np.int32)

    lk_params = dict(
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    dis = None
    if backend in ("dis", "auto"):
        dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)

    dis_recovered = 0
    pyrlk_used = False
    dis_used = False

    def _sample_flow(flow, xy: Any) -> Any:
        xs = np.clip(xy[:, 0], 0.0, float(w_img - 1)).astype(np.float32)
        ys = np.clip(xy[:, 1], 0.0, float(h_img - 1)).astype(np.float32)
        fx = cv2.remap(flow[:, :, 0], xs.reshape(-1, 1), ys.reshape(-1, 1), cv2.INTER_LINEAR).reshape(-1)
        fy = cv2.remap(flow[:, :, 1], xs.reshape(-1, 1), ys.reshape(-1, 1), cv2.INTER_LINEAR).reshape(-1)
        return np.stack([fx, fy], axis=1)

    def _step(i_from: int, i_to: int) -> None:
        nonlocal dis_recovered, pyrlk_used, dis_used
        prev_g, cur_g = grays[i_from], grays[i_to]
        p_prev = pts_all[i_from].copy()
        v_prev = vis_all[i_from] > 0.5

        if backend == "dis":
            dis_used = True
            f_fwd = dis.calc(prev_g, cur_g, None)
            f_bwd = dis.calc(cur_g, prev_g, None)
            disp_f = _sample_flow(f_fwd, p_prev)
            p_cur = p_prev + disp_f
            disp_b = _sample_flow(f_bwd, p_cur)
            fb_err = np.linalg.norm(disp_f + disp_b, axis=1)
            in_bounds = (
                (p_cur[:, 0] >= 0.0) & (p_cur[:, 0] <= w_img - 1.0) &
                (p_cur[:, 1] >= 0.0) & (p_cur[:, 1] <= h_img - 1.0)
            )
            ok = in_bounds & (fb_err <= max(float(fb_thresh), 2.0)) & v_prev
            pts_all[i_to] = p_cur
            vis_all[i_to] = ok.astype(np.float32)
            return

        pyrlk_used = True
        p0 = p_prev.reshape(-1, 1, 2)
        p1, st1, _ = cv2.calcOpticalFlowPyrLK(prev_g, cur_g, p0, None, **lk_params)
        p0_back, st2, _ = cv2.calcOpticalFlowPyrLK(cur_g, prev_g, p1, None, **lk_params)
        fb_err = np.linalg.norm(p0.reshape(-1, 2) - p0_back.reshape(-1, 2), axis=1)
        p_cur = p1.reshape(-1, 2)
        ok = (st1.reshape(-1) == 1) & (st2.reshape(-1) == 1) & (fb_err <= float(fb_thresh)) & v_prev

        # If PyrLK loses >50% of active points (e.g. >40px whip-jump), seed with coarse phase-correlation shift
        n_vprev = int(v_prev.sum())
        if n_vprev >= 4 and int(ok.sum()) < int(0.5 * n_vprev):
            try:
                ds = 4
                g0_s = cv2.resize(prev_g, (max(32, w_img // ds), max(32, h_img // ds)), interpolation=cv2.INTER_AREA).astype(np.float32)
                g1_s = cv2.resize(cur_g, (g0_s.shape[1], g0_s.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32)
                (dx_s, dy_s), resp = cv2.phaseCorrelate(g0_s, g1_s)
                if resp > 0.08 and (abs(dx_s) * ds >= 8.0 or abs(dy_s) * ds >= 8.0):
                    p_init = (p_prev + np.array([dx_s * ds, dy_s * ds], dtype=np.float32)).reshape(-1, 1, 2)
                    p1_c, st1_c, _ = cv2.calcOpticalFlowPyrLK(
                        prev_g, cur_g, p0, p_init.copy(), flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **lk_params
                    )
                    p0_b2, st2_c, _ = cv2.calcOpticalFlowPyrLK(
                        cur_g, prev_g, p1_c, p0.copy(), flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **lk_params
                    )
                    fb2 = np.linalg.norm(p0.reshape(-1, 2) - p0_b2.reshape(-1, 2), axis=1)
                    ok2 = (st1_c.reshape(-1) == 1) & (st2_c.reshape(-1) == 1) & (fb2 <= float(fb_thresh)) & v_prev
                    if int(ok2.sum()) > int(ok.sum()):
                        p_cur = p1_c.reshape(-1, 2)
                        ok = ok2
            except Exception:
                pass

        if backend == "auto" and dis is not None:
            # Re-check lost/unreliable points AND previously killed points with dense DIS optical flow.
            # This handles flat anime skin/cloth and temporary fb_err spikes / occlusions without O(N^2) flow calcs.
            need_dis = ~ok
            if bool(np.any(need_dis)):
                dis_used = True
                f_fwd = dis.calc(prev_g, cur_g, None)
                f_bwd = dis.calc(cur_g, prev_g, None)
                # Use p_prev for points valid in i_from, and drifted/last-good seed for previously lost points.
                p_seed = np.where(v_prev[:, None], p_prev, last_good_pts)
                disp_f = _sample_flow(f_fwd, p_seed)
                p_dis = p_seed + disp_f
                disp_b = _sample_flow(f_bwd, p_dis)
                fb_dis = np.linalg.norm(disp_f + disp_b, axis=1)
                in_bounds = (
                    (p_dis[:, 0] >= 0.0) & (p_dis[:, 0] <= w_img - 1.0) &
                    (p_dis[:, 1] >= 0.0) & (p_dis[:, 1] <= h_img - 1.0)
                )
                ok_dis = need_dis & in_bounds & (fb_dis <= max(float(fb_thresh) * 1.5, 2.5))
                if bool(np.any(ok_dis)):
                    p_cur[ok_dis] = p_dis[ok_dis]
                    ok[ok_dis] = True
                    dis_recovered += int(ok_dis.sum())

        if bool(np.any(ok)):
            last_good_pts[ok] = p_cur[ok]
            last_good_frame[ok] = i_to
        # Advect still-lost points with similarity transform (scale+rot+trans) when >=4 survivors exist
        # (handles 2-4x radial zooms without lagging corners), falling back to median translation.
        lost = ~ok
        if backend == "auto" and bool(np.any(lost)) and bool(np.any(ok & v_prev)):
            surv = ok & v_prev
            src_lost = np.where(v_prev[lost, None], p_prev[lost], last_good_pts[lost])
            p_adv = None
            if int(surv.sum()) >= 4:
                M_sim, _ = cv2.estimateAffinePartial2D(
                    p_prev[surv].reshape(-1, 1, 2).astype(np.float32),
                    p_cur[surv].reshape(-1, 1, 2).astype(np.float32),
                    method=cv2.RANSAC,
                    ransacReprojThreshold=5.0,
                )
                if M_sim is not None and np.all(np.isfinite(M_sim)):
                    sc = float(math.hypot(float(M_sim[0, 0]), float(M_sim[1, 0])))
                    if 0.65 <= sc <= 1.55:
                        ones = np.ones((src_lost.shape[0], 1), dtype=np.float64)
                        p_adv = (np.hstack([src_lost, ones]) @ M_sim.T).astype(np.float32)
            if p_adv is None:
                med_disp = np.median(p_cur[surv] - p_prev[surv], axis=0)
                p_adv = (src_lost + med_disp).astype(np.float32)
            p_adv = np.clip(p_adv, [0.0, 0.0], [float(w_img - 1), float(h_img - 1)])
            p_cur[lost] = p_adv
            last_good_pts[lost] = p_adv

        pts_all[i_to] = p_cur
        vis_all[i_to] = ok.astype(np.float32)

    for i in range(ref_idx + 1, n_frames):
        _step(i - 1, i)
    last_good_pts = pts_all[ref_idx].copy()
    last_good_frame.fill(ref_idx)
    for i in range(ref_idx - 1, -1, -1):
        _step(i + 1, i)

    if backend == "dis":
        used_label = "cv2_dis_cpu"
    elif backend == "pyrlk":
        used_label = "cv2_pyrlk_cpu"
    else:
        used_label = "cv2_pyrlk_dis_hybrid_cpu" if dis_used and dis_recovered > 0 else "cv2_pyrlk_cpu"
    return pts_all, vis_all, used_label


def run_mesh_track(
    *,
    frames_dir: str | Path,
    roi: str | Sequence[float],
    out_json: str | Path | None = None,
    grid: str | Sequence[int] = "6x6",
    ref_frame: int = 0,
    backend: str = "auto",
    fb_thresh: float = 1.5,
    smooth_window: int = 3,
    arap_iters: int = 0,
    arap_weight: float = 0.35,
    qa_sheet: str | Path | None = None,
    cadence: int = 1,
    frame_range: tuple[int, int] | None = None,
    fps: float = 24000.0 / 1001.0,
    force: bool = False,
) -> dict[str, Any]:
    """Run local non-rigid mesh tracking and emit `ass-studio.mesh-track.v1`."""
    roi_tuple = _parse_roi(roi)
    nx, ny = _parse_grid(grid)
    records = _load_frame_records(frames_dir, fps=fps)
    range_out: list[int] | None = None
    if frame_range is not None:
        r_start, r_end = int(frame_range[0]), int(frame_range[1])
        if r_end < r_start:
            raise ValueError(f"Invalid --range {r_start} {r_end}: END must be >= START")
        records = [r for r in records if r_start <= int(r["frame_index"]) <= r_end]
        if not records:
            raise ValueError(f"No frames matched inclusive range [{r_start}..{r_end}]")
        range_out = [r_start, r_end]
    if not (0 <= ref_frame < len(records)):
        raise ValueError(f"ref_frame {ref_frame} out of bounds [0..{len(records) - 1}]")
    src_pts = _seed_grid_points(roi_tuple, nx, ny)
    pts_all, vis_all, backend_used = _track_grid_local(
        records, src_pts, ref_frame, backend=backend, fb_thresh=fb_thresh
    )
    if int(arap_iters) > 0:
        pts_all = _regularize_mesh_arap_jacobi(
            pts_all, vis_all, src_pts, nx, ny,
            ref_idx=ref_frame, iters=int(arap_iters), weight=float(arap_weight),
        )
    if int(smooth_window) > 1:
        pts_all = _smooth_grid_tracks(pts_all, vis_all, window=int(smooth_window))

    cad = max(1, int(cadence))
    quality = _analyze_mesh_quality(pts_all, vis_all, nx, ny, src_points=src_pts)
    np = _numpy()
    whip_jump_frames = [
        int(records[idx]["frame_index"])
        for idx in range(len(records))
        if float(np.mean(vis_all[idx] > 0.5)) < 0.35
    ]
    quality["whip_jump_frames"] = whip_jump_frames

    n_frames = len(records)
    default_step = max(1, int(round(1000.0 / max(1e-6, fps))))
    seq_end_ms = int(records[-1]["time_ms"]) + default_step
    selected_indices = list(range(0, n_frames, cad))
    frames_out: list[dict[str, Any]] = []
    for pos, i in enumerate(selected_indices):
        rec = records[i]
        t0 = int(rec["time_ms"])
        if pos + 1 < len(selected_indices):
            end_ms = int(records[selected_indices[pos + 1]]["time_ms"])
        else:
            end_ms = seq_end_ms
        if end_ms <= t0:
            end_ms = t0 + default_step
        frames_out.append({
            "frame_index": int(rec["frame_index"]),
            "time_ms": t0,
            "end_ms": end_ms,
            "dst_points": [[round(float(x), 3), round(float(y), 3)] for x, y in pts_all[i]],
            "visibility": [int(round(float(v))) for v in vis_all[i]],
        })

    mesh_doc: dict[str, Any] = {
        "schema": "ass-studio.mesh-track.v1",
        "backend": backend_used,
        "grid": [nx, ny],
        "roi": [round(float(v), 3) for v in roi_tuple],
        "ref_frame": int(ref_frame),
        "cadence": cad,
        "smooth_window": int(smooth_window),
        "arap_iters": int(arap_iters),
        "src_points": src_pts,
        "quality": quality,
        "quality_gate": evaluate_surface_quality_gate(quality),
        "frames": frames_out,
    }
    if range_out is not None:
        mesh_doc["range"] = range_out
    if qa_sheet:
        qa_p = _preflight_write(qa_sheet, [], force=force)
        mesh_doc["qa_sheet"] = render_mesh_distortion_qa_sheet(mesh_doc, records, qa_p)
    if out_json:
        out_p = _preflight_write(out_json, [], force=force)
        out_p.write_text(json.dumps(mesh_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        mesh_doc["output"] = str(out_p)
    return mesh_doc


# ---------------------------------------------------------------------------
# 2b. 3D Depth + Normal-Map Surface Helpers (`depth_mesh`)
# ---------------------------------------------------------------------------

def _normal_map_from_depth(depth, fx: float, fy: float, smooth_sigma: float = 1.0):
    """Compute unit surface normals from depth map Z(y, x) with `nz > 0` toward camera.

    Uses right-handed screen-aligned camera frame (`+x` right, `+y` down, `+z` toward camera
    so `z_cam = -Z`, front-facing normals satisfy `"normal_convention": "toward_camera_pos_z"`).
    """
    np = _numpy()
    cv2 = _cv2()
    z = np.asarray(depth, dtype=np.float64)
    if smooth_sigma > 0.0:
        z = cv2.GaussianBlur(z, (0, 0), float(smooth_sigma))
    h, w = z.shape
    cx, cy = 0.5 * (w - 1), 0.5 * (h - 1)
    fx_s = max(1e-6, float(fx))
    fy_s = max(1e-6, float(fy))
    z_safe = np.maximum(1e-3, z)
    dz_dy, dz_dx = np.gradient(z_safe)
    xs = (np.arange(w, dtype=np.float64)[None, :] - cx) / fx_s
    ys = (np.arange(h, dtype=np.float64)[:, None] - cy) / fy_s
    # Pinhole 3D point p = (xs * Z, ys * Z, -Z) -> tangent dp/du x dp/dv points toward +Z
    dpdu_x = z_safe / fx_s + xs * dz_dx
    dpdu_y = ys * dz_dx
    dpdu_z = -dz_dx
    dpdv_x = xs * dz_dy
    dpdv_y = z_safe / fy_s + ys * dz_dy
    dpdv_z = -dz_dy
    nx = dpdu_y * dpdv_z - dpdu_z * dpdv_y
    ny = dpdu_z * dpdv_x - dpdu_x * dpdv_z
    nz = dpdu_x * dpdv_y - dpdu_y * dpdv_x
    # Ensure front-facing convention nz > 0 toward camera
    flip = nz < 0.0
    if np.any(flip):
        nx = np.where(flip, -nx, nx)
        ny = np.where(flip, -ny, ny)
        nz = np.where(flip, -nz, nz)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz)
    norm = np.maximum(1e-9, norm)
    return np.stack([nx / norm, ny / norm, nz / norm], axis=-1)


def _load_depth_png_frame(
    png_path: str | Path,
    *,
    roi: Sequence[float] | None = None,
    fx: float | None = None,
    fy: float | None = None,
    grid_shape: tuple[int, int] = (24, 24),
    smooth_sigma: float = 1.0,
    depth_scale: float = 1.0,
    invert_depth: bool = False,
    play_res: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Load an 8-bit or 16-bit depth PNG directly into a `depth_mesh` frame dict."""
    cv2 = _cv2()
    np = _numpy()
    p = Path(png_path)
    raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise ValueError(f"Failed to read depth_png: {p}")
    if raw.ndim == 3:
        raw = raw[:, :, 0]
    h, w = raw.shape[:2]
    max_val = 65535.0 if raw.dtype == np.uint16 else (255.0 if raw.dtype == np.uint8 else float(np.max(raw) or 1.0))
    d_norm = raw.astype(np.float64) / max(1e-6, max_val)
    if invert_depth:
        d_norm = 1.0 - d_norm
    # Convert to positive depth Z matching pixel units when depth_scale is provided
    z_map = np.maximum(1e-3, d_norm * float(depth_scale) + 1e-3)
    fx_val = float(fx) if fx is not None else float(max(w, h))
    fy_val = float(fy) if fy is not None else float(max(w, h))
    normals_full = _normal_map_from_depth(z_map, fx_val, fy_val, smooth_sigma=smooth_sigma)

    if roi is not None:
        rx, ry, rw, rh = _parse_roi(roi)
    else:
        rx, ry, rw, rh = 0.0, 0.0, float(w), float(h)
    rx = max(0.0, min(float(w - 1), rx))
    ry = max(0.0, min(float(h - 1), ry))
    rw = max(1.0, min(float(w) - rx, rw))
    rh = max(1.0, min(float(h) - ry, rh))

    nv, nu = max(2, int(grid_shape[0])), max(2, int(grid_shape[1]))
    us = np.linspace(rx, rx + rw - 1.0, nu)
    vs = np.linspace(ry, ry + rh - 1.0, nv)
    ug, vg = np.meshgrid(us, vs)
    sx_res = (float(play_res[0]) / float(w)) if play_res is not None else 1.0
    sy_res = (float(play_res[1]) / float(h)) if play_res is not None else 1.0
    pts_2d = np.stack([ug * sx_res, vg * sy_res], axis=-1)

    map_x = ug.astype(np.float32)
    map_y = vg.astype(np.float32)
    n_grid = cv2.remap(normals_full.astype(np.float32), map_x, map_y, interpolation=cv2.INTER_LINEAR).astype(np.float64)
    n_len = np.maximum(1e-9, np.linalg.norm(n_grid, axis=-1, keepdims=True))
    n_grid = n_grid / n_len
    d_grid = cv2.remap(z_map.astype(np.float32), map_x, map_y, interpolation=cv2.INTER_LINEAR).astype(np.float64)
    cx_val = 0.5 * (w - 1)
    cy_val = 0.5 * (h - 1)
    p3_x = (ug - cx_val) * d_grid / max(1e-6, fx_val)
    p3_y = (vg - cy_val) * d_grid / max(1e-6, fy_val)
    pts_3d = np.stack([p3_x, p3_y, d_grid], axis=-1)
    vis_grid = np.ones((nv, nu), dtype=np.float64)
    return {
        "pts_2d": pts_2d,
        "pts_3d": pts_3d,
        "normals": n_grid,
        "depth_grid": d_grid,
        "visibility": vis_grid,
    }


def _build_depth_geodesic_uv(
    pts_3d=None,
    *,
    pts_2d=None,
    depth_grid=None,
    depth_jump_thresh: float = 0.12,
) -> dict[str, Any]:
    """Compute cumulative 3D geodesic arc-length UV tables and depth-discontinuity jump mask.

    Eliminates cos(theta) foreshortening squash on steep 3D curves (sleeves, faces, armor)
    and flags grid cells straddling self-occlusion depth jumps (`|dZ| / min(Z_a, Z_b) > thresh`).
    """
    np = _numpy()
    if pts_3d is not None:
        p3 = np.asarray(pts_3d, dtype=np.float64)
        z_arr = p3[..., 2] if depth_grid is None else np.asarray(depth_grid, dtype=np.float64)
    elif pts_2d is not None and depth_grid is not None:
        p2 = np.asarray(pts_2d, dtype=np.float64)
        z_arr = np.asarray(depth_grid, dtype=np.float64)
        p3 = np.concatenate([p2, z_arr[..., None]], axis=-1)
    else:
        return {"u_cum": None, "v_cum": None, "v_profile": None, "jump_quads": None, "jump_mask": None, "jump_quad_ratio": 0.0}

    nv, nu = p3.shape[0], p3.shape[1]
    u_cum = np.zeros((nv, nu), dtype=np.float64)
    v_cum = np.zeros((nv, nu), dtype=np.float64)

    thr = float(depth_jump_thresh)
    jump_u = np.zeros((nv, max(0, nu - 1)), dtype=bool)
    jump_v = np.zeros((max(0, nv - 1), nu), dtype=bool)
    jump_mask = np.zeros((nv, nu), dtype=bool)
    jump_quads = np.zeros((max(0, nv - 1), max(0, nu - 1)), dtype=bool)
    if thr > 0.0 and z_arr is not None:
        z_safe = np.maximum(np.abs(z_arr), 1e-6)
        if nu >= 2:
            rel_u = np.abs(z_arr[:, 1:] - z_arr[:, :-1]) / np.minimum(z_safe[:, 1:], z_safe[:, :-1])
            jump_u = rel_u > thr
            jump_mask[:, :-1] |= jump_u
            jump_mask[:, 1:] |= jump_u
        if nv >= 2:
            rel_v = np.abs(z_arr[1:, :] - z_arr[:-1, :]) / np.minimum(z_safe[1:, :], z_safe[:-1, :])
            jump_v = rel_v > thr
            jump_mask[:-1, :] |= jump_v
            jump_mask[1:, :] |= jump_v
        if nv >= 2 and nu >= 2:
            z00 = z_arr[:-1, :-1]
            z01 = z_arr[:-1, 1:]
            z10 = z_arr[1:, :-1]
            z11 = z_arr[1:, 1:]
            z_qmin = np.minimum(np.minimum(z00, z01), np.minimum(z10, z11))
            z_qmax = np.maximum(np.maximum(z00, z01), np.maximum(z10, z11))
            jump_quads = ((z_qmax - z_qmin) / np.maximum(np.abs(z_qmin), 1e-6)) > thr

    if nu >= 2:
        du = np.linalg.norm(p3[:, 1:, :] - p3[:, :-1, :], axis=-1)
        # Clamp depth-cliff jumps to local median step so foreground/background cliffs never crush foreground UV
        if bool(jump_u.any()):
            valid_du = du[~jump_u]
            med_du = float(np.median(valid_du)) if valid_du.size else float(np.median(du))
            du = np.where(jump_u, med_du, du)
        u_cum[:, 1:] = np.cumsum(du, axis=1)
        row_tot = np.maximum(u_cum[:, -1:], 1e-9)
        u_cum = u_cum / row_tot
    if nv >= 2:
        dv = np.linalg.norm(p3[1:, :, :] - p3[:-1, :, :], axis=-1)
        if bool(jump_v.any()):
            valid_dv = dv[~jump_v]
            med_dv = float(np.median(valid_dv)) if valid_dv.size else float(np.median(dv))
            dv = np.where(jump_v, med_dv, dv)
        v_cum[1:, :] = np.cumsum(dv, axis=0)
        col_tot = np.maximum(v_cum[-1:, :], 1e-9)
        v_cum = v_cum / col_tot

    jump_quad_ratio = float(np.mean(jump_quads)) if jump_quads.size else 0.0
    return {
        "u_cum": u_cum,
        "v_cum": v_cum,
        "v_profile": np.mean(v_cum, axis=1),
        "jump_quads": jump_quads,
        "jump_mask": jump_mask,
        "jump_quad_ratio": round(jump_quad_ratio, 4),
    }


def _eval_depth_mesh(
    u01: float,
    v01: float,
    pts_2d,
    normals,
    visibility=None,
    interp: str = "catmull_rom",
    *,
    uv_mode: str = "linear",
    geodesic_lut: dict[str, Any] | None = None,
    cull_depth_jumps: bool = True,
) -> tuple[float, float, float, float, float, float]:
    """Interpolate `(x, y, nx, ny, nz, vis)` on a dense row-major `(Nv, Nu)` depth surface grid.

    Supports `uv_mode="geodesic"` (reparameterizes uniform `(u01, v01)` by 3D arc-length
    so steep surfaces avoid cos(theta) foreshortening squash) and exact per-quad depth-jump culling.
    Normals use `"toward_camera_pos_z"` convention (`nz > 0` faces camera) and are renormalized
    to unit length after interpolation.
    """
    np = _numpy()
    u = max(0.0, min(1.0, float(u01)))
    v = max(0.0, min(1.0, float(v01)))
    nv, nu = normals.shape[0], normals.shape[1]

    # Map uniform geodesic (u, v) -> parametric grid coordinates (u_param, v_param)
    u_param, v_param = u, v
    if uv_mode == "geodesic" and geodesic_lut is not None and geodesic_lut.get("u_cum") is not None:
        v_prof = geodesic_lut["v_profile"]
        v_grid_idx = np.linspace(0.0, 1.0, nv)
        v_param = float(np.interp(v, v_prof, v_grid_idx))
        vf_tmp = v_param * (nv - 1)
        r0 = min(nv - 2, max(0, int(math.floor(vf_tmp))))
        rf = vf_tmp - r0
        u_row = (1.0 - rf) * geodesic_lut["u_cum"][r0] + rf * geodesic_lut["u_cum"][r0 + 1]
        u_grid_idx = np.linspace(0.0, 1.0, nu)
        u_param = float(np.interp(u, u_row, u_grid_idx))

    sx, sy = _eval_dense_mesh(u_param, v_param, pts_2d, interp=interp)

    uf = u_param * (nu - 1)
    vf = v_param * (nv - 1)
    j0 = min(nu - 2, max(0, int(math.floor(uf))))
    i0 = min(nv - 2, max(0, int(math.floor(vf))))
    fu = uf - j0
    fv = vf - i0
    n_top = (1.0 - fu) * normals[i0, j0] + fu * normals[i0, j0 + 1]
    n_bot = (1.0 - fu) * normals[i0 + 1, j0] + fu * normals[i0 + 1, j0 + 1]
    n_vec = (1.0 - fv) * n_top + fv * n_bot
    n_len = float(np.linalg.norm(n_vec))
    if n_len > 1e-9:
        n_vec = n_vec / n_len
    else:
        n_vec = np.array([0.0, 0.0, 1.0], dtype=float)

    vis = 1.0
    if visibility is not None:
        vt = (1.0 - fu) * float(visibility[i0, j0]) + fu * float(visibility[i0, j0 + 1])
        vb = (1.0 - fu) * float(visibility[i0 + 1, j0]) + fu * float(visibility[i0 + 1, j0 + 1])
        vis = (1.0 - fv) * vt + fv * vb
    if cull_depth_jumps and geodesic_lut is not None:
        jq = geodesic_lut.get("jump_quads")
        if jq is not None and i0 < jq.shape[0] and j0 < jq.shape[1]:
            if bool(jq[i0, j0]):
                vis = 0.0
        elif geodesic_lut.get("jump_mask") is not None:
            jm = geodesic_lut["jump_mask"]
            if bool(jm[i0, j0] and jm[i0, j0 + 1] and jm[i0 + 1, j0] and jm[i0 + 1, j0 + 1]):
                vis = 0.0
    return sx, sy, float(n_vec[0]), float(n_vec[1]), float(n_vec[2]), float(vis)


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "surface_warp_mesh.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/surface_warp.py mesh-track --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
