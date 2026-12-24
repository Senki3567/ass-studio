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


def subset_fonts_for_ass(ass_path, font_dirs, out_dir, rename_prefix=None, encoding=None):
    """Subset fonts referenced by an ASS file while preserving OpenType layout/mark features."""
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
        codepoints = sorted({ord(c) for c in chars} | {0x20})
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
            options.layout_features = ['*']
            options.glyph_names = True
            options.name_IDs = ['*']
            options.hinting = True
            options.desubroutinize = False
            with TTFont(str(src_font)) as tt:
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


def compile_ass_shapes_to_ttf(shapes_input, out_ttf, family_name, upem=1000, curve_steps=10):
    """Compile a dict or list of ASS \\p1 vector shapes into a TrueType font (.ttf)."""
    try:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen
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
    ascent = int(round(upem * 0.85))
    descent = -(upem - ascent)

    glyph_order = ['.notdef', 'space']
    cmap = {0x20: 'space'}
    glyf_map = {}
    metrics = {'.notdef': (upem // 2, 0), 'space': (upem // 4, 0)}

    # Build empty .notdef and space glyphs
    empty_pen = TTGlyphPen(None)
    glyf_map['.notdef'] = empty_pen.glyph()
    glyf_map['space'] = TTGlyphPen(None).glyph()

    compiled_meta = []
    for idx, entry in enumerate(items):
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
            # Flip Y from ASS screen-down to TrueType Y-up, normalized to [0, ascent]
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

        gname = f'shape_{idx:03d}_{ord(ch):04X}'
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

    return {
        'schema': 'ass-studio.ass2ttf.v1',
        'family_name': family_name,
        'output': str(dest),
        'bytes': dest.stat().st_size,
        'upem': upem,
        'glyph_count': len(compiled_meta),
        'glyphs': compiled_meta,
    }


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
