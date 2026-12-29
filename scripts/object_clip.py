#!/usr/bin/env python3
"""Object-aware FBF `\\clip` / `\\iclip` and anime occlusion/part-detection pipeline for ASS Studio.

Unified workflow (incorporating ONNX BiRefNet-ToonOut / ISNetIS matting & DeepGHS part detection):
  1. probe      - Inspect target ASS + frames manifest + available backends (CPU/ONNX/detectors).
  2. discover   - Stage-0 subject/part proposal + Set-of-Mark grounding PNG.
  3. detect     - Run DeepGHS YOLO anime part detection (person/head/face/hand) on a single frame.
  4. segment    - Segment target object (`grabcut | color | diff | onnx | birefnet | isnetis | masks`),
                  stabilize across frames (CC tracking, morphology, temporal smoothing),
                  scale to PlayRes, and vectorize to adaptive RDP/Bezier ASS drawings.
  5. apply      - Non-destructively inject FBF `\\clip` / `\\iclip` tags into a candidate `.ass` file.
  6. qa         - Compute temporal/geometry mask metrics and render overlay PNGs + sheet.
  7. safe-zones - Compute face/head/subject-avoiding placement strips from proposals.

Zero new mandatory dependencies: pure Python stdlib for `apply` / `--schema` / `--help`;
optional `cv2`, `numpy`, `PIL`, `onnxruntime`, `vtracer`, `shapely`/`pathops` are
lazy-imported with explicit `UNKNOWN` / actionable errors when absent.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from ass_tools import Document, ending, timestamp_ms
from depctrl_craft import format_ass_time

import _common

agent_io = _common.load_agent_io()


OBJECT_CLIP_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "scripts/object_clip.py",
    "subcommands": {
        "probe": {
            "required_args": [],
            "optional_flags": ["--ass", "--frames-dir", "--model", "--arch", "--detector-model", "--detector-models", "--lines", "--actor", "--style", "--compact", "--schema"],
            "output_schema": "ass-studio.object-clip-probe.v1",
        },
        "discover": {
            "required_args": ["--frames-dir", "--out-dir"],
            "optional_flags": [
                "--sign-roi", "--ref-frame", "--model", "--arch", "--detector-models",
                "--min-area", "--max-proposals", "--ruler-grid", "--fps",
                "--force", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.subject-proposals.v1",
        },
        "detect": {
            "required_args": ["--image", "--model"],
            "optional_flags": ["--label", "--conf", "--iou", "--input-size", "--output", "--compact", "--schema"],
            "output_schema": "ass-studio.anime-detect.v1",
        },
        "segment": {
            "required_args": ["--frames-dir", "--backend", "--output"],
            "optional_flags": [
                "--roi", "--sign-roi", "--proposals", "--select",
                "--points", "--neg-points", "--target-rgb",
                "--color-space", "--color-tol", "--clean-plate", "--ref-frame",
                "--diff-thresh", "--model", "--arch", "--threshold", "--input-size",
                "--masks-manifest", "--masks-dir", "--invert-mask",
                "--morph-open", "--morph-close", "--fill-holes", "--dilate-px", "--erode-px",
                "--temporal-window", "--no-flow-temporal", "--cut-iou", "--track-cc",
                "--cadence-dedup", "--cadence-thresh",
                "--depth-dir", "--depth-convention", "--occlusion-gate", "--depth-margin",
                "--soft-bands", "--min-area", "--epsilon", "--outside-epsilon",
                "--smooth-contour", "--max-vertices", "--p-scale", "--vector-backend",
                "--play-res", "--ass", "--fps", "--save-masks-dir",
                "--lineart-first", "--clean-ref", "--recess-px",
                "--colored-ink-weight", "--gap-close-px",
                "--emit-outline-ribbon", "--ribbon-outer-px", "--ribbon-inner-px",
                "--ribbon-colors", "--ribbon-blur", "--ribbon-tile-px", "--ribbon-layer",
                "--force", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.object-clip-masks.v1",
        },
        "apply": {
            "required_args": ["--ass", "--masks", "--output"],
            "optional_flags": [
                "--mode", "--apply-mode", "--lines", "--actor-filter", "--style-filter",
                "--actor", "--backup-actor", "--slug", "--preserve-role", "--keep-source",
                "--on-existing-clip", "--soft-bands", "--p-scale", "--fps", "--pts-tol-ms",
                "--no-coalesce", "--allow-time-tags", "--fold", "--fold-title",
                "--fold-expanded", "--emit-outline-ribbon", "--report", "--force", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.object-clip-apply.v1",
        },
        "qa": {
            "required_args": ["--masks", "--out-dir"],
            "optional_flags": [
                "--frames-dir", "--frames", "--max-sheet-panels", "--max-vertices",
                "--contour-color", "--tint-alpha", "--force", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.object-clip-qa.v1",
        },
        "safe-zones": {
            "required_args": ["--proposals"],
            "optional_flags": [
                "--protect-labels", "--margin-px", "--check-box", "--output", "--compact", "--schema",
            ],
            "output_schema": "ass-studio.subject-safe-zones.v1",
        },
    },
    "minimal_example": {
        "probe": "python3 scripts/object_clip.py probe --ass ep.ass --frames-dir frames/ --compact",
        "discover": "python3 scripts/object_clip.py discover --frames-dir frames/ --sign-roi 120,100,260,110 --out-dir disc_out/ --compact",
        "detect": "python3 scripts/object_clip.py detect --image frames/000000.png --model models/anime_face.onnx --compact",
        "segment": "python3 scripts/object_clip.py segment --frames-dir frames/ --backend onnx --model models/birefnet-toonout.onnx --proposals disc_out/proposals.json --select M1 --cadence-dedup --vector-backend bezier --p-scale 2 --play-res 1920x1080 --output clip_masks.json --compact",
        "apply": "python3 scripts/object_clip.py apply --ass ep.ass --masks clip_masks.json --mode iclip --slug hand --fold --output ep_clipped.ass --compact",
        "qa": "python3 scripts/object_clip.py qa --masks clip_masks.json --frames-dir frames/ --out-dir clip_qa/ --compact",
        "safe-zones": "python3 scripts/object_clip.py safe-zones --proposals disc_out/proposals.json --check-box 400,820,420,90 --compact",
    },
}

_NUM_RE = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_CLIP_TAG_RE = re.compile(r"\\(i?clip)\(([^)]*)\)")
_TIME_TAG_RE = re.compile(r"\\(?:fad|fade|t|move)\s*\(|\\(?:k[fo]?|K|kt)\s*-?\d")
_OVERRIDE_BLOCK_RE = re.compile(r"\{([^}]*)\}")
_DRAW_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_DRAW_CMD_RE = re.compile(r"[mnlbspc]", re.IGNORECASE)
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
_GROUP_KEY_CLIP = "04_CLIP"


def _cv2_np():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise ImportError(
            "opencv-python (cv2) and numpy are required for object_clip segmentation/QA"
        ) from exc
    return cv2, np


def _sanitize_slug(raw: str | None, default: str = "object") -> str:
    s = str(raw or "").strip()
    if not s:
        return default
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_-")
    return cleaned or default


def _extract_actor_role(actor_name: str) -> str | None:
    """Extract role suffix from Actor labels like `SIGN:board.header` -> `header`."""
    s = str(actor_name or "").strip()
    if not s or "." not in s:
        return None
    rest = s.split(":", 1)[1] if ":" in s else s
    if "." not in rest:
        return None
    role = rest.split(".", 1)[1].strip()
    return _sanitize_slug(role, "") or None


def _detect_is_fbf(durations_ms: Sequence[float], fps: float) -> bool:
    """Return True if events look like FBF cues (median duration <= 1.6 frame intervals)."""
    if len(durations_ms) <= 1:
        return False
    frame_ms = 1000.0 / max(1e-6, float(fps))
    durs = sorted(max(0.0, float(d)) for d in durations_ms)
    median_dur = durs[len(durs) // 2]
    return median_dur <= (1.6 * frame_ms)


def _parse_actor_label(category: str, slug: str, role: str | None = None) -> str:
    """Build canonical Actor label matching Track 3 (`ass_organize`) contract."""
    clean_slug = _sanitize_slug(slug, "object")
    clean_role = _sanitize_slug(role, "") if role else ""
    try:
        import ass_organize  # type: ignore[import-not-found]
        return ass_organize.make_actor(category, clean_slug, clean_role or None)
    except Exception:
        prefix = str(category).strip().upper()
        if prefix not in {"DLG", "SIGN", "SURF", "CLIP", "OP", "ED", "INS", "FX", "NOTE", "SRC"}:
            prefix = "CLIP"
        return f"{prefix}:{clean_slug}.{clean_role}" if clean_role else f"{prefix}:{clean_slug}"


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
        raise ValueError(f"--play-res must be positive, got {w}x{h}")
    return (w, h)


def _parse_roi_arg(val: str | Sequence[float] | None) -> tuple[int, int, int, int] | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        parts = [float(v) for v in val]
    else:
        parts = [float(t.strip()) for t in str(val).split(",") if t.strip() != ""]
    if len(parts) != 4:
        raise ValueError(f"Invalid ROI {val!r}; expected x,y,w,h")
    x, y, w, h = (int(round(parts[0])), int(round(parts[1])), int(round(parts[2])), int(round(parts[3])))
    if w <= 0 or h <= 0:
        raise ValueError(f"ROI width/height must be positive, got {w}x{h}")
    return (x, y, w, h)


def _parse_points_arg(val: str | None) -> list[tuple[float, float]]:
    if not val:
        return []
    pts: list[tuple[float, float]] = []
    for chunk in str(val).split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = [float(t.strip()) for t in chunk.split(",")]
        if len(parts) != 2:
            raise ValueError(f"Invalid point {chunk!r}; expected x,y")
        pts.append((parts[0], parts[1]))
    return pts


def _parse_rgb_arg(val: str | None) -> tuple[int, int, int] | None:
    if not val:
        return None
    s = str(val).strip()
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) != 6:
            raise ValueError(f"Invalid hex RGB color {val!r}")
        return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    parts = [int(round(float(t.strip()))) for t in s.split(",") if t.strip() != ""]
    if len(parts) != 3:
        raise ValueError(f"Invalid RGB {val!r}; expected r,g,b or #RRGGBB")
    return tuple(max(0, min(255, c)) for c in parts)  # type: ignore[return-value]


def _parse_line_spec(spec: str | None) -> set[int] | None:
    """Parse 1-based line selector like `12,15-20` into a set of line numbers."""
    if not spec:
        return None
    out: set[int] = set()
    for part in str(spec).split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            a_s, b_s = tok.split("-", 1)
            a, b = int(a_s.strip()), int(b_s.strip())
            if a <= 0 or b <= 0 or b < a:
                raise ValueError(f"Invalid line range {tok!r}; expected positive start-end")
            out.update(range(a, b + 1))
        else:
            ln = int(tok)
            if ln <= 0:
                raise ValueError(f"Line numbers must be >= 1, got {ln}")
            out.add(ln)
    return out


def _doc_play_res(doc: Document) -> tuple[int, int]:
    rx = int(float(doc.info.get("PlayResX", "384") or "384"))
    ry = int(float(doc.info.get("PlayResY", "288") or "288"))
    return (max(1, rx), max(1, ry))


def _ensure_no_overwrite(target: Path, sources: Sequence[Path | None], force: bool) -> None:
    tgt = target.resolve()
    for src in sources:
        if src is not None and tgt == Path(src).resolve():
            raise ValueError(f"Refusing to overwrite input file: {tgt}")
    if tgt.exists() and not force:
        raise ValueError(f"Output already exists: {tgt} (pass --force to overwrite)")


def _extract_event_clip_info(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for bm in _OVERRIDE_BLOCK_RE.finditer(text):
        block = bm.group(1)
        for cm in _CLIP_TAG_RE.finditer(block):
            kind = cm.group(1)
            body = cm.group(2).strip()
            found.append({
                "kind": kind,
                "body": body,
                "span_in_text": (bm.start() + 1 + cm.start(), bm.start() + 1 + cm.end()),
            })
    return found


def _clip_body_to_drawing(body: str, target_p_scale: int = 1) -> tuple[str, int]:
    """Convert an existing `\\clip`/`\\iclip` body (rect or vector) into a normalized ASS drawing."""
    parts = [p.strip() for p in body.split(",")]
    if len(parts) == 4:
        x1, y1, x2, y2 = [float(p) for p in parts]
        x0, xa = min(x1, x2), max(x1, x2)
        y0, ya = min(y1, y2), max(y1, y2)
        s = float(1 << (int(target_p_scale) - 1))
        coords = [(x0 * s, y0 * s), (xa * s, y0 * s), (xa * s, ya * s), (x0 * s, ya * s)]
        def _f(v: float) -> str:
            iv = int(round(v))
            return str(iv) if abs(v - iv) < 1e-6 else f"{v:.2f}".rstrip("0").rstrip(".")
        d = f"m {_f(coords[0][0])} {_f(coords[0][1])} l " + " ".join(f"{_f(x)} {_f(y)}" for x, y in coords[1:])
        return d, int(target_p_scale)
    if len(parts) == 2 and parts[0].isdigit():
        return parts[1], max(1, min(4, int(parts[0])))
    if len(parts) == 1:
        return parts[0], 1
    raise ValueError(f"Unsupported \\clip body format: {body!r}")


def _drawing_stats(drawing: str, p_scale: int = 1) -> dict[str, Any]:
    """Count contours, coordinate vertices, and screen-space bbox for an ASS drawing."""
    if not drawing or not drawing.strip():
        return {"contour_count": 0, "vertex_count": 0, "bbox": None}
    factor = float(1 << (max(1, int(p_scale)) - 1))
    contour_count = len(re.findall(r"\b[mn]\b", drawing, flags=re.IGNORECASE))
    nums = [float(x) for x in _DRAW_NUM_RE.findall(drawing)]
    if len(nums) < 2:
        return {"contour_count": contour_count, "vertex_count": 0, "bbox": None}
    xs = nums[0::2]
    ys = nums[1::2]
    pair_count = min(len(xs), len(ys))
    xs = xs[:pair_count]
    ys = ys[:pair_count]
    return {
        "contour_count": contour_count,
        "vertex_count": pair_count,
        "bbox": [
            round(min(xs) / factor, 2),
            round(min(ys) / factor, 2),
            round(max(xs) / factor, 2),
            round(max(ys) / factor, 2),
        ],
    }


def _strip_clip_tags_from_text(text: str) -> str:
    """Remove all `\\clip(...)` / `\\iclip(...)` tags while preserving other tags cleanly."""
    def _repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        cleaned = _CLIP_TAG_RE.sub("", inner)
        return "{" + cleaned + "}" if cleaned else ""
    return _OVERRIDE_BLOCK_RE.sub(_repl, text)


def _inject_clip_tag(text: str, clip_tag: str) -> str:
    """Insert `clip_tag` at the start of the first override block (or create one)."""
    if text.startswith("{"):
        end_brace = text.find("}")
        if end_brace != -1:
            return "{" + clip_tag + text[1:]
    return "{" + clip_tag + "}" + text


# ---------------------------------------------------------------------------
# Extracted modules (re-exported here for 100% backwards compatibility)
# ---------------------------------------------------------------------------
from object_clip_temporal import (  # noqa: E402
    _clamp_roi,
    _compute_dis_flow,
    _detect_cadence_groups,
    _discover_mask_frames,
    _fill_mask_holes,
    _filter_connected_components,
    _mask_iou,
    _morph_mask,
    _segment_color_sequence,
    _segment_diff_sequence,
    _segment_grabcut_sequence,
    _temporal_smooth_masks,
    _vectorize_mask_adaptive,
    _warp_array_by_flow,
)
from object_clip_perception import (  # noqa: E402
    SUPPORTED_ARCHS,
    _box_iou_xywh,
    _box_overlap_ratio,
    _classify_yolo_output_layout,
    _infer_detector_label,
    _load_depth_maps_for_frames,
    _parse_roi_tokens,
    build_iclip_dialogue_lines,
    compute_safe_zones,
    detect_anime_parts_onnx,
    detect_model_arch,
    evaluate_depth_order_gate,
    evaluate_subject_quality_gate,
    nms_detections,
    probe_capabilities,
    resolve_proposal_selection,
    run_discover,
    run_occlusion_clip,
    segment_frame_isnetis,
    segment_frame_onnx,
    segment_frames_isnetis,
    segment_frames_onnx,
)


def _probe_backends(
    model_path: str | None = None,
    detector_models: Sequence[str] = (),
    *,
    arch: str = "auto",
) -> dict[str, Any]:
    caps: dict[str, Any] = {}
    for mod in ("cv2", "numpy", "PIL", "onnxruntime", "vtracer", "shapely", "pathops", "torch", "sam2", "sam3"):
        try:
            __import__(mod)
            caps[mod] = True
        except ImportError:
            caps[mod] = False
    model_exists = bool(model_path and Path(model_path).is_file())
    det_ready = [str(p) for p in detector_models if p and Path(p).is_file()]
    detected_arch = detect_model_arch(model_path, arch=arch) if model_path else (arch if arch != "auto" else "unknown")
    caps["isnetis_model_exists"] = model_exists
    caps["onnx_model_exists"] = model_exists
    caps["detected_arch"] = detected_arch
    caps["supported_archs"] = ["birefnet", "isnetis"]
    caps["detector_models_ready"] = det_ready
    caps["bezier_vectorizer"] = True
    onnx_ready = bool(caps["cv2"] and caps["numpy"] and caps["onnxruntime"] and model_exists)
    caps["local_backends"] = {
        "masks": bool(caps["cv2"] and caps["numpy"]),
        "grabcut": bool(caps["cv2"] and caps["numpy"]),
        "color": bool(caps["cv2"] and caps["numpy"]),
        "diff": bool(caps["cv2"] and caps["numpy"]),
        "onnx": onnx_ready,
        "isnetis": onnx_ready,
        "birefnet": onnx_ready,
        "sam2_local": bool(caps["torch"] and caps["sam2"]),
        "sam3_local": bool(caps["torch"] and caps["sam3"]),
    }
    caps["boolean_backend"] = "pathops" if caps["pathops"] else ("shapely" if caps["shapely"] else ("raster" if caps["cv2"] else "none"))
    return caps


def cmd_probe(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    det_list = [s.strip() for s in str(getattr(args, "detector_models", "") or "").split(",") if s.strip()]
    single_det = getattr(args, "detector_model", None)
    if single_det:
        det_list.append(str(single_det).strip())
    arch = getattr(args, "arch", "auto") or "auto"
    caps = _probe_backends(args.model, detector_models=det_list, arch=arch)
    rec_backend = "grabcut"
    if caps["local_backends"]["onnx"]:
        rec_backend = "onnx"
    # Note: sam2_local/sam3_local require external Colab/roto manifest export (`backend=masks`),
    # so recommended_backend only emits backends directly callable via `object_clip.py segment`.

    rep: dict[str, Any] = {
        "schema": "ass-studio.object-clip-probe.v1",
        "backends": caps,
        "recommended_backend": rec_backend,
        "discover_command": "python3 scripts/object_clip.py discover --frames-dir <frames> --sign-roi <x,y,w,h> --out-dir <disc_out> --compact",
        "colab_roto_command": "python3 scripts/colab_bridge.py run roto --mode ephemeral --gpu T4 --dry-run --compact -- --frames-dir <frames> --roi <x,y,w,h> --roto-backend sam2+matanyone --out-dir <roto_out>",
    }

    if args.frames_dir:
        from motion_track import discover_frames
        recs = discover_frames(args.frames_dir, fallback_fps=args.fps)
        vid_size = None
        if caps["cv2"]:
            import cv2
            im0 = cv2.imread(str(recs[0]["file"]), cv2.IMREAD_UNCHANGED)
            if im0 is not None:
                vid_size = [int(im0.shape[1]), int(im0.shape[0])]
        rep["frames"] = {
            "count": len(recs),
            "first_pts_ms": round(float(recs[0]["pts_ms"]), 3),
            "last_pts_ms": round(float(recs[-1]["pts_ms"]), 3),
            "video_size": vid_size,
        }

    if args.ass:
        doc = Document.read(args.ass)
        prx, pry = _doc_play_res(doc)
        line_filter = _parse_line_spec(args.lines)
        matched = []
        time_tag_lines = 0
        existing_clip_lines = 0
        matched_durations: list[float] = []
        for ln, ev in sorted(doc.events.items()):
            if ev.kind != "Dialogue":
                continue
            row = ev.data()
            if line_filter is not None and ln not in line_filter:
                continue
            if args.actor and row.get("Name", "").strip() != args.actor:
                continue
            if args.style and row.get("Style", "").strip() != args.style:
                continue
            txt = row.get("Text", "")
            has_t = bool(_TIME_TAG_RE.search(txt))
            clips = _extract_event_clip_info(txt)
            if has_t:
                time_tag_lines += 1
            if clips:
                existing_clip_lines += 1
            start_s = row.get("Start", "").strip()
            end_s = row.get("End", "").strip()
            matched_durations.append(max(0.0, float(timestamp_ms(end_s) - timestamp_ms(start_s))))
            matched.append({
                "line": ln,
                "start": start_s,
                "end": end_s,
                "style": row.get("Style", "").strip(),
                "actor": row.get("Name", "").strip(),
                "has_time_tags": has_t,
                "existing_clips": [c["kind"] for c in clips],
            })
        durs_sorted = sorted(matched_durations)
        median_dur_ms = round(durs_sorted[len(durs_sorted) // 2], 2) if durs_sorted else None
        rep["ass"] = {
            "path": str(Path(args.ass).resolve()),
            "sha256": doc.sha256,
            "play_res": [prx, pry],
            "matched_dialogue_count": len(matched),
            "median_duration_ms": median_dur_ms,
            "time_tag_hazard_count": time_tag_lines,
            "existing_clip_count": existing_clip_lines,
            "is_likely_fbf": _detect_is_fbf(matched_durations, args.fps),
            "events": matched[:24],
        }
    return rep, 0


def run_segment(
    *,
    frames_dir: str | Path,
    backend: str,
    roi: tuple[int, int, int, int] | None = None,
    sign_roi: tuple[int, int, int, int] | None = None,
    points: Sequence[tuple[float, float]] = (),
    neg_points: Sequence[tuple[float, float]] = (),
    target_rgb: tuple[int, int, int] | None = None,
    color_space: str = "lab",
    color_tol: float = 22.0,
    include_outline: bool = False,
    outline_px: int = 3,
    clean_plate: str | Path | None = None,
    ref_frame: int = 0,
    diff_thresh: float = 24.0,
    model_path: str | Path | None = None,
    arch: str = "auto",
    threshold: float = 0.5,
    input_size: int = 1024,
    masks_manifest: str | Path | None = None,
    masks_dir: str | Path | None = None,
    invert_mask: bool = False,
    morph_open: int = 0,
    morph_close: int = 0,
    fill_holes: bool = False,
    dilate_px: int = 0,
    erode_px: int = 0,
    temporal_window: int = 1,
    flow_temporal: bool = True,
    cut_iou: float = 0.05,
    track_cc: bool = False,
    cadence_dedup: bool = False,
    cadence_thresh: float = 2.5,
    depth_dir: str | Path | None = None,
    depth_convention: str = "auto",
    occlusion_gate: str = "off",
    depth_margin: float = 0.03,
    soft_bands: int = 1,
    min_area: float = 16.0,
    epsilon: float = 1.5,
    outside_epsilon: float | None = None,
    smooth_contour: float = 0.0,
    max_vertices: int = 240,
    p_scale: int = 1,
    vector_backend: str = "opencv",
    play_res: tuple[int, int] | None = None,
    fps: float = 24000.0 / 1001.0,
    save_masks_dir: str | Path | None = None,
    lineart_first: bool = False,
    clean_ref: str | Path | None = None,
    recess_px: float | None = None,
    colored_ink_weight: float = 0.65,
    gap_close_px: int = 2,
    emit_outline_ribbon: bool = False,
    ribbon_outer_px: float = 0.8,
    ribbon_inner_px: float = 1.1,
    ribbon_colors: int = 8,
    ribbon_blur: float = 0.55,
    ribbon_tile_px: int = 320,
    ribbon_layer: int = 6,
) -> dict[str, Any]:
    """Run Stage 2+3: object segmentation, cadence dedup, flow stabilization, depth gating & vectorization."""
    import tempfile
    cv2, np = _cv2_np()
    from motion_track import discover_frames

    backend = str(backend).lower()
    if backend not in ("grabcut", "color", "diff", "onnx", "isnetis", "birefnet", "masks"):
        raise ValueError(
            f"Unsupported backend {backend!r}; choose grabcut, color, diff, onnx, isnetis, birefnet, or masks"
        )

    records: list[dict[str, Any]] = []
    raw_masks: list[Any] = []
    raw_alphas: list[Any | None] = []
    imgs_bgr: list[Any] | None = None
    cadence_info: dict[str, Any] | None = None
    frame_to_unique_pos: list[int] | None = None

    uniq_idxs: list[int] | None = None

    if backend == "masks":
        mask_recs = _discover_mask_frames(
            masks_manifest=masks_manifest,
            masks_dir=masks_dir,
            frames_dir=frames_dir,
            fps=fps,
        )
        thresh_u8 = int(round(max(0.0, min(1.0, float(threshold))) * 255.0))
        for mr in mask_recs:
            img = cv2.imread(mr["mask_file"], cv2.IMREAD_UNCHANGED)
            if img is None:
                raise ValueError(f"Could not read mask PNG: {mr['mask_file']}")
            if img.ndim == 3:
                gray = img[:, :, 3] if img.shape[2] == 4 else cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY)
            else:
                gray = img
            alpha_gray = gray
            if mr.get("alpha_file"):
                a_img = cv2.imread(mr["alpha_file"], cv2.IMREAD_UNCHANGED)
                if a_img is not None:
                    if a_img.ndim == 3:
                        alpha_gray = a_img[:, :, 3] if a_img.shape[2] == 4 else cv2.cvtColor(a_img[:, :, :3], cv2.COLOR_BGR2GRAY)
                    else:
                        alpha_gray = a_img
            raw_alphas.append(alpha_gray.astype(np.uint8))
            raw_masks.append((gray >= thresh_u8).astype(np.uint8) * 255)
            records.append({
                "frame_index_0based": mr["frame_index_0based"],
                "pts_ms": mr["pts_ms"],
                "file": mr["frame_file"] or mr["mask_file"],
                "has_real_frame": bool(mr["frame_file"]),
            })
        if frames_dir is not None and (
            cadence_dedup or flow_temporal or occlusion_gate in ("flow", "auto")
            or lineart_first or emit_outline_ribbon
        ):
            if (lineart_first or emit_outline_ribbon) and any(not r.get("has_real_frame") for r in records):
                missing_idx = [r["frame_index_0based"] for r in records if not r.get("has_real_frame")]
                raise ValueError(
                    f"--lineart-first / --emit-outline-ribbon requires matching raw video frames in --frames-dir "
                    f"for every mask frame (never falls back to mask PNG); missing frame indices: {missing_idx[:10]}"
                )
            loaded_bgr = []
            for r in records:
                im = cv2.imread(str(r["file"]), cv2.IMREAD_COLOR)
                if im is not None:
                    loaded_bgr.append(im)
            if len(loaded_bgr) == len(records):
                imgs_bgr = loaded_bgr
            elif lineart_first or emit_outline_ribbon:
                raise ValueError(
                    "--lineart-first / --emit-outline-ribbon failed to decode one or more raw video frames in --frames-dir"
                )
        if cadence_dedup and imgs_bgr is not None and len(records) >= 2:
            uniq_idxs, frame_to_unique_pos, cadence_info = _detect_cadence_groups(
                imgs_bgr, roi=sign_roi or roi, diff_thresh=cadence_thresh
            )
            raw_masks = [raw_masks[uniq_idxs[u]].copy() for u in frame_to_unique_pos]
            raw_alphas = [
                (raw_alphas[uniq_idxs[u]].copy() if raw_alphas[uniq_idxs[u]] is not None else None)
                for u in frame_to_unique_pos
            ]
    else:
        records = discover_frames(frames_dir, fallback_fps=fps)
        imgs_bgr = []
        for rec in records:
            im = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
            if im is None:
                raise ValueError(f"Could not decode frame: {rec['file']}")
            imgs_bgr.append(im)

        active_records = records
        active_imgs = imgs_bgr
        active_ref = ref_frame
        if cadence_dedup and len(records) >= 2:
            uniq_idxs, frame_to_unique_pos, cadence_info = _detect_cadence_groups(
                imgs_bgr, roi=sign_roi or roi, diff_thresh=cadence_thresh
            )
            active_records = [records[idx] for idx in uniq_idxs]
            active_imgs = [imgs_bgr[idx] for idx in uniq_idxs]
            active_ref = frame_to_unique_pos[max(0, min(len(records) - 1, int(ref_frame)))]

        if backend == "grabcut":
            if roi is None:
                raise ValueError("backend=grabcut requires --roi x,y,w,h (or --proposals + --select)")
            uniq_masks = _segment_grabcut_sequence(
                active_records, roi, points=points, neg_points=neg_points,
                ref_frame=active_ref, imgs_bgr=active_imgs,
            )
            uniq_alphas = [None] * len(uniq_masks)
        elif backend == "color":
            uniq_masks = _segment_color_sequence(
                active_records, target_rgb=target_rgb, points=points, neg_points=neg_points,
                ref_frame=active_ref, roi=roi, color_space=color_space, color_tol=color_tol,
                include_outline=include_outline, outline_px=outline_px, imgs_bgr=active_imgs,
            )
            uniq_alphas = [None] * len(uniq_masks)
        elif backend == "diff":
            uniq_masks = _segment_diff_sequence(
                active_records, clean_plate=clean_plate, ref_frame=active_ref,
                diff_thresh=diff_thresh, roi=roi,
            )
            uniq_alphas = [None] * len(uniq_masks)
        elif backend in ("onnx", "isnetis", "birefnet"):
            if not model_path:
                raise ValueError(f"backend={backend} requires --model path/to/model.onnx")
            from object_clip_perception import get_onnx_session
            mpath = Path(model_path).resolve()
            if not mpath.is_file():
                raise FileNotFoundError(f"ONNX model not found: {mpath}")
            sess = get_onnx_session(mpath)
            eff_arch = (
                "birefnet" if backend == "birefnet"
                else ("isnetis" if (backend == "isnetis" and arch == "auto" and "birefnet" not in mpath.name.lower() and "toonout" not in mpath.name.lower())
                      else detect_model_arch(mpath, arch=arch, session=sess))
            )
            thresh_u8 = int(round(max(0.0, min(1.0, float(threshold))) * 255.0))
            uniq_masks = []
            uniq_alphas = []
            for im in active_imgs:
                al = segment_frame_onnx(
                    im, sess, arch=eff_arch, input_size=input_size,
                    threshold=threshold, return_soft=True, model_path=mpath,
                )
                uniq_alphas.append(al)
                uniq_masks.append((al >= thresh_u8).astype(np.uint8) * 255)

        if frame_to_unique_pos is not None:
            raw_masks = [uniq_masks[u].copy() for u in frame_to_unique_pos]
            raw_alphas = [(uniq_alphas[u].copy() if uniq_alphas[u] is not None else None) for u in frame_to_unique_pos]
        else:
            raw_masks = uniq_masks
            raw_alphas = uniq_alphas

    if not raw_masks:
        raise ValueError("No frames segmented")

    vid_h, vid_w = raw_masks[0].shape[:2]
    target_w, target_h = play_res if play_res is not None else (int(vid_w), int(vid_h))

    # Optional depth-order foreground gating setup
    depth_maps: dict[int, Any] = {}
    depth_higher_is_closer = True
    eff_gate = str(occlusion_gate or "off").lower()
    if depth_dir is not None:
        depth_maps, depth_higher_is_closer = _load_depth_maps_for_frames(
            depth_dir, records, depth_convention=depth_convention
        )
        if eff_gate == "off":
            eff_gate = "depth"

    # Stage 3a: invert + morphology + sign-ROI intersection + CC filtering.
    # When lineart_first is enabled, preserve the full-frame prior (before sign_roi clipping)
    # so large character cels spanning beyond sign_roi still score accurate interior overlap.
    proc_masks: list[Any] = []
    pre_sign_roi_masks: list[Any] | None = [] if (lineart_first and sign_roi is not None) else None
    proc_alphas: list[Any | None] = []
    prev_cc = None
    has_morph = any(int(v) > 0 for v in (morph_open, morph_close, dilate_px, erode_px))
    for m, al in zip(raw_masks, raw_alphas):
        cur = (255 - m) if invert_mask else m.copy()
        cur_al = ((255 - al) if invert_mask else al.copy()) if al is not None else None
        cur = _morph_mask(cur, open_k=morph_open, close_k=morph_close, dilate_px=dilate_px, erode_px=erode_px)
        if cur_al is not None and has_morph:
            cur_al = _morph_mask(cur_al, open_k=morph_open, close_k=morph_close, dilate_px=dilate_px, erode_px=erode_px)
        if fill_holes:
            cur = _fill_mask_holes(cur)
            if cur_al is not None:
                cur_al = np.where((cur > 127) & (cur_al < 127), 255, cur_al).astype(np.uint8)
        if pre_sign_roi_masks is not None:
            pre_sign_roi_masks.append(cur.copy())
        if sign_roi is not None:
            sx, sy, sw, sh = _clamp_roi(sign_roi, cur.shape[1], cur.shape[0])
            s_mask = np.zeros_like(cur)
            s_mask[sy:sy + sh, sx:sx + sw] = 255
            cur = cv2.bitwise_and(cur, s_mask)
            if cur_al is not None:
                cur_al = np.where(s_mask > 0, cur_al, 0).astype(np.uint8)
        cur = _filter_connected_components(
            cur,
            min_area=min_area,
            track_cc=track_cc,
            prev_mask=prev_cc,
            seed_points=points,
            seed_roi=roi or sign_roi,
        )
        if cur_al is not None:
            # Constrain soft alpha to a 4px halo around surviving connected components
            halo = cv2.dilate(cur, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)), iterations=1)
            cur_al = np.where(halo > 0, cur_al, 0).astype(np.uint8)
        if int((cur > 127).sum()) > 0:
            prev_cc = cur
        proc_masks.append(cur)
        proc_alphas.append(cur_al)

    # Stage 3b: flow-warped temporal smoothing (cut-aware).
    # When cadence_dedup is active, smooth on the unique cel sequence and re-expand so held
    # cel frames stay bit-identical (zero boiling on 2s/3s animation).
    if frame_to_unique_pos is not None and uniq_idxs is not None and int(temporal_window) > 1:
        uniq_proc_m = [proc_masks[idx] for idx in uniq_idxs]
        uniq_imgs = [imgs_bgr[idx] for idx in uniq_idxs] if imgs_bgr is not None else None
        uniq_proc_m = _temporal_smooth_masks(
            uniq_proc_m, window=temporal_window, cut_iou=cut_iou,
            frames_bgr=uniq_imgs, flow_warp=flow_temporal,
        )
        proc_masks = [uniq_proc_m[u].copy() for u in frame_to_unique_pos]
        if all(a is not None for a in proc_alphas):
            uniq_proc_a = [proc_alphas[idx] for idx in uniq_idxs]
            uniq_proc_a = _temporal_smooth_masks(
                uniq_proc_a, window=temporal_window, cut_iou=cut_iou,
                frames_bgr=uniq_imgs, flow_warp=flow_temporal,
            )
            proc_alphas = [uniq_proc_a[u].copy() for u in frame_to_unique_pos]
    else:
        proc_masks = _temporal_smooth_masks(
            proc_masks, window=temporal_window, cut_iou=cut_iou,
            frames_bgr=imgs_bgr, flow_warp=flow_temporal,
        )
        if all(a is not None for a in proc_alphas) and int(temporal_window) > 1:
            proc_alphas = _temporal_smooth_masks(
                proc_alphas, window=temporal_window, cut_iou=cut_iou,
                frames_bgr=imgs_bgr, flow_warp=flow_temporal,
            )

    # Optional persisted mask PNGs.
    save_dir = Path(save_masks_dir).resolve() if save_masks_dir else None
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)

    # Scale sign_roi into PlayRes space for adaptive Bezier precision
    scaled_sign_roi = None
    if sign_roi is not None:
        sx_r = float(target_w) / max(1.0, float(vid_w))
        sy_r = float(target_h) / max(1.0, float(vid_h))
        scaled_sign_roi = (sign_roi[0] * sx_r, sign_roi[1] * sy_r, sign_roi[2] * sx_r, sign_roi[3] * sy_r)

    # Stage 3c: Depth-order gating + optional Lineart-First C(s) lock + PlayRes scaling + adaptive vectorization.
    eff_recess_px = (1.0 if (lineart_first and recess_px is None) else float(recess_px or 0.0))
    clean_ref_bgr = None
    if clean_ref is not None:
        ref_img = cv2.imread(str(clean_ref), cv2.IMREAD_COLOR)
        if ref_img is None:
            raise FileNotFoundError(f"Could not read --clean-ref image: {clean_ref}")
        clean_ref_bgr = ref_img
    if (lineart_first or emit_outline_ribbon) and imgs_bgr is None:
        raise ValueError("--lineart-first / --emit-outline-ribbon requires readable video frames via --frames-dir")

    lineart_mod = None
    if lineart_first or emit_outline_ribbon or abs(eff_recess_px) > 1e-6:
        import object_clip_lineart as lineart_mod  # type: ignore[import-not-found]

    frames_out: list[dict[str, Any]] = []
    active_count = 0
    gated_bg_count = 0
    max_verts_seen = 0
    prev_scaled = None
    cached_vec_by_unique: dict[int, dict[str, Any]] = {}
    soft_n = max(1, min(3, int(soft_bands)))
    soft_band_thresholds = {2: (64, 178), 3: (64, 140, 216)}.get(soft_n, ())

    with tempfile.TemporaryDirectory(prefix="objclip_vec_") as td:
        td_p = Path(td)
        for idx_f, (rec, m, al) in enumerate(zip(records, proc_masks, proc_alphas)):
            fi = int(rec["frame_index_0based"])
            gate_info = None
            gated_bg = False
            if eff_gate != "off" and sign_roi is not None and int((m > 127).sum()) > 0:
                prev_im = imgs_bgr[idx_f - 1] if (imgs_bgr is not None and idx_f > 0) else None
                cur_im = imgs_bgr[idx_f] if (imgs_bgr is not None) else None
                gate_info = evaluate_depth_order_gate(
                    m,
                    sign_roi,
                    depth_map=depth_maps.get(fi),
                    prev_bgr=prev_im,
                    cur_bgr=cur_im,
                    depth_margin=depth_margin,
                    depth_higher_is_closer=depth_higher_is_closer,
                    gate_mode=eff_gate,
                )
                if not gate_info.get("is_foreground", True):
                    gated_bg = True
                    gated_bg_count += 1
                    m = np.zeros_like(m)
                    if al is not None:
                        al = np.zeros_like(al)

            # Optional Anime Lineart-First Single-Source C(s) lock + uniform recess + outline ribbon.
            lineart_unif = None
            ribbon_events: list[dict[str, Any]] | None = None
            uniq_key = frame_to_unique_pos[idx_f] if (frame_to_unique_pos is not None and not gated_bg) else None
            if lineart_mod is not None and int((m > 127).sum()) > 0:
                if uniq_key is not None and uniq_key in cached_vec_by_unique:
                    lineart_unif = cached_vec_by_unique[uniq_key].get("_lineart_uniformity")
                    ribbon_events = cached_vec_by_unique[uniq_key].get("_outline_ribbon_events")
                    if "_recessed_mask" in cached_vec_by_unique[uniq_key]:
                        m = cached_vec_by_unique[uniq_key]["_recessed_mask"]
                    if al is not None and lineart_first:
                        al = m.copy()
                else:
                    centerline_m = m
                    ridge_m = None
                    prior_for_lf = (
                        pre_sign_roi_masks[idx_f]
                        if (pre_sign_roi_masks is not None and idx_f < len(pre_sign_roi_masks))
                        else m
                    )
                    if lineart_first and imgs_bgr is not None:
                        ridge_m = lineart_mod.extract_lineart_ridge_map(
                            imgs_bgr[idx_f],
                            clean_ref_bgr=clean_ref_bgr,
                            colored_ink_weight=colored_ink_weight,
                        )
                        lf_res = lineart_mod.segment_cel_regions_lineart_first(
                            ridge_m,
                            prior_for_lf,
                            gap_close_px=gap_close_px,
                            min_region_px=max(12, int(min_area)),
                        )
                        centerline_m = lf_res["centerline_mask"]
                        lineart_unif = lineart_mod.evaluate_lineart_uniformity(
                            centerline_m, ridge_m, ridge_thresh=lf_res.get("ridge_thresh")
                        )
                        lineart_unif["lineart_fallback"] = bool(lf_res.get("lineart_fallback"))
                        lineart_unif["selected_regions"] = int(lf_res.get("selected_regions", 0))
                    if emit_outline_ribbon and imgs_bgr is not None:
                        ribbon_centerline = centerline_m
                        if sign_roi is not None:
                            sx, sy, sw, sh = _clamp_roi(sign_roi, centerline_m.shape[1], centerline_m.shape[0])
                            s_mask_r = np.zeros_like(centerline_m)
                            s_mask_r[sy:sy + sh, sx:sx + sw] = 255
                            ribbon_centerline = cv2.bitwise_and(centerline_m, s_mask_r)
                        ribbon_events = lineart_mod.build_single_source_outline_ribbon(
                            ribbon_centerline,
                            imgs_bgr[idx_f],
                            outer_px=ribbon_outer_px,
                            inner_px=ribbon_inner_px,
                            palette_k=ribbon_colors,
                            blur=ribbon_blur,
                            tile_px=ribbon_tile_px,
                            layer=ribbon_layer,
                            play_res=(target_w, target_h),
                            p_scale=p_scale,
                            ridge_map=ridge_m,
                        )
                    if abs(eff_recess_px) > 1e-6:
                        m = lineart_mod.derive_uniform_recessed_mask(
                            centerline_m, recess_px=eff_recess_px, supersample=2
                        )
                    else:
                        m = centerline_m
                    # Re-apply sign_roi after full-frame Lineart-First lock so large cels never leak outside sign_roi.
                    if sign_roi is not None and lineart_first:
                        sx, sy, sw, sh = _clamp_roi(sign_roi, m.shape[1], m.shape[0])
                        s_mask_f = np.zeros_like(m)
                        s_mask_f[sy:sy + sh, sx:sx + sw] = 255
                        m = cv2.bitwise_and(m, s_mask_f)
                    if al is not None and lineart_first:
                        al = m.copy()

            if target_w != m.shape[1] or target_h != m.shape[0]:
                interp = cv2.INTER_LINEAR if (target_w >= m.shape[1] and target_h >= m.shape[0]) else cv2.INTER_AREA
                scaled = cv2.resize(m, (target_w, target_h), interpolation=interp)
                scaled = (scaled >= 127).astype(np.uint8) * 255
                scaled_al = cv2.resize(al, (target_w, target_h), interpolation=interp) if al is not None else None
            else:
                scaled = m
                scaled_al = al

            iou_prev = _mask_iou(prev_scaled, scaled) if prev_scaled is not None else None
            prev_scaled = scaled
            area_px = int((scaled > 127).sum())

            mask_png_path = None
            if save_dir is not None:
                mp = save_dir / f"mask_{fi:06d}.png"
                cv2.imwrite(str(mp), scaled_al if scaled_al is not None else scaled)
                mask_png_path = str(mp)

            if uniq_key is not None and uniq_key in cached_vec_by_unique:
                vec = dict(cached_vec_by_unique[uniq_key])
            else:
                vec = _vectorize_mask_adaptive(
                    scaled,
                    epsilon=epsilon,
                    max_vertices=max_vertices,
                    p_scale=p_scale,
                    min_area=min_area,
                    vector_backend=vector_backend,
                    tmp_dir=td_p,
                    alpha_mask=scaled_al,
                    threshold=int(round(max(0.0, min(1.0, float(threshold))) * 255.0)),
                    sign_roi=scaled_sign_roi,
                    outside_epsilon=outside_epsilon,
                    smooth_contour=smooth_contour,
                )
                if soft_n > 1 and scaled_al is not None and vec.get("drawing"):
                    band_drawings: list[dict[str, Any]] = []
                    for bt in soft_band_thresholds:
                        b_vec = _vectorize_mask_adaptive(
                            (scaled_al >= bt).astype(np.uint8) * 255,
                            epsilon=epsilon,
                            max_vertices=max_vertices,
                            p_scale=p_scale,
                            min_area=min_area,
                            vector_backend=vector_backend,
                            tmp_dir=td_p,
                            alpha_mask=scaled_al,
                            threshold=bt,
                            sign_roi=scaled_sign_roi,
                            outside_epsilon=outside_epsilon,
                        )
                        band_drawings.append({"threshold_u8": bt, "drawing": b_vec.get("drawing", "")})
                    vec["soft_band_drawings"] = band_drawings
                if uniq_key is not None:
                    cache_entry = dict(vec)
                    if lineart_unif is not None:
                        cache_entry["_lineart_uniformity"] = lineart_unif
                    if ribbon_events is not None:
                        cache_entry["_outline_ribbon_events"] = ribbon_events
                    if lineart_mod is not None:
                        cache_entry["_recessed_mask"] = m
                    cached_vec_by_unique[uniq_key] = cache_entry

            drawing = vec.get("drawing", "")
            if drawing:
                active_count += 1
            v_cnt = int(vec.get("vertex_count", 0))
            max_verts_seen = max(max_verts_seen, v_cnt)

            entry: dict[str, Any] = {
                "frame_index_0based": fi,
                "pts_ms": round(float(rec["pts_ms"]), 3),
                "frame_file": str(rec["file"]),
                "mask_png": mask_png_path,
                "active": bool(drawing),
                "area_px": area_px,
                "iou_prev": round(iou_prev, 4) if iou_prev is not None else None,
                "contour_count": int(vec.get("contour_count", 0)),
                "hole_count": int(vec.get("hole_count", 0)),
                "vertex_count": v_cnt,
                "epsilon_used": vec.get("epsilon_used", float(epsilon)),
                "bbox": vec.get("bbox"),
                "drawing": drawing,
            }
            if gated_bg or gate_info is not None:
                entry["gated_by_depth_order"] = bool(gated_bg)
                entry["depth_gate"] = gate_info
            if vec.get("soft_band_drawings"):
                entry["soft_band_drawings"] = vec["soft_band_drawings"]
            if lineart_unif is not None:
                entry["lineart_uniformity"] = lineart_unif
            if ribbon_events:
                entry["outline_ribbon_events"] = ribbon_events
            frames_out.append(entry)

    q_gate = evaluate_subject_quality_gate(
        frames_out,
        [int(target_w), int(target_h)],
        max_vertices=max_vertices,
        vector_backend=vector_backend,
        sign_roi=scaled_sign_roi,
    )

    return {
        "schema": "ass-studio.object-clip-masks.v1",
        "backend": backend,
        "frames_dir": str(Path(frames_dir).resolve()),
        "video_size": [int(vid_w), int(vid_h)],
        "play_res": [int(target_w), int(target_h)],
        "p_scale": int(p_scale),
        "fps": float(fps),
        "roi": list(roi) if roi is not None else None,
        "sign_roi": list(sign_roi) if sign_roi is not None else None,
        "cadence": cadence_info,
        "depth_order_gate": {
            "mode": eff_gate,
            "gated_background_count": gated_bg_count,
        },
        "quality_gate": q_gate,
        "params": {
            "invert_mask": bool(invert_mask),
            "morph_open": int(morph_open),
            "morph_close": int(morph_close),
            "fill_holes": bool(fill_holes),
            "dilate_px": int(dilate_px),
            "erode_px": int(erode_px),
            "temporal_window": int(temporal_window),
            "flow_temporal": bool(flow_temporal),
            "track_cc": bool(track_cc),
            "cadence_dedup": bool(cadence_dedup),
            "soft_bands": int(soft_n),
            "min_area": float(min_area),
            "epsilon": float(epsilon),
            "outside_epsilon": outside_epsilon,
            "smooth_contour": float(smooth_contour),
            "max_vertices": int(max_vertices),
            "vector_backend": vector_backend,
            "include_outline": bool(include_outline),
            "outline_px": int(outline_px),
            "lineart_first": bool(lineart_first),
            "recess_px": round(eff_recess_px, 3),
            "colored_ink_weight": float(colored_ink_weight),
            "gap_close_px": int(gap_close_px),
            "emit_outline_ribbon": bool(emit_outline_ribbon),
        },
        "frame_count": len(frames_out),
        "active_frame_count": active_count,
        "max_vertex_count": max_verts_seen,
        "frames": frames_out,
    }


def _coalesce_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge contiguous spans sharing identical drawing/soft_bands values."""
    if not spans:
        return []
    out = [dict(spans[0])]
    for sp in spans[1:]:
        prev = out[-1]
        if (
            prev["drawing"] == sp["drawing"]
            and prev.get("soft_band_drawings") == sp.get("soft_band_drawings")
            and prev.get("outline_ribbon_events") == sp.get("outline_ribbon_events")
            and abs(float(prev["end_ms"]) - float(sp["start_ms"])) <= 15.0
        ):
            prev["end_ms"] = sp["end_ms"]
        else:
            out.append(dict(sp))
    return out


