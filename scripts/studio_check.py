#!/usr/bin/env python3
"""Report local ASS Studio prerequisites without installing or changing settings."""
import argparse
import ctypes.util
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


def _find_onnxruntime(skill_root: Path) -> dict:
    spec = importlib.util.find_spec('onnxruntime')
    if spec is not None:
        try:
            ver = importlib.metadata.version('onnxruntime')
        except importlib.metadata.PackageNotFoundError:
            ver = None
        return {'available': True, 'version': ver, 'source': 'active_python'}

    py_tag = f'python{sys.version_info.major}.{sys.version_info.minor}'
    venv_sites = [
        skill_root / '.venv' / 'lib' / py_tag / 'site-packages',
        Path.home() / '.local' / 'share' / 'ass-studio' / '.venv' / 'lib' / py_tag / 'site-packages',
    ]
    for sp in venv_sites:
        if (sp / 'onnxruntime').is_dir():
            return {'available': True, 'version': None, 'source': str(sp)}
    return {'available': False, 'version': None, 'source': None}


def _check_fontforge_sys(probe: bool = False) -> dict:
    sys_py = '/usr/bin/python3'
    if not Path(sys_py).exists():
        return {'available': False, 'python': None}
    if not probe:
        # Fast spec check on system python3
        try:
            p = subprocess.run([sys_py, '-c', 'import fontforge; print(fontforge.version())'], capture_output=True, text=True, timeout=8)
            if p.returncode == 0:
                return {'available': True, 'python': sys_py, 'version': p.stdout.strip()}
        except (OSError, subprocess.TimeoutExpired):
            pass
        return {'available': False, 'python': sys_py}
    try:
        p = subprocess.run([sys_py, '-c', 'import fontforge; print(fontforge.version())'], capture_output=True, text=True, timeout=10)
        return {'available': p.returncode == 0, 'python': sys_py, 'version': p.stdout.strip() if p.returncode == 0 else None}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {'available': False, 'python': sys_py, 'error': str(exc)}


def _resolve_font_db(skill_root: Path) -> dict:
    cands = [
        os.environ.get('ASS_STUDIO_FONT_DB', ''),
        str(skill_root / 'data' / 'font_intel.sqlite'),
        str(Path.home() / '.local/share/ass-studio/font_intel.sqlite'),
        str(Path.cwd() / 'font_intel.sqlite'),
    ]
    for c in cands:
        if c and Path(c).expanduser().is_file():
            return {'available': True, 'path': str(Path(c).expanduser().resolve())}
    return {'available': False, 'path': str(Path.home() / '.local/share/ass-studio/font_intel.sqlite')}


def _resolve_fontdna_model(skill_root: Path) -> dict:
    manifest_p = skill_root / 'models' / 'fontdna-v2' / 'manifest.json'
    env_cache = os.environ.get('ASS_STUDIO_CACHE_DIR', '').strip()
    if env_cache:
        cache_dir = Path(env_cache).expanduser()
    elif os.environ.get('XDG_CACHE_HOME', '').strip():
        cache_dir = Path(os.environ['XDG_CACHE_HOME'].strip()).expanduser() / 'ass-studio'
    else:
        cache_dir = Path.home() / '.cache' / 'ass-studio'
    cands = []
    if os.environ.get('ASS_STUDIO_FONTDNA_MODEL', '').strip():
        cands.append(Path(os.environ['ASS_STUDIO_FONTDNA_MODEL'].strip()).expanduser())
    cands.extend([
        skill_root / 'models' / 'fontdna-v2' / 'glyphdna.onnx',
        cache_dir / 'models' / 'fontdna-v2' / 'glyphdna.onnx',
        Path.home() / '.local' / 'share' / 'ass-studio' / 'models' / 'fontdna-v2' / 'glyphdna.onnx',
    ])
    for c in cands:
        if c.is_file():
            return {
                'available': True,
                'path': str(c.resolve()),
                'manifest_available': manifest_p.is_file(),
                'manifest_path': str(manifest_p),
            }
    return {
        'available': False,
        'path': str(cache_dir / 'models' / 'fontdna-v2' / 'glyphdna.onnx'),
        'manifest_available': manifest_p.is_file(),
        'manifest_path': str(manifest_p),
    }


