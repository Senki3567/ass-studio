#!/usr/bin/env python3
"""Stage-0 Subject Discovery (SoM Proposals), Depth-Order Gating & Safe-Zones.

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

from object_clip_temporal import _IMAGE_EXTS, _compute_dis_flow, _cv2_np  # noqa: E402


def _clamp_roi(roi: Sequence[int] | None, w: int, h: int) -> tuple[int, int, int, int]:
    from object_clip import _clamp_roi as _impl
    return _impl(roi, w, h)


# ---------------------------------------------------------------------------
# Stage-0 Subject Discovery (SoM Proposals), Depth-Order Gating & Safe-Zones
# ---------------------------------------------------------------------------

_SOM_PALETTE = [
    (255, 72, 64),
    (0, 224, 176),
    (255, 196, 0),
    (80, 176, 255),
    (224, 96, 255),
    (120, 240, 80),
    (255, 136, 48),
    (140, 160, 255),
]


def _box_overlap_ratio(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    """Return intersection / area(box_a) for [x, y, w, h] boxes."""
    ax0, ay0, aw, ah = [float(v) for v in box_a]
    bx0, by0, bw, bh = [float(v) for v in box_b]
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax0 + aw, bx0 + bw), min(ay0 + ah, by0 + bh)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    return (iw * ih) / max(1e-9, aw * ah)


try:
    from occlusion_clip import _box_iou_xywh  # shared single source of truth
except Exception:  # pragma: no cover - standalone fallback
    def _box_iou_xywh(box_a: Sequence[float], box_b: Sequence[float]) -> float:
        ax0, ay0, aw, ah = [float(v) for v in box_a]
        bx0, by0, bw, bh = [float(v) for v in box_b]
        ix0, iy0 = max(ax0, bx0), max(ay0, by0)
        ix1, iy1 = min(ax0 + aw, bx0 + bw), min(ay0 + ah, by0 + bh)
        iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
        inter = iw * ih
        if inter <= 0.0:
            return 0.0
        return inter / max(1e-9, aw * ah + bw * bh - inter)


def resolve_proposal_selection(
    proposals_doc: dict[str, Any],
    select_ids: Sequence[str],
) -> dict[str, Any]:
    """Pure-Python resolver: convert selected SoM mark IDs (e.g. ['M1','M3']) to ROI + pos/neg seed points."""
    wanted = {str(s).strip().upper() for s in select_ids if str(s).strip()}
    if not wanted:
        raise ValueError("--select must specify at least one proposal ID (e.g. M1 or M1,M2)")
    all_props = list(proposals_doc.get("proposals", []))
    by_id = {str(p.get("id", "")).strip().upper(): p for p in all_props}
    missing = sorted(wanted - set(by_id.keys()))
    if missing:
        raise ValueError(f"Unknown proposal IDs in --select: {missing}; available={sorted(by_id.keys())}")

    selected = [by_id[k] for k in sorted(wanted)]
    unselected = [p for k, p in by_id.items() if k not in wanted]

    x0 = min(int(p["bbox"][0]) for p in selected)
    y0 = min(int(p["bbox"][1]) for p in selected)
    x1 = max(int(p["bbox"][0]) + int(p["bbox"][2]) for p in selected)
    y1 = max(int(p["bbox"][1]) + int(p["bbox"][3]) for p in selected)
    union_roi = (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    pos_pts = [(float(p["centroid"][0]), float(p["centroid"][1])) for p in selected]
    # Add negative seeds only from non-overlapping unselected marks outside all selected boxes
    neg_pts: list[tuple[float, float]] = []
    for up in unselected:
        ux, uy = float(up["centroid"][0]), float(up["centroid"][1])
        inside_any = any(
            int(sp["bbox"][0]) <= ux <= int(sp["bbox"][0]) + int(sp["bbox"][2])
            and int(sp["bbox"][1]) <= uy <= int(sp["bbox"][1]) + int(sp["bbox"][3])
            for sp in selected
        )
        if not inside_any:
            neg_pts.append((ux, uy))

    return {
        "selected_ids": sorted(wanted),
        "roi": union_roi,
        "points": pos_pts,
        "neg_points": neg_pts,
        "ref_frame": int(proposals_doc.get("ref_frame", 0)),
    }


def run_discover(
    frames_dir: str | Path,
    out_dir: str | Path,
    *,
    sign_roi: tuple[int, int, int, int] | None = None,
    ref_frame: int | None = None,
    model_path: str | Path | None = None,
    arch: str = "auto",
    detector_models: Sequence[str | Path] = (),
    min_area: float = 144.0,
    max_proposals: int = 16,
    ruler_grid: int = 100,
    fps: float = 24000.0 / 1001.0,
    force: bool = False,
) -> dict[str, Any]:
    """Stage-0 Subject Discovery: auto-propose subjects/parts, export SoM marks & annotated grounding PNG."""
    cv2, np = _cv2_np()
    from motion_track import discover_frames

    out_p = Path(out_dir).resolve()
    if out_p.exists() and any(out_p.iterdir()) and not force:
        raise ValueError(f"Discovery output dir not empty: {out_p} (pass --force to overwrite)")
    out_p.mkdir(parents=True, exist_ok=True)

    records = discover_frames(frames_dir, fallback_fps=fps)
    if not records:
        raise ValueError("No frames found for discovery")

    # Load frames lazily for reference selection (subsample up to 24 frames if long clip)
    n = len(records)
    sample_step = max(1, n // 24)
    sample_idxs = list(range(0, n, sample_step))
    sample_imgs = []
    for idx in sample_idxs:
        im = cv2.imread(str(records[idx]["file"]), cv2.IMREAD_COLOR)
        if im is None:
            raise ValueError(f"Could not decode frame: {records[idx]['file']}")
        sample_imgs.append(im)
    h, w = sample_imgs[0].shape[:2]

    # Pick ref_frame automatically as peak-activity frame inside sign_roi (or whole frame)
    if ref_frame is None:
        if len(sample_imgs) >= 2:
            med_bg = np.median(np.stack(sample_imgs, axis=0), axis=0).astype(np.float32)
            rx, ry, rw, rh = _clamp_roi(sign_roi, w, h) if sign_roi is not None else (0, 0, w, h)
            best_i = 0
            best_score = -1.0
            for k, im in enumerate(sample_imgs):
                diff = np.linalg.norm(im[ry:ry + rh, rx:rx + rw].astype(np.float32) - med_bg[ry:ry + rh, rx:rx + rw], axis=2)
                sc = float(diff.mean())
                if sc > best_score:
                    best_score = sc
                    best_i = k
            chosen_ref = sample_idxs[best_i]
        else:
            chosen_ref = 0
    else:
        chosen_ref = max(0, min(n - 1, int(ref_frame)))

    ref_bgr = cv2.imread(str(records[chosen_ref]["file"]), cv2.IMREAD_COLOR)
    if ref_bgr is None:
        raise ValueError(f"Could not decode ref frame: {records[chosen_ref]['file']}")

    raw_props: list[dict[str, Any]] = []
    sources_used: list[str] = []

    # 1. Optional DeepGHS anime ONNX part detectors (person / head / face / hand)
    for dm in detector_models:
        dm_p = Path(dm)
        if not dm_p.is_file():
            continue
        try:
            from occlusion_clip import detect_anime_parts_onnx
            dets = detect_anime_parts_onnx(ref_bgr, dm_p)
            sources_used.append(f"detector:{dm_p.name}")
            for d in dets:
                bx, by, bw, bh = [int(v) for v in d["bbox"]]
                if bw * bh < float(min_area):
                    continue
                raw_props.append({
                    "label": str(d.get("label", "subject")),
                    "source": f"onnx_detector:{dm_p.stem}",
                    "score": float(d.get("score", 0.8)),
                    "priority": 3,
                    "bbox": [bx, by, bw, bh],
                    "centroid": [round(bx + bw * 0.5, 2), round(by + bh * 0.5, 2)],
                    "area_px": int(bw * bh),
                })
        except ImportError:
            pass

    # 2. Optional BiRefNet-ToonOut / ISNetIS ONNX foreground mask proposals
    if model_path and Path(model_path).is_file():
        try:
            import onnxruntime as ort  # type: ignore[import-not-found]
            from occlusion_clip import detect_model_arch, segment_frame_onnx
            sess = ort.InferenceSession(str(Path(model_path).resolve()), providers=["CPUExecutionProvider"])
            resolved_arch = detect_model_arch(model_path, arch=arch, session=sess)
            fg_m = segment_frame_onnx(ref_bgr, sess, arch=resolved_arch, threshold=0.5, model_path=model_path)
            sources_used.append(f"onnx_seg:{resolved_arch}")
            n_lbl, _, stats, cents = cv2.connectedComponentsWithStats((fg_m > 127).astype(np.uint8), connectivity=8)
            for lbl in range(1, n_lbl):
                area = int(stats[lbl, cv2.CC_STAT_AREA])
                if area < float(min_area):
                    continue
                bx = int(stats[lbl, cv2.CC_STAT_LEFT])
                by = int(stats[lbl, cv2.CC_STAT_TOP])
                bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
                bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
                raw_props.append({
                    "label": "fg_subject",
                    "source": f"onnx_seg:{resolved_arch}",
                    "score": 0.9,
                    "priority": 2,
                    "bbox": [bx, by, bw, bh],
                    "centroid": [round(float(cents[lbl][0]), 2), round(float(cents[lbl][1]), 2)],
                    "area_px": area,
                })
        except ImportError:
            pass

    # 3. Motion-blob proposals (temporal median clean-plate diff across sampled frames)
    if len(sample_imgs) >= 2:
        med_bg = np.median(np.stack(sample_imgs, axis=0), axis=0).astype(np.float32)
        diff = np.linalg.norm(ref_bgr.astype(np.float32) - med_bg, axis=2)
        thr = max(18.0, float(np.percentile(diff, 88)))
        m_blob = (diff >= thr).astype(np.uint8) * 255
        k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        m_blob = cv2.morphologyEx(m_blob, cv2.MORPH_CLOSE, k_close)
        m_blob = cv2.morphologyEx(m_blob, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        n_lbl, _, stats, cents = cv2.connectedComponentsWithStats((m_blob > 127).astype(np.uint8), connectivity=8)
        sources_used.append("motion_blobs")
        for lbl in range(1, n_lbl):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            if area < float(min_area) or area > int(0.85 * w * h):
                continue
            bx = int(stats[lbl, cv2.CC_STAT_LEFT])
            by = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            raw_props.append({
                "label": "motion_subject",
                "source": "motion_blobs",
                "score": round(min(0.95, 0.55 + 0.4 * (area / max(1.0, 0.25 * w * h))), 4),
                "priority": 1,
                "bbox": [bx, by, bw, bh],
                "centroid": [round(float(cents[lbl][0]), 2), round(float(cents[lbl][1]), 2)],
                "area_px": area,
            })

    # 4. Border-contrast LAB saliency fallback (handles static / single-frame discovery)
    if len(raw_props) < 3:
        lab = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2Lab).astype(np.float32)
        border_px = np.concatenate([lab[0, :, :], lab[-1, :, :], lab[:, 0, :], lab[:, -1, :]], axis=0)
        bg_med = np.median(border_px, axis=0)
        sal = np.linalg.norm(lab - bg_med, axis=2)
        thr_s = max(18.0, float(np.percentile(sal, 85)))
        s_blob = (sal >= thr_s).astype(np.uint8) * 255
        s_blob = cv2.morphologyEx(s_blob, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        n_lbl, _, stats, cents = cv2.connectedComponentsWithStats((s_blob > 127).astype(np.uint8), connectivity=8)
        sources_used.append("lab_saliency")
        for lbl in range(1, n_lbl):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            if area < float(min_area) or area > int(0.85 * w * h):
                continue
            bx = int(stats[lbl, cv2.CC_STAT_LEFT])
            by = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            raw_props.append({
                "label": "salient_region",
                "source": "lab_saliency",
                "score": round(min(0.85, 0.45 + 0.35 * (area / max(1.0, 0.25 * w * h))), 4),
                "priority": 0,
                "bbox": [bx, by, bw, bh],
                "centroid": [round(float(cents[lbl][0]), 2), round(float(cents[lbl][1]), 2)],
                "area_px": area,
            })

    # Deduplicate overlapping proposals keeping higher priority / score
    raw_props.sort(key=lambda p: (int(p["priority"]), float(p["score"]), int(p["area_px"])), reverse=True)
    dedup: list[dict[str, Any]] = []
    for cand in raw_props:
        if any(_box_iou_xywh(cand["bbox"], prev["bbox"]) > 0.72 and cand["label"] == prev["label"] for prev in dedup):
            continue
        if sign_roi is not None:
            ov_sign = _box_overlap_ratio(sign_roi, cand["bbox"])
            ov_cand = _box_overlap_ratio(cand["bbox"], sign_roi)
            cand["sign_roi_overlap"] = round(max(ov_sign, ov_cand), 4)
        else:
            cand["sign_roi_overlap"] = 0.0
        dedup.append(cand)

    # Rank: proposals overlapping sign_roi first, then priority & score
    dedup.sort(
        key=lambda p: (1 if p["sign_roi_overlap"] > 0.01 else 0, float(p["sign_roi_overlap"]), int(p["priority"]), float(p["score"])),
        reverse=True,
    )
    dedup = dedup[: max(1, int(max_proposals))]

    proposals: list[dict[str, Any]] = []
    som_marks: list[dict[str, Any]] = []
    for idx, item in enumerate(dedup):
        mid = f"M{idx + 1}"
        col = _SOM_PALETTE[idx % len(_SOM_PALETTE)]
        bx, by, bw, bh = item["bbox"]
        cx, cy = item["centroid"]
        prop_entry = {
            "id": mid,
            "label": item["label"],
            "source": item["source"],
            "score": item["score"],
            "bbox": [bx, by, bw, bh],
            "centroid": [cx, cy],
            "area_px": item["area_px"],
            "sign_roi_overlap": item["sign_roi_overlap"],
            "color_rgb": list(col),
            "segment_hint": f"--proposals {out_p / 'proposals.json'} --select {mid}",
            "colab_roto_hint": f"--ref-frame {chosen_ref} --box {bx},{by},{bw},{bh} --points {int(round(cx))},{int(round(cy))}",
        }
        proposals.append(prop_entry)
        som_marks.append({
            "id": f"{mid}:{item['label']}",
            "x": float(bx),
            "y": float(by),
            "w": float(bw),
            "h": float(bh),
            "color": list(col),
        })

    # Render clean annotated Set-of-Mark discovery sheet with dedicated top header bar
    header_h = 28
    canvas = np.full((h + header_h, w, 3), (22, 26, 34), dtype=np.uint8)
    vis = ref_bgr.copy()
    step = max(32, int(ruler_grid))
    for gx in range(step, w, step):
        cv2.line(vis, (gx, 0), (gx, h - 1), (90, 120, 110), 1)
        cv2.putText(vis, str(gx), (gx + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (180, 235, 220), 1, cv2.LINE_AA)
    for gy in range(step, h, step):
        cv2.line(vis, (0, gy), (w - 1, gy), (90, 120, 110), 1)
        cv2.putText(vis, str(gy), (2, gy + 11), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (180, 235, 220), 1, cv2.LINE_AA)
    if sign_roi is not None:
        sx, sy, sw, sh = _clamp_roi(sign_roi, w, h)
        cv2.rectangle(vis, (sx, sy), (sx + sw, sy + sh), (255, 220, 0), 2)
        cv2.putText(vis, "SIGN_ROI", (sx + 3, max(14, sy - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 235, 100), 1, cv2.LINE_AA)
    for prop in proposals:
        bx, by, bw, bh = prop["bbox"]
        cx, cy = int(round(prop["centroid"][0])), int(round(prop["centroid"][1]))
        r_c, g_c, b_c = prop["color_rgb"]
        bgr_c = (b_c, g_c, r_c)
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), bgr_c, 2)
        cv2.circle(vis, (cx, cy), 4, bgr_c, -1)
        badge = f"{prop['id']} {prop['label']}"
        ty = max(16, by - 4)
        (tw, th_t), _ = cv2.getTextSize(badge, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        cv2.rectangle(vis, (bx, max(0, ty - th_t - 4)), (min(w - 1, bx + tw + 6), min(h - 1, ty + 2)), (18, 20, 28), -1)
        cv2.putText(vis, badge, (bx + 3, ty - 1), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)

    hdr_text = f"DISCOVER ref=f{chosen_ref} | {w}x{h} | proposals={len(proposals)} | sources={','.join(sources_used)}"
    cv2.putText(canvas, hdr_text, (10, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (235, 245, 255), 1, cv2.LINE_AA)
    canvas[header_h:, :] = vis
    som_png = out_p / "discovery_som.png"
    cv2.imwrite(str(som_png), canvas)

    som_json = out_p / "som_marks.json"
    som_json.write_text(json.dumps({"marks": som_marks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    payload = {
        "schema": "ass-studio.subject-proposals.v1",
        "frames_dir": str(Path(frames_dir).resolve()),
        "ref_frame": int(chosen_ref),
        "ref_frame_file": str(records[chosen_ref]["file"]),
        "video_size": [int(w), int(h)],
        "sign_roi": list(sign_roi) if sign_roi is not None else None,
        "sources_used": sources_used,
        "proposal_count": len(proposals),
        "proposals": proposals,
        "som_marks_json": str(som_json),
        "discovery_som_png": str(som_png),
    }
    props_json = out_p / "proposals.json"
    props_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    payload["proposals_json"] = str(props_json)
    return payload


def evaluate_depth_order_gate(
    subject_mask,
    sign_roi: tuple[int, int, int, int],
    *,
    depth_map=None,
    prev_bgr=None,
    cur_bgr=None,
    depth_margin: float = 0.03,
    depth_higher_is_closer: bool = True,
    gate_mode: str = "auto",
) -> dict[str, Any]:
    """Decide whether segmented subject is IN FRONT OF sign (foreground -> clip) or BEHIND sign (background -> skip).

    Supports:
    - `depth`: compares median normalized depth in `(subject ∩ sign_roi)` vs `(sign_roi \\ subject)`.
    - `flow`: local CPU fallback checking optical-flow discontinuity between subject and sign background.
    - `off`: always passes as foreground.
    """
    mode = str(gate_mode or "off").lower()
    if mode == "off":
        return {"is_foreground": True, "method": "off", "confidence": 1.0, "delta": None}

    cv2, np = _cv2_np()
    h, w = subject_mask.shape[:2]
    sx, sy, sw, sh = _clamp_roi(sign_roi, w, h)
    subj_in = (subject_mask[sy:sy + sh, sx:sx + sw] > 127)
    bg_in = ~subj_in
    n_subj = int(subj_in.sum())
    n_bg = int(bg_in.sum())
    if n_subj < 12:
        return {"is_foreground": False, "method": mode, "confidence": 1.0, "delta": 0.0, "reason": "no_sign_overlap"}
    if n_bg < 12:
        return {"is_foreground": True, "method": mode, "confidence": 0.5, "delta": None, "reason": "full_sign_covered"}

    if mode in ("depth", "auto") and depth_map is not None:
        dm = depth_map.astype(np.float32)
        if dm.shape[:2] != (h, w):
            dm = cv2.resize(dm, (w, h), interpolation=cv2.INTER_LINEAR)
        # Normalize depth map to [0, 1] robustly across frame (fallback to min/max if flat)
        d_lo, d_hi = float(np.percentile(dm, 2)), float(np.percentile(dm, 98))
        if d_hi - d_lo < 1e-4:
            d_lo, d_hi = float(dm.min()), float(dm.max())
        denom = max(1e-6, d_hi - d_lo)
        dm_norm = np.clip((dm - d_lo) / denom, 0.0, 1.0)
        roi_d = dm_norm[sy:sy + sh, sx:sx + sw]
        subj_med = float(np.median(roi_d[subj_in]))
        bg_med = float(np.median(roi_d[bg_in]))
        # Positive `delta` always means subject is CLOSER than sign background
        delta = (subj_med - bg_med) if depth_higher_is_closer else (bg_med - subj_med)
        is_fg = bool(delta >= -abs(float(depth_margin)))
        # High confidence when |delta| exceeds margin clearly
        conf = round(min(1.0, abs(delta) / max(1e-4, float(depth_margin) * 2.0)), 4)
        return {
            "is_foreground": is_fg,
            "method": "depth",
            "depth_higher_is_closer": bool(depth_higher_is_closer),
            "subject_depth_med": round(subj_med, 4),
            "sign_bg_depth_med": round(bg_med, 4),
            "delta": round(delta, 4),
            "confidence": conf,
        }

    if mode in ("flow", "auto") and prev_bgr is not None and cur_bgr is not None:
        g0 = cv2.cvtColor(prev_bgr[sy:sy + sh, sx:sx + sw], cv2.COLOR_BGR2GRAY)
        g1 = cv2.cvtColor(cur_bgr[sy:sy + sh, sx:sx + sw], cv2.COLOR_BGR2GRAY)
        flow = _compute_dis_flow(g0, g1)
        f_subj = flow[subj_in]
        f_bg = flow[bg_in]
        med_s = np.median(f_subj, axis=0)
        med_b = np.median(f_bg, axis=0)
        rel_motion = float(np.linalg.norm(med_s - med_b))
        # Boundary motion discontinuity: pixels inside subject boundary move differently from sign
        # Note: flow-only cannot prove behind-sign unless subject is strictly static with background moving over it.
        is_fg = True
        if rel_motion > 1.2:
            # Check gradient correlation on sign vs subject: if bg has stronger parallax than subject, may be behind
            mag_s = float(np.linalg.norm(med_s))
            mag_b = float(np.linalg.norm(med_b))
            if mag_b > 2.5 and mag_s < 0.35 * mag_b:
                is_fg = False
        return {
            "is_foreground": is_fg,
            "method": "flow",
            "rel_motion_px": round(rel_motion, 3),
            "delta": round(rel_motion, 3),
            "confidence": round(min(1.0, rel_motion / 3.0), 4),
        }

    return {"is_foreground": True, "method": "passthrough", "confidence": 0.0, "delta": None}


def _load_depth_maps_for_frames(
    depth_dir: str | Path,
    records: Sequence[dict[str, Any]],
    *,
    depth_convention: str = "auto",
) -> tuple[dict[int, Any], bool]:
    """Load per-frame depth arrays from a `surface_depth_worker.py` output dir or PNG/NPY directory."""
    cv2, np = _cv2_np()
    ddir = Path(depth_dir).resolve()
    higher_is_closer = True
    manifest_p = ddir / "depth_manifest.json"
    frame_files: dict[int, Path] = {}
    if manifest_p.is_file():
        mdoc = json.loads(manifest_p.read_text(encoding="utf-8"))
        backend_name = str(mdoc.get("backend", "")).lower()
        if "moge" in backend_name or "metric" in str(mdoc.get("depth_convention", "")).lower():
            higher_is_closer = False
        for item in mdoc.get("frames", []):
            fi = int(item.get("frame_index_0based", item.get("frame_index", 0)))
            dp = item.get("depth_npy") or item.get("depth_png") or item.get("file")
            if dp:
                p = Path(dp)
                if not p.is_absolute():
                    p = (ddir / p).resolve()
                if p.is_file():
                    frame_files[fi] = p
    if not frame_files and ddir.is_dir():
        cands = sorted(p for p in ddir.iterdir() if p.is_file() and p.suffix.lower() in ({".npy"} | _IMAGE_EXTS))
        for idx, rec in enumerate(records):
            if idx < len(cands):
                frame_files[int(rec["frame_index_0based"])] = cands[idx]

    if depth_convention == "disparity":
        higher_is_closer = True
    elif depth_convention == "metric":
        higher_is_closer = False

    loaded: dict[int, Any] = {}
    for fi, fp in frame_files.items():
        if fp.suffix.lower() == ".npy":
            loaded[fi] = np.load(str(fp))
        else:
            im = cv2.imread(str(fp), cv2.IMREAD_UNCHANGED)
            if im is not None:
                loaded[fi] = im[:, :, 0] if im.ndim == 3 else im
    return loaded, higher_is_closer


def evaluate_subject_quality_gate(
    frames: Sequence[dict[str, Any]],
    play_res: Sequence[int],
    *,
    max_vertices: int = 240,
    vector_backend: str = "opencv",
    sign_roi: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Pure-Python Subject Quality Gate (`PASS` | `WARN` | `FAIL`) with actionable agent hints."""
    prx, pry = int(play_res[0]), int(play_res[1])
    active_flags = [bool(f.get("active")) for f in frames]
    verts = [int(f.get("vertex_count", 0)) for f in frames if f.get("active")]
    entry_frames: list[int] = []
    exit_frames: list[int] = []
    mid_ious: list[float] = []
    low_iou_frames: list[int] = []
    area_jitters: list[float] = []
    vertex_over_budget: list[int] = []
    gated_bg_frames: list[int] = []

    for i, f in enumerate(frames):
        fi = int(f["frame_index_0based"])
        if f.get("gated_by_depth_order"):
            gated_bg_frames.append(fi)
        if i > 0 and not active_flags[i - 1] and active_flags[i]:
            entry_frames.append(fi)
        if i > 0 and active_flags[i - 1] and not active_flags[i]:
            exit_frames.append(fi)
        if active_flags[i] and int(f.get("vertex_count", 0)) > int(max_vertices) > 0:
            vertex_over_budget.append(fi)
        if active_flags[i] and i > 0 and active_flags[i - 1]:
            if f.get("iou_prev") is not None:
                val = float(f["iou_prev"])
                mid_ious.append(val)
                if val < 0.30:
                    low_iou_frames.append(fi)
            a_prev = max(1, int(frames[i - 1].get("area_px", 0)))
            a_cur = max(1, int(f.get("area_px", 0)))
            area_jitters.append(abs(a_cur - a_prev) / float(max(a_prev, a_cur)))

    empty_spikes: list[int] = []
    for i in range(1, len(frames) - 1):
        if active_flags[i - 1] and not active_flags[i] and active_flags[i + 1]:
            empty_spikes.append(int(frames[i]["frame_index_0based"]))

    # Cubic Bezier control handles legitimately overshoot frame borders near edge contours.
    vb = str(vector_backend or "opencv").lower()
    oob_margin = max(64.0, 0.06 * max(prx, pry)) if vb in ("bezier", "auto") else 2.0
    oob_frames: list[int] = []
    for f in frames:
        bb = f.get("bbox")
        if bb and (bb[0] < -oob_margin or bb[1] < -oob_margin or bb[2] > prx + oob_margin or bb[3] > pry + oob_margin):
            oob_frames.append(int(f["frame_index_0based"]))

    verts_sorted = sorted(verts)
    ious_sorted = sorted(mid_ious)
    jit_sorted = sorted(area_jitters)
    p95_verts = verts_sorted[int(0.95 * (len(verts_sorted) - 1))] if verts_sorted else 0
    p05_iou = ious_sorted[int(0.05 * (len(ious_sorted) - 1))] if ious_sorted else None
    p95_jitter = jit_sorted[int(0.95 * (len(jit_sorted) - 1))] if jit_sorted else 0.0

    warnings: list[str] = []
    agent_hints: list[str] = []
    hard_fail = False

    active_total = sum(1 for a in active_flags if a)
    if len(frames) > 0 and active_total == 0:
        hard_fail = True
        warnings.append(f"empty_mask_sequence: 0 active frames out of {len(frames)}")
        agent_hints.append("Mask was empty on every frame; check --ref-frame, --clean-plate, --points, or --color-tol.")

    roi_flood_frames: list[int] = []
    if sign_roi is not None and len(sign_roi) == 4:
        s_area = max(1.0, float(sign_roi[2]) * float(sign_roi[3]))
        for f in frames:
            if f.get("active") and float(f.get("area_px", 0)) / s_area >= 0.90:
                roi_flood_frames.append(int(f["frame_index_0based"]))
        if active_total > 0 and len(roi_flood_frames) >= max(1, int(0.5 * active_total)):
            warnings.append(
                f"roi_flood_suspected: {len(roi_flood_frames)}/{active_total} active frames fill >=90% of sign_roi"
            )
            agent_hints.append("Mask flooded sign_roi; add --neg-points, tighten --color-tol, or switch to backend=diff/birefnet.")

    if oob_frames:
        hard_fail = True
        warnings.append(f"oob_frames: {oob_frames} (mask bbox outside PlayRes {prx}x{pry})")
        agent_hints.append("Re-run segment with matching --play-res or --ass so contours stay inside PlayRes.")
    if empty_spikes:
        warnings.append(f"empty_spike_frames: {empty_spikes} (1-frame dropout between active frames)")
        agent_hints.append("Enable --temporal-window 3 (flow-warped) or --cadence-dedup to heal 1-frame mask dropouts.")
    if low_iou_frames:
        warnings.append(f"low_mid_span_iou: min={ious_sorted[0]:.4f} < 0.30 at frames {low_iou_frames}")
        agent_hints.append("Tracking jumped mid-span; consider --track-cc, --neg-points, or Colab GPU SAM 2.1/SAMURAI roto.")
    if p95_jitter > 0.35 and len(area_jitters) >= 3:
        warnings.append(f"high_area_jitter: p95={p95_jitter:.3f} > 0.35")
        agent_hints.append("Mask silhouette is boiling; enable --cadence-dedup, --vector-backend bezier --p-scale 2, or MatAnyone 2.")
    if vertex_over_budget:
        warnings.append(f"vertex_budget_exceeded: {len(vertex_over_budget)} frames > {max_vertices} vertices")
        agent_hints.append("Use --vector-backend bezier with --sign-roi adaptive simplification or increase --epsilon.")

    status = "FAIL" if hard_fail else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "entry_frames": entry_frames,
        "exit_frames": exit_frames,
        "empty_spike_frames": empty_spikes,
        "low_iou_frames": low_iou_frames,
        "oob_frames": oob_frames,
        "roi_flood_frames": roi_flood_frames,
        "vertex_over_budget_frames": vertex_over_budget,
        "gated_background_frames": gated_bg_frames,
        "iou_prev_min": round(ious_sorted[0], 4) if ious_sorted else None,
        "iou_prev_p05": round(p05_iou, 4) if p05_iou is not None else None,
        "area_jitter_p95": round(p95_jitter, 4),
        "vertex_count_p95": int(p95_verts),
        "vertex_count_max": max(verts_sorted) if verts_sorted else 0,
        "warnings": warnings,
        "agent_hints": agent_hints,
    }


