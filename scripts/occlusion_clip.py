#!/usr/bin/env python3
"""Optional CPU ONNX anime character occlusion clipper (`isnetis.onnx` / `zah.autoclip`).

Segments foreground anime characters inside a sign ROI across video frames using
`SkyTNT/anime-segmentation` (`isnetis.onnx`) via optional lazy-imported `onnxruntime`
on CPU, intersects with the sign bounding box, vectorizes the occluding silhouette via
`shape_ops.py` (`vtracer` or OpenCV), and emits frame-by-frame `\\iclip(...)` ASS lines.

Zero mandatory dependencies: fails with actionable install/model instructions only when
ONNX inference is invoked without `onnxruntime` or a local `isnetis.onnx` file.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from depctrl_craft import format_ass_time

try:
    import agent_io
except ImportError:
    class _AgentIOFallback:
        @staticmethod
        def is_compact(flag: bool = False) -> bool:
            import os
            return bool(flag) or os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")

        @staticmethod
        def add_compact_arg(parser) -> None:
            parser.add_argument("--compact", action="store_true", default=False, help="Emit compact 1-line JSON")

        @staticmethod
        def add_schema_arg(parser) -> None:
            parser.add_argument("--schema", action="store_true", default=False, help="Print JSON schema and exit 0")

        @staticmethod
        def emit_json(data, *, compact: bool = False, max_items: int = 12, report_path=None, stream=None) -> str:
            if compact:
                payload = dict(data) if isinstance(data, dict) else data
                if isinstance(payload, dict) and report_path is not None:
                    payload["full_report"] = str(Path(report_path).resolve())
                text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            else:
                text = json.dumps(data, ensure_ascii=False, indent=2)
            print(text, file=stream or sys.stdout)
            return text

        @classmethod
        def emit_schema(cls, schema_dict, *, compact: bool = False, stream=None) -> int:
            cls.emit_json(schema_dict, compact=compact, stream=stream)
            return 0

        @staticmethod
        def emit_error(code: str, message: str, *, field_path=None, hint=None, schema_cmd=None, exit_code: int = 2, stream=None) -> int:
            err = {"code": code, "message": message}
            if field_path is not None:
                err["field_path"] = field_path
            if hint is not None:
                err["hint"] = hint
            if schema_cmd is not None:
                err["schema_cmd"] = schema_cmd
            print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
            return exit_code

    agent_io = _AgentIOFallback


OCCLUSION_CLIP_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "scripts/occlusion_clip.py",
    "subcommands": {
        "check": {"optional_flags": ["--model", "--compact", "--schema"]},
        "clip": {
            "required_args": ["--frames-dir", "--model"],
            "optional_flags": [
                "--roi", "--threshold", "--epsilon", "--p-scale", "--min-area",
                "--dilate-px", "--input-size", "--play-res", "--base-text",
                "--style", "--layer", "--fps", "--actor", "--output-ass",
                "--output", "--compact", "--schema",
            ],
        },
    },
    "output_schema": "ass-studio.occlusion-clip.v1",
    "minimal_example": {
        "frames_dir": "frames/",
        "model": "models/isnetis.onnx",
        "roi": [200, 150, 640, 220],
        "play_res": "1920x1080",
        "threshold": 0.5,
        "p_scale": 1,
    },
}


def _parse_play_res(val: str | tuple[int, int] | None) -> tuple[int, int] | None:
    if val is None:
        return None
    if isinstance(val, (tuple, list)) and len(val) == 2:
        w, h = int(val[0]), int(val[1])
    else:
        s = str(val).strip().lower().replace(",", "x")
        parts = s.split("x")
        if len(parts) != 2:
            raise ValueError(f"Invalid --play-res {val!r}; expected WxH (e.g. 1920x1080)")
        w, h = int(parts[0].strip()), int(parts[1].strip())
    if w <= 0 or h <= 0:
        raise ValueError(f"--play-res dimensions must be positive, got {w}x{h}")
    return (w, h)


def probe_capabilities(model_path: str | Path | None = None) -> dict[str, Any]:
    """Check runtime readiness for isnetis.onnx occlusion clipping."""
    caps: dict[str, Any] = {
        "schema": "ass-studio.occlusion-clip-check.v1",
        "onnxruntime_available": False,
        "cv2_available": False,
        "vtracer_available": False,
        "model_path": str(model_path) if model_path else None,
        "model_exists": bool(model_path and Path(model_path).is_file()),
    }
    for mod_name, key in (
        ("onnxruntime", "onnxruntime_available"),
        ("cv2", "cv2_available"),
        ("vtracer", "vtracer_available"),
    ):
        try:
            __import__(mod_name)
            caps[key] = True
        except ImportError:
            caps[key] = False
    caps["ready"] = bool(caps["onnxruntime_available"] and caps["cv2_available"] and caps["model_exists"])
    return caps


def build_iclip_dialogue_lines(
    frame_records: Sequence[dict[str, Any]],
    *,
    base_text: str,
    style: str = "Default",
    layer: int = 0,
    fps: float = 24000.0 / 1001.0,
    p_scale: int = 1,
    actor: str = "autoclip",
) -> list[str]:
    """Emit FBF ASS Dialogue lines injecting `\\iclip([scale,]drawing)` on occluded frames.

    Pure Python (zero deps). Non-occluded frames (empty drawing) emit the clean base line
    without an `\\iclip` tag; adjacent identical frames can subsequently be compressed with
    `ass_optimize.py`.
    """
    frame_ms = 1000.0 / max(1e-6, float(fps))
    lines: list[str] = []
    n = len(frame_records)
    for i, rec in enumerate(frame_records):
        t0 = float(rec["pts_ms"])
        if i + 1 < n:
            t1 = max(t0 + 10.0, float(frame_records[i + 1]["pts_ms"]))
        else:
            t1 = t0 + frame_ms
        drawing = str(rec.get("drawing") or "").strip()
        if drawing:
            clip_tag = f"\\iclip({p_scale},{drawing})" if int(p_scale) > 1 else f"\\iclip({drawing})"
            if base_text.startswith("{"):
                body = "{" + clip_tag + base_text[1:]
            else:
                body = "{" + clip_tag + "}" + base_text
        else:
            body = base_text
        lines.append(
            f"Dialogue: {int(layer)},{format_ass_time(t0)},{format_ass_time(t1)},"
            f"{style},{actor},0,0,0,ass-studio:occlusion-clip,{body}"
        )
    return lines


def segment_frame_isnetis(
    bgr_image,
    session,
    input_size: int = 1024,
    threshold: float = 0.5,
):
    """Run `isnetis.onnx` CPU inference on a single BGR frame, returning uint8 alpha mask (0..255)."""
    import cv2
    import numpy as np

    h, w = bgr_image.shape[:2]
    rgb = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB)
    resized = cv2.resize(rgb, (int(input_size), int(input_size)), interpolation=cv2.INTER_AREA)
    # Standard IS-Net normalization: [0, 1] float32 NCHW
    arr = resized.astype(np.float32) / 255.0
    tensor = np.transpose(arr, (2, 0, 1))[None, :, :, :]
    inp_name = session.get_inputs()[0].name
    out = session.run(None, {inp_name: tensor})[0]
    prob = np.squeeze(out)
    if prob.ndim == 3:
        prob = prob[0]
    # Normalize to [0, 1] if logits
    pmin, pmax = float(prob.min()), float(prob.max())
    if pmax > 1.0 or pmin < 0.0:
        prob = 1.0 / (1.0 + np.exp(-np.clip(prob, -20.0, 20.0)))
    mask_full = cv2.resize(prob.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    binary = (mask_full >= float(threshold)).astype(np.uint8) * 255
    return binary


def segment_frames_isnetis(
    frames_dir: str | Path,
    model_path: str | Path,
    roi: tuple[int, int, int, int] | None = None,
    *,
    threshold: float = 0.5,
    input_size: int = 1024,
    fps: float = 24000.0 / 1001.0,
    dilate_px: int = 1,
) -> list[dict[str, Any]]:
    """Run `isnetis.onnx` across frames in `frames_dir`, returning per-frame uint8 masks (0/255)."""
    mpath = Path(model_path).resolve()
    if not mpath.is_file():
        raise FileNotFoundError(
            f"isnetis.onnx model not found: {mpath}. Download SkyTNT/anime-segmentation isnetis.onnx locally."
        )
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "onnxruntime is required for occlusion_clip.py. Install with: pip install onnxruntime"
        ) from exc
    import cv2
    import numpy as np
    from motion_track import discover_frames

    records = discover_frames(frames_dir, fallback_fps=fps)
    sess = ort.InferenceSession(str(mpath), providers=["CPUExecutionProvider"])
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1)) if dilate_px > 0 else None

    out: list[dict[str, Any]] = []
    for rec in records:
        bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"Could not decode frame: {rec['file']}")
        mh, mw = bgr.shape[:2]
        mask = segment_frame_isnetis(bgr, sess, input_size=input_size, threshold=threshold)
        if kernel is not None:
            mask = cv2.dilate(mask, kernel, iterations=1)
        if roi is not None:
            rx, ry, rw, rh = [int(v) for v in roi]
            x0 = max(0, min(mw, rx))
            y0 = max(0, min(mh, ry))
            x1 = max(x0, min(mw, rx + max(0, rw)))
            y1 = max(y0, min(mh, ry + max(0, rh)))
            roi_mask = np.zeros_like(mask)
            if x1 > x0 and y1 > y0:
                roi_mask[y0:y1, x0:x1] = 255
            mask = cv2.bitwise_and(mask, roi_mask)
        out.append({
            "frame_index_0based": int(rec["frame_index_0based"]),
            "pts_ms": float(rec["pts_ms"]),
            "file": str(rec["file"]),
            "width": int(mw),
            "height": int(mh),
            "mask": mask,
        })
    return out


def run_occlusion_clip(
    frames_dir: str | Path,
    model_path: str | Path,
    roi: tuple[int, int, int, int] | None = None,
    *,
    threshold: float = 0.5,
    epsilon: float = 1.5,
    p_scale: int = 1,
    min_area: float = 16.0,
    input_size: int = 1024,
    base_text: str = "",
    style: str = "Default",
    layer: int = 0,
    fps: float = 24000.0 / 1001.0,
    dilate_px: int = 1,
    play_res: tuple[int, int] | str | None = None,
    actor: str = "autoclip",
) -> dict[str, Any]:
    """Run `isnetis.onnx` across frames in `frames_dir`, intersect with `roi`, and vectorize `\\iclip`."""
    import cv2
    from shape_ops import mask_to_ass

    mpath = Path(model_path).resolve()
    target_res = _parse_play_res(play_res)
    segmented = segment_frames_isnetis(
        frames_dir,
        mpath,
        roi=roi,
        threshold=threshold,
        input_size=input_size,
        fps=fps,
        dilate_px=dilate_px,
    )

    frame_out: list[dict[str, Any]] = []
    occluded_count = 0
    for item in segmented:
        mask = item["mask"]
        mw, mh = item["width"], item["height"]
        if target_res is not None and (target_res[0] != mw or target_res[1] != mh):
            interp = cv2.INTER_LINEAR if (target_res[0] >= mw and target_res[1] >= mh) else cv2.INTER_AREA
            mask = cv2.resize(mask, (target_res[0], target_res[1]), interpolation=interp)
            mask = (mask >= 127).astype(mask.dtype) * 255

        vec = mask_to_ass(mask, epsilon=epsilon, scale=p_scale, threshold=127, min_area=min_area, precision=0)
        drawing = vec.get("drawing", "")
        if drawing:
            occluded_count += 1
        frame_out.append({
            "frame_index_0based": item["frame_index_0based"],
            "pts_ms": item["pts_ms"],
            "occluded": bool(drawing),
            "contour_count": vec.get("contour_count", 0),
            "drawing": drawing,
        })

    ass_lines = (
        build_iclip_dialogue_lines(
            frame_out,
            base_text=base_text,
            style=style,
            layer=layer,
            fps=fps,
            p_scale=p_scale,
            actor=actor,
        )
        if base_text
        else []
    )
    return {
        "schema": "ass-studio.occlusion-clip.v1",
        "model": str(mpath),
        "frames_dir": str(Path(frames_dir).resolve()),
        "roi": list(roi) if roi is not None else None,
        "play_res": list(target_res) if target_res is not None else None,
        "frame_count": len(frame_out),
        "occluded_frame_count": occluded_count,
        "frames": frame_out,
        "lines": ass_lines,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)
    sub = parser.add_subparsers(dest="command", required=False)

    p_chk = sub.add_parser("check", help="Check onnxruntime, cv2, vtracer, and isnetis.onnx availability")
    p_chk.add_argument("--model", help="Optional path to local isnetis.onnx")
    agent_io.add_compact_arg(p_chk)
    agent_io.add_schema_arg(p_chk)

    p_run = sub.add_parser("clip", help="Generate FBF \\iclip masks from isnetis.onnx over extracted frames")
    p_run.add_argument("--frames-dir", help="Directory of frames (or frames.json)")
    p_run.add_argument("--model", help="Path to local isnetis.onnx model")
    p_run.add_argument("--roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"), help="Sign ROI bounding box")
    p_run.add_argument("--threshold", type=float, default=0.5)
    p_run.add_argument("--epsilon", type=float, default=1.5)
    p_run.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3])
    p_run.add_argument("--min-area", type=float, default=16.0)
    p_run.add_argument("--dilate-px", type=int, default=1)
    p_run.add_argument("--input-size", type=int, default=1024)
    p_run.add_argument("--play-res", help="Target ASS PlayRes as WxH (e.g. 1920x1080) to scale masks")
    p_run.add_argument("--base-text", default="", help="Optional ASS event text to emit Dialogue lines")
    p_run.add_argument("--style", default="Default")
    p_run.add_argument("--layer", type=int, default=0)
    p_run.add_argument("--actor", default="autoclip")
    p_run.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_run.add_argument("--output-ass", help="Optional output .ass lines file")
    p_run.add_argument("--output", help="Optional output JSON report")
    agent_io.add_compact_arg(p_run)
    agent_io.add_schema_arg(p_run)

    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(OCCLUSION_CLIP_SCHEMA, compact=args.compact)
    if not args.command:
        return agent_io.emit_error(
            "missing_command",
            "Expected subcommand: check or clip",
            schema_cmd="python3 scripts/occlusion_clip.py --schema",
        )
    try:
        if args.command == "check":
            res = probe_capabilities(args.model)
            agent_io.emit_json(res, compact=args.compact)
            return 0
        missing = [f for f, v in (("--frames-dir", args.frames_dir), ("--model", args.model)) if not v]
        if missing:
            return agent_io.emit_error(
                "missing_required_arguments",
                f"Missing required arguments for clip: {', '.join(missing)}",
                schema_cmd="python3 scripts/occlusion_clip.py clip --schema",
            )
        res = run_occlusion_clip(
            args.frames_dir,
            args.model,
            roi=tuple(args.roi) if args.roi else None,
            threshold=args.threshold,
            epsilon=args.epsilon,
            p_scale=args.p_scale,
            min_area=args.min_area,
            input_size=args.input_size,
            base_text=args.base_text,
            style=args.style,
            layer=args.layer,
            fps=args.fps,
            dilate_px=args.dilate_px,
            play_res=args.play_res,
            actor=args.actor,
        )
        if args.output_ass and res["lines"]:
            Path(args.output_ass).write_text("\n".join(res["lines"]) + "\n", encoding="utf-8")
        if args.output:
            Path(args.output).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        summary = {
            "schema": res["schema"],
            "frame_count": res["frame_count"],
            "occluded_frame_count": res["occluded_frame_count"],
            "play_res": res["play_res"],
        }
        agent_io.emit_json(summary, compact=args.compact, report_path=args.output)
        return 0
    except (ValueError, ImportError, FileNotFoundError, OSError) as exc:
        return agent_io.emit_error("occlusion_clip_error", str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
