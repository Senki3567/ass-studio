# Mô Phỏng Bề Mặt Phức Tạp & Bám Bề Mặt FBF (Cong, Hình Cầu, Vải, Da Người)

Playbook end-to-end cho các sign đặt lên bề mặt có độ cong hoặc biến dạng thay đổi theo từng frame (FBF): chai/lon/trụ/tay áo (`cylinder`), bóng/mũ bảo hiểm/má/bóng bay (`sphere`), vải phấp phới/quần áo/da người nhăn nheo (`tps` / `per-char`).

Công cụ chính: `scripts/surface_warp.py` (kết hợp `scripts/motion_studio.py` và `scripts/colab_workers/mesh_track_roto_worker.py`).

---

## 1. Cây Quyết Định Chọn Mô Hình Bề Mặt (Stage 0)

| Đặc điểm bề mặt & chuyển động FBF | Tier | Lệnh chính | Lý do chọn |
|---|---|---|---|
| Phẳng, 4 góc nghiêng phối cảnh (bảng, màn hình, tường) | `planar_3d` | `motion_track.py --model homography` + `motion_studio.py quad-to-ass3d` | Nhẹ nhất; giữ font vector native (`\frx`/`\fry`/`\fax`) |
| Trụ / ống / chai / lon / cánh tay / băng rôn cuộn, xoay góc FBF | `cylindrical_3d` | `surface_warp.py project` (`"surface": "cylinder"`) | Chiếu 3D chuẩn `d=312.5` (khớp `libass`), tự cull mặt khuất, hỗ trợ `vector` hoặc `per-char` |
| Cầu / elip / bóng / mũ / má bầu / bóng bay, quay yaw/pitch/roll/nén giãn FBF | `spherical_3d` | `surface_warp.py project` (`"surface": "sphere"`) | Bảo toàn độ cong 2 trục, hỗ trợ `radius_x/y/z`, fade biên limb & shading Lambertian OKLab |
| Biến dạng 4×4 Bézier có keyframe tay (banner uốn, nhãn cong đổi dáng) | `bicubic_fbf` | `surface_warp.py project` (`"surface": "bicubic_fbf"`) | Nội suy lưới 4×4 theo thời gian + tự chẻ đoạn Bézier thích ứng |
| Da / vai / áo ít nhăn, không có nếp gấp sắc cắt ngang nét chữ | `mild_nonrigid` | `surface_warp.py mesh-track` → `surface_warp.py adhere` (`"mode": "per-char"`) | Jacobian cục bộ từng grapheme + advance thật từ `fontTools`; nhẹ hơn 5–10× `\p1` |
| Vải bay mạnh, cờ phấp phới, nếp gấp sâu cắt ngang nét chữ | `severe_nonrigid` | `surface_warp.py mesh-track` (hoặc Colab CoTracker3) → `surface_warp.py adhere` (`"mode": "tps"`) | Thin-Plate Spline + tự căn glyph vào ROI + tự chẻ `l` thành `b` qua nếp gấp |

---

## 2. Luồng Thực Hiện 7 Bước (S0 → S6)

### S0 — Phân loại bề mặt & trích frame
1. Trích frame gốc (giữ PTS thật) bằng `scripts/video_frames.py`.
2. Xem tối thiểu frame đầu / giữa / đỉnh biến dạng / cuối. Xác định:
   - Tier bề mặt theo bảng Mục 1.
   - Cadence footage anime (`1s`, `2s`, `3s`) để khóa nhịp biến dạng, tránh dư frame gây lag `libass`.

### S1 — Thu thập chuyển động bề mặt
- **Nhánh tham số (`cylinder` / `sphere` / `bicubic_fbf`)**:
  - Ghi keyframe `center`, `yaw_deg`, `pitch_deg`, `roll_deg`, `radius` (`radius_x/y/z`), `bend`, `scale_x/y`.
  - Nếu cả vật thể còn dịch chuyển 2D (pan/zoom camera), chạy `scripts/motion_track.py` lấy `track.json` rồi gắn vào `"carrier_track_json"` để tách chuyển động mang (carrier) khỏi góc xoay bề mặt.
