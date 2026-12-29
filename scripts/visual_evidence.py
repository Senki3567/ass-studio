#!/usr/bin/env python3
"""Build timestamped raw/composite sheets or compare RGBA renders. Requires Pillow."""
import argparse
import csv
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile


def imaging():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise ValueError('Evidence images need Pillow in this Python interpreter') from exc
    return Image, ImageDraw, ImageFont


def _numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise ValueError('This operation needs NumPy in this Python interpreter') from exc
    return np


def _cv2():
    try:
        import cv2
    except ImportError as exc:
        raise ValueError('This operation needs opencv-python (cv2) in this Python interpreter') from exc
    return cv2


def _sibling(name):
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise ValueError(f'Missing companion module {name}.py next to visual_evidence.py') from exc


def parse_size(value):
    try:
        w, h = (int(part) for part in str(value).lower().split('x'))
    except ValueError as exc:
        raise ValueError(f'Invalid size {value!r}; use WIDTHxHEIGHT') from exc
    if w < 1 or h < 1:
        raise ValueError('Dimensions must be positive')
    return w, h


def parse_roi_xywh(value):
    parts = [part.strip() for part in str(value).split(',')]
    if len(parts) != 4:
        raise ValueError(f'Invalid ROI {value!r}; use x,y,w,h')
    try:
        x, y, w, h = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError(f'Invalid ROI {value!r}; x,y,w,h must be integers') from exc
    if w <= 0 or h <= 0:
        raise ValueError('ROI width and height must be positive')
    return (x, y, x + w, y + h)


