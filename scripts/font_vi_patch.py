#!/usr/bin/env python3
"""Production Vietnamese Font Localization & Interactive Refinement CLI for ASS Studio.

M7 Adaptive Multi-Profile & Configurable Pipeline:
- Supports TTF (glyf) + OTF (non-CID CFF), .ttc face extraction, and multi-axis fvar instancing
- Auto-detects 10 typographic archetypes via analyze_font_profile(tt, metrics) + `auto` meta-profile
- Locks OS/2.usWinAscent/Descent + hhea byte-for-byte for 0px libass baseline/fs parity
- Exact boolean union/difference (weld_union / hollow_mark / exclude via FontForge) with strict CW/CCW invariants
- Tier 0 (local/web) -> Tier 1 (native harvest) -> Tier 2 (blind FontDNA-V2 donor) -> Tier 3 (SVG/p1)
- Declarative recipe.json + `--profile` / `--set` / `tweak` loop for interactive refinement
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

# Auto-reexec into project .venv if onnxruntime / cv2 / fontTools are missing in current python
def _ensure_venv() -> None:
    if os.environ.get("VI_PATCH_NO_REEXEC") == "1":
        return
    try:
        import cv2  # noqa: F401
        import fontTools  # noqa: F401
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
        return
    except ImportError:
        pass
    here = Path(__file__).resolve().parent
    env_db = os.environ.get("ASS_STUDIO_FONT_DB_DIR")
    cands = [
        here.parent / ".venv/bin/python",
        here / ".venv/bin/python",
        Path.home() / ".local/share/ass-studio/.venv/bin/python",
    ]
    if env_db:
        cands.append(Path(env_db) / ".venv/bin/python")
    for cand in cands:
        if cand.exists() and Path(sys.executable).resolve() != cand.resolve():
            os.environ["VI_PATCH_NO_REEXEC"] = "1"
            os.execv(str(cand), [str(cand), *sys.argv])


_ensure_venv()

import cv2
import numpy as np
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPointPen
from fontTools.pens.pointPen import AbstractPointPen, PointToSegmentPen, ReverseContourPointPen, SegmentToPointPen
from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.recordingPen import DecomposingRecordingPointPen, RecordingPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPointPen
from fontTools.ttLib import TTCollection, TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph
from PIL import Image, ImageDraw, ImageFont

# Locate sibling font_db.py and font_vi_ff_ops.py
_HERE = Path(__file__).resolve().parent
_ENV_DB = os.environ.get("ASS_STUDIO_FONT_DB_DIR")
_SEARCH_DIRS = [_HERE, _HERE.parent] + ([Path(_ENV_DB)] if _ENV_DB else [])
for _p in _SEARCH_DIRS:
    if (_p / "font_db.py").exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
        break

import font_db  # noqa: E402

FF_OPS_SCRIPT = next(
    (
        str(_p / "font_vi_ff_ops.py")
        for _p in _SEARCH_DIRS
        if (_p / "font_vi_ff_ops.py").exists()
    ),
    str(_HERE / "font_vi_ff_ops.py"),
)
SYS_PYTHON = "/usr/bin/python3"

# ==============================================================================
# Vietnamese Tables & Recipe Schema
# ==============================================================================

VI_DECOMP: dict[str, tuple[str, list[str]]] = {
    "Đ": ("D", ["dcroat"]),
    "đ": ("d", ["dcroat"]),
    "À": ("A", ["grave"]), "Á": ("A", ["acute"]), "Ả": ("A", ["hookabove"]), "Ã": ("A", ["tilde"]), "Ạ": ("A", ["dotbelow"]),
    "à": ("a", ["grave"]), "á": ("a", ["acute"]), "ả": ("a", ["hookabove"]), "ã": ("a", ["tilde"]), "ạ": ("a", ["dotbelow"]),
    "Â": ("A", ["circumflex"]),
    "Ầ": ("A", ["circumflex", "grave"]), "Ấ": ("A", ["circumflex", "acute"]), "Ẩ": ("A", ["circumflex", "hookabove"]),
    "Ẫ": ("A", ["circumflex", "tilde"]), "Ậ": ("A", ["circumflex", "dotbelow"]),
    "â": ("a", ["circumflex"]),
    "ầ": ("a", ["circumflex", "grave"]), "ấ": ("a", ["circumflex", "acute"]), "ẩ": ("a", ["circumflex", "hookabove"]),
    "ẫ": ("a", ["circumflex", "tilde"]), "ậ": ("a", ["circumflex", "dotbelow"]),
    "Ă": ("A", ["breve"]),
    "Ằ": ("A", ["breve", "grave"]), "Ắ": ("A", ["breve", "acute"]), "Ẳ": ("A", ["breve", "hookabove"]),
    "Ẵ": ("A", ["breve", "tilde"]), "Ặ": ("A", ["breve", "dotbelow"]),
    "ă": ("a", ["breve"]),
    "ằ": ("a", ["breve", "grave"]), "ắ": ("a", ["breve", "acute"]), "ẳ": ("a", ["breve", "hookabove"]),
    "ẵ": ("a", ["breve", "tilde"]), "ặ": ("a", ["breve", "dotbelow"]),
    "È": ("E", ["grave"]), "É": ("E", ["acute"]), "Ẻ": ("E", ["hookabove"]), "Ẽ": ("E", ["tilde"]), "Ẹ": ("E", ["dotbelow"]),
    "è": ("e", ["grave"]), "é": ("e", ["acute"]), "ẻ": ("e", ["hookabove"]), "ẽ": ("e", ["tilde"]), "ẹ": ("e", ["dotbelow"]),
    "Ê": ("E", ["circumflex"]),
    "Ề": ("E", ["circumflex", "grave"]), "Ế": ("E", ["circumflex", "acute"]), "Ể": ("E", ["circumflex", "hookabove"]),
    "Ễ": ("E", ["circumflex", "tilde"]), "Ệ": ("E", ["circumflex", "dotbelow"]),
    "ê": ("e", ["circumflex"]),
    "ề": ("e", ["circumflex", "grave"]), "ế": ("e", ["circumflex", "acute"]), "ể": ("e", ["circumflex", "hookabove"]),
    "ễ": ("e", ["circumflex", "tilde"]), "ệ": ("e", ["circumflex", "dotbelow"]),
    "Ì": ("I", ["grave"]), "Í": ("I", ["acute"]), "Ỉ": ("I", ["hookabove"]), "Ĩ": ("I", ["tilde"]), "Ị": ("I", ["dotbelow"]),
    "ì": ("i", ["grave"]), "í": ("i", ["acute"]), "ỉ": ("i", ["hookabove"]), "ĩ": ("i", ["tilde"]), "ị": ("i", ["dotbelow"]),
    "Ò": ("O", ["grave"]), "Ó": ("O", ["acute"]), "Ỏ": ("O", ["hookabove"]), "Õ": ("O", ["tilde"]), "Ọ": ("O", ["dotbelow"]),
    "ò": ("o", ["grave"]), "ó": ("o", ["acute"]), "ỏ": ("o", ["hookabove"]), "õ": ("o", ["tilde"]), "ọ": ("o", ["dotbelow"]),
    "Ô": ("O", ["circumflex"]),
    "Ồ": ("O", ["circumflex", "grave"]), "Ố": ("O", ["circumflex", "acute"]), "Ổ": ("O", ["circumflex", "hookabove"]),
    "Ỗ": ("O", ["circumflex", "tilde"]), "Ộ": ("O", ["circumflex", "dotbelow"]),
    "ô": ("o", ["circumflex"]),
    "ồ": ("o", ["circumflex", "grave"]), "ố": ("o", ["circumflex", "acute"]), "ổ": ("o", ["circumflex", "hookabove"]),
    "ỗ": ("o", ["circumflex", "tilde"]), "ộ": ("o", ["circumflex", "dotbelow"]),
    "Ơ": ("O", ["horn"]),
    "Ờ": ("O", ["horn", "grave"]), "Ớ": ("O", ["horn", "acute"]), "Ở": ("O", ["horn", "hookabove"]),
    "Ỡ": ("O", ["horn", "tilde"]), "Ợ": ("O", ["horn", "dotbelow"]),
    "ơ": ("o", ["horn"]),
    "ờ": ("o", ["horn", "grave"]), "ớ": ("o", ["horn", "acute"]), "ở": ("o", ["horn", "hookabove"]),
    "ỡ": ("o", ["horn", "tilde"]), "ợ": ("o", ["horn", "dotbelow"]),
    "Ù": ("U", ["grave"]), "Ú": ("U", ["acute"]), "Ủ": ("U", ["hookabove"]), "Ũ": ("U", ["tilde"]), "Ụ": ("U", ["dotbelow"]),
    "ù": ("u", ["grave"]), "ú": ("u", ["acute"]), "ủ": ("u", ["hookabove"]), "ũ": ("u", ["tilde"]), "ụ": ("u", ["dotbelow"]),
    "Ư": ("U", ["horn"]),
    "Ừ": ("U", ["horn", "grave"]), "Ứ": ("U", ["horn", "acute"]), "Ử": ("U", ["horn", "hookabove"]),
    "Ữ": ("U", ["horn", "tilde"]), "Ự": ("U", ["horn", "dotbelow"]),
    "ư": ("u", ["horn"]),
    "ừ": ("u", ["horn", "grave"]), "ứ": ("u", ["horn", "acute"]), "ử": ("u", ["horn", "hookabove"]),
    "ữ": ("u", ["horn", "tilde"]), "ự": ("u", ["horn", "dotbelow"]),
    "Ỳ": ("Y", ["grave"]), "Ý": ("Y", ["acute"]), "Ỷ": ("Y", ["hookabove"]), "Ỹ": ("Y", ["tilde"]), "Ỵ": ("Y", ["dotbelow"]),
    "ỳ": ("y", ["grave"]), "ý": ("y", ["acute"]), "ỷ": ("y", ["hookabove"]), "ỹ": ("y", ["tilde"]), "ỵ": ("y", ["dotbelow"]),
}

PRESTACKED_COMPOUNDS: dict[str, dict[tuple[str, str], tuple[str, str]]] = {
    "upper": {
        ("circumflex", "acute"): ("Ấ", "A"), ("circumflex", "grave"): ("Ầ", "A"),
        ("circumflex", "hookabove"): ("Ẩ", "A"), ("circumflex", "tilde"): ("Ẫ", "A"),
        ("breve", "acute"): ("Ắ", "A"), ("breve", "grave"): ("Ằ", "A"),
        ("breve", "hookabove"): ("Ẳ", "A"), ("breve", "tilde"): ("Ẵ", "A"),
    },
    "lower": {
        ("circumflex", "acute"): ("ấ", "a"), ("circumflex", "grave"): ("ầ", "a"),
        ("circumflex", "hookabove"): ("ẩ", "a"), ("circumflex", "tilde"): ("ẫ", "a"),
        ("breve", "acute"): ("ắ", "a"), ("breve", "grave"): ("ằ", "a"),
        ("breve", "hookabove"): ("ẳ", "a"), ("breve", "tilde"): ("ẵ", "a"),
    },
}

DEFAULT_QA_PHRASE = "HANOI 1995 — Đêm Hè Rực Rỡ: Quán Cà Phê Ổn Áp (Ậ Ằ Ề Ỗ Ự, ớ ừ ự, ì í ỉ ĩ ị)"
KEY_TOPOLOGY_GLYPHS = list("ÁẬẰỀỖỰĐđƠơƯướừựảỉị")


def expected_components(ch: str, src_i_comps: int = 2) -> int:
    if ch not in VI_DECOMP:
        return src_i_comps if ch == "i" else 1
    base, marks = VI_DECOMP[ch]
    cnt = src_i_comps if (base == "i" and "dotbelow" in marks) else 1
    for m in marks:
        if m not in ("dcroat", "horn"):
            cnt += 1
    return cnt


PROFILE_DEFAULTS: dict[str, Any] = {
    "description": "Balanced standard sans-serif defaults",
    "stack_layout": "vertical",            # vertical | compact_vertical | compact_side | compact_pixel
    "mark_scale_x": 1.0,
    "mark_scale_y": 1.0,
    "gap_base_mult": 1.0,
    "gap_stack_mult": 1.0,
    "horn_attach": "standard",             # standard | didone_ball | calligraphic_exit | tight_condensed | angular_chamfer | blackletter_nib | pixel_grid | hollow
    "horn_scale": 1.0,
    "horn_dx": 0.0,
    "horn_dy": 0.0,
    "dcroat_mode": "standard",             # standard | hairline_serif | condensed | heavy_slab | blackletter_diamond | pixel_grid | hollow
    "dcroat_max_cap_frac": 0.16,
    "dcroat_bar_thickness_mult": 1.0,
    "dcroat_y_frac": None,
    "hollow_mode": "none",                 # none | outline_match
    "hollow_shadow_dx": "auto",            # auto | float (3D extrusion shadow X offset)
    "hollow_shadow_dy": "auto",            # auto | float (3D extrusion shadow Y offset)
    "texture_mode": "none",                # none | erode_only | erode_and_speckle
    "donor_policy": "dna_best",            # dna_best | prefer_native_or_synth | pixel_synth
    "weight_match_mode": "standard",       # standard | hairline_true | didone_contrast | heavy_match | brush_bold
    "slant_follow": 1.0,
    "max_mark_slant_deg": 18.0,
    "min_stroke_floor": 0.038,             # fraction of cap_h
    "eth_verify": True,
    "pixel_grid_step": 0.0,                # 0.0 = auto-infer when pixel font
    "mark_style": "auto",                  # auto | smooth | angular_geometric | blackletter_nib | pixel_grid
    "disable_prestacked": False,
}

PROFILES: dict[str, dict[str, Any]] = {
    "auto": {
        "description": "Auto-detect font archetype via analyze_font_profile(tt, metrics)",
    },
    "standard_sans": {
        **PROFILE_DEFAULTS,
        "description": "Standard sans-serif / low-contrast humanist or geometric face",
    },
    "high_contrast_serif": {
        **PROFILE_DEFAULTS,
        "description": "High-contrast serif / Didone (hairline dcroat, ball horn, compact side stacking)",
        "stack_layout": "compact_side",
        "gap_base_mult": 0.90,
        "gap_stack_mult": 0.78,
        "horn_attach": "didone_ball",
        "horn_scale": 1.02,
        "dcroat_mode": "hairline_serif",
        "dcroat_bar_thickness_mult": 0.72,
        "weight_match_mode": "didone_contrast",
        "min_stroke_floor": 0.018,
    },
    "script_italic": {
        **PROFILE_DEFAULTS,
        "description": "Brush script / calligraphic / steep comic italic (high slant follow, exit-safe horn)",
        "stack_layout": "compact_side",
        "mark_scale_x": 1.0,
        "mark_scale_y": 0.95,
        "gap_base_mult": 0.92,
        "gap_stack_mult": 0.82,
        "horn_attach": "calligraphic_exit",
        "horn_scale": 0.92,
        "dcroat_y_frac": 0.62,
        "weight_match_mode": "brush_bold",
        "slant_follow": 1.0,
        "max_mark_slant_deg": 24.0,
    },
    "condensed_narrow": {
        **PROFILE_DEFAULTS,
        "description": "Ultra-condensed / tall narrow display (narrowed marks, compact side stacking)",
        "stack_layout": "compact_side",
        "mark_scale_x": 0.70,
        "mark_scale_y": 0.86,
        "gap_base_mult": 0.82,
        "gap_stack_mult": 0.68,
        "horn_attach": "tight_condensed",
        "horn_scale": 0.82,
        "dcroat_mode": "condensed",
        "disable_prestacked": True,
    },
    "wide_heavy_display": {
        **PROFILE_DEFAULTS,
        "description": "Ultra-wide / heavy black display (horizontally expanded marks, heavy slab dcroat)",
        "stack_layout": "compact_vertical",
        "mark_scale_x": 1.26,
        "mark_scale_y": 0.95,
        "gap_base_mult": 0.88,
        "gap_stack_mult": 0.76,
        "horn_attach": "angular_chamfer",
        "dcroat_mode": "heavy_slab",
        "dcroat_max_cap_frac": 0.26,
        "dcroat_bar_thickness_mult": 1.15,
        "weight_match_mode": "heavy_match",
        "disable_prestacked": True,
    },
    "hollow_outline": {
        **PROFILE_DEFAULTS,
        "description": "Hollow / outline / inline / 3D shadow display (hollow mark & bar cutouts)",
        "stack_layout": "compact_vertical",
        "gap_base_mult": 0.85,
        "gap_stack_mult": 0.76,
        "horn_attach": "hollow",
        "horn_scale": 0.95,
        "dcroat_mode": "hollow",
        "dcroat_max_cap_frac": 0.20,
        "hollow_mode": "outline_match",
        "hollow_shadow_dx": "auto",
        "hollow_shadow_dy": "auto",
        "donor_policy": "dna_best",
        "disable_prestacked": True,
    },
    "distressed_textured": {
        **PROFILE_DEFAULTS,
        "description": "Grunge / chalk / eroded display (interior speckle cutouts + edge erosion)",
        "stack_layout": "compact_side",
        "gap_base_mult": 0.84,
        "gap_stack_mult": 0.72,
        "texture_mode": "erode_and_speckle",
        "donor_policy": "dna_best",
        "slant_follow": 0.0,
        "disable_prestacked": False,
    },
    "allcaps_compact": {
        **PROFILE_DEFAULTS,
        "description": "All-caps / small-caps / low-headroom display (compact stacks, heavy bar match)",
        "stack_layout": "compact_side",
        "mark_scale_x": 0.95,
        "mark_scale_y": 0.86,
        "gap_base_mult": 0.82,
        "gap_stack_mult": 0.72,
        "horn_attach": "angular_chamfer",
        "horn_scale": 0.90,
        "dcroat_mode": "heavy_slab",
        "dcroat_max_cap_frac": 0.24,
        "weight_match_mode": "heavy_match",
        "disable_prestacked": True,
    },
    "hairline_light": {
        **PROFILE_DEFAULTS,
        "description": "Hairline / ultra-light geometric (low stroke floor, true thin-stem & dot match)",
        "stack_layout": "vertical",
        "horn_scale": 0.90,
        "dcroat_bar_thickness_mult": 0.85,
        "weight_match_mode": "hairline_true",
        "min_stroke_floor": 0.018,
    },
    "angular_pixel_display": {
        **PROFILE_DEFAULTS,
        "description": "Pixel / bitmap / sharp-angular blackletter display (grid-snapped or faceted nib marks)",
        "stack_layout": "compact_pixel",
        "gap_base_mult": 0.90,
        "gap_stack_mult": 0.80,
        "horn_attach": "pixel_grid",
        "horn_scale": 0.95,
        "dcroat_mode": "pixel_grid",
        "dcroat_max_cap_frac": 0.24,
        "donor_policy": "pixel_synth",
        "mark_style": "pixel_grid",
        "disable_prestacked": True,
    },
}

_MULTIPLIER_OVERRIDE_KEYS = {
    "mark_scale_x", "mark_scale_y", "gap_base_mult", "gap_stack_mult",
    "horn_scale", "dcroat_bar_thickness_mult",
}
_OFFSET_OVERRIDE_KEYS = {"horn_dx", "horn_dy"}
_PROFILE_ALIASES = {"horn_style": "horn_attach"}


def default_recipe() -> dict[str, Any]:
    return {
        "schema": "ass-studio.vi-patch-recipe.v1",
        "source_path": "",
        "face_idx": 0,
        "scope": "sign",
        "profile": "auto",
        "resolved_profile": "",
        "profile_overrides": {},
        "profile_params": {},
        "target_chars": "",
        "new_family_name": "",
        "global": {
            "donor_path": "",
            "donor_face_idx": 0,
            "mark_scale_x": 1.0,
            "mark_scale_y": 1.0,
            "mark_weight_delta": 0.0,
            "slant_override_deg": None,
            "gap_base_mult": 1.0,
            "gap_stack_mult": 1.0,
            "horn_scale": 1.0,
            "horn_dx": 0.0,
            "horn_dy": 0.0,
            "dcroat_bar_thickness_mult": 1.0,
            "dcroat_y_frac": None,
            "disable_prestacked": False,
            "chalk_texture": "auto",
        },
        "marks": {},
        "glyphs": {},
    }


def _apply_set_kv(rec: dict[str, Any], raw_kv: str) -> None:
    if "=" not in raw_kv:
        raise ValueError(f"Invalid --set {raw_kv!r}; expected key=value")
    kpath, raw_v = raw_kv.split("=", 1)
    kpath = kpath.strip()
    val = _parse_val(raw_v)
    if "." not in kpath:
        canon = _PROFILE_ALIASES.get(kpath, kpath)
        if canon == "profile":
            pname = str(val)
            if pname not in PROFILES:
                raise ValueError(f"Unknown profile {pname!r}; valid: {', '.join(PROFILES)}")
            rec["profile"] = pname
            return
        if canon in ("scope", "new_family_name"):
            rec[canon] = val
            return
        if canon in PROFILE_DEFAULTS:
            rec.setdefault("profile_overrides", {})[canon] = val
            return
        rec.setdefault("global", {})[canon] = val
        return

    keys = kpath.split(".")
    if keys[0] == "profile_overrides" and len(keys) == 2:
        keys[1] = _PROFILE_ALIASES.get(keys[1], keys[1])
    cur = rec
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = val


def resolve_profile_params(
    requested_profile: str,
    rec: dict[str, Any],
    analysis: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Resolve concrete profile name + effective tunable parameters from profile, auto-analysis, and overrides."""
    req = requested_profile or rec.get("profile") or "auto"
    if req not in PROFILES:
        raise ValueError(f"Unknown profile {req!r}; valid: {', '.join(PROFILES)}")
    if req == "auto":
        resolved = (analysis or {}).get("profile") or "standard_sans"
    else:
        resolved = req

    params = copy.deepcopy(PROFILES["standard_sans"])
    params.update(copy.deepcopy(PROFILES[resolved]))

    # Apply adaptive per-font tuning from analysis (only when concrete profile matches or auto)
    if analysis:
        if req == "auto" or resolved == analysis.get("profile"):
            for k, v in (analysis.get("adaptive_overrides") or {}).items():
                params[k] = v
        elif resolved == "angular_pixel_display" and analysis.get("is_blackletter"):
            for k, v in (analysis.get("adaptive_overrides") or {}).items():
                params[k] = v

    # Apply explicit profile_overrides (e.g. --set mark_scale_x=0.65 or --set stack_layout=compact_side)
    povr = rec.get("profile_overrides") or {}
    for k, v in povr.items():
        ck = _PROFILE_ALIASES.get(k, k)
        if ck in params:
            params[ck] = v

    # Apply legacy global.* keys cleanly for backwards compatibility
    gcfg = rec.get("global") or {}
    for k in _MULTIPLIER_OVERRIDE_KEYS:
        if k in gcfg and gcfg[k] is not None:
            params[k] = float(params[k]) * float(gcfg[k])
    for k in _OFFSET_OVERRIDE_KEYS:
        if k in gcfg and gcfg[k] is not None:
            params[k] = float(params[k]) + float(gcfg[k])
    if gcfg.get("dcroat_y_frac") is not None:
        params["dcroat_y_frac"] = float(gcfg["dcroat_y_frac"])
    if bool(gcfg.get("disable_prestacked", False)):
        params["disable_prestacked"] = True
    chalk = str(gcfg.get("chalk_texture") or "auto")
    if chalk == "on" and params["texture_mode"] == "none":
        params["texture_mode"] = "erode_and_speckle"
    elif chalk == "off":
        params["texture_mode"] = "none"
    for k, v in gcfg.items():
        ck = _PROFILE_ALIASES.get(k, k)
        if ck in params and ck not in _MULTIPLIER_OVERRIDE_KEYS and ck not in _OFFSET_OVERRIDE_KEYS and ck not in ("dcroat_y_frac", "disable_prestacked", "chalk_texture", "donor_path", "donor_face_idx", "mark_weight_delta", "slant_override_deg"):
            params[ck] = v

    params.pop("description", None)
    return resolved, params


# ==============================================================================
# SFNT / Container Preflight & Normalization (.ttc, fvar, CID-CFF, fsType)
# ==============================================================================

def _libass_family_name(tt: TTFont, fallback: str = "") -> str:
    """Resolve family name preferring Windows platformID=3 nameID=1 (which libass/fontconfig match)."""
    if "name" not in tt:
        return fallback
    for rec in tt["name"].names:
        if rec.nameID == 1 and rec.platformID == 3:
            try:
                s = rec.toUnicode()
                if s:
                    return s
            except Exception:
                pass
    return tt["name"].getDebugName(1) or tt["name"].getDebugName(16) or fallback


def _inspect_sfnt_flags(font_path: str, face_idx: int) -> dict[str, Any]:
    raw = Path(font_path).read_bytes()
    ctype = font_db.detect_container(raw)
    if ctype == "corrupt":
        return {"container_type": "corrupt", "error": "Corrupt SFNT magic bytes"}
    tt = TTFont(font_path, fontNumber=face_idx, recalcBBoxes=False)
    is_cff = "CFF " in tt and "glyf" not in tt
    is_cid = False
    if is_cff:
        top_raw = tt["CFF "].cff.topDictIndex[0].rawDict
        is_cid = "ROS" in top_raw
    fvar_axes = []
    if "fvar" in tt:
        fvar_axes = [{"tag": a.axisTag, "min": a.minValue, "default": a.defaultValue, "max": a.maxValue} for a in tt["fvar"].axes]
    os2 = tt["OS/2"] if "OS/2" in tt else None
    fs_type = int(os2.fsType) if os2 else 0
    lic_desc = tt["name"].getDebugName(13) or ""
    lic_url = tt["name"].getDebugName(14) or ""
    fam = _libass_family_name(tt, Path(font_path).stem)
    sub = tt["name"].getDebugName(2) or tt["name"].getDebugName(17) or "Regular"
    tt.close()
    return {
        "container_type": ctype,
        "outline_format": "CID-CFF" if is_cid else ("CFF" if is_cff else "glyf"),
        "is_cid_cff": is_cid,
        "fvar_axes": fvar_axes,
        "fs_type": fs_type,
        "eula_restricted": bool(fs_type & 0x0002),
        "eula_preview_print": bool(fs_type & 0x0004),
        "license_desc": lic_desc[:240],
        "license_url": lic_url[:240],
        "family": fam,
        "subfamily": sub,
    }


def _prepare_working_sfnt(orig_path: str, face_idx: int, tmp_dir: str, axis_pins: dict[str, float] | None = None) -> tuple[str, int]:
    """Extract .ttc face and/or instantiate all fvar axes into a standalone single-face static SFNT."""
    raw = Path(orig_path).read_bytes()
    ctype = font_db.detect_container(raw)
    work_path = orig_path
    work_idx = face_idx

    if ctype == "ttc" or face_idx > 0:
        ttc = TTCollection(orig_path)
        tt = ttc.fonts[face_idx]
        ext = ".otf" if ("CFF " in tt and "glyf" not in tt) else ".ttf"
        work_path = os.path.join(tmp_dir, f"extracted_face{ext}")
        tt.save(work_path)
        work_idx = 0

    tt_chk = TTFont(work_path, fontNumber=work_idx, recalcBBoxes=False)
    has_fvar = "fvar" in tt_chk
    if has_fvar:
        from fontTools.varLib.instancer import instantiateVariableFont
        pins = {ax.axisTag: ax.defaultValue for ax in tt_chk["fvar"].axes}
        if axis_pins:
            pins.update(axis_pins)
        inst = instantiateVariableFont(tt_chk, pins)
        assert "fvar" not in inst, "fvar remained after pinning all axes"
        ext = ".otf" if ("CFF " in inst and "glyf" not in inst) else ".ttf"
        work_path = os.path.join(tmp_dir, f"instanced_static{ext}")
        inst.save(work_path)
        work_idx = 0
        inst.close()
    tt_chk.close()
    return work_path, work_idx


