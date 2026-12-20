#!/usr/bin/env python3
"""Optional CPU ONNX anime character segmentation & part detection (`BiRefNet-ToonOut` / `isnetis.onnx` / `deepghs`).

Segments foreground anime characters inside a sign ROI across video frames using:
- `BiRefNet` / `BiRefNet-ToonOut` ONNX (`sprited/birefnet-toonout-onnx`, arXiv:2509.06839)
  — fine-tuned for anime line-art, wispy hair, and semi-transparent edges (ImageNet norm).
- `SkyTNT/anime-segmentation` (`isnetis.onnx`) — legacy [0, 1] normalized anime segmentation.
- Optional `deepghs/imgutils` anime YOLO ONNX detectors (`anime_person_detection`,
  `anime_head_detection`, `anime_face_detection`, `anime_hand_detection`) for zero-guesswork
  Stage-0 subject/part discovery and face safe-zone computation.

Zero mandatory dependencies: fails with actionable install/model instructions only when
ONNX inference is invoked without `onnxruntime` or local `.onnx` weights.
"""

from __future__ import annotations

import argparse
import json
import math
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


SUPPORTED_ARCHS = ("auto", "birefnet", "isnetis")
_IMAGENET_MEAN = (0.485, 0.456, 0.406)
_IMAGENET_STD = (0.229, 0.224, 0.225)

