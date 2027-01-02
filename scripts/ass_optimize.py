#!/usr/bin/env python3
"""Guarded Dual-Clock FBF near-lossless cache optimizer for ASS subtitles.

Merges contiguous frame-by-frame (FBF) Dialogue events whose visual content is
identical byte-for-byte outside \\pos/\\clip translation within --max-px-err,
enforcing 5 mandatory safety guards. This optimization is strictly NEAR-LOSSLESS
(not mathematically lossless) whenever --max-px-err > 0.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import sys
import tempfile

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from ass_tools import Document, timestamp_ms

_NUM = r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?'
BLOCK_RE = re.compile(r'\{([^}]*)\}')
FORBIDDEN_TAG_RE = re.compile(r'\\(?:t|move|fad|fade)\s*\(|\\(?:kf?|K|kt)\s*-?\d|\\ko(?!0(?![0-9]))\s*-?\d')
POS_RE = re.compile(rf'\\pos\(\s*({_NUM})\s*,\s*({_NUM})\s*\)')
CLIP_RE = re.compile(r'\\(i?clip)\(([^)]*)\)')
ORG_RE = re.compile(rf'\\org\(\s*({_NUM})\s*,\s*({_NUM})\s*\)')
DRAW_TOK_RE = re.compile(rf'[mnlbspc]|{_NUM}')
GRAIN_NAME_RE = re.compile(r'grain', re.IGNORECASE)

TAG_NUM_PATTERNS = {
    'frz': re.compile(rf'\\frz?(?![xy])({_NUM})'),
    'frx': re.compile(rf'\\frx({_NUM})'),
    'fry': re.compile(rf'\\fry({_NUM})'),
    'fscx': re.compile(rf'\\fscx({_NUM})'),
    'fscy': re.compile(rf'\\fscy({_NUM})'),
    'fax': re.compile(rf'\\fax({_NUM})'),
    'fay': re.compile(rf'\\fay({_NUM})'),
    'fs': re.compile(rf'\\fs(?![cp])({_NUM})'),
    'blur': re.compile(rf'\\blur({_NUM})'),
    'an': re.compile(r'\\an([1-9])(?![0-9])'),
    'p': re.compile(r'\\p(\d+)(?![a-zA-Z])'),
}
FN_RE = re.compile(r'\\fn([^\\}]*)')

TRANSFORM_STRIP_RE = re.compile(
    rf'\\(?:frz?(?![xy])|frx|fry|fscx|fscy|fax|fay){_NUM}|\\org\(\s*{_NUM}\s*,\s*{_NUM}\s*\)'
)

SHARP_BLUR_MIN = 1.5
GUARDED_MAX_THRESH_PX = 0.10
MONOTONIC_MIN_FRAMES = 4
MONOTONIC_COS_MIN = 0.80


def _fmt_num(val, decimals=3):
    s = f'{float(val):.{decimals}f}'.rstrip('0').rstrip('.')
    return '0' if s in ('', '-0') else s


def _parse_drawing_bbox(drawing_str, scale_exp):
    tokens = DRAW_TOK_RE.findall(drawing_str)
    nums = [float(t) for t in tokens if t not in 'mnlbspc']
    if len(nums) < 2 or len(nums) % 2 != 0:
        return None
    xs = nums[0::2]
    ys = nums[1::2]
    scale = float(2 ** (scale_exp - 1))
    return (min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale)


def _parse_clip(kind, body):
    parts = body.split(',')
    if len(parts) == 4:
        try:
            vals = [float(p.strip()) for p in parts]
        except ValueError:
            return None
        if not all(math.isfinite(v) for v in vals):
            return None
        x1, y1, x2, y2 = vals
        return {
            'mode': 'rect',
            'kind': kind,
            'scale': 1,
            'vals': (x1, y1, x2, y2),
            'anchor': (x1, y1),
            'rel_shape': ('rect', kind, round(x2 - x1, 4), round(y2 - y1, 4)),
        }
    if len(parts) in (1, 2):
        if len(parts) == 2:
            s_str = parts[0].strip()
            if not s_str.isdigit() or int(s_str) < 1:
                return None
            scale = int(s_str)
            draw_body = parts[1]
            has_explicit_scale = True
        else:
            scale = 1
            draw_body = parts[0]
            has_explicit_scale = False
        tokens = DRAW_TOK_RE.findall(draw_body)
        if not tokens:
            return None
        # Verify no stray unexpected characters (outside tokens and whitespace).
        leftover = DRAW_TOK_RE.sub('', draw_body).strip()
        if leftover:
            return None
        cmds = []
        coords = []
        num_buf = []
        has_float = False
        for tok in tokens:
            if tok in 'mnlbspc':
                if num_buf:
                    return None
                cmds.append(tok)
            else:
                if '.' in tok or 'e' in tok or 'E' in tok:
                    has_float = True
                val = float(tok)
                if not math.isfinite(val):
                    return None
                num_buf.append(val)
                if len(num_buf) == 2:
                    coords.append((num_buf[0], num_buf[1]))
                    cmds.append('P')
                    num_buf.clear()
        if num_buf or not coords:
            return None
        s_factor = float(2 ** (scale - 1))
        x0, y0 = coords[0]
        rel = tuple((round(x - x0, 4), round(y - y0, 4)) for x, y in coords)
        return {
            'mode': 'vec',
            'kind': kind,
            'scale': scale,
            'has_explicit_scale': has_explicit_scale,
            'cmds': tuple(cmds),
            'coords': tuple(coords),
            'has_float': has_float,
            'anchor': (x0 / s_factor, y0 / s_factor),
            'rel_shape': ('vec', kind, scale, tuple(cmds), rel),
        }
    return None


def _render_translated_clip(clip_info, dx_px, dy_px):
    if clip_info['mode'] == 'rect':
        x1, y1, x2, y2 = clip_info['vals']
        return (
            f"\\{clip_info['kind']}("
            f"{_fmt_num(x1 + dx_px)},{_fmt_num(y1 + dy_px)},"
            f"{_fmt_num(x2 + dx_px)},{_fmt_num(y2 + dy_px)})"
        )
    s_factor = float(2 ** (clip_info['scale'] - 1))
    dx_r = dx_px * s_factor
    dy_r = dy_px * s_factor
    use_float = clip_info['has_float']
    out_toks = []
    ci = 0
    coords = clip_info['coords']
    for item in clip_info['cmds']:
        if item == 'P':
            nx = coords[ci][0] + dx_r
            ny = coords[ci][1] + dy_r
            ci += 1
            if use_float:
                out_toks.append(_fmt_num(nx))
                out_toks.append(_fmt_num(ny))
            else:
                out_toks.append(str(int(round(nx))))
                out_toks.append(str(int(round(ny))))
        else:
            out_toks.append(item)
    draw_str = ' '.join(out_toks)
    if clip_info['has_explicit_scale'] or clip_info['scale'] != 1:
        return f"\\{clip_info['kind']}({clip_info['scale']},{draw_str})"
    return f"\\{clip_info['kind']}({draw_str})"


@dataclass
class ParsedEvent:
    line: int
    ev: object
    layer: int
    start_ms: int
    end_ms: int
    start_str: str
    end_str: str
    style: str
    actor: str
    margin_l: str
    margin_r: str
    margin_v: str
    effect: str
    text: str
    plain_text: str = ''
    eligible: bool = True
    ineligible_reason: str = ''
    is_grain: bool = False
    has_pos: bool = False
    pos: tuple = (0.0, 0.0)
    pos_span: tuple = None
    has_clip: bool = False
    clip_info: dict = None
    clip_anchor: tuple = (0.0, 0.0)
    clip_span: tuple = None
    blur: float = 0.0
    p_scale: int = 0
    an: int = 2
    fs: float = 40.0
    frz: float = 0.0
    frx: float = 0.0
    fry: float = 0.0
    fscx: float = 100.0
    fscy: float = 100.0
    fax: float = 0.0
    fay: float = 0.0
    org: tuple = None
    has_transform: bool = False
    local_bbox: tuple = (0.0, 0.0, 0.0, 0.0)
    sig_key: tuple = field(default_factory=tuple)
    transform_stripped_sig: tuple = field(default_factory=tuple)


def _estimate_local_bbox(pe):
    if pe.p_scale >= 1:
        bb = _parse_drawing_bbox(pe.plain_text, pe.p_scale)
        if bb is not None:
            return bb
    lines = re.split(r'\\[Nn]', pe.plain_text)
    max_chars = max((len(ln) for ln in lines), default=0)
    w = max(1.0, float(max_chars) * pe.fs * 0.6) if max_chars > 0 else 0.0
    h = max(1.0, float(len(lines)) * pe.fs * 1.2) if max_chars > 0 else 0.0
    return (0.0, 0.0, w, h)


def transformed_corners(pe, override_pos=None):
    """Return 4 screen-space bbox corners after ASS anchor, scale, shear, and frz."""
    px, py = override_pos if override_pos is not None else pe.pos
    xmin, ymin, xmax, ymax = pe.local_bbox
    w = xmax - xmin
    h = ymax - ymin
    col = (pe.an - 1) % 3  # 0=left, 1=center, 2=right
    row = (pe.an - 1) // 3  # 0=bottom, 1=mid, 2=top
    ax = xmin + (0.0 if col == 0 else (0.5 * w if col == 1 else w))
    ay = ymin + (h if row == 0 else (0.5 * h if row == 1 else 0.0))

    sx = pe.fscx / 100.0
    sy = pe.fscy / 100.0
    ox, oy = pe.org if pe.org is not None else (px, py)
    # ASS \frz is counter-clockwise in screen Y-down coordinates.
    rad = -math.radians(pe.frz)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)

    corners = []
    for cx, cy in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)):
        lx = (cx - ax) * sx
        ly = (cy - ay) * sy
        # Shear
        shx = lx + pe.fax * ly
        shy = pe.fay * lx + ly
        # Translate relative to \pos, then rotate around \org.
        wx = px + shx - ox
        wy = py + shy - oy
        rx = ox + cos_a * wx - sin_a * wy
        ry = oy + sin_a * wx + cos_a * wy
        corners.append((rx, ry))
    return corners


def max_corner_displacement(c_a, c_b):
    return max(math.hypot(ax - bx, ay - by) for (ax, ay), (bx, by) in zip(c_a, c_b))


def parse_dialogue_event(ev, styles, keep_actor_re, keep_layers):
    row = ev.data()
    text = row['Text']
    layer = int(row.get('Layer', '0').strip() or '0')
    start_str = row['Start'].strip()
    end_str = row['End'].strip()
    start_ms = timestamp_ms(start_str)
    end_ms = timestamp_ms(end_str)
    style = row.get('Style', '')
    actor = row.get('Name', '')
    margin_l = row.get('MarginL', '0')
    margin_r = row.get('MarginR', '0')
    margin_v = row.get('MarginV', '0')
    effect = row.get('Effect', '')

    pe = ParsedEvent(
        line=ev.line, ev=ev, layer=layer, start_ms=start_ms, end_ms=end_ms,
        start_str=start_str, end_str=end_str, style=style, actor=actor,
        margin_l=margin_l, margin_r=margin_r, margin_v=margin_v, effect=effect,
        text=text,
    )

    style_def = styles.get(style.strip(), {})
    try:
        pe.fs = float(style_def.get('Fontsize', 40.0) or 40.0)
    except ValueError:
        pe.fs = 40.0
    try:
        pe.an = int(style_def.get('Alignment', 2) or 2)
    except ValueError:
        pe.an = 2
    try:
        pe.fscx = float(style_def.get('ScaleX', 100.0) or 100.0)
    except ValueError:
        pe.fscx = 100.0
    try:
        pe.fscy = float(style_def.get('ScaleY', 100.0) or 100.0)
    except ValueError:
        pe.fscy = 100.0
    try:
        pe.frz = float(style_def.get('Angle', 0.0) or 0.0)
    except ValueError:
        pe.frz = 0.0
    font_name = style_def.get('Fontname', '')

    if keep_layers and layer in keep_layers:
        pe.eligible = False
        pe.ineligible_reason = 'keep_fbf_layer'
    elif keep_actor_re is not None and keep_actor_re.search(actor):
        pe.eligible = False
        pe.ineligible_reason = 'keep_fbf_actor'
    elif end_ms <= start_ms:
        pe.eligible = False
        pe.ineligible_reason = 'zero_or_negative_duration'

    if text.count('{') != text.count('}'):
        pe.eligible = False
        pe.ineligible_reason = pe.ineligible_reason or 'unbalanced_braces'
        return pe

    # Walk override blocks to extract tags and check nested braces.
    pos_matches = []
    clip_matches = []
    plain_parts = []
    last_end = 0
    for m in BLOCK_RE.finditer(text):
        if '{' in m.group(1):
            pe.eligible = False
            pe.ineligible_reason = pe.ineligible_reason or 'nested_braces'
            return pe
        plain_parts.append(text[last_end:m.start()])
        last_end = m.end()
        blk = m.group(1)
        blk_offset = m.start(1)
        if pe.eligible and FORBIDDEN_TAG_RE.search(blk):
            pe.eligible = False
            pe.ineligible_reason = 'animated_tag'
        for pm in POS_RE.finditer(blk):
            pos_matches.append((blk_offset + pm.start(), blk_offset + pm.end(), float(pm.group(1)), float(pm.group(2))))
        for cm in CLIP_RE.finditer(blk):
            clip_matches.append((blk_offset + cm.start(), blk_offset + cm.end(), cm.group(1), cm.group(2)))
        for fn_m in FN_RE.finditer(blk):
            if fn_m.group(1).strip():
                font_name = fn_m.group(1).strip()
        for key, pat in TAG_NUM_PATTERNS.items():
            for tm in pat.finditer(blk):
                try:
                    val = float(tm.group(1))
                except ValueError:
                    continue
                if key == 'p':
                    pe.p_scale = int(val)
                elif key == 'an':
                    pe.an = int(val)
                else:
                    setattr(pe, key, val)
                if key in ('frz', 'frx', 'fry', 'fscx', 'fscy', 'fax', 'fay'):
                    pe.has_transform = True
        for om in ORG_RE.finditer(blk):
            pe.org = (float(om.group(1)), float(om.group(2)))
            pe.has_transform = True

    plain_parts.append(text[last_end:])
    pe.plain_text = ''.join(plain_parts)
    if GRAIN_NAME_RE.search(f'{actor} {style} {effect} {font_name}'):
        pe.is_grain = True

    if len(pos_matches) > 1:
        pe.eligible = False
        pe.ineligible_reason = pe.ineligible_reason or 'multiple_pos_tags'
        return pe
    if len(clip_matches) > 1:
        pe.eligible = False
        pe.ineligible_reason = pe.ineligible_reason or 'multiple_clip_tags'
        return pe

    replacements = []
    if pos_matches:
        s0, s1, px, py = pos_matches[0]
        if not (math.isfinite(px) and math.isfinite(py)):
            pe.eligible = False
            pe.ineligible_reason = pe.ineligible_reason or 'nonfinite_pos'
            return pe
        pe.has_pos = True
        pe.pos = (px, py)
        pe.pos_span = (s0, s1)
        replacements.append((s0, s1, '\x00POS\x00'))

    if clip_matches:
        s0, s1, kind, body = clip_matches[0]
        cinfo = _parse_clip(kind, body)
        if cinfo is None:
            pe.eligible = False
            pe.ineligible_reason = pe.ineligible_reason or 'unparseable_clip'
            return pe
        pe.has_clip = True
        pe.clip_info = cinfo
        pe.clip_anchor = cinfo['anchor']
        pe.clip_span = (s0, s1)
        replacements.append((s0, s1, f"\x00CLIP:{repr(cinfo['rel_shape'])}\x00"))

    canon = text
    for s0, s1, tok in sorted(replacements, key=lambda r: r[0], reverse=True):
        canon = canon[:s0] + tok + canon[s1:]

    base_meta = (layer, style, actor, margin_l, margin_r, margin_v, effect)
    pe.sig_key = base_meta + (canon,)
    pe.transform_stripped_sig = base_meta + (TRANSFORM_STRIP_RE.sub('\x00XFORM\x00', canon),)
    pe.local_bbox = _estimate_local_bbox(pe)
    if (abs(pe.frz) > 1e-6 or abs(pe.fscx - 100.0) > 1e-6 or abs(pe.fscy - 100.0) > 1e-6
            or abs(pe.fax) > 1e-6 or abs(pe.fay) > 1e-6 or pe.org is not None):
        pe.has_transform = True
    return pe


def _rewrite_event_text(pe, new_pos=None, clip_delta=None):
    reps = []
    if new_pos is not None and pe.has_pos:
        s0, s1 = pe.pos_span
        reps.append((s0, s1, f'\\pos({_fmt_num(new_pos[0])},{_fmt_num(new_pos[1])})'))
    if clip_delta is not None and pe.has_clip:
        s0, s1 = pe.clip_span
        reps.append((s0, s1, _render_translated_clip(pe.clip_info, clip_delta[0], clip_delta[1])))
    if not reps:
        return pe.text
    out = pe.text
    for s0, s1, tok in sorted(reps, key=lambda r: r[0], reverse=True):
        out = out[:s0] + tok + out[s1:]
    return out


def _detect_monotonic_pan(points):
    """Return boolean list marking frames participating in >=4-frame monotonic motion."""
    n = len(points)
    flags = [False] * n
    if n < MONOTONIC_MIN_FRAMES:
        return flags
    vels = [(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1]) for i in range(n - 1)]
    norms = [math.hypot(vx, vy) for vx, vy in vels]
    win_steps = MONOTONIC_MIN_FRAMES - 1
    for i in range(n - MONOTONIC_MIN_FRAMES + 1):
        ok = True
        for k in range(i, i + win_steps):
            if norms[k] <= 1e-4:
                ok = False
                break
        if not ok:
            continue
        for k in range(i, i + win_steps - 1):
            cos_sim = (vels[k][0] * vels[k + 1][0] + vels[k][1] * vels[k + 1][1]) / (norms[k] * norms[k + 1])
            if cos_sim < MONOTONIC_COS_MIN:
                ok = False
                break
        if ok:
            for k in range(i, i + MONOTONIC_MIN_FRAMES):
                flags[k] = True
    return flags


def _apply_paired_clip_sync(parsed_events, merged_lines, held_groups, text_overrides, refusals):
    """Guard 4: Snap unmerged events' \\clip to held mask group's (mx, my) when in lockstep."""
    if not held_groups:
        return 0
    # Index unmerged clip-bearing events by track key -> {(start_ms, end_ms): [ParsedEvent]}.
    tracks = defaultdict(lambda: defaultdict(list))
    for pe in parsed_events:
        if pe.line in merged_lines or not pe.has_clip:
            continue
        tkey = (pe.layer, pe.style, pe.actor, pe.effect, pe.clip_info['rel_shape'])
        tracks[tkey][(pe.start_ms, pe.end_ms)].append(pe)

    # Map each unmerged event line -> (layer_dist, dx, dy)
    chosen = {}
    for g in held_groups:
        members = g['members']
        if len(members) < 2:
            continue
        has_nonzero_delta = any(math.hypot(m['dx'], m['dy']) > 1e-6 for m in members)
        if not has_nonzero_delta:
            continue
        g_layer = g['layer']
        for tkey, by_time in tracks.items():
            matched = []
            for m in members:
                cands = by_time.get((m['start_ms'], m['end_ms']))
                if not cands or len(cands) != 1:
                    continue
                matched.append((cands[0], m))
            if len(matched) < 2:
                continue
            # Check constant offset relative to mask \pos (or mask \clip if present).
            def _is_const_offset(ref_key):
                offs = []
                refs = []
                for u, m in matched:
                    if m[ref_key] is None:
                        return False
                    rx, ry = m[ref_key]
                    refs.append((rx, ry))
                    offs.append((u.clip_anchor[0] - rx, u.clip_anchor[1] - ry))
                # Require the mask itself to vary across matched frames (avoids coincidental match).
                if max(math.hypot(rx - refs[0][0], ry - refs[0][1]) for rx, ry in refs) <= 1e-4:
                    return False
                mx = sum(o[0] for o in offs) / len(offs)
                my = sum(o[1] for o in offs) / len(offs)
                return all(math.hypot(o[0] - mx, o[1] - my) <= 0.05 for o in offs)

            matched_ref = None
            if _is_const_offset('orig_pos'):
                matched_ref = 'pos'
            elif _is_const_offset('orig_clip'):
                matched_ref = 'clip'
            if matched_ref is not None:
                ldist = abs(tkey[0] - g_layer)
                track_has_float = any(u.clip_info.get('has_float', False) for u, _ in matched)
                dkx = 'dx_pos' if matched_ref == 'pos' else 'dx_clip'
                dky = 'dy_pos' if matched_ref == 'pos' else 'dy_clip'
                for u, m in matched:
                    prev = chosen.get(u.line)
                    if prev is None or ldist < prev[0]:
                        chosen[u.line] = (ldist, u, m[dkx], m[dky], track_has_float)

    synced = 0
    for line, (_, u, dx, dy, force_float) in chosen.items():
        if math.hypot(dx, dy) <= 1e-6:
            continue
        if force_float and u.clip_info.get('mode') == 'vec' and not u.clip_info.get('has_float'):
            cinfo = dict(u.clip_info, has_float=True)
            s0, s1 = u.clip_span
            new_text = u.text[:s0] + _render_translated_clip(cinfo, dx, dy) + u.text[s1:]
        else:
            new_text = _rewrite_event_text(u, clip_delta=(dx, dy))
        if new_text != u.text:
            text_overrides[line] = new_text
            synced += 1
    return synced


def optimize_document(
    doc,
    max_px_err=0.25,
    keep_fbf_actor=None,
    keep_fbf_layer=None,
    max_gap_ms=0,
):
    """Run guarded Dual-Clock FBF near-lossless optimization on an ass_tools.Document.

    Returns (new_bytes, report_dict, modified_samples).
    """
    if not math.isfinite(max_px_err) or max_px_err < 0:
        raise ValueError('max_px_err must be finite and nonnegative')
    if max_gap_ms < 0:
        raise ValueError('max_gap_ms must be nonnegative')

    keep_actor_re = re.compile(keep_fbf_actor) if keep_fbf_actor else None
    keep_layers = set(keep_fbf_layer) if keep_fbf_layer else set()

    parsed = []
    refused = Counter()
    for line_no in sorted(doc.events):
        ev = doc.events[line_no]
        if ev.kind != 'Dialogue':
            continue
        pe = parse_dialogue_event(ev, doc.styles, keep_actor_re, keep_layers)
        parsed.append(pe)
        if not pe.eligible:
            refused[pe.ineligible_reason] += 1

    # Classify Guard 1 / Guard 3 refusals across adjacent contiguous same-track events.
    by_track = defaultdict(list)
    for pe in parsed:
        if pe.eligible:
            by_track[(pe.layer, pe.style, pe.actor, pe.effect)].append(pe)
    for track_events in by_track.values():
        track_events.sort(key=lambda e: (e.start_ms, e.end_ms, e.line))
        for a, b in zip(track_events, track_events[1:]):
            gap = b.start_ms - a.end_ms
            if gap < 0 or gap > max_gap_ms:
                continue
            if a.sig_key != b.sig_key:
                if a.transform_stripped_sig == b.transform_stripped_sig:
                    cd = max_corner_displacement(transformed_corners(a), transformed_corners(b))
                    if cd > max_px_err:
                        refused['corner_displacement'] += 1
                    else:
                        refused['non_positional_equality'] += 1
                elif a.plain_text != b.plain_text:
                    refused['changing_text_or_shape'] += 1
                else:
                    refused['non_positional_equality'] += 1

    # Group eligible events by exact canonical signature key.
    by_sig = defaultdict(list)
    for pe in parsed:
        if pe.eligible:
            by_sig[pe.sig_key].append(pe)

    merged_groups = []
    merged_lines = set()
    held_groups = []
    modified_samples = []  # (err_px, midpoint_ms)
    pos_errors = []
    step_jumps = []
    lines_removed = 0
    groups_created = 0

    for sig_events in by_sig.values():
        sig_events.sort(key=lambda e: (e.start_ms, e.end_ms, e.line))
        # Split into contiguous non-overlapping runs.
        runs = []
        cur_run = [sig_events[0]]
        for pe in sig_events[1:]:
            gap = pe.start_ms - cur_run[-1].end_ms
            if 0 <= gap <= max_gap_ms:
                cur_run.append(pe)
            else:
                runs.append(cur_run)
                cur_run = [pe]
        runs.append(cur_run)

        for run in runs:
            if len(run) < 2:
                continue
            mono_pos = _detect_monotonic_pan([e.pos for e in run]) if run[0].has_pos else [False] * len(run)
            mono_clip = _detect_monotonic_pan([e.clip_anchor for e in run]) if run[0].has_clip else [False] * len(run)
            mono = [a or b for a, b in zip(mono_pos, mono_clip)]

            prev_group_pos = None
            i = 0
            while i < len(run):
                group = [run[i]]
                j = i + 1
                while j < len(run):
                    cand = run[j]
                    trial = group + [cand]
                    mpx = sum(e.pos[0] for e in trial) / len(trial)
                    mpy = sum(e.pos[1] for e in trial) / len(trial)
                    max_pos_d = max(math.hypot(e.pos[0] - mpx, e.pos[1] - mpy) for e in trial) if cand.has_pos else 0.0

                    max_clip_d = 0.0
                    mcx, mcy = 0.0, 0.0
                    if cand.has_clip:
                        mcx = sum(e.clip_anchor[0] for e in trial) / len(trial)
                        mcy = sum(e.clip_anchor[1] for e in trial) / len(trial)
                        max_clip_d = max(math.hypot(e.clip_anchor[0] - mcx, e.clip_anchor[1] - mcy) for e in trial)

                    # Guard 2: auto-exclude jittering grain events (only allow exact 0px static merge).
                    if cand.is_grain and (max_pos_d > 1e-6 or max_clip_d > 1e-6):
                        refused['auto_exclude_grain'] += 1
                        break

                    # Guard 5: sharpness & smooth-pan judder guard.
                    is_mono = any(mono[k] for k in range(i, j + 1))
                    is_sharp = cand.blur < SHARP_BLUR_MIN
                    if max_px_err > GUARDED_MAX_THRESH_PX and (is_sharp or is_mono):
                        eff_thresh = 0.0
                        if max_pos_d > 1e-6 or max_clip_d > 1e-6:
                            if is_mono:
                                refused['smooth_pan_judder'] += 1
                            if is_sharp:
                                refused['sharpness_blur'] += 1
                            break
                    else:
                        eff_thresh = max_px_err

                    if max_pos_d > eff_thresh + 1e-9 or max_clip_d > eff_thresh + 1e-9:
                        break

                    # Guard 3: corner displacement guard when transform tags are present.
                    if cand.has_transform:
                        max_cd = 0.0
                        for e in trial:
                            c_orig = transformed_corners(e)
                            c_held = transformed_corners(e, override_pos=(mpx, mpy))
                            max_cd = max(max_cd, max_corner_displacement(c_orig, c_held))
                        if max_cd > eff_thresh + 1e-9:
                            refused['corner_displacement'] += 1
                            break

                    group = trial
                    j += 1

                if len(group) > 1:
                    mpx = sum(e.pos[0] for e in group) / len(group)
                    mpy = sum(e.pos[1] for e in group) / len(group)
                    has_clip = group[0].has_clip
                    mcx = sum(e.clip_anchor[0] for e in group) / len(group) if has_clip else 0.0
                    mcy = sum(e.clip_anchor[1] for e in group) / len(group) if has_clip else 0.0

                    members_meta = []
                    for e in group:
                        merged_lines.add(e.line)
                        dx_pos = mpx - e.pos[0] if e.has_pos else 0.0
                        dy_pos = mpy - e.pos[1] if e.has_pos else 0.0
                        dx_clip = mcx - e.clip_anchor[0] if has_clip else 0.0
                        dy_clip = mcy - e.clip_anchor[1] if has_clip else 0.0
                        dx = dx_pos if e.has_pos else dx_clip
                        dy = dy_pos if e.has_pos else dy_clip
                        err = max(math.hypot(dx_pos, dy_pos), math.hypot(dx_clip, dy_clip))
                        pos_errors.append(err)
                        modified_samples.append((err, (e.start_ms + e.end_ms) // 2))
                        members_meta.append({
                            'start_ms': e.start_ms,
                            'end_ms': e.end_ms,
                            'orig_pos': e.pos if e.has_pos else None,
                            'orig_clip': e.clip_anchor if has_clip else None,
                            'dx': dx,
                            'dy': dy,
                            'dx_pos': dx_pos,
                            'dy_pos': dy_pos,
                            'dx_clip': dx_clip,
                            'dy_clip': dy_clip,
                        })
                    held_groups.append({'layer': group[0].layer, 'members': members_meta})
                    merged_groups.append((group, (mpx, mpy), (mcx, mcy) if has_clip else None))
                    lines_removed += len(group) - 1
                    groups_created += 1
                    if prev_group_pos is not None and group[0].has_pos:
                        step_jumps.append(math.hypot(mpx - prev_group_pos[0], mpy - prev_group_pos[1]))
                    prev_group_pos = (mpx, mpy) if group[0].has_pos else None
                else:
                    if prev_group_pos is not None and group[0].has_pos:
                        step_jumps.append(math.hypot(group[0].pos[0] - prev_group_pos[0], group[0].pos[1] - prev_group_pos[1]))
                    prev_group_pos = group[0].pos if group[0].has_pos else None
                i = j

    # Guard 4: paired-clip sync on unmerged clip-bearing events.
    text_overrides = {}
    paired_synced = _apply_paired_clip_sync(parsed, merged_lines, held_groups, text_overrides, refused)
    if paired_synced:
        by_line = {pe.line: pe for pe in parsed}
        for ln in text_overrides:
            pe = by_line[ln]
            modified_samples.append((max_px_err, (pe.start_ms + pe.end_ms) // 2))

    # Rebuild physical ASS lines while preserving all non-merged lines verbatim.
    out_lines = list(doc.lines)
    for group, mpos, mclip in merged_groups:
        first, last = group[0], group[-1]
        ev = first.ev
        fidx = {name: k for k, name in enumerate(ev.fields)}
        vals = list(ev.values)
        vals[fidx['Start']] = first.start_str
        vals[fidx['End']] = last.end_str
        clip_delta = None
        if mclip is not None:
            clip_delta = (mclip[0] - first.clip_anchor[0], mclip[1] - first.clip_anchor[1])
        vals[fidx['Text']] = _rewrite_event_text(
            first, new_pos=mpos if first.has_pos else None, clip_delta=clip_delta
        )
        out_lines[first.line - 1] = ev.render(vals)
        for drop in group[1:]:
            out_lines[drop.line - 1] = None

    by_line = {pe.line: pe for pe in parsed}
    for ln, new_text in text_overrides.items():
        pe = by_line[ln]
        ev = pe.ev
        fidx = {name: k for k, name in enumerate(ev.fields)}
        vals = list(ev.values)
        vals[fidx['Text']] = new_text
        out_lines[ln - 1] = ev.render(vals)

    final_lines = [ln for ln in out_lines if ln is not None]
    new_bytes = doc.serialize(final_lines)

    total_before = len(parsed)
    total_after = total_before - lines_removed
    pct_lines = round((100.0 * lines_removed / total_before), 2) if total_before else 0.0
    bytes_before = len(doc.raw)
    bytes_after = len(new_bytes)
    pct_bytes = round((100.0 * (bytes_before - bytes_after) / bytes_before), 2) if bytes_before else 0.0

    report = {
        'schema': 'ass-studio.optimize.v1',
        'mode': 'near-lossless',
        'note': (
            'Near-lossless Dual-Clock FBF temporal span compression. '
            'NOT mathematically lossless when max_px_err > 0.'
        ),
        'max_px_err': float(max_px_err),
        'max_gap_ms': int(max_gap_ms),
        'guards': {
            'sharp_blur_min': SHARP_BLUR_MIN,
            'guarded_max_thresh_px': GUARDED_MAX_THRESH_PX,
            'monotonic_min_frames': MONOTONIC_MIN_FRAMES,
            'keep_fbf_actor': keep_fbf_actor,
            'keep_fbf_layer': sorted(keep_layers),
        },
        'dialogues_before': total_before,
        'dialogues_after': total_after,
        'dialogues_removed': lines_removed,
        'dialogue_reduction_pct': pct_lines,
        'merged_groups': groups_created,
        'paired_clips_synced': paired_synced,
        'bytes_before': bytes_before,
        'bytes_after': bytes_after,
        'byte_reduction_pct': pct_bytes,
        'mean_pos_err_px': round(float(sum(pos_errors) / len(pos_errors)), 6) if pos_errors else 0.0,
        'max_pos_err_px': round(float(max(pos_errors)), 6) if pos_errors else 0.0,
        'max_step_jump_px': round(float(max(step_jumps)), 6) if step_jumps else 0.0,
        'refused_by_guard': dict(sorted(refused.items())),
    }
    return new_bytes, report, modified_samples


_FULL_ALPHA_RE = re.compile(r'\\alpha&HFF&', re.IGNORECASE)
_ANY_ALPHA_RE = re.compile(r'\\(?:alpha|[1-4]a)&H([0-9A-Fa-f]{1,2})&', re.IGNORECASE)


def _is_statically_invisible(ev):
    """Deterministic zero-dep check for Dialogue events guaranteed invisible in libass."""
    row = ev.data()
    start_ms = timestamp_ms(row['Start'].strip())
    end_ms = timestamp_ms(row['End'].strip())
    if end_ms <= start_ms:
        return True, 'zero_duration'
    text = row['Text']
    # Extract override blocks and visible body.
    plain_parts = []
    blocks = []
    last_end = 0
    for m in BLOCK_RE.finditer(text):
        plain_parts.append(text[last_end:m.start()])
        blocks.append(m.group(1))
        last_end = m.end()
    plain_parts.append(text[last_end:])
    plain = ''.join(plain_parts)
    all_tags = ''.join(blocks)
    has_anim = bool(FORBIDDEN_TAG_RE.search(all_tags))
    # Empty text (no visible non-whitespace characters) when not a drawing.
    p_matches = TAG_NUM_PATTERNS['p'].findall(all_tags)
    is_drawing = any(int(v) >= 1 for v in p_matches)
    if not is_drawing and not plain.strip():
        return True, 'empty_visible_text'
    # Rectangular \clip(x1,y1,x2,y2) with zero or negative area (when not animated).
    if not has_anim:
        for cm in CLIP_RE.finditer(all_tags):
            if cm.group(1) == 'clip':
                cinfo = _parse_clip('clip', cm.group(2))
                if cinfo and cinfo['mode'] == 'rect':
                    x1, y1, x2, y2 = cinfo['vals']
                    if x2 <= x1 or y2 <= y1:
                        return True, 'empty_rect_clip'
        # Global \alpha&HFF& without animation or subsequent alpha reset.
        if _FULL_ALPHA_RE.search(all_tags):
            # Check that no alpha tag after the last \alpha&HFF& restores opacity < 0xFF.
            last_full = 0
            for m in _FULL_ALPHA_RE.finditer(all_tags):
                last_full = m.end()
            tail = all_tags[last_full:]
            restored = any(int(a, 16) < 0xFF for a in _ANY_ALPHA_RE.findall(tail))
            if not restored:
                return True, 'full_transparency'
    return False, ''


def prune_invisible_events(doc, mode='auto', ref_res=(1920, 1080), font_dirs=None):
    """Remove Dialogue events that produce zero visible pixels (l0.ASSWipe / SubInspector).

    Modes:
      - 'static': deterministic zero-dep checks (zero duration, empty text, zero-area rect clip, full \\alpha&HFF&).
      - 'pixel': renders each event isolated via libass_render.Renderer.inspect_frame() at start/mid/end.
      - 'auto': runs static pass first, then pixel pass if libass is available (falls back cleanly to static).
    Returns (new_doc, prune_report).
    """
    if mode not in ('auto', 'pixel', 'static'):
        raise ValueError(f'Invalid prune mode: {mode!r} (expected auto, pixel, or static)')

    removed_lines = set()
    reasons = Counter()
    backend_used = 'static'

    for line_no in sorted(doc.events):
        ev = doc.events[line_no]
        if ev.kind != 'Dialogue':
            continue
        inv, reason = _is_statically_invisible(ev)
        if inv:
            removed_lines.add(line_no)
            reasons[reason] += 1

    renderer = None
    if mode in ('auto', 'pixel'):
        try:
            from libass_render import Renderer
            renderer = Renderer(ref_res, ref_res, font_dirs or [])
            backend_used = 'pixel+static'
        except Exception as exc:
            if mode == 'pixel':
                raise ValueError(f'--prune-mode pixel requires libass: {exc}') from exc
            backend_used = 'static_fallback'

    if renderer is not None:
        try:
            # Build prefix/suffix around the [Events] Dialogue block so isolated single-event
            # renders remain inside [Events] even when [Fonts] or [Aegisub Extradata] follow.
            dialogue_set = {ln for ln, ev in doc.events.items() if ev.kind == 'Dialogue'}
            if dialogue_set:
                first_dlg_idx = min(dialogue_set)
                prefix_text = ''.join(
                    ln for idx, ln in enumerate(doc.lines, 1)
                    if idx < first_dlg_idx and idx not in dialogue_set
                )
                suffix_text = ''.join(
                    ln for idx, ln in enumerate(doc.lines, 1)
                    if idx >= first_dlg_idx and idx not in dialogue_set
                )
                for line_no in sorted(doc.events):
                    if line_no in removed_lines:
                        continue
                    ev = doc.events[line_no]
                    if ev.kind != 'Dialogue':
                        continue
                    row = ev.data()
                    s_ms = timestamp_ms(row['Start'].strip())
                    e_ms = timestamp_ms(row['End'].strip())
                    if e_ms <= s_ms:
                        removed_lines.add(line_no)
                        reasons['zero_duration'] += 1
                        continue
                    # Sample start, midpoint, end-1 to catch fade-in/out or moving clips safely.
                    sample_pts = sorted({s_ms, (s_ms + e_ms) // 2, max(s_ms, e_ms - 1)})
                    dlg_line = doc.lines[line_no - 1]
                    if suffix_text and not dlg_line.endswith(('\n', '\r')):
                        dlg_line = dlg_line + '\n'
                    single_ass = (prefix_text + dlg_line + suffix_text).encode('utf-8')
                    renderer.load(single_ass)
                    any_visible = False
                    for t_ms in sample_pts:
                        info = renderer.inspect_frame(t_ms)
                        if info.get('has_visible_pixels'):
                            any_visible = True
                            break
                    if not any_visible:
                        removed_lines.add(line_no)
                        reasons['libass_zero_pixels'] += 1
        finally:
            renderer.close()

    if not removed_lines:
        return doc, {
            'enabled': True,
            'mode': mode,
            'backend_used': backend_used,
            'removed_count': 0,
            'reasons': {},
        }

    kept_lines = [ln for idx, ln in enumerate(doc.lines, 1) if idx not in removed_lines]
    new_bytes = doc.serialize(kept_lines)
    new_doc = Document(new_bytes, encoding=doc.encoding)
    return new_doc, {
        'enabled': True,
        'mode': mode,
        'backend_used': backend_used,
        'removed_count': len(removed_lines),
        'reasons': dict(sorted(reasons.items())),
    }


def coalesce_gradient_lines(doc, tol=1e-3):
    """Merge identical same-timing Dialogue events whose rectangular \\clip strips share an edge
    and have identical styling/color (petzku.Combine Gradient Lines equivalent).

    Preserves exact visual output while cutting 30-60% of redundant strip events in solid/slow gradient bands.
    Returns (new_doc, coalesce_report).
    """
    groups = defaultdict(list)
    for line_no in sorted(doc.events):
        ev = doc.events[line_no]
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        text = row['Text']
        # Must contain exactly one rectangular \clip(...) and no animation tags.
        if FORBIDDEN_TAG_RE.search(text):
            continue
        clip_matches = list(CLIP_RE.finditer(text))
        if len(clip_matches) != 1:
            continue
        cm = clip_matches[0]
        if cm.group(1) != 'clip':
            continue
        cinfo = _parse_clip('clip', cm.group(2))
        if not cinfo or cinfo['mode'] != 'rect':
            continue
        x1, y1, x2, y2 = cinfo['vals']
        if x2 <= x1 or y2 <= y1:
            continue
        canon_text = text[:cm.start()] + '\x00RECTCLIP\x00' + text[cm.end():]
        key = (
            row.get('Layer', '0').strip(),
            row['Start'].strip(),
            row['End'].strip(),
            row.get('Style', ''),
            row.get('Name', ''),
            row.get('MarginL', '0'),
            row.get('MarginR', '0'),
            row.get('MarginV', '0'),
            row.get('Effect', ''),
            canon_text,
        )
        groups[key].append({
            'line': line_no,
            'ev': ev,
            'rect': (x1, y1, x2, y2),
            'span': (cm.start(), cm.end()),
        })

    out_lines = list(doc.lines)
    merged_away = 0
    coalesced_groups = 0

    for items in groups.values():
        if len(items) < 2:
            continue
        # Repeatedly merge pairs sharing exact horizontal or vertical edge until convergence.
        active = [{'rect': it['rect'], 'lead': it, 'dropped': []} for it in items]
        changed = True
        while changed:
            changed = False
            i = 0
            while i < len(active):
                ax1, ay1, ax2, ay2 = active[i]['rect']
                merged_idx = None
                new_rect = None
                for j in range(i + 1, len(active)):
                    bx1, by1, bx2, by2 = active[j]['rect']
                    # Vertical adjacency: same x1, x2 and touching y edges
                    if abs(ax1 - bx1) <= tol and abs(ax2 - bx2) <= tol:
                        if abs(ay2 - by1) <= tol or abs(by2 - ay1) <= tol:
                            new_rect = (ax1, min(ay1, by1), ax2, max(ay2, by2))
                            merged_idx = j
                            break
                    # Horizontal adjacency: same y1, y2 and touching x edges
                    if abs(ay1 - by1) <= tol and abs(ay2 - by2) <= tol:
                        if abs(ax2 - bx1) <= tol or abs(bx2 - ax1) <= tol:
                            new_rect = (min(ax1, bx1), ay1, max(ax2, bx2), ay2)
                            merged_idx = j
                            break
                if merged_idx is not None:
                    other = active.pop(merged_idx)
                    active[i]['rect'] = new_rect
                    active[i]['dropped'].append(other['lead']['line'])
                    active[i]['dropped'].extend(other['dropped'])
                    changed = True
                else:
                    i += 1

        for entry in active:
            if not entry['dropped']:
                continue
            coalesced_groups += 1
            lead = entry['lead']
            ev = lead['ev']
            s0, s1 = lead['span']
            rx1, ry1, rx2, ry2 = entry['rect']
            new_clip = f'\\clip({_fmt_num(rx1)},{_fmt_num(ry1)},{_fmt_num(rx2)},{_fmt_num(ry2)})'
            fidx = {name: k for k, name in enumerate(ev.fields)}
            vals = list(ev.values)
            vals[fidx['Text']] = vals[fidx['Text']][:s0] + new_clip + vals[fidx['Text']][s1:]
            out_lines[lead['line'] - 1] = ev.render(vals)
            for drop_ln in entry['dropped']:
                out_lines[drop_ln - 1] = None
                merged_away += 1

    if merged_away == 0:
        return doc, {
            'enabled': True,
            'strips_removed': 0,
            'coalesced_groups': 0,
        }

    final_lines = [ln for ln in out_lines if ln is not None]
    new_bytes = doc.serialize(final_lines)
    new_doc = Document(new_bytes, encoding=doc.encoding)
    return new_doc, {
        'enabled': True,
        'strips_removed': merged_away,
        'coalesced_groups': coalesced_groups,
    }


_KARAOKE_TAG_RE = re.compile(r'\\(?:k[fo]?|K|kt)\s*-?\d')
_HEX_ZERO_PREFIX_RE = re.compile(r'(\\[1-4]?c&H)00([0-9A-Fa-f]{6}&)')
_BE_TAG_RE = re.compile(r'\\be(?![a-zA-Z])\s*(\d+(?:\.\d+)?)')
_FRAC_SHAD_RE = re.compile(r'\\[xy]?shad\s*([-+]?\d*\.\d*[1-9]\d*)')
_ALPHA3_FF_RE = re.compile(r'\\3a&HFF&', re.IGNORECASE)
_BORD_ZERO_RE = re.compile(r'\\(?:[xy]?bord)\s*0(?:\.0+)?(?![0-9.])')
_RESET_TAG_RE = re.compile(r'\\r(?![a-zA-Z])')
_PBO_NONZERO_RE = re.compile(r'\\pbo\s*[-+]?(?:0*\.0*[1-9]|[1-9])')


def _try_rect_from_vector_clip(cinfo, tol=1e-4):
    r"""Convert an axis-aligned 4-vertex vector \clip/\iclip into rectangular \clip(x1,y1,x2,y2)."""
    if not cinfo or cinfo.get('mode') != 'vec':
        return None
    cmds = cinfo['cmds']
    if any(c not in ('m', 'l', 'P') for c in cmds):
        return None
    coords = list(cinfo['coords'])
    if len(coords) >= 5 and math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1]) <= tol:
        coords = coords[:-1]
    if len(coords) != 4:
        return None
    # Every edge must be horizontal or vertical.
    for idx in range(4):
        x0, y0 = coords[idx]
        x1, y1 = coords[(idx + 1) % 4]
        if abs(x1 - x0) > tol and abs(y1 - y0) > tol:
            return None
    xs = [p[0] for p in coords]
    ys = [p[1] for p in coords]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    if x_max - x_min <= tol or y_max - y_min <= tol:
        return None
    # All 4 distinct rectangle corners must be present.
    corners = {(x_min, y_min), (x_max, y_min), (x_max, y_max), (x_min, y_max)}
    matched = set()
    for px, py in coords:
        for cx, cy in corners:
            if abs(px - cx) <= tol and abs(py - cy) <= tol:
                matched.add((cx, cy))
    if len(matched) != 4:
        return None
    s_factor = float(2 ** (cinfo['scale'] - 1))
    return (
        f"\\{cinfo['kind']}("
        f"{_fmt_num(x_min / s_factor)},{_fmt_num(y_min / s_factor)},"
        f"{_fmt_num(x_max / s_factor)},{_fmt_num(y_max / s_factor)})"
    )


def _merge_adjacent_blocks(text):
    """Merge adjacent {...}{...} override blocks unless either contains karaoke tags."""
    out = []
    i = 0
    n = len(text)
    merges = 0
    while i < n:
        if text[i] == '{':
            end = text.find('}', i + 1)
            if end == -1:
                out.append(text[i:])
                break
            body = text[i + 1:end]
            j = end + 1
            while j < n and text[j] == '{':
                end2 = text.find('}', j + 1)
                if end2 == -1:
                    break
                body2 = text[j + 1:end2]
                if _KARAOKE_TAG_RE.search(body) or _KARAOKE_TAG_RE.search(body2):
                    break
                body += body2
                j = end2 + 1
                merges += 1
            if body:
                out.append('{' + body + '}')
            i = j
        else:
            nxt = text.find('{', i)
            if nxt == -1:
                out.append(text[i:])
                break
            out.append(text[i:nxt])
            i = nxt
    return ''.join(out), merges


def _strip_style_default_tags(block_body, style_def):
    """Remove single-occurrence static override tags identical to the event's Style defaults."""
    if not style_def or FORBIDDEN_TAG_RE.search(block_body) or _RESET_TAG_RE.search(block_body):
        return block_body, 0
    checks = [
        ('bord', 'Outline', re.compile(rf'\\bord({_NUM})(?![0-9.])')),
        ('shad', 'Shadow', re.compile(rf'\\shad({_NUM})(?![0-9.])')),
        ('fscx', 'ScaleX', re.compile(rf'\\fscx({_NUM})(?![0-9.])')),
        ('fscy', 'ScaleY', re.compile(rf'\\fscy({_NUM})(?![0-9.])')),
        ('frz', 'Angle', re.compile(rf'\\frz?({_NUM})(?![0-9.])')),
        ('fsp', 'Spacing', re.compile(rf'\\fsp({_NUM})(?![0-9.])')),
    ]
    removed = 0
    cur = block_body
    for _, field_name, pat in checks:
        raw_def = style_def.get(field_name)
        if raw_def is None:
            continue
        try:
            def_val = float(str(raw_def).strip())
        except ValueError:
            continue
        matches = list(pat.finditer(cur))
        if len(matches) != 1:
            continue
        try:
            tag_val = float(matches[0].group(1))
        except ValueError:
            continue
        # Strict exact equality only — NEVER use epsilon tolerance around 0!
        # ASS has discontinuous zero-branches (e.g. fansub shadow trick \ko0\shad0.0001
        # or \shad1e-7, tiny \bord0.0001 switching blur target); rounding/stripping tiny
        # nonzero values to 0 breaks rendered output completely.
        if tag_val == def_val:
            cur = cur[:matches[0].start()] + cur[matches[0].end():]
            removed += 1
    return cur, removed


