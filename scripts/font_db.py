#!/usr/bin/env python3
"""Font Intelligence Database for ASS Studio.

Indexes TTF/OTF/TTC font collections with ground-truth Vietnamese technical audits
(precomposed coverage, fake-cmap checks, NFD/GPOS mark support, case behavior,
winAscent clipping risk, family-name collisions) and scale-invariant visual
morphology + glyph silhouettes for style-matched Vietnamese font replacement.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import ctypes as C
import ctypes.util
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

import cv2
from fontTools.ttLib import TTCollection, TTFont
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SCHEMA_VERSION = "1.0"
DEFAULT_DB_CANDIDATES = [
    os.environ.get("ASS_STUDIO_FONT_DB", ""),
    str(Path(__file__).resolve().parent.parent / "data" / "font_intel.sqlite"),
    str(Path.home() / ".local/share/ass-studio/font_intel.sqlite"),
    str(Path.cwd() / "font_intel.sqlite"),
]

# Full 134 Vietnamese precomposed Latin characters with diacritics
VI_PRECOMPOSED = (
    "ÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚÝàáâãèéêìíòóôõùúý"
    "ĂăĐđĨĩŨũƠơƯư"
    "ẠạẢảẤấẦầẨẩẪẫẬậẮắẰằẲẳẴẵẶặ"
    "ẸẹẺẻẼẽẾếỀềỂểỄễỆệ"
    "ỈỉỊị"
    "ỌọỎỏỐốỒồỔổỖỗỘộỚớỜờỞởỠỡỢợ"
    "ỤụỦủỨứỪừỬửỮữỰự"
    "ỲỳỴỵỶỷỸỹ"
)
VI_CPS = {ord(c) for c in VI_PRECOMPOSED}
VI_COMBINING = {0x0300, 0x0301, 0x0303, 0x0309, 0x0323, 0x0302, 0x0306, 0x031B}

PROBE_EM = 128
SIL_CHARS = "AEGHORSaeg"
SIL_SIZE = 12
SIL_DIM = len(SIL_CHARS) * SIL_SIZE * SIL_SIZE  # 1440

FEATURE_NAMES = [
    "x_height_ratio",
    "width_ratio",
    "stroke_ratio",
    "stroke_cv",
    "slant_deg",
    "baseline_jitter",
    "edge_roughness",
    "speckle_holes",
    "ink_components",
    "serif_flare",
    "tip_roundness",
    "o_hv_contrast",
    "o_circularity",
    "pixel_o_score",
    "mono_cv",
    "ink_density",
]

# Feature weights for font-to-font matching (emphasize texture, weight, serif, slant, pixel)
FEATURE_WEIGHTS = np.array([
    1.1,  # x_height_ratio
    1.2,  # width_ratio
    1.6,  # stroke_ratio
    1.2,  # stroke_cv
    1.4,  # slant_deg
    0.9,  # baseline_jitter
    1.8,  # edge_roughness
    1.6,  # speckle_holes
    1.3,  # ink_components
    1.7,  # serif_flare
    1.5,  # tip_roundness
    1.3,  # o_hv_contrast
    1.0,  # o_circularity
    1.8,  # pixel_o_score
    1.2,  # mono_cv
    0.8,  # ink_density
], dtype=np.float32)

DEFAULT_VI_PANGRAM = "Đêm Hè rực rỡ — Quán cà phê Ắt hẳn 123!"

STYLE_VOCAB = [
    "brush_dry",
    "crayon_chalk",
    "marker_rounded",
    "handwritten_comic",
    "rounded_display",
    "sans_geometric",
    "sans_humanist",
    "sans_condensed",
    "serif",
    "slab_serif",
    "script_calligraphy",
    "pixel_bitmap",
    "monospace",
    "display_decorative",
    "cjk_display",
    "symbol_dingbat",
]


def resolve_db_path(db_arg: str | None) -> Path:
    """Resolve database path from CLI arg, env var, or known defaults."""
    if db_arg:
        return Path(db_arg).expanduser().resolve()
    for cand in DEFAULT_VI_CANDIDATE_LIST():
        if cand and Path(cand).expanduser().exists():
            return Path(cand).expanduser().resolve()
    return Path.home() / ".local/share/ass-studio/font_intel.sqlite"


def DEFAULT_VI_CANDIDATE_LIST() -> list[str]:
    return [c for c in DEFAULT_DB_CANDIDATES if c]


def detect_container(data: bytes) -> str:
    """Detect SFNT container type from magic bytes rather than filename extension."""
    if len(data) < 12:
        return "corrupt"
    magic = data[:4]
    if magic == b"ttcf":
        return "ttc"
    if magic in (b"\x00\x01\x00\x00", b"true", b"typ1"):
        return "ttf"
    if magic == b"OTTO":
        return "otf"
    return "corrupt"


def _extract_names(tt: TTFont) -> tuple[dict[int, list[str]], dict[int, str]]:
    """Extract all name records and preferred Windows/English primary names."""
    all_by_id: dict[int, list[str]] = defaultdict(list)
    best_by_id: dict[int, tuple[int, str]] = {}
    if "name" not in tt:
        return {}, {}
    for rec in tt["name"].names:
        if rec.nameID not in (1, 2, 4, 6, 16, 17):
            continue
        try:
            val = rec.toUnicode().strip()
        except Exception:
            continue
        if not val:
            continue
        if val not in all_by_id[rec.nameID]:
            all_by_id[rec.nameID].append(val)
        # Priority: Windows EN-US (3, 1, 1033) > Windows any (3) > Unicode (0) > Mac (1)
        prio = 0
        if rec.platformID == 3 and rec.langID == 0x0409:
            prio = 4
        elif rec.platformID == 3:
            prio = 3
        elif rec.platformID == 0:
            prio = 2
        elif rec.platformID == 1:
            prio = 1
        prev = best_by_id.get(rec.nameID)
        if prev is None or prio > prev[0]:
            best_by_id[rec.nameID] = (prio, val)
    return dict(all_by_id), {k: v[1] for k, v in best_by_id.items()}


def _safe_cmap(tt: TTFont) -> dict[int, str]:
    """Read Unicode cmap resiliently even if one subtable is malformed."""
    if "cmap" not in tt:
        return {}
    try:
        best = tt.getBestCmap()
        if best:
            return best
    except Exception:
        pass
    merged: dict[int, str] = {}
    try:
        tables = tt["cmap"].tables
    except Exception:
        return merged
    for tbl in tables:
        try:
            if tbl.isUnicode() and tbl.cmap:
                for cp, gn in tbl.cmap.items():
                    merged.setdefault(cp, gn)
        except Exception:
            continue
    return merged


def _panose_is_valid(pan: tuple[int, ...] | None) -> int:
    """Return 0 if PANOSE is missing, all-zeros, skeleton (<=2 nonzero), or TNR default."""
    if pan is None:
        return 0
    if pan == (0,) * 10:
        return 0
    if pan == (2, 4, 6, 3, 5, 5, 6, 2, 2, 4):
        return 0
    if sum(1 for x in pan if x != 0) <= 2:
        return 0
    return 1


def _render_char(font: ImageFont.FreeTypeFont, ch: str, canvas_w=240, canvas_h=240, baseline_y=160):
    """Render single character on fixed baseline and return tight bbox + grayscale crop."""
    img = Image.new("L", (canvas_w, canvas_h), 0)
    draw = ImageDraw.Draw(img)
    try:
        draw.text((48, baseline_y), ch, fill=255, font=font, anchor="ls")
    except Exception:
        return None
    arr = np.array(img, dtype=np.uint8)
    ys, xs = np.where(arr > 20)
    if len(ys) == 0:
        return None
    return (
        int(xs.min()),
        int(ys.min()),
        int(xs.max()),
        int(ys.max()),
        arr[ys.min():ys.max() + 1, xs.min():xs.max() + 1],
    )


def _measure_slant(arr: np.ndarray) -> float:
    """Estimate vertical stem slant angle (degrees) via shear-projection sharpness."""
    bin_img = (arr > 80).astype(np.float32)
    h, w = bin_img.shape
    if h < 10 or w < 4:
        return 0.0
    best_ang = 0.0
    best_score = -1.0
    ys = np.arange(h, dtype=np.float32) - h / 2.0
    for ang in range(-20, 33, 2):
        t = math.tan(math.radians(ang))
        shifts = np.round(ys * t).astype(np.int32)
        pad = int(abs(shifts).max()) + 2
        cols = np.zeros(w + 2 * pad, dtype=np.float32)
        for r in range(h):
            s = shifts[r] + pad
            cols[s:s + w] += bin_img[r]
        score = float(np.sum(cols * cols))
        if score > best_score:
            best_score = score
            best_ang = float(ang)
    return best_ang


def _patch_iou(a_arr: np.ndarray, b_arr: np.ndarray, size: int = 16) -> float:
    pa = cv2.resize(a_arr, (size, size), interpolation=cv2.INTER_AREA) > 90
    pb = cv2.resize(b_arr, (size, size), interpolation=cv2.INTER_AREA) > 90
    inter = int(np.logical_and(pa, pb).sum())
    union = int(np.logical_or(pa, pb).sum())
    return float(inter / max(1, union))


def _check_vi_fake_cmap(ft_font: ImageFont.FreeTypeFont, cp_set: set[int]) -> int:
    """Verify Á != A, Đ != D, Ơ != O, and none equal .notdef at native probe resolution."""
    def render_canvas(ch: str) -> np.ndarray | None:
        im = Image.new("L", (240, 240), 0)
        try:
            ImageDraw.Draw(im).text((48, 160), ch, fill=255, font=ft_font, anchor="ls")
        except Exception:
            return None
        return np.array(im, dtype=np.int16)

    nd = render_canvas("\uffff")
    pairs = [("A", "Á", 0x00C1), ("D", "Đ", 0x0110), ("O", "Ơ", 0x01A0)]
    for base_ch, acc_ch, acc_cp in pairs:
        if acc_cp not in cp_set or ord(base_ch) not in cp_set:
            continue
        b_arr = render_canvas(base_ch)
        a_arr = render_canvas(acc_ch)
        if a_arr is None or a_arr.max() <= 20:
            return 1
        if b_arr is not None and float(np.abs(b_arr - a_arr).mean()) < 0.05:
            return 1
        if nd is not None and float(np.abs(a_arr - nd).mean()) < 0.05:
            if b_arr is None or float(np.abs(b_arr - nd).mean()) > 0.50:
                return 1
    return 0


def _extract_anatomy_and_quality(
    ft_font: ImageFont.FreeTypeFont,
    boxes: dict[str, tuple[int, int, int, int, np.ndarray] | None],
    feats: dict[str, float] | None,
    cp_set: set[int],
    case_behavior: str,
    style_primary: str,
    vi_count: int,
    vi_fake_cmap: int,
    cap_h_px: float,
) -> tuple[dict[str, Any], str, list[str], float, float, dict[str, bool], str]:
    """Extract deterministic letterform anatomy, libass scale/advance, punctuation, diacritic quality, and summary."""
    punct_flags = {
        "em_dash": 0x2014 in cp_set,
        "en_dash": 0x2013 in cp_set,
        "ellipsis": 0x2026 in cp_set,
        "curly_quotes": (0x201C in cp_set) and (0x201D in cp_set),
        "percent": 0x0025 in cp_set,
    }
    sample_str = "Đêm Hè rực rỡ" if vi_count >= 125 else "AaBbCcDdEeFfGg"
    try:
        avg_adv_em = round(float(ft_font.getlength(sample_str)) / (len(sample_str) * PROBE_EM), 3)
    except Exception:
        avg_adv_em = 0.50
    cap_scale = round(cap_h_px / PROBE_EM, 3) if cap_h_px > 0 else 0.70

    if feats is None or case_behavior == "symbol_or_nonlatin":
        anat = {"a_story": "unknown", "g_story": "unknown", "I_barred": False, "O_shape": "unknown", "terminal_shape": "unknown", "stroke_modulation": "unknown"}
        return anat, "not_applicable", ["symbol_or_cjk"], cap_scale, avg_adv_em, punct_flags, f"{style_primary} | non-Latin/symbol"

    # a_story
    if case_behavior in ("all_caps", "upper_only"):
        a_story = "caps_only"
    elif boxes.get("a") is not None:
        a_arr = boxes["a"][4]
        mid = (a_arr[:, int(a_arr.shape[1] * 0.44):max(1, int(a_arr.shape[1] * 0.60))].mean(axis=1) > 127).astype(int)
        runs = int(np.sum((mid[1:] == 1) & (mid[:-1] == 0)) + (1 if mid[0] == 1 else 0))
        a_story = "double" if runs >= 3 else "single"
    else:
        a_story = "unknown"

    # g_story
    if case_behavior in ("all_caps", "upper_only"):
        g_story = "caps_only"
    elif boxes.get("g") is not None:
        g_arr = boxes["g"][4]
        pad_g = np.pad((g_arr > 127).astype(np.uint8), 2, mode="constant")
        nh, _, stats, _ = cv2.connectedComponentsWithStats((1 - pad_g).astype(np.uint8), connectivity=4)
        holes = sum(1 for l in range(2, nh) if stats[l, cv2.CC_STAT_AREA] > max(6, 0.015 * g_arr.size))
        g_story = "double_loop" if holes >= 2 else ("single_descender" if holes == 1 else "open_hook")
    else:
        g_story = "unknown"

    # I_barred
    i_barred = False
    i_box = _render_char(ft_font, "I")
    if i_box is not None and i_box[4].shape[0] >= 18:
        i_arr = (i_box[4] > 127).astype(np.uint8)
        ri = i_arr.sum(axis=1)
        nz_i = np.where(ri > 0)[0]
        if len(nz_i) >= 16:
            ri = ri[nz_i[0]:nz_i[-1] + 1]
            ih = len(ri)
            mid_w = max(1.0, float(np.median(ri[int(ih * 0.30):int(ih * 0.70)])))
            top_w = float(ri[:max(2, int(ih * 0.12))].max())
            i_barred = (top_w / mid_w) >= 1.55

    # O_shape
    o_shape = "circular"
    if boxes.get("O") is not None:
        o_arr = (boxes["O"][4] > 127).astype(np.uint8)
        oh, ow = o_arr.shape
        aspect = ow / max(1.0, float(oh))
        pad_o = np.pad(o_arr * 255, 2, mode="constant")
        cnts, _ = cv2.findContours(pad_o, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        o_fill = 0.785
        if cnts:
            c = max(cnts, key=cv2.contourArea)
            _, _, bw, bh = cv2.boundingRect(c)
            o_fill = cv2.contourArea(c) / max(1, bw * bh)
        if feats["slant_deg"] >= 8.0 and o_fill < 0.72:
            o_shape = "slanted_script"
        elif o_fill >= 0.90:
            o_shape = "rectangular"
        elif o_fill >= 0.83:
            o_shape = "squircle_tech"
        elif o_fill < 0.72:
            o_shape = "organic_irregular"
        elif aspect < 0.84:
            o_shape = "oval_narrow"
        elif aspect > 1.16:
            o_shape = "oval_wide"
        else:
            o_shape = "circular"

    # terminal & stroke modulation
    if feats["serif_flare"] >= 1.32:
        terminal_shape = "serif_flared"
    elif feats["tip_roundness"] < 0.58:
        terminal_shape = "rounded_pill"
    elif feats["edge_roughness"] >= 1.15 or feats["tip_roundness"] < 0.85:
        terminal_shape = "tapered_organic"
    else:
        terminal_shape = "flat_square"

    if feats["edge_roughness"] >= 1.15 or feats["speckle_holes"] >= 3.0:
        stroke_mod = "organic_textured"
    elif feats["o_hv_contrast"] >= 2.2 or feats["stroke_cv"] >= 1.1:
        stroke_mod = "high_contrast"
    elif feats["o_hv_contrast"] >= 1.35 or feats["stroke_cv"] >= 0.65:
        stroke_mod = "medium_contrast"
    else:
        stroke_mod = "monoline"

    # Diacritic separation quality on stacked Vietnamese glyphs
    merged_chars: list[str] = []
    if vi_count < 125 or vi_fake_cmap == 1:
        diacritic_quality = "missing_or_fake"
    elif feats["edge_roughness"] >= 1.25:
        diacritic_quality = "textured_rough"
    else:
        expected_ccs = [("Ậ", 3), ("Ằ", 3), ("Ề", 3), ("Ỗ", 3), ("Ự", 2)]
        for ch, min_cc in expected_ccs:
            b = _render_char(ft_font, ch)
            if b is None:
                merged_chars.append(ch)
                continue
            ncc, _ = cv2.connectedComponents((b[4] > 127).astype(np.uint8), connectivity=8)
            if (ncc - 1) < min_cc:
                merged_chars.append(ch)
        diacritic_quality = "crisp_separated" if not merged_chars else f"merged_marks:{''.join(merged_chars)}"

    # Use-case roles
    roles: list[str] = []
    if style_primary in ("sans_humanist", "sans_geometric") and case_behavior == "mixed":
        if feats["stroke_ratio"] < 0.15:
            roles.extend(["dialogue_body", "ui_clean"])
        else:
            roles.extend(["ui_heading", "clean_sign_bold"])
    elif style_primary == "sans_condensed":
        roles.extend(["condensed_banner", "tight_sign_title"])
    elif style_primary in ("marker_rounded", "rounded_display"):
        roles.extend(["cute_rounded_title", "casual_sign", "comic_sfx"])
    elif style_primary == "handwritten_comic":
        roles.extend(["comic_dialogue", "handwritten_note_sign"])
    elif style_primary == "crayon_chalk":
        roles.extend(["chalk_sketch_sign", "poster_textured_title"])
    elif style_primary == "brush_dry":
        roles.extend(["brush_action_title", "dramatic_sign"])
    elif style_primary in ("serif", "slab_serif"):
        roles.extend(["editorial_title", "formal_narration"])
    elif style_primary == "script_calligraphy":
        roles.extend(["cursive_romantic_title", "handwritten_elegance"])
    elif style_primary == "pixel_bitmap":
        roles.extend(["retro_pixel_ui", "game_hud"])
    elif style_primary == "monospace":
        roles.extend(["code_terminal_ui", "tabular_hud"])
    else:
        roles.append("decorative_display_sign")

    anat = {
        "a_story": a_story,
        "g_story": g_story,
        "I_barred": i_barred,
        "O_shape": o_shape,
        "terminal_shape": terminal_shape,
        "stroke_modulation": stroke_mod,
    }
    missing_p = [k for k, ok in punct_flags.items() if not ok]
    p_note = "đủ dấu câu" if not missing_p else f"thiếu {','.join(missing_p)}"
    slant_note = f"nghiêng {feats['slant_deg']:.0f}°" if abs(feats["slant_deg"]) >= 4 else "đứng"
    summary = (
        f"{style_primary} ({_weight_bucket(feats['stroke_ratio'])}, w={feats['width_ratio']:.2f}, {slant_note}) | "
        f"Đầu nét {terminal_shape}, thân {stroke_mod}, 'a'={a_story}, 'g'={g_story}, 'I'={'có gạch' if i_barred else 'thẳng'}, 'O'={o_shape} | "
        f"case={case_behavior}, cap_scale={cap_scale:.2f}x, adv={avg_adv_em:.2f}em | "
        f"VI {vi_count}/134 ({diacritic_quality}, {p_note}) | Vai trò: {', '.join(roles)}"
    )
    return anat, diacritic_quality, roles, cap_scale, avg_adv_em, punct_flags, summary


def extract_morphology_from_boxes(
    boxes: dict[str, tuple[int, int, int, int, np.ndarray] | None],
    advances: list[float] | None = None,
) -> tuple[dict[str, float] | None, np.ndarray | None, float]:
    """Extract 16 scale-invariant typography features and 1440-D silhouette from glyph boxes."""
    cap_hs = [boxes[c][3] - boxes[c][1] + 1 for c in "HOEAR" if boxes.get(c) is not None]
    if not cap_hs:
        return None, None, 0.0
    cap_h = float(np.median(cap_hs))
    if cap_h < 8.0:
        return None, None, cap_h

    x_hs = [boxes[c][3] - boxes[c][1] + 1 for c in "aenorx" if boxes.get(c) is not None]
    x_h_ratio = float(np.median(x_hs) / cap_h) if x_hs else 0.70

    ws = [boxes[c][2] - boxes[c][0] + 1 for c in "HOEA" if boxes.get(c) is not None]
    w_ratio = float(np.median(ws) / cap_h) if ws else 0.70

    # Measure baseline jitter on flat-bottom lowercase glyphs to ignore round optical overshoot
    flat_bots = [boxes[c][3] for c in "nrxz" if boxes.get(c) is not None]
    if len(flat_bots) < 2:
        flat_bots = [boxes[c][3] for c in "aenorx" if boxes.get(c) is not None]
    jitter = float(np.std(flat_bots) / cap_h) if len(flat_bots) >= 2 else 0.0

    mono_cv = 0.35
    if advances and len(advances) >= 4 and np.mean(advances) > 0:
        mono_cv = float(np.std(advances) / np.mean(advances))

    slants = [_measure_slant(boxes[c][4]) for c in "HET" if boxes.get(c) is not None]
    slant_deg = float(np.median(slants)) if slants else 0.0

    stroke_samples: list[float] = []
    glyph_pads: list[tuple[np.ndarray, list[np.ndarray]]] = []
    speckle_list: list[float] = []
    cc_list: list[float] = []
    pixel_o_list: list[float] = []
    density_list: list[float] = []
    elem = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))

    for ch in "HOEARaeg":
        b = boxes.get(ch)
        if b is None:
            continue
        arr = b[4]
        bh, bw = arr.shape
        if bh < 8 or bw < 4:
            continue
        mask = (arr > 127).astype(np.uint8)
        area = float(mask.sum())
        if area < 8.0:
            continue
        density_list.append(area / float(bh * bw))

        pad = np.pad(mask, 2, mode="constant")
        dt = cv2.distanceTransform(pad, cv2.DIST_L2, 5)
        skel = np.zeros_like(pad)
        temp = pad.copy()
        for _ in range(35):
            eroded = cv2.erode(temp, elem)
            opened = cv2.dilate(eroded, elem)
            skel = cv2.bitwise_or(skel, cv2.subtract(temp, opened))
            temp = eroded
            if cv2.countNonZero(temp) == 0:
                break
        sv = dt[skel > 0]
        if len(sv) >= 4:
            stroke_samples.extend((2.0 * sv).tolist())

        num_cc, _ = cv2.connectedComponents(pad, connectivity=8)
        cc_list.append(float(num_cc - 1))

        inv = (1 - pad).astype(np.uint8)
        nh, _, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
        max_speckle_area = max(4.0, 0.04 * bh * bw)
        speckles = sum(
            1 for lbl in range(2, nh) if stats[lbl, cv2.CC_STAT_AREA] <= max_speckle_area
        )
        speckle_list.append(float(speckles))

        cnts, _ = cv2.findContours(pad * 255, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        glyph_pads.append((pad, cnts))

        if ch in "OGe":
            axis_steps = 0
            tot_steps = 0
            for c in cnts:
                pts = c[:, 0, :]
                if len(pts) > 12:
                    diffs = pts[3:] - pts[:-3]
                    tot_steps += len(diffs)
                    axis_steps += int(np.sum((diffs[:, 0] == 0) | (diffs[:, 1] == 0)))
            if tot_steps > 15:
                pixel_o_list.append(axis_steps / tot_steps)

    stk_med = float(np.median(stroke_samples)) if stroke_samples else 4.0
    stk_ratio = stk_med / cap_h
    stk_cv = (
        float((np.percentile(stroke_samples, 90) - np.percentile(stroke_samples, 10)) / max(1.0, stk_med))
        if len(stroke_samples) > 10
        else 0.0
    )

    # Adapt blur sigma to stroke thickness so thin/outline glyphs don't evaporate
    blur_sigma = max(0.65, min(1.8, 0.30 * stk_med))
    roughness_list: list[float] = []
    for pad, cnts in glyph_pads:
        raw_p = sum(cv2.arcLength(c, True) for c in cnts)
        sm = (cv2.GaussianBlur(pad.astype(np.float32) * 255.0, (0, 0), blur_sigma) > 110).astype(np.uint8) * 255
        sm_cnts, _ = cv2.findContours(sm, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        sm_p = sum(cv2.arcLength(c, True) for c in sm_cnts)
        if sm_p > 10.0:
            roughness_list.append(min(5.0, raw_p / sm_p))

    serif_flare = 1.0
    tip_roundness = 1.0
    if boxes.get("H") is not None:
        h_arr = (boxes["H"][4] > 127).astype(np.uint8)
        row_ink_raw = h_arr.sum(axis=1).astype(np.float32)
        nz = np.where(row_ink_raw > 0)[0]
        if len(nz) >= 20:
            # Trim subpixel antialiasing fringe rows so tip_roundness reflects true geometry
            row_ink = row_ink_raw[nz[0]:nz[-1] + 1]
            hh = len(row_ink)
            stem_ref = float(
                np.median(
                    np.concatenate([
                        row_ink[int(hh * 0.20):int(hh * 0.32)],
                        row_ink[int(hh * 0.68):int(hh * 0.80)],
                    ])
                )
            )
            if stem_ref > 2.0:
                tip_top = float(row_ink[:max(2, int(hh * 0.04))].max())
                tip_bot = float(row_ink[max(0, int(hh * 0.96)):].max())
                very_tip = min(float(row_ink[0]), float(row_ink[-1]))
                serif_flare = max(tip_top, tip_bot) / stem_ref
                tip_roundness = very_tip / stem_ref

    o_hv = 1.0
    o_circ = 0.75
    if boxes.get("O") is not None:
        o_arr = (boxes["O"][4] > 127).astype(np.uint8)
        oh, ow = o_arr.shape
        if oh >= 16 and ow >= 16:
            mid_col = o_arr[:, int(ow * 0.44):int(ow * 0.56)].sum(axis=0).mean() / 2.0
            mid_row = o_arr[int(oh * 0.44):int(oh * 0.56), :].sum(axis=1).mean() / 2.0
            o_hv = float(mid_row / max(0.5, mid_col))
            closed = cv2.morphologyEx(
                np.pad(o_arr, 3, mode="constant") * 255,
                cv2.MORPH_CLOSE,
                np.ones((5, 5), np.uint8),
            )
            cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if cnts:
                c = max(cnts, key=cv2.contourArea)
                a = cv2.contourArea(c)
                p = cv2.arcLength(c, True)
                o_circ = float(4 * math.pi * a / (p * p)) if p > 0 else 0.0

    sil_parts = []
    for ch in SIL_CHARS:
        b = boxes.get(ch)
        if b is None:
            sil_parts.append(np.zeros(SIL_SIZE * SIL_SIZE, dtype=np.uint8))
        else:
            patch = cv2.resize(b[4], (SIL_SIZE, SIL_SIZE), interpolation=cv2.INTER_AREA)
            sil_parts.append(patch.ravel().astype(np.uint8))
    sil_vec = np.concatenate(sil_parts)

    feats = {
        "x_height_ratio": round(x_h_ratio, 4),
        "width_ratio": round(w_ratio, 4),
        "stroke_ratio": round(stk_ratio, 4),
        "stroke_cv": round(stk_cv, 4),
        "slant_deg": round(slant_deg, 2),
        "baseline_jitter": round(jitter, 4),
        "edge_roughness": round(float(np.median(roughness_list)) if roughness_list else 1.0, 4),
        "speckle_holes": round(float(np.mean(speckle_list)) if speckle_list else 0.0, 3),
        "ink_components": round(float(np.mean(cc_list)) if cc_list else 1.0, 3),
        "serif_flare": round(serif_flare, 4),
        "tip_roundness": round(tip_roundness, 4),
        "o_hv_contrast": round(o_hv, 4),
        "o_circularity": round(o_circ, 4),
        "pixel_o_score": round(float(np.mean(pixel_o_list)) if pixel_o_list else 0.0, 4),
        "mono_cv": round(mono_cv, 4),
        "ink_density": round(float(np.mean(density_list)) if density_list else 0.35, 4),
    }
    return feats, sil_vec, cap_h


def _weight_bucket(stroke_ratio: float) -> str:
    if stroke_ratio < 0.065:
        return "thin"
    if stroke_ratio < 0.095:
        return "light"
    if stroke_ratio < 0.135:
        return "regular"
    if stroke_ratio < 0.165:
        return "semibold"
    if stroke_ratio < 0.210:
        return "bold"
    return "heavy"


def classify_style(
    feats: dict[str, float] | None,
    cjk_count: int,
    ascii_upper: int,
    ascii_lower: int,
    case_behavior: str,
) -> tuple[str, list[str]]:
    """Classify font into controlled typographic taxonomy using measured glyph geometry."""
    tags: list[str] = []
    if feats is None or case_behavior == "symbol_or_nonlatin":
        if cjk_count > 100:
            return "cjk_display", ["cjk"]
        return "symbol_dingbat", ["symbol"]

    sr = feats["stroke_ratio"]
    scv = feats["stroke_cv"]
    slant = feats["slant_deg"]
    jitter = feats["baseline_jitter"]
    rough = feats["edge_roughness"]
    speck = feats["speckle_holes"]
    ccs = feats["ink_components"]
    serif = feats["serif_flare"]
    tip = feats["tip_roundness"]
    ohv = feats["o_hv_contrast"]
    ocirc = feats["o_circularity"]
    pix = feats["pixel_o_score"]
    mono = feats["mono_cv"]
    wrat = feats["width_ratio"]
    xhr = feats["x_height_ratio"]

    wb = _weight_bucket(sr)
    tags.append(wb)
    if abs(slant) >= 6.0:
        tags.append("italic")
    if case_behavior in ("all_caps", "small_caps", "upper_only"):
        tags.append(case_behavior)
    if wrat < 0.63:
        tags.append("condensed")
    elif wrat > 1.02:
        tags.append("wide")
    if rough >= 1.13:
        tags.append("rough")
    if speck >= 2.0:
        tags.append("distressed")
    if tip < 0.55 and serif < 1.15:
        tags.append("rounded_terminals")

    if ccs >= 1.65 and rough < 1.12:
        tags.append("stencil")

    # Decision hierarchy based on strongest physical signals
    if pix >= 0.89 and serif < 1.30 and wrat >= 0.48 and ocirc < 0.82:
        primary = "pixel_bitmap"
        tags.append("pixel")
    elif sr < 0.032 and speck >= 2.0:
        primary = "display_decorative"
        tags.extend(["outline", "display"])
    elif (speck >= 3.0 and rough >= 1.25) or (speck >= 5.5 and rough >= 1.15):
        primary = "crayon_chalk"
        tags.extend(["crayon", "chalk", "textured"])
    elif (rough >= 1.15 and serif < 1.32) or (ccs >= 2.0 and rough >= 1.10):
        primary = "brush_dry"
        tags.extend(["brush", "organic"])
    elif (slant >= 9.0 and scv >= 0.75 and ohv >= 1.4 and serif < 1.8) or (
        jitter >= 0.04 and scv >= 0.90 and tip < 0.60
    ) or (slant >= 10.0 and pix < 0.28 and tip >= 0.35 and serif < 1.32 and ohv < 1.30):
        primary = "script_calligraphy"
        tags.extend(["script", "calligraphy"])
    elif serif >= 1.32:
        if scv < 0.70 and ohv < 1.65:
            primary = "slab_serif"
            tags.append("slab")
        else:
            primary = "serif"
            tags.append("serif")
    elif mono < 0.075 and ascii_upper >= 20 and cjk_count < 100:
        primary = "monospace"
        tags.append("mono")
    elif tip < 0.45 and sr >= 0.11 and (jitter >= 0.008 or scv >= 0.42) and pix < 0.42:
        if jitter >= 0.015 or (wrat > 0.76 and pix < 0.34):
            primary = "handwritten_comic"
            tags.extend(["handwritten", "comic"])
        else:
            primary = "marker_rounded"
            tags.extend(["marker", "rounded"])
    elif tip < 0.65 and scv < 0.65 and ocirc >= 0.78:
        primary = "rounded_display"
        tags.append("rounded")
    elif (jitter >= 0.016 and tip < 0.85) or (pix < 0.33 and tip < 0.75 and sr < 0.145):
        primary = "handwritten_comic"
        tags.extend(["handwritten", "comic"])
    elif wrat < 0.65 and tip >= 0.70:
        primary = "sans_condensed"
        tags.append("sans")
    elif tip >= 0.72 and serif < 1.25 and (
        (pix >= 0.45 and scv < 0.55 and abs(ohv - 1.0) < 0.45)
        or (ocirc >= 0.88 and scv < 0.70 and abs(ohv - 1.0) < 0.20 and jitter < 0.012)
    ):
        primary = "sans_geometric"
        tags.append("sans")
    elif cjk_count > 100 and ascii_lower == 0:
        primary = "cjk_display"
        tags.append("cjk")
    elif tip >= 0.68 and scv < 0.85:
        primary = "sans_humanist"
        tags.append("sans")
    else:
        primary = "display_decorative"
        tags.append("display")

    if cjk_count > 100 and "cjk" not in tags:
        tags.append("has_cjk")

    return primary, list(dict.fromkeys(tags))


def inspect_single_face_from_tt(
    tt: TTFont,
    path_str: str,
    face_idx: int,
    file_sha: str,
    container: str,
) -> dict[str, Any]:
    """Extract technical audit + visual morphology for a single font face."""
    face_uid = f"{file_sha}:{face_idx}"
    all_names, best_names = _extract_names(tt)
    cmap = _safe_cmap(tt)
    cp_set = set(cmap.keys())

    vi_present = cp_set & VI_CPS
    vi_count = len(vi_present)
    vi_missing = "".join(sorted(chr(c) for c in (VI_CPS - vi_present)))
    if vi_count == 134:
        vi_status = "full"
    elif vi_count >= 125:
        vi_status = "near_full"
    elif vi_count > 0:
        vi_status = "partial"
    else:
        vi_status = "none"

    has_d_stroke = int((0x0110 in cp_set) and (0x0111 in cp_set))
    has_horn = int(all(c in cp_set for c in (0x01A0, 0x01A1, 0x01AF, 0x01B0)))
    combining_count = len(cp_set & VI_COMBINING)
    ascii_upper = sum(1 for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ord(c) in cp_set)
    ascii_lower = sum(1 for c in "abcdefghijklmnopqrstuvwxyz" if ord(c) in cp_set)
    digits = sum(1 for c in "0123456789" if ord(c) in cp_set)
    punct_count = sum(1 for c in ".,!?-:;'\"()" if ord(c) in cp_set)
    cjk_count = sum(1 for cp in cp_set if 0x4E00 <= cp <= 0x9FFF or 0x3040 <= cp <= 0x30FF)

    gpos_features: set[str] = set()
    try:
        if "GPOS" in tt and tt["GPOS"].table and tt["GPOS"].table.FeatureList:
            gpos_features = {fr.FeatureTag for fr in tt["GPOS"].table.FeatureList.FeatureRecord}
    except Exception:
        pass
    gsub_features: set[str] = set()
    try:
        if "GSUB" in tt and tt["GSUB"].table and tt["GSUB"].table.FeatureList:
            gsub_features = {fr.FeatureTag for fr in tt["GSUB"].table.FeatureList.FeatureRecord}
    except Exception:
        pass
    has_gpos_mark = int(("mark" in gpos_features) or ("mkmk" in gpos_features))
    has_gsub_ccmp = int("ccmp" in gsub_features)
    has_kern = int(("kern" in tt) or ("kern" in gpos_features))
    nfd_safe = int(combining_count == 8 and has_gpos_mark == 1)

    pan_tuple = None
    os2_weight = None
    win_asc = win_desc = typo_asc = typo_desc = None
    if "OS/2" in tt:
        try:
            os2 = tt["OS/2"]
            p = os2.panose
            pan_tuple = (
                p.bFamilyType, p.bSerifStyle, p.bWeight, p.bProportion,
                p.bContrast, p.bStrokeVariation, p.bArmStyle,
                p.bLetterForm, p.bMidline, p.bXHeight,
            )
            os2_weight = int(os2.usWeightClass)
            win_asc = int(getattr(os2, "usWinAscent", 0) or 0)
            win_desc = int(getattr(os2, "usWinDescent", 0) or 0)
            typo_asc = int(getattr(os2, "sTypoAscender", 0) or 0)
            typo_desc = int(getattr(os2, "sTypoDescender", 0) or 0)
        except Exception:
            pass
    upem = int(tt["head"].unitsPerEm) if "head" in tt else None
    post_italic = float(tt["post"].italicAngle) if "post" in tt else 0.0

    vi_ymax = vi_ymin = None
    vi_clip_win = 0
    if "glyf" in tt and win_asc and win_desc:
        try:
            glyf = tt["glyf"]
            for cp in (0x1EAC, 0x1EB0, 0x1EC0, 0x1ED6, 0x1EF0, 0x1EAD, 0x1EF1):
                gn = cmap.get(cp)
                if gn and gn in glyf:
                    g = glyf[gn]
                    if hasattr(g, "yMax") and hasattr(g, "yMin"):
                        vi_ymax = g.yMax if vi_ymax is None else max(vi_ymax, int(g.yMax))
                        vi_ymin = g.yMin if vi_ymin is None else min(vi_ymin, int(g.yMin))
            if vi_ymax is not None and (vi_ymax > win_asc or (vi_ymin is not None and -vi_ymin > win_desc)):
                vi_clip_win = 1
        except Exception:
            pass

    # Legacy encoding hint
    fname_low = Path(path_str).name.lower()
    legacy_hint = None
    if vi_count < 100:
        if fname_low.startswith(("vni", "vn", ".vn")) and not fname_low.startswith("vnf"):
            legacy_hint = "vni_or_tcvn3"
        elif cjk_count > 100:
            legacy_hint = "cjk_subset"

    # FreeType rendering for visual morphology, fake-cmap check, and real case behavior
    render_error = None
    feats = None
    sil_vec = None
    cap_h_px = 0.0
    vi_fake_cmap = 0
    case_iou = 0.0
    case_behavior = "mixed"

    try:
        ft = ImageFont.truetype(path_str, PROBE_EM, index=face_idx)
        probe_chars = list("HOEARGTSNaegnorx")
        boxes = {ch: _render_char(ft, ch) for ch in probe_chars}
        advances = []
        for ch in "ilmwHO":
            try:
                advances.append(float(ft.getlength(ch)))
            except Exception:
                pass
        feats, sil_vec, cap_h_px = extract_morphology_from_boxes(boxes, advances)

        if vi_count > 0:
            vi_fake_cmap = _check_vi_fake_cmap(ft, cp_set)

        # Case behavior via glyph ID + rendered IoU + height ratio
        if ascii_upper >= 15 and ascii_lower == 0:
            case_behavior = "upper_only"
        elif ascii_upper < 10 and ascii_lower < 10:
            case_behavior = "symbol_or_nonlatin"
        else:
            same_gid = 0
            checked_gid = 0
            ious = []
            h_rats = []
            for u, l in zip("AEHNR", "aehnr"):
                gu, gl = cmap.get(ord(u)), cmap.get(ord(l))
                if gu and gl:
                    checked_gid += 1
                    if gu == gl:
                        same_gid += 1
                bu = boxes.get(u)
                bl = boxes.get(l)
                if bu is not None and bl is not None:
                    ious.append(_patch_iou(bu[4], bl[4], size=16))
                    hu = max(1, bu[3] - bu[1] + 1)
                    hl = max(1, bl[3] - bl[1] + 1)
                    h_rats.append(hl / hu)
            case_iou = round(float(np.median(ious)) if ious else 0.0, 3)
            med_hr = float(np.median(h_rats)) if h_rats else 0.7
            if (checked_gid >= 4 and same_gid >= 4) or (case_iou >= 0.66 and med_hr >= 0.88):
                case_behavior = "all_caps"
            elif case_iou >= 0.68 and 0.45 <= med_hr < 0.88:
                case_behavior = "small_caps"
            elif feats is None:
                case_behavior = "symbol_or_nonlatin"
            else:
                case_behavior = "mixed"
    except Exception as exc:
        render_error = f"{type(exc).__name__}: {exc}"
        if ascii_upper < 10 and ascii_lower < 10:
            case_behavior = "symbol_or_nonlatin"

    style_primary, style_tags = classify_style(feats, cjk_count, ascii_upper, ascii_lower, case_behavior)
    weight_bucket = _weight_bucket(feats["stroke_ratio"]) if feats else "unknown"
    is_italic_measured = int(feats is not None and abs(feats["slant_deg"]) >= 6.0)

    try:
        ft_anat = ImageFont.truetype(path_str, PROBE_EM, index=face_idx)
        anatomy, diacritic_quality, use_case_roles, cap_scale, avg_advance_em, punct_flags, summary_text = _extract_anatomy_and_quality(
            ft_anat, boxes if render_error is None else {}, feats, cp_set, case_behavior, style_primary, vi_count, vi_fake_cmap, cap_h_px
        )
    except Exception:
        anatomy = {"a_story": "unknown", "g_story": "unknown", "I_barred": False, "O_shape": "unknown", "terminal_shape": "unknown", "stroke_modulation": "unknown"}
        diacritic_quality = "render_error"
        use_case_roles = ["unknown"]
        cap_scale = 0.70
        avg_advance_em = 0.50
        punct_flags = {}
        summary_text = f"{style_primary} | render error"

    # Collect distinct family/fullname aliases for fontconfig/libass resolution
    alias_rows: list[tuple[str, int]] = []
    seen_alias: set[tuple[str, int]] = set()
    for nid in (1, 16, 4):
        for val in all_names.get(nid, []):
            key = (val.casefold(), nid)
            if key not in seen_alias:
                seen_alias.add(key)
                alias_rows.append((val, nid))

    family_id1 = best_names.get(1) or (all_names.get(1) or [Path(path_str).stem])[0]
    subfamily_id2 = best_names.get(2) or "Regular"
    full_name_id4 = best_names.get(4) or family_id1
    ps_name_id6 = best_names.get(6) or ""
    typo_family_id16 = best_names.get(16)
    typo_subfamily_id17 = best_names.get(17)

    return {
        "face_uid": face_uid,
        "sha256": file_sha,
        "face_idx": face_idx,
        "primary_path": path_str,
        "container_type": container,
        "family_id1": family_id1,
        "subfamily_id2": subfamily_id2,
        "full_name_id4": full_name_id4,
        "ps_name_id6": ps_name_id6,
        "typo_family_id16": typo_family_id16,
        "typo_subfamily_id17": typo_subfamily_id17,
        "all_names_json": json.dumps({str(k): v for k, v in all_names.items()}, ensure_ascii=False),
        "aliases": alias_rows,
        "vi_count": vi_count,
        "vi_status": vi_status,
        "vi_missing": vi_missing,
        "has_d_stroke": has_d_stroke,
        "has_horn": has_horn,
        "vi_fake_cmap": vi_fake_cmap,
        "combining_count": combining_count,
        "has_gpos_mark": has_gpos_mark,
        "has_gsub_ccmp": has_gsub_ccmp,
        "has_kern": has_kern,
        "nfd_safe": nfd_safe,
        "ascii_upper": ascii_upper,
        "ascii_lower": ascii_lower,
        "digits": digits,
        "punct_count": punct_count,
        "cjk_count": cjk_count,
        "legacy_encoding_hint": legacy_hint,
        "case_behavior": case_behavior,
        "case_iou": case_iou,
        "win_ascent": win_asc,
        "win_descent": win_desc,
        "typo_ascender": typo_asc,
        "typo_descender": typo_desc,
        "upem": upem,
        "vi_ymax": vi_ymax,
        "vi_ymin": vi_ymin,
        "vi_clip_win": vi_clip_win,
        "os2_weight": os2_weight,
        "post_italic_angle": post_italic,
        "panose_json": json.dumps(list(pan_tuple)) if pan_tuple else None,
        "panose_valid": _panose_is_valid(pan_tuple),
        "cap_h_px": round(cap_h_px, 2),
        "feats": feats,
        "silhouette_blob": sil_vec.tobytes() if sil_vec is not None else None,
        "style_primary": style_primary,
        "style_tags_json": json.dumps(style_tags, ensure_ascii=False),
        "weight_bucket": weight_bucket,
        "is_italic_measured": is_italic_measured,
        "anatomy_json": json.dumps(anatomy, ensure_ascii=False),
        "diacritic_quality": diacritic_quality,
        "use_case_roles_json": json.dumps(use_case_roles, ensure_ascii=False),
        "cap_scale": cap_scale,
        "avg_advance_em": avg_advance_em,
        "punct_flags_json": json.dumps(punct_flags, ensure_ascii=False),
        "summary_text": summary_text,
        "render_error": render_error,
    }


def _process_font_file(task: tuple[str, str, int, int]) -> dict[str, Any]:
    """Worker function to inspect all faces in one font file."""
    path_str, sha, size, mtime_ns = task
    p = Path(path_str)
    try:
        data = p.read_bytes()
    except Exception as exc:
        return {
            "file": (path_str, sha, size, mtime_ns, "corrupt", 0, f"read: {exc}"),
            "faces": [],
        }
    container = detect_container(data)
    if container == "corrupt":
        return {
            "file": (path_str, sha, size, mtime_ns, "corrupt", 0, "bad sfnt magic bytes"),
            "faces": [],
        }

    faces: list[dict[str, Any]] = []
    err = None
    try:
        if container == "ttc":
            ttc = TTCollection(str(p))
            for idx, tt in enumerate(ttc.fonts):
                try:
                    faces.append(inspect_single_face_from_tt(tt, path_str, idx, sha, container))
                except Exception as exc:
                    err = f"face#{idx}: {type(exc).__name__}: {exc}"
                finally:
                    tt.close()
        else:
            tt = TTFont(str(p), lazy=True)
            try:
                faces.append(inspect_single_face_from_tt(tt, path_str, 0, sha, container))
            finally:
                tt.close()
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"

    return {
        "file": (path_str, sha, size, mtime_ns, container, len(faces), err),
        "faces": faces,
    }


def init_db(conn: sqlite3.Connection) -> None:
    """Create SQLite schema if missing."""
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;

        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS font_files (
            path TEXT PRIMARY KEY,
            sha256 TEXT NOT NULL,
            size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            container_type TEXT,
            face_count INTEGER,
            parse_error TEXT
        );

        CREATE TABLE IF NOT EXISTS faces (
            face_uid TEXT PRIMARY KEY,
            sha256 TEXT NOT NULL,
            face_idx INTEGER NOT NULL,
            primary_path TEXT NOT NULL,
            container_type TEXT,
            family_id1 TEXT,
            subfamily_id2 TEXT,
            full_name_id4 TEXT,
            ps_name_id6 TEXT,
            typo_family_id16 TEXT,
            typo_subfamily_id17 TEXT,
            all_names_json TEXT,
            vi_count INTEGER,
            vi_status TEXT,
            vi_missing TEXT,
            has_d_stroke INTEGER,
            has_horn INTEGER,
            vi_fake_cmap INTEGER,
            combining_count INTEGER,
            has_gpos_mark INTEGER,
            has_gsub_ccmp INTEGER,
            has_kern INTEGER,
            nfd_safe INTEGER,
            ascii_upper INTEGER,
            ascii_lower INTEGER,
            digits INTEGER,
            punct_count INTEGER,
            cjk_count INTEGER,
            legacy_encoding_hint TEXT,
            case_behavior TEXT,
            case_iou REAL,
            win_ascent INTEGER,
            win_descent INTEGER,
            typo_ascender INTEGER,
            typo_descender INTEGER,
            upem INTEGER,
            vi_ymax INTEGER,
            vi_ymin INTEGER,
            vi_clip_win INTEGER,
            os2_weight INTEGER,
            post_italic_angle REAL,
            panose_json TEXT,
            panose_valid INTEGER,
            cap_h_px REAL,
            x_height_ratio REAL,
            width_ratio REAL,
            stroke_ratio REAL,
            stroke_cv REAL,
            slant_deg REAL,
            baseline_jitter REAL,
            edge_roughness REAL,
            speckle_holes REAL,
            ink_components REAL,
            serif_flare REAL,
            tip_roundness REAL,
            o_hv_contrast REAL,
            o_circularity REAL,
            pixel_o_score REAL,
            mono_cv REAL,
            ink_density REAL,
            silhouette_blob BLOB,
            style_primary TEXT,
            style_tags_json TEXT,
            weight_bucket TEXT,
            is_italic_measured INTEGER,
            anatomy_json TEXT,
            diacritic_quality TEXT,
            use_case_roles_json TEXT,
            cap_scale REAL,
            avg_advance_em REAL,
            punct_flags_json TEXT,
            summary_text TEXT,
            cc_family_id INTEGER,
            cc_family_name TEXT,
            visual_class TEXT,
            visual_subclass TEXT,
            visual_use TEXT,
            visual_tags_json TEXT,
            visual_moods_json TEXT,
            visual_defining_json TEXT,
            visual_description TEXT,
            visual_source TEXT,
            render_error TEXT
        );

        CREATE TABLE IF NOT EXISTS cc_families_cache (
            family_id INTEGER PRIMARY KEY,
            payload_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS faces_fts USING fts5(
            face_uid UNINDEXED,
            family_id1,
            cc_family_name,
            visual_class,
            visual_subclass,
            visual_tags_json,
            visual_moods_json,
            visual_description,
            summary_text
        );

        CREATE TABLE IF NOT EXISTS family_aliases (
            alias_norm TEXT NOT NULL,
            alias_raw TEXT NOT NULL,
            face_uid TEXT NOT NULL,
            name_id INTEGER NOT NULL,
            PRIMARY KEY (alias_norm, face_uid, name_id)
        );

        CREATE TABLE IF NOT EXISTS face_overrides (
            face_uid TEXT PRIMARY KEY,
            style_primary TEXT,
            style_tags_json TEXT,
            notes TEXT,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_faces_vi ON faces(vi_status, vi_fake_cmap, case_behavior);
        CREATE INDEX IF NOT EXISTS idx_faces_style ON faces(style_primary, weight_bucket);
        CREATE INDEX IF NOT EXISTS idx_aliases_norm ON family_aliases(alias_norm);
        CREATE INDEX IF NOT EXISTS idx_files_sha ON font_files(sha256);
    """)
    # Idempotent migration for existing DBs lacking visual_* columns
    existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(faces)").fetchall()}
    extra_cols = [
        ("cc_family_id", "INTEGER"),
        ("cc_family_name", "TEXT"),
        ("visual_class", "TEXT"),
        ("visual_subclass", "TEXT"),
        ("visual_use", "TEXT"),
        ("visual_tags_json", "TEXT"),
        ("visual_moods_json", "TEXT"),
        ("visual_defining_json", "TEXT"),
        ("visual_description", "TEXT"),
        ("visual_source", "TEXT"),
        ("dna_emb_mixed", "BLOB"),
        ("dna_emb_upper", "BLOB"),
        ("dna_cat", "TEXT"),
        ("dna_style_json", "TEXT"),
        ("dino_emb", "BLOB"),
    ]
    for col, ctype in extra_cols:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE faces ADD COLUMN {col} {ctype}")
    conn.commit()


