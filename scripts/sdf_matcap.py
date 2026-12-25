#!/usr/bin/env python3
r"""Chiseled SDF + MatCap Layered ASS Generator & Scene Black/White Floor Matcher.

Pure Python 3.12 + Pillow (zero NumPy/OpenCV dependency). Implements:
  render       - Render Vietnamese/Unicode typography through an exact 2D EDT
                 chiseled bevel normal map + Sloan Lit Sphere (MatCap) into a
                 compact 12-16 layer stacked ASS drawing (seam-free, <1ms warm).
  sample-floor - Measure P2 black floor and P98 white floor RGB from a video frame
                 (optionally scoped to --roi x,y,w,h).
  floor-clamp  - Remap \1c / \3c hex colors in an existing ASS file into the
                 plate's [black_floor .. white_floor] dynamic range.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def _load_agent_io():
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        return _common.load_agent_io()
    except ImportError:
        class _FallbackAIO:
            @staticmethod
            def add_agent_flags(p):
                p.add_argument("--compact", action="store_true", default=False)
                p.add_argument("--schema", action="store_true", default=False)
            @staticmethod
            def maybe_emit_schema(argv, script_name, parser, *, examples=None):
                toks = list(sys.argv[1:] if argv is None else argv)
                if "--schema" not in toks:
                    return None
                print(json.dumps({"schema": "ass-studio.cli-schema.v1", "command": script_name, "minimal_example": (examples or {}).get(None, "")}, ensure_ascii=False, separators=(",", ":")))
                return 0
            @staticmethod
            def emit_json(payload, *, compact=False, **_kw):
                print(json.dumps(payload, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2))
        return _FallbackAIO


def parse_rgb(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        if len(hx) != 6:
            raise ValueError(f"Invalid hex color: {raw!r}")
        return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    parts = [int(round(float(x.strip()))) for x in s.split(",") if x.strip()]
    if len(parts) != 3:
        raise ValueError(f"Expected R,G,B or #RRGGBB, got {raw!r}")
    return tuple(max(0, min(255, v)) for v in parts)


def rgb_to_ass_bgr(rgb: tuple[int, int, int]) -> str:
    return f"&H{rgb[2]:02X}{rgb[1]:02X}{rgb[0]:02X}&"


def clamp_rgb_floor(
    rgb: tuple[int, int, int],
    black_floor: tuple[int, int, int] | None,
    white_floor: tuple[int, int, int] | None,
) -> tuple[int, int, int]:
    if black_floor is None and white_floor is None:
        return rgb
    bf = black_floor or (0, 0, 0)
    wf = white_floor or (255, 255, 255)
    return tuple(
        int(round(max(0, min(255, bf[c] + (rgb[c] / 255.0) * (wf[c] - bf[c])))))
        for c in range(3)
    )


def _edt_1d(f: list[float]) -> list[float]:
    """Felzenszwalb-Huttenlocher 1D squared Euclidean distance transform in O(n)."""
    n = len(f)
    v = [0] * n
    z = [0.0] * (n + 1)
    k = 0
    v[0] = 0
    z[0] = -1e18
    z[1] = 1e18
    for q in range(1, n):
        fq = f[q]
        while True:
            vk = v[k]
            s = ((fq + q * q) - (f[vk] + vk * vk)) / (2.0 * (q - vk))
            if s <= z[k]:
                k -= 1
                if k < 0:
                    k = 0
                    break
            else:
                break
        k += 1
        v[k] = q
        z[k] = s
        z[k + 1] = 1e18
    d = [0.0] * n
    k = 0
    for q in range(n):
        while z[k + 1] < q:
            k += 1
        dq = q - v[k]
        d[q] = dq * dq + f[v[k]]
    return d


def compute_interior_edt(mask_bytes: bytes, w: int, h: int) -> list[float]:
    """Exact 2D interior Euclidean distance transform (0 outside, >0 inside)."""
    INF = 1e12
    grid = [INF if mask_bytes[i] else 0.0 for i in range(w * h)]
    for x in range(w):
        col = [grid[y * w + x] for y in range(h)]
        res = _edt_1d(col)
        for y in range(h):
            grid[y * w + x] = res[y]
    out = [0.0] * (w * h)
    for y in range(h):
        row = grid[y * w : (y + 1) * w]
        res = _edt_1d(row)
        base = y * w
        for x in range(w):
            out[base + x] = math.sqrt(res[x]) if res[x] > 0.0 else 0.0
    return out


def _lerp_rgb(c0: tuple[float, float, float], c1: tuple[float, float, float], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


VALID_MATCAP_PRESETS = ("chrome", "gold", "silver", "copper")


def sample_procedural_matcap(nx: float, ny: float, nz: float, y_norm: float, preset: str) -> tuple[int, int, int]:
    """Sloan (2001) Lit Sphere procedural metallic horizon lookup from reflection vector R_y = 2*nz*ny."""
    ry = 2.0 * nz * ny
    t = max(-1.0, min(1.0, ry * 0.85 + (y_norm - 0.5) * 0.45))

    # Tint tables: (sky_lo, sky_hi, horizon_dark, ground_lo, ground_hi, spec_tint)
    presets = {
        "chrome": ((175, 205, 235), (255, 255, 255), (22, 34, 58), (52, 68, 96), (202, 210, 226), (170, 175, 185)),
        "gold":   ((228, 192, 102), (255, 250, 215), (48, 28, 10), (118, 76, 22), (242, 198, 96), (175, 160, 110)),
        "silver": ((188, 192, 200), (254, 254, 255), (30, 32, 38), (74, 78, 86), (212, 215, 222), (175, 175, 180)),
        "copper": ((214, 138, 98),  (255, 232, 212), (44, 18, 12), (104, 48, 28), (224, 140, 96), (175, 140, 120)),
    }
    if preset not in presets:
        raise ValueError(f"Unknown matcap preset {preset!r}; expected one of {', '.join(VALID_MATCAP_PRESETS)} or 'file:<path>'")
    sky_lo, sky_hi, hor_dark, gnd_lo, gnd_hi, spec_tint = presets[preset]

    if t < -0.18:
        u = min(1.0, (-t - 0.18) / 0.82)
        rgb = _lerp_rgb(sky_lo, sky_hi, u)
    elif t < 0.06:
        u = (t + 0.18) / 0.24
        dip = math.sin(u * math.pi)
        rgb = _lerp_rgb(sky_lo, hor_dark, dip)
    else:
        u = min(1.0, (t - 0.06) / 0.94) ** 0.75
        rgb = _lerp_rgb(gnd_lo, gnd_hi, u)

    # Top-left directional specular glint
    spec = max(0.0, (-0.45 * nx - 0.75 * ny + 0.48 * nz)) ** 10
    if spec > 1e-4:
        rgb = (
            min(255, int(rgb[0] + spec_tint[0] * spec)),
            min(255, int(rgb[1] + spec_tint[1] * spec)),
            min(255, int(rgb[2] + spec_tint[2] * spec)),
        )
    return rgb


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
    s = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return abs(s) * 0.5


def trace_binary_mask_to_ass(
    mask: list[int],
    w: int,
    h: int,
    ox: float,
    oy: float,
    inv_scale: float = 1.0,
    eps: float = 1.4,
    min_pts: int = 6,
    min_area: float = 12.0,
) -> str:
    """Directed boundary tracing + speckle area filter + collinear compression + RDP -> ASS \\p1 drawing."""
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for y in range(h):
        row = y * w
        for x in range(w):
            if not mask[row + x]:
                continue
            if y == 0 or not mask[(y - 1) * w + x]:
                edges.setdefault((x, y), []).append((x + 1, y))
            if x == w - 1 or not mask[row + x + 1]:
                edges.setdefault((x + 1, y), []).append((x + 1, y + 1))
            if y == h - 1 or not mask[(y + 1) * w + x]:
                edges.setdefault((x + 1, y + 1), []).append((x, y + 1))
            if x == 0 or not mask[row + x - 1]:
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
        if len(pts) >= min_pts:
            comp = [pts[0]]
            for i in range(1, len(pts)):
                prev = comp[-1]
                curr = pts[i]
                after = pts[(i + 1) % len(pts)]
                if (curr[0] - prev[0]) * (after[1] - curr[1]) != (curr[1] - prev[1]) * (after[0] - curr[0]):
                    comp.append(curr)
            if len(comp) >= 3 and _poly_area_abs(comp) >= min_area:
                simp = _rdp_simplify(comp + [comp[0]], eps)[:-1]
                if len(simp) >= 3:
                    loops.append(simp)

    def _fmt(val: float) -> str:
        s = f"{val:.1f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-", "-0") else s

    parts = []
    for lp in loops:
        coords = " ".join(f"{_fmt(x * inv_scale + ox)} {_fmt(y * inv_scale + oy)}" for x, y in lp[1:])
        parts.append(f"m {_fmt(lp[0][0] * inv_scale + ox)} {_fmt(lp[0][1] * inv_scale + oy)} l {coords} c")
    return " ".join(parts)


def render_sdf_matcap_ass(
    text: str,
    font_path: str,
    font_size: int = 180,
    pos: tuple[float, float] = (960.0, 540.0),
    play_res: tuple[int, int] = (1920, 1080),
    bevel_width: float = 22.0,
    matcap: str = "chrome",
    layers: int = 12,
    blur: float = 1.2,
    grid_scale: float = 0.5,
    simplify_eps: float = 1.4,
    min_loop_area: float = 12.0,
    black_floor: tuple[int, int, int] | None = None,
    white_floor: tuple[int, int, int] | None = None,
    emit_silhouette: bool = True,
    style: str = "Sign_Chrome",
    start: str = "0:00:00.00",
    end: str = "0:00:05.00",
    out_path: str | Path | None = None,
    force: bool = False,
) -> dict:
    if out_path is not None:
        out_p_chk = Path(out_path)
        if out_p_chk.exists() and not force:
            raise FileExistsError(f"Output file already exists (pass --force to overwrite): {out_p_chk}")
    if not matcap.startswith("file:") and matcap not in VALID_MATCAP_PRESETS:
        raise ValueError(f"Unknown matcap preset {matcap!r}; expected one of {', '.join(VALID_MATCAP_PRESETS)} or 'file:<path>'")

    gs = max(0.25, min(1.0, float(grid_scale)))
    inv_scale = 1.0 / gs
    scaled_fs = max(12, int(round(font_size * gs)))
    font = ImageFont.truetype(font_path, scaled_fs)
    lines = text.replace("\\N", "\n").split("\n")
    dummy = Image.new("L", (16, 16), 0)
    dd = ImageDraw.Draw(dummy)
    bbox = dd.multiline_textbbox((0, 0), "\n".join(lines), font=font, align="center", spacing=int(scaled_fs * 0.15))
    pad = max(8, int(round(24 * gs)))
    tw = max(16, int(math.ceil(bbox[2] - bbox[0])) + pad * 2)
    th = max(16, int(math.ceil(bbox[3] - bbox[1])) + pad * 2)

    mask_img = Image.new("L", (tw, th), 0)
    md = ImageDraw.Draw(mask_img)
    md.multiline_text((pad - bbox[0], pad - bbox[1]), "\n".join(lines), fill=255, font=font, align="center", spacing=int(scaled_fs * 0.15))
    bin_mask = [1 if b >= 128 else 0 for b in mask_img.tobytes()]

    edt = compute_interior_edt(bytes(bin_mask), tw, th)

    # Raw bevel height gradient (gx, gy) + 3x3 interior smoothing to remove curved-stroke banding
    bw = max(2.0, float(bevel_width) * gs)
    raw_gx = [0.0] * (tw * th)
    raw_gy = [0.0] * (tw * th)
    for y in range(1, th - 1):
        row = y * tw
        for x in range(1, tw - 1):
            idx = row + x
            if not bin_mask[idx]:
                continue
            raw_gx[idx] = (min(edt[idx + 1], bw) - min(edt[idx - 1], bw)) * 0.5
            raw_gy[idx] = (min(edt[idx + tw], bw) - min(edt[idx - tw], bw)) * 0.5

    matcap_img = None
    mw = mh = 0
    if matcap.startswith("file:"):
        matcap_img = Image.open(Path(matcap[5:])).convert("RGB")
        mw, mh = matcap_img.size
        mc_px = matcap_img.load()

    pix_rgb: list[tuple[int, int, int] | None] = [None] * (tw * th)
    pix_luma: list[float] = [-1.0] * (tw * th)
    for y in range(1, th - 1):
        row = y * tw
        y_norm = y / max(1, th - 1)
        for x in range(1, tw - 1):
            idx = row + x
            if not bin_mask[idx]:
                continue
            # 3x3 weighted smooth of gradient over interior neighbors
            sgx = sgy = sw = 0.0
            for dy in (-1, 0, 1):
                nrow = (y + dy) * tw
                for dx in (-1, 0, 1):
                    nidx = nrow + (x + dx)
                    if bin_mask[nidx]:
                        wt = 2.0 if (dx == 0 and dy == 0) else 1.0
                        sgx += raw_gx[nidx] * wt
                        sgy += raw_gy[nidx] * wt
                        sw += wt
            gx = sgx / sw
            gy = sgy / sw
            gz = 0.72
            inv = 1.0 / math.sqrt(gx * gx + gy * gy + gz * gz)
            nx, ny, nz = -gx * inv, -gy * inv, gz * inv
            if matcap_img is not None:
                u = max(0, min(mw - 1, int(round((nx * 0.5 + 0.5) * (mw - 1)))))
                v = max(0, min(mh - 1, int(round((ny * 0.5 + 0.5) * (mh - 1)))))
                rgb = mc_px[u, v]
            else:
                rgb = sample_procedural_matcap(nx, ny, nz, y_norm, matcap)
            rgb = clamp_rgb_floor(rgb, black_floor, white_floor)
            pix_rgb[idx] = rgb
            pix_luma[idx] = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]

    interior_lumas = sorted(v for v in pix_luma if v >= 0.0)
    if not interior_lumas:
        raise ValueError("Rendered text produced empty mask.")

    num_layers = max(2, min(32, int(layers)))
    thresholds = [
        interior_lumas[min(len(interior_lumas) - 1, int(round(i * (len(interior_lumas) - 1) / num_layers)))]
        for i in range(num_layers)
    ]

    ox = pos[0] - (tw * inv_scale) * 0.5
    oy = pos[1] - (th * inv_scale) * 0.5
    scaled_min_area = max(3.0, min_loop_area * gs * gs)

    dialogue_lines = []
    for lv in range(num_layers):
        lo = thresholds[lv]
        hi = thresholds[lv + 1] if lv + 1 < num_layers else 256.0
        layer_mask = bin_mask if lv == 0 else [1 if (pix_luma[i] >= lo) else 0 for i in range(tw * th)]
        sr = sg = sb = cnt = 0
        for i, lu in enumerate(pix_luma):
            if lo <= lu < hi or (lv == num_layers - 1 and lu >= lo):
                rgb = pix_rgb[i]
                if rgb is not None:
                    sr += rgb[0]
                    sg += rgb[1]
                    sb += rgb[2]
                    cnt += 1
        if cnt == 0:
            continue
        mean_rgb = (int(round(sr / cnt)), int(round(sg / cnt)), int(round(sb / cnt)))
        drawing = trace_binary_mask_to_ass(
            layer_mask, tw, th, ox, oy,
            inv_scale=inv_scale,
            eps=simplify_eps * gs,
            min_pts=6,
            min_area=0.0 if lv == 0 else scaled_min_area,
        )
        if not drawing:
            continue
        bgr = rgb_to_ass_bgr(mean_rgb)
        if lv == 0:
            tags = f"{{\\an7\\pos(0,0)\\1c{bgr}\\3c{bgr}\\bord0.6\\shad0\\blur0.6\\p1}}"
        else:
            b_tag = f"\\blur{blur:.2f}" if blur > 0 else ""
            tags = f"{{\\an7\\pos(0,0)\\1c{bgr}\\bord0\\shad0{b_tag}\\p1}}"
        dialogue_lines.append(
            f"Dialogue: {lv},{start},{end},{style},band_{lv:02d},0,0,0,,{tags}{drawing}"
        )

    silhouette = (
        trace_binary_mask_to_ass(bin_mask, tw, th, ox, oy, inv_scale=inv_scale, eps=simplify_eps * gs, min_pts=6, min_area=0.0)
        if emit_silhouette
        else ""
    )

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res[0]}",
        f"PlayResY: {play_res[1]}",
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
    doc_text = "\n".join(header + dialogue_lines) + "\n"
    if out_path is not None:
        out_p = Path(out_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(doc_text, encoding="utf-8")

    return {
        "status": "OK",
        "output": str(out_path) if out_path else None,
        "event_count": len(dialogue_lines),
        "bytes": len(doc_text.encode("utf-8")),
        "matcap": matcap,
        "grid_scale": gs,
        "mask_size": [tw, th],
        "has_silhouette": bool(silhouette),
    }


def sample_plate_floors(image_path: str | Path, roi: tuple[int, int, int, int] | None = None) -> dict:
    """Measure P2 black floor and P98 white floor RGB from a video frame PNG."""
    im = Image.open(image_path).convert("RGB")
    if roi is not None:
        x, y, w, h = roi
        im = im.crop((x, y, x + w, y + h))
    if im.width * im.height > 200_000:
        im.thumbnail((480, 270))
    pixels = list(im.getdata())
    if not pixels:
        raise ValueError("Empty image/ROI.")
    pixels.sort(key=lambda rgb: 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2])
    n = len(pixels)
    p2 = pixels[max(0, int(round(0.02 * (n - 1))))]
    p50 = pixels[n // 2]
    p98 = pixels[min(n - 1, int(round(0.98 * (n - 1))))]
    return {
        "status": "OK",
        "image": str(image_path),
        "black_floor_rgb": list(p2),
        "black_floor_hex": f"#{p2[0]:02X}{p2[1]:02X}{p2[2]:02X}",
        "midtone_rgb": list(p50),
        "white_floor_rgb": list(p98),
        "white_floor_hex": f"#{p98[0]:02X}{p98[1]:02X}{p98[2]:02X}",
        "cli_flags": f"--black-floor {p2[0]},{p2[1]},{p2[2]} --white-floor {p98[0]},{p98[1]},{p98[2]}",
    }


def clamp_ass_file_floors(
    ass_in: str | Path,
    ass_out: str | Path,
    black_floor: tuple[int, int, int] | None,
    white_floor: tuple[int, int, int] | None,
    style_filter: str | None = None,
    force: bool = False,
) -> dict:
    """Remap \\1c / \\c / \\3c hex colors in Dialogue lines into [black_floor .. white_floor]."""
    in_p = Path(ass_in)
    out_p = Path(ass_out)
    if out_p.exists() and not force:
        raise FileExistsError(f"Output file already exists (pass --force to overwrite): {out_p}")
    lines = in_p.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    block_re = re.compile(r"\{[^}]*\}")
    color_re = re.compile(r"(\\(?:[1-4]c|c)&H)([0-9A-Fa-f]{6})(&?)")
    changed_lines = 0
    changed_tags = 0

    def _repl_color(m):
        nonlocal changed_tags
        hx = m.group(2)
        b, g, r = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        nr, ng, nb = clamp_rgb_floor((r, g, b), black_floor, white_floor)
        changed_tags += 1
        return f"{m.group(1)}{nb:02X}{ng:02X}{nr:02X}{m.group(3)}"

    def _repl_block(bm):
        return color_re.sub(_repl_color, bm.group(0))

    out_lines = []
    for ln in lines:
        if ln.startswith("Dialogue:"):
            parts = ln.split(",", 9)
            if len(parts) == 10 and (not style_filter or parts[3].strip() == style_filter):
                new_text = block_re.sub(_repl_block, parts[9])
                if new_text != parts[9]:
                    changed_lines += 1
                    parts[9] = new_text
                    ln = ",".join(parts)
        out_lines.append(ln)

    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("".join(out_lines), encoding="utf-8")
    return {
        "status": "OK",
        "input": str(in_p),
        "output": str(out_p),
        "changed_lines": changed_lines,
        "changed_tags": changed_tags,
    }


def main(argv=None):
    aio = _load_agent_io()
    parser = argparse.ArgumentParser(description="Chiseled SDF + MatCap ASS Generator & Scene Floor Matcher")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_r = sub.add_parser("render", help="Generate layered metallic/beveled ASS via 2D EDT SDF + MatCap")
    p_r.add_argument("--text", required=True, help="Text to render (supports \\n or \\N line breaks)")
    p_r.add_argument("--font", required=True, help="Path to .ttf/.otf font file")
    p_r.add_argument("--font-size", type=int, default=180)
    p_r.add_argument("--pos", default="960,540", help="Center x,y in PlayRes coordinates")
    p_r.add_argument("--play-res", default="1920x1080")
    p_r.add_argument("--bevel-width", type=float, default=22.0)
    p_r.add_argument("--matcap", default="chrome", help="Preset (chrome|gold|silver|copper) or file:/path/to/sphere.png")
    p_r.add_argument("--layers", type=int, default=12)
    p_r.add_argument("--blur", type=float, default=1.2)
    p_r.add_argument("--grid-scale", type=float, default=0.5, help="Internal SDF raster scale (default: 0.5 for compact ~35 KB ASS)")
    p_r.add_argument("--simplify-eps", type=float, default=1.4)
    p_r.add_argument("--min-loop-area", type=float, default=12.0, help="Drop micro-speckle loops smaller than N px^2 (default: 12)")
    p_r.add_argument("--black-floor", help="Plate black floor R,G,B or #RRGGBB")
    p_r.add_argument("--white-floor", help="Plate white floor R,G,B or #RRGGBB")
    p_r.add_argument("--no-silhouette", action="store_true")
    p_r.add_argument("--style", default="Sign_Chrome")
    p_r.add_argument("--start", default="0:00:00.00")
    p_r.add_argument("--end", default="0:00:05.00")
    p_r.add_argument("--out", required=True, help="Output .ass file path")
    p_r.add_argument("--force", action="store_true", help="Overwrite existing output file")

    p_sf = sub.add_parser("sample-floor", help="Measure P2 black floor and P98 white floor from a frame PNG")
    p_sf.add_argument("image", help="Path to reference frame PNG")
    p_sf.add_argument("--roi", help="Optional x,y,w,h crop region")
    p_sf.add_argument("--force", action="store_true", help="No-op compatibility flag")

    p_fc = sub.add_parser("floor-clamp", help="Remap \\1c/\\3c colors in an ASS file into [black_floor..white_floor]")
    p_fc.add_argument("ass_in", help="Input .ass file")
    p_fc.add_argument("--out", required=True, help="Output .ass file")
    p_fc.add_argument("--black-floor", help="Plate black floor R,G,B or #RRGGBB")
    p_fc.add_argument("--white-floor", help="Plate white floor R,G,B or #RRGGBB")
    p_fc.add_argument("--style", help="Optional Style name filter")
    p_fc.add_argument("--force", action="store_true", help="Overwrite existing output file")

    aio.add_agent_flags(parser)
    schema_rc = aio.maybe_emit_schema(
        argv,
        "sdf_matcap.py",
        parser,
        examples={
            None: "python3 scripts/sdf_matcap.py render --text '2026\\nSÁNG' --font DejaVuSans-Bold.ttf --matcap chrome --out chrome.ass --compact",
            "render": "python3 scripts/sdf_matcap.py render --text '2026' --font DejaVuSans-Bold.ttf --matcap chrome --out chrome.ass --compact",
            "sample-floor": "python3 scripts/sdf_matcap.py sample-floor frame.png --roi 400,200,1100,600 --compact",
            "floor-clamp": "python3 scripts/sdf_matcap.py floor-clamp sign.ass --black-floor 24,28,44 --white-floor 242,224,198 --out sign_graded.ass --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(argv)
    compact = bool(getattr(args, "compact", False))
    try:
        if args.subcommand == "render":
            px, py = [float(v.strip()) for v in args.pos.split(",")]
            rx, ry = [int(v.strip()) for v in args.play_res.lower().split("x")]
            res = render_sdf_matcap_ass(
                text=args.text,
                font_path=args.font,
                font_size=args.font_size,
                pos=(px, py),
                play_res=(rx, ry),
                bevel_width=args.bevel_width,
                matcap=args.matcap,
                layers=args.layers,
                blur=args.blur,
                grid_scale=args.grid_scale,
                simplify_eps=args.simplify_eps,
                min_loop_area=args.min_loop_area,
                black_floor=parse_rgb(args.black_floor),
                white_floor=parse_rgb(args.white_floor),
                emit_silhouette=not args.no_silhouette,
                style=args.style,
                start=args.start,
                end=args.end,
                out_path=args.out,
                force=bool(getattr(args, "force", False)),
            )
            aio.emit_json(res, compact=compact)
            return 0
        if args.subcommand == "sample-floor":
            roi = tuple(int(v.strip()) for v in args.roi.split(",")) if args.roi else None
            aio.emit_json(sample_plate_floors(args.image, roi=roi), compact=compact)
            return 0
        if args.subcommand == "floor-clamp":
            res = clamp_ass_file_floors(
                args.ass_in,
                args.out,
                black_floor=parse_rgb(args.black_floor),
                white_floor=parse_rgb(args.white_floor),
                style_filter=args.style,
                force=bool(getattr(args, "force", False)),
            )
            aio.emit_json(res, compact=compact)
            return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
