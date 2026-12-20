# Mô Phỏng Bề Mặt Phức Tạp & Bám Bề Mặt FBF (Cong, Hình Cầu, Vải, Da Người)

## Quick-Start Hybrid 85/15 (Đọc 40 dòng đầu là đủ chạy)

> **Nguyên tắc tiết kiệm token**: Script lo ~85% công việc lặp bằng toán hình học phổ quát (`keyframe-select`, sàng lọc `suspect_frames` theo MAD, render Tầng 1 gọn). Agent chỉ tốn vision/output token soi và vá **~15% frame thật sự lệch** qua `--override-frames delta.json` (tuyệt đối không viết lại nguyên JSON 30 frame). Cần cờ chi tiết → `surface_warp.py <subcmd> --schema --compact`.

```bash
# 1. Đề xuất keyframe cực trị gọn (5–8 keyframes, 4–5 control_points/keyframe) + tự sàng lọc suspect_frames:
python3 scripts/surface_warp.py auto-ribbon --frames-dir frames/ --roi x,y,w,h \
  --control-points 5 --export-spline spline_kf.json --select-keyframes --force --compact
# (Hoặc rút gọn từ JSON ribbon/spline có sẵn:)
python3 scripts/surface_warp.py keyframe-select prop.json --min-keyframes 5 --max-keyframes 8 --output spline_kf.json --force --compact

# 2. Biên dịch spline_fbf -> đọc ngay trường "suspect_frames" và "zoom_audit_cmd" trong JSON --compact:
python3 scripts/surface_warp.py spline-fbf spec.json --output-ass cand.ass --force --compact

# 3. Visual QA 2 tầng (Tầng 1: 1–2 ảnh tổng gọn tile 320px -> Tầng 2: zoom 2× chỉ đúng suspect_frames):
python3 scripts/visual_evidence.py preview-burn cand.ass --video v.mkv --roi x,y,w,h \
  --all-unique-sheet qa_tier1.png --force --compact
# Chạy đúng lệnh `zoom_audit_cmd` trả về (ví dụ --audit-frames 57,102 --zoom 2 --crop-out qa_zoom2x.png)

# 4. Vá cục bộ CHỈ các frame lệch bằng delta JSON (2–5 frame, giữ nguyên 100% frame còn lại):
python3 scripts/surface_warp.py spline-fbf spec.json --override-frames delta.json --output-ass cand_v2.ass --force --compact
```

- **Mẫu `delta.json` tối thiểu**: `{"frames": [{"frame_index": 57, "control_points": [[x0,y0],[x1,y1],[x2,y2],[x3,y3]], "height_px": 48.0}]}`
- **Luật chọn bề mặt nhanh**: phẳng 4 góc → `motion_studio.py quad-to-ass3d`; trụ/cầu → `surface_warp.py project` (`cylinder`/`sphere`); vải/khăn/bề mặt cong FBF → **`spline_fbf` (ưu tiên số 1)**; nếp gấp sâu đa chiều → `mesh-track` + `adhere`. Công cụ chính: `scripts/surface_warp.py`, `scripts/motion_studio.py`, `scripts/colab_workers/mesh_track_roto_worker.py`.

---

## 1. Cây Quyết Định Chọn Mô Hình Bề Mặt (Stage 0)

