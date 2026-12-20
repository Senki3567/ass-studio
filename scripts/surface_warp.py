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
            pts_exact: float | None = None
            for _k in ("pts_time_text", "pts_time_s"):
                if rec.get(_k) is not None:
                    try:
                        pts_exact = float(rec[_k]) * 1000.0
                        break
                    except (TypeError, ValueError):
                        pass
            pts_val = rec.get("pts_ms_rounded")
            if pts_val is None and pts_exact is not None:
                pts_val = round(pts_exact)
            if pts_val is None and rec.get("pts_ms") is not None:
                pts_exact = float(rec["pts_ms"])
                pts_val = round(pts_exact)
            fidx = int(rec.get("frame_index_0based", idx))
            if pts_val is None:
                pts_exact = fidx * 1000.0 / fps
                pts_val = round(pts_exact)
            if pts_exact is None:
                pts_exact = float(pts_val)
            out.append({
                "frame_index": fidx,
                "frame_index_0based": fidx,
                "time_ms": int(pts_val),
                "pts_ms": round(float(pts_exact), 3),
                "file": str(fp),
            })
        if not out:
            raise ValueError(f"Frame manifest is empty: {p}")
        out.sort(key=lambda r: r["frame_index"])
        return out
    if not p.is_dir():
        raise ValueError(f"frames_dir does not exist: {p}")
    manifest = p / "frames.json"
    if manifest.is_file():
        return _load_frame_records(manifest, fps=fps)
    files = [f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS]
    if not files:
        raise ValueError(f"No frame images found in {p}")
    ordered_files, indices, _rebased = agent_io.normalize_frame_indices_0based(files) if hasattr(agent_io, "normalize_frame_indices_0based") else (sorted(files), list(range(len(files))), False)
    return [
        {
            "frame_index": int(fidx),
            "frame_index_0based": int(fidx),
            "time_ms": int(round(fidx * 1000.0 / fps)),
            "pts_ms": round(float(fidx * 1000.0 / fps), 3),
            "file": str(f.resolve()),
        }
        for fidx, f in zip(indices, ordered_files)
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


def _eval_natural_cubic_spline(pts, n_samples: int = 256):
    """Evaluate a C2 natural cubic spline (S''=0 at endpoints) with centripetal parameterization."""
    np = _numpy()
    p = np.asarray(pts, dtype=float)
    if p.ndim != 2 or p.shape[1] != 2 or p.shape[0] < 2:
        raise ValueError(f"control_points must have shape (K>=2, 2); got {p.shape}")
    k = int(p.shape[0])
    n = max(2, int(n_samples))
    if k == 2:
        ts = np.linspace(0.0, 1.0, n)[:, None]
        return p[0][None, :] + ts * (p[1] - p[0])[None, :]

    diffs = np.diff(p, axis=0)
    seg_d = np.linalg.norm(diffs, axis=1)
    dt = np.maximum(1e-6, np.sqrt(np.maximum(seg_d, 1e-12)))
    knots = np.concatenate([[0.0], np.cumsum(dt)])
    knots = knots / max(1e-9, float(knots[-1]))
    h = np.diff(knots)

    m_int = k - 2
    A = np.zeros((m_int, m_int), dtype=float)
    B = np.zeros((m_int, 2), dtype=float)
    for i in range(m_int):
        h0 = float(h[i])
        h1 = float(h[i + 1])
        A[i, i] = 2.0 * (h0 + h1)
        if i > 0:
            A[i, i - 1] = h0
        if i + 1 < m_int:
            A[i, i + 1] = h1
        B[i] = 6.0 * ((p[i + 2] - p[i + 1]) / max(1e-9, h1) - (p[i + 1] - p[i]) / max(1e-9, h0))

    M = np.zeros((k, 2), dtype=float)
    M[1:-1] = np.linalg.solve(A, B)

    ts = np.linspace(0.0, 1.0, n)
    out = np.zeros((n, 2), dtype=float)
    for idx_t, tau in enumerate(ts):
        if tau <= 0.0:
            out[idx_t] = p[0]
            continue
        if tau >= 1.0:
            out[idx_t] = p[-1]
            continue
        j = int(np.searchsorted(knots, tau, side="right")) - 1
        j = max(0, min(k - 2, j))
        hj = max(1e-9, float(h[j]))
        a = (knots[j + 1] - tau) / hj
        b = (tau - knots[j]) / hj
        out[idx_t] = (
            a * p[j]
            + b * p[j + 1]
            + ((a ** 3 - a) * M[j] + (b ** 3 - b) * M[j + 1]) * (hj ** 2) / 6.0
        )
    return out


def _eval_bernstein_bezier(pts, n_samples: int = 256):
    """Evaluate a Bernstein Bezier curve of degree K-1 for K>=2 control points."""
    np = _numpy()
    p = np.asarray(pts, dtype=float)
    if p.ndim != 2 or p.shape[1] != 2 or p.shape[0] < 2:
        raise ValueError(f"control_points must have shape (K>=2, 2); got {p.shape}")
    k = int(p.shape[0])
    n = max(2, int(n_samples))
    ts = np.linspace(0.0, 1.0, n)
    deg = k - 1
    out = np.zeros((n, 2), dtype=float)
    for i in range(k):
        coeff = float(math.comb(deg, i))
        basis = coeff * (ts ** i) * ((1.0 - ts) ** (deg - i))
        out += basis[:, None] * p[i][None, :]
    return out


def _compute_centerline_endpoint_bend_deg(centerline) -> float:
    """Pure geometric metric: max turning angle (deg) at left/right endpoints.

    Works on both sparse control polygons (3-6 points) and dense centerlines (>= 7 points).
    """
    np = _numpy()
    c = np.asarray(centerline, dtype=float)
    if c.ndim != 2 or c.shape[1] != 2 or c.shape[0] < 3:
        return 0.0
    diffs = np.diff(c, axis=0)
    seg = np.linalg.norm(diffs, axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(s[-1])
    if total < 1e-4:
        return 0.0

    def _pt_at(frac: float):
        sf = max(0.0, min(1.0, float(frac))) * total
        return np.array([
            float(np.interp(sf, s, c[:, 0])),
            float(np.interp(sf, s, c[:, 1])),
        ], dtype=float)

    def _angle_deg(v1, v2) -> float:
        n1 = float(np.linalg.norm(v1))
        n2 = float(np.linalg.norm(v2))
        if n1 < 1e-6 or n2 < 1e-6:
            return 0.0
        cos_v = max(-1.0, min(1.0, float(np.dot(v1, v2) / (n1 * n2))))
        return float(math.degrees(math.acos(cos_v)))

    # For sparse control-point polygons (3-6 points), compare outer segments directly against adjacent interior segments
    if c.shape[0] <= 6:
        angles = [_angle_deg(diffs[0], diffs[1]), _angle_deg(diffs[-2], diffs[-1])]
        return round(max(angles), 2)

    # For dense centerlines, compare outer 12% and outer 20% endpoint chords against adjacent interior chords
    left_outer_12 = _pt_at(0.12) - _pt_at(0.0)
    left_inner_12 = _pt_at(0.35) - _pt_at(0.12)
    right_inner_12 = _pt_at(0.88) - _pt_at(0.65)
    right_outer_12 = _pt_at(1.0) - _pt_at(0.88)
    return round(max(
        _angle_deg(left_outer_12, left_inner_12),
        _angle_deg(right_inner_12, right_outer_12),
    ), 2)


def _fit_control_points_from_centerline(centerline, n_points: int = 5) -> list[list[float]]:
    """Extract K (3..9) smooth, low-DOF spline control points from a dense centerline.

    Applies general geometric endpoint-hook damping when outer tips bend sharply (>30 deg)
    relative to the adjacent interior tangent, so proposed spline points start clean for agent editing.
    """
    np = _numpy()
    c = np.asarray(centerline, dtype=float)
    if c.ndim != 2 or c.shape[1] != 2 or c.shape[0] < 2:
        raise ValueError("centerline requires shape (N>=2, 2)")
    k = max(2, min(9, int(n_points)))
    if c.shape[0] == 2:
        ts = np.linspace(0.0, 1.0, k)[:, None]
        pts = c[0][None, :] + ts * (c[1] - c[0])[None, :]
        return [[round(float(x), 2), round(float(y), 2)] for x, y in pts]

    # Resample to uniform arc length first
    diffs = np.diff(c, axis=0)
    seg = np.linalg.norm(diffs, axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(s[-1])
    if total < 1e-4:
        return [[round(float(c[0, 0]), 2), round(float(c[0, 1]), 2)] for _ in range(k)]

    n_u = max(48, c.shape[0] * 2)
    su = np.linspace(0.0, total, n_u)
    cu = np.stack([np.interp(su, s, c[:, 0]), np.interp(su, s, c[:, 1])], axis=1)

    # Gentle geometric smoothing to suppress single-column medial jitter
    cu_sm = _smooth_1d_gaussian(cu, max(1.0, n_u * 0.03))

    # Dampen sharp endpoint hooks (>30 deg) by blending tip toward interior tangent continuation
    i_l1 = max(1, int(round(0.12 * (n_u - 1))))
    i_l2 = max(i_l1 + 1, int(round(0.32 * (n_u - 1))))
    v_lo = cu_sm[i_l1] - cu_sm[0]
    v_li = cu_sm[i_l2] - cu_sm[i_l1]
    n_lo, n_li = float(np.linalg.norm(v_lo)), float(np.linalg.norm(v_li))
    if n_lo > 1e-5 and n_li > 1e-5:
        ang_l = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(v_lo, v_li) / (n_lo * n_li))))))
        if ang_l > 30.0:
            cu_sm[0] = cu_sm[i_l1] - (v_li / n_li) * n_lo

    i_r1 = min(n_u - 2, int(round(0.88 * (n_u - 1))))
    i_r2 = min(i_r1 - 1, int(round(0.68 * (n_u - 1))))
    v_ro = cu_sm[-1] - cu_sm[i_r1]
    v_ri = cu_sm[i_r1] - cu_sm[i_r2]
    n_ro, n_ri = float(np.linalg.norm(v_ro)), float(np.linalg.norm(v_ri))
    if n_ro > 1e-5 and n_ri > 1e-5:
        ang_r = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(v_ro, v_ri) / (n_ro * n_ri))))))
        if ang_r > 30.0:
            cu_sm[-1] = cu_sm[i_r1] + (v_ri / n_ri) * n_ro

    # Sample K evenly spaced control points along smoothed arc length
    d2 = np.linalg.norm(np.diff(cu_sm, axis=0), axis=1)
    s2 = np.concatenate([[0.0], np.cumsum(d2)])
    t2 = float(s2[-1])
    if t2 < 1e-4:
        return [[round(float(cu_sm[0, 0]), 2), round(float(cu_sm[0, 1]), 2)] for _ in range(k)]
    sk = np.linspace(0.0, t2, k)
    xk = np.interp(sk, s2, cu_sm[:, 0])
    yk = np.interp(sk, s2, cu_sm[:, 1])
    return [[round(float(x), 2), round(float(y), 2)] for x, y in zip(xk, yk)]