def _snap_cs_ms(ms: float) -> float:
    """Snap milliseconds to nearest ASS 10ms centisecond boundary."""
    return max(0.0, round(float(ms) / 10.0) * 10.0)


_ALPHA_TAG_RE = re.compile(r"\\(alpha|[1-4]a)&H([0-9A-Fa-f]{1,2})&")


def _inject_band_alpha(text: str, alpha_hex: str) -> str:
    """Compose band opacity (`alpha_hex` in ASS inverse convention) into an ASS event's leading override block.

    Preserves per-channel alpha tags (e.g. `\\3a&HFF&` stays invisible) and prevents a pre-existing
    `\\alpha&H00&` inside the leading block from overriding the soft-band alpha.
    """
    band_a = max(0, min(255, int(alpha_hex, 16)))
    band_opacity = 1.0 - (band_a / 255.0)
    tag = f"\\alpha&H{band_a:02X}&"
    if not text.startswith("{") or "}" not in text:
        return "{" + tag + "}" + text
    end_idx = text.find("}")
    block = text[1:end_idx]
    rest = text[end_idx:]

    has_global_alpha = False

    def _scale_tag(m: re.Match[str]) -> str:
        nonlocal has_global_alpha
        kind = m.group(1)
        orig_a = max(0, min(255, int(m.group(2), 16)))
        if kind == "alpha":
            has_global_alpha = True
        orig_op = 1.0 - (orig_a / 255.0)
        new_a = max(0, min(255, int(round((1.0 - orig_op * band_opacity) * 255.0))))
        return f"\\{kind}&H{new_a:02X}&"

    scaled_block = _ALPHA_TAG_RE.sub(_scale_tag, block)
    if not has_global_alpha:
        # Insert base \alpha before any channel-specific \[1-4]a tag so e.g. \3a&HFF& stays intact
        m_chan = re.search(r"\\[1-4]a&H[0-9A-Fa-f]{1,2}&", scaled_block)
        if m_chan is not None:
            pos = m_chan.start()
            scaled_block = scaled_block[:pos] + tag + scaled_block[pos:]
        else:
            scaled_block = scaled_block + tag
    return "{" + scaled_block + rest


