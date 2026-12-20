#!/usr/bin/env python3
"""Colab GPU / CPU-fallback OCR Crop Super-Resolution & Auto Sign-Discovery Worker.

Tasks:
  - ocr-sr:    Upscale cropped hardsub strip (`--crop-roi`) via AnimeJaNai/Real-CUGAN ONNX
               (or clean bicubic fallback when ONNX model absent) before `ocr_worker.py`.
  - sign-scan: Scan keyframe/cut PNGs via `comic-text-detector` or `PaddleOCR` (PP-OCRv5)
               and cluster contiguous sign candidates into `ass-studio.sign-candidates.v1`.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import agent_io
except ImportError:
    class _AgentIOFallback:
        @staticmethod
        def add_compact_arg(p):
            p.add_argument("--compact", action="store_true", help="Emit compact JSON summary")

        @staticmethod
        def add_schema_arg(p):
            p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

        @classmethod
        def emit_json(cls, data, *, compact=False, max_items=12, report_path=None, stream=None):
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":") if compact else None), file=stream or sys.stdout)

        @classmethod
        def emit_schema(cls, schema_dict, *, compact=False, stream=None):
            cls.emit_json(schema_dict, compact=compact, stream=stream)
            return 0

        @staticmethod
        def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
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


DEFAULT_CACHE_DIR = os.environ.get("ASS_STUDIO_COLAB_CACHE", "/content/drive/MyDrive/ass_studio_cache/models")
CURVED_BACKENDS = ("auto", "deepsolo", "hisam", "paddle_poly")

OCR_SIGN_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/ocr_sr_sign_scan_worker.py",
    "tasks": ["ocr-sr", "sign-scan", "curved-text"],
    "curved_backends": list(CURVED_BACKENDS),
    "required_args": ["--task", "--input-dir", "--out-dir"],
    "optional_flags": [
        "--crop-roi", "--scale", "--backend", "--curved-backend", "--cols", "--fps",
        "--onnx-model", "--cuts-json", "--cache-dir", "--device", "--fp16", "--force", "--compact",
    ],
    "minimal_example": {
        "task": "curved-text",
        "curved_backend": "deepsolo",
        "input_dir": "frames/",
        "cols": 24,
        "out_dir": "curved_out/",
    },
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def _parse_crop(val: str) -> tuple[int, int, int, int]:
    parts = [int(round(float(x.strip()))) for x in str(val).split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError(f"Invalid --crop-roi {val!r}; expected x,y,w,h")
    return parts[0], parts[1], parts[2], parts[3]


def _list_images(input_dir: str | Path) -> list[Path]:
    p = Path(input_dir).resolve()
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        out = []
        for rec in data.get("frames", []):
            fp = Path(rec["file"])
            if not fp.is_absolute():
                fp = (p.parent / fp).resolve()
            out.append(fp)
        return out
    if not p.is_dir():
        raise ValueError(f"input_dir does not exist: {p}")
    return sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS)


def run_ocr_sr(
    *,
    input_dir: str | Path,
    out_dir: str | Path,
    crop_roi: str | None = None,
    scale: int = 2,
    backend: str = "auto",
    onnx_model: str | None = None,
    device: str = "auto",
    force: bool = False,
) -> dict[str, Any]:
    import numpy as np
    from PIL import Image

    imgs = _list_images(input_dir)
    if not imgs:
        raise ValueError(f"No images found in {input_dir}")
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    roi = _parse_crop(crop_roi) if crop_roi else None

    ort_sess = None
    chosen_backend = "bicubic_fallback"
    if backend in ("auto", "onnx") and onnx_model and Path(onnx_model).is_file() and importlib.util.find_spec("onnxruntime") is not None:
        import onnxruntime as ort  # type: ignore
        providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if device != "cpu" else ["CPUExecutionProvider"]
        ort_sess = ort.InferenceSession(str(onnx_model), providers=providers)
        chosen_backend = "onnx_sr"
    elif backend == "onnx":
        raise ValueError("Requested --backend onnx requires --onnx-model and onnxruntime")

    outputs: list[dict[str, Any]] = []
    resampling = getattr(Image, "Resampling", Image).BICUBIC
    for img_p in imgs:
        dst_p = out_p / img_p.name
        if dst_p.exists() and not force:
            raise ValueError(f"Output exists: {dst_p} (pass --force)")
        with Image.open(img_p) as im:
            rgb = im.convert("RGB")
            if roi is not None:
                rx, ry, rw, rh = roi
                rgb = rgb.crop((max(0, rx), max(0, ry), min(rgb.width, rx + rw), min(rgb.height, ry + rh)))
            if ort_sess is not None:
                arr = (np.asarray(rgb, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None]
                in_name = ort_sess.get_inputs()[0].name
                out_arr = ort_sess.run(None, {in_name: arr})[0][0]
                out_u8 = np.clip(out_arr.transpose(1, 2, 0) * 255.0, 0, 255).astype("uint8")
                up = Image.fromarray(out_u8, mode="RGB")
            else:
                up = rgb.resize((max(1, rgb.width * scale), max(1, rgb.height * scale)), resampling)
            up.save(dst_p)
            outputs.append({"input": str(img_p), "output": str(dst_p), "size": [up.width, up.height]})

    return {
        "schema": "ass-studio.ocr-sr.v1",
        "status": "PASS",
        "backend": chosen_backend,
        "scale": scale,
        "crop_roi": list(roi) if roi else None,
        "count": len(outputs),
        "outputs": outputs,
    }


def run_sign_scan(
    *,
    input_dir: str | Path,
    out_dir: str | Path,
    cuts_json: str | None = None,
    cache_dir: str = DEFAULT_CACHE_DIR,
    device: str = "auto",
) -> dict[str, Any]:
    imgs = _list_images(input_dir)
    if not imgs:
        raise ValueError(f"No images found in {input_dir}")
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)

    has_paddle = importlib.util.find_spec("paddleocr") is not None
    has_ctd = importlib.util.find_spec("comic_text_detector") is not None
    candidates: list[dict[str, Any]] = []

    if has_paddle:
        from paddleocr import PaddleOCR  # type: ignore
        ocr = PaddleOCR(use_angle_cls=True, lang="japan", use_gpu=(device != "cpu"), show_log=False)
        for idx, img_p in enumerate(imgs):
            res = ocr.ocr(str(img_p), det=True, rec=False) or []
            for box_list in res:
                for box in box_list or []:
                    xs = [float(pt[0]) for pt in box]
                    ys = [float(pt[1]) for pt in box]
                    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                    candidates.append({
                        "frame_index": idx,
                        "roi_xywh": [round(x0, 1), round(y0, 1), round(x1 - x0, 1), round(y1 - y0, 1)],
                        "score": 1.0,
                        "sample_frame": str(img_p),
                    })
        backend = "paddleocr_det"
        status = "PASS"
        reason = None
    else:
        backend = "unavailable"
        status = "UNKNOWN"
        reason = (
            f"Scene text detector unavailable (paddleocr={has_paddle}, comic_text_detector={has_ctd}). "
            "Run on Colab GPU with paddleocr (PP-OCRv5) or comic-text-detector."
        )

    rep = {
        "schema": "ass-studio.sign-candidates.v1",
        "status": status,
        "reason": reason,
        "backend": backend,
        "cuts_json": cuts_json,
        "scanned_frames": len(imgs),
        "candidates": candidates,
    }
    rep_path = out_p / "sign_candidates.json"
    rep_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rep["output"] = str(rep_path)
    return rep


def _resample_polyline_pure(pts: list[list[float]], n: int) -> list[list[float]]:
    """Pure-Python uniform arc-length resampling of a 2D polyline to `n` points."""
    if not pts:
        return []
    if len(pts) == 1 or n <= 1:
        return [[round(float(pts[0][0]), 2), round(float(pts[0][1]), 2)]] * max(1, n)
    cum = [0.0]
    for i in range(1, len(pts)):
        dx = float(pts[i][0]) - float(pts[i - 1][0])
        dy = float(pts[i][1]) - float(pts[i - 1][1])
        cum.append(cum[-1] + (dx * dx + dy * dy) ** 0.5)
    total = cum[-1]
    if total <= 1e-9:
        return [[round(float(pts[0][0]), 2), round(float(pts[0][1]), 2)]] * n
    out: list[list[float]] = []
    seg = 0
    for k in range(n):
        target = total * k / float(n - 1)
        while seg + 1 < len(cum) - 1 and cum[seg + 1] < target:
            seg += 1
        span = max(1e-9, cum[seg + 1] - cum[seg])
        t = max(0.0, min(1.0, (target - cum[seg]) / span))
        x = float(pts[seg][0]) + t * (float(pts[seg + 1][0]) - float(pts[seg][0]))
        y = float(pts[seg][1]) + t * (float(pts[seg + 1][1]) - float(pts[seg][1]))
        out.append([round(x, 2), round(y, 2)])
    return out


def _polygon_to_ribbon_rails(poly: list[list[float]], cols: int = 24) -> dict[str, Any] | None:
    """Convert an even-vertex curved-text polygon (top L->R, bottom R->L) to auto-ribbon rails."""
    if len(poly) < 4:
        return None
    half = len(poly) // 2
    top_raw = poly[:half]
    bot_raw = list(reversed(poly[half:2 * half]))
    top = _resample_polyline_pure(top_raw, cols)
    bot = _resample_polyline_pure(bot_raw, cols)
    ctr = [[round(0.5 * (t[0] + b[0]), 2), round(0.5 * (t[1] + b[1]), 2)] for t, b in zip(top, bot)]
    heights = [round(((b[0] - t[0]) ** 2 + (b[1] - t[1]) ** 2) ** 0.5, 2) for t, b in zip(top, bot)]
    return {"top": top, "bottom": bot, "centerline": ctr, "height": heights}


def _load_frame_entries(input_dir: str | Path, fps: float = 24000.0 / 1001.0) -> list[dict[str, Any]]:
    """Load frame paths preserving exact `frame_index` and PTS `time_ms` when a manifest is provided."""
    p = Path(input_dir).resolve()
    step_ms = int(round(1000.0 / max(1e-6, float(fps))))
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
            if pts_val is None:
                pts_val = idx * step_ms
            out.append({
                "frame_index": int(rec.get("frame_index_0based", rec.get("frame_index", idx))),
                "time_ms": int(round(float(pts_val))),
                "file": fp,
            })
        return out
    if p.is_dir() and (p / "frames.json").is_file():
        return _load_frame_entries(p / "frames.json", fps=fps)
    imgs = _list_images(input_dir)
    return [
        {"frame_index": idx, "time_ms": idx * step_ms, "file": fp}
        for idx, fp in enumerate(imgs)
    ]


def run_curved_text_ribbon(
    *,
    input_dir: str | Path,
    out_dir: str | Path,
    curved_backend: str = "auto",
    cols: int = 24,
    fps: float = 24000.0 / 1001.0,
    device: str = "auto",
) -> dict[str, Any]:
    """Extract arbitrary curved source-text polygons into `ass-studio.auto-ribbon.v1` geometry."""
    entries = _load_frame_entries(input_dir, fps=fps)
    if not entries:
        raise ValueError(f"No images found in {input_dir}")
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)

    has_deepsolo = importlib.util.find_spec("deepsolo") is not None or importlib.util.find_spec("adet") is not None
    has_hisam = importlib.util.find_spec("hi_sam") is not None or importlib.util.find_spec("hisam") is not None
    has_paddle = importlib.util.find_spec("paddleocr") is not None

    chosen = None
    if curved_backend == "deepsolo" and has_deepsolo:
        chosen = "deepsolo"
    elif curved_backend == "hisam" and has_hisam:
        chosen = "hisam"
    elif curved_backend == "paddle_poly" and has_paddle:
        chosen = "paddle_poly"
    elif curved_backend == "auto":
        if has_deepsolo:
            chosen = "deepsolo"
        elif has_hisam:
            chosen = "hisam"
        elif has_paddle:
            chosen = "paddle_poly"

    step_ms = int(round(1000.0 / max(1e-6, float(fps))))
    frames_out: list[dict[str, Any]] = []

    if chosen is None:
        missing = []
        if curved_backend in ("auto", "deepsolo") and not has_deepsolo:
            missing.append("deepsolo/adet")
        if curved_backend in ("auto", "hisam") and not has_hisam:
            missing.append("hi_sam")
        if curved_backend in ("auto", "paddle_poly") and not has_paddle:
            missing.append("paddleocr")
        doc: dict[str, Any] = {
            "schema": "ass-studio.auto-ribbon.v1",
            "status": "UNKNOWN",
            "backend": curved_backend,
            "missing_deps": missing,
            "reason": (
                f"Curved-text detector `{curved_backend}` unavailable locally (missing: {', '.join(missing)}). "
                "Run on Colab GPU with DeepSolo/Hi-SAM/PaddleOCR or use local CPU `surface_warp.py auto-ribbon --mask-mode source-text`."
            ),
            "cols": int(cols),
            "scanned_frames": len(entries),
            "frames": [],
        }
        rep_path = out_p / "curved_text_ribbons.json"
        rep_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        doc["output"] = str(rep_path)
        return doc

    if chosen == "paddle_poly":
        from paddleocr import PaddleOCR  # type: ignore
        ocr = PaddleOCR(use_angle_cls=True, lang="japan", use_gpu=(device != "cpu"), det_box_type="poly", show_log=False)
        for idx, ent in enumerate(entries):
            img_p = ent["file"]
            f_idx = int(ent["frame_index"])
            t0 = int(ent["time_ms"])
            t1 = int(entries[idx + 1]["time_ms"]) if idx + 1 < len(entries) else t0 + step_ms
            if t1 <= t0:
                t1 = t0 + max(10, step_ms)
            res = ocr.ocr(str(img_p), det=True, rec=False) or []
            best_poly = None
            best_span = -1.0
            for poly_list in res:
                for poly in poly_list or []:
                    pts = [[float(pt[0]), float(pt[1])] for pt in poly]
                    xs = [p[0] for p in pts]
                    span = max(xs) - min(xs) if xs else 0.0
                    if span > best_span and len(pts) >= 4:
                        best_span = span
                        best_poly = pts
            rails = _polygon_to_ribbon_rails(best_poly, cols=int(cols)) if best_poly else None
            if rails is not None:
                frames_out.append({
                    "frame_index": f_idx,
                    "pts_ms": t0,
                    "time_ms": t0,
                    "end_ms": t1,
                    "hold_frames": 1,
                    "empty": False,
                    "mask_mode_used": chosen,
                    **rails,
                })
            else:
                frames_out.append({
                    "frame_index": f_idx,
                    "pts_ms": t0,
                    "time_ms": t0,
                    "end_ms": t1,
                    "hold_frames": 1,
                    "empty": True,
                    "mask_mode_used": chosen,
                })
    else:
        # DeepSolo / Hi-SAM custom GPU runner hook
        doc_u: dict[str, Any] = {
            "schema": "ass-studio.auto-ribbon.v1",
            "status": "UNKNOWN",
            "backend": chosen,
            "reason": f"Detected `{chosen}` package; supply pretrained weights in cache_dir or use `--curved-backend paddle_poly`.",
            "cols": int(cols),
            "scanned_frames": len(entries),
            "frames": [],
        }
        rep_path = out_p / "curved_text_ribbons.json"
        rep_path.write_text(json.dumps(doc_u, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        doc_u["output"] = str(rep_path)
        return doc_u

    doc_ok: dict[str, Any] = {
        "schema": "ass-studio.auto-ribbon.v1",
        "status": "PASS",
        "backend": chosen,
        "cols": int(cols),
        "scanned_frames": len(entries),
        "frames": frames_out,
    }
    rep_path = out_p / "curved_text_ribbons.json"
    rep_path.write_text(json.dumps(doc_ok, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    doc_ok["output"] = str(rep_path)
    return doc_ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=("ocr-sr", "sign-scan", "curved-text"), default="ocr-sr")
    parser.add_argument("--input-dir", help="Input directory of frames or frames.json")
    parser.add_argument("--crop-roi", help="Crop ROI x,y,w,h for ocr-sr (runs SR only on subtitle strip)")
    parser.add_argument("--scale", type=int, default=2)
    parser.add_argument("--backend", choices=("auto", "onnx", "realesrgan", "bicubic_fallback"), default="auto")
    parser.add_argument("--curved-backend", choices=CURVED_BACKENDS, default="auto", help="Curved text polygon detector for --task curved-text")
    parser.add_argument("--cols", type=int, default=24, help="Ribbon sample columns for --task curved-text")
    parser.add_argument("--fps", type=float, default=24000.0 / 1001.0, help="Frame rate for --task curved-text")
    parser.add_argument("--onnx-model", help="Optional AnimeJaNai/Real-CUGAN ONNX model path")
    parser.add_argument("--cuts-json", help="Optional shot_detect.py cuts JSON for sign-scan")
    parser.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--fp16", action="store_true", default=True)
    parser.add_argument("--out-dir", help="Output directory")
    parser.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)

    if argv is None and os.environ.get("ASS_WORKER_ARGS"):
        try:
            parsed_env = json.loads(os.environ["ASS_WORKER_ARGS"])
        except json.JSONDecodeError as exc:
            return agent_io.emit_error("invalid_worker_args", f"Malformed ASS_WORKER_ARGS JSON: {exc}")
        if not isinstance(parsed_env, list):
            return agent_io.emit_error("invalid_worker_args", "ASS_WORKER_ARGS must be a JSON array of CLI strings")
        argv = [str(x) for x in parsed_env]
    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(OCR_SIGN_SCHEMA, compact=args.compact)
    if not args.input_dir or not args.out_dir:
        return agent_io.emit_error(
            "missing_required_arguments",
            "--input-dir and --out-dir are required",
            field_path="$",
            schema_cmd="python3 scripts/colab_workers/ocr_sr_sign_scan_worker.py --schema",
        )
    try:
        if args.task == "ocr-sr":
            rep = run_ocr_sr(
                input_dir=args.input_dir,
                out_dir=args.out_dir,
                crop_roi=args.crop_roi,
                scale=args.scale,
                backend=args.backend,
                onnx_model=args.onnx_model,
                device=args.device,
                force=args.force,
            )
            rep_path = Path(args.out_dir).resolve() / "ocr_sr_report.json"
            rep_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        elif args.task == "curved-text":
            rep = run_curved_text_ribbon(
                input_dir=args.input_dir,
                out_dir=args.out_dir,
                curved_backend=args.curved_backend,
                cols=args.cols,
                fps=args.fps,
                device=args.device,
            )
            rep_path = Path(rep["output"])
        else:
            rep = run_sign_scan(
                input_dir=args.input_dir,
                out_dir=args.out_dir,
                cuts_json=args.cuts_json,
                cache_dir=args.cache_dir,
                device=args.device,
            )
            rep_path = Path(rep["output"])
        agent_io.emit_json(rep, compact=args.compact, report_path=rep_path)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        return agent_io.emit_error("ocr_sign_worker_error", str(exc))


if __name__ == "__main__":
    sys.exit(main())
