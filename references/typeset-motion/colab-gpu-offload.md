# Đẩy Tác Vụ Nặng Lên Google Colab (`colab_bridge.py`)

Máy local không có NVIDIA GPU chỉ chạy `libass`, `ffmpeg`, `ass_tools.py`, `studio_pipeline.py`. Toàn bộ tác vụ neural nặng đẩy qua `scripts/colab_bridge.py` bằng `google-colab-cli` (`colab`).

## 1. Chính Sách Tiết Kiệm Quota (Bắt Buộc Khi GPU Mạnh Bị Bóp)

1. **Mặc định dùng `--mode ephemeral` (`colab run`):** tự cấp phát VM, chạy xong **giải phóng ngay**, không quên treo máy đốt compute units.
2. **Chỉ dùng `--mode warm` (`colab start -s ass-gpu`)** khi cần chạy liên tiếp nhiều job trong 1 phiên; xong việc **phải** chạy `colab_bridge.py stop --session ass-gpu`.
3. **Mặc định `--gpu T4` + FP16 / ONNX nhẹ**, kèm `--gpu none` (CPU runtime) khi GPU bị giới hạn nặng:
   - `SAM 2.1`: mặc định `tiny`/`small` thay vì `large`.
   - `Qwen3-ForcedAligner-0.6B` & `CoTracker3`: chạy FP16 trên T4; riêng `mesh-track` và `ocr-sr` có fallback CPU chạy được ngay tại máy local.
4. **Cache weights lên Google Drive (`$ASS_STUDIO_COLAB_CACHE`, mặc định `/content/drive/MyDrive/ass_studio_cache/models`):** tránh tải lại nhiều GB model mỗi lần mở VM.

---

## 2. Bản Đồ Worker & Đầu Ra Nối Thẳng Về Local

| Worker (`colab_bridge.py run <worker>`) | Script gốc | Vai trò chính | Output trả về local |
|---|---|---|---|
| `audio` | `colab_workers/audio_align_worker.py` | Tách BGM (`MelBandRoformer`) → `Silero VAD` → `Qwen3-ForcedAligner-0.6B` + `pyannote` (`advisory_only`) | `audio_evidence.json` (neo timing, **cấm** tự ghi đè `Actor`) |
| `mesh-track` | `colab_workers/mesh_track_roto_worker.py` | Gieo lưới $N \times M$ track vải/da bằng `CoTracker3` FP16 (fallback CPU `cv2` PyrLK) | `mesh_track.json` → ăn thẳng vào `motion_studio.py tps-warp` / `per-char-warp` |
| `roto` | `colab_workers/mesh_track_roto_worker.py` | `SAM 2.1` / `SAM 3` (`--text-prompt`) / `Grounded-SAM2` / `SAMURAI` (Kalman) / `MatAnyone 2` & chuỗi `sam2+matanyone` / `birefnet+matanyone` (hỗ trợ `--neg-points`, `--prompts-json`, `--objects`) | `roto_manifest.json` + `masks/*.png` + `alphas/*.png` → `object_clip.py segment --backend masks` |
| `depth-surface` | `colab_workers/surface_depth_worker.py` | `Depth Anything V2` (Colab GPU) hoặc PNG depth 8/16-bit local (Blender/AE/Marigold/Metric3D) → point cloud + surface normals + lưới `(Nv, Nu)` | `surface_depth.json` (`ass-studio.surface-depth.v1`) → ăn thẳng vào `surface_warp.py project` (`surface: "depth_mesh"`) |
| `ocr-sr` | `colab_workers/ocr_sr_sign_scan_worker.py` | `AnimeJaNai` / `Real-CUGAN` ONNX-GPU chỉ trên dải crop `--crop-roi` trước OCR | Ảnh crop nét → `ocr_worker.py` |
| `sign-scan` | `colab_workers/ocr_sr_sign_scan_worker.py` | Quét frame cắt cảnh (`comic-text-detector` / `PP-OCRv5`) | `sign_candidates.json` |
| `curved-text` | `colab_workers/ocr_sr_sign_scan_worker.py` | Tách đa giác chữ uốn cong (`DeepSolo` / `Hi-SAM` / `PaddleOCR poly`) thành ribbon | `curved_text_ribbons.json` (`ass-studio.auto-ribbon.v1`) |
| `param-opt` | `colab_workers/param_opt_worker.py` | Nelder-Mead tối ưu `\pos`, `\fscx/y`, `\frz`, `\blur` bằng `libass` | Tag tối ưu + sai số `dx/dy`, `IoU`, `deltaE` |
| `embed` / `vector` | `colab_embed_worker.py` / `colab_vector_worker.py` | FontDNA-V2 + DINOv2 / StarVector-1B | `.npz` / `.svg` |

### Hợp đồng `ass-studio.surface-depth.v1` (`depth-surface`)

- **Quy ước pháp tuyến (`normal_convention: "toward_camera_pos_z"`):** hệ màn hình `+x` phải, `+y` xuống, mặt hướng về camera có `nz > 0` (`dot(n, (0,0,1)) > 0`; đỉnh bán cầu trước mặt có normal `(0, 0, +1)`).
- **Trường chính:** `schema`, `normal_convention`, `backend` (`depth_anything_v2` | `external_depth_png`), `video_width`, `video_height`, `play_res_x`, `play_res_y`, `intrinsics` (`fx, fy, cx, cy`), `grid_shape` (`[Nv, Nu]` row-major `[v][u]`), `roi` (`[x, y, w, h]`), `frames[]` (`frame_index`, `time_ms`, `end_ms`, `pts_2d` theo PlayRes, `pts_3d`, `normals`, `depth_grid`, `visibility`).
- **Quy ước `--depth-convention`:** `auto` chọn `disparity` cho `Depth-Anything-V2-{Small,Base,Large}-hf` (giá trị cao = gần, nghịch đảo bằng phép `1/Z`) và `depth` cho bản `Metric` hoặc PNG ngoại.

---

## 3. Lệnh Tham Khảo Nhanh

```bash
python3 scripts/colab_bridge.py status --usage --compact
python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run --compact -- --frames-dir frames/ --roi 100,80,240,120 --out-dir mesh_out/
python3 scripts/colab_bridge.py run depth-surface --mode ephemeral --gpu T4 --dry-run --compact -- --frames-dir frames/ --roi 100,80,320,180 --grid 12x8 --play-res 1920x1080 --out-json surface_depth.json
python3 scripts/colab_workers/surface_depth_worker.py --backend external_depth_png --depth-dir depth_pngs/ --roi 100,80,320,180 --grid 12x8 --play-res 1920x1080 --out-json surface_depth.json --normal-preview-dir normals_qa/ --compact
python3 scripts/colab_bridge.py start --session ass-gpu --gpu T4 --compact
python3 scripts/colab_bridge.py stop --session ass-gpu --compact
```
