#!/usr/bin/env python3
r"""Deep Production Bridge between VectorCraft / EffectCraft and ASS Studio.

Provides subcommands:
  check              - Verify tool binaries, Snap confinement, and bridge status.
  svg-to-ass         - Parse SVG paths (supporting M, L, H, V, C, S, Q, T, Z) with
                       automatic quadratic-to-cubic degree elevation, coordinate scaling,
                       and formatting into ASS \p1 drawing or \clip(m...) tags.
  extract-keyframes  - Run ExtendScript in EffectCraft to sample high-precision layer
                       transformations (Position, Scale, Rotation, Opacity) at video PTS intervals.
  keyframes-to-ass   - Convert sampled keyframe stream into valid ASS tags (\move + multi-segment \t
                       for property interpolation, or cadence-locked FBF lines for curved paths).
  render-compare     - Render a reference frame from EffectCraft, render the ASS candidate
                       via libass_render.py, and generate visual difference metrics.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def get_snap_workdir(app_name):
    """Return a safe staging directory within Snap's writable sandbox."""
    home = Path.home()
    snap_dir = home / "snap" / app_name / "current" / "ass_studio_work"
    snap_dir.mkdir(parents=True, exist_ok=True)
    return snap_dir


def check_subcommand(args):
    """Verify tool binaries, Snap sandbox access, and CLI capabilities."""
    results = {}
    for name, bin_name, snap_app in [
        ("VectorCraft", "vectorcraft.cli", "vectorcraft"),
        ("EffectCraft", "effectcraft.cli", "effectcraft")
    ]:
        full_path = shutil.which(f"/snap/bin/{bin_name}") or shutil.which(bin_name)
        if not full_path:
            results[name] = {"status": "MISSING", "path": None}
            continue

        workdir = get_snap_workdir(snap_app)
        can_write = os.access(workdir, os.W_OK)

        info = {
            "status": "OK",
            "path": full_path,
            "snap_workdir": str(workdir),
            "sandbox_writable": can_write
        }

        try:
            if name == "EffectCraft":
                out = subprocess.check_output(
                    [full_path, "script", "--eval", "1+1"],
                    stderr=subprocess.PIPE, text=True, timeout=5
                )
                info["extendscript_engine"] = "OK" if "2" in out else "UNEXPECTED"
            else:
                subprocess.check_output(
                    [full_path, "commands"],
                    stderr=subprocess.PIPE, text=True, timeout=5
                )
                info["commands_catalog"] = "OK"
        except Exception as e:
            info["status"] = "WARN"
            info["error"] = str(e)

        results[name] = info

    print(json.dumps(results, indent=2))
    return 0


def quad_to_cubic(p0, p1, p2):
    """Elevate Quadratic Bezier (p0, p1, p2) to Cubic Bezier (c1, c2, p2)."""
    c1 = (p0[0] + (2.0 / 3.0) * (p1[0] - p0[0]), p0[1] + (2.0 / 3.0) * (p1[1] - p0[1]))
    c2 = (p2[0] + (2.0 / 3.0) * (p1[0] - p2[0]), p2[1] + (2.0 / 3.0) * (p1[1] - p2[1]))
    return c1, c2, p2


