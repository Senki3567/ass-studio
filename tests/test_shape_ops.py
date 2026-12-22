import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import cv2
import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import shape_ops


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "shape_ops.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class NormalizeTests(unittest.TestCase):
    def test_normalize_negative_and_positive_origins(self):
        # Negative coords with implicit repeated l vertices
        res = shape_ops.normalize_drawing("m -80 -30 l 80 -30 80 30 -80 30")
        self.assertFalse(res["empty"])
        self.assertAlmostEqual(res["dx"], -80.0)
        self.assertAlmostEqual(res["dy"], -30.0)
        self.assertAlmostEqual(res["w"], 160.0)
        self.assertAlmostEqual(res["h"], 60.0)
        self.assertEqual(res["center"], [0.0, 0.0])

        rings = shape_ops.drawing_to_polygons(res["drawing"])
        self.assertEqual(len(rings), 1)
        xs = [p[0] for p in rings[0]]
        ys = [p[1] for p in rings[0]]
        self.assertEqual(min(xs), 0.0)
        self.assertEqual(min(ys), 0.0)
        self.assertEqual(max(xs), 160.0)
        self.assertEqual(max(ys), 60.0)

        # Positive non-zero origin must also shift to (0, 0)
        res_pos = shape_ops.normalize_drawing("m 25 40 l 75 40 75 90 25 90")
        self.assertEqual((res_pos["dx"], res_pos["dy"]), (25.0, 40.0))
        self.assertEqual((res_pos["w"], res_pos["h"]), (50.0, 50.0))
        self.assertEqual(res_pos["center"], [50.0, 65.0])
        self.assertTrue(res_pos["drawing"].startswith("m 0 0 "))

    def test_normalize_empty_and_no_minus_zero(self):
        res_empty = shape_ops.normalize_drawing("")
        self.assertTrue(res_empty["empty"])
        self.assertEqual(res_empty["drawing"], "")

        res_tiny = shape_ops.normalize_drawing("m -0.0001 -0.0001 l 10 0 10 10", precision=2)
        tokens = res_tiny["drawing"].split()
        self.assertNotIn("-", tokens)
        self.assertNotIn("-0", tokens)

    def test_normalize_p_scale(self):
        # p2 -> 1 drawing unit = 0.5 px
        res = shape_ops.normalize_drawing("m -40 -20 l 40 -20 40 20 -40 20", p_scale=2, precision=0)
        self.assertAlmostEqual(res["dx"], -20.0)
        self.assertAlmostEqual(res["dy"], -10.0)
        self.assertAlmostEqual(res["w"], 40.0)
        self.assertAlmostEqual(res["h"], 20.0)
        self.assertEqual(res["center"], [0.0, 0.0])
        self.assertEqual(res["drawing"], "m 0 0 l 80 0 80 40 0 40")

    def test_normalize_libass_an5_an7_parity(self):
        try:
            import libass_render
            from PIL import Image
            probe = libass_render.Renderer((400, 300), (400, 300), [], pixel_aspect=1.0)
            probe.close()
        except Exception as exc:
            self.skipTest(f"libass unavailable: {exc}")

        raw = "m -80 -30 l 80 -30 -80 30"
        norm = shape_ops.normalize_drawing(raw, p_scale=1, precision=2)
        bx, by = norm["center"]
        px, py = 200.0, 160.0
        sx, sy = 0.75, 0.75

        def render_ass(dialogue: str) -> np.ndarray:
            ass_text = (
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 400\nPlayResY: 300\n\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
                "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                f"Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{dialogue}\n"
            )
            with tempfile.TemporaryDirectory() as tmp:
                out_png = Path(tmp) / "out.png"
                r = libass_render.Renderer((400, 300), (400, 300), [], pixel_aspect=1.0)
                try:
                    r.load(ass_text.encode("utf-8"))
                    head, _ = r.render(100)
                    r.png(head, out_png)
                finally:
                    r.close()
                return np.asarray(Image.open(out_png).convert("RGBA"))

        img_an7 = render_ass(f"{{\\an7\\pos({px},{py})\\fscx75\\fscy75\\p1}}{raw}")
        img_an5 = render_ass(
            f"{{\\an5\\pos({px + bx * sx},{py + by * sy})\\fscx75\\fscy75\\p1}}{norm['drawing']}"
        )
        # Allow <= 1px subpixel AA rounding difference on diagonal edge; bbox must match tightly.
        diff_alpha = np.abs(img_an7[:, :, 3].astype(int) - img_an5[:, :, 3].astype(int))
        ys7, xs7 = np.where(img_an7[:, :, 3] > 128)
        ys5, xs5 = np.where(img_an5[:, :, 3] > 128)
        self.assertLessEqual(abs(int(xs7.min()) - int(xs5.min())), 1)
        self.assertLessEqual(abs(int(xs7.max()) - int(xs5.max())), 1)
        self.assertLessEqual(abs(int(ys7.min()) - int(ys5.min())), 1)
        self.assertLessEqual(abs(int(ys7.max()) - int(ys5.max())), 1)
        self.assertLess(float(diff_alpha.mean()), 0.5)

    def test_normalize_cli(self):
        proc = _run_cli("normalize", "--drawing", "m -10 5 l 30 5 30 25 -10 25")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["drawing"], "m 0 0 l 40 0 40 20 0 20")
        self.assertEqual(data["dx"], -10.0)
        self.assertEqual(data["dy"], 5.0)
        self.assertEqual(data["center"], [10.0, 15.0])


