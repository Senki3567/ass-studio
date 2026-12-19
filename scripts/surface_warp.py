#!/usr/bin/env python3
"""Curved, spherical, and non-rigid surface modeling & FBF adhesion for ASS Studio.

Provides a deterministic, end-to-end pipeline for signs placed on complex anime surfaces
whose angle and deformation change frame-by-frame (bottles, pillars, spheres, cheeks,
helmets, cloth, fluttering flags):

  mesh-track  Local CPU non-rigid grid tracker (PyrLK + dense DIS optical flow +
              temporal smoothing + visibility/Jacobian health diagnostics). Emits
              `ass-studio.mesh-track.v1` compatible with `tps-warp` / `per-char-warp`.
  project     Parametric 3D curved surface projector (`cylinder`, `sphere`,
              `bicubic_fbf`, `dense_mesh`, `ribbon_fbf`) with FBF keyframes,
              optional 2D carrier-track composition, adaptive cubic Bezier
              subdivision, automatic hole-safe unified-surface chunk splitting,
              limb culling, optional Lambertian OKLab shading, and `vector` /
              `per-char` emission.
  auto-ribbon Automated deterministic ribbon extraction pipeline (cadence
              deduplication, dense N-col centerline/bound extraction, height
              regularization, optional crease-preserving paint-over, stability
              metrics, and all-unique-frames QA contact sheet PNG).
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


def _catmull_rom_blend(p0, p1, p2, p3, f: float):
    f2 = f * f
    f3 = f2 * f
    return 0.5 * (
        (2.0 * p1)
        + (-p0 + p2) * f
        + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * f2
        + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * f3
    )


def _catmull_rom_1d(arr, t01: float):
    """Evaluate uniform Catmull-Rom spline with linear ghost endpoints for `arr` shape (N, ...)."""
    np = _numpy()
    n = int(arr.shape[0])
    if n == 1:
        return arr[0].copy()
    t = max(0.0, min(1.0, float(t01)))
    if n == 2:
        return (1.0 - t) * arr[0] + t * arr[1]
    s = t * (n - 1)
    i = min(int(math.floor(s)), n - 2)
    f = s - i
    p1 = arr[i]
    p2 = arr[i + 1]
    p0 = (2.0 * arr[0] - arr[1]) if i == 0 else arr[i - 1]
    p3 = (2.0 * arr[-1] - arr[-2]) if i + 2 >= n else arr[i + 2]
    return _catmull_rom_blend(p0, p1, p2, p3, f)


def _eval_dense_mesh(u01: float, v01: float, grid_mesh, interp: str = "catmull_rom") -> tuple[float, float]:
    """Evaluate arbitrary (Nv, Nu, 2) row-major `[row=v][col=u]` mesh at (u01, v01).

    Supports smooth C1 `catmull_rom` (O(1) local 4x4 window, exact node interpolation)
    and piecewise `bilinear` interpolation.
    """
    np = _numpy()
    nv, nu = int(grid_mesh.shape[0]), int(grid_mesh.shape[1])
    u = max(0.0, min(1.0, float(u01)))
    v = max(0.0, min(1.0, float(v01)))
    mode = str(interp or "catmull_rom").lower()

    if mode == "bilinear" or (nv == 2 and nu == 2):
        su = u * (nu - 1)
        sv = v * (nv - 1)
        iu = min(int(math.floor(su)), nu - 2)
        iv = min(int(math.floor(sv)), nv - 2)
        fu = su - iu
        fv = sv - iv
        top = (1.0 - fu) * grid_mesh[iv, iu] + fu * grid_mesh[iv, iu + 1]
        bot = (1.0 - fu) * grid_mesh[iv + 1, iu] + fu * grid_mesh[iv + 1, iu + 1]
        pt = (1.0 - fv) * top + fv * bot
        return float(pt[0]), float(pt[1])

    if mode != "catmull_rom":
        raise ValueError(f"Unsupported dense_mesh interp {interp!r} (choose catmull_rom or bilinear)")

    # O(1) separable Catmull-Rom: evaluate along u on the up to 4 active rows, then along v.
    sv = v * (nv - 1)
    iv = min(int(math.floor(sv)), nv - 2)
    fv = sv - iv

    def _row_u(row_arr):
        return _catmull_rom_1d(row_arr, u)

    r1 = _row_u(grid_mesh[iv])
    r2 = _row_u(grid_mesh[iv + 1])
    if nv == 2:
        pt = (1.0 - fv) * r1 + fv * r2
        return float(pt[0]), float(pt[1])
    r0 = (2.0 * r1 - r2) if iv == 0 else _row_u(grid_mesh[iv - 1])
    r3 = (2.0 * r2 - r1) if iv + 2 >= nv else _row_u(grid_mesh[iv + 2])
    pt = _catmull_rom_blend(r0, r1, r2, r3, fv)
    return float(pt[0]), float(pt[1])


def _smooth_1d_gaussian(arr, sigma: float):
    """Pure-NumPy edge-padded 1D Gaussian filter along axis 0."""
    np = _numpy()
    a = np.asarray(arr, dtype=float)
    sig = float(sigma)
    if sig <= 1e-4 or a.shape[0] < 3:
        return a.copy()
    radius = max(1, int(math.ceil(sig * 3.0)))
    xs = np.arange(-radius, radius + 1, dtype=float)
    kernel = np.exp(-0.5 * (xs / sig) ** 2)
    kernel /= np.sum(kernel)
    if a.ndim == 1:
        padded = np.pad(a, radius, mode="edge")
        return np.convolve(padded, kernel, mode="valid")
    out = np.empty_like(a)
    for col in range(a.shape[1]):
        padded = np.pad(a[:, col], radius, mode="edge")
        out[:, col] = np.convolve(padded, kernel, mode="valid")
    return out


def _regularize_ribbon_heights(
    h_raw,
    *,
    mode: str = "regularized",
    smooth_frac: float = 0.22,
    max_height_ratio: float = 1.20,
    target_height: float | None = None,
):
    """Regularize local ribbon heights so cloth folds/sleeves never balloon letters."""
    np = _numpy()
    h = np.maximum(1.0, np.asarray(h_raw, dtype=float))
    h_mode = str(mode or "regularized").lower()
    if h_mode == "raw":
        return h
    h_med = float(target_height) if (target_height is not None and float(target_height) > 0.0) else float(np.median(h))
    h_med = max(1.0, h_med)
    if h_mode == "constant":
        return np.full_like(h, h_med)
    if h_mode != "regularized":
        raise ValueError(f"Unsupported height_mode {mode!r} (choose regularized, constant, raw)")
    # Clip extreme spikes before smoothing so hand/sleeve outliers don't skew the mean.
    h_clip = np.clip(h, h_med / 2.2, h_med * 2.2)
    sigma_idx = max(0.0, float(smooth_frac)) * max(1, h.shape[0] - 1)
    h_sm = _smooth_1d_gaussian(h_clip, sigma_idx)
    ratio = max(1.0, float(max_height_ratio))
    half_log = math.sqrt(ratio)
    return np.clip(h_sm, max(1.0, h_med / half_log), h_med * half_log)


def _sample_polyline_catmull(pts, n_samples: int):
    np = _numpy()
    p = np.asarray(pts, dtype=float)
    if p.shape[0] < 2:
        raise ValueError("Ribbon polyline requires at least 2 points")
    ts = np.linspace(0.0, 1.0, max(2, int(n_samples)))
    return np.asarray([_catmull_rom_1d(p, float(t)) for t in ts], dtype=float)


def _build_ribbon_table(
    frame_ribbon: dict[str, Any],
    *,
    height_mode: str = "regularized",
    height_smooth: float = 0.22,
    max_height_ratio: float = 1.20,
    target_height: float | None = None,
    normal_mode: str = "perpendicular",
    dense_samples: int = 256,
) -> dict[str, Any]:
    """Build exact arc-length parameterized ribbon lookup table from `top`+`bottom` or `centerline`+`height`."""
    np = _numpy()
    chord_raw = None
    explicit_normals = None

    if frame_ribbon.get("top") is not None and frame_ribbon.get("bottom") is not None:
        top = np.asarray(frame_ribbon["top"], dtype=float)
        bot = np.asarray(frame_ribbon["bottom"], dtype=float)
        if top.ndim != 2 or top.shape[1] != 2 or bot.shape != top.shape or top.shape[0] < 2:
            raise ValueError(f"Ribbon top/bottom must have matching shape (N>=2, 2); got {top.shape} and {bot.shape}")
        center_raw = 0.5 * (top + bot)
        chord_raw = bot - top
        h_raw = np.linalg.norm(chord_raw, axis=1)
    elif frame_ribbon.get("centerline") is not None:
        center_raw = np.asarray(frame_ribbon["centerline"], dtype=float)
        if center_raw.ndim != 2 or center_raw.shape[1] != 2 or center_raw.shape[0] < 2:
            raise ValueError(f"Ribbon centerline must have shape (N>=2, 2); got {center_raw.shape}")
        h_val = frame_ribbon.get("height", 80.0)
        if np.ndim(h_val) == 0:
            h_raw = np.full((center_raw.shape[0],), max(1.0, float(h_val)), dtype=float)
        else:
            h_raw = np.asarray(h_val, dtype=float)
            if h_raw.shape != (center_raw.shape[0],):
                raise ValueError(f"Ribbon height length {h_raw.shape} must match centerline length {center_raw.shape[0]}")
        if frame_ribbon.get("normals") is not None:
            explicit_normals = np.asarray(frame_ribbon["normals"], dtype=float)
            if explicit_normals.shape != center_raw.shape:
                raise ValueError(f"Ribbon normals shape {explicit_normals.shape} must match centerline {center_raw.shape}")
    else:
        raise ValueError("Ribbon frame requires ('top' and 'bottom') or 'centerline' (+ optional 'height'/'normals')")

    n_dense = max(int(dense_samples), int(center_raw.shape[0]) * 12)
    c_dense = _sample_polyline_catmull(center_raw, n_dense)
    t_param = np.linspace(0.0, 1.0, center_raw.shape[0])
    t_dense = np.linspace(0.0, 1.0, n_dense)
    h_dense_raw = np.interp(t_dense, t_param, h_raw)

    # Exact cumulative arc-length along the smooth centerline
    diffs = np.diff(c_dense, axis=0)
    seg_lens = np.linalg.norm(diffs, axis=1)
    s_grid = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total_len = float(s_grid[-1])
    if total_len < 1e-4:
        raise ValueError("Ribbon centerline has zero arc length")

    # Unit tangents via central differences
    tang = np.zeros_like(c_dense)
    tang[0] = c_dense[1] - c_dense[0]
    tang[-1] = c_dense[-1] - c_dense[-2]
    if n_dense > 2:
        tang[1:-1] = c_dense[2:] - c_dense[:-2]
    t_norms = np.linalg.norm(tang, axis=1, keepdims=True)
    tang = tang / np.maximum(1e-9, t_norms)

    # Smooth unit normals (screen y-down: (-ty, tx) points "down" for left->right tangent)
    n_mode = str(normal_mode or "perpendicular").lower()
    if explicit_normals is not None:
        nx = np.interp(t_dense, t_param, explicit_normals[:, 0])
        ny = np.interp(t_dense, t_param, explicit_normals[:, 1])
        normals = np.stack([nx, ny], axis=1)
        normals = normals / np.maximum(1e-9, np.linalg.norm(normals, axis=1, keepdims=True))
    elif n_mode == "vertical_chord" and chord_raw is not None:
        cx = np.interp(t_dense, t_param, chord_raw[:, 0])
        cy = np.interp(t_dense, t_param, chord_raw[:, 1])
        chord_d = _smooth_1d_gaussian(np.stack([cx, cy], axis=1), max(1.0, n_dense * 0.02))
        normals = chord_d / np.maximum(1e-9, np.linalg.norm(chord_d, axis=1, keepdims=True))
    else:
        if n_mode not in ("perpendicular", "vertical_chord"):
            raise ValueError(f"Unsupported normal_mode {normal_mode!r} (choose perpendicular or vertical_chord)")
        normals = np.stack([-tang[:, 1], tang[:, 0]], axis=1)
        # Lightly smooth tangents/normals so sharp S-waves stay visually organic
        normals = _smooth_1d_gaussian(normals, max(0.0, n_dense * 0.015))
        normals = normals / np.maximum(1e-9, np.linalg.norm(normals, axis=1, keepdims=True))
        if chord_raw is not None:
            chord_mid = np.stack([
                np.interp(t_dense, t_param, chord_raw[:, 0]),
                np.interp(t_dense, t_param, chord_raw[:, 1]),
            ], axis=1)
            dot_med = float(np.median(np.sum(normals * chord_mid, axis=1)))
            if dot_med < 0.0:
                normals = -normals
        elif float(np.median(normals[:, 1])) < 0.0:
            normals = -normals

    # Regularize heights parameterized by uniform arc-length so smoothing is metric-consistent
    s_uniform = np.linspace(0.0, total_len, n_dense)
    h_u = np.interp(s_uniform, s_grid, h_dense_raw)
    h_u_reg = _regularize_ribbon_heights(
        h_u,
        mode=height_mode,
        smooth_frac=height_smooth,
        max_height_ratio=max_height_ratio,
        target_height=target_height,
    )
    h_reg = np.interp(s_grid, s_uniform, h_u_reg)
    return {
        "s_grid": s_grid,
        "length": total_len,
        "center": c_dense,
        "tangent": tang,
        "normal": normals,
        "height": h_reg,
        "height_median": float(np.median(h_reg)),
        "height_raw_median": float(np.median(h_raw)),
    }


def _eval_ribbon_point(table: dict[str, Any], s_pt: float, v_off: float, h_scale: float = 1.0) -> tuple[float, float]:
    """Evaluate a point at arc-length `s_pt` and normalized offset `v_off` (in [-0.5, 0.5]) on a ribbon table."""
    np = _numpy()
    s_grid = table["s_grid"]
    total_len = table["length"]
    if s_pt < 0.0:
        cx, cy = table["center"][0] + s_pt * table["tangent"][0]
        nx, ny = table["normal"][0]
        h_loc = float(table["height"][0])
    elif s_pt > total_len:
        cx, cy = table["center"][-1] + (s_pt - total_len) * table["tangent"][-1]
        nx, ny = table["normal"][-1]
        h_loc = float(table["height"][-1])
    else:
        cx = float(np.interp(s_pt, s_grid, table["center"][:, 0]))
        cy = float(np.interp(s_pt, s_grid, table["center"][:, 1]))
        nx = float(np.interp(s_pt, s_grid, table["normal"][:, 0]))
        ny = float(np.interp(s_pt, s_grid, table["normal"][:, 1]))
        nlen = math.hypot(nx, ny)
        if nlen > 1e-9:
            nx /= nlen
            ny /= nlen
        h_loc = float(np.interp(s_pt, s_grid, table["height"]))
    off = float(v_off) * h_loc * float(h_scale)
    return cx + off * nx, cy + off * ny


def _interp_ribbon_frame(kf_a: dict[str, Any], kf_b: dict[str, Any], u: float) -> dict[str, Any]:
    """Linearly interpolate two ribbon keyframe dicts when vertex counts match."""
    np = _numpy()
    if u <= 0.0:
        return kf_a
    if u >= 1.0:
        return kf_b
    if kf_a.get("top") is not None and kf_a.get("bottom") is not None and kf_b.get("top") is not None and kf_b.get("bottom") is not None:
        ta, tb = np.asarray(kf_a["top"], dtype=float), np.asarray(kf_b["top"], dtype=float)
        ba, bb = np.asarray(kf_a["bottom"], dtype=float), np.asarray(kf_b["bottom"], dtype=float)
        if ta.shape == tb.shape and ba.shape == bb.shape:
            return {"top": ta + u * (tb - ta), "bottom": ba + u * (bb - ba)}
    if kf_a.get("centerline") is not None and kf_b.get("centerline") is not None:
        ca, cb = np.asarray(kf_a["centerline"], dtype=float), np.asarray(kf_b["centerline"], dtype=float)
        if ca.shape == cb.shape:
            ha = np.asarray(kf_a.get("height", 80.0), dtype=float)
            hb = np.asarray(kf_b.get("height", 80.0), dtype=float)
            if ha.ndim == 0:
                ha = np.full((ca.shape[0],), float(ha))
            if hb.ndim == 0:
                hb = np.full((cb.shape[0],), float(hb))
            out: dict[str, Any] = {"centerline": ca + u * (cb - ca), "height": ha + u * (hb - ha)}
            if kf_a.get("normals") is not None and kf_b.get("normals") is not None:
                na, nb = np.asarray(kf_a["normals"], dtype=float), np.asarray(kf_b["normals"], dtype=float)
                if na.shape == nb.shape:
                    out["normals"] = na + u * (nb - na)
            return out
    return kf_a if u < 0.5 else kf_b


def _point_in_poly_even_odd(px: float, py: float, poly: Sequence[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    if n < 3:
        return False
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        if (y2 > py) != (y1 > py):
            x_int = (x1 - x2) * (py - y2) / (y1 - y2) + x2
            if px < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _split_drawing_into_components(drawing_str: str, p_scale: int = 1) -> list[dict[str, Any]]:
    """Split an ASS drawing into hole-safe glyph components ordered left-to-right.

    Uses exact even-odd point-in-polygon nesting so inner letter holes (A, D, Đ, O, R, B...)
    ALWAYS remain grouped with their outer contour while neighboring characters stay separable
    for balanced `max_cmds_per_frame` chunking.
    """
    ms = _motion_studio()
    scale_f = float(1 << (max(1, int(p_scale)) - 1))
    cmds = ms._expand_drawing_commands(drawing_str)
    if not cmds:
        return []

    subpaths: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for c in cmds:
        if c["cmd"] in ("m", "n") and cur:
            subpaths.append(cur)
            cur = [c]
        else:
            cur.append(c)
    if cur:
        subpaths.append(cur)
    if len(subpaths) == 1:
        return [{"cmds": subpaths[0], "cmd_count": len(subpaths[0]), "x_center": 0.0}]

    # Extract bbox + sampled polyline per subpath for exact nesting tests
    meta: list[dict[str, Any]] = []
    for sp in subpaths:
        poly: list[tuple[float, float]] = []
        all_pts: list[tuple[float, float]] = []
        prev: tuple[float, float] | None = None
        for c in sp:
            kind = c["cmd"]
            if kind in ("m", "n", "l"):
                pt = (float(c["pts"][0][0]) / scale_f, float(c["pts"][0][1]) / scale_f)
                poly.append(pt)
                all_pts.append(pt)
                prev = pt
            elif kind == "b":
                p1 = (float(c["pts"][0][0]) / scale_f, float(c["pts"][0][1]) / scale_f)
                p2 = (float(c["pts"][1][0]) / scale_f, float(c["pts"][1][1]) / scale_f)
                p3 = (float(c["pts"][2][0]) / scale_f, float(c["pts"][2][1]) / scale_f)
                all_pts.extend((p1, p2, p3))
                if prev is not None:
                    for t in (0.25, 0.5, 0.75, 1.0):
                        u = 1.0 - t
                        bx = u**3 * prev[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
                        by = u**3 * prev[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
                        poly.append((bx, by))
                else:
                    poly.append(p3)
                prev = p3
        if not all_pts:
            continue
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
        area = (xmax - xmin) * (ymax - ymin)
        meta.append({
            "cmds": sp,
            "poly": poly,
            "bbox": (xmin, ymin, xmax, ymax),
            "area": area,
            "cx": 0.5 * (xmin + xmax),
            "cy": 0.5 * (ymin + ymax),
        })

    n = len(meta)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    # Sort descending by bbox area so candidate containers are checked cleanly
    order = sorted(range(n), key=lambda idx: meta[idx]["area"], reverse=True)
    tol = 0.5
    for pos, ia in enumerate(order):
        ax0, ay0, ax1, ay1 = meta[ia]["bbox"]
        apoly = meta[ia]["poly"]
        if len(apoly) < 3:
            continue
        for ib in order[pos + 1:]:
            if _find(ia) == _find(ib):
                continue
            bx0, by0, bx1, by1 = meta[ib]["bbox"]
            if bx0 < ax0 - tol or bx1 > ax1 + tol or by0 < ay0 - tol or by1 > ay1 + tol:
                continue
            bpoly = meta[ib]["poly"]
            if not bpoly:
                continue
            # Check a vertex (and midpoint fallback) of inner contour inside outer contour
            px, py = bpoly[0]
            if _point_in_poly_even_odd(px, py, apoly):
                _union(ia, ib)
            elif len(bpoly) >= 2:
                mx, my = bpoly[len(bpoly) // 2]
                if _point_in_poly_even_odd(mx, my, apoly):
                    _union(ia, ib)

    groups: dict[int, list[dict[str, Any]]] = {}
    for idx in range(n):
        groups.setdefault(_find(idx), []).append(meta[idx])

    components: list[dict[str, Any]] = []
    for members in groups.values():
        merged_cmds: list[dict[str, Any]] = []
        xmin = min(m["bbox"][0] for m in members)
        xmax = max(m["bbox"][2] for m in members)
        ymin = min(m["bbox"][1] for m in members)
        ymax = max(m["bbox"][3] for m in members)
        for m in members:
            merged_cmds.extend(m["cmds"])
        components.append({
            "cmds": merged_cmds,
            "cmd_count": len(merged_cmds),
            "x_center": 0.5 * (xmin + xmax),
            "y_center": 0.5 * (ymin + ymax),
            "bbox": (xmin, ymin, xmax, ymax),
        })
    components.sort(key=lambda c: (c["x_center"], c["y_center"]))
    return components


def _pack_balanced_chunks(comp_cmd_lists: list[list[dict[str, Any]]], max_cmds: int) -> list[list[dict[str, Any]]]:
    """Greedily pack ordered glyph component command lists into balanced chunks <= `max_cmds`."""
    total = sum(len(cl) for cl in comp_cmd_lists)
    if total <= max_cmds or len(comp_cmd_lists) <= 1:
        merged: list[dict[str, Any]] = []
        for cl in comp_cmd_lists:
            merged.extend(cl)
        return [merged] if merged else []
    n_target = max(2, int(math.ceil(total / max(1, max_cmds))))
    target_size = total / float(n_target)
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for idx, cl in enumerate(comp_cmd_lists):
        if cur and (len(cur) + len(cl) > max_cmds):
            chunks.append(cur)
            cur = list(cl)
            continue
        remaining_after = len(comp_cmd_lists) - idx - 1
        chunks_needed_after = max(0, n_target - len(chunks) - 1)
        if cur and chunks_needed_after > 0 and remaining_after >= chunks_needed_after:
            # Split near balanced target if staying well within budget
            if abs((len(cur) + len(cl)) - target_size) > abs(len(cur) - target_size) and len(cur) >= 0.45 * target_size:
                chunks.append(cur)
                cur = list(cl)
                continue
        cur.extend(cl)
    if cur:
        chunks.append(cur)
    return chunks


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


def _midpoint_boundary_ms(prev_pts_ms: float | None, cur_pts_ms: float, *, is_first_clip_frame: bool = False) -> int:
    """Snap a frame transition boundary to the nearest 10ms ASS centisecond midpoint.

    Avoids the 23.976fps `floor(pts_ms / 10)` bug where e.g. `f111` (`4629.625ms`,
    rounded `4630`) landed at `0:00:04.63` (10ms late so libass rendered `f108`).
    Midpoint `round(0.5 * (prev + cur) / 10) * 10` yields `4610ms` (`0:00:04.61`).
    """
    if is_first_clip_frame or prev_pts_ms is None:
        return max(0, int(round(float(cur_pts_ms) / 10.0) * 10))
    mid = 0.5 * (float(prev_pts_ms) + float(cur_pts_ms))
    return max(0, int(round(mid / 10.0) * 10))


def _resolve_frame_schedule(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Build frame schedule [{frame_index, time_ms, end_ms}, ...] from spec."""
    cadence = max(1, int(spec.get("cadence", 1)))
    timing_mode = str(spec.get("timing_mode", "raw")).lower()
    if spec.get("frames"):
        raw = list(spec["frames"])
    elif spec.get("frames_manifest"):
        recs = _load_frame_records(spec["frames_manifest"], fps=float(spec.get("fps", 24000.0 / 1001.0)))
        fps_f = float(spec.get("fps", 24000.0 / 1001.0))
        step_default = max(1, int(round(1000.0 / max(1e-6, fps_f))))
        raw = []
        for i, r in enumerate(recs):
            if timing_mode == "midpoint":
                t0 = 0 if (i == 0 and int(r["frame_index"]) == 0) else _midpoint_boundary_ms(
                    recs[i - 1]["time_ms"] if i > 0 else float(r["time_ms"]) - step_default,
                    r["time_ms"],
                )
                end_ms = (
                    _midpoint_boundary_ms(r["time_ms"], recs[i + 1]["time_ms"])
                    if i + 1 < len(recs)
                    else int(round((float(r["time_ms"]) + step_default) / 10.0) * 10)
                )
            else:
                t0 = r["time_ms"]
                end_ms = recs[i + 1]["time_ms"] if i + 1 < len(recs) else r["time_ms"] + step_default
            raw.append({"frame_index": r["frame_index"], "time_ms": t0, "end_ms": end_ms, "file": r["file"]})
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
    vis_grid = np.ones((nv, nu), dtype=np.float64)
    return {
        "pts_2d": pts_2d,
        "normals": n_grid,
        "depth_grid": d_grid,
        "visibility": vis_grid,
    }