def _resolve_fontrec_model(skill_root: Path) -> dict:
    manifest_p = skill_root / 'models' / 'fontrec' / 'manifest.json'
    default_rel = Path('models') / 'fontrec' / 'fontrec_fp16.onnx'
    rel_path = default_rel
    if manifest_p.is_file():
        try:
            manifest = json.loads(manifest_p.read_text(encoding='utf-8'))
            raw_rel = manifest.get('cache_relpath')
            if isinstance(raw_rel, str) and raw_rel.strip():
                cand_rel = Path(raw_rel.strip())
                if not cand_rel.is_absolute() and '..' not in cand_rel.parts:
                    rel_path = cand_rel
        except (OSError, json.JSONDecodeError):
            pass
    env_cache = os.environ.get('ASS_STUDIO_CACHE_DIR', '').strip()
    if env_cache:
        cache_dir = Path(env_cache).expanduser()
    elif os.environ.get('XDG_CACHE_HOME', '').strip():
        cache_dir = Path(os.environ['XDG_CACHE_HOME'].strip()).expanduser() / 'ass-studio'
    else:
        cache_dir = Path.home() / '.cache' / 'ass-studio'
    cands = []
    if os.environ.get('ASS_STUDIO_FONTREC_MODEL', '').strip():
        cands.append(Path(os.environ['ASS_STUDIO_FONTREC_MODEL'].strip()).expanduser())
    for rel in (rel_path, default_rel):
        cands.extend([
            skill_root / rel,
            cache_dir / rel,
            Path.home() / '.local' / 'share' / 'ass-studio' / rel,
        ])
    for c in cands:
        if c.is_file():
            return {
                'available': True,
                'path': str(c.resolve()),
                'manifest_available': manifest_p.is_file(),
                'manifest_path': str(manifest_p),
            }
    return {
        'available': False,
        'path': str(cache_dir / rel_path),
        'manifest_available': manifest_p.is_file(),
        'manifest_path': str(manifest_p),
    }


def inspect_environment(probe=False):
    skill_root = Path(__file__).resolve().parent.parent
    modules = {}
    for module, package in [('PIL', 'Pillow'), ('numpy', 'numpy'), ('scipy', 'scipy'),
                            ('cv2', 'opencv-python'), ('fontTools', 'fonttools')]:
        available = importlib.util.find_spec(module) is not None
        try:
            version = importlib.metadata.version(package) if available else None
        except importlib.metadata.PackageNotFoundError:
            version = None
        modules[module] = {'available': available, 'version': version}

    modules['onnxruntime'] = _find_onnxruntime(skill_root)
    optional_modules = {}
    for module, package in [
        ('uharfbuzz', 'uharfbuzz'),
        ('vtracer', 'vtracer'),
        ('svgelements', 'svgelements'),
        ('picosvg', 'picosvg'),
        ('pathops', 'skia-pathops'),
        ('pyclipr', 'pyclipr'),
        ('shapely', 'shapely'),
    ]:
        available = importlib.util.find_spec(module) is not None
        try:
            version = importlib.metadata.version(package) if available else None
        except importlib.metadata.PackageNotFoundError:
            version = None
        optional_modules[module] = {'available': available, 'version': version, 'package': package}

    ff_info = _check_fontforge_sys(probe=probe)
    font_db_info = _resolve_font_db(skill_root)
    fontdna_info = _resolve_fontdna_model(skill_root)
    fontrec_info = _resolve_fontrec_model(skill_root)
    onnx_model_ok = bool(fontdna_info['available'])

    commands = {name: {'path': shutil.which(name)} for name in
                ['ffmpeg', 'ffprobe', 'mpv', 'blender', 'aegisub-cli', 'hikarisub', 'alass', 'alass-cli', 'claude', 'opencode', 'agy']}
    def _which_any(*cands):
        for c in cands:
            p = shutil.which(c)
            if p:
                return p
            cp = Path(c).expanduser()
            if cp.is_file() and os.access(cp, os.X_OK):
                return str(cp)
        return None
    artcraft_suite = {
        'vectorcraft': _which_any('vectorcraft-cli', '/usr/bin/vectorcraft-cli', '/snap/bin/vectorcraft.cli', 'vectorcraft.cli'),
        'effectcraft': _which_any('effectcraft-cli', '/usr/bin/effectcraft-cli', '/snap/bin/effectcraft.cli', 'effectcraft.cli'),
        'photocraft': _which_any('photocraft-cli', '/usr/bin/photocraft-cli', '/snap/bin/photocraft.cli', 'photocraft.cli'),
        'craft_ai_mcp': _which_any('craft-ai-mcp', '/usr/bin/craft-ai-mcp', '/usr/local/bin/craft-ai-mcp'),
        'artcraft_launcher': _which_any('artcraft-launcher', '/usr/bin/artcraft-launcher', 'craft-launcher'),
        'hikarisub': _which_any('hikarisub', '/usr/bin/hikarisub', '/opt/hikarisub/hikarisub', '/usr/local/bin/hikarisub'),
    }
    artcraft_ready = all(artcraft_suite[k] for k in ('vectorcraft', 'effectcraft', 'photocraft'))
    hikarisub_ready = bool(artcraft_suite['hikarisub'])
    if probe:
        # Probe only documented version switches, never initialize a harness/session.
        for name, switch in [('ffmpeg', '-version'), ('ffprobe', '-version'), ('blender', '--version'), ('hikarisub', '--version')]:
            if not commands[name]['path']:
                continue
            try:
                p = subprocess.run([commands[name]['path'], switch], capture_output=True,
                                   text=True, timeout=15)
                lines = (p.stdout + p.stderr).splitlines()
                commands[name].update(exit_code=p.returncode, version_line=lines[0] if lines else '')
            except (OSError, subprocess.TimeoutExpired) as exc:
                commands[name]['probe_error'] = str(exc)

    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        libass = _common.find_libass_path()
    except ImportError:
        libass = ctypes.util.find_library('ass')
        if not libass:
            import ctypes as _ct
            for _cand in ('libass.so.9', 'libass.so.5', 'libass.so', 'libass.dylib', 'libass.9.dylib', 'ass.dll', 'libass-9.dll'):
                try:
                    _ct.CDLL(_cand)
                    libass = _cand
                    break
                except OSError:
                    continue
    return {
        'schema': 'ass-studio.environment.v1',
        'skill_root': str(skill_root),
        'python': {'executable': sys.executable, 'version': platform.python_version()},
        'platform': platform.system(),
        'commands': commands,
        'artcraft_suite': artcraft_suite,
        'modules': modules,
        'optional_modules': optional_modules,
        'fontforge': ff_info,
        'libass_library': libass,
        'font_assets': {
            'font_intel_sqlite': font_db_info,
            'fontdna_onnx': fontdna_info,
            'fontrec_onnx': fontrec_info,
        },
        'capabilities': {
            'field_edits': True,
            'frame_extraction': all(commands[n]['path'] for n in ['ffmpeg', 'ffprobe']),
            'mpv_true_color_probe': bool(commands['mpv']['path']),
            'artcraft_production_suite_ready': artcraft_ready,
            'hikarisub_ready': hikarisub_ready,
            'evidence_images': modules['PIL']['available'],
            'landmark_fitting': modules['numpy']['available'],
            'motion_reverse_and_compile': bool(modules['PIL']['available'] and modules['numpy']['available']),
            'layout_overflow_scan': bool(libass),
            'rgba_render_prerequisites': bool(libass and modules['PIL']['available'] and modules['numpy']['available']),
            'font_db_ready': bool(font_db_info['available'] and modules['fontTools']['available'] and modules['cv2']['available']),
            'font_dna_onnx_ready': bool(onnx_model_ok and modules['onnxruntime']['available']),
            'vi_font_patch_ready': bool(libass and modules['fontTools']['available'] and modules['cv2']['available'] and ff_info['available']),
            'vietnamese_gpos_shaping': optional_modules['uharfbuzz']['available'],
            'bezier_tracing_vtracer': optional_modules['vtracer']['available'],
            'svg_full_parser': optional_modules['svgelements']['available'],
            'bezier_boolean_pathops': optional_modules['pathops']['available'],
            'polygon_offset_pyclipr': optional_modules['pyclipr']['available'],
            'external_alass_sync': bool(commands['alass']['path'] or commands['alass-cli']['path']),
            'image_perception': 'unknown: verify the current model and image-view tool',
            'automation_macros': 'unknown: binary, include paths, script dependencies and display need a real macro trial',
        },
        'limits': 'Availability is not an end-to-end test. No credentials or harness configuration were read.'
    }


