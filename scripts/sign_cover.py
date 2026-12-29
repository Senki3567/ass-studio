#!/usr/bin/env python3
"""Deterministic 1-shot sign cover-probe, background reconstruction, and static occluder snap-mask CLI.

Replaces manual `ruler-crop` coordinate/color/angle eyeballing with reproducible measurements:
  - probe       : Isolate source text strokes (LAB multi-scale black-hat/top-hat), measure bbox/
                  cover polygon/minAreaRect/quad corners, source typography & blur, and fit
                  background model (flat vs 2D OLS linear gradient vs textured).
  - reconstruct : Emit ASS cover lines (`flat`, `gradient` via DepCtrl Magic Gradient, or
                  `vector-patch` K-means layered regions clipped to cover polygon) with optional
                  inpainting / external cleanplate and VectorCraft cleanplate-crop export.
  - snap-mask   : Snap a local foreground occluder boundary inside ROI from `--seed` or `--side`,
                  apply subpixel normal recess, simplify to `<= max_vertices`, and emit ready-to-
                  paste `{\\iclip(1,m ...)}`, `{\\clip(1,m ...)}`, or plain drawing.

Pure Python 3.12 + stdlib at module load; `cv2`, `numpy`, and `PIL` are lazy-imported so
`--help` and `--schema --compact` run with zero heavy dependencies.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _common  # noqa: E402

agent_io = _common.load_agent_io()

_TIMESTAMP_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")
_VALID_SIDES = ("left", "right", "top", "bottom")
_VALID_RECON_MODES = ("auto", "flat", "gradient", "vector-patch")
_VALID_SNAP_MODES = ("iclip", "clip", "drawing")

SIGN_COVER_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "sign_cover.py",
    "subcommands": {
        "probe": {
            "required_args": ["image"],
            "optional_flags": ["--roi", "--play-res", "--pad-px", "--out-mask", "--force", "--compact", "--schema"],
            "output_schema": "ass-studio.sign-cover-probe.v1",
        },
        "reconstruct": {
            "required_args": ["image"],
            "optional_flags": [
                "--roi", "--mode", "--cleanplate", "--colors", "--seam-bord",
                "--play-res", "--start", "--end", "--style", "--layer", "--pad-px",
                "--export-cleanplate-crop", "--output", "--force", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.sign-cover-reconstruct.v1",
        },
        "snap-mask": {
            "required_args": ["image"],
            "optional_flags": [
                "--roi", "--seed", "--side", "--mode", "--recess-px",
                "--max-vertices", "--play-res", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.snap-mask.v1",
        },
    },
    "minimal_example": {
        "probe": "python3 scripts/sign_cover.py probe frame.png --roi 100,80,320,120 --play-res 1920x1080 --compact",
        "reconstruct": "python3 scripts/sign_cover.py reconstruct frame.png --roi 100,80,320,120 --mode auto --output cover.ass --compact",
        "snap-mask": "python3 scripts/sign_cover.py snap-mask frame.png --roi 100,80,200,200 --side left --mode iclip --compact",
    },
}


# ---------------------------------------------------------------------------
# Pure-stdlib helpers (validation, formatting, geometry, ASS I/O)
# ---------------------------------------------------------------------------

def _parse_ass_time_to_ms(val: str) -> float:
    s = str(val).strip()
    m = _TIMESTAMP_RE.match(s)
    if not m:
        raise ValueError(f"Invalid ASS timestamp {val!r}; expected H:MM:SS.cc")
    h, mm, ss, cs = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
    if mm >= 60 or ss >= 60:
        raise ValueError(f"Invalid ASS timestamp {val!r}; minutes/seconds must be < 60")
    return ((h * 3600 + mm * 60 + ss) * 1000.0) + cs * 10.0


def _parse_seed_xy(val: str) -> tuple[float, float]:
    parts = [t.strip() for t in str(val).split(",") if t.strip() != ""]
    if len(parts) != 2:
        raise ValueError(f"Invalid --seed {val!r}; expected x,y")
    try:
        x, y = float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise ValueError(f"Invalid --seed {val!r}; expected numeric x,y") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError(f"--seed coordinates must be finite: {val!r}")
    return (x, y)


def _validate_output_path(
    out_path: Path,
    source_paths: Sequence[Path],
    *,
    force: bool,
) -> Path:
    resolved_out = out_path.resolve()
    for src in source_paths:
        if resolved_out == src.resolve():
            raise ValueError(f"Refusing to overwrite source file in place: {out_path}")
    if out_path.exists() and not force:
        raise FileExistsError(f"Output file already exists (pass --force to overwrite): {out_path}")
    return out_path


def _resolve_play_res(play_res_arg: str | None, img_w: int, img_h: int) -> tuple[int, int]:
    if play_res_arg:
        return _common.parse_play_res(play_res_arg)
    return (int(img_w), int(img_h))


def _poly_to_ass_drawing(pts: Sequence[Sequence[float]], precision: int = 2) -> str:
    if not pts:
        return ""
    x0, y0 = pts[0][0], pts[0][1]
    tokens = ["m", _common.fmt_num(x0, precision), _common.fmt_num(y0, precision)]
    if len(pts) > 1:
        tokens.append("l")
        for pt in pts[1:]:
            tokens.append(_common.fmt_num(pt[0], precision))
            tokens.append(_common.fmt_num(pt[1], precision))
    return " ".join(tokens)


def normalize_drawing_an5(
    pts: Sequence[Sequence[float]],
    precision: int = 2,
) -> dict[str, Any]:
    """Normalize polygon vertices to `[0..w]x[0..h]` for safe `\\an5` ASS drawings."""
    if not pts:
        raise ValueError("Cannot normalize empty polygon for \\an5")
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    w = max(0.0, xmax - xmin)
    h = max(0.0, ymax - ymin)
    shifted = [[x - xmin, y - ymin] for x, y in zip(xs, ys)]
    return {
        "drawing": _poly_to_ass_drawing(shifted, precision=precision),
        "cx": round((xmin + xmax) * 0.5, 2),
        "cy": round((ymin + ymax) * 0.5, 2),
        "w": round(w, 2),
        "h": round(h, 2),
        "origin_x": round(xmin, 2),
        "origin_y": round(ymin, 2),
    }


def _scale_points(
    pts: Sequence[Sequence[float]],
    sx: float,
    sy: float,
    precision: int = 2,
) -> list[list[float]]:
    return [[round(float(p[0]) * sx, precision), round(float(p[1]) * sy, precision)] for p in pts]


def _order_quad_corners(pts: Sequence[Sequence[float]]) -> list[list[float]]:
    """Order 4 quad corners deterministically as `[TL, TR, BR, BL]`."""
    if len(pts) != 4:
        raise ValueError(f"Expected 4 corners, got {len(pts)}")
    arr = [(float(p[0]), float(p[1])) for p in pts]
    sums = [x + y for x, y in arr]
    diffs = [y - x for x, y in arr]
    tl_i = min(range(4), key=lambda i: sums[i])
    br_i = max(range(4), key=lambda i: sums[i])
    tr_i = min(range(4), key=lambda i: diffs[i])
    bl_i = max(range(4), key=lambda i: diffs[i])
    if len({tl_i, tr_i, br_i, bl_i}) == 4:
        return [[arr[tl_i][0], arr[tl_i][1]], [arr[tr_i][0], arr[tr_i][1]], [arr[br_i][0], arr[br_i][1]], [arr[bl_i][0], arr[bl_i][1]]]
    cx = sum(x for x, _ in arr) * 0.25
    cy = sum(y for _, y in arr) * 0.25
    ordered = sorted(arr, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    start = min(range(4), key=lambda i: ordered[i][0] + ordered[i][1])
    rotated = ordered[start:] + ordered[:start]
    # Ensure clockwise order (TL -> TR -> BR -> BL) in y-down image coords
    v1x, v1y = rotated[1][0] - rotated[0][0], rotated[1][1] - rotated[0][1]
    v2x, v2y = rotated[3][0] - rotated[0][0], rotated[3][1] - rotated[0][1]
    if v1x * v2y - v1y * v2x < 0:
        rotated = [rotated[0], rotated[3], rotated[2], rotated[1]]
    return [[p[0], p[1]] for p in rotated]


def _build_standalone_ass(
    lines: Sequence[str],
    play_w: int,
    play_h: int,
    style_name: str = "Default",
    title: str = "sign_cover output",
) -> str:
    header = [
        "[Script Info]",
        f"Title: {title}",
        "ScriptType: v4.00+",
        f"PlayResX: {int(play_w)}",
        f"PlayResY: {int(play_h)}",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: {style_name},Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    return "\n".join(header + list(lines)) + "\n"


def _polygon_area_signed(pts: Sequence[Sequence[float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return 0.5 * s


def _recess_polygon_subpixel(
    pts: Sequence[Sequence[float]],
    recess_px: float,
    roi_w: int,
    roi_h: int,
) -> list[list[float]]:
    """Shift interior polygon vertices inward along edge normals by `recess_px`.

    Vertices sitting on the ROI outer border stay pinned along that border axis so
    foreground masks touching frame/ROI edges do not create accidental sliver gaps.
    """
    n = len(pts)
    if n < 3 or abs(recess_px) < 1e-6:
        return [[float(p[0]), float(p[1])] for p in pts]
    area = _polygon_area_signed(pts)
    if abs(area) < 1.0:
        return [[float(p[0]), float(p[1])] for p in pts]
    # In y-down screen coords, signed area > 0 means clockwise (right-hand normal points inward).
    sign = 1.0 if area > 0 else -1.0

    edge_normals: list[tuple[float, float]] = []
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        ex, ey = x1 - x0, y1 - y0
        elen = math.hypot(ex, ey)
        if elen < 1e-6:
            edge_normals.append((0.0, 0.0))
        else:
            # Clockwise inward normal in y-down: (-ey, ex)
            nx = (-ey / elen) * sign
            ny = (ex / elen) * sign
            edge_normals.append((nx, ny))

    border_tol = 1.5
    out: list[list[float]] = []
    for i in range(n):
        x, y = float(pts[i][0]), float(pts[i][1])
        on_left = x <= border_tol
        on_right = x >= (roi_w - 1 - border_tol)
        on_top = y <= border_tol
        on_bottom = y >= (roi_h - 1 - border_tol)
        n_prev = edge_normals[(i - 1) % n]
        n_next = edge_normals[i]
        bx = n_prev[0] + n_next[0]
        by = n_prev[1] + n_next[1]
        blen = math.hypot(bx, by)
        if blen < 1e-6:
            out.append([x, y])
            continue
        ux, uy = bx / blen, by / blen
        dot = max(0.35, ux * n_next[0] + uy * n_next[1])
        step = max(-4.0, min(4.0, recess_px / dot))
        dx = 0.0 if (on_left or on_right) else ux * step
        dy = 0.0 if (on_top or on_bottom) else uy * step
        nx_val = max(0.0, min(float(roi_w), x + dx))
        ny_val = max(0.0, min(float(roi_h), y + dy))
        out.append([nx_val, ny_val])
    return out


# ---------------------------------------------------------------------------
# Heavy-dependency image I/O helpers (lazy cv2 / numpy)
# ---------------------------------------------------------------------------

def _load_bgr(image_path: Path):
    cv2, np = _common.lazy_cv2_np("sign_cover")
    p = Path(image_path)
    if not p.is_file():
        raise FileNotFoundError(f"Image not found: {p}")
    data = np.fromfile(str(p), dtype=np.uint8)
    raw = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise ValueError(f"Failed to decode image: {p}")
    if raw.ndim == 2:
        return cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    if raw.shape[2] == 4:
        return raw[:, :, :3].copy()
    return raw


def _write_png_atomic(path: Path, arr) -> Path:
    cv2, _ = _common.lazy_cv2_np("sign_cover")
    dst = Path(path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", arr)
    if not ok:
        raise RuntimeError(f"Failed to encode PNG: {dst}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(buf.tobytes())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, dst)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dst


def _bgr_median_rgb(bgr_pixels) -> tuple[float, float, float]:
    _, np = _common.lazy_cv2_np("sign_cover")
    med = np.median(bgr_pixels.astype(np.float64), axis=0)
    return (float(med[2]), float(med[1]), float(med[0]))


def _rgb_to_ass_tuple(rgb: Sequence[float]) -> str:
    return _common.format_ass_bgr(rgb[0], rgb[1], rgb[2])


def _extract_lab_stroke_masks(img_bgr, roi_xywh: tuple[int, int, int, int]):
    """Isolate exact text stroke mask & primary fill mask using LAB multi-scale morphology.

    Reuses `surface_warp_ribbon._extract_source_text_mask` for primary band isolation and
    refines exact stroke pixels (capturing multi-line text, spaced glyphs, and optional outlines).
    """
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rx, ry, rw, rh = roi_xywh
    empty = np.zeros((rh, rw), dtype=np.uint8)
    if rw < 6 or rh < 6:
        return empty, empty, empty, {
            "stroke_polarity": "unknown",
            "component_count": 0,
            "fill_ratio": 0.0,
            "empty": True,
        }

    # Reuse repo helper for coherent curved/ribbon band & initial polarity detection.
    try:
        import surface_warp_ribbon as swr
        band_mask, swr_meta = swr._extract_source_text_mask(img_bgr, roi_xywh, min_comp_area=10)
    except Exception:
        band_mask = empty.copy()
        swr_meta = {"stroke_polarity": "unknown", "component_count": 0, "fill_ratio": 0.0}

    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    lab = cv2.cvtColor(sub, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]

    max_k = max(11, min(41, int(round(min(rw, rh) * 0.45)) | 1))
    scales = sorted({k for k in (9, 15, 25, max_k) if 5 <= k <= max_k})
    bh_resp = np.zeros_like(l_ch, dtype=np.uint8)
    th_resp = np.zeros_like(l_ch, dtype=np.uint8)
    chroma_resp = np.zeros_like(l_ch, dtype=np.uint8)
    for ksz in scales:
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
    ch_score = float(np.percentile(chroma_resp, 98.5))
    max_resp = max(bh_score, th_score, ch_score)
    if max_resp < 16.0:
        return empty, empty, empty, {
            "stroke_polarity": "none",
            "component_count": 0,
            "fill_ratio": 0.0,
            "empty": True,
        }

    # Combine luminance polarity + chroma response so colored text on neutral/gradient boards pops.
    def _binarize_resp(resp_arr, min_area: int) -> tuple[Any, int]:
        if int(resp_arr.max()) < 16:
            return np.zeros((rh, rw), dtype=np.uint8), 0
        otsu_t, _ = cv2.threshold(resp_arr, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        eff_t = max(18.0, min(float(otsu_t), float(np.percentile(resp_arr, 99.5)) * 0.72))
        raw = (resp_arr >= eff_t).astype(np.uint8)
        n_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(raw, connectivity=8)
        roi_area = float(max(1, rw * rh))
        clean = np.zeros((rh, rw), dtype=np.uint8)
        kept = 0
        for lbl in range(1, n_lbl):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            if area < min_area or area > int(0.50 * roi_area):
                continue
            # Reject full-ROI rectangular frame borders (e.g., sign board outline hugging ROI edges)
            if bw > int(0.88 * rw) and bh > int(0.88 * rh):
                bbox_fill = area / max(1.0, float(bw * bh))
                if bbox_fill < 0.25:
                    continue
            clean[lbls == lbl] = 1
            kept += 1
        return clean, kept

    chroma_scaled = np.clip(chroma_resp.astype(np.float32) * 1.15, 0, 255).astype(np.uint8)
    resp_dark = np.maximum(bh_resp, chroma_scaled)
    resp_light = np.maximum(th_resp, chroma_scaled)
    min_comp = max(8, min(18, (rw * rh) // 1200))

    if bh_score >= th_score:
        primary_mask, kept_p = _binarize_resp(resp_dark, min_comp)
        opp_raw, _ = _binarize_resp(th_resp, min_comp)
        polarity = "dark_on_light"
        opp_score = th_score
    else:
        primary_mask, kept_p = _binarize_resp(resp_light, min_comp)
        opp_raw, _ = _binarize_resp(bh_resp, min_comp)
        polarity = "light_on_dark"
        opp_score = bh_score

    # Suppress isolated background edge specks far from coherent strokes when ROI is large
    # (keep all glyphs if multiple components sit in a reasonable text cluster).
    stroke_mask = primary_mask.copy()
    if int(primary_mask.sum()) > 0 and opp_score >= 28.0:
        # Include opposite-polarity outline strokes directly hugging primary strokes.
        collar = cv2.dilate(primary_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
        outline_touch = (opp_raw > 0) & (collar > 0) & (primary_mask == 0)
        if int(outline_touch.sum()) >= max(12, int(0.08 * primary_mask.sum())):
            stroke_mask = np.maximum(stroke_mask, outline_touch.astype(np.uint8))

    # Fallback to band_mask from surface_warp_ribbon if stroke extraction came up empty.
    if int(stroke_mask.sum()) == 0 and int(band_mask.sum()) > 0:
        stroke_mask = (band_mask > 0).astype(np.uint8)
        primary_mask = stroke_mask.copy()
        kept_p = int(swr_meta.get("component_count", 1))
        polarity = str(swr_meta.get("stroke_polarity", polarity))

    # Build a gentle bridged band mask if swr band is empty or smaller than multi-line strokes.
    if int(stroke_mask.sum()) > 0:
        k_close = max(5, min(25, int(round(min(rw, rh) * 0.08)) | 1))
        local_band = cv2.morphologyEx(
            stroke_mask,
            cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_close, k_close)),
        )
        if int(band_mask.sum()) < int(0.5 * stroke_mask.sum()):
            band_out = local_band
        else:
            band_out = np.maximum((band_mask > 0).astype(np.uint8), local_band)
    else:
        band_out = empty.copy()

    fill_ratio = float(stroke_mask.sum()) / float(max(1, rw * rh))
    meta = {
        "stroke_polarity": polarity,
        "component_count": kept_p,
        "fill_ratio": round(fill_ratio, 4),
        "stroke_pixels": int(stroke_mask.sum()),
        "empty": int(stroke_mask.sum()) == 0,
    }
    return primary_mask, stroke_mask, band_out, meta


def _compute_cover_geometry(
    stroke_mask,
    roi_xywh: tuple[int, int, int, int],
    img_w: int,
    img_h: int,
    pad_px: int,
    sx: float,
    sy: float,
) -> dict[str, Any]:
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rx, ry, rw, rh = roi_xywh
    ys, xs = np.where(stroke_mask > 0)
    if xs.size == 0:
        # Empty ROI fallback: return clamped ROI geometry with explicit empty flag.
        x0, y0, x1, y1 = float(rx), float(ry), float(rx + rw), float(ry + rh)
        poly_img = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        poly_play = _scale_points(poly_img, sx, sy)
        return {
            "empty": True,
            "text_bbox_img": [rx, ry, rw, rh],
            "text_bbox": [round(rx * sx, 2), round(ry * sy, 2), round(rw * sx, 2), round(rh * sy, 2)],
            "cover_bbox_img": [rx, ry, rx + rw, ry + rh],
            "cover_polygon_img": poly_img,
            "cover_polygon": poly_play,
            "cover_drawing": _poly_to_ass_drawing(poly_play),
            "min_area_rect": {
                "cx": round((rx + rw * 0.5) * sx, 2),
                "cy": round((ry + rh * 0.5) * sy, 2),
                "w": round(rw * sx, 2),
                "h": round(rh * sy, 2),
                "frz_deg": 0.0,
            },
        }

    tx0 = int(xs.min()) + rx
    ty0 = int(ys.min()) + ry
    tx1 = int(xs.max()) + 1 + rx
    ty1 = int(ys.max()) + 1 + ry
    tw = max(1, tx1 - tx0)
    th = max(1, ty1 - ty0)

    pts_img = np.column_stack((xs + rx, ys + ry)).astype(np.float32)
    rect_img = cv2.minAreaRect(pts_img)
    (rcx, rcy), (rcw, rch), r_angle = rect_img
    # Normalize angle to [-45, 45] with rcw >= rch when nearly horizontal.
    if r_angle < -45.0:
        r_angle += 90.0
        rcw, rch = rch, rcw
    elif r_angle > 45.0:
        r_angle -= 90.0
        rcw, rch = rch, rcw

    pad = max(0.0, float(pad_px))
    aabb_area = float(tw * th)
    rot_area = float(rcw * rch)
    use_rotated = (abs(r_angle) >= 2.0) and (rot_area < aabb_area * 0.96)

    if use_rotated:
        padded_rect = ((rcx, rcy), (rcw + 2.0 * pad, rch + 2.0 * pad), r_angle)
        box = cv2.boxPoints(padded_rect)
        poly_raw = [[max(0.0, min(float(img_w), float(p[0]))), max(0.0, min(float(img_h), float(p[1])))] for p in box]
        poly_img = _order_quad_corners(poly_raw)
    else:
        cx0 = max(0.0, float(tx0) - pad)
        cy0 = max(0.0, float(ty0) - pad)
        cx1 = min(float(img_w), float(tx1) + pad)
        cy1 = min(float(img_h), float(ty1) + pad)
        poly_img = [[cx0, cy0], [cx1, cy0], [cx1, cy1], [cx0, cy1]]

    cb_xs = [p[0] for p in poly_img]
    cb_ys = [p[1] for p in poly_img]
    cover_bbox_img = [
        max(0, int(math.floor(min(cb_xs)))),
        max(0, int(math.floor(min(cb_ys)))),
        min(img_w, int(math.ceil(max(cb_xs)))),
        min(img_h, int(math.ceil(max(cb_ys)))),
    ]

    poly_play = _scale_points(poly_img, sx, sy)
    pts_play = pts_img.copy()
    pts_play[:, 0] *= float(sx)
    pts_play[:, 1] *= float(sy)
    (pcx, pcy), (pw, ph), p_angle = cv2.minAreaRect(pts_play)
    if p_angle < -45.0:
        p_angle += 90.0
        pw, ph = ph, pw
    elif p_angle > 45.0:
        p_angle -= 90.0
        pw, ph = ph, pw
    # ASS \frz is counter-clockwise positive; image minAreaRect angle is clockwise positive.
    frz_deg = 0.0 if abs(p_angle) < 1.0 else round(-float(p_angle), 2)

    return {
        "empty": False,
        "text_bbox_img": [tx0, ty0, tw, th],
        "text_bbox": [round(tx0 * sx, 2), round(ty0 * sy, 2), round(tw * sx, 2), round(th * sy, 2)],
        "cover_bbox_img": cover_bbox_img,
        "cover_polygon_img": [[round(p[0], 2), round(p[1], 2)] for p in poly_img],
        "cover_polygon": poly_play,
        "cover_drawing": _poly_to_ass_drawing(poly_play),
        "min_area_rect": {
            "cx": round(float(pcx), 2),
            "cy": round(float(pcy), 2),
            "w": round(float(pw), 2),
            "h": round(float(ph), 2),
            "frz_deg": frz_deg,
        },
    }


def _fit_line_intersect(p_a, p_b) -> tuple[float, float] | None:
    """Intersect two cv2.fitLine outputs (vx, vy, x0, y0)."""
    vx1, vy1, x1, y1 = (float(p_a[0]), float(p_a[1]), float(p_a[2]), float(p_a[3]))
    vx2, vy2, x2, y2 = (float(p_b[0]), float(p_b[1]), float(p_b[2]), float(p_b[3]))
    det = vx1 * vy2 - vy1 * vx2
    if abs(det) < 1e-6:
        return None
    dx, dy = x2 - x1, y2 - y1
    t = (dx * vy2 - dy * vx2) / det
    return (x1 + t * vx1, y1 + t * vy1)


def _refine_quad_subpixel(cnt, approx_4, gray_roi):
    """Refine 4 quad corners by Huber line-fitting along each side and intersecting edges."""
    cv2, np = _common.lazy_cv2_np("sign_cover")
    pts = cnt.reshape(-1, 2).astype(np.float64)
    quad = approx_4.reshape(-1, 2).astype(np.float64)
    rh, rw = gray_roi.shape[:2]

    # Assign each contour point to its nearest quad edge segment.
    side_pts: list[list[Any]] = [[] for _ in range(4)]
    for pt in pts:
        best_s = -1
        best_d = 1e9
        for s in range(4):
            a = quad[s]
            b = quad[(s + 1) % 4]
            ab = b - a
            ab2 = float(ab[0] * ab[0] + ab[1] * ab[1])
            if ab2 < 1e-6:
                continue
            t = max(0.0, min(1.0, float(((pt[0] - a[0]) * ab[0] + (pt[1] - a[1]) * ab[1]) / ab2)))
            # Keep interior portion of edge to avoid rounded corner bias.
            if t < 0.12 or t > 0.88:
                continue
            proj = a + t * ab
            d = math.hypot(float(pt[0] - proj[0]), float(pt[1] - proj[1]))
            if d < best_d:
                best_d = d
                best_s = s
        if best_s >= 0 and best_d <= 4.0:
            side_pts[best_s].append(pt)

    if all(len(sp) >= 4 for sp in side_pts):
        lines = []
        for s in range(4):
            arr = np.asarray(side_pts[s], dtype=np.float32)
            ln = cv2.fitLine(arr, cv2.DIST_HUBER, 0, 0.01, 0.01).reshape(-1)
            lines.append(ln)
        refined = []
        ok = True
        for s in range(4):
            inter = _fit_line_intersect(lines[(s - 1) % 4], lines[s])
            if inter is None:
                ok = False
                break
            ix, iy = inter
            if math.hypot(ix - quad[s][0], iy - quad[s][1]) > 8.0:
                ok = False
                break
            ix = max(0.0, min(float(rw), ix))
            iy = max(0.0, min(float(rh), iy))
            refined.append([ix, iy])
        if ok and len(refined) == 4:
            return refined

    # Fallback: cornerSubPix if valid.
    corners = quad.reshape(-1, 1, 2).astype(np.float32)
    try:
        term = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01)
        refined_cs = cv2.cornerSubPix(gray_roi, corners.copy(), (5, 5), (-1, -1), term)
        out = []
        for i in range(4):
            ox, oy = float(refined_cs[i, 0, 0]), float(refined_cs[i, 0, 1])
            if math.hypot(ox - quad[i][0], oy - quad[i][1]) > 3.5:
                out.append([float(quad[i][0]), float(quad[i][1])])
            else:
                out.append([max(0.0, min(float(rw), ox)), max(0.0, min(float(rh), oy))])
        return out
    except cv2.error:
        return [[float(p[0]), float(p[1])] for p in quad]


def _detect_quad_corners(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    text_bbox_img: list[int] | None,
    sx: float,
    sy: float,
) -> tuple[list[list[float]] | None, Any]:
    """Detect a clear rectangular/quad sign board inside ROI, returning PlayRes corners & image mask."""
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rx, ry, rw, rh = roi_xywh
    if rw < 24 or rh < 24:
        return None, None

    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    roi_area = float(rw * rh)

    # Multi-channel edge map catches colored boards on isoluminant backgrounds.
    lab = cv2.cvtColor(sub, cv2.COLOR_BGR2LAB)
    edge_union = np.zeros((rh, rw), dtype=np.uint8)
    for ch_idx in range(3):
        ch = cv2.GaussianBlur(lab[:, :, ch_idx], (5, 5), 0)
        med = float(np.median(ch))
        lo = int(max(10.0, min(80.0, 0.45 * max(20.0, np.percentile(np.abs(ch - med), 85)))))
        hi = int(min(220.0, max(lo * 2.2, 60.0)))
        edge_union = np.maximum(edge_union, cv2.Canny(ch, lo, hi))
    gray_edges = cv2.Canny(blur, 40, 120)
    edge_union = np.maximum(edge_union, gray_edges)
    closed_edges = cv2.morphologyEx(edge_union, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

    # Candidate contours from closed edges AND Otsu-thresholded lightness/chroma deviations.
    contour_pool: list[Any] = []
    cnts_e, _ = cv2.findContours(closed_edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    contour_pool.extend(cnts_e)
    for ch_idx in (0, 1, 2):
        _, th = cv2.threshold(cv2.GaussianBlur(lab[:, :, ch_idx], (5, 5), 0), 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        cnts_t, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        contour_pool.extend(cnts_t)

    edge_dil = cv2.dilate(edge_union, np.ones((3, 3), np.uint8))
    best_score = -1.0
    best_quad_img: list[list[float]] | None = None
    best_cnt_local = None

    tx0 = ty0 = tx1 = ty1 = 0.0
    has_text = bool(text_bbox_img and text_bbox_img[2] > 0 and text_bbox_img[3] > 0)
    if has_text:
        tx0 = float(text_bbox_img[0] - rx)
        ty0 = float(text_bbox_img[1] - ry)
        tx1 = tx0 + float(text_bbox_img[2])
        ty1 = ty0 + float(text_bbox_img[3])

    min_area = max(400.0, 0.06 * roi_area)
    max_area = 0.96 * roi_area
    min_side = max(14.0, 0.06 * min(rw, rh))

    for cnt in contour_pool:
        area = float(cv2.contourArea(cnt))
        if area < min_area or area > max_area:
            continue
        peri = float(cv2.arcLength(cnt, True))
        if peri < 40.0:
            continue
        approx = None
        for eps_f in (0.02, 0.035, 0.05):
            cand = cv2.approxPolyDP(cnt, eps_f * peri, True)
            if len(cand) == 4 and cv2.isContourConvex(cand):
                approx = cand
                break
        if approx is None:
            continue
        q = approx.reshape(4, 2).astype(np.float64)
        # Reject full-ROI frame borders
        if q[:, 0].min() <= 1.0 and q[:, 0].max() >= rw - 2.0 and q[:, 1].min() <= 1.0 and q[:, 1].max() >= rh - 2.0:
            continue
        # Validate side lengths & interior angles
        sides_ok = True
        for i in range(4):
            a = q[(i - 1) % 4]
            b = q[i]
            c = q[(i + 1) % 4]
            v1, v2 = a - b, c - b
            l1, l2 = math.hypot(v1[0], v1[1]), math.hypot(v2[0], v2[1])
            if l1 < min_side or l2 < min_side:
                sides_ok = False
                break
            cos_a = max(-1.0, min(1.0, float((v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2))))
            ang = math.degrees(math.acos(cos_a))
            if ang < 35.0 or ang > 145.0:
                sides_ok = False
                break
        if not sides_ok:
            continue

        # Edge support: fraction of contour points touching actual gradient edges.
        c_pts = cnt.reshape(-1, 2)
        ys_c = np.clip(c_pts[:, 1], 0, rh - 1)
        xs_c = np.clip(c_pts[:, 0], 0, rw - 1)
        edge_support = float(np.mean(edge_dil[ys_c, xs_c] > 0))
        if edge_support < 0.60:
            continue

        quad_area = float(cv2.contourArea(approx))
        solidity = area / max(1.0, quad_area)
        if solidity < 0.85:
            continue

        # Check overlap with detected text bbox (reject boards smaller than text or unrelated).
        text_boost = 1.0
        if has_text:
            qx0, qy0 = float(q[:, 0].min()), float(q[:, 1].min())
            qx1, qy1 = float(q[:, 0].max()), float(q[:, 1].max())
            ix0, iy0 = max(tx0, qx0), max(ty0, qy0)
            ix1, iy1 = min(tx1, qx1), min(ty1, qy1)
            inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
            t_area = max(1.0, (tx1 - tx0) * (ty1 - ty0))
            overlap = inter / t_area
            if overlap < 0.50:
                continue
            text_boost = 1.0 + overlap

        score = (quad_area / roi_area) * edge_support * solidity * text_boost
        if score > best_score:
            best_score = score
            refined_local = _refine_quad_subpixel(cnt, approx, gray)
            ordered_local = _order_quad_corners(refined_local)
            best_quad_img = [[p[0] + rx, p[1] + ry] for p in ordered_local]
            best_cnt_local = np.asarray(ordered_local, dtype=np.float32)

    if best_quad_img is None or best_cnt_local is None:
        return None, None

    quad_mask_roi = np.zeros((rh, rw), dtype=np.uint8)
    cv2.fillConvexPoly(quad_mask_roi, np.round(best_cnt_local).astype(np.int32), 1)
    quad_play = _scale_points(best_quad_img, sx, sy, precision=2)
    return quad_play, quad_mask_roi


def _estimate_edge_spread_px(img_bgr, roi_xywh: tuple[int, int, int, int], stroke_mask) -> float:
    """Measure median 10%->90% luminance transition width `W_{10->90}` along stroke boundaries."""
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rx, ry, rw, rh = roi_xywh
    if int(stroke_mask.sum()) < 10:
        return 0.0
    sub = img_bgr[ry:ry + rh, rx:rx + rw].astype(np.float64)
    luma = 0.299 * sub[:, :, 2] + 0.587 * sub[:, :, 1] + 0.114 * sub[:, :, 0]
    gx = cv2.Sobel(luma, cv2.CV_64F, 1, 0, ksize=3)
    gy = cv2.Sobel(luma, cv2.CV_64F, 0, 1, ksize=3)
    gmag = np.hypot(gx, gy)

    k3 = np.ones((3, 3), np.uint8)
    outer = (cv2.dilate(stroke_mask, k3) > 0) & (stroke_mask == 0)
    inner = (stroke_mask > 0) & (cv2.erode(stroke_mask, k3) == 0)
    ring = outer | inner
    ys, xs = np.where(ring & (gmag >= 12.0))
    if xs.size == 0:
        return 0.0

    mags = gmag[ys, xs]
    thresh = float(np.percentile(mags, 60))
    sel = np.where(mags >= thresh)[0]
    if sel.size == 0:
        return 0.0
    step = max(1, sel.size // 200)
    sel = sel[::step][:200]

    offsets = np.linspace(-6.0, 6.0, 49)  # 0.25 px step
    widths: list[float] = []

    def _sample_bilinear(px: float, py: float) -> float:
        x0 = int(math.floor(px))
        y0 = int(math.floor(py))
        if x0 < 0 or y0 < 0 or x0 + 1 >= rw or y0 + 1 >= rh:
            return float("nan")
        fx = px - x0
        fy = py - y0
        v00 = luma[y0, x0]
        v10 = luma[y0, x0 + 1]
        v01 = luma[y0 + 1, x0]
        v11 = luma[y0 + 1, x0 + 1]
        return float((v00 * (1 - fx) + v10 * fx) * (1 - fy) + (v01 * (1 - fx) + v11 * fx) * fy)

    mid_i = len(offsets) // 2
    for idx in sel:
        x, y = int(xs[idx]), int(ys[idx])
        mag = float(gmag[y, x])
        if mag < 1e-6:
            continue
        nx, ny = float(gx[y, x]) / mag, float(gy[y, x]) / mag
        prof = np.array([_sample_bilinear(x + s * nx, y + s * ny) for s in offsets], dtype=np.float64)
        if np.any(np.isnan(prof)):
            continue
        # Walk outward from center to find monotonic low/high plateau.
        d = np.diff(prof)
        sign = 1.0 if float(d[max(0, mid_i - 1):min(len(d), mid_i + 1)].sum()) >= 0 else -1.0
        lo_i = mid_i
        while lo_i > 0 and sign * (prof[lo_i] - prof[lo_i - 1]) > 0.25:
            lo_i -= 1
        hi_i = mid_i
        while hi_i < len(prof) - 1 and sign * (prof[hi_i + 1] - prof[hi_i]) > 0.25:
            hi_i += 1
        p_lo, p_hi = float(prof[lo_i]), float(prof[hi_i])
        span = abs(p_hi - p_lo)
        if span < 20.0 or hi_i <= lo_i:
            continue
        t10 = p_lo + 0.10 * (p_hi - p_lo)
        t90 = p_lo + 0.90 * (p_hi - p_lo)

        def _interp_s(target: float) -> float | None:
            for j in range(lo_i, hi_i):
                a, b = prof[j], prof[j + 1]
                if (a <= target <= b) or (b <= target <= a):
                    if abs(b - a) < 1e-9:
                        return float(offsets[j])
                    u = (target - a) / (b - a)
                    return float(offsets[j] + u * (offsets[j + 1] - offsets[j]))
            return None

        s10 = _interp_s(t10)
        s90 = _interp_s(t90)
        if s10 is not None and s90 is not None:
            w_val = abs(s90 - s10)
            if 0.1 <= w_val <= 12.0:
                widths.append(w_val)

    if not widths:
        return 0.0
    return float(np.median(widths))


def _estimate_source_typography(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    primary_mask,
    stroke_mask,
    bg_median_rgb: tuple[float, float, float],
    img_h: int,
    play_h: int,
) -> dict[str, Any]:
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    empty_out = {
        "fill_ass": None,
        "fill_rgb": None,
        "border_ass": None,
        "border_rgb": None,
        "estimated_bord_px": 0.0,
        "edge_spread_px": 0.0,
        "estimated_blur": 0.0,
    }
    if int(primary_mask.sum()) == 0:
        return empty_out

    # Exclude background-colored counters (e.g. hollow centers of O/P/A/口) from foreground mask.
    fg_src = ((stroke_mask > 0) | (primary_mask > 0)).astype(np.uint8)
    bg_arr = np.asarray(bg_median_rgb, dtype=np.float64)
    pm_ys, pm_xs = np.where(fg_src > 0)
    fill_mask = fg_src.copy()
    if pm_xs.size > 0:
        pm_rgb = sub[pm_ys, pm_xs, ::-1].astype(np.float64)
        pm_dbg = np.linalg.norm(pm_rgb - bg_arr, axis=1)
        non_bg = pm_dbg > 14.0
        if int(non_bg.sum()) >= max(5, int(0.20 * pm_xs.size)):
            refined_fill = np.zeros_like(fg_src)
            refined_fill[pm_ys[non_bg], pm_xs[non_bg]] = 1
            fill_mask = refined_fill

    border_ass = None
    border_rgb: list[int] | None = None
    est_bord_px = 0.0
    fill_rgb: tuple[float, float, float] | None = None

    # Case A: stroke_mask captured both fill + outline -> split via deterministic 2-cluster check.
    fg_ys, fg_xs = np.where(fill_mask > 0)
    if fg_xs.size >= 40:
        fg_rgb_f32 = sub[fg_ys, fg_xs, ::-1].astype(np.float32)
        cv2.setRNGSeed(42)
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 25, 0.5)
        _, lbls_2d, ctrs = cv2.kmeans(fg_rgb_f32, 2, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
        lbls = lbls_2d.reshape(-1)
        c0, c1 = ctrs[0].astype(np.float64), ctrs[1].astype(np.float64)
        center_dist = float(np.linalg.norm(c0 - c1))
        frac0 = float(np.mean(lbls == 0))
        if center_dist >= 38.0 and 0.12 <= frac0 <= 0.88:
            # Verify both clusters are well-separated from background AND check which wraps the outside.
            d0_bg = float(np.linalg.norm(c0 - bg_arr))
            d1_bg = float(np.linalg.norm(c1 - bg_arr))
            if d0_bg > 20.0 and d1_bg > 20.0:
                m0 = np.zeros((rh, rw), dtype=np.uint8)
                m1 = np.zeros((rh, rw), dtype=np.uint8)
                m0[fg_ys[lbls == 0], fg_xs[lbls == 0]] = 1
                m1[fg_ys[lbls == 1], fg_xs[lbls == 1]] = 1
                # Outer rim of combined foreground mask (pixels bordering background).
                outer_rim = (fill_mask > 0) & (cv2.erode(fill_mask, np.ones((3, 3), np.uint8)) == 0)
                r0 = float(np.sum((m0 > 0) & outer_rim)) / max(1.0, float(m0.sum()))
                r1 = float(np.sum((m1 > 0) & outer_rim)) / max(1.0, float(m1.sum()))
                if abs(r0 - r1) >= 0.08:
                    if r0 > r1:
                        b_mask, f_mask, b_ctr, f_ctr = m0, m1, c0, c1
                    else:
                        b_mask, f_mask, b_ctr, f_ctr = m1, m0, c1, c0
                    border_rgb = [int(round(v)) for v in b_ctr]
                    border_ass = _rgb_to_ass_tuple(border_rgb)
                    fill_rgb = (float(f_ctr[0]), float(f_ctr[1]), float(f_ctr[2]))
                    fill_mask = f_mask
                    cnts_f, _ = cv2.findContours(f_mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
                    perim_f = sum(float(cv2.arcLength(c, True)) for c in cnts_f)
                    if perim_f > 1.0:
                        est_bord_px = max(0.5, min(16.0, float(b_mask.sum()) / perim_f))

    # Sample fill color from medial core if not already resolved by bimodal split.
    if fill_rgb is None:
        dt = cv2.distanceTransform(fill_mask, cv2.DIST_L2, 5)
        max_dt = float(dt.max())
        core = dt >= max(1.0, 0.55 * max_dt) if max_dt >= 1.5 else (fill_mask > 0)
        if int(core.sum()) < 3:
            core = fill_mask > 0
        fill_rgb = _bgr_median_rgb(sub[core])

    # Case B: outline sat outside stroke_mask -> inspect outer collar around fill_mask.
    if border_ass is None:
        collar_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        collar = (cv2.dilate(fill_mask, collar_k) > 0) & (fill_mask == 0)
        if int(collar.sum()) >= 12:
            c_bgr = sub[collar].astype(np.float64)
            c_rgb = c_bgr[:, ::-1]
            d_fill = np.linalg.norm(c_rgb - np.asarray(fill_rgb, dtype=np.float64), axis=1)
            d_bg = np.linalg.norm(c_rgb - bg_arr, axis=1)
            is_border = (d_fill > 38.0) & (d_bg > 38.0)
            frac = float(np.mean(is_border))
            if int(is_border.sum()) >= 15 and frac >= 0.20:
                b_pix = c_rgb[is_border]
                b_med = np.median(b_pix, axis=0)
                border_rgb = [int(round(b_med[0])), int(round(b_med[1])), int(round(b_med[2]))]
                border_ass = _rgb_to_ass_tuple(border_rgb)
                border_mask = np.zeros((rh, rw), dtype=np.uint8)
                cy_i, cx_i = np.where(collar)
                border_mask[cy_i[is_border], cx_i[is_border]] = 1
                cnts, _ = cv2.findContours(fill_mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
                perim = sum(float(cv2.arcLength(c, True)) for c in cnts)
                if perim > 1.0:
                    est_bord_px = max(0.5, min(16.0, float(border_mask.sum()) / perim))

    edge_spread_px = _estimate_edge_spread_px(img_bgr, roi_xywh, stroke_mask)
    # Invert libass empirical formula: W_{10->90} ≈ 2.13 * blur * (RenderH / PlayResY)
    render_to_play = float(img_h) / max(1.0, float(play_h))
    est_blur = edge_spread_px / (2.13 * render_to_play) if render_to_play > 0 else 0.0

    return {
        "fill_ass": _rgb_to_ass_tuple(fill_rgb),
        "fill_rgb": [int(round(fill_rgb[0])), int(round(fill_rgb[1])), int(round(fill_rgb[2]))],
        "border_ass": border_ass,
        "border_rgb": border_rgb,
        "estimated_bord_px": round(float(est_bord_px), 2),
        "edge_spread_px": round(float(edge_spread_px), 3),
        "estimated_blur": round(max(0.0, float(est_blur)), 3),
    }


def _fit_background_model(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    stroke_mask,
    quad_mask_roi,
    cover_bbox_img: list[int],
) -> dict[str, Any]:
    """Sample ring strictly excluding text pixels; fit flat median and 2D OLS RGB plane."""
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw].astype(np.float64)

    forbidden = cv2.dilate((stroke_mask > 0).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) > 0
    if int(stroke_mask.sum()) > 0:
        ring_k = max(15, min(55, int(round(min(rw, rh) * 0.28)) | 1))
        outer = cv2.dilate((stroke_mask > 0).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ring_k, ring_k))) > 0
        ring = outer & (~forbidden)
    else:
        ring = np.ones((rh, rw), dtype=bool)

    if quad_mask_roi is not None:
        # Stay strictly inside the detected sign board so background sky/wall does not pollute OLS.
        eroded_q = cv2.erode((quad_mask_roi > 0).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        q_ring = ring & eroded_q
        if int(q_ring.sum()) >= 20:
            ring = q_ring

    if int(ring.sum()) < 20:
        fallback = ~forbidden
        if quad_mask_roi is not None:
            q_fb = fallback & (quad_mask_roi > 0)
            if int(q_fb.sum()) >= 10:
                fallback = q_fb
        ring = fallback

    ys, xs = np.where(ring)
    if xs.size == 0:
        # Ultimate fallback for completely filled tiny ROI
        ys, xs = np.where(np.ones((rh, rw), dtype=bool))
        low_confidence = True
    else:
        low_confidence = xs.size < 20

    # BGR -> RGB float64 (N, 3)
    rgb = sub[ys, xs, ::-1]
    flat_med = np.median(rgb, axis=0)
    flat_rmse = float(np.sqrt(np.mean((rgb - flat_med) ** 2)))

    # 2D linear OLS plane: RGB(x', y') = a*x' + b*y' + c (centered at cover bbox midpoint)
    cx_img = 0.5 * (cover_bbox_img[0] + cover_bbox_img[2])
    cy_img = 0.5 * (cover_bbox_img[1] + cover_bbox_img[3])
    xp = (xs.astype(np.float64) + rx) - cx_img
    yp = (ys.astype(np.float64) + ry) - cy_img
    design = np.column_stack((xp, yp, np.ones_like(xp)))

    if xp.size >= 6 and np.linalg.matrix_rank(design) == 3:
        coefs, _, _, _ = np.linalg.lstsq(design, rgb, rcond=None)
        # 1-pass outlier trim (worst 5% residuals) for robustness against stray seams.
        if xp.size >= 40:
            resid = np.linalg.norm(design @ coefs - rgb, axis=1)
            keep = resid <= float(np.percentile(resid, 95))
            if int(keep.sum()) >= 12 and np.linalg.matrix_rank(design[keep]) == 3:
                coefs, _, _, _ = np.linalg.lstsq(design[keep], rgb[keep], rcond=None)
        pred = design @ coefs
        grad_rmse = float(np.sqrt(np.mean((rgb - pred) ** 2)))
        # Slope Jacobian (3x2): rows = [R, G, B], cols = [dx, dy]
        jac = coefs[:2, :].T
        _, svals, vt = np.linalg.svd(jac, full_matrices=False)
        if float(svals[0]) > 1e-6:
            dx, dy = float(vt[0, 0]), float(vt[0, 1])
        else:
            dx, dy = 1.0, 0.0
        angle_deg = math.degrees(math.atan2(dy, dx))
        # Project cover bbox corners along (dx, dy) to find exact endpoint stops c0, c1.
        corners_c = [
            (cover_bbox_img[0] - cx_img, cover_bbox_img[1] - cy_img),
            (cover_bbox_img[2] - cx_img, cover_bbox_img[1] - cy_img),
            (cover_bbox_img[2] - cx_img, cover_bbox_img[3] - cy_img),
            (cover_bbox_img[0] - cx_img, cover_bbox_img[3] - cy_img),
        ]
        projs = [px * dx + py * dy for px, py in corners_c]
        s_min, s_max = min(projs), max(projs)
        c0_raw = np.array([s_min * dx, s_min * dy, 1.0]) @ coefs
        c1_raw = np.array([s_max * dx, s_max * dy, 1.0]) @ coefs
        c0_rgb = [int(round(max(0.0, min(255.0, v)))) for v in c0_raw]
        c1_rgb = [int(round(max(0.0, min(255.0, v)))) for v in c1_raw]
    else:
        angle_deg = 0.0
        c0_rgb = [int(round(v)) for v in flat_med]
        c1_rgb = list(c0_rgb)
        grad_rmse = flat_rmse

    grad_span = float(np.linalg.norm(np.asarray(c1_rgb, dtype=np.float64) - np.asarray(c0_rgb, dtype=np.float64)))

    # High-frequency residual std (quick texture indicator)
    luma_roi = 0.299 * sub[:, :, 2] + 0.587 * sub[:, :, 1] + 0.114 * sub[:, :, 0]
    lap = cv2.Laplacian(luma_roi, cv2.CV_64F)
    hf_std = float(np.std(lap[ys, xs]) / 6.0) if xs.size > 0 else 0.0

    # Classify surface deterministically.
    if flat_rmse <= 4.5 or (flat_rmse <= 6.0 and grad_span < 10.0):
        surface_class = "flat"
        recommended_mode = "flat"
    elif (grad_rmse <= 6.5 and grad_rmse < flat_rmse * 0.65 and grad_span >= 8.0) or (grad_rmse <= 4.5 and grad_span >= 8.0):
        surface_class = "linear_gradient"
        recommended_mode = "gradient"
    else:
        surface_class = "textured"
        recommended_mode = "vector-patch"

    flat_rgb_int = [int(round(max(0.0, min(255.0, v)))) for v in flat_med]
    return {
        "surface_class": surface_class,
        "recommended_mode": recommended_mode,
        "sample_count": int(xs.size),
        "low_confidence": bool(low_confidence),
        "flat_rgb": flat_rgb_int,
        "flat_ass": _rgb_to_ass_tuple(flat_rgb_int),
        "c0_rgb": c0_rgb,
        "c0_ass": _rgb_to_ass_tuple(c0_rgb),
        "c1_rgb": c1_rgb,
        "c1_ass": _rgb_to_ass_tuple(c1_rgb),
        "angle_deg": round(float(angle_deg), 2),
        "grad_span_rgb": round(grad_span, 2),
        "flat_rmse": round(flat_rmse, 3),
        "grad_rmse": round(grad_rmse, 3),
        "hf_std": round(hf_std, 3),
    }


def _probe_image(
    image_path: Path,
    *,
    roi_str: str | None = None,
    play_res_str: str | None = None,
    pad_px: int = 4,
    out_mask: Path | None = None,
    force: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run full probe analysis and return `(public_payload, internal_state)`."""
    img_bgr = _load_bgr(image_path)
    img_h, img_w = img_bgr.shape[:2]
    play_w, play_h = _resolve_play_res(play_res_str, img_w, img_h)
    sx, sy = float(play_w) / float(img_w), float(play_h) / float(img_h)

    if roi_str:
        raw_roi = _common.parse_roi(roi_str)
        roi_xywh = _common.clamp_roi(raw_roi, img_w, img_h)
    else:
        roi_xywh = (0, 0, img_w, img_h)

    if out_mask is not None:
        _validate_output_path(out_mask, [image_path], force=force)

    primary_mask, stroke_mask, _band_mask, mask_meta = _extract_lab_stroke_masks(img_bgr, roi_xywh)
    geom = _compute_cover_geometry(stroke_mask, roi_xywh, img_w, img_h, pad_px, sx, sy)
    quad_corners, quad_mask_roi = _detect_quad_corners(
        img_bgr,
        roi_xywh,
        None if geom["empty"] else geom["text_bbox_img"],
        sx,
        sy,
    )
    bg_model = _fit_background_model(img_bgr, roi_xywh, stroke_mask, quad_mask_roi, geom["cover_bbox_img"])
    typo = _estimate_source_typography(
        img_bgr,
        roi_xywh,
        primary_mask,
        stroke_mask,
        tuple(bg_model["flat_rgb"]),
        img_h,
        play_h,
    )

    out_mask_saved: str | None = None
    if out_mask is not None:
        _, np = _common.lazy_cv2_np("sign_cover")
        full_mask = np.zeros((img_h, img_w), dtype=np.uint8)
        rx, ry, rw, rh = roi_xywh
        full_mask[ry:ry + rh, rx:rx + rw] = (stroke_mask > 0).astype(np.uint8) * 255
        _write_png_atomic(out_mask, full_mask)
        out_mask_saved = str(out_mask.resolve())

    payload: dict[str, Any] = {
        "schema": "ass-studio.sign-cover-probe.v1",
        "image": str(image_path.resolve()),
        "image_size": [img_w, img_h],
        "play_res": [play_w, play_h],
        "roi": list(roi_xywh),
        "pad_px": int(pad_px),
        "empty": bool(geom["empty"]),
        "text_bbox": geom["text_bbox"],
        "cover_polygon": geom["cover_polygon"],
        "cover_drawing": geom["cover_drawing"],
        "min_area_rect": geom["min_area_rect"],
        "quad_corners": quad_corners,
        "source_typography": typo,
        "background_model": bg_model,
        "stroke_meta": mask_meta,
    }
    if out_mask_saved is not None:
        payload["out_mask"] = out_mask_saved

    internal = {
        "img_bgr": img_bgr,
        "img_w": img_w,
        "img_h": img_h,
        "play_w": play_w,
        "play_h": play_h,
        "sx": sx,
        "sy": sy,
        "roi_xywh": roi_xywh,
        "primary_mask": primary_mask,
        "stroke_mask": stroke_mask,
        "geom": geom,
        "quad_mask_roi": quad_mask_roi,
    }
    return payload, internal