def minify_document(doc):
    """100% lossless ASS syntax minification, vector-rect clip downgrade, and libass advisories."""
    out_lines = list(doc.lines)
    blocks_merged = 0
    hex_shortened = 0
    style_tags_stripped = 0
    rect_clips_downgraded = 0
    drawings_cleaned = 0
    be_lines = []
    hidden_outline_lines = []
    frac_shad_lines = []
    drawing_counts = Counter()

    for line_no in sorted(doc.events):
        ev = doc.events[line_no]
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        orig_text = row['Text']
        style_def = doc.styles.get(row.get('Style', '').strip(), {})

        text, m_cnt = _merge_adjacent_blocks(orig_text)
        blocks_merged += m_cnt

        # Process override blocks.
        parts = []
        last_end = 0
        block_idx = 0
        is_drawing = False
        for m in BLOCK_RE.finditer(text):
            parts.append(text[last_end:m.start()])
            body = m.group(1)
            if _BE_TAG_RE.search(body):
                be_lines.append(line_no)
            if _FRAC_SHAD_RE.search(body):
                frac_shad_lines.append(line_no)
            try:
                st_out = float(str(style_def.get('Outline', '0')).strip())
            except ValueError:
                st_out = 0.0
            if st_out > 0 and _ALPHA3_FF_RE.search(body) and not _BORD_ZERO_RE.search(body):
                hidden_outline_lines.append(line_no)

            # Shorten &H00BBGGRR& color tags.
            body, h_cnt = _HEX_ZERO_PREFIX_RE.subn(r'\1\2', body)
            hex_shortened += h_cnt

            # Downgrade axis-aligned 4-vertex vector \clip/\iclip to rect \clip/\iclip.
            def _clip_repl(cm):
                nonlocal rect_clips_downgraded
                cinfo = _parse_clip(cm.group(1), cm.group(2))
                rect_str = _try_rect_from_vector_clip(cinfo)
                if rect_str is not None:
                    rect_clips_downgraded += 1
                    return rect_str
                return cm.group(0)

            if not FORBIDDEN_TAG_RE.search(body):
                body = CLIP_RE.sub(_clip_repl, body)

            if block_idx == 0:
                body, s_cnt = _strip_style_default_tags(body, style_def)
                style_tags_stripped += s_cnt

            if any(int(v) >= 1 for v in TAG_NUM_PATTERNS['p'].findall(body)):
                is_drawing = True
            if body:
                parts.append('{' + body + '}')
            last_end = m.end()
            block_idx += 1
        tail = text[last_end:]
        if is_drawing:
            cleaned_tail = ' '.join(tail.split())
            if cleaned_tail != tail:
                drawings_cleaned += 1
                tail = cleaned_tail
            if len(tail) >= 40:
                drawing_counts[tail] += 1
        parts.append(tail)
        new_text = ''.join(parts)
        if new_text != orig_text:
            fidx = {name: k for k, name in enumerate(ev.fields)}
            vals = list(ev.values)
            vals[fidx['Text']] = new_text
            out_lines[line_no - 1] = ev.render(vals)

    new_bytes = doc.serialize(out_lines)
    new_doc = Document(new_bytes, encoding=doc.encoding)
    ass2ttf_cands = [
        {'drawing_len': len(d), 'occurrences': cnt, 'approx_bytes': len(d) * cnt}
        for d, cnt in drawing_counts.most_common(10) if cnt >= 5
    ]
    return new_doc, {
        'enabled': True,
        'mode': 'lossless',
        'bytes_before': len(doc.raw),
        'bytes_after': len(new_bytes),
        'bytes_saved': len(doc.raw) - len(new_bytes),
        'blocks_merged': blocks_merged,
        'hex_shortened': hex_shortened,
        'style_tags_stripped': style_tags_stripped,
        'rect_clips_downgraded': rect_clips_downgraded,
        'drawings_cleaned': drawings_cleaned,
        'advisories': {
            'be_tag_lines': sorted(set(be_lines))[:20],
            'hidden_outline_lines': sorted(set(hidden_outline_lines))[:20],
            'fractional_shadow_lines': sorted(set(frac_shad_lines))[:20],
            'ass2ttf_candidates': ass2ttf_cands,
        },
    }