- **Nhánh phi tuyến (`mild_nonrigid` / `severe_nonrigid`)**:
  - Chạy tracker CPU cục bộ:
    ```bash
    python3 scripts/surface_warp.py mesh-track \
      --frames-dir frames/ --roi 100,80,240,120 \
      --grid 6x6 --backend auto --smooth-window 3 --cadence 2 \
      --output mesh_track.json --compact
    ```
  - `--backend auto` dùng PyrLK forward-backward và tự cứu điểm mất dấu trên vùng da/vải phẳng anime bằng **dense DIS optical flow**.
  - Kiểm tra trường `quality` trong output:
    - `min_visible_ratio < 0.65` hoặc `jacobian_inversions_total > 0` → `recommended_backend: "cotracker3_colab"`. Chuyển sang Colab GPU (`colab_bridge.py run mesh-track` / `mesh_track_roto_worker.py`) để lấy lưới bền hơn khi che khuất mạnh.

### S2 — Chuẩn bị glyph & căn hệ tọa độ ROI/UV
- **Bẫy chết người đã gặp**: `text_to_ass_shape()` xuất glyph gần gốc `(0, 0)`, trong khi `mesh_track.json` lưu `src_points` ở tọa độ màn hình `(x, y, w, h)`. Nếu warp thẳng mà không căn, TPS sẽ ngoại suy xa ngoài lưới điều khiển và vặn nát chữ.
- `surface_warp.py adhere` tự động căn glyph vào ROI của lưới qua `"fit_mode"`:
  - `"fit"` (mặc định): giữ tỷ lệ, căn giữa vừa khít ROI (trừ `padding_px`).
  - `"center"`: giữ nguyên kích thước pixel, đặt tâm vào giữa ROI.
  - `"stretch"`: kéo khớp đúng khung `[x, y, w, h]` (dùng khi đã đo đúng `roi` bằng khung chữ gốc).
  - `"none"`: giữ nguyên tọa độ gốc (chỉ dùng khi `drawing` đã vẽ ở tọa độ màn hình).
- Nếu gọi trực tiếp `motion_studio.py tps-warp`, truyền thêm `"align_to_roi": "fit"` (và tùy chọn `"src_bbox": [x, y, w, h]`).

### S3 — Biến dạng / Chiếu bề mặt FBF
- **Bề mặt cong tham số (`cylinder` / `sphere` / `bicubic_fbf`)**:
  ```bash
  python3 scripts/surface_warp.py project spec_cylinder.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Tên sign trụ" --output report_project.json --compact
  ```
  - `render_mode: "vector"` (mặc định): xuất `\p1` đã chia đoạn Bézier thích ứng theo `--max-curve-err` (mặc định `0.5 px`) và chặn cứng `max_cmds_per_frame <= 600`.
  - `render_mode: "per-char"`: giữ font native, tính Jacobian cục bộ từng grapheme (advance thật qua `fontTools`), tự fade `\alpha` khi tiến sát viền limb và cull khi `nz_cam > cull_nz_threshold`.
- **Bề mặt phi tuyến (`tps` / `per-char`)**:
  ```bash
  python3 scripts/surface_warp.py adhere spec_adhere.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Áo bay cảnh 03" --output report_adhere.json --compact
  ```
- Tra schema đầy đủ trước khi viết spec:
  - `python3 scripts/surface_warp.py mesh-track --schema --compact`
  - `python3 scripts/surface_warp.py project --schema --compact`
  - `python3 scripts/surface_warp.py adhere --schema --compact`
  - `python3 scripts/surface_warp.py shade-fbf --schema --compact`

