#!/usr/bin/env python3
"""Portable libass RGBA overlay rendering and explicitly bounded CPU profiling."""
import argparse
import ctypes as C
import ctypes.util
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
from ass_tools import Document


class AssImage(C.Structure):
    pass


AssImage._fields_ = [('w', C.c_int), ('h', C.c_int), ('stride', C.c_int),
                    ('bitmap', C.POINTER(C.c_ubyte)), ('color', C.c_uint32),
                    ('x', C.c_int), ('y', C.c_int), ('next', C.POINTER(AssImage))]


def dimensions(value):
    try:
        w, h = map(int, value.lower().split('x'))
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Use WIDTHxHEIGHT') from exc
    if w < 1 or h < 1:
        raise argparse.ArgumentTypeError('Dimensions must be positive')
    return w, h


_MSG_CALLBACK_TYPE = C.CFUNCTYPE(None, C.c_int, C.c_char_p, C.c_void_p, C.c_void_p)


def _load_vsnprintf():
    """Return libc vsnprintf ctypes binding on Linux (System V va_list pointer ABI)."""
    if not sys.platform.startswith('linux'):
        return None
    try:
        libc_name = ctypes.util.find_library('c')
        if not libc_name:
            return None
        libc = C.CDLL(libc_name)
        fn = libc.vsnprintf
        fn.argtypes = [C.c_char_p, C.c_size_t, C.c_char_p, C.c_void_p]
        fn.restype = C.c_int
        return fn
    except (OSError, AttributeError):
        return None


_VSNPRINTF = _load_vsnprintf()


def _classify_libass_message(level, text):
    low = text.lower()
    if 'fontselect:' in low and ('fallback' in low or 'using default' in low or 'failed' in low):
        return 'font_fallback'
    if 'glyph' in low and ('not found' in low or 'missing' in low or 'failed to find' in low):
        return 'missing_glyph'
    if level <= 2:
        return 'warning'
    return 'info'


def _find_libass_library():
    """Locate libass shared library via _common or standalone ctypes fallback."""
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        return _common.find_libass_path()
    except ImportError:
        found = ctypes.util.find_library('ass')
        if found:
            return found
        for cand in ('libass.so.9', 'libass.so.5', 'libass.so', 'libass.dylib', 'libass.9.dylib', 'ass.dll', 'libass-9.dll'):
            try:
                C.CDLL(cand)
                return cand
            except OSError:
                continue
        return None


