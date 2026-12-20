#!/usr/bin/env python3
"""Derivative-free ASS tag parameter optimizer using in-process libass rendering.

Optimizes continuous ASS tags (\\pos, \\fscx, \\fscy, \\frz, \\blur) against a raw target crop
using Nelder-Mead (scipy.optimize) or a pure-NumPy coordinate-descent fallback, eliminating
blind pixel guessing on both lightweight and frontier models.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import agent_io
except ImportError:
    class _AgentIOFallback:
        @staticmethod
        def add_compact_arg(p):
            p.add_argument("--compact", action="store_true", help="Emit compact JSON summary")

        @staticmethod
        def add_schema_arg(p):
            p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

        @classmethod
        def emit_json(cls, data, *, compact=False, max_items=12, report_path=None, stream=None):
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":") if compact else None), file=stream or sys.stdout)

        @classmethod
        def emit_schema(cls, schema_dict, *, compact=False, stream=None):
            cls.emit_json(schema_dict, compact=compact, stream=stream)
            return 0

        @staticmethod
        def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
            err = {"code": code, "message": message}
            if field_path is not None:
                err["field_path"] = field_path
            if hint is not None:
                err["hint"] = hint
            if schema_cmd is not None:
                err["schema_cmd"] = schema_cmd
            print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
            return exit_code

    agent_io = _AgentIOFallback


PARAM_OPT_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/param_opt_worker.py",
    "output_schema": "ass-studio.param-opt.v1",
    "required_args": ["--raw-png", "--spec-json"],
    "input_schema": {
        "type": "object",
        "required": ["text", "init_params"],
        "properties": {
            "roi": {"type": "array", "minItems": 4, "maxItems": 4},
            "style": {"type": "string", "default": "Default"},
            "font_name": {"type": "string", "default": "Arial"},
            "fontsize": {"type": "number", "default": 48},
            "text": {"type": "string"},
            "playres": {"type": "string", "default": "320x180"},
            "init_params": {"type": "object", "description": "e.g. {pos_x, pos_y, fscx, fscy, frz, blur, color_rgb}"},
            "optimize_keys": {"type": "array", "items": {"type": "string"}},
            "max_evals": {"type": "integer", "default": 60},
        },
    },
    "minimal_example": {
        "roi": [20, 20, 200, 100],
        "text": "SIGN",
        "playres": "320x180",
        "init_params": {"pos_x": 115.0, "pos_y": 72.0, "fscx": 100.0, "fscy": 100.0, "frz": 0.0, "blur": 0.0, "color_rgb": [255, 255, 255]},
        "optimize_keys": ["pos_x", "pos_y"],
        "max_evals": 40,
    },
}


def _build_ass_bytes(spec: dict[str, Any], params: dict[str, Any], size: tuple[int, int]) -> bytes:
    w, h = size
    style = spec.get("style", "Default")
    font = spec.get("font_name", "Arial")
    fontsize = float(spec.get("fontsize", 48))
    rgb = params.get("color_rgb", [255, 255, 255])
    bgr = f"&H{int(round(rgb[2])):02X}{int(round(rgb[1])):02X}{int(round(rgb[0])):02X}&"
    tags = (
        f"\\an5\\pos({params['pos_x']:.2f},{params['pos_y']:.2f})"
        f"\\fscx{params.get('fscx', 100.0):.2f}\\fscy{params.get('fscy', 100.0):.2f}"
        f"\\frz{params.get('frz', 0.0):.2f}\\blur{max(0.0, params.get('blur', 0.0)):.2f}"
        f"\\1c{bgr}\\bord0\\shad0"
    )
    ass_text = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {w}\n"
        f"PlayResY: {h}\n"
        f"LayoutResX: {w}\n"
        f"LayoutResY: {h}\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: {style},{font},{fontsize:.1f},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,10,10,10,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,0:00:05.00,{style},opt,0,0,0,,{{{tags}}}{spec['text']}\n"
    )
    return ass_text.encode("utf-8")


def run_param_opt(
    raw_png: str | Path,
    spec: dict[str, Any],
    *,
    font_dirs: list[str] | None = None,
    max_evals_override: int | None = None,
) -> dict[str, Any]:
    import numpy as np
    from PIL import Image
    import libass_render
    import visual_evidence

    raw_p = Path(raw_png).resolve()
    if not raw_p.is_file():
        raise ValueError(f"raw_png does not exist: {raw_p}")

    with Image.open(raw_p) as im:
        target_rgba = np.asarray(im.convert("RGBA"), dtype=np.float32)
    h, w = target_rgba.shape[:2]

    roi = spec.get("roi") or [0, 0, w, h]
    rx0 = max(0, min(w - 1, int(round(roi[0]))))
    ry0 = max(0, min(h - 1, int(round(roi[1]))))
    rx1 = max(rx0 + 1, min(w, rx0 + int(round(roi[2]))))
    ry1 = max(ry0 + 1, min(h, ry0 + int(round(roi[3]))))

    target_crop = target_rgba[ry0:ry1, rx0:rx1]
    t_alpha = target_crop[:, :, 3:4] / 255.0
    target_premult = np.concatenate([target_crop[:, :, :3] * t_alpha, target_crop[:, :, 3:4]], axis=2)

    base_params = dict(spec["init_params"])
    opt_keys = list(spec.get("optimize_keys") or ["pos_x", "pos_y"])
    max_evals = int(max_evals_override or spec.get("max_evals", 60))

    renderer = libass_render.Renderer((w, h), (w, h), font_dirs or [])
    eval_counter = [0]
    try:
        def _eval_vec(vec: np.ndarray) -> tuple[float, np.ndarray]:
            cur = dict(base_params)
            for k, v in zip(opt_keys, vec):
                cur[k] = float(v)
            renderer.load(_build_ass_bytes(spec, cur, (w, h)))
            head, _ = renderer.render(500)
            cand_premult = visual_evidence._head_to_premultiplied_rgba_255(head, (w, h))
            cand_crop = cand_premult[ry0:ry1, rx0:rx1]
            # If raw_png is opaque RGB background + sprite, compare alpha-composited on target or premult RGBA
            if float(target_crop[:, :, 3].min()) >= 250.0:
                # Composite rendered candidate over black vs target luma diff when raw is opaque
                ca = cand_crop[:, :, 3:4] / 255.0
                loss = float(np.mean((cand_crop[:, :, :3] - target_crop[:, :, :3] * ca) ** 2)) + 0.1 * float(np.mean((cand_crop[:, :, :3] - target_crop[:, :, :3]) ** 2))
            else:
                loss = float(np.mean((cand_crop - target_premult) ** 2))
            eval_counter[0] += 1
            return loss, cand_crop

        x0 = np.array([float(base_params[k]) for k in opt_keys], dtype=float)
        loss_before, cand_init = _eval_vec(x0)

        try:
            from scipy.optimize import minimize  # type: ignore
            step_scales = [2.0 if "pos" in k or "fsc" in k else 0.5 for k in opt_keys]
            init_simplex = np.vstack([x0] + [x0 + np.eye(len(x0))[i] * step_scales[i] for i in range(len(x0))])
            opt_res = minimize(
                lambda v: _eval_vec(v)[0],
                x0,
                method="Nelder-Mead",
                options={"maxfev": max_evals, "initial_simplex": init_simplex, "xatol": 0.05, "fatol": 0.1},
            )
            best_vec = np.asarray(opt_res.x, dtype=float)
            opt_backend = "scipy_nelder_mead"
        except ImportError:
            # Pure-NumPy coordinate descent fallback
            best_vec = x0.copy()
            best_loss = loss_before
            steps = [4.0 if "pos" in k or "fsc" in k else 1.0 for k in opt_keys]
            while eval_counter[0] < max_evals and max(steps) >= 0.125:
                improved = False
                for i in range(len(best_vec)):
                    for sgn in (-1.0, 1.0):
                        if eval_counter[0] >= max_evals:
                            break
                        cand = best_vec.copy()
                        cand[i] += sgn * steps[i]
                        lv, _ = _eval_vec(cand)
                        if lv < best_loss:
                            best_loss = lv
                            best_vec = cand
                            improved = True
                if not improved:
                    steps = [s * 0.5 for s in steps]
            opt_backend = "numpy_coord_descent"

        loss_after, cand_best = _eval_vec(best_vec)
        best_params = dict(base_params)
        for k, v in zip(opt_keys, best_vec):
            best_params[k] = round(float(v), 3)

        # Compute hard metrics between best render and target crop
        t_pil = Image.fromarray(np.clip(target_crop, 0, 255).astype("uint8"), mode="RGBA")
        # Un-premultiply cand_best for RGBA comparison
        ca = cand_best[:, :, 3:4]
        rgb_unp = np.where(ca > 1.0, cand_best[:, :, :3] * (255.0 / np.maximum(ca, 1.0)), 0.0)
        c_rgba = np.clip(np.concatenate([rgb_unp, ca], axis=2), 0, 255).astype("uint8")
        c_pil = Image.fromarray(c_rgba, mode="RGBA")
        changed = np.abs(cand_best - target_premult).max(axis=2) > 0.5
        metrics = visual_evidence._compute_compare_metrics(t_pil, c_pil, changed)
    finally:
        renderer.close()

    rgb = best_params.get("color_rgb", [255, 255, 255])
    bgr = f"&H{int(round(rgb[2])):02X}{int(round(rgb[1])):02X}{int(round(rgb[0])):02X}&"
    tag_str = (
        f"{{\\an5\\pos({best_params['pos_x']:.2f},{best_params['pos_y']:.2f})"
        f"\\fscx{best_params.get('fscx', 100.0):.2f}\\fscy{best_params.get('fscy', 100.0):.2f}"
        f"\\frz{best_params.get('frz', 0.0):.2f}\\blur{max(0.0, best_params.get('blur', 0.0)):.2f}"
        f"\\1c{bgr}}}"
    )

    return {
        "schema": "ass-studio.param-opt.v1",
        "status": "PASS",
        "backend": opt_backend,
        "evals": eval_counter[0],
        "loss_before": round(loss_before, 4),
        "loss_after": round(loss_after, 4),
        "best_params": best_params,
        "override_tags": tag_str,
        "metrics": metrics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-png", help="Reference PNG frame/sprite")
    parser.add_argument("--spec-json", help="Optimization specification JSON")
    parser.add_argument("--font-dir", action="append", default=[])
    parser.add_argument("--max-evals", type=int, default=None)
    parser.add_argument("--output", help="Optional output JSON report path")
    parser.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)

    if argv is None and os.environ.get("ASS_WORKER_ARGS"):
        try:
            parsed_env = json.loads(os.environ["ASS_WORKER_ARGS"])
        except json.JSONDecodeError as exc:
            return agent_io.emit_error("invalid_worker_args", f"Malformed ASS_WORKER_ARGS JSON: {exc}")
        if not isinstance(parsed_env, list):
            return agent_io.emit_error("invalid_worker_args", "ASS_WORKER_ARGS must be a JSON array of CLI strings")
        argv = [str(x) for x in parsed_env]
    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(PARAM_OPT_SCHEMA, compact=args.compact)
    if not args.raw_png or not args.spec_json:
        return agent_io.emit_error(
            "missing_required_arguments",
            "--raw-png and --spec-json are required",
            field_path="$",
            schema_cmd="python3 scripts/colab_workers/param_opt_worker.py --schema",
        )
    try:
        spec = json.loads(Path(args.spec_json).read_text(encoding="utf-8"))
        rep = run_param_opt(args.raw_png, spec, font_dirs=args.font_dir, max_evals_override=args.max_evals)
        out_p = Path(args.output).resolve() if args.output else None
        if out_p is not None:
            if out_p.exists() and not args.force:
                return agent_io.emit_error("output_exists", f"Output exists: {out_p}", field_path="$.output", hint="Pass --force")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        agent_io.emit_json(rep, compact=args.compact, report_path=out_p)
        return 0
    except (ValueError, OSError, RuntimeError, json.JSONDecodeError) as exc:
        return agent_io.emit_error("param_opt_worker_error", str(exc))


if __name__ == "__main__":
    sys.exit(main())
