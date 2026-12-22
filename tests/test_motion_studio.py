import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / 'scripts'))
import motion_studio


class MotionStudioTests(unittest.TestCase):
    def test_probe_detects_2s_cadence_and_rectifies_surface_motion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frames_meta = []
            track_frames = []
            for idx in range(6):
                step_2s = idx // 2
                dx_surf = 10 * idx
                dy_surf = 5 * idx
                local_shift = 4 * step_2s

                im = Image.new('RGB', (160, 120), (20, 20, 20))
                draw = ImageDraw.Draw(im)
                x0 = 40 + dx_surf + local_shift
                y0 = 30 + dy_surf
                draw.rectangle([x0, y0, x0 + 20, y0 + 16], fill=(240, 220, 180))
                fname = f'f_{idx:03d}.png'
                im.save(root / fname)

                pts = idx * 41.708
                frames_meta.append({
                    'frame_index_0based': idx,
                    'pts_time_text': f'{pts / 1000.0:.6f}',
                    'file': fname
                })
                track_frames.append({
                    'frame_index_0based': idx,
                    'pts_ms': pts,
                    'matrix_reference_to_current': [
                        [1.0, 0.0, float(dx_surf)],
                        [0.0, 1.0, float(dy_surf)],
                        [0.0, 0.0, 1.0]
                    ]
                })

            manifest_path = root / 'frames.json'
            manifest_path.write_text(json.dumps({'frames': frames_meta}), encoding='utf-8')
            track_path = root / 'track.json'
            track_path.write_text(json.dumps({'segments': [{'frames': track_frames}]}), encoding='utf-8')

            report = motion_studio.probe_frames(
                manifest_path, roi=[20, 15, 100, 75], track_path=track_path
            )
            self.assertEqual(report['estimated_cadence'], '2s')
            c0 = report['frames'][0]['centroid_native']
            c1 = report['frames'][1]['centroid_native']
            c2 = report['frames'][2]['centroid_native']
            self.assertAlmostEqual(c0[0], c1[0], places=2)
            self.assertAlmostEqual(c0[1], c1[1], places=2)
            self.assertGreater(c2[0], c1[0] + 3.0)

    def test_fit_curve_identifies_power_and_spring_overshoot(self):
        times = [0, 100, 200, 300, 400, 500]
        values_pow = [100.0 + 50.0 * ((t / 500.0) ** 0.45) for t in times]
        res_pow = motion_studio.fit_curve_series(times, values_pow)
        self.assertEqual(res_pow['selected_model'], 'power')
        self.assertAlmostEqual(res_pow['selected_easing']['gamma'], 0.45, delta=0.06)
        self.assertEqual(len(res_pow['ass_transform_segments']), 1)

        u_vals = [t / 600.0 for t in [0, 100, 200, 300, 400, 500, 600]]
        spring_norm = motion_studio.evaluate_easing(u_vals, {'type': 'spring', 'damping_ratio': 0.35, 'angular_freq': 10.0})
        values_sp = [200.0 + 100.0 * float(v) for v in spring_norm]
        res_sp = motion_studio.fit_curve_series([0, 100, 200, 300, 400, 500, 600], values_sp)
        self.assertTrue(res_sp['has_overshoot'])
        self.assertEqual(res_sp['selected_model'], 'spring')
        self.assertGreaterEqual(len(res_sp['ass_transform_segments']), 2)

    def test_compile_enforces_dual_clock_and_prevents_fbf_fade_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_spec = {
                'content_clock_onsets': [
                    {'id': 'syl-1', 'sung_start_ms': 1200, 'settled_by_ms': 1350}
                ],
                'components': []
            }
            bad_path = root / 'bad_spec.json'
            bad_path.write_text(json.dumps(bad_spec), encoding='utf-8')
            with self.assertRaises(ValueError):
                motion_studio.compile_declarative_spec(bad_path)

            good_spec = {
                'fbf_interval_ms': [1000, 1200, 50],
                'content_clock_onsets': [
                    {'id': 'syl-1', 'sung_start_ms': 1200, 'settled_by_ms': 1150}
                ],
                'components': [
                    {
                        'id': 'sign-fill',
                        'layer': 2,
                        'style': 'Sign',
                        'text': 'Chữ Việt',
                        'alignment': 5,
                        'reference_pos': [960, 540],
                        'compilation_mode': 'baked_fbf',
                        'start_ms': 1000,
                        'end_ms': 1200,
                        'curves': {
                            'alpha': [
                                {'time_ms': 1000, 'value': 255},
                                {'time_ms': 1200, 'value': 0, 'easing': {'type': 'linear'}}
                            ],
                            'fscx': [
                                {'time_ms': 1000, 'value': 120.0},
                                {'time_ms': 1200, 'value': 100.0, 'easing': {'type': 'power', 'gamma': 0.5}}
                            ]
                        }
                    }
                ]
            }
            spec_path = root / 'good_spec.json'
            spec_path.write_text(json.dumps(good_spec), encoding='utf-8')
            compiled = motion_studio.compile_declarative_spec(spec_path)
            self.assertEqual(compiled['event_count'], 4)
            lines = [e['ass_line'] for e in compiled['events']]
            self.assertIn('\\alpha&HFF&', lines[0])
            self.assertIn('\\alpha&HBF&', lines[1])
            self.assertIn('\\alpha&H80&', lines[2])
            self.assertIn('\\alpha&H40&', lines[3])
            for line in lines:
                self.assertNotIn('\\fad', line)
                self.assertNotIn('\\t(', line)

            out_rep = root / 'compiled_report.json'
            out_ass = root / 'compiled.ass'
            proc = subprocess.run(
                [sys.executable, str(SKILL_ROOT / 'scripts' / 'motion_studio.py'),
                 'compile', str(spec_path), '--output-report', str(out_rep), '--output-ass', str(out_ass)],
                capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(out_ass.exists())



    def test_transform_shape_projects_drawing_with_p_scale(self):
        # Translate by (+10, +20) in screen pixels; in \p2 (scale=2), coordinates should shift by (+20, +40)
        mat = [[1.0, 0.0, 10.0], [0.0, 1.0, 20.0], [0.0, 0.0, 1.0]]
        res = motion_studio.transform_ass_drawing("m 0 0 l 20 0 20 10 0 10 c", mat, p_scale=2, precision=1)
        self.assertEqual(res, "m 20 40 l 40 40 40 50 20 50 c")



    def test_quad_to_ass3d_recovers_exact_perspective_parameters(self):
        import math, numpy as np
        def rot_x(a):
            c, s = math.cos(a), math.sin(a)
            return np.array([[1,0,0],[0,c,-s],[0,s,c]])
        def rot_y(a):
            c, s = math.cos(a), math.sin(a)
            return np.array([[c,0,s],[0,1,0],[-s,0,c]])
        def rot_z(a):
            c, s = math.cos(a), math.sin(a)
            return np.array([[c,-s,0],[s,c,0],[0,0,1]])
        R = rot_y(-math.radians(-20.0)) @ rot_x(-math.radians(25.0)) @ rot_z(-math.radians(12.0))
        d = 312.5
        quad = []
        for (u, v) in [(0,0), (200,0), (200,100), (0,100)]:
            ux, vy = (u + 0.3 * v) * 1.2, v * 0.8
            p3 = np.array([(520 - 480) + ux, (410 - 390) + vy, 0.0])
            vr = R @ p3
            w = d + vr[2]
            quad.append([480 + vr[0]*d/w, 390 + vr[1]*d/w])
        res = motion_studio.solve_ass_perspective_quad(quad, ref_w=200.0, ref_h=100.0, org_xy=[480.0, 390.0])
        self.assertAlmostEqual(res["pos"][0], 520.0, places=2)
        self.assertAlmostEqual(res["pos"][1], 410.0, places=2)
        self.assertAlmostEqual(res["fscx"], 120.0, places=2)
        self.assertAlmostEqual(res["fscy"], 80.0, places=2)
        self.assertAlmostEqual(res["fax"], 0.3, places=4)
        self.assertAlmostEqual(res["frx"], 25.0, places=2)
        self.assertAlmostEqual(res["fry"], -20.0, places=2)
        self.assertAlmostEqual(res["frz"], 12.0, places=2)

    def test_text_to_shape_converts_vietnamese_glyphs_to_ass_drawing(self):
        font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
        if Path(font_path).exists():
            res = motion_studio.text_to_ass_shape("Đêm", font_path, fontsize=64.0)
            self.assertEqual(res["missing_glyphs"], [])
            res_missing = motion_studio.text_to_ass_shape("Đêm\u65e5\u672c\u8a9e", font_path, fontsize=64.0)
            self.assertEqual(res_missing["missing_glyphs"], ["\u65e5", "\u672c", "\u8a9e"])
            self.assertTrue(res["drawing"].startswith("m "))
            self.assertIn(" b ", res["drawing"])
            self.assertGreater(res["advance_width_px"], 50.0)

    def test_motion_fit_output_schema_integrates_with_motion_studio_probe_and_compile(self):
        import motion_fit
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "points.csv"
            csv_lines = [
                "frame_index_0based,pts_ms,point_id,reference_x,reference_y,x,y,role,status",
                "0,0.0,p1,100,100,100,100,fit,measured",
                "0,0.0,p2,200,100,200,100,fit,measured",
                "0,0.0,p3,150,200,150,200,check,measured",
                "1,50.0,p1,100,100,115,108,fit,measured",
                "1,50.0,p2,200,100,215,108,fit,measured",
                "1,50.0,p3,150,200,165,208,check,measured",
            ]
            csv_path.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
            fit_report = motion_fit.run_fit(csv_path, model="similarity", threshold=1.0)
            track_path = root / "track.json"
            track_path.write_text(json.dumps(fit_report), encoding="utf-8")

            # Verify _load_surface_track_map reads motion_fit.py schema directly
            track_map = motion_studio._load_surface_track_map(track_path)
            self.assertIn(0, track_map)
            self.assertIn(1, track_map)
            self.assertIn("matrix_reference_to_current", track_map[1])
            self.assertAlmostEqual(track_map[1]["similarity_parameters"]["scale"], 1.0, places=3)

            # Verify compile_declarative_spec applies surface_track in both baked_fbf and native_tags modes
            spec = {
                "fbf_interval_ms": [0, 100, 50],
                "surface_track": str(track_path),
                "components": [
                    {
                        "id": "fbf-comp",
                        "style": "Sign",
                        "text": "FBF",
                        "reference_pos": [100.0, 100.0],
                        "compilation_mode": "baked_fbf",
                        "start_ms": 0,
                        "end_ms": 100
                    },
                    {
                        "id": "native-comp",
                        "style": "Sign",
                        "text": "NATIVE",
                        "reference_pos": [100.0, 100.0],
                        "compilation_mode": "native_tags",
                        "start_ms": 0,
                        "end_ms": 50
                    }
                ]
            }
            spec_path = root / "spec.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            compiled = motion_studio.compile_declarative_spec(spec_path)
            self.assertEqual(compiled["event_count"], 3)
            self.assertIn(r"\pos(100.00,100.00)", compiled["events"][0]["ass_line"])
            self.assertIn(r"\pos(115.00,108.00)", compiled["events"][1]["ass_line"])
            self.assertIn(r"\move(100.00,100.00,115.00,108.00,0,50)", compiled["events"][2]["ass_line"])

    def test_clip_gradient_separates_border_and_slices_strips(self):
        spec = {
            "axis": "vertical",
            "bounds": [100, 200, 300, 210],
            "step_px": 5,
            "accel": 1.0,
            "colors_rgb": [[255, 0, 0], [0, 0, 255]],
            "layer": 3,
            "style": "Sign",
            "start_ms": 1000,
            "end_ms": 3000,
            "pos": [200, 205],
            "alignment": 5,
            "text": "GRADIENT",
            "separate_border_layer": True
        }
        res = motion_studio.generate_clip_gradient(spec)
        self.assertEqual(res["strip_count"], 2)
        self.assertEqual(res["total_events"], 3)  # 1 border underlay + 2 fill strips
        self.assertIn("\\1a&HFF&", res["lines"][0])
        self.assertIn("\\bord0\\shad0", res["lines"][1])
        self.assertIn("\\clip(100,200,300,205)", res["lines"][1])
        self.assertIn("\\clip(100,205,300,210)", res["lines"][2])



    def test_extrapolate_tracking_series_picks_optimal_degree(self):
        # Parabolic motion x(t) = 100 + 4*t + 0.1*t^2
        fr = [0, 1, 2, 3, 4, 5, 6, 7]
        vals = [100.0 + 4.0 * t + 0.1 * t**2 for t in fr]
        res = motion_studio.extrapolate_tracking_series(fr, vals, count_extra=3, direction="end")
        self.assertEqual(res["selected_polynomial_degree"], 2)
        self.assertEqual(res["target_frames"], [8.0, 9.0, 10.0])
        # t=8 => 100 + 32 + 6.4 = 138.4
        self.assertAlmostEqual(res["extrapolated_values"][0], 138.4, places=2)

    def test_wobble_and_wave_generation(self):
        w_spec = {
            "mode": "damped_harmonic",
            "frames": 10,
            "fps": 24.0,
            "pos": [500, 400],
            "amplitude_x": 10.0,
            "amplitude_y": 5.0,
            "amplitude_rot_deg": 4.0,
            "freq_hz": 3.0,
            "decay": 1.5
        }
        res_w = motion_studio.generate_wobble_animation(w_spec)
        self.assertEqual(len(res_w["frames"]), 10)
        self.assertIn("\\pos(", res_w["frames"][0]["ass_tag_snippet"])
        self.assertIn("\\frz", res_w["frames"][0]["ass_tag_snippet"])

        wave_spec = {
            "text": "SÓNG",
            "pos": [200, 300],
            "amplitude_y": 20.0,
            "wavelength_px": 200.0,
            "freq_hz": 2.0,
            "time_s": 0.25,
            "char_advance_px": 35.0
        }
        res_wave = motion_studio.generate_wave_characters(wave_spec)
        self.assertEqual(len(res_wave["characters"]), 4)
        for c in res_wave["characters"]:
            self.assertIn("\\frz", c["ass_tag_block"])
            self.assertIn("\\pos(", c["ass_tag_block"])

    def test_path_motion_and_envelope_warping(self):
        # Symmetrical arc: peak at middle with tangent 0 deg
        p_spec = {
            "path": "m 100 800 b 300 200 700 200 900 800",
            "keyframes": [{"time_ms": 0, "progress": 0.0}, {"time_ms": 1000, "progress": 1.0}],
            "sample_times_ms": [0, 500, 1000]
        }
        res_path = motion_studio.animate_along_path(p_spec)
        self.assertEqual(len(res_path["trajectory"]), 3)
        self.assertAlmostEqual(res_path["trajectory"][1]["frz"], 0.0, places=1)
        self.assertAlmostEqual(res_path["trajectory"][1]["pos"][0], 500.0, places=1)

        # 4x4 Grid for envelope warp
        grid = [[[i * 50.0, j * 25.0] for j in range(4)] for i in range(4)]
        # Bulge center row
        grid[1][1][1] -= 10.0
        grid[2][1][1] -= 10.0
        warped = motion_studio.deform_drawing_envelope("m 0 0 l 150 0 150 75 0 75 c", grid, p_scale=1)
        self.assertTrue(warped.startswith("m "))
        self.assertTrue(warped.endswith(" c"))

    def test_text_to_shape_kern_normalize_origin_and_anchor(self):
        font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
        if not Path(font_path).exists():
            self.skipTest("LiberationSans-Regular.ttf not installed")

        # Default (kern=False, normalize_origin=False, anchor='an7')
        raw = motion_studio.text_to_ass_shape("AV", font_path, fontsize=100.0)
        self.assertEqual(raw["anchor"], "an7")
        self.assertTrue(raw["ass_snippet"].startswith(r"{\an7\p1}"))
        self.assertNotIn("bbox_origin", raw)

        # Kerning changes advance width and drawing for 'AV' (-152 font units)
        kerned = motion_studio.text_to_ass_shape("AV", font_path, fontsize=100.0, kern=True)
        self.assertLess(kerned["advance_width_px"], raw["advance_width_px"])
        self.assertNotEqual(kerned["drawing"], raw["drawing"])

        # Normalize origin shifts (xmin, ymin) -> (0, 0) and emits bbox_origin
        norm = motion_studio.text_to_ass_shape("Đêm", font_path, fontsize=100.0, normalize_origin=True, anchor="an5")
        self.assertEqual(norm["anchor"], "an5")
        self.assertTrue(norm["ass_snippet"].startswith(r"{\an5\p1}"))
        self.assertIn("bbox_origin", norm)
        self.assertIn("bbox_size_px", norm)
        cmds = motion_studio.parse_ass_drawing_commands(norm["drawing"])
        pts = [p for c in cmds for p in c["pts"]]
        self.assertAlmostEqual(min(p[0] for p in pts), 0.0, places=2)
        self.assertAlmostEqual(min(p[1] for p in pts), 0.0, places=2)
        self.assertTrue(abs(norm["bbox_origin"][0]) > 0 or abs(norm["bbox_origin"][1]) > 0)

        # Empty/space text with normalize_origin does not crash
        empty = motion_studio.text_to_ass_shape(" ", font_path, fontsize=64.0, normalize_origin=True)
        self.assertEqual(empty["bbox_origin"], [0.0, 0.0])

        # Invalid anchor rejected
        with self.assertRaises(ValueError):
            motion_studio.text_to_ass_shape("A", font_path, anchor="an1")

        # CLI flags work end-to-end
        proc = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "motion_studio.py"),
             "text-to-shape", "--text", "To", "--font", font_path,
             "--fontsize", "80", "--kern", "--normalize-origin", "--anchor", "an5"],
            capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        cli_res = json.loads(proc.stdout)
        self.assertEqual(cli_res["anchor"], "an5")
        self.assertIn("bbox_origin", cli_res)

        # Round-trip libass render: \an5 with --normalize-origin matches \an7 with 0 pixel offset
        import ctypes.util
        import numpy as np
        if ctypes.util.find_library("ass"):
            import libass_render
            w, h = norm["bbox_size_px"]

            def _render_alpha(line):
                ass = (
                    "[Script Info]\nScriptType: v4.00+\nPlayResX: 600\nPlayResY: 300\n"
                    "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                    "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
                    "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                    "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
                    "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n"
                    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    + line + "\n"
                ).encode("utf-8")
                r = libass_render.Renderer((600, 300), (600, 300), [])
                try:
                    r.load(ass)
                    head, _ = r.render(500)
                    canvas = np.zeros((300, 600), dtype=np.uint8)
                    while head:
                        z = head.contents
                        bm = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
                        canvas[z.y:z.y + z.h, z.x:z.x + z.w] = np.maximum(
                            canvas[z.y:z.y + z.h, z.x:z.x + z.w], bm[:, :z.w]
                        )
                        head = z.next
                    return canvas
                finally:
                    r.close()

            c7 = _render_alpha(
                "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\\an7\\pos(100,100)\\p1}"
                + norm["drawing"] + "{\\p0}"
            )
            c5 = _render_alpha(
                f"Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{{\\an5\\pos({100 + w / 2:.2f},{100 + h / 2:.2f})\\p1}}"
                + norm["drawing"] + "{\\p0}"
            )
            self.assertEqual(int(np.max(np.abs(c7.astype(int) - c5.astype(int)))), 0)

    def test_drawing_helpers_importable_without_third_party_deps(self):
        proc = subprocess.run(
            [sys.executable, "-c",
             f"import sys; sys.path.insert(0, {str(SKILL_ROOT / 'scripts')!r}); "
             "from motion_studio import parse_ass_drawing_commands, transform_ass_drawing; "
             "assert 'numpy' not in sys.modules and 'fontTools' not in sys.modules; "
             "print(len(parse_ass_drawing_commands('m 0 0 l 10 0')))"],
            capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stdout.strip(), "2")

    def test_libass_render_summary_stats_flag(self):
        import libass_render
        syn = [
            {"libass_cpu_ms": 1.0, "bitmap_area_pixels": 100, "change_flag": 2},
            {"libass_cpu_ms": 2.0, "bitmap_area_pixels": 400, "change_flag": 0},
            {"libass_cpu_ms": 3.0, "bitmap_area_pixels": 400, "change_flag": 0},
            {"libass_cpu_ms": 4.0, "bitmap_area_pixels": 200, "change_flag": 0},
        ]
        summary = libass_render.summarize_samples(syn)
        self.assertEqual(summary["cache_hit_ratio"], 0.75)
        self.assertEqual(summary["peak_bitmap_area_pixels"], 400)
        self.assertEqual(summary["median_cpu_ms"], 2.5)
        self.assertEqual(summary["p95_cpu_ms"], 3.85)

        import ctypes.util
        if not ctypes.util.find_library("ass"):
            return
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ass_path = root / "sample.ass"
            ass_path.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,24\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\\an7\\pos(10,10)\\p1}m 0 0 l 40 0 40 20 0 20{\\p0}\n",
                encoding="utf-8",
            )
            rep_plain = root / "plain.json"
            p1 = subprocess.run(
                [sys.executable, str(SKILL_ROOT / "scripts" / "libass_render.py"),
                 str(ass_path), "--size", "320x180", "--times-ms", "100", "200", "300",
                 "--report", str(rep_plain)],
                capture_output=True, text=True, check=False
            )
            self.assertEqual(p1.returncode, 0, msg=p1.stderr)
            d1 = json.loads(rep_plain.read_text(encoding="utf-8"))
            self.assertNotIn("summary_stats", d1)

            rep_stats = root / "stats.json"
            p2 = subprocess.run(
                [sys.executable, str(SKILL_ROOT / "scripts" / "libass_render.py"),
                 str(ass_path), "--size", "320x180", "--times-ms", "100", "200", "300",
                 "--report", str(rep_stats), "--summary-stats"],
                capture_output=True, text=True, check=False
            )
            self.assertEqual(p2.returncode, 0, msg=p2.stderr)
            d2 = json.loads(rep_stats.read_text(encoding="utf-8"))
            self.assertIn("summary_stats", d2)
            self.assertEqual(set(d2.keys()) - {"summary_stats"}, set(d1.keys()))
            self.assertEqual(
                set(d2["summary_stats"].keys()),
                {"cache_hit_ratio", "peak_bitmap_area_pixels", "median_cpu_ms", "p95_cpu_ms"},
            )
            self.assertGreater(d2["summary_stats"]["cache_hit_ratio"], 0.0)
            self.assertGreater(d2["summary_stats"]["peak_bitmap_area_pixels"], 0)

    def test_fit_curve_named_beziers_and_non_monotonic_split(self):
        import numpy as np
        times = np.linspace(0, 1000, 21)
        u = times / 1000.0
        # easeOutBack (overshoots > 1.0)
        vals = [100.0 * float(motion_studio._cubic_bezier_eval(ui, 0.34, 1.56, 0.64, 1.0)) for ui in u]
        res = motion_studio.fit_curve_series(times.tolist(), vals, max_segments=2)
        self.assertEqual(res["selected_model"], "cubic-bezier")
        self.assertEqual(res["selected_easing"].get("preset"), "easeOutBack")
        self.assertLess(res["rmse_normalized"], 0.01)
        segs = res["ass_transform_segments"]
        self.assertEqual(len(segs), 2)
        # First segment must reach the overshoot peak (> 100) before settling back to 100
        self.assertGreater(segs[0]["end_value"], 105.0)
        self.assertAlmostEqual(segs[1]["end_value"], 100.0, places=2)

    def test_clip_gradient_oklab_and_oklch_neutral_guard(self):
        spec = {
            "bounds": [0, 0, 100, 30],
            "step_px": 10,
            "axis": "vertical",
            "colors_rgb": [[0, 0, 255], [255, 255, 0]],
            "text": "Hi",
        }
        r_srgb = motion_studio.generate_clip_gradient(spec, color_space="srgb")
        r_oklab = motion_studio.generate_clip_gradient(spec, color_space="oklab")
        self.assertEqual(r_srgb["color_space"], "srgb")
        self.assertEqual(r_oklab["color_space"], "oklab")
        self.assertNotEqual(r_srgb["lines"][1], r_oklab["lines"][1])

        # Neutral gray -> gray in OKLCH must stay gray (no rainbow banding when C < 0.02)
        gray_mid = motion_studio._mix_rgb_space([40, 40, 40], [220, 220, 220], 0.5, space="oklch")
        self.assertLess(max(gray_mid) - min(gray_mid), 1.0)

        with self.assertRaises(ValueError):
            motion_studio.generate_clip_gradient(spec, color_space="invalid")

    def test_wobble_frame_addressable_loop_and_inertial_overshoot(self):
        full = motion_studio.generate_wobble_animation({
            "mode": "camera_shake", "frames": 15, "fps": 24.0, "seed": 7, "amplitude_x": 10.0, "decay": 0.0
        })
        partial = motion_studio.generate_wobble_animation({
            "mode": "camera_shake", "start_frame": 10, "frames": 3, "fps": 24.0, "seed": 7, "amplitude_x": 10.0, "decay": 0.0
        })
        self.assertEqual(full["frames"][10:13], partial["frames"])

        # Seamless loop snaps freq_hz to k / P
        looped = motion_studio.generate_wobble_animation({
            "mode": "camera_shake", "frames": 25, "fps": 24.0, "freq_hz": 2.3, "loop_period_s": 1.0
        })
        self.assertAlmostEqual(looped["freq_hz"], 2.0, places=5)
        self.assertEqual(looped["frames"][0]["pos"], looped["frames"][24]["pos"])

        # Inertial overshoot: 0 before from_ms, C1 slope at arrival
        inert = motion_studio.generate_wobble_animation({
            "mode": "inertial_overshoot", "frames": 20, "fps": 100.0,
            "from_ms": 100.0, "velocity_x": 200.0, "velocity_y": 0.0, "velocity_rot_deg": 0.0,
            "freq_hz": 2.0, "decay": 1.0, "pos": [100.0, 100.0]
        })
        for f in inert["frames"][:11]:
            self.assertEqual(f["pos"], [100.0, 100.0])
        # At dt = 0.01s, offset ~= v * dt = 2.0 px (C1 continuity)
        self.assertAlmostEqual(inert["frames"][11]["pos"][0] - 100.0, 2.0, delta=0.15)

    def test_evaluate_spline_path_samples_implicit_l_and_subpaths(self):
        # Respects samples_count on Bezier
        p10 = motion_studio.evaluate_spline_path("m 0 0 b 0 100 100 100 100 0", samples_count=10)
        p50 = motion_studio.evaluate_spline_path("m 0 0 b 0 100 100 100 100 0", samples_count=50)
        self.assertEqual(len(p10["polyline"]), 11)
        self.assertEqual(len(p50["polyline"]), 51)

        # Implicit l coordinates after m
        imp = motion_studio.evaluate_spline_path("m 0 0 100 0 100 50")
        self.assertAlmostEqual(imp["total_length"], 150.0, places=3)

        # Multiple m subpaths do NOT bridge with phantom jump length
        multi = motion_studio.evaluate_spline_path("m 0 0 l 100 0 m 500 500 l 500 550")
        self.assertEqual(multi["subpath_count"], 2)
        self.assertAlmostEqual(multi["total_length"], 100.0, places=3)
        self.assertAlmostEqual(multi["subpaths"][1]["total_length"], 50.0, places=3)

    def test_quad_to_ass3d_zero_fax_org_and_layout_res_scaling(self):
        # Asymmetric perspective trapezoid: centroid org leaves non-zero fax, zero_fax drives fax -> 0.
        quad = [[200.0, 180.0], [580.0, 210.0], [640.0, 440.0], [160.0, 400.0]]
        sol_c = motion_studio.solve_ass_perspective_quad(quad, org_mode="centroid")
        sol_z = motion_studio.solve_ass_perspective_quad(quad, org_mode="zero_fax")
        self.assertEqual(sol_z["org_mode"], "zero_fax")
        self.assertLess(abs(sol_z["fax"]), 1e-2)
        self.assertLessEqual(abs(sol_z["fax"]), abs(sol_c["fax"]) + 1e-6)
        self.assertLess(sol_z["max_corner_error_px"], 1.5)

        # LayoutResY scaling (PlayResY=720 vs LayoutResY=1080 scales focal distance by 720/1080).
        sol_scaled = motion_studio.solve_ass_perspective_quad(
            quad, org_mode="centroid", play_res_y=720.0, layout_res_y=1080.0
        )
        self.assertAlmostEqual(sol_scaled["camera_dist_effective"], sol_c["camera_dist_effective"] * (720.0 / 1080.0), delta=1e-2)

    def test_extrapolate_tracking_adaptive_window_shrinkage(self):
        # First 15 frames static at x=100, then last 15 frames moving linearly x = 100 + 8*(t-15).
        # Adaptive window shrinkage should drop the stale static half and predict future frames accurately.
        frames = list(range(30))
        values = [100.0 if i < 15 else 100.0 + 8.0 * (i - 15) for i in frames]
        res_adapt = motion_studio.extrapolate_tracking_series(
            frames, values, count_extra=2, direction="end", adaptive_window=True
        )
        res_full = motion_studio.extrapolate_tracking_series(
            frames, values, count_extra=2, direction="end", adaptive_window=False
        )
        self.assertLess(res_adapt["window_used_samples"], len(frames))
        self.assertIn(res_adapt["confidence"], ("HIGH", "LOW", "VERY_LOW"))
        pred_adapt = res_adapt["extrapolated_values"][0]
        pred_full = res_full["extrapolated_values"][0]
        # True linear continuation at frame 30 is 100 + 8 * 15 = 220.0.
        self.assertLess(abs(pred_adapt - 220.0), abs(pred_full - 220.0))


if __name__ == '__main__':
    unittest.main()
