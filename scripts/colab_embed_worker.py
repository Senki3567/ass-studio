#!/usr/bin/env python3
"""
Colab GPU worker script: computes FontDNA-V2 (256-D mixed & upper + category/style),
FontRec (512-D Latin & JA embeddings via seproDev/fontrec PyTorch FP16 or
luudanmatcuoi/fontrec-onnx fallback), and optional DINOv2-small (384-D) from specimens.zip.

All heavy/non-stdlib ML imports are lazy inside functions so `--help`, `--schema`,
and `py_compile` succeed on lean Python environments with zero GPU/ML dependencies.

Usage on Colab VM:
  python3 colab_embed_worker.py <specimens.zip> <embeddings.npz> [options]
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Sequence

DNA_CAT_LABELS = ("serif", "sans-serif", "display", "handwriting", "monospace")
FONTREC_H, FONTREC_W = 128, 512
FONTREC_DIM = 512
FONTREC_TORCH_REPO = "seproDev/fontrec"
FONTREC_ONNX_REPO = "luudanmatcuoi/fontrec-onnx"
FONTREC_ONNX_FILES = {
    "fp16": "fontrec_fp16.onnx",
    "q8": "fontrec_q8.onnx",
}

EMBED_WORKER_SCHEMA: dict[str, Any] = {
    "schema": "ass-studio.cli-schema.v1",
    "command": "colab_embed_worker.py",
    "output_schema": "ass-studio.font-embeddings.v1",
    "positional_args": ["specimens_zip", "embeddings_npz"],
    "optional_flags": [
        "--no-fontrec",
        "--fontrec-backend {auto,torch,onnx}",
        "--fontrec-variant {fp16,q8}",
        "--with-dino",
        "--batch-size <int>",
        "--drive-cache <dir>",
        "--schema",
    ],
    "npz_keys": [
        "uids",
        "dna_mixed",
        "dna_upper",
        "dna_cat",
        "dna_style",
        "fontrec_latin",
        "fontrec_ja",
        "dino (optional, with --with-dino)",
    ],
    "minimal_example": "python3 scripts/colab_embed_worker.py specimens.zip embeddings.npz --fontrec-backend auto --fontrec-variant fp16",
}


def _configure_drive_cache(drive_cache: str | None) -> str | None:
    if not drive_cache:
        return None
    cache_path = Path(drive_cache).expanduser()
    try:
        cache_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"WARN: could not create --drive-cache {cache_path}: {exc}", file=sys.stderr, flush=True)
        return None
    hf_home = str(cache_path)
    hub_dir = str(cache_path / "hub")
    os.environ["HF_HOME"] = hf_home
    os.environ["HUGGINGFACE_HUB_CACHE"] = hub_dir
    try:
        Path(hub_dir).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    print(f"Using HF cache: {hub_dir}", flush=True)
    return hub_dir


def _pil_to_dna_tensor(im: Any, real_w: int) -> tuple[Any, int]:
    import numpy as np

    h = 40
    w_pad = min(320, ((real_w + 7) // 8) * 8)
    canvas = np.full((h, w_pad), 255.0, dtype=np.float32)
    arr = np.array(im.convert("L"), dtype=np.float32)
    w_copy = min(w_pad, arr.shape[1])
    canvas[:, :w_copy] = arr[:, :w_copy]
    x = canvas / 255.0
    x = (x - x.mean()) / (x.std() + 1e-4)
    return x, max(1, w_copy // 8)


def _fontrec_windows(img: Any) -> list[Any]:
    """Scale RGB uint8 crop to H=128, rotate tall vertical crops 90° CCW, pad or slice W=512 windows.

    Matches `seproDev/fontrec` `windows()` exactly.
    """
    import numpy as np

    arr = np.asarray(img, dtype=np.uint8)
    if arr.ndim == 2:
        arr = np.repeat(arr[..., None], 3, axis=2)
    elif arr.shape[2] == 4:
        arr = arr[..., :3]
    arr = np.ascontiguousarray(arr)
    if arr.shape[0] > 1.4 * arr.shape[1]:
        arr = np.ascontiguousarray(np.rot90(arr))
    h, w = arr.shape[:2]
    if h <= 0 or w <= 0:
        return []
    nw = max(1, round(w * FONTREC_H / h))
    try:
        import cv2  # type: ignore

        interp = cv2.INTER_AREA if h > FONTREC_H else cv2.INTER_CUBIC
        resized = cv2.resize(arr, (nw, FONTREC_H), interpolation=interp)
    except ImportError:
        from PIL import Image

        resampling = getattr(Image, "Resampling", Image)
        pil_interp = resampling.LANCZOS if h > FONTREC_H else resampling.BICUBIC
        resized = np.asarray(Image.fromarray(arr, mode="RGB").resize((nw, FONTREC_H), pil_interp), dtype=np.uint8)

    if nw <= FONTREC_W:
        out = np.empty((FONTREC_H, FONTREC_W, 3), dtype=np.uint8)
        border = np.concatenate([resized[0], resized[-1], resized[:, 0], resized[:, -1]], axis=0)
        out[:] = border.mean(axis=0).astype(np.uint8)
        out[:, :nw] = resized
        return [out]
    n = math.ceil((nw - FONTREC_W) / (FONTREC_W // 2)) + 1
    return [np.ascontiguousarray(resized[:, x : x + FONTREC_W]) for x in np.linspace(0, nw - FONTREC_W, n).astype(int)]


def _l2_normalize_np(vec: Any) -> Any:
    import numpy as np

    v = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(v))
    if not math.isfinite(norm) or norm < 1e-8:
        return np.zeros_like(v, dtype=np.float32)
    return v / norm


def _load_fontrec_torch(cache_dir: str | None) -> tuple[Any, str]:
    """Load `seproDev/fontrec` PyTorch model in FP16-capable eval mode."""
    import importlib.util
    import timm  # type: ignore
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    from huggingface_hub import hf_hub_download
    from safetensors import safe_open

    device = "cuda" if torch.cuda.is_available() else "cpu"
    weights_path = hf_hub_download(FONTREC_TORCH_REPO, "model.safetensors", cache_dir=cache_dir)
    # Try upstream fontrec.py first; fall back to exact inline Embedder if optional deps (e.g. fontTools) are absent.
    try:
        py_path = hf_hub_download(FONTREC_TORCH_REPO, "fontrec.py", cache_dir=cache_dir)
        spec = importlib.util.spec_from_file_location("_upstream_fontrec", py_path)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            model = mod.load_model(weights_path, device=device)
            return model, device
    except Exception as exc:
        print(f"WARN: upstream fontrec.py import failed ({exc}); using inline Embedder", file=sys.stderr, flush=True)

    class _FontRecEmbedder(nn.Module):
        def __init__(self, backbone: str, dim: int):
            super().__init__()
            self.backbone = timm.create_model(backbone, pretrained=False, num_classes=0, global_pool="")
            self.proj = nn.Linear(self.backbone.num_features, dim, bias=False)
            self.bn = nn.BatchNorm1d(dim)
            self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1) * 255, persistent=False)
            self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1) * 255, persistent=False)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            x = (x.permute(0, 3, 1, 2).float() - self.mean) / self.std
            f = self.backbone.forward_features(x).float().mean(dim=(2, 3))
            return F.normalize(self.bn(self.proj(f)), dim=1)

    with safe_open(weights_path, "pt") as f:
        cfg = json.loads(f.metadata()["config"])
        model = _FontRecEmbedder(**cfg)
        model.load_state_dict({k: f.get_tensor(k) for k in f.keys()})
    return model.to(device).eval(), device


def _load_fontrec_onnx(variant: str, cache_dir: str | None) -> tuple[Any, str, str, int | None]:
    """Load `luudanmatcuoi/fontrec-onnx` session."""
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download

    filename = FONTREC_ONNX_FILES.get(variant, FONTREC_ONNX_FILES["fp16"])
    model_path = hf_hub_download(FONTREC_ONNX_REPO, filename, cache_dir=cache_dir)
    avail = ort.get_available_providers()
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if "CUDAExecutionProvider" in avail else ["CPUExecutionProvider"]
    sess = ort.InferenceSession(model_path, providers=providers)
    inp = sess.get_inputs()[0]
    out = sess.get_outputs()[0]
    fixed_bs = inp.shape[0] if (inp.shape and isinstance(inp.shape[0], int) and inp.shape[0] > 0) else None
    return sess, inp.name, out.name, fixed_bs


def _run_fontrec_embeddings(
    zf: zipfile.ZipFile,
    manifest: list[dict[str, Any]],
    *,
    backend: str,
    variant: str,
    batch_size: int,
    cache_dir: str | None,
) -> tuple[Any, Any, str]:
    """Compute `(fontrec_latin, fontrec_ja, used_backend)` float16 arrays."""
    import numpy as np
    from PIL import Image

    n = len(manifest)
    emb_latin = np.zeros((n, FONTREC_DIM), dtype=np.float16)
    emb_ja = np.zeros((n, FONTREC_DIM), dtype=np.float16)
    if n == 0:
        return emb_latin, emb_ja, "skipped_empty"

    # Decide backend
    used_backend = ""
    torch_model = None
    torch_device = "cpu"
    onnx_meta: tuple[Any, str, str, int | None] | None = None

    def _try_torch() -> bool:
        nonlocal torch_model, torch_device, used_backend
        import torch

        if backend == "auto" and not torch.cuda.is_available():
            return False
        torch_model, torch_device = _load_fontrec_torch(cache_dir)
        used_backend = f"torch:{torch_device}"
        return True

    def _try_onnx() -> bool:
        nonlocal onnx_meta, used_backend
        onnx_meta = _load_fontrec_onnx(variant, cache_dir)
        used_backend = f"onnx:{variant}"
        return True

    if backend == "torch":
        _try_torch()
    elif backend == "onnx":
        _try_onnx()
    else:
        try:
            if not _try_torch():
                print("CUDA unavailable; using FontRec ONNX fallback", flush=True)
                _try_onnx()
        except Exception as exc:
            print(f"WARN: FontRec torch backend failed ({exc}); falling back to ONNX ({variant})", file=sys.stderr, flush=True)
            _try_onnx()

    print(f"FontRec backend ready: {used_backend}", flush=True)

    # Stream windows per batch so peak RAM stays bounded (< ~200 MB even for 5k+ faces).
    def _embed_group(key: str, target: Any, fallback_card: bool) -> dict[str, int]:
        stats = {"faces_primary": 0, "faces_card_fallback": 0, "faces_missing": 0, "images": 0, "windows": 0, "bad_images": 0}
        img_sums: dict[tuple[int, int], Any] = {}
        buf: list[tuple[int, int, Any]] = []

        if torch_model is not None:
            import torch

            bs = max(1, int(batch_size))

            def _flush(chunk: list[tuple[int, int, Any]]) -> None:
                if not chunk:
                    return
                batch_np = np.stack([it[2] for it in chunk], axis=0)
                with torch.inference_mode():
                    inp_t = torch.from_numpy(batch_np).to(torch_device)
                    with torch.autocast(torch_device, dtype=torch.float16, enabled=(torch_device == "cuda")):
                        out_t = torch_model(inp_t)
                    out_np = out_t.float().cpu().numpy()
                for j, (fidx, img_i, _) in enumerate(chunk):
                    ik = (fidx, img_i)
                    if ik in img_sums:
                        img_sums[ik] += out_np[j]
                    else:
                        img_sums[ik] = out_np[j].astype(np.float32, copy=True)

        else:
            assert onnx_meta is not None
            sess, in_name, out_name, fixed_bs = onnx_meta
            bs = fixed_bs if fixed_bs is not None else max(1, int(batch_size))
            in_type = sess.get_inputs()[0].type
            cast_f32 = "float" in str(in_type).lower()

            def _flush(chunk: list[tuple[int, int, Any]]) -> None:
                if not chunk:
                    return
                batch_np = np.stack([it[2] for it in chunk], axis=0)
                if cast_f32:
                    batch_np = batch_np.astype(np.float32)
                out_np = sess.run([out_name], {in_name: batch_np})[0]
                for j, (fidx, img_i, _) in enumerate(chunk):
                    ik = (fidx, img_i)
                    if ik in img_sums:
                        img_sums[ik] += out_np[j]
                    else:
                        img_sums[ik] = out_np[j].astype(np.float32, copy=True)

        for fidx, m in enumerate(manifest):
            raw_paths = m.get(key) or []
            if isinstance(raw_paths, str):
                raw_paths = [raw_paths]
            paths: list[str] = []
            for p in raw_paths:
                if isinstance(p, str) and p:
                    paths.append(p)
                elif isinstance(p, (list, tuple)) and p and isinstance(p[0], str):
                    paths.append(p[0])
            used_fb = False
            if not paths and fallback_card and m.get("c"):
                paths = [str(m["c"])]
                used_fb = True
            if not paths:
                stats["faces_missing"] += 1
                continue
            face_imgs = 0
            for img_i, nm in enumerate(paths):
                try:
                    with Image.open(io.BytesIO(zf.read(nm))) as im:
                        wins = _fontrec_windows(im.convert("RGB"))
                except Exception as exc:
                    stats["bad_images"] += 1
                    print(f"WARN: skipping unreadable {key} image {nm!r} (face {fidx}): {exc}", file=sys.stderr, flush=True)
                    continue
                if not wins:
                    continue
                face_imgs += 1
                stats["images"] += 1
                stats["windows"] += len(wins)
                for w_arr in wins:
                    buf.append((fidx, img_i, w_arr))
                    if len(buf) >= bs:
                        _flush(buf)
                        buf.clear()
            if face_imgs > 0:
                if used_fb:
                    stats["faces_card_fallback"] += 1
                else:
                    stats["faces_primary"] += 1
            else:
                stats["faces_missing"] += 1

        if buf:
            _flush(buf)
            buf.clear()

        if not img_sums:
            return stats

        # Average normalized per-image vectors per face, then L2-normalize to float16
        face_sums: dict[int, Any] = {}
        for (fidx, _img_i), vec_sum in img_sums.items():
            vec = _l2_normalize_np(vec_sum)
            if float(np.linalg.norm(vec)) < 1e-6:
                continue
            if fidx in face_sums:
                face_sums[fidx] += vec
            else:
                face_sums[fidx] = vec.copy()
        for fidx, fvec in face_sums.items():
            normed = _l2_normalize_np(fvec)
            if np.isfinite(normed).all() and float(np.linalg.norm(normed)) > 0.1:
                target[fidx] = normed.astype(np.float16)
        return stats

    st_lat = _embed_group("fr", emb_latin, fallback_card=True)
    if st_lat["faces_card_fallback"] > 0:
        print(
            f"WARN: `fr` missing for {st_lat['faces_card_fallback']} face(s); fell back to `c` card PNG for fontrec_latin",
            file=sys.stderr,
            flush=True,
        )
    if st_lat["faces_missing"] > 0:
        print(
            f"WARN: `fr` and `c` missing for {st_lat['faces_missing']} face(s); fontrec_latin left as zeros",
            file=sys.stderr,
            flush=True,
        )
    st_ja = _embed_group("fr_ja", emb_ja, fallback_card=False)
    print(
        f"FontRec stats | latin: {st_lat['faces_primary']} ref / {st_lat['faces_card_fallback']} fb / {st_lat['faces_missing']} zero "
        f"({st_lat['images']} imgs, {st_lat['windows']} wins) | ja: {st_ja['faces_primary']} ref ({st_ja['images']} imgs)",
        flush=True,
    )
    return emb_latin, emb_ja, used_backend


def _resolve_argv(argv: Sequence[str] | None = None) -> list[str]:
    if argv is not None:
        return list(argv)
    raw = os.environ.get("ASS_WORKER_ARGS", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed ASS_WORKER_ARGS JSON: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValueError("ASS_WORKER_ARGS must be a JSON array of CLI strings")
        return [str(x) for x in parsed]
    if len(sys.argv) > 1:
        return list(sys.argv[1:])
    return []


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="colab_embed_worker.py",
        description="Compute FontDNA-V2, FontRec (Latin/JA 512-D), and optional DINOv2-small embeddings from specimens.zip.",
    )
    p.add_argument("specimens_zip", nargs="?", help="Input specimens.zip produced by font_db.py export-specimens")
    p.add_argument("embeddings_npz", nargs="?", help="Output embeddings.npz path")
    p.add_argument("--no-fontrec", action="store_true", help="Skip Stage B FontRec embedding extraction")
    p.add_argument("--fontrec-backend", choices=("auto", "torch", "onnx"), default="auto", help="FontRec runtime backend (default: auto)")
    p.add_argument("--fontrec-variant", choices=("fp16", "q8"), default="fp16", help="ONNX fallback variant (default: fp16)")
    p.add_argument("--with-dino", action="store_true", help="Also run legacy Stage C DINOv2-small (384-D) on specimen cards")
    p.add_argument("--batch-size", type=int, default=64, help="Inference batch size (default: 64)")
    p.add_argument("--drive-cache", default=None, help="Optional persistent cache dir (sets HF_HOME / HUGGINGFACE_HUB_CACHE)")
    p.add_argument("--schema", action="store_true", help="Print JSON schema + minimal example and exit 0")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    try:
        cli_args = _resolve_argv(argv)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 2

    parser = _build_parser()
    try:
        args = parser.parse_args(cli_args)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.schema:
        print(json.dumps(EMBED_WORKER_SCHEMA, indent=2, ensure_ascii=False), flush=True)
        return 0

    if not args.specimens_zip or not args.embeddings_npz:
        parser.print_usage(sys.stderr)
        return 2

    if args.batch_size <= 0:
        print("ERROR: --batch-size must be >= 1", file=sys.stderr, flush=True)
        return 2

    zip_path = Path(args.specimens_zip)
    out_npz = Path(args.embeddings_npz)
    if not zip_path.is_file():
        print(f"ERROR: specimens zip not found: {zip_path}", file=sys.stderr, flush=True)
        return 2

    t0 = time.perf_counter()
    cache_dir = _configure_drive_cache(args.drive_cache)

    import numpy as np
    import onnxruntime as ort
    from PIL import Image
    from huggingface_hub import hf_hub_download

    has_cuda = False
    try:
        import torch

        has_cuda = bool(torch.cuda.is_available())
    except ImportError:
        has_cuda = False
    print(f"CUDA: {has_cuda} | ORT providers: {ort.get_available_providers()}", flush=True)

    # 1. Load FontDNA-V2 ONNX
    dna_path = hf_hub_download("ClosedBrain/FontDNA-V2", "glyphdna.onnx", cache_dir=cache_dir)
    providers = (
        ["CUDAExecutionProvider", "CPUExecutionProvider"]
        if "CUDAExecutionProvider" in ort.get_available_providers()
        else ["CPUExecutionProvider"]
    )
    dna_sess = ort.InferenceSession(dna_path, providers=providers)

    fontrec_latin = None
    fontrec_ja = None
    dino_embs = None

    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        n = len(manifest)
        print(f"Loaded manifest: {n} faces", flush=True)

        uids = [m["face_uid"] for m in manifest]
        dna_mixed = np.zeros((n, 256), dtype=np.float16)
        dna_upper = np.zeros((n, 256), dtype=np.float16)
        dna_cat = [""] * n
        dna_style = [""] * n

        # --- Stage A: FontDNA-V2 ---
        def run_dna_batch(items: list[tuple[int, np.ndarray, int]], target_arr: np.ndarray, collect_meta: bool) -> None:
            accum: dict[int, list[np.ndarray]] = {}
            cats_acc: dict[int, list[np.ndarray]] = {}
            st_acc: dict[int, list[np.ndarray]] = {}
            bs = max(1, int(args.batch_size))
            for s in range(0, len(items), bs):
                chunk = items[s : s + bs]
                max_w = max(it[1].shape[1] for it in chunk)
                batch = np.zeros((len(chunk), 1, 40, max_w), dtype=np.float32)
                cols = np.zeros((len(chunk),), dtype=np.int64)
                for j, (_, arr, col) in enumerate(chunk):
                    batch[j, 0, :, : arr.shape[1]] = arr
                    cols[j] = col
                if collect_meta:
                    emb, st_l, cat_l = dna_sess.run(["emb", "style", "cat"], {"img": batch, "cols": cols})
                else:
                    emb = dna_sess.run(["emb"], {"img": batch, "cols": cols})[0]
                    st_l, cat_l = None, None
                emb = emb / np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-8)
                for j, (fidx, _, _) in enumerate(chunk):
                    accum.setdefault(fidx, []).append(emb[j])
                    if collect_meta and st_l is not None and cat_l is not None:
                        cats_acc.setdefault(fidx, []).append(cat_l[j])
                        st_acc.setdefault(fidx, []).append(st_l[j])
            for fidx, vecs in accum.items():
                mv = np.mean(vecs, axis=0).astype(np.float32)
                mv /= max(1e-8, float(np.linalg.norm(mv)))
                target_arr[fidx] = mv.astype(np.float16)
                if collect_meta and fidx in cats_acc:
                    cidx = int(np.argmax(np.mean(cats_acc[fidx], axis=0)))
                    dna_cat[fidx] = DNA_CAT_LABELS[cidx] if 0 <= cidx < len(DNA_CAT_LABELS) else ""
                    stp = 1.0 / (1.0 + np.exp(-np.clip(np.mean(st_acc[fidx], axis=0), -60, 60)))
                    dna_style[fidx] = json.dumps({"bold": round(float(stp[0]), 3), "italic": round(float(stp[1]), 3)})

        t_dna = time.perf_counter()
        m_items = []
        u_items = []
        for idx_i, m in enumerate(manifest):
            for nm, rw in m.get("m", []):
                with Image.open(io.BytesIO(zf.read(nm))) as im:
                    arr, col = _pil_to_dna_tensor(im, int(rw))
                m_items.append((idx_i, arr, col))
            for nm, rw in m.get("u", []):
                with Image.open(io.BytesIO(zf.read(nm))) as im:
                    arr, col = _pil_to_dna_tensor(im, int(rw))
                u_items.append((idx_i, arr, col))
        print(f"Prepared {len(m_items)} mixed + {len(u_items)} upper crops", flush=True)
        run_dna_batch(m_items, dna_mixed, collect_meta=True)
        run_dna_batch(u_items, dna_upper, collect_meta=False)
        print(f"FontDNA-V2 done in {time.perf_counter() - t_dna:.1f}s", flush=True)

        # --- Stage B: FontRec (512-D Latin & JA) ---
        if not args.no_fontrec:
            t_fr = time.perf_counter()
            fontrec_latin, fontrec_ja, used_fr = _run_fontrec_embeddings(
                zf,
                manifest,
                backend=args.fontrec_backend,
                variant=args.fontrec_variant,
                batch_size=min(args.batch_size, 32) if args.batch_size > 32 else args.batch_size,
                cache_dir=cache_dir,
            )
            print(f"FontRec ({used_fr}) done in {time.perf_counter() - t_fr:.1f}s", flush=True)
        else:
            print("FontRec skipped (--no-fontrec)", flush=True)

        # --- Stage C (optional): DINOv2-small (384-D) on 224x224 specimen cards ---
        if args.with_dino:
            import torch
            from transformers import AutoImageProcessor, AutoModel

            device = "cuda" if torch.cuda.is_available() else "cpu"
            t_dino = time.perf_counter()
            dino_embs = np.zeros((n, 384), dtype=np.float16)
            proc = AutoImageProcessor.from_pretrained("facebook/dinov2-small", cache_dir=cache_dir)
            model = AutoModel.from_pretrained("facebook/dinov2-small", cache_dir=cache_dir).to(device).eval()
            card_entries = [(idx_i, m["c"]) for idx_i, m in enumerate(manifest) if m.get("c")]
            bs = max(1, int(args.batch_size))
            with torch.no_grad():
                for s in range(0, len(card_entries), bs):
                    chunk = card_entries[s : s + bs]
                    imgs = []
                    for _, nm in chunk:
                        with Image.open(io.BytesIO(zf.read(nm))) as im:
                            imgs.append(im.convert("RGB"))
                    inp = proc(images=imgs, return_tensors="pt").to(device)
                    out = model(**inp).last_hidden_state[:, 0, :]
                    out = torch.nn.functional.normalize(out, dim=-1).cpu().numpy()
                    for j, (fidx, _) in enumerate(chunk):
                        dino_embs[fidx] = out[j].astype(np.float16)
            print(f"DINOv2-small done ({len(card_entries)} cards) in {time.perf_counter() - t_dino:.1f}s", flush=True)

    payload: dict[str, Any] = {
        "uids": np.array(uids, dtype=object),
        "dna_mixed": dna_mixed,
        "dna_upper": dna_upper,
        "dna_cat": np.array(dna_cat, dtype=object),
        "dna_style": np.array(dna_style, dtype=object),
    }
    if fontrec_latin is not None:
        payload["fontrec_latin"] = fontrec_latin
    if fontrec_ja is not None:
        payload["fontrec_ja"] = fontrec_ja
    if dino_embs is not None:
        payload["dino"] = dino_embs

    out_npz.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out_npz, **payload)
    print(
        f"Saved {out_npz} ({out_npz.stat().st_size / (1024 * 1024):.2f} MB, keys={sorted(payload)}) "
        f"in {time.perf_counter() - t0:.1f}s total",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