def _arc_to_cubics(x1, y1, rx, ry, phi_deg, large_arc, sweep, x2, y2):
    """Convert an SVG elliptical arc (A/a) segment into 1..4 cubic Bezier tuples (c1, c2, end)
    using the W3C SVG 1.1 Appendix F.6 parameterization."""
    if math.hypot(x2 - x1, y2 - y1) < 1e-9:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx < 1e-9 or ry < 1e-9:
        return [((x1, y1), (x2, y2), (x2, y2))]
    phi = math.radians(phi_deg % 360.0)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx2 = (x1 - x2) * 0.5
    dy2 = (y1 - y2) * 0.5
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        s = math.sqrt(lam)
        rx *= s
        ry *= s
    num = max(0.0, rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p)
    den = max(1e-12, rx * rx * y1p * y1p + ry * ry * x1p * x1p)
    coef = math.sqrt(num / den) * (-1.0 if bool(large_arc) == bool(sweep) else 1.0)
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)
    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) * 0.5
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) * 0.5

    def _vec_angle(ux, uy, vx, vy):
        dot = ux * vx + uy * vy
        mag = max(1e-12, math.hypot(ux, uy) * math.hypot(vx, vy))
        ang = math.acos(max(-1.0, min(1.0, dot / mag)))
        return -ang if (ux * vy - uy * vx) < 0 else ang

    t1 = _vec_angle(1.0, 0.0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = _vec_angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2.0 * math.pi
    elif sweep and dt < 0:
        dt += 2.0 * math.pi

    n_segs = max(1, int(math.ceil(abs(dt) / (math.pi * 0.5))))
    delta = dt / n_segs
    alpha = (4.0 / 3.0) * math.tan(delta * 0.25)

    def _map_pt(ang):
        ca, sa = math.cos(ang), math.sin(ang)
        return (cx + cos_p * rx * ca - sin_p * ry * sa, cy + sin_p * rx * ca + cos_p * ry * sa)

    def _map_deriv(ang):
        ca, sa = math.cos(ang), math.sin(ang)
        return (-cos_p * rx * sa - sin_p * ry * ca, -sin_p * rx * sa + cos_p * ry * ca)

    cubics = []
    for k in range(n_segs):
        a0 = t1 + k * delta
        a1 = a0 + delta
        p0 = _map_pt(a0)
        p3 = _map_pt(a1)
        d0 = _map_deriv(a0)
        d1 = _map_deriv(a1)
        c1 = (p0[0] + alpha * d0[0], p0[1] + alpha * d0[1])
        c2 = (p3[0] - alpha * d1[0], p3[1] - alpha * d1[1])
        cubics.append((c1, c2, p3))
    return cubics


def parse_svg_path_advanced(d_str, scale_x=1.0, scale_y=1.0, offset_x=0.0, offset_y=0.0, decimals=1):
    """Full SVG path tokenizer and parser supporting M, L, H, V, C, S, Q, T, A, Z."""
    tokens = re.findall(r"([a-df-z]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?)", d_str, re.IGNORECASE)
    ass_tokens = []

    def fmt(val):
        if abs(val) < (0.5 * (10.0 ** -max(0, int(decimals)))):
            val = 0.0
        if decimals == 0:
            return str(int(round(val)))
        s = f"{val:.{decimals}f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-0", "-") else s

    def tx(x):
        return fmt(x * scale_x + offset_x)

    def ty(y):
        return fmt(y * scale_y + offset_y)

    def _need(count, cmd_name):
        if i + count > len(tokens):
            raise ValueError(f"Truncated SVG path command {cmd_name!r}: expected {count} parameter(s) at token {i}")

    i = 0
    curr_x, curr_y = 0.0, 0.0
    start_x, start_y = 0.0, 0.0
    last_cubic_ctrl = None
    last_quad_ctrl = None
    last_cmd = ""

    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
        else:
            cmd = last_cmd

        if cmd in ("M", "m"):
            _need(2, cmd)
            x = float(tokens[i])
            y = float(tokens[i + 1])
            i += 2
            curr_x = curr_x + x if cmd == "m" else x
            curr_y = curr_y + y if cmd == "m" else y
            start_x, start_y = curr_x, curr_y
            ass_tokens.extend(["m", tx(curr_x), ty(curr_y)])
            last_cubic_ctrl, last_quad_ctrl = None, None
            last_cmd = "l" if cmd == "m" else "L"

        elif cmd in ("L", "l"):
            _need(2, cmd)
            x = float(tokens[i])
            y = float(tokens[i + 1])
            i += 2
            curr_x = curr_x + x if cmd == "l" else x
            curr_y = curr_y + y if cmd == "l" else y
            ass_tokens.extend(["l", tx(curr_x), ty(curr_y)])
            last_cubic_ctrl, last_quad_ctrl = None, None
            last_cmd = cmd

        elif cmd in ("H", "h"):
            _need(1, cmd)
            x = float(tokens[i])
            i += 1
            curr_x = curr_x + x if cmd == "h" else x
            ass_tokens.extend(["l", tx(curr_x), ty(curr_y)])
            last_cubic_ctrl, last_quad_ctrl = None, None
            last_cmd = cmd

        elif cmd in ("V", "v"):
            _need(1, cmd)
            y = float(tokens[i])
            i += 1
            curr_y = curr_y + y if cmd == "v" else y
            ass_tokens.extend(["l", tx(curr_x), ty(curr_y)])
            last_cubic_ctrl, last_quad_ctrl = None, None
            last_cmd = cmd

        elif cmd in ("C", "c"):
            _need(6, cmd)
            x1 = float(tokens[i])
            y1 = float(tokens[i + 1])
            x2 = float(tokens[i + 2])
            y2 = float(tokens[i + 3])
            x = float(tokens[i + 4])
            y = float(tokens[i + 5])
            i += 6
            if cmd == "c":
                c1 = (curr_x + x1, curr_y + y1)
                c2 = (curr_x + x2, curr_y + y2)
                curr_x += x
                curr_y += y
            else:
                c1 = (x1, y1)
                c2 = (x2, y2)
                curr_x, curr_y = x, y
            ass_tokens.extend(["b", tx(c1[0]), ty(c1[1]), tx(c2[0]), ty(c2[1]), tx(curr_x), ty(curr_y)])
            last_cubic_ctrl = c2
            last_quad_ctrl = None
            last_cmd = cmd

        elif cmd in ("S", "s"):
            _need(4, cmd)
            x2 = float(tokens[i])
            y2 = float(tokens[i + 1])
            x = float(tokens[i + 2])
            y = float(tokens[i + 3])
            i += 4
            if last_cubic_ctrl:
                c1 = (2 * curr_x - last_cubic_ctrl[0], 2 * curr_y - last_cubic_ctrl[1])
            else:
                c1 = (curr_x, curr_y)
            if cmd == "s":
                c2 = (curr_x + x2, curr_y + y2)
                curr_x += x
                curr_y += y
            else:
                c2 = (x2, y2)
                curr_x, curr_y = x, y
            ass_tokens.extend(["b", tx(c1[0]), ty(c1[1]), tx(c2[0]), ty(c2[1]), tx(curr_x), ty(curr_y)])
            last_cubic_ctrl = c2
            last_quad_ctrl = None
            last_cmd = cmd

        elif cmd in ("Q", "q"):
            _need(4, cmd)
            x1 = float(tokens[i])
            y1 = float(tokens[i + 1])
            x = float(tokens[i + 2])
            y = float(tokens[i + 3])
            i += 4
            p0 = (curr_x, curr_y)
            p1 = (curr_x + x1, curr_y + y1) if cmd == "q" else (x1, y1)
            p2 = (curr_x + x, curr_y + y) if cmd == "q" else (x, y)
            c1, c2, p2 = quad_to_cubic(p0, p1, p2)
            curr_x, curr_y = p2
            ass_tokens.extend(["b", tx(c1[0]), ty(c1[1]), tx(c2[0]), ty(c2[1]), tx(curr_x), ty(curr_y)])
            last_quad_ctrl = p1
            last_cubic_ctrl = None
            last_cmd = cmd

        elif cmd in ("T", "t"):
            _need(2, cmd)
            x = float(tokens[i])
            y = float(tokens[i + 1])
            i += 2
            if last_quad_ctrl:
                p1 = (2 * curr_x - last_quad_ctrl[0], 2 * curr_y - last_quad_ctrl[1])
            else:
                p1 = (curr_x, curr_y)
            p0 = (curr_x, curr_y)
            p2 = (curr_x + x, curr_y + y) if cmd == "t" else (x, y)
            c1, c2, p2 = quad_to_cubic(p0, p1, p2)
            curr_x, curr_y = p2
            ass_tokens.extend(["b", tx(c1[0]), ty(c1[1]), tx(c2[0]), ty(c2[1]), tx(curr_x), ty(curr_y)])
            last_quad_ctrl = p1
            last_cubic_ctrl = None
            last_cmd = cmd

        elif cmd in ("A", "a"):
            _need(7, cmd)
            rx = float(tokens[i])
            ry = float(tokens[i + 1])
            rot = float(tokens[i + 2])
            large_arc = int(float(tokens[i + 3]))
            sweep = int(float(tokens[i + 4]))
            x = float(tokens[i + 5])
            y = float(tokens[i + 6])
            i += 7
            ex = curr_x + x if cmd == "a" else x
            ey = curr_y + y if cmd == "a" else y
            for c1, c2, p3 in _arc_to_cubics(curr_x, curr_y, rx, ry, rot, large_arc, sweep, ex, ey):
                ass_tokens.extend(["b", tx(c1[0]), ty(c1[1]), tx(c2[0]), ty(c2[1]), tx(p3[0]), ty(p3[1])])
            curr_x, curr_y = ex, ey
            last_cubic_ctrl, last_quad_ctrl = None, None
            last_cmd = cmd

        elif cmd in ("Z", "z"):
            ass_tokens.append("c")
            curr_x, curr_y = start_x, start_y
            last_cubic_ctrl, last_quad_ctrl = None, None
            last_cmd = cmd
        else:
            i += 1

    return " ".join(ass_tokens)


