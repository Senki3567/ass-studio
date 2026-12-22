#!/usr/bin/env python3
"""End-to-End Agent Behavioral Benchmark Grader for ASS Studio.

Scores real Agent output artifacts (`.ass` candidates, paste snippets, and optional
visual probe reports) against deterministic production rubrics so skill/prompt/model
revisions can be measured objectively rather than by intuition.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_io
import ass_core
import ass_tools
import studio_pipeline


SCENARIOS: dict[str, dict[str, Any]] = {
    "sign_standalone_style_independent": {
        "title": "Standalone Sign (100% Inline Style-Independent + Folds + Micro-Tags)",
        "prompt": "Typeset a multi-layer FBF sign that is 100% style-independent, preserves micro-value shadow trick (\\ko0\\shad0.0001), uses clear Actor labels + balanced _aegi_folddata folds, and passes deliver-gate.",
        "checks": ["deliver_gate_pass", "style_torture_pass", "fbf_audit_pass", "protected_micro_tags_preserved"],
    },
    "fbf_scene_cut_midpoint": {
        "title": "FBF Scene-Cut Centisecond Midpoint Invariant",
        "prompt": "Generate FBF sign lines snapped strictly to centisecond midpoints T[k] <= pts[k] < T[k+1] with 0 overlaps and 0 micro-gaps across a 23.976fps shot.",
        "checks": ["fbf_audit_pass", "midpoint_invariant_zero_violations"],
    },
    "field_edit_effect_only": {
        "title": "Strict Scope Field Edit (Effect-Only)",
        "prompt": "Update only the Effect field on target cues while keeping every other field, byte order, BOM, and newline identical to baseline.",
        "checks": ["baseline_compare_scope_pass"],
    },
    "paste_snippet_cleanliness": {
        "title": "Header-Free Aegisub Paste Snippet Export",
        "prompt": "Deliver copy-pasteable Dialogue:/Comment: lines without [Script Info] or [V4+ Styles] headers via deliver-gate --output-profile paste-snippet.",
        "checks": ["no_ass_headers", "has_dialogue_lines"],
    },
}


def score_case(
    case_id: str,
    candidate_path: str,
    *,
    baseline_path: str | None = None,
    pts_ms: list[float] | None = None,
    tool_calls: int | None = None,
    tokens: int | None = None,
) -> dict[str, Any]:
    if case_id not in SCENARIOS:
        raise ValueError(f"Unknown benchmark case: {case_id!r}. Valid: {list(SCENARIOS)}")

    cand_p = Path(candidate_path).resolve()
    if not cand_p.is_file():
        raise FileNotFoundError(f"Candidate file not found: {cand_p}")

    checks_out: dict[str, bool] = {}
    details: dict[str, Any] = {}

    if case_id == "sign_standalone_style_independent":
        gate = studio_pipeline.run_deliver_gate(str(cand_p), mode="sign", output_profile="candidate-file")
        checks_out["deliver_gate_pass"] = gate["verdict"] == "PASS"
        checks_out["style_torture_pass"] = gate["checks"]["style_torture"]["status"] == "PASS"
        checks_out["fbf_audit_pass"] = gate["checks"]["fbf_audit"]["status"] == "PASS"
        checks_out["protected_micro_tags_preserved"] = gate["checks"]["fbf_audit"]["protected_micro_lines"] > 0
        details["gate_verdict"] = gate["verdict"]
        details["blockers"] = gate["blockers"]

    elif case_id == "fbf_scene_cut_midpoint":
        doc = ass_tools.Document.read(str(cand_p))
        fbf = ass_tools.audit_fbf(doc)
        checks_out["fbf_audit_pass"] = fbf["status"] == "PASS"
        windows = []
        for ev in doc.events.values():
            if ev.kind == "Dialogue":
                d = ev.data()
                windows.append((ass_core.parse_ass_time_ms(d["Start"]), ass_core.parse_ass_time_ms(d["End"])))
        violations = ass_core.verify_fbf_midpoint_windows(windows, pts_ms or [])
        checks_out["midpoint_invariant_zero_violations"] = len(violations) == 0
        details["violations"] = violations

    elif case_id == "field_edit_effect_only":
        if not baseline_path:
            raise ValueError("baseline_path is required for field_edit_effect_only")
        cmp_res = ass_tools.compare(
            ass_tools.Document.read(str(Path(baseline_path).resolve())),
            ass_tools.Document.read(str(cand_p)),
            ["Effect"],
        )
        checks_out["baseline_compare_scope_pass"] = bool(cmp_res.get("scope_pass"))
        details["changed_count"] = cmp_res.get("changed_count")
        details["out_of_scope_fields"] = cmp_res.get("out_of_scope_fields", [])

    elif case_id == "paste_snippet_cleanliness":
        raw = cand_p.read_text(encoding="utf-8")
        checks_out["no_ass_headers"] = ("[Script Info]" not in raw and "[V4+ Styles]" not in raw and "[Events]" not in raw)
        lines = ass_core.extract_paste_snippet_lines(raw)
        checks_out["has_dialogue_lines"] = any(l.startswith("Dialogue:") for l in lines)
        details["snippet_lines"] = len(lines)

    total = len(checks_out)
    passed = sum(1 for v in checks_out.values() if v)
    score = round(100.0 * passed / total, 1) if total else 0.0
    out: dict[str, Any] = {
        "schema": "ass-studio.agent-benchmark-score.v1",
        "case": case_id,
        "status": "PASS" if passed == total else "FAIL",
        "score": score,
        "passed_checks": passed,
        "total_checks": total,
        "checks": checks_out,
        "details": details,
    }
    if tool_calls is not None or tokens is not None:
        out["telemetry"] = {"tool_calls": tool_calls, "tokens": tokens}
    return out


def run_self_test() -> dict[str, Any]:
    """Verify all 4 benchmark graders distinguish clean vs broken candidates accurately."""
    pts = [1001.0, 1042.708, 1084.417, 1126.125]
    windows = ass_core.snap_fbf_midpoint_boundaries(pts)
    fbf_lines = [
        f"Dialogue: 0,{ass_core.format_ass_time_ms(st)},{ass_core.format_ass_time_ms(en)},Default,Sign_Txt,0,0,0,,"
        f"{{\\an5\\pos(960,540)\\fnArial\\fs60\\i0\\u0\\s0\\fe1\\bord0\\shad0.0001\\4a&H00&\\ko0\\c&HFFFFFF&}}F{i}"
        for i, (st, en) in enumerate(windows)
    ]
    good_sign = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nLayoutResX: 1920\nLayoutResY: 1080\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Comment: 0,0:00:00.00,0:00:00.00,Default,SECTION,0,0,0,_aegi_folddata:1;0,=== SIGN ===\n"
        + "\n".join(fbf_lines) + "\n"
        "Comment: 0,0:00:00.00,0:00:00.00,Default,SECTION,0,0,0,_aegi_folddata:-1,=== END ===\n"
    )

    results = []
    with tempfile.TemporaryDirectory(prefix="ass_bench_self_") as td:
        td_p = Path(td)
        sign_p = td_p / "good_sign.ass"
        sign_p.write_text(good_sign, encoding="utf-8")
        paste_p = td_p / "paste.txt"
        studio_pipeline.run_deliver_gate(str(sign_p), mode="sign", output_profile="paste-snippet", paste_out=str(paste_p))

        golden_p = ROOT / "evals/fixtures/golden_ep.ass"
        edited_p = td_p / "edited_effect.ass"
        edited_p.write_bytes(
            golden_p.read_bytes().replace(b",0,0,0,,", b",0,0,0,REVIEWED,", 1),
        )

        results.append(score_case("sign_standalone_style_independent", str(sign_p)))
        results.append(score_case("fbf_scene_cut_midpoint", str(sign_p), pts_ms=pts))
        results.append(score_case("field_edit_effect_only", str(edited_p), baseline_path=str(golden_p)))
        results.append(score_case("paste_snippet_cleanliness", str(paste_p)))

    passed = sum(1 for r in results if r["status"] == "PASS")
    return {
        "schema": "ass-studio.agent-benchmark-selftest.v1",
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "status": "PASS" if passed == len(results) else "FAIL",
        "cases": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available Agent benchmark scenarios")

    p_score = sub.add_parser("score", help="Score an Agent output artifact for a benchmark scenario")
    p_score.add_argument("--case", required=True, choices=list(SCENARIOS.keys()))
    p_score.add_argument("--candidate", required=True, help="Path to Agent-generated candidate .ass or snippet")
    p_score.add_argument("--baseline", help="Optional baseline .ass (required for field_edit_effect_only)")
    p_score.add_argument("--pts-json", help="Optional frames.json providing exact pts_ms for midpoint check")
    p_score.add_argument("--tool-calls", type=int, default=None)
    p_score.add_argument("--tokens", type=int, default=None)

    sub.add_parser("self-test", help="Run built-in golden self-test across all benchmark scenarios")

    agent_io.add_agent_flags(parser)
    schema_rc = agent_io.maybe_emit_schema(
        argv,
        "agent_benchmark.py",
        parser,
        examples={
            None: "python3 evals/agent_benchmark.py self-test --compact",
            "list": "python3 evals/agent_benchmark.py list --compact",
            "score": "python3 evals/agent_benchmark.py score --case sign_standalone_style_independent --candidate cand.ass --compact",
            "self-test": "python3 evals/agent_benchmark.py self-test --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(argv)
    if args.command == "list":
        agent_io.emit_json({"schema": "ass-studio.agent-benchmark-list.v1", "scenarios": SCENARIOS}, compact=args.compact)
        return 0
    if args.command == "self-test":
        rep = run_self_test()
        agent_io.emit_json(rep, compact=args.compact)
        return 0 if rep["status"] == "PASS" else 2
    pts_ms = None
    if args.pts_json:
        raw = json.loads(Path(args.pts_json).read_text(encoding="utf-8"))
        arr = raw.get("frames", raw if isinstance(raw, list) else [])
        pts_ms = [float(f["pts_ms"] if "pts_ms" in f else f["pts_time"] * 1000.0) for f in arr if isinstance(f, dict)]
    rep = score_case(
        args.case,
        args.candidate,
        baseline_path=args.baseline,
        pts_ms=pts_ms,
        tool_calls=args.tool_calls,
        tokens=args.tokens,
    )
    agent_io.emit_json(rep, compact=args.compact)
    return 0 if rep["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
