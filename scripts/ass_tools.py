#!/usr/bin/env python3
"""Loss-preserving ASS inventory, guarded event-field patching and comparison."""
import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys

STANDARD = ('Layer Start End Style Name MarginL MarginR MarginV Effect Text '
            'Fontname Fontsize PrimaryColour SecondaryColour OutlineColour BackColour '
            'Bold Italic Underline StrikeOut ScaleX ScaleY Spacing Angle BorderStyle '
            'Outline Shadow Alignment Encoding').split()
NAMES = {x.casefold(): x for x in STANDARD}
NAMES['actor'] = 'Name'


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
        self.sections = []
        self.info = {}
        self.warnings = []
        self.extradata_ids = []
        section, event_format, style_format = '', None, None
        for number, full in enumerate(self.lines, 1):
            body = full[:-len(ending(full))] if ending(full) else full
            stripped = body.strip()
            if stripped.startswith('[') and stripped.endswith(']'):
                section = stripped[1:-1].casefold()
                self.sections.append({'name': stripped, 'line': number})
                event_format, style_format = None, None
                continue
            if section == 'script info' and ':' in body and not stripped.startswith(';'):
                key, val = body.split(':', 1)
                self.info[key.strip()] = val.strip()
            if stripped.startswith('Format:'):
                fmt = tuple(canonical(f) for f in stripped.split(':', 1)[1].split(','))
                if section == 'events':
                    event_format = fmt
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
            elif section == 'aegisub extradata' and stripped.startswith('Data:'):
                ident = stripped.split(':', 1)[1].split(',', 1)[0].strip()
                if ident.isdigit():
                    self.extradata_ids.append(int(ident))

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


def compare(before, after, allowed_fields=None):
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
    return {'before_sha256': before.sha256, 'after_sha256': after.sha256,
            'identical_bytes': before.raw == after.raw, 'event_changes': changes,
            'structural_changes': structural, 'unauthorized_field_changes': violations,
            'scope_pass': None if allowed is None else not structural and not violations}


def patch(source, plan_path, output, encoding=None, force=False):
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ValueError('Use a distinct candidate output; install it after checking the baseline')
    if output.exists() and not force:
        raise ValueError('Candidate exists; choose another output or use --force intentionally')
    doc = Document.read(source, encoding)
    plan = json.loads(Path(plan_path).read_text(encoding='utf-8-sig'))
    if not isinstance(plan, dict) or not isinstance(plan.get('allowed_fields'), list) or not isinstance(plan.get('edits'), list):
        raise ValueError('Plan must be an object with allowed_fields and edits lists')
    if plan.get('baseline_sha256') != doc.sha256:
        raise ValueError('Baseline SHA256 differs: reread the current ASS and update the plan')
    allowed = {canonical(f) for f in plan.get('allowed_fields', [])}
    if not allowed:
        raise ValueError('Plan must declare allowed_fields')
    lines, touched = doc.lines.copy(), set()
    for edit in plan.get('edits', []):
        if not isinstance(edit, dict):
            raise ValueError('Each edit must be a JSON object')
        number = edit.get('line')
        if type(number) is not int or number not in doc.events or number in touched:
            raise ValueError(f'Invalid, unparsed or repeated event line {number!r}')
        touched.add(number)
        ev = doc.events[number]; old = ev.data()
        if edit.get('kind') != ev.kind:
            raise ValueError(f'Kind differs at line {number}')
        expected = normalized_mapping(edit.get('expect', {}), 'expect')
        required = {'Start', 'End', 'Style', 'Name', 'Text'} & set(ev.fields)
        if not required <= expected.keys():
            raise ValueError(f'expect must include {sorted(required)} at line {number}')
        for field, val in expected.items():
            if field not in old or old[field] != val:
                raise ValueError(f'Expected {field} differs at line {number}')
        updates = normalized_mapping(edit.get('set', {}), 'set')
        if not updates or not set(updates) <= allowed or not set(updates) <= set(ev.fields):
            raise ValueError(f'Unknown, empty or unapproved fields at line {number}')
        new = old.copy()
        for field, val in updates.items():
            if not isinstance(val, str) or '\r' in val or '\n' in val or '\x00' in val:
                raise ValueError(f'Values must be single-line strings at line {number}')
            if field != 'Text' and ',' in val:
                raise ValueError(f'Comma is invalid in {field} at line {number}')
            new[field] = val
        if {'Start', 'End'} & set(updates):
            if timestamp_ms(new['End']) < timestamp_ms(new['Start']):
                raise ValueError(f'End before Start at line {number}')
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


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    inv = sub.add_parser('inspect'); inv.add_argument('ass'); inv.add_argument('--encoding')
    edit = sub.add_parser('patch'); edit.add_argument('ass'); edit.add_argument('plan')
    edit.add_argument('--output', required=True); edit.add_argument('--encoding'); edit.add_argument('--force', action='store_true')
    diff = sub.add_parser('compare'); diff.add_argument('before'); diff.add_argument('after')
    diff.add_argument('--allowed-fields', nargs='+'); diff.add_argument('--encoding')
    args = p.parse_args()
    try:
        if args.command == 'inspect':
            result = Document.read(args.ass, args.encoding).inventory()
        elif args.command == 'patch':
            result = patch(args.ass, args.plan, args.output, args.encoding, args.force)
        else:
            result = compare(Document.read(args.before, args.encoding), Document.read(args.after, args.encoding), args.allowed_fields)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get('scope_pass') is False else 0
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