class Renderer:
    def __init__(self, size, storage, font_dirs, cache_mb=None, pixel_aspect=0, capture_messages=True):
        library = _find_libass_library()
        if not library:
            raise ValueError('libass is unavailable; preserve the ASS and use the target renderer instead')
        self.a = C.CDLL(library)
        self.size, self.storage, self.cache_mb = size, storage, cache_mb
        self.pixel_aspect = pixel_aspect
        self.messages = []
        self._msg_cb_ref = None
        signatures = [
            ('ass_library_init', [], C.c_void_p),
            ('ass_renderer_init', [C.c_void_p], C.c_void_p),
            ('ass_set_frame_size', [C.c_void_p, C.c_int, C.c_int], None),
            ('ass_set_storage_size', [C.c_void_p, C.c_int, C.c_int], None),
            ('ass_set_pixel_aspect', [C.c_void_p, C.c_double], None),
            ('ass_set_fonts', [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int, C.c_char_p, C.c_int], None),
            ('ass_set_cache_limits', [C.c_void_p, C.c_int, C.c_int], None),
            ('ass_add_font', [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int], None),
            ('ass_read_memory', [C.c_void_p, C.c_char_p, C.c_size_t, C.c_char_p], C.c_void_p),
            ('ass_render_frame', [C.c_void_p, C.c_void_p, C.c_longlong, C.POINTER(C.c_int)], C.POINTER(AssImage)),
            ('ass_free_track', [C.c_void_p], None),
            ('ass_renderer_done', [C.c_void_p], None),
            ('ass_library_done', [C.c_void_p], None),
            ('ass_library_version', [], C.c_uint),
        ]
        for name, arguments, result in signatures:
            fn = getattr(self.a, name); fn.argtypes = arguments; fn.restype = result
        has_msg_cb = hasattr(self.a, 'ass_set_message_cb')
        if has_msg_cb:
            fn = getattr(self.a, 'ass_set_message_cb')
            fn.argtypes = [C.c_void_p, _MSG_CALLBACK_TYPE, C.c_void_p]
            fn.restype = None
        self.lib = self.a.ass_library_init()
        if not self.lib:
            raise ValueError('Cannot initialize libass library')
        if capture_messages and has_msg_cb:
            self._install_message_callback()
        self.renderer, self.track = None, None
        self.fonts = []
        try:
            for directory in font_dirs:
                directory = Path(directory).resolve()
                if not directory.is_dir():
                    raise ValueError(f'Font directory absent: {directory}')
                for path in sorted(directory.rglob('*')):
                    if not path.is_file() or path.suffix.casefold() not in ('.ttf', '.otf', '.ttc'):
                        continue
                    if any(f['path'] == str(path) for f in self.fonts):
                        continue
                    data = path.read_bytes()
                    if data.startswith(b'version https://git-lfs.github.com/spec/v1'):
                        raise ValueError(f'Font is an LFS pointer: {path}')
                    self.a.ass_add_font(self.lib, path.name.encode('utf-8'), data, len(data))
                    self.fonts.append({'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()})
            self.reset()
        except Exception:
            self.close(); raise

    def _install_message_callback(self):
        def _cb(level, fmt, args_ptr, _data):
            if not fmt:
                return
            text = None
            if _VSNPRINTF is not None and args_ptr:
                try:
                    buf = C.create_string_buffer(1024)
                    written = _VSNPRINTF(buf, len(buf), fmt, args_ptr)
                    if written >= 0:
                        text = buf.value.decode('utf-8', errors='replace').strip()
                except Exception:
                    text = None
            if text is None:
                text = fmt.decode('utf-8', errors='replace').strip()
            if not text:
                return
            kind = _classify_libass_message(int(level), text)
            if kind != 'info' or int(level) <= 4:
                self.messages.append({'level': int(level), 'kind': kind, 'message': text})

        self._msg_cb_ref = _MSG_CALLBACK_TYPE(_cb)
        self.a.ass_set_message_cb(self.lib, self._msg_cb_ref, None)

    def diagnostics(self):
        """Summarize captured libass fontselect fallbacks, missing glyphs, and warnings."""
        fallbacks = []
        missing_glyphs = []
        warnings = []
        seen_fb, seen_mg, seen_w = set(), set(), set()
        for entry in self.messages:
            msg = entry['message']
            kind = entry['kind']
            if kind == 'font_fallback' and msg not in seen_fb:
                seen_fb.add(msg)
                fallbacks.append(msg)
            elif kind == 'missing_glyph' and msg not in seen_mg:
                seen_mg.add(msg)
                missing_glyphs.append(msg)
            elif kind == 'warning' and msg not in seen_w:
                seen_w.add(msg)
                warnings.append(msg)
        return {
            'font_fallbacks': fallbacks,
            'missing_glyphs': missing_glyphs,
            'warnings': warnings,
            'total_captured_messages': len(self.messages),
        }

    def reset(self):
        if self.renderer:
            self.a.ass_renderer_done(self.renderer)
        self.renderer = self.a.ass_renderer_init(self.lib)
        if not self.renderer:
            raise ValueError('Cannot initialize libass renderer')
        self.a.ass_set_frame_size(self.renderer, *self.size)
        self.a.ass_set_storage_size(self.renderer, *self.storage)
        self.a.ass_set_pixel_aspect(self.renderer, self.pixel_aspect)
        self.a.ass_set_fonts(self.renderer, None, b'Arial', 1, None, 1)
        if self.cache_mb is not None:
            self.a.ass_set_cache_limits(self.renderer, 0, self.cache_mb)

    def load(self, data):
        if getattr(self, 'track', None):
            self.a.ass_free_track(self.track)
            self.track = None
        self.track = self.a.ass_read_memory(self.lib, data, len(data), None)
        if not self.track:
            raise ValueError('libass could not load the track')

    def render(self, timestamp):
        # NOTE: Never call ass_prune_events() here because --fresh and unsorted
        # --times-ms queries re-render earlier timestamps from the same loaded track.
        changed = C.c_int()
        start = time.perf_counter()
        head = self.a.ass_render_frame(self.renderer, self.track, timestamp, C.byref(changed))
        elapsed = (time.perf_counter() - start) * 1000
        width, height = self.size
        count, area, colored, max_single = 0, 0, 0, 0
        min_x, min_y, max_x, max_y = width, height, 0, 0
        cursor = head
        while cursor:
            z = cursor.contents
            if z.w > 0 and z.h > 0:
                bm_area = z.w * z.h
                count += 1; area += bm_area
                if bm_area > max_single:
                    max_single = bm_area
                if (z.color & 255) != 255:
                    left, top = max(z.x, 0), max(z.y, 0)
                    right, bottom = min(z.x + z.w, width), min(z.y + z.h, height)
                    if left < right and top < bottom:
                        colored += (right - left) * (bottom - top)
                        if left < min_x: min_x = left
                        if top < min_y: min_y = top
                        if right > max_x: max_x = right
                        if bottom > max_y: max_y = bottom
            cursor = z.next
        tight_bbox = [int(min_x), int(min_y), int(max_x), int(max_y)] if (max_x > min_x and max_y > min_y) else None
        screen_area = max(1, int(width) * int(height))
        return head, {'time_ms': timestamp, 'libass_cpu_ms': elapsed,
                      'bitmap_count': count, 'bitmap_area_pixels': area,
                      'max_single_bitmap_area_pixels': max_single,
                      'overdraw_ratio': round(area / screen_area, 4),
                      'nontransparent_color_bitmap_area_pixels': colored,
                      'has_visible_pixels': tight_bbox is not None,
                      'tight_bbox': tight_bbox,
                      'change_flag': changed.value}

    def inspect_frame(self, timestamp):
        """SubInspector-style pixel-level inspection of a single rendered timestamp."""
        head, meta = self.render(timestamp)
        width, height = self.size
        nonzero_pixels = 0
        exact_min_x, exact_min_y, exact_max_x, exact_max_y = width, height, 0, 0
        try:
            import numpy as np
            has_np = True
        except ImportError:
            has_np = False
        if has_np and meta['has_visible_pixels']:
            mask = np.zeros((height, width), dtype=bool)
            cursor = head
            while cursor:
                z = cursor.contents
                left, top = max(z.x, 0), max(z.y, 0)
                right, bottom = min(z.x + z.w, width), min(z.y + z.h, height)
                if left < right and top < bottom and (z.color & 255) != 255:
                    bitmap = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
                    sub = bitmap[top - z.y:bottom - z.y, left - z.x:right - z.x]
                    mask[top:bottom, left:right] |= (sub > 0)
                cursor = z.next
            ys, xs = np.nonzero(mask)
            nonzero_pixels = int(ys.size)
            if nonzero_pixels > 0:
                exact_min_x, exact_max_x = int(xs.min()), int(xs.max()) + 1
                exact_min_y, exact_max_y = int(ys.min()), int(ys.max()) + 1
                meta['tight_bbox'] = [exact_min_x, exact_min_y, exact_max_x, exact_max_y]
            else:
                meta['tight_bbox'] = None
                meta['has_visible_pixels'] = False
            meta['visible_pixel_count'] = nonzero_pixels
        else:
            meta['visible_pixel_count'] = int(meta['nontransparent_color_bitmap_area_pixels'])
        return meta

    def png(self, head, output):
        try:
            import numpy as np
            from PIL import Image
        except ImportError as exc:
            raise ValueError('PNG output needs NumPy and Pillow; profiling does not') from exc
        width, height = self.size
        # Keep premultiplied RGB during compositing; convert once for PNG straight alpha.
        canvas = np.zeros((height, width, 4), dtype=np.float32)
        while head:
            z = head.contents
            left, top = max(z.x, 0), max(z.y, 0)
            right, bottom = min(z.x + z.w, width), min(z.y + z.h, height)
            if left < right and top < bottom and (z.color & 255) != 255:
                bitmap = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
                alpha = bitmap[top-z.y:bottom-z.y, left-z.x:right-z.x].astype(np.float32) / 255
                alpha *= (255 - (z.color & 255)) / 255
                color = np.array([(z.color >> 24) & 255, (z.color >> 16) & 255,
                                  (z.color >> 8) & 255], dtype=np.float32) / 255
                region = canvas[top:bottom, left:right]
                region[:, :, :3] = color * alpha[:, :, None] + region[:, :, :3] * (1-alpha[:, :, None])
                region[:, :, 3] = alpha + region[:, :, 3] * (1-alpha)
            head = z.next
        alpha = canvas[:, :, 3:4]
        canvas[:, :, :3] = np.divide(canvas[:, :, :3], alpha,
                                    out=np.zeros_like(canvas[:, :, :3]), where=alpha > 0)
        Image.fromarray(np.rint(np.clip(canvas, 0, 1) * 255).astype(np.uint8)).save(output)

    def close(self):
        if getattr(self, 'track', None):
            self.a.ass_free_track(self.track); self.track = None
        if getattr(self, 'renderer', None):
            self.a.ass_renderer_done(self.renderer); self.renderer = None
        if getattr(self, 'lib', None):
            self.a.ass_library_done(self.lib); self.lib = None
        self._msg_cb_ref = None


def percentile(values, q):
    values = sorted(values); position = (len(values)-1) * q
    lo, hi = math.floor(position), math.ceil(position)
    return values[lo] + (values[hi] - values[lo]) * (position-lo)


def stats(values):
    return {'median_ms': round(statistics.median(values), 3),
            'p95_ms': round(percentile(values, .95), 3), 'max_ms': round(max(values), 3)}


def summarize_samples(samples):
    if not samples:
        return {'cache_hit_ratio': 0.0, 'peak_bitmap_area_pixels': 0,
                'peak_single_bitmap_area_pixels': 0, 'peak_overdraw_ratio': 0.0,
                'median_cpu_ms': 0.0, 'p95_cpu_ms': 0.0}
    cpu = stats([r['libass_cpu_ms'] for r in samples])
    hits = sum(1 for r in samples if r.get('change_flag') == 0)
    return {
        'cache_hit_ratio': round(hits / len(samples), 4),
        'peak_bitmap_area_pixels': max(r['bitmap_area_pixels'] for r in samples),
        'peak_single_bitmap_area_pixels': max(r.get('max_single_bitmap_area_pixels', 0) for r in samples),
        'peak_overdraw_ratio': round(max(r.get('overdraw_ratio', 0.0) for r in samples), 4),
        'median_cpu_ms': cpu['median_ms'],
        'p95_cpu_ms': cpu['p95_ms'],
    }


def profile_hotspots(doc, renderer, peak_ms, group_by='layer', top_n=10):
    """Isolate and rank active Dialogue groups by layer/actor/style at a peak timestamp."""
    from ass_tools import timestamp_ms
    field_map = {'layer': 'Layer', 'actor': 'Name', 'style': 'Style'}
    col = field_map[group_by]
    dialogue_set = {ln for ln, ev in doc.events.items() if ev.kind == 'Dialogue'}
    if not dialogue_set:
        return []
    first_dlg = min(dialogue_set)
    prefix = ''.join(ln for idx, ln in enumerate(doc.lines, 1) if idx < first_dlg and idx not in dialogue_set)
    suffix = ''.join(ln for idx, ln in enumerate(doc.lines, 1) if idx >= first_dlg and idx not in dialogue_set)
    buckets = {}
    for ln in sorted(dialogue_set):
        ev = doc.events[ln]
        row = ev.data()
        s_ms = timestamp_ms(row['Start'].strip())
        e_ms = timestamp_ms(row['End'].strip())
        if s_ms <= peak_ms < e_ms:
            key = row.get(col, '').strip()
            buckets.setdefault(key, []).append(doc.lines[ln - 1])
    ranked = []
    for key, lines in buckets.items():
        body = ''.join(ln if ln.endswith(('\n', '\r')) else ln + '\n' for ln in lines)
        sub_bytes = (prefix + body + suffix).encode('utf-8')
        renderer.reset()
        renderer.load(sub_bytes)
        _, m = renderer.render(peak_ms)
        ranked.append({
            'group_by': group_by,
            'group': key,
            'active_events': len(lines),
            'libass_cpu_ms': round(m['libass_cpu_ms'], 3),
            'bitmap_count': m['bitmap_count'],
            'bitmap_area_pixels': m['bitmap_area_pixels'],
            'max_single_bitmap_area_pixels': m['max_single_bitmap_area_pixels'],
            'overdraw_ratio': m['overdraw_ratio'],
        })
    ranked.sort(key=lambda r: (-r['bitmap_area_pixels'], -r['libass_cpu_ms'], r['group']))
    return ranked[:max(1, int(top_n))]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('ass'); p.add_argument('--font-dir', action='append', default=[])
    p.add_argument('--size', type=dimensions, default=(1920,1080))
    p.add_argument('--storage-size', type=dimensions)
    p.add_argument('--pixel-aspect', type=float, default=0, help='Video PAR correction; 0 uses libass automatic default')
    p.add_argument('--times-ms', type=int, nargs='+', required=True)
    p.add_argument('--cache-mb', type=int); p.add_argument('--fresh', action='store_true')
    p.add_argument('--png-dir'); p.add_argument('--report'); p.add_argument('--force', action='store_true')
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        agent_io = _common.load_agent_io()
    except ImportError:
        class _AgentIOFallback:
            @staticmethod
            def add_compact_arg(p):
                p.add_argument('--compact', action='store_true', help='Emit compact JSON summary')
            @staticmethod
            def add_schema_arg(p):
                p.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')
            @staticmethod
            def is_compact(flag=False):
                import os as _os
                return bool(flag) or _os.environ.get('ASS_STUDIO_COMPACT', '').strip().lower() in ('1', 'true', 'yes', 'on')
            @classmethod
            def emit_json(cls, data, *, compact=False, max_items=10, report_path=None, stream=None):
                out = stream if stream is not None else sys.stdout
                sep = (',', ':') if cls.is_compact(compact) else None
                print(json.dumps(data, ensure_ascii=False, indent=None if sep else 2, separators=sep), file=out)
            @classmethod
            def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                cls.emit_json(schema_dict, compact=compact, stream=stream)
                return 0
        agent_io = _AgentIOFallback

    p.add_argument('--summary-stats', action='store_true', help='Append aggregate summary_stats to JSON report')
    p.add_argument('--hotspot-by', choices=('layer', 'actor', 'style'), help='Isolate and rank active groups at the peak frame by layer, actor, or style')
    p.add_argument('--fail-on-font-fallback', action='store_true', help='Exit non-zero if libass logs any font fallback or missing glyph')
    agent_io.add_compact_arg(p)
    if hasattr(agent_io, 'add_schema_arg'):
        agent_io.add_schema_arg(p)
    else:
        p.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')

    _schema_doc = {
        'schema': 'ass-studio.cli-schema.v1',
        'command': 'libass_render.py',
        'description': 'Portable libass RGBA overlay rendering and CPU profiling at exact timestamps.',
        'required_args': ['ass', '--size', '--times-ms'],
        'optional_flags': ['--storage-size', '--pixel-aspect', '--font-dir', '--png-dir', '--report', '--cache-mb', '--fresh', '--summary-stats', '--hotspot-by', '--fail-on-font-fallback', '--force', '--compact'],
        'minimal_example': 'python3 scripts/libass_render.py ep.ass --size 1920x1080 --times-ms 1000 2000 --summary-stats --hotspot-by layer --compact',
    }
    raw_argv = sys.argv[1:]
    if '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(_schema_doc, compact=('--compact' in raw_argv))

    args = p.parse_args(); renderer = None
    if getattr(args, 'schema', False):
        return agent_io.emit_schema(_schema_doc, compact=args.compact)
    try:
        if not math.isfinite(args.pixel_aspect) or args.pixel_aspect < 0:
            raise ValueError('Pixel aspect must be finite and nonnegative (0 = automatic)')
        if min(args.times_ms) < 0 or (args.cache_mb is not None and args.cache_mb < 1):
            raise ValueError('Timestamps must be nonnegative; cache limit must be positive')
        if args.report and Path(args.report).resolve() == Path(args.ass).resolve():
            raise ValueError('Report must not overwrite the source ASS')
        pngs = [Path(args.png_dir) / f'render_{i:04d}_{t}.png' for i,t in enumerate(args.times_ms)] if args.png_dir else []
        outputs = pngs + ([Path(args.report)] if args.report else [])
        if not args.force and any(path.exists() for path in outputs):
            raise ValueError('Generated output exists; use another path or --force intentionally')
        doc = Document.read(args.ass)
        content = ''.join(doc.lines).encode('utf-8')
        renderer = Renderer(args.size, args.storage_size or args.size, args.font_dir, args.cache_mb, args.pixel_aspect)
        begin = time.perf_counter(); renderer.load(content); load_ms = (time.perf_counter()-begin)*1000
        samples = []
        if pngs:
            Path(args.png_dir).mkdir(parents=True, exist_ok=True)
        for i, timestamp in enumerate(args.times_ms):
            head, sample = renderer.render(timestamp)
            if pngs:
                renderer.png(head, pngs[i]); sample['png'] = str(pngs[i].resolve())
            samples.append(sample)
        if args.fresh:
            for row in samples:
                renderer.reset()
                _, fresh = renderer.render(row['time_ms'])
                row['fresh_renderer_cpu_ms'] = fresh['libass_cpu_ms']
                row['fresh_bitmap_area_pixels'] = fresh['bitmap_area_pixels']
                row['fresh_matches_bitmap_area'] = fresh['bitmap_area_pixels'] == row['bitmap_area_pixels']
        diag = renderer.diagnostics()
        report = {'ass': str(Path(args.ass).resolve()), 'ass_sha256': doc.sha256,
                  'bytes': len(doc.raw), 'libass_version_hex': hex(renderer.a.ass_library_version()),
                  'size': list(args.size), 'storage_size': list(args.storage_size or args.size),
                  'pixel_aspect_requested': args.pixel_aspect,
                  'fonts': renderer.fonts, 'cache_limit_mib': args.cache_mb,
                  'sample_count': len(samples), 'timestamps_in_given_order': args.times_ms,
                  'track_load_ms': round(load_ms,3),
                  'sequential': stats([r['libass_cpu_ms'] for r in samples]),
                  'fresh_renderer': stats([r['fresh_renderer_cpu_ms'] for r in samples]) if args.fresh else None,
                  'max_bitmap_area_pixels': max(r['bitmap_area_pixels'] for r in samples),
                  'diagnostics': diag,
                  'samples': samples,
                  'method': 'CPU ass_render_frame only; excludes setup, PNG/compositor, decoder/player/display. Fresh renderer keeps library/fonts/track; not a full-process cold start.'}
        if args.summary_stats:
            report['summary_stats'] = summarize_samples(samples)
        if args.hotspot_by and samples:
            peak_row = max(samples, key=lambda r: (r['bitmap_area_pixels'], r['libass_cpu_ms']))
            report['hotspot_peak_ms'] = peak_row['time_ms']
            report['hotspots'] = profile_hotspots(doc, renderer, peak_row['time_ms'], group_by=args.hotspot_by)
        if args.report:
            dest = Path(args.report); dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        agent_io.emit_json({k:v for k,v in report.items() if k != 'samples'}, compact=args.compact, report_path=args.report)
        if args.fail_on_font_fallback and (diag['font_fallbacks'] or diag['missing_glyphs']):
            return 3
        return 0
    except (ValueError, OSError, AttributeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr); return 2
    finally:
        if renderer:
            renderer.close()


if __name__ == '__main__':
    sys.exit(main())
