#!/usr/bin/env python3
"""Tests for deterministic visual diagnostics: fit-box, burn/mpv diagnostics, span-detect, and diacritic_metrics."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import font_vi_qa  # noqa: E402
import libass_render  # noqa: E402
import visual_evidence  # noqa: E402


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script), *args],
        capture_output=True,
        text=True,
    )


def _make_sign_cover_video(path: Path, size: tuple[int, int] = (320, 180), fps: int = 24) -> None:
    """Create a 0.5s BT.709 video with a dark high-contrast text-like bar inside (100,60,120,50)."""
    with tempfile.TemporaryDirectory(prefix="ass_diag_vid_") as td:
        td_p = Path(td)
        img = np.full((size[1], size[0], 3), (200, 210, 220), dtype=np.uint8)
        pil = Image.fromarray(img)
        dr = ImageDraw.Draw(pil)
        # Draw high-contrast black bars inside (110,70)-(210,100) simulating Japanese/English ink.
        for x in range(114, 206, 14):
            dr.rectangle((x, 72, x + 6, 98), fill=(20, 20, 20))
        frame_p = td_p / "bg.png"
        pil.save(frame_p)
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
            "-loop", "1", "-framerate", str(fps), "-i", str(frame_p),
            "-t", "0.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-preset", "ultrafast",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-y", str(path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr)


def _make_span_detect_video(path: Path, size: tuple[int, int] = (320, 180), fps: int = 24) -> dict[str, object]:
    """Synthesize a video with fade-in, steady, flash, fade-out, and 2s stepped animation.

    Frame layout (0-based, total 40 frames):
      0..4   : static background RGB(40, 50, 60)
      5..8   : fade-in of sign inside ROI (100,60,120,60): alpha = 0.25, 0.50, 0.75, 1.0
      9..24  : steady sign (full contrast) with 2s hold steps at even/odd boundaries inside ROI
      16     : single-frame bright white flash across WHOLE frame (mean_Y jump >> 45)
      25..28 : fade-out: alpha = 0.75, 0.50, 0.25, 0.0
      29..39 : static background again
    """
    w, h = size
    bg = np.full((h, w, 3), (40, 50, 60), dtype=np.uint8)
    with tempfile.TemporaryDirectory(prefix="ass_span_src_") as td:
        td_p = Path(td)
        total = 40
        for f in range(total):
            frame = bg.copy()
            if f == 16:
                frame[:, :] = (245, 245, 245)
            else:
                alpha = 0.0
                if 5 <= f <= 8:
                    alpha = (f - 4) / 4.0
                elif 9 <= f <= 24:
                    alpha = 1.0
                elif 25 <= f <= 27:
                    alpha = (28 - f) / 4.0
                if alpha > 0.0:
                    # Base sign patch color
                    sign_col = np.array([220, 225, 230], dtype=np.float32)
                    bg_col = np.array([40, 50, 60], dtype=np.float32)
                    blended = np.rint(bg_col * (1.0 - alpha) + sign_col * alpha).astype(np.uint8)
                    frame[65:115, 110:210] = blended
                    # Subtle internal bar alternating on 2s during steady hold (frames 9..24)
                    if 9 <= f <= 24:
                        phase = ((f - 9) // 2) % 2
                        bx0 = 120 if phase == 0 else 160
                        frame[75:105, bx0:bx0 + 35] = (30, 180, 240)
            Image.fromarray(frame).save(td_p / f"f_{f:04d}.png")
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
            "-framerate", str(fps), "-i", str(td_p / "f_%04d.png"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12", "-preset", "ultrafast",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-y", str(path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr)
    return {
        "appear": 5,
        "steady_start": 8,
        "flash": 16,
        "fade_out_start": 25,
        "disappear": 28,
        "total": total,
    }


def _find_vi_test_font() -> Path | None:
    """Find any system TTF with Vietnamese glyphs for fontTools diacritic_metrics testing."""
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


class TestVisualDiagnostics(unittest.TestCase):
    def test_fit_box_vietnamese_diacritics_and_zero_pngs(self):
        if not libass_render._find_libass_library():
            self.skipTest("libass unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            proc = _run_script(
                "libass_render.py",
                "--fit-box", "120,90,460,84",
                "--fit-text", "Đêm Hè Rực Rỡ",
                "--fit-font", "DejaVu Sans",
                "--fit-an", "5",
                "--play-res", "1920x1080",
                "--compact",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep["schema"], "ass-studio.fit-box.v1")
            for k in (
                "recommended_fs", "recommended_fsp", "recommended_pos",
                "rendered_ink_bbox", "target_box", "error_px", "iterations",
            ):
                self.assertIn(k, rep)
            self.assertLessEqual(rep["error_px"], 1.0)
            bx0, by0, bx1, by1 = rep["rendered_ink_bbox"]
            bw, bh = bx1 - bx0, by1 - by0
            self.assertLessEqual(bw, 460 + 1)
            self.assertLessEqual(bh, 84 + 1)
            # Centered inside target box [120..580, 90..174]
            self.assertAlmostEqual(0.5 * (bx0 + bx1), 120 + 230, delta=2.0)
            self.assertAlmostEqual(0.5 * (by0 + by1), 90 + 42, delta=2.0)
            self.assertEqual(list(td_p.glob("*.png")), [])

            # Also verify auto \fsp tightens a wide box.
            rep_fsp = libass_render.fit_text_box(
                "100,100,520,56",
                "Đêm Hè",
                "DejaVu Sans",
                an=7,
                fsp="auto",
                play_res=(1920, 1080),
            )
            self.assertEqual(rep_fsp["schema"], "ass-studio.fit-box.v1")
            self.assertGreater(rep_fsp["recommended_fsp"], 0.0)
            self.assertLessEqual(rep_fsp["error_px"], 1.0)

    def test_libass_render_schema_and_positional_compat(self):
        proc = _run_script("libass_render.py", "--schema", "--compact")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        sch = json.loads(proc.stdout)
        self.assertEqual(sch["command"], "libass_render.py")
        for fl in ("--fit-box", "--fit-text", "--fit-font", "--fit-an", "--fit-fsp", "--play-res"):
            self.assertIn(fl, sch["optional_flags"])

        if libass_render._find_libass_library():
            with tempfile.TemporaryDirectory() as td:
                ass_p = Path(td) / "ep.ass"
                ass_p.write_text(
                    "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\n\n"
                    "[V4+ Styles]\n"
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                    "Style: Default,DejaVu Sans,28,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,5,0,0,0,1\n\n"
                    "[Events]\n"
                    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,Test\n",
                    encoding="utf-8",
                )
                rproc = _run_script("libass_render.py", str(ass_p), "--size", "320x180", "--times-ms", "500", "--compact")
                self.assertEqual(rproc.returncode, 0, rproc.stderr)
                rrep = json.loads(rproc.stdout)
                self.assertEqual(rrep["sample_count"], 1)

    def test_preview_burn_and_mpv_probe_numeric_diagnostics(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "sign.mp4"
            _make_sign_cover_video(vid)

            # Intentionally partial & color-mismatched cover patch so seam_delta_rgb, leak_pixels, and ink_bbox_delta are non-zero.
            ass_bad = td_p / "bad_cover.ass"
            ass_bad.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\nScaledBorderAndShadow: yes\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,DejaVu Sans,24,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                r"Dialogue: 0,0:00:00.00,0:00:01.00,Default,SIGN:cover,0,0,0,,{\an7\pos(100,60)\1c&H2020D0&\p1}m 0 0 l 60 0 60 50 0 50{\p0}" + "\n",
                encoding="utf-8",
            )
            proc = _run_script(
                "visual_evidence.py", "preview-burn", str(ass_bad),
                "--video", str(vid),
                "--audit-frames", "0",
                "--roi", "100,60,120,50",
                "--target-box", "100,60,120,50",
                "--diagnose",
                "--compact",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertIn("diagnostics", rep)
            d = rep["diagnostics"]
            self.assertIn("seam_delta_rgb", d)
            self.assertIn("suggested_ass_color_delta", d)
            self.assertIn("leak_pixels", d)
            self.assertIn("leak_ratio", d)
            self.assertIn("ink_bbox_delta", d)
            self.assertEqual(rep["visual_gate"]["status"], "NEEDS_FIX")
            self.assertGreater(d["leak_pixels"], 0)
            self.assertGreater(d["leak_ratio"], 0.1)
            # Cover is only 60px wide vs target_box 120px wide -> dw < -40.
            self.assertLess(d["ink_bbox_delta"]["dw"], -40)
            # Reddish cover (&H2020D0& -> RGB 208,32,32) on bluish-grey bg (200,210,220) -> large negative G/B seam delta.
            self.assertLess(d["seam_delta_rgb"][1], -50.0)
            self.assertLess(d["seam_delta_rgb"][2], -50.0)
            self.assertGreater(d["suggested_ass_color_delta"]["shift_rgb"][1], 50.0)

            # Verify full cover matching background lowers leak_pixels and ink_bbox_delta.
            ass_good = td_p / "good_cover.ass"
            ass_good.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\nScaledBorderAndShadow: yes\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,DejaVu Sans,24,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                r"Dialogue: 0,0:00:00.00,0:00:01.00,Default,SIGN:cover,0,0,0,,{\an7\pos(100,60)\1c&HDCD2C8&\p1}m 0 0 l 120 0 120 50 0 50{\p0}" + "\n",
                encoding="utf-8",
            )
            rep_good = visual_evidence.preview_burn(
                str(ass_good), str(vid), audit_frames="0",
                roi="100,60,120,50", diagnose=True,
            )
            dg = rep_good["diagnostics"]
            self.assertEqual(dg["leak_pixels"], 0)
            self.assertEqual(dg["leak_ratio"], 0.0)
            self.assertLessEqual(abs(dg["seam_delta_rgb"][0]), 6.0)
            self.assertIn("visual_gate", rep_good)
            self.assertEqual(rep_good["visual_gate"]["status"], "NUMERIC_PASS_SINGLE_CROP")

            # Verify mpv-probe auto-enables diagnostics when --roi is passed (bugfix: parse_roi NameError).
            if shutil.which("mpv"):
                mproc = _run_script(
                    "visual_evidence.py", "mpv-probe", str(ass_bad),
                    "--video", str(vid),
                    "--times", "0.1",
                    "--roi", "100,60,120,50",
                    "--target-box", "100,60,120,50",
                    "--compact",
                )
                self.assertEqual(mproc.returncode, 0, mproc.stderr)
                mrep = json.loads(mproc.stdout)
                self.assertEqual(mrep["status"], "PASS")
                md = mrep["samples"][0]["diagnostics"]
                self.assertGreater(md["leak_pixels"], 0)
                self.assertLess(md["ink_bbox_delta"]["dw"], -40)

    def test_span_detect_fade_flash_and_2s_cadence(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe unavailable")
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "span.mp4"
            truth = _make_span_detect_video(vid)

            sch_proc = _run_script("studio_pipeline.py", "span-detect", "--schema", "--compact")
            self.assertEqual(sch_proc.returncode, 0, sch_proc.stderr)
            self.assertEqual(json.loads(sch_proc.stdout)["command"], "studio_pipeline.py span-detect")

            proc = _run_script(
                "studio_pipeline.py", "span-detect",
                "--video", str(vid),
                "--start-s", "0.0",
                "--end-s", "1.67",
                "--roi", "100,60,120,60",
                "--diff-thresh", "4.0",
                "--flash-luma-jump", "45.0",
                "--compact",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep["schema"], "ass-studio.span-detect.v1")
            self.assertEqual(rep["appear_frame"], truth["appear"])
            self.assertEqual(rep["steady_start_frame"], truth["steady_start"])
            self.assertEqual(rep["fade_out_start_frame"], truth["fade_out_start"])
            self.assertEqual(rep["disappear_frame"], truth["disappear"])
            self.assertIn(truth["flash"], rep["flash_frames"])
            self.assertEqual(rep["cut_frames"], [])
            self.assertEqual(rep["cadence"], "2s")
            self.assertGreaterEqual(rep["sample_count"], 35)
            self.assertIsNotNone(rep["appear_ms"])
            self.assertGreater(rep["disappear_ms"], rep["appear_ms"])

            # Verify >640x360 split signalstats YAVG branch executes cleanly too.
            vid_hd = Path(td) / "span_hd.mp4"
            _make_span_detect_video(vid_hd, size=(720, 404))
            hd_proc = _run_script(
                "studio_pipeline.py", "span-detect",
                "--video", str(vid_hd),
                "--start-s", "0.0",
                "--end-s", "1.67",
                "--roi", "100,60,120,60",
                "--diff-thresh", "4.0",
                "--flash-luma-jump", "45.0",
                "--compact",
            )
            self.assertEqual(hd_proc.returncode, 0, hd_proc.stderr)
            hd_rep = json.loads(hd_proc.stdout)
            self.assertEqual(hd_rep["appear_frame"], truth["appear"])
            self.assertIn(truth["flash"], hd_rep["flash_frames"])
            self.assertEqual(hd_rep["cadence"], "2s")

    def test_diacritic_metrics_in_font_vi_qa_and_verify(self):
        font_p = _find_vi_test_font()
        if font_p is None:
            self.skipTest("No Vietnamese-capable system TTF found")
        metrics = font_vi_qa.measure_diacritic_metrics(font_p, text="á ấ Ắ ề ơ ư đ Đ Ơ Ư Ự")
        self.assertGreaterEqual(len(metrics), 5)
        by_char = {m["char"]: m for m in metrics}
        required_keys = (
            "char", "base_to_mark_gap_upm", "mark_to_tone_gap_upm",
            "mark_vs_stem_stroke_ratio", "right_clearance_upm", "slant_delta_deg",
        )
        for m in metrics:
            for k in required_keys:
                self.assertIn(k, m)
        if "ấ" in by_char:
            self.assertIsNotNone(by_char["ấ"]["base_to_mark_gap_upm"])
            self.assertIsNotNone(by_char["ấ"]["mark_to_tone_gap_upm"])
            self.assertIsNotNone(by_char["ấ"]["mark_vs_stem_stroke_ratio"])
            self.assertGreater(by_char["ấ"]["mark_vs_stem_stroke_ratio"], 0.2)
            self.assertLess(by_char["ấ"]["mark_vs_stem_stroke_ratio"], 2.0)
        if "Ắ" in by_char:
            self.assertIsNotNone(by_char["Ắ"]["mark_to_tone_gap_upm"])
            self.assertGreater(by_char["Ắ"]["mark_to_tone_gap_upm"], 0.0)

        # Verify font_vi_patch.py `verify` CLI exposes additive `diacritic_metrics`.
        vproc = _run_script(
            "font_vi_patch.py", "verify", str(font_p), str(font_p),
            "--text", "HANOI 1995 Đêm Hè Ơ Ư Ề Ặ",
        )
        self.assertEqual(vproc.returncode, 0, vproc.stderr)
        vrep = json.loads(vproc.stdout)
        self.assertIn("diacritic_metrics", vrep)
        self.assertIsInstance(vrep["diacritic_metrics"], list)
        self.assertGreater(len(vrep["diacritic_metrics"]), 0)
        for k in required_keys:
            self.assertIn(k, vrep["diacritic_metrics"][0])

    def test_sign_probe_default_no_ruler_and_with_ruler(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "sign.mp4"
            _make_sign_cover_video(vid)

            out_default = td_p / "probe_default"
            p1 = _run_script(
                "studio_pipeline.py", "sign-probe",
                "--video", str(vid), "--frames", "0", "--roi", "80,40,160,90",
                "--out-dir", str(out_default), "--compact",
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            r1 = json.loads(p1.stdout)
            self.assertEqual(r1["status"], "PASS")
            self.assertEqual(len(r1["cover_probes"]), 1)
            self.assertEqual(r1["ruler_crops"], [])
            self.assertFalse((out_default / "ruler_f00.png").exists())

            out_ruler = td_p / "probe_ruler"
            p2 = _run_script(
                "studio_pipeline.py", "sign-probe",
                "--video", str(vid), "--frames", "0", "--roi", "80,40,160,90",
                "--with-ruler", "--out-dir", str(out_ruler), "--compact",
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            r2 = json.loads(p2.stdout)
            self.assertEqual(len(r2["ruler_crops"]), 1)
            self.assertTrue((out_ruler / "ruler_f00.png").is_file())

    def test_sign_prepare_one_shot_and_deliver_gate_reuse_qc(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "sign.mp4"
            _make_sign_cover_video(vid)
            prep_dir = td_p / "prep"
            p = _run_script(
                "studio_pipeline.py", "sign-prepare",
                "--video", str(vid), "--frames", "0", "--roi", "80,40,160,90",
                "--text", "VIỆT NAM", "--font", "DejaVu Sans",
                "--out-dir", str(prep_dir), "--compact",
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = json.loads(p.stdout)
            self.assertEqual(rep["schema"], "ass-studio.sign-prepare.v1")
            self.assertEqual(rep["status"], "PASS")
            self.assertTrue(Path(rep["candidate_ass"]).is_file())
            self.assertTrue(Path(rep["qa_2x_png"]).is_file())
            self.assertIsNotNone(rep["fit_box"])
            self.assertIn("diagnostics", rep)
            self.assertIn(rep["visual_gate"]["status"], ("NUMERIC_PASS_SINGLE_CROP", "NEEDS_FIX"))

            # Run qc once, then reuse in deliver-gate
            qc_dir = td_p / "qc_out"
            qc_p = _run_script(
                "studio_pipeline.py", "qc", rep["candidate_ass"],
                "--skip-overflow", "--out-dir", str(qc_dir), "--compact",
            )
            self.assertEqual(qc_p.returncode, 0, qc_p.stderr)
            qc_json = td_p / "qc_saved.json"
            qc_json.write_text(qc_p.stdout, encoding="utf-8")

            dg_ok = _run_script(
                "studio_pipeline.py", "deliver-gate", rep["candidate_ass"],
                "--reuse-qc", str(qc_json), "--compact",
            )
            self.assertEqual(dg_ok.returncode, 0, dg_ok.stderr)
            self.assertTrue(json.loads(dg_ok.stdout)["checks"]["qc"]["reused"])

            # Tamper sha256 -> must fall back to fresh run_qc (reused=False)
            stale = json.loads(qc_json.read_text(encoding="utf-8"))
            stale["sha256"] = "0" * 64
            stale_p = td_p / "qc_stale.json"
            stale_p.write_text(json.dumps(stale), encoding="utf-8")
            dg_stale = _run_script(
                "studio_pipeline.py", "deliver-gate", rep["candidate_ass"],
                "--reuse-qc", str(stale_p), "--compact",
            )
            self.assertEqual(dg_stale.returncode, 0, dg_stale.stderr)
            self.assertFalse(json.loads(dg_stale.stdout)["checks"]["qc"]["reused"])

    def test_visual_gate_uses_seam_delta_vs_raw_rgb_on_bordered_signs(self):
        # High raw contrast border (175 RGB) with near-zero shift vs raw must PASS
        ok_gate = visual_evidence._evaluate_visual_gate([{
            "frame_index_0based": 8,
            "outer_ring_empty": False,
            "seam_delta_rgb": [175.0, 177.0, 170.0],
            "seam_delta_vs_raw_rgb": [0.5, -1.0, 0.0],
            "leak_ratio": 0.0,
        }])
        self.assertEqual(ok_gate["status"], "NUMERIC_PASS_SINGLE_CROP")
        self.assertEqual(ok_gate["reasons"], [])

        # Large shift vs raw must flag NEEDS_FIX with seam_delta_vs_raw_rgb reason
        bad_gate = visual_evidence._evaluate_visual_gate([{
            "frame_index_0based": 8,
            "outer_ring_empty": False,
            "seam_delta_rgb": [12.0, -8.0, 0.0],
            "seam_delta_vs_raw_rgb": [12.0, -8.0, 0.0],
            "leak_ratio": 0.0,
        }])
        self.assertEqual(bad_gate["status"], "NEEDS_FIX")
        self.assertTrue(any("seam_delta_vs_raw_rgb" in r for r in bad_gate["reasons"]))


if __name__ == "__main__":
    unittest.main()
