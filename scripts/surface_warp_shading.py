#!/usr/bin/env python3
"""Unified OKLab cloth/skin fold shading and anime cel-shadow module.

Consolidates single-frame `generate_fold_shading` (used by `motion_studio.py`)
and multi-frame `generate_fold_shading_fbf` / `_generate_cel_shadow_frame`
(used by `surface_warp.py`) into one shared implementation backed by `_common`.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import _common  # noqa: E402
from surface_warp_core import (  # noqa: E402
    SURFACE_GROUP_KEY,
    _cv2,
    _fmt_num,
    _format_ass_alpha,
    _format_ass_bgr,
    _format_ass_time,
    _numpy,
    _parse_roi,
    _pil_image,
    _points_bbox_roi,
    _resolve_actor,
    _resolve_frame_schedule,
    _sanitize_slug,
)


def _shade_oklab_rgb(base_rgb: Sequence[float], gain: float) -> list[int]:
    L, a, b = _common.rgb_to_oklab(base_rgb[0], base_rgb[1], base_rgb[2])
    return list(_common.oklab_to_rgb(max(0.0, min(1.0, L * float(gain))), a, b))


def generate_fold_shading(spec: dict[str, Any]) -> dict[str, Any]:
    """Estimate underlying cloth/skin fold illumination and emit ASS strip or shadow-layer lines."""
    np = _numpy()
    Image = _pil_image()
    frame_path = Path(spec["frame_png"]).resolve()
    if not frame_path.is_file():
        raise ValueError(f"frame_png does not exist: {frame_path}")

    with Image.open(frame_path) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
    h_img, w_img = rgb.shape[:2]
    roi = spec.get("roi") or [0, 0, w_img, h_img]
    rx, ry, rw, rh = [int(round(float(v))) for v in roi]
    rx0 = max(0, min(w_img - 1, rx))
    ry0 = max(0, min(h_img - 1, ry))
    rx1 = max(rx0 + 1, min(w_img, rx + rw))
    ry1 = max(ry0 + 1, min(h_img, ry + rh))

    patch = rgb[ry0:ry1, rx0:rx1].copy()
    inpaint_method = "none"
    if spec.get("text_mask_png"):
        mp = Path(spec["text_mask_png"]).resolve()
        with Image.open(mp) as mim:
            mask_full = np.asarray(mim.convert("L"))
        mask_roi = (mask_full[ry0:ry1, rx0:rx1] > 127).astype("uint8") * 255
        if mask_roi.any():
            try:
                import cv2  # type: ignore
                patch = cv2.inpaint(patch.astype("uint8"), mask_roi, 3, cv2.INPAINT_TELEA).astype(np.float32)
                inpaint_method = "cv2_telea"
            except ImportError:
                inpaint_method = "raw_no_cv2"

    luma = 0.2126 * patch[:, :, 0] + 0.7152 * patch[:, :, 1] + 0.0722 * patch[:, :, 2]
    ref_luma = float(spec.get("ref_luma") or max(1.0, float(np.percentile(luma, 75))))
    min_gain = float(spec.get("min_gain", 0.55))
    max_gain = float(spec.get("max_gain", 1.15))
    rel = np.clip(luma / max(1.0, ref_luma), min_gain, max_gain)

    mode = str(spec.get("mode", "strip")).lower()
    style = spec.get("style", "Default")
    layer = int(spec.get("layer", 0))
    t0 = int(spec.get("start_ms", 0))
    t1 = int(spec.get("end_ms", 1000))
    blur = float(spec.get("blur", 1.2))
    text = spec.get("text", "")
    prefix_tags = spec.get("prefix_tags", "")

    if mode == "strip":
        axis = str(spec.get("axis", "x")).lower()
        bands = max(1, int(spec.get("bands", 8)))
        base_rgb = [float(c) for c in spec.get("base_color_rgb", [240, 240, 240])]
        base_lab = _common.rgb_to_oklab(base_rgb[0], base_rgb[1], base_rgb[2])
        coalesce_de = float(spec.get("coalesce_delta_e", 0.015))

        raw_strips = []
        span = (rx1 - rx0) if axis == "x" else (ry1 - ry0)
        for b_idx in range(bands):
            s0 = int(round(b_idx * span / bands))
            s1 = int(round((b_idx + 1) * span / bands))
            if s1 <= s0:
                continue
            sub = rel[:, s0:s1] if axis == "x" else rel[s0:s1, :]
            gain = float(np.mean(sub))
            mod_lab = (max(0.0, min(1.0, base_lab[0] * gain)), base_lab[1], base_lab[2])
            mod_rgb = _common.oklab_to_rgb(mod_lab[0], mod_lab[1], mod_lab[2])
            box = [rx0 + s0, ry0, rx0 + s1, ry1] if axis == "x" else [rx0, ry0 + s0, rx1, ry0 + s1]
            raw_strips.append({"box": box, "gain": gain, "lab": mod_lab, "rgb": mod_rgb})

        merged = []
        for st in raw_strips:
            if merged and coalesce_de > 0:
                prev = merged[-1]
                de = math.sqrt(sum((a - b) ** 2 for a, b in zip(prev["lab"], st["lab"])))
                if de < coalesce_de:
                    if axis == "x":
                        prev["box"][2] = st["box"][2]
                    else:
                        prev["box"][3] = st["box"][3]
                    continue
            merged.append(st)

        lines = []
        strips_out = []
        for st in merged:
            bx0, by0, bx1, by1 = st["box"]
            bgr = _format_ass_bgr(st["rgb"])
            line = (
                f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},{style},fold-strip,0,0,0,,"
                f"{{\\1c{bgr}\\blur{blur:.2f}\\clip({bx0},{by0},{bx1},{by1}){prefix_tags}}}{text}"
            )
            lines.append(line)
            strips_out.append({"box": st["box"], "gain": round(st["gain"], 4), "bgr": bgr})
        return {
            "schema": "ass-studio.fold-shading.v1",
            "mode": "strip",
            "inpaint_method": inpaint_method,
            "strip_count": len(lines),
            "strips": strips_out,
            "lines": lines,
        }

    if mode == "shadow-layer":
        thresh = float(spec.get("shadow_threshold", 0.88))
        shadow_mask = (rel < thresh).astype("uint8") * 255
        shadow_drawings = []
        if shadow_mask.any():
            try:
                import cv2  # type: ignore
                contours, _ = cv2.findContours(shadow_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                for cnt in contours:
                    if cv2.contourArea(cnt) < 4.0:
                        continue
                    approx = cv2.approxPolyDP(cnt, 1.5, True)
                    pts = approx.reshape(-1, 2)
                    if len(pts) < 3:
                        continue
                    cmds_str = f"m {int(pts[0][0] + rx0)} {int(pts[0][1] + ry0)} l " + " ".join(
                        f"{int(p[0] + rx0)} {int(p[1] + ry0)}" for p in pts[1:]
                    ) + " c"
                    shadow_drawings.append(cmds_str)
            except ImportError:
                ys, xs = np.where(shadow_mask > 0)
                sx0, sy0 = int(xs.min()) + rx0, int(ys.min()) + ry0
                sx1, sy1 = int(xs.max()) + rx0 + 1, int(ys.max()) + ry0 + 1
                shadow_drawings.append(f"m {sx0} {sy0} l {sx1} {sy0} {sx1} {sy1} {sx0} {sy1} c")

        combined_shadow = " ".join(shadow_drawings)
        clipped_drawing = combined_shadow
        boolean_used = False
        bool_warnings = []
        if combined_shadow and spec.get("warped_drawing"):
            try:
                import shape_ops
                res_bool = shape_ops.boolean_op(
                    spec["warped_drawing"],
                    combined_shadow,
                    "intersection",
                    fallback_raster=True,
                )
                if res_bool.get("drawing"):
                    clipped_drawing = res_bool["drawing"]
                    boolean_used = True
                else:
                    bool_warnings.append("boolean_intersection_empty_output")
            except (ImportError, ValueError, RuntimeError) as exc:
                bool_warnings.append(f"boolean_intersection_failed: {exc}")

        shadow_alpha = int(spec.get("shadow_alpha", 128))
        shadow_rgb = spec.get("shadow_rgb", [0, 0, 0])
        shadow_bgr = _format_ass_bgr(shadow_rgb)
        alpha_tag = _format_ass_alpha(shadow_alpha)
        lines = []
        if clipped_drawing:
            lines.append(
                f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},{style},fold-shadow,0,0,0,,"
                f"{{\\an7\\pos(0,0)\\1c{shadow_bgr}\\1a{alpha_tag}\\bord0\\shad0\\blur{blur:.2f}\\p1{prefix_tags}}}{clipped_drawing}{{\\p0}}"
            )
        return {
            "schema": "ass-studio.fold-shading.v1",
            "mode": "shadow-layer",
            "inpaint_method": inpaint_method,
            "shadow_contours": len(shadow_drawings),
            "boolean_intersected": boolean_used,
            "warnings": bool_warnings,
            "drawing": clipped_drawing,
            "lines": lines,
        }

    raise ValueError(f"Unsupported fold-shading mode: {mode!r} (expected 'strip' or 'shadow-layer')")


def _resolve_cel_shadow_params(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize canonical `cel_*` schema keys and legacy aliases for `shade-fbf --mode cel-shadow`."""
    cel_levels = max(2, min(3, int(spec.get("cel_levels", 2))))
    if spec.get("cel_shadow_opacity") is not None:
        opacity = max(0.0, min(1.0, float(spec["cel_shadow_opacity"])))
        shadow_alpha = (1.0 - opacity) * 255.0
    elif spec.get("shadow_alpha") is not None:
        shadow_alpha = max(0.0, min(255.0, float(spec["shadow_alpha"])))
    else:
        shadow_alpha = (1.0 - 0.38) * 255.0
    blur = float(spec.get("cel_blur", spec.get("blur", 0.6)))
    min_area_px = int(spec.get("cel_min_area", spec.get("min_area_px", 24)))
    approx_eps = float(spec.get("cel_contour_epsilon", spec.get("approx_eps", 1.5)))
    return {
        "cel_levels": cel_levels,
        "shadow_alpha": round(shadow_alpha, 3),
        "blur": blur,
        "min_area_px": min_area_px,
        "approx_eps": approx_eps,
    }


