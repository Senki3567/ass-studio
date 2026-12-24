#!/usr/bin/env python3
"""Local CPU audio waveform generator & Lazy/Post-Timing engine for ASS Studio.

Generates 100% SubWave-Editor compatible `.waveform.json` (1 ms base resolution
binary pyramid, stdlib + ffmpeg) and performs auditable, loss-preserving Lazy
Raw/Post/Full timing refinement & silence-valley Smart Split suggestions.

Algorithms adapted from Kiterowx/Chrono-Generators-Scripts (`waveform.py`) and
Kiterowx/Arquitectura-del-Timing (`docs/algoritmos/index.md`, MIT License).
Zero heavy imports at module load time so `--help` and `--schema` run offline/0-dep.
"""
from __future__ import annotations

import argparse
from array import array
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import wave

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

SAMPLE_RATE = 48000
CHANNELS = 1
BITS = 16
AMPLITUDE_MAX = 32767
BASE_POINT_MS = 1
SAMPLES_PER_POINT = SAMPLE_RATE // 1000
MAX_STREAM_INDEX = 63

AUDIO_TIMING_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "audio_timing.py",
    "subcommands": {
        "waveform": {
            "args": ["media", "--output <out.waveform.json>"],
            "optional": ["--stream <int:0>", "--compact"],
            "description": "Generate SubWave-Editor compatible 1 ms multi-level .waveform.json.",
        },
        "analyze": {
            "args": ["waveform_json"],
            "optional": ["--smooth-ms <int:10>", "--otsu", "--bridge-gap-ms <int:60>", "--min-island-ms <int:60>", "--output <signals.json>", "--compact"],
            "description": "Extract speech activity intervals and silence valleys from a .waveform.json.",
        },
        "retime": {
            "args": ["input_ass", "--waveform <ep.waveform.json>", "--output <cand.ass>"],
            "optional": [
                "--cuts <cuts.json>", "--mode <raw|post|full>", "--search-ms <int:0>",
                "--otsu", "--no-otsu", "--smooth-ms <int:10>", "--bridge-gap-ms <int:60>",
                "--min-island-ms <int:60>", "--lead-in <int:80>", "--lead-out <int:180>",
                "--snap-cut-ms <int:120>", "--min-gap-ms <int:120>", "--min-duration-ms <int:350>",
                "--styles <s1,s2>", "--mark-effect", "--report <report.json>", "--force", "--compact",
            ],
            "description": "Run loss-preserving Lazy Raw/Post/Full timing on dialogue cues and emit candidate ASS + audit diff.",
        },
        "smart-split": {
            "args": ["input_ass", "--waveform <ep.waveform.json>"],
            "optional": ["--min-duration-ms <int:4000>", "--min-silence-ms <int:180>", "--styles <s1,s2>", "--compact"],
            "description": "Advisory-only silence-valley split suggestions for long dialogue lines.",
        },
    },
    "minimal_example": {
        "waveform": "python3 scripts/audio_timing.py waveform ep01.mkv --output work/ep01.waveform.json --compact",
        "retime": "python3 scripts/audio_timing.py retime ep01.ass --waveform work/ep01.waveform.json --mode full --output work/ep01.retimed.ass --compact",
    },
}


class _WaveLevel:
    __slots__ = ("index", "scale", "point_ms", "samples_per_point", "peaks", "pending")

    def __init__(self, index: int) -> None:
        self.index = index
        self.scale = 1 << index
        self.point_ms = BASE_POINT_MS * self.scale
        self.samples_per_point = SAMPLES_PER_POINT * self.scale
        self.peaks = array("h")
        self.pending: tuple[int, int] | None = None


