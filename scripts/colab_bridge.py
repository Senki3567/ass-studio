#!/usr/bin/env python3
"""Quota-aware Google Colab GPU/CPU Offload Bridge for ASS Studio.

Wraps `google-colab-cli` (`colab`) and optional `rclone` with strict quota protection:
  - Default `--mode ephemeral` uses `colab run` so the VM releases immediately after finishing.
  - Optional `--mode warm --session ass-gpu` reuses a mounted session (`colab exec` + `colab stop`).
  - Supports `--gpu none` CPU fallback and `--dry-run` command planning (zero quota consumed).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import _common
    agent_io = _common.load_agent_io()
except ImportError:
    try:
        import agent_io  # type: ignore[no-redef]
    except ImportError:
        class _AgentIOFallback:
            @staticmethod
            def add_compact_arg(p):
                p.add_argument("--compact", action="store_true", help="Emit compact JSON summary")

            @staticmethod
            def add_schema_arg(p):
                p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

            @staticmethod
            def is_compact(flag=False):
                return bool(flag) or os.environ.get("ASS_STUDIO_COMPACT", "").strip().lower() in ("1", "true", "yes", "on")

            @classmethod
            def emit_json(cls, data, *, compact=False, max_items=12, report_path=None, stream=None):
                out = stream if stream is not None else sys.stdout
                if cls.is_compact(compact):
                    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")), file=out)
                else:
                    print(json.dumps(data, indent=2, ensure_ascii=False), file=out)

            @classmethod
            def emit_schema(cls, schema_dict, *, compact=False, stream=None):
                cls.emit_json(schema_dict, compact=compact, max_items=100, stream=stream)
                return 0

            @staticmethod
            def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
                err = {"code": str(code), "message": str(message)}
                if field_path is not None:
                    err["field_path"] = field_path
                if hint is not None:
                    err["hint"] = hint
                if schema_cmd is not None:
                    err["schema_cmd"] = schema_cmd
                print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
                return int(exit_code)

        agent_io = _AgentIOFallback


DEFAULT_DRIVE_CACHE = os.environ.get("ASS_STUDIO_COLAB_CACHE", "/content/drive/MyDrive/ass_studio_cache/models")
GPU_CHOICES = ("T4", "L4", "G4", "A100", "H100", "none")

WORKER_REGISTRY: dict[str, dict[str, Any]] = {
    "audio": {"rel_path": "colab_workers/audio_align_worker.py", "default_args": [], "sibling_deps": []},
    "mesh-track": {"rel_path": "colab_workers/mesh_track_roto_worker.py", "default_args": ["--task", "mesh-track"], "sibling_deps": []},
    "roto": {
        "rel_path": "colab_workers/mesh_track_roto_worker.py",
        "default_args": ["--task", "roto"],
        "sibling_deps": ["_common.py", "object_clip_perception.py", "object_clip_temporal.py", "depctrl_craft.py"],
    },
    "depth-surface": {"rel_path": "colab_workers/surface_depth_worker.py", "default_args": [], "sibling_deps": []},
    "ocr-sr": {"rel_path": "colab_workers/ocr_sr_sign_scan_worker.py", "default_args": ["--task", "ocr-sr"], "sibling_deps": []},
    "sign-scan": {"rel_path": "colab_workers/ocr_sr_sign_scan_worker.py", "default_args": ["--task", "sign-scan"], "sibling_deps": []},
    "curved-text": {"rel_path": "colab_workers/ocr_sr_sign_scan_worker.py", "default_args": ["--task", "curved-text"], "sibling_deps": []},
    "param-opt": {
        "rel_path": "colab_workers/param_opt_worker.py",
        "default_args": [],
        "sibling_deps": ["_common.py", "libass_render.py", "visual_evidence.py", "ass_tools.py", "agent_io.py"],
    },
    "embed": {"rel_path": "colab_embed_worker.py", "default_args": [], "sibling_deps": []},
    "font-vlm": {"rel_path": "colab_workers/font_vlm_enrich_worker.py", "default_args": [], "sibling_deps": []},
    "vector": {"rel_path": "colab_vector_worker.py", "default_args": [], "sibling_deps": ["_common.py", "craft_bridge.py", "libass_render.py"]},
    "cleanplate": {"rel_path": "colab_workers/cleanplate_mask_worker.py", "default_args": [], "sibling_deps": ["_common.py", "agent_io.py"]},
}

BRIDGE_SCHEMAS: dict[str, dict[str, Any]] = {
    "status": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "colab_bridge.py status",
        "minimal_example": "python3 scripts/colab_bridge.py status --compact",
    },
    "start": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "colab_bridge.py start",
        "optional_flags": ["--session", "--gpu", "--drive-cache", "--no-drivemount", "--dry-run", "--compact"],
        "minimal_example": "python3 scripts/colab_bridge.py start --session ass-gpu --gpu T4 --dry-run --compact",
    },
    "stop": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "colab_bridge.py stop",
        "optional_flags": ["--session", "--dry-run", "--compact"],
        "minimal_example": "python3 scripts/colab_bridge.py stop --session ass-gpu --dry-run --compact",
    },
    "run": {
        "schema": "ass-studio.cli-schema.v1",
        "command": "colab_bridge.py run",
        "workers": sorted(WORKER_REGISTRY.keys()),
        "optional_flags": ["--mode", "--gpu", "--session", "--drive-cache", "--upload", "--download", "--dry-run", "--compact"],
        "minimal_example": "python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run -- --frames-dir frames/ --roi 10,10,100,50 --out-dir mesh_out/",
        "examples": {
            "embed": "python3 scripts/colab_bridge.py run embed --mode ephemeral --gpu T4 --dry-run -- specimens.zip embeddings.npz",
            "font-vlm": "python3 scripts/colab_bridge.py run font-vlm --mode ephemeral --gpu L4 --dry-run -- vlm_sheets.zip vlm_enrichment.jsonl --backend transformers --model Qwen/Qwen3-VL-8B-Instruct --resume",
        },
    },
}


def _find_bin(name: str) -> str | None:
    return shutil.which(name)


def _run_cmd(cmd: list[str], *, timeout: int = 120) -> dict[str, Any]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    return {
        "cmd": cmd,
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "").strip(),
        "stderr": (proc.stderr or "").strip(),
    }


def cmd_status(*, include_usage: bool = False) -> dict[str, Any]:
    colab_bin = _find_bin("colab")
    rclone_bin = _find_bin("rclone")
    sessions_info: dict[str, Any] = {"available": False, "raw": None}
    usage_info: dict[str, Any] = {"available": False, "raw": None}
    rclone_remotes: list[str] = []

    if colab_bin:
        s_res = _run_cmd([colab_bin, "sessions"], timeout=20)
        sessions_info = {
            "available": s_res["returncode"] == 0,
            "raw": s_res["stdout"] or s_res["stderr"],
        }
        if include_usage:
            u_res = _run_cmd([colab_bin, "usage"], timeout=20)
            usage_info = {
                "available": u_res["returncode"] == 0,
                "raw": u_res["stdout"] or u_res["stderr"],
            }
    if rclone_bin:
        r_res = _run_cmd([rclone_bin, "listremotes"], timeout=15)
        if r_res["returncode"] == 0:
            rclone_remotes = [ln.strip() for ln in r_res["stdout"].splitlines() if ln.strip()]

    return {
        "schema": "ass-studio.colab-status.v1",
        "colab_cli": colab_bin,
        "rclone_cli": rclone_bin,
        "rclone_remotes": rclone_remotes,
        "sessions": sessions_info,
        **({"usage": usage_info} if include_usage else {}),
        "workers": sorted(WORKER_REGISTRY.keys()),
        "quota_policy": "Prefer --mode ephemeral + --gpu T4 (or --gpu none fallback) to release compute units immediately.",
    }


def cmd_start(
    *,
    session: str = "ass-gpu",
    gpu: str = "T4",
    drive_cache: str = DEFAULT_DRIVE_CACHE,
    drivemount: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    colab_bin = _find_bin("colab") or "colab"
    new_cmd = [colab_bin, "new", "-s", session]
    if gpu != "none":
        new_cmd.extend(["--gpu", gpu])
    mount_cmd = [colab_bin, "drivemount", "/content/drive", "-s", session] if drivemount else None
    commands = [new_cmd] + ([mount_cmd] if mount_cmd else [])

    if dry_run:
        return {
            "schema": "ass-studio.colab-start.v1",
            "dry_run": True,
            "session": session,
            "gpu": gpu,
            "drive_cache": drive_cache,
            "commands": commands,
            "reminder": f"Always run `colab_bridge.py stop --session {session}` after finishing to protect Colab compute quota.",
        }

    if not _find_bin("colab"):
        raise ValueError("`colab` CLI not found in PATH (install google-colab-cli)")
    exec_results = []
    for c in commands:
        res = _run_cmd(c, timeout=180)
        exec_results.append(res)
        if res["returncode"] != 0:
            raise ValueError(f"Colab command failed ({' '.join(c)}): {res['stderr'] or res['stdout']}")
    return {
        "schema": "ass-studio.colab-start.v1",
        "dry_run": False,
        "session": session,
        "gpu": gpu,
        "drive_cache": drive_cache,
        "results": exec_results,
        "reminder": f"Session `{session}` is active. Stop with `python3 scripts/colab_bridge.py stop --session {session}` when done.",
    }


def cmd_stop(*, session: str = "ass-gpu", dry_run: bool = False) -> dict[str, Any]:
    colab_bin = _find_bin("colab") or "colab"
    stop_cmd = [colab_bin, "stop", "-s", session]
    if dry_run:
        return {"schema": "ass-studio.colab-stop.v1", "dry_run": True, "session": session, "commands": [stop_cmd]}
    if not _find_bin("colab"):
        raise ValueError("`colab` CLI not found in PATH")
    res = _run_cmd(stop_cmd, timeout=60)
    if res["returncode"] != 0:
        raise ValueError(f"Failed to stop Colab session {session!r}: {res['stderr'] or res['stdout']}")
    return {"schema": "ass-studio.colab-stop.v1", "dry_run": False, "session": session, "result": res}


def build_worker_plan(
    worker: str,
    *,
    mode: str = "ephemeral",
    gpu: str = "T4",
    session: str = "ass-gpu",
    drive_cache: str = DEFAULT_DRIVE_CACHE,
    drivemount: bool = False,
    uploads: list[tuple[str, str]] | None = None,
    downloads: list[tuple[str, str]] | None = None,
    worker_args: list[str] | None = None,
    timeout: int = 0,
) -> dict[str, Any]:
    if worker not in WORKER_REGISTRY:
        raise ValueError(f"Unknown worker {worker!r}; choose one of {sorted(WORKER_REGISTRY)}")
    meta = WORKER_REGISTRY[worker]
    worker_path = (SCRIPTS_DIR / meta["rel_path"]).resolve()
    if not worker_path.is_file():
        raise ValueError(f"Worker script missing: {worker_path}")

    fwd_args = list(meta["default_args"]) + list(worker_args or [])
    if worker in ("audio", "mesh-track", "roto", "depth-surface", "ocr-sr", "sign-scan", "curved-text") and "--cache-dir" not in fwd_args:
        fwd_args.extend(["--cache-dir", drive_cache])

    sibling_uploads = [
        (str((SCRIPTS_DIR / dep).resolve()), f"/content/{dep}")
        for dep in meta.get("sibling_deps", [])
        if (SCRIPTS_DIR / dep).is_file()
    ]
    all_uploads = sibling_uploads + list(uploads or [])
    all_downloads = list(downloads or [])

    colab_bin = _find_bin("colab") or "colab"
    commands: list[list[str]] = []
    cleanup_commands: list[list[str]] = []
    managed_ephemeral = False

    if mode == "ephemeral":
        needs_lifecycle = bool(all_uploads or all_downloads or drivemount)
        if needs_lifecycle:
            managed_ephemeral = True
            ephem_session = f"{session}-ephem"
            new_cmd = [colab_bin, "new", "-s", ephem_session]
            if gpu != "none":
                new_cmd.extend(["--gpu", gpu])
            commands.append(new_cmd)
            if drivemount:
                commands.append([colab_bin, "drivemount", "/content/drive", "-s", ephem_session])
            for loc_p, rem_p in all_uploads:
                commands.append([colab_bin, "upload", "-s", ephem_session, loc_p, rem_p])
            exec_cmd = [colab_bin, "exec", "-s", ephem_session, "-f", str(worker_path), "--timeout", str(timeout)]
            if fwd_args:
                exec_cmd.extend(["--env", f"ASS_WORKER_ARGS={json.dumps(fwd_args)}"])
            commands.append(exec_cmd)
            for rem_p, loc_p in all_downloads:
                commands.append([colab_bin, "download", "-s", ephem_session, rem_p, loc_p])
            cleanup_commands.append([colab_bin, "stop", "-s", ephem_session])
        else:
            run_cmd = [colab_bin, "run"]
            if gpu != "none":
                run_cmd.extend(["--gpu", gpu])
            run_cmd.extend(["--timeout", str(timeout), str(worker_path), *fwd_args])
            commands.append(run_cmd)
    elif mode == "warm":
        for loc_p, rem_p in all_uploads:
            commands.append([colab_bin, "upload", "-s", session, loc_p, rem_p])
        exec_cmd = [colab_bin, "exec", "-s", session, "-f", str(worker_path), "--timeout", str(timeout)]
        if fwd_args:
            exec_cmd.extend(["--env", f"ASS_WORKER_ARGS={json.dumps(fwd_args)}"])
        commands.append(exec_cmd)
        for rem_p, loc_p in all_downloads:
            commands.append([colab_bin, "download", "-s", session, rem_p, loc_p])
    else:
        raise ValueError(f"Unsupported mode {mode!r}; expected 'ephemeral' or 'warm'")

    return {
        "schema": "ass-studio.colab-run-plan.v1",
        "worker": worker,
        "worker_script": str(worker_path),
        "mode": mode,
        "managed_ephemeral": managed_ephemeral,
        "gpu": gpu,
        "session": (f"{session}-ephem" if managed_ephemeral else (session if mode == "warm" else None)),
        "drive_cache": drive_cache,
        "sibling_uploads": [loc for loc, _ in sibling_uploads],
        "forwarded_args": fwd_args,
        "commands": commands,
        "cleanup_commands": cleanup_commands,
    }


def cmd_run(
    worker: str,
    *,
    mode: str = "ephemeral",
    gpu: str = "T4",
    session: str = "ass-gpu",
    drive_cache: str = DEFAULT_DRIVE_CACHE,
    drivemount: bool = False,
    uploads: list[tuple[str, str]] | None = None,
    downloads: list[tuple[str, str]] | None = None,
    worker_args: list[str] | None = None,
    timeout: int = 0,
    dry_run: bool = False,
) -> dict[str, Any]:
    plan = build_worker_plan(
        worker,
        mode=mode,
        gpu=gpu,
        session=session,
        drive_cache=drive_cache,
        drivemount=drivemount,
        uploads=uploads,
        downloads=downloads,
        worker_args=worker_args,
        timeout=timeout,
    )
    if dry_run:
        plan["dry_run"] = True
        return plan
    if not _find_bin("colab"):
        raise ValueError("`colab` CLI not found in PATH (install google-colab-cli)")
    results = []
    cleanup_results = []
    session_started = False
    try:
        for idx, c in enumerate(plan["commands"]):
            res = _run_cmd(c, timeout=max(60, timeout) if timeout else 3600)
            results.append(res)
            if idx == 0 and plan.get("managed_ephemeral") and res["returncode"] == 0:
                session_started = True
            if res["returncode"] != 0:
                raise ValueError(f"Colab step failed ({' '.join(c)}): {res['stderr'] or res['stdout']}")
    finally:
        if session_started and plan.get("cleanup_commands"):
            for cc in plan["cleanup_commands"]:
                cleanup_results.append(_run_cmd(cc, timeout=60))
    plan["dry_run"] = False
    plan["results"] = results
    if cleanup_results:
        plan["cleanup_results"] = cleanup_results
    return plan


def _parse_pairs(items: list[str] | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in items or []:
        if ":" not in item:
            raise ValueError(f"Expected SRC:DST pair, got {item!r}")
        a, b = item.split(":", 1)
        out.append((a, b))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_st = sub.add_parser("status", help="Inspect colab CLI, rclone remotes, active sessions, and worker catalog")
    p_st.add_argument("--usage", action="store_true", help="Also query `colab usage` compute-unit balance")

    p_start = sub.add_parser("start", help="Start a named warm Colab session and optionally mount Drive cache")
    p_start.add_argument("--session", default="ass-gpu")
    p_start.add_argument("--gpu", choices=GPU_CHOICES, default="T4")
    p_start.add_argument("--drive-cache", default=DEFAULT_DRIVE_CACHE)
    p_start.add_argument("--no-drivemount", action="store_true")
    p_start.add_argument("--dry-run", action="store_true")

    p_stop = sub.add_parser("stop", help="Stop a named warm Colab session to preserve quota")
    p_stop.add_argument("--session", default="ass-gpu")
    p_stop.add_argument("--dry-run", action="store_true")

    p_run = sub.add_parser("run", help="Run a worker in ephemeral (auto-stop) or warm Colab mode")
    p_run.add_argument("worker", nargs="?", choices=sorted(WORKER_REGISTRY.keys()), help="Worker name")
    p_run.add_argument("--mode", choices=("ephemeral", "warm"), default="ephemeral", help="ephemeral auto-releases VM (default); warm reuses --session")
    p_run.add_argument("--gpu", choices=GPU_CHOICES, default="T4", help="GPU tier or 'none' for CPU runtime fallback")
    p_run.add_argument("--session", default="ass-gpu", help="Session name when --mode warm")
    p_run.add_argument("--drive-cache", default=DEFAULT_DRIVE_CACHE)
    p_run.add_argument("--drivemount", action="store_true", help="Mount Google Drive in ephemeral managed session")
    p_run.add_argument("--upload", action="append", default=[], metavar="LOCAL:REMOTE", help="Upload file pair before exec")
    p_run.add_argument("--download", action="append", default=[], metavar="REMOTE:LOCAL", help="Download file pair after exec")
    p_run.add_argument("--timeout", type=int, default=0, help="Colab CLI timeout seconds (0 = unlimited)")
    p_run.add_argument("--dry-run", action="store_true")

    for _sp in sub.choices.values():
        agent_io.add_compact_arg(_sp)
        agent_io.add_schema_arg(_sp)

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and "--schema" in raw_argv and set(raw_argv).issubset({"--schema", "--compact"}):
        return agent_io.emit_schema(
            {
                "schema": "ass-studio.cli-schema.v1",
                "command": "colab_bridge.py",
                "subcommands": list(sub.choices.keys()),
                "workers": sorted(WORKER_REGISTRY.keys()),
                "minimal_example": "python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run --compact",
            },
            compact=("--compact" in raw_argv),
        )

    if "--" in raw_argv:
        sep_idx = raw_argv.index("--")
        bridge_argv = raw_argv[:sep_idx]
        explicit_fwd = raw_argv[sep_idx + 1:]
    else:
        bridge_argv = raw_argv
        explicit_fwd = []

    args, unknown_fwd = parser.parse_known_args(bridge_argv)
    if args.command != "run" and unknown_fwd:
        parser.error(f"unrecognized arguments: {' '.join(unknown_fwd)}")
    if getattr(args, "schema", False):
        return agent_io.emit_schema(BRIDGE_SCHEMAS[args.command], compact=args.compact)

    try:
        if args.command == "status":
            res = cmd_status(include_usage=args.usage)
        elif args.command == "start":
            res = cmd_start(
                session=args.session,
                gpu=args.gpu,
                drive_cache=args.drive_cache,
                drivemount=not args.no_drivemount,
                dry_run=args.dry_run,
            )
        elif args.command == "stop":
            res = cmd_stop(session=args.session, dry_run=args.dry_run)
        else:
            if not args.worker:
                return agent_io.emit_error(
                    "missing_worker",
                    "run requires a <worker> name",
                    field_path="$.worker",
                    hint=f"Choose from {sorted(WORKER_REGISTRY.keys())}",
                    schema_cmd="python3 scripts/colab_bridge.py run --schema",
                )
            fwd = list(unknown_fwd) + list(explicit_fwd)
            res = cmd_run(
                args.worker,
                mode=args.mode,
                gpu=args.gpu,
                session=args.session,
                drive_cache=args.drive_cache,
                drivemount=args.drivemount,
                uploads=_parse_pairs(args.upload),
                downloads=_parse_pairs(args.download),
                worker_args=fwd,
                timeout=args.timeout,
                dry_run=args.dry_run,
            )
        agent_io.emit_json(res, compact=args.compact)
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return agent_io.emit_error("colab_bridge_error", str(exc))


if __name__ == "__main__":
    sys.exit(main())