def _upsert_face(conn: sqlite3.Connection, f: dict[str, Any]) -> None:
    feats = f["feats"] or {}
    conn.execute(
        """
        INSERT INTO faces (
            face_uid, sha256, face_idx, primary_path, container_type,
            family_id1, subfamily_id2, full_name_id4, ps_name_id6, typo_family_id16, typo_subfamily_id17, all_names_json,
            vi_count, vi_status, vi_missing, has_d_stroke, has_horn, vi_fake_cmap,
            combining_count, has_gpos_mark, has_gsub_ccmp, has_kern, nfd_safe,
            ascii_upper, ascii_lower, digits, punct_count, cjk_count, legacy_encoding_hint,
            case_behavior, case_iou, win_ascent, win_descent, typo_ascender, typo_descender, upem,
            vi_ymax, vi_ymin, vi_clip_win, os2_weight, post_italic_angle, panose_json, panose_valid,
            cap_h_px, x_height_ratio, width_ratio, stroke_ratio, stroke_cv, slant_deg,
            baseline_jitter, edge_roughness, speckle_holes, ink_components, serif_flare,
            tip_roundness, o_hv_contrast, o_circularity, pixel_o_score, mono_cv, ink_density,
            silhouette_blob, style_primary, style_tags_json, weight_bucket, is_italic_measured,
            anatomy_json, diacritic_quality, use_case_roles_json, cap_scale, avg_advance_em,
            punct_flags_json, summary_text, render_error
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(face_uid) DO UPDATE SET
            primary_path=excluded.primary_path,
            family_id1=excluded.family_id1,
            subfamily_id2=excluded.subfamily_id2,
            full_name_id4=excluded.full_name_id4,
            vi_count=excluded.vi_count,
            vi_status=excluded.vi_status,
            vi_fake_cmap=excluded.vi_fake_cmap,
            case_behavior=excluded.case_behavior,
            style_primary=excluded.style_primary,
            style_tags_json=excluded.style_tags_json,
            weight_bucket=excluded.weight_bucket,
            anatomy_json=excluded.anatomy_json,
            diacritic_quality=excluded.diacritic_quality,
            use_case_roles_json=excluded.use_case_roles_json,
            cap_scale=excluded.cap_scale,
            avg_advance_em=excluded.avg_advance_em,
            punct_flags_json=excluded.punct_flags_json,
            summary_text=excluded.summary_text,
            render_error=excluded.render_error
        """,
        (
            f["face_uid"], f["sha256"], f["face_idx"], f["primary_path"], f["container_type"],
            f["family_id1"], f["subfamily_id2"], f["full_name_id4"], f["ps_name_id6"],
            f["typo_family_id16"], f["typo_subfamily_id17"], f["all_names_json"],
            f["vi_count"], f["vi_status"], f["vi_missing"], f["has_d_stroke"], f["has_horn"], f["vi_fake_cmap"],
            f["combining_count"], f["has_gpos_mark"], f["has_gsub_ccmp"], f["has_kern"], f["nfd_safe"],
            f["ascii_upper"], f["ascii_lower"], f["digits"], f["punct_count"], f["cjk_count"], f["legacy_encoding_hint"],
            f["case_behavior"], f["case_iou"], f["win_ascent"], f["win_descent"], f["typo_ascender"], f["typo_descender"], f["upem"],
            f["vi_ymax"], f["vi_ymin"], f["vi_clip_win"], f["os2_weight"], f["post_italic_angle"], f["panose_json"], f["panose_valid"],
            f["cap_h_px"],
            feats.get("x_height_ratio"), feats.get("width_ratio"), feats.get("stroke_ratio"),
            feats.get("stroke_cv"), feats.get("slant_deg"), feats.get("baseline_jitter"),
            feats.get("edge_roughness"), feats.get("speckle_holes"), feats.get("ink_components"),
            feats.get("serif_flare"), feats.get("tip_roundness"), feats.get("o_hv_contrast"),
            feats.get("o_circularity"), feats.get("pixel_o_score"), feats.get("mono_cv"),
            feats.get("ink_density"),
            f["silhouette_blob"], f["style_primary"], f["style_tags_json"],
            f["weight_bucket"], f["is_italic_measured"],
            f["anatomy_json"], f["diacritic_quality"], f["use_case_roles_json"],
            f["cap_scale"], f["avg_advance_em"], f["punct_flags_json"], f["summary_text"],
            f["render_error"],
        ),
    )
    conn.execute("DELETE FROM family_aliases WHERE face_uid = ?", (f["face_uid"],))
    for alias_raw, nid in f["aliases"]:
        conn.execute(
            "INSERT OR IGNORE INTO family_aliases (alias_norm, alias_raw, face_uid, name_id) VALUES (?, ?, ?, ?)",
            (alias_raw.casefold(), alias_raw, f["face_uid"], nid),
        )


