#!/usr/bin/env python3
"""Shared base utilities, ribbon presets, mesh math, and I/O helpers for `surface_warp*`.

Acyclic base layer imported by `surface_warp_diagnose.py`, `surface_warp_mesh.py`,
`surface_warp_ribbon.py`, `surface_warp_shading.py`, and `surface_warp.py` so none
of the submodules ever need circular reverse imports back into `surface_warp`.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import _common  # noqa: E402

agent_io = _common.load_agent_io()

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
CAMERA_DIST_DEFAULT = 312.5
SURFACE_GROUP_KEY = "03_SURFACE"
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


# ---------------------------------------------------------------------------
# Named presets for ribbon/cloth extraction (replaces hardcoded anime magic numbers)
# ---------------------------------------------------------------------------

RIBBON_PRESETS: dict[str, dict[str, Any]] = {
    "anime_bright_cloth": {
        "cloth_lum_min": 200.0,
        "cloth_sat_max": 16.0,
        "ink_lum_max": 115.0,
        "ink_sat_max": 30.0,
        "invert_luma": False,
        "open_kernel": 3,
        "close_kernel": 7,
        "soft_lum_delta": 30.0,
        "soft_sat_delta": 14.0,
        "collar_diameter_px": 71,
        "max_grow_ratio": 1.55,
    },
    "dark_fabric": {
        "cloth_lum_min": 85.0,
        "cloth_sat_max": 42.0,
        "ink_lum_max": 200.0,
        "ink_sat_max": 45.0,
        "invert_luma": True,
        "open_kernel": 3,
        "close_kernel": 7,
        "soft_lum_delta": 25.0,
        "soft_sat_delta": 16.0,
        "collar_diameter_px": 51,
        "max_grow_ratio": 1.45,
    },
    "general_sign": {
        "cloth_lum_min": 140.0,
        "cloth_sat_max": 85.0,
        "ink_lum_max": 100.0,
        "ink_sat_max": 60.0,
        "invert_luma": False,
        "open_kernel": 3,
        "close_kernel": 5,
        "soft_lum_delta": 20.0,
        "soft_sat_delta": 20.0,
        "collar_diameter_px": 41,
        "max_grow_ratio": 1.40,
    },
}


def resolve_ribbon_preset(
    name: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return resolved ribbon extraction thresholds for a named preset + explicit overrides."""
    preset_key = str(name or "anime_bright_cloth").strip().lower()
    if preset_key not in RIBBON_PRESETS:
        valid = ", ".join(sorted(RIBBON_PRESETS.keys()))
        raise ValueError(f"Unknown ribbon preset {name!r} (valid presets: {valid})")
    cfg = dict(RIBBON_PRESETS[preset_key])
    cfg["preset"] = preset_key
    for k, v in (overrides or {}).items():
        if v is not None:
            cfg[k] = v
    return cfg


# ---------------------------------------------------------------------------
# Lazy dependency helpers & basic utilities
# ---------------------------------------------------------------------------

def _numpy():
    try:
        return _common.lazy_numpy("surface_warp")
    except ImportError as exc:
        raise RuntimeError("surface_warp requires numpy in this Python interpreter") from exc


def _cv2():
    try:
        return _common.lazy_cv2("surface_warp")
    except ImportError as exc:
        raise RuntimeError("surface_warp requires opencv-python (cv2) for this operation") from exc


def _pil_image():
    try:
        return _common.lazy_pil("surface_warp")[0]
    except ImportError as exc:
        raise RuntimeError("surface_warp requires Pillow (PIL) for this operation") from exc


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
    return _common.format_ass_time(ms)


def _format_ass_bgr(rgb: Sequence[float]) -> str:
    return _common.format_ass_bgr(rgb[0], rgb[1], rgb[2])


def _format_ass_alpha(alpha_byte: float) -> str:
    return _common.format_ass_alpha(alpha_byte)


def _fmt_num(v: float, precision: int = 2) -> str:
    return _common.fmt_num(v, ndigits=precision)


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
    """Write lines to a candidate .ass file safely."""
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
    ordered_files, indices, _rebased = (
        agent_io.normalize_frame_indices_0based(files)
        if hasattr(agent_io, "normalize_frame_indices_0based")
        else (sorted(files), list(range(len(files))), False)
    )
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