def _eval_depth_mesh(
    u01: float,
    v01: float,
    pts_2d,
    normals,
    visibility=None,
    interp: str = "catmull_rom",
) -> tuple[float, float, float, float, float, float]:
    """Interpolate `(x, y, nx, ny, nz, vis)` on a dense row-major `(Nv, Nu)` depth surface grid.

    Normals use `"toward_camera_pos_z"` convention (`nz > 0` faces camera) and are renormalized
    to unit length after interpolation.
    """
    np = _numpy()
    u = max(0.0, min(1.0, float(u01)))
    v = max(0.0, min(1.0, float(v01)))
    sx, sy = _eval_dense_mesh(u, v, pts_2d, interp=interp)

    nv, nu = normals.shape[0], normals.shape[1]
    uf = u * (nu - 1)
    vf = v * (nv - 1)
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
    return sx, sy, float(n_vec[0]), float(n_vec[1]), float(n_vec[2]), float(vis)


def project_surface_sequence(spec: dict[str, Any]) -> dict[str, Any]:
    """Project text or vector drawing onto a curved 3D/non-rigid surface FBF.

    Supported `surface` values: `cylinder`, `sphere`, `bicubic_fbf`, `dense_mesh`, `ribbon_fbf`, `depth_mesh`.
    Automatically splits vector drawings exceeding `max_cmds_per_frame` into balanced,
    hole-safe glyph chunks that ALL warp through the exact same unified surface & UV layout.
    """
    np = _numpy()
    ms = _motion_studio()
    surface = str(spec.get("surface", "cylinder")).lower()
    if surface not in ("cylinder", "sphere", "bicubic_fbf", "dense_mesh", "ribbon_fbf", "depth_mesh"):
        raise ValueError(
            f"Unsupported surface {surface!r} (choose cylinder, sphere, bicubic_fbf, dense_mesh, ribbon_fbf, depth_mesh)"
        )
    render_mode = str(spec.get("render_mode", "vector")).lower()
    if render_mode not in ("vector", "per-char"):
        raise ValueError(f"Unsupported render_mode {render_mode!r} (choose vector or per-char)")

    p_scale = int(spec.get("p_scale", 1))
    precision = int(spec.get("precision", 2))
    scale_f = float(1 << (max(1, p_scale) - 1))
    max_curve_err = float(spec.get("max_curve_err", 0.5))
    max_depth = int(spec.get("max_depth", 5))
    max_cmds = int(spec.get("max_cmds_per_frame", 600))
    auto_chunk = bool(spec.get("auto_chunk", True))
    camera_dist = float(spec.get("camera_dist", CAMERA_DIST_DEFAULT))
    cull_cos = float(spec.get("cull_nz_threshold", -0.05))  # cylinder/sphere: nz < 0 faces camera; cull when nz > cull_cos
    normal_cull_cos = float(spec.get("normal_cull_cos", 0.10))  # depth_mesh: nz > 0 faces camera; cull when nz < normal_cull_cos
    enable_shading = bool(spec.get("shading", spec.get("lambert_shading", False)))
    ambient = float(spec.get("ambient", 0.45))
    base_rgb = [float(c) for c in spec.get("base_color_rgb", [255, 255, 255])]

    style = str(spec.get("style", "Default"))
    layer = int(spec.get("layer", 0))
    slug = _sanitize_slug(spec.get("slug") or spec.get("id") or surface)
    actor_fill = _resolve_actor(spec.get("actor"), slug, role="char" if render_mode == "per-char" else "fill")
    prefix_tags = str(spec.get("prefix_tags", ""))

    # Load ribbon_json directly if provided (ass-studio.auto-ribbon.v1)
    loaded_ribbon_doc: dict[str, Any] | None = None
    if surface == "ribbon_fbf" and spec.get("ribbon_json"):
        rj_path = Path(str(spec["ribbon_json"])).resolve()
        loaded_ribbon_doc = json.loads(rj_path.read_text(encoding="utf-8"))
        if not spec.get("frames") and loaded_ribbon_doc.get("frames"):
            spec = dict(spec)
            spec["frames"] = [
                {
                    "frame_index": int(rf["frame_index"]),
                    "time_ms": int(rf["time_ms"]),
                    "end_ms": int(rf["end_ms"]),
                }
                for rf in loaded_ribbon_doc["frames"]
                if not rf.get("empty", False)
            ]

    # Load depth_json / depth_frames / depth_png directly if surface == "depth_mesh"
    loaded_depth_doc: dict[str, Any] | None = None
    depth_kfs: list[dict[str, Any]] = []
    if surface == "depth_mesh":
        if spec.get("depth_json"):
            dj_path = Path(str(spec["depth_json"])).resolve()
            loaded_depth_doc = json.loads(dj_path.read_text(encoding="utf-8"))
            conv = str(loaded_depth_doc.get("normal_convention", "toward_camera_pos_z"))
            if conv != "toward_camera_pos_z":
                raise ValueError(f"Unsupported normal_convention {conv!r} (expected 'toward_camera_pos_z')")
            raw_dkfs = loaded_depth_doc.get("frames", [])
            if not raw_dkfs:
                raise ValueError("depth_json contains no frames")
            if not spec.get("frames"):
                spec = dict(spec)
                spec["frames"] = [
                    {
                        "frame_index": int(df.get("frame_index", i)),
                        "time_ms": int(df.get("time_ms", 0)),
                        "end_ms": int(df.get("end_ms", int(df.get("time_ms", 0)) + 42)),
                    }
                    for i, df in enumerate(raw_dkfs)
                ]
            for i, df in enumerate(raw_dkfs):
                pts2 = np.asarray(df["pts_2d"], dtype=float)
                nrm = np.asarray(df["normals"], dtype=float)
                if pts2.ndim != 3 or pts2.shape[2] != 2 or pts2.shape[0] < 2 or pts2.shape[1] < 2:
                    raise ValueError(f"depth_mesh pts_2d must have shape (Nv>=2, Nu>=2, 2), got {pts2.shape}")
                if nrm.shape != (pts2.shape[0], pts2.shape[1], 3):
                    raise ValueError(f"depth_mesh normals must have shape {(pts2.shape[0], pts2.shape[1], 3)}, got {nrm.shape}")
                n_len = np.maximum(1e-9, np.linalg.norm(nrm, axis=-1, keepdims=True))
                vis = np.asarray(df["visibility"], dtype=float) if df.get("visibility") is not None else np.ones(pts2.shape[:2], dtype=float)
                depth_kfs.append({
                    "time_ms": float(df.get("time_ms", 0)),
                    "pts_2d": pts2,
                    "normals": nrm / n_len,
                    "visibility": vis,
                })
        elif spec.get("depth_frames"):
            raw_dkfs = spec["depth_frames"]
            if not spec.get("frames"):
                spec = dict(spec)
                spec["frames"] = [
                    {
                        "frame_index": int(df.get("frame_index", i)),
                        "time_ms": int(df.get("time_ms", 0)),
                        "end_ms": int(df.get("end_ms", int(df.get("time_ms", 0)) + 42)),
                    }
                    for i, df in enumerate(raw_dkfs)
                ]
            for i, df in enumerate(raw_dkfs):
                pts2 = np.asarray(df["pts_2d"], dtype=float)
                nrm = np.asarray(df["normals"], dtype=float)
                if pts2.ndim != 3 or pts2.shape[2] != 2 or pts2.shape[0] < 2 or pts2.shape[1] < 2:
                    raise ValueError(f"depth_mesh pts_2d must have shape (Nv>=2, Nu>=2, 2), got {pts2.shape}")
                if nrm.shape != (pts2.shape[0], pts2.shape[1], 3):
                    raise ValueError(f"depth_mesh normals must have shape {(pts2.shape[0], pts2.shape[1], 3)}, got {nrm.shape}")
                n_len = np.maximum(1e-9, np.linalg.norm(nrm, axis=-1, keepdims=True))
                vis = np.asarray(df["visibility"], dtype=float) if df.get("visibility") is not None else np.ones(pts2.shape[:2], dtype=float)
                depth_kfs.append({
                    "time_ms": float(df.get("time_ms", 0)),
                    "pts_2d": pts2,
                    "normals": nrm / n_len,
                    "visibility": vis,
                })
        elif spec.get("depth_png"):
            dp_raw = spec["depth_png"]
            d_grid_raw = spec.get("depth_grid_size", [24, 24])
            d_grid_shape = (int(d_grid_raw[0]), int(d_grid_raw[1]))
            d_play_res = (float(spec["play_res"][0]), float(spec["play_res"][1])) if spec.get("play_res") else None
            d_roi = spec.get("roi")
            d_fx = float(spec["fx"]) if spec.get("fx") is not None else None
            d_fy = float(spec["fy"]) if spec.get("fy") is not None else None
            d_sigma = float(spec.get("depth_smooth_sigma", 1.0))
            d_scale = float(spec.get("depth_scale", 1.0))
            d_invert = bool(spec.get("invert_depth", spec.get("depth_is_disparity", False)))
            if isinstance(dp_raw, (str, Path)):
                tmp_sched = _resolve_frame_schedule(spec)
                loaded = _load_depth_png_frame(
                    dp_raw, roi=d_roi, fx=d_fx, fy=d_fy, grid_shape=d_grid_shape,
                    smooth_sigma=d_sigma, depth_scale=d_scale, invert_depth=d_invert, play_res=d_play_res,
                )
                depth_kfs.append({"time_ms": float(tmp_sched[0]["time_ms"]), **loaded})
            elif isinstance(dp_raw, list):
                if not dp_raw:
                    raise ValueError("depth_png list must not be empty")
                synth_frames = []
                for i, entry in enumerate(dp_raw):
                    if isinstance(entry, dict):
                        ep = entry["path"]
                        t0 = int(entry.get("time_ms", i * 42))
                        t1 = int(entry.get("end_ms", t0 + 42))
                        fidx = int(entry.get("frame_index", i))
                    else:
                        ep = entry
                        t0 = i * 42
                        t1 = (i + 1) * 42
                        fidx = i
                    loaded = _load_depth_png_frame(
                        ep, roi=d_roi, fx=d_fx, fy=d_fy, grid_shape=d_grid_shape,
                        smooth_sigma=d_sigma, depth_scale=d_scale, invert_depth=d_invert, play_res=d_play_res,
                    )
                    depth_kfs.append({"time_ms": float(t0), **loaded})
                    synth_frames.append({"frame_index": fidx, "time_ms": t0, "end_ms": t1})
                if not spec.get("frames"):
                    spec = dict(spec)
                    spec["frames"] = synth_frames
            else:
                raise ValueError("depth_png must be a file path string or list of paths/dicts")
        else:
            raise ValueError("depth_mesh requires 'depth_json', 'depth_frames', or 'depth_png'")
        depth_kfs.sort(key=lambda k: float(k["time_ms"]))

    frames = _resolve_frame_schedule(spec)
    carrier_map = _load_carrier_track(spec.get("carrier_track_json"))

    # Resolve parametric controls (either static values or keyframe lists)
    default_light = [0.0, -0.25, 1.0] if surface == "depth_mesh" else [0.0, -0.25, -1.0]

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
            "light_dir": _interp_param(t_ms, spec.get("light_dir"), default_light),
        }

    def _interp_depth_frame(t_ms: float) -> dict[str, Any]:
        if len(depth_kfs) == 1 or t_ms <= float(depth_kfs[0]["time_ms"]):
            return depth_kfs[0]
        if t_ms >= float(depth_kfs[-1]["time_ms"]):
            return depth_kfs[-1]
        for a, b in zip(depth_kfs[:-1], depth_kfs[1:]):
            ta, tb = float(a["time_ms"]), float(b["time_ms"])
            if ta <= t_ms <= tb:
                u = (t_ms - ta) / max(1e-9, tb - ta)
                if a["pts_2d"].shape == b["pts_2d"].shape:
                    pts2 = a["pts_2d"] + u * (b["pts_2d"] - a["pts_2d"])
                    nrm = a["normals"] + u * (b["normals"] - a["normals"])
                    n_len = np.maximum(1e-9, np.linalg.norm(nrm, axis=-1, keepdims=True))
                    vis = a["visibility"] + u * (b["visibility"] - a["visibility"])
                    return {"pts_2d": pts2, "normals": nrm / n_len, "visibility": vis}
                return a if u < 0.5 else b
        return depth_kfs[-1]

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

    # Resolve dense_mesh keyframes if needed (arbitrary Nv x Nu row-major)
    dense_kfs: list[dict[str, Any]] = []
    dense_interp = str(spec.get("interp", "catmull_rom")).lower()
    if surface == "dense_mesh":
        raw_mkfs = spec.get("mesh_keyframes")
        if not raw_mkfs and spec.get("grid_mesh") is not None:
            raw_mkfs = [{"time_ms": frames[0]["time_ms"], "grid_mesh": spec["grid_mesh"]}]
        if not raw_mkfs:
            raise ValueError("dense_mesh requires 'mesh_keyframes' or 'grid_mesh'")
        dense_kfs = sorted(raw_mkfs, key=lambda k: float(k["time_ms"]))
        expected_shape = None
        for kf in dense_kfs:
            arr = np.asarray(kf["grid_mesh"], dtype=float)
            if arr.ndim != 3 or arr.shape[2] != 2 or arr.shape[0] < 2 or arr.shape[1] < 2:
                raise ValueError(f"grid_mesh must have shape (Nv>=2, Nu>=2, 2), got {arr.shape}")
            if expected_shape is None:
                expected_shape = arr.shape
            elif arr.shape != expected_shape:
                raise ValueError(f"All dense_mesh keyframes must share shape {expected_shape}, got {arr.shape}")

    def _interp_dense_grid(t_ms: float):
        if len(dense_kfs) == 1 or t_ms <= float(dense_kfs[0]["time_ms"]):
            return np.asarray(dense_kfs[0]["grid_mesh"], dtype=float)
        if t_ms >= float(dense_kfs[-1]["time_ms"]):
            return np.asarray(dense_kfs[-1]["grid_mesh"], dtype=float)
        for a, b in zip(dense_kfs[:-1], dense_kfs[1:]):
            ta, tb = float(a["time_ms"]), float(b["time_ms"])
            if ta <= t_ms <= tb:
                u = (t_ms - ta) / max(1e-9, tb - ta)
                ga = np.asarray(a["grid_mesh"], dtype=float)
                gb = np.asarray(b["grid_mesh"], dtype=float)
                return ga + u * (gb - ga)
        return np.asarray(dense_kfs[-1]["grid_mesh"], dtype=float)

    # Resolve ribbon_fbf keyframes if needed
    ribbon_kfs: list[dict[str, Any]] = []
    ribbon_height_mode = str(spec.get("height_mode", "regularized")).lower()
    ribbon_height_smooth = float(spec.get("height_smooth", 0.22))
    ribbon_max_height_ratio = float(spec.get("max_height_ratio", 1.20))
    ribbon_target_height = float(spec["target_height"]) if spec.get("target_height") is not None else None
    ribbon_normal_mode = str(spec.get("normal_mode", "perpendicular")).lower()
    ribbon_fit_mode = str(spec.get("fit_mode", "fit" if loaded_ribbon_doc else "stretch")).lower()
    if ribbon_fit_mode not in ("fit", "stretch"):
        raise ValueError(f"Unsupported ribbon_fbf fit_mode {ribbon_fit_mode!r} (choose fit or stretch)")
    u_range_raw = spec.get("u_range", [0.0, 1.0])
    if not isinstance(u_range_raw, (list, tuple)) or len(u_range_raw) != 2:
        raise ValueError(f"u_range must be [u_min, u_max], got {u_range_raw!r}")
    ribbon_u0, ribbon_u1 = float(u_range_raw[0]), float(u_range_raw[1])
    if ribbon_u1 <= ribbon_u0:
        raise ValueError(f"u_range must have u_max > u_min, got {u_range_raw!r}")
    ribbon_v_scale = float(spec.get("v_scale", 0.78 if loaded_ribbon_doc else 1.0))

    if surface == "ribbon_fbf":
        raw_rkfs = spec.get("ribbon_keyframes")
        if not raw_rkfs and loaded_ribbon_doc is not None:
            raw_rkfs = [rf for rf in loaded_ribbon_doc.get("frames", []) if not rf.get("empty", False)]
        if not raw_rkfs and (spec.get("top") is not None or spec.get("centerline") is not None):
            single_kf: dict[str, Any] = {"time_ms": frames[0]["time_ms"]}
            for key in ("top", "bottom", "centerline", "height", "normals"):
                if spec.get(key) is not None:
                    single_kf[key] = spec[key]
            raw_rkfs = [single_kf]
        if not raw_rkfs:
            raise ValueError("ribbon_fbf requires 'ribbon_json', 'ribbon_keyframes', ('top'+'bottom'), or 'centerline'")
        ribbon_kfs = sorted(raw_rkfs, key=lambda k: float(k["time_ms"]))

    def _interp_ribbon_table(t_ms: float) -> dict[str, Any]:
        if len(ribbon_kfs) == 1 or t_ms <= float(ribbon_kfs[0]["time_ms"]):
            kf = ribbon_kfs[0]
        elif t_ms >= float(ribbon_kfs[-1]["time_ms"]):
            kf = ribbon_kfs[-1]
        else:
            kf = ribbon_kfs[-1]
            for a, b in zip(ribbon_kfs[:-1], ribbon_kfs[1:]):
                ta, tb = float(a["time_ms"]), float(b["time_ms"])
                if ta <= t_ms <= tb:
                    u = (t_ms - ta) / max(1e-9, tb - ta)
                    kf = _interp_ribbon_frame(a, b, u)
                    break
        return _build_ribbon_table(
            kf,
            height_mode=ribbon_height_mode,
            height_smooth=ribbon_height_smooth,
            max_height_ratio=ribbon_max_height_ratio,
            target_height=ribbon_target_height,
            normal_mode=ribbon_normal_mode,
        )

    events: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    max_cmd_seen = 0
    chunked_frame_count = 0
    max_chunk_count = 1
    culled_count = 0

    if render_mode == "per-char":
        if surface in ("bicubic_fbf", "dense_mesh", "ribbon_fbf"):
            raise ValueError(f"render_mode='per-char' supports 'cylinder', 'sphere', and 'depth_mesh'; use 'vector' for {surface}")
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
            lvec = np.asarray(params["light_dir"], dtype=float)
            l_len = float(np.linalg.norm(lvec))
            lvec = lvec / max(1e-9, l_len)
            cur_depth = _interp_depth_frame(t0) if surface == "depth_mesh" else None
            dm_u_range = spec.get("u_range", [0.05, 0.95]) if surface == "depth_mesh" else [0.0, 1.0]
            dm_v_range = spec.get("v_range", [0.25, 0.75]) if surface == "depth_mesh" else [0.0, 1.0]
            dm_u0, dm_u1 = float(dm_u_range[0]), float(dm_u_range[1])
            dm_v0, dm_v1 = float(dm_v_range[0]), float(dm_v_range[1])

            def _map_xy(ux: float, vy: float) -> tuple[float, float, float, float]:
                if surface == "depth_mesh" and cur_depth is not None:
                    u01 = dm_u0 + ((ux + 0.5 * ref_w) / max(1e-6, ref_w)) * (dm_u1 - dm_u0)
                    v01 = dm_v0 + ((vy + 0.5 * ref_h) / max(1e-6, ref_h)) * (dm_v1 - dm_v0)
                    sx, sy, nx, ny, nz, vis = _eval_depth_mesh(
                        u01, v01, cur_depth["pts_2d"], cur_depth["normals"],
                        cur_depth["visibility"], interp=dense_interp,
                    )
                    if cmat is not None:
                        sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                    lamb = max(0.0, float(nx * lvec[0] + ny * lvec[1] + nz * lvec[2]))
                    if vis < 0.5:
                        return sx, sy, -1.0, lamb  # mark occluded for depth_mesh (nz < normal_cull_cos)
                    return sx, sy, nz, lamb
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
                if surface == "depth_mesh":
                    if nz < normal_cull_cos:
                        culled_count += 1
                        continue
                elif nz > cull_cos:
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
                if surface == "depth_mesh":
                    fade_band = normal_cull_cos + 0.20
                    if nz < fade_band:
                        vis_t = max(0.0, min(1.0, (nz - normal_cull_cos) / max(1e-6, fade_band - normal_cull_cos)))
                        tags.append(f"\\alpha{_format_ass_alpha((1.0 - vis_t) * 255.0)}")
                elif nz > -0.22:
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
                    "lambert": round(lamb, 4),
                    "ass_line": line,
                })
    else:
        base_drawing, ref_w, ref_h = _resolve_base_drawing(spec, p_scale=p_scale, precision=precision)
        need_components = auto_chunk or surface == "depth_mesh"
        base_components = _split_drawing_into_components(base_drawing, p_scale=p_scale) if need_components else []
        comp_drawings = [
            ms._format_drawing_commands(comp["cmds"], precision=max(precision, 3))
            for comp in base_components
        ]
        comp_uv_centers: list[tuple[float, float]] = []
        for comp in base_components:
            xs_c = [float(pt[0]) / scale_f for c in comp["cmds"] for pt in c["pts"]]
            ys_c = [float(pt[1]) / scale_f for c in comp["cmds"] for pt in c["pts"]]
            if xs_c and ys_c:
                comp_uv_centers.append((
                    (0.5 * (min(xs_c) + max(xs_c)) + 0.5 * ref_w) / max(1e-6, ref_w),
                    (0.5 * (min(ys_c) + max(ys_c)) + 0.5 * ref_h) / max(1e-6, ref_h),
                ))
            else:
                comp_uv_centers.append((0.5, 0.5))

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
            elif surface == "dense_mesh":
                cur_dense = _interp_dense_grid(t0)
                min_x, min_y = -0.5 * ref_w, -0.5 * ref_h

                def _warp_fn(pt):
                    u01 = (float(pt[0]) - min_x) / max(1e-6, ref_w)
                    v01 = (float(pt[1]) - min_y) / max(1e-6, ref_h)
                    sx, sy = _eval_dense_mesh(u01, v01, cur_dense, interp=dense_interp)
                    if cmat is not None:
                        sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                    return [sx, sy]

                center_nz = -1.0
                center_lamb = 1.0
            elif surface == "depth_mesh":
                cur_depth = _interp_depth_frame(t0)
                min_x, min_y = -0.5 * ref_w, -0.5 * ref_h
                dm_u_range = spec.get("u_range", [0.0, 1.0])
                dm_v_range = spec.get("v_range", [0.0, 1.0])
                dm_u0, dm_u1 = float(dm_u_range[0]), float(dm_u_range[1])
                dm_v0, dm_v1 = float(dm_v_range[0]), float(dm_v_range[1])
                lvec = np.asarray(params["light_dir"], dtype=float)
                lvec = lvec / max(1e-9, float(np.linalg.norm(lvec)))

                def _warp_fn(pt):
                    u_rel = (float(pt[0]) - min_x) / max(1e-6, ref_w)
                    v_rel = (float(pt[1]) - min_y) / max(1e-6, ref_h)
                    u01 = dm_u0 + u_rel * (dm_u1 - dm_u0)
                    v01 = dm_v0 + v_rel * (dm_v1 - dm_v0)
                    sx, sy, _, _, _, _ = _eval_depth_mesh(
                        u01, v01, cur_depth["pts_2d"], cur_depth["normals"],
                        cur_depth["visibility"], interp=dense_interp,
                    )
                    if cmat is not None:
                        sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                    return [sx, sy]

                def _warp_cmd_list_dm(cmd_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
                    out_c: list[dict[str, Any]] = []
                    for c in cmd_list:
                        new_pts = [
                            [v * scale_f for v in _warp_fn([pt[0] / scale_f, pt[1] / scale_f])]
                            for pt in c["pts"]
                        ]
                        out_c.append({"cmd": c["cmd"], "pts": new_pts})
                    return out_c

                # Process per hole-safe component so culling & Lambertian OKLab shading follow local normals
                comp_entries = list(zip(comp_drawings, comp_uv_centers)) if comp_drawings else [(base_drawing, (0.5, 0.5))]
                dm_emitted_any = False
                for ch_idx, (c_draw, (cu_rel, cv_rel)) in enumerate(comp_entries):
                    u01 = dm_u0 + cu_rel * (dm_u1 - dm_u0)
                    v01 = dm_v0 + cv_rel * (dm_v1 - dm_v0)
                    _, _, nx, ny, nz, vis = _eval_depth_mesh(
                        u01, v01, cur_depth["pts_2d"], cur_depth["normals"],
                        cur_depth["visibility"], interp=dense_interp,
                    )
                    if vis < 0.5 or nz < normal_cull_cos:
                        culled_count += 1
                        continue
                    lamb = max(0.0, float(nx * lvec[0] + ny * lvec[1] + nz * lvec[2]))
                    extra_tags_c = prefix_tags
                    fade_band = normal_cull_cos + 0.20
                    if nz < fade_band:
                        vis_t = max(0.0, min(1.0, (nz - normal_cull_cos) / max(1e-6, fade_band - normal_cull_cos)))
                        extra_tags_c = f"\\alpha{_format_ass_alpha((1.0 - vis_t) * 255.0)}{extra_tags_c}"
                    if enable_shading:
                        gain = max(0.2, min(1.2, ambient + (1.0 - ambient) * lamb))
                        extra_tags_c = f"\\1c{_format_ass_bgr(_shade_oklab_rgb(base_rgb, gain))}{extra_tags_c}"
                    c_sub = ms.subdivide_ass_drawing(
                        c_draw, _warp_fn,
                        max_curve_err=max_curve_err, max_depth=max_depth,
                        p_scale=p_scale, max_total_cmds=max_cmds,
                    )
                    warped_cmds = _warp_cmd_list_dm(c_sub)
                    warped_str = ms._format_drawing_commands(warped_cmds, precision=precision)
                    cmd_count = len(warped_cmds)
                    max_cmd_seen = max(max_cmd_seen, cmd_count)
                    if cmd_count >= max_cmds:
                        warnings.append({"time_ms": t0, "chunk_index": ch_idx, "issue": "cmd_budget_cap_reached", "cmd_count": cmd_count, "limit": max_cmds})
                    line = (
                        f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},"
                        f"{style},{actor_fill},0,0,0,,"
                        f"{{\\an7\\pos(0,0)\\p{p_scale}{extra_tags_c}}}{warped_str}{{\\p0}}"
                    )
                    events.append({
                        "frame_index": fidx,
                        "time_ms": t0,
                        "end_ms": t1,
                        "chunk_index": ch_idx,
                        "cmd_count": cmd_count,
                        "normal": [round(nx, 4), round(ny, 4), round(nz, 4)],
                        "center_nz_cam": round(nz, 4),
                        "lambert": round(lamb, 4),
                        "ass_line": line,
                    })
                    dm_emitted_any = True
                if dm_emitted_any and len(comp_entries) > 1:
                    chunked_frame_count += 1
                    max_chunk_count = max(max_chunk_count, len(comp_entries))
                continue
            elif surface == "ribbon_fbf":
                rtable = _interp_ribbon_table(t0)
                total_len = rtable["length"]
                h_med = max(1.0, rtable["height_median"])
                l_use = total_len * (ribbon_u1 - ribbon_u0)
                h_use = h_med * ribbon_v_scale
                u_mid = 0.5 * (ribbon_u0 + ribbon_u1)
                if ribbon_fit_mode == "fit":
                    px_scale = min(l_use / max(1e-6, ref_w), h_use / max(1e-6, ref_h))
                    text_arc = ref_w * px_scale
                    s_start = u_mid * total_len - 0.5 * text_arc
                    h_scale_fit = (px_scale * ref_h) / h_med

                    def _warp_fn(pt):
                        s_pt = s_start + (float(pt[0]) + 0.5 * ref_w) * px_scale
                        v_off = float(pt[1]) / max(1e-6, ref_h)
                        sx, sy = _eval_ribbon_point(rtable, s_pt, v_off, h_scale=h_scale_fit)
                        if cmat is not None:
                            sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                        return [sx, sy]
                else:
                    def _warp_fn(pt):
                        u01 = ribbon_u0 + ((float(pt[0]) + 0.5 * ref_w) / max(1e-6, ref_w)) * (ribbon_u1 - ribbon_u0)
                        s_pt = u01 * total_len
                        v_off = float(pt[1]) / max(1e-6, ref_h)
                        sx, sy = _eval_ribbon_point(rtable, s_pt, v_off, h_scale=ribbon_v_scale)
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

            # Try single unified pass first (no splitting when <= max_cmds)
            cmds = ms.subdivide_ass_drawing(
                base_drawing, _warp_fn,
                max_curve_err=max_curve_err, max_depth=max_depth,
                p_scale=p_scale, max_total_cmds=max_cmds,
            )

            extra_tags = prefix_tags
            if enable_shading and surface in ("cylinder", "sphere"):
                gain = max(0.2, min(1.2, ambient + (1.0 - ambient) * center_lamb))
                extra_tags = f"\\1c{_format_ass_bgr(_shade_oklab_rgb(base_rgb, gain))}{extra_tags}"

            def _warp_cmd_list(cmd_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
                out_c: list[dict[str, Any]] = []
                for c in cmd_list:
                    new_pts = [
                        [v * scale_f for v in _warp_fn([pt[0] / scale_f, pt[1] / scale_f])]
                        for pt in c["pts"]
                    ]
                    out_c.append({"cmd": c["cmd"], "pts": new_pts})
                return out_c

            if auto_chunk and len(cmds) >= max_cmds and len(comp_drawings) >= 2:
                # Subdivide each hole-safe component through the EXACT same unified `_warp_fn`
                comp_warped_lists: list[list[dict[str, Any]]] = []
                for c_draw in comp_drawings:
                    c_sub = ms.subdivide_ass_drawing(
                        c_draw, _warp_fn,
                        max_curve_err=max_curve_err, max_depth=max_depth,
                        p_scale=p_scale, max_total_cmds=max_cmds,
                    )
                    comp_warped_lists.append(_warp_cmd_list(c_sub))
                chunks = _pack_balanced_chunks(comp_warped_lists, max_cmds=max_cmds)
                if len(chunks) > 1:
                    chunked_frame_count += 1
                    max_chunk_count = max(max_chunk_count, len(chunks))
                for ch_idx, ch_cmds in enumerate(chunks):
                    warped_str = ms._format_drawing_commands(ch_cmds, precision=precision)
                    cmd_count = len(ch_cmds)
                    max_cmd_seen = max(max_cmd_seen, cmd_count)
                    if cmd_count >= max_cmds:
                        warnings.append({
                            "time_ms": t0,
                            "chunk_index": ch_idx,
                            "issue": "cmd_budget_cap_reached",
                            "cmd_count": cmd_count,
                            "limit": max_cmds,
                        })
                    line = (
                        f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},"
                        f"{style},{actor_fill},0,0,0,,"
                        f"{{\\an7\\pos(0,0)\\p{p_scale}{extra_tags}}}{warped_str}{{\\p0}}"
                    )
                    events.append({
                        "frame_index": fidx,
                        "time_ms": t0,
                        "end_ms": t1,
                        "chunk_index": ch_idx,
                        "chunk_count": len(chunks),
                        "cmd_count": cmd_count,
                        "center_nz_cam": round(center_nz, 4),
                        "ass_line": line,
                    })
            else:
                warped_cmds = _warp_cmd_list(cmds)
                warped_str = ms._format_drawing_commands(warped_cmds, precision=precision)
                cmd_count = len(warped_cmds)
                max_cmd_seen = max(max_cmd_seen, cmd_count)
                if cmd_count >= max_cmds:
                    warnings.append({"time_ms": t0, "issue": "cmd_budget_cap_reached", "cmd_count": cmd_count, "limit": max_cmds})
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
        "chunked_frame_count": chunked_frame_count,
        "max_chunk_count": max_chunk_count,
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

