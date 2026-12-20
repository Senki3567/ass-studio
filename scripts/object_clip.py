#!/usr/bin/env python3
"""Object-aware FBF `\\clip` / `\\iclip` pipeline for ASS Studio.

Five-stage workflow:
  1. probe    - Inspect target ASS + frames manifest + available backends.
  2. segment  - Segment target object (grabcut | color | diff | isnetis | masks),
                stabilize across frames (CC tracking, morphology, temporal smoothing),
                scale to PlayRes, and vectorize to adaptive RDP/Bezier ASS drawings.
  3. apply    - Non-destructively inject FBF `\\clip` / `\\iclip` tags into a candidate
                `.ass` file (static-to-FBF split, existing FBF injection, existing-clip
                replace/intersect/difference, run-length coalescing, canonical Actor
                `CLIP:<slug>` / `SRC:<slug>` + optional `04_CLIP` Aegisub fold).
  4. qa       - Compute temporal/geometry mask metrics and render overlay PNGs + sheet.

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


OBJECT_CLIP_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "scripts/object_clip.py",
    "subcommands": {
        "probe": {
            "required_args": [],
            "optional_flags": ["--ass", "--frames-dir", "--model", "--detector-models", "--lines", "--actor", "--style", "--compact", "--schema"],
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
                "--max-vertices", "--p-scale", "--vector-backend",
                "--play-res", "--ass", "--fps", "--save-masks-dir",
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
                "--fold-expanded", "--report", "--force", "--compact", "--schema",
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
        "segment": "python3 scripts/object_clip.py segment --frames-dir frames/ --backend birefnet --model models/birefnet-toonout.onnx --proposals disc_out/proposals.json --select M1 --cadence-dedup --vector-backend bezier --p-scale 2 --play-res 1920x1080 --output clip_masks.json --compact",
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


def _discover_mask_frames(
    *,
    masks_manifest: str | Path | None = None,
    masks_dir: str | Path | None = None,
    frames_dir: str | Path | None = None,
    fps: float = 24000.0 / 1001.0,
) -> list[dict[str, Any]]:
    """Resolve mask PNG files paired with frame indices and PTS timestamps."""
    from motion_track import discover_frames

    frame_meta: dict[int, dict[str, Any]] = {}
    if frames_dir is not None:
        for rec in discover_frames(frames_dir, fallback_fps=fps):
            frame_meta[int(rec["frame_index_0based"])] = rec

    out: list[dict[str, Any]] = []
    if masks_manifest is not None:
        mp = Path(masks_manifest).resolve()
        if not mp.is_file():
            raise FileNotFoundError(f"Mask manifest not found: {mp}")
        doc = json.loads(mp.read_text(encoding="utf-8"))
        entries = doc.get("masks", doc.get("frames", []))
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"No mask entries found in manifest: {mp}")
        for idx, item in enumerate(entries):
            fi = int(item.get("frame_index_0based", item.get("frame_index", idx)))
            raw_path = item.get("mask_png") or item.get("mask") or item.get("file")
            if not raw_path:
                raise ValueError(f"Mask entry {idx} missing mask_png/file path")
            fp = Path(raw_path)
            if not fp.is_absolute():
                fp = (mp.parent / fp).resolve()
            if not fp.is_file():
                raise FileNotFoundError(f"Mask PNG not found: {fp}")
            raw_alpha = item.get("alpha_png") or item.get("alpha")
            alpha_fp: Path | None = None
            if raw_alpha:
                cand_a = Path(raw_alpha)
                if not cand_a.is_absolute():
                    cand_a = (mp.parent / cand_a).resolve()
                if cand_a.is_file():
                    alpha_fp = cand_a
            if "pts_ms" in item and item["pts_ms"] is not None:
                pts_ms = float(item["pts_ms"])
            elif fi in frame_meta:
                pts_ms = float(frame_meta[fi]["pts_ms"])
            else:
                pts_ms = float(fi * (1000.0 / max(1e-6, fps)))
            out.append({
                "frame_index_0based": fi,
                "pts_ms": pts_ms,
                "mask_file": str(fp),
                "alpha_file": str(alpha_fp) if alpha_fp is not None else None,
                "frame_file": str(frame_meta[fi]["file"]) if fi in frame_meta else None,
            })
        out.sort(key=lambda r: r["frame_index_0based"])
        return out

    if masks_dir is not None:
        md = Path(masks_dir).resolve()
        if not md.is_dir():
            raise ValueError(f"Masks directory does not exist: {md}")
        imgs = [p for p in md.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTS]
        if not imgs:
            raise ValueError(f"No mask images found in {md}")
        imgs.sort(key=lambda p: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.stem)])
        for idx, img_p in enumerate(imgs):
            fi = idx
            pts_ms = float(frame_meta[fi]["pts_ms"]) if fi in frame_meta else float(fi * (1000.0 / max(1e-6, fps)))
            out.append({
                "frame_index_0based": fi,
                "pts_ms": pts_ms,
                "mask_file": str(img_p.resolve()),
                "frame_file": str(frame_meta[fi]["file"]) if fi in frame_meta else None,
            })
        return out

    raise ValueError("backend=masks requires --masks-manifest or --masks-dir")


def _mask_iou(a, b) -> float:
    import numpy as np

    ba = a > 127
    bb = b > 127
    inter = int(np.logical_and(ba, bb).sum())
    union = int(np.logical_or(ba, bb).sum())
    if union == 0:
        return 1.0
    return float(inter) / float(union)


def _clamp_roi(roi: tuple[int, int, int, int], w: int, h: int) -> tuple[int, int, int, int]:
    rx, ry, rw, rh = roi
    x0 = max(0, min(w - 1, rx))
    y0 = max(0, min(h - 1, ry))
    x1 = max(x0 + 1, min(w, rx + rw))
    y1 = max(y0 + 1, min(h, ry + rh))
    return (x0, y0, x1 - x0, y1 - y0)


def _morph_mask(mask, *, open_k: int = 0, close_k: int = 0, dilate_px: int = 0, erode_px: int = 0):
    cv2, _ = _cv2_np()
    out = mask
    if open_k > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * open_k + 1, 2 * open_k + 1))
        out = cv2.morphologyEx(out, cv2.MORPH_OPEN, k)
    if close_k > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * close_k + 1, 2 * close_k + 1))
        out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, k)
    if erode_px > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))
        out = cv2.erode(out, k, iterations=1)
    if dilate_px > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1))
        out = cv2.dilate(out, k, iterations=1)
    return out


def _fill_mask_holes(mask):
    """Fill interior holes via 1px-padded flood-fill while preserving concave outer corners."""
    cv2, np = _cv2_np()
    bin_m = (mask > 127).astype(np.uint8) * 255
    if int(bin_m.sum()) == 0:
        return bin_m
    h, w = bin_m.shape[:2]
    padded = np.zeros((h + 2, w + 2), dtype=np.uint8)
    padded[1:h + 1, 1:w + 1] = bin_m
    ff_mask = np.zeros((h + 4, w + 4), dtype=np.uint8)
    flooded = padded.copy()
    cv2.floodFill(flooded, ff_mask, (0, 0), 255)
    holes = cv2.bitwise_not(flooded[1:h + 1, 1:w + 1])
    return cv2.bitwise_or(bin_m, holes)


def _filter_connected_components(
    mask,
    *,
    min_area: float = 16.0,
    track_cc: bool = False,
    prev_mask=None,
    seed_points: Sequence[tuple[float, float]] | None = None,
    seed_roi: tuple[int, int, int, int] | None = None,
):
    """Remove speckles `< min_area` and optionally keep only component(s) matching seed/prev."""
    cv2, np = _cv2_np()
    binary = (mask > 127).astype(np.uint8)
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if n_labels <= 1:
        return np.zeros_like(mask, dtype=np.uint8)

    keep: set[int] = set()
    candidates: list[int] = []
    for lbl in range(1, n_labels):
        area = float(stats[lbl, cv2.CC_STAT_AREA])
        if area >= float(min_area):
            candidates.append(lbl)
    if not candidates:
        return np.zeros_like(mask, dtype=np.uint8)

    if not track_cc:
        keep.update(candidates)
    else:
        if prev_mask is not None and int((prev_mask > 127).sum()) > 0:
            prev_bin = prev_mask > 127
            best_lbl, best_ov = None, 0
            for lbl in candidates:
                ov = int(np.logical_and(labels == lbl, prev_bin).sum())
                if ov > best_ov:
                    best_ov = ov
                    best_lbl = lbl
            if best_lbl is not None and best_ov > 0:
                keep.add(best_lbl)
        if not keep and seed_points:
            mh, mw = labels.shape
            for px, py in seed_points:
                ix, iy = int(round(px)), int(round(py))
                if 0 <= ix < mw and 0 <= iy < mh:
                    lbl = int(labels[iy, ix])
                    if lbl in candidates:
                        keep.add(lbl)
        if not keep and seed_roi is not None:
            rx, ry, rw, rh = _clamp_roi(seed_roi, labels.shape[1], labels.shape[0])
            roi_labels = labels[ry:ry + rh, rx:rx + rw]
            best_lbl, best_ov = None, 0
            for lbl in candidates:
                ov = int((roi_labels == lbl).sum())
                if ov > best_ov:
                    best_ov = ov
                    best_lbl = lbl
            if best_lbl is not None and best_ov > 0:
                keep.add(best_lbl)
        if not keep:
            # Fallback: largest component meeting min_area.
            largest = max(candidates, key=lambda l: int(stats[l, cv2.CC_STAT_AREA]))
            keep.add(largest)

    out = np.isin(labels, list(keep)).astype(np.uint8) * 255
    return out


def _compute_dis_flow(prev_gray, cur_gray):
    """Compute dense optical flow (prev -> cur) using DISOpticalFlow with Farneback fallback."""
    cv2, np = _cv2_np()
    try:
        dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        return dis.calc(prev_gray, cur_gray, None)
    except Exception:
        return cv2.calcOpticalFlowFarneback(
            prev_gray, cur_gray, None, 0.5, 3, 15, 3, 5, 1.2, 0
        )


def _warp_array_by_flow(src_arr, flow_src_to_dst, *, is_binary: bool = False):
    """Warp `src_arr` into destination frame using backward remap or inverted forward flow.

    `flow_dst_to_src` maps destination pixel `(x, y)` to source `(x + fx, y + fy)`.
    """
    cv2, np = _cv2_np()
    h, w = src_arr.shape[:2]
    grid_x, grid_y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    map_x = (grid_x + flow_src_to_dst[:, :, 0]).astype(np.float32)
    map_y = (grid_y + flow_src_to_dst[:, :, 1]).astype(np.float32)
    interp = cv2.INTER_NEAREST if is_binary else cv2.INTER_LINEAR
    return cv2.remap(src_arr, map_x, map_y, interpolation=interp, borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def _detect_cadence_groups(
    imgs_bgr: list[Any],
    *,
    roi: tuple[int, int, int, int] | None = None,
    diff_thresh: float = 2.5,
) -> tuple[list[int], list[int], dict[str, Any]]:
    """Detect held anime frames (1s/2s/3s) on ROI to prevent vector boiling and cut compute.

    Returns `(unique_indices, frame_to_unique_pos, summary_dict)`.
    """
    cv2, np = _cv2_np()
    n = len(imgs_bgr)
    if n == 0:
        return [], [], {"unique_count": 0, "total_frames": 0, "held_ratio": 0.0, "estimated_cadence": 1}
    h, w = imgs_bgr[0].shape[:2]
    if roi is not None:
        rx, ry, rw, rh = _clamp_roi(roi, w, h)
    else:
        rx, ry, rw, rh = 0, 0, w, h

    unique_indices: list[int] = [0]
    frame_to_unique_pos: list[int] = [0]
    prev_gray = cv2.cvtColor(imgs_bgr[0][ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY).astype(np.float32)
    diffs: list[float] = [0.0]
    for i in range(1, n):
        cur_gray = cv2.cvtColor(imgs_bgr[i][ry:ry + rh, rx:rx + rw], cv2.COLOR_BGR2GRAY).astype(np.float32)
        mad = float(np.mean(np.abs(cur_gray - prev_gray)))
        diffs.append(round(mad, 3))
        if mad >= float(diff_thresh):
            unique_indices.append(i)
            frame_to_unique_pos.append(len(unique_indices) - 1)
            prev_gray = cur_gray
        else:
            frame_to_unique_pos.append(len(unique_indices) - 1)

    uniq_cnt = len(unique_indices)
    ratio = float(n) / max(1, uniq_cnt)
    est_cadence = max(1, int(round(ratio)))
    return unique_indices, frame_to_unique_pos, {
        "total_frames": n,
        "unique_count": uniq_cnt,
        "held_frame_count": n - uniq_cnt,
        "held_ratio": round(float(n - uniq_cnt) / max(1, n), 4),
        "estimated_cadence": est_cadence,
        "diff_thresh": float(diff_thresh),
    }


def _temporal_smooth_masks(
    masks: list[Any],
    window: int = 1,
    cut_iou: float = 0.05,
    *,
    frames_bgr: list[Any] | None = None,
    flow_warp: bool = True,
) -> list[Any]:
    """Motion-compensated (DIS flow-warped) temporal smoothing over odd window, resetting at cuts.

    When `frames_bgr` is provided and `flow_warp=True`, neighboring masks are warped onto the
    center frame via dense DIS optical flow before voting/blending so fast-moving thin anime
    hands/swords/hair are preserved instead of erased by static-pixel majority voting.
    """
    cv2, np = _cv2_np()

    w = int(window)
    if w <= 1 or len(masks) < 3:
        return masks
    if w % 2 == 0:
        w += 1
    half = w // 2
    n = len(masks)
    cut_after = [False] * n
    for i in range(n - 1):
        a_on = int((masks[i] > 127).sum()) > 0
        b_on = int((masks[i + 1] > 127).sum()) > 0
        if a_on and b_on and _mask_iou(masks[i], masks[i + 1]) < float(cut_iou):
            cut_after[i] = True

    grays = None
    if flow_warp and frames_bgr is not None and len(frames_bgr) == n:
        grays = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) for im in frames_bgr]

    smoothed: list[Any] = []
    for i in range(n):
        lo = i
        for _ in range(half):
            if lo == 0 or cut_after[lo - 1]:
                break
            lo -= 1
        hi = i
        for _ in range(half):
            if hi >= n - 1 or cut_after[hi]:
                break
            hi += 1
        if hi - lo + 1 < 3:
            smoothed.append(masks[i])
            continue
        warped_list = []
        weights = []
        for j in range(lo, hi + 1):
            wt = 1.5 if j == i else 1.0
            if j == i or grays is None:
                warped_list.append(masks[j].astype(np.float32))
            else:
                # Flow from frame i -> frame j gives backward remap coordinates to pull mask[j] into frame i
                flow_i_to_j = _compute_dis_flow(grays[i], grays[j])
                wm = _warp_array_by_flow(masks[j].astype(np.float32), flow_i_to_j, is_binary=False)
                warped_list.append(wm)
            weights.append(wt)
        w_sum = sum(weights)
        acc = np.zeros_like(warped_list[0], dtype=np.float32)
        for wm, wt in zip(warped_list, weights):
            acc += wm * wt
        avg = acc / max(1e-6, w_sum)
        # Preserve soft alpha if input masks contain non-binary shades, else binarize cleanly
        is_soft = bool(((masks[i] > 0) & (masks[i] < 255)).any())
        if is_soft:
            smoothed.append(np.clip(np.rint(avg), 0, 255).astype(np.uint8))
        else:
            smoothed.append((avg >= 127.5).astype(np.uint8) * 255)
    return smoothed


def _segment_grabcut_sequence(
    records: list[dict[str, Any]],
    roi: tuple[int, int, int, int],
    *,
    points: Sequence[tuple[float, float]] = (),
    neg_points: Sequence[tuple[float, float]] = (),
    ref_frame: int = 0,
    iters: int = 5,
    imgs_bgr: list[Any] | None = None,
) -> list[Any]:
    cv2, np = _cv2_np()
    if not (0 <= ref_frame < len(records)):
        raise ValueError(f"ref_frame {ref_frame} out of range [0..{len(records) - 1}]")
    if imgs_bgr is not None and len(imgs_bgr) == len(records):
        imgs = imgs_bgr
    else:
        imgs = []
        for rec in records:
            bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
            if bgr is None:
                raise ValueError(f"Could not decode frame: {rec['file']}")
            imgs.append(bgr)

    h, w = imgs[0].shape[:2]
    cur_roi = _clamp_roi(roi, w, h)
    n = len(imgs)
    masks: list[Any] = [None] * n

    def _run_gc(bgr, init_rect, prev_mask=None, use_seeds=False):
        gc_mask = np.zeros((h, w), np.uint8)
        bgd_model = np.zeros((1, 65), np.float64)
        fgd_model = np.zeros((1, 65), np.float64)
        if prev_mask is not None and int((prev_mask > 127).sum()) >= 25:
            gc_mask[:] = cv2.GC_PR_BGD
            gc_mask[prev_mask > 127] = cv2.GC_PR_FGD
            er_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
            dl_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
            sure_fg = cv2.erode(prev_mask, er_k, iterations=1)
            loose_fg = cv2.dilate(prev_mask, dl_k, iterations=1)
            gc_mask[loose_fg == 0] = cv2.GC_BGD
            if int((sure_fg > 127).sum()) >= 10:
                gc_mask[sure_fg > 127] = cv2.GC_FGD
            mode = cv2.GC_INIT_WITH_MASK
        else:
            x, y, rw, rh = _clamp_roi(init_rect, w, h)
            gc_mask[:] = cv2.GC_BGD
            gc_mask[y:y + rh, x:x + rw] = cv2.GC_PR_FGD
            if use_seeds and (points or neg_points):
                for px, py in points:
                    cv2.circle(gc_mask, (int(round(px)), int(round(py))), 3, int(cv2.GC_FGD), -1)
                for px, py in neg_points:
                    cv2.circle(gc_mask, (int(round(px)), int(round(py))), 3, int(cv2.GC_BGD), -1)
                mode = cv2.GC_INIT_WITH_MASK
            else:
                mode = cv2.GC_INIT_WITH_RECT
        if mode == cv2.GC_INIT_WITH_RECT:
            cv2.grabCut(bgr, gc_mask, _clamp_roi(init_rect, w, h), bgd_model, fgd_model, iters, mode)
        else:
            has_fg = bool(((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)).any())
            has_bg = bool(((gc_mask == cv2.GC_BGD) | (gc_mask == cv2.GC_PR_BGD)).any())
            if not (has_fg and has_bg):
                return np.zeros((h, w), dtype=np.uint8)
            cv2.grabCut(bgr, gc_mask, None, bgd_model, fgd_model, max(2, iters - 1), mode)
        return np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)

    def _warp_mask_by_dis(prev_bgr, cur_bgr, prev_mask):
        """Non-rigid dense DIS optical-flow propagation (handles rotation, bending arms, zoom)."""
        if int((prev_mask > 127).sum()) < 10:
            return prev_mask
        g_prev = cv2.cvtColor(prev_bgr, cv2.COLOR_BGR2GRAY)
        g_cur = cv2.cvtColor(cur_bgr, cv2.COLOR_BGR2GRAY)
        # Backward flow cur -> prev lets remap pull exact pixels from prev_mask into cur frame
        flow_cur_to_prev = _compute_dis_flow(g_cur, g_prev)
        warped = _warp_array_by_flow(prev_mask, flow_cur_to_prev, is_binary=True)
        # Guard against degenerate warp losing >85% of mask area; fallback to PyrLK translation
        prev_area = int((prev_mask > 127).sum())
        warped_area = int((warped > 127).sum())
        if warped_area >= max(10, int(0.15 * prev_area)):
            return warped
        ys, xs = np.nonzero(prev_mask > 127)
        step = max(1, xs.size // 200)
        p0 = np.stack([xs[::step], ys[::step]], axis=1).astype(np.float32).reshape(-1, 1, 2)
        p1, st, _ = cv2.calcOpticalFlowPyrLK(g_prev, g_cur, p0, None, winSize=(21, 21), maxLevel=3)
        good = st.reshape(-1) == 1
        if int(good.sum()) < 4:
            return prev_mask
        disp = p1.reshape(-1, 2)[good] - p0.reshape(-1, 2)[good]
        dx, dy = float(np.median(disp[:, 0])), float(np.median(disp[:, 1]))
        M = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]], dtype=np.float32)
        return cv2.warpAffine(prev_mask, M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)

    masks[ref_frame] = _run_gc(imgs[ref_frame], cur_roi, prev_mask=None, use_seeds=True)
    for i in range(ref_frame + 1, n):
        shifted = _warp_mask_by_dis(imgs[i - 1], imgs[i], masks[i - 1])
        masks[i] = _run_gc(imgs[i], cur_roi, prev_mask=shifted)
    for i in range(ref_frame - 1, -1, -1):
        shifted = _warp_mask_by_dis(imgs[i + 1], imgs[i], masks[i + 1])
        masks[i] = _run_gc(imgs[i], cur_roi, prev_mask=shifted)
    return masks


def _segment_color_sequence(
    records: list[dict[str, Any]],
    *,
    target_rgb: tuple[int, int, int] | None = None,
    points: Sequence[tuple[float, float]] = (),
    roi: tuple[int, int, int, int] | None = None,
    color_space: str = "lab",
    color_tol: float = 22.0,
) -> list[Any]:
    cv2, np = _cv2_np()
    imgs = []
    for rec in records:
        bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"Could not decode frame: {rec['file']}")
        imgs.append(bgr)

    h, w = imgs[0].shape[:2]
    if target_rgb is not None:
        ref_bgr = np.uint8([[[target_rgb[2], target_rgb[1], target_rgb[0]]]])
    elif points:
        samples = []
        for px, py in points:
            ix = max(0, min(w - 1, int(round(px))))
            iy = max(0, min(h - 1, int(round(py))))
            samples.append(imgs[0][iy, ix].astype(np.float32))
        mean_bgr = np.mean(samples, axis=0)
        ref_bgr = np.uint8([[np.clip(mean_bgr, 0, 255)]])
    else:
        raise ValueError("backend=color requires --target-rgb or --points to sample color")

    cs = str(color_space).lower()
    if cs == "lab":
        ref_val = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2Lab)[0, 0].astype(np.float32)
    elif cs == "hsv":
        ref_val = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2HSV)[0, 0].astype(np.float32)
    elif cs == "bgr":
        ref_val = ref_bgr[0, 0].astype(np.float32)
    else:
        raise ValueError(f"Unsupported --color-space {color_space!r}; choose lab, hsv, or bgr")

    roi_mask = None
    if roi is not None:
        rx, ry, rw, rh = _clamp_roi(roi, w, h)
        roi_mask = np.zeros((h, w), dtype=np.uint8)
        roi_mask[ry:ry + rh, rx:rx + rw] = 255

    masks: list[Any] = []
    for bgr in imgs:
        if cs == "lab":
            arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2Lab).astype(np.float32)
            dist = np.linalg.norm(arr - ref_val, axis=2)
        elif cs == "hsv":
            arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
            dh = np.abs(arr[:, :, 0] - ref_val[0])
            dh = np.minimum(dh, 180.0 - dh) * 2.0
            ds = arr[:, :, 1] - ref_val[1]
            dv = arr[:, :, 2] - ref_val[2]
            dist = np.sqrt(dh * dh + ds * ds + dv * dv)
        else:
            arr = bgr.astype(np.float32)
            dist = np.linalg.norm(arr - ref_val, axis=2)
        m = (dist <= float(color_tol)).astype(np.uint8) * 255
        if roi_mask is not None:
            m = cv2.bitwise_and(m, roi_mask)
        masks.append(m)
    return masks


def _segment_diff_sequence(
    records: list[dict[str, Any]],
    *,
    clean_plate: str | Path | None = None,
    ref_frame: int = 0,
    diff_thresh: float = 24.0,
    roi: tuple[int, int, int, int] | None = None,
) -> list[Any]:
    cv2, np = _cv2_np()
    imgs = []
    for rec in records:
        bgr = cv2.imread(str(rec["file"]), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"Could not decode frame: {rec['file']}")
        imgs.append(bgr)

    h, w = imgs[0].shape[:2]
    if clean_plate is not None:
        cp = cv2.imread(str(clean_plate), cv2.IMREAD_COLOR)
        if cp is None:
            raise ValueError(f"Could not read --clean-plate: {clean_plate}")
        if cp.shape[:2] != (h, w):
            raise ValueError(f"--clean-plate size {cp.shape[1]}x{cp.shape[0]} != frame size {w}x{h}")
        bg = cp.astype(np.float32)
    else:
        if not (0 <= ref_frame < len(imgs)):
            raise ValueError(f"ref_frame {ref_frame} out of range [0..{len(imgs) - 1}]")
        bg = imgs[ref_frame].astype(np.float32)

    roi_mask = None
    if roi is not None:
        rx, ry, rw, rh = _clamp_roi(roi, w, h)
        roi_mask = np.zeros((h, w), dtype=np.uint8)
        roi_mask[ry:ry + rh, rx:rx + rw] = 255

    masks: list[Any] = []
    for bgr in imgs:
        diff = np.linalg.norm(bgr.astype(np.float32) - bg, axis=2)
        m = (diff >= float(diff_thresh)).astype(np.uint8) * 255
        if roi_mask is not None:
            m = cv2.bitwise_and(m, roi_mask)
        masks.append(m)
    return masks


def _vectorize_mask_adaptive(
    mask,
    *,
    epsilon: float = 1.5,
    max_vertices: int = 240,
    p_scale: int = 1,
    min_area: float = 16.0,
    vector_backend: str = "opencv",
    tmp_dir: Path | None = None,
    alpha_mask=None,
    threshold: int = 127,
    sign_roi: tuple[float, float, float, float] | None = None,
    outside_epsilon: float | None = None,
) -> dict[str, Any]:
    """Vectorize a binary or continuous-alpha uint8 mask to ASS drawing enforcing a vertex budget."""
    import cv2
    from shape_ops import mask_file_to_ass, mask_to_ass, mask_to_ass_bezier

    if vector_backend in ("vtracer", "auto"):
        try:
            if tmp_dir is not None:
                tp = tmp_dir / "_vtracer_tmp.png"
                cv2.imwrite(str(tp), mask)
                res = mask_file_to_ass(tp, backend=vector_backend, scale=p_scale, epsilon=epsilon, min_area=min_area, precision=0)
                if res.get("backend") == "vtracer":
                    st = _drawing_stats(res.get("drawing", ""), p_scale=p_scale)
                    res["vertex_count"] = st["vertex_count"]
                    res["epsilon_used"] = float(epsilon)
                    res["bbox"] = st["bbox"]
                    return res
        except ImportError:
            if vector_backend == "vtracer":
                raise

    if vector_backend == "bezier":
        src = alpha_mask if alpha_mask is not None else mask
        eps_used = max(0.25, float(epsilon))
        best_res: dict[str, Any] | None = None
        best_stats: dict[str, Any] | None = None
        for _ in range(8):
            vec = mask_to_ass_bezier(
                src,
                epsilon=eps_used,
                scale=p_scale,
                threshold=int(threshold),
                min_area=min_area,
                precision=0,
                sign_roi=sign_roi,
                outside_epsilon=outside_epsilon,
            )
            st = _drawing_stats(vec.get("drawing", ""), p_scale=p_scale)
            best_res = vec
            best_stats = st
            if max_vertices <= 0 or st["vertex_count"] <= max_vertices or not vec.get("drawing"):
                break
            eps_used = max(0.5, eps_used * 1.45)
        assert best_res is not None and best_stats is not None
        best_res["backend"] = "bezier"
        best_res["vertex_count"] = best_stats["vertex_count"]
        best_res["epsilon_used"] = round(eps_used, 3)
        best_res["bbox"] = best_stats["bbox"]
        return best_res

    eps = max(0.0, float(epsilon))
    best_res = None
    best_stats = None
    eps_used = eps
    for _ in range(8):
        vec = mask_to_ass(mask, epsilon=eps_used, scale=p_scale, threshold=int(threshold), min_area=min_area, precision=0)
        st = _drawing_stats(vec.get("drawing", ""), p_scale=p_scale)
        best_res = vec
        best_stats = st
        if max_vertices <= 0 or st["vertex_count"] <= max_vertices or not vec.get("drawing"):
            break
        eps_used = max(0.5, eps_used * 1.45)

    assert best_res is not None and best_stats is not None
    best_res["backend"] = "opencv"
    best_res["vertex_count"] = best_stats["vertex_count"]
    best_res["epsilon_used"] = round(eps_used, 3)
    best_res["bbox"] = best_stats["bbox"]
    return best_res


# ---------------------------------------------------------------------------
# Stage-0 Subject Discovery (SoM Proposals), Depth-Order Gating & Safe-Zones
# ---------------------------------------------------------------------------

_SOM_PALETTE = [
    (255, 72, 64),
    (0, 224, 176),
    (255, 196, 0),
    (80, 176, 255),
    (224, 96, 255),
    (120, 240, 80),
    (255, 136, 48),
    (140, 160, 255),
]


def _box_overlap_ratio(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    """Return intersection / area(box_a) for [x, y, w, h] boxes."""
    ax0, ay0, aw, ah = [float(v) for v in box_a]
    bx0, by0, bw, bh = [float(v) for v in box_b]
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax0 + aw, bx0 + bw), min(ay0 + ah, by0 + bh)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    return (iw * ih) / max(1e-9, aw * ah)


def _box_iou_xywh(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    ax0, ay0, aw, ah = [float(v) for v in box_a]
    bx0, by0, bw, bh = [float(v) for v in box_b]
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax0 + aw, bx0 + bw), min(ay0 + ah, by0 + bh)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    return inter / max(1e-9, aw * ah + bw * bh - inter)


def resolve_proposal_selection(
    proposals_doc: dict[str, Any],
    select_ids: Sequence[str],
) -> dict[str, Any]:
    """Pure-Python resolver: convert selected SoM mark IDs (e.g. ['M1','M3']) to ROI + pos/neg seed points."""
    wanted = {str(s).strip().upper() for s in select_ids if str(s).strip()}
    if not wanted:
        raise ValueError("--select must specify at least one proposal ID (e.g. M1 or M1,M2)")
    all_props = list(proposals_doc.get("proposals", []))
    by_id = {str(p.get("id", "")).strip().upper(): p for p in all_props}
    missing = sorted(wanted - set(by_id.keys()))
    if missing:
        raise ValueError(f"Unknown proposal IDs in --select: {missing}; available={sorted(by_id.keys())}")

    selected = [by_id[k] for k in sorted(wanted)]
    unselected = [p for k, p in by_id.items() if k not in wanted]

    x0 = min(int(p["bbox"][0]) for p in selected)
    y0 = min(int(p["bbox"][1]) for p in selected)
    x1 = max(int(p["bbox"][0]) + int(p["bbox"][2]) for p in selected)
    y1 = max(int(p["bbox"][1]) + int(p["bbox"][3]) for p in selected)
    union_roi = (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    pos_pts = [(float(p["centroid"][0]), float(p["centroid"][1])) for p in selected]
    # Add negative seeds only from non-overlapping unselected marks outside all selected boxes
    neg_pts: list[tuple[float, float]] = []
    for up in unselected:
        ux, uy = float(up["centroid"][0]), float(up["centroid"][1])
        inside_any = any(
            int(sp["bbox"][0]) <= ux <= int(sp["bbox"][0]) + int(sp["bbox"][2])
            and int(sp["bbox"][1]) <= uy <= int(sp["bbox"][1]) + int(sp["bbox"][3])
            for sp in selected
        )
        if not inside_any:
            neg_pts.append((ux, uy))

    return {
        "selected_ids": sorted(wanted),
        "roi": union_roi,
        "points": pos_pts,
        "neg_points": neg_pts,
        "ref_frame": int(proposals_doc.get("ref_frame", 0)),
    }


def run_discover(
    frames_dir: str | Path,
    out_dir: str | Path,
    *,
    sign_roi: tuple[int, int, int, int] | None = None,
    ref_frame: int | None = None,
    model_path: str | Path | None = None,
    arch: str = "auto",
    detector_models: Sequence[str | Path] = (),
    min_area: float = 144.0,
    max_proposals: int = 16,
    ruler_grid: int = 100,
    fps: float = 24000.0 / 1001.0,
    force: bool = False,
) -> dict[str, Any]:
    """Stage-0 Subject Discovery: auto-propose subjects/parts, export SoM marks & annotated grounding PNG."""
    cv2, np = _cv2_np()
    from motion_track import discover_frames

    out_p = Path(out_dir).resolve()
    if out_p.exists() and any(out_p.iterdir()) and not force:
        raise ValueError(f"Discovery output dir not empty: {out_p} (pass --force to overwrite)")
    out_p.mkdir(parents=True, exist_ok=True)

    records = discover_frames(frames_dir, fallback_fps=fps)
    if not records:
        raise ValueError("No frames found for discovery")

    # Load frames lazily for reference selection (subsample up to 24 frames if long clip)
    n = len(records)
    sample_step = max(1, n // 24)
    sample_idxs = list(range(0, n, sample_step))
    sample_imgs = []
    for idx in sample_idxs:
        im = cv2.imread(str(records[idx]["file"]), cv2.IMREAD_COLOR)
        if im is None:
            raise ValueError(f"Could not decode frame: {records[idx]['file']}")
        sample_imgs.append(im)
    h, w = sample_imgs[0].shape[:2]

    # Pick ref_frame automatically as peak-activity frame inside sign_roi (or whole frame)
    if ref_frame is None:
        if len(sample_imgs) >= 2:
            med_bg = np.median(np.stack(sample_imgs, axis=0), axis=0).astype(np.float32)
            rx, ry, rw, rh = _clamp_roi(sign_roi, w, h) if sign_roi is not None else (0, 0, w, h)
            best_i = 0
            best_score = -1.0
            for k, im in enumerate(sample_imgs):
                diff = np.linalg.norm(im[ry:ry + rh, rx:rx + rw].astype(np.float32) - med_bg[ry:ry + rh, rx:rx + rw], axis=2)
                sc = float(diff.mean())
                if sc > best_score:
                    best_score = sc
                    best_i = k
            chosen_ref = sample_idxs[best_i]
        else:
            chosen_ref = 0
    else:
        chosen_ref = max(0, min(n - 1, int(ref_frame)))

    ref_bgr = cv2.imread(str(records[chosen_ref]["file"]), cv2.IMREAD_COLOR)
    if ref_bgr is None:
        raise ValueError(f"Could not decode ref frame: {records[chosen_ref]['file']}")

    raw_props: list[dict[str, Any]] = []
    sources_used: list[str] = []

    # 1. Optional DeepGHS anime ONNX part detectors (person / head / face / hand)
    for dm in detector_models:
        dm_p = Path(dm)
        if not dm_p.is_file():
            continue
        try:
            from occlusion_clip import detect_anime_parts_onnx
            dets = detect_anime_parts_onnx(ref_bgr, dm_p)
            sources_used.append(f"detector:{dm_p.name}")
            for d in dets:
                bx, by, bw, bh = [int(v) for v in d["bbox"]]
                if bw * bh < float(min_area):
                    continue
                raw_props.append({
                    "label": str(d.get("label", "subject")),
                    "source": f"onnx_detector:{dm_p.stem}",
                    "score": float(d.get("score", 0.8)),
                    "priority": 3,
                    "bbox": [bx, by, bw, bh],
                    "centroid": [round(bx + bw * 0.5, 2), round(by + bh * 0.5, 2)],
                    "area_px": int(bw * bh),
                })
        except ImportError:
            pass

    # 2. Optional BiRefNet-ToonOut / ISNetIS ONNX foreground mask proposals
    if model_path and Path(model_path).is_file():
        try:
            import onnxruntime as ort  # type: ignore[import-not-found]
            from occlusion_clip import detect_model_arch, segment_frame_onnx
            sess = ort.InferenceSession(str(Path(model_path).resolve()), providers=["CPUExecutionProvider"])
            resolved_arch = detect_model_arch(model_path, arch=arch, session=sess)
            fg_m = segment_frame_onnx(ref_bgr, sess, arch=resolved_arch, threshold=0.5, model_path=model_path)
            sources_used.append(f"onnx_seg:{resolved_arch}")
            n_lbl, _, stats, cents = cv2.connectedComponentsWithStats((fg_m > 127).astype(np.uint8), connectivity=8)
            for lbl in range(1, n_lbl):
                area = int(stats[lbl, cv2.CC_STAT_AREA])
                if area < float(min_area):
                    continue
                bx = int(stats[lbl, cv2.CC_STAT_LEFT])
                by = int(stats[lbl, cv2.CC_STAT_TOP])
                bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
                bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
                raw_props.append({
                    "label": "fg_subject",
                    "source": f"onnx_seg:{resolved_arch}",
                    "score": 0.9,
                    "priority": 2,
                    "bbox": [bx, by, bw, bh],
                    "centroid": [round(float(cents[lbl][0]), 2), round(float(cents[lbl][1]), 2)],
                    "area_px": area,
                })
        except ImportError:
            pass

    # 3. Motion-blob proposals (temporal median clean-plate diff across sampled frames)
    if len(sample_imgs) >= 2:
        med_bg = np.median(np.stack(sample_imgs, axis=0), axis=0).astype(np.float32)
        diff = np.linalg.norm(ref_bgr.astype(np.float32) - med_bg, axis=2)
        thr = max(18.0, float(np.percentile(diff, 88)))
        m_blob = (diff >= thr).astype(np.uint8) * 255
        k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        m_blob = cv2.morphologyEx(m_blob, cv2.MORPH_CLOSE, k_close)
        m_blob = cv2.morphologyEx(m_blob, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        n_lbl, _, stats, cents = cv2.connectedComponentsWithStats((m_blob > 127).astype(np.uint8), connectivity=8)
        sources_used.append("motion_blobs")
        for lbl in range(1, n_lbl):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            if area < float(min_area) or area > int(0.85 * w * h):
                continue
            bx = int(stats[lbl, cv2.CC_STAT_LEFT])
            by = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            raw_props.append({
                "label": "motion_subject",
                "source": "motion_blobs",
                "score": round(min(0.95, 0.55 + 0.4 * (area / max(1.0, 0.25 * w * h))), 4),
                "priority": 1,
                "bbox": [bx, by, bw, bh],
                "centroid": [round(float(cents[lbl][0]), 2), round(float(cents[lbl][1]), 2)],
                "area_px": area,
            })

    # 4. Border-contrast LAB saliency fallback (handles static / single-frame discovery)
    if len(raw_props) < 3:
        lab = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2Lab).astype(np.float32)
        border_px = np.concatenate([lab[0, :, :], lab[-1, :, :], lab[:, 0, :], lab[:, -1, :]], axis=0)
        bg_med = np.median(border_px, axis=0)
        sal = np.linalg.norm(lab - bg_med, axis=2)
        thr_s = max(18.0, float(np.percentile(sal, 85)))
        s_blob = (sal >= thr_s).astype(np.uint8) * 255
        s_blob = cv2.morphologyEx(s_blob, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        n_lbl, _, stats, cents = cv2.connectedComponentsWithStats((s_blob > 127).astype(np.uint8), connectivity=8)
        sources_used.append("lab_saliency")
        for lbl in range(1, n_lbl):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            if area < float(min_area) or area > int(0.85 * w * h):
                continue
            bx = int(stats[lbl, cv2.CC_STAT_LEFT])
            by = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            raw_props.append({
                "label": "salient_region",
                "source": "lab_saliency",
                "score": round(min(0.85, 0.45 + 0.35 * (area / max(1.0, 0.25 * w * h))), 4),
                "priority": 0,
                "bbox": [bx, by, bw, bh],
                "centroid": [round(float(cents[lbl][0]), 2), round(float(cents[lbl][1]), 2)],
                "area_px": area,
            })

    # Deduplicate overlapping proposals keeping higher priority / score
    raw_props.sort(key=lambda p: (int(p["priority"]), float(p["score"]), int(p["area_px"])), reverse=True)
    dedup: list[dict[str, Any]] = []
    for cand in raw_props:
        if any(_box_iou_xywh(cand["bbox"], prev["bbox"]) > 0.72 and cand["label"] == prev["label"] for prev in dedup):
            continue
        if sign_roi is not None:
            ov_sign = _box_overlap_ratio(sign_roi, cand["bbox"])
            ov_cand = _box_overlap_ratio(cand["bbox"], sign_roi)
            cand["sign_roi_overlap"] = round(max(ov_sign, ov_cand), 4)
        else:
            cand["sign_roi_overlap"] = 0.0
        dedup.append(cand)

    # Rank: proposals overlapping sign_roi first, then priority & score
    dedup.sort(
        key=lambda p: (1 if p["sign_roi_overlap"] > 0.01 else 0, float(p["sign_roi_overlap"]), int(p["priority"]), float(p["score"])),
        reverse=True,
    )
    dedup = dedup[: max(1, int(max_proposals))]

    proposals: list[dict[str, Any]] = []
    som_marks: list[dict[str, Any]] = []
    for idx, item in enumerate(dedup):
        mid = f"M{idx + 1}"
        col = _SOM_PALETTE[idx % len(_SOM_PALETTE)]
        bx, by, bw, bh = item["bbox"]
        cx, cy = item["centroid"]
        prop_entry = {
            "id": mid,
            "label": item["label"],
            "source": item["source"],
            "score": item["score"],
            "bbox": [bx, by, bw, bh],
            "centroid": [cx, cy],
            "area_px": item["area_px"],
            "sign_roi_overlap": item["sign_roi_overlap"],
            "color_rgb": list(col),
            "segment_hint": f"--proposals {out_p / 'proposals.json'} --select {mid}",
            "colab_roto_hint": f"--ref-frame {chosen_ref} --box {bx},{by},{bw},{bh} --points {int(round(cx))},{int(round(cy))}",
        }
        proposals.append(prop_entry)
        som_marks.append({
            "id": f"{mid}:{item['label']}",
            "x": float(bx),
            "y": float(by),
            "w": float(bw),
            "h": float(bh),
            "color": list(col),
        })

    # Render clean annotated Set-of-Mark discovery sheet with dedicated top header bar
    header_h = 28
    canvas = np.full((h + header_h, w, 3), (22, 26, 34), dtype=np.uint8)
    vis = ref_bgr.copy()
    step = max(32, int(ruler_grid))
    for gx in range(step, w, step):
        cv2.line(vis, (gx, 0), (gx, h - 1), (90, 120, 110), 1)
        cv2.putText(vis, str(gx), (gx + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (180, 235, 220), 1, cv2.LINE_AA)
    for gy in range(step, h, step):
        cv2.line(vis, (0, gy), (w - 1, gy), (90, 120, 110), 1)
        cv2.putText(vis, str(gy), (2, gy + 11), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (180, 235, 220), 1, cv2.LINE_AA)
    if sign_roi is not None:
        sx, sy, sw, sh = _clamp_roi(sign_roi, w, h)
        cv2.rectangle(vis, (sx, sy), (sx + sw, sy + sh), (255, 220, 0), 2)
        cv2.putText(vis, "SIGN_ROI", (sx + 3, max(14, sy - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 235, 100), 1, cv2.LINE_AA)
    for prop in proposals:
        bx, by, bw, bh = prop["bbox"]
        cx, cy = int(round(prop["centroid"][0])), int(round(prop["centroid"][1]))
        r_c, g_c, b_c = prop["color_rgb"]
        bgr_c = (b_c, g_c, r_c)
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), bgr_c, 2)
        cv2.circle(vis, (cx, cy), 4, bgr_c, -1)
        badge = f"{prop['id']} {prop['label']}"
        ty = max(16, by - 4)
        (tw, th_t), _ = cv2.getTextSize(badge, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        cv2.rectangle(vis, (bx, max(0, ty - th_t - 4)), (min(w - 1, bx + tw + 6), min(h - 1, ty + 2)), (18, 20, 28), -1)
        cv2.putText(vis, badge, (bx + 3, ty - 1), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)

    hdr_text = f"DISCOVER ref=f{chosen_ref} | {w}x{h} | proposals={len(proposals)} | sources={','.join(sources_used)}"
    cv2.putText(canvas, hdr_text, (10, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (235, 245, 255), 1, cv2.LINE_AA)
    canvas[header_h:, :] = vis
    som_png = out_p / "discovery_som.png"
    cv2.imwrite(str(som_png), canvas)

    som_json = out_p / "som_marks.json"
    som_json.write_text(json.dumps({"marks": som_marks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    payload = {
        "schema": "ass-studio.subject-proposals.v1",
        "frames_dir": str(Path(frames_dir).resolve()),
        "ref_frame": int(chosen_ref),
        "ref_frame_file": str(records[chosen_ref]["file"]),
        "video_size": [int(w), int(h)],
        "sign_roi": list(sign_roi) if sign_roi is not None else None,
        "sources_used": sources_used,
        "proposal_count": len(proposals),
        "proposals": proposals,
        "som_marks_json": str(som_json),
        "discovery_som_png": str(som_png),
    }
    props_json = out_p / "proposals.json"
    props_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    payload["proposals_json"] = str(props_json)
    return payload


def evaluate_depth_order_gate(
    subject_mask,
    sign_roi: tuple[int, int, int, int],
    *,
    depth_map=None,
    prev_bgr=None,
    cur_bgr=None,
    depth_margin: float = 0.03,
    depth_higher_is_closer: bool = True,
    gate_mode: str = "auto",
) -> dict[str, Any]:
    """Decide whether segmented subject is IN FRONT OF sign (foreground -> clip) or BEHIND sign (background -> skip).

    Supports:
    - `depth`: compares median normalized depth in `(subject ∩ sign_roi)` vs `(sign_roi \\ subject)`.
    - `flow`: local CPU fallback checking optical-flow discontinuity between subject and sign background.
    - `off`: always passes as foreground.
    """
    mode = str(gate_mode or "off").lower()
    if mode == "off":
        return {"is_foreground": True, "method": "off", "confidence": 1.0, "delta": None}

    cv2, np = _cv2_np()
    h, w = subject_mask.shape[:2]
    sx, sy, sw, sh = _clamp_roi(sign_roi, w, h)
    subj_in = (subject_mask[sy:sy + sh, sx:sx + sw] > 127)
    bg_in = ~subj_in
    n_subj = int(subj_in.sum())
    n_bg = int(bg_in.sum())
    if n_subj < 12:
        return {"is_foreground": False, "method": mode, "confidence": 1.0, "delta": 0.0, "reason": "no_sign_overlap"}
    if n_bg < 12:
        return {"is_foreground": True, "method": mode, "confidence": 0.5, "delta": None, "reason": "full_sign_covered"}

    if mode in ("depth", "auto") and depth_map is not None:
        dm = depth_map.astype(np.float32)
        if dm.shape[:2] != (h, w):
            dm = cv2.resize(dm, (w, h), interpolation=cv2.INTER_LINEAR)
        # Normalize depth map to [0, 1] robustly across frame (fallback to min/max if flat)
        d_lo, d_hi = float(np.percentile(dm, 2)), float(np.percentile(dm, 98))
        if d_hi - d_lo < 1e-4:
            d_lo, d_hi = float(dm.min()), float(dm.max())
        denom = max(1e-6, d_hi - d_lo)
        dm_norm = np.clip((dm - d_lo) / denom, 0.0, 1.0)
        roi_d = dm_norm[sy:sy + sh, sx:sx + sw]
        subj_med = float(np.median(roi_d[subj_in]))
        bg_med = float(np.median(roi_d[bg_in]))
        # Positive `delta` always means subject is CLOSER than sign background
        delta = (subj_med - bg_med) if depth_higher_is_closer else (bg_med - subj_med)
        is_fg = bool(delta >= -abs(float(depth_margin)))
        # High confidence when |delta| exceeds margin clearly
        conf = round(min(1.0, abs(delta) / max(1e-4, float(depth_margin) * 2.0)), 4)
        return {
            "is_foreground": is_fg,
            "method": "depth",
            "depth_higher_is_closer": bool(depth_higher_is_closer),
            "subject_depth_med": round(subj_med, 4),
            "sign_bg_depth_med": round(bg_med, 4),
            "delta": round(delta, 4),
            "confidence": conf,
        }

    if mode in ("flow", "auto") and prev_bgr is not None and cur_bgr is not None:
        g0 = cv2.cvtColor(prev_bgr[sy:sy + sh, sx:sx + sw], cv2.COLOR_BGR2GRAY)
        g1 = cv2.cvtColor(cur_bgr[sy:sy + sh, sx:sx + sw], cv2.COLOR_BGR2GRAY)
        flow = _compute_dis_flow(g0, g1)
        f_subj = flow[subj_in]
        f_bg = flow[bg_in]
        med_s = np.median(f_subj, axis=0)
        med_b = np.median(f_bg, axis=0)
        rel_motion = float(np.linalg.norm(med_s - med_b))
        # Boundary motion discontinuity: pixels inside subject boundary move differently from sign
        # Note: flow-only cannot prove behind-sign unless subject is strictly static with background moving over it.
        is_fg = True
        if rel_motion > 1.2:
            # Check gradient correlation on sign vs subject: if bg has stronger parallax than subject, may be behind
            mag_s = float(np.linalg.norm(med_s))
            mag_b = float(np.linalg.norm(med_b))
            if mag_b > 2.5 and mag_s < 0.35 * mag_b:
                is_fg = False
        return {
            "is_foreground": is_fg,
            "method": "flow",
            "rel_motion_px": round(rel_motion, 3),
            "delta": round(rel_motion, 3),
            "confidence": round(min(1.0, rel_motion / 3.0), 4),
        }

    return {"is_foreground": True, "method": "passthrough", "confidence": 0.0, "delta": None}


def _load_depth_maps_for_frames(
    depth_dir: str | Path,
    records: Sequence[dict[str, Any]],
    *,
    depth_convention: str = "auto",
) -> tuple[dict[int, Any], bool]:
    """Load per-frame depth arrays from a `surface_depth_worker.py` output dir or PNG/NPY directory."""
    cv2, np = _cv2_np()
    ddir = Path(depth_dir).resolve()
    higher_is_closer = True
    manifest_p = ddir / "depth_manifest.json"
    frame_files: dict[int, Path] = {}
    if manifest_p.is_file():
        mdoc = json.loads(manifest_p.read_text(encoding="utf-8"))
        backend_name = str(mdoc.get("backend", "")).lower()
        if "moge" in backend_name or "metric" in str(mdoc.get("depth_convention", "")).lower():
            higher_is_closer = False
        for item in mdoc.get("frames", []):
            fi = int(item.get("frame_index_0based", item.get("frame_index", 0)))
            dp = item.get("depth_npy") or item.get("depth_png") or item.get("file")
            if dp:
                p = Path(dp)
                if not p.is_absolute():
                    p = (ddir / p).resolve()
                if p.is_file():
                    frame_files[fi] = p
    if not frame_files and ddir.is_dir():
        cands = sorted(p for p in ddir.iterdir() if p.is_file() and p.suffix.lower() in ({".npy"} | _IMAGE_EXTS))
        for idx, rec in enumerate(records):
            if idx < len(cands):
                frame_files[int(rec["frame_index_0based"])] = cands[idx]

    if depth_convention == "disparity":
        higher_is_closer = True
    elif depth_convention == "metric":
        higher_is_closer = False

    loaded: dict[int, Any] = {}
    for fi, fp in frame_files.items():
        if fp.suffix.lower() == ".npy":
            loaded[fi] = np.load(str(fp))
        else:
            im = cv2.imread(str(fp), cv2.IMREAD_UNCHANGED)
            if im is not None:
                loaded[fi] = im[:, :, 0] if im.ndim == 3 else im
    return loaded, higher_is_closer


def evaluate_subject_quality_gate(
    frames: Sequence[dict[str, Any]],
    play_res: Sequence[int],
    *,
    max_vertices: int = 240,
) -> dict[str, Any]:
    """Pure-Python Subject Quality Gate (`PASS` | `WARN` | `FAIL`) with actionable agent hints."""
    prx, pry = int(play_res[0]), int(play_res[1])
    active_flags = [bool(f.get("active")) for f in frames]
    verts = [int(f.get("vertex_count", 0)) for f in frames if f.get("active")]
    entry_frames: list[int] = []
    exit_frames: list[int] = []
    mid_ious: list[float] = []
    low_iou_frames: list[int] = []
    area_jitters: list[float] = []
    vertex_over_budget: list[int] = []
    gated_bg_frames: list[int] = []

    for i, f in enumerate(frames):
        fi = int(f["frame_index_0based"])
        if f.get("gated_by_depth_order"):
            gated_bg_frames.append(fi)
        if i > 0 and not active_flags[i - 1] and active_flags[i]:
            entry_frames.append(fi)
        if i > 0 and active_flags[i - 1] and not active_flags[i]:
            exit_frames.append(fi)
        if active_flags[i] and int(f.get("vertex_count", 0)) > int(max_vertices) > 0:
            vertex_over_budget.append(fi)
        if active_flags[i] and i > 0 and active_flags[i - 1]:
            if f.get("iou_prev") is not None:
                val = float(f["iou_prev"])
                mid_ious.append(val)
                if val < 0.30:
                    low_iou_frames.append(fi)
            a_prev = max(1, int(frames[i - 1].get("area_px", 0)))
            a_cur = max(1, int(f.get("area_px", 0)))
            area_jitters.append(abs(a_cur - a_prev) / float(max(a_prev, a_cur)))

    empty_spikes: list[int] = []
    for i in range(1, len(frames) - 1):
        if active_flags[i - 1] and not active_flags[i] and active_flags[i + 1]:
            empty_spikes.append(int(frames[i]["frame_index_0based"]))

    oob_frames: list[int] = []
    for f in frames:
        bb = f.get("bbox")
        if bb and (bb[0] < -2 or bb[1] < -2 or bb[2] > prx + 2 or bb[3] > pry + 2):
            oob_frames.append(int(f["frame_index_0based"]))

    verts_sorted = sorted(verts)
    ious_sorted = sorted(mid_ious)
    jit_sorted = sorted(area_jitters)
    p95_verts = verts_sorted[int(0.95 * (len(verts_sorted) - 1))] if verts_sorted else 0
    p05_iou = ious_sorted[int(0.05 * (len(ious_sorted) - 1))] if ious_sorted else None
    p95_jitter = jit_sorted[int(0.95 * (len(jit_sorted) - 1))] if jit_sorted else 0.0

    warnings: list[str] = []
    agent_hints: list[str] = []
    hard_fail = False

    if oob_frames:
        hard_fail = True
        warnings.append(f"oob_frames: {oob_frames} (mask bbox outside PlayRes {prx}x{pry})")
        agent_hints.append("Re-run segment with matching --play-res or --ass so contours stay inside PlayRes.")
    if empty_spikes:
        warnings.append(f"empty_spike_frames: {empty_spikes} (1-frame dropout between active frames)")
        agent_hints.append("Enable --temporal-window 3 (flow-warped) or --cadence-dedup to heal 1-frame mask dropouts.")
    if low_iou_frames:
        warnings.append(f"low_mid_span_iou: min={ious_sorted[0]:.4f} < 0.30 at frames {low_iou_frames}")
        agent_hints.append("Tracking jumped mid-span; consider --track-cc, --neg-points, or Colab GPU SAM 2.1/SAMURAI roto.")
    if p95_jitter > 0.35 and len(area_jitters) >= 3:
        warnings.append(f"high_area_jitter: p95={p95_jitter:.3f} > 0.35")
        agent_hints.append("Mask silhouette is boiling; enable --cadence-dedup, --vector-backend bezier --p-scale 2, or MatAnyone 2.")
    if vertex_over_budget:
        warnings.append(f"vertex_budget_exceeded: {len(vertex_over_budget)} frames > {max_vertices} vertices")
        agent_hints.append("Use --vector-backend bezier with --sign-roi adaptive simplification or increase --epsilon.")

    status = "FAIL" if hard_fail else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "entry_frames": entry_frames,
        "exit_frames": exit_frames,
        "empty_spike_frames": empty_spikes,
        "low_iou_frames": low_iou_frames,
        "oob_frames": oob_frames,
        "vertex_over_budget_frames": vertex_over_budget,
        "gated_background_frames": gated_bg_frames,
        "iou_prev_min": round(ious_sorted[0], 4) if ious_sorted else None,
        "iou_prev_p05": round(p05_iou, 4) if p05_iou is not None else None,
        "area_jitter_p95": round(p95_jitter, 4),
        "vertex_count_p95": int(p95_verts),
        "vertex_count_max": max(verts_sorted) if verts_sorted else 0,
        "warnings": warnings,
        "agent_hints": agent_hints,
    }


def compute_safe_zones(
    proposals_doc: dict[str, Any],
    *,
    protect_labels: Sequence[str] = ("face", "head", "mouth", "eye", "hand", "fg_subject", "person"),
    margin_px: int = 16,
    check_box: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Pure-Python safe-zone calculator to avoid placing signs/dialogue over character faces or active subjects."""
    w, h = [int(v) for v in proposals_doc.get("video_size", [1920, 1080])]
    wanted = {str(lbl).strip().lower() for lbl in protect_labels if str(lbl).strip()}
    protected_boxes: list[dict[str, Any]] = []
    for prop in proposals_doc.get("proposals", []):
        lbl = str(prop.get("label", "")).strip().lower()
        if wanted and lbl not in wanted:
            continue
        bx, by, bw, bh = [int(v) for v in prop["bbox"]]
        px0 = max(0, bx - int(margin_px))
        py0 = max(0, by - int(margin_px))
        px1 = min(w, bx + bw + int(margin_px))
        py1 = min(h, by + bh + int(margin_px))
        protected_boxes.append({
            "id": prop.get("id"),
            "label": lbl,
            "raw_bbox": [bx, by, bw, bh],
            "padded_bbox": [px0, py0, max(1, px1 - px0), max(1, py1 - py0)],
        })

    # Compute largest unobstructed full-width top/bottom and full-height left/right margins
    if protected_boxes:
        min_x = min(b["padded_bbox"][0] for b in protected_boxes)
        min_y = min(b["padded_bbox"][1] for b in protected_boxes)
        max_x = max(b["padded_bbox"][0] + b["padded_bbox"][2] for b in protected_boxes)
        max_y = max(b["padded_bbox"][1] + b["padded_bbox"][3] for b in protected_boxes)
    else:
        min_x, min_y, max_x, max_y = w, h, 0, 0

    bands = {
        "top_strip": [0, 0, w, max(0, min_y)],
        "bottom_strip": [0, min(h, max_y), w, max(0, h - max_y)],
        "left_strip": [0, 0, max(0, min_x), h],
        "right_strip": [min(w, max_x), 0, max(0, w - max_x), h],
    }
    best_band = max(bands.items(), key=lambda kv: kv[1][2] * kv[1][3])[0]

    collision_report = None
    if check_box is not None and len(check_box) == 4:
        cb = [float(v) for v in check_box]
        hits = []
        for pb in protected_boxes:
            ov = _box_overlap_ratio(cb, pb["padded_bbox"])
            if ov > 0.0:
                hits.append({"id": pb["id"], "label": pb["label"], "overlap_ratio": round(ov, 4), "bbox": pb["padded_bbox"]})
        collision_report = {
            "candidate_box": [int(round(v)) for v in cb],
            "collides": bool(hits),
            "hit_count": len(hits),
            "hits": hits,
        }

    return {
        "schema": "ass-studio.subject-safe-zones.v1",
        "video_size": [w, h],
        "margin_px": int(margin_px),
        "protected_count": len(protected_boxes),
        "protected_regions": protected_boxes,
        "clear_strips": bands,
        "recommended_strip": best_band,
        "check_box_result": collision_report,
    }


