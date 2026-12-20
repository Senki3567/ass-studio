#!/usr/bin/env python3
"""Systematic ASS subtitle output presentation: Actor label taxonomy & Aegisub fold grouping.

Pure Python stdlib (imports sibling `ass_tools.py`, with standalone `agent_io.py` fallback).
Implements the exact arch1t3cht/Aegisub `[Aegisub Extradata]` `_aegi_folddata` specification:
  Data: <extradata_id>,_aegi_folddata,e<side>;<collapsed>;<fold_id>
  Leading event marker: {=<extradata_id>} (or {=<id1>=<id2>} when combined with existing IDs)

Safety guarantees:
- Non-destructive: CLI commands require `--output` distinct from input (never overwrite source).
- Loss-preserving: preserves BOM, encoding, newlines, `[Script Info]` (incl. LayoutResX/Y,
  ScaledBorderAndShadow), `[Fonts]`, `[Graphics]`, `[Aegisub Project Garbage]`, and all
  non-fold `[Aegisub Extradata]` entries byte-for-byte.
- Stable partition: preserves relative event order within every group/subgroup.
- Data-Not-Instructions: all strings from `.ass` files are treated strictly as data.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Sequence

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import ass_tools  # noqa: E402

try:
    import agent_io  # noqa: E402
except ImportError:
    class _AgentIOFallback:
        ENV_VAR = "ASS_STUDIO_COMPACT"

        @staticmethod
        def is_compact(flag: bool = False) -> bool:
            raw = os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower()
            return bool(flag) or raw in ("1", "true", "yes", "on")

        @staticmethod
        def add_compact_arg(parser) -> None:
            parser.add_argument(
                "--compact",
                action="store_true",
                default=False,
                help="Emit compact 1-line JSON summary (or set ASS_STUDIO_COMPACT=1)",
            )

        @staticmethod
        def add_schema_arg(parser) -> None:
            parser.add_argument(
                "--schema",
                action="store_true",
                default=False,
                help="Print JSON Schema + minimal example and exit 0",
            )

        @classmethod
        def emit_json(cls, data, *, compact=False, max_items=12, report_path=None, stream=None):
            out = stream or sys.stdout
            if cls.is_compact(compact):
                text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            else:
                text = json.dumps(data, ensure_ascii=False, indent=2)
            print(text, file=out)
            return text

        @classmethod
        def emit_schema(cls, schema_dict, *, compact=False, stream=None):
            cls.emit_json(schema_dict, compact=compact, max_items=100, stream=stream)
            return 0

        @staticmethod
        def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
            err = {"code": str(code), "message": str(message)}
            if field_path is not None:
                err["field_path"] = field_path
            if hint is not None:
                err["hint"] = hint
            if schema_cmd is not None:
                err["schema_cmd"] = schema_cmd
            print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
            return int(exit_code)

    agent_io = _AgentIOFallback


# ---------------------------------------------------------------------------
# Constants: Canonical Actor Taxonomy & Fold Hierarchy
# ---------------------------------------------------------------------------

FOLDS_KEY = "_aegi_folddata"
KNOWN_SECTIONS = frozenset({
    "script info",
    "v4+ styles",
    "v4 styles",
    "events",
    "fonts",
    "graphics",
    "aegisub project garbage",
    "aegisub extradata",
})

GROUP_ORDER: tuple[str, ...] = (
    "01_DIALOGUE",
    "02_SIGNS",
    "03_SURFACE",
    "04_CLIP",
    "05_SONGS",
    "06_FX",
    "07_NOTES",
)

GROUP_META: dict[str, dict[str, Any]] = {
    "01_DIALOGUE": {
        "title_vi": "[01 | DIALOGUE] Hội thoại",
        "title_en": "[01 | DIALOGUE] Dialogue",
        "default_collapsed": False,
        "prefixes": ("DLG",),
    },
    "02_SIGNS": {
        "title_vi": "[02 | SIGNS] Biển hiệu & Typeset",
        "title_en": "[02 | SIGNS] Signs & Typesetting",
        "default_collapsed": False,
        "prefixes": ("SIGN",),
    },
    "03_SURFACE": {
        "title_vi": "[03 | SURFACE] Bám bề mặt / Non-rigid FBF",
        "title_en": "[03 | SURFACE] FBF Surface Adhesion",
        "default_collapsed": True,
        "prefixes": ("SURF",),
    },
    "04_CLIP": {
        "title_vi": "[04 | CLIP] Clip / Mask vật thể FBF",
        "title_en": "[04 | CLIP] FBF Object Clip / Mask",
        "default_collapsed": True,
        "prefixes": ("CLIP",),
    },
    "05_SONGS": {
        "title_vi": "[05 | SONGS] OP / ED / Insert Song",
        "title_en": "[05 | SONGS] OP / ED / Insert Songs",
        "default_collapsed": True,
        "prefixes": ("OP", "ED", "INS"),
    },
    "06_FX": {
        "title_vi": "[06 | FX] Hiệu ứng & Karaoke FX",
        "title_en": "[06 | FX] FX & Karaoke FX",
        "default_collapsed": True,
        "prefixes": ("FX",),
    },
    "07_NOTES": {
        "title_vi": "[07 | NOTES] Ghi chú QC / Source / Backup",
        "title_en": "[07 | NOTES] QC Notes / Source / Backup",
        "default_collapsed": True,
        "prefixes": ("NOTE", "SRC"),
    },
}

PREFIX_TO_GROUP: dict[str, str] = {
    prefix: gkey
    for gkey, meta in GROUP_META.items()
    for prefix in meta["prefixes"]
}

CATEGORY_ALIASES: dict[str, str] = {
    "dlg": "DLG",
    "dialogue": "DLG",
    "dialog": "DLG",
    "sign": "SIGN",
    "signs": "SIGN",
    "ts": "SIGN",
    "typeset": "SIGN",
    "surf": "SURF",
    "surface": "SURF",
    "warp": "SURF",
    "clip": "CLIP",
    "mask": "CLIP",
    "roto": "CLIP",
    "op": "OP",
    "ed": "ED",
    "ins": "INS",
    "insert": "INS",
    "song": "INS",
    "fx": "FX",
    "kfx": "FX",
    "karaoke": "FX",
    "note": "NOTE",
    "notes": "NOTE",
    "qc": "NOTE",
    "tl": "NOTE",
    "src": "SRC",
    "source": "SRC",
    "backup": "SRC",
    "fold": "FOLD",
}

CANONICAL_PREFIXES = frozenset(set(PREFIX_TO_GROUP) | {"FOLD"})

# Regexes
_LEADING_EXTRADATA_RE = re.compile(r"^(\{(?:=\d+)+\})(.*)$", re.DOTALL)
_EXTRADATA_ID_RE = re.compile(r"=(\d+)")
_DATA_LINE_RE = re.compile(r"^Data:\s*(\d+)\s*,\s*([^,]*)\s*,\s*(.*)$")
_FOLDDATA_VALUE_RE = re.compile(r"^([01]);([01]);(\d+)$")
_ACTOR_RE = re.compile(r"^([A-Z]+):([^.,\r\n]+)(?:\.([^.,\r\n]+))?$")
_FOLD_ACTOR_RE = re.compile(r"^FOLD:([^/\s,\r\n]+)(?:/([^,\r\n]+))?$")
_WS_RE = re.compile(r"\s+")
_TOKEN_SPLIT_RE = re.compile(r"[^a-zA-Z0-9]+")
_KARA_TAG_RE = re.compile(r"\\(?:k[fo]?|K|kt)\d")
_DRAWING_TAG_RE = re.compile(r"\\p[1-9]\d*\b")
_VEC_CLIP_RE = re.compile(r"\\i?clip\(\s*(?:\d+\s*,)?\s*m\s+", re.IGNORECASE)
_SIGN_STRONG_TAG_RE = re.compile(r"\\(?:frx|fry|org|fax|fay|move\()")
_DEFAULT_EVENT_FORMAT = (
    "Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"
)

_SONG_STYLE_TOKENS = frozenset({"op", "ed", "ins", "insert", "song", "songs", "romaji", "kanji", "lyric", "lyrics", "kara", "karaoke"})
_SIGN_STYLE_TOKENS = frozenset({"sign", "signs", "ts", "typeset", "typesetting", "title", "titles", "caption", "logo", "banner", "credit", "credits", "screen", "placard", "label"})
_FX_STYLE_TOKENS = frozenset({"fx", "kfx", "particle", "particles", "glow", "effect"})
_SURF_TOKENS = frozenset({"surf", "surface", "tps", "warp", "nonrigid", "adhere", "mesh"})
_CLIP_TOKENS = frozenset({"clip", "iclip", "mask", "roto", "occlude", "occlusion"})
_NOTE_TOKENS = frozenset({"note", "notes", "qc", "tl", "src", "source", "backup", "web", "raw"})
_FX_EFFECT_TOKENS = frozenset({"fx", "kfx", "kara", "karaoke", "template", "tpl", "code", "particle", "particles", "glow", "flash"})


# ---------------------------------------------------------------------------
# Aegisub inline_string_encode / inline_string_decode (mirrors src/string_codec.cpp)
# ---------------------------------------------------------------------------

def inline_string_encode(text: str) -> str:
    """Encode a string using Aegisub's inline_string_encode scheme."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code <= 0x1F or code in (0x23, 0x2C, 0x3A, 0x7C):
            out.append(f"#{code:02X}")
        else:
            out.append(ch)
    return "".join(out)


