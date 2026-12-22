#!/usr/bin/env python3
"""
Inspect and scan ASS lines for layout margin overflow and smart wrapping candidates.
Calculates available pixel width per dialogue event based on:
  - Script PlayResX (fallback 1920)
  - Style MarginL / MarginR
  - Event-specific MarginL / MarginR override
  - Exact libass rendered bounding box width (WrapStyle: 2, unwrapped)
Outputs a structured JSON report or CLI summary with candidate split points.
"""

import argparse
import ctypes as C
import ctypes.util
import json
import os
import re
import sys
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

try:
    import _common
except ImportError:
    _common = None


class AssImage(C.Structure):
    pass


AssImage._fields_ = [
    ('w', C.c_int), ('h', C.c_int), ('stride', C.c_int),
    ('bitmap', C.POINTER(C.c_ubyte)), ('color', C.c_uint32),
    ('x', C.c_int), ('y', C.c_int), ('next', C.POINTER(AssImage))
]


def _find_libass_library():
    if _common is not None:
        return _common.find_libass_path()
    found = ctypes.util.find_library('ass')
    if found:
        return found
    for candidate in ('libass.so.9', 'libass.so.5', 'libass.so', 'libass.9.dylib', 'libass.dylib', 'ass.dll'):
        try:
            C.CDLL(candidate)
            return candidate
        except OSError:
            continue
    return None


class LibassScanner:
    def __init__(self, font_dir=None, fallback_font='Arial'):
        lib_path = _find_libass_library()
        if not lib_path:
            raise RuntimeError('libass library not found on system')
        self.a = C.CDLL(lib_path)
        self.fallback_font = str(fallback_font or 'Arial')

        self.a.ass_library_init.restype = C.c_void_p
        self.a.ass_renderer_init.argtypes = [C.c_void_p]
        self.a.ass_renderer_init.restype = C.c_void_p
        self.a.ass_set_frame_size.argtypes = [C.c_void_p, C.c_int, C.c_int]
        self.a.ass_set_storage_size.argtypes = [C.c_void_p, C.c_int, C.c_int]
        self.a.ass_set_fonts.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int, C.c_char_p, C.c_int]
        self.a.ass_add_font.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int]
        self.a.ass_read_memory.argtypes = [C.c_void_p, C.c_char_p, C.c_size_t, C.c_char_p]
        self.a.ass_read_memory.restype = C.c_void_p
        self.a.ass_render_frame.argtypes = [C.c_void_p, C.c_void_p, C.c_longlong, C.POINTER(C.c_int)]
        self.a.ass_render_frame.restype = C.POINTER(AssImage)
        self.a.ass_free_track.argtypes = [C.c_void_p]
        self.a.ass_renderer_done.argtypes = [C.c_void_p]
        self.a.ass_library_done.argtypes = [C.c_void_p]

        self.lib = self.a.ass_library_init()
        if not self.lib:
            raise RuntimeError('Cannot initialize libass library')
        self._msg_cb_ref = None
        if hasattr(self.a, 'ass_set_message_cb'):
            _msg_cb_t = C.CFUNCTYPE(None, C.c_int, C.c_char_p, C.c_void_p, C.c_void_p)
            self.a.ass_set_message_cb.argtypes = [C.c_void_p, _msg_cb_t, C.c_void_p]
            self.a.ass_set_message_cb.restype = None
            self._msg_cb_ref = _msg_cb_t(lambda _lvl, _fmt, _args, _data: None)
            self.a.ass_set_message_cb(self.lib, self._msg_cb_ref, None)
        self.renderer = None
        try:
            self.renderer = self.a.ass_renderer_init(self.lib)
            if not self.renderer:
                raise RuntimeError('Cannot initialize libass renderer')
            if font_dir is None:
                self.font_dirs = []
            elif isinstance(font_dir, (list, tuple, set)):
                self.font_dirs = [Path(d).resolve() for d in font_dir if d]
            else:
                self.font_dirs = [Path(font_dir).resolve()]
            seen_paths = set()
            for d in self.font_dirs:
                if not d.is_dir():
                    continue
                for fp in sorted(d.rglob('*')):
                    if not fp.is_file() or fp.suffix.casefold() not in ('.ttf', '.otf', '.ttc'):
                        continue
                    if str(fp) in seen_paths:
                        continue
                    seen_paths.add(str(fp))
                    data = fp.read_bytes()
                    if data.startswith(b'version https://git-lfs.github.com/spec/v1'):
                        continue
                    self.a.ass_add_font(self.lib, fp.name.encode('utf-8'), data, len(data))
        except Exception:
            self.close()
            raise

    def init_frame(self, play_res_x, play_res_y, fallback_font=None):
        self.play_res_x = play_res_x
        self.play_res_y = play_res_y
        fb = str(fallback_font or self.fallback_font or 'Arial')
        self.a.ass_set_frame_size(self.renderer, play_res_x, play_res_y)
        self.a.ass_set_storage_size(self.renderer, play_res_x, play_res_y)
        self.a.ass_set_fonts(self.renderer, None, fb.encode('utf-8'), 1, None, 1)

    def measure_unwrapped_width(self, style_line, text, style_name='Default'):
        """Render a single event with WrapStyle 2 (unwrapped) to measure exact pixel width."""
        test_script = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {self.play_res_x}