def main(argv=None):
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import _common
        agent_io = _common.load_agent_io()
    except ImportError:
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
                def is_compact(flag=False):
                    return bool(flag) or os.environ.get('ASS_STUDIO_COMPACT', '').strip().lower() in ('1', 'true', 'yes', 'on')

                @classmethod
                def emit_json(cls, data, *, compact=False, max_items=10, report_path=None, stream=None):
                    out = stream if stream is not None else sys.stdout
                    print(json.dumps(data, ensure_ascii=False, separators=(',', ':') if cls.is_compact(compact) else None, indent=None if cls.is_compact(compact) else 2), file=out)

                @classmethod
                def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                    cls.emit_json(schema_dict, compact=compact, stream=stream)
                    return 0

            agent_io = _AgentIOFallback

    _schema_doc = {
        'schema': 'ass-studio.cli-schema.v1',
        'command': 'studio_check.py',
        'required_args': [],
        'optional_flags': ['--probe', '--compact', '--schema'],
        'minimal_example': 'python3 scripts/studio_check.py --probe --compact',
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', action='store_true', help='Also run bounded ffmpeg/ffprobe/Blender version probes')
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)
    args = parser.parse_args(argv)
    if getattr(args, 'schema', False):
        return agent_io.emit_schema(_schema_doc, compact=args.compact)
    agent_io.emit_json(inspect_environment(args.probe), compact=args.compact)
    return 0


if __name__ == '__main__':
    sys.exit(main())
