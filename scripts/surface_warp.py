#!/usr/bin/env python3
"""Curved, spherical, and non-rigid surface modeling & FBF adhesion for ASS Studio.

Provides a deterministic, end-to-end pipeline for signs placed on complex anime surfaces
whose angle and deformation change frame-by-frame (bottles, pillars, spheres, cheeks,
helmets, cloth, fluttering flags):

  mesh-track  Local CPU non-rigid grid tracker (PyrLK + dense DIS optical flow +
              temporal smoothing + visibility/Jacobian health diagnostics). Emits
              `ass-studio.mesh-track.v1` compatible with `tps-warp` / `per-char-warp`.
  project     Parametric 3D curved surface projector (`cylinder`, `sphere`, `bicubic_fbf`)
              with FBF yaw/pitch/roll/radius/squash-stretch keyframes, optional 2D
              carrier-track composition, adaptive cubic Bezier subdivision, limb culling,
              optional Lambertian OKLab shading, and `vector` / `per-char` emission.
  adhere      End-to-end non-rigid mesh adhesion (`tps` / `per-char`) with explicit
              glyph-to-ROI/UV alignment (fixes the `(0,0)` vs screen-ROI TPS coordinate
              mismatch), temporal mesh smoothing, real `fontTools` glyph advances, and
              optional FBF fold shading.
  shade-fbf   Multi-frame FBF OKLab luminance strip / shadow-layer generator synced to a
              frame manifest and ROI/mesh track.

Zero new mandatory dependencies: optional `numpy`, `cv2`, `PIL`, `fontTools`, and
`ass_organize` are lazy-imported with clean fallback or explicit `UNKNOWN` status.
All CLI subcommands support `--compact`, `--schema`, and 1-line JSON stderr errors.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

try:
    import agent_io
except ImportError:
    class _AgentIOFallback:
        ENV_VAR = "ASS_STUDIO_COMPACT"

        @staticmethod
        def is_compact(flag: bool = False) -> bool:
            if flag:
                return True
            return os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")

        @staticmethod
        def add_compact_arg(p) -> None:
            p.add_argument("--compact", action="store_true", help="Emit compact 1-line JSON summary")

        @staticmethod
        def add_schema_arg(p) -> None:
            p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

        @classmethod
        def emit_json(cls, data, *, compact=False, max_items=12, report_path=None, stream=None):
            out = stream if stream is not None else sys.stdout
            payload = data
            if cls.is_compact(compact) and report_path is not None and isinstance(payload, dict):
                payload = dict(payload)
                payload["full_report"] = str(Path(report_path).resolve())
            print(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=None if cls.is_compact(compact) else 2,
                    separators=(",", ":") if cls.is_compact(compact) else None,
                ),
                file=out,
            )

        @classmethod
        def emit_schema(cls, schema_dict, *, compact=False, stream=None):
            cls.emit_json(schema_dict, compact=compact, stream=stream)
            return 0

        @staticmethod
        def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
            err: dict[str, Any] = {"code": str(code), "message": str(message)}
            if field_path is not None:
                err["field_path"] = field_path
            if hint is not None:
                err["hint"] = hint
            if schema_cmd is not None:
                err["schema_cmd"] = schema_cmd
            print(
                json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")),
                file=stream or sys.stderr,
            )
            return int(exit_code)

    agent_io = _AgentIOFallback


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
CAMERA_DIST_DEFAULT = 312.5
SURFACE_GROUP_KEY = "03_SURFACE"
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


# ---------------------------------------------------------------------------
# Lazy dependency helpers & basic utilities
# ---------------------------------------------------------------------------

def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("surface_warp requires numpy in this Python interpreter") from exc
    return np


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("surface_warp requires opencv-python (cv2) for this operation") from exc
    return cv2


def _pil_image():
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("surface_warp requires Pillow (PIL) for this operation") from exc
    return Image


def _motion_studio():
    import motion_studio
    return motion_studio


def _sanitize_slug(raw: str) -> str:
    cleaned = _SLUG_RE.sub("_", str(raw or "").strip()).strip("_")
    return cleaned or "surface"


def _sanitize_actor_value(val: str) -> str:
    cleaned = str(val or "").replace(",", "_").replace("\r", " ").replace("\n", " ").strip()
    return cleaned or "SURF:surface"


def _resolve_actor(actor: str | None, slug: str, role: str | None = None) -> str:
    """Resolve canonical SURF:<slug>[.<role>] Actor label via ass_organize if available."""
    if actor:
        return _sanitize_actor_value(actor)
    safe_slug = _sanitize_slug(slug)
    try:
        import ass_organize  # type: ignore[import-not-found]
        return ass_organize.make_actor("SURF", safe_slug, role=role)
    except (ImportError, AttributeError, ValueError):
        return f"SURF:{safe_slug}.{role}" if role else f"SURF:{safe_slug}"


def _format_ass_time(ms: float) -> str:
    if ms < 0:
        ms = 0.0
    total_cs = int(math.floor(ms / 10.0 + 1e-9))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _format_ass_bgr(rgb: Sequence[float]) -> str:
    r, g, b = [max(0, min(255, int(round(float(v))))) for v in rgb]
    return f"&H{b:02X}{g:02X}{r:02X}&"


def _format_ass_alpha(alpha_byte: float) -> str:
    a = max(0, min(255, int(round(float(alpha_byte)))))
    return f"&H{a:02X}&"


def _fmt_num(v: float, precision: int = 2) -> str:
    if not math.isfinite(v):
        return "0"
    if precision <= 0:
        iv = int(round(v))
        return "0" if iv == 0 else str(iv)
    r = round(float(v), precision)
    if r == 0.0:
        return "0"
    s = f"{r:.{precision}f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-", "-0") else s


def _preflight_write(out_path: str | Path, inputs: Sequence[str | Path | None], force: bool = False) -> Path:
    out = Path(out_path).resolve()
    protected = {Path(p).resolve() for p in inputs if p is not None}
    if out in protected:
        raise ValueError(f"Output would overwrite input: {out}")
    if out.exists() and not force:
        raise ValueError(f"Output already exists: {out} (pass --force to overwrite)")
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _wrap_ass_lines_with_fold(
    lines: list[str],
    *,
    fold_title: str | None,
    group_key: str = SURFACE_GROUP_KEY,
    collapsed: bool = True,
    style: str = "Default",
    fold_id: int = 1,
    open_extradata_id: int = 1,
    close_extradata_id: int = 2,
) -> tuple[list[str], list[str], str]:
    """Wrap emitted ASS Dialogue lines in a fold group using ass_organize if present."""
    if not fold_title or not lines:
        return lines, [], "none"
    safe_title = str(fold_title).replace("\r", " ").replace("\n", " ").strip()
    try:
        import ass_organize  # type: ignore[import-not-found]
        wrapped, extra = ass_organize.wrap_lines_in_fold(
            lines,
            fold_name=safe_title,
            group_key=group_key,
            fold_id=fold_id,
            open_extradata_id=open_extradata_id,
            close_extradata_id=close_extradata_id,
            collapsed=collapsed,
            style=style,
        )
        return wrapped, extra, "ass_organize_aegisub"
    except (ImportError, AttributeError, TypeError):
        slug = _sanitize_slug(safe_title)
        open_c = f"Comment: 0,0:00:00.00,0:00:00.00,{style},FOLD:{group_key}/{slug},0,0,0,,[FOLD START] {safe_title}"
        close_c = f"Comment: 0,0:00:00.00,0:00:00.00,{style},FOLD:{group_key}/{slug},0,0,0,,[FOLD END] {safe_title}"
        return [open_c, *lines, close_c], [], "comment_only_fallback"


def _write_ass_output(
    out_ass: Path,
    lines: list[str],
    *,
    extradata_lines: list[str] | None = None,
    template_ass: str | Path | None = None,
    fold_title: str | None = None,
    group_key: str = SURFACE_GROUP_KEY,
    collapsed: bool = True,
) -> dict[str, Any]:
    """Write lines to a candidate .ass file safely.

    If `template_ass` is provided, preserves original BOM, newline, `[Script Info]`
    (including `LayoutResX/Y`, `ScaledBorderAndShadow`), `[V4+ Styles]`, `[Fonts]`,
    and existing `[Aegisub Extradata]`, inserting the new lines non-destructively.
    """
    if template_ass:
        tpl_p = Path(template_ass).resolve()
        if not tpl_p.is_file():
            raise ValueError(f"template_ass does not exist: {tpl_p}")
        raw_bytes = tpl_p.read_bytes()
        if fold_title:
            try:
                import ass_organize  # type: ignore[import-not-found]
                import ass_tools
                doc = ass_tools.Document(raw_bytes)
                new_bytes = ass_organize.append_folded_block_to_doc(
                    doc,
                    lines,
                    fold_name=fold_title,
                    group_key=group_key,
                    collapsed=collapsed,
                )
                out_ass.write_bytes(new_bytes)
                return {"mode": "template_ass_organize_fold", "path": str(out_ass), "bytes": len(new_bytes)}
            except (ImportError, AttributeError, TypeError):
                pass
        bom = b"\xef\xbb\xbf" if raw_bytes.startswith(b"\xef\xbb\xbf") else b""
        text = raw_bytes[len(bom):].decode("utf-8", errors="surrogateescape")
        nl = "\r\n" if "\r\n" in text else "\n"
        wrapped, extra_lines, fold_mode = _wrap_ass_lines_with_fold(
            lines, fold_title=fold_title, group_key=group_key, collapsed=collapsed
        )
        wrapped = [ln.rstrip("\r\n") for ln in wrapped]
        extra_lines = [ln.rstrip("\r\n") for ln in extra_lines]
        # Insert before next section after [Events] (e.g. [Aegisub Extradata] or [Fonts])
        ev_idx = text.find("[Events]")
        if ev_idx == -1:
            new_text = text.rstrip("\r\n") + nl + nl + "[Events]" + nl + (
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text" + nl
            ) + nl.join(wrapped) + nl
        else:
            after_ev = text.find("\n[", ev_idx + 8)
            block = nl.join(wrapped) + nl
            if after_ev == -1:
                sep = "" if text.endswith(("\n", "\r\n")) else nl
                new_text = text + sep + block
            else:
                insert_pos = after_ev + 1
                prefix = text[:insert_pos]
                if not prefix.endswith(("\n\n", "\r\n\r\n")):
                    block = block + nl
                new_text = prefix + block + text[insert_pos:]
        if extra_lines:
            ed_hdr = "[Aegisub Extradata]"
            ed_idx = new_text.find(ed_hdr)
            ed_block = nl.join(extra_lines) + nl
            if ed_idx != -1:
                after_ed = new_text.find("\n[", ed_idx + len(ed_hdr))
                if after_ed == -1:
                    sep = "" if new_text.endswith(("\n", "\r\n")) else nl
                    new_text = new_text + sep + ed_block
                else:
                    ed_insert = after_ed + 1
                    ed_prefix = new_text[:ed_insert]
                    if not ed_prefix.endswith(("\n\n", "\r\n\r\n")):
                        ed_block = ed_block + nl
                    new_text = ed_prefix + ed_block + new_text[ed_insert:]
            else:
                new_text = new_text.rstrip("\r\n") + nl + nl + ed_hdr + nl + ed_block
        out_bytes = bom + new_text.encode("utf-8", errors="surrogateescape")
        out_ass.write_bytes(out_bytes)
        return {"mode": f"template_append:{fold_mode}", "path": str(out_ass), "bytes": len(out_bytes)}

    wrapped, extra_lines, fold_mode = _wrap_ass_lines_with_fold(
        lines, fold_title=fold_title, group_key=group_key, collapsed=collapsed
    )
    parts = [ln.rstrip("\r\n") for ln in wrapped]
    extra_clean = [ln.rstrip("\r\n") for ln in (list(extradata_lines or []) + list(extra_lines))]
    content = "\n".join(parts) + ("\n" if parts else "")
    if extra_clean:
        content += "\n[Aegisub Extradata]\n" + "\n".join(extra_clean) + "\n"
    out_ass.write_text(content, encoding="utf-8")
    return {"mode": f"lines_only:{fold_mode}", "path": str(out_ass), "line_count": len(parts)}


def _parse_roi(val: str | Sequence[float]) -> tuple[float, float, float, float]:
    if isinstance(val, str):
        parts = [float(x.strip()) for x in val.split(",")]
    else:
        parts = [float(x) for x in val]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError(f"Invalid ROI {val!r}; expected x,y,w,h with positive w,h")
    if not all(math.isfinite(p) for p in parts):
        raise ValueError(f"ROI values must be finite: {val!r}")
    return parts[0], parts[1], parts[2], parts[3]


def _parse_grid(val: str | Sequence[int]) -> tuple[int, int]:
    if isinstance(val, str):
        parts = [int(x.strip()) for x in val.lower().split("x")]
    else:
        parts = [int(x) for x in val]
    if len(parts) != 2 or parts[0] < 2 or parts[1] < 2:
        raise ValueError(f"Invalid grid {val!r}; expected NxM with N,M >= 2 (e.g. 6x6)")
    return parts[0], parts[1]


def _load_frame_records(frames_dir: str | Path, fps: float = 24000.0 / 1001.0) -> list[dict[str, Any]]:
    p = Path(frames_dir).resolve()
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        out = []
        for idx, rec in enumerate(data.get("frames", [])):
            fp = Path(rec["file"])
            if not fp.is_absolute():
                fp = (p.parent / fp).resolve()
            pts_val = rec.get("pts_ms_rounded")
            if pts_val is None and "pts_time_s" in rec:
                pts_val = round(float(rec["pts_time_s"]) * 1000.0)
            if pts_val is None and "pts_time_text" in rec:
                pts_val = round(float(rec["pts_time_text"]) * 1000.0)
            if pts_val is None:
                pts_val = round(idx * 1000.0 / fps)
            out.append({
                "frame_index": int(rec.get("frame_index_0based", idx)),
                "time_ms": int(pts_val),
                "file": str(fp),
            })
        if not out:
            raise ValueError(f"Frame manifest is empty: {p}")
        return out
    if not p.is_dir():
        raise ValueError(f"frames_dir does not exist: {p}")
    manifest = p / "frames.json"
    if manifest.is_file():
        return _load_frame_records(manifest, fps=fps)
    files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
    if not files:
        raise ValueError(f"No frame images found in {p}")
    return [
        {"frame_index": i, "time_ms": int(round(i * 1000.0 / fps)), "file": str(f.resolve())}
        for i, f in enumerate(files)
    ]


def _seed_grid_points(roi: tuple[float, float, float, float], nx: int, ny: int) -> list[list[float]]:
    x, y, w, h = roi
    pts: list[list[float]] = []
    for iy in range(ny):
        py = y + (iy + 0.5) * h / ny
        for ix in range(nx):
            px = x + (ix + 0.5) * w / nx
            pts.append([round(px, 3), round(py, 3)])
    return pts


def _compute_drawing_bbox(drawing_str: str, p_scale: int = 1) -> tuple[float, float, float, float] | None:
    """Return (xmin, ymin, xmax, ymax) in native px for an ASS drawing string."""
    ms = _motion_studio()
    scale = float(1 << (max(1, int(p_scale)) - 1))
    cmds = ms._expand_drawing_commands(drawing_str)
    pts = [pt for c in cmds for pt in c.get("pts", [])]
    if not pts:
        return None
    xs = [float(p[0]) / scale for p in pts]
    ys = [float(p[1]) / scale for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _transform_drawing_linear(
    drawing_str: str,
    sx: float,
    sy: float,
    ox: float,
    oy: float,
    p_scale: int = 1,
    precision: int = 2,
) -> str:
    """Scale and translate an ASS drawing in pixel space."""
    ms = _motion_studio()
    mat = [[sx, 0.0, ox], [0.0, sy, oy], [0.0, 0.0, 1.0]]
    return ms.transform_ass_drawing(drawing_str, mat, p_scale=p_scale, precision=precision)


def align_drawing_to_roi(
    drawing_str: str,
    target_roi: Sequence[float],
    *,
    fit_mode: str = "fit",
    p_scale: int = 1,
    precision: int = 2,
    padding_px: float = 0.0,
) -> dict[str, Any]:
    """Align an arbitrary drawing (e.g. from text_to_ass_shape near (0,0)) into target ROI [x,y,w,h].

    Fixes the coordinate-mismatch hazard where text outlines sit near (0,0) while
    mesh_track src_points sit in screen coordinates (x, y, w, h).
    """
    if fit_mode not in ("none", "center", "fit", "stretch"):
        raise ValueError(f"Unsupported fit_mode: {fit_mode!r} (choose none, center, fit, stretch)")
    rx, ry, rw, rh = _parse_roi(target_roi)
    pad = max(0.0, float(padding_px))
    rx += pad
    ry += pad
    rw = max(1.0, rw - 2.0 * pad)
    rh = max(1.0, rh - 2.0 * pad)

    bbox = _compute_drawing_bbox(drawing_str, p_scale=p_scale)
    if bbox is None or fit_mode == "none":
        return {
            "drawing": drawing_str,
            "fit_mode": fit_mode,
            "src_bbox": list(bbox) if bbox else None,
            "target_roi": [rx, ry, rw, rh],
            "scale": [1.0, 1.0],
            "offset": [0.0, 0.0],
        }
    xmin, ymin, xmax, ymax = bbox
    sw = max(1e-6, xmax - xmin)
    sh = max(1e-6, ymax - ymin)
    if fit_mode == "center":
        sx = sy = 1.0
    elif fit_mode == "fit":
        s = min(rw / sw, rh / sh)
        sx = sy = s
    else:  # stretch
        sx = rw / sw
        sy = rh / sh
    ox = rx + 0.5 * (rw - sw * sx) - xmin * sx
    oy = ry + 0.5 * (rh - sh * sy) - ymin * sy
    aligned = _transform_drawing_linear(drawing_str, sx, sy, ox, oy, p_scale=p_scale, precision=precision)
    return {
        "drawing": aligned,
        "fit_mode": fit_mode,
        "src_bbox": [round(xmin, 3), round(ymin, 3), round(xmax, 3), round(ymax, 3)],
        "target_roi": [round(rx, 3), round(ry, 3), round(rw, 3), round(rh, 3)],
        "scale": [round(sx, 5), round(sy, 5)],
        "offset": [round(ox, 3), round(oy, 3)],
    }


def _points_bbox_roi(pts: Sequence[Sequence[float]]) -> list[float]:
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return [min(xs), min(ys), max(1.0, max(xs) - min(xs)), max(1.0, max(ys) - min(ys))]


def _measure_font_graphemes(
    text: str,
    font_path: str | None = None,
    fontsize: float = 64.0,
    spacing: float = 0.0,
    default_advance: float = 36.0,
) -> list[dict[str, Any]]:
    """Measure per-grapheme horizontal centers & advances using fontTools (fallback: uniform)."""
    try:
        import depctrl_craft  # type: ignore[import-not-found]
        clusters = depctrl_craft.split_graphemes(str(text))
    except (ImportError, AttributeError):
        clusters = list(str(text))
    if not clusters:
        return []

    advances: list[float] = []
    used_font = False
    if font_path and Path(font_path).is_file():
        try:
            from fontTools.ttLib import TTCollection, TTFont  # type: ignore[import-not-found]
            fp = Path(font_path).resolve()
            ttc = TTCollection(str(fp)) if fp.suffix.casefold() == ".ttc" else None
            tt = ttc.fonts[0] if ttc is not None else TTFont(str(fp))
            try:
                cmap = tt.getBestCmap() or {}
                hmtx = tt["hmtx"].metrics if "hmtx" in tt else {}
                upm = float(tt["head"].unitsPerEm)
                scale = float(fontsize) / upm
                kern_map: dict[tuple[str, str], float] = {}
                if "kern" in tt:
                    for kt in tt["kern"].kernTables:
                        if hasattr(kt, "kernTable"):
                            kern_map.update(kt.kernTable)
                prev_gn: str | None = None
                for cl in clusters:
                    base_cp = ord(cl[0])
                    gn = cmap.get(base_cp)
                    if gn is None:
                        adv = float(default_advance)
                        prev_gn = None
                    else:
                        kern_adj = float(kern_map.get((prev_gn, gn), 0.0)) * scale if prev_gn else 0.0
                        adv = float(hmtx.get(gn, (upm * 0.5, 0))[0]) * scale + kern_adj
                        prev_gn = gn
                    advances.append(max(1.0, adv + float(spacing)))
                used_font = True
            finally:
                if ttc is not None:
                    ttc.close()
                else:
                    tt.close()
        except ImportError:
            pass

    if not used_font:
        advances = [float(default_advance) + float(spacing) for _ in clusters]

    out: list[dict[str, Any]] = []
    cx = 0.0
    for ch, adv in zip(clusters, advances):
        out.append({
            "char": ch,
            "advance_px": round(adv, 3),
            "x_center": round(cx + 0.5 * adv, 3),
            "y_center": 0.0,
            "used_font_metrics": used_font,
        })
        cx += adv
    return out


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


def _analyze_mesh_quality(pts_all, vis_all, nx: int, ny: int) -> dict[str, Any]:
    """Compute visibility stats and grid-cell Jacobian/orientation inversions."""
    np = _numpy()
    n_frames, n_pts, _ = pts_all.shape
    vis_ratios = np.mean(vis_all > 0.5, axis=1) if n_pts else np.zeros((n_frames,))
    min_vis = float(np.min(vis_ratios)) if n_frames else 0.0
    mean_vis = float(np.mean(vis_ratios)) if n_frames else 0.0

    # Check signed area of every quad cell split into 2 triangles (detects mesh foldover/inversion)
    inversions_total = 0
    inversion_frames: list[int] = []
    if nx >= 2 and ny >= 2 and n_pts == nx * ny:
        for t in range(n_frames):
            frame_inv = 0
            grid = pts_all[t].reshape(ny, nx, 2)
            vgrid = vis_all[t].reshape(ny, nx) > 0.5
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
            if frame_inv > 0:
                inversions_total += frame_inv
                inversion_frames.append(t)

    recommended = "local_ok"
    if min_vis < 0.65 or inversions_total > 0:
        recommended = "cotracker3_colab"
    return {
        "min_visible_ratio": round(min_vis, 4),
        "mean_visible_ratio": round(mean_vis, 4),
        "jacobian_inversions_total": int(inversions_total),
        "inversion_frame_indices": inversion_frames,
        "recommended_backend": recommended,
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
        # Advect still-lost points with median surviving displacement so seeds stay on the moving surface
        # instead of diverging to corrupted PyrLK coordinates during temporary occlusions.
        lost = ~ok
        if backend == "auto" and bool(np.any(lost)) and bool(np.any(ok & v_prev)):
            med_disp = np.median(p_cur[ok & v_prev] - p_prev[ok & v_prev], axis=0)
            p_adv = np.clip(
                np.where(v_prev[lost, None], p_prev[lost], last_good_pts[lost]) + med_disp,
                [0.0, 0.0],
                [float(w_img - 1), float(h_img - 1)],
            )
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
    if int(smooth_window) > 1:
        pts_all = _smooth_grid_tracks(pts_all, vis_all, window=int(smooth_window))

    cad = max(1, int(cadence))
    quality = _analyze_mesh_quality(pts_all, vis_all, nx, ny)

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
        "src_points": src_pts,
        "quality": quality,
        "frames": frames_out,
    }
    if range_out is not None:
        mesh_doc["range"] = range_out
    if out_json:
        out_p = _preflight_write(out_json, [], force=force)
        out_p.write_text(json.dumps(mesh_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        mesh_doc["output"] = str(out_p)
    return mesh_doc


# ---------------------------------------------------------------------------
# 2. Parametric 3D Curved Surface Projector (Cylinder, Sphere, Bicubic FBF)
# ---------------------------------------------------------------------------

def _euler_matrix_libass(frx_deg: float, fry_deg: float, frz_deg: float):
    """Build 3x3 rotation matrix matching libass / arch.Perspective sign convention."""
    np = _numpy()
    ax = -math.radians(float(frx_deg))
    ay = -math.radians(float(fry_deg))
    az = -math.radians(float(frz_deg))
    cx, sx = math.cos(ax), math.sin(ax)
    cy, sy = math.cos(ay), math.sin(ay)
    cz, sz = math.cos(az), math.sin(az)
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=float)
    ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=float)
    rz = np.array([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]], dtype=float)
    return ry @ rx @ rz


def _interp_param(time_ms: float, spec_val: Any, default: Any = 0.0) -> Any:
    """Resolve scalar/list value or keyframe list [{time_ms, value, easing?}, ...]."""
    ms = _motion_studio()
    if spec_val is None:
        return default
    if isinstance(spec_val, list) and spec_val and isinstance(spec_val[0], dict) and "time_ms" in spec_val[0]:
        return ms.evaluate_keyframes(time_ms, spec_val, default_val=default)
    return spec_val


def _load_carrier_track(track_path: str | Path | None) -> dict[int, list[list[float]]]:
    if not track_path:
        return {}
    ms = _motion_studio()
    tr_map = ms._load_surface_track_map(str(track_path))
    return {idx: rec["matrix_reference_to_current"] for idx, rec in tr_map.items()}


def _project_curved_point(
    u_px: float,
    v_px: float,
    *,
    surface: str,
    params: dict[str, Any],
    ref_size: tuple[float, float],
    camera_dist: float,
) -> tuple[float, float, float, float]:
    """Map local planar UV pixel (u_px, v_px) centered at (0,0) onto 3D surface and project to screen.

    Returns (screen_x, screen_y, nz_cam, lambert_cos) where:
      - `nz_cam < 0` means surface normal faces the camera (visible hemisphere);
      - `lambert_cos` in [0, 1] is dot(normal, light_dir) for analytical shading.
    """
    np = _numpy()
    cx, cy = float(params["center"][0]), float(params["center"][1])
    sx_s = float(params.get("scale_x", 1.0))
    sy_s = float(params.get("scale_y", 1.0))
    u = float(u_px) * sx_s
    v = float(v_px) * sy_s

    if surface == "cylinder":
        radius = max(1.0, float(params.get("radius", 180.0)))
        axis = str(params.get("axis", "y")).lower()  # "y" = vertical bottle/pillar; "x" = horizontal pipe/arm
        bend = float(params.get("bend", 0.0))
        if axis == "x":
            theta = v / radius
            p3 = np.array([u, radius * math.sin(theta), radius * (1.0 - math.cos(theta)) + bend * (u / max(1.0, ref_size[0])) ** 2], dtype=float)
            n3 = np.array([0.0, math.sin(theta), -math.cos(theta)], dtype=float)
        else:
            theta = u / radius
            p3 = np.array([radius * math.sin(theta), v, radius * (1.0 - math.cos(theta)) + bend * (v / max(1.0, ref_size[1])) ** 2], dtype=float)
            n3 = np.array([math.sin(theta), 0.0, -math.cos(theta)], dtype=float)
    elif surface == "sphere":
        rx = max(1.0, float(params.get("radius_x", params.get("radius", 180.0))))
        ry = max(1.0, float(params.get("radius_y", params.get("radius", 180.0))))
        rz = max(1.0, float(params.get("radius_z", params.get("radius", 180.0))))
        lon = u / rx
        lat = max(-1.48, min(1.48, v / ry))
        cos_lat = math.cos(lat)
        sin_lat = math.sin(lat)
        sin_lon = math.sin(lon)
        cos_lon = math.cos(lon)
        p3 = np.array([rx * cos_lat * sin_lon, ry * sin_lat, rz * (1.0 - cos_lat * cos_lon)], dtype=float)
        n_raw = np.array([(cos_lat * sin_lon) / rx, sin_lat / ry, -(cos_lat * cos_lon) / rz], dtype=float)
        n_len = float(np.linalg.norm(n_raw))
        n3 = n_raw / max(1e-9, n_len)
    else:
        raise ValueError(f"Unsupported parametric surface: {surface!r}")

    rot = _euler_matrix_libass(
        float(params.get("pitch_deg", 0.0)),
        float(params.get("yaw_deg", 0.0)),
        float(params.get("roll_deg", 0.0)),
    )
    pr = rot @ p3
    nr = rot @ n3
    n_norm = float(np.linalg.norm(nr))
    if n_norm > 1e-9:
        nr = nr / n_norm

    d = max(10.0, float(camera_dist))
    z_off = float(params.get("z_offset", 0.0))
    denom = max(1e-3, d + float(pr[2]) + z_off)
    persp = d / denom
    scr_x = cx + float(pr[0]) * persp
    scr_y = cy + float(pr[1]) * persp

    light = np.asarray(params.get("light_dir", [0.0, -0.25, -1.0]), dtype=float)
    l_len = float(np.linalg.norm(light))
    if l_len > 1e-9:
        light = light / l_len
    lambert = max(0.0, float(np.dot(nr, light)))
    return scr_x, scr_y, float(nr[2]), lambert


def _eval_bicubic_4x4(u01: float, v01: float, grid_4x4) -> tuple[float, float]:
    """Evaluate a bicubic Bezier patch at (u01, v01) using row-major `grid_4x4[row=v][col=u]`.

    Matches `mesh_track` (`reshape(ny, nx, 2)`), NumPy, and OpenCV image layout:
    `grid_4x4[0][3]` is top-right (`u=1, v=0`) and `grid_4x4[3][0]` is bottom-left (`u=0, v=1`).
    """
    np = _numpy()
    u = max(0.0, min(1.0, float(u01)))
    v = max(0.0, min(1.0, float(v01)))
    bu = np.array([(1 - u) ** 3, 3 * (1 - u) ** 2 * u, 3 * (1 - u) * u ** 2, u ** 3], dtype=float)
    bv = np.array([(1 - v) ** 3, 3 * (1 - v) ** 2 * v, 3 * (1 - v) * v ** 2, v ** 3], dtype=float)
    pt = np.einsum("i,j,ijk->k", bv, bu, grid_4x4)
    return float(pt[0]), float(pt[1])


def _apply_carrier_matrix(mat: Sequence[Sequence[float]], x: float, y: float) -> tuple[float, float]:
    w = mat[2][0] * x + mat[2][1] * y + mat[2][2]
    if abs(w) < 1e-10:
        w = 1e-10
    return (
        (mat[0][0] * x + mat[0][1] * y + mat[0][2]) / w,
        (mat[1][0] * x + mat[1][1] * y + mat[1][2]) / w,
    )


def _shade_oklab_rgb(base_rgb: Sequence[float], gain: float) -> list[float]:
    ms = _motion_studio()
    L, a, b = ms._srgb8_to_oklab(base_rgb)
    return ms._oklab_to_srgb8((max(0.0, min(1.0, L * gain)), a, b))


def _resolve_frame_schedule(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Build frame schedule [{frame_index, time_ms, end_ms}, ...] from spec."""
    cadence = max(1, int(spec.get("cadence", 1)))
    if spec.get("frames"):
        raw = list(spec["frames"])
    elif spec.get("frames_manifest"):
        recs = _load_frame_records(spec["frames_manifest"], fps=float(spec.get("fps", 24000.0 / 1001.0)))
        raw = []
        for i, r in enumerate(recs):
            end_ms = recs[i + 1]["time_ms"] if i + 1 < len(recs) else r["time_ms"] + int(round(1000.0 / float(spec.get("fps", 24000.0 / 1001.0))))
            raw.append({"frame_index": r["frame_index"], "time_ms": r["time_ms"], "end_ms": end_ms, "file": r["file"]})
    else:
        fps = float(spec.get("fps", 24000.0 / 1001.0))
        start_ms = float(spec.get("start_ms", 0))
        end_ms = float(spec.get("end_ms", 1000))
        if end_ms <= start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        step_ms = 1000.0 / fps
        raw = []
        idx = 0
        t = start_ms
        while t < end_ms - 1e-6:
            t_next = min(end_ms, t + step_ms)
            raw.append({"frame_index": idx, "time_ms": int(round(t)), "end_ms": int(round(t_next))})
            t += step_ms
            idx += 1

    if not raw:
        raise ValueError("No frames resolved for surface sequence")
    default_step = max(1, int(round(1000.0 / max(1e-6, float(spec.get("fps", 24000.0 / 1001.0))))))
    raw_last_end = raw[-1].get("end_ms")
    seq_end_ms = int(raw_last_end) if raw_last_end is not None else int(raw[-1]["time_ms"]) + default_step
    selected = list(raw[::cadence])
    out: list[dict[str, Any]] = []
    for idx, fr in enumerate(selected):
        t0 = int(fr["time_ms"])
        if idx + 1 < len(selected):
            t1 = int(selected[idx + 1]["time_ms"])
        else:
            fr_end = int(fr["end_ms"]) if fr.get("end_ms") is not None else t0 + default_step * cadence
            t1 = max(fr_end, seq_end_ms)
        if t1 <= t0:
            t1 = t0 + default_step
        item = dict(fr)
        item["time_ms"] = t0
        item["end_ms"] = t1
        item.setdefault("frame_index", idx * cadence)
        out.append(item)
    return out