def inline_string_decode(text: str) -> str:
    """Decode an Aegisub inline_string_encode string."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "#" and i + 2 < n:
            hex_part = text[i + 1:i + 3]
            try:
                out.append(chr(int(hex_part, 16)))
                i += 3
                continue
            except ValueError:
                pass
        out.append(text[i])
        i += 1
    return "".join(out)


def _decode_extradata_payload(raw_payload: str) -> tuple[str, str]:
    """Return (mode, decoded_value) for an Aegisub Extradata Data value field."""
    if raw_payload.startswith("e"):
        return "e", inline_string_decode(raw_payload[1:])
    if raw_payload.startswith("u"):
        try:
            decoded_bytes = ass_tools.decode_ass_uuencoded_section([raw_payload[1:]])
            return "u", decoded_bytes.decode("utf-8", errors="replace")
        except ValueError:
            return "u", raw_payload[1:]
    return "", raw_payload


def parse_folddata_value(value: str) -> dict[str, int] | None:
    """Parse `<side>;<collapsed>;<fold_id>` into integers, or None if invalid."""
    m = _FOLDDATA_VALUE_RE.match(value.strip())
    if not m:
        return None
    return {
        "side": int(m.group(1)),
        "collapsed": int(m.group(2)),
        "fold_id": int(m.group(3)),
    }


def format_folddata_line(extradata_id: int, side: int, collapsed: int | bool, fold_id: int, newline: str = "\n") -> str:
    """Format an exact Aegisub `[Aegisub Extradata]` `_aegi_folddata` line."""
    if side not in (0, 1):
        raise ValueError(f"fold side must be 0 or 1, got {side!r}")
    if fold_id < 1:
        raise ValueError(f"fold_id must be >= 1, got {fold_id!r}")
    if extradata_id < 0:
        raise ValueError(f"extradata_id must be >= 0, got {extradata_id!r}")
    c_int = 1 if collapsed else 0
    return f"Data: {extradata_id},{FOLDS_KEY},e{side};{c_int};{fold_id}{newline}"


# ---------------------------------------------------------------------------
# Leading Extradata Marker Helpers on Event Text
# ---------------------------------------------------------------------------

def extract_leading_extradata_ids(text: str) -> tuple[list[int], str]:
    """Return (ids, remainder_text) from a leading `{=id1=id2}` block."""
    m = _LEADING_EXTRADATA_RE.match(text)
    if not m:
        return [], text
    ids = [int(x) for x in _EXTRADATA_ID_RE.findall(m.group(1))]
    return ids, m.group(2)


def attach_extradata_id(text: str, extradata_id: int) -> str:
    """Prepend or append `extradata_id` into the leading `{=...}` block."""
    ids, rest = extract_leading_extradata_ids(text)
    if extradata_id not in ids:
        ids.append(extradata_id)
    marker = "{" + "".join(f"={i}" for i in ids) + "}"
    return marker + rest


def remove_extradata_ids(text: str, remove_ids: set[int]) -> str:
    """Remove only specified IDs from leading `{=...}` block, preserving other IDs."""
    ids, rest = extract_leading_extradata_ids(text)
    if not ids:
        return text
    kept = [i for i in ids if i not in remove_ids]
    if not kept:
        return rest
    return "{" + "".join(f"={i}" for i in kept) + "}" + rest


# ---------------------------------------------------------------------------
# Canonical Actor Label Taxonomy API (shared with Track 1 & Track 2)
# ---------------------------------------------------------------------------

def _check_safe_field(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    if "," in value or "\r" in value or "\n" in value:
        raise ValueError(f"{label} must not contain commas or newlines: {value!r}")
    return value.strip()


def make_actor(category: str, slug: str, role: str | None = None) -> str:
    """Build and validate a canonical Actor label: `<PREFIX>:<slug>[.<role>]`.

    Accepts canonical prefixes (`DLG`, `SIGN`, `SURF`, `CLIP`, `OP`, `ED`, `INS`,
    `FX`, `NOTE`, `SRC`, `FOLD`) or lowercase friendly aliases (`dialogue`, `surface`,
    `mask`, `qc`, `source`, etc.). Raises ValueError on empty inputs, commas, or newlines.
    """
    raw_cat = _check_safe_field(category, "category")
    if not raw_cat:
        raise ValueError("category must not be empty")
    prefix = CATEGORY_ALIASES.get(raw_cat.casefold(), raw_cat.upper())
    if prefix not in CANONICAL_PREFIXES:
        raise ValueError(
            f"Unknown Actor category/prefix {category!r}; expected one of {sorted(CANONICAL_PREFIXES)}"
        )

    clean_slug = _WS_RE.sub("_", _check_safe_field(slug, "slug"))
    if not clean_slug:
        raise ValueError("slug must not be empty")

    if prefix == "FOLD":
        if role is not None and role != "":
            clean_role = _WS_RE.sub("_", _check_safe_field(role, "role"))
            if "/" in clean_role:
                raise ValueError(f"FOLD subgroup must not contain '/': {role!r}")
            return f"FOLD:{clean_slug}/{clean_role}"
        return f"FOLD:{clean_slug}"

    if "." in clean_slug or ":" in clean_slug:
        raise ValueError(f"slug must not contain '.' or ':': {slug!r}")

    if role is not None and role != "":
        clean_role = _WS_RE.sub("_", _check_safe_field(role, "role"))
        if "." in clean_role or ":" in clean_role:
            raise ValueError(f"role must not contain '.' or ':': {role!r}")
        return f"{prefix}:{clean_slug}.{clean_role}"
    return f"{prefix}:{clean_slug}"


def parse_actor(actor: str) -> dict[str, Any] | None:
    """Parse a canonical Actor label into structured metadata, or None if non-canonical."""
    if not isinstance(actor, str):
        return None
    s = actor.strip()
    if not s or "," in s or "\r" in s or "\n" in s:
        return None

    mf = _FOLD_ACTOR_RE.match(s)
    if mf:
        return {
            "prefix": "FOLD",
            "slug": mf.group(1),
            "role": mf.group(2),
            "group_key": mf.group(1) if mf.group(1) in GROUP_META else None,
            "is_fold": True,
            "raw": s,
        }

    ma = _ACTOR_RE.match(s)
    if not ma:
        return None
    prefix, slug, role = ma.group(1), ma.group(2), ma.group(3)
    if prefix not in PREFIX_TO_GROUP:
        return None
    return {
        "prefix": prefix,
        "slug": slug,
        "role": role,
        "group_key": PREFIX_TO_GROUP[prefix],
        "is_fold": False,
        "raw": s,
    }


def _tokens(text: str) -> set[str]:
    # Split CamelCase boundaries (e.g. "ShopSign" -> "Shop Sign") without breaking words like "Episode" or "Shop".
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return {t.casefold() for t in _TOKEN_SPLIT_RE.split(spaced) if t}


def _event_duration_ms(row: dict[str, str]) -> int | None:
    try:
        return ass_tools.timestamp_ms(row["End"]) - ass_tools.timestamp_ms(row["Start"])
    except (KeyError, ValueError):
        return None


def _get_event_actor(row: dict[str, str]) -> str:
    return (row.get("Name") if "Name" in row else row.get("Actor", "")).strip()


def _set_event_actor(ev: ass_tools.Event, actor: str) -> list[str]:
    vals = list(ev.values)
    key = "Name" if "Name" in ev.fields else "Actor"
    idx = ev.fields.index(key)
    vals[idx] = actor
    return vals


def _event_text_index(ev: ass_tools.Event) -> int:
    return ev.fields.index("Text")


def _dominant_newline(lines: Sequence[str]) -> str:
    counts = Counter(ass_tools.ending(ln) for ln in lines if ass_tools.ending(ln))
    if not counts:
        return "\n"
    return counts.most_common(1)[0][0]


def _pick_fold_style(doc: ass_tools.Document, preferred: str | None = None) -> str:
    if preferred:
        return preferred
    if "Default" in doc.styles:
        return "Default"
    if doc.styles:
        return next(iter(doc.styles))
    return "Default"


def _group_title(group_key: str, lang: str = "vi") -> str:
    meta = GROUP_META.get(group_key)
    if not meta:
        return group_key
    return meta["title_en"] if lang == "en" else meta["title_vi"]


def _format_event_row(kind: str, fields: Sequence[str], values_by_name: dict[str, str], newline: str = "\n") -> str:
    vals = [str(values_by_name.get(f, "")) for f in fields]
    return f"{kind}: " + ",".join(vals) + newline


def _safe_slug(raw: str, fallback: str = "item") -> str:
    s = _WS_RE.sub("_", raw.strip())
    s = re.sub(r"[.,:\r\n/\\]+", "_", s).strip("_")
    return s or fallback


# ---------------------------------------------------------------------------
# Event Classifier
# ---------------------------------------------------------------------------

def classify_event(ev: ass_tools.Event, style_hints: dict[str, str] | None = None) -> dict[str, Any]:
    """Classify an ASS Event into the canonical group hierarchy.

    Priority:
      1. Synthetic `FOLD:*` Comment boundary markers
      2. Canonical Actor prefix (`DLG:`, `SIGN:`, `SURF:`, `CLIP:`, `OP:`, `ED:`, `INS:`, `FX:`, `NOTE:`, `SRC:`)
      3. Optional `style_hints` map (`Style` -> `group_key`)
      4. Deterministic role/style/effect/tag heuristics (no naive substring false positives)
    """
    row = ev.data()
    actor = _get_event_actor(row)
    style = row.get("Style", "").strip()
    effect = row.get("Effect", "").strip()
    text = row.get("Text", "")
    _, clean_text = extract_leading_extradata_ids(text)

    parsed = parse_actor(actor)
    if parsed:
        if parsed["is_fold"] and ev.kind == "Comment":
            return {
                "group_key": parsed["group_key"] or "07_NOTES",
                "prefix": "FOLD",
                "slug": parsed["slug"],
                "role": parsed["role"],
                "subgroup": parsed["role"],
                "is_fold_marker": True,
                "source": "fold_marker",
                "canonical_actor": actor,
            }
        if not parsed["is_fold"]:
            subgroup = None
            if parsed["group_key"] == "05_SONGS":
                subgroup = parsed["prefix"]
            elif parsed["group_key"] in ("02_SIGNS", "03_SURFACE", "04_CLIP"):
                subgroup = f"{parsed['prefix']}:{parsed['slug']}"
            return {
                "group_key": parsed["group_key"],
                "prefix": parsed["prefix"],
                "slug": parsed["slug"],
                "role": parsed["role"],
                "subgroup": subgroup,
                "is_fold_marker": False,
                "source": "actor",
                "canonical_actor": actor,
            }

    if style_hints and style in style_hints and style_hints[style] in GROUP_META:
        gkey = style_hints[style]
        prefix = GROUP_META[gkey]["prefixes"][0]
        slug = _safe_slug(actor or style, "item")
        return {
            "group_key": gkey,
            "prefix": prefix,
            "slug": slug,
            "role": None,
            "subgroup": prefix if gkey == "05_SONGS" else (f"{prefix}:{slug}" if gkey in ("02_SIGNS", "03_SURFACE", "04_CLIP") else None),
            "is_fold_marker": False,
            "source": "style_hint",
            "canonical_actor": make_actor(prefix, slug),
        }

    eff_tokens = _tokens(effect)
    sty_tokens = _tokens(style)
    act_tokens = _tokens(actor)
    dur_ms = _event_duration_ms(row)

    # Comment events: FX/karaoke templates go to 06_FX; everything else goes to 07_NOTES
    if ev.kind == "Comment":
        if (eff_tokens & _FX_EFFECT_TOKENS) or (act_tokens & {"template", "tmpl", "code", "kara", "kfx"}) or clean_text.lstrip().lower().startswith(("code ", "template ")):
            slug = _safe_slug(actor or effect or "template", "template")
            return {
                "group_key": "06_FX",
                "prefix": "FX",
                "slug": slug,
                "role": None,
                "subgroup": None,
                "is_fold_marker": False,
                "source": "heuristic_comment_fx",
                "canonical_actor": make_actor("FX", slug),
            }
        if actor.casefold().startswith("src") or (eff_tokens & {"src", "source", "backup"}) or (act_tokens & {"src", "source", "backup"}):
            slug = _safe_slug(actor or "backup", "backup")
            return {
                "group_key": "07_NOTES",
                "prefix": "SRC",
                "slug": slug,
                "role": None,
                "subgroup": None,
                "is_fold_marker": False,
                "source": "heuristic_comment_src",
                "canonical_actor": make_actor("SRC", slug),
            }
        slug = _safe_slug(actor or "qc", "qc")
        return {
            "group_key": "07_NOTES",
            "prefix": "NOTE",
            "slug": slug,
            "role": None,
            "subgroup": None,
            "is_fold_marker": False,
            "source": "heuristic_comment_note",
            "canonical_actor": make_actor("NOTE", slug),
        }

    # FBF Surface / Non-rigid warp
    if (eff_tokens & _SURF_TOKENS) or (act_tokens & {"surface", "warp", "tps"}) or actor.casefold() in ("fold-strip", "fold-shadow"):
        role = None
        slug_src = actor or style or "warp"
        if actor.casefold() == "fold-strip":
            slug_src, role = style or "warp", "shade"
        elif actor.casefold() == "fold-shadow":
            slug_src, role = style or "warp", "shadow"
        slug = _safe_slug(slug_src, "warp")
        return {
            "group_key": "03_SURFACE",
            "prefix": "SURF",
            "slug": slug,
            "role": role,
            "subgroup": f"SURF:{slug}",
            "is_fold_marker": False,
            "source": "heuristic_surface",
            "canonical_actor": make_actor("SURF", slug, role),
        }

    # FBF Object Clip / Mask
    if (eff_tokens & _CLIP_TOKENS) or (act_tokens & _CLIP_TOKENS) or (
        _VEC_CLIP_RE.search(clean_text) and dur_ms is not None and 0 < dur_ms <= 60
    ):
        slug = _safe_slug(actor or style or "mask", "mask")
        return {
            "group_key": "04_CLIP",
            "prefix": "CLIP",
            "slug": slug,
            "role": None,
            "subgroup": f"CLIP:{slug}",
            "is_fold_marker": False,
            "source": "heuristic_clip",
            "canonical_actor": make_actor("CLIP", slug),
        }

    # Songs: OP / ED / Insert
    is_song_style = bool(sty_tokens & _SONG_STYLE_TOKENS)
    has_kara = bool(_KARA_TAG_RE.search(clean_text))
    if is_song_style or (eff_tokens & {"op", "ed", "insert", "song"}):
        if "op" in sty_tokens or "op" in eff_tokens:
            prefix = "OP"
        elif "ed" in sty_tokens or "ed" in eff_tokens:
            prefix = "ED"
        else:
            prefix = "INS"
        role = "vi"
        if "romaji" in sty_tokens or "rom" in sty_tokens:
            role = "romaji"
        elif "kanji" in sty_tokens or "jp" in sty_tokens:
            role = "kanji"
        elif (eff_tokens & {"fx", "kfx"}) or (sty_tokens & {"fx", "kfx"}):
            role = "fx"
        elif has_kara:
            role = "romaji"
        if prefix in ("OP", "ED"):
            c_actor = make_actor(prefix, role)
        else:
            c_actor = make_actor(prefix, _safe_slug(style or "song", "song"), role)
        return {
            "group_key": "05_SONGS",
            "prefix": prefix,
            "slug": role if prefix in ("OP", "ED") else _safe_slug(style or "song", "song"),
            "role": None if prefix in ("OP", "ED") else role,
            "subgroup": prefix,
            "is_fold_marker": False,
            "source": "heuristic_song",
            "canonical_actor": c_actor,
        }

    # Standalone FX / Karaoke FX (non-song style)
    if (eff_tokens & {"fx", "kfx", "particle", "particles", "glow", "flash"}) or (sty_tokens & _FX_STYLE_TOKENS) or has_kara:
        slug = _safe_slug(actor or style or "fx", "fx")
        return {
            "group_key": "06_FX",
            "prefix": "FX",
            "slug": slug,
            "role": None,
            "subgroup": None,
            "is_fold_marker": False,
            "source": "heuristic_fx",
            "canonical_actor": make_actor("FX", slug),
        }

    # Signs / Typesetting
    is_sign_style = bool(sty_tokens & _SIGN_STYLE_TOKENS)
    is_sign_effect = bool(eff_tokens & {"sign", "signs", "ts", "typeset", "title", "credit"})
    has_drawing = bool(_DRAWING_TAG_RE.search(clean_text))
    has_strong_ts_tag = bool(_SIGN_STRONG_TAG_RE.search(clean_text))
    if is_sign_style or is_sign_effect or has_drawing or (has_strong_ts_tag and style.casefold() != "default"):
        slug = _safe_slug(actor or style or "sign", "sign")
        return {
            "group_key": "02_SIGNS",
            "prefix": "SIGN",
            "slug": slug,
            "role": None,
            "subgroup": f"SIGN:{slug}",
            "is_fold_marker": False,
            "source": "heuristic_sign",
            "canonical_actor": make_actor("SIGN", slug),
        }

    # Default: Dialogue
    slug = _safe_slug(actor, "unassigned") if actor else "unassigned"
    return {
        "group_key": "01_DIALOGUE",
        "prefix": "DLG",
        "slug": slug,
        "role": None,
        "subgroup": None,
        "is_fold_marker": False,
        "source": "heuristic_dialogue",
        "canonical_actor": make_actor("DLG", slug),
    }


# ---------------------------------------------------------------------------
# Section & Extradata Parsing Helpers
# ---------------------------------------------------------------------------

def _locate_sections(lines: Sequence[str]) -> list[dict[str, Any]]:
    """Locate ASS sections using the same uuencode-safe guard as ass_tools.Document."""
    sections: list[dict[str, Any]] = []
    cur_name = ""
    for idx, full in enumerate(lines):
        body = full[:-len(ass_tools.ending(full))] if ass_tools.ending(full) else full
        stripped = body.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            cand = stripped[1:-1].strip().casefold()
            if cur_name not in ("fonts", "graphics") or cand in KNOWN_SECTIONS or len(stripped) < 40:
                if sections:
                    sections[-1]["end"] = idx
                sections.append({"name": cand, "header": stripped, "start": idx, "end": len(lines)})
                cur_name = cand
    return sections


def _parse_extradata_entries(lines: Sequence[str], extradata_sec: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Parse Data: lines inside [Aegisub Extradata], preserving exact line indices."""
    if not extradata_sec:
        return []
    entries: list[dict[str, Any]] = []
    for idx in range(extradata_sec["start"] + 1, extradata_sec["end"]):
        full = lines[idx]
        eol = ass_tools.ending(full)
        body = full[:-len(eol)] if eol else full
        m = _DATA_LINE_RE.match(body.strip())
        if not m:
            continue
        eid = int(m.group(1))
        key = inline_string_decode(m.group(2))
        mode, value = _decode_extradata_payload(m.group(3))
        is_fold = key == FOLDS_KEY
        fold_info = parse_folddata_value(value) if is_fold else None
        entries.append({
            "idx": idx,
            "line": idx + 1,
            "id": eid,
            "key": key,
            "mode": mode,
            "value": value,
            "is_fold": is_fold,
            "fold_info": fold_info,
            "raw_line": full,
        })
    return entries