OCCLUSION_CLIP_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "scripts/occlusion_clip.py",
    "subcommands": {
        "check": {"optional_flags": ["--model", "--arch", "--detector-model", "--compact", "--schema"]},
        "clip": {
            "required_args": ["--frames-dir", "--model"],
            "optional_flags": [
                "--arch", "--roi", "--threshold", "--epsilon", "--p-scale", "--min-area",
                "--dilate-px", "--input-size", "--play-res", "--base-text",
                "--vector-backend", "--alpha-dir", "--style", "--layer", "--fps",
                "--actor", "--output-ass", "--output", "--compact", "--schema",
            ],
        },
        "detect": {
            "required_args": ["--image", "--model"],
            "optional_flags": ["--label", "--conf", "--iou", "--input-size", "--output", "--compact", "--schema"],
        },
    },
    "output_schema": "ass-studio.occlusion-clip.v1",
    "minimal_example": {
        "frames_dir": "frames/",
        "model": "models/birefnet-toonout.onnx",
        "arch": "auto",
        "roi": [200, 150, 640, 220],
        "play_res": "1920x1080",
        "threshold": 0.5,
        "p_scale": 2,
        "vector_backend": "bezier",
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


def _parse_roi_tokens(raw: Sequence[str] | str | None) -> tuple[int, int, int, int] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        tokens = [t.strip() for t in raw.split(",") if t.strip() != ""]
    else:
        tokens = []
        for item in raw:
            for part in str(item).split(","):
                part = part.strip()
                if part != "":
                    tokens.append(part)
    if len(tokens) != 4:
        raise ValueError(f"Invalid --roi {raw!r}; expected x,y,w,h or 4 integers X Y W H")
    try:
        x, y, w, h = (int(round(float(t))) for t in tokens)
    except ValueError as exc:
        raise ValueError(f"Invalid --roi {raw!r}; x,y,w,h must be integers") from exc
    if w <= 0 or h <= 0:
        raise ValueError(f"--roi width and height must be positive, got {w}x{h}")
    return (x, y, w, h)


def detect_model_arch(
    model_path: str | Path | None = None,
    *,
    arch: str = "auto",
    session: Any = None,
) -> str:
    """Resolve ONNX matting architecture (`birefnet` or `isnetis`) from explicit flag, filename, or session metadata."""
    a = str(arch or "auto").strip().lower()
    if a in ("birefnet", "toonout", "birefnet-toonout"):
        return "birefnet"
    if a in ("isnetis", "isnet"):
        return "isnetis"
    if a != "auto":
        raise ValueError(f"Unsupported --arch {arch!r}; choose auto, birefnet, or isnetis")
    if model_path is not None:
        name = Path(model_path).name.lower()
        if any(tok in name for tok in ("birefnet", "toonout", "rmbg")):
            return "birefnet"
        if "isnet" in name:
            return "isnetis"
    if session is not None:
        try:
            in_names = [str(inp.name).lower() for inp in session.get_inputs()]
            out_names = [str(out.name).lower() for out in session.get_outputs()]
            if any("input_image" in n for n in in_names) or any("output_image" in n for n in out_names):
                return "birefnet"
            if len(out_names) >= 2 and any("mask" in n or "pred" in n for n in out_names):
                return "birefnet"
        except Exception:
            pass
    return "isnetis"


def probe_capabilities(
    model_path: str | Path | None = None,
    *,
    arch: str = "auto",
    detector_model: str | Path | None = None,
) -> dict[str, Any]:
    """Check runtime readiness for BiRefNet-ToonOut / isnetis.onnx matting and optional DeepGHS anime detectors."""
    detected_arch = detect_model_arch(model_path, arch=arch) if model_path else (arch if arch != "auto" else "unknown")
    caps: dict[str, Any] = {
        "schema": "ass-studio.occlusion-clip-check.v1",
        "onnxruntime_available": False,
        "cv2_available": False,
        "vtracer_available": False,
        "bezier_available": True,
        "model_path": str(model_path) if model_path else None,
        "model_exists": bool(model_path and Path(model_path).is_file()),
        "detected_arch": detected_arch,
        "supported_archs": ["birefnet", "isnetis"],
        "detector_model_path": str(detector_model) if detector_model else None,
        "detector_model_exists": bool(detector_model and Path(detector_model).is_file()),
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

    Pure Python (zero deps). Uses 10ms centisecond midpoint snapping between adjacent frames
    to prevent 1-frame late transitions on 23.976fps footage.
    """
    frame_ms = 1000.0 / max(1e-6, float(fps))
    lines: list[str] = []
    n = len(frame_records)
    for i, rec in enumerate(frame_records):
        pts_cur = float(rec["pts_ms"])
        if i == 0:
            t0 = max(0.0, round(pts_cur / 10.0) * 10.0)
        else:
            pts_prev = float(frame_records[i - 1]["pts_ms"])
            t0 = max(0.0, round(((pts_prev + pts_cur) * 0.5) / 10.0) * 10.0)
        if i + 1 < n:
            pts_next = float(frame_records[i + 1]["pts_ms"])
            t1 = max(t0 + 10.0, round(((pts_cur + pts_next) * 0.5) / 10.0) * 10.0)
        else:
            t1 = max(t0 + 10.0, round((pts_cur + frame_ms) / 10.0) * 10.0)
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


def segment_frame_onnx(
    bgr_image,
    session,
    *,
    arch: str = "auto",
    input_size: int = 1024,
    threshold: float = 0.5,
    return_soft: bool = False,
    model_path: str | Path | None = None,
):
    """Run ONNX foreground matting (`birefnet`/`birefnet-toonout` or `isnetis`) on one BGR frame.

    Returns uint8 alpha (0..255) when `return_soft=True`, otherwise binary uint8 (0/255).
    """
    import cv2
    import numpy as np

    resolved_arch = detect_model_arch(model_path, arch=arch, session=session)
    h, w = bgr_image.shape[:2]
    rgb = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB)
    inp_meta = session.get_inputs()[0]
    inp_name = inp_meta.name

    # Respect static model spatial dimensions if encoded in ONNX graph
    target_h = int(input_size)
    target_w = int(input_size)
    shape = getattr(inp_meta, "shape", None)
    if isinstance(shape, (list, tuple)) and len(shape) == 4:
        if isinstance(shape[2], int) and shape[2] >= 64:
            target_h = int(shape[2])
        if isinstance(shape[3], int) and shape[3] >= 64:
            target_w = int(shape[3])

    resized = cv2.resize(rgb, (target_w, target_h), interpolation=cv2.INTER_AREA)
    arr = resized.astype(np.float32) / 255.0
    if resolved_arch == "birefnet":
        mean = np.array(_IMAGENET_MEAN, dtype=np.float32).reshape(1, 1, 3)
        std = np.array(_IMAGENET_STD, dtype=np.float32).reshape(1, 1, 3)
        arr = (arr - mean) / std

    tensor = np.transpose(arr, (2, 0, 1))[None, :, :, :]
    inp_type = str(getattr(inp_meta, "type", "tensor(float)")).lower()
    if "float16" in inp_type:
        tensor = tensor.astype(np.float16)
    else:
        tensor = tensor.astype(np.float32)

    outs = session.run(None, {inp_name: tensor})
    out_metas = session.get_outputs()
    chosen = outs[-1] if resolved_arch == "birefnet" else outs[0]
    for meta, arr_out in zip(out_metas, outs):
        oname = str(getattr(meta, "name", "")).lower()
        if oname in ("mask", "output", "output_image", "alpha", "pred"):
            chosen = arr_out
            break

    prob = np.squeeze(np.asarray(chosen, dtype=np.float32))
    if prob.ndim == 3:
        prob = prob[0]
    pmin, pmax = float(prob.min()), float(prob.max())
    if pmax > 1.0 + 1e-4 or pmin < -1e-4:
        prob = 1.0 / (1.0 + np.exp(-np.clip(prob, -20.0, 20.0)))
    prob = np.clip(prob, 0.0, 1.0)
    mask_full = cv2.resize(prob.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    if return_soft:
        return np.clip(np.rint(mask_full * 255.0), 0, 255).astype(np.uint8)
    return (mask_full >= float(threshold)).astype(np.uint8) * 255


def segment_frame_isnetis(
    bgr_image,
    session,
    input_size: int = 1024,
    threshold: float = 0.5,
    *,
    return_soft: bool = False,
):
    """Backward-compatible wrapper for `isnetis.onnx` CPU inference."""
    return segment_frame_onnx(
        bgr_image,
        session,
        arch="isnetis",
        input_size=input_size,
        threshold=threshold,
        return_soft=return_soft,
    )


def segment_frames_onnx(
    frames_dir: str | Path,
    model_path: str | Path,
    roi: tuple[int, int, int, int] | None = None,
    *,
    arch: str = "auto",
    threshold: float = 0.5,
    input_size: int = 1024,
    fps: float = 24000.0 / 1001.0,
    dilate_px: int = 1,
    return_soft: bool = False,
) -> list[dict[str, Any]]:
    """Run `birefnet`/`isnetis` ONNX across frames in `frames_dir`, returning masks + soft alpha."""
    mpath = Path(model_path).resolve()
    if not mpath.is_file():
        raise FileNotFoundError(
            f"ONNX segmentation model not found: {mpath}. "
            "Download BiRefNet-ToonOut (`sprited/birefnet-toonout-onnx`) or `SkyTNT/anime-segmentation` (`isnetis.onnx`)."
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
    resolved_arch = detect_model_arch(mpath, arch=arch, session=sess)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1)) if dilate_px > 0 else None
    thresh_u8 = int(round(max(0.0, min(1.0, float(threshold))) * 255.0))

    out: list[dict[str, Any]] = []
    for rec in records:
        bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"Could not decode frame: {rec['file']}")
        mh, mw = bgr.shape[:2]
        alpha = segment_frame_onnx(
            bgr,
            sess,
            arch=resolved_arch,
            input_size=input_size,
            threshold=threshold,
            return_soft=True,
            model_path=mpath,
        )
        binary = (alpha >= thresh_u8).astype(np.uint8) * 255
        if kernel is not None:
            binary = cv2.dilate(binary, kernel, iterations=1)
            alpha_out = cv2.dilate(alpha, kernel, iterations=1)
        else:
            alpha_out = alpha
        if roi is not None:
            rx, ry, rw, rh = [int(v) for v in roi]
            x0 = max(0, min(mw, rx))
            y0 = max(0, min(mh, ry))
            x1 = max(x0, min(mw, rx + max(0, rw)))
            y1 = max(y0, min(mh, ry + max(0, rh)))
            roi_mask = np.zeros_like(binary)
            if x1 > x0 and y1 > y0:
                roi_mask[y0:y1, x0:x1] = 255
            binary = cv2.bitwise_and(binary, roi_mask)
            alpha_out = np.where(roi_mask > 0, alpha_out, 0).astype(np.uint8)
        out.append({
            "frame_index_0based": int(rec["frame_index_0based"]),
            "pts_ms": float(rec["pts_ms"]),
            "file": str(rec["file"]),
            "width": int(mw),
            "height": int(mh),
            "arch": resolved_arch,
            "mask": alpha_out if return_soft else binary,
            "binary_mask": binary,
            "alpha": alpha_out,
        })
    return out


def segment_frames_isnetis(
    frames_dir: str | Path,
    model_path: str | Path,
    roi: tuple[int, int, int, int] | None = None,
    *,
    threshold: float = 0.5,
    input_size: int = 1024,
    fps: float = 24000.0 / 1001.0,
    dilate_px: int = 1,
    arch: str = "auto",
    return_soft: bool = False,
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper supporting both `isnetis.onnx` and `birefnet-toonout.onnx`."""
    return segment_frames_onnx(
        frames_dir,
        model_path,
        roi=roi,
        arch=arch,
        threshold=threshold,
        input_size=input_size,
        fps=fps,
        dilate_px=dilate_px,
        return_soft=return_soft,
    )


# ---------------------------------------------------------------------------
# DeepGHS / YOLO ONNX Anime Part Detection (person / head / face / hand)
# ---------------------------------------------------------------------------

def _box_iou_xywh(a: Sequence[float], b: Sequence[float]) -> float:
    ax0, ay0, aw, ah = float(a[0]), float(a[1]), float(a[2]), float(a[3])
    bx0, by0, bw, bh = float(b[0]), float(b[1]), float(b[2]), float(b[3])
    ax1, ay1 = ax0 + aw, ay0 + ah
    bx1, by1 = bx0 + bw, by0 + bh
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = max(1e-9, aw * ah + bw * bh - inter)
    return inter / union


def nms_detections(
    detections: Sequence[dict[str, Any]],
    *,
    iou_thresh: float = 0.45,
    max_det: int = 64,
) -> list[dict[str, Any]]:
    """Pure-Python class-aware Non-Maximum Suppression over `[x, y, w, h]` detections."""
    ranked = sorted(detections, key=lambda d: float(d.get("score", 0.0)), reverse=True)
    kept: list[dict[str, Any]] = []
    for cand in ranked:
        if len(kept) >= int(max_det):
            break
        c_box = cand["bbox"]
        c_lbl = str(cand.get("label", ""))
        suppressed = False
        for prev in kept:
            if str(prev.get("label", "")) == c_lbl and _box_iou_xywh(c_box, prev["bbox"]) > float(iou_thresh):
                suppressed = True
                break
        if not suppressed:
            kept.append(cand)
    return kept


def _infer_detector_label(model_path: str | Path, explicit_label: str | None = None) -> str:
    if explicit_label:
        return str(explicit_label).strip()
    name = Path(model_path).name.lower()
    for part in ("hand", "face", "head", "person", "halfbody", "eye"):
        if part in name:
            return part
    return "subject"


def detect_anime_parts_onnx(
    bgr_image,
    model_path: str | Path,
    *,
    label: str | None = None,
    conf_thresh: float = 0.35,
    iou_thresh: float = 0.45,
    input_size: int = 640,
    class_names: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Run a DeepGHS / YOLOv8 / YOLOv11 / YOLOv5 anime ONNX detector on one BGR frame.

    Compatible with HuggingFace `deepghs/anime_{person,head,face,hand}_detection` ONNX models.
    Returns list of `{label, score, bbox: [x, y, w, h], centroid: [cx, cy]}` in native pixel space.
    """
    mpath = Path(model_path).resolve()
    if not mpath.is_file():
        raise FileNotFoundError(
            f"Anime part detector ONNX model not found: {mpath}. "
            "Download from HuggingFace `deepghs/anime_{person,head,face,hand}_detection`."
        )
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("onnxruntime is required for anime ONNX part detection. Install: pip install onnxruntime") from exc
    import cv2
    import numpy as np

    h, w = bgr_image.shape[:2]
    sess = ort.InferenceSession(str(mpath), providers=["CPUExecutionProvider"])
    inp_meta = sess.get_inputs()[0]
    shape = getattr(inp_meta, "shape", None)
    net_h = int(input_size)
    net_w = int(input_size)
    if isinstance(shape, (list, tuple)) and len(shape) == 4:
        if isinstance(shape[2], int) and shape[2] >= 64:
            net_h = int(shape[2])
        if isinstance(shape[3], int) and shape[3] >= 64:
            net_w = int(shape[3])

    # Letterbox resize preserving aspect ratio
    scale = min(net_w / max(1, w), net_h / max(1, h))
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    pad_x = (net_w - new_w) // 2
    pad_y = (net_h - new_h) // 2
    canvas = np.full((net_h, net_w, 3), 114, dtype=np.uint8)
    resized = cv2.resize(cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB), (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w] = resized

    tensor = np.transpose(canvas.astype(np.float32) / 255.0, (2, 0, 1))[None, :, :, :]
    if "float16" in str(getattr(inp_meta, "type", "")).lower():
        tensor = tensor.astype(np.float16)
    raw = np.asarray(sess.run(None, {inp_meta.name: tensor})[0], dtype=np.float32)
    if raw.ndim == 3:
        raw = raw[0]
    if raw.ndim != 2 or raw.size == 0:
        return []

    default_lbl = _infer_detector_label(mpath, label)
    col4_max = float(raw[:, 4].max()) if raw.shape[1] >= 5 else None
    col5_is_int = (
        bool(np.all(np.abs(raw[:, 5] - np.rint(raw[:, 5])) < 1e-3))
        if raw.shape[1] == 6
        else None
    )
    layout = _classify_yolo_output_layout(raw.shape, col4_max=col4_max, col5_is_int=col5_is_int)
    if layout == "yolov8_transposed":
        preds = raw.T  # [N, 4+C]
    else:
        preds = raw

    raw_dets: list[dict[str, Any]] = []
    thr_f = float(conf_thresh)
    if layout == "post_nms_xyxy":
        keep_mask = np.isfinite(preds[:, 4]) & (preds[:, 4] >= thr_f)
        for row in preds[keep_mask]:
            score = float(row[4])
            x1 = (float(row[0]) - pad_x) / max(1e-9, scale)
            y1 = (float(row[1]) - pad_y) / max(1e-9, scale)
            x2 = (float(row[2]) - pad_x) / max(1e-9, scale)
            y2 = (float(row[3]) - pad_y) / max(1e-9, scale)
            cls_id = int(round(float(row[5])))
            lbl = class_names[cls_id] if class_names and 0 <= cls_id < len(class_names) else default_lbl
            x0, y0 = max(0.0, min(w - 1.0, x1)), max(0.0, min(h - 1.0, y1))
            bw, bh = max(1.0, min(float(w), x2) - x0), max(1.0, min(float(h), y2) - y0)
            raw_dets.append({
                "label": lbl,
                "score": round(score, 4),
                "bbox": [int(round(x0)), int(round(y0)), int(round(bw)), int(round(bh))],
                "centroid": [round(x0 + bw * 0.5, 2), round(y0 + bh * 0.5, 2)],
            })
    else:
        if layout == "yolov8_transposed":
            if preds.shape[1] <= 4:
                return []
            cls_mat = preds[:, 4:]
            cls_ids = np.argmax(cls_mat, axis=1)
            scores = cls_mat[np.arange(preds.shape[0]), cls_ids]
        else:
            if preds.shape[1] < 5:
                return []
            obj = preds[:, 4]
            if preds.shape[1] > 5:
                cls_mat = preds[:, 5:]
                cls_ids = np.argmax(cls_mat, axis=1)
                scores = obj * cls_mat[np.arange(preds.shape[0]), cls_ids]
            else:
                cls_ids = np.zeros(preds.shape[0], dtype=np.int64)
                scores = obj
        keep_idxs = np.flatnonzero(np.isfinite(scores) & (scores >= thr_f))
        for idx_r in keep_idxs:
            row = preds[idx_r]
            score = float(scores[idx_r])
            cls_id = int(cls_ids[idx_r])
            cx, cy, bw_n, bh_n = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            x0 = max(0.0, min(w - 1.0, (cx - bw_n * 0.5 - pad_x) / max(1e-9, scale)))
            y0 = max(0.0, min(h - 1.0, (cy - bh_n * 0.5 - pad_y) / max(1e-9, scale)))
            x1 = max(x0 + 1.0, min(float(w), (cx + bw_n * 0.5 - pad_x) / max(1e-9, scale)))
            y1 = max(y0 + 1.0, min(float(h), (cy + bh_n * 0.5 - pad_y) / max(1e-9, scale)))
            bw = x1 - x0
            bh = y1 - y0
            lbl = class_names[cls_id] if class_names and 0 <= cls_id < len(class_names) else default_lbl
            raw_dets.append({
                "label": lbl,
                "score": round(score, 4),
                "bbox": [int(round(x0)), int(round(y0)), int(round(bw)), int(round(bh))],
                "centroid": [round(x0 + bw * 0.5, 2), round(y0 + bh * 0.5, 2)],
            })
    return nms_detections(raw_dets, iou_thresh=iou_thresh)


def _classify_yolo_output_layout(
    shape: tuple[int, int],
    *,
    col4_max: float | None = None,
    col5_is_int: bool | None = None,
) -> str:
    """Classify 2D YOLO ONNX output tensor layout without confusing [K,6] NMS vs [25200,6] 1-class YOLOv5."""
    rows, cols = int(shape[0]), int(shape[1])
    if rows < cols and rows <= 128 and cols >= 256:
        return "yolov8_transposed"
    if cols == 6 and rows <= 1000 and (col4_max is None or col4_max <= 1.05) and bool(col5_is_int):
        return "post_nms_xyxy"
    return "yolov5_raw"


def run_occlusion_clip(
    frames_dir: str | Path,
    model_path: str | Path,
    roi: tuple[int, int, int, int] | None = None,
    *,
    arch: str = "auto",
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
    vector_backend: str = "opencv",
    alpha_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run `BiRefNet-ToonOut` or `isnetis.onnx` across frames, intersect with `roi`, and vectorize `\\iclip`."""
    import cv2
    from shape_ops import mask_to_ass, mask_to_ass_bezier

    mpath = Path(model_path).resolve()
    target_res = _parse_play_res(play_res)
    segmented = segment_frames_onnx(
        frames_dir,
        mpath,
        roi=roi,
        arch=arch,
        threshold=threshold,
        input_size=input_size,
        fps=fps,
        dilate_px=dilate_px,
        return_soft=False,
    )
    alpha_out_dir = Path(alpha_dir).resolve() if alpha_dir else None
    if alpha_out_dir is not None:
        alpha_out_dir.mkdir(parents=True, exist_ok=True)

    frame_out: list[dict[str, Any]] = []
    occluded_count = 0
    resolved_arch = segmented[0]["arch"] if segmented else detect_model_arch(mpath, arch=arch)
    thresh_u8 = int(round(max(0.0, min(1.0, float(threshold))) * 255.0))
    for item in segmented:
        mask = item["binary_mask"]
        alpha = item["alpha"]
        mw, mh = item["width"], item["height"]
        if alpha_out_dir is not None:
            cv2.imwrite(str(alpha_out_dir / f"alpha_{item['frame_index_0based']:06d}.png"), alpha)
        if target_res is not None and (target_res[0] != mw or target_res[1] != mh):
            interp = cv2.INTER_LINEAR if (target_res[0] >= mw and target_res[1] >= mh) else cv2.INTER_AREA
            alpha = cv2.resize(alpha, (target_res[0], target_res[1]), interpolation=interp)
            mask = cv2.resize(mask, (target_res[0], target_res[1]), interpolation=interp)
            mask = (mask >= 127).astype(mask.dtype) * 255

        if vector_backend == "bezier":
            vec = mask_to_ass_bezier(
                alpha,
                epsilon=epsilon,
                scale=p_scale,
                threshold=thresh_u8,
                min_area=min_area,
                precision=0,
            )
        else:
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
        "arch": resolved_arch,
        "vector_backend": vector_backend,
        "frames_dir": str(Path(frames_dir).resolve()),
        "roi": list(roi) if roi is not None else None,
        "play_res": list(target_res) if target_res is not None else None,
        "alpha_dir": str(alpha_out_dir) if alpha_out_dir is not None else None,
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

    p_chk = sub.add_parser("check", help="Check onnxruntime, cv2, vtracer, and BiRefNet-ToonOut / isnetis.onnx availability")
    p_chk.add_argument("--model", help="Optional path to local birefnet-toonout.onnx or isnetis.onnx")
    p_chk.add_argument("--arch", choices=SUPPORTED_ARCHS, default="auto")
    p_chk.add_argument("--detector-model", help="Optional path to local DeepGHS anime YOLO ONNX detector")
    agent_io.add_compact_arg(p_chk)
    agent_io.add_schema_arg(p_chk)

    p_run = sub.add_parser("clip", help="Generate FBF \\iclip masks from BiRefNet-ToonOut or isnetis.onnx")
    p_run.add_argument("--frames-dir", help="Directory of frames (or frames.json)")
    p_run.add_argument("--model", help="Path to local birefnet-toonout.onnx or isnetis.onnx")
    p_run.add_argument("--arch", choices=SUPPORTED_ARCHS, default="auto", help="Model architecture: auto|birefnet|isnetis")
    p_run.add_argument("--roi", nargs="+", metavar="X,Y,W,H", help="Sign ROI as x,y,w,h (or legacy 4 ints X Y W H)")
    p_run.add_argument("--threshold", type=float, default=0.5)
    p_run.add_argument("--epsilon", type=float, default=1.5)
    p_run.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3])
    p_run.add_argument("--min-area", type=float, default=16.0)
    p_run.add_argument("--dilate-px", type=int, default=1)
    p_run.add_argument("--input-size", type=int, default=1024)
    p_run.add_argument("--play-res", help="Target ASS PlayRes as WxH (e.g. 1920x1080) to scale masks")
    p_run.add_argument("--vector-backend", choices=("opencv", "bezier"), default="opencv")
    p_run.add_argument("--alpha-dir", help="Optional directory to save continuous uint8 alpha matte PNGs")
    p_run.add_argument("--base-text", default="", help="Optional ASS event text to emit Dialogue lines")
    p_run.add_argument("--style", default="Default")
    p_run.add_argument("--layer", type=int, default=0)
    p_run.add_argument("--actor", default="autoclip")
    p_run.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_run.add_argument("--output-ass", help="Optional output .ass lines file")
    p_run.add_argument("--output", help="Optional output JSON report")
    agent_io.add_compact_arg(p_run)
    agent_io.add_schema_arg(p_run)

    p_det = sub.add_parser("detect", help="Detect anime person/head/face/hand boxes with DeepGHS YOLO ONNX")
    p_det.add_argument("--image", help="Path to single image frame")
    p_det.add_argument("--model", help="Path to DeepGHS anime YOLO ONNX model")
    p_det.add_argument("--label", help="Explicit class label override (person|head|face|hand)")
    p_det.add_argument("--conf", type=float, default=0.35)
    p_det.add_argument("--iou", type=float, default=0.45)
    p_det.add_argument("--input-size", type=int, default=640)
    p_det.add_argument("--output", help="Optional output JSON path")
    agent_io.add_compact_arg(p_det)
    agent_io.add_schema_arg(p_det)

    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(OCCLUSION_CLIP_SCHEMA, compact=args.compact)
    if not args.command:
        return agent_io.emit_error(
            "missing_command",
            "Expected subcommand: check, clip, or detect",
            schema_cmd="python3 scripts/occlusion_clip.py --schema",
        )
    try:
        if args.command == "check":
            res = probe_capabilities(args.model, arch=args.arch, detector_model=args.detector_model)
            agent_io.emit_json(res, compact=args.compact)
            return 0
        if args.command == "detect":
            missing = [f for f, v in (("--image", args.image), ("--model", args.model)) if not v]
            if missing:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    f"Missing required arguments for detect: {', '.join(missing)}",
                    schema_cmd="python3 scripts/occlusion_clip.py --schema",
                )
            import cv2
            bgr = cv2.imread(str(Path(args.image).resolve()), cv2.IMREAD_COLOR)
            if bgr is None:
                raise ValueError(f"Could not decode image: {args.image}")
            dets = detect_anime_parts_onnx(
                bgr,
                args.model,
                label=args.label,
                conf_thresh=args.conf,
                iou_thresh=args.iou,
                input_size=args.input_size,
            )
            payload = {
                "schema": "ass-studio.anime-detect.v1",
                "image": str(Path(args.image).resolve()),
                "model": str(Path(args.model).resolve()),
                "detections": dets,
                "count": len(dets),
            }
            if args.output:
                Path(args.output).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            agent_io.emit_json(payload, compact=args.compact, report_path=args.output)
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
            roi=_parse_roi_tokens(args.roi),
            arch=args.arch,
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
            vector_backend=args.vector_backend,
            alpha_dir=args.alpha_dir,
        )
        if args.output_ass and res["lines"]:
            Path(args.output_ass).write_text("\n".join(res["lines"]) + "\n", encoding="utf-8")
        if args.output:
            Path(args.output).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        summary = {
            "schema": res["schema"],
            "arch": res["arch"],
            "vector_backend": res["vector_backend"],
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
