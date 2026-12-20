#!/usr/bin/env python3
"""Deterministic surface quality gate & Stage-0 surface diagnosis.

Extracted from `surface_warp.py` for modularity; all symbols are re-exported by `surface_warp`.
"""
from __future__ import annotations

import importlib.util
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


def _parse_roi(*args, **kwargs):
    return _sw()._parse_roi(*args, **kwargs)


def _preflight_write(*args, **kwargs):
    return _sw()._preflight_write(*args, **kwargs)


def _detect_cadence_unique_indices(*args, **kwargs):
    return _sw()._detect_cadence_unique_indices(*args, **kwargs)


def _extract_bright_cloth_mask(*args, **kwargs):
    return _sw()._extract_bright_cloth_mask(*args, **kwargs)


# ---------------------------------------------------------------------------
# 6. Deterministic Surface Quality Gate & Stage-0 Surface Diagnosis (P2)
# ---------------------------------------------------------------------------

def evaluate_surface_quality_gate(metrics: dict[str, Any] | None) -> dict[str, Any]:
    """Deterministic PASS/WARN/FAIL quality gate with actionable agent hints.

    Pure Python (0 optional deps) so it works identically across CPU/Colab/minimal envs.
    """
    m = dict(metrics or {})
    status = "PASS"
    issues: list[dict[str, Any]] = []
    hints: list[str] = []
    checked: list[str] = []

    def _raise(level: str, code: str, value: Any, threshold: Any, hint: str) -> None:
        nonlocal status
        if level == "FAIL" or (level == "WARN" and status == "PASS"):
            status = level
        issues.append({
            "severity": level,
            "code": code,
            "value": value,
            "threshold": threshold,
        })
        if hint not in hints:
            hints.append(hint)

    if "jacobian_inversions_total" in m and m["jacobian_inversions_total"] is not None:
        checked.append("jacobian_inversions_total")
        inv = int(m["jacobian_inversions_total"])
        if inv > 0:
            _raise(
                "FAIL",
                "mesh_jacobian_inversion",
                inv,
                0,
                "Enable `--arap-iters 8 --arap-weight 0.4` on mesh-track, raise `--smooth-window`, or offload to Colab AllTracker/CoTracker3.",
            )

    if "min_visible_ratio" in m and m["min_visible_ratio"] is not None:
        checked.append("min_visible_ratio")
        vis = float(m["min_visible_ratio"])
        if vis < 0.50:
            whip_f = m.get("whip_jump_frames") or []
            whip_hint = (
                f" Discontinuity/whip-jump at frame(s) {whip_f[:6]} — split `--range` there and run `--anchor-frame` per segment."
                if whip_f else ""
            )
            _raise(
                "FAIL",
                "low_mesh_visibility",
                round(vis, 4),
                0.50,
                "Severe occlusion/loss: switch to Colab `--tracker-backend alltracker` (or `cotracker3`) and adhere with `mode: 'delaunay'`." + whip_hint,
            )
        elif vis < 0.65:
            _raise(
                "WARN",
                "moderate_mesh_visibility",
                round(vis, 4),
                0.65,
                "Use `adhere` with `mode: 'delaunay'` to skip occluded triangles, or refine tracks with Colab CoTracker3/AllTracker.",
            )

    if "uv_stretch_p95" in m and m["uv_stretch_p95"] is not None:
        checked.append("uv_stretch_p95")
        st = float(m["uv_stretch_p95"])
        if st > 1.65:
            _raise(
                "FAIL",
                "excessive_uv_stretch",
                round(st, 4),
                1.65,
                "Severe UV distortion: enable `--arap-iters 8` on mesh-track, use `adhere` `mode: 'mls_rigid'`, or enable `uv_mode: 'geodesic'` on depth_mesh.",
            )
        elif st > 1.35:
            _raise(
                "WARN",
                "elevated_uv_stretch",
                round(st, 4),
                1.35,
                "Inspect `--qa-sheet` distortion heatmap and consider `--arap-iters 6` or `mls_rigid`.",
            )

    if "temporal_jitter_rms_px" in m and m["temporal_jitter_rms_px"] is not None:
        checked.append("temporal_jitter_rms_px")
        jit = float(m["temporal_jitter_rms_px"])
        if jit > 3.5:
            _raise(
                "FAIL",
                "high_temporal_jitter",
                round(jit, 4),
                3.5,
                "Increase `--smooth-window 5`, enable `--arap-iters 6`, or lock `--cadence` to footage animation cadence (2s/3s).",
            )
        elif jit > 1.8:
            _raise(
                "WARN",
                "moderate_temporal_jitter",
                round(jit, 4),
                1.8,
                "Consider `--smooth-window 3` or cadence-aligned sampling.",
            )

    if "max_height_ratio_reg" in m and m["max_height_ratio_reg"] is not None:
        checked.append("max_height_ratio_reg")
        hr = float(m["max_height_ratio_reg"])
        if hr > 1.35:
            _raise(
                "FAIL",
                "ribbon_height_ballooning",
                round(hr, 4),
                1.35,
                "Tighten `--max-height-ratio 1.18` or supply a clean SAM2/MatAnyone `--mask-dir`.",
            )
        elif hr > 1.25:
            _raise(
                "WARN",
                "ribbon_height_variance",
                round(hr, 4),
                1.25,
                "Inspect `--qa-sheet --distortion-heatmap` and consider `--height-mode regularized --max-height-ratio 1.18`.",
            )

    if "collapsed_frame_count" in m and m["collapsed_frame_count"] is not None:
        checked.append("collapsed_frame_count")
        cc = int(m["collapsed_frame_count"])
        if cc > 0:
            _raise(
                "FAIL",
                "ribbon_frame_collapse",
                cc,
                0,
                "One or more ribbon frames collapsed (>35% arc-length or >40% height drop vs shot median); expand `--roi` to cover the full surface sweep or adjust `--cloth-lum-min`/`--cloth-sat-max`.",
            )

    if "empty_frame_count" in m and m["empty_frame_count"] is not None:
        checked.append("empty_frame_count")
        emp = int(m["empty_frame_count"])
        uniq = max(1, int(m.get("unique_frame_count", 1)))
        if emp > 0:
            lvl = "FAIL" if (emp / float(uniq)) >= 0.20 else "WARN"
            _raise(
                lvl,
                "empty_ribbon_frames",
                emp,
                0,
                "Try `--mask-mode source-text` for colored/patterned surfaces, or pass Colab SAM2/MatAnyone masks via `--mask-dir`.",
            )

    if "max_endpoint_bend_deg" in m and m["max_endpoint_bend_deg"] is not None:
        checked.append("max_endpoint_bend_deg")
        eb = float(m["max_endpoint_bend_deg"])
        eb_frames = m.get("endpoint_bend_frames") or []
        f_note = f" at frame(s) {eb_frames[:8]}" if eb_frames else ""
        if eb > 55.0:
            _raise(
                "FAIL",
                "sharp_endpoint_bend",
                round(eb, 2),
                55.0,
                f"Sharp endpoint hook/bend detected{f_note}: export `--export-spline`, inspect all-unique-sheet, and adjust those frames' 3-5 control_points in `surface_warp.py spline-fbf`.",
            )
        elif eb > 35.0:
            _raise(
                "WARN",
                "elevated_endpoint_bend",
                round(eb, 2),
                35.0,
                f"Moderate endpoint bend detected{f_note}: inspect burned frames and smooth control_points via `surface_warp.py spline-fbf`.",
            )

    if "max_center_drift_px" in m and m["max_center_drift_px"] is not None:
        checked.append("max_center_drift_px")
        cd = float(m["max_center_drift_px"])
        cd_frames = m.get("center_drift_frames") or []
        f_note = f" at frame(s) {cd_frames[:8]}" if cd_frames else ""
        if cd > 140.0:
            _raise(
                "FAIL",
                "ribbon_center_drift",
                round(cd, 2),
                140.0,
                f"Abrupt cross-frame center slippage{f_note}: inspect `all-unique-sheet` and recenter control_points in `surface_warp.py spline-fbf`.",
            )
        elif cd > 85.0:
            _raise(
                "WARN",
                "moderate_center_drift",
                round(cd, 2),
                85.0,
                f"Notable cross-frame center shift{f_note}: verify anchor stability on burned `all-unique-sheet`.",
            )

    if "occluded_vertex_ratio" in m and m["occluded_vertex_ratio"] is not None:
        checked.append("occluded_vertex_ratio")
        occ = float(m["occluded_vertex_ratio"])
        if occ > 0.35:
            _raise(
                "WARN",
                "high_occluded_vertex_ratio",
                round(occ, 4),
                0.35,
                "Pair with `scripts/object_clip.py` (`--mode iclip`) for foreground occluders.",
            )

    if "culled_depth_jump_ratio" in m and m["culled_depth_jump_ratio"] is not None:
        checked.append("culled_depth_jump_ratio")
        dj = float(m["culled_depth_jump_ratio"])
        if dj > 0.25:
            _raise(
                "WARN",
                "high_depth_jump_culling",
                round(dj, 4),
                0.25,
                "Tighten surface ROI around foreground object or provide `--mask-dir` to `surface_depth_worker.py`.",
            )

    if m.get("budget_exceeded") or (m.get("max_cmd_count") is not None and int(m["max_cmd_count"]) > 600):
        checked.append("max_cmd_count")
        _raise(
            "WARN",
            "libass_cmd_budget_exceeded",
            int(m.get("max_cmd_count") or 0),
            600,
            "Enable `\"refit_bezier\": true`, `\"auto_chunk\": true`, or raise `max_curve_err` (0.8-1.2px) to keep libass fast.",
        )

    return {
        "schema": "ass-studio.surface-quality-gate.v1",
        "status": status,
        "issues": issues,
        "hints": hints,
        "metrics_checked": checked,
    }


