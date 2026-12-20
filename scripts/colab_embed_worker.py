#!/usr/bin/env python3
"""
Colab GPU worker script: computes FontDNA-V2 (256-D mixed & upper + category/style)
and DINOv2-small (384-D high-res specimen aesthetic embedding) from specimens.zip.

Usage on Colab VM:
  python3 colab_embed_worker.py specimens.zip embeddings.npz
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Sequence

DNA_CAT_LABELS = ("serif", "sans-serif", "display", "handwriting", "monospace")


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


def main(argv: Sequence[str] | None = None) -> int:
    try:
        cli_args = _resolve_argv(argv)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if len(cli_args) < 2 or cli_args[0] in ("-h", "--help"):
        print("Usage: python3 colab_embed_worker.py <specimens.zip> <embeddings.npz>", file=sys.stderr)
        return 0 if (cli_args and cli_args[0] in ("-h", "--help")) else 2
    zip_path = Path(cli_args[0])
    out_npz = Path(cli_args[1])
    t0 = time.perf_counter()

    import numpy as np
    import onnxruntime as ort
    import torch
    from PIL import Image
    from huggingface_hub import hf_hub_download
    from transformers import AutoImageProcessor, AutoModel

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Device: {device} | ORT providers: {ort.get_available_providers()}", flush=True)

    # 1. Load FontDNA-V2 ONNX
    dna_path = hf_hub_download("ClosedBrain/FontDNA-V2", "glyphdna.onnx")
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if "CUDAExecutionProvider" in ort.get_available_providers() else ["CPUExecutionProvider"]
    dna_sess = ort.InferenceSession(dna_path, providers=providers)

    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        n = len(manifest)
        print(f"Loaded manifest: {n} faces", flush=True)

        uids = [m["face_uid"] for m in manifest]
        dna_mixed = np.zeros((n, 256), dtype=np.float16)
        dna_upper = np.zeros((n, 256), dtype=np.float16)
        dna_cat = [""] * n
        dna_style = [""] * n
        dino_embs = np.zeros((n, 384), dtype=np.float16)

        # --- Stage A: FontDNA-V2 ---
        def run_dna_batch(items: list[tuple[int, np.ndarray, int]], target_arr: np.ndarray, collect_meta: bool):
            accum: dict[int, list[np.ndarray]] = {}
            cats_acc: dict[int, list[np.ndarray]] = {}
            st_acc: dict[int, list[np.ndarray]] = {}
            bs = 64
            for s in range(0, len(items), bs):
                chunk = items[s:s + bs]
                max_w = max(it[1].shape[1] for it in chunk)
                batch = np.zeros((len(chunk), 1, 40, max_w), dtype=np.float32)
                cols = np.zeros((len(chunk),), dtype=np.int64)
                for j, (_, arr, col) in enumerate(chunk):
                    batch[j, 0, :, :arr.shape[1]] = arr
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
                im = Image.open(io.BytesIO(zf.read(nm)))
                arr, col = _pil_to_dna_tensor(im, int(rw))
                m_items.append((idx_i, arr, col))
            for nm, rw in m.get("u", []):
                im = Image.open(io.BytesIO(zf.read(nm)))
                arr, col = _pil_to_dna_tensor(im, int(rw))
                u_items.append((idx_i, arr, col))
        print(f"Prepared {len(m_items)} mixed + {len(u_items)} upper crops", flush=True)
        run_dna_batch(m_items, dna_mixed, collect_meta=True)
        run_dna_batch(u_items, dna_upper, collect_meta=False)
        print(f"FontDNA-V2 done in {time.perf_counter() - t_dna:.1f}s", flush=True)

        # --- Stage B: DINOv2-small (384-D) on 224x224 specimen cards ---
        t_dino = time.perf_counter()
        proc = AutoImageProcessor.from_pretrained("facebook/dinov2-small")
        model = AutoModel.from_pretrained("facebook/dinov2-small").to(device).eval()
        card_entries = [(idx_i, m["c"]) for idx_i, m in enumerate(manifest) if m.get("c")]
        bs = 64
        with torch.no_grad():
            for s in range(0, len(card_entries), bs):
                chunk = card_entries[s:s + bs]
                imgs = [Image.open(io.BytesIO(zf.read(nm))).convert("RGB") for _, nm in chunk]
                inp = proc(images=imgs, return_tensors="pt").to(device)
                out = model(**inp).last_hidden_state[:, 0, :]
                out = torch.nn.functional.normalize(out, dim=-1).cpu().numpy()
                for j, (fidx, _) in enumerate(chunk):
                    dino_embs[fidx] = out[j].astype(np.float16)
        print(f"DINOv2-small done ({len(card_entries)} cards) in {time.perf_counter() - t_dino:.1f}s", flush=True)

    np.savez_compressed(
        out_npz,
        uids=np.array(uids, dtype=object),
        dna_mixed=dna_mixed,
        dna_upper=dna_upper,
        dna_cat=np.array(dna_cat, dtype=object),
        dna_style=np.array(dna_style, dtype=object),
        dino=dino_embs,
    )
    print(f"Saved {out_npz} ({out_npz.stat().st_size / (1024*1024):.2f} MB) in {time.perf_counter() - t0:.1f}s total", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