def _mls_warp_point(pt: Sequence[float], src_pts, dst_pts, *, mode: str = "rigid", alpha: float = 1.0) -> list[float]:
    """Closed-form Moving Least Squares deformation (Schaefer et al., SIGGRAPH 2006).

    Supports `rigid` (preserves local distances & angles — ideal for non-rigid cloth/skin
    meshes without shearing letters) and `similarity` (allows uniform local scaling).
    """
    np = _numpy()
    v = np.asarray(pt, dtype=float)
    p = np.asarray(src_pts, dtype=float)
    q = np.asarray(dst_pts, dtype=float)
    diff = p - v
    d2 = np.sum(diff * diff, axis=1)
    hit = int(np.argmin(d2))
    if float(d2[hit]) < 1e-12:
        return [float(q[hit, 0]), float(q[hit, 1])]
    w = 1.0 / np.power(d2 + 1e-12, float(alpha))
    w_sum = float(np.sum(w))
    if w_sum <= 1e-18:
        return [float(v[0]), float(v[1])]
    p_star = np.sum(w[:, None] * p, axis=0) / w_sum
    q_star = np.sum(w[:, None] * q, axis=0) / w_sum
    p_hat = p - p_star
    q_hat = q - q_star
    vp = v - p_star
    # Scalar dot products for 2x2 similarity/rotation matrix (O(N), zero matrix inversion)
    a_coef = float(np.sum(w * (p_hat[:, 0] * q_hat[:, 0] + p_hat[:, 1] * q_hat[:, 1])))
    b_coef = float(np.sum(w * (-p_hat[:, 1] * q_hat[:, 0] + p_hat[:, 0] * q_hat[:, 1])))
    if mode == "similarity":
        mu_s = float(np.sum(w * (p_hat[:, 0] * p_hat[:, 0] + p_hat[:, 1] * p_hat[:, 1])))
        if mu_s <= 1e-12:
            return [float(vp[0] + q_star[0]), float(vp[1] + q_star[1])]
        c_s = a_coef / mu_s
        s_s = b_coef / mu_s
        return [
            float(q_star[0] + c_s * vp[0] - s_s * vp[1]),
            float(q_star[1] + s_s * vp[0] + c_s * vp[1]),
        ]
    # Rigid mode: normalize (A, B) so local Jacobian is strictly SO(2) (pure rotation)
    r_len = math.hypot(a_coef, b_coef)
    if r_len <= 1e-12:
        return [float(vp[0] + q_star[0]), float(vp[1] + q_star[1])]
    c_r = a_coef / r_len
    s_r = b_coef / r_len
    return [
        float(q_star[0] + c_r * vp[0] - s_r * vp[1]),
        float(q_star[1] + s_r * vp[0] + c_r * vp[1]),
    ]