### S4 — Bù sáng / Bóng nếp gấp FBF
- **Với `cylinder`/`sphere`**: bật `"lambert_shading": true`, `"ambient": 0.45`, `"base_color_rgb": [R, G, B]`, `"light_dir": [lx, ly, lz]` ngay trong `project` để tự biến điệu độ sáng OKLab theo pháp tuyến 3D.
- **Với vải/da có nếp gấp sáng tối đổi theo frame**: dùng `shade-fbf` (hoặc nhúng block `"fold_shading"` trong spec `adhere`):
  ```bash
  python3 scripts/surface_warp.py shade-fbf spec_shade.json \
    --output-ass shade.ass --output report_shade.json --compact
  ```
  - `--mode strip`: chia `N` dải dọc/ngang, tự `cv2.inpaint` nếu cấp `text_mask_png`, biến điệu L trong OKLab, gộp dải liền kề gần màu.
  - `--mode shadow-layer`: tách contour vùng bóng tối từng frame, giao với `warped_drawings_by_time` (`shape_ops.py boolean`) rồi phủ `\alpha` + `\blur`.

### S5 — Xuất ASS an toàn & Tổ chức Actor/Fold
- Luôn xuất ra file **candidate** (`--output-ass`), **không** ghi đè file gốc. Khi có `--template-ass`, tool giữ nguyên BOM, newline, `[Script Info]` (`LayoutResX/Y`, `ScaledBorderAndShadow`), `[V4+ Styles]`, `[Fonts]`, và extradata không phải fold.
- Quy chuẩn nhãn mặc định (tương thích Track 3 `ass_organize.py`):
  - `Actor`: `SURF:<slug>.fill` (vector `\p1`), `SURF:<slug>.char` (per-char), `SURF:<slug>.shade` (OKLab strip), `SURF:<slug>.shadow` (shadow layer).
  - Fold group: `03_SURFACE` (nếu có `ass_organize.py` sẽ ghi Aegisub `_aegi_folddata` chuẩn; nếu chạy độc lập sẽ fallback comment-only an toàn).

### S6 — Kiểm chứng hiệu năng & Visual QA
1. Kiểm tra ngân sách lệnh `libass` (mục tiêu `max_cmd_count <= 600`; dấu tiếng Việt nhiều + `max_curve_err < 0.25 px` rất dễ nổ > 1.000 lệnh/frame gây lag seek):
   ```bash
   python3 scripts/libass_render.py candidate.ass --summary-stats
   python3 scripts/ass_optimize.py candidate.ass --output candidate_opt.ass --compact
   ```
2. Visual QA trên các frame quan trọng (**đầu, giữa, góc quay cực đại, đỉnh biến dạng, cuối**) bằng `studio_pipeline.py visual-qa`.
3. Chạy `python3 scripts/ass_tools.py compare master.ass candidate.ass` để xác nhận không làm lệch dòng khác.

---

## 3. Checklist Nhanh Các Lỗi Thường Gặp

- [ ] Quên `LayoutResX/Y` hoặc `ScaledBorderAndShadow` khi copy sang file render tạm → sai phối cảnh 3D.
- [ ] Tắt adaptive subdivision khi nét thẳng cắt qua nếp gấp → chữ gãy khúc cứng.
- [ ] Chữ quá dày trên mặt cong có `per-char` nhưng quên `font` → dùng `char_advance_px` đều nhau làm lệch kerning.
- [ ] `mesh-track` báo `jacobian_inversions_total > 0` → lưới tự lật/cuộn; tăng `smooth_window`, giảm `fb_thresh`, hoặc chuyển sang CoTracker3 trên Colab.
- [ ] `project` bị `culled_count == frame_count` → `yaw_deg` / `pitch_deg` vượt quá 90° quay ra sau camera; kiểm tra dấu góc quay và `cull_nz_threshold`.
- [ ] `adhere` chạy với `text` + `font` nhưng đặt `fit_mode: "none"` → chữ nằm ở `(0, 0)` lệch khỏi ROI.