def compute_safe_zones(
    proposals_doc: dict[str, Any],
    *,
    protect_labels: Sequence[str] = ("face", "head", "mouth", "eye", "hand", "fg_subject", "person"),
    margin_px: int = 16,
    check_box: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Pure-Python safe-zone calculator to avoid placing signs/dialogue over character faces or active subjects."""
    w, h = [int(v) for v in proposals_doc.get("video_size", [1920, 1080])]
    wanted = {str(lbl).strip().lower() for lbl in protect_labels if str(lbl).strip()}
    protected_boxes: list[dict[str, Any]] = []
    for prop in proposals_doc.get("proposals", []):
        lbl = str(prop.get("label", "")).strip().lower()
        if wanted and lbl not in wanted:
            continue
        bx, by, bw, bh = [int(v) for v in prop["bbox"]]
        px0 = max(0, bx - int(margin_px))
        py0 = max(0, by - int(margin_px))
        px1 = min(w, bx + bw + int(margin_px))
        py1 = min(h, by + bh + int(margin_px))
        protected_boxes.append({
            "id": prop.get("id"),
            "label": lbl,
            "raw_bbox": [bx, by, bw, bh],
            "padded_bbox": [px0, py0, max(1, px1 - px0), max(1, py1 - py0)],
        })

    # Compute largest unobstructed full-width top/bottom and full-height left/right margins
    if protected_boxes:
        min_x = min(b["padded_bbox"][0] for b in protected_boxes)
        min_y = min(b["padded_bbox"][1] for b in protected_boxes)
        max_x = max(b["padded_bbox"][0] + b["padded_bbox"][2] for b in protected_boxes)
        max_y = max(b["padded_bbox"][1] + b["padded_bbox"][3] for b in protected_boxes)
    else:
        min_x, min_y, max_x, max_y = w, h, 0, 0

    bands = {
        "top_strip": [0, 0, w, max(0, min_y)],
        "bottom_strip": [0, min(h, max_y), w, max(0, h - max_y)],
        "left_strip": [0, 0, max(0, min_x), h],
        "right_strip": [min(w, max_x), 0, max(0, w - max_x), h],
    }
    best_band = max(bands.items(), key=lambda kv: kv[1][2] * kv[1][3])[0]

    collision_report = None
    if check_box is not None and len(check_box) == 4:
        cb = [float(v) for v in check_box]
        hits = []
        for pb in protected_boxes:
            ov = _box_overlap_ratio(cb, pb["padded_bbox"])
            if ov > 0.0:
                hits.append({"id": pb["id"], "label": pb["label"], "overlap_ratio": round(ov, 4), "bbox": pb["padded_bbox"]})
        collision_report = {
            "candidate_box": [int(round(v)) for v in cb],
            "collides": bool(hits),
            "hit_count": len(hits),
            "hits": hits,
        }

    return {
        "schema": "ass-studio.subject-safe-zones.v1",
        "video_size": [w, h],
        "margin_px": int(margin_px),
        "protected_count": len(protected_boxes),
        "protected_regions": protected_boxes,
        "clear_strips": bands,
        "recommended_strip": best_band,
        "check_box_result": collision_report,
    }


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "object_clip_perception.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/object_clip.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
