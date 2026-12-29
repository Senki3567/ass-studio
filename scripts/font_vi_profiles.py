#!/usr/bin/env python3
"""Vietnamese M7 font localization archetype profiles, recipes, and validated `--set` parsing.

Internal helper module — re-exported by `font_vi_patch.py`.
"""

from __future__ import annotations

import copy
from pathlib import Path
import sys
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import _common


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

VALID_TOP_SECTIONS = frozenset({"profile", "scope", "new_family_name", "profile_overrides", "global", "marks", "glyphs"})
VALID_GLOBAL_KEYS = frozenset({
    "donor_path", "donor_face_idx", "mark_scale_x", "mark_scale_y",
    "mark_weight_delta", "slant_override_deg", "gap_base_mult", "gap_stack_mult",
    "horn_scale", "horn_dx", "horn_dy", "dcroat_bar_thickness_mult",
    "dcroat_y_frac", "disable_prestacked", "chalk_texture",
})
VALID_MARK_PROPS = frozenset({"sx", "sy", "dx", "dy", "rot", "slant", "shear_deg", "weight", "weight_delta", "scale", "gap", "donor", "path"})
VALID_GLYPH_PROPS = frozenset({"dx", "dy", "sx", "sy", "mark_dx", "mark_dy", "tone_dx", "tone_dy", "dx_mark", "dy_mark", "dx_tone", "dy_tone", "sx_mark", "sy_mark", "horn_dx", "horn_dy", "horn_scale", "gap_base_mult", "gap_stack_mult", "stack_layout", "lsb", "rsb", "advance", "adv_delta", "svg_path"})
_MARK_PROP_ALIASES = {"weight": "weight_delta", "slant": "shear_deg"}
_GLYPH_PROP_ALIASES = {"mark_dx": "dx_mark", "mark_dy": "dy_mark", "tone_dx": "dx_tone", "tone_dy": "dy_tone", "advance": "adv_delta"}


def parse_val(v: str) -> Any:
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


def apply_set_kv(rec: dict[str, Any], raw_kv: str) -> None:
    """Apply validated `--set key=value` into a recipe dict, rejecting typos with helpful hints."""
    if "=" not in raw_kv:
        raise ValueError(f"Invalid --set {raw_kv!r}; expected key=value")
    kpath, raw_v = raw_kv.split("=", 1)
    kpath = kpath.strip()
    if not kpath:
        raise ValueError(f"Invalid --set {raw_kv!r}; empty key")
    val = parse_val(raw_v)

    valid_profile_keys = {k for k in PROFILE_DEFAULTS if k != "description"}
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
        if canon in valid_profile_keys:
            rec.setdefault("profile_overrides", {})[canon] = val
            return
        if canon in VALID_GLOBAL_KEYS:
            rec.setdefault("global", {})[canon] = val
            return
        all_flat = sorted(valid_profile_keys | VALID_GLOBAL_KEYS | {"profile", "scope", "new_family_name"})
        raise ValueError(
            f"Unknown --set key {kpath!r}. Valid flat keys: {', '.join(all_flat)}"
        )

    keys = [k.strip() for k in kpath.split(".")]
    if any(not k for k in keys):
        raise ValueError(f"Invalid dotted --set key {kpath!r}")
    root = keys[0]
    if root not in ("profile_overrides", "global", "marks", "glyphs"):
        raise ValueError(
            f"Unknown --set section {root!r} in {kpath!r}; valid sections: profile_overrides, global, marks, glyphs"
        )
    if root == "profile_overrides":
        if len(keys) != 2:
            raise ValueError(f"Expected profile_overrides.<key>, got {kpath!r}")
        canon = _PROFILE_ALIASES.get(keys[1], keys[1])
        if canon not in valid_profile_keys:
            raise ValueError(f"Unknown profile_overrides key {keys[1]!r}; valid: {', '.join(sorted(valid_profile_keys))}")
        rec.setdefault("profile_overrides", {})[canon] = val
        return
    if root == "global":
        if len(keys) != 2:
            raise ValueError(f"Expected global.<key>, got {kpath!r}")
        canon = _PROFILE_ALIASES.get(keys[1], keys[1])
        if canon not in VALID_GLOBAL_KEYS and canon not in valid_profile_keys:
            raise ValueError(f"Unknown global key {keys[1]!r}; valid: {', '.join(sorted(VALID_GLOBAL_KEYS))}")
        rec.setdefault("global", {})[canon] = val
        return
    if root == "marks":
        if len(keys) != 3:
            raise ValueError(f"Expected marks.<mark_name>.<prop>, got {kpath!r}")
        if keys[2] not in VALID_MARK_PROPS:
            raise ValueError(f"Unknown mark property {keys[2]!r} in {kpath!r}; valid: {', '.join(sorted(VALID_MARK_PROPS))}")
        canon_mp = _MARK_PROP_ALIASES.get(keys[2], keys[2])
        rec.setdefault("marks", {}).setdefault(keys[1], {})[canon_mp] = val
        return
    if root == "glyphs":
        if len(keys) != 3:
            raise ValueError(f"Expected glyphs.<char>.<prop>, got {kpath!r}")
        if keys[2] not in VALID_GLYPH_PROPS:
            raise ValueError(f"Unknown glyph property {keys[2]!r} in {kpath!r}; valid: {', '.join(sorted(VALID_GLYPH_PROPS))}")
        canon_gp = _GLYPH_PROP_ALIASES.get(keys[2], keys[2])
        rec.setdefault("glyphs", {}).setdefault(keys[1], {})[canon_gp] = val
        return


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

    if analysis:
        if req == "auto" or resolved == analysis.get("profile"):
            for k, v in (analysis.get("adaptive_overrides") or {}).items():
                params[k] = v
        elif resolved == "angular_pixel_display" and analysis.get("is_blackletter"):
            for k, v in (analysis.get("adaptive_overrides") or {}).items():
                params[k] = v

    povr = rec.get("profile_overrides") or {}
    for k, v in povr.items():
        ck = _PROFILE_ALIASES.get(k, k)
        if ck in params:
            params[ck] = v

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
        if ck in params and ck not in _MULTIPLIER_OVERRIDE_KEYS and ck not in _OFFSET_OVERRIDE_KEYS and ck not in (
            "dcroat_y_frac", "disable_prestacked", "chalk_texture",
            "donor_path", "donor_face_idx", "mark_weight_delta", "slant_override_deg",
        ):
            params[ck] = v

    params.pop("description", None)
    return resolved, params


def format_profiles_payload() -> dict[str, Any]:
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


if __name__ == "__main__":
    _common.fail_internal_module("font_vi_profiles.py", "python3 scripts/font_vi_patch.py --list-profiles --compact")
