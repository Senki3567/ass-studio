#!/usr/bin/env python3
"""Optional remote/Colab StarVector image-to-SVG worker protocol for ASS Studio.

Because StarVector (1B/8B VLM for clean semantic SVG logo/emblem vectorization)
requires GPU inference, `ass-studio` keeps it strictly decoupled as an optional
remote/Colab batch worker (matching `scripts/colab_embed_worker.py` conventions):

  1. `prepare` — packages cropped sign/emblem PNGs into a manifest + optional zip
     ready for a remote Colab GPU notebook running `starvector/starvector-1b-im2svg`.
  2. `import-svg` — converts returned `.svg` files into clean ASS `\\p1` drawings
     via `craft_bridge.convert_svg_to_ass()` (using `picosvg` / `svgelements` when installed).
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import urllib.parse
import urllib.request
from typing import Any, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
for _cand_dir in (_SCRIPT_DIR, Path.cwd(), Path("/content")):
    _cand_str = str(_cand_dir)
    if _cand_dir.is_dir() and _cand_str not in sys.path:
        sys.path.insert(0, _cand_str)

import agent_io
from craft_bridge import convert_svg_to_ass

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
MAX_REMOTE_SVG_BYTES = 10 * 1024 * 1024
_BLOCKED_METADATA_HOSTS = {
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
}


def _check_ip_allowed(ip_str: str) -> None:
    ip = ipaddress.ip_address(ip_str)
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise ValueError(f"Refusing to connect to link-local or reserved address: {ip_str}")


def _validate_endpoint_url(endpoint_url: str) -> str:
    parsed = urllib.parse.urlparse(str(endpoint_url).strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported endpoint URL scheme {parsed.scheme!r}; only http and https are allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Endpoint URL must include a valid hostname")
    if host in _BLOCKED_METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        raise ValueError(f"Refusing to connect to cloud metadata host: {host}")
    try:
        _check_ip_allowed(host)
    except ValueError as exc:
        # Either an invalid IP literal (normal DNS hostname) or a blocked IP literal
        if "Refusing to connect" in str(exc):
            raise
        try:
            for info in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM):
                sockaddr = info[4]
                if sockaddr:
                    _check_ip_allowed(sockaddr[0])
        except socket.gaierror:
            pass
    return parsed.geturl()


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_endpoint_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def prepare_batch_manifest(input_dir: str | Path, output_manifest: str | Path | None = None) -> dict[str, Any]:
    """Scan a directory of cropped sign/emblem PNGs and emit a StarVector batch manifest."""
    src = Path(input_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Input directory not found: {src}")
    images = sorted(p for p in src.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
    items = [
        {
            "id": p.stem,
            "image_path": str(p),
            "filename": p.name,
            "expected_svg": f"{p.stem}.svg",
        }
        for p in images
    ]
    manifest = {
        "schema": "ass-studio.starvector-batch.v1",
        "model_recommendation": "starvector/starvector-1b-im2svg",
        "input_dir": str(src),
        "count": len(items),
        "items": items,
    }
    if output_manifest:
        out_p = Path(output_manifest).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def call_remote_endpoint(
    image_path: str | Path,
    endpoint_url: str,
    timeout_s: float = 120.0,
    max_bytes: int = MAX_REMOTE_SVG_BYTES,
) -> str:
    """POST a base64-encoded image to a user-hosted Colab/remote StarVector HTTP endpoint."""
    safe_url = _validate_endpoint_url(endpoint_url)
    raw = Path(image_path).read_bytes()
    payload = json.dumps({"image_b64": base64.b64encode(raw).decode("ascii"), "filename": Path(image_path).name}).encode("utf-8")
    req = urllib.request.Request(
        safe_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(_ValidatedRedirectHandler)
    with opener.open(req, timeout=timeout_s) as resp:
        body = resp.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError(f"Remote StarVector response exceeded {max_bytes} bytes limit")
    data = json.loads(body.decode("utf-8"))
    svg = data.get("svg")
    if not svg or "<svg" not in str(svg).lower():
        raise ValueError(f"Remote StarVector endpoint did not return valid SVG: {list(data.keys())}")
    return str(svg)


def import_svg_dir_to_ass(
    svg_dir: str | Path,
    *,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    decimals: int = 1,
    normalize_svg: bool = False,
) -> dict[str, Any]:
    """Convert all `.svg` outputs returned from StarVector/Colab into ASS `\\p1` drawings."""
    src = Path(svg_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"SVG directory not found: {src}")
    svgs = sorted(p for p in src.iterdir() if p.is_file() and p.suffix.lower() == ".svg")
    results: list[dict[str, Any]] = []
    for p in svgs:
        conv = convert_svg_to_ass(
            str(p),
            scale_x=scale_x,
            scale_y=scale_y,
            decimals=decimals,
            normalize_svg=normalize_svg,
        )
        results.append({
            "id": p.stem,
            "svg_path": str(p),
            "parser_used": conv["parser_used"],
            "warnings": conv["warnings"],
            "drawing": conv["drawing"],
            "ass_snippet": f"{{\\an7\\p1}}{conv['drawing']}{{\\p0}}",
        })
    return {
        "schema": "ass-studio.starvector-import.v1",
        "svg_dir": str(src),
        "count": len(results),
        "items": results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_prep = sub.add_parser("prepare", help="Create a batch manifest of cropped sign/emblem PNGs for Colab StarVector")
    p_prep.add_argument("--input-dir", required=True, help="Directory of cropped logo/emblem PNGs")
    p_prep.add_argument("--output", help="Optional output manifest JSON path")

    p_imp = sub.add_parser("import-svg", help="Convert StarVector output .svg directory into ASS \\p1 drawings")
    p_imp.add_argument("--svg-dir", required=True, help="Directory containing returned .svg files")
    p_imp.add_argument("--scale-x", type=float, default=1.0)
    p_imp.add_argument("--scale-y", type=float, default=1.0)
    p_imp.add_argument("--decimals", type=int, default=1)
    p_imp.add_argument("--normalize-svg", action="store_true", help="Normalize strokes via optional picosvg")
    p_imp.add_argument("--output", help="Optional output JSON path")

    p_rem = sub.add_parser("remote", help="Send a single PNG to a user-hosted StarVector endpoint and convert to ASS")
    p_rem.add_argument("image", help="Path to cropped PNG")
    p_rem.add_argument("--endpoint", required=True, help="Remote StarVector HTTP POST URL")
    p_rem.add_argument("--save-svg", help="Optional path to save returned .svg")
    p_rem.add_argument("--normalize-svg", action="store_true")

    agent_io.add_agent_flags(parser)

    if argv is None:
        raw_env = os.environ.get("ASS_WORKER_ARGS", "").strip()
        if raw_env:
            try:
                parsed_env = json.loads(raw_env)
            except json.JSONDecodeError as exc:
                print(f"ERROR: Malformed ASS_WORKER_ARGS JSON: {exc}", file=sys.stderr)
                return 2
            if not isinstance(parsed_env, list):
                print("ERROR: ASS_WORKER_ARGS must be a JSON array of CLI strings", file=sys.stderr)
                return 2
            resolved_argv: Sequence[str] = [str(x) for x in parsed_env]
        else:
            resolved_argv = sys.argv[1:]
    else:
        resolved_argv = argv

    schema_rc = agent_io.maybe_emit_schema(
        list(resolved_argv),
        "colab_vector_worker.py",
        parser,
        examples={
            None: "python3 scripts/colab_vector_worker.py prepare --input-dir crops/ --compact",
            "prepare": "python3 scripts/colab_vector_worker.py prepare --input-dir crops/ --output manifest.json --compact",
            "import-svg": "python3 scripts/colab_vector_worker.py import-svg --svg-dir svgs/ --compact",
            "remote": "python3 scripts/colab_vector_worker.py crop.png --endpoint https://example/im2svg --compact",
        },
    )
    if schema_rc is not None:
        return schema_rc

    args = parser.parse_args(resolved_argv)
    try:
        if args.command == "prepare":
            res = prepare_batch_manifest(args.input_dir, args.output)
            agent_io.emit_json(res, compact=args.compact)
            return 0
        if args.command == "import-svg":
            res = import_svg_dir_to_ass(
                args.svg_dir,
                scale_x=args.scale_x,
                scale_y=args.scale_y,
                decimals=args.decimals,
                normalize_svg=args.normalize_svg,
            )
            if args.output:
                Path(args.output).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            agent_io.emit_json(res, compact=args.compact)
            return 0
        svg_text = call_remote_endpoint(args.image, args.endpoint)
        if args.save_svg:
            Path(args.save_svg).write_text(svg_text, encoding="utf-8")
        conv = convert_svg_to_ass(svg_text, normalize_svg=args.normalize_svg)
        agent_io.emit_json(conv, compact=args.compact)
        return 0
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
