#!/usr/bin/env python3
"""Colab GPU / CPU-fallback Audio Intelligence worker for ASS Studio.

Stages:
  1. Optional BGM/vocal isolation (`audio-separator` / MelBandRoformer chunked FP16)
  2. Speech gating (`Silero VAD` ONNX/PyTorch)
  3. Forced alignment (`Qwen3-ForcedAligner-0.6B`, fallback `whisperx` / `faster-whisper`)
  4. Optional speaker turn clustering (`pyannote.audio`) marked strictly `advisory_only: true`

Zero heavy imports at module load time so `--help` and `--schema` run offline/0-dep.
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

AUDIO_WORKER_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/audio_align_worker.py",
    "output_schema": "ass-studio.audio-evidence.v1",
    "required_args": ["--audio", "--output"],
    "optional_flags": ["--transcript", "--language", "--skip-bgm-sep", "--diarize", "--cache-dir", "--device", "--fp16", "--force", "--compact"],
    "minimal_example": {
        "audio": "ep01_ja.wav",
        "language": "ja",
        "skip_bgm_sep": False,
        "diarize": False,
        "device": "auto",
        "fp16": True,
        "output": "audio_evidence.json",
    },
}


def probe_audio_backends() -> dict[str, bool]:
    """Inspect optional neural audio libraries without importing heavy runtimes."""
    return {
        "torch": importlib.util.find_spec("torch") is not None,
        "audio_separator": importlib.util.find_spec("audio_separator") is not None,
        "silero_vad": importlib.util.find_spec("silero_vad") is not None,
        "qwen_asr": importlib.util.find_spec("qwen_asr") is not None,
        "whisperx": importlib.util.find_spec("whisperx") is not None,
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "pyannote_audio": importlib.util.find_spec("pyannote.audio") is not None,
    }


def _resolve_device(requested: str) -> str:
    req = str(requested).lower()
    if req in ("cpu", "cuda"):
        return req
    if importlib.util.find_spec("torch") is not None:
        import torch  # type: ignore
        if torch.cuda.is_available():
            return "cuda"
    return "cpu"


def run_audio_alignment(
    audio_path: str | Path,
    *,
    transcript_path: str | Path | None = None,
    language: str = "ja",
    skip_bgm_sep: bool = False,
    bgm_model: str = "model_vocals_mel_band_roformer_sdr_8.42.ckpt",
    diarize: bool = False,
    cache_dir: str = DEFAULT_CACHE_DIR,
    device: str = "auto",
    fp16: bool = True,
) -> dict[str, Any]:
    """Execute staged vocal isolation, VAD, forced alignment, and advisory diarization."""
    audio_p = Path(audio_path).resolve()
    if not audio_p.is_file():
        raise ValueError(f"Audio file does not exist: {audio_p}")

    caps = probe_audio_backends()
    resolved_dev = _resolve_device(device)
    work_audio = audio_p
    stages: dict[str, Any] = {
        "bgm_separation": "skipped" if skip_bgm_sep else "pending",
        "vad": "pending",
        "forced_align": "pending",
        "diarization": "skipped" if not diarize else "pending",
    }

    # Stage 1: BGM separation (MelBandRoformer chunked)
    if not skip_bgm_sep:
        if caps["audio_separator"]:
            from audio_separator.separator import Separator  # type: ignore
            sep = Separator(model_file_dir=cache_dir, output_dir=str(audio_p.parent))
            sep.load_model(bgm_model)
            stems = sep.separate(str(audio_p))
            if stems:
                vocal_cands = [s for s in stems if "vocal" in str(s).lower()]
                work_audio = Path(vocal_cands[0] if vocal_cands else stems[0]).resolve()
            stages["bgm_separation"] = "melband_roformer"
        else:
            stages["bgm_separation"] = "unavailable_skipped"

    # Stage 2: Silero VAD (ONNX / torch CPU-safe)
    vad_spans: list[dict[str, int]] = []
    if caps["silero_vad"]:
        from silero_vad import get_speech_timestamps, load_silero_vad, read_audio  # type: ignore
        model = load_silero_vad(onnx=True)
        wav = read_audio(str(work_audio), sampling_rate=16000)
        ts_list = get_speech_timestamps(wav, model, sampling_rate=16000)
        vad_spans = [
            {"start_ms": int(round(s["start"] * 1000.0 / 16000.0)), "end_ms": int(round(s["end"] * 1000.0 / 16000.0))}
            for s in ts_list
        ]
        stages["vad"] = "silero_vad_onnx"
    else:
        stages["vad"] = "unavailable"

    # Stage 3: Forced alignment / ASR
    segments: list[dict[str, Any]] = []
    transcript_text = ""
    if transcript_path:
        transcript_text = Path(transcript_path).read_text(encoding="utf-8-sig").strip()

    if caps["qwen_asr"]:
        import torch  # type: ignore
        from qwen_asr import Qwen3ForcedAligner  # type: ignore
        dtype = torch.float16 if (fp16 and resolved_dev == "cuda") else torch.float32
        aligner = Qwen3ForcedAligner.from_pretrained(
            "Qwen/Qwen3-ForcedAligner-0.6B",
            cache_dir=cache_dir,
            dtype=dtype,
            device_map=resolved_dev,
        )
        res = aligner.align(audio=str(work_audio), text=transcript_text, language=language)
        for item in res or []:
            segments.append({
                "start_ms": int(round(float(getattr(item, "start_time", 0.0)) * 1000.0)),
                "end_ms": int(round(float(getattr(item, "end_time", 0.0)) * 1000.0)),
                "text": str(getattr(item, "text", "")),
                "words": [],
                "speaker_cluster": None,
                "confidence": None,
                "advisory_only": True,
            })
        stages["forced_align"] = "qwen3_forced_aligner_0.6b"
    elif caps["faster_whisper"]:
        from faster_whisper import WhisperModel  # type: ignore
        compute_type = "float16" if (fp16 and resolved_dev == "cuda") else "int8"
        wm = WhisperModel("small", device=resolved_dev, compute_type=compute_type, download_root=cache_dir)
        seg_iter, _ = wm.transcribe(str(work_audio), language=language, word_timestamps=True, vad_filter=True)
        for s in seg_iter:
            words = [
                {"word": w.word, "start_ms": int(round(w.start * 1000.0)), "end_ms": int(round(w.end * 1000.0))}
                for w in (s.words or [])
            ]
            segments.append({
                "start_ms": int(round(s.start * 1000.0)),
                "end_ms": int(round(s.end * 1000.0)),
                "text": s.text.strip(),
                "words": words,
                "speaker_cluster": None,
                "confidence": round(float(getattr(s, "avg_logprob", 0.0)), 4),
                "advisory_only": True,
            })
        stages["forced_align"] = "faster_whisper_small"
    else:
        stages["forced_align"] = "unavailable"

    # Stage 4: Advisory speaker diarization (NEVER auto-writes Actor)
    if diarize and segments:
        if caps["pyannote_audio"]:
            from pyannote.audio import Pipeline  # type: ignore
            pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", cache_dir=cache_dir)
            diar = pipeline(str(work_audio))
            turns = [(int(round(t.start * 1000.0)), int(round(t.end * 1000.0)), str(spk)) for t, _, spk in diar.itertracks(yield_label=True)]
            for seg in segments:
                best_spk, best_ov = None, 0
                for ts, te, spk in turns:
                    ov = min(seg["end_ms"], te) - max(seg["start_ms"], ts)
                    if ov > best_ov:
                        best_ov, best_spk = ov, spk
                seg["speaker_cluster"] = best_spk
            stages["diarization"] = "pyannote_advisory"
        else:
            stages["diarization"] = "unavailable"

    status = "PASS" if segments or vad_spans else "UNKNOWN"
    reason = None if status == "PASS" else (
        "No ASR/aligner or VAD backend installed; install qwen-asr or faster-whisper + silero-vad (recommended on Colab T4)."
    )
    return {
        "schema": "ass-studio.audio-evidence.v1",
        "status": status,
        "reason": reason,
        "audio": str(audio_p),
        "work_audio": str(work_audio),
        "device": resolved_dev,
        "language": language,
        "advisory_only": True,
        "actor_policy": "Speaker clusters are advisory anchors only; never auto-overwrite ASS Actor without audio review.",
        "capabilities": caps,
        "stages": stages,
        "vad_spans": vad_spans,
        "segments": segments,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", help="Input episode/clip audio (.wav/.flac/.m4a)")
    parser.add_argument("--transcript", help="Optional exact Japanese transcript for forced alignment")
    parser.add_argument("--language", default="ja", help="Language code (default: ja)")
    parser.add_argument("--skip-bgm-sep", action="store_true", help="Skip MelBandRoformer vocal separation (saves quota on clean audio)")
    parser.add_argument("--bgm-model", default="model_vocals_mel_band_roformer_sdr_8.42.ckpt", help="audio-separator model checkpoint name")
    parser.add_argument("--diarize", action="store_true", help="Run advisory pyannote speaker clustering")
    parser.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--fp16", action="store_true", default=True)
    parser.add_argument("--output", help="Output audio_evidence.json path")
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
        return agent_io.emit_schema(AUDIO_WORKER_SCHEMA, compact=args.compact)
    if not args.audio:
        return agent_io.emit_error(
            "missing_audio",
            "--audio is required",
            field_path="$.audio",
            schema_cmd="python3 scripts/colab_workers/audio_align_worker.py --schema",
        )
    try:
        rep = run_audio_alignment(
            args.audio,
            transcript_path=args.transcript,
            language=args.language,
            skip_bgm_sep=args.skip_bgm_sep,
            bgm_model=args.bgm_model,
            diarize=args.diarize,
            cache_dir=args.cache_dir,
            device=args.device,
            fp16=args.fp16,
        )
        out_p = Path(args.output).resolve() if args.output else None
        if out_p is not None:
            if out_p.exists() and not args.force:
                return agent_io.emit_error("output_exists", f"Output exists: {out_p}", field_path="$.output", hint="Pass --force to overwrite.")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        agent_io.emit_json(rep, compact=args.compact, report_path=out_p)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        return agent_io.emit_error("audio_worker_error", str(exc))


if __name__ == "__main__":
    sys.exit(main())