| Đặc điểm bề mặt & chuyển động FBF | Tier | Lệnh chính | Lý do chọn |
|---|---|---|---|
| Phẳng, 4 góc nghiêng phối cảnh (bảng, màn hình, tường) | `planar_3d` | `motion_track.py --model homography` + `motion_studio.py quad-to-ass3d` | Nhẹ nhất; giữ font vector native (`\frx`/`\fry`/`\fax`) |
| Trụ / ống / chai / lon / cánh tay / băng rôn cuộn, xoay góc FBF | `cylindrical_3d` | `surface_warp.py project` (`"surface": "cylinder"`) | Chiếu 3D chuẩn `d=312.5` (khớp `libass`), tự cull mặt khuất, hỗ trợ `vector` hoặc `per-char` |
| Cầu / elip / bóng / mũ / má bầu / bóng bay, quay yaw/pitch/roll/nén giãn FBF | `spherical_3d` | `surface_warp.py project` (`"surface": "sphere"`) | Bảo toàn độ cong 2 trục, hỗ trợ `radius_x/y/z`, fade biên limb & shading Lambertian OKLab |
| Biến dạng 4×4 Bézier có keyframe tay (banner uốn, nhãn cong đổi dáng) | `bicubic_fbf` | `surface_warp.py project` (`"surface": "bicubic_fbf"`) | Nội suy lưới 4×4 **row-major `[row=v_idx][col=u_idx]`** (`[0][3]` = góc trên phải `u=1,v=0`, `[3][0]` = góc dưới trái `u=0,v=1`) + tự chẻ đoạn Bézier thích ứng |
| Lưới dày tùy ý $N_v \times N_u$ (khăn/cờ có sóng S-wave cục bộ, nếp gập nhiều đỉnh) | `dense_mesh` | `surface_warp.py project` (`"surface": "dense_mesh"`) | Nội suy `catmull_rom` C1 $O(1)$ hoặc `bilinear` qua lưới row-major `[v][u]` bất kỳ ($N_u=16\text{–}32, N_v=2\text{–}5$); không bị giới hạn 4×4 |
| Đường cong chữ FBF ít bậc tự do (3–5 điểm điều khiển/frame, chữ uốn trên vải tối/khăn/biển cong bất kỳ) | `spline_fbf` | `surface_warp.py spline-fbf` (hoặc `auto-ribbon --export-spline` → sửa tay frame lệch → `spline-fbf`) | **Ưu tiên số 1 cho Agent**: chỉ 3–5 điểm điều khiển/frame + `height_px` cố định, nội suy natural cubic / Bézier mịn không bao giờ ngoặt đầu chữ, dễ sửa tay 100% sau khi soi `all-unique-sheet` |
| Băng rôn / khăn / ruy-băng vẫy FBF (đề xuất tự động / mật độ cột dày) | `ribbon_fbf` | `surface_warp.py auto-ribbon` (`--export-spline`) → `surface_warp.py project` (`"surface": "ribbon_fbf"` hoặc `"spline_fbf"`) | Dùng `auto-ribbon` làm **bộ đề xuất (proposal generator)** xuất 4–5 `control_points` gọn + cờ `endpoint_bend_deg`/`center_drift_px` để Agent kiểm tra và sửa tay những frame lệch |
| Khối 3D phức tạp / áo giáp / mặt người / địa hình từ Depth Anything V2 hoặc Normal Map | `depth_mesh` | `colab_bridge.py run depth-surface` (hoặc `depth_png`) → `surface_warp.py project` (`"surface": "depth_mesh"`) | Tiêu thụ `ass-studio.surface-depth.v1` (`toward_camera_pos_z`, `nz > 0` hướng camera) hoặc `depth_png` cục bộ; tự cull mặt khuất/nghiêng gắt (`normal_cull_cos`) & đổ bóng Lambertian OKLab theo `dot(normal, light_dir)` |
| Da / vai / áo ít nhăn, không có nếp gấp sắc cắt ngang nét chữ | `mild_nonrigid` | `surface_warp.py mesh-track` → `surface_warp.py adhere` (`"mode": "per-char"` hoặc `"mls_rigid"`) | Jacobian cục bộ từng grapheme + advance thật từ `fontTools` (hoặc MLS rigid bảo toàn góc/tỷ lệ chữ không méo xiên); nhẹ hơn 5–10× `\p1` |
| Vải bay mạnh, cờ phấp phới, nếp gấp sâu cắt ngang nét chữ (Mocha PowerMesh / Lockdown) | `severe_nonrigid` | `surface_warp.py mesh-track` (hoặc Colab CoTracker3) → `surface_warp.py adhere` (`"mode": "delaunay"`, `"tps"`, hoặc `"mls_rigid"`) | `delaunay` piecewise-affine từng tam giác (`scipy` hoặc Bowyer-Watson thuần NumPy, bỏ tam giác có đỉnh che khuất chống co kéo qua nếp gấp) / TPS / Schaefer 2006 MLS Rigid/Similarity |