def _all_referenced_ids(doc: ass_tools.Document) -> set[int]:
    refs: set[int] = set()
    for ev in doc.events.values():
        text = ev.data().get("Text", "")
        for marker in re.findall(r"\{=([0-9=]+)\}", text):
            refs.update(int(x) for x in marker.split("=") if x)
    return refs


def _allocate_ids(
    defined_ids: Iterable[int],
    referenced_ids: Iterable[int],
    existing_fold_ids: Iterable[int],
    count_pairs: int = 1,
) -> tuple[list[tuple[int, int, int]], int]:
    """Allocate `(open_eid, close_eid, fold_id)` triples strictly above all existing IDs."""
    next_eid = max([*defined_ids, *referenced_ids, 0]) + 1
    next_fid = max([*existing_fold_ids, 0]) + 1
    alloc: list[tuple[int, int, int]] = []
    for _ in range(count_pairs):
        alloc.append((next_eid, next_eid + 1, next_fid))
        next_eid += 2
        next_fid += 1
    return alloc, next_eid


def _ensure_trailing_newline(line: str, newline: str) -> str:
    eol = ass_tools.ending(line)
    if eol:
        return line
    return line + newline


def _insert_extradata_lines(
    lines: list[str],
    new_data_lines: list[str],
    newline: str,
) -> list[str]:
    """Append `new_data_lines` inside `[Aegisub Extradata]`, creating the section if absent."""
    if not new_data_lines:
        return lines
    out = list(lines)
    secs = _locate_sections(out)
    ext_sec = next((s for s in secs if s["name"] == "aegisub extradata"), None)
    if ext_sec is not None:
        insert_at = ext_sec["end"]
        if insert_at > 0:
            out[insert_at - 1] = _ensure_trailing_newline(out[insert_at - 1], newline)
        return out[:insert_at] + new_data_lines + out[insert_at:]

    if out:
        out[-1] = _ensure_trailing_newline(out[-1], newline)
        if out[-1].strip() != "":
            out.append(newline)
    out.append(f"[Aegisub Extradata]{newline}")
    out.extend(new_data_lines)
    return out


