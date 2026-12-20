#!/usr/bin/env python3
"""Comprehensive tests for the Unified Subject Perception Layer (P0 + P1 + P2).

Covers pure-Python logic unconditionally (stdlib only) and runs real OpenCV/NumPy
integration tests when cv2/numpy are installed in the runtime.
"""
from __future__ import annotations

import importlib.util
import io
import json
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
COLAB_WORKERS_DIR = SCRIPTS_DIR / "colab_workers"
for p in (SCRIPTS_DIR, COLAB_WORKERS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ass_studio_mcp
import colab_bridge
import mesh_track_roto_worker
import object_clip
import occlusion_clip
import shape_ops

HAS_CV2_NP = (
    importlib.util.find_spec("cv2") is not None
    and importlib.util.find_spec("numpy") is not None
)


def _minimal_ass(text: str = "{\\an5\\pos(960,540)}SIGN", start: str = "0:00:00.00", end: str = "0:00:00.50") -> str:
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1920\n"
        "PlayResY: 1080\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Sign,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,5,10,10,10,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,{start},{end},Sign,SIGN:board.title,0,0,0,,{text}\n"
    )


class TestOcclusionClipUpgrades(unittest.TestCase):
    def test_detect_model_arch(self) -> None:
        self.assertEqual(occlusion_clip.detect_model_arch("/models/BiRefNet_ToonOut_fp16.onnx"), "birefnet")
        self.assertEqual(occlusion_clip.detect_model_arch("/models/birefnet-general.onnx"), "birefnet")
        self.assertEqual(occlusion_clip.detect_model_arch("/models/isnetis.onnx"), "isnetis")
        self.assertEqual(occlusion_clip.detect_model_arch("/models/custom.onnx", arch="birefnet"), "birefnet")
        self.assertEqual(occlusion_clip.detect_model_arch("/models/custom.onnx", arch="isnetis"), "isnetis")

    def test_nms_detections_class_aware(self) -> None:
        dets = [
            {"label": "face", "score": 0.92, "bbox": [100, 100, 80, 80]},
            {"label": "face", "score": 0.75, "bbox": [104, 102, 78, 79]},  # duplicate face -> suppress
            {"label": "head", "score": 0.88, "bbox": [100, 100, 82, 82]},  # different class -> keep
            {"label": "face", "score": 0.81, "bbox": [300, 100, 80, 80]},  # far face -> keep
        ]
        kept = occlusion_clip.nms_detections(dets, iou_thresh=0.45)
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept[0]["score"], 0.92)
        labels = [d["label"] for d in kept]
        self.assertEqual(labels.count("face"), 2)
        self.assertEqual(labels.count("head"), 1)

    def test_build_iclip_dialogue_lines_centisecond_snapping(self) -> None:
        fps = 24000.0 / 1001.0
        frame_ms = 1000.0 / fps
        records = [
            {"frame_index_0based": 0, "pts_ms": 0.0, "drawing": "m 10 10 l 20 10 20 20 10 20"},
            {"frame_index_0based": 1, "pts_ms": round(frame_ms, 3), "drawing": "m 10 10 l 20 10 20 20 10 20"},
            {"frame_index_0based": 2, "pts_ms": round(2 * frame_ms, 3), "drawing": "m 15 10 l 25 10 25 20 15 20"},
        ]
        lines = occlusion_clip.build_iclip_dialogue_lines(
            records,
            base_text="{\\pos(100,100)}SIGN",
            fps=fps,
            style="Sign",
            actor="CLIP:hero",
        )
        self.assertEqual(len(lines), 3)
        # Ensure contiguous centisecond boundaries with no gap between consecutive frames
        end0 = lines[0].split(",")[2]
        start1 = lines[1].split(",")[1]
        end1 = lines[1].split(",")[2]
        start2 = lines[2].split(",")[1]
        self.assertEqual(end0, start1)
        self.assertEqual(end1, start2)
        self.assertIn("\\iclip(m 10 10", lines[0])
        self.assertIn("\\iclip(m 15 10", lines[2])

    def test_classify_yolo_output_layout(self) -> None:
        # YOLOv8/v11 transposed [4+C, N]
        self.assertEqual(occlusion_clip._classify_yolo_output_layout((5, 8400)), "yolov8_transposed")
        self.assertEqual(occlusion_clip._classify_yolo_output_layout((84, 8400)), "yolov8_transposed")
        # Small post-NMS [K, 6] must NEVER be transposed into [6, K]
        self.assertEqual(
            occlusion_clip._classify_yolo_output_layout((2, 6), col4_max=0.91, col5_is_int=True),
            "post_nms_xyxy",
        )
        self.assertEqual(
            occlusion_clip._classify_yolo_output_layout((100, 6), col4_max=0.88, col5_is_int=True),
            "post_nms_xyxy",
        )
        # 1-class raw YOLOv5 [25200, 6] (e.g. deepghs anime face/head/hand/person) must NOT be misclassified as NMS
        self.assertEqual(
            occlusion_clip._classify_yolo_output_layout((25200, 6), col4_max=0.95, col5_is_int=False),
            "yolov5_raw",
        )
        self.assertEqual(
            occlusion_clip._classify_yolo_output_layout((25200, 6), col4_max=0.95, col5_is_int=True),
            "yolov5_raw",
        )
        self.assertEqual(occlusion_clip._classify_yolo_output_layout((25200, 85)), "yolov5_raw")

    def test_schema_cli(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = occlusion_clip.main(["--schema", "--compact"])
        self.assertEqual(rc, 0)
        doc = json.loads(buf.getvalue())
        self.assertIn("detect", doc["subcommands"])
        self.assertIn("--arch", doc["subcommands"]["clip"]["optional_flags"])


class TestShapeOpsBezierAndMarchingSquares(unittest.TestCase):
    def test_marching_squares_circle_and_hole(self) -> None:
        # 48x48 soft gradient donut: outer radius 16, inner hole radius 6
        h = w = 48
        cx = cy = 23.5
        grid: list[list[float]] = []
        for y in range(h):
            row: list[float] = []
            for x in range(w):
                d = math.hypot(x - cx, y - cy)
                outer = max(0.0, min(1.0, (16.5 - d) / 2.0))
                inner = max(0.0, min(1.0, (d - 5.5) / 2.0))
                row.append(255.0 * min(outer, inner))
            grid.append(row)

        rings = shape_ops.marching_squares_contours(grid, level=127.5)
        self.assertGreaterEqual(len(rings), 2, "Expected both outer boundary and inner hole ring")

        res = shape_ops.mask_to_ass_bezier(grid, threshold=127, epsilon=0.9, scale=2, min_area=12.0)
        self.assertEqual(res["backend"], "bezier")
        self.assertGreaterEqual(res["contour_count"], 2)
        self.assertGreaterEqual(res["hole_count"], 1)
        self.assertIn(" b ", res["drawing"], "Expected cubic Bézier commands in ASS drawing")

    def test_marching_squares_edge_touching_shape(self) -> None:
        # Shape touching image border (x=0, y=0) must yield exact [0..10, 0..10] extent (area=100, zero -0.5px shift).
        grid = [[255.0 if (x < 10 and y < 10) else 0.0 for x in range(20)] for y in range(20)]
        rings = shape_ops.marching_squares_contours(grid, level=127.5)
        self.assertEqual(len(rings), 1)
        xs = [p[0] for p in rings[0]]
        ys = [p[1] for p in rings[0]]
        self.assertAlmostEqual(min(xs), 0.0, places=4)
        self.assertAlmostEqual(max(xs), 10.0, places=4)
        self.assertAlmostEqual(min(ys), 0.0, places=4)
        self.assertAlmostEqual(max(ys), 10.0, places=4)
        # Marching Squares clips 4 convex corners by 0.5x0.5 right triangles (4 * 0.125 = 0.5) -> exact area 99.5
        self.assertAlmostEqual(abs(shape_ops.signed_area(rings[0])), 99.5, places=3)

        # Interior 6x4 block x in [5..10], y in [7..10] -> exact bbox [5..11, 7..11], exact MS area 24 - 0.5 = 23.5
        grid2 = [[255.0 if (5 <= x < 11 and 7 <= y < 11) else 0.0 for x in range(20)] for y in range(20)]
        rings2 = shape_ops.marching_squares_contours(grid2, level=127.5)
        self.assertEqual(len(rings2), 1)
        xs2 = [p[0] for p in rings2[0]]
        ys2 = [p[1] for p in rings2[0]]
        self.assertAlmostEqual(min(xs2), 5.0, places=4)
        self.assertAlmostEqual(max(xs2), 11.0, places=4)
        self.assertAlmostEqual(min(ys2), 7.0, places=4)
        self.assertAlmostEqual(max(ys2), 11.0, places=4)
        self.assertAlmostEqual(abs(shape_ops.signed_area(rings2[0])), 23.5, places=3)

    def test_adaptive_simplify_ring_sign_roi_detail(self) -> None:
        # Build a wavy ring: dense inside x in [0, 50], wavy outside x in [50, 150]
        pts: list[tuple[float, float]] = []
        for i in range(0, 60):
            x = float(i * 2.5)
            y = 20.0 + (2.0 if i % 2 == 0 else -2.0)
            pts.append((x, y))
        for i in range(59, -1, -1):
            x = float(i * 2.5)
            y = 60.0 + (2.0 if i % 2 == 0 else -2.0)
            pts.append((x, y))

        sign_roi = (0.0, 0.0, 50.0, 80.0)
        simplified = shape_ops.adaptive_simplify_ring(
            pts,
            sign_roi=sign_roi,
            fine_epsilon=0.5,
            coarse_epsilon=5.0,
        )
        inside_pts = [p for p in simplified if p[0] <= 50.0]
        outside_pts = [p for p in simplified if p[0] > 50.0]
        self.assertGreater(len(inside_pts), len(outside_pts), "Inside sign_roi must preserve far higher vertex density than outside")


class TestObjectClipPurePython(unittest.TestCase):
    def test_resolve_proposal_selection(self) -> None:
        prop_doc = {
            "ref_frame": 4,
            "proposals": [
                {"id": "M1", "label": "face", "bbox": [100, 50, 80, 90], "centroid": [140.0, 95.0]},
                {"id": "M2", "label": "hand", "bbox": [160, 120, 60, 70], "centroid": [190.0, 155.0]},
                {"id": "M3", "label": "person", "bbox": [600, 100, 120, 300], "centroid": [660.0, 250.0]},
            ],
        }
        sel = object_clip.resolve_proposal_selection(prop_doc, ["M1", "M2"])
        self.assertEqual(sel["selected_ids"], ["M1", "M2"])
        self.assertEqual(list(sel["roi"]), [100, 50, 120, 140])
        self.assertEqual(len(sel["points"]), 2)
        self.assertEqual([list(p) for p in sel["neg_points"]], [[660.0, 250.0]])
        self.assertEqual(sel["ref_frame"], 4)

        with self.assertRaises(ValueError):
            object_clip.resolve_proposal_selection(prop_doc, ["M99"])

    def test_subject_quality_gate_pass_warn_fail(self) -> None:
        good_frames = [
            {"frame_index_0based": i, "active": True, "area_px": 1000 + i * 5, "iou_prev": 0.92 if i > 0 else None, "vertex_count": 40, "bbox": [100, 100, 200, 200]}
            for i in range(6)
        ]
        g_pass = object_clip.evaluate_subject_quality_gate(good_frames, [1920, 1080], max_vertices=200)
        self.assertEqual(g_pass["status"], "PASS")
        self.assertEqual(g_pass["warnings"], [])
        self.assertEqual(g_pass["agent_hints"], [])

        warn_frames = [
            {"frame_index_0based": 0, "active": True, "area_px": 1000, "iou_prev": None, "vertex_count": 300, "bbox": [100, 100, 200, 200]},
            {"frame_index_0based": 1, "active": False, "area_px": 0, "iou_prev": None, "vertex_count": 0, "bbox": None, "gated_by_depth_order": True},
            {"frame_index_0based": 2, "active": True, "area_px": 1000, "iou_prev": None, "vertex_count": 80, "bbox": [100, 100, 200, 200]},
            {"frame_index_0based": 3, "active": True, "area_px": 300, "iou_prev": 0.15, "vertex_count": 80, "bbox": [100, 100, 200, 200]},
            {"frame_index_0based": 4, "active": True, "area_px": 1200, "iou_prev": 0.20, "vertex_count": 80, "bbox": [100, 100, 200, 200]},
            {"frame_index_0based": 5, "active": True, "area_px": 400, "iou_prev": 0.25, "vertex_count": 80, "bbox": [100, 100, 200, 200]},
        ]
        g_warn = object_clip.evaluate_subject_quality_gate(warn_frames, [1920, 1080], max_vertices=200)
        self.assertEqual(g_warn["status"], "WARN")
        self.assertEqual(g_warn["empty_spike_frames"], [1])
        self.assertEqual(g_warn["gated_background_frames"], [1])
        self.assertEqual(g_warn["vertex_over_budget_frames"], [0])
        self.assertGreaterEqual(len(g_warn["low_iou_frames"]), 2)
        self.assertGreaterEqual(len(g_warn["agent_hints"]), 3)

        fail_frames = [
            {"frame_index_0based": 0, "active": True, "area_px": 1000, "iou_prev": None, "vertex_count": 40, "bbox": [1800, 100, 2050, 200]}
        ]
        g_fail = object_clip.evaluate_subject_quality_gate(fail_frames, [1920, 1080], max_vertices=200)
        self.assertEqual(g_fail["status"], "FAIL")
        self.assertEqual(g_fail["oob_frames"], [0])

    def test_compute_safe_zones_and_cli(self) -> None:
        prop_doc = {
            "video_size": [1920, 1080],
            "proposals": [
                {"id": "M1", "label": "face", "bbox": [800, 200, 300, 300]},
                {"id": "M2", "label": "hand", "bbox": [750, 520, 150, 140]},
                {"id": "M3", "label": "background_prop", "bbox": [50, 50, 100, 100]},
            ],
        }
        sz_hit = object_clip.compute_safe_zones(prop_doc, margin_px=16, check_box=(820, 250, 200, 100))
        self.assertEqual(sz_hit["protected_count"], 2)  # ignores background_prop
        self.assertTrue(sz_hit["check_box_result"]["collides"])
        self.assertEqual(sz_hit["check_box_result"]["hits"][0]["label"], "face")

        sz_clear = object_clip.compute_safe_zones(prop_doc, margin_px=16, check_box=(100, 900, 400, 100))
        self.assertFalse(sz_clear["check_box_result"]["collides"])

        with tempfile.TemporaryDirectory() as td:
            p_json = Path(td) / "proposals.json"
            p_json.write_text(json.dumps(prop_doc), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = object_clip.main(["safe-zones", "--proposals", str(p_json), "--check-box", "820,250,200,100", "--compact"])
            self.assertEqual(rc, 0)
            rep = json.loads(buf.getvalue())
            self.assertTrue(rep["check_box_result"]["collides"])

    def test_apply_object_clip_centisecond_and_soft_bands(self) -> None:
        fps = 24000.0 / 1001.0
        frame_ms = 1000.0 / fps
        masks_data = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [1920, 1080],
            "p_scale": 1,
            "fps": fps,
            "frames": [
                {
                    "frame_index_0based": i,
                    "pts_ms": round(i * frame_ms, 3),
                    "active": True,
                    "drawing": f"m {100 + i * 5} 100 l {200 + i * 5} 100 {200 + i * 5} 200 {100 + i * 5} 200",
                    "soft_band_drawings": [
                        {"threshold_u8": 76, "drawing": f"m {98 + i * 5} 98 l {202 + i * 5} 98 {202 + i * 5} 202 {98 + i * 5} 202"},
                        {"threshold_u8": 179, "drawing": f"m {102 + i * 5} 102 l {198 + i * 5} 102 {198 + i * 5} 198 {102 + i * 5} 198"},
                    ],
                }
                for i in range(4)
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            src_ass = Path(td) / "ep.ass"
            out_ass = Path(td) / "ep_clipped.ass"
            src_ass.write_text(_minimal_ass(), encoding="utf-8")
            rep = object_clip.apply_object_clip(
                src_ass,
                masks_data,
                out_ass,
                mode="iclip",
                soft_bands=2,
                slug="hair",
                preserve_role=True,
                keep_source=True,
            )
            self.assertEqual(rep["soft_band_layers_emitted"], 8)  # 4 frames x 2 soft bands
            content = out_ass.read_text(encoding="utf-8")
            self.assertIn("Comment: 0,", content)
            self.assertIn("SRC:hair.title", content)
            self.assertIn("CLIP:hair.title", content)
            self.assertIn("\\alpha&H80&", content)
            self.assertIn("\\iclip(", content)
            # Verify exact Porter-Duff bottom-to-top stacking on frame 0:
            # Layer 0 (bottom) = inner core (threshold 179, m 102 102) @ \alpha&H80&
            # Layer 1 (top)    = outer silhouette (threshold 76, m 98 98) @ full opacity (no \alpha&H80&)
            dlg_lines = [ln for ln in content.splitlines() if ln.startswith("Dialogue:")]
            self.assertIn("\\iclip(m 102 102", dlg_lines[0])
            self.assertIn("\\alpha&H80&", dlg_lines[0])
            self.assertIn("\\iclip(m 98 98", dlg_lines[1])
            self.assertNotIn("\\alpha&H80&", dlg_lines[1])

    def test_soft_band_alpha_composition_and_existing_fbf_mode(self) -> None:
        # Pre-existing \alpha&H00& must be scaled (not shadow the band alpha), and \3a&HFF& must stay invisible
        t1 = object_clip._inject_band_alpha("{\\iclip(m 0 0 l 10 0 10 10)\\pos(100,100)\\alpha&H00&\\3a&HFF&}SIGN", "80")
        self.assertIn("\\alpha&H80&", t1)
        self.assertIn("\\3a&HFF&", t1)
        self.assertNotIn("\\alpha&H00&", t1)

        # Pre-existing translucent \alpha&H80& (127/255) * (127/255) -> round(191.75) = 192 = \alpha&HC0&
        t2 = object_clip._inject_band_alpha("{\\pos(100,100)\\alpha&H80&}SIGN", "80")
        self.assertIn("\\alpha&HC0&", t2)

        # Without global \alpha, insert base \alpha BEFORE \3a&HFF& so border remains transparent
        t3 = object_clip._inject_band_alpha("{\\pos(100,100)\\3a&HFF&}SIGN", "80")
        self.assertLess(t3.index("\\alpha&H80&"), t3.index("\\3a&HFF&"))

        # Mode B (existing-fbf) must expand 3 soft bands in exact Porter-Duff order (AA -> 80 -> full)
        fps = 24000.0 / 1001.0
        masks_data = {
            "schema": "ass-studio.object-clip-masks.v1",
            "play_res": [1920, 1080],
            "p_scale": 1,
            "fps": fps,
            "frames": [
                {
                    "frame_index_0based": 0,
                    "pts_ms": 20.0,
                    "active": True,
                    "drawing": "m 100 100 l 200 100 200 200 100 200",
                    "soft_band_drawings": [
                        {"threshold_u8": 64, "drawing": "m 96 96 l 204 96 204 204 96 204"},
                        {"threshold_u8": 140, "drawing": "m 100 100 l 200 100 200 200 100 200"},
                        {"threshold_u8": 216, "drawing": "m 104 104 l 196 104 196 196 104 196"},
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            src_ass = Path(td) / "fbf.ass"
            out_ass = Path(td) / "fbf_soft.ass"
            src_ass.write_text(_minimal_ass(start="0:00:00.00", end="0:00:00.04"), encoding="utf-8")
            rep = object_clip.apply_object_clip(
                src_ass,
                masks_data,
                out_ass,
                mode="iclip",
                apply_mode="existing-fbf",
                soft_bands=3,
            )
            self.assertTrue(rep["is_existing_fbf"])
            self.assertEqual(rep["soft_band_layers_emitted"], 3)
            dlgs = [ln for ln in out_ass.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
            self.assertEqual(len(dlgs), 3)
            self.assertIn("\\iclip(m 104 104", dlgs[0])
            self.assertIn("\\alpha&HAA&", dlgs[0])
            self.assertIn("\\iclip(m 100 100", dlgs[1])
            self.assertIn("\\alpha&H80&", dlgs[1])
            self.assertIn("\\iclip(m 96 96", dlgs[2])
            self.assertNotIn("\\alpha&H", dlgs[2])

    def test_discover_mask_frames_resolves_alpha_png(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "mask_000000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (td_p / "alpha_000000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            man_p = td_p / "roto_manifest.json"
            man_p.write_text(json.dumps({
                "masks": [{"frame_index": 0, "mask_png": "mask_000000.png", "alpha_png": "alpha_000000.png"}]
            }), encoding="utf-8")
            recs = object_clip._discover_mask_frames(masks_manifest=man_p)
            self.assertEqual(len(recs), 1)
            self.assertTrue(str(recs[0]["alpha_file"]).endswith("alpha_000000.png"))

    def test_object_clip_schema_includes_discover_and_safe_zones(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = object_clip.main(["--schema", "--compact"])
        self.assertEqual(rc, 0)
        doc = json.loads(buf.getvalue())
        self.assertIn("discover", doc["subcommands"])
        self.assertIn("safe-zones", doc["subcommands"])
        self.assertIn("--cadence-dedup", doc["subcommands"]["segment"]["optional_flags"])
        self.assertIn("--soft-bands", doc["subcommands"]["apply"]["optional_flags"])


class TestColabRotoWorkerPurePython(unittest.TestCase):
    def test_schema_lists_upgraded_backends(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = mesh_track_roto_worker.main(["--schema", "--compact"])
        self.assertEqual(rc, 0)
        doc = json.loads(buf.getvalue())
        for b in ("sam3", "grounded-sam2", "samurai", "matanyone", "sam2+matanyone", "birefnet+matanyone"):
            self.assertIn(b, doc["roto_backends"])

    def test_prompt_parsers_and_multi_object(self) -> None:
        pts = mesh_track_roto_worker._parse_points_list("10,20; 30.5, 40.5")
        self.assertEqual(pts, [[10.0, 20.0], [30.5, 40.5]])

        objs = mesh_track_roto_worker._parse_objects_spec("hero:10,20,100,200;hand:120,80,40,50", ref_frame=2)
        self.assertEqual(len(objs), 2)
        self.assertEqual(objs[0]["name"], "hero")
        self.assertEqual(objs[0]["prompts"][0]["frame"], 2)
        self.assertEqual(objs[1]["prompts"][0]["box"], [120.0, 80.0, 40.0, 50.0])

        multi_json = json.dumps({
            "objects": [
                {
                    "id": 1,
                    "name": "hair",
                    "prompts": [
                        {"frame": 0, "points": [[50, 50]], "neg_points": [[10, 10]], "box": [40, 40, 60, 60]},
                        {"frame": 8, "points": [[65, 55]], "neg_points": []},
                    ],
                }
            ]
        })
        parsed = mesh_track_roto_worker._build_roto_object_prompts(ref_frame=0, prompts_json=multi_json)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(len(parsed[0]["prompts"]), 2)
        self.assertEqual(parsed[0]["prompts"][0]["neg_points"], [[10.0, 10.0]])

    def test_kalman_box_tracker_motion_and_jump_rejection(self) -> None:
        kf = mesh_track_roto_worker._KalmanBoxTracker((100.0, 100.0, 50.0, 50.0))
        ok1, iou1 = kf.update((110.0, 100.0, 50.0, 50.0))
        self.assertTrue(ok1)
        self.assertGreater(iou1, 0.5)
        ok2, _ = kf.update((120.0, 100.0, 50.0, 50.0))
        self.assertTrue(ok2)
        # Predict moves right along velocity
        pred = kf.predict()
        self.assertGreater(pred[0], 115.0)
        # Distractor teleport far away must be rejected
        ok_jump, iou_jump = kf.update((600.0, 500.0, 50.0, 50.0))
        self.assertFalse(ok_jump)
        self.assertEqual(iou_jump, 0.0)

    def test_roto_only_without_roi_reports_unknown_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            fdir.mkdir()
            (fdir / "000000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            for backend, extra in (
                ("sam3", ["--text-prompt", "anime girl"]),
                ("grounded-sam2", ["--text-prompt", "anime girl"]),
                ("sam2+matanyone", ["--box", "10,10,50,50"]),
                ("birefnet+matanyone", ["--birefnet-model", "/nonexistent/birefnet.onnx"]),
                ("matanyone", ["--init-mask", "/nonexistent/mask.png"]),
            ):
                odir = Path(td) / f"out_{backend.replace('+', '_')}"
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = mesh_track_roto_worker.main([
                        "--task", "roto",
                        "--roto-backend", backend,
                        "--frames-dir", str(fdir),
                        "--out-dir", str(odir),
                        "--compact",
                        *extra,
                    ])
                self.assertEqual(rc, 0, f"Backend {backend} should exit 0 with structured UNKNOWN report")
                rep = json.loads(buf.getvalue())
                self.assertEqual(rep["roto"]["status"], "UNKNOWN")

    def test_colab_bridge_roto_ships_occlusion_clip_deps(self) -> None:
        deps = colab_bridge.WORKER_REGISTRY["roto"]["sibling_deps"]
        self.assertIn("occlusion_clip.py", deps)
        self.assertIn("depctrl_craft.py", deps)


class TestMcpDispatchRouting(unittest.TestCase):
    def test_mcp_object_clip_accepts_discover_and_safe_zones(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prop_p = Path(td) / "proposals.json"
            prop_p.write_text(json.dumps({
                "video_size": [1920, 1080],
                "proposals": [{"id": "M1", "label": "face", "bbox": [500, 200, 200, 200]}],
            }), encoding="utf-8")
            raw = ass_studio_mcp.dispatch_ass_motion(
                action="object_clip",
                subcmd="safe-zones",
                extra_args=["--proposals", str(prop_p), "--check-box", "520,220,100,100"],
                compact=True,
            )
            doc = json.loads(raw)
            self.assertEqual(doc["schema"], "ass-studio.subject-safe-zones.v1")
            self.assertTrue(doc["check_box_result"]["collides"])


@unittest.skipUnless(HAS_CV2_NP, "Requires cv2 and numpy")
class TestCv2Integration(unittest.TestCase):
    def test_discover_segment_cadence_bezier_depth_gate_and_qa_header(self) -> None:
        import cv2
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "frames"
            ddir = Path(td) / "depth"
            fdir.mkdir()
            ddir.mkdir()
            # 6 frames on anime 2s cadence: (0,1), (2,3), (4,5)
            # Moving bright green square crosses sign_roi (80, 60, 80, 60)
            positions = [40, 40, 90, 90, 100, 100]
            for i, x0 in enumerate(positions):
                img = np.full((180, 320, 3), (30, 30, 30), dtype=np.uint8)
                cv2.rectangle(img, (x0, 50), (x0 + 50, 110), (40, 220, 40), -1)
                cv2.imwrite(str(fdir / f"{i:06d}.png"), img)
                # Disparity depth: higher = closer. Make frames 4-5 behind sign (low depth) to trigger gate!
                dep = np.full((180, 320), 120, dtype=np.uint8)
                obj_val = 220 if i < 4 else 40
                cv2.rectangle(dep, (x0, 50), (x0 + 50, 110), obj_val, -1)
                cv2.imwrite(str(ddir / f"{i:06d}.png"), dep)

            # 1. Stage-0 discover
            disc_dir = Path(td) / "disc"
            disc = object_clip.run_discover(
                frames_dir=fdir,
                out_dir=disc_dir,
                sign_roi=(80, 60, 80, 60),
                min_area=50.0,
            )
            self.assertGreaterEqual(disc["proposal_count"], 1)
            self.assertTrue((disc_dir / "proposals.json").is_file())
            self.assertTrue((disc_dir / "som_marks.json").is_file())
            self.assertTrue((disc_dir / "discovery_som.png").is_file())

            # 2. Segment with cadence_dedup + bezier + depth-order gate
            seg = object_clip.run_segment(
                frames_dir=fdir,
                backend="color",
                target_rgb=(40, 220, 40),
                color_tol=35.0,
                sign_roi=(80, 60, 80, 60),
                cadence_dedup=True,
                cadence_thresh=2.0,
                depth_dir=ddir,
                depth_convention="disparity",
                occlusion_gate="depth",
                depth_margin=0.05,
                vector_backend="bezier",
                p_scale=2,
                play_res=(320, 180),
            )
            self.assertEqual(seg["cadence"]["unique_count"], 3)
            self.assertEqual(seg["depth_order_gate"]["gated_background_count"], 2)
            # Frames 2-3 should be foreground active, frames 4-5 gated off
            self.assertTrue(seg["frames"][2]["active"])
            self.assertFalse(seg["frames"][4]["active"])
            self.assertTrue(seg["frames"][4]["gated_by_depth_order"])

            # 3. QA with dedicated 28px header strip
            qa_dir = Path(td) / "qa"
            qa = object_clip.run_qa(seg, qa_dir, frames_dir=fdir)
            self.assertIn(qa["status"], ("PASS", "WARN"))
            ov0 = cv2.imread(qa["overlays"][0]["file"])
            self.assertEqual(ov0.shape[0], 180 + 28)
            self.assertEqual(ov0.shape[1], 320)


if __name__ == "__main__":
    unittest.main()