def _points_bbox_roi(pts: Sequence[Sequence[float]]) -> list[float]:
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    return [x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)]


def _midpoint_boundary_ms(
    prev_pts_ms: float | None,
    cur_pts_ms: float,
    *,
    is_first_clip_frame: bool = False,
) -> int:
    """Snap a frame transition boundary to the nearest 10ms ASS centisecond midpoint."""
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


# ---------------------------------------------------------------------------
# Mesh / Catmull-Rom / Ribbon math
# ---------------------------------------------------------------------------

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
    """Evaluate arbitrary (Nv, Nu, 2) row-major `[row=v][col=u]` mesh at (u01, v01)."""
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

    diffs = np.diff(c_dense, axis=0)
    seg_lens = np.linalg.norm(diffs, axis=1)
    s_grid = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total_len = float(s_grid[-1])
    if total_len < 1e-4:
        raise ValueError("Ribbon centerline has zero arc length")

    tang = np.zeros_like(c_dense)
    tang[0] = c_dense[1] - c_dense[0]
    tang[-1] = c_dense[-1] - c_dense[-2]
    if n_dense > 2:
        tang[1:-1] = c_dense[2:] - c_dense[:-2]
    t_norms = np.linalg.norm(tang, axis=1, keepdims=True)
    tang = tang / np.maximum(1e-9, t_norms)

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


# ---------------------------------------------------------------------------
# Cadence deduplication & preset-aware cloth mask extraction
# ---------------------------------------------------------------------------

def _detect_cadence_unique_indices(grays_roi: list[Any], diff_thresh: float = 2.5) -> tuple[list[int], list[float]]:
    """Deduplicate static anime holds inside ROI via mean abs pixel diff against last unique frame."""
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
    preset: str | None = None,
    invert_luma: bool | None = None,
    open_kernel: int | None = None,
    close_kernel: int | None = None,
):
    """Extract cloth/banner mask inside ROI with internal holes filled.

    Supports named `RIBBON_PRESETS` (`anime_bright_cloth`, `dark_fabric`, `general_sign`)
    while preserving default `lum_min=200.0, sat_max=16.0` behavior.
    """
    cv2 = _cv2()
    np = _numpy()
    cfg = resolve_ribbon_preset(preset) if preset else dict(RIBBON_PRESETS["anime_bright_cloth"])
    eff_lum = float(cfg["cloth_lum_min"]) if (preset and lum_min == 200.0) else float(lum_min)
    eff_sat = float(cfg["cloth_sat_max"]) if (preset and sat_max == 16.0) else float(sat_max)
    eff_inv = bool(cfg["invert_luma"]) if invert_luma is None else bool(invert_luma)
    k_open = max(1, int(cfg["open_kernel"] if open_kernel is None else open_kernel))
    k_close = max(1, int(cfg["close_kernel"] if close_kernel is None else close_kernel))

    rx, ry, rw, rh = roi_xywh
    sub = img_bgr[ry:ry + rh, rx:rx + rw]
    b, g, r = sub[:, :, 0].astype(np.int16), sub[:, :, 1].astype(np.int16), sub[:, :, 2].astype(np.int16)
    lum = (b + g + r) / 3.0
    sat = np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r)
    lum_ok = (lum <= eff_lum) if eff_inv else (lum >= eff_lum)
    raw = (lum_ok & (sat <= eff_sat)).astype(np.uint8)
    opened = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((k_open, k_open), np.uint8)) if k_open > 1 else raw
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
    closed = cv2.morphologyEx(comp, cv2.MORPH_CLOSE, np.ones((k_close, k_close), np.uint8)) if k_close > 1 else comp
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


# ---------------------------------------------------------------------------
# Natural cubic / Bezier splines & keyframe selection
# ---------------------------------------------------------------------------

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
    """Pure geometric metric: max turning angle (deg) at left/right endpoints."""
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

    if c.shape[0] <= 6:
        angles = [_angle_deg(diffs[0], diffs[1]), _angle_deg(diffs[-2], diffs[-1])]
        return round(max(angles), 2)

    left_outer_12 = _pt_at(0.12) - _pt_at(0.0)
    left_inner_12 = _pt_at(0.35) - _pt_at(0.12)
    right_inner_12 = _pt_at(0.88) - _pt_at(0.65)
    right_outer_12 = _pt_at(1.0) - _pt_at(0.88)
    return round(max(
        _angle_deg(left_outer_12, left_inner_12),
        _angle_deg(right_inner_12, right_outer_12),
    ), 2)