_FACTOR_TAG_SPECS = [
    ('fn', 'Fontname', re.compile(r'\\fn([^\\}]+)')),
    ('fs', 'Fontsize', re.compile(rf'\\fs(?![cp])({_NUM})(?![0-9.])')),
    ('bord', 'Outline', re.compile(rf'\\bord({_NUM})(?![0-9.])')),
    ('shad', 'Shadow', re.compile(rf'\\shad({_NUM})(?![0-9.])')),
    ('an', 'Alignment', re.compile(r'\\an([1-9])(?![0-9])')),
    ('fscx', 'ScaleX', re.compile(rf'\\fscx({_NUM})(?![0-9.])')),
    ('fscy', 'ScaleY', re.compile(rf'\\fscy({_NUM})(?![0-9.])')),
    ('fsp', 'Spacing', re.compile(rf'\\fsp({_NUM})(?![0-9.])')),
    ('frz', 'Angle', re.compile(rf'\\frz?({_NUM})(?![0-9.])')),
]


_ALPHA_GLOBAL_RE = re.compile(r'\\alpha&H[0-9A-Fa-f]{1,2}&', re.IGNORECASE)
_KAR_REAL_RE = re.compile(r'\\(?:kf?|K|kt)\s*-?\d|\\ko(?!0(?![0-9]))\s*-?\d')