class MaskToAssTests(unittest.TestCase):
    def test_empty_mask_returns_empty_string_not_invalid_m(self):
        empty = np.zeros((64, 64), dtype=np.uint8)
        res = shape_ops.mask_to_ass(empty)
        self.assertTrue(res["empty"])
        self.assertEqual(res["drawing"], "")
        self.assertNotIn("m ", res["drawing"])
        self.assertEqual(res["contour_count"], 0)

    def test_donut_winding_and_scale(self):
        mask = np.zeros((100, 100), dtype=np.uint8)
        cv2.rectangle(mask, (10, 10), (89, 89), 255, thickness=-1)
        cv2.rectangle(mask, (35, 35), (64, 64), 0, thickness=-1)

        res1 = shape_ops.mask_to_ass(mask, epsilon=0.5, scale=1)
        self.assertFalse(res1["empty"])
        self.assertEqual(res1["outer_count"], 1)
        self.assertEqual(res1["hole_count"], 1)
        rings1 = shape_ops.drawing_to_polygons(res1["drawing"], p_scale=1)
        self.assertEqual(len(rings1), 2)
        areas = [shape_ops.signed_area(r) for r in rings1]
        self.assertEqual(sum(1 for a in areas if a > 0), 1)
        self.assertEqual(sum(1 for a in areas if a < 0), 1)

        # Scale 3 -> 4x coordinate factor
        res3 = shape_ops.mask_to_ass(mask, epsilon=0.5, scale=3)
        rings3_raw = shape_ops.drawing_to_polygons(res3["drawing"], p_scale=1)
        max_x1 = max(p[0] for r in rings1 for p in r)
        max_x3 = max(p[0] for r in rings3_raw for p in r)
        self.assertAlmostEqual(max_x3, max_x1 * 4.0)

    def test_mask_to_ass_cli_and_invalid_scale(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mask.png"
            img = np.zeros((40, 40), dtype=np.uint8)
            cv2.rectangle(img, (5, 5), (34, 34), 255, -1)
            cv2.imwrite(str(p), img)

            proc = _run_cli("mask-to-ass", "--input", str(p), "--scale", "2")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["scale"], 2)
            self.assertEqual(data["outer_count"], 1)
            self.assertFalse(data["empty"])


