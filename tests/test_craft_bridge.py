import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from craft_bridge import parse_svg_path_advanced, quad_to_cubic


class TestCraftBridge(unittest.TestCase):
    def test_svg_path_parsing_and_clip_format_has_single_m(self):
        svg = 'M 10 20 L 30 40 Z'
        ass_str = parse_svg_path_advanced(svg)
        self.assertEqual(ass_str, 'm 10 20 l 30 40 c')

        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', svg, '--format', 'clip'],
            capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), r'\clip(m 10 20 l 30 40 c)')
        self.assertNotIn('m m', proc.stdout)

    def test_quad_to_cubic(self):
        c1, c2, p2 = quad_to_cubic((0.0, 0.0), (15.0, 30.0), (30.0, 0.0))
        self.assertAlmostEqual(c1[0], 10.0, places=4)
        self.assertAlmostEqual(c1[1], 20.0, places=4)
        self.assertAlmostEqual(c2[0], 20.0, places=4)
        self.assertAlmostEqual(c2[1], 20.0, places=4)
        self.assertEqual(p2, (30.0, 0.0))

    def test_keyframes_to_ass_never_emits_pos_inside_t(self):
        with tempfile.TemporaryDirectory() as td:
            kf_path = Path(td) / 'kf.json'
            kf_data = [
                {"time": 0.0, "x": 100.0, "y": 200.0, "rot": 0.0, "scale_x": 100.0, "scale_y": 100.0, "opacity": 100.0},
                {"time": 0.5, "x": 150.0, "y": 250.0, "rot": 15.0, "scale_x": 120.0, "scale_y": 120.0, "opacity": 50.0},
                {"time": 1.0, "x": 200.0, "y": 300.0, "rot": 30.0, "scale_x": 100.0, "scale_y": 100.0, "opacity": 100.0},
            ]
            kf_path.write_text(json.dumps(kf_data), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'keyframes-to-ass', str(kf_path), '--mode', 't', '--text', 'SIGN'],
                capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0)
            out = proc.stdout.strip()
            self.assertIn(r'\move(100.00,200.00,200.00,300.00,0,1000)', out)
            self.assertNotIn(r'\t(0,500,\pos', out)
            self.assertIn(r'\t(0,500,\frz15.00\fscx120.0\fscy120.0\alpha&H80&)', out)

    def test_svg_to_ass_layered_polygon_coalesce_and_silhouette(self):
        svg_xml = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">'
            '<polygon points="10,10 60,10 60,60 10,60" fill="#e63946"/>'
            '<path d="M 60 10 L 110 10 L 110 60 L 60 60 Z" fill="#e53a47"/>'
            '<polygon points="300,10 350,10 350,60 300,60" fill="#e63946"/>'
            '</svg>'
        )
        with tempfile.TemporaryDirectory() as td:
            svg_p = Path(td) / 'sample3d.svg'
            out_local = Path(td) / 'local.ass'
            out_global = Path(td) / 'global.ass'
            svg_p.write_text(svg_xml, encoding='utf-8')

            # Local spatial coalescing merges the 2 adjacent facets (10..110) but keeps distant (300..350) separate
            p_loc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', str(svg_p),
                 '--mode', 'layered', '--coalesce', 'local', '--delta-e', '0.02', '--max-gap', '80',
                 '--seam-bord', '0.35', '--black-floor', '24,28,44', '--white-floor', '242,224,198',
                 '--emit-silhouette', '--out', str(out_local), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_loc.returncode, 0, p_loc.stderr)
            meta_loc = json.loads(p_loc.stdout)
            self.assertEqual(meta_loc['raw_shape_count'], 3)
            self.assertEqual(meta_loc['event_count'], 2)
            self.assertTrue(meta_loc['has_silhouette'])
            txt_loc = out_local.read_text(encoding='utf-8')
            self.assertIn(r'\bord0.35', txt_loc)
            self.assertIn('union_silhouette', txt_loc)

            # Global coalescing merges all 3 same-color facets into 1 event
            p_glob = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', str(svg_p),
                 '--mode', 'layered', '--coalesce', 'global', '--out', str(out_global), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_glob.returncode, 0, p_glob.stderr)
            meta_glob = json.loads(p_glob.stdout)
            self.assertEqual(meta_glob['event_count'], 1)

    def test_sdf_matcap_render_and_floor_clamp(self):
        font_cand = Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf')
        if not font_cand.exists():
            self.skipTest('DejaVuSans-Bold.ttf not available')
        with tempfile.TemporaryDirectory() as td:
            out_ass = Path(td) / 'chrome.ass'
            clamped_ass = Path(td) / 'chrome_clamped.ass'
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'sdf_matcap.py'), 'render',
                 '--text', '2026', '--font', str(font_cand), '--font-size', '90',
                 '--matcap', 'chrome', '--layers', '6', '--out', str(out_ass), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            meta = json.loads(proc.stdout)
            self.assertEqual(meta['status'], 'OK')
            self.assertGreaterEqual(meta['event_count'], 4)
            self.assertTrue(meta['has_silhouette'])

            proc_fc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'sdf_matcap.py'), 'floor-clamp',
                 str(out_ass), '--black-floor', '24,28,44', '--white-floor', '242,224,198',
                 '--out', str(clamped_ass), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_fc.returncode, 0, proc_fc.stderr)
            meta_fc = json.loads(proc_fc.stdout)
            self.assertGreater(meta_fc['changed_tags'], 0)

    def test_check_reports_photocraft_and_gateway(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'check', '--compact'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        for key in ('VectorCraft', 'EffectCraft', 'PhotoCraft', 'ArtCraftGateway'):
            self.assertIn(key, data)

    def test_mask_to_ass_alpha_and_luma_and_force_guard(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as td:
            alpha_png = Path(td) / 'occ_alpha.png'
            luma_png = Path(td) / 'occ_luma.png'
            out_txt = Path(td) / 'occ.iclip.txt'

            # RGBA mask with 40x30 opaque rect + 2x2 noise speck (dropped by min-area=12)
            im = Image.new('RGBA', (100, 80), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.rectangle([20, 15, 59, 44], fill=(255, 255, 255, 255))
            d.rectangle([2, 2, 3, 3], fill=(255, 255, 255, 255))
            im.save(alpha_png)

            p1 = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'mask-to-ass', str(alpha_png),
                 '--min-area', '12', '--offset-x', '100', '--offset-y', '50', '--out', str(out_txt), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            meta = json.loads(p1.stdout)
            self.assertEqual(meta['status'], 'OK')
            self.assertEqual(meta['channel_used'], 'alpha')
            self.assertEqual(meta['loop_count'], 1)
            txt = out_txt.read_text(encoding='utf-8').strip()
            self.assertTrue(txt.startswith(r'\iclip(m '))
            self.assertIn('120 65', txt)

            # Overwrite guard without --force must fail
            p_no_force = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'mask-to-ass', str(alpha_png),
                 '--out', str(out_txt)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_no_force.returncode, 0)

            # Overwrite with --force succeeds
            p_force = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'mask-to-ass', str(alpha_png),
                 '--format', 'clip', '--out', str(out_txt), '--force', '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_force.returncode, 0, p_force.stderr)
            self.assertTrue(out_txt.read_text(encoding='utf-8').strip().startswith(r'\clip(m '))

            # Grayscale luma mask with --invert
            im_l = Image.new('L', (60, 60), 255)
            ImageDraw.Draw(im_l).rectangle([10, 10, 39, 39], fill=0)
            im_l.save(luma_png)
            p_luma = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'mask-to-ass', str(luma_png),
                 '--channel', 'luma', '--invert', '--format', 'raw'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_luma.returncode, 0, p_luma.stderr)
            self.assertTrue(p_luma.stdout.strip().startswith('m '))

    def test_extract_masks_bezier_and_dedupe(self):
        with tempfile.TemporaryDirectory() as td:
            masks_json = Path(td) / 'masks.json'
            out_ass = Path(td) / 'occ.ass'
            shape_a = {
                "vertices": [[100.0, 100.0], [200.0, 100.0], [200.0, 200.0]],
                "inTangents": [[0.0, 0.0], [-20.0, 0.0], [0.0, 0.0]],
                "outTangents": [[20.0, 0.0], [0.0, 0.0], [0.0, 0.0]],
                "closed": True,
            }
            shape_a_jitter = {
                "vertices": [[100.2, 100.1], [200.1, 100.0], [200.0, 200.2]],
                "inTangents": [[0.0, 0.0], [-20.0, 0.0], [0.0, 0.0]],
                "outTangents": [[20.0, 0.0], [0.0, 0.0], [0.0, 0.0]],
                "closed": True,
            }
            shape_b = {
                "vertices": [[140.0, 100.0], [240.0, 100.0], [240.0, 200.0]],
                "inTangents": [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0]],
                "outTangents": [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0]],
                "closed": True,
            }
            samples = [
                {"time": 0.0, "masks": [shape_a]},
                {"time": 0.04, "masks": [shape_a_jitter]},
                {"time": 0.08, "masks": [shape_b]},
            ]
            masks_json.write_text(json.dumps(samples), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'extract-masks',
                 '--masks-json', str(masks_json), '--dedupe-tol', '0.5',
                 '--format', 'iclip', '--out', str(out_ass), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            meta = json.loads(proc.stdout)
            self.assertEqual(meta['raw_frames'], 3)
            self.assertEqual(meta['deduped_spans'], 2)
            ass_txt = out_ass.read_text(encoding='utf-8')
            self.assertIn(r'\iclip(m 100 100 b 120 100 180 100 200 100', ass_txt)

    def test_extract_cornerpin_to_ass3d(self):
        with tempfile.TemporaryDirectory() as td:
            pins_json = Path(td) / 'pins.json'
            out_ass = Path(td) / 'track3d.ass'
            samples = [
                {"time": 0.0, "tl": [100, 100], "tr": [300, 100], "br": [320, 220], "bl": [90, 210]},
                {"time": 0.04, "tl": [104, 102], "tr": [304, 102], "br": [324, 222], "bl": [94, 212]},
            ]
            pins_json.write_text(json.dumps(samples), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'extract-cornerpin',
                 '--pins-json', str(pins_json), '--ref-size', '200', '100',
                 '--text', 'SIGN', '--out', str(out_ass), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            meta = json.loads(proc.stdout)
            self.assertEqual(meta['frame_count'], 2)
            ass_txt = out_ass.read_text(encoding='utf-8')
            self.assertIn(r'\org(', ass_txt)
            self.assertIn(r'\frx', ass_txt)
            self.assertIn('SIGN', ass_txt)

    def test_extract_audio_kfx_beat_peaks_and_fbf(self):
        with tempfile.TemporaryDirectory() as td:
            aud_json = Path(td) / 'audio.json'
            out_t = Path(td) / 'beat_t.ass'
            out_fbf = Path(td) / 'beat_fbf.ass'
            samples = [
                {"time": 0.0, "value": 1.0},
                {"time": 0.2, "value": 2.0},
                {"time": 0.5, "value": 10.0},
                {"time": 0.7, "value": 2.0},
                {"time": 1.0, "value": 9.5},
                {"time": 1.2, "value": 1.0},
            ]
            aud_json.write_text(json.dumps(samples), encoding='utf-8')
            p_t = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'extract-audio-kfx',
                 '--audio-json', str(aud_json), '--mode', 't', '--target', 'both',
                 '--threshold', '0.7', '--out', str(out_t), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_t.returncode, 0, p_t.stderr)
            meta_t = json.loads(p_t.stdout)
            self.assertEqual(meta_t['peak_count'], 2)
            self.assertIn(r'\t(', out_t.read_text(encoding='utf-8'))

            p_fbf = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'extract-audio-kfx',
                 '--audio-json', str(aud_json), '--mode', 'fbf', '--target', 'scale',
                 '--out', str(out_fbf), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_fbf.returncode, 0, p_fbf.stderr)
            meta_fbf = json.loads(p_fbf.stdout)
            self.assertEqual(meta_fbf['event_count'], 6)

    def test_svg_to_ass_stdin_batch_and_raster_budget(self):
        svg_xml = '<svg xmlns="http://www.w3.org/2000/svg"><rect x="10" y="10" width="50" height="40" fill="#ff0000"/></svg>'
        p_stdin = subprocess.run(
            [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', '-', '--mode', 'layered'],
            input=svg_xml, capture_output=True, text=True, check=False,
        )
        self.assertEqual(p_stdin.returncode, 0, p_stdin.stderr)
        self.assertIn('Dialogue:', p_stdin.stdout)

        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / 'svgs'
            out_dir = Path(td) / 'ass_out'
            in_dir.mkdir()
            (in_dir / 'ep01.svg').write_text(svg_xml, encoding='utf-8')
            (in_dir / 'ep02.svg').write_text(svg_xml, encoding='utf-8')
            p_batch = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass',
                 '--batch-dir', str(in_dir), '--mode', 'layered', '--out', str(out_dir), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_batch.returncode, 0, p_batch.stderr)
            meta = json.loads(p_batch.stdout)
            self.assertEqual(meta['file_count'], 2)
            self.assertTrue((out_dir / 'ep01.ass').is_file())
            self.assertTrue((out_dir / 'ep02.ass').is_file())

    def test_font_assist_recipes_and_mcp_dispatch(self):
        p_rec = subprocess.run(
            [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'recipe', 'list', '--compact'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p_rec.returncode, 0, p_rec.stderr)
        rec_data = json.loads(p_rec.stdout)
        self.assertGreaterEqual(len(rec_data['recipes']), 8)

        import ass_studio_mcp
        mcp_out = json.loads(ass_studio_mcp.dispatch_ass_motion(action='craft_recipe', subcmd='occlusion_roto'))
        self.assertEqual(mcp_out['status'], 'OK')
        self.assertEqual(mcp_out['task'], 'occlusion_roto')

        font_cand = Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf')
        if font_cand.exists():
            p_fa = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'font-assist', str(font_cand), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_fa.returncode, 0, p_fa.stderr)
            fa_data = json.loads(p_fa.stdout)
            self.assertEqual(fa_data['vi_required'], 134)
            self.assertIn('vectorcraft_tier2_workflow', fa_data)

    def test_audit_regressions_single_out_defs_layer_index_and_sdf_validation(self):
        from craft_bridge import _js_resolve_layer, convert_svg_to_layered_ass, extract_union_silhouette_drawing

        # 1. ExtendScript layer resolution handles both 1-based numeric index and named layer
        js_num = _js_resolve_layer("2")
        self.assertIn('comp.layer("2")', js_num)
        self.assertIn('comp.layer(2)', js_num)
        js_named = _js_resolve_layer("Sign Layer")
        self.assertIn('comp.layer("Sign Layer")', js_named)
        self.assertNotIn('comp.layer(1)', js_named)

        # 2. Layered SVG ignores <defs>, <clipPath>, <mask>
        svg_defs = (
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<defs><path id="d1" d="M 0 0 L 50 0 L 50 50 Z" fill="#00ff00"/></defs>'
            '<clipPath id="c1"><rect x="0" y="0" width="50" height="50" fill="#0000ff"/></clipPath>'
            '<mask id="m1"><rect x="0" y="0" width="50" height="50" fill="#ffffff"/></mask>'
            '<rect x="10" y="10" width="20" height="20" fill="#ff0000"/>'
            '</svg>'
        )
        res_defs = convert_svg_to_layered_ass(svg_defs)
        self.assertEqual(res_defs['raw_shape_count'], 1)

        # 3. Silhouette extraction caps huge bbox without OOM
        huge_shapes = [
            {"drawing": "m 0 0 l 200 0 l 200 200 l 0 200 c", "bbox": (0.0, 0.0, 200.0, 200.0)},
            {"drawing": "m 20000 20000 l 20200 20000 l 20200 20200 l 20000 20200 c", "bbox": (20000.0, 20000.0, 20200.0, 20200.0)},
        ]
        sil = extract_union_silhouette_drawing(huge_shapes)
        self.assertTrue(sil.startswith('m '))

        with tempfile.TemporaryDirectory() as td:
            # 4. svg-to-ass --mode single honors --out and --force
            svg_p = Path(td) / 'one.svg'
            out_p = Path(td) / 'one.ass'
            svg_p.write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 L 10 10 Z" fill="#ff0000"/></svg>', encoding='utf-8')
            p1 = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', str(svg_p),
                 '--format', 'dialogue', '--out', str(out_p), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue(out_p.is_file())
            self.assertIn('[Events]', out_p.read_text(encoding='utf-8'))
            p_guard = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', str(svg_p),
                 '--out', str(out_p)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_guard.returncode, 0)

            # 5. Missing input / malformed XML returns clean exit 1 without traceback
            p_empty = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', '--mode', 'layered'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_empty.returncode, 1)
            self.assertNotIn('Traceback', p_empty.stderr)

            bad_svg = Path(td) / 'bad.svg'
            bad_svg.write_text('<svg><unclosed', encoding='utf-8')
            p_bad = subprocess.run(
                [sys.executable, str(SCRIPTS / 'craft_bridge.py'), 'svg-to-ass', str(bad_svg), '--mode', 'layered'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_bad.returncode, 1)
            self.assertNotIn('Traceback', p_bad.stderr)

            # 6. sdf_matcap rejects unknown preset and floor-clamp only edits inside {...}
            p_bad_mc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'sdf_matcap.py'), 'render',
                 '--text', 'A', '--font', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                 '--matcap', 'nonexistent_preset', '--out', str(Path(td) / 'x.ass')],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_bad_mc.returncode, 1)
            self.assertIn('Unknown matcap preset', p_bad_mc.stderr)

            in_ass = Path(td) / 'in.ass'
            out_fc = Path(td) / 'fc.ass'
            in_ass.write_text(
                '[Events]\n'
                'Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\\1c&H000000&\\4c&HFFFFFF}Literal \\1c&H000000&\n',
                encoding='utf-8',
            )
            p_fc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'sdf_matcap.py'), 'floor-clamp',
                 str(in_ass), '--black-floor', '16,20,32', '--white-floor', '240,235,230',
                 '--out', str(out_fc), '--compact'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_fc.returncode, 0, p_fc.stderr)
            meta_fc = json.loads(p_fc.stdout)
            self.assertEqual(meta_fc['changed_tags'], 2)
            fc_txt = out_fc.read_text(encoding='utf-8')
            self.assertIn(r'\1c&H201410&', fc_txt)
            self.assertIn(r'\4c&HE6EBF0', fc_txt)
            self.assertIn(r'Literal \1c&H000000&', fc_txt)


if __name__ == '__main__':
    unittest.main()