def _extract_svg_paths_with_translate(content: str) -> list[tuple[str, float, float]]:
    """Extract (d_attr, tx, ty) tuples from <path ...> tags, honoring transform='translate(x[, y])'."""
    results = []
    for tag_m in re.finditer(r"<path\b([^>]*)/?>", content, re.IGNORECASE):
        attrs = tag_m.group(1)
        d_m = re.search(r"""\bd\s*=\s*(["'])([^"']+)\1""", attrs, re.IGNORECASE)
        if not d_m:
            continue
        tx_val, ty_val = 0.0, 0.0
        tr_m = re.search(r"""\btransform\s*=\s*(["'])([^"']+)\1""", attrs, re.IGNORECASE)
        if tr_m:
            for t_m in re.finditer(
                r"translate\(\s*([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?)(?:[\s,]+([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?))?\s*\)",
                tr_m.group(2),
                re.IGNORECASE,
            ):
                tx_val += float(t_m.group(1))
                if t_m.group(2) is not None:
                    ty_val += float(t_m.group(2))
        results.append((d_m.group(2), tx_val, ty_val))
    if not results:
        for d_m in re.finditer(r"""\bd\s*=\s*(["'])([^"']+)\1""", content, re.IGNORECASE):
            results.append((d_m.group(2), 0.0, 0.0))
    return results


def normalize_svg_with_picosvg(svg_content: str) -> tuple[str, str | None]:
    """Optionally normalize SVG (expand strokes to fills, flatten transforms/defs) via `picosvg`."""
    try:
        from picosvg.svg import SVG  # type: ignore[import-not-found]
    except ImportError:
        return svg_content, "picosvg not installed; skipped --normalize-svg (install with: pip install picosvg)"
    try:
        pico = SVG.fromstring(svg_content).topicosvg()
        return pico.tostring(), None
    except Exception as exc:
        return svg_content, f"picosvg normalization failed ({exc}); using original SVG"