def _robust_median_and_mad(values: Sequence[float]) -> tuple[float, float]:
    """Return (median, 1.4826 * MAD) using pure Python for zero-dep portability."""
    if not values:
        return 0.0, 0.0
    xs = sorted(float(v) for v in values)
    n = len(xs)
    mid = n // 2
    med = xs[mid] if (n % 2 == 1) else 0.5 * (xs[mid - 1] + xs[mid])
    devs = sorted(abs(x - med) for x in xs)
    mad_raw = devs[mid] if (n % 2 == 1) else 0.5 * (devs[mid - 1] + devs[mid])
    return med, 1.4826 * mad_raw


def detect_suspect_frames(
    frames: Sequence[dict[str, Any]],
    *,
    roi: Sequence[float] | str | None = None,
    output_ass: str | Path | None = None,
    video_hint: str = "<video>",
) -> dict[str, Any]:
    """Universal shot-relative geometric outlier screening (Hybrid 85/15).

    Flags only frames deviating significantly on 3 pure geometric signals:
      1. endpoint_bend_deg (sharp endpoint hook / bend angle)
      2. delta_center_px   (abrupt midpoint jump vs linear neighbor motion via MAD)
      3. delta_arc_ratio   (anomalous arc-length contraction/expansion vs shot median via MAD)
    """
    sw_mod = _sw()
    records: list[dict[str, Any]] = []
    for idx, fr in enumerate(frames or []):
        if not isinstance(fr, dict) or fr.get("empty", False):
            continue
        pts_raw = fr.get("centerline") or fr.get("control_points")
        if pts_raw is None and fr.get("top") and fr.get("bottom"):
            top_l = fr["top"]
            bot_l = fr["bottom"]
            n_p = min(len(top_l), len(bot_l))
            pts_raw = [[0.5 * (float(top_l[k][0]) + float(bot_l[k][0])), 0.5 * (float(top_l[k][1]) + float(bot_l[k][1]))] for k in range(n_p)]
        if not pts_raw or len(pts_raw) < 2:
            continue
        pts = [(float(p[0]), float(p[1])) for p in pts_raw]
        arc_len = sum(math.hypot(pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1]) for k in range(len(pts) - 1))
        # Midpoint along arc length
        cx, cy = pts[len(pts) // 2]
        if arc_len > 1e-6:
            half_s = 0.5 * arc_len
            acc = 0.0
            for k in range(len(pts) - 1):
                seg = math.hypot(pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])
                if acc + seg >= half_s and seg > 1e-9:
                    u = (half_s - acc) / seg
                    cx = pts[k][0] + u * (pts[k + 1][0] - pts[k][0])
                    cy = pts[k][1] + u * (pts[k + 1][1] - pts[k][1])
                    break
                acc += seg
        bend_deg = float(fr.get("endpoint_bend_deg")) if fr.get("endpoint_bend_deg") is not None else float(
            sw_mod._compute_centerline_endpoint_bend_deg(pts)
        )
        f_id = fr.get("frame_index")
        if f_id is None:
            f_id = fr.get("frame_index_0based", idx)
        records.append({
            "f": int(f_id),
            "time_ms": int(fr.get("time_ms", 0)),
            "arc_len": arc_len,
            "cx": cx,
            "cy": cy,
            "bend_deg": bend_deg,
        })

    if not records:
        return {
            "suspect_frames": [],
            "suspect_frame_indices": [],
            "zoom_audit_cmd": None,
            "stats": {"frame_count": 0},
        }

    n = len(records)
    med_arc, _ = _robust_median_and_mad([r["arc_len"] for r in records])
    arc_ratios = [(r["arc_len"] / med_arc) if med_arc > 1e-6 else 1.0 for r in records]
    arc_devs = [abs(ar - 1.0) for ar in arc_ratios]
    med_arc_dev, mad_arc_dev = _robust_median_and_mad(arc_devs)
    med_bend, mad_bend = _robust_median_and_mad([r["bend_deg"] for r in records])

    # Bilateral linear-trend residual: a clean frame agrees with at least one side's
    # local linear extrapolation (left or right), eliminating 1-frame spike bleeding onto neighbors,
    # whereas an actual 1-frame or 2-frame jump disagrees with BOTH sides simultaneously.
    steps = [
        math.hypot(records[i + 1]["cx"] - records[i]["cx"], records[i + 1]["cy"] - records[i]["cy"])
        for i in range(n - 1)
    ]
    med_step, _ = _robust_median_and_mad(steps) if steps else (0.0, 0.0)
    med_vx, _ = _robust_median_and_mad([records[i + 1]["cx"] - records[i]["cx"] for i in range(n - 1)]) if n >= 2 else (0.0, 0.0)
    med_vy, _ = _robust_median_and_mad([records[i + 1]["cy"] - records[i]["cy"] for i in range(n - 1)]) if n >= 2 else (0.0, 0.0)
    delta_centers: list[float] = [0.0] * n
    for i in range(n):
        preds: list[tuple[float, float]] = []
        if i >= 2:
            preds.append((
                2.0 * records[i - 1]["cx"] - records[i - 2]["cx"],
                2.0 * records[i - 1]["cy"] - records[i - 2]["cy"],
            ))
        if i + 2 < n:
            preds.append((
                2.0 * records[i + 1]["cx"] - records[i + 2]["cx"],
                2.0 * records[i + 1]["cy"] - records[i + 2]["cy"],
            ))
        if i == 1 and n >= 5:
            # Guard i=1 against spikes near the start using shot-median velocity anchored at frame 0
            preds.append((records[0]["cx"] + med_vx, records[0]["cy"] + med_vy))
        elif i == n - 2 and n >= 5:
            # Guard i=n-2 against spikes near the end using shot-median velocity anchored at last frame
            preds.append((records[n - 1]["cx"] - med_vx, records[n - 1]["cy"] - med_vy))
        if preds:
            delta_centers[i] = min(
                math.hypot(records[i]["cx"] - px, records[i]["cy"] - py)
                for px, py in preds
            )
        elif 0 < i < n - 1:
            mx = 0.5 * (records[i - 1]["cx"] + records[i + 1]["cx"])
            my = 0.5 * (records[i - 1]["cy"] + records[i + 1]["cy"])
            delta_centers[i] = math.hypot(records[i]["cx"] - mx, records[i]["cy"] - my)
        elif n >= 3:
            adj = 1 if i == 0 else n - 2
            step_i = math.hypot(records[i]["cx"] - records[adj]["cx"], records[i]["cy"] - records[adj]["cy"])
            delta_centers[i] = max(0.0, step_i - med_step)

    interior_dc = [delta_centers[i] for i in range(1, n - 1)] if n >= 3 else delta_centers
    med_dc, mad_dc = _robust_median_and_mad(interior_dc)

    dc_thresh = min(85.0, max(35.0, med_dc + max(25.0, 4.0 * mad_dc)))
    if n < 5:
        dc_thresh = max(dc_thresh, 85.0)
    arc_dev_thresh = min(0.35, max(0.22, med_arc_dev + max(0.18, 4.0 * mad_arc_dev)))
    bend_robust_thresh = med_bend + max(15.0, 3.5 * mad_bend)

    suspects: list[dict[str, Any]] = []
    for i, r in enumerate(records):
        reasons: list[str] = []
        bend = r["bend_deg"]
        if bend > 35.0 or (n >= 5 and bend > 25.0 and bend > bend_robust_thresh):
            reasons.append(f"endpoint_bend_{int(round(bend))}deg")

        dc = delta_centers[i]
        if dc > dc_thresh:
            reasons.append(f"center_jump_{int(round(dc))}px")

        ar = arc_ratios[i]
        adev = arc_devs[i]
        if adev > arc_dev_thresh or ar < 0.65 or ar > 1.38:
            reasons.append(f"arc_jump_{ar:.2f}x")

        if reasons:
            suspects.append({
                "f": r["f"],
                "why": ",".join(reasons),
            })

    suspect_ids = [s["f"] for s in suspects]
    zoom_cmd = None
    if suspect_ids:
        ass_arg = str(output_ass) if output_ass else "<candidate.ass>"
        roi_str = "X,Y,W,H"
        if isinstance(roi, str) and roi.strip():
            roi_str = roi.strip()
        elif isinstance(roi, (list, tuple)) and len(roi) == 4:
            roi_str = ",".join(str(int(round(float(v)))) for v in roi)
        f_csv = ",".join(str(fid) for fid in suspect_ids[:20])
        zoom_cmd = (
            f"python3 scripts/visual_evidence.py preview-burn {ass_arg} {video_hint} "
            f"--audit-frames {f_csv} --roi {roi_str} --zoom 2 --crop-out qa_suspect_zoom2x.png --force --compact"
        )

    return {
        "suspect_frames": suspects,
        "suspect_frame_indices": suspect_ids,
        "zoom_audit_cmd": zoom_cmd,
        "stats": {
            "frame_count": n,
            "median_arc_px": round(med_arc, 2),
            "median_endpoint_bend_deg": round(med_bend, 2),
            "median_center_delta_px": round(med_dc, 2),
            "mad_center_delta_px": round(mad_dc, 2),
            "mad_arc_dev": round(mad_arc_dev, 4),
        },
    }


