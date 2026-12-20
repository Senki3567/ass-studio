"""Unit tests for the Hybrid 85/15 Agent Efficiency & Token Optimization release.

Covers:
  - P0.1: `--override-frames <delta.json>` on `surface_warp.py spline-fbf` & `project`
          (dense + keyframe-first specs, byte-identical untouched frames, override_ratio)
  - P0.2: Universal `suspect_frames` MAD + geometric screening & Tier-2 `zoom_audit_cmd`
  - P0.3: `surface_warp.py keyframe-select` and `auto-ribbon --select-keyframes`
  - Tier-1/Tier-2 Visual QA budget (`preview-burn --all-unique-sheet` compact 320px / 16-panel defaults)
  - P1.4: Quick-Start 40-line headers on core references & `SKILL.md < 9500 bytes`
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import surface_warp  # noqa: E402
import surface_warp_diagnose  # noqa: E402
import visual_evidence  # noqa: E402


def _make_smooth_curved_frames(n: int = 24) -> list[dict]:
    frames = []
    for i in range(n):
        t = i / float(max(1, n - 1))
        dx = i * 2.5
        dy = 10.0 * math.sin(2.0 * math.pi * t)
        bow = 12.0 + 8.0 * math.cos(2.0 * math.pi * t)
        pts = [
            [round(100.0 + dx, 2), round(220.0 + dy, 2)],
            [round(180.0 + dx, 2), round(220.0 + dy - bow * 0.75, 2)],
            [round(260.0 + dx, 2), round(220.0 + dy - bow, 2)],
            [round(340.0 + dx, 2), round(220.0 + dy - bow * 0.75, 2)],
            [round(420.0 + dx, 2), round(220.0 + dy, 2)],
        ]
        frames.append({
            "frame_index": i,
            "time_ms": i * 42,
            "end_ms": (i + 1) * 42,
            "control_points": pts,
            "height_px": 38.0,
        })
    return frames


class TestUniversalSuspectFrames(unittest.TestCase):
    def test_clean_sequence_has_zero_suspects(self) -> None:
        frames = _make_smooth_curved_frames(20)
        res = surface_warp_diagnose.detect_suspect_frames(frames, roi=[80, 120, 420, 200], output_ass="cand.ass")
        self.assertEqual(res["suspect_frames"], [])
        self.assertEqual(res["suspect_frame_indices"], [])
        self.assertIsNone(res["zoom_audit_cmd"])
        self.assertEqual(res["stats"]["frame_count"], 20)

    def test_flags_bend_center_and_arc_outliers_with_zoom_cmd(self) -> None:
        frames = _make_smooth_curved_frames(20)
        # Frame 5: sharp endpoint bend
        frames[5]["control_points"][-1] = [
            frames[5]["control_points"][-2][0] + 8.0,
            frames[5]["control_points"][-2][1] + 95.0,
        ]
        # Frame 11: midpoint center jump
        frames[11]["control_points"] = [[p[0] + 80.0, p[1] - 70.0] for p in frames[11]["control_points"]]
        # Frame 16: severe arc-length contraction (0.45x)
        p0 = frames[16]["control_points"][0]
        frames[16]["control_points"] = [
            [round(p0[0] + (p[0] - p0[0]) * 0.45, 2), round(p0[1] + (p[1] - p0[1]) * 0.45, 2)]
            for p in frames[16]["control_points"]
        ]

        res = surface_warp_diagnose.detect_suspect_frames(
            frames, roi="80,120,420,200", output_ass="/tmp/cand.ass", video_hint="clip.mkv"
        )
        self.assertEqual(res["suspect_frame_indices"], [5, 11, 16])
        reasons = {s["f"]: s["why"] for s in res["suspect_frames"]}
        self.assertIn("endpoint_bend_", reasons[5])
        self.assertIn("center_jump_", reasons[11])
        self.assertIn("arc_jump_", reasons[16])
        cmd = res["zoom_audit_cmd"]
        self.assertIsNotNone(cmd)
        self.assertIn("preview-burn /tmp/cand.ass clip.mkv", cmd)
        self.assertIn("--audit-frames 5,11,16", cmd)
        self.assertIn("--roi 80,120,420,200", cmd)
        self.assertIn("--zoom 2", cmd)


class TestKeyframeSelect(unittest.TestCase):
    def test_select_spline_keyframes_condenses_dense_sequence(self) -> None:
        frames = _make_smooth_curved_frames(30)
        doc = surface_warp.select_spline_keyframes(
            {"frames": frames, "height_px": 38.0, "spline_basis": "natural_cubic"},
            min_keyframes=5,
            max_keyframes=8,
            error_tol_px=3.5,
            control_points_count=5,
        )
        self.assertEqual(doc["schema"], "ass-studio.spline-fbf.v1")
        kfs = doc["spline_keyframes"]
        self.assertGreaterEqual(len(kfs), 5)
        self.assertLessEqual(len(kfs), 8)
        self.assertEqual(kfs[0]["frame_index"], 0)
        self.assertEqual(kfs[-1]["frame_index"], 29)
        self.assertEqual(len(doc["frames"]), 30)
        self.assertLess(doc["selection_summary"]["compression_ratio"], 0.35)

        # Roundtrip keyframe-first doc directly into project_surface_sequence
        proj = surface_warp.project_surface_sequence({
            **doc,
            "surface": "spline_fbf",
            "render_mode": "vector",
            "drawing": "m 0 0 l 100 0 100 24 0 24 c",
            "lock_shot_height": True,
        })
        self.assertEqual(proj["event_count"], 30)
        self.assertEqual(proj["culled_count"], 0)
        self.assertEqual(proj["suspect_frames"], [])

    def test_cli_keyframe_select_and_schema(self) -> None:
        p_schema = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "keyframe-select", "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        s = json.loads(p_schema.stdout)
        self.assertEqual(s["schema"], "ass-studio.cli-schema.v1")
        self.assertEqual(s["command"], "surface_warp.py keyframe-select")

        frames = _make_smooth_curved_frames(24)
        with tempfile.TemporaryDirectory(prefix="kf_cli_") as td:
            td_p = Path(td)
            src_p = td_p / "dense.json"
            out_p = td_p / "kf.json"
            src_p.write_text(json.dumps({"frames": frames, "height_px": 38.0}), encoding="utf-8")
            p = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "keyframe-select",
                    str(src_p), "--min-keyframes", "5", "--max-keyframes", "8",
                    "--output", str(out_p), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            rep = json.loads(p.stdout)
            self.assertTrue(out_p.is_file())
            kf_cnt = rep["selection_summary"]["selected_keyframe_count"]
            self.assertGreaterEqual(kf_cnt, 5)
            self.assertLessEqual(kf_cnt, 8)
            saved = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["spline_keyframes"]), kf_cnt)


class TestOverrideFramesDeltaPatch(unittest.TestCase):
    def test_override_frames_preserves_untouched_frames_byte_for_byte(self) -> None:
        clean = _make_smooth_curved_frames(20)
        corrupted = json.loads(json.dumps(clean))
        corrupted[4]["control_points"][-1][1] += 95.0
        corrupted[13]["control_points"] = [[p[0] + 70.0, p[1] - 60.0] for p in corrupted[13]["control_points"]]

        base_spec = {
            "surface": "spline_fbf",
            "render_mode": "vector",
            "drawing": "m 0 0 l 120 0 120 28 0 28 c",
            "height_px": 38.0,
            "lock_shot_height": True,
            "anchor": "center",
            "scale_mode": "uniform_height",
            "spline_basis": "natural_cubic",
            "frames": corrupted,
        }
        before = surface_warp.project_surface_sequence(base_spec)
        self.assertEqual([s["f"] for s in before["suspect_frames"]], [4, 13])

        # Test dict-keyed delta format ("frame_index_0based" & "time_ms" forms also supported)
        delta_doc = {
            "override_frames": [
                {"frame_index_0based": 4, "control_points": clean[4]["control_points"], "height_px": 38.0},
                {"time_ms": clean[13]["time_ms"], "control_points": clean[13]["control_points"], "height_px": 38.0},
            ]
        }
        after = surface_warp.project_surface_sequence({**base_spec, "override_frames": delta_doc})
        self.assertEqual(after["suspect_frames"], [])
        self.assertEqual(after["override_count"], 2)
        self.assertAlmostEqual(after["override_ratio"], 0.1, places=4)

        b_lines = [ev["ass_line"] for ev in before["events"]]
        a_lines = [ev["ass_line"] for ev in after["events"]]
        self.assertEqual(len(b_lines), 20)
        self.assertEqual(len(a_lines), 20)
        changed = [i for i in range(20) if b_lines[i] != a_lines[i]]
        self.assertEqual(changed, [4, 13])

    def test_override_frames_cli_on_project_with_keyframe_first_spec(self) -> None:
        clean = _make_smooth_curved_frames(18)
        kf_doc = surface_warp.select_spline_keyframes({"frames": clean, "height_px": 38.0}, min_keyframes=5, max_keyframes=7)
        with tempfile.TemporaryDirectory(prefix="ov_cli_") as td:
            td_p = Path(td)
            spec_p = td_p / "kf_spec.json"
            spec_p.write_text(json.dumps({
                **kf_doc,
                "surface": "spline_fbf",
                "render_mode": "vector",
                "drawing": "m 0 0 l 100 0 100 24 0 24 c",
                "lock_shot_height": True,
            }), encoding="utf-8")

            # Override a single intermediate frame via map format {"9": {...}}
            shifted_pts = [[p[0], p[1] - 12.0] for p in clean[9]["control_points"]]
            delta_p = td_p / "delta.json"
            delta_p.write_text(json.dumps({"9": {"control_points": shifted_pts, "height_px": 38.0}}), encoding="utf-8")
            ass_base = td_p / "base.ass"
            ass_ov = td_p / "ov.ass"

            subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "project", str(spec_p), "--output-ass", str(ass_base), "--compact"],
                capture_output=True, text=True, check=True,
            )
            p_ov = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "surface_warp.py"), "project", str(spec_p),
                    "--override-frames", str(delta_p), "--output-ass", str(ass_ov), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            rep_ov = json.loads(p_ov.stdout)
            self.assertEqual(rep_ov["override_count"], 1)
            self.assertIn(9, rep_ov["override_frames_applied"])
            l_base = [ln for ln in ass_base.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
            l_ov = [ln for ln in ass_ov.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
            self.assertNotEqual(l_base[9], l_ov[9])
            # Frame 0 (far from the two neighbors of keyframe 9) stays identical
            self.assertEqual(l_base[0], l_ov[0])

    def test_auto_ribbon_select_keyframes_and_suspect_frames(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ar_kf_") as td:
            td_p = Path(td)
            fdir = td_p / "frames"
            fdir.mkdir()
            for i in range(10):
                im = Image.new("RGB", (240, 140), (20, 24, 30))
                dr = ImageDraw.Draw(im)
                y0 = 52 + int(round(4.0 * math.sin(i * 0.6)))
                dr.rectangle((35 + i * 2, y0, 195 + i * 2, y0 + 28), fill=(235, 235, 240))
                im.save(fdir / f"frame_{i:04d}.png")
            spline_out = td_p / "spline_kf.json"
            res = surface_warp.run_auto_ribbon(
                frames_dir=fdir,
                frame_range=(0, 9),
                roi=(20, 30, 210, 90),
                mask_mode="auto",
                extract_mode="medial",
                export_spline_json=spline_out,
                select_keyframes=True,
                min_keyframes=5,
                max_keyframes=6,
                control_points_count=4,
            )
            self.assertIn("suspect_frames", res)
            self.assertIn("zoom_audit_cmd", res)
            self.assertTrue(spline_out.is_file())
            exported = json.loads(spline_out.read_text(encoding="utf-8"))
            self.assertIn("spline_keyframes", exported)
            self.assertGreaterEqual(len(exported["spline_keyframes"]), 5)
            self.assertLessEqual(len(exported["spline_keyframes"]), 6)


class TestTier1VisualQABudget(unittest.TestCase):
    def test_all_unique_sheet_compact_defaults_fit_16_panels_at_320px(self) -> None:
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory(prefix="tier1_qa_") as td:
            td_p = Path(td)
            vid = td_p / "shot.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi",
                    "-i", "color=c=#20242c:s=640x360:d=0.25:r=24",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid),
                ],
                capture_output=True, check=True,
            )
            ass_p = td_p / "sub.ass"
            ass_p.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 640\nPlayResY: 360\n\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,28\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:00.25,Default,S,0,0,0,,{\\pos(320,180)}SIGN\n",
                encoding="utf-8",
            )
            sheet_p = td_p / "overview.png"
            rep = visual_evidence.preview_burn(
                ass_p, vid,
                all_unique_sheet=sheet_p,
                frame_range=(0, 5),
                cadence_thresh=0.0,
                roi="40,40,560,280",
                force=True,
            )
            self.assertEqual(len(rep["all_unique_sheets"]), 1)
            with Image.open(rep["all_unique_sheets"][0]) as out_img:
                # Default sheet_cols=2, tile_width=320 -> pair_w <= 646 -> total sheet width <= 1350px
                self.assertLessEqual(out_img.width, 1360)


class TestQuickStartDocsAndSkillBudget(unittest.TestCase):
    def test_skill_md_under_9500_bytes_and_has_hybrid_workflow(self) -> None:
        skill_p = ROOT / "SKILL.md"
        size = skill_p.stat().st_size
        self.assertLess(size, 9500, f"SKILL.md is {size} bytes (budget < 9500)")
        text = skill_p.read_text(encoding="utf-8")
        self.assertIn("Hybrid 85/15", text)
        self.assertIn("suspect_frames", text)
        self.assertIn("--override-frames", text)

    def test_core_references_have_40_line_quick_start_headers(self) -> None:
        targets = [
            ROOT / "references/core/cli-reference.md",
            ROOT / "references/typeset-motion/non-rigid-surface-warp.md",
            ROOT / "references/typeset-motion/fbf-object-clip.md",
        ]
        for path in targets:
            lines = path.read_text(encoding="utf-8").splitlines()
            head = "\n".join(lines[:40])
            self.assertIn("Quick-Start", head, f"Missing Quick-Start header in first 40 lines of {path.name}")


if __name__ == "__main__":
    unittest.main()