def _in_circumcircle_ccw(px: float, py: float, ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> bool:
    """Numerically shifted circumcircle test (positive iff p strictly inside CCW triangle abc)."""
    adx, ady = ax - px, ay - py
    bdx, bdy = bx - px, by - py
    cdx, cdy = cx - px, cy - py
    ab = adx * bdy - bdx * ady
    bc = bdx * cdy - cdx * bdy
    ca = cdx * ady - adx * cdy
    alift = adx * adx + ady * ady
    blift = bdx * bdx + bdy * bdy
    clift = cdx * cdx + cdy * cdy
    det = alift * bc + blift * ca + clift * ab
    return det > 0.0


def _bowyer_watson_delaunay(pts) -> list[tuple[int, int, int]]:
    """Deterministic pure-NumPy Bowyer-Watson Delaunay triangulation (zero external deps).

    Uses tiny deterministic perturbation strictly for the circumcircle predicate so regular
    square grids (co-circular quads) triangulate cleanly without missing triangles.
    """
    np = _numpy()
    arr = np.asarray(pts, dtype=np.float64)
    n = int(arr.shape[0])
    if n < 3:
        return []
    xs, ys = arr[:, 0], arr[:, 1]
    min_x, max_x = float(xs.min()), float(xs.max())
    min_y, max_y = float(ys.min()), float(ys.max())
    dx, dy = max_x - min_x, max_y - min_y
    dmax = max(dx, dy, 1.0)
    if dx < 1e-9 or dy < 1e-9:
        return []
    mid_x, mid_y = 0.5 * (min_x + max_x), 0.5 * (min_y + max_y)

    # Tiny deterministic jitter on predicate copy breaks co-circular ties cleanly
    idx = np.arange(n, dtype=np.float64)
    eps = 1e-7 * dmax
    pj = np.empty((n + 3, 2), dtype=np.float64)
    pj[:n, 0] = arr[:, 0] + eps * np.sin(idx * 12.9898 + 1.234)
    pj[:n, 1] = arr[:, 1] + eps * np.cos(idx * 78.233 + 5.678)
    # Huge CCW super-triangle enclosing all points
    pj[n] = [mid_x - 20.0 * dmax, mid_y - 10.0 * dmax]
    pj[n + 1] = [mid_x + 20.0 * dmax, mid_y - 10.0 * dmax]
    pj[n + 2] = [mid_x, mid_y + 20.0 * dmax]

    tris: list[tuple[int, int, int]] = [(n, n + 1, n + 2)]
    for pi in range(n):
        px, py = float(pj[pi, 0]), float(pj[pi, 1])
        bad: list[int] = []
        edge_count: dict[tuple[int, int], int] = {}
        for ti, (a, b, c) in enumerate(tris):
            ax, ay = float(pj[a, 0]), float(pj[a, 1])
            bx, by = float(pj[b, 0]), float(pj[b, 1])
            cx, cy = float(pj[c, 0]), float(pj[c, 1])
            # Guarantee CCW orientation
            if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0.0:
                b, c = c, b
                bx, by, cx, cy = cx, cy, bx, by
            if _in_circumcircle_ccw(px, py, ax, ay, bx, by, cx, cy):
                bad.append(ti)
                for u, v in ((a, b), (b, c), (c, a)):
                    ek = (u, v) if u < v else (v, u)
                    edge_count[ek] = edge_count.get(ek, 0) + 1
        if not bad:
            continue
        bad_set = set(bad)
        tris = [t for ti, t in enumerate(tris) if ti not in bad_set]
        for (u, v), cnt in edge_count.items():
            if cnt == 1:
                ax, ay = float(pj[u, 0]), float(pj[u, 1])
                bx, by = float(pj[v, 0]), float(pj[v, 1])
                if (bx - ax) * (py - ay) - (by - ay) * (px - ax) >= 0.0:
                    tris.append((u, v, pi))
                else:
                    tris.append((v, u, pi))

    out: list[tuple[int, int, int]] = []
    min_area2 = 1e-6 * dmax * dmax * 1e-4
    for a, b, c in tris:
        if a >= n or b >= n or c >= n:
            continue
        ax, ay = float(arr[a, 0]), float(arr[a, 1])
        bx, by = float(arr[b, 0]), float(arr[b, 1])
        cx, cy = float(arr[c, 0]), float(arr[c, 1])
        area2 = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if area2 > min_area2:
            out.append((a, b, c))
        elif area2 < -min_area2:
            out.append((a, c, b))
    return out


def _build_delaunay_triangles(src_pts, *, use_scipy: bool = True) -> tuple[Any, str]:
    """Build CCW Delaunay triangles over `src_pts` (scipy if available, else pure-NumPy Bowyer-Watson)."""
    np = _numpy()
    arr = np.asarray(src_pts, dtype=np.float64)
    if arr.shape[0] < 3:
        return np.zeros((0, 3), dtype=np.int32), "none"
    if use_scipy:
        try:
            from scipy.spatial import Delaunay as _ScipyDelaunay  # type: ignore

            tri_obj = _ScipyDelaunay(arr)
            simplices = []
            for a, b, c in tri_obj.simplices:
                ax, ay = float(arr[a, 0]), float(arr[a, 1])
                bx, by = float(arr[b, 0]), float(arr[b, 1])
                cx, cy = float(arr[c, 0]), float(arr[c, 1])
                area2 = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
                if abs(area2) > 1e-9:
                    simplices.append((int(a), int(b), int(c)) if area2 > 0.0 else (int(a), int(c), int(b)))
            return np.asarray(simplices, dtype=np.int32).reshape(-1, 3), "scipy"
        except Exception:
            pass
    bw = _bowyer_watson_delaunay(arr)
    return np.asarray(bw, dtype=np.int32).reshape(-1, 3), "numpy_bowyer_watson"


def _closest_point_barycentric(px: float, py: float, a, b, c) -> tuple[float, float, float, float]:
    """Return `(w0, w1, w2, dist_sq)` for closest point on triangle `(a, b, c)` to `(px, py)`."""
    abx, aby = float(b[0] - a[0]), float(b[1] - a[1])
    acx, acy = float(c[0] - a[0]), float(c[1] - a[1])
    apx, apy = px - float(a[0]), py - float(a[1])
    d1 = abx * apx + aby * apy
    d2 = acx * apx + acy * apy
    if d1 <= 0.0 and d2 <= 0.0:
        return 1.0, 0.0, 0.0, apx * apx + apy * apy
    bpx, bpy = px - float(b[0]), py - float(b[1])
    d3 = abx * bpx + aby * bpy
    d4 = acx * bpx + acy * bpy
    if d3 >= 0.0 and d4 <= d3:
        return 0.0, 1.0, 0.0, bpx * bpx + bpy * bpy
    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        v = d1 / max(1e-18, d1 - d3)
        cx_p, cy_p = float(a[0]) + v * abx, float(a[1]) + v * aby
        return 1.0 - v, v, 0.0, (px - cx_p) ** 2 + (py - cy_p) ** 2
    cpx, cpy = px - float(c[0]), py - float(c[1])
    d5 = abx * cpx + aby * cpy
    d6 = acx * cpx + acy * cpy
    if d6 >= 0.0 and d5 <= d6:
        return 0.0, 0.0, 1.0, cpx * cpx + cpy * cpy
    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        w = d2 / max(1e-18, d2 - d6)
        cx_p, cy_p = float(a[0]) + w * acx, float(a[1]) + w * acy
        return 1.0 - w, 0.0, w, (px - cx_p) ** 2 + (py - cy_p) ** 2
    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        w = (d4 - d3) / max(1e-18, (d4 - d3) + (d5 - d6))
        cx_p = float(b[0]) + w * (float(c[0]) - float(b[0]))
        cy_p = float(b[1]) + w * (float(c[1]) - float(b[1]))
        return 0.0, 1.0 - w, w, (px - cx_p) ** 2 + (py - cy_p) ** 2
    denom = 1.0 / max(1e-18, va + vb + vc)
    v = vb * denom
    w = vc * denom
    return 1.0 - v - w, v, w, 0.0


def _delaunay_warp_point(
    pt: Sequence[float],
    src_pts,
    dst_pts,
    triangles,
    *,
    vis_mask=None,
    all_triangles=None,
) -> tuple[list[float], bool]:
    """Warp a single 2D point via Delaunay piecewise-affine barycentric map.

    Returns `(warped_xy, occluded)` where `occluded=True` if the point fell inside a
    reference triangle skipped due to invisible vertices (or outside all visible triangles).
    """
    px, py = float(pt[0]), float(pt[1])
    best_dist = float("inf")
    best_w = (1.0, 0.0, 0.0)
    best_tri = None
    eps = -1e-6

    for ti in range(triangles.shape[0]):
        i0, i1, i2 = int(triangles[ti, 0]), int(triangles[ti, 1]), int(triangles[ti, 2])
        if vis_mask is not None and not (vis_mask[i0] and vis_mask[i1] and vis_mask[i2]):
            continue
        a, b, c = src_pts[i0], src_pts[i1], src_pts[i2]
        denom = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(denom) < 1e-12:
            continue
        w0 = ((b[1] - c[1]) * (px - c[0]) + (c[0] - b[0]) * (py - c[1])) / denom
        w1 = ((c[1] - a[1]) * (px - c[0]) + (a[0] - c[0]) * (py - c[1])) / denom
        w2 = 1.0 - w0 - w1
        if w0 >= eps and w1 >= eps and w2 >= eps:
            q0, q1, q2 = dst_pts[i0], dst_pts[i1], dst_pts[i2]
            return [
                float(w0 * q0[0] + w1 * q1[0] + w2 * q2[0]),
                float(w0 * q0[1] + w1 * q1[1] + w2 * q2[1]),
            ], False
        cw0, cw1, cw2, d2 = _closest_point_barycentric(px, py, a, b, c)
        if d2 < best_dist:
            best_dist = d2
            best_w = (cw0, cw1, cw2)
            best_tri = (i0, i1, i2)

    if best_tri is None:
        return [px, py], True

    # Distinguish true occluded-triangle hit vs minor outside-hull fallback
    occluded = False
    if vis_mask is not None and all_triangles is not None:
        for ti in range(all_triangles.shape[0]):
            i0, i1, i2 = int(all_triangles[ti, 0]), int(all_triangles[ti, 1]), int(all_triangles[ti, 2])
            if vis_mask[i0] and vis_mask[i1] and vis_mask[i2]:
                continue
            a, b, c = src_pts[i0], src_pts[i1], src_pts[i2]
            denom = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
            if abs(denom) < 1e-12:
                continue
            w0 = ((b[1] - c[1]) * (px - c[0]) + (c[0] - b[0]) * (py - c[1])) / denom
            w1 = ((c[1] - a[1]) * (px - c[0]) + (a[0] - c[0]) * (py - c[1])) / denom
            w2 = 1.0 - w0 - w1
            if w0 >= eps and w1 >= eps and w2 >= eps:
                occluded = True
                break

    q0, q1, q2 = dst_pts[best_tri[0]], dst_pts[best_tri[1]], dst_pts[best_tri[2]]
    return [
        float(best_w[0] * q0[0] + best_w[1] * q1[0] + best_w[2] * q2[0]),
        float(best_w[0] * q0[1] + best_w[1] * q1[1] + best_w[2] * q2[1]),
    ], occluded


def adhere_surface_sequence(spec: dict[str, Any]) -> dict[str, Any]:
    """End-to-end non-rigid mesh adhesion fixing glyph-to-ROI alignment & font advances."""
    ms = _motion_studio()
    mode = str(spec.get("mode", "tps")).lower()
    if mode not in ("tps", "per-char", "mls_rigid", "mls_similarity", "delaunay"):
        raise ValueError(
            f"Unsupported adhere mode: {mode!r} (choose tps, mls_rigid, mls_similarity, delaunay, or per-char)"
        )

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
    delaunay_stats: dict[str, Any] | None = None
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
    elif mode in ("mls_rigid", "mls_similarity"):
        np = _numpy()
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
            raise ValueError(f"adhere mode={mode!r} requires 'drawing' or ('text' and 'font')")

        alignment_info = align_drawing_to_roi(
            base_drawing, target_roi, fit_mode=fit_mode, p_scale=p_scale, precision=precision, padding_px=padding_px
        )
        aligned_draw = alignment_info["drawing"]
        src_arr = np.asarray(src_pts, dtype=float)
        mls_alpha = float(spec.get("mls_alpha", 1.0))
        mls_kind = "similarity" if mode == "mls_similarity" else "rigid"
        max_curve_err = float(spec.get("max_curve_err", 0.5))
        max_depth = int(spec.get("max_depth", 5))
        max_cmds = int(spec.get("max_cmds_per_frame", 600))
        layer = int(spec.get("layer", 0))
        style = str(spec.get("style", "Default"))
        prefix_tags = str(spec.get("prefix_tags", ""))
        scale_f = float(1 << (max(1, p_scale) - 1))

        sched = _resolve_frame_schedule({
            "frames": raw_frames,
            "cadence": cadence,
            "fps": float(spec.get("fps", 24000.0 / 1001.0)),
        })
        mls_events: list[dict[str, Any]] = []
        mls_lines: list[str] = []
        mls_warnings: list[dict[str, Any]] = []
        max_cmd_seen = 0
        for fr in sched:
            t0 = int(fr["time_ms"])
            t1 = int(fr["end_ms"])
            dst_arr = np.asarray(fr["dst_points"], dtype=float)
            vis = fr.get("visibility")
            if vis is not None and len(vis) == len(src_arr):
                keep = np.asarray(vis, dtype=float) >= 0.5
                if int(keep.sum()) >= 3:
                    p_use, q_use = src_arr[keep], dst_arr[keep]
                else:
                    p_use, q_use = src_arr, dst_arr
            else:
                p_use, q_use = src_arr, dst_arr

            def _mls_fn(pt, _p=p_use, _q=q_use):
                return _mls_warp_point(pt, _p, _q, mode=mls_kind, alpha=mls_alpha)

            cmds = ms.subdivide_ass_drawing(
                aligned_draw, _mls_fn,
                max_curve_err=max_curve_err, max_depth=max_depth,
                p_scale=p_scale, max_total_cmds=max_cmds,
            )
            warped_cmds = [
                {
                    "cmd": c["cmd"],
                    "pts": [[v * scale_f for v in _mls_fn([pt[0] / scale_f, pt[1] / scale_f])] for pt in c["pts"]],
                }
                for c in cmds
            ]
            cmd_count = len(warped_cmds)
            max_cmd_seen = max(max_cmd_seen, cmd_count)
            if cmd_count >= max_cmds:
                mls_warnings.append({"time_ms": t0, "issue": "cmd_budget_cap_reached", "cmd_count": cmd_count, "limit": max_cmds})
            warped_str = ms._format_drawing_commands(warped_cmds, precision=precision)
            line = (
                f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},"
                f"{style},{actor_main},0,0,0,,"
                f"{{\\an7\\pos(0,0)\\p{p_scale}{prefix_tags}}}{warped_str}{{\\p0}}"
            )
            mls_lines.append(line)
            mls_events.append({
                "frame_index": int(fr.get("frame_index", len(mls_events))),
                "time_ms": t0,
                "end_ms": t1,
                "cmd_count": cmd_count,
                "ass_line": line,
            })
        warp_res = {
            "event_count": len(mls_events),
            "max_cmd_count": max_cmd_seen,
            "budget_exceeded": any(w.get("issue") == "cmd_budget_cap_reached" for w in mls_warnings),
            "warnings": mls_warnings,
            "events": mls_events,
            "lines": mls_lines,
        }
    elif mode == "delaunay":
        np = _numpy()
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
            raise ValueError("adhere mode='delaunay' requires 'drawing' or ('text' and 'font')")

        alignment_info = align_drawing_to_roi(
            base_drawing, target_roi, fit_mode=fit_mode, p_scale=p_scale, precision=precision, padding_px=padding_px
        )
        aligned_draw = alignment_info["drawing"]
        src_arr = np.asarray(src_pts, dtype=float)
        use_scipy_tri = bool(spec.get("use_scipy", True))
        all_tris, tri_backend = _build_delaunay_triangles(src_arr, use_scipy=use_scipy_tri)
        if all_tris.shape[0] == 0:
            raise ValueError("delaunay requires >= 3 non-collinear src_points")

        max_curve_err = float(spec.get("max_curve_err", 0.5))
        max_depth = int(spec.get("max_depth", 5))
        max_cmds = int(spec.get("max_cmds_per_frame", 600))
        layer = int(spec.get("layer", 0))
        style = str(spec.get("style", "Default"))
        prefix_tags = str(spec.get("prefix_tags", ""))
        scale_f = float(1 << (max(1, p_scale) - 1))

        sched = _resolve_frame_schedule({
            "frames": raw_frames,
            "cadence": cadence,
            "fps": float(spec.get("fps", 24000.0 / 1001.0)),
        })
        dl_events: list[dict[str, Any]] = []
        dl_lines: list[str] = []
        dl_warnings: list[dict[str, Any]] = []
        max_cmd_seen = 0
        total_vis_tris = 0
        total_queries = 0
        total_occluded = 0

        for fr in sched:
            t0 = int(fr["time_ms"])
            t1 = int(fr["end_ms"])
            dst_arr = np.asarray(fr["dst_points"], dtype=float)
            vis = fr.get("visibility")
            if vis is not None and len(vis) == len(src_arr):
                vis_bool = np.asarray(vis, dtype=float) >= 0.5
                tri_ok = vis_bool[all_tris[:, 0]] & vis_bool[all_tris[:, 1]] & vis_bool[all_tris[:, 2]]
                active_tris = all_tris[tri_ok]
            else:
                vis_bool = None
                active_tris = all_tris
            total_vis_tris += int(active_tris.shape[0])
            if active_tris.shape[0] == 0:
                dl_warnings.append({"time_ms": t0, "issue": "no_visible_delaunay_triangles"})
                continue

            frame_occ = 0
            frame_q = 0

            def _dl_fn(pt, _q=dst_arr, _at=active_tris, _vb=vis_bool):
                wp, _ = _delaunay_warp_point(pt, src_arr, _q, _at, vis_mask=_vb, all_triangles=all_tris)
                return wp

            cmds = ms.subdivide_ass_drawing(
                aligned_draw, _dl_fn,
                max_curve_err=max_curve_err, max_depth=max_depth,
                p_scale=p_scale, max_total_cmds=max_cmds,
            )
            warped_cmds = []
            for c in cmds:
                new_pts = []
                for pt in c["pts"]:
                    wp, is_occ = _delaunay_warp_point(
                        [pt[0] / scale_f, pt[1] / scale_f],
                        src_arr, dst_arr, active_tris,
                        vis_mask=vis_bool, all_triangles=all_tris,
                    )
                    frame_q += 1
                    if is_occ:
                        frame_occ += 1
                    new_pts.append([v * scale_f for v in wp])
                warped_cmds.append({"cmd": c["cmd"], "pts": new_pts})
            total_queries += frame_q
            total_occluded += frame_occ
            cmd_count = len(warped_cmds)
            max_cmd_seen = max(max_cmd_seen, cmd_count)
            if cmd_count >= max_cmds:
                dl_warnings.append({"time_ms": t0, "issue": "cmd_budget_cap_reached", "cmd_count": cmd_count, "limit": max_cmds})
            warped_str = ms._format_drawing_commands(warped_cmds, precision=precision)
            line = (
                f"Dialogue: {layer},{_format_ass_time(t0)},{_format_ass_time(t1)},"
                f"{style},{actor_main},0,0,0,,"
                f"{{\\an7\\pos(0,0)\\p{p_scale}{prefix_tags}}}{warped_str}{{\\p0}}"
            )
            dl_lines.append(line)
            dl_events.append({
                "frame_index": int(fr.get("frame_index", len(dl_events))),
                "time_ms": t0,
                "end_ms": t1,
                "cmd_count": cmd_count,
                "visible_triangles": int(active_tris.shape[0]),
                "occluded_vertex_ratio": round(frame_occ / max(1, frame_q), 4),
                "ass_line": line,
            })

        delaunay_stats = {
            "backend": tri_backend,
            "triangle_count": int(all_tris.shape[0]),
            "avg_visible_triangles": round(total_vis_tris / max(1, len(sched)), 2),
            "total_vertex_queries": int(total_queries),
            "occluded_vertex_count": int(total_occluded),
            "occluded_vertex_ratio": round(total_occluded / max(1, total_queries), 4),
        }
        warp_res = {
            "event_count": len(dl_events),
            "max_cmd_count": max_cmd_seen,
            "budget_exceeded": any(w.get("issue") == "cmd_budget_cap_reached" for w in dl_warnings),
            "warnings": dl_warnings,
            "events": dl_events,
            "lines": dl_lines,
        }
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

    out_doc = {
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
    if delaunay_stats is not None:
        out_doc["delaunay_stats"] = delaunay_stats
    return out_doc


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

    ink_raw = ((lum < float(ink_lum_max)) & (sat < float(ink_sat_max)) & (inner > 0)).astype(np.uint8)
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
        "size_px": [ncols * tw, nrows * row_h],
    }