class _WavePyramid:
    def __init__(self) -> None:
        self.levels: list[_WaveLevel] = []

    def _ensure(self, index: int) -> _WaveLevel:
        while len(self.levels) <= index:
            self.levels.append(_WaveLevel(len(self.levels)))
        return self.levels[index]

    def emit(self, index: int, low: int, high: int) -> None:
        lvl = self._ensure(index)
        lvl.peaks.append(max(-32768, min(32767, int(low))))
        lvl.peaks.append(max(-32768, min(32767, int(high))))
        if lvl.pending is None:
            lvl.pending = (low, high)
        else:
            p_lo, p_hi = lvl.pending
            lvl.pending = None
            self.emit(index + 1, min(p_lo, low), max(p_hi, high))

    def flush(self) -> None:
        idx = 0
        while idx < len(self.levels):
            lvl = self.levels[idx]
            if lvl.pending is not None and idx + 1 < len(self.levels):
                lo, hi = lvl.pending
                lvl.pending = None
                self.emit(idx + 1, lo, hi)
            idx += 1


def _feed_pcm_bytes_to_pyramid(pyr: _WavePyramid, raw_bytes: bytes, samples_per_point: int) -> None:
    usable = len(raw_bytes) - (len(raw_bytes) % 2)
    if usable <= 0:
        return
    pcm = array("h")
    pcm.frombytes(raw_bytes[:usable])
    if sys.byteorder == "big":
        pcm.byteswap()
    step = max(1, int(samples_per_point))
    total = len(pcm)
    for i in range(0, total, step):
        chunk = pcm[i : i + step]
        if not chunk:
            break
        pyr.emit(0, min(chunk), max(chunk))


