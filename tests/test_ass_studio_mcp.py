#!/usr/bin/env python3
"""Tests for the unified 6-mega-tool MCP server (`scripts/ass_studio_mcp.py`)."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ass_studio_mcp  # noqa: E402


SAMPLE_ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,A,0,0,0,,Xin chào thế giới.
"""


class TestAssStudioMCP(unittest.TestCase):
    def test_cli_help_and_list_tools_without_mcp_dep(self):
        p_help = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_studio_mcp.py"), "--help"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("--list-tools", p_help.stdout)

        p_list = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "ass_studio_mcp.py"), "--list-tools", "--compact"],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(p_list.stdout)
        self.assertEqual(data["schema"], "ass-studio.mcp-catalog.v1")
        self.assertEqual(set(data["tools"].keys()), {"ass_qc", "ass_edit", "ass_visual", "ass_motion", "ass_font", "ass_colab"})

    def test_all_six_dispatchers_and_error_handling(self):
        # 1. Invalid action returns structured error JSON
        bad = json.loads(ass_studio_mcp.dispatch_ass_qc("nonexistent_action"))
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "invalid_action")

        # 2. ass_qc probe_env + qc
        env_res = json.loads(ass_studio_mcp.dispatch_ass_qc("probe_env"))
        self.assertEqual(env_res["schema"], "ass-studio.environment.v1")

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ass_p = td_p / "ep.ass"
            ass_p.write_text(SAMPLE_ASS, encoding="utf-8")

            qc_res = json.loads(ass_studio_mcp.dispatch_ass_qc("qc", ass_path=str(ass_p), skip_overflow=True))
            self.assertEqual(qc_res["schema"], "ass-studio.pipeline-qc.v1")

            # 3. ass_edit inspect + organize_wrap E2E happy path
            ins_res = json.loads(ass_studio_mcp.dispatch_ass_edit("inspect", ass_path=str(ass_p)))
            self.assertIn("sha256", ins_res)

            wrapped_p = td_p / "wrapped.ass"
            wrap_ok = json.loads(ass_studio_mcp.dispatch_ass_edit(
                "organize_wrap",
                ass_path=str(ass_p),
                output_path=str(wrapped_p),
                group="03_SURFACE",
                title="Wrap Test",
                lines="12:12",
                collapsed=False,
            ))
            self.assertEqual(wrap_ok["schema"], "ass-studio.wrap-fold.v1")
            self.assertTrue(wrapped_p.is_file())
            self.assertIn("Wrap Test", wrapped_p.read_text(encoding="utf-8"))

            ser_res = json.loads(ass_studio_mcp.dispatch_ass_qc("series_qc", ass_files=[str(ass_p)], with_overflow=True))
            self.assertEqual(ser_res["schema"], "ass-studio.pipeline-series-qc.v1")

        # 4. ass_motion quad3d + surface_warp auto-ribbon schema
        quad_res = json.loads(ass_studio_mcp.dispatch_ass_motion("quad3d", quad=[100, 100, 300, 100, 320, 220, 90, 210]))
        if importlib.util.find_spec("numpy") is not None:
            self.assertIn("ass_tag_block", quad_res)
        else:
            self.assertFalse(quad_res["ok"])
            self.assertEqual(quad_res["error"]["code"], "motion_studio_error")

        ar_schema = json.loads(ass_studio_mcp.dispatch_ass_motion("surface_warp", subcmd="auto-ribbon", extra_args=["--schema"]))
        self.assertEqual(ar_schema["schema"], "ass-studio.cli-schema.v1")
        self.assertEqual(ar_schema["command"], "surface_warp.py auto-ribbon")

        cb_schema = json.loads(ass_studio_mcp.dispatch_ass_motion("craft_bridge", subcmd="svg-to-ass", extra_args=["--schema"]))
        self.assertEqual(cb_schema["schema"], "ass-studio.cli-schema.v1")
        self.assertEqual(cb_schema["command"], "craft_bridge.py svg-to-ass")

        cb_err = json.loads(ass_studio_mcp.dispatch_ass_motion("craft_bridge", subcmd="bogus"))
        self.assertFalse(cb_err["ok"])
        self.assertEqual(cb_err["error"]["code"], "missing_arg")

        wrap_err = json.loads(ass_studio_mcp.dispatch_ass_edit("organize_wrap"))
        self.assertFalse(wrap_err["ok"])
        self.assertEqual(wrap_err["error"]["code"], "missing_arg")

        # 5. ass_visual missing args returns structured error
        vis_err = json.loads(ass_studio_mcp.dispatch_ass_visual("compare"))
        self.assertFalse(vis_err["ok"])

        # 6. ass_font missing arg returns structured error
        fnt_err = json.loads(ass_studio_mcp.dispatch_ass_font("inspect"))
        self.assertFalse(fnt_err["ok"])

        # 7. ass_colab dry_run (never spawns real VM) + verify --compact never leaks after '--' into worker_args
        col_res = json.loads(ass_studio_mcp.dispatch_ass_colab("run_mesh_track", dry_run=True))
        self.assertTrue(col_res["dry_run"])
        self.assertEqual(col_res["worker"], "mesh-track")

        col_depth = json.loads(ass_studio_mcp.dispatch_ass_colab("run_depth_surface", dry_run=True))
        self.assertTrue(col_depth["dry_run"])
        self.assertEqual(col_depth["worker"], "depth-surface")

        col_curved = json.loads(ass_studio_mcp.dispatch_ass_colab("run_curved_text", dry_run=True))
        self.assertEqual(col_curved["schema"], "ass-studio.colab-run-plan.v1")
        self.assertEqual(col_curved["worker"], "curved-text")
        import colab_bridge
        expected_run_actions = {f"run_{w.replace('-', '_')}" for w in colab_bridge.WORKER_REGISTRY}
        mcp_colab_actions = set(ass_studio_mcp.TOOL_CATALOG["ass_colab"]["actions"])
        self.assertTrue(expected_run_actions.issubset(mcp_colab_actions))
        col_embed = json.loads(ass_studio_mcp.dispatch_ass_colab("run_embed", worker_args=["specimens.zip", "emb.npz"], dry_run=True, compact=True))
        self.assertTrue(col_embed["dry_run"])
        self.assertEqual(col_embed["forwarded_args"], ["specimens.zip", "emb.npz"])
        self.assertNotIn("--compact", col_embed["forwarded_args"])

        # 8. Colab workers must prioritize ASS_WORKER_ARGS over Colab IPython kernel sys.argv (-f kernel.json)
        import colab_embed_worker
        import colab_vector_worker
        with mock.patch.object(sys, "argv", ["colab_kernel_launcher.py", "-f", "/root/kernel.json"]), \
             mock.patch.dict("os.environ", {"ASS_WORKER_ARGS": json.dumps(["--help"])}):
            self.assertEqual(colab_embed_worker._resolve_argv(None), ["--help"])
            self.assertEqual(colab_embed_worker.main(None), 0)
            with self.assertRaises(SystemExit) as cm:
                colab_vector_worker.main(None)
            self.assertEqual(cm.exception.code, 0)

    def test_mcp_server_registration_when_mcp_installed(self):
        if importlib.util.find_spec("mcp") is None:
            self.skipTest("mcp package not installed in this Python; verified via `uv run --with mcp`")
        server = ass_studio_mcp.create_mcp_server()
        tools = asyncio.run(server.list_tools())
        names = [t.name for t in tools]
        self.assertEqual(names, ["ass_qc", "ass_edit", "ass_visual", "ass_motion", "ass_font", "ass_colab"])

        res = asyncio.run(server.call_tool("ass_qc", {"action": "probe_env"}))
        # FastMCP/MCPServer returns either content list or CallToolResult/tuple depending on mcp 1.x vs 2.x
        txt = ""
        if isinstance(res, tuple):
            blocks = res[0]
            txt = "".join(getattr(b, "text", "") for b in blocks)
        elif hasattr(res, "content"):
            txt = "".join(getattr(b, "text", "") for b in res.content)
        elif isinstance(res, list):
            txt = "".join(getattr(b, "text", "") for b in res)
        parsed = json.loads(txt)
        self.assertEqual(parsed["schema"], "ass-studio.environment.v1")


if __name__ == "__main__":
    unittest.main()