def _refresh_feature_stats(conn: sqlite3.Connection) -> None:
    """Compute mean/std across valid Latin faces for feature standardization."""
    cols = ", ".join(FEATURE_NAMES)
    rows = conn.execute(
        f"SELECT {cols} FROM faces WHERE stroke_ratio IS NOT NULL AND case_behavior != 'symbol_or_nonlatin'"
    ).fetchall()
    if not rows:
        return
    arr = np.array(rows, dtype=np.float32)
    mu = np.nanmean(arr, axis=0)
    sd = np.maximum(np.nanstd(arr, axis=0), 1e-3)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", ("feature_mean", json.dumps(mu.tolist())))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", ("feature_std", json.dumps(sd.tolist())))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", ("schema_version", SCHEMA_VERSION))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", ("built_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    conn.commit()


def _rebuild_fts(conn: sqlite3.Connection) -> None:
    """Rebuild FTS5 full-text index across family names, visual descriptions, tags, moods, and summaries."""
    conn.execute("DELETE FROM faces_fts")
    conn.execute("""
        INSERT INTO faces_fts (face_uid, family_id1, cc_family_name, visual_class, visual_subclass, visual_tags_json, visual_moods_json, visual_description, summary_text)
        SELECT face_uid, COALESCE(family_id1, ''), COALESCE(cc_family_name, ''), COALESCE(visual_class, ''), COALESCE(visual_subclass, ''),
               COALESCE(visual_tags_json, ''), COALESCE(visual_moods_json, ''), COALESCE(visual_description, ''), COALESCE(summary_text, '')
        FROM faces
    """)
    conn.commit()


def _clean_family_name_for_cc(name: str) -> str:
    """Strip common Vietnamese-ization prefixes/tags to reveal base commercial/open family name."""
    s = name.strip()
    s = re.sub(r'^(\.vn|000+\d*-lnth-|000\s+|00\s+|xxx\s+|svn[-\s]+|uvf\s+|uvn\s+|mtd\s+|utm\s+|vnf[-\s]+|mto\s+|dfvn\s+|sfu\s+|hl\s+|#9slide\d+\s+|lnth[-\s]+)', '', s, flags=re.I)
    s = re.sub(r'\[[^\]]+\]', '', s)
    s = re.sub(r'\s+(Regular|Bold|Italic|Light|Medium|SemiBold|ExtraBold|Black|Thin|Heavy|Condensed|Plain|TB|BB)$', '', s, flags=re.I)
    return re.sub(r'\s+', ' ', s).strip()


def _synth_visual_description(row: dict[str, Any]) -> tuple[str, str, list[str], list[str], str]:
    """Synthesize descriptive visual prose and tags from local measured geometry when remote catalog lacks entry."""
    anat = json.loads(row["anatomy_json"]) if row.get("anatomy_json") else {}
    sp = row.get("style_primary") or "display_decorative"
    wb = row.get("weight_bucket") or "regular"
    slant = float(row.get("slant_deg") or 0.0)
    rough = float(row.get("edge_roughness") or 1.0)
    speck = float(row.get("speckle_holes") or 0.0)
    wrat = float(row.get("width_ratio") or 0.75)
    jit = float(row.get("baseline_jitter") or 0.0)

    cls_map = {
        "serif": ("serif", "transitional"),
        "slab_serif": ("serif", "slab"),
        "sans_humanist": ("sans", "humanist-sans"),
        "sans_geometric": ("sans", "geometric-sans"),
        "sans_condensed": ("sans", "grotesque"),
        "rounded_display": ("sans", "rounded-sans"),
        "marker_rounded": ("script", "casual-script"),
        "handwritten_comic": ("script", "handwriting"),
        "crayon_chalk": ("script", "handwriting"),
        "brush_dry": ("script", "brush-script"),
        "script_calligraphy": ("script", "calligraphic"),
        "pixel_bitmap": ("decorative", "technical"),
        "monospace": ("sans", "technical"),
        "display_decorative": ("decorative", "experimental"),
        "cjk_display": ("sans", "gothic"),
        "symbol_dingbat": ("symbol", "patterns"),
    }
    vcls, vsub = cls_map.get(sp, ("sans", "grotesque"))
    vtags: list[str] = []
    moods: list[str] = []
    if wb in ("thin", "light"):
        vtags.append("light")
    elif wb in ("bold", "heavy"):
        vtags.append("bold")
    if wrat < 0.63:
        vtags.append("condensed")
    if abs(slant) >= 6:
        vtags.append("slanted")
    if speck >= 3.0:
        vtags.extend(["sketched", "distressed"])
    elif rough >= 1.15:
        vtags.extend(["brush-stroke", "irregular"])
    if anat.get("terminal_shape") == "rounded_pill":
        vtags.append("rounded-terminals")
    if anat.get("stroke_modulation") == "monoline":
        vtags.append("monoline")
    elif anat.get("stroke_modulation") == "high_contrast":
        vtags.append("high-contrast")
    if jit >= 0.015:
        vtags.extend(["bouncy-baseline", "irregular"])
    if sp == "pixel_bitmap":
        vtags.extend(["pixel-grid", "arcade"])

    if sp in ("crayon_chalk", "handwritten_comic"):
        moods.extend(["friendly", "playful"])
    elif sp in ("rounded_display", "marker_rounded"):
        moods.extend(["friendly", "cute"])
    elif sp in ("brush_dry",):
        moods.extend(["energetic", "rugged"])
    elif sp in ("script_calligraphy", "serif"):
        moods.extend(["elegant", "formal"])
    elif sp == "pixel_bitmap":
        moods.extend(["nostalgic", "playful"])
    else:
        moods.append("neutral")

    # Vivid visual prose from physical traits
    parts = [f"A {wb}"]
    if abs(slant) >= 6:
        parts.append(f"forward-slanted ({slant:.0f} deg)")
    if wrat < 0.63:
        parts.append("narrow/condensed")
    elif wrat > 0.96:
        parts.append("wide")
    parts.append(vsub.replace("-", " "))
    desc_head = " ".join(parts)
    if speck >= 3.0:
        tex = "with grainy, speckled crayon/chalk texture inside the strokes and rough hand-drawn edges"
    elif rough >= 1.15:
        tex = "with organic dry-brush edges and expressive uneven stroke energy"
    elif anat.get("terminal_shape") == "rounded_pill":
        tex = "with smooth rounded stroke ends and approachable monoline bowls" if anat.get("stroke_modulation") == "monoline" else "with soft rounded terminals"
    elif anat.get("terminal_shape") == "serif_flared":
        tex = f"with bracketed/flared serifs and {anat.get('stroke_modulation', 'moderate').replace('_', ' ')} stem modulation"
    elif sp == "pixel_bitmap":
        tex = "built strictly on a blocky 90-degree retro pixel grid"
    else:
        tex = f"with clean {anat.get('terminal_shape', 'square').replace('_', ' ')} terminals and {anat.get('stroke_modulation', 'uniform').replace('_', ' ')} strokes"

    case_note = " Uppercase-only forms appear even for lowercase input." if row.get("case_behavior") == "all_caps" else ""
    desc = f"{desc_head} {tex}. Features {anat.get('a_story', 'standard')}-story 'a', {anat.get('g_story', 'standard').replace('_', ' ')} 'g', and {anat.get('O_shape', 'round').replace('_', ' ')} 'O'.{case_note}"
    return vcls, vsub, list(dict.fromkeys(vtags)), list(dict.fromkeys(moods)), desc


def _is_cc_name_match_plausible(row: dict[str, Any], pl: dict[str, Any]) -> bool:
    t = pl.get("tags") or {}
    if not t.get("description"):
        return False
    is_latin_text = (row.get("ascii_upper") or 0) >= 20 and row.get("case_behavior") != "symbol_or_nonlatin"
    if t.get("classification") == "symbol" and is_latin_text:
        return False
    cc_tags = set(t.get("tags") or [])
    if "pixel-grid" in cc_tags and (row.get("pixel_o_score") or 0.0) < 0.42 and row.get("style_primary") != "pixel_bitmap":
        return False
    fam_low = (row.get("family_id1") or "").lower()
    if t.get("classification") == "blackletter" and row.get("style_primary") in (
        "sans_humanist", "sans_geometric", "rounded_display", "marker_rounded"
    ) and not any(k in fam_low for k in ("blackletter", "gothic", "shodo", "fraktur", "medieval", "old english")):
        return False
    return True


def _visual_distance_and_penalty(src: dict[str, Any], r: dict[str, Any]) -> tuple[float, float]:
    src_tags = set(json.loads(src["visual_tags_json"]) if src.get("visual_tags_json") else [])
    src_moods = set(json.loads(src["visual_moods_json"]) if src.get("visual_moods_json") else [])
    r_tags = set(json.loads(r["visual_tags_json"]) if r.get("visual_tags_json") else [])
    r_moods = set(json.loads(r["visual_moods_json"]) if r.get("visual_moods_json") else [])
    src_cls = src.get("visual_class")
    r_cls = r.get("visual_class")

    tok_src = src_tags | src_moods
    tok_r = r_tags | r_moods
    if src.get("visual_subclass"):
        tok_src.add(src["visual_subclass"])
    if r.get("visual_subclass"):
        tok_r.add(r["visual_subclass"])

    jacc = len(tok_src & tok_r) / max(1, len(tok_src | tok_r)) if (tok_src and tok_r) else 0.5
    v_dist = 1.0 - jacc

    pen = 0.0
    if ("pixel-grid" in r_tags) != ("pixel-grid" in src_tags) or (r.get("style_primary") == "pixel_bitmap") != (src.get("style_primary") == "pixel_bitmap"):
        pen += 0.55
    if (r_cls == "blackletter") != (src_cls == "blackletter") or (
        ({"heavy-metal", "medieval"} & r_tags) and not ({"heavy-metal", "medieval"} & src_tags)
    ):
        pen += 0.38
    if ({"halloween", "horror", "spiky"} & r_tags) and not ({"halloween", "horror", "spiky"} & src_tags):
        pen += 0.26
    if (
        src.get("style_primary") in ("brush_dry", "crayon_chalk")
        and r.get("style_primary") in ("sans_humanist", "sans_geometric", "serif", "slab_serif", "monospace")
        and not ({"brush-stroke", "marker-stroke", "distressed", "rough"} & r_tags)
    ):
        pen += 0.28
    if (
        r_cls == "script"
        and "connected" in r_tags
        and "connected" not in src_tags
        and src.get("style_primary") != "script_calligraphy"
    ):
        pen += 0.20

    heavy_weights = {"bold", "heavy", "semibold"}
    light_weights = {"thin", "light"}
    if (src.get("weight_bucket") in heavy_weights and r.get("weight_bucket") in light_weights) or (
        src.get("weight_bucket") in light_weights and r.get("weight_bucket") in heavy_weights
    ):
        pen += 0.16

    if r.get("style_primary") == src.get("style_primary"):
        pen -= 0.08
    if src_cls and r_cls == src_cls:
        pen -= 0.04
    return v_dist, pen


FONTDNA_MANIFEST_PATH = Path(__file__).resolve().parent.parent / "models" / "fontdna-v2" / "manifest.json"


def get_ass_studio_cache_dir() -> Path:
    """Resolve portable cache directory for lazy-downloaded optional model weights."""
    env_cache = os.environ.get("ASS_STUDIO_CACHE_DIR", "").strip()
    if env_cache:
        return Path(env_cache).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "ass-studio"
    return Path.home() / ".cache" / "ass-studio"


def load_fontdna_manifest(manifest_path: Path | str | None = None) -> dict[str, Any]:
    """Load FontDNA-V2 download manifest JSON."""
    mp = Path(manifest_path).expanduser() if manifest_path else FONTDNA_MANIFEST_PATH
    if not mp.is_file():
        return {
            "schema": "ass-studio.model-manifest.v1",
            "model": "fontdna-v2",
            "filename": "glyphdna.onnx",
            "cache_relpath": "models/fontdna-v2/glyphdna.onnx",
            "env_override": "ASS_STUDIO_FONTDNA_MODEL",
            "urls": [],
            "sha256": None,
            "verify_sha256": True,
        }
    return json.loads(mp.read_text(encoding="utf-8"))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _fontdna_candidate_paths(manifest: dict[str, Any] | None = None) -> tuple[Path, ...]:
    man = manifest or load_fontdna_manifest()
    rel = str(man.get("cache_relpath") or "models/fontdna-v2/glyphdna.onnx")
    env_key = str(man.get("env_override") or "ASS_STUDIO_FONTDNA_MODEL")
    cands: list[Path] = []
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        cands.append(Path(env_val).expanduser())
    cands.extend([
        Path(__file__).resolve().parent.parent / rel,
        Path(__file__).resolve().parent / rel,
        get_ass_studio_cache_dir() / rel,
        Path.home() / ".local" / "share" / "ass-studio" / rel,
    ])
    return tuple(cands)


def resolve_fontdna_model(
    model_path: Path | str | None = None,
    *,
    auto_download: bool = False,
    allow_network: bool = True,
    manifest_path: Path | str | None = None,
    timeout: int = 60,
) -> Path | None:
    """Resolve glyphdna.onnx from local/cache paths, or lazy-download via manifest with SHA-256 verification."""
    man = load_fontdna_manifest(manifest_path)
    expected_sha = str(man.get("sha256") or "").strip().lower()
    verify_sha = bool(man.get("verify_sha256", True)) and len(expected_sha) == 64

    if model_path:
        mp = Path(model_path).expanduser()
        if not mp.is_file():
            return None
        if verify_sha and _sha256_file(mp) != expected_sha:
            raise ValueError(f"FontDNA model SHA-256 mismatch for {mp}")
        return mp

    for cand in _fontdna_candidate_paths(man):
        if cand.is_file():
            if verify_sha and _sha256_file(cand) != expected_sha:
                raise ValueError(f"Cached FontDNA model SHA-256 mismatch for {cand}")
            return cand

    env_auto = os.environ.get("ASS_STUDIO_AUTO_DOWNLOAD_MODELS", "").strip().lower() in ("1", "true", "yes", "on")
    if not (auto_download or env_auto):
        return None
    if not allow_network:
        raise RuntimeError("FontDNA model not found locally and network download is disabled.")

    urls = [str(u).strip() for u in (man.get("urls") or []) if str(u).strip()]
    if not urls:
        raise RuntimeError("FontDNA manifest does not list any download URLs.")

    rel = str(man.get("cache_relpath") or "models/fontdna-v2/glyphdna.onnx")
    target = get_ass_studio_cache_dir() / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + f".part.{os.getpid()}")

    import urllib.request

    last_err: Exception | None = None
    for url in urls:
        try:
            h = hashlib.sha256()
            req = urllib.request.Request(url, headers={"User-Agent": "ass-studio/fontdna-fetcher"})
            with urllib.request.urlopen(req, timeout=timeout) as resp, tmp_path.open("wb") as out_f:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
                    out_f.write(chunk)
            got_sha = h.hexdigest().lower()
            if verify_sha and got_sha != expected_sha:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise ValueError(
                    f"Downloaded FontDNA model SHA-256 mismatch: expected {expected_sha}, got {got_sha}"
                )
            os.replace(tmp_path, target)
            return target
        except ValueError:
            raise
        except Exception as exc:
            last_err = exc
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    raise RuntimeError(f"Failed to download FontDNA model from manifest URLs: {last_err}")