# ---------------------------------------------------------------------------
# Reconstruct subcommand (flat / gradient / vector-patch)
# ---------------------------------------------------------------------------

def _prepare_cleanplate(
    img_bgr,
    roi_xywh: tuple[int, int, int, int],
    stroke_mask,
    cleanplate_path: Path | None,
):
    cv2, np = _common.lazy_cv2_np("sign_cover")
    img_h, img_w = img_bgr.shape[:2]
    if cleanplate_path is not None:
        cp = _load_bgr(cleanplate_path)
        if cp.shape[:2] != (img_h, img_w):
            cp = cv2.resize(cp, (img_w, img_h), interpolation=cv2.INTER_LINEAR)
        return cp, f"external:{cleanplate_path.resolve()}"

    if int(stroke_mask.sum()) == 0:
        return img_bgr.copy(), "original_no_strokes"

    full_mask = np.zeros((img_h, img_w), dtype=np.uint8)
    rx, ry, rw, rh = roi_xywh
    dil = cv2.dilate((stroke_mask > 0).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    full_mask[ry:ry + rh, rx:rx + rw] = dil * 255
    inpainted = cv2.inpaint(img_bgr, full_mask, inpaintRadius=5, flags=cv2.INPAINT_TELEA)
    return inpainted, "cv2.INPAINT_TELEA"


def _emit_vector_patch_lines(
    cleanplate_bgr,
    cover_polygon_img: Sequence[Sequence[float]],
    cover_bbox_img: list[int],
    cover_drawing: str,
    *,
    colors: int,
    seam_bord: float,
    blur_val: float,
    sx: float,
    sy: float,
    layer: int,
    style: str,
    start_str: str,
    end_str: str,
) -> tuple[list[str], int]:
    """K-means quantize inpainted cleanplate strictly inside cover polygon into layered ASS lines."""
    cv2, np = _common.lazy_cv2_np("sign_cover")
    x0, y0, x1, y1 = cover_bbox_img
    cw, ch = max(1, x1 - x0), max(1, y1 - y0)
    crop = cleanplate_bgr[y0:y1, x0:x1]

    local_poly = np.round(np.asarray([[p[0] - x0, p[1] - y0] for p in cover_polygon_img], dtype=np.float32)).astype(np.int32)
    poly_mask = np.zeros((ch, cw), dtype=np.uint8)
    cv2.fillConvexPoly(poly_mask, local_poly, 1)
    if int(poly_mask.sum()) == 0:
        poly_mask[:, :] = 1

    pix_bgr = crop[poly_mask > 0].astype(np.float32)
    n_pix = int(pix_bgr.shape[0])
    if n_pix == 0:
        return [], 0

    uniq = np.unique(pix_bgr.astype(np.uint8), axis=0)
    k = max(1, min(int(colors), int(uniq.shape[0]), n_pix))
    if k == 1:
        labels_flat = np.zeros((n_pix,), dtype=np.int32)
        centers_bgr = np.median(pix_bgr, axis=0, keepdims=True)
    else:
        cv2.setRNGSeed(42)
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5)
        _, labels_2d, centers_bgr = cv2.kmeans(
            pix_bgr,
            k,
            None,
            criteria,
            3,
            cv2.KMEANS_PP_CENTERS,
        )
        labels_flat = labels_2d.reshape(-1)

    label_img = np.full((ch, cw), -1, dtype=np.int32)
    label_img[poly_mask > 0] = labels_flat
    counts = [(int(np.sum(labels_flat == ci)), ci) for ci in range(k)]
    counts.sort(key=lambda t: (-t[0], t[1]))

    lines: list[str] = []
    # Base layer: largest color fills the entire cover polygon cleanly with zero gaps.
    base_ci = counts[0][1]
    base_rgb = (float(centers_bgr[base_ci, 2]), float(centers_bgr[base_ci, 1]), float(centers_bgr[base_ci, 0]))
    base_ass = _rgb_to_ass_tuple(base_rgb)
    blur_str = _common.fmt_num(blur_val, 2)
    lines.append(
        f"Dialogue: {layer},{start_str},{end_str},{style},,0,0,0,ass-studio:sign-cover-vp-base,"
        f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c{base_ass}\\blur{blur_str}\\p1}}{cover_drawing}{{\\p0}}"
    )

    bord_str = _common.fmt_num(max(0.0, float(seam_bord)), 2)
    clip_tag = f"\\clip({cover_drawing})"
    min_region_area = max(3.0, min(16.0, float(n_pix) * 0.002))

    # Overlay non-base color clusters with slight overlap (\bord seam_bord) clipped to cover polygon.
    region_count = 1
    for _, ci in counts[1:]:
        cmask = (label_img == ci).astype(np.uint8)
        if int(cmask.sum()) < min_region_area:
            continue
        rgb = (float(centers_bgr[ci, 2]), float(centers_bgr[ci, 1]), float(centers_bgr[ci, 0]))
        c_ass = _rgb_to_ass_tuple(rgb)
        cnts, _ = cv2.findContours(cmask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        draw_parts: list[str] = []
        for cnt in cnts:
            area = float(cv2.contourArea(cnt))
            if area < min_region_area:
                continue
            eps = 0.8 if area < 200.0 else 1.2
            approx = cv2.approxPolyDP(cnt, eps, True)
            if len(approx) < 3:
                continue
            pts_global = [[float(p[0][0]) + x0, float(p[0][1]) + y0] for p in approx]
            pts_play = _scale_points(pts_global, sx, sy, precision=1)
            part = _poly_to_ass_drawing(pts_play, precision=1)
            if part:
                draw_parts.append(part)
        if not draw_parts:
            continue
        drawing = " ".join(draw_parts)
        lines.append(
            f"Dialogue: {layer + 1},{start_str},{end_str},{style},,0,0,0,ass-studio:sign-cover-vp-{region_count},"
            f"{{\\an7\\pos(0,0)\\1c{c_ass}\\3c{c_ass}\\bord{bord_str}\\shad0\\blur{blur_str}{clip_tag}\\p1}}{drawing}{{\\p0}}"
        )
        region_count += 1

    return lines, k


def _reconstruct_sign(args: argparse.Namespace) -> dict[str, Any]:
    import depctrl_craft

    image_path = Path(args.image)
    cleanplate_path = Path(args.cleanplate) if args.cleanplate else None
    export_crop_path = Path(args.export_cleanplate_crop) if args.export_cleanplate_crop else None
    output_ass_path = Path(args.output) if args.output else None

    sources = [image_path] + ([cleanplate_path] if cleanplate_path else [])
    if export_crop_path is not None:
        _validate_output_path(export_crop_path, sources, force=args.force)
    if output_ass_path is not None:
        _validate_output_path(output_ass_path, sources, force=args.force)

    start_ms = _parse_ass_time_to_ms(args.start)
    end_ms = _parse_ass_time_to_ms(args.end)
    if end_ms <= start_ms:
        raise ValueError(f"--end ({args.end}) must be after --start ({args.start})")
    start_str = depctrl_craft.format_ass_time(start_ms)
    end_str = depctrl_craft.format_ass_time(end_ms)

    probe, state = _probe_image(
        image_path,
        roi_str=args.roi,
        play_res_str=args.play_res,
        pad_px=args.pad_px,
        force=args.force,
    )

    bg = probe["background_model"]
    typo = probe["source_typography"]
    mode_used = bg["recommended_mode"] if args.mode == "auto" else args.mode

    geom = state["geom"]
    cover_poly_img = geom["cover_polygon_img"]
    cover_bbox_img = geom["cover_bbox_img"]
    cover_drawing = geom["cover_drawing"]
    sx, sy = state["sx"], state["sy"]
    play_w, play_h = state["play_w"], state["play_h"]

    cleanplate_bgr = None
    cleanplate_source = "none"
    if mode_used == "vector-patch" or cleanplate_path is not None or export_crop_path is not None:
        cleanplate_bgr, cleanplate_source = _prepare_cleanplate(
            state["img_bgr"],
            state["roi_xywh"],
            state["stroke_mask"],
            cleanplate_path,
        )

    exported_crop: str | None = None
    if export_crop_path is not None and cleanplate_bgr is not None:
        x0, y0, x1, y1 = cover_bbox_img
        _write_png_atomic(export_crop_path, cleanplate_bgr[y0:y1, x0:x1])
        exported_crop = str(export_crop_path.resolve())

    est_blur = float(typo.get("estimated_blur") or 0.0)
    seam_blur = round(max(0.35, min(2.0, est_blur * 0.65 if est_blur > 0.2 else 0.5)), 2)

    lines: list[str] = []
    k_used: int | None = None

    if mode_used == "flat":
        if cleanplate_path is not None and cleanplate_bgr is not None:
            cv2, np = _common.lazy_cv2_np("sign_cover")
            x0, y0, x1, y1 = cover_bbox_img
            local_poly = np.round(np.asarray([[p[0] - x0, p[1] - y0] for p in cover_poly_img], dtype=np.float32)).astype(np.int32)
            pm = np.zeros((max(1, y1 - y0), max(1, x1 - x0)), dtype=np.uint8)
            cv2.fillConvexPoly(pm, local_poly, 1)
            pix = cleanplate_bgr[y0:y1, x0:x1][pm > 0]
            fill_ass = _rgb_to_ass_tuple(_bgr_median_rgb(pix)) if pix.size else bg["flat_ass"]
        else:
            fill_ass = bg["flat_ass"]
        lines.append(
            f"Dialogue: {args.layer},{start_str},{end_str},{args.style},,0,0,0,ass-studio:sign-cover-flat,"
            f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c{fill_ass}\\blur{_common.fmt_num(seam_blur, 2)}\\p1}}{cover_drawing}{{\\p0}}"
        )
    elif mode_used == "gradient":
        cxs = [p[0] for p in probe["cover_polygon"]]
        cys = [p[1] for p in probe["cover_polygon"]]
        bx0, by0, bx1, by1 = min(cxs), min(cys), max(cxs), max(cys)
        if bx1 <= bx0:
            bx1 = bx0 + 1.0
        if by1 <= by0:
            by1 = by0 + 1.0
        rad = math.radians(float(bg["angle_deg"]))
        span_proj = abs((bx1 - bx0) * math.cos(rad)) + abs((by1 - by0) * math.sin(rad))
        grad_blur = max(8.0, min(140.0, span_proj * 0.30))
        mg = depctrl_craft.generate_magic_gradient({
            "bounds": [bx0, by0, bx1, by1],
            "colors_rgb": [bg["c0_rgb"], bg["c1_rgb"]],
            "angle_deg": bg["angle_deg"],
            "blur_px": grad_blur,
            "layer": args.layer,
            "style": args.style,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "clip_drawing": cover_drawing,
        })
        lines = list(mg["lines"])
    elif mode_used == "vector-patch":
        assert cleanplate_bgr is not None
        lines, k_used = _emit_vector_patch_lines(
            cleanplate_bgr,
            cover_poly_img,
            cover_bbox_img,
            cover_drawing,
            colors=max(1, int(args.colors)),
            seam_bord=float(args.seam_bord),
            blur_val=seam_blur,
            sx=sx,
            sy=sy,
            layer=args.layer,
            style=args.style,
            start_str=start_str,
            end_str=end_str,
        )
    else:
        raise ValueError(f"Unsupported mode: {mode_used!r}")

    output_ass_saved: str | None = None
    if output_ass_path is not None:
        ass_text = _build_standalone_ass(lines, play_w, play_h, style_name=args.style)
        _common.atomic_write_text(output_ass_path, ass_text)
        output_ass_saved = str(output_ass_path.resolve())

    result: dict[str, Any] = {
        "schema": "ass-studio.sign-cover-reconstruct.v1",
        "image": str(image_path.resolve()),
        "play_res": [play_w, play_h],
        "mode_requested": args.mode,
        "mode_used": mode_used,
        "surface_class": bg["surface_class"],
        "cleanplate_source": cleanplate_source,
        "line_count": len(lines),
        "lines": lines,
        "cover_polygon": probe["cover_polygon"],
        "cover_drawing": cover_drawing,
        "seam_bord": float(args.seam_bord),
        "blur_px": seam_blur,
        "output_ass": output_ass_saved,
        "exported_cleanplate_crop": exported_crop,
        "probe": probe,
    }
    if k_used is not None:
        result["colors_used"] = k_used
    return result


