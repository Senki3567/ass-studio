#!/usr/bin/env python3
"""Cross-track end-to-end integration test:
Track 1 (surface_warp.py) -> Track 2 (object_clip.py) -> Track 3 (ass_organize.py)
plus studio_pipeline.py organize wrapper and MCP dispatcher smoke checks.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ass_organize  # noqa: E402
import ass_studio_mcp  # noqa: E402
import ass_tools  # noqa: E402

MASTER_ASS = """[Script Info]
Title: Cross-Track Integration Master
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
LayoutResX: 1920
LayoutResY: 1080
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1
Style: Sign_Surface,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Default,Minh,0,0,0,,Xin chào mọi người.
"""


def _write_synthetic_frames_and_masks(frames_dir: Path, masks_dir: Path, count: int = 12) -> Path:
    """Create minimal PNG frames, matching frames.json, and rectangular moving mask PNGs."""
    import numpy as np
    from PIL import Image

    frames_dir.mkdir(parents=True, exist_ok=True)
    masks_dir.mkdir(parents=True, exist_ok=True)
    w, h = 320, 180
    fps = 24.0
    records = []
    for i in range(count):
        f_path = frames_dir / f"frame_{i:04d}.png"
        m_path = masks_dir / f"mask_{i:04d}.png"
        rgb = np.full((h, w, 3), 24, dtype=np.uint8)
        Image.fromarray(rgb, mode="RGB").save(f_path)

        mask = np.zeros((h, w), dtype=np.uint8)
        x0 = 110 + i * 4
        mask[55:125, x0:x0 + 50] = 255
        Image.fromarray(mask, mode="L").save(m_path)

        pts_ms = int(round(i * 1000.0 / fps))
        records.append({
            "frame_index_0based": i,
            "file": str(f_path.resolve()),
            "pts_ms_rounded": pts_ms,
            "pts_s": pts_ms / 1000.0,
        })

    manifest_path = frames_dir / "frames.json"
    manifest_path.write_text(
        json.dumps({
            "source": "synthetic",
            "fps": fps,
            "width": w,
            "height": h,
            "frames": records,
        }, indent=2),
        encoding="utf-8",
    )
    return manifest_path


def _assert_preserved_headers(tc: unittest.TestCase, doc: ass_tools.Document) -> None:
    info_lower = {str(k).casefold(): str(v).strip() for k, v in doc.info.items()}
    tc.assertEqual(info_lower.get("layoutresx"), "1920")
    tc.assertEqual(info_lower.get("layoutresy"), "1080")
    tc.assertEqual(info_lower.get("scaledborderandshadow"), "yes")


def _assert_extradata_ids_clean(tc: unittest.TestCase, text: str) -> None:
    ids: list[int] = []
    for line in text.splitlines():
        m = re.match(r"^Data:\s*(\d+),", line)
        if m:
            ids.append(int(m.group(1)))
    tc.assertTrue(ids, "Expected at least one [Aegisub Extradata] Data: entry")
    tc.assertEqual(len(ids), len(set(ids)), f"Duplicate extradata IDs found: {ids}")

    referenced: set[int] = set()
    for line in text.splitlines():
        if line.startswith(("Dialogue:", "Comment:")):
            parts = line.split(",", 9)
            if len(parts) == 10:
                m = re.match(r"^(\{=\d+(?:=\d+)*\})", parts[9])
                if m:
                    referenced.update(int(x) for x in re.findall(r"=\s*(\d+)", m.group(1)))
    orphans = set(ids) - referenced
    dangling = referenced - set(ids)
    tc.assertEqual(orphans, set(), f"Orphan extradata IDs: {orphans}")
    tc.assertEqual(dangling, set(), f"Dangling extradata refs: {dangling}")


class TestCrossTrackIntegration(unittest.TestCase):
    def test_studio_pipeline_organize_schema_compact(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "organize", "--schema", "--compact"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema"], "ass-studio.cli-schema.v1")
        self.assertEqual(data["command"], "studio_pipeline.py organize")

    def test_mcp_exposes_new_track_actions(self):
        p_list = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_studio_mcp.py"), "--list-tools", "--compact"],
            capture_output=True, text=True, check=True,
        )
        catalog = json.loads(p_list.stdout)["tools"]
        self.assertEqual(
            set(catalog.keys()),
            {"ass_qc", "ass_edit", "ass_visual", "ass_motion", "ass_font", "ass_colab"},
        )
        self.assertIn("organize", catalog["ass_edit"]["actions"])
        self.assertIn("organize_lint", catalog["ass_edit"]["actions"])
        self.assertIn("inspect_folds", catalog["ass_edit"]["actions"])
        self.assertIn("strip_folds", catalog["ass_edit"]["actions"])
        self.assertIn("surface_warp", catalog["ass_motion"]["actions"])
        self.assertIn("object_clip", catalog["ass_motion"]["actions"])

        bad_sw = json.loads(ass_studio_mcp.dispatch_ass_motion("surface_warp", subcmd="invalid"))
        self.assertFalse(bad_sw["ok"])
        bad_oc = json.loads(ass_studio_mcp.dispatch_ass_motion("object_clip", subcmd="invalid"))
        self.assertFalse(bad_oc["ok"])

    def test_end_to_end_surface_clip_organize_lint(self):
        if importlib.util.find_spec("numpy") is None or importlib.util.find_spec("PIL") is None:
            self.skipTest("numpy/PIL required for synthetic frame/mask PNG generation")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            master_ass = td_p / "master.ass"
            master_ass.write_text(MASTER_ASS, encoding="utf-8")

            # 1. Track 1: surface_warp.py project (cylinder) with --fold-title onto master template
            proj_spec = {
                "surface": "cylinder",
                "render_mode": "vector",
                "style": "Sign_Surface",
                "drawing": "m 0 0 l 180 0 180 48 0 48 c",
                "center": [960, 540],
                "radius": 220,
                "yaw_deg": [
                    {"time_ms": 0, "value": -20},
                    {"time_ms": 500, "value": 20},
                ],
                "start_ms": 0,
                "end_ms": 500,
                "fps": 24.0,
                "cadence": 1,
                "slug": "bottle",
            }
            spec_path = td_p / "surface_spec.json"
            spec_path.write_text(json.dumps(proj_spec), encoding="utf-8")
            surface_ass = td_p / "01_surface.ass"
            surface_rep = td_p / "01_surface.json"

            p_surf = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "surface_warp.py"),
                    "project", str(spec_path),
                    "--template-ass", str(master_ass),
                    "--fold-title", "Bottle Label",
                    "--output-ass", str(surface_ass),
                    "--output", str(surface_rep),
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_surf.stdout.strip().splitlines()), 1)
            surf_text = surface_ass.read_text(encoding="utf-8")
            self.assertIn("_aegi_folddata", surf_text)
            self.assertIn("SURF:bottle.fill", surf_text)
            self.assertIn("FOLD:03_SURFACE", surf_text)
            _assert_preserved_headers(self, ass_tools.Document.read(surface_ass))

            # 2. Track 2: object_clip.py segment (synthetic masks) + apply FBF \iclip onto SURF:bottle.fill
            frames_dir = td_p / "frames"
            masks_dir = td_p / "masks"
            _write_synthetic_frames_and_masks(frames_dir, masks_dir, count=12)
            masks_json = td_p / "clip_masks.json"

            p_seg = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "object_clip.py"),
                    "segment",
                    "--frames-dir", str(frames_dir),
                    "--backend", "masks",
                    "--masks-dir", str(masks_dir),
                    "--ass", str(surface_ass),
                    "--fps", "24",
                    "--output", str(masks_json),
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_seg.stdout.strip().splitlines()), 1)
            seg_data = json.loads(p_seg.stdout)
            self.assertEqual(seg_data["schema"], "ass-studio.object-clip-masks.v1")

            clipped_ass = td_p / "02_clipped.ass"
            p_apply = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "object_clip.py"),
                    "apply",
                    "--ass", str(surface_ass),
                    "--masks", str(masks_json),
                    "--output", str(clipped_ass),
                    "--mode", "iclip",
                    "--apply-mode", "existing-fbf",
                    "--actor-filter", "SURF:bottle.fill",
                    "--slug", "bottle_occ",
                    "--fold",
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_apply.stdout.strip().splitlines()), 1)
            clipped_text = clipped_ass.read_text(encoding="utf-8")
            self.assertIn("\\iclip(", clipped_text)
            _assert_preserved_headers(self, ass_tools.Document.read(clipped_ass))

            # 3. Track 3: ass_organize.py organize --nest-subgroups + lint --strict
            organized_ass = td_p / "03_organized.ass"
            p_org = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "ass_organize.py"),
                    "organize", str(clipped_ass),
                    "--output", str(organized_ass),
                    "--nest-subgroups",
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_org.stdout.strip().splitlines()), 1)
            org_res = json.loads(p_org.stdout)
            self.assertTrue(org_res["payload_multiset_match"])

            p_lint = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "ass_organize.py"),
                    "lint", str(organized_ass),
                    "--strict", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_lint.stdout.strip().splitlines()), 1)
            lint_res = json.loads(p_lint.stdout)
            self.assertEqual(lint_res["status"], "PASS")
            self.assertEqual(lint_res["error_count"], 0)
            self.assertEqual(lint_res["warning_count"], 0)
            self.assertEqual(lint_res["issues"], [])

            org_text = organized_ass.read_text(encoding="utf-8")
            _assert_preserved_headers(self, ass_tools.Document.read(organized_ass))
            _assert_extradata_ids_clean(self, org_text)

            # 4. Also verify studio_pipeline.py organize wrapper produces identical PASS lint
            piped_ass = td_p / "04_pipeline_organized.ass"
            p_pipe = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"),
                    "organize", str(clipped_ass),
                    "--output", str(piped_ass),
                    "--nest-subgroups", "--lint",
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_pipe.stdout.strip().splitlines()), 1)
            pipe_res = json.loads(p_pipe.stdout)
            self.assertTrue(pipe_res["payload_multiset_match"])
            self.assertEqual(pipe_res["lint"]["status"], "PASS")

            # Direct Python sanity check via ass_organize.inspect_folds
            insp = ass_organize.inspect_folds(ass_tools.Document.read(organized_ass))
            self.assertGreaterEqual(insp["fold_count"], 1)
            self.assertEqual(insp["dialogue_with_fold_extradata_count"], 0)
            self.assertEqual(insp["status"], "PASS")

            # MCP dispatcher smoke check on organized output
            mcp_lint = json.loads(ass_studio_mcp.dispatch_ass_edit("organize_lint", ass_path=str(organized_ass), strict=True))
            self.assertEqual(mcp_lint["status"], "PASS")

    def test_end_to_end_depth_worker_to_depth_mesh_organize_lint(self):
        if importlib.util.find_spec("numpy") is None or importlib.util.find_spec("PIL") is None:
            self.skipTest("numpy/PIL required for synthetic 16-bit hemisphere depth PNG")

        import numpy as np
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            master_ass = td_p / "master.ass"
            master_ass.write_text(MASTER_ASS, encoding="utf-8")

            # 1. Synthetic 16-bit hemisphere depth PNG sequence (raw encodes Z = raw*1e-4 + 1.0)
            depth_dir = td_p / "depth_pngs"
            depth_dir.mkdir(parents=True, exist_ok=True)
            w, h = 200, 200
            cx, cy, radius = w / 2.0, h / 2.0, 60.0
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
            r2 = (xx - cx) ** 2 + (yy - cy) ** 2
            inside = r2 < radius ** 2
            z_base = np.full((h, w), 1.8, dtype=np.float64)
            z_base[inside] = 1.8 - 0.5 * np.sqrt(radius ** 2 - r2[inside]) / radius
            raw16 = np.clip(np.round((z_base - 1.0) / 1e-4), 0, 65535).astype(np.uint16)
            for i in range(2):
                Image.fromarray(raw16, mode="I;16").save(depth_dir / f"depth_{i:04d}.png")

            # 2. surface_depth_worker.py -> ass-studio.surface-depth.v1 JSON
            depth_json = td_p / "surface_depth.json"
            p_depth = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "colab_workers" / "surface_depth_worker.py"),
                    "--backend", "external_depth_png",
                    "--depth-dir", str(depth_dir),
                    "--roi", "45,45,110,110",
                    "--grid", "12x12",
                    "--play-res", "1920x1080",
                    "--fx", "300", "--fy", "300",
                    "--depth-convention", "depth",
                    "--depth-scale", "0.0001",
                    "--depth-offset", "1.0",
                    "--fps", "24",
                    "--out-json", str(depth_json),
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_depth.stdout.strip().splitlines()), 1)
            depth_summary = json.loads(p_depth.stdout)
            self.assertEqual(depth_summary["schema"], "ass-studio.surface-depth.v1")
            self.assertEqual(depth_summary["normal_convention"], "toward_camera_pos_z")

            depth_doc = json.loads(depth_json.read_text(encoding="utf-8"))
            self.assertEqual(depth_doc["schema"], "ass-studio.surface-depth.v1")
            self.assertEqual(depth_doc["normal_convention"], "toward_camera_pos_z")
            self.assertEqual(len(depth_doc["frames"]), 2)
            center_n = depth_doc["frames"][0]["normals"][6][6]
            self.assertGreater(center_n[2], 0.8)

            # 3. Feed directly into surface_warp.py project (depth_mesh + shading + --fold-title)
            proj_spec = {
                "surface": "depth_mesh",
                "render_mode": "vector",
                "style": "Sign_Surface",
                "drawing": "m 0 0 l 120 0 120 40 0 40 c",
                "depth_json": str(depth_json),
                "shading": True,
                "light_dir": [0.5, -0.2, 0.84],
                "ambient": 0.25,
                "base_color_rgb": [220, 230, 240],
                "normal_cull_cos": 0.10,
                "slug": "dome",
            }
            spec_path = td_p / "depth_mesh_spec.json"
            spec_path.write_text(json.dumps(proj_spec), encoding="utf-8")
            surface_ass = td_p / "depth_surface.ass"
            surface_rep = td_p / "depth_surface.json"

            p_surf = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "surface_warp.py"),
                    "project", str(spec_path),
                    "--template-ass", str(master_ass),
                    "--fold-title", "Depth Dome",
                    "--output-ass", str(surface_ass),
                    "--output", str(surface_rep),
                    "--force", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_surf.stdout.strip().splitlines()), 1)
            surf_text = surface_ass.read_text(encoding="utf-8")
            self.assertIn("_aegi_folddata", surf_text)
            self.assertIn("SURF:dome", surf_text)
            self.assertIn("FOLD:03_SURFACE", surf_text)
            self.assertIn("\\1c&H", surf_text)
            _assert_preserved_headers(self, ass_tools.Document.read(surface_ass))
            _assert_extradata_ids_clean(self, surf_text)

            # 4. Passes ass_organize.py lint --strict
            p_lint = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "ass_organize.py"),
                    "lint", str(surface_ass),
                    "--strict", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_lint.stdout.strip().splitlines()), 1)
            lint_res = json.loads(p_lint.stdout)
            self.assertEqual(lint_res["status"], "PASS")
            self.assertEqual(lint_res["error_count"], 0)
            self.assertEqual(lint_res["warning_count"], 0)
            self.assertEqual(lint_res["issues"], [])


if __name__ == "__main__":
    unittest.main()
