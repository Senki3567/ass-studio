import sys
from pathlib import Path
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from craft_bridge import parse_svg_path_advanced, quad_to_cubic

class TestCraftBridge(unittest.TestCase):
    def test_svg_path_parsing(self):
        svg = 'M 10 20 L 30 40 Z'
        ass_str = parse_svg_path_advanced(svg)
        self.assertIn('m 10 20', ass_str)
        self.assertIn('l 30 40', ass_str)

    def test_quad_to_cubic(self):
        # (x0, y0), (qx, qy), (x, y) -> returns c1, c2, p2
        c1, c2, p2 = quad_to_cubic((0.0, 0.0), (10.0, 20.0), (30.0, 40.0))
        self.assertEqual(len(c1), 2)
        self.assertEqual(len(c2), 2)
        self.assertEqual(p2, (30.0, 40.0))

if __name__ == '__main__':
    unittest.main()