def _combine_clip_drawing(
    existing_clip: dict[str, Any],
    new_drawing: str,
    *,
    mode: str,
    on_existing: str,
    p_scale: int,
) -> tuple[str, str]:
    """Combine existing `\\clip`/`\\iclip` with `new_drawing` using `shape_ops.boolean`."""
    from shape_ops import boolean_op

    old_d, old_scale = _clip_body_to_drawing(existing_clip["body"], target_p_scale=p_scale)
    if old_scale != p_scale:
        # Scale old drawing coordinates into `p_scale` space by ratio 2^(p_scale - old_scale).
        ratio = float(1 << (p_scale - 1)) / float(1 << (old_scale - 1))
        toks = old_d.split()
        scaled_toks = []
        for t in toks:
            if _DRAW_CMD_RE.fullmatch(t):
                scaled_toks.append(t)
            else:
                v = float(t) * ratio
                iv = int(round(v))
                scaled_toks.append(str(iv) if abs(v - iv) < 1e-6 else f"{v:.2f}".rstrip("0").rstrip("."))
        old_d = " ".join(scaled_toks)

    existing_kind = str(existing_clip["kind"]).lower()
    new_mode = str(mode).lower()
    arg_a, arg_b = old_d, new_drawing

    # Truth table in terms of visible region V:
    #   clip(A)  -> V = A
    #   iclip(A) -> V = ~A
    if on_existing == "intersect":
        # V_out = V_old ∩ V_new
        if existing_kind == "clip" and new_mode == "clip":
            op, out_kind = "intersection", "clip"
        elif existing_kind == "clip" and new_mode == "iclip":
            op, out_kind = "difference", "clip"  # A - B
        elif existing_kind == "iclip" and new_mode == "clip":
            op, out_kind = "difference", "clip"  # B - A
            arg_a, arg_b = new_drawing, old_d
        else:  # iclip A ∩ iclip B => ~(A ∪ B)
            op, out_kind = "union", "iclip"
    elif on_existing == "difference":
        # Subtract new object mask B from existing visible region: V_out = V_old - B
        if existing_kind == "clip":
            op, out_kind = "difference", "clip"  # A - B
        else:  # (~A) - B = ~(A ∪ B)
            op, out_kind = "union", "iclip"
    else:
        raise ValueError(f"Unsupported --on-existing-clip {on_existing!r}")

    res = boolean_op(arg_a, arg_b, op=op, p_scale=p_scale, precision=0, fallback_raster=True, backend="auto")
    combined = res.get("drawing", "")
    return out_kind, combined


