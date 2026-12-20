#!/usr/bin/env python3
"""Traditional fansub (DependencyControl) craft primitives for ASS Studio.

Pure Python standard-library implementations of proven Aegisub/DepCtrl
typesetting and KFX recipes, designed to be called directly or via
`motion_studio.py` subcommands:

  - Magic Triangle / Blur Gradient (PhosCity.Vector Gradient)
  - GradientByChar (lyger / line0, Vietnamese grapheme-cluster aware)
  - Layout-preserving Phantom Reveal / Typewriter (petzku.Phantom)
  - Double Border & Core-Separated Glow (unanimated Blur and Glow)
  - 3D Extruded Shadow (unanimated NecrosCopy)
  - FBF-ifier / Line2Fbf (arch.Line2Fbf)
  - FBF Transform interpolation (lyger.FbfTransform)
  - Cascade Transforms & Damped Bounce (l0.CascadeTransforms / myaa.Bounce)
  - Velocity-based Motion Blur & Directional Ghosts (Masquerade / Zahuczky)
  - Perspective Resample across PlayRes changes (arch.Resample)
  - Align & Distribute layout engine (phos.AlignAndDistribute)
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Sequence


_NUM_RE = r"[-+]?(?:\d+\.?\d*|\.\d+)"
_MOVE_RE = re.compile(
    rf"\\move\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*,\s*({_NUM_RE})"
    rf"(?:\s*,\s*({_NUM_RE})\s*,\s*({_NUM_RE}))?\s*\)"
)
_FAD_RE = re.compile(rf"\\fad\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)")
_POS_RE = re.compile(rf"\\pos\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)")
_ORG_RE = re.compile(rf"\\org\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)")
_T_BLOCK_RE = re.compile(r"\\t\(([^()]*)\)")
_OVERRIDE_BLOCK_RE = re.compile(r"\{([^}]*)\}")


def _fmt_num(val: float, decimals: int = 2) -> str:
    if decimals <= 0:
        iv = int(round(val))
        return "0" if iv == 0 else str(iv)
    s = f"{float(val):.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-", "-0") else s


def format_ass_time(ms: float) -> str:
    cs = max(0, int(round(float(ms) / 10.0)))
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    cs %= 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def format_ass_bgr(rgb: Sequence[float]) -> str:
    r = max(0, min(255, int(round(float(rgb[0])))))
    g = max(0, min(255, int(round(float(rgb[1])))))
    b = max(0, min(255, int(round(float(rgb[2])))))
    return f"&H{b:02X}{g:02X}{r:02X}&"


def parse_ass_bgr(tag: str) -> list[int]:
    m = re.search(r"&H([0-9A-Fa-f]{6})&?", str(tag))
    if not m:
        raise ValueError(f"Invalid ASS BGR color: {tag!r}")
    hx = m.group(1)
    b = int(hx[0:2], 16)
    g = int(hx[2:4], 16)
    r = int(hx[4:6], 16)
    return [r, g, b]


def format_ass_alpha(alpha_0_255: float) -> str:
    val = max(0, min(255, int(round(float(alpha_0_255)))))
    return f"&H{val:02X}&"


def _srgb8_to_oklab(rgb: Sequence[float]) -> tuple[float, float, float]:
    def _lin(c: float) -> float:
        x = max(0.0, min(1.0, float(c) / 255.0))
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

    r, g, b = _lin(rgb[0]), _lin(rgb[1]), _lin(rgb[2])
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_ = math.copysign(abs(l) ** (1.0 / 3.0), l)
    m_ = math.copysign(abs(m) ** (1.0 / 3.0), m)
    s_ = math.copysign(abs(s) ** (1.0 / 3.0), s)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def _oklab_to_srgb8(lab: tuple[float, float, float]) -> list[float]:
    L, a, b = lab
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    b_ = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s

    def _gam(c: float) -> float:
        x = max(0.0, min(1.0, c))
        return 255.0 * (12.92 * x if x <= 0.0031308 else 1.055 * (x ** (1.0 / 2.4)) - 0.055)

    return [_gam(r), _gam(g), _gam(b_)]


def mix_rgb(c_a: Sequence[float], c_b: Sequence[float], u: float, space: str = "oklab") -> list[float]:
    t = max(0.0, min(1.0, float(u)))
    sp = (space or "oklab").lower()
    if sp == "srgb":
        return [float(c_a[k]) + t * (float(c_b[k]) - float(c_a[k])) for k in range(3)]
    la, lb = _srgb8_to_oklab(c_a), _srgb8_to_oklab(c_b)
    if sp == "oklch":
        ca = math.hypot(la[1], la[2])
        cb = math.hypot(lb[1], lb[2])
        if ca >= 0.02 and cb >= 0.02:
            ha, hb = math.atan2(la[2], la[1]), math.atan2(lb[2], lb[1])
            dh = (hb - ha + math.pi) % (2.0 * math.pi) - math.pi
            L = la[0] + t * (lb[0] - la[0])
            C = ca + t * (cb - ca)
            H = ha + t * dh
            return _oklab_to_srgb8((L, C * math.cos(H), C * math.sin(H)))
    if sp in ("oklab", "oklch"):
        return _oklab_to_srgb8((
            la[0] + t * (lb[0] - la[0]),
            la[1] + t * (lb[1] - la[1]),
            la[2] + t * (lb[2] - la[2]),
        ))
    raise ValueError(f"Unsupported color space: {space!r} (expected srgb, oklab, or oklch)")


def mix_multi_stop(colors: Sequence[Sequence[float]], u: float, space: str = "oklab") -> list[float]:
    if len(colors) < 2:
        raise ValueError("colors_rgb must contain at least 2 RGB stops")
    t = max(0.0, min(1.0, float(u)))
    scaled = t * (len(colors) - 1)
    seg = min(len(colors) - 2, int(math.floor(scaled)))
    local_u = scaled - seg
    return mix_rgb(colors[seg], colors[seg + 1], local_u, space=space)


def split_graphemes(text: str) -> list[str]:
    """Split text into user-perceived character clusters (preserving Vietnamese combining marks
    and ASS line breaks like \\N / \\n / \\h as atomic tokens)."""
    norm = unicodedata.normalize("NFC", text)
    clusters: list[str] = []
    i = 0
    n = len(norm)
    while i < n:
        if norm[i] == "\\" and i + 1 < n and norm[i + 1] in ("N", "n", "h"):
            clusters.append(norm[i:i + 2])
            i += 2
            continue
        cur = norm[i]
        i += 1
        while i < n and unicodedata.combining(norm[i]) != 0:
            cur += norm[i]
            i += 1
        clusters.append(cur)
    return clusters


def _ease_value(u: float, easing: str = "linear", accel: float = 1.0) -> float:
    t = max(0.0, min(1.0, float(u)))
    name = (easing or "linear").lower()
    if name == "linear":
        return math.pow(t, max(0.05, float(accel))) if abs(accel - 1.0) > 1e-6 else t
    if name in ("ease-in", "quad-in"):
        return t * t
    if name in ("ease-out", "quad-out"):
        return 1.0 - (1.0 - t) * (1.0 - t)
    if name in ("ease-in-out", "smoothstep"):
        return t * t * (3.0 - 2.0 * t)
    if name == "cubic-out":
        return 1.0 - (1.0 - t) ** 3
    if name == "cubic-in":
        return t ** 3
    if name == "expo-out":
        return 1.0 if t >= 1.0 else 1.0 - (2.0 ** (-10.0 * t))
    if name == "back-out":
        c1 = 1.70158
        c3 = c1 + 1.0
        return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)
    raise ValueError(f"Unsupported easing: {easing!r}")


# ---------------------------------------------------------------------------
# 1. Magic Triangle / Blur Gradient (PhosCity.Vector Gradient)
# ---------------------------------------------------------------------------

def generate_magic_gradient(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate a 2- or 3-layer Magic Triangle / Blur Gradient (PhosCity.Vector Gradient).

    Replaces 40-120 clip-strip lines with 2-3 smooth vector/clipped layers using
    calibrated \\blur across an arbitrary angle. Ideal for soft backgrounds,
    cards, and signs when JASSUB/Web or cache budgets matter.
    """
    x0, y0, x1, y1 = [float(v) for v in spec["bounds"]]
    if x1 <= x0 or y1 <= y0:
        raise ValueError("bounds [x0, y0, x1, y1] must satisfy x1 > x0 and y1 > y0")
    colors = spec.get("colors_rgb", [[255, 255, 255], [40, 80, 200]])
    if len(colors) < 2:
        raise ValueError("colors_rgb must have 2 or 3 RGB stops")
    angle_deg = float(spec.get("angle_deg", 90.0))
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    start_str = format_ass_time(float(spec.get("start_ms", 0)))
    end_str = format_ass_time(float(spec.get("end_ms", 5000)))
    clip_drawing = spec.get("clip_drawing")  # Optional \p1 shape to clip the gradient
    extra_tags = spec.get("extra_tags", "")

    w = x1 - x0
    h = y1 - y0
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    diag = math.hypot(w, h)
    blur_px = float(spec.get("blur_px", max(8.0, min(120.0, diag * 0.22))))
    pad = blur_px * 2.5

    # Directional unit vector along gradient axis (0 deg = left->right, 90 deg = top->bottom).
    rad = math.radians(angle_deg)
    dx, dy = math.cos(rad), math.sin(rad)
    tx, ty = -dy, dx

    # Outer clip keeps blurred triangles strictly inside target bounds or custom vector mask.
    if clip_drawing:
        clip_tag = f"\\clip({clip_drawing})"
    else:
        clip_tag = f"\\clip({_fmt_num(x0, 1)},{_fmt_num(y0, 1)},{_fmt_num(x1, 1)},{_fmt_num(y1, 1)})"

    # Layer 0: solid base fill covering full bounds with first color stop.
    c0_bgr = format_ass_bgr(colors[0])
    base_rect = (
        f"m {_fmt_num(x0 - 2, 1)} {_fmt_num(y0 - 2, 1)} "
        f"l {_fmt_num(x1 + 2, 1)} {_fmt_num(y0 - 2, 1)} "
        f"{_fmt_num(x1 + 2, 1)} {_fmt_num(y1 + 2, 1)} "
        f"{_fmt_num(x0 - 2, 1)} {_fmt_num(y1 + 2, 1)}"
    )
    lines: list[str] = []
    lines.append(
        f"Dialogue: {layer},{start_str},{end_str},{style},,0,0,0,ass-studio:magic-grad-base,"
        f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c{c0_bgr}{clip_tag}{extra_tags}\\p1}}{base_rect}{{\\p0}}"
    )

    # Half-plane polygon extending toward the end stop (+d), blurred to feather smoothly into base.
    def _half_poly(shift_along: float, half_len: float) -> str:
        # Center of split line along gradient direction
        ox = cx + shift_along * dx
        oy = cy + shift_along * dy
        p1 = (ox - (diag + pad) * tx, oy - (diag + pad) * ty)
        p2 = (ox + (diag + pad) * tx, oy + (diag + pad) * ty)
        p3 = (p2[0] + half_len * dx, p2[1] + half_len * dy)
        p4 = (p1[0] + half_len * dx, p1[1] + half_len * dy)
        return (
            f"m {_fmt_num(p1[0], 1)} {_fmt_num(p1[1], 1)} "
            f"l {_fmt_num(p2[0], 1)} {_fmt_num(p2[1], 1)} "
            f"{_fmt_num(p3[0], 1)} {_fmt_num(p3[1], 1)} "
            f"{_fmt_num(p4[0], 1)} {_fmt_num(p4[1], 1)}"
        )

    span_proj = abs(w * dx) + abs(h * dy)
    if len(colors) == 2:
        c1_bgr = format_ass_bgr(colors[1])
        poly_end = _half_poly(0.0, span_proj + pad)
        lines.append(
            f"Dialogue: {layer + 1},{start_str},{end_str},{style},,0,0,0,ass-studio:magic-grad-top,"
            f"{{\\an7\\pos(0,0)\\bord0\\shad0\\blur{_fmt_num(blur_px, 1)}\\1c{c1_bgr}{clip_tag}{extra_tags}\\p1}}"
            f"{poly_end}{{\\p0}}"
        )
    else:
        # 3-stop gradient: middle band + end half-plane.
        c_mid = format_ass_bgr(colors[1])
        c_end = format_ass_bgr(colors[-1])
        mid_poly = _half_poly(-span_proj * 0.12, span_proj * 0.55 + pad * 0.5)
        end_poly = _half_poly(span_proj * 0.25, span_proj + pad)
        lines.append(
            f"Dialogue: {layer + 1},{start_str},{end_str},{style},,0,0,0,ass-studio:magic-grad-mid,"
            f"{{\\an7\\pos(0,0)\\bord0\\shad0\\blur{_fmt_num(blur_px * 0.85, 1)}\\1c{c_mid}{clip_tag}{extra_tags}\\p1}}"
            f"{mid_poly}{{\\p0}}"
        )
        lines.append(
            f"Dialogue: {layer + 2},{start_str},{end_str},{style},,0,0,0,ass-studio:magic-grad-end,"
            f"{{\\an7\\pos(0,0)\\bord0\\shad0\\blur{_fmt_num(blur_px * 0.85, 1)}\\1c{c_end}{clip_tag}{extra_tags}\\p1}}"
            f"{end_poly}{{\\p0}}"
        )

    return {
        "schema": "ass-studio.magic-gradient.v1",
        "layer_count": len(lines),
        "blur_px": round(blur_px, 2),
        "angle_deg": angle_deg,
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 2. GradientByChar (lyger / line0, Vietnamese cluster-safe)
# ---------------------------------------------------------------------------

def generate_gradient_by_char(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate a single Dialogue line with per-character inline \\1c (and optional \\3c)
    interpolated in OKLab / OKLCH / sRGB. Preserves Vietnamese combining clusters."""
    text = str(spec["text"])
    colors = spec.get("colors_rgb", [[255, 220, 120], [255, 90, 60]])
    border_colors = spec.get("border_colors_rgb")
    space = str(spec.get("color_space", "oklab")).lower()
    accel = float(spec.get("accel", 1.0))
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    start_str = format_ass_time(float(spec.get("start_ms", 0)))
    end_str = format_ass_time(float(spec.get("end_ms", 5000)))
    base_tags = str(spec.get("base_tags", ""))

    clusters = split_graphemes(text)
    visible_indices = [
        i for i, ch in enumerate(clusters)
        if ch not in (" ", "\t", "\\N", "\\n", "\\h")
    ]
    denom = max(1, len(visible_indices) - 1)
    vis_rank = {idx: rank for rank, idx in enumerate(visible_indices)}

    parts: list[str] = []
    if base_tags:
        parts.append("{" + base_tags.strip("{}") + "}")

    char_colors: list[dict[str, Any]] = []
    for idx, ch in enumerate(clusters):
        if idx not in vis_rank:
            parts.append(ch)
            continue
        u = math.pow(vis_rank[idx] / denom, max(0.05, accel)) if len(visible_indices) > 1 else 0.0
        rgb = mix_multi_stop(colors, u, space=space)
        c1 = format_ass_bgr(rgb)
        tag = f"\\1c{c1}"
        c3 = None
        if border_colors and len(border_colors) >= 2:
            brgb = mix_multi_stop(border_colors, u, space=space)
            c3 = format_ass_bgr(brgb)
            tag += f"\\3c{c3}"
        parts.append(f"{{{tag}}}{ch}")
        char_colors.append({"char": ch, "u": round(u, 4), "c1": c1, "c3": c3})

    styled_text = "".join(parts)
    line = f"Dialogue: {layer},{start_str},{end_str},{style},,0,0,0,ass-studio:grad-char,{styled_text}"
    return {
        "schema": "ass-studio.gradient-by-char.v1",
        "color_space": space,
        "grapheme_count": len(visible_indices),
        "characters": char_colors,
        "styled_text": styled_text,
        "line": line,
    }


# ---------------------------------------------------------------------------
# 3. Phantom Reveal / Typewriter (petzku.Phantom)
# ---------------------------------------------------------------------------

def generate_phantom_reveal(spec: dict[str, Any]) -> dict[str, Any]:
    """Layout-preserving progressive text reveal / typewriter (petzku.Phantom).

    Wraps unrevealed characters in {\\alpha&HFF&} so the full string's shaping,
    kerning, and \\an5/\\an2 center alignment never shift by a single subpixel.
    """
    text = str(spec["text"])
    start_ms = float(spec.get("start_ms", 0))
    end_ms = float(spec.get("end_ms", 2000))
    hold_end_ms = float(spec.get("hold_end_ms", end_ms))
    direction = str(spec.get("direction", "ltr")).lower()  # ltr | rtl | center
    unit = str(spec.get("unit", "char")).lower()  # char | word
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    base_tags = str(spec.get("base_tags", "")).strip("{}")
    fade_char_ms = float(spec.get("fade_char_ms", 0.0))

    if end_ms <= start_ms:
        raise ValueError("end_ms must be greater than start_ms")

    if unit == "word":
        # Preserve spaces as attached tokens
        tokens = re.findall(r"\S+\s*|\s+", unicodedata.normalize("NFC", text))
    else:
        tokens = split_graphemes(text)

    if not tokens:
        return {"schema": "ass-studio.phantom-reveal.v1", "step_count": 0, "lines": []}

    n = len(tokens)
    step_ms = (end_ms - start_ms) / n
    lines: list[str] = []

    def _build_body(revealed_set: set[int], active_idx: int | None = None) -> str:
        out: list[str] = []
        if base_tags:
            out.append("{" + base_tags + "}")
        hidden = False
        for i, tok in enumerate(tokens):
            is_rev = i in revealed_set
            if active_idx is not None and i == active_idx and fade_char_ms > 0:
                out.append(f"{{\\alpha&HFF&\\t(0,{int(round(fade_char_ms))},\\alpha&H00&)}}{tok}")
                hidden = False
            elif is_rev:
                if hidden:
                    out.append("{\\alpha&H00&}")
                    hidden = False
                out.append(tok)
            else:
                if not hidden:
                    out.append("{\\alpha&HFF&}")
                    hidden = True
                out.append(tok)
        return "".join(out)

    # Build reveal order
    if direction == "rtl":
        order = list(range(n - 1, -1, -1))
    elif direction == "center":
        mid = (n - 1) / 2.0
        order = sorted(range(n), key=lambda idx: (abs(idx - mid), idx))
    else:
        order = list(range(n))

    revealed: set[int] = set()
    for step_idx, tok_idx in enumerate(order):
        revealed.add(tok_idx)
        t0 = start_ms + step_idx * step_ms
        is_last = step_idx == n - 1
        t1 = max(end_ms, hold_end_ms) if is_last else (start_ms + (step_idx + 1) * step_ms)
        body = _build_body(revealed, active_idx=tok_idx if fade_char_ms > 0 else None)
        lines.append(
            f"Dialogue: {layer},{format_ass_time(t0)},{format_ass_time(t1)},{style},,0,0,0,"
            f"ass-studio:phantom,{body}"
        )

    return {
        "schema": "ass-studio.phantom-reveal.v1",
        "direction": direction,
        "unit": unit,
        "step_count": len(lines),
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 4. Double Border & Glow (unanimated Blur and Glow)
# ---------------------------------------------------------------------------

def generate_double_border(spec: dict[str, Any]) -> dict[str, Any]:
    """Split a sign event into clean multi-layer double border + optional core-separated glow."""
    text = str(spec["text"])
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    start_str = format_ass_time(float(spec.get("start_ms", 0)))
    end_str = format_ass_time(float(spec.get("end_ms", 5000)))
    base_tags = str(spec.get("base_tags", "")).strip("{}")

    inner_bord = float(spec.get("inner_bord", 2.0))
    outer_bord = float(spec.get("outer_bord", 5.0))
    inner_blur = float(spec.get("inner_blur", 0.6))
    outer_blur = float(spec.get("outer_blur", 1.0))
    fill_bgr = format_ass_bgr(spec["fill_rgb"]) if "fill_rgb" in spec else spec.get("fill_bgr", "&HFFFFFF&")
    inner_bgr = format_ass_bgr(spec["inner_border_rgb"]) if "inner_border_rgb" in spec else spec.get("inner_border_bgr", "&H000000&")
    outer_bgr = format_ass_bgr(spec["outer_border_rgb"]) if "outer_border_rgb" in spec else spec.get("outer_border_bgr", "&HFFFFFF&")

    glow = spec.get("glow")  # Optional dict: {bord, blur, alpha, rgb/bgr}
    lines: list[str] = []
    cur_layer = layer

    if glow:
        g_bord = float(glow.get("bord", outer_bord + 4.0))
        g_blur = float(glow.get("blur", 8.0))
        g_alpha = format_ass_alpha(float(glow.get("alpha", 110)))
        g_bgr = format_ass_bgr(glow["rgb"]) if "rgb" in glow else glow.get("bgr", outer_bgr)
        lines.append(
            f"Dialogue: {cur_layer},{start_str},{end_str},{style},,0,0,0,ass-studio:glow-layer,"
            f"{{{base_tags}\\bord{_fmt_num(g_bord)}\\blur{_fmt_num(g_blur)}\\shad0"
            f"\\1a&HFF&\\3c{g_bgr}\\3a{g_alpha}}}{text}"
        )
        cur_layer += 1

    # Outer border underlay (transparent fill so inner border stays crisp)
    lines.append(
        f"Dialogue: {cur_layer},{start_str},{end_str},{style},,0,0,0,ass-studio:outer-border,"
        f"{{{base_tags}\\bord{_fmt_num(outer_bord)}\\blur{_fmt_num(outer_blur)}\\shad0"
        f"\\1a&HFF&\\3c{outer_bgr}}}{text}"
    )
    cur_layer += 1

    # Inner fill + inner border top layer
    lines.append(
        f"Dialogue: {cur_layer},{start_str},{end_str},{style},,0,0,0,ass-studio:inner-core,"
        f"{{{base_tags}\\bord{_fmt_num(inner_bord)}\\blur{_fmt_num(inner_blur)}\\shad0"
        f"\\1c{fill_bgr}\\3c{inner_bgr}}}{text}"
    )

    return {
        "schema": "ass-studio.double-border.v1",
        "layer_count": len(lines),
        "has_glow": bool(glow),
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 5. 3D Extruded Shadow (unanimated NecrosCopy)
# ---------------------------------------------------------------------------

def generate_extrude_3d(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate N intermediate extruded layers connecting base \\pos to (pos_x + xshad, pos_y + yshad)."""
    text = str(spec["text"])
    pos = [float(v) for v in spec["pos"]]
    dx = float(spec.get("xshad", 8.0))
    dy = float(spec.get("yshad", 8.0))
    steps = max(1, int(spec.get("steps", max(2, int(math.ceil(math.hypot(dx, dy)))))))
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    start_str = format_ass_time(float(spec.get("start_ms", 0)))
    end_str = format_ass_time(float(spec.get("end_ms", 5000)))
    base_tags = str(spec.get("base_tags", "")).strip("{}")
    extrude_colors = spec.get("extrude_colors_rgb", [[60, 60, 80], [20, 20, 35]])
    front_rgb = spec.get("front_rgb")
    space = str(spec.get("color_space", "oklab")).lower()

    lines: list[str] = []
    # Back-to-front so painter's algorithm stacks extrusion cleanly behind the front face.
    for idx in range(steps, 0, -1):
        u = idx / float(steps)
        px = pos[0] + dx * u
        py = pos[1] + dy * u
        rgb = mix_multi_stop(extrude_colors, u, space=space) if len(extrude_colors) >= 2 else extrude_colors[0]
        bgr = format_ass_bgr(rgb)
        lines.append(
            f"Dialogue: {layer},{start_str},{end_str},{style},,0,0,0,ass-studio:extrude-3d,"
            f"{{{base_tags}\\pos({_fmt_num(px)},{_fmt_num(py)})\\shad0\\1c{bgr}\\3c{bgr}}}{text}"
        )

    front_tag = f"\\1c{format_ass_bgr(front_rgb)}" if front_rgb else ""
    lines.append(
        f"Dialogue: {layer + 1},{start_str},{end_str},{style},,0,0,0,ass-studio:extrude-front,"
        f"{{{base_tags}\\pos({_fmt_num(pos[0])},{_fmt_num(pos[1])})\\shad0{front_tag}}}{text}"
    )

    return {
        "schema": "ass-studio.extrude-3d.v1",
        "extrude_steps": steps,
        "layer_count": len(lines),
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 6. FBF-ifier / Line2Fbf (arch.Line2Fbf)
# ---------------------------------------------------------------------------

def bake_line_to_fbf(spec: dict[str, Any]) -> dict[str, Any]:
    """Bake \\move, \\fad, and scalar \\t tags into static per-frame Dialogue lines
    so tracking/post-effects never trigger libass FBF \\t restarts."""
    text = str(spec["text"])
    start_ms = float(spec.get("start_ms", 0))
    end_ms = float(spec.get("end_ms", 1000))
    fps = float(spec.get("fps", 24000.0 / 1001.0))
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    if end_ms <= start_ms or fps <= 0:
        raise ValueError("end_ms must exceed start_ms and fps must be > 0")

    frame_ms = 1000.0 / fps
    dur_ms = end_ms - start_ms

    # Extract \move, \fad, \pos from the first override block if present.
    move_m = _MOVE_RE.search(text)
    fad_m = _FAD_RE.search(text)
    pos_m = _POS_RE.search(text)

    # Strip \move and \fad from template text; keep remaining static tags & visible text.
    clean_text = _MOVE_RE.sub("", text)
    clean_text = _FAD_RE.sub("", clean_text)
    if move_m:
        clean_text = _POS_RE.sub("", clean_text)

    # Parse simple scalar \t(t1,t2,[accel,]\tagVal) animations.
    t_anims: list[dict[str, Any]] = []

    def _collect_t(match: re.Match) -> str:
        body = match.group(1)
        parts = [p.strip() for p in body.split(",")]
        t1, t2, accel = 0.0, dur_ms, 1.0
        tag_str = parts[-1]
        if len(parts) == 2:
            accel = float(parts[0])
        elif len(parts) == 3:
            t1, t2 = float(parts[0]), float(parts[1])
        elif len(parts) >= 4:
            t1, t2, accel = float(parts[0]), float(parts[1]), float(parts[2])
        for tag_name, val_str in re.findall(r"\\(fscx|fscy|frz|frx|fry|blur|bord|fs|fax|fay)(-?\d+(?:\.\d+)?)", tag_str):
            t_anims.append({
                "tag": tag_name,
                "t1": t1,
                "t2": max(t1 + 1e-6, t2),
                "accel": accel,
                "target": float(val_str),
            })
        return ""

    clean_text = _T_BLOCK_RE.sub(_collect_t, clean_text)
    clean_text = clean_text.replace("{}", "")

    # Extract initial scalar baselines for tags animated by \t.
    defaults = {"fscx": 100.0, "fscy": 100.0, "frz": 0.0, "frx": 0.0, "fry": 0.0, "blur": 0.0, "bord": 0.0, "fs": 40.0, "fax": 0.0, "fay": 0.0}
    init_vals = dict(defaults)
    for tag_name in defaults:
        m0 = re.search(rf"\\{tag_name}({_NUM_RE})", clean_text)
        if m0:
            init_vals[tag_name] = float(m0.group(1))

    # Strip overwritten initial tags from the leading override block so baked per-frame
    # tags are never silently overridden by a trailing duplicate tag in libass.
    animated_tags = sorted({a["tag"] for a in t_anims})
    if clean_text.startswith("{") and "}" in clean_text and (animated_tags or fad_m):
        end_b = clean_text.find("}")
        lead_blk = clean_text[1:end_b]
        for tag_name in animated_tags:
            lead_blk = re.sub(rf"\\{tag_name}{_NUM_RE}", "", lead_blk)
        if fad_m:
            lead_blk = re.sub(r"\\alpha&H[0-9A-Fa-f]+&?", "", lead_blk)
        clean_text = (f"{{{lead_blk}}}" if lead_blk else "") + clean_text[end_b + 1:]

    lines: list[str] = []
    frame_count = max(1, int(math.ceil(dur_ms / frame_ms)))
    for i in range(frame_count):
        f_start = start_ms + i * frame_ms
        f_end = min(end_ms, start_ms + (i + 1) * frame_ms)
        if f_end <= f_start:
            break
        rel_mid = ((f_start + f_end) * 0.5) - start_ms
        injected: list[str] = []

        if move_m:
            x1, y1, x2, y2 = [float(move_m.group(k)) for k in (1, 2, 3, 4)]
            mt1 = float(move_m.group(5)) if move_m.group(5) is not None else 0.0
            mt2 = float(move_m.group(6)) if move_m.group(6) is not None else dur_ms
            u = 0.0 if rel_mid <= mt1 else (1.0 if rel_mid >= mt2 else (rel_mid - mt1) / max(1e-6, mt2 - mt1))
            px = x1 + u * (x2 - x1)
            py = y1 + u * (y2 - y1)
            injected.append(f"\\pos({_fmt_num(px)},{_fmt_num(py)})")
        elif pos_m and "\\pos(" not in clean_text:
            injected.append(pos_m.group(0))

        if fad_m:
            fin = float(fad_m.group(1))
            fout = float(fad_m.group(2))
            opacity = 1.0
            if fin > 0 and rel_mid < fin:
                opacity = min(opacity, max(0.0, rel_mid / fin))
            if fout > 0 and (dur_ms - rel_mid) < fout:
                opacity = min(opacity, max(0.0, (dur_ms - rel_mid) / fout))
            injected.append(f"\\alpha{format_ass_alpha((1.0 - opacity) * 255.0)}")

        if t_anims:
            cur_vals = dict(init_vals)
            for anim in t_anims:
                if rel_mid <= anim["t1"]:
                    continue
                u = min(1.0, (rel_mid - anim["t1"]) / (anim["t2"] - anim["t1"]))
                u_e = math.pow(u, max(0.05, anim["accel"]))
                tag = anim["tag"]
                cur_vals[tag] = cur_vals[tag] + u_e * (anim["target"] - cur_vals[tag])
            seen_tags = sorted({a["tag"] for a in t_anims})
            for tag in seen_tags:
                injected.append(f"\\{tag}{_fmt_num(cur_vals[tag])}")

        prefix = "{" + "".join(injected) + "}" if injected else ""
        # Merge into existing leading override block if present
        if prefix and clean_text.startswith("{"):
            out_body = "{" + "".join(injected) + clean_text[1:]
        else:
            out_body = prefix + clean_text
        lines.append(
            f"Dialogue: {layer},{format_ass_time(f_start)},{format_ass_time(f_end)},{style},,0,0,0,"
            f"ass-studio:fbf-baked,{out_body}"
        )

    return {
        "schema": "ass-studio.fbf-bake.v1",
        "fps": fps,
        "frame_count": len(lines),
        "baked_move": bool(move_m),
        "baked_fad": bool(fad_m),
        "baked_t_count": len(t_anims),
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 7. FBF Transform (lyger.FbfTransform)
# ---------------------------------------------------------------------------

def fbf_transform(spec: dict[str, Any]) -> dict[str, Any]:
    """Interpolate scalar, color, alpha, or \\pos tags smoothly across an existing FBF cue list."""
    cues = spec["lines"]
    if not cues:
        return {"schema": "ass-studio.fbf-transform.v1", "count": 0, "lines": []}
    easing = str(spec.get("easing", "linear"))
    accel = float(spec.get("accel", 1.0))
    space = str(spec.get("color_space", "oklab"))
    # Properties dict: e.g. {"alpha": [255, 0], "fscx": [80, 100], "1c": [[255,0,0], [0,255,0]], "pos_offset": [[0,20],[0,0]]}
    props: dict[str, Any] = spec.get("properties", {})

    n = len(cues)
    out_lines: list[str] = []
    for i, line in enumerate(cues):
        u_raw = i / float(max(1, n - 1)) if n > 1 else 1.0
        u = _ease_value(u_raw, easing=easing, accel=accel)
        tags: list[str] = []
        for k, pair in props.items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"Property {k!r} must be a [start, end] pair")
            a, b = pair
            if k in ("1c", "2c", "3c", "4c"):
                rgb = mix_rgb(a, b, u, space=space)
                tags.append(f"\\{k}{format_ass_bgr(rgb)}")
            elif k in ("alpha", "1a", "2a", "3a", "4a"):
                val = float(a) + u * (float(b) - float(a))
                tags.append(f"\\{k}{format_ass_alpha(val)}")
            elif k == "pos":
                px = float(a[0]) + u * (float(b[0]) - float(a[0]))
                py = float(a[1]) + u * (float(b[1]) - float(a[1]))
                tags.append(f"\\pos({_fmt_num(px)},{_fmt_num(py)})")
            else:
                val = float(a) + u * (float(b) - float(a))
                tags.append(f"\\{k}{_fmt_num(val)}")

        tag_blob = "".join(tags)
        has_new_pos = "pos" in props
        if tag_blob:
            # Inject into first override block of Dialogue text (field index 9) or prepend to raw text.
            if line.startswith("Dialogue:"):
                parts = line.split(",", 9)
                body = parts[9]
                if body.startswith("{"):
                    end_b = body.find("}")
                    if end_b != -1:
                        blk = body[1:end_b]
                        if has_new_pos:
                            blk = _POS_RE.sub("", blk)
                        parts[9] = "{" + blk + tag_blob + "}" + body[end_b + 1:]
                    else:
                        parts[9] = "{" + tag_blob + "}" + body
                else:
                    parts[9] = "{" + tag_blob + "}" + body
                out_lines.append(",".join(parts))
            else:
                out_lines.append("{" + tag_blob + "}" + line)
        else:
            out_lines.append(line)

    return {
        "schema": "ass-studio.fbf-transform.v1",
        "easing": easing,
        "count": len(out_lines),
        "lines": out_lines,
    }


# ---------------------------------------------------------------------------
# 8. Cascade Transforms & Damped Bounce (l0.CascadeTransforms / myaa.Bounce)
# ---------------------------------------------------------------------------

def generate_cascade_or_bounce(spec: dict[str, Any]) -> dict[str, Any]:
    """Generate staggered per-character/item cascade transforms OR damped bounce physics keyframes."""
    mode = str(spec.get("mode", "cascade")).lower()
    if mode == "bounce":
        start_ms = float(spec.get("start_ms", 0))
        duration_ms = float(spec.get("duration_ms", 1000))
        fps = float(spec.get("fps", 24.0))
        pos = [float(v) for v in spec.get("pos", [960.0, 540.0])]
        drop_px = float(spec.get("drop_px", 140.0))
        restitution = max(0.05, min(0.95, float(spec.get("restitution", 0.55))))
        bounces = max(1, int(spec.get("bounces", 3)))
        squash_pct = float(spec.get("squash_pct", 12.0))

        # Partition normalized time [0, 1] across initial drop + N bounce arcs proportional to sqrt(h)
        heights = [drop_px * (restitution ** (2 * k)) for k in range(bounces + 1)]
        seg_durations = [math.sqrt(heights[0])] + [2.0 * math.sqrt(h) for h in heights[1:]]
        total_w = sum(seg_durations)
        cum = [0.0]
        for w in seg_durations:
            cum.append(cum[-1] + w / total_w)

        n_frames = max(2, int(round((duration_ms / 1000.0) * fps)))
        frames: list[dict[str, Any]] = []
        for i in range(n_frames):
            u = i / float(n_frames - 1)
            t_ms = start_ms + u * duration_ms
            # Find active segment
            seg_idx = len(seg_durations) - 1
            for s in range(len(seg_durations)):
                if u <= cum[s + 1] + 1e-9:
                    seg_idx = s
                    break
            u0, u1 = cum[seg_idx], cum[seg_idx + 1]
            lu = (u - u0) / max(1e-9, u1 - u0)
            if seg_idx == 0:
                # Free fall from -drop_px to 0
                y_off = -heights[0] * (1.0 - lu * lu)
                impact = max(0.0, 1.0 - abs(1.0 - lu) * 8.0)
            else:
                # Parabolic bounce arc: 0 -> -h -> 0
                y_off = -heights[seg_idx] * (4.0 * lu * (1.0 - lu))
                impact = max(0.0, 1.0 - min(lu, 1.0 - lu) * 8.0) * (restitution ** seg_idx)

            sx = 100.0 + squash_pct * impact
            sy = 100.0 - squash_pct * impact
            cur_y = pos[1] + y_off
            frames.append({
                "frame": i,
                "time_ms": round(t_ms, 2),
                "pos": [round(pos[0], 2), round(cur_y, 2)],
                "fscx": round(sx, 2),
                "fscy": round(sy, 2),
                "ass_tag_snippet": f"\\pos({_fmt_num(pos[0])},{_fmt_num(cur_y)})\\fscx{_fmt_num(sx)}\\fscy{_fmt_num(sy)}",
            })
        return {
            "schema": "ass-studio.cascade-bounce.v1",
            "mode": "bounce",
            "frame_count": len(frames),
            "frames": frames,
        }

    # Cascade mode: stagger \t(t0, t1, accel, tags) across characters or items.
    items = spec.get("items") or split_graphemes(str(spec.get("text", "")))
    stagger_ms = float(spec.get("stagger_ms", 45.0))
    elem_dur_ms = float(spec.get("element_duration_ms", 220.0))
    accel = float(spec.get("accel", 0.7))
    start_ms = float(spec.get("start_ms", 0))
    end_ms = float(spec.get("end_ms", max(start_ms + 2000.0, start_ms + len(items) * stagger_ms + elem_dur_ms)))
    init_tags = str(spec.get("init_tags", "\\alpha&HFF&\\fscx120\\fscy120")).strip("{}")
    target_tags = str(spec.get("target_tags", "\\alpha&H00&\\fscx100\\fscy100")).strip("{}")
    layer = int(spec.get("layer", 0))
    style = spec.get("style", "Default")
    base_pos = [float(v) for v in spec.get("pos", [960.0, 540.0])]
    advance_px = float(spec.get("advance_px", 36.0))
    an = int(spec.get("alignment", 5))

    lines: list[str] = []
    start_str = format_ass_time(start_ms)
    end_str = format_ass_time(end_ms)
    total_w = max(0, len(items) - 1) * advance_px
    x_origin = base_pos[0] - total_w * 0.5
    for idx, ch in enumerate(items):
        if ch.strip() == "":
            continue
        t0 = int(round(idx * stagger_ms))
        t1 = int(round(t0 + elem_dur_ms))
        px = x_origin + idx * advance_px
        tag = f"{{\\an{an}\\pos({_fmt_num(px)},{_fmt_num(base_pos[1])}){init_tags}\\t({t0},{t1},{_fmt_num(accel)},{target_tags})}}"
        lines.append(
            f"Dialogue: {layer},{start_str},{end_str},{style},,0,0,0,ass-studio:cascade,{tag}{ch}"
        )
    return {
        "schema": "ass-studio.cascade-bounce.v1",
        "mode": "cascade",
        "element_count": len(lines),
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# 9. Velocity-Based Motion Blur & Directional Ghosts (Masquerade / Zahuczky)
# ---------------------------------------------------------------------------

def inject_velocity_motion_blur(spec: dict[str, Any]) -> dict[str, Any]:
    """Compute per-frame velocity (dx, dy) across FBF Dialogue lines (or track frames)
    and inject velocity-proportional \\blur or directional ghost layers."""
    cues = spec["lines"]
    shutter = float(spec.get("shutter_scale", 0.35))
    max_blur = float(spec.get("max_blur", 12.0))
    min_speed = float(spec.get("min_speed_px", 1.5))
    ghosts = max(0, int(spec.get("ghost_samples", 0)))

    positions: list[tuple[float, float] | None] = []
    for ln in cues:
        m = _POS_RE.search(ln)
        positions.append((float(m.group(1)), float(m.group(2))) if m else None)

    n = len(cues)
    out_lines: list[str] = []
    velocities: list[dict[str, Any]] = []

    for i, ln in enumerate(cues):
        p_cur = positions[i]
        vx, vy = 0.0, 0.0
        if p_cur is not None:
            p_prev = positions[i - 1] if i > 0 else None
            p_next = positions[i + 1] if i + 1 < n else None
            if p_prev is not None and p_next is not None:
                vx = 0.5 * (p_next[0] - p_prev[0])
                vy = 0.5 * (p_next[1] - p_prev[1])
            elif p_prev is not None:
                vx = p_cur[0] - p_prev[0]
                vy = p_cur[1] - p_prev[1]
            elif p_next is not None:
                vx = p_next[0] - p_cur[0]
                vy = p_next[1] - p_cur[1]
        speed = math.hypot(vx, vy)
        blur_val = min(max_blur, speed * shutter) if speed >= min_speed else 0.0
        velocities.append({"index": i, "vx": round(vx, 3), "vy": round(vy, 3), "speed_px": round(speed, 3), "blur": round(blur_val, 3)})

        if ghosts > 0 and speed >= min_speed and p_cur is not None:
            # Emit 2*ghosts+1 translucent directional samples along shutter interval
            total_samples = 2 * ghosts + 1
            sample_alpha = int(round((1.0 - 1.0 / total_samples) * 255.0))
            for k in range(-ghosts, ghosts + 1):
                frac = (k / float(ghosts)) * shutter * 0.5
                gx = p_cur[0] + vx * frac
                gy = p_cur[1] + vy * frac
                # Strip pre-existing \alpha in the first block so ghost alpha is not overwritten.
                base_ln = ln
                if base_ln.startswith("Dialogue:"):
                    parts = base_ln.split(",", 9)
                    body = parts[9]
                    if body.startswith("{") and "}" in body:
                        end_b = body.find("}")
                        blk = re.sub(r"\\alpha&H[0-9A-Fa-f]+&?", "", body[1:end_b])
                        parts[9] = "{" + blk + "}" + body[end_b + 1:]
                        base_ln = ",".join(parts)
                repl = f"\\pos({_fmt_num(gx)},{_fmt_num(gy)})\\alpha{format_ass_alpha(sample_alpha)}"
                g_line = _POS_RE.sub(lambda _m, r=repl: r, base_ln, count=1)
                out_lines.append(g_line)
        else:
            if blur_val > 0.05:
                btag = f"\\blur{_fmt_num(blur_val)}"
                if ln.startswith("Dialogue:"):
                    parts = ln.split(",", 9)
                    body = parts[9]
                    if body.startswith("{") and "}" in body:
                        end_b = body.find("}")
                        blk = re.sub(rf"\\blur{_NUM_RE}", "", body[1:end_b])
                        parts[9] = "{" + blk + btag + "}" + body[end_b + 1:]
                    else:
                        parts[9] = "{" + btag + "}" + body
                    out_lines.append(",".join(parts))
                else:
                    out_lines.append(f"{{{btag}}}" + ln)
            else:
                out_lines.append(ln)

    return {
        "schema": "ass-studio.motion-blur.v1",
        "ghost_samples": ghosts,
        "input_count": len(cues),
        "output_count": len(out_lines),
        "velocities": velocities,
        "lines": out_lines,
    }


# ---------------------------------------------------------------------------
# 10. Perspective Resample (arch.Resample)
# ---------------------------------------------------------------------------

def resample_perspective_tags(spec: dict[str, Any]) -> dict[str, Any]:
    """Recalculate ASS perspective tags (\\pos, \\org, \\fscx, \\fscy, \\frx, \\fry, \\frz, \\fax)
    when changing PlayRes / aspect ratio (arch.Resample equivalent)."""
    src_w, src_h = [float(v) for v in spec["src_res"]]
    dst_w, dst_h = [float(v) for v in spec["dst_res"]]
    if src_w <= 0 or src_h <= 0 or dst_w <= 0 or dst_h <= 0:
        raise ValueError("Source and destination resolutions must be positive")
    keep_aspect = bool(spec.get("preserve_aspect", True))

    sx = dst_w / src_w
    sy = dst_h / src_h
    if keep_aspect:
        # Pillar/letterbox-safe uniform scale anchored to height (standard ASS PlayResY scaling)
        scale_u = sy
        offset_x = (dst_w - src_w * scale_u) * 0.5
        offset_y = 0.0
        scale_x_ratio = 1.0
    else:
        scale_u = sy
        offset_x = 0.0
        offset_y = 0.0
        scale_x_ratio = sx / sy

    pos = [float(v) for v in spec.get("pos", [src_w * 0.5, src_h * 0.5])]
    org = [float(v) for v in spec.get("org", pos)]
    fscx = float(spec.get("fscx", 100.0))
    fscy = float(spec.get("fscy", 100.0))
    frx = float(spec.get("frx", 0.0))
    fry = float(spec.get("fry", 0.0))
    frz = float(spec.get("frz", 0.0))
    fax = float(spec.get("fax", 0.0))
    fs = float(spec.get("fs", 40.0))
    bord = float(spec.get("bord", 0.0))
    blur = float(spec.get("blur", 0.0))

    if keep_aspect:
        new_pos = [pos[0] * scale_u + offset_x, pos[1] * scale_u + offset_y]
        new_org = [org[0] * scale_u + offset_x, org[1] * scale_u + offset_y]
        new_fscx = fscx
        new_fscy = fscy
        new_fax = fax
        new_frx, new_fry, new_frz = frx, fry, frz
    else:
        new_pos = [pos[0] * sx, pos[1] * sy]
        new_org = [org[0] * sx, org[1] * sy]
        new_fscx = fscx * scale_x_ratio
        new_fscy = fscy
        # Non-uniform horizontal stretch alters shear and rotation tan angles.
        new_fax = fax * scale_x_ratio
        new_frz = math.degrees(math.atan2(math.sin(math.radians(frz)), math.cos(math.radians(frz)) * scale_x_ratio))
        new_frx = frx
        new_fry = math.degrees(math.atan(math.tan(math.radians(fry)) / max(1e-6, scale_x_ratio)))

    new_fs = fs * scale_u
    new_bord = bord * scale_u
    new_blur = blur * scale_u

    tag_block = (
        f"{{\\pos({_fmt_num(new_pos[0])},{_fmt_num(new_pos[1])})"
        f"\\org({_fmt_num(new_org[0])},{_fmt_num(new_org[1])})"
        f"\\fs{_fmt_num(new_fs)}\\fscx{_fmt_num(new_fscx)}\\fscy{_fmt_num(new_fscy)}"
        f"\\fax{_fmt_num(new_fax, 4)}\\frx{_fmt_num(new_frx)}\\fry{_fmt_num(new_fry)}\\frz{_fmt_num(new_frz)}"
        + (f"\\bord{_fmt_num(new_bord)}" if bord > 0 else "")
        + (f"\\blur{_fmt_num(new_blur)}" if blur > 0 else "")
        + "}"
    )
    return {
        "schema": "ass-studio.resample-perspective.v1",
        "src_res": [src_w, src_h],
        "dst_res": [dst_w, dst_h],
        "preserve_aspect": keep_aspect,
        "pos": [round(new_pos[0], 3), round(new_pos[1], 3)],
        "org": [round(new_org[0], 3), round(new_org[1], 3)],
        "fs": round(new_fs, 3),
        "fscx": round(new_fscx, 3),
        "fscy": round(new_fscy, 3),
        "fax": round(new_fax, 5),
        "frx": round(new_frx, 3),
        "fry": round(new_fry, 3),
        "frz": round(new_frz, 3),
        "bord": round(new_bord, 3),
        "blur": round(new_blur, 3),
        "ass_tag_block": tag_block,
    }


# ---------------------------------------------------------------------------
# 11. Align & Distribute (phos.AlignAndDistribute)
# ---------------------------------------------------------------------------

def align_distribute_events(spec: dict[str, Any]) -> dict[str, Any]:
    """Align or evenly distribute multiple ASS elements by measured/estimated bounding box.

    Each item in `items` has: `id` (optional), `pos: [x, y]`, `size: [w, h]`, `an` (default 5).
    Supported modes: left, center, right, top, middle, bottom, distribute-h, distribute-v.
    """
    mode = str(spec.get("mode", "center")).lower()
    valid = ("left", "center", "right", "top", "middle", "bottom", "distribute-h", "distribute-v")
    if mode not in valid:
        raise ValueError(f"Unsupported align/distribute mode {mode!r}; expected one of {valid}")
    items = spec.get("items", [])
    if not items:
        return {"schema": "ass-studio.align-distribute.v1", "mode": mode, "items": []}

    def _anchor_frac(an: int) -> tuple[float, float]:
        col = (an - 1) % 3  # 0 left, 1 center, 2 right
        row = (an - 1) // 3  # 0 bottom, 1 mid, 2 top
        fx = 0.0 if col == 0 else (0.5 if col == 1 else 1.0)
        fy = 1.0 if row == 0 else (0.5 if row == 1 else 0.0)
        return fx, fy

    boxes = []
    for idx, it in enumerate(items):
        px, py = float(it["pos"][0]), float(it["pos"][1])
        w, h = float(it["size"][0]), float(it["size"][1])
        an = int(it.get("an", 5))
        if not (1 <= an <= 9):
            raise ValueError(f"Item alignment 'an' must be in 1..9, got {an!r}")
        fx, fy = _anchor_frac(an)
        x0 = px - fx * w
        y0 = py - fy * h
        boxes.append({
            "index": idx,
            "id": it.get("id", idx),
            "an": an,
            "fx": fx,
            "fy": fy,
            "w": w,
            "h": h,
            "x0": x0,
            "y0": y0,
            "x1": x0 + w,
            "y1": y0 + h,
        })

    ref = spec.get("reference_box")  # Optional [x0, y0, x1, y1]
    if ref is not None:
        min_x, min_y, max_x, max_y = [float(v) for v in ref]
    else:
        min_x = min(b["x0"] for b in boxes)
        max_x = max(b["x1"] for b in boxes)
        min_y = min(b["y0"] for b in boxes)
        max_y = max(b["y1"] for b in boxes)
    mid_x = 0.5 * (min_x + max_x)
    mid_y = 0.5 * (min_y + max_y)

    if mode == "left":
        for b in boxes:
            b["x0"] = min_x
    elif mode == "right":
        for b in boxes:
            b["x0"] = max_x - b["w"]
    elif mode == "center":
        for b in boxes:
            b["x0"] = mid_x - 0.5 * b["w"]
    elif mode == "top":
        for b in boxes:
            b["y0"] = min_y
    elif mode == "bottom":
        for b in boxes:
            b["y0"] = max_y - b["h"]
    elif mode == "middle":
        for b in boxes:
            b["y0"] = mid_y - 0.5 * b["h"]
    elif mode == "distribute-h" and len(boxes) >= 3:
        ordered = sorted(boxes, key=lambda b: b["x0"] + 0.5 * b["w"])
        total_w = sum(b["w"] for b in ordered)
        span = (ordered[-1]["x1"] - ordered[0]["x0"]) if ref is None else (max_x - min_x)
        gap = (span - total_w) / float(len(ordered) - 1)
        cur = ordered[0]["x0"] if ref is None else min_x
        for b in ordered:
            b["x0"] = cur
            cur += b["w"] + gap
    elif mode == "distribute-v" and len(boxes) >= 3:
        ordered = sorted(boxes, key=lambda b: b["y0"] + 0.5 * b["h"])
        total_h = sum(b["h"] for b in ordered)
        span = (ordered[-1]["y1"] - ordered[0]["y0"]) if ref is None else (max_y - min_y)
        gap = (span - total_h) / float(len(ordered) - 1)
        cur = ordered[0]["y0"] if ref is None else min_y
        for b in ordered:
            b["y0"] = cur
            cur += b["h"] + gap

    out_items = []
    for b in boxes:
        nx = b["x0"] + b["fx"] * b["w"]
        ny = b["y0"] + b["fy"] * b["h"]
        out_items.append({
            "id": b["id"],
            "an": b["an"],
            "pos": [round(nx, 3), round(ny, 3)],
            "bbox": [round(b["x0"], 3), round(b["y0"], 3), round(b["x0"] + b["w"], 3), round(b["y0"] + b["h"], 3)],
            "ass_pos_tag": f"\\pos({_fmt_num(nx)},{_fmt_num(ny)})",
        })

    return {
        "schema": "ass-studio.align-distribute.v1",
        "mode": mode,
        "count": len(out_items),
        "items": out_items,
    }


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "depctrl_craft.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/motion_studio.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