# ==============================================================================
# Contour, Winding & Pen Primitives (glyf + CFF)
# ==============================================================================

class ContourCollectorPointPen(AbstractPointPen):
    def __init__(self):
        self.contours: list[list[tuple[float, float, str | None, bool, str | None]]] = []
        self._cur: list[tuple[float, float, str | None, bool, str | None]] | None = None

    def beginPath(self, identifier=None, **kwargs):
        self._cur = []

    def endPath(self):
        if self._cur is not None and len(self._cur) > 0:
            self.contours.append(self._cur)
        self._cur = None

    def addPoint(self, pt, segmentType=None, smooth=False, name=None, identifier=None, **kwargs):
        if self._cur is not None:
            self._cur.append((float(pt[0]), float(pt[1]), segmentType, bool(smooth), name))

    def addComponent(self, baseGlyphName, transformation, identifier=None, **kwargs):
        raise RuntimeError("Decompose components before ContourCollectorPointPen")


def has_glyph(tt: TTFont, gname: str | None) -> bool:
    if not gname:
        return False
    if "glyf" in tt:
        return gname in tt["glyf"]
    if "CFF " in tt:
        return gname in tt["CFF "].cff.topDictIndex[0].CharStrings
    return gname in tt.getGlyphSet()


def extract_decomposed_contours(tt: TTFont, gname: str) -> list[list[tuple[float, float, str | None, bool, str | None]]]:
    """Return decomposed quadratic contours in TrueType CW-outer winding for both glyf and CFF."""
    gset = tt.getGlyphSet()
    if gname not in gset:
        return []
    rec = DecomposingRecordingPointPen(gset)
    gset[gname].drawPoints(rec)
    col = ContourCollectorPointPen()
    rec.replay(col)
    if "CFF " not in tt:
        return col.contours

    normed: list[list[tuple[float, float, str | None, bool, str | None]]] = []
    for c in col.contours:
        qcol = ContourCollectorPointPen()
        c2q = Cu2QuPointPen(qcol, max_err=0.5)
        rpen = ReverseContourPointPen(c2q)
        rpen.beginPath()
        for x, y, st, sm, nm in c:
            rpen.addPoint((x, y), segmentType=st, smooth=sm, name=nm)
        rpen.endPath()
        normed.extend(qcol.contours)
    return normed


def build_glyph_from_contours(tt: TTFont, contours: list[list[Any]], adv_w: int = 0) -> Any:
    """Build either a TT `glyf` Glyph or a CFF `T2CharString` from TT-normalized CW-outer contours."""
    if "glyf" in tt:
        pen = TTGlyphPointPen(tt.getGlyphSet())
        for c in contours:
            pen.beginPath()
            for x, y, st, sm, nm in c:
                pen.addPoint((round(x), round(y)), segmentType=st, smooth=sm, name=nm)
            pen.endPath()
        g = pen.glyph()
        g.recalcBounds(tt["glyf"])
        return g
    top = tt["CFF "].cff.topDictIndex[0]
    priv = getattr(top, "Private", None)
    nom_w = int(round(getattr(priv, "nominalWidthX", 0) or 0))
    def_w = int(round(getattr(priv, "defaultWidthX", 0) or 0))
    adv_int = int(round(adv_w))
    cs_w = None if adv_int == def_w else (adv_int - nom_w)
    t2pen = T2CharStringPen(cs_w, None)
    q2c = Qu2CuPen(t2pen, max_err=0.5, all_cubic=True)
    s2p = PointToSegmentPen(q2c)
    rpen = ReverseContourPointPen(s2p)
    for c in contours:
        if len(c) < 3:
            continue
        if all(pt[2] is None for pt in c):
            mx = 0.5 * (c[-1][0] + c[0][0])
            my = 0.5 * (c[-1][1] + c[0][1])
            c = list(c) + [(mx, my, "qcurve", True, None)]
        rpen.beginPath()
        for x, y, st, sm, nm in c:
            rpen.addPoint((round(x), round(y)), segmentType=st, smooth=sm, name=nm)
        rpen.endPath()
    return t2pen.getCharString(private=top.Private, globalSubrs=tt["CFF "].cff.GlobalSubrs)


def contours_bbox(contours: list[list[Any]]) -> tuple[float, float, float, float] | None:
    xs = [pt[0] for c in contours for pt in c]
    ys = [pt[1] for c in contours for pt in c]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def transform_contours(
    contours: list[list[Any]],
    sx: float = 1.0,
    sy: float = 1.0,
    shear_xy: float = 0.0,
    dx: float = 0.0,
    dy: float = 0.0,
    pivot: tuple[float, float] = (0.0, 0.0),
) -> list[list[Any]]:
    px, py = pivot
    out = []
    for c in contours:
        nc = []
        for x, y, st, sm, nm in c:
            rx = (x - px) * sx
            ry = (y - py) * sy
            nc.append((px + rx + shear_xy * ry + dx, py + ry + dy, st, sm, nm))
        out.append(nc)
    return out


def signed_area(contour: list[Any]) -> float:
    n = len(contour)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x0, y0 = float(contour[i][0]), float(contour[i][1])
        x1, y1 = float(contour[(i + 1) % n][0]), float(contour[(i + 1) % n][1])
        s += x0 * y1 - x1 * y0
    return 0.5 * s


def _reverse_tt_contour(c: list[Any]) -> list[Any]:
    col = ContourCollectorPointPen()
    rpen = ReverseContourPointPen(col)
    rpen.beginPath()
    for x, y, st, sm, nm in c:
        rpen.addPoint((float(x), float(y)), segmentType=st, smooth=sm, name=nm)
    rpen.endPath()
    return col.contours[0] if col.contours else list(c)


def ensure_cw(contours: list[list[Any]]) -> list[list[Any]]:
    out = []
    for c in contours:
        if len(c) < 3:
            continue
        out.append(_reverse_tt_contour(c) if signed_area(c) > 0 else list(c))
    return out


def make_rect_contour(x0: float, y0: float, x1: float, y1: float, round_r: float = 0.0) -> list[Any]:
    if round_r <= 1.0 or (x1 - x0) < 2.2 * round_r or (y1 - y0) < 2.2 * round_r:
        return [(x0, y0, "line", False, None), (x0, y1, "line", False, None), (x1, y1, "line", False, None), (x1, y0, "line", False, None)]
    r = min(round_r, 0.48 * (x1 - x0), 0.48 * (y1 - y0))
    return [
        (x0 + r, y0, "line", True, None), (x0, y0, None, False, None), (x0, y0 + r, "qcurve", True, None),
        (x0, y1 - r, "line", True, None), (x0, y1, None, False, None), (x0 + r, y1, "qcurve", True, None),
        (x1 - r, y1, "line", True, None), (x1, y1, None, False, None), (x1, y1 - r, "qcurve", True, None),
        (x1, y0 + r, "line", True, None), (x1, y0, None, False, None), (x1 - r, y0, "qcurve", True, None),
    ]


# ==============================================================================
# Rasterization, Optical Measurements, & FontForge Subprocess Bridge
# ==============================================================================

def _rasterize_binary(contours: list[list[Any]], bb: tuple[float, float, float, float], scale: float, gw: int, gh: int) -> np.ndarray:
    mat = np.zeros((gh, gw), dtype=np.uint8)
    x0, y0 = bb[0], bb[1]
    for c in contours:
        if len(c) < 3:
            continue
        pts = np.array([[(pt[0] - x0) * scale, gh - (pt[1] - y0) * scale] for pt in c], dtype=np.int32)
        tmp = np.zeros_like(mat)
        cv2.fillPoly(tmp, [pts], 1)
        mat ^= tmp
    return mat


def measure_contours_stroke(contours: list[list[Any]]) -> tuple[float, float]:
    bb = contours_bbox(contours)
    if not bb:
        return 0.0, 0.0
    w, h = max(1.0, bb[2] - bb[0]), max(1.0, bb[3] - bb[1])
    sc = 128.0 / max(w, h)
    pad = 8.0 / sc
    pbb = (bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad)
    gw = max(24, int(math.ceil((pbb[2] - pbb[0]) * sc)) + 2)
    gh = max(24, int(math.ceil((pbb[3] - pbb[1]) * sc)) + 2)
    mat = _rasterize_binary(contours, pbb, sc, gw, gh)
    ink = int(mat.sum())
    if ink == 0:
        return 0.0, 0.0
    dist = cv2.distanceTransform(mat, cv2.DIST_L2, 5)
    vals = dist[mat > 0]
    return float(np.percentile(vals, 92) * 2.0 / sc), float(ink / (sc * sc))


def horizontal_slice_runs(contours: list[list[Any]], y_font: float) -> list[tuple[float, float]]:
    bb = contours_bbox(contours)
    if not bb:
        return []
    w, h = max(1.0, bb[2] - bb[0]), max(1.0, bb[3] - bb[1])
    sc = 160.0 / max(w, h)
    pbb = (bb[0] - w * 0.06, bb[1] - h * 0.06, bb[2] + w * 0.06, bb[3] + h * 0.06)
    gw = max(32, int(math.ceil((pbb[2] - pbb[0]) * sc)) + 2)
    gh = max(32, int(math.ceil((pbb[3] - pbb[1]) * sc)) + 2)
    mat = _rasterize_binary(contours, pbb, sc, gw, gh)
    row_idx = int(np.clip(round(gh - (y_font - pbb[1]) * sc), 0, gh - 1))
    row = mat[row_idx]
    diff = np.diff(np.concatenate(([0], row.astype(int), [0])))
    return [(pbb[0] + s / sc, pbb[0] + e / sc) for s, e in zip(np.where(diff == 1)[0], np.where(diff == -1)[0]) if e > s]


def optical_region_centroid(contours: list[list[Any]], y_frac_low: float = 0.86, y_frac_high: float = 1.0) -> tuple[float, float]:
    bb = contours_bbox(contours)
    if not bb:
        return 0.0, 0.0
    x0, y0, x1, y1 = bb
    w, h = max(1.0, x1 - x0), max(1.0, y1 - y0)
    gw, gh = 140, 140
    sx, sy = gw / (w * 1.10), gh / (h * 1.10)
    pbb = (x0 - w * 0.05, y0 - h * 0.05, x1 + w * 0.05, y1 + h * 0.05)
    mat = np.zeros((gh, gw), dtype=np.uint8)
    for c in contours:
        if len(c) < 3:
            continue
        pts = np.array([[(pt[0] - pbb[0]) * sx, gh - (pt[1] - pbb[1]) * sy] for pt in c], dtype=np.int32)
        tmp = np.zeros_like(mat)
        cv2.fillPoly(tmp, [pts], 1)
        mat ^= tmp
    ys, xs = np.where(mat > 0)
    if len(xs) == 0:
        return 0.5 * (x0 + x1), y0 + 0.5 * (y_frac_low + y_frac_high) * h
    y_im_hi = gh - (y0 + y_frac_low * h - pbb[1]) * sy
    y_im_lo = gh - (y0 + y_frac_high * h - pbb[1]) * sy
    mask = (ys >= min(y_im_lo, y_im_hi)) & (ys <= max(y_im_lo, y_im_hi))
    if mask.sum() < 8:
        mask = np.ones_like(ys, dtype=bool)
    return pbb[0] + float(xs[mask].mean()) / sx, pbb[1] + float((gh - ys[mask]).mean()) / sy


def _contours_to_cubic_ops_list(contours: list[list[Any]]) -> list[list[list]]:
    out = []
    for c in contours:
        if all(pt[2] is None for pt in c) and len(c) >= 2:
            mx, my = 0.5 * (c[-1][0] + c[0][0]), 0.5 * (c[-1][1] + c[0][1])
            c = list(c) + [(mx, my, "qcurve", True, None)]
        rec = RecordingPen()
        p2s = PointToSegmentPen(Qu2CuPen(rec, max_err=0.5, all_cubic=True))
        p2s.beginPath()
        for x, y, st, sm, nm in c:
            p2s.addPoint((float(x), float(y)), segmentType=st, smooth=sm, name=nm)
        p2s.endPath()
        out.append([[op, [list(p) if isinstance(p, tuple) else p for p in args]] for op, args in rec.value])
    return out


def _cubic_ops_to_contours(ops: list[list]) -> list[list[Any]]:
    rec = RecordingPen()
    for op, args in ops:
        rec.value.append((op, tuple(tuple(p) for p in args)))
    col = ContourCollectorPointPen()
    s2p = SegmentToPointPen(Cu2QuPointPen(col, max_err=0.5))
    rec.replay(s2p)
    return col.contours


