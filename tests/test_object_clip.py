#!/usr/bin/env python3
"""Unit tests for Track 2 object-aware FBF \\clip / \\iclip pipeline (`object_clip.py` & `occlusion_clip.py`)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ass_tools  # noqa: E402
import object_clip  # noqa: E402
import occlusion_clip  # noqa: E402

SAMPLE_STATIC_ASS = """\ufeff[Script Info]
Title: Object Clip Test
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
LayoutResX: 1920
LayoutResY: 1080
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sign,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board,0,0,0,,{\\pos(960,540)}HELLO WORLD
"""


def _make_synthetic_frames(folder: Path, count: int = 5, size: tuple[int, int] = (160, 90), fps: float = 25.0):
    import cv2
    import numpy as np

    folder.mkdir(parents=True, exist_ok=True)
    frame_records = []
    w, h = size
    for i in range(count):
        img = np.full((h, w, 3), (40, 40, 40), dtype=np.uint8)
        x0 = 20 + i * 16
        cv2.rectangle(img, (x0, 20), (x0 + 36, 70), (30, 30, 220), -1)  # Bright red moving box (BGR)
        # Small speckle noise far away to verify CC / min_area filtering.
        cv2.rectangle(img, (5, 5), (7, 7), (30, 30, 220), -1)
        fp = folder / f"frame_{i:04d}.png"
        cv2.imwrite(str(fp), img)
        frame_records.append({
            "frame_index_0based": i,
            "pts_ms_rounded": int(round(i * 1000.0 / fps)),
            "file": fp.name,
        })
    (folder / "frames.json").write_text(json.dumps({"frames": frame_records}, indent=2), encoding="utf-8")
    return folder


def _make_clean_plate(path: Path, size: tuple[int, int] = (160, 90)):
    import cv2
    import numpy as np

    w, h = size
    img = np.full((h, w, 3), (40, 40, 40), dtype=np.uint8)
    cv2.imwrite(str(path), img)
    return path


class TestObjectClipPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ass_objclip_")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_schema_and_compact_cli_both_scripts(self):
        for cmd in (
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "segment", "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "apply", "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "qa", "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "occlusion_clip.py"), "--schema", "--compact"],
            [sys.executable, str(SCRIPTS_DIR / "occlusion_clip.py"), "clip", "--schema", "--compact"],
        ):
            with self.subTest(cmd=" ".join(cmd[2:])):
                proc = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                parsed = json.loads(proc.stdout)
                self.assertEqual(parsed["schema"], "ass-studio.cli-schema.v1")
                self.assertEqual(len(proc.stdout.strip().splitlines()), 1)

        # Missing required args emit structured 1-line stderr JSON exit 2
        proc_miss = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "segment"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_miss.returncode, 2)
        self.assertEqual(json.loads(proc_miss.stderr)["error"]["code"], "missing_required_arguments")

        # Missing subcommand emits structured 1-line stderr JSON exit 2
        proc_err = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_err.returncode, 2)
        err = json.loads(proc_err.stderr)
        self.assertFalse(err["ok"])
        self.assertEqual(err["error"]["code"], "missing_command")

    def test_probe_backend_and_ass(self):
        ass_p = self.root / "src.ass"
        ass_p.write_text(SAMPLE_STATIC_ASS, encoding="utf-8")
        frames_dir = _make_synthetic_frames(self.root / "frames", count=4)
        proc = subprocess.run(
            [
                sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "probe",
                "--ass", str(ass_p), "--frames-dir", str(frames_dir), "--compact",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema"], "ass-studio.object-clip-probe.v1")
        self.assertEqual(data["ass"]["play_res"], [1920, 1080])
        self.assertEqual(data["frames"]["video_size"], [160, 90])

    def test_segment_color_diff_grabcut_and_playres_scaling(self):
        frames_dir = _make_synthetic_frames(self.root / "frames", count=5, size=(160, 90), fps=25.0)
        bg = _make_clean_plate(self.root / "bg.png", size=(160, 90))

        # Color backend with PlayRes 320x180 (2x scale) + CC tracking removes tiny corner speckle
        res_color = object_clip.run_segment(
            frames_dir=frames_dir,
            backend="color",
            target_rgb=(220, 30, 30),
            color_space="lab",
            color_tol=25.0,
            track_cc=True,
            min_area=20.0,
            temporal_window=3,
            max_vertices=64,
            play_res=(320, 180),
            fps=25.0,
        )
        self.assertEqual(res_color["video_size"], [160, 90])
        self.assertEqual(res_color["play_res"], [320, 180])
        self.assertEqual(res_color["active_frame_count"], 5)
        self.assertLessEqual(res_color["max_vertex_count"], 64)
        # First frame box x=[20..56] scaled 2x -> bbox x=[40..112]
        bb0 = res_color["frames"][0]["bbox"]
        self.assertAlmostEqual(bb0[0], 40.0, delta=4.0)
        self.assertAlmostEqual(bb0[2], 112.0, delta=4.0)

        # Diff backend using clean plate
        res_diff = object_clip.run_segment(
            frames_dir=frames_dir,
            backend="diff",
            clean_plate=bg,
            diff_thresh=25.0,
            track_cc=True,
            min_area=20.0,
            play_res=(160, 90),
            fps=25.0,
        )
        self.assertEqual(res_diff["active_frame_count"], 5)
        self.assertEqual(res_diff["frames"][0]["contour_count"], 1)

        # GrabCut backend from bbox ROI
        res_gc = object_clip.run_segment(
            frames_dir=frames_dir,
            backend="grabcut",
            roi=(14, 14, 48, 62),
            track_cc=True,
            min_area=20.0,
            play_res=(160, 90),
            fps=25.0,
        )
        self.assertGreaterEqual(res_gc["active_frame_count"], 4)

    def test_segment_masks_manifest_and_invert_and_spike_smoothing(self):
        import cv2
        import numpy as np

        frames_dir = _make_synthetic_frames(self.root / "frames", count=3, size=(160, 90), fps=25.0)
        masks_dir = self.root / "roto_masks"
        masks_dir.mkdir()
        entries = []
        for i in range(3):
            m = np.zeros((90, 160), dtype=np.uint8)
            if i != 1:  # Middle frame empty spike -> temporal_window=3 should heal it
                cv2.rectangle(m, (40, 20), (80, 60), 255, -1)
            mp = masks_dir / f"mask_{i:06d}.png"
            cv2.imwrite(str(mp), m)
            entries.append({"frame_index": i, "mask_png": str(mp)})
        manifest_p = self.root / "roto_manifest.json"
        manifest_p.write_text(json.dumps({"schema": "ass-studio.roto-masks.v1", "masks": entries}), encoding="utf-8")

        res = object_clip.run_segment(
            frames_dir=frames_dir,
            backend="masks",
            masks_manifest=manifest_p,
            temporal_window=3,
            min_area=20.0,
            fps=25.0,
        )
        self.assertEqual(res["active_frame_count"], 3)

        # Without temporal smoothing, QA catches the 1-frame empty spike
        res_raw = object_clip.run_segment(
            frames_dir=frames_dir,
            backend="masks",
            masks_manifest=manifest_p,
            temporal_window=1,
            min_area=20.0,
            fps=25.0,
        )
        qa_rep = object_clip.run_qa(res_raw, self.root / "qa_spike", frames_dir=frames_dir, force=True)
        self.assertEqual(qa_rep["empty_spike_frames"], [1])
        self.assertEqual(qa_rep["status"], "WARN")
        self.assertTrue(any("empty_spike_frames" in w for w in qa_rep["warnings"]))
        self.assertTrue(Path(qa_rep["contact_sheet"]).is_file())

    def test_probe_is_likely_fbf_uses_duration_heuristic(self):
        # 4 multi-layer static signs (500ms each) must NOT be flagged as FBF
        multi_static = SAMPLE_STATIC_ASS + (
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board.header,0,0,0,,{\\pos(960,500)}L2\n"
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board.body,0,0,0,,{\\pos(960,540)}L3\n"
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board.shadow,0,0,0,,{\\pos(960,542)}L4\n"
        )
        static_p = self.root / "multi_static.ass"
        static_p.write_text(multi_static, encoding="utf-8")
        proc_s = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "probe", "--ass", str(static_p), "--compact"],
            capture_output=True, text=True, check=True,
        )
        ds = json.loads(proc_s.stdout)
        self.assertEqual(ds["ass"]["matched_dialogue_count"], 4)
        self.assertFalse(ds["ass"]["is_likely_fbf"])

        # 3 short FBF cues (40ms each at 24fps) SHOULD be flagged as FBF
        fbf_ass = SAMPLE_STATIC_ASS.replace(
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board,0,0,0,,{\\pos(960,540)}HELLO WORLD\n",
            "Dialogue: 0,0:00:00.00,0:00:00.04,Sign,SIGN:board,0,0,0,,A\n"
            "Dialogue: 0,0:00:00.04,0:00:00.08,Sign,SIGN:board,0,0,0,,B\n"
            "Dialogue: 0,0:00:00.08,0:00:00.12,Sign,SIGN:board,0,0,0,,C\n",
        )
        fbf_p = self.root / "true_fbf.ass"
        fbf_p.write_text(fbf_ass, encoding="utf-8")
        proc_f = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "object_clip.py"), "probe", "--ass", str(fbf_p), "--compact"],
            capture_output=True, text=True, check=True,
        )
        df = json.loads(proc_f.stdout)
        self.assertEqual(df["ass"]["matched_dialogue_count"], 3)
        self.assertTrue(df["ass"]["is_likely_fbf"])

    def test_qa_entry_exit_pass_and_mid_span_jump_warnings(self):
        # Clean entry at f2 and clean exit at f5 -> status PASS, empty warnings
        rect = "m 20 20 l 60 20 60 60 20 60"
        entry_exit_masks = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [160, 90],
            "p_scale": 1,
            "fps": 25.0,
            "frames": [
                {"frame_index_0based": 0, "pts_ms": 0.0, "active": False, "area_px": 0, "iou_prev": None, "vertex_count": 0, "drawing": ""},
                {"frame_index_0based": 1, "pts_ms": 40.0, "active": False, "area_px": 0, "iou_prev": 1.0, "vertex_count": 0, "drawing": ""},
                {"frame_index_0based": 2, "pts_ms": 80.0, "active": True, "area_px": 1600, "iou_prev": 0.0, "vertex_count": 4, "bbox": [20, 20, 60, 60], "drawing": rect},
                {"frame_index_0based": 3, "pts_ms": 120.0, "active": True, "area_px": 1600, "iou_prev": 1.0, "vertex_count": 4, "bbox": [20, 20, 60, 60], "drawing": rect},
                {"frame_index_0based": 4, "pts_ms": 160.0, "active": True, "area_px": 1600, "iou_prev": 0.95, "vertex_count": 4, "bbox": [20, 20, 60, 60], "drawing": rect},
                {"frame_index_0based": 5, "pts_ms": 200.0, "active": False, "area_px": 0, "iou_prev": 0.0, "vertex_count": 0, "drawing": ""},
            ],
        }
        qa_clean = object_clip.run_qa(entry_exit_masks, self.root / "qa_entry_exit", force=True)
        self.assertEqual(qa_clean["status"], "PASS")
        self.assertEqual(qa_clean["warnings"], [])
        self.assertEqual(qa_clean["entry_frames"], [2])
        self.assertEqual(qa_clean["exit_frames"], [5])
        self.assertEqual(qa_clean["low_iou_frames"], [])
        self.assertEqual(qa_clean["iou_prev_min"], 0.95)

        # Mid-span jump (active->active with iou=0.05) -> status WARN with explicit warning string
        jump_masks = {
            **entry_exit_masks,
            "frames": [
                entry_exit_masks["frames"][0],
                entry_exit_masks["frames"][1],
                entry_exit_masks["frames"][2],
                {"frame_index_0based": 3, "pts_ms": 120.0, "active": True, "area_px": 1600, "iou_prev": 0.05, "vertex_count": 4, "bbox": [90, 20, 130, 60], "drawing": "m 90 20 l 130 20 130 60 90 60"},
                {"frame_index_0based": 4, "pts_ms": 160.0, "active": True, "area_px": 1600, "iou_prev": 0.98, "vertex_count": 4, "bbox": [90, 20, 130, 60], "drawing": "m 90 20 l 130 20 130 60 90 60"},
            ],
        }
        qa_jump = object_clip.run_qa(jump_masks, self.root / "qa_jump", force=True)
        self.assertEqual(qa_jump["status"], "WARN")
        self.assertEqual(qa_jump["low_iou_frames"], [3])
        self.assertTrue(any("low_mid_span_iou" in w and "3" in w for w in qa_jump["warnings"]))

    def test_segment_fill_holes_preserves_concave_outer_corner(self):
        import cv2
        import numpy as np

        frames_dir = _make_synthetic_frames(self.root / "frames_holes", count=1, size=(120, 100), fps=25.0)
        mdir = self.root / "hole_masks"
        mdir.mkdir()
        # U-shaped mask (concave notch open at top) WITH a closed interior hole at bottom
        m = np.zeros((100, 120), dtype=np.uint8)
        m[20:80, 20:100] = 255  # outer block
        m[15:45, 48:72] = 0     # concave notch open to top border (must stay 0!)
        m[58:70, 50:70] = 0     # interior closed hole (must be filled to 255!)
        cv2.imwrite(str(mdir / "mask_000000.png"), m)

        res_raw = object_clip.run_segment(
            frames_dir=frames_dir, backend="masks", masks_dir=mdir,
            fill_holes=False, min_area=16.0, fps=25.0,
        )
        res_filled = object_clip.run_segment(
            frames_dir=frames_dir, backend="masks", masks_dir=mdir,
            fill_holes=True, min_area=16.0, fps=25.0,
        )
        self.assertEqual(res_raw["frames"][0]["hole_count"], 1)
        self.assertEqual(res_filled["frames"][0]["hole_count"], 0)
        self.assertTrue(res_filled["params"]["fill_holes"])
        # Direct pixel check: concave notch stays 0, interior hole becomes 255
        filled_arr = object_clip._fill_mask_holes(m)
        self.assertEqual(int(filled_arr[30, 60]), 0)    # concave notch preserved
        self.assertEqual(int(filled_arr[64, 60]), 255)  # interior hole filled

    def test_apply_preserve_role_keeps_source_role_suffixes(self):
        ass_roles = SAMPLE_STATIC_ASS.replace(
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board,0,0,0,,{\\pos(960,540)}HELLO WORLD\n",
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board.header,0,0,0,,{\\pos(960,480)}HEADER\n"
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board.body,0,0,0,,{\\pos(960,560)}BODY\n",
        )
        ass_p = self.root / "roles.ass"
        ass_p.write_text(ass_roles, encoding="utf-8")
        masks = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [1920, 1080],
            "p_scale": 1,
            "fps": 25.0,
            "frames": [
                {"frame_index_0based": 0, "pts_ms": 0.0, "drawing": "m 100 100 l 200 100 200 200 100 200"},
            ],
        }
        out_p = self.root / "roles_out.ass"
        rep = object_clip.apply_object_clip(
            ass_p, masks, out_p, mode="iclip", slug="hand", preserve_role=True, force=True
        )
        self.assertTrue(rep["preserve_role"])
        doc = ass_tools.Document.read(out_p)
        dlg_actors = {ev.data()["Name"] for ev in doc.events.values() if ev.kind == "Dialogue"}
        cmt_actors = {ev.data()["Name"] for ev in doc.events.values() if ev.kind == "Comment"}
        self.assertEqual(dlg_actors, {"CLIP:hand.header", "CLIP:hand.body"})
        self.assertEqual(cmt_actors, {"SRC:hand.header", "SRC:hand.body"})

    def test_apply_static_split_preserves_bom_headers_backup_and_fold(self):
        ass_p = self.root / "static.ass"
        ass_p.write_bytes(SAMPLE_STATIC_ASS.encode("utf-8"))
        before_hash = hashlib.sha256(ass_p.read_bytes()).hexdigest()

        frames_dir = _make_synthetic_frames(self.root / "frames", count=5, size=(160, 90), fps=25.0)
        masks = object_clip.run_segment(
            frames_dir=frames_dir,
            backend="color",
            target_rgb=(220, 30, 30),
            track_cc=True,
            min_area=20.0,
            play_res=(1920, 1080),
            fps=25.0,
        )
        # Refuse overwrite of source
        with self.assertRaises(ValueError):
            object_clip.apply_object_clip(ass_p, masks, ass_p, force=True)

        # PlayRes mismatch rejected
        bad_masks = dict(masks, play_res=[160, 90])
        with self.assertRaises(ValueError):
            object_clip.apply_object_clip(ass_p, bad_masks, self.root / "bad.ass")

        out_p = self.root / "static_clipped.ass"
        rep = object_clip.apply_object_clip(
            ass_p,
            masks,
            out_p,
            mode="iclip",
            slug="red_box",
            fold=True,
            force=True,
        )
        self.assertEqual(rep["actor"], "CLIP:red_box.mask")
        self.assertEqual(rep["backup_actor"], "SRC:red_box")
        self.assertEqual(rep["split_source_count"], 1)
        self.assertEqual(rep["kept_backup_count"], 1)
        self.assertIn(rep["fold_mode"], ("aegisub_extradata", "comment_only_fallback"))

        # Source file untouched byte-for-byte
        self.assertEqual(hashlib.sha256(ass_p.read_bytes()).hexdigest(), before_hash)

        out_bytes = out_p.read_bytes()
        self.assertTrue(out_bytes.startswith(b"\xef\xbb\xbf"))
        doc_out = ass_tools.Document(out_bytes)
        self.assertEqual(doc_out.info.get("LayoutResX"), "1920")
        self.assertEqual(doc_out.info.get("ScaledBorderAndShadow"), "yes")

        dlg_events = [ev for ev in doc_out.events.values() if ev.kind == "Dialogue"]
        cmt_events = [ev for ev in doc_out.events.values() if ev.kind == "Comment"]
        # 5 active clipped frames + 1 untouched tail span (0.18 -> 0.50)
        self.assertEqual(len(dlg_events), 6)
        self.assertTrue(all("\\iclip(" in ev.data()["Text"] for ev in dlg_events[:5]))
        self.assertNotIn("\\iclip(", dlg_events[5].data()["Text"])
        self.assertTrue(all(ev.data()["Name"] == "CLIP:red_box.mask" for ev in dlg_events))
        self.assertTrue(any(ev.data()["Name"] == "SRC:red_box" for ev in cmt_events))

    def test_apply_time_tag_guard_and_existing_fbf_boolean_intersect(self):
        # Time-relative tag guard
        ass_fad = SAMPLE_STATIC_ASS.replace("{\\pos(960,540)}", "{\\fad(100,100)\\pos(960,540)}")
        ass_fad_p = self.root / "fad.ass"
        ass_fad_p.write_text(ass_fad, encoding="utf-8")
        masks = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [1920, 1080],
            "p_scale": 1,
            "fps": 25.0,
            "frames": [
                {"frame_index_0based": 0, "pts_ms": 0.0, "drawing": "m 100 100 l 300 100 300 300 100 300"},
                {"frame_index_0based": 1, "pts_ms": 40.0, "drawing": "m 100 100 l 300 100 300 300 100 300"},
            ],
        }
        with self.assertRaises(ValueError):
            object_clip.apply_object_clip(ass_fad_p, masks, self.root / "fad_out.ass")

        # Existing FBF with existing rect \clip -> boolean intersect
        ass_fbf = SAMPLE_STATIC_ASS.replace(
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board,0,0,0,,{\\pos(960,540)}HELLO WORLD\n",
            "Dialogue: 0,0:00:00.00,0:00:00.04,Sign,SURF:flag.fill,0,0,0,,{\\clip(0,0,200,200)\\pos(960,540)}A\n"
            "Dialogue: 0,0:00:00.04,0:00:00.08,Sign,SURF:flag.fill,0,0,0,,{\\clip(0,0,200,200)\\pos(960,540)}B\n",
        )
        ass_fbf_p = self.root / "fbf.ass"
        ass_fbf_p.write_text(ass_fbf, encoding="utf-8")

        # Default --on-existing-clip error must refuse
        with self.assertRaises(ValueError):
            object_clip.apply_object_clip(ass_fbf_p, masks, self.root / "err.ass", mode="clip")

        out_int = self.root / "fbf_int.ass"
        rep = object_clip.apply_object_clip(
            ass_fbf_p, masks, out_int, mode="clip", on_existing_clip="intersect", force=True
        )
        self.assertTrue(rep["is_existing_fbf"])
        self.assertEqual(rep["modified_existing_count"], 2)
        doc_int = ass_tools.Document.read(out_int)
        dlgs = [ev for ev in doc_int.events.values() if ev.kind == "Dialogue"]
        self.assertEqual(len(dlgs), 2)
        self.assertTrue(all("\\clip(" in ev.data()["Text"] for ev in dlgs))

    def test_apply_coalescing_merges_identical_drawings(self):
        ass_p = self.root / "coal.ass"
        ass_p.write_text(SAMPLE_STATIC_ASS, encoding="utf-8")
        same_d = "m 100 100 l 200 100 200 200 100 200"
        masks = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [1920, 1080],
            "p_scale": 1,
            "fps": 25.0,
            "frames": [{"frame_index_0based": i, "pts_ms": i * 40.0, "drawing": same_d} for i in range(5)],
        }
        out_p = self.root / "coal_out.ass"
        rep = object_clip.apply_object_clip(ass_p, masks, out_p, mode="iclip", keep_source=False, coalesce=True, force=True)
        self.assertEqual(rep["coalesced_removed"], 4)
        self.assertEqual(rep["generated_event_count"], 2)  # 1 coalesced active span + 1 untouched tail

    def test_occlusion_clip_check_and_build_lines(self):
        chk = occlusion_clip.probe_capabilities(None)
        self.assertEqual(chk["schema"], "ass-studio.occlusion-clip-check.v1")
        self.assertFalse(chk["ready"])
        lines = occlusion_clip.build_iclip_dialogue_lines(
            [{"pts_ms": 0.0, "drawing": "m 0 0 l 10 0 10 10 0 10"}, {"pts_ms": 40.0, "drawing": ""}],
            base_text="{\\pos(10,10)}Hi",
            p_scale=2,
            actor="CLIP:char.mask",
        )
        self.assertEqual(len(lines), 2)
        self.assertIn("\\iclip(2,m 0 0 l 10 0 10 10 0 10)", lines[0])
        self.assertNotIn("\\iclip(", lines[1])

    def test_boolean_clip_truth_table_and_multi_static_split(self):
        # Square A=[0..100, 0..100], Square B=[50..150, 0..100]
        rect_a = "m 0 0 l 100 0 100 100 0 100"
        rect_b = "m 50 0 l 150 0 150 100 50 100"

        def _bbox_of(drawing: str):
            st = object_clip._drawing_stats(drawing, p_scale=1)
            return st["bbox"]

        # 1) clip(A) intersect clip(B) => clip(A ∩ B) = [50..100, 0..100]
        k, d = object_clip._combine_clip_drawing(
            {"kind": "clip", "body": rect_a}, rect_b, mode="clip", on_existing="intersect", p_scale=1
        )
        self.assertEqual(k, "clip")
        self.assertAlmostEqual(_bbox_of(d)[0], 50.0, delta=2.0)
        self.assertAlmostEqual(_bbox_of(d)[2], 100.0, delta=2.0)

        # 2) clip(A) intersect iclip(B) => clip(A - B) = [0..50, 0..100]
        k, d = object_clip._combine_clip_drawing(
            {"kind": "clip", "body": rect_a}, rect_b, mode="iclip", on_existing="intersect", p_scale=1
        )
        self.assertEqual(k, "clip")
        self.assertAlmostEqual(_bbox_of(d)[0], 0.0, delta=2.0)
        self.assertAlmostEqual(_bbox_of(d)[2], 50.0, delta=2.0)

        # 3) iclip(A) intersect clip(B) => clip(B - A) = [100..150, 0..100]
        k, d = object_clip._combine_clip_drawing(
            {"kind": "iclip", "body": rect_a}, rect_b, mode="clip", on_existing="intersect", p_scale=1
        )
        self.assertEqual(k, "clip")
        self.assertAlmostEqual(_bbox_of(d)[0], 100.0, delta=2.0)
        self.assertAlmostEqual(_bbox_of(d)[2], 150.0, delta=2.0)

        # 4) iclip(A) intersect iclip(B) => iclip(A ∪ B) = [0..150, 0..100]
        k, d = object_clip._combine_clip_drawing(
            {"kind": "iclip", "body": rect_a}, rect_b, mode="iclip", on_existing="intersect", p_scale=1
        )
        self.assertEqual(k, "iclip")
        self.assertAlmostEqual(_bbox_of(d)[0], 0.0, delta=2.0)
        self.assertAlmostEqual(_bbox_of(d)[2], 150.0, delta=2.0)

        # 5) iclip(A) difference B => (~A) - B = iclip(A ∪ B) = [0..150, 0..100]
        k, d = object_clip._combine_clip_drawing(
            {"kind": "iclip", "body": rect_a}, rect_b, mode="clip", on_existing="difference", p_scale=1
        )
        self.assertEqual(k, "iclip")
        self.assertAlmostEqual(_bbox_of(d)[0], 0.0, delta=2.0)
        self.assertAlmostEqual(_bbox_of(d)[2], 150.0, delta=2.0)

        # Two long static signs with same style -> auto classifies as split, NOT existing-fbf
        ass_two = SAMPLE_STATIC_ASS + (
            "Dialogue: 0,0:00:00.00,0:00:00.50,Sign,SIGN:board2,0,0,0,,{\\pos(500,500)}SECOND\n"
        )
        ass_two_p = self.root / "two_static.ass"
        ass_two_p.write_text(ass_two, encoding="utf-8")
        masks = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [1920, 1080],
            "p_scale": 1,
            "fps": 25.0,
            "frames": [
                {"frame_index_0based": 0, "pts_ms": 0.0, "drawing": rect_a},
                {"frame_index_0based": 1, "pts_ms": 40.0, "drawing": rect_b},
            ],
        }
        rep = object_clip.apply_object_clip(
            ass_two_p, masks, self.root / "two_out.ass", style_filter="Sign", keep_source=False, force=True
        )
        self.assertFalse(rep["is_existing_fbf"])
        self.assertEqual(rep["split_source_count"], 2)


    def test_color_multiseed_neg_points_ref_frame_and_outline(self) -> None:
        """Multi-seed color matches lit+shaded regions, rejects neg_points, honors ref_frame, and captures cel outlines."""
        import cv2
        import numpy as np
        from object_clip_temporal import _segment_color_sequence

        # Frame 0 is blank white; Frame 1 (ref_frame=1) has lit hair (70,65,75), shadowed spike (42,40,48),
        # dark cel outline (25,25,25) around hair, and a negative-seeded calligraphy stroke (30,30,30) on right.
        f0 = np.full((120, 160, 3), 230, dtype=np.uint8)
        f1 = np.full((120, 160, 3), 230, dtype=np.uint8)
        # Hair block with 2px dark outline
        f1[18:62, 18:52] = (25, 25, 25)  # outline
        f1[20:40, 20:50] = (75, 65, 70)  # lit top (BGR)
        f1[40:60, 20:50] = (48, 40, 42)  # shadowed lower spike (BGR)
        # Separate negative-seeded brown calligraphy block on right
        f1[20:60, 100:130] = (30, 50, 75)  # brown ink (BGR)

        p0, p1 = self.root / "c_f0.png", self.root / "c_f1.png"
        cv2.imwrite(str(p0), f0)
        cv2.imwrite(str(p1), f1)
        recs = [{"file": str(p0)}, {"file": str(p1)}]

        masks = _segment_color_sequence(
            recs,
            points=[(35, 30), (35, 50)],
            neg_points=[(115, 40)],
            ref_frame=1,
            color_space="lab",
            color_tol=18.0,
            include_outline=True,
            outline_px=2,
        )
        m1 = masks[1]
        self.assertGreater(int(m1[30, 35]), 127)  # lit top matched
        self.assertGreater(int(m1[50, 35]), 127)  # shadowed spike matched
        self.assertGreater(int(m1[19, 35]), 127)  # dark cel outline captured
        self.assertEqual(int(m1[40, 115]), 0)     # neg_point brown calligraphy excluded

    def test_grabcut_roi_cropped_sequence(self) -> None:
        """ROI-cropped GrabCut produces accurate mask inside ROI without leaking outside crop."""
        import cv2
        import numpy as np
        from object_clip_temporal import _segment_grabcut_sequence

        im = np.full((240, 320, 3), (220, 210, 190), dtype=np.uint8)
        cv2.rectangle(im, (120, 80), (190, 160), (40, 30, 180), -1)
        p0 = self.root / "gc_f0.png"
        cv2.imwrite(str(p0), im)
        masks = _segment_grabcut_sequence(
            [{"file": str(p0)}, {"file": str(p0)}],
            roi=(110, 70, 90, 100),
            points=[(155, 120)],
            neg_points=[(112, 72), (198, 168)],
            ref_frame=0,
        )
        self.assertEqual(len(masks), 2)
        self.assertEqual(masks[0].shape, (240, 320))
        self.assertGreater(int(masks[0][120, 155]), 127)
        self.assertEqual(int(masks[0][10, 10]), 0)

    def test_quality_gate_bezier_oob_empty_and_roi_flood(self) -> None:
        """Quality gate allows Bezier handle overshoot near edges, FAILs empty sequences, and WARNs on >90% ROI flood."""
        from object_clip_perception import evaluate_subject_quality_gate

        # 1) Empty sequence -> FAIL
        empty_frames = [{"frame_index_0based": i, "active": False, "area_px": 0, "vertex_count": 0} for i in range(5)]
        g_empty = evaluate_subject_quality_gate(empty_frames, [1920, 1080])
        self.assertEqual(g_empty["status"], "FAIL")
        self.assertTrue(any("empty_mask_sequence" in w for w in g_empty["warnings"]))

        # 2) Bezier control handle y=-48 near top border -> PASS (no false OOB FAIL)
        bez_frames = [
            {"frame_index_0based": 0, "active": True, "area_px": 5000, "vertex_count": 12, "bbox": [800, -48.5, 1050, 180]}
        ]
        g_bez = evaluate_subject_quality_gate(bez_frames, [1920, 1080], vector_backend="bezier")
        self.assertEqual(g_bez["status"], "PASS")
        self.assertEqual(g_bez["oob_frames"], [])

        # 3) >90% sign_roi flood -> WARN (roi_flood_suspected)
        flood_frames = [
            {"frame_index_0based": i, "active": True, "area_px": 9500, "vertex_count": 8, "bbox": [100, 100, 200, 200]}
            for i in range(4)
        ]
        g_flood = evaluate_subject_quality_gate(flood_frames, [1920, 1080], sign_roi=(100, 100, 100, 100))
        self.assertEqual(g_flood["status"], "WARN")
        self.assertTrue(any("roi_flood_suspected" in w for w in g_flood["warnings"]))

    def test_cadence_dedup_p99_thin_strand_guard(self) -> None:
        """p99 guard in _detect_cadence_groups detects thin moving hair tips even when mean ROI MAD < diff_thresh."""
        import numpy as np
        from object_clip_temporal import _detect_cadence_groups

        base = np.full((200, 200, 3), 200, dtype=np.uint8)
        moved = base.copy()
        # Change only 1.5% of pixels (thin hair strand tip): mean MAD ~ 1.5 < 2.5, but p99 = 100 >= 18!
        moved[10:20, 10:70] = 100
        uniq, _, info = _detect_cadence_groups([base, moved], diff_thresh=2.5)
        self.assertEqual(uniq, [0, 1])
        self.assertEqual(info["unique_count"], 2)

    def test_smooth_contour_and_bounded_bezier_handles(self) -> None:
        """smooth_contour eliminates staircase and Bezier handles never explode out of PlayRes."""
        import cv2
        import numpy as np
        from object_clip_temporal import _vectorize_mask_adaptive

        mask = np.zeros((240, 320), dtype=np.uint8)
        cv2.ellipse(mask, (160, 120), (65, 45), 18.0, 0, 360, 255, -1)
        vec = _vectorize_mask_adaptive(
            mask, epsilon=1.5, p_scale=4, vector_backend="bezier", smooth_contour=2.0
        )
        self.assertTrue(vec.get("drawing"))
        bb = vec["bbox"]
        self.assertGreaterEqual(bb[0], 0.0)
        self.assertGreaterEqual(bb[1], 0.0)
        self.assertLessEqual(bb[2], 320.0)
        self.assertLessEqual(bb[3], 240.0)

    def test_visual_evidence_ruler_crop_primitive(self) -> None:
        """visual_evidence.py ruler-crop emits zoomed ruler PNG and exact ASS &HBBGGRR& color samples."""
        import cv2
        import numpy as np
        import visual_evidence

        im = np.full((120, 160, 3), (180, 140, 100), dtype=np.uint8)  # BGR(180,140,100) -> &HB48C64&
        im[40:80, 50:110] = (30, 60, 210)  # BGR(30,60,210) -> &H1E3CD2&
        src_p = self.root / "rc_src.png"
        out_p = self.root / "rc_out.png"
        cv2.imwrite(str(src_p), im)

        rep = visual_evidence.ruler_crop(
            src_p,
            out_p,
            roi="40,30,80,60",
            zoom=3,
            grid_step=20,
            sample_points="10,10;75,55",
            force=True,
        )
        self.assertEqual(rep["schema"], "ass-studio.ruler-crop.v1")
        self.assertEqual(rep["roi"], [40, 30, 80, 60])
        self.assertEqual(len(rep["samples"]), 2)
        self.assertEqual(rep["samples"][0]["ass_color"], "&HB48C64&")
        self.assertEqual(rep["samples"][1]["ass_color"], "&H1E3CD2&")
        out_im = cv2.imread(str(out_p))
        self.assertIsNotNone(out_im)
        # Width = 80*3 = 240, Height = 60*3 + 28 header = 208
        self.assertEqual(out_im.shape[:2], (208, 240))

if __name__ == "__main__":
    unittest.main()