def run_auto_ribbon(
    *,
    frames_dir: str | Path,
    frames_json: str | Path | None = None,
    frame_range: tuple[int, int] | None = None,
    roi: str | Sequence[float] | None = None,
    mask_mode: str = "auto",
    extract_mode: str = "medial",
    trim_ends: float = 0.06,
    bridge_open_px: int = 5,
    timing_mode: str = "midpoint",
    cols: int = 24,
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
    if mask_mode not in ("auto", "bright-cloth", "ink-band"):
        raise ValueError(f"Unsupported mask_mode {mask_mode!r} (choose auto, bright-cloth, ink-band)")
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

        if mask_mode in ("auto", "bright-cloth"):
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

        q_lo, q_hi = (2.0, 98.0) if mode_used == "bright-cloth" else (1.0, 99.0)
        med_jitter_raw: float | None = None
        new_endpoints = prev_endpoints
        if extract_mode == "medial":
            m_res = _extract_ribbon_medial(
                mask_roi, roi_xywh, cols=n_cols, spatial_smooth=spatial_smooth,
                trim_ends=trim_f, prev_endpoints=prev_endpoints, bridge_open_px=bridge_open_px,
            )
            if m_res is not None:
                sampled = (m_res[0], m_res[1], m_res[2])
                new_endpoints = m_res[3]
                med_jitter_raw = m_res[4]
            else:
                sampled = None
        else:
            sampled = _sample_dense_ribbon_from_mask(
                mask_roi, roi_xywh, cols=n_cols, q_low=q_lo, q_high=q_hi, spatial_smooth=spatial_smooth
            )

        # Fallback from bright-cloth -> ink-band in auto mode if sampling failed
        if sampled is None and mask_mode == "auto" and mode_used == "bright-cloth":
            im, i_diag = _extract_ink_band_mask(
                img, roi_xywh, lum_max=ink_lum_max, sat_max=ink_sat_max
            )
            if extract_mode == "medial":
                m_res = _extract_ribbon_medial(
                    im, roi_xywh, cols=n_cols, spatial_smooth=spatial_smooth,
                    trim_ends=trim_f, prev_endpoints=prev_endpoints, bridge_open_px=bridge_open_px,
                )
                if m_res is not None:
                    sampled = (m_res[0], m_res[1], m_res[2])
                    new_endpoints = m_res[3]
                    med_jitter_raw = m_res[4]
            else:
                sampled = _sample_dense_ribbon_from_mask(
                    im, roi_xywh, cols=n_cols, q_low=1.0, q_high=99.0, spatial_smooth=spatial_smooth
                )
            if sampled is not None:
                mask_roi = im
                diag = i_diag
                mode_used = "ink-band"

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
            p_lines, paint_poly_count, paint_polys_scr = _make_crease_preserving_paint_over(
                img, roi_xywh, cloth_mask_for_paint if mode_used == "bright-cloth" else None,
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

            orig_score = _cand_metrics(orig_arcs[i], orig_top_y[i], orig_ctr_y[i])
            best_score = orig_score
            chosen = None
            action = ""
            # Step 1: retry medial with stronger morphological opening
            strong_open = min(45, max(int(bridge_open_px) * 2 + 5, 19) | 1)
            m_retry = _extract_ribbon_medial(
                m_roi_i, roi_xywh, cols=n_cols, spatial_smooth=spatial_smooth,
                trim_ends=trim_f, bridge_open_px=strong_open,
            )
            if m_retry is not None:
                r_score, r_arc, _, _ = _score_cand(m_retry[0], m_retry[1])
                if r_score < best_score - 1.0 and r_arc <= 1.28 * max(1.0, nbr_arc):
                    best_score = r_score
                    chosen = (m_retry[0], m_retry[1], m_retry[2])
                    action = f"medial_open_{strong_open}"

            # Step 2: clean fallback to `columns` ONLY if strictly better than best so far
            if chosen is None:
                q_lo_i, q_hi_i = (2.0, 98.0) if uf["mask_mode_used"] == "bright-cloth" else (1.0, 99.0)
                col_fb = _sample_dense_ribbon_from_mask(
                    m_roi_i, roi_xywh, cols=n_cols, q_low=q_lo_i, q_high=q_hi_i, spatial_smooth=spatial_smooth
                )
                if col_fb is not None:
                    c_score, c_arc, _, _ = _score_cand(col_fb[0], col_fb[1])
                    if c_score < best_score - 1.0 and c_arc <= 1.28 * max(1.0, nbr_arc):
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
        qa_info = _render_auto_ribbon_qa_sheet(unique_frames, qa_p)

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
        "empty_frame_count": len(empty_indices),
        "empty_frames": empty_indices,
        "outlier_fallback_count": len(outlier_fallback_frames),
    }
    doc: dict[str, Any] = {
        "schema": "ass-studio.auto-ribbon.v1",
        "slug": safe_slug,
        "image_size": [img_w, img_h],
        "roi": [rx, ry, rw, rh],
        "mask_mode": mask_mode,
        "extract_mode": extract_mode,
        "trim_ends": round(trim_f, 4),
        "bridge_open_px": int(bridge_open_px),
        "timing_mode": timing_mode,
        "cols": n_cols,
        "diff_thresh": float(diff_thresh),
        "height_mode": height_mode,
        "height_smooth": float(height_smooth),
        "max_height_ratio": float(max_height_ratio),
        "spatial_smooth": float(spatial_smooth),
        "temporal_smooth": ts_win,
        "metrics": metrics,
        "outlier_fallback_frames": outlier_fallback_frames,
        "frames": clean_frames,
    }
    if range_out is not None:
        doc["range"] = range_out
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


# ---------------------------------------------------------------------------
# 6. CLI Entry Point & Self-Describing Schemas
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
    "auto-ribbon": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py auto-ribbon",
        "output_schema": "ass-studio.auto-ribbon.v1",
        "required_args": ["--frames-dir"],
        "optional_flags": [
            "--frames-json", "--range", "--roi", "--mask-mode", "--extract-mode", "--trim-ends", "--bridge-open-px", "--timing-mode", "--cols", "--diff-thresh",
            "--height-mode", "--height-smooth", "--max-height-ratio", "--spatial-smooth",
            "--temporal-smooth", "--max-temporal-disp", "--cloth-lum-min", "--cloth-sat-max",
            "--ink-lum-max", "--ink-sat-max", "--paint-over", "--paint-over-ass",
            "--paint-dilate", "--paint-blur", "--paint-layer", "--paint-style",
            "--slug", "--template-ass", "--fold-title", "--expanded", "--qa-sheet",
            "--fps", "--output", "--force", "--compact",
        ],
        "minimal_example": {
            "frames_dir": "frames/",
            "frames_json": "frames/frames.json",
            "range": [39, 128],
            "roi": "220,10,1300,1010",
            "mask_mode": "auto",
            "extract_mode": "medial",
            "trim_ends": 0.06,
            "timing_mode": "midpoint",
            "cols": 24,
            "height_mode": "regularized",
            "max_height_ratio": 1.2,
            "paint_over": True,
            "paint_over_ass": "patch.ass",
            "qa_sheet": "auto_ribbon_qa.png",
            "output": "auto_ribbon.json",
        },
        "notes": {
            "extract_mode": "Default 'medial' extracts the intrinsic curved skeleton spine (Zhang-Suen + weighted geodesic path + corner-Y pruning + perpendicular ray-cast) for U-shaped/tilted ribbons; 'columns' keeps legacy vertical x-slicing for axis-aligned horizontal banners.",
            "bridge_open_px": "Default 5 (adaptive for thick ribbons; 0 disables). Applies morphological opening + core-CC retention before skeletonization to sever thin sparkle bridges to bright sky blobs, plus temporal continuity outlier guard.",
            "timing_mode": "Default 'midpoint' snaps interior frame transitions to round(0.5*(prev_pts+cur_pts)/10)*10 ms so 23.976fps transitions never land 10ms late on libass (pass 'raw' for exact integer PTS).",
            "cadence": "Deduplicates static anime holds inside ROI via mean abs pixel diff >= --diff-thresh; preserves exact hold durations start_ms..end_ms.",
            "height_regularization": "Guarantees max(h)/min(h) <= --max-height-ratio per frame so sleeves/hands/folds never balloon letters.",
            "temporal_smooth": "Default 1 (off) for snappy 3s anime jumps; when >1, motion-adaptive blending only merges frames shifting <= --max-temporal-disp px.",
        },
    },
    "project": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py project",
        "output_schema": "ass-studio.surface-project.v1",
        "required_args": ["spec_json"],
        "optional_flags": ["--output-ass", "--output", "--template-ass", "--actor", "--fold-title", "--expanded", "--force", "--compact"],
        "spec_fields": {
            "surface": "cylinder | sphere | bicubic_fbf | dense_mesh | ribbon_fbf | depth_mesh",
            "render_mode": "vector | per-char (bicubic_fbf/dense_mesh/ribbon_fbf require vector; depth_mesh supports both)",
            "depth_json": "depth_mesh: path to ass-studio.surface-depth.v1 JSON (normal_convention: toward_camera_pos_z)",
            "depth_frames": "depth_mesh: inline list of {frame_index, time_ms, end_ms, pts_2d, normals, visibility?}",
            "depth_png": "depth_mesh: local CPU mode — path (or list) to 8/16-bit depth PNG (+ roi, fx, fy, depth_scale, invert_depth)",
            "normal_cull_cos": "depth_mesh: cull contours/chars where interpolated nz < normal_cull_cos (default 0.10)",
            "shading": "Alias for lambert_shading; enables normal-driven OKLab shading on cylinder/sphere/depth_mesh",
            "drawing": "ASS drawing string (alternative to text+font)",
            "text": "UTF-8 sign text (used with font)",
            "font": "Path to .ttf/.otf/.ttc font",
            "fontsize": "Font size in px (default 64.0)",
            "grid_4x4": "bicubic_fbf: shape (4,4,2) in row-major [row=v_idx][col=u_idx]",
            "grid_keyframes": "bicubic_fbf: list of {time_ms, grid_4x4} keyframes in row-major [row=v_idx][col=u_idx]",
            "grid_mesh": "dense_mesh: shape (Nv>=2, Nu>=2, 2) row-major [row=v_idx][col=u_idx]",
            "mesh_keyframes": "dense_mesh: list of {time_ms, grid_mesh} keyframes",
            "interp": "dense_mesh: catmull_rom (default) | bilinear",
            "ribbon_json": "ribbon_fbf: path to ass-studio.auto-ribbon.v1 JSON (loads schedule + geometry)",
            "ribbon_keyframes": "ribbon_fbf: list of {time_ms, top, bottom} or {time_ms, centerline, height, normals?}",
            "height_mode": "ribbon_fbf: regularized (default) | constant | raw",
            "height_smooth": "ribbon_fbf: normalized Gaussian sigma along arc-length (default 0.22)",
            "max_height_ratio": "ribbon_fbf: max/min local height cap per frame (default 1.20)",
            "normal_mode": "ribbon_fbf: perpendicular (default) | vertical_chord",
            "fit_mode": "ribbon_fbf: fit (default with ribbon_json) | stretch (default otherwise)",
            "u_range": "ribbon_fbf: [u_min, u_max] arc-length fraction (default [0, 1])",
            "v_scale": "ribbon_fbf: vertical height fraction around centerline (default 0.78 w/ ribbon_json, else 1.0)",
            "auto_chunk": "Boolean (default true); splits drawings >= max_cmds_per_frame into hole-safe unified-surface chunks",
            "prefix_tags": "Extra ASS override tags appended to each emitted event (e.g. '\\\\blur0.6\\\\bord0')",
            "lambert_shading": "Boolean; enables analytical OKLab shading on cylinder/sphere",
            "base_color_rgb": "[R, G, B] 0..255 base fill color for OKLab shading (default [255, 255, 255])",
            "ambient": "Ambient shading floor in [0, 1] (default 0.45)",
            "light_dir": "[lx, ly, lz] light direction vector (or keyframe list; default [0, -0.25, -1])",
            "max_curve_err": "Adaptive Bezier flatness tolerance in px (default 0.5; raise to 0.8-1.5 for brush fonts)",
            "max_depth": "Max recursive subdivision depth (default 5)",
            "max_cmds_per_frame": "Hard per-event command budget cap (default 600)",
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
            "mode": "tps | mls_rigid | mls_similarity | delaunay | per-char",
            "use_scipy": "delaunay: use scipy.spatial.Delaunay if installed (default true; false forces pure-NumPy Bowyer-Watson)",
            "mls_alpha": "Weight exponent for mls_rigid/mls_similarity (Schaefer 2006, default 1.0)",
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

    p_ar = sub.add_parser("auto-ribbon", help="Deterministic cadence dedup + dense ribbon extraction + paint-over + QA sheet")
    p_ar.add_argument("--frames-dir", help="Directory of PNG frames or frames.json manifest")
    p_ar.add_argument("--frames-json", default=None, help="Optional explicit frames.json manifest override")
    p_ar.add_argument("--range", nargs=2, type=int, metavar=("START", "END"), default=None, help="Inclusive frame_index range START END")
    p_ar.add_argument("--roi", default=None, help="Target ROI as x,y,w,h (default: full frame)")
    p_ar.add_argument("--mask-mode", choices=("auto", "bright-cloth", "ink-band"), default="auto")
    p_ar.add_argument("--extract-mode", choices=("medial", "columns"), default="medial", help="Ribbon extraction geometry: intrinsic medial-axis spine (default) or vertical columns")
    p_ar.add_argument("--trim-ends", type=float, default=0.06, help="Fraction of arc-length trimmed from each end in medial mode (default: 0.06)")
    p_ar.add_argument("--bridge-open-px", type=int, default=5, help="Morphological opening px before skeletonization to sever sparkle bridges (default: 5; 0 disables)")
    p_ar.add_argument("--timing-mode", choices=("midpoint", "raw"), default="midpoint", help="Snap interior transitions to centisecond midpoints (default: midpoint, fixes 23.976fps late switch)")
    p_ar.add_argument("--cols", type=int, default=24, help="Number of ribbon sample columns (default: 24)")
    p_ar.add_argument("--diff-thresh", type=float, default=2.5, help="Mean abs pixel diff threshold for unique cadence frames (default: 2.5)")
    p_ar.add_argument("--height-mode", choices=("regularized", "constant", "raw"), default="regularized")
    p_ar.add_argument("--height-smooth", type=float, default=0.22, help="Normalized Gaussian sigma for height regularization")
    p_ar.add_argument("--max-height-ratio", type=float, default=1.20, help="Hard cap on max/min local ribbon height ratio per frame")
    p_ar.add_argument("--spatial-smooth", type=float, default=1.2, help="Gaussian sigma (in columns) for per-frame top/bottom smoothing")
    p_ar.add_argument("--temporal-smooth", type=int, default=1, help="Motion-adaptive temporal smoothing window (default: 1 = off)")
    p_ar.add_argument("--max-temporal-disp", type=float, default=14.0, help="Max centerline shift (px) eligible for temporal blending")
    p_ar.add_argument("--cloth-lum-min", type=float, default=205.0)
    p_ar.add_argument("--cloth-sat-max", type=float, default=12.0)
    p_ar.add_argument("--ink-lum-max", type=float, default=135.0)
    p_ar.add_argument("--ink-sat-max", type=float, default=35.0)
    p_ar.add_argument("--paint-over", action="store_true", help="Auto-detect cloth ink strokes and emit crease-preserving ring-median paint-over lines")
    p_ar.add_argument("--paint-over-ass", default=None, help="Output ASS file for paint-over patch events")
    p_ar.add_argument("--paint-dilate", type=int, default=4)
    p_ar.add_argument("--paint-blur", type=float, default=1.8)
    p_ar.add_argument("--paint-layer", type=int, default=1)
    p_ar.add_argument("--paint-style", default="TS_Patch")
    p_ar.add_argument("--slug", default="ribbon")
    p_ar.add_argument("--template-ass", default=None, help="Optional master .ass when emitting --paint-over-ass")
    p_ar.add_argument("--fold-title", "--fold", dest="fold_title", default=None)
    p_ar.add_argument("--expanded", action="store_true")
    p_ar.add_argument("--qa-sheet", default=None, help="Output PNG contact sheet showing ALL unique frames with ribbon overlays")
    p_ar.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_ar.add_argument("--output", default=None, help="Output auto_ribbon.json path")
    p_ar.add_argument("--force", action="store_true")

    for cname, chelp in (
        ("project", "Project text/vector onto FBF surface (cylinder, sphere, bicubic_fbf, dense_mesh, ribbon_fbf)"),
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

        if cmd == "auto-ribbon":
            if not args.frames_dir and not args.frames_json:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "auto-ribbon requires --frames-dir (or --frames-json)",
                    field_path="$",
                    schema_cmd="python3 scripts/surface_warp.py auto-ribbon --schema",
                )
            res = run_auto_ribbon(
                frames_dir=args.frames_dir or Path(args.frames_json).resolve().parent,
                frames_json=args.frames_json,
                frame_range=tuple(args.range) if args.range is not None else None,
                roi=args.roi,
                mask_mode=args.mask_mode,
                extract_mode=args.extract_mode,
                trim_ends=args.trim_ends,
                bridge_open_px=args.bridge_open_px,
                timing_mode=args.timing_mode,
                cols=args.cols,
                diff_thresh=args.diff_thresh,
                height_mode=args.height_mode,
                height_smooth=args.height_smooth,
                max_height_ratio=args.max_height_ratio,
                spatial_smooth=args.spatial_smooth,
                temporal_smooth=args.temporal_smooth,
                max_temporal_disp_px=args.max_temporal_disp,
                cloth_lum_min=args.cloth_lum_min,
                cloth_sat_max=args.cloth_sat_max,
                ink_lum_max=args.ink_lum_max,
                ink_sat_max=args.ink_sat_max,
                paint_over=args.paint_over,
                paint_dilate=args.paint_dilate,
                paint_blur=args.paint_blur,
                paint_layer=args.paint_layer,
                paint_style=args.paint_style,
                slug=args.slug,
                paint_over_ass=args.paint_over_ass,
                qa_sheet=args.qa_sheet,
                out_json=args.output,
                template_ass=args.template_ass,
                fold_title=args.fold_title,
                expanded=args.expanded,
                fps=args.fps,
                force=args.force,
            )
            if args.output or agent_io.is_compact(args.compact):
                summary = {
                    "schema": res["schema"],
                    "slug": res["slug"],
                    "roi": res["roi"],
                    "extract_mode": res["extract_mode"],
                    "trim_ends": res["trim_ends"],
                    "bridge_open_px": res["bridge_open_px"],
                    "timing_mode": res["timing_mode"],
                    "cols": res["cols"],
                    "height_mode": res["height_mode"],
                    "metrics": res["metrics"],
                    "outlier_fallback_frames": res["outlier_fallback_frames"],
                    "output": res.get("output"),
                }
                if "paint_over" in res:
                    summary["paint_over"] = res["paint_over"]
                if "qa_sheet" in res:
                    summary["qa_sheet"] = res["qa_sheet"]
                agent_io.emit_json(summary, compact=args.compact, report_path=args.output)
            else:
                agent_io.emit_json(res, compact=args.compact, report_path=args.output)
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