def parse_svg_with_svgelements(
    svg_content: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    decimals: int = 1,
) -> str:
    """Parse full SVG 1.1/2.0 document (shapes, groups, transforms, viewBox, arcs) via optional `svgelements`."""
    import io
    import svgelements  # type: ignore[import-not-found]

    def fmt(val):
        if decimals == 0:
            iv = int(round(val))
            return "0" if iv == 0 else str(iv)
        s = f"{val:.{decimals}f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-", "-0") else s

    def tx(x):
        return fmt(float(x) * scale_x + offset_x)

    def ty(y):
        return fmt(float(y) * scale_y + offset_y)

    svg = svgelements.SVG.parse(io.StringIO(svg_content))
    ass_tokens = []
    for elem in svg.elements():
        if not isinstance(elem, svgelements.Shape):
            continue
        path = svgelements.Path(elem)
        path.reify()
        for seg in path.segments():
            if isinstance(seg, svgelements.Move):
                ass_tokens.extend(["m", tx(seg.end.x), ty(seg.end.y)])
            elif isinstance(seg, svgelements.Line):
                ass_tokens.extend(["l", tx(seg.end.x), ty(seg.end.y)])
            elif isinstance(seg, svgelements.CubicBezier):
                ass_tokens.extend([
                    "b",
                    tx(seg.control1.x), ty(seg.control1.y),
                    tx(seg.control2.x), ty(seg.control2.y),
                    tx(seg.end.x), ty(seg.end.y),
                ])
            elif isinstance(seg, svgelements.QuadraticBezier):
                c1, c2, p2 = quad_to_cubic(
                    (seg.start.x, seg.start.y),
                    (seg.control.x, seg.control.y),
                    (seg.end.x, seg.end.y),
                )
                ass_tokens.extend(["b", tx(c1[0]), ty(c1[1]), tx(c2[0]), ty(c2[1]), tx(p2[0]), ty(p2[1])])
            elif isinstance(seg, svgelements.Arc):
                for sub_c in seg.as_cubic_curves():
                    ass_tokens.extend([
                        "b",
                        tx(sub_c.control1.x), ty(sub_c.control1.y),
                        tx(sub_c.control2.x), ty(sub_c.control2.y),
                        tx(sub_c.end.x), ty(sub_c.end.y),
                    ])
            elif isinstance(seg, svgelements.Close):
                ass_tokens.append("c")
    return " ".join(ass_tokens)


def convert_svg_to_ass(
    svg_source: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    decimals: int = 1,
    parser_mode: str = "auto",
    normalize_svg: bool = False,
) -> dict:
    """Convert an SVG file path, SVG XML string, or raw `d` path string into an ASS drawing."""
    if parser_mode not in ("auto", "svgelements", "regex"):
        raise ValueError(f"Unsupported parser_mode: {parser_mode!r}")

    is_file = False
    svg_path = None
    if isinstance(svg_source, Path):
        svg_path = svg_source
        is_file = svg_path.exists() and svg_path.is_file()
    elif isinstance(svg_source, str) and "\n" not in svg_source and "<svg" not in svg_source.lower() and len(svg_source) < 4096:
        try:
            cand = Path(svg_source)
            if cand.exists() and cand.is_file():
                svg_path = cand
                is_file = True
        except OSError:
            is_file = False

    if is_file and svg_path is not None:
        content = svg_path.read_text(encoding="utf-8")
        is_svg_xml = "<svg" in content.lower()
    else:
        content = str(svg_source)
        is_svg_xml = "<svg" in content.lower()

    warnings = []
    if normalize_svg and is_svg_xml:
        content, warn = normalize_svg_with_picosvg(content)
        if warn:
            warnings.append(warn)

    used_parser = "regex"
    ass_drawing = ""
    if is_svg_xml and parser_mode in ("auto", "svgelements"):
        try:
            ass_drawing = parse_svg_with_svgelements(
                content,
                scale_x=scale_x,
                scale_y=scale_y,
                offset_x=offset_x,
                offset_y=offset_y,
                decimals=decimals,
            ).strip()
            used_parser = "svgelements"
        except ImportError as exc:
            if parser_mode == "svgelements":
                raise ImportError(
                    "svgelements is required for --parser svgelements. Install with: pip install svgelements"
                ) from exc
            warnings.append("svgelements not installed; fell back to built-in regex SVG path parser")

    if not ass_drawing:
        if is_svg_xml or is_file:
            path_entries = _extract_svg_paths_with_translate(content)
            if not path_entries:
                raise ValueError("No path elements found in SVG file.")
            parts = []
            for d_part, tx_val, ty_val in path_entries:
                seg = parse_svg_path_advanced(
                    d_part,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    offset_x=offset_x + tx_val * scale_x,
                    offset_y=offset_y + ty_val * scale_y,
                    decimals=decimals,
                ).strip()
                if seg:
                    parts.append(seg)
            ass_drawing = " ".join(parts).strip()
        else:
            ass_drawing = parse_svg_path_advanced(
                content,
                scale_x=scale_x,
                scale_y=scale_y,
                offset_x=offset_x,
                offset_y=offset_y,
                decimals=decimals,
            ).strip()
        used_parser = "regex"

    if not ass_drawing:
        raise ValueError("SVG path produced no ASS drawing commands.")

    body = ass_drawing if ass_drawing.startswith("m ") else f"m {ass_drawing}"
    return {
        "drawing": body,
        "parser_used": used_parser,
        "warnings": warnings,
    }


