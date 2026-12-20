#!/usr/bin/env python3
"""Shot boundary detection (TransNetV2 ONNX CPU / FFmpeg scdet fallback) & external alass sync wrapper.

Subcommands:
  detect      Detect shot cuts in a video and emit `cuts_ms` JSON directly compatible
              with `ass_tools.py timing-qc --bleed-scene-cuts`. Uses optional local
              `TransNetV2` ONNX on CPU when `--model` + `onnxruntime` are provided,
              otherwise falls back cleanly to zero-dep `ffmpeg scdet`.
  sync-alass  Invoke an externally installed `alass` / `alass-cli` binary (GPL-3.0
              kept strictly external; never bundled) to auto-align an ASS file to a
              reference video/audio or reference subtitle.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Sequence

_SCDET_TIME_RE = re.compile(r"lavfi\.scd\.time:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
_SCDET_SCORE_RE = re.compile(r"lavfi\.scd\.score:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
_ONNX_SESSION_CACHE: dict[tuple[str, int], Any] = {}


def parse_ffmpeg_scdet_output(stderr_text: str) -> list[dict[str, Any]]:
    """Parse FFmpeg `scdet` log lines into sorted cut records `[{"time_ms", "score"}]`."""
    cuts: list[dict[str, Any]] = []
    for line in stderr_text.splitlines():
        tm = _SCDET_TIME_RE.search(line)
        if not tm:
            continue
        t_s = float(tm.group(1))
        sm = _SCDET_SCORE_RE.search(line)
        score = float(sm.group(1)) if sm else None
        cuts.append({
            "time_ms": int(round(t_s * 1000.0)),
            "time_s": round(t_s, 4),
            "score": round(score, 3) if score is not None else None,
        })
    # Deduplicate cuts within 1ms
    dedup: list[dict[str, Any]] = []
    for c in sorted(cuts, key=lambda x: x["time_ms"]):
        if not dedup or c["time_ms"] != dedup[-1]["time_ms"]:
            dedup.append(c)
    return dedup


def detect_shots_ffmpeg(
    video_path: str | Path,
    threshold: float = 10.0,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> dict[str, Any]:
    """Zero-dep FFmpeg `scdet` shot boundary detector."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found on PATH")
    vpath = Path(video_path).resolve()
    if not vpath.is_file():
        raise FileNotFoundError(f"Video file not found: {vpath}")

    cmd = [ffmpeg, "-hide_banner", "-nostats"]
    if start_s is not None:
        cmd.extend(["-ss", str(float(start_s))])
    cmd.extend(["-i", str(vpath)])
    if duration_s is not None:
        cmd.extend(["-t", str(float(duration_s))])
    cmd.extend([
        "-an", "-sn",
        "-vf", f"scdet=threshold={float(threshold)}:sc_pass=0",
        "-f", "null", "-",
    ])
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0 and "lavfi.scd.time" not in proc.stderr:
        raise RuntimeError(f"ffmpeg scdet failed: {proc.stderr.strip()[-400:]}")
    cuts = parse_ffmpeg_scdet_output(proc.stderr)
    offset_ms = int(round((start_s or 0.0) * 1000.0))
    for c in cuts:
        c["time_ms"] += offset_ms
        c["time_s"] = round(c["time_ms"] / 1000.0, 4)
    return {
        "schema": "ass-studio.shot-detect.v1",
        "backend": "ffmpeg_scdet",
        "video": str(vpath),
        "threshold": float(threshold),
        "cut_count": len(cuts),
        "cuts_ms": [c["time_ms"] for c in cuts],
        "cuts": cuts,
    }