def _recommend_surface_strategy(
    metrics: dict[str, Any],
    *,
    surface_hint: str | None = None,
    roi: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Deterministic Stage-0 surface routing table from surface hint + image/motion signals."""
    hint = (surface_hint or "auto").strip().lower()
    flat_cel = float(metrics.get("flat_cel_ratio", 0.0) or 0.0)
    tex = float(metrics.get("texture_density", 0.0) or 0.0)
    med_motion = float(metrics.get("median_motion_px", 0.0) or 0.0)
    max_motion = float(metrics.get("max_motion_px", 0.0) or 0.0)
    nonrigid = float(metrics.get("nonrigid_residual_px", 0.0) or 0.0)
    bright_cloth = float(metrics.get("bright_cloth_ratio", 0.0) or 0.0)
    cloth_ar = float(metrics.get("bright_cloth_aspect_ratio", 0.0) or 0.0)
    cadence_med = float(metrics.get("detected_cadence_median", 1.0) or 1.0)
    cadence_rec = max(1, min(4, int(round(cadence_med))))
    roi_str = (
        f"{int(round(roi[0]))},{int(round(roi[1]))},{int(round(roi[2]))},{int(round(roi[3]))}"
        if roi and len(roi) == 4
        else "X,Y,W,H"
    )
    low_tex_cel = (flat_cel >= 0.65) or (tex > 0.0 and tex < 0.04)
    rationale: list[str] = []

    if hint in ("flat", "planar", "wall", "board", "screen"):
        tier = "planar_3d"
        backend = "local_cpu"
        pipeline = ["motion_track.py --model homography", "motion_studio.py quad-to-ass3d"]
        shading = "none"
        cmd = f"python3 scripts/motion_track.py --frames-dir <frames> --roi {roi_str} --model homography --output track.json --compact"
        rationale.append("Planar 4-corner perspective surface; native ASS \\frx/\\fry/\\fax is lightest and sharpest.")
    elif hint in ("cylinder", "bottle", "can", "cup", "mug", "sleeve", "pipe", "arm"):
        tier = "cylindrical_3d"
        backend = "local_cpu"
        pipeline = ["surface_warp.py project (surface=cylinder, refit_bezier=true)"]
        shading = "cel-shadow" if low_tex_cel else "lambert_oklab"
        cmd = "python3 scripts/surface_warp.py project spec_cylinder.json --output-ass candidate.ass --compact"
        rationale.append("Parametric cylinder projection preserves d=312.5 perspective and limb culling.")
    elif hint in ("sphere", "ball", "helmet", "balloon", "cheek", "dome"):
        tier = "spherical_3d"
        backend = "local_cpu"
        pipeline = ["surface_warp.py project (surface=sphere, refit_bezier=true)"]
        shading = "cel-shadow" if low_tex_cel else "lambert_oklab"
        cmd = "python3 scripts/surface_warp.py project spec_sphere.json --output-ass candidate.ass --compact"
        rationale.append("Parametric 2-axis sphere/ellipsoid projection with limb alpha fade.")
    elif hint in ("ribbon", "banner", "towel", "scarf", "flag", "sash") or (
        hint == "auto"
        and bright_cloth >= 0.08
        and bright_cloth <= 0.72
        and nonrigid >= 2.0
        and (cloth_ar <= 0.0 or cloth_ar >= 2.0)
    ):
        tier = "ribbon_fbf"
        use_source_text = bright_cloth < 0.04 and hint != "auto"
        mask_flag = "--mask-mode source-text" if use_source_text else "--mask-mode auto"
        backend = "matanyone_colab" if (low_tex_cel and max_motion >= 30.0) else "local_cpu"
        pipeline = [
            f"surface_warp.py auto-ribbon ({mask_flag}, --extract-mode medial, --distortion-heatmap)",
            "surface_warp.py project (surface=ribbon_fbf, refit_bezier=true)",
        ]
        shading = "cel-shadow" if low_tex_cel else "strip"
        cmd = (
            f"python3 scripts/surface_warp.py auto-ribbon --frames-dir <frames> --roi {roi_str} "
            f"{mask_flag} --extract-mode medial --cols 24 --qa-sheet qa.png --distortion-heatmap --output auto_ribbon.json --compact"
        )
        rationale.append("Ribbon/banner geometry detected; arc-length medial spine + height regularization avoids letter ballooning.")
        if use_source_text:
            rationale.append("Low bright-cloth ratio -> use `--mask-mode source-text` (or MatAnyone/SAM2 `--mask-dir`).")
    elif hint in ("3d", "armor", "face", "terrain", "depth", "complex3d", "sculpture"):
        tier = "depth_mesh"
        backend = "moge2_colab"
        pipeline = [
            "colab_workers/surface_depth_worker.py --backend moge2 --temporal-stabilize global_roi",
            "surface_warp.py project (surface=depth_mesh, uv_mode=geodesic, refit_bezier=true)",
        ]
        shading = "cel-shadow" if low_tex_cel else "lambert_oklab"
        cmd = (
            f"python3 scripts/colab_workers/surface_depth_worker.py --backend moge2 --frames-dir <frames> "
            f"--roi {roi_str} --grid 12x8 --temporal-stabilize global_roi --out-json surface_depth.json --compact"
        )
        rationale.append("Complex 3D geometry benefits from MoGe-2 (auto-FOV + metric 3D points) + geodesic 3D UV + depth-jump culling.")
    elif hint in ("cloth", "shirt", "fabric", "curtain", "skin", "nonrigid") or nonrigid >= 3.0 or max_motion >= 22.0:
        severe = hint in ("cloth", "shirt", "fabric", "curtain") or nonrigid >= 4.0 or max_motion >= 28.0
        tier = "severe_nonrigid" if severe else "mild_nonrigid"
        if low_tex_cel and (max_motion >= 18.0 or nonrigid >= 3.0):
            backend = "alltracker_colab"
            rationale.append("Flat cel-shaded region with large/non-rigid motion -> local PyrLK will drift; prefer Colab AllTracker/CoTracker3.")
        elif max_motion >= 32.0:
            backend = "cotracker3_colab"
            rationale.append("Large inter-frame motion -> prefer Colab CoTracker3/AllTracker for long-range occlusion stability.")
        else:
            backend = "local_cpu"
            rationale.append("Moderate motion/texture -> local CPU `mesh-track --arap-iters 6` is fast and self-contained.")
        adhere_mode = "delaunay" if severe else "mls_rigid"
        pipeline = [
            (
                "colab_workers/mesh_track_roto_worker.py --task mesh-track --tracker-backend alltracker"
                if backend == "alltracker_colab"
                else (
                    "colab_workers/mesh_track_roto_worker.py --task mesh-track --tracker-backend cotracker3"
                    if backend == "cotracker3_colab"
                    else f"surface_warp.py mesh-track --backend auto --arap-iters 6 --cadence {cadence_rec} --qa-sheet mesh_qa.png"
                )
            ),
            f"surface_warp.py adhere (mode={adhere_mode}, refit_bezier=true)",
        ]
        shading = "cel-shadow" if low_tex_cel else "strip"
        if backend == "local_cpu":
            cmd = (
                f"python3 scripts/surface_warp.py mesh-track --frames-dir <frames> --roi {roi_str} "
                f"--grid 6x6 --backend auto --arap-iters 6 --cadence {cadence_rec} --qa-sheet mesh_qa.png --output mesh_track.json --compact"
            )
        else:
            tb = "alltracker" if backend == "alltracker_colab" else "cotracker3"
            cmd = (
                f"python3 scripts/colab_workers/mesh_track_roto_worker.py --task mesh-track --tracker-backend {tb} "
                f"--frames-dir <frames> --roi {roi_str} --grid 6x6 --out-dir mesh_out/ --compact"
            )
    else:
        tier = "mild_nonrigid" if med_motion >= 2.0 else "planar_3d"
        backend = "local_cpu"
        shading = "cel-shadow" if low_tex_cel else "none"
        if tier == "planar_3d":
            pipeline = ["motion_track.py --model homography", "motion_studio.py quad-to-ass3d"]
            cmd = f"python3 scripts/motion_track.py --frames-dir <frames> --roi {roi_str} --model homography --output track.json --compact"
            rationale.append("Low non-rigid residual -> start with planar homography; escalate to mesh-track if curvature appears.")
        else:
            pipeline = [
                f"surface_warp.py mesh-track --backend auto --arap-iters 6 --cadence {cadence_rec}",
                "surface_warp.py adhere (mode=mls_rigid, refit_bezier=true)",
            ]
            cmd = (
                f"python3 scripts/surface_warp.py mesh-track --frames-dir <frames> --roi {roi_str} "
                f"--grid 6x6 --backend auto --arap-iters 6 --cadence {cadence_rec} --output mesh_track.json --compact"
            )
            rationale.append("Mild non-rigid motion -> `mesh-track` with ARAP regularization + `mls_rigid` + Bézier refit.")

    if shading == "cel-shadow":
        rationale.append("Flat anime cel shading detected -> prefer `shade-fbf --mode cel-shadow` over smooth gradient strips.")

    return {
        "tier": tier,
        "recommended_backend": backend,
        "recommended_cadence": cadence_rec,
        "shading_recommendation": shading,
        "recommended_pipeline": pipeline,
        "command_template": cmd,
        "rationale": rationale,
    }


def run_diagnose_surface(
    *,
    frames_dir: str | Path | None = None,
    frames_json: str | Path | None = None,
    roi: str | Sequence[float] | None = None,
    frame_range: tuple[int, int] | None = None,
    surface_hint: str | None = None,
    fps: float = 24000.0 / 1001.0,
    max_samples: int = 9,
    out_json: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Stage-0 surface diagnostic: inspect texture, cel flatness, cadence, and motion to route pipeline."""
    roi_parsed = list(_parse_roi(roi)) if roi is not None else None
    records: list[dict[str, Any]] = []
    source_manifest = frames_json if frames_json is not None else frames_dir
    if source_manifest is not None:
        records = _load_frame_records(source_manifest, fps=fps)
        if frame_range is not None:
            r0, r1 = int(frame_range[0]), int(frame_range[1])
            records = [r for r in records if r0 <= int(r["frame_index"]) <= r1]
            if not records:
                raise ValueError(f"No frames matched inclusive range [{r0}..{r1}]")

    metrics: dict[str, Any] = {
        "frame_count": len(records),
    }
    pixel_status = "UNKNOWN"
    missing_deps: list[str] = []

    if records:
        has_cv2 = importlib.util.find_spec("cv2") is not None
        has_np = importlib.util.find_spec("numpy") is not None
        if not has_cv2:
            missing_deps.append("cv2")
        if not has_np:
            missing_deps.append("numpy")
        if has_cv2 and has_np:
            cv2 = _cv2()
            np = _numpy()
            first = cv2.imread(records[0]["file"])
            if first is None:
                raise ValueError(f"Failed to read frame image: {records[0]['file']}")
            img_h, img_w = first.shape[:2]
            if roi_parsed is not None:
                rx = max(0, min(img_w - 2, int(round(roi_parsed[0]))))
                ry = max(0, min(img_h - 2, int(round(roi_parsed[1]))))
                rw = max(2, min(img_w - rx, int(round(roi_parsed[2]))))
                rh = max(2, min(img_h - ry, int(round(roi_parsed[3]))))
            else:
                rx, ry, rw, rh = 0, 0, img_w, img_h
            roi_xywh = (rx, ry, rw, rh)
            roi_parsed = [float(rx), float(ry), float(rw), float(rh)]

            # Cadence probe over up to 48 frames
            cad_step = max(1, len(records) // 48)
            cad_recs = records[::cad_step]
            grays_cad = []
            for rec in cad_recs:
                g = cv2.imread(rec["file"], cv2.IMREAD_GRAYSCALE)
                if g is not None:
                    grays_cad.append(g[ry:ry + rh, rx:rx + rw])
            if len(grays_cad) >= 2:
                uniq_pos, _ = _detect_cadence_unique_indices(grays_cad, diff_thresh=2.5)
                holds = [
                    (uniq_pos[k + 1] - uniq_pos[k]) if (k + 1 < len(uniq_pos)) else (len(grays_cad) - uniq_pos[k])
                    for k in range(len(uniq_pos))
                ]
                metrics["detected_cadence_median"] = round(float(np.median(holds)) * cad_step, 2) if holds else 1.0
                metrics["unique_sample_ratio"] = round(len(uniq_pos) / float(len(grays_cad)), 4)

            # Evenly sample up to `max_samples` frames for texture, cel flatness, cloth ratio & flow
            n_samp = max(1, min(int(max_samples), len(records)))
            samp_idx = sorted(set(int(round(i * (len(records) - 1) / max(1, n_samp - 1))) for i in range(n_samp)))
            tex_vals: list[float] = []
            flat_vals: list[float] = []
            cloth_vals: list[float] = []
            cloth_ar_vals: list[float] = []
            samp_grays: list[Any] = []
            for si in samp_idx:
                bgr = cv2.imread(records[si]["file"])
                if bgr is None:
                    continue
                sub = bgr[ry:ry + rh, rx:rx + rw]
                gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
                samp_grays.append(gray)
                gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
                gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
                gmag = np.hypot(gx, gy)
                flat_vals.append(float(np.mean(gmag < 12.0)))
                edges = cv2.Canny(gray, 50, 150)
                tex_vals.append(float(np.mean(edges > 0)))
                cm_d, c_diag = _extract_bright_cloth_mask(bgr, roi_xywh)
                cloth_vals.append(float(c_diag.get("fill_ratio", 0.0)))
                if int(cm_d.sum()) >= 80:
                    cnts_d, _ = cv2.findContours(cm_d, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    if cnts_d:
                        lg_d = max(cnts_d, key=cv2.contourArea)
                        (_, _), (rw_m, rh_m), _ = cv2.minAreaRect(lg_d)
                        if min(rw_m, rh_m) >= 2.0:
                            cloth_ar_vals.append(float(max(rw_m, rh_m) / min(rw_m, rh_m)))

            motion_meds: list[float] = []
            motion_maxs: list[float] = []
            nonrigid_res: list[float] = []
            for k in range(len(samp_grays) - 1):
                g0, g1 = samp_grays[k], samp_grays[k + 1]
                flow = cv2.calcOpticalFlowFarneback(g0, g1, None, 0.5, 3, 15, 3, 5, 1.2, 0)
                mag = np.hypot(flow[..., 0], flow[..., 1])
                motion_meds.append(float(np.median(mag)))
                motion_maxs.append(float(np.percentile(mag, 95.0)))
                # Non-rigid residual: deviation from best-fit linear (affine) flow field inside ROI
                ys_g, xs_g = np.mgrid[0:rh:max(1, rh // 12), 0:rw:max(1, rw // 12)]
                fx_s = flow[ys_g, xs_g, 0].ravel()
                fy_s = flow[ys_g, xs_g, 1].ravel()
                A_lin = np.column_stack([xs_g.ravel().astype(float), ys_g.ravel().astype(float), np.ones(fx_s.size)])
                if A_lin.shape[0] >= 4:
                    cx_f, *_ = np.linalg.lstsq(A_lin, fx_s, rcond=None)
                    cy_f, *_ = np.linalg.lstsq(A_lin, fy_s, rcond=None)
                    res_m = np.hypot(fx_s - A_lin @ cx_f, fy_s - A_lin @ cy_f)
                    nonrigid_res.append(float(np.percentile(res_m, 90.0)))

            metrics.update({
                "image_size": [img_w, img_h],
                "roi": [rx, ry, rw, rh],
                "sampled_frames": len(samp_grays),
                "texture_density": round(float(np.mean(tex_vals)), 4) if tex_vals else 0.0,
                "flat_cel_ratio": round(float(np.mean(flat_vals)), 4) if flat_vals else 0.0,
                "bright_cloth_ratio": round(float(np.mean(cloth_vals)), 4) if cloth_vals else 0.0,
                "bright_cloth_aspect_ratio": round(float(np.median(cloth_ar_vals)), 3) if cloth_ar_vals else 0.0,
                "median_motion_px": round(float(np.median(motion_meds)), 3) if motion_meds else 0.0,
                "max_motion_px": round(float(max(motion_maxs)), 3) if motion_maxs else 0.0,
                "nonrigid_residual_px": round(float(np.median(nonrigid_res)), 3) if nonrigid_res else 0.0,
            })
            pixel_status = "PASS"

    routing = _recommend_surface_strategy(metrics, surface_hint=surface_hint, roi=roi_parsed)
    doc: dict[str, Any] = {
        "schema": "ass-studio.surface-diagnose.v1",
        "pixel_analysis_status": pixel_status,
        "surface_hint": surface_hint or "auto",
        "roi": roi_parsed,
        "metrics": metrics,
        "routing": routing,
    }
    if missing_deps:
        doc["missing_deps"] = missing_deps
    if out_json:
        out_p = _preflight_write(out_json, [frames_json], force=force)
        out_p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        doc["output"] = str(out_p)
    return doc


if __name__ == "__main__":
    import sys as _sys
    print(json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "surface_warp_diagnose.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/surface_warp.py diagnose --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
