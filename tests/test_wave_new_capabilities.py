#!/usr/bin/env python3
"""Unit tests for Wave 1, 3, and 4 capabilities (schemas, metrics/SoM, non-rigid warp, Colab offload)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
WORKERS_DIR = SCRIPTS_DIR / "colab_workers"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(WORKERS_DIR) not in sys.path:
    sys.path.insert(0, str(WORKERS_DIR))

import agent_io  # noqa: E402
import ass_tools  # noqa: E402
import colab_bridge  # noqa: E402
import motion_studio  # noqa: E402
import studio_pipeline  # noqa: E402
import visual_evidence  # noqa: E402


class TestWave1SchemasAndMetrics(unittest.TestCase):
    def test_agent_io_emit_error_and_schema(self):
        import io
        buf_err = io.StringIO()
        rc = agent_io.emit_error(
            "bad_field",
            "Expected int",
            field_path="$.cadence",
            hint="Use 1, 2, or 3.",
            schema_cmd="python3 scripts/motion_studio.py tps-warp --schema",
            exit_code=2,
            stream=buf_err,
        )
        self.assertEqual(rc, 2)
        parsed = json.loads(buf_err.getvalue())
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error"]["field_path"], "$.cadence")
        self.assertIn("hint", parsed["error"])

        buf_out = io.StringIO()
        rc_s = agent_io.emit_schema({"schema": "demo.v1", "minimal_example": {"a": 1}}, compact=True, stream=buf_out)
        self.assertEqual(rc_s, 0)
        self.assertEqual(json.loads(buf_out.getvalue())["schema"], "demo.v1")

    def test_3d_layoutres_guard_warn_fail_and_pass(self):
        ass_missing = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Sign,Arial,48\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.00,0:00:01.00,Sign,S,0,0,0,,{\\frx20\\org(960,540)}3D\n"
        )
        doc_miss = ass_tools.Document(ass_missing.encode("utf-8"))
        g_warn = studio_pipeline._check_3d_layoutres_guard(doc_miss, strict=False)
        self.assertEqual(g_warn["status"], "WARN")
        self.assertTrue(g_warn["uses_3d_tags"])
        self.assertEqual(set(g_warn["missing_headers"]), {"LayoutResX", "LayoutResY", "ScaledBorderAndShadow"})

        g_fail = studio_pipeline._check_3d_layoutres_guard(doc_miss, strict=True)
        self.assertEqual(g_fail["status"], "FAIL")

        ass_ok = ass_missing.replace(
            "PlayResY: 1080\n",
            "PlayResY: 1080\nLayoutResX: 1920\nLayoutResY: 1080\nScaledBorderAndShadow: yes\n",
        )
        g_pass = studio_pipeline._check_3d_layoutres_guard(ass_tools.Document(ass_ok.encode("utf-8")), strict=True)
        self.assertEqual(g_pass["status"], "PASS")

    def test_visual_evidence_compare_metrics_and_som_sheet(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            img_a = td_p / "a.png"
            img_b = td_p / "b.png"
            som_p = td_p / "som.json"

            ia = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
            ImageDraw.Draw(ia).rectangle((25, 40, 65, 75), fill=(255, 255, 255, 255))
            ia.save(img_a)

            ib = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
            ImageDraw.Draw(ib).rectangle((30, 37, 70, 72), fill=(255, 160, 140, 255))
            ib.save(img_b)

            som_p.write_text(json.dumps([
                {"id": "Q1", "x": 30, "y": 37},
                {"id": "S1", "x": 30, "y": 37, "w": 40, "h": 35, "color": [80, 220, 255]},
            ]), encoding="utf-8")

            comp_rep = visual_evidence.compare_images(img_a, img_b, td_p / "diff", som_marks=som_p, force=True)
            m = comp_rep["metrics"]
            self.assertAlmostEqual(m["shift_px"]["dx"], 5.0, delta=0.25)
            self.assertAlmostEqual(m["shift_px"]["dy"], -3.0, delta=0.25)
            self.assertGreater(m["iou_mask"], 0.4)
            self.assertLess(m["iou_mask"], 0.95)
            self.assertGreater(m["delta_e_oklab_p95"], 0.05)
            self.assertTrue((td_p / "diff" / "scaffold.png").is_file())
            self.assertEqual(comp_rep["scaffold"]["som_marks_count"], 2)

            # Also test SoM on make_sheet
            manifest_p = td_p / "frames.json"
            manifest_p.write_text(json.dumps({
                "frames": [{"frame_index_0based": 0, "pts_ms_rounded": 0, "file": str(img_a)}]
            }), encoding="utf-8")
            sheet_rep = visual_evidence.make_sheet(manifest_p, td_p / "sheet_out", width=128, som_marks=som_p, force=True)
            self.assertEqual(sheet_rep["som_marks_count"], 2)
            self.assertTrue(Path(sheet_rep["scaffold_sheet"]).is_file())


class TestWave3NonRigidWarp(unittest.TestCase):
    def test_deform_drawing_envelope_expands_chains_and_subdivides_scurve(self):
        # Antisymmetric S-wave across 4x4 grid (midpoint t=0.5 has zero vertical shift, t=0.25/0.75 bends)
        grid = [[[i * 50.0, j * 25.0] for j in range(4)] for i in range(4)]
        grid[1][0][1] -= 20.0
        grid[2][0][1] += 20.0
        warped = motion_studio.deform_drawing_envelope("m 0 0 l 150 0 150 75 0 75 c", grid, max_curve_err=0.5, subdivide=True)
        self.assertTrue(warped.startswith("m "))
        self.assertTrue(warped.endswith(" c"))
        self.assertIn(" b ", warped)

        # --no-subdivide still keeps all 4 corners (previous chained-l bug dropped corners)
        warped_no_sub = motion_studio.deform_drawing_envelope("m 0 0 l 150 0 150 75 0 75 c", grid, subdivide=False)
        self.assertEqual(warped_no_sub.count(" l "), 3)

    def test_tps_warp_visibility_cadence_and_per_char_jacobian(self):
        src_pts = [[0.0, 0.0], [100.0, 0.0], [100.0, 50.0], [0.0, 50.0], [50.0, 0.0], [50.0, 50.0]]
        # Frame 0: rotated ~ +15 deg clockwise in Y-down screen coords (j0 = [cos, sin])
        import math
        ang = math.radians(15.0)
        ca, sa = math.cos(ang), math.sin(ang)
        dst_rot = [[x * ca - y * sa, x * sa + y * ca] for x, y in src_pts]
        frames = [
            {"time_ms": 0, "end_ms": 42, "dst_points": dst_rot, "visibility": [1, 1, 1, 1, 1, 1]},
            {"time_ms": 42, "end_ms": 83, "dst_points": dst_rot, "visibility": [1, 1, 1, 0, 0, 0]},  # <4 visible -> fallback
            {"time_ms": 83, "end_ms": 125, "dst_points": dst_rot, "visibility": [1, 1, 1, 1, 1, 1]},
        ]
        tps_rep = motion_studio.generate_tps_warp_sequence({
            "drawing": "m 0 0 l 100 0 100 50 0 50 c",
            "src_points": src_pts,
            "frames": frames,
            "cadence": 2,
            "max_cmds_per_frame": 600,
        })
        self.assertEqual(tps_rep["event_count"], 2)
        self.assertFalse(tps_rep["budget_exceeded"])

        pcw_rep = motion_studio.generate_per_char_warp({
            "chars": [{"char": "V", "x": 50.0, "y": 25.0}],
            "src_points": src_pts,
            "frames": frames[:1],
        })
        self.assertEqual(pcw_rep["event_count"], 1)
        ev0 = pcw_rep["events"][0]
        # ASS CCW frz should be ~ -15 deg for clockwise Y-down rotation
        self.assertAlmostEqual(ev0["frz"], -15.0, delta=0.5)
        self.assertAlmostEqual(ev0["fscx"], 100.0, delta=1.0)
        self.assertAlmostEqual(ev0["fscy"], 100.0, delta=1.0)

    def test_fold_shading_strip_and_shadow_layer(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "cloth.png"
            im = Image.new("RGB", (160, 80), (235, 235, 235))
            ImageDraw.Draw(im).rectangle((55, 0, 105, 79), fill=(95, 95, 95))
            im.save(fp)

            strip_res = motion_studio.generate_fold_shading({
                "frame_png": str(fp),
                "roi": [0, 0, 160, 80],
                "mode": "strip",
                "axis": "x",
                "bands": 8,
                "base_color_rgb": [240, 220, 200],
                "text": "VẢI",
            })
            self.assertEqual(strip_res["mode"], "strip")
            self.assertGreaterEqual(strip_res["strip_count"], 2)
            self.assertTrue(all("\\clip(" in ln for ln in strip_res["lines"]))

            shad_res = motion_studio.generate_fold_shading({
                "frame_png": str(fp),
                "roi": [0, 0, 160, 80],
                "mode": "shadow-layer",
                "warped_drawing": "m 40 10 l 120 10 120 70 40 70 c",
            })
            self.assertEqual(shad_res["mode"], "shadow-layer")
            self.assertGreaterEqual(shad_res["shadow_contours"], 1)
            self.assertTrue(shad_res["boolean_intersected"], f"Expected boolean intersection to succeed, warnings={shad_res.get('warnings')}")
            self.assertEqual(shad_res["warnings"], [])
            self.assertEqual(len(shad_res["lines"]), 1)
            self.assertIn("\\p1", shad_res["lines"][0])

    def test_tps_duplicate_points_no_crash_and_subdivide_cmd_cap_and_no_neg_zero(self):
        # Duplicate source points must NOT crash scipy RBFInterpolator with Singular matrix
        src_dup = [[0.0, 0.0], [100.0, 0.0], [100.0, 50.0], [0.0, 50.0], [0.0, 0.0]]
        dst_dup = [[0.0, 0.0], [100.0, 0.0], [100.0, 50.0], [0.0, 50.0], [0.0, 0.0]]
        fn = motion_studio.fit_tps_warp(src_dup, dst_dup)
        pt = fn([50.0, 25.0])
        self.assertAlmostEqual(float(pt[0]), 50.0, delta=0.1)
        self.assertAlmostEqual(float(pt[1]), 25.0, delta=0.1)

        # Hard max_total_cmds cap prevents exponential subdivision blowup
        grid = [[[i * 50.0, j * 25.0] for j in range(4)] for i in range(4)]
        grid[1][0][1] -= 30.0
        grid[2][0][1] += 30.0
        cmds_capped = motion_studio.subdivide_ass_drawing(
            "m 0 0 l 150 0 150 75 0 75 c",
            lambda p: [p[0], p[1] + 25.0 * __import__("math").sin(p[0] / 15.0)],
            max_curve_err=0.1,
            max_depth=6,
            max_total_cmds=10,
        )
        self.assertLessEqual(len(cmds_capped), 10)

        # Zero rotation must never emit \frz-0.00
        pcw = motion_studio.generate_per_char_warp({
            "chars": [{"char": "A", "x": 50.0, "y": 25.0}],
            "src_points": [[0.0, 0.0], [100.0, 0.0], [100.0, 50.0], [0.0, 50.0]],
            "frames": [{"time_ms": 0, "end_ms": 100, "dst_points": [[0.0, 0.0], [100.0, 0.0], [100.0, 50.0], [0.0, 50.0]]}],
        })
        self.assertNotIn("\\frz-0.00", pcw["events"][0]["ass_line"])
        self.assertIn("\\frz0.00", pcw["events"][0]["ass_line"])


class TestWave4ColabBridgeAndWorkers(unittest.TestCase):
    def test_colab_bridge_mocked_never_spawns_real_vm(self):
        with mock.patch("colab_bridge._find_bin", side_effect=lambda n: f"/usr/bin/{n}"), \
             mock.patch("colab_bridge._run_cmd", return_value={"cmd": ["colab"], "returncode": 0, "stdout": "ok", "stderr": ""}) as m_run:
            st = colab_bridge.cmd_status(include_usage=True)
            self.assertEqual(st["schema"], "ass-studio.colab-status.v1")
            self.assertTrue(st["sessions"]["available"])

            start_res = colab_bridge.cmd_start(session="ass-test", gpu="T4", dry_run=False)
            self.assertEqual(start_res["session"], "ass-test")
            self.assertGreaterEqual(m_run.call_count, 3)

            stop_res = colab_bridge.cmd_stop(session="ass-test", dry_run=False)
            self.assertFalse(stop_res["dry_run"])

            ephem = colab_bridge.cmd_run("mesh-track", mode="ephemeral", gpu="T4", worker_args=["--grid", "6x6"], dry_run=True)
            self.assertEqual(ephem["commands"][0][1:4], ["run", "--gpu", "T4"])
            warm = colab_bridge.cmd_run(
                "audio",
                mode="warm",
                session="ass-test",
                uploads=[("local.wav", "/content/local.wav")],
                downloads=[("/content/audio_evidence.json", "audio_evidence.json")],
                dry_run=True,
            )
            self.assertEqual(len(warm["commands"]), 3)

            cpu_plan = colab_bridge.cmd_run("ocr-sr", mode="ephemeral", gpu="none", dry_run=True)
            self.assertNotIn("--gpu", cpu_plan["commands"][0])

            # Managed ephemeral lifecycle for workers with uploads/downloads or sibling_deps (param-opt)
            po_plan = colab_bridge.cmd_run(
                "param-opt",
                mode="ephemeral",
                gpu="T4",
                uploads=[("raw.png", "/content/raw.png")],
                downloads=[("/content/opt.json", "opt.json")],
                dry_run=True,
            )
            self.assertTrue(po_plan["managed_ephemeral"])
            self.assertTrue(any("libass_render.py" in p for p in po_plan["sibling_uploads"]))
            self.assertEqual(po_plan["cleanup_commands"][0][1], "stop")

        # Verify cleanup `colab stop` ALWAYS fires even when `colab exec` fails in managed ephemeral mode
        call_log = []
        def _fake_run(cmd, timeout=120):
            call_log.append(cmd)
            if "exec" in cmd:
                return {"cmd": cmd, "returncode": 1, "stdout": "", "stderr": "exec boom"}
            return {"cmd": cmd, "returncode": 0, "stdout": "ok", "stderr": ""}

        with mock.patch("colab_bridge._find_bin", return_value="/usr/bin/colab"), \
             mock.patch("colab_bridge._run_cmd", side_effect=_fake_run):
            with self.assertRaisesRegex(ValueError, "exec boom"):
                colab_bridge.cmd_run(
                    "audio",
                    mode="ephemeral",
                    gpu="T4",
                    uploads=[("ep.wav", "/content/ep.wav")],
                    dry_run=False,
                )
        self.assertTrue(any(c[1] == "stop" for c in call_log), f"Expected colab stop cleanup in {call_log}")

    def test_workers_help_schema_and_cpu_fallbacks(self):
        import cv2
        import numpy as np
        from PIL import Image
        import audio_align_worker
        import mesh_track_roto_worker
        import ocr_sr_sign_scan_worker

        for worker_name in (
            "audio_align_worker.py",
            "mesh_track_roto_worker.py",
            "ocr_sr_sign_scan_worker.py",
            "param_opt_worker.py",
        ):
            p_h = subprocess.run([sys.executable, str(WORKERS_DIR / worker_name), "--help"], capture_output=True, text=True, check=True)
            self.assertIn("--schema", p_h.stdout)
            p_s = subprocess.run([sys.executable, str(WORKERS_DIR / worker_name), "--schema", "--compact"], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(p_s.stdout)["schema"], "ass-studio.cli-schema.v1")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1. CPU PyrLK mesh-track fallback -> feeds directly into tps-warp
            frames_dir = td_p / "frames"
            frames_dir.mkdir()
            base_img = np.zeros((120, 160, 3), dtype=np.uint8)
            cv2.rectangle(base_img, (40, 30), (110, 80), (200, 180, 150), -1)
            cv2.circle(base_img, (60, 50), 6, (40, 40, 220), -1)
            cv2.circle(base_img, (90, 60), 6, (40, 220, 40), -1)
            m_warp = np.float32([[1, 0, 6], [0, 1, -2]])
            shifted_img = cv2.warpAffine(base_img, m_warp, (160, 120))
            cv2.imwrite(str(frames_dir / "f000.png"), base_img)
            cv2.imwrite(str(frames_dir / "f001.png"), shifted_img)

            mesh_rep = mesh_track_roto_worker.run_mesh_track_roto(
                task="both",
                frames_dir=frames_dir,
                roi="35,25,80,60",
                grid="3x3",
                device="cpu",
                out_dir=td_p / "mesh_out",
                force=True,
            )
            self.assertEqual(mesh_rep["mesh_track"]["backend"], "cv2_pyrlk_cpu_fallback")
            self.assertEqual(mesh_rep["roto"]["status"], "UNKNOWN")
            tps_out = motion_studio.generate_tps_warp_sequence({
                "drawing": "m 45 35 l 105 35 105 75 45 75 c",
                "mesh_track_json": mesh_rep["mesh_track"]["output"],
            })
            self.assertEqual(tps_out["event_count"], 2)

            # 2. OCR SR bicubic fallback + sign-scan UNKNOWN
            sr_rep = ocr_sr_sign_scan_worker.run_ocr_sr(
                input_dir=frames_dir,
                out_dir=td_p / "sr_out",
                crop_roi="30,20,90,70",
                scale=2,
                backend="bicubic_fallback",
                force=True,
            )
            self.assertEqual(sr_rep["count"], 2)
            self.assertEqual(sr_rep["outputs"][0]["size"], [180, 140])

            # 3. Audio align honest UNKNOWN when no ASR backend installed
            wav_p = td_p / "dummy.wav"
            wav_p.write_bytes(b"RIFF")
            with mock.patch("audio_align_worker.probe_audio_backends", return_value={
                "torch": False, "audio_separator": False, "silero_vad": False,
                "qwen_asr": False, "whisperx": False, "faster_whisper": False, "pyannote_audio": False,
            }):
                aud_rep = audio_align_worker.run_audio_alignment(wav_p, skip_bgm_sep=True)
            self.assertEqual(aud_rep["status"], "UNKNOWN")
            self.assertTrue(aud_rep["advisory_only"])

    def test_param_opt_worker_with_libass_if_available(self):
        import numpy as np
        from PIL import Image
        import libass_render
        import param_opt_worker
        import visual_evidence

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            spec = {
                "roi": [60, 30, 160, 100],
                "text": "T",
                "fontsize": 48,
                "init_params": {"pos_x": 140.0, "pos_y": 80.0, "fscx": 100.0, "fscy": 100.0, "frz": 0.0, "blur": 0.0, "color_rgb": [255, 255, 255]},
                "optimize_keys": ["pos_x", "pos_y"],
                "max_evals": 30,
            }
            try:
                renderer = libass_render.Renderer((280, 160), (280, 160), [])
                renderer.load(param_opt_worker._build_ass_bytes(spec, spec["init_params"], (280, 160)))
                head, _ = renderer.render(500)
                premult = visual_evidence._head_to_premultiplied_rgba_255(head, (280, 160))
                renderer.close()
            except Exception as exc:
                self.skipTest(f"libass unavailable for param_opt test: {exc}")

            a = premult[:, :, 3:4]
            rgb = np.where(a > 1.0, premult[:, :, :3] * (255.0 / np.maximum(a, 1.0)), 0.0)
            rgba = np.clip(np.concatenate([rgb, a], axis=2), 0, 255).astype("uint8")
            raw_png = td_p / "target.png"
            Image.fromarray(rgba, mode="RGBA").save(raw_png)

            perturbed = dict(spec)
            perturbed["init_params"] = dict(spec["init_params"], pos_x=134.0, pos_y=84.0)
            rep = param_opt_worker.run_param_opt(raw_png, perturbed)
            self.assertEqual(rep["status"], "PASS")
            self.assertLessEqual(rep["loss_after"], rep["loss_before"])
            self.assertAlmostEqual(rep["best_params"]["pos_x"], 140.0, delta=1.5)
            self.assertAlmostEqual(rep["best_params"]["pos_y"], 80.0, delta=1.5)


if __name__ == "__main__":
    unittest.main()