def _resolve_base_drawing(spec: dict[str, Any], p_scale: int, precision: int) -> tuple[str, float, float]:
    """Return (centered_drawing_px_scaled, width_px, height_px) centered around (0, 0)."""
    ms = _motion_studio()
    if spec.get("drawing"):
        raw = str(spec["drawing"])
        bbox = _compute_drawing_bbox(raw, p_scale=p_scale)
        if bbox is None:
            raise ValueError("Empty ASS drawing provided")
        xmin, ymin, xmax, ymax = bbox
        w, h = max(1e-6, xmax - xmin), max(1e-6, ymax - ymin)
        cx, cy = 0.5 * (xmin + xmax), 0.5 * (ymin + ymax)
        centered = _transform_drawing_linear(raw, 1.0, 1.0, -cx, -cy, p_scale=p_scale, precision=precision)
        return centered, w, h
    if spec.get("text") and spec.get("font"):
        t2s = ms.text_to_ass_shape(
            str(spec["text"]),
            str(spec["font"]),
            fontsize=float(spec.get("fontsize", 64.0)),
            spacing=float(spec.get("spacing", 0.0)),
            p_scale=p_scale,
            precision=precision,
            kern=bool(spec.get("kern", True)),
            normalize_origin=True,
            anchor="an7",
            shaper=str(spec.get("shaper", "auto")),
            language=str(spec.get("language", "vi")),
        )
        raw = t2s["drawing"]
        bw, bh = t2s.get("bbox_size_px", [0.0, 0.0])
        if bw <= 0 or bh <= 0:
            bbox = _compute_drawing_bbox(raw, p_scale=p_scale)
            if bbox is None:
                raise ValueError(f"text_to_ass_shape produced empty drawing for {spec['text']!r}")
            bw, bh = max(1e-6, bbox[2] - bbox[0]), max(1e-6, bbox[3] - bbox[1])
        centered = _transform_drawing_linear(raw, 1.0, 1.0, -0.5 * bw, -0.5 * bh, p_scale=p_scale, precision=precision)
        return centered, float(bw), float(bh)
    raise ValueError("Spec requires 'drawing' or ('text' and 'font')")


