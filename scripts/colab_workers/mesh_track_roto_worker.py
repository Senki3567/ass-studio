#!/usr/bin/env python3
"""CoTracker3 Non-Rigid Mesh Tracker + SAM 2.1 Temporal Roto Worker for ASS Studio.

Emits `ass-studio.mesh-track.v1` directly consumable by `motion_studio.py tps-warp`
and `per-char-warp`, plus temporal binary mask PNGs ready for `shape_ops.py mask-to-ass`.
Includes a real CPU OpenCV PyrLK grid fallback for local execution/testing without GPU.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import agent_io
except ImportError:
    class _AgentIOFallback:
        @staticmethod
        def add_compact_arg(p):
            p.add_argument("--compact", action="store_true", help="Emit compact JSON summary")

        @staticmethod
        def add_schema_arg(p):
            p.add_argument("--schema", action="store_true", help="Print JSON Schema + minimal example and exit 0")

        @classmethod
        def emit_json(cls, data, *, compact=False, max_items=12, report_path=None, stream=None):
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":") if compact else None), file=stream or sys.stdout)

        @classmethod
        def emit_schema(cls, schema_dict, *, compact=False, stream=None):
            cls.emit_json(schema_dict, compact=compact, stream=stream)
            return 0

        @staticmethod
        def emit_error(code, message, *, field_path=None, hint=None, schema_cmd=None, exit_code=2, stream=None):
            err = {"code": code, "message": message}
            if field_path is not None:
                err["field_path"] = field_path
            if hint is not None:
                err["hint"] = hint
            if schema_cmd is not None:
                err["schema_cmd"] = schema_cmd
            print(json.dumps({"ok": False, "error": err}, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stderr)
            return exit_code

    agent_io = _AgentIOFallback


MESH_ROTO_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/mesh_track_roto_worker.py",
    "output_schema": "ass-studio.mesh-track.v1",
    "required_args": ["--frames-dir", "--roi", "--out-dir"],
    "optional_flags": ["--task", "--grid", "--ref-frame", "--points", "--box", "--sam-model", "--fps", "--cache-dir", "--device", "--fp16", "--force", "--compact"],
    "minimal_example": {
        "task": "mesh-track",
        "frames_dir": "frames/",
        "roi": "100,80,240,120",
        "grid": "6x6",
        "ref_frame": 0,
        "device": "auto",
        "out_dir": "mesh_out/",
    },
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def _parse_roi(val: str) -> tuple[float, float, float, float]:
    parts = [float(x.strip()) for x in str(val).split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError(f"Invalid ROI {val!r}; expected x,y,w,h with positive w,h")
    return parts[0], parts[1], parts[2], parts[3]


def _parse_grid(val: str) -> tuple[int, int]:
    parts = [int(x.strip()) for x in str(val).lower().split("x")]
    if len(parts) != 2 or parts[0] < 2 or parts[1] < 2:
        raise ValueError(f"Invalid --grid {val!r}; expected NxM with N,M >= 2 (e.g. 6x6)")
    return parts[0], parts[1]


def _load_frame_records(frames_dir: str | Path, fps: float = 24000 / 1001) -> list[dict[str, Any]]:
    p = Path(frames_dir).resolve()
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        out = []
        for idx, rec in enumerate(data.get("frames", [])):
            fp = Path(rec["file"])
            if not fp.is_absolute():
                fp = (p.parent / fp).resolve()
            out.append({
                "frame_index": int(rec.get("frame_index_0based", idx)),
                "time_ms": int(rec.get("pts_ms_rounded", round(idx * 1000.0 / fps))),
                "file": str(fp),
            })
        return out
    if not p.is_dir():
        raise ValueError(f"frames_dir does not exist: {p}")
    files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
    if not files:
        raise ValueError(f"No frame images found in {p}")
    return [
        {"frame_index": i, "time_ms": int(round(i * 1000.0 / fps)), "file": str(f.resolve())}
        for i, f in enumerate(files)
    ]


def _seed_grid_points(roi: tuple[float, float, float, float], nx: int, ny: int) -> list[list[float]]:
    x, y, w, h = roi
    pts: list[list[float]] = []
    for iy in range(ny):
        py = y + (iy + 0.5) * h / ny
        for ix in range(nx):
            px = x + (ix + 0.5) * w / nx
            pts.append([round(px, 3), round(py, 3)])
    return pts


def _track_grid_pyrlk_cpu(records: list[dict[str, Any]], src_points: list[list[float]], ref_idx: int) -> list[dict[str, Any]]:
    """CPU OpenCV forward-backward PyrLK grid tracker emitting mesh_track frames."""
    import cv2  # type: ignore
    import numpy as np

    grays = []
    for rec in records:
        img = cv2.imread(rec["file"], cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise ValueError(f"Failed to read frame image: {rec['file']}")
        grays.append(img)

    n_frames = len(grays)
    n_pts = len(src_points)
    pts_all = np.zeros((n_frames, n_pts, 2), dtype=np.float32)
    vis_all = np.zeros((n_frames, n_pts), dtype=np.float32)

    pts_all[ref_idx] = np.asarray(src_points, dtype=np.float32)
    vis_all[ref_idx] = 1.0

    lk_params = dict(winSize=(21, 21), maxLevel=3, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))

    def _step(i_from: int, i_to: int) -> None:
        p0 = pts_all[i_from].reshape(-1, 1, 2)
        p1, st1, _ = cv2.calcOpticalFlowPyrLK(grays[i_from], grays[i_to], p0, None, **lk_params)
        p0_back, st2, _ = cv2.calcOpticalFlowPyrLK(grays[i_to], grays[i_from], p1, None, **lk_params)
        fb_err = np.linalg.norm(p0.reshape(-1, 2) - p0_back.reshape(-1, 2), axis=1)
        ok = (st1.reshape(-1) == 1) & (st2.reshape(-1) == 1) & (fb_err <= 1.5) & (vis_all[i_from] > 0.5)
        pts_all[i_to] = p1.reshape(-1, 2)
        vis_all[i_to] = ok.astype(np.float32)

    for i in range(ref_idx + 1, n_frames):
        _step(i - 1, i)
    for i in range(ref_idx - 1, -1, -1):
        _step(i + 1, i)

    out_frames: list[dict[str, Any]] = []
    for i, rec in enumerate(records):
        end_ms = int(records[i + 1]["time_ms"]) if i + 1 < n_frames else int(rec["time_ms"] + 42)
        out_frames.append({
            "frame_index": int(rec["frame_index"]),
            "time_ms": int(rec["time_ms"]),
            "end_ms": end_ms,
            "dst_points": [[round(float(x), 3), round(float(y), 3)] for x, y in pts_all[i]],
            "visibility": [int(round(float(v))) for v in vis_all[i]],
        })
    return out_frames


def _track_grid_cotracker3(
    records: list[dict[str, Any]],
    src_points: list[list[float]],
    ref_idx: int,
    *,
    device: str,
    fp16: bool,
    cache_dir: str,
) -> list[dict[str, Any]]:
    """Run CoTracker3 offline point tracking on GPU (T4 FP16 friendly)."""
    import numpy as np
    from PIL import Image
    import torch  # type: ignore

    torch.hub.set_dir(cache_dir)
    arrs = [np.asarray(Image.open(r["file"]).convert("RGB")) for r in records]
    video = torch.from_numpy(np.stack(arrs, axis=0)).permute(0, 3, 1, 2)[None].float().to(device)
    queries = torch.tensor(
        [[[float(ref_idx), float(x), float(y)] for x, y in src_points]],
        dtype=torch.float32,
        device=device,
    )
    model = torch.hub.load("facebookresearch/co-tracker", "cotracker3_offline").to(device)
    model.eval()
    with torch.inference_mode():
        if fp16 and device == "cuda":
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                pred_tracks, pred_vis = model(video, queries=queries)
        else:
            pred_tracks, pred_vis = model(video, queries=queries)
    tracks_np = pred_tracks[0].detach().cpu().numpy()  # (T, N, 2)
    vis_np = pred_vis[0].detach().cpu().numpy()  # (T, N) or (T, N, 1)
    if vis_np.ndim == 3:
        vis_np = vis_np[:, :, 0]
    out_frames: list[dict[str, Any]] = []
    n_frames = len(records)
    for i, rec in enumerate(records):
        end_ms = int(records[i + 1]["time_ms"]) if i + 1 < n_frames else int(rec["time_ms"] + 42)
        out_frames.append({
            "frame_index": int(rec["frame_index"]),
            "time_ms": int(rec["time_ms"]),
            "end_ms": end_ms,
            "dst_points": [[round(float(x), 3), round(float(y), 3)] for x, y in tracks_np[i]],
            "visibility": [1 if float(v) >= 0.5 else 0 for v in vis_np[i]],
        })
    return out_frames


def run_mesh_track_roto(
    *,
    task: str,
    frames_dir: str | Path,
    roi: str,
    out_dir: str | Path,
    grid: str = "6x6",
    ref_frame: int = 0,
    points: str | None = None,
    box: str | None = None,
    sam_model: str = "tiny",
    fps: float = 24000 / 1001,
    cache_dir: str = "/content/drive/MyDrive/ass_studio_cache/models",
    device: str = "auto",
    fp16: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    roi_tuple = _parse_roi(roi)
    nx, ny = _parse_grid(grid)
    records = _load_frame_records(frames_dir, fps=fps)
    if not (0 <= ref_frame < len(records)):
        raise ValueError(f"ref_frame {ref_frame} out of bounds [0..{len(records) - 1}]")
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)

    has_torch = importlib.util.find_spec("torch") is not None
    resolved_dev = device
    if resolved_dev == "auto":
        if has_torch:
            import torch  # type: ignore
            resolved_dev = "cuda" if torch.cuda.is_available() else "cpu"
        else:
            resolved_dev = "cpu"

    report: dict[str, Any] = {
        "schema": "ass-studio.mesh-roto-worker.v1",
        "task": task,
        "device": resolved_dev,
        "frame_count": len(records),
        "roi": list(roi_tuple),
    }

    if task in ("mesh-track", "both"):
        src_pts = _seed_grid_points(roi_tuple, nx, ny)
        cotracker_avail = has_torch and importlib.util.find_spec("cotracker") is not None and resolved_dev == "cuda"
        if cotracker_avail:
            frames_out = _track_grid_cotracker3(records, src_pts, ref_frame, device=resolved_dev, fp16=fp16, cache_dir=cache_dir)
            backend = "cotracker3_fp16" if fp16 else "cotracker3"
        else:
            frames_out = _track_grid_pyrlk_cpu(records, src_pts, ref_frame)
            backend = "cv2_pyrlk_cpu_fallback"

        mesh_doc = {
            "schema": "ass-studio.mesh-track.v1",
            "backend": backend,
            "grid": [nx, ny],
            "roi": list(roi_tuple),
            "ref_frame": ref_frame,
            "src_points": src_pts,
            "frames": frames_out,
        }
        mesh_path = out_p / "mesh_track.json"
        if mesh_path.exists() and not force:
            raise ValueError(f"Output exists: {mesh_path} (pass --force to overwrite)")
        mesh_path.write_text(json.dumps(mesh_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["mesh_track"] = {
            "status": "PASS",
            "backend": backend,
            "points_count": len(src_pts),
            "output": str(mesh_path),
        }

    if task in ("roto", "both"):
        sam2_avail = has_torch and importlib.util.find_spec("sam2") is not None
        if not sam2_avail:
            report["roto"] = {
                "status": "UNKNOWN",
                "reason": f"SAM 2.1 (`sam2`) unavailable in current environment (device={resolved_dev}). Run on Colab T4 or use local scripts/occlusion_clip.py (`isnetis.onnx`).",
                "recommended_sam_variant": f"sam2.1_hiera_{sam_model}",
            }
        else:
            # SAM 2.1 video predictor requires numbered JPEG frames (00000.jpg...) or MP4;
            # stage PNG/manifest frames into a temporary JPEG folder cleanly.
            import tempfile
            import numpy as np
            from PIL import Image
            import torch  # type: ignore
            from sam2.build_sam import build_sam2_video_predictor  # type: ignore

            cfg = "configs/sam2.1/sam2.1_hiera_t.yaml" if sam_model == "tiny" else "configs/sam2.1/sam2.1_hiera_s.yaml"
            ckpt = Path(cache_dir) / (f"sam2.1_hiera_{sam_model}.pt")
            predictor = build_sam2_video_predictor(cfg, str(ckpt), device=resolved_dev)
            with tempfile.TemporaryDirectory(prefix="sam2_jpeg_") as jpeg_td:
                jpeg_dir = Path(jpeg_td)
                for idx_j, rec in enumerate(records):
                    with Image.open(rec["file"]) as im_j:
                        im_j.convert("RGB").save(jpeg_dir / f"{idx_j:05d}.jpg", quality=95)
                state = predictor.init_state(video_path=str(jpeg_dir))
                prompt_pts = None
                prompt_lbls = None
                if points:
                    pairs = [[float(v) for v in p.split(",")] for p in points.split(";") if p.strip()]
                    prompt_pts = np.array(pairs, dtype=np.float32)
                    prompt_lbls = np.ones(len(pairs), dtype=np.int32)
                box_arr = np.array(_parse_roi(box), dtype=np.float32) if box else None
                if box_arr is not None:
                    box_arr = np.array([box_arr[0], box_arr[1], box_arr[0] + box_arr[2], box_arr[1] + box_arr[3]], dtype=np.float32)
                predictor.add_new_points_or_box(state, frame_idx=ref_frame, obj_id=1, points=prompt_pts, labels=prompt_lbls, box=box_arr)
                mask_dir = out_p / "masks"
                mask_dir.mkdir(parents=True, exist_ok=True)
                mask_files = []
                with torch.inference_mode():
                    for out_idx, _, out_logits in predictor.propagate_in_video(state):
                        m = (out_logits[0] > 0.0).detach().cpu().numpy().squeeze().astype("uint8") * 255
                        mp = mask_dir / f"mask_{int(out_idx):06d}.png"
                        Image.fromarray(m, mode="L").save(mp)
                        mask_files.append({"frame_index": int(out_idx), "mask_png": str(mp)})
            manifest_p = out_p / "roto_manifest.json"
            manifest_p.write_text(json.dumps({"schema": "ass-studio.roto-masks.v1", "masks": mask_files}, indent=2) + "\n", encoding="utf-8")
            report["roto"] = {"status": "PASS", "backend": f"sam2.1_hiera_{sam_model}", "masks_count": len(mask_files), "manifest": str(manifest_p)}

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=("mesh-track", "roto", "both"), default="mesh-track")
    parser.add_argument("--frames-dir", help="Directory of PNG frames or frames.json manifest")
    parser.add_argument("--roi", help="Target ROI as x,y,w,h")
    parser.add_argument("--grid", default="6x6", help="Seed grid NxM for mesh-track (default: 6x6)")
    parser.add_argument("--ref-frame", type=int, default=0)
    parser.add_argument("--points", help="SAM 2.1 positive prompt points x1,y1;x2,y2")
    parser.add_argument("--box", help="SAM 2.1 prompt box x,y,w,h")
    parser.add_argument("--sam-model", choices=("tiny", "small"), default="tiny")
    parser.add_argument("--fps", type=float, default=24000 / 1001)
    parser.add_argument("--cache-dir", default="/content/drive/MyDrive/ass_studio_cache/models")
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--fp16", action="store_true", default=True)
    parser.add_argument("--out-dir", help="Output directory for mesh_track.json and masks")
    parser.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)

    if argv is None and os.environ.get("ASS_WORKER_ARGS"):
        argv = json.loads(os.environ["ASS_WORKER_ARGS"])
    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(MESH_ROTO_SCHEMA, compact=args.compact)
    if not args.frames_dir or not args.roi or not args.out_dir:
        return agent_io.emit_error(
            "missing_required_arguments",
            "--frames-dir, --roi, and --out-dir are required",
            field_path="$",
            schema_cmd="python3 scripts/colab_workers/mesh_track_roto_worker.py --schema",
        )
    try:
        rep = run_mesh_track_roto(
            task=args.task,
            frames_dir=args.frames_dir,
            roi=args.roi,
            out_dir=args.out_dir,
            grid=args.grid,
            ref_frame=args.ref_frame,
            points=args.points,
            box=args.box,
            sam_model=args.sam_model,
            fps=args.fps,
            cache_dir=args.cache_dir,
            device=args.device,
            fp16=args.fp16,
            force=args.force,
        )
        rep_path = Path(args.out_dir).resolve() / "mesh_roto_report.json"
        rep_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        agent_io.emit_json(rep, compact=args.compact, report_path=rep_path)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        return agent_io.emit_error("mesh_roto_worker_error", str(exc))


if __name__ == "__main__":
    sys.exit(main())