FONTDNA_MODEL_CANDIDATES = _fontdna_candidate_paths()
DEFAULT_FONTDNA_MODEL = next((p for p in FONTDNA_MODEL_CANDIDATES if p.is_file()), FONTDNA_MODEL_CANDIDATES[0])
LOCAL_VENV_SITE_CANDIDATES = (
    Path(__file__).resolve().parent.parent / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages",
    Path(__file__).resolve().parent / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages",
    Path.home() / ".local" / "share" / "ass-studio" / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages",
)
DNA_WORDS_MIXED = ("Hamburgefonstiv", "QuayGlyphs", "Handwriting")
DNA_WORDS_UPPER = ("HAMBURGEFONSTIV", "QUAYGLYPHS")
DNA_CAT_LABELS = ("serif", "sans-serif", "display", "handwriting", "monospace")
PHYS_FEATURES = ("width_ratio", "stroke_ratio", "slant_deg", "edge_roughness", "speckle_holes", "tip_roundness")
_DNA_SESS_CACHE: dict[str, Any] = {}


def _get_dna_session(model_path: Path | None = None, threads: int = 2, *, auto_download: bool = False):
    try:
        mp = resolve_fontdna_model(model_path, auto_download=auto_download)
    except Exception:
        return None
    if mp is None or not mp.is_file():
        return None
    key = f"{mp}:{threads}"
    if key in _DNA_SESS_CACHE:
        return _DNA_SESS_CACHE[key]
    try:
        import onnxruntime as ort
    except ImportError:
        for sp in LOCAL_VENV_SITE_CANDIDATES:
            if sp.is_dir() and str(sp) not in sys.path:
                sys.path.append(str(sp))
        try:
            import onnxruntime as ort
        except Exception:
            return None
    try:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(threads))
        opts.inter_op_num_threads = 1
        sess = ort.InferenceSession(str(mp), sess_options=opts, providers=["CPUExecutionProvider"])
        _DNA_SESS_CACHE[key] = sess
        return sess
    except Exception:
        return None


def _render_dna_crop_pil(font_path: str, face_idx: int, word: str) -> tuple[Image.Image, int] | None:
    try:
        ft = ImageFont.truetype(font_path, 64, index=face_idx)
        tmp = Image.new("L", (1400, 140), 255)
        ImageDraw.Draw(tmp).text((20, 20), word, fill=0, font=ft)
        arr = np.array(tmp)
        ys, xs = np.where(arr < 245)
        if len(xs) < 16 or len(ys) < 8:
            return None
        y0, y1 = max(0, int(ys.min()) - 4), min(arr.shape[0], int(ys.max()) + 5)
        x0, x1 = max(0, int(xs.min()) - 6), min(arr.shape[1], int(xs.max()) + 7)
        crop = Image.fromarray(arr[y0:y1, x0:x1])
        h = 40
        w = max(16, min(320, int(round(crop.width * (h / max(1, crop.height))))))
        crop = crop.resize((w, h), Image.Resampling.BILINEAR)
        return crop, w
    except Exception:
        return None