def detect_shots_transnetv2_onnx(
    video_path: str | Path,
    model_path: str | Path,
    threshold: float = 0.5,
    fps_fallback: float = 24000.0 / 1001.0,
) -> dict[str, Any]:
    """Optional CPU TransNetV2 ONNX shot boundary detector (48x27 RGB 100-frame sliding window)."""
    mpath = Path(model_path).resolve()
    if not mpath.is_file():
        raise FileNotFoundError(f"TransNetV2 ONNX model not found: {mpath}")
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]
        import numpy as np
    except ImportError as exc:
        raise ImportError(
            "onnxruntime and numpy are required for TransNetV2 ONNX shot detection. "
            "Install with: pip install onnxruntime numpy (or omit --model to use ffmpeg scdet)."
        ) from exc

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found on PATH for raw 48x27 frame decoding")
    vpath = Path(video_path).resolve()
    if not vpath.is_file():
        raise FileNotFoundError(f"Video file not found: {vpath}")

    # Probe nominal FPS via ffprobe if available
    fps = float(fps_fallback)
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        p = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate",
             "-of", "default=noprint_wrappers=1:nokey=1", str(vpath)],
            capture_output=True, text=True,
        )
        rate = p.stdout.strip()
        if "/" in rate:
            num, den = rate.split("/", 1)
            if float(den) > 0 and float(num) > 0:
                fps = float(num) / float(den)

    cmd = [
        ffmpeg, "-v", "error", "-i", str(vpath),
        "-an", "-sn", "-vf", "scale=48:27", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ]
    raw = subprocess.check_output(cmd)
    frame_bytes = 48 * 27 * 3
    n_frames = len(raw) // frame_bytes
    if n_frames == 0:
        return {
            "schema": "ass-studio.shot-detect.v1",
            "backend": "transnetv2_onnx",
            "video": str(vpath),
            "model": str(mpath),
            "threshold": float(threshold),
            "cut_count": 0,
            "cuts_ms": [],
            "cuts": [],
        }
    frames = np.frombuffer(raw[:n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, 27, 48, 3)

    cache_key = (str(mpath), mpath.stat().st_mtime_ns)
    sess = _ONNX_SESSION_CACHE.get(cache_key)
    if sess is None:
        sess = ort.InferenceSession(str(mpath), providers=["CPUExecutionProvider"])
        _ONNX_SESSION_CACHE[cache_key] = sess
    inp_spec = sess.get_inputs()[0]
    inp_dtype = np.float32 if "float" in str(inp_spec.type).lower() else np.uint8

    # Sliding window: 100 frames with 25-frame padding on each side (50-frame stride)
    preds = np.zeros(n_frames, dtype=np.float32)
    pad_start = np.repeat(frames[:1], 25, axis=0)
    pad_end = np.repeat(frames[-1:], 75, axis=0)
    padded = np.concatenate([pad_start, frames, pad_end], axis=0)

    for start in range(0, n_frames, 50):
        window = padded[start:start + 100]
        if len(window) < 100:
            extra = np.repeat(window[-1:], 100 - len(window), axis=0)
            window = np.concatenate([window, extra], axis=0)
        batch = window[None, ...].astype(inp_dtype)
        out = sess.run(None, {inp_spec.name: batch})[0]
        scores = np.squeeze(out).reshape(-1)
        # Apply sigmoid if logits
        if float(scores.max()) > 1.0 or float(scores.min()) < 0.0:
            scores = 1.0 / (1.0 + np.exp(-np.clip(scores, -20.0, 20.0)))
        end_idx = min(n_frames, start + 50)
        preds[start:end_idx] = scores[25:25 + (end_idx - start)]

    cuts: list[dict[str, Any]] = []
    in_cut = False
    for idx, prob in enumerate(preds):
        if prob >= float(threshold) and not in_cut:
            t_ms = int(round((idx / fps) * 1000.0))
            cuts.append({"frame": idx, "time_ms": t_ms, "time_s": round(t_ms / 1000.0, 4), "score": round(float(prob), 4)})
            in_cut = True
        elif prob < float(threshold) * 0.5:
            in_cut = False

    return {
        "schema": "ass-studio.shot-detect.v1",
        "backend": "transnetv2_onnx",
        "video": str(vpath),
        "model": str(mpath),
        "fps": round(fps, 6),
        "threshold": float(threshold),
        "cut_count": len(cuts),
        "cuts_ms": [c["time_ms"] for c in cuts],
        "cuts": cuts,
    }


def run_alass_sync(
    reference_path: str | Path,
    input_sub: str | Path,
    output_sub: str | Path,
    *,
    split_penalty: float | None = None,
    no_split: bool = False,
    alass_bin: str | None = None,
) -> dict[str, Any]:
    """Invoke external `alass` / `alass-cli` binary (GPL-3.0 kept strictly external)."""
    binary = alass_bin or shutil.which("alass") or shutil.which("alass-cli")
    if not binary:
        raise FileNotFoundError(
            "External `alass` / `alass-cli` binary not found on PATH. "
            "Install alass separately (e.g. cargo install alass-cli) to use sync-alass."
        )
    ref_p = Path(reference_path).resolve()
    in_p = Path(input_sub).resolve()
    out_p = Path(output_sub).resolve()
    if not ref_p.is_file():
        raise FileNotFoundError(f"Reference file not found: {ref_p}")
    if not in_p.is_file():
        raise FileNotFoundError(f"Input subtitle not found: {in_p}")
    out_p.parent.mkdir(parents=True, exist_ok=True)

    cmd = [binary]
    if split_penalty is not None:
        cmd.extend(["--split-penalty", str(float(split_penalty))])
    if no_split:
        cmd.append("--no-split")
    cmd.extend([str(ref_p), str(in_p), str(out_p)])

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"alass exited with code {proc.returncode}: {proc.stderr.strip()}")
    return {
        "schema": "ass-studio.sync-alass.v1",
        "binary": binary,
        "reference": str(ref_p),
        "input": str(in_p),
        "output": str(out_p),
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_det = sub.add_parser("detect", help="Detect shot cuts (TransNetV2 ONNX CPU or ffmpeg scdet fallback)")
    p_det.add_argument("video", help="Input video path")
    p_det.add_argument("--model", help="Optional path to local TransNetV2 .onnx model")
    p_det.add_argument("--threshold", type=float, default=None, help="Cut threshold (default 0.5 for TransNetV2, 10.0 for ffmpeg scdet)")
    p_det.add_argument("--start-s", type=float, default=None, help="Optional start time in seconds (ffmpeg backend)")
    p_det.add_argument("--duration-s", type=float, default=None, help="Optional duration in seconds (ffmpeg backend)")
    p_det.add_argument("--output", help="Optional output JSON path")

    p_sync = sub.add_parser("sync-alass", help="Auto-align ASS to reference media/sub via external alass binary")
    p_sync.add_argument("reference", help="Reference video/audio or reference subtitle path")
    p_sync.add_argument("input_sub", help="Input .ass/.srt subtitle path")
    p_sync.add_argument("output_sub", help="Output synced subtitle path")
    p_sync.add_argument("--split-penalty", type=float, default=None)
    p_sync.add_argument("--no-split", action="store_true")
    p_sync.add_argument("--alass-bin", help="Explicit path to alass binary")

    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        agent_io = _common.load_agent_io()
    except ImportError:
        class _AgentIOFallback:
            @staticmethod
            def add_compact_arg(p):
                p.add_argument('--compact', action='store_true', help='Emit compact JSON summary')
            @staticmethod
            def add_schema_arg(p):
                p.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')
            @staticmethod
            def is_compact(flag=False):
                import os as _os
                return bool(flag) or _os.environ.get('ASS_STUDIO_COMPACT', '').strip().lower() in ('1', 'true', 'yes', 'on')
            @classmethod
            def emit_json(cls, data, *, compact=False, max_items=10, report_path=None, stream=None):
                out = stream if stream is not None else sys.stdout
                sep = (',', ':') if cls.is_compact(compact) else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep), file=out)
            @classmethod
            def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                cls.emit_json(schema_dict, compact=compact, stream=stream)
                return 0
        agent_io = _AgentIOFallback
    for _sp in sub.choices.values():
        agent_io.add_compact_arg(_sp)
        if hasattr(agent_io, "add_schema_arg"):
            agent_io.add_schema_arg(_sp)
        else:
            _sp.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

    _sd_schemas = {
        "detect": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shot_detect.py detect",
            "description": "Detect scene cuts via ffmpeg scdet or optional TransNetV2 ONNX.",
            "required_args": ["video"],
            "optional_flags": ["--threshold", "--start-s", "--duration-s", "--model", "--output", "--compact"],
            "minimal_example": "python3 scripts/shot_detect.py detect video.mkv --output cuts.json --compact",
        },
        "sync-alass": {
            "schema": "ass-studio.cli-schema.v1",
            "command": "shot_detect.py sync-alass",
            "description": "Sync subtitle timing against reference video/subtitle via alass.",
            "required_args": ["reference", "input_sub", "output_sub"],
            "optional_flags": ["--split-penalty", "--no-split", "--alass-bin", "--compact"],
            "minimal_example": "python3 scripts/shot_detect.py sync-alass ref.mkv in.ass out.ass --compact",
        },
    }
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv and "--schema" in raw_argv and set(raw_argv).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "shot_detect.py",
                "subcommands": list(_sd_schemas.keys()),
                "minimal_example": "python3 scripts/shot_detect.py detect video.mkv --output cuts.json --compact",
            },
            compact=("--compact" in raw_argv),
        )
    if raw_argv and raw_argv[0] in _sd_schemas and "--schema" in raw_argv[1:] and set(raw_argv[1:]).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(_sd_schemas[raw_argv[0]], compact=("--compact" in raw_argv[1:]))

    args = parser.parse_args(argv)
    if getattr(args, "schema", False) and args.command in _sd_schemas:
        return agent_io.emit_schema(_sd_schemas[args.command], compact=args.compact)
    try:
        if args.command == "detect":
            if args.model:
                try:
                    res = detect_shots_transnetv2_onnx(
                        args.video,
                        args.model,
                        threshold=args.threshold if args.threshold is not None else 0.5,
                    )
                except (ImportError, FileNotFoundError) as exc:
                    print(f"Warning: {exc}; falling back to ffmpeg scdet", file=sys.stderr)
                    fb_thresh = args.threshold if args.threshold is not None else 10.0
                    thresh_reset = False
                    if args.threshold is not None and args.threshold <= 1.0:
                        fb_thresh = 10.0
                        thresh_reset = True
                    res = detect_shots_ffmpeg(
                        args.video,
                        threshold=fb_thresh,
                        start_s=args.start_s,
                        duration_s=args.duration_s,
                    )
                    res["fallback_reason"] = str(exc)
                    if thresh_reset:
                        res["threshold_reset_for_fallback"] = True
            else:
                res = detect_shots_ffmpeg(
                    args.video,
                    threshold=args.threshold if args.threshold is not None else 10.0,
                    start_s=args.start_s,
                    duration_s=args.duration_s,
                )
            if args.output:
                Path(args.output).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            agent_io.emit_json(res, compact=args.compact, report_path=args.output)
            return 0

        res = run_alass_sync(
            args.reference,
            args.input_sub,
            args.output_sub,
            split_penalty=args.split_penalty,
            no_split=args.no_split,
            alass_bin=args.alass_bin,
        )
        agent_io.emit_json(res, compact=args.compact)
        return 0
    except (ValueError, ImportError, FileNotFoundError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
