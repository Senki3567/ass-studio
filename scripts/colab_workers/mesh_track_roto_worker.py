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
import re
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


DEFAULT_CACHE_DIR = os.environ.get("ASS_STUDIO_COLAB_CACHE", "/content/drive/MyDrive/ass_studio_cache/models")
TRACKER_BACKENDS = ("auto", "cotracker3", "alltracker", "spatracker2", "pyrlk")
ROTO_BACKENDS = (
    "auto",
    "sam2",
    "sam3",
    "grounded-sam2",
    "samurai",
    "matanyone",
    "sam2+matanyone",
    "birefnet+matanyone",
)

MESH_ROTO_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_workers/mesh_track_roto_worker.py",
    "output_schema": "ass-studio.mesh-track.v1",
    "tracker_backends": list(TRACKER_BACKENDS),
    "roto_backends": list(ROTO_BACKENDS),
    "required_args": ["--frames-dir", "--out-dir"],
    "conditional_required_args": {
        "mesh-track|both": ["--roi"],
        "roto": ["at least one of --roi, --box, --points, --prompts-json, --objects, --text-prompt, --init-mask, or --birefnet-model"],
    },
    "optional_flags": [
        "--task", "--tracker-backend", "--roto-backend", "--roi", "--grid", "--ref-frame",
        "--points", "--neg-points", "--box", "--prompts-json", "--objects", "--text-prompt",
        "--init-mask", "--birefnet-model", "--sam-model", "--samurai", "--fps", "--cache-dir",
        "--device", "--fp16", "--force", "--compact",
    ],
    "minimal_example": {
        "task": "roto",
        "roto_backend": "sam2+matanyone",
        "frames_dir": "frames/",
        "box": "100,80,240,320",
        "neg_points": "20,20",
        "ref_frame": 0,
        "device": "auto",
        "out_dir": "roto_out/",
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


def _parse_points_list(val: str | None) -> list[list[float]]:
    """Parse semicolon-separated `x1,y1;x2,y2` into `[[x1, y1], ...]`."""
    if not val:
        return []
    out: list[list[float]] = []
    for chunk in str(val).split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = [float(p.strip()) for p in chunk.split(",")]
        if len(parts) != 2:
            raise ValueError(f"Invalid point {chunk!r}; expected x,y")
        out.append([parts[0], parts[1]])
    return out


def _parse_objects_spec(spec: str | None, *, ref_frame: int = 0) -> list[dict[str, Any]]:
    """Parse `--objects` as `name:x,y,w,h;name2:x,y,w,h` or a JSON list/path."""
    if not spec:
        return []
    raw = str(spec).strip()
    if raw.startswith("[") or raw.startswith("{") or Path(raw).is_file():
        return _parse_prompts_json(raw)
    out: list[dict[str, Any]] = []
    for idx, chunk in enumerate(raw.split(";"), 1):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" in chunk:
            name, coords = chunk.split(":", 1)
            name = name.strip() or f"obj_{idx}"
        else:
            name, coords = f"obj_{idx}", chunk
        bx, by, bw, bh = _parse_roi(coords)
        out.append({
            "obj_id": idx,
            "name": name,
            "prompts": [{"frame": int(ref_frame), "points": [], "neg_points": [], "box": [bx, by, bw, bh]}],
        })
    return out


def _parse_prompts_json(path_or_json: str | Path | None) -> list[dict[str, Any]]:
    """Parse multi-frame / multi-object prompts JSON into canonical object prompt entries."""
    if not path_or_json:
        return []
    s = str(path_or_json).strip()
    if s.startswith("{") or s.startswith("["):
        data = json.loads(s)
    else:
        data = json.loads(Path(s).read_text(encoding="utf-8"))

    if isinstance(data, dict) and "objects" in data:
        raw_objs = data["objects"]
        out: list[dict[str, Any]] = []
        for idx, obj in enumerate(raw_objs, 1):
            oid = int(obj.get("id", obj.get("obj_id", idx)))
            name = str(obj.get("name", f"obj_{oid}"))
            prompts: list[dict[str, Any]] = []
            for pr in obj.get("prompts", []):
                box_v = pr.get("box")
                prompts.append({
                    "frame": int(pr.get("frame", pr.get("frame_index", 0))),
                    "points": [[float(p[0]), float(p[1])] for p in pr.get("points", [])],
                    "neg_points": [[float(p[0]), float(p[1])] for p in pr.get("neg_points", [])],
                    "box": [float(v) for v in box_v] if box_v is not None else None,
                })
            if prompts:
                out.append({"obj_id": oid, "name": name, "prompts": prompts})
        return out

    # Flat list of per-frame prompts: [{"frame": 0, "obj_id": 1, "points": [...], "neg_points": [...], "box": [...]}]
    items = data if isinstance(data, list) else [data]
    grouped: dict[int, dict[str, Any]] = {}
    for item in items:
        oid = int(item.get("obj_id", item.get("id", 1)))
        if oid not in grouped:
            grouped[oid] = {"obj_id": oid, "name": str(item.get("name", f"obj_{oid}")), "prompts": []}
        box_v = item.get("box")
        grouped[oid]["prompts"].append({
            "frame": int(item.get("frame", item.get("frame_index", 0))),
            "points": [[float(p[0]), float(p[1])] for p in item.get("points", [])],
            "neg_points": [[float(p[0]), float(p[1])] for p in item.get("neg_points", [])],
            "box": [float(v) for v in box_v] if box_v is not None else None,
        })
    return list(grouped.values())


def _build_roto_object_prompts(
    *,
    ref_frame: int,
    points: str | None = None,
    neg_points: str | None = None,
    box: str | None = None,
    roi: str | None = None,
    prompts_json: str | None = None,
    objects: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize single/multi-frame & multi-object roto prompts into a unified schema."""
    if prompts_json:
        return _parse_prompts_json(prompts_json)
    if objects:
        return _parse_objects_spec(objects, ref_frame=ref_frame)
    pos = _parse_points_list(points)
    neg = _parse_points_list(neg_points)
    box_spec = box or roi
    bx = list(_parse_roi(box_spec)) if box_spec else None
    if not pos and not neg and bx is None:
        return []
    return [{
        "obj_id": 1,
        "name": "subject_1",
        "prompts": [{
            "frame": int(ref_frame),
            "points": pos,
            "neg_points": neg,
            "box": bx,
        }],
    }]


class _KalmanBoxTracker:
    """Pure-Python constant-velocity 2D bbox Kalman tracker for SAMURAI motion-aware gating."""

    def __init__(self, init_box_xywh: tuple[float, float, float, float], alpha: float = 0.65, beta: float = 0.30) -> None:
        x, y, w, h = [float(v) for v in init_box_xywh]
        self.cx = x + 0.5 * w
        self.cy = y + 0.5 * h
        self.w = max(1.0, w)
        self.h = max(1.0, h)
        self.vx = 0.0
        self.vy = 0.0
        self.alpha = float(alpha)
        self.beta = float(beta)
        self.missed = 0

    def predict(self) -> tuple[float, float, float, float]:
        pcx = self.cx + self.vx
        pcy = self.cy + self.vy
        return (pcx - 0.5 * self.w, pcy - 0.5 * self.h, self.w, self.h)

    @staticmethod
    def box_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
        ax0, ay0, aw, ah = a
        bx0, by0, bw, bh = b
        ax1, ay1 = ax0 + max(0.0, aw), ay0 + max(0.0, ah)
        bx1, by1 = bx0 + max(0.0, bw), by0 + max(0.0, bh)
        ix0, iy0 = max(ax0, bx0), max(ay0, by0)
        ix1, iy1 = min(ax1, bx1), min(ay1, by1)
        inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
        union = max(0.0, aw) * max(0.0, ah) + max(0.0, bw) * max(0.0, bh) - inter
        return inter / union if union > 1e-6 else 0.0

    def motion_score(self, cand_box: tuple[float, float, float, float], mask_conf: float = 1.0) -> float:
        pred = self.predict()
        iou = self.box_iou(pred, cand_box)
        return 0.55 * float(mask_conf) + 0.45 * iou

    def update(self, obs_box: tuple[float, float, float, float] | None, *, min_iou: float = 0.05) -> tuple[bool, float]:
        pred = self.predict()
        if obs_box is None or obs_box[2] <= 0 or obs_box[3] <= 0:
            self.cx += self.vx * 0.5
            self.cy += self.vy * 0.5
            self.vx *= 0.8
            self.vy *= 0.8
            self.missed += 1
            return False, 0.0
        iou = self.box_iou(pred, obs_box)
        if self.missed < 3 and iou < min_iou:
            # Reject extreme teleport jump as likely occlusion/distractor swap
            self.cx += self.vx * 0.5
            self.cy += self.vy * 0.5
            self.missed += 1
            return False, iou
        ocx = obs_box[0] + 0.5 * obs_box[2]
        ocy = obs_box[1] + 0.5 * obs_box[3]
        pcx = self.cx + self.vx
        pcy = self.cy + self.vy
        rx, ry = ocx - pcx, ocy - pcy
        self.cx = pcx + self.alpha * rx
        self.cy = pcy + self.alpha * ry
        self.vx = self.vx + self.beta * rx
        self.vy = self.vy + self.beta * ry
        self.w = 0.7 * self.w + 0.3 * max(1.0, obs_box[2])
        self.h = 0.7 * self.h + 0.3 * max(1.0, obs_box[3])
        self.missed = 0
        return True, iou


def _load_frame_records(frames_dir: str | Path, fps: float = 24000 / 1001) -> list[dict[str, Any]]:
    p = Path(frames_dir).resolve()
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        out = []
        for idx, rec in enumerate(data.get("frames", [])):
            fp = Path(rec["file"])
            if not fp.is_absolute():
                fp = (p.parent / fp).resolve()
            fidx = int(rec.get("frame_index_0based", idx))
            pts_val = rec.get("pts_ms_rounded")
            if pts_val is None and rec.get("pts_time_s") is not None:
                pts_val = round(float(rec["pts_time_s"]) * 1000.0)
            if pts_val is None:
                pts_val = round(fidx * 1000.0 / fps)
            out.append({
                "frame_index": fidx,
                "frame_index_0based": fidx,
                "time_ms": int(pts_val),
                "file": str(fp),
            })
        out.sort(key=lambda r: r["frame_index"])
        return out
    if not p.is_dir():
        raise ValueError(f"frames_dir does not exist: {p}")
    manifest = p / "frames.json"
    if manifest.is_file():
        return _load_frame_records(manifest, fps=fps)
    files = [f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS]
    if not files:
        raise ValueError(f"No frame images found in {p}")
    ordered = sorted(files, key=lambda fp: [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", fp.stem)])
    extracted = [int(nums[-1]) if (nums := re.findall(r"\d+", fp.stem)) else None for fp in ordered]
    if all(v is not None for v in extracted) and len(set(extracted)) == len(extracted):
        raw_nums = [int(v) for v in extracted if v is not None]
        if raw_nums == list(range(1, len(ordered) + 1)):
            indices = list(range(len(ordered)))
        else:
            pairs = sorted(zip(raw_nums, ordered), key=lambda t: t[0])
            ordered = [fp for _, fp in pairs]
            indices = [idx for idx, _ in pairs]
    else:
        indices = list(range(len(ordered)))
    return [
        {"frame_index": int(fidx), "frame_index_0based": int(fidx), "time_ms": int(round(fidx * 1000.0 / fps)), "file": str(f.resolve())}
        for fidx, f in zip(indices, ordered)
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


def _track_grid_alltracker(
    records: list[dict[str, Any]],
    src_points: list[list[float]],
    ref_idx: int,
    *,
    device: str,
    fp16: bool,
    cache_dir: str,
) -> list[dict[str, Any]]:
    """Run AllTracker dense long-range point tracking on GPU (ideal for flat cel-shaded anime)."""
    import numpy as np
    from PIL import Image
    import torch  # type: ignore
    from alltracker.nets.alltracker import Net as AllTrackerNet  # type: ignore

    arrs = [np.asarray(Image.open(r["file"]).convert("RGB")) for r in records]
    video = torch.from_numpy(np.stack(arrs, axis=0)).permute(0, 3, 1, 2)[None].float().to(device)
    model = AllTrackerNet.from_pretrained("aharley/alltracker", cache_dir=cache_dir or None).to(device)
    model.eval()
    with torch.inference_mode():
        if fp16 and device == "cuda":
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                flows, vis_logits = model.forward_sliding(video, ref_frame=ref_idx)
        else:
            flows, vis_logits = model.forward_sliding(video, ref_frame=ref_idx)
    flows_np = flows[0].detach().cpu().numpy()  # (T, 2, H, W)
    vis_np = torch.sigmoid(vis_logits[0]).detach().cpu().numpy()  # (T, 1, H, W)
    h, w = flows_np.shape[2], flows_np.shape[3]
    out_frames: list[dict[str, Any]] = []
    n_frames = len(records)
    for i, rec in enumerate(records):
        end_ms = int(records[i + 1]["time_ms"]) if i + 1 < n_frames else int(rec["time_ms"] + 42)
        dst_pts = []
        vis_list = []
        for x, y in src_points:
            xi = max(0, min(w - 1, int(round(x))))
            yi = max(0, min(h - 1, int(round(y))))
            dx = float(flows_np[i, 0, yi, xi])
            dy = float(flows_np[i, 1, yi, xi])
            v = float(vis_np[i, 0, yi, xi])
            dst_pts.append([round(x + dx, 3), round(y + dy, 3)])
            vis_list.append(1 if v >= 0.5 else 0)
        out_frames.append({
            "frame_index": int(rec["frame_index"]),
            "time_ms": int(rec["time_ms"]),
            "end_ms": end_ms,
            "dst_points": dst_pts,
            "visibility": vis_list,
        })
    return out_frames


def _track_grid_spatracker2(
    records: list[dict[str, Any]],
    src_points: list[list[float]],
    ref_idx: int,
    *,
    device: str,
    fp16: bool,
    cache_dir: str,
) -> list[dict[str, Any]]:
    """Run SpatialTrackerV2 3D point tracking on GPU, emitting 2D `dst_points` + `depth_z`."""
    import numpy as np
    from PIL import Image
    import torch  # type: ignore
    from spatracker2.predictor import SpaTrackerPredictor  # type: ignore

    arrs = [np.asarray(Image.open(r["file"]).convert("RGB")) for r in records]
    video = torch.from_numpy(np.stack(arrs, axis=0)).permute(0, 3, 1, 2)[None].float().to(device)
    queries = torch.tensor(
        [[[float(ref_idx), float(x), float(y)] for x, y in src_points]],
        dtype=torch.float32,
        device=device,
    )
    predictor = SpaTrackerPredictor.from_pretrained("Yuxihenry/SpatialTrackerV2", cache_dir=cache_dir or None).to(device)
    with torch.inference_mode():
        if fp16 and device == "cuda":
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                pred_3d, pred_vis = predictor(video, queries=queries)
        else:
            pred_3d, pred_vis = predictor(video, queries=queries)
    tr_np = pred_3d[0].detach().cpu().numpy()  # (T, N, 3) -> x, y, z
    vis_np = pred_vis[0].detach().cpu().numpy()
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
            "dst_points": [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in tr_np[i]],
            "depth_z": [round(float(p[2]), 5) for p in tr_np[i]],
            "visibility": [1 if float(v) >= 0.5 else 0 for v in vis_np[i]],
        })
    return out_frames


def _matanyone_available() -> tuple[bool, str]:
    """Detect whether MatAnyone 2 or MatAnyone v1 is importable."""
    if importlib.util.find_spec("torch") is None:
        return False, "none"
    if importlib.util.find_spec("matanyone2") is not None:
        return True, "matanyone2"
    if importlib.util.find_spec("matanyone") is not None:
        return True, "matanyone"
    return False, "none"


def _run_roto_matanyone(
    records: list[dict[str, Any]],
    *,
    init_mask: str | Path,
    out_p: Path,
    device: str,
    ref_frame: int = 0,
) -> dict[str, Any]:
    """Run MatAnyone 2 (preferred) or MatAnyone v1 video matting with bidirectional propagation from ref_frame."""
    import numpy as np
    from PIL import Image
    import torch  # type: ignore

    backend_used = "matanyone"
    if importlib.util.find_spec("matanyone2") is not None:
        from matanyone2 import InferenceCore  # type: ignore
        proc_cls = InferenceCore
        model_id = "PeiqingYang/MatAnyone2"
        backend_used = "matanyone2"
    else:
        from matanyone import InferenceCore  # type: ignore
        proc_cls = InferenceCore
        # Try MatAnyone2 checkpoint first if supported by installed matanyone, else v1
        model_id = "PeiqingYang/MatAnyone"

    mask_im = Image.open(init_mask).convert("L")
    mask_np = (np.asarray(mask_im, dtype=np.uint8) >= 128).astype(np.uint8) * 255
    mask_dir = out_p / "masks"
    alpha_dir = out_p / "alphas"
    mask_dir.mkdir(parents=True, exist_ok=True)
    alpha_dir.mkdir(parents=True, exist_ok=True)

    alphas_by_pos: dict[int, Any] = {}
    with torch.inference_mode():
        # Forward pass: ref_frame -> end
        proc_fwd = proc_cls(model_id, device=device)
        for pos in range(ref_frame, len(records)):
            rgb = np.asarray(Image.open(records[pos]["file"]).convert("RGB"), dtype=np.uint8)
            alpha = proc_fwd.step(rgb, mask_np, objects=[1]) if pos == ref_frame else proc_fwd.step(rgb)
            alphas_by_pos[pos] = np.clip(np.asarray(alpha, dtype=np.float32) * 255.0, 0, 255).astype(np.uint8)

        # Backward pass if ref_frame > 0: ref_frame -> 0
        if ref_frame > 0:
            proc_bwd = proc_cls(model_id, device=device)
            for pos in range(ref_frame, -1, -1):
                rgb = np.asarray(Image.open(records[pos]["file"]).convert("RGB"), dtype=np.uint8)
                alpha = proc_bwd.step(rgb, mask_np, objects=[1]) if pos == ref_frame else proc_bwd.step(rgb)
                if pos != ref_frame:
                    alphas_by_pos[pos] = np.clip(np.asarray(alpha, dtype=np.float32) * 255.0, 0, 255).astype(np.uint8)

    mask_files: list[dict[str, Any]] = []
    for pos, rec in enumerate(records):
        alpha_u8 = alphas_by_pos[pos]
        bin_u8 = (alpha_u8 >= 128).astype(np.uint8) * 255
        mp = mask_dir / f"mask_{int(rec['frame_index']):06d}.png"
        ap = alpha_dir / f"alpha_{int(rec['frame_index']):06d}.png"
        Image.fromarray(bin_u8, mode="L").save(mp)
        Image.fromarray(alpha_u8, mode="L").save(ap)
        mask_files.append({
            "frame_index": int(rec["frame_index"]),
            "mask_png": str(mp),
            "alpha_png": str(ap),
        })
    manifest_p = out_p / "roto_manifest.json"
    manifest_p.write_text(
        json.dumps({"schema": "ass-studio.roto-masks.v1", "backend": backend_used, "masks": mask_files}, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"status": "PASS", "backend": backend_used, "masks_count": len(mask_files), "manifest": str(manifest_p)}


def _mask_bbox_xywh(mask_u8: Any) -> tuple[float, float, float, float] | None:
    import numpy as np
    ys, xs = np.nonzero(mask_u8 > 127)
    if ys.size == 0:
        return None
    x0, x1 = float(xs.min()), float(xs.max())
    y0, y1 = float(ys.min()), float(ys.max())
    return (x0, y0, max(1.0, x1 - x0 + 1.0), max(1.0, y1 - y0 + 1.0))


def _run_roto_sam2(
    records: list[dict[str, Any]],
    *,
    obj_prompts: list[dict[str, Any]],
    out_p: Path,
    sam_model: str,
    cache_dir: str,
    device: str,
    samurai_mode: bool = False,
    ref_frame: int = 0,
    seed_only: bool = False,
) -> dict[str, Any]:
    """Run SAM 2.1 (with multi-object, negative points, multi-frame prompts & optional SAMURAI Kalman gating)."""
    import tempfile
    import numpy as np
    from PIL import Image
    import torch  # type: ignore
    from sam2.build_sam import build_sam2_video_predictor  # type: ignore

    cfg = "configs/sam2.1/sam2.1_hiera_t.yaml" if sam_model == "tiny" else "configs/sam2.1/sam2.1_hiera_s.yaml"
    ckpt = Path(cache_dir) / f"sam2.1_hiera_{sam_model}.pt"
    predictor = build_sam2_video_predictor(cfg, str(ckpt), device=device)

    with tempfile.TemporaryDirectory(prefix="sam2_jpeg_") as jpeg_td:
        jpeg_dir = Path(jpeg_td)
        target_records = [records[ref_frame]] if seed_only else records
        for idx_j, rec in enumerate(target_records):
            with Image.open(rec["file"]) as im_j:
                im_j.convert("RGB").save(jpeg_dir / f"{idx_j:05d}.jpg", quality=95)

        state = predictor.init_state(video_path=str(jpeg_dir))
        trackers: dict[int, _KalmanBoxTracker] = {}
        obj_names: dict[int, str] = {}
        for obj in obj_prompts:
            oid = int(obj["obj_id"])
            obj_names[oid] = str(obj.get("name", f"obj_{oid}"))
            for pr in obj["prompts"]:
                f_idx = 0 if seed_only else int(pr.get("frame", ref_frame))
                pts_all = list(pr.get("points", [])) + list(pr.get("neg_points", []))
                lbls_all = [1] * len(pr.get("points", [])) + [0] * len(pr.get("neg_points", []))
                pts_arr = np.array(pts_all, dtype=np.float32) if pts_all else None
                lbls_arr = np.array(lbls_all, dtype=np.int32) if lbls_all else None
                box_arr = None
                if pr.get("box") is not None:
                    bx, by, bw, bh = [float(v) for v in pr["box"]]
                    box_arr = np.array([bx, by, bx + bw, by + bh], dtype=np.float32)
                    if samurai_mode and oid not in trackers:
                        trackers[oid] = _KalmanBoxTracker((bx, by, bw, bh))
                predictor.add_new_points_or_box(
                    state,
                    frame_idx=f_idx,
                    obj_id=oid,
                    points=pts_arr,
                    labels=lbls_arr,
                    box=box_arr,
                )

        mask_dir = out_p / "masks"
        mask_dir.mkdir(parents=True, exist_ok=True)
        multi_obj = len(obj_prompts) > 1
        if multi_obj:
            for obj in obj_prompts:
                (mask_dir / f"obj_{int(obj['obj_id'])}").mkdir(parents=True, exist_ok=True)

        mask_files: list[dict[str, Any]] = []
        last_valid_masks: dict[int, Any] = {}
        rejected_jumps = 0
        with torch.inference_mode():
            for out_idx, out_obj_ids, out_logits in predictor.propagate_in_video(state):
                union_m = None
                per_obj_paths: dict[str, str] = {}
                for k, oid_raw in enumerate(out_obj_ids):
                    oid = int(oid_raw)
                    m = (out_logits[k] > 0.0).detach().cpu().numpy().squeeze().astype("uint8") * 255
                    if samurai_mode:
                        obs_bb = _mask_bbox_xywh(m)
                        if oid not in trackers and obs_bb is not None:
                            trackers[oid] = _KalmanBoxTracker(obs_bb)
                        elif oid in trackers:
                            accepted, _ = trackers[oid].update(obs_bb)
                            if not accepted and oid in last_valid_masks:
                                m = last_valid_masks[oid]
                                rejected_jumps += 1
                            elif accepted:
                                last_valid_masks[oid] = m
                    union_m = m if union_m is None else np.maximum(union_m, m)
                    if multi_obj:
                        op = mask_dir / f"obj_{oid}" / f"mask_{int(out_idx):06d}.png"
                        Image.fromarray(m, mode="L").save(op)
                        per_obj_paths[obj_names.get(oid, f"obj_{oid}")] = str(op)

                if union_m is not None:
                    real_idx = int(records[ref_frame]["frame_index"]) if seed_only else int(out_idx)
                    mp = mask_dir / f"mask_{real_idx:06d}.png"
                    Image.fromarray(union_m, mode="L").save(mp)
                    entry: dict[str, Any] = {"frame_index": real_idx, "mask_png": str(mp)}
                    if per_obj_paths:
                        entry["object_masks"] = per_obj_paths
                    mask_files.append(entry)

    backend_name = f"samurai_sam2.1_hiera_{sam_model}" if samurai_mode else f"sam2.1_hiera_{sam_model}"
    manifest_p = out_p / "roto_manifest.json"
    manifest_doc: dict[str, Any] = {
        "schema": "ass-studio.roto-masks.v1",
        "backend": backend_name,
        "objects": [{"obj_id": int(o["obj_id"]), "name": o["name"]} for o in obj_prompts],
        "masks": mask_files,
    }
    if samurai_mode:
        manifest_doc["samurai_rejected_jumps"] = rejected_jumps
    manifest_p.write_text(json.dumps(manifest_doc, indent=2) + "\n", encoding="utf-8")
    return {
        "status": "PASS",
        "backend": backend_name,
        "masks_count": len(mask_files),
        "objects_count": len(obj_prompts),
        "samurai_rejected_jumps": rejected_jumps if samurai_mode else 0,
        "manifest": str(manifest_p),
    }


def _run_roto_sam3(
    records: list[dict[str, Any]],
    *,
    text_prompt: str | None,
    obj_prompts: list[dict[str, Any]],
    out_p: Path,
    device: str,
    ref_frame: int = 0,
) -> dict[str, Any]:
    """Run Meta SAM 3 concept-prompted video segmentation (`--text-prompt` + optional points/box)."""
    import tempfile
    import numpy as np
    from PIL import Image
    import torch  # type: ignore
    from sam3.model_builder import build_sam3_video_predictor  # type: ignore

    predictor = build_sam3_video_predictor(device=device)
    with tempfile.TemporaryDirectory(prefix="sam3_jpeg_") as jpeg_td:
        jpeg_dir = Path(jpeg_td)
        for idx_j, rec in enumerate(records):
            with Image.open(rec["file"]) as im_j:
                im_j.convert("RGB").save(jpeg_dir / f"{idx_j:05d}.jpg", quality=95)

        resp = predictor.handle_request({"type": "start_session", "resource_path": str(jpeg_dir)})
        sid = resp["session_id"]
        if text_prompt:
            predictor.handle_request({
                "type": "add_prompt",
                "session_id": sid,
                "frame_index": int(ref_frame),
                "text": str(text_prompt),
            })
        for obj in obj_prompts:
            for pr in obj["prompts"]:
                req: dict[str, Any] = {
                    "type": "add_prompt",
                    "session_id": sid,
                    "frame_index": int(pr.get("frame", ref_frame)),
                    "obj_id": int(obj["obj_id"]),
                }
                pts = list(pr.get("points", [])) + list(pr.get("neg_points", []))
                lbls = [1] * len(pr.get("points", [])) + [0] * len(pr.get("neg_points", []))
                if pts:
                    req["points"] = pts
                    req["point_labels"] = lbls
                if pr.get("box") is not None:
                    req["bounding_boxes"] = [pr["box"]]
                predictor.handle_request(req)

        mask_dir = out_p / "masks"
        mask_dir.mkdir(parents=True, exist_ok=True)
        mask_files: list[dict[str, Any]] = []
        with torch.inference_mode():
            for out_ev in predictor.handle_stream_request({"type": "propagate_in_video", "session_id": sid}):
                f_idx = int(out_ev.get("frame_index", len(mask_files)))
                masks_arr = out_ev.get("outputs", {}).get("out_binary_masks")
                if masks_arr is None or len(masks_arr) == 0:
                    continue
                union_m = (np.any(np.asarray(masks_arr) > 0, axis=0)).astype("uint8") * 255
                mp = mask_dir / f"mask_{f_idx:06d}.png"
                Image.fromarray(union_m, mode="L").save(mp)
                mask_files.append({"frame_index": f_idx, "mask_png": str(mp)})

    manifest_p = out_p / "roto_manifest.json"
    manifest_p.write_text(
        json.dumps({"schema": "ass-studio.roto-masks.v1", "backend": "sam3", "text_prompt": text_prompt, "masks": mask_files}, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"status": "PASS", "backend": "sam3", "masks_count": len(mask_files), "manifest": str(manifest_p)}


def _run_roto_grounded_sam2(
    records: list[dict[str, Any]],
    *,
    text_prompt: str,
    out_p: Path,
    sam_model: str,
    cache_dir: str,
    device: str,
    ref_frame: int = 0,
    samurai_mode: bool = False,
) -> dict[str, Any]:
    """Run Grounded-SAM2 (transformers GroundingDINO zero-shot box detection -> SAM 2.1 propagation)."""
    from PIL import Image
    import torch  # type: ignore
    from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor  # type: ignore

    model_id = "IDEA-Research/grounding-dino-tiny"
    processor = AutoProcessor.from_pretrained(model_id, cache_dir=cache_dir)
    detector = AutoModelForZeroShotObjectDetection.from_pretrained(model_id, cache_dir=cache_dir).to(device)
    im = Image.open(records[ref_frame]["file"]).convert("RGB")
    query = text_prompt.strip()
    if not query.endswith("."):
        query += "."
    inputs = processor(images=im, text=query, return_tensors="pt").to(device)
    with torch.inference_mode():
        outputs = detector(**inputs)
    results = processor.post_process_grounded_object_detection(
        outputs, inputs.input_ids, box_threshold=0.28, text_threshold=0.25, target_sizes=[im.size[::-1]]
    )[0]
    boxes = results.get("boxes", [])
    labels = results.get("labels", [])
    if len(boxes) == 0:
        return {
            "status": "UNKNOWN",
            "backend": "grounded-sam2",
            "reason": f"GroundingDINO found 0 detections for text prompt {text_prompt!r} on frame {ref_frame}.",
        }
    obj_prompts: list[dict[str, Any]] = []
    for idx, b in enumerate(boxes.detach().cpu().tolist(), 1):
        x0, y0, x1, y1 = [float(v) for v in b]
        lbl = str(labels[idx - 1]) if idx - 1 < len(labels) else f"obj_{idx}"
        obj_prompts.append({
            "obj_id": idx,
            "name": f"{lbl}_{idx}",
            "prompts": [{"frame": int(ref_frame), "points": [], "neg_points": [], "box": [x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)]}],
        })
    res = _run_roto_sam2(
        records,
        obj_prompts=obj_prompts,
        out_p=out_p,
        sam_model=sam_model,
        cache_dir=cache_dir,
        device=device,
        samurai_mode=samurai_mode,
        ref_frame=ref_frame,
    )
    res["backend"] = f"grounded_{res['backend']}"
    res["text_prompt"] = text_prompt
    return res


def run_mesh_track_roto(
    *,
    task: str,
    frames_dir: str | Path,
    roi: str | None = None,
    out_dir: str | Path,
    tracker_backend: str = "auto",
    roto_backend: str = "auto",
    grid: str = "6x6",
    ref_frame: int = 0,
    points: str | None = None,
    neg_points: str | None = None,
    box: str | None = None,
    prompts_json: str | None = None,
    objects: str | None = None,
    text_prompt: str | None = None,
    init_mask: str | None = None,
    birefnet_model: str | None = None,
    sam_model: str = "tiny",
    samurai: bool = False,
    fps: float = 24000 / 1001,
    cache_dir: str = DEFAULT_CACHE_DIR,
    device: str = "auto",
    fp16: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    roi_tuple = _parse_roi(roi) if roi else None
    if task in ("mesh-track", "both") and roi_tuple is None:
        raise ValueError("--roi x,y,w,h is required when --task is mesh-track or both")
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
        "tracker_backend_requested": tracker_backend,
        "roto_backend_requested": roto_backend,
        "device": resolved_dev,
        "frame_count": len(records),
        "roi": list(roi_tuple) if roi_tuple is not None else None,
    }

    if task in ("mesh-track", "both"):
        assert roi_tuple is not None
        src_pts = _seed_grid_points(roi_tuple, nx, ny)
        alltracker_avail = has_torch and importlib.util.find_spec("alltracker") is not None and resolved_dev == "cuda"
        spatracker_avail = has_torch and importlib.util.find_spec("spatracker2") is not None and resolved_dev == "cuda"
        cotracker_avail = has_torch and importlib.util.find_spec("cotracker") is not None and resolved_dev == "cuda"
        cv2_avail = importlib.util.find_spec("cv2") is not None and importlib.util.find_spec("numpy") is not None

        frames_out: list[dict[str, Any]] | None = None
        backend_used = ""
        unknown_reason: str | None = None
        missing_deps: list[str] = []

        if tracker_backend == "alltracker":
            if alltracker_avail:
                frames_out = _track_grid_alltracker(records, src_pts, ref_frame, device=resolved_dev, fp16=fp16, cache_dir=cache_dir)
                backend_used = "alltracker_fp16" if fp16 else "alltracker"
            else:
                missing_deps = [m for m in ("torch", "alltracker") if importlib.util.find_spec(m) is None]
                unknown_reason = f"AllTracker unavailable locally (device={resolved_dev}, missing={missing_deps}). Install `alltracker` on Colab GPU."
        elif tracker_backend == "spatracker2":
            if spatracker_avail:
                frames_out = _track_grid_spatracker2(records, src_pts, ref_frame, device=resolved_dev, fp16=fp16, cache_dir=cache_dir)
                backend_used = "spatracker2_fp16" if fp16 else "spatracker2"
            else:
                missing_deps = [m for m in ("torch", "spatracker2") if importlib.util.find_spec(m) is None]
                unknown_reason = f"SpatialTrackerV2 unavailable locally (device={resolved_dev}, missing={missing_deps}). Install `spatracker2` on Colab GPU."
        elif tracker_backend == "cotracker3":
            if cotracker_avail:
                frames_out = _track_grid_cotracker3(records, src_pts, ref_frame, device=resolved_dev, fp16=fp16, cache_dir=cache_dir)
                backend_used = "cotracker3_fp16" if fp16 else "cotracker3"
            else:
                missing_deps = [m for m in ("torch", "cotracker") if importlib.util.find_spec(m) is None]
                unknown_reason = f"CoTracker3 unavailable locally (device={resolved_dev}, missing={missing_deps}). Run on Colab GPU or use `--tracker-backend auto`."
        elif tracker_backend == "pyrlk":
            if cv2_avail:
                frames_out = _track_grid_pyrlk_cpu(records, src_pts, ref_frame)
                backend_used = "cv2_pyrlk_cpu"
            else:
                missing_deps = [m for m in ("cv2", "numpy") if importlib.util.find_spec(m) is None]
                unknown_reason = f"OpenCV PyrLK unavailable locally (missing={missing_deps})."
        else:  # auto
            if alltracker_avail:
                frames_out = _track_grid_alltracker(records, src_pts, ref_frame, device=resolved_dev, fp16=fp16, cache_dir=cache_dir)
                backend_used = "alltracker_fp16" if fp16 else "alltracker"
            elif cotracker_avail:
                frames_out = _track_grid_cotracker3(records, src_pts, ref_frame, device=resolved_dev, fp16=fp16, cache_dir=cache_dir)
                backend_used = "cotracker3_fp16" if fp16 else "cotracker3"
            elif cv2_avail:
                frames_out = _track_grid_pyrlk_cpu(records, src_pts, ref_frame)
                backend_used = "cv2_pyrlk_cpu_fallback"
            else:
                missing_deps = [m for m in ("torch", "cv2", "numpy") if importlib.util.find_spec(m) is None]
                unknown_reason = f"No point tracker backend available locally (missing={missing_deps})."

        if frames_out is None:
            report["mesh_track"] = {
                "status": "UNKNOWN",
                "backend": tracker_backend,
                "missing_deps": missing_deps,
                "reason": unknown_reason,
            }
        else:
            mesh_doc = {
                "schema": "ass-studio.mesh-track.v1",
                "backend": backend_used,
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
                "backend": backend_used,
                "points_count": len(src_pts),
                "output": str(mesh_path),
            }

    if task in ("roto", "both"):
        sam2_avail = has_torch and importlib.util.find_spec("sam2") is not None
        sam3_avail = has_torch and importlib.util.find_spec("sam3") is not None
        tf_avail = has_torch and importlib.util.find_spec("transformers") is not None
        mat_avail, mat_ver = _matanyone_available()
        ort_avail = importlib.util.find_spec("onnxruntime") is not None and importlib.util.find_spec("cv2") is not None

        obj_prompts = _build_roto_object_prompts(
            ref_frame=ref_frame,
            points=points,
            neg_points=neg_points,
            box=box,
            roi=roi,
            prompts_json=prompts_json,
            objects=objects,
        )
        use_samurai = bool(samurai or roto_backend == "samurai")

        if roto_backend == "sam3":
            if not sam3_avail:
                missing_m = [m for m in ("torch", "sam3") if importlib.util.find_spec(m) is None]
                report["roto"] = {
                    "status": "UNKNOWN",
                    "backend": "sam3",
                    "missing_deps": missing_m,
                    "reason": f"SAM 3 (`sam3`) unavailable locally (device={resolved_dev}, missing={missing_m}). Install `sam3` on Colab GPU for open-vocabulary text-prompted video segmentation.",
                }
            elif not text_prompt and not obj_prompts:
                raise ValueError("--roto-backend sam3 requires --text-prompt or point/box prompts")
            else:
                report["roto"] = _run_roto_sam3(
                    records, text_prompt=text_prompt, obj_prompts=obj_prompts, out_p=out_p, device=resolved_dev, ref_frame=ref_frame
                )

        elif roto_backend == "grounded-sam2":
            if not (sam2_avail and tf_avail):
                missing_m = [m for m in ("torch", "sam2", "transformers") if importlib.util.find_spec(m) is None]
                report["roto"] = {
                    "status": "UNKNOWN",
                    "backend": "grounded-sam2",
                    "missing_deps": missing_m,
                    "reason": f"Grounded-SAM2 unavailable locally (device={resolved_dev}, missing={missing_m}). Run on Colab GPU with `sam2` + `transformers`.",
                }
            elif not text_prompt:
                raise ValueError("--roto-backend grounded-sam2 requires --text-prompt")
            else:
                report["roto"] = _run_roto_grounded_sam2(
                    records,
                    text_prompt=text_prompt,
                    out_p=out_p,
                    sam_model=sam_model,
                    cache_dir=cache_dir,
                    device=resolved_dev,
                    ref_frame=ref_frame,
                    samurai_mode=use_samurai,
                )

        elif roto_backend == "matanyone":
            if not mat_avail:
                missing_m = [m for m in ("torch", "matanyone2|matanyone") if (m == "torch" and not has_torch) or (m != "torch" and not mat_avail)]
                report["roto"] = {
                    "status": "UNKNOWN",
                    "backend": "matanyone",
                    "missing_deps": missing_m,
                    "reason": f"MatAnyone 2/v1 unavailable locally (device={resolved_dev}, missing={missing_m}). Run on Colab GPU (`github.com/pq-yang/MatAnyone2`) for crisp hair/cloth alpha matting.",
                }
            elif not init_mask or not Path(init_mask).is_file():
                raise ValueError("--roto-backend matanyone requires --init-mask <ref_frame_mask.png>")
            else:
                report["roto"] = _run_roto_matanyone(records, init_mask=init_mask, out_p=out_p, device=resolved_dev, ref_frame=ref_frame)

        elif roto_backend == "sam2+matanyone":
            if not (sam2_avail and mat_avail):
                missing_m = []
                if not has_torch:
                    missing_m.append("torch")
                if not sam2_avail:
                    missing_m.append("sam2")
                if not mat_avail:
                    missing_m.append("matanyone2|matanyone")
                report["roto"] = {
                    "status": "UNKNOWN",
                    "backend": "sam2+matanyone",
                    "missing_deps": missing_m,
                    "reason": f"Two-stage SAM2+MatAnyone cascade unavailable locally (device={resolved_dev}, missing={missing_m}). Run on Colab GPU for prompt-to-alpha matting.",
                }
            elif not obj_prompts:
                raise ValueError("--roto-backend sam2+matanyone requires --box/--roi/--points/--prompts-json")
            else:
                seed_dir = out_p / "_sam2_seed"
                seed_dir.mkdir(parents=True, exist_ok=True)
                seed_res = _run_roto_sam2(
                    records,
                    obj_prompts=obj_prompts,
                    out_p=seed_dir,
                    sam_model=sam_model,
                    cache_dir=cache_dir,
                    device=resolved_dev,
                    samurai_mode=False,
                    ref_frame=ref_frame,
                    seed_only=True,
                )
                seed_manifest = json.loads(Path(seed_res["manifest"]).read_text(encoding="utf-8"))
                seed_mask = seed_manifest["masks"][0]["mask_png"]
                mat_res = _run_roto_matanyone(records, init_mask=seed_mask, out_p=out_p, device=resolved_dev, ref_frame=ref_frame)
                mat_res["backend"] = f"sam2+{mat_res['backend']}"
                mat_res["seed_mask"] = seed_mask
                report["roto"] = mat_res

        elif roto_backend == "birefnet+matanyone":
            if not (ort_avail and mat_avail):
                missing_m = []
                if not ort_avail:
                    missing_m.extend([m for m in ("onnxruntime", "cv2") if importlib.util.find_spec(m) is None])
                if not mat_avail:
                    missing_m.append("matanyone2|matanyone")
                report["roto"] = {
                    "status": "UNKNOWN",
                    "backend": "birefnet+matanyone",
                    "missing_deps": missing_m,
                    "reason": f"BiRefNet+MatAnyone cascade unavailable locally (device={resolved_dev}, missing={missing_m}). Provide --birefnet-model on Colab GPU.",
                }
            elif not birefnet_model or not Path(birefnet_model).is_file():
                raise ValueError("--roto-backend birefnet+matanyone requires --birefnet-model <birefnet_toonout.onnx>")
            else:
                import cv2  # type: ignore
                import onnxruntime as ort  # type: ignore
                import object_clip_perception
                from PIL import Image

                ref_img_path = str(records[ref_frame]["file"])
                ref_bgr = cv2.imread(ref_img_path, cv2.IMREAD_COLOR)
                if ref_bgr is None:
                    raise ValueError(f"Could not decode reference frame for BiRefNet seed: {ref_img_path}")
                mpath = Path(birefnet_model).resolve()
                providers = (
                    ["CUDAExecutionProvider", "CPUExecutionProvider"]
                    if resolved_dev == "cuda"
                    else ["CPUExecutionProvider"]
                )
                sess = ort.InferenceSession(str(mpath), providers=providers)
                seed_m = object_clip_perception.segment_frame_onnx(
                    ref_bgr,
                    sess,
                    arch="birefnet",
                    threshold=0.5,
                    model_path=mpath,
                )
                seed_path = out_p / "_birefnet_seed.png"
                Image.fromarray(seed_m, mode="L").save(seed_path)
                mat_res = _run_roto_matanyone(records, init_mask=seed_path, out_p=out_p, device=resolved_dev, ref_frame=ref_frame)
                mat_res["backend"] = f"birefnet+{mat_res['backend']}"
                mat_res["seed_mask"] = str(seed_path)
                report["roto"] = mat_res

        elif roto_backend == "auto" and text_prompt and sam3_avail:
            report["roto"] = _run_roto_sam3(
                records, text_prompt=text_prompt, obj_prompts=obj_prompts, out_p=out_p, device=resolved_dev, ref_frame=ref_frame
            )
        elif roto_backend == "auto" and text_prompt and sam2_avail and tf_avail:
            report["roto"] = _run_roto_grounded_sam2(
                records,
                text_prompt=text_prompt,
                out_p=out_p,
                sam_model=sam_model,
                cache_dir=cache_dir,
                device=resolved_dev,
                ref_frame=ref_frame,
                samurai_mode=use_samurai,
            )
        elif roto_backend == "auto" and mat_avail and init_mask and Path(init_mask).is_file():
            report["roto"] = _run_roto_matanyone(records, init_mask=init_mask, out_p=out_p, device=resolved_dev, ref_frame=ref_frame)
        elif not sam2_avail:
            report["roto"] = {
                "status": "UNKNOWN",
                "backend": roto_backend,
                "missing_deps": [m for m in ("torch", "sam2") if importlib.util.find_spec(m) is None],
                "reason": (
                    f"SAM 2.1 (`sam2`) unavailable in current environment (device={resolved_dev}). "
                    "Run on Colab GPU (sam2/sam3/samurai/sam2+matanyone) or use local scripts/object_clip.py (`birefnet`/`isnetis`/`grabcut`)."
                ),
                "recommended_sam_variant": f"sam2.1_hiera_{sam_model}",
                "available_matanyone": mat_ver,
            }
        else:
            if not obj_prompts:
                raise ValueError("SAM 2.1 roto requires at least one prompt (--box, --roi, --points, --prompts-json, or --objects)")
            report["roto"] = _run_roto_sam2(
                records,
                obj_prompts=obj_prompts,
                out_p=out_p,
                sam_model=sam_model,
                cache_dir=cache_dir,
                device=resolved_dev,
                samurai_mode=use_samurai,
                ref_frame=ref_frame,
            )

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=("mesh-track", "roto", "both"), default="mesh-track")
    parser.add_argument("--tracker-backend", choices=TRACKER_BACKENDS, default="auto", help="Mesh point tracker backend: auto|cotracker3|alltracker|spatracker2|pyrlk")
    parser.add_argument("--roto-backend", choices=ROTO_BACKENDS, default="auto", help="Temporal roto/matting backend: auto|sam2|sam3|grounded-sam2|samurai|matanyone|sam2+matanyone|birefnet+matanyone")
    parser.add_argument("--frames-dir", help="Directory of PNG frames or frames.json manifest")
    parser.add_argument("--roi", help="Target ROI as x,y,w,h (required for mesh-track/both; optional for roto if box/points/text-prompt provided)")
    parser.add_argument("--grid", default="6x6", help="Seed grid NxM for mesh-track (default: 6x6)")
    parser.add_argument("--ref-frame", type=int, default=0)
    parser.add_argument("--points", help="Positive prompt points x1,y1;x2,y2")
    parser.add_argument("--neg-points", help="Negative/exclusion prompt points x1,y1;x2,y2")
    parser.add_argument("--box", help="Prompt box x,y,w,h")
    parser.add_argument("--prompts-json", help="Multi-frame / multi-object prompts JSON path or inline JSON")
    parser.add_argument("--objects", help="Multi-object spec `name1:x,y,w,h;name2:x,y,w,h`")
    parser.add_argument("--text-prompt", help="Open-vocabulary text prompt for sam3 or grounded-sam2")
    parser.add_argument("--init-mask", help="Ref-frame binary mask PNG for MatAnyone video matting")
    parser.add_argument("--birefnet-model", help="BiRefNet-ToonOut ONNX path for birefnet+matanyone cascade")
    parser.add_argument("--sam-model", choices=("tiny", "small"), default="tiny")
    parser.add_argument("--samurai", action="store_true", help="Enable SAMURAI Kalman motion-aware tracking & jump gating")
    parser.add_argument("--fps", type=float, default=24000 / 1001)
    parser.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--fp16", action="store_true", default=True)
    parser.add_argument("--out-dir", help="Output directory for mesh_track.json and masks")
    parser.add_argument("--force", action="store_true")
    agent_io.add_compact_arg(parser)
    agent_io.add_schema_arg(parser)

    if argv is None and os.environ.get("ASS_WORKER_ARGS"):
        try:
            parsed_env = json.loads(os.environ["ASS_WORKER_ARGS"])
        except json.JSONDecodeError as exc:
            return agent_io.emit_error("invalid_worker_args", f"Malformed ASS_WORKER_ARGS JSON: {exc}")
        if not isinstance(parsed_env, list):
            return agent_io.emit_error("invalid_worker_args", "ASS_WORKER_ARGS must be a JSON array of CLI strings")
        argv = [str(x) for x in parsed_env]
    args = parser.parse_args(argv)
    if args.schema:
        return agent_io.emit_schema(MESH_ROTO_SCHEMA, compact=args.compact)
    if not args.frames_dir or not args.out_dir:
        return agent_io.emit_error(
            "missing_required_arguments",
            "--frames-dir and --out-dir are required",
            field_path="$",
            schema_cmd="python3 scripts/colab_workers/mesh_track_roto_worker.py --schema",
        )
    if args.task in ("mesh-track", "both") and not args.roi:
        return agent_io.emit_error(
            "missing_required_arguments",
            "--roi is required when --task is mesh-track or both",
            field_path="roi",
            schema_cmd="python3 scripts/colab_workers/mesh_track_roto_worker.py --schema",
        )
    try:
        rep = run_mesh_track_roto(
            task=args.task,
            frames_dir=args.frames_dir,
            roi=args.roi,
            out_dir=args.out_dir,
            tracker_backend=args.tracker_backend,
            roto_backend=args.roto_backend,
            grid=args.grid,
            ref_frame=args.ref_frame,
            points=args.points,
            neg_points=args.neg_points,
            box=args.box,
            prompts_json=args.prompts_json,
            objects=args.objects,
            text_prompt=args.text_prompt,
            init_mask=args.init_mask,
            birefnet_model=args.birefnet_model,
            sam_model=args.sam_model,
            samurai=args.samurai,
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
