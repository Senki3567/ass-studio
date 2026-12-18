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


def make_sheet(manifest, output, roi=None, columns=3, width=480, render_report=None,
               ass_offset_ms=0, points_csv=None, force=False):
    Image, ImageDraw, ImageFont = imaging()
    if not 1 <= columns <= 12 or not 32 <= width <= 4096:
        raise ValueError('Choose 1..12 columns and a cell width of 32..4096 pixels')
    source, folder = Path(manifest).resolve(), Path(output).resolve()
    records = json.loads(source.read_text(encoding='utf-8'))['frames']
    if not records:
        raise ValueError('Frame manifest is empty')
    overlays, input_paths = {}, [source]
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
        overlay_path = overlays.get(ass_stamp)
        if render_report and overlay_path is None:
            raise ValueError(f'No exact ASS render timestamp {ass_stamp} ms for frame {frame}; supply the correct offset/render')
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
        prepared.append({'record': record, 'frame': frame, 'stamp': stamp, 'ass_stamp': ass_stamp,'time_method':time_method,
                         'raw': raw_path, 'overlay': overlay_path})
    if len({row['frame'] for row in prepared}) != len(prepared):
        raise ValueError('Duplicate frame indices in manifest')
    crop = checked_roi(roi, native_size)
    outputs = [folder/'sheet.png', folder/'evidence.json']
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
    font = ImageFont.load_default()
    mapping = []
    folder.mkdir(parents=True, exist_ok=True)
    for i, row in enumerate(prepared):
        left, top = i % columns * tile_width, i // columns * tile_height
        draw.text((left+4, top+4), f"f{row['frame']} | PTS {row['stamp']} ms | ASS {row['ass_stamp']} ms", fill='white', font=font)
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
            mapping.append({'frame_index_0based':row['frame'],'pts_ms_text':str(row['stamp']),
                            'ass_render_time_ms':row['ass_stamp'],'timestamp_method':row['time_method'],'panel':label,
                            'sheet_content_box':[left,y,left+width,y+height],
                            'native_crop_box':list(crop),'scale_native_to_sheet':[width/crop_width,height/crop_height],
                            'raw_file':str(row['raw']),'overlay_file':str(row['overlay']) if row['overlay'] else None})
    sheet.save(folder/'sheet.png')
    report = {'schema':'ass-studio.evidence.v1','manifest':str(source),
              'manifest_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
              'native_size':list(native_size),'ass_offset_ms':ass_offset_ms,
              'sheet':str(folder/'sheet.png'),'panels':mapping,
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


def compare_images(before, after, output, roi=None, force=False, hf_grain=False, native_crop=None):
    Image, _, _ = imaging()
    np = _numpy()
    source_a, source_b, folder = Path(before).resolve(), Path(after).resolve(), Path(output).resolve()
    native_crop_path = Path(native_crop).resolve() if native_crop else None
    outputs = [folder/'difference.png', folder/'blend.png', folder/'compare.json']
    if native_crop_path is not None:
        outputs.append(native_crop_path)
    preflight(outputs, [source_a, source_b], force)
    roi_box = parse_roi_spec(roi)
    with Image.open(source_a) as a, Image.open(source_b) as b:
        if a.size != b.size:
            raise ValueError('Image dimensions differ; no implicit resizing is allowed')
        crop = checked_roi(roi_box, a.size)
        left, right = a.convert('RGBA').crop(crop), b.convert('RGBA').crop(crop)
        grain_report = _compute_hf_grain(a, b, crop, sigma=1.5) if hf_grain else None
        full_a = a.copy() if native_crop_path is not None else None
        full_b = b.copy() if native_crop_path is not None else None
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
    report={'schema':'ass-studio.compare.v1','before':str(source_a),'after':str(source_b),
            'native_crop_box':list(crop),'changed_pixels':int(changed.sum()),'roi_pixels':int(changed.size),
            'max_premultiplied_rgba_error_255':float(delta.max()*255),
            'rmse_premultiplied_rgba_255':float(np.sqrt((delta**2).mean())*255),
            'limits':'Premultiplied RGBA difference, ignoring invisible RGB. Heatmap is amplified 8x; metrics measure this ROI only, not semantic correctness.'}
    if grain_report is not None:
        report['hf_grain'] = grain_report
    if native_crop_path is not None:
        report['native_crop'] = _save_native_crop_panel(full_a, full_b, left, right, heat, crop, native_crop_path)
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


def _save_audit_strip(pairs, out_path):
    Image, ImageDraw, ImageFont = imaging()
    gap = 8
    header_h = 20
    np = _numpy()
    rows = []
    max_row_w = 0
    for idx, raw_p, burn_p in pairs:
        with Image.open(raw_p) as r_im, Image.open(burn_p) as b_im:
            r_rgb = r_im.convert('RGB')
            b_rgb = b_im.convert('RGB')
            if r_rgb.size != b_rgb.size:
                raise ValueError('Audit raw and burned frame dimensions differ')
            diff = np.abs(np.asarray(r_rgb, dtype=np.float32) - np.asarray(b_rgb, dtype=np.float32))
            heat = np.rint(np.clip(diff.max(axis=2) * 8.0, 0, 255)).astype(np.uint8)
            d_rgb = Image.fromarray(heat, mode='L').convert('RGB')
            rows.append((idx, r_rgb, b_rgb, d_rgb, float(diff.mean()), float(diff.max())))
            max_row_w = max(max_row_w, r_rgb.width * 3 + gap * 4)
    total_h = gap + sum(header_h + r[1].height + gap for r in rows)
    if max_row_w * total_h > 80_000_000:
        raise ValueError('Audit crop strip exceeds 80M pixels; choose fewer --audit-frames')
    strip = Image.new('RGB', (max_row_w, total_h), '#171b22')
    draw = ImageDraw.Draw(strip)
    font = ImageFont.load_default()
    y = gap
    for idx, r_rgb, b_rgb, d_rgb, mae, _ in rows:
        w, h = r_rgb.size
        for col, (label, tile) in enumerate([
            (f'f{idx} raw', r_rgb),
            (f'f{idx} burned', b_rgb),
            (f'f{idx} diff 8x (MAE {mae:.2f})', d_rgb),
        ]):
            x = gap + col * (w + gap)
            draw.text((x, y + 2), label, fill='white', font=font)
            strip.paste(tile, (x, y + header_h))
        y += header_h + h + gap
    out_path.parent.mkdir(parents=True, exist_ok=True)
    strip.save(out_path)
    return [{'frame_index_0based': int(r[0]), 'mae_rgb_255': r[4], 'max_diff_rgb_255': r[5]} for r in rows]


def preview_burn(ass_file, video, out, font_dir=None, audit_frames=None, crop_out=None,
                 matrix='auto', force=False):
    ass_path = Path(ass_file).resolve()
    video_path = Path(video).resolve()
    out_path = Path(out).resolve()
    font_dir_path = Path(font_dir).resolve() if font_dir else None
    crop_out_path = Path(crop_out).resolve() if crop_out else None

    if not ass_path.is_file():
        raise ValueError(f'ASS file does not exist: {ass_file}')
    if not video_path.is_file():
        raise ValueError(f'Video file does not exist: {video}')
    if font_dir_path is not None and not font_dir_path.is_dir():
        raise ValueError(f'Font directory does not exist: {font_dir}')
    if matrix not in ('bt709', 'bt601', 'auto'):
        raise ValueError('--matrix must be bt709, bt601, or auto')

    frames_to_audit = None
    if audit_frames is not None:
        frames_to_audit = sorted(set(parse_int_list(audit_frames, 'audit-frames')))
        if frames_to_audit[0] < 0:
            raise ValueError('--audit-frames must be nonnegative')
    elif crop_out_path is not None:
        frames_to_audit = [0]

    outputs = [out_path] + ([crop_out_path] if crop_out_path is not None else [])
    protected = [ass_path, video_path] + ([font_dir_path] if font_dir_path is not None else [])
    preflight(outputs, protected, force)

    video_frames = _sibling('video_frames')
    warnings = []
    audit_records = []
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
        if str(ct or '').lower() in ('smpte2084', 'arib-std-b67') or str(cp or '').lower() == 'bt2020':
            warnings.append(f'Source video appears HDR ({cp}/{ct}); preview-burn renders SDR BT.709 without tone-mapping.')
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

        if pix_fmt == 'pal8':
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

        out_ext = out_path.suffix if re.fullmatch(r'\.[A-Za-z0-9]{1,8}', out_path.suffix) else '.mp4'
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

        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged_out), str(out_path))

        if frames_to_audit is not None:
            burned_link = tmp / f'verify{out_ext}'
            os.symlink(out_path, burned_link)
            raw_dir = tmp / 'audit_raw'
            burn_dir = tmp / 'audit_burn'
            raw_rep = video_frames.extract(vid_link, frames_to_audit, raw_dir, force=True)
            burn_rep = video_frames.extract(burned_link, frames_to_audit, burn_dir, force=True)
            pairs = [
                (r['frame_index_0based'], Path(r['file']), Path(b['file']))
                for r, b in zip(raw_rep['frames'], burn_rep['frames'])
            ]
            if crop_out_path is not None:
                audit_records = _save_audit_strip(pairs, crop_out_path)
            else:
                Image, _, _ = imaging()
                np = _numpy()
                for idx, rp, bp in pairs:
                    with Image.open(rp) as ri, Image.open(bp) as bi:
                        diff = np.abs(np.asarray(ri.convert('RGB'), dtype=np.float32) - np.asarray(bi.convert('RGB'), dtype=np.float32))
                        audit_records.append({
                            'frame_index_0based': int(idx),
                            'mae_rgb_255': float(diff.mean()),
                            'max_diff_rgb_255': float(diff.max()),
                        })
    finally:
        tmp_dir.cleanup()

    return {
        'schema': 'ass-studio.preview-burn.v1',
        'ass': str(ass_path),
        'video': str(video_path),
        'out': str(out_path),
        'font_dir': str(font_dir_path) if font_dir_path is not None else None,
        'requested_matrix': matrix,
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
        'crop_out': str(crop_out_path) if crop_out_path is not None else None,
    }