def _split_aabgr(col_str, fallback_bgr='000000'):
    """Always parse full 8-hex AABGR before any color shortening (prevents alpha corruption)."""
    s = str(col_str or '').strip().upper().lstrip('&H').rstrip('&')
    if len(s) <= 6:
        s = '00' + s.zfill(6)
    else:
        s = s.zfill(8)[-8:]
    return s[:2], (s[2:] or fallback_bgr)


def _extract_outside_t_segments(body):
    """Split override block body into segments outside \\t(...) and concatenated inside-\\t text."""
    t_spans = []
    i = 0
    while i < len(body):
        ti = body.find('\\t(', i)
        if ti == -1:
            break
        depth = 0
        j = ti + 2
        while j < len(body):
            if body[j] == '(':
                depth += 1
            elif body[j] == ')':
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if depth == 0:
            t_spans.append((ti, j + 1))
            i = j + 1
        else:
            break
    out_segs = []
    in_parts = []
    cur = 0
    for a, b in t_spans:
        if a > cur:
            out_segs.append((cur, a, body[cur:a]))
        in_parts.append(body[a:b])
        cur = b
    if cur < len(body):
        out_segs.append((cur, len(body), body[cur:]))
    return out_segs, ''.join(in_parts)


def _match_static_outside_t(pat, tag_key, inside_t, out_segs):
    if inside_t:
        if f'\\{tag_key}' in inside_t:
            return []
        if tag_key in ('frz', 'frx', 'fry') and '\\fr' in inside_t:
            return []
        if tag_key == 'c' and ('\\1c' in inside_t or '\\c' in inside_t):
            return []
    hits = []
    for sa, _sb, seg in out_segs:
        for m in pat.finditer(seg):
            hits.append((sa + m.start(), sa + m.end(), m.group(1)))
    return hits


