#!/usr/bin/env python3
"""Shared stdlib ASS core primitives for ass-studio (Single Source of Truth).

Zero external dependencies. Centralizes:
- ASS timestamp parsing/formatting & FBF centisecond midpoint snapping
- Micro-value fansub tag protection (\\ko0, \\k0, \\shad0.0001, \\bord0.0001)
- ASS &HBBGGRR& <-> RGB color conversion
- BOM/encoding detection & header-free paste-snippet extraction
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, Sequence

ASS_TIME_RE = re.compile(r"^(\d+):([0-5]\d):([0-5]\d)\.(\d{2})$")
PROTECTED_MICRO_TAG_RE = re.compile(r"\\(?:shad0\.0*1|bord0\.0*1|ko0|k0)(?![\d.])")


def parse_ass_time_ms(value: str) -> int:
    """Parse H:MM:SS.cc into integer milliseconds."""
    m = ASS_TIME_RE.fullmatch(str(value).strip())
    if not m:
        raise ValueError(f"Invalid ASS timestamp: {value!r}")
    h, minute, sec, cs = map(int, m.groups())
    return (h * 3600 + minute * 60 + sec) * 1000 + cs * 10


def format_ass_time_ms(ms: int) -> str:
    """Format integer milliseconds (rounded to nearest centisecond) as H:MM:SS.cc."""
    cs_total = max(0, int(round(ms / 10.0)))
    cs = cs_total % 100
    sec_total = cs_total // 100
    sec = sec_total % 60
    min_total = sec_total // 60
    minute = min_total % 60
    hour = min_total // 60
    return f"{hour}:{minute:02d}:{sec:02d}.{cs:02d}"


def snap_fbf_midpoint_boundaries(
    pts_ms: Sequence[float],
    *,
    fallback_frame_ms: float = 1000.0 / (24000.0 / 1001.0),
) -> list[tuple[int, int]]:
    """Compute centisecond FBF (start_ms, end_ms) windows via midpoint snapping.

    Places every internal boundary T[k] at round(((pts[k-1] + pts[k]) / 2) / 10) * 10
    and asserts T[k] <= pts[k] < T[k+1] for every frame so no 1-frame flash leaks occur.
    """
    pts = [float(p) for p in pts_ms]
    if not pts:
        return []
    for i in range(1, len(pts)):
        if pts[i] <= pts[i - 1]:
            raise ValueError(f"PTS must be strictly increasing (index {i}: {pts[i]} <= {pts[i - 1]})")

    if len(pts) == 1:
        dt = float(fallback_frame_ms)
    else:
        dt = pts[1] - pts[0]
    first_t = int(round((pts[0] - dt / 2.0) / 10.0)) * 10
    first_t = max(0, first_t)
    if first_t > pts[0]:
        first_t = int(pts[0] // 10) * 10

    boundaries = [first_t]
    for k in range(1, len(pts)):
        mid_cs = int(round(((pts[k - 1] + pts[k]) / 2.0) / 10.0)) * 10
        if mid_cs <= pts[k - 1]:
            mid_cs += 10
        if mid_cs > pts[k]:
            mid_cs -= 10
        boundaries.append(mid_cs)

    last_dt = (pts[-1] - pts[-2]) if len(pts) >= 2 else float(fallback_frame_ms)
    last_t = int(round((pts[-1] + last_dt / 2.0) / 10.0)) * 10
    if last_t <= pts[-1]:
        last_t = (int(pts[-1] // 10) + 1) * 10
    boundaries.append(last_t)

    windows: list[tuple[int, int]] = []
    for k, p in enumerate(pts):
        t0, t1 = boundaries[k], boundaries[k + 1]
        if not (t0 <= p < t1):
            raise ValueError(
                f"Centisecond midpoint invariant failed at frame {k}: T[{k}]={t0}, pts={p}, T[{k + 1}]={t1}"
            )
        windows.append((t0, t1))
    return windows


def verify_fbf_midpoint_windows(
    windows_ms: Sequence[tuple[int, int]],
    pts_ms: Sequence[float],
) -> list[dict[str, Any]]:
    """Verify each (start_ms, end_ms) FBF window contains its target PTS without overlap or leak."""
    violations: list[dict[str, Any]] = []
    pts = [float(p) for p in pts_ms]
    for idx, (st_ms, en_ms) in enumerate(windows_ms):
        if idx > 0:
            prev_en = windows_ms[idx - 1][1]
            if prev_en > st_ms:
                violations.append({"index": idx, "code": "overlap", "prev_end_ms": prev_en, "start_ms": st_ms})
            elif 0 < (st_ms - prev_en) <= 20:
                violations.append({"index": idx, "code": "micro_gap", "prev_end_ms": prev_en, "start_ms": st_ms})
        if idx < len(pts):
            p = pts[idx]
            if not (st_ms <= p < en_ms):
                violations.append({
                    "index": idx,
                    "code": "midpoint_invariant_violation",
                    "start_ms": st_ms,
                    "end_ms": en_ms,
                    "pts_ms": round(p, 3),
                })
    return violations


def has_protected_micro_tags(text: str) -> bool:
    """Return True if text contains fansub micro-value tags (\\ko0, \\k0, \\shad0.0001, \\bord0.0001)."""
    return bool(PROTECTED_MICRO_TAG_RE.search(text))


def extract_leading_override_tags(text: str) -> str:
    """Concatenate all leading `{...}` override tag blocks from an ASS event Text field."""
    blocks: list[str] = []
    s = str(text).lstrip()
    while s.startswith("{"):
        end = s.find("}")
        if end < 0:
            break
        blocks.append(s[1:end])
        s = s[end + 1:]
    return "".join(blocks)


def parse_ass_bbggrr(color_str: str) -> tuple[int, int, int]:
    """Parse ASS `&HBBGGRR&` (or `HBBGGRR` / `BBGGRR`) into `(R, G, B)` tuple."""
    s = str(color_str).strip().lstrip("&").rstrip("&")
    if s.upper().startswith("H"):
        s = s[1:]
    if len(s) != 6:
        raise ValueError(f"Expected 6-hex ASS &HBBGGRR& color, got {color_str!r}")
    b = int(s[0:2], 16)
    g = int(s[2:4], 16)
    r = int(s[4:6], 16)
    return (r, g, b)


def rgb_to_ass_bbggrr(r: int | float, g: int | float, b: int | float) -> str:
    """Format `(R, G, B)` integers/floats (0..255) into canonical ASS `&HBBGGRR&`."""
    ri = max(0, min(255, int(round(r))))
    gi = max(0, min(255, int(round(g))))
    bi = max(0, min(255, int(round(b))))
    return f"&H{bi:02X}{gi:02X}{ri:02X}&"


def detect_bom_and_encoding(data: bytes, fallback: str = "utf-8") -> tuple[bytes, str]:
    """Detect UTF-8/UTF-16 BOM prefix and codec name."""
    for bom, codec in (
        (b"\xef\xbb\xbf", "utf-8"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
    ):
        if data.startswith(bom):
            return bom, codec
    return b"", fallback


def extract_paste_snippet_lines(ass_text: str) -> list[str]:
    """Extract clean header-free Dialogue:/Comment: event lines ready to paste into Aegisub."""
    out: list[str] = []
    for raw in ass_text.splitlines():
        s = raw.strip()
        if s.startswith("Dialogue:") or s.startswith("Comment:"):
            out.append(raw.rstrip("\r\n"))
    return out


if __name__ == "__main__":
    print(json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "ass_core.py is an internal shared core module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/studio_pipeline.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)
    raise SystemExit(2)