> **Cân bằng Agent-First & Tự động hóa có chừng mực**:
> - Dùng CLI tất định (`auto-ribbon`, `mesh-track`) cho **phần cơ khí lặp nhiều frame** (dedup nhịp `1s/2s/3s`, trích ribbon/lưới theo frame, chuẩn hóa chiều cao, xuất contact sheet) — **không** biến nó thành hộp đen 1-click.
> - **Agent quyết định & xử lý ngoại lệ**: tự quan sát cảnh bằng `visual_evidence.py ruler-crop` trước để chốt mô hình tối giản nhất (bảng phẳng 2D/zoom thì không ép dùng ribbon vải mềm); tự quyết bố cục chữ (`\N`), màu đè hòa vân nền, độ `\blur`, và tách đoạn tại frame nhảy cut (`whip_jump_frames`); luôn tự soi ảnh burn-in `libass` phóng 2× thay vì chỉ nhìn `quality_gate = PASS`.

---

## 2. Luồng Thực Hiện 7 Bước (S0 → S6)

### S0 — Chẩn đoán bề mặt tự động (`diagnose`) & trích frame
1. Trích frame gốc (giữ PTS thật) bằng `scripts/video_frames.py`.
2. Chạy chẩn đoán tự động Stage-0 để đo độ phẳng cel-shading, mật độ vân ảnh, biên độ chuyển động phi tuyến và cadence anime, đồng thời nhận định tuyến lệnh sẵn sàng chạy:
   ```bash
   python3 scripts/surface_warp.py diagnose \
     --frames-dir frames/ --roi 100,80,320,180 --surface-hint auto --compact
   ```
   - Trả về `routing.tier`, `routing.recommended_backend` (`local_cpu` / `alltracker_colab` / `cotracker3_colab` / `moge2_colab` / `matanyone_colab`), `routing.recommended_cadence`, `routing.shading_recommendation` (`cel-shadow` cho anime phẳng) và `routing.command_template`.
   - Nếu thiếu `cv2`/`numpy` cục bộ, `pixel_analysis_status` giữ nguyên `"UNKNOWN"` (không giả PASS) nhưng vẫn định tuyến chính xác theo `--surface-hint`.

### S1 — Thu thập chuyển động bề mặt
- **Nhánh tham số (`cylinder` / `sphere` / `bicubic_fbf` / `dense_mesh`)**:
  - Ghi keyframe `center`, `yaw_deg`, `pitch_deg`, `roll_deg`, `radius` (`radius_x/y/z`), `bend`, `scale_x/y`, `grid_4x4` hoặc `mesh_keyframes` (shape `(Nv, Nu, 2)` row-major).
  - Nếu cả vật thể còn dịch chuyển 2D (pan/zoom camera), chạy `scripts/motion_track.py` lấy `track.json` rồi gắn vào `"carrier_track_json"` để tách chuyển động mang (carrier) khỏi góc xoay bề mặt.