def _format_clip_tag(kind: str, drawing: str, p_scale: int) -> str:
    if not drawing:
        return ""
    if int(p_scale) > 1:
        return f"\\{kind}({int(p_scale)},{drawing})"
    return f"\\{kind}({drawing})"


def _format_event_line(prefix: str, fields: tuple[str, ...], row: dict[str, Any], nl: str) -> str:
    return prefix + ",".join(str(row[f]) for f in fields) + nl


def _wrap_fold_if_requested(
    doc: Document,
    generated_lines: list[str],
    *,
    fold: bool,
    fold_title: str,
    collapsed: bool,
    default_style: str,
    newline: str,
) -> tuple[bytes, str]:
    """Append generated lines into `doc`, optionally wrapped in an Aegisub `04_CLIP` fold."""
    if not fold:
        # Insert generated lines right after last event line (or end of [Events]).
        out_lines = list(doc.lines)
        insert_at = max(doc.events.keys()) if doc.events else len(out_lines)
        # Ensure previous line ends with newline before inserting.
        if insert_at > 0 and not ending(out_lines[insert_at - 1]):
            out_lines[insert_at - 1] += newline
        for idx, gl in enumerate(generated_lines):
            out_lines.insert(insert_at + idx, gl if ending(gl) else gl + newline)
        return doc.serialize(out_lines), "none"

    try:
        import ass_organize  # type: ignore[import-not-found]
        raw_bytes = ass_organize.append_folded_block_to_doc(
            doc,
            generated_lines,
            fold_name=fold_title,
            group_key=_GROUP_KEY_CLIP,
            collapsed=collapsed,
            style=default_style,
        )
        return raw_bytes, "aegisub_extradata"
    except ImportError:
        # Comment-only fallback when Track 3 `ass_organize.py` is not present.
        out_lines = list(doc.lines)
        insert_at = max(doc.events.keys()) if doc.events else len(out_lines)
        if insert_at > 0 and not ending(out_lines[insert_at - 1]):
            out_lines[insert_at - 1] += newline
        open_ln = f"Comment: 0,0:00:00.00,0:00:00.00,{default_style},FOLD:{_GROUP_KEY_CLIP},0,0,0,,{fold_title}{newline}"
        close_ln = f"Comment: 0,0:00:00.00,0:00:00.00,{default_style},FOLD:{_GROUP_KEY_CLIP},0,0,0,,[END] {fold_title}{newline}"
        block = [open_ln] + [gl if ending(gl) else gl + newline for gl in generated_lines] + [close_ln]
        for idx, bl in enumerate(block):
            out_lines.insert(insert_at + idx, bl)
        return doc.serialize(out_lines), "comment_only_fallback"


