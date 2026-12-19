#!/usr/bin/env python3
"""Depth Anything V2 + Surface Normals 3D surface extraction worker for ASS Studio.

Extracts dense `(Nv, Nu)` row-major 3D surface grids with unit normals facing the
camera (`"normal_convention": "toward_camera_pos_z"`, `nz > 0` front-facing) and
emits `ass-studio.surface-depth.v1` JSON directly consumable by
`scripts/surface_warp.py project` (`surface: "depth_mesh"`).

Two supported backends (zero new mandatory dependencies; lazy-imports optional deps):
  - `depth_anything_v2` (default; Colab GPU via `transformers` pipeline for
    `depth-anything/Depth-Anything-V2-{Small,Base,Large}-hf` or metric variants).
    When `torch`/`transformers` are unavailable, emits a structured error / UNKNOWN
    pointing to Colab GPU (`colab_bridge.py run depth-surface`) or `--backend external_depth_png`.
  - `external_depth_png` (local CPU; ingests 8-bit or 16-bit depth PNG sequence from
    Blender, After Effects, Marigold, Metric3D, or exported Depth Anything maps).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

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
        def add_compact_arg(p: argparse.ArgumentParser) -> None:
            p.add_argument("--compact", action="store_true", help="Emit compact 1-line JSON summary")

        @staticmethod
        def add_schema_arg(p: argparse.ArgumentParser) -> None:
            p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

        @classmethod
        def emit_json(cls, data: Any, *, compact: bool = False, max_items: int = 12, report_path: str | Path | None = None, stream: Any = None) -> None:
            out = stream if stream is not None else sys.stdout
            is_c = cls.is_compact(compact)
            payload = data
            if is_c and report_path is not None and isinstance(payload, dict):
                payload = dict(payload)
                payload["full_report"] = str(Path(report_path).resolve())
            print(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=None if is_c else 2,
                    separators=(",", ":") if is_c else None,
                ),
                file=out,
            )

        @classmethod
        def emit_schema(cls, schema_dict: dict[str, Any], *, compact: bool = False, stream: Any = None) -> int:
            cls.emit_json(schema_dict, compact=compact, stream=stream)
            return 0

        @staticmethod
        def emit_error(
            code: str,
            message: str,
            *,
            field_path: str | None = None,
            hint: str | None = None,
            schema_cmd: str | None = None,
            exit_code: int = 2,
            stream: Any = None,
        ) -> int:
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


SCHEMA_NAME = "ass-studio.surface-depth.v1"
NORMAL_CONVENTION = "toward_camera_pos_z"
DEFAULT_MODEL_ID = "depth-anything/Depth-Anything-V2-Small-hf"
DEFAULT_CACHE_DIR = "/content/drive/MyDrive/ass_studio_cache/models"
MODEL_ALIASES: dict[str, str] = {
    "small": "depth-anything/Depth-Anything-V2-Small-hf",
    "base": "depth-anything/Depth-Anything-V2-Base-hf",
    "large": "depth-anything/Depth-Anything-V2-Large-hf",
    "metric-indoor-small": "depth-anything/Depth-Anything-V2-Metric-Indoor-Small-hf",
    "metric-outdoor-small": "depth-anything/Depth-Anything-V2-Metric-Outdoor-Small-hf",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}

SURFACE_DEPTH_CLI_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/surface_depth_worker.py",
    "output_schema": SCHEMA_NAME,
    "normal_convention": NORMAL_CONVENTION,
    "backends": ["depth_anything_v2", "external_depth_png"],
    "required_args": ["--out-json", "(--frames-dir | --depth-dir)"],
    "optional_flags": [
        "--backend",
        "--model",
        "--frames-dir",
        "--depth-dir",
        "--mask-dir",
        "--roi",
        "--grid",
        "--play-res",
        "--fx",
        "--fy",
        "--cx",
        "--cy",
        "--fov-deg",
        "--smooth-sigma",
        "--depth-convention",
        "--z-near",
        "--z-far",
        "--depth-scale",
        "--depth-offset",
        "--range",
        "--cadence",
        "--timing-mode",
        "--fps",
        "--normal-preview-dir",
        "--cache-dir",
        "--device",
        "--fp16",
        "--force",
        "--compact",
    ],
    "minimal_example": {
        "backend": "external_depth_png",
        "depth_dir": "depth_pngs/",
        "roi": "100,80,320,180",
        "grid": "12x8",
        "play_res": "1920x1080",
        "out_json": "surface_depth.json",
    },
}


# ---------------------------------------------------------------------------
# Lazy optional imports
# ---------------------------------------------------------------------------

def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("surface_depth_worker requires numpy") from exc
    return np


def _pil_image():
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("surface_depth_worker requires Pillow (PIL)") from exc
    return Image


def _try_cv2():
    try:
        import cv2
        return cv2
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# Pure geometry helpers (reusable by tests & downstream tools)
# ---------------------------------------------------------------------------

def _gaussian_smooth_2d(arr, sigma: float):
    """Smooth a 2D float64 array using cv2 if present, else pure-NumPy separable Gaussian."""
    np = _numpy()
    s = float(sigma)
    if s <= 0.0:
        return np.asarray(arr, dtype=np.float64)
    a = np.asarray(arr, dtype=np.float64)
    cv2 = _try_cv2()
    if cv2 is not None:
        return cv2.GaussianBlur(a, (0, 0), sigmaX=s, sigmaY=s, borderType=cv2.BORDER_REPLICATE)
    radius = max(1, int(math.ceil(3.0 * s)))
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (x / s) ** 2)
    kernel /= kernel.sum()
    padded_x = np.pad(a, ((0, 0), (radius, radius)), mode="edge")
    tmp = np.apply_along_axis(lambda row: np.convolve(row, kernel, mode="valid"), axis=1, arr=padded_x)
    padded_y = np.pad(tmp, ((radius, radius), (0, 0)), mode="edge")
    return np.apply_along_axis(lambda col: np.convolve(col, kernel, mode="valid"), axis=0, arr=padded_y)


def depth_to_point_cloud(
    depth: Any,
    fx: float,
    fy: float,
    cx: float,
    cy: float,
) -> Any:
    """Back-project a 2D depth map `Z(v, u)` to camera-space 3D points `(H, W, 3)`.

    Coordinates follow OpenCV screen layout: `+X` right, `+Y` down, `+Z` depth away from camera.
    `X = (u - cx) * Z / fx`, `Y = (v - cy) * Z / fy`, `Z = depth`.
    """
    np = _numpy()
    z = np.asarray(depth, dtype=np.float64)
    if z.ndim != 2:
        raise ValueError(f"depth must be 2D (H, W), got shape {z.shape}")
    if fx <= 0 or fy <= 0:
        raise ValueError(f"Camera focal lengths must be positive: fx={fx}, fy={fy}")
    h, w = z.shape
    u = np.arange(w, dtype=np.float64)[None, :]
    v = np.arange(h, dtype=np.float64)[:, None]
    x = (u - float(cx)) * z / float(fx)
    y = (v - float(cy)) * z / float(fy)
    return np.stack([x, y, z], axis=-1)


def normal_map_from_depth(
    depth: Any,
    fx: float,
    fy: float,
    smooth_sigma: float = 1.0,
    *,
    cx: float | None = None,
    cy: float | None = None,
    min_depth: float = 1e-6,
) -> Any:
    """Compute perspective-correct unit surface normals `(H, W, 3)` from depth `Z(v, u)`.

    Locked `ass-studio.surface-depth.v1` convention (`"toward_camera_pos_z"`):
      - `+x` right, `+y` down
      - front-facing surfaces point toward the camera with `nz > 0` (`dot(n, (0,0,1)) > 0`)
      - apex of a sphere facing the camera has normal `(0, 0, +1)`
      - right flank (`X > 0`, `dZ/dX > 0`) has `nx > 0, nz > 0`
      - bottom flank (`Y > 0`, `dZ/dY > 0`) has `ny > 0, nz > 0`

    Uses the exact perspective tangent cross-product identity for
    `P(u, v) = ((u - cx) * Z / fx, (v - cy) * Z / fy, Z)`:
      `n ~ ((fx / Z) * dZ/du, (fy / Z) * dZ/dv, 1 + xn*(fx/Z)*dZ/du + yn*(fy/Z)*dZ/dv)`
    where `xn = (u - cx) / fx`, `yn = (v - cy) / fy`.
    """
    np = _numpy()
    z = np.asarray(depth, dtype=np.float64)
    if z.ndim != 2:
        raise ValueError(f"depth must be 2D (H, W), got shape {z.shape}")
    if fx <= 0 or fy <= 0:
        raise ValueError(f"Camera focal lengths must be positive: fx={fx}, fy={fy}")
    h, w = z.shape
    cx_f = float(w * 0.5) if cx is None else float(cx)
    cy_f = float(h * 0.5) if cy is None else float(cy)

    invalid = ~np.isfinite(z) | (z <= 0.0)
    z_clean = z.copy()
    if invalid.any():
        valid_vals = z[~invalid]
        fill = float(np.median(valid_vals)) if valid_vals.size > 0 else 1.0
        z_clean[invalid] = fill

    if smooth_sigma > 0.0:
        z_smooth = _gaussian_smooth_2d(z_clean, smooth_sigma)
    else:
        z_smooth = z_clean

    z_safe = np.maximum(z_smooth, float(min_depth))
    dz_dv, dz_du = np.gradient(z_safe)

    u = np.arange(w, dtype=np.float64)[None, :]
    v = np.arange(h, dtype=np.float64)[:, None]
    xn = (u - cx_f) / float(fx)
    yn = (v - cy_f) / float(fy)

    nx = (float(fx) / z_safe) * dz_du
    ny = (float(fy) / z_safe) * dz_dv
    nz = 1.0 + xn * nx + yn * ny

    normals = np.stack([nx, ny, nz], axis=-1)
    norms = np.linalg.norm(normals, axis=-1, keepdims=True)
    safe_norms = np.where(norms > 1e-12, norms, 1.0)
    unit = normals / safe_norms

    bad_mag = norms[..., 0] <= 1e-12
    if bad_mag.any():
        unit[bad_mag] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if invalid.any():
        unit[invalid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return unit


def _bilinear_sample_2d(arr: Any, xs: Any, ys: Any) -> Any:
    """Vectorized bilinear interpolation of `(H, W)` or `(H, W, C)` array at float coords."""
    np = _numpy()
    h, w = arr.shape[:2]
    xc = np.clip(xs, 0.0, float(w - 1))
    yc = np.clip(ys, 0.0, float(h - 1))
    x0 = np.floor(xc).astype(np.int64)
    y0 = np.floor(yc).astype(np.int64)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    wx = xc - x0
    wy = yc - y0
    if arr.ndim == 3:
        wx = wx[..., None]
        wy = wy[..., None]
    v00 = arr[y0, x0]
    v10 = arr[y0, x1]
    v01 = arr[y1, x0]
    v11 = arr[y1, x1]
    return (
        v00 * (1.0 - wx) * (1.0 - wy)
        + v10 * wx * (1.0 - wy)
        + v01 * (1.0 - wx) * wy
        + v11 * wx * wy
    )


def sample_depth_surface_grid(
    depth: Any,
    pts_3d: Any,
    normals: Any,
    roi: Sequence[float],
    grid_shape: Sequence[int],
    *,
    video_size: Sequence[int] | None = None,
    play_res: Sequence[int] | None = None,
    mask: Any | None = None,
    precision: int = 5,
) -> dict[str, Any]:
    """Sample a dense row-major `(Nv, Nu)` surface grid inside `roi = [x, y, w, h]`.

    Returns dict with JSON-ready nested lists:
      - `pts_2d`: `(Nv, Nu, 2)` in PlayRes coordinates
      - `pts_3d`: `(Nv, Nu, 3)` camera-space 3D points
      - `normals`: `(Nv, Nu, 3)` unit normals (`nz > 0` front-facing)
      - `depth_grid`: `(Nv, Nu)` depth values
      - `visibility`: `(Nv, Nu)` integer 0/1 flags (1 = finite depth>0, nz>0, inside mask)
    """
    np = _numpy()
    z = np.asarray(depth, dtype=np.float64)
    p3 = np.asarray(pts_3d, dtype=np.float64)
    nrm = np.asarray(normals, dtype=np.float64)
    h, w = z.shape
    vid_w = int(video_size[0]) if video_size else w
    vid_h = int(video_size[1]) if video_size else h
    play_w = int(play_res[0]) if play_res else vid_w
    play_h = int(play_res[1]) if play_res else vid_h
    sx = float(play_w) / float(max(1, vid_w))
    sy = float(play_h) / float(max(1, vid_h))

    rx, ry, rw, rh = [float(c) for c in roi]
    nv, nu = int(grid_shape[0]), int(grid_shape[1])
    if nv < 2 or nu < 2:
        raise ValueError(f"grid_shape must have Nv, Nu >= 2, got {grid_shape!r}")

    us = np.linspace(rx, rx + rw, nu, dtype=np.float64)
    vs = np.linspace(ry, ry + rh, nv, dtype=np.float64)
    uu, vv = np.meshgrid(us, vs)  # (Nv, Nu), row-major [v][u]

    depth_s = _bilinear_sample_2d(z, uu, vv)
    pts3_s = _bilinear_sample_2d(p3, uu, vv)
    nrm_s = _bilinear_sample_2d(nrm, uu, vv)
    n_len = np.linalg.norm(nrm_s, axis=-1, keepdims=True)
    nrm_unit = np.where(n_len > 1e-12, nrm_s / np.maximum(n_len, 1e-12), np.array([0.0, 0.0, 1.0]))

    in_bounds = (uu >= 0.0) & (uu <= float(w - 1)) & (vv >= 0.0) & (vv <= float(h - 1))
    valid_d = np.isfinite(depth_s) & (depth_s > 0.0)
    valid_n = np.isfinite(nrm_unit).all(axis=-1) & (nrm_unit[..., 2] > 0.0)
    vis = in_bounds & valid_d & valid_n

    if mask is not None:
        m_arr = np.asarray(mask, dtype=np.float64)
        if m_arr.shape != (h, w):
            raise ValueError(f"Mask shape {m_arr.shape} does not match depth shape {(h, w)}")
        m_s = _bilinear_sample_2d(m_arr, uu, vv)
        vis = vis & (m_s >= 127.5)

    pts2_play = np.stack([uu * sx, vv * sy], axis=-1)

    def _round_list(arr_in, ndigits: int):
        return np.round(arr_in, ndigits).tolist()

    return {
        "pts_2d": _round_list(pts2_play, 3),
        "pts_3d": _round_list(pts3_s, precision),
        "normals": _round_list(nrm_unit, precision),
        "depth_grid": _round_list(depth_s, precision),
        "visibility": vis.astype(np.int32).tolist(),
    }


# ---------------------------------------------------------------------------
# Parsing, timing, and I/O helpers
# ---------------------------------------------------------------------------

def _parse_roi(val: str) -> list[float]:
    parts = [float(x.strip()) for x in str(val).split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0 or not all(math.isfinite(p) for p in parts):
        raise ValueError(f"Invalid --roi {val!r}; expected x,y,w,h with positive finite w,h")
    return parts


def _parse_grid(val: str) -> tuple[int, int]:
    """Parse grid spec `NuxNv` (`cols x rows`, matching `mesh_track`) -> row-major `(Nv, Nu)`."""
    parts = [int(x.strip()) for x in str(val).lower().split("x")]
    if len(parts) != 2 or parts[0] < 2 or parts[1] < 2:
        raise ValueError(f"Invalid --grid {val!r}; expected NuxNv (cols x rows) with both >= 2 (e.g. 12x8)")
    nu, nv = parts[0], parts[1]
    return nv, nu


def _parse_res(val: str) -> tuple[int, int]:
    parts = [int(x.strip()) for x in str(val).lower().split("x")]
    if len(parts) != 2 or parts[0] <= 0 or parts[1] <= 0:
        raise ValueError(f"Invalid resolution {val!r}; expected WxH (e.g. 1920x1080)")
    return parts[0], parts[1]


def _midpoint_boundary_ms(prev_pts_ms: float | None, cur_pts_ms: float, *, is_first_clip_frame: bool = False) -> int:
    """Snap interior frame transitions to the nearest 10ms ASS centisecond midpoint."""
    if is_first_clip_frame or prev_pts_ms is None:
        return max(0, int(round(float(cur_pts_ms) / 10.0) * 10))
    return max(0, int(round(0.5 * (float(prev_pts_ms) + float(cur_pts_ms)) / 10.0) * 10))


def _load_records(path_or_dir: str | Path, fps: float = 24000.0 / 1001.0) -> list[dict[str, Any]]:
    p = Path(path_or_dir).resolve()
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        out: list[dict[str, Any]] = []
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
                "frame_index": int(rec.get("frame_index_0based", rec.get("frame_index", idx))),
                "pts_ms": float(pts_val),
                "file": str(fp),
            })
        if not out:
            raise ValueError(f"Frame manifest is empty: {p}")
        return out
    if not p.is_dir():
        raise ValueError(f"Directory does not exist: {p}")
    manifest = p / "frames.json"
    if manifest.is_file():
        return _load_records(manifest, fps=fps)
    files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
    if not files:
        raise ValueError(f"No image files found in {p}")
    return [
        {"frame_index": i, "pts_ms": float(i * 1000.0 / fps), "file": str(f.resolve())}
        for i, f in enumerate(files)
    ]


def _select_records(
    records: list[dict[str, Any]],
    *,
    frame_range: tuple[int, int] | None,
    cadence: int,
    timing_mode: str,
    fps: float,
) -> list[dict[str, Any]]:
    step_default = 1000.0 / max(1e-6, fps)
    pts_by_idx = {int(r["frame_index"]): float(r["pts_ms"]) for r in records}
    ordered = list(records)
    pos_by_idx = {int(r["frame_index"]): i for i, r in enumerate(ordered)}

    if frame_range is not None:
        r0, r1 = int(frame_range[0]), int(frame_range[1])
        if r1 < r0:
            raise ValueError(f"Invalid --range {r0} {r1}; END must be >= START")
        filtered = [r for r in ordered if r0 <= int(r["frame_index"]) <= r1]
    else:
        filtered = ordered

    if not filtered:
        raise ValueError("No frames remain after applying --range")

    step_c = max(1, int(cadence))
    kept = filtered[::step_c]
    out: list[dict[str, Any]] = []
    for k_i, rec in enumerate(kept):
        f_idx = int(rec["frame_index"])
        cur_pts = float(rec["pts_ms"])
        orig_pos = pos_by_idx[f_idx]
        if timing_mode == "midpoint":
            if orig_pos == 0 and f_idx == 0:
                t_ms = 0
            else:
                prev_pts = float(ordered[orig_pos - 1]["pts_ms"]) if orig_pos > 0 else cur_pts - step_default
                t_ms = _midpoint_boundary_ms(prev_pts, cur_pts)
        else:
            t_ms = max(0, int(round(cur_pts)))
        out.append({**rec, "time_ms": t_ms})

    for k_i, rec in enumerate(out):
        if k_i + 1 < len(out):
            rec["end_ms"] = int(out[k_i + 1]["time_ms"])
        else:
            last_idx = int(rec["frame_index"])
            last_pos = pos_by_idx[last_idx]
            next_orig_idx = last_pos + step_c
            if timing_mode == "midpoint":
                if next_orig_idx < len(ordered):
                    prev_p = float(ordered[next_orig_idx - 1]["pts_ms"])
                    cur_p = float(ordered[next_orig_idx]["pts_ms"])
                    rec["end_ms"] = _midpoint_boundary_ms(prev_p, cur_p)
                else:
                    last_pts = pts_by_idx[last_idx]
                    rec["end_ms"] = max(rec["time_ms"] + 10, int(round((last_pts + step_default * step_c) / 10.0) * 10))
            else:
                if next_orig_idx < len(ordered):
                    rec["end_ms"] = max(rec["time_ms"] + 1, int(round(float(ordered[next_orig_idx]["pts_ms"]))))
                else:
                    rec["end_ms"] = max(rec["time_ms"] + 1, int(round(rec["time_ms"] + step_default * step_c)))
        if rec["end_ms"] <= rec["time_ms"]:
            rec["end_ms"] = rec["time_ms"] + 10
    return out


def _read_depth_image(
    path: str | Path,
    *,
    depth_convention: str = "depth",
    z_near: float = 1.0,
    z_far: float = 5.0,
    depth_scale: float | None = None,
    depth_offset: float = 0.0,
) -> Any:
    """Load an 8-bit, 16-bit, or float depth PNG/TIFF as positive float64 depth `Z`."""
    np = _numpy()
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"Depth image missing: {p}")
    cv2 = _try_cv2()
    raw = None
    if cv2 is not None:
        raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if raw is None:
        Image = _pil_image()
        with Image.open(p) as im:
            raw = np.array(im)
    if raw.ndim == 3:
        raw = raw[..., 0]

    if depth_scale is not None:
        z = raw.astype(np.float64) * float(depth_scale) + float(depth_offset)
        if depth_convention == "disparity":
            z = 1.0 / np.maximum(z, 1e-6)
        return np.maximum(z, 1e-6)

    if np.issubdtype(raw.dtype, np.floating):
        vals = raw.astype(np.float64)
        if depth_convention == "disparity":
            finite = np.isfinite(vals)
            if finite.any():
                p1, p99 = np.percentile(vals[finite], [1.0, 99.0])
                norm = np.clip((vals - p1) / max(float(p99 - p1), 1e-6), 0.0, 1.0)
                inv_far = 1.0 / max(float(z_far), 1e-4)
                inv_near = 1.0 / max(float(z_near), 1e-4)
                return 1.0 / np.maximum(inv_far + norm * (inv_near - inv_far), 1e-6)
        return np.maximum(np.nan_to_num(vals, nan=float(z_far), posinf=float(z_far), neginf=float(z_near)), 1e-6)

    max_val = 65535.0 if raw.dtype == np.uint16 else (255.0 if raw.dtype == np.uint8 else float(np.iinfo(raw.dtype).max))
    norm = np.clip(raw.astype(np.float64) / max_val, 0.0, 1.0)
    zn = max(1e-4, float(z_near))
    zf = max(zn + 1e-4, float(z_far))
    if depth_convention == "disparity":
        inv_far = 1.0 / zf
        inv_near = 1.0 / zn
        return 1.0 / (inv_far + norm * (inv_near - inv_far))
    return zn + norm * (zf - zn)


def _read_mask_image(path: str | Path, target_shape: tuple[int, int]) -> Any:
    np = _numpy()
    Image = _pil_image()
    with Image.open(path) as im:
        g = im.convert("L")
        if g.size != (target_shape[1], target_shape[0]):
            g = g.resize((target_shape[1], target_shape[0]), resample=Image.NEAREST)
        return np.asarray(g, dtype=np.uint8)


def _save_normal_preview(normals: Any, out_path: Path) -> None:
    np = _numpy()
    Image = _pil_image()
    rgb = np.clip((normals * 0.5 + 0.5) * 255.0, 0.0, 255.0).astype(np.uint8)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb, mode="RGB").save(out_path)


def _resolve_intrinsics(
    width: int,
    height: int,
    *,
    fx: float | None,
    fy: float | None,
    cx: float | None,
    cy: float | None,
    fov_deg: float = 50.0,
) -> dict[str, float]:
    f_default = (0.5 * float(width)) / max(1e-6, math.tan(math.radians(float(fov_deg) * 0.5)))
    fx_v = f_default if fx is None else float(fx)
    fy_v = fx_v if fy is None else float(fy)
    cx_v = float(width) * 0.5 if cx is None else float(cx)
    cy_v = float(height) * 0.5 if cy is None else float(cy)
    if fx_v <= 0 or fy_v <= 0:
        raise ValueError(f"Invalid camera intrinsics: fx={fx_v}, fy={fy_v}")
    return {"fx": round(fx_v, 4), "fy": round(fy_v, 4), "cx": round(cx_v, 4), "cy": round(cy_v, 4)}


def _probe_dav2_backend() -> dict[str, bool]:
    return {
        "torch": importlib.util.find_spec("torch") is not None,
        "transformers": importlib.util.find_spec("transformers") is not None,
    }


def _infer_depth_anything_v2(
    records: list[dict[str, Any]],
    *,
    model_id: str,
    device: str,
    fp16: bool,
    cache_dir: str,
    depth_convention: str,
    z_near: float,
    z_far: float,
) -> list[Any]:
    """Run HuggingFace Depth Anything V2 pipeline over frames (lazy-imports torch/transformers)."""
    np = _numpy()
    Image = _pil_image()
    import torch  # type: ignore
    from transformers import pipeline  # type: ignore

    resolved_model = MODEL_ALIASES.get(model_id.lower(), model_id)
    if device == "auto":
        resolved_dev = "cuda" if torch.cuda.is_available() else "cpu"
    else:
        resolved_dev = device
    dev_arg = 0 if resolved_dev == "cuda" else -1
    dtype = torch.float16 if (fp16 and resolved_dev == "cuda") else torch.float32

    pipe = pipeline(
        task="depth-estimation",
        model=resolved_model,
        device=dev_arg,
        torch_dtype=dtype,
        model_kwargs={"cache_dir": cache_dir} if cache_dir else {},
    )
    eff_conv = depth_convention
    if eff_conv == "auto":
        eff_conv = "depth" if "metric" in resolved_model.lower() else "disparity"

    depths: list[Any] = []
    for rec in records:
        with Image.open(rec["file"]) as im:
            rgb = im.convert("RGB")
            orig_w, orig_h = rgb.size
            pred = pipe(rgb)
        pred_t = pred.get("predicted_depth")
        if pred_t is not None:
            raw = pred_t.detach().cpu().float().numpy().squeeze()
        else:
            raw = np.asarray(pred["depth"], dtype=np.float32)
        if raw.shape != (orig_h, orig_w):
            pil_d = Image.fromarray(raw.astype(np.float32), mode="F").resize((orig_w, orig_h), resample=Image.BILINEAR)
            raw = np.asarray(pil_d, dtype=np.float64)
        else:
            raw = raw.astype(np.float64)

        if eff_conv == "disparity":
            finite = np.isfinite(raw)
            if finite.any():
                p1, p99 = np.percentile(raw[finite], [1.0, 99.0])
                norm = np.clip((raw - p1) / max(float(p99 - p1), 1e-6), 0.0, 1.0)
                inv_far = 1.0 / max(float(z_far), 1e-4)
                inv_near = 1.0 / max(float(z_near), 1e-4)
                z = 1.0 / np.maximum(inv_far + norm * (inv_near - inv_far), 1e-6)
            else:
                z = np.full((orig_h, orig_w), float(z_far), dtype=np.float64)
        else:
            z = np.maximum(raw, 1e-6)
        depths.append(z)
    return depths


def run_surface_depth(
    *,
    backend: str = "depth_anything_v2",
    out_json: str | Path,
    frames_dir: str | Path | None = None,
    depth_dir: str | Path | None = None,
    mask_dir: str | Path | None = None,
    roi: str | None = None,
    grid: str = "12x8",
    play_res: str | None = None,
    model: str = DEFAULT_MODEL_ID,
    fx: float | None = None,
    fy: float | None = None,
    cx: float | None = None,
    cy: float | None = None,
    fov_deg: float = 50.0,
    smooth_sigma: float = 1.0,
    depth_convention: str = "auto",
    z_near: float = 1.0,
    z_far: float = 5.0,
    depth_scale: float | None = None,
    depth_offset: float = 0.0,
    frame_range: tuple[int, int] | None = None,
    cadence: int = 1,
    timing_mode: str = "midpoint",
    fps: float = 24000.0 / 1001.0,
    normal_preview_dir: str | Path | None = None,
    cache_dir: str = DEFAULT_CACHE_DIR,
    device: str = "auto",
    fp16: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Run surface-depth extraction and write `ass-studio.surface-depth.v1` JSON."""
    out_p = Path(out_json).resolve()
    if out_p.exists() and not force:
        raise ValueError(f"Output already exists: {out_p} (pass --force to overwrite)")
    out_p.parent.mkdir(parents=True, exist_ok=True)

    nv, nu = _parse_grid(grid)

    if backend == "depth_anything_v2":
        probe = _probe_dav2_backend()
        if not (probe["torch"] and probe["transformers"]):
            missing = [k for k, v in probe.items() if not v]
            return {
                "status": "UNKNOWN",
                "schema": SCHEMA_NAME,
                "normal_convention": NORMAL_CONVENTION,
                "backend": backend,
                "missing_deps": missing,
                "reason": (
                    f"Depth Anything V2 unavailable locally (missing: {', '.join(missing)}). "
                    "Offload via `python3 scripts/colab_bridge.py run depth-surface --gpu T4 ...` "
                    "or supply Blender/AE/Marigold PNGs via `--backend external_depth_png --depth-dir <dir>`."
                ),
            }
        if not frames_dir:
            raise ValueError("--frames-dir is required for --backend depth_anything_v2")
        all_recs = _load_records(frames_dir, fps=fps)
        sel_recs = _select_records(all_recs, frame_range=frame_range, cadence=cadence, timing_mode=timing_mode, fps=fps)
        depth_maps = _infer_depth_anything_v2(
            sel_recs,
            model_id=model,
            device=device,
            fp16=fp16,
            cache_dir=cache_dir,
            depth_convention=depth_convention,
            z_near=z_near,
            z_far=z_far,
        )
    elif backend == "external_depth_png":
        if not depth_dir:
            raise ValueError("--depth-dir is required for --backend external_depth_png")
        eff_conv = "depth" if depth_convention == "auto" else depth_convention
        all_recs = _load_records(depth_dir, fps=fps)
        sel_recs = _select_records(all_recs, frame_range=frame_range, cadence=cadence, timing_mode=timing_mode, fps=fps)
        depth_maps = [
            _read_depth_image(
                rec["file"],
                depth_convention=eff_conv,
                z_near=z_near,
                z_far=z_far,
                depth_scale=depth_scale,
                depth_offset=depth_offset,
            )
            for rec in sel_recs
        ]
    else:
        raise ValueError(f"Unsupported backend: {backend!r}")

    mask_by_idx: dict[int, str] = {}
    if mask_dir:
        m_recs = _load_records(mask_dir, fps=fps)
        for mr in m_recs:
            mask_by_idx[int(mr["frame_index"])] = mr["file"]
        if len(m_recs) == len(all_recs) and not any(int(r["frame_index"]) in mask_by_idx for r in sel_recs):
            for ar, mr in zip(all_recs, m_recs):
                mask_by_idx[int(ar["frame_index"])] = mr["file"]

    vid_h, vid_w = depth_maps[0].shape
    if play_res:
        play_w, play_h = _parse_res(play_res)
    else:
        play_w, play_h = vid_w, vid_h

    roi_list = _parse_roi(roi) if roi else [0.0, 0.0, float(vid_w - 1), float(vid_h - 1)]
    intr = _resolve_intrinsics(vid_w, vid_h, fx=fx, fy=fy, cx=cx, cy=cy, fov_deg=fov_deg)

    preview_dir = Path(normal_preview_dir).resolve() if normal_preview_dir else None
    if preview_dir:
        preview_dir.mkdir(parents=True, exist_ok=True)

    frames_out: list[dict[str, Any]] = []
    preview_files: list[str] = []
    for rec, z_map in zip(sel_recs, depth_maps):
        if z_map.shape != (vid_h, vid_w):
            raise ValueError(f"Inconsistent depth frame shape {z_map.shape}; expected {(vid_h, vid_w)}")
        p3 = depth_to_point_cloud(z_map, intr["fx"], intr["fy"], intr["cx"], intr["cy"])
        nrm = normal_map_from_depth(z_map, intr["fx"], intr["fy"], smooth_sigma=smooth_sigma, cx=intr["cx"], cy=intr["cy"])
        m_arr = None
        if int(rec["frame_index"]) in mask_by_idx:
            m_arr = _read_mask_image(mask_by_idx[int(rec["frame_index"])], (vid_h, vid_w))
        sampled = sample_depth_surface_grid(
            z_map,
            p3,
            nrm,
            roi_list,
            [nv, nu],
            video_size=[vid_w, vid_h],
            play_res=[play_w, play_h],
            mask=m_arr,
        )
        if preview_dir:
            prev_p = preview_dir / f"normals_{int(rec['frame_index']):06d}.png"
            _save_normal_preview(nrm, prev_p)
            preview_files.append(str(prev_p))

        frames_out.append({
            "frame_index": int(rec["frame_index"]),
            "time_ms": int(rec["time_ms"]),
            "end_ms": int(rec["end_ms"]),
            **sampled,
        })

    doc: dict[str, Any] = {
        "schema": SCHEMA_NAME,
        "normal_convention": NORMAL_CONVENTION,
        "backend": backend,
        "video_width": int(vid_w),
        "video_height": int(vid_h),
        "play_res_x": int(play_w),
        "play_res_y": int(play_h),
        "intrinsics": intr,
        "grid_shape": [int(nv), int(nu)],
        "roi": [round(float(v), 3) for v in roi_list],
        "frames": frames_out,
    }
    out_p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary: dict[str, Any] = {
        "status": "PASS",
        "schema": SCHEMA_NAME,
        "normal_convention": NORMAL_CONVENTION,
        "backend": backend,
        "frame_count": len(frames_out),
        "grid_shape": [int(nv), int(nu)],
        "video_size": [int(vid_w), int(vid_h)],
        "play_res": [int(play_w), int(play_h)],
        "intrinsics": intr,
        "roi": doc["roi"],
        "output": str(out_p),
    }
    if preview_files:
        summary["normal_previews"] = preview_files
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("depth_anything_v2", "external_depth_png"), default="depth_anything_v2")
    parser.add_argument("--model", default=DEFAULT_MODEL_ID, help="Depth Anything V2 HF model id or alias (small|base|large)")
    parser.add_argument("--frames-dir", help="RGB frames dir or frames.json manifest (for depth_anything_v2)")
    parser.add_argument("--depth-dir", help="8-bit/16-bit depth PNG dir or manifest (for external_depth_png)")
    parser.add_argument("--mask-dir", help="Optional binary mask PNG dir for visibility filtering")
    parser.add_argument("--roi", help="Target surface ROI as x,y,w,h (default: full frame)")
    parser.add_argument("--grid", default="12x8", help="Sample grid NuxNv (cols x rows, default: 12x8 -> grid_shape [8, 12])")
    parser.add_argument("--play-res", help="ASS PlayRes WxH for pts_2d scaling (default: video size)")
    parser.add_argument("--fx", type=float, default=None)
    parser.add_argument("--fy", type=float, default=None)
    parser.add_argument("--cx", type=float, default=None)
    parser.add_argument("--cy", type=float, default=None)
    parser.add_argument("--fov-deg", type=float, default=50.0, help="Horizontal FOV deg used when --fx omitted")
    parser.add_argument("--smooth-sigma", type=float, default=1.0, help="Gaussian sigma before depth gradient (0 disables)")
    parser.add_argument("--depth-convention", choices=("auto", "depth", "disparity"), default="auto")
    parser.add_argument("--z-near", type=float, default=1.0)
    parser.add_argument("--z-far", type=float, default=5.0)
    parser.add_argument("--depth-scale", type=float, default=None, help="Override PNG normalization: Z = raw * depth_scale + depth_offset")
    parser.add_argument("--depth-offset", type=float, default=0.0)
    parser.add_argument("--range", nargs=2, type=int, metavar=("START", "END"), help="Inclusive 0-based frame_index range")
    parser.add_argument("--cadence", type=int, default=1, help="Keep every N-th frame (default: 1)")
    parser.add_argument("--timing-mode", choices=("midpoint", "raw"), default="midpoint")
    parser.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    parser.add_argument("--normal-preview-dir", help="Optional directory to emit RGB normal-map preview PNGs")
    parser.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--fp16", action="store_true", default=True)
    parser.add_argument("--out-json", help="Output ass-studio.surface-depth.v1 JSON path")
    parser.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)

    if argv is None and os.environ.get("ASS_WORKER_ARGS"):
        argv = json.loads(os.environ["ASS_WORKER_ARGS"])
    args = parser.parse_args(argv)

    if args.schema:
        return agent_io.emit_schema(SURFACE_DEPTH_CLI_SCHEMA, compact=args.compact)

    if not args.out_json:
        return agent_io.emit_error(
            "missing_required_arguments",
            "--out-json is required",
            field_path="$.out_json",
            schema_cmd="python3 scripts/colab_workers/surface_depth_worker.py --schema",
        )

    try:
        res = run_surface_depth(
            backend=args.backend,
            out_json=args.out_json,
            frames_dir=args.frames_dir,
            depth_dir=args.depth_dir,
            mask_dir=args.mask_dir,
            roi=args.roi,
            grid=args.grid,
            play_res=args.play_res,
            model=args.model,
            fx=args.fx,
            fy=args.fy,
            cx=args.cx,
            cy=args.cy,
            fov_deg=args.fov_deg,
            smooth_sigma=args.smooth_sigma,
            depth_convention=args.depth_convention,
            z_near=args.z_near,
            z_far=args.z_far,
            depth_scale=args.depth_scale,
            depth_offset=args.depth_offset,
            frame_range=tuple(args.range) if args.range else None,
            cadence=args.cadence,
            timing_mode=args.timing_mode,
            fps=args.fps,
            normal_preview_dir=args.normal_preview_dir,
            cache_dir=args.cache_dir,
            device=args.device,
            fp16=args.fp16,
            force=args.force,
        )
        if res.get("status") == "UNKNOWN":
            agent_io.emit_json(res, compact=args.compact)
            return 0
        agent_io.emit_json(res, compact=args.compact, report_path=res.get("output"))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        return agent_io.emit_error(
            "surface_depth_worker_error",
            str(exc),
            schema_cmd="python3 scripts/colab_workers/surface_depth_worker.py --schema",
        )


if __name__ == "__main__":
    sys.exit(main())
