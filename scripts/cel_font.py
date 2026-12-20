#!/usr/bin/env python3
"""Standalone TrueType cel-ink wobble font generator (P2.2).

Resamples simple TrueType (`glyf`) glyph contours uniformly by arc length,
applies deterministic seeded 3-harmonic normal perturbation parameterized by
`head.unitsPerEm` and `ref_fontsize` (no hardcoded UPEM divisor), smooths with
a cyclic 3-tap `[0.18, 0.64, 0.18]` kernel, and emits all-off-curve quadratic
B-spline (`qCurveTo`) contours. Optionally strips hinting tables (`prep`,
`cvt `, `fpgm`) and updates `name` table IDs `1, 2, 3, 4, 6, 16, 17`.

CFF/CFF2 OpenType fonts are explicitly rejected with a clear error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys
from typing import Sequence
import unicodedata

_HINT_TABLES = ("prep", "cvt ", "fpgm")
_PS_FORBIDDEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_HARMONIC_WEIGHTS = (0.55, 0.30, 0.15)
_HARMONIC_PERIODS_PX = (28.0, 13.0, 6.0)
_SMOOTH_WEIGHTS = (0.18, 0.64, 0.18)


def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("cel_font requires numpy in this Python interpreter") from exc
    return np


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("cel_font requires opencv-python (cv2) when approx_px > 0") from exc
    return cv2


def _make_polyline_pen(glyph_set, curve_steps: int = 12):
    from fontTools.pens.basePen import BasePen

    class _PolylinePen(BasePen):
        def __init__(self, gset):
            super().__init__(gset)
            self.contours: list[list[tuple[float, float]]] = []
            self._current: list[tuple[float, float]] = []

        def _flush(self) -> None:
            if len(self._current) >= 3:
                self.contours.append(self._current)
            self._current = []

        def _moveTo(self, pt) -> None:
            self._flush()
            self._current.append((float(pt[0]), float(pt[1])))

        def _lineTo(self, pt) -> None:
            if not self._current:
                self._current.append((float(pt[0]), float(pt[1])))
                return
            self._current.append((float(pt[0]), float(pt[1])))

        def _qCurveToOne(self, pt1, pt2) -> None:
            if not self._current:
                self._current.append((float(pt2[0]), float(pt2[1])))
                return
            x0, y0 = self._current[-1]
            x1, y1 = float(pt1[0]), float(pt1[1])
            x2, y2 = float(pt2[0]), float(pt2[1])
            for k in range(1, curve_steps + 1):
                t = k / curve_steps
                mt = 1.0 - t
                x = mt * mt * x0 + 2.0 * mt * t * x1 + t * t * x2
                y = mt * mt * y0 + 2.0 * mt * t * y1 + t * t * y2
                self._current.append((x, y))

        def _curveToOne(self, pt1, pt2, pt3) -> None:
            if not self._current:
                self._current.append((float(pt3[0]), float(pt3[1])))
                return
            x0, y0 = self._current[-1]
            x1, y1 = float(pt1[0]), float(pt1[1])
            x2, y2 = float(pt2[0]), float(pt2[1])
            x3, y3 = float(pt3[0]), float(pt3[1])
            for k in range(1, curve_steps + 1):
                t = k / curve_steps
                mt = 1.0 - t
                mt2 = mt * mt
                t2 = t * t
                x = mt2 * mt * x0 + 3.0 * mt2 * t * x1 + 3.0 * mt * t2 * x2 + t2 * t * x3
                y = mt2 * mt * y0 + 3.0 * mt2 * t * y1 + 3.0 * mt * t2 * y2 + t2 * t * y3
                self._current.append((x, y))

        def _closePath(self) -> None:
            self._flush()

        def _endPath(self) -> None:
            self._flush()

    return _PolylinePen(glyph_set)


def _deterministic_phases(seed: int, glyph_name: str, contour_idx: int) -> tuple[float, float, float]:
    """Derive 3 reproducible phases in [0, 2*pi) independent of PYTHONHASHSEED."""
    digest = hashlib.sha256(f"{seed}:{glyph_name}:{contour_idx}".encode("utf-8")).digest()
    u0, u1, u2 = struct.unpack_from(">QQQ", digest, 0)
    scale = (2.0 * math.pi) / float(1 << 64)
    return (u0 * scale, u1 * scale, u2 * scale)


def _resample_closed_contour(pts, step_units: float, min_points: int = 4):
    """Resample a closed polyline uniformly by arc length."""
    np = _numpy()
    arr = np.asarray(pts, dtype=np.float64)
    if arr.shape[0] < 3:
        return arr

    # Remove consecutive duplicate vertices.
    diffs = np.diff(arr, axis=0)
    seg_lens = np.hypot(diffs[:, 0], diffs[:, 1])
    keep = np.concatenate(([True], seg_lens > 1e-6))
    arr = arr[keep]
    while arr.shape[0] >= 2 and math.hypot(*(arr[-1] - arr[0])) <= 1e-6:
        arr = arr[:-1]
    if arr.shape[0] < 3:
        return arr

    closed = np.vstack([arr, arr[0:1]])
    c_diffs = np.diff(closed, axis=0)
    c_lens = np.hypot(c_diffs[:, 0], c_diffs[:, 1])
    cum = np.concatenate(([0.0], np.cumsum(c_lens)))
    perimeter = float(cum[-1])
    if perimeter <= 1e-6:
        return arr

    count = max(int(min_points), int(round(perimeter / max(float(step_units), 1e-6))))
    targets = np.linspace(0.0, perimeter, count, endpoint=False)
    xs = np.interp(targets, cum, closed[:, 0])
    ys = np.interp(targets, cum, closed[:, 1])
    return np.column_stack([xs, ys])


def _perturb_and_smooth_contour(
    pts,
    wobble_units: float,
    step_units: float,
    units_per_px: float,
    seed: int,
    glyph_name: str,
    contour_idx: int,
    approx_units: float = 0.0,
) -> list[tuple[int, int]]:
    """Resample, perturb along vertex normals (3-harmonic), smooth, and quantize."""
    np = _numpy()
    resampled = _resample_closed_contour(pts, step_units=step_units, min_points=4)
    if resampled.shape[0] < 3:
        return [(int(round(p[0])), int(round(p[1]))) for p in resampled]

    # Compute arc-length parameter u in [0, 1) for periodic integer harmonics.
    nxt = np.roll(resampled, -1, axis=0)
    prv = np.roll(resampled, 1, axis=0)
    seg_lens = np.hypot(nxt[:, 0] - resampled[:, 0], nxt[:, 1] - resampled[:, 1])
    perimeter = float(seg_lens.sum())
    if perimeter <= 1e-6:
        return [(int(round(p[0])), int(round(p[1]))) for p in resampled]

    u = np.concatenate(([0.0], np.cumsum(seg_lens[:-1]))) / perimeter
    perim_px = perimeter / max(float(units_per_px), 1e-6)

    # Integer harmonic counts preserve seamless closure at index 0.
    f1 = max(2, int(round(perim_px / _HARMONIC_PERIODS_PX[0])))
    f2 = max(f1 + 1, int(round(perim_px / _HARMONIC_PERIODS_PX[1])))
    f3 = max(f2 + 1, int(round(perim_px / _HARMONIC_PERIODS_PX[2])))
    phi1, phi2, phi3 = _deterministic_phases(seed, glyph_name, contour_idx)

    # Attenuate wobble on tiny contours (e.g. periods/dots) to avoid self-inversion.
    amp_scale = min(1.0, perim_px / 8.0)
    amp = float(wobble_units) * amp_scale

    if amp > 0.0:
        tangents = nxt - prv
        t_norm = np.hypot(tangents[:, 0], tangents[:, 1])
        safe = t_norm > 1e-9
        normals = np.zeros_like(resampled)
        normals[safe, 0] = -tangents[safe, 1] / t_norm[safe]
        normals[safe, 1] = tangents[safe, 0] / t_norm[safe]

        wave = (
            _HARMONIC_WEIGHTS[0] * np.sin(2.0 * math.pi * f1 * u + phi1)
            + _HARMONIC_WEIGHTS[1] * np.sin(2.0 * math.pi * f2 * u + phi2)
            + _HARMONIC_WEIGHTS[2] * np.sin(2.0 * math.pi * f3 * u + phi3)
        )
        perturbed = resampled + (amp * wave)[:, None] * normals
    else:
        perturbed = resampled.copy()

    # Cyclic 3-tap [0.18, 0.64, 0.18] smoothing.
    w_prev, w_curr, w_next = _SMOOTH_WEIGHTS
    smoothed = (
        w_prev * np.roll(perturbed, 1, axis=0)
        + w_curr * perturbed
        + w_next * np.roll(perturbed, -1, axis=0)
    )

    if approx_units > 0.0 and smoothed.shape[0] > 4:
        cv2 = _cv2()
        cnt = smoothed.astype(np.float32).reshape(-1, 1, 2)
        approx = cv2.approxPolyDP(cnt, float(approx_units), True)
        if approx.shape[0] >= 3:
            smoothed = approx.reshape(-1, 2).astype(np.float64)

    rounded = np.rint(smoothed).astype(int)
    out: list[tuple[int, int]] = []
    for x, y in rounded.tolist():
        if not out or (x, y) != out[-1]:
            out.append((x, y))
    while len(out) >= 2 and out[-1] == out[0]:
        out.pop()
    return out


def _sanitize_ps_name(text: str) -> str:
    ascii_text = text.encode("ascii", errors="ignore").decode("ascii")
    cleaned = _PS_FORBIDDEN_RE.sub("", ascii_text)
    return cleaned or "CelFont"


def _read_name_pref(name_table, name_id: int, default: str = "") -> str:
    """Read a nameID preferring Windows Unicode BMP (3, 1) then Mac Roman (1, 0)."""
    for pid, eid in ((3, 1), (3, 10), (1, 0), (0, 3)):
        for rec in name_table.names:
            if rec.nameID == name_id and rec.platformID == pid and rec.platEncID == eid:
                try:
                    val = rec.toUnicode().strip()
                    if val:
                        return val
                except Exception:
                    continue
    for rec in name_table.names:
        if rec.nameID == name_id:
            try:
                val = rec.toUnicode().strip()
                if val:
                    return val
            except Exception:
                continue
    return default


def _update_name_table(tt, family_suffix: str, seed: int) -> dict[int, str]:
    """Update name table IDs 1, 2, 3, 4, 6, 16, 17 across existing platforms + Win US."""
    if "name" not in tt:
        return {}
    name_table = tt["name"]
    orig_1 = _read_name_pref(name_table, 1, "Untitled")
    orig_2 = _read_name_pref(name_table, 2, "Regular")
    orig_16 = _read_name_pref(name_table, 16, orig_1)
    orig_17 = _read_name_pref(name_table, 17, orig_2)

    new_1 = f"{orig_1}{family_suffix}" if family_suffix and not orig_1.endswith(family_suffix) else orig_1
    new_2 = orig_2
    new_4 = f"{new_1} {new_2}".strip()
    new_3 = f"{new_4};cel-seed{int(seed)}"
    new_6 = f"{_sanitize_ps_name(new_1)}-{_sanitize_ps_name(new_2)}"[:63]
    new_16 = f"{orig_16}{family_suffix}" if family_suffix and not orig_16.endswith(family_suffix) else orig_16
    new_17 = orig_17

    # Collect existing (platformID, platEncID, langID) tuples to preserve coverage.
    targets: set[tuple[int, int, int]] = set()
    for rec in name_table.names:
        if rec.nameID in (1, 2, 3, 4, 6, 16, 17):
            targets.add((rec.platformID, rec.platEncID, rec.langID))
    # Always guarantee Windows English-US (3, 1, 0x0409) for libass/fontconfig.
    targets.add((3, 1, 0x0409))

    updates = {
        1: new_1,
        2: new_2,
        3: new_3,
        4: new_4,
        6: new_6,
        16: new_16,
        17: new_17,
    }
    for pid, eid, lid in sorted(targets):
        for nid, value in updates.items():
            name_table.setName(value, nid, pid, eid, lid)
            rec = name_table.getName(nid, pid, eid, lid)
            if rec is not None:
                try:
                    rec.toBytes()
                except UnicodeEncodeError:
                    # Legacy single-byte encodings (e.g. Mac Roman 1/0) cannot hold full Unicode.
                    folded = (
                        unicodedata.normalize("NFKD", value)
                        .encode("ascii", errors="ignore")
                        .decode("ascii")
                        .strip()
                    )
                    name_table.setName(folded or "Cel", nid, pid, eid, lid)

    return updates


def generate_cel_font(
    input_path: str | Path,
    output_path: str | Path,
    wobble_px: float = 0.45,
    step_px: float = 2.0,
    ref_fontsize: float = 120.0,
    family_suffix: str = " Cel",
    seed: int = 42,
    strip_hinting: bool = False,
    approx_px: float = 0.0,
) -> dict:
    """Generate a perturbed TrueType cel-ink wobble font from `input_path`."""
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTFont

    if wobble_px < 0.0:
        raise ValueError(f"wobble_px must be >= 0, got {wobble_px!r}")
    if step_px <= 0.0:
        raise ValueError(f"step_px must be > 0, got {step_px!r}")
    if ref_fontsize <= 0.0:
        raise ValueError(f"ref_fontsize must be > 0, got {ref_fontsize!r}")
    if approx_px < 0.0:
        raise ValueError(f"approx_px must be >= 0, got {approx_px!r}")

    in_path = Path(input_path)
    out_path = Path(output_path)
    if not in_path.is_file():
        raise ValueError(f"Input font not found: {in_path}")

    tt = TTFont(str(in_path))
    try:
        if "glyf" not in tt:
            raise ValueError(
                "Unsupported font format: expected TrueType 'glyf' table "
                "(CFF/CFF2 OpenType outlines are not supported)."
            )
        upem = float(tt["head"].unitsPerEm)
        if upem <= 0.0:
            raise ValueError(f"Invalid head.unitsPerEm: {upem}")

        units_per_px = upem / float(ref_fontsize)
        wobble_units = float(wobble_px) * units_per_px
        step_units = float(step_px) * units_per_px
        approx_units = float(approx_px) * units_per_px

        glyf = tt["glyf"]
        glyph_set = tt.getGlyphSet()
        perturbed_count = 0
        skipped_composite = 0
        skipped_empty = 0

        for glyph_name in tt.getGlyphOrder():
            glyph = glyf[glyph_name]
            if glyph.isComposite():
                skipped_composite += 1
                continue
            if glyph.numberOfContours <= 0:
                skipped_empty += 1
                continue

            poly_pen = _make_polyline_pen(glyph_set)
            glyph_set[glyph_name].draw(poly_pen)
            if not poly_pen.contours:
                skipped_empty += 1
                continue

            tt_pen = TTGlyphPen(glyph_set)
            wrote_any = False
            for c_idx, contour in enumerate(poly_pen.contours):
                clean = _perturb_and_smooth_contour(
                    contour,
                    wobble_units=wobble_units,
                    step_units=step_units,
                    units_per_px=units_per_px,
                    seed=int(seed),
                    glyph_name=glyph_name,
                    contour_idx=c_idx,
                    approx_units=approx_units,
                )
                if len(clean) < 3:
                    continue
                # TrueType closed all-off-curve quadratic B-spline contour.
                tt_pen.qCurveTo(*clean, None)
                tt_pen.closePath()
                wrote_any = True

            if wrote_any:
                new_glyph = tt_pen.glyph()
                new_glyph.recalcBounds(glyf)
                glyf[glyph_name] = new_glyph
                perturbed_count += 1
            else:
                skipped_empty += 1

        stripped_tables: list[str] = []
        if strip_hinting:
            for tag in _HINT_TABLES:
                if tag in tt:
                    del tt[tag]
                    stripped_tables.append(tag)

        name_updates = _update_name_table(tt, family_suffix=family_suffix, seed=int(seed))

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tt.save(str(out_path))

        return {
            "schema": "ass-studio.cel-font.v1",
            "input": str(in_path),
            "output": str(out_path),
            "units_per_em": int(upem),
            "ref_fontsize": float(ref_fontsize),
            "units_per_px": float(units_per_px),
            "wobble_px": float(wobble_px),
            "wobble_units": float(wobble_units),
            "step_px": float(step_px),
            "step_units": float(step_units),
            "seed": int(seed),
            "glyphs_perturbed": perturbed_count,
            "glyphs_composite_skipped": skipped_composite,
            "glyphs_empty_skipped": skipped_empty,
            "stripped_tables": stripped_tables,
            "names": {str(k): v for k, v in name_updates.items()},
        }
    finally:
        tt.close()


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

            @staticmethod
            def maybe_emit_schema(argv, script_name, p, *, examples=None):
                toks = list(sys.argv[1:] if argv is None else argv)
                if "--schema" not in toks:
                    return None
                unknown = [t for t in toks if t not in ("--schema", "--compact")]
                if unknown:
                    print(f"error: unrecognized arguments with --schema: {' '.join(unknown)}", file=sys.stderr)
                    return 2
                payload = {
                    "schema": "ass-studio.cli-schema.v1",
                    "command": script_name,
                    "required_args": ["input_ttf", "--out"],
                    "optional_flags": ["--wobble-px", "--step-px", "--ref-fontsize", "--family-suffix", "--seed", "--approx-px", "--strip-hinting", "--schema", "--compact"],
                    "minimal_example": (examples or {}).get(None, f"python3 scripts/{script_name} orig.ttf --out orig_cel.ttf --compact"),
                }
                sep = (",", ":") if "--compact" in toks else None
                print(json.dumps(payload, ensure_ascii=False, indent=None if sep else 2, separators=sep))
                return 0

            @staticmethod
            def is_compact(flag=False):
                return bool(flag)

            @staticmethod
            def emit_json(data, *, compact=False, **_kw):
                sep = (",", ":") if compact else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep))

        return _Fallback()


def main(argv: Sequence[str] | None = None) -> int:
    aio = _load_agent_io()
    parser = argparse.ArgumentParser(
        description="Standalone TrueType cel-ink wobble font generator (P2.2)."
    )
    parser.add_argument("input_ttf", help="Path to source TrueType (.ttf) font")
    parser.add_argument("--out", required=True, help="Path to output TrueType (.ttf) font")
    parser.add_argument("--wobble-px", type=float, default=0.45, help="Wobble amplitude in px at ref fontsize")
    parser.add_argument("--step-px", type=float, default=2.0, help="Contour resample spacing in px at ref fontsize")
    parser.add_argument("--ref-fontsize", type=float, default=120.0, help="Reference font size in px for UPEM scaling")
    parser.add_argument("--family-suffix", default=" Cel", help='Suffix appended to family name (default: " Cel")')
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument("--approx-px", type=float, default=0.0, help="Optional approxPolyDP simplification in px")
    parser.add_argument(
        "--strip-hinting",
        action="store_true",
        help="Remove TrueType hinting tables (prep, 'cvt ', fpgm)",
    )
    aio.add_agent_flags(parser)

    schema_rc = aio.maybe_emit_schema(
        argv,
        "cel_font.py",
        parser,
        examples={None: "python3 scripts/cel_font.py orig.ttf --out orig_cel.ttf --wobble-px 0.8 --step-px 4 --compact"},
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(argv)

    try:
        report = generate_cel_font(
            input_path=args.input_ttf,
            output_path=args.out,
            wobble_px=args.wobble_px,
            step_px=args.step_px,
            ref_fontsize=args.ref_fontsize,
            family_suffix=args.family_suffix,
            seed=args.seed,
            strip_hinting=args.strip_hinting,
            approx_px=args.approx_px,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if aio.is_compact(args.compact):
        aio.emit_json(report, compact=True)
    else:
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
