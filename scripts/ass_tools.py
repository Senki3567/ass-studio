#!/usr/bin/env python3
"""Loss-preserving ASS inventory, guarded event-field patching, comparison, tag/timing/font/series auditing."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata

DEFAULT_EVENT_FIELDS = ('Layer', 'Start', 'End', 'Style', 'Name', 'MarginL', 'MarginR', 'MarginV', 'Effect', 'Text')
STANDARD = ('Layer Start End Style Name MarginL MarginR MarginV Effect Text '
            'Fontname Fontsize PrimaryColour SecondaryColour OutlineColour BackColour '
            'Bold Italic Underline StrikeOut ScaleX ScaleY Spacing Angle BorderStyle '
            'Outline Shadow Alignment Encoding').split()
NAMES = {x.casefold(): x for x in STANDARD}
NAMES['actor'] = 'Name'

SINGLETON_BLOCK_TAGS = ('pos', 'move', 'an', 'org', 'fad', 'fade', 'q')
HALLUCINATED_TAGS = ('opacity', 'scale', 'rotate', 'rotation', 'glow', 'color', 'x', 'y', 'z', 'size', 'align')
DRAWING_TOKEN_RE = re.compile(r'^[mnlbspc]|^-?\d+(?:\.\d+)?$')
DRAWING_COORD_RE = re.compile(r'-?\d+(?:\.\d+)?')
MOVE_TAG_RE = re.compile(
    r'\\move\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*,'
    r'\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)'
    r'(?:\s*,\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?))?\s*\)'
)
STYLE_FINGERPRINT_TAG_RE = re.compile(
    r'\\(?:(?:alpha|[1-4]a)&H[0-9A-Fa-f]+&'
    r'|[1-4]?c(?:&H[0-9A-Fa-f]+&)?(?![a-zA-Z])'
    r'|(?:x?bord|ybord|x?shad|yshad|blur|be)[-+]?\d+(?:\.\d+)?)'
)


def canonical(name):
    if not isinstance(name, str):
        raise ValueError('Field names must be strings')
    return NAMES.get(name.strip().casefold(), name.strip())


def normalized_mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'{label} must be a JSON object')
    result = {}
    for key, item in value.items():
        field = canonical(key)
        if field in result:
            raise ValueError(f'Duplicate field/alias in {label}: {field}')
        result[field] = item
    return result


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ending(line):
    m = re.search(r'(\r\n|\n|\r)$', line)
    return m.group(1) if m else ''


def physical_lines(text):
    parts = re.split(r'(\r\n|\n|\r)', text)
    return [parts[i] + (parts[i + 1] if i + 1 < len(parts) else '')
            for i in range(0, len(parts), 2) if parts[i] or i + 1 < len(parts)]


def timestamp_ms(value):
    m = re.fullmatch(r'(\d+):([0-5]\d):([0-5]\d)\.(\d{2})', value.strip())
    if not m:
        raise ValueError(f'Invalid ASS timestamp: {value!r}')
    h, minute, sec, cs = map(int, m.groups())
    return (h * 3600 + minute * 60 + sec) * 1000 + cs * 10


def decode_ass_uuencoded_section(lines):
    """Decode an ASS [Fonts] or [Graphics] uuencoded payload into raw bytes."""
    out = bytearray()
    for raw_line in lines:
        s = raw_line.strip()
        if not s or s.lower().startswith('fontname:') or s.lower().startswith('filename:'):
            continue
        vals = [ord(ch) - 33 for ch in s]
        if any(v < 0 or v > 63 for v in vals):
            raise ValueError(f'Invalid uuencode character in line: {s[:20]!r}')
        n = len(vals)
        for i in range(0, n, 4):
            chunk = vals[i:i + 4]
            if len(chunk) < 2:
                break
            b0 = (chunk[0] << 2) | (chunk[1] >> 4)
            out.append(b0 & 0xFF)
            if len(chunk) >= 3:
                b1 = ((chunk[1] & 0x0F) << 4) | (chunk[2] >> 2)
                out.append(b1 & 0xFF)
            if len(chunk) >= 4:
                b2 = ((chunk[2] & 0x03) << 6) | chunk[3]
                out.append(b2 & 0xFF)
    return bytes(out)


@dataclass
class Event:
    line: int
    kind: str
    prefix: str
    fields: tuple
    values: list
    newline: str

    def data(self):
        return dict(zip(self.fields, self.values))

    def render(self, values):
        return self.prefix + ','.join(values) + self.newline


class Document:
    def __init__(self, data, encoding=None):
        if data.startswith(b'version https://git-lfs.github.com/spec/v1'):
            raise ValueError('This is an LFS pointer; obtain the actual ASS object first')
        self.raw = data
        self.sha256 = digest(data)
        self.bom = b''
        for bom, codec in ((b'\xef\xbb\xbf', 'utf-8'),
                           (b'\xff\xfe', 'utf-16-le'), (b'\xfe\xff', 'utf-16-be')):
            if data.startswith(bom):
                self.bom, self.encoding = bom, codec
                data = data[len(bom):]
                break
        else:
            self.encoding = encoding or 'utf-8'
        try:
            text = data.decode(self.encoding)
        except UnicodeDecodeError as exc:
            raise ValueError('Cannot decode ASS; supply --encoding explicitly') from exc
        self.lines = physical_lines(text)
        self.events = {}
        self.styles = {}
        self.style_raw = {}
        self.sections = []
        self.section_ranges = []
        self.info = {}
        self.warnings = []
        self.extradata_ids = []
        self.embedded_fonts = []
        section, event_format, style_format = '', None, None
        current_font = None
        KNOWN_SECTIONS = {'script info', 'v4+ styles', 'v4 styles', 'events', 'fonts', 'graphics', 'aegisub project garbage', 'aegisub extradata'}
        for number, full in enumerate(self.lines, 1):
            body = full[:-len(ending(full))] if ending(full) else full
            stripped = body.strip()
            # In [Fonts] or [Graphics], a uuencoded 80-char line can start with '[' and even end with ']'.
            # Only treat [Header] as a true section header if it matches a valid ASS section header pattern.
            if stripped.startswith('[') and stripped.endswith(']'):
                candidate_sec = stripped[1:-1].strip().casefold()
                if section not in ('fonts', 'graphics') or candidate_sec in KNOWN_SECTIONS or len(stripped) < 40:
                    if current_font is not None:
                        self.embedded_fonts.append(current_font)
                        current_font = None
                    section = candidate_sec
                    if self.section_ranges:
                        self.section_ranges[-1]['end'] = number - 1
                    self.section_ranges.append({
                        'name': section,
                        'header': stripped,
                        'start': number - 1,
                        'end': len(self.lines),
                    })
                    self.sections.append({'name': stripped, 'line': number})
                    event_format, style_format = None, None
                    continue
            if section == 'fonts':
                if stripped.lower().startswith('fontname:'):
                    if current_font is not None:
                        self.embedded_fonts.append(current_font)
                    fname = stripped.split(':', 1)[1].strip()
                    current_font = {'fontname_header': fname, 'line': number, 'payload_lines': []}
                elif current_font is not None and stripped:
                    current_font['payload_lines'].append(stripped)
                continue
            if section == 'script info' and ':' in body and not stripped.startswith(';'):
                key, val = body.split(':', 1)
                self.info[key.strip()] = val.strip()
            if stripped.startswith('Format:'):
                fmt = tuple(canonical(f) for f in stripped.split(':', 1)[1].split(','))
                if section == 'events':
                    event_format = fmt
                    self.event_format = list(fmt)
                elif section in ('v4+ styles', 'v4 styles'):
                    style_format = fmt
            match = re.match(r'^([ \t]*)(Dialogue|Comment):([ \t]*)(.*)$', body)
            if match:
                if section != 'events':
                    self.warnings.append({'line': number, 'issue': 'event_outside_Events'})
                    continue
                if (not event_format or event_format[-1] != 'Text'
                        or len(set(event_format)) != len(event_format)):
                    self.warnings.append({'line': number, 'issue': 'ambiguous_or_missing_Event_Format'})
                    continue
                vals = match.group(4).split(',', len(event_format) - 1)
                if len(vals) != len(event_format):
                    self.warnings.append({'line': number, 'issue': 'wrong_event_field_count'})
                    continue
                self.events[number] = Event(number, match.group(2),
                    match.group(1) + match.group(2) + ':' + match.group(3),
                    event_format, vals, ending(full))
            elif stripped.startswith('Style:') and section in ('v4+ styles', 'v4 styles'):
                if not style_format or len(set(style_format)) != len(style_format):
                    self.warnings.append({'line': number, 'issue': 'missing_or_duplicate_style_Format'})
                    continue
                vals = stripped.split(':', 1)[1].lstrip().split(',', len(style_format) - 1)
                if len(vals) != len(style_format):
                    self.warnings.append({'line': number, 'issue': 'wrong_style_field_count'})
                    continue
                style = dict(zip(style_format, vals))
                name = style.get('Name', '').strip()
                if name in self.styles:
                    self.warnings.append({'line': number, 'issue': 'duplicate_style_name', 'name': name})
                self.styles[name] = style
                self.style_raw[name] = stripped
            elif section == 'aegisub extradata' and stripped.startswith('Data:'):
                ident = stripped.split(':', 1)[1].split(',', 1)[0].strip()
                if ident.isdigit():
                    self.extradata_ids.append(int(ident))
        if current_font is not None:
            self.embedded_fonts.append(current_font)

    @staticmethod
    def locate_sections(lines):
        """Locate ASS section start/end 0-based indices with [Fonts]/[Graphics] uuencode protection."""
        known = {'script info', 'v4+ styles', 'v4 styles', 'events', 'fonts', 'graphics',
                 'aegisub project garbage', 'aegisub extradata'}
        sections = []
        cur_name = ''
        for idx, full in enumerate(lines):
            eol = ending(full)
            body = full[:-len(eol)] if eol else full
            stripped = body.strip()
            if stripped.startswith('[') and stripped.endswith(']'):
                cand = stripped[1:-1].strip().casefold()
                if cur_name not in ('fonts', 'graphics') or cand in known or len(stripped) < 40:
                    if sections:
                        sections[-1]['end'] = idx
                    sections.append({'name': cand, 'header': stripped, 'start': idx, 'end': len(lines)})
                    cur_name = cand
        return sections

    @classmethod
    def read(cls, path, encoding=None):
        return cls(Path(path).read_bytes(), encoding)

    def serialize(self, lines=None):
        return self.bom + ''.join(self.lines if lines is None else lines).encode(self.encoding)

    def inventory(self):
        counts, styles, actors = Counter(), Counter(), Counter()
        fonts = {s.get('Fontname', '').strip() for s in self.styles.values()}
        refs, sweep, starts, ends, warnings = set(), [], [], [], list(self.warnings)
        features = Counter()
        for ev in self.events.values():
            row = ev.data()
            counts[ev.kind] += 1
            styles[row.get('Style', '').strip()] += 1
            actors[row.get('Name', '').strip()] += 1
            text = row['Text']
            for marker in re.findall(r'\{=([0-9=]+)\}', text):
                refs.update(int(i) for i in marker.split('=') if i)
            for block in re.findall(r'\{([^}]*)\}', text):
                fonts.update(f.strip() for f in re.findall(r'\\fn([^\\}]+)', block))
            if re.search(r'\\p[1-9]\d*\b', text):
                features['drawing_events'] += 1
            if re.search(r'\\(?:k[fo]?|K|kt)\d', text):
                features['karaoke_tag_events'] += 1
            if re.search(r'\\(?:move|t|fad|fade)\(', text):
                features['animated_events'] += 1
            try:
                a, b = timestamp_ms(row['Start']), timestamp_ms(row['End'])
                starts.append(a); ends.append(b)
                if b < a:
                    warnings.append({'line': ev.line, 'issue': 'End_before_Start'})
                if ev.kind == 'Dialogue' and b > a:
                    sweep.extend(((a, 1), (b, -1)))
            except (ValueError, KeyError) as exc:
                warnings.append({'line': ev.line, 'issue': str(exc)})
        live, peak = 0, 0
        for _, delta in sorted(sweep):
            live += delta; peak = max(peak, live)
        unknown = sorted(set(styles) - set(self.styles))
        return {'sha256': self.sha256, 'bytes': len(self.raw), 'encoding': self.encoding,
                'bom': self.bom.hex(), 'newline_counts': dict(Counter(ending(l) or 'none' for l in self.lines)),
                'sections': self.sections, 'script_info': self.info, 'event_counts': dict(counts),
                'event_formats': [list(f) for f in sorted({e.fields for e in self.events.values()})],
                'style_definitions': len(self.styles), 'style_usage': dict(styles),
                'actor_usage': dict(actors), 'fonts': sorted(f for f in fonts if f),
                'undefined_styles': unknown, 'features': dict(features),
                'time_span_ms': [min(starts), max(ends)] if starts else None,
                'peak_concurrent_dialogues': peak,
                'extradata': {'defined_count': len(self.extradata_ids),
                             'duplicate_ids': sorted(i for i,c in Counter(self.extradata_ids).items() if c > 1),
                             'undefined_referenced_ids': sorted(refs - set(self.extradata_ids))},
                'warnings': warnings}


def _normalize_style_tag(tag):
    """Canonicalize hex suffixes to uppercase while preserving exact numeric tricks like \\shad0.001."""
    if '&' in tag:
        prefix, rest = tag.split('&', 1)
        return prefix + '&' + rest.upper()
    return tag


def extract_style_fingerprint(doc):
    """Return sorted unique styling trick override tags across Dialogue events."""
    tags = set()
    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        text = ev.data().get('Text', '')
        for blk in re.findall(r'\{([^}]*)\}', text):
            if '\\' not in blk:
                continue
            for m in STYLE_FINGERPRINT_TAG_RE.finditer(blk):
                tags.add(_normalize_style_tag(m.group(0)))
    return tags


def compare(before, after, allowed_fields=None, style_fingerprint=False):
    allowed = {canonical(f) for f in allowed_fields} if allowed_fields is not None else None
    structural, changes, violations = [], [], []
    if before.encoding != after.encoding or before.bom != after.bom:
        structural.append({'issue': 'encoding_or_BOM_changed'})
    if len(before.lines) != len(after.lines):
        structural.append({'issue': 'physical_line_count_changed', 'before': len(before.lines), 'after': len(after.lines)})
    for number, (a, b) in enumerate(zip(before.lines, after.lines), 1):
        if a == b:
            continue
        ea, eb = before.events.get(number), after.events.get(number)
        if not ea or not eb or ea.kind != eb.kind or ea.fields != eb.fields:
            structural.append({'line': number, 'issue': 'non_event_or_event_structure_changed'})
            continue
        if ea.prefix != eb.prefix or ea.newline != eb.newline:
            structural.append({'line': number, 'issue': 'event_prefix_or_newline_changed'})
        changed = [f for f,x,y in zip(ea.fields, ea.values, eb.values) if x != y]
        changes.append({'line': number, 'kind': ea.kind, 'fields': changed})
        if allowed is not None:
            violations.extend({'line': number, 'field': f} for f in changed if f not in allowed)
    result = {'before_sha256': before.sha256, 'after_sha256': after.sha256,
              'identical_bytes': before.raw == after.raw, 'event_changes': changes,
              'structural_changes': structural, 'unauthorized_field_changes': violations,
              'scope_pass': None if allowed is None else not structural and not violations}
    if style_fingerprint:
        before_tags = extract_style_fingerprint(before)
        after_tags = extract_style_fingerprint(after)
        result['style_fingerprint_diff'] = {
            'before_tags': sorted(before_tags),
            'after_tags': sorted(after_tags),
            'dropped_tags': sorted(before_tags - after_tags),
            'added_tags': sorted(after_tags - before_tags),
        }
    return result


class PatchValidationError(ValueError):
    """Structured patch validation failure preserving ValueError compatibility."""

    def __init__(self, message, *, code='patch_validation_error', field_path=None, hint=None):
        super().__init__(message)
        self.code = code
        self.field_path = field_path
        self.hint = hint


_PATCH_PLAN_SCHEMA = {
    'schema': 'ass-studio.cli-schema.v1',
    'command': 'ass_tools.py patch',
    'description': 'Apply verified field-scoped edits to an ASS file without touching other bytes, BOM, or newlines.',
    'input_schema': {
        'type': 'object',
        'required': ['baseline_sha256', 'allowed_fields', 'edits'],
        'properties': {
            'baseline_sha256': {'type': 'string', 'description': 'SHA256 from `ass_tools.py inspect <file.ass>`'},
            'allowed_fields': {
                'type': 'array',
                'items': {'type': 'string'},
                'description': 'Allowed ASS event fields, e.g. ["Effect"] or ["Text", "Start", "End"]',
            },
            'edits': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'required': ['line', 'kind', 'expect', 'set'],
                    'properties': {
                        'line': {'type': 'integer', 'minimum': 1},
                        'kind': {'type': 'string', 'enum': ['Dialogue', 'Comment']},
                        'expect': {'type': 'object', 'description': 'Must include Start, End, Style, Name, Text'},
                        'set': {'type': 'object', 'description': 'Fields to update (subset of allowed_fields)'},
                    },
                },
            },
        },
    },
    'minimal_example': {
        'baseline_sha256': '<64-hex-sha256-from-inspect>',
        'allowed_fields': ['Effect'],
        'edits': [
            {
                'line': 24,
                'kind': 'Dialogue',
                'expect': {'Start': '0:00:02.00', 'End': '0:00:04.00', 'Style': 'Main', 'Name': 'A', 'Text': 'Hello'},
                'set': {'Effect': 'verified'},
            }
        ],
    },
}


def patch(source, plan_path, output, encoding=None, force=False):
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise PatchValidationError(
            'Use a distinct candidate output; install it after checking the baseline',
            code='overwrite_source_forbidden',
            field_path='$.output',
            hint='Pass a separate candidate path to --output (never overwrite the baseline master directly).',
        )
    if output.exists() and not force:
        raise PatchValidationError(
            'Candidate exists; choose another output or use --force intentionally',
            code='output_exists',
            field_path='$.output',
            hint='Use a new output filename or pass --force if intentionally replacing a candidate.',
        )
    doc = Document.read(source, encoding)
    plan = json.loads(Path(plan_path).read_text(encoding='utf-8-sig'))
    if not isinstance(plan, dict) or not isinstance(plan.get('allowed_fields'), list) or not isinstance(plan.get('edits'), list):
        raise PatchValidationError(
            'Plan must be an object with allowed_fields and edits lists',
            code='invalid_plan_shape',
            field_path='$',
            hint='Run `python3 scripts/ass_tools.py patch --schema` to inspect the required plan JSON structure.',
        )
    if plan.get('baseline_sha256') != doc.sha256:
        raise PatchValidationError(
            'Baseline SHA256 differs: reread the current ASS and update the plan',
            code='stale_baseline_sha256',
            field_path='$.baseline_sha256',
            hint=f'Run `ass_tools.py inspect` and set baseline_sha256 to "{doc.sha256}".',
        )
    allowed = {canonical(f) for f in plan.get('allowed_fields', [])}
    if not allowed:
        raise PatchValidationError(
            'Plan must declare allowed_fields',
            code='empty_allowed_fields',
            field_path='$.allowed_fields',
            hint='Provide non-empty list, e.g. ["Effect"] or ["Text"].',
        )
    lines, touched = doc.lines.copy(), set()
    for idx, edit in enumerate(plan.get('edits', [])):
        epath = f'$.edits[{idx}]'
        if not isinstance(edit, dict):
            raise PatchValidationError('Each edit must be a JSON object', code='invalid_edit_type', field_path=epath)
        number = edit.get('line')
        if type(number) is not int or number not in doc.events or number in touched:
            raise PatchValidationError(
                f'Invalid, unparsed or repeated event line {number!r}',
                code='invalid_edit_line',
                field_path=f'{epath}.line',
                hint='Use 1-based physical event line numbers from the ASS file without duplicates.',
            )
        touched.add(number)
        ev = doc.events[number]; old = ev.data()
        if edit.get('kind') != ev.kind:
            raise PatchValidationError(
                f'Kind differs at line {number}',
                code='kind_mismatch',
                field_path=f'{epath}.kind',
                hint=f'Expected "{ev.kind}" at line {number}.',
            )
        expected = normalized_mapping(edit.get('expect', {}), 'expect')
        required = {'Start', 'End', 'Style', 'Name', 'Text'} & set(ev.fields)
        if not required <= expected.keys():
            raise PatchValidationError(
                f'expect must include {sorted(required)} at line {number}',
                code='missing_expect_fields',
                field_path=f'{epath}.expect',
                hint=f'Include all required identity keys: {sorted(required)}.',
            )
        for field, val in expected.items():
            if field not in old or old[field] != val:
                raise PatchValidationError(
                    f'Expected {field} differs at line {number}',
                    code='expect_value_mismatch',
                    field_path=f'{epath}.expect.{field}',
                    hint='Reread the baseline event values before building the patch plan.',
                )
        updates = normalized_mapping(edit.get('set', {}), 'set')
        if not updates or not set(updates) <= allowed or not set(updates) <= set(ev.fields):
            raise PatchValidationError(
                f'Unknown, empty or unapproved fields at line {number}',
                code='unapproved_or_unknown_set_field',
                field_path=f'{epath}.set',
                hint=f'Only set non-empty fields inside allowed_fields={sorted(allowed)}.',
            )
        new = old.copy()
        for field, val in updates.items():
            if not isinstance(val, str) or '\r' in val or '\n' in val or '\x00' in val:
                raise PatchValidationError(
                    f'Values must be single-line strings at line {number}',
                    code='invalid_field_value',
                    field_path=f'{epath}.set.{field}',
                    hint='Replace newlines with ASS \\N inside Text.',
                )
            if field != 'Text' and ',' in val:
                raise PatchValidationError(
                    f'Comma is invalid in {field} at line {number}',
                    code='comma_in_non_text_field',
                    field_path=f'{epath}.set.{field}',
                    hint=f'Remove commas from non-Text field "{field}".',
                )
            new[field] = val
        if {'Start', 'End'} & set(updates):
            if timestamp_ms(new['End']) < timestamp_ms(new['Start']):
                raise PatchValidationError(
                    f'End before Start at line {number}',
                    code='end_before_start',
                    field_path=f'{epath}.set',
                    hint='Ensure End >= Start.',
                )
        lines[number - 1] = ev.render([new[f] for f in ev.fields])
    data = doc.serialize(lines)
    result = compare(doc, Document(data, doc.encoding), list(allowed))
    if not result['scope_pass']:
        raise ValueError('Internal invariant failure: candidate changes exceed allowed fields')
    if source.read_bytes() != doc.raw:
        raise ValueError('Source changed while preparing the candidate; reread baseline')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    result['output'] = str(output.resolve())
    return result


# ---------------------------------------------------------------------------
# NEW CAPABILITY 1: Structured Override Tag AST & Linter (lint-tags)
# ---------------------------------------------------------------------------

def _flush_drawing_origin_check(issues, p_mode, active_runs, has_an5_or_rot):
    if p_mode <= 0 or not has_an5_or_rot or not active_runs:
        return
    combined = ' '.join(active_runs).strip()
    if not combined:
        return
    nums = [float(t) for t in DRAWING_COORD_RE.findall(combined)]
    if len(nums) < 2:
        return
    xs = nums[0::2]
    ys = nums[1::2]
    n = min(len(xs), len(ys))
    xmin = min(xs[:n])
    ymin = min(ys[:n])
    if abs(xmin) > 1e-9 or abs(ymin) > 1e-9:
        issues.append({
            'issue': 'an5_nonzero_origin',
            'severity': 'warning',
            'p_mode': p_mode,
            'bbox_origin': [round(xmin, 4), round(ymin, 4)],
            'detail': (
                f'Drawing bbox origin ({xmin:g}, {ymin:g}) != (0, 0) with '
                f'\\an5 or \\frx/\\fry/\\frz; libass shifts \\an5 by non-zero origin'
            )
        })


def lint_event_text(text, duration_ms=None):
    """Inspect a single ASS event Text string for brace/tag syntax issues and extract visible runs."""
    issues = []
    depth = 0
    in_brace = False
    buf = []
    blocks = []
    visible_runs = []
    segments = []

    for idx, ch in enumerate(text):
        if ch == '{':
            if in_brace:
                issues.append({'issue': 'nested_open_brace', 'offset': idx})
            else:
                if buf:
                    run = ''.join(buf)
                    visible_runs.append(run)
                    segments.append(('text', run))
                    buf = []
                in_brace = True
            depth += 1
        elif ch == '}':
            if not in_brace or depth <= 0:
                issues.append({'issue': 'unmatched_close_brace', 'offset': idx})
                buf.append(ch)
            else:
                depth -= 1
                if depth == 0:
                    block_content = ''.join(buf)
                    blocks.append(block_content)
                    segments.append(('block', len(blocks) - 1, block_content))
                    buf = []
                    in_brace = False
        else:
            buf.append(ch)

    if in_brace or depth > 0:
        issues.append({'issue': 'unclosed_brace_block', 'offset': len(text)})
    elif buf:
        run = ''.join(buf)
        visible_runs.append(run)
        segments.append(('text', run))

    drawing_mode = 0
    has_an5 = False
    has_rot = False
    cur_fay = 0.0
    cur_fay_t = False
    fay_vi_hit = False
    active_p_runs = []
    fbf_tags = set()

    for seg in segments:
        if seg[0] == 'text':
            if drawing_mode > 0:
                active_p_runs.append(seg[1])
            elif (abs(cur_fay) > 1e-6 or cur_fay_t) and not fay_vi_hit:
                run_clean = re.sub(r'\\[Nn]', '\n', seg[1]).replace('\\h', ' ')
                if any(
                    ord(ch) > 127 and (
                        unicodedata.combining(ch) > 0
                        or any(unicodedata.combining(c) > 0 for c in unicodedata.normalize('NFD', ch))
                    )
                    for ch in run_clean
                ):
                    fay_vi_hit = True
            continue
        _, b_idx, blk = seg
        if blk.endswith('\\'):
            issues.append({'issue': 'trailing_backslash_before_brace_close', 'block_index': b_idx, 'block': blk})
        if '\\' not in blk:
            continue
        # Check nested and unclosed \t(...) in linear O(N) time (no ReDoS backtracking)
        t_pos = 0
        while True:
            t_start = blk.find('\\t(', t_pos)
            if t_start == -1:
                break
            p_depth = 1
            j = t_start + 3
            while j < len(blk) and p_depth > 0:
                if blk[j] == '(':
                    p_depth += 1
                elif blk[j] == ')':
                    p_depth -= 1
                j += 1
            if p_depth > 0:
                issues.append({
                    'issue': 'unclosed_transform_tag',
                    'severity': 'error',
                    'block_index': b_idx,
                    'detail': 'Unclosed \\t( missing matching closing parenthesis ")" before "}"',
                })
                break
            inner = blk[t_start + 3:j - 1]
            if '\\t(' in inner:
                issues.append({'issue': 'nested_transform_tag', 'block_index': b_idx})
            t_pos = j
        # Check negative or inverted \move timestamps
        for mv_m in MOVE_TAG_RE.finditer(blk):
            t1_s, t2_s = mv_m.group(5), mv_m.group(6)
            if t1_s is not None and t2_s is not None:
                t1_v, t2_v = float(t1_s), float(t2_s)
                if t1_v < 0 or t2_v < 0 or t2_v < t1_v:
                    issues.append({
                        'issue': 'invalid_move_timestamps',
                        'severity': 'warning',
                        'block_index': b_idx,
                        't1': t1_v,
                        't2': t2_v,
                    })
        # Track active \fay state left-to-right (resets on \r or \rStyleName; tracks animated \t(...\fay...))
        for fm in re.finditer(
            r'\\t\([^()]*(?:\([^()]*\)[^()]*)*\)|\\r[^\\}]*|\\fay([-+]?(?:\d+\.?\d*|\.\d+))',
            blk,
        ):
            tok_f = fm.group(0)
            if tok_f.startswith('\\t('):
                for tf in re.findall(r'\\fay([-+]?(?:\d+\.?\d*|\.\d+))', tok_f):
                    if abs(float(tf)) > 1e-6:
                        cur_fay_t = True
            elif tok_f.startswith('\\r'):
                cur_fay = 0.0
                cur_fay_t = False
            elif fm.group(1) is not None:
                cur_fay = float(fm.group(1))
        # Check hallucinated tags (e.g. \opacity, \scale, \rotate, \glow)
        for htag in HALLUCINATED_TAGS:
            if re.search(rf'\\{htag}(?![a-zA-Z])', blk):
                issues.append({'issue': 'hallucinated_override_tag', 'tag': htag, 'block_index': b_idx})
        # Check duplicate singleton tags outside \t(...)
        stripped_no_t = re.sub(r'\\t\([^()]*(?:\([^()]*\)[^()]*)*\)', '', blk)
        for stag in SINGLETON_BLOCK_TAGS:
            hits = re.findall(rf'\\{stag}(?![a-zA-Z])', stripped_no_t)
            if len(hits) > 1:
                issues.append({'issue': 'duplicate_singleton_tag_in_block', 'tag': stag, 'count': len(hits), 'block_index': b_idx})
        # Flag bare argument-less numeric override tags (e.g. \blur immediately followed by \ or })
        for em in re.finditer(r'\\(blur|be|bord|xbord|ybord|shad|xshad|yshad|fs|fscx|fscy|fsp|frx|fry|frz|fax|fay)(?=\\|$)', stripped_no_t):
            issues.append({
                'issue': 'empty_numeric_tag_arg',
                'severity': 'warning',
                'tag': f'\\{em.group(1)}',
                'block_index': b_idx,
                'detail': f'Numeric tag \\{em.group(1)} has no argument before next tag or closing brace',
            })
        # Flag scalar numeric tags given parenthesized args (e.g. \fsp(25.7,1) from buggy exporters)
        for pm in re.finditer(r'\\(blur|be|bord|xbord|ybord|shad|xshad|yshad|fs|fscx|fscy|fsp|frx|fry|frz|fax|fay)\(', blk):
            issues.append({
                'issue': 'parenthesized_scalar_arg',
                'severity': 'warning',
                'tag': f'\\{pm.group(1)}',
                'block_index': b_idx,
                'detail': f'Scalar numeric tag \\{pm.group(1)} does not accept parenthesized arguments; libass/VSFilter resets it to 0',
            })
        # Flag malformed hex color/alpha tags missing H (e.g. \alpha&FF&, \3a&85&) or double ampersand (&H85&&)
        for hm in re.finditer(r'\\([1-4]?[ca]|alpha)&([0-9A-Fa-f]{2,8}&|H[0-9A-Fa-f]{1,8}&&)', blk):
            issues.append({
                'issue': 'malformed_hex_tag',
                'severity': 'warning',
                'tag': f'\\{hm.group(1)}&{hm.group(2)}',
                'block_index': b_idx,
                'detail': f'Malformed hex literal \\{hm.group(1)}&{hm.group(2)}; ASS color/alpha tags require &H..& with a single trailing &',
            })
        # Flag empty \clip() / \iclip() left behind by broken macros
        for cm in re.finditer(r'\\(i?clip)\(\s*\)', blk):
            issues.append({
                'issue': 'empty_clip_arg',
                'severity': 'warning',
                'tag': f'\\{cm.group(1)}()',
                'block_index': b_idx,
                'detail': f'Empty \\{cm.group(1)}() has no rectangle or vector drawing payload',
            })
        # Flag inverted \t(t1, t2, ...) intervals where t1 > t2 (inconsistent libass vs VSFilter snap)
        for tm in re.finditer(r'\\t\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,', blk):
            try:
                t1_v, t2_v = float(tm.group(1)), float(tm.group(2))
            except ValueError:
                continue
            if t1_v > t2_v:
                issues.append({
                    'issue': 'inverted_t_interval',
                    'severity': 'warning',
                    't1': t1_v,
                    't2': t2_v,
                    'block_index': b_idx,
                    'detail': f'\\t({tm.group(1)},{tm.group(2)},...) has t1 > t2; renderer behavior diverges between libass and VSFilter',
                })
        # Track FBF restart tags on single-frame cues (skip no-op \fad(0,0))
        if duration_ms is not None and 0 <= duration_ms <= 50:
            for fm in re.finditer(r'\\(t|fade?)\(([^)]*)\)', blk):
                ftag, fargs = fm.group(1), fm.group(2)
                if ftag == 'fad':
                    parts = [p.strip() for p in fargs.split(',')]
                    if len(parts) == 2:
                        try:
                            if abs(float(parts[0])) <= 1e-9 and abs(float(parts[1])) <= 1e-9:
                                continue
                        except ValueError:
                            pass
                fbf_tags.add(f'\\{ftag}')
        # Track \an5 and 3D rotation tags (\frx/\fry/\frz)
        prev_has_an5_or_rot = has_an5 or has_rot
        an_hits = re.findall(r'\\an(\d+)', blk)
        if an_hits:
            has_an5 = (an_hits[-1] == '5')
        if re.search(r'\\fr[xyz](?![a-zA-Z])', blk):
            has_rot = True
        # Check drawing mode changes
        p_hits = re.findall(r'\\p(\d+)', blk)
        if p_hits:
            for p_raw in p_hits:
                p_val = int(p_raw)
                if p_val > 9:
                    issues.append({
                        'issue': 'drawing_scale_out_of_range',
                        'severity': 'error',
                        'p_scale': p_val,
                        'block_index': b_idx,
                        'detail': f'\\p{p_val} exceeds valid ASS drawing scale range 0..9',
                    })
            new_mode = int(p_hits[-1])
            if new_mode != drawing_mode:
                if drawing_mode > 0 and active_p_runs:
                    toks = ' '.join(active_p_runs).strip().split()
                    if toks and toks[0].lower() != 'm':
                        issues.append({
                            'issue': 'drawing_missing_leading_m',
                            'severity': 'error',
                            'first_token': toks[0],
                            'detail': 'ASS \\p drawing commands must begin with "m x y" or libass ignores the shape',
                        })
                _flush_drawing_origin_check(issues, drawing_mode, active_p_runs, prev_has_an5_or_rot)
                active_p_runs = []
                drawing_mode = new_mode

    if drawing_mode > 0 and active_p_runs:
        toks = ' '.join(active_p_runs).strip().split()
        if toks and toks[0].lower() != 'm':
            issues.append({
                'issue': 'drawing_missing_leading_m',
                'severity': 'error',
                'first_token': toks[0],
                'detail': 'ASS \\p drawing commands must begin with "m x y" or libass ignores the shape',
            })
    _flush_drawing_origin_check(issues, drawing_mode, active_p_runs, has_an5 or has_rot)

    if fbf_tags:
        sorted_tags = sorted(fbf_tags)
        issues.append({
            'issue': 'fbf_restart_tag',
            'severity': 'warning',
            'duration_ms': duration_ms,
            'tags': sorted_tags,
            'detail': (
                f'Dynamic tag(s) {", ".join(sorted_tags)} on FBF cue '
                f'(duration {duration_ms}ms <= 50ms) will restart every frame'
            )
        })

    joined_visible = ''.join(visible_runs)
    clean_visible = re.sub(r'\\[Nn]', '\n', joined_visible)
    clean_visible = re.sub(r'\\h', ' ', clean_visible)
    if drawing_mode > 0 and clean_visible.strip():
        tokens = clean_visible.strip().split()
        bad_tokens = [tok for tok in tokens if not DRAWING_TOKEN_RE.match(tok)]
        if bad_tokens:
            issues.append({'issue': 'non_drawing_text_while_p_mode_active', 'sample_tokens': bad_tokens[:5]})
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
        issues.append({
            'issue': 'event_control_bytes',
            'severity': 'warning',
            'detail': 'Non-printable ASCII control byte(s) detected in event text; may corrupt Aegisub/libass parsing',
        })
    if fay_vi_hit:
        issues.append({
            'issue': 'fay_vietnamese_diacritic_cluster',
            'severity': 'warning',
            'detail': '\\fay on accented Vietnamese text can detach combining marks on libass < 0.17.5; verify render or bake to vector shape',
        })

    return {
        'issues': issues,
        'override_block_count': len(blocks),
        'drawing_mode_at_end': drawing_mode,
        'visible_text': clean_visible
    }


def _extract_move_segment(ev, row):
    """Extract (start_ms, end_ms, speed_px_per_s) from an event containing \\move(...), or None."""
    try:
        start_ms = timestamp_ms(row['Start'])
        end_ms = timestamp_ms(row['End'])
    except (ValueError, KeyError):
        return None
    if end_ms <= start_ms:
        return None
    text = row.get('Text', '')
    for blk in re.findall(r'\{([^}]*)\}', text):
        if '\\move(' not in blk:
            continue
        m = MOVE_TAG_RE.search(blk)
        if not m:
            continue
        x1, y1, x2, y2 = (float(m.group(i)) for i in range(1, 5))
        t1_s, t2_s = m.group(5), m.group(6)
        if t1_s is not None and t2_s is not None:
            dt_ms = float(t2_s) - float(t1_s)
        else:
            dt_ms = float(end_ms - start_ms)
        if dt_ms <= 0:
            return None
        dist = math.hypot(x2 - x1, y2 - y1)
        return {
            'line': ev.line,
            'style': row.get('Style', ''),
            'actor': row.get('Name', '').strip(),
            'layer': row.get('Layer', '0').strip(),
            'start_ms': start_ms,
            'end_ms': end_ms,
            'speed_px_s': (dist / dt_ms) * 1000.0,
        }
    return None


def lint_document_tags(doc, max_vel_ratio=2.0):
    if not math.isfinite(max_vel_ratio) or max_vel_ratio <= 0:
        raise ValueError('max_vel_ratio must be finite and positive')
    findings_by_line = {}
    total_blocks = 0
    move_groups = defaultdict(list)

    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        dur_ms = None
        try:
            dur_ms = timestamp_ms(row['End']) - timestamp_ms(row['Start'])
        except (ValueError, KeyError):
            dur_ms = None
        res = lint_event_text(row.get('Text', ''), duration_ms=dur_ms)
        total_blocks += res['override_block_count']
        if res['issues']:
            findings_by_line[ev.line] = {
                'line': ev.line,
                'style': row.get('Style', ''),
                'issues': list(res['issues'])
            }
        seg = _extract_move_segment(ev, row)
        if seg is not None:
            vis_key = res.get('visible_text', '').strip()
            move_groups[(seg['actor'], seg['style'].strip(), seg['layer'], vis_key)].append(seg)

    # Advisory velocity-ratio check across contiguous Actor \move chains
    for segs in move_groups.values():
        if len(segs) < 2:
            continue
        segs.sort(key=lambda s: (s['start_ms'], s['end_ms'], s['line']))
        for prev, cur in zip(segs, segs[1:]):
            gap_ms = cur['start_ms'] - prev['end_ms']
            if not (0 <= gap_ms <= 20):
                continue
            v_prev = prev['speed_px_s']
            v_cur = cur['speed_px_s']
            if v_prev <= 1e-6 or v_cur <= 1e-6:
                continue
            ratio = v_cur / v_prev
            sym_ratio = max(ratio, 1.0 / ratio)
            if sym_ratio > max_vel_ratio:
                entry = findings_by_line.setdefault(cur['line'], {
                    'line': cur['line'],
                    'style': cur['style'],
                    'issues': []
                })
                entry['issues'].append({
                    'issue': 'move_velocity_jump',
                    'severity': 'warning',
                    'advisory': True,
                    'actor': cur['actor'],
                    'prev_line': prev['line'],
                    'velocity_ratio': round(ratio, 4),
                    'symmetric_ratio': round(sym_ratio, 4),
                    'threshold': max_vel_ratio,
                    'prev_speed_px_s': round(v_prev, 3),
                    'speed_px_s': round(v_cur, 3),
                    'detail': (
                        f'Advisory: \\move speed jump from line {prev["line"]} '
                        f'({v_prev:.1f} -> {v_cur:.1f} px/s, ratio {ratio:.2f}x) '
                        f'exceeds {max_vel_ratio:g}x; ignore if intentional piecewise easing'
                    )
                })

    findings = [findings_by_line[k] for k in sorted(findings_by_line)]

    # Document-level security (CVE-2026-92705) & cross-renderer portability checks
    document_issues = []
    if b'\x00' in (doc.raw or b''):
        document_issues.append({
            'issue': 'security_nul_byte',
            'severity': 'error',
            'detail': 'NUL byte (\\x00) detected in ASS file (CVE-2026-92705 polyglot / parser truncation risk)',
        })
    for idx, raw_line in enumerate(doc.lines, start=1):
        stripped = raw_line.strip()
        if re.match(r'^Automation\s+Scripts\s*:', stripped, re.IGNORECASE):
            document_issues.append({
                'issue': 'security_automation_header',
                'severity': 'error',
                'line': idx,
                'detail': 'Untrusted "Automation Scripts:" header detected (CVE-2026-92705 Aegisub autoload vector)',
            })
    for sname, sdict in sorted(doc.styles.items()):
        bs = str(sdict.get('BorderStyle', '')).strip()
        if bs == '4':
            document_issues.append({
                'issue': 'portability_borderstyle_4',
                'severity': 'warning',
                'style': sname,
                'detail': f'Style "{sname}" uses BorderStyle=4 (libass-specific opaque box; breaks VSFilter/XYSubFilter)',
            })
        enc = str(sdict.get('Encoding', '')).strip()
        if enc == '-1':
            document_issues.append({
                'issue': 'portability_encoding_negative',
                'severity': 'warning',
                'style': sname,
                'detail': f'Style "{sname}" uses Encoding=-1 (Aegisub 3.5+ only; legacy players expect 1 or 0)',
            })

    return {
        'schema': 'ass-studio.tag-lint.v1',
        'sha256': doc.sha256,
        'dialogue_events_checked': sum(1 for e in doc.events.values() if e.kind == 'Dialogue'),
        'total_override_blocks': total_blocks,
        'events_with_issues_count': len(findings),
        'document_issues_count': len(document_issues),
        'document_issues': document_issues,
        'findings': findings
    }


# ---------------------------------------------------------------------------
# NEW CAPABILITY 2: Quantitative Dialogue Timing & Cut/Cluster QC (timing-qc)
# ---------------------------------------------------------------------------

NON_DIALOGUE_ACTOR_PREFIXES = ('CLIP:', 'SURF:', 'SIGN:', 'FX:', 'FOLD:', 'SRC:', 'NOTE:')


def _is_non_dialogue_actor(actor):
    return str(actor or '').strip().upper().startswith(NON_DIALOGUE_ACTOR_PREFIXES)


def audit_timing(doc, styles=None, cuts_ms=None, max_cps=22.0, min_duration_ms=350, min_gap_ms=120, cut_bleed_ms=120,
                 include_non_dialogue=False):
    target_styles = {s.strip() for s in styles.split(',') if s.strip()} if styles else None
    cuts = sorted(int(c) for c in (cuts_ms or []))

    cues = []
    skipped_non_dialogue_count = 0
    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        style = row.get('Style', '').strip()
        if target_styles and style not in target_styles:
            continue
        actor = row.get('Name', '').strip()
        if not include_non_dialogue and _is_non_dialogue_actor(actor):
            skipped_non_dialogue_count += 1
            continue
        text = row.get('Text', '')
        if re.search(r'\\p[1-9]\d*\b', text):
            continue
        lint_info = lint_event_text(text)
        vis = lint_info['visible_text'].strip()
        if not vis:
            continue
        try:
            start = timestamp_ms(row['Start'])
            end = timestamp_ms(row['End'])
        except ValueError:
            continue
        if end <= start:
            continue
        cues.append({
            'line': ev.line,
            'style': style,
            'actor': row.get('Name', '').strip(),
            'start_ms': start,
            'end_ms': end,
            'duration_ms': end - start,
            'visible_text': vis,
            'char_count': len(re.sub(r'\s+', '', unicodedata.normalize('NFC', vis)))
        })

    cues.sort(key=lambda c: (c['start_ms'], c['end_ms'], c['line']))

    # Build 1:N continuation clusters (same style + same actor + gap <= min_gap_ms or trailing continuation punctuation)
    clusters = []
    for cue in cues:
        if clusters:
            prev = clusters[-1][-1]
            gap = cue['start_ms'] - prev['end_ms']
            same_speaker = (cue['style'] == prev['style']) and (cue['actor'] == prev['actor'])
            continues = prev['visible_text'].endswith(('...', '…', '—', '-', ','))
            if same_speaker and (0 <= gap <= min_gap_ms or (continues and 0 <= gap <= 400)):
                clusters[-1].append(cue)
                continue
        clusters.append([cue])

    cue_to_cluster = {}
    for c_idx, grp in enumerate(clusters):
        for member in grp:
            cue_to_cluster[member['line']] = (c_idx, len(grp))

    issues = []
    for i, cue in enumerate(cues):
        dur_s = cue['duration_ms'] / 1000.0
        cps = round(cue['char_count'] / dur_s, 2) if dur_s > 0 else 999.0
        c_idx, c_size = cue_to_cluster[cue['line']]

        if cue['duration_ms'] < min_duration_ms and c_size == 1:
            issues.append({
                'line': cue['line'],
                'type': 'flash_cue',
                'duration_ms': cue['duration_ms'],
                'detail': f'Duration {cue["duration_ms"]}ms is below {min_duration_ms}ms threshold'
            })
        if cps > max_cps:
            issues.append({
                'line': cue['line'],
                'type': 'high_cps',
                'cps': cps,
                'char_count': cue['char_count'],
                'duration_ms': cue['duration_ms'],
                'cluster_size': c_size
            })

        # Check gap to next cue in same style
        if i + 1 < len(cues) and cues[i + 1]['style'] == cue['style']:
            nxt = cues[i + 1]
            gap = nxt['start_ms'] - cue['end_ms']
            same_cluster = cue_to_cluster[nxt['line']][0] == c_idx
            if 0 < gap < min_gap_ms and not same_cluster:
                issues.append({
                    'line': cue['line'],
                    'next_line': nxt['line'],
                    'type': 'micro_gap',
                    'gap_ms': gap,
                    'detail': f'Gap of {gap}ms before line {nxt["line"]} causes visual blink; snap or widen'
                })
            elif gap < 0 and cue['actor'] == nxt['actor'] and cue['actor'] != '':
                issues.append({
                    'line': cue['line'],
                    'next_line': nxt['line'],
                    'type': 'same_speaker_overlap',
                    'overlap_ms': -gap
                })

        # Check scene-cut bleed
        for cut in cuts:
            if 0 < abs(cue['start_ms'] - cut) <= cut_bleed_ms:
                issues.append({
                    'line': cue['line'],
                    'type': 'cut_bleed_start',
                    'cut_ms': cut,
                    'delta_ms': cue['start_ms'] - cut
                })
            if 0 < abs(cue['end_ms'] - cut) <= cut_bleed_ms:
                issues.append({
                    'line': cue['line'],
                    'type': 'cut_bleed_end',
                    'cut_ms': cut,
                    'delta_ms': cue['end_ms'] - cut
                })

    return {
        'schema': 'ass-studio.timing-qc.v1',
        'sha256': doc.sha256,
        'dialogue_cues_evaluated': len(cues),
        'skipped_non_dialogue_count': skipped_non_dialogue_count,
        'continuation_clusters_count': sum(1 for g in clusters if len(g) > 1),
        'issue_count': len(issues),
        'issues': issues
    }


# ---------------------------------------------------------------------------
# NEW CAPABILITY 3: Font, Vietnamese Diacritic Coverage & [Fonts] Audit
# ---------------------------------------------------------------------------

def audit_fonts(doc, font_dirs=None, check_vietnamese=True):
    try:
        from fontTools.ttLib import TTFont, TTCollection
        has_fonttools = True
    except ImportError:
        has_fonttools = False

    # 1. Collect characters used per font family across the ASS file
    chars_by_font = defaultdict(set)
    for style_name, st in doc.styles.items():
        fn = st.get('Fontname', '').strip().lstrip('@')
        if fn:
            chars_by_font[fn]  # initialize key

    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        row = ev.data()
        style_name = row.get('Style', '').strip()
        default_fn = doc.styles.get(style_name, {}).get('Fontname', 'Arial').strip().lstrip('@')
        text = row.get('Text', '')
        if re.search(r'\\p[1-9]\d*\b', text):
            continue
        current_fn = default_fn
        pos = 0
        for m in re.finditer(r'\{([^}]*)\}', text):
            seg = text[pos:m.start()]
            clean_seg = re.sub(r'\\[Nnh]', '', seg)
            for ch in clean_seg:
                if not ch.isspace():
                    chars_by_font[current_fn].add(ch)
            blk = m.group(1)
            fn_hits = re.findall(r'\\fn([^\\}]+)', blk)
            if fn_hits:
                current_fn = fn_hits[-1].strip().lstrip('@')
            if re.search(r'\\r(?![a-zA-Z])', blk):
                current_fn = default_fn
            pos = m.end()
        tail = re.sub(r'\\[Nnh]', '', text[pos:])
        for ch in tail:
            if not ch.isspace():
                chars_by_font[current_fn].add(ch)

    # 2. Index available fonts in font_dirs and embedded [Fonts]
    family_to_cmaps = defaultdict(list)
    embedded_report = []

    def register_ttfont(tt, source_label):
        names = set()
        if 'name' in tt:
            for rec in tt['name'].names:
                if rec.nameID in (1, 4, 16):
                    try:
                        names.add(rec.toUnicode().strip())
                    except Exception:
                        pass
        cmap = set()
        if 'cmap' in tt:
            for table in tt['cmap'].tables:
                if table.isUnicode():
                    cmap.update(table.cmap.keys())
        for n in names:
            family_to_cmaps[n.casefold()].append({'source': source_label, 'family': n, 'codepoints': cmap})

    if has_fonttools:
        for directory in (font_dirs or []):
            dpath = Path(directory).resolve()
            if not dpath.is_dir():
                continue
            for fpath in sorted(dpath.rglob('*')):
                if not fpath.is_file() or fpath.suffix.casefold() not in ('.ttf', '.otf', '.ttc'):
                    continue
                try:
                    if fpath.suffix.casefold() == '.ttc':
                        ttc = TTCollection(str(fpath))
                        for idx, font in enumerate(ttc.fonts):
                            register_ttfont(font, f'{fpath.name}#{idx}')
                    else:
                        register_ttfont(TTFont(str(fpath)), fpath.name)
                except Exception:
                    pass

    for emb in doc.embedded_fonts:
        try:
            raw_bytes = decode_ass_uuencoded_section(emb['payload_lines'])
            sha = hashlib.sha256(raw_bytes).hexdigest()
            valid_sfnt = raw_bytes[:4] in (b'\x00\x01\x00\x00', b'OTTO', b'ttcf', b'true')
            if has_fonttools and valid_sfnt:
                register_ttfont(TTFont(io.BytesIO(raw_bytes)), f'embedded:{emb["fontname_header"]}')
            embedded_report.append({
                'fontname_header': emb['fontname_header'],
                'line': emb['line'],
                'decoded_bytes': len(raw_bytes),
                'sha256': sha,
                'valid_sfnt_signature': valid_sfnt
            })
        except Exception as exc:
            embedded_report.append({
                'fontname_header': emb['fontname_header'],
                'line': emb['line'],
                'error': str(exc)
            })

    # 3. Verify coverage per requested font family (with fontconfig fallback)
    fc_match_bin = shutil.which('fc-match')
    fc_cache = {}

    def lookup_fc_match(family_name):
        key = family_name.casefold()
        if key in fc_cache:
            return fc_cache[key]
        if not fc_match_bin:
            fc_cache[key] = None
            return None
        try:
            proc = subprocess.run(
                [fc_match_bin, '-f', '%{family}\t%{file}\n', '--', family_name],
                capture_output=True, text=True, timeout=5, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            fc_cache[key] = None
            return None
        if proc.returncode != 0 or not proc.stdout:
            fc_cache[key] = None
            return None
        first_line = proc.stdout.splitlines()[0].strip()
        if '\t' not in first_line:
            fc_cache[key] = None
            return None
        fam_field, file_field = first_line.split('\t', 1)
        returned_families = {f.strip().casefold() for f in fam_field.split(',') if f.strip()}
        fpath = Path(file_field.strip())
        if key not in returned_families or not fpath.is_file():
            fc_cache[key] = None
            return None
        fc_cache[key] = fpath
        return fpath

    font_checks = []
    suspect_items = []
    for fn, used_chars in sorted(chars_by_font.items()):
        if not used_chars:
            font_checks.append({
                'requested_family': fn,
                'used_char_count': 0,
                'status': 'unused',
                'missing_glyphs': []
            })
            continue
        matches = family_to_cmaps.get(fn.casefold(), [])
        if not matches:
            fc_path = lookup_fc_match(fn)
            if fc_path is not None and has_fonttools:
                try:
                    source_label = f'fc-match:{fc_path.name}'
                    if fc_path.suffix.casefold() == '.ttc':
                        ttc = TTCollection(str(fc_path))
                        for idx, font in enumerate(ttc.fonts):
                            register_ttfont(font, f'{source_label}#{idx}')
                    else:
                        tt = TTFont(str(fc_path))
                        register_ttfont(tt, source_label)
                        if not family_to_cmaps.get(fn.casefold()):
                            cmap = set()
                            if 'cmap' in tt:
                                for table in tt['cmap'].tables:
                                    if table.isUnicode():
                                        cmap.update(table.cmap.keys())
                            family_to_cmaps[fn.casefold()].append({'source': source_label, 'family': fn, 'codepoints': cmap})
                except Exception:
                    pass
                matches = family_to_cmaps.get(fn.casefold(), [])
        if not matches:
            font_checks.append({
                'requested_family': fn,
                'used_char_count': len(used_chars),
                'status': 'unverified_or_missing_in_font_dir',
                'missing_glyphs': []
            })
            suspect_items.append({
                'id': fn,
                'severity': 'warn',
                'code': 'font_unverified_or_missing',
                'score': 0.7,
                'evidence': {'used_char_count': len(used_chars)},
                'suggested_action': f'Pass --font-dir containing {fn} or run font_db.py match-font',
            })
        else:
            union_cp = set().union(*(m['codepoints'] for m in matches))
            missing_all = sorted(ch for ch in used_chars if ord(ch) not in union_cp)
            missing = missing_all if check_vietnamese else [ch for ch in missing_all if ord(ch) < 0x0100]
            missing_vi = [ch for ch in missing_all if ord(ch) >= 0x00C0]
            font_checks.append({
                'requested_family': fn,
                'matched_sources': [m['source'] for m in matches],
                'used_char_count': len(used_chars),
                'status': 'ok' if not missing else 'missing_glyphs',
                'missing_glyphs': missing,
                **({'missing_vietnamese_count': len(missing_vi)} if check_vietnamese else {}),
            })
            if missing:
                suspect_items.append({
                    'id': fn,
                    'severity': 'error',
                    'code': 'missing_glyphs',
                    'score': min(1.0, 0.5 + 0.05 * len(missing)),
                    'evidence': {'missing_count': len(missing), 'sample': ''.join(missing[:16])},
                    'suggested_action': f'Substitute or patch Vietnamese glyphs for {fn} via font_vi_patch.py',
                })

    return {
        'schema': 'ass-studio.font-audit.v1',
        'sha256': doc.sha256,
        'fonttools_available': has_fonttools,
        'check_vietnamese': bool(check_vietnamese),
        'embedded_fonts': embedded_report,
        'font_checks': font_checks,
        'suspect_items': suspect_items,
    }


# ---------------------------------------------------------------------------
# NEW CAPABILITY 4: Series-Wide Cross-Episode Consistency Audit (series-audit)
# ---------------------------------------------------------------------------

def audit_series(paths, encoding=None, *, only_suspects=False):
    episodes = []
    playres_Counter = Counter()
    matrix_Counter = Counter()
    style_signatures = defaultdict(lambda: defaultdict(list))
    all_actors = Counter()
    suspect_items = []

    for p in paths:
        doc = Document.read(p, encoding)
        inv = doc.inventory()
        ep_name = Path(p).name
        pr = f"{doc.info.get('PlayResX', 'unset')}x{doc.info.get('PlayResY', 'unset')}"
        ym = doc.info.get('YCbCr Matrix', 'unset')
        playres_Counter[pr] += 1
        matrix_Counter[ym] += 1

        for sname, sdict in doc.styles.items():
            sig = json.dumps(sdict, sort_keys=True, ensure_ascii=False)
            style_signatures[sname][sig].append(ep_name)

        for act, cnt in inv['actor_usage'].items():
            if act:
                all_actors[act] += cnt

        if inv['undefined_styles']:
            suspect_items.append({
                'id': ep_name,
                'severity': 'warn',
                'code': 'undefined_styles',
                'score': 0.8,
                'evidence': {'undefined_styles': inv['undefined_styles']},
                'suggested_action': f'Define missing styles in {ep_name}',
            })

        episodes.append({
            'file': ep_name,
            'sha256': doc.sha256,
            'play_res': pr,
            'ycbcr_matrix': ym,
            'dialogue_count': inv['event_counts'].get('Dialogue', 0),
            'undefined_styles': inv['undefined_styles'],
            'warnings_count': len(inv['warnings'])
        })

    style_divergences = {}
    for sname, sig_map in sorted(style_signatures.items()):
        if len(sig_map) > 1:
            style_divergences[sname] = [
                {'episodes': eps, 'definition': json.loads(sig)}
                for sig, eps in sig_map.items()
            ]
            suspect_items.append({
                'id': f'style:{sname}',
                'severity': 'error',
                'code': 'style_divergence',
                'score': 1.0,
                'evidence': {'variant_count': len(sig_map), 'episode_groups': list(sig_map.values())},
                'suggested_action': f'Unify Style {sname!r} across all episodes',
            })

    if len(playres_Counter) > 1:
        suspect_items.append({
            'id': 'header:PlayRes',
            'severity': 'error',
            'code': 'play_res_mismatch',
            'score': 0.95,
            'evidence': dict(playres_Counter),
            'suggested_action': 'Standardize PlayResX/PlayResY across episodes',
        })
    if len(matrix_Counter) > 1:
        suspect_items.append({
            'id': 'header:YCbCr Matrix',
            'severity': 'warn',
            'code': 'ycbcr_matrix_mismatch',
            'score': 0.85,
            'evidence': dict(matrix_Counter),
            'suggested_action': 'Standardize YCbCr Matrix across episodes',
        })

    out = {
        'schema': 'ass-studio.series-audit.v1',
        'episode_count': len(episodes),
        'play_res_distribution': dict(playres_Counter),
        'ycbcr_matrix_distribution': dict(matrix_Counter),
        'style_divergences_across_episodes': style_divergences,
        'suspect_items': suspect_items,
    }
    if not only_suspects:
        out['actor_inventory'] = dict(all_actors)
        out['episodes'] = episodes
    return out



def frame_to_ass_cs_midframe(frame_idx, fps=24000/1001):
    """Aegisub/muxtools-compatible mid-frame timestamp rounding to centiseconds."""
    frame_idx = int(frame_idx)
    if frame_idx <= 0:
        return 0
    if abs(fps - (24000.0 / 1001.0)) < 1e-4:
        t_prev_ms = ((frame_idx - 1) * 1001.0 * 1000.0) / 24000.0
        t_cur_ms = (frame_idx * 1001.0 * 1000.0) / 24000.0
    else:
        t_prev_ms = ((frame_idx - 1) * 1000.0) / fps
        t_cur_ms = (frame_idx * 1000.0) / fps
    mid_ms = 0.5 * (t_prev_ms + t_cur_ms)
    return int(round(mid_ms / 10.0))


def sync_fbf_document(
    doc,
    offset_frames,
    fps=24000/1001,
    target_style=None,
    output_path=None,
    rounding='floor',
    *,
    force=True,
    source_path=None,
):
    """
    Sync frame-by-frame (FBF) lines with exact integer millisecond floor division
    (default) or Aegisub/muxtools mid-frame centisecond rounding (--rounding midframe).
    Respects custom [Events] Format: field ordering and enforces overwrite safety when force=False.
    """
    if rounding not in ('floor', 'midframe'):
        raise ValueError("rounding must be 'floor' or 'midframe'")
    if output_path:
        out_p = Path(output_path).resolve()
        if source_path is not None and out_p == Path(source_path).resolve():
            raise ValueError('Output path must not overwrite the input ASS file')
        if out_p.exists() and not force:
            raise ValueError(f'Output already exists: {out_p} (pass --force to overwrite)')

    default_fmt = list(getattr(doc, 'event_format', None) or DEFAULT_EVENT_FIELDS)

    synced_lines = []
    synced_count = 0

    def fmt_cs(cs):
        cs = max(0, int(cs))
        total_sec = cs // 100
        rem_cs = cs % 100
        h = total_sec // 3600
        rem_s = total_sec % 3600
        m = rem_s // 60
        s = rem_s % 60
        return f"{h}:{m:02d}:{s:02d}.{rem_cs:02d}"

    for line_no, full in enumerate(doc.lines, 1):
        line_ending = ending(full)
        body = full[:-len(line_ending)] if line_ending else full
        if not (body.startswith("Dialogue:") or body.startswith("Comment:")):
            synced_lines.append(full)
            continue
        ev_obj = doc.events.get(line_no)
        fmt = list(ev_obj.fields) if ev_obj is not None else default_fmt
        maxsplit = max(1, len(fmt) - 1)
        idx_start = fmt.index('Start') if 'Start' in fmt else 1
        idx_end = fmt.index('End') if 'End' in fmt else 2
        idx_style = fmt.index('Style') if 'Style' in fmt else 3
        prefix_end = body.index(":") + 1
        prefix = body[:prefix_end]
        rest = body[prefix_end:]
        leading_ws = rest[:len(rest) - len(rest.lstrip(" \t"))]
        parts = rest.lstrip(" \t").split(",", maxsplit)
        if len(parts) <= max(idx_start, idx_end, idx_style):
            synced_lines.append(full)
            continue
        style = parts[idx_style].strip()
        if target_style and style != target_style:
            synced_lines.append(full)
            continue

        try:
            h1, m1, s1 = parts[idx_start].strip().split(":")
            st_sec = int(h1)*3600 + int(m1)*60 + float(s1)
            h2, m2, s2 = parts[idx_end].strip().split(":")
            et_sec = int(h2)*3600 + int(m2)*60 + float(s2)
        except (ValueError, IndexError):
            synced_lines.append(full)
            continue

        if rounding == 'midframe':
            n_st = round(st_sec * fps) + offset_frames
            n_et = round(et_sec * fps) + offset_frames
            st_cs = frame_to_ass_cs_midframe(n_st, fps)
            et_cs = max(st_cs + 1, frame_to_ass_cs_midframe(n_et, fps)) if n_et > n_st else st_cs
        else:
            dur_sec = et_sec - st_sec
            dur_cs = round(dur_sec * 100)
            n_orig = round(st_sec * fps)
            n_target = n_orig + offset_frames
            if abs(fps - (24000.0 / 1001.0)) < 1e-4:
                pts_ms = round((n_target * 1001 * 1000) / 24000)
            else:
                pts_ms = round((n_target * 1000.0) / fps)
            st_cs = pts_ms // 10
            et_cs = st_cs + dur_cs

        parts[idx_start] = fmt_cs(st_cs)
        parts[idx_end] = fmt_cs(et_cs)
        new_body = prefix + leading_ws + ",".join(parts)
        synced_lines.append(new_body + line_ending)
        synced_count += 1

    if output_path:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_text = "".join(synced_lines)
        out_p.write_bytes(doc.bom + out_text.encode(doc.encoding))

    return {
        'schema': 'ass-studio.sync-fbf.v1',
        'offset_frames': offset_frames,
        'rounding': rounding,
        'target_style': target_style,
        'synced_events': synced_count,
        'output': str(output_path) if output_path else None
    }


_HOSTILE_STYLE_VALUES = (
    'DejaVu Serif', '99', '&H00FF00FF', '&H0000FFFF', '&H0000FF00', '&H80FF0000',
    '-1', '-1', '-1', '-1', '175', '55', '12', '37', '1', '9', '8', '9', '120', '120', '120', '1',
)


def _extract_leading_override_tags(text: str) -> str:
    try:
        import ass_core as _ac
        return _ac.extract_leading_override_tags(text)
    except ImportError:
        blocks = []
        s = text.lstrip()
        while s.startswith('{'):
            end = s.find('}')
            if end < 0:
                break
            blocks.append(s[1:end])
            s = s[end + 1:]
        return ''.join(blocks)


def _has_tag(tag_blob: str, pattern: str) -> bool:
    return bool(re.search(pattern, tag_blob))


def _build_hostile_style_ass_text(doc: Document) -> str:
    out_lines = []
    in_styles = False
    for raw_line in doc.lines:
        stripped = raw_line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            in_styles = stripped.lower() in ('[v4+ styles]', '[v4 styles]')
            out_lines.append(raw_line)
            continue
        if in_styles and stripped.lower().startswith('style:'):
            nl = ending(raw_line)
            body = raw_line[:-len(nl)] if nl else raw_line
            prefix, rest = body.split(':', 1)
            parts = rest.split(',')
            if parts:
                style_name = parts[0].strip()
                hostile_rest = ','.join([style_name, *_HOSTILE_STYLE_VALUES])
                out_lines.append(f'{prefix}: {hostile_rest}{nl}')
                continue
        out_lines.append(raw_line)
    return ''.join(out_lines)


def audit_style_independence(
    doc: Document,
    *,
    actors: list[str] | None = None,
    styles: list[str] | None = None,
    all_dialogue: bool = False,
    verify_render: bool = False,
    font_dirs: list[str] | None = None,
    size: str = '1920x1080',
    max_samples: int = 4,
) -> dict:
    """Verify 100% inline style-independence (static override audit + optional hostile-style libass render diff)."""
    actor_set = {a.strip() for a in (actors or []) if a.strip()}
    style_set = {s.strip() for s in (styles or []) if s.strip()}
    selected = []
    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        d = ev.data()
        if actor_set and d.get('Name', '').strip() not in actor_set:
            continue
        if style_set and d.get('Style', '').strip() not in style_set:
            continue
        txt = d.get('Text', '')
        if not all_dialogue and not actor_set and not style_set:
            if not re.search(r'\\(?:pos|move|p[1-9]|org|fr[xyz])\b', txt):
                continue
        selected.append((ev, d))

    findings = []
    sample_times_ms = []
    for ev, d in selected:
        txt = d.get('Text', '')
        blob = _extract_leading_override_tags(txt)
        is_drawing = bool(re.search(r'\\p[1-9]\b', blob))
        missing = []
        if not _has_tag(blob, r'\\an[1-9]\b'):
            missing.append('\\an')
        if not _has_tag(blob, r'\\(?:1c|c)&H'):
            missing.append('\\c')
        if not _has_tag(blob, r'\\bord[-\d.]'):
            missing.append('\\bord')
        if not _has_tag(blob, r'\\shad[-\d.]'):
            missing.append('\\shad')
        if not is_drawing:
            if not _has_tag(blob, r'\\fn[^\\}]+'):
                missing.append('\\fn')
            if not _has_tag(blob, r'\\fs[-\d.]'):
                missing.append('\\fs')
            if not _has_tag(blob, r'\\i[01]\b'):
                missing.append('\\i')
            if not _has_tag(blob, r'\\u[01]\b'):
                missing.append('\\u')
            if not _has_tag(blob, r'\\s[01]\b'):
                missing.append('\\s')
            if not _has_tag(blob, r'\\fe\d+\b'):
                missing.append('\\fe')
        m_shad = re.search(r'\\shad([\d.]+)', blob)
        if m_shad and float(m_shad.group(1)) > 0.0:
            if not _has_tag(blob, r'\\4a&H'):
                missing.append('\\4a')
        if missing:
            findings.append({
                'line': ev.line,
                'actor': d.get('Name', ''),
                'style': d.get('Style', ''),
                'missing_tags': missing,
            })
        try:
            st_ms = timestamp_ms(d.get('Start', '0:00:00.00'))
            en_ms = timestamp_ms(d.get('End', '0:00:00.00'))
            if en_ms > st_ms:
                sample_times_ms.append((st_ms + en_ms) // 2)
        except ValueError:
            pass

    render_check = {'status': 'SKIPPED', 'reason': 'verify_render_not_requested'}
    if verify_render:
        if not sample_times_ms:
            render_check = {'status': 'UNKNOWN', 'reason': 'no_selected_events_with_valid_timing'}
        else:
            uniq_ms = sorted(set(sample_times_ms))
            if len(uniq_ms) > max_samples:
                step = max(1, len(uniq_ms) // max_samples)
                uniq_ms = uniq_ms[::step][:max_samples]
            try:
                import tempfile as _tf
                import numpy as _np
                from PIL import Image as _PILImage
                scripts_dir = str(Path(__file__).resolve().parent)
                if scripts_dir not in sys.path:
                    sys.path.insert(0, scripts_dir)
                import libass_render as _lr
                w_s, h_s = [int(x) for x in size.lower().split('x')]
                with _tf.TemporaryDirectory(prefix='ass_style_torture_') as td:
                    td_p = Path(td)
                    orig_p = td_p / 'orig.ass'
                    host_p = td_p / 'hostile.ass'
                    orig_p.write_bytes(doc.raw)
                    host_p.write_text(_build_hostile_style_ass_text(doc), encoding=doc.encoding)
                    orig_out = td_p / 'orig_png'
                    host_out = td_p / 'host_png'
                    _lr.render_times(str(orig_p), uniq_ms, (w_s, h_s), str(orig_out), font_dirs=font_dirs or [], force=True)
                    _lr.render_times(str(host_p), uniq_ms, (w_s, h_s), str(host_out), font_dirs=font_dirs or [], force=True)
                    max_diff = 0
                    per_ts = []
                    for o_png, h_png, ts in zip(sorted(orig_out.glob('*.png')), sorted(host_out.glob('*.png')), uniq_ms):
                        a = _np.asarray(_PILImage.open(o_png).convert('RGBA'), dtype=_np.int16)
                        b = _np.asarray(_PILImage.open(h_png).convert('RGBA'), dtype=_np.int16)
                        diff = int(_np.max(_np.abs(a - b)))
                        max_diff = max(max_diff, diff)
                        per_ts.append({'time_ms': ts, 'max_abs_diff': diff})
                    render_check = {
                        'status': 'PASS' if max_diff == 0 else 'FAIL',
                        'max_pixel_diff': max_diff,
                        'samples_checked': per_ts,
                    }
            except Exception as exc:
                render_check = {
                    'status': 'UNKNOWN',
                    'reason': f'{type(exc).__name__}: {exc}',
                }

    if findings or render_check.get('status') == 'FAIL':
        status = 'FAIL'
    elif verify_render and render_check.get('status') == 'UNKNOWN':
        status = 'UNKNOWN'
    else:
        status = 'PASS'

    return {
        'schema': 'ass-studio.style-torture.v1',
        'sha256': doc.sha256,
        'status': status,
        'events_checked': len(selected),
        'static_issues_count': len(findings),
        'findings': findings,
        'render_check': render_check,
    }


def audit_fbf(
    doc: Document,
    *,
    actors: list[str] | None = None,
    styles: list[str] | None = None,
    fps: float | None = None,
    pts_json: str | None = None,
    max_fbf_dur_ms: int = 120,
) -> dict:
    """Audit FBF centisecond boundaries, midpoint snapping, Actor labeling, Aegisub fold balance, and protected micro-tags."""
    actor_set = {a.strip() for a in (actors or []) if a.strip()}
    style_set = {s.strip() for s in (styles or []) if s.strip()}

    # 1. Fold balance on Comment lines
    fold_stack = []
    fold_issues = []
    for ev in doc.events.values():
        if ev.kind != 'Comment':
            continue
        d = ev.data()
        eff = d.get('Effect', '')
        m_fold = re.search(r'_aegi_folddata\s*:\s*([^;\s]+)', eff)
        if not m_fold:
            continue
        val = m_fold.group(1)
        if val.startswith('1') or val.startswith('0'):
            fold_stack.append((ev.line, d.get('Name', ''), d.get('Text', ''))) 
        elif val.startswith('-1') or val == 'close':
            if fold_stack:
                fold_stack.pop()
            else:
                fold_issues.append({'line': ev.line, 'code': 'unmatched_fold_close', 'effect': eff})
    for line_no, actor, txt in fold_stack:
        fold_issues.append({'line': line_no, 'code': 'unclosed_fold', 'actor': actor, 'text': txt[:40]})

    # 2. Group FBF runs & check Actor / micro-values
    runs = {}
    blank_actor_fbf = []
    protected_micro_lines = []
    for ev in doc.events.values():
        if ev.kind != 'Dialogue':
            continue
        d = ev.data()
        actor = d.get('Name', '').strip()
        style = d.get('Style', '').strip()
        if actor_set and actor not in actor_set:
            continue
        if style_set and style not in style_set:
            continue
        txt = d.get('Text', '')
        if re.search(r'\\(?:shad0\.0*1|bord0\.0*1|ko0|k0)(?![\d.])', txt):
            protected_micro_lines.append({'line': ev.line, 'actor': actor, 'style': style})
        try:
            st_ms = timestamp_ms(d.get('Start', '0:00:00.00'))
            en_ms = timestamp_ms(d.get('End', '0:00:00.00'))
        except ValueError:
            continue
        dur = en_ms - st_ms
        if 0 < dur <= max_fbf_dur_ms:
            key = (style, actor, d.get('Layer', '0').strip())
            runs.setdefault(key, []).append((ev.line, st_ms, en_ms))
            if not actor:
                blank_actor_fbf.append(ev.line)

    overlaps = []
    micro_gaps = []
    midpoint_violations = []
    pts_list_ms = None
    if pts_json:
        raw_pts = json.loads(Path(pts_json).read_text(encoding='utf-8'))
        frames_arr = raw_pts.get('frames', raw_pts if isinstance(raw_pts, list) else [])
        pts_list_ms = []
        for fr in frames_arr:
            if isinstance(fr, dict) and 'pts_ms' in fr:
                pts_list_ms.append(float(fr['pts_ms']))
            elif isinstance(fr, dict) and 'pts_time' in fr:
                pts_list_ms.append(float(fr['pts_time']) * 1000.0)
        pts_list_ms.sort()

    for (style, actor, layer), items in runs.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x[1], x[2], x[0]))
        for idx in range(1, len(items)):
            prev_line, prev_st, prev_en = items[idx - 1]
            cur_line, cur_st, cur_en = items[idx]
            if prev_en > cur_st:
                overlaps.append({
                    'style': style, 'actor': actor, 'layer': layer,
                    'prev_line': prev_line, 'cur_line': cur_line,
                    'overlap_ms': prev_en - cur_st,
                })
            elif 0 < (cur_st - prev_en) <= 20:
                micro_gaps.append({
                    'style': style, 'actor': actor, 'layer': layer,
                    'prev_line': prev_line, 'cur_line': cur_line,
                    'gap_ms': cur_st - prev_en,
                })
        if pts_list_ms:
            for line_no, st_ms, en_ms in items:
                matched = [p for p in pts_list_ms if st_ms <= p < en_ms]
                if len(matched) == 0:
                    midpoint_violations.append({
                        'line': line_no, 'actor': actor, 'start_ms': st_ms, 'end_ms': en_ms,
                        'code': 'no_frame_pts_in_cue_window',
                    })
        elif fps and fps > 0:
            frame_ms = 1000.0 / float(fps)
            for line_no, st_ms, en_ms in items:
                k0 = int(round(st_ms / frame_ms))
                pts_k = k0 * frame_ms
                if not (st_ms <= pts_k + 0.5 and pts_k < en_ms + 0.5):
                    midpoint_violations.append({
                        'line': line_no, 'actor': actor, 'start_ms': st_ms, 'end_ms': en_ms,
                        'expected_pts_ms': round(pts_k, 2),
                        'code': 'centisecond_boundary_drift',
                    })

    has_error = bool(overlaps or micro_gaps or midpoint_violations or fold_issues)
    has_warn = bool(blank_actor_fbf)
    status = 'FAIL' if has_error else ('WARN' if has_warn else 'PASS')
    return {
        'schema': 'ass-studio.fbf-audit.v1',
        'sha256': doc.sha256,
        'status': status,
        'fbf_runs_count': sum(1 for v in runs.values() if len(v) >= 2),
        'fbf_events_count': sum(len(v) for v in runs.values()),
        'overlaps': overlaps,
        'micro_gaps': micro_gaps,
        'midpoint_violations': midpoint_violations,
        'blank_actor_fbf_lines': blank_actor_fbf,
        'fold_issues': fold_issues,
        'protected_micro_value_lines': protected_micro_lines,
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    inv = sub.add_parser('inspect'); inv.add_argument('ass'); inv.add_argument('--encoding')
    edit = sub.add_parser('patch'); edit.add_argument('ass', nargs='?'); edit.add_argument('plan', nargs='?')
    edit.add_argument('--output'); edit.add_argument('--encoding'); edit.add_argument('--force', action='store_true')
    diff = sub.add_parser('compare'); diff.add_argument('before'); diff.add_argument('after')
    diff.add_argument('--allowed-fields', nargs='+'); diff.add_argument('--encoding')
    diff.add_argument('--style-fingerprint', action='store_true', help='Compare unique styling trick tags and flag dropped user-intent tags')

    lint_p = sub.add_parser('lint-tags', help='Audit ASS override tag syntax, security (CVE-2026-92705), portability, and Vietnamese \\fay clusters')
    lint_p.add_argument('ass'); lint_p.add_argument('--encoding')
    lint_p.add_argument('--max-vel-ratio', type=float, default=2.0, help='Advisory velocity-ratio threshold for contiguous Actor \\move chains (default: 2.0)')
    lint_p.add_argument('--strict', action='store_true', help='Return non-zero exit code if any tag or document lint issue is found')

    tqc_p = sub.add_parser('timing-qc', help='Audit dialogue CPS, flash cues, micro-gaps, and scene-cut bleeds with 1:N cluster immunity')
    tqc_p.add_argument('ass'); tqc_p.add_argument('--styles', help='Comma-separated dialogue styles')
    tqc_p.add_argument('--cuts-ms', type=int, nargs='*', help='Scene cut timestamps in ms')
    tqc_p.add_argument('--bleed-scene-cuts', help='Optional JSON file containing scene cut timestamps in ms')
    tqc_p.add_argument('--max-cps', '--cps-warn', dest='max_cps', type=float, default=22.0)
    tqc_p.add_argument('--min-duration-ms', '--flash-ms', dest='min_duration_ms', type=int, default=350)
    tqc_p.add_argument('--min-gap-ms', type=int, default=120)
    tqc_p.add_argument('--cut-bleed-ms', type=int, default=120)
    tqc_p.add_argument('--include-non-dialogue', action='store_true',
                       help='Include non-dialogue Actor prefixes (CLIP:, SURF:, SIGN:, FX:, FOLD:, SRC:, NOTE:) in timing checks')
    tqc_p.add_argument('--encoding')

    fa_p = sub.add_parser('font-audit', help='Verify font family names, Vietnamese glyph coverage, and [Fonts] uuencoding')
    fa_p.add_argument('ass'); fa_p.add_argument('--font-dir', action='append', default=[])
    fa_p.add_argument(
        '--check-vietnamese',
        action=argparse.BooleanOptionalAction,
        default=True,
        help='Verify Vietnamese glyph coverage (default: enabled; pass --no-check-vietnamese to restrict to basic Latin)',
    )
    fa_p.add_argument('--encoding')

    sa_p = sub.add_parser('series-audit', help='Compare multiple episode ASS files for Style, PlayRes, YCbCr Matrix, and Actor consistency')
    sa_p.add_argument('ass_files', nargs='+')
    sa_p.add_argument('--strict-styles', '--fail-on-style-conflict', dest='fail_on_style_conflict', action='store_true',
                      help='Return non-zero exit code if any style definition diverges across episodes (SubKt/muxtools guard)')
    sa_p.add_argument('--encoding')

    fbf_p = sub.add_parser('sync-fbf', help='Sync FBF lines with integer millisecond floor or Aegisub mid-frame rounding')
    fbf_p.add_argument('ass')
    fbf_p.add_argument('--offset-frames', type=int, required=True, help='Number of video frames to shift')
    fbf_p.add_argument('--fps', type=float, default=24000/1001, help='Video frame rate (default: 23.976)')
    fbf_p.add_argument('--rounding', choices=('floor', 'midframe'), default='floor', help='Timestamp rounding mode (default: floor)')
    fbf_p.add_argument('--style', help='Target style (default: all styles)')
    fbf_p.add_argument('--output', required=True, help='Output candidate ASS file')
    fbf_p.add_argument('--encoding')
    fbf_p.add_argument('--force', action='store_true', help='Overwrite existing output file')

    fsub_p = sub.add_parser('font-subset', help='Subset fonts to exact glyphs used in an ASS script (preserving OpenType GPOS/GSUB/mark)')
    fsub_p.add_argument('ass')
    fsub_p.add_argument('--font-dir', action='append', required=True, help='Directory containing source TTF/OTF fonts')
    fsub_p.add_argument('--out-dir', required=True, help='Directory for subsetted fonts')
    fsub_p.add_argument('--rename-prefix', default=None, help='Optional prefix to rename internal font family (anti-collision)')
    fsub_p.add_argument('--encoding')

    a2t_p = sub.add_parser('ass2ttf', help='Compile ASS \\p1 vector drawings into a reusable TrueType font (PhosCity ASS2TTF technique)')
    a2t_p.add_argument('--shapes-json', required=True, help='JSON mapping char -> ASS \\p1 drawing string (or list of {char, drawing})')
    a2t_p.add_argument('--family', required=True, help='Output TrueType font family name')
    a2t_p.add_argument('--output', required=True, help='Output .ttf path')
    a2t_p.add_argument('--upem', type=int, default=1000)
    a2t_p.add_argument('--force', action='store_true', help='Overwrite existing output font')

    st_p = sub.add_parser('style-torture', help='Audit 100%% inline style-independence (static override check + optional hostile-style libass render diff)')
    st_p.add_argument('ass', help='Path to .ass file')
    st_p.add_argument('--actor', action='append', default=[], help='Filter by Actor/Name (repeatable)')
    st_p.add_argument('--style', action='append', default=[], help='Filter by Style (repeatable)')
    st_p.add_argument('--all-dialogue', action='store_true', help='Check all Dialogue events instead of positioned/sign events only')
    st_p.add_argument('--verify-render', action='store_true', help='Also render original vs hostile-style ASS via libass and assert max_pixel_diff == 0')
    st_p.add_argument('--font-dir', action='append', default=[], help='Font directory for --verify-render')
    st_p.add_argument('--size', default='1920x1080', help='Render size WxH for --verify-render')
    st_p.add_argument('--max-samples', type=int, default=4)
    st_p.add_argument('--strict', action='store_true', help='Exit 2 on FAIL')
    st_p.add_argument('--encoding')

    fbf_p = sub.add_parser('fbf-audit', help='Audit FBF centisecond boundaries, midpoint snapping, Actor labels, Aegisub folds, and micro-value tags')
    fbf_p.add_argument('ass', help='Path to .ass file')
    fbf_p.add_argument('--actor', action='append', default=[], help='Filter by Actor/Name (repeatable)')
    fbf_p.add_argument('--style', action='append', default=[], help='Filter by Style (repeatable)')
    fbf_p.add_argument('--fps', type=float, default=None, help='Optional constant FPS for centisecond midpoint boundary check')
    fbf_p.add_argument('--pts-json', default=None, help='Optional frames.json with exact pts_ms/pts_time for VFR-safe midpoint check')
    fbf_p.add_argument('--max-fbf-dur-ms', type=int, default=120)
    fbf_p.add_argument('--strict', action='store_true', help='Exit 2 on FAIL')
    fbf_p.add_argument('--encoding')

    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    _common_mod = None
    try:
        import _common as _common_mod
        agent_io = _common_mod.load_agent_io()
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
    for _sp in sub.choices.values():
        agent_io.add_compact_arg(_sp)
        agent_io.add_schema_arg(_sp)
        if hasattr(agent_io, 'add_filter_args'):
            agent_io.add_filter_args(_sp)

    _at_schemas = {
        'inspect': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py inspect',
            'required_args': ['ass'],
            'optional_flags': ['--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py inspect ep.ass --compact',
        },
        'patch': _PATCH_PLAN_SCHEMA,
        'compare': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py compare',
            'required_args': ['before', 'after'],
            'optional_flags': ['--allowed-fields', '--style-fingerprint', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py compare before.ass after.ass --allowed-fields Effect --compact',
        },
        'lint-tags': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py lint-tags',
            'required_args': ['ass'],
            'optional_flags': ['--max-vel-ratio', '--strict', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py lint-tags ep.ass --strict --compact',
        },
        'timing-qc': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py timing-qc',
            'required_args': ['ass'],
            'optional_flags': ['--styles', '--cuts-ms', '--bleed-scene-cuts', '--max-cps', '--min-duration-ms', '--min-gap-ms', '--cut-bleed-ms', '--include-non-dialogue', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py timing-qc ep.ass --styles Default --compact',
        },
        'font-audit': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py font-audit',
            'required_args': ['ass'],
            'optional_flags': ['--font-dir', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py font-audit ep.ass --font-dir Fonts/ --compact',
        },
        'series-audit': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py series-audit',
            'required_args': ['ass_files'],
            'optional_flags': ['--fail-on-style-conflict', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py series-audit ep01.ass ep02.ass --compact',
        },
        'sync-fbf': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py sync-fbf',
            'required_args': ['ass', '--offset-frames', '--output'],
            'optional_flags': ['--fps', '--rounding', '--style', '--encoding', '--force', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py sync-fbf in.ass --offset-frames 24 --output out.ass --compact',
        },
        'font-subset': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py font-subset',
            'required_args': ['ass', '--font-dir', '--out-dir'],
            'optional_flags': ['--rename-prefix', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py font-subset ep.ass --font-dir Fonts/ --out-dir subset/ --compact',
        },
        'ass2ttf': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py ass2ttf',
            'required_args': ['--shapes-json', '--family', '--output'],
            'optional_flags': ['--upem', '--force', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py ass2ttf --shapes-json shapes.json --family SignShapes --output shapes.ttf --compact',
        },
        'style-torture': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py style-torture',
            'required_args': ['ass'],
            'optional_flags': ['--actor', '--style', '--all-dialogue', '--verify-render', '--font-dir', '--size', '--max-samples', '--strict', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py style-torture sign.ass --verify-render --strict --compact',
        },
        'fbf-audit': {
            'schema': 'ass-studio.cli-schema.v1',
            'command': 'ass_tools.py fbf-audit',
            'required_args': ['ass'],
            'optional_flags': ['--actor', '--style', '--fps', '--pts-json', '--max-fbf-dur-ms', '--strict', '--encoding', '--compact'],
            'minimal_example': 'python3 scripts/ass_tools.py fbf-audit sign.ass --fps 23.976 --strict --compact',
        },
    }
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv and '--schema' in raw_argv and set(raw_argv).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(
            {
                'schema': 'ass-studio.cli-schema.v1',
                'command': 'ass_tools.py',
                'subcommands': list(_at_schemas.keys()),
                'minimal_example': 'python3 scripts/ass_tools.py inspect ep.ass --compact',
            },
            compact=('--compact' in raw_argv),
        )
    if raw_argv and raw_argv[0] in _at_schemas and '--schema' in raw_argv[1:] and set(raw_argv[1:]).issubset({'--schema', '--compact'}):
        return agent_io.emit_schema(_at_schemas[raw_argv[0]], compact=('--compact' in raw_argv[1:]))

    args = p.parse_args(argv)
    if getattr(args, 'schema', False) and args.command in _at_schemas:
        return agent_io.emit_schema(_at_schemas[args.command], compact=args.compact)
    try:
        if args.command == 'inspect':
            result = Document.read(args.ass, args.encoding).inventory()
        elif args.command == 'patch':
            if not args.ass or not args.plan or not args.output:
                return agent_io.emit_error(
                    'missing_required_arguments',
                    'patch requires <ass>, <plan>, and --output <candidate.ass>',
                    field_path='$',
                    hint='Pass `<ass> <plan> --output <candidate.ass>` or run with --schema.',
                    schema_cmd='python3 scripts/ass_tools.py patch --schema',
                )
            result = patch(args.ass, args.plan, args.output, args.encoding, args.force)
        elif args.command == 'compare':
            allowed_norm = None
            if args.allowed_fields:
                allowed_norm = [
                    tok.strip()
                    for raw in args.allowed_fields
                    for tok in str(raw).split(',')
                    if tok.strip()
                ]
            result = compare(
                Document.read(args.before, args.encoding),
                Document.read(args.after, args.encoding),
                allowed_norm,
                style_fingerprint=args.style_fingerprint,
            )
        elif args.command == 'lint-tags':
            result = lint_document_tags(
                Document.read(args.ass, args.encoding),
                max_vel_ratio=args.max_vel_ratio,
            )
            if getattr(args, 'only_suspects', False):
                result = {
                    'schema': result.get('schema'),
                    'sha256': result.get('sha256'),
                    'events_with_issues_count': result.get('events_with_issues_count', 0),
                    'document_issues_count': result.get('document_issues_count', 0),
                    'document_issues': result.get('document_issues', []),
                    'findings': result.get('findings', []),
                }
        elif args.command == 'timing-qc':
            if _common_mod is not None:
                cuts = _common_mod.load_cuts_ms(getattr(args, 'bleed_scene_cuts', None), args.cuts_ms)
            else:
                cuts = list(args.cuts_ms or [])
                if getattr(args, 'bleed_scene_cuts', None):
                    sc_data = json.loads(Path(args.bleed_scene_cuts).read_text(encoding='utf-8'))
                    cuts.extend(sc_data if isinstance(sc_data, list) else sc_data.get('cuts_ms', []))
            result = audit_timing(
                Document.read(args.ass, args.encoding), styles=args.styles, cuts_ms=cuts,
                max_cps=args.max_cps, min_duration_ms=args.min_duration_ms,
                min_gap_ms=args.min_gap_ms, cut_bleed_ms=args.cut_bleed_ms,
                include_non_dialogue=args.include_non_dialogue,
            )
        elif args.command == 'font-audit':
            result = audit_fonts(
                Document.read(args.ass, args.encoding),
                font_dirs=args.font_dir,
                check_vietnamese=bool(getattr(args, 'check_vietnamese', True)),
            )
            if getattr(args, 'only_suspects', False):
                result = {
                    'schema': result.get('schema'),
                    'sha256': result.get('sha256'),
                    'suspect_items': result.get('suspect_items', []),
                }
        elif args.command == 'series-audit':
            result = audit_series(
                args.ass_files,
                encoding=args.encoding,
                only_suspects=bool(getattr(args, 'only_suspects', False)),
            )
        elif args.command == 'sync-fbf':
            result = sync_fbf_document(
                Document.read(args.ass, args.encoding),
                offset_frames=args.offset_frames,
                fps=args.fps,
                target_style=args.style,
                output_path=args.output,
                rounding=args.rounding,
                force=bool(args.force),
                source_path=args.ass,
            )
        elif args.command == 'font-subset':
            import font_pack
            result = font_pack.subset_fonts_for_ass(
                args.ass, font_dirs=args.font_dir, out_dir=args.out_dir,
                rename_prefix=args.rename_prefix, encoding=args.encoding,
            )
        elif args.command == 'ass2ttf':
            import font_pack
            out_ttf_p = Path(args.output).resolve()
            if out_ttf_p.exists() and not args.force:
                raise ValueError(f'Output font already exists: {out_ttf_p} (pass --force to overwrite)')
            raw_shapes = json.loads(Path(args.shapes_json).read_text(encoding='utf-8'))
            result = font_pack.compile_ass_shapes_to_ttf(
                raw_shapes, out_ttf=args.output, family_name=args.family, upem=args.upem,
            )
        elif args.command == 'style-torture':
            result = audit_style_independence(
                Document.read(args.ass, args.encoding),
                actors=args.actor,
                styles=args.style,
                all_dialogue=args.all_dialogue,
                verify_render=args.verify_render,
                font_dirs=args.font_dir,
                size=args.size,
                max_samples=args.max_samples,
            )
        elif args.command == 'fbf-audit':
            result = audit_fbf(
                Document.read(args.ass, args.encoding),
                actors=args.actor,
                styles=args.style,
                fps=args.fps,
                pts_json=args.pts_json,
                max_fbf_dur_ms=args.max_fbf_dur_ms,
            )
        max_it = getattr(args, 'max_items', None)
        emit_kw = {'compact': args.compact}
        if max_it is not None:
            emit_kw['max_items'] = max_it
        agent_io.emit_json(result, **emit_kw)
        if result.get('scope_pass') is False:
            return 2
        if args.command == 'lint-tags' and args.strict:
            non_adv_events = sum(
                1 for entry in result.get('findings', [])
                if any(not iss.get('advisory') for iss in entry.get('issues', []))
            )
            non_adv_docs = sum(
                1 for d in result.get('document_issues', [])
                if not d.get('advisory')
            )
            if non_adv_events > 0 or non_adv_docs > 0:
                return 2
        if args.command in ('style-torture', 'fbf-audit') and args.strict and result.get('status') == 'FAIL':
            return 2
        if args.command == 'series-audit' and args.fail_on_style_conflict and result.get('style_divergences_across_episodes'):
            return 2
        return 0
    except PatchValidationError as exc:
        return agent_io.emit_error(
            exc.code,
            str(exc),
            field_path=exc.field_path,
            hint=exc.hint,
            schema_cmd='python3 scripts/ass_tools.py patch --schema',
        )
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        return agent_io.emit_error('cli_error', str(exc))


if __name__ == '__main__':
    sys.exit(main())