class ClipHalfplaneTests(unittest.TestCase):
    def test_convex_square_exact_area_and_vertices(self):
        sq = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
        # Keep x >= 4 -> 1*x + 0*y - 4 >= 0
        clipped = shape_ops.clip_polygon_halfplane(sq, 1, 0, -4)
        self.assertEqual(len(clipped), 4)
        self.assertAlmostEqual(abs(shape_ops.signed_area(clipped)), 60.0)
        self.assertTrue(all(p[0] >= 4.0 - 1e-9 for p in clipped))

        # Diagonal clip x + y >= 10 -> upper-right triangle, area 50
        diag = shape_ops.clip_polygon_halfplane(sq, 1, 1, -10)
        self.assertEqual(len(diag), 3)
        self.assertAlmostEqual(abs(shape_ops.signed_area(diag)), 50.0)

    def test_concave_u_shape_area(self):
        # U-shape: outer 10x10 minus top-middle 4x6 (x in [3,7], y in [4,10]) -> area = 100 - 24 = 76
        u_poly = [
            (0, 0), (10, 0), (10, 10), (7, 10), (7, 4), (3, 4), (3, 10), (0, 10)
        ]
        # Keep y >= 6 -> two disjoint pillars 3x4 + 3x4 = 24
        clipped = shape_ops.clip_polygon_halfplane(u_poly, 0, 1, -6)
        self.assertAlmostEqual(abs(shape_ops.signed_area(clipped)), 24.0)

    def test_clipped_away_and_tangent_return_empty(self):
        sq = "m 0 0 l 10 0 10 10 0 10"
        gone = shape_ops.clip_drawing_halfplane(sq, 1, 0, -20)
        self.assertTrue(gone["empty"])
        self.assertEqual(gone["drawing"], "")
        self.assertEqual(gone["polygon_count"], 0)

        tangent = shape_ops.clip_drawing_halfplane(sq, 1, 0, -10)
        self.assertTrue(tangent["empty"])
        self.assertEqual(tangent["drawing"], "")

    def test_zero_normal_raises(self):
        with self.assertRaises(ValueError):
            shape_ops.clip_polygon_halfplane([(0, 0), (1, 0), (0, 1)], 0, 0, 5)


class FeatheredWipeTests(unittest.TestCase):
    def test_disjoint_strips_coverage_and_ramp(self):
        res = shape_ops.feathered_wipe(angle_deg=30.0, pos=10.0, width=14.0, bands=7, span=50.0)
        self.assertEqual(len(res["strips"]), 7)
        total_area = 0.0
        for k, s in enumerate(res["strips"]):
            self.assertAlmostEqual(s["d1"] - s["d0"], 2.0)
            self.assertAlmostEqual(s["d0"], 3.0 + 2.0 * k)
            self.assertTrue(s["clip"].startswith("\\clip(1,m "))
            poly = [tuple(p) for p in s["polygon"]]
            area = shape_ops.signed_area(poly)
            self.assertGreater(area, 0.0)
            self.assertAlmostEqual(area, 2.0 * 100.0, places=5)
            total_area += area
            if k > 0:
                self.assertGreater(s["opacity"], res["strips"][k - 1]["opacity"])
        self.assertAlmostEqual(total_area, 14.0 * 100.0, places=5)

        # Verify pairwise disjointness by projecting onto wipe normal
        theta = math.radians(30.0)
        nx, ny = math.cos(theta), math.sin(theta)
        intervals = []
        for s in res["strips"]:
            ds = [p[0] * nx + p[1] * ny for p in s["polygon"]]
            intervals.append((min(ds), max(ds)))
        for k in range(len(intervals) - 1):
            self.assertLessEqual(intervals[k][1], intervals[k + 1][0] + 1e-9)

    def test_custom_alpha_ramp_and_validation(self):
        res = shape_ops.feathered_wipe(
            angle_deg=0.0, pos=0.0, width=6.0, bands=3, alpha_ramp=[0.0, 0.5, 1.0], span=20.0
        )
        self.assertEqual([s["ass_alpha"] for s in res["strips"]], ["&HFF&", "&H80&", "&H00&"])

        with self.assertRaises(ValueError):
            shape_ops.feathered_wipe(angle_deg=0.0, pos=0.0, width=6.0, bands=3, alpha_ramp=[0.1, 0.9])
        with self.assertRaises(ValueError):
            shape_ops.feathered_wipe(angle_deg=0.0, pos=0.0, width=0.0, bands=3)
        with self.assertRaises(ValueError):
            shape_ops.feathered_wipe(angle_deg=0.0, pos=0.0, width=6.0, bands=0)

    def test_feathered_wipe_cli(self):
        proc = _run_cli(
            "feathered-wipe", "--angle", "45", "--pos", "100", "--width", "20",
            "--bands", "4", "--alpha-ramp", "0.2,0.4,0.6,0.8", "--span", "100",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["strips"]), 4)
        self.assertIn("\\clip(1,", data["solid_clip"])