def factor_styles(doc, min_group_size=10, min_bytes_saved=128):
    """100% lossless Style factoring: hoist repeated static FBF override tags (incl. \\ko0 & static outside \\t) into [V4+ Styles]."""
    style_format = None
    last_style_idx = None
    existing_styles = set(doc.styles.keys())
    in_styles = False
    for idx, raw_ln in enumerate(doc.lines):
        s = raw_ln.strip()
        if s.startswith('[') and s.endswith(']'):
            in_styles = s.lower() in ('[v4+ styles]', '[v4 styles]')
            continue
        if in_styles:
            if s.lower().startswith('format:'):
                style_format = [c.strip() for c in s.split(':', 1)[1].split(',')]
            elif s.lower().startswith('style:'):
                last_style_idx = idx
    if not style_format or last_style_idx is None:
        return doc, {'enabled': True, 'mode': 'lossless', 'styles_created': 0, 'events_updated': 0, 'bytes_saved': 0}

    groups = defaultdict(list)
    for line_no in sorted(doc.events):
        ev = doc.events[line_no]
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        base_style = row.get('Style', '').strip()
        if base_style not in doc.styles:
            continue
        text = row['Text']
        if not text.startswith('{'):
            continue
        end_b = text.find('}')
        if end_b == -1:
            continue
        body = text[1:end_b]
        if _KAR_REAL_RE.search(body) or _RESET_TAG_RE.search(text):
            continue
        out_segs, inside_t = _extract_outside_t_segments(body)
        # Extract static style-representable tags appearing once outside \t(...) in the first override block.
        found = {}
        spans = []
        for tag_key, style_col, pat in _FACTOR_TAG_SPECS:
            if style_col not in style_format:
                continue
            ms = _match_static_outside_t(pat, tag_key, inside_t, out_segs)
            if len(ms) == 1:
                val = ms[0][2].strip()
                if val and ',' not in val:
                    found[style_col] = val
                    spans.append((ms[0][0], ms[0][1]))
        if not _ALPHA_GLOBAL_RE.search(body):
            bdef = doc.styles[base_style]
            for cpat, apat, ctk, atk, col, fbgr in (
                (r'\\1?c&H([0-9A-Fa-f]{1,8})&', r'\\1a&H([0-9A-Fa-f]{1,2})&', 'c', '1a', 'PrimaryColour', 'FFFFFF'),
                (r'\\2c&H([0-9A-Fa-f]{1,8})&', r'\\2a&H([0-9A-Fa-f]{1,2})&', '2c', '2a', 'SecondaryColour', '0019FF'),
                (r'\\3c&H([0-9A-Fa-f]{1,8})&', r'\\3a&H([0-9A-Fa-f]{1,2})&', '3c', '3a', 'OutlineColour', '000000'),
                (r'\\4c&H([0-9A-Fa-f]{1,8})&', r'\\4a&H([0-9A-Fa-f]{1,2})&', '4c', '4a', 'BackColour', '000000'),
            ):
                if col not in style_format:
                    continue
                baa, bbgr = _split_aabgr(bdef.get(col, f'&H00{fbgr}'), fbgr)
                cm = _match_static_outside_t(re.compile(cpat), ctk, inside_t, out_segs)
                am = _match_static_outside_t(re.compile(apat), atk, inside_t, out_segs)
                if len(cm) == 1 and len(am) <= 1:
                    bgr = cm[0][2].upper().zfill(6)[-6:]
                    aa = am[0][2].upper().zfill(2) if am else baa
                    found[col] = f'&H{aa}{bgr}'
                    spans.append((cm[0][0], cm[0][1]))
                    if am:
                        spans.append((am[0][0], am[0][1]))
                elif len(cm) == 0 and len(am) == 1:
                    aa = am[0][2].upper().zfill(2)
                    found[col] = f'&H{aa}{bbgr}'
                    spans.append((am[0][0], am[0][1]))
        if len(found) < 2:
            continue
        key = (base_style, tuple(sorted(found.items())))
        groups[key].append((line_no, ev, end_b, spans))

    out_lines = list(doc.lines)
    new_style_lines = []
    styles_created = 0
    events_updated = 0
    nl = '\r\n' if '\r\n' in ''.join(doc.lines[:10]) else '\n'

    for (base_style, tag_items), members in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(members) < min_group_size:
            continue
        idx_n = 1
        new_name = f'{base_style}_opt{idx_n}'
        while new_name in existing_styles:
            idx_n += 1
            new_name = f'{base_style}_opt{idx_n}'
        base_def = dict(doc.styles[base_style])
        base_def['Name'] = new_name
        for col, val in tag_items:
            base_def[col] = val
        style_row = 'Style: ' + ','.join(str(base_def.get(col, '')) for col in style_format) + nl
        saved_per_ev = sum(e - s for s, e in members[0][3]) - (len(new_name) - len(base_style))
        net_saved = saved_per_ev * len(members) - len(style_row.encode('utf-8'))
        if saved_per_ev * len(members) < min_bytes_saved or net_saved <= 0:
            continue
        existing_styles.add(new_name)
        new_style_lines.append(style_row)
        styles_created += 1
        for line_no, ev, end_b, spans in members:
            fidx = {name: k for k, name in enumerate(ev.fields)}
            vals = list(ev.values)
            vals[fidx['Style']] = new_name
            text = vals[fidx['Text']]
            body = text[1:end_b]
            for s0, s1 in sorted(spans, reverse=True):
                body = body[:s0] + body[s1:]
            rest = text[end_b + 1:]
            vals[fidx['Text']] = (('{' + body + '}') if body else '') + rest
            out_lines[line_no - 1] = ev.render(vals)
            events_updated += 1

    if not new_style_lines:
        return doc, {'enabled': True, 'mode': 'lossless', 'styles_created': 0, 'events_updated': 0, 'bytes_saved': 0}

    out_lines[last_style_idx + 1:last_style_idx + 1] = new_style_lines
    new_bytes = doc.serialize(out_lines)
    new_doc = Document(new_bytes, encoding=doc.encoding)
    return new_doc, {
        'enabled': True,
        'mode': 'lossless',
        'styles_created': styles_created,
        'events_updated': events_updated,
        'bytes_before': len(doc.raw),
        'bytes_after': len(new_bytes),
        'bytes_saved': len(doc.raw) - len(new_bytes),
    }