def _generate_cel_shadow_frame(
    frame_png: str | Path,
    *,
    roi: Sequence[float] | None,
    start_ms: int,
    end_ms: int,
    actor: str,
    style: str = "Default",
    layer: int = 1,
    cel_levels: int = 2,
    base_color_rgb: Sequence[float] | None = None,
    shadow_alpha: float = 110.0,
    blur: float = 0.4,
    min_area_px: int = 24,
    approx_eps: float = 2.0,
    warped_drawing: str | None = None,
    prefix_tags: str = "",
) -> dict[str, Any]:
    """Extract discrete 2- or 3-level anime cel-shadow bands inside ROI (hard-edge OKLab tones)."""
    cv2 = _cv2()
    np = _numpy()
    img = cv2.imread(str(frame_png))
    if img is None:
        raise ValueError(f"Failed to read frame for cel-shadow: {frame_png}")
    ih, iw = img.shape[:2]
    if roi is not None:
        rx_f, ry_f, rw_f, rh_f = _parse_roi(roi)
        rx = max(0, min(iw - 2, int(round(rx_f))))
        ry = max(0, min(ih - 2, int(round(ry_f))))
        rw = max(2, min(iw - rx, int(round(rw_f))))
        rh = max(2, min(ih - ry, int(round(rh_f))))
    else:
        rx, ry, rw, rh = 0, 0, iw, ih

    sub_bgr = img[ry:ry + rh, rx:rx + rw]
    y_lum = (
        0.0722 * sub_bgr[:, :, 0].astype(np.float32)
        + 0.7152 * sub_bgr[:, :, 1].astype(np.float32)
        + 0.2126 * sub_bgr[:, :, 2].astype(np.float32)
    ) / 255.0
    y_clean = cv2.medianBlur((y_lum * 255.0).astype(np.uint8), 3).astype(np.float32) / 255.0
    k = max(2, min(3, int(cel_levels)))

    flat = y_clean.reshape(-1)
    qs = np.linspace(0.15, 0.85, k)
    centers = np.quantile(flat, qs).astype(np.float64)
    for _ in range(12):
        dists = np.abs(flat[:, None] - centers[None, :])
        labels_1d = np.argmin(dists, axis=1)
        new_c = centers.copy()
        for ci in range(k):
            pts_c = flat[labels_1d == ci]
            if pts_c.size > 0:
                new_c[ci] = float(np.mean(pts_c))
        if np.max(np.abs(new_c - centers)) < 1e-4:
            centers = new_c
            break
        centers = new_c

    order = np.argsort(centers)
    sorted_centers = centers[order]
    if float(sorted_centers[-1] - sorted_centers[0]) < 0.04:
        return {"lines": [], "levels": [round(float(v), 4) for v in sorted_centers], "band_count": 0}

    label_map = np.argmin(np.abs(y_clean[:, :, None] - sorted_centers[None, None, :]), axis=-1)
    lit_l = max(0.05, float(sorted_centers[-1]))
    lines_out: list[str] = []

    shape_ops_mod = None
    if warped_drawing:
        try:
            import shape_ops as _so  # type: ignore
            shape_ops_mod = _so
        except ImportError:
            shape_ops_mod = None

    for stack_idx, band_idx in enumerate(range(k - 2, -1, -1)):
        band_mask = (label_map <= band_idx).astype(np.uint8) * 255
        band_mask = cv2.morphologyEx(band_mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        band_mask = cv2.morphologyEx(band_mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        cnts, _ = cv2.findContours(band_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        parts: list[str] = []
        for cnt in cnts:
            if cv2.contourArea(cnt) < float(min_area_px):
                continue
            approx = cv2.approxPolyDP(cnt, float(approx_eps), True)
            if len(approx) < 3:
                continue
            pts = approx.reshape(-1, 2)
            p0 = pts[0]
            seg = [f"m {int(p0[0] + rx)} {int(p0[1] + ry)} l"]
            for p in pts[1:]:
                seg.append(f"{int(p[0] + rx)} {int(p[1] + ry)}")
            parts.append(" ".join(seg))
        if not parts:
            continue
        shadow_draw = " ".join(parts)

        final_draw = shadow_draw
        clip_tag = ""
        if warped_drawing:
            if shape_ops_mod is not None and hasattr(shape_ops_mod, "boolean_op"):
                try:
                    inter = shape_ops_mod.boolean_op(
                        warped_drawing, shadow_draw, op="intersection", fallback_raster=True
                    )
                    if inter and inter.get("empty"):
                        continue
                    if inter and inter.get("drawing"):
                        final_draw = str(inter["drawing"])
                except Exception:
                    clip_tag = f"\\clip({shadow_draw})"
                    final_draw = warped_drawing
            else:
                clip_tag = f"\\clip({shadow_draw})"
                final_draw = warped_drawing

        gain = max(0.35, min(0.95, float(sorted_centers[band_idx]) / lit_l))
        if base_color_rgb is not None:
            col_tag = f"\\1c{_format_ass_bgr(_shade_oklab_rgb(base_color_rgb, gain))}"
            alpha_tag = ""
        else:
            base_a = max(25.0, min(240.0, float(shadow_alpha)))
            alpha_val = base_a if band_idx == 0 else min(245.0, base_a + 0.35 * (255.0 - base_a))
            col_tag = "\\1c&H141010&"
            alpha_tag = f"\\alpha{_format_ass_alpha(alpha_val)}"
        blur_tag = f"\\blur{_fmt_num(blur, 2)}" if float(blur) > 0.0 else ""
        tags = f"\\an7\\pos(0,0)\\bord0\\shad0{col_tag}{alpha_tag}{blur_tag}{clip_tag}{prefix_tags}\\p1"
        line = (
            f"Dialogue: {layer + stack_idx},{_format_ass_time(start_ms)},{_format_ass_time(end_ms)},"
            f"{style},{actor},0,0,0,,{{{tags}}}{final_draw}{{\\p0}}"
        )
        lines_out.append(line)

    return {
        "lines": lines_out,
        "levels": [round(float(v), 4) for v in sorted_centers],
        "band_count": len(lines_out),
    }


def generate_fold_shading_fbf(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate multi-frame FBF fold luminance strip, shadow-layer, or quantized cel-shadow ASS lines."""
    frames = _resolve_frame_schedule(spec)
    if not any("file" in fr for fr in frames):
        if not spec.get("frames_manifest"):
            raise ValueError("shade-fbf requires 'frames_manifest' or per-frame 'file' entries")
    roi_default = spec.get("roi")
    mesh_by_frame: dict[int, dict[str, Any]] = {}
    if spec.get("mesh_track_json"):
        mt = json.loads(Path(spec["mesh_track_json"]).read_text(encoding="utf-8"))
        if roi_default is None and mt.get("roi"):
            roi_default = mt["roi"]
        for mf in mt.get("frames", []):
            mesh_by_frame[int(mf.get("frame_index", len(mesh_by_frame)))] = mf

    mode = str(spec.get("mode", "strip")).lower()
    if mode not in ("strip", "shadow-layer", "cel-shadow"):
        raise ValueError(f"Unsupported shade-fbf mode {mode!r} (choose strip, shadow-layer, or cel-shadow)")
    slug = _sanitize_slug(spec.get("slug") or spec.get("id") or "fold")
    actor_shade = _resolve_actor(spec.get("actor"), slug, role="shadow" if mode in ("shadow-layer", "cel-shadow") else "shade")

    all_lines: list[str] = []
    frame_reports: list[dict[str, Any]] = []
    warped_by_time: dict[int, str] = {}
    if isinstance(spec.get("warped_drawings_by_time"), dict):
        for k, v in spec["warped_drawings_by_time"].items():
            warped_by_time[int(k)] = str(v)

    for fr in frames:
        fp = fr.get("file")
        if not fp:
            continue
        fidx = int(fr["frame_index"])
        roi_cur = roi_default
        if fidx in mesh_by_frame and mesh_by_frame[fidx].get("dst_points"):
            vis = mesh_by_frame[fidx].get("visibility")
            pts = mesh_by_frame[fidx]["dst_points"]
            if vis and len(vis) == len(pts):
                kept = [p for p, v in zip(pts, vis) if v >= 0.5]
                if len(kept) >= 4:
                    pts = kept
            roi_cur = _points_bbox_roi(pts)

        if mode == "cel-shadow":
            cel_cfg = _resolve_cel_shadow_params(spec)
            cel_rep = _generate_cel_shadow_frame(
                fp,
                roi=roi_cur,
                start_ms=int(fr["time_ms"]),
                end_ms=int(fr["end_ms"]),
                actor=actor_shade,
                style=str(spec.get("style", "Default")),
                layer=int(spec.get("layer", 1)),
                cel_levels=cel_cfg["cel_levels"],
                base_color_rgb=spec.get("base_color_rgb"),
                shadow_alpha=cel_cfg["shadow_alpha"],
                blur=cel_cfg["blur"],
                min_area_px=cel_cfg["min_area_px"],
                approx_eps=cel_cfg["approx_eps"],
                warped_drawing=warped_by_time.get(int(fr["time_ms"])),
                prefix_tags=str(spec.get("prefix_tags", "")),
            )
            all_lines.extend(cel_rep["lines"])
            frame_reports.append({
                "frame_index": fidx,
                "time_ms": fr["time_ms"],
                "end_ms": fr["end_ms"],
                "line_count": len(cel_rep["lines"]),
                "cel_levels": cel_rep["levels"],
                "band_count": cel_rep["band_count"],
                "inpaint_method": "cel_kmeans",
            })
            continue

        sub_spec = dict(spec)
        sub_spec["frame_png"] = fp
        sub_spec["start_ms"] = fr["time_ms"]
        sub_spec["end_ms"] = fr["end_ms"]
        if roi_cur is not None:
            sub_spec["roi"] = roi_cur
        if fr["time_ms"] in warped_by_time:
            sub_spec["warped_drawing"] = warped_by_time[fr["time_ms"]]

        rep = generate_fold_shading(sub_spec)
        rewritten = []
        for ln in rep.get("lines", []):
            ln_fixed = ln.replace(",fold-strip,", f",{actor_shade},", 1).replace(",fold-shadow,", f",{actor_shade},", 1)
            rewritten.append(ln_fixed)
        all_lines.extend(rewritten)
        frame_reports.append({
            "frame_index": fidx,
            "time_ms": fr["time_ms"],
            "end_ms": fr["end_ms"],
            "line_count": len(rewritten),
            "inpaint_method": rep.get("inpaint_method", "none"),
        })

    return {
        "schema": "ass-studio.fold-shading-fbf.v1",
        "mode": mode,
        "actor": actor_shade,
        "group_key": SURFACE_GROUP_KEY,
        "frame_count": len(frame_reports),
        "event_count": len(all_lines),
        "frames": frame_reports,
        "lines": all_lines,
    }


__all__ = [
    "_shade_oklab_rgb",
    "generate_fold_shading",
    "_resolve_cel_shadow_params",
    "_generate_cel_shadow_frame",
    "generate_fold_shading_fbf",
]