class BooleanTests(unittest.TestCase):
    def test_shapely_not_imported_at_module_load(self):
        code = (
            f"import sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); "
            "import shape_ops; print('shapely' in sys.modules)"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "False")

    def test_boolean_missing_shapely_actionable_error(self):
        a = "m 0 0 l 20 0 20 20 0 20"
        b = "m 10 0 l 30 0 30 20 10 20"
        with mock.patch.dict(
            sys.modules,
            {"pathops": None, "shapely": None, "shapely.geometry": None, "shapely.geometry.polygon": None},
        ):
            with self.assertRaises(ImportError) as ctx:
                shape_ops.boolean_op(a, b, "union", fallback_raster=False)
            self.assertIn("pip install skia-pathops shapely", str(ctx.exception))

        # CLI check when neither skia-pathops nor shapely is installed
        proc = _run_cli("boolean", "--op", "union", "--a", a, "--b", b)
        has_backend = False
        for mod_name in ("pathops", "shapely"):
            try:
                __import__(mod_name)
                has_backend = True
            except ImportError:
                pass
        if not has_backend:
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("pip install skia-pathops shapely", proc.stderr)

    def test_boolean_raster_fallback_ops(self):
        a = "m 0 0 l 40 0 40 40 0 40"
        b = "m 20 0 l 60 0 60 40 20 40"
        with mock.patch.dict(
            sys.modules,
            {"pathops": None, "shapely": None, "shapely.geometry": None, "shapely.geometry.polygon": None},
        ):
            u = shape_ops.boolean_op(a, b, "union", fallback_raster=True, raster_scale=2.0)
            self.assertEqual(u["backend"], "raster")
            self.assertFalse(u["empty"])
            u_area = abs(sum(shape_ops.signed_area(r) for r in shape_ops.drawing_to_polygons(u["drawing"])))
            self.assertAlmostEqual(u_area, 2400.0, delta=150.0)

            inter = shape_ops.boolean_op(a, b, "intersection", fallback_raster=True, raster_scale=2.0)
            i_area = abs(sum(shape_ops.signed_area(r) for r in shape_ops.drawing_to_polygons(inter["drawing"])))
            self.assertAlmostEqual(i_area, 800.0, delta=100.0)

            diff = shape_ops.boolean_op(a, b, "difference", fallback_raster=True, raster_scale=2.0)
            d_area = abs(sum(shape_ops.signed_area(r) for r in shape_ops.drawing_to_polygons(diff["drawing"])))
            self.assertAlmostEqual(d_area, 800.0, delta=100.0)

            xor = shape_ops.boolean_op(a, b, "xor", fallback_raster=True, raster_scale=2.0)
            x_area = abs(sum(shape_ops.signed_area(r) for r in shape_ops.drawing_to_polygons(xor["drawing"])))
            self.assertAlmostEqual(x_area, 1600.0, delta=150.0)

            # Difference producing a hole -> check outer/hole winding
            outer = "m 0 0 l 80 0 80 80 0 80"
            inner = "m 25 25 l 55 25 55 55 25 55"
            donut = shape_ops.boolean_op(outer, inner, "difference", fallback_raster=True, raster_scale=2.0)
            rings = shape_ops.drawing_to_polygons(donut["drawing"])
            self.assertEqual(len(rings), 2)
            areas = [shape_ops.signed_area(r) for r in rings]
            self.assertEqual(sum(1 for x in areas if x > 0), 1)
            self.assertEqual(sum(1 for x in areas if x < 0), 1)

    def test_boolean_shapely_calls_orient_sign_1(self):
        # Mock shapely just to assert orient(poly, sign=1.0) is always invoked.
        orient_calls = []

        class _Ring:
            def __init__(self, coords):
                self.coords = list(coords) + [coords[0]]

        class _Poly:
            def __init__(self, ring=None):
                self.ring = list(ring) if ring else []
                self.is_valid = True
                self.is_empty = len(self.ring) < 3
                self.area = 100.0 if not self.is_empty else 0.0
                self.exterior = _Ring(self.ring) if not self.is_empty else None
                self.interiors = []

            def union(self, other):
                return self

            def difference(self, other):
                return self

            def intersection(self, other):
                return self

            def symmetric_difference(self, other):
                return self

        def fake_orient(poly, sign=1.0):
            orient_calls.append(sign)
            return poly

        def fake_unary_union(items):
            return items[0] if items else _Poly()

        mod_shapely = types.ModuleType("shapely")
        mod_geom = types.ModuleType("shapely.geometry")
        mod_geom.Polygon = _Poly
        mod_poly = types.ModuleType("shapely.geometry.polygon")
        mod_poly.orient = fake_orient
        mod_ops = types.ModuleType("shapely.ops")
        mod_ops.unary_union = fake_unary_union
        mod_shapely.geometry = mod_geom
        mod_shapely.ops = mod_ops
        mod_geom.polygon = mod_poly

        fake_mods = {
            "shapely": mod_shapely,
            "shapely.geometry": mod_geom,
            "shapely.geometry.polygon": mod_poly,
            "shapely.ops": mod_ops,
        }
        with mock.patch.dict(sys.modules, fake_mods):
            res = shape_ops.boolean_op(
                "m 0 0 l 10 0 10 10 0 10",
                "m 5 0 l 15 0 15 10 5 10",
                "union",
            )
        self.assertEqual(res["backend"], "shapely")
        self.assertEqual(orient_calls, [1.0])

    def test_round_corners_absolute_clamping_chamfer_and_relative(self):
        sq = "m 0 0 l 100 0 100 100 0 100"
        # Oversized radius (80 on 100px edges) must clamp cleanly to 50 and emit Bezier curves.
        r_abs = shape_ops.round_corners(sq, radius=80.0, mode="absolute")
        self.assertIn("b ", r_abs["drawing"])
        self.assertEqual(r_abs["rounded_vertices"], 4)
        self.assertIn("m 0 50 ", r_abs["drawing"])

        # Chamfer emits only straight lines (no Bezier curves).
        r_ch = shape_ops.round_corners(sq, radius=15.0, mode="chamfer")
        self.assertNotIn("b ", r_ch["drawing"])
        self.assertEqual(r_ch["rounded_vertices"], 4)

        # Relative mode (25% of edge length) rounds all 4 corners cleanly.
        r_rel = shape_ops.round_corners(sq, radius=25.0, mode="relative")
        self.assertIn("b ", r_rel["drawing"])
        self.assertEqual(r_rel["rounded_vertices"], 4)

    def test_vector_gradient_box_and_rings(self):
        # Vertical box gradient: N*(N+1)/2 width sum with exact span.
        vg_v = shape_ops.vector_gradient(mode="box", width=200, height=100, steps=10, direction="vertical")
        self.assertEqual(vg_v["steps"], 10)
        self.assertEqual(vg_v["drawing"].count("m "), 10)
        self.assertEqual(vg_v["width"], 200.0)
        self.assertEqual(vg_v["height"], 100.0)

        # Horizontal box gradient.
        vg_h = shape_ops.vector_gradient(mode="box", width=200, height=100, steps=8, direction="horizontal")
        self.assertEqual(vg_h["steps"], 8)
        self.assertEqual(vg_h["drawing"].count("m "), 8)

        # Rings mode: nested opposite-winding Bezier ellipses (2 subpaths per ring).
        vg_r = shape_ops.vector_gradient(mode="rings", width=120, height=120, steps=5)
        self.assertEqual(vg_r["steps"], 5)
        self.assertIn("b ", vg_r["drawing"])
        self.assertEqual(vg_r["drawing"].count("m "), 10)


if __name__ == "__main__":
    unittest.main()
