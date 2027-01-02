#!/usr/bin/env python3
"""Local font packaging for ass-studio: ASS-aware Vietnamese font subsetting & ASS2TTF shape compiler.

- subset_fonts_for_ass: Scans ASS styles and inline \\fn/\\r/\\p runs, collects exact used
  Unicode codepoints (preserving NFC & NFD Vietnamese combining marks + OpenType GPOS/GSUB/mark),
  and subsets matching fonts via fontTools.subset (zero new mandatory dependencies).
- compile_ass_shapes_to_ttf: Compiles reusable ASS \\p1 vector drawings into a compact
  TrueType (.ttf) font (PhosCity ASS2TTF optimization) so libass rasterizes them via native
  glyph caching instead of reparsing thousands of drawing commands per frame.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import sys
import unicodedata

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

try:
    from ass_tools import Document
except ImportError:
    Document = None  # type: ignore[assignment]

_BLOCK_RE = re.compile(r'\{([^}]*)\}')
_FN_RE = re.compile(r'\\fn([^\\}]*)')
_RESET_RE = re.compile(r'\\r([^\\}]*)')
_P_RE = re.compile(r'\\p(\d+)')
_DRAW_TOK_RE = re.compile(r'[mnlbspc]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?')


def collect_ass_font_chars(doc):
    """Return {font_family: set_of_chars} actually rendered in Dialogue events of doc."""
    style_fonts = {}
    for sname, sdict in doc.styles.items():
        fn = (sdict.get('Fontname') or '').strip()
        if fn:
            style_fonts[sname.strip()] = fn

    chars_by_font = defaultdict(set)
    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        base_style = (row.get('Style') or '').strip()
        base_font = style_fonts.get(base_style, '')
        cur_font = base_font
        drawing_mode = 0
        text = row.get('Text', '')

        pos = 0
        for m in _BLOCK_RE.finditer(text):
            plain = text[pos:m.start()]
            if plain and drawing_mode == 0 and cur_font:
                cleaned = re.sub(r'\\[Nn]', '', plain).replace('\\h', ' ')
                for ch in cleaned:
                    chars_by_font[cur_font].add(ch)
                    for dec in unicodedata.normalize('NFD', ch):
                        chars_by_font[cur_font].add(dec)
            pos = m.end()
            blk = m.group(1)
            for rm in _RESET_RE.finditer(blk):
                rname = rm.group(1).strip()
                cur_font = style_fonts.get(rname, base_font) if rname else base_font
            for fm in _FN_RE.finditer(blk):
                fname = fm.group(1).strip()
                cur_font = fname if fname else base_font
            p_hits = _P_RE.findall(blk)
            if p_hits:
                drawing_mode = int(p_hits[-1])

        tail = text[pos:]
        if tail and drawing_mode == 0 and cur_font:
            cleaned = re.sub(r'\\[Nn]', '', tail).replace('\\h', ' ')
            for ch in cleaned:
                chars_by_font[cur_font].add(ch)
                for dec in unicodedata.normalize('NFD', ch):
                    chars_by_font[cur_font].add(dec)

    return {k: sorted(v) for k, v in sorted(chars_by_font.items()) if v}


def _index_font_files(font_dirs):
    """Map normalized family name -> list of font Paths using fontTools."""
    try:
        from fontTools.ttLib import TTFont
    except ImportError as exc:
        raise ValueError('font-subset requires fontTools in this Python interpreter') from exc

    index = defaultdict(list)
    seen = set()
    for d in font_dirs:
        p = Path(d).resolve()
        if not p.is_dir():
            raise ValueError(f'Font directory does not exist: {d}')
        for fp in sorted(p.rglob('*')):
            if not fp.is_file() or fp.suffix.casefold() not in ('.ttf', '.otf'):
                continue
            if str(fp) in seen:
                continue
            seen.add(str(fp))
            try:
                with TTFont(str(fp), lazy=True) as tt:
                    names = set()
                    if 'name' in tt:
                        for rec in tt['name'].names:
                            if rec.nameID in (1, 4, 16):
                                try:
                                    val = rec.toUnicode().strip()
                                except Exception:
                                    continue
                                if val:
                                    names.add(val.casefold())
                    for nm in names:
                        index[nm].append(fp)
            except Exception:
                continue
    return index


def _rename_font_family(tt, new_family):
    if 'name' not in tt:
        return
    ps_safe = re.sub(r'[^A-Za-z0-9._-]+', '', new_family)[:63] or 'SubsetFont'
    for rec in tt['name'].names:
        if rec.nameID in (1, 16):
            rec.string = new_family
        elif rec.nameID == 4:
            rec.string = new_family
        elif rec.nameID == 6:
            rec.string = ps_safe


def _sanitize_filename_prefix(prefix):
    if prefix is None:
        return None
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', str(prefix)).strip('._-')
    if not cleaned:
        raise ValueError(f'Invalid rename_prefix {prefix!r}: must contain alphanumeric characters')
    return cleaned


def subset_fonts_for_ass(ass_path, font_dirs, out_dir, rename_prefix=None, encoding=None, compact=False):
    """Subset fonts referenced by an ASS file while preserving OpenType layout/mark features and libass invariants."""
    try:
        from fontTools import subset as ft_subset
        from fontTools.ttLib import TTFont
    except ImportError as exc:
        raise ValueError('font-subset requires fontTools in this Python interpreter') from exc

    safe_prefix = _sanitize_filename_prefix(rename_prefix)
    doc = Document.read(ass_path, encoding)
    chars_by_font = collect_ass_font_chars(doc)
    index = _index_font_files(font_dirs)
    dest_dir = Path(out_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    subsetted = []
    missing = []
    used_out_names = set()
    for family, chars in chars_by_font.items():
        candidates = index.get(family.casefold(), [])
        if not candidates:
            missing.append({'family': family, 'unique_chars': len(chars)})
            continue
        # Keep ASCII metric-reference glyphs ('O0 ') so libass/FreeType computes exact cap-height & baseline.
        codepoints = sorted({ord(c) for c in chars} | {0x20, 0x30, 0x4F})
        for src_font in candidates:
            base_name = f'{safe_prefix}_{src_font.name}' if safe_prefix else src_font.name
            out_name = base_name
            dup_idx = 2
            while out_name.casefold() in used_out_names:
                stem = Path(base_name).stem
                suffix = Path(base_name).suffix
                out_name = f'{stem}_{dup_idx}{suffix}'
                dup_idx += 1
            used_out_names.add(out_name.casefold())
            out_path = (dest_dir / out_name).resolve()
            if not out_path.is_relative_to(dest_dir):
                raise ValueError(f'Refusing to write subset font outside output directory: {out_path}')
            orig_bytes = src_font.stat().st_size
            options = ft_subset.Options()
            if compact:
                options.layout_features = ['kern', 'mark', 'mkmk', 'liga', 'calt', 'ccmp', 'locl']
                options.glyph_names = False
                options.name_IDs = [1, 2, 4, 6, 16, 17]
                options.name_legacy = True
            else:
                options.layout_features = ['*']
                options.glyph_names = True
                options.name_IDs = ['*']
            # name_languages=['*'] prevents libass "Error getting metadata for embedded font" on [Fonts] extraction.
            options.name_languages = ['*']
            # hinting=True is mandatory for bit-exact libass rasterization on hinted TTF fonts.
            options.hinting = True
            options.desubroutinize = False
            with TTFont(str(src_font)) as tt:
                # Strip legacy bitmap-metric tables that trigger fontTools.subset IndexError on some VI fonts.
                for bad_tbl in ('hdmx', 'LTSH', 'VDMX'):
                    if bad_tbl in tt:
                        del tt[bad_tbl]
                subsetter = ft_subset.Subsetter(options=options)
                subsetter.populate(unicodes=codepoints)
                subsetter.subset(tt)
                if safe_prefix:
                    _rename_font_family(tt, f'{safe_prefix} {family}')
                tt.save(str(out_path))
            new_bytes = out_path.stat().st_size
            subsetted.append({
                'family': family,
                'source': str(src_font),
                'output': str(out_path),
                'unique_chars': len(chars),
                'bytes_before': orig_bytes,
                'bytes_after': new_bytes,
                'reduction_pct': round(100.0 * (1.0 - new_bytes / orig_bytes), 2) if orig_bytes else 0.0,
            })

    return {
        'schema': 'ass-studio.font-subset.v1',
        'ass': str(Path(ass_path).resolve()),
        'out_dir': str(dest_dir),
        'families_used': len(chars_by_font),
        'subsetted_count': len(subsetted),
        'missing_families': missing,
        'subsetted': subsetted,
        'license_notice': 'Verify each source font EULA permits subsetting/redistribution before muxing or publishing.',
    }


def parse_ass_drawing_contours(drawing_str):
    """Parse an ASS \\p1 drawing string into contours of ('L', (x,y)) / ('C', p1, p2, p3) commands."""
    tokens = _DRAW_TOK_RE.findall(drawing_str or '')
    contours = []
    current = None
    cmd = None
    nums = []

    def _flush_cmd():
        nonlocal current, nums
        if cmd is None or not nums:
            return
        if cmd in ('m', 'n'):
            if len(nums) >= 2:
                if current and len(current['ops']) >= 1:
                    contours.append(current)
                current = {'start': (nums[0], nums[1]), 'ops': []}
                # Additional coordinate pairs after m act as implicit lineto
                for k in range(2, len(nums) - 1, 2):
                    current['ops'].append(('L', (nums[k], nums[k + 1])))
        elif cmd == 'l' and current is not None:
            for k in range(0, len(nums) - 1, 2):
                current['ops'].append(('L', (nums[k], nums[k + 1])))
        elif cmd == 'b' and current is not None:
            for k in range(0, len(nums) - 5, 6):
                current['ops'].append((
                    'C',
                    (nums[k], nums[k + 1]),
                    (nums[k + 2], nums[k + 3]),
                    (nums[k + 4], nums[k + 5]),
                ))
        nums = []

    for tok in tokens:
        low = tok.lower()
        if low in ('m', 'n', 'l', 'b', 's', 'p', 'c'):
            _flush_cmd()
            cmd = low
        else:
            nums.append(float(tok))
    _flush_cmd()
    if current and len(current['ops']) >= 1:
        contours.append(current)
    return contours


def _cubic_to_polyline(p0, p1, p2, p3, steps=8):
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt ** 3) * p0[0] + 3 * (mt ** 2) * t * p1[0] + 3 * mt * (t ** 2) * p2[0] + (t ** 3) * p3[0]
        y = (mt ** 3) * p0[1] + 3 * (mt ** 2) * t * p1[1] + 3 * mt * (t ** 2) * p2[1] + (t ** 3) * p3[1]
        pts.append((x, y))
    return pts


def _drawing_bounds(contours):
    xs, ys = [], []
    for c in contours:
        xs.append(c['start'][0]); ys.append(c['start'][1])
        for op in c['ops']:
            if op[0] == 'L':
                xs.append(op[1][0]); ys.append(op[1][1])
            elif op[0] == 'C':
                for pt in op[1:]:
                    xs.append(pt[0]); ys.append(pt[1])
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def compile_ass_shapes_to_ttf(
    shapes_input,
    out_ttf,
    family_name,
    upem=4096,
    curve_steps=10,
    full_ascent=True,
    compact_post=True,
    shape_counts=None,
    embed_size_factor=0.0,
):
    """Compile a dict or list of ASS \\p1 vector shapes into a TrueType font (.ttf).

    full_ascent=True sets ascent=upem, descent=0 (maximizing grid precision and making
    fs=max(w, h) exact on 16:9/4:3 shapes). compact_post=True writes post format 3.0.
    When shape_counts and embed_size_factor > 0 are provided, runs a 2-pass net-positive
    filter dropping shapes whose TTF+uuencode cost exceeds inline ASS byte savings.
    """
    try:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen
        from fontTools.ttLib import TTFont
    except ImportError as exc:
        raise ValueError('ass2ttf requires fontTools in this Python interpreter') from exc

    if isinstance(shapes_input, dict):
        items = [{'char': str(k), 'drawing': str(v)} for k, v in shapes_input.items()]
    elif isinstance(shapes_input, list):
        items = [{'char': str(it['char']), 'drawing': str(it['drawing'])} for it in shapes_input]
    else:
        raise ValueError('shapes_input must be a dict {char: drawing} or list of {char, drawing}')
    if not items:
        raise ValueError('At least one ASS shape is required for ass2ttf')

    upem = int(upem)
    ascent = upem if full_ascent else int(round(upem * 0.85))
    descent = -(upem - ascent)

    def _build(build_items):
        glyph_order = ['.notdef', 'space']
        cmap = {0x20: 'space'}
        glyf_map = {'.notdef': TTGlyphPen(None).glyph(), 'space': TTGlyphPen(None).glyph()}
        metrics = {'.notdef': (upem // 2, 0), 'space': (upem // 4, 0)}
        compiled_meta = []
        for idx, entry in enumerate(build_items):
            ch = entry['char']
            if len(ch) != 1:
                raise ValueError(f'Each shape key must be a single character, got {ch!r}')
            contours = parse_ass_drawing_contours(entry['drawing'])
            if not contours:
                raise ValueError(f'Shape for {ch!r} contains no valid ASS drawing contours')
            min_x, min_y, max_x, max_y = _drawing_bounds(contours)
            w = max(1.0, max_x - min_x)
            h = max(1.0, max_y - min_y)
            scale = float(ascent) / max(w, h)

            def _tx(pt):
                x = int(round((pt[0] - min_x) * scale))
                y = int(round((max_y - pt[1]) * scale))
                return (x, y)

            pen = TTGlyphPen(None)
            for c in contours:
                cur = c['start']
                pen.moveTo(_tx(cur))
                for op in c['ops']:
                    if op[0] == 'L':
                        pen.lineTo(_tx(op[1]))
                        cur = op[1]
                    elif op[0] == 'C':
                        for pt in _cubic_to_polyline(cur, op[1], op[2], op[3], steps=curve_steps):
                            pen.lineTo(_tx(pt))
                        cur = op[3]
                pen.closePath()

            gname = f'g{idx:x}' if compact_post else f'shape_{idx:03d}_{ord(ch):04X}'
            glyph_order.append(gname)
            cmap[ord(ch)] = gname
            glyf_map[gname] = pen.glyph()
            adv = max(1, int(round(w * scale)))
            metrics[gname] = (adv, 0)
            compiled_meta.append({
                'char': ch,
                'codepoint': f'U+{ord(ch):04X}',
                'glyph_name': gname,
                'contours': len(contours),
                'advance_width': adv,
                'source_bbox': [min_x, min_y, max_x, max_y],
            })

        fb = FontBuilder(upem, isTTF=True)
        fb.setupGlyphOrder(glyph_order)
        fb.setupCharacterMap(cmap)
        fb.setupGlyf(glyf_map)
        fb.setupHorizontalMetrics(metrics)
        fb.setupHorizontalHeader(ascent=ascent, descent=descent)
        fb.setupNameTable({'familyName': family_name, 'styleName': 'Regular'})
        fb.setupOS2(sTypoAscender=ascent, sTypoDescender=descent, usWinAscent=ascent, usWinDescent=abs(descent))
        fb.setupPost()

        dest = Path(out_ttf).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        fb.save(str(dest))
        if compact_post:
            with TTFont(str(dest)) as tt:
                tt['post'].formatType = 3.0
                tt.save(str(dest))
        return dest, compiled_meta

    dest, compiled_meta = _build(items)
    dropped_unprofitable = 0
    if shape_counts and embed_size_factor > 0.0:
        kept_items = []
        with TTFont(str(dest)) as tt:
            glyf_tbl = tt['glyf']
            cmap_tbl = tt.getBestCmap() or {}
            by_cp = {ord(it['char']): it for it in items}
            for cp, gn in cmap_tbl.items():
                if cp == 0x20 or cp not in by_cp:
                    continue
                it = by_cp[cp]
                drawing = it['drawing']
                cnt = int(shape_counts.get(drawing, 1))
                gbytes = len(glyf_tbl[gn].compile(glyf_tbl)) + 14
                if cnt * max(0, len(drawing) - 4) > float(embed_size_factor) * gbytes:
                    kept_items.append(it)
                else:
                    dropped_unprofitable += 1
        if dropped_unprofitable > 0 and kept_items:
            dest, compiled_meta = _build(kept_items)

    return {
        'schema': 'ass-studio.ass2ttf.v1',
        'family_name': family_name,
        'output': str(dest),
        'bytes': dest.stat().st_size,
        'upem': upem,
        'ascent': ascent,
        'descent': descent,
        'dropped_unprofitable': dropped_unprofitable,
        'glyph_count': len(compiled_meta),
        'glyphs': compiled_meta,
    }


_VALID_ASS_SECTIONS = {
    '[script info]', '[v4+ styles]', '[v4 styles]', '[events]',
    '[fonts]', '[graphics]', '[aegisub project garbage]', '[aegisub extradata]',
}


def ass_uuencode(data: bytes, wrap: int = 80) -> list[str]:
    """Standard ASS/libass [Fonts] uuencode (offset +33, 3B->4ch, 80 chars/line spec wrap)."""
    out = bytearray()
    n = len(data)
    i = 0
    while i + 3 <= n:
        b0, b1, b2 = data[i], data[i + 1], data[i + 2]
        out.append((b0 >> 2) + 33)
        out.append((((b0 & 0x03) << 4) | (b1 >> 4)) + 33)
        out.append((((b1 & 0x0F) << 2) | (b2 >> 6)) + 33)
        out.append((b2 & 0x3F) + 33)
        i += 3
    rem = n - i
    if rem == 1:
        b0 = data[i]
        out.append((b0 >> 2) + 33)
        out.append(((b0 & 0x03) << 4) + 33)
    elif rem == 2:
        b0, b1 = data[i], data[i + 1]
        out.append((b0 >> 2) + 33)
        out.append((((b0 & 0x03) << 4) | (b1 >> 4)) + 33)
        out.append(((b1 & 0x0F) << 2) + 33)
    s = out.decode('ascii')
    step = max(4, int(wrap))
    return [s[j:j + step] for j in range(0, len(s), step)]


def ass_uudecode(lines: list[str]) -> bytes:
    """Decode standard ASS/libass [Fonts] uuencode payload back to exact raw bytes."""
    s = ''.join(ln.strip() for ln in lines)
    raw = [ord(ch) - 33 for ch in s]
    out = bytearray()
    n = len(raw)
    i = 0
    while i + 4 <= n:
        c0, c1, c2, c3 = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
        out.append(((c0 << 2) | (c1 >> 4)) & 0xFF)
        out.append((((c1 & 0x0F) << 4) | (c2 >> 2)) & 0xFF)
        out.append((((c2 & 0x03) << 6) | c3) & 0xFF)
        i += 4
    rem = n - i
    if rem == 2:
        c0, c1 = raw[i], raw[i + 1]
        out.append(((c0 << 2) | (c1 >> 4)) & 0xFF)
    elif rem == 3:
        c0, c1, c2 = raw[i], raw[i + 1], raw[i + 2]
        out.append(((c0 << 2) | (c1 >> 4)) & 0xFF)
        out.append((((c1 & 0x0F) << 4) | (c2 >> 2)) & 0xFF)
    return bytes(out)


def verify_embedded_fonts_roundtrip(ass_path, expected_hashes):
    """Parse [Fonts] back out of an ASS file in section context and verify SHA-256 of every decoded font."""
    import hashlib as _hashlib
    lines = Path(ass_path).read_text(encoding='utf-8-sig').splitlines()
    in_fonts = False
    cur_name = None
    cur_buf = []
    decoded = {}

    def _flush():
        nonlocal cur_name, cur_buf
        if cur_name is not None:
            decoded[cur_name] = _hashlib.sha256(ass_uudecode(cur_buf)).hexdigest()
            cur_name = None
            cur_buf = []

    for ln in lines:
        low = ln.strip().lower()
        if low in _VALID_ASS_SECTIONS:
            _flush()
            in_fonts = (low == '[fonts]')
            continue
        if not in_fonts:
            continue
        if low.startswith('fontname:'):
            _flush()
            cur_name = ln.split(':', 1)[1].strip()
        elif cur_name is not None and ln.strip():
            cur_buf.append(ln)
    _flush()

    if set(decoded.keys()) != set(expected_hashes.keys()):
        raise ValueError(f'Embedded font set mismatch: decoded={sorted(decoded)} expected={sorted(expected_hashes)}')
    for fname, exp_sha in expected_hashes.items():
        if decoded[fname] != exp_sha:
            raise ValueError(f'Embedded font SHA-256 mismatch for {fname}: {decoded[fname]} != {exp_sha}')
    return {'verified_count': len(decoded), 'hashes': decoded}


def mux_preflight_ass(
    ass_path,
    *,
    font_dirs=None,
    video_path=None,
    output_mkv=None,
    execute=False,
    encoding=None,
):
    """Preflight MKV muxing: verify referenced fonts, detect variable fonts (fvar),
    flag family collisions, and build a safe mkvmerge command (dry-run by default)."""
    import shutil
    import subprocess

    ass_p = Path(ass_path).resolve()
    if not ass_p.is_file():
        raise FileNotFoundError(f'ASS file not found: {ass_p}')

    doc = Document.read(ass_p, encoding)
    usage = collect_ass_font_chars(doc)
    referenced = sorted(usage.keys())

    has_fonttools = True
    try:
        from fontTools.ttLib import TTCollection, TTFont
    except ImportError:
        has_fonttools = False
        TTFont = None  # type: ignore[assignment]
        TTCollection = None  # type: ignore[assignment]

    font_files: list[Path] = []
    for fdir in (font_dirs or []):
        dp = Path(fdir).resolve()
        if dp.is_dir():
            for fp in sorted(dp.rglob('*')):
                if fp.is_file() and fp.suffix.lower() in {'.ttf', '.otf', '.ttc', '.woff', '.woff2'}:
                    font_files.append(fp)

    family_index: dict[str, list[dict[str, Any]]] = {}
    all_variable_fonts: list[dict[str, Any]] = []
    duplicate_families: list[dict[str, Any]] = []
    scan_errors: list[dict[str, str]] = []

    if has_fonttools and TTFont is not None:
        for fp in font_files:
            try:
                is_ttc = fp.suffix.lower() == '.ttc'
                faces = list(TTCollection(str(fp), lazy=True).fonts) if (is_ttc and TTCollection is not None) else [TTFont(str(fp), lazy=True)]
                for face_idx, font in enumerate(faces):
                    try:
                        name_tbl = font.get('name')
                        fams: set[str] = set()
                        if name_tbl is not None:
                            for rec in name_tbl.names:
                                if rec.nameID in (1, 16):
                                    try:
                                        val = rec.toUnicode().strip()
                                        if val:
                                            fams.add(val)
                                    except Exception:
                                        pass
                        is_var = 'fvar' in font
                        axes = [ax.axisTag for ax in font['fvar'].axes] if is_var else []
                        info = {'path': str(fp), 'face_index': face_idx, 'families': sorted(fams), 'variable': is_var, 'axes': axes}
                        if is_var:
                            all_variable_fonts.append(info)
                        for fam in fams:
                            family_index.setdefault(fam.lower(), []).append(info)
                    finally:
                        font.close()
            except Exception as exc:
                scan_errors.append({'path': str(fp), 'error': str(exc)})

    matched_files: list[str] = []
    missing_fonts: list[str] = []
    variable_fonts: list[dict[str, Any]] = []
    matched_set: set[str] = set()
    var_seen: set[tuple[str, int]] = set()
    for fam in referenced:
        hits = family_index.get(fam.lower(), [])
        if not hits:
            missing_fonts.append(fam)
        else:
            unique_paths = sorted({h['path'] for h in hits})
            if len(unique_paths) > 1:
                duplicate_families.append({'family': fam, 'files': unique_paths})
            for h in hits:
                if h['path'] not in matched_set:
                    matched_set.add(h['path'])
                    matched_files.append(h['path'])
                if h['variable']:
                    vk = (h['path'], h['face_index'])
                    if vk not in var_seen:
                        var_seen.add(vk)
                        variable_fonts.append(h)

    mkvmerge_bin = shutil.which('mkvmerge')
    mkvmerge_cmd: list[str] | None = None
    if video_path and output_mkv:
        vid_res = Path(video_path).resolve()
        out_res = Path(output_mkv).resolve()
        mkvmerge_cmd = [mkvmerge_bin or 'mkvmerge', '-o', str(out_res), str(vid_res), str(ass_p)]
        for fp in matched_files:
            mime = 'font/otf' if fp.lower().endswith('.otf') else 'font/ttf'
            mkvmerge_cmd.extend(['--attachment-mime-type', mime, '--attach-file', fp])

    executed = False
    if execute:
        if not mkvmerge_bin:
            raise RuntimeError('mkvmerge not found on PATH; cannot execute mux.')
        if not mkvmerge_cmd or not video_path or not output_mkv:
            raise ValueError('--execute requires both --video and --output-mkv.')
        if Path(output_mkv).resolve() == Path(video_path).resolve():
            raise ValueError('Refusing --execute: --output-mkv must differ from --video (no in-place overwrite).')
        if missing_fonts:
            raise ValueError(f'Refusing --execute: missing referenced fonts {missing_fonts}.')
        subprocess.run(mkvmerge_cmd, check=True)
        executed = True

    if not has_fonttools:
        status = 'UNKNOWN'
    elif missing_fonts or scan_errors:
        status = 'FAIL'
    elif variable_fonts or duplicate_families:
        status = 'WARN'
    else:
        status = 'PASS'

    return {
        'ok': status in ('PASS', 'WARN'),
        'status': status,
        'schema': 'ass-studio.mux-preflight.v1',
        'ass': str(ass_p),
        'fonttools_available': has_fonttools,
        'mkvmerge_available': mkvmerge_bin is not None,
        'referenced_fonts': referenced,
        'matched_attachments': matched_files,
        'missing_fonts': missing_fonts,
        'variable_fonts': variable_fonts,
        'duplicate_families': duplicate_families,
        'scan_errors': scan_errors,
        'mkvmerge_cmd': mkvmerge_cmd,
        'executed': executed,
    }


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
            import os as _os
            class _FallbackAIO:
                @staticmethod
                def add_agent_flags(p):
                    p.add_argument("--compact", action="store_true", default=False)
                    p.add_argument("--schema", action="store_true", default=False)
                @staticmethod
                def is_compact(flag=False):
                    return bool(flag) or _os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")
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
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)

    fsub = sub.add_parser('subset', help='Subset fonts referenced by an ASS script')
    fsub.add_argument('ass')
    fsub.add_argument('--font-dir', action='append', required=True)
    fsub.add_argument('--out-dir', required=True)
    fsub.add_argument('--rename-prefix', default=None)
    fsub.add_argument('--encoding', default=None)

    a2t = sub.add_parser('ass2ttf', help='Compile ASS \\p1 shapes into a TrueType font (.ttf)')
    a2t.add_argument('--shapes-json', required=True)
    a2t.add_argument('--family', required=True)
    a2t.add_argument('--output', required=True)
    a2t.add_argument('--upem', type=int, default=1000)

    mp = sub.add_parser('mux-preflight', help='Verify fonts, detect variable fonts (fvar), and build safe mkvmerge command (dry-run by default)')
    mp.add_argument('ass')
    mp.add_argument('--font-dir', action='append', default=[])
    mp.add_argument('--video', default=None)
    mp.add_argument('--output-mkv', default=None)
    mp.add_argument('--execute', action='store_true', default=False)
    mp.add_argument('--encoding', default=None)

    aio.add_agent_flags(p)
    schema_rc = aio.maybe_emit_schema(
        argv,
        'font_pack.py',
        p,
        examples={
            None: 'python3 scripts/font_pack.py subset ep.ass --font-dir Fonts --out-dir subset_out --compact',
            'subset': 'python3 scripts/font_pack.py subset ep.ass --font-dir Fonts --out-dir subset_out --compact',
            'ass2ttf': 'python3 scripts/font_pack.py ass2ttf --shapes-json shapes.json --family SignShapes --output shapes.ttf --compact',
            'mux-preflight': 'python3 scripts/font_pack.py mux-preflight ep.ass --font-dir Fonts --video ep.mkv --output-mkv ep_muxed.mkv --compact',
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = p.parse_args(argv)
    try:
        if args.command == 'subset':
            res = subset_fonts_for_ass(
                args.ass, font_dirs=args.font_dir, out_dir=args.out_dir,
                rename_prefix=args.rename_prefix, encoding=args.encoding,
            )
        elif args.command == 'mux-preflight':
            res = mux_preflight_ass(
                args.ass, font_dirs=args.font_dir, video_path=args.video,
                output_mkv=args.output_mkv, execute=args.execute, encoding=args.encoding,
            )
        else:
            raw = json.loads(Path(args.shapes_json).read_text(encoding='utf-8'))
            res = compile_ass_shapes_to_ttf(raw, out_ttf=args.output, family_name=args.family, upem=args.upem)
        aio.emit_json(res, compact=args.compact)
        return 0
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