def apply_object_clip(
    ass_path: str | Path,
    masks_data: dict[str, Any],
    output_path: str | Path,
    *,
    mode: str = "iclip",
    apply_mode: str = "auto",
    lines: set[int] | None = None,
    actor_filter: str | None = None,
    style_filter: str | None = None,
    slug: str | None = None,
    actor: str | None = None,
    backup_actor: str | None = None,
    preserve_role: bool = False,
    keep_source: bool = True,
    on_existing_clip: str = "error",
    soft_bands: int = 1,
    p_scale: int | None = None,
    fps: float | None = None,
    pts_tol_ms: float = 25.0,
    coalesce: bool = True,
    allow_time_tags: bool = False,
    fold: bool = False,
    fold_title: str | None = None,
    fold_expanded: bool = False,
    emit_outline_ribbon: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Stage 4: non-destructively inject FBF `\\clip`/`\\iclip` into a candidate `.ass`."""
    ass_p = Path(ass_path).resolve()
    out_p = Path(output_path).resolve()
    _ensure_no_overwrite(out_p, [ass_p], force=force)

    mode = str(mode).lower()
    if mode not in ("clip", "iclip"):
        raise ValueError(f"--mode must be 'clip' or 'iclip', got {mode!r}")
    apply_mode = str(apply_mode).lower()
    if apply_mode not in ("auto", "split", "existing-fbf"):
        raise ValueError(f"--apply-mode must be auto|split|existing-fbf, got {apply_mode!r}")
    if on_existing_clip not in ("error", "replace", "intersect", "difference"):
        raise ValueError(f"--on-existing-clip must be error|replace|intersect|difference, got {on_existing_clip!r}")

    doc = Document.read(ass_p)
    doc_prx, doc_pry = _doc_play_res(doc)
    mask_pr = masks_data.get("play_res")
    if mask_pr and (int(mask_pr[0]) != doc_prx or int(mask_pr[1]) != doc_pry):
        raise ValueError(
            f"Mask PlayRes {mask_pr[0]}x{mask_pr[1]} != ASS PlayRes {doc_prx}x{doc_pry}. "
            f"Re-run segment with --play-res {doc_prx}x{doc_pry}."
        )

    eff_p_scale = int(p_scale if p_scale is not None else masks_data.get("p_scale", 1))
    mask_p_scale = int(masks_data.get("p_scale", 1))
    if eff_p_scale != mask_p_scale:
        raise ValueError(
            f"Mask p_scale={mask_p_scale} != requested --p-scale={eff_p_scale}. Re-run segment with --p-scale {eff_p_scale}."
        )

    eff_fps = float(fps if fps is not None else masks_data.get("fps", 24000.0 / 1001.0))
    frame_ms = 1000.0 / max(1e-6, eff_fps)
    mask_frames = list(masks_data.get("frames", []))
    if not mask_frames:
        raise ValueError("masks JSON contains no frames")
    mask_frames.sort(key=lambda r: float(r["pts_ms"]))

    eff_slug = _sanitize_slug(slug or "object", "object")
    eff_actor = actor if actor is not None else _parse_actor_label("CLIP", eff_slug, "mask")
    eff_backup_actor = backup_actor if backup_actor is not None else _parse_actor_label("SRC", eff_slug)
    if "," in eff_actor or "\n" in eff_actor:
        raise ValueError(f"Actor label must not contain commas/newlines: {eff_actor!r}")

    def _resolve_event_actors(src_actor_name: str) -> tuple[str, str]:
        if not preserve_role:
            return eff_actor, eff_backup_actor
        role = _extract_actor_role(src_actor_name)
        ev_actor = actor if actor is not None else _parse_actor_label("CLIP", eff_slug, role or "mask")
        ev_backup = backup_actor if backup_actor is not None else _parse_actor_label("SRC", eff_slug, role)
        return ev_actor, ev_backup

    target_events = []
    for ln, ev in sorted(doc.events.items()):
        if ev.kind != "Dialogue":
            continue
        row = ev.data()
        if lines is not None and ln not in lines:
            continue
        if actor_filter is not None and row.get("Name", "").strip() != actor_filter:
            continue
        if style_filter is not None and row.get("Style", "").strip() != style_filter:
            continue
        target_events.append(ev)

    if not target_events:
        raise ValueError("No Dialogue events matched the selection filters")

    newline = target_events[0].newline or "\n"
    default_style = target_events[0].data().get("Style", "Default").strip() or "Default"

    warnings: list[str] = []
    if apply_mode == "existing-fbf":
        is_existing_fbf = True
    elif apply_mode == "split":
        is_existing_fbf = False
    else:
        target_durations = [
            max(0.0, float(timestamp_ms(e.data()["End"]) - timestamp_ms(e.data()["Start"])))
            for e in target_events
        ]
        is_existing_fbf = _detect_is_fbf(target_durations, eff_fps)
    out_lines = list(doc.lines)
    removed_line_nos: set[int] = set()
    generated_lines: list[str] = []
    modified_existing_count = 0
    split_source_count = 0
    coalesced_removed = 0
    unmatched_fbf = 0
    kept_backup_count = 0
    soft_band_layers_emitted = 0
    req_soft_bands = max(1, min(3, int(soft_bands)))

    def _nearest_frame(mid_ms: float) -> dict[str, Any] | None:
        best = None
        best_d = 1e18
        for fr in mask_frames:
            d = abs(float(fr["pts_ms"]) - mid_ms)
            if d < best_d:
                best_d = d
                best = fr
        return best if (best is not None and best_d <= float(pts_tol_ms)) else None

    def _apply_to_text(orig_text: str, drawing: str) -> tuple[str, bool]:
        if not drawing:
            return orig_text, False
        clips = _extract_event_clip_info(orig_text)
        if not clips:
            return _inject_clip_tag(orig_text, _format_clip_tag(mode, drawing, eff_p_scale)), True
        if on_existing_clip == "error":
            raise ValueError(
                "Target line already contains a \\clip/\\iclip tag. "
                "Specify --on-existing-clip replace|intersect|difference."
            )
        if on_existing_clip == "replace":
            stripped = _strip_clip_tags_from_text(orig_text)
            return _inject_clip_tag(stripped, _format_clip_tag(mode, drawing, eff_p_scale)), True
        out_kind, combined = _combine_clip_drawing(
            clips[-1], drawing, mode=mode, on_existing=on_existing_clip, p_scale=eff_p_scale
        )
        stripped = _strip_clip_tags_from_text(orig_text)
        if not combined:
            if out_kind == "clip":
                return _inject_clip_tag(stripped, "\\clip(-10,-10,-9,-9)"), True
            return stripped, False
        return _inject_clip_tag(stripped, _format_clip_tag(out_kind, combined, eff_p_scale)), True

    def _expand_soft_band_rows(
        base_row: dict[str, Any],
        orig_text: str,
        primary_drawing: str,
        band_drawings: Sequence[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        """Emit multi-band feathered `\\iclip` layers bottom-to-top using exact Porter-Duff stacking.

        For nested masks `B_inner ⊂ ... ⊂ B_outer` (high -> low alpha threshold):
        - 2 bands: emit `[B_inner @ \\alpha&H80& (50%), B_outer @ \\alpha&H00& (100%)]`
          -> visible opacity: 0% inside B_inner, 50% in feather ring, 100% outside B_outer.
        - 3 bands: emit `[B_high @ \\alpha&HAA& (33%), B_mid @ \\alpha&H80& (50%), B_low @ \\alpha&H00& (100%)]`
          -> visible opacity: 0% inside B_high, 33% in inner ring, 67% (`1 - 0.67*0.5`) in outer ring, 100% outside B_low.
        """
        nonlocal soft_band_layers_emitted
        if mode != "iclip" or req_soft_bands <= 1 or not band_drawings or len(band_drawings) < 2:
            r = dict(base_row)
            r["Text"], _ = _apply_to_text(orig_text, primary_drawing)
            return [r]
        valid_bands = [b for b in band_drawings if str(b.get("drawing") or "").strip()]
        if len(valid_bands) < 2:
            r = dict(base_row)
            r["Text"], _ = _apply_to_text(orig_text, primary_drawing)
            return [r]
        # Order innermost core (highest threshold) -> outermost silhouette (lowest threshold)
        ordered_all = sorted(
            valid_bands,
            key=lambda b: float(b.get("threshold_u8", 127)),
            reverse=True,
        )
        if req_soft_bands == 2 and len(ordered_all) > 2:
            ordered_bands = [ordered_all[0], ordered_all[-1]]
        else:
            ordered_bands = ordered_all[:req_soft_bands]
        # Exact Porter-Duff stacked alpha ramp (bottom -> top)
        alpha_ramp = ("80", "00") if len(ordered_bands) == 2 else ("AA", "80", "00")
        rows_out: list[dict[str, Any]] = []
        for idx_b, band in enumerate(ordered_bands):
            b_draw = str(band["drawing"]).strip()
            txt_clipped, _ = _apply_to_text(orig_text, b_draw)
            a_hex = alpha_ramp[min(idx_b, len(alpha_ramp) - 1)]
            if a_hex != "00":
                txt_clipped = _inject_band_alpha(txt_clipped, a_hex)
            br = dict(base_row)
            br["Text"] = txt_clipped
            rows_out.append(br)
        soft_band_layers_emitted += len(rows_out)
        return rows_out

    ribbon_actor = _parse_actor_label("CLIP", eff_slug, "ribbon")
    emitted_ribbon_spans: set[tuple[str, str]] = set()
    ribbon_event_count = 0

    def _emit_ribbon_lines_for_span(
        s_str: str,
        e_str: str,
        ref_ev: Any,
        ribbon_specs: list[dict[str, Any]] | None,
        sink: list[str] | None = None,
    ) -> None:
        nonlocal ribbon_event_count
        if not emit_outline_ribbon or not ribbon_specs:
            return
        span_key = (s_str, e_str)
        if span_key in emitted_ribbon_spans:
            return
        emitted_ribbon_spans.add(span_key)
        target_list = sink if sink is not None else generated_lines
        base_r = ref_ev.data()
        for spec in ribbon_specs:
            rr = dict(base_r)
            rr["Layer"] = str(int(spec.get("layer", 6)))
            rr["Start"] = s_str
            rr["End"] = e_str
            rr["Name"] = ribbon_actor
            rr["MarginL"] = "0"
            rr["MarginR"] = "0"
            rr["MarginV"] = "0"
            rr["Effect"] = ""
            rr["Text"] = str(spec["text"])
            target_list.append(_format_event_line(ref_ev.prefix, ref_ev.fields, rr, ref_ev.newline or newline))
            ribbon_event_count += 1

    if is_existing_fbf:
        # Map 1-based line number -> list of replacement lines (supports multi-band expansion in-place)
        fbf_replacements: dict[int, list[str]] = {}
        mode_b_ribbon_lines: list[str] = []
        for ev in target_events:
            row = ev.data()
            t0 = float(timestamp_ms(row["Start"]))
            t1 = float(timestamp_ms(row["End"]))
            mid = 0.5 * (t0 + t1)
            fr = _nearest_frame(mid)
            if fr is None:
                unmatched_fbf += 1
                continue
            drawing = str(fr.get("drawing") or "").strip()
            sb = fr.get("soft_band_drawings")
            has_soft = bool(
                mode == "iclip"
                and req_soft_bands > 1
                and isinstance(sb, list)
                and sum(1 for b in sb if str(b.get("drawing") or "").strip()) >= 2
            )
            if has_soft:
                base_row = dict(row)
                if actor is not None or preserve_role:
                    ev_actor, _ = _resolve_event_actors(row.get("Name", ""))
                    base_row["Name"] = ev_actor
                emitted_rows = _expand_soft_band_rows(base_row, row["Text"], drawing, sb)
                fbf_replacements[ev.line] = [
                    _format_event_line(ev.prefix, ev.fields, er, ev.newline or newline)
                    for er in emitted_rows
                ]
                modified_existing_count += 1
            else:
                new_text, changed = _apply_to_text(row["Text"], drawing)
                if changed:
                    row["Text"] = new_text
                    if actor is not None or preserve_role:
                        ev_actor, _ = _resolve_event_actors(row.get("Name", ""))
                        row["Name"] = ev_actor
                    fbf_replacements[ev.line] = [
                        _format_event_line(ev.prefix, ev.fields, row, ev.newline or newline)
                    ]
                    modified_existing_count += 1
            if emit_outline_ribbon and fr.get("outline_ribbon_events"):
                _emit_ribbon_lines_for_span(
                    row["Start"], row["End"], ev, fr.get("outline_ribbon_events"), sink=mode_b_ribbon_lines
                )
        if fold:
            for ev in target_events:
                if ev.line in fbf_replacements:
                    generated_lines.extend(fbf_replacements[ev.line])
                else:
                    generated_lines.append(out_lines[ev.line - 1])
                removed_line_nos.add(ev.line)
            if mode_b_ribbon_lines:
                generated_lines.extend(mode_b_ribbon_lines)
        else:
            if fbf_replacements:
                rebuilt_lines: list[str] = []
                for idx_ln, ln_txt in enumerate(out_lines, 1):
                    if idx_ln in fbf_replacements:
                        rebuilt_lines.extend(fbf_replacements[idx_ln])
                    else:
                        rebuilt_lines.append(ln_txt)
                out_lines = rebuilt_lines
            if mode_b_ribbon_lines:
                generated_lines.extend(mode_b_ribbon_lines)
    else:
        # Mode A: split static sign line(s) across 10ms centisecond-snapped CFR midpoints.
        for ev in target_events:
            row = ev.data()
            orig_text = row["Text"]
            if _TIME_TAG_RE.search(orig_text):
                msg = (
                    f"Line {ev.line} contains time-relative tags (\\fad/\\fade/\\t/\\move/\\k) which restart "
                    "on every FBF split cue. Bake with motion_studio.py fbf-bake first or pass --allow-time-tags."
                )
                if not allow_time_tags:
                    raise ValueError(msg)
                warnings.append(msg)

            t0 = float(timestamp_ms(row["Start"]))
            t1 = float(timestamp_ms(row["End"]))
            if t1 <= t0:
                raise ValueError(f"Line {ev.line} has non-positive duration ({row['Start']} -> {row['End']})")

            overlapping = [
                fr for fr in mask_frames
                if (float(fr["pts_ms"]) + 0.5 * frame_ms) > t0 and (float(fr["pts_ms"]) - 0.5 * frame_ms) < t1
            ]
            if not overlapping:
                warnings.append(f"Line {ev.line} has no overlapping mask frames; left unchanged.")
                continue

            raw_spans: list[dict[str, Any]] = []
            first_start = _snap_cs_ms(max(t0, float(overlapping[0]["pts_ms"]) - 0.5 * frame_ms))
            if first_start - t0 >= 10.0:
                raw_spans.append({"start_ms": t0, "end_ms": first_start, "drawing": "", "soft_band_drawings": None})

            for i, fr in enumerate(overlapping):
                pts = float(fr["pts_ms"])
                s_raw = max(t0, pts - 0.5 * frame_ms) if i == 0 else max(t0, 0.5 * (float(overlapping[i - 1]["pts_ms"]) + pts))
                e_raw = min(t1, pts + 0.5 * frame_ms) if i + 1 == len(overlapping) else min(t1, 0.5 * (pts + float(overlapping[i + 1]["pts_ms"])))
                s_ms = _snap_cs_ms(s_raw)
                e_ms = _snap_cs_ms(e_raw)
                if e_ms - s_ms < 10.0:
                    continue
                raw_spans.append({
                    "start_ms": s_ms,
                    "end_ms": e_ms,
                    "drawing": str(fr.get("drawing") or "").strip(),
                    "soft_band_drawings": fr.get("soft_band_drawings"),
                    "outline_ribbon_events": fr.get("outline_ribbon_events"),
                })

            last_end = _snap_cs_ms(min(t1, float(overlapping[-1]["pts_ms"]) + 0.5 * frame_ms))
            if t1 - last_end >= 10.0:
                raw_spans.append({"start_ms": last_end, "end_ms": t1, "drawing": "", "soft_band_drawings": None})

            if coalesce:
                spans = _coalesce_spans(raw_spans)
                coalesced_removed += len(raw_spans) - len(spans)
            else:
                spans = raw_spans

            ev_actor, ev_backup = _resolve_event_actors(row.get("Name", ""))
            if keep_source:
                bk_row = dict(row)
                bk_row["Name"] = ev_backup
                bk_prefix = ev.prefix.replace("Dialogue:", "Comment:", 1)
                generated_lines.append(_format_event_line(bk_prefix, ev.fields, bk_row, ev.newline or newline))
                kept_backup_count += 1

            removed_line_nos.add(ev.line)
            split_source_count += 1
            for sp in spans:
                s_str = format_ass_time(sp["start_ms"])
                e_str = format_ass_time(sp["end_ms"])
                if timestamp_ms(e_str) <= timestamp_ms(s_str):
                    continue
                new_row = dict(row)
                new_row["Start"] = s_str
                new_row["End"] = e_str
                new_row["Name"] = ev_actor
                emitted_rows = _expand_soft_band_rows(
                    new_row, orig_text, sp["drawing"], sp.get("soft_band_drawings")
                )
                for er in emitted_rows:
                    generated_lines.append(_format_event_line(ev.prefix, ev.fields, er, ev.newline or newline))
                if emit_outline_ribbon and sp.get("outline_ribbon_events"):
                    _emit_ribbon_lines_for_span(s_str, e_str, ev, sp.get("outline_ribbon_events"))

    fold_mode = "none"
    if generated_lines:
        kept_lines = [ln for idx, ln in enumerate(out_lines, 1) if idx not in removed_line_nos]
        doc_clean = Document(doc.serialize(kept_lines), encoding=doc.encoding)
        title = fold_title or f"[04 | CLIP] {eff_slug}"
        raw_out, fold_mode = _wrap_fold_if_requested(
            doc_clean,
            generated_lines,
            fold=fold,
            fold_title=title,
            collapsed=not fold_expanded,
            default_style=default_style,
            newline=newline,
        )
    else:
        raw_out = doc.serialize(out_lines)

    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(raw_out)

    return {
        "schema": "ass-studio.object-clip-apply.v1",
        "source_ass": str(ass_p),
        "source_sha256": doc.sha256,
        "output_ass": str(out_p),
        "mode": mode,
        "actor": eff_actor,
        "backup_actor": eff_backup_actor if keep_source else None,
        "preserve_role": bool(preserve_role),
        "is_existing_fbf": is_existing_fbf,
        "split_source_count": split_source_count,
        "modified_existing_count": modified_existing_count,
        "kept_backup_count": kept_backup_count,
        "generated_event_count": len(generated_lines),
        "ribbon_event_count": ribbon_event_count,
        "soft_band_layers_emitted": soft_band_layers_emitted,
        "coalesced_removed": coalesced_removed,
        "unmatched_fbf_count": unmatched_fbf,
        "fold_mode": fold_mode,
        "warnings": warnings,
    }


def _select_qa_frames(frames: list[dict[str, Any]], explicit: Sequence[int] | None, max_panels: int) -> list[int]:
    """Select critical frames: first active, peak area, worst IoU jump, last active."""
    if not frames:
        return []
    if explicit:
        valid = [i for i in explicit if 0 <= i < len(frames)]
        if valid:
            return sorted(set(valid))[:max_panels]
    chosen: list[int] = []
    active_idxs = [i for i, f in enumerate(frames) if f.get("active")]
    if active_idxs:
        chosen.append(active_idxs[0])
        chosen.append(active_idxs[-1])
        peak = max(active_idxs, key=lambda i: int(frames[i].get("area_px", 0)))
        chosen.append(peak)
        iou_candidates = [i for i in active_idxs if frames[i].get("iou_prev") is not None]
        if iou_candidates:
            worst = min(iou_candidates, key=lambda i: float(frames[i]["iou_prev"]))
            chosen.append(worst)
    else:
        chosen.extend([0, len(frames) - 1])
    # Deduplicate preserving order, pad evenly if space allows.
    uniq = list(dict.fromkeys(chosen))
    if len(uniq) < max_panels and len(frames) > len(uniq):
        step = max(1, len(frames) // max_panels)
        for i in range(0, len(frames), step):
            if i not in uniq:
                uniq.append(i)
            if len(uniq) >= max_panels:
                break
    return sorted(uniq[:max_panels])


def run_qa(
    masks_data: dict[str, Any],
    out_dir: str | Path,
    *,
    frames_dir: str | Path | None = None,
    explicit_frames: Sequence[int] | None = None,
    max_sheet_panels: int = 8,
    max_vertices: int | None = None,
    contour_color: tuple[int, int, int] = (0, 255, 160),
    tint_alpha: float = 0.32,
    force: bool = False,
) -> dict[str, Any]:
    """Stage 5: quantitative Subject Quality Gate metrics + clean header-strip overlay PNGs & contact sheet."""
    cv2, np = _cv2_np()
    from shape_ops import drawing_to_polygons

    out_p = Path(out_dir).resolve()
    if out_p.exists() and any(out_p.iterdir()) and not force:
        raise ValueError(f"QA output dir not empty: {out_p} (pass --force to overwrite)")
    out_p.mkdir(parents=True, exist_ok=True)

    frames = list(masks_data.get("frames", []))
    if not frames:
        raise ValueError("masks JSON contains no frames")
    prx, pry = [int(v) for v in masks_data.get("play_res", [1920, 1080])]
    p_scale = int(masks_data.get("p_scale", 1))
    eff_max_verts = int(
        max_vertices
        if max_vertices is not None
        else (masks_data.get("params") or {}).get("max_vertices", 240)
    )

    vb_used = str((masks_data.get("params") or {}).get("vector_backend", "opencv"))
    sr_raw = masks_data.get("sign_roi")
    sr_scaled = None
    if sr_raw and len(sr_raw) == 4:
        vw, vh = [int(v) for v in masks_data.get("video_size", [prx, pry])]
        sr_scaled = (sr_raw[0] * prx / max(1, vw), sr_raw[1] * pry / max(1, vh), sr_raw[2] * prx / max(1, vw), sr_raw[3] * pry / max(1, vh))
    gate = evaluate_subject_quality_gate(frames, [prx, pry], max_vertices=eff_max_verts, vector_backend=vb_used, sign_roi=sr_scaled)
    active_count = sum(1 for f in frames if f.get("active"))

    # Optional frame path mapping override.
    src_map: dict[int, Path] = {}
    if frames_dir is not None:
        from motion_track import discover_frames
        for r in discover_frames(frames_dir, fallback_fps=float(masks_data.get("fps", 24000.0 / 1001.0))):
            src_map[int(r["frame_index_0based"])] = Path(r["file"])

    selected = _select_qa_frames(frames, explicit_frames, max_sheet_panels)
    overlays: list[dict[str, Any]] = []
    sheet_tiles: list[Any] = []
    bgr_color = (contour_color[2], contour_color[1], contour_color[0])
    header_h = 28

    for pos in selected:
        fr = frames[pos]
        fi = int(fr["frame_index_0based"])
        img_path = src_map.get(fi) or (Path(fr["frame_file"]) if fr.get("frame_file") else None)
        if img_path is not None and img_path.is_file():
            base = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if base is None:
                base = np.zeros((pry, prx, 3), dtype=np.uint8)
            elif base.shape[1] != prx or base.shape[0] != pry:
                base = cv2.resize(base, (prx, pry), interpolation=cv2.INTER_LINEAR)
        else:
            base = np.zeros((pry, prx, 3), dtype=np.uint8)

        overlay = base.copy()
        drawing = str(fr.get("drawing") or "").strip()
        if drawing:
            rings = drawing_to_polygons(drawing, p_scale=p_scale)
            fill_layer = np.zeros_like(base)
            pts_list = [np.array(r, dtype=np.int32).reshape(-1, 1, 2) for r in rings if len(r) >= 3]
            if pts_list:
                cv2.fillPoly(fill_layer, pts_list, bgr_color)
                alpha_m = (fill_layer.sum(axis=2) > 0)
                overlay[alpha_m] = (
                    (1.0 - float(tint_alpha)) * base[alpha_m].astype(np.float32)
                    + float(tint_alpha) * fill_layer[alpha_m].astype(np.float32)
                ).astype(np.uint8)
                cv2.polylines(overlay, pts_list, True, bgr_color, max(1, min(3, prx // 640)))

        # Dedicated top header strip (never stamps telemetry over actual video pixels).
        framed = np.zeros((pry + header_h, prx, 3), dtype=np.uint8)
        framed[:header_h, :] = (24, 24, 28)
        framed[header_h:, :] = overlay
        gated_tag = " [BG-GATED]" if fr.get("gated_by_depth_order") else ""
        label = f"f{fi} | v={fr.get('vertex_count', 0)} | iou={fr.get('iou_prev')}{gated_tag}"
        cv2.putText(framed, label, (10, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (240, 245, 250), 1, cv2.LINE_AA)

        op = out_p / f"overlay_{fi:06d}.png"
        cv2.imwrite(str(op), framed)
        overlays.append({"frame_index_0based": fi, "file": str(op), "vertex_count": fr.get("vertex_count", 0)})

        tile_w = 480
        tile_h = max(120, int(round(tile_w * (pry + header_h) / max(1, prx))))
        sheet_tiles.append(cv2.resize(framed, (tile_w, tile_h), interpolation=cv2.INTER_AREA))

    sheet_path = None
    if sheet_tiles:
        cols = min(2, len(sheet_tiles))
        rows = math.ceil(len(sheet_tiles) / cols)
        th, tw = sheet_tiles[0].shape[:2]
        canvas = np.zeros((rows * th, cols * tw, 3), dtype=np.uint8)
        for idx, tile in enumerate(sheet_tiles):
            r, c = divmod(idx, cols)
            canvas[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = tile
        sheet_p = out_p / "contact_sheet.png"
        cv2.imwrite(str(sheet_p), canvas)
        sheet_path = str(sheet_p)

    # Aggregate Lineart-First uniformity telemetry (if recorded during segment).
    unif_stds = [
        float(f["lineart_uniformity"]["offset_std_px"])
        for f in frames
        if isinstance(f.get("lineart_uniformity"), dict)
        and f["lineart_uniformity"].get("offset_std_px") is not None
    ]
    non_unif_frames = [
        int(f["frame_index_0based"])
        for f in frames
        if isinstance(f.get("lineart_uniformity"), dict)
        and f["lineart_uniformity"].get("non_uniform_clip")
    ]
    lineart_uniformity_summary = {
        "evaluated_frames": len(unif_stds),
        "offset_std_p95_px": round(float(np.percentile(unif_stds, 95)), 3) if unif_stds else None,
        "non_uniform_frames": non_unif_frames,
    }
    if non_unif_frames:
        gate["agent_hints"].append(
            f"{len(non_unif_frames)} frame(s) show uneven distance to anime lineart; re-run with --lineart-first --recess-px 1.0 (and --emit-outline-ribbon if AA bleed persists)."
        )

    report = {
        "schema": "ass-studio.object-clip-qa.v1",
        "frame_count": len(frames),
        "active_frame_count": active_count,
        "empty_frame_count": len(frames) - active_count,
        "lineart_uniformity_summary": lineart_uniformity_summary,
        "entry_frames": gate["entry_frames"],
        "exit_frames": gate["exit_frames"],
        "empty_spike_frames": gate["empty_spike_frames"],
        "low_iou_frames": gate["low_iou_frames"],
        "oob_frames": gate["oob_frames"],
        "vertex_over_budget_frames": gate["vertex_over_budget_frames"],
        "gated_background_frames": gate["gated_background_frames"],
        "iou_prev_min": gate["iou_prev_min"],
        "iou_prev_p05": gate["iou_prev_p05"],
        "area_jitter_p95": gate["area_jitter_p95"],
        "vertex_count_p95": gate["vertex_count_p95"],
        "vertex_count_max": gate["vertex_count_max"],
        "status": gate["status"],
        "suspect_frames": gate.get("suspect_frames", []),
        "suspect_items": gate.get("suspect_items", []),
        "zoom_audit_cmd": gate.get("zoom_audit_cmd"),
        "warnings": gate["warnings"],
        "agent_hints": gate["agent_hints"],
        "overlays": overlays,
        "contact_sheet": sheet_path,
    }
    (out_p / "qa_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)
    sub = parser.add_subparsers(dest="command", required=False)

    p_probe = sub.add_parser("probe", help="Stage 1: inspect ASS, frames, and segmentation/ONNX backends")
    p_probe.add_argument("--ass", help="Target .ass file")
    p_probe.add_argument("--frames-dir", help="Extracted frames directory (or frames.json)")
    p_probe.add_argument("--model", help="Optional path to local BiRefNet/ToonOut or ISNet-IS ONNX")
    p_probe.add_argument("--arch", choices=SUPPORTED_ARCHS, default="auto", help="Optional ONNX model architecture: auto|birefnet|isnetis")
    p_probe.add_argument("--detector-model", help="Optional path to single DeepGHS anime YOLO ONNX detector")
    p_probe.add_argument("--detector-models", help="Comma-separated anime part YOLO ONNX paths (person/head/face/hand)")
    p_probe.add_argument("--lines", help="1-based line selector (e.g. 12,15-20)")
    p_probe.add_argument("--actor", help="Filter events by exact Actor name")
    p_probe.add_argument("--style", help="Filter events by exact Style name")
    p_probe.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    agent_io.add_compact_arg(p_probe)
    agent_io.add_schema_arg(p_probe)

    p_disc = sub.add_parser("discover", help="Stage 0: auto-propose subjects/parts, emit Set-of-Mark JSON & grounding PNG")
    p_disc.add_argument("--frames-dir", help="Extracted frames directory (or frames.json)")
    p_disc.add_argument("--out-dir", help="Output directory for proposals.json, som_marks.json & discovery_som.png")
    p_disc.add_argument("--sign-roi", help="Optional sign ROI x,y,w,h to prioritize overlapping subjects")
    p_disc.add_argument("--ref-frame", type=int, help="Optional 0-based ref frame (default: auto peak-activity frame)")
    p_disc.add_argument("--model", help="Optional BiRefNet-ToonOut / ISNet-IS ONNX path")
    p_disc.add_argument("--arch", choices=SUPPORTED_ARCHS, default="auto")
    p_disc.add_argument("--detector-models", help="Comma-separated anime part YOLO ONNX paths (person/head/face/hand)")
    p_disc.add_argument("--min-area", type=float, default=144.0)
    p_disc.add_argument("--max-proposals", type=int, default=16)
    p_disc.add_argument("--ruler-grid", type=int, default=100)
    p_disc.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_disc.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_disc)
    agent_io.add_schema_arg(p_disc)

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

    p_seg = sub.add_parser("segment", help="Stage 2+3: segment object, stabilize, depth-gate, scale to PlayRes, vectorize")
    p_seg.add_argument("--frames-dir", help="Directory of video frames (or frames.json)")
    p_seg.add_argument("--backend", choices=["grabcut", "color", "diff", "onnx", "isnetis", "birefnet", "masks"])
    p_seg.add_argument("--proposals", help="Stage-0 proposals.json from `object_clip.py discover`")
    p_seg.add_argument("--select", help="Comma-separated Set-of-Mark IDs from --proposals (e.g. M1,M2)")
    p_seg.add_argument("--roi", help="Target object bbox x,y,w,h")
    p_seg.add_argument("--sign-roi", help="Sign ROI x,y,w,h to intersect masks & enable adaptive simplification")
    p_seg.add_argument("--points", help="Positive seed points x1,y1;x2,y2")
    p_seg.add_argument("--neg-points", help="Negative seed points x1,y1;x2,y2")
    p_seg.add_argument("--target-rgb", help="Target RGB color r,g,b or #RRGGBB (backend=color)")
    p_seg.add_argument("--color-space", choices=["lab", "hsv", "bgr"], default="lab")
    p_seg.add_argument("--color-tol", type=float, default=22.0)
    p_seg.add_argument("--include-outline", action="store_true", help="Absorb adjacent dark anime cel-ink outlines (backend=color)")
    p_seg.add_argument("--outline-px", type=int, default=3, help="Max outline dilation radius in px when --include-outline is set")
    p_seg.add_argument("--clean-plate", help="Static background PNG path (backend=diff)")
    p_seg.add_argument("--ref-frame", type=int, default=0)
    p_seg.add_argument("--diff-thresh", type=float, default=24.0)
    p_seg.add_argument("--model", help="Path to BiRefNet-ToonOut or isnetis.onnx")
    p_seg.add_argument("--arch", choices=["auto", "birefnet", "isnetis"], default="auto")
    p_seg.add_argument("--threshold", type=float, default=0.5)
    p_seg.add_argument("--input-size", type=int, default=1024)
    p_seg.add_argument("--masks-manifest", help="roto_manifest.json from SAM 2.1/SAM3/MatAnyone (backend=masks)")
    p_seg.add_argument("--masks-dir", help="Directory of mask PNGs (backend=masks)")
    p_seg.add_argument("--invert-mask", action="store_true")
    p_seg.add_argument("--morph-open", type=int, default=0)
    p_seg.add_argument("--morph-close", type=int, default=0)
    p_seg.add_argument("--fill-holes", action="store_true", help="Fill interior mask holes via flood-fill while preserving concave outer corners")
    p_seg.add_argument("--dilate-px", type=int, default=0)
    p_seg.add_argument("--erode-px", type=int, default=0)
    p_seg.add_argument("--temporal-window", type=int, default=1)
    p_seg.add_argument("--no-flow-temporal", dest="flow_temporal", action="store_false", default=True, help="Disable DIS optical-flow warping during temporal smoothing")
    p_seg.add_argument("--cut-iou", type=float, default=0.05)
    p_seg.add_argument("--track-cc", action="store_true", help="Keep only connected component matching seed/prev")
    p_seg.add_argument("--cadence-dedup", action="store_true", help="Anti-boiling anime 2s/3s hold deduplication")
    p_seg.add_argument("--cadence-thresh", type=float, default=2.5, help="MAD threshold (0..255) for held-cel cadence detection")
    p_seg.add_argument("--depth-dir", help="Directory of monocular depth PNGs (Depth Anything V2 / Metric3D) for foreground gating")
    p_seg.add_argument("--depth-convention", choices=["auto", "disparity", "metric"], default="auto")
    p_seg.add_argument("--occlusion-gate", choices=["off", "auto", "depth", "flow"], default="off")
    p_seg.add_argument("--depth-margin", type=float, default=0.03)
    p_seg.add_argument("--soft-bands", type=int, default=1, choices=[1, 2, 3], help="Multi-threshold alpha contours for feathered \\iclip (1=crisp, 2-3=soft)")
    p_seg.add_argument("--min-area", type=float, default=16.0)
    p_seg.add_argument("--epsilon", type=float, default=1.5)
    p_seg.add_argument("--outside-epsilon", type=float, help="Coarser RDP epsilon outside --sign-roi for compact contours")
    p_seg.add_argument("--smooth-contour", type=float, default=0.0, help="Sub-pixel Gaussian contour smoothing sigma (e.g. 1.5-2.5) before Bezier fitting to eliminate raster sawtooth")
    p_seg.add_argument("--max-vertices", type=int, default=240)
    p_seg.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3, 4])
    p_seg.add_argument("--vector-backend", choices=["opencv", "bezier", "vtracer", "auto"], default="opencv")
    p_seg.add_argument("--play-res", help="Target ASS PlayRes WxH (overrides --ass)")
    p_seg.add_argument("--ass", help="Optional .ass file to read PlayResX/PlayResY automatically")
    p_seg.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_seg.add_argument("--save-masks-dir", help="Optional directory to save stabilized mask PNGs")
    p_seg.add_argument("--lineart-first", action="store_true", help="Lock anime character contours onto closed ink/colored lineart centerlines C(s) using coarse mask interiors only")
    p_seg.add_argument("--clean-ref", help="Optional static background/logo reference PNG to suppress static ridges during --lineart-first")
    p_seg.add_argument("--recess-px", type=float, default=None, help="Uniform inward recess in px from C(s) via Euclidean SDF (default: 1.0 when --lineart-first, else 0.0)")
    p_seg.add_argument("--colored-ink-weight", type=float, default=0.65, help="CIELAB chromatic ridge weight for colored anime lineart (0.0-1.0)")
    p_seg.add_argument("--gap-close-px", type=int, default=2, help="Micro-gap closing radius in px for lineart barriers")
    p_seg.add_argument("--emit-outline-ribbon", action="store_true", help="Precompute single-source Layer N (absolute, --ribbon-layer) \\p outline ribbon events centered on C(s) in masks.json")
    p_seg.add_argument("--ribbon-outer-px", type=float, default=0.8, help="Outline ribbon outward half-width from C(s) in px")
    p_seg.add_argument("--ribbon-inner-px", type=float, default=1.1, help="Outline ribbon inward half-width from C(s) in px")
    p_seg.add_argument("--ribbon-colors", type=int, default=8, help="Max K-means ink palette colors for outline ribbon")
    p_seg.add_argument("--ribbon-blur", type=float, default=0.55, help="ASS \\blur value for outline ribbon events")
    p_seg.add_argument("--ribbon-tile-px", type=int, default=320, help="Spatial tile size in px for outline ribbon libass cache safety")
    p_seg.add_argument("--ribbon-layer", type=int, default=6, help="ASS Layer number for outline ribbon events")
    p_seg.add_argument("--output", help="Output ass-studio.object-clip-masks.v1 JSON")
    p_seg.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_seg)
    agent_io.add_schema_arg(p_seg)

    p_app = sub.add_parser("apply", help="Stage 4: inject FBF \\clip/\\iclip into candidate ASS")
    p_app.add_argument("--ass", help="Source .ass file (never overwritten)")
    p_app.add_argument("--masks", help="Input ass-studio.object-clip-masks.v1 JSON")
    p_app.add_argument("--output", help="Output candidate .ass path")
    p_app.add_argument("--mode", choices=["clip", "iclip"], default="iclip")
    p_app.add_argument("--apply-mode", choices=["auto", "split", "existing-fbf"], default="auto")
    p_app.add_argument("--lines", help="1-based line selector (e.g. 12,15-20)")
    p_app.add_argument("--actor-filter", help="Filter target Dialogue events by exact Actor")
    p_app.add_argument("--style-filter", help="Filter target Dialogue events by exact Style")
    p_app.add_argument("--slug", default="object", help="Canonical slug for CLIP:<slug>.mask / SRC:<slug>")
    p_app.add_argument("--actor", help="Explicit Actor override for emitted clipped events")
    p_app.add_argument("--backup-actor", help="Explicit Actor override for backup Comment line")
    p_app.add_argument("--preserve-role", action="store_true", help="Preserve source Actor role suffix (e.g. SIGN:board.header -> CLIP:<slug>.header & SRC:<slug>.header)")
    p_app.add_argument("--keep-source", action="store_true", default=True)
    p_app.add_argument("--no-keep-source", dest="keep_source", action="store_false")
    p_app.add_argument("--on-existing-clip", choices=["error", "replace", "intersect", "difference"], default="error")
    p_app.add_argument("--soft-bands", type=int, default=1, choices=[1, 2, 3], help="Emit stacked multi-band feathered \\iclip layers (requires soft_band_drawings in masks)")
    p_app.add_argument("--p-scale", type=int, choices=[1, 2, 3, 4])
    p_app.add_argument("--fps", type=float)
    p_app.add_argument("--pts-tol-ms", type=float, default=25.0)
    p_app.add_argument("--no-coalesce", action="store_true")
    p_app.add_argument("--allow-time-tags", action="store_true")
    p_app.add_argument("--fold", action="store_true", help="Wrap output events in 04_CLIP Aegisub fold")
    p_app.add_argument("--fold-title", help="Custom fold header title")
    p_app.add_argument("--fold-expanded", action="store_true", help="Emit fold expanded instead of collapsed")
    p_app.add_argument("--emit-outline-ribbon", action="store_true", help="Emit single-source Layer N (absolute, --ribbon-layer) \\p outline ribbon events stored in masks.json alongside clipped lines")
    p_app.add_argument("--report", help="Optional JSON report path")
    p_app.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_app)
    agent_io.add_schema_arg(p_app)

    p_qa = sub.add_parser("qa", help="Stage 5: Subject Quality Gate + clean header-strip overlays & contact sheet")
    p_qa.add_argument("--masks", help="Input ass-studio.object-clip-masks.v1 JSON")
    p_qa.add_argument("--out-dir", help="Output directory for overlays and qa_report.json")
    p_qa.add_argument("--frames-dir", help="Optional override frames directory")
    p_qa.add_argument("--frames", nargs="*", type=int, help="Explicit 0-based frame indices to render")
    p_qa.add_argument("--max-sheet-panels", type=int, default=8)
    p_qa.add_argument("--max-vertices", type=int, help="Override vertex budget threshold for Subject Quality Gate")
    p_qa.add_argument("--contour-color", default="0,255,160", help="RGB contour color r,g,b")
    p_qa.add_argument("--tint-alpha", type=float, default=0.32)
    p_qa.add_argument("--only-suspects", action="store_true", default=False, help="Emit only suspect_items and status summary to stdout")
    p_qa.add_argument("--max-items", type=int, default=20, help="Max suspect_items emitted to stdout (default: 20)")
    p_qa.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_qa)
    agent_io.add_schema_arg(p_qa)

    p_safe = sub.add_parser("safe-zones", help="Compute face/head/subject-avoiding safe placement bands from proposals.json")
    p_safe.add_argument("--proposals", help="Input proposals.json from `object_clip.py discover`")
    p_safe.add_argument("--protect-labels", default="face,head,mouth,eye,hand,fg_subject,person", help="Comma-separated proposal labels to protect")
    p_safe.add_argument("--margin-px", type=int, default=16)
    p_safe.add_argument("--check-box", help="Optional candidate placement box x,y,w,h to check for collision")
    p_safe.add_argument("--output", help="Optional JSON report output path")
    agent_io.add_compact_arg(p_safe)
    agent_io.add_schema_arg(p_safe)

    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(OBJECT_CLIP_SCHEMA, compact=args.compact)
    if not args.command:
        return agent_io.emit_error(
            "missing_command",
            "Expected subcommand: probe, discover, detect, segment, apply, qa, or safe-zones",
            schema_cmd="python3 scripts/object_clip.py --schema",
        )

    try:
        if args.command == "probe":
            rep, rc = cmd_probe(args)
            agent_io.emit_json(rep, compact=args.compact)
            return rc

        if args.command == "detect":
            missing = [f for f, v in (("--image", args.image), ("--model", args.model)) if not v]
            if missing:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    f"Missing required arguments for detect: {', '.join(missing)}",
                    schema_cmd="python3 scripts/object_clip.py detect --schema",
                )
            cv2, _ = _cv2_np()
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
                op = Path(args.output).resolve()
                op.parent.mkdir(parents=True, exist_ok=True)
                op.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            agent_io.emit_json(payload, compact=args.compact, report_path=args.output)
            return 0

        if args.command == "discover":
            missing = [f for f, v in (("--frames-dir", args.frames_dir), ("--out-dir", args.out_dir)) if not v]
            if missing:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    f"Missing required arguments for discover: {', '.join(missing)}",
                    schema_cmd="python3 scripts/object_clip.py discover --schema",
                )
            det_list = [s.strip() for s in str(args.detector_models or "").split(",") if s.strip()]
            rep = run_discover(
                frames_dir=args.frames_dir,
                out_dir=args.out_dir,
                sign_roi=_parse_roi_arg(args.sign_roi),
                ref_frame=args.ref_frame,
                model_path=args.model,
                arch=args.arch,
                detector_models=det_list,
                min_area=args.min_area,
                max_proposals=args.max_proposals,
                ruler_grid=args.ruler_grid,
                fps=args.fps,
                force=args.force,
            )
            agent_io.emit_json(rep, compact=args.compact, report_path=Path(args.out_dir) / "proposals.json")
            return 0

        if args.command == "segment":
            missing = [f for f, v in (("--frames-dir", args.frames_dir), ("--backend", args.backend), ("--output", args.output)) if not v]
            if missing:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    f"Missing required arguments for segment: {', '.join(missing)}",
                    schema_cmd="python3 scripts/object_clip.py segment --schema",
                )
            out_p = Path(args.output).resolve()
            _ensure_no_overwrite(out_p, [Path(args.ass) if args.ass else None], force=args.force)
            play_res = _parse_play_res(args.play_res)
            if play_res is None and args.ass:
                play_res = _doc_play_res(Document.read(args.ass))

            eff_roi = _parse_roi_arg(args.roi)
            eff_pts = list(_parse_points_arg(args.points))
            eff_neg = list(_parse_points_arg(args.neg_points))
            eff_ref = int(args.ref_frame)
            if args.proposals:
                if not args.select:
                    return agent_io.emit_error(
                        "missing_required_arguments",
                        "--proposals requires --select <M1,M2,...>",
                        schema_cmd="python3 scripts/object_clip.py segment --schema",
                    )
                prop_doc = json.loads(Path(args.proposals).read_text(encoding="utf-8"))
                sel_ids = [s.strip() for s in str(args.select).split(",") if s.strip()]
                resolved = resolve_proposal_selection(prop_doc, sel_ids)
                if eff_roi is None:
                    eff_roi = tuple(int(v) for v in resolved["roi"])  # type: ignore[assignment]
                if not eff_pts:
                    eff_pts = [tuple(p) for p in resolved["points"]]
                if not eff_neg:
                    eff_neg = [tuple(p) for p in resolved["neg_points"]]
                if args.ref_frame == 0 and resolved.get("ref_frame"):
                    eff_ref = int(resolved["ref_frame"])

            res = run_segment(
                frames_dir=args.frames_dir,
                backend=args.backend,
                roi=eff_roi,
                sign_roi=_parse_roi_arg(args.sign_roi),
                points=eff_pts,
                neg_points=eff_neg,
                target_rgb=_parse_rgb_arg(args.target_rgb),
                color_space=args.color_space,
                color_tol=args.color_tol,
                include_outline=args.include_outline,
                outline_px=args.outline_px,
                clean_plate=args.clean_plate,
                ref_frame=eff_ref,
                diff_thresh=args.diff_thresh,
                model_path=args.model,
                arch=args.arch,
                threshold=args.threshold,
                input_size=args.input_size,
                masks_manifest=args.masks_manifest,
                masks_dir=args.masks_dir,
                invert_mask=args.invert_mask,
                morph_open=args.morph_open,
                morph_close=args.morph_close,
                fill_holes=args.fill_holes,
                dilate_px=args.dilate_px,
                erode_px=args.erode_px,
                temporal_window=args.temporal_window,
                flow_temporal=args.flow_temporal,
                cut_iou=args.cut_iou,
                track_cc=args.track_cc,
                cadence_dedup=args.cadence_dedup,
                cadence_thresh=args.cadence_thresh,
                depth_dir=args.depth_dir,
                depth_convention=args.depth_convention,
                occlusion_gate=args.occlusion_gate,
                depth_margin=args.depth_margin,
                soft_bands=args.soft_bands,
                min_area=args.min_area,
                epsilon=args.epsilon,
                outside_epsilon=args.outside_epsilon,
                smooth_contour=args.smooth_contour,
                max_vertices=args.max_vertices,
                p_scale=args.p_scale,
                vector_backend=args.vector_backend,
                play_res=play_res,
                fps=args.fps,
                save_masks_dir=args.save_masks_dir,
                lineart_first=args.lineart_first,
                clean_ref=args.clean_ref,
                recess_px=args.recess_px,
                colored_ink_weight=args.colored_ink_weight,
                gap_close_px=args.gap_close_px,
                emit_outline_ribbon=args.emit_outline_ribbon,
                ribbon_outer_px=args.ribbon_outer_px,
                ribbon_inner_px=args.ribbon_inner_px,
                ribbon_colors=args.ribbon_colors,
                ribbon_blur=args.ribbon_blur,
                ribbon_tile_px=args.ribbon_tile_px,
                ribbon_layer=args.ribbon_layer,
            )
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            summary = {
                "schema": res["schema"],
                "backend": res["backend"],
                "video_size": res["video_size"],
                "play_res": res["play_res"],
                "frame_count": res["frame_count"],
                "active_frame_count": res["active_frame_count"],
                "max_vertex_count": res["max_vertex_count"],
                "cadence": res.get("cadence"),
                "depth_order_gate": res.get("depth_order_gate"),
                "quality_gate_status": (res.get("quality_gate") or {}).get("status"),
                "suspect_frames": (res.get("quality_gate") or {}).get("suspect_frames", []),
                "suspect_items": (res.get("quality_gate") or {}).get("suspect_items", []),
                "zoom_audit_cmd": (res.get("quality_gate") or {}).get("zoom_audit_cmd"),
                "agent_hints": (res.get("quality_gate") or {}).get("agent_hints", []),
                "output": str(out_p),
            }
            agent_io.emit_json(summary, compact=args.compact, report_path=out_p)
            return 0

        if args.command == "apply":
            missing = [f for f, v in (("--ass", args.ass), ("--masks", args.masks), ("--output", args.output)) if not v]
            if missing:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    f"Missing required arguments for apply: {', '.join(missing)}",
                    schema_cmd="python3 scripts/object_clip.py apply --schema",
                )
            masks_data = json.loads(Path(args.masks).read_text(encoding="utf-8"))
            rep = apply_object_clip(
                args.ass,
                masks_data,
                args.output,
                mode=args.mode,
                apply_mode=args.apply_mode,
                lines=_parse_line_spec(args.lines),
                actor_filter=args.actor_filter,
                style_filter=args.style_filter,
                slug=args.slug,
                actor=args.actor,
                backup_actor=args.backup_actor,
                preserve_role=args.preserve_role,
                keep_source=args.keep_source,
                on_existing_clip=args.on_existing_clip,
                soft_bands=args.soft_bands,
                p_scale=args.p_scale,
                fps=args.fps,
                pts_tol_ms=args.pts_tol_ms,
                coalesce=not args.no_coalesce,
                allow_time_tags=args.allow_time_tags,
                fold=args.fold,
                fold_title=args.fold_title,
                fold_expanded=args.fold_expanded,
                emit_outline_ribbon=args.emit_outline_ribbon,
                force=args.force,
            )
            if args.report:
                rp = Path(args.report).resolve()
                rp.parent.mkdir(parents=True, exist_ok=True)
                rp.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            agent_io.emit_json(rep, compact=args.compact, report_path=args.report)
            return 0

        if args.command == "qa":
            missing = [f for f, v in (("--masks", args.masks), ("--out-dir", args.out_dir)) if not v]
            if missing:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    f"Missing required arguments for qa: {', '.join(missing)}",
                    schema_cmd="python3 scripts/object_clip.py qa --schema",
                )
            masks_data = json.loads(Path(args.masks).read_text(encoding="utf-8"))
            rgb = _parse_rgb_arg(args.contour_color) or (0, 255, 160)
            rep = run_qa(
                masks_data,
                args.out_dir,
                frames_dir=args.frames_dir,
                explicit_frames=args.frames,
                max_sheet_panels=args.max_sheet_panels,
                max_vertices=args.max_vertices,
                contour_color=rgb,
                tint_alpha=args.tint_alpha,
                force=args.force,
            )
            max_n = max(1, int(getattr(args, "max_items", 20)))
            out_payload = rep
            if getattr(args, "only_suspects", False):
                out_payload = {
                    "schema": rep["schema"],
                    "status": rep["status"],
                    "frame_count": rep["frame_count"],
                    "suspect_frames": rep.get("suspect_frames", []),
                    "suspect_items": rep.get("suspect_items", [])[:max_n],
                    "zoom_audit_cmd": rep.get("zoom_audit_cmd"),
                    "warnings": rep.get("warnings", []),
                    "contact_sheet": rep.get("contact_sheet"),
                }
            agent_io.emit_json(out_payload, compact=args.compact, max_items=max_n, report_path=Path(args.out_dir) / "qa_report.json")
            return 0

        if args.command == "safe-zones":
            if not args.proposals:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "Missing required argument for safe-zones: --proposals",
                    schema_cmd="python3 scripts/object_clip.py safe-zones --schema",
                )
            prop_doc = json.loads(Path(args.proposals).read_text(encoding="utf-8"))
            labels = [s.strip() for s in str(args.protect_labels or "").split(",") if s.strip()]
            cbox = _parse_roi_arg(args.check_box) if args.check_box else None
            rep = compute_safe_zones(
                prop_doc,
                protect_labels=labels,
                margin_px=args.margin_px,
                check_box=cbox,
            )
            if args.output:
                op = Path(args.output).resolve()
                op.parent.mkdir(parents=True, exist_ok=True)
                op.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            agent_io.emit_json(rep, compact=args.compact, report_path=args.output)
            return 0

        return agent_io.emit_error("unknown_command", f"Unknown command: {args.command}")
    except (ValueError, ImportError, FileNotFoundError, OSError, KeyError, json.JSONDecodeError) as exc:
        return agent_io.emit_error("object_clip_error", str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