def _probe_backends(model_path: str | None = None, detector_models: Sequence[str] = ()) -> dict[str, Any]:
    caps: dict[str, Any] = {}
    for mod in ("cv2", "numpy", "PIL", "onnxruntime", "vtracer", "shapely", "pathops", "torch", "sam2", "sam3"):
        try:
            __import__(mod)
            caps[mod] = True
        except ImportError:
            caps[mod] = False
    model_exists = bool(model_path and Path(model_path).is_file())
    det_ready = [str(p) for p in detector_models if p and Path(p).is_file()]
    caps["isnetis_model_exists"] = model_exists
    caps["onnx_model_exists"] = model_exists
    caps["detector_models_ready"] = det_ready
    caps["bezier_vectorizer"] = True
    caps["local_backends"] = {
        "masks": bool(caps["cv2"] and caps["numpy"]),
        "grabcut": bool(caps["cv2"] and caps["numpy"]),
        "color": bool(caps["cv2"] and caps["numpy"]),
        "diff": bool(caps["cv2"] and caps["numpy"]),
        "isnetis": bool(caps["cv2"] and caps["numpy"] and caps["onnxruntime"] and model_exists),
        "birefnet": bool(caps["cv2"] and caps["numpy"] and caps["onnxruntime"] and model_exists),
        "sam2_local": bool(caps["torch"] and caps["sam2"]),
        "sam3_local": bool(caps["torch"] and caps["sam3"]),
    }
    caps["boolean_backend"] = "pathops" if caps["pathops"] else ("shapely" if caps["shapely"] else ("raster" if caps["cv2"] else "none"))
    return caps


