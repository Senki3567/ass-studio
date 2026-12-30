# Offloading Heavy Neural Tasks to Google Colab (`colab_bridge.py`)

Local machines without an NVIDIA GPU run `libass`, `ffmpeg`, `ass_tools.py`, and `studio_pipeline.py` locally. Route all heavy neural workloads through `scripts/colab_bridge.py` (or the `ass_colab` MCP tool) via `google-colab-cli` (`colab`). When an interactive Colab browser/runtime connection is needed and the **`colab-mcp`** server is connected, use `open_colab_browser_connection` to attach cleanly.

## 1. Quota-Saving Policy (Mandatory Under GPU Rate Limits)

1. **Default to `--mode ephemeral` (`colab run`):** provisions a VM, executes, and **releases immediately** so idle runtimes never burn compute units.
2. **Use `--mode warm` (`colab start -s ass-gpu`) only** for back-to-back jobs in one session; always terminate afterward with `colab_bridge.py stop --session ass-gpu`.
3. **Default to `--gpu T4` + FP16 / lightweight ONNX**, with `--gpu none` (CPU runtime) when GPU quotas are throttled:
   - `SAM 2.1`: default to `tiny`/`small` instead of `large`.
   - `Qwen3-ForcedAligner-0.6B` & `CoTracker3`: run FP16 on T4; `mesh-track` and `ocr-sr` also have local CPU fallbacks.
4. **Cache weights on Google Drive (`$ASS_STUDIO_COLAB_CACHE`, default `/content/drive/MyDrive/ass_studio_cache/models`):** avoids re-downloading multi-GB checkpoints on every fresh VM.

---

## 2. Worker Map & Local Handoff Contracts

| Worker (`colab_bridge.py run <worker>`) | Underlying Script | Primary Role | Output Returned Locally |
|---|---|---|---|
| `audio` | `colab_workers/audio_align_worker.py` | BGM separation (`MelBandRoformer`) → `Silero VAD` → `Qwen3-ForcedAligner-0.6B` + `pyannote` (`advisory_only`) | `audio_evidence.json` (timing anchors; **never** auto-overwrite `Actor`) |
| `mesh-track` | `colab_workers/mesh_track_roto_worker.py` | Seed $N \times M$ grid tracking cloth/skin via `CoTracker3` FP16 (CPU fallback: `cv2` PyrLK) | `mesh_track.json` → feeds directly into `motion_studio.py tps-warp` / `per-char-warp` |
| `roto` | `colab_workers/mesh_track_roto_worker.py` | `SAM 2.1` / `SAM 3` (`--text-prompt`) / `Grounded-SAM2` / `SAMURAI` (Kalman) / `MatAnyone 2` & chains `sam2+matanyone` / `birefnet+matanyone` (supports `--neg-points`, `--prompts-json`, `--objects`) | `roto_manifest.json` + `masks/*.png` + `alphas/*.png` → `object_clip.py segment --backend masks` |
| `depth-surface` | `colab_workers/surface_depth_worker.py` | `Depth Anything V2` (Colab GPU) or local 8/16-bit depth PNGs (Blender/AE/Marigold/Metric3D) → point cloud + surface normals + `(Nv, Nu)` grid | `surface_depth.json` (`ass-studio.surface-depth.v1`) → feeds directly into `surface_warp.py project` (`surface: "depth_mesh"`) |
| `ocr-sr` | `colab_workers/ocr_sr_sign_scan_worker.py` | `AnimeJaNai` / `Real-CUGAN` ONNX-GPU strictly on `--crop-roi` strip before OCR | Upscaled crops → `ocr_worker.py` |
| `sign-scan` | `colab_workers/ocr_sr_sign_scan_worker.py` | Scan scene-cut frames (`comic-text-detector` / `PP-OCRv5`) | `sign_candidates.json` |
| `curved-text` | `colab_workers/ocr_sr_sign_scan_worker.py` | Extract curved-text polygons (`DeepSolo` / `Hi-SAM` / `PaddleOCR poly`) into ribbons | `curved_text_ribbons.json` (`ass-studio.auto-ribbon.v1`) |
| `param-opt` | `colab_workers/param_opt_worker.py` | Nelder-Mead optimization of `\pos`, `\fscx/y`, `\frz`, `\blur` against `libass` | Optimized tags + `dx/dy`, `IoU`, `deltaE` residuals |
| `embed` | `colab_embed_worker.py` | `FontDNA-V2` + `seproDev/fontrec` FP16 embeddings (optional `--with-dino` for DINOv2) | `.npz` → `font_db.py import-embeddings` |
| `font-vlm` | `colab_workers/font_vlm_enrich_worker.py` | `Qwen3-VL-8B` / `32B-FP8` / `gemini` multimodal font-sheet enrichment | `vlm_enrichment.jsonl` → `font_db.py import-vlm-enrichment` |
| `vector` | `colab_vector_worker.py` | `StarVector-1B` image-to-SVG tracing | `.svg` |

### `ass-studio.surface-depth.v1` Contract (`depth-surface`)

- **Normal Convention (`normal_convention: "toward_camera_pos_z"`):** screen coordinates `+x` right, `+y` down; camera-facing surfaces have `nz > 0` (`dot(n, (0,0,1)) > 0`; front hemisphere apex normal is `(0, 0, +1)`).
- **Key Fields:** `schema`, `normal_convention`, `backend` (`depth_anything_v2` | `external_depth_png`), `video_width`, `video_height`, `play_res_x`, `play_res_y`, `intrinsics` (`fx, fy, cx, cy`), `grid_shape` (`[Nv, Nu]` row-major `[v][u]`), `roi` (`[x, y, w, h]`), `frames[]` (`frame_index`, `time_ms`, `end_ms`, `pts_2d` in PlayRes, `pts_3d`, `normals`, `depth_grid`, `visibility`).
- **`--depth-convention`:** `auto` selects `disparity` for `Depth-Anything-V2-{Small,Base,Large}-hf` (higher value = closer, inverted via `1/Z`) and `depth` for `Metric` models or external depth PNGs.

---

## 3. Quick Reference Commands

```bash
python3 scripts/colab_bridge.py status --usage --compact
python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run --compact -- --frames-dir frames/ --roi 100,80,240,120 --out-dir mesh_out/
python3 scripts/colab_bridge.py run depth-surface --mode ephemeral --gpu T4 --dry-run --compact -- --frames-dir frames/ --roi 100,80,320,180 --grid 12x8 --play-res 1920x1080 --out-json surface_depth.json
python3 scripts/colab_workers/surface_depth_worker.py --backend external_depth_png --depth-dir depth_pngs/ --roi 100,80,320,180 --grid 12x8 --play-res 1920x1080 --out-json surface_depth.json --normal-preview-dir normals_qa/ --compact
python3 scripts/colab_bridge.py run embed --mode ephemeral --gpu T4 --dry-run --compact -- --specimens-dir work/specimens/ --out-dir work/embeds/
python3 scripts/colab_bridge.py run font-vlm --mode ephemeral --gpu T4 --dry-run --compact -- --sheets-dir work/vlm_sheets/ --out-jsonl work/vlm_enrichment.jsonl
python3 scripts/colab_bridge.py start --session ass-gpu --gpu T4 --compact
python3 scripts/colab_bridge.py stop --session ass-gpu --compact
```