def project_surface_sequence(spec: dict[str, Any]) -> dict[str, Any]:
    """Project text or vector drawing onto a curved 3D surface (`cylinder`/`sphere`/`bicubic_fbf`) FBF."""
    np = _numpy()
    ms = _motion_studio()
    surface = str(spec.get("surface", "cylinder")).lower()
    if surface not in ("cylinder", "sphere", "bicubic_fbf"):
        raise ValueError(f"Unsupported surface {surface!r} (choose cylinder, sphere, bicubic_fbf)")
    render_mode = str(spec.get("render_mode", "vector")).lower()
    if render_mode not in ("vector", "per-char"):
        raise ValueError(f"Unsupported render_mode {render_mode!r} (choose vector or per-char)")

    p_scale = int(spec.get("p_scale", 1))
    precision = int(spec.get("precision", 2))
    scale_f = float(1 << (max(1, p_scale) - 1))
    max_curve_err = float(spec.get("max_curve_err", 0.5))
    max_depth = int(spec.get("max_depth", 5))
    max_cmds = int(spec.get("max_cmds_per_frame", 600))
    camera_dist = float(spec.get("camera_dist", CAMERA_DIST_DEFAULT))
    cull_cos = float(spec.get("cull_nz_threshold", -0.05))  # nz < 0 faces camera; cull when nz > cull_cos
    enable_shading = bool(spec.get("lambert_shading", False))
    ambient = float(spec.get("ambient", 0.45))
    base_rgb = [float(c) for c in spec.get("base_color_rgb", [255, 255, 255])]

    style = str(spec.get("style", "Default"))
    layer = int(spec.get("layer", 0))
    slug = _sanitize_slug(spec.get("slug") or spec.get("id") or surface)
    actor_fill = _resolve_actor(spec.get("actor"), slug, role="char" if render_mode == "per-char" else "fill")
    prefix_tags = str(spec.get("prefix_tags", ""))

    frames = _resolve_frame_schedule(spec)
    carrier_map = _load_carrier_track(spec.get("carrier_track_json"))

    # Resolve parametric controls (either static values or keyframe lists)
    def _frame_params(t_ms: float) -> dict[str, Any]:
        return {
            "center": _interp_param(t_ms, spec.get("center"), [960.0, 540.0]),
            "radius": _interp_param(t_ms, spec.get("radius"), 180.0),
            "radius_x": _interp_param(t_ms, spec.get("radius_x"), _interp_param(t_ms, spec.get("radius"), 180.0)),
            "radius_y": _interp_param(t_ms, spec.get("radius_y"), _interp_param(t_ms, spec.get("radius"), 180.0)),
            "radius_z": _interp_param(t_ms, spec.get("radius_z"), _interp_param(t_ms, spec.get("radius"), 180.0)),
            "axis": str(spec.get("axis", "y")).lower(),
            "bend": _interp_param(t_ms, spec.get("bend"), 0.0),
            "yaw_deg": _interp_param(t_ms, spec.get("yaw_deg"), 0.0),
            "pitch_deg": _interp_param(t_ms, spec.get("pitch_deg"), 0.0),
            "roll_deg": _interp_param(t_ms, spec.get("roll_deg"), 0.0),
            "scale_x": _interp_param(t_ms, spec.get("scale_x"), 1.0),
            "scale_y": _interp_param(t_ms, spec.get("scale_y"), 1.0),
            "z_offset": _interp_param(t_ms, spec.get("z_offset"), 0.0),
            "light_dir": _interp_param(t_ms, spec.get("light_dir"), [0.0, -0.25, -1.0]),
        }

    # Resolve bicubic_fbf keyframes if needed
    bicubic_kfs: list[dict[str, Any]] = []
    if surface == "bicubic_fbf":
        raw_kfs = spec.get("grid_keyframes")
        if not raw_kfs and spec.get("grid_4x4"):
            raw_kfs = [{"time_ms": frames[0]["time_ms"], "grid_4x4": spec["grid_4x4"]}]
        if not raw_kfs:
            raise ValueError("bicubic_fbf requires 'grid_keyframes' or 'grid_4x4'")
        bicubic_kfs = sorted(raw_kfs, key=lambda k: float(k["time_ms"]))
        for kf in bicubic_kfs:
            arr = np.asarray(kf["grid_4x4"], dtype=float)
            if arr.shape != (4, 4, 2):
                raise ValueError(f"grid_4x4 must have shape (4, 4, 2), got {arr.shape}")

    def _interp_grid(t_ms: float):
        if len(bicubic_kfs) == 1 or t_ms <= float(bicubic_kfs[0]["time_ms"]):
            return np.asarray(bicubic_kfs[0]["grid_4x4"], dtype=float)
        if t_ms >= float(bicubic_kfs[-1]["time_ms"]):
            return np.asarray(bicubic_kfs[-1]["grid_4x4"], dtype=float)
        for a, b in zip(bicubic_kfs[:-1], bicubic_kfs[1:]):
            ta, tb = float(a["time_ms"]), float(b["time_ms"])
            if ta <= t_ms <= tb:
                u = (t_ms - ta) / max(1e-9, tb - ta)
                ga = np.asarray(a["grid_4x4"], dtype=float)
                gb = np.asarray(b["grid_4x4"], dtype=float)
                return ga + u * (gb - ga)
        return np.asarray(bicubic_kfs[-1]["grid_4x4"], dtype=float)

    events: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    max_cmd_seen = 0
    culled_count = 0

    if render_mode == "per-char":
        if surface == "bicubic_fbf":
            raise ValueError("render_mode='per-char' supports 'cylinder' and 'sphere'; use 'vector' for bicubic_fbf")
        if spec.get("chars"):
            char_items = [{"char": str(c["char"]), "x_center": float(c["x"]), "y_center": float(c.get("y", 0.0))} for c in spec["chars"]]
        elif spec.get("text"):
            measured = _measure_font_graphemes(
                str(spec["text"]),
                font_path=spec.get("font"),
                fontsize=float(spec.get("fontsize", 64.0)),
                spacing=float(spec.get("spacing", 0.0)),
                default_advance=float(spec.get("char_advance_px", 36.0)),
            )
            total_w = sum(m["advance_px"] for m in measured) if measured else 0.0
            char_items = [
                {"char": m["char"], "x_center": m["x_center"] - 0.5 * total_w, "y_center": 0.0}
                for m in measured
            ]
        else:
            raise ValueError("per-char render_mode requires 'text' or 'chars'")

        ref_w = max(1.0, max((abs(c["x_center"]) for c in char_items), default=50.0) * 2.0)
        ref_h = float(spec.get("fontsize", 64.0))
        eps = 1.0

        for fr in frames:
            t0, t1, fidx = fr["time_ms"], fr["end_ms"], int(fr["frame_index"])
            params = _frame_params(t0)
            cmat = carrier_map.get(fidx)

            def _map_xy(ux: float, vy: float) -> tuple[float, float, float, float]:
                sx, sy, nz, lamb = _project_curved_point(
                    ux, vy, surface=surface, params=params, ref_size=(ref_w, ref_h), camera_dist=camera_dist
                )
                if cmat is not None:
                    sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                return sx, sy, nz, lamb

            for ch_obj in char_items:
                ch = ch_obj["char"]
                if not ch or ch in (" ", "\\N", "\\n", "\\h"):
                    continue
                ux, vy = ch_obj["x_center"], ch_obj["y_center"]
                sx, sy, nz, lamb = _map_xy(ux, vy)
                if nz > cull_cos:
                    culled_count += 1
                    continue
                px_p = _map_xy(ux + eps, vy)
                px_m = _map_xy(ux - eps, vy)
                py_p = _map_xy(ux, vy + eps)
                py_m = _map_xy(ux, vy - eps)
                j0x, j0y = (px_p[0] - px_m[0]) / (2.0 * eps), (px_p[1] - px_m[1]) / (2.0 * eps)
                j1x, j1y = (py_p[0] - py_m[0]) / (2.0 * eps), (py_p[1] - py_m[1]) / (2.0 * eps)
                theta = math.atan2(j0y, j0x)
                frz = -math.degrees(theta)
                if abs(frz) < 0.005:
                    frz = 0.0
                ct, st = math.cos(theta), math.sin(theta)
                r00 = ct * j0x + st * j0y
                r01 = ct * j1x + st * j1y
                r11 = -st * j1x + ct * j1y
                fscx = max(1.0, 100.0 * abs(r00))
                fscy = max(1.0, 100.0 * abs(r11))
                fax = max(-2.0, min(2.0, r01 / max(1e-6, r00)))
                if abs(fax) < 0.0005:
                    fax = 0.0

                tags = [
                    f"\\an5\\pos({_fmt_num(sx)},{_fmt_num(sy)})",
                    f"\\frz{_fmt_num(frz)}\\fscx{_fmt_num(fscx, 1)}\\fscy{_fmt_num(fscy, 1)}",
                ]
                if abs(fax) >= 0.005:
                    tags.append(f"\\fax{_fmt_num(fax, 3)}")
                # Subtle edge fade near limb horizon
                if nz > -0.22:
                    vis_t = max(0.0, min(1.0, (-nz) / 0.22))
                    tags.append(f"\\alpha{_format_ass_alpha((1.0 - vis_t) * 255.0)}")
                if enable_shading:
                    gain = max(0.2, min(1.2, ambient + (1.0 - ambient) * lamb))
                    tags.append(f"\\1c{_format_ass_bgr(_shade_oklab_rgb(base_rgb, gain))}")
                if prefix_tags:
                    tags.append(prefix_tags)
                line = (
                    f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},"
                    f"{style},{actor_fill},0,0,0,,{{{''.join(tags)}}}{ch}"
                )
                events.append({
                    "frame_index": fidx,
                    "time_ms": t0,
                    "end_ms": t1,
                    "char": ch,
                    "pos": [round(sx, 2), round(sy, 2)],
                    "frz": round(frz, 2),
                    "fscx": round(fscx, 1),
                    "fscy": round(fscy, 1),
                    "nz_cam": round(nz, 4),
                    "ass_line": line,
                })
    else:
        base_drawing, ref_w, ref_h = _resolve_base_drawing(spec, p_scale=p_scale, precision=precision)
        for fr in frames:
            t0, t1, fidx = fr["time_ms"], fr["end_ms"], int(fr["frame_index"])
            params = _frame_params(t0)
            cmat = carrier_map.get(fidx)

            if surface == "bicubic_fbf":
                cur_grid = _interp_grid(t0)
                min_x, min_y = -0.5 * ref_w, -0.5 * ref_h

                def _warp_fn(pt):
                    u01 = (float(pt[0]) - min_x) / max(1e-6, ref_w)
                    v01 = (float(pt[1]) - min_y) / max(1e-6, ref_h)
                    sx, sy = _eval_bicubic_4x4(u01, v01, cur_grid)
                    if cmat is not None:
                        sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                    return [sx, sy]

                center_nz = -1.0
                center_lamb = 1.0
            else:
                def _warp_fn(pt):
                    sx, sy, _, _ = _project_curved_point(
                        float(pt[0]), float(pt[1]),
                        surface=surface, params=params,
                        ref_size=(ref_w, ref_h), camera_dist=camera_dist,
                    )
                    if cmat is not None:
                        sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                    return [sx, sy]

                _, _, center_nz, center_lamb = _project_curved_point(
                    0.0, 0.0, surface=surface, params=params, ref_size=(ref_w, ref_h), camera_dist=camera_dist
                )
                if center_nz > cull_cos:
                    culled_count += 1
                    continue

            cmds = ms.subdivide_ass_drawing(
                base_drawing, _warp_fn,
                max_curve_err=max_curve_err, max_depth=max_depth,
                p_scale=p_scale, max_total_cmds=max_cmds,
            )
            warped_cmds = []
            for c in cmds:
                new_pts = [
                    [v * scale_f for v in _warp_fn([pt[0] / scale_f, pt[1] / scale_f])]
                    for pt in c["pts"]
                ]
                warped_cmds.append({"cmd": c["cmd"], "pts": new_pts})
            warped_str = ms._format_drawing_commands(warped_cmds, precision=precision)
            cmd_count = len(warped_cmds)
            max_cmd_seen = max(max_cmd_seen, cmd_count)
            if cmd_count >= max_cmds:
                warnings.append({"time_ms": t0, "issue": "cmd_budget_cap_reached", "cmd_count": cmd_count, "limit": max_cmds})

            extra_tags = prefix_tags
            if enable_shading and surface != "bicubic_fbf":
                gain = max(0.2, min(1.2, ambient + (1.0 - ambient) * center_lamb))
                extra_tags = f"\\1c{_format_ass_bgr(_shade_oklab_rgb(base_rgb, gain))}{extra_tags}"
            line = (
                f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},"
                f"{style},{actor_fill},0,0,0,,"
                f"{{\\an7\\pos(0,0)\\p{p_scale}{extra_tags}}}{warped_str}{{\\p0}}"
            )
            events.append({
                "frame_index": fidx,
                "time_ms": t0,
                "end_ms": t1,
                "cmd_count": cmd_count,
                "center_nz_cam": round(center_nz, 4),
                "ass_line": line,
            })

    return {
        "schema": "ass-studio.surface-project.v1",
        "surface": surface,
        "render_mode": render_mode,
        "actor": actor_fill,
        "group_key": SURFACE_GROUP_KEY,
        "cadence_applied": max(1, int(spec.get("cadence", 1))),
        "event_count": len(events),
        "culled_count": culled_count,
        "max_cmd_count": max_cmd_seen,
        "max_cmds_per_frame": max_cmds,
        "warnings": warnings,
        "events": events,
        "lines": [e["ass_line"] for e in events],
    }


