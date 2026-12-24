#!/usr/bin/env python3
"""Video-driven ASS \\blur curve matcher for ASS Studio.

Measures background sharpness across video frames around a static or tracked
sign sampling point (9-patch luminance contrast, gradient, and curvature) and
synthesizes a compact continuous (`\\t(\\blur)`) or discrete ASS blur curve.

Algorithm adapted from Kiterowx/Hephaestus (`crates/hephaestus-blur`, MIT License).
Zero heavy imports at module load time so `--help` and `--schema` run offline/0-dep.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import _common
    agent_io = _common.load_agent_io()
except ImportError:
    try:
        import agent_io  # type: ignore
    except ImportError:
        class _MinimalAgentIO:
            @staticmethod
            def add_compact_arg(p):
                p.add_argument("--compact", action="store_true", default=False)

            @staticmethod
            def add_schema_arg(p):
                p.add_argument("--schema", action="store_true", default=False)

            @staticmethod
            def is_compact(flag=False):
                return bool(flag)

            @classmethod
            def emit_json(cls, data, *, compact=False, **_kw):
                print(json.dumps(data, ensure_ascii=False, indent=None if compact else 2, separators=(",", ":") if compact else None))

            @classmethod
            def emit_schema(cls, schema, *, compact=False, **_kw):
                cls.emit_json(schema, compact=compact)
                return 0

            @staticmethod
            def emit_error(code, message, *, exit_code=2, **_kw):
                print(json.dumps({"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)
                return int(exit_code)

        agent_io = _MinimalAgentIO

OFFSETS: tuple[tuple[int, int], ...] = (
    (0, 0),
    (1, 0),
    (-1, 0),
    (0, 1),
    (0, -1),
    (1, 1),
    (-1, 1),
    (1, -1),
    (-1, -1),
)

BLUR_MATCH_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "blur_match.py",
    "output_schema": "ass-studio.blur-match.v1",
    "description": "Measure background sharpness around a static or tracked point across frames and emit ASS \\blur / \\t(\\blur) tags.",
    "input_modes": [
        "--frames-dir <dir> --point x,y",
        "--images <img1> <img2> ... --point x,y",
        "--video <vid> --start-ms <ms> --end-ms <ms> --point x,y",
    ],
    "optional_flags": [
        "--track-json <path>",
        "--radius <int:16>",
        "--reference-index <int:0>",
        "--max-blur <float:4.0>",
        "--gamma <float:1.0>",
        "--step <float:0.1>",
        "--smooth <int:3>",
        "--min-run <int:2>",
        "--transition-ms <int:40>",
        "--error-tol <float:0.04>",
        "--mode <continuous|discrete>",
        "--fps <float:23.976>",
        "--times-ms <t0,t1,...>",
        "--output <report.json>",
        "--compact",
    ],
    "minimal_example": {
        "frames_dir": "work/frames",
        "point": "640,360",
        "radius": 16,
        "max_blur": 4.0,
        "mode": "continuous",
    },
}


def format_blur_value(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _load_rgb_luma(image_path: Path):
    """Load an image as float64 luminance array (H, W) in [0, 255]."""
    import numpy as np
    from PIL import Image

    with Image.open(image_path) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.float64)
    return 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]


def measure_patch(luma, center_xy: tuple[float, float], radius: int, offset_index: int) -> tuple[float, float, float]:
    """Compute (contrast, gradient, curvature) on one offset patch of a luminance image."""
    import numpy as np

    h, w = luma.shape
    ox, oy = OFFSETS[offset_index]
    spread = max(float(radius) * 1.15, 2.0)
    cx = math.floor(center_xy[0] + spread * float(ox) + 0.5)
    cy = math.floor(center_xy[1] + spread * float(oy) + 0.5)

    stride = max(1, (int(radius) + 127) // 128)
    rel = np.arange(1 - int(radius), int(radius), stride, dtype=np.int64)
    if rel.size == 0:
        return 0.0, 0.0, 0.0

    xs = np.clip(cx + rel, 0, w - 1)
    ys = np.clip(cy + rel, 0, h - 1)
    xs_l = np.clip(cx + rel - 1, 0, w - 1)
    xs_r = np.clip(cx + rel + 1, 0, w - 1)
    ys_u = np.clip(cy + rel - 1, 0, h - 1)
    ys_d = np.clip(cy + rel + 1, 0, h - 1)

    c = luma[np.ix_(ys, xs)]
    left = luma[np.ix_(ys, xs_l)]
    right = luma[np.ix_(ys, xs_r)]
    up = luma[np.ix_(ys_u, xs)]
    down = luma[np.ix_(ys_d, xs)]

    count = float(c.size)
    s = float(c.sum())
    contrast = max(0.0, float((c * c).sum()) - (s * s) / count)
    gradient = float(((left - right) ** 2 + (up - down) ** 2).sum())
    curvature = float(((left + right - 2.0 * c) ** 2 + (up + down - 2.0 * c) ** 2).sum())
    return contrast, gradient, curvature


def measure_frames(
    luma_frames: list[Any],
    points: list[tuple[float, float]],
    *,
    radius: int = 16,
    reference_index: int = 0,
) -> dict[str, Any]:
    """Measure per-frame sharpness scores and optical baseline minimum blur."""
    count = len(luma_frames)
    if count == 0:
        raise ValueError("No frames provided.")
    if len(points) != count:
        raise ValueError(f"Point count ({len(points)}) does not match frame count ({count}).")
    if radius < 2:
        raise ValueError("radius must be >= 2.")
    if not (0 <= reference_index < count):
        raise ValueError(f"reference_index ({reference_index}) out of range [0, {count - 1}].")

    ref_img = luma_frames[reference_index]
    ref_h, ref_w = ref_img.shape
    if radius > max(ref_h, ref_w, 2):
        raise ValueError("radius exceeds frame dimensions.")

    ranking: list[tuple[int, float]] = []
    for idx in range(len(OFFSETS)):
        contrast, _, _ = measure_patch(ref_img, points[reference_index], radius, idx)
        ranking.append((idx, contrast))
    ranking.sort(key=lambda item: item[1], reverse=True)
    threshold = ranking[0][1] * 0.15
    selected_patches = [idx for idx, c in ranking[:5] if c >= threshold]
    if not selected_patches:
        selected_patches = [ranking[0][0]]

    scores: list[float] = []
    widths: list[float] = []
    for i, img in enumerate(luma_frames):
        if img.shape != (ref_h, ref_w):
            raise ValueError(f"Frame {i} dimensions {img.shape} differ from reference {(ref_h, ref_w)}.")
        tot_contrast = 0.0
        tot_gradient = 0.0
        tot_curvature = 0.0
        for p_idx in selected_patches:
            c, g, k = measure_patch(img, points[i], radius, p_idx)
            tot_contrast += c
            tot_gradient += g
            tot_curvature += k
        scores.append(tot_gradient / tot_contrast if tot_contrast > 1.0 else 0.0)
        if tot_curvature > 1.0:
            widths.append(math.sqrt(max(0.0, tot_gradient / (8.0 * tot_curvature) - 0.25)))

    widths.sort()
    minimum = widths[len(widths) // 20] if widths else 0.0
    return {
        "scores": scores,
        "minimum": minimum,
        "selected_patches": selected_patches,
    }


def _simplify_continuous(values: list[float], times: list[int], error_tol: float = 0.04) -> tuple[str, int]:
    n = len(values)
    output = [f"\\blur{format_blur_value(values[0])}"]
    if n == 1:
        return "".join(output), 1

    keep = [False] * n
    keep[0] = True
    keep[n - 1] = True
    intervals: list[tuple[int, int]] = [(0, n - 1)]

    while intervals:
        left, right = intervals.pop()
        elapsed = times[right] - times[left]
        max_err = error_tol
        split_idx: int | None = None
        for idx in range(left + 1, right):
            frac = 0.0 if elapsed == 0 else float(times[idx] - times[left]) / float(elapsed)
            expected = values[left] + (values[right] - values[left]) * frac
            diff = abs(values[idx] - expected)
            if diff > max_err:
                max_err = diff
                split_idx = idx
        if split_idx is not None:
            keep[split_idx] = True
            intervals.append((left, split_idx))
            intervals.append((split_idx, right))

    prev = 0
    keyframes = 1
    for idx in range(1, n):
        if not keep[idx]:
            continue
        if abs(values[idx] - values[prev]) >= 0.0001:
            start = times[prev]
            end = max(times[idx], start + 1)
            output.append(f"\\t({start},{end},\\blur{format_blur_value(values[idx])})")
            keyframes += 1
        prev = idx
    return "".join(output), keyframes


def _emit_discrete(values: list[float], times: list[int], min_run: int, transition_ms: int) -> tuple[str, int]:
    vals = list(values)
    n = len(vals)
    first = 0
    while first < n:
        v = vals[first]
        end = first + 1
        while end < n and vals[end] == v:
            end += 1
        if (end - first) < min_run and first > 0 and end < n and vals[first - 1] == vals[end]:
            fill_val = vals[end]
            for k in range(first, end):
                vals[k] = fill_val
        first = end

    output = [f"\\blur{format_blur_value(vals[0])}"]
    keyframes = 1
    half_tr = transition_ms // 2
    tr_dur = max(1, transition_ms)
    for idx in range(1, n):
        if vals[idx] != vals[idx - 1]:
            start = max(0, times[idx] - half_tr)
            end = start + tr_dur
            output.append(f"\\t({start},{end},\\blur{format_blur_value(vals[idx])})")
            keyframes += 1
    return "".join(output), keyframes


def build_blur_curve(
    scores: list[float],
    times_ms: list[int],
    *,
    minimum: float = 0.0,
    max_blur: float = 4.0,
    gamma: float = 1.0,
    step: float = 0.1,
    smooth: int = 3,
    min_run: int = 2,
    transition_ms: int = 40,
    mode: str = "continuous",
    error_tol: float = 0.04,
) -> dict[str, Any]:
    """Convert raw sharpness scores to smoothed ASS \\blur curve and override tags."""
    n = len(scores)
    if n == 0 or len(times_ms) != n:
        raise ValueError("scores and times_ms must be non-empty and equal length.")
    if smooth < 1 or min_run < 1:
        raise ValueError("smooth and min_run must be >= 1.")
    if max_blur < 0.0 or gamma <= 0.0 or step < 0.0 or transition_ms < 0:
        raise ValueError("Invalid blur curve parameters.")
    if any(times_ms[i] > times_ms[i + 1] for i in range(n - 1)):
        raise ValueError("times_ms must be non-decreasing.")

    left = (smooth - 1) // 2
    right = smooth - 1 - left
    prefix = [0.0]
    for v in scores:
        prefix.append(prefix[-1] + float(v))

    smoothed = [
        (prefix[min(n, i + 1 + right)] - prefix[max(0, i - left)]) / float(min(n, i + 1 + right) - max(0, i - left))
        for i in range(n)
    ]

    ordered = sorted(smoothed)
    pt = float(n - 1) * 0.95
    lo_idx = int(math.floor(pt))
    hi_idx = int(math.ceil(pt))
    frac = pt - lo_idx
    reference = ordered[lo_idx] * (1.0 - frac) + ordered[hi_idx] * frac
    if reference <= 0.0:
        reference = ordered[-1]
    if reference <= 0.0:
        raise ValueError("All sampled frames have zero sharpness/contrast variance.")

    min_clamped = min(max(0.0, minimum), max_blur)
    blur_values: list[float] = []
    for v in smoothed:
        ratio = min(1.0, max(0.0, v / reference))
        depth = max_blur - (max_blur - min_clamped) * (ratio ** gamma)
        if step > 0.0:
            depth = min(max_blur, max(0.0, math.floor(depth / step + 0.5) * step))
        blur_values.append(round(depth, 4))

    duration_ms = max(1, times_ms[-1] - times_ms[0]) if n > 1 else 1
    rel_times = [max(0, min(duration_ms, t - times_ms[0])) for t in times_ms]

    if mode == "continuous":
        transform, keyframes = _simplify_continuous(blur_values, rel_times, error_tol=error_tol)
    elif mode == "discrete":
        eff_min_run = 1 if step == 0.0 else min_run
        transform, keyframes = _emit_discrete(blur_values, rel_times, eff_min_run, transition_ms)
    else:
        raise ValueError(f"Unsupported mode: {mode!r} (expected 'continuous' or 'discrete').")

    return {
        "mode": mode,
        "transform": transform,
        "initial_blur": blur_values[0],
        "min_blur": min(blur_values),
        "max_blur": max(blur_values),
        "minimum_optical_blur": round(min_clamped, 4),
        "reference_score": round(reference, 6),
        "frame_count": n,
        "keyframe_count": keyframes,
        "compression_ratio": round(1.0 - (keyframes / float(n)), 4) if n > 0 else 0.0,
        "blur_values": blur_values,
        "times_ms": rel_times,
    }


def _parse_point(spec: str) -> tuple[float, float]:
    parts = [p.strip() for p in spec.replace(";", ",").split(",") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Invalid --point {spec!r}; expected 'x,y'.")
    return float(parts[0]), float(parts[1])


def _load_track_points(track_json: Path, count: int) -> list[tuple[float, float]]:
    data = json.loads(track_json.read_text(encoding="utf-8"))
    pts: list[tuple[float, float]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                pts.append((float(item[0]), float(item[1])))
            elif isinstance(item, dict) and "x" in item and "y" in item:
                pts.append((float(item["x"]), float(item["y"])))
    elif isinstance(data, dict):
        if isinstance(data.get("points"), list):
            for item in data["points"]:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    pts.append((float(item[0]), float(item[1])))
        elif isinstance(data.get("frames"), list):
            for fr in data["frames"]:
                if isinstance(fr, dict):
                    if "cx" in fr and "cy" in fr:
                        pts.append((float(fr["cx"]), float(fr["cy"])))
                    elif "x" in fr and "y" in fr:
                        pts.append((float(fr["x"]), float(fr["y"])))
                    elif isinstance(fr.get("center"), (list, tuple)) and len(fr["center"]) >= 2:
                        pts.append((float(fr["center"][0]), float(fr["center"][1])))
    if len(pts) != count:
        raise ValueError(f"track-json yielded {len(pts)} points, expected {count}.")
    return pts


def _extract_video_frames(video: Path, start_ms: int, end_ms: int, out_dir: Path) -> tuple[list[Path], float]:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg not found on PATH.")
    if end_ms <= start_ms:
        raise ValueError("--end-ms must be greater than --start-ms.")
    fps = 23.976
    if shutil.which("ffprobe"):
        try:
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=avg_frame_rate", "-of", "default=nk=1:nw=1", str(video),
                ],
                capture_output=True, text=True, check=True, timeout=15,
            )
            rate = probe.stdout.strip()
            if "/" in rate:
                num, den = rate.split("/", 1)
                if float(den) > 0:
                    fps = float(num) / float(den)
            elif rate:
                fps = float(rate)
        except Exception:
            pass
    ss = f"{start_ms / 1000.0:.6f}"
    dur = f"{(end_ms - start_ms) / 1000.0:.6f}"
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-ss", ss, "-t", dur, "-i", str(video),
        "-fps_mode", "passthrough", str(out_dir / "frame_%06d.png"),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg frame extraction failed: {(proc.stderr or '').strip()}")
    files = sorted(out_dir.glob("frame_*.png"))
    if not files:
        raise RuntimeError("ffmpeg extracted 0 frames for the requested interval.")
    return files, fps


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="blur_match.py",
        description="Measure background video sharpness around a sign point and emit ASS \\blur / \\t(\\blur) tags.",
    )
    p.add_argument("--frames-dir", help="Directory containing sequential frame images (PNG/JPG/WEBP)")
    p.add_argument("--images", nargs="+", help="Explicit ordered list of frame image paths")
    p.add_argument("--video", help="Source video path (requires --start-ms and --end-ms)")
    p.add_argument("--start-ms", type=int, help="Video clip start timestamp in milliseconds")
    p.add_argument("--end-ms", type=int, help="Video clip end timestamp in milliseconds")
    p.add_argument("--point", help="Static sampling point as 'x,y' in pixel coordinates")
    p.add_argument("--track-json", help="Per-frame sampling points JSON (list of [x,y] or motion_track JSON)")
    p.add_argument("--radius", type=int, default=16, help="Sampling patch radius in pixels (default: 16)")
    p.add_argument("--reference-index", type=int, default=0, help="Frame index for patch selection (default: 0)")
    p.add_argument("--max-blur", type=float, default=4.0, help="Maximum ASS \\blur value (default: 4.0)")
    p.add_argument("--gamma", type=float, default=1.0, help="Gamma exponent for sharpness-to-blur mapping (default: 1.0)")
    p.add_argument("--step", type=float, default=0.1, help="Quantization step for \\blur values (0 = continuous float, default: 0.1)")
    p.add_argument("--smooth", type=int, default=3, help="Centered moving-average window in frames (default: 3)")
    p.add_argument("--min-run", type=int, default=2, help="Minimum run length for discrete mode spike removal (default: 2)")
    p.add_argument("--transition-ms", type=int, default=40, help="Transition duration in ms for discrete mode (default: 40)")
    p.add_argument("--error-tol", type=float, default=0.04, help="Max piecewise-linear error in continuous mode (default: 0.04)")
    p.add_argument("--mode", choices=("continuous", "discrete"), default="continuous", help="Curve emission mode")
    p.add_argument("--fps", type=float, default=23.976, help="Frame rate used when --times-ms is omitted")
    p.add_argument("--times-ms", help="Comma-separated per-frame timestamps in milliseconds")
    p.add_argument("--output", help="Optional path to write full JSON report")
    agent_io.add_compact_arg(p)
    agent_io.add_schema_arg(p)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    compact = agent_io.is_compact(getattr(args, "compact", False))
    if getattr(args, "schema", False):
        return agent_io.emit_schema(BLUR_MATCH_SCHEMA, compact=compact)

    if importlib.util.find_spec("numpy") is None or importlib.util.find_spec("PIL") is None:
        return agent_io.emit_error(
            "missing_dependency",
            "blur_match.py requires numpy and Pillow (PIL). Status: UNKNOWN.",
            hint="Install numpy and Pillow in the active Python environment.",
        )

    if not args.point and not args.track_json:
        return agent_io.emit_error("missing_arg", "Provide either --point x,y or --track-json <path>.")

    tmp_ctx = None
    try:
        fps = float(args.fps)
        if args.images:
            frame_paths = [Path(p) for p in args.images]
        elif args.frames_dir:
            fdir = Path(args.frames_dir)
            if not fdir.is_dir():
                return agent_io.emit_error("not_found", f"frames-dir not found: {fdir}")
            frame_paths = sorted(
                p for p in fdir.iterdir()
                if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
            )
        elif args.video:
            if args.start_ms is None or args.end_ms is None:
                return agent_io.emit_error("missing_arg", "--video requires both --start-ms and --end-ms.")
            tmp_ctx = tempfile.TemporaryDirectory(prefix="ass_blur_match_")
            frame_paths, probed_fps = _extract_video_frames(Path(args.video), args.start_ms, args.end_ms, Path(tmp_ctx.name))
            if "--fps" not in (argv or sys.argv[1:]):
                fps = probed_fps
        else:
            return agent_io.emit_error("missing_arg", "Provide --frames-dir, --images, or --video with --start-ms/--end-ms.")

        if not frame_paths:
            return agent_io.emit_error("empty_input", "No image frames found.")

        n = len(frame_paths)
        if args.track_json:
            points = _load_track_points(Path(args.track_json), n)
        else:
            pt = _parse_point(args.point)
            points = [pt] * n

        if args.times_ms:
            times_ms = [int(round(float(x.strip()))) for x in args.times_ms.split(",") if x.strip()]
            if len(times_ms) != n:
                return agent_io.emit_error("invalid_arg", f"--times-ms has {len(times_ms)} entries, expected {n}.")
        else:
            step_ms = 1000.0 / max(fps, 1e-3)
            times_ms = [int(round(i * step_ms)) for i in range(n)]

        luma_frames = [_load_rgb_luma(p) for p in frame_paths]
        measured = measure_frames(
            luma_frames,
            points,
            radius=args.radius,
            reference_index=args.reference_index,
        )
        curve = build_blur_curve(
            measured["scores"],
            times_ms,
            minimum=measured["minimum"],
            max_blur=args.max_blur,
            gamma=args.gamma,
            step=args.step,
            smooth=args.smooth,
            min_run=args.min_run,
            transition_ms=args.transition_ms,
            mode=args.mode,
            error_tol=args.error_tol,
        )
        result: dict[str, Any] = {
            "ok": True,
            "schema": "ass-studio.blur-match.v1",
            "mode": curve["mode"],
            "transform": curve["transform"],
            "initial_blur": curve["initial_blur"],
            "min_blur": curve["min_blur"],
            "max_blur": curve["max_blur"],
            "minimum_optical_blur": curve["minimum_optical_blur"],
            "reference_score": curve["reference_score"],
            "selected_patches": measured["selected_patches"],
            "frame_count": curve["frame_count"],
            "keyframe_count": curve["keyframe_count"],
            "compression_ratio": curve["compression_ratio"],
        }
        full_result = dict(result)
        full_result["scores"] = [round(s, 6) for s in measured["scores"]]
        full_result["blur_values"] = curve["blur_values"]
        full_result["times_ms"] = curve["times_ms"]

        if args.output:
            out_p = Path(args.output)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(full_result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            result["report_path"] = str(out_p)

        agent_io.emit_json(result if compact else full_result, compact=compact)
        return 0
    except Exception as exc:
        return agent_io.emit_error("blur_match_failed", str(exc))
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