def svg_to_ass_subcommand(args):
    """Process SVG or VectorCraft exported vector file into ASS drawing or clip."""
    try:
        res = convert_svg_to_ass(
            args.svg_file,
            scale_x=args.scale_x,
            scale_y=args.scale_y,
            offset_x=args.offset_x,
            offset_y=args.offset_y,
            decimals=args.decimals,
            parser_mode=getattr(args, "parser", "auto"),
            normalize_svg=getattr(args, "normalize_svg", False),
        )
    except (ValueError, ImportError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    for w in res["warnings"]:
        print(f"Warning: {w}", file=sys.stderr)
    body = res["drawing"]

    if args.format == "clip":
        print(f"\\clip({body})")
    elif args.format == "iclip":
        print(f"\\iclip({body})")
    elif args.format == "dialogue":
        pos_tag = f"\\pos({args.offset_x},{args.offset_y})" if args.offset_x or args.offset_y else ""
        line = f"Dialogue: 0,{args.start},{args.end},{args.style},,0,0,0,,{{{pos_tag}\\p1}}{body}{{\\p0}}"
        print(line)
    else:
        print(body)
    return 0


def extract_keyframes_subcommand(args):
    """Extract layer properties from EffectCraft via ExtendScript CLI."""
    ec_bin = shutil.which("/snap/bin/effectcraft.cli") or shutil.which("effectcraft.cli")
    if not ec_bin:
        print("Error: effectcraft.cli not found.", file=sys.stderr)
        return 1

    script_code = f"""
    var comp = app.project.activeItem;
    if (!comp && app.project.items.length > 0) {{
        for (var i = 1; i <= app.project.items.length; i++) {{
            if (app.project.items[i] instanceof CompItem) {{
                comp = app.project.items[i];
                break;
            }}
        }}
    }}
    if (!comp) {{
        writeLn(JSON.stringify({{"error": "No composition found"}}));
    }} else {{
        var layer = comp.layer({json.dumps(args.layer)});
        if (!layer) {{
            layer = comp.layer(1);
        }}
        if (!layer) {{
            writeLn(JSON.stringify({{"error": "Layer not found"}}));
        }} else {{
            var start = {args.start_s};
            var end = {args.end_s};
            var fps = {args.fps};
            var dt = 1.0 / fps;
            var samples = [];

            var posProp = layer.property("Position");
            var rotProp = layer.property("Rotation");
            var scaleProp = layer.property("Scale");
            var opProp = layer.property("Opacity");

            for (var t = start; t <= end + 0.0001; t += dt) {{
                var p = posProp ? posProp.valueAtTime(t, false) : [0, 0, 0];
                var r = rotProp ? rotProp.valueAtTime(t, false) : 0;
                var s = scaleProp ? scaleProp.valueAtTime(t, false) : [100, 100, 100];
                var o = opProp ? opProp.valueAtTime(t, false) : 100;

                samples.push({{
                    "time": parseFloat(t.toFixed(4)),
                    "x": parseFloat(p[0].toFixed(2)),
                    "y": parseFloat(p[1].toFixed(2)),
                    "rot": parseFloat((typeof r === "number" ? r : r[2] || 0).toFixed(2)),
                    "scale_x": parseFloat(s[0].toFixed(2)),
                    "scale_y": parseFloat(s[1].toFixed(2)),
                    "opacity": parseFloat(o.toFixed(2))
                }});
            }}
            writeLn(JSON.stringify(samples));
        }}
    }}
    """

    cmd = [ec_bin]
    if getattr(args, "demo", False):
        cmd.append("--demo")
    elif args.project:
        cmd.extend(["--project", args.project])
    cmd.extend(["script", "--eval", script_code])

    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        json_line = None
        for line in reversed(lines):
            if line.startswith("[") or line.startswith("{"):
                json_line = line
                break
        if not json_line:
            print(f"Error executing EffectCraft script: {proc.stderr}\nOutput: {proc.stdout}", file=sys.stderr)
            return 1

        data = json.loads(json_line)
        if isinstance(data, dict) and "error" in data:
            print(f"Error from EffectCraft: {data['error']}", file=sys.stderr)
            return 1

        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"Successfully extracted {len(data)} keyframe samples to {out_path}")
        return 0
    except Exception as e:
        print(f"Failed to run script: {e}", file=sys.stderr)
        return 1


def _sec_to_ass(s):
    if s < 0:
        s = 0.0
    total_cs = int(math.floor(s * 100.0 + 1e-9))
    cs = total_cs % 100
    total_s = total_cs // 100
    sec = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"