def _run_ff_batch(upem: int, tasks: dict[str, dict[str, Any]]) -> dict[str, list[list[Any]]]:
    if not tasks or not Path(FF_OPS_SCRIPT).exists():
        return {}
    with tempfile.TemporaryDirectory(prefix="vi_patch_ff_") as td:
        in_p, out_p = os.path.join(td, "in.json"), os.path.join(td, "out.json")
        with open(in_p, "w", encoding="utf-8") as f:
            json.dump({"upem": int(upem), "tasks": tasks}, f)
        proc = subprocess.run([SYS_PYTHON, FF_OPS_SCRIPT, in_p, out_p], capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not Path(out_p).exists():
            sys.stderr.write(f"[font_vi_patch] Warning: FontForge ops unavailable ({(proc.stderr or '').strip()[:160]}); using fallback contours.\n")
            return {}
        with open(out_p, "r", encoding="utf-8") as f:
            res = json.load(f).get("results", {})
    out: dict[str, list[list[Any]]] = {}
    for k, v in res.items():
        if v.get("ok") and v.get("ops"):
            cs = _cubic_ops_to_contours(v["ops"])
            if cs:
                out[k] = cs
    return out


# ==============================================================================
# Blind Donor Discovery (FontDNA-V2 + Morphology + Anti-Leakage / Exact Match)
# ==============================================================================

def _norm_family(name: str) -> str:
    s = (name or "").lower().strip()
    s = re.sub(
        r"^(svn|utm|uvn|iciel|dfvn|mtd|fs|nvn|fz|lnth|mto|vni|vn|hl|th|hp|kd|vl|dl|bc|be|dv|kr|sfu|vnm|#9slide\d+)[\s\-_]+",
        "",
        s,
    )
    s = re.sub(r"[\s\-_]+(vn|vi|viet|vietnamese|pro|std|regular|bold|italic|light|medium|semibold|black|condensed)$", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def _lookup_or_extract_src_meta(orig_path: str, face_idx: int, db_path: Path) -> dict[str, Any]:
    sha = hashlib.sha256(Path(orig_path).read_bytes()).hexdigest()
    uid = f"{sha}:{face_idx}"
    if db_path.exists():
        con = sqlite3.connect(str(db_path))
        con.row_factory = sqlite3.Row
        r = con.execute("SELECT * FROM faces WHERE face_uid = ?", (uid,)).fetchone()
        con.close()
        if r:
            d = dict(r)
            d["primary_path"] = orig_path
            d["face_idx"] = face_idx
            return d
    ext = font_db._extract_from_external_font(Path(orig_path), face_idx)
    ext["face_uid"] = uid
    ext["sha256"] = sha
    ext["face_idx"] = face_idx
    ext["primary_path"] = orig_path
    return ext


def check_existing_vi_in_db(src_meta: dict[str, Any], needed_chars: set[str], db_path: Path) -> list[dict[str, Any]]:
    """Tier 0 check: find genuine VI fonts in local DB sharing the exact normalized family name."""
    if not db_path.exists():
        return []
    src_norm = _norm_family(src_meta.get("typo_family_id16") or src_meta.get("family_id1") or "")
    if len(src_norm) < 3:
        return []
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """
        SELECT face_uid, face_idx, primary_path, family_id1, subfamily_id2, typo_family_id16,
               vi_count, vi_fake_cmap, cap_scale, stroke_ratio, slant_deg
        FROM faces
        WHERE vi_count >= 125 AND vi_fake_cmap = 0 AND render_error IS NULL
        """
    ).fetchall()
    con.close()

    hits = []
    txt_check = "".join(sorted(needed_chars))
    for r in rows:
        rd = dict(r)
        if not os.path.exists(rd["primary_path"]):
            continue
        cn1 = _norm_family(rd.get("family_id1") or "")
        cn16 = _norm_family(rd.get("typo_family_id16") or "")
        if src_norm == cn1 or (cn16 and src_norm == cn16):
            missing = font_db._check_text_in_tt(rd["primary_path"], rd["face_idx"], txt_check) if txt_check else []
            if not missing:
                hits.append(rd)
    return hits


def find_blind_donor(src_meta: dict[str, Any], db_path: Path, exclude_self: bool = True) -> dict[str, Any]:
    """Find best Vietnamese donor in font_intel.sqlite via FontDNA-V2 + morphology."""
    if not db_path.exists():
        raise FileNotFoundError(f"font_intel.sqlite not found at {db_path}")
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row

    src_uid = src_meta["face_uid"]
    src_sha = src_meta["sha256"]
    src_norm_fam = _norm_family(src_meta.get("typo_family_id16") or src_meta.get("family_id1") or "")
    src_slant = float(src_meta.get("slant_deg") or 0.0)
    src_hv = float(src_meta.get("o_hv_contrast") or 1.0)
    src_stroke = float(src_meta.get("stroke_ratio") or 0.14)
    src_round = float(src_meta.get("tip_roundness") or 0.0)
    src_case = src_meta.get("case_behavior") or "mixed"

    dna_col = "dna_emb_upper" if src_case == "all_caps" else "dna_emb_mixed"
    src_row = con.execute(f"SELECT {dna_col}, dna_emb_mixed, silhouette_blob FROM faces WHERE face_uid = ?", (src_uid,)).fetchone()
    src_dna = None
    if src_row and (src_row[dna_col] or src_row["dna_emb_mixed"]):
        v = np.frombuffer(src_row[dna_col] or src_row["dna_emb_mixed"], dtype=np.float16).astype(np.float32)
        nrm = float(np.linalg.norm(v))
        if nrm > 0.1:
            src_dna = v / nrm

    if src_dna is None:
        emb, _, _ = font_db._embed_font_dna(src_meta["primary_path"], int(src_meta.get("face_idx") or 0), upper=(src_case == "all_caps"))
        if emb is not None:
            src_dna = emb / max(1e-6, float(np.linalg.norm(emb)))

    src_sil = None
    sil_raw = src_meta.get("silhouette_blob") if isinstance(src_meta.get("silhouette_blob"), (bytes, bytearray)) else (src_row["silhouette_blob"] if src_row else None)
    if sil_raw:
        sv = np.frombuffer(sil_raw, dtype=np.uint8).astype(np.float32)
        snrm = float(np.linalg.norm(sv))
        if snrm > 1.0:
            src_sil = sv / snrm

    rows = con.execute(
        """
        SELECT face_uid, sha256, face_idx, primary_path, container_type, family_id1, subfamily_id2,
               typo_family_id16, style_primary, case_behavior, slant_deg, o_hv_contrast,
               stroke_ratio, width_ratio, cap_scale, tip_roundness, diacritic_quality,
               dna_emb_mixed, dna_emb_upper, silhouette_blob, upem
        FROM faces
        WHERE vi_count = 134 AND vi_fake_cmap = 0 AND render_error IS NULL AND container_type = 'ttf'
        """
    ).fetchall()
    con.close()

    candidates: list[tuple[float, dict[str, Any]]] = []
    for r in rows:
        rd = dict(r)
        if not os.path.exists(rd["primary_path"]):
            continue
        if rd["sha256"] == src_sha or rd["face_uid"] == src_uid:
            continue
        if exclude_self and src_norm_fam:
            cn1 = _norm_family(rd.get("family_id1") or "")
            cn16 = _norm_family(rd.get("typo_family_id16") or "")
            if src_norm_fam in cn1 or cn1 in src_norm_fam or (cn16 and (src_norm_fam in cn16 or cn16 in src_norm_fam)):
                continue
        if rd.get("diacritic_quality") != "crisp_separated":
            continue

        sil_sim = 0.0
        if src_sil is not None and rd.get("silhouette_blob"):
            sv = np.frombuffer(rd["silhouette_blob"], dtype=np.uint8).astype(np.float32)
            snrm = float(np.linalg.norm(sv))
            if snrm > 1.0:
                sil_sim = float((sv / snrm) @ src_sil)

        d_slant = abs(float(rd.get("slant_deg") or 0.0) - src_slant)
        if d_slant > 5.5:
            continue

        dna_sim = 0.0
        blob = rd.get(dna_col) or rd.get("dna_emb_mixed")
        if src_dna is not None and blob:
            v = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
            nrm = float(np.linalg.norm(v))
            if nrm > 0.1:
                dna_sim = float((v / nrm) @ src_dna)

        d_hv = abs(float(rd.get("o_hv_contrast") or 1.0) - src_hv)
        d_stroke = abs(float(rd.get("stroke_ratio") or 0.14) - src_stroke)
        d_round = abs(float(rd.get("tip_roundness") or 0.0) - src_round)
        score = (
            (1.0 - dna_sim) * 0.42
            + (d_slant / 12.0) * 0.26
            + (d_hv / 1.5) * 0.20
            + (d_stroke / 0.10) * 0.09
            + d_round * 0.03
        )
        if rd.get("style_primary") == src_meta.get("style_primary"):
            score -= 0.05
        rd["dna_sim"] = round(dna_sim, 4)
        rd["silhouette_sim"] = round(sil_sim, 4)
        rd["donor_score"] = round(score, 4)
        candidates.append((score, rd))

    candidates.sort(key=lambda x: x[0])
    if not candidates:
        raise RuntimeError(f"No valid VI donor found for {src_meta.get('family_id1')}")
    best = candidates[0][1]
    best.pop("dna_emb_mixed", None)
    best.pop("dna_emb_upper", None)
    best.pop("silhouette_blob", None)
    return best


# ==============================================================================
# Mark Harvesting, Synthesis, & Optical Metrics (M6 Core)
# ==============================================================================

def _extract_disjoint_mark_from_precomposed(tt: TTFont, pre_cp: int, base_cp: int, expect_below: bool = False) -> list[list[Any]] | None:
    cm = tt.getBestCmap() or {}
    pgn, bgn = cm.get(pre_cp), cm.get(base_cp)
    if not has_glyph(tt, pgn) or not has_glyph(tt, bgn):
        return None
    if "glyf" in tt and tt["glyf"][pgn].isComposite():
        pg = tt["glyf"][pgn]
        mark_cs = []
        for comp in pg.components:
            if comp.glyphName == bgn:
                continue
            cs = extract_decomposed_contours(tt, comp.glyphName)
            sx, rxy, ryx, sy = (1.0, 0.0, 0.0, 1.0)
            if hasattr(comp, "transform") and comp.transform:
                (sx, rxy), (ryx, sy) = comp.transform
            dx, dy = comp.x, comp.y
            for c in cs:
                mark_cs.append([(x * sx + y * ryx + dx, x * rxy + y * sy + dy, st, sm, nm) for x, y, st, sm, nm in c])
        return mark_cs if (mark_cs and len(mark_cs) < 8) else None

    b_cs = extract_decomposed_contours(tt, bgn)
    p_cs = extract_decomposed_contours(tt, pgn)
    b_bb = contours_bbox(b_cs)
    if not b_bb or len(p_cs) <= len(b_cs):
        return None
    b_ymin, b_ymax = b_bb[1], b_bb[3]
    found = []
    for c in p_cs:
        cbb = contours_bbox([c])
        if not cbb:
            continue
        if expect_below and cbb[3] < b_ymin + 0.05 * (b_ymax - b_ymin):
            found.append(c)
        elif not expect_below and cbb[1] > b_ymax - 0.12 * (b_ymax - b_ymin):
            found.append(c)
    # Reject fragmented >= 8-contour distressed marks (H9 Crayon protection)
    if not found or len(found) >= 8:
        return None
    return found


def extract_native_marks(tt: TTFont, metrics: dict[str, Any], allow_spacing: bool = True) -> dict[str, dict[str, list[list[Any]]]]:
    cm = tt.getBestCmap() or {}
    cap_top = metrics["cap_top"]
    out: dict[str, dict[str, list[list[Any]]]] = {"upper": {}, "lower": {}, "spacing": {}}
    pre_map = {
        "acute": (0x00C1, 0x0041, 0x00E1, 0x0061),
        "grave": (0x00C0, 0x0041, 0x00E0, 0x0061),
        "circumflex": (0x00C2, 0x0041, 0x00E2, 0x0061),
        "tilde": (0x00C3, 0x0041, 0x00E3, 0x0061),
        "breve": (0x0102, 0x0041, 0x0103, 0x0061),
        "hookabove": (0x1EA2, 0x0041, 0x1EA3, 0x0061),
        "dotbelow": (0x1EA0, 0x0041, 0x1EA1, 0x0061),
    }
    for mname, (ucp, ubase, lcp, lbase) in pre_map.items():
        is_below = mname == "dotbelow"
        uc = _extract_disjoint_mark_from_precomposed(tt, ucp, ubase, expect_below=is_below)
        if uc:
            out["upper"][mname] = uc
        lc = _extract_disjoint_mark_from_precomposed(tt, lcp, lbase, expect_below=is_below)
        if lc:
            out["lower"][mname] = lc

    if allow_spacing:
        sp_cps = {
            "acute": [0x00B4, 0x0301], "grave": [0x0060, 0x0300],
            "circumflex": [0x02C6, 0x0302], "tilde": [0x02DC, 0x0303],
            "breve": [0x02D8, 0x0306], "dotaccent": [0x02D9, 0x0307],
        }
        for mname, cps in sp_cps.items():
            for cp in cps:
                gn = cm.get(cp)
                if has_glyph(tt, gn):
                    cs = extract_decomposed_contours(tt, gn)
                    bb = contours_bbox(cs)
                    if bb and len(cs) < 8 and bb[1] >= 0.48 * cap_top and (bb[3] - bb[1]) <= 0.45 * cap_top:
                        out["spacing"][mname] = cs
                        break
    return out


_PIXEL_MARK_GRIDS: dict[str, list[list[int]]] = {
    "dotbelow": [[1, 1]],
    "acute": [[0, 1, 1], [1, 1, 0]],
    "grave": [[1, 1, 0], [0, 1, 1]],
    "circumflex": [[0, 1, 1, 1, 0], [1, 1, 0, 1, 1]],
    "breve": [[1, 1, 0, 1, 1], [0, 1, 1, 1, 0]],
    "tilde": [[0, 1, 0, 0, 1], [1, 1, 1, 1, 1], [0, 0, 1, 1, 0]],
    "hookabove": [[1, 1, 1, 0], [0, 0, 1, 1], [0, 1, 1, 0]],
}


def _bitmap_to_px_contours(grid: list[list[int]], px_u: float) -> list[list[Any]]:
    """Trace exact merged orthogonal CW-outer / CCW-hole contours from a 0/1 bitmap grid."""
    rows = len(grid)
    cols = len(grid[0]) if rows else 0
    if rows == 0 or cols == 0 or px_u <= 0:
        return []

    adj: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for r in range(rows):
        y_top = rows - r
        y_bot = y_top - 1
        for c in range(cols):
            if not grid[r][c]:
                continue
            if r == 0 or not grid[r - 1][c]:
                adj.setdefault((c, y_top), []).append((c + 1, y_top))
            if c == cols - 1 or not grid[r][c + 1]:
                adj.setdefault((c + 1, y_top), []).append((c + 1, y_bot))
            if r == rows - 1 or not grid[r + 1][c]:
                adj.setdefault((c + 1, y_bot), []).append((c, y_bot))
            if c == 0 or not grid[r][c - 1]:
                adj.setdefault((c, y_bot), []).append((c, y_top))

    contours: list[list[Any]] = []
    while adj:
        start = next(iter(adj))
        nxt = adj[start].pop(0)
        if not adj[start]:
            del adj[start]
        pts = [start, nxt]
        cur = nxt
        prev = start
        while cur != start and cur in adj:
            cands = adj[cur]
            if len(cands) == 1:
                chosen = cands.pop(0)
            else:
                dx_in, dy_in = cur[0] - prev[0], cur[1] - prev[1]
                # Prefer tightest right turn to avoid self-touching crossovers
                right_dir = (dy_in, -dx_in)
                chosen_idx = 0
                for idx_c, cand in enumerate(cands):
                    if (cand[0] - cur[0], cand[1] - cur[1]) == right_dir:
                        chosen_idx = idx_c
                        break
                chosen = cands.pop(chosen_idx)
            if not adj[cur]:
                del adj[cur]
            prev = cur
            cur = chosen
            if cur != start:
                pts.append(cur)

        # Remove collinear intermediate vertices
        simp: list[tuple[int, int]] = []
        n = len(pts)
        for i in range(n):
            p_prev = pts[(i - 1) % n]
            p_cur = pts[i]
            p_next = pts[(i + 1) % n]
            if (p_cur[0] - p_prev[0]) * (p_next[1] - p_cur[1]) != (p_cur[1] - p_prev[1]) * (p_next[0] - p_cur[0]):
                simp.append(p_cur)
        if len(simp) >= 3:
            contours.append([(gx * px_u, gy * px_u, "line", False, None) for gx, gy in simp])
    return contours


def make_pixel_grid_mark(mark: str, px_u: float, is_upper: bool = True) -> list[list[Any]]:
    grid = _PIXEL_MARK_GRIDS.get(mark)
    if not grid:
        raise ValueError(f"Unsupported pixel mark {mark}")
    cs = _bitmap_to_px_contours(grid, px_u)
    bb = contours_bbox(cs)
    if not bb:
        return cs
    cx = 0.5 * (bb[0] + bb[2])
    y0 = 0.5 * (bb[1] + bb[3]) if mark == "dotbelow" else bb[1]
    # Keep centered at integer px_u or half-px_u cleanly
    return transform_contours(cs, dx=-cx, dy=-y0)


def make_parametric_mark(
    mark: str,
    metrics: dict[str, Any],
    is_upper: bool,
    tt: TTFont | None = None,
    prof_params: dict[str, Any] | None = None,
) -> list[list[Any]]:
    pp = prof_params or PROFILE_DEFAULTS
    m_style = str(pp.get("mark_style") or "auto")
    w_mode = str(pp.get("weight_match_mode") or "standard")
    if m_style == "pixel_grid":
        px_u = float(pp.get("pixel_grid_step") or metrics.get("pixel_grid_step") or round(0.125 * metrics["cap_h"]))
        if mark in _PIXEL_MARK_GRIDS:
            return make_pixel_grid_mark(mark, px_u, is_upper=is_upper)

    stem, cap_h = metrics["stem_w"], metrics["cap_h"]
    w_scale = 1.0 if is_upper else 0.90
    h_scale = 0.86 if is_upper else 0.94
    is_hair_true = w_mode == "hairline_true"
    is_angular = m_style in ("angular_geometric", "blackletter_nib")

    if mark == "dotbelow":
        if tt is not None and not is_angular:
            cm = tt.getBestCmap() or {}
            pgn = cm.get(0x002E)
            if has_glyph(tt, pgn):
                pcs = extract_decomposed_contours(tt, pgn)
                pbb = contours_bbox(pcs)
                if pbb and (pbb[2] - pbb[0]) > 0:
                    pw = pbb[2] - pbb[0]
                    if is_hair_true:
                        target_w = min(pw, max(stem * 1.15, 0.045 * cap_h))
                    else:
                        target_w = min(pw, max(stem * 0.95, 0.14 * cap_h))
                    s = target_w / max(1.0, pw)
                    cx, cy = 0.5 * (pbb[0] + pbb[2]), 0.5 * (pbb[1] + pbb[3])
                    return transform_contours(pcs, sx=s, sy=s, dx=-cx, dy=-cy, pivot=(cx, cy))
        r = max(stem * 0.58, 0.025 * cap_h) if is_hair_true else max(stem * 0.52, 0.065 * cap_h)
        return [make_rect_contour(-r, -r, r, r, round_r=(0.0 if is_angular else r * 0.95))]

    if mark == "acute":
        w, h = max(stem * 1.45, 0.16 * cap_h) * w_scale, max(stem * 1.65, 0.21 * cap_h) * h_scale
        if m_style == "blackletter_nib":
            return [[(0.0, 0.0, "line", False, None), (0.35 * w, h * 0.85, "line", False, None), (w, h, "line", False, None), (0.65 * w, 0.12 * h, "line", False, None)]]
        return [[(0.0, 0.0, "line", False, None), (w - stem * 0.85, h, "line", False, None), (w, h, "line", False, None), (stem * 0.42, 0.0, "line", False, None)]]
    if mark == "grave":
        w, h = max(stem * 1.45, 0.16 * cap_h) * w_scale, max(stem * 1.65, 0.21 * cap_h) * h_scale
        if m_style == "blackletter_nib":
            return [[(0.35 * w, 0.12 * h, "line", False, None), (0.0, h, "line", False, None), (0.65 * w, h * 0.85, "line", False, None), (w, 0.0, "line", False, None)]]
        return [[(w - stem * 0.42, 0.0, "line", False, None), (0.0, h, "line", False, None), (stem * 0.85, h, "line", False, None), (w, 0.0, "line", False, None)]]
    if mark == "circumflex":
        w, h = max(stem * 2.5, 0.30 * cap_h) * w_scale, max(stem * 1.5, 0.20 * cap_h) * h_scale
        t = min(stem * 0.72, 0.44 * h)
        return [[(0.0, 0.0, "line", False, None), (0.5 * w - 0.35 * t, h, "line", False, None), (0.5 * w + 0.35 * t, h, "line", False, None), (w, 0.0, "line", False, None), (w - 1.15 * t, 0.0, "line", False, None), (0.5 * w, h - 1.1 * t, "line", False, None), (1.15 * t, 0.0, "line", False, None)]]
    if mark == "breve":
        w, h = max(stem * 2.4, 0.29 * cap_h) * w_scale, max(stem * 1.35, 0.18 * cap_h) * h_scale
        t = min(stem * 0.68, 0.45 * h)
        if is_angular:
            return [[
                (0.0, h, "line", False, None), (0.0, 0.28 * h, "line", False, None),
                (0.24 * w, 0.0, "line", False, None), (0.76 * w, 0.0, "line", False, None),
                (w, 0.28 * h, "line", False, None), (w, h, "line", False, None),
                (w - t, h, "line", False, None), (w - t, 0.36 * h, "line", False, None),
                (0.70 * w, t, "line", False, None), (0.30 * w, t, "line", False, None),
                (t, 0.36 * h, "line", False, None), (t, h, "line", False, None),
            ]]
        return [[(0.0, h, "line", False, None), (0.0, 0.15 * h, None, False, None), (0.5 * w, 0.0, "qcurve", True, None), (w, 0.15 * h, None, False, None), (w, h, "qcurve", False, None), (w - t, h, "line", False, None), (w - t, 0.35 * h, None, False, None), (0.5 * w, t, "qcurve", True, None), (t, 0.35 * h, None, False, None), (t, h, "qcurve", False, None)]]
    if mark == "tilde":
        w = min(max(stem * 2.35, 0.29 * cap_h), 0.42 * cap_h) * w_scale
        h = min(max(stem * 0.90, 0.13 * cap_h), 0.19 * cap_h)
        t = min(stem * 0.65, 0.54 * h)
        if is_angular:
            return [[
                (0.0, 0.18 * h, "line", False, None), (0.0, 0.85 * h, "line", False, None),
                (0.30 * w, h, "line", False, None), (0.68 * w, 0.26 * h, "line", False, None),
                (w - t * 0.5, 0.34 * h, "line", False, None), (w, 0.92 * h, "line", False, None),
                (w, 0.15 * h, "line", False, None), (0.70 * w, 0.0, "line", False, None),
                (0.32 * w, 0.74 * h, "line", False, None), (t * 0.5, 0.66 * h, "line", False, None),
            ]]
        amp = max(0.0, 0.5 * (h - t))
        steps = 8
        pts: list[tuple[float, float, str, bool, None]] = []
        for idx_s in range(steps + 1):
            u = idx_s / steps
            ym = 0.5 * h + amp * math.sin(2.0 * math.pi * u)
            pts.append((u * w, ym + 0.5 * t, "line", False, None))
        for idx_s in range(steps, -1, -1):
            u = idx_s / steps
            ym = 0.5 * h + amp * math.sin(2.0 * math.pi * u)
            pts.append((u * w, ym - 0.5 * t, "line", False, None))
        return [pts]
    raise ValueError(f"Unsupported parametric mark {mark}")


def _measure_metrics_m7(
    tt: TTFont,
    orig_path: str,
    face_idx: int,
    src_meta: dict[str, Any] | None = None,
    slant_override: float | None = None,
) -> dict[str, Any]:
    upem = int(tt["head"].unitsPerEm)
    cm = tt.getBestCmap() or {}
    hmtx = tt["hmtx"]

    def _cs(ch: str):
        gn = cm.get(ord(ch))
        return extract_decomposed_contours(tt, gn) if has_glyph(tt, gn) else []

    def _bb(ch: str):
        return contours_bbox(_cs(ch))

    bb_H = _bb("H") or (0.0, 0.0, upem * 0.6, upem * 0.72)
    bb_O = _bb("O") or bb_H
    bb_x = _bb("x") or _bb("a") or (0.0, 0.0, upem * 0.5, upem * 0.5)
    bb_o = _bb("o") or bb_x
    bb_d = _bb("d") or bb_H

    cap_h = max(1.0, float(bb_H[3] - bb_H[1]))
    x_h = max(1.0, float(bb_o[3] - bb_o[1]))
    asc_h = float(bb_d[3])
    d_has_ascender = bool((bb_d[3] - bb_o[3]) >= 0.12 * cap_h)

    meta_case = (src_meta or {}).get("case_behavior")
    if meta_case == "all_caps" or (x_h >= 0.88 * cap_h and not d_has_ascender):
        case_mode = "all_caps"
    elif meta_case == "small_caps" or (not d_has_ascender and x_h >= 0.50 * cap_h):
        case_mode = "small_caps"
    else:
        case_mode = "mixed"

    H_cs = _cs("H")
    O_cs = _cs("O")
    edge_roughness = float((src_meta or {}).get("edge_roughness") or 1.0)
    speckle_holes = float((src_meta or {}).get("speckle_holes") or 0.0)
    style_primary = str((src_meta or {}).get("style_primary") or "sans_geometric")
    is_distressed_raw = (
        len(O_cs) >= 8
        or edge_roughness >= 1.55
        or speckle_holes >= 8.0
        or style_primary in ("crayon_chalk", "brush_dry")
    )

    stem_w = 0.14 * cap_h
    bar_h = 0.10 * cap_h
    meas_slants: list[float] = []
    hollow_votes = 0
    hollow_walls: list[float] = []

    try:
        ft = ImageFont.truetype(orig_path, size=200, index=face_idx)
        scale_u = upem / 200.0

        def _render_bin(ch: str) -> np.ndarray:
            img = Image.new("L", (340, 340), 0)
            ImageDraw.Draw(img).text((80, 240), ch, fill=255, font=ft, anchor="ls")
            return np.array(img) > 128

        # Multi-glyph stem slant consensus avoiding extreme top/bottom serif spurs
        for sch in ("H", "I", "l", "d"):
            if ord(sch) not in cm:
                continue
            mS = _render_bin(sch)
            yS, xS = np.where(mS)
            if len(yS) <= 25:
                continue
            y0_s, y1_s = yS.min(), yS.max()
            h_s = max(1, y1_s - y0_s)
            top_m = (yS >= y0_s + 0.20 * h_s) & (yS <= y0_s + 0.36 * h_s)
            bot_m = (yS >= y0_s + 0.64 * h_s) & (yS <= y0_s + 0.80 * h_s)
            if top_m.any() and bot_m.any():
                dy = float(yS[bot_m].mean() - yS[top_m].mean())
                dx = float(xS[top_m].mean() - xS[bot_m].mean())
                if dy > 5:
                    meas_slants.append(math.degrees(math.atan2(dx, dy)))

        mH = _render_bin("H")
        yH, xH = np.where(mH)
        pre_slant = float(np.median(meas_slants)) if meas_slants else 0.0
        if len(yH) > 20:
            y0_h, y1_h = yH.min(), yH.max()
            h_px = max(1, y1_h - y0_h)
            cos_s = math.cos(math.radians(pre_slant if abs(pre_slant) >= 2.5 else 0.0))
            widths = []
            for yf in (0.26, 0.32, 0.68, 0.74):
                r = int(np.clip(round(y0_h + yf * h_px), 0, mH.shape[0] - 1))
                row = mH[r]
                diff = np.diff(np.concatenate(([0], row.astype(int), [0])))
                for s, e in zip(np.where(diff == 1)[0], np.where(diff == -1)[0]):
                    if e - s >= 2:
                        widths.append((e - s) * cos_s * scale_u)
            dist_h = cv2.distanceTransform(mH.astype(np.uint8), cv2.DIST_L2, 5)
            dt_p92 = float(np.percentile(dist_h[mH], 92) * 2.0 * scale_u)
            stem_w = (
                float(np.median(widths))
                if widths and float(np.median(widths)) >= dt_p92 * 0.85
                else max(float(np.median(widths)) if widths else 0.0, dt_p92)
            )

            x0_h, x1_h = xH.min(), xH.max()
            c_lo, c_hi = int(x0_h + 0.38 * (x1_h - x0_h)), int(x0_h + 0.62 * (x1_h - x0_h))
            if c_hi > c_lo:
                col_mid = mH[:, c_lo:c_hi].mean(axis=1) > 0.5
                cdiff = np.diff(np.concatenate(([0], col_mid.astype(int), [0])))
                bars = [(e - s) * scale_u for s, e in zip(np.where(cdiff == 1)[0], np.where(cdiff == -1)[0]) if e > s]
                if bars:
                    bar_h = float(min(bars) if float((src_meta or {}).get("o_hv_contrast") or 1.15) >= 2.0 else np.median(bars))

        # Hollow outline detection on glyphs that normally have 0 enclosed holes
        for hch in ("H", "I", "L", "E"):
            if ord(hch) not in cm:
                continue
            mh = _render_bin(hch)
            yh, xh = np.where(mh)
            if len(yh) < 20:
                continue
            bh = max(1, yh.max() - yh.min() + 1)
            bw = max(1, xh.max() - xh.min() + 1)
            inv = (1 - mh.astype(np.uint8))
            nh, _, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
            large_holes = sum(1 for lbl in range(2, nh) if stats[lbl, cv2.CC_STAT_AREA] > 0.03 * bw * bh)
            if large_holes >= 1:
                hollow_votes += 1
                if hch == "H":
                    dt_wall = cv2.distanceTransform(mh.astype(np.uint8), cv2.DIST_L2, 5)
                    vals_w = dt_wall[mh] * 2.0 * scale_u
                    if len(vals_w) > 20:
                        hollow_walls.append(float(np.percentile(vals_w, 30)))
    except Exception:
        pass

    hv_meta = (src_meta or {}).get("o_hv_contrast")
    if hv_meta is not None:
        hv = float(hv_meta)
    else:
        hv = 1.15
        try:
            import font_vi_geometry
            sm_meas = font_vi_geometry.measure_self_median_strokes(tt)
            if sm_meas.get("available") and sm_meas.get("stroke_contrast"):
                hl_u = float(sm_meas.get("hairline_median_u") or 0.0)
                upem_m = float(sm_meas.get("units_per_em") or upem or 1000.0)
                if upem_m > 0 and (hl_u / upem_m) <= 0.11:
                    hv = max(1.0, float(sm_meas["stroke_contrast"]))
        except Exception:
            pass
    bar_h = max(0.18 * stem_w, min(0.85 * stem_w, bar_h)) if hv >= 2.0 else max(0.45 * stem_w, min(0.95 * stem_w, bar_h))

    post_it = -float(getattr(tt["post"], "italicAngle", 0.0) or 0.0) if "post" in tt else 0.0
    db_slant = float((src_meta or {}).get("slant_deg") or 0.0)
    med_slant = float(np.median(meas_slants)) if meas_slants else 0.0
    spread_slant = float(np.percentile(meas_slants, 75) - np.percentile(meas_slants, 25)) if len(meas_slants) >= 2 else 0.0

    fam_low = (
        str((src_meta or {}).get("family_id1") or "")
        + " "
        + Path(orig_path).stem
    ).lower()
    is_blackletter_name = (
        bool(re.search(r"(blackletter|fraktur|textura|old\s*english|cloister|unifraktur|\bgothic\b)", fam_low))
        and not bool(re.search(r"(sans|century|trade|news|franklin|ms gothic)", fam_low))
    )

    if slant_override is not None:
        eff_slant = float(slant_override)
    elif abs(db_slant) >= 2.5:
        eff_slant = db_slant
    elif abs(post_it) >= 2.0:
        eff_slant = med_slant if abs(med_slant) >= 2.5 else post_it
    elif is_distressed_raw or is_blackletter_name:
        eff_slant = 0.0
    elif abs(med_slant) >= 3.0 and spread_slant <= 3.5:
        eff_slant = med_slant
    else:
        eff_slant = 0.0

    # De-slanted width_ratio & advance check (prevents italic shear from hiding condensed faces)
    tan_eff = math.tan(math.radians(eff_slant))
    unslanted_wrs: list[float] = []
    for cs in (H_cs, O_cs):
        if not cs:
            continue
        ucs = transform_contours(cs, shear_xy=-tan_eff) if abs(eff_slant) >= 2.0 else cs
        ubb = contours_bbox(ucs)
        if ubb:
            unslanted_wrs.append((ubb[2] - ubb[0]) / cap_h)
    unslanted_wr = float(np.median(unslanted_wrs)) if unslanted_wrs else float((src_meta or {}).get("width_ratio") or 0.85)
    raw_wr = float((src_meta or {}).get("width_ratio") or unslanted_wr)
    width_ratio = min(raw_wr, unslanted_wr) if abs(eff_slant) >= 4.0 else raw_wr

    adv_o_cap = 0.85
    adv_o_em = 0.55
    if case_mode == "all_caps" and ord("O") in cm:
        adv_o_cap = float(hmtx[cm[ord("O")]][0]) / cap_h
        adv_o_em = float(hmtx[cm[ord("O")]][0]) / max(1, upem)
    elif ord("o") in cm:
        adv_o_cap = float(hmtx[cm[ord("o")]][0]) / cap_h
        adv_o_em = float(hmtx[cm[ord("o")]][0]) / max(1, upem)
    elif ord("O") in cm:
        adv_o_cap = float(hmtx[cm[ord("O")]][0]) / cap_h
        adv_o_em = float(hmtx[cm[ord("O")]][0]) / max(1, upem)

    # Axis-aligned contour purity & discrete pixel unit detection
    axis_lines, total_segs = 0, 0
    px_diffs: list[int] = []
    for cs in (H_cs, O_cs, _cs("E")):
        for c in cs:
            n = len(c)
            for idx_pt in range(n):
                x0, y0, st0, _, _ = c[idx_pt]
                x1, y1, st1, _, _ = c[(idx_pt + 1) % n]
                total_segs += 1
                if st0 == "line" and st1 == "line" and (abs(x1 - x0) < 1e-3 or abs(y1 - y0) < 1e-3):
                    axis_lines += 1
                    dlen = int(round(max(abs(x1 - x0), abs(y1 - y0))))
                    if dlen >= max(4, int(round(0.02 * cap_h))):
                        px_diffs.append(dlen)
    ortho_frac = axis_lines / max(1, total_segs)
    px_gcd = 0
    for d in px_diffs:
        px_gcd = math.gcd(px_gcd, d)
    if px_gcd < max(4, int(round(0.03 * cap_h))) or px_gcd > 0.28 * cap_h:
        px_gcd = int(round(min(px_diffs))) if (px_diffs and ortho_frac >= 0.88) else 0

    pixel_o_score = float((src_meta or {}).get("pixel_o_score") or 0.0)
    tip_roundness = float((src_meta or {}).get("tip_roundness") or 0.8)
    is_hollow = hollow_votes >= 2 and not is_distressed_raw and edge_roughness < 1.55 and speckle_holes < 10.0
    is_pixel = style_primary == "pixel_bitmap" or (pixel_o_score >= 0.88 and ortho_frac >= 0.85)
    stroke_ratio = float((src_meta or {}).get("stroke_ratio") or (stem_w / max(1.0, cap_h)))
    is_hairline = (
        min(stroke_ratio, stem_w / cap_h) <= 0.088
        and hv < 2.2
        and not is_hollow
        and not is_distressed_raw
    )

    is_blackletter = is_blackletter_name or (
        not is_hollow
        and not is_distressed_raw
        and not is_pixel
        and hv < 1.8
        and tip_roundness < 0.25
        and abs(eff_slant) < 3.0
        and len(H_cs) >= 3
    )

    hollow_wall_w = float(np.clip(hollow_walls[0], 0.024 * cap_h, 0.060 * cap_h)) if hollow_walls else 0.036 * cap_h
    hollow_shadow_dx, hollow_shadow_dy = 0.0, 0.0
    if is_hollow:
        dx_cands, dy_cands = [], []
        for hch in ("H", "I", "O", "L", "E"):
            hcs = _cs(hch)
            if len(hcs) < 2:
                continue
            by_area = sorted(((contours_bbox([c]), abs(signed_area(c))) for c in hcs), key=lambda z: z[1], reverse=True)
            obb = by_area[0][0]
            in_bbs = [b for b, a in by_area[1:] if b and a > 0.01 * by_area[0][1]]
            if not obb or not in_bbs:
                continue
            ix0, iy0 = min(b[0] for b in in_bbs), min(b[1] for b in in_bbs)
            ix1, iy1 = max(b[2] for b in in_bbs), max(b[3] for b in in_bbs)
            left_w, right_w = ix0 - obb[0], obb[2] - ix1
            bot_w, top_w = iy0 - obb[1], obb[3] - iy1
            dx_cands.append(right_w - left_w)
            dy_cands.append(top_w - bot_w)
        if dx_cands:
            dx_raw = float(np.median(dx_cands))
            dy_raw = float(np.median(dy_cands))
            if abs(dx_raw) >= 0.6 * hollow_wall_w:
                hollow_shadow_dx = float(np.clip(0.55 * dx_raw, -2.2 * hollow_wall_w, 2.2 * hollow_wall_w))
            if abs(dy_raw) >= 0.6 * hollow_wall_w:
                hollow_shadow_dy = float(np.clip(0.55 * dy_raw, -1.8 * hollow_wall_w, 1.8 * hollow_wall_w))
            elif abs(hollow_shadow_dx) >= 0.8 * hollow_wall_w:
                hollow_shadow_dy = 0.25 * abs(hollow_shadow_dx)

    speckle_size_scale = 1.0
    if is_distressed_raw:
        sp_ratios: list[float] = []
        for sch in ("H", "O"):
            scs = _cs(sch)
            if not scs:
                continue
            out_a = max((abs(signed_area(c)) for c in scs), default=1.0)
            for c in scs:
                if signed_area(c) > 0:
                    ca = abs(signed_area(c))
                    if ca < 0.05 * out_a:
                        sp_ratios.append(ca / max(1.0, out_a))
        if len(sp_ratios) >= 4:
            # Fine sparse chalk fonts (<= ~65 holes across H+O) get tighter speckles than heavy grunge
            if len(sp_ratios) < 120:
                speckle_size_scale = 0.55
            else:
                speckle_size_scale = 1.0
        else:
            speckle_size_scale = 0.70

    min_floor = (0.018 * cap_h) if is_hairline else max(0.038 * cap_h, 0.026 * upem)
    win_a = int(tt["OS/2"].usWinAscent) if "OS/2" in tt else int(bb_H[3] + 0.3 * cap_h)
    headroom = max(0.0, float(win_a) - float(bb_H[3]))

    is_condensed_geom = width_ratio < 0.68 or (case_mode == "mixed" and adv_o_em < 0.48 and unslanted_wr < 0.92)
    if width_ratio < 0.68:
        cond_sx = max(0.58, min(1.0, width_ratio / 0.72))
    elif is_condensed_geom:
        cond_sx = max(0.58, min(0.92, adv_o_em / 0.52))
    else:
        cond_sx = 1.0

    return {
        "upem": upem, "cap_h": cap_h, "cap_top": float(bb_H[3]), "x_h": x_h, "x_top": float(bb_o[3]),
        "asc_top": asc_h, "stem_w": max(upem * 0.020 if is_hairline else upem * 0.03, stem_w),
        "bar_h": max(upem * 0.016 if (is_hairline or hv >= 2.2) else upem * 0.025, bar_h),
        "slant_deg": eff_slant, "tan_slant": tan_eff, "post_italic_deg": post_it,
        "has_dotlessi": (0x0131 in cm and has_glyph(tt, cm[0x0131])),
        "bb_H": bb_H, "bb_O": bb_O, "bb_o": bb_o, "bb_d": bb_d, "d_has_ascender": d_has_ascender,
        "case_mode": case_mode, "o_hv_contrast": hv, "stroke_ratio": stroke_ratio,
        "width_ratio": width_ratio, "unslanted_width_ratio": unslanted_wr, "adv_o_cap": adv_o_cap,
        "tip_roundness": tip_roundness, "style_primary": style_primary,
        "edge_roughness": edge_roughness, "speckle_holes": speckle_holes,
        "pixel_o_score": pixel_o_score, "ortho_frac": ortho_frac,
        "pixel_grid_step": float(px_gcd) if is_pixel and px_gcd > 0 else 0.0,
        "is_distressed": is_distressed_raw, "is_hollow": is_hollow, "hollow_wall_w": hollow_wall_w,
        "hollow_shadow_dx": hollow_shadow_dx, "hollow_shadow_dy": hollow_shadow_dy,
        "speckle_size_scale": speckle_size_scale,
        "is_pixel": is_pixel, "is_blackletter": is_blackletter,
        "is_hairline": is_hairline, "is_high_contrast": hv >= 2.2,
        "min_floor": min_floor, "headroom_ratio": headroom / max(1.0, cap_h),
        "cond_sx": cond_sx,
    }


_measure_metrics_m6 = _measure_metrics_m7


def analyze_font_profile(
    tt: TTFont,
    metrics: dict[str, Any],
    src_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Auto-detect visual/structural font archetype + native Vietnamese mark coverage."""
    native_bank = extract_native_marks(tt, metrics, allow_spacing=True)
    core_marks = ("acute", "grave", "circumflex", "tilde", "breve", "hookabove", "dotbelow")
    nat_u = sorted(m for m in core_marks if m in native_bank.get("upper", {}))
    nat_l = sorted(m for m in core_marks if m in native_bank.get("lower", {}))
    nat_sp = sorted(m for m in core_marks if m in native_bank.get("spacing", {}))
    cov = len(set(nat_u) | set(nat_l) | set(nat_sp)) / float(len(core_marks))

    slant = abs(float(metrics.get("slant_deg") or 0.0))
    hv = float(metrics.get("o_hv_contrast") or 1.0)
    wr = float(metrics.get("unslanted_width_ratio") or metrics.get("width_ratio") or 0.85)
    adv_o_cap = float(metrics.get("adv_o_cap") or 0.85)
    stk = float(metrics.get("stroke_ratio") or 0.14)
    style = str(metrics.get("style_primary") or (src_meta or {}).get("style_primary") or "sans_geometric")
    case_mode = str(metrics.get("case_mode") or "mixed")
    headroom_r = float(metrics.get("headroom_ratio") or 0.25)
    px_score = float(metrics.get("pixel_o_score") or (src_meta or {}).get("pixel_o_score") or 0.0)
    ortho = float(metrics.get("ortho_frac") or 0.0)

    is_hollow = bool(metrics.get("is_hollow"))
    is_distressed = bool(metrics.get("is_distressed"))
    is_pixel = bool(metrics.get("is_pixel"))
    is_blackletter = bool(metrics.get("is_blackletter"))
    is_hairline = bool(metrics.get("is_hairline"))
    is_script_italic = (
        slant >= 11.0 and (style in ("script_calligraphic", "handwritten_comic", "brush_script") or hv < 2.0)
    ) or (slant >= 8.0 and style in ("script_calligraphic", "handwritten_comic", "brush_script"))
    is_high_contrast = hv >= 2.2
    is_condensed = wr < 0.68 or (case_mode == "mixed" and adv_o_cap < 0.66)
    is_wide_heavy = wr >= 1.05 and stk >= 0.16
    is_allcaps_compact = case_mode in ("all_caps", "small_caps") and (headroom_r < 0.12 or stk >= 0.16)

    reasons: list[str] = []
    adaptive_overrides: dict[str, Any] = {}

    if is_hollow:
        profile = "hollow_outline"
        reasons.append(f"hollow outline detected (wall_w={metrics.get('hollow_wall_w', 0):.1f})")
    elif is_distressed:
        profile = "distressed_textured"
        reasons.append(f"distressed texture (rough={metrics.get('edge_roughness', 1.0):.2f}, speckles={metrics.get('speckle_holes', 0):.1f})")
    elif is_pixel:
        profile = "angular_pixel_display"
        px_step = float(metrics.get("pixel_grid_step") or 0.0) or round(0.125 * float(metrics.get("cap_h") or 800.0))
        adaptive_overrides["pixel_grid_step"] = px_step
        reasons.append(f"pixel/bitmap geometry (px_score={px_score:.2f}, ortho={ortho:.2f}, step={px_step:.0f})")
    elif is_blackletter:
        profile = "angular_pixel_display"
        adaptive_overrides.update({
            "stack_layout": "compact_vertical",
            "mark_style": "blackletter_nib",
            "horn_attach": "blackletter_nib",
            "dcroat_mode": "blackletter_diamond",
            "donor_policy": "dna_best",
            "disable_prestacked": True,
        })
        reasons.append("sharp-angular blackletter/Fraktur geometry")
    elif is_script_italic:
        profile = "script_italic"
        reasons.append(f"script/comic italic (slant={metrics.get('slant_deg', 0):.1f}deg, style={style})")
    elif is_high_contrast:
        profile = "high_contrast_serif"
        reasons.append(f"high H/V contrast ({hv:.2f})")
    elif is_condensed:
        profile = "condensed_narrow"
        dyn_sx = max(0.58, min(0.86, min(wr, adv_o_cap if case_mode == "mixed" else wr) / 0.72))
        adaptive_overrides["mark_scale_x"] = round(dyn_sx, 3)
        reasons.append(f"condensed narrow (wr={wr:.3f}, adv_o/cap={adv_o_cap:.3f}, sx={dyn_sx:.2f})")
    elif is_wide_heavy:
        profile = "wide_heavy_display"
        dyn_sx = min(1.42, max(1.12, wr * 1.05))
        adaptive_overrides["mark_scale_x"] = round(dyn_sx, 3)
        if px_score >= 0.70 or ortho >= 0.60:
            adaptive_overrides["mark_style"] = "angular_geometric"
        reasons.append(f"wide heavy display (wr={wr:.3f}, stk={stk:.3f}, sx={dyn_sx:.2f})")
    elif is_hairline:
        profile = "hairline_light"
        reasons.append(f"hairline light (stk={stk:.3f}, hv={hv:.2f})")
    elif is_allcaps_compact:
        profile = "allcaps_compact"
        if px_score >= 0.70 or ortho >= 0.60:
            adaptive_overrides["mark_style"] = "angular_geometric"
        reasons.append(f"allcaps/smallcaps compact (case={case_mode}, headroom={headroom_r:.3f})")
    else:
        profile = "standard_sans"
        reasons.append(f"standard sans/display (wr={wr:.3f}, stk={stk:.3f}, hv={hv:.2f})")

    return {
        "profile": profile,
        "reasons": reasons,
        "native_marks_upper": nat_u,
        "native_marks_lower": nat_l,
        "native_marks_spacing": nat_sp,
        "native_mark_coverage": round(cov, 3),
        "is_hollow": is_hollow,
        "is_distressed": is_distressed,
        "is_pixel": is_pixel,
        "is_blackletter": is_blackletter,
        "is_hairline": is_hairline,
        "is_condensed": is_condensed,
        "is_wide_heavy": is_wide_heavy,
        "is_script_italic": is_script_italic,
        "is_high_contrast": is_high_contrast,
        "is_allcaps_compact": is_allcaps_compact,
        "pixel_grid_step": float(adaptive_overrides.get("pixel_grid_step") or metrics.get("pixel_grid_step") or 0.0),
        "hollow_wall_w": float(metrics.get("hollow_wall_w") or 0.0),
        "hollow_shadow_dx": float(metrics.get("hollow_shadow_dx") or 0.0),
        "hollow_shadow_dy": float(metrics.get("hollow_shadow_dy") or 0.0),
        "adaptive_overrides": adaptive_overrides,
    }


def _eth_matches_D(tt: TTFont, cm: dict[int, str]) -> bool:
    """Verify native 0x00D0 (Eth) genuinely matches D + crossbar (rejects ligatures like Fraktur 'ch')."""
    if 0x00D0 not in cm or ord("D") not in cm:
        return False
    eth_gn, d_gn = cm[0x00D0], cm[ord("D")]
    if eth_gn == d_gn or not has_glyph(tt, eth_gn) or not has_glyph(tt, d_gn):
        return False
    d_cs = extract_decomposed_contours(tt, d_gn)
    e_cs = extract_decomposed_contours(tt, eth_gn)
    dbb, ebb = contours_bbox(d_cs), contours_bbox(e_cs)
    if not dbb or not ebb:
        return False
    hmtx = tt["hmtx"]
    adv_d = float(hmtx[d_gn][0])
    adv_e = float(hmtx[eth_gn][0])
    if adv_d > 0 and abs(adv_e - adv_d) / adv_d > 0.25:
        return False
    ub = (
        min(dbb[0], ebb[0]) - 20.0,
        min(dbb[1], ebb[1]) - 20.0,
        max(dbb[2], ebb[2]) + 20.0,
        max(dbb[3], ebb[3]) + 20.0,
    )
    sc = 96.0 / max(1.0, ub[2] - ub[0], ub[3] - ub[1])
    gw = max(16, int(math.ceil((ub[2] - ub[0]) * sc)) + 4)
    gh = max(16, int(math.ceil((ub[3] - ub[1]) * sc)) + 4)
    md = _rasterize_binary(d_cs, ub, sc, gw, gh) > 0
    me = _rasterize_binary(e_cs, ub, sc, gw, gh) > 0
    union_px = int((md | me).sum())
    if union_px == 0:
        return False
    iou = float((md & me).sum()) / float(union_px)
    recall_d = float((md & me).sum()) / max(1.0, float(md.sum()))
    return iou >= 0.45 and recall_d >= 0.60


def _compute_target_mark_thickness(
    metrics: dict[str, Any],
    native_bank: dict[str, dict[str, list[list[Any]]]],
    prof_params: dict[str, Any] | None = None,
) -> float:
    pp = prof_params or PROFILE_DEFAULTS
    w_mode = str(pp.get("weight_match_mode") or "standard")
    stem = metrics["stem_w"]
    bar_h = metrics["bar_h"]

    if w_mode == "hairline_true":
        for mname in ("acute", "grave", "circumflex", "tilde"):
            cs = native_bank.get("upper", {}).get(mname) or native_bank.get("spacing", {}).get(mname)
            if cs:
                t_nat, _ = measure_contours_stroke(cs)
                if t_nat > 0.20 * stem:
                    return max(0.72 * stem, min(1.02 * stem, t_nat))
        return max(float(pp.get("min_stroke_floor") or 0.018) * metrics["cap_h"], 0.88 * stem)

    if pp.get("hollow_mode") == "outline_match":
        wall_w = float(metrics.get("hollow_wall_w") or 0.036 * metrics["cap_h"])
        return max(3.5 * wall_w, 0.14 * metrics["cap_h"])

    for mname in ("acute", "grave", "circumflex", "tilde"):
        cs = native_bank.get("upper", {}).get(mname) or native_bank.get("spacing", {}).get(mname)
        if cs:
            t_nat, _ = measure_contours_stroke(cs)
            if t_nat > 0.25 * stem:
                hi = 0.92 * stem if w_mode in ("heavy_match", "brush_bold") else 0.88 * stem
                return max(0.45 * stem, min(hi, t_nat))

    if w_mode == "heavy_match":
        return max(0.62 * stem, min(0.84 * stem, 0.82 * bar_h))
    if w_mode == "brush_bold":
        return 0.72 * stem
    if metrics["o_hv_contrast"] >= 1.35 or w_mode == "didone_contrast":
        return 0.54 * stem
    if metrics["tip_roundness"] <= 0.35 or metrics["style_primary"] in ("rounded_display", "marker_rounded", "handwritten_comic"):
        return 0.68 * stem
    return 0.58 * stem


def _mirror_horizontal_mark(cs: list[list[Any]], tan_s: float = 0.0) -> list[list[Any]]:
    bb = contours_bbox(cs)
    if not bb:
        return cs
    cx, cy = 0.5 * (bb[0] + bb[2]), 0.5 * (bb[1] + bb[3])
    un = transform_contours(cs, shear_xy=-tan_s, pivot=(cx, cy))
    out = []
    for c in un:
        col = ContourCollectorPointPen()
        rpen = ReverseContourPointPen(col)
        rpen.beginPath()
        for x, y, st, sm, nm in c:
            rpen.addPoint((2.0 * cx - x, y), segmentType=st, smooth=sm, name=nm)
        rpen.endPath()
        if col.contours:
            out.append(col.contours[0])
    return transform_contours(out, shear_xy=tan_s, pivot=(cx, cy))


def _extract_donor_marks(donor_path: str, donor_face_idx: int, donor_meta: dict[str, Any], src_metrics: dict[str, Any], eff_slant_deg: float) -> tuple[dict[str, dict[str, list[list[Any]]]], dict[str, dict[tuple[str, str], list[list[Any]]]]]:
    d_tt = TTFont(donor_path, fontNumber=donor_face_idx)
    d_upem = int(d_tt["head"].unitsPerEm)
    d_cm = d_tt.getBestCmap() or {}

    def _dbb(ch: str):
        gn = d_cm.get(ord(ch))
        return contours_bbox(extract_decomposed_contours(d_tt, gn)) if has_glyph(d_tt, gn) else None

    dbb_H = _dbb("H") or (0, 0, d_upem * 0.6, d_upem * 0.72)
    dbb_o = _dbb("o") or _dbb("a") or (0, 0, d_upem * 0.5, d_upem * 0.5)
    d_cap_h = max(1.0, float(dbb_H[3] - dbb_H[1]))
    d_x_h = max(1.0, float(dbb_o[3] - dbb_o[1]))
    d_slant = float(donor_meta.get("slant_deg") or 0.0)
    delta_shear = math.tan(math.radians(eff_slant_deg)) - math.tan(math.radians(d_slant))
    scale_upper, scale_lower = src_metrics["cap_h"] / d_cap_h, src_metrics["x_h"] / d_x_h

    raw = extract_native_marks(d_tt, {"cap_top": float(dbb_H[3])}, allow_spacing=True)
    normed: dict[str, dict[str, list[list[Any]]]] = {"upper": {}, "lower": {}}
    prestacked: dict[str, dict[tuple[str, str], list[list[Any]]]] = {"upper": {}, "lower": {}}

    for case_k, s_fac, d_ref_h in (("upper", scale_upper, d_cap_h), ("lower", scale_lower, d_x_h)):
        for mname in ("acute", "grave", "circumflex", "tilde", "breve", "hookabove", "dotbelow"):
            cs = raw[case_k].get(mname) or raw["spacing"].get(mname)
            if not cs:
                continue
            bb = contours_bbox(cs)
            if not bb:
                continue
            cx, cy = 0.5 * (bb[0] + bb[2]), 0.5 * (bb[1] + bb[3])
            tcs = transform_contours(cs, sx=s_fac, sy=s_fac, shear_xy=delta_shear, dx=-cx, dy=-bb[1] if mname != "dotbelow" else -cy, pivot=(cx, cy))
            tbb = contours_bbox(tcs)
            if tbb:
                tcx = 0.5 * (tbb[0] + tbb[2])
                ty0 = 0.5 * (tbb[1] + tbb[3]) if mname == "dotbelow" else tbb[1]
                normed[case_k][mname] = transform_contours(tcs, dx=-tcx, dy=-ty0)

        for pair_key, (pre_ch, base_ch) in PRESTACKED_COMPOUNDS[case_k].items():
            pgn, bgn = d_cm.get(ord(pre_ch)), d_cm.get(ord(base_ch))
            if not has_glyph(d_tt, pgn) or not has_glyph(d_tt, bgn):
                continue
            b_bb = contours_bbox(extract_decomposed_contours(d_tt, bgn))
            if not b_bb:
                continue
            p_cs = extract_decomposed_contours(d_tt, pgn)
            raw_cs = [c for c in p_cs if (cbb := contours_bbox([c])) is not None and cbb[1] > b_bb[3] - 0.12 * (b_bb[3] - b_bb[1])]
            if not raw_cs or len(raw_cs) >= 8:
                continue
            rbb = contours_bbox(raw_cs)
            rh = (rbb[3] - rbb[1]) if rbb else 0.0
            if not rbb or rh < 0.22 * d_ref_h or rh > 0.85 * d_ref_h:
                continue
            bot_cs = [c for c in raw_cs if (contours_bbox([c]) or (0, 1e9, 0, 0))[1] <= rbb[1] + 0.20 * rh]
            bot_bb = contours_bbox(bot_cs) or rbb
            piv_x, piv_y = 0.5 * (bot_bb[0] + bot_bb[2]), rbb[1]
            prestacked[case_k][pair_key] = transform_contours(raw_cs, sx=s_fac, sy=s_fac, shear_xy=delta_shear, dx=-piv_x, dy=-piv_y, pivot=(piv_x, piv_y))

    d_tt.close()
    return normed, prestacked


def _compute_safe_weight_delta(cs: list[list[Any]], target_mark_t: float, upem: int, extra_delta: float = 0.0) -> float:
    bb = contours_bbox(cs)
    if not bb:
        return 0.0
    w, h = max(1.0, bb[2] - bb[0]), max(1.0, bb[3] - bb[1])
    sc = 192.0 / max(w, h)
    pad = 10.0 / sc
    pbb = (bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad)
    gw, gh = max(32, int(math.ceil((pbb[2] - pbb[0]) * sc)) + 2), max(32, int(math.ceil((pbb[3] - pbb[1]) * sc)) + 2)
    mat = _rasterize_binary(cs, pbb, sc, gw, gh)
    if mat.sum() < 12:
        return 0.0
    dist_fg = cv2.distanceTransform(mat, cv2.DIST_L2, 5) / sc
    vals = dist_fg[mat > 0]
    cur_t = float(np.percentile(vals, 92) * 2.0)
    interior = vals[vals > (1.5 / sc)]
    safe_half = float(np.percentile(interior if len(interior) else vals, 30))

    raw_delta = 0.5 * (target_mark_t - cur_t) + extra_delta
    if raw_delta < 0:
        delta_r = max(raw_delta, -0.40 * safe_half, -0.24 * cur_t)
    else:
        delta_r = min(raw_delta, 0.45 * cur_t, 0.035 * upem)
        if len(cs) >= 2:
            scs = sorted(cs, key=lambda c: (contours_bbox([c]) or (0, 0, 0, 0))[1])
            m0, m1 = _rasterize_binary([scs[0]], pbb, sc, gw, gh), _rasterize_binary(scs[1:], pbb, sc, gw, gh)
            if m0.sum() > 0 and m1.sum() > 0:
                min_gap = float((cv2.distanceTransform((1 - m0).astype(np.uint8), cv2.DIST_L2, 5) / sc)[m1 > 0].min())
                delta_r = min(delta_r, 0.28 * min_gap)
    return float(delta_r) if abs(delta_r) >= max(1.5, 0.002 * upem) else 0.0


def _prestacked_passes_gate(cs: list[list[Any]], mod: str, tone: str, ref_h: float, target_mark_t: float) -> bool:
    if len(cs) < 2:
        return False
    scs = sorted(cs, key=lambda c: (contours_bbox([c]) or (0, 1e9, 0, 0))[1])
    mbb, tbb = contours_bbox([scs[0]]), contours_bbox(scs[1:])
    if not mbb or not tbb:
        return False
    mw, mh = max(1.0, mbb[2] - mbb[0]), max(1.0, mbb[3] - mbb[1])
    tw, th = max(1.0, tbb[2] - tbb[0]), max(1.0, tbb[3] - tbb[1])
    dx_c = (0.5 * (tbb[0] + tbb[2]) - 0.5 * (mbb[0] + mbb[2])) / mw
    bb = contours_bbox(cs)
    sc = 128.0 / max(bb[2] - bb[0], bb[3] - bb[1], 1.0)
    pbb = (bb[0] - 8.0 / sc, bb[1] - 8.0 / sc, bb[2] + 8.0 / sc, bb[3] + 8.0 / sc)
    gw, gh = max(24, int(math.ceil((pbb[2] - pbb[0]) * sc)) + 2), max(24, int(math.ceil((pbb[3] - pbb[1]) * sc)) + 2)
    m0, m1 = _rasterize_binary([scs[0]], pbb, sc, gw, gh), _rasterize_binary(scs[1:], pbb, sc, gw, gh)
    if m0.sum() == 0 or m1.sum() == 0:
        return False
    gap = float((cv2.distanceTransform((1 - m0).astype(np.uint8), cv2.DIST_L2, 5) / sc)[m1 > 0].min())
    if gap < max(0.022 * ref_h, 0.14 * target_mark_t) or gap > 0.28 * ref_h:
        return False
    if mod == "breve" and ((tw / mw > 0.85 and tone in ("acute", "grave")) or abs(dx_c) > 0.35 or (tone == "grave" and dx_c > 0.08)):
        return False
    if tone == "tilde" and abs(dx_c) > 0.45:
        return False
    if mod == "circumflex" and tone == "grave" and dx_c > 0.35:
        return False
    return th / mh >= 0.45


def enforce_min_sdf_clearance(fixed_cs: list[list[Any]], moving_cs: list[list[Any]], min_clear_u: float, step_dir: tuple[float, float] = (0.0, 1.0), max_steps: int = 24) -> list[list[Any]]:
    fbb, mbb = contours_bbox(fixed_cs), contours_bbox(moving_cs)
    if not fbb or not mbb:
        return moving_cs
    nd = math.hypot(step_dir[0], step_dir[1])
    if nd < 1e-6 or mbb[1] - fbb[3] >= min_clear_u * 1.2:
        return moving_cs
    ux, uy = step_dir[0] / nd, step_dir[1] / nd
    pad = max(min_clear_u * 3.0, 40.0)
    ub = (min(fbb[0], mbb[0]) - pad, min(fbb[1], mbb[1]) - pad, max(fbb[2], mbb[2]) + pad * 2.0, max(fbb[3], mbb[3]) + pad * 3.0)
    sc = max(0.08, min(192.0 / max(ub[2] - ub[0], ub[3] - ub[1], 1.0), 3.5 / max(1.0, min_clear_u)))
    gw, gh = max(32, int(math.ceil((ub[2] - ub[0]) * sc)) + 2), max(32, int(math.ceil((ub[3] - ub[1]) * sc)) + 2)
    f_mat = _rasterize_binary(fixed_cs, ub, sc, gw, gh)
    if f_mat.sum() == 0:
        return moving_cs
    dist_map = cv2.distanceTransform((1 - f_mat).astype(np.uint8), cv2.DIST_L2, 5) / sc
    cur_cs, step_u = moving_cs, max(min_clear_u * 0.35, 1.5 / sc)
    for _ in range(max_steps):
        m_mat = _rasterize_binary(cur_cs, ub, sc, gw, gh)
        if m_mat.sum() == 0:
            break
        cur_min = float(dist_map[m_mat > 0].min())
        if cur_min >= min_clear_u:
            break
        delta = max(step_u, (min_clear_u - cur_min) * 0.85)
        cur_cs = transform_contours(cur_cs, dx=ux * delta, dy=uy * delta)
    return cur_cs


def _apply_chalk_edge_texture(cs: list[list[Any]], seed_key: str, amp_u: float) -> list[list[Any]]:
    if amp_u < 1.5:
        return cs
    rng = random.Random(f"chalk_{seed_key}")
    out = []
    for c in cs:
        pts = [(pt[0], pt[1]) for pt in c]
        if len(pts) < 3:
            out.append(c)
            continue
        dense = []
        step_target = max(amp_u * 2.0, 10.0)
        for i in range(len(pts)):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % len(pts)]
            segs = max(1, min(8, int(math.hypot(x1 - x0, y1 - y0) / step_target)))
            for k in range(segs):
                t = k / segs
                dense.append((x0 + (x1 - x0) * t + rng.uniform(-amp_u, amp_u), y0 + (y1 - y0) * t + rng.uniform(-amp_u, amp_u), "line", False, None))
        if len(dense) >= 3:
            out.append(dense)
    return out or cs


def _generate_speckle_cuts(
    cs: list[list[Any]],
    seed_key: str,
    ref_h: float,
    target_t: float,
    max_holes: int = 5,
    speckle_scale: float = 1.0,
) -> list[list[Any]]:
    """Generate deterministic micro-speckle polygons strictly inside thick ink regions of `cs`."""
    bb = contours_bbox(cs)
    if not bb:
        return []
    w, h = max(1.0, bb[2] - bb[0]), max(1.0, bb[3] - bb[1])
    sc = 96.0 / max(w, h)
    pad = 6.0 / sc
    pbb = (bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad)
    gw = max(20, int(math.ceil((pbb[2] - pbb[0]) * sc)) + 2)
    gh = max(20, int(math.ceil((pbb[3] - pbb[1]) * sc)) + 2)
    mat = _rasterize_binary(cs, pbb, sc, gw, gh)
    if mat.sum() < 20:
        return []
    dt = cv2.distanceTransform(mat, cv2.DIST_L2, 5) / sc
    min_safe = max(0.014 * ref_h, 0.24 * target_t, 2.2 / sc)
    ys, xs = np.where(dt >= min_safe)
    if len(ys) < 4:
        return []

    rng = random.Random(f"speckle_{seed_key}")
    cand_idx = list(range(len(ys)))
    rng.shuffle(cand_idx)
    chosen: list[tuple[float, float, float]] = []
    min_sep = max(0.055 * ref_h, 0.9 * target_t)
    for idx in cand_idx:
        py_im, px_im = int(ys[idx]), int(xs[idx])
        fx = pbb[0] + px_im / sc
        fy = pbb[1] + (gh - py_im) / sc
        if any(math.hypot(fx - ox, fy - oy) < min_sep for ox, oy, _ in chosen):
            continue
        r_max = float(dt[py_im, px_im])
        rad = min(0.32 * r_max, max(0.009 * ref_h, 0.13 * target_t) * speckle_scale)
        if rad >= max(2.2, 0.005 * ref_h):
            chosen.append((fx, fy, rad))
            if len(chosen) >= max_holes:
                break

    cuts: list[list[Any]] = []
    for cx, cy, rad in chosen:
        n_v = 5
        ang0 = rng.uniform(0.0, 2.0 * math.pi)
        poly = []
        # CW in TT (decreasing angle) so _build_glyph_from_contours_ops keeps uniform direction
        for k in range(n_v):
            ang = ang0 - k * (2.0 * math.pi / n_v)
            rk = rad * rng.uniform(0.65, 1.15)
            poly.append((cx + rk * math.cos(ang), cy + rk * math.sin(ang), "line", False, None))
        cuts.append(poly)
    return cuts


def _make_modulated_hookabove_m6(
    metrics: dict[str, Any],
    target_t: float,
    ref_h: float,
    mark_shear: float = 0.0,
    prof_params: dict[str, Any] | None = None,
) -> list[list[Any]]:
    pp = prof_params or PROFILE_DEFAULTS
    m_style = str(pp.get("mark_style") or "auto")
    w_mode = str(pp.get("weight_match_mode") or "standard")
    if m_style == "pixel_grid":
        px_u = float(pp.get("pixel_grid_step") or metrics.get("pixel_grid_step") or round(0.125 * metrics["cap_h"]))
        return make_pixel_grid_mark("hookabove", px_u, is_upper=True)

    stem = metrics["stem_w"]
    floor_u = float(pp.get("min_stroke_floor") or 0.038) * metrics["cap_h"]
    is_hair_true = w_mode == "hairline_true"
    is_hc = w_mode == "didone_contrast" or (metrics["is_high_contrast"] and not is_hair_true)

    if m_style in ("angular_geometric", "blackletter_nib"):
        t = max(target_t * 0.96, 0.56 * stem)
        w = min(max(t * 2.8, 0.24 * ref_h), 0.30 * ref_h)
        h = min(max(t * 3.0, 0.27 * ref_h), 0.32 * ref_h)
        t = min(t, 0.34 * w, 0.30 * h)
        cx_foot = 0.44 * w
        if m_style == "blackletter_nib":
            raw = [[
                (cx_foot - 0.45 * t, 0.0, "line", False, None), (cx_foot - 0.45 * t, 0.32 * h, "line", False, None),
                (0.70 * w, 0.44 * h, "line", False, None), (0.72 * w, 0.72 * h, "line", False, None),
                (0.48 * w, h - 0.85 * t, "line", False, None), (0.20 * w, 0.74 * h, "line", False, None),
                (0.02 * w, 0.78 * h, "line", False, None), (0.48 * w, h, "line", False, None),
                (0.98 * w, 0.74 * h, "line", False, None), (0.96 * w, 0.44 * h, "line", False, None),
                (cx_foot + 0.48 * t, 0.34 * h, "line", False, None), (cx_foot + 0.48 * t, 0.0, "line", False, None),
            ]]
        else:
            raw = [[
                (cx_foot - 0.46 * t, 0.0, "line", False, None), (cx_foot - 0.46 * t, 0.34 * h, "line", False, None),
                (0.96 * w - 0.90 * t, 0.46 * h, "line", False, None), (0.96 * w - 0.90 * t, h - 0.90 * t, "line", False, None),
                (0.04 * w + 0.90 * t, h - 0.90 * t, "line", False, None), (0.04 * w + 0.90 * t, 0.68 * h, "line", False, None),
                (0.04 * w, 0.68 * h, "line", False, None), (0.04 * w, 0.86 * h, "line", False, None),
                (0.20 * w, h, "line", False, None), (0.82 * w, h, "line", False, None),
                (0.96 * w, 0.86 * h, "line", False, None), (0.96 * w, 0.44 * h, "line", False, None),
                (cx_foot + 0.48 * t, 0.34 * h, "line", False, None), (cx_foot + 0.48 * t, 0.0, "line", False, None),
            ]]
    elif not is_hc:
        if is_hair_true:
            t = max(floor_u, min(target_t, 0.98 * stem))
        else:
            t = max(target_t * 0.96, 0.54 * stem)
        w = min(max(t * 2.65, 0.21 * ref_h), 0.28 * ref_h)
        h = min(max(t * 2.85, 0.23 * ref_h), 0.30 * ref_h)
        t = min(t, 0.34 * w, 0.30 * h)
        cx_foot = 0.42 * w
        raw = [[
            (cx_foot - 0.46 * t, 0.0, "line", True, None), (cx_foot - 0.46 * t, 0.22 * h, "line", True, None),
            (cx_foot - 0.46 * t, 0.36 * h, None, False, None), (0.74 * w, 0.45 * h, "qcurve", True, None),
            (0.96 * w, 0.56 * h, None, False, None), (0.96 * w, 0.74 * h, "qcurve", True, None),
            (0.96 * w, h, None, False, None), (0.49 * w, h, "qcurve", True, None),
            (0.03 * w, h, None, False, None), (0.03 * w, 0.68 * h, "qcurve", True, None),
            (0.03 * w + 0.88 * t, 0.68 * h, "line", True, None), (0.24 * w, 0.82 * h, None, False, None),
            (0.49 * w, h - 0.88 * t, "qcurve", True, None), (0.96 * w - 0.92 * t, h - 0.88 * t, None, False, None),
            (0.96 * w - 0.92 * t, 0.72 * h, "qcurve", True, None), (0.96 * w - 0.92 * t, 0.54 * h, None, False, None),
            (cx_foot + 0.52 * t, 0.40 * h, "qcurve", True, None), (cx_foot + 0.52 * t, 0.26 * h, "line", True, None),
            (cx_foot + 0.52 * t, 0.0, "line", True, None),
        ]]
    else:
        t_thick = max(target_t * 1.05, 0.62 * stem)
        t_thin = max(metrics["bar_h"], 0.26 * stem, floor_u)
        w = min(max(t_thick * 2.45, 0.20 * ref_h), 0.27 * ref_h)
        h = min(max(t_thick * 2.75, 0.23 * ref_h), 0.30 * ref_h)
        t_thick = min(t_thick, 0.34 * w, 0.30 * h)
        t_thin = min(t_thin, t_thick * 0.75)
        cx_foot = 0.42 * w
        raw = [[
            (cx_foot - 0.48 * t_thin, 0.0, "line", True, None), (cx_foot - 0.48 * t_thin, 0.24 * h, "line", True, None),
            (cx_foot - 0.42 * t_thin, 0.37 * h, None, False, None), (0.72 * w, 0.46 * h, "qcurve", True, None),
            (0.96 * w, 0.58 * h, None, False, None), (0.96 * w, 0.75 * h, "qcurve", True, None),
            (0.96 * w, h, None, False, None), (0.49 * w, h, "qcurve", True, None),
            (0.03 * w, h, None, False, None), (0.03 * w, 0.69 * h, "qcurve", True, None),
            (0.03 * w + 0.90 * t_thick, 0.69 * h, "line", True, None), (0.24 * w, 0.83 * h, None, False, None),
            (0.49 * w, h - 0.88 * t_thick, "qcurve", True, None), (0.96 * w - 0.88 * t_thick, h - 0.88 * t_thick, None, False, None),
            (0.96 * w - 0.88 * t_thick, 0.72 * h, "qcurve", True, None), (0.96 * w - 0.88 * t_thick, 0.54 * h, None, False, None),
            (cx_foot + 0.52 * t_thin, 0.41 * h, "qcurve", True, None), (cx_foot + 0.52 * t_thin, 0.26 * h, "line", True, None),
            (cx_foot + 0.52 * t_thin, 0.0, "line", True, None),
        ]]
    bb = contours_bbox(raw)
    # Anchor horizontal origin slightly toward the foot stem (0.45*w) so narrow bases (ỉ/Ỉ/Ử) stay optically centered
    cx = bb[0] + 0.45 * (bb[2] - bb[0])
    return ensure_cw(transform_contours(raw, shear_xy=mark_shear, dx=-cx, dy=-bb[1], pivot=(cx, bb[1])))


def _make_dcroat_bar_m6(
    b_cs: list[list[Any]],
    b_bb: tuple[float, float, float, float],
    is_upper: bool,
    metrics: dict[str, Any],
    tan_s: float = 0.0,
    gcfg: dict[str, Any] | None = None,
    prof_params: dict[str, Any] | None = None,
) -> list[Any]:
    gcfg = gcfg or {}
    pp = prof_params or PROFILE_DEFAULTS
    d_mode = str(pp.get("dcroat_mode") or "standard")
    w_mode = str(pp.get("weight_match_mode") or "standard")
    max_cap_frac = float(pp.get("dcroat_max_cap_frac") or 0.16)
    floor_u = float(pp.get("min_stroke_floor") or 0.038) * metrics["cap_h"]
    stem, cap_h, bh = metrics["stem_w"], metrics["cap_h"], metrics["bar_h"]

    if d_mode == "hairline_serif" or w_mode == "didone_contrast":
        bh = max(floor_u * 0.90, min(bh * 0.88, 0.26 * stem))
    elif w_mode == "hairline_true":
        bh = max(floor_u, min(bh, 0.86 * stem))
    elif d_mode == "hollow":
        wall_w = float(metrics.get("hollow_wall_w") or 0.036 * cap_h)
        bh = max(3.4 * wall_w, min(max_cap_frac * cap_h, max(bh, 0.14 * cap_h)))
    elif d_mode == "heavy_slab" or w_mode == "heavy_match":
        bh = max(bh * 0.82, min(0.84 * stem, max_cap_frac * cap_h))
    else:
        bh = min(bh, 0.78 * stem, max_cap_frac * cap_h)

    bh *= float(pp.get("dcroat_bar_thickness_mult") or 1.0)
    base_h, base_w = max(1.0, b_bb[3] - b_bb[1]), max(1.0, b_bb[2] - b_bb[0])
    treat_as_cap_d = is_upper or (not metrics["d_has_ascender"])
    y_frac = pp.get("dcroat_y_frac")
    if y_frac is None:
        y_frac = gcfg.get("dcroat_y_frac")

    is_cond = d_mode == "condensed" or metrics["cond_sx"] < 0.85
    if treat_as_cap_d:
        y_mid = b_bb[1] + (float(y_frac) if y_frac is not None else 0.51) * base_h
        runs = horizontal_slice_runs(b_cs, y_mid)
        sx0, sx1 = runs[0] if runs else (b_bb[0], b_bb[0] + stem)
        ext_l = (0.42 if is_cond else 0.68) * stem
        ext_r = (0.44 if is_cond else 0.66) * stem
        if len(runs) >= 2:
            ext_r = min(ext_r, (0.36 if is_cond else 0.42) * max(0.0, runs[1][0] - sx1))
        x0, x1 = sx0 - ext_l, sx1 + ext_r
    else:
        y_mid = b_bb[1] + float(y_frac) * base_h if y_frac is not None else (metrics["x_top"] + 0.46 * (b_bb[3] - metrics["x_top"]))
        runs = horizontal_slice_runs(b_cs, y_mid)
        sx0, sx1 = runs[-1] if runs else (b_bb[2] - stem, b_bb[2])
        ext_l = (0.42 if is_cond else 0.62) * stem
        ext_r = (0.40 if is_cond else 0.58) * stem
        if len(runs) >= 2:
            ext_l = min(ext_l, (0.36 if is_cond else 0.42) * max(0.0, sx0 - runs[-2][1]))
        x0, x1 = sx0 - ext_l, sx1 + ext_r

    x0 = min(x0, b_bb[0] + 0.45 * base_w) if treat_as_cap_d else max(x0, b_bb[0] + 0.25 * base_w)
    if d_mode == "pixel_grid":
        px_u = float(pp.get("pixel_grid_step") or metrics.get("pixel_grid_step") or round(0.125 * cap_h))
        bh = max(px_u, round(bh / px_u) * px_u)
        y0 = round((y_mid - 0.5 * bh) / px_u) * px_u
        y1 = y0 + bh
        x0 = math.floor(x0 / px_u) * px_u
        x1 = math.ceil(x1 / px_u) * px_u
        return ensure_cw([[(x0, y0, "line", False, None), (x0, y1, "line", False, None), (x1, y1, "line", False, None), (x1, y0, "line", False, None)]])[0]

    y0, y1 = y_mid - 0.5 * bh, y_mid + 0.5 * bh
    dx_half = 0.5 * bh * tan_s
    if d_mode == "blackletter_diamond":
        bevel = min(0.45 * bh, 0.20 * max(1.0, x1 - x0))
        bar = [
            (x0, y_mid, "line", False, None), (x0 + bevel, y1, "line", False, None),
            (x1, y1, "line", False, None), (x1 - bevel, y0, "line", False, None),
        ]
    else:
        bar = [(x0 - dx_half, y0, "line", False, None), (x0 + dx_half, y1, "line", False, None), (x1 + dx_half, y1, "line", False, None), (x1 - dx_half, y0, "line", False, None)]
    return ensure_cw([bar])[0]


def _make_horn_m6(
    base_ch: str,
    b_cs: list[list[Any]],
    b_bb: tuple[float, float, float, float],
    metrics: dict[str, Any],
    target_t: float,
    tan_s: float = 0.0,
    gcfg: dict[str, Any] | None = None,
    prof_params: dict[str, Any] | None = None,
    target_top_y: float | None = None,
) -> tuple[list[list[Any]], float]:
    gcfg = gcfg or {}
    pp = prof_params or PROFILE_DEFAULTS
    h_attach = str(pp.get("horn_attach") or "standard")
    w_mode = str(pp.get("weight_match_mode") or "standard")
    floor_u = float(pp.get("min_stroke_floor") or 0.038) * metrics["cap_h"]
    stem = metrics["stem_w"]
    base_h, base_w = max(1.0, b_bb[3] - b_bb[1]), max(1.0, b_bb[2] - b_bb[0])
    is_round_o = base_ch in ("O", "o")

    h_dx = float(pp.get("horn_dx") or 0.0)
    h_dy = float(pp.get("horn_dy") or 0.0)
    h_sc = float(pp.get("horn_scale") or 1.0)

    if h_attach == "pixel_grid":
        px_u = float(pp.get("pixel_grid_step") or metrics.get("pixel_grid_step") or round(0.125 * metrics["cap_h"]))
        grid = [[0, 1, 1], [1, 1, 0]]
        raw_px = _bitmap_to_px_contours(grid, px_u)
        ax = round((b_bb[2] - px_u + h_dx) / px_u) * px_u
        ay = round((b_bb[3] - px_u + h_dy) / px_u) * px_u
        placed = ensure_cw(transform_contours(raw_px, dx=ax, dy=ay))
        pbb = contours_bbox(placed)
        return placed, max(0.0, (pbb[2] - b_bb[2]) if pbb else px_u)

    if h_attach == "calligraphic_exit" and not is_round_o:
        y_frac = 0.86
    elif h_attach == "tight_condensed":
        y_frac = 0.78 if is_round_o else 0.84
        h_dx -= 0.04 * base_w
    else:
        y_frac = 0.74 if is_round_o else (0.87 if metrics["tip_roundness"] >= 1.5 else 0.82)

    attach_y = b_bb[1] + y_frac * base_h + h_dy
    slice_rxs: list[float] = []
    slice_walls: list[float] = []
    for dy_probe in (-0.02 * base_h, 0.0, 0.02 * base_h):
        r_probe = horizontal_slice_runs(b_cs, attach_y + dy_probe)
        if r_probe:
            rx0_p, rx_p = r_probe[-1]
            slice_rxs.append(float(rx_p))
            slice_walls.append(max(stem * 0.35, float(rx_p - rx0_p)))
    if slice_rxs:
        rx = float(np.median(slice_rxs))
        wall_w = float(np.median(slice_walls))
    else:
        rx, wall_w = b_bb[2] - (0.09 if is_round_o else 0.03) * base_w, stem
    embed_in = min(0.38 * stem, 0.45 * wall_w)
    attach_x = rx - embed_in + h_dx

    if h_attach == "didone_ball" or w_mode == "didone_contrast":
        ht_neck = max(metrics["bar_h"], 0.25 * stem, floor_u)
        ht_bulb = max(target_t * 1.10, 0.75 * stem)
    elif w_mode == "hairline_true":
        ht_neck = max(floor_u, 0.88 * stem)
        ht_bulb = max(floor_u, 1.00 * stem)
    elif h_attach == "hollow":
        hw_wall = float(metrics.get("hollow_wall_w") or 0.036 * metrics["cap_h"])
        ht_neck = max(3.4 * hw_wall, target_t * 1.05)
        ht_bulb = max(3.6 * hw_wall, ht_neck * 1.05)
    else:
        ht_neck = max(target_t * 1.02, min(0.76 * stem, max(0.50 * stem, target_t)))
        ht_bulb = ht_neck

    ref_top_y = float(target_top_y) if target_top_y is not None else float(b_bb[3])
    hh = max(ht_bulb * 1.50, (ref_top_y + 0.035 * base_h) - attach_y) * h_sc
    cond_f = 0.84 if (h_attach == "tight_condensed" or metrics["cond_sx"] < 0.85) else 1.0
    min_vis_protrude = max(0.65 * ht_bulb, 0.08 * base_h)
    hw_base = max(ht_bulb * 1.90, min(0.30 * base_h, 0.24 * base_w)) * cond_f * h_sc
    # Ensure horn visibly clears the right edge of the stem even on heavy/condensed/script bases
    hw = max(hw_base, (rx - attach_x) + min_vis_protrude)

    if h_attach in ("angular_chamfer", "blackletter_nib"):
        raw = [[
            (-0.28 * ht_neck, -0.40 * ht_neck, "line", False, None),
            (0.62 * hw, -0.10 * ht_neck, "line", False, None),
            (1.02 * hw, 0.44 * hh, "line", False, None),
            (1.02 * hw, 0.96 * hh, "line", False, None),
            (0.52 * hw, hh, "line", False, None),
            (0.42 * hw, 0.68 * hh, "line", False, None),
            (0.60 * hw, 0.48 * hh, "line", False, None),
            (0.44 * hw, 0.22 * hh, "line", False, None),
            (-0.32 * ht_neck, 0.24 * ht_neck, "line", False, None),
        ]]
    else:
        tip_r = 0.42 * ht_bulb * (1.12 if (metrics["is_high_contrast"] or metrics["tip_roundness"] < 0.70) else 0.92)
        raw = [[
            (-0.32 * ht_neck, -0.44 * ht_neck, "line", False, None), (0.58 * hw, -0.18 * ht_neck, None, False, None),
            (1.00 * hw, 0.42 * hh, "qcurve", True, None), (1.06 * hw, 0.88 * hh, None, False, None),
            (0.76 * hw, hh, "qcurve", True, None), (0.52 * hw, hh, None, False, None),
            (0.46 * hw, hh - tip_r, "qcurve", True, None), (0.64 * hw, 0.56 * hh, None, False, None),
            (0.46 * hw, 0.24 * hh, "qcurve", True, None), (0.24 * hw, 0.14 * ht_neck, None, False, None),
            (-0.35 * ht_neck, 0.26 * ht_neck, "qcurve", True, None),
        ]]
    shear_damp = max(0.65, 1.0 - 0.025 * max(0.0, abs(float(metrics["slant_deg"])) - 6.0))
    horn_shear = shear_damp * tan_s
    placed = ensure_cw(transform_contours(raw, shear_xy=horn_shear, dx=attach_x, dy=attach_y, pivot=(0.0, 0.0)))
    pbb = contours_bbox(placed)
    return placed, max(0.0, pbb[2] - b_bb[2])


def _get_base_contours(tt: TTFont, base_ch: str, marks: list[str], metrics: dict[str, Any]) -> tuple[list[list[Any]], float]:
    cm = tt.getBestCmap() or {}
    hmtx = tt["hmtx"]
    gname = cm.get(ord(base_ch))
    if not gname:
        raise KeyError(f"Base char {base_ch!r} missing in source cmap")
    adv = float(hmtx[gname][0])
    top_marks = [m for m in marks if m in ("acute", "grave", "hookabove", "tilde", "circumflex", "breve")]
    if base_ch == "i" and top_marks:
        if metrics["has_dotlessi"]:
            di = cm[0x0131]
            return extract_decomposed_contours(tt, di), float(hmtx[di][0])
        cs = extract_decomposed_contours(tt, gname)
        if len(cs) >= 2:
            # Drop the entire upper tittle cluster (outer + any inner hollow contour) above the stem
            bbs = [(contours_bbox([c]) or (0.0, 0.0, 0.0, 0.0), c) for c in cs]
            stem_ref = max(bbs, key=lambda item: (item[0][3] - item[0][1]))
            stem_top = stem_ref[0][3]
            kept = [c for bb, c in bbs if bb[1] < stem_top - 2.0]
            if kept and len(kept) < len(cs):
                return kept, adv
            return sorted(cs, key=lambda c: (contours_bbox([c]) or (0, 0, 0, 0))[1])[:-1], adv
    return extract_decomposed_contours(tt, gname), adv


# ==============================================================================
# Core Localization Runner (with Recipe Overrides & SFNT / ASS Persistence)
# ==============================================================================

def _finalize_patched_font(
    work_path: str,
    work_idx: int,
    out_path: str,
    new_family_name: str,
    new_glyphs: dict[int, tuple[str, Any, int]],
    base_map: dict[int, int],
    all_caps_aliases: dict[int, int] | None = None,
    keep_style_flags: bool = False,
    compat_word: bool = False,
    autokern_horn: bool = False,
) -> None:
    tt = TTFont(work_path, fontNumber=work_idx, recalcBBoxes=False)
    is_cff = "CFF " in tt and "glyf" not in tt
    hmtx = tt["hmtx"]
    gorder = list(tt.getGlyphOrder())

    orig_winA, orig_winD = int(tt["OS/2"].usWinAscent), int(tt["OS/2"].usWinDescent)
    orig_hheaA, orig_hheaD = int(tt["hhea"].ascent), int(tt["hhea"].descent)

    if is_cff:
        cff = tt["CFF "].cff
        cff.desubroutinize()
        top = cff.topDictIndex[0]
        cs_table = top.CharStrings
        cs_index = cs_table.charStringsIndex
        glyf = None
    else:
        glyf = tt["glyf"]

    cp_to_new_gname: dict[int, str] = {}
    base_gname_to_new_gnames: dict[str, list[str]] = {}
    horn_cps = {ord(c) for c in "ƠỜỚỞỠỢơờớởỡợƯỪỨỬỮỰưừứửữự"}
    horn_gnames: set[str] = set()
    cm = tt.getBestCmap() or {}

    for cp, (gname, glyph_obj, adv_w) in new_glyphs.items():
        if is_cff:
            if gname in cs_table.charStrings:
                cs_table[gname] = glyph_obj
            else:
                top.charset.append(gname)
                cs_table.charStrings[gname] = len(cs_index)
                cs_index.append(glyph_obj)
                gorder.append(gname)
            bp = BoundsPen(None)
            glyph_obj.draw(bp)
            lsb = int(round(bp.bounds[0])) if bp.bounds else 0
        else:
            if gname not in glyf:
                gorder.append(gname)
            glyf[gname] = glyph_obj
            glyph_obj.recalcBounds(glyf)
            base_off = 0
            bcp_lsb = base_map.get(cp)
            if bcp_lsb and bcp_lsb in cm:
                bg_lsb = cm[bcp_lsb]
                if bg_lsb in glyf and bg_lsb in hmtx.metrics and glyf[bg_lsb].numberOfContours != 0:
                    # Never call recalcBounds on an untouched source base glyph (mutating glyf[bg_lsb].xMin shifts base glyph rendering in FreeType/libass)
                    base_off = int(hmtx[bg_lsb][1]) - int(getattr(glyf[bg_lsb], "xMin", 0))
            lsb = int(getattr(glyph_obj, "xMin", 0)) + base_off
        hmtx[gname] = (int(round(adv_w)), lsb)
        cp_to_new_gname[cp] = gname
        if cp in horn_cps:
            horn_gnames.add(gname)
        bcp = base_map.get(cp)
        if bcp and bcp in cm:
            base_gname_to_new_gnames.setdefault(cm[bcp], []).append(gname)

    if all_caps_aliases:
        for low_cp, up_cp in all_caps_aliases.items():
            if up_cp in cp_to_new_gname:
                cp_to_new_gname[low_cp] = cp_to_new_gname[up_cp]

    tt.setGlyphOrder(gorder)
    if "maxp" in tt:
        tt["maxp"].numGlyphs = len(gorder)

    for sub in tt["cmap"].tables:
        if sub.isUnicode():
            for cp, gname in cp_to_new_gname.items():
                sub.cmap[cp] = gname

    # GPOS kerning propagation: exclude protruding right-horn glyphs from ClassDef1 (left side)
    if "GPOS" in tt and getattr(tt["GPOS"].table, "LookupList", None):
        for lookup in tt["GPOS"].table.LookupList.Lookup:
            if lookup.LookupType != 2:
                continue
            for st in lookup.SubTable:
                if getattr(st, "Format", None) == 2:
                    for bgn, ngns in base_gname_to_new_gnames.items():
                        if bgn in st.ClassDef1.classDefs:
                            cls1 = st.ClassDef1.classDefs[bgn]
                            for ng in ngns:
                                if ng in horn_gnames:
                                    continue
                                st.ClassDef1.classDefs[ng] = cls1
                                if ng not in st.Coverage.glyphs:
                                    st.Coverage.glyphs.append(ng)
                        if bgn in st.ClassDef2.classDefs:
                            cls2 = st.ClassDef2.classDefs[bgn]
                            for ng in ngns:
                                st.ClassDef2.classDefs[ng] = cls2
                    st.Coverage.glyphs = sorted(set(st.Coverage.glyphs), key=tt.getGlyphID)
                elif getattr(st, "Format", None) == 1 and hasattr(st, "Coverage") and hasattr(st, "PairSet"):
                    cov_map = {g: i for i, g in enumerate(st.Coverage.glyphs)}
                    for bgn, ngns in base_gname_to_new_gnames.items():
                        if bgn in cov_map:
                            ps = st.PairSet[cov_map[bgn]]
                            for ng in ngns:
                                if ng in horn_gnames:
                                    continue
                                if ng not in cov_map:
                                    st.Coverage.glyphs.append(ng)
                                    st.PairSet.append(copy.deepcopy(ps))
                                    cov_map[ng] = len(st.Coverage.glyphs) - 1
                    paired = sorted(zip(st.Coverage.glyphs, st.PairSet), key=lambda kv: tt.getGlyphID(kv[0]))
                    st.Coverage.glyphs = [k for k, _ in paired]
                    st.PairSet = [v for _, v in paired]

    if "kern" in tt:
        for kt in tt["kern"].kernTables:
            if not hasattr(kt, "kernTable"):
                continue
            new_pairs = {}
            for (g1, g2), val in kt.kernTable.items():
                if g1 in base_gname_to_new_gnames:
                    for ng1 in base_gname_to_new_gnames[g1]:
                        if ng1 not in horn_gnames:
                            new_pairs[(ng1, g2)] = val
                if g2 in base_gname_to_new_gnames:
                    for ng2 in base_gname_to_new_gnames[g2]:
                        new_pairs[(g1, ng2)] = val
            kt.kernTable.update(new_pairs)

    if not keep_style_flags:
        # Normalize weight to Regular (400) so libass Bold=0 never faux-emboldens,
        # while preserving OS/2.fsSelection ITALIC (0x0001) and head.macStyle (0x02)
        # so FreeType/libass hinting & kerning match original italic faces (e.g. Cabin Bold Italic).
        orig_fs = int(tt["OS/2"].fsSelection)
        orig_mac = int(tt["head"].macStyle)
        is_italic_flag = bool(orig_fs & 0x0001) or bool(orig_mac & 0x02)
        tt["OS/2"].usWeightClass = 400
        new_fs = orig_fs & ~(0x0020 | 0x0200 | 0x0040)
        if is_italic_flag:
            new_fs |= 0x0001
            tt["head"].macStyle = (orig_mac & ~0x01) | 0x02
        else:
            new_fs &= ~0x0001
            new_fs |= 0x0040
            tt["head"].macStyle = orig_mac & ~(0x01 | 0x02)
        tt["OS/2"].fsSelection = new_fs
        sub_name = "Regular"
        for rec in tt["name"].names:
            if rec.nameID in (2, 17):
                rec.string = "Regular"
    else:
        sub_name = tt["name"].getDebugName(2) or "Regular"

    ps_safe = "".join(c for c in new_family_name if c.isalnum())
    ps_full = f"{ps_safe}-{sub_name}".replace(" ", "")
    for rec in tt["name"].names:
        if rec.nameID in (1, 16):
            rec.string = new_family_name
        elif rec.nameID in (4, 18):
            rec.string = f"{new_family_name} {sub_name}".strip()
        elif rec.nameID == 6:
            rec.string = ps_full

    if is_cff:
        cff.fontNames = [ps_full]
        top.FamilyName = new_family_name
        top.FullName = f"{new_family_name} {sub_name}".strip()

    try:
        import font_vi_qa
        font_vi_qa.fix_windows_compat(tt, compat_word=compat_word)
    except Exception:
        pass
    if autokern_horn:
        try:
            import font_vi_geometry
            font_vi_geometry.autokern_horn_pairs(tt)
        except Exception:
            pass

    if not compat_word:
        assert int(tt["OS/2"].usWinAscent) == orig_winA
        assert int(tt["OS/2"].usWinDescent) == orig_winD
    assert int(tt["hhea"].ascent) == orig_hheaA
    assert int(tt["hhea"].descent) == orig_hheaD

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    tt.save(out_path)
    tt.close()


def run_localization_m7(
    orig_path: str,
    face_idx: int,
    out_path: str,
    new_family_name: str,
    target_chars: set[str],
    db_path: Path,
    recipe: dict[str, Any] | None = None,
    keep_style_flags: bool = False,
    profile: str | None = None,
    compat_word: bool = False,
    autokern_horn: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    rec = copy.deepcopy(recipe) if recipe else default_recipe()
    if profile:
        rec["profile"] = profile
    gcfg = rec.setdefault("global", {})
    marks_cfg = rec.setdefault("marks", {})
    glyphs_cfg = rec.setdefault("glyphs", {})

    src_meta = _lookup_or_extract_src_meta(orig_path, face_idx, db_path)

    with tempfile.TemporaryDirectory(prefix="vi_patch_work_") as td:
        work_path, work_idx = _prepare_working_sfnt(orig_path, face_idx, td)
        tt = TTFont(work_path, fontNumber=work_idx, recalcBBoxes=False)
        is_cff = "CFF " in tt and "glyf" not in tt
        if is_cff:
            tt["CFF "].cff.desubroutinize()

        metrics = _measure_metrics_m7(tt, work_path, work_idx, src_meta=src_meta, slant_override=gcfg.get("slant_override_deg"))
        analysis = analyze_font_profile(tt, metrics, src_meta=src_meta)
        req_profile = str(rec.get("profile") or "auto")
        resolved_profile, eff_p = resolve_profile_params(req_profile, rec, analysis=analysis)

        upem = metrics["upem"]
        raw_slant = float(metrics["slant_deg"])
        if gcfg.get("slant_override_deg") is not None:
            slant_deg = float(gcfg["slant_override_deg"])
        else:
            slant_follow = float(eff_p.get("slant_follow", 1.0))
            slant_deg = raw_slant * slant_follow if abs(raw_slant) < 6.0 or slant_follow > 0.0 else raw_slant
        tan_s = math.tan(math.radians(slant_deg))
        max_m_slant = float(eff_p.get("max_mark_slant_deg") or 18.0)
        eff_mark_slant = min(max_m_slant, abs(slant_deg)) * math.copysign(1.0, slant_deg) if abs(slant_deg) > 0.1 else 0.0
        mark_shear = math.tan(math.radians(eff_mark_slant))

        is_all_caps = metrics["case_mode"] == "all_caps"
        hollow_mode = str(eff_p.get("hollow_mode") or "none")
        texture_mode = str(eff_p.get("texture_mode") or "none")
        is_hollow = hollow_mode == "outline_match"
        is_distressed = texture_mode != "none"
        donor_policy = str(eff_p.get("donor_policy") or "dna_best")
        stack_layout = str(eff_p.get("stack_layout") or "vertical")
        w_mode = str(eff_p.get("weight_match_mode") or "standard")
        is_pixel_mode = (eff_p.get("mark_style") == "pixel_grid") or (donor_policy == "pixel_synth")
        px_u = float(eff_p.get("pixel_grid_step") or metrics.get("pixel_grid_step") or round(0.125 * metrics["cap_h"]))
        hollow_wall_w = float(metrics.get("hollow_wall_w") or 0.036 * metrics["cap_h"])
        raw_sdx = eff_p.get("hollow_shadow_dx", "auto")
        raw_sdy = eff_p.get("hollow_shadow_dy", "auto")
        eff_shadow_dx = float(metrics.get("hollow_shadow_dx") or 0.0) if str(raw_sdx).lower() == "auto" else float(raw_sdx)
        eff_shadow_dy = float(metrics.get("hollow_shadow_dy") or 0.0) if str(raw_sdy).lower() == "auto" else float(raw_sdy)
        if not is_hollow:
            eff_shadow_dx, eff_shadow_dy = 0.0, 0.0
        speckle_scale = float(metrics.get("speckle_size_scale") or 1.0)
        disable_iso_offset = (w_mode in ("didone_contrast", "hairline_true")) or is_hollow or is_pixel_mode
        tex_amp_factor = min(0.020, max(0.011, 0.007 * float(metrics.get("edge_roughness") or 1.8))) * speckle_scale

        native_bank = extract_native_marks(tt, metrics, allow_spacing=True)
        for scope in ("upper", "lower", "spacing"):
            if "acute" not in native_bank[scope] and "grave" in native_bank[scope]:
                m_ac = _mirror_horizontal_mark(native_bank[scope]["grave"], tan_s=mark_shear)
                native_bank[scope]["acute"] = m_ac if is_distressed else ensure_cw(m_ac)
            elif "grave" not in native_bank[scope] and "acute" in native_bank[scope]:
                m_gr = _mirror_horizontal_mark(native_bank[scope]["acute"], tan_s=mark_shear)
                native_bank[scope]["grave"] = m_gr if is_distressed else ensure_cw(m_gr)

        target_mark_t = _compute_target_mark_thickness(metrics, native_bank, prof_params=eff_p)
        stacked_target_t = 0.85 * target_mark_t

        # Effective horizontal scale: avoid double-applying cond_sx on condensed_narrow
        g_msx = float(eff_p.get("mark_scale_x") or 1.0)
        g_msy = float(eff_p.get("mark_scale_y") or 1.0)
        if resolved_profile != "condensed_narrow" and "mark_scale_x" not in (rec.get("profile_overrides") or {}):
            eff_msx = g_msx * float(metrics.get("cond_sx") or 1.0)
        else:
            eff_msx = g_msx

        donor: dict[str, Any] = {"family_id1": "parametric_synth", "face_uid": "parametric", "dna_sim": None}
        donor_bank: dict[str, dict[str, list[list[Any]]]] = {"upper": {}, "lower": {}}
        raw_prestacked: dict[str, dict[tuple[str, str], list[list[Any]]]] = {"upper": {}, "lower": {}}

        if donor_policy == "dna_best" or (gcfg.get("donor_path") and Path(str(gcfg["donor_path"])).exists() and donor_policy != "pixel_synth"):
            if gcfg.get("donor_path") and Path(str(gcfg["donor_path"])).exists():
                donor = _lookup_or_extract_src_meta(str(gcfg["donor_path"]), int(gcfg.get("donor_face_idx") or 0), db_path)
                donor.setdefault("dna_sim", None)
            elif db_path.exists():
                donor = find_blind_donor(src_meta, db_path)
                gcfg["donor_path"] = donor["primary_path"]
                gcfg["donor_face_idx"] = int(donor.get("face_idx") or 0)
            if donor.get("primary_path") and Path(str(donor["primary_path"])).exists():
                donor_bank, raw_prestacked = _extract_donor_marks(
                    donor["primary_path"], int(donor.get("face_idx") or 0), donor, metrics, eff_mark_slant
                )

        ff_tasks: dict[str, dict[str, Any]] = {}
        donor_mark_origin: dict[tuple[str, str], list[list[Any]]] = {}
        global_w_delta = float(gcfg.get("mark_weight_delta") or 0.0)

        if donor_policy == "dna_best":
            for case_k in ("upper", "lower"):
                donor_case_k = "upper" if is_all_caps else case_k
                nat_src = native_bank.get("upper" if is_all_caps else case_k, {})
                for mname, d_cs in donor_bank.get(donor_case_k, {}).items():
                    if mname in nat_src or mname in native_bank.get("spacing", {}):
                        continue
                    d_cs_cw = ensure_cw(d_cs)
                    donor_mark_origin[(case_k, mname)] = d_cs_cw
                    m_w_delta = float(marks_cfg.get(mname, {}).get("weight_delta") or 0.0) + global_w_delta
                    if not disable_iso_offset or abs(m_w_delta) >= 1.5:
                        t_goal = 0.90 * target_mark_t if mname in ("circumflex", "breve") else target_mark_t
                        delta_r = m_w_delta if disable_iso_offset else _compute_safe_weight_delta(d_cs_cw, t_goal, upem, extra_delta=m_w_delta)
                        if w_mode == "hairline_true" and delta_r < 0:
                            delta_r = 0.0
                        if abs(delta_r) >= 1.5:
                            ff_tasks[f"m:{case_k}:{mname}"] = {"op": "offset", "delta_r": delta_r, "contours_ops": _contours_to_cubic_ops_list(d_cs_cw)}

        pre_origin: dict[tuple[str, tuple[str, str]], list[list[Any]]] = {}
        if not bool(eff_p.get("disable_prestacked", False)) and donor_policy == "dna_best":
            for case_k in ("upper", "lower"):
                donor_case_k = "upper" if is_all_caps else case_k
                ref_h = metrics["cap_h"] if (case_k == "upper" or is_all_caps) else metrics["x_h"]
                for pkey, p_cs in raw_prestacked.get(donor_case_k, {}).items():
                    if stack_layout == "compact_side" and pkey[0] == "circumflex" and pkey[1] in ("acute", "grave", "hookabove"):
                        continue
                    p_cs_cw = ensure_cw(p_cs)
                    pbb_chk = contours_bbox(p_cs_cw)
                    if stack_layout in ("compact_side", "compact_vertical") and pbb_chk and (pbb_chk[3] - pbb_chk[1]) > 0.42 * ref_h:
                        continue
                    if not _prestacked_passes_gate(p_cs_cw, pkey[0], pkey[1], ref_h, stacked_target_t):
                        continue
                    pre_origin[(case_k, pkey)] = p_cs_cw
                    if not disable_iso_offset or abs(global_w_delta) >= 1.5:
                        delta_r = global_w_delta if disable_iso_offset else _compute_safe_weight_delta(p_cs_cw, stacked_target_t, upem, extra_delta=global_w_delta)
                        if w_mode == "hairline_true" and delta_r < 0:
                            delta_r = 0.0
                        if abs(delta_r) >= 1.5:
                            ff_tasks[f"pre:{case_k}:{pkey[0]}_{pkey[1]}"] = {"op": "offset", "delta_r": delta_r, "contours_ops": _contours_to_cubic_ops_list(p_cs_cw)}

        cm = tt.getBestCmap() or {}
        if bool(eff_p.get("eth_verify", True)):
            has_valid_eth = _eth_matches_D(tt, cm)
        else:
            has_valid_eth = bool(
                0x00D0 in cm
                and has_glyph(tt, cm[0x00D0])
                and cm[0x00D0] != cm.get(ord("D"))
                and contours_bbox(extract_decomposed_contours(tt, cm[0x00D0]))
            )

        weld_meta: dict[tuple[str, str], tuple[list[list[Any]], list[list[Any]], float]] = {}
        dcroat_inner_map: dict[tuple[str, str], list[list[Any]]] = {}
        for base_ch, struct_mark in (("D", "dcroat"), ("d", "dcroat"), ("O", "horn"), ("o", "horn"), ("U", "horn"), ("u", "horn")):
            if base_ch == "D" and has_valid_eth:
                continue
            b_cs, adv_w = _get_base_contours(tt, base_ch, [struct_mark], metrics)
            b_bb = contours_bbox(b_cs)
            if not b_bb:
                continue
            if struct_mark == "dcroat":
                bar_c = _make_dcroat_bar_m6(b_cs, b_bb, base_ch.isupper(), metrics, tan_s=tan_s, gcfg=gcfg, prof_params=eff_p)
                add_cs = [bar_c]
                if is_distressed:
                    add_cs = ensure_cw(_apply_chalk_edge_texture(add_cs, f"bar_{base_ch}", amp_u=tex_amp_factor * metrics["cap_h"]))
                elif is_hollow:
                    bbb = contours_bbox(add_cs)
                    if bbb and (bbb[3] - bbb[1]) > 2.4 * hollow_wall_w and (bbb[2] - bbb[0]) > 2.4 * hollow_wall_w:
                        in_bar = make_rect_contour(bbb[0] + hollow_wall_w, bbb[1] + hollow_wall_w, bbb[2] - hollow_wall_w, bbb[3] - hollow_wall_w)
                        dcroat_inner_map[(base_ch, struct_mark)] = ensure_cw([in_bar])
            else:
                u_pair_w = "U" if base_ch == "O" else ("u" if base_ch == "o" else None)
                u_top_w = None
                if u_pair_w and ord(u_pair_w) in cm:
                    u_bb_w = contours_bbox(_get_base_contours(tt, u_pair_w, [], metrics)[0])
                    if u_bb_w:
                        u_top_w = float(u_bb_w[3])
                add_cs, protrude = _make_horn_m6(base_ch, b_cs, b_bb, metrics, target_mark_t, tan_s=tan_s, gcfg=gcfg, prof_params=eff_p, target_top_y=u_top_w)
                if is_distressed:
                    add_cs = ensure_cw(_apply_chalk_edge_texture(add_cs, f"horn_{base_ch}", amp_u=tex_amp_factor * metrics["cap_h"]))
                elif is_hollow:
                    ff_tasks[f"h_in:{base_ch}"] = {"op": "offset", "delta_r": -hollow_wall_w, "contours_ops": _contours_to_cubic_ops_list(add_cs)}
                adv_w += protrude * 0.92
            weld_meta[(base_ch, struct_mark)] = (b_cs, add_cs, adv_w)
            if not (is_hollow and struct_mark == "horn"):
                if is_hollow and (base_ch, struct_mark) in dcroat_inner_map:
                    ff_tasks[f"weld:{base_ch}:{struct_mark}"] = {
                        "op": "weld_union_hollow",
                        "base_ops": _contours_to_cubic_ops_list(b_cs),
                        "add_outer_ops": _contours_to_cubic_ops_list(add_cs),
                        "add_inner_ops": _contours_to_cubic_ops_list(dcroat_inner_map[(base_ch, struct_mark)]),
                        "shadow_dx": eff_shadow_dx,
                        "shadow_dy": eff_shadow_dy,
                    }
                else:
                    task_w: dict[str, Any] = {
                        "op": "weld_union",
                        "base_ops": _contours_to_cubic_ops_list(b_cs),
                        "add_ops": _contours_to_cubic_ops_list(add_cs),
                        "is_distressed": is_distressed,
                    }
                    if texture_mode == "erode_and_speckle":
                        cuts = _generate_speckle_cuts(
                            add_cs, f"w_{base_ch}_{struct_mark}", metrics["cap_h"], target_mark_t,
                            max_holes=5, speckle_scale=speckle_scale,
                        )
                        if cuts:
                            task_w["add_cuts_ops"] = _contours_to_cubic_ops_list(cuts)
                    ff_tasks[f"weld:{base_ch}:{struct_mark}"] = task_w

        for ch, g_ovr in glyphs_cfg.items():
            svg_p = g_ovr.get("svg_path")
            if svg_p and Path(str(svg_p)).exists():
                ff_tasks[f"svg:{ch}"] = {"op": "import_svg", "svg_path": str(svg_p)}

        ff_out = _run_ff_batch(upem, ff_tasks)

        merged: dict[str, dict[str, list[list[Any]]]] = {"upper": {}, "lower": {}, "spacing": dict(native_bank.get("spacing", {}))}
        for case_k in ("upper", "lower"):
            ref_h = metrics["cap_h"] if (case_k == "upper" or is_all_caps) else metrics["x_h"]
            nat_src = native_bank.get("upper" if is_all_caps else case_k, {})
            if donor_policy == "dna_best":
                for (ck, mname), orig_cs in donor_mark_origin.items():
                    if ck != case_k:
                        continue
                    cs = ensure_cw(ff_out.get(f"m:{case_k}:{mname}", orig_cs) or orig_cs)
                    if is_distressed:
                        cs = ensure_cw(_apply_chalk_edge_texture(cs, f"{case_k}_{mname}", amp_u=tex_amp_factor * ref_h))
                    merged[case_k][mname] = cs
            for mname, cs in nat_src.items():
                if is_pixel_mode:
                    continue
                merged[case_k][mname] = [list(c) for c in cs] if is_distressed else ensure_cw(cs)
            if not is_pixel_mode:
                for mname, cs in native_bank.get("spacing", {}).items():
                    if mname not in nat_src and mname not in merged[case_k]:
                        if case_k == "upper" or is_all_caps:
                            bb = contours_bbox(cs)
                            if bb:
                                cx, y0 = 0.5 * (bb[0] + bb[2]), bb[1]
                                tcs = transform_contours(cs, sx=0.94, sy=0.86, pivot=(cx, y0))
                                merged[case_k][mname] = tcs if is_distressed else ensure_cw(tcs)
                        else:
                            merged[case_k][mname] = [list(c) for c in cs] if is_distressed else ensure_cw(cs)

            # Synthesize missing marks (including all pixel marks, angular marks, hollow/distressed fallbacks)
            for mname in ("acute", "grave", "circumflex", "tilde", "breve"):
                if mname not in merged[case_k]:
                    mcs = make_parametric_mark(mname, metrics, is_upper=(case_k == "upper" or is_all_caps), tt=tt, prof_params=eff_p)
                    bb = contours_bbox(mcs)
                    res = ensure_cw(transform_contours(mcs, shear_xy=mark_shear, pivot=(0.5 * (bb[0] + bb[2]), bb[1]))) if bb else mcs
                    if is_distressed:
                        res = ensure_cw(_apply_chalk_edge_texture(res, f"{mname}_{case_k}", amp_u=tex_amp_factor * ref_h))
                    merged[case_k][mname] = res

            if "hookabove" not in merged[case_k] or (
                (metrics["is_high_contrast"] or eff_p.get("mark_style") in ("angular_geometric", "blackletter_nib", "pixel_grid") or w_mode == "hairline_true")
                and "hookabove" not in nat_src
            ):
                hcs = _make_modulated_hookabove_m6(metrics, target_mark_t, ref_h, mark_shear=mark_shear, prof_params=eff_p)
                if is_distressed:
                    hcs = ensure_cw(_apply_chalk_edge_texture(hcs, f"{case_k}_hook", amp_u=tex_amp_factor * ref_h))
                merged[case_k]["hookabove"] = hcs

            if "dotbelow" not in nat_src or is_pixel_mode:
                if is_pixel_mode or eff_p.get("mark_style") in ("angular_geometric", "blackletter_nib"):
                    merged[case_k]["dotbelow"] = make_parametric_mark("dotbelow", metrics, is_upper=(case_k == "upper" or is_all_caps), tt=tt, prof_params=eff_p)
                else:
                    pgn = cm.get(0x002E)
                    if has_glyph(tt, pgn):
                        pcs = extract_decomposed_contours(tt, pgn)
                        pbb = contours_bbox(pcs)
                        if pbb and (pbb[2] - pbb[0]) > 0:
                            pw = pbb[2] - pbb[0]
                            if w_mode == "hairline_true":
                                target_w = max(1.15 * metrics["stem_w"], 0.045 * ref_h)
                                s_lo, s_hi = 0.40, 1.15
                            elif is_hollow:
                                target_w = max(3.6 * hollow_wall_w, 0.13 * ref_h)
                                s_lo, s_hi = 0.65, 1.55
                            else:
                                target_w = max(target_mark_t * 1.15, 0.56 * metrics["stem_w"], 0.105 * ref_h)
                                s_lo, s_hi = 0.65, 1.35
                            s = max(s_lo, min(s_hi, target_w / pw))
                            cx, cy = 0.5 * (pbb[0] + pbb[2]), 0.5 * (pbb[1] + pbb[3])
                            dcs = transform_contours(pcs, sx=s, sy=s, dx=-cx, dy=-cy, pivot=(cx, cy))
                            if is_distressed:
                                dcs = ensure_cw(_apply_chalk_edge_texture(dcs, f"dot_{case_k}", amp_u=tex_amp_factor * ref_h))
                            merged[case_k]["dotbelow"] = dcs if is_distressed else ensure_cw(dcs)
                    if "dotbelow" not in merged[case_k]:
                        merged[case_k]["dotbelow"] = make_parametric_mark("dotbelow", metrics, is_upper=(case_k == "upper" or is_all_caps), tt=tt, prof_params=eff_p)

        # Phase 2 FontForge ops: hollow mark cutouts, hollow horn welds, and distressed interior speckle cutouts
        ff_tasks_2: dict[str, dict[str, Any]] = {}
        if is_hollow:
            for (base_ch, struct_mark), (b_cs, add_cs, _) in weld_meta.items():
                if struct_mark == "horn":
                    h_in = ff_out.get(f"h_in:{base_ch}", [])
                    ff_tasks_2[f"weld2:{base_ch}:{struct_mark}"] = {
                        "op": "weld_union_hollow",
                        "base_ops": _contours_to_cubic_ops_list(b_cs),
                        "add_outer_ops": _contours_to_cubic_ops_list(add_cs),
                        "add_inner_ops": _contours_to_cubic_ops_list(h_in) if h_in else [],
                        "shadow_dx": eff_shadow_dx,
                        "shadow_dy": eff_shadow_dy,
                    }
            for case_k in ("upper", "lower"):
                nat_src = native_bank.get("upper" if is_all_caps else case_k, {})
                for mname, mcs in merged[case_k].items():
                    if mname in nat_src:
                        continue
                    # Skip hollowing if mark already has an inner cutout (e.g. hollow native period)
                    if mname == "dotbelow" and len(mcs) >= 2 and any(signed_area(c) > 0 for c in mcs):
                        continue
                    cur_t, _ = measure_contours_stroke(mcs)
                    inflate_w = max(0.0, 1.30 * hollow_wall_w - 0.30 * cur_t)
                    ff_tasks_2[f"hol:{case_k}:{mname}"] = {
                        "op": "hollow_mark",
                        "wall_w": hollow_wall_w,
                        "inflate_w": inflate_w,
                        "shadow_dx": eff_shadow_dx,
                        "shadow_dy": eff_shadow_dy,
                        "contours_ops": _contours_to_cubic_ops_list(mcs),
                    }
        elif texture_mode == "erode_and_speckle":
            for case_k in ("upper", "lower"):
                ref_h = metrics["cap_h"] if (case_k == "upper" or is_all_caps) else metrics["x_h"]
                nat_src = native_bank.get("upper" if is_all_caps else case_k, {})
                for mname, mcs in merged[case_k].items():
                    if mname in nat_src:
                        continue
                    cuts = _generate_speckle_cuts(
                        mcs, f"{case_k}_{mname}", ref_h, target_mark_t,
                        max_holes=4, speckle_scale=speckle_scale,
                    )
                    if cuts:
                        ff_tasks_2[f"spk:{case_k}:{mname}"] = {
                            "op": "exclude",
                            "base_ops": _contours_to_cubic_ops_list(mcs),
                            "cut_ops": _contours_to_cubic_ops_list(cuts),
                            "is_distressed": False,
                        }

        if ff_tasks_2:
            ff_out_2 = _run_ff_batch(upem, ff_tasks_2)
            for k, v in ff_out_2.items():
                if k.startswith("hol:") or k.startswith("spk:"):
                    _, ck, mn = k.split(":", 2)
                    merged[ck][mn] = v
                elif k.startswith("weld2:"):
                    _, bch, smk = k.split(":", 2)
                    ff_out[f"weld:{bch}:{smk}"] = v

        prestacked_bank: dict[str, dict[tuple[str, str], list[list[Any]]]] = {"upper": {}, "lower": {}}
        for (case_k, pkey), orig_cs in pre_origin.items():
            ref_h = metrics["cap_h"] if (case_k == "upper" or is_all_caps) else metrics["x_h"]
            cs = ensure_cw(ff_out.get(f"pre:{case_k}:{pkey[0]}_{pkey[1]}", orig_cs) or orig_cs)
            bb = contours_bbox(cs)
            if not bb:
                continue
            if len(cs) >= 2:
                scs = sorted(cs, key=lambda c: (contours_bbox([c]) or (0, 1e9, 0, 0))[1])
                mod_part, tone_part = [scs[0]], scs[1:]
                mbb, tbb = contours_bbox(mod_part), contours_bbox(tone_part)
                if abs(slant_deg) >= 3.0 and mbb and tbb:
                    mw = max(1.0, mbb[2] - mbb[0])
                    slant_fade = max(0.0, 1.0 - max(0.0, abs(slant_deg) - 12.0) / 8.0)
                    extra_dx = slant_fade * (0.04 * mw * math.copysign(1.0, tan_s) + 0.14 * tan_s * max(0.0, 0.5 * (tbb[1] + tbb[3]) - 0.5 * (mbb[1] + mbb[3])))
                    if extra_dx != 0.0:
                        tone_part = transform_contours(tone_part, dx=extra_dx)
                        tbb = contours_bbox(tone_part)
                gap_cs = max(0.042 * ref_h, 0.24 * stacked_target_t)
                dx_d = (0.5 * (tbb[0] + tbb[2]) - 0.5 * (mbb[0] + mbb[2])) if (mbb and tbb) else 0.0
                dy_d = max(1.0, (tbb[1] - mbb[1]) if (mbb and tbb) else ref_h * 0.2)
                tone_part = enforce_min_sdf_clearance(mod_part, tone_part, gap_cs, step_dir=(dx_d + 0.72 * tan_s * dy_d, dy_d))
                cs = mod_part + tone_part
            bb = contours_bbox(cs)
            rh = max(1.0, bb[3] - bb[1])
            bot_cs = [c for c in cs if (contours_bbox([c]) or (0, 1e9, 0, 0))[1] <= bb[1] + 0.20 * rh]
            bot_bb = contours_bbox(bot_cs) or bb
            cs = ensure_cw(transform_contours(cs, dx=-0.5 * (bot_bb[0] + bot_bb[2]), dy=-bb[1]))
            if is_distressed:
                cs = ensure_cw(_apply_chalk_edge_texture(cs, f"pre_{case_k}_{pkey[0]}_{pkey[1]}", amp_u=tex_amp_factor * ref_h))
            prestacked_bank[case_k][pkey] = cs

        welded_bases: dict[tuple[str, str], tuple[list[list[Any]], float]] = {}
        weld_verified = 0
        for (base_ch, struct_mark), (b_cs, add_cs, adv_w) in weld_meta.items():
            w_cs = ff_out.get(f"weld:{base_ch}:{struct_mark}")
            _, base_area = measure_contours_stroke(b_cs)
            base_ccw = sum(1 for c in b_cs if signed_area(c) > 0)
            use_w = False
            if w_cs:
                if not is_distressed and not is_hollow and base_ccw == 0:
                    outer_a = max((abs(signed_area(c)) for c in w_cs), default=0.0)
                    w_cs = [c for c in w_cs if signed_area(c) < 0 or abs(signed_area(c)) >= 0.05 * outer_a]
                _, w_area = measure_contours_stroke(w_cs)
                cw_cnt = sum(1 for c in w_cs if signed_area(c) < 0)
                if w_area >= 0.94 * base_area and (is_distressed or is_hollow or cw_cnt == 1):
                    use_w = True
            if use_w and w_cs is not None:
                welded_bases[(base_ch, struct_mark)] = (w_cs, adv_w)
                weld_verified += 1
            else:
                norm_base = [list(c) for c in b_cs] if is_distressed else ensure_cw(b_cs)
                welded_bases[(base_ch, struct_mark)] = (norm_base + ensure_cw(add_cs), adv_w)

        # Assemble glyphs with M7 profile params + recipe overrides
        cap_h, x_h, stem = metrics["cap_h"], metrics["x_h"], metrics["stem_w"]
        hmtx = tt["hmtx"]
        is_condensed = eff_msx < 0.95 or metrics["cond_sx"] < 0.95
        v_comp = 0.82 if metrics["headroom_ratio"] < 0.22 else 1.0
        g_gap_b, g_gap_s = float(eff_p.get("gap_base_mult") or 1.0), float(eff_p.get("gap_stack_mult") or 1.0)

        def _zero_origin(cs: list[list[Any]], mname: str) -> list[list[Any]]:
            bb = contours_bbox(cs)
            if not bb:
                return cs
            return transform_contours(cs, dx=-0.5 * (bb[0] + bb[2]), dy=-(0.5 * (bb[1] + bb[3]) if mname == "dotbelow" else bb[1]))

        def _apply_mark_recipe(cs: list[list[Any]], mname: str) -> list[list[Any]]:
            mo = marks_cfg.get(mname, {})
            apply_msx = eff_msx if (not is_pixel_mode or "mark_scale_x" in (rec.get("profile_overrides") or {})) else 1.0
            apply_msy = g_msy if (not is_pixel_mode or "mark_scale_y" in (rec.get("profile_overrides") or {})) else 1.0
            sx = apply_msx * float(mo.get("sx", 1.0))
            sy = apply_msy * float(mo.get("sy", 1.0))
            sh = math.tan(math.radians(float(mo.get("shear_deg", 0.0))))
            dx, dy = float(mo.get("dx", 0.0)), float(mo.get("dy", 0.0))
            if sx != 1.0 or sy != 1.0 or sh != 0.0 or dx != 0.0 or dy != 0.0:
                cs = transform_contours(cs, sx=sx, sy=sy, shear_xy=sh, dx=dx, dy=dy, pivot=(0.0, 0.0))
            return cs

        def _pick_mark(mname: str, is_upper_case: bool, ref_h: float) -> list[list[Any]]:
            eff_u = is_upper_case or is_all_caps
            ck = "upper" if eff_u else "lower"
            if mname in merged.get(ck, {}):
                res = _zero_origin(merged[ck][mname], mname)
            else:
                src_cs = merged.get("lower" if eff_u else "upper", {}).get(mname) or merged.get("spacing", {}).get(mname)
                if src_cs:
                    bb = contours_bbox(src_cs)
                    y0 = 0.5 * (bb[1] + bb[3]) if mname == "dotbelow" else bb[1]
                    res = _zero_origin(transform_contours(src_cs, sx=(0.94 if eff_u else 1.0), sy=(0.86 if eff_u else 1.0), pivot=(0.5 * (bb[0] + bb[2]), y0)), mname)
                elif mname == "hookabove":
                    res = _make_modulated_hookabove_m6(metrics, target_mark_t, ref_h, mark_shear=mark_shear, prof_params=eff_p)
                    if is_distressed:
                        res = ensure_cw(_apply_chalk_edge_texture(res, f"hook_{ck}", amp_u=tex_amp_factor * ref_h))
                else:
                    mcs = make_parametric_mark(mname, metrics, is_upper=eff_u, tt=tt, prof_params=eff_p)
                    bb = contours_bbox(mcs)
                    res = ensure_cw(_zero_origin(transform_contours(mcs, shear_xy=mark_shear, pivot=(0.5 * (bb[0] + bb[2]), bb[1])), mname))
                    if is_distressed:
                        res = ensure_cw(_apply_chalk_edge_texture(res, f"{mname}_{ck}", amp_u=tex_amp_factor * ref_h))
            return _apply_mark_recipe(res, mname)

        def _fit_adv(cs: list[list[Any]], adv_w: float) -> list[list[Any]]:
            if not is_condensed or adv_w <= 0 or is_pixel_mode:
                return cs
            bb = contours_bbox(cs)
            if not bb or (bb[2] - bb[0]) <= 0.94 * adv_w:
                return cs
            sx = max(0.58, (0.94 * adv_w) / (bb[2] - bb[0]))
            return transform_contours(cs, sx=sx, sy=1.0, pivot=(0.5 * (bb[0] + bb[2]), bb[1]))

        new_glyphs: dict[int, tuple[str, Any, int]] = {}
        base_map: dict[int, int] = {}
        for ch in sorted(target_chars):
            if ch not in VI_DECOMP:
                continue
            base_ch, marks = VI_DECOMP[ch]
            is_upper = base_ch.isupper()
            go = glyphs_cfg.get(ch, {})

            if f"svg:{ch}" in ff_out:
                svg_cs = ensure_cw(ff_out[f"svg:{ch}"])
                _, orig_adv = _get_base_contours(tt, base_ch, marks, metrics)
                adv_int = int(round(orig_adv + float(go.get("adv_delta", 0.0))))
                new_glyphs[ord(ch)] = (f"uni{ord(ch):04X}", build_glyph_from_contours(tt, svg_cs, adv_w=adv_int), adv_int)
                base_map[ord(ch)] = ord(base_ch)
                continue

            if (
                ch == "Đ"
                and has_valid_eth
                and not go
                and eff_p.get("dcroat_y_frac") is None
                and float(eff_p.get("dcroat_bar_thickness_mult") or 1.0) == 1.0
                and resolved_profile == "standard_sans"
            ):
                eth_gn = cm[0x00D0]
                eth_cs = extract_decomposed_contours(tt, eth_gn)
                eth_adv = int(round(hmtx[eth_gn][0]))
                new_glyphs[ord(ch)] = (f"uni{ord(ch):04X}", build_glyph_from_contours(tt, eth_cs, adv_w=eth_adv), eth_adv)
                base_map[ord(ch)] = ord(base_ch)
                continue

            b_cs, adv_w = _get_base_contours(tt, base_ch, marks, metrics)
            b_bb = contours_bbox(b_cs)
            if not b_bb:
                continue

            ref_h = cap_h if (is_upper or is_all_caps) else x_h
            if is_pixel_mode:
                gap_base = px_u * g_gap_b
                gap_clear_base = 0.85 * px_u
                gap_stack = px_u * g_gap_s
                gap_clear_stack = 0.85 * px_u
                gap_dot = px_u * g_gap_b
            else:
                gap_base = max(0.052 * ref_h * v_comp * g_gap_b, 0.26 * stem)
                gap_clear_base = max(0.044 * ref_h * v_comp * g_gap_b, 0.22 * target_mark_t)
                gap_stack = max(0.042 * ref_h * v_comp * g_gap_s, 0.22 * target_mark_t)
                gap_clear_stack = max(0.046 * ref_h * v_comp * g_gap_s, 0.28 * target_mark_t)
                gap_dot = max(0.052 * ref_h * (0.92 if v_comp < 1.0 else 1.0) * g_gap_b, 0.26 * stem)

            opt_cx_top, opt_cy_top = optical_region_centroid(b_cs, 0.86, 1.0)
            opt_cx_bot, opt_cy_bot = optical_region_centroid(b_cs, 0.0, 0.16)
            out_cs = [list(c) for c in b_cs]

            if "dcroat" in marks:
                if (base_ch, "dcroat") in welded_bases:
                    out_cs, adv_w = [list(c) for c in welded_bases[(base_ch, "dcroat")][0]], welded_bases[(base_ch, "dcroat")][1]
                else:
                    out_cs.append(_make_dcroat_bar_m6(b_cs, b_bb, is_upper, metrics, tan_s=tan_s, gcfg=gcfg, prof_params=eff_p))
            if "horn" in marks:
                if (base_ch, "horn") in welded_bases:
                    out_cs, adv_w = [list(c) for c in welded_bases[(base_ch, "horn")][0]], welded_bases[(base_ch, "horn")][1]
                else:
                    u_pair = "U" if base_ch == "O" else ("u" if base_ch == "o" else None)
                    u_top_y = None
                    if u_pair and ord(u_pair) in cm:
                        u_bb = contours_bbox(_get_base_contours(tt, u_pair, [], metrics)[0])
                        if u_bb:
                            u_top_y = float(u_bb[3])
                    h_cs, protrude = _make_horn_m6(base_ch, b_cs, b_bb, metrics, target_mark_t, tan_s=tan_s, gcfg=gcfg, prof_params=eff_p, target_top_y=u_top_y)
                    out_cs.extend(h_cs)
                    adv_w += protrude * 0.92

            base_only_cs = [list(c) for c in out_cs]
            dx_m, dy_m = float(go.get("dx_mark", 0.0)), float(go.get("dy_mark", 0.0))
            dx_t, dy_t = float(go.get("dx_tone", 0.0)), float(go.get("dy_tone", 0.0))
            sx_m, sy_m = float(go.get("sx_mark", 1.0)), float(go.get("sy_mark", 1.0))

            if "dotbelow" in marks:
                d_cs = _pick_mark("dotbelow", is_upper, ref_h)
                dbb = contours_bbox(d_cs)
                dy_c = b_bb[1] - gap_dot - 0.5 * (dbb[3] - dbb[1])
                cx_b = opt_cx_bot + tan_s * (dy_c - opt_cy_bot)
                if is_pixel_mode:
                    cx_b = round(cx_b / px_u) * px_u
                    dy_c = math.floor((b_bb[1] - gap_dot) / px_u) * px_u - 0.5 * (dbb[3] - dbb[1])
                placed_d = transform_contours(d_cs, dx=cx_b + dx_t, dy=dy_c + dy_t)
                if dx_t == 0 and dy_t == 0 and not is_pixel_mode:
                    placed_d = enforce_min_sdf_clearance(base_only_cs, placed_d, gap_clear_base, step_dir=(-tan_s, -1.0))
                out_cs.extend(placed_d)

            upper_marks = [m for m in marks if m not in ("dcroat", "horn", "dotbelow")]
            if len(upper_marks) == 1:
                mcs = _fit_adv(_pick_mark(upper_marks[0], is_upper, ref_h), adv_w)
                if sx_m != 1.0 or sy_m != 1.0:
                    mcs = transform_contours(mcs, sx=sx_m, sy=sy_m, pivot=(0.0, 0.0))
                mbb = contours_bbox(mcs)
                y_p = b_bb[3] + gap_base
                x_p = opt_cx_top + tan_s * ((y_p + 0.5 * (mbb[3] - mbb[1])) - opt_cy_top)
                if is_pixel_mode:
                    y_p = math.ceil((b_bb[3] + gap_base) / px_u) * px_u
                    x_p = round(x_p / px_u) * px_u
                placed_m = transform_contours(mcs, dx=x_p + dx_m + dx_t, dy=y_p + dy_m + dy_t)
                if dx_m == 0 and dy_m == 0 and dx_t == 0 and dy_t == 0 and not is_pixel_mode:
                    placed_m = enforce_min_sdf_clearance(base_only_cs, placed_m, gap_clear_base, step_dir=(tan_s, 1.0))
                out_cs.extend(placed_m)
            elif len(upper_marks) == 2:
                mod, tone = upper_marks[0], upper_marks[1]
                eff_case = "upper" if (is_upper or is_all_caps) else "lower"
                comp_cs = prestacked_bank.get(eff_case, {}).get((mod, tone))
                if comp_cs:
                    comp_cs = _fit_adv(comp_cs, adv_w)
                    if sx_m != 1.0 or sy_m != 1.0 or eff_msx != 1.0 or g_msy != 1.0:
                        comp_cs = transform_contours(comp_cs, sx=sx_m * eff_msx, sy=sy_m * g_msy, pivot=(0.0, 0.0))
                    cbb = contours_bbox(comp_cs)
                    y_p = b_bb[3] + gap_base
                    x_p = opt_cx_top + tan_s * ((y_p + 0.32 * (cbb[3] - cbb[1])) - opt_cy_top)
                    placed_c = transform_contours(comp_cs, dx=x_p + dx_m, dy=y_p + dy_m)
                    if dx_m == 0 and dy_m == 0:
                        placed_c = enforce_min_sdf_clearance(base_only_cs, placed_c, gap_clear_base, step_dir=(tan_s, 1.0))
                    if (dx_t != 0 or dy_t != 0) and len(placed_c) >= 2:
                        scs = sorted(placed_c, key=lambda c: (contours_bbox([c]) or (0, 1e9, 0, 0))[1])
                        mod_p, tone_p = [scs[0]], scs[1:]
                        tone_p = transform_contours(tone_p, dx=dx_t, dy=dy_t)
                        if dy_t >= 0:
                            tone_p = enforce_min_sdf_clearance(mod_p, tone_p, gap_clear_stack, step_dir=(tan_s, 1.0))
                        placed_c = mod_p + tone_p
                    out_cs.extend(placed_c)
                else:
                    mod_cs = _fit_adv(_pick_mark(mod, is_upper, ref_h), adv_w)
                    mod_sy_comp = 0.85 if (stack_layout in ("compact_side", "compact_vertical") and mod in ("circumflex", "breve")) else 1.0
                    if sx_m != 1.0 or sy_m != 1.0 or mod_sy_comp != 1.0:
                        mod_cs = transform_contours(mod_cs, sx=sx_m, sy=sy_m * mod_sy_comp, pivot=(0.0, 0.0))
                    mbb = contours_bbox(mod_cs)
                    mod_w, mod_h = mbb[2] - mbb[0], mbb[3] - mbb[1]
                    y_mod = b_bb[3] + gap_base
                    x_mod = opt_cx_top + tan_s * ((y_mod + 0.5 * mod_h) - opt_cy_top)
                    if is_pixel_mode:
                        y_mod = math.ceil((b_bb[3] + gap_base) / px_u) * px_u
                        x_mod = round(x_mod / px_u) * px_u
                    placed_mod = transform_contours(mod_cs, dx=x_mod + dx_m, dy=y_mod + dy_m)
                    if dx_m == 0 and dy_m == 0 and not is_pixel_mode:
                        placed_mod = enforce_min_sdf_clearance(base_only_cs, placed_mod, gap_clear_base, step_dir=(tan_s, 1.0))
                    pmod_bb = contours_bbox(placed_mod)
                    pmod_cx, pmod_cy = 0.5 * (pmod_bb[0] + pmod_bb[2]), 0.5 * (pmod_bb[1] + pmod_bb[3])
                    out_cs.extend(placed_mod)

                    if is_pixel_mode:
                        t_sc = 1.0
                    elif stack_layout == "compact_side" and mod == "circumflex" and tone in ("acute", "grave", "hookabove"):
                        t_sc = 0.84
                    else:
                        t_sc = 0.88 if (mod == "circumflex" and tone in ("acute", "grave", "hookabove")) else 0.92
                    eff_ck_t = "upper" if (is_upper or is_all_caps) else "lower"
                    if tone == "hookabove" and not is_pixel_mode and tone not in merged.get(eff_ck_t, {}) and tone not in merged.get("spacing", {}):
                        # Regenerate stacked hookabove at stacked_target_t so shrinking height does not thin its stroke
                        tone_cs = _make_modulated_hookabove_m6(metrics, stacked_target_t, ref_h * t_sc, mark_shear=mark_shear, prof_params=eff_p)
                        if is_distressed:
                            tone_cs = ensure_cw(_apply_chalk_edge_texture(tone_cs, f"hook_s_{eff_ck_t}", amp_u=tex_amp_factor * ref_h))
                        tone_cs = _fit_adv(_apply_mark_recipe(tone_cs, tone), adv_w)
                    else:
                        tone_cs = _pick_mark(tone, is_upper, ref_h)
                        tone_cs = _fit_adv(transform_contours(tone_cs, sx=t_sc, sy=t_sc), adv_w)
                    t_bb = contours_bbox(tone_cs)
                    t_h = t_bb[3] - t_bb[1]

                    use_side = (mod == "circumflex" and tone in ("acute", "grave", "hookabove")) and stack_layout in ("compact_side", "vertical")
                    if use_side and tone in ("acute", "hookabove"):
                        y_t = max(pmod_bb[1] + 0.48 * mod_h, pmod_bb[3] - 0.30 * mod_h)
                        x_t = pmod_cx + 0.40 * mod_w + 0.72 * tan_s * ((y_t + 0.5 * t_h) - pmod_cy)
                        sdir = (0.72 + 0.4 * tan_s, 0.68)
                    elif use_side and tone == "grave":
                        y_t = max(pmod_bb[1] + 0.48 * mod_h, pmod_bb[3] - 0.30 * mod_h)
                        # Counteract italic lean pushing grave into circumflex peak on ề/ồ
                        italic_grave_comp = -0.18 * tan_s * mod_h if abs(slant_deg) >= 3.0 else 0.0
                        x_t = pmod_cx - 0.40 * mod_w + italic_grave_comp + 0.72 * tan_s * ((y_t + 0.5 * t_h) - pmod_cy)
                        sdir = (-0.72 + 0.25 * tan_s, 0.68)
                    else:
                        y_t = pmod_bb[3] + gap_stack
                        x_t = pmod_cx + 0.72 * tan_s * ((y_t + 0.5 * t_h) - pmod_cy)
                        if is_pixel_mode:
                            y_t = math.ceil((pmod_bb[3] + gap_stack) / px_u) * px_u
                            if mod == "circumflex" and tone == "acute":
                                x_t = pmod_cx + px_u
                            elif mod == "circumflex" and tone == "grave":
                                x_t = pmod_cx - px_u
                            x_t = round(x_t / px_u) * px_u
                        sdir = (0.72 * tan_s, 1.0)
                    placed_tone = transform_contours(tone_cs, dx=x_t + dx_t, dy=y_t + dy_t)
                    if dx_t == 0 and dy_t >= 0 and not is_pixel_mode:
                        placed_tone = enforce_min_sdf_clearance(placed_mod, placed_tone, gap_clear_stack, step_dir=sdir)
                    out_cs.extend(placed_tone)

            adv_int = int(round(adv_w + float(go.get("adv_delta", 0.0))))
            new_glyphs[ord(ch)] = (f"uni{ord(ch):04X}", build_glyph_from_contours(tt, out_cs, adv_w=adv_int), adv_int)
            base_map[ord(ch)] = ord(base_ch)

        all_caps_aliases: dict[int, int] = {}
        if is_all_caps:
            for ch in sorted(target_chars):
                if ch.islower() and ch.upper() in VI_DECOMP and ch not in new_glyphs and ord(ch.upper()) in new_glyphs:
                    all_caps_aliases[ord(ch)] = ord(ch.upper())

        tt.close()
        _finalize_patched_font(work_path, work_idx, out_path, new_family_name, new_glyphs, base_map, all_caps_aliases=all_caps_aliases or None, keep_style_flags=keep_style_flags, compat_word=compat_word, autokern_horn=autokern_horn)

    rec["source_path"] = str(Path(orig_path).resolve())
    rec["face_idx"] = int(face_idx)
    rec["profile"] = req_profile
    rec["resolved_profile"] = resolved_profile
    rec["profile_params"] = eff_p
    rec["new_family_name"] = new_family_name
    rec["target_chars"] = "".join(sorted(target_chars))
    summary = {
        "status": "patched",
        "out_font": str(Path(out_path).resolve()),
        "new_family_name": new_family_name,
        "outline_format": "CFF" if is_cff else "glyf",
        "profile": req_profile,
        "resolved_profile": resolved_profile,
        "profile_reasons": analysis.get("reasons", []),
        "profile_params": eff_p,
        "patched_count": len(new_glyphs),
        "donor_family": donor.get("family_id1"),
        "donor_face_uid": donor.get("face_uid"),
        "donor_dna_sim": donor.get("dna_sim"),
        "case_mode": metrics["case_mode"],
        "welded_verified": weld_verified,
        "welded_total": len(weld_meta),
        "hollow_shadow_dx": round(eff_shadow_dx, 2),
        "hollow_shadow_dy": round(eff_shadow_dy, 2),
    }
    rec["keep_style_flags"] = bool(keep_style_flags)
    rec["compat_word"] = bool(compat_word)
    rec["autokern_horn"] = bool(autokern_horn)
    return summary, rec


run_localization_m6 = run_localization_m7


# ==============================================================================
# ASS Parsing, SHA256-Guarded Patching, Verification, SVG Export, & Render-P1
# ==============================================================================

def _parse_ass_chars_for_style(ass_path: str, style_filter: str | None = None) -> set[str]:
    text_chars: set[str] = set()
    section = ""
    fmt_fields: list[str] = []
    for raw in Path(ass_path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s
            if section in ("[Fonts]", "[Graphics]"):
                break
            continue
        if section != "[Events]":
            continue
        if s.startswith("Format:"):
            fmt_fields = [x.strip() for x in s[7:].split(",")]
        elif s.startswith("Dialogue:") and fmt_fields:
            parts = raw.split(":", 1)[1].split(",", len(fmt_fields) - 1)
            if len(parts) < len(fmt_fields):
                continue
            row = dict(zip(fmt_fields, parts))
            if style_filter and row.get("Style", "").strip() != style_filter:
                continue
            vis = re.sub(r"\{[^}]*\}", "", row.get("Text", ""))
            vis = vis.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
            vis = unicodedata.normalize("NFC", vis)
            for ch in vis:
                if ch in VI_DECOMP:
                    text_chars.add(ch)
    return text_chars


def _patch_ass_file(ass_in: str, ass_out: str, orig_family: str, new_family: str, style_filter: str | None = None, reset_bold_italic: bool = True) -> dict[str, Any]:
    raw_bytes = Path(ass_in).read_bytes()
    in_sha = hashlib.sha256(raw_bytes).hexdigest()
    lines = raw_bytes.decode("utf-8-sig").splitlines(keepends=True)

    out_lines: list[str] = []
    section = ""
    style_fmt: list[str] = []
    ev_fmt: list[str] = []
    styles_changed = 0
    events_changed = 0

    for ln in lines:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s
            out_lines.append(ln)
            continue
        if section in ("[Fonts]", "[Graphics]"):
            out_lines.append(ln)
            continue

        nl = "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else "")
        body = ln[:-len(nl)] if nl else ln

        if section == "[V4+ Styles]":
            if s.startswith("Format:"):
                style_fmt = [x.strip() for x in s[7:].split(",")]
            elif s.startswith("Style:") and style_fmt:
                vals = body.split(":", 1)[1].lstrip().split(",", len(style_fmt) - 1)
                if len(vals) == len(style_fmt):
                    idx_map = {k: i for i, k in enumerate(style_fmt)}
                    sname = vals[idx_map["Name"]].strip()
                    fn = vals[idx_map["Fontname"]].strip()
                    if (style_filter and sname == style_filter) or (not style_filter and fn.casefold() == orig_family.casefold()):
                        vals[idx_map["Fontname"]] = new_family
                        if reset_bold_italic:
                            if "Bold" in idx_map:
                                vals[idx_map["Bold"]] = "0"
                            if "Italic" in idx_map:
                                vals[idx_map["Italic"]] = "0"
                        body = "Style: " + ",".join(vals)
                        styles_changed += 1
        elif section == "[Events]":
            if s.startswith("Format:"):
                ev_fmt = [x.strip() for x in s[7:].split(",")]
            elif (s.startswith("Dialogue:") or s.startswith("Comment:")) and ev_fmt:
                prefix, rest = body.split(":", 1)
                vals = rest.split(",", len(ev_fmt) - 1)
                if len(vals) == len(ev_fmt):
                    idx_map = {k: i for i, k in enumerate(ev_fmt)}
                    st_name = vals[idx_map.get("Style", 3)].strip()
                    if not style_filter or st_name == style_filter:
                        txt = vals[idx_map["Text"]]
                        # NFC-normalize visible text only, and update \fn/\b/\i inside {...}
                        parts = re.split(r"(\{[^}]*\})", txt)
                        new_parts = []
                        for p in parts:
                            if p.startswith("{") and p.endswith("}"):
                                np_tag = re.sub(r"\\fn" + re.escape(orig_family) + r"(?=[\\}])", lambda _: f"\\fn{new_family}", p, flags=re.IGNORECASE)
                                if reset_bold_italic:
                                    np_tag = re.sub(r"\\b1(?=[\\}])", r"\\b0", np_tag)
                                    np_tag = re.sub(r"\\i1(?=[\\}])", r"\\i0", np_tag)
                                new_parts.append(np_tag)
                            else:
                                new_parts.append(unicodedata.normalize("NFC", p))
                        new_txt = "".join(new_parts)
                        if new_txt != txt:
                            vals[idx_map["Text"]] = new_txt
                            body = f"{prefix}:{','.join(vals)}"
                            events_changed += 1

        out_lines.append(body + nl)

    Path(ass_out).write_text("".join(out_lines), encoding="utf-8")
    return {"input_sha256": in_sha, "styles_changed": styles_changed, "events_changed": events_changed, "out_ass": str(Path(ass_out).resolve())}


def run_verify(orig_path: str, orig_idx: int, patched_path: str, text: str, out_sheet: str | None = None, out_bord4: str | None = None) -> dict[str, Any]:
    """Run Gates 1-3 + optional Gate 4 visual sheets (fill & libass bord4)."""
    tt_o = TTFont(orig_path, fontNumber=orig_idx, recalcBBoxes=False)
    tt_p = TTFont(patched_path, fontNumber=0, recalcBBoxes=False)
    win_locked = (
        int(tt_o["OS/2"].usWinAscent) == int(tt_p["OS/2"].usWinAscent)
        and int(tt_o["OS/2"].usWinDescent) == int(tt_p["OS/2"].usWinDescent)
        and int(tt_o["hhea"].ascent) == int(tt_p["hhea"].ascent)
        and int(tt_o["hhea"].descent) == int(tt_p["hhea"].descent)
    )
    orig_fam = _libass_family_name(tt_o, Path(orig_path).stem)
    orig_sub = tt_o["name"].getDebugName(2) or "Regular"
    pat_fam = _libass_family_name(tt_p, Path(patched_path).stem)
    pat_sub = tt_p["name"].getDebugName(2) or "Regular"

    # Gate 2: Zero-shift baseline parity via libass.so.9 dfp=0
    im_o, inf_o = font_db._render_libass_line(orig_path, orig_idx, orig_fam, "HANOI 1995", font_size=100, subfamily=orig_sub)
    im_p, inf_p = font_db._render_libass_line(patched_path, 0, pat_fam, "HANOI 1995", font_size=100, subfamily=pat_sub)
    base_px_diff = int(np.sum(np.abs(np.array(im_o, dtype=np.int16) - np.array(im_p, dtype=np.int16)) > 3)) if (im_o and im_p) else -1
    bbo, bbp = inf_o.get("bbox") or [0, 0, 0, 0], inf_p.get("bbox") or [0, 0, 0, 0]
    cap_delta = abs((bbp[3] - bbp[1]) - (bbo[3] - bbo[1]))
    base_delta = abs(bbp[3] - bbo[3])

    # Gate 1/3: Missing chars, fake cmap, collisions, winding
    im_txt, inf_txt = font_db._render_libass_line(patched_path, 0, pat_fam, text, font_size=48, subfamily=pat_sub)
    miss_all = inf_txt.get("missing_text_chars") or []
    miss_vi = [c for c in miss_all if c in VI_DECOMP]
    miss_non_vi = [c for c in miss_all if c not in VI_DECOMP]

    ft_p = ImageFont.truetype(patched_path, size=48, index=0)
    vi_in_text = sorted({c for c in text if c in VI_DECOMP})
    fake_cmap = font_db._check_vi_fake_cmap(ft_p, {ord(c) for c in vi_in_text})

    # Topology & winding check
    collisions = 0
    topo_checked = 0
    o_gn = (tt_o.getBestCmap() or {}).get(ord("O"))
    is_distressed = bool(o_gn and len(extract_decomposed_contours(tt_o, o_gn)) >= 8)
    src_i_comps = 2
    try:
        ft_o = ImageFont.truetype(orig_path, size=96, index=orig_idx)
        im_i = Image.new("L", (220, 220), 0)
        ImageDraw.Draw(im_i).text((110, 155), "i", fill=255, font=ft_o, anchor="ms")
        n_i, _ = cv2.connectedComponents((np.array(im_i) > 128).astype(np.uint8))
        if n_i - 1 >= 1:
            src_i_comps = int(n_i - 1)
    except Exception:
        pass
    if not is_distressed:
        for ch in [c for c in KEY_TOPOLOGY_GLYPHS if c in vi_in_text]:
            ft_tmp = ImageFont.truetype(patched_path, size=96, index=0)
            im_c = Image.new("L", (220, 220), 0)
            ImageDraw.Draw(im_c).text((110, 155), ch, fill=255, font=ft_tmp, anchor="ms")
            n_comp, _ = cv2.connectedComponents((np.array(im_c) > 128).astype(np.uint8))
            topo_checked += 1
            if (n_comp - 1) < expected_components(ch, src_i_comps=src_i_comps):
                collisions += 1

    weld_audit = {}
    cm_p = tt_p.getBestCmap() or {}
    for ch in "ĐđƠơƯư":
        gn = cm_p.get(ord(ch))
        if gn:
            cs = extract_decomposed_contours(tt_p, gn)
            cw_c = sum(1 for c in cs if signed_area(c) < 0)
            ccw_c = sum(1 for c in cs if signed_area(c) > 0)
            weld_audit[ch] = {"cw": cw_c, "ccw": ccw_c}

    if out_sheet:
        chars = [c for c in "ĐđƠơƯưÁÂĂẬẰỀỖỰớừựảỉị" if ord(c) in cm_p]
        cw_cell, ch_cell = 84, 108
        grid = Image.new("RGB", (max(900, len(chars) * cw_cell), ch_cell + 100), (248, 248, 248))
        dr = ImageDraw.Draw(grid)
        for i, ch in enumerate(chars):
            dr.text((i * cw_cell + 34, 6), ch, fill=(30, 30, 30))
            im_c = Image.new("L", (cw_cell, ch_cell), 0)
            ImageDraw.Draw(im_c).text((cw_cell // 2, 78), ch, fill=255, font=ImageFont.truetype(patched_path, size=54, index=0), anchor="ms")
            grid.paste(Image.fromarray(np.stack([255 - np.array(im_c)] * 3, axis=-1)), (i * cw_cell, 26))
        if im_txt:
            grid.paste(im_txt.crop((0, 0, min(im_txt.width, grid.width), min(im_txt.height, 74))), (0, ch_cell + 26))
        Path(out_sheet).parent.mkdir(parents=True, exist_ok=True)
        grid.save(out_sheet)

    if out_bord4:
        # Render fs=64 \bord4 preview via libass ctypes
        import ctypes as C
        lib = C.CDLL(C.util.find_library("ass"))
        class AssImg(C.Structure): pass
        AssImg._fields_ = [("w", C.c_int), ("h", C.c_int), ("stride", C.c_int), ("bitmap", C.POINTER(C.c_ubyte)), ("color", C.c_uint32), ("x", C.c_int), ("y", C.c_int), ("next", C.POINTER(AssImg))]
        lib.ass_library_init.restype = C.c_void_p
        lib.ass_renderer_init.restype = C.c_void_p
        lib.ass_read_memory.restype = C.c_void_p
        lib.ass_render_frame.restype = C.POINTER(AssImg)
        al = lib.ass_library_init()
        pdata = Path(patched_path).read_bytes()
        lib.ass_add_font(al, Path(patched_path).name.encode(), pdata, len(pdata))
        ren = lib.ass_renderer_init(al)
        W, H = 1280, 140
        lib.ass_set_frame_size(ren, W, H)
        lib.ass_set_storage_size(ren, W, H)
        lib.ass_set_fonts(ren, None, None, 0, None, 0)
        sub_low = pat_sub.lower()
        pat_fs = int(getattr(tt_p["OS/2"], "fsSelection", 0)) if "OS/2" in tt_p else 0
        pat_mac = int(getattr(tt_p["head"], "macStyle", 0)) if "head" in tt_p else 0
        bf = -1 if (bool(pat_fs & 0x0020) or bool(pat_mac & 0x01) or any(k in sub_low for k in ("bold", "heavy", "black"))) else 0
        itf = -1 if (bool(pat_fs & 0x0001) or bool(pat_mac & 0x02) or any(k in sub_low for k in ("italic", "oblique"))) else 0
        ass_b = f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: T,{pat_fam},64,&H00FFFFFF,&H000000FF,&H00551A0A,&H00000000,{bf},{itf},0,0,100,100,0,0,1,4.0,0,4,16,16,8,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:00.00,0:00:05.00,T,,0,0,0,,{text}\n".encode()
        tr = lib.ass_read_memory(al, ass_b, len(ass_b), None)
        chg = C.c_int()
        cur = lib.ass_render_frame(ren, tr, 1000, C.byref(chg))
        canv = np.ones((H, W, 3), dtype=np.float32) * 242.0
        while cur:
            z = cur.contents
            l, t, r, b = max(z.x, 0), max(z.y, 0), min(z.x + z.w, W), min(z.y + z.h, H)
            if z.w > 0 and z.h > 0 and (z.color & 255) != 255 and l < r and t < b:
                bm = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
                a = bm[t - z.y:b - z.y, l - z.x:r - z.x].astype(np.float32) / 255.0 * ((255 - (z.color & 255)) / 255.0)
                rgb = np.array([(z.color >> 24) & 255, (z.color >> 16) & 255, (z.color >> 8) & 255], dtype=np.float32)
                canv[t:b, l:r] = rgb * a[:, :, None] + canv[t:b, l:r] * (1.0 - a[:, :, None])
            cur = z.next
        lib.ass_free_track(tr)
        lib.ass_renderer_done(ren)
        lib.ass_library_done(al)
        Path(out_bord4).parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.rint(np.clip(canv, 0, 255)).astype(np.uint8)).save(out_bord4)

    tt_o.close()
    tt_p.close()
    win_compat = None
    diac_consistency = None
    qa_error = None
    try:
        import font_vi_qa
        win_compat = font_vi_qa.audit_windows_compat(patched_path, orig_path, face_idx=orig_idx)
        diac_consistency = font_vi_qa.audit_diacritic_consistency(patched_path, face_idx=0)
    except Exception as exc:
        qa_error = str(exc)
    return {
        "win_locked": win_locked,
        "baseline_delta_px": base_delta,
        "cap_delta_px": cap_delta,
        "base_px_diff": base_px_diff,
        "missing_vi": miss_vi,
        "missing_non_vi": miss_non_vi,
        "fake_cmap": fake_cmap,
        "collisions": collisions,
        "topo_checked": topo_checked,
        "weld_audit": weld_audit,
        "out_sheet": out_sheet,
        "out_bord4": out_bord4,
        **({"windows_compat": win_compat} if win_compat is not None else {}),
        **({"diacritic_consistency": diac_consistency} if diac_consistency is not None else {}),
        **({"qa_error": qa_error} if qa_error is not None else {}),
    }


# ==============================================================================
# CLI Subcommands (plan, patch, tweak, verify, export-svg, render-p1)
# ==============================================================================

def _parse_val(v: str) -> Any:
    lv = v.lower()
    if lv == "true":
        return True
    if lv == "false":
        return False
    if lv in ("none", "null"):
        return None
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        return v


def _format_profiles_payload() -> dict[str, Any]:
    return {
        "schema": "ass-studio.vi-patch-profiles.v1",
        "profiles": {
            name: {
                "description": cfg.get("description", ""),
                "params": {k: v for k, v in cfg.items() if k != "description"},
            }
            for name, cfg in PROFILES.items()
        },
        "defaults": {k: v for k, v in PROFILE_DEFAULTS.items() if k != "description"},
    }


def cmd_plan(args: argparse.Namespace) -> int:
    db_path = font_db.resolve_db_path(args.db)
    sfnt_info = _inspect_sfnt_flags(args.font, args.face_idx)
    needed = _parse_ass_chars_for_style(args.ass, args.style) if args.ass else {c for c in unicodedata.normalize("NFC", args.text or DEFAULT_QA_PHRASE) if c in VI_DECOMP}
    src_meta = _lookup_or_extract_src_meta(args.font, args.face_idx, db_path)

    rec = default_recipe()
    if getattr(args, "profile", None):
        rec["profile"] = args.profile
    for kv in getattr(args, "set_kv", None) or []:
        _apply_set_kv(rec, kv)

    analysis: dict[str, Any] = {}
    resolved_profile = rec.get("profile") or "auto"
    profile_params: dict[str, Any] = {}
    if sfnt_info.get("container_type") != "corrupt":
        try:
            with tempfile.TemporaryDirectory(prefix="vi_plan_work_") as td:
                wp, wi = _prepare_working_sfnt(args.font, args.face_idx, td)
                tt_p = TTFont(wp, fontNumber=wi, recalcBBoxes=False)
                metrics_p = _measure_metrics_m7(tt_p, wp, wi, src_meta=src_meta, slant_override=rec["global"].get("slant_override_deg"))
                analysis = analyze_font_profile(tt_p, metrics_p, src_meta=src_meta)
                resolved_profile, profile_params = resolve_profile_params(rec["profile"], rec, analysis=analysis)
                tt_p.close()
        except Exception:
            pass

    existing_vi = check_existing_vi_in_db(src_meta, needed, db_path)
    if sfnt_info.get("container_type") == "corrupt" or src_meta.get("case_behavior") == "symbol_or_nonlatin":
        verdict = "BLOCK_TO_P1_OR_TWIN"
        reason = "Corrupt SFNT or non-Latin symbol font"
    elif sfnt_info.get("is_cid_cff"):
        verdict = "BLOCK_TO_P1_OR_TWIN"
        reason = "CID-keyed CFF font; use offline render-p1 or FontDNA-V2 twin"
    elif existing_vi:
        verdict = "USE_EXISTING_VI"
        reason = f"Genuine VI family already installed: {existing_vi[0]['family_id1']}"
    else:
        rough = float(src_meta.get("edge_roughness") or 1.0)
        speck = float(src_meta.get("speckle_holes") or 0.0)
        sratio = float(src_meta.get("stroke_ratio") or 0.14)
        is_dist = rough >= 1.20 or speck >= 2.5
        if is_dist and sratio <= 0.08:
            verdict = "BLOCK_TO_P1_OR_TWIN"
            reason = f"Distressed ultra-thin font (rough={rough:.2f}, stroke={sratio:.3f}); route to Mode C \\p1 or FontDNA-V2 twin"
        elif is_dist or abs(float(src_meta.get("slant_deg") or 0.0)) > 16.0 or float(src_meta.get("o_hv_contrast") or 1.0) >= 2.2 or src_meta.get("case_behavior") == "small_caps" or sratio <= 0.08:
            verdict = "CONDITIONAL_SIGN_PATCH"
            reason = "Patchable with --scope sign; inspect contact sheet & \\bord4 render before finalizing"
        else:
            verdict = "GO_SIGN_PATCH"
            reason = "Clean Tier A/B font ready for --scope sign"

    payload = {
        "schema": "ass-studio.vi-patch-plan.v1",
        "verdict": verdict,
        "reason": reason,
        "requested_profile": rec["profile"],
        "detected_profile": analysis.get("profile"),
        "resolved_profile": resolved_profile,
        "profile_reasons": analysis.get("reasons", []),
        "native_mark_coverage": analysis.get("native_mark_coverage"),
        "profile_params": profile_params,
        "sfnt": sfnt_info,
        "needed_vi_count": len(needed),
        "needed_vi_chars": "".join(sorted(needed)),
        "existing_vi_matches": existing_vi[:3],
        "src_metrics_summary": {
            "style_primary": src_meta.get("style_primary"),
            "case_behavior": src_meta.get("case_behavior"),
            "slant_deg": src_meta.get("slant_deg"),
            "o_hv_contrast": src_meta.get("o_hv_contrast"),
            "stroke_ratio": src_meta.get("stroke_ratio"),
            "edge_roughness": src_meta.get("edge_roughness"),
        },
        "eula_advisory": "RESTRICTED" if sfnt_info.get("eula_restricted") else ("PREVIEW_PRINT" if sfnt_info.get("eula_preview_print") else "CHECK_LICENSE_STR"),
    }
    try:
        import font_vi_qa, font_vi_geometry
        _tt_plan = TTFont(args.font, fontNumber=args.face_idx, recalcBBoxes=False)
        try:
            payload["license_info"] = font_vi_qa.inspect_font_license(_tt_plan)
            payload["self_median_strokes"] = font_vi_geometry.measure_self_median_strokes(_tt_plan)
            payload["acute_grave_slant"] = font_vi_geometry.measure_acute_grave_slant(_tt_plan)
        finally:
            _tt_plan.close()
    except Exception:
        pass
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    db_path = font_db.resolve_db_path(args.db)
    sfnt_info = _inspect_sfnt_flags(args.font, args.face_idx)
    if sfnt_info.get("is_cid_cff") and not args.allow_block_override:
        raise SystemExit("Blocked: CID-keyed CFF font. Use `render-p1` or pass --allow-block-override.")

    rec = json.loads(Path(args.recipe).read_text(encoding="utf-8")) if args.recipe else default_recipe()
    if getattr(args, "profile", None):
        rec["profile"] = args.profile
    for kv in getattr(args, "set_kv", None) or []:
        _apply_set_kv(rec, kv)

    if args.scope == "full-vi":
        target_chars = set(VI_DECOMP.keys())
    elif args.ass:
        target_chars = _parse_ass_chars_for_style(args.ass, args.style)
        if not target_chars:
            target_chars = set(VI_DECOMP.keys())
    elif args.text:
        target_chars = {c for c in unicodedata.normalize("NFC", args.text) if c in VI_DECOMP}
    elif rec.get("target_chars"):
        target_chars = {c for c in rec["target_chars"] if c in VI_DECOMP}
    else:
        target_chars = set(VI_DECOMP.keys())

    h_tag = hashlib.sha256(("".join(sorted(target_chars)) + args.font).encode()).hexdigest()[:6]
    orig_fam = sfnt_info["family"]
    new_fam = args.new_family or rec.get("new_family_name") or (f"{orig_fam} VI_{h_tag}" if args.scope == "sign" else f"{orig_fam} VI")
    ext = ".otf" if sfnt_info["outline_format"] == "CFF" else ".ttf"
    out_font = args.out_font or str(Path(args.out_dir or ".") / f"{re.sub(r'[^A-Za-z0-9._-]+', '_', new_fam)}{ext}")

    rec["scope"] = args.scope
    summary, updated_rec = run_localization_m7(
        args.font, args.face_idx, out_font, new_fam, target_chars, db_path, recipe=rec, keep_style_flags=args.keep_style_flags, compat_word=bool(getattr(args, 'compat_word', False)), autokern_horn=bool(getattr(args, 'autokern_horn', False))
    )

    if args.save_recipe:
        Path(args.save_recipe).parent.mkdir(parents=True, exist_ok=True)
        Path(args.save_recipe).write_text(json.dumps(updated_rec, indent=2, ensure_ascii=False), encoding="utf-8")
        summary["recipe_saved"] = str(Path(args.save_recipe).resolve())

    if args.patch_ass:
        if not args.ass:
            raise SystemExit("--patch-ass requires --ass <input.ass>")
        summary["ass_patch"] = _patch_ass_file(args.ass, args.patch_ass, orig_fam, new_fam, style_filter=args.style, reset_bold_italic=(not args.keep_style_flags))

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def cmd_tweak(args: argparse.Namespace) -> int:
    rec_path = Path(args.recipe)
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    if getattr(args, "profile", None):
        rec["profile"] = args.profile
    for kv in args.set_kv or []:
        _apply_set_kv(rec, kv)

    for kpath in args.reset_key or []:
        if "." not in kpath:
            canon = _PROFILE_ALIASES.get(kpath, kpath)
            if isinstance(rec.get("profile_overrides"), dict) and canon in rec["profile_overrides"]:
                del rec["profile_overrides"][canon]
            elif isinstance(rec.get("global"), dict) and canon in rec["global"]:
                del rec["global"][canon]
            continue
        keys = kpath.split(".")
        cur = rec
        for k in keys[:-1]:
            if not isinstance(cur, dict) or k not in cur:
                cur = None
                break
            cur = cur[k]
        if isinstance(cur, dict) and keys[-1] in cur:
            del cur[keys[-1]]

    rec_path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
    out = {"status": "recipe_updated", "recipe": str(rec_path.resolve())}

    if args.rebuild:
        db_path = font_db.resolve_db_path(args.db)
        src_sfnt = _inspect_sfnt_flags(rec["source_path"], int(rec.get("face_idx") or 0))
        def_ext = ".otf" if src_sfnt.get("outline_format") == "CFF" else ".ttf"
        out_font = args.out_font or str(rec_path.with_suffix(def_ext))
        tchars = {c for c in rec.get("target_chars", "") if c in VI_DECOMP} or set(VI_DECOMP.keys())
        summary, updated_rec = run_localization_m7(
            rec["source_path"],
            int(rec.get("face_idx") or 0),
            out_font,
            rec["new_family_name"],
            tchars,
            db_path,
            recipe=rec,
            keep_style_flags=bool(rec.get("keep_style_flags", False)),
            compat_word=bool(rec.get("compat_word", False)),
            autokern_horn=bool(rec.get("autokern_horn", False)),
        )
        rec_path.write_text(json.dumps(updated_rec, indent=2, ensure_ascii=False), encoding="utf-8")
        out["rebuild"] = summary
        if args.verify_sheet or args.verify_bord4:
            qa_txt = args.text or ("".join(sorted(tchars)) if len(tchars) <= 40 else DEFAULT_QA_PHRASE)
            out["verify"] = run_verify(rec["source_path"], int(rec.get("face_idx") or 0), out_font, qa_txt, out_sheet=args.verify_sheet, out_bord4=args.verify_bord4)

    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    res = run_verify(args.orig_font, args.face_idx, args.patched_font, args.text or DEFAULT_QA_PHRASE, out_sheet=args.out_sheet, out_bord4=args.out_bord4)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if (res["win_locked"] and res["base_px_diff"] == 0 and not res["missing_vi"] and not res["fake_cmap"] and res["collisions"] == 0) else 1


def cmd_export_svg(args: argparse.Namespace) -> int:
    tt = TTFont(args.font, fontNumber=args.face_idx, recalcBBoxes=False)
    upem = int(tt["head"].unitsPerEm)
    asc = int(tt["hhea"].ascent)
    gset = tt.getGlyphSet()
    cm = tt.getBestCmap() or {}
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    chars_raw = args.chars
    chars = [c for c in chars_raw.split(",") if c] if ("," in chars_raw and len(chars_raw) > 1) else list(chars_raw)
    exported = []
    for ch in chars:
        gn = cm.get(ord(ch))
        if not gn or gn not in gset:
            continue
        pen = SVGPathPen(gset)
        gset[gn].draw(pen)
        d = pen.getCommands()
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {upem} {upem}">\n'
            f'  <g transform="translate(0,{asc}) scale(1,-1)">\n'
            f'    <path d="{d}" fill="#000000"/>\n'
            f'  </g>\n</svg>\n'
        )
        p = out_dir / f"U+{ord(ch):04X}_{ch}.svg"
        p.write_text(svg, encoding="utf-8")
        exported.append(str(p))
    tt.close()
    print(json.dumps({"upem": upem, "ascent": asc, "exported": exported}, indent=2, ensure_ascii=False))
    return 0


def cmd_render_p1(args: argparse.Namespace) -> int:
    """Offline Mode C ASS \\p1 vector drawing export (handles TTCollection --face-idx, NFC, & kern/hmtx advances)."""
    tt = TTFont(args.font, fontNumber=args.face_idx, recalcBBoxes=False)
    upem = int(tt["head"].unitsPerEm)
    scale = float(args.fontsize) / float(upem)
    asc = int(tt["hhea"].ascent)
    cm = tt.getBestCmap() or {}
    hmtx = tt["hmtx"]
    kern_map: dict[tuple[str, str], int] = {}
    if "kern" in tt:
        for kt in tt["kern"].kernTables:
            if hasattr(kt, "kernTable"):
                kern_map.update(kt.kernTable)

    txt = unicodedata.normalize("NFC", args.text)
    cmds: list[str] = []
    cur_x = 0.0
    prev_gn = None
    missing = []
    for ch in txt:
        gn = cm.get(ord(ch))
        if not gn:
            missing.append(ch)
            cur_x += 0.3 * upem * scale
            prev_gn = None
            continue
        if prev_gn and (prev_gn, gn) in kern_map:
            cur_x += kern_map[(prev_gn, gn)] * scale
        cs = extract_decomposed_contours(tt, gn)
        for c in cs:
            # Emit simple polygon/bezier commands in ASS \p1 (y-down!)
            rec = RecordingPen()
            p2s = PointToSegmentPen(Qu2CuPen(rec, max_err=0.5, all_cubic=True))
            p2s.beginPath()
            for x, y, st, sm, nm in c:
                p2s.addPoint((cur_x + x * scale, (asc - y) * scale), segmentType=st, smooth=sm, name=nm)
            p2s.endPath()
            for op, pts in rec.value:
                if op == "moveTo":
                    cmds.append(f"m {pts[0][0]:.2f} {pts[0][1]:.2f}")
                elif op == "lineTo":
                    cmds.append(f"l {pts[0][0]:.2f} {pts[0][1]:.2f}")
                elif op == "curveTo":
                    cmds.append(f"b {pts[0][0]:.2f} {pts[0][1]:.2f} {pts[1][0]:.2f} {pts[1][1]:.2f} {pts[2][0]:.2f} {pts[2][1]:.2f}")
        cur_x += hmtx[gn][0] * scale
        prev_gn = gn
    tt.close()
    drawing = " ".join(cmds)
    print(json.dumps({"drawing": f"{{\\p1}}{drawing}{{\\p0}}", "width_px": round(cur_x, 2), "missing_chars": missing}, ensure_ascii=False))
    return 0


def cmd_qa(args: argparse.Namespace) -> int:
    import font_vi_qa
    import font_vi_geometry

    target = Path(args.font)
    src = Path(args.src) if args.src else None
    fix_info = None
    kern_info = None
    out_path = Path(args.out_font) if args.out_font else target

    if args.fix or args.compat_word or args.autokern_horn:
        tt = TTFont(str(target), fontNumber=args.face_idx, recalcBBoxes=False)
        try:
            if args.fix or args.compat_word:
                fix_info = font_vi_qa.fix_windows_compat(tt, compat_word=bool(args.compat_word))
            if args.autokern_horn:
                kern_info = font_vi_geometry.autokern_horn_pairs(tt, min_gap=float(args.min_gap))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tt.save(str(out_path))
        finally:
            tt.close()
        audit_target = out_path
    else:
        audit_target = target

    tt_ro = TTFont(str(audit_target), fontNumber=args.face_idx, recalcBBoxes=False)
    try:
        lic = font_vi_qa.inspect_font_license(tt_ro)
        slant = font_vi_geometry.measure_acute_grave_slant(tt_ro)
        strokes = font_vi_geometry.measure_self_median_strokes(tt_ro)
    finally:
        tt_ro.close()

    win_rep = font_vi_qa.audit_windows_compat(audit_target, src, face_idx=args.face_idx)
    cons_rep = font_vi_qa.audit_diacritic_consistency(audit_target, face_idx=args.face_idx)
    payload = {
        "schema": "ass-studio.vi-font-qa.v1",
        "font": str(audit_target),
        "passed": bool(win_rep["passed"] and cons_rep["passed"]),
        "windows_compat": win_rep,
        "diacritic_consistency": cons_rep,
        "license_info": lic,
        "acute_grave_slant": slant,
        "self_median_strokes": strokes,
        **({"fixes_applied": fix_info} if fix_info is not None else {}),
        **({"horn_autokern": kern_info} if kern_info is not None else {}),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0 if payload["passed"] else 1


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
            def is_compact(flag=False):
                return bool(flag)

            @staticmethod
            def emit_json(data, *, compact=False, **_kw):
                sep = (",", ":") if compact else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep))

            @staticmethod
            def run_with_compact_stdout(fn, *, compact=False, **_kw):
                return fn()

        return _Fallback()


def build_parser() -> argparse.ArgumentParser:
    aio = _load_agent_io()
    p = argparse.ArgumentParser(description="Vietnamese Font Localization & Refinement CLI for ASS Studio (M7)")
    p.add_argument("--list-profiles", action="store_true", help="List available M7 archetype profiles and parameters as JSON")
    sub = p.add_subparsers(dest="cmd", required=False)

    prof_choices = list(PROFILES.keys())

    sp_plan = sub.add_parser("plan", help="Preflight font/ASS and recommend Tier 0 / Mode A / Mode C routing")
    sp_plan.add_argument("font")
    sp_plan.add_argument("--face-idx", type=int, default=0)
    sp_plan.add_argument("--ass", help="Optional .ass file to extract needed characters")
    sp_plan.add_argument("--style", help="Optional ASS Style filter")
    sp_plan.add_argument("--text", help="Optional target Vietnamese text")
    sp_plan.add_argument("--profile", choices=prof_choices, default="auto", help="Archetype profile (default: auto)")
    sp_plan.add_argument("--set", dest="set_kv", action="append", help="Override parameter key=val (repeatable)")
    sp_plan.add_argument("--db", help="Path to font_intel.sqlite")

    sp_patch = sub.add_parser("patch", help="Localize non-VI font using M7 engine + optional profile/recipe")
    sp_patch.add_argument("font")
    sp_patch.add_argument("--face-idx", type=int, default=0)
    sp_patch.add_argument("--scope", choices=["sign", "full-vi"], default="sign")
    sp_patch.add_argument("--ass", help="Extract needed VI chars from .ass")
    sp_patch.add_argument("--style", help="ASS Style filter")
    sp_patch.add_argument("--text", help="Target Vietnamese text")
    sp_patch.add_argument("--out-dir", help="Output directory for patched font")
    sp_patch.add_argument("--out-font", help="Explicit output font file path")
    sp_patch.add_argument("--new-family", help="Override output internal family name")
    sp_patch.add_argument("--profile", choices=prof_choices, default=None, help="Archetype profile (auto|<name>)")
    sp_patch.add_argument("--set", dest="set_kv", action="append", help="Override profile/global/mark parameter key=val (repeatable)")
    sp_patch.add_argument("--recipe", help="Load declarative recipe JSON overrides")
    sp_patch.add_argument("--save-recipe", help="Save editable recipe JSON for interactive `tweak`")
    sp_patch.add_argument("--patch-ass", help="Output path for SHA256-guarded patched .ass")
    sp_patch.add_argument("--keep-style-flags", action="store_true")
    sp_patch.add_argument("--compat-word", action="store_true", help="Raise usWinAscent/Descent to true ink & clear USE_TYPO_METRICS if clipping (for Word/GDI outside locked-metric ASS)")
    sp_patch.add_argument("--autokern-horn", action="store_true", help="Generate optical PairPos kerning after protruding horn glyphs (ơ/ư/Ơ/Ư)")
    sp_patch.add_argument("--allow-block-override", action="store_true")
    sp_patch.add_argument("--db")

    sp_tweak = sub.add_parser("tweak", help="Update recipe.json fields and optionally rebuild & verify")
    sp_tweak.add_argument("recipe")
    sp_tweak.add_argument("--profile", choices=prof_choices, default=None, help="Switch recipe profile (auto|<name>)")
    sp_tweak.add_argument("--set", dest="set_kv", action="append", help="Set parameter key=val (e.g. stack_layout=compact_side or marks.hookabove.sx=1.15)")
    sp_tweak.add_argument("--reset", dest="reset_key", action="append", help="Remove key or dot-path key")
    sp_tweak.add_argument("--rebuild", action="store_true")
    sp_tweak.add_argument("--out-font")
    sp_tweak.add_argument("--text")
    sp_tweak.add_argument("--verify-sheet")
    sp_tweak.add_argument("--verify-bord4")
    sp_tweak.add_argument("--db")

    sp_ver = sub.add_parser("verify", help="Run Gates 1-3 QA & render contact/bord4 verification sheets")
    sp_ver.add_argument("orig_font")
    sp_ver.add_argument("patched_font")
    sp_ver.add_argument("--face-idx", type=int, default=0)
    sp_ver.add_argument("--text")
    sp_ver.add_argument("--out-sheet")
    sp_ver.add_argument("--out-bord4")

    sp_svg = sub.add_parser("export-svg", help="Export UPM-calibrated glyph SVGs for manual/VectorCraft editing")
    sp_svg.add_argument("font")
    sp_svg.add_argument("--face-idx", type=int, default=0)
    sp_svg.add_argument("--chars", required=True)
    sp_svg.add_argument("--out-dir", required=True)

    sp_p1 = sub.add_parser("render-p1", help="Offline Mode C ASS \\p1 vector drawing export")
    sp_p1.add_argument("font")
    sp_p1.add_argument("--face-idx", type=int, default=0)
    sp_p1.add_argument("--text", required=True)
    sp_p1.add_argument("--fontsize", type=float, default=64.0)

    sp_qa = sub.add_parser("qa", help="Audit (and optionally repair) Windows/GDI/Word compat, diacritic consistency & horn kerning on any VI font")
    sp_qa.add_argument("font")
    sp_qa.add_argument("--src", help="Optional original non-VI source font for baseline lsb delta comparison")
    sp_qa.add_argument("--face-idx", type=int, default=0)
    sp_qa.add_argument("--fix", action="store_true", help="Apply safe OpenType fixes (CP1258 bit 8, VI Unicode ranges, GSUB/GPOS feature dedup)")
    sp_qa.add_argument("--compat-word", action="store_true", help="Also raise usWinAscent/Descent to true ink & clear USE_TYPO_METRICS if clipping")
    sp_qa.add_argument("--autokern-horn", action="store_true", help="Add horizontal-slice PairPos kerning after horn letters (ơ/ư/Ơ/Ư)")
    sp_qa.add_argument("--min-gap", type=float, default=50.0, help="Minimum horizontal gap (font units) for horn kerning")
    sp_qa.add_argument("--out-font", help="Output font path when applying fixes (default: overwrite input)")

    aio.add_agent_flags(p)
    return p


def main(argv: list[str] | None = None) -> int:
    aio = _load_agent_io()
    parser = build_parser()
    schema_rc = aio.maybe_emit_schema(
        argv,
        "font_vi_patch.py",
        parser,
        examples={
            None: "python3 scripts/font_vi_patch.py plan orig.ttf --ass ep.ass --profile auto --compact",
            "plan": "python3 scripts/font_vi_patch.py plan orig.ttf --ass ep.ass --profile auto --compact",
            "patch": "python3 scripts/font_vi_patch.py patch orig.ttf --ass ep.ass --scope sign --out-dir Fonts --compact",
            "tweak": "python3 scripts/font_vi_patch.py tweak sign_recipe.json --set marks.hookabove.sx=1.12 --rebuild --compact",
            "verify": "python3 scripts/font_vi_patch.py verify orig.ttf Orig_VI.ttf --text 'Đêm Hè' --compact",
            "export-svg": "python3 scripts/font_vi_patch.py export-svg orig.ttf --chars 'Đ,Ơ,Ự' --out-dir svg_edit --compact",
            "render-p1": "python3 scripts/font_vi_patch.py render-p1 orig.otf --text 'Đêm Hè' --fontsize 64 --compact",
            "qa": "python3 scripts/font_vi_patch.py qa Orig_VI.ttf --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    raw_argv = argv if argv is not None else sys.argv[1:]
    if "--list-profiles" in raw_argv:
        compact = aio.is_compact("--compact" in raw_argv)
        aio.emit_json(_format_profiles_payload(), compact=compact)
        return 0
    args = parser.parse_args(argv)
    if args.list_profiles:
        aio.emit_json(_format_profiles_payload(), compact=args.compact)
        return 0
    if not args.cmd:
        parser.print_help()
        return 2
    dispatch = {
        "plan": cmd_plan,
        "patch": cmd_patch,
        "tweak": cmd_tweak,
        "verify": cmd_verify,
        "export-svg": cmd_export_svg,
        "render-p1": cmd_render_p1,
        "qa": cmd_qa,
    }
    if args.cmd in dispatch:
        return int(aio.run_with_compact_stdout(lambda: dispatch[args.cmd](args), compact=args.compact) or 0)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