- **Nhánh đề xuất đường cong (`auto-ribbon` → sửa tay `spline_fbf` hoặc `ribbon_fbf`)**:
  ```bash
  python3 scripts/surface_warp.py auto-ribbon \
    --frames-dir frames/ --frames-json frames/frames.json \
    --range 0 48 --roi 120,80,640,320 \
    --mask-mode auto --extract-mode medial --trim-ends 0.06 --bridge-open-px 5 --timing-mode midpoint --cols 24 \
    --control-points 4 --export-spline spline_proposal.json \
    --height-mode regularized --max-height-ratio 1.20 \
    --paint-over --paint-over-ass patch.ass --slug curved_sign \
    --qa-sheet auto_ribbon_qa.png --distortion-heatmap --output auto_ribbon.json --force --compact
  ```
  - **Vòng lặp Agent-First chuẩn cho bề mặt cong/vẫy**: `auto-ribbon --export-spline spline_proposal.json` sinh bản đề xuất gọn 4–5 điểm điều khiển/frame (`ass-studio.spline-fbf.v1`) kèm cảnh báo hình học tổng quát (`endpoint_bend_deg`, `center_drift_px`). Agent biên dịch bằng `surface_warp.py spline-fbf`, kiểm **100% unique frames** qua `visual_evidence.py preview-burn --all-unique-sheet`, chỉ sửa tay 3–5 điểm điều khiển ở những frame bị lệch/gãy rồi biên dịch lại.
  - `--mask-mode`: hỗ trợ `auto` (tự cascade `external` nếu có `--mask-dir` → `bright-cloth` → `ink-band` → `source-text`), `bright-cloth`, `ink-band`, `source-text`, và `external` (đọc mask PNG hoặc `roto_manifest.json` từ SAM 2.1 / MatAnyone qua `--mask-dir`).
  - `--distortion-heatmap`: tô màu từng đoạn ribbon xanh→vàng→đỏ theo độ lệch chiều cao cục bộ + vẽ vạch UV chuẩn (`0, 0.25, 0.5, 0.75, 1.0`) trên QA sheet; header chữ đen nằm **PHÍA TRÊN** ô ảnh để không che mép trên.
  - `--extract-mode medial` (mặc định): trích trục giữa nội tại (Zhang-Suen thinning + đường trắc địa 2-pass Dijkstra + tia pháp tuyến full-res); dùng `--extract-mode columns` khi cần fallback cho banner nằm ngang thẳng trục.
  - `--timing-mode midpoint` (mặc định): chốt ranh giới chuyển frame tại trung điểm centisecond để tránh lỗi làm tròn 23.976fps trên `libass`.
  - Trường hợp chữ cong phức tạp trên nền nhiều họa tiết, có thể gọi Colab GPU `ocr_sr_sign_scan_worker.py --task curved-text --curved-backend deepsolo|hisam|paddle_poly` xuất thẳng `ass-studio.auto-ribbon.v1`.
- **Nhánh phi tuyến (`mild_nonrigid` / `severe_nonrigid`)**:
  - Chạy tracker CPU cục bộ có điều chuẩn ARAP bảo toàn độ dài cạnh + QA distortion heatmap:
    ```bash
    python3 scripts/surface_warp.py mesh-track \
      --frames-dir frames/ --roi 100,80,240,120 \
      --grid 6x6 --backend auto --smooth-window 3 --arap-iters 6 --arap-weight 0.35 \
      --cadence 2 --range 0 40 --qa-sheet mesh_qa.png --output mesh_track.json --compact
    ```
  - `--arap-iters` (Jacobi isometric/ARAP regularization, thử `4–10` cho vải bay mạnh): kéo phục hồi độ dài cạnh tam giác gần với frame tham chiếu mà không phá chuyển động thật, giảm mạnh `uv_stretch_p95` và triệt tiêu tự lật lưới (`jacobian_inversions_total`).
  - Kiểm tra trường `quality` và `quality_gate` (`PASS` / `WARN` / `FAIL` kèm `hints` hành động):
    - `min_visible_ratio < 0.65`, `jacobian_inversions_total > 0`, hoặc vải anime tô phẳng cel-shading di chuyển nhanh → chuyển sang Colab GPU (`mesh_track_roto_worker.py --tracker-backend alltracker|cotracker3|spatracker2` và/hoặc `--roto-backend matanyone|sam2`).
- **Nhánh 3D Depth / Surface Normals (`depth_mesh`)**:
  - Chạy Colab GPU `surface_depth_worker.py` với `--backend moge2` (tự ước lượng góc FOV thật `intrinsics.source="moge2_estimated"` + điểm 3D metric + pháp tuyến), `video_depth_anything` (độ sâu video nhất quán thời gian), `normalcrafter` (pháp tuyến video cho anime), `lotus2`, `depth_anything_v2`, hoặc `external_depth_png` cục bộ.
  - Bật `--temporal-stabilize global_roi` (hoặc `auto` / `cadence_median`) để khóa scale+shift theo ROI chống "thở" độ sâu giữa các frame; kiểm tra `quality.depth_temporal_jitter_rms` và `quality.normal_temporal_jitter_deg`.

