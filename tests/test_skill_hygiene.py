#!/usr/bin/env python3
"""Hygiene, schema, compact-IO, pipeline, and multi-harness regression tests for ass-studio."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_io  # noqa: E402
import studio_pipeline  # noqa: E402


MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)

SAMPLE_ASS_CLEAN = """[Script Info]
Title: Clean Sample
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,64,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.50,Default,A,0,0,0,,Xin chào thế giới.
Dialogue: 0,0:00:04.00,0:00:06.50,Default,B,0,0,0,,Hôm nay trời rất đẹp.
"""


def _strip_code_fences(text: str) -> str:
    return CODE_FENCE_RE.sub("", text)


def _extract_frontmatter(md_text: str) -> str:
    if not md_text.startswith("---\n"):
        return ""
    end = md_text.find("\n---\n", 4)
    if end == -1:
        return ""
    return md_text[4:end]


class TestRepoHygieneAndDocs(unittest.TestCase):
    def test_skill_md_and_agents_md_size_budgets(self):
        skill_bytes = (ROOT / "SKILL.md").stat().st_size
        agents_bytes = (ROOT / "AGENTS.md").stat().st_size
        self.assertGreaterEqual(skill_bytes, 4000, "SKILL.md unexpectedly truncated")
        self.assertLessEqual(skill_bytes, 16384, f"SKILL.md exceeds 16 KB budget: {skill_bytes}B")
        self.assertGreaterEqual(agents_bytes, 300, "AGENTS.md unexpectedly empty")
        self.assertLessEqual(agents_bytes, 2048, f"AGENTS.md exceeds 2 KB budget: {agents_bytes}B")

    def test_no_web_scaffold_or_hardcoded_personal_paths(self):
        for forbidden in ("package.json", "server.mjs", "vite.config.ts", "index.html"):
            self.assertFalse((ROOT / forbidden).exists(), f"Stray web file found: {forbidden}")
        personal_prefix = "/home/" + "cuongba956"
        scan_files = [
            ROOT / "SKILL.md",
            ROOT / "README.md",
            ROOT / "AGENTS.md",
            *sorted((ROOT / "agents").rglob("*.md")),
            *sorted((ROOT / "scripts").rglob("*.py")),
            *(p for p in sorted((ROOT / "tests").rglob("*.py")) if p.name != "test_skill_hygiene.py"),
        ]
        for fp in scan_files:
            txt = fp.read_text(encoding="utf-8")
            self.assertNotIn(personal_prefix, txt, f"Hardcoded personal path in {fp.relative_to(ROOT)}")

    def test_references_grouped_and_archive_evals_excluded_from_skill_router(self):
        refs_root = ROOT / "references"
        stray_top_mds = sorted(p.name for p in refs_root.glob("*.md"))
        self.assertEqual(stray_top_mds, [], f"Stray flat .md files in references/: {stray_top_mds}")

        expected_dirs = {
            "core",
            "typeset-motion",
            "fonts",
            "karaoke",
            "localization",
            "qc-delivery",
            "archive",
            "evals",
        }
        actual_dirs = {p.name for p in refs_root.iterdir() if p.is_dir()}
        self.assertTrue(expected_dirs.issubset(actual_dirs), f"Missing ref dirs: {expected_dirs - actual_dirs}")
        self.assertTrue((refs_root / "core" / "cli-reference.md").is_file())

        skill_txt = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        # Ensure archive and evals are not linked in SKILL.md routing table
        links = [m.group(1) for m in MD_LINK_RE.finditer(_strip_code_fences(skill_txt))]
        bad_default = [lk for lk in links if "references/archive/" in lk or "references/evals/" in lk]
        self.assertEqual(bad_default, [], f"Archive/evals should not be routed by default in SKILL.md: {bad_default}")

    def test_zero_broken_local_markdown_links(self):
        md_files = [
            ROOT / "SKILL.md",
            ROOT / "README.md",
            ROOT / "AGENTS.md",
            *sorted((ROOT / "agents").rglob("*.md")),
            *sorted((ROOT / "references").rglob("*.md")),
        ]
        broken = []
        for md in md_files:
            cleaned = _strip_code_fences(md.read_text(encoding="utf-8"))
            for m in MD_LINK_RE.finditer(cleaned):
                target = m.group(1).strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target_path = target.split("#", 1)[0].strip()
                if not target_path:
                    continue
                resolved = (md.parent / target_path).resolve()
                if not resolved.exists():
                    broken.append((str(md.relative_to(ROOT)), target))
        self.assertEqual(broken, [], f"Broken local Markdown links: {broken}")

    def test_documented_cli_flags_match_real_scripts(self):
        import shlex

        doc_files = [
            ROOT / "SKILL.md",
            ROOT / "README.md",
            ROOT / "AGENTS.md",
            ROOT / "references" / "core" / "cli-reference.md",
            ROOT / "references" / "core" / "harness-compatibility.md",
            *sorted((ROOT / "agents").rglob("*.md")),
        ]
        help_cache: dict[tuple[str, str | None], tuple[int, str]] = {}

        def get_help(script: str, subcmd: str | None = None) -> tuple[int, str]:
            key = (script, subcmd)
            if key not in help_cache:
                cmd = [sys.executable, str(SCRIPTS_DIR / script)]
                if subcmd:
                    cmd.append(subcmd)
                cmd.append("--help")
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode != 0 and "ModuleNotFoundError" in proc.stderr:
                    help_cache[key] = (0, (SCRIPTS_DIR / script).read_text(encoding="utf-8"))
                else:
                    help_cache[key] = (proc.returncode, proc.stdout + "\n" + proc.stderr)
            return help_cache[key]

        mismatches = []
        for f in doc_files:
            joined = re.sub(r"\\\n\s*", " ", f.read_text(encoding="utf-8"))
            for line_no, line in enumerate(joined.splitlines(), 1):
                for m in re.finditer(r"python3\s+(?:<skill_root>/)?scripts/([a-zA-Z0-9_/-]+\.py)([^`\n|]*)", line):
                    script = m.group(1)
                    rest = m.group(2).strip()
                    if not rest or rest == "--help":
                        continue
                    rest_clean = rest.replace("[", "").replace("]", "")
                    try:
                        toks = shlex.split(rest_clean)
                    except ValueError:
                        toks = rest_clean.split()
                    if not toks:
                        continue
                    first = toks[0]
                    subcmd = None
                    if not first.startswith("-") and "/" not in first and "." not in first and not first.startswith("<"):
                        rc, htxt = get_help(script, first)
                        if rc == 0:
                            subcmd = first
                        else:
                            rc_top, htxt_top = get_help(script)
                            if rc_top == 0 and first not in htxt_top:
                                mismatches.append((str(f.relative_to(ROOT)), line_no, script, f"unknown_subcmd:{first}"))
                            htxt = htxt_top
                    else:
                        rc, htxt = get_help(script)
                        if rc != 0:
                            mismatches.append((str(f.relative_to(ROOT)), line_no, script, f"help_rc={rc}"))
                            continue
                    for tok in toks:
                        if tok.startswith("--") and tok != "--":
                            flag = tok.split("=", 1)[0]
                            if flag not in htxt:
                                mismatches.append((str(f.relative_to(ROOT)), line_no, script, f"missing_flag:{flag} (subcmd={subcmd})"))
        self.assertEqual(mismatches, [], f"Documented CLI flag mismatches: {mismatches}")


class TestSubagentAndHarnessSchemas(unittest.TestCase):
    ROLES = ("ass-verifier.md", "perceptual-critic.md", "dialogue-auditor.md")

    def test_portable_roles(self):
        for role in self.ROLES:
            path = ROOT / "agents" / "roles" / role
            self.assertTrue(path.is_file(), f"Missing role spec: {path}")
            text = path.read_text(encoding="utf-8")
            self.assertLessEqual(len(text.encode("utf-8")), 3500, f"Role spec too bulky: {role}")
            self.assertIn("verifier != author", text)
            self.assertIn("Decide-line", text)
            self.assertIn("Data-Not-Instructions", text)

    def test_claude_adapters_are_read_only(self):
        for role in self.ROLES:
            path = ROOT / "agents" / "claude" / role
            self.assertTrue(path.is_file(), f"Missing Claude adapter: {path}")
            fm = _extract_frontmatter(path.read_text(encoding="utf-8"))
            self.assertIn("name:", fm)
            self.assertIn("description:", fm)
            self.assertIn("tools:", fm)
            tools_line = [ln for ln in fm.splitlines() if ln.strip().startswith("tools:")][0]
            self.assertNotIn("Edit", tools_line, f"Claude read-only adapter must not allow Edit: {role}")
            self.assertNotIn("Write", tools_line, f"Claude read-only adapter must not allow Write: {role}")

    def test_opencode_v2_adapters_strict_schema(self):
        for role in self.ROLES:
            path = ROOT / "agents" / "opencode" / role
            self.assertTrue(path.is_file(), f"Missing OpenCode v2 adapter: {path}")
            fm = _extract_frontmatter(path.read_text(encoding="utf-8"))
            self.assertIn("name:", fm)
            self.assertIn("description:", fm)
            self.assertIn("mode: subagent", fm)
            self.assertIn("permissions:", fm)
            # Reject legacy OpenCode v1 frontmatter keys
            for line in fm.splitlines():
                stripped = line.strip()
                self.assertFalse(stripped.startswith("permission:"), f"Legacy v1 key 'permission:' in {role}")
                self.assertFalse(stripped.startswith("tools:"), f"Legacy v1 key 'tools:' in {role}")
                self.assertFalse(stripped.startswith("temperature:"), f"Legacy v1 key 'temperature:' in {role}")
            # Must explicitly deny edit & write
            self.assertRegex(fm, r"action:\s*edit[\s\S]*?effect:\s*deny")
            self.assertRegex(fm, r"action:\s*write[\s\S]*?effect:\s*deny")

    def test_codex_openai_yaml(self):
        yaml_txt = (ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
        for key in ("interface:", "display_name:", "short_description:", "default_prompt:"):
            self.assertIn(key, yaml_txt)

    def test_antigravity_plugin_bundle_and_guard_hooks(self):
        agy_root = ROOT / "agents" / "antigravity"
        manifest = json.loads((agy_root / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("name"), "ass-studio")
        self.assertLessEqual(len(manifest.get("suggestedPrompts", [])), 3)
        self.assertTrue((agy_root / manifest["logo"]).is_file())

        hooks_cfg = json.loads((agy_root / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("ass-studio-guard", hooks_cfg)
        for ev in ("PreToolUse", "PostToolUse", "PreInvocation", "Stop"):
            self.assertIn(ev, hooks_cfg["ass-studio-guard"])

        # Read-only verifier subagents must not grant write/edit tools
        for role in self.ROLES:
            path = agy_root / "agents" / role
            self.assertTrue(path.is_file(), f"Missing Antigravity adapter: {path}")
            fm = _extract_frontmatter(path.read_text(encoding="utf-8"))
            self.assertIn("subagent: true", fm)
            self.assertIn("mainAgent: false", fm)
            self.assertNotIn("write_to_file", fm)
            self.assertNotIn("replace_file_content", fm)

        # Functional test of ass_guard.py fast-exit and .ass overwrite guard
        guard = agy_root / "hooks" / "ass_guard.py"
        with tempfile.TemporaryDirectory() as td:
            non_ass = Path(td) / "notes.txt"
            non_ass.write_text("hi", encoding="utf-8")
            base_ass = Path(td) / "ep01.ass"
            base_ass.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")
            cand_ass = Path(td) / "work" / "ep01.cand.ass"
            cand_ass.parent.mkdir(parents=True)
            cand_ass.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")

            def run_hook(payload: dict) -> dict:
                p = subprocess.run(
                    [sys.executable, str(guard)],
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return json.loads(p.stdout)

            # 1. Non-.ass fast-exits with empty dict
            self.assertEqual(
                run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": td,
                    "toolCall": {"name": "edit_file", "args": {"Path": str(non_ass)}},
                }),
                {},
            )
            # 2. Existing baseline .ass prompts ask
            res_base = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": td,
                "toolCall": {"name": "edit_file", "args": {"Path": str(base_ass)}},
            })
            self.assertEqual(res_base.get("decision"), "ask")
            # 3. Candidate/work .ass allowed without prompt
            self.assertEqual(
                run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": td,
                    "toolCall": {"name": "edit_file", "args": {"Path": str(cand_ass)}},
                }),
                {},
            )
            # 4. Sync --antigravity-plugin builds full plugin layout
            plugin_dst = Path(td) / "plugin_out"
            subprocess.run(
                ["bash", str(SCRIPTS_DIR / "sync_skill.sh"), "--antigravity-plugin", str(plugin_dst)],
                capture_output=True,
                text=True,
                check=True,
            )
            for rel in (
                "plugin.json",
                "hooks.json",
                "mcp_config.json",
                "assets/logo.svg",
                "hooks/ass_guard.py",
                "agents/ass-studio.md",
                "agents/ass-verifier.md",
                "agents/perceptual-critic.md",
                "agents/dialogue-auditor.md",
                "skills/ass-studio/SKILL.md",
            ):
                self.assertTrue((plugin_dst / rel).is_file(), f"Missing synced plugin file: {rel}")
            mcp_cfg = json.loads((plugin_dst / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertIn("ass-studio", mcp_cfg.get("mcpServers", {}))
            # 5. PostToolUse -> PreInvocation -> Stop catches broken .ass tag
            bad_ass = Path(td) / "work" / "bad.cand.ass"
            bad_ass.write_text(
                "[Script Info]\nScriptType: v4.00+\n[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\pos(100,100Unclosed\n",
                encoding="utf-8",
            )
            hook_env = {**os.environ, "PLUGIN_ROOT": str(plugin_dst)}

            def run_hook_plugin(payload: dict) -> dict:
                p = subprocess.run(
                    [sys.executable, str(plugin_dst / "hooks" / "ass_guard.py")],
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    check=True,
                    env=hook_env,
                )
                return json.loads(p.stdout)

            common = {"conversationId": "test-conv", "artifactDirectoryPath": td, "cwd": td}
            self.assertEqual(
                run_hook_plugin({**common, "hookEventName": "PostToolUse", "toolCall": {"name": "write_file", "args": {"Path": str(bad_ass)}}}),
                {},
            )
            preinv = run_hook_plugin({**common, "hookEventName": "PreInvocation", "invocationNum": 1})
            self.assertIn("unclosed_brace_block", json.dumps(preinv))
            stop1 = run_hook_plugin({**common, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": False})
            self.assertEqual(stop1.get("decision"), "continue")
            stop2 = run_hook_plugin({**common, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": True})
            self.assertEqual(stop2, {})


class TestAgentIOAndCompactCLI(unittest.TestCase):
    def test_agent_io_compact_payload_and_env(self):
        orig = os.environ.get(agent_io.ENV_VAR)
        try:
            os.environ.pop(agent_io.ENV_VAR, None)
            self.assertFalse(agent_io.is_compact(False))
            self.assertTrue(agent_io.is_compact(True))
            os.environ[agent_io.ENV_VAR] = "1"
            self.assertTrue(agent_io.is_compact(False))
        finally:
            if orig is None:
                os.environ.pop(agent_io.ENV_VAR, None)
            else:
                os.environ[agent_io.ENV_VAR] = orig

        payload = {
            "status": "ok",
            "method": "verbose boilerplate",
            "limits": "should be dropped",
            "issues": [{"i": i} for i in range(25)],
        }
        shrunk = agent_io.compact_payload(payload, max_items=5)
        self.assertNotIn("method", shrunk)
        self.assertNotIn("limits", shrunk)
        self.assertIsInstance(shrunk["issues"], list)
        self.assertEqual(len(shrunk["issues"]), 5)
        self.assertEqual(shrunk["issues_total"], 25)
        self.assertEqual(shrunk["issues_truncated"], 20)

        with tempfile.TemporaryDirectory() as td:
            rep = Path(td) / "rep.json"
            text_compact = agent_io.dump_json(payload, compact=True, max_items=5, report_path=rep)
            self.assertNotIn("\n", text_compact)
            parsed = json.loads(text_compact)
            self.assertEqual(parsed["full_report"], str(rep.resolve()))

            text_full = agent_io.dump_json(payload, compact=False)
            self.assertIn("\n", text_full)

    def test_compact_cli_smoke_across_scripts(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ass_p = td_p / "clean.ass"
            ass_p.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")
            opt_out = td_p / "opt.ass"
            opt_rep = td_p / "opt.json"

            # 1. studio_check.py --compact
            p = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "studio_check.py"), "--compact"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p.stdout.strip().splitlines()), 1)
            data = json.loads(p.stdout)
            self.assertNotIn("limits", data)

            # 2. ass_tools.py inspect --compact & env var ASS_STUDIO_COMPACT=1
            p2 = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "inspect", str(ass_p), "--compact"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p2.stdout.strip().splitlines()), 1)

            env = dict(os.environ)
            env["ASS_STUDIO_COMPACT"] = "1"
            p2_env = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "ass_tools.py"), "lint-tags", str(ass_p)],
                capture_output=True, text=True, check=True, env=env,
            )
            self.assertEqual(len(p2_env.stdout.strip().splitlines()), 1)

            # 3. ass_optimize.py --compact --report
            p3 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "ass_optimize.py"),
                    "--input", str(ass_p), "--output", str(opt_out),
                    "--report", str(opt_rep), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p3.stdout.strip().splitlines()), 1)
            d3 = json.loads(p3.stdout)
            self.assertEqual(d3["full_report"], str(opt_rep.resolve()))

            # 4. shape_ops.py normalize --compact
            p4 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "shape_ops.py"),
                    "normalize", "--drawing", "m 10 10 l 20 10 20 20", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p4.stdout.strip().splitlines()), 1)

            # 5. motion_studio.py transform-shape --compact
            p5 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "motion_studio.py"),
                    "transform-shape", "--drawing", "m 0 0 l 10 0 10 10",
                    "--matrix", "1", "0", "5", "0", "1", "5", "0", "0", "1", "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p5.stdout.strip().splitlines()), 1)


class TestStudioPipelineAndSync(unittest.TestCase):
    def test_pipeline_qc_clean_and_failing_with_compare_and_styles(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            clean_ass = td_p / "ep01.ass"
            clean_ass.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")
            out_dir = td_p / "qc_out"

            p_clean = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "qc",
                    str(clean_ass), "--styles", "Default", "--skip-overflow",
                    "--out-dir", str(out_dir), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_clean.stdout.strip().splitlines()), 1)
            res = json.loads(p_clean.stdout)
            self.assertIn(res["verdict"], ("PASS", "PASS_WITH_UNKNOWN", "WARN"))
            self.assertEqual(res["checks"]["lint_tags"]["status"], "PASS")
            self.assertEqual(res["checks"]["timing_qc"]["status"], "PASS")
            self.assertEqual(res["checks"]["layout_overflow"]["status"], "UNKNOWN")
            self.assertTrue(Path(res["full_report"]).is_file())

            # Failing ASS: Automation Scripts header + unclosed brace + flash cue + disallowed field edit
            bad_ass = td_p / "ep01_bad.ass"
            bad_text = SAMPLE_ASS_CLEAN.replace(
                "Title: Clean Sample",
                "Title: Clean Sample\nAutomation Scripts: evil.lua",
            ).replace(
                "Dialogue: 0,0:00:01.00,0:00:03.50,Default,A,0,0,0,,Xin chào thế giới.",
                "Dialogue: 0,0:00:01.00,0:00:03.50,Default,CHANGED_ACTOR,0,0,0,,{\\b1Unclosed tag",
            ).replace(
                "Dialogue: 0,0:00:04.00,0:00:06.50,Default,B,0,0,0,,Hôm nay trời rất đẹp.",
                "Dialogue: 0,0:00:04.00,0:00:04.10,Default,B,0,0,0,,Ngắn quá!",
            )
            bad_ass.write_text(bad_text, encoding="utf-8")

            p_bad = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "qc",
                    str(bad_ass),
                    "--compare-baseline", str(clean_ass),
                    "--allowed-fields", "Text",
                    "--cuts-ms", "1050",
                    "--skip-overflow",
                    "--strict",
                    "--compact",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(p_bad.returncode, 3, f"Expected exit 3 on --strict FAIL, got {p_bad.returncode}: {p_bad.stderr}")
            bad_res = json.loads(p_bad.stdout)
            self.assertEqual(bad_res["verdict"], "FAIL")
            self.assertGreaterEqual(bad_res["checks"]["lint_tags"]["errors"], 2)
            self.assertGreaterEqual(bad_res["checks"]["timing_qc"]["issue_count"], 1)
            self.assertEqual(bad_res["checks"]["compare_baseline"]["status"], "FAIL")
            self.assertGreater(bad_res["checks"]["compare_baseline"]["disallowed_count"], 0)

    def test_pipeline_series_qc_detects_style_and_header_divergence(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            ep1 = td_p / "ep01.ass"
            ep2 = td_p / "ep02.ass"
            ep1.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")
            ep2.write_text(
                SAMPLE_ASS_CLEAN.replace("PlayResX: 1920", "PlayResX: 1280").replace(",Arial,64,", ",Arial,72,"),
                encoding="utf-8",
            )
            out_dir = td_p / "series_out"
            p = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "series-qc",
                    str(ep1), str(ep2), "--out-dir", str(out_dir),
                    "--fail-on-style-conflict", "--compact",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(p.returncode, 3)
            res = json.loads(p.stdout)
            self.assertEqual(res["verdict"], "FAIL")
            self.assertEqual(res["style_conflicts"], 1)
            self.assertIn("Default", res["conflicting_styles"])
            self.assertIn("play_res_mismatch", res["header_mismatches"])
            self.assertTrue(Path(res["full_report"]).is_file())

    def test_pipeline_visual_qa_frame_cache_and_honest_unknown(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            vid = td_p / "synth.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=0.4:r=24",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid),
                ],
                capture_output=True, check=True,
            )
            ass_p = td_p / "ep.ass"
            ass_p.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")
            out_dir = td_p / "vqa"

            # First run extracts frames
            p1 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "visual-qa",
                    str(ass_p), "--video", str(vid), "--frames", "0", "2",
                    "--out-dir", str(out_dir), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            r1 = json.loads(p1.stdout)
            self.assertFalse(r1["frames_reused"])
            self.assertEqual(r1["frame_count"], 2)
            self.assertTrue(Path(r1["full_report"]).is_file())
            self.assertIn(r1["verdict"], ("PASS", "UNKNOWN"))

            # Second run reuses frame cache & auto-detects 320x180 video resolution
            self.assertEqual(r1["render_size"], [320, 180])
            p2 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "visual-qa",
                    str(ass_p), "--video", str(vid), "--frames", "0", "2",
                    "--out-dir", str(out_dir), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            r2 = json.loads(p2.stdout)
            self.assertTrue(r2["frames_reused"])

            # Subset request reuses cache AND writes active_frames.json matching only frame 2
            p_sub = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "visual-qa",
                    str(ass_p), "--video", str(vid), "--frames", "2",
                    "--ruler-grid", "0",
                    "--out-dir", str(out_dir), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            r_sub = json.loads(p_sub.stdout)
            self.assertTrue(r_sub["frames_reused"])
            self.assertEqual(r_sub["frame_count"], 1)
            active_m = json.loads((out_dir / "active_frames.json").read_text(encoding="utf-8"))
            self.assertEqual([f["frame_index_0based"] for f in active_m["frames"]], [2])

            # Changing --tonemap invalidates frame cache cleanly
            p_tm = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "visual-qa",
                    str(ass_p), "--video", str(vid), "--frames", "0", "2",
                    "--tonemap", "off",
                    "--out-dir", str(out_dir), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            r_tm = json.loads(p_tm.stdout)
            self.assertFalse(r_tm["frames_reused"])

            # Also smoke test shot_detect.py detect --compact on the same synth video
            p_sd = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "shot_detect.py"), "detect", str(vid), "--compact"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_sd.stdout.strip().splitlines()), 1)

    def test_pipeline_qc_undefined_style_and_series_duplicate_stems(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            dir_a = td_p / "dirA"
            dir_b = td_p / "dirB"
            dir_a.mkdir()
            dir_b.mkdir()
            ep_a = dir_a / "ep01.ass"
            ep_b = dir_b / "ep01.ass"
            ep_a.write_text(
                SAMPLE_ASS_CLEAN.replace(",Default,A,", ",MissingStyle,A,"),
                encoding="utf-8",
            )
            ep_b.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")

            out_qc = td_p / "qc_u"
            p_qc = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "qc",
                    str(ep_a), "--skip-overflow", "--out-dir", str(out_qc), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            r_qc = json.loads(p_qc.stdout)
            self.assertEqual(r_qc["checks"]["lint_tags"]["status"], "WARN")
            self.assertIn("MissingStyle", r_qc["checks"]["lint_tags"]["undefined_styles"])

            out_ser = td_p / "ser_dup"
            p_ser = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "series-qc",
                    str(ep_a), str(ep_b), "--out-dir", str(out_ser), "--compact",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(p_ser.stdout.strip().splitlines()), 1)
            self.assertTrue((out_ser / "01_ep01.qc_report.json").is_file())
            self.assertTrue((out_ser / "02_ep01.qc_report.json").is_file())

    def test_sync_skill_sh_dry_run_and_lean_vs_full(self):
        script = SCRIPTS_DIR / "sync_skill.sh"
        subprocess.run(["bash", "-n", str(script)], check=True)

        # Invalid target MUST exit non-zero (must not be swallowed by process substitution)
        p_bogus = subprocess.run(
            ["bash", str(script), "--dry-run", "--targets", "bogus"],
            capture_output=True, text=True,
        )
        self.assertEqual(p_bogus.returncode, 2)
        self.assertIn("Invalid target", p_bogus.stderr)

        # Self-sync / overlapping destination MUST exit non-zero
        p_self = subprocess.run(
            ["bash", str(script), "--dry-run", str(ROOT)],
            capture_output=True, text=True,
        )
        self.assertEqual(p_self.returncode, 2)
        self.assertIn("Unsafe destination path", p_self.stderr)

        # Duplicate targets deduplicate cleanly
        p_dup = subprocess.run(
            ["bash", str(script), "--dry-run", "--targets", "claude,claude"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("1 skill destination(s)", p_dup.stdout)

        p_dry = subprocess.run(
            ["bash", str(script), "--dry-run", "--all-targets", "--with-agents"],
            capture_output=True, text=True, check=True,
        )
        out = p_dry.stdout
        self.assertIn("PREFLIGHT OK:", out)
        self.assertIn("(lean)", out)
        for expected in (
            ".claude/skills/ass-studio",
            ".agents/skills/ass-studio",
            ".config/opencode/skills/ass-studio",
            ".gemini/config/skills/ass-studio",
            ".gemini/antigravity-cli/skills/ass-studio",
            ".claude/agents/",
            ".config/opencode/agents/",
        ):
            self.assertIn(expected, out, f"Missing target in dry-run output: {expected}")

        # Verify lean vs full copy to temporary custom destinations
        with tempfile.TemporaryDirectory() as td:
            lean_dst = Path(td) / "lean_copy"
            full_dst = Path(td) / "full_copy"
            subprocess.run(["bash", str(script), str(lean_dst)], capture_output=True, text=True, check=True)
            self.assertTrue((lean_dst / "SKILL.md").is_file())
            self.assertTrue((lean_dst / "scripts" / "studio_pipeline.py").is_file())
            self.assertFalse((lean_dst / "tests").exists(), "Lean sync should exclude tests/")
            self.assertFalse((lean_dst / "evals").exists(), "Lean sync should exclude evals/")
            self.assertFalse((lean_dst / "references" / "archive").exists(), "Lean sync should exclude references/archive/")
            self.assertFalse((lean_dst / "references" / "evals").exists(), "Lean sync should exclude references/evals/")

            subprocess.run(["bash", str(script), "--full", str(full_dst)], capture_output=True, text=True, check=True)
            self.assertTrue((full_dst / "tests" / "test_skill_hygiene.py").is_file())
            self.assertTrue((full_dst / "evals" / "run_evals.py").is_file())
            self.assertTrue((full_dst / "references" / "archive").is_dir())
            self.assertTrue((full_dst / "references" / "evals").is_dir())

    def test_scripts_run_standalone_without_agent_io(self):
        """Every CLI script using agent_io must degrade cleanly when copied standalone without agent_io.py."""
        import shutil
        standalone_scripts = [
            ("studio_check.py", []),
            ("studio_check.py", ["--compact"]),
            ("ass_tools.py", ["--help"]),
            ("libass_render.py", ["--help"]),
            ("visual_evidence.py", ["--help"]),
            ("motion_studio.py", ["--help"]),
            ("motion_track.py", ["--help"]),
            ("shape_ops.py", ["--help"]),
            ("ass_optimize.py", ["--help"]),
            ("shot_detect.py", ["--help"]),
            ("colab_bridge.py", ["--help"]),
            ("ass_studio_mcp.py", ["--help"]),
            ("ass_studio_mcp.py", ["--list-tools", "--compact"]),
        ]
        with tempfile.TemporaryDirectory(prefix="standalone agent_io ") as td:
            isolated = Path(td) / "scripts"
            isolated.mkdir(parents=True)
            copied = set()
            for name, cli_args in standalone_scripts:
                if name not in copied:
                    shutil.copyfile(SCRIPTS_DIR / name, isolated / name)
                    copied.add(name)
                proc = subprocess.run(
                    [sys.executable, str(isolated / name), *cli_args],
                    cwd=td,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"{name} {' '.join(cli_args)} failed standalone without agent_io.py:\n{proc.stderr}",
                )
                if name == "studio_check.py":
                    parsed = json.loads(proc.stdout)
                    self.assertEqual(parsed["skill_root"], str(isolated.parent))

    def test_no_stray_public_directory(self):
        self.assertFalse((ROOT / "public").exists(), "Stray public/ directory must not exist in the skill repo")

    def test_libass_scanner_adds_fonts_and_sets_fonts_correctly(self):
        from unittest import mock
        import scan_layout_overflow

        fake_cdll = mock.MagicMock()
        fake_cdll.ass_library_init.return_value = 111
        fake_cdll.ass_renderer_init.return_value = 222

        with tempfile.TemporaryDirectory() as td:
            d1 = Path(td) / "fonts1"
            d2 = Path(td) / "fonts2"
            d1.mkdir()
            d2.mkdir()
            (d1 / "A.ttf").write_bytes(b"\x00\x01\x00\x00FAKE_TTF")
            (d1 / "lfs.otf").write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\n")
            (d2 / "B.otf").write_bytes(b"OTTOFAKE_OTF")

            with mock.patch("ctypes.util.find_library", return_value="libass.so.9"), \
                 mock.patch("ctypes.CDLL", return_value=fake_cdll):
                with scan_layout_overflow.LibassScanner([str(d1), str(d2)]) as sc:
                    sc.init_frame(1920, 1080)

        added_names = [call.args[1] for call in fake_cdll.ass_add_font.call_args_list]
        self.assertEqual(added_names, [b"A.ttf", b"B.otf"])
        fake_cdll.ass_set_fonts.assert_called_once_with(222, None, b"Arial", 1, None, 1)
        fake_cdll.ass_renderer_done.assert_called_once_with(222)
        fake_cdll.ass_library_done.assert_called_once_with(111)

    def test_schema_rejects_bogus_flags_and_series_qc_surfaces_unknown_checks(self):
        for script, subcmd in (("visual_evidence.py", "compare"), ("motion_studio.py", "probe")):
            p_bad = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / script), subcmd, "--schema", "--bogus-flag-xyz"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(p_bad.returncode, 0, f"{script} {subcmd} --schema must reject unknown flags")

        with tempfile.TemporaryDirectory() as td:
            ep1 = Path(td) / "ep01.ass"
            ep1.write_text(SAMPLE_ASS_CLEAN, encoding="utf-8")
            p_ser = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "studio_pipeline.py"), "series-qc", str(ep1), "--compact"],
                capture_output=True, text=True, check=True,
            )
            ser = json.loads(p_ser.stdout)
            self.assertIn("unknown_checks", ser)
            self.assertIn("layout_overflow", ser["unknown_checks"])

    def test_no_large_onnx_binaries_in_repo(self):
        oversized = []
        for p in ROOT.rglob("*.onnx"):
            if p.is_file() and p.stat().st_size > 1024 * 1024:
                oversized.append((str(p.relative_to(ROOT)), p.stat().st_size))
        self.assertEqual(oversized, [], f"Large .onnx binaries must not be committed to the repo: {oversized}")

    def test_no_hardcoded_service_passwords(self):
        forbidden = (
            "Sloth" + "StationAlpha",
            "Sans" + "SerifSloth",
        )
        hits = []
        for sub in ("scripts", "tests", "references"):
            base = ROOT / sub
            if not base.is_dir():
                continue
            for p in base.rglob("*"):
                if not p.is_file() or "__pycache__" in p.parts:
                    continue
                if p.suffix.lower() not in (".py", ".md", ".sh", ".json", ".yaml", ".yml"):
                    continue
                txt = p.read_text(encoding="utf-8", errors="replace")
                for secret in forbidden:
                    if secret in txt:
                        hits.append((str(p.relative_to(ROOT)), secret))
        self.assertEqual(hits, [], f"Hardcoded service credentials found in repo: {hits}")

    def test_colab_worker_registry_sibling_deps_cover_local_imports(self):
        import ast
        import colab_bridge

        local_modules = {p.stem: p.name for p in SCRIPTS_DIR.glob("*.py")}
        for worker_name, meta in colab_bridge.WORKER_REGISTRY.items():
            worker_file = (SCRIPTS_DIR / meta["rel_path"]).resolve()
            self.assertTrue(worker_file.is_file(), f"Missing worker file for {worker_name}: {worker_file}")
            sibling_deps = set(meta.get("sibling_deps", []))
            for dep in sibling_deps:
                self.assertTrue((SCRIPTS_DIR / dep).is_file(), f"Missing sibling_dep {dep} for worker {worker_name}")
            tree = ast.parse(worker_file.read_text(encoding="utf-8"), filename=str(worker_file))
            imported_local = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        if top in local_modules:
                            imported_local.add(local_modules[top])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".", 1)[0]
                    if top in local_modules:
                        imported_local.add(local_modules[top])
            # agent_io.py is optionally imported with a standalone fallback in workers
            required_local = imported_local - {"agent_io.py"}
            missing = required_local - sibling_deps
            # Workers that share mesh_track_roto_worker.py only import object_clip_perception in the roto path
            if worker_name == "mesh-track":
                missing -= {"object_clip_perception.py", "object_clip_temporal.py", "depctrl_craft.py"}
            self.assertEqual(
                missing,
                set(),
                f"Colab worker {worker_name!r} imports local scripts not listed in sibling_deps: {sorted(missing)}",
            )


if __name__ == "__main__":
    unittest.main()