# ---------------------------------------------------------------------------
# Snap-mask subcommand (static occluder boundary snapping)
# ---------------------------------------------------------------------------

def _segment_occluder_roi(
    sub_bgr,
    *,
    seed_local: tuple[float, float] | None,
    side: str | None,
):
    """Segment static occluder mask inside ROI via color-delta / GrabCut + edge confidence map."""
    cv2, np = _common.lazy_cv2_np("sign_cover")
    rh, rw = sub_bgr.shape[:2]
    lab = cv2.cvtColor(sub_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    # Multi-channel gradient magnitude across LAB
    gmax = np.zeros((rh, rw), dtype=np.float32)
    for ch in range(3):
        gx = cv2.Sobel(lab[:, :, ch], cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(lab[:, :, ch], cv2.CV_32F, 0, 1, ksize=3)
        gmax = np.maximum(gmax, np.hypot(gx, gy))

    def _keep_touching_cc(bin_mask, anchor_pt: tuple[int, int] | None = None, anchor_side: str | None = None):
        n_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats((bin_mask > 0).astype(np.uint8), connectivity=8)
        if n_lbl <= 1:
            return np.zeros((rh, rw), dtype=np.uint8)
        if anchor_pt is not None:
            ax = max(0, min(rw - 1, int(round(anchor_pt[0]))))
            ay = max(0, min(rh - 1, int(round(anchor_pt[1]))))
            target_lbl = int(lbls[ay, ax])
            if target_lbl > 0:
                return (lbls == target_lbl).astype(np.uint8)
            # Search small neighborhood around seed
            y0, y1 = max(0, ay - 3), min(rh, ay + 4)
            x0, x1 = max(0, ax - 3), min(rw, ax + 4)
            vals, cnts = np.unique(lbls[y0:y1, x0:x1], return_counts=True)
            nz = [(int(c), int(v)) for v, c in zip(vals, cnts) if v > 0]
            if nz:
                nz.sort(reverse=True)
                return (lbls == nz[0][1]).astype(np.uint8)
        if anchor_side is not None:
            if anchor_side == "left":
                strip = lbls[:, :min(3, rw)]
            elif anchor_side == "right":
                strip = lbls[:, max(0, rw - 3):]
            elif anchor_side == "top":
                strip = lbls[:min(3, rh), :]
            else:
                strip = lbls[max(0, rh - 3):, :]
            touch_lbls = sorted({int(v) for v in np.unique(strip) if v > 0})
            if touch_lbls:
                best = max(touch_lbls, key=lambda l: int(stats[l, cv2.CC_STAT_AREA]))
                return (lbls == best).astype(np.uint8)
        best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        return (lbls == best).astype(np.uint8)

    def _edge_confidence(mask_u8) -> float:
        cnts, _ = cv2.findContours(mask_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not cnts:
            return 0.0
        cnt = max(cnts, key=cv2.contourArea)
        pts = cnt.reshape(-1, 2)
        interior = (pts[:, 0] > 1) & (pts[:, 0] < rw - 2) & (pts[:, 1] > 1) & (pts[:, 1] < rh - 2)
        int_pts = pts[interior]
        if len(int_pts) == 0:
            return 0.0
        # Check max gradient in 3x3 window around each interior boundary point.
        g_dil = cv2.dilate(gmax, np.ones((3, 3), np.uint8))
        vals = g_dil[int_pts[:, 1], int_pts[:, 0]]
        thr = max(18.0, float(np.percentile(gmax, 80)) * 0.6)
        hit_ratio = float(np.mean(vals >= thr))
        mag_score = min(1.0, float(np.median(vals)) / 65.0)
        return round(max(0.0, min(1.0, 0.65 * hit_ratio + 0.35 * mag_score)), 4)

    candidates: list[tuple[float, Any]] = []

    def _try_add(m_u8) -> None:
        area_frac = float(m_u8.sum()) / float(max(1, rw * rh))
        if area_frac < 0.01 or area_frac > 0.98:
            return
        conf = _edge_confidence(m_u8)
        candidates.append((conf, m_u8))

    if seed_local is not None:
        sx0 = max(0, min(rw - 1, int(round(seed_local[0]))))
        sy0 = max(0, min(rh - 1, int(round(seed_local[1]))))
        anchor_label = "seed"
        # Candidate 1: LAB color-distance region from local seed patch
        p_y0, p_y1 = max(0, sy0 - 1), min(rh, sy0 + 2)
        p_x0, p_x1 = max(0, sx0 - 1), min(rw, sx0 + 2)
        seed_col = np.median(lab[p_y0:p_y1, p_x0:p_x1].reshape(-1, 3), axis=0)
        de = np.linalg.norm(lab - seed_col, axis=2)
        otsu_u8 = np.clip(de * (255.0 / max(1.0, float(de.max()))), 0, 255).astype(np.uint8)
        t_val, _ = cv2.threshold(otsu_u8, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        de_thr = max(14.0, (float(t_val) / 255.0) * float(de.max()))
        _try_add(_keep_touching_cc((de <= de_thr).astype(np.uint8), anchor_pt=(sx0, sy0)))
        for fixed_thr in (22.0, 35.0):
            _try_add(_keep_touching_cc((de <= fixed_thr).astype(np.uint8), anchor_pt=(sx0, sy0)))

        # Candidate 2: GrabCut seeded near seed vs far corners
        if rw >= 20 and rh >= 20:
            try:
                gc_mask = np.full((rh, rw), cv2.GC_PR_BGD, dtype=np.uint8)
                rad = max(3, min(12, min(rw, rh) // 8))
                cv2.circle(gc_mask, (sx0, sy0), rad, cv2.GC_FGD, -1)
                cv2.circle(gc_mask, (sx0, sy0), rad * 2, cv2.GC_PR_FGD, -1)
                # Mark pixels very far in color from seed on ROI border as probable bgd.
                border = np.zeros((rh, rw), dtype=bool)
                border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
                far_bg = border & (de > max(de_thr, 28.0))
                gc_mask[far_bg] = cv2.GC_BGD
                if np.any(gc_mask == cv2.GC_BGD) and np.any(gc_mask == cv2.GC_FGD):
                    bgd_m = np.zeros((1, 65), np.float64)
                    fgd_m = np.zeros((1, 65), np.float64)
                    cv2.grabCut(sub_bgr, gc_mask, None, bgd_m, fgd_m, 3, cv2.GC_INIT_WITH_MASK)
                    fg = ((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)).astype(np.uint8)
                    _try_add(_keep_touching_cc(fg, anchor_pt=(sx0, sy0)))
            except cv2.error:
                pass
    else:
        eff_side = side or "left"
        anchor_label = f"side:{eff_side}"
        strip_t = max(1, min(3, (rw if eff_side in ("left", "right") else rh) // 12))
        if eff_side == "left":
            fg_strip = lab[:, :strip_t].reshape(-1, 3)
            bg_strip = lab[:, max(0, rw - strip_t):].reshape(-1, 3)
        elif eff_side == "right":
            fg_strip = lab[:, max(0, rw - strip_t):].reshape(-1, 3)
            bg_strip = lab[:, :strip_t].reshape(-1, 3)
        elif eff_side == "top":
            fg_strip = lab[:strip_t, :].reshape(-1, 3)
            bg_strip = lab[max(0, rh - strip_t):, :].reshape(-1, 3)
        else:
            fg_strip = lab[max(0, rh - strip_t):, :].reshape(-1, 3)
            bg_strip = lab[:strip_t, :].reshape(-1, 3)

        fg_col = np.median(fg_strip, axis=0)
        bg_col = np.median(bg_strip, axis=0)
        d_fg = np.linalg.norm(lab - fg_col, axis=2)
        d_bg = np.linalg.norm(lab - bg_col, axis=2)

        # Candidate 1: Nearest-prototype LAB separation (pixel-exact on sharp anime occluders).
        if float(np.linalg.norm(fg_col - bg_col)) >= 10.0:
            _try_add(_keep_touching_cc((d_fg < d_bg).astype(np.uint8), anchor_side=eff_side))

        # Candidate 2: Distance-to-fg Otsu threshold.
        otsu_u8 = np.clip(d_fg * (255.0 / max(1.0, float(d_fg.max()))), 0, 255).astype(np.uint8)
        t_val, _ = cv2.threshold(otsu_u8, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        de_thr = max(14.0, (float(t_val) / 255.0) * float(d_fg.max()))
        _try_add(_keep_touching_cc((d_fg <= de_thr).astype(np.uint8), anchor_side=eff_side))

        # Candidate 3: GrabCut seeded from requested side vs opposite side.
        if rw >= 20 and rh >= 20:
            try:
                gc_mask = np.full((rh, rw), cv2.GC_PR_BGD, dtype=np.uint8)
                if eff_side == "left":
                    gc_mask[:, :strip_t] = cv2.GC_FGD
                    gc_mask[:, max(0, rw - strip_t):] = cv2.GC_BGD
                elif eff_side == "right":
                    gc_mask[:, max(0, rw - strip_t):] = cv2.GC_FGD
                    gc_mask[:, :strip_t] = cv2.GC_BGD
                elif eff_side == "top":
                    gc_mask[:strip_t, :] = cv2.GC_FGD
                    gc_mask[max(0, rh - strip_t):, :] = cv2.GC_BGD
                else:
                    gc_mask[max(0, rh - strip_t):, :] = cv2.GC_FGD
                    gc_mask[:strip_t, :] = cv2.GC_BGD
                bgd_m = np.zeros((1, 65), np.float64)
                fgd_m = np.zeros((1, 65), np.float64)
                cv2.grabCut(sub_bgr, gc_mask, None, bgd_m, fgd_m, 3, cv2.GC_INIT_WITH_MASK)
                fg = ((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)).astype(np.uint8)
                _try_add(_keep_touching_cc(fg, anchor_side=eff_side))
            except cv2.error:
                pass

    if not candidates:
        return np.zeros((rh, rw), dtype=np.uint8), 0.0, anchor_label

    candidates.sort(key=lambda item: item[0], reverse=True)
    best_conf, best_mask = candidates[0]
    best_mask = cv2.morphologyEx(best_mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    return best_mask, best_conf, anchor_label


def _simplify_contour_to_max_vertices(cnt, max_vertices: int) -> list[list[float]]:
    cv2, _ = _common.lazy_cv2_np("sign_cover")
    limit = max(3, int(max_vertices))
    peri = max(1.0, float(cv2.arcLength(cnt, True)))
    eps = 0.5
    approx = cv2.approxPolyDP(cnt, eps, True)
    # Ramp epsilon upward smoothly until vertex count <= max_vertices.
    while len(approx) > limit and eps < peri * 0.25:
        eps *= 1.25
        approx = cv2.approxPolyDP(cnt, eps, True)
    if len(approx) > limit:
        # Final fallback: uniform stride downsampling preserving shape order.
        raw = approx.reshape(-1, 2)
        idxs = [int(round(i * (len(raw) - 1) / float(limit - 1))) for i in range(limit)]
        return [[float(raw[i][0]), float(raw[i][1])] for i in idxs]
    return [[float(p[0][0]), float(p[0][1])] for p in approx]


def _snap_mask(args: argparse.Namespace) -> dict[str, Any]:
    cv2, np = _common.lazy_cv2_np("sign_cover")
    image_path = Path(args.image)
    img_bgr = _load_bgr(image_path)
    img_h, img_w = img_bgr.shape[:2]
    play_w, play_h = _resolve_play_res(args.play_res, img_w, img_h)
    sx, sy = float(play_w) / float(img_w), float(play_h) / float(img_h)

    if args.roi:
        roi_xywh = _common.clamp_roi(_common.parse_roi(args.roi), img_w, img_h)
    else:
        roi_xywh = (0, 0, img_w, img_h)
    rx, ry, rw, rh = roi_xywh

    seed_local: tuple[float, float] | None = None
    if args.seed:
        gsx, gsy = _parse_seed_xy(args.seed)
        seed_local = (gsx - rx, gsy - ry)
    side = args.side

    if rw < 4 or rh < 4:
        return {
            "schema": "ass-studio.snap-mask.v1",
            "image": str(image_path.resolve()),
            "play_res": [play_w, play_h],
            "roi": list(roi_xywh),
            "mode": args.mode,
            "anchor": "seed" if seed_local is not None else f"side:{side or 'left'}",
            "recess_px": float(args.recess_px),
            "max_vertices": int(args.max_vertices),
            "vertex_count": 0,
            "edge_confidence": 0.0,
            "fill_ratio": 0.0,
            "polygon": [],
            "drawing": "",
            "tag": "",
            "bbox": [round(rx * sx, 2), round(ry * sy, 2), round(rw * sx, 2), round(rh * sy, 2)],
            "empty": True,
        }

    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    mask_u8, edge_conf, anchor_label = _segment_occluder_roi(sub, seed_local=seed_local, side=side)
    fill_ratio = float(mask_u8.sum()) / float(max(1, rw * rh))

    cnts, _ = cv2.findContours(mask_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cnts or int(mask_u8.sum()) < 4:
        return {
            "schema": "ass-studio.snap-mask.v1",
            "image": str(image_path.resolve()),
            "play_res": [play_w, play_h],
            "roi": list(roi_xywh),
            "mode": args.mode,
            "anchor": anchor_label,
            "recess_px": float(args.recess_px),
            "max_vertices": int(args.max_vertices),
            "vertex_count": 0,
            "edge_confidence": 0.0,
            "fill_ratio": 0.0,
            "polygon": [],
            "drawing": "",
            "tag": "",
            "bbox": [round(rx * sx, 2), round(ry * sy, 2), round(rw * sx, 2), round(rh * sy, 2)],
            "empty": True,
        }

    largest = max(cnts, key=cv2.contourArea)
    poly_local = _simplify_contour_to_max_vertices(largest, int(args.max_vertices))
    poly_recessed = _recess_polygon_subpixel(poly_local, float(args.recess_px), rw, rh)
    poly_img = [[p[0] + rx, p[1] + ry] for p in poly_recessed]
    poly_play = _scale_points(poly_img, sx, sy, precision=2)
    drawing = _poly_to_ass_drawing(poly_play, precision=2)

    if args.mode == "iclip":
        tag = f"{{\\iclip(1,{drawing})}}"
    elif args.mode == "clip":
        tag = f"{{\\clip(1,{drawing})}}"
    else:
        tag = drawing

    pxs = [p[0] for p in poly_play]
    pys = [p[1] for p in poly_play]
    bx0, by0, bx1, by1 = min(pxs), min(pys), max(pxs), max(pys)

    return {
        "schema": "ass-studio.snap-mask.v1",
        "image": str(image_path.resolve()),
        "play_res": [play_w, play_h],
        "roi": list(roi_xywh),
        "mode": args.mode,
        "anchor": anchor_label,
        "recess_px": float(args.recess_px),
        "max_vertices": int(args.max_vertices),
        "vertex_count": len(poly_play),
        "edge_confidence": edge_conf,
        "fill_ratio": round(fill_ratio, 4),
        "polygon": poly_play,
        "drawing": drawing,
        "tag": tag,
        "bbox": [round(bx0, 2), round(by0, 2), round(bx1 - bx0, 2), round(by1 - by0, 2)],
        "empty": False,
    }


# ---------------------------------------------------------------------------
# Argparse & CLI entry point
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sign_cover.py",
        description="Deterministic sign cover-probe, background reconstruction, and static occluder snap-mask CLI.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_probe = sub.add_parser("probe", help="Isolate source text, detect geometry/quad, typography/blur, and background model.")
    p_probe.add_argument("image", help="Input frame PNG/image path.")
    p_probe.add_argument("--roi", default=None, help="Optional rough ROI x,y,w,h in image coordinates.")
    p_probe.add_argument("--play-res", default=None, help="Target ASS PlayRes WxH (defaults to image dimensions).")
    p_probe.add_argument("--pad-px", type=int, default=4, help="Cover polygon padding in image pixels (default: 4).")
    p_probe.add_argument("--out-mask", default=None, help="Optional output binary PNG mask of detected text strokes.")
    p_probe.add_argument("--force", action="store_true", default=False, help="Allow overwriting existing --out-mask.")
    agent_io.add_agent_flags(p_probe, recursive=False)

    p_rec = sub.add_parser("reconstruct", help="Emit ASS cover lines (flat / gradient / vector-patch) clipped to cover polygon.")
    p_rec.add_argument("image", help="Input frame PNG/image path.")
    p_rec.add_argument("--roi", default=None, help="Optional rough ROI x,y,w,h in image coordinates.")
    p_rec.add_argument("--mode", choices=_VALID_RECON_MODES, default="auto", help="Cover reconstruction mode (default: auto).")
    p_rec.add_argument("--cleanplate", default=None, help="Optional external cleanplate PNG (fallback: cv2 INPAINT_TELEA).")
    p_rec.add_argument("--colors", type=int, default=8, help="K-means cluster count for vector-patch mode (default: 8).")
    p_rec.add_argument("--seam-bord", type=float, default=0.35, help="Overlap border width for vector-patch regions (default: 0.35).")
    p_rec.add_argument("--play-res", default=None, help="Target ASS PlayRes WxH (defaults to image dimensions).")
    p_rec.add_argument("--start", default="0:00:00.00", help="ASS start timestamp (default: 0:00:00.00).")
    p_rec.add_argument("--end", default="0:00:05.00", help="ASS end timestamp (default: 0:00:05.00).")
    p_rec.add_argument("--style", default="Default", help="ASS style name (default: Default).")
    p_rec.add_argument("--layer", type=int, default=0, help="Base ASS layer (default: 0).")
    p_rec.add_argument("--pad-px", type=int, default=4, help="Cover polygon padding in image pixels (default: 4).")
    p_rec.add_argument("--export-cleanplate-crop", default=None, help="Optional output PNG of cropped inpainted cleanplate.")
    p_rec.add_argument("--output", default=None, help="Optional output standalone ASS file path.")
    p_rec.add_argument("--force", action="store_true", default=False, help="Allow overwriting existing output files.")
    agent_io.add_agent_flags(p_rec, recursive=False)

    p_snap = sub.add_parser("snap-mask", help="Snap a local static occluder boundary to polygon and emit ASS clip/iclip/drawing.")
    p_snap.add_argument("image", help="Input frame PNG/image path.")
    p_snap.add_argument("--roi", default=None, help="Optional ROI x,y,w,h in image coordinates.")
    p_snap.add_argument("--seed", default=None, help="Optional seed point x,y inside occluder (image coords).")
    p_snap.add_argument("--side", choices=_VALID_SIDES, default=None, help="Optional ROI edge anchoring the occluder.")
    p_snap.add_argument("--mode", choices=_VALID_SNAP_MODES, default="iclip", help="Output format mode (default: iclip).")
    p_snap.add_argument("--recess-px", type=float, default=0.8, help="Subpixel inward recess along boundary normals (default: 0.8).")
    p_snap.add_argument("--max-vertices", type=int, default=16, help="Maximum polygon vertex count (default: 16).")
    p_snap.add_argument("--play-res", default=None, help="Target ASS PlayRes WxH (defaults to image dimensions).")
    agent_io.add_agent_flags(p_snap, recursive=False)

    agent_io.add_agent_flags(parser, recursive=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    schema_rc = agent_io.maybe_emit_schema(
        argv,
        "sign_cover.py",
        parser,
        examples=SIGN_COVER_SCHEMA["minimal_example"],
    )
    if schema_rc is not None:
        return int(schema_rc)

    args = parser.parse_args(argv)
    compact = bool(getattr(args, "compact", False))
    schema_cmd = f"python3 scripts/sign_cover.py {args.subcommand} --schema --compact"
    try:
        if args.subcommand == "probe":
            out_mask = Path(args.out_mask) if args.out_mask else None
            payload, _ = _probe_image(
                Path(args.image),
                roi_str=args.roi,
                play_res_str=args.play_res,
                pad_px=args.pad_px,
                out_mask=out_mask,
                force=bool(args.force),
            )
            agent_io.emit_json(payload, compact=compact, max_items=64)
            return 0
        if args.subcommand == "reconstruct":
            payload = _reconstruct_sign(args)
            agent_io.emit_json(payload, compact=compact, max_items=64)
            return 0
        if args.subcommand == "snap-mask":
            payload = _snap_mask(args)
            agent_io.emit_json(payload, compact=compact, max_items=64)
            return 0
        return agent_io.emit_error("unknown_subcommand", f"Unknown subcommand: {args.subcommand}", schema_cmd=schema_cmd)
    except FileExistsError as exc:
        return agent_io.emit_error("output_exists", str(exc), schema_cmd=schema_cmd, exit_code=2)
    except FileNotFoundError as exc:
        return agent_io.emit_error("file_not_found", str(exc), schema_cmd=schema_cmd, exit_code=2)
    except ValueError as exc:
        return agent_io.emit_error("invalid_argument", str(exc), schema_cmd=schema_cmd, exit_code=2)
    except RuntimeError as exc:
        return agent_io.emit_error("runtime_error", str(exc), schema_cmd=schema_cmd, exit_code=1)


if __name__ == "__main__":
    raise SystemExit(main())
