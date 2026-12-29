#!/usr/bin/env python3
r"""Deep Production Bridge between ArtCraft Suite (VectorCraft / EffectCraft / PhotoCraft / craft-ai-mcp) and ASS Studio.

Provides subcommands:
  check              - Verify VectorCraft, EffectCraft, PhotoCraft, and craft-ai-mcp gateway binaries & Snap sandboxes.
  svg-to-ass         - Parse SVG paths/polygons/rects into single ASS \p1/\clip or layered multi-color 3D events
                       with OKLab spatial coalescing, AA seam guard, and scene black/white floor clamping.
  mask-to-ass        - Trace a PhotoCraft alpha/luma PNG mask into clean nonzero-winding ASS \iclip/\clip/\p1 contours.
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


def _find_binary(*candidates):
    for cand in candidates:
        if not cand:
            continue
        found = shutil.which(cand)
        if found:
            return found
        p = Path(cand).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def check_subcommand(args):
    """Verify ArtCraft app binaries (VectorCraft, EffectCraft, PhotoCraft), craft-ai-mcp gateway, and Snap sandboxes."""
    results = {}
    for name, bin_candidates, snap_app in [
        ("VectorCraft", ("vectorcraft-cli", "/usr/bin/vectorcraft-cli", "/snap/bin/vectorcraft.cli", "vectorcraft.cli"), "vectorcraft"),
        ("EffectCraft", ("effectcraft-cli", "/usr/bin/effectcraft-cli", "/snap/bin/effectcraft.cli", "effectcraft.cli"), "effectcraft"),
        ("PhotoCraft", ("photocraft-cli", "/usr/bin/photocraft-cli", "/snap/bin/photocraft.cli", "photocraft.cli"), "photocraft"),
    ]:
        full_path = _find_binary(*bin_candidates)
        if not full_path:
            results[name] = {"status": "MISSING", "path": None}
            continue

        is_snap = "/snap/" in full_path
        info = {
            "status": "OK",
            "path": full_path,
            "install_type": "snap" if is_snap else "native",
        }
        if is_snap:
            workdir = get_snap_workdir(snap_app)
            info["snap_workdir"] = str(workdir)
            info["sandbox_writable"] = os.access(workdir, os.W_OK)

        try:
            if name == "EffectCraft":
                out = subprocess.check_output(
                    [full_path, "script", "--eval", "1+1"],
                    stderr=subprocess.PIPE, text=True, timeout=5,
                )
                info["extendscript_engine"] = "OK" if "2" in out else "UNEXPECTED"
            else:
                subprocess.check_output(
                    [full_path, "commands"],
                    stderr=subprocess.PIPE, text=True, timeout=5,
                )
                info["commands_catalog"] = "OK"
        except Exception as e:
            info["status"] = "WARN"
            info["error"] = str(e)

        results[name] = info

    gw_path = _find_binary("craft-ai-mcp", "/usr/bin/craft-ai-mcp", "/usr/local/bin/craft-ai-mcp", "~/.local/bin/craft-ai-mcp")
    launcher_path = _find_binary("artcraft-launcher", "/usr/bin/artcraft-launcher", "craft-launcher", "/snap/bin/artcraft-launcher")
    results["ArtCraftGateway"] = {
        "status": "OK" if gw_path else "MISSING",
        "craft_ai_mcp": gw_path,
        "craft_ai_mcp_args": ["--stdio"] if gw_path else [],
        "artcraft_launcher": launcher_path,
    }

    hikari_path = _find_binary("hikarisub", "/usr/bin/hikarisub", "/opt/hikarisub/hikarisub", "/usr/local/bin/hikarisub")
    if hikari_path:
        h_info = {
            "status": "OK",
            "path": hikari_path,
            "mcp_args": ["--mcp", "--mcp-profile", "progressive"],
            "cli_subcommands": ["compile", "convert", "mux"],
        }
        try:
            ver = subprocess.check_output(
                [hikari_path, "--version"],
                stderr=subprocess.STDOUT, text=True, timeout=5,
            ).strip()
            h_info["version"] = ver.splitlines()[0] if ver else ""
        except Exception as e:
            h_info["status"] = "WARN"
            h_info["error"] = str(e)
        results["HikariSub"] = h_info
    else:
        results["HikariSub"] = {"status": "MISSING", "path": None}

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


def _parse_translate(transform_str: str) -> tuple[float, float]:
    tx_val, ty_val = 0.0, 0.0
    if not transform_str:
        return tx_val, ty_val
    for t_m in re.finditer(
        r"translate\(\s*([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?)(?:[\s,]+([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?))?\s*\)",
        transform_str,
        re.IGNORECASE,
    ):
        tx_val += float(t_m.group(1))
        if t_m.group(2) is not None:
            ty_val += float(t_m.group(2))
    return tx_val, ty_val


def _polygon_points_to_path_d(points_str: str) -> str:
    nums = [float(x) for x in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", points_str or "")]
    if len(nums) < 6:
        return ""
    coords = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
    parts = [f"M {coords[0][0]:g} {coords[0][1]:g}"]
    for x, y in coords[1:]:
        parts.append(f"L {x:g} {y:g}")
    parts.append("Z")
    return " ".join(parts)


def _rect_attrs_to_path_d(x: float, y: float, w: float, h: float) -> str:
    if w <= 0 or h <= 0:
        return ""
    return f"M {x:g} {y:g} L {x + w:g} {y:g} L {x + w:g} {y + h:g} L {x:g} {y + h:g} Z"


def _extract_svg_paths_with_translate(content: str) -> list[tuple[str, float, float]]:
    """Extract (d_attr, tx, ty) tuples from <path>, <polygon>, and <rect> tags in painter's order."""
    results = []
    for tag_m in re.finditer(r"<(path|polygon|rect)\b([^>]*)/?>", content, re.IGNORECASE):
        tag_name = tag_m.group(1).lower()
        attrs = tag_m.group(2)
        tx_val, ty_val = 0.0, 0.0
        tr_m = re.search(r"""\btransform\s*=\s*(["'])([^"']+)\1""", attrs, re.IGNORECASE)
        if tr_m:
            tx_val, ty_val = _parse_translate(tr_m.group(2))
        if tag_name == "path":
            d_m = re.search(r"""\bd\s*=\s*(["'])([^"']+)\1""", attrs, re.IGNORECASE)
            if d_m:
                results.append((d_m.group(2), tx_val, ty_val))
        elif tag_name == "polygon":
            p_m = re.search(r"""\bpoints\s*=\s*(["'])([^"']+)\1""", attrs, re.IGNORECASE)
            if p_m:
                d_str = _polygon_points_to_path_d(p_m.group(2))
                if d_str:
                    results.append((d_str, tx_val, ty_val))
        elif tag_name == "rect":
            def _attr_f(name, default=0.0):
                m = re.search(rf"""\b{name}\s*=\s*(["'])([-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?)\1""", attrs, re.IGNORECASE)
                return float(m.group(2)) if m else default
            d_str = _rect_attrs_to_path_d(_attr_f("x"), _attr_f("y"), _attr_f("width"), _attr_f("height"))
            if d_str:
                results.append((d_str, tx_val, ty_val))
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


def _rgb_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        return _common.rgb_to_oklab(r, g, b)
    except Exception:
        def _lin(u: float) -> float:
            return u / 12.92 if u <= 0.04045 else ((u + 0.055) / 1.055) ** 2.4
        rl, gl, bl = _lin(r / 255.0), _lin(g / 255.0), _lin(b / 255.0)
        l = (0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl) ** (1.0 / 3.0)
        m = (0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl) ** (1.0 / 3.0)
        s = (0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl) ** (1.0 / 3.0)
        return (
            0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
        )


def _oklab_dist(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    return math.sqrt((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2)


def _parse_svg_color(raw: str) -> tuple[int, int, int] | None:
    if not raw:
        return None
    s = raw.strip().lower()
    if s in ("none", "transparent") or s.startswith("url("):
        return None
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        if len(hx) == 6:
            try:
                return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
            except ValueError:
                return None
    m = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", s)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    named = {"black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 255)}
    return named.get(s)