def _pil_crop_to_dna_tensor(crop: Image.Image, real_w: int) -> tuple[np.ndarray, int]:
    h = 40
    w_pad = min(320, ((real_w + 7) // 8) * 8)
    canvas = np.full((h, w_pad), 255.0, dtype=np.float32)
    arr = np.array(crop, dtype=np.float32)
    w_copy = min(w_pad, arr.shape[1])
    canvas[:, :w_copy] = arr[:, :w_copy]
    x = canvas / 255.0
    x = (x - x.mean()) / (x.std() + 1e-4)
    return x, max(1, w_copy // 8)


def _embed_font_dna(font_path: str, face_idx: int, upper: bool = False, sess=None) -> tuple[np.ndarray | None, str | None, dict[str, float] | None]:
    sess = sess or _get_dna_session()
    if sess is None:
        return None, None, None
    words = DNA_WORDS_UPPER if upper else DNA_WORDS_MIXED
    tensors = []
    for w_txt in words:
        res = _render_dna_crop_pil(font_path, face_idx, w_txt)
        if res is not None:
            tensors.append(_pil_crop_to_dna_tensor(*res))
    if not tensors:
        return None, None, None
    max_w = max(t[0].shape[1] for t in tensors)
    batch = np.zeros((len(tensors), 1, 40, max_w), dtype=np.float32)
    cols = np.zeros((len(tensors),), dtype=np.int64)
    for i, (arr, col) in enumerate(tensors):
        batch[i, 0, :, :arr.shape[1]] = arr
        cols[i] = col
    emb, style_l, cat_l = sess.run(["emb", "style", "cat"], {"img": batch, "cols": cols})
    emb = emb / np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-8)
    mean_e = emb.mean(axis=0).astype(np.float32)
    mean_e = mean_e / max(1e-8, float(np.linalg.norm(mean_e)))
    st_prob = 1.0 / (1.0 + np.exp(-np.clip(style_l.mean(axis=0), -60, 60)))
    cat_idx = int(np.argmax(cat_l.mean(axis=0)))
    cat_str = DNA_CAT_LABELS[cat_idx] if 0 <= cat_idx < len(DNA_CAT_LABELS) else None
    style_d = {"bold": round(float(st_prob[0]), 3), "italic": round(float(st_prob[1]), 3)}
    return mean_e, cat_str, style_d


def _embed_image_dna(img_path: Path, invert: bool = False, sess=None) -> np.ndarray | None:
    sess = sess or _get_dna_session()
    if sess is None:
        return None
    gray = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return None
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    if invert or float(np.median(border)) < 127.0:
        gray = 255 - gray
    # Tight crop around ink
    ys, xs = np.where(gray < 210)
    if len(xs) >= 16 and len(ys) >= 8:
        y0, y1 = max(0, int(ys.min()) - 4), min(gray.shape[0], int(ys.max()) + 5)
        x0, x1 = max(0, int(xs.min()) - 6), min(gray.shape[1], int(xs.max()) + 7)
        gray = gray[y0:y1, x0:x1]
    crop = Image.fromarray(gray)
    h = 40
    w = max(16, min(320, int(round(crop.width * (h / max(1, crop.height))))))
    crop = crop.resize((w, h), Image.Resampling.BILINEAR)
    arr, col = _pil_crop_to_dna_tensor(crop, w)
    batch = arr[None, None, :, :]
    cols = np.array([col], dtype=np.int64)
    emb = sess.run(["emb"], {"img": batch, "cols": cols})[0][0].astype(np.float32)
    return emb / max(1e-8, float(np.linalg.norm(emb)))


def _render_dino_card(font_path: str, face_idx: int, cap_scale: float | None = None) -> Image.Image | None:
    try:
        scale = max(0.65, min(1.5, 0.72 / max(0.28, float(cap_scale or 0.72))))
        fs = int(round(46 * scale))
        ft = ImageFont.truetype(font_path, fs, index=face_idx)
        card = Image.new("L", (224, 224), 255)
        d = ImageDraw.Draw(card)
        d.text((10, 14), "AaBbGgRr", fill=0, font=ft)
        d.text((10, 82), "Hamburge", fill=0, font=ft)
        d.text((10, 150), "OQS 0123", fill=0, font=ft)
        arr = np.array(card)
        if int((arr < 240).sum()) < 80:
            return None
        return card
    except Exception:
        return None


def cmd_export_specimens(args: argparse.Namespace) -> int:
    """Export compact grayscale specimen PNG zip for Colab GPU embedding (FontDNA-V2 + DINOv2)."""
    import io, zipfile
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    init_db(conn)
    conn.row_factory = sqlite3.Row
    where = ["case_behavior != 'symbol_or_nonlatin'", "stroke_ratio IS NOT NULL"]
    if args.vi_only:
        where.append("vi_count = 134 AND vi_fake_cmap = 0")
    if not args.force:
        where.append("(dna_emb_mixed IS NULL OR dino_emb IS NULL)")
    rows = [dict(r) for r in conn.execute(
        f"SELECT face_uid, primary_path, face_idx, cap_scale FROM faces WHERE {' AND '.join(where)}"
    ).fetchall()]
    conn.close()

    out_zip = Path(args.out).expanduser().resolve()
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    manifest = []
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=4) as zf:
        for i, r in enumerate(rows):
            rec_m = {"idx": i, "face_uid": r["face_uid"], "m": [], "u": [], "c": None}
            for wi, wtxt in enumerate(DNA_WORDS_MIXED):
                cr = _render_dna_crop_pil(r["primary_path"], r["face_idx"], wtxt)
                if cr is not None:
                    im, rw = cr
                    buf = io.BytesIO()
                    im.save(buf, format="PNG", optimize=False)
                    nm = f"m/{i}_{wi}.png"
                    zf.writestr(nm, buf.getvalue())
                    rec_m["m"].append([nm, rw])
            for wi, wtxt in enumerate(DNA_WORDS_UPPER):
                cr = _render_dna_crop_pil(r["primary_path"], r["face_idx"], wtxt)
                if cr is not None:
                    im, rw = cr
                    buf = io.BytesIO()
                    im.save(buf, format="PNG", optimize=False)
                    nm = f"u/{i}_{wi}.png"
                    zf.writestr(nm, buf.getvalue())
                    rec_m["u"].append([nm, rw])
            card = _render_dino_card(r["primary_path"], r["face_idx"], r.get("cap_scale"))
            if card is not None:
                buf = io.BytesIO()
                card.save(buf, format="PNG", optimize=False)
                nm = f"c/{i}.png"
                zf.writestr(nm, buf.getvalue())
                rec_m["c"] = nm
            if rec_m["m"] or rec_m["u"] or rec_m["c"]:
                manifest.append(rec_m)
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    print(json.dumps({
        "out_zip": str(out_zip),
        "faces_exported": len(manifest),
        "size_mb": round(out_zip.stat().st_size / (1024 * 1024), 2),
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_import_embeddings(args: argparse.Namespace) -> int:
    """Import precomputed FontDNA-V2 & DINOv2 float16 embeddings (.npz) from Colab GPU into SQLite."""
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    init_db(conn)
    data = np.load(args.npz, allow_pickle=True)
    uids = [str(u) for u in data["uids"]]
    dna_m = data["dna_mixed"] if "dna_mixed" in data else None
    dna_u = data["dna_upper"] if "dna_upper" in data else None
    dna_cat = data["dna_cat"] if "dna_cat" in data else None
    dna_style = data["dna_style"] if "dna_style" in data else None
    dino = data["dino"] if "dino" in data else None

    updated = 0
    for i, uid in enumerate(uids):
        bm = dna_m[i].astype(np.float16).tobytes() if (dna_m is not None and np.isfinite(dna_m[i]).all() and float(np.linalg.norm(dna_m[i])) > 0.1) else None
        bu = dna_u[i].astype(np.float16).tobytes() if (dna_u is not None and np.isfinite(dna_u[i]).all() and float(np.linalg.norm(dna_u[i])) > 0.1) else None
        bd = dino[i].astype(np.float16).tobytes() if (dino is not None and np.isfinite(dino[i]).all() and float(np.linalg.norm(dino[i])) > 0.1) else None
        cat_v = str(dna_cat[i]) if (dna_cat is not None and str(dna_cat[i])) else None
        st_v = str(dna_style[i]) if (dna_style is not None and str(dna_style[i])) else None
        conn.execute(
            """
            UPDATE faces SET
                dna_emb_mixed = COALESCE(?, dna_emb_mixed),
                dna_emb_upper = COALESCE(?, dna_emb_upper),
                dna_cat = COALESCE(?, dna_cat),
                dna_style_json = COALESCE(?, dna_style_json),
                dino_emb = COALESCE(?, dino_emb)
            WHERE face_uid = ?
            """,
            (bm, bu, cat_v, st_v, bd, uid),
        )
        updated += 1
    conn.commit()
    conn.close()
    print(json.dumps({"db": str(db_path), "imported_faces": updated}, ensure_ascii=False, indent=2))
    return 0


def cmd_embed_dna(args: argparse.Namespace) -> int:
    """Incrementally compute FontDNA-V2 embeddings locally on CPU for unembedded faces."""
    if getattr(args, "download_model", False) and not args.model:
        try:
            resolve_fontdna_model(auto_download=True)
        except Exception as exc:
            print(f"ERROR: failed to download glyphdna.onnx via manifest: {exc}", file=sys.stderr)
            return 2
    sess = _get_dna_session(
        Path(args.model) if args.model else None,
        threads=args.threads,
        auto_download=bool(getattr(args, "download_model", False)),
    )
    if sess is None:
        print(
            "ERROR: onnxruntime or glyphdna.onnx not available. "
            "Pass --download-model (or set ASS_STUDIO_AUTO_DOWNLOAD_MODELS=1) to fetch via models/fontdna-v2/manifest.json.",
            file=sys.stderr,
        )
        return 2
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    init_db(conn)
    conn.row_factory = sqlite3.Row
    where = ["case_behavior != 'symbol_or_nonlatin'", "stroke_ratio IS NOT NULL", "dna_emb_mixed IS NULL"]
    if args.vi_only:
        where.append("vi_count = 134 AND vi_fake_cmap = 0")
    rows = [dict(r) for r in conn.execute(
        f"SELECT face_uid, primary_path, face_idx FROM faces WHERE {' AND '.join(where)}"
    ).fetchall()]
    t0 = time.perf_counter()
    done = 0
    for r in rows:
        em, cat_s, st_d = _embed_font_dna(r["primary_path"], r["face_idx"], upper=False, sess=sess)
        eu, _, _ = _embed_font_dna(r["primary_path"], r["face_idx"], upper=True, sess=sess)
        if em is not None or eu is not None:
            conn.execute(
                "UPDATE faces SET dna_emb_mixed=?, dna_emb_upper=?, dna_cat=?, dna_style_json=? WHERE face_uid=?",
                (
                    em.astype(np.float16).tobytes() if em is not None else None,
                    eu.astype(np.float16).tobytes() if eu is not None else None,
                    cat_s,
                    json.dumps(st_d) if st_d else None,
                    r["face_uid"],
                ),
            )
            done += 1
            if done % 100 == 0:
                conn.commit()
    conn.commit()
    conn.close()
    print(json.dumps({"db": str(db_path), "embedded_faces": done, "elapsed_s": round(time.perf_counter() - t0, 2)}, ensure_ascii=False, indent=2))
    return 0


def cmd_enrich_cc(args: argparse.Namespace) -> int:
    """Enrich local font_intel.sqlite with visual tags and descriptions from fonts.typesetting.cc."""
    try:
        from typesetting_fonts import TypesettingFontsClient
    except ImportError:
        skill_scripts = Path(__file__).resolve().parent
        if str(skill_scripts) not in sys.path:
            sys.path.insert(0, str(skill_scripts))
        from typesetting_fonts import TypesettingFontsClient

    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    init_db(conn)
    conn.row_factory = sqlite3.Row

    client = TypesettingFontsClient(password=args.password)
    t0 = time.perf_counter()

    rows = [dict(r) for r in conn.execute("SELECT * FROM faces").fetchall()]
    shas = sorted({r["sha256"] for r in rows})
    print(f"Looking up {len(shas)} local SHA-256 hashes on fonts.typesetting.cc...", file=sys.stderr)
    lookup_items = client.lookup_hashes(shas, paths_limit=1)

    sha_to_fam: dict[str, tuple[int, str]] = {}
    needed_fids: set[int] = set()
    for it in lookup_items:
        files = it.get("files") or []
        if files and files[0].get("faces"):
            fam = files[0]["faces"][0].get("family") or {}
            if fam.get("id"):
                sha_to_fam[it["hash"]] = (int(fam["id"]), fam.get("name") or "")
                needed_fids.add(int(fam["id"]))

    cached_fams = {
        r[0]: json.loads(r[1])
        for r in conn.execute("SELECT family_id, payload_json FROM cc_families_cache").fetchall()
    }
    to_fetch = sorted(fid for fid in needed_fids if fid not in cached_fams)
    if to_fetch:
        print(f"Fetching {len(to_fetch)} uncached family profiles from fonts.typesetting.cc...", file=sys.stderr)
        fetched = client.get_families_batch(to_fetch, workers=args.workers)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        for fid, payload in fetched.items():
            cached_fams[fid] = payload
            conn.execute(
                "INSERT OR REPLACE INTO cc_families_cache (family_id, payload_json, fetched_at) VALUES (?,?,?)",
                (fid, json.dumps(payload, ensure_ascii=False), now),
            )
        conn.commit()

    # Clear previous non-hash enrichment so fixed name-match guards & twins re-apply cleanly
    conn.execute(
        """
        UPDATE faces SET cc_family_id=NULL, cc_family_name=NULL, visual_class=NULL, visual_subclass=NULL,
            visual_use=NULL, visual_tags_json=NULL, visual_moods_json=NULL, visual_defining_json=NULL,
            visual_description=NULL, visual_source=NULL
        WHERE visual_source IS NULL OR visual_source != 'fonts.typesetting.cc:hash'
        """
    )
    conn.commit()

    # Build exact and clean-name -> list of plausible family payloads from cached families
    exact_name_to_fams: dict[str, list[dict[str, Any]]] = {}
    clean_name_to_fams: dict[str, list[dict[str, Any]]] = {}
    for fid, payload in cached_fams.items():
        nm = (payload.get("name") or "").strip().casefold()
        t = payload.get("tags") or {}
        if nm and t.get("description") and t.get("classification") != "symbol":
            exact_name_to_fams.setdefault(nm, []).append(payload)
            cnm = _clean_family_name_for_cc(payload.get("name") or "").casefold()
            if cnm:
                clean_name_to_fams.setdefault(cnm, []).append(payload)

    # Also resolve top unmatched distinct exact & clean names via /api/families?q=...
    if not args.skip_name_lookup:
        unmatched_queries: list[str] = []
        seen_uq: set[str] = set()
        for r in rows:
            if r["sha256"] in sha_to_fam:
                continue
            raw_nm = (r["family_id1"] or "").strip()
            cln_nm = _clean_family_name_for_cc(raw_nm)
            for cand_q in (raw_nm, cln_nm):
                if len(cand_q) >= 3 and cand_q.casefold() not in seen_uq and cand_q.casefold() not in exact_name_to_fams:
                    seen_uq.add(cand_q.casefold())
                    unmatched_queries.append(cand_q)
        unmatched_queries.sort()
        if unmatched_queries:
            print(f"Name-matching {min(len(unmatched_queries), args.max_name_queries)} unmatched family names...", file=sys.stderr)
            from concurrent.futures import ThreadPoolExecutor

            def _qname(q: str) -> tuple[str, dict[str, Any] | None]:
                try:
                    res = client.search_families(q=q, limit=3)
                    for it in res.get("items", []):
                        if (it.get("name") or "").casefold() == q.casefold():
                            det = client.get_family(it["id"])
                            return q, det
                    if res.get("items"):
                        it0 = res["items"][0]
                        if q.casefold() in (it0.get("name") or "").casefold():
                            return q, client.get_family(it0["id"])
                except Exception:
                    pass
                return q, None

            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                for q, det in ex.map(_qname, unmatched_queries[:args.max_name_queries]):
                    if det and (det.get("tags") or {}).get("description"):
                        fid = int(det["id"])
                        cached_fams[fid] = det
                        exact_name_to_fams.setdefault((det.get("name") or q).strip().casefold(), []).append(det)
                        clean_name_to_fams.setdefault(q.casefold(), []).append(det)
                        conn.execute(
                            "INSERT OR REPLACE INTO cc_families_cache (family_id, payload_json, fetched_at) VALUES (?,?,?)",
                            (fid, json.dumps(det, ensure_ascii=False), now),
                        )
            conn.commit()

    # Apply Stage 1 (hash) and Stage 2 (exact-name then clean-name with sanity guard) visual profiles
    enriched_uids: set[str] = set()
    counts = Counter()

    def _apply_cc(uid: str, fam_payload: dict[str, Any], src_label: str) -> None:
        t = fam_payload.get("tags") or {}
        conn.execute(
            """
            UPDATE faces SET cc_family_id=?, cc_family_name=?, visual_class=?, visual_subclass=?,
                visual_use=?, visual_tags_json=?, visual_moods_json=?, visual_defining_json=?,
                visual_description=?, visual_source=?
            WHERE face_uid=?
            """,
            (
                fam_payload.get("id"),
                fam_payload.get("name"),
                t.get("classification"),
                t.get("subclass"),
                t.get("use"),
                json.dumps(t.get("tags") or [], ensure_ascii=False),
                json.dumps(t.get("moods") or [], ensure_ascii=False),
                json.dumps(t.get("defining") or [], ensure_ascii=False),
                t.get("description"),
                src_label,
                uid,
            ),
        )
        enriched_uids.add(uid)

    for r in rows:
        uid = r["face_uid"]
        is_latin_text = (r["ascii_upper"] or 0) >= 20 and r["case_behavior"] != "symbol_or_nonlatin"
        hit = sha_to_fam.get(r["sha256"])
        if hit and hit[0] in cached_fams:
            pl = cached_fams[hit[0]]
            t = pl.get("tags") or {}
            # Guard against broken hero specimen (e.g., Arial symbol placeholder)
            if t.get("description") and not (t.get("classification") == "symbol" and is_latin_text):
                _apply_cc(uid, pl, "fonts.typesetting.cc:hash")
                counts["hash_exact"] += 1
                continue
        raw_cf = (r["family_id1"] or "").strip().casefold()
        cname = _clean_family_name_for_cc(r["family_id1"] or "").casefold()
        cand_pls = exact_name_to_fams.get(raw_cf, []) + clean_name_to_fams.get(cname, [])
        chosen = next((pl for pl in cand_pls if _is_cc_name_match_plausible(r, pl)), None)
        if chosen is not None:
            _apply_cc(uid, chosen, "fonts.typesetting.cc:name")
            counts["name_match"] += 1

    conn.commit()

    # Stage 3: Visual-twin propagation for remaining faces using 16D morph + 1440D silhouette
    mu, sd = _load_stats(conn)
    enriched_rows = [dict(r) for r in conn.execute(
        f"SELECT face_uid, family_id1, cc_family_id, cc_family_name, visual_class, visual_subclass, visual_use, "
        f"visual_tags_json, visual_moods_json, visual_defining_json, visual_description, silhouette_blob, {', '.join(FEATURE_NAMES)} "
        f"FROM faces WHERE visual_description IS NOT NULL AND stroke_ratio IS NOT NULL AND silhouette_blob IS NOT NULL"
    ).fetchall()]
    missing_rows = [dict(r) for r in conn.execute(
        f"SELECT * FROM faces WHERE visual_description IS NULL"
    ).fetchall()]

    if enriched_rows and missing_rows:
        Fe = ((np.array([[r[k] for k in FEATURE_NAMES] for r in enriched_rows], dtype=np.float32) - mu) / sd) * FEATURE_WEIGHTS
        Se = np.array([np.frombuffer(r["silhouette_blob"], dtype=np.uint8) for r in enriched_rows], dtype=np.float32)
        Se_norm = Se / np.maximum(1e-6, np.linalg.norm(Se, axis=1, keepdims=True))

        for r in missing_rows:
            uid = r["face_uid"]
            if r["stroke_ratio"] is not None and r["silhouette_blob"] is not None:
                qf = ((np.array([r[k] for k in FEATURE_NAMES], dtype=np.float32) - mu) / sd) * FEATURE_WEIGHTS
                qs = np.frombuffer(r["silhouette_blob"], dtype=np.uint8).astype(np.float32)
                qs_norm = qs / max(1e-6, float(np.linalg.norm(qs)))
                df = np.linalg.norm(Fe - qf, axis=1) / math.sqrt(float(np.sum(FEATURE_WEIGHTS ** 2)))
                ds = 1.0 - (Se_norm @ qs_norm)
                best = int(np.argmin(0.62 * df + 0.38 * (ds * 2.8)))
                if ds[best] <= 0.055 and df[best] <= 0.32:
                    peer = enriched_rows[best]
                    conn.execute(
                        """
                        UPDATE faces SET cc_family_id=?, cc_family_name=?, visual_class=?, visual_subclass=?,
                            visual_use=?, visual_tags_json=?, visual_moods_json=?, visual_defining_json=?,
                            visual_description=?, visual_source=?
                        WHERE face_uid=?
                        """,
                        (
                            peer["cc_family_id"], peer["cc_family_name"], peer["visual_class"], peer["visual_subclass"],
                            peer["visual_use"], peer["visual_tags_json"], peer["visual_moods_json"], peer["visual_defining_json"],
                            peer["visual_description"], f"visual_twin:{peer['family_id1']}", uid,
                        ),
                    )
                    counts["visual_twin"] += 1
                    continue

            # Stage 4: Local descriptive visual synthesis
            vcls, vsub, vtags, vmoods, vdesc = _synth_visual_description(r)
            conn.execute(
                """
                UPDATE faces SET visual_class=?, visual_subclass=?, visual_use=?,
                    visual_tags_json=?, visual_moods_json=?, visual_defining_json=?,
                    visual_description=?, visual_source=?
                WHERE face_uid=?
                """,
                (
                    vcls, vsub, "display" if r.get("style_primary") in ("brush_dry", "crayon_chalk", "display_decorative", "rounded_display") else "text",
                    json.dumps(vtags, ensure_ascii=False), json.dumps(vmoods, ensure_ascii=False),
                    json.dumps([vsub] + vtags[:2], ensure_ascii=False), vdesc, "local_synth", uid,
                ),
            )
            counts["local_synth"] += 1

    conn.commit()
    _rebuild_fts(conn)
    conn.close()
    print(json.dumps({
        "db": str(db_path),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "total_faces": len(rows),
        "enrichment_sources": dict(counts),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    db_path = Path(args.db).expanduser().resolve() if args.db else resolve_db_path(None)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if args.rebuild and db_path.exists():
        # Preserve face_overrides if rebuilding
        old_conn = sqlite3.connect(str(db_path))
        try:
            saved_overrides = old_conn.execute("SELECT face_uid, style_primary, style_tags_json, notes, source, updated_at FROM face_overrides").fetchall()
        except sqlite3.Error:
            saved_overrides = []
        old_conn.close()
        db_path.unlink()
    else:
        saved_overrides = []

    conn = sqlite3.connect(str(db_path))
    init_db(conn)
    for ov in saved_overrides:
        conn.execute(
            "INSERT OR REPLACE INTO face_overrides (face_uid, style_primary, style_tags_json, notes, source, updated_at) VALUES (?,?,?,?,?,?)",
            ov,
        )

    scan_dirs = [Path(d).expanduser().resolve() for d in (args.font_dir or [str(Path.home() / ".local/share/fonts")])]
    if args.include_system:
        scan_dirs.append(Path("/usr/share/fonts"))

    # Discover all candidate font files
    all_paths: list[Path] = []
    for sdir in scan_dirs:
        if not sdir.is_dir():
            print(f"WARN: font dir missing: {sdir}", file=sys.stderr)
            continue
        for p in sorted(sdir.rglob("*")):
            if p.is_file() and p.suffix.lower() in (".ttf", ".otf", ".ttc"):
                all_paths.append(p)

    existing_files = {
        row[0]: (row[1], row[2], row[3])
        for row in conn.execute("SELECT path, sha256, size, mtime_ns FROM font_files").fetchall()
    }
    known_shas = {
        row[0] for row in conn.execute("SELECT DISTINCT sha256 FROM faces").fetchall()
    }

    current_path_set = {str(p) for p in all_paths}
    removed_paths = [p for p in existing_files if p not in current_path_set]
    for rp in removed_paths:
        conn.execute("DELETE FROM font_files WHERE path = ?", (rp,))

    to_process: list[tuple[str, str, int, int]] = []
    skipped_unchanged = 0
    relinked_dup = 0

    for p in all_paths:
        pstr = str(p)
        st = p.stat()
        prev = existing_files.get(pstr)
        if prev and prev[1] == st.st_size and prev[2] == st.st_mtime_ns:
            skipped_unchanged += 1
            continue
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        if sha in known_shas and prev is None:
            # Already indexed identical binary under another path
            face_cnt = conn.execute("SELECT COUNT(*) FROM faces WHERE sha256 = ?", (sha,)).fetchone()[0]
            ctype = conn.execute("SELECT container_type FROM faces WHERE sha256 = ? LIMIT 1", (sha,)).fetchone()
            conn.execute(
                "INSERT OR REPLACE INTO font_files (path, sha256, size, mtime_ns, container_type, face_count, parse_error) VALUES (?,?,?,?,?,?,?)",
                (pstr, sha, st.st_size, st.st_mtime_ns, ctype[0] if ctype else "ttf", face_cnt, None),
            )
            relinked_dup += 1
            continue
        to_process.append((pstr, sha, st.st_size, st.st_mtime_ns))

    print(
        f"Discovered {len(all_paths)} files | unchanged={skipped_unchanged} | "
        f"dup_relinked={relinked_dup} | to_extract={len(to_process)} | removed={len(removed_paths)}",
        file=sys.stderr,
    )

    processed_faces = 0
    if to_process:
        with ProcessPoolExecutor(max_workers=args.workers) as ex:
            for idx, res in enumerate(ex.map(_process_font_file, to_process, chunksize=25), 1):
                conn.execute(
                    "INSERT OR REPLACE INTO font_files (path, sha256, size, mtime_ns, container_type, face_count, parse_error) VALUES (?,?,?,?,?,?,?)",
                    res["file"],
                )
                for f in res["faces"]:
                    _upsert_face(conn, f)
                    processed_faces += 1
                if idx % 250 == 0:
                    conn.commit()
                    print(f"  indexed {idx}/{len(to_process)} files ({processed_faces} faces)...", file=sys.stderr)

    # Prune orphan faces if all paths pointing to their sha256 were removed
    if removed_paths:
        conn.execute("DELETE FROM faces WHERE sha256 NOT IN (SELECT DISTINCT sha256 FROM font_files)")
        conn.execute("DELETE FROM family_aliases WHERE face_uid NOT IN (SELECT face_uid FROM faces)")

    # Apply any persisted face_overrides onto faces table
    conn.execute("""
        UPDATE faces
        SET style_primary = COALESCE((SELECT o.style_primary FROM face_overrides o WHERE o.face_uid = faces.face_uid), style_primary),
            style_tags_json = COALESCE((SELECT o.style_tags_json FROM face_overrides o WHERE o.face_uid = faces.face_uid), style_tags_json)
        WHERE face_uid IN (SELECT face_uid FROM face_overrides)
    """)

    _refresh_feature_stats(conn)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", ("source_dirs", json.dumps([str(d) for d in scan_dirs])))
    conn.commit()
    dt = time.perf_counter() - t0
    total_faces = conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
    conn.close()
    print(json.dumps({
        "db": str(db_path),
        "elapsed_s": round(dt, 2),
        "files_scanned": len(all_paths),
        "files_extracted": len(to_process),
        "faces_extracted": processed_faces,
        "total_unique_faces": total_faces,
    }, ensure_ascii=False, indent=2))
    return 0


def _load_stats(conn: sqlite3.Connection) -> tuple[np.ndarray, np.ndarray]:
    rows = dict(conn.execute("SELECT key, value FROM meta WHERE key IN ('feature_mean', 'feature_std')").fetchall())
    mu = np.array(json.loads(rows["feature_mean"]), dtype=np.float32)
    sd = np.array(json.loads(rows["feature_std"]), dtype=np.float32)
    return mu, sd


def _check_text_in_tt(path_str: str, face_idx: int, text: str) -> list[str]:
    """Return sorted list of characters from text missing in font's Unicode cmap."""
    needed = {ch for ch in text if not ch.isspace()}
    if not needed:
        return []
    data = Path(path_str).read_bytes()
    ctype = detect_container(data)
    if ctype == "ttc":
        ttc = TTCollection(path_str)
        tt = ttc.fonts[face_idx]
        cmap = _safe_cmap(tt)
        for f in ttc.fonts:
            f.close()
    else:
        tt = TTFont(path_str, lazy=True)
        cmap = _safe_cmap(tt)
        tt.close()
    cp_set = set(cmap.keys())
    return sorted(ch for ch in needed if ord(ch) not in cp_set)


def _collision_map(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Map lowercased family_id1 / typo_family_id16 -> distinct faces claiming that name."""
    rows = conn.execute(
        "SELECT alias_norm, a.face_uid, f.family_id1, f.vi_count, f.primary_path FROM family_aliases a "
        "JOIN faces f ON a.face_uid = f.face_uid WHERE a.name_id IN (1, 16)"
    ).fetchall()
    cmap: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    for anorm, uid, fam1, vic, ppath in rows:
        if (anorm, uid) not in seen:
            seen.add((anorm, uid))
            cmap[anorm].append({"face_uid": uid, "family": fam1, "vi_count": vic, "path": ppath})
    return cmap


def _safe_ass_fn(row: dict[str, Any], cmap: dict[str, list[dict[str, Any]]]) -> tuple[str, str | None]:
    """Choose best ASS \\fn family name and emit collision warning if shared with non-VI face."""
    cand_names = [n for n in [row.get("family_id1"), row.get("typo_family_id16")] if n]
    for name in cand_names:
        peers = cmap.get(name.casefold(), [])
        non_vi_peers = [p for p in peers if p["vi_count"] < 134 and p["face_uid"] != row["face_uid"]]
        if not non_vi_peers:
            return name, None
    primary = cand_names[0] if cand_names else Path(row["primary_path"]).stem
    peers = cmap.get(primary.casefold(), [])
    non_vi = [Path(p["path"]).name for p in peers if p["vi_count"] < 134]
    warn = f"COLLISION: '\\fn{primary}' also claimed by non-VI face(s): {', '.join(non_vi[:3])}; attach explicit file {Path(row['primary_path']).name}"
    return primary, warn


def _extract_from_external_font(font_path: Path, face_idx: int) -> dict[str, Any]:
    data = font_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    ctype = detect_container(data)
    if ctype == "corrupt":
        raise ValueError(f"Not a valid SFNT font: {font_path}")
    if ctype == "ttc":
        ttc = TTCollection(str(font_path))
        if face_idx >= len(ttc.fonts):
            raise ValueError(f"face_idx {face_idx} out of range (0..{len(ttc.fonts)-1})")
        res = inspect_single_face_from_tt(ttc.fonts[face_idx], str(font_path), face_idx, sha, ctype)
        for f in ttc.fonts:
            f.close()
        return res
    tt = TTFont(str(font_path), lazy=True)
    res = inspect_single_face_from_tt(tt, str(font_path), 0, sha, ctype)
    tt.close()
    return res


def _lookup_face_in_db(conn: sqlite3.Connection, target: str, face_idx: int = 0) -> dict[str, Any] | None:
    conn.row_factory = sqlite3.Row
    # Try exact path match in font_files
    tpath = Path(target).expanduser()
    if tpath.exists():
        row = conn.execute(
            "SELECT f.* FROM faces f JOIN font_files ff ON f.sha256 = ff.sha256 "
            "WHERE ff.path = ? AND f.face_idx = ?",
            (str(tpath.resolve()), face_idx),
        ).fetchone()
        if row:
            return dict(row)
    # Try face_uid
    row = conn.execute("SELECT * FROM faces WHERE face_uid = ?", (target,)).fetchone()
    if row:
        return dict(row)
    # Try alias_norm (prefer highest vi_count if multiple)
    row = conn.execute(
        "SELECT f.* FROM faces f JOIN family_aliases a ON f.face_uid = a.face_uid "
        "WHERE a.alias_norm = ? ORDER BY f.vi_count DESC, f.face_idx ASC LIMIT 1",
        (target.casefold(),),
    ).fetchone()
    if row:
        return dict(row)
    # Substring fallback on family_id1 or primary_path
    row = conn.execute(
        "SELECT * FROM faces WHERE LOWER(family_id1) LIKE ? OR LOWER(primary_path) LIKE ? "
        "ORDER BY vi_count DESC LIMIT 1",
        (f"%{target.lower()}%", f"%{target.lower()}%"),
    ).fetchone()
    return dict(row) if row else None


def _row_to_feat_vec(d: dict[str, Any]) -> np.ndarray | None:
    src = d.get("feats") if isinstance(d.get("feats"), dict) else d
    if src.get("stroke_ratio") is None:
        return None
    return np.array([float(src[k]) for k in FEATURE_NAMES], dtype=np.float32)


def _render_specimen_line(path_str: str, face_idx: int, text: str, font_size: int = 40) -> Image.Image:
    """Render single text specimen line with Pillow/FreeType+Raqm for fast contact sheets."""
    try:
        ft = ImageFont.truetype(path_str, font_size, index=face_idx)
        img = Image.new("RGB", (1100, int(font_size * 1.9)), (248, 249, 250))
        draw = ImageDraw.Draw(img)
        draw.text((16, int(font_size * 0.25)), text, fill=(18, 20, 24), font=ft)
        return img
    except Exception as exc:
        img = Image.new("RGB", (1100, int(font_size * 1.9)), (255, 240, 240))
        ImageDraw.Draw(img).text((16, 16), f"[Render Error: {exc}]", fill=(180, 0, 0))
        return img


def _render_libass_line(
    path_str: str,
    face_idx: int,
    family_name: str,
    text: str,
    font_size: int = 44,
    subfamily: str = "",
) -> tuple[Image.Image | None, dict[str, Any]]:
    """Render exact ASS line through libass.so.9 isolated to the target font file."""
    lib_path = C.util.find_library("ass")
    if not lib_path:
        return None, {"error": "libass unavailable"}
    a = C.CDLL(lib_path)

    class AssImage(C.Structure):
        pass

    AssImage._fields_ = [
        ("w", C.c_int), ("h", C.c_int), ("stride", C.c_int),
        ("bitmap", C.POINTER(C.c_ubyte)), ("color", C.c_uint32),
        ("x", C.c_int), ("y", C.c_int), ("next", C.POINTER(AssImage)),
    ]

    a.ass_library_init.restype = C.c_void_p
    a.ass_renderer_init.argtypes = [C.c_void_p]
    a.ass_renderer_init.restype = C.c_void_p
    a.ass_set_frame_size.argtypes = [C.c_void_p, C.c_int, C.c_int]
    a.ass_set_storage_size.argtypes = [C.c_void_p, C.c_int, C.c_int]
    a.ass_set_fonts.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int, C.c_char_p, C.c_int]
    a.ass_add_font.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int]
    a.ass_read_memory.argtypes = [C.c_void_p, C.c_char_p, C.c_size_t, C.c_char_p]
    a.ass_read_memory.restype = C.c_void_p
    a.ass_render_frame.argtypes = [C.c_void_p, C.c_void_p, C.c_longlong, C.POINTER(C.c_int)]
    a.ass_render_frame.restype = C.POINTER(AssImage)
    a.ass_free_track.argtypes = [C.c_void_p]
    a.ass_renderer_done.argtypes = [C.c_void_p]
    a.ass_library_done.argtypes = [C.c_void_p]

    MSG_CB = C.CFUNCTYPE(None, C.c_int, C.c_char_p, C.c_void_p, C.c_void_p)
    a.ass_set_message_cb.argtypes = [C.c_void_p, MSG_CB, C.c_void_p]

    libass_msgs: list[str] = []

    @MSG_CB
    def _on_msg(level, fmt, va_args, data_ptr):
        # Capture non-debug messages; note fmt may have printf placeholders
        if level <= 4 and fmt:
            libass_msgs.append(fmt.decode("utf-8", errors="replace"))

    w, h = 1100, max(90, int(font_size * 2.1))
    lib = a.ass_library_init()
    a.ass_set_message_cb(lib, _on_msg, None)
    data = Path(path_str).read_bytes()
    a.ass_add_font(lib, Path(path_str).name.encode("utf-8"), data, len(data))
    ren = a.ass_renderer_init(lib)
    a.ass_set_frame_size(ren, w, h)
    a.ass_set_storage_size(ren, w, h)
    # dfp=0 (ASS_FONTPROVIDER_NONE) isolates rendering strictly to the attached font memory!
    a.ass_set_fonts(ren, None, None, 0, None, 0)

    sub_low = (subfamily or "").lower()
    bold_flag = -1 if any(k in sub_low for k in ("bold", "heavy", "black", "demi", "semibold")) else 0
    italic_flag = -1 if any(k in sub_low for k in ("italic", "oblique", "slant")) else 0

    ass_txt = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Test,{family_name},{font_size},&H00141414,&H000000FF,&H00FFFFFF,&H00000000,{bold_flag},{italic_flag},0,0,100,100,0,0,1,1.5,0,4,16,16,8,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:05.00,Test,,0,0,0,,{text}
""".encode("utf-8")

    track = a.ass_read_memory(lib, ass_txt, len(ass_txt), None)
    changed = C.c_int()
    head = a.ass_render_frame(ren, track, 1000, C.byref(changed))

    canvas = np.ones((h, w, 3), dtype=np.float32) * 248.0
    min_x, max_x, min_y, max_y = w, 0, h, 0
    cnt = 0
    cur = head
    while cur:
        z = cur.contents
        left, top = max(z.x, 0), max(z.y, 0)
        right, bottom = min(z.x + z.w, w), min(z.y + z.h, h)
        if z.w > 0 and z.h > 0 and (z.color & 255) != 255:
            cnt += 1
            min_x = min(min_x, z.x)
            max_x = max(max_x, z.x + z.w)
            min_y = min(min_y, z.y)
            max_y = max(max_y, z.y + z.h)
            if left < right and top < bottom:
                bm = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
                alpha = bm[top - z.y:bottom - z.y, left - z.x:right - z.x].astype(np.float32) / 255.0
                alpha *= (255 - (z.color & 255)) / 255.0
                rgb = np.array([(z.color >> 24) & 255, (z.color >> 16) & 255, (z.color >> 8) & 255], dtype=np.float32)
                reg = canvas[top:bottom, left:right]
                canvas[top:bottom, left:right] = rgb * alpha[:, :, None] + reg * (1.0 - alpha[:, :, None])
        cur = z.next

    a.ass_free_track(track)
    a.ass_renderer_done(ren)
    a.ass_library_done(lib)

    missing_chars = _check_text_in_tt(path_str, face_idx, text)
    img = Image.fromarray(np.rint(np.clip(canvas, 0, 255)).astype(np.uint8))
    bbox = [min_x, min_y, max_x, max_y] if cnt > 0 else None
    return img, {
        "bitmap_count": cnt,
        "bbox": bbox,
        "rendered_width": (max_x - min_x) if cnt > 0 else 0,
        "rendered_height": (max_y - min_y) if cnt > 0 else 0,
        "clipped_top": bool(cnt > 0 and min_y < 0),
        "clipped_bottom": bool(cnt > 0 and max_y > h),
        "missing_text_chars": missing_chars,
        "ass_style_flags": {"Bold": bold_flag, "Italic": italic_flag},
    }


def _save_contact_sheet(
    out_path: Path,
    header_item: dict[str, Any] | None,
    candidates: list[dict[str, Any]],
    text: str,
    verify_libass: bool = False,
    header_image: Image.Image | None = None,
) -> list[dict[str, Any]]:
    """Build vertical comparison contact sheet with optional libass verification."""
    panels: list[Image.Image] = []
    libass_reports: list[dict[str, Any]] = []
    label_font = ImageFont.load_default()

    target_cap_scale = float(header_item.get("cap_scale") or 0.72) if header_item else 0.72
    if header_image is not None:
        hdr = Image.new("RGB", (1100, header_image.height + 36), (232, 238, 248))
        d = ImageDraw.Draw(hdr)
        d.text((12, 8), "SOURCE IMAGE PROBE", fill=(10, 40, 110), font=label_font)
        scale = min(1.0, 1076.0 / max(1, header_image.width))
        resized = header_image.resize((max(1, int(header_image.width * scale)), max(1, int(header_image.height * scale))))
        hdr.paste(resized, (12, 28))
        panels.append(hdr)
    elif header_item is not None:
        src_title = (
            f"SOURCE: {header_item['family_id1']} ({Path(header_item['primary_path']).name}#{header_item['face_idx']}) | "
            f"style={header_item['style_primary']} | vi={header_item['vi_count']}/134 | case={header_item['case_behavior']} | cap={target_cap_scale:.2f}x"
        )
        src_txt = text if header_item["vi_count"] == 134 else "AaBbCcDdEeGgHhOoRrSs 012345 — [No VI in source]"
        line_img = _render_specimen_line(header_item["primary_path"], header_item["face_idx"], src_txt, font_size=42)
        hdr = Image.new("RGB", (1100, line_img.height + 28), (232, 238, 248))
        ImageDraw.Draw(hdr).text((12, 6), src_title, fill=(10, 40, 110), font=label_font)
        hdr.paste(line_img, (0, 24))
        panels.append(hdr)

    for rank, cand in enumerate(candidates, 1):
        ass_fn = cand.get("recommended_ass_fn") or cand["family_id1"]
        cand_cap = float(cand.get("cap_scale") or target_cap_scale)
        scale_ratio = max(0.65, min(1.65, target_cap_scale / max(0.25, cand_cap))) if header_item else 1.0
        cand_fs = int(round(42 * scale_ratio))
        if verify_libass:
            line_img, lrep = _render_libass_line(
                cand["primary_path"],
                cand["face_idx"],
                ass_fn,
                text,
                font_size=cand_fs,
                subfamily=cand.get("subfamily_id2", ""),
            )
            if line_img is None:
                line_img = _render_specimen_line(cand["primary_path"], cand["face_idx"], text, font_size=cand_fs)
            lrep["face_uid"] = cand["face_uid"]
            lrep["family"] = ass_fn
            libass_reports.append(lrep)
        else:
            line_img = _render_specimen_line(cand["primary_path"], cand["face_idx"], text, font_size=cand_fs)

        bar_col = (240, 248, 242) if not cand.get("collision_warning") else (255, 245, 225)
        strip = Image.new("RGB", (1100, line_img.height + 30), bar_col)
        sim_tag = f" | dna={cand['dna_sim']:.2f}" if cand.get("dna_sim") is not None else ""
        info = (
            f"#{rank} dist={cand.get('distance', 0):.3f}{sim_tag} | scale={scale_ratio:.2f}x | \\fn{ass_fn} ({Path(cand['primary_path']).name}) | "
            f"{cand['style_primary']} [{cand['weight_bucket']}] | case={cand['case_behavior']}"
        )
        if cand.get("collision_warning"):
            info += " | [NAME COLLISION]"
        ImageDraw.Draw(strip).text((12, 6), info, fill=(20, 60, 30), font=label_font)
        strip.paste(line_img, (0, 26))
        panels.append(strip)

    total_h = sum(p.height + 4 for p in panels)
    sheet = Image.new("RGB", (1100, max(100, total_h)), (210, 214, 220))
    y = 0
    for p in panels:
        sheet.paste(p, (0, y))
        y += p.height + 4
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return libass_reports


def _attach_local_visual(rec: dict[str, Any]) -> dict[str, Any]:
    if not rec.get("visual_description"):
        vcls, vsub, vtags, vmoods, vdesc = _synth_visual_description(rec)
        rec["visual_class"] = vcls
        rec["visual_subclass"] = vsub
        rec["visual_tags_json"] = json.dumps(vtags, ensure_ascii=False)
        rec["visual_moods_json"] = json.dumps(vmoods, ensure_ascii=False)
        rec["visual_description"] = vdesc
        rec["visual_source"] = "local_synth"
    return rec


def cmd_inspect(args: argparse.Namespace) -> int:
    db_path = resolve_db_path(args.db)
    target_path = Path(args.target).expanduser()
    conn = sqlite3.connect(str(db_path)) if db_path.exists() else None

    rec = None
    if conn is not None:
        rec = _lookup_face_in_db(conn, args.target, args.face_idx)

    if rec is None and target_path.exists():
        rec = _attach_local_visual(_extract_from_external_font(target_path.resolve(), args.face_idx))
        rec["from_external_file"] = True
    elif rec is None:
        print(f"ERROR: font not found in DB or filesystem: {args.target}", file=sys.stderr)
        return 2

    # Check family collisions in DB across all nameID 1 and 16 aliases
    collisions = []
    if conn is not None:
        cmap = _collision_map(conn)
        names_dict = {}
        if isinstance(rec.get("all_names_json"), str):
            names_dict = json.loads(rec["all_names_json"])
        cand_nms = list(dict.fromkeys(
            list(filter(None, [rec.get("family_id1"), rec.get("typo_family_id16")]))
            + names_dict.get("1", [])
            + names_dict.get("16", [])
        ))
        for nm in cand_nms:
            peers = cmap.get(nm.casefold(), [])
            if len(peers) > 1:
                collisions.append({"family": nm, "faces": peers})
        conn.close()

    out = {k: v for k, v in rec.items() if k not in ("silhouette_blob", "aliases", "dna_emb_mixed", "dna_emb_upper", "dino_emb") and not isinstance(v, (bytes, bytearray))}
    out["has_dna_embedding"] = bool(rec.get("dna_emb_mixed"))
    out["has_dino_embedding"] = bool(rec.get("dino_emb"))
    for jkey, out_key in (
        ("style_tags_json", "style_tags"),
        ("all_names_json", "all_names"),
        ("panose_json", "panose"),
        ("anatomy_json", "anatomy"),
        ("use_case_roles_json", "use_case_roles"),
        ("punct_flags_json", "punct_flags"),
        ("visual_tags_json", "visual_tags"),
        ("visual_moods_json", "visual_moods"),
        ("visual_defining_json", "visual_defining"),
        ("dna_style_json", "dna_style"),
    ):
        if jkey in out and isinstance(out[jkey], str):
            out[out_key] = json.loads(out.pop(jkey))
    out["family_collisions"] = collisions
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_match_font(args: argparse.Namespace) -> int:
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    mu, sd = _load_stats(conn)

    # Resolve source font (external file takes precedence if exists, reusing DB visual fields if indexed)
    src_path = Path(args.source).expanduser()
    if src_path.exists():
        resolved = src_path.resolve()
        sha = hashlib.sha256(resolved.read_bytes()).hexdigest()
        db_row = conn.execute("SELECT * FROM faces WHERE face_uid = ?", (f"{sha}:{args.face_idx}",)).fetchone()
        if db_row is not None:
            src = dict(db_row)
        else:
            src = _attach_local_visual(_extract_from_external_font(resolved, args.face_idx))
    else:
        src = _lookup_face_in_db(conn, args.source, args.face_idx)
        if src is None:
            print(f"ERROR: source font not found: {args.source}", file=sys.stderr)
            return 2

    q_vec = _row_to_feat_vec(src)
    if q_vec is None or src.get("silhouette_blob") is None:
        print(f"ERROR: source font has no extractable Latin glyphs: {args.source}", file=sys.stderr)
        return 2
    q_norm = ((q_vec - mu) / sd) * FEATURE_WEIGHTS
    q_sil = np.frombuffer(src["silhouette_blob"], dtype=np.uint8).astype(np.float32)

    # If either source or target is all-caps, focus silhouette comparison on uppercase A E G H O R S (first 7 * 144 = 1008 dims)
    src_allcaps = src["case_behavior"] in ("all_caps", "small_caps", "upper_only")
    if src_allcaps:
        q_sil_cmp = q_sil[:7 * 144]
    else:
        q_sil_cmp = q_sil
    q_sil_norm = q_sil_cmp / max(1e-6, float(np.linalg.norm(q_sil_cmp)))

    # Fetch candidate pool
    where_clauses = ["stroke_ratio IS NOT NULL", "silhouette_blob IS NOT NULL", "case_behavior != 'symbol_or_nonlatin'"]
    params: list[Any] = []
    if args.vi_mode == "full":
        where_clauses.append("vi_count = 134 AND vi_fake_cmap = 0")
    elif args.vi_mode == "near_full":
        where_clauses.append("vi_count >= 125 AND vi_fake_cmap = 0")
    elif args.vi_mode == "text":
        where_clauses.append("vi_fake_cmap = 0")
    if not args.allow_allcaps and not src_allcaps:
        where_clauses.append("case_behavior IN ('mixed', 'small_caps')")
    if args.style:
        where_clauses.append("style_primary = ?")
        params.append(args.style)
    if args.nfd_safe:
        where_clauses.append("nfd_safe = 1")

    cols = ", ".join(FEATURE_NAMES)
    sql = (
        f"SELECT face_uid, sha256, face_idx, primary_path, family_id1, subfamily_id2, typo_family_id16, "
        f"vi_count, vi_status, vi_missing, nfd_safe, case_behavior, vi_clip_win, "
        f"style_primary, style_tags_json, weight_bucket, is_italic_measured, "
        f"anatomy_json, diacritic_quality, use_case_roles_json, cap_scale, avg_advance_em, punct_flags_json, summary_text, "
        f"cc_family_id, cc_family_name, visual_class, visual_subclass, visual_use, visual_tags_json, visual_moods_json, visual_description, visual_source, "
        f"dna_emb_mixed, dna_emb_upper, dna_cat, dino_emb, silhouette_blob, {cols} "
        f"FROM faces WHERE {' AND '.join(where_clauses)}"
    )
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if not rows:
        print("ERROR: no candidate fonts matched hard filters", file=sys.stderr)
        return 2

    # Apply any face_overrides
    overrides = {
        r["face_uid"]: dict(r)
        for r in conn.execute("SELECT face_uid, style_primary, style_tags_json FROM face_overrides").fetchall()
    }
    cmap = _collision_map(conn)
    local_cc_map: dict[int, list[dict[str, Any]]] = {}
    for row_cc in conn.execute(
        "SELECT cc_family_id, face_uid, family_id1, recommended_ass_fn FROM (SELECT cc_family_id, face_uid, family_id1, COALESCE(NULLIF(family_id1,''), typo_family_id16) AS recommended_ass_fn FROM faces WHERE cc_family_id IS NOT NULL AND vi_count=134 AND vi_fake_cmap=0)"
    ).fetchall():
        local_cc_map.setdefault(int(row_cc[0]), []).append({"face_uid": row_cc[1], "family": row_cc[2]})
    conn.close()

    remote_recs: list[dict[str, Any]] = []
    remote_fid_rank: dict[int, int] = {}
    remote_error: str | None = None
    if getattr(args, "remote", False):
        try:
            client, compact_fn = _load_typesetting_client()
            describe_q = src.get("visual_description") or ""
            if src.get("visual_source") in (None, "local_synth") and src.get("primary_path") and Path(src["primary_path"]).exists():
                try:
                    import tempfile
                    with tempfile.NamedTemporaryFile(suffix=".png") as tf:
                        im_probe = Image.new("RGB", (900, 140), (255, 255, 255))
                        ft_probe = ImageFont.truetype(str(src["primary_path"]), 84, index=int(src.get("face_idx") or 0))
                        ImageDraw.Draw(im_probe).text((24, 20), "HANOI COFFEE 1995", fill=(10, 10, 10), font=ft_probe)
                        im_probe.save(tf.name)
                        idr = client.identify_image(tf.name, k=3, script="latin")
                        if idr.get("families") and (idr["families"][0].get("family") or {}).get("id"):
                            det_top = client.get_family(idr["families"][0]["family"]["id"])
                            top_desc = (det_top.get("tags") or {}).get("description")
                            if top_desc:
                                describe_q = top_desc
                except Exception:
                    pass
            if describe_q:
                sr_web = client.search_families(describe=describe_q, lang="vie", limit=12)
                web_items = sr_web.get("items", [])
                fids_web = [int(it["id"]) for it in web_items if it.get("id")]
                dets_web = client.get_families_batch(fids_web, workers=8) if fids_web else {}
                for rank_i, it in enumerate(web_items, 1):
                    fid_w = int(it["id"])
                    remote_fid_rank[fid_w] = rank_i
                    det_w = dets_web.get(fid_w)
                    if det_w:
                        entry = compact_fn(det_w)
                        entry["rank"] = rank_i
                        entry["in_local_db"] = fid_w in local_cc_map
                        if fid_w in local_cc_map:
                            entry["local_faces"] = local_cc_map[fid_w][:3]
                        if rank_i <= 8:
                            entry["vi_block_check"] = client.check_vie_coverage(det_w)
                        remote_recs.append(entry)
        except Exception as exc:
            remote_error = f"{type(exc).__name__}: {exc}"

    F = np.array([[r[k] for k in FEATURE_NAMES] for r in rows], dtype=np.float32)
    Fn = ((F - mu) / sd) * FEATURE_WEIGHTS
    df = np.linalg.norm(Fn - q_norm, axis=1) / math.sqrt(float(np.sum(FEATURE_WEIGHTS ** 2)))

    sil_len = len(q_sil_cmp)
    S = np.array([np.frombuffer(r["silhouette_blob"], dtype=np.uint8)[:sil_len] for r in rows], dtype=np.float32)
    S_norm = S / np.maximum(1e-6, np.linalg.norm(S, axis=1, keepdims=True))
    ds = 1.0 - (S_norm @ q_sil_norm)

    v_dists = np.zeros(len(rows), dtype=np.float32)
    v_pens = np.zeros(len(rows), dtype=np.float32)
    r_boosts = np.zeros(len(rows), dtype=np.float32)
    for i, r in enumerate(rows):
        vd, vp = _visual_distance_and_penalty(src, r)
        v_dists[i] = vd
        v_pens[i] = vp
        cfid = r.get("cc_family_id")
        if cfid is not None and int(cfid) in remote_fid_rank:
            r_boosts[i] = 0.22 / float(min(4, remote_fid_rank[int(cfid)]))

    # Neural visual embeddings: FontDNA-V2 (256D) + DINOv2 (384D when available)
    dna_col = "dna_emb_upper" if src_allcaps else "dna_emb_mixed"
    q_dna = None
    if src.get(dna_col):
        v = np.frombuffer(src[dna_col], dtype=np.float16).astype(np.float32)
        nrm = float(np.linalg.norm(v))
        if nrm > 0.1:
            q_dna = v / nrm
    elif src.get("primary_path") and Path(src["primary_path"]).exists():
        q_dna, _, _ = _embed_font_dna(src["primary_path"], int(src.get("face_idx") or 0), upper=src_allcaps)

    q_dino = None
    if src.get("dino_emb"):
        v = np.frombuffer(src["dino_emb"], dtype=np.float16).astype(np.float32)
        nrm = float(np.linalg.norm(v))
        if nrm > 0.1:
            q_dino = v / nrm

    dna_sims = np.full(len(rows), np.nan, dtype=np.float32)
    dino_sims = np.full(len(rows), np.nan, dtype=np.float32)
    if q_dna is not None:
        valid_idx = [i for i, r in enumerate(rows) if r.get(dna_col)]
        if valid_idx:
            Ed = np.vstack([np.frombuffer(rows[i][dna_col], dtype=np.float16).astype(np.float32) for i in valid_idx])
            Ed = Ed / np.maximum(1e-6, np.linalg.norm(Ed, axis=1, keepdims=True))
            dna_sims[valid_idx] = Ed @ q_dna
    if q_dino is not None:
        valid_di = [i for i, r in enumerate(rows) if r.get("dino_emb")]
        if valid_di:
            Ei = np.vstack([np.frombuffer(rows[i]["dino_emb"], dtype=np.float16).astype(np.float32) for i in valid_di])
            Ei = Ei / np.maximum(1e-6, np.linalg.norm(Ei, axis=1, keepdims=True))
            dino_sims[valid_di] = Ei @ q_dino

    phys_idx = [FEATURE_NAMES.index(k) for k in PHYS_FEATURES]
    phys_dist = np.linalg.norm(Fn[:, phys_idx] - q_norm[phys_idx], axis=1) / math.sqrt(float(np.sum(FEATURE_WEIGHTS[phys_idx] ** 2)))

    use_neural = bool(q_dna is not None and np.isfinite(dna_sims).sum() >= max(10, len(rows) // 4))
    if use_neural:
        dna_d = np.where(np.isfinite(dna_sims), 1.0 - dna_sims, 0.55)
        if np.isfinite(dino_sims).sum() >= max(10, len(rows) // 4):
            dino_d = np.where(np.isfinite(dino_sims), 1.0 - dino_sims, dna_d)
            neural_d = 0.62 * dna_d + 0.38 * dino_d
        else:
            neural_d = dna_d
        dist = np.maximum(0.0, 0.62 * neural_d + 0.25 * phys_dist + 0.13 * v_dists + 0.60 * v_pens - r_boosts)
    else:
        # Fallback when ONNX embeddings not yet computed
        dist = np.maximum(0.0, 0.50 * df + 0.25 * (ds * 2.5) + 0.35 * v_dists + v_pens - r_boosts)

    # Strict --text char coverage check (with fallback only if < args.top complete fonts exist)
    order = np.argsort(dist)
    strict_missing = bool(args.text and args.vi_mode != "any" and not getattr(args, "allow_missing_chars", False))

    def _collect(allow_partial: bool) -> tuple[list[dict[str, Any]], list[tuple[np.ndarray, np.ndarray]]]:
        res_list: list[dict[str, Any]] = []
        seen_fs: set[tuple[str, str, str]] = set()
        sel_sils: list[tuple[np.ndarray, np.ndarray]] = []
        for idx in order:
            r = rows[int(idx)]
            if r["face_uid"] == src.get("face_uid") and args.exclude_self:
                continue
            if r["face_uid"] in overrides:
                ov = overrides[r["face_uid"]]
                if ov["style_primary"]:
                    r["style_primary"] = ov["style_primary"]
                if ov["style_tags_json"]:
                    r["style_tags_json"] = ov["style_tags_json"]
            missing_txt = _check_text_in_tt(r["primary_path"], r["face_idx"], args.text) if args.text else []
            if strict_missing and missing_txt and not allow_partial:
                continue
            dedup_key = ((r["family_id1"] or "").casefold(), r["weight_bucket"], r["case_behavior"])
            if dedup_key in seen_fs:
                continue
            seen_fs.add(dedup_key)

            cand_sil = S_norm[int(idx)]
            cand_fn = Fn[int(idx)]
            is_clone = False
            if not args.keep_clones:
                for prev_idx, (psil, pfn) in enumerate(sel_sils):
                    if float(cand_sil @ psil) > 0.992 and float(np.linalg.norm(cand_fn - pfn)) < 0.35:
                        res_list[prev_idx].setdefault("clone_aliases", []).append(r["family_id1"])
                        is_clone = True
                        break
            if is_clone:
                continue

            ass_fn, warn = _safe_ass_fn(r, cmap)
            sub_low = (r["subfamily_id2"] or "").lower()
            anat = json.loads(r["anatomy_json"]) if r.get("anatomy_json") else {}
            roles = json.loads(r["use_case_roles_json"]) if r.get("use_case_roles_json") else []
            pflags = json.loads(r["punct_flags_json"]) if r.get("punct_flags_json") else {}
            item = {
                "face_uid": r["face_uid"],
                "distance": round(float(dist[idx]), 4),
                "morph_dist": round(float(df[idx]), 4),
                "shape_dist": round(float(ds[idx]), 4),
                "visual_dist": round(float(v_dists[idx]), 4),
                "dna_sim": round(float(dna_sims[idx]), 4) if np.isfinite(dna_sims[idx]) else None,
                "dino_sim": round(float(dino_sims[idx]), 4) if np.isfinite(dino_sims[idx]) else None,
                "recommended_ass_fn": ass_fn,
                "recommended_ass_bold": -1 if any(k in sub_low for k in ("bold", "heavy", "black", "demi", "semibold")) else 0,
                "recommended_ass_italic": -1 if any(k in sub_low for k in ("italic", "oblique", "slant")) else 0,
                "collision_warning": warn,
                "family_id1": r["family_id1"],
                "subfamily_id2": r["subfamily_id2"],
                "primary_path": r["primary_path"],
                "face_idx": r["face_idx"],
                "style_primary": r["style_primary"],
                "style_tags": json.loads(r["style_tags_json"]),
                "weight_bucket": r["weight_bucket"],
                "slant_deg": r["slant_deg"],
                "anatomy": anat,
                "use_case_roles": roles,
                "cap_scale": r.get("cap_scale"),
                "avg_advance_em": r.get("avg_advance_em"),
                "diacritic_quality": r.get("diacritic_quality"),
                "punct_flags": pflags,
                "missing_text_chars": missing_txt,
                "visual_class": r.get("visual_class"),
                "visual_subclass": r.get("visual_subclass"),
                "visual_tags": json.loads(r["visual_tags_json"]) if r.get("visual_tags_json") else [],
                "visual_moods": json.loads(r["visual_moods_json"]) if r.get("visual_moods_json") else [],
                "visual_description": r.get("visual_description"),
                "visual_source": r.get("visual_source"),
                "summary_text": r.get("summary_text"),
                "vi_count": r["vi_count"],
                "nfd_safe": bool(r["nfd_safe"]),
                "case_behavior": r["case_behavior"],
                "gdi_clip_risk": bool(r["vi_clip_win"]),
            }
            res_list.append(item)
            sel_sils.append((cand_sil, cand_fn))
            if len(res_list) >= args.top:
                break
        return res_list, sel_sils

    results, _ = _collect(allow_partial=False)
    if len(results) < args.top and strict_missing:
        existing_uids = {it["face_uid"] for it in results}
        partial_list, _ = _collect(allow_partial=True)
        for it in partial_list:
            if it["face_uid"] not in existing_uids:
                results.append(it)
                if len(results) >= args.top:
                    break

    libass_reports = []
    if args.contact_sheet:
        libass_reports = _save_contact_sheet(
            Path(args.contact_sheet),
            src,
            results,
            args.text or DEFAULT_VI_PANGRAM,
            verify_libass=args.verify_libass,
        )

    top_dna = next((c["dna_sim"] for c in results if c.get("dna_sim") is not None), None)
    if top_dna is not None:
        match_quality = "high" if top_dna >= 0.85 else ("medium" if top_dna >= 0.75 else "low_recommend_remote")
    else:
        match_quality = "heuristic_only"

    out = {
        "match_quality": match_quality,
        "scoring_mode": "neural_dna_dino" if (use_neural and np.isfinite(dino_sims).sum() >= max(10, len(rows) // 4)) else ("neural_dna" if use_neural else "morph_visual"),
        "query_source": {
            "family_id1": src.get("family_id1"),
            "path": src.get("primary_path"),
            "vi_count": src.get("vi_count"),
            "style_primary": src.get("style_primary"),
            "weight_bucket": src.get("weight_bucket"),
            "case_behavior": src.get("case_behavior"),
            "panose_valid": bool(src.get("panose_valid")),
            "anatomy": json.loads(src["anatomy_json"]) if src.get("anatomy_json") else None,
            "cap_scale": src.get("cap_scale"),
            "visual_description": src.get("visual_description"),
            "visual_tags": json.loads(src["visual_tags_json"]) if src.get("visual_tags_json") else [],
            "visual_moods": json.loads(src["visual_moods_json"]) if src.get("visual_moods_json") else [],
            "summary_text": src.get("summary_text"),
        },
        "candidates": results,
        "contact_sheet": str(Path(args.contact_sheet).resolve()) if args.contact_sheet else None,
        "libass_verification": libass_reports if libass_reports else None,
    }
    if getattr(args, "remote", False):
        out["remote_vi_recommendations"] = remote_recs
        if remote_error:
            out["remote_error"] = remote_error
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    where = ["case_behavior != 'symbol_or_nonlatin'"]
    params: list[Any] = []
    if args.vi_only:
        where.append("vi_count = 134 AND vi_fake_cmap = 0")
    if args.no_allcaps:
        where.append("case_behavior IN ('mixed', 'small_caps')")
    if args.nfd_safe:
        where.append("nfd_safe = 1")
    if args.style:
        where.append("style_primary = ?")
        params.append(args.style)
    if args.weight:
        where.append("weight_bucket = ?")
        params.append(args.weight)
    if args.slant == "upright":
        where.append("is_italic_measured = 0")
    elif args.slant == "italic":
        where.append("is_italic_measured = 1")
    if args.min_roughness is not None:
        where.append("edge_roughness >= ?")
        params.append(args.min_roughness)
    if args.max_roughness is not None:
        where.append("edge_roughness <= ?")
        params.append(args.max_roughness)
    if args.tag:
        where.append("style_tags_json LIKE ?")
        params.append(f'%"{args.tag}"%')
    if args.a_story:
        where.append("anatomy_json LIKE ?")
        params.append(f'%"a_story": "{args.a_story}"%')
    if args.g_story:
        where.append("anatomy_json LIKE ?")
        params.append(f'%"g_story": "{args.g_story}"%')
    if args.role:
        where.append("use_case_roles_json LIKE ?")
        params.append(f'%"{args.role}"%')
    if args.require_em_dash:
        where.append("punct_flags_json LIKE '%\"em_dash\": true%'")
    if args.crisp_diacritics:
        where.append("diacritic_quality = 'crisp_separated'")
    if args.mood:
        where.append("visual_moods_json LIKE ?")
        params.append(f'%"{args.mood}"%')
    if args.cc_tag:
        where.append("visual_tags_json LIKE ?")
        params.append(f'%"{args.cc_tag}"%')
    if args.subclass:
        where.append("visual_subclass = ?")
        params.append(args.subclass)
    if args.query:
        q = f"%{args.query.lower()}%"
        where.append("(LOWER(family_id1) LIKE ? OR LOWER(primary_path) LIKE ? OR LOWER(style_tags_json) LIKE ? OR LOWER(COALESCE(visual_description, '')) LIKE ? OR LOWER(summary_text) LIKE ?)")
        params.extend([q, q, q, q, q])

    fts_scores: dict[str, float] = {}
    if args.vibe:
        tokens = [re.sub(r'[^a-zA-Z0-9_-]', '', w) for w in args.vibe.split()]
        tokens = [t for t in tokens if len(t) >= 2]
        if tokens:
            fts_q = " OR ".join(f'"{t}"' for t in tokens)
            for fuid, bm in conn.execute(
                "SELECT face_uid, bm25(faces_fts) FROM faces_fts WHERE faces_fts MATCH ? LIMIT 400",
                (fts_q,),
            ).fetchall():
                fts_scores[fuid] = float(bm)
            if fts_scores:
                placeholders = ",".join("?" for _ in fts_scores)
                where.append(f"face_uid IN ({placeholders})")
                params.extend(list(fts_scores.keys()))
            else:
                where.append("1=0")

    sql = (
        f"SELECT face_uid, primary_path, face_idx, family_id1, subfamily_id2, typo_family_id16, "
        f"vi_count, vi_status, nfd_safe, case_behavior, vi_clip_win, style_primary, style_tags_json, "
        f"weight_bucket, slant_deg, stroke_ratio, edge_roughness, speckle_holes, tip_roundness, serif_flare, "
        f"anatomy_json, diacritic_quality, use_case_roles_json, cap_scale, avg_advance_em, punct_flags_json, summary_text, "
        f"cc_family_id, cc_family_name, visual_class, visual_subclass, visual_use, visual_tags_json, visual_moods_json, visual_description, visual_source "
        f"FROM faces WHERE {' AND '.join(where)} ORDER BY vi_count DESC, nfd_safe DESC, family_id1 ASC LIMIT ?"
    )
    params.append(args.top * 4 if not fts_scores else 400)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if fts_scores:
        rows.sort(key=lambda r: fts_scores.get(r["face_uid"], 0.0))
    cmap = _collision_map(conn)
    conn.close()

    results = []
    seen = set()
    for r in rows:
        if args.text:
            missing = _check_text_in_tt(r["primary_path"], r["face_idx"], args.text)
            if missing:
                continue
        key = ((r["family_id1"] or "").casefold(), r["weight_bucket"])
        if key in seen:
            continue
        seen.add(key)
        ass_fn, warn = _safe_ass_fn(r, cmap)
        results.append({
            "face_uid": r["face_uid"],
            "recommended_ass_fn": ass_fn,
            "collision_warning": warn,
            "family_id1": r["family_id1"],
            "subfamily_id2": r["subfamily_id2"],
            "primary_path": r["primary_path"],
            "face_idx": r["face_idx"],
            "style_primary": r["style_primary"],
            "style_tags": json.loads(r["style_tags_json"]),
            "weight_bucket": r["weight_bucket"],
            "slant_deg": r["slant_deg"],
            "edge_roughness": r["edge_roughness"],
            "speckle_holes": r["speckle_holes"],
            "anatomy": json.loads(r["anatomy_json"]) if r.get("anatomy_json") else {},
            "use_case_roles": json.loads(r["use_case_roles_json"]) if r.get("use_case_roles_json") else [],
            "cap_scale": r.get("cap_scale"),
            "avg_advance_em": r.get("avg_advance_em"),
            "diacritic_quality": r.get("diacritic_quality"),
            "punct_flags": json.loads(r["punct_flags_json"]) if r.get("punct_flags_json") else {},
            "visual_class": r.get("visual_class"),
            "visual_subclass": r.get("visual_subclass"),
            "visual_tags": json.loads(r["visual_tags_json"]) if r.get("visual_tags_json") else [],
            "visual_moods": json.loads(r["visual_moods_json"]) if r.get("visual_moods_json") else [],
            "visual_description": r.get("visual_description"),
            "visual_source": r.get("visual_source"),
            "summary_text": r.get("summary_text"),
            "vi_count": r["vi_count"],
            "nfd_safe": bool(r["nfd_safe"]),
            "case_behavior": r["case_behavior"],
        })
        if len(results) >= args.top:
            break

    libass_reports = []
    if args.contact_sheet and results:
        libass_reports = _save_contact_sheet(
            Path(args.contact_sheet),
            None,
            results,
            args.text or DEFAULT_VI_PANGRAM,
            verify_libass=args.verify_libass,
        )

    print(json.dumps({
        "count": len(results),
        "results": results,
        "contact_sheet": str(Path(args.contact_sheet).resolve()) if args.contact_sheet else None,
        "libass_verification": libass_reports if libass_reports else None,
    }, ensure_ascii=False, indent=2))
    return 0


def _extract_image_probe_features(img_path: Path, invert: bool = False) -> tuple[dict[str, float], Image.Image]:
    """Extract scale-invariant morphology directly from a cropped sign/text image."""
    gray = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError(f"Cannot read image: {img_path}")
    # Auto-detect polarity from 2px border median vs interior
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    if invert or float(np.median(border)) < 127.0:
        # Light text on dark bg
        _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    else:
        _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # Find text connected components, drop tiny noise (< 8px) and full-frame artifacts
    num_cc, labels, stats, _ = cv2.connectedComponentsWithStats((bw > 127).astype(np.uint8), connectivity=8)
    valid_boxes = []
    ih, iw = bw.shape
    for lbl in range(1, num_cc):
        x, y, w, h, area = stats[lbl]
        if h >= 10 and w >= 3 and area >= 15 and not (w > iw * 0.95 and h > ih * 0.95):
            valid_boxes.append((x, y, w, h, lbl))

    if not valid_boxes:
        raise ValueError("No text components detected in image crop")

    # Estimate line cap height from upper quantile (p80) of component heights
    comp_hs = [b[3] for b in valid_boxes]
    cap_h = float(np.percentile(comp_hs, 80))

    # Group horizontally close fragments? No, measure per-component stroke/roughness/slant
    elem = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    stroke_samples = []
    comp_pads = []
    speckle_list = []
    slants = []
    densities = []
    pixel_list = []

    for x, y, w, h, lbl in valid_boxes:
        if h < max(10, cap_h * 0.45):
            continue
        sub = (labels[y:y + h, x:x + w] == lbl).astype(np.uint8)
        densities.append(float(sub.sum()) / float(w * h))
        pad = np.pad(sub, 2, mode="constant")
        dt = cv2.distanceTransform(pad, cv2.DIST_L2, 5)
        skel = np.zeros_like(pad)
        temp = pad.copy()
        for _ in range(35):
            er = cv2.erode(temp, elem)
            op = cv2.dilate(er, elem)
            skel = cv2.bitwise_or(skel, cv2.subtract(temp, op))
            temp = er
            if cv2.countNonZero(temp) == 0:
                break
        sv = dt[skel > 0]
        if len(sv) >= 4:
            stroke_samples.extend((2.0 * sv).tolist())

        inv_sub = (1 - pad).astype(np.uint8)
        nh, _, hstats, _ = cv2.connectedComponentsWithStats(inv_sub, connectivity=4)
        max_sp = max(4.0, 0.04 * h * w)
        speckle_list.append(float(sum(1 for l in range(2, nh) if hstats[l, cv2.CC_STAT_AREA] <= max_sp)))

        cnts, _ = cv2.findContours(pad * 255, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        comp_pads.append((pad, cnts))

        if h >= cap_h * 0.7:
            slants.append(_measure_slant(sub * 255))

        axis_steps = 0
        tot_steps = 0
        for c in cnts:
            pts = c[:, 0, :]
            if len(pts) > 12:
                diffs = pts[3:] - pts[:-3]
                tot_steps += len(diffs)
                axis_steps += int(np.sum((diffs[:, 0] == 0) | (diffs[:, 1] == 0)))
        if tot_steps > 15:
            pixel_list.append(axis_steps / tot_steps)

    stk_med = float(np.median(stroke_samples)) if stroke_samples else cap_h * 0.12
    blur_sigma = max(0.65, min(1.8, 0.30 * stk_med))
    roughness_list = []
    for pad, cnts in comp_pads:
        raw_p = sum(cv2.arcLength(c, True) for c in cnts)
        sm = (cv2.GaussianBlur(pad.astype(np.float32) * 255.0, (0, 0), blur_sigma) > 110).astype(np.uint8) * 255
        sm_cnts, _ = cv2.findContours(sm, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        sm_p = sum(cv2.arcLength(c, True) for c in sm_cnts)
        if sm_p > 10.0:
            roughness_list.append(min(5.0, raw_p / sm_p))

    stk_cv = (
        float((np.percentile(stroke_samples, 90) - np.percentile(stroke_samples, 10)) / max(1.0, stk_med))
        if len(stroke_samples) > 10
        else 0.4
    )
    widths = [b[2] for b in valid_boxes if b[3] >= cap_h * 0.65 and 0.25 * cap_h <= b[2] <= 1.6 * cap_h]
    w_rat = float(np.median(widths) / cap_h) if widths else 0.72

    feats = {
        "width_ratio": round(w_rat, 4),
        "stroke_ratio": round(stk_med / max(1.0, cap_h), 4),
        "stroke_cv": round(stk_cv, 4),
        "slant_deg": round(float(np.median(slants)) if slants else 0.0, 2),
        "edge_roughness": round(float(np.median(roughness_list)) if roughness_list else 1.0, 4),
        "speckle_holes": round(float(np.mean(speckle_list)) if speckle_list else 0.0, 3),
        "pixel_o_score": round(float(np.mean(pixel_list)) if pixel_list else 0.35, 4),
        "ink_density": round(float(np.mean(densities)) if densities else 0.35, 4),
    }
    return feats, Image.open(img_path).convert("RGB")


def _load_typesetting_client(password: str | None = None):
    try:
        from typesetting_fonts import TypesettingFontsClient, _compact_family_summary
    except ImportError:
        skill_scripts = Path(__file__).resolve().parent
        if str(skill_scripts) not in sys.path:
            sys.path.insert(0, str(skill_scripts))
        from typesetting_fonts import TypesettingFontsClient, _compact_family_summary
    return TypesettingFontsClient(password=password), _compact_family_summary


def cmd_match_image(args: argparse.Namespace) -> int:
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    mu, sd = _load_stats(conn)

    img_feats, src_img = _extract_image_probe_features(Path(args.image), invert=args.invert)
    img_keys = list(img_feats.keys())
    key_indices = [FEATURE_NAMES.index(k) for k in img_keys]

    remote_info: list[dict[str, Any]] = []
    remote_error: str | None = None
    remote_fid_rank: dict[int, int] = {}
    remote_tokens: set[str] = set()
    if getattr(args, "remote", False):
        try:
            client, compact_fn = _load_typesetting_client()
            res = client.identify_image(args.image, k=8, script="latin")
            fams = res.get("families") or []
            fids = [int(f["family"]["id"]) for f in fams if (f.get("family") or {}).get("id")]
            cached = {}
            if fids:
                ph = ",".join("?" for _ in fids)
                for fid_row, pl_json in conn.execute(
                    f"SELECT family_id, payload_json FROM cc_families_cache WHERE family_id IN ({ph})", fids
                ).fetchall():
                    cached[int(fid_row)] = json.loads(pl_json)
            to_fetch = [fid for fid in fids if fid not in cached]
            if to_fetch:
                cached.update(client.get_families_batch(to_fetch, workers=6))
            for f in fams:
                fam_id = (f.get("family") or {}).get("id")
                rank = int(f.get("rank") or len(remote_info) + 1)
                entry: dict[str, Any] = {
                    "rank": rank,
                    "score": f.get("score"),
                    "name": f.get("name"),
                    "family_id": fam_id,
                    "styles": [s.get("label") for s in (f.get("styles") or [])],
                }
                if fam_id:
                    remote_fid_rank[int(fam_id)] = rank
                    det = cached.get(int(fam_id))
                    if det:
                        prof = compact_fn(det)
                        entry["visual_profile"] = prof
                        if rank <= 3:
                            for tk in [prof.get("classification"), prof.get("subclass")] + (prof.get("tags") or []) + (prof.get("moods") or []):
                                if tk:
                                    remote_tokens.add(str(tk).casefold())
                remote_info.append(entry)
        except Exception as exc:
            remote_error = f"{type(exc).__name__}: {exc}"

    where = ["stroke_ratio IS NOT NULL", "vi_fake_cmap = 0", "case_behavior != 'symbol_or_nonlatin'"]
    params: list[Any] = []
    if args.vi_only:
        where.append("vi_count = 134")
    if args.no_allcaps:
        where.append("case_behavior IN ('mixed', 'small_caps')")
    if args.style:
        where.append("style_primary = ?")
        params.append(args.style)

    cols = ", ".join(img_keys)
    rows = [
        dict(r)
        for r in conn.execute(
            f"SELECT face_uid, primary_path, face_idx, family_id1, subfamily_id2, typo_family_id16, "
            f"vi_count, nfd_safe, case_behavior, style_primary, style_tags_json, weight_bucket, slant_deg, "
            f"anatomy_json, diacritic_quality, use_case_roles_json, cap_scale, avg_advance_em, punct_flags_json, summary_text, "
            f"cc_family_id, cc_family_name, visual_class, visual_subclass, visual_tags_json, visual_moods_json, visual_description, visual_source, dna_emb_mixed, dna_emb_upper, {cols} "
            f"FROM faces WHERE {' AND '.join(where)}",
            params,
        ).fetchall()
    ]
    cmap = _collision_map(conn)
    conn.close()

    q_vec = np.array([img_feats[k] for k in img_keys], dtype=np.float32)
    mu_sub = mu[key_indices]
    sd_sub = sd[key_indices]
    w_sub = FEATURE_WEIGHTS[key_indices]
    q_norm = ((q_vec - mu_sub) / sd_sub) * w_sub

    F = np.array([[r[k] for k in img_keys] for r in rows], dtype=np.float32)
    Fn = ((F - mu_sub) / sd_sub) * w_sub
    morph_dist = np.linalg.norm(Fn - q_norm, axis=1) / math.sqrt(float(np.sum(w_sub ** 2)))

    q_img_dna = _embed_image_dna(Path(args.image), invert=args.invert)
    dna_sims_img = np.full(len(rows), np.nan, dtype=np.float32)
    if q_img_dna is not None:
        for col_d in ("dna_emb_mixed", "dna_emb_upper"):
            v_idx = [i for i, r in enumerate(rows) if r.get(col_d)]
            if v_idx:
                Ed = np.vstack([np.frombuffer(rows[i][col_d], dtype=np.float16).astype(np.float32) for i in v_idx])
                Ed = Ed / np.maximum(1e-6, np.linalg.norm(Ed, axis=1, keepdims=True))
                sims_c = Ed @ q_img_dna
                for k_i, r_i in enumerate(v_idx):
                    if not np.isfinite(dna_sims_img[r_i]) or sims_c[k_i] > dna_sims_img[r_i]:
                        dna_sims_img[r_i] = sims_c[k_i]

    if q_img_dna is not None and np.isfinite(dna_sims_img).sum() >= max(10, len(rows) // 4):
        base_dist = (0.65 * np.where(np.isfinite(dna_sims_img), 1.0 - dna_sims_img, 0.6) + 0.35 * morph_dist).astype(np.float64)
    else:
        base_dist = morph_dist.astype(np.float64)

    if remote_fid_rank or remote_tokens:
        eff_dist = base_dist.copy()
        for i, r in enumerate(rows):
            bonus = 0.0
            cfid = r.get("cc_family_id")
            if cfid is not None and int(cfid) in remote_fid_rank:
                bonus += 0.45 / float(remote_fid_rank[int(cfid)])
            elif remote_tokens:
                vtags = json.loads(r["visual_tags_json"]) if r.get("visual_tags_json") else []
                vmoods = json.loads(r["visual_moods_json"]) if r.get("visual_moods_json") else []
                rtoks = {
                    str(tk).casefold()
                    for tk in [r.get("visual_class"), r.get("visual_subclass")] + vtags + vmoods
                    if tk
                }
                if rtoks:
                    jacc = len(remote_tokens & rtoks) / float(len(remote_tokens | rtoks))
                    bonus += 0.30 * jacc
            eff_dist[i] = max(0.0, eff_dist[i] - bonus)
        order = np.argsort(eff_dist)
    else:
        eff_dist = base_dist
        order = np.argsort(base_dist)

    results = []
    seen = set()
    for idx in order:
        r = rows[int(idx)]
        key = ((r["family_id1"] or "").casefold(), r["weight_bucket"])
        if key in seen:
            continue
        seen.add(key)
        ass_fn, warn = _safe_ass_fn(r, cmap)
        cfid = r.get("cc_family_id")
        results.append({
            "face_uid": r["face_uid"],
            "distance": round(float(eff_dist[idx]), 4),
            "morph_distance": round(float(morph_dist[idx]), 4),
            "dna_sim": round(float(dna_sims_img[idx]), 4) if np.isfinite(dna_sims_img[idx]) else None,
            "remote_family_hit": bool(cfid is not None and int(cfid) in remote_fid_rank),
            "recommended_ass_fn": ass_fn,
            "collision_warning": warn,
            "family_id1": r["family_id1"],
            "subfamily_id2": r["subfamily_id2"],
            "primary_path": r["primary_path"],
            "face_idx": r["face_idx"],
            "style_primary": r["style_primary"],
            "weight_bucket": r["weight_bucket"],
            "slant_deg": r["slant_deg"],
            "anatomy": json.loads(r["anatomy_json"]) if r.get("anatomy_json") else {},
            "use_case_roles": json.loads(r["use_case_roles_json"]) if r.get("use_case_roles_json") else [],
            "cap_scale": r.get("cap_scale"),
            "avg_advance_em": r.get("avg_advance_em"),
            "diacritic_quality": r.get("diacritic_quality"),
            "visual_class": r.get("visual_class"),
            "visual_subclass": r.get("visual_subclass"),
            "visual_tags": json.loads(r["visual_tags_json"]) if r.get("visual_tags_json") else [],
            "visual_moods": json.loads(r["visual_moods_json"]) if r.get("visual_moods_json") else [],
            "visual_description": r.get("visual_description"),
            "visual_source": r.get("visual_source"),
            "summary_text": r.get("summary_text"),
            "vi_count": r["vi_count"],
            "case_behavior": r["case_behavior"],
        })
        if len(results) >= args.top:
            break

    libass_reports = []
    if args.contact_sheet and results:
        libass_reports = _save_contact_sheet(
            Path(args.contact_sheet),
            None,
            results,
            args.text or DEFAULT_VI_PANGRAM,
            verify_libass=args.verify_libass,
            header_image=src_img,
        )

    out_payload: dict[str, Any] = {
        "measured_image_features": img_feats,
        "candidates": results,
        "contact_sheet": str(Path(args.contact_sheet).resolve()) if args.contact_sheet else None,
        "libass_verification": libass_reports if libass_reports else None,
    }
    if getattr(args, "remote", False):
        out_payload["remote_identification"] = remote_info
        if remote_error:
            out_payload["remote_error"] = remote_error
    print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    total_files = conn.execute("SELECT COUNT(*) FROM font_files").fetchone()[0]
    err_files = conn.execute("SELECT COUNT(*) FROM font_files WHERE parse_error IS NOT NULL").fetchone()[0]
    total_faces = conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
    vi_counts = dict(conn.execute("SELECT vi_status, COUNT(*) FROM faces GROUP BY vi_status").fetchall())
    vi_fake = conn.execute("SELECT COUNT(*) FROM faces WHERE vi_fake_cmap = 1").fetchone()[0]
    nfd_safe = conn.execute("SELECT COUNT(*) FROM faces WHERE nfd_safe = 1").fetchone()[0]
    gpos_mark = conn.execute("SELECT COUNT(*) FROM faces WHERE has_gpos_mark = 1").fetchone()[0]
    pan_bad = conn.execute("SELECT COUNT(*) FROM faces WHERE panose_valid = 0").fetchone()[0]
    clip_risk = conn.execute("SELECT COUNT(*) FROM faces WHERE vi_status='full' AND vi_clip_win = 1").fetchone()[0]
    cases = dict(conn.execute("SELECT case_behavior, COUNT(*) FROM faces GROUP BY case_behavior").fetchall())
    styles = dict(conn.execute("SELECT style_primary, COUNT(*) FROM faces GROUP BY style_primary ORDER BY COUNT(*) DESC").fetchall())
    cmap = _collision_map(conn)
    mixed_collisions = sum(
        1 for peers in cmap.values()
        if any(p["vi_count"] == 134 for p in peers) and any(p["vi_count"] < 134 for p in peers)
    )
    vs_counter: Counter[str] = Counter()
    for src_val, cnt in conn.execute(
        "SELECT COALESCE(visual_source, 'missing'), COUNT(*) FROM faces GROUP BY COALESCE(visual_source, 'missing')"
    ).fetchall():
        key = "visual_twin" if str(src_val).startswith("visual_twin:") else str(src_val)
        vs_counter[key] += int(cnt)
    try:
        fts_cnt = conn.execute("SELECT COUNT(*) FROM faces_fts").fetchone()[0]
    except sqlite3.OperationalError:
        fts_cnt = 0
    try:
        cc_cached = conn.execute("SELECT COUNT(*) FROM cc_families_cache").fetchone()[0]
    except sqlite3.OperationalError:
        cc_cached = 0
    try:
        dna_cnt = conn.execute("SELECT COUNT(*) FROM faces WHERE dna_emb_mixed IS NOT NULL").fetchone()[0]
        dino_cnt = conn.execute("SELECT COUNT(*) FROM faces WHERE dino_emb IS NOT NULL").fetchone()[0]
    except sqlite3.OperationalError:
        dna_cnt, dino_cnt = 0, 0
    conn.close()
    print(json.dumps({
        "db": str(db_path),
        "total_files": total_files,
        "files_with_parse_errors": err_files,
        "total_unique_faces": total_faces,
        "vi_status": vi_counts,
        "vi_fake_cmap_detected": vi_fake,
        "nfd_safe_faces": nfd_safe,
        "has_gpos_mark": gpos_mark,
        "panose_garbage_or_default": pan_bad,
        "vi_full_gdi_clip_risk": clip_risk,
        "case_behavior": cases,
        "style_distribution": styles,
        "mixed_vi_nonvi_family_collisions": mixed_collisions,
        "visual_sources": dict(vs_counter),
        "fts_indexed_faces": fts_cnt,
        "cc_families_cached": cc_cached,
        "dna_embedded_faces": dna_cnt,
        "dino_embedded_faces": dino_cnt,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_label(args: argparse.Namespace) -> int:
    db_path = resolve_db_path(args.db)
    conn = sqlite3.connect(str(db_path))
    row = _lookup_face_in_db(conn, args.target, args.face_idx)
    if not row:
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2
    if args.style not in STYLE_VOCAB:
        print(f"ERROR: style must be one of {STYLE_VOCAB}", file=sys.stderr)
        return 2
    tags = args.tags.split(",") if args.tags else json.loads(row["style_tags_json"])
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn.execute(
        "INSERT OR REPLACE INTO face_overrides (face_uid, style_primary, style_tags_json, notes, source, updated_at) VALUES (?,?,?,?,?,?)",
        (row["face_uid"], args.style, json.dumps(tags, ensure_ascii=False), args.notes or "", "vlm_or_human", now),
    )
    conn.execute(
        "UPDATE faces SET style_primary = ?, style_tags_json = ? WHERE face_uid = ?",
        (args.style, json.dumps(tags, ensure_ascii=False), row["face_uid"]),
    )
    conn.commit()
    conn.close()
    print(json.dumps({"face_uid": row["face_uid"], "family": row["family_id1"], "style_primary": args.style, "tags": tags}, ensure_ascii=False))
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


def main(argv=None) -> int:
    aio = _load_agent_io()
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    p_idx = sub.add_parser("index", help="Index or incrementally update font database")
    p_idx.add_argument("--font-dir", action="append", help="Font directory (default: ~/.local/share/fonts)")
    p_idx.add_argument("--include-system", action="store_true", help="Also scan /usr/share/fonts")
    p_idx.add_argument("--db", help="SQLite DB output path")
    p_idx.add_argument("--workers", type=int, default=4)
    p_idx.add_argument("--rebuild", action="store_true", help="Rebuild DB from scratch (preserves manual overrides)")

    p_ins = sub.add_parser("inspect", help="Inspect technical + morphological profile of any font")
    p_ins.add_argument("target", help="Font file path, face_uid, or family name")
    p_ins.add_argument("--face-idx", type=int, default=0)
    p_ins.add_argument("--db")

    p_mf = sub.add_parser("match-font", help="Find closest Vietnamese fonts matching a source font file or family")
    p_mf.add_argument("source", help="Source .ttf/.otf/.ttc path or family name")
    p_mf.add_argument("--face-idx", type=int, default=0)
    p_mf.add_argument("--vi-mode", choices=["full", "near_full", "text", "any"], default="full")
    p_mf.add_argument("--text", help="Target Vietnamese text for specimen rendering and --vi-mode text checks")
    p_mf.add_argument("--allow-allcaps", action="store_true")
    p_mf.add_argument("--allow-missing-chars", action="store_true", help="Include fonts missing punctuation in --text")
    p_mf.add_argument("--include-self", action="store_false", dest="exclude_self", default=True)
    p_mf.add_argument("--keep-clones", action="store_true", help="Keep renamed Vietnamese clones with identical outlines")
    p_mf.add_argument("--style", choices=STYLE_VOCAB)
    p_mf.add_argument("--nfd-safe", action="store_true")
    p_mf.add_argument("--remote", action="store_true", help="Also query fonts.typesetting.cc for lang=vie semantic/visual recommendations")
    p_mf.add_argument("--top", type=int, default=12)
    p_mf.add_argument("--contact-sheet", help="Output PNG path for side-by-side visual comparison")
    p_mf.add_argument("--verify-libass", action="store_true", help="Render candidates on contact sheet using libass.so.9")
    p_mf.add_argument("--db")

    p_sr = sub.add_parser("search", help="Search fonts by style, attributes, and technical constraints")
    p_sr.add_argument("--style", choices=STYLE_VOCAB)
    p_sr.add_argument("--tag")
    p_sr.add_argument("--a-story", choices=["single", "double", "caps_only"])
    p_sr.add_argument("--g-story", choices=["single_descender", "double_loop", "open_hook", "caps_only"])
    p_sr.add_argument("--role", help="Filter by use-case role (e.g. dialogue_body, cute_rounded_title, comic_sfx)")
    p_sr.add_argument("--require-em-dash", action="store_true", help="Only fonts containing U+2014 em-dash")
    p_sr.add_argument("--crisp-diacritics", action="store_true", help="Only fonts with separated stacked Vietnamese marks")
    p_sr.add_argument("--weight", choices=["thin", "light", "regular", "semibold", "bold", "heavy"])
    p_sr.add_argument("--slant", choices=["upright", "italic", "any"], default="any")
    p_sr.add_argument("--vi-only", action="store_true", default=True)
    p_sr.add_argument("--include-non-vi", action="store_false", dest="vi_only")
    p_sr.add_argument("--no-allcaps", action="store_true")
    p_sr.add_argument("--nfd-safe", action="store_true")
    p_sr.add_argument("--min-roughness", type=float)
    p_sr.add_argument("--max-roughness", type=float)
    p_sr.add_argument("--vibe", help="Free-text FTS5 visual vibe/description query (e.g. 'playful bubbly bold')")
    p_sr.add_argument("--mood", help="Filter by visual mood (e.g. friendly, bold, playful, warm)")
    p_sr.add_argument("--cc-tag", dest="cc_tag", help="Filter by visual tag (e.g. brush, rounded, monoline, geometric)")
    p_sr.add_argument("--subclass", help="Filter by typographic subclass (e.g. grotesk, geometric, humanist)")
    p_sr.add_argument("--query", help="Substring match on family/path/tags/description")
    p_sr.add_argument("--text", help="Verify exact char coverage and render on contact sheet")
    p_sr.add_argument("--top", type=int, default=20)
    p_sr.add_argument("--contact-sheet")
    p_sr.add_argument("--verify-libass", action="store_true")
    p_sr.add_argument("--db")

    p_mi = sub.add_parser("match-image", help="Find Vietnamese fonts matching a cropped sign/text image")
    p_mi.add_argument("image", help="Cropped image of source sign/text")
    p_mi.add_argument("--invert", action="store_true", help="Force light-text-on-dark polarity")
    p_mi.add_argument("--vi-only", action="store_true", default=True)
    p_mi.add_argument("--include-non-vi", action="store_false", dest="vi_only")
    p_mi.add_argument("--no-allcaps", action="store_true")
    p_mi.add_argument("--style", choices=STYLE_VOCAB)
    p_mi.add_argument("--remote", action="store_true", help="Also query fonts.typesetting.cc visual identifier")
    p_mi.add_argument("--text", help="Target Vietnamese text for specimen rendering")
    p_mi.add_argument("--top", type=int, default=12)
    p_mi.add_argument("--contact-sheet")
    p_mi.add_argument("--verify-libass", action="store_true")
    p_mi.add_argument("--db")

    p_enr = sub.add_parser("enrich-cc", help="Enrich local DB with visual descriptions/tags from fonts.typesetting.cc")
    p_enr.add_argument("--password", help="Site password (defaults to saved config or SansSerifSloth)")
    p_enr.add_argument("--workers", type=int, default=12)
    p_enr.add_argument("--max-name-queries", type=int, default=250)
    p_enr.add_argument("--skip-name-lookup", action="store_true")
    p_enr.add_argument("--db")

    p_exp = sub.add_parser("export-specimens", help="Export compact specimen PNG zip for Colab GPU embedding")
    p_exp.add_argument("--out", required=True, help="Output zip path")
    p_exp.add_argument("--vi-only", action="store_true")
    p_exp.add_argument("--force", action="store_true")
    p_exp.add_argument("--db")

    p_imp = sub.add_parser("import-embeddings", help="Import FontDNA-V2 & DINOv2 .npz embeddings into SQLite")
    p_imp.add_argument("npz", help="Path to embeddings.npz from Colab GPU")
    p_imp.add_argument("--db")

    p_dna = sub.add_parser("embed-dna", help="Incrementally compute FontDNA-V2 embeddings locally on CPU")
    p_dna.add_argument("--model", help="Path to glyphdna.onnx")
    p_dna.add_argument("--download-model", action="store_true", help="Lazy-download glyphdna.onnx into local cache via models/fontdna-v2/manifest.json")
    p_dna.add_argument("--threads", type=int, default=2)
    p_dna.add_argument("--vi-only", action="store_true")
    p_dna.add_argument("--db")

    p_st = sub.add_parser("stats", help="Show database health and collection statistics")
    p_st.add_argument("--db")

    p_lb = sub.add_parser("label", help="Override style classification for a font face (persists across rebuilds)")
    p_lb.add_argument("target", help="face_uid, path, or family name")
    p_lb.add_argument("style", choices=STYLE_VOCAB)
    p_lb.add_argument("--tags", help="Comma-separated style tags")
    p_lb.add_argument("--notes")
    p_lb.add_argument("--face-idx", type=int, default=0)
    p_lb.add_argument("--db")

    aio.add_agent_flags(p)
    schema_rc = aio.maybe_emit_schema(
        argv,
        "font_db.py",
        p,
        examples={
            None: "python3 scripts/font_db.py stats --compact",
            "inspect": "python3 scripts/font_db.py inspect /path/to/font.ttf --compact",
            "match-font": "python3 scripts/font_db.py match-font /path/to/orig.ttf --text 'Đêm Hè' --compact",
            "search": "python3 scripts/font_db.py search --vibe 'playful rounded' --no-allcaps --compact",
            "match-image": "python3 scripts/font_db.py match-image sign_crop.png --text 'Đêm Hè' --compact",
            "embed-dna": "python3 scripts/font_db.py embed-dna --download-model --compact",
            "stats": "python3 scripts/font_db.py stats --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = p.parse_args(argv)
    dispatch = {
        "index": cmd_index,
        "inspect": cmd_inspect,
        "match-font": cmd_match_font,
        "search": cmd_search,
        "match-image": cmd_match_image,
        "enrich-cc": cmd_enrich_cc,
        "export-specimens": cmd_export_specimens,
        "import-embeddings": cmd_import_embeddings,
        "embed-dna": cmd_embed_dna,
        "stats": cmd_stats,
        "label": cmd_label,
    }
    return int(aio.run_with_compact_stdout(lambda: dispatch[args.cmd](args), compact=args.compact) or 0)


if __name__ == "__main__":
    sys.exit(main())
