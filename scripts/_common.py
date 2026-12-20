#!/usr/bin/env python3
"""Shared stdlib-only primitives for ass-studio (eliminates cross-layer duplication & circular shims).

Internal helper module — not a standalone CLI entry-point.
Provides:
  - Unified agent_io loader with compact/schema fallback
  - Lazy optional dependency loaders (numpy, cv2, PIL)
  - Canonical ROI, PlayRes, and scene-cuts parsers
  - Atomic JSON/text writers & lightweight file identity helpers
  - ASS timestamp, BGR color, alpha, number formatting, and OKLab conversion
  - Safe libass discovery & ctypes CDLL loader
  - Standardized Hybrid 85/15 `suspect_items` schema & ranking helpers
  - Shared font DB path / style helpers & Colab worker constants
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent

ASS_STUDIO_COLAB_CACHE = "/content/drive/MyDrive/ass_studio_cache/models"

_SEVERITY_RANK = {
    "critical": 4,
    "error": 3,
    "fail": 3,
    "high": 3,
    "warn": 2,
    "warning": 2,
    "medium": 2,
    "info": 1,
    "low": 1,
}

_BOLD_KEYWORDS = ("bold", "heavy", "black", "demi", "semibold", "extrabold", "ultrabold")
_ITALIC_KEYWORDS = ("italic", "oblique", "slant")


# ---------------------------------------------------------------------------
# 1. Unified agent_io loader (single fallback replacing 17+ copies)
# ---------------------------------------------------------------------------
class _AgentIOFallback:
    """Minimal zero-dependency fallback used only if agent_io.py is missing."""

    ENV_VAR = "ASS_STUDIO_COMPACT"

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
    def add_agent_flags(cls, parser, *, recursive: bool = True) -> None:
        def _attach(p) -> None:
            existing = {opt for act in p._actions for opt in act.option_strings}
            if "--schema" not in existing:
                cls.add_schema_arg(p)
            if "--compact" not in existing:
                cls.add_compact_arg(p)
            if recursive:
                for act in p._actions:
                    if isinstance(act, argparse._SubParsersAction):
                        for sp in act.choices.values():
                            _attach(sp)

        _attach(parser)

    @staticmethod
    def is_compact(flag: bool = False) -> bool:
        if flag:
            return True
        return os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")

    @classmethod
    def dump_json(cls, data: Any, *, compact: bool = False, max_items: int = 12, report_path=None, allow_nan: bool = False) -> str:
        use_compact = cls.is_compact(compact)
        payload = data
        if use_compact and report_path is not None and isinstance(payload, dict):
            payload = dict(payload)
            payload["full_report"] = str(Path(report_path).resolve())
        if use_compact:
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=allow_nan)
        return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=allow_nan)

    @classmethod
    def emit_json(cls, data: Any, *, compact: bool = False, max_items: int = 12, report_path=None, allow_nan: bool = False, stream=None) -> str:
        text = cls.dump_json(data, compact=compact, max_items=max_items, report_path=report_path, allow_nan=allow_nan)
        print(text, file=stream or sys.stdout)
        return text

    @classmethod
    def emit_schema(cls, schema_dict: dict[str, Any], *, compact: bool = False, stream=None) -> int:
        cls.emit_json(schema_dict, compact=compact, max_items=100, stream=stream)
        return 0

    @staticmethod
    def emit_error(
        code: str,
        message: str,
        *,
        field_path: str | None = None,
        hint: str | None = None,
        schema_cmd: str | None = None,
        exit_code: int = 2,
        stream=None,
    ) -> int:
        err: dict[str, Any] = {"code": str(code), "message": str(message)}
        if field_path is not None:
            err["field_path"] = field_path
        if hint is not None:
            err["hint"] = hint
        if schema_cmd is not None:
            err["schema_cmd"] = schema_cmd
        print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
        return int(exit_code)

    @classmethod
    def maybe_emit_schema(cls, argv, script_name: str, parser, *, examples: dict[str | None, str] | None = None) -> int | None:
        toks = list(sys.argv[1:] if argv is None else argv)
        if "--schema" not in toks:
            return None
        sub_act = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
        subcmd = None
        rest = list(toks)
        if sub_act and rest and not rest[0].startswith("-") and rest[0] in sub_act.choices:
            subcmd = rest.pop(0)
        unknown = [t for t in rest if t not in ("--schema", "--compact")]
        if unknown:
            print(f"error: unrecognized arguments with --schema: {' '.join(unknown)}", file=sys.stderr)
            return 2
        cmd_label = f"{script_name} {subcmd}".strip() if subcmd else script_name
        payload: dict[str, Any] = {
            "schema": "ass-studio.cli-schema.v1",
            "command": cmd_label,
            "minimal_example": (examples or {}).get(subcmd, f"python3 scripts/{cmd_label} --compact"),
        }
        if sub_act and not subcmd:
            payload["subcommands"] = list(sub_act.choices.keys())
        return cls.emit_schema(payload, compact=cls.is_compact("--compact" in rest))

    @staticmethod
    def parse_play_res(val: str | tuple[int, int] | list[int]) -> tuple[int, int]:
        return parse_play_res(val)

    @staticmethod
    def parse_roi_xywh(val: Any) -> tuple[float, float, float, float]:
        return parse_roi(val)


def load_agent_io():
    """Import sibling `agent_io` cleanly, falling back to `_AgentIOFallback`."""
    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    try:
        import agent_io as _aio
        return _aio
    except ImportError:
        return _AgentIOFallback


# ---------------------------------------------------------------------------
# 2. Lazy optional dependency loaders
# ---------------------------------------------------------------------------
def lazy_numpy(caller: str = "ass-studio"):
    try:
        import numpy as np
        return np
    except ImportError as exc:
        raise RuntimeError(f"{caller} requires numpy in this Python interpreter") from exc


def lazy_cv2(caller: str = "ass-studio"):
    try:
        import cv2
        return cv2
    except ImportError as exc:
        raise RuntimeError(f"{caller} requires opencv-python (cv2) in this Python interpreter") from exc


def lazy_cv2_np(caller: str = "ass-studio"):
    return lazy_cv2(caller), lazy_numpy(caller)


def lazy_pil(caller: str = "ass-studio"):
    try:
        from PIL import Image, ImageDraw, ImageFont
        return Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError(f"{caller} requires Pillow (PIL) in this Python interpreter") from exc


# ---------------------------------------------------------------------------
# 3. Canonical ROI, PlayRes, and Scene Cuts parsers
# ---------------------------------------------------------------------------
def parse_roi(val: Any) -> tuple[float, float, float, float]:
    """Parse canonical `x,y,w,h` string or 4-element sequence into finite positive floats."""
    if isinstance(val, (list, tuple)):
        parts = [float(v) for v in val]
    else:
        try:
            parts = [float(t.strip()) for t in str(val).split(",") if t.strip() != ""]
        except ValueError as exc:
            raise ValueError(f"Invalid --roi {val!r}; expected x,y,w,h") from exc
    if len(parts) != 4:
        raise ValueError(f"Invalid --roi {val!r}; expected x,y,w,h")
    if not all(math.isfinite(p) for p in parts):
        raise ValueError(f"ROI values must be finite: {val!r}")
    x, y, w, h = parts
    if w <= 0 or h <= 0:
        raise ValueError(f"ROI width and height must be positive, got {w}x{h}")
    return (x, y, w, h)


def clamp_roi(roi: tuple[float, float, float, float] | list[float], width: int, height: int) -> tuple[int, int, int, int]:
    """Clamp `(x, y, w, h)` cleanly to `[0..width, 0..height]` with minimum 1x1 size."""
    w_img = max(1, int(width))
    h_img = max(1, int(height))
    x0 = max(0, min(w_img - 1, int(math.floor(float(roi[0])))))
    y0 = max(0, min(h_img - 1, int(math.floor(float(roi[1])))))
    x1 = max(x0 + 1, min(w_img, int(math.ceil(float(roi[0]) + float(roi[2])))))
    y1 = max(y0 + 1, min(h_img, int(math.ceil(float(roi[1]) + float(roi[3])))))
    return (x0, y0, x1 - x0, y1 - y0)


def parse_play_res(val: str | tuple[int, int] | list[int]) -> tuple[int, int]:
    """Parse canonical `WxH` string or 2-element sequence into positive `(w, h)`."""
    if isinstance(val, (tuple, list)) and len(val) == 2:
        w, h = int(val[0]), int(val[1])
    else:
        s = str(val).strip().lower().replace(",", "x")
        parts = s.split("x")
        if len(parts) != 2:
            raise ValueError(f"Invalid resolution {val!r}; expected WxH (e.g. 1920x1080)")
        w, h = int(parts[0].strip()), int(parts[1].strip())
    if w <= 0 or h <= 0:
        raise ValueError(f"Resolution must be positive, got {w}x{h}")
    return (w, h)


def load_cuts_ms(cuts_json: str | Path | None = None, cuts_ms: list[int] | None = None) -> list[int]:
    """Load scene-cut timestamps (ms) from CLI ints and/or JSON (list, `cuts_ms`, or `cuts[].time_ms`)."""
    merged: list[int] = []
    if cuts_ms:
        merged.extend(int(c) for c in cuts_ms)
    if cuts_json:
        raw = json.loads(Path(cuts_json).read_text(encoding="utf-8"))
        if isinstance(raw, list):
            merged.extend(int(round(float(x))) for x in raw)
        elif isinstance(raw, dict):
            if isinstance(raw.get("cuts_ms"), list):
                merged.extend(int(round(float(x))) for x in raw["cuts_ms"])
            elif isinstance(raw.get("cuts"), list):
                for item in raw["cuts"]:
                    if isinstance(item, dict) and "time_ms" in item:
                        merged.append(int(round(float(item["time_ms"]))))
                    elif isinstance(item, (int, float)):
                        merged.append(int(round(float(item))))
    return sorted(set(merged))


# ---------------------------------------------------------------------------
# 4. Atomic writers & file identity
# ---------------------------------------------------------------------------
def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    """Atomically write UTF-8 text via a sibling temporary file and os.replace."""
    dst = Path(path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, dst)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dst


def atomic_json_dump(
    path: str | Path,
    data: Any,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = False,
    separators: tuple[str, str] | None = None,
) -> Path:
    """Atomically serialize JSON to disk."""
    sep = separators if separators is not None else ((",", ":") if indent is None else None)
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent, separators=sep) + "\n"
    return atomic_write_text(path, text, encoding="utf-8")


def file_identity(path: str | Path) -> dict[str, Any]:
    """Return lightweight provenance identity `{path, size, mtime_ns}` for staleness checks."""
    p = Path(path).resolve()
    st = p.stat()
    return {"path": str(p), "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}


# ---------------------------------------------------------------------------
# 5. ASS formatting & OKLab color math
# ---------------------------------------------------------------------------
def fmt_num(val: float, ndigits: int = 2) -> str:
    """Format a float cleanly for ASS tags without `-0` or trailing zeros."""
    v = round(float(val), ndigits)
    if v == 0.0:
        v = 0.0
    s = f"{v:.{ndigits}f}" if ndigits > 0 else str(int(round(v)))
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def format_ass_time(value: float, *, is_ms: bool = True) -> str:
    """Format milliseconds (default) or seconds into ASS `H:MM:SS.cc`."""
    ms = float(value) if is_ms else float(value) * 1000.0
    cs = max(0, int(round(ms / 10.0)))
    total_s, rem_cs = divmod(cs, 100)
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}.{rem_cs:02d}"


def format_ass_bgr(r: int | float, g: int | float, b: int | float) -> str:
    """Format RGB (0..255) into ASS `&HBBGGRR&`."""
    ri = max(0, min(255, int(round(r))))
    gi = max(0, min(255, int(round(g))))
    bi = max(0, min(255, int(round(b))))
    return f"&H{bi:02X}{gi:02X}{ri:02X}&"


def format_ass_alpha(alpha_0_255: int | float) -> str:
    """Format ASS transparency byte (`00`=opaque .. `FF`=transparent) into `&HAA&`."""
    ai = max(0, min(255, int(round(alpha_0_255))))
    return f"&H{ai:02X}&"


def _srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def rgb_to_oklab(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert sRGB (0..255) to Björn Ottosson's OKLab `(L, a, b)`."""
    rl = _srgb_to_linear(r / 255.0)
    gl = _srgb_to_linear(g / 255.0)
    bl = _srgb_to_linear(b / 255.0)
    l_ = math.cbrt(max(0.0, 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl))
    m_ = math.cbrt(max(0.0, 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl))
    s_ = math.cbrt(max(0.0, 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    b_out = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return (L, a, b_out)


def oklab_to_rgb(L: float, a: float, b: float) -> tuple[int, int, int]:
    """Convert OKLab `(L, a, b)` to clamped 8-bit sRGB `(R, G, B)`."""
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l3, m3, s3 = l_ * l_ * l_, m_ * m_ * m_, s_ * s_ * s_
    rl = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    gl = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    bl = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
    return (
        int(round(_linear_to_srgb(rl) * 255.0)),
        int(round(_linear_to_srgb(gl) * 255.0)),
        int(round(_linear_to_srgb(bl) * 255.0)),
    )


# ---------------------------------------------------------------------------
# 6. libass discovery & safe loader
# ---------------------------------------------------------------------------
def find_libass_path() -> str | None:
    """Locate shared `libass` across Linux/macOS/Windows environments."""
    found = ctypes.util.find_library("ass")
    if found:
        return found
    for cand in (
        "libass.so.9",
        "libass.so.5",
        "libass.so",
        "libass.9.dylib",
        "libass.dylib",
        "/usr/lib/x86_64-linux-gnu/libass.so.9",
        "/usr/lib/aarch64-linux-gnu/libass.so.9",
        "/usr/local/lib/libass.so.9",
        "/opt/homebrew/lib/libass.dylib",
    ):
        try:
            ctypes.CDLL(cand)
            return cand
        except OSError:
            continue
    return None


def load_libass_cdll() -> tuple[ctypes.CDLL | None, str | None]:
    """Load libass ctypes.CDLL safely, returning `(cdll, path)` or `(None, None)`."""
    path = find_libass_path()
    if not path:
        return None, None
    try:
        return ctypes.CDLL(path), path
    except OSError:
        return None, None


# ---------------------------------------------------------------------------
# 7. Standardized Hybrid 85/15 `suspect_items` schema & CLI flags
# ---------------------------------------------------------------------------
def make_suspect_item(
    item_id: Any,
    *,
    severity: str = "warn",
    code: str = "suspect",
    score: float = 1.0,
    evidence: dict[str, Any] | str | None = None,
    suggested_action: str | None = None,
    extra: dict[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Create a canonical suspect item shared across all 5 layers.

    Schema: `{id, severity, code, score, evidence, suggested_action}`.
    """
    resolved_code = str(kwargs["reason"]) if (code == "suspect" and kwargs.get("reason")) else str(code)
    item: dict[str, Any] = {
        "id": item_id,
        "severity": str(severity).lower(),
        "code": resolved_code,
        "score": round(float(score), 4),
    }
    if evidence is not None:
        item["evidence"] = evidence
    if suggested_action is not None:
        item["suggested_action"] = str(suggested_action)
    if extra:
        for k, v in extra.items():
            if k not in item:
                item[k] = v
    if kwargs:
        for k, v in kwargs.items():
            if k not in item and v is not None:
                item[k] = v
    return item


def sort_suspect_items(items: list[dict[str, Any]], *, max_items: int | None = None) -> list[dict[str, Any]]:
    """Sort suspect items by severity (descending) then score (descending), optionally truncating."""
    ranked = sorted(
        items,
        key=lambda it: (
            -_SEVERITY_RANK.get(str(it.get("severity", "warn")).lower(), 1),
            -float(it.get("score", 0.0)),
            str(it.get("id", "")),
        ),
    )
    if max_items is not None and max_items > 0:
        return ranked[:max_items]
    return ranked


def add_suspect_flags(parser) -> None:
    """Attach canonical `--only-suspects` and `--max-items` flags to an argparse parser."""
    existing = {opt for act in parser._actions for opt in act.option_strings}
    if "--only-suspects" not in existing:
        parser.add_argument(
            "--only-suspects",
            action="store_true",
            default=False,
            help="Return only flagged suspect_items / warnings (token-saving Hybrid 85/15 mode)",
        )
    if "--max-items" not in existing:
        parser.add_argument(
            "--max-items",
            type=int,
            default=None,
            help="Maximum number of suspect/list items to emit",
        )


# ---------------------------------------------------------------------------
# 8. Font DB path & style classification helpers
# ---------------------------------------------------------------------------
def resolve_font_db_path(explicit: str | Path | None = None) -> Path:
    """Resolve canonical local `font_intel.sqlite` path across env, repo, and XDG locations."""
    if explicit:
        return Path(explicit).expanduser()
    env_db = os.environ.get("ASS_STUDIO_FONT_DB", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    for cand in (
        REPO_ROOT / "data" / "font_intel.sqlite",
        Path.home() / ".local" / "share" / "ass-studio" / "font_intel.sqlite",
        SCRIPTS_DIR / "font_intel.sqlite",
    ):
        if cand.is_file():
            return cand
    return Path.home() / ".local" / "share" / "ass-studio" / "font_intel.sqlite"


def is_bold_subfamily(subfamily: str | None, *, fs_selection: int = 0, mac_style: int = 0) -> bool:
    if bool(fs_selection & 0x0020) or bool(mac_style & 0x01):
        return True
    low = (subfamily or "").lower()
    return any(k in low for k in _BOLD_KEYWORDS)


def is_italic_subfamily(subfamily: str | None, *, fs_selection: int = 0, mac_style: int = 0) -> bool:
    if bool(fs_selection & 0x0001) or bool(mac_style & 0x02):
        return True
    low = (subfamily or "").lower()
    return any(k in low for k in _ITALIC_KEYWORDS)


# ---------------------------------------------------------------------------
# 9. Colab worker safe ASS_WORKER_ARGS resolver
# ---------------------------------------------------------------------------
def resolve_worker_argv(argv: list[str] | None = None) -> list[str]:
    """Resolve worker CLI args safely, preferring ASS_WORKER_ARGS over Colab kernel sys.argv."""
    if argv is not None:
        return list(argv)
    raw = os.environ.get("ASS_WORKER_ARGS", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"WARN: Ignoring malformed ASS_WORKER_ARGS JSON: {exc}\n")
    return list(sys.argv[1:])


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "internal_module",
                    "message": "_common.py is an internal helper module, not a standalone CLI entry-point.",
                    "use_entrypoint": "python3 scripts/studio_pipeline.py --schema --compact",
                },
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        file=sys.stderr,
    )
    raise SystemExit(2)