def generate_waveform(media_path: Path, *, stream: int = 0) -> dict[str, Any]:
    """Decode audio (WAV direct or via ffmpeg) into SubWave-compatible waveform JSON using bounded streaming RAM."""
    if not media_path.is_file():
        raise FileNotFoundError(f"Media file not found: {media_path}")

    sample_rate = SAMPLE_RATE
    samples_per_point = SAMPLES_PER_POINT
    pyr = _WavePyramid()

    # Fast streaming native WAV path if 16-bit mono PCM and stream == 0 (works even without ffmpeg)
    used_direct_wav = False
    if media_path.suffix.lower() == ".wav" and stream == 0:
        try:
            with wave.open(str(media_path), "rb") as wf:
                if wf.getsampwidth() == 2 and wf.getnchannels() == 1 and wf.getframerate() >= 1000:
                    sr = wf.getframerate()
                    sample_rate = sr
                    samples_per_point = max(1, sr // 1000)
                    frames_per_chunk = samples_per_point * 2048
                    while True:
                        buf = wf.readframes(frames_per_chunk)
                        if not buf:
                            break
                        _feed_pcm_bytes_to_pyramid(pyr, buf, samples_per_point)
                    used_direct_wav = True
        except wave.Error:
            used_direct_wav = False

    if not used_direct_wav:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg not found on PATH (required for non-mono-16bit-WAV media).")
        stream_idx = max(0, min(MAX_STREAM_INDEX, int(stream)))
        cmd = [
            ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-i", str(media_path),
            "-map", f"0:a:{stream_idx}",
            "-vn", "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE),
            "-f", "s16le", "pipe:1",
        ]
        point_bytes = samples_per_point * 2
        chunk_bytes = point_bytes * 2048
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdout is not None and proc.stderr is not None
        carry = b""
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            buf = carry + data
            aligned = len(buf) - (len(buf) % point_bytes)
            if aligned > 0:
                _feed_pcm_bytes_to_pyramid(pyr, buf[:aligned], samples_per_point)
            carry = buf[aligned:]
        if carry:
            _feed_pcm_bytes_to_pyramid(pyr, carry, samples_per_point)
        stderr_txt = proc.stderr.read().decode("utf-8", errors="replace").strip()
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg decode failed (rc={rc}): {stderr_txt}")

    pyr.flush()
    levels_json: list[dict[str, Any]] = []
    for lvl in pyr.levels:
        pts = len(lvl.peaks) // 2
        levels_json.append({
            "scale": lvl.scale,
            "pointMs": lvl.point_ms,
            "samplesPerPoint": samples_per_point * lvl.scale,
            "points": pts,
            "peaks": list(lvl.peaks),
        })

    duration_ms = levels_json[0]["points"] * levels_json[0]["pointMs"] if levels_json else 0
    return {
        "type": "waveform",
        "version": 1,
        "sampleRate": sample_rate,
        "channels": CHANNELS,
        "bits": BITS,
        "amplitudeMax": AMPLITUDE_MAX,
        "durationMs": duration_ms,
        "levels": levels_json,
    }


def _extract_base_amplitudes(wf: dict[str, Any]) -> tuple[list[float], int]:
    """Return (abs_peak_amplitudes, point_ms) from level 0 of a waveform JSON."""
    if wf.get("type") != "waveform" or not isinstance(wf.get("levels"), list) or not wf["levels"]:
        raise ValueError("Invalid waveform JSON: expected {type: 'waveform', levels: [...]}.")
    levels = sorted(wf["levels"], key=lambda lv: lv.get("pointMs", 1))
    lvl0 = levels[0]
    peaks = lvl0.get("peaks", [])
    point_ms = max(1, int(lvl0.get("pointMs", 1)))
    n = len(peaks) // 2
    amps = [float(max(abs(peaks[2 * i]), abs(peaks[2 * i + 1]))) for i in range(n)]
    return amps, point_ms


def _moving_average(values: list[float], window: int) -> list[float]:
    n = len(values)
    if n == 0 or window <= 1:
        return list(values)
    left = (window - 1) // 2
    right = window - 1 - left
    prefix = [0.0] * (n + 1)
    acc = 0.0
    for i, v in enumerate(values):
        acc += v
        prefix[i + 1] = acc
    return [
        (prefix[min(n, i + 1 + right)] - prefix[max(0, i - left)]) / float(min(n, i + 1 + right) - max(0, i - left))
        for i in range(n)
    ]


def _percentile(sorted_vals: list[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _compute_lazy_threshold(smoothed: list[float], *, use_otsu: bool = True, bins: int = 96) -> float:
    """Arquitectura-del-Timing Lazy threshold: log-Otsu (96 bins, P1..P99) or P5 + 0.12*(P95-P5)."""
    if not smoothed:
        return 0.0
    ordered = sorted(smoothed)
    if not use_otsu:
        p5 = _percentile(ordered, 0.05)
        p95 = _percentile(ordered, 0.95)
        return p5 + 0.12 * (p95 - p5)

    logs = [math.log1p(max(0.0, v)) for v in ordered]
    lo = _percentile(logs, 0.01)
    hi = _percentile(logs, 0.99)
    if hi - lo <= 1e-9:
        return math.expm1(lo)

    hist = [0] * bins
    inv_span = (bins - 1) / (hi - lo)
    for lv in logs:
        if lv < lo:
            b = 0
        elif lv > hi:
            b = bins - 1
        else:
            b = int((lv - lo) * inv_span)
        hist[b] += 1

    total = float(len(logs))
    centers = [lo + (b + 0.5) * (hi - lo) / bins for b in range(bins)]
    total_mean = sum(hist[b] * centers[b] for b in range(bins)) / total

    w0 = 0.0
    sum0 = 0.0
    best_var = -1.0
    best_bin = bins // 2
    for b in range(bins - 1):
        w0 += hist[b] / total
        if w0 <= 0.0:
            continue
        w1 = 1.0 - w0
        if w1 <= 0.0:
            break
        sum0 += hist[b] * centers[b]
        mu0 = sum0 / (w0 * total)
        mu1 = (total_mean * total - sum0) / (w1 * total)
        between = w0 * w1 * (mu0 - mu1) ** 2
        if between > best_var:
            best_var = between
            best_bin = b

    log_thr = lo + (best_bin + 1.0) * (hi - lo) / bins
    return math.expm1(log_thr)


def detect_speech_intervals(
    amps: list[float],
    point_ms: int,
    *,
    smooth_ms: int = 10,
    use_otsu: bool = True,
    bridge_gap_ms: int = 60,
    min_island_ms: int = 60,
) -> dict[str, Any]:
    """Run Lazy amplitude thresholding + morphological cleanup on amplitude array."""
    if not amps:
        return {"threshold": 0.0, "intervals_ms": [], "silences_ms": []}
    win = max(1, int(round(smooth_ms / max(1, point_ms))))
    smoothed = _moving_average(amps, win)
    thr = _compute_lazy_threshold(smoothed, use_otsu=use_otsu)
    mask = [v >= thr for v in smoothed]
    n = len(mask)

    # 1. Bridge internal gaps <= bridge_gap_ms
    max_gap_pts = max(0, int(round(bridge_gap_ms / max(1, point_ms))))
    i = 0
    while i < n:
        if mask[i]:
            j = i + 1
            while j < n and mask[j]:
                j += 1
            k = j
            while k < n and not mask[k]:
                k += 1
            if k < n and (k - j) <= max_gap_pts:
                for p in range(j, k):
                    mask[p] = True
                continue
            i = k
        else:
            i += 1

    # 2. Drop active islands < min_island_ms
    min_island_pts = max(1, int(round(min_island_ms / max(1, point_ms))))
    i = 0
    while i < n:
        if mask[i]:
            j = i + 1
            while j < n and mask[j]:
                j += 1
            if (j - i) < min_island_pts:
                for p in range(i, j):
                    mask[p] = False
            i = j
        else:
            i += 1

    intervals: list[list[int]] = []
    silences: list[list[int]] = []
    i = 0
    while i < n:
        state = mask[i]
        j = i + 1
        while j < n and mask[j] == state:
            j += 1
        span = [i * point_ms, j * point_ms]
        if state:
            intervals.append(span)
        else:
            silences.append(span)
        i = j

    return {
        "threshold": round(thr, 3),
        "intervals_ms": intervals,
        "silences_ms": silences,
    }


def _format_ass_ms(ms: int) -> str:
    cs = max(0, int(round(ms / 10.0)))
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    c = cs % 100
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _parse_ass_ms(ts: str) -> int:
    parts = ts.strip().split(":")
    h = int(parts[0])
    m = int(parts[1])
    sec_parts = parts[2].split(".")
    s = int(sec_parts[0])
    cs = int((sec_parts[1] + "00")[:2]) if len(sec_parts) > 1 else 0
    return ((h * 3600 + m * 60 + s) * 100 + cs) * 10


def _load_cuts_ms(cuts_path: Path | None) -> list[int]:
    if cuts_path is None:
        return []
    raw = cuts_path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return sorted(int(round(float(x))) for x in data)
        if isinstance(data, dict):
            for key in ("cuts_ms", "keyframes_ms", "timestamps_ms"):
                if isinstance(data.get(key), list):
                    return sorted(int(round(float(x))) for x in data[key])
            if isinstance(data.get("cuts"), list):
                out = []
                for item in data["cuts"]:
                    if isinstance(item, (int, float)):
                        out.append(int(round(float(item))))
                    elif isinstance(item, dict) and "time_ms" in item:
                        out.append(int(round(float(item["time_ms"]))))
                    elif isinstance(item, dict) and "ms" in item:
                        out.append(int(round(float(item["ms"]))))
                return sorted(out)
    except json.JSONDecodeError:
        pass
    return []


def _nearest_cut(t_ms: int, cuts_ms: list[int]) -> int | None:
    if not cuts_ms:
        return None
    best = min(cuts_ms, key=lambda c: abs(c - t_ms))
    return best


def _retime_ass(
    input_ass: Path,
    waveform_json: Path,
    output_ass: Path,
    *,
    cuts_ms: list[int],
    mode: str = "full",
    search_ms: int = 0,
    use_otsu: bool = True,
    smooth_ms: int = 10,
    bridge_gap_ms: int = 60,
    min_island_ms: int = 60,
    lead_in: int = 80,
    lead_out: int = 180,
    snap_cut_ms: int = 120,
    min_gap_ms: int = 120,
    min_duration_ms: int = 350,
    styles_filter: set[str] | None = None,
    mark_effect: bool = False,
) -> dict[str, Any]:
    wf = json.loads(waveform_json.read_text(encoding="utf-8"))
    amps, point_ms = _extract_base_amplitudes(wf)
    duration_ms = len(amps) * point_ms

    raw_bytes = input_ass.read_bytes()
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    text = raw_bytes[3:].decode("utf-8") if has_bom else raw_bytes.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()

    # Locate [Events] Dialogue lines while preserving all non-dialogue lines verbatim
    _drawing_re = re.compile(r"\{[^}]*\\p[1-9](?!\d)")
    in_events = False
    col_map = {"start": 1, "end": 2, "style": 3, "effect": 8, "text": 9}
    num_fields = 10
    cues: list[dict[str, Any]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events:
            continue
        if stripped.lower().startswith("format:"):
            cols = [c.strip().lower() for c in stripped[len("format:") :].split(",")]
            if cols:
                num_fields = len(cols)
                col_map = {name: i for i, name in enumerate(cols)}
            continue
        if not line.startswith("Dialogue:"):
            continue
        payload = line[len("Dialogue:") :]
        fields = payload.split(",", num_fields - 1)
        if len(fields) < num_fields:
            continue
        i_start = col_map.get("start", 1)
        i_end = col_map.get("end", 2)
        i_style = col_map.get("style", 3)
        i_effect = col_map.get("effect", 8)
        i_text = col_map.get("text", num_fields - 1)
        style = fields[i_style].strip()
        body = fields[i_text]
        if styles_filter and style not in styles_filter:
            continue
        # Skip ASS drawing lines (`\p1`..`\p9`)
        if _drawing_re.search(body):
            continue
        s_ms = _parse_ass_ms(fields[i_start])
        e_ms = _parse_ass_ms(fields[i_end])
        if e_ms <= s_ms:
            continue
        cues.append({
            "line_index": idx,
            "fields": fields,
            "i_start": i_start,
            "i_end": i_end,
            "i_effect": i_effect,
            "orig_start": s_ms,
            "orig_end": e_ms,
            "new_start": s_ms,
            "new_end": e_ms,
            "speech_span": None,
            "decisions": [],
            "warnings": [],
        })

    # Pass 1: Speech detection (raw / full)
    if mode in ("raw", "full"):
        for cue in cues:
            win_s = max(0, cue["orig_start"] - search_ms)
            win_e = min(duration_ms, cue["orig_end"] + search_ms)
            i0 = max(0, win_s // point_ms)
            i1 = min(len(amps), max(i0 + 1, (win_e + point_ms - 1) // point_ms))
            seg = amps[i0:i1]
            det = detect_speech_intervals(
                seg, point_ms,
                smooth_ms=smooth_ms, use_otsu=use_otsu,
                bridge_gap_ms=bridge_gap_ms, min_island_ms=min_island_ms,
            )
            if det["intervals_ms"]:
                sp_s = win_s + det["intervals_ms"][0][0]
                sp_e = win_s + det["intervals_ms"][-1][1]
                cue["speech_span"] = [sp_s, sp_e]
                cue["new_start"] = sp_s
                cue["new_end"] = sp_e
                cue["decisions"].append("onset")
            else:
                cue["warnings"].append("no_speech_detected_in_window")

    # Pass 2: Post-timing (lead-in/out, cut snap, min duration, anti-overlap)
    if mode in ("post", "full"):
        for cue in cues:
            ns = max(0, cue["new_start"] - lead_in)
            ne = min(duration_ms if duration_ms > 0 else cue["new_end"] + lead_out, cue["new_end"] + lead_out)
            if lead_in or lead_out:
                cue["decisions"].append("lead")
            if cuts_ms and snap_cut_ms > 0:
                cs = _nearest_cut(ns, cuts_ms)
                if cs is not None and abs(cs - ns) <= snap_cut_ms:
                    ns = cs
                    cue["decisions"].append("snap_start")
                ce = _nearest_cut(ne, cuts_ms)
                if ce is not None and abs(ce - ne) <= snap_cut_ms:
                    ne = ce
                    cue["decisions"].append("snap_end")
            if ne - ns < min_duration_ms:
                ne = ns + min_duration_ms
                cue["warnings"].append("extended_to_min_duration")
            cue["new_start"] = ns
            cue["new_end"] = ne

        # Prevent introducing new overlaps between consecutive non-overlapping cues
        for k in range(len(cues) - 1):
            cur = cues[k]
            nxt = cues[k + 1]
            if cur["orig_end"] <= nxt["orig_start"]:
                if cur["new_end"] > nxt["new_start"]:
                    mid = (cur["new_end"] + nxt["new_start"]) // 2
                    cur["new_end"] = max(cur["new_start"] + 10, min(mid, nxt["new_end"] - 10))
                    nxt["new_start"] = max(cur["new_end"], nxt["new_start"])
                    nxt["new_end"] = max(nxt["new_end"], nxt["new_start"] + 10)
                    cur["decisions"].append("clamp_overlap")
                elif 0 < (nxt["new_start"] - cur["new_end"]) < min_gap_ms:
                    cur["new_end"] = nxt["new_start"]
                    cur["decisions"].append("link")

    # Write candidate ASS
    changed = 0
    audit_entries: list[dict[str, Any]] = []
    for cue in cues:
        ns_str = _format_ass_ms(cue["new_start"])
        ne_str = _format_ass_ms(cue["new_end"])
        ns_q = _parse_ass_ms(ns_str)
        ne_q = _parse_ass_ms(ne_str)
        if ns_q != cue["orig_start"] or ne_q != cue["orig_end"]:
            changed += 1
        fields = list(cue["fields"])
        fields[cue["i_start"]] = ns_str
        fields[cue["i_end"]] = ne_str
        if mark_effect and cue["warnings"]:
            eff = fields[cue["i_effect"]].strip()
            tag = ",".join(cue["warnings"])
            fields[cue["i_effect"]] = f"{eff}; {tag}" if eff else tag
        lines[cue["line_index"]] = "Dialogue:" + ",".join(fields)
        audit_entries.append({
            "line_index": cue["line_index"],
            "before_ms": [cue["orig_start"], cue["orig_end"]],
            "after_ms": [ns_q, ne_q],
            "delta_ms": [ns_q - cue["orig_start"], ne_q - cue["orig_end"]],
            "speech_span": cue["speech_span"],
            "decisions": cue["decisions"],
            "warnings": cue["warnings"],
        })

    out_text = newline.join(lines) + (newline if text.endswith(("\n", "\r")) else "")
    output_ass.parent.mkdir(parents=True, exist_ok=True)
    output_ass.write_bytes((b"\xef\xbb\xbf" if has_bom else b"") + out_text.encode("utf-8"))

    return {
        "ok": True,
        "schema": "ass-studio.audio-retime.v1",
        "mode": mode,
        "input_ass": str(input_ass),
        "output_ass": str(output_ass),
        "cues_processed": len(cues),
        "cues_changed": changed,
        "warning_count": sum(len(e["warnings"]) for e in audit_entries),
        "audit": audit_entries,
    }


def _smart_split_suggestions(
    input_ass: Path,
    waveform_json: Path,
    *,
    min_duration_ms: int = 4000,
    min_silence_ms: int = 180,
    styles_filter: set[str] | None = None,
) -> dict[str, Any]:
    wf = json.loads(waveform_json.read_text(encoding="utf-8"))
    amps, point_ms = _extract_base_amplitudes(wf)
    det = detect_speech_intervals(amps, point_ms)
    silences = [s for s in det["silences_ms"] if (s[1] - s[0]) >= min_silence_ms]

    text = input_ass.read_text(encoding="utf-8-sig")
    in_events = False
    suggestions: list[dict[str, Any]] = []
    for idx, line in enumerate(text.splitlines()):
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            in_events = st.lower() == "[events]"
            continue
        if not in_events or not line.startswith("Dialogue:"):
            continue
        fields = line[len("Dialogue:") :].split(",", 9)
        if len(fields) < 10:
            continue
        if styles_filter and fields[3].strip() not in styles_filter:
            continue
        s_ms = _parse_ass_ms(fields[1])
        e_ms = _parse_ass_ms(fields[2])
        if (e_ms - s_ms) < min_duration_ms:
            continue
        # Find silence valleys strictly inside the cue (avoiding 250ms edges)
        valleys = [
            {"start_ms": sv[0], "end_ms": sv[1], "midpoint_ms": (sv[0] + sv[1]) // 2, "duration_ms": sv[1] - sv[0]}
            for sv in silences
            if sv[0] > s_ms + 250 and sv[1] < e_ms - 250
        ]
        if valleys:
            suggestions.append({
                "line_index": idx,
                "start_ms": s_ms,
                "end_ms": e_ms,
                "duration_ms": e_ms - s_ms,
                "candidate_splits": valleys,
            })

    return {
        "ok": True,
        "schema": "ass-studio.smart-split.v1",
        "advisory_only": True,
        "input_ass": str(input_ass),
        "suggestions_count": len(suggestions),
        "suggestions": suggestions,
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="audio_timing.py",
        description="Local CPU waveform generator (SubWave-compatible) & Lazy/Post-Timing engine for ASS Studio.",
    )
    agent_io.add_compact_arg(p)
    agent_io.add_schema_arg(p)
    sub = p.add_subparsers(dest="subcommand")

    p_wf = sub.add_parser("waveform", help="Generate SubWave-Editor compatible 1 ms .waveform.json")
    p_wf.add_argument("media", help="Input audio/video file")
    p_wf.add_argument("--output", required=True, help="Output .waveform.json path")
    p_wf.add_argument("--stream", type=int, default=0, help="Audio stream index (default: 0)")
    agent_io.add_compact_arg(p_wf)

    p_an = sub.add_parser("analyze", help="Detect speech intervals & silence valleys from .waveform.json")
    p_an.add_argument("waveform_json", help="Input .waveform.json path")
    p_an.add_argument("--smooth-ms", type=int, default=10)
    p_an.add_argument("--otsu", action=argparse.BooleanOptionalAction, default=True)
    p_an.add_argument("--bridge-gap-ms", type=int, default=60)
    p_an.add_argument("--min-island-ms", type=int, default=60)
    p_an.add_argument("--output", help="Optional output JSON path")
    agent_io.add_compact_arg(p_an)

    p_rt = sub.add_parser("retime", help="Run Lazy Raw/Post/Full timing on ASS cues (non-destructive)")
    p_rt.add_argument("input_ass", help="Source .ass file (never modified in place)")
    p_rt.add_argument("--waveform", required=True, help="Input .waveform.json path")
    p_rt.add_argument("--output", required=True, help="Output candidate .ass path")
    p_rt.add_argument("--cuts", help="Optional cuts JSON (e.g. from shot_detect.py)")
    p_rt.add_argument("--mode", choices=("raw", "post", "full"), default="full")
    p_rt.add_argument("--search-ms", type=int, default=0, help="Lazy outward search expansion in ms")
    p_rt.add_argument("--otsu", action=argparse.BooleanOptionalAction, default=True)
    p_rt.add_argument("--smooth-ms", type=int, default=10)
    p_rt.add_argument("--bridge-gap-ms", type=int, default=60)
    p_rt.add_argument("--min-island-ms", type=int, default=60)
    p_rt.add_argument("--lead-in", type=int, default=80)
    p_rt.add_argument("--lead-out", type=int, default=180)
    p_rt.add_argument("--snap-cut-ms", type=int, default=120)
    p_rt.add_argument("--min-gap-ms", type=int, default=120)
    p_rt.add_argument("--min-duration-ms", type=int, default=350)
    p_rt.add_argument("--styles", help="Comma-separated style names to include")
    p_rt.add_argument("--mark-effect", action="store_true", default=False, help="Append warning markers to Effect field")
    p_rt.add_argument("--report", help="Optional path to write full audit JSON")
    p_rt.add_argument("--force", action="store_true", default=False, help="Allow overwriting existing output path")
    agent_io.add_compact_arg(p_rt)

    p_sp = sub.add_parser("smart-split", help="Suggest silence-valley split timestamps for long cues (advisory-only)")
    p_sp.add_argument("input_ass", help="Source .ass file")
    p_sp.add_argument("--waveform", required=True, help="Input .waveform.json path")
    p_sp.add_argument("--min-duration-ms", type=int, default=4000)
    p_sp.add_argument("--min-silence-ms", type=int, default=180)
    p_sp.add_argument("--styles", help="Comma-separated style names to include")
    agent_io.add_compact_arg(p_sp)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    compact = agent_io.is_compact(getattr(args, "compact", False))
    if getattr(args, "schema", False):
        return agent_io.emit_schema(AUDIO_TIMING_SCHEMA, compact=compact)
    if not args.subcommand:
        parser.print_help()
        return 2

    try:
        if args.subcommand == "waveform":
            wf = generate_waveform(Path(args.media), stream=args.stream)
            out_p = Path(args.output)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(wf, separators=(",", ":")), encoding="utf-8")
            summary = {
                "ok": True,
                "schema": "ass-studio.waveform-summary.v1",
                "output": str(out_p),
                "subwave_compatible": True,
                "sampleRate": wf["sampleRate"],
                "durationMs": wf["durationMs"],
                "levels": len(wf["levels"]),
                "basePoints": wf["levels"][0]["points"] if wf["levels"] else 0,
            }
            agent_io.emit_json(summary, compact=compact)
            return 0

        if args.subcommand == "analyze":
            wf = json.loads(Path(args.waveform_json).read_text(encoding="utf-8"))
            amps, pm = _extract_base_amplitudes(wf)
            det = detect_speech_intervals(
                amps, pm,
                smooth_ms=args.smooth_ms, use_otsu=args.otsu,
                bridge_gap_ms=args.bridge_gap_ms, min_island_ms=args.min_island_ms,
            )
            full = {
                "ok": True,
                "schema": "ass-studio.audio-analyze.v1",
                "duration_ms": len(amps) * pm,
                "threshold": det["threshold"],
                "speech_count": len(det["intervals_ms"]),
                "silence_count": len(det["silences_ms"]),
                "intervals_ms": det["intervals_ms"],
                "silences_ms": det["silences_ms"],
            }
            if args.output:
                Path(args.output).write_text(json.dumps(full, indent=2) + "\n", encoding="utf-8")
            if compact:
                agent_io.emit_json(
                    {k: v for k, v in full.items() if k not in ("intervals_ms", "silences_ms")}
                    | {"sample_intervals_ms": det["intervals_ms"][:8]},
                    compact=True,
                )
            else:
                agent_io.emit_json(full, compact=False)
            return 0

        if args.subcommand == "retime":
            in_p = Path(args.input_ass).resolve()
            out_p = Path(args.output).resolve()
            if in_p == out_p:
                return agent_io.emit_error("in_place_forbidden", "Refusing to overwrite input ASS in place; choose a separate --output path.")
            if out_p.exists() and not args.force:
                return agent_io.emit_error("output_exists", f"Output already exists: {out_p} (pass --force to overwrite).")
            cuts = _load_cuts_ms(Path(args.cuts)) if args.cuts else []
            styles_filter = {s.strip() for s in args.styles.split(",") if s.strip()} if args.styles else None
            res = _retime_ass(
                in_p, Path(args.waveform), out_p,
                cuts_ms=cuts, mode=args.mode, search_ms=args.search_ms,
                use_otsu=args.otsu, smooth_ms=args.smooth_ms,
                bridge_gap_ms=args.bridge_gap_ms, min_island_ms=args.min_island_ms,
                lead_in=args.lead_in, lead_out=args.lead_out,
                snap_cut_ms=args.snap_cut_ms, min_gap_ms=args.min_gap_ms,
                min_duration_ms=args.min_duration_ms, styles_filter=styles_filter,
                mark_effect=args.mark_effect,
            )
            if args.report:
                Path(args.report).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if compact:
                agent_io.emit_json({k: v for k, v in res.items() if k != "audit"} | {"audit_sample": res["audit"][:8]}, compact=True)
            else:
                agent_io.emit_json(res, compact=False)
            return 0

        if args.subcommand == "smart-split":
            styles_filter = {s.strip() for s in args.styles.split(",") if s.strip()} if args.styles else None
            res = _smart_split_suggestions(
                Path(args.input_ass), Path(args.waveform),
                min_duration_ms=args.min_duration_ms,
                min_silence_ms=args.min_silence_ms,
                styles_filter=styles_filter,
            )
            agent_io.emit_json(res, compact=compact)
            return 0

    except Exception as exc:
        return agent_io.emit_error("audio_timing_failed", str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