def _emit_fbf_lines(keyframes, style, text):
    lines = []
    for i in range(len(keyframes) - 1):
        k1 = keyframes[i]
        k2 = keyframes[i + 1]
        t1 = float(k1["time"])
        t2 = float(k2["time"])

        x = float(k1.get("x", 0.0))
        y = float(k1.get("y", 0.0))
        rot = float(k1.get("rot", 0.0))
        sx = float(k1.get("scale_x", 100.0))
        sy = float(k1.get("scale_y", 100.0))
        op = float(k1.get("opacity", 100.0))
        alpha_hex = f"&H{int(round((1.0 - op / 100.0) * 255)):02X}&"

        tag = f"{{\\pos({x:.2f},{y:.2f})"
        if abs(rot) > 1e-3:
            tag += f"\\frz{rot:.2f}"
        if abs(sx - 100.0) > 1e-3 or abs(sy - 100.0) > 1e-3:
            tag += f"\\fscx{sx:.1f}\\fscy{sy:.1f}"
        if op < 100.0 - 1e-3:
            tag += f"\\alpha{alpha_hex}"
        tag += "}"

        lines.append(f"Dialogue: 0,{_sec_to_ass(t1)},{_sec_to_ass(t2)},{style},,0,0,0,,{tag}{text}")
    return lines


def keyframes_to_ass_subcommand(args):
    """Compile sampled keyframes into valid ASS tags (never placing \\pos inside \\t)."""
    in_file = Path(args.json_file)
    if not in_file.exists():
        print(f"Error: {in_file} does not exist.", file=sys.stderr)
        return 1

    keyframes = json.loads(in_file.read_text(encoding="utf-8"))
    if not isinstance(keyframes, list) or len(keyframes) < 2:
        print("Error: Keyframes list must contain at least 2 entries.", file=sys.stderr)
        return 1

    if args.mode == "fbf":
        print("\n".join(_emit_fbf_lines(keyframes, args.style, args.text)))
        return 0

    k0 = keyframes[0]
    k_end = keyframes[-1]
    t0 = float(k0.get("time", 0.0))
    t_end = float(k_end.get("time", t0))
    dt_total = max(1e-6, t_end - t0)

    x0, y0 = float(k0.get("x", 0.0)), float(k0.get("y", 0.0))
    x1, y1 = float(k_end.get("x", x0)), float(k_end.get("y", y0))

    max_dev_px = 0.0
    for k in keyframes[1:-1]:
        u = (float(k.get("time", t0)) - t0) / dt_total
        lx = x0 + u * (x1 - x0)
        ly = y0 + u * (y1 - y0)
        dev = math.hypot(float(k.get("x", lx)) - lx, float(k.get("y", ly)) - ly)
        max_dev_px = max(max_dev_px, dev)

    if max_dev_px > getattr(args, "linear_tol_px", 1.5) and getattr(args, "strict_linear", False):
        print(
            f"Warning: Trajectory deviates by {max_dev_px:.2f}px from straight line; "
            "falling back to FBF because libass cannot interpolate \\pos inside \\t().",
            file=sys.stderr
        )
        print("\n".join(_emit_fbf_lines(keyframes, args.style, args.text)))
        return 0

    base_rot = float(k0.get("rot", 0.0))
    base_sx = float(k0.get("scale_x", 100.0))
    base_sy = float(k0.get("scale_y", 100.0))
    base_op = float(k0.get("opacity", 100.0))
    base_t_ms = int(round(t0 * 1000))
    end_t_ms = int(round(t_end * 1000))

    if math.hypot(x1 - x0, y1 - y0) > 1e-2:
        init_tag = f"\\move({x0:.2f},{y0:.2f},{x1:.2f},{y1:.2f},0,{max(0, end_t_ms - base_t_ms)})"
    else:
        init_tag = f"\\pos({x0:.2f},{y0:.2f})"

    if abs(base_rot) > 1e-3:
        init_tag += f"\\frz{base_rot:.2f}"
    if abs(base_sx - 100.0) > 1e-3 or abs(base_sy - 100.0) > 1e-3:
        init_tag += f"\\fscx{base_sx:.1f}\\fscy{base_sy:.1f}"
    if base_op < 100.0 - 1e-3:
        alpha_hex = f"&H{int(round((1.0 - base_op / 100.0) * 255)):02X}&"
        init_tag += f"\\alpha{alpha_hex}"

    t_tags = []
    prev_rot, prev_sx, prev_sy, prev_op = base_rot, base_sx, base_sy, base_op
    for i in range(1, len(keyframes)):
        k_prev = keyframes[i - 1]
        k_curr = keyframes[i]
        t1 = int(round(float(k_prev.get("time", t0)) * 1000)) - base_t_ms
        t2 = int(round(float(k_curr.get("time", t0)) * 1000)) - base_t_ms
        rot = float(k_curr.get("rot", prev_rot))
        sx = float(k_curr.get("scale_x", prev_sx))
        sy = float(k_curr.get("scale_y", prev_sy))
        op = float(k_curr.get("opacity", prev_op))

        inner = ""
        if abs(rot - prev_rot) > 1e-3:
            inner += f"\\frz{rot:.2f}"
            prev_rot = rot
        if abs(sx - prev_sx) > 1e-3 or abs(sy - prev_sy) > 1e-3:
            inner += f"\\fscx{sx:.1f}\\fscy{sy:.1f}"
            prev_sx, prev_sy = sx, sy
        if abs(op - prev_op) > 1e-3:
            alpha_hex = f"&H{int(round((1.0 - op / 100.0) * 255)):02X}&"
            inner += f"\\alpha{alpha_hex}"
            prev_op = op
        if inner:
            t_tags.append(f"\\t({t1},{t2},{inner})")

    full_tag = f"{{{init_tag}{''.join(t_tags)}}}"
    print(f"{full_tag}{args.text}")
    return 0