def _build_spline_table(
    frame_spline: dict[str, Any],
    *,
    default_height: float = 80.0,
    spline_basis: str = "natural_cubic",
    flip_normal: bool = False,
    dense_samples: int = 256,
) -> dict[str, Any]:
    """Build exact arc-length lookup table from 3..5 (or K>=2) spline control points + uniform/per-point height."""
    np = _numpy()
    raw_pts = frame_spline.get("control_points")
    if raw_pts is None:
        raw_pts = frame_spline.get("centerline")
    if raw_pts is None:
        raise ValueError("spline_fbf frame requires 'control_points' (list of [x, y] pairs, K>=2)")
    pts = np.asarray(raw_pts, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 2 or pts.shape[0] < 2:
        raise ValueError(f"spline_fbf control_points must have shape (K>=2, 2); got {pts.shape}")

    basis = str(spline_basis or "natural_cubic").lower()
    n_dense = max(int(dense_samples), int(pts.shape[0]) * 32)
    if basis == "natural_cubic":
        c_dense = _eval_natural_cubic_spline(pts, n_samples=n_dense)
    elif basis == "bezier":
        c_dense = _eval_bernstein_bezier(pts, n_samples=n_dense)
    else:
        raise ValueError(f"Unsupported spline_basis {spline_basis!r} (choose natural_cubic or bezier)")

    h_val = frame_spline.get("height_px", frame_spline.get("height", default_height))
    if h_val is None:
        h_val = default_height
    if np.ndim(h_val) == 0:
        h_scalar = max(1.0, float(h_val))
        h_dense = np.full((n_dense,), h_scalar, dtype=float)
    else:
        h_arr = np.maximum(1.0, np.asarray(h_val, dtype=float))
        if h_arr.shape[0] == 1:
            h_dense = np.full((n_dense,), float(h_arr[0]), dtype=float)
        else:
            t_h = np.linspace(0.0, 1.0, h_arr.shape[0])
            t_d = np.linspace(0.0, 1.0, n_dense)
            h_dense = np.interp(t_d, t_h, h_arr)

    diffs = np.diff(c_dense, axis=0)
    seg_lens = np.linalg.norm(diffs, axis=1)
    s_grid = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total_len = float(s_grid[-1])
    if total_len < 1e-4:
        raise ValueError("spline_fbf control_points have zero arc length")

    tang = np.zeros_like(c_dense)
    tang[0] = c_dense[1] - c_dense[0]
    tang[-1] = c_dense[-1] - c_dense[-2]
    if n_dense > 2:
        tang[1:-1] = c_dense[2:] - c_dense[:-2]
    tang = tang / np.maximum(1e-9, np.linalg.norm(tang, axis=1, keepdims=True))

    normals = np.stack([-tang[:, 1], tang[:, 0]], axis=1)
    if float(np.median(normals[:, 1])) < 0.0:
        normals = -normals
    if flip_normal:
        normals = -normals

    return {
        "s_grid": s_grid,
        "length": total_len,
        "center": c_dense,
        "tangent": tang,
        "normal": normals,
        "height": h_dense,
        "height_median": float(np.median(h_dense)),
        "height_raw_median": float(np.median(h_dense)),
        "endpoint_bend_deg": _compute_centerline_endpoint_bend_deg(c_dense),
    }


def _interp_spline_frame(kf_a: dict[str, Any], kf_b: dict[str, Any], u: float, *, default_height: float = 80.0, spline_basis: str = "natural_cubic") -> dict[str, Any]:
    """Interpolate two spline_fbf keyframes (resampling cleanly if control point counts differ)."""
    np = _numpy()
    if u <= 0.0:
        return kf_a
    if u >= 1.0:
        return kf_b
    pa = np.asarray(kf_a.get("control_points", kf_a.get("centerline")), dtype=float)
    pb = np.asarray(kf_b.get("control_points", kf_b.get("centerline")), dtype=float)
    if pa.shape != pb.shape:
        k_tgt = max(int(pa.shape[0]), int(pb.shape[0]))
        ta = _build_spline_table(kf_a, default_height=default_height, spline_basis=spline_basis, dense_samples=64)
        tb = _build_spline_table(kf_b, default_height=default_height, spline_basis=spline_basis, dense_samples=64)
        sa = np.linspace(0.0, ta["length"], k_tgt)
        sb = np.linspace(0.0, tb["length"], k_tgt)
        pa = np.stack([np.interp(sa, ta["s_grid"], ta["center"][:, 0]), np.interp(sa, ta["s_grid"], ta["center"][:, 1])], axis=1)
        pb = np.stack([np.interp(sb, tb["s_grid"], tb["center"][:, 0]), np.interp(sb, tb["s_grid"], tb["center"][:, 1])], axis=1)
    ha = kf_a.get("height_px", kf_a.get("height", default_height))
    hb = kf_b.get("height_px", kf_b.get("height", default_height))
    ha_f = float(np.median(ha)) if np.ndim(ha) > 0 else float(ha if ha is not None else default_height)
    hb_f = float(np.median(hb)) if np.ndim(hb) > 0 else float(hb if hb is not None else default_height)
    return {
        "control_points": (pa + u * (pb - pa)).tolist(),
        "height_px": ha_f + u * (hb_f - ha_f),
    }


def _resample_control_points_k(pts_raw, k: int) -> list[list[float]]:
    """Resample a polyline or control-point list to exactly k evenly spaced [x, y] points."""
    np = _numpy()
    pts = np.asarray(pts_raw, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 2 or pts.shape[0] < 2:
        raise ValueError(f"control_points requires shape (K>=2, 2); got {pts.shape}")
    k_int = max(2, min(9, int(k)))
    if pts.shape[0] == k_int:
        return [[round(float(x), 2), round(float(y), 2)] for x, y in pts]
    diffs = np.diff(pts, axis=0)
    seg = np.linalg.norm(diffs, axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(s[-1])
    if total < 1e-6:
        return [[round(float(pts[0, 0]), 2), round(float(pts[0, 1]), 2)] for _ in range(k_int)]
    sk = np.linspace(0.0, total, k_int)
    xk = np.interp(sk, s, pts[:, 0])
    yk = np.interp(sk, s, pts[:, 1])
    return [[round(float(x), 2), round(float(y), 2)] for x, y in zip(xk, yk)]


def select_spline_keyframes(
    source: dict[str, Any] | Sequence[dict[str, Any]],
    *,
    min_keyframes: int = 5,
    max_keyframes: int = 8,
    error_tol_px: float = 4.0,
    control_points_count: int = 5,
    spline_basis: str = "natural_cubic",
) -> dict[str, Any]:
    """Select compact extremum keyframes (default 5-8) from a dense ribbon/spline sequence.

    Uses pure geometric greedy max-interpolation-error selection in control-point space
    (generalized Ramer-Douglas-Peucker with `_interp_spline_frame`), producing an editable
    keyframe-first `ass-studio.spline-fbf.v1` document that keeps full frame timing in `frames`
    and stores coordinates ONLY on the selected `spline_keyframes`.
    """
    np = _numpy()
    meta = source if isinstance(source, dict) else {}
    raw_frames = (
        meta.get("spline_keyframes")
        if isinstance(meta, dict) and meta.get("spline_keyframes") and not (
            meta.get("frames") and any(
                isinstance(f, dict) and (f.get("control_points") is not None or f.get("centerline") is not None or f.get("top") is not None)
                for f in meta.get("frames", [])
            )
        )
        else (meta.get("frames") if isinstance(meta, dict) else list(source))
    ) or []

    cp_k = max(3, min(9, int(control_points_count)))
    basis = str(spline_basis or meta.get("spline_basis") or "natural_cubic").lower()
    schedule: list[dict[str, Any]] = []
    valid_recs: list[dict[str, Any]] = []
    h_vals: list[float] = []

    for idx, fr in enumerate(raw_frames):
        if not isinstance(fr, dict) or fr.get("empty", False):
            continue
        fi = fr.get("frame_index")
        if fi is None:
            fi = fr.get("frame_index_0based", idx)
        t0 = int(fr.get("time_ms", idx * 42))
        t1 = int(fr.get("end_ms", t0 + 42))
        sched_entry = {"frame_index": int(fi), "time_ms": t0, "end_ms": t1}
        schedule.append(sched_entry)

        cp = fr.get("control_points")
        if cp is None and fr.get("centerline") is not None:
            cp = _fit_control_points_from_centerline(fr["centerline"], n_points=cp_k)
        elif cp is None and fr.get("top") is not None and fr.get("bottom") is not None:
            t_arr = np.asarray(fr["top"], dtype=float)
            b_arr = np.asarray(fr["bottom"], dtype=float)
            cp = _fit_control_points_from_centerline(0.5 * (t_arr + b_arr), n_points=cp_k)
        if cp is None:
            continue
        cp_norm = _resample_control_points_k(cp, cp_k)
        h_raw = fr.get("height_px", fr.get("height_median", fr.get("height")))
        if h_raw is not None:
            h_f = float(np.median(h_raw)) if np.ndim(h_raw) > 0 else float(h_raw)
        else:
            h_f = float(meta.get("height_px") or 80.0)
        h_vals.append(h_f)
        valid_recs.append({
            "frame_index": int(fi),
            "time_ms": t0,
            "end_ms": t1,
            "control_points": cp_norm,
            "height_px": round(h_f, 2),
        })

    if not valid_recs:
        raise ValueError("keyframe-select found no frames with control_points, centerline, or top/bottom geometry")

    med_h = float(np.median(h_vals)) if h_vals else 80.0
    n = len(valid_recs)
    k_min = max(2, int(min_keyframes))
    k_max = max(k_min, int(max_keyframes))
    tol = max(0.0, float(error_tol_px))

    def _interp_err(sel_sorted: list[int]) -> tuple[list[float], int, float]:
        errs = [0.0] * n
        best_i = -1
        best_e = -1.0
        for s_idx in range(len(sel_sorted) - 1):
            a = sel_sorted[s_idx]
            b = sel_sorted[s_idx + 1]
            ra, rb = valid_recs[a], valid_recs[b]
            ta, tb = float(ra["time_ms"]), float(rb["time_ms"])
            for i in range(a + 1, b):
                ti = float(valid_recs[i]["time_ms"])
                u = (ti - ta) / (tb - ta) if (tb - ta) > 1e-6 else (i - a) / float(b - a)
                pred = _interp_spline_frame(ra, rb, u, default_height=med_h, spline_basis=basis)
                pa = np.asarray(valid_recs[i]["control_points"], dtype=float)
                pp = np.asarray(pred["control_points"], dtype=float)
                err = float(np.max(np.linalg.norm(pa - pp, axis=1)))
                errs[i] = err
                if err > best_e:
                    best_e = err
                    best_i = i
        return errs, best_i, max(0.0, best_e)

    if n <= 2:
        selected = list(range(n))
    else:
        selected = [0, n - 1]
        while len(selected) < min(k_max, n):
            _, best_i, best_e = _interp_err(selected)
            if best_i < 0:
                break
            if len(selected) >= k_min and best_e <= tol:
                break
            selected.append(best_i)
            selected.sort()

    final_errs, _, max_err = _interp_err(selected)
    mean_err = float(np.mean(final_errs)) if final_errs else 0.0
    selected_kfs = [valid_recs[i] for i in selected]

    out_doc: dict[str, Any] = {
        "schema": "ass-studio.spline-fbf.v1",
        "surface": "spline_fbf",
        "keyframe_mode": "selected_extrema",
        "slug": meta.get("slug", "spline"),
        "anchor": meta.get("anchor", "center"),
        "scale_mode": meta.get("scale_mode", "uniform_height"),
        "spline_basis": basis,
        "height_px": round(med_h, 2),
        "control_points_count": cp_k,
        "frames": schedule,
        "spline_keyframes": selected_kfs,
        "selection_summary": {
            "source_frame_count": n,
            "selected_keyframe_count": len(selected_kfs),
            "selected_frame_indices": [kf["frame_index"] for kf in selected_kfs],
            "compression_ratio": round(len(selected_kfs) / float(n), 4),
            "max_interp_error_px": round(max_err, 3),
            "mean_interp_error_px": round(mean_err, 3),
        },
    }
    if meta.get("image_size") is not None:
        out_doc["image_size"] = meta["image_size"]
    if meta.get("roi") is not None:
        out_doc["roi"] = meta["roi"]
    for passthrough in ("render_mode", "drawing", "text", "font", "fontsize", "lock_shot_height", "prefix_tags", "layer", "style", "actor"):
        if meta.get(passthrough) is not None:
            out_doc[passthrough] = meta[passthrough]
    return out_doc


def _normalize_override_entries(overrides_doc: Any) -> list[dict[str, Any]]:
    """Parse flexible --override-frames delta JSON into a normalized list of override dicts."""
    if overrides_doc is None:
        return []
    if isinstance(overrides_doc, (str, Path)):
        overrides_doc = json.loads(Path(overrides_doc).read_text(encoding="utf-8"))
    if isinstance(overrides_doc, list):
        raw_list = overrides_doc
    elif isinstance(overrides_doc, dict):
        if isinstance(overrides_doc.get("override_frames"), list):
            raw_list = overrides_doc["override_frames"]
        elif isinstance(overrides_doc.get("frames"), list):
            raw_list = overrides_doc["frames"]
        elif isinstance(overrides_doc.get("overrides"), list):
            raw_list = overrides_doc["overrides"]
        elif isinstance(overrides_doc.get("spline_keyframes"), list):
            raw_list = overrides_doc["spline_keyframes"]
        else:
            raw_list = []
            for k, v in overrides_doc.items():
                if isinstance(v, dict) and str(k).lstrip("-").isdigit():
                    item = dict(v)
                    item.setdefault("frame_index", int(k))
                    raw_list.append(item)
    else:
        raise ValueError("override_frames must be a JSON object, list, or path to a JSON file")

    norm: list[dict[str, Any]] = []
    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        if "frame_index" not in item:
            if "frame_index_0based" in item:
                item["frame_index"] = int(item["frame_index_0based"])
            elif "f" in item:
                item["frame_index"] = int(item["f"])
        else:
            item["frame_index"] = int(item["frame_index"])
        norm.append(item)
    return norm


def _merge_keyframe_overrides(
    kfs: list[dict[str, Any]],
    override_entries: Sequence[dict[str, Any]],
    schedule_frames: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Apply delta frame overrides cleanly without mutating untouched frames."""
    if not override_entries:
        return kfs, []
    merged = [dict(k) for k in kfs]
    sched_by_fi = {int(fr["frame_index"]): fr for fr in schedule_frames if fr.get("frame_index") is not None}
    applied: list[Any] = []
    geom_keys = (
        "control_points", "height_px", "centerline", "top", "bottom",
        "height", "normals", "grid_4x4", "grid_mesh",
    )

    for ov in override_entries:
        ov_fi = ov.get("frame_index")
        ov_t = ov.get("time_ms")
        if ov_t is None and ov_fi is not None and int(ov_fi) in sched_by_fi:
            ov_t = int(sched_by_fi[int(ov_fi)]["time_ms"])

        match_idx = None
        for idx, kf in enumerate(merged):
            kf_fi = kf.get("frame_index", kf.get("frame_index_0based"))
            if ov_fi is not None and kf_fi is not None and int(kf_fi) == int(ov_fi):
                match_idx = idx
                break
        if match_idx is None and ov_t is not None:
            for idx, kf in enumerate(merged):
                if kf.get("time_ms") is not None and abs(float(kf["time_ms"]) - float(ov_t)) <= 2.0:
                    match_idx = idx
                    break

        if match_idx is not None:
            upd = dict(merged[match_idx])
            for gk in geom_keys:
                if gk in ov and ov[gk] is not None:
                    upd[gk] = ov[gk]
            # If control_points were overridden on an entry that also carried stale centerline/endpoint_bend_deg, clear stale cached fields
            if "control_points" in ov and ov["control_points"] is not None:
                upd.pop("centerline", None)
                upd.pop("endpoint_bend_deg", None)
            merged[match_idx] = upd
        else:
            if ov_t is None:
                raise ValueError(f"override_frames entry {ov!r} could not be matched to any frame_index or time_ms")
            new_kf = dict(ov)
            new_kf["time_ms"] = int(ov_t)
            if ov_fi is not None and int(ov_fi) in sched_by_fi:
                new_kf.setdefault("end_ms", int(sched_by_fi[int(ov_fi)]["end_ms"]))
            merged.append(new_kf)

        applied.append(int(ov_fi) if ov_fi is not None else int(ov_t))

    merged.sort(key=lambda k: float(k.get("time_ms", 0)))
    return merged, applied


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


# ---------------------------------------------------------------------------
# 2a. Post-Warp Cubic Bezier Refit (extracted to bezier_fit.py)
# ---------------------------------------------------------------------------
from bezier_fit import (  # noqa: E402
    _chord_length_params,
    _eval_cubic_d1,
    _eval_cubic_d2,
    _eval_cubic_pt,
    _fit_cubic_bezier_schneider,
    _fit_cubic_recursive,
    _generate_cubic_from_tangents,
    _refit_warped_drawing_commands,
    _v2_add,
    _v2_dot,
    _v2_len,
    _v2_norm,
    _v2_scale,
    _v2_sub,
)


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


def project_surface_sequence(spec: dict[str, Any]) -> dict[str, Any]:
    """Project text or vector drawing onto a curved 3D/non-rigid surface FBF.

    Supported `surface` values: `cylinder`, `sphere`, `bicubic_fbf`, `dense_mesh`, `ribbon_fbf`, `spline_fbf`, `depth_mesh`.
    Automatically splits vector drawings exceeding `max_cmds_per_frame` into balanced,
    hole-safe glyph chunks that ALL warp through the exact same unified surface & UV layout.
    """
    np = _numpy()
    ms = _motion_studio()
    surface = str(spec.get("surface", "cylinder")).lower()
    if surface not in ("cylinder", "sphere", "bicubic_fbf", "dense_mesh", "ribbon_fbf", "spline_fbf", "depth_mesh"):
        raise ValueError(
            f"Unsupported surface {surface!r} (choose cylinder, sphere, bicubic_fbf, dense_mesh, ribbon_fbf, spline_fbf, depth_mesh)"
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
    refit_bezier = bool(spec.get("refit_bezier", False))
    refit_max_err = float(spec.get("refit_max_err", max(0.5, max_curve_err)))
    refit_cusp_deg = float(spec.get("refit_cusp_deg", 35.0))
    camera_dist = float(spec.get("camera_dist", CAMERA_DIST_DEFAULT))
    cull_cos = float(spec.get("cull_nz_threshold", -0.05))  # cylinder/sphere: nz < 0 faces camera; cull when nz > cull_cos
    normal_cull_cos = float(spec.get("normal_cull_cos", 0.10))  # depth_mesh: nz > 0 faces camera; cull when nz < normal_cull_cos
    dm_uv_mode = str(spec.get("uv_mode", "auto")).lower()
    if dm_uv_mode not in ("auto", "geodesic", "linear"):
        raise ValueError(f"Unsupported uv_mode {dm_uv_mode!r} (choose auto, geodesic, or linear)")
    depth_jump_thresh = float(spec.get("depth_jump_thresh", 0.12))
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

    # Load spline_json directly if provided (ass-studio.spline-fbf.v1 OR ass-studio.auto-ribbon.v1)
    loaded_spline_doc: dict[str, Any] | None = None
    if surface == "spline_fbf" and spec.get("spline_json"):
        sj_path = Path(str(spec["spline_json"])).resolve()
        loaded_spline_doc = json.loads(sj_path.read_text(encoding="utf-8"))
        raw_sframes = loaded_spline_doc.get("frames") or loaded_spline_doc.get("spline_keyframes") or []
        if not spec.get("frames") and raw_sframes:
            spec = dict(spec)
            spec["frames"] = [
                {
                    "frame_index": int(sf.get("frame_index", i)),
                    "time_ms": int(sf["time_ms"]),
                    "end_ms": int(sf.get("end_ms", int(sf["time_ms"]) + 42)),
                }
                for i, sf in enumerate(raw_sframes)
                if not sf.get("empty", False)
            ]

    # Load depth_json / depth_frames / depth_png directly if surface == "depth_mesh"
    loaded_depth_doc: dict[str, Any] | None = None
    depth_kfs: list[dict[str, Any]] = []
    if surface == "depth_mesh":
        def _pack_depth_kf(df: dict[str, Any]) -> dict[str, Any]:
            pts2 = np.asarray(df["pts_2d"], dtype=float)
            nrm = np.asarray(df["normals"], dtype=float)
            if pts2.ndim != 3 or pts2.shape[2] != 2 or pts2.shape[0] < 2 or pts2.shape[1] < 2:
                raise ValueError(f"depth_mesh pts_2d must have shape (Nv>=2, Nu>=2, 2), got {pts2.shape}")
            if nrm.shape != (pts2.shape[0], pts2.shape[1], 3):
                raise ValueError(f"depth_mesh normals must have shape {(pts2.shape[0], pts2.shape[1], 3)}, got {nrm.shape}")
            n_len = np.maximum(1e-9, np.linalg.norm(nrm, axis=-1, keepdims=True))
            vis = np.asarray(df["visibility"], dtype=float) if df.get("visibility") is not None else np.ones(pts2.shape[:2], dtype=float)
            pts3 = np.asarray(df["pts_3d"], dtype=float) if df.get("pts_3d") is not None else None
            d_grid = np.asarray(df["depth_grid"], dtype=float) if df.get("depth_grid") is not None else None
            geod = _build_depth_geodesic_uv(pts3, pts_2d=pts2, depth_grid=d_grid, depth_jump_thresh=depth_jump_thresh)
            return {
                "time_ms": float(df.get("time_ms", 0)),
                "pts_2d": pts2,
                "pts_3d": pts3,
                "depth_grid": d_grid,
                "normals": nrm / n_len,
                "visibility": vis,
                "geodesic_lut": geod,
            }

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
            for df in raw_dkfs:
                depth_kfs.append(_pack_depth_kf(df))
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
            for df in raw_dkfs:
                depth_kfs.append(_pack_depth_kf(df))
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
                loaded["time_ms"] = float(tmp_sched[0]["time_ms"])
                depth_kfs.append(_pack_depth_kf(loaded))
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
                    loaded["time_ms"] = float(t0)
                    depth_kfs.append(_pack_depth_kf(loaded))
                    synth_frames.append({"frame_index": fidx, "time_ms": t0, "end_ms": t1})
                if not spec.get("frames"):
                    spec = dict(spec)
                    spec["frames"] = synth_frames
            else:
                raise ValueError("depth_png must be a file path string or list of paths/dicts")
        else:
            raise ValueError("depth_mesh requires 'depth_json', 'depth_frames', or 'depth_png'")
        depth_kfs.sort(key=lambda k: float(k["time_ms"]))

    eff_dm_uv_mode = dm_uv_mode
    if surface == "depth_mesh" and eff_dm_uv_mode == "auto":
        has_3d = bool(depth_kfs and depth_kfs[0].get("pts_3d") is not None)
        eff_dm_uv_mode = "geodesic" if has_3d else "linear"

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
                    pts3 = None
                    if a.get("pts_3d") is not None and b.get("pts_3d") is not None:
                        pts3 = a["pts_3d"] + u * (b["pts_3d"] - a["pts_3d"])
                    d_grid = None
                    if a.get("depth_grid") is not None and b.get("depth_grid") is not None:
                        d_grid = a["depth_grid"] + u * (b["depth_grid"] - a["depth_grid"])
                    geod = _build_depth_geodesic_uv(pts3, pts_2d=pts2, depth_grid=d_grid, depth_jump_thresh=depth_jump_thresh)
                    return {
                        "pts_2d": pts2,
                        "pts_3d": pts3,
                        "depth_grid": d_grid,
                        "normals": nrm / n_len,
                        "visibility": vis,
                        "geodesic_lut": geod,
                    }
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

    # Resolve spline_fbf keyframes & controls (low-DOF 3-5 control points + uniform height + anchor)
    spline_kfs: list[dict[str, Any]] = []
    spline_basis = str(spec.get("spline_basis", (loaded_spline_doc or {}).get("spline_basis", "natural_cubic"))).lower()
    spline_scale_mode = str(spec.get("scale_mode", (loaded_spline_doc or {}).get("scale_mode", "uniform_height"))).lower()
    if spline_scale_mode not in ("uniform_height", "fit_arc"):
        raise ValueError(f"Unsupported spline_fbf scale_mode {spline_scale_mode!r} (choose uniform_height or fit_arc)")
    spline_anchor_raw = spec.get("anchor", (loaded_spline_doc or {}).get("anchor", "center"))
    if isinstance(spline_anchor_raw, (int, float)):
        spline_anchor_mode = "fraction"
        spline_anchor_u = max(0.0, min(1.0, float(spline_anchor_raw)))
    else:
        spline_anchor_mode = str(spline_anchor_raw or "center").lower()
        if spline_anchor_mode not in ("center", "left", "right"):
            raise ValueError(f"Unsupported spline_fbf anchor {spline_anchor_raw!r} (choose center, left, right, or float in [0, 1])")
        spline_anchor_u = {"left": 0.0, "center": 0.5, "right": 1.0}[spline_anchor_mode]
    spline_flip_normal = bool(spec.get("flip_normal", (loaded_spline_doc or {}).get("flip_normal", False)))
    spline_lock_height = bool(spec.get("lock_shot_height", False))
    spline_default_h = float(
        spec.get("height_px")
        if spec.get("height_px") is not None
        else ((loaded_spline_doc or {}).get("height_px") if (loaded_spline_doc or {}).get("height_px") is not None else spec.get("fontsize", 80.0))
    )
    spline_v_scale = float(
        spec.get("v_scale")
        if spec.get("v_scale") is not None
        else (0.78 if (loaded_spline_doc and loaded_spline_doc.get("schema") == "ass-studio.auto-ribbon.v1") else 1.0)
    )
    override_entries = _normalize_override_entries(spec.get("override_frames"))
    override_frames_applied: list[Any] = []

    if surface == "bicubic_fbf" and override_entries and grid_kfs:
        grid_kfs, override_frames_applied = _merge_keyframe_overrides(grid_kfs, override_entries, frames)
    if surface == "dense_mesh" and override_entries and dense_kfs:
        dense_kfs, override_frames_applied = _merge_keyframe_overrides(dense_kfs, override_entries, frames)
    if surface == "ribbon_fbf" and override_entries and ribbon_kfs:
        ribbon_kfs, override_frames_applied = _merge_keyframe_overrides(ribbon_kfs, override_entries, frames)

    if surface == "spline_fbf":
        raw_skfs = spec.get("spline_keyframes") or spec.get("keyframes")
        if not raw_skfs and spec.get("frames") and any(
            isinstance(f, dict) and (f.get("control_points") is not None or f.get("centerline") is not None)
            for f in spec["frames"]
        ):
            raw_skfs = [f for f in spec["frames"] if not f.get("empty", False)]
        if not raw_skfs and loaded_spline_doc is not None:
            src_list = loaded_spline_doc.get("spline_keyframes") or [
                rf for rf in (loaded_spline_doc.get("frames") or [])
                if isinstance(rf, dict) and (rf.get("control_points") is not None or rf.get("centerline") is not None)
            ]
            raw_skfs = []
            for rf in src_list:
                if rf.get("empty", False):
                    continue
                entry = dict(rf)
                if entry.get("control_points") is None and entry.get("centerline") is not None:
                    entry["control_points"] = _fit_control_points_from_centerline(entry["centerline"], n_points=5)
                if entry.get("height_px") is None and entry.get("height_median") is not None:
                    entry["height_px"] = float(entry["height_median"])
                raw_skfs.append(entry)
        if not raw_skfs and spec.get("control_points") is not None:
            raw_skfs = [{
                "time_ms": frames[0]["time_ms"],
                "control_points": spec["control_points"],
                "height_px": spline_default_h,
            }]
        if not raw_skfs:
            raise ValueError("spline_fbf requires 'spline_json', 'spline_keyframes', 'frames' with 'control_points', or top-level 'control_points'")
        spline_kfs = sorted(raw_skfs, key=lambda k: float(k.get("time_ms", 0)))
        if override_entries:
            spline_kfs, override_frames_applied = _merge_keyframe_overrides(spline_kfs, override_entries, frames)
        if spline_lock_height:
            h_vals = [
                float(np.median(kf["height_px"])) if np.ndim(kf["height_px"]) > 0 else float(kf["height_px"])
                for kf in spline_kfs
                if kf.get("height_px") is not None
            ]
            if h_vals:
                spline_default_h = float(np.median(h_vals))

    def _interp_spline_table(t_ms: float) -> dict[str, Any]:
        if len(spline_kfs) == 1 or t_ms <= float(spline_kfs[0].get("time_ms", 0)):
            kf = spline_kfs[0]
        elif t_ms >= float(spline_kfs[-1].get("time_ms", 0)):
            kf = spline_kfs[-1]
        else:
            kf = spline_kfs[-1]
            for a, b in zip(spline_kfs[:-1], spline_kfs[1:]):
                ta, tb = float(a.get("time_ms", 0)), float(b.get("time_ms", 0))
                if ta <= t_ms <= tb:
                    u = (t_ms - ta) / max(1e-9, tb - ta)
                    kf = _interp_spline_frame(a, b, u, default_height=spline_default_h, spline_basis=spline_basis)
                    break
        if spline_lock_height or (spec.get("height_px") is not None and kf.get("height_px") is None):
            kf = dict(kf)
            kf["height_px"] = spline_default_h
        return _build_spline_table(
            kf,
            default_height=spline_default_h,
            spline_basis=spline_basis,
            flip_normal=spline_flip_normal,
        )

    def _spline_layout(stable: dict[str, Any], obj_w: float, obj_h: float) -> tuple[float, float, float]:
        total_len = stable["length"]
        h_med = max(1.0, stable["height_median"])
        l_use = total_len * (ribbon_u1 - ribbon_u0)
        h_use = h_med * spline_v_scale
        if spline_scale_mode == "fit_arc":
            px_scale = min(l_use / max(1e-6, obj_w), h_use / max(1e-6, obj_h))
        else:
            px_scale = h_use / max(1e-6, obj_h)
        text_arc = obj_w * px_scale
        if spline_anchor_mode == "left":
            s_start = ribbon_u0 * total_len
        elif spline_anchor_mode == "right":
            s_start = ribbon_u1 * total_len - text_arc
        else:
            anchor_s = (ribbon_u0 + spline_anchor_u * (ribbon_u1 - ribbon_u0)) * total_len
            s_start = anchor_s - 0.5 * text_arc
        h_scale_eff = (px_scale * obj_h) / h_med
        return px_scale, s_start, h_scale_eff

    events: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    max_cmd_seen = 0
    chunked_frame_count = 0
    max_chunk_count = 1
    culled_count = 0
    refit_cmd_before = 0
    refit_cmd_after = 0
    spline_bend_max_seen = 0.0

    if render_mode == "per-char":
        if surface in ("bicubic_fbf", "dense_mesh", "ribbon_fbf"):
            raise ValueError(f"render_mode='per-char' supports 'cylinder', 'sphere', 'spline_fbf', and 'depth_mesh'; use 'vector' for {surface}")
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
            cur_spline = _interp_spline_table(t0) if surface == "spline_fbf" else None
            sp_px_scale, sp_s_start, sp_h_scale = (
                _spline_layout(cur_spline, ref_w, ref_h) if cur_spline is not None else (1.0, 0.0, 1.0)
            )
            if cur_spline is not None:
                spline_bend_max_seen = max(spline_bend_max_seen, float(cur_spline.get("endpoint_bend_deg", 0.0)))
            dm_u_range = spec.get("u_range", [0.05, 0.95]) if surface == "depth_mesh" else [0.0, 1.0]
            dm_v_range = spec.get("v_range", [0.25, 0.75]) if surface == "depth_mesh" else [0.0, 1.0]
            dm_u0, dm_u1 = float(dm_u_range[0]), float(dm_u_range[1])
            dm_v0, dm_v1 = float(dm_v_range[0]), float(dm_v_range[1])

            def _map_xy(ux: float, vy: float) -> tuple[float, float, float, float]:
                if surface == "spline_fbf" and cur_spline is not None:
                    s_pt = sp_s_start + (float(ux) + 0.5 * ref_w) * sp_px_scale
                    v_off = float(vy) / max(1e-6, ref_h)
                    sx, sy = _eval_ribbon_point(cur_spline, s_pt, v_off, h_scale=sp_h_scale)
                    if cmat is not None:
                        sx, sy = _apply_carrier_matrix(cmat, sx, sy)
                    return sx, sy, -1.0, 1.0
                if surface == "depth_mesh" and cur_depth is not None:
                    u01 = dm_u0 + ((ux + 0.5 * ref_w) / max(1e-6, ref_w)) * (dm_u1 - dm_u0)
                    v01 = dm_v0 + ((vy + 0.5 * ref_h) / max(1e-6, ref_h)) * (dm_v1 - dm_v0)
                    sx, sy, nx, ny, nz, vis = _eval_depth_mesh(
                        u01, v01, cur_depth["pts_2d"], cur_depth["normals"],
                        cur_depth["visibility"], interp=dense_interp,
                        uv_mode=eff_dm_uv_mode, geodesic_lut=cur_depth.get("geodesic_lut"),
                        cull_depth_jumps=(depth_jump_thresh > 0.0),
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
                        uv_mode=eff_dm_uv_mode, geodesic_lut=cur_depth.get("geodesic_lut"),
                        cull_depth_jumps=(depth_jump_thresh > 0.0),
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
                        uv_mode=eff_dm_uv_mode, geodesic_lut=cur_depth.get("geodesic_lut"),
                        cull_depth_jumps=(depth_jump_thresh > 0.0),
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
                    if refit_bezier:
                        refit_cmd_before += len(warped_cmds)
                        warped_cmds = _refit_warped_drawing_commands(
                            warped_cmds, max_err=refit_max_err, cusp_angle_deg=refit_cusp_deg, scale_f=scale_f
                        )
                        refit_cmd_after += len(warped_cmds)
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
            elif surface == "spline_fbf":
                stable = _interp_spline_table(t0)
                spline_bend_max_seen = max(spline_bend_max_seen, float(stable.get("endpoint_bend_deg", 0.0)))
                px_scale, s_start, h_scale_eff = _spline_layout(stable, ref_w, ref_h)

                def _warp_fn(pt):
                    s_pt = s_start + (float(pt[0]) + 0.5 * ref_w) * px_scale
                    v_off = float(pt[1]) / max(1e-6, ref_h)
                    sx, sy = _eval_ribbon_point(stable, s_pt, v_off, h_scale=h_scale_eff)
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
                    w_comp = _warp_cmd_list(c_sub)
                    if refit_bezier:
                        refit_cmd_before += len(w_comp)
                        w_comp = _refit_warped_drawing_commands(
                            w_comp, max_err=refit_max_err, cusp_angle_deg=refit_cusp_deg, scale_f=scale_f
                        )
                        refit_cmd_after += len(w_comp)
                    comp_warped_lists.append(w_comp)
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
                if refit_bezier:
                    refit_cmd_before += len(warped_cmds)
                    warped_cmds = _refit_warped_drawing_commands(
                        warped_cmds, max_err=refit_max_err, cusp_angle_deg=refit_cusp_deg, scale_f=scale_f
                    )
                    refit_cmd_after += len(warped_cmds)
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

    budget_exceeded = any(w.get("issue") == "cmd_budget_cap_reached" for w in warnings)
    proj_gate_metrics: dict[str, Any] = {
        "max_cmd_count": max_cmd_seen,
        "max_cmds_per_frame": max_cmds,
        "budget_exceeded": budget_exceeded,
        "culled_count": culled_count,
        "event_count": len(events),
    }
    depth_jump_ratio_max: float | None = None
    if surface == "depth_mesh" and depth_kfs:
        ratios = [
            float(kf["geodesic_lut"].get("jump_quad_ratio", 0.0))
            for kf in depth_kfs
            if isinstance(kf.get("geodesic_lut"), dict)
        ]
        if ratios:
            depth_jump_ratio_max = round(max(ratios), 4)
            proj_gate_metrics["culled_depth_jump_ratio"] = depth_jump_ratio_max

    # Universal shot-relative geometric outlier screening (Hybrid 85/15 suspect_frames)
    suspect_info: dict[str, Any] = {
        "suspect_frames": [],
        "suspect_frame_indices": [],
        "zoom_audit_cmd": None,
    }
    roi_hint = spec.get("roi") or (loaded_spline_doc or {}).get("roi") or (loaded_ribbon_doc or {}).get("roi")
    if surface == "spline_fbf" and spline_kfs:
        eval_frames_for_suspect: list[dict[str, Any]] = []
        for fr in frames:
            t0_s = float(fr["time_ms"])
            # Evaluate interpolated spline control points at each scheduled frame
            if len(spline_kfs) == 1 or t0_s <= float(spline_kfs[0].get("time_ms", 0)):
                kf_e = spline_kfs[0]
            elif t0_s >= float(spline_kfs[-1].get("time_ms", 0)):
                kf_e = spline_kfs[-1]
            else:
                kf_e = spline_kfs[-1]
                for a, b in zip(spline_kfs[:-1], spline_kfs[1:]):
                    ta, tb = float(a.get("time_ms", 0)), float(b.get("time_ms", 0))
                    if ta <= t0_s <= tb:
                        u = (t0_s - ta) / max(1e-9, tb - ta)
                        kf_e = _interp_spline_frame(a, b, u, default_height=spline_default_h, spline_basis=spline_basis)
                        break
            eval_frames_for_suspect.append({
                "frame_index": int(fr["frame_index"]),
                "time_ms": int(fr["time_ms"]),
                "control_points": kf_e.get("control_points", kf_e.get("centerline")),
            })
        suspect_info = detect_suspect_frames(eval_frames_for_suspect, roi=roi_hint)
        if spline_bend_max_seen > 0.0:
            proj_gate_metrics["max_endpoint_bend_deg"] = round(spline_bend_max_seen, 2)
    elif surface == "ribbon_fbf" and ribbon_kfs:
        suspect_info = detect_suspect_frames(ribbon_kfs, roi=roi_hint)

    out_proj: dict[str, Any] = {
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
        "budget_exceeded": budget_exceeded,
        "warnings": warnings,
        "quality_gate": evaluate_surface_quality_gate(proj_gate_metrics),
        "suspect_frames": suspect_info["suspect_frames"],
        "zoom_audit_cmd": suspect_info["zoom_audit_cmd"],
        "events": events,
        "lines": [e["ass_line"] for e in events],
    }
    if override_frames_applied:
        out_proj["override_frames_applied"] = override_frames_applied
        out_proj["override_count"] = len(override_frames_applied)
        out_proj["override_ratio"] = round(len(override_frames_applied) / float(max(1, len(frames))), 4)
    if surface == "spline_fbf":
        proj_gate_metrics["max_endpoint_bend_deg"] = round(spline_bend_max_seen, 2)
        out_proj["spline_basis"] = spline_basis
        out_proj["scale_mode"] = spline_scale_mode
        out_proj["anchor"] = spline_anchor_raw
        out_proj["max_endpoint_bend_deg"] = round(spline_bend_max_seen, 2)
    if surface == "depth_mesh":
        out_proj["uv_mode"] = eff_dm_uv_mode
        out_proj["depth_jump_thresh"] = depth_jump_thresh
        if depth_jump_ratio_max is not None:
            out_proj["culled_depth_jump_ratio"] = depth_jump_ratio_max
    if refit_bezier:
        comp_ratio = round(refit_cmd_after / max(1, refit_cmd_before), 4) if refit_cmd_before else 1.0
        out_proj["refit_stats"] = {
            "enabled": True,
            "max_err_px": refit_max_err,
            "cusp_angle_deg": refit_cusp_deg,
            "cmds_before": refit_cmd_before,
            "cmds_after": refit_cmd_after,
            "compression_ratio": comp_ratio,
            "reduction_ratio": round(1.0 - comp_ratio, 4) if refit_cmd_before else 0.0,
        }
    return out_proj


# ---------------------------------------------------------------------------
# 3. FBF Fold Shading Generator (Multi-Frame OKLab Strip / Shadow Layer)
# ---------------------------------------------------------------------------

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
    """Extract discrete 2- or 3-level anime cel-shadow bands inside ROI (hard-edge OKLab tones).

    Unlike smooth Lambertian gradients or 1D strips, anime shading uses flat hard-edged
    shadow regions. This clusters ROI luminance into `cel_levels` (2 or 3) deterministic
    bins via 1D k-means, extracts clean polygon contours for each darker shadow band,
    optionally clips/intersects them against `warped_drawing` via `shape_ops`, and emits
    crisp cel-shaded ASS `\p1` overlays.
    """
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
    # Perceptual luminance Y (Rec.709) in [0, 1]
    y_lum = (
        0.0722 * sub_bgr[:, :, 0].astype(np.float32)
        + 0.7152 * sub_bgr[:, :, 1].astype(np.float32)
        + 0.2126 * sub_bgr[:, :, 2].astype(np.float32)
    ) / 255.0
    # Slight bilateral/median smooth to suppress JPEG/compression speckles while keeping crisp cel edges
    y_clean = cv2.medianBlur((y_lum * 255.0).astype(np.uint8), 3).astype(np.float32) / 255.0
    k = max(2, min(3, int(cel_levels)))

    flat = y_clean.reshape(-1)
    # Deterministic quantile initialization for 1D k-means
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

    order = np.argsort(centers)  # 0 = darkest shadow, k-1 = lit highlight
    sorted_centers = centers[order]
    # Skip if ROI is completely flat (contrast < 0.04)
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

    # Emit shadow bands from lightest (k-2) on layer+0 to darkest core (0) on layer+(k-2)
    # so core shadow stacks cleanly ON TOP of outer mid-shadow with zero anti-aliasing seam cracks.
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

        # Intersect shadow band cleanly with warped glyph drawing if available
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
            # ASS alpha: 0=opaque, 255=transparent. Core shadow (band 0) is darker/more opaque;
            # outer mid-shadow (band > 0) is lighter/more transparent.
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


def _resolve_cel_shadow_params(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize canonical `cel_*` schema keys and legacy aliases for `shade-fbf --mode cel-shadow`."""
    cel_levels = max(2, min(3, int(spec.get("cel_levels", 2))))
    if spec.get("cel_shadow_opacity") is not None:
        opacity = max(0.0, min(1.0, float(spec["cel_shadow_opacity"])))
        shadow_alpha = (1.0 - opacity) * 255.0
    elif spec.get("shadow_alpha") is not None:
        shadow_alpha = max(0.0, min(255.0, float(spec["shadow_alpha"])))
    else:
        # Default matches COMMAND_SCHEMAS["shade-fbf"]: cel_shadow_opacity=0.38 -> ASS alpha ~158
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


def generate_fold_shading_fbf(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate multi-frame FBF fold luminance strip, shadow-layer, or quantized cel-shadow ASS lines."""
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
    refit_bezier = bool(spec.get("refit_bezier", False))
    refit_max_err = float(spec.get("refit_max_err", 0.6))
    refit_cusp_deg = float(spec.get("refit_cusp_deg", 35.0))
    refit_cmds_before = 0
    refit_cmds_after = 0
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
        if refit_bezier and warp_res.get("events"):
            scale_f_tps = float(1 << (max(1, p_scale) - 1))
            new_lines_tps: list[str] = []
            max_cmd_tps = 0
            for ev in warp_res["events"]:
                line_s = str(ev.get("ass_line", ""))
                m_draw = re.search(r"(\{\\[^}]*\\p\d+[^}]*\})([^{]+)(\{\\p0\})", line_s)
                if m_draw:
                    parsed_cmds = ms._parse_drawing_commands(m_draw.group(2).strip())
                    refit_cmds_before += len(parsed_cmds)
                    fitted = _refit_warped_drawing_commands(
                        parsed_cmds,
                        max_err=refit_max_err,
                        cusp_angle_deg=refit_cusp_deg,
                        scale_f=scale_f_tps,
                    )
                    refit_cmds_after += len(fitted)
                    new_draw = ms._format_drawing_commands(fitted, precision=precision)
                    line_s = line_s[:m_draw.start(2)] + new_draw + line_s[m_draw.end(2):]
                    ev["ass_line"] = line_s
                    ev["cmd_count"] = len(fitted)
                    max_cmd_tps = max(max_cmd_tps, len(fitted))
                new_lines_tps.append(line_s)
            warp_res["lines"] = new_lines_tps
            if max_cmd_tps > 0:
                warp_res["max_cmd_count"] = max_cmd_tps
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
            if refit_bezier:
                refit_cmds_before += len(warped_cmds)
                warped_cmds = _refit_warped_drawing_commands(
                    warped_cmds,
                    max_err=refit_max_err,
                    cusp_angle_deg=refit_cusp_deg,
                    scale_f=scale_f,
                )
                refit_cmds_after += len(warped_cmds)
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
            if refit_bezier:
                refit_cmds_before += len(warped_cmds)
                warped_cmds = _refit_warped_drawing_commands(
                    warped_cmds,
                    max_err=refit_max_err,
                    cusp_angle_deg=refit_cusp_deg,
                    scale_f=scale_f,
                )
                refit_cmds_after += len(warped_cmds)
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

    gate_metrics: dict[str, Any] = {}
    if isinstance(mesh_doc.get("quality"), dict):
        gate_metrics.update(mesh_doc["quality"])
    if delaunay_stats is not None:
        gate_metrics["occluded_vertex_ratio"] = delaunay_stats["occluded_vertex_ratio"]
    if warp_res.get("max_cmd_count") is not None:
        gate_metrics["max_cmd_count"] = warp_res.get("max_cmd_count")
    gate_metrics["budget_exceeded"] = bool(warp_res.get("budget_exceeded", False))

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
        "quality_gate": evaluate_surface_quality_gate(gate_metrics),
        "warnings": warp_res.get("warnings", []),
        "events": warp_res.get("events", []),
        "lines": lines,
    }
    if refit_bezier:
        comp_ratio = round(refit_cmds_after / max(1, refit_cmds_before), 4) if refit_cmds_before else 1.0
        out_doc["refit_stats"] = {
            "enabled": True,
            "max_err_px": refit_max_err,
            "cusp_angle_deg": refit_cusp_deg,
            "cmds_before": refit_cmds_before,
            "cmds_after": refit_cmds_after,
            "compression_ratio": comp_ratio,
            "reduction_ratio": round(1.0 - comp_ratio, 4) if refit_cmds_before else 0.0,
        }
    if delaunay_stats is not None:
        out_doc["delaunay_stats"] = delaunay_stats
    return out_doc


# ---------------------------------------------------------------------------
# Extracted modules (re-exported here for 100% backwards compatibility)
# ---------------------------------------------------------------------------
from surface_warp_mesh import (  # noqa: E402
    _analyze_mesh_quality,
    _build_depth_geodesic_uv,
    _estimate_grid_iso_scale,
    _eval_depth_mesh,
    _load_depth_png_frame,
    _normal_map_from_depth,
    _regularize_mesh_arap_jacobi,
    _smooth_grid_tracks,
    _track_grid_local,
    render_mesh_distortion_qa_sheet,
    run_mesh_track,
)
from surface_warp_ribbon import (  # noqa: E402
    _apply_sparkle_bridge_guard,
    _centerline_jitter_rms,
    _detect_cadence_unique_indices,
    _extract_bright_cloth_mask,
    _extract_ink_band_mask,
    _extract_ribbon_medial,
    _extract_source_text_mask,
    _index_external_masks,
    _load_external_mask_roi,
    _make_crease_preserving_paint_over,
    _render_auto_ribbon_qa_sheet,
    _sample_dense_ribbon_from_mask,
    _skeleton_geodesic_path,
    _zhang_suen_thin,
    run_auto_ribbon,
)
from surface_warp_diagnose import (  # noqa: E402
    _recommend_surface_strategy,
    detect_suspect_frames,
    evaluate_surface_quality_gate,
    run_diagnose_surface,
)


# ---------------------------------------------------------------------------
# 7. CLI Entry Point & Self-Describing Schemas
# ---------------------------------------------------------------------------

COMMAND_SCHEMAS: dict[str, dict[str, Any]] = {
    "diagnose": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py diagnose",
        "output_schema": "ass-studio.surface-diagnose.v1",
        "required_args": [],
        "optional_flags": [
            "--frames-dir", "--frames-json", "--roi", "--range", "--surface-hint",
            "--fps", "--max-samples", "--output", "--force", "--compact",
        ],
        "minimal_example": {
            "frames_dir": "frames/",
            "roi": "100,80,320,180",
            "surface_hint": "cloth",
            "output": "surface_diagnose.json",
        },
        "notes": {
            "surface_hint": "Optional hint: auto | planar | cylinder | sphere | ribbon | cloth | skin | 3d | armor | face.",
            "routing": "Emits recommended tier, backend (local_cpu / alltracker_colab / cotracker3_colab / moge2_colab / matanyone_colab), cadence, shading mode, and ready-to-run command template.",
        },
    },
    "mesh-track": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py mesh-track",
        "output_schema": "ass-studio.mesh-track.v1",
        "required_args": ["--frames-dir", "--roi"],
        "optional_flags": [
            "--grid", "--ref-frame", "--backend", "--fb-thresh", "--smooth-window",
            "--arap-iters", "--arap-weight", "--qa-sheet", "--cadence", "--range",
            "--fps", "--output", "--force", "--compact",
        ],
        "minimal_example": {
            "frames_dir": "frames/",
            "roi": "100,80,240,120",
            "grid": "6x6",
            "backend": "auto",
            "smooth_window": 3,
            "arap_iters": 6,
            "arap_weight": 0.35,
            "cadence": 2,
            "range": [0, 30],
            "qa_sheet": "mesh_qa.png",
            "output": "mesh_track.json",
        },
        "notes": {
            "range": "Inclusive START END frame_index range for multi-shot clips; ref_frame is 0-based within the filtered range.",
            "cadence": "Tracks all consecutive frames internally for flow stability, then emits every Nth frame with end_ms stretched to next emitted frame or clip end.",
            "arap_iters": "Jacobi isometric/ARAP mesh regularization iterations (0=off, 4-10 recommended for non-rigid cloth to reduce UV stretch & inversions).",
        },
    },
    "auto-ribbon": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py auto-ribbon",
        "output_schema": "ass-studio.auto-ribbon.v1",
        "required_args": ["--frames-dir"],
        "optional_flags": [
            "--frames-json", "--range", "--roi", "--mask-mode", "--mask-dir", "--extract-mode", "--trim-ends", "--bridge-open-px", "--timing-mode", "--cols", "--control-points", "--export-spline", "--select-keyframes", "--min-keyframes", "--max-keyframes", "--keyframe-error-tol", "--diff-thresh",
            "--height-mode", "--height-smooth", "--max-height-ratio", "--spatial-smooth",
            "--temporal-smooth", "--max-temporal-disp", "--cloth-lum-min", "--cloth-sat-max",
            "--ink-lum-max", "--ink-sat-max", "--paint-over", "--paint-over-ass",
            "--paint-dilate", "--paint-blur", "--paint-layer", "--paint-style",
            "--slug", "--template-ass", "--fold-title", "--expanded", "--qa-sheet", "--distortion-heatmap",
            "--fps", "--output", "--force", "--compact",
        ],
        "minimal_example": {
            "frames_dir": "frames/",
            "frames_json": "frames/frames.json",
            "range": [0, 48],
            "roi": "120,80,640,320",
            "mask_mode": "auto",
            "extract_mode": "medial",
            "trim_ends": 0.06,
            "timing_mode": "midpoint",
            "cols": 24,
            "control_points": 5,
            "export_spline": "spline_proposal.json",
            "select_keyframes": True,
            "height_mode": "regularized",
            "max_height_ratio": 1.2,
            "qa_sheet": "auto_ribbon_qa.png",
            "distortion_heatmap": True,
            "output": "auto_ribbon.json",
        },
        "notes": {
            "proposal_role": "Treat auto-ribbon as an initial proposal generator: inspect suspect_frames + all-unique-sheet / qa-sheet, then patch only bad frames via --override-frames or edit 5-8 keyframes from --select-keyframes and render cleanly via `surface_warp.py spline-fbf`.",
            "mask_mode": "auto | bright-cloth | ink-band | source-text (multi-scale stroke morphology for colored/patterned surfaces) | external (uses --mask-dir from SAM2/MatAnyone).",
            "extract_mode": "Default 'medial' extracts the intrinsic curved skeleton spine (Zhang-Suen + weighted geodesic path + corner-Y pruning + perpendicular ray-cast) for U-shaped/tilted ribbons; 'columns' keeps legacy vertical x-slicing for axis-aligned horizontal banners.",
            "bridge_open_px": "Default 5 (adaptive for thick ribbons; 0 disables). Applies morphological opening + core-CC retention before skeletonization to sever thin bridges, plus temporal continuity outlier guard.",
            "timing_mode": "Default 'midpoint' snaps interior frame transitions to round(0.5*(prev_pts+cur_pts)/10)*10 ms so 23.976fps transitions never land 10ms late on libass (pass 'raw' for exact integer PTS).",
            "cadence": "Deduplicates static anime holds inside ROI via mean abs pixel diff >= --diff-thresh; preserves exact hold durations start_ms..end_ms.",
            "height_regularization": "Guarantees max(h)/min(h) <= --max-height-ratio per frame so sleeves/hands/folds never balloon letters.",
            "temporal_smooth": "Default 1 (off) for snappy 3s anime jumps; when >1, motion-adaptive blending only merges frames shifting <= --max-temporal-disp px.",
        },
    },
    "keyframe-select": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py keyframe-select",
        "output_schema": "ass-studio.spline-fbf.v1",
        "required_args": ["input_json"],
        "optional_flags": [
            "--min-keyframes", "--max-keyframes", "--error-tol-px", "--control-points",
            "--spline-basis", "--output", "--force", "--compact",
        ],
        "minimal_example": {
            "input_json": "spline_proposal.json",
            "min_keyframes": 5,
            "max_keyframes": 8,
            "error_tol_px": 4.0,
            "control_points": 5,
            "output": "spline_keyframes.json",
        },
        "notes": {
            "purpose": "Reduces a dense 20-60 frame ribbon/spline JSON into 5-8 extremum keyframes (`spline_keyframes`) while keeping exact per-frame timing in `frames` for smooth `_interp_spline_frame` playback (Hybrid 85/15).",
        },
    },
    "spline-fbf": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py spline-fbf",
        "output_schema": "ass-studio.surface-project.v1",
        "required_args": ["spec_json"],
        "optional_flags": ["--override-frames", "--output-ass", "--output", "--template-ass", "--actor", "--fold-title", "--expanded", "--force", "--compact"],
        "spec_fields": {
            "spline_json": "Path to editable ass-studio.spline-fbf.v1 proposal (or ass-studio.auto-ribbon.v1 JSON)",
            "spline_keyframes": "List of {frame_index?, time_ms, end_ms?, control_points: [[x,y],...], height_px?}",
            "override_frames": "Optional compact delta list/dict/path overriding ONLY specific frame_index/time_ms entries (or pass --override-frames <delta.json>)",
            "control_points": "3-5 (or K>=2) [x, y] centerline points for single-frame or static curve",
            "height_px": "Normalized ribbon/text band height in px (scalar locks uniform height; eliminates pumping)",
            "anchor": "center (default) | left | right | float in [0, 1] along u_range",
            "scale_mode": "uniform_height (default, zero size pumping) | fit_arc",
            "lock_shot_height": "Boolean (default false); locks all frames to shot median height_px",
            "spline_basis": "natural_cubic (default, C2 zero-curvature endpoints) | bezier",
            "render_mode": "vector (default) | per-char",
            "u_range": "[u_min, u_max] arc-length fraction (default [0, 1])",
            "v_scale": "Vertical height fraction around centerline (default 1.0)",
            "drawing": "ASS drawing string (alternative to text+font)",
            "text": "UTF-8 sign text (used with font)",
            "font": "Path to .ttf/.otf/.ttc font",
            "fontsize": "Font size in px (default 64.0)",
        },
        "minimal_example": {
            "render_mode": "vector",
            "drawing": "m 0 0 l 240 0 240 48 0 48 c",
            "height_px": 72.0,
            "anchor": "center",
            "scale_mode": "uniform_height",
            "spline_basis": "natural_cubic",
            "frames": [
                {"frame_index": 0, "time_ms": 0, "end_ms": 83, "control_points": [[200, 300], [360, 275], [520, 290], [680, 320]]},
                {"frame_index": 2, "time_ms": 83, "end_ms": 167, "control_points": [[200, 305], [360, 290], [520, 305], [680, 315]]},
            ],
        },
    },
    "project": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "surface_warp.py project",
        "output_schema": "ass-studio.surface-project.v1",
        "required_args": ["spec_json"],
        "optional_flags": ["--override-frames", "--output-ass", "--output", "--template-ass", "--actor", "--fold-title", "--expanded", "--force", "--compact"],
        "spec_fields": {
            "surface": "cylinder | sphere | bicubic_fbf | dense_mesh | ribbon_fbf | spline_fbf | depth_mesh",
            "render_mode": "vector | per-char (bicubic_fbf/dense_mesh/ribbon_fbf require vector; spline_fbf/depth_mesh support both)",
            "depth_json": "depth_mesh: path to ass-studio.surface-depth.v1 JSON (normal_convention: toward_camera_pos_z)",
            "depth_frames": "depth_mesh: inline list of {frame_index, time_ms, end_ms, pts_2d, normals, pts_3d?, visibility?}",
            "depth_png": "depth_mesh: local CPU mode — path (or list) to 8/16-bit depth PNG (+ roi, fx, fy, depth_scale, invert_depth)",
            "uv_mode": "depth_mesh: auto (default: geodesic if pts_3d present else linear) | geodesic (3D arc-length parameterization) | linear",
            "depth_jump_thresh": "depth_mesh: relative depth discontinuity threshold for culling foreground/background bridge quads (default 0.12)",
            "normal_cull_cos": "depth_mesh: cull contours/chars where interpolated nz < normal_cull_cos (default 0.10)",
            "shading": "Alias for lambert_shading; enables normal-driven OKLab shading on cylinder/sphere/depth_mesh",
            "refit_bezier": "Boolean (default false); Schneider 1990 post-warp cubic Bezier refitter to shrink command count while preserving cusps",
            "refit_max_err": "Schneider refit max pixel tolerance (default 0.6)",
            "refit_cusp_deg": "Schneider refit corner/cusp preservation threshold in degrees (default 35.0)",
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
            "refit_bezier": True,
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
            "refit_bezier": "Boolean (default false); Schneider 1990 post-warp cubic Bezier refitter to shrink command count while preserving cusps",
            "refit_max_err": "Schneider refit max pixel tolerance (default 0.6)",
            "refit_cusp_deg": "Schneider refit corner/cusp preservation threshold in degrees (default 35.0)",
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
            "mode": "mls_rigid",
            "text": "ÁO",
            "font": "font.ttf",
            "fontsize": 64,
            "mesh_track_json": "mesh_track.json",
            "fit_mode": "fit",
            "refit_bezier": True,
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
            "mode": "strip | shadow-layer | cel-shadow",
            "axis": "x | y",
            "bands": "Number of luminance strips (default 8)",
            "cel_levels": "cel-shadow: number of quantized anime cel shadow tones (2 or 3, default 2)",
            "cel_shadow_opacity": "cel-shadow: max alpha opacity 0..1 (default 0.38)",
            "cel_blur": "cel-shadow: edge blur in px (default 0.6 for crisp anime cel shadows)",
            "cel_min_area": "cel-shadow: min contour area in px^2 (default 24)",
            "cel_contour_epsilon": "cel-shadow: polygon simplification epsilon in px (default 1.5)",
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
            "mode": "cel-shadow",
            "cel_levels": 2,
            "cel_blur": 0.6,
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

    p_dg = sub.add_parser("diagnose", help="Stage-0 surface diagnosis & deterministic pipeline routing")
    p_dg.add_argument("--frames-dir", default=None, help="Directory of PNG frames or frames.json manifest")
    p_dg.add_argument("--frames-json", default=None, help="Optional explicit frames.json manifest override")
    p_dg.add_argument("--roi", default=None, help="Target ROI as x,y,w,h")
    p_dg.add_argument("--range", nargs=2, type=int, metavar=("START", "END"), default=None, help="Inclusive frame_index range START END")
    p_dg.add_argument("--surface-hint", default="auto", help="Surface hint: auto|planar|cylinder|sphere|ribbon|cloth|skin|3d|armor|face")
    p_dg.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_dg.add_argument("--max-samples", type=int, default=9, help="Max evenly sampled frames for texture/motion probing")
    p_dg.add_argument("--output", default=None, help="Output surface_diagnose.json path")
    p_dg.add_argument("--force", action="store_true")

    p_mt = sub.add_parser("mesh-track", help="Track non-rigid grid locally (PyrLK + dense DIS fallback + ARAP)")
    p_mt.add_argument("--frames-dir", help="Directory of PNG frames or frames.json manifest")
    p_mt.add_argument("--roi", help="Target ROI as x,y,w,h")
    p_mt.add_argument("--grid", default="6x6", help="Seed grid NxM (default: 6x6)")
    p_mt.add_argument("--ref-frame", "--anchor-frame", dest="ref_frame", type=int, default=0)
    p_mt.add_argument("--backend", choices=("auto", "pyrlk", "dis"), default="auto")
    p_mt.add_argument("--fb-thresh", type=float, default=1.5)
    p_mt.add_argument("--smooth-window", type=int, default=3)
    p_mt.add_argument("--arap-iters", type=int, default=0, help="Jacobi isometric/ARAP regularization iterations (default: 0; try 4-10 for cloth)")
    p_mt.add_argument("--arap-weight", type=float, default=0.35, help="ARAP edge-length stiffness blend weight in (0, 1] (default: 0.35)")
    p_mt.add_argument("--qa-sheet", default=None, help="Optional PNG contact sheet showing mesh UV distortion/stretch heatmap")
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
    p_ar.add_argument("--mask-mode", choices=("auto", "bright-cloth", "ink-band", "source-text", "external"), default="auto")
    p_ar.add_argument("--mask-dir", default=None, help="Optional external binary/alpha mask PNG dir or roto_manifest.json (SAM2/MatAnyone)")
    p_ar.add_argument("--extract-mode", choices=("medial", "columns"), default="medial", help="Ribbon extraction geometry: intrinsic medial-axis spine (default) or vertical columns")
    p_ar.add_argument("--trim-ends", type=float, default=0.06, help="Fraction of arc-length trimmed from each end in medial mode (default: 0.06)")
    p_ar.add_argument("--bridge-open-px", type=int, default=5, help="Morphological opening px before skeletonization to sever sparkle bridges (default: 5; 0 disables)")
    p_ar.add_argument("--timing-mode", choices=("midpoint", "raw"), default="midpoint", help="Snap interior transitions to centisecond midpoints (default: midpoint, fixes 23.976fps late switch)")
    p_ar.add_argument("--cols", type=int, default=24, help="Number of ribbon sample columns (default: 24)")
    p_ar.add_argument("--control-points", type=int, default=5, help="Compact editable spline control points per frame (3..9, default: 5)")
    p_ar.add_argument("--export-spline", default=None, help="Optional output path for editable ass-studio.spline-fbf.v1 proposal JSON")
    p_ar.add_argument("--select-keyframes", action="store_true", help="Condense --export-spline to 5-8 extremum keyframes (Hybrid 85/15)")
    p_ar.add_argument("--min-keyframes", type=int, default=5, help="Min extremum keyframes when --select-keyframes is enabled (default: 5)")
    p_ar.add_argument("--max-keyframes", type=int, default=8, help="Max extremum keyframes when --select-keyframes is enabled (default: 8)")
    p_ar.add_argument("--keyframe-error-tol", type=float, default=4.0, help="Interpolation error tolerance in px for --select-keyframes (default: 4.0)")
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
    p_ar.add_argument("--distortion-heatmap", action="store_true", help="Color QA sheet ribbon segments green->yellow->red by local height distortion + UV ticks")
    p_ar.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_ar.add_argument("--output", default=None, help="Output auto_ribbon.json path")
    p_ar.add_argument("--force", action="store_true")

    p_ks = sub.add_parser("keyframe-select", help="Condense a dense ribbon/spline JSON into 5-8 extremum spline_fbf keyframes (Hybrid 85/15)")
    p_ks.add_argument("input_json", nargs="?", help="Input ass-studio.auto-ribbon.v1 or ass-studio.spline-fbf.v1 JSON")
    p_ks.add_argument("--min-keyframes", type=int, default=5, help="Minimum selected keyframes (default: 5)")
    p_ks.add_argument("--max-keyframes", type=int, default=8, help="Maximum selected keyframes (default: 8)")
    p_ks.add_argument("--error-tol-px", type=float, default=4.0, help="Stop adding keyframes above --min-keyframes once max error <= tol (default: 4.0)")
    p_ks.add_argument("--control-points", type=int, default=5, help="Number of control points per keyframe (3..9, default: 5)")
    p_ks.add_argument("--spline-basis", choices=("natural_cubic", "bezier"), default="natural_cubic")
    p_ks.add_argument("--output", default=None, help="Output keyframe-first spline_fbf JSON path")
    p_ks.add_argument("--force", action="store_true")

    for cname, chelp in (
        ("spline-fbf", "Agent-First low-DOF 3-5 control-point spline FBF projection (uniform height, smooth endpoints)"),
        ("project", "Project text/vector onto FBF surface (cylinder, sphere, bicubic_fbf, dense_mesh, ribbon_fbf, spline_fbf, depth_mesh)"),
        ("adhere", "End-to-end non-rigid mesh adhesion with ROI/UV glyph alignment"),
        ("shade-fbf", "Generate multi-frame FBF OKLab fold luminance strips, shadow-layer, or anime cel-shadow"),
    ):
        pc = sub.add_parser(cname, help=chelp)
        pc.add_argument("spec_json", nargs="?", help=f"{cname} specification JSON")
        if cname in ("spline-fbf", "project"):
            pc.add_argument("--override-frames", default=None, help="Compact JSON delta overriding ONLY specific frame_index/time_ms entries")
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

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and "--schema" in raw_argv and set(raw_argv).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "surface_warp.py",
                "subcommands": list(sub.choices.keys()),
                "minimal_example": "python3 scripts/surface_warp.py diagnose --frames-dir frames --roi 100,80,320,180 --compact",
            },
            compact=("--compact" in raw_argv),
        )

    args = parser.parse_args(argv)
    cmd = args.command
    if getattr(args, "schema", False):
        return agent_io.emit_schema(COMMAND_SCHEMAS[cmd], compact=args.compact)

    try:
        if cmd == "diagnose":
            res = run_diagnose_surface(
                frames_dir=args.frames_dir,
                frames_json=args.frames_json,
                roi=args.roi,
                frame_range=tuple(args.range) if args.range is not None else None,
                surface_hint=args.surface_hint,
                fps=args.fps,
                max_samples=args.max_samples,
                out_json=args.output,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact, report_path=args.output)
            return 0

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
                arap_iters=args.arap_iters,
                arap_weight=args.arap_weight,
                qa_sheet=args.qa_sheet,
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
                "quality_gate": res.get("quality_gate"),
                "qa_sheet": res.get("qa_sheet"),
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
                mask_dir=args.mask_dir,
                extract_mode=args.extract_mode,
                trim_ends=args.trim_ends,
                bridge_open_px=args.bridge_open_px,
                timing_mode=args.timing_mode,
                cols=args.cols,
                control_points_count=args.control_points,
                export_spline_json=args.export_spline,
                select_keyframes=args.select_keyframes,
                min_keyframes=args.min_keyframes,
                max_keyframes=args.max_keyframes,
                keyframe_error_tol=args.keyframe_error_tol,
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
                distortion_heatmap=args.distortion_heatmap,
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
                    "mask_mode": res["mask_mode"],
                    "extract_mode": res["extract_mode"],
                    "trim_ends": res["trim_ends"],
                    "bridge_open_px": res["bridge_open_px"],
                    "timing_mode": res["timing_mode"],
                    "cols": res["cols"],
                    "height_mode": res["height_mode"],
                    "metrics": res["metrics"],
                    "quality_gate": res.get("quality_gate"),
                    "suspect_frames": res.get("suspect_frames", []),
                    "zoom_audit_cmd": res.get("zoom_audit_cmd"),
                    "outlier_fallback_frames": res["outlier_fallback_frames"],
                    "output": res.get("output"),
                }
                if "spline_proposal" in res:
                    summary["spline_proposal"] = res["spline_proposal"]
                if "paint_over" in res:
                    summary["paint_over"] = res["paint_over"]
                if "qa_sheet" in res:
                    summary["qa_sheet"] = res["qa_sheet"]
                agent_io.emit_json(summary, compact=args.compact, report_path=args.output)
            else:
                agent_io.emit_json(res, compact=args.compact, report_path=args.output)
            return 0

        if cmd == "keyframe-select":
            if not args.input_json:
                return agent_io.emit_error(
                    "missing_input_json",
                    "keyframe-select requires <input_json>",
                    field_path="$.input_json",
                    schema_cmd="python3 scripts/surface_warp.py keyframe-select --schema",
                )
            in_p = Path(args.input_json).resolve()
            src_doc = json.loads(in_p.read_text(encoding="utf-8"))
            kf_doc = select_spline_keyframes(
                src_doc,
                min_keyframes=args.min_keyframes,
                max_keyframes=args.max_keyframes,
                error_tol_px=args.error_tol_px,
                control_points_count=args.control_points,
                spline_basis=args.spline_basis,
            )
            if args.output:
                out_p = _preflight_write(args.output, [in_p], force=args.force)
                out_p.write_text(json.dumps(kf_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                kf_doc["output"] = str(out_p)
            if args.output and agent_io.is_compact(args.compact):
                compact_ks = {
                    "schema": kf_doc["schema"],
                    "surface": kf_doc["surface"],
                    "keyframe_mode": kf_doc["keyframe_mode"],
                    "height_px": kf_doc["height_px"],
                    "control_points_count": kf_doc["control_points_count"],
                    "selection_summary": kf_doc["selection_summary"],
                    "output": kf_doc["output"],
                }
                agent_io.emit_json(compact_ks, compact=True, report_path=args.output)
            else:
                agent_io.emit_json(kf_doc, compact=args.compact, report_path=args.output)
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
        override_path = getattr(args, "override_frames", None)
        if override_path:
            spec = dict(spec)
            spec["override_frames"] = str(Path(override_path).resolve())

        if cmd == "spline-fbf":
            spec = dict(spec)
            spec["surface"] = "spline_fbf"
            res = project_surface_sequence(spec)
        elif cmd == "project":
            res = project_surface_sequence(spec)
        elif cmd == "adhere":
            res = adhere_surface_sequence(spec)
        else:
            res = generate_fold_shading_fbf(spec)

        protected = [spec_path, args.template_ass]
        if override_path:
            protected.append(Path(override_path).resolve())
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
            if res.get("zoom_audit_cmd"):
                res["zoom_audit_cmd"] = res["zoom_audit_cmd"].replace("<candidate.ass>", str(out_ass))

        if args.output:
            out_rep = _preflight_write(args.output, protected, force=args.force)
            out_rep.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        if cmd == "shade-fbf" and agent_io.is_compact(args.compact):
            emit_payload = {k: v for k, v in res.items() if k != "lines"}
            emit_payload["line_count"] = len(res.get("lines", []))
            if args.output_ass:
                emit_payload["output_ass"] = str(Path(args.output_ass).resolve())
            agent_io.emit_json(emit_payload, compact=True, report_path=args.output)
        elif cmd in ("project", "spline-fbf") and agent_io.is_compact(args.compact) and (args.output_ass or args.output):
            emit_payload = {k: v for k, v in res.items() if k not in ("events", "lines")}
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