def _fit_control_points_from_centerline(centerline, n_points: int = 5) -> list[list[float]]:
    """Extract K (3..9) smooth, low-DOF spline control points from a dense centerline."""
    np = _numpy()
    c = np.asarray(centerline, dtype=float)
    if c.ndim != 2 or c.shape[1] != 2 or c.shape[0] < 2:
        raise ValueError("centerline requires shape (N>=2, 2)")
    k = max(2, min(9, int(n_points)))
    if c.shape[0] == 2:
        ts = np.linspace(0.0, 1.0, k)[:, None]
        pts = c[0][None, :] + ts * (c[1] - c[0])[None, :]
        return [[round(float(x), 2), round(float(y), 2)] for x, y in pts]

    diffs = np.diff(c, axis=0)
    seg = np.linalg.norm(diffs, axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(s[-1])
    if total < 1e-4:
        return [[round(float(c[0, 0]), 2), round(float(c[0, 1]), 2)] for _ in range(k)]

    n_u = max(48, c.shape[0] * 2)
    su = np.linspace(0.0, total, n_u)
    cu = np.stack([np.interp(su, s, c[:, 0]), np.interp(su, s, c[:, 1])], axis=1)
    cu_sm = _smooth_1d_gaussian(cu, max(1.0, n_u * 0.03))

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
    """Build exact arc-length lookup table from spline control points + uniform/per-point height."""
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


def _interp_spline_frame(
    kf_a: dict[str, Any],
    kf_b: dict[str, Any],
    u: float,
    *,
    default_height: float = 80.0,
    spline_basis: str = "natural_cubic",
) -> dict[str, Any]:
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
    """Select compact extremum keyframes (default 5-8) from a dense ribbon/spline sequence."""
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
        schedule.append({"frame_index": int(fi), "time_ms": t0, "end_ms": t1})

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
            "error_tol_px": round(tol, 3),
            "hit_max_keyframes": len(selected_kfs) >= k_max and max_err > tol,
        },
        "quality_gate": {
            "status": "WARN" if max_err > tol else "PASS",
            "warnings": (
                [
                    f"max_interp_error_px={round(max_err, 2)} exceeds error_tol_px={round(tol, 2)} "
                    f"(selected {len(selected_kfs)}/{k_max} keyframes); raise --max-keyframes or use dense spline-fbf."
                ]
                if max_err > tol
                else []
            ),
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


__all__ = [
    "agent_io",
    "IMAGE_EXTS",
    "CAMERA_DIST_DEFAULT",
    "SURFACE_GROUP_KEY",
    "_SLUG_RE",
    "RIBBON_PRESETS",
    "resolve_ribbon_preset",
    "_numpy",
    "_cv2",
    "_pil_image",
    "_motion_studio",
    "_sanitize_slug",
    "_sanitize_actor_value",
    "_resolve_actor",
    "_format_ass_time",
    "_format_ass_bgr",
    "_format_ass_alpha",
    "_fmt_num",
    "_preflight_write",
    "_wrap_ass_lines_with_fold",
    "_write_ass_output",
    "_parse_roi",
    "_parse_grid",
    "_load_frame_records",
    "_seed_grid_points",
    "_points_bbox_roi",
    "_midpoint_boundary_ms",
    "_resolve_frame_schedule",
    "_catmull_rom_blend",
    "_catmull_rom_1d",
    "_eval_dense_mesh",
    "_smooth_1d_gaussian",
    "_regularize_ribbon_heights",
    "_sample_polyline_catmull",
    "_build_ribbon_table",
    "_detect_cadence_unique_indices",
    "_extract_bright_cloth_mask",
    "_eval_natural_cubic_spline",
    "_eval_bernstein_bezier",
    "_compute_centerline_endpoint_bend_deg",
    "_fit_control_points_from_centerline",
    "_build_spline_table",
    "_interp_spline_frame",
    "_resample_control_points_k",
    "select_spline_keyframes",
]