### S2 — Chuẩn bị glyph & căn hệ tọa độ ROI/UV
- **Bẫy chết người đã gặp**: `text_to_ass_shape()` xuất glyph gần gốc `(0, 0)`, trong khi `mesh_track.json` lưu `src_points` ở tọa độ màn hình `(x, y, w, h)`. Nếu warp thẳng mà không căn, TPS sẽ ngoại suy xa ngoài lưới điều khiển và vặn nát chữ.
- `surface_warp.py adhere` tự động căn glyph vào ROI của lưới qua `"fit_mode"`:
  - `"fit"` (mặc định): giữ tỷ lệ, căn giữa vừa khít ROI (trừ `padding_px`).
  - `"center"`: giữ nguyên kích thước pixel, đặt tâm vào giữa ROI.
  - `"stretch"`: kéo khớp đúng khung `[x, y, w, h]` (dùng khi đã đo đúng `roi` bằng khung chữ gốc).
  - `"none"`: giữ nguyên tọa độ gốc (chỉ dùng khi `drawing` đã vẽ ở tọa độ màn hình).
- Nếu gọi trực tiếp `motion_studio.py tps-warp`, truyền thêm `"align_to_roi": "fit"` (và tùy chọn `"src_bbox": [x, y, w, h]`).

### S3 — Biến dạng / Chiếu bề mặt FBF
- **Bề mặt cong tham số, lưới dày & Depth/Normal 3D (`cylinder` / `sphere` / `bicubic_fbf` / `dense_mesh` / `ribbon_fbf` / `depth_mesh`)**:
  ```bash
  python3 scripts/surface_warp.py project spec_ribbon.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Tên sign khăn" --output report_project.json --compact
  ```
  - `render_mode: "vector"` (mặc định): xuất `\p1` đã chia đoạn Bézier thích ứng theo `max_curve_err` (mặc định `0.5 px`) và chặn cứng `max_cmds_per_frame <= 600`.
  - **Nén đường cong hậu warp (`"refit_bezier": true`)**: chạy bộ khớp cubic Bézier Schneider (1990) thuần Python sau khi warp (`refit_max_err: 0.6`, `refit_cusp_deg: 35.0`), giảm 30–65% số lệnh `\p1` mà vẫn giữ sắc góc nhọn/cusp của chữ — áp dụng cho cả `project` và `adhere` (`tps`/`mls_rigid`/`mls_similarity`/`delaunay`).
  - **Tự động chia chunk thống nhất (`auto_chunk: true`, mặc định)**: khi 1 chuỗi chữ dài vượt `max_cmds_per_frame`, tool tự tách các glyph thành nhiều event cân bằng **bảo toàn lỗ chữ** nhưng **tất cả đều warp qua cùng 1 bề mặt & UV layout gốc**.
  - Với `surface: "ribbon_fbf"`, truyền thẳng `"ribbon_json": "auto_ribbon.json"` (tự nạp luôn `frames` đã dedup cadence `start_ms..end_ms`!), tùy chọn `"fit_mode": "fit"`, `"v_scale": 0.72`, `"u_range": [0.06, 0.94]`, `"height_mode": "regularized"`, `"max_height_ratio": 1.18`, `"normal_mode": "perpendicular"`.
  - Với `surface: "dense_mesh"`, truyền `grid_mesh` hoặc `mesh_keyframes` shape `(Nv>=2, Nu>=2, 2)` row-major `[row=v_idx][col=u_idx]` (mặc định `"interp": "catmull_rom"`, hoặc `"bilinear"`).
  - Với `surface: "bicubic_fbf"`, `grid_4x4` và `grid_keyframes[].grid_4x4` **bắt buộc dùng bố cục row-major `[row=v_idx][col=u_idx]`**.
  - Với `surface: "depth_mesh"`, truyền `"depth_json"`, `"depth_frames"`, hoặc `"depth_png"`. Mặc định `"uv_mode": "auto"` dùng **tham số hóa cung trắc địa 3D (`geodesic`)** khi có `pts_3d` để không dồn méo chữ ở mép cong nghiêng sâu, và tự cắt bỏ quad bắc cầu nhảy độ sâu nền/tiền cảnh (`"depth_jump_thresh": 0.12`). Hỗ trợ `normal_cull_cos` (mặc định `0.10`) và đổ bóng Lambertian OKLab (`"shading": true`).
  - `render_mode: "per-char"`: giữ font native, tính Jacobian cục bộ từng grapheme (advance thật qua `fontTools`), tự fade `\alpha` khi tiến sát viền limb và cull khi `nz_cam > cull_nz_threshold` (hoặc `nz < normal_cull_cos` với `depth_mesh`).
