#!/usr/bin/env python3
"""Unit tests for P2 Colab cleanplate/mask worker and colab_bridge registration."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "scripts" / "colab_workers" / "cleanplate_mask_worker.py"
BRIDGE = ROOT / "scripts" / "colab_bridge.py"


class CleanplateMaskWorkerTests(unittest.TestCase):
    def test_schema_and_probe_zero_dep(self) -> None:
        r1 = subprocess.run(
            [sys.executable, str(WORKER), "--schema", "--compact"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        data = json.loads(r1.stdout)
        self.assertEqual(data["output_schema"], "ass-studio.cleanplate-mask.v1")

        with tempfile.TemporaryDirectory() as td:
            r2 = subprocess.run(
                [sys.executable, str(WORKER), "--probe", "--cache-dir", td, "--compact"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            probe = json.loads(r2.stdout)
            self.assertTrue(probe["ok"])
            self.assertIn("efficientsam_ti_int8", probe["models"])
            self.assertIn("lama_inpaint", probe["models"])
            self.assertFalse(probe["models"]["lama_inpaint"]["present"])

    def test_missing_models_returns_unknown_not_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            dummy_img = d / "frame.png"
            dummy_img.write_bytes(b"")
            res = subprocess.run(
                [
                    sys.executable, str(WORKER),
                    "--task", "both",
                    "--image", str(dummy_img),
                    "--out-dir", str(d / "out"),
                    "--cache-dir", str(d / "empty_cache"),
                    "--compact",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 3)
            out = json.loads(res.stdout)
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], "UNKNOWN")
            self.assertTrue(out["missing_models"])

    def test_colab_bridge_dry_run_cleanplate(self) -> None:
        res = subprocess.run(
            [
                sys.executable, str(BRIDGE), "run", "cleanplate",
                "--mode", "ephemeral", "--gpu", "T4", "--dry-run", "--compact",
                "--", "--task", "cleanplate", "--image", "f.png", "--mask", "m.png", "--out-dir", "out/",
            ],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["worker"], "cleanplate")


if __name__ == "__main__":
    unittest.main()