PlayResY: {self.play_res_y}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{style_line}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:05.00,{style_name},,0,0,0,,{text}
"""
        data = test_script.encode('utf-8')
        track = self.a.ass_read_memory(self.lib, data, len(data), None)
        if not track:
            return 0
        dc = C.c_int()
        ptr = self.a.ass_render_frame(self.renderer, track, 2000, C.byref(dc))
        min_x, max_x = 999999, -999999
        c = ptr
        while c:
            img = c.contents
            if img.w > 0 and img.h > 0:
                min_x = min(min_x, img.x)
                max_x = max(max_x, img.x + img.w)
            c = img.next
        self.a.ass_free_track(track)
        return max_x - min_x if max_x >= min_x else 0

    def close(self):
        if getattr(self, 'renderer', None):
            self.a.ass_renderer_done(self.renderer)
            self.renderer = None
        if getattr(self, 'lib', None):
            self.a.ass_library_done(self.lib)
            self.lib = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def _safe_int(val, default=0):
    try:
        return int(float(str(val).strip()))
    except (ValueError, TypeError):
        return default


def _safe_float(val, default=0.0):
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return default


def parse_ass(file_path):
    """Parse ASS via canonical ass_tools.Document (with [Fonts]/[Graphics] uuencode shield)."""
    import ass_tools
    doc = ass_tools.Document.read(file_path)
    play_res_x = _safe_int(doc.info.get('PlayResX'), 1920)
    play_res_y = _safe_int(doc.info.get('PlayResY'), 1080)

    styles = {}
    for name, s_dict in doc.styles.items():
        raw_line = doc.style_raw.get(name, '')
        if not raw_line:
            raw_line = 'Style: ' + ','.join(str(s_dict.get(k, '')) for k in s_dict.keys())
        styles[name] = {
            'raw': raw_line,
            'dict': s_dict,
            'margin_l': _safe_int(s_dict.get('MarginL'), 0),
            'margin_r': _safe_int(s_dict.get('MarginR'), 0),
            'margin_v': _safe_int(s_dict.get('MarginV'), 0),
            'alignment': _safe_int(s_dict.get('Alignment'), 2),
            'fontsize': _safe_float(s_dict.get('Fontsize'), 95.0),
        }

    events = []
    for line_num, ev in doc.events.items():
        if ev.kind != 'Dialogue':
            continue
        e_dict = ev.data()
        events.append({
            'line_num': line_num,
            'raw': ev.render(ev.values),
            'dict': e_dict,
            'style': e_dict.get('Style', '').strip(),
            'actor': e_dict.get('Name', e_dict.get('Actor', '')).strip(),
            'start': e_dict.get('Start', '').strip(),
            'end': e_dict.get('End', '').strip(),
            'ml': _safe_int(e_dict.get('MarginL'), 0),
            'mr': _safe_int(e_dict.get('MarginR'), 0),
            'mv': _safe_int(e_dict.get('MarginV'), 0),
            'effect': e_dict.get('Effect', '').strip(),
            'text': e_dict.get('Text', ''),
        })

    return play_res_x, play_res_y, styles, events


def strip_leading_tags(text):
    m = re.match(r'^((?:\{[^}]*\})*)(.*)$', text)
    if m:
        return m.group(1), m.group(2)
    return '', text


def scan_overflows(file_path, font_dir=None, style_prefix='Dial', *, fallback_font='Arial', include_pos=False):
    play_res_x, play_res_y, styles, events = parse_ass(file_path)

    overflows = []
    with LibassScanner(font_dir, fallback_font=fallback_font) as scanner:
        scanner.init_frame(play_res_x, play_res_y, fallback_font=fallback_font)

        for ev in events:
            style_name = ev['style']
            if style_prefix and style_prefix != '*' and not style_name.startswith(style_prefix):
                continue

            style_info = styles.get(style_name)
            if not style_info:
                continue

            text = ev['text'].rstrip('\r\n')
            # Skip lines manually positioned with \pos unless --include-pos is set
            if not include_pos and r'\pos(' in text:
                continue

            eff_l = ev['ml'] if ev['ml'] > 0 else style_info['margin_l']
            eff_r = ev['mr'] if ev['mr'] > 0 else style_info['margin_r']
            avail_w = play_res_x - eff_l - eff_r

            # Center X calculation
            center_x = round((eff_l + (play_res_x - eff_r)) / 2)

            prefix_tags, plain_text = strip_leading_tags(text)
            if not plain_text.strip():
                continue

            # If already has explicit \N break, check both lines
            if r'\N' in plain_text:
                parts = plain_text.split(r'\N')
                w_max = max(scanner.measure_unwrapped_width(style_info['raw'], p, style_name=style_name) for p in parts)
                has_explicit_break = True
            else:
                w_max = scanner.measure_unwrapped_width(style_info['raw'], plain_text, style_name=style_name)
                has_explicit_break = False

            if w_max > avail_w:
                overflows.append({
                    'line_num': ev['line_num'],
                    'start': ev['start'],
                    'end': ev['end'],
                    'actor': ev['actor'],
                    'style': style_name,
                    'margin_l': ev['ml'],
                    'margin_r': ev['mr'],
                    'avail_w': avail_w,
                    'measured_w': w_max,
                    'overflow_px': w_max - avail_w,
                    'center_x': center_x,
                    'has_explicit_break': has_explicit_break,
                    'prefix_tags': prefix_tags,
                    'text': plain_text
                })

    return overflows, play_res_x, play_res_y


def _build_suspect_items(overflows):
    suspects = []
    for item in overflows:
        px = item['overflow_px']
        sev = 'error' if px >= 80 else 'warn'
        if _common is not None:
            suspects.append(_common.make_suspect_item(
                item_id=f"line:{item['line_num']}",
                severity=sev,
                score=float(px),
                reason='layout_margin_overflow',
                line=item['line_num'],
                style=item['style'],
                overflow_px=px,
                avail_w=item['avail_w'],
                measured_w=item['measured_w'],
                start=item['start'],
            ))
        else:
            suspects.append({
                'id': f"line:{item['line_num']}",
                'severity': sev,
                'score': float(px),
                'reason': 'layout_margin_overflow',
                'line': item['line_num'],
                'overflow_px': px,
            })
    if _common is not None:
        return _common.sort_suspect_items(suspects)
    return sorted(suspects, key=lambda x: -float(x.get('score', 0)))


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if _common is not None:
        agent_io = _common.load_agent_io()
    else:
        try:
            import agent_io
        except ImportError:
            class _AgentIOFallback:
                @staticmethod
                def add_compact_arg(p):
                    p.add_argument('--compact', action='store_true', help='Emit compact JSON summary')

                @staticmethod
                def add_schema_arg(p):
                    p.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')

                @staticmethod
                def add_filter_args(p):
                    p.add_argument('--only-suspects', action='store_true', default=False, help='Emit only suspect items')
                    p.add_argument('--max-items', type=int, default=0, help='Cap listed items (0 = default)')

                @classmethod
                def emit_json(cls, data, *, compact=False, max_items=10, report_path=None, stream=None):
                    out = stream if stream is not None else sys.stdout
                    print(json.dumps(data, ensure_ascii=False, separators=(',', ':') if compact else None, indent=None if compact else 2), file=out)

                @classmethod
                def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                    cls.emit_json(schema_dict, compact=compact, stream=stream)
                    return 0

            agent_io = _AgentIOFallback

    _schema_doc = {
        'schema': 'ass-studio.cli-schema.v1',
        'command': 'scan_layout_overflow.py',
        'required_args': ['ass'],
        'optional_flags': ['--font-dir', '--style-prefix', '--fallback-font', '--include-pos', '--json', '--only-suspects', '--max-items', '--compact', '--schema'],
        'minimal_example': 'python3 scripts/scan_layout_overflow.py ep.ass --font-dir Fonts/ --json - --compact',
    }
    if '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(_schema_doc, compact=('--compact' in raw_argv))

    parser = argparse.ArgumentParser(description='Scan ASS dialogue lines for layout margin overflow.')
    parser.add_argument('ass', help='Path to .ass file')
    parser.add_argument('--font-dir', action='append', default=[], help='Optional font directory for libass (repeatable)')
    parser.add_argument('--style-prefix', help='Style prefix to filter (default: Dial, use * for all)', default='Dial')
    parser.add_argument('--fallback-font', default='Arial', help='Fallback font passed to libass (default: Arial)')
    parser.add_argument('--include-pos', action='store_true', default=False, help='Also scan events containing \\pos(...)')
    parser.add_argument('--json', nargs='?', const='-', default=None,
                        help='Output results in JSON format (optionally provide file path)')
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)
    if hasattr(agent_io, 'add_filter_args'):
        agent_io.add_filter_args(parser)
    else:
        parser.add_argument('--only-suspects', action='store_true', default=False)
        parser.add_argument('--max-items', type=int, default=0)
    args = parser.parse_args(raw_argv)
    if getattr(args, 'schema', False):
        return agent_io.emit_schema(_schema_doc, compact=args.compact)

    overflows, prx, pry = scan_overflows(
        args.ass,
        args.font_dir or None,
        args.style_prefix,
        fallback_font=args.fallback_font,
        include_pos=args.include_pos,
    )
    suspects = _build_suspect_items(overflows)
    max_items = int(getattr(args, 'max_items', 0) or 0)
    shown_items = overflows[:max_items] if max_items > 0 else overflows
    shown_suspects = suspects[:max_items] if max_items > 0 else suspects

    if args.json is not None or args.compact or getattr(args, 'only_suspects', False):
        report = {
            'file': args.ass,
            'play_res_x': prx,
            'play_res_y': pry,
            'total_overflows': len(overflows),
            'suspect_count': len(suspects),
            'suspect_items': shown_suspects,
        }
        if not getattr(args, 'only_suspects', False):
            report['items'] = shown_items
        if args.json not in (None, '-'):
            out_path = Path(args.json).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        agent_io.emit_json(report, compact=args.compact, max_items=max_items or 12)
    else:
        print(f"=== ASS Layout Margin Scanner: {args.ass} ===")
        print(f"Canvas: {prx}x{pry} | Total overflow lines: {len(overflows)}\n")
        for item in shown_items:
            print(f"Line {item['line_num']:5d} [{item['start']}] Actor: {item['actor']:12s} | Avail: {item['avail_w']:4d}px, Need: {item['measured_w']:4d}px (+{item['overflow_px']:3d}px) | CenterX: {item['center_x']}")
            print(f"   Text: {item['text']}")
            print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
