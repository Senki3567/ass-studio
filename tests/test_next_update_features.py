#!/usr/bin/env python3
"""Unit tests covering the P0/P1/P2 next-update features of ASS Studio:
- P0.1: surface_warp.py spline_fbf (natural_cubic & bezier, anchor, scale_mode, keyframe interp, vector + per-char)
- P0.2: auto-ribbon proposal export (--export-spline) & geometric quality checks (endpoint_bend_deg, center_drift_px)
- P0.3: visual_evidence.py preview-burn --all-unique-sheet (pagination, cadence dedup, frames-json)
- P1.4: unified object_clip.py (detect, probe --arch, --backend onnx) and removal of occlusion_clip.py
- P1.5: models/fontdna-v2/manifest.json lazy download + SHA-256 verification + offline handling
- P1.6 & P2.7: lean-core sync_skill.sh budget (<= 100 files, < 5 MB), AGENTS.md 7 laws, zero hardcoded cut-test ROI
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


class TestSplineFBFAndRibbonProposal(unittest.TestCase):
    def test_spline_fbf_vector_and_per_char_and_keyframes(self):
        import surface_warp

        # Vector mode with keyframe interpolation & natural cubic basis
        spec_vec = {
            "surface": "spline_fbf",
            "render_mode": "vector",
            "drawing": "m 0 0 l 100 0 100 28 0 28 c",
            "height_px": 32.0,
            "lock_shot_height": True,
            "anchor": "center",
            "scale_mode": "uniform_height",
            "spline_basis": "natural_cubic",
            "frames": [
                {"time_ms": 0, "end_ms": 40, "frame_index_0based": 0},
                {"time_ms": 40, "end_ms": 80, "frame_index_0based": 1},
                {"time_ms": 80, "end_ms": 120, "frame_index_0based": 2},
            ],
            "keyframes": [
                {"time_ms": 0, "control_points": [[100.0, 200.0], [180.0, 185.0], [260.0, 185.0], [340.0, 200.0]], "height_px": 32.0},
                {"time_ms": 80, "control_points": [[110.0, 190.0], [190.0, 175.0], [270.0, 175.0], [350.0, 190.0]], "height_px": 32.0},
            ],
        }
        rep_vec = surface_warp.project_surface_sequence(spec_vec)
        self.assertEqual(rep_vec["surface"], "spline_fbf")
        self.assertEqual(rep_vec["event_count"], 3)
        self.assertEqual(rep_vec["culled_count"], 0)
        self.assertTrue(all("\\p1}" in ev["ass_line"] for ev in rep_vec["events"]))

        # Bezier basis + fit_arc + anchor left + per-char mode
        spec_char = {
            "surface": "spline_fbf",
            "render_mode": "per-char",
            "text": "HẢI ĐĂNG",
            "fontsize": 36.0,
            "char_advance_px": 22.0,
            "height_px": 36.0,
            "anchor": "left",
            "scale_mode": "fit_arc",
            "spline_basis": "bezier",
            "frames": [
                {"time_ms": 0, "end_ms": 80, "control_points": [[80.0, 160.0], [180.0, 140.0], [280.0, 160.0]]},
            ],
        }
        rep_char = surface_warp.project_surface_sequence(spec_char)
        self.assertEqual(rep_char["render_mode"], "per-char")
        self.assertGreaterEqual(rep_char["event_count"], 7)
        self.assertTrue(all("\\pos(" in ev["ass_line"] and "\\frz" in ev["ass_line"] for ev in rep_char["events"]))

    def test_spline_fbf_cli_and_schema(self):
        p_schema = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "spline-fbf", "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        d = json.loads(p_schema.stdout)
        self.assertEqual(d["schema"], "ass-studio.cli-schema.v1")
        self.assertEqual(d["command"], "surface_warp.py spline-fbf")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            spec_p = td_p / "spline.json"
            out_ass = td_p / "out.ass"
            spec_p.write_text(json.dumps({
                "drawing": "m 0 0 l 90 0 90 24 0 24 c",
                "height_px": 28.0,
                "frames": [
                    {"time_ms": 0, "end_ms": 100, "control_points": [[50.0, 90.0], [140.0, 78.0], [230.0, 92.0]]},
                ],
            }), encoding="utf-8")
            p_run = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "spline-fbf", str(spec_p), "--output-ass", str(out_ass), "--compact"],
                capture_output=True, text=True, check=True,
            )
            rep = json.loads(p_run.stdout)
            self.assertEqual(rep["event_count"], 1)
            self.assertTrue(out_ass.is_file())
            self.assertIn("\\p1}", out_ass.read_text(encoding="utf-8"))

    def test_geometric_quality_gate_endpoint_bend_and_center_drift(self):
        import surface_warp_diagnose

        g_pass = surface_warp_diagnose.evaluate_surface_quality_gate(
            {"max_endpoint_bend_deg": 12.0, "max_center_drift_px": 18.0},
        )
        self.assertEqual(g_pass["status"], "PASS")

        g_warn = surface_warp_diagnose.evaluate_surface_quality_gate(
            {"max_endpoint_bend_deg": 42.0, "max_center_drift_px": 95.0},
        )
        self.assertEqual(g_warn["status"], "WARN")
        warn_codes = [i["code"] for i in g_warn["issues"]]
        self.assertIn("elevated_endpoint_bend", warn_codes)
        self.assertIn("moderate_center_drift", warn_codes)

        g_fail = surface_warp_diagnose.evaluate_surface_quality_gate(
            {"max_endpoint_bend_deg": 68.0, "max_center_drift_px": 150.0},
        )
        self.assertEqual(g_fail["status"], "FAIL")

    def test_auto_ribbon_export_spline_proposal(self):
        try:
            import cv2  # noqa: F401
            import numpy as np  # noqa: F401
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("cv2/numpy/PIL required")

        import surface_warp_ribbon

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fdir = td_p / "frames"
            fdir.mkdir()
            for idx in range(3):
                im = Image.new("RGB", (320, 180), (25, 25, 35))
                dr = ImageDraw.Draw(im)
                y_off = idx * 3
                poly = [(40, 70 + y_off), (160, 58 + y_off), (280, 72 + y_off), (280, 112 + y_off), (160, 98 + y_off), (40, 110 + y_off)]
                dr.polygon(poly, fill=(235, 235, 235))
                im.save(fdir / f"frame_{idx:04d}.png")
            spline_out = td_p / "proposal.json"
            rep = surface_warp_ribbon.run_auto_ribbon(
                frames_dir=fdir,
                roi="20,30,280,120",
                mask_mode="bright-cloth",
                cols=16,
                control_points_count=4,
                export_spline_json=spline_out,
                force=True,
            )
            self.assertEqual(rep["schema"], "ass-studio.auto-ribbon.v1")
            self.assertTrue(spline_out.is_file())
            prop = json.loads(spline_out.read_text(encoding="utf-8"))
            self.assertEqual(prop["schema"], "ass-studio.spline-fbf.v1")
            self.assertEqual(prop["surface"], "spline_fbf")
            self.assertGreaterEqual(len(prop["frames"]), 1)
            self.assertEqual(len(prop["frames"][0]["control_points"]), 4)
            self.assertIn("max_endpoint_bend_deg", rep["metrics"])
            self.assertIn("max_center_drift_px", rep["metrics"])


class TestAllUniqueSheetVisualQA(unittest.TestCase):
    def test_preview_burn_all_unique_sheet_and_pagination(self):
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.skipTest("ffmpeg/ffprobe required")
        import visual_evidence

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "clip.mp4"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=0.35", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)],
                capture_output=True, check=True,
            )
            ass_p = td_p / "test.ass"
            ass_p.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\n\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,24\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:00.35,Default,,0,0,0,,{\\an5\\pos(160,90)}TEST\n",
                encoding="utf-8",
            )
            out_sheet = td_p / "qa_unique.png"
            # Force pagination: 6 unique frames, max_panels_per_sheet=4 -> 2 sheet PNGs
            rep = visual_evidence.preview_burn(
                ass_p, vid,
                all_unique_sheet=out_sheet,
                frame_range=(0, 5),
                cadence_thresh=0.0,
                roi="40,30,240,120",
                max_panels_per_sheet=4,
                sheet_cols=2,
                force=True,
            )
            self.assertEqual(rep["unique_frame_count"], 6)
            self.assertEqual(len(rep["all_unique_sheets"]), 2)
            for s in rep["all_unique_sheets"]:
                self.assertTrue(Path(s).is_file())


class TestUnifiedObjectClip(unittest.TestCase):
    def test_occlusion_clip_removed_and_unified_cli_present(self):
        self.assertFalse((SCRIPTS_DIR / "occlusion_clip.py").exists())
        p_det = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "detect", "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        det_schema = json.loads(p_det.stdout)
        self.assertEqual(det_schema["schema"], "ass-studio.cli-schema.v1")
        self.assertIn("detect", det_schema.get("subcommands", {}))

        p_probe = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "probe", "--arch", "auto", "--compact"],
            capture_output=True, text=True, check=True,
        )
        probe_d = json.loads(p_probe.stdout)
        self.assertIn("backends", probe_d)
        self.assertIn("onnx", probe_d["backends"]["local_backends"])
        self.assertEqual(probe_d["backends"]["supported_archs"], ["birefnet", "isnetis"])


class TestFontDNAManifestAndLazyDownload(unittest.TestCase):
    def test_manifest_exists_and_lazy_download_sha256_checks(self):
        manifest_p = ROOT / "models" / "fontdna-v2" / "manifest.json"
        self.assertTrue(manifest_p.is_file())
        man = json.loads(manifest_p.read_text(encoding="utf-8"))
        self.assertEqual(man["schema"], "ass-studio.model-manifest.v1")
        self.assertEqual(man["filename"], "glyphdna.onnx")
        self.assertTrue(len(man["urls"]) >= 1)
        self.assertEqual(man["sha256"], "5f1feeb2f48346a08d0d7a0f26dbc4658347f6f5efe28fa21fb2200c361cc174")
        self.assertTrue(man["verify_sha256"])

        import font_db

        fake_bytes = b"ONNX-FAKE-FONTDNA-WEIGHTS-V2"
        good_sha = hashlib.sha256(fake_bytes).hexdigest()
        bad_sha = "0" * 64

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cache_dir = td_p / "cache"
            m_good = td_p / "manifest_good.json"
            m_good.write_text(json.dumps({
                "schema": "ass-studio.model-manifest.v1",
                "filename": "glyphdna.onnx",
                "cache_relpath": "models/fontdna-v2/glyphdna_good.onnx",
                "env_override": "ASS_STUDIO_TEST_FONTDNA_UNUSED",
                "urls": ["https://example.invalid/glyphdna.onnx"],
                "sha256": good_sha,
                "verify_sha256": True,
            }), encoding="utf-8")

            m_bad = td_p / "manifest_bad.json"
            m_bad.write_text(json.dumps({
                "schema": "ass-studio.model-manifest.v1",
                "filename": "glyphdna.onnx",
                "cache_relpath": "models/fontdna-v2/glyphdna_bad.onnx",
                "env_override": "ASS_STUDIO_TEST_FONTDNA_UNUSED",
                "urls": ["https://example.invalid/glyphdna.onnx"],
                "sha256": bad_sha,
                "verify_sha256": True,
            }), encoding="utf-8")

            with mock.patch.dict(os.environ, {"ASS_STUDIO_CACHE_DIR": str(cache_dir)}, clear=False):
                # Without auto_download -> returns None cleanly
                self.assertIsNone(font_db.resolve_fontdna_model(auto_download=False, manifest_path=m_good))
                # Offline blocked -> raises RuntimeError
                with self.assertRaises(RuntimeError):
                    font_db.resolve_fontdna_model(auto_download=True, allow_network=False, manifest_path=m_good)

                # Mock HTTP response -> SHA-256 mismatch rejected and temp cleaned
                class _FakeResp(io.BytesIO):
                    def __enter__(self):
                        return self
                    def __exit__(self, *a):
                        return False

                with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: _FakeResp(fake_bytes)):
                    with self.assertRaises(ValueError):
                        font_db.resolve_fontdna_model(auto_download=True, allow_network=True, manifest_path=m_bad)
                    self.assertFalse((cache_dir / "models" / "fontdna-v2" / "glyphdna_bad.onnx").exists())

                    # Valid SHA-256 succeeds and caches file
                    out_p = font_db.resolve_fontdna_model(auto_download=True, allow_network=True, manifest_path=m_good)
                    self.assertIsNotNone(out_p)
                    self.assertTrue(out_p.is_file())
                    self.assertEqual(out_p.read_bytes(), fake_bytes)


class TestPackagingAndDocsSync(unittest.TestCase):
    def test_agents_md_seven_laws_and_no_hardcoded_cut_test_roi(self):
        agents_txt = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("7 core invariants", agents_txt)
        for p in [
            ROOT / "SKILL.md",
            ROOT / "README.md",
            ROOT / "references" / "core" / "cli-reference.md",
            ROOT / "references" / "typeset-motion" / "non-rigid-surface-warp.md",
            SCRIPTS_DIR / "surface_warp.py",
        ]:
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("170,0,1520,1040", txt, f"Hardcoded cut-test ROI found in {p}")
            self.assertNotIn("occlusion_clip.py", txt, f"Deprecated occlusion_clip.py mention in {p}")

    def test_lean_core_sync_within_file_and_size_budget(self):
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "lean_core"
            subprocess.run(["bash", str(SCRIPTS_DIR / "sync_skill.sh"), str(dst)], capture_output=True, text=True, check=True)
            files = [p for p in dst.rglob("*") if p.is_file()]
            pyc_files = [p for p in files if p.suffix == ".pyc" or "__pycache__" in p.parts]
            self.assertEqual(pyc_files, [], f"sync_skill.sh left bytecode artifacts: {pyc_files}")
            total_bytes = sum(p.stat().st_size for p in files)
            self.assertLessEqual(len(files), 100, f"Lean core file count {len(files)} exceeds 100")
            self.assertLess(total_bytes, 5 * 1024 * 1024, f"Lean core size {total_bytes} exceeds 5 MB")
            self.assertFalse((dst / "scripts" / "colab_workers").exists())
            self.assertFalse((dst / "scripts" / "colab_bridge.py").exists())
            self.assertTrue((dst / "models" / "fontdna-v2" / "manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