# ---------------------------------------------------------------------------
# 3. FBF Fold Shading Generator (Multi-Frame OKLab Strip / Shadow Layer)
# ---------------------------------------------------------------------------

def generate_fold_shading_fbf(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate multi-frame FBF fold luminance strip or shadow-layer ASS lines."""
    ms = _motion_studio()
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
    slug = _sanitize_slug(spec.get("slug") or spec.get("id") or "fold")
    actor_shade = _resolve_actor(spec.get("actor"), slug, role="shadow" if mode == "shadow-layer" else "shade")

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

        sub_spec = dict(spec)
        sub_spec["frame_png"] = fp
        sub_spec["start_ms"] = fr["time_ms"]
        sub_spec["end_ms"] = fr["end_ms"]
        if roi_cur is not None:
            sub_spec["roi"] = roi_cur
        if fr["time_ms"] in warped_by_time:
            sub_spec["warped_drawing"] = warped_by_time[fr["time_ms"]]

        rep = ms.generate_fold_shading(sub_spec)
        # Rewrite default Actor ('fold-strip'/'fold-shadow') to canonical SURF Actor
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


# ---------------------------------------------------------------------------
# 4. End-to-End Non-Rigid Mesh Adhesion (`adhere`: TPS / Per-Char + ROI Align)
# ---------------------------------------------------------------------------

def adhere_surface_sequence(spec: dict[str, Any]) -> dict[str, Any]:
    """End-to-end non-rigid mesh adhesion fixing glyph-to-ROI alignment & font advances."""
    ms = _motion_studio()
    mode = str(spec.get("mode", "tps")).lower()
    if mode not in ("tps", "per-char"):
        raise ValueError(f"Unsupported adhere mode: {mode!r} (choose tps or per-char)")

    mesh_doc: dict[str, Any] = {}
    if spec.get("mesh_track_json"):
        mesh_doc = json.loads(Path(spec["mesh_track_json"]).read_text(encoding="utf-8"))
        src_pts = spec.get("src_points") or mesh_doc["src_points"]
        raw_frames = spec.get("frames") or mesh_doc["frames"]
    else:
        src_pts = spec["src_points"]
        raw_frames = spec["frames"]
    if not raw_frames:
        raise ValueError("adhere requires at least 1 frame entry")

    target_roi = spec.get("roi") or mesh_doc.get("roi") or _points_bbox_roi(src_pts)
    fit_mode = str(spec.get("fit_mode", "fit")).lower()
    padding_px = float(spec.get("padding_px", 0.0))
    cadence = max(1, int(spec.get("cadence", mesh_doc.get("cadence", 1))))
    p_scale = int(spec.get("p_scale", 1))
    precision = int(spec.get("precision", 2))
    smooth_window = int(spec.get("smooth_window", 1))

    # Optional temporal smoothing on raw mesh frames
    if smooth_window > 1 and len(raw_frames) >= 3:
        np = _numpy()
        pts_arr = np.asarray([f["dst_points"] for f in raw_frames], dtype=float)
        vis_arr = np.asarray(
            [f.get("visibility", [1] * len(src_pts)) for f in raw_frames],
            dtype=float,
        )
        pts_sm = _smooth_grid_tracks(pts_arr, vis_arr, window=smooth_window)
        smoothed_frames = []
        for idx, fr in enumerate(raw_frames):
            nf = dict(fr)
            nf["dst_points"] = [[round(float(x), 3), round(float(y), 3)] for x, y in pts_sm[idx]]
            smoothed_frames.append(nf)
        raw_frames = smoothed_frames

    slug = _sanitize_slug(spec.get("slug") or spec.get("id") or "adhere")
    actor_main = _resolve_actor(spec.get("actor"), slug, role="char" if mode == "per-char" else "fill")

    alignment_info: dict[str, Any] | None = None
    if mode == "tps":
        if spec.get("drawing"):
            base_drawing = str(spec["drawing"])
        elif spec.get("text") and spec.get("font"):
            t2s = ms.text_to_ass_shape(
                str(spec["text"]),
                str(spec["font"]),
                fontsize=float(spec.get("fontsize", 64.0)),
                spacing=float(spec.get("spacing", 0.0)),
                p_scale=p_scale,
                precision=precision,
                kern=bool(spec.get("kern", True)),
                normalize_origin=True,
                anchor="an7",
                shaper=str(spec.get("shaper", "auto")),
                language=str(spec.get("language", "vi")),
            )
            base_drawing = t2s["drawing"]
        else:
            raise ValueError("adhere mode='tps' requires 'drawing' or ('text' and 'font')")

        alignment_info = align_drawing_to_roi(
            base_drawing, target_roi, fit_mode=fit_mode, p_scale=p_scale, precision=precision, padding_px=padding_px
        )
        tps_spec = dict(spec)
        tps_spec.pop("mesh_track_json", None)
        tps_spec["drawing"] = alignment_info["drawing"]
        tps_spec["src_points"] = src_pts
        tps_spec["frames"] = raw_frames
        tps_spec["cadence"] = cadence
        tps_spec["actor"] = actor_main
        tps_spec["p_scale"] = p_scale
        tps_spec["precision"] = precision
        warp_res = ms.generate_tps_warp_sequence(tps_spec)
    else:
        pcw_spec = dict(spec)
        pcw_spec.pop("mesh_track_json", None)
        pcw_spec["src_points"] = src_pts
        pcw_spec["frames"] = raw_frames
        pcw_spec["cadence"] = cadence
        pcw_spec["actor"] = actor_main
        if not pcw_spec.get("chars") and pcw_spec.get("text"):
            measured = _measure_font_graphemes(
                str(pcw_spec["text"]),
                font_path=pcw_spec.get("font"),
                fontsize=float(pcw_spec.get("fontsize", 64.0)),
                spacing=float(pcw_spec.get("spacing", 0.0)),
                default_advance=float(pcw_spec.get("char_advance_px", 36.0)),
            )
            rx, ry, rw, rh = _parse_roi(target_roi)
            total_w = sum(m["advance_px"] for m in measured) if measured else 0.0
            sx_fit = 1.0
            if fit_mode == "fit" and total_w > 0.0:
                sx_fit = min(1.0, max(0.1, (rw - 2.0 * padding_px) / total_w))
            x_start = rx + 0.5 * (rw - total_w * sx_fit)
            y_mid = ry + 0.5 * rh
            pcw_spec["chars"] = [
                {
                    "char": m["char"],
                    "x": round(x_start + m["x_center"] * sx_fit, 3),
                    "y": round(y_mid, 3),
                }
                for m in measured
            ]
            alignment_info = {
                "fit_mode": fit_mode,
                "target_roi": [round(rx, 3), round(ry, 3), round(rw, 3), round(rh, 3)],
                "text_width_px": round(total_w, 3),
                "scale_x": round(sx_fit, 5),
                "used_font_metrics": bool(measured and measured[0]["used_font_metrics"]),
            }
        warp_res = ms.generate_per_char_warp(pcw_spec)

    lines = list(warp_res.get("lines", []))
    shading_rep: dict[str, Any] | None = None
    if isinstance(spec.get("fold_shading"), dict) and spec["fold_shading"].get("frames_manifest"):
        fs_spec = dict(spec["fold_shading"])
        fs_spec.setdefault("slug", slug)
        fs_spec.setdefault("cadence", cadence)
        if spec.get("mesh_track_json") and not fs_spec.get("mesh_track_json"):
            fs_spec["mesh_track_json"] = spec["mesh_track_json"]
        fs_spec.setdefault("roi", target_roi)
        fs_spec.setdefault("layer", int(spec.get("layer", 0)) + 1)
        shading_rep = generate_fold_shading_fbf(fs_spec)
        lines.extend(shading_rep.get("lines", []))

    return {
        "schema": "ass-studio.surface-adhere.v1",
        "mode": mode,
        "actor": actor_main,
        "group_key": SURFACE_GROUP_KEY,
        "cadence_applied": cadence,
        "alignment": alignment_info,
        "mesh_quality": mesh_doc.get("quality"),
        "warp_event_count": warp_res.get("event_count", 0),
        "shading_event_count": shading_rep["event_count"] if shading_rep else 0,
        "event_count": len(lines),
        "max_cmd_count": warp_res.get("max_cmd_count"),
        "budget_exceeded": warp_res.get("budget_exceeded", False),
        "warnings": warp_res.get("warnings", []),
        "events": warp_res.get("events", []),
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 5. CLI Entry Point & Self-Describing Schemas
# ---------------------------------------------------------------------------

COMMAND_SCHEMAS: dict[str, dict[str, Any]] = {
    "mesh-track": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py mesh-track",
        "output_schema": "ass-studio.mesh-track.v1",
        "required_args": ["--frames-dir", "--roi"],
        "optional_flags": ["--grid", "--ref-frame", "--backend", "--fb-thresh", "--smooth-window", "--cadence", "--range", "--fps", "--output", "--force", "--compact"],
        "minimal_example": {
            "frames_dir": "frames/",
            "roi": "100,80,240,120",
            "grid": "6x6",
            "backend": "auto",
            "smooth_window": 3,
            "cadence": 2,
            "range": [0, 30],
            "output": "mesh_track.json",
        },
        "notes": {
            "range": "Inclusive START END frame_index range for multi-shot clips; ref_frame is 0-based within the filtered range.",
            "cadence": "Tracks all consecutive frames internally for flow stability, then emits every Nth frame with end_ms stretched to next emitted frame or clip end.",
        },
    },
    "project": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py project",
        "output_schema": "ass-studio.surface-project.v1",
        "required_args": ["spec_json"],
        "optional_flags": ["--output-ass", "--output", "--template-ass", "--actor", "--fold-title", "--expanded", "--force", "--compact"],
        "spec_fields": {
            "surface": "cylinder | sphere | bicubic_fbf",
            "render_mode": "vector | per-char (bicubic_fbf requires vector)",
            "drawing": "ASS drawing string (alternative to text+font)",
            "text": "UTF-8 sign text (used with font)",
            "font": "Path to .ttf/.otf/.ttc font",
            "fontsize": "Font size in px (default 64.0)",
            "grid_4x4": "Shape (4,4,2) in row-major [row=v_idx][col=u_idx]: [0][3]=top-right (u=1,v=0), [3][0]=bottom-left (u=0,v=1)",
            "grid_keyframes": "List of {time_ms, grid_4x4} keyframes in row-major [row=v_idx][col=u_idx]",
            "prefix_tags": "Extra ASS override tags appended to each emitted event (e.g. '\\\\blur0.6\\\\bord0')",
            "lambert_shading": "Boolean; enables analytical OKLab shading on cylinder/sphere",
            "base_color_rgb": "[R, G, B] 0..255 base fill color for OKLab shading (default [255, 255, 255])",
            "ambient": "Ambient shading floor in [0, 1] (default 0.45)",
            "light_dir": "[lx, ly, lz] light direction vector (or keyframe list; default [0, -0.25, -1])",
            "max_curve_err": "Adaptive Bezier flatness tolerance in px (default 0.5; raise to 0.8-1.5 or split words for complex Vietnamese brush fonts)",
            "max_depth": "Max recursive subdivision depth (default 5)",
            "max_cmds_per_frame": "Hard per-frame command budget cap (default 600)",
            "layer": "ASS Layer integer (default 0)",
            "style": "ASS Style name (default 'Default')",
            "actor": "Optional Actor override (default SURF:<slug>.fill or .char)",
            "cadence": "Step size over frame schedule (last sampled frame holds to clip end_ms)",
        },
        "minimal_example": {
            "surface": "cylinder",
            "render_mode": "vector",
            "drawing": "m 0 0 l 160 0 160 40 0 40 c",
            "center": [960, 540],
            "radius": 200,
            "yaw_deg": [{"time_ms": 0, "value": -20}, {"time_ms": 500, "value": 20}],
            "base_color_rgb": [255, 255, 255],
            "ambient": 0.45,
            "light_dir": [0.0, -0.25, -1.0],
            "prefix_tags": "\\blur0.5",
            "max_curve_err": 0.5,
            "max_cmds_per_frame": 600,
            "layer": 0,
            "style": "Default",
            "start_ms": 0,
            "end_ms": 500,
            "fps": 23.976,
            "cadence": 2,
        },
    },
    "adhere": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py adhere",
        "output_schema": "ass-studio.surface-adhere.v1",
        "required_args": ["spec_json"],
        "optional_flags": ["--output-ass", "--output", "--template-ass", "--actor", "--fold-title", "--expanded", "--force", "--compact"],
        "spec_fields": {
            "mode": "tps | per-char",
            "mesh_track_json": "Path to ass-studio.mesh-track.v1 JSON",
            "fit_mode": "fit | center | stretch | none (default fit)",
            "grid_keyframes": "N/A (use mesh_track_json or src_points+frames)",
            "prefix_tags": "Extra ASS override tags appended to each event",
            "base_color_rgb": "[R, G, B] 0..255 (forwarded to optional fold_shading)",
            "ambient": "Ambient floor in [0, 1] (optional fold_shading)",
            "light_dir": "[lx, ly, lz] light direction (optional fold_shading)",
            "max_curve_err": "Adaptive Bezier flatness tolerance in px",
            "max_cmds_per_frame": "Per-frame command budget cap",
            "layer": "ASS Layer integer (default 0)",
            "style": "ASS Style name (default 'Default')",
        },
        "minimal_example": {
            "mode": "tps",
            "text": "ÁO",
            "font": "font.ttf",
            "fontsize": 64,
            "mesh_track_json": "mesh_track.json",
            "fit_mode": "fit",
            "cadence": 2,
            "layer": 0,
            "style": "Default",
        },
    },
    "shade-fbf": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py shade-fbf",
        "output_schema": "ass-studio.fold-shading-fbf.v1",
        "required_args": ["spec_json"],
        "optional_flags": ["--output-ass", "--output", "--template-ass", "--actor", "--fold-title", "--expanded", "--force", "--compact"],
        "spec_fields": {
            "frames_manifest": "Path to frames.json manifest",
            "mesh_track_json": "Optional mesh_track.json for per-frame ROI",
            "roi": "[x, y, w, h] target region",
            "mode": "strip | shadow-layer",
            "axis": "x | y",
            "bands": "Number of luminance strips (default 8)",
            "base_color_rgb": "[R, G, B] 0..255 base color modulated in OKLab",
            "ambient": "Ambient floor in [0, 1]",
            "light_dir": "[lx, ly, lz] light direction",
            "prefix_tags": "Extra ASS override tags",
            "layer": "ASS Layer integer (default 0)",
            "style": "ASS Style name (default 'Default')",
            "cadence": "Step size over frame schedule (last frame holds to clip end_ms)",
        },
        "minimal_example": {
            "frames_manifest": "frames/frames.json",
            "roi": [100, 80, 240, 80],
            "mode": "strip",
            "axis": "x",
            "bands": 8,
            "base_color_rgb": [240, 240, 240],
            "text": "SIGN",
            "layer": 0,
            "style": "Default",
        },
    },
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_mt = sub.add_parser("mesh-track", help="Track non-rigid grid locally (PyrLK + dense DIS fallback)")
    p_mt.add_argument("--frames-dir", help="Directory of PNG frames or frames.json manifest")
    p_mt.add_argument("--roi", help="Target ROI as x,y,w,h")
    p_mt.add_argument("--grid", default="6x6", help="Seed grid NxM (default: 6x6)")
    p_mt.add_argument("--ref-frame", type=int, default=0)
    p_mt.add_argument("--backend", choices=("auto", "pyrlk", "dis"), default="auto")
    p_mt.add_argument("--fb-thresh", type=float, default=1.5)
    p_mt.add_argument("--smooth-window", type=int, default=3)
    p_mt.add_argument("--cadence", type=int, default=1)
    p_mt.add_argument("--range", nargs=2, type=int, metavar=("START", "END"), default=None, help="Inclusive frame_index range START END for multi-shot clips (ref-frame is 0-based within range)")
    p_mt.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_mt.add_argument("--output", help="Output mesh_track.json path")
    p_mt.add_argument("--force", action="store_true")

    for cname, chelp in (
        ("project", "Project text/vector onto FBF 3D curved surface (cylinder, sphere, bicubic_fbf)"),
        ("adhere", "End-to-end non-rigid mesh adhesion with ROI/UV glyph alignment"),
        ("shade-fbf", "Generate multi-frame FBF OKLab fold luminance strips or shadow-layer"),
    ):
        pc = sub.add_parser(cname, help=chelp)
        pc.add_argument("spec_json", nargs="?", help=f"{cname} specification JSON")
        pc.add_argument("--output-ass", help="Output ASS lines or candidate .ass file")
        pc.add_argument("--output", help="Output JSON report path")
        pc.add_argument("--template-ass", help="Optional master .ass to copy headers/styles & append cleanly")
        pc.add_argument("--actor", help="Override Actor label (default: SURF:<slug>.<role>)")
        pc.add_argument("--fold-title", "--fold", dest="fold_title", help="Wrap emitted lines in an Aegisub fold")
        pc.add_argument("--expanded", action="store_true", help="Emit fold expanded instead of collapsed")
        pc.add_argument("--force", action="store_true")

    for _sp in sub.choices.values():
        agent_io.add_compact_arg(_sp)
        agent_io.add_schema_arg(_sp)

    args = parser.parse_args(argv)
    cmd = args.command
    if getattr(args, "schema", False):
        return agent_io.emit_schema(COMMAND_SCHEMAS[cmd], compact=args.compact)

    try:
        if cmd == "mesh-track":
            if not args.frames_dir or not args.roi:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "mesh-track requires --frames-dir and --roi",
                    field_path="$",
                    schema_cmd="python3 scripts/surface_warp.py mesh-track --schema",
                )
            res = run_mesh_track(
                frames_dir=args.frames_dir,
                roi=args.roi,
                out_json=args.output,
                grid=args.grid,
                ref_frame=args.ref_frame,
                backend=args.backend,
                fb_thresh=args.fb_thresh,
                smooth_window=args.smooth_window,
                cadence=args.cadence,
                frame_range=tuple(args.range) if args.range is not None else None,
                fps=args.fps,
                force=args.force,
            )
            summary = {
                "schema": res["schema"],
                "backend": res["backend"],
                "grid": res["grid"],
                "frame_count": len(res["frames"]),
                "quality": res["quality"],
                "output": res.get("output"),
            }
            agent_io.emit_json(summary if args.output else res, compact=args.compact, report_path=args.output)
            return 0

        if not args.spec_json:
            return agent_io.emit_error(
                "missing_spec_json",
                f"{cmd} requires <spec_json>",
                field_path="$.spec_json",
                schema_cmd=f"python3 scripts/surface_warp.py {cmd} --schema",
            )
        spec_path = Path(args.spec_json).resolve()
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        if args.actor:
            spec["actor"] = args.actor

        if cmd == "project":
            res = project_surface_sequence(spec)
        elif cmd == "adhere":
            res = adhere_surface_sequence(spec)
        else:
            res = generate_fold_shading_fbf(spec)

        protected = [spec_path, args.template_ass]
        if args.output_ass:
            out_ass = _preflight_write(args.output_ass, protected, force=args.force)
            fold_t = args.fold_title or spec.get("fold_name") or spec.get("fold_title")
            write_info = _write_ass_output(
                out_ass,
                res.get("lines", []),
                template_ass=args.template_ass,
                fold_title=fold_t,
                group_key=SURFACE_GROUP_KEY,
                collapsed=not args.expanded,
            )
            res["ass_output"] = write_info

        if args.output:
            out_rep = _preflight_write(args.output, protected, force=args.force)
            out_rep.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        if cmd == "shade-fbf" and agent_io.is_compact(args.compact):
            emit_payload = {k: v for k, v in res.items() if k != "lines"}
            emit_payload["line_count"] = len(res.get("lines", []))
            if args.output_ass:
                emit_payload["output_ass"] = str(Path(args.output_ass).resolve())
            agent_io.emit_json(emit_payload, compact=True, report_path=args.output)
        else:
            agent_io.emit_json(res, compact=args.compact, report_path=args.output)
        return 0
    except (ValueError, KeyError, OSError, RuntimeError, json.JSONDecodeError) as exc:
        return agent_io.emit_error(
            "surface_warp_error",
            str(exc),
            schema_cmd=f"python3 scripts/surface_warp.py {cmd} --schema",
        )


if __name__ == "__main__":
    sys.exit(main())