- **Bề mặt phi tuyến (`delaunay` / `tps` / `mls_rigid` / `mls_similarity` / `per-char`)**:
  ```bash
  python3 scripts/surface_warp.py adhere spec_adhere.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Áo bay cảnh 03" --output report_adhere.json --compact
  ```
  - `mode: "delaunay"` (kiểu Mocha PowerMesh / Lockdown): tam giác hóa Delaunay trên `src_points` (`scipy` hoặc Bowyer-Watson thuần NumPy), nội suy barycentric piecewise-affine, bỏ qua tam giác có đỉnh che khuất (`visibility`); báo cáo `delaunay_stats` + `quality_gate`.
  - `mode: "mls_rigid"` (Schaefer et al., SIGGRAPH 2006) bảo toàn tuyệt đối khoảng cách và góc cục bộ trên lưới điểm mà không làm kéo xiên/méo nét chữ; `"mls_similarity"` cho phép phóng/thu đồng đều cục bộ (`mls_alpha`, mặc định `1.0`).
  - **Với `spline-fbf` (`surface: "spline_fbf"`)**:
    ```bash
    python3 scripts/surface_warp.py spline-fbf spec_spline.json \
      --template-ass master.ass --output-ass candidate.ass \
      --fold-title "Tên sign cong" --output report_spline.json --compact
    ```
    Chỉ cần 3–5 `control_points` mỗi frame/keyframe (hỗ trợ nội suy keyframe, `spline_basis: "natural_cubic" | "bezier"`, `height_px` + `lock_shot_height: true`, `anchor: "center" | "left" | "right" | float`, `scale_mode: "uniform_height" | "fit_arc"`, chạy được cả `render_mode: "vector"` và `"per-char"`).
- Tra schema đầy đủ trước khi viết spec:
  - `python3 scripts/surface_warp.py diagnose --schema --compact`
  - `python3 scripts/surface_warp.py spline-fbf --schema --compact`
  - `python3 scripts/surface_warp.py auto-ribbon --schema --compact`
  - `python3 scripts/surface_warp.py mesh-track --schema --compact`
  - `python3 scripts/surface_warp.py project --schema --compact`
  - `python3 scripts/surface_warp.py adhere --schema --compact`
  - `python3 scripts/surface_warp.py shade-fbf --schema --compact`

### S4 — Bù sáng / Bóng nếp gấp FBF & Anime Cel-Shadow
- **Với `cylinder`/`sphere`/`depth_mesh`**: bật `"lambert_shading": true` (hoặc `"shading": true`), `"ambient": 0.45`, `"base_color_rgb": [R, G, B]`, `"light_dir": [lx, ly, lz]` ngay trong `project`.
- **Với vải/da có nếp gấp sáng tối đổi theo frame**: dùng `shade-fbf` (hoặc nhúng block `"fold_shading"` trong spec `adhere`):
  ```bash
  python3 scripts/surface_warp.py shade-fbf spec_shade.json \
    --output-ass shade.ass --output report_shade.json --compact
  ```
  - `mode: "cel-shadow"` (**khuyên dùng cho anime phẳng**): lượng tử hóa độ sáng ROI thành 2–3 tầng bóng anime sắc nét (`cel_levels: 2|3`, k-means 1D tất định), viền cứng nhẹ (`cel_blur: 0.6`), giao với chữ đã warp (`shape_ops.py boolean` hoặc `\clip` fallback) và xuất màu OKLab tự nhiên thay vì dải gradient mềm.
  - `mode: "strip"`: chia `N` dải dọc/ngang, tự `cv2.inpaint` nếu cấp `text_mask_png`, biến điệu L trong OKLab, gộp dải liền kề gần màu.
  - `mode: "shadow-layer"`: tách contour vùng bóng tối từng frame, giao với `warped_drawings_by_time` rồi phủ `\alpha` + `\blur`.
  - Khi chạy kèm `--compact`, `shade-fbf` bỏ mảng `lines` thô trên stdout (chỉ trả `line_count` và `output_ass`; báo cáo JSON ghi qua `--output` vẫn giữ đủ).

