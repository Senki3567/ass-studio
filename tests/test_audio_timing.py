#!/usr/bin/env python3
"""Unit tests for scripts/audio_timing.py (P1 waveform JSON, Lazy retime, Smart Split)."""
from __future__ import annotations

from array import array
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import wave

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "audio_timing.py"


def _write_synthetic_wav(path: Path, duration_ms: int, bursts_ms: list[tuple[int, int]], sr: int = 16000) -> None:
    """Create a 16-bit mono PCM WAV with silence outside bursts_ms and 440Hz tone inside."""
    n = int(sr * duration_ms / 1000)
    samples = array("h", [0] * n)
    for s_ms, e_ms in bursts_ms:
        i0 = max(0, int(sr * s_ms / 1000))
        i1 = min(n, int(sr * e_ms / 1000))
        for i in range(i0, i1):
            samples[i] = int(20000 * math.sin(2.0 * math.pi * 440.0 * i / sr))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())


SAMPLE_ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.50,0:00:02.50,Default,,0,0,0,,Line one
Dialogue: 0,0:00:03.00,0:00:07.80,Default,,0,0,0,,Long line with a silence valley inside
"""


class AudioTimingTests(unittest.TestCase):
    def test_schema_zero_dep(self) -> None:
        res = subprocess.run(
            [sys.executable, str(SCRIPT), "--schema", "--compact"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["command"], "audio_timing.py")
        self.assertIn("waveform", data["subcommands"])
        self.assertIn("retime", data["subcommands"])

    def test_waveform_retime_and_smart_split(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            wav_p = d / "ep.wav"
            wf_p = d / "ep.waveform.json"
            in_ass = d / "in.ass"
            out_ass = d / "out.ass"
            cuts_p = d / "cuts.json"

            # Bursts: [1000..2000], then [3500..4800] + [5500..7000] (700ms silence valley)
            _write_synthetic_wav(wav_p, 8500, [(1000, 2000), (3500, 4800), (5500, 7000)])
            in_ass.write_text(SAMPLE_ASS, encoding="utf-8")
            cuts_p.write_text(json.dumps({"cuts_ms": [950, 2200]}), encoding="utf-8")

            # 1. Generate SubWave-compatible waveform JSON
            r1 = subprocess.run(
                [sys.executable, str(SCRIPT), "waveform", str(wav_p), "--output", str(wf_p), "--compact"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            wf = json.loads(wf_p.read_text(encoding="utf-8"))
            self.assertEqual(wf["type"], "waveform")
            self.assertEqual(wf["amplitudeMax"], 32767)
            self.assertGreaterEqual(len(wf["levels"]), 2)
            self.assertEqual(wf["levels"][0]["pointMs"], 1)

            # 2. Raw timing must tighten cue 1 from [500, 2500] to ~[1000, 2000]
            r2 = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "retime", str(in_ass),
                    "--waveform", str(wf_p), "--output", str(out_ass),
                    "--mode", "raw", "--compact",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            out_summary = json.loads(r2.stdout)
            self.assertTrue(out_summary["ok"])
            self.assertEqual(out_summary["cues_processed"], 2)
            first = out_summary["audit_sample"][0]
            self.assertAlmostEqual(first["after_ms"][0], 1000, delta=25)
            self.assertAlmostEqual(first["after_ms"][1], 2000, delta=25)

            # 3. Full timing with cut snapping snaps cue 1 start to 950ms and end to 2200ms
            out_full = d / "out_full.ass"
            r3 = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "retime", str(in_ass),
                    "--waveform", str(wf_p), "--cuts", str(cuts_p),
                    "--output", str(out_full), "--mode", "full",
                    "--lead-in", "80", "--lead-out", "180", "--snap-cut-ms", "120",
                    "--compact",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(r3.returncode, 0, r3.stderr)
            full_summary = json.loads(r3.stdout)
            first_full = full_summary["audit_sample"][0]
            self.assertEqual(first_full["after_ms"][0], 950)
            self.assertEqual(first_full["after_ms"][1], 2200)

            # 4. In-place overwrite must be refused
            r_bad = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "retime", str(in_ass),
                    "--waveform", str(wf_p), "--output", str(in_ass),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(r_bad.returncode, 0)

            # 5. Smart split must detect the silence valley inside cue 2 (~4800..5500ms)
            r4 = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "smart-split", str(in_ass),
                    "--waveform", str(wf_p), "--min-duration-ms", "4000", "--min-silence-ms", "200",
                    "--compact",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(r4.returncode, 0, r4.stderr)
            sp = json.loads(r4.stdout)
            self.assertTrue(sp["advisory_only"])
            self.assertEqual(sp["suggestions_count"], 1)
            mid = sp["suggestions"][0]["candidate_splits"][0]["midpoint_ms"]
            self.assertGreater(mid, 4800)
            self.assertLess(mid, 5500)


if __name__ == "__main__":
    unittest.main()