def render_compare_subcommand(args):
    """Render reference frame from EffectCraft (or use pre-rendered PNG), render ASS candidate via libass_render, and diff via visual_evidence."""
    scripts_dir = Path(__file__).resolve().parent
    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    time_ms = int(round(float(args.time_s) * 1000))

    if args.ec_png:
        ec_png = Path(args.ec_png).resolve()
        if not ec_png.exists():
            print(f"Error: EffectCraft reference PNG not found: {ec_png}", file=sys.stderr)
            return 1
    else:
        ec_bin = shutil.which("/snap/bin/effectcraft.cli") or shutil.which("effectcraft.cli")
        if not ec_bin:
            print("Error: effectcraft.cli not found and --ec-png was not supplied.", file=sys.stderr)
            return 1
        snap_work = get_snap_workdir("effectcraft")
        ec_png = snap_work / f"ec_ref_{time_ms}ms.png"
        cmd = [ec_bin]
        if args.project:
            cmd.extend(["--project", str(Path(args.project).resolve())])
        cmd.extend(["render-frame", "--time", str(args.time_s), "--out", str(ec_png)])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0 or not ec_png.exists():
            print(f"Error rendering frame in EffectCraft: {proc.stderr}", file=sys.stderr)
            return 1

    rgba_dir = out_dir / "ass_rgba"
    render_rep = out_dir / "libass_render.json"
    libass_cmd = [
        sys.executable, str(scripts_dir / "libass_render.py"),
        str(Path(args.ass).resolve()),
        "--size", args.size,
        "--times-ms", str(time_ms),
        "--png-dir", str(rgba_dir),
        "--report", str(render_rep),
        "--force"
    ]
    for fd in (args.font_dir or []):
        libass_cmd.extend(["--font-dir", fd])

    proc_ass = subprocess.run(libass_cmd, capture_output=True, text=True)
    if proc_ass.returncode != 0:
        print(f"Error rendering ASS via libass_render.py: {proc_ass.stderr}", file=sys.stderr)
        return proc_ass.returncode

    ass_png = rgba_dir / f"render_0000_{time_ms}.png"
    sys.path.insert(0, str(scripts_dir))
    import visual_evidence
    roi_ltrb = None
    if args.roi:
        if len(args.roi) == 1 and "," in str(args.roi[0]):
            parts = [int(round(float(t.strip()))) for t in str(args.roi[0]).split(",") if t.strip()]
            if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
                print(f"Error: invalid --roi {args.roi[0]!r}; expected x,y,w,h", file=sys.stderr)
                return 2
            roi_ltrb = (parts[0], parts[1], parts[0] + parts[2], parts[1] + parts[3])
        elif len(args.roi) == 4:
            roi_ltrb = tuple(int(v) for v in args.roi)
        else:
            print(f"Error: invalid --roi {args.roi!r}; expected x,y,w,h or LEFT TOP RIGHT BOTTOM", file=sys.stderr)
            return 2
    diff_report = visual_evidence.compare_images(
        ec_png, ass_png, out_dir, roi=roi_ltrb, force=True
    )
    print(json.dumps(diff_report, indent=2, ensure_ascii=False))
    return 0


def _load_agent_io():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import agent_io as _aio
        return _aio
    except ImportError:
        class _Fallback:
            @staticmethod
            def add_agent_flags(p, *, recursive=True):
                p.add_argument("--schema", action="store_true", default=False)
                p.add_argument("--compact", action="store_true", default=False)
                if recursive:
                    for act in p._actions:
                        if isinstance(act, argparse._SubParsersAction):
                            for sp in act.choices.values():
                                sp.add_argument("--schema", action="store_true", default=False)
                                sp.add_argument("--compact", action="store_true", default=False)

            @staticmethod
            def maybe_emit_schema(argv, script_name, p, *, examples=None):
                toks = list(sys.argv[1:] if argv is None else argv)
                if "--schema" not in toks:
                    return None
                sub_act = next((a for a in p._actions if isinstance(a, argparse._SubParsersAction)), None)
                subcmd = None
                rest = list(toks)
                if sub_act and rest and not rest[0].startswith("-") and rest[0] in sub_act.choices:
                    subcmd = rest.pop(0)
                unknown = [t for t in rest if t not in ("--schema", "--compact")]
                if unknown:
                    print(f"error: unrecognized arguments with --schema: {' '.join(unknown)}", file=sys.stderr)
                    return 2
                cmd_label = f"{script_name} {subcmd}".strip() if subcmd else script_name
                payload = {
                    "schema": "ass-studio.cli-schema.v1",
                    "command": cmd_label,
                    "minimal_example": (examples or {}).get(subcmd, f"python3 scripts/{cmd_label} --compact"),
                }
                if sub_act and not subcmd:
                    payload["subcommands"] = list(sub_act.choices.keys())
                sep = (",", ":") if "--compact" in rest else None
                print(json.dumps(payload, ensure_ascii=False, indent=None if sep else 2, separators=sep))
                return 0

            @staticmethod
            def run_with_compact_stdout(fn, *, compact=False, **_kw):
                return fn()

        return _Fallback()