def _split_drawing_subpaths(drawing_str):
    r"""Split an ASS \p drawing string into individual 'm ...' subpath strings with bboxes."""
    tokens = DRAW_TOK_RE.findall(drawing_str)
    if not tokens:
        return []
    subpaths = []
    cur = []
    for tok in tokens:
        if tok == 'm' and cur:
            subpaths.append(cur)
            cur = ['m']
        else:
            cur.append(tok)
    if cur:
        subpaths.append(cur)
    out = []
    for sp in subpaths:
        if sp[0] != 'm':
            return []
        nums = [float(t) for t in sp if t not in 'mnlbspc']
        if len(nums) < 4 or len(nums) % 2 != 0:
            return []
        xs, ys = nums[0::2], nums[1::2]
        out.append({'text': ' '.join(sp), 'bbox': (min(xs), min(ys), max(xs), max(ys))})
    return out


def split_drawing_islands(doc, sparsity_thresh=0.35, min_bbox_area=40000):
    r"""100% lossless render speedup: split disjoint sparse \p1 islands to defeat 'Bitmaps are Rectangles'."""
    out_lines = []
    events_split = 0
    islands_created = 0
    area_before = 0.0
    area_after = 0.0
    event_by_line = {ln: ev for ln, ev in doc.events.items() if ev.kind == 'Dialogue'}

    for line_no, raw_ln in enumerate(doc.lines, 1):
        ev = event_by_line.get(line_no)
        if ev is None:
            out_lines.append(raw_ln)
            continue
        pe = parse_dialogue_event(ev, doc.styles, None, set())
        if (pe.p_scale < 1 or pe.an != 7 or pe.has_transform
                or abs(pe.fscx - 100.0) > 1e-6 or abs(pe.fscy - 100.0) > 1e-6
                or FORBIDDEN_TAG_RE.search(pe.text) or _PBO_NONZERO_RE.search(pe.text)):
            out_lines.append(raw_ln)
            continue
        # Only split single-block leading override + drawing body.
        m_first = BLOCK_RE.match(pe.text)
        if not m_first or BLOCK_RE.search(pe.text, m_first.end()):
            out_lines.append(raw_ln)
            continue
        prefix_block = pe.text[:m_first.end()]
        drawing_body = pe.text[m_first.end():].strip()
        subpaths = _split_drawing_subpaths(drawing_body)
        if len(subpaths) < 2:
            out_lines.append(raw_ln)
            continue

        s_factor = float(2 ** (pe.p_scale - 1))
        style_def = doc.styles.get(pe.style.strip(), {})
        try:
            bord = float(str(style_def.get('Outline', '0')).strip())
        except ValueError:
            bord = 0.0
        bm = re.findall(rf'\\bord({_NUM})', prefix_block)
        if bm:
            bord = float(bm[-1])
        pad = (4.0 * max(0.0, pe.blur) + max(0.0, bord) + 2.0) * s_factor

        # Union-find connected components on pad-expanded bboxes so holes & blur tails never split.
        n_sp = len(subpaths)
        parent = list(range(n_sp))
        def _find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i in range(n_sp):
            ax0, ay0, ax1, ay1 = subpaths[i]['bbox']
            for j in range(i + 1, n_sp):
                bx0, by0, bx1, by1 = subpaths[j]['bbox']
                if not (ax1 + pad < bx0 - pad or bx1 + pad < ax0 - pad or ay1 + pad < by0 - pad or by1 + pad < ay0 - pad):
                    ri, rj = _find(i), _find(j)
                    if ri != rj:
                        parent[rj] = ri

        comp_map = defaultdict(list)
        for i in range(n_sp):
            comp_map[_find(i)].append(subpaths[i])
        if len(comp_map) < 2:
            out_lines.append(raw_ln)
            continue

        island_areas = []
        ux0 = min(sp['bbox'][0] for sp in subpaths)
        uy0 = min(sp['bbox'][1] for sp in subpaths)
        ux1 = max(sp['bbox'][2] for sp in subpaths)
        uy1 = max(sp['bbox'][3] for sp in subpaths)
        union_area_px = ((ux1 - ux0) / s_factor) * ((uy1 - uy0) / s_factor)
        island_strings = []
        for comp in comp_map.values():
            ix0 = min(sp['bbox'][0] for sp in comp)
            iy0 = min(sp['bbox'][1] for sp in comp)
            ix1 = max(sp['bbox'][2] for sp in comp)
            iy1 = max(sp['bbox'][3] for sp in comp)
            island_areas.append(((ix1 - ix0) / s_factor) * ((iy1 - iy0) / s_factor))
            island_strings.append(' '.join(sp['text'] for sp in comp))
        sum_area_px = sum(island_areas)
        sparsity = (sum_area_px / union_area_px) if union_area_px > 0 else 1.0
        if sparsity >= sparsity_thresh or (pe.blur <= 0.0 and union_area_px < min_bbox_area):
            out_lines.append(raw_ln)
            continue

        fidx = {name: k for k, name in enumerate(ev.fields)}
        for istr in island_strings:
            vals = list(ev.values)
            vals[fidx['Text']] = prefix_block + istr
            out_lines.append(ev.render(vals))
        events_split += 1
        islands_created += len(island_strings)
        area_before += union_area_px
        area_after += sum_area_px

    if events_split == 0:
        return doc, {'enabled': True, 'mode': 'lossless', 'events_split': 0, 'islands_created': 0, 'bbox_area_reduction_pct': 0.0}
    new_bytes = doc.serialize(out_lines)
    new_doc = Document(new_bytes, encoding=doc.encoding)
    red_pct = round(100.0 * (area_before - area_after) / area_before, 2) if area_before > 0 else 0.0
    return new_doc, {
        'enabled': True,
        'mode': 'lossless',
        'events_split': events_split,
        'islands_created': islands_created,
        'bbox_area_before_px': round(area_before, 1),
        'bbox_area_after_px': round(area_after, 1),
        'bbox_area_reduction_pct': red_pct,
    }