def _parse_roi_xywh_tuple(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        if len(value) != 4:
            raise ValueError(f'Invalid ROI {value!r}; expected 4 integers (x,y,w,h)')
        x, y, w, h = (int(round(float(v))) for v in value)
    else:
        parts = [part.strip() for part in str(value).split(',')]
        if len(parts) != 4:
            raise ValueError(f'Invalid ROI {value!r}; use x,y,w,h')
        try:
            x, y, w, h = (int(round(float(part))) for part in parts)
        except ValueError as exc:
            raise ValueError(f'Invalid ROI {value!r}; x,y,w,h must be integers') from exc
    if w <= 0 or h <= 0:
        raise ValueError('ROI width and height must be positive')
    return (x, y, w, h)


def _clip_roi_xywh(roi_xywh, fw, fh):
    rx0, ry0, rw0, rh0 = roi_xywh
    x0 = max(0, min(fw - 1, int(rx0)))
    y0 = max(0, min(fh - 1, int(ry0)))
    x1 = max(x0 + 1, min(fw, int(rx0) + int(rw0)))
    y1 = max(y0 + 1, min(fh, int(ry0) + int(rh0)))
    return (x0, y0, x1 - x0, y1 - y0)


def parse_roi_spec(spec):
    if spec is None:
        return None
    if isinstance(spec, str):
        if spec.startswith('ltrb:'):
            parts = [part.strip() for part in spec[5:].split(',')]
            if len(parts) != 4:
                raise ValueError(f'Invalid ROI {spec!r}')
            try:
                return tuple(int(part) for part in parts)
            except ValueError as exc:
                raise ValueError(f'Invalid ROI {spec!r}') from exc
        return parse_roi_xywh(spec)
    if len(spec) != 4:
        raise ValueError('ROI tuple must contain 4 integers (left, top, right, bottom)')
    return tuple(int(v) for v in spec)


def parse_int_list(values, name='values'):
    items = [values] if isinstance(values, (str, int)) else list(values)
    out = []
    for item in items:
        for token in str(item).split(','):
            token = token.strip()
            if not token:
                continue
            try:
                out.append(int(token))
            except ValueError as exc:
                raise ValueError(f'Invalid integer in {name}: {token!r}') from exc
    if not out:
        raise ValueError(f'{name} must not be empty')
    return out


def parse_float_list(values, name='values'):
    items = [values] if isinstance(values, (str, int, float)) else list(values)
    out = []
    for item in items:
        for token in str(item).split(','):
            token = token.strip()
            if not token:
                continue
            try:
                val = float(token)
            except ValueError as exc:
                raise ValueError(f'Invalid float in {name}: {token!r}') from exc
            if not math.isfinite(val):
                raise ValueError(f'Non-finite float in {name}: {token!r}')
            out.append(val)
    if not out:
        raise ValueError(f'{name} must not be empty')
    return out


def path_from(value, parent):
    path = Path(value)
    return path.resolve() if path.is_absolute() else (parent / path).resolve()


def preflight(outputs, inputs, force):
    protected = {Path(p).resolve() for p in inputs}
    for output in outputs:
        if output.resolve() in protected:
            raise ValueError(f'Output would overwrite input: {output}')
        if output.exists() and not force:
            raise ValueError(f'Output already exists: {output}')


def checked_roi(roi, size):
    box = tuple(roi) if roi else (0, 0, *size)
    left, top, right, bottom = box
    if not (0 <= left < right <= size[0] and 0 <= top < bottom <= size[1]):
        raise ValueError('ROI must be a nonempty native-pixel box inside the frame')
    return box


def frame_time(record, ass_offset_ms=0):
    if 'pts_time_text' in record:
        value, method = Decimal(str(record['pts_time_text']))*1000, 'actual_pts_text_floor_ms'
    elif 'pts_time_s' in record:
        value, method = Decimal(str(record['pts_time_s']))*1000, 'actual_pts_seconds_floor_ms'
    else:
        value, method = Decimal(str(record['pts_ms_rounded'])), 'rounded_pts_fallback'
    if not value.is_finite():
        raise ValueError('PTS must be finite')
    # ASS event boundaries are integer milliseconds; round-up can cross a boundary.
    sample = int((value+ass_offset_ms).to_integral_value(rounding=ROUND_FLOOR))
    if sample < 0:
        raise ValueError('Mapped ASS sample is negative; verify the source time origin/offset')
    return value, sample, method


def render_times(manifest, ass_offset_ms=0):
    records=json.loads(Path(manifest).read_text(encoding='utf-8'))['frames']
    frames=[]
    for row in records:
        pts,sample,method=frame_time(row,ass_offset_ms)
        frames.append({'frame_index_0based':int(row['frame_index_0based']),
                       'pts_ms_text':str(pts),'ass_render_time_ms':sample,'method':method})
    if not frames:
        raise ValueError('Frame manifest is empty')
    return {'frames':frames,'unique_ass_times_ms':list(dict.fromkeys(row['ass_render_time_ms'] for row in frames))}


def _parse_motion_trail_points(trail_path):
    """Load [(x, y), ...] motion trail points from track JSON or ASS \\pos lines."""
    p = Path(trail_path).resolve()
    raw = p.read_text(encoding='utf-8', errors='replace')
    pts = []
    if p.suffix.casefold() == '.json':
        data = json.loads(raw)
        roi_center = None
        if isinstance(data, dict):
            roi = data.get('roi_used') or data.get('roi')
            if isinstance(roi, (list, tuple)) and len(roi) == 4:
                roi_center = (float(roi[0]) + float(roi[2]) * 0.5, float(roi[1]) + float(roi[3]) * 0.5)
            rows = data.get('frames') or data.get('points') or data.get('track') or []
        elif isinstance(data, list):
            rows = data
        else:
            rows = []
        for item in rows:
            if isinstance(item, dict):
                if 'x' in item and 'y' in item:
                    pts.append((float(item['x']), float(item['y'])))
                elif 'pos' in item and isinstance(item['pos'], (list, tuple)) and len(item['pos']) >= 2:
                    pts.append((float(item['pos'][0]), float(item['pos'][1])))
                elif 'center' in item and isinstance(item['center'], (list, tuple)) and len(item['center']) >= 2:
                    pts.append((float(item['center'][0]), float(item['center'][1])))
                elif 'matrix_reference_to_frame' in item and item['matrix_reference_to_frame'] is not None:
                    m = item['matrix_reference_to_frame']
                    cx, cy = roi_center if roi_center is not None else (0.0, 0.0)
                    w_h = m[2][0] * cx + m[2][1] * cy + m[2][2]
                    if abs(w_h) > 1e-9:
                        px = (m[0][0] * cx + m[0][1] * cy + m[0][2]) / w_h
                        py = (m[1][0] * cx + m[1][1] * cy + m[1][2]) / w_h
                        pts.append((float(px), float(py)))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                pts.append((float(item[0]), float(item[1])))
    else:
        for m in re.finditer(r'\\pos\(\s*([-+]?\d*\.?\d+)\s*,\s*([-+]?\d*\.?\d+)\s*\)', raw):
            pts.append((float(m.group(1)), float(m.group(2))))
    return pts


def _draw_ruler_grid_on_image(rgb_img, step_px=100, crop_origin=(0, 0), scale=(1.0, 1.0),
                              overlay_bboxes=None, grid_alpha=0.35):
    """Return a copy of rgb_img with subtle Axis-Grid ruler ticks, gridlines, and bbox guides."""
    Image, ImageDraw, ImageFont = imaging()
    step_px = max(16, int(step_px))
    base = rgb_img.convert('RGBA')
    w, h = base.size
    overlay = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()
    ox, oy = crop_origin
    sx, sy = scale
    a_line = max(16, min(255, int(round(255 * float(grid_alpha)))))
    a_lbl = max(90, min(255, int(round(255 * min(1.0, float(grid_alpha) + 0.45)))))
    grid_col = (0, 235, 185, a_line)
    lbl_col = (240, 255, 250, a_lbl)

    x_start = int(math.ceil(ox / step_px) * step_px)
    x_end = int(math.floor((ox + w / sx) / step_px) * step_px)
    for nx in range(x_start, x_end + 1, step_px):
        tx = int(round((nx - ox) * sx))
        if 0 <= tx < w:
            od.line((tx, 0, tx, h - 1), fill=grid_col, width=1)
            od.text((min(w - 28, tx + 2), 2), str(nx), fill=lbl_col, font=font)

    y_start = int(math.ceil(oy / step_px) * step_px)
    y_end = int(math.floor((oy + h / sy) / step_px) * step_px)
    for ny in range(y_start, y_end + 1, step_px):
        ty = int(round((ny - oy) * sy))
        if 0 <= ty < h:
            od.line((0, ty, w - 1, ty), fill=grid_col, width=1)
            od.text((2, min(h - 12, ty + 2)), str(ny), fill=lbl_col, font=font)

    for idx, box in enumerate(overlay_bboxes or ()):
        bx0, by0, bx1, by1 = box
        rx0 = (bx0 - ox) * sx
        ry0 = (by0 - oy) * sy
        rx1 = (bx1 - ox) * sx
        ry1 = (by1 - oy) * sy
        od.rectangle((rx0, ry0, rx1, ry1), outline=(255, 196, 0, 210), width=2)
        # Baseline guide along bottom of bbox
        od.line((0, ry1, w - 1, ry1), fill=(255, 120, 80, 140), width=1)
        od.text((max(2, rx0 + 3), max(2, ry0 + 2)), f'B{idx} ({bx0},{by0},{bx1-bx0}x{by1-by0})',
                fill=(255, 230, 120, 230), font=font)

    return Image.alpha_composite(base, overlay).convert('RGB')


def _draw_motion_trail_on_image(rgb_img, trail_pts, crop_origin=(0, 0), scale=(1.0, 1.0)):
    """Overlay time-colored motion trajectory polyline + arrowheads (Motion-as-Prompt)."""
    Image, ImageDraw, _ = imaging()
    if len(trail_pts) < 2:
        return rgb_img
    out = rgb_img.convert('RGBA')
    ov = Image.new('RGBA', out.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    ox, oy = crop_origin
    sx, sy = scale
    mapped = [((x - ox) * sx, (y - oy) * sy) for x, y in trail_pts]
    n = len(mapped) - 1
    for i in range(n):
        t = i / max(1, n - 1)
        r = int(round(40 + 215 * t))
        g = int(round(230 - 150 * t))
        b = int(round(190 - 150 * t))
        p0, p1 = mapped[i], mapped[i + 1]
        od.line((p0[0], p0[1], p1[0], p1[1]), fill=(r, g, b, 215), width=2)
    # Draw arrowhead at end of trajectory
    p_prev, p_last = mapped[-2], mapped[-1]
    dx, dy = p_last[0] - p_prev[0], p_last[1] - p_prev[1]
    mag = math.hypot(dx, dy)
    if mag > 1e-3:
        ux, uy = dx / mag, dy / mag
        head_len = min(14.0, max(6.0, mag * 0.6))
        px, py = -uy, ux
        a1 = (p_last[0] - ux * head_len + px * head_len * 0.45, p_last[1] - uy * head_len + py * head_len * 0.45)
        a2 = (p_last[0] - ux * head_len - px * head_len * 0.45, p_last[1] - uy * head_len - py * head_len * 0.45)
        od.polygon([p_last, a1, a2], fill=(255, 80, 60, 235))
    return Image.alpha_composite(out, ov).convert('RGB')


def _load_som_marks(spec_path):
    """Load Set-of-Mark annotations from a JSON file (list or {'marks': [...]})."""
    if not spec_path:
        return []
    p = Path(spec_path).resolve()
    raw = json.loads(p.read_text(encoding='utf-8-sig'))
    items = raw.get('marks', raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError('--som-marks JSON must be a list of mark objects or {"marks": [...]}')
    marks = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f'SoM mark[{idx}] must be an object')
        mark_id = str(item.get('id', f'M{idx + 1}'))
        x = float(item['x'])
        y = float(item['y'])
        w = float(item['w']) if item.get('w') is not None else None
        h = float(item['h']) if item.get('h') is not None else None
        color = item.get('color') or [255, 72, 64]
        if len(color) != 3:
            color = [255, 72, 64]
        marks.append({
            'id': mark_id,
            'x': x,
            'y': y,
            'w': w,
            'h': h,
            'color': (int(color[0]), int(color[1]), int(color[2])),
        })
    return marks


def _draw_som_marks_on_image(rgb_img, marks, crop_origin=(0, 0), scale=(1.0, 1.0)):
    """Draw Set-of-Mark alphanumeric ID badges and point/bbox markers onto rgb_img."""
    if not marks:
        return rgb_img
    Image, ImageDraw, ImageFont = imaging()
    base = rgb_img.convert('RGBA')
    w_img, h_img = base.size
    overlay = Image.new('RGBA', (w_img, h_img), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()
    ox, oy = crop_origin
    sx, sy = scale
    for mk in marks:
        mx = (mk['x'] - ox) * sx
        my = (mk['y'] - oy) * sy
        col = mk['color']
        lbl = mk['id']
        if mk['w'] is not None and mk['h'] is not None:
            mx1 = mx + mk['w'] * sx
            my1 = my + mk['h'] * sy
            od.rectangle((mx, my, mx1, my1), outline=(*col, 235), width=2)
            bx = max(0, min(w_img - 36, int(round(mx))))
            by = max(0, min(h_img - 14, int(round(my - 13 if my >= 14 else my + 2))))
        else:
            r = 5
            od.ellipse((mx - r, my - r, mx + r, my + r), fill=(*col, 210), outline=(255, 255, 255, 240), width=1)
            od.line((mx - 8, my, mx + 8, my), fill=(*col, 220), width=1)
            od.line((mx, my - 8, mx, my + 8), fill=(*col, 220), width=1)
            bx = max(0, min(w_img - 36, int(round(mx + 6))))
            by = max(0, min(h_img - 14, int(round(my - 6))))
        badge_w = max(18, len(lbl) * 7 + 6)
        od.rectangle((bx, by, min(w_img - 1, bx + badge_w), min(h_img - 1, by + 12)), fill=(16, 18, 24, 225), outline=(*col, 245), width=1)
        od.text((bx + 3, by + 1), lbl, fill=(255, 255, 255, 255), font=font)
    return Image.alpha_composite(base, overlay).convert('RGB')


def _match_overlay_timestamp(overlays, target_ms, rounded_ms=None, tolerance_ms=1):
    """Match an ASS render timestamp to overlays, preferring exact then nearest within ±tolerance_ms."""
    if target_ms in overlays:
        return target_ms, overlays[target_ms]
    candidates = [ts for ts in overlays if abs(ts - target_ms) <= tolerance_ms]
    if not candidates:
        return None, None
    best = min(
        candidates,
        key=lambda ts: (
            abs(ts - target_ms),
            abs(ts - int(rounded_ms)) if rounded_ms is not None else 0,
            ts,
        ),
    )
    return best, overlays[best]


def make_sheet(manifest, output, roi=None, columns=3, width=480, render_report=None,
               ass_offset_ms=0, points_csv=None, force=False, ruler_grid=None, motion_trail=None,
               som_marks=None):
    Image, ImageDraw, ImageFont = imaging()
    if not 1 <= columns <= 12 or not 32 <= width <= 4096:
        raise ValueError('Choose 1..12 columns and a cell width of 32..4096 pixels')
    if ruler_grid is not None and int(ruler_grid) < 16:
        raise ValueError('--ruler-grid step must be >= 16 pixels')
    source, folder = Path(manifest).resolve(), Path(output).resolve()
    records = json.loads(source.read_text(encoding='utf-8'))['frames']
    if not records:
        raise ValueError('Frame manifest is empty')
    overlays, input_paths = {}, [source]
    loaded_som_marks = []
    if som_marks:
        som_path = Path(som_marks).resolve()
        input_paths.append(som_path)
        loaded_som_marks = _load_som_marks(som_path)
    trail_pts = []
    if motion_trail:
        trail_path = Path(motion_trail).resolve()
        input_paths.append(trail_path)
        trail_pts = _parse_motion_trail_points(trail_path)
    if render_report:
        render_path = Path(render_report).resolve()
        input_paths.append(render_path)
        for sample in json.loads(render_path.read_text(encoding='utf-8'))['samples']:
            if 'png' not in sample:
                raise ValueError('Render report sample has no PNG; render with --png-dir')
            stamp = int(sample['time_ms'])
            if stamp in overlays:
                raise ValueError('Duplicate timestamps in render report')
            overlays[stamp] = path_from(sample['png'], render_path.parent)
    landmarks = {}
    if points_csv:
        points_path = Path(points_csv).resolve()
        input_paths.append(points_path)
        with points_path.open(encoding='utf-8-sig', newline='') as handle:
            for point in csv.DictReader(handle):
                if (point.get('status', '').strip() or 'measured') != 'measured':
                    continue
                landmarks.setdefault(int(point['frame_index_0based']), []).append(
                    (point['point_id'], float(point['x']), float(point['y'])))
    prepared, native_size = [], None
    for record in records:
        raw_path = path_from(record['file'], source.parent)
        frame = int(record['frame_index_0based'])
        if frame < 0:
            raise ValueError('Frame index must be nonnegative')
        stamp, ass_stamp, time_method = frame_time(record, ass_offset_ms)
        matched_ass_stamp = ass_stamp
        overlay_path = None
        if render_report:
            rounded_target = record.get('pts_ms_rounded')
            if rounded_target is not None:
                rounded_target = int(rounded_target) + int(ass_offset_ms)
            matched_ass_stamp, overlay_path = _match_overlay_timestamp(
                overlays, ass_stamp, rounded_ms=rounded_target, tolerance_ms=1
            )
            if overlay_path is None:
                raise ValueError(
                    f'No ASS render timestamp within ±1 ms of {ass_stamp} ms for frame {frame}; supply the correct offset/render'
                )
        if record.get('overlay'):
            if render_report:
                raise ValueError('Use either frame.overlay or --render-report, not both')
            overlay_path = path_from(record['overlay'], source.parent)
        input_paths.append(raw_path)
        with Image.open(raw_path) as raw:
            if native_size is None: native_size = raw.size
            if raw.size != native_size:
                raise ValueError('Mixed frame dimensions; normalize explicitly before comparing')
        if overlay_path:
            input_paths.append(overlay_path)
            with Image.open(overlay_path) as overlay:
                if overlay.size != native_size:
                    raise ValueError('Overlay and raw dimensions differ; refusing to resize silently')
        prepared.append({'record': record, 'frame': frame, 'stamp': stamp, 'ass_stamp': ass_stamp,
                         'matched_ass_stamp': matched_ass_stamp, 'time_method': time_method,
                         'raw': raw_path, 'overlay': overlay_path})
    if len({row['frame'] for row in prepared}) != len(prepared):
        raise ValueError('Duplicate frame indices in manifest')
    crop = checked_roi(parse_roi_spec(roi), native_size)
    want_scaffold = (ruler_grid is not None) or bool(trail_pts) or bool(loaded_som_marks)
    outputs = [folder/'sheet.png', folder/'evidence.json']
    if want_scaffold:
        outputs.append(folder/'sheet_scaffold.png')
    outputs += [folder/f"composite_{i:04d}_{row['frame']:06d}.png" for i,row in enumerate(prepared) if row['overlay']]
    preflight(outputs, input_paths, force)
    crop_width, crop_height = crop[2]-crop[0], crop[3]-crop[1]
    height = max(1, round(crop_height * width/crop_width))
    panels = 2 if any(row['overlay'] for row in prepared) else 1
    columns = min(columns, len(prepared))
    rows = (len(prepared)+columns-1)//columns
    tile_height, tile_width = 28 + panels*(height+20), width
    if columns*tile_width*rows*tile_height > 80_000_000:
        raise ValueError('Evidence sheet too large; use a tighter ROI or fewer frames per sheet')
    sheet = Image.new('RGB', (columns*tile_width, rows*tile_height), '#171b22')
    draw = ImageDraw.Draw(sheet)
    scaffold_sheet = Image.new('RGB', (columns*tile_width, rows*tile_height), '#171b22') if want_scaffold else None
    scaffold_draw = ImageDraw.Draw(scaffold_sheet) if scaffold_sheet is not None else None
    font = ImageFont.load_default()
    mapping = []
    folder.mkdir(parents=True, exist_ok=True)
    for i, row in enumerate(prepared):
        left, top = i % columns * tile_width, i // columns * tile_height
        hdr_txt = f"f{row['frame']} | PTS {row['stamp']} ms | ASS {row['ass_stamp']} ms"
        draw.text((left+4, top+4), hdr_txt, fill='white', font=font)
        if scaffold_draw is not None:
            scaffold_draw.text((left+4, top+4), hdr_txt, fill='white', font=font)
        with Image.open(row['raw']) as image:
            raw = image.convert('RGBA')
        views = [('raw', raw)]
        if row['overlay']:
            with Image.open(row['overlay']) as image:
                overlay = image.convert('RGBA')
            composite = Image.alpha_composite(raw, overlay)
            composite.save(folder/f"composite_{i:04d}_{row['frame']:06d}.png")
            views.append(('candidate composite', composite))
        elif panels == 2:
            views.append(('no overlay', raw))
        for panel, (label, image) in enumerate(views):
            y = top+28+panel*(height+20)
            thumb = image.crop(crop).resize((width, height), getattr(Image, 'Resampling', Image).LANCZOS).convert('RGB')
            sx, sy = width / crop_width, height / crop_height
            if scaffold_sheet is not None:
                sc_thumb = thumb.copy()
                if ruler_grid is not None:
                    sc_thumb = _draw_ruler_grid_on_image(sc_thumb, step_px=ruler_grid, crop_origin=(crop[0], crop[1]), scale=(sx, sy))
                if trail_pts and (panel == len(views) - 1) and i == 0:
                    sc_thumb = _draw_motion_trail_on_image(sc_thumb, trail_pts, crop_origin=(crop[0], crop[1]), scale=(sx, sy))
                if loaded_som_marks and (panel == len(views) - 1):
                    sc_thumb = _draw_som_marks_on_image(sc_thumb, loaded_som_marks, crop_origin=(crop[0], crop[1]), scale=(sx, sy))
                scaffold_sheet.paste(sc_thumb, (left, y))
                scaffold_draw.text((left+4, y+height+2), label, fill='white', font=font)
            marker = ImageDraw.Draw(thumb)
            for name, x, py in landmarks.get(row['frame'], []):
                if not (crop[0] <= x < crop[2] and crop[1] <= py < crop[3]): continue
                tx = (x-crop[0]+.5)*width/crop_width-.5
                ty = (py-crop[1]+.5)*height/crop_height-.5
                marker.line((tx-5,ty,tx+5,ty),fill='#00ffb4',width=1)
                marker.line((tx,ty-5,tx,ty+5),fill='#00ffb4',width=1)
                marker.text((tx+5,ty+2),name,fill='#00ffb4',font=font)
            sheet.paste(thumb, (left, y))
            draw.text((left+4,y+height+2),label,fill='white',font=font)
            entry = {'frame_index_0based':row['frame'],'pts_ms_text':str(row['stamp']),
                     'ass_render_time_ms':row['ass_stamp'],'timestamp_method':row['time_method'],'panel':label,
                     'sheet_content_box':[left,y,left+width,y+height],
                     'native_crop_box':list(crop),'scale_native_to_sheet':[width/crop_width,height/crop_height],
                     'raw_file':str(row['raw']),'overlay_file':str(row['overlay']) if row['overlay'] else None}
            if render_report and row['matched_ass_stamp'] is not None:
                entry['ass_render_time_matched_ms'] = row['matched_ass_stamp']
                if row['matched_ass_stamp'] != row['ass_stamp']:
                    entry['ass_render_time_delta_ms'] = row['matched_ass_stamp'] - row['ass_stamp']
            mapping.append(entry)
    sheet.save(folder/'sheet.png')
    scaffold_path = None
    if scaffold_sheet is not None:
        scaffold_path = folder/'sheet_scaffold.png'
        scaffold_sheet.save(scaffold_path)
    report = {'schema':'ass-studio.evidence.v1','manifest':str(source),
              'manifest_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
              'native_size':list(native_size),'ass_offset_ms':ass_offset_ms,
              'ruler_grid_px':int(ruler_grid) if ruler_grid is not None else None,
              'motion_trail_points':len(trail_pts),
              'som_marks_count':len(loaded_som_marks),
              'sheet':str(folder/'sheet.png'),
              'scaffold_sheet':str(scaffold_path) if scaffold_path is not None else None,
              'panels':mapping,
              'coordinate_convention':'zero-based pixel centers; panel boxes are pixel-edge bounds',
              'coordinate_inverse':'native_x = crop_left + (sheet_x - panel_left + 0.5) / scale_x - 0.5; same for y',
              'limits':'PNG-space alpha composite. Not a proof of player YCbCr pipeline or visual accuracy. Thumbnail coordinates require the saved crop/scale mapping.'}
    (folder/'evidence.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return report


def _compute_hf_grain(img_a, img_b, crop, sigma=1.5):
    np = _numpy()
    cv2 = _cv2()
    width, height = img_a.size
    left, top, right, bottom = crop
    roi_w, roi_h = right - left, bottom - top
    ring_px = max(8, min(32, max(roi_w, roi_h) // 8))
    pad = int(math.ceil(5 * sigma))
    x0 = max(0, left - ring_px - pad)
    y0 = max(0, top - ring_px - pad)
    x1 = min(width, right + ring_px + pad)
    y1 = min(height, bottom + ring_px + pad)

    patch_w, patch_h = x1 - x0, y1 - y0
    roi_mask = np.zeros((patch_h, patch_w), dtype=bool)
    roi_mask[top - y0:bottom - y0, left - x0:right - x0] = True
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * ring_px + 1, 2 * ring_px + 1))
    dilated = cv2.dilate(roi_mask.astype(np.uint8), kernel) > 0
    ring_mask = dilated & (~roi_mask)

    def measure(image):
        rgba = np.asarray(image.crop((x0, y0, x1, y1)).convert('RGBA'), dtype=np.float32)
        alpha = rgba[:, :, 3:4] / 255.0
        rgb = rgba[:, :, :3] * alpha
        blurred = cv2.GaussianBlur(rgb, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT_101)
        hf_rgb = rgb - blurred
        hf_luma = 0.2126 * hf_rgb[:, :, 0] + 0.7152 * hf_rgb[:, :, 1] + 0.0722 * hf_rgb[:, :, 2]
        roi_vals = hf_luma[roi_mask]
        roi_std = float(np.std(roi_vals))
        roi_rgb_std = [float(np.std(hf_rgb[:, :, c][roi_mask])) for c in range(3)]
        if int(ring_mask.sum()) == 0:
            bg_std = None
            bg_rgb_std = None
            ratio = None
        else:
            bg_vals = hf_luma[ring_mask]
            bg_std = float(np.std(bg_vals))
            bg_rgb_std = [float(np.std(hf_rgb[:, :, c][ring_mask])) for c in range(3)]
            ratio = float(roi_std / bg_std) if bg_std > 1e-12 else None
        return {
            'roi_std': roi_std,
            'roi_rgb_std': roi_rgb_std,
            'bg_ring_std': bg_std,
            'bg_ring_rgb_std': bg_rgb_std,
            'roi_to_bg_ratio': ratio,
        }

    stats_a = measure(img_a)
    stats_b = measure(img_b)
    result = {
        'sigma': float(sigma),
        'ring_px': int(ring_px),
        'roi_pixels': int(roi_mask.sum()),
        'bg_ring_pixels': int(ring_mask.sum()),
        'before': stats_a,
        'after': stats_b,
        'delta_roi_std': float(stats_b['roi_std'] - stats_a['roi_std']),
        'after_to_before_ratio': float(stats_b['roi_std'] / stats_a['roi_std']) if stats_a['roi_std'] > 1e-12 else None,
    }
    if result['bg_ring_pixels'] == 0:
        result['warning'] = 'ROI spans full frame; dilated background ring is empty.'
    return result


def _save_native_crop_panel(img_a, img_b, left_rgba, right_rgba, heat_u8, crop, out_path):
    Image, ImageDraw, ImageFont = imaging()
    width, height = img_a.size
    crop_w, crop_h = crop[2] - crop[0], crop[3] - crop[1]
    thumb_w = min(480, width)
    thumb_h = max(1, round(height * thumb_w / width))
    gap = 8
    header_h = 20

    def flatten(rgba_img):
        bg = Image.new('RGBA', rgba_img.size, (23, 27, 34, 255))
        return Image.alpha_composite(bg, rgba_img.convert('RGBA')).convert('RGB')

    resample = getattr(Image, 'Resampling', Image).LANCZOS
    ov_a = flatten(img_a).resize((thumb_w, thumb_h), resample)
    ov_b = flatten(img_b).resize((thumb_w, thumb_h), resample)
    sx, sy = thumb_w / width, thumb_h / height
    box = [crop[0] * sx, crop[1] * sy, max(crop[0] * sx, crop[2] * sx - 1), max(crop[1] * sy, crop[3] * sy - 1)]
    for ov in (ov_a, ov_b):
        ImageDraw.Draw(ov).rectangle(box, outline='#00ffb4', width=1)

    nat_a = flatten(left_rgba)
    nat_b = flatten(right_rgba)
    nat_d = Image.fromarray(heat_u8, mode='L').convert('RGB')

    top_row_w = thumb_w * 2 + gap * 3
    bot_row_w = crop_w * 3 + gap * 4
    panel_w = max(top_row_w, bot_row_w)
    panel_h = gap + header_h + thumb_h + gap + header_h + crop_h + gap
    if panel_w * panel_h > 80_000_000:
        raise ValueError('Native crop panel exceeds 80M pixels; use a tighter ROI')

    panel = Image.new('RGB', (panel_w, panel_h), '#171b22')
    draw = ImageDraw.Draw(panel)
    font = ImageFont.load_default()

    y_top = gap
    for i, (label, tile) in enumerate([('overview before', ov_a), ('overview after', ov_b)]):
        x = gap + i * (thumb_w + gap)
        draw.text((x, y_top + 2), label, fill='white', font=font)
        panel.paste(tile, (x, y_top + header_h))

    y_bot = y_top + header_h + thumb_h + gap
    for i, (label, tile) in enumerate([
        (f'native 1:1 before ({crop_w}x{crop_h})', nat_a),
        ('native 1:1 after', nat_b),
        ('native 1:1 diff 8x', nat_d),
    ]):
        x = gap + i * (crop_w + gap)
        draw.text((x, y_bot + 2), label, fill='white', font=font)
        panel.paste(tile, (x, y_bot + header_h))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    panel.save(out_path)
    return {
        'path': str(out_path),
        'native_crop_size': [crop_w, crop_h],
        'native_crop_box': list(crop),
        'overview_size': [thumb_w, thumb_h],
        'panel_size': [panel_w, panel_h],
    }


def _srgb_to_linear_scalar(c):
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rgb_to_oklab(r, g, b):
    """Convert 8-bit sRGB (0..255) to Björn Ottosson OKLab (L, a, b) — Public Domain."""
    rl = _srgb_to_linear_scalar(r / 255.0)
    gl = _srgb_to_linear_scalar(g / 255.0)
    bl = _srgb_to_linear_scalar(b / 255.0)
    l = 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl
    m = 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl
    s = 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl
    l_ = math.copysign(abs(l) ** (1.0 / 3.0), l)
    m_ = math.copysign(abs(m) ** (1.0 / 3.0), m)
    s_ = math.copysign(abs(s) ** (1.0 / 3.0), s)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    A = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    B = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return (L, A, B)


def wcag_contrast_ratio(rgb1, rgb2):
    """WCAG 2.2 relative luminance contrast ratio (1.0..21.0)."""
    def rel_lum(rgb):
        r, g, b = (_srgb_to_linear_scalar(c / 255.0) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    l1, l2 = rel_lum(rgb1), rel_lum(rgb2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def oklab_pair_metrics(fg_rgb, bg_rgb):
    """Return OKLab delta_L, delta_E, and WCAG 2.2 contrast ratio for two 8-bit RGB triples."""
    L1, a1, b1 = rgb_to_oklab(*fg_rgb)
    L2, a2, b2 = rgb_to_oklab(*bg_rgb)
    dL = abs(L1 - L2)
    dE = math.sqrt((L1 - L2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)
    return {
        'delta_L': round(dL, 4),
        'delta_E_ok': round(dE, 4),
        'wcag_ratio': round(wcag_contrast_ratio(fg_rgb, bg_rgb), 3),
        'fg_oklab': [round(L1, 4), round(a1, 4), round(b1, 4)],
        'bg_oklab': [round(L2, 4), round(a2, 4), round(b2, 4)],
    }


def readability_check(overlay_png, background_png, roi=None, min_delta_l=0.35, ring_px=6):
    """Two-layer perceptual OKLab readability check (core vs border, and outer sign vs background ring)."""
    Image, _, _ = imaging()
    np = _numpy()
    ov_path = Path(overlay_png).resolve()
    bg_path = Path(background_png).resolve()
    with Image.open(ov_path) as ov_im, Image.open(bg_path) as bg_im:
        if ov_im.size != bg_im.size:
            raise ValueError('Overlay and background dimensions differ')
        w, h = ov_im.size
        ov = np.asarray(ov_im.convert('RGBA'), dtype=np.float32)
        bg = np.asarray(bg_im.convert('RGB'), dtype=np.float32)

    alpha = ov[:, :, 3] / 255.0
    if roi is not None:
        left, top, right, bottom = checked_roi(parse_roi_spec(roi), (w, h))
    else:
        ys, xs = np.nonzero(alpha > 0.05)
        if ys.size == 0:
            return {
                'schema': 'ass-studio.readability.v1',
                'overlay': str(ov_path),
                'background': str(bg_path),
                'visible_pixels': 0,
                'passed': False,
                'warnings': ['Overlay contains no visible pixels (alpha > 0.05).'],
            }
        pad = max(8, int(ring_px) + 4)
        left = max(0, int(xs.min()) - pad)
        top = max(0, int(ys.min()) - pad)
        right = min(w, int(xs.max()) + 1 + pad)
        bottom = min(h, int(ys.max()) + 1 + pad)

    sub_ov = ov[top:bottom, left:right]
    sub_bg = bg[top:bottom, left:right]
    sub_a = sub_ov[:, :, 3] / 255.0
    fg_mask = sub_a >= 0.50
    if not fg_mask.any():
        fg_mask = sub_a > 0.05
    if not fg_mask.any():
        return {
            'schema': 'ass-studio.readability.v1',
            'overlay': str(ov_path),
            'background': str(bg_path),
            'roi_box': [left, top, right, bottom],
            'visible_pixels': 0,
            'passed': False,
            'warnings': ['No visible foreground pixels inside ROI.'],
        }

    # Build adjacent background ring around foreground without requiring OpenCV.
    def _dilate_box(mask, radius):
        out = mask.copy()
        rh, rw = mask.shape
        for dy in range(-radius, radius + 1):
            y0_src = max(0, -dy)
            y1_src = min(rh, rh - dy)
            y0_dst = max(0, dy)
            y1_dst = min(rh, rh + dy)
            if y0_src < y1_src and y0_dst < y1_dst:
                shifted = np.zeros_like(mask)
                shifted[y0_dst:y1_dst, :] = mask[y0_src:y1_src, :]
                out |= shifted
        out2 = out.copy()
        for dx in range(-radius, radius + 1):
            x0_src = max(0, -dx)
            x1_src = min(rw, rw - dx)
            x0_dst = max(0, dx)
            x1_dst = min(rw, rw + dx)
            if x0_src < x1_src and x0_dst < x1_dst:
                shifted = np.zeros_like(out)
                shifted[:, x0_dst:x1_dst] = out[:, x0_src:x1_src]
                out2 |= shifted
        return out2

    def _erode_box(mask, radius):
        return ~_dilate_box(~mask, radius)

    r_px = max(2, min(16, int(ring_px)))
    dilated = _dilate_box(fg_mask, r_px)
    bg_ring = dilated & (~fg_mask)
    if not bg_ring.any():
        bg_ring = ~fg_mask

    core_mask = _erode_box(fg_mask, 2)
    border_mask = fg_mask & (~core_mask)

    fg_rgb_all = sub_ov[:, :, :3][fg_mask]
    bg_rgb_ring = sub_bg[bg_ring] if bg_ring.any() else sub_bg.reshape(-1, 3)

    fg_med = tuple(float(np.median(fg_rgb_all[:, c])) for c in range(3))
    bg_med = tuple(float(np.median(bg_rgb_ring[:, c])) for c in range(3))
    bg_p10 = tuple(float(np.percentile(bg_rgb_ring[:, c], 10)) for c in range(3))
    bg_p90 = tuple(float(np.percentile(bg_rgb_ring[:, c], 90)) for c in range(3))

    outer_med = oklab_pair_metrics(fg_med, bg_med)
    outer_dark = oklab_pair_metrics(fg_med, bg_p10)
    outer_bright = oklab_pair_metrics(fg_med, bg_p90)
    worst_bg_dL = min(outer_med['delta_L'], outer_dark['delta_L'], outer_bright['delta_L'])

    core_vs_border = None
    if core_mask.any() and border_mask.any():
        core_med = tuple(float(np.median(sub_ov[:, :, :3][core_mask][:, c])) for c in range(3))
        bord_med = tuple(float(np.median(sub_ov[:, :, :3][border_mask][:, c])) for c in range(3))
        core_vs_border = oklab_pair_metrics(core_med, bord_med)
        border_vs_bg = oklab_pair_metrics(bord_med, bg_med)
    else:
        border_vs_bg = outer_med

    effective_dL = max(
        outer_med['delta_L'],
        min(core_vs_border['delta_L'], border_vs_bg['delta_L']) if core_vs_border else 0.0,
    )
    warnings = []
    if effective_dL < float(min_delta_l):
        warnings.append(
            f'Low perceptual contrast: effective OKLab delta_L={effective_dL:.3f} < {float(min_delta_l):.3f}.'
        )
    if worst_bg_dL < float(min_delta_l) * 0.7:
        warnings.append(
            f'Busy background risk: worst-case ring OKLab delta_L={worst_bg_dL:.3f} (check border/glow separation).'
        )

    return {
        'schema': 'ass-studio.readability.v1',
        'overlay': str(ov_path),
        'background': str(bg_path),
        'roi_box': [left, top, right, bottom],
        'visible_pixels': int(fg_mask.sum()),
        'ring_pixels': int(bg_ring.sum()),
        'min_delta_l_threshold': float(min_delta_l),
        'effective_delta_l': round(float(effective_dL), 4),
        'worst_ring_delta_l': round(float(worst_bg_dL), 4),
        'sign_vs_bg_median': outer_med,
        'core_vs_border': core_vs_border,
        'border_vs_bg_median': border_vs_bg,
        'passed': bool(effective_dL >= float(min_delta_l)),
        'warnings': warnings,
    }


def _auto_detect_roi(img_a, img_b, pad=24):
    """ViCrop-style auto ROI detection from nonzero alpha or inter-image difference."""
    np = _numpy()
    w, h = img_a.size
    a = np.asarray(img_a.convert('RGBA'), dtype=np.float32) / 255.0
    b = np.asarray(img_b.convert('RGBA'), dtype=np.float32) / 255.0
    pa = a[:, :, :3] * a[:, :, 3:4]
    pb = b[:, :, :3] * b[:, :, 3:4]
    diff_mask = np.abs(pa - pb).max(axis=2) > (0.5 / 255.0)
    alpha_mask = (a[:, :, 3] > 0.02) | (b[:, :, 3] > 0.02)
    mask = diff_mask if diff_mask.any() else (alpha_mask if alpha_mask.any() and not alpha_mask.all() else None)
    if mask is None or not mask.any():
        return (0, 0, w, h)
    ys, xs = np.nonzero(mask)
    left = max(0, int(xs.min()) - pad)
    top = max(0, int(ys.min()) - pad)
    right = min(w, int(xs.max()) + 1 + pad)
    bottom = min(h, int(ys.max()) + 1 + pad)
    return (left, top, right, bottom)


def _rgb_array_to_oklab(rgb_u8):
    """Vectorized sRGB [..., 3] (0..255) -> OKLab [..., 3]."""
    np = _numpy()
    c = np.clip(rgb_u8.astype(np.float64) / 255.0, 0.0, 1.0)
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_ = np.cbrt(l)
    m_ = np.cbrt(m)
    s_ = np.cbrt(s)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    A = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    B = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return np.stack([L, A, B], axis=-1)


def _compute_compare_metrics(left_rgba, right_rgba, changed_mask):
    """Compute quantitative alignment & color metrics: shift_px, iou_mask, delta_e_oklab_p50/p95."""
    np = _numpy()
    arr_a = np.asarray(left_rgba, dtype=np.float64)
    arr_b = np.asarray(right_rgba, dtype=np.float64)
    alpha_a = arr_a[:, :, 3]
    alpha_b = arr_b[:, :, 3]
    has_transparency = bool((alpha_a < 250.0).any() or (alpha_b < 250.0).any())

    luma_a = 0.2126 * arr_a[:, :, 0] + 0.7152 * arr_a[:, :, 1] + 0.0722 * arr_a[:, :, 2]
    luma_b = 0.2126 * arr_b[:, :, 0] + 0.7152 * arr_b[:, :, 1] + 0.0722 * arr_b[:, :, 2]

    if has_transparency:
        mask_a = alpha_a > 10.0
        mask_b = alpha_b > 10.0
        sig_a = (0.5 * alpha_a + 0.5 * (luma_a * alpha_a / 255.0)).astype(np.float32)
        sig_b = (0.5 * alpha_b + 0.5 * (luma_b * alpha_b / 255.0)).astype(np.float32)
    else:
        bg_a = float(np.median(luma_a))
        bg_b = float(np.median(luma_b))
        mask_a = np.abs(luma_a - bg_a) > 12.0
        mask_b = np.abs(luma_b - bg_b) > 12.0
        sig_a = luma_a.astype(np.float32)
        sig_b = luma_b.astype(np.float32)

    union = mask_a | mask_b
    union_cnt = int(union.sum())
    iou_mask = float((mask_a & mask_b).sum() / union_cnt) if union_cnt > 0 else None

    dx, dy, shift_method = 0.0, 0.0, 'none'
    try:
        cv2 = _cv2()
    except ImportError:
        cv2 = None
    if cv2 is not None and min(sig_a.shape) >= 4 and float(sig_a.std()) > 1e-4 and float(sig_b.std()) > 1e-4:
        (cdx, cdy), resp = cv2.phaseCorrelate(sig_a, sig_b)
        if math.isfinite(cdx) and math.isfinite(cdy) and float(resp) > 0.05:
            dx, dy, shift_method = float(cdx), float(cdy), 'phase_correlate'
    if shift_method == 'none' and bool(mask_a.any()) and bool(mask_b.any()):
        wa = np.where(mask_a, np.maximum(sig_a, 1.0), 0.0)
        wb = np.where(mask_b, np.maximum(sig_b, 1.0), 0.0)
        ys, xs = np.indices(sig_a.shape, dtype=np.float64)
        cxa, cya = float((xs * wa).sum() / wa.sum()), float((ys * wa).sum() / wa.sum())
        cxb, cyb = float((xs * wb).sum() / wb.sum()), float((ys * wb).sum() / wb.sum())
        dx, dy, shift_method = cxb - cxa, cyb - cya, 'centroid'

    eval_mask = union | changed_mask
    if bool(eval_mask.any()):
        # Composite onto mid-gray when comparing transparent renders so RGB in alpha=0 never distorts OKLab
        if has_transparency:
            aa = (alpha_a / 255.0)[..., None]
            ab = (alpha_b / 255.0)[..., None]
            comp_a = arr_a[:, :, :3] * aa + 128.0 * (1.0 - aa)
            comp_b = arr_b[:, :, :3] * ab + 128.0 * (1.0 - ab)
        else:
            comp_a = arr_a[:, :, :3]
            comp_b = arr_b[:, :, :3]
        ok_a = _rgb_array_to_oklab(comp_a)[eval_mask]
        ok_b = _rgb_array_to_oklab(comp_b)[eval_mask]
        de = np.linalg.norm(ok_a - ok_b, axis=-1)
        de_p50 = float(np.percentile(de, 50))
        de_p95 = float(np.percentile(de, 95))
    else:
        de_p50 = 0.0
        de_p95 = 0.0

    return {
        'shift_px': {'dx': round(dx, 3), 'dy': round(dy, 3), 'method': shift_method},
        'iou_mask': round(iou_mask, 4) if iou_mask is not None else None,
        'delta_e_oklab_p50': round(de_p50, 4),
        'delta_e_oklab_p95': round(de_p95, 4),
    }


def compare_images(before, after, output, roi=None, force=False, hf_grain=False, native_crop=None,
                   auto_roi=False, ruler_grid=None, overlay_bboxes=None, som_marks=None):
    Image, _, _ = imaging()
    np = _numpy()
    source_a, source_b, folder = Path(before).resolve(), Path(after).resolve(), Path(output).resolve()
    native_crop_path = Path(native_crop).resolve() if native_crop else None
    parsed_bboxes = [parse_roi_spec(b) for b in (overlay_bboxes or ())]
    loaded_som_marks = _load_som_marks(som_marks) if som_marks else []
    want_scaffold = (ruler_grid is not None) or bool(parsed_bboxes) or bool(loaded_som_marks)
    outputs = [folder/'difference.png', folder/'blend.png', folder/'compare.json']
    if native_crop_path is not None:
        outputs.append(native_crop_path)
    if want_scaffold:
        outputs.append(folder/'scaffold.png')
    preflight_inputs = [source_a, source_b]
    if som_marks:
        preflight_inputs.append(Path(som_marks).resolve())
    preflight(outputs, preflight_inputs, force)
    roi_box = parse_roi_spec(roi)
    with Image.open(source_a) as a, Image.open(source_b) as b:
        if a.size != b.size:
            raise ValueError('Image dimensions differ; no implicit resizing is allowed')
        if roi_box is None and auto_roi:
            roi_box = _auto_detect_roi(a, b, pad=24)
        crop = checked_roi(roi_box, a.size)
        left, right = a.convert('RGBA').crop(crop), b.convert('RGBA').crop(crop)
        grain_report = _compute_hf_grain(a, b, crop, sigma=1.5) if hf_grain else None
        full_a = a.copy() if (native_crop_path is not None or want_scaffold) else None
        full_b = b.copy() if (native_crop_path is not None or want_scaffold) else None
    def premultiplied(image):
        data=np.asarray(image,dtype=float)/255
        data[:,:,:3]*=data[:,:,3:4]
        return data
    delta=np.abs(premultiplied(left)-premultiplied(right))
    per_pixel=delta.max(axis=2)
    changed=per_pixel > (0.5/255)
    heat=np.rint(np.clip(per_pixel*8,0,1)*255).astype('uint8')
    folder.mkdir(parents=True,exist_ok=True)
    Image.fromarray(heat).save(folder/'difference.png')
    Image.blend(left,right,.5).save(folder/'blend.png')
    metrics = _compute_compare_metrics(left, right, changed)
    report={'schema':'ass-studio.compare.v1','before':str(source_a),'after':str(source_b),
            'native_crop_box':list(crop),'auto_roi_used':bool(auto_roi and roi is None),
            'changed_pixels':int(changed.sum()),'roi_pixels':int(changed.size),
            'max_premultiplied_rgba_error_255':float(delta.max()*255),
            'rmse_premultiplied_rgba_255':float(np.sqrt((delta**2).mean())*255),
            'metrics':metrics,
            'limits':'Premultiplied RGBA difference, ignoring invisible RGB. Heatmap is amplified 8x; metrics measure this ROI only, not semantic correctness.'}
    if grain_report is not None:
        report['hf_grain'] = grain_report
    if native_crop_path is not None:
        report['native_crop'] = _save_native_crop_panel(full_a, full_b, left, right, heat, crop, native_crop_path)
    if want_scaffold:
        scaf_step = int(ruler_grid) if ruler_grid is not None else 100
        scaf_img = _draw_ruler_grid_on_image(
            right.convert('RGB'), step_px=scaf_step, crop_origin=(crop[0], crop[1]),
            scale=(1.0, 1.0), overlay_bboxes=parsed_bboxes,
        )
        if loaded_som_marks:
            scaf_img = _draw_som_marks_on_image(scaf_img, loaded_som_marks, crop_origin=(crop[0], crop[1]), scale=(1.0, 1.0))
        scaf_path = folder / 'scaffold.png'
        scaf_img.save(scaf_path)
        report['scaffold'] = {
            'path': str(scaf_path),
            'ruler_grid_px': scaf_step,
            'overlay_bboxes': [list(b) for b in parsed_bboxes],
            'som_marks_count': len(loaded_som_marks),
        }
    (folder/'compare.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    return report


def _head_to_premultiplied_rgba_255(head, size):
    np = _numpy()
    width, height = size
    canvas = np.zeros((height, width, 4), dtype=np.float32)
    cursor = head
    while cursor:
        z = cursor.contents
        left, top = max(z.x, 0), max(z.y, 0)
        right, bottom = min(z.x + z.w, width), min(z.y + z.h, height)
        if left < right and top < bottom and (z.color & 255) != 255:
            bitmap = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
            alpha = bitmap[top - z.y:bottom - z.y, left - z.x:right - z.x].astype(np.float32) / 255.0
            alpha *= (255 - (z.color & 255)) / 255.0
            color = np.array([(z.color >> 24) & 255, (z.color >> 16) & 255,
                              (z.color >> 8) & 255], dtype=np.float32) / 255.0
            region = canvas[top:bottom, left:right]
            region[:, :, :3] = color * alpha[:, :, None] + region[:, :, :3] * (1.0 - alpha[:, :, None])
            region[:, :, 3] = alpha + region[:, :, 3] * (1.0 - alpha)
        cursor = z.next
    return canvas * 255.0


def seam_check(ass_file, boundaries_ms, window_ms=15, size=(1920, 1080), font_dirs=(),
               roi=None, max_mae=0.5, report_path=None, force=False):
    np = _numpy()
    ass_path = Path(ass_file).resolve()
    if not ass_path.is_file():
        raise ValueError(f'ASS file does not exist: {ass_file}')
    boundaries = parse_int_list(boundaries_ms, 'boundaries-ms')
    if min(boundaries) < 0:
        raise ValueError('Boundary timestamps must be nonnegative')
    if window_ms < 1:
        raise ValueError('--window-ms must be positive')
    if not math.isfinite(max_mae) or max_mae < 0:
        raise ValueError('--max-mae must be finite and nonnegative')
    if isinstance(size, str):
        size = parse_size(size)
    crop = checked_roi(parse_roi_spec(roi), size)
    dest = Path(report_path).resolve() if report_path else None
    if dest is not None:
        preflight([dest], [ass_path], force)

    ass_tools = _sibling('ass_tools')
    libass_render = _sibling('libass_render')
    doc = ass_tools.Document.read(ass_path)
    content = ''.join(doc.lines).encode('utf-8')
    renderer = libass_render.Renderer(size, size, list(font_dirs or ()))
    results = []
    try:
        renderer.load(content)
        left, top, right, bottom = crop
        for boundary in boundaries:
            raw_before = boundary - window_ms
            t_before = max(0, raw_before)
            t_after = boundary + window_ms
            head_b, meta_b = renderer.render(t_before)
            img_b = _head_to_premultiplied_rgba_255(head_b, size)
            head_a, meta_a = renderer.render(t_after)
            img_a = _head_to_premultiplied_rgba_255(head_a, size)
            diff = np.abs(img_b - img_a)
            full_mae = float(diff.mean())
            full_max = float(diff.max())
            full_changed = int((diff.max(axis=2) > 0.5).sum())
            rdiff = diff[top:bottom, left:right]
            roi_mae = float(rdiff.mean())
            roi_max = float(rdiff.max())
            roi_changed = int((rdiff.max(axis=2) > 0.5).sum())
            passed = roi_mae <= max_mae
            results.append({
                'boundary_ms': int(boundary),
                't_before_ms': int(t_before),
                't_after_ms': int(t_after),
                'clamped_before': raw_before < 0,
                'full_frame_mae': full_mae,
                'full_frame_max_error': full_max,
                'full_frame_changed_pixels': full_changed,
                'roi_mae': roi_mae,
                'roi_max_error': roi_max,
                'roi_changed_pixels': roi_changed,
                'evaluated_mae': roi_mae,
                'max_mae': float(max_mae),
                'passed': bool(passed),
                'before_bitmap_count': int(meta_b['bitmap_count']),
                'after_bitmap_count': int(meta_a['bitmap_count']),
            })
    finally:
        renderer.close()

    report = {
        'schema': 'ass-studio.seam-check.v1',
        'ass': str(ass_path),
        'size': list(size),
        'window_ms': int(window_ms),
        'roi_box': list(crop),
        'max_mae': float(max_mae),
        'passed': all(r['passed'] for r in results),
        'failed_boundaries_ms': [r['boundary_ms'] for r in results if not r['passed']],
        'boundaries': results,
    }
    if dest is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def _fmt_ass_time(ms):
    cs = int(round(ms / 10))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f'{h}:{m:02d}:{s:02d}.{c:02d}'


def _measure_step_profile(profile):
    np = _numpy()
    peak = float(profile.max())
    if peak <= 1e-6:
        return None, peak, True
    trough = float(profile.min())
    edge_clip = trough > 0.1 * peak
    peak_indices = np.flatnonzero(profile >= peak - 1e-6)
    mid_idx = int(peak_indices[len(peak_indices) // 2])
    lo, hi = 0.1 * peak, 0.9 * peak

    def rising_width(slice_1d):
        if len(slice_1d) < 2 or slice_1d[-1] < hi or slice_1d[0] > lo:
            return None
        i_lo = int(np.argmax(slice_1d >= lo))
        i_hi = int(np.argmax(slice_1d >= hi))
        x_lo = i_lo - 1 + (lo - slice_1d[i_lo - 1]) / (slice_1d[i_lo] - slice_1d[i_lo - 1]) if i_lo > 0 and slice_1d[i_lo] > slice_1d[i_lo - 1] else float(i_lo)
        x_hi = i_hi - 1 + (hi - slice_1d[i_hi - 1]) / (slice_1d[i_hi] - slice_1d[i_hi - 1]) if i_hi > 0 and slice_1d[i_hi] > slice_1d[i_hi - 1] else float(i_hi)
        return max(0.0, float(x_hi - x_lo))

    widths = []
    wl = rising_width(profile[:mid_idx + 1])
    wr = rising_width(profile[mid_idx:][::-1])
    if wl is not None:
        widths.append(wl)
    if wr is not None:
        widths.append(wr)
    return (float(sum(widths) / len(widths)) if widths else None), peak, edge_clip


def blur_calib(blurs, playres=(1920, 1080), size=(1920, 1080), scaled_border='yes',
               bar_width=160, target_sigma=None, storage_size=None, report_path=None, force=False):
    np = _numpy()
    blur_values = sorted(set(parse_float_list(blurs, 'blurs')))
    if min(blur_values) < 0:
        raise ValueError('Blur values must be nonnegative')
    if isinstance(playres, str):
        playres = parse_size(playres)
    if isinstance(size, str):
        size = parse_size(size)
    if storage_size is None:
        storage = playres
    else:
        storage = parse_size(storage_size) if isinstance(storage_size, str) else storage_size
    if scaled_border not in ('yes', 'no'):
        raise ValueError('--scaled-border must be yes or no')
    play_w, play_h = playres
    ren_w, ren_h = size
    if bar_width < 2 or bar_width >= min(play_w, play_h) - 2:
        raise ValueError(f'--bar-width must be in [2, {min(play_w, play_h) - 3}] for playres {play_w}x{play_h}')
    if target_sigma is not None and (not math.isfinite(target_sigma) or target_sigma <= 0):
        raise ValueError('--target-sigma must be finite and positive')
    dest = Path(report_path).resolve() if report_path else None
    if dest is not None:
        preflight([dest], [], force)

    x0 = (play_w - bar_width) / 2.0
    y0 = (play_h - bar_width) / 2.0
    lines = [
        '[Script Info]',
        'ScriptType: v4.00+',
        f'PlayResX: {play_w}',
        f'PlayResY: {play_h}',
        f'ScaledBorderAndShadow: {scaled_border}',
        'WrapStyle: 2',
        '',
        '[V4+ Styles]',
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding',
        'Style: Calib,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1',
        '',
        '[Events]',
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text',
    ]
    for i, b in enumerate(blur_values):
        b_txt = f'{b:g}'
        t0, t1, t2 = _fmt_ass_time(i * 200), _fmt_ass_time(i * 200 + 100), _fmt_ass_time(i * 200 + 200)
        lines.append(f'Dialogue: 0,{t0},{t1},Calib,,0,0,0,,{{\\an7\\pos({x0:g},0)\\bord0\\shad0\\blur{b_txt}\\p1}}m 0 0 l {bar_width} 0 {bar_width} {play_h} 0 {play_h}{{\\p0}}')
        lines.append(f'Dialogue: 0,{t1},{t2},Calib,,0,0,0,,{{\\an7\\pos(0,{y0:g})\\bord0\\shad0\\blur{b_txt}\\p1}}m 0 0 l {play_w} 0 {play_w} {bar_width} 0 {bar_width}{{\\p0}}')
    ass_bytes = ('\n'.join(lines) + '\n').encode('utf-8')

    sigma_div = 2.5631
    libass_render = _sibling('libass_render')
    renderer = libass_render.Renderer(size, storage, [])
    samples = []
    warnings = []
    try:
        lib_ver = hex(renderer.a.ass_library_version())
        renderer.load(ass_bytes)
        for i, b in enumerate(blur_values):
            head_v, _ = renderer.render(i * 200 + 50)
            alpha_v = _head_to_premultiplied_rgba_255(head_v, size)[:, :, 3] / 255.0
            head_h, _ = renderer.render(i * 200 + 150)
            alpha_h = _head_to_premultiplied_rgba_255(head_h, size)[:, :, 3] / 255.0

            wx, peak_x, clip_x = _measure_step_profile(alpha_v[ren_h // 2, :])
            wy, peak_y, clip_y = _measure_step_profile(alpha_h[:, ren_w // 2])
            valid_w = [w for w in (wx, wy) if w is not None]
            w_mean = float(sum(valid_w) / len(valid_w)) if valid_w else None
            sigma_x = float(wx / sigma_div) if wx is not None else None
            sigma_y = float(wy / sigma_div) if wy is not None else None
            sigma_mean = float(w_mean / sigma_div) if w_mean is not None else None
            peak_frac = float(min(peak_x, peak_y))
            tail_overlap = peak_frac < 0.95
            edge_clip = bool(clip_x or clip_y)
            entry_warnings = []
            if tail_overlap:
                msg = f'blur={b:g}: peak dropped to {peak_frac * 100:.1f}% (<95%); thin-stroke opposing-tail overlap detected.'
                entry_warnings.append(msg)
                warnings.append(msg)
            if edge_clip:
                msg = f'blur={b:g}: blur tail reached frame edge (>10% of peak at border).'
                entry_warnings.append(msg)
                warnings.append(msg)
            samples.append({
                'blur': float(b),
                'w10_90_x_px': wx,
                'w10_90_y_px': wy,
                'w10_90_px': w_mean,
                'sigma_x_px': sigma_x,
                'sigma_y_px': sigma_y,
                'sigma_px': sigma_mean,
                'w10_90_per_blur': float(w_mean / b) if (w_mean is not None and b > 0) else None,
                'sigma_per_blur': float(sigma_mean / b) if (sigma_mean is not None and b > 0) else None,
                'peak_fraction': peak_frac,
                'peak_alpha_255': float(peak_frac * 255.0),
                'tail_overlap_warning': tail_overlap,
                'frame_edge_clipping_warning': edge_clip,
                'warnings': entry_warnings,
            })
    finally:
        renderer.close()

    clean_pos = [s for s in samples if s['blur'] > 0 and s['w10_90_px'] is not None and not s['tail_overlap_warning'] and not s['frame_edge_clipping_warning']]
    med_w_ratio = float(statistics.median(s['w10_90_per_blur'] for s in clean_pos)) if clean_pos else None
    med_s_ratio = float(statistics.median(s['sigma_per_blur'] for s in clean_pos)) if clean_pos else None

    inversion = None
    if target_sigma is not None:
        inv_warnings = []
        pool = [s for s in samples if s['sigma_px'] is not None and not s['tail_overlap_warning']]
        if not pool:
            pool = [s for s in samples if s['sigma_px'] is not None]
            inv_warnings.append('All calibration points have thin-stroke tail overlap; increase --bar-width for accuracy.')
        if not pool:
            raise ValueError('No valid calibration samples to invert --target-sigma')
        xs = np.array([s['sigma_px'] for s in pool], dtype=float)
        ys = np.array([s['blur'] for s in pool], dtype=float)
        order = np.argsort(xs)
        xs, ys = xs[order], ys[order]
        if len(xs) >= 2 and xs[0] <= target_sigma <= xs[-1]:
            rec_blur = float(np.interp(target_sigma, xs, ys))
            method = 'piecewise_linear_interpolation'
            extrapolated = False
        else:
            pos_slopes = [s['sigma_per_blur'] for s in pool if s['blur'] > 0 and s['sigma_per_blur'] and s['sigma_per_blur'] > 0]
            slope = float(statistics.median(pos_slopes)) if pos_slopes else None
            if slope is None:
                raise ValueError('Cannot extrapolate --target-sigma without a positive-blur calibration sample')
            rec_blur = float(target_sigma / slope)
            method = 'median_slope_extrapolation'
            extrapolated = True
            inv_warnings.append(f'target_sigma={target_sigma:g} is outside measured range [{xs[0]:.3f}, {xs[-1]:.3f}]; extrapolated.')
        warnings.extend(inv_warnings)
        inversion = {
            'target_sigma_px': float(target_sigma),
            'recommended_blur': rec_blur,
            'method': method,
            'extrapolated': extrapolated,
            'effective_sigma_per_blur': med_s_ratio,
            'warnings': inv_warnings,
        }

    report = {
        'schema': 'ass-studio.blur-calib.v1',
        'playres': [play_w, play_h],
        'size': [ren_w, ren_h],
        'storage_size': [storage[0], storage[1]],
        'scaled_border_and_shadow': scaled_border,
        'bar_width_playres': int(bar_width),
        'libass_version_hex': lib_ver,
        'sigma_divisor': sigma_div,
        'median_w10_90_per_blur': med_w_ratio,
        'median_sigma_per_blur': med_s_ratio,
        'samples': samples,
        'target_sigma_inversion': inversion,
        'warnings': warnings,
        'note': 'Measured empirically via libass. ScaledBorderAndShadow is written to the ASS header; in libass, \\blur scales with frame_size/storage_size.',
    }
    if dest is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def _normalize_color_matrix(color_space):
    cs = (color_space or '').strip().lower()
    if cs == 'bt709':
        return 'bt709'
    if cs in ('smpte170m', 'bt470bg', 'bt470m', 'bt601', 'fcc'):
        return 'bt601'
    return 'unknown'


def _draw_native_grid_pil(tile, rx, ry, zoom, step, draw_cls, font):
    """Draw translucent native-coordinate ruler grid onto a zoomed PIL RGB tile."""
    if step <= 0:
        return tile
    draw = draw_cls.Draw(tile)
    w, h = tile.size
    rw = max(1, w // zoom)
    rh = max(1, h // zoom)
    first_x = ((rx + step - 1) // step) * step
    for gx in range(first_x, rx + rw, step):
        lx = (gx - rx) * zoom
        if 0 <= lx < w:
            draw.line([(lx, 0), (lx, h - 1)], fill=(0, 210, 220), width=1)
            draw.text((lx + 2, 2), str(gx), fill=(255, 255, 80), font=font)
    first_y = ((ry + step - 1) // step) * step
    for gy in range(first_y, ry + rh, step):
        ly = (gy - ry) * zoom
        if 0 <= ly < h:
            draw.line([(0, ly), (w - 1, ly)], fill=(0, 210, 220), width=1)
            draw.text((2, max(2, ly + 2)), str(gy), fill=(255, 255, 80), font=font)
    return tile


def _save_audit_strip(pairs, out_path, roi=None, zoom=1, grid_step=0):
    Image, ImageDraw, ImageFont = imaging()
    gap = 8
    header_h = 20
    np = _numpy()
    z = max(1, min(8, int(zoom)))
    gstep = max(0, int(grid_step))
    rows = []
    max_row_w = 0
    clamped_roi = None
    for idx, raw_p, burn_p in pairs:
        with Image.open(raw_p) as r_im, Image.open(burn_p) as b_im:
            r_rgb = r_im.convert('RGB')
            b_rgb = b_im.convert('RGB')
            if r_rgb.size != b_rgb.size:
                raise ValueError('Audit raw and burned frame dimensions differ')
            fw, fh = r_rgb.size
            rx, ry, rw, rh = 0, 0, fw, fh
            if roi is not None:
                rx, ry, rw, rh = _clip_roi_xywh(_parse_roi_xywh_tuple(roi), fw, fh)
                clamped_roi = [rx, ry, rw, rh]
                r_rgb = r_rgb.crop((rx, ry, rx + rw, ry + rh))
                b_rgb = b_rgb.crop((rx, ry, rx + rw, ry + rh))
            diff = np.abs(np.asarray(r_rgb, dtype=np.float32) - np.asarray(b_rgb, dtype=np.float32))
            heat = np.rint(np.clip(diff.max(axis=2) * 8.0, 0, 255)).astype(np.uint8)
            d_rgb = Image.fromarray(heat, mode='L').convert('RGB')
            if z > 1:
                resample = getattr(getattr(Image, 'Resampling', Image), 'NEAREST')
                new_sz = (r_rgb.width * z, r_rgb.height * z)
                r_rgb = r_rgb.resize(new_sz, resample=resample)
                b_rgb = b_rgb.resize(new_sz, resample=resample)
                d_rgb = d_rgb.resize(new_sz, resample=resample)
            if gstep > 0:
                font_g = ImageFont.load_default()
                r_rgb = _draw_native_grid_pil(r_rgb, rx, ry, z, gstep, ImageDraw, font_g)
                b_rgb = _draw_native_grid_pil(b_rgb, rx, ry, z, gstep, ImageDraw, font_g)
            rows.append((idx, r_rgb, b_rgb, d_rgb, float(diff.mean()), float(diff.max()), clamped_roi))
            max_row_w = max(max_row_w, r_rgb.width * 3 + gap * 4)
    total_h = gap + sum(header_h + r[1].height + gap for r in rows)
    if max_row_w * total_h > 80_000_000:
        raise ValueError('Audit crop strip exceeds 80M pixels; choose fewer --audit-frames or smaller --roi/--zoom')
    strip = Image.new('RGB', (max_row_w, total_h), '#171b22')
    draw = ImageDraw.Draw(strip)
    font = ImageFont.load_default()
    y = gap
    roi_tag = f' ROI {clamped_roi[0]},{clamped_roi[1]},{clamped_roi[2]},{clamped_roi[3]}' if clamped_roi else ''
    z_tag = f' {z}x' if z > 1 else ''
    for idx, r_rgb, b_rgb, d_rgb, mae, _, _ in rows:
        w, h = r_rgb.size
        for col, (label, tile) in enumerate([
            (f'f{idx} raw{roi_tag}{z_tag}', r_rgb),
            (f'f{idx} burned{z_tag}', b_rgb),
            (f'f{idx} diff 8x (MAE {mae:.2f})', d_rgb),
        ]):
            x = gap + col * (w + gap)
            draw.text((x, y + 2), label, fill='white', font=font)
            strip.paste(tile, (x, y + header_h))
        y += header_h + h + gap
    out_path.parent.mkdir(parents=True, exist_ok=True)
    strip.save(out_path)
    return [{'frame_index_0based': int(r[0]), 'mae_rgb_255': r[4], 'max_diff_rgb_255': r[5]} for r in rows]


def _parse_fps_fraction(text):
    if not text:
        return None
    s = str(text).strip()
    if '/' in s:
        a, b = s.split('/', 1)
        try:
            fa, fb = float(a), float(b)
            if fb > 0 and fa > 0:
                return fa / fb
        except ValueError:
            return None
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def _load_frames_from_json(json_path):
    """Extract sorted unique 0-based frame indices from frames.json, auto_ribbon.json, or spline_fbf.json."""
    p = Path(json_path).resolve()
    if not p.is_file():
        raise ValueError(f'--frames-json file does not exist: {json_path}')
    data = json.loads(p.read_text(encoding='utf-8-sig'))
    rows = data.get('frames', []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    out = []
    for item in rows:
        if isinstance(item, int):
            out.append(int(item))
        elif isinstance(item, dict):
            for key in ('frame_index_0based', 'frame', 'index'):
                if key in item and item[key] is not None:
                    out.append(int(item[key]))
                    break
    out = sorted({f for f in out if f >= 0})
    if not out:
        raise ValueError(f'No valid frame indices found in --frames-json: {json_path}')
    return out


def _dedupe_unique_frames_cadence(video_path, start_frame, end_frame, roi=None, cadence_thresh=2.5):
    """Return sorted 0-based unique frame indices in [start_frame, end_frame] by mean abs RGB diff >= cadence_thresh."""
    start_f = max(0, int(start_frame))
    end_f = max(start_f, int(end_frame))
    thresh = max(0.0, float(cadence_thresh))
    if start_f == end_f:
        return [start_f]
    try:
        cv2 = _cv2()
        np = _numpy()
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            try:
                cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
                kept = []
                last_crop = None
                for fidx in range(start_f, end_f + 1):
                    ok, bgr = cap.read()
                    if not ok or bgr is None:
                        break
                    fh, fw = bgr.shape[:2]
                    if roi is not None:
                        rx, ry, rw, rh = _clip_roi_xywh(roi, fw, fh)
                        patch = bgr[ry:ry + rh, rx:rx + rw]
                    else:
                        patch = bgr
                    # Downsample large patches for fast cadence comparison
                    if patch.shape[1] > 320:
                        scale = 320.0 / patch.shape[1]
                        patch = cv2.resize(
                            patch,
                            (320, max(1, int(round(patch.shape[0] * scale)))),
                            interpolation=cv2.INTER_AREA,
                        )
                    patch_f = patch.astype(np.float32)
                    if last_crop is None:
                        kept.append(fidx)
                        last_crop = patch_f
                    else:
                        mad = float(np.mean(np.abs(patch_f - last_crop)))
                        if mad >= thresh:
                            kept.append(fidx)
                            last_crop = patch_f
                if kept:
                    return kept
            finally:
                cap.release()
    except ValueError:
        pass
    # Fallback when cv2 is unavailable: return every frame in range (capped safely)
    return list(range(start_f, end_f + 1))


def _collect_unique_frames_from_ass(ass_path, video_path, fps, roi=None, cadence_thresh=2.5, max_scan_frames=360):
    """Discover unique 0-based frame indices from ASS Dialogue timestamps (with cadence dedupe for long static spans)."""
    ass_tools = _sibling('ass_tools')
    doc = ass_tools.Document.read(ass_path)
    fps_val = float(fps) if (fps and fps > 0) else (24000.0 / 1001.0)
    starts_ms = []
    ends_ms = []
    for ev in doc.events():
        if getattr(ev, 'kind', '') != 'Dialogue':
            continue
        s_ms = ass_tools.parse_time_ms(ev.fields.get('Start', '0:00:00.00'))
        e_ms = ass_tools.parse_time_ms(ev.fields.get('End', '0:00:00.00'))
        if s_ms is not None and e_ms is not None and e_ms > s_ms:
            starts_ms.append(int(s_ms))
            ends_ms.append(int(e_ms))
    if not starts_ms:
        return [0], 'fallback_zero'
    unique_start_frames = sorted({max(0, int(round((ms / 1000.0) * fps_val))) for ms in starts_ms})
    # If the ASS is FBF (multiple start frames), inspect every unique event start frame.
    if len(unique_start_frames) >= 2:
        return unique_start_frames, 'ass_events'
    # Single span (e.g. static or \move): cadence-dedupe across the event's active frame span.
    f0 = max(0, int(round((min(starts_ms) / 1000.0) * fps_val)))
    f1 = max(f0, int(round((max(ends_ms) / 1000.0) * fps_val)) - 1)
    if f1 - f0 > max_scan_frames:
        step = max(1, (f1 - f0) // 12)
        return sorted(set(list(range(f0, f1 + 1, step)) + [f1])), 'ass_span_sampled'
    return _dedupe_unique_frames_cadence(video_path, f0, f1, roi=roi, cadence_thresh=cadence_thresh), 'ass_span_cadence'


def _save_all_unique_sheets(
    pairs,
    out_path,
    roi=None,
    zoom=None,
    grid_step=0,
    max_panels_per_sheet=16,
    columns=2,
    tile_width=320,
    force=False,
    protected=(),
):
    """Render 1..N paginated [RAW | BURN] contact sheets covering 100% of unique frames."""
    Image, ImageDraw, ImageFont = imaging()
    np = _numpy()
    if not pairs:
        raise ValueError('No frames available for --all-unique-sheet')
    per_sheet = max(1, min(48, int(max_panels_per_sheet)))
    cols = max(1, min(4, int(columns)))
    gstep = max(0, int(grid_step or 0))
    explicit_zoom = None if zoom is None else max(1, min(8, int(zoom)))
    max_sub_w = max(120, min(960, int(tile_width or 320)))

    chunks = [pairs[i:i + per_sheet] for i in range(0, len(pairs), per_sheet)]
    out_p = Path(out_path).resolve()
    suffix = out_p.suffix if out_p.suffix else '.png'
    if len(chunks) == 1:
        sheet_paths = [out_p]
    else:
        sheet_paths = [
            out_p.parent / f'{out_p.stem}_p{idx + 1:02d}{suffix}'
            for idx in range(len(chunks))
        ]
    preflight(sheet_paths, list(protected), force)

    gap = 8
    inner_gap = 4
    header_h = 20
    resample_nn = getattr(getattr(Image, 'Resampling', Image), 'NEAREST')
    resample_lz = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS')
    font = ImageFont.load_default()

    all_audit = []
    pages_meta = []
    out_p.parent.mkdir(parents=True, exist_ok=True)

    for page_idx, (chunk, page_path) in enumerate(zip(chunks, sheet_paths)):
        panels = []
        max_tile_w = 0
        max_tile_h = 0
        for fidx, raw_p, burn_p in chunk:
            with Image.open(raw_p) as r_im, Image.open(burn_p) as b_im:
                r_rgb = r_im.convert('RGB')
                b_rgb = b_im.convert('RGB')
                if r_rgb.size != b_rgb.size:
                    raise ValueError('Audit raw and burned frame dimensions differ')
                fw, fh = r_rgb.size
                rx, ry, rw, rh = 0, 0, fw, fh
                if roi is not None:
                    rx, ry, rw, rh = _clip_roi_xywh(_parse_roi_xywh_tuple(roi), fw, fh)
                    r_rgb = r_rgb.crop((rx, ry, rx + rw, ry + rh))
                    b_rgb = b_rgb.crop((rx, ry, rx + rw, ry + rh))
                diff = np.abs(np.asarray(r_rgb, dtype=np.float32) - np.asarray(b_rgb, dtype=np.float32))
                mae = float(diff.mean())
                max_d = float(diff.max())
                all_audit.append({
                    'frame_index_0based': int(fidx),
                    'mae_rgb_255': mae,
                    'max_diff_rgb_255': max_d,
                })
                if explicit_zoom is not None and explicit_zoom > 1:
                    tw, th = r_rgb.width * explicit_zoom, r_rgb.height * explicit_zoom
                    r_rgb = r_rgb.resize((tw, th), resample=resample_nn)
                    b_rgb = b_rgb.resize((tw, th), resample=resample_nn)
                    eff_z = explicit_zoom
                else:
                    # Tier-1 overview budget: keep each sub-tile crisp and compact (default <= 320px wide) unless zoom was explicitly requested.
                    if r_rgb.width > max_sub_w:
                        scale = max_sub_w / float(r_rgb.width)
                        tw = max_sub_w
                        th = max(1, int(round(r_rgb.height * scale)))
                        r_rgb = r_rgb.resize((tw, th), resample=resample_lz)
                        b_rgb = b_rgb.resize((tw, th), resample=resample_lz)
                    eff_z = 1
                if gstep > 0 and eff_z >= 1 and r_rgb.width == rw * eff_z:
                    r_rgb = _draw_native_grid_pil(r_rgb, rx, ry, eff_z, gstep, ImageDraw, font)
                    b_rgb = _draw_native_grid_pil(b_rgb, rx, ry, eff_z, gstep, ImageDraw, font)
                panels.append((int(fidx), r_rgb, b_rgb, mae))
                max_tile_w = max(max_tile_w, r_rgb.width)
                max_tile_h = max(max_tile_h, r_rgb.height)

        page_cols = min(cols, len(panels))
        page_rows = (len(panels) + page_cols - 1) // page_cols
        panel_w = max_tile_w * 2 + inner_gap
        panel_h = header_h + max_tile_h
        canvas_w = gap + page_cols * (panel_w + gap)
        canvas_h = gap + page_rows * (panel_h + gap)
        if canvas_w * canvas_h > 80_000_000:
            shrink = math.sqrt(75_000_000.0 / float(canvas_w * canvas_h))
            max_tile_w = max(32, int(max_tile_w * shrink))
            max_tile_h = max(32, int(max_tile_h * shrink))
            resized = []
            for fidx, r_rgb, b_rgb, mae in panels:
                r_s = r_rgb.resize((max_tile_w, max_tile_h), resample=resample_lz)
                b_s = b_rgb.resize((max_tile_w, max_tile_h), resample=resample_lz)
                resized.append((fidx, r_s, b_s, mae))
            panels = resized
            panel_w = max_tile_w * 2 + inner_gap
            panel_h = header_h + max_tile_h
            canvas_w = gap + page_cols * (panel_w + gap)
            canvas_h = gap + page_rows * (panel_h + gap)

        canvas = Image.new('RGB', (canvas_w, canvas_h), '#171b22')
        draw = ImageDraw.Draw(canvas)
        for i, (fidx, r_rgb, b_rgb, mae) in enumerate(panels):
            c = i % page_cols
            r = i // page_cols
            px = gap + c * (panel_w + gap)
            py = gap + r * (panel_h + gap)
            draw.rectangle((px - 1, py - 1, px + panel_w, py + panel_h), outline='#2d3748', width=1)
            draw.text((px + 3, py + 3), f'f{fidx} RAW', fill='#cbd5e1', font=font)
            draw.text((px + max_tile_w + inner_gap + 3, py + 3), f'f{fidx} BURN (MAE {mae:.2f})', fill='#7dd3fc', font=font)
            canvas.paste(r_rgb, (px, py + header_h))
            canvas.paste(b_rgb, (px + max_tile_w + inner_gap, py + header_h))
        canvas.save(page_path)
        pages_meta.append({
            'path': str(page_path),
            'page': page_idx + 1,
            'total_pages': len(chunks),
            'frames': [p[0] for p in panels],
            'size': [int(canvas_w), int(canvas_h)],
        })

    return {
        'sheets': [p['path'] for p in pages_meta],
        'pages': pages_meta,
        'audit_records': all_audit,
    }


def preview_burn(ass_file, video, out=None, font_dir=None, audit_frames=None, crop_out=None,
                 matrix='auto', force=False, tonemap='off', tonemap_npl=100,
                 roi=None, zoom=None, grid_step=0, all_unique_sheet=None,
                 frames_json=None, frame_range=None, cadence_thresh=2.5,
                 max_panels_per_sheet=16, sheet_cols=2, tile_width=320,
                 diagnose=False, target_box=None):
    ass_path = Path(ass_file).resolve()
    video_path = Path(video).resolve()
    out_path = Path(out).resolve() if out else None
    font_dir_path = Path(font_dir).resolve() if font_dir else None
    crop_out_path = Path(crop_out).resolve() if crop_out else None
    all_unique_path = Path(all_unique_sheet).resolve() if all_unique_sheet else None
    parsed_target_box = list(_parse_roi_xywh_tuple(target_box)) if target_box is not None else None
    want_diagnose = bool(diagnose or parsed_target_box is not None)

    if out_path is None and crop_out_path is None and all_unique_path is None and not want_diagnose:
        raise ValueError('preview-burn requires --out <preview.mp4>, --crop-out <audit.png>, --all-unique-sheet <sheet.png>, or --diagnose')
    if not ass_path.is_file():
        raise ValueError(f'ASS file does not exist: {ass_file}')
    if not video_path.is_file():
        raise ValueError(f'Video file does not exist: {video}')
    if font_dir_path is not None and not font_dir_path.is_dir():
        raise ValueError(f'Font directory does not exist: {font_dir}')
    if matrix not in ('bt709', 'bt601', 'auto'):
        raise ValueError('--matrix must be bt709, bt601, or auto')
    if tonemap not in ('off', 'auto'):
        raise ValueError('--tonemap must be off or auto')
    parsed_roi = list(_parse_roi_xywh_tuple(roi)) if roi is not None else None
    eff_zoom = (2 if parsed_roi is not None else 1) if zoom is None else max(1, min(8, int(zoom)))
    eff_grid = max(0, int(grid_step or 0))

    frames_to_audit = None
    unique_frame_source = None
    if audit_frames is not None:
        frames_to_audit = sorted(set(parse_int_list(audit_frames, 'audit-frames')))
        if frames_to_audit[0] < 0:
            raise ValueError('--audit-frames must be nonnegative')
        unique_frame_source = 'audit_frames'
    elif frames_json is not None:
        frames_to_audit = _load_frames_from_json(frames_json)
        unique_frame_source = 'frames_json'
    elif (crop_out_path is not None or want_diagnose) and all_unique_path is None:
        frames_to_audit = [0]

    outputs = ([out_path] if out_path is not None else []) + ([crop_out_path] if crop_out_path is not None else [])
    protected = [ass_path, video_path] + ([font_dir_path] if font_dir_path is not None else [])
    preflight(outputs, protected, force)

    video_frames = _sibling('video_frames')
    warnings = []
    audit_records = []
    diag_records = []
    all_unique_sheets = []
    all_unique_pages = []
    tonemap_vf = None
    tmp_dir = tempfile.TemporaryDirectory(prefix='ass_preview_')
    try:
        tmp = Path(tmp_dir.name)
        vid_ext = video_path.suffix if re.fullmatch(r'\.[A-Za-z0-9]{1,8}', video_path.suffix) else '.mp4'
        vid_link = tmp / f'video{vid_ext}'
        ass_link = tmp / 'sub.ass'
        os.symlink(video_path, vid_link)
        os.symlink(ass_path, ass_link)

        ass_filter = 'ass=sub.ass'
        if font_dir_path is not None:
            font_link = tmp / 'fonts'
            os.symlink(font_dir_path, font_link)
            ass_filter += ':fontsdir=fonts'

        try:
            meta = video_frames.probe(vid_link)
        except subprocess.CalledProcessError as exc:
            raise ValueError(f'ffprobe failed: {exc.stderr}') from exc
        v_streams = [
            s for s in meta.get('streams', [])
            if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')
        ]
        if not v_streams:
            raise ValueError('No non-attached-picture video stream found in input video')
        v0 = v_streams[0]
        v_idx = int(v0.get('index', 0))
        cs = v0.get('color_space')
        cp = v0.get('color_primaries')
        ct = v0.get('color_transfer')
        cr = v0.get('color_range')
        pix_fmt = v0.get('pix_fmt') or ''
        sar = v0.get('sample_aspect_ratio') or '1:1'
        detected = _normalize_color_matrix(cs)
        in_range = 'full' if str(cr or '').lower() in ('pc', 'jpeg', 'full') else 'tv'

        # Probe optional stream rotation metadata (90/270 degrees)
        rotation = 0
        try:
            rot_proc = subprocess.run(
                ['ffprobe', '-v', 'error', '-select_streams', str(v_idx),
                 '-show_entries', 'stream_side_data=rotation:stream_tags=rotate',
                 '-of', 'default=noprint_wrappers=1:nokey=1', str(vid_link)],
                capture_output=True, text=True, timeout=10,
            )
            for line in rot_proc.stdout.splitlines():
                line = line.strip()
                if line:
                    rotation = int(round(float(line)))
                    break
        except (OSError, ValueError, subprocess.TimeoutExpired):
            rotation = 0

        if in_range == 'full':
            warnings.append('Source video probes as full-range (pc); converting to limited TV range for BT.709 preview.')
        color_info = video_frames.probe_color_info(meta)
        tonemap_vf, tm_warnings = video_frames.build_hdr_tonemap_vf(color_info, tonemap=tonemap, npl=tonemap_npl)
        warnings.extend(tm_warnings)
        if pix_fmt == 'pal8':
            warnings.append('Source pixel format is pal8; converting through rgb24 before BT.709 scaling.')

        if matrix == 'auto':
            if detected == 'bt601':
                in_matrix = 'bt601'
                warnings.append('Source video probes as BT.601; using in_color_matrix=bt601 and converting to BT.709 output.')
            elif detected == 'bt709':
                in_matrix = 'bt709'
            else:
                in_matrix = 'bt709'
                warnings.append(f'Source color_space is {cs or "untagged"}; assuming bt709 input matrix.')
        else:
            in_matrix = matrix
            if detected != 'unknown' and detected != matrix:
                warnings.append(f'Color matrix mismatch: source probes as {detected} ({cs}), but --matrix={matrix} was forced.')

        pre_filters = []
        sar_m = re.fullmatch(r'(\d+):(\d+)', str(sar).strip())
        if sar_m and int(sar_m.group(1)) > 0 and int(sar_m.group(2)) > 0 and sar_m.group(1) != sar_m.group(2):
            sn, sd = int(sar_m.group(1)), int(sar_m.group(2))
            pre_filters.append(f'scale=trunc(iw*{sn}/{sd}/2)*2:trunc(ih/2)*2,setsar=1')
            warnings.append(f'Non-square SAR ({sar}) normalized to square pixels before burning ASS.')
        if abs(rotation) in (90, 270):
            warnings.append(f'Source stream carries rotation={rotation}; FFmpeg autorotate applies before ASS burn-in.')

        if tonemap_vf:
            # HDR tone-map chain already terminates in format=rgb24 before ass=sub.ass.
            to_rgb = tonemap_vf
        elif pix_fmt == 'pal8':
            to_rgb = 'format=rgb24'
        else:
            to_rgb = f'scale=in_color_matrix={in_matrix}:in_range={in_range}:out_color_matrix=bt709:out_range=full,format=rgb24'

        # Use setparams + libx264 VUI params instead of output -colorspace flags
        # (FFmpeg >= 7.1 feeds output -colorspace into libavfilter negotiation).
        vf_parts = pre_filters + [
            to_rgb,
            ass_filter,
            'scale=out_color_matrix=bt709:out_range=tv',
            'format=yuv420p',
            'setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv',
        ]
        vf = ','.join(vf_parts)

        ffmpeg_version = ''
        try:
            vp = subprocess.run(['ffmpeg', '-version'], capture_output=True, text=True, timeout=10)
            ffmpeg_version = (vp.stdout or '').splitlines()[0] if vp.stdout else ''
        except (OSError, subprocess.TimeoutExpired):
            ffmpeg_version = ''

        out_ext = (out_path.suffix if out_path is not None and re.fullmatch(r'\.[A-Za-z0-9]{1,8}', out_path.suffix) else '.mp4')
        staged_out = tmp / f'burned{out_ext}'
        cmd = [
            'ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error',
            '-i', str(vid_link.name),
            '-map', f'0:{v_idx}', '-map', '0:a?', '-sn', '-dn',
            '-vf', vf,
            '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
            '-x264-params', 'colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off',
            '-c:a', 'copy',
            '-y', str(staged_out),
        ]
        proc = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True)
        if proc.returncode != 0:
            raise ValueError('ffmpeg preview-burn failed:\n' + proc.stderr[-4000:])

        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(staged_out), str(out_path))
            burned_verify_src = out_path
        else:
            burned_verify_src = staged_out

        if all_unique_path is not None and frames_to_audit is None:
            fps_val = _parse_fps_fraction(v0.get('avg_frame_rate')) or _parse_fps_fraction(v0.get('r_frame_rate')) or (24000.0 / 1001.0)
            if frame_range is not None:
                f_start, f_end = int(frame_range[0]), int(frame_range[1])
                frames_to_audit = _dedupe_unique_frames_cadence(
                    vid_link, f_start, f_end, roi=parsed_roi, cadence_thresh=cadence_thresh
                )
                unique_frame_source = 'cadence_range'
            else:
                frames_to_audit, unique_frame_source = _collect_unique_frames_from_ass(
                    ass_path, vid_link, fps=fps_val, roi=parsed_roi, cadence_thresh=cadence_thresh
                )

        if frames_to_audit is not None:
            burned_link = tmp / f'verify{out_ext}'
            os.symlink(burned_verify_src, burned_link)
            raw_dir = tmp / 'audit_raw'
            burn_dir = tmp / 'audit_burn'
            raw_rep = video_frames.extract(vid_link, frames_to_audit, raw_dir, force=True, tonemap=tonemap, tonemap_npl=tonemap_npl)
            burn_rep = video_frames.extract(burned_link, frames_to_audit, burn_dir, force=True)
            pairs = [
                (r['frame_index_0based'], Path(r['file']), Path(b['file']))
                for r, b in zip(raw_rep['frames'], burn_rep['frames'])
            ]
            if crop_out_path is not None:
                audit_records = _save_audit_strip(
                    pairs, crop_out_path,
                    roi=parsed_roi, zoom=eff_zoom, grid_step=eff_grid,
                )
            if all_unique_path is not None:
                sheet_res = _save_all_unique_sheets(
                    pairs,
                    all_unique_path,
                    roi=parsed_roi,
                    zoom=zoom,
                    grid_step=eff_grid,
                    max_panels_per_sheet=max_panels_per_sheet,
                    columns=sheet_cols,
                    tile_width=tile_width,
                    force=force,
                    protected=protected,
                )
                all_unique_sheets = sheet_res['sheets']
                all_unique_pages = sheet_res['pages']
                if not audit_records:
                    audit_records = sheet_res['audit_records']
            if crop_out_path is None and all_unique_path is None:
                Image, _, _ = imaging()
                np = _numpy()
                for idx, rp, bp in pairs:
                    with Image.open(rp) as ri, Image.open(bp) as bi:
                        r_im = ri.convert('RGB')
                        b_im = bi.convert('RGB')
                        if parsed_roi is not None:
                            fw, fh = r_im.size
                            rx, ry, rw, rh = _clip_roi_xywh(parsed_roi, fw, fh)
                            r_im = r_im.crop((rx, ry, rx + rw, ry + rh))
                            b_im = b_im.crop((rx, ry, rx + rw, ry + rh))
                        diff = np.abs(np.asarray(r_im, dtype=np.float32) - np.asarray(b_im, dtype=np.float32))
                        audit_records.append({
                            'frame_index_0based': int(idx),
                            'mae_rgb_255': float(diff.mean()),
                            'max_diff_rgb_255': float(diff.max()),
                        })
            if want_diagnose:
                Image, _, _ = imaging()
                np = _numpy()
                for idx, rp, bp in pairs:
                    with Image.open(rp) as ri, Image.open(bp) as bi:
                        r_arr = np.asarray(ri.convert('RGB'), dtype=np.float32)
                        b_arr = np.asarray(bi.convert('RGB'), dtype=np.float32)
                    d_entry = _compute_burn_diagnostics(
                        r_arr, b_arr, roi_xywh=parsed_roi, target_box=parsed_target_box,
                    )
                    d_entry['frame_index_0based'] = int(idx)
                    diag_records.append(d_entry)
    finally:
        tmp_dir.cleanup()

    report = {
        'schema': 'ass-studio.preview-burn.v1',
        'ass': str(ass_path),
        'video': str(video_path),
        'out': str(out_path) if out_path is not None else None,
        'font_dir': str(font_dir_path) if font_dir_path is not None else None,
        'requested_matrix': matrix,
        'tonemap_requested': tonemap,
        'tonemap_applied': bool(tonemap_vf),
        'detected_color': {
            'color_space': cs,
            'color_primaries': cp,
            'color_transfer': ct,
            'color_range': cr,
            'normalized_matrix': detected,
        },
        'applied_in_matrix': in_matrix,
        'applied_in_range': in_range,
        'applied_out_matrix': 'bt709',
        'selected_video_stream_index': v_idx,
        'pix_fmt': pix_fmt,
        'sample_aspect_ratio': sar,
        'rotation_deg': rotation,
        'ffmpeg_version': ffmpeg_version,
        'filter_vf': vf,
        'warnings': warnings,
        'audit_frames': audit_records,
        'roi': parsed_roi,
        'zoom': eff_zoom,
        'grid_step': eff_grid,
        'crop_out': str(crop_out_path) if crop_out_path is not None else None,
        'all_unique_sheets': all_unique_sheets,
        'all_unique_sheet_pages': all_unique_pages,
        'unique_frame_source': unique_frame_source,
        'unique_frames': list(frames_to_audit) if frames_to_audit is not None else [],
        'unique_frame_count': len(frames_to_audit) if frames_to_audit is not None else 0,
    }
    if want_diagnose and diag_records:
        first_d = dict(diag_records[0])
        first_d['per_frame'] = diag_records
        report['diagnostics'] = first_d
        report['visual_gate'] = _evaluate_visual_gate(diag_records)
    return report


def _evaluate_visual_gate(diag_records):
    """Numeric-first visual gate so agents fix deltas without repeated PNG reads."""
    if not diag_records:
        return {
            'status': 'NEEDS_FIX',
            'reasons': ['no_diagnostics'],
            'next_action': 'Run preview-burn/mpv-probe with --diagnose and --roi.',
        }
    reasons = []
    for rec in diag_records:
        fidx = rec.get('frame_index_0based')
        prefix = f'f{fidx}:' if fidx is not None else ''
        if not rec.get('outer_ring_empty', True):
            sd_vs_raw = rec.get('seam_delta_vs_raw_rgb')
            sd_key = 'seam_delta_vs_raw_rgb' if sd_vs_raw is not None else 'seam_delta_rgb'
            sd = sd_vs_raw if sd_vs_raw is not None else (rec.get('seam_delta_rgb') or [])
            if sd and max(abs(float(v)) for v in sd) > 6.0:
                reasons.append(f'{prefix}{sd_key}={sd}')
        leak = rec.get('leak_ratio')
        if leak is not None and float(leak) > 0.08:
            reasons.append(f'{prefix}leak_ratio={round(float(leak), 4)}')
        ibd = rec.get('ink_bbox_delta')
        if isinstance(ibd, dict):
            vals = {k: abs(float(ibd.get(k, 0.0))) for k in ('dx', 'dy', 'dw', 'dh')}
            if max(vals.values()) > 3.0:
                reasons.append(f'{prefix}ink_bbox_delta={ibd}')
    if reasons:
        return {
            'status': 'NEEDS_FIX',
            'reasons': reasons[:12],
            'next_action': 'Apply numeric deltas first; skip opening PNG until metrics pass.',
        }
    return {
        'status': 'NUMERIC_PASS_SINGLE_CROP',
        'reasons': [],
        'next_action': 'Open single qa_2x.png for final aesthetic sign-off.',
    }


def _gradient_mag_luma(rgb_f32):
    """Pure-NumPy Sobel-like central-difference luma gradient magnitude."""
    np = _numpy()
    luma = 0.2126 * rgb_f32[:, :, 0] + 0.7152 * rgb_f32[:, :, 1] + 0.0722 * rgb_f32[:, :, 2]
    h, w = luma.shape
    if h < 3 or w < 3:
        return np.zeros((h, w), dtype=np.float32), luma
    gx = np.zeros_like(luma)
    gy = np.zeros_like(luma)
    gx[:, 1:-1] = (luma[:, 2:] - luma[:, :-2]) * 0.5
    gy[1:-1, :] = (luma[2:, :] - luma[:-2, :]) * 0.5
    gx[:, 0] = luma[:, 1] - luma[:, 0]
    gx[:, -1] = luma[:, -1] - luma[:, -2]
    gy[0, :] = luma[1, :] - luma[0, :]
    gy[-1, :] = luma[-1, :] - luma[-2, :]
    return np.hypot(gx, gy), luma


def _compute_burn_diagnostics(raw_rgb, burn_rgb, *, roi_xywh=None, target_box=None,
                              inner_border_px=2, outer_lo_px=3, outer_hi_px=8,
                              diff_thresh=12.0, edge_thresh=20.0):
    """Compute numeric cover/burn diagnostics comparing raw vs burned RGB frames."""
    np = _numpy()
    fh, fw = raw_rgb.shape[:2]
    raw_f = np.asarray(raw_rgb, dtype=np.float32)
    burn_f = np.asarray(burn_rgb, dtype=np.float32)

    clipped_target = _clip_roi_xywh(target_box, fw, fh) if target_box is not None else None
    if roi_xywh is not None:
        rx, ry, rw, rh = _clip_roi_xywh(roi_xywh, fw, fh)
    elif clipped_target is not None:
        rx, ry, rw, rh = clipped_target
    else:
        changed_all = np.max(np.abs(burn_f - raw_f), axis=2) > diff_thresh
        ys, xs = np.nonzero(changed_all)
        if ys.size > 0:
            rx, ry = int(xs.min()), int(ys.min())
            rw, rh = int(xs.max()) - rx + 1, int(ys.max()) - ry + 1
        else:
            rx, ry, rw, rh = 0, 0, fw, fh

    x0, y0, x1, y1 = rx, ry, rx + rw, ry + rh

    # 1. Seam delta: inner ROI border vs outer 3-8 px ring on burned frame (and delta vs raw).
    ib = max(1, min(int(inner_border_px), max(1, min(rw, rh) // 4)))
    inner_mask = np.zeros((fh, fw), dtype=bool)
    inner_mask[y0:y1, x0:x1] = True
    if rw > 2 * ib and rh > 2 * ib:
        inner_mask[y0 + ib:y1 - ib, x0 + ib:x1 - ib] = False

    def _build_outer_ring(lo_px, hi_px):
        ox0, oy0 = max(0, x0 - hi_px), max(0, y0 - hi_px)
        ox1, oy1 = min(fw, x1 + hi_px), min(fh, y1 + hi_px)
        ix0, iy0 = max(0, x0 - lo_px), max(0, y0 - lo_px)
        ix1, iy1 = min(fw, x1 + lo_px), min(fh, y1 + lo_px)
        m = np.zeros((fh, fw), dtype=bool)
        m[oy0:oy1, ox0:ox1] = True
        m[iy0:iy1, ix0:ix1] = False
        return m

    outer_mask = _build_outer_ring(int(outer_lo_px), int(outer_hi_px))
    outer_empty = False
    if int(outer_mask.sum()) == 0:
        outer_mask = _build_outer_ring(0, max(2, int(outer_lo_px)))
    if int(outer_mask.sum()) == 0:
        outer_empty = True

    inner_burn_med = np.median(burn_f[inner_mask], axis=0) if int(inner_mask.sum()) > 0 else np.zeros(3, dtype=np.float32)
    inner_raw_med = np.median(raw_f[inner_mask], axis=0) if int(inner_mask.sum()) > 0 else np.zeros(3, dtype=np.float32)
    if outer_empty:
        outer_burn_med = inner_burn_med
        outer_raw_med = inner_raw_med
    else:
        outer_burn_med = np.median(burn_f[outer_mask], axis=0)
        outer_raw_med = np.median(raw_f[outer_mask], axis=0)

    seam_delta_rgb = [round(float(inner_burn_med[c] - outer_burn_med[c]), 2) for c in range(3)]
    raw_seam_delta_rgb = [round(float(inner_raw_med[c] - outer_raw_med[c]), 2) for c in range(3)]
    seam_delta_vs_raw = [round(float(seam_delta_rgb[c] - raw_seam_delta_rgb[c]), 2) for c in range(3)]
    shift_rgb = [round(-seam_delta_rgb[c], 2) for c in range(3)]
    outer_rgb_u8 = [int(round(max(0.0, min(255.0, float(outer_burn_med[c]))))) for c in range(3)]
    suggested_ass_color_delta = {
        'shift_rgb': shift_rgb,
        'outer_ring_rgb': outer_rgb_u8,
        'outer_ring_ass_color': f'&H{outer_rgb_u8[2]:02X}{outer_rgb_u8[1]:02X}{outer_rgb_u8[0]:02X}&',
        'delta_bbggrr': f'dB={shift_rgb[2]:+.1f},dG={shift_rgb[1]:+.1f},dR={shift_rgb[0]:+.1f}',
    }

    # 2. Leak pixels: raw high-frequency ink edges inside ROI persisting after burn.
    raw_roi = raw_f[y0:y1, x0:x1]
    burn_roi = burn_f[y0:y1, x0:x1]
    raw_grad, raw_luma = _gradient_mag_luma(raw_roi)
    burn_grad, burn_luma = _gradient_mag_luma(burn_roi)
    raw_edge_mask = raw_grad >= float(edge_thresh)
    raw_edge_count = int(raw_edge_mask.sum())
    if raw_edge_count > 0:
        luma_diff = np.abs(burn_luma - raw_luma)
        leak_mask = raw_edge_mask & (burn_grad >= 0.5 * raw_grad) & (luma_diff < 24.0)
        leak_pixels = int(leak_mask.sum())
        leak_ratio = round(float(leak_pixels) / float(raw_edge_count), 5)
    else:
        leak_pixels = 0
        leak_ratio = 0.0

    result = {
        'roi': [int(rx), int(ry), int(rw), int(rh)],
        'seam_delta_rgb': seam_delta_rgb,
        'raw_seam_delta_rgb': raw_seam_delta_rgb,
        'seam_delta_vs_raw_rgb': seam_delta_vs_raw,
        'outer_ring_empty': outer_empty,
        'suggested_ass_color_delta': suggested_ass_color_delta,
        'raw_edge_pixels': raw_edge_count,
        'leak_pixels': leak_pixels,
        'leak_ratio': leak_ratio,
    }

    # 3. Optional target-box ink bbox delta.
    if target_box is not None:
        tx, ty, tw, th = [int(v) for v in target_box]
        pad = 32
        sx0 = max(0, min(rx, tx) - pad)
        sy0 = max(0, min(ry, ty) - pad)
        sx1 = min(fw, max(x1, tx + tw) + pad)
        sy1 = min(fh, max(y1, ty + th) + pad)
        mean_diff = np.mean(np.abs(burn_f[sy0:sy1, sx0:sx1] - raw_f[sy0:sy1, sx0:sx1]), axis=2)
        changed = mean_diff > float(diff_thresh)
        # Filter 1-px H.264/chroma ringing lines along uncovered sharp edges via 2x2 support.
        if changed.shape[0] >= 2 and changed.shape[1] >= 2:
            b2 = changed[:-1, :-1] & changed[:-1, 1:] & changed[1:, :-1] & changed[1:, 1:]
            bys, bxs = np.nonzero(b2)
            if bys.size > 0:
                bx = int(sx0 + bxs.min())
                by = int(sy0 + bys.min())
                bw = int(bxs.max() - bxs.min() + 2)
                bh = int(bys.max() - bys.min() + 2)
                ys, xs = bys, bxs
            else:
                ys, xs = np.nonzero(changed)
                bx = int(sx0 + xs.min()) if ys.size > 0 else 0
                by = int(sy0 + ys.min()) if ys.size > 0 else 0
                bw = int(xs.max() - xs.min() + 1) if ys.size > 0 else 0
                bh = int(ys.max() - ys.min() + 1) if ys.size > 0 else 0
        else:
            ys, xs = np.nonzero(changed)
            bx = int(sx0 + xs.min()) if ys.size > 0 else 0
            by = int(sy0 + ys.min()) if ys.size > 0 else 0
            bw = int(xs.max() - xs.min() + 1) if ys.size > 0 else 0
            bh = int(ys.max() - ys.min() + 1) if ys.size > 0 else 0
        result['target_box'] = [tx, ty, tw, th]
        if ys.size > 0:
            result['burned_ink_bbox'] = [bx, by, bw, bh]
            result['ink_bbox_delta'] = {
                'dx': bx - tx,
                'dy': by - ty,
                'dw': bw - tw,
                'dh': bh - th,
            }
        else:
            result['burned_ink_bbox'] = None
            result['ink_bbox_delta'] = None

    return result


def _normalize_compare_roi_argv(argv):
    tokens = list(argv)
    if not tokens or tokens[0] not in ('compare', 'sheet'):
        return tokens
    out = []
    i = 0
    int_re = re.compile(r'^-?\d+$')
    while i < len(tokens):
        tok = tokens[i]
        if tok == '--':
            out.extend(tokens[i:])
            break
        if tok == '--roi' and i + 4 < len(tokens) and all(int_re.match(tokens[i + k]) for k in range(1, 5)):
            out.extend(['--roi', 'ltrb:' + ','.join(tokens[i + 1:i + 5])])
            i += 5
            continue
        out.append(tok)
        i += 1
    return out


def ruler_crop(
    image_path,
    output_path,
    roi=None,
    zoom=3,
    grid_step=0,
    sample_points=None,
    patch_radius=2,
    force=False,
):
    """Agent-First visual measurement primitive: zoomed ROI with native-coord ruler grid & ASS color sampling."""
    import cv2
    import numpy as np

    src_p = Path(image_path).resolve()
    out_p = Path(output_path).resolve()
    preflight([out_p], [src_p], force)
    im = cv2.imread(str(src_p), cv2.IMREAD_COLOR)
    if im is None:
        raise ValueError(f"Could not read image: {src_p}")
    h, w = im.shape[:2]

    if roi is not None:
        rx, ry, rw, rh = _clip_roi_xywh(_parse_roi_xywh_tuple(roi), w, h)
    else:
        rx, ry, rw, rh = 0, 0, w, h

    z = max(1, min(8, int(zoom)))
    step = int(grid_step)
    if step <= 0:
        max_dim = max(rw, rh)
        step = 10 if max_dim <= 120 else (20 if max_dim <= 360 else (50 if max_dim <= 900 else 100))

    crop = im[ry:ry + rh, rx:rx + rw].copy()
    zoomed = cv2.resize(crop, (rw * z, rh * z), interpolation=cv2.INTER_NEAREST)

    # Draw native-coordinate ruler grid
    first_x = ((rx + step - 1) // step) * step
    for gx in range(first_x, rx + rw, step):
        lx = (gx - rx) * z
        cv2.line(zoomed, (lx, 0), (lx, zoomed.shape[0] - 1), (0, 215, 225), 1)
        cv2.putText(zoomed, str(gx), (lx + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 255, 255), 1, cv2.LINE_AA)

    first_y = ((ry + step - 1) // step) * step
    for gy in range(first_y, ry + rh, step):
        ly = (gy - ry) * z
        cv2.line(zoomed, (0, ly), (zoomed.shape[1] - 1, ly), (0, 215, 225), 1)
        cv2.putText(zoomed, str(gy), (2, max(12, ly - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 255, 255), 1, cv2.LINE_AA)

    samples = []
    if sample_points:
        pr = max(0, int(patch_radius))
        for idx, tok in enumerate(str(sample_points).split(";"), start=1):
            tok = tok.strip()
            if not tok:
                continue
            xy = [int(round(float(v.strip()))) for v in tok.split(",")]
            if len(xy) != 2:
                raise ValueError(f"Expected point x,y in --sample-points, got {tok!r}")
            px, py = max(0, min(w - 1, xy[0])), max(0, min(h - 1, xy[1]))
            x0, x1 = max(0, px - pr), min(w, px + pr + 1)
            y0, y1 = max(0, py - pr), min(h, py + pr + 1)
            patch = im[y0:y1, x0:x1]
            mb, mg, mr = [int(round(v)) for v in np.median(patch.reshape(-1, 3), axis=0)]
            lab_px = cv2.cvtColor(np.uint8([[[mb, mg, mr]]]), cv2.COLOR_BGR2Lab)[0, 0].tolist()
            ass_hex = f"&H{mb:02X}{mg:02X}{mr:02X}&"
            samples.append({
                "id": f"S{idx}",
                "x": px,
                "y": py,
                "rgb": [mr, mg, mb],
                "bgr": [mb, mg, mr],
                "lab": lab_px,
                "ass_color": ass_hex,
            })
            if rx <= px < rx + rw and ry <= py < ry + rh:
                sx, sy = (px - rx) * z + z // 2, (py - ry) * z + z // 2
                cv2.drawMarker(zoomed, (sx, sy), (80, 255, 120), cv2.MARKER_CROSS, 12, 2, cv2.LINE_AA)
                cv2.putText(zoomed, f"S{idx}", (sx + 6, max(14, sy - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (80, 255, 120), 1, cv2.LINE_AA)

    # Clean dedicated top header strip (never covers ROI pixels)
    hh = 28
    framed = np.zeros((zoomed.shape[0] + hh, zoomed.shape[1], 3), dtype=np.uint8)
    framed[:hh, :] = (24, 26, 32)
    framed[hh:, :] = zoomed
    hdr = f"ROI {rx},{ry},{rw},{rh} | zoom {z}x | grid {step}px | src {w}x{h}"
    cv2.putText(framed, hdr, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (238, 242, 248), 1, cv2.LINE_AA)

    out_p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_p), framed)
    return {
        "schema": "ass-studio.ruler-crop.v1",
        "source": str(src_p),
        "output": str(out_p),
        "source_size": [int(w), int(h)],
        "roi": [int(rx), int(ry), int(rw), int(rh)],
        "zoom": int(z),
        "grid_step": int(step),
        "samples": samples,
    }

def _parse_ass_bbggrr(color_str: str) -> tuple[int, int, int]:
    try:
        import ass_core as _ac
        return _ac.parse_ass_bbggrr(color_str)
    except ImportError:
        s = str(color_str).strip().lstrip('&').rstrip('&')
        if s.upper().startswith('H'):
            s = s[1:]
        if len(s) != 6:
            raise ValueError(f'Expected 6-hex ASS &HBBGGRR& color, got {color_str!r}')
        return (int(s[4:6], 16), int(s[2:4], 16), int(s[0:2], 16))


def mpv_probe(
    ass_path: str,
    video_path: str,
    *,
    times_sec: list[float] | None = None,
    roi: str | None = None,
    out_dir: str | None = None,
    font_dir: str | None = None,
    expected_ass_color: str | None = None,
    diagnose: bool = False,
    target_box: str | None = None,
    force: bool = False,
) -> dict:
    """Render raw vs burned frames via real `mpv --no-config --vo=image` and measure ROI RGB colors."""
    ass_p = Path(ass_path).resolve()
    vid_p = Path(video_path).resolve()
    if not ass_p.is_file():
        raise FileNotFoundError(f'ASS file not found: {ass_p}')
    if not vid_p.is_file():
        raise FileNotFoundError(f'Video file not found: {vid_p}')
    mpv_bin = shutil.which('mpv')
    if not mpv_bin:
        return {
            'schema': 'ass-studio.mpv-probe.v1',
            'status': 'UNKNOWN',
            'reason': 'mpv_not_installed',
            'ass': str(ass_p),
            'video': str(vid_p),
            'hint': 'Install mpv to measure true player colors via mpv --no-config --vo=image (never calibrate mask colors with ffmpeg -vf ass).',
        }
    ts_list = [float(t) for t in (times_sec or [0.0])]
    if not ts_list:
        ts_list = [0.0]
    exp_rgb = _parse_ass_bbggrr(expected_ass_color) if expected_ass_color else None
    parsed_roi = _parse_roi_xywh_tuple(roi) if roi else None
    parsed_target_box = _parse_roi_xywh_tuple(target_box) if target_box else None
    # Auto-enable diagnostics when --roi is passed (or explicit --diagnose / --target-box).
    want_diagnose = bool(diagnose or parsed_roi is not None or parsed_target_box is not None)

    keep_dir = Path(out_dir).resolve() if out_dir else None
    if keep_dir is not None:
        keep_dir.mkdir(parents=True, exist_ok=True)

    samples = []
    pixel_available = True
    try:
        import numpy as _np
        from PIL import Image as _PILImage
    except ImportError:
        _np = None
        _PILImage = None
        pixel_available = False

    with tempfile.TemporaryDirectory(prefix='ass_mpv_probe_') as td:
        td_p = Path(td)
        for idx, t_sec in enumerate(ts_list):
            raw_dir = td_p / f'raw_{idx}'
            burn_dir = td_p / f'burn_{idx}'
            raw_dir.mkdir(parents=True, exist_ok=True)
            burn_dir.mkdir(parents=True, exist_ok=True)
            base_cmd = [
                mpv_bin, '--no-config', '--no-audio', '--sub-auto=no',
                '--vo=image', '--vo-image-format=png',
                f'--start={t_sec:.6f}', '--frames=1',
            ]
            raw_cmd = base_cmd + ['--sid=no', f'--vo-image-outdir={raw_dir}', str(vid_p)]
            burn_cmd = base_cmd + [f'--sub-file={ass_p}', f'--vo-image-outdir={burn_dir}']
            if font_dir:
                burn_cmd.append(f'--sub-fonts-dir={Path(font_dir).resolve()}')
            burn_cmd.append(str(vid_p))
            subprocess.run(raw_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            subprocess.run(burn_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            raw_pngs = sorted(raw_dir.glob('*.png'))
            burn_pngs = sorted(burn_dir.glob('*.png'))
            if not raw_pngs or not burn_pngs:
                raise RuntimeError(f'mpv did not emit PNG frames at t={t_sec}s')
            raw_img_p = raw_pngs[0]
            burn_img_p = burn_pngs[0]
            saved_raw = None
            saved_burn = None
            if keep_dir is not None:
                saved_raw = keep_dir / f'mpv_raw_{idx:03d}_{int(round(t_sec*1000))}ms.png'
                saved_burn = keep_dir / f'mpv_burn_{idx:03d}_{int(round(t_sec*1000))}ms.png'
                if (saved_raw.exists() or saved_burn.exists()) and not force:
                    raise FileExistsError(f'Output PNG already exists in {keep_dir} (pass --force to overwrite)')
                shutil.copy2(raw_img_p, saved_raw)
                shutil.copy2(burn_img_p, saved_burn)
            entry = {
                'time_sec': round(t_sec, 6),
                'raw_png': str(saved_raw) if saved_raw else None,
                'burn_png': str(saved_burn) if saved_burn else None,
            }
            if pixel_available:
                im_raw = _PILImage.open(raw_img_p).convert('RGB')
                im_burn = _PILImage.open(burn_img_p).convert('RGB')
                full_raw = _np.asarray(im_raw, dtype=_np.float32)
                full_burn = _np.asarray(im_burn, dtype=_np.float32)
                arr_raw = full_raw
                arr_burn = full_burn
                if parsed_roi is not None:
                    fh, fw = full_raw.shape[:2]
                    x0, y0, w, h = _clip_roi_xywh(parsed_roi, fw, fh)
                    arr_raw = full_raw[y0:y0 + h, x0:x0 + w]
                    arr_burn = full_burn[y0:y0 + h, x0:x0 + w]
                raw_med = [round(float(v), 2) for v in _np.median(arr_raw.reshape(-1, 3), axis=0)]
                burn_med = [round(float(v), 2) for v in _np.median(arr_burn.reshape(-1, 3), axis=0)]
                delta_med = [round(burn_med[c] - raw_med[c], 2) for c in range(3)]
                mae = round(float(_np.mean(_np.abs(arr_burn - arr_raw))), 3)
                entry.update({
                    'raw_median_rgb': raw_med,
                    'raw_ass_color': f'&H{int(round(raw_med[2])):02X}{int(round(raw_med[1])):02X}{int(round(raw_med[0])):02X}&',
                    'burn_median_rgb': burn_med,
                    'burn_ass_color': f'&H{int(round(burn_med[2])):02X}{int(round(burn_med[1])):02X}{int(round(burn_med[0])):02X}&',
                    'delta_median_rgb': delta_med,
                    'roi_mae_rgb': mae,
                })
                if exp_rgb is not None:
                    entry['expected_rgb'] = list(exp_rgb)
                    entry['burn_vs_expected_rgb'] = [round(burn_med[c] - exp_rgb[c], 2) for c in range(3)]
                if want_diagnose:
                    entry['diagnostics'] = _compute_burn_diagnostics(
                        full_raw, full_burn, roi_xywh=parsed_roi, target_box=parsed_target_box,
                    )
            else:
                entry['pixel_metrics_status'] = 'UNKNOWN'
                entry['pixel_metrics_reason'] = 'numpy_or_pillow_missing'
            samples.append(entry)
    mpv_diags = [s['diagnostics'] for s in samples if isinstance(s.get('diagnostics'), dict)]
    out = {
        'schema': 'ass-studio.mpv-probe.v1',
        'status': 'PASS' if pixel_available else 'UNKNOWN',
        'renderer': 'mpv --no-config --vo=image',
        'ass': str(ass_p),
        'video': str(vid_p),
        'roi': list(parsed_roi) if parsed_roi else None,
        'samples': samples,
    }
    if mpv_diags:
        out['visual_gate'] = _evaluate_visual_gate(mpv_diags)
    return out


def main(argv=None):
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    norm_argv = _normalize_compare_roi_argv(raw_argv)
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    times=commands.add_parser('times');times.add_argument('manifest');times.add_argument('--ass-offset-ms',type=int,default=0)
    sheet=commands.add_parser('sheet')
    sheet.add_argument('manifest');sheet.add_argument('--render-report');sheet.add_argument('--points-csv')
    sheet.add_argument('--ass-offset-ms',type=int,default=0)
    sheet.add_argument('--columns',type=int,default=3);sheet.add_argument('--width',type=int,default=480)
    sheet.add_argument('--roi',type=str,metavar='X,Y,W,H',help='ROI as x,y,w,h (or legacy 4 ints LEFT TOP RIGHT BOTTOM)')
    sheet.add_argument('--ruler-grid',type=int,nargs='?',const=100,default=None,help='Save companion sheet_scaffold.png with translucent Axis-Grid coordinate ruler (step in native px, default 100)')
    sheet.add_argument('--motion-trail',default=None,help='Overlay Motion-as-Prompt trajectory on sheet_scaffold.png from track JSON or ASS file')
    sheet.add_argument('--som-marks',default=None,help='JSON file of Set-of-Mark annotations to draw on sheet_scaffold.png')
    sheet.add_argument('--output',required=True);sheet.add_argument('--force',action='store_true')

    compare=commands.add_parser('compare');compare.add_argument('before');compare.add_argument('after')
    compare.add_argument('--roi',type=str,metavar='X,Y,W,H',help='ROI as x,y,w,h (or legacy 4 ints LEFT TOP RIGHT BOTTOM)')
    compare.add_argument('--auto-roi',action='store_true',help='ViCrop-style auto ROI detection around nonzero diff/alpha (+24px pad)')
    compare.add_argument('--ruler-grid',type=int,nargs='?',const=100,default=None,help='Save companion scaffold.png with coordinate ruler grid (step px, default 100)')
    compare.add_argument('--overlay-bbox',action='append',default=[],metavar='X,Y,W,H',help='Overlay labeled bbox & baseline guide on scaffold.png')
    compare.add_argument('--som-marks',default=None,help='JSON file of Set-of-Mark annotations to draw on scaffold.png')
    compare.add_argument('--output',required=True);compare.add_argument('--force',action='store_true')
    compare.add_argument('--hf-grain',action='store_true',help='Compute HF grain (im - GaussianBlur sigma=1.5) std in ROI vs dilated background ring')
    compare.add_argument('--native-crop',metavar='OUT_PNG',help='Save 1:1 native-res crop panel alongside overview comparison')

    readab=commands.add_parser('readability-check',help='Two-layer OKLab delta-L & WCAG perceptual readability check')
    readab.add_argument('overlay',help='Rendered subtitle RGBA PNG')
    readab.add_argument('background',help='Video background RGB PNG')
    readab.add_argument('--roi',type=str,default=None,metavar='X,Y,W,H')
    readab.add_argument('--min-delta-l',type=float,default=0.35)
    readab.add_argument('--ring-px',type=int,default=6)

    seam=commands.add_parser('seam-check')
    seam.add_argument('ass')
    seam.add_argument('--boundaries-ms',nargs='+',required=True,help='Boundary timestamps in ms (comma-separated or space-separated)')
    seam.add_argument('--window-ms',type=int,default=15)
    seam.add_argument('--size',default='1920x1080')
    seam.add_argument('--font-dir',action='append',default=[])
    seam.add_argument('--roi',type=str,metavar='X,Y,W,H')
    seam.add_argument('--max-mae',type=float,default=0.5)
    seam.add_argument('--report',metavar='OUT_JSON')
    seam.add_argument('--force',action='store_true')

    calib=commands.add_parser('blur-calib')
    calib.add_argument('--blurs',nargs='+',required=True,help='Blur values (comma-separated or space-separated)')
    calib.add_argument('--playres','--play-res',dest='playres',default='1920x1080',help='ASS PlayRes WxH (default 1920x1080)')
    calib.add_argument('--size',default='1920x1080')
    calib.add_argument('--storage-size',default=None,help='Optional libass storage size (defaults to --play-res)')
    calib.add_argument('--scaled-border',choices=('yes','no'),default='yes')
    calib.add_argument('--bar-width',type=int,default=160)
    calib.add_argument('--target-sigma',type=float,default=None)
    calib.add_argument('--report',metavar='OUT_JSON')
    calib.add_argument('--force',action='store_true')

    burn=commands.add_parser('preview-burn')
    burn.add_argument('ass')
    burn.add_argument('--video',required=True)
    burn.add_argument('--out',default=None,help='Optional burned preview video path (required unless --crop-out or --all-unique-sheet is given)')
    burn.add_argument('--font-dir',default=None)
    burn.add_argument('--audit-frames',default=None,help='Comma-separated 0-based frame indices to audit')
    burn.add_argument('--crop-out',default=None,metavar='OUT_PNG',help='Save raw/burned/diff audit strip PNG (supports --roi and --zoom for 1-shot 2x QA)')
    burn.add_argument('--all-unique-sheet',default=None,metavar='OUT_PNG',help='Auto-gather 100%% of unique frames (from --frames-json, --range cadence, or ASS events) and render 1-3 paginated [RAW|BURN] contact sheets')
    burn.add_argument('--frames-json',default=None,help='Optional frames.json / auto_ribbon.json / spline_fbf.json providing unique frame indices for --all-unique-sheet')
    burn.add_argument('--range',dest='frame_range',nargs=2,type=int,default=None,metavar=('START','END'),help='Optional inclusive 0-based frame range for cadence deduplication in --all-unique-sheet')
    burn.add_argument('--cadence-thresh',type=float,default=2.5,help='Mean abs RGB diff threshold for unique-frame cadence deduplication (default 2.5)')
    burn.add_argument('--max-panels-per-sheet',type=int,default=16,help='Max [RAW|BURN] frame panels per sheet page before paginating (default 16; fits 30-frame shots in 1-2 Tier-1 sheets)')
    burn.add_argument('--sheet-cols',type=int,default=2,help='Number of [RAW|BURN] panel columns per sheet page (1..4, default 2)')
    burn.add_argument('--tile-width',type=int,default=320,help='Max sub-tile width in px for Tier-1 --all-unique-sheet overview (default 320; use --zoom 2 on --audit-frames for Tier-2)')
    burn.add_argument('--roi',default=None,metavar='X,Y,W,H',help='Optional ROI x,y,w,h to crop audit strip or all-unique-sheet around the sign/occluder')
    burn.add_argument('--zoom',type=int,default=None,help='Nearest-neighbor zoom factor for --crop-out / --all-unique-sheet (1..8; defaults to 2 for --crop-out when --roi is set)')
    burn.add_argument('--grid-step',type=int,default=0,help='Optional native pixel ruler grid step on --crop-out / --all-unique-sheet (0=off)')
    burn.add_argument('--matrix',choices=('bt709','bt601','auto'),default='auto')
    burn.add_argument('--tonemap',choices=('off','auto'),default='off',help='HDR->BT.709 Hable tone-mapping before ASS burn')
    burn.add_argument('--tonemap-npl',type=int,default=100)
    burn.add_argument('--diagnose',action='store_true',help='Attach numeric cover/burn diagnostics (seam_delta_rgb, leak_pixels, suggested_ass_color_delta)')
    burn.add_argument('--target-box',default=None,metavar='X,Y,W,H',help='Optional target box x,y,w,h to compute ink_bbox_delta (auto-enables --diagnose)')
    burn.add_argument('--force',action='store_true')

    rc=commands.add_parser('ruler-crop',help='Zoomed ROI with native-coord ruler grid and ASS color sampling for direct Agent authoring')
    rc.add_argument('image',help='Source frame/image PNG path')
    rc.add_argument('--roi',default=None,help='ROI x,y,w,h in native video coordinates')
    rc.add_argument('--zoom',type=int,default=3,help='Nearest-neighbor zoom factor (1..8, default 3)')
    rc.add_argument('--grid-step',type=int,default=0,help='Native pixel grid interval (0=auto)')
    rc.add_argument('--sample-points','--points',dest='sample_points',default=None,help='Optional semicolon-separated x,y points to sample ASS &HBBGGRR& colors')
    rc.add_argument('--patch-radius',type=int,default=2,help='Median patch radius in px around each sample point (default 2)')
    rc.add_argument('--output',required=True,help='Output ruler PNG path')
    rc.add_argument('--force',action='store_true')

    mp=commands.add_parser('mpv-probe',help='Measure true player ROI RGB colors via mpv --no-config --vo=image (avoids ffmpeg 601/709 mask shift)')
    mp.add_argument('ass',help='Path to .ass file')
    mp.add_argument('--video',required=True,help='Source video path')
    mp.add_argument('--times',type=float,nargs='+',default=[0.0],help='Timestamps in seconds to render and measure')
    mp.add_argument('--roi',default=None,metavar='X,Y,W,H',help='Optional ROI x,y,w,h for RGB measurement')
    mp.add_argument('--out-dir',default=None,help='Optional directory to save raw & mpv-burned PNGs')
    mp.add_argument('--font-dir',default=None,help='Optional font directory passed to mpv --sub-fonts-dir')
    mp.add_argument('--expected-color',default=None,help='Optional target ASS &HBBGGRR& color to diff against mpv-burned ROI median')
    mp.add_argument('--diagnose',action='store_true',help='Attach numeric diagnostics (auto-enabled when --roi or --target-box is set)')
    mp.add_argument('--target-box',default=None,metavar='X,Y,W,H',help='Optional target box x,y,w,h to compute ink_bbox_delta')
    mp.add_argument('--force',action='store_true')

    scripts_dir=str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0,scripts_dir)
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
                cls.emit_json(schema_dict, compact=compact, max_items=100, stream=stream)
                return 0
            @staticmethod
            def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
                err = {'code': str(code), 'message': str(message)}
                if field_path is not None:
                    err['field_path'] = field_path
                if hint is not None:
                    err['hint'] = hint
                if schema_cmd is not None:
                    err['schema_cmd'] = schema_cmd
                print(json.dumps({'ok': False, 'error': err}, ensure_ascii=False, separators=(',', ':')), file=stream or sys.stderr)
                return int(exit_code)
        agent_io = _AgentIOFallback
    for _sp in commands.choices.values():
        agent_io.add_compact_arg(_sp)
        agent_io.add_schema_arg(_sp)

    _ve_schemas = {
        'times': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py times',
            'required_args': ['manifest'],
            'optional_flags': ['--ass-offset-ms', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py times frames/frames.json --compact',
        },
        'sheet': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py sheet',
            'required_args': ['manifest', '--output'],
            'optional_flags': ['--render-report', '--points-csv', '--ass-offset-ms', '--columns', '--width', '--roi', '--ruler-grid', '--motion-trail', '--som-marks', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py sheet frames/frames.json --render-report render.json --ruler-grid 100 --output evidence/ --compact',
        },
        'compare': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py compare',
            'required_args': ['before', 'after', '--output'],
            'optional_flags': ['--roi', '--auto-roi', '--ruler-grid', '--overlay-bbox', '--som-marks', '--hf-grain', '--native-crop', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py compare before.png after.png --auto-roi --ruler-grid 100 --output diff/ --compact',
        },
        'readability-check': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py readability-check',
            'required_args': ['overlay', 'background'],
            'optional_flags': ['--roi', '--min-delta-l', '--ring-px', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py readability-check overlay.png background.png --roi 100,80,400,200 --compact',
        },
        'seam-check': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py seam-check',
            'required_args': ['ass', '--boundaries-ms'],
            'optional_flags': ['--window-ms', '--size', '--font-dir', '--roi', '--max-mae', '--report', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py seam-check ep.ass --boundaries-ms 12000,15000 --size 1920x1080 --compact',
        },
        'blur-calib': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py blur-calib',
            'required_args': ['--blurs'],
            'optional_flags': ['--play-res', '--playres', '--size', '--storage-size', '--scaled-border', '--bar-width', '--target-sigma', '--report', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py blur-calib --blurs 0.5,1,2,4 --play-res 1920x1080 --size 1920x1080 --compact',
        },
        'preview-burn': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py preview-burn',
            'required_args': ['ass', '--video', '--out|--crop-out|--all-unique-sheet'],
            'optional_flags': ['--out', '--crop-out', '--all-unique-sheet', '--frames-json', '--range', '--cadence-thresh', '--max-panels-per-sheet', '--sheet-cols', '--tile-width', '--audit-frames', '--roi', '--zoom', '--grid-step', '--font-dir', '--matrix', '--tonemap', '--tonemap-npl', '--diagnose', '--target-box', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py preview-burn ep.ass --video v.mkv --roi 120,80,640,320 --all-unique-sheet qa_all.png --force --compact',
        },
        'ruler-crop': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py ruler-crop',
            'required_args': ['image', '--output'],
            'optional_flags': ['--roi', '--zoom', '--grid-step', '--points', '--sample-points', '--patch-radius', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py ruler-crop frame_0001.png --roi 1475,0,175,270 --zoom 3 --points "1610,20;1750,20" --output ruler.png --force --compact',
        },
        'mpv-probe': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'visual_evidence.py mpv-probe',
            'required_args': ['ass', '--video'],
            'optional_flags': ['--times', '--roi', '--out-dir', '--font-dir', '--expected-color', '--diagnose', '--target-box', '--force', '--compact'],
            'minimal_example': 'python3 scripts/visual_evidence.py mpv-probe ep.ass --video v.mkv --times 12.5 --roi 100,80,200,100 --compact',
        },
    }
    _ve_tail = norm_argv[1:]
    if norm_argv and '--schema' in norm_argv and set(norm_argv).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(
            {
                'schema': 'ass-studio.cli-schema.v1',
                'command': 'visual_evidence.py',
                'subcommands': list(_ve_schemas.keys()),
                'minimal_example': 'python3 scripts/visual_evidence.py ruler-crop frame.png --roi 100,80,400,200 --zoom 3 --output ruler.png --force --compact',
            },
            compact=('--compact' in norm_argv),
        )
    if norm_argv and norm_argv[0] in _ve_schemas and '--schema' in _ve_tail and set(_ve_tail).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(_ve_schemas[norm_argv[0]], compact=('--compact' in _ve_tail))

    args=parser.parse_args(norm_argv)
    if getattr(args, 'schema', False) and args.command in _ve_schemas:
        return agent_io.emit_schema(_ve_schemas[args.command], compact=args.compact)
    try:
        if args.command=='times':
            agent_io.emit_json(render_times(args.manifest,args.ass_offset_ms),compact=args.compact)
        elif args.command=='sheet':
            report=make_sheet(args.manifest,args.output,args.roi,args.columns,args.width,
                              args.render_report,args.ass_offset_ms,args.points_csv,args.force,
                              ruler_grid=args.ruler_grid,motion_trail=args.motion_trail,
                              som_marks=args.som_marks)
            summary={'sheet':report['sheet'],'panels':len(report['panels'])}
            if report.get('scaffold_sheet'):
                summary['scaffold_sheet']=report['scaffold_sheet']
            agent_io.emit_json(summary,compact=args.compact)
        elif args.command=='compare':
            agent_io.emit_json(compare_images(args.before,args.after,args.output,args.roi,args.force,
                                              hf_grain=args.hf_grain,native_crop=args.native_crop,
                                              auto_roi=args.auto_roi,ruler_grid=args.ruler_grid,
                                              overlay_bboxes=args.overlay_bbox,
                                              som_marks=args.som_marks),compact=args.compact)
        elif args.command=='readability-check':
            report=readability_check(args.overlay,args.background,args.roi,args.min_delta_l,args.ring_px)
            agent_io.emit_json(report,compact=args.compact)
            return 0 if report['passed'] else 3
        elif args.command=='seam-check':
            report=seam_check(args.ass,args.boundaries_ms,args.window_ms,args.size,args.font_dir,
                              args.roi,args.max_mae,args.report,args.force)
            agent_io.emit_json(report,compact=args.compact,report_path=args.report)
            return 0 if report['passed'] else 3
        elif args.command=='blur-calib':
            report=blur_calib(args.blurs,args.playres,args.size,args.scaled_border,args.bar_width,
                              args.target_sigma,args.storage_size,args.report,args.force)
            agent_io.emit_json(report,compact=args.compact,report_path=args.report)
        elif args.command=='ruler-crop':
            report=ruler_crop(args.image,args.output,roi=args.roi,zoom=args.zoom,grid_step=args.grid_step,
                              sample_points=args.sample_points,patch_radius=args.patch_radius,force=args.force)
            agent_io.emit_json(report,compact=args.compact)
        elif args.command=='mpv-probe':
            report=mpv_probe(args.ass,args.video,times_sec=args.times,roi=args.roi,
                             out_dir=args.out_dir,font_dir=args.font_dir,
                             expected_ass_color=args.expected_color,
                             diagnose=args.diagnose,target_box=args.target_box,
                             force=args.force)
            agent_io.emit_json(report,compact=args.compact)
        else:
            report=preview_burn(args.ass,args.video,args.out,args.font_dir,args.audit_frames,
                                args.crop_out,args.matrix,args.force,
                                tonemap=args.tonemap,tonemap_npl=args.tonemap_npl,
                                roi=args.roi,zoom=args.zoom,grid_step=args.grid_step,
                                all_unique_sheet=args.all_unique_sheet,
                                frames_json=args.frames_json,frame_range=args.frame_range,
                                cadence_thresh=args.cadence_thresh,
                                max_panels_per_sheet=args.max_panels_per_sheet,
                                sheet_cols=args.sheet_cols,
                                tile_width=args.tile_width,
                                diagnose=args.diagnose,
                                target_box=args.target_box)
            agent_io.emit_json(report,compact=args.compact)
        return 0
    except (ValueError,OSError,KeyError,TypeError,InvalidOperation,subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr);return 2


if __name__=='__main__':
    sys.exit(main())