### S5 — Xuất ASS an toàn & Tổ chức Actor/Fold
- Luôn xuất ra file **candidate** (`--output-ass`), **không** ghi đè file gốc. Khi có `--template-ass`, tool giữ nguyên BOM, newline, `[Script Info]` (`LayoutResX/Y`, `ScaledBorderAndShadow`), `[V4+ Styles]`, `[Fonts]`, và extradata không phải fold.
- Quy chuẩn nhãn mặc định (tương thích Track 3 `ass_organize.py`):
  - `Actor`: `SURF:<slug>.fill` (vector `\p1`), `SURF:<slug>.char` (per-char), `SURF:<slug>.shade` (OKLab strip), `SURF:<slug>.shadow` (shadow layer).
  - Fold group: `03_SURFACE` (nếu có `ass_organize.py` sẽ ghi Aegisub `_aegi_folddata` chuẩn; nếu chạy độc lập sẽ fallback comment-only an toàn).

### S6 — Kiểm chứng hiệu năng & Visual QA
1. Kiểm tra ngân sách lệnh `libass` (mục tiêu `max_cmd_count <= 600`; với **font brush tiếng Việt** nhiều nét gồ ghề/dấu tổ hợp, 1 chuỗi dài dễ chạm trần 600–1.000+ lệnh/frame gây lag seek hoặc bị cắt bớt):
   - **Tách theo từ/cụm ngắn**: render riêng từng từ hoặc từng dòng (mỗi event 1 `slug` con hoặc layer tách biệt) để mỗi polygon nằm gọn dưới `600 cmds/frame`.
   - **Nâng `max_curve_err`**: tăng từ `0.5` lên `0.8–1.5 px` (đặc biệt với nét chữ có `\blur` nhẹ) trước khi nâng `max_cmds_per_frame`.
   - **Ưu tiên `per-char`** khi độ cong không cắt ngang thân glyph.
   ```bash
   python3 scripts/libass_render.py candidate.ass --summary-stats
   python3 scripts/ass_optimize.py candidate.ass --output candidate_opt.ass --compact
   ```
2. Visual QA trên **100% unique frames** của shot bằng `visual_evidence.py preview-burn --all-unique-sheet --roi x,y,w,h --crop-out qa_all_unique.png` (hoặc `studio_pipeline.py visual-qa` cho frame chọn lọc); bất kỳ frame nào gãy/lệch đều sửa trực tiếp trên `control_points` của frame đó rồi burn kiểm lại.
3. Chạy `python3 scripts/ass_tools.py compare master.ass candidate.ass` để xác nhận không làm lệch dòng khác.

---

## 3. Checklist Nhanh Các Lỗi Thường Gặp

- [ ] Quên `LayoutResX/Y` hoặc `ScaledBorderAndShadow` khi copy sang file render tạm → sai phối cảnh 3D.
- [ ] Tắt adaptive subdivision khi nét thẳng cắt qua nếp gấp → chữ gãy khúc cứng.
- [ ] Chữ quá dày trên mặt cong có `per-char` nhưng quên `font` → dùng `char_advance_px` đều nhau làm lệch kerning.
- [ ] `mesh-track` báo `jacobian_inversions_total > 0` → lưới tự lật/cuộn; tăng `smooth_window`, giảm `fb_thresh`, hoặc chuyển sang CoTracker3 trên Colab.
- [ ] `project` bị `culled_count == frame_count` → `yaw_deg` / `pitch_deg` vượt quá 90° quay ra sau camera; kiểm tra dấu góc quay và `cull_nz_threshold`.
- [ ] `adhere` chạy với `text` + `font` nhưng đặt `fit_mode: "none"` → chữ nằm ở `(0, 0)` lệch khỏi ROI.