# ---------------------------------------------------------------------------
# Reusable Python Helper API for Track 1 (surface-dev) & Track 2 (fbfclip-dev)
# ---------------------------------------------------------------------------

def wrap_lines_in_fold(
    event_lines: Sequence[str],
    *,
    fold_name: str,
    group_key: str,
    fold_id: int,
    open_extradata_id: int,
    close_extradata_id: int,
    collapsed: bool = True,
    style: str = "Default",
    newline: str = "\n",
    fold_style: str = "aegisub",
    event_format: Sequence[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Wrap raw ASS event lines inside a valid Aegisub fold block.

    Uses dedicated `Comment:` boundary rows with `Actor=FOLD:<group_key>` so:
      - One event never carries more than one fold boundary (Aegisub invariant).
      - Even a 1-line block forms a valid >=2-line fold.
      - `Dialogue:` lines are never polluted with `{=id}` markers.

    Returns `(wrapped_event_lines, extradata_data_lines)`.
    """
    if fold_style not in ("aegisub", "comment-only"):
        raise ValueError(f"Unsupported fold_style: {fold_style!r} (expected 'aegisub' or 'comment-only')")
    fmt = tuple(ass_tools.canonical(f) for f in (event_format or _DEFAULT_EVENT_FORMAT))
    clean_title = _check_safe_field(fold_name, "fold_name").strip()
    fold_actor = make_actor("FOLD", group_key)
    count = len(event_lines)
    normalized_events = [_ensure_trailing_newline(str(ln), newline) for ln in event_lines]

    open_label = f"=== {clean_title} ({count}) ==="
    close_label = f"=== /{clean_title} ==="

    extradata_lines: list[str] = []
    if fold_style == "aegisub":
        open_text = f"{{={open_extradata_id}}}{open_label}"
        close_text = f"{{={close_extradata_id}}}{close_label}"
        extradata_lines = [
            format_folddata_line(open_extradata_id, 0, collapsed, fold_id, newline=newline),
            format_folddata_line(close_extradata_id, 1, collapsed, fold_id, newline=newline),
        ]
    else:
        open_text = open_label
        close_text = close_label

    open_row = {
        "Layer": "0",
        "Start": "0:00:00.00",
        "End": "0:00:00.00",
        "Style": style,
        "Name": fold_actor,
        "MarginL": "0",
        "MarginR": "0",
        "MarginV": "0",
        "Effect": "fold_open",
        "Text": open_text,
    }
    close_row = dict(open_row, Effect="fold_close", Text=close_text)
    open_line = _format_event_row("Comment", fmt, open_row, newline=newline)
    close_line = _format_event_row("Comment", fmt, close_row, newline=newline)
    return [open_line, *normalized_events, close_line], extradata_lines


def append_folded_block_to_doc(
    doc: ass_tools.Document | bytes | str | Path,
    event_lines: Sequence[str],
    *,
    fold_name: str,
    group_key: str,
    collapsed: bool = True,
    style: str | None = None,
    fold_style: str = "aegisub",
    output_path: str | Path | None = None,
) -> bytes:
    """Safely append a folded block of event lines to an ASS document.

    Inserts events inside `[Events]` (strictly before any subsequent section like
    `[Aegisub Extradata]`) and allocates fresh `_aegi_folddata` IDs above every
    existing defined or referenced ID. Preserves BOM, encoding, newlines, `[Script Info]`,
    `[Fonts]`, existing events, and non-fold extradata untouched.
    """
    if isinstance(doc, ass_tools.Document):
        parsed = doc
    elif isinstance(doc, (bytes, bytearray)):
        parsed = ass_tools.Document(bytes(doc))
    else:
        parsed = ass_tools.Document.read(doc)

    newline = _dominant_newline(parsed.lines)
    secs = _locate_sections(parsed.lines)
    ev_sec = next((s for s in secs if s["name"] == "events"), None)
    if ev_sec is None:
        raise ValueError("ASS document has no [Events] section")
    ext_sec = next((s for s in secs if s["name"] == "aegisub extradata"), None)
    ext_entries = _parse_extradata_entries(parsed.lines, ext_sec)

    defined_ids = [e["id"] for e in ext_entries]
    referenced_ids = _all_referenced_ids(parsed)
    existing_fids = [
        e["fold_info"]["fold_id"]
        for e in ext_entries
        if e["is_fold"] and e["fold_info"] is not None
    ]
    [(open_eid, close_eid, fold_id)], _ = _allocate_ids(defined_ids, referenced_ids, existing_fids, count_pairs=1)

    ev_format = next(iter(e.fields for e in parsed.events.values()), _DEFAULT_EVENT_FORMAT)
    fold_style_name = _pick_fold_style(parsed, style)
    wrapped, extra_lines = wrap_lines_in_fold(
        event_lines,
        fold_name=fold_name,
        group_key=group_key,
        fold_id=fold_id,
        open_extradata_id=open_eid,
        close_extradata_id=close_eid,
        collapsed=collapsed,
        style=fold_style_name,
        newline=newline,
        fold_style=fold_style,
        event_format=ev_format,
    )

    out_lines = list(parsed.lines)
    insert_at = ev_sec["end"]
    # Keep a single blank separator before the next section if one already exists
    while insert_at > ev_sec["start"] + 1 and out_lines[insert_at - 1].strip() == "":
        insert_at -= 1
    if insert_at > 0:
        out_lines[insert_at - 1] = _ensure_trailing_newline(out_lines[insert_at - 1], newline)
    out_lines = out_lines[:insert_at] + wrapped + out_lines[insert_at:]
    out_lines = _insert_extradata_lines(out_lines, extra_lines, newline)

    result_bytes = parsed.serialize(out_lines)
    if output_path is not None:
        Path(output_path).write_bytes(result_bytes)
    return result_bytes


# ---------------------------------------------------------------------------
# Internal Helpers: Payload Fingerprinting & Fold Stripping
# ---------------------------------------------------------------------------

def _event_multiset_fingerprint(doc: ass_tools.Document, ignore_fold_ids: set[int] | None = None) -> Counter:
    """Return multiset Counter of `(kind, Style, Start, End, clean_Text_without_fold_ids)`."""
    rem = ignore_fold_ids or set()
    c: Counter = Counter()
    for ev in doc.events.values():
        row = ev.data()
        if ev.kind == "Comment" and _get_event_actor(row).startswith("FOLD:"):
            continue
        text = remove_extradata_ids(row.get("Text", ""), rem) if rem else row.get("Text", "")
        c[(ev.kind, row.get("Style", ""), row.get("Start", ""), row.get("End", ""), text)] += 1
    return c


def _strip_fold_structures(doc: ass_tools.Document) -> tuple[list[str], set[int], int]:
    """Remove synthetic `FOLD:*` comments and `_aegi_folddata` entries/markers.

    Returns `(cleaned_lines, stripped_extradata_ids, removed_fold_comment_count)`.
    Preserves all non-fold extradata entries and IDs intact.
    """
    secs = _locate_sections(doc.lines)
    ext_sec = next((s for s in secs if s["name"] == "aegisub extradata"), None)
    ext_entries = _parse_extradata_entries(doc.lines, ext_sec)

    fold_ext_ids = {e["id"] for e in ext_entries if e["is_fold"]}
    fold_ext_line_idxs = {e["idx"] for e in ext_entries if e["is_fold"]}
    non_fold_ext_entries = [e for e in ext_entries if not e["is_fold"]]

    removed_comment_count = 0
    ev_sec = next((s for s in secs if s["name"] == "events"), None)
    ext_drop_range: tuple[int, int] | None = None
    if ext_sec is not None and not non_fold_ext_entries and fold_ext_ids:
        # Remove empty [Aegisub Extradata] section only if it held strictly fold entries
        start = ext_sec["start"]
        if start > 0 and doc.lines[start - 1].strip() == "":
            start -= 1
        ext_drop_range = (start, ext_sec["end"])

    out: list[str] = []
    for idx, full in enumerate(doc.lines):
        if ext_drop_range is not None and ext_drop_range[0] <= idx < ext_drop_range[1]:
            continue
        if idx in fold_ext_line_idxs:
            continue
        line_no = idx + 1
        ev = doc.events.get(line_no)
        if ev is not None:
            row = ev.data()
            actor = _get_event_actor(row)
            if ev.kind == "Comment" and actor.startswith("FOLD:") and row.get("Effect", "").strip() in ("fold_open", "fold_close", ""):
                removed_comment_count += 1
                continue
            if fold_ext_ids:
                t_idx = _event_text_index(ev)
                orig_text = ev.values[t_idx]
                new_text = remove_extradata_ids(orig_text, fold_ext_ids)
                if new_text != orig_text:
                    vals = list(ev.values)
                    vals[t_idx] = new_text
                    out.append(ev.render(vals))
                    continue
        out.append(full)
    return out, fold_ext_ids, removed_comment_count


def _guard_output_path(source: Path, output: Path, force: bool = False) -> None:
    if source.resolve() == output.resolve():
        raise ValueError("Refusing to overwrite source ASS file; choose a distinct --output path")
    if output.exists() and not force:
        raise ValueError(f"Output file already exists: {output} (use --force to overwrite)")


# ---------------------------------------------------------------------------
# Core Operations: inspect_folds, lint_organization, strip_folds, organize_document, wrap_range
# ---------------------------------------------------------------------------

def inspect_folds(doc: ass_tools.Document) -> dict[str, Any]:
    """Inspect existing Aegisub `_aegi_folddata` fold tree, Actor taxonomy, and extradata integrity."""
    secs = _locate_sections(doc.lines)
    ext_sec = next((s for s in secs if s["name"] == "aegisub extradata"), None)
    ext_entries = _parse_extradata_entries(doc.lines, ext_sec)
    ext_by_id: dict[int, dict[str, Any]] = {}
    duplicate_ext_ids: list[int] = []
    for e in ext_entries:
        if e["id"] in ext_by_id:
            duplicate_ext_ids.append(e["id"])
        ext_by_id[e["id"]] = e

    fold_events: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    tree: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    actor_prefixes: Counter = Counter()
    group_counts: Counter = Counter()
    noncanonical_actors: Counter = Counter()
    dialogue_with_fold_extradata: list[int] = []

    for line_no, ev in doc.events.items():
        row = ev.data()
        actor = _get_event_actor(row)
        text = row.get("Text", "")
        ids, _ = extract_leading_extradata_ids(text)
        ev_fold_entries = [ext_by_id[i] for i in ids if i in ext_by_id and ext_by_id[i]["is_fold"]]

        if len(ev_fold_entries) > 1:
            issues.append({
                "line": line_no,
                "severity": "error",
                "issue": "multiple_fold_markers_on_same_line",
                "extradata_ids": [e["id"] for e in ev_fold_entries],
            })
        if ev.kind == "Dialogue" and ev_fold_entries:
            dialogue_with_fold_extradata.append(line_no)

        parsed_actor = parse_actor(actor)
        if parsed_actor:
            actor_prefixes[parsed_actor["prefix"]] += 1
            if not parsed_actor["is_fold"] and parsed_actor["group_key"]:
                group_counts[parsed_actor["group_key"]] += 1
        else:
            if actor:
                noncanonical_actors[actor] += 1
            cls_info = classify_event(ev)
            if not cls_info["is_fold_marker"]:
                group_counts[cls_info["group_key"]] += 1

        if ev_fold_entries:
            fe = ev_fold_entries[0]
            fi = fe["fold_info"]
            if fi is None:
                issues.append({
                    "line": line_no,
                    "severity": "error",
                    "issue": "malformed_folddata_value",
                    "extradata_id": fe["id"],
                    "value": fe["value"],
                })
                continue
            node_evt = {
                "line": line_no,
                "kind": ev.kind,
                "actor": actor,
                "extradata_id": fe["id"],
                "fold_id": fi["fold_id"],
                "side": fi["side"],
                "collapsed": bool(fi["collapsed"]),
                "title": extract_leading_extradata_ids(text)[1],
            }
            fold_events.append(node_evt)
            if fi["side"] == 0:
                node = {
                    "fold_id": fi["fold_id"],
                    "open_line": line_no,
                    "close_line": None,
                    "open_extradata_id": fe["id"],
                    "close_extradata_id": None,
                    "collapsed": bool(fi["collapsed"]),
                    "actor": actor,
                    "title": node_evt["title"],
                    "depth": len(stack),
                    "event_count": 0,
                    "children": [],
                }
                if stack:
                    stack[-1]["children"].append(node)
                else:
                    tree.append(node)
                stack.append(node)
            else:
                if not stack:
                    issues.append({
                        "line": line_no,
                        "severity": "error",
                        "issue": "unmatched_fold_close",
                        "fold_id": fi["fold_id"],
                    })
                elif stack[-1]["fold_id"] != fi["fold_id"]:
                    issues.append({
                        "line": line_no,
                        "severity": "error",
                        "issue": "crossing_or_mismatched_fold",
                        "expected_fold_id": stack[-1]["fold_id"],
                        "found_fold_id": fi["fold_id"],
                    })
                else:
                    top = stack.pop()
                    top["close_line"] = line_no
                    top["close_extradata_id"] = fe["id"]
                    if top["collapsed"] != bool(fi["collapsed"]):
                        issues.append({
                            "line": line_no,
                            "severity": "warning",
                            "issue": "fold_collapsed_state_mismatch",
                            "fold_id": fi["fold_id"],
                        })
        else:
            if stack:
                # Only count non-fold-boundary events inside the innermost fold
                if not (ev.kind == "Comment" and actor.startswith("FOLD:")):
                    for s in stack:
                        s["event_count"] += 1

    for unclosed in stack:
        issues.append({
            "line": unclosed["open_line"],
            "severity": "error",
            "issue": "unclosed_fold",
            "fold_id": unclosed["fold_id"],
        })

    # Orphan fold extradata definitions never referenced by any event
    all_refs = _all_referenced_ids(doc)
    defined_ids = {e["id"] for e in ext_entries}
    undefined_refs = sorted(all_refs - defined_ids)
    orphan_fold_ids = sorted(e["id"] for e in ext_entries if e["is_fold"] and e["id"] not in all_refs)
    for oid in orphan_fold_ids:
        issues.append({"severity": "warning", "issue": "orphan_fold_extradata_id", "extradata_id": oid})
    for uid in undefined_refs:
        issues.append({"severity": "error", "issue": "undefined_extradata_reference", "extradata_id": uid})
    for did in sorted(set(duplicate_ext_ids)):
        issues.append({"severity": "error", "issue": "duplicate_extradata_id", "extradata_id": did})

    return {
        "schema": "ass-studio.fold-inspect.v1",
        "sha256": doc.sha256,
        "extradata": {
            "total_entries": len(ext_entries),
            "fold_entries": sum(1 for e in ext_entries if e["is_fold"]),
            "non_fold_entries": sum(1 for e in ext_entries if not e["is_fold"]),
            "duplicate_ids": sorted(set(duplicate_ext_ids)),
            "undefined_referenced_ids": undefined_refs,
            "orphan_fold_ids": orphan_fold_ids,
        },
        "fold_count": sum(1 for f in fold_events if f["side"] == 0),
        "dialogue_with_fold_extradata_count": len(dialogue_with_fold_extradata),
        "folds": tree,
        "actor_prefix_counts": dict(sorted(actor_prefixes.items())),
        "group_event_counts": dict(sorted(group_counts.items())),
        "noncanonical_actor_count": sum(noncanonical_actors.values()),
        "noncanonical_actors": dict(noncanonical_actors.most_common(30)),
        "issues": issues,
        "status": "FAIL" if any(i["severity"] == "error" for i in issues) else ("WARN" if issues else "PASS"),
    }


def lint_organization(
    doc: ass_tools.Document,
    *,
    strict_dialogue_actor: bool = False,
) -> dict[str, Any]:
    """Lint ASS Actor label taxonomy compliance and Aegisub fold integrity."""
    insp = inspect_folds(doc)
    issues: list[dict[str, Any]] = list(insp["issues"])

    for line_no, ev in doc.events.items():
        row = ev.data()
        actor = _get_event_actor(row)
        if "," in actor or "\r" in actor or "\n" in actor:
            issues.append({
                "line": line_no,
                "severity": "error",
                "issue": "illegal_char_in_actor",
                "actor": actor,
            })
            continue
        parsed = parse_actor(actor)
        if parsed is None:
            cls_info = classify_event(ev)
            is_dlg = cls_info["group_key"] == "01_DIALOGUE"
            if is_dlg and not strict_dialogue_actor and actor:
                continue
            issues.append({
                "line": line_no,
                "severity": "warning",
                "issue": "noncanonical_actor",
                "actor": actor,
                "suggested_actor": cls_info["canonical_actor"],
                "group_key": cls_info["group_key"],
            })
        elif parsed["is_fold"] and ev.kind != "Comment":
            issues.append({
                "line": line_no,
                "severity": "error",
                "issue": "fold_actor_on_dialogue_event",
                "actor": actor,
            })

    if insp["dialogue_with_fold_extradata_count"] > 0:
        issues.append({
            "severity": "warning",
            "issue": "dialogue_carries_fold_extradata",
            "count": insp["dialogue_with_fold_extradata_count"],
        })

    errors = sum(1 for i in issues if i["severity"] == "error")
    warnings = sum(1 for i in issues if i["severity"] == "warning")
    return {
        "schema": "ass-studio.org-lint.v1",
        "sha256": doc.sha256,
        "status": "FAIL" if errors > 0 else ("WARN" if warnings > 0 else "PASS"),
        "error_count": errors,
        "warning_count": warnings,
        "fold_count": insp["fold_count"],
        "actor_prefix_counts": insp["actor_prefix_counts"],
        "group_event_counts": insp["group_event_counts"],
        "issues": issues,
    }


def strip_folds(
    source: str | Path | ass_tools.Document,
    output: str | Path,
    *,
    encoding: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Strip synthetic `FOLD:*` comments and `_aegi_folddata` entries without touching other data."""
    out_p = Path(output)
    if isinstance(source, ass_tools.Document):
        doc = source
        if out_p.exists() and not force:
            raise ValueError(f"Output file already exists: {out_p} (use --force to overwrite)")
    else:
        src_p = Path(source)
        _guard_output_path(src_p, out_p, force=force)
        doc = ass_tools.Document.read(src_p, encoding=encoding)

    cleaned_lines, fold_ext_ids, removed_comments = _strip_fold_structures(doc)
    out_bytes = doc.serialize(cleaned_lines)
    out_p.write_bytes(out_bytes)
    after = ass_tools.Document(out_bytes, encoding=doc.encoding)
    return {
        "schema": "ass-studio.strip-folds.v1",
        "before_sha256": doc.sha256,
        "after_sha256": after.sha256,
        "output": str(out_p),
        "removed_fold_comments": removed_comments,
        "removed_fold_extradata_ids": len(fold_ext_ids),
        "payload_multiset_match": _event_multiset_fingerprint(doc, fold_ext_ids) == _event_multiset_fingerprint(after),
    }


def organize_document(
    source: str | Path | ass_tools.Document,
    output: str | Path,
    *,
    nest_subgroups: bool = False,
    fold_style: str = "aegisub",
    lang: str = "vi",
    preserve_dialogue_actor: bool = True,
    protect_groups: Sequence[str] | None = None,
    style_hints: dict[str, str] | None = None,
    encoding: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Systematically organize an ASS file into Actor taxonomy & Aegisub folds.

    Guarantees:
      - Stable partition (original relative order strictly preserved inside each group/subgroup).
      - Protected groups keep their exact original event lines/Actor labels untouched.
      - Idempotent: re-running replaces synthetic `FOLD:*` comments + `_aegi_folddata` while
        preserving all non-fold `[Aegisub Extradata]` entries, `[Script Info]`, `[Fonts]`, BOM, and newlines.
    """
    if fold_style not in ("aegisub", "comment-only"):
        raise ValueError(f"Unsupported fold_style: {fold_style!r}")
    if lang not in ("vi", "en"):
        raise ValueError(f"Unsupported lang: {lang!r}")

    out_p = Path(output)
    if isinstance(source, ass_tools.Document):
        orig_doc = source
        if out_p.exists() and not force:
            raise ValueError(f"Output file already exists: {out_p} (use --force to overwrite)")
    else:
        src_p = Path(source)
        _guard_output_path(src_p, out_p, force=force)
        orig_doc = ass_tools.Document.read(src_p, encoding=encoding)

    protected = {g.strip() for g in (protect_groups or ()) if g.strip()}
    unknown_prot = protected - set(GROUP_META)
    if unknown_prot:
        raise ValueError(f"Unknown protected group key(s): {sorted(unknown_prot)}")

    # First strip any previous synthetic folds so organize is strictly idempotent
    cleaned_lines, stripped_fold_ids, _ = _strip_fold_structures(orig_doc)
    clean_doc = ass_tools.Document(orig_doc.serialize(cleaned_lines), encoding=orig_doc.encoding)
    newline = _dominant_newline(clean_doc.lines)

    secs = _locate_sections(clean_doc.lines)
    ev_sec = next((s for s in secs if s["name"] == "events"), None)
    if ev_sec is None:
        raise ValueError("ASS document has no [Events] section")
    ext_sec = next((s for s in secs if s["name"] == "aegisub extradata"), None)
    ext_entries = _parse_extradata_entries(clean_doc.lines, ext_sec)

    defined_ids = [e["id"] for e in ext_entries]
    referenced_ids = _all_referenced_ids(clean_doc)
    existing_fids = [
        e["fold_info"]["fold_id"]
        for e in ext_entries
        if e["is_fold"] and e["fold_info"] is not None
    ]
    next_eid = max([*defined_ids, *referenced_ids, 0]) + 1
    next_fid = max([*existing_fids, 0]) + 1

    # Preserve non-event header lines inside [Events] (Format:, comments, etc.)
    ev_header_lines: list[str] = []
    ev_header_lines.append(clean_doc.lines[ev_sec["start"]])
    for idx in range(ev_sec["start"] + 1, ev_sec["end"]):
        if (idx + 1) in clean_doc.events:
            continue
        # Keep Format: lines and non-trailing blank/comment lines before first event
        ev_header_lines.append(clean_doc.lines[idx])

    # Classify & stably partition all events
    grouped: dict[str, list[tuple[ass_tools.Event, dict[str, Any]]]] = defaultdict(list)
    actors_updated = 0
    for line_no in sorted(clean_doc.events):
        ev = clean_doc.events[line_no]
        info = classify_event(ev, style_hints=style_hints)
        grouped[info["group_key"]].append((ev, info))

    ev_format = next(iter(e.fields for e in clean_doc.events.values()), _DEFAULT_EVENT_FORMAT)
    fold_style_name = _pick_fold_style(clean_doc)

    # Render groups deterministically in GROUP_ORDER
    rendered_events: list[str] = []
    new_extradata_lines: list[str] = []
    groups_summary: list[dict[str, Any]] = []

    for gkey in GROUP_ORDER:
        items = grouped.get(gkey)
        if not items:
            continue
        is_protected = gkey in protected
        meta = GROUP_META[gkey]
        top_title = _group_title(gkey, lang=lang)
        top_collapsed = bool(meta["default_collapsed"])

        # Prepare event lines (preserving exact original line if protected)
        prepared: list[tuple[str, dict[str, Any]]] = []
        for ev, info in items:
            if is_protected:
                prepared.append((_ensure_trailing_newline(clean_doc.lines[ev.line - 1], newline), info))
                continue
            row = ev.data()
            cur_actor = _get_event_actor(row)
            target_actor = cur_actor
            if gkey == "01_DIALOGUE" and preserve_dialogue_actor and cur_actor and not parse_actor(cur_actor):
                target_actor = cur_actor
            elif cur_actor != info["canonical_actor"]:
                target_actor = info["canonical_actor"]
                actors_updated += 1
            if target_actor != cur_actor:
                vals = _set_event_actor(ev, target_actor)
                rendered = _ensure_trailing_newline(ev.render(vals), newline)
            else:
                rendered = _ensure_trailing_newline(clean_doc.lines[ev.line - 1], newline)
            prepared.append((rendered, info))

        # Allocate outer fold IDs before nested subgroups so raw file order is monotonic.
        t_open_eid, t_close_eid, t_fid = next_eid, next_eid + 1, next_fid
        next_eid += 2
        next_fid += 1

        group_body_lines: list[str] = []
        sub_extradata_lines: list[str] = []
        subgroup_count = 0
        if nest_subgroups and gkey in ("02_SIGNS", "03_SURFACE", "04_CLIP", "05_SONGS"):
            sub_map: dict[str, list[str]] = defaultdict(list)
            sub_order: list[str] = []
            for ln, info in prepared:
                sk = info.get("subgroup") or gkey
                if sk not in sub_map:
                    sub_order.append(sk)
                sub_map[sk].append(ln)
            for sk in sub_order:
                sub_lines = sub_map[sk]
                if len(sub_order) == 1 and sk == gkey:
                    group_body_lines.extend(sub_lines)
                    continue
                subgroup_count += 1
                s_open_eid, s_close_eid, s_fid = next_eid, next_eid + 1, next_fid
                next_eid += 2
                next_fid += 1
                sub_wrapped, sub_ext = wrap_lines_in_fold(
                    sub_lines,
                    fold_name=f"{sk}",
                    group_key=f"{gkey}/{_safe_slug(sk, 'sub')}",
                    fold_id=s_fid,
                    open_extradata_id=s_open_eid,
                    close_extradata_id=s_close_eid,
                    collapsed=top_collapsed,
                    style=fold_style_name,
                    newline=newline,
                    fold_style=fold_style,
                    event_format=ev_format,
                )
                group_body_lines.extend(sub_wrapped)
                sub_extradata_lines.extend(sub_ext)
        else:
            group_body_lines = [ln for ln, _ in prepared]

        top_wrapped, top_ext = wrap_lines_in_fold(
            group_body_lines,
            fold_name=top_title,
            group_key=gkey,
            fold_id=t_fid,
            open_extradata_id=t_open_eid,
            close_extradata_id=t_close_eid,
            collapsed=top_collapsed,
            style=fold_style_name,
            newline=newline,
            fold_style=fold_style,
            event_format=ev_format,
        )
        # Keep accurate top-level item count (not counting nested boundary lines)
        if subgroup_count > 0:
            open_marker = f"{{={t_open_eid}}}" if fold_style == "aegisub" else ""
            top_wrapped[0] = _format_event_row(
                "Comment",
                ev_format,
                {
                    "Layer": "0",
                    "Start": "0:00:00.00",
                    "End": "0:00:00.00",
                    "Style": fold_style_name,
                    "Name": make_actor("FOLD", gkey),
                    "MarginL": "0",
                    "MarginR": "0",
                    "MarginV": "0",
                    "Effect": "fold_open",
                    "Text": f"{open_marker}=== {top_title} ({len(prepared)}) ===",
                },
                newline=newline,
            )

        rendered_events.extend(top_wrapped)
        new_extradata_lines.extend(top_ext)
        new_extradata_lines.extend(sub_extradata_lines)
        groups_summary.append({
            "group_key": gkey,
            "title": top_title,
            "event_count": len(prepared),
            "subgroups": subgroup_count,
            "collapsed": top_collapsed,
            "protected": is_protected,
        })

    # Reassemble file preserving every non-[Events] section byte-for-byte
    prefix_lines = list(clean_doc.lines[:ev_sec["start"]])
    suffix_lines = list(clean_doc.lines[ev_sec["end"]:])

    # Keep Format: lines right at top of [Events], drop trailing blank line inside old [Events]
    # and re-add a single blank line before the next section if suffix_lines exists.
    trimmed_header = list(ev_header_lines)
    while len(trimmed_header) > 1 and trimmed_header[-1].strip() == "":
        trimmed_header.pop()
    if trimmed_header:
        trimmed_header[-1] = _ensure_trailing_newline(trimmed_header[-1], newline)

    new_ev_section = trimmed_header + rendered_events
    if suffix_lines:
        new_ev_section.append(newline)

    assembled = prefix_lines + new_ev_section + suffix_lines
    assembled = _insert_extradata_lines(assembled, new_extradata_lines, newline)

    out_bytes = orig_doc.serialize(assembled)
    out_p.write_bytes(out_bytes)

    after_doc = ass_tools.Document(out_bytes, encoding=orig_doc.encoding)
    before_fp = _event_multiset_fingerprint(orig_doc, stripped_fold_ids)
    after_fp = _event_multiset_fingerprint(after_doc, set(e["id"] for e in _parse_extradata_entries(after_doc.lines, next((s for s in _locate_sections(after_doc.lines) if s["name"] == "aegisub extradata"), None)) if e["is_fold"]))

    return {
        "schema": "ass-studio.organize.v1",
        "before_sha256": orig_doc.sha256,
        "after_sha256": after_doc.sha256,
        "output": str(out_p),
        "fold_style": fold_style,
        "lang": lang,
        "nest_subgroups": nest_subgroups,
        "preserve_dialogue_actor": preserve_dialogue_actor,
        "actors_updated": actors_updated,
        "groups": groups_summary,
        "payload_multiset_match": before_fp == after_fp,
        "extradata_after": after_doc.inventory()["extradata"],
        "bom_preserved": orig_doc.bom == after_doc.bom,
        "encoding": after_doc.encoding,
    }


def wrap_line_range(
    source: str | Path | ass_tools.Document,
    output: str | Path,
    *,
    group_key: str,
    title: str,
    line_start: int,
    line_end: int,
    collapsed: bool = True,
    fold_style: str = "aegisub",
    encoding: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Wrap an inclusive physical line range `[line_start:line_end]` of events inside a fold."""
    if line_start < 1 or line_end < line_start:
        raise ValueError(f"Invalid line range {line_start}:{line_end}")
    out_p = Path(output)
    if isinstance(source, ass_tools.Document):
        doc = source
        if out_p.exists() and not force:
            raise ValueError(f"Output file already exists: {out_p} (use --force to overwrite)")
    else:
        src_p = Path(source)
        _guard_output_path(src_p, out_p, force=force)
        doc = ass_tools.Document.read(src_p, encoding=encoding)

    secs = _locate_sections(doc.lines)
    ev_sec = next((s for s in secs if s["name"] == "events"), None)
    if ev_sec is None:
        raise ValueError("ASS document has no [Events] section")
    start_idx = line_start - 1
    end_idx = line_end  # exclusive slice
    if start_idx <= ev_sec["start"] or end_idx > ev_sec["end"]:
        raise ValueError(
            f"Line range {line_start}:{line_end} must lie strictly inside [Events] "
            f"(lines {ev_sec['start'] + 2}..{ev_sec['end']})"
        )

    newline = _dominant_newline(doc.lines)
    ext_sec = next((s for s in secs if s["name"] == "aegisub extradata"), None)
    ext_entries = _parse_extradata_entries(doc.lines, ext_sec)
    [(open_eid, close_eid, fold_id)], _ = _allocate_ids(
        [e["id"] for e in ext_entries],
        _all_referenced_ids(doc),
        [e["fold_info"]["fold_id"] for e in ext_entries if e["is_fold"] and e["fold_info"] is not None],
        count_pairs=1,
    )
    ev_format = next(iter(e.fields for e in doc.events.values()), _DEFAULT_EVENT_FORMAT)
    target_lines = doc.lines[start_idx:end_idx]
    wrapped, extra_lines = wrap_lines_in_fold(
        target_lines,
        fold_name=title,
        group_key=group_key,
        fold_id=fold_id,
        open_extradata_id=open_eid,
        close_extradata_id=close_eid,
        collapsed=collapsed,
        style=_pick_fold_style(doc),
        newline=newline,
        fold_style=fold_style,
        event_format=ev_format,
    )
    assembled = list(doc.lines[:start_idx]) + wrapped + list(doc.lines[end_idx:])
    assembled = _insert_extradata_lines(assembled, extra_lines, newline)
    out_bytes = doc.serialize(assembled)
    out_p.write_bytes(out_bytes)
    after = ass_tools.Document(out_bytes, encoding=doc.encoding)
    return {
        "schema": "ass-studio.wrap-fold.v1",
        "before_sha256": doc.sha256,
        "after_sha256": after.sha256,
        "output": str(out_p),
        "group_key": group_key,
        "title": title,
        "wrapped_line_range": [line_start, line_end],
        "wrapped_line_count": len(target_lines),
        "fold_id": fold_id,
        "collapsed": collapsed,
        "fold_style": fold_style,
    }


# ---------------------------------------------------------------------------
# CLI Schemas & Main Entry Point
# ---------------------------------------------------------------------------

_SCHEMAS: dict[str, dict[str, Any]] = {
    "organize": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "ass_organize.py organize",
        "description": "Stably partition ASS events into systematic Actor labels and Aegisub `_aegi_folddata` fold groups.",
        "actor_prefixes": {k: v for k, v in sorted(PREFIX_TO_GROUP.items())},
        "group_order": list(GROUP_ORDER),
        "fold_extradata_format": "Data: <id>,_aegi_folddata,e<side>;<collapsed>;<fold_id>",
        "minimal_example": "python3 scripts/ass_organize.py organize input.ass --output organized.ass --nest-subgroups --compact",
    },
    "wrap": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "ass_organize.py wrap",
        "description": "Wrap an inclusive physical line range inside [Events] with a valid Aegisub fold block.",
        "minimal_example": "python3 scripts/ass_organize.py wrap input.ass --output wrapped.ass --group 03_SURFACE --title \"Bottle Label\" --lines 15:42 --collapsed --compact",
    },
    "lint": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "ass_organize.py lint",
        "description": "Audit Actor label taxonomy compliance and Aegisub fold nesting/extradata integrity.",
        "minimal_example": "python3 scripts/ass_organize.py lint input.ass --strict --compact",
    },
    "inspect-folds": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "ass_organize.py inspect-folds",
        "description": "Inspect parsed Aegisub fold tree, Actor taxonomy breakdown, and extradata ID health.",
        "minimal_example": "python3 scripts/ass_organize.py inspect-folds input.ass --compact",
    },
    "strip-folds": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "ass_organize.py strip-folds",
        "description": "Remove synthetic FOLD:* comments and `_aegi_folddata` metadata while preserving all other bytes/extradata.",
        "minimal_example": "python3 scripts/ass_organize.py strip-folds input.ass --output clean.ass --compact",
    },
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Systematic ASS output organization: Actor label taxonomy & Aegisub fold grouping."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_org = sub.add_parser("organize", help="Organize ASS events into systematic Actor labels and Aegisub folds")
    p_org.add_argument("ass", nargs="?", help="Input ASS file")
    p_org.add_argument("--output", help="Output candidate ASS file (must differ from input)")
    p_org.add_argument("--nest-subgroups", action="store_true", help="Create nested sub-folds per sign/surface/clip/song")
    p_org.add_argument("--fold-style", choices=("aegisub", "comment-only"), default="aegisub")
    p_org.add_argument("--lang", choices=("vi", "en"), default="vi")
    p_org.add_argument(
        "--preserve-dialogue-actor",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Keep existing bare speaker names on Dialogue events (default: true)",
    )
    p_org.add_argument("--protect-groups", nargs="*", default=[], help="Group keys to leave byte-for-byte untouched")
    p_org.add_argument("--encoding", help="Explicit input/output encoding")
    p_org.add_argument("--force", action="store_true", help="Allow overwriting an existing output candidate")

    p_wrap = sub.add_parser("wrap", help="Wrap an inclusive physical line range inside a fold")
    p_wrap.add_argument("ass", nargs="?", help="Input ASS file")
    p_wrap.add_argument("--output", help="Output candidate ASS file")
    p_wrap.add_argument("--group", help="Fold group key (e.g. 03_SURFACE, 04_CLIP)")
    p_wrap.add_argument("--title", help="Human + agent readable fold title")
    p_wrap.add_argument("--lines", help="Inclusive physical line range: START:END")
    grp_col = p_wrap.add_mutually_exclusive_group()
    grp_col.add_argument("--collapsed", dest="collapsed", action="store_true", default=True)
    grp_col.add_argument("--expanded", dest="collapsed", action="store_false")
    p_wrap.add_argument("--fold-style", choices=("aegisub", "comment-only"), default="aegisub")
    p_wrap.add_argument("--encoding", help="Explicit input/output encoding")
    p_wrap.add_argument("--force", action="store_true")

    p_lint = sub.add_parser("lint", help="Lint Actor taxonomy compliance and Aegisub fold integrity")
    p_lint.add_argument("ass", nargs="?", help="Input ASS file")
    p_lint.add_argument("--strict-dialogue-actor", action="store_true", help="Flag bare speaker names on Dialogue")
    p_lint.add_argument("--strict", action="store_true", help="Return exit code 2 if any error/warning is found")
    p_lint.add_argument("--encoding", help="Explicit input encoding")

    p_insp = sub.add_parser("inspect-folds", help="Dump parsed fold tree and Actor taxonomy breakdown")
    p_insp.add_argument("ass", nargs="?", help="Input ASS file")
    p_insp.add_argument("--encoding", help="Explicit input encoding")

    p_strip = sub.add_parser("strip-folds", help="Remove synthetic FOLD:* comments and _aegi_folddata entries")
    p_strip.add_argument("ass", nargs="?", help="Input ASS file")
    p_strip.add_argument("--output", help="Output candidate ASS file")
    p_strip.add_argument("--encoding", help="Explicit input/output encoding")
    p_strip.add_argument("--force", action="store_true")

    for sp in sub.choices.values():
        agent_io.add_compact_arg(sp)
        agent_io.add_schema_arg(sp)

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and "--schema" in raw_argv and set(raw_argv).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "ass_organize.py",
                "subcommands": list(sub.choices.keys()),
                "minimal_example": "python3 scripts/ass_organize.py organize ep.ass --output ep.org.ass --nest-subgroups --compact",
            },
            compact=("--compact" in raw_argv),
        )

    args = parser.parse_args(argv)
    if getattr(args, "schema", False):
        return agent_io.emit_schema(_SCHEMAS[args.command], compact=args.compact)

    try:
        if not args.ass:
            return agent_io.emit_error(
                "missing_input",
                f"{args.command} requires an input <ass> file",
                field_path="$.ass",
                hint="Pass an ASS path or run with --schema.",
                schema_cmd=f"python3 scripts/ass_organize.py {args.command} --schema",
            )

        if args.command == "organize":
            if not args.output:
                return agent_io.emit_error(
                    "missing_output",
                    "organize requires --output <candidate.ass>",
                    field_path="$.output",
                    schema_cmd="python3 scripts/ass_organize.py organize --schema",
                )
            res = organize_document(
                args.ass,
                args.output,
                nest_subgroups=args.nest_subgroups,
                fold_style=args.fold_style,
                lang=args.lang,
                preserve_dialogue_actor=args.preserve_dialogue_actor,
                protect_groups=args.protect_groups,
                encoding=args.encoding,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact)
            return 0 if res.get("payload_multiset_match") else 2

        if args.command == "wrap":
            if not args.output or not args.group or not args.title or not args.lines:
                return agent_io.emit_error(
                    "missing_required_arguments",
                    "wrap requires --output, --group, --title, and --lines START:END",
                    schema_cmd="python3 scripts/ass_organize.py wrap --schema",
                )
            m = re.fullmatch(r"(\d+):(\d+)", args.lines.strip())
            if not m:
                return agent_io.emit_error(
                    "invalid_line_range",
                    f"Expected START:END integers for --lines, got {args.lines!r}",
                    field_path="$.lines",
                )
            res = wrap_line_range(
                args.ass,
                args.output,
                group_key=args.group,
                title=args.title,
                line_start=int(m.group(1)),
                line_end=int(m.group(2)),
                collapsed=args.collapsed,
                fold_style=args.fold_style,
                encoding=args.encoding,
                force=args.force,
            )
            agent_io.emit_json(res, compact=args.compact)
            return 0

        if args.command == "lint":
            doc = ass_tools.Document.read(args.ass, encoding=args.encoding)
            res = lint_organization(doc, strict_dialogue_actor=args.strict_dialogue_actor)
            agent_io.emit_json(res, compact=args.compact)
            if args.strict and res["status"] != "PASS":
                return 2
            return 0

        if args.command == "inspect-folds":
            doc = ass_tools.Document.read(args.ass, encoding=args.encoding)
            res = inspect_folds(doc)
            agent_io.emit_json(res, compact=args.compact)
            return 0

        if args.command == "strip-folds":
            if not args.output:
                return agent_io.emit_error(
                    "missing_output",
                    "strip-folds requires --output <candidate.ass>",
                    field_path="$.output",
                    schema_cmd="python3 scripts/ass_organize.py strip-folds --schema",
                )
            res = strip_folds(args.ass, args.output, encoding=args.encoding, force=args.force)
            agent_io.emit_json(res, compact=args.compact)
            return 0 if res.get("payload_multiset_match") else 2

        return agent_io.emit_error("unknown_command", f"Unknown command: {args.command}")
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        return agent_io.emit_error(
            "organize_error",
            str(exc),
            schema_cmd=f"python3 scripts/ass_organize.py {args.command} --schema",
        )


if __name__ == "__main__":
    sys.exit(main())
