#!/usr/bin/env python3
"""Tests for empirical MCP catalog leverage, svg-to-ass clipping, motion_track --emit-ass, and MCP wrapper actions."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ass_studio_mcp  # noqa: E402
import craft_bridge  # noqa: E402
import motion_track  # noqa: E402


SAMPLE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">
  <rect x="10" y="10" width="80" height="60" fill="#ff3300"/>
  <rect x="100" y="20" width="80" height="50" fill="#0066ff"/>
</svg>
"""


def _make_textured_frame(width=240, height=160, seed=5):
    rng = np.random.default_rng(seed)
    img = rng.integers(35, 220, (height, width, 3), dtype=np.uint8)
    img = cv2.GaussianBlur(img, (5, 5), 1.3)
    cv2.rectangle(img, (55, 35), (165, 115), (220, 80, 50), 2)
    cv2.circle(img, (110, 75), 22, (60, 210, 175), -1)
    cv2.line(img, (65, 45), (155, 105), (250, 245, 230), 2)
    cv2.line(img, (65, 105), (155, 45), (25, 35, 45), 2)
    return img


class TestMCPLeverage(unittest.TestCase):
    def test_recipes_have_verified_command_ids_and_no_dummy_coords(self):
        expected = {
            "cleanplate_to_ass_vector",
            "hikari_auto_typeset",
            "pc_delete_fill_cleanplate",
            "hikari_node_trace_vector",
            "logo_trace",
            "pc_cleanplate_inpaint",
            "occlusion_roto",
            "hikari_typeset_verify",
        }
        self.assertTrue(expected.issubset(set(craft_bridge.CRAFT_RECIPES.keys())))

        def _flatten_recipe_steps(rec):
            flat = []
            for s in rec.get("mcp_steps", []):
                tool = s.get("tool", "")
                if tool.endswith(".command_batch"):
                    app = tool.split(".", 1)[0]
                    for sub in (s.get("args") or {}).get("steps", []):
                        flat.append({"tool": f"{app}.command_run", "command": sub.get("id"), "args": sub.get("params") or {}})
                else:
                    flat.append(s)
            return flat

        # Confirm zero recipes have >=2 consecutive unbatched same-app *.command_run calls
        for rname, rec in craft_bridge.CRAFT_RECIPES.items():
            raw_steps = rec.get("mcp_steps", [])
            for a, b in zip(raw_steps, raw_steps[1:]):
                t_a, t_b = a.get("tool", ""), b.get("tool", "")
                if t_a.endswith(".command_run") and t_a == t_b and t_a.split(".", 1)[0] in ("photocraft", "effectcraft", "vectorcraft"):
                    self.fail(f"{rname}: consecutive unbatched {t_a} steps")
            for s in raw_steps:
                if s.get("tool", "").endswith(".command_batch"):
                    bsteps = (s.get("args") or {}).get("steps", [])
                    self.assertGreaterEqual(len(bsteps), 2, rname)
                    for sub in bsteps:
                        self.assertIsInstance(sub.get("id"), str, rname)
                        self.assertIsInstance(sub.get("params"), dict, rname)

        # Confirm recipe --check embeds app availability in 1 call
        rc_proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "recipe", "logo_trace", "--check", "--compact"],
            capture_output=True, text=True,
        )
        self.assertEqual(rc_proc.returncode, 0, rc_proc.stderr)
        rc_data = json.loads(rc_proc.stdout)
        self.assertIn("app_availability", rc_data)
        self.assertIn("vectorcraft", rc_data["app_availability"])
        self.assertIn("installed", rc_data["app_availability"]["vectorcraft"])

        # Confirm HikariSub multi-search_tools recipes carry parallel hints
        self.assertIn("parallel_note", craft_bridge.CRAFT_RECIPES["hikari_auto_typeset"])
        self.assertTrue(any(s.get("parallel") for s in craft_bridge.CRAFT_RECIPES["hikari_auto_typeset"]["mcp_steps"]))

        # Confirm param bug fixes in recipes
        logo_flat = _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES["logo_trace"])
        logo_steps = {s.get("command"): s.get("args", {}) for s in logo_flat}
        self.assertIn("params", logo_steps["imageTrace.make"])
        self.assertEqual(logo_steps["imageTrace.make"]["params"]["palette"], "limited")
        self.assertIn("object.path.cleanUp", logo_steps)
        self.assertTrue(logo_steps["object.path.cleanUp"]["hairlineSlivers"])
        self.assertIn("path", logo_steps["document.compare"])
        self.assertNotIn("referencePath", logo_steps["document.compare"])

        sign3d_steps = {s.get("command"): s.get("args", {}) for s in _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES["sign_3d_tracked"])}
        self.assertIn("picks", sign3d_steps["recolor.pickTheme"])

        # Confirm verifier #16 live-schema fixes across recipes
        roto_steps = {s.get("command"): s.get("args", {}) for s in _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES["occlusion_roto"])}
        self.assertEqual(roto_steps["roto.model.select"]["id"], "sam2.1-hiera-small")
        self.assertNotIn("model", roto_steps["roto.model.select"])
        self.assertEqual(roto_steps["roto.stroke"]["kind"], "fg")
        self.assertNotIn("mode", roto_steps["roto.stroke"])

        subj_steps = {s.get("command"): s.get("args", {}) for s in _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES["pc_subject_clip"])}
        self.assertEqual(subj_steps["select.modify.contract"]["radius"], 1)
        self.assertNotIn("pixels", subj_steps["select.modify.contract"])

        cp_vec_flat = _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES["cleanplate_to_ass_vector"])
        cp_vec_cmds = [s.get("command") for s in cp_vec_flat]
        cp_vec_map = {s.get("command"): s.get("args", {}) for s in cp_vec_flat}
        self.assertEqual(cp_vec_map["select.modify.expand"]["radius"], 3)
        self.assertEqual(set(cp_vec_map["image.crop"].keys()), {"x", "y", "width", "height"})
        self.assertIn("edit.copy", cp_vec_cmds)
        self.assertLess(cp_vec_cmds.index("edit.copy"), cp_vec_cmds.index("clipboard.exportSvg"))

        del_fill_map = {s.get("command"): s.get("args", {}) for s in _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES["pc_delete_fill_cleanplate"])}
        self.assertIn("file.placeEmbedded", del_fill_map)
        self.assertIn("select.loadLuminosity", del_fill_map)
        self.assertEqual(del_fill_map["select.modify.expand"]["radius"], 2)
        self.assertNotIn("document.sampleColor", del_fill_map)

        for rname in ("logo_trace", "cleanplate_to_ass_vector", "vc_clip_offset_ribbon"):
            cmds = [s.get("command") for s in _flatten_recipe_steps(craft_bridge.CRAFT_RECIPES[rname])]
            self.assertIn("clipboard.exportSvg", cmds, rname)
            self.assertIn("edit.copy", cmds, rname)
            self.assertLess(cmds.index("edit.copy"), cmds.index("clipboard.exportSvg"), rname)

        for rname, rec in craft_bridge.CRAFT_RECIPES.items():
            for s in _flatten_recipe_steps(rec):
                if s.get("command") in ("select.modify.expand", "select.modify.contract"):
                    self.assertIn("radius", s.get("args", {}), rname)
                    self.assertNotIn("pixels", s.get("args", {}), rname)

        # Ensure no hardcoded [640,360] placeholder coords remain in any recipe
        for rname, rec in craft_bridge.CRAFT_RECIPES.items():
            blob = json.dumps(rec)
            self.assertNotIn("[640, 360]", blob, f"Hardcoded [640,360] in {rname}")
            self.assertNotIn("[640,360]", blob, f"Hardcoded [640,360] in {rname}")
            self.assertNotIn('"x": 640, "y": 360', blob, f"Hardcoded xy 640,360 in {rname}")

        # Live binary catalog cross-check when CLIs exist on machine
        pc_bin = shutil.which("photocraft-cli")
        ec_bin = shutil.which("effectcraft-cli")
        vc_bin = shutil.which("vectorcraft-cli")
        pc_cmds = (
            {
                m.group(1)
                for line in subprocess.check_output([pc_bin, "commands"], text=True, stderr=subprocess.DEVNULL).splitlines()
                if (m := re.match(r"^([a-zA-Z0-9_.]+)\s{2,}", line))
            }
            if pc_bin else None
        )
        ec_cmds = (
            {
                m.group(1)
                for line in subprocess.check_output([ec_bin, "commands"], text=True, stderr=subprocess.DEVNULL).splitlines()
                if (m := re.match(r"^([a-zA-Z0-9_.]+)\s{2,}", line))
            }
            if ec_bin else None
        )
        if vc_bin:
            vc_raw = json.loads(subprocess.check_output([vc_bin, "commands"], text=True, stderr=subprocess.DEVNULL))
            vc_items = vc_raw if isinstance(vc_raw, list) else vc_raw.get("commands", [])
            vc_cmds = {c["id"] for c in vc_items if "id" in c}
        else:
            vc_cmds = None

        for rname, rec in craft_bridge.CRAFT_RECIPES.items():
            for step in _flatten_recipe_steps(rec):
                tool = step.get("tool", "")
                cmd = step.get("command")
                if not cmd:
                    continue
                if tool.startswith("photocraft.") and pc_cmds is not None:
                    self.assertIn(cmd, pc_cmds, f"{rname}: invalid PC cmd {cmd}")
                elif tool.startswith("effectcraft.") and ec_cmds is not None:
                    self.assertIn(cmd, ec_cmds, f"{rname}: invalid EC cmd {cmd}")
                elif tool.startswith("vectorcraft.") and vc_cmds is not None:
                    self.assertIn(cmd, vc_cmds, f"{rname}: invalid VC cmd {cmd}")

    def test_svg_to_ass_clip_drawing_and_clip_mask(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            svg_p = td_p / "patch.svg"
            svg_p.write_text(SAMPLE_SVG, encoding="utf-8")

            # Layered + raw --clip-drawing
            out_ass = td_p / "layered_clip.ass"
            p = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "svg-to-ass", str(svg_p),
                    "--mode", "layered", "--seam-bord", "0.35",
                    "--clip-drawing", "m 0 0 l 200 0 200 100 0 100",
                    "--out", str(out_ass), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            meta = json.loads(p.stdout)
            self.assertTrue(meta["has_clip"])
            txt = out_ass.read_text(encoding="utf-8")
            dlg_lines = [ln for ln in txt.splitlines() if ln.startswith("Dialogue:")]
            self.assertEqual(len(dlg_lines), 2)
            for ln in dlg_lines:
                self.assertIn("\\clip(m 0 0 l 200 0 200 100 0 100)", ln)

            # Wrapped \iclip(...) preserved without double-wrapping
            out_iclip = td_p / "layered_iclip.ass"
            subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "svg-to-ass", str(svg_p),
                    "--mode", "layered", "--clip-drawing", "\\iclip(m 5 5 l 40 5 40 40 5 40)",
                    "--out", str(out_iclip), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("\\iclip(m 5 5 l 40 5 40 40 5 40)", out_iclip.read_text(encoding="utf-8"))
            self.assertNotIn("\\clip(\\iclip", out_iclip.read_text(encoding="utf-8"))

            # --clip-mask from binary PNG mask
            mask_p = td_p / "mask.png"
            mask_img = Image.new("L", (200, 100), 0)
            ImageDraw.Draw(mask_img).rectangle([10, 10, 190, 90], fill=255)
            mask_img.save(mask_p)
            out_mask_ass = td_p / "mask_clip.ass"
            subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "svg-to-ass", str(svg_p),
                    "--mode", "layered", "--clip-mask", str(mask_p),
                    "--out", str(out_mask_ass), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("\\clip(m ", out_mask_ass.read_text(encoding="utf-8"))

            # Mutual exclusivity error
            bad = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "craft_bridge.py"), "svg-to-ass", str(svg_p),
                    "--clip-drawing", "m 0 0 l 10 0 10 10", "--clip-mask", str(mask_p),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad.returncode, 0)

    def test_motion_track_emit_ass_native_and_fbf(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ref = _make_textured_frame()
            roi = (60, 40, 100, 70)
            # Linear translation sequence -> auto selects native \move
            lin_dir = td_p / "lin"
            lin_dir.mkdir()
            for i in range(5):
                m = np.array([[1.0, 0.0, 3.0 * i], [0.0, 1.0, -1.5 * i]], dtype=np.float32)
                warped = cv2.warpAffine(ref, m, (240, 160), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
                cv2.imwrite(str(lin_dir / f"frame_{i:04d}.png"), warped)

            lin_ass = td_p / "lin.ass"
            p_lin = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "motion_track.py"),
                    "--frames-dir", str(lin_dir), "--roi", "60,40,100,70", "--ref-frame", "0",
                    "--mode", "hybrid", "--model", "translation",
                    "--emit-ass", str(lin_ass), "--text", "BIỂN", "--style", "Sign",
                    "--ass-mode", "auto", "--play-res", "480x320",
                    "--start-offset-ms", "1000", "--layer", "2", "--extra-tags", "\\blur1",
                    "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            res_lin = json.loads(p_lin.stdout)
            self.assertEqual(res_lin["emit_ass"]["mode_used"], "native")
            self.assertEqual(res_lin["emit_ass"]["event_count"], 1)
            lin_txt = lin_ass.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 480", lin_txt)
            self.assertIn("Dialogue: 2,0:00:01.00,", lin_txt)
            self.assertIn("\\move(", lin_txt)
            self.assertIn("\\blur1}BIỂN", lin_txt)

            # Force FBF -> emits CFR midpoint lines
            fbf_ass = td_p / "fbf.ass"
            p_fbf = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "motion_track.py"),
                    "--frames-dir", str(lin_dir), "--roi", "60,40,100,70", "--ref-frame", "0",
                    "--emit-ass", str(fbf_ass), "--text", "SIGN", "--ass-mode", "fbf", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            res_fbf = json.loads(p_fbf.stdout)
            self.assertEqual(res_fbf["emit_ass"]["mode_used"], "fbf")
            self.assertEqual(res_fbf["emit_ass"]["event_count"], 5)
            fbf_lines = [ln for ln in fbf_ass.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
            self.assertEqual(len(fbf_lines), 5)

            # Curved/rotated track in auto mode -> selects FBF
            rot_frames = []
            for i in range(5):
                ang = math.radians(i * 4.0)
                c, s = math.cos(ang), math.sin(ang)
                rot_frames.append({
                    "frame_index_0based": i,
                    "pts_ms": i * 41.7083,
                    "diverged": False,
                    "matrix_reference_to_frame": [[c, -s, float(i * 2)], [s, c, float(i * i)], [0.0, 0.0, 1.0]],
                })
            rep_rot = {"frame_size": [1920, 1080], "roi": [100, 100, 200, 100], "frames": rot_frames}
            out_rot = motion_track.emit_ass_from_track(rep_rot, text="ROT", ass_mode="auto")
            self.assertEqual(out_rot["mode_used"], "fbf")
            self.assertEqual(out_rot["event_count"], 5)

            # Homography Jacobian: projective denominator shifts local scale & rotation away from raw m[:2,:2]
            rep_persp = {
                "frame_size": [1000, 1000],
                "roi": [400, 400, 200, 200],  # anchor center = (500, 500)
                "frames": [
                    {
                        "frame_index_0based": 0,
                        "pts_ms": 0.0,
                        "diverged": False,
                        "matrix_reference_to_frame": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.001, 0.0, 1.0]],
                    }
                ],
            }
            # At (500,500): u=500, v=500, w=1.5 -> j00=(1*1.5-500*0.001)/2.25=1/2.25=0.44444
            # j10=(0*1.5-500*0.001)/2.25=-0.5/2.25=-0.22222 -> fscx=49.69, rot_ccw=-atan2(-0.22222, 0.44444)=+26.57
            persp_out = motion_track.emit_ass_from_track(rep_persp, text="PERSP", ass_mode="fbf")
            self.assertTrue(persp_out["has_perspective"])
            self.assertIn("\\fscx49.69", persp_out["ass_text"])  # hypot(1/2.25, -0.5/2.25)*100
            self.assertIn("\\frz26.57", persp_out["ass_text"])

            # Existing behavior unchanged when --emit-ass omitted
            p_plain = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "motion_track.py"),
                    "--frames-dir", str(lin_dir), "--roi", "60,40,100,70", "--ref-frame", "0", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            plain = json.loads(p_plain.stdout)
            self.assertEqual(plain["schema"], "ass-studio.motion.v1")
            self.assertNotIn("emit_ass", plain)

    def test_ass_studio_mcp_six_tools_and_new_actions(self):
        # Strictly 6 mega-tools
        self.assertEqual(
            set(ass_studio_mcp.TOOL_CATALOG.keys()),
            {"ass_qc", "ass_edit", "ass_visual", "ass_motion", "ass_font", "ass_colab"},
        )
        for act in ("sign_prepare", "cover_probe", "cover_reconstruct", "snap_mask", "fit_box"):
            self.assertIn(act, ass_studio_mcp.TOOL_CATALOG["ass_visual"]["actions"])
        self.assertIn("span_detect", ass_studio_mcp.TOOL_CATALOG["ass_qc"]["actions"])

        calls = []

        def fake_run(script, argv, **_kw):
            calls.append((script, list(argv)))
            return json.dumps({"ok": True, "script": script, "argv": argv})

        with mock.patch.object(ass_studio_mcp, "_run_cli", side_effect=fake_run):
            ass_studio_mcp.dispatch_ass_visual(
                "sign_prepare", video_path="v.mkv", out_dir="prep/",
                start_s=1.0, end_s=4.0, roi="10,20,100,50", text="VIỆT", font_name="Arial", force=True,
            )
            ass_studio_mcp.dispatch_ass_visual(
                "cover_probe", image_path="f.png", roi="10,20,100,50",
                play_res="1920x1080", pad_px=4, out_mask="m.png", force=True,
            )
            ass_studio_mcp.dispatch_ass_visual(
                "cover_reconstruct", image_path="f.png", roi="10,20,100,50",
                mode="vector-patch", cleanplate_path="cp.png", colors=8, seam_bord=0.35,
                export_cleanplate_crop="crop.png", output_path="out.ass", force=True,
            )
            ass_studio_mcp.dispatch_ass_visual(
                "snap_mask", image_path="f.png", roi="10,20,100,50",
                side="left", mode="iclip", recess_px=0.8, max_vertices=12, play_res="1920x1080",
            )
            ass_studio_mcp.dispatch_ass_visual(
                "fit_box", fit_box="100,100,300,80", fit_text="Tiếng Việt",
                fit_font="Arial", fit_an=5, fit_fsp="auto", play_res="1920x1080", font_dirs=["fonts/"],
            )
            ass_studio_mcp.dispatch_ass_visual(
                "preview_burn", ass_path="a.ass", video_path="v.mkv", out_video="o.mp4",
                roi="10,20,100,50", target_box="12,22,96,46", diagnose=True,
            )
            ass_studio_mcp.dispatch_ass_qc(
                "span_detect", video_path="v.mkv", start_s=1.0, end_s=5.0,
                roi="10,20,100,50", diff_thresh=2.5, flash_luma_jump=45.0, fps=23.976,
            )

        self.assertEqual(calls[0][0], "studio_pipeline.py")
        self.assertEqual(calls[0][1], ["sign-prepare", "--video", "v.mkv", "--out-dir", "prep/", "--tonemap", "auto", "--start-s", "1.0", "--end-s", "4.0", "--roi", "10,20,100,50", "--text", "VIỆT", "--font", "Arial", "--force"])

        self.assertEqual(calls[1][0], "sign_cover.py")
        self.assertEqual(calls[1][1], ["probe", "f.png", "--roi", "10,20,100,50", "--play-res", "1920x1080", "--pad-px", "4", "--out-mask", "m.png", "--force"])

        self.assertEqual(calls[2][0], "sign_cover.py")
        self.assertIn("reconstruct", calls[2][1])
        self.assertIn("--cleanplate", calls[2][1])
        self.assertIn("--export-cleanplate-crop", calls[2][1])

        self.assertEqual(calls[3][0], "sign_cover.py")
        self.assertIn("snap-mask", calls[3][1])
        self.assertIn("--side", calls[3][1])
        self.assertIn("--recess-px", calls[3][1])

        self.assertEqual(calls[4][0], "libass_render.py")
        self.assertEqual(calls[4][1], ["--fit-box", "100,100,300,80", "--fit-text", "Tiếng Việt", "--fit-font", "Arial", "--fit-an", "5", "--fit-fsp", "auto", "--play-res", "1920x1080", "--font-dir", "fonts/"])

        self.assertEqual(calls[5][0], "visual_evidence.py")
        self.assertIn("--target-box", calls[5][1])
        self.assertIn("--diagnose", calls[5][1])

        self.assertEqual(calls[6][0], "studio_pipeline.py")
        self.assertEqual(calls[6][1], ["span-detect", "--video", "v.mkv", "--start-s", "1.0", "--end-s", "5.0", "--roi", "10,20,100,50", "--diff-thresh", "2.5", "--flash-luma-jump", "45.0", "--fps", "23.976"])

        # Missing required args return structured error
        self.assertFalse(json.loads(ass_studio_mcp.dispatch_ass_visual("cover_probe"))["ok"])
        self.assertFalse(json.loads(ass_studio_mcp.dispatch_ass_visual("fit_box"))["ok"])
        self.assertFalse(json.loads(ass_studio_mcp.dispatch_ass_qc("span_detect"))["ok"])

        # --schema includes actions_by_tool
        p_sch = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_studio_mcp.py"), "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        sch = json.loads(p_sch.stdout)
        self.assertIn("cover_probe", sch["actions_by_tool"]["ass_visual"])
        self.assertIn("span_detect", sch["actions_by_tool"]["ass_qc"])


if __name__ == "__main__":
    unittest.main()