def cmd_probe(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    det_list = [s.strip() for s in str(getattr(args, "detector_models", "") or "").split(",") if s.strip()]
    caps = _probe_backends(args.model, detector_models=det_list)
    rec_backend = "grabcut"
    if caps["local_backends"]["birefnet"] and args.model and any(k in Path(args.model).name.lower() for k in ("birefnet", "toonout")):
        rec_backend = "birefnet"
    elif caps["local_backends"]["isnetis"]:
        rec_backend = "isnetis"
    elif caps["local_backends"]["sam3_local"]:
        rec_backend = "sam3_local"
    elif caps["local_backends"]["sam2_local"]:
        rec_backend = "sam2_local"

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
    max_vertices: int = 240,
    p_scale: int = 1,
    vector_backend: str = "opencv",
    play_res: tuple[int, int] | None = None,
    fps: float = 24000.0 / 1001.0,
    save_masks_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run Stage 2+3: object segmentation, cadence dedup, flow stabilization, depth gating & vectorization."""
    import tempfile
    cv2, np = _cv2_np()
    from motion_track import discover_frames

    backend = str(backend).lower()
    if backend not in ("grabcut", "color", "diff", "isnetis", "birefnet", "masks"):
        raise ValueError(
            f"Unsupported backend {backend!r}; choose grabcut, color, diff, isnetis, birefnet, or masks"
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
            })
        if frames_dir is not None and (cadence_dedup or flow_temporal or occlusion_gate in ("flow", "auto")):
            loaded_bgr = []
            for r in records:
                im = cv2.imread(str(r["file"]), cv2.IMREAD_COLOR)
                if im is not None:
                    loaded_bgr.append(im)
            if len(loaded_bgr) == len(records):
                imgs_bgr = loaded_bgr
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
                active_records, target_rgb=target_rgb, points=points, roi=roi,
                color_space=color_space, color_tol=color_tol,
            )
            uniq_alphas = [None] * len(uniq_masks)
        elif backend == "diff":
            uniq_masks = _segment_diff_sequence(
                active_records, clean_plate=clean_plate, ref_frame=active_ref,
                diff_thresh=diff_thresh, roi=roi,
            )
            uniq_alphas = [None] * len(uniq_masks)
        elif backend in ("isnetis", "birefnet"):
            if not model_path:
                raise ValueError(f"backend={backend} requires --model path/to/model.onnx")
            from occlusion_clip import detect_model_arch, segment_frame_onnx
            try:
                import onnxruntime as ort  # type: ignore[import-not-found]
            except ImportError as exc:
                raise ImportError("onnxruntime is required for ONNX segmentation. Install: pip install onnxruntime") from exc
            mpath = Path(model_path).resolve()
            if not mpath.is_file():
                raise FileNotFoundError(f"ONNX model not found: {mpath}")
            sess = ort.InferenceSession(str(mpath), providers=["CPUExecutionProvider"])
            eff_arch = "birefnet" if backend == "birefnet" else detect_model_arch(mpath, arch=arch, session=sess)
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
    proc_masks: list[Any] = []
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

    # Stage 3c: Depth-order gating + PlayRes scaling + adaptive vectorization (+ optional soft bands).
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

            uniq_key = frame_to_unique_pos[idx_f] if (frame_to_unique_pos is not None and not gated_bg) else None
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
                    cached_vec_by_unique[uniq_key] = dict(vec)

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
            frames_out.append(entry)

    q_gate = evaluate_subject_quality_gate(frames_out, [int(target_w), int(target_h)], max_vertices=max_vertices)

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
            "max_vertices": int(max_vertices),
            "vector_backend": vector_backend,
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

    if is_existing_fbf:
        # Map 1-based line number -> list of replacement lines (supports multi-band expansion in-place)
        fbf_replacements: dict[int, list[str]] = {}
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
        if fold:
            for ev in target_events:
                if ev.line in fbf_replacements:
                    generated_lines.extend(fbf_replacements[ev.line])
                else:
                    generated_lines.append(out_lines[ev.line - 1])
                removed_line_nos.add(ev.line)
        elif fbf_replacements:
            rebuilt_lines: list[str] = []
            for idx_ln, ln_txt in enumerate(out_lines, 1):
                if idx_ln in fbf_replacements:
                    rebuilt_lines.extend(fbf_replacements[idx_ln])
                else:
                    rebuilt_lines.append(ln_txt)
            out_lines = rebuilt_lines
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

    gate = evaluate_subject_quality_gate(frames, [prx, pry], max_vertices=eff_max_verts)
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

    report = {
        "schema": "ass-studio.object-clip-qa.v1",
        "frame_count": len(frames),
        "active_frame_count": active_count,
        "empty_frame_count": len(frames) - active_count,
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

    p_probe = sub.add_parser("probe", help="Stage 1: inspect ASS, frames, and segmentation backends")
    p_probe.add_argument("--ass", help="Target .ass file")
    p_probe.add_argument("--frames-dir", help="Extracted frames directory (or frames.json)")
    p_probe.add_argument("--model", help="Optional path to local BiRefNet/ToonOut or ISNet-IS ONNX")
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
    p_disc.add_argument("--arch", choices=["auto", "birefnet", "isnetis"], default="auto")
    p_disc.add_argument("--detector-models", help="Comma-separated anime part YOLO ONNX paths (person/head/face/hand)")
    p_disc.add_argument("--min-area", type=float, default=144.0)
    p_disc.add_argument("--max-proposals", type=int, default=16)
    p_disc.add_argument("--ruler-grid", type=int, default=100)
    p_disc.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_disc.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(p_disc)
    agent_io.add_schema_arg(p_disc)

    p_seg = sub.add_parser("segment", help="Stage 2+3: segment object, stabilize, depth-gate, scale to PlayRes, vectorize")
    p_seg.add_argument("--frames-dir", help="Directory of video frames (or frames.json)")
    p_seg.add_argument("--backend", choices=["grabcut", "color", "diff", "isnetis", "birefnet", "masks"])
    p_seg.add_argument("--proposals", help="Stage-0 proposals.json from `object_clip.py discover`")
    p_seg.add_argument("--select", help="Comma-separated Set-of-Mark IDs from --proposals (e.g. M1,M2)")
    p_seg.add_argument("--roi", help="Target object bbox x,y,w,h")
    p_seg.add_argument("--sign-roi", help="Sign ROI x,y,w,h to intersect masks & enable adaptive simplification")
    p_seg.add_argument("--points", help="Positive seed points x1,y1;x2,y2")
    p_seg.add_argument("--neg-points", help="Negative seed points x1,y1;x2,y2")
    p_seg.add_argument("--target-rgb", help="Target RGB color r,g,b or #RRGGBB (backend=color)")
    p_seg.add_argument("--color-space", choices=["lab", "hsv", "bgr"], default="lab")
    p_seg.add_argument("--color-tol", type=float, default=22.0)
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
    p_seg.add_argument("--max-vertices", type=int, default=240)
    p_seg.add_argument("--p-scale", type=int, default=1, choices=[1, 2, 3])
    p_seg.add_argument("--vector-backend", choices=["opencv", "bezier", "vtracer", "auto"], default="opencv")
    p_seg.add_argument("--play-res", help="Target ASS PlayRes WxH (overrides --ass)")
    p_seg.add_argument("--ass", help="Optional .ass file to read PlayResX/PlayResY automatically")
    p_seg.add_argument("--fps", type=float, default=24000.0 / 1001.0)
    p_seg.add_argument("--save-masks-dir", help="Optional directory to save stabilized mask PNGs")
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
    p_app.add_argument("--p-scale", type=int, choices=[1, 2, 3])
    p_app.add_argument("--fps", type=float)
    p_app.add_argument("--pts-tol-ms", type=float, default=25.0)
    p_app.add_argument("--no-coalesce", action="store_true")
    p_app.add_argument("--allow-time-tags", action="store_true")
    p_app.add_argument("--fold", action="store_true", help="Wrap output events in 04_CLIP Aegisub fold")
    p_app.add_argument("--fold-title", help="Custom fold header title")
    p_app.add_argument("--fold-expanded", action="store_true", help="Emit fold expanded instead of collapsed")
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
            "Expected subcommand: probe, discover, segment, apply, qa, or safe-zones",
            schema_cmd="python3 scripts/object_clip.py --schema",
        )

    try:
        if args.command == "probe":
            rep, rc = cmd_probe(args)
            agent_io.emit_json(rep, compact=args.compact)
            return rc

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
                max_vertices=args.max_vertices,
                p_scale=args.p_scale,
                vector_backend=args.vector_backend,
                play_res=play_res,
                fps=args.fps,
                save_masks_dir=args.save_masks_dir,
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
            agent_io.emit_json(rep, compact=args.compact, report_path=Path(args.out_dir) / "qa_report.json")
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