def _rdp_indices(pts, max_err):
    """Ramer-Douglas-Peucker in (t_ms, x, y) returning kept endpoint indices."""
    if len(pts) <= 2:
        return [0, len(pts) - 1] if len(pts) == 2 else [0]
    t0, x0, y0 = pts[0]
    t1, x1, y1 = pts[-1]
    dt = float(t1 - t0)
    worst_idx = -1
    worst_err = -1.0
    for i in range(1, len(pts) - 1):
        ti, xi, yi = pts[i]
        frac = (ti - t0) / dt if dt > 0 else 0.0
        ex = x0 + (x1 - x0) * frac
        ey = y0 + (y1 - y0) * frac
        err = math.hypot(xi - ex, yi - ey)
        if err > worst_err:
            worst_err = err
            worst_idx = i
    if worst_err > max_err and worst_idx > 0:
        left = _rdp_indices(pts[:worst_idx + 1], max_err)
        right = _rdp_indices(pts[worst_idx:], max_err)
        return left[:-1] + [worst_idx + r for r in right]
    return [0, len(pts) - 1]


def fit_move_trajectories(doc, max_px_err=0.15, max_gap_ms=0, keep_fbf_actor=None, keep_fbf_layer=None):
    r"""Near-lossless RDP piecewise \move compression for contiguous translational FBF spans."""
    keep_actor_re = re.compile(keep_fbf_actor) if keep_fbf_actor else None
    keep_layers = set(int(x) for x in (keep_fbf_layer or []))
    parsed = []
    for ln in sorted(doc.events):
        ev = doc.events[ln]
        if ev.kind == 'Dialogue':
            parsed.append(parse_dialogue_event(ev, doc.styles, keep_actor_re, keep_layers))

    # Index same-layer lines for blending-order guard (l0.ASSWipe v0.3.2 lesson).
    layer_lines = defaultdict(list)
    for pe in parsed:
        layer_lines[pe.layer].append((pe.line, pe.start_ms, pe.end_ms))

    buckets = defaultdict(list)
    for pe in parsed:
        if not pe.eligible or not pe.has_pos or pe.has_clip or pe.org is not None:
            continue
        if pe.end_ms <= pe.start_ms:
            continue
        buckets[pe.sig_key].append(pe)

    out_lines = list(doc.lines)
    segments_created = 0
    lines_removed = 0
    modified_samples = []
    max_fit_err = 0.0

    for items in buckets.values():
        items.sort(key=lambda e: (e.start_ms, e.end_ms, e.line))
        # Partition into contiguous runs with blending-order safety.
        runs = []
        cur_run = []
        for pe in items:
            if not cur_run:
                cur_run = [pe]
                continue
            prev = cur_run[-1]
            gap = pe.start_ms - prev.end_ms
            # Check no intervening event on same layer overlaps this pair's time window.
            blocked = False
            if gap < 0 or gap > max_gap_ms:
                blocked = True
            else:
                lo_ln, hi_ln = min(prev.line, pe.line), max(prev.line, pe.line)
                win_s, win_e = prev.start_ms, pe.end_ms
                for o_ln, o_s, o_e in layer_lines[pe.layer]:
                    if lo_ln < o_ln < hi_ln and o_s < win_e and o_e > win_s:
                        blocked = True
                        break
            if blocked:
                runs.append(cur_run)
                cur_run = [pe]
            else:
                cur_run.append(pe)
        if cur_run:
            runs.append(cur_run)

        for run in runs:
            if len(run) < 3:
                continue
            pts = [((e.start_ms + e.end_ms) * 0.5, e.pos[0], e.pos[1]) for e in run]
            kn = _rdp_indices(pts, max_px_err)
            # Convert RDP knot intervals into non-overlapping segments covering every frame exactly once.
            seg_ranges = []
            start_idx = 0
            for k_pos in range(1, len(kn)):
                end_idx = kn[k_pos]
                # If not the last knot, end this segment at end_idx - 1 unless length < 3.
                seg_end = end_idx if k_pos == len(kn) - 1 else end_idx - 1
                if seg_end >= start_idx:
                    seg_ranges.append((start_idx, seg_end))
                    start_idx = seg_end + 1
            if start_idx < len(run):
                seg_ranges.append((start_idx, len(run) - 1))

            for s_i, e_i in seg_ranges:
                seg = run[s_i:e_i + 1]
                if len(seg) < 3:
                    continue
                first, last = seg[0], seg[-1]
                t1 = int(round((first.start_ms + first.end_ms) * 0.5)) - first.start_ms
                t2 = int(round((last.start_ms + last.end_ms) * 0.5)) - first.start_ms
                x0, y0 = first.pos
                x1, y1 = last.pos
                # Verify max error on this exact segment.
                dt = float(t2 - t1)
                seg_worst = 0.0
                for mem in seg:
                    tm = (mem.start_ms + mem.end_ms) * 0.5 - first.start_ms
                    frac = max(0.0, min(1.0, (tm - t1) / dt)) if dt > 0 else 0.0
                    err = math.hypot(mem.pos[0] - (x0 + (x1 - x0) * frac), mem.pos[1] - (y0 + (y1 - y0) * frac))
                    if err > seg_worst:
                        seg_worst = err
                if seg_worst > max_px_err + 1e-6:
                    continue
                max_fit_err = max(max_fit_err, seg_worst)
                move_tag = f'\\move({_fmt_num(x0)},{_fmt_num(y0)},{_fmt_num(x1)},{_fmt_num(y1)},{t1},{t2})'
                ev = first.ev
                fidx = {name: k for k, name in enumerate(ev.fields)}
                vals = list(ev.values)
                vals[fidx['Start']] = first.start_str
                vals[fidx['End']] = last.end_str
                ps0, ps1 = first.pos_span
                vals[fidx['Text']] = first.text[:ps0] + move_tag + first.text[ps1:]
                out_lines[first.line - 1] = ev.render(vals)
                for drop in seg[1:]:
                    out_lines[drop.line - 1] = None
                    lines_removed += 1
                    modified_samples.append((seg_worst, (drop.start_ms + drop.end_ms) // 2))
                segments_created += 1

    if segments_created == 0:
        return doc, {'enabled': True, 'mode': 'near-lossless', 'segments_created': 0, 'lines_removed': 0, 'max_fit_err_px': 0.0}, []
    final_lines = [ln for ln in out_lines if ln is not None]
    new_bytes = doc.serialize(final_lines)
    new_doc = Document(new_bytes, encoding=doc.encoding)
    return new_doc, {
        'enabled': True,
        'mode': 'near-lossless',
        'max_px_err': float(max_px_err),
        'segments_created': segments_created,
        'lines_removed': lines_removed,
        'max_fit_err_px': round(max_fit_err, 6),
        'bytes_before': len(doc.raw),
        'bytes_after': len(new_bytes),
        'bytes_saved': len(doc.raw) - len(new_bytes),
    }, modified_samples


def _select_sample_times(parsed_events, modified_samples, count):
    times = []
    seen = set()
    for _, t in sorted(modified_samples, key=lambda x: (-x[0], x[1])):
        t_int = max(0, int(t))
        if t_int not in seen:
            seen.add(t_int)
            times.append(t_int)
            if len(times) >= count:
                return sorted(times)
    if parsed_events and len(times) < count:
        mids = sorted({max(0, (pe.start_ms + pe.end_ms) // 2) for pe in parsed_events if pe.end_ms > pe.start_ms})
        if mids:
            step = max(1, len(mids) // max(1, count - len(times)))
            for t in mids[::step]:
                if t not in seen:
                    seen.add(t)
                    times.append(t)
                    if len(times) >= count:
                        break
    return sorted(times)


def verify_rgba_renders(before_bytes, after_bytes, times_ms, ref_res, font_dirs, max_mae):
    """Render sampled frames via libass_render and compare premultiplied RGBA MAE (0..255)."""
    try:
        import numpy as np
        from PIL import Image
    except ImportError as exc:
        raise ValueError('--verify-rgba requires numpy and Pillow') from exc
    from libass_render import Renderer

    if not times_ms:
        return {
            'mode': 'near-lossless',
            'ref_res': list(ref_res),
            'max_mae_threshold_255': float(max_mae),
            'sample_count': 0,
            'mean_mae_255': 0.0,
            'max_mae_255': 0.0,
            'max_active_mae_255': 0.0,
            'max_peak_diff_255': 0.0,
            'passed': True,
            'samples': [],
        }

    r_before = None
    r_after = None
    try:
        r_before = Renderer(ref_res, ref_res, font_dirs)
        r_after = Renderer(ref_res, ref_res, font_dirs)
        r_before.load(before_bytes)
        r_after.load(after_bytes)
        samples = []
        with tempfile.TemporaryDirectory(prefix='ass-opt-verify-') as tmp:
            tmp_dir = Path(tmp)
            for idx, t in enumerate(times_ms):
                hb, _ = r_before.render(t)
                ha, _ = r_after.render(t)
                pb = tmp_dir / f'b_{idx:04d}.png'
                pa = tmp_dir / f'a_{idx:04d}.png'
                r_before.png(hb, pb)
                r_after.png(ha, pa)
                with Image.open(pb) as ib, Image.open(pa) as ia:
                    ab = np.asarray(ib.convert('RGBA'), dtype=np.float32) / 255.0
                    aa = np.asarray(ia.convert('RGBA'), dtype=np.float32) / 255.0
                ab[:, :, :3] *= ab[:, :, 3:4]
                aa[:, :, :3] *= aa[:, :, 3:4]
                delta = np.abs(ab - aa)
                mae = float(delta.mean() * 255.0)
                peak = float(delta.max() * 255.0)
                active = (ab[:, :, 3] > 0) | (aa[:, :, 3] > 0)
                active_mae = float(delta[active].mean() * 255.0) if active.any() else 0.0
                changed = int((delta.max(axis=2) > (0.5 / 255.0)).sum())
                samples.append({
                    'time_ms': int(t),
                    'mae_premultiplied_rgba_255': round(mae, 6),
                    'active_mae_premultiplied_rgba_255': round(active_mae, 6),
                    'peak_diff_255': round(peak, 6),
                    'changed_pixels': changed,
                })
        maes = [s['mae_premultiplied_rgba_255'] for s in samples]
        max_measured = max(maes)
        return {
            'mode': 'near-lossless',
            'ref_res': list(ref_res),
            'max_mae_threshold_255': float(max_mae),
            'sample_count': len(samples),
            'mean_mae_255': round(float(sum(maes) / len(maes)), 6),
            'max_mae_255': round(float(max_measured), 6),
            'max_active_mae_255': round(float(max(s['active_mae_premultiplied_rgba_255'] for s in samples)), 6),
            'max_peak_diff_255': round(float(max(s['peak_diff_255'] for s in samples)), 6),
            'passed': bool(max_measured <= max_mae),
            'samples': samples,
        }
    finally:
        if r_before is not None:
            r_before.close()
        if r_after is not None:
            r_after.close()


def _parse_res(value):
    try:
        import _common
        return _common.parse_play_res(value)
    except ImportError:
        try:
            w, h = map(int, value.lower().split('x'))
        except ValueError as exc:
            raise ValueError(f'Invalid --ref-res {value!r}; expected WIDTHxHEIGHT') from exc
        if w < 1 or h < 1:
            raise ValueError('--ref-res dimensions must be positive')
        return (w, h)


def _parse_layer_csv(value):
    if not value:
        return []
    out = []
    for tok in value.split(','):
        tok = tok.strip()
        if not tok:
            continue
        try:
            out.append(int(tok))
        except ValueError as exc:
            raise ValueError(f'Invalid layer integer in --keep-fbf-layer: {tok!r}') from exc
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input_pos', nargs='?', help='Input .ass file (positional alias for --input)')
    parser.add_argument('--input', dest='input_flag', help='Input .ass file')
    parser.add_argument('--output', required=True, help='Output near-lossless .ass file')
    parser.add_argument('--max-px-err', type=float, default=0.25, help='Max subpixel error px (default: 0.25)')
    parser.add_argument('--keep-fbf-actor', help='Regex of Actor/Name values excluded from merging')
    parser.add_argument('--keep-fbf-layer', help='CSV of Layer integers excluded from merging')
    parser.add_argument('--max-gap-ms', type=int, default=0, help='Max ms gap allowed between merged cues (default: 0)')
    parser.add_argument('--verify-rgba', action='store_true', help='Verify sampled frames via libass_render RGBA MAE')
    parser.add_argument('--ref-res', default='1920x1080', help='Render resolution for --verify-rgba (default: 1920x1080)')
    parser.add_argument('--max-mae', type=float, default=1.0, help='Max allowed premultiplied RGBA MAE (0..255, default: 1.0)')
    parser.add_argument('--font-dir', action='append', default=[], help='Font directory for --verify-rgba (repeatable)')
    parser.add_argument('--verify-samples', type=int, default=12, help='Number of frames sampled for --verify-rgba (default: 12)')
    parser.add_argument('--prune-invisible', action='store_true', help='Remove events producing zero visible pixels (l0.ASSWipe)')
    parser.add_argument('--prune-mode', choices=('auto', 'pixel', 'static'), default='auto', help='Invisible pruning backend (default: auto)')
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
            class _MinimalAgentIO:
                @staticmethod
                def add_compact_arg(p): p.add_argument('--compact', action='store_true', default=False)
                @staticmethod
                def add_schema_arg(p): p.add_argument('--schema', action='store_true', default=False)
                @staticmethod
                def is_compact(flag=False): return bool(flag)
                @classmethod
                def emit_json(cls, data, *, compact=False, **_kw):
                    print(json.dumps(data, ensure_ascii=False, indent=None if compact else 2, separators=(',', ':') if compact else None))
                @classmethod
                def emit_schema(cls, sd, *, compact=False, **_kw): cls.emit_json(sd, compact=compact); return 0
                @staticmethod
                def emit_error(code, message, *, exit_code=2, **_kw):
                    print(json.dumps({'ok': False, 'error': {'code': code, 'message': message}}, ensure_ascii=False, separators=(',', ':')), file=sys.stderr)
                    return int(exit_code)
            agent_io = _MinimalAgentIO

    _schema_doc = {
        'schema': 'ass-studio.cli-schema.v1',
        'command': 'ass_optimize.py',
        'required_args': ['--input', '--output'],
        'optional_flags': [
            '--max-px-err', '--keep-fbf-actor', '--keep-fbf-layer', '--max-gap-ms',
            '--verify-rgba', '--ref-res', '--max-mae', '--font-dir', '--verify-samples',
            '--prune-invisible', '--prune-mode', '--coalesce-gradients',
            '--minify', '--factor-styles', '--split-islands', '--fit-move',
            '--report', '--only-suspects', '--max-items', '--force', '--compact', '--schema',
        ],
        'minimal_example': 'python3 scripts/ass_optimize.py --input ep_fbf.ass --output ep_opt.ass --minify --factor-styles --split-islands --verify-rgba --force --compact',
    }
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(_schema_doc, compact=('--compact' in raw_argv))

    parser.add_argument('--coalesce-gradients', action='store_true', help='Merge adjacent identical-color rectangular \\clip gradient strips')
    parser.add_argument('--minify', action='store_true', help='Lossless ASS syntax cleanup, Style-default strip, rect-clip downgrade & libass advisories')
    parser.add_argument('--factor-styles', action='store_true', help='Lossless Style factoring: hoist repeated static FBF override tags to [V4+ Styles]')
    parser.add_argument('--split-islands', action='store_true', help='Lossless render speedup: split disjoint sparse \\p1 islands to shrink libass bitmap area')
    parser.add_argument('--fit-move', action='store_true', help='Near-lossless RDP piecewise \\move compression for contiguous translational FBF spans')
    parser.add_argument('--report', help='Optional JSON report output path')
    parser.add_argument('--force', action='store_true', help='Overwrite existing output/report')
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)
    if hasattr(agent_io, 'add_filter_args'):
        agent_io.add_filter_args(parser)
    args = parser.parse_args(raw_argv)
    if getattr(args, 'schema', False):
        return agent_io.emit_schema(_schema_doc, compact=args.compact)
    try:
        raw_input = args.input_flag or args.input_pos
        if not raw_input:
            raise ValueError('Input .ass path is required (pass positional <file> or --input <file>)')
        src = Path(raw_input).resolve()
        dst = Path(args.output).resolve()
        if not src.is_file():
            raise ValueError(f'Input ASS does not exist: {src}')
        if src == dst:
            raise ValueError('Output must not overwrite the input ASS file')
        if dst.exists() and not args.force:
            raise ValueError(f'Output already exists: {dst} (use --force to overwrite)')
        rep_path = None
        if args.report:
            rep_path = Path(args.report).resolve()
            if rep_path in (src, dst):
                raise ValueError('Report path must differ from input/output ASS')
            if rep_path.exists() and not args.force:
                raise ValueError(f'Report already exists: {rep_path} (use --force to overwrite)')

        keep_layers = _parse_layer_csv(args.keep_fbf_layer)
        doc = Document.read(src)
        work_doc = doc
        prune_report = None
        coalesce_report = None
        minify_report = None
        factor_report = None
        split_report = None
        fit_move_report = None
        extra_samples = []
        if args.prune_invisible:
            ref_res_prune = _parse_res(args.ref_res)
            work_doc, prune_report = prune_invisible_events(
                work_doc, mode=args.prune_mode, ref_res=ref_res_prune, font_dirs=args.font_dir
            )
        if args.minify:
            work_doc, minify_report = minify_document(work_doc)
        if args.coalesce_gradients:
            work_doc, coalesce_report = coalesce_gradient_lines(work_doc)
        if args.split_islands:
            work_doc, split_report = split_drawing_islands(work_doc)
        if args.fit_move:
            work_doc, fit_move_report, move_samples = fit_move_trajectories(
                work_doc,
                max_px_err=args.max_px_err,
                max_gap_ms=args.max_gap_ms,
                keep_fbf_actor=args.keep_fbf_actor,
                keep_fbf_layer=keep_layers,
            )
            extra_samples.extend(move_samples)

        new_bytes, report, modified_samples = optimize_document(
            work_doc,
            max_px_err=args.max_px_err,
            keep_fbf_actor=args.keep_fbf_actor,
            keep_fbf_layer=keep_layers,
            max_gap_ms=args.max_gap_ms,
        )
        modified_samples = list(modified_samples) + extra_samples
        if args.factor_styles:
            factored_doc, factor_report = factor_styles(Document(new_bytes, encoding=doc.encoding))
            new_bytes = factored_doc.raw
            report['bytes_after'] = len(new_bytes)
            report['byte_reduction_pct'] = round((100.0 * (len(doc.raw) - len(new_bytes)) / len(doc.raw)), 2) if doc.raw else 0.0
        if prune_report is not None:
            report['prune_invisible'] = prune_report
        if minify_report is not None:
            report['minify'] = minify_report
        if coalesce_report is not None:
            report['coalesce_gradients'] = coalesce_report
        if split_report is not None:
            report['split_islands'] = split_report
        if fit_move_report is not None:
            report['fit_move'] = fit_move_report
        if factor_report is not None:
            report['factor_styles'] = factor_report
        report['input'] = str(src)
        report['output'] = str(dst)

        verify_passed = True
        if args.verify_rgba:
            if args.verify_samples < 1:
                raise ValueError('--verify-samples must be positive')
            if not math.isfinite(args.max_mae) or args.max_mae < 0:
                raise ValueError('--max-mae must be finite and nonnegative')
            ref_res = _parse_res(args.ref_res)
            parsed_all = [
                parse_dialogue_event(doc.events[ln], doc.styles, None, set())
                for ln in sorted(doc.events) if doc.events[ln].kind == 'Dialogue'
            ]
            sample_times = _select_sample_times(parsed_all, modified_samples, args.verify_samples)
            before_utf8 = ''.join(doc.lines).encode('utf-8')
            after_doc = Document(new_bytes, encoding=doc.encoding)
            after_utf8 = ''.join(after_doc.lines).encode('utf-8')
            vrep = verify_rgba_renders(before_utf8, after_utf8, sample_times, ref_res, args.font_dir, args.max_mae)
            report['verification'] = vrep
            verify_passed = vrep['passed']

        suspect_items = []
        vrep = report.get('verification')
        if isinstance(vrep, dict) and not vrep.get('passed', True):
            suspect_items.append({
                'id': 'verification',
                'severity': 'error',
                'code': 'rgba_mae_exceeded',
                'score': float(vrep.get('max_mae', 1.0)),
                'evidence': {'max_mae': vrep.get('max_mae'), 'threshold': args.max_mae},
                'suggested_action': 'Tighten --max-px-err or exclude actor via --keep-fbf-actor',
            })
        report['suspect_items'] = suspect_items

        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(new_bytes)
        if rep_path is not None:
            rep_path.parent.mkdir(parents=True, exist_ok=True)
            rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        out_payload = (
            {'schema': report.get('schema'), 'input': str(src), 'output': str(dst), 'suspect_items': suspect_items}
            if getattr(args, 'only_suspects', False)
            else report
        )
        emit_kw = {'compact': args.compact, 'report_path': rep_path}
        if getattr(args, 'max_items', None) is not None:
            emit_kw['max_items'] = args.max_items
        agent_io.emit_json(out_payload, **emit_kw)
        return 0 if verify_passed else 3
    except (ValueError, OSError, KeyError, re.error) as exc:
        return agent_io.emit_error('optimize_error', str(exc), exit_code=2)


if __name__ == '__main__':
    sys.exit(main())
