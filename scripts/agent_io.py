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


def compact_payload(
    data: Any,
    max_items: int = 12,
    drop_keys: frozenset[str] | set[str] | None = None,
) -> Any:
    """Return a token-lean copy of a JSON-serializable payload without breaking list types."""
    drops = _COMPACT_DROP_KEYS if drop_keys is None else frozenset(drop_keys)
    limit = max(1, int(max_items))

    def _shrink(obj: Any, depth: int) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k in drops:
                    continue
                if isinstance(v, list) and (k in _COMPACT_LIST_KEYS or len(v) > limit):
                    if len(v) > limit:
                        out[k] = [_shrink(item, depth + 1) for item in v[:limit]]
                        out[f"{k}_total"] = len(v)
                        out[f"{k}_truncated"] = len(v) - limit
                    else:
                        out[k] = [_shrink(item, depth + 1) for item in v]
                elif isinstance(v, dict) and k in _COMPACT_LIST_KEYS and len(v) > limit:
                    keys = list(v.keys())[:limit]
                    out[k] = {sk: _shrink(v[sk], depth + 1) for sk in keys}
                    out[f"{k}_total"] = len(v)
                    out[f"{k}_truncated"] = len(v) - limit
                else:
                    out[k] = _shrink(v, depth + 1)
            return out
        if isinstance(obj, list):
            if len(obj) > limit and depth > 0:
                return [_shrink(item, depth + 1) for item in obj[:limit]]
            return [_shrink(item, depth + 1) for item in obj]
        return obj

    return _shrink(data, 0)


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