def main(argv=None):
    aio = _load_agent_io()
    parser = argparse.ArgumentParser(description="Deep Production Bridge for ASS Studio")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # check
    subparsers.add_parser("check", help="Verify tool binaries and sandbox paths")

    # svg-to-ass
    p_svg = subparsers.add_parser("svg-to-ass", help="Convert SVG path to ASS drawing or clip")
    p_svg.add_argument("svg_file", help="Path to SVG file or raw path string")
    p_svg.add_argument("--scale-x", type=float, default=1.0)
    p_svg.add_argument("--scale-y", type=float, default=1.0)
    p_svg.add_argument("--offset-x", type=float, default=0.0)
    p_svg.add_argument("--offset-y", type=float, default=0.0)
    p_svg.add_argument("--decimals", type=int, default=1)
    p_svg.add_argument("--parser", choices=["auto", "svgelements", "regex"], default="auto", help="SVG parser backend (default: auto)")
    p_svg.add_argument("--normalize-svg", action="store_true", help="Expand strokes to fills and flatten transforms via optional picosvg")
    p_svg.add_argument("--format", choices=["raw", "drawing", "clip", "iclip", "dialogue"], default="raw")
    p_svg.add_argument("--style", default="Sign_Shape")
    p_svg.add_argument("--start", default="0:00:00.00")
    p_svg.add_argument("--end", default="0:00:05.00")

    # extract-keyframes
    p_ext = subparsers.add_parser("extract-keyframes", help="Extract layer keyframes from EffectCraft")
    p_ext.add_argument("--demo", action="store_true", help="Use built-in demo project")
    p_ext.add_argument("--project", help="Path to .ecproj file (optional)")
    p_ext.add_argument("--layer", default="1", help="Layer name or 1-based index")
    p_ext.add_argument("--start-s", type=float, default=0.0, help="Start time in seconds")
    p_ext.add_argument("--end-s", type=float, default=2.0, help="End time in seconds")
    p_ext.add_argument("--fps", type=float, default=23.976, help="Sampling FPS")
    p_ext.add_argument("--output", required=True, help="Output JSON path")

    # keyframes-to-ass
    p_kf = subparsers.add_parser("keyframes-to-ass", help="Convert keyframe stream to ASS tags")
    p_kf.add_argument("json_file", help="Keyframes JSON file")
    p_kf.add_argument("--mode", choices=["t", "fbf"], default="t")
    p_kf.add_argument("--fps", type=float, default=23.976)
    p_kf.add_argument("--style", default="Sign_Motion")
    p_kf.add_argument("--text", default="TYPESET_SIGN")
    p_kf.add_argument("--linear-tol-px", type=float, default=1.5, help="Linearity tolerance in pixels")
    p_kf.add_argument("--strict-linear", action="store_true", help="Automatically fall back to FBF if path is curved")

    # render-compare
    p_rc = subparsers.add_parser("render-compare", help="Compare EffectCraft reference render against libass candidate")
    p_rc.add_argument("ass", help="Candidate ASS file")
    p_rc.add_argument("--time-s", type=float, required=True, help="Timestamp in seconds")
    p_rc.add_argument("--project", help="Path to EffectCraft .ecproj file")
    p_rc.add_argument("--ec-png", help="Pre-rendered EffectCraft reference PNG (optional)")
    p_rc.add_argument("--font-dir", action="append", default=[], help="Font directory for libass")
    p_rc.add_argument("--size", default="1920x1080", help="Render resolution WIDTHxHEIGHT")
    p_rc.add_argument("--roi", nargs="+", metavar="ROI", help="ROI as x,y,w,h (canonical) or LEFT TOP RIGHT BOTTOM")
    p_rc.add_argument("--output", required=True, help="Output directory for diff artifacts")

    aio.add_agent_flags(parser)
    schema_rc = aio.maybe_emit_schema(
        argv,
        "craft_bridge.py",
        parser,
        examples={
            None: "python3 scripts/craft_bridge.py check --compact",
            "check": "python3 scripts/craft_bridge.py check --compact",
            "svg-to-ass": "python3 scripts/craft_bridge.py svg-to-ass mask.svg --format clip --compact",
            "extract-keyframes": "python3 scripts/craft_bridge.py extract-keyframes --project sign.ecproj --output track.json --compact",
            "keyframes-to-ass": "python3 scripts/craft_bridge.py keyframes-to-ass track.json --mode fbf --compact",
            "render-compare": "python3 scripts/craft_bridge.py render-compare cand.ass --time-s 1.0 --ec-png ref.png --roi 100,80,400,200 --output diff_out --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(argv)
    dispatch = {
        "check": check_subcommand,
        "svg-to-ass": svg_to_ass_subcommand,
        "extract-keyframes": extract_keyframes_subcommand,
        "keyframes-to-ass": keyframes_to_ass_subcommand,
        "render-compare": render_compare_subcommand,
    }
    return int(aio.run_with_compact_stdout(lambda: dispatch[args.subcommand](args), compact=args.compact) or 0)


if __name__ == "__main__":
    sys.exit(main())
