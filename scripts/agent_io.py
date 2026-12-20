#!/usr/bin/env python3
"""Shared compact-output helper for agent-friendly CLI invocations across ass-studio.

Zero external dependencies. Preserves 100% backward compatibility when --compact is
not passed and ASS_STUDIO_COMPACT is unset.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

ENV_VAR = "ASS_STUDIO_COMPACT"

_COMPACT_DROP_KEYS = frozenset({
    "method",
    "limits",
    "usage_notes",
    "description_verbose",
    "coordinate_space",
})

_COMPACT_LIST_KEYS = frozenset({
    "samples",
    "frames",
    "issues",
    "lines",
    "events",
    "findings",
    "findings_by_line",
    "details",
    "cuts",
    "cuts_ms",
    "missing",
    "warnings",
    "fonts",
    "styles",
    "overflows",
    "episodes",
    "changed_events",
    "suspect_items",
    "outliers",
})


def is_compact(flag: bool = False) -> bool:
    """Return True if explicit --compact flag or ASS_STUDIO_COMPACT env var is enabled."""
    if flag:
        return True
    raw = os.environ.get(ENV_VAR, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def add_compact_arg(parser) -> None:
    """Attach --compact flag to an argparse ArgumentParser or subparser."""
    parser.add_argument(
        "--compact",
        action="store_true",
        default=False,
        help="Emit compact 1-line JSON summary (truncates large lists; or set ASS_STUDIO_COMPACT=1)",
    )


def add_schema_arg(parser) -> None:
    """Attach --schema flag to an argparse ArgumentParser or subparser."""
    parser.add_argument(
        "--schema",
        action="store_true",
        default=False,
        help="Print machine-readable JSON Schema + minimal example for this command and exit 0",
    )


def add_filter_args(parser) -> None:
    """Attach --only-suspects and --max-items flags to an argparse parser."""
    existing = {opt for act in parser._actions for opt in act.option_strings}
    if "--only-suspects" not in existing:
        parser.add_argument(
            "--only-suspects",
            action="store_true",
            default=False,
            help="Return only flagged suspect_items / warnings (token-saving Hybrid 85/15 mode)",
        )
    if "--max-items" not in existing:
        parser.add_argument(
            "--max-items",
            type=int,
            default=None,
            help="Maximum number of items to include in compact or filtered output",
        )


def compact_payload(
    data: Any,
    max_items: int = 12,
    drop_keys: frozenset[str] | set[str] | None = None,
) -> Any:
    """Return a token-lean copy of a JSON-serializable payload without breaking list types."""
    drops = _COMPACT_DROP_KEYS if drop_keys is None else frozenset(drop_keys)
    limit = max(1, int(max_items))
    nested_truncations: list[dict[str, Any]] = []

    def _shrink(obj: Any, depth: int, path: str) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k in drops:
                    continue
                child_path = f"{path}.{k}"
                if isinstance(v, list) and (k in _COMPACT_LIST_KEYS or len(v) > limit):
                    if len(v) > limit:
                        out[k] = [_shrink(item, depth + 1, f"{child_path}[{idx}]") for idx, item in enumerate(v[:limit])]
                        out[f"{k}_total"] = len(v)
                        out[f"{k}_truncated"] = len(v) - limit
                    else:
                        out[k] = [_shrink(item, depth + 1, f"{child_path}[{idx}]") for idx, item in enumerate(v)]
                elif isinstance(v, dict) and k in _COMPACT_LIST_KEYS and len(v) > limit:
                    keys = list(v.keys())[:limit]
                    out[k] = {sk: _shrink(v[sk], depth + 1, f"{child_path}.{sk}") for sk in keys}
                    out[f"{k}_total"] = len(v)
                    out[f"{k}_truncated"] = len(v) - limit
                else:
                    out[k] = _shrink(v, depth + 1, child_path)
            return out
        if isinstance(obj, list):
            if len(obj) > limit and depth > 0:
                nested_truncations.append({
                    "path": path,
                    "total": len(obj),
                    "truncated": len(obj) - limit,
                })
                return [_shrink(item, depth + 1, f"{path}[{idx}]") for idx, item in enumerate(obj[:limit])]
            return [_shrink(item, depth + 1, f"{path}[{idx}]") for idx, item in enumerate(obj)]
        return obj

    result = _shrink(data, 0, "$")
    if nested_truncations and isinstance(result, dict):
        result["_nested_truncations"] = nested_truncations
    return result


def dump_json(
    data: Any,
    *,
    compact: bool = False,
    max_items: int = 12,
    report_path: str | Path | None = None,
    allow_nan: bool = False,
) -> str:
    """Serialize payload as standard indented JSON or compact 1-line JSON for agents."""
    use_compact = is_compact(compact)
    payload = compact_payload(data, max_items=max_items) if use_compact else data
    if use_compact and report_path is not None and isinstance(payload, dict):
        payload = dict(payload)
        payload["full_report"] = str(Path(report_path).resolve())
    if use_compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=allow_nan)
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=allow_nan)


def emit_json(
    data: Any,
    *,
    compact: bool = False,
    max_items: int = 12,
    report_path: str | Path | None = None,
    allow_nan: bool = False,
    stream=None,
) -> str:
    """Print serialized JSON to stdout (or given stream) and return the emitted string."""
    text = dump_json(
        data,
        compact=compact,
        max_items=max_items,
        report_path=report_path,
        allow_nan=allow_nan,
    )
    print(text, file=stream or sys.stdout)
    return text


def emit_schema(
    schema_dict: dict[str, Any],
    *,
    compact: bool = False,
    stream=None,
) -> int:
    """Print JSON Schema payload for self-describing CLI discovery and return exit code 0."""
    emit_json(schema_dict, compact=compact, max_items=100, stream=stream)
    return 0


def emit_error(
    code: str,
    message: str,
    *,
    field_path: str | None = None,
    hint: str | None = None,
    schema_cmd: str | None = None,
    exit_code: int = 2,
    stream=None,
) -> int:
    """Emit structured self-healing 1-line JSON error on stderr and return exit_code."""
    err: dict[str, Any] = {
        "code": str(code),
        "message": str(message),
    }
    if field_path is not None:
        err["field_path"] = field_path
    if hint is not None:
        err["hint"] = hint
    if schema_cmd is not None:
        err["schema_cmd"] = schema_cmd
    payload = {"ok": False, "error": err}
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
    return int(exit_code)


def parse_roi_xywh(val: Any) -> tuple[float, float, float, float]:
    """Parse canonical `--roi x,y,w,h` (or 4-element sequence) into finite positive `(x, y, w, h)`."""
    import math as _math
    if isinstance(val, (list, tuple)):
        parts = [float(v) for v in val]
    else:
        try:
            parts = [float(t.strip()) for t in str(val).split(",") if t.strip() != ""]
        except ValueError as exc:
            raise ValueError(f"Invalid --roi {val!r}; expected x,y,w,h") from exc
    if len(parts) != 4:
        raise ValueError(f"Invalid --roi {val!r}; expected x,y,w,h")
    if not all(_math.isfinite(p) for p in parts):
        raise ValueError(f"ROI values must be finite: {val!r}")
    x, y, w, h = parts
    if w <= 0 or h <= 0:
        raise ValueError(f"ROI width and height must be positive, got {w}x{h}")
    return (x, y, w, h)


def parse_points_list(val: str | None) -> list[tuple[float, float]]:
    """Parse canonical `--points "x1,y1;x2,y2"` string into a list of `(x, y)` floats."""
    import math as _math
    if not val:
        return []
    pts: list[tuple[float, float]] = []
    for chunk in str(val).split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            xy = [float(v.strip()) for v in chunk.split(",")]
        except ValueError as exc:
            raise ValueError(f"Invalid point {chunk!r}; expected x,y") from exc
        if len(xy) != 2 or not all(_math.isfinite(v) for v in xy):
            raise ValueError(f"Invalid point {chunk!r}; expected finite x,y")
        pts.append((xy[0], xy[1]))
    return pts


def parse_play_res(val: str | tuple[int, int] | list[int]) -> tuple[int, int]:
    """Parse canonical `--play-res WxH` (e.g. `1920x1080`) into positive `(w, h)`."""
    if isinstance(val, (tuple, list)) and len(val) == 2:
        w, h = int(val[0]), int(val[1])
    else:
        s = str(val).strip().lower().replace(",", "x")
        parts = s.split("x")
        if len(parts) != 2:
            raise ValueError(f"Invalid --play-res {val!r}; expected WxH (e.g. 1920x1080)")
        w, h = int(parts[0].strip()), int(parts[1].strip())
    if w <= 0 or h <= 0:
        raise ValueError(f"--play-res must be positive, got {w}x{h}")
    return (w, h)


def natural_sort_key(path: Path | str) -> list[Any]:
    """Natural sort key for image frame filenames (e.g. frame_2.png before frame_10.png)."""
    import re as _re
    stem = Path(path).stem
    return [int(tok) if tok.isdigit() else tok.lower() for tok in _re.split(r"(\d+)", stem)]


def normalize_frame_indices_0based(paths: list[Path]) -> tuple[list[Path], list[int], bool]:
    """Natural-sort frame image paths and derive canonical 0-based frame indices.

    Prevents the off-by-1 bug when frames were extracted by plain ffmpeg as
    1-based `frame_0001.png .. frame_000N.png` without a `frames.json` manifest:
    - If extracted trailing numbers are strictly contiguous `1..N`, rebases to `0..N-1`
      and sets `rebased_from_1based=True`.
    - If numbers start at 0 or are sparse/native (e.g. `frame_0039.png..frame_0128.png`
      or `frame_0000.png..`), preserves them directly.
    - If non-numeric or duplicate numbers appear, assigns `0..N-1`.
    """
    import re as _re
    ordered = sorted(paths, key=natural_sort_key)
    extracted: list[int | None] = []
    for p in ordered:
        nums = _re.findall(r"\d+", p.stem)
        extracted.append(int(nums[-1]) if nums else None)
    if all(v is not None for v in extracted) and len(set(extracted)) == len(extracted):
        raw_nums = [int(v) for v in extracted if v is not None]
        if raw_nums == list(range(1, len(ordered) + 1)):
            return ordered, list(range(len(ordered))), True
        pairs = sorted(zip(raw_nums, ordered), key=lambda t: t[0])
        return [p for _, p in pairs], [idx for idx, _ in pairs], False
    return ordered, list(range(len(ordered))), False


def add_agent_flags(parser, *, recursive: bool = True) -> None:
    """Attach --schema and --compact to an argparse parser (and optionally all subparsers)."""
    import argparse as _argparse

    def _attach(p) -> None:
        existing = {opt for act in p._actions for opt in act.option_strings}
        if "--schema" not in existing:
            add_schema_arg(p)
        if "--compact" not in existing:
            add_compact_arg(p)
        if recursive:
            for act in p._actions:
                if isinstance(act, _argparse._SubParsersAction):
                    for sp in act.choices.values():
                        _attach(sp)

    _attach(parser)


def build_argparse_schema(
    script_name: str,
    parser,
    *,
    subcommand: str | None = None,
    examples: dict[str | None, str] | None = None,
) -> dict[str, Any]:
    """Introspect an argparse parser (or subparser) into ass-studio.cli-schema.v1."""
    import argparse as _argparse

    sub_action = next((a for a in parser._actions if isinstance(a, _argparse._SubParsersAction)), None)
    target = sub_action.choices[subcommand] if (subcommand and sub_action) else parser
    required_args: list[str] = []
    optional_flags: list[str] = []
    for act in target._actions:
        if isinstance(act, _argparse._SubParsersAction) or act.dest == "help":
            continue
        if act.option_strings:
            flag = next((o for o in act.option_strings if o.startswith("--")), act.option_strings[-1])
            if act.required:
                required_args.append(flag)
            else:
                optional_flags.append(flag)
        else:
            if act.nargs in ("?", "*"):
                optional_flags.append(act.dest)
            else:
                required_args.append(act.dest)

    cmd_label = f"{script_name} {subcommand}".strip() if subcommand else script_name
    payload: dict[str, Any] = {
        "schema": "ass-studio.cli-schema.v1",
        "command": cmd_label,
        "required_args": required_args,
        "optional_flags": optional_flags,
    }
    if not subcommand and sub_action is not None:
        payload["subcommands"] = list(sub_action.choices.keys())
    ex_map = examples or {}
    ex = ex_map.get(subcommand) if subcommand in ex_map else ex_map.get(None)
    if ex:
        payload["minimal_example"] = ex
    else:
        payload["minimal_example"] = f"python3 scripts/{cmd_label} --compact"
    return payload


def maybe_emit_schema(
    argv: list[str] | tuple[str, ...] | None,
    script_name: str,
    parser,
    *,
    examples: dict[str | None, str] | None = None,
) -> int | None:
    """Handle `<script> [subcmd] --schema [--compact]` early, rejecting unknown flags."""
    import argparse as _argparse

    tokens = list(sys.argv[1:] if argv is None else argv)
    if "--schema" not in tokens:
        return None
    sub_action = next((a for a in parser._actions if isinstance(a, _argparse._SubParsersAction)), None)
    subcmd: str | None = None
    rest = list(tokens)
    if sub_action is not None and rest and not rest[0].startswith("-"):
        if rest[0] in sub_action.choices:
            subcmd = rest.pop(0)
    unknown = [t for t in rest if t not in ("--schema", "--compact")]
    if unknown:
        print(f"error: unrecognized arguments with --schema: {' '.join(unknown)}", file=sys.stderr)
        return 2
    schema_dict = build_argparse_schema(script_name, parser, subcommand=subcmd, examples=examples)
    return emit_schema(schema_dict, compact=is_compact("--compact" in rest))


def run_with_compact_stdout(fn, *, compact: bool = False, max_items: int = 12):
    """Run a CLI handler; if compact mode is active and stdout is JSON, re-emit 1-line compact JSON."""
    if not is_compact(compact):
        return fn()
    import contextlib as _contextlib
    import io as _io

    buf = _io.StringIO()
    with _contextlib.redirect_stdout(buf):
        rc = fn()
    raw = buf.getvalue()
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            sys.stdout.write(raw)
        else:
            emit_json(parsed, compact=True, max_items=max_items)
    return rc


if __name__ == "__main__":
    print(json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "agent_io.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/studio_pipeline.py --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)
    raise SystemExit(2)