def _parse_rgb_triplet(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("#"):
        return _parse_svg_color(s)
    parts = [int(round(float(x.strip()))) for x in s.split(",") if x.strip()]
    if len(parts) != 3:
        raise ValueError(f"Expected R,G,B or #RRGGBB, got {raw!r}")
    return (max(0, min(255, parts[0])), max(0, min(255, parts[1])), max(0, min(255, parts[2])))


def clamp_rgb_to_floor(
    rgb: tuple[int, int, int],
    black_floor: tuple[int, int, int] | None = None,
    white_floor: tuple[int, int, int] | None = None,
) -> tuple[int, int, int]:
    """Remap [0..255] RGB into [black_floor..white_floor] (Steve Wright compositing Step 1)."""
    if black_floor is None and white_floor is None:
        return rgb
    bf = black_floor or (0, 0, 0)
    wf = white_floor or (255, 255, 255)
    return tuple(
        int(round(max(0, min(255, bf[c] + (rgb[c] / 255.0) * (wf[c] - bf[c])))))
        for c in range(3)
    )


def _rgb_to_ass_bgr(rgb: tuple[int, int, int]) -> str:
    return f"&H{rgb[2]:02X}{rgb[1]:02X}{rgb[0]:02X}&"


def _ass_drawing_bbox(drawing: str) -> tuple[float, float, float, float]:
    nums = [float(x) for x in re.findall(r"[-+]?(?:\d*\.\d+|\d+)", drawing)]
    xs = nums[0::2]
    ys = nums[1::2]
    if not xs or not ys:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def _boxes_overlap(a, b, pad: float = 1.5) -> bool:
    return not (a[2] + pad < b[0] or b[2] + pad < a[0] or a[3] + pad < b[1] or b[3] + pad < a[1])


def _union_bbox(a, b) -> tuple[float, float, float, float]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _bbox_area(bb) -> float:
    return max(1.0, (bb[2] - bb[0]) * (bb[3] - bb[1]))


def _bbox_gap(a, b) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return math.hypot(dx, dy)


def _extract_layered_svg_shapes(
    svg_content: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    decimals: int = 1,
    black_floor: tuple[int, int, int] | None = None,
    white_floor: tuple[int, int, int] | None = None,
) -> list[dict]:
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(svg_content)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid SVG XML: {exc}") from exc
    shapes = []
    skip_tags = {"defs", "clippath", "mask", "symbol", "marker", "pattern", "title", "desc", "metadata", "style", "script"}

    def _walk(elem, parent_fill: str, parent_op: float, ptx: float, pty: float):
        tag = elem.tag.split("}")[-1].lower()
        if tag in skip_tags:
            return
        tx_l, ty_l = _parse_translate(elem.attrib.get("transform", ""))
        tx_cur, ty_cur = ptx + tx_l, pty + ty_l
        fill_attr = elem.attrib.get("fill", "").strip()
        style_attr = elem.attrib.get("style", "")
        if not fill_attr and style_attr:
            m = re.search(r"\bfill\s*:\s*([^;]+)", style_attr, re.IGNORECASE)
            if m:
                fill_attr = m.group(1).strip()
        cur_fill = fill_attr if fill_attr else parent_fill
        op_val = parent_op
        for op_key in ("opacity", "fill-opacity"):
            raw_op = elem.attrib.get(op_key)
            if raw_op is not None:
                try:
                    op_val *= max(0.0, min(1.0, float(raw_op)))
                except ValueError:
                    pass

        d_str = ""
        if tag == "path":
            d_str = elem.attrib.get("d", "")
        elif tag == "polygon":
            d_str = _polygon_points_to_path_d(elem.attrib.get("points", ""))
        elif tag == "rect":
            try:
                d_str = _rect_attrs_to_path_d(
                    float(elem.attrib.get("x", 0.0)),
                    float(elem.attrib.get("y", 0.0)),
                    float(elem.attrib.get("width", 0.0)),
                    float(elem.attrib.get("height", 0.0)),
                )
            except ValueError:
                d_str = ""

        if d_str:
            rgb = _parse_svg_color(cur_fill)
            if rgb is not None and op_val > 1e-3:
                rgb = clamp_rgb_to_floor(rgb, black_floor=black_floor, white_floor=white_floor)
                ass_d = parse_svg_path_advanced(
                    d_str,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    offset_x=offset_x + tx_cur * scale_x,
                    offset_y=offset_y + ty_cur * scale_y,
                    decimals=decimals,
                ).strip()
                if ass_d:
                    bb = _ass_drawing_bbox(ass_d)
                    shapes.append({
                        "drawing": ass_d,
                        "rgb": rgb,
                        "alpha": int(round((1.0 - op_val) * 255)),
                        "lab": _rgb_to_oklab(*rgb),
                        "bbox": bb,
                        "area": _bbox_area(bb),
                    })

        for child in elem:
            _walk(child, cur_fill, op_val, tx_cur, ty_cur)

    _walk(root, "", 1.0, 0.0, 0.0)
    return shapes


def coalesce_layered_shapes(
    shapes: list[dict],
    mode: str = "local",
    delta_e: float = 0.02,
    max_gap: float = 80.0,
    max_waste_ratio: float = 2.5,
) -> list[dict]:
    """Painter's-order-safe OKLab coalescing with optional spatial-locality bitmap guard."""
    if mode == "none":
        return [
            {"drawings": [s["drawing"]], "rgb": s["rgb"], "alpha": s["alpha"], "lab": s["lab"],
             "weight": s["area"], "bboxes": [s["bbox"]], "union_bbox": s["bbox"], "sum_area": s["area"]}
            for s in shapes
        ]

    groups = []
    for sh in shapes:
        target_idx = None
        if mode == "consecutive":
            if groups and groups[-1]["alpha"] == sh["alpha"] and _oklab_dist(groups[-1]["lab"], sh["lab"]) <= delta_e:
                target_idx = len(groups) - 1
        else:
            for idx in range(len(groups) - 1, -1, -1):
                g = groups[idx]
                if g["alpha"] == sh["alpha"] and _oklab_dist(g["lab"], sh["lab"]) <= delta_e:
                    if mode == "local":
                        u_bb = _union_bbox(g["union_bbox"], sh["bbox"])
                        u_area = _bbox_area(u_bb)
                        sum_area = g["sum_area"] + sh["area"]
                        gap = _bbox_gap(g["union_bbox"], sh["bbox"])
                        if gap <= max_gap and (u_area / sum_area) <= max_waste_ratio:
                            target_idx = idx
                            break
                    else:
                        target_idx = idx
                        break
                if any(_boxes_overlap(bb, sh["bbox"], pad=1.5) for bb in g["bboxes"]):
                    break

        if target_idx is not None:
            g = groups[target_idx]
            g["drawings"].append(sh["drawing"])
            g["bboxes"].append(sh["bbox"])
            g["union_bbox"] = _union_bbox(g["union_bbox"], sh["bbox"])
            g["sum_area"] += sh["area"]
            w_old, w_new = g["weight"], sh["area"]
            tot = w_old + w_new
            g["rgb"] = tuple(int(round((g["rgb"][k] * w_old + sh["rgb"][k] * w_new) / tot)) for k in range(3))
            g["lab"] = _rgb_to_oklab(*g["rgb"])
            g["weight"] = tot
        else:
            groups.append({
                "drawings": [sh["drawing"]],
                "rgb": sh["rgb"],
                "alpha": sh["alpha"],
                "lab": sh["lab"],
                "weight": sh["area"],
                "bboxes": [sh["bbox"]],
                "union_bbox": sh["bbox"],
                "sum_area": sh["area"],
            })
    return groups


def _rdp_simplify(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) <= 3:
        return pts
    p0, p1 = pts[0], pts[-1]
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    denom = math.hypot(dx, dy)
    best_d, best_i = -1.0, 0
    for i in range(1, len(pts) - 1):
        if denom < 1e-9:
            d = math.hypot(pts[i][0] - p0[0], pts[i][1] - p0[1])
        else:
            d = abs(dy * pts[i][0] - dx * pts[i][1] + p1[0] * p0[1] - p1[1] * p0[0]) / denom
        if d > best_d:
            best_d, best_i = d, i
    if best_d > eps:
        left = _rdp_simplify(pts[: best_i + 1], eps)
        right = _rdp_simplify(pts[best_i:], eps)
        return left[:-1] + right
    return [p0, p1]


def _poly_area_abs(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return abs(acc) * 0.5


def _trace_mask_contours(
    mask_bytes: bytes,
    w: int,
    h: int,
    ox: float,
    oy: float,
    eps: float = 1.2,
    min_area: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    decimals: int = 1,
    return_loops: bool = False,
):
    """Trace consistent-winding outer + hole boundary loops from a 1-byte binary mask."""
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for y in range(h):
        row_off = y * w
        for x in range(w):
            if not mask_bytes[row_off + x]:
                continue
            if y == 0 or not mask_bytes[(y - 1) * w + x]:
                edges.setdefault((x, y), []).append((x + 1, y))
            if x == w - 1 or not mask_bytes[row_off + x + 1]:
                edges.setdefault((x + 1, y), []).append((x + 1, y + 1))
            if y == h - 1 or not mask_bytes[(y + 1) * w + x]:
                edges.setdefault((x + 1, y + 1), []).append((x, y + 1))
            if x == 0 or not mask_bytes[row_off + x - 1]:
                edges.setdefault((x, y + 1), []).append((x, y))

    loops = []
    while edges:
        start = next(iter(edges))
        nxt = edges[start].pop()
        if not edges[start]:
            del edges[start]
        pts = [start]
        cur = nxt
        while cur != start and cur in edges:
            pts.append(cur)
            nxt_p = edges[cur].pop()
            if not edges[cur]:
                del edges[cur]
            cur = nxt_p
        if len(pts) >= 4:
            comp = [pts[0]]
            for i in range(1, len(pts)):
                prev = comp[-1]
                curr = pts[i]
                after = pts[(i + 1) % len(pts)]
                if (curr[0] - prev[0]) * (after[1] - curr[1]) != (curr[1] - prev[1]) * (after[0] - curr[0]):
                    comp.append(curr)
            if len(comp) >= 3:
                simp = _rdp_simplify(comp + [comp[0]], eps)[:-1]
                if len(simp) >= 3 and (min_area <= 0.0 or _poly_area_abs(simp) >= min_area):
                    loops.append(simp)

    def _fmt(v: float) -> str:
        if abs(v - round(v)) < 1e-6:
            return str(int(round(v)))
        return f"{v:.{decimals}f}".rstrip("0").rstrip(".")

    parts = []
    for lp in loops:
        coords = " ".join(f"{_fmt(x * scale_x + ox)} {_fmt(y * scale_y + oy)}" for x, y in lp[1:])
        parts.append(f"m {_fmt(lp[0][0] * scale_x + ox)} {_fmt(lp[0][1] * scale_y + oy)} l {coords} c")
    drawing = " ".join(parts)
    return (drawing, len(loops)) if return_loops else drawing


def convert_mask_to_ass(
    mask_path: str,
    channel: str = "auto",
    threshold: int = 128,
    invert: bool = False,
    simplify_eps: float = 1.2,
    min_area: float = 12.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    decimals: int = 1,
) -> dict:
    """Convert a PhotoCraft alpha/luma PNG mask into a clean nonzero-winding ASS contour string."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError("Pillow is required for mask-to-ass") from exc

    p = Path(mask_path)
    if not p.is_file():
        raise FileNotFoundError(f"Mask image not found: {p}")

    img = Image.open(p)
    w, h = img.size
    bands = img.getbands()
    use_alpha = False
    if channel == "alpha":
        if "A" not in bands:
            raise ValueError(f"Image {p} has no alpha channel (bands={bands}); use --channel luma")
        use_alpha = True
    elif channel == "auto":
        if "A" in bands:
            a_band = img.getchannel("A")
            lo, _hi = a_band.getextrema()
            use_alpha = lo < 255

    raw_band = img.getchannel("A") if use_alpha else img.convert("L")
    raw_bytes = raw_band.tobytes()
    thr = max(0, min(255, int(threshold)))
    if invert:
        bin_bytes = bytes(1 if b < thr else 0 for b in raw_bytes)
    else:
        bin_bytes = bytes(1 if b >= thr else 0 for b in raw_bytes)

    drawing, loop_count = _trace_mask_contours(
        bin_bytes,
        w,
        h,
        offset_x,
        offset_y,
        eps=simplify_eps,
        min_area=min_area,
        scale_x=scale_x,
        scale_y=scale_y,
        decimals=decimals,
        return_loops=True,
    )
    return {
        "drawing": drawing,
        "loop_count": loop_count,
        "width": w,
        "height": h,
        "channel_used": "alpha" if use_alpha else "luma",
        "threshold": thr,
        "invert": bool(invert),
    }


def mask_to_ass_subcommand(args):
    r"""Trace a raster alpha/luma mask PNG (e.g. PhotoCraft foreground occluder) into ASS \iclip/\clip/\p1."""
    try:
        res = convert_mask_to_ass(
            args.mask_file,
            channel=args.channel,
            threshold=args.threshold,
            invert=bool(args.invert),
            simplify_eps=args.simplify_eps,
            min_area=args.min_area,
            scale_x=args.scale_x,
            scale_y=args.scale_y,
            offset_x=args.offset_x,
            offset_y=args.offset_y,
            decimals=args.decimals,
        )
    except (ValueError, ImportError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    body = res["drawing"]
    if not body:
        print("Error: No mask contours survived threshold/min-area filtering.", file=sys.stderr)
        return 1

    if args.format == "clip":
        formatted = f"\\clip({body})"
    elif args.format == "iclip":
        formatted = f"\\iclip({body})"
    elif args.format == "dialogue":
        formatted = f"Dialogue: 0,{args.start},{args.end},{args.style},,0,0,0,,{{\\an7\\pos(0,0)\\p1}}{body}{{\\p0}}"
    else:
        formatted = body

    if args.out:
        out_p = Path(args.out)
        if out_p.exists() and not getattr(args, "force", False):
            print(f"Error: Output file already exists (pass --force to overwrite): {out_p}", file=sys.stderr)
            return 1
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(formatted + "\n", encoding="utf-8")
        aio = _load_agent_io()
        aio.emit_json({
            "status": "OK",
            "output": str(out_p),
            "format": args.format,
            "loop_count": res["loop_count"],
            "channel_used": res["channel_used"],
            "size": [res["width"], res["height"]],
        }, compact=bool(getattr(args, "compact", False)))
    else:
        print(formatted)
    return 0


def _sample_ass_polygons(drawing: str, curve_steps: int = 8) -> list[list[tuple[float, float]]]:
    tokens = drawing.split()
    polys = []
    cur: list[tuple[float, float]] = []
    i = 0
    cmd = "m"
    while i < len(tokens):
        t = tokens[i]
        if t in ("m", "l", "b", "c"):
            cmd = t
            i += 1
            if cmd == "c" and len(cur) >= 3:
                polys.append(cur)
                cur = []
            continue
        if cmd == "m" and i + 1 < len(tokens):
            if len(cur) >= 3:
                polys.append(cur)
            cur = [(float(tokens[i]), float(tokens[i + 1]))]
            cmd = "l"
            i += 2
        elif cmd == "l" and i + 1 < len(tokens):
            cur.append((float(tokens[i]), float(tokens[i + 1])))
            i += 2
        elif cmd == "b" and i + 5 < len(tokens) and cur:
            p0 = cur[-1]
            p1 = (float(tokens[i]), float(tokens[i + 1]))
            p2 = (float(tokens[i + 2]), float(tokens[i + 3]))
            p3 = (float(tokens[i + 4]), float(tokens[i + 5]))
            for s in range(1, curve_steps + 1):
                u = s / curve_steps
                iu = 1.0 - u
                x = iu**3 * p0[0] + 3 * iu**2 * u * p1[0] + 3 * iu * u**2 * p2[0] + u**3 * p3[0]
                y = iu**3 * p0[1] + 3 * iu**2 * u * p1[1] + 3 * iu * u**2 * p2[1] + u**3 * p3[1]
                cur.append((x, y))
            i += 6
        else:
            i += 1
    if len(cur) >= 3:
        polys.append(cur)
    return polys


def extract_union_silhouette_drawing(shapes: list[dict], simplify_eps: float = 1.2) -> str:
    """Build a clean, single-winding union outer silhouette (for Ink Clip / Contact Shadow)."""
    if not shapes:
        return ""
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise ImportError("Pillow is required for --emit-silhouette union contour tracing") from exc

    x0 = int(math.floor(min(sh["bbox"][0] for sh in shapes))) - 2
    y0 = int(math.floor(min(sh["bbox"][1] for sh in shapes))) - 2
    x1 = int(math.ceil(max(sh["bbox"][2] for sh in shapes))) + 3
    y1 = int(math.ceil(max(sh["bbox"][3] for sh in shapes))) + 3
    raw_w, raw_h = max(4, x1 - x0), max(4, y1 - y0)
    max_pixels = 16_000_000  # 16 MP cap (~16 MB L-mode) to prevent OOM on outlier coords
    scale = 1.0
    if raw_w * raw_h > max_pixels:
        scale = math.sqrt(max_pixels / float(raw_w * raw_h))
    w = max(4, int(math.ceil(raw_w * scale)))
    h = max(4, int(math.ceil(raw_h * scale)))
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for sh in shapes:
        for poly in _sample_ass_polygons(sh["drawing"]):
            shifted = [((px - x0) * scale, (py - y0) * scale) for px, py in poly]
            draw.polygon(shifted, fill=255)
    inv_scale = 1.0 / scale
    return _trace_mask_contours(
        img.tobytes(), w, h, x0, y0,
        eps=simplify_eps * scale,
        scale_x=inv_scale,
        scale_y=inv_scale,
    )


def _normalize_clip_tag(raw_clip: str) -> str:
    """Normalize a raw ASS drawing or \\clip/\\iclip string into a valid \\clip(...) / \\iclip(...) tag."""
    s = (raw_clip or "").strip()
    if s.startswith("{") and s.endswith("}"):
        s = s[1:-1].strip()
    if not s:
        raise ValueError("Empty --clip-drawing value")
    m_wrap = re.match(r"^\\(i?clip)\((.*)\)$", s, re.IGNORECASE | re.DOTALL)
    if m_wrap:
        tag_name = m_wrap.group(1).lower()
        body = m_wrap.group(2).strip()
    else:
        tag_name = "clip"
        body = s
    if not re.match(r"^m\s+[-+]?(?:\d*\.\d+|\d+)", body, re.IGNORECASE):
        body = f"m {body}"
    nums = re.findall(r"[-+]?(?:\d*\.\d+|\d+)", body)
    if len(nums) < 4:
        raise ValueError(f"Clip drawing must contain at least 2 points (4 numbers), got: {raw_clip!r}")
    return f"\\{tag_name}({body})"


def convert_svg_to_layered_ass(
    svg_source: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    decimals: int = 1,
    normalize_svg: bool = False,
    coalesce: str = "local",
    delta_e: float = 0.02,
    max_gap: float = 80.0,
    max_waste_ratio: float = 2.5,
    seam_bord: float = 0.35,
    black_floor: tuple[int, int, int] | None = None,
    white_floor: tuple[int, int, int] | None = None,
    emit_silhouette: bool = False,
    clip_tag: str = "",
    style: str = "Sign_3D",
    layer: int = 0,
    start: str = "0:00:00.00",
    end: str = "0:00:05.00",
) -> dict:
    """Compile a multi-color 3D/shaded SVG into painter's-order layered ASS Dialogue events."""
    svg_path = Path(svg_source)
    if svg_path.exists() and svg_path.is_file():
        content = svg_path.read_text(encoding="utf-8")
    else:
        content = str(svg_source)

    warnings = []
    if normalize_svg and "<svg" in content.lower():
        content, warn = normalize_svg_with_picosvg(content)
        if warn:
            warnings.append(warn)

    shapes = _extract_layered_svg_shapes(
        content,
        scale_x=scale_x,
        scale_y=scale_y,
        offset_x=offset_x,
        offset_y=offset_y,
        decimals=decimals,
        black_floor=black_floor,
        white_floor=white_floor,
    )
    if not shapes:
        raise ValueError("No filled <path>/<polygon>/<rect> shapes found in SVG for layered mode.")

    groups = coalesce_layered_shapes(
        shapes,
        mode=coalesce,
        delta_e=delta_e,
        max_gap=max_gap,
        max_waste_ratio=max_waste_ratio,
    )

    norm_clip = _normalize_clip_tag(clip_tag) if clip_tag else ""
    dialogue_lines = []
    for idx, g in enumerate(groups):
        bgr = _rgb_to_ass_bgr(g["rgb"])
        alpha_tag = f"\\1a&H{g['alpha']:02X}&" if g["alpha"] > 0 else ""
        if seam_bord > 0:
            bord_tag = f"\\3c{bgr}\\bord{seam_bord:.2f}"
            if g["alpha"] > 0:
                bord_tag += f"\\3a&H{g['alpha']:02X}&"
        else:
            bord_tag = "\\bord0"
        tags = f"{{\\an7\\pos(0,0)\\1c{bgr}{alpha_tag}{bord_tag}\\shad0{norm_clip}\\p1}}"
        drawing = " ".join(g["drawings"])
        dialogue_lines.append(
            f"Dialogue: {layer},{start},{end},{style},facet_{idx:03d},0,0,0,,{tags}{drawing}"
        )

    total_bbox_area = sum(_bbox_area(g["union_bbox"]) for g in groups)
    raster_budget_status = "WARN" if (len(dialogue_lines) > 40 or total_bbox_area > (1920 * 1080 * 4)) else "OK"
    if raster_budget_status == "WARN":
        warnings.append(
            f"libass raster budget warning: {len(dialogue_lines)} events, total bbox area {int(round(total_bbox_area))} px^2"
        )

    silhouette = ""
    if emit_silhouette:
        silhouette = extract_union_silhouette_drawing(shapes)

    return {
        "raw_shape_count": len(shapes),
        "event_count": len(dialogue_lines),
        "coalesce": coalesce,
        "seam_bord": seam_bord,
        "total_bbox_area_px2": round(total_bbox_area, 1),
        "raster_budget_status": raster_budget_status,
        "lines": dialogue_lines,
        "silhouette": silhouette,
        "clip_tag": norm_clip,
        "warnings": warnings,
    }


def _format_ass_document(dialogue_lines: list[str], style: str, play_res: str = "1920x1080", silhouette: str = "") -> str:
    parts = play_res.lower().split("x")
    rx, ry = (int(parts[0]), int(parts[1])) if len(parts) == 2 else (1920, 1080)
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {rx}",
        f"PlayResY: {ry}",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: {style},Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    if silhouette:
        header.append(f"Comment: 0,0:00:00.00,0:00:00.00,{style},union_silhouette,0,0,0,,\\clip({silhouette})")
    return "\n".join(header + dialogue_lines) + "\n"


def _resolve_svg_clip_tag(args) -> str:
    raw_clip = (getattr(args, "clip_drawing", None) or "").strip()
    clip_mask = (getattr(args, "clip_mask", None) or "").strip()
    if raw_clip and clip_mask:
        raise ValueError("Pass only one of --clip-drawing or --clip-mask, not both.")
    if raw_clip:
        return _normalize_clip_tag(raw_clip)
    if clip_mask:
        mres = convert_mask_to_ass(
            clip_mask,
            scale_x=args.scale_x,
            scale_y=args.scale_y,
            offset_x=args.offset_x,
            offset_y=args.offset_y,
            decimals=args.decimals,
        )
        return _normalize_clip_tag(mres["drawing"])
    return ""


def svg_to_ass_subcommand(args):
    """Process SVG, stdin ('-'), or batch directory from VectorCraft into ASS drawing, clip, or layered 3D events."""
    try:
        clip_tag = _resolve_svg_clip_tag(args)
    except (ValueError, ImportError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    batch_dir = getattr(args, "batch_dir", None)
    if batch_dir:
        in_dir = Path(batch_dir)
        if not in_dir.is_dir():
            print(f"Error: --batch-dir not found: {in_dir}", file=sys.stderr)
            return 1
        out_dir = Path(args.out) if getattr(args, "out", None) else in_dir / "ass_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        svg_files = sorted(in_dir.glob("*.svg"))
        if not svg_files:
            print(f"Error: No .svg files found in {in_dir}", file=sys.stderr)
            return 1
        try:
            bf = _parse_rgb_triplet(getattr(args, "black_floor", None))
            wf = _parse_rgb_triplet(getattr(args, "white_floor", None))
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        items = []
        max_events = 0
        warn_count = 0
        for sf in svg_files:
            out_ass = out_dir / f"{sf.stem}.ass"
            if out_ass.exists() and not getattr(args, "force", False):
                print(f"Error: Output file already exists (pass --force to overwrite): {out_ass}", file=sys.stderr)
                return 1
            try:
                if getattr(args, "mode", "single") == "layered":
                    res = convert_svg_to_layered_ass(
                        str(sf),
                        scale_x=args.scale_x,
                        scale_y=args.scale_y,
                        offset_x=args.offset_x,
                        offset_y=args.offset_y,
                        decimals=args.decimals,
                        normalize_svg=getattr(args, "normalize_svg", False),
                        coalesce=getattr(args, "coalesce", "local"),
                        delta_e=getattr(args, "delta_e", 0.02),
                        max_gap=getattr(args, "max_gap", 80.0),
                        max_waste_ratio=getattr(args, "max_waste", 2.5),
                        seam_bord=getattr(args, "seam_bord", 0.35),
                        black_floor=bf,
                        white_floor=wf,
                        emit_silhouette=bool(getattr(args, "emit_silhouette", False)),
                        clip_tag=clip_tag,
                        style=args.style,
                        layer=getattr(args, "layer", 0),
                        start=args.start,
                        end=args.end,
                    )
                    doc_text = _format_ass_document(
                        res["lines"],
                        style=args.style,
                        play_res=getattr(args, "play_res", "1920x1080"),
                        silhouette=res["silhouette"],
                    )
                    out_ass.write_text(doc_text, encoding="utf-8")
                    max_events = max(max_events, res["event_count"])
                    if res.get("raster_budget_status") == "WARN":
                        warn_count += 1
                    items.append({
                        "svg": sf.name,
                        "ass": str(out_ass),
                        "event_count": res["event_count"],
                        "raster_budget_status": res.get("raster_budget_status", "OK"),
                    })
                else:
                    res = convert_svg_to_ass(
                        str(sf),
                        scale_x=args.scale_x,
                        scale_y=args.scale_y,
                        offset_x=args.offset_x,
                        offset_y=args.offset_y,
                        decimals=args.decimals,
                        parser_mode=getattr(args, "parser", "auto"),
                        normalize_svg=getattr(args, "normalize_svg", False),
                    )
                    pos_tag = f"\\pos({args.offset_x},{args.offset_y})" if args.offset_x or args.offset_y else ""
                    line = f"Dialogue: 0,{args.start},{args.end},{args.style},,0,0,0,,{{{pos_tag}{clip_tag}\\p1}}{res['drawing']}{{\\p0}}"
                    out_ass.write_text(
                        _format_ass_document([line], style=args.style, play_res=getattr(args, "play_res", "1920x1080")),
                        encoding="utf-8",
                    )
                    max_events = max(max_events, 1)
                    items.append({"svg": sf.name, "ass": str(out_ass), "event_count": 1})
            except (ValueError, ImportError, OSError) as exc:
                print(f"Error processing {sf.name}: {exc}", file=sys.stderr)
                return 1
        aio = _load_agent_io()
        aio.emit_json({
            "status": "OK",
            "batch_dir": str(in_dir),
            "out_dir": str(out_dir),
            "file_count": len(items),
            "max_event_count": max_events,
            "raster_budget_warnings": warn_count,
            "items": items,
        }, compact=bool(getattr(args, "compact", False)))
        return 0

    svg_input = (args.svg_file or "").strip()
    if not svg_input:
        print("Error: supply an SVG file/path, '-' for stdin, or --batch-dir.", file=sys.stderr)
        return 1
    if svg_input == "-":
        svg_input = sys.stdin.read()
        if not svg_input.strip():
            print("Error: stdin is empty for svg-to-ass -", file=sys.stderr)
            return 1

    mode = getattr(args, "mode", "single")
    if mode == "layered":
        try:
            bf = _parse_rgb_triplet(getattr(args, "black_floor", None))
            wf = _parse_rgb_triplet(getattr(args, "white_floor", None))
            res = convert_svg_to_layered_ass(
                svg_input,
                scale_x=args.scale_x,
                scale_y=args.scale_y,
                offset_x=args.offset_x,
                offset_y=args.offset_y,
                decimals=args.decimals,
                normalize_svg=getattr(args, "normalize_svg", False),
                coalesce=getattr(args, "coalesce", "local"),
                delta_e=getattr(args, "delta_e", 0.02),
                max_gap=getattr(args, "max_gap", 80.0),
                max_waste_ratio=getattr(args, "max_waste", 2.5),
                seam_bord=getattr(args, "seam_bord", 0.35),
                black_floor=bf,
                white_floor=wf,
                emit_silhouette=bool(getattr(args, "emit_silhouette", False)),
                clip_tag=clip_tag,
                style=args.style,
                layer=getattr(args, "layer", 0),
                start=args.start,
                end=args.end,
            )
        except (ValueError, ImportError, OSError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        for w in res["warnings"]:
            print(f"Warning: {w}", file=sys.stderr)

        out_file = getattr(args, "out", None)
        if out_file:
            out_p = Path(out_file)
            if out_p.exists() and not getattr(args, "force", False):
                print(f"Error: Output file already exists (pass --force to overwrite): {out_p}", file=sys.stderr)
                return 1
            out_p.parent.mkdir(parents=True, exist_ok=True)
            doc_text = _format_ass_document(
                res["lines"],
                style=args.style,
                play_res=getattr(args, "play_res", "1920x1080"),
                silhouette=res["silhouette"],
            )
            out_p.write_text(doc_text, encoding="utf-8")
            aio = _load_agent_io()
            aio.emit_json({
                "status": "OK",
                "output": str(out_p),
                "raw_shape_count": res["raw_shape_count"],
                "event_count": res["event_count"],
                "coalesce": res["coalesce"],
                "seam_bord": res["seam_bord"],
                "total_bbox_area_px2": res["total_bbox_area_px2"],
                "raster_budget_status": res["raster_budget_status"],
                "has_silhouette": bool(res["silhouette"]),
                "has_clip": bool(res["clip_tag"]),
            }, compact=bool(getattr(args, "compact", False)))
        else:
            if res["silhouette"]:
                print(f"Comment: 0,0:00:00.00,0:00:00.00,{args.style},union_silhouette,0,0,0,,\\clip({res['silhouette']})")
            print("\n".join(res["lines"]))
        return 0

    try:
        res = convert_svg_to_ass(
            svg_input,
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
        formatted = f"\\clip({body})"
    elif args.format == "iclip":
        formatted = f"\\iclip({body})"
    elif args.format == "dialogue":
        pos_tag = f"\\pos({args.offset_x},{args.offset_y})" if args.offset_x or args.offset_y else ""
        formatted = f"Dialogue: 0,{args.start},{args.end},{args.style},,0,0,0,,{{{pos_tag}{clip_tag}\\p1}}{body}{{\\p0}}"
    else:
        formatted = body

    out_file = getattr(args, "out", None)
    if out_file:
        out_p = Path(out_file)
        if out_p.exists() and not getattr(args, "force", False):
            print(f"Error: Output file already exists (pass --force to overwrite): {out_p}", file=sys.stderr)
            return 1
        out_p.parent.mkdir(parents=True, exist_ok=True)
        if args.format == "dialogue" and out_p.suffix.lower() == ".ass":
            out_p.write_text(
                _format_ass_document([formatted], style=args.style, play_res=getattr(args, "play_res", "1920x1080")),
                encoding="utf-8",
            )
        else:
            out_p.write_text(formatted + "\n", encoding="utf-8")
        aio = _load_agent_io()
        aio.emit_json({
            "status": "OK",
            "output": str(out_p),
            "mode": "single",
            "format": args.format,
        }, compact=bool(getattr(args, "compact", False)))
    else:
        print(formatted)
    return 0


def _find_effectcraft_bin():
    return _find_binary("effectcraft-cli", "/usr/bin/effectcraft-cli", "/snap/bin/effectcraft.cli", "effectcraft.cli")


def _js_resolve_layer(layer_arg, fallback_name: str | None = None) -> str:
    """Build ExtendScript snippet resolving a layer by name first, then 1-based integer index if numeric."""
    raw = str(layer_arg).strip()
    lines = [f"var layer = comp.layer({json.dumps(raw)});"]
    if raw.isdigit():
        idx = int(raw)
        if idx >= 1:
            lines.append(f"if (!layer && {idx} <= comp.numLayers) {{ layer = comp.layer({idx}); }}")
    if fallback_name:
        lines.append(f"if (!layer) {{ layer = comp.layer({json.dumps(fallback_name)}); }}")
    return " ".join(lines)


def extract_keyframes_subcommand(args):
    """Extract layer properties from EffectCraft via ExtendScript CLI."""
    ec_bin = _find_effectcraft_bin()
    if not ec_bin:
        print("Error: effectcraft-cli not found.", file=sys.stderr)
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
        {_js_resolve_layer(args.layer)}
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
        ec_bin = _find_effectcraft_bin()
        if not ec_bin:
            print("Error: effectcraft-cli not found and --ec-png was not supplied.", file=sys.stderr)
            return 1
        ref_dir = get_snap_workdir("effectcraft") if "/snap/" in ec_bin else out_dir
        ec_png = ref_dir / f"ec_ref_{time_ms}ms.png"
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
    ass_png = rgba_dir / f"render_0000_{time_ms}.png"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import libass_render

    renderer = None
    try:
        size = libass_render.dimensions(args.size)
        doc = libass_render.Document.read(Path(args.ass).resolve())
        content = "".join(doc.lines).encode("utf-8")
        renderer = libass_render.Renderer(size, size, list(args.font_dir or []), None, 0)
        renderer.load(content)
        rgba_dir.mkdir(parents=True, exist_ok=True)
        head, sample = renderer.render(time_ms)
        renderer.png(head, ass_png)
        sample["png"] = str(ass_png.resolve())
        rep_payload = {
            "ass": str(Path(args.ass).resolve()),
            "ass_sha256": doc.sha256,
            "size": list(size),
            "fonts": renderer.fonts,
            "diagnostics": renderer.diagnostics(),
            "samples": [sample],
        }
        render_rep.write_text(json.dumps(rep_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, AttributeError) as exc:
        print(f"Error rendering ASS via libass_render: {exc}", file=sys.stderr)
        return 2
    finally:
        if renderer is not None:
            renderer.close()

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
    aio = _load_agent_io()
    aio.emit_json(diff_report, compact=bool(getattr(args, "compact", False)))
    return 0


def _fmt_coord(v: float, decimals: int = 1) -> str:
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    return f"{v:.{decimals}f}".rstrip("0").rstrip(".")


def ae_mask_shape_to_ass(
    shape: dict,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    decimals: int = 1,
) -> str:
    """Convert an EffectCraft/AE Mask Path shape ({vertices, inTangents, outTangents, closed}) to ASS Bezier drawing."""
    verts = shape.get("vertices") or []
    if len(verts) < 2:
        return ""
    in_t = shape.get("inTangents") or [[0.0, 0.0]] * len(verts)
    out_t = shape.get("outTangents") or [[0.0, 0.0]] * len(verts)
    closed = bool(shape.get("closed", True))

    def _pt(xy):
        return (float(xy[0]) * scale_x + offset_x, float(xy[1]) * scale_y + offset_y)

    def _tan(xy):
        return (float(xy[0]) * scale_x, float(xy[1]) * scale_y)

    p0 = _pt(verts[0])
    tokens = ["m", _fmt_coord(p0[0], decimals), _fmt_coord(p0[1], decimals)]
    n = len(verts)
    seg_count = n if closed else n - 1
    last_cmd = "m"
    for i in range(seg_count):
        j = (i + 1) % n
        pa = _pt(verts[i])
        pb = _pt(verts[j])
        oa = _tan(out_t[i]) if i < len(out_t) else (0.0, 0.0)
        ib = _tan(in_t[j]) if j < len(in_t) else (0.0, 0.0)
        if abs(oa[0]) < 1e-4 and abs(oa[1]) < 1e-4 and abs(ib[0]) < 1e-4 and abs(ib[1]) < 1e-4:
            if last_cmd != "l":
                tokens.append("l")
                last_cmd = "l"
            tokens.extend([_fmt_coord(pb[0], decimals), _fmt_coord(pb[1], decimals)])
        else:
            c1 = (pa[0] + oa[0], pa[1] + oa[1])
            c2 = (pb[0] + ib[0], pb[1] + ib[1])
            if last_cmd != "b":
                tokens.append("b")
                last_cmd = "b"
            tokens.extend([
                _fmt_coord(c1[0], decimals), _fmt_coord(c1[1], decimals),
                _fmt_coord(c2[0], decimals), _fmt_coord(c2[1], decimals),
                _fmt_coord(pb[0], decimals), _fmt_coord(pb[1], decimals),
            ])
    if closed:
        tokens.append("c")
    return " ".join(tokens)


def _masks_max_drift(shapes_a: list[dict], shapes_b: list[dict]) -> float:
    if len(shapes_a) != len(shapes_b):
        return float("inf")
    max_d = 0.0
    for sa, sb in zip(shapes_a, shapes_b):
        va = sa.get("vertices") or []
        vb = sb.get("vertices") or []
        if len(va) != len(vb):
            return float("inf")
        for pa, pb in zip(va, vb):
            d = math.hypot(float(pa[0]) - float(pb[0]), float(pa[1]) - float(pb[1]))
            if d > max_d:
                max_d = d
    return max_d


def _run_effectcraft_json_script(project: str | None, script_code: str, demo: bool = False):
    ec_bin = _find_effectcraft_bin()
    if not ec_bin:
        raise FileNotFoundError("effectcraft-cli not found.")
    cmd = [ec_bin]
    if demo:
        cmd.append("--demo")
    elif project:
        cmd.extend(["--project", str(Path(project).resolve())])
    cmd.extend(["script", "--eval", script_code])
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    json_line = None
    for ln in reversed(lines):
        if ln.startswith("[") or ln.startswith("{"):
            json_line = ln
            break
    if not json_line:
        raise RuntimeError(f"EffectCraft script produced no JSON. stderr={proc.stderr.strip()} stdout={proc.stdout.strip()}")
    data = json.loads(json_line)
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(f"EffectCraft error: {data['error']}")
    return data


def extract_masks_subcommand(args):
    """Extract animated Bezier Mask Path keyframes (e.g. Roto Brush + layer.autoTrace) into deduped ASS \\iclip/\\clip lines."""
    if args.masks_json:
        src = Path(args.masks_json)
        if not src.is_file():
            print(f"Error: masks JSON not found: {src}", file=sys.stderr)
            return 1
        samples = json.loads(src.read_text(encoding="utf-8"))
    else:
        if not args.project and not getattr(args, "demo", False):
            print("Error: supply either --masks-json or --project for extract-masks.", file=sys.stderr)
            return 1
        script_code = f"""
        var comp = app.project.activeItem;
        if (!comp && app.project.items.length > 0) {{
            for (var i = 1; i <= app.project.items.length; i++) {{
                if (app.project.items[i] instanceof CompItem) {{ comp = app.project.items[i]; break; }}
            }}
        }}
        if (!comp) {{ writeLn(JSON.stringify({{"error": "No composition found"}})); }}
        else {{
            {_js_resolve_layer(args.layer)}
            var masks = layer ? layer.property("Masks") : null;
            if (!masks || masks.numProperties < 1) {{
                writeLn(JSON.stringify({{"error": "No Masks found on layer"}}));
            }} else {{
                var start = {args.start_s}, end = {args.end_s}, dt = 1.0 / {args.fps};
                var out = [];
                for (var t = start; t <= end + 0.0001; t += dt) {{
                    var shapes = [];
                    for (var m = 1; m <= masks.numProperties; m++) {{
                        var mp = masks.property(m).property("Mask Path");
                        if (mp) {{
                            var s = mp.valueAtTime(t, false);
                            shapes.push({{"vertices": s.vertices, "inTangents": s.inTangents, "outTangents": s.outTangents, "closed": s.closed}});
                        }}
                    }}
                    out.push({{"time": parseFloat(t.toFixed(4)), "masks": shapes}});
                }}
                writeLn(JSON.stringify(out));
            }}
        }}
        """
        try:
            samples = _run_effectcraft_json_script(args.project, script_code, demo=bool(getattr(args, "demo", False)))
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if not isinstance(samples, list) or not samples:
        print("Error: mask samples list is empty.", file=sys.stderr)
        return 1

    frame_dt = 1.0 / max(1e-3, float(args.fps))
    spans = []
    for idx, rec in enumerate(samples):
        t_start = float(rec.get("time", idx * frame_dt))
        t_end = float(samples[idx + 1].get("time", t_start + frame_dt)) if idx + 1 < len(samples) else t_start + frame_dt
        masks = rec.get("masks") if "masks" in rec else ([rec["shape"]] if "shape" in rec else [])
        if spans and _masks_max_drift(spans[-1]["masks"], masks) <= float(args.dedupe_tol):
            spans[-1]["t_end"] = t_end
        else:
            spans.append({"t_start": t_start, "t_end": t_end, "masks": masks})

    lines = []
    for sp in spans:
        drawings = [
            ae_mask_shape_to_ass(
                m,
                scale_x=args.scale_x,
                scale_y=args.scale_y,
                offset_x=args.offset_x,
                offset_y=args.offset_y,
                decimals=args.decimals,
            )
            for m in sp["masks"]
        ]
        body = " ".join(d for d in drawings if d)
        if not body:
            continue
        if args.format == "iclip":
            tag = f"\\iclip({body})"
        elif args.format == "clip":
            tag = f"\\clip({body})"
        else:
            tag = body
        if args.format in ("iclip", "clip"):
            lines.append(
                f"Dialogue: {args.layer_idx},{_sec_to_ass(sp['t_start'])},{_sec_to_ass(sp['t_end'])},{args.style},,0,0,0,,{{{tag}}}{args.text}"
            )
        else:
            lines.append(
                f"Dialogue: {args.layer_idx},{_sec_to_ass(sp['t_start'])},{_sec_to_ass(sp['t_end'])},{args.style},,0,0,0,,{{\\an7\\pos(0,0)\\p1}}{body}{{\\p0}}"
            )

    if args.out:
        out_p = Path(args.out)
        if out_p.exists() and not getattr(args, "force", False):
            print(f"Error: Output file already exists (pass --force to overwrite): {out_p}", file=sys.stderr)
            return 1
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(_format_ass_document(lines, style=args.style, play_res=args.play_res), encoding="utf-8")
        aio = _load_agent_io()
        aio.emit_json({
            "status": "OK",
            "output": str(out_p),
            "raw_frames": len(samples),
            "deduped_spans": len(lines),
            "dedupe_tol_px": float(args.dedupe_tol),
            "format": args.format,
        }, compact=bool(getattr(args, "compact", False)))
    else:
        print("\n".join(lines))
    return 0


def extract_cornerpin_subcommand(args):
    """Convert EffectCraft 4-corner perspective pin samples (CC Power Pin / Corner Pin) into ASS 3D perspective tags."""
    if args.pins_json:
        src = Path(args.pins_json)
        if not src.is_file():
            print(f"Error: pins JSON not found: {src}", file=sys.stderr)
            return 1
        samples = json.loads(src.read_text(encoding="utf-8"))
    else:
        if not args.project and not getattr(args, "demo", False):
            print("Error: supply either --pins-json or --project for extract-cornerpin.", file=sys.stderr)
            return 1
        script_code = f"""
        var comp = app.project.activeItem;
        if (!comp && app.project.items.length > 0) {{
            for (var i = 1; i <= app.project.items.length; i++) {{
                if (app.project.items[i] instanceof CompItem) {{ comp = app.project.items[i]; break; }}
            }}
        }}
        if (!comp) {{ writeLn(JSON.stringify({{"error": "No composition found"}})); }}
        else {{
            {_js_resolve_layer(args.layer)}
            var fx = layer ? layer.property("Effects") : null;
            var pin = fx ? (fx.property("CC Power Pin") || fx.property("Corner Pin") || fx.property(1)) : null;
            if (!pin) {{ writeLn(JSON.stringify({{"error": "No Corner Pin / CC Power Pin effect found"}})); }}
            else {{
                var start = {args.start_s}, end = {args.end_s}, dt = 1.0 / {args.fps};
                var out = [];
                for (var t = start; t <= end + 0.0001; t += dt) {{
                    var tl = (pin.property("Top Left") || pin.property("Upper Left")).valueAtTime(t, false);
                    var tr = (pin.property("Top Right") || pin.property("Upper Right")).valueAtTime(t, false);
                    var br = (pin.property("Bottom Right") || pin.property("Lower Right")).valueAtTime(t, false);
                    var bl = (pin.property("Bottom Left") || pin.property("Lower Left")).valueAtTime(t, false);
                    out.push({{"time": parseFloat(t.toFixed(4)), "tl": [tl[0], tl[1]], "tr": [tr[0], tr[1]], "br": [br[0], br[1]], "bl": [bl[0], bl[1]]}});
                }}
                writeLn(JSON.stringify(out));
            }}
        }}
        """
        try:
            samples = _run_effectcraft_json_script(args.project, script_code, demo=bool(getattr(args, "demo", False)))
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if not isinstance(samples, list) or not samples:
        print("Error: corner-pin samples list is empty.", file=sys.stderr)
        return 1

    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import motion_studio
    except ImportError:
        motion_studio = None

    def _solve_quad_pure_python(quad_pts, rw, rh, cam_d):
        tl, tr, br, bl = quad_pts
        ox = (tl[0] + tr[0] + br[0] + bl[0]) * 0.25
        oy = (tl[1] + tr[1] + br[1] + bl[1]) * 0.25
        top_vec = (tr[0] - tl[0], tr[1] - tl[1])
        bot_vec = (br[0] - bl[0], br[1] - bl[1])
        left_vec = (bl[0] - tl[0], bl[1] - tl[1])
        right_vec = (br[0] - tr[0], br[1] - tr[1])
        avg_w = 0.5 * (math.hypot(*top_vec) + math.hypot(*bot_vec))
        avg_h = 0.5 * (math.hypot(*left_vec) + math.hypot(*right_vec))
        frz = -math.degrees(math.atan2(0.5 * (top_vec[1] + bot_vec[1]), 0.5 * (top_vec[0] + bot_vec[0])))
        lh, rh_len = max(1e-6, math.hypot(*left_vec)), max(1e-6, math.hypot(*right_vec))
        tw, bw = max(1e-6, math.hypot(*top_vec)), max(1e-6, math.hypot(*bot_vec))
        fry = math.degrees(math.atan2((rh_len - lh) * cam_d / max(1.0, avg_w), cam_d))
        frx = math.degrees(math.atan2((bw - tw) * cam_d / max(1.0, avg_h), cam_d))
        sx = (avg_w / max(1e-6, rw)) * 100.0
        sy = (avg_h / max(1e-6, rh)) * 100.0
        dot = top_vec[0] * left_vec[0] + top_vec[1] * left_vec[1]
        cross = top_vec[0] * left_vec[1] - top_vec[1] * left_vec[0]
        fax = (dot / cross) if abs(cross) > 1e-6 else 0.0
        tag_str = (
            f"\\an7\\pos({tl[0]:.2f},{tl[1]:.2f})\\org({ox:.2f},{oy:.2f})"
            f"\\fscx{sx:.2f}\\fscy{sy:.2f}\\fax{fax:.4f}"
            f"\\frx{frx:.2f}\\fry{fry:.2f}\\frz{frz:.2f}"
        )
        return {"ass_tag_block": "{" + tag_str + "}", "z_plane_residual": 0.0}

    frame_dt = 1.0 / max(1e-3, float(args.fps))
    ref_w, ref_h = float(args.ref_size[0]), float(args.ref_size[1])
    lines = []
    max_residual = 0.0
    solver_backend = "motion_studio"
    for idx, rec in enumerate(samples):
        t_start = float(rec.get("time", idx * frame_dt))
        t_end = float(samples[idx + 1].get("time", t_start + frame_dt)) if idx + 1 < len(samples) else t_start + frame_dt
        if "quad" in rec and len(rec["quad"]) == 8:
            q_flat = [float(v) for v in rec["quad"]]
            quad = [q_flat[0:2], q_flat[2:4], q_flat[4:6], q_flat[6:8]]
        else:
            quad = [
                [float(rec["tl"][0]), float(rec["tl"][1])],
                [float(rec["tr"][0]), float(rec["tr"][1])],
                [float(rec["br"][0]), float(rec["br"][1])],
                [float(rec["bl"][0]), float(rec["bl"][1])],
            ]
        try:
            if motion_studio is None:
                raise ImportError("motion_studio unavailable")
            solved = motion_studio.solve_ass_perspective_quad(
                quad,
                ref_w=ref_w,
                ref_h=ref_h,
                camera_dist=float(args.camera_dist),
                org_mode=args.org_mode,
            )
        except (ValueError, ImportError):
            solver_backend = "pure_python_fallback"
            solved = _solve_quad_pure_python(quad, ref_w, ref_h, float(args.camera_dist))
        max_residual = max(max_residual, float(solved.get("z_plane_residual", 0.0)))
        lines.append(
            f"Dialogue: {args.layer_idx},{_sec_to_ass(t_start)},{_sec_to_ass(t_end)},{args.style},,0,0,0,,{solved['ass_tag_block']}{args.text}"
        )

    if args.out:
        out_p = Path(args.out)
        if out_p.exists() and not getattr(args, "force", False):
            print(f"Error: Output file already exists (pass --force to overwrite): {out_p}", file=sys.stderr)
            return 1
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(_format_ass_document(lines, style=args.style, play_res=args.play_res), encoding="utf-8")
        aio = _load_agent_io()
        aio.emit_json({
            "status": "OK",
            "output": str(out_p),
            "frame_count": len(lines),
            "max_z_plane_residual": round(max_residual, 6),
            "org_mode": args.org_mode,
            "solver_backend": solver_backend,
        }, compact=bool(getattr(args, "compact", False)))
    else:
        print("\n".join(lines))
    return 0


def extract_audio_kfx_subcommand(args):
    """Compile EffectCraft keys.audioToKeyframes amplitude data into beat-reactive ASS KFX tags."""
    if args.audio_json:
        src = Path(args.audio_json)
        if not src.is_file():
            print(f"Error: audio JSON not found: {src}", file=sys.stderr)
            return 1
        samples = json.loads(src.read_text(encoding="utf-8"))
    else:
        if not args.project and not getattr(args, "demo", False):
            print("Error: supply either --audio-json or --project for extract-audio-kfx.", file=sys.stderr)
            return 1
        script_code = f"""
        var comp = app.project.activeItem;
        if (!comp && app.project.items.length > 0) {{
            for (var i = 1; i <= app.project.items.length; i++) {{
                if (app.project.items[i] instanceof CompItem) {{ comp = app.project.items[i]; break; }}
            }}
        }}
        if (!comp) {{ writeLn(JSON.stringify({{"error": "No composition found"}})); }}
        else {{
            {_js_resolve_layer(args.layer, fallback_name="Audio Amplitude")}
            var fx = layer ? layer.property("Effects") : null;
            var both = fx ? (fx.property("Both Channels") || fx.property(1)) : null;
            var slider = both ? both.property("Slider") : null;
            if (!slider) {{ writeLn(JSON.stringify({{"error": "Audio Amplitude Both Channels slider not found"}})); }}
            else {{
                var start = {args.start_s}, end = {args.end_s}, dt = 1.0 / {args.fps};
                var out = [];
                for (var t = start; t <= end + 0.0001; t += dt) {{
                    out.push({{"time": parseFloat(t.toFixed(4)), "value": parseFloat(slider.valueAtTime(t, false).toFixed(4))}});
                }}
                writeLn(JSON.stringify(out));
            }}
        }}
        """
        try:
            samples = _run_effectcraft_json_script(args.project, script_code, demo=bool(getattr(args, "demo", False)))
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if not isinstance(samples, list) or len(samples) < 2:
        print("Error: audio samples must contain at least 2 points.", file=sys.stderr)
        return 1

    times = [float(s.get("time", 0.0)) for s in samples]
    vals = [float(s.get("value", s.get("both", 0.0))) for s in samples]
    v_lo = min(vals) if args.floor is None else float(args.floor)
    v_hi = max(vals) if args.ceil is None else float(args.ceil)
    span = max(1e-9, v_hi - v_lo)
    norm = [max(0.0, min(1.0, (v - v_lo) / span)) for v in vals]

    def _tag_for_level(lvl: float) -> str:
        parts = []
        if args.target in ("scale", "both"):
            sc = args.base_scale + lvl * (args.peak_scale - args.base_scale)
            parts.append(f"\\fscx{sc:.1f}\\fscy{sc:.1f}")
        if args.target in ("blur", "both"):
            bl = args.base_blur + lvl * (args.peak_blur - args.base_blur)
            parts.append(f"\\blur{bl:.2f}")
        if args.target == "alpha":
            al = int(round((1.0 - lvl) * 160))
            parts.append(f"\\alpha&H{al:02X}&")
        return "".join(parts)

    peaks_ms = []
    if args.mode == "fbf":
        frame_dt = 1.0 / max(1e-3, float(args.fps))
        lines = []
        for i in range(len(samples)):
            t1 = times[i]
            t2 = times[i + 1] if i + 1 < len(samples) else t1 + frame_dt
            lines.append(
                f"Dialogue: {args.layer_idx},{_sec_to_ass(t1)},{_sec_to_ass(t2)},{args.style},,0,0,0,,{{{_tag_for_level(norm[i])}}}{args.text}"
            )
    else:
        t0 = times[0]
        t_end = times[-1]
        min_gap = int(args.min_gap_ms)
        last_peak = -10**9
        for i in range(len(norm)):
            is_local_max = (i == 0 or norm[i] >= norm[i - 1]) and (i == len(norm) - 1 or norm[i] >= norm[i + 1])
            if is_local_max and norm[i] >= float(args.threshold):
                rel_ms = int(round((times[i] - t0) * 1000))
                if rel_ms - last_peak >= min_gap:
                    peaks_ms.append(rel_ms)
                    last_peak = rel_ms
        base_tag = _tag_for_level(0.0)
        peak_tag = _tag_for_level(1.0)
        t_segs = []
        for pm in peaks_ms:
            a0 = max(0, pm - int(args.attack_ms))
            d1 = pm + int(args.decay_ms)
            t_segs.append(f"\\t({a0},{pm},{peak_tag})\\t({pm},{d1},{base_tag})")
        lines = [
            f"Dialogue: {args.layer_idx},{_sec_to_ass(t0)},{_sec_to_ass(t_end)},{args.style},,0,0,0,,{{{base_tag}{''.join(t_segs)}}}{args.text}"
        ]

    if args.out:
        out_p = Path(args.out)
        if out_p.exists() and not getattr(args, "force", False):
            print(f"Error: Output file already exists (pass --force to overwrite): {out_p}", file=sys.stderr)
            return 1
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(_format_ass_document(lines, style=args.style, play_res=args.play_res), encoding="utf-8")
        aio = _load_agent_io()
        aio.emit_json({
            "status": "OK",
            "output": str(out_p),
            "mode": args.mode,
            "target": args.target,
            "sample_count": len(samples),
            "peak_count": len(peaks_ms),
            "peaks_ms": peaks_ms,
            "event_count": len(lines),
        }, compact=bool(getattr(args, "compact", False)))
    else:
        print("\n".join(lines))
    return 0


VI_REQUIRED_CHARS = (
    "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
    "ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴĐ"
)


def _read_ttf_cmap_codepoints(font_p: Path) -> set[int]:
    """Read Unicode codepoints from a TTF/OTF font using fontTools if available, else pure-Python cmap parser."""
    try:
        from fontTools.ttLib import TTFont
        tt = TTFont(str(font_p), fontNumber=0)
        try:
            return set((tt.getBestCmap() or {}).keys())
        finally:
            tt.close()
    except ImportError:
        pass
    import struct
    data = font_p.read_bytes()
    if len(data) < 12:
        return set()
    sfnt_off = 0
    if data[:4] == b"ttcf":
        sfnt_off = struct.unpack_from(">I", data, 12)[0]
    num_tables = struct.unpack_from(">H", data, sfnt_off + 4)[0]
    cmap_off = None
    for i in range(num_tables):
        rec_off = sfnt_off + 12 + i * 16
        if data[rec_off : rec_off + 4] == b"cmap":
            cmap_off = struct.unpack_from(">I", data, rec_off + 8)[0]
            break
    if cmap_off is None:
        return set()
    num_sub = struct.unpack_from(">H", data, cmap_off + 2)[0]
    cps: set[int] = set()
    for i in range(num_sub):
        sub_rec = cmap_off + 4 + i * 8
        plat, enc, rel_off = struct.unpack_from(">HHI", data, sub_rec)
        if plat not in (0, 3):
            continue
        st = cmap_off + rel_off
        fmt = struct.unpack_from(">H", data, st)[0]
        if fmt == 4:
            seg_count = struct.unpack_from(">H", data, st + 6)[0] // 2
            end_off = st + 14
            start_off = end_off + seg_count * 2 + 2
            delta_off = start_off + seg_count * 2
            range_off = delta_off + seg_count * 2
            for s in range(seg_count):
                end_c = struct.unpack_from(">H", data, end_off + s * 2)[0]
                start_c = struct.unpack_from(">H", data, start_off + s * 2)[0]
                if start_c == 0xFFFF:
                    continue
                delta = struct.unpack_from(">h", data, delta_off + s * 2)[0]
                ro = struct.unpack_from(">H", data, range_off + s * 2)[0]
                for cp in range(start_c, end_c + 1):
                    if ro == 0:
                        gid = (cp + delta) & 0xFFFF
                    else:
                        g_pos = range_off + s * 2 + ro + (cp - start_c) * 2
                        gid = struct.unpack_from(">H", data, g_pos)[0] if g_pos + 2 <= len(data) else 0
                    if gid != 0:
                        cps.add(cp)
        elif fmt == 12:
            n_groups = struct.unpack_from(">I", data, st + 12)[0]
            for g in range(n_groups):
                sc, ec, sg = struct.unpack_from(">III", data, st + 16 + g * 12)
                if sg != 0:
                    for cp in range(sc, min(ec + 1, 0x110000)):
                        cps.add(cp)
    return cps


def font_assist_subcommand(args):
    """Audit Vietnamese glyph coverage of a TTF/OTF font and emit a VectorCraft Font Tier-2 MCP recipe."""
    font_p = Path(args.font).resolve()
    if not font_p.is_file():
        print(f"Error: font file not found: {font_p}", file=sys.stderr)
        return 1
    cmap = _read_ttf_cmap_codepoints(font_p)

    present = [ch for ch in VI_REQUIRED_CHARS if ord(ch) in cmap]
    missing = [ch for ch in VI_REQUIRED_CHARS if ord(ch) not in cmap]
    out_font = str(Path(args.out_font).resolve()) if args.out_font else str(font_p.with_name(f"{font_p.stem}_VI.ttf"))
    coverage_pct = round(100.0 * len(present) / len(VI_REQUIRED_CHARS), 2)

    payload = {
        "status": "COMPLETE" if not missing else "NEEDS_VI_PATCH",
        "font": str(font_p),
        "vi_required": len(VI_REQUIRED_CHARS),
        "vi_present": len(present),
        "vi_missing_count": len(missing),
        "coverage_pct": coverage_pct,
        "missing_chars": "".join(missing),
        "vectorcraft_tier2_workflow": [
            {
                "step": 1,
                "mcp_tool": "vectorcraft.command_run",
                "command": "document.importFontOutlines",
                "args": {"path": str(font_p), "limit": 256},
                "note": "Import base Latin glyphs + metrics/bearings into VectorCraft font artboards.",
            },
            {
                "step": 2,
                "mcp_tool": "vectorcraft.command_run",
                "command": "document.fontCoverage",
                "args": {},
                "note": "Confirm active glyph set and add missing Vietnamese precomposed diacritic artboards.",
            },
            {
                "step": 3,
                "mcp_tool": "vectorcraft.command_run",
                "command": "document.suggestKerning",
                "args": {},
                "note": "Auto-generate optical kerning pairs (refine with document.groupKerning if needed).",
            },
            {
                "step": 4,
                "mcp_tool": "vectorcraft.command_run",
                "command": "document.exportFont",
                "args": {"path": out_font, "format": "ttf"},
                "note": "Export patched Vietnamese font.",
            },
            {
                "step": 5,
                "cli_verify": f"python3 scripts/font_vi_patch.py verify {args.font} {out_font} --compact",
                "note": "Verify all 134 Vietnamese diacritics render cleanly in libass before muxing.",
            },
        ],
    }
    aio = _load_agent_io()
    aio.emit_json(payload, compact=bool(getattr(args, "compact", False)))
    return 0


def _batch_mcp_steps(steps):
    """Collapse >=2 consecutive same-app *.command_run steps into one *.command_batch call."""
    out = []
    i = 0
    n = len(steps)
    while i < n:
        st = steps[i]
        tool = st.get("tool", "")
        if tool.endswith(".command_run") and tool.split(".", 1)[0] in ("photocraft", "effectcraft", "vectorcraft"):
            app = tool.split(".", 1)[0]
            j = i + 1
            while j < n and steps[j].get("tool") == tool:
                j += 1
            if j - i >= 2:
                out.append({
                    "tool": f"{app}.command_batch",
                    "args": {
                        "steps": [
                            {"id": s["command"], "params": dict(s.get("args") or {})}
                            for s in steps[i:j]
                        ]
                    },
                })
                i = j
                continue
        out.append(st)
        i += 1
    return out


def _finalize_recipe(recipe):
    rec = dict(recipe)
    steps = _batch_mcp_steps(list(rec.get("mcp_steps") or []))
    search_indices = [idx for idx, s in enumerate(steps) if s.get("tool") == "hikarisub.search_tools"]
    if len(search_indices) >= 2:
        new_steps = []
        for idx, s in enumerate(steps):
            if s.get("tool") == "hikarisub.search_tools":
                s = {**s, "parallel": True}
            new_steps.append(s)
        steps = new_steps
        rec.setdefault(
            "parallel_note",
            "Fire all hikarisub.search_tools calls in parallel in 1 turn; batch edits via document_script.",
        )
    rec["mcp_steps"] = steps
    return rec


def _check_apps_fast(apps):
    """Fast local availability check (no catalog subprocesses) for recipe --check."""
    lookup = {
        "vectorcraft": ("vectorcraft-cli", "/usr/bin/vectorcraft-cli", "/snap/bin/vectorcraft.cli"),
        "effectcraft": ("effectcraft-cli", "/usr/bin/effectcraft-cli", "/snap/bin/effectcraft.cli"),
        "photocraft": ("photocraft-cli", "/usr/bin/photocraft-cli", "/snap/bin/photocraft.cli"),
        "hikarisub": ("hikarisub", "/usr/bin/hikarisub", "~/.local/bin/hikarisub"),
    }
    res = {}
    for app in apps or ():
        key = str(app).lower()
        path = _find_binary(*lookup.get(key, (key,)))
        res[key] = {
            "installed": bool(path),
            "path": path,
            "install_type": ("snap" if (path and "/snap/" in path) else ("native" if path else None)),
        }
    return res


_RAW_CRAFT_RECIPES = {
    "occlusion_roto": {
        "title": "Local Foreground Occlusion Mask (EffectCraft SAM 2.1 Roto -> ASS \\iclip)",
        "apps": ["effectcraft"],
        "pre_cmd": "python3 scripts/object_clip.py discover --frames-dir frames/ --out-dir discover/ --compact",
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "roto.model.select", "args": {"id": "sam2.1-hiera-small"}},
            {"tool": "effectcraft.command_run", "command": "roto.stroke", "args": {"layer": "<video_layer>", "kind": "fg", "points": "<seed_points_from_object_clip_discover_or_sign_cover_probe>"}},
            {"tool": "effectcraft.command_run", "command": "roto.propagate", "args": {"direction": "both"}},
            {"tool": "effectcraft.command_run", "command": "layer.autoTrace", "args": {"timeSpan": "workArea", "channel": "alpha", "tolerance": 1.5, "minimumArea": 16}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-masks --project <comp.ecproj> --layer <video_layer> --start-s 0 --end-s 3 --fps 23.976 --format iclip --dedupe-tol 0.5 --out occ.ass --compact",
        "qa_gate": "python3 scripts/libass_render.py occ.ass --times-ms 500 1500 2500 --png-dir qa_occ/ --compact",
    },
    "perspective_track": {
        "title": "Planar Perspective Sign Track (EffectCraft Corner/Power Pin -> ASS 3D Tags)",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "track.motion", "args": {"type": "perspective", "layer": "<video_layer>"}},
            {"tool": "effectcraft.command_run", "command": "track.analyze", "args": {"direction": "forward"}},
            {"tool": "effectcraft.command_run", "command": "track.apply", "args": {"target": "<sign_layer>", "effect": "ec.distort.ccpowerpin"}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-cornerpin --project <comp.ecproj> --layer <sign_layer> --ref-size 300 120 --text 'BIỂN HIỆU' --out tracked_3d.ass --compact",
        "qa_gate": "python3 scripts/craft_bridge.py render-compare tracked_3d.ass --time-s 1.0 --project <comp.ecproj> --roi x,y,w,h --output diff_3d/ --compact",
    },
    "logo_trace": {
        "title": "Precision Logo / Emblem Vector Trace (VectorCraft -> RMSE Diff -> Layered ASS)",
        "apps": ["vectorcraft"],
        "mcp_steps": [
            {"tool": "vectorcraft.open_file", "args": {"path": "<crop.png>"}},
            {"tool": "vectorcraft.command_run", "command": "imageTrace.make", "args": {"params": {"method": "overlapping", "palette": "limited", "colors": 12, "ignoreWhite": True}}},
            {"tool": "vectorcraft.command_run", "command": "recolor.reduce", "args": {"colors": 12}},
            {"tool": "vectorcraft.command_run", "command": "object.path.cleanUp", "args": {"hairlineSlivers": True, "strayPoints": True, "unpaintedObjects": True, "emptyTextPaths": True}},
            {"tool": "vectorcraft.command_run", "command": "document.compare", "args": {"path": "<crop.png>"}},
            {"tool": "vectorcraft.command_run", "command": "select.all", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "edit.copy", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "clipboard.exportSvg", "args": {}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass - --mode layered --coalesce local --seam-bord 0.35 --emit-silhouette --out logo.ass --compact",
        "qa_gate": "python3 scripts/libass_render.py logo.ass --times-ms 1000 --size 1920x1080 --png-dir qa_logo/ --compact",
    },
    "sign_3d_tracked": {
        "title": "Cross-App 3D Sign with Scene Palette & Tracking (VectorCraft -> EffectCraft -> ASS)",
        "apps": ["vectorcraft", "effectcraft"],
        "mcp_steps": [
            {"tool": "vectorcraft.command_run", "command": "recolor.pickTheme", "args": {"picks": [{"rect": ["<x0>", "<y0>", "<x1>", "<y1>"]}], "colors": 5}},
            {"tool": "vectorcraft.command_run", "command": "effect.apply", "args": {"effect": "threeD.extrude", "params": {"depth": 50, "render": {"mode": "shaded"}, "expandVisibleOnly": True}}},
            {"tool": "vectorcraft.command_run", "command": "effect.expandAppearance", "args": {}},
            {"tool": "effectcraft.command_run", "command": "edit.pasteSvg", "args": {"svg": "<exported_svg>"}},
            {"tool": "effectcraft.command_run", "command": "track.motion", "args": {"type": "transform"}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass sign3d.svg --mode layered --black-floor R,G,B --white-floor R,G,B --emit-silhouette --out sign3d.ass --compact",
        "qa_gate": "python3 scripts/visual_evidence.py compare raw_frame.png burned_frame.png --roi x,y,w,h --output qa_3d/ --compact",
    },
    "cleanplate_scopes": {
        "title": "Cleanplate + Broadcast Rec.709 Floor Calibration (PhotoCraft -> EffectCraft Scopes -> ASS)",
        "apps": ["photocraft", "effectcraft"],
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "edit.fill", "args": {"contents": "contentAware"}},
            {"tool": "photocraft.doc_export", "args": {"path": "<cleanplate.png>"}},
            {"tool": "effectcraft.command_run", "command": "file.import", "args": {"path": "<cleanplate.png>"}},
            {"tool": "effectcraft.command_run", "command": "scopes.analyze", "args": {"scope": "waveformLuma", "standard": "rec709"}},
        ],
        "bridge_cmd": "python3 scripts/sdf_matcap.py floor-clamp sign.ass --black-floor R,G,B --white-floor R,G,B --out sign_matched.ass --compact",
        "qa_gate": "python3 scripts/visual_evidence.py mpv-probe sign_matched.ass --video <video.mkv> --times 1.0 --roi x,y,w,h --compact",
    },
    "font_vi_tier2": {
        "title": "Tier-2 Vietnamese Font Localization (font-assist -> VectorCraft Font Engine -> font_vi_qa)",
        "apps": ["vectorcraft"],
        "mcp_steps": [
            {"tool": "vectorcraft.command_run", "command": "document.importFontOutlines", "args": {"path": "<source.ttf>", "limit": 256}},
            {"tool": "vectorcraft.command_run", "command": "document.fontCoverage", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "document.suggestKerning", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "document.exportFont", "args": {"path": "<source_VI.ttf>", "format": "ttf"}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py font-assist <source.ttf> --out-font <source_VI.ttf> --compact",
        "qa_gate": "python3 scripts/font_vi_patch.py verify <source.ttf> <source_VI.ttf> --compact",
    },
    "audio_kfx": {
        "title": "Beat-Reactive Karaoke / KFX Pulse (EffectCraft Audio-to-Keyframes -> ASS \\t / FBF)",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "file.import", "args": {"path": "<op_audio.wav>"}},
            {"tool": "effectcraft.command_run", "command": "keys.audioToKeyframes", "args": {}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-audio-kfx --project <comp.ecproj> --target both --mode t --threshold 0.65 --text 'Lyric' --out kfx_beat.ass --compact",
        "qa_gate": "python3 scripts/kfx_inspect.py kfx_beat.ass --compact",
    },
    "batch_episodic_signs": {
        "title": "Batch Episodic Title Cards & Recurring Signs (VectorCraft Datasets -> Batch ASS)",
        "apps": ["vectorcraft"],
        "mcp_steps": [
            {"tool": "vectorcraft.command_run", "command": "action.batch", "args": {"source": "datasets", "exportDir": "<svgs_dir>"}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass --batch-dir <svgs_dir> --mode layered --out <ass_dir> --compact",
        "qa_gate": "python3 scripts/studio_pipeline.py series-qc <ass_dir>/*.ass --compact",
    },
    "pc_subject_clip": {
        "title": "PhotoCraft Subject Cutout + Refine Edge -> Lineart-First ASS \\iclip",
        "apps": ["photocraft"],
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "select.subject", "args": {}},
            {"tool": "photocraft.command_run", "command": "select.refineEdge", "args": {"smooth": 2, "contrast": 20}},
            {"tool": "photocraft.command_run", "command": "select.modify.contract", "args": {"radius": 1}},
            {"tool": "photocraft.doc_export", "args": {"path": "<subject_alpha.png>"}},
        ],
        "bridge_cmd": "python3 scripts/object_clip.py segment --frames-dir frames/ --backend masks --masks-dir masks/ --lineart-first --recess-px 1.0 --emit-outline-ribbon --vector-backend bezier --p-scale 4 --ass ep.ass --output clip_masks.json --force --compact",
        "qa_gate": "python3 scripts/object_clip.py qa --masks clip_masks.json --frames-dir frames/ --out-dir qa_clip/ --force --compact",
    },
    "pc_lineart_extract": {
        "title": "PhotoCraft Anime Lineart Ridge Extraction -> Single-Source C(s) Clip",
        "apps": ["photocraft"],
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "layer.duplicate", "args": {}},
            {"tool": "photocraft.command_run", "command": "filter.stylize.findEdges", "args": {}},
            {"tool": "photocraft.command_run", "command": "image.adjustments.levels", "args": {}},
            {"tool": "photocraft.doc_export", "args": {"path": "<lineart_ridge.png>"}},
        ],
        "bridge_cmd": "python3 scripts/object_clip.py segment --frames-dir frames/ --backend masks --masks-dir prior_masks/ --lineart-first --recess-px 1.0 --colored-ink-weight 0.65 --emit-outline-ribbon --ass ep.ass --output lineart_masks.json --force --compact",
        "qa_gate": "python3 scripts/visual_evidence.py preview-burn ep_clip.ass --video v.mkv --audit-frames 0,12 --roi x,y,w,h --zoom 6 --crop-out qa_6x.png --force --compact",
    },
    "pc_cleanplate_inpaint": {
        "title": "PhotoCraft Text-Mask Content-Aware Cleanplate -> Static Ridge Suppression & Floor Match",
        "apps": ["photocraft"],
        "pre_cmd": "python3 scripts/sign_cover.py probe <frame.png> --roi x,y,w,h --out-mask text_mask.png --compact",
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "file.placeEmbedded", "args": {"path": "<text_mask.png>"}},
            {"tool": "photocraft.command_run", "command": "select.loadLuminosity", "args": {}},
            {"tool": "photocraft.command_run", "command": "select.modify.expand", "args": {"radius": 3}},
            {"tool": "photocraft.command_run", "command": "edit.contentAwareFill", "args": {}},
            {"tool": "photocraft.doc_export", "args": {"path": "<cleanplate.png>"}},
        ],
        "bridge_cmd": "python3 scripts/object_clip.py segment --frames-dir frames/ --backend diff --clean-plate <cleanplate.png> --lineart-first --clean-ref <cleanplate.png> --recess-px 1.0 --ass ep.ass --output diff_masks.json --force --compact",
        "qa_gate": "python3 scripts/visual_evidence.py mpv-probe ep_clip.ass --video v.mkv --times 1.0 --roi x,y,w,h --compact",
    },
    "cleanplate_to_ass_vector": {
        "title": "Text-Mask Cleanplate -> VectorCraft Layered SVG -> Clipped ASS Vector Patch",
        "apps": ["photocraft", "vectorcraft"],
        "pre_cmd": "python3 scripts/sign_cover.py probe <frame.png> --roi x,y,w,h --out-mask text_mask.png --compact",
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "file.placeEmbedded", "args": {"path": "<text_mask.png>"}},
            {"tool": "photocraft.command_run", "command": "select.loadLuminosity", "args": {}},
            {"tool": "photocraft.command_run", "command": "select.modify.expand", "args": {"radius": 3}},
            {"tool": "photocraft.command_run", "command": "edit.contentAwareFill", "args": {}},
            {"tool": "photocraft.command_run", "command": "image.crop", "args": {"x": "<x_from_probe>", "y": "<y_from_probe>", "width": "<w_from_probe>", "height": "<h_from_probe>"}},
            {"tool": "photocraft.doc_export", "args": {"path": "<cleanplate_crop.png>"}},
            {"tool": "vectorcraft.open_file", "args": {"path": "<cleanplate_crop.png>"}},
            {"tool": "vectorcraft.command_run", "command": "imageTrace.make", "args": {"params": {"method": "overlapping", "palette": "limited", "colors": 8, "ignoreWhite": False}}},
            {"tool": "vectorcraft.command_run", "command": "recolor.reduce", "args": {"colors": 8}},
            {"tool": "vectorcraft.command_run", "command": "object.path.cleanUp", "args": {"hairlineSlivers": True, "strayPoints": True, "unpaintedObjects": True, "emptyTextPaths": True}},
            {"tool": "vectorcraft.command_run", "command": "select.all", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "edit.copy", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "clipboard.exportSvg", "args": {}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass - --mode layered --seam-bord 0.35 --clip-drawing '<cover_polygon_from_probe>' --out cleanplate_patch.ass --compact",
        "qa_gate": "python3 scripts/visual_evidence.py preview-burn cleanplate_patch.ass --video <video.mkv> --audit-frames 0 --roi x,y,w,h --diagnose --force --compact",
    },
    "pc_delete_fill_cleanplate": {
        "title": "PhotoCraft Fast Delete-and-Fill Cleanplate + Native Color Sample",
        "apps": ["photocraft"],
        "pre_cmd": "python3 scripts/sign_cover.py probe <frame.png> --roi x,y,w,h --out-mask text_mask.png --compact",
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "file.placeEmbedded", "args": {"path": "<text_mask.png>"}},
            {"tool": "photocraft.command_run", "command": "select.loadLuminosity", "args": {}},
            {"tool": "photocraft.command_run", "command": "select.modify.expand", "args": {"radius": 2}},
            {"tool": "photocraft.command_run", "command": "edit.deleteAndFillSelection", "args": {}},
            {"tool": "photocraft.doc_export", "args": {"path": "<cleanplate.png>"}},
        ],
        "bridge_cmd": "python3 scripts/sign_cover.py reconstruct <frame.png> --roi x,y,w,h --cleanplate <cleanplate.png> --mode auto --output cover.ass --compact",
        "qa_gate": "python3 scripts/visual_evidence.py preview-burn cover.ass --video <video.mkv> --audit-frames 0 --roi x,y,w,h --diagnose --force --compact",
    },
    "ec_object_matte_clip": {
        "title": "EffectCraft ObjectMatte + AutoTrace -> Lineart-First Anime \\iclip + Outline Ribbon",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "file.import", "args": {"path": "<clip.mkv>"}},
            {"tool": "effectcraft.command_run", "command": "objectMatte.apply", "args": {"layer": "<video_layer>"}},
            {"tool": "effectcraft.command_run", "command": "objectMatte.propagate", "args": {}},
            {"tool": "effectcraft.command_run", "command": "objectMatte.freeze", "args": {}},
            {"tool": "effectcraft.command_run", "command": "layer.autoTrace", "args": {"timeSpan": "workArea", "channel": "alpha", "tolerance": 1.2, "minimumArea": 16}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-masks --project <comp.ecproj> --layer <video_layer> --start-s 0 --end-s 3 --fps 23.976 --format iclip --dedupe-tol 0.5 --out occ_ec.ass --compact",
        "qa_gate": "python3 scripts/craft_bridge.py render-compare occ_ec.ass --time-s 1.0 --project <comp.ecproj> --roi x,y,w,h --output diff_occ/ --compact",
    },
    "ec_video_cleanplate": {
        "title": "EffectCraft Tracked Mask + Temporal Video Content-Aware Fill + Rec.709 Scopes",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "file.import", "args": {"path": "<clip.mkv>"}},
            {"tool": "effectcraft.command_run", "command": "mask.new", "args": {"layer": "<video_layer>"}},
            {"tool": "effectcraft.command_run", "command": "track.mask", "args": {"layer": "<video_layer>"}},
            {"tool": "effectcraft.command_run", "command": "layer.newContentAwareFill", "args": {"layer": "<video_layer>"}},
            {"tool": "effectcraft.command_run", "command": "scopes.analyze", "args": {"scope": "waveformLuma", "standard": "rec709"}},
        ],
        "bridge_cmd": "python3 scripts/sdf_matcap.py floor-clamp sign.ass --black-floor R,G,B --white-floor R,G,B --out sign_clean.ass --compact",
        "qa_gate": "python3 scripts/visual_evidence.py mpv-probe sign_clean.ass --video <clip.mkv> --times 1.0 --roi x,y,w,h --compact",
    },
    "hikari_typeset_verify": {
        "title": "HikariSub Live Typesetting, Color/Perspective Probe & Atomic Render-Check",
        "apps": ["hikarisub"],
        "mcp_steps": [
            {"tool": "hikarisub.search_tools", "args": {"group": "visual"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "typeset"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "media"}},
            {"tool": "hikarisub.visual_sample_frame_color", "args": {"timeMs": "<time_ms>", "x": "<x_from_probe>", "y": "<y_from_probe>"}},
            {"tool": "hikarisub.visual_solve_perspective", "args": {"corners": "<corners_from_sign_cover_probe>"}},
            {"tool": "hikarisub.typeset_check", "args": {"line": "<line_id>", "target": "<target_png_or_rect>", "text": "<proposed_ass_text>"}},
            {"tool": "hikarisub.document_script", "args": {"script": "// sandboxed JS/TS (doc, tags, time, log) bulk edit after typeset_check passes", "summary": "Apply verified typeset", "dry_run": True}},
            {"tool": "hikarisub.media_burn_clip", "args": {"startMs": "<start_ms>", "endMs": "<end_ms>"}},
        ],
        "bridge_cmd": "hikarisub compile <in.hss> -o <out.ass> --json",
        "qa_gate": "python3 scripts/studio_pipeline.py deliver-gate <out.ass> --mode auto --strict --compact",
    },
    "hikari_auto_typeset": {
        "title": "HikariSub Zero-Guess Auto Typeset (Ink/Color/BBox/Perspective -> Check -> Script -> Burn)",
        "apps": ["hikarisub"],
        "mcp_steps": [
            {"tool": "hikarisub.search_tools", "args": {"group": "video"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "visual"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "typeset"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "media"}},
            {"tool": "hikarisub.video_ink_bounds", "args": {"frame": "<frame_idx>", "line": "<line_id>"}},
            {"tool": "hikarisub.visual_sample_frame_color", "args": {"frame": "<frame_idx>", "x": "<x_from_probe>", "y": "<y_from_probe>"}},
            {"tool": "hikarisub.visual_measure_text_bbox", "args": {"frame": "<frame_idx>", "text": "<proposed_text>", "style": "<style_name>"}},
            {"tool": "hikarisub.visual_solve_perspective", "args": {"corners": "<corners_from_sign_cover_probe>"}},
            {"tool": "hikarisub.typeset_check", "args": {"line": "<line_id>", "target": "<target_rect>", "text": "<proposed_ass_text>"}},
            {"tool": "hikarisub.document_script", "args": {"script": "// apply verified tags only after typeset_check passes", "summary": "Apply auto-measured typeset", "dry_run": True}},
            {"tool": "hikarisub.media_burn_clip", "args": {"startMs": "<start_ms>", "endMs": "<end_ms>"}},
        ],
        "bridge_cmd": "hikarisub compile <in.hss> -o <out.ass> --json",
        "qa_gate": "python3 scripts/studio_pipeline.py deliver-gate <out.ass> --mode auto --strict --compact",
    },
    "hikari_node_trace_vector": {
        "title": "HikariSub Native Image Trace -> ASS Vector Drawing / Node-Effect Graph",
        "apps": ["hikarisub"],
        "mcp_steps": [
            {"tool": "hikarisub.search_tools", "args": {"group": "node"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "effects"}},
            {"tool": "hikarisub.node_trace_image", "args": {"path": "<crop.png>", "outputMode": "<drawing_or_graph>", "dryRun": True}},
            {"tool": "hikarisub.effects_preview", "args": {"line": "<graph_line_id>"}},
            {"tool": "hikarisub.effects_apply", "args": {"line": "<graph_line_id>"}},
        ],
        "bridge_cmd": "hikarisub compile <in.hss> -o <out.ass> --json",
        "qa_gate": "python3 scripts/libass_render.py <out.ass> --times-ms 1000 --png-dir qa_trace/ --compact",
    },
    "hikari_karaoke_fx": {
        "title": "HikariSub Karaoke Onset Snap, Forced Alignment & 47-Node Procedural FX Graph",
        "apps": ["hikarisub"],
        "mcp_steps": [
            {"tool": "hikarisub.search_tools", "args": {"group": "karaoke"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "effects"}},
            {"tool": "hikarisub.karaoke_split", "args": {"lines": ["<line_ids>"]}},
            {"tool": "hikarisub.karaoke_onsets", "args": {"start": 0, "end": 90000}},
            {"tool": "hikarisub.karaoke_snap", "args": {"lines": ["<line_ids>"], "window": 80}},
            {"tool": "hikarisub.effects_preview", "args": {"line": "<graph_line_id>"}},
            {"tool": "hikarisub.karaoke_check", "args": {}},
        ],
        "bridge_cmd": "hikarisub compile <kfx.hss> -o <kfx.ass> --include-sources --json",
        "qa_gate": "python3 scripts/kfx_inspect.py <kfx.ass> --compact",
    },
    "hikari_timing_qc_mux": {
        "title": "HikariSub Keyframe Snap, Overlap Fix, Font Audit/Collect, QC & Atomic MKV Mux",
        "apps": ["hikarisub"],
        "mcp_steps": [
            {"tool": "hikarisub.search_tools", "args": {"group": "timing"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "fonts"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "qc"}},
            {"tool": "hikarisub.search_tools", "args": {"group": "media"}},
            {"tool": "hikarisub.timing_snap_to_keyframes", "args": {"leadInMs": 50, "leadOutMs": 50, "dryRun": True}},
            {"tool": "hikarisub.timing_fix_overlaps", "args": {"dryRun": True}},
            {"tool": "hikarisub.fonts_audit", "args": {}},
            {"tool": "hikarisub.fonts_collect", "args": {"directory": "Fonts/", "dryRun": True}},
            {"tool": "hikarisub.qc_audit", "args": {}},
            {"tool": "hikarisub.mux_plan", "args": {"videoPath": "<ep.mkv>"}},
        ],
        "bridge_cmd": "hikarisub mux <ep.ass> --video <ep.mkv> -o <ep_muxed.mkv> --dry-run",
        "qa_gate": "python3 scripts/font_pack.py mux-preflight <ep.ass> --font-dir Fonts/ --compact",
    },
    "vc_clip_offset_ribbon": {
        "title": "VectorCraft Analytical Bezier Offset & Single-Source Outline Ribbon (C(s) -> \\iclip + \\p1)",
        "apps": ["vectorcraft"],
        "mcp_steps": [
            {"tool": "vectorcraft.open_file", "args": {"path": "<centerline.svg>"}},
            {"tool": "vectorcraft.command_run", "command": "object.path.simplify", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "object.path.smooth", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "object.path.offsetPath", "args": {"offset": -1.0}},
            {"tool": "vectorcraft.command_run", "command": "stroke.set", "args": {"weight": 2.0}},
            {"tool": "vectorcraft.command_run", "command": "object.path.outlineStroke", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "edit.copy", "args": {}},
            {"tool": "vectorcraft.command_run", "command": "clipboard.exportSvg", "args": {}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass - --format iclip --compact",
        "qa_gate": "python3 scripts/visual_evidence.py preview-burn ep_clip.ass --video <v.mkv> --audit-frames 0 --roi x,y,w,h --zoom 6 --crop-out qa_vc6x.png --force --compact",
    },
    "vc_batch_trace_fbf": {
        "title": "VectorCraft Batch Folder Trace for Multi-Frame FBF Vector Signs & Masks",
        "apps": ["vectorcraft"],
        "mcp_steps": [
            {"tool": "vectorcraft.command_run", "command": "addon.document.batchTraceFolder", "args": {"inputDir": "<frames_dir>", "outputDir": "<svgs_dir>"}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass --batch-dir <svgs_dir> --mode layered --out <ass_dir> --compact",
        "qa_gate": "python3 scripts/studio_pipeline.py visual-qa <ass_dir>/sign.ass --video <v.mkv> --frames 0 12 --out-dir qa_batch/ --compact",
    },
    "pc_direct_vector_clip": {
        "title": "PhotoCraft Direct Subject Selection -> Work Path -> Vector Shape / SVG \\iclip",
        "apps": ["photocraft"],
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "select.subject", "args": {}},
            {"tool": "photocraft.command_run", "command": "select.refineEdge", "args": {"smooth": 2, "contrast": 20}},
            {"tool": "photocraft.command_run", "command": "select.toWorkPath", "args": {"tolerance": 1.0}},
            {"tool": "photocraft.command_run", "command": "path.toShape", "args": {}},
            {"tool": "photocraft.command_run", "command": "layer.smartObjects.exportSvg", "args": {"path": "<subject.svg>"}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py svg-to-ass <subject.svg> --format iclip --compact",
        "qa_gate": "python3 scripts/visual_evidence.py preview-burn ep_clip.ass --video <v.mkv> --audit-frames 0 --roi x,y,w,h --zoom 6 --crop-out qa_pcvec.png --force --compact",
    },
    "pc_channel_border_isolate": {
        "title": "PhotoCraft Channel Split & Border-Band Selection for Colored Anime Ink Isolation",
        "apps": ["photocraft"],
        "mcp_steps": [
            {"tool": "photocraft.doc_open", "args": {"path": "<frame.png>"}},
            {"tool": "photocraft.command_run", "command": "select.colorRange", "args": {}},
            {"tool": "photocraft.command_run", "command": "select.modify.border", "args": {"width": 3}},
            {"tool": "photocraft.command_run", "command": "channel.new", "args": {"name": "ink_band"}},
            {"tool": "photocraft.doc_export", "args": {"path": "<ink_band.png>"}},
        ],
        "bridge_cmd": "python3 scripts/object_clip.py segment --frames-dir frames/ --backend masks --masks-dir priors/ --lineart-first --recess-px 1.0 --emit-outline-ribbon --ass ep.ass --output masks.json --force --compact",
        "qa_gate": "python3 scripts/object_clip.py qa --masks masks.json --frames-dir frames/ --out-dir qa_ch/ --force --compact",
    },
    "ec_puppet_warp_rig": {
        "title": "EffectCraft Puppet Pin Mesh & Path-Follow-Nulls -> Non-Rigid ASS Surface Warp",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "file.import", "args": {"path": "<clip.mkv>"}},
            {"tool": "effectcraft.command_run", "command": "puppet.addPin", "args": {"layer": "<sign_layer>", "x": 320, "y": 240}},
            {"tool": "effectcraft.command_run", "command": "puppet.follow", "args": {"layer": "<sign_layer>"}},
            {"tool": "effectcraft.command_run", "command": "paths.pointsFollowNulls", "args": {"layer": "<mask_layer>"}},
            {"tool": "effectcraft.command_run", "command": "warp.analyze", "args": {}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-keyframes --project <comp.ecproj> --layer <pin_null> --start-s 0 --end-s 3 --fps 23.976 --output pin_track.json --compact",
        "qa_gate": "python3 scripts/craft_bridge.py render-compare warp_sign.ass --time-s 1.0 --project <comp.ecproj> --roi x,y,w,h --output diff_warp/ --compact",
    },
    "ec_camera_3d_solve": {
        "title": "EffectCraft 3D Camera Tracker Solve -> Tracked 3D Perspective ASS Sign",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "file.import", "args": {"path": "<clip.mkv>"}},
            {"tool": "effectcraft.command_run", "command": "track.camera", "args": {"layer": "<video_layer>"}},
            {"tool": "effectcraft.command_run", "command": "camera.analyze", "args": {}},
            {"tool": "effectcraft.command_run", "command": "camera.createFromSolve", "args": {}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-cornerpin --project <comp.ecproj> --layer <sign_layer> --ref-size 300 120 --out cam3d.ass --compact",
        "qa_gate": "python3 scripts/craft_bridge.py render-compare cam3d.ass --time-s 1.0 --project <comp.ecproj> --roi x,y,w,h --output diff_cam/ --compact",
    },
    "ec_text_animator_kfx": {
        "title": "EffectCraft Per-Character Text Animator & Variable Font Axes -> ASS Kinetic KFX",
        "apps": ["effectcraft"],
        "mcp_steps": [
            {"tool": "effectcraft.command_run", "command": "comp.new", "args": {"width": 1920, "height": 1080, "fps": 23.976, "duration": 5.0}},
            {"tool": "effectcraft.command_run", "command": "layer.newText", "args": {"text": "KINETIC SIGN"}},
            {"tool": "effectcraft.command_run", "command": "text.animatorProperties", "args": {}},
            {"tool": "effectcraft.command_run", "command": "text.animatorFontAxes", "args": {}},
            {"tool": "effectcraft.render_frame", "args": {"time": 1.0}},
        ],
        "bridge_cmd": "python3 scripts/craft_bridge.py extract-keyframes --project <comp.ecproj> --layer 'KINETIC SIGN' --start-s 0 --end-s 5 --fps 23.976 --output kfx_track.json --compact",
        "qa_gate": "python3 scripts/craft_bridge.py render-compare kfx.ass --time-s 1.0 --project <comp.ecproj> --roi x,y,w,h --output diff_kfx/ --compact",
    },
}


CRAFT_RECIPES = {k: _finalize_recipe(v) for k, v in _RAW_CRAFT_RECIPES.items()}


def recipe_subcommand(args):
    """Emit structured ArtCraft MCP workflow recipes without loading full app command catalogs."""
    aio = _load_agent_io()
    task = getattr(args, "task", "list")
    want_check = bool(getattr(args, "check", False))
    if task == "list":
        summary = [
            {"task": k, "title": v["title"], "apps": v["apps"]}
            for k, v in CRAFT_RECIPES.items()
        ]
        payload = {"status": "OK", "recipes": summary}
        if want_check:
            all_apps = sorted({a for v in CRAFT_RECIPES.values() for a in v.get("apps", [])})
            payload["app_availability"] = _check_apps_fast(all_apps)
        aio.emit_json(
            payload,
            compact=bool(getattr(args, "compact", False)),
            max_items=max(50, len(summary)),
        )
        return 0
    if task not in CRAFT_RECIPES:
        print(f"Error: unknown recipe {task!r}; valid tasks: {', '.join(CRAFT_RECIPES.keys())}", file=sys.stderr)
        return 1
    payload = {"status": "OK", "task": task, **CRAFT_RECIPES[task]}
    if want_check:
        payload["app_availability"] = _check_apps_fast(CRAFT_RECIPES[task].get("apps", []))
    aio.emit_json(payload, compact=bool(getattr(args, "compact", False)))
    return 0


def _load_agent_io():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        return _common.load_agent_io()
    except ImportError:
        try:
            import agent_io as _aio
            return _aio
        except ImportError:
            class _FallbackAIO:
                @staticmethod
                def add_agent_flags(p):
                    p.add_argument("--compact", action="store_true", default=False)
                    p.add_argument("--schema", action="store_true", default=False)
                @staticmethod
                def is_compact(flag=False):
                    return bool(flag) or os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")
                @classmethod
                def maybe_emit_schema(cls, argv, script_name, parser, *, examples=None):
                    toks = list(sys.argv[1:] if argv is None else argv)
                    if "--schema" not in toks:
                        return None
                    print(json.dumps({"schema": "ass-studio.cli-schema.v1", "command": script_name, "minimal_example": (examples or {}).get(None, "")}, ensure_ascii=False, separators=(",", ":")))
                    return 0
                @staticmethod
                def emit_json(payload, *, compact=False, **_kw):
                    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2))
                @staticmethod
                def run_with_compact_stdout(fn, *, compact=False, **_kw):
                    return fn()
            return _FallbackAIO


def main(argv=None):
    aio = _load_agent_io()
    parser = argparse.ArgumentParser(description="Deep Production Bridge for ASS Studio")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # check
    subparsers.add_parser("check", help="Verify tool binaries and sandbox paths")

    # svg-to-ass
    p_svg = subparsers.add_parser("svg-to-ass", help="Convert SVG file, stdin ('-'), or --batch-dir into ASS drawing, clip, or layered 3D events")
    p_svg.add_argument("svg_file", nargs="?", default="", help="Path to SVG file, raw path string, or '-' for stdin (omit with --batch-dir)")
    p_svg.add_argument("--batch-dir", help="Compile all *.svg files in directory (e.g. VectorCraft action.batch) into --out directory")
    p_svg.add_argument("--mode", choices=["single", "layered"], default="single", help="single monochrome drawing or layered multi-color 3D events")
    p_svg.add_argument("--coalesce", choices=["local", "global", "consecutive", "none"], default="local", help="OKLab coalescing mode for --mode layered (default: local)")
    p_svg.add_argument("--delta-e", type=float, default=0.02, help="OKLab Delta-E merge threshold for --mode layered (default: 0.02)")
    p_svg.add_argument("--max-gap", type=float, default=80.0, help="Max pixel gap between merged facets in local mode (default: 80)")
    p_svg.add_argument("--max-waste", type=float, default=2.5, help="Max union-bbox/sum-area ratio in local mode (default: 2.5)")
    p_svg.add_argument("--seam-bord", type=float, default=0.35, help="AA seam guard stroke width (0 disables; default: 0.35)")
    p_svg.add_argument("--black-floor", help="Clamp darks to plate black floor R,G,B or #RRGGBB")
    p_svg.add_argument("--white-floor", help="Clamp highlights to plate white floor R,G,B or #RRGGBB")
    p_svg.add_argument("--emit-silhouette", action="store_true", help="Emit clean single-winding union silhouette Comment for Ink Clip/Contact Shadow")
    p_svg.add_argument("--clip-drawing", help="Clip output event(s) to an exact ASS polygon/drawing ('m ...' or '\\clip(m ...)')")
    p_svg.add_argument("--clip-mask", help="Clip output event(s) to contours traced from a binary/alpha PNG mask")
    p_svg.add_argument("--out", help="Write full .ass document to file (or output directory with --batch-dir)")
    p_svg.add_argument("--force", action="store_true", help="Overwrite existing --out file(s)")
    p_svg.add_argument("--play-res", default="1920x1080", help="PlayRes WIDTHxHEIGHT when writing --out (default: 1920x1080)")
    p_svg.add_argument("--layer", type=int, default=0, help="ASS Layer for layered events (default: 0)")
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

    # mask-to-ass
    p_msk = subparsers.add_parser("mask-to-ass", help="Trace a PhotoCraft alpha/luma PNG mask into nonzero-winding ASS \\iclip/\\clip/\\p1 contours")
    p_msk.add_argument("mask_file", help="Path to PNG/WebP mask image")
    p_msk.add_argument("--channel", choices=["auto", "alpha", "luma"], default="auto", help="Mask channel (default: auto uses alpha if transparent else luma)")
    p_msk.add_argument("--threshold", type=int, default=128, help="Binary threshold 0..255 (default: 128)")
    p_msk.add_argument("--invert", action="store_true", help="Invert mask polarity before contour tracing")
    p_msk.add_argument("--simplify-eps", type=float, default=1.2, help="RDP simplification tolerance in px (default: 1.2)")
    p_msk.add_argument("--min-area", type=float, default=12.0, help="Drop noise contours smaller than this px^2 area (default: 12.0)")
    p_msk.add_argument("--scale-x", type=float, default=1.0)
    p_msk.add_argument("--scale-y", type=float, default=1.0)
    p_msk.add_argument("--offset-x", type=float, default=0.0)
    p_msk.add_argument("--offset-y", type=float, default=0.0)
    p_msk.add_argument("--decimals", type=int, default=1)
    p_msk.add_argument("--format", choices=["raw", "drawing", "clip", "iclip", "dialogue"], default="iclip", help="Output ASS format (default: iclip)")
    p_msk.add_argument("--style", default="Sign_Mask")
    p_msk.add_argument("--start", default="0:00:00.00")
    p_msk.add_argument("--end", default="0:00:05.00")
    p_msk.add_argument("--out", help="Optional output file path")
    p_msk.add_argument("--force", action="store_true", help="Overwrite existing --out file")

    # extract-keyframes
    p_ext = subparsers.add_parser("extract-keyframes", help="Extract layer keyframes from EffectCraft")
    p_ext.add_argument("--demo", action="store_true", help="Use built-in demo project")
    p_ext.add_argument("--project", help="Path to .ecproj file (optional)")
    p_ext.add_argument("--layer", default="1", help="Layer name or 1-based index")
    p_ext.add_argument("--start-s", type=float, default=0.0, help="Start time in seconds")
    p_ext.add_argument("--end-s", type=float, default=2.0, help="End time in seconds")
    p_ext.add_argument("--fps", type=float, default=23.976, help="Sampling FPS")
    p_ext.add_argument("--output", required=True, help="Output JSON path")

    # extract-masks (Phase 1: EffectCraft Roto/AutoTrace Bezier Mask -> ASS \iclip/\clip)
    p_em = subparsers.add_parser("extract-masks", help="Convert EffectCraft Bezier Mask Path keyframes (Roto/AutoTrace) into deduped ASS \\iclip/\\clip lines")
    p_em.add_argument("--masks-json", help="Pre-extracted mask keyframes JSON file")
    p_em.add_argument("--project", help="EffectCraft .ecproj file (live ExtendScript extraction)")
    p_em.add_argument("--demo", action="store_true", help="Use built-in EffectCraft demo project")
    p_em.add_argument("--layer", default="1", help="Layer name or 1-based index")
    p_em.add_argument("--start-s", type=float, default=0.0)
    p_em.add_argument("--end-s", type=float, default=2.0)
    p_em.add_argument("--fps", type=float, default=23.976)
    p_em.add_argument("--dedupe-tol", type=float, default=0.5, help="Merge consecutive frames when max vertex drift <= px (default: 0.5)")
    p_em.add_argument("--scale-x", type=float, default=1.0)
    p_em.add_argument("--scale-y", type=float, default=1.0)
    p_em.add_argument("--offset-x", type=float, default=0.0)
    p_em.add_argument("--offset-y", type=float, default=0.0)
    p_em.add_argument("--decimals", type=int, default=1)
    p_em.add_argument("--format", choices=["iclip", "clip", "drawing"], default="iclip")
    p_em.add_argument("--style", default="Sign_Occluded")
    p_em.add_argument("--text", default="TYPESET_SIGN")
    p_em.add_argument("--layer-idx", type=int, default=0)
    p_em.add_argument("--play-res", default="1920x1080")
    p_em.add_argument("--out", help="Output .ass file path")
    p_em.add_argument("--force", action="store_true")

    # extract-cornerpin (Phase 1: EffectCraft CC Power Pin / Corner Pin -> ASS 3D perspective)
    p_cp = subparsers.add_parser("extract-cornerpin", help="Convert EffectCraft 4-corner perspective pin samples into ASS 3D perspective tags")
    p_cp.add_argument("--pins-json", help="Pre-extracted 4-corner pin JSON file")
    p_cp.add_argument("--project", help="EffectCraft .ecproj file (live ExtendScript extraction)")
    p_cp.add_argument("--demo", action="store_true")
    p_cp.add_argument("--layer", default="1")
    p_cp.add_argument("--start-s", type=float, default=0.0)
    p_cp.add_argument("--end-s", type=float, default=2.0)
    p_cp.add_argument("--fps", type=float, default=23.976)
    p_cp.add_argument("--ref-size", nargs=2, type=float, default=[200.0, 100.0], metavar=("W", "H"))
    p_cp.add_argument("--camera-dist", type=float, default=312.5)
    p_cp.add_argument("--org-mode", choices=["center", "zero_fax", "custom"], default="zero_fax")
    p_cp.add_argument("--style", default="Sign_3D_Track")
    p_cp.add_argument("--text", default="TYPESET_SIGN")
    p_cp.add_argument("--layer-idx", type=int, default=0)
    p_cp.add_argument("--play-res", default="1920x1080")
    p_cp.add_argument("--out", help="Output .ass file path")
    p_cp.add_argument("--force", action="store_true")

    # extract-audio-kfx (Phase 1: EffectCraft keys.audioToKeyframes -> ASS beat-reactive KFX)
    p_ak = subparsers.add_parser("extract-audio-kfx", help="Compile EffectCraft audio-to-keyframes amplitude into beat-reactive ASS KFX")
    p_ak.add_argument("--audio-json", help="Pre-extracted audio amplitude JSON file")
    p_ak.add_argument("--project", help="EffectCraft .ecproj file (live ExtendScript extraction)")
    p_ak.add_argument("--demo", action="store_true")
    p_ak.add_argument("--layer", default="Audio Amplitude")
    p_ak.add_argument("--start-s", type=float, default=0.0)
    p_ak.add_argument("--end-s", type=float, default=5.0)
    p_ak.add_argument("--fps", type=float, default=23.976)
    p_ak.add_argument("--mode", choices=["t", "fbf"], default="t")
    p_ak.add_argument("--target", choices=["scale", "blur", "alpha", "both"], default="both")
    p_ak.add_argument("--threshold", type=float, default=0.65, help="Normalized peak threshold 0..1 for --mode t (default: 0.65)")
    p_ak.add_argument("--min-gap-ms", type=int, default=180, help="Minimum ms between detected beat peaks (default: 180)")
    p_ak.add_argument("--attack-ms", type=int, default=40)
    p_ak.add_argument("--decay-ms", type=int, default=140)
    p_ak.add_argument("--base-scale", type=float, default=100.0)
    p_ak.add_argument("--peak-scale", type=float, default=114.0)
    p_ak.add_argument("--base-blur", type=float, default=0.6)
    p_ak.add_argument("--peak-blur", type=float, default=2.8)
    p_ak.add_argument("--floor", type=float, default=None)
    p_ak.add_argument("--ceil", type=float, default=None)
    p_ak.add_argument("--style", default="Karaoke_Beat")
    p_ak.add_argument("--text", default="LYRIC")
    p_ak.add_argument("--layer-idx", type=int, default=0)
    p_ak.add_argument("--play-res", default="1920x1080")
    p_ak.add_argument("--out", help="Output .ass file path")
    p_ak.add_argument("--force", action="store_true")

    # font-assist (Phase 2: VectorCraft Font Tier-2 Vietnamese localization bridge)
    p_fa = subparsers.add_parser("font-assist", help="Audit Vietnamese diacritic coverage and emit VectorCraft Font Tier-2 MCP recipe")
    p_fa.add_argument("font", help="Path to source TTF/OTF font file")
    p_fa.add_argument("--out-font", help="Target output path for Vietnamese-patched font")

    # recipe (Phase 3/4: Low-token ArtCraft MCP workflow recipes)
    p_rec = subparsers.add_parser("recipe", help="Emit exact ArtCraft MCP command sequences & ASS bridge handoffs")
    p_rec.add_argument("task", nargs="?", default="list", choices=["list", *CRAFT_RECIPES.keys()], help="Recipe name or 'list'")
    p_rec.add_argument("--check", action="store_true", help="Include fast local app availability status in the same response")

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
            "svg-to-ass": "python3 scripts/craft_bridge.py svg-to-ass sign3d.svg --mode layered --emit-silhouette --out sign3d.ass --compact",
            "mask-to-ass": "python3 scripts/craft_bridge.py mask-to-ass occluder.png --format iclip --compact",
            "extract-keyframes": "python3 scripts/craft_bridge.py extract-keyframes --project sign.ecproj --output track.json --compact",
            "extract-masks": "python3 scripts/craft_bridge.py extract-masks --masks-json masks.json --format iclip --out occ.ass --compact",
            "extract-cornerpin": "python3 scripts/craft_bridge.py extract-cornerpin --pins-json pins.json --ref-size 300 120 --out track3d.ass --compact",
            "extract-audio-kfx": "python3 scripts/craft_bridge.py extract-audio-kfx --audio-json audio.json --mode t --target both --out beat.ass --compact",
            "font-assist": "python3 scripts/craft_bridge.py font-assist MyFont.ttf --compact",
            "recipe": "python3 scripts/craft_bridge.py recipe list --compact",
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
        "mask-to-ass": mask_to_ass_subcommand,
        "extract-keyframes": extract_keyframes_subcommand,
        "extract-masks": extract_masks_subcommand,
        "extract-cornerpin": extract_cornerpin_subcommand,
        "extract-audio-kfx": extract_audio_kfx_subcommand,
        "font-assist": font_assist_subcommand,
        "recipe": recipe_subcommand,
        "keyframes-to-ass": keyframes_to_ass_subcommand,
        "render-compare": render_compare_subcommand,
    }
    max_items = max(50, len(CRAFT_RECIPES)) if args.subcommand == "recipe" else 12
    return int(aio.run_with_compact_stdout(lambda: dispatch[args.subcommand](args), compact=args.compact, max_items=max_items) or 0)


if __name__ == "__main__":
    sys.exit(main())
