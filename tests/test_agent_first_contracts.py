#!/usr/bin/env python3
"""Contract tests for Agent-First CLI standardization, 0-based PTS framing, ruler-crop, and 2x preview-burn."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_io  # noqa: E402
import ass_studio_mcp  # noqa: E402
import motion_track  # noqa: E402
import occlusion_clip  # noqa: E402
import scan_layout_overflow  # noqa: E402
import surface_warp  # noqa: E402
import visual_evidence  # noqa: E402
from colab_workers import mesh_track_roto_worker  # noqa: E402


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script), *args],
        capture_output=True,
        text=True,
    )


def _make_video(path: Path, size: tuple[int, int] = (320, 180), duration: float = 0.5, fps: int = 24) -> None:
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=#284870:s={size[0]}x{size[1]}:r={fps}:d={duration}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-preset", "ultrafast",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-y", str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)


class TestAgentFirstContracts(unittest.TestCase):
    def test_uniform_schema_discovery_across_primitives(self):
        cases = [
            ("video_frames.py", ["--schema", "--compact"]),
            ("libass_render.py", ["--schema", "--compact"]),
            ("motion_track.py", ["--schema", "--compact"]),
            ("shot_detect.py", ["detect", "--schema", "--compact"]),
            ("shot_detect.py", ["sync-alass", "--schema", "--compact"]),
            ("visual_evidence.py", ["ruler-crop", "--schema", "--compact"]),
            ("visual_evidence.py", ["preview-burn", "--schema", "--compact"]),
            ("visual_evidence.py", ["blur-calib", "--schema", "--compact"]),
            ("ass_tools.py", ["inspect", "--schema", "--compact"]),
            ("ass_tools.py", ["patch", "--schema", "--compact"]),
            ("ass_tools.py", ["compare", "--schema", "--compact"]),
            ("ass_tools.py", ["lint-tags", "--schema", "--compact"]),
            ("ass_tools.py", ["timing-qc", "--schema", "--compact"]),
            ("ass_tools.py", ["font-audit", "--schema", "--compact"]),
            ("ass_tools.py", ["series-audit", "--schema", "--compact"]),
            ("ass_tools.py", ["sync-fbf", "--schema", "--compact"]),
            ("ass_tools.py", ["font-subset", "--schema", "--compact"]),
            ("ass_tools.py", ["ass2ttf", "--schema", "--compact"]),
            ("scan_layout_overflow.py", ["--schema", "--compact"]),
            ("ass_optimize.py", ["--schema", "--compact"]),
            ("studio_check.py", ["--schema", "--compact"]),
            ("shape_ops.py", ["normalize", "--schema", "--compact"]),
            ("shape_ops.py", ["mask-to-ass", "--schema", "--compact"]),
            ("shape_ops.py", ["boolean", "--schema", "--compact"]),
            ("shape_ops.py", ["offset", "--schema", "--compact"]),
            ("shape_ops.py", ["stroke-to-outline", "--schema", "--compact"]),
        ]
        for script, argv in cases:
            proc = _run_script(script, *argv)
            self.assertEqual(proc.returncode, 0, f"{script} {argv} failed: {proc.stderr}")
            data = json.loads(proc.stdout)
            self.assertIn("command", data, f"Missing command in {script} {argv}")
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1, f"Expected 1-line compact JSON for {script} {argv}")

    def test_unified_0based_frame_discovery_rebases_1based_ffmpeg_exports(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1-based ffmpeg export (frame_0001..frame_0003) without frames.json
            f1 = td_p / "one_based"
            f1.mkdir()
            for idx in (1, 2, 3):
                Image.new("RGB", (32, 24), (idx * 40, 20, 30)).save(f1 / f"frame_{idx:04d}.png")

            mt_recs = motion_track.discover_frames(f1, fallback_fps=24.0)
            sw_recs = surface_warp._load_frame_records(f1, fps=24.0)
            cw_recs = mesh_track_roto_worker._load_frame_records(f1, fps=24.0)

            self.assertEqual([r["frame_index_0based"] for r in mt_recs], [0, 1, 2])
            self.assertAlmostEqual(mt_recs[0]["pts_ms"], 0.0, places=3)
            self.assertEqual([r["frame_index"] for r in sw_recs], [0, 1, 2])
            self.assertEqual([r["frame_index_0based"] for r in sw_recs], [0, 1, 2])
            self.assertEqual(sw_recs[0]["time_ms"], 0)
            self.assertEqual([r["frame_index"] for r in cw_recs], [0, 1, 2])

            # Sparse native indices (frame_0039, frame_0041) must NOT be rebased
            f2 = td_p / "sparse"
            f2.mkdir()
            for idx in (39, 41):
                Image.new("RGB", (32, 24), (10, 20, 30)).save(f2 / f"frame_{idx:04d}.png")

            mt_sp = motion_track.discover_frames(f2, fallback_fps=24.0)
            sw_sp = surface_warp._load_frame_records(f2, fps=24.0)
            self.assertEqual([r["frame_index_0based"] for r in mt_sp], [39, 41])
            self.assertEqual([r["frame_index"] for r in sw_sp], [39, 41])

            # Natural sort order (frame_2 before frame_10)
            f3 = td_p / "natural"
            f3.mkdir()
            for idx in (0, 2, 10):
                Image.new("RGB", (32, 24), (10, 20, 30)).save(f3 / f"frame_{idx}.png")
            sw_nat = surface_warp._load_frame_records(f3, fps=24.0)
            self.assertEqual([r["frame_index"] for r in sw_nat], [0, 2, 10])

    def test_ruler_crop_points_alias_and_mcp_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src = td_p / "src.png"
            # Left half RGB(200, 40, 10) -> ASS &H0A28C8& ; Right half RGB(10, 180, 90) -> ASS &H5AB40A&
            arr = np.zeros((80, 120, 3), dtype=np.uint8)
            arr[:, :60] = (200, 40, 10)
            arr[:, 60:] = (10, 180, 90)
            Image.fromarray(arr).save(src)

            out_cli = td_p / "ruler_cli.png"
            proc = _run_script(
                "visual_evidence.py", "ruler-crop", str(src),
                "--roi", "10,10,100,60", "--zoom", "2",
                "--points", "30,40;90,40",
                "--output", str(out_cli), "--force", "--compact",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertEqual(rep["schema"], "ass-studio.ruler-crop.v1")
            self.assertEqual(rep["samples"][0]["ass_color"], "&H0A28C8&")
            self.assertEqual(rep["samples"][1]["ass_color"], "&H5AB40A&")
            self.assertTrue(out_cli.is_file())
            with Image.open(out_cli) as im:
                # 100x60 zoomed 2x + 28px header
                self.assertEqual(im.size, (200, 120 + 28))

            # Verify MCP ass_visual(action="ruler_crop")
            out_mcp = td_p / "ruler_mcp.png"
            mcp_res = json.loads(ass_studio_mcp.dispatch_ass_visual(
                "ruler_crop",
                image_path=str(src),
                output_path=str(out_mcp),
                roi="10,10,100,60",
                zoom=2,
                points="30,40",
                force=True,
            ))
            self.assertEqual(mcp_res["schema"], "ass-studio.ruler-crop.v1")
            self.assertEqual(mcp_res["samples"][0]["ass_color"], "&H0A28C8&")
            self.assertTrue(out_mcp.is_file())

    def test_preview_burn_1shot_roi_2x_crop_without_out_video_and_mcp(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "clip.mp4"
            ass = td_p / "sign.ass"
            crop_png = td_p / "qa_2x.png"
            _make_video(vid, size=(320, 180), duration=0.35, fps=24)
            ass.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\nScaledBorderAndShadow: yes\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Arial,24,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                r"Dialogue: 0,0:00:00.00,0:00:01.00,Default,SIGN:box,0,0,0,,{\an7\pos(100,50)\1c&H00D0FF&\p1}m 0 0 l 60 0 60 40 0 40{\p0}" + "\n",
                encoding="utf-8",
            )

            proc = _run_script(
                "visual_evidence.py", "preview-burn", str(ass),
                "--video", str(vid),
                "--audit-frames", "0,4",
                "--roi", "80,40,100,60",
                "--zoom", "2",
                "--grid-step", "20",
                "--crop-out", str(crop_png),
                "--force", "--compact",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertIsNone(rep["out"])
            self.assertEqual(rep["roi"], [80, 40, 100, 60])
            self.assertEqual(rep["zoom"], 2)
            self.assertEqual(rep["grid_step"], 20)
            self.assertEqual(len(rep["audit_frames"]), 2)
            self.assertGreater(rep["audit_frames"][0]["mae_rgb_255"], 10.0)
            self.assertTrue(crop_png.is_file())
            with Image.open(crop_png) as im:
                # 3 tiles of 200px wide + 4*8px gaps = 632px wide
                self.assertEqual(im.width, 100 * 2 * 3 + 8 * 4)

            # Verify MCP ass_visual(action="preview_burn") crop-only mode
            mcp_crop = td_p / "mcp_qa_2x.png"
            mcp_rep = json.loads(ass_studio_mcp.dispatch_ass_visual(
                "preview_burn",
                ass_path=str(ass),
                video_path=str(vid),
                audit_frames=[0],
                roi="80,40,100,60",
                zoom=2,
                crop_out=str(mcp_crop),
                force=True,
            ))
            self.assertEqual(mcp_rep["schema"], "ass-studio.preview-burn.v1")
            self.assertTrue(mcp_crop.is_file())

    def test_agent_io_canonical_parsers(self):
        self.assertEqual(agent_io.parse_roi_xywh("10,20,30,40"), (10.0, 20.0, 30.0, 40.0))
        self.assertEqual(agent_io.parse_points_list("10,20; 30.5,40.5"), [(10.0, 20.0), (30.5, 40.5)])
        self.assertEqual(agent_io.parse_play_res("1920x1080"), (1920, 1080))
        with self.assertRaises(ValueError):
            agent_io.parse_roi_xywh("10,20,0,40")

    def test_audit_round1_direct_manifest_roi_and_libass_overflow(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            f0 = td_p / "frame_000000.png"
            Image.new("RGB", (64, 48), (40, 80, 120)).save(f0)
            manifest = td_p / "frames.json"
            manifest.write_text(json.dumps({
                "frames": [{"frame_index_0based": 0, "pts_time_s": 0.0, "file": "frame_000000.png"}]
            }), encoding="utf-8")

            # discover_frames accepts direct frames.json path (matching surface_warp & object_clip docs)
            recs = motion_track.discover_frames(manifest, fallback_fps=24.0)
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["frame_index_0based"], 0)
            self.assertEqual(recs[0]["file"], f0.resolve())

            # occlusion_clip accepts both standardized x,y,w,h and legacy 4-int X Y W H
            self.assertEqual(occlusion_clip._parse_roi_tokens(["10,20,30,40"]), (10, 20, 30, 40))
            self.assertEqual(occlusion_clip._parse_roi_tokens(["10", "20", "30", "40"]), (10, 20, 30, 40))
            with self.assertRaises(ValueError):
                occlusion_clip._parse_roi_tokens(["10,20,0,40"])

            # ruler_crop accepts tuple ROI and refuses overwriting source even with force=True
            out_r = td_p / "ruler_tuple.png"
            rep = visual_evidence.ruler_crop(f0, out_r, roi=(4, 4, 40, 30), zoom=2, force=True)
            self.assertEqual(rep["roi"], [4, 4, 40, 30])
            self.assertTrue(out_r.is_file())
            with self.assertRaises(ValueError):
                visual_evidence.ruler_crop(f0, f0, roi="4,4,40,30", force=True)

            # scan_layout_overflow works with libass SONAME fallback & --compact
            ass_p = td_p / "dial.ass"
            ass_p.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 640\nPlayResY: 360\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Dial,DejaVu Sans,30,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,40,40,20,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:02.00,Dial,Char,0,0,0,,Short line\n",
                encoding="utf-8",
            )
            if scan_layout_overflow._find_libass_library():
                proc = _run_script("scan_layout_overflow.py", str(ass_p), "--compact")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                ov = json.loads(proc.stdout)
                self.assertEqual(ov["play_res_x"], 640)
                self.assertEqual(ov["total_overflows"], 0)

    def test_audit_round2_mcp_coercion_sheet_roi_and_oob_clipping(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            f0 = td_p / "frame_000000.png"
            Image.new("RGB", (80, 60), (40, 80, 120)).save(f0)

            # Geometric OOB ROI clipping: (-10, 5, 50, 30) intersects [0..80, 0..60] as [0, 5, 40, 30]
            out_oob = td_p / "ruler_oob.png"
            rep_oob = visual_evidence.ruler_crop(f0, out_oob, roi="-10,5,50,30", zoom=1, force=True)
            self.assertEqual(rep_oob["roi"], [0, 5, 40, 30])

            # sheet --roi accepts both standardized x,y,w,h and legacy 4-int LTRB
            manifest = td_p / "frames.json"
            manifest.write_text(json.dumps({
                "frames": [{"frame_index_0based": 0, "pts_time_s": 0.0, "file": "frame_000000.png"}]
            }), encoding="utf-8")
            out_xywh = td_p / "sheet_xywh"
            p1 = _run_script("visual_evidence.py", "sheet", str(manifest), "--roi", "10,10,40,30", "--output", str(out_xywh), "--force", "--compact")
            self.assertEqual(p1.returncode, 0, p1.stderr)
            ev1 = json.loads((out_xywh / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(ev1["panels"][0]["native_crop_box"], [10, 10, 50, 40])

            out_ltrb = td_p / "sheet_ltrb"
            p2 = _run_script("visual_evidence.py", "sheet", str(manifest), "--roi", "10", "10", "50", "40", "--output", str(out_ltrb), "--force", "--compact")
            self.assertEqual(p2.returncode, 0, p2.stderr)
            ev2 = json.loads((out_ltrb / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(ev2["panels"][0]["native_crop_box"], [10, 10, 50, 40])

            # MCP coercion: list ROI on ruler_crop + string blurs/play_res alias on blur_calib
            out_mcp = td_p / "mcp_list_roi.png"
            mcp_r = json.loads(ass_studio_mcp.dispatch_ass_visual(
                "ruler_crop",
                image_path=str(f0),
                output_path=str(out_mcp),
                roi=[10, 10, 40, 30],
                zoom=2,
                force=True,
            ))
            self.assertEqual(mcp_r["roi"], [10, 10, 40, 30])
            # String audit_frames does not crash with ValueError on comma
            mcp_pb_err = json.loads(ass_studio_mcp.dispatch_ass_visual(
                "preview_burn",
                ass_path=str(td_p / "missing.ass"),
                video_path=str(td_p / "missing.mp4"),
                audit_frames="0,4",
                roi=[10, 10, 40, 30],
                crop_out=str(td_p / "x.png"),
            ))
            self.assertEqual(mcp_pb_err.get("ok"), False)

    def test_all_29_entrypoints_top_level_and_subcmd_schema_compact_plus_guards(self):
        all_entrypoints = [
            "studio_pipeline.py", "ass_studio_mcp.py", "colab_bridge.py", "studio_check.py",
            "video_frames.py", "visual_evidence.py", "shot_detect.py", "scan_layout_overflow.py", "libass_render.py",
            "ass_tools.py", "ass_organize.py", "ass_optimize.py", "shape_ops.py", "craft_bridge.py",
            "motion_track.py", "motion_studio.py", "motion_fit.py", "surface_warp.py", "object_clip.py", "occlusion_clip.py",
            "font_db.py", "typesetting_fonts.py", "font_vi_patch.py", "font_pack.py", "cel_font.py",
            "ocr_worker.py", "alignment/sub_align.py", "kfx_inspect.py", "typesetting_subs.py",
        ]
        for ep in all_entrypoints:
            proc = _run_script(ep, "--schema", "--compact")
            self.assertEqual(proc.returncode, 0, f"{ep} --schema --compact failed: {proc.stderr}")
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1, f"{ep} --schema --compact not 1-line JSON")
            data = json.loads(proc.stdout)
            self.assertEqual(data.get("schema"), "ass-studio.cli-schema.v1", f"Unexpected schema for {ep}: {data}")
            self.assertIn("command", data)

        # Subcommand schema discovery on all newly standardized Font/OCR/Karaoke/Craft/Alignment CLIs
        subcmd_cases = [
            ("font_vi_patch.py", ["plan", "--schema", "--compact"]),
            ("font_vi_patch.py", ["patch", "--schema", "--compact"]),
            ("font_vi_patch.py", ["qa", "--schema", "--compact"]),
            ("font_db.py", ["match-font", "--schema", "--compact"]),
            ("font_db.py", ["search", "--schema", "--compact"]),
            ("typesetting_fonts.py", ["search", "--schema", "--compact"]),
            ("typesetting_fonts.py", ["detect", "--schema", "--compact"]),
            ("font_pack.py", ["subset", "--schema", "--compact"]),
            ("font_pack.py", ["ass2ttf", "--schema", "--compact"]),
            ("ocr_worker.py", ["preflight", "--schema", "--compact"]),
            ("ocr_worker.py", ["batch-extract", "--schema", "--compact"]),
            ("typesetting_subs.py", ["search", "--schema", "--compact"]),
            ("craft_bridge.py", ["render-compare", "--schema", "--compact"]),
            ("alignment/sub_align.py", ["sanitize-sync", "--schema", "--compact"]),
        ]
        for ep, argv in subcmd_cases:
            proc = _run_script(ep, *argv)
            self.assertEqual(proc.returncode, 0, f"{ep} {argv} failed: {proc.stderr}")
            data = json.loads(proc.stdout)
            self.assertEqual(data.get("schema"), "ass-studio.cli-schema.v1")
            self.assertEqual(len(proc.stdout.strip().splitlines()), 1)

        # Reject bogus flags alongside --schema
        for ep, argv in (
            ("font_vi_patch.py", ["plan", "--schema", "--bogus-xyz"]),
            ("font_db.py", ["stats", "--schema", "--bogus-xyz"]),
            ("ocr_worker.py", ["preflight", "--schema", "--bogus-xyz"]),
            ("kfx_inspect.py", ["--schema", "--bogus-xyz"]),
            ("cel_font.py", ["--schema", "--bogus-xyz"]),
            ("craft_bridge.py", ["check", "--schema", "--bogus-xyz"]),
        ):
            proc = _run_script(ep, *argv)
            self.assertNotEqual(proc.returncode, 0, f"{ep} {argv} must reject unknown flags")

        # Internal modules emit structured internal_module JSON pointer when run directly
        for mod in (
            "agent_io.py",
            "bezier_fit.py",
            "depctrl_craft.py",
            "surface_warp_diagnose.py",
            "surface_warp_mesh.py",
            "surface_warp_ribbon.py",
            "object_clip_perception.py",
            "object_clip_temporal.py",
            "font_vi_geometry.py",
            "font_vi_qa.py",
        ):
            proc = _run_script(mod)
            self.assertEqual(proc.returncode, 2, f"Internal module {mod} should exit 2 when run directly")
            err_doc = json.loads(proc.stderr)
            self.assertEqual(err_doc["ok"], False)
            self.assertEqual(err_doc["error"]["code"], "internal_module")
            self.assertIn("scripts/", err_doc["error"]["use_entrypoint"])

        # Standalone degradation without agent_io.py for newly standardized scripts
        with tempfile.TemporaryDirectory(prefix="standalone_af_") as td:
            iso = Path(td) / "scripts"
            iso.mkdir()
            for name in ("cel_font.py", "font_pack.py", "motion_fit.py", "typesetting_subs.py", "ocr_worker.py", "craft_bridge.py"):
                shutil.copyfile(SCRIPTS_DIR / name, iso / name)
                p = subprocess.run(
                    [sys.executable, str(iso / name), "--schema", "--compact"],
                    cwd=td, capture_output=True, text=True,
                )
                self.assertEqual(p.returncode, 0, f"{name} standalone --schema failed: {p.stderr}")
                self.assertEqual(json.loads(p.stdout)["schema"], "ass-studio.cli-schema.v1")

        # Zero legacy --sample-points drift in references/
        for md in (ROOT / "references").rglob("*.md"):
            self.assertNotIn("--sample-points", md.read_text(encoding="utf-8"), f"Legacy --sample-points left in {md}")


if __name__ == "__main__":
    unittest.main()