def _normalize_compare_roi_argv(argv):
    tokens = list(argv)
    if not tokens or tokens[0] != 'compare':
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
    sheet.add_argument('--roi',type=int,nargs=4,metavar=('LEFT','TOP','RIGHT','BOTTOM'))
    sheet.add_argument('--output',required=True);sheet.add_argument('--force',action='store_true')

    compare=commands.add_parser('compare');compare.add_argument('before');compare.add_argument('after')
    compare.add_argument('--roi',type=str,metavar='X,Y,W,H',help='ROI as x,y,w,h (or legacy 4 ints LEFT TOP RIGHT BOTTOM)')
    compare.add_argument('--output',required=True);compare.add_argument('--force',action='store_true')
    compare.add_argument('--hf-grain',action='store_true',help='Compute HF grain (im - GaussianBlur sigma=1.5) std in ROI vs dilated background ring')
    compare.add_argument('--native-crop',metavar='OUT_PNG',help='Save 1:1 native-res crop panel alongside overview comparison')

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
    calib.add_argument('--playres',default='1920x1080')
    calib.add_argument('--size',default='1920x1080')
    calib.add_argument('--storage-size',default=None,help='Optional libass storage size (defaults to --playres)')
    calib.add_argument('--scaled-border',choices=('yes','no'),default='yes')
    calib.add_argument('--bar-width',type=int,default=160)
    calib.add_argument('--target-sigma',type=float,default=None)
    calib.add_argument('--report',metavar='OUT_JSON')
    calib.add_argument('--force',action='store_true')

    burn=commands.add_parser('preview-burn')
    burn.add_argument('ass')
    burn.add_argument('--video',required=True)
    burn.add_argument('--out',required=True)
    burn.add_argument('--font-dir',default=None)
    burn.add_argument('--audit-frames',default=None,help='Comma-separated 0-based frame indices to audit')
    burn.add_argument('--crop-out',default=None,metavar='OUT_PNG')
    burn.add_argument('--matrix',choices=('bt709','bt601','auto'),default='auto')
    burn.add_argument('--force',action='store_true')

    args=parser.parse_args(norm_argv)
    try:
        if args.command=='times':
            print(json.dumps(render_times(args.manifest,args.ass_offset_ms)))
        elif args.command=='sheet':
            report=make_sheet(args.manifest,args.output,args.roi,args.columns,args.width,
                              args.render_report,args.ass_offset_ms,args.points_csv,args.force)
            print(json.dumps({'sheet':report['sheet'],'panels':len(report['panels'])}))
        elif args.command=='compare':
            print(json.dumps(compare_images(args.before,args.after,args.output,args.roi,args.force,
                                            hf_grain=args.hf_grain,native_crop=args.native_crop)))
        elif args.command=='seam-check':
            report=seam_check(args.ass,args.boundaries_ms,args.window_ms,args.size,args.font_dir,
                              args.roi,args.max_mae,args.report,args.force)
            print(json.dumps(report))
            return 0 if report['passed'] else 3
        elif args.command=='blur-calib':
            report=blur_calib(args.blurs,args.playres,args.size,args.scaled_border,args.bar_width,
                              args.target_sigma,args.storage_size,args.report,args.force)
            print(json.dumps(report))
        else:
            report=preview_burn(args.ass,args.video,args.out,args.font_dir,args.audit_frames,
                                args.crop_out,args.matrix,args.force)
            print(json.dumps(report))
        return 0
    except (ValueError,OSError,KeyError,TypeError,InvalidOperation,subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr);return 2


if __name__=='__main__':
    sys.exit(main())
