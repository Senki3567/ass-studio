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


OCR_SIGN_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/ocr_sr_sign_scan_worker.py",
    "required_args": ["--task", "--input-dir", "--out-dir"],
    "optional_flags": ["--crop-roi", "--scale", "--backend", "--onnx-model", "--cuts-json", "--cache-dir", "--device", "--fp16", "--force", "--compact"],
    "minimal_example": {
        "task": "ocr-sr",
        "input_dir": "frames/",
        "crop_roi": "120,860,1680,180",
        "scale": 2,
        "backend": "auto",
        "out_dir": "sr_crops/",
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
    cache_dir: str = "/content/drive/MyDrive/ass_studio_cache/models",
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=("ocr-sr", "sign-scan"), default="ocr-sr")
    parser.add_argument("--input-dir", help="Input directory of frames or frames.json")
    parser.add_argument("--crop-roi", help="Crop ROI x,y,w,h for ocr-sr (runs SR only on subtitle strip)")
    parser.add_argument("--scale", type=int, default=2)
    parser.add_argument("--backend", choices=("auto", "onnx", "realesrgan", "bicubic_fallback"), default="auto")
    parser.add_argument("--onnx-model", help="Optional AnimeJaNai/Real-CUGAN ONNX model path")
    parser.add_argument("--cuts-json", help="Optional shot_detect.py cuts JSON for sign-scan")
    parser.add_argument("--cache-dir", default="/content/drive/MyDrive/ass_studio_cache/models")
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--fp16", action="store_true", default=True)
    parser.add_argument("--out-dir", help="Output directory")
    parser.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)

    if argv is None and os.environ.get("ASS_WORKER_ARGS"):
        argv = json.loads(os.environ["ASS_WORKER_ARGS"])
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
