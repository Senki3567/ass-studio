#!/usr/bin/env python3
"""Probe a video and extract exact zero-based native frame indices in one pass."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def probe(path):
    args = ['ffprobe', '-v', 'error', '-show_entries',
        'format=duration,start_time:stream=index,codec_type,codec_name,pix_fmt,width,height,'
        'r_frame_rate,avg_frame_rate,start_time,sample_aspect_ratio,color_space,color_range,'
        'color_transfer,color_primaries,sample_rate,channels:stream_tags=language,title:'
        'stream_disposition=attached_pic', '-of', 'json', str(path)]
    result = subprocess.run(args, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


_FFMPEG_FILTER_CACHE = None


def ffmpeg_available_filters():
    """Return set of available ffmpeg filter names (cached)."""
    global _FFMPEG_FILTER_CACHE
    if _FFMPEG_FILTER_CACHE is not None:
        return _FFMPEG_FILTER_CACHE
    found = set()
    try:
        proc = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True, timeout=10)
        for line in (proc.stdout or '').splitlines():
            m = re.match(r'^\s*[T.S.C.]+\s+([A-Za-z0-9_]+)\s+', line)
            if m:
                found.add(m.group(1))
    except (OSError, subprocess.TimeoutExpired):
        pass
    _FFMPEG_FILTER_CACHE = found
    return found


def probe_color_info(metadata):
    """Inspect probed metadata for primary video stream color space and HDR status."""
    streams = [
        s for s in metadata.get('streams', [])
        if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')
    ]
    if not streams:
        return {
            'is_hdr': False,
            'hdr_standard': None,
            'color_space': None,
            'color_primaries': None,
            'color_transfer': None,
            'color_range': None,
            'pix_fmt': None,
        }
    v0 = streams[0]
    cs = (v0.get('color_space') or '').strip()
    cp = (v0.get('color_primaries') or '').strip()
    ct = (v0.get('color_transfer') or '').strip()
    cr = (v0.get('color_range') or '').strip()
    pix_fmt = (v0.get('pix_fmt') or '').strip()
    ct_low, cp_low = ct.lower(), cp.lower()
    hdr_standard = None
    if ct_low == 'smpte2084':
        hdr_standard = 'PQ'
    elif ct_low == 'arib-std-b67':
        hdr_standard = 'HLG'
    elif cp_low == 'bt2020':
        hdr_standard = 'BT2020'
    return {
        'is_hdr': hdr_standard is not None,
        'hdr_standard': hdr_standard,
        'color_space': cs or None,
        'color_primaries': cp or None,
        'color_transfer': ct or None,
        'color_range': cr or None,
        'pix_fmt': pix_fmt or None,
    }


def build_hdr_tonemap_vf(color_info, tonemap='off', npl=100, available_filters=None):
    """Build optional HDR->BT.709 Hable tone-mapping filter string and warnings."""
    if tonemap not in ('off', 'auto'):
        raise ValueError('--tonemap must be off or auto')
    warnings = []
    if not color_info.get('is_hdr'):
        return None, warnings
    desc = f"{color_info.get('hdr_standard')} ({color_info.get('color_primaries')}/{color_info.get('color_transfer')})"
    if tonemap == 'off':
        warnings.append(
            f'Source video probes as HDR {desc}; extracting raw SDR PNG without tone-mapping '
            '(pass --tonemap auto to convert to BT.709 SDR).'
        )
        return None, warnings
    filters = available_filters if available_filters is not None else ffmpeg_available_filters()
    if 'zscale' in filters and 'tonemap' in filters:
        vf = (
            f'zscale=t=linear:npl={int(npl)},format=gbrpf32le,'
            'zscale=p=bt709,tonemap=hable:desat=0,'
            'zscale=t=bt709:m=bt709:r=tv,format=rgb24'
        )
        return vf, warnings
    if 'tonemap' in filters:
        warnings.append(
            f'HDR {desc} detected with --tonemap auto, but ffmpeg lacks zscale (libzimg); '
            'falling back to basic tonemap=hable without linear zscale.'
        )
        return 'format=gbrpf32le,tonemap=hable:desat=0,format=rgb24', warnings
    warnings.append(
        f'HDR {desc} detected with --tonemap auto, but ffmpeg lacks both zscale and tonemap filters; '
        'proceeding without tone-mapping.'
    )
    return None, warnings


def _contact_sheet_columns(count, max_columns=12):
    """Choose adaptive grid columns so contact sheets stay roughly 16:9 across small and 100+ frame runs."""
    n = max(1, int(count))
    if n <= 3:
        return n
    return max(2, min(max_columns, math.ceil(math.sqrt(n))))


def _is_compact_mode(flag=False):
    return bool(flag) or os.environ.get('ASS_STUDIO_COMPACT', '').strip().lower() in ('1', 'true', 'yes', 'on')


def _format_cli_output(output_dir, result, compact=False):
    out_resolved = str(Path(output_dir).resolve())
    frames = result['frames']
    if not _is_compact_mode(compact):
        return {
            'output': out_resolved,
            'frames': frames,
            'color_info': result.get('color_info'),
            'tonemap_applied': result.get('tonemap_applied'),
            'warnings': result.get('warnings', []),
            'contact_sheet': result.get('contact_sheet'),
        }
    if len(frames) > 3:
        sample_frames = [frames[0], frames[1], frames[-1]]
    else:
        sample_frames = frames
    frame_range = [frames[0]['frame_index_0based'], frames[-1]['frame_index_0based']] if frames else None
    return {
        'output': out_resolved,
        'frames_json': str(Path(output_dir).resolve() / 'frames.json'),
        'frame_count': len(frames),
        'frame_range': frame_range,
        'sample_frames': sample_frames,
        'color_info': result.get('color_info'),
        'tonemap_applied': result.get('tonemap_applied'),
        'warnings': result.get('warnings', []),
        'contact_sheet': result.get('contact_sheet'),
        'compact': True,
    }


def extract(video, frames, output, force=False, tonemap='off', tonemap_npl=100):
    video, output = Path(video).resolve(), Path(output).resolve()
    if not video.is_file():
        raise ValueError('Input video does not exist')
    frames = sorted(set(frames))
    if not frames or frames[0] < 0:
        raise ValueError('Choose at least one nonnegative native frame index')
    metadata = probe(video)
    streams = [s for s in metadata.get('streams', []) if s.get('codec_type') == 'video']
    if not streams or streams[0].get('disposition', {}).get('attached_pic'):
        raise ValueError('First video stream is absent or an attached picture; select the source explicitly')
    color_info = probe_color_info(metadata)
    tonemap_vf, warnings = build_hdr_tonemap_vf(color_info, tonemap=tonemap, npl=tonemap_npl)
    paths = [output / f'frame_{n:06d}.png' for n in frames]
    if not force and any(p.exists() for p in paths + [output / 'frames.json', output / 'contact_sheet.jpg']):
        raise ValueError('Output artifacts already exist; use another folder or --force intentionally')
    output.mkdir(parents=True, exist_ok=True)
    runs = []
    run_start = run_end = frames[0]
    for _n in frames[1:]:
        if _n == run_end + 1:
            run_end = _n
        else:
            runs.append((run_start, run_end))
            run_start = run_end = _n
    runs.append((run_start, run_end))
    selector = '+'.join(
        f'eq(n\\,{a})' if a == b else f'between(n\\,{a}\\,{b})'
        for a, b in runs
    )
    vf_chain = f'select={selector},showinfo'
    if tonemap_vf:
        vf_chain = f'{vf_chain},{tonemap_vf}'
    with tempfile.TemporaryDirectory(prefix='extract-', dir=output) as temp:
        pattern = str(Path(temp) / '%06d.png')
        args = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'info', '-threads', '2',
                '-copyts', '-i', str(video), '-map', '0:v:0', '-an', '-sn', '-dn',
                '-vf', vf_chain, '-fps_mode', 'passthrough',
                '-frames:v', str(len(frames)), '-start_number', '0', '-y', pattern]
        proc = subprocess.run(args, capture_output=True, text=True)
        if proc.returncode and "Unrecognized option 'fps_mode'" in proc.stderr:
            args_legacy = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'info', '-threads', '2',
                           '-copyts', '-i', str(video), '-map', '0:v:0', '-an', '-sn', '-dn',
                           '-vf', vf_chain, '-vsync', '0',
                           '-frames:v', str(len(frames)), '-start_number', '0', '-y', pattern]
            proc = subprocess.run(args_legacy, capture_output=True, text=True)
        if proc.returncode:
            raise ValueError('ffmpeg extraction failed:\n' + proc.stderr[-4000:])
        pts = re.findall(r'\bn:\s*\d+\s+pts:\s*\S+\s+pts_time:([^\s]+)', proc.stderr)
        images = sorted(Path(temp).glob('*.png'))
        if len(images) != len(frames) or len(pts) != len(frames):
            raise ValueError(f'Requested {len(frames)} frames, decoded {len(images)} images / {len(pts)} timestamps')
        records = []
        for index, stamp, src, dest in zip(frames, pts, images, paths):
            shutil.move(str(src), dest)
            records.append({'frame_index_0based': index, 'pts_time_s': float(stamp),
                            'pts_time_text': stamp, 'pts_ms_rounded': round(float(stamp) * 1000),
                            'file': str(dest)})
    stat = video.stat()
    report = {'source': str(video), 'source_bytes': stat.st_size,
              'source_mtime_ns': stat.st_mtime_ns, 'probe': metadata,
              'color_info': color_info,
              'tonemap_requested': tonemap,
              'tonemap_applied': bool(tonemap_vf),
              'warnings': warnings,
              'method': 'Decoded from native frame zero; select before showinfo, no fps resampling, copyts enabled',
              'frames': records}
    try:
        from PIL import Image, ImageDraw
        width, thumb_height = 480, 270
        columns = _contact_sheet_columns(len(records))
        rows = (len(records) + columns - 1) // columns
        sheet = Image.new('RGB', (columns * width, rows * (thumb_height + 28)), '#161b22')
        draw = ImageDraw.Draw(sheet)
        for i, row in enumerate(records):
            x, y = i % columns * width, i // columns * (thumb_height + 28)
            with Image.open(row['file']) as image:
                image = image.convert('RGB'); image.thumbnail((width, thumb_height))
                sheet.paste(image, (x, y))
            draw.text((x + 8, y + thumb_height + 4),
                      f"frame {row['frame_index_0based']} | PTS {row['pts_time_text']} s", fill='white')
        sheet.save(output / 'contact_sheet.jpg', quality=92)
        report['contact_sheet'] = str(output / 'contact_sheet.jpg')
    except ImportError:
        report['contact_sheet'] = None
    (output / 'frames.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('video'); selection = p.add_mutually_exclusive_group(required=True)
    selection.add_argument('--frames', type=int, nargs='+')
    selection.add_argument('--range', type=int, nargs=2, metavar=('START', 'END'))
    p.add_argument('--step', type=int, default=1); p.add_argument('--output', required=True)
    p.add_argument('--tonemap', choices=('off', 'auto'), default='off',
                   help='HDR->BT.709 Hable tone-mapping (default: off; auto converts PQ/HLG streams)')
    p.add_argument('--tonemap-npl', type=int, default=100, help='Nominal peak luminance for zscale HDR tone-map (default: 100)')
    p.add_argument('--compact', action='store_true', help='Summarize frames list on stdout (full manifest remains in frames.json)')
    p.add_argument('--schema', action='store_true', help='Print JSON Schema + minimal example and exit 0')
    p.add_argument('--force', action='store_true')

    _schema_doc = {
        'schema': 'ass-studio.cli-schema.v1',
        'command': 'video_frames.py',
        'description': 'Probe a video and extract exact 0-based native frame PNGs + frames.json PTS manifest.',
        'required_args': ['video', '--frames|--range', '--output'],
        'optional_flags': ['--step', '--tonemap', '--tonemap-npl', '--force', '--compact'],
        'minimal_example': 'python3 scripts/video_frames.py video.mkv --frames 0 24 48 --tonemap auto --output frames/ --compact',
    }
    raw_argv = sys.argv[1:]
    if '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        if _is_compact_mode('--compact' in raw_argv):
            print(json.dumps(_schema_doc, ensure_ascii=False, separators=(',', ':')))
        else:
            print(json.dumps(_schema_doc, ensure_ascii=False, indent=2))
        return 0

    args = p.parse_args()
    if args.schema:
        if _is_compact_mode(args.compact):
            print(json.dumps(_schema_doc, ensure_ascii=False, separators=(',', ':')))
        else:
            print(json.dumps(_schema_doc, ensure_ascii=False, indent=2))
        return 0
    try:
        if args.step < 1:
            raise ValueError('--step must be positive')
        if args.range and args.range[1] < args.range[0]:
            raise ValueError('Range end precedes start')
        frames = args.frames if args.frames is not None else list(range(args.range[0], args.range[1] + 1, args.step))
        result = extract(args.video, frames, args.output, args.force, tonemap=args.tonemap, tonemap_npl=args.tonemap_npl)
        payload = _format_cli_output(args.output, result, compact=args.compact)
        if _is_compact_mode(args.compact):
            print(json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr); return 2


if __name__ == '__main__':
    sys.exit(main())
