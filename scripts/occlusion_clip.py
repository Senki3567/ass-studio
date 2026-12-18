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
) -> dict[str, Any]:
    """Run `isnetis.onnx` across frames in `frames_dir`, intersect with `roi`, and vectorize `\\iclip`."""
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
    from shape_ops import mask_to_ass

    records = discover_frames(frames_dir, fallback_fps=fps)
    sess = ort.InferenceSession(str(mpath), providers=["CPUExecutionProvider"])
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1)) if dilate_px > 0 else None

    frame_out: list[dict[str, Any]] = []
    occluded_count = 0
    for rec in records:
        bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"Could not decode frame: {rec['file']}")
        mask = segment_frame_isnetis(bgr, sess, input_size=input_size, threshold=threshold)
        if kernel is not None:
            mask = cv2.dilate(mask, kernel, iterations=1)
        if roi is not None:
            mh, mw = mask.shape[:2]
            rx, ry, rw, rh = [int(v) for v in roi]
            x0 = max(0, min(mw, rx))
            y0 = max(0, min(mh, ry))
            x1 = max(x0, min(mw, rx + max(0, rw)))
            y1 = max(y0, min(mh, ry + max(0, rh)))
            roi_mask = np.zeros_like(mask)
            if x1 > x0 and y1 > y0:
                roi_mask[y0:y1, x0:x1] = 255
            mask = cv2.bitwise_and(mask, roi_mask)

        vec = mask_to_ass(mask, epsilon=epsilon, scale=p_scale, threshold=127, min_area=min_area, precision=0)
        drawing = vec.get("drawing", "")
        if drawing:
            occluded_count += 1
        frame_out.append({
            "frame_index_0based": rec["frame_index_0based"],
            "pts_ms": rec["pts_ms"],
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
        )
        if base_text
        else []
    )
    return {
        "schema": "ass-studio.occlusion-clip.v1",
        "model": str(mpath),
        "frames_dir": str(Path(frames_dir).resolve()),
        "roi": list(roi) if roi is not None else None,
        "frame_count": len(frame_out),
        "occluded_frame_count": occluded_count,
        "frames": frame_out,
        "lines": ass_lines,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_chk = sub.add_parser("check", help="Check onnxruntime, cv2, vtracer, and isnetis.onnx availability")
    p_chk.add_argument("--model", help="Optional path to local isnetis.onnx")

    p_run = sub.add_parser("clip", help="Generate FBF \\iclip masks from isnetis.onnx over extracted frames")
    p_run.add_argument("--frames-dir", required=True, help="Directory of frames (or frames.json)")
    p_run.add_argument("--model", required=True, help="Path to local isnetis.onnx model")
    p_run.add_argument("--roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"), help="Sign ROI bounding box")
    p_run.add_argument("--threshold", type=float, default=0.5)
    p_run.add_argument("--epsilon", type=float, default=1.5)
    p_run.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3])
    p_run.add_argument("--min-area", type=float, default=16.0)
    p_run.add_argument("--dilate-px", type=int, default=1)
    p_run.add_argument("--input-size", type=int, default=1024)
    p_run.add_argument("--base-text", default="", help="Optional ASS event text to emit Dialogue lines")
    p_run.add_argument("--style", default="Default")
    p_run.add_argument("--layer", type=int, default=0)
    p_run.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_run.add_argument("--output-ass", help="Optional output .ass lines file")
    p_run.add_argument("--output", help="Optional output JSON report")

    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            res = probe_capabilities(args.model)
            print(json.dumps(res, indent=2))
            return 0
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
        )
        if args.output_ass and res["lines"]:
            Path(args.output_ass).write_text("\n".join(res["lines"]) + "\n", encoding="utf-8")
        if args.output:
            Path(args.output).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps({"frame_count": res["frame_count"], "occluded_frame_count": res["occluded_frame_count"]}, indent=2))
        return 0
    except (ValueError, ImportError, FileNotFoundError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
