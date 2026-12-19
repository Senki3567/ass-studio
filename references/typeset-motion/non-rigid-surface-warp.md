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
| Biến dạng 4×4 Bézier có keyframe tay (banner uốn, nhãn cong đổi dáng) | `bicubic_fbf` | `surface_warp.py project` (`"surface": "bicubic_fbf"`) | Nội suy lưới 4×4 **row-major `[row=v_idx][col=u_idx]`** (`[0][3]` = góc trên phải `u=1,v=0`, `[3][0]` = góc dưới trái `u=0,v=1`) + tự chẻ đoạn Bézier thích ứng |
| Lưới dày tùy ý $N_v \times N_u$ (khăn/cờ có sóng S-wave cục bộ, nếp gập nhiều đỉnh) | `dense_mesh` | `surface_warp.py project` (`"surface": "dense_mesh"`) | Nội suy `catmull_rom` C1 $O(1)$ hoặc `bilinear` qua lưới row-major `[v][u]` bất kỳ ($N_u=16\text{–}32, N_v=2\text{–}5$); không bị giới hạn 4×4 |
| Băng rôn / khăn / ruy-băng vẫy FBF (cần đều chiều cao & khoảng cách chữ) | `ribbon_fbf` | `surface_warp.py auto-ribbon` → `surface_warp.py project` (`"surface": "ribbon_fbf"`) | Trục giữa nội tại `medial` (chống cầu nối tia sáng `--bridge-open-px` + tự fallback `columns` nếu đột biến liên frame), tham số hóa **arc-length** + **khóa đều chiều cao** (`max_height_ratio`) + tự chia chunk không gãy khớp |
| Khối 3D phức tạp / áo giáp / mặt người / địa hình từ Depth Anything V2 hoặc Normal Map | `depth_mesh` | `colab_bridge.py run depth-surface` (hoặc `depth_png`) → `surface_warp.py project` (`"surface": "depth_mesh"`) | Tiêu thụ `ass-studio.surface-depth.v1` (`toward_camera_pos_z`, `nz > 0` hướng camera) hoặc `depth_png` cục bộ; tự cull mặt khuất/nghiêng gắt (`normal_cull_cos`) & đổ bóng Lambertian OKLab theo `dot(normal, light_dir)` |
| Da / vai / áo ít nhăn, không có nếp gấp sắc cắt ngang nét chữ | `mild_nonrigid` | `surface_warp.py mesh-track` → `surface_warp.py adhere` (`"mode": "per-char"` hoặc `"mls_rigid"`) | Jacobian cục bộ từng grapheme + advance thật từ `fontTools` (hoặc MLS rigid bảo toàn góc/tỷ lệ chữ không méo xiên); nhẹ hơn 5–10× `\p1` |
| Vải bay mạnh, cờ phấp phới, nếp gấp sâu cắt ngang nét chữ (Mocha PowerMesh / Lockdown) | `severe_nonrigid` | `surface_warp.py mesh-track` (hoặc Colab CoTracker3) → `surface_warp.py adhere` (`"mode": "delaunay"`, `"tps"`, hoặc `"mls_rigid"`) | `delaunay` piecewise-affine từng tam giác (`scipy` hoặc Bowyer-Watson thuần NumPy, bỏ tam giác có đỉnh che khuất chống co kéo qua nếp gấp) / TPS / Schaefer 2006 MLS Rigid/Similarity |

> **Ưu tiên tự động hóa để tiết kiệm token AI**: toàn bộ bước cơ khí (loại frame giữ nhịp `1s/2s/3s`, trích ribbon dày $N_u$ cột, chuẩn hóa chiều cao, paint-over bảo toàn nếp nhăn, xuất QA contact sheet toàn bộ unique frame) chạy bằng CLI tất định `surface_warp.py auto-ribbon`. AI chỉ quyết định phần sáng tạo/ngữ nghĩa (text, font, màu, chiến lược) và soi 1 tấm ảnh QA sheet gọn thay vì viết script ad-hoc hay mở lẻ từng frame.

---

## 2. Luồng Thực Hiện 7 Bước (S0 → S6)

### S0 — Phân loại bề mặt & trích frame
1. Trích frame gốc (giữ PTS thật) bằng `scripts/video_frames.py`.
2. Xem tối thiểu frame đầu / giữa / đỉnh biến dạng / cuối. Xác định:
   - Tier bề mặt theo bảng Mục 1.
   - Cadence footage anime (`1s`, `2s`, `3s`) để khóa nhịp biến dạng, tránh dư frame gây lag `libass`.

### S1 — Thu thập chuyển động bề mặt
- **Nhánh tham số (`cylinder` / `sphere` / `bicubic_fbf` / `dense_mesh`)**:
  - Ghi keyframe `center`, `yaw_deg`, `pitch_deg`, `roll_deg`, `radius` (`radius_x/y/z`), `bend`, `scale_x/y`, `grid_4x4` hoặc `mesh_keyframes` (shape `(Nv, Nu, 2)` row-major).
  - Nếu cả vật thể còn dịch chuyển 2D (pan/zoom camera), chạy `scripts/motion_track.py` lấy `track.json` rồi gắn vào `"carrier_track_json"` để tách chuyển động mang (carrier) khỏi góc xoay bề mặt.
- **Nhánh tự động hóa băng rôn/khăn vẫy (`auto-ribbon` → `ribbon_fbf`)**:
  ```bash
  python3 scripts/surface_warp.py auto-ribbon \
    --frames-dir frames/ --frames-json frames/frames.json \
    --range 39 128 --roi 170,0,1520,1040 \
    --mask-mode auto --extract-mode medial --trim-ends 0.06 --bridge-open-px 5 --timing-mode midpoint --cols 24 \
    --cloth-lum-min 205 --cloth-sat-max 12 \
    --height-mode regularized --max-height-ratio 1.20 \
    --paint-over --paint-over-ass patch.ass --slug towel_s2 \
    --qa-sheet auto_ribbon_qa.png --output auto_ribbon.json --force --compact
  ```
  - `--extract-mode medial` (mặc định): trích trục giữa nội tại (Zhang-Suen thinning + đường trắc địa 2-pass Dijkstra + cắt nhánh gập góc corner-Y/tay áo + tia pháp tuyến full-res) nên bám đúng khăn cong chữ U/nghiêng sâu mà không bắn ngang ra ngoài khoảng trống như cắt cột dọc; dùng `--extract-mode columns` khi cần fallback cho banner nằm ngang thẳng trục.
  - `--bridge-open-px <px>` (mặc định `5`, tự tăng thích ứng cho vải dày; `0` để tắt): mở hình thái (morphological opening) + giữ CC giao với lõi erode trước khi skeleton hóa để cắt cầu nối sáng 1–8px nối vải với đốm trời sáng (`f102`); kèm bộ canh đột biến liên frame (`arc > 1.28×` trung vị lân cận hoặc `top_y/centroid` nhảy `> 100px`) tự thử opening mạnh hơn hoặc fallback về `columns` và ghi `outlier_fallback_frames`.
  - `--qa-sheet`: đặt dải header chữ đen **PHÍA TRÊN** từng ô ảnh (không đè lên `y=0..38px`) để không che lỗi mép trên.
  - `--trim-ends <frac>` (mặc định `0.06`): gọt nhẹ hai đầu trục giữa để tránh chóp tay nhọn / góc gập mép vải.
  - `--timing-mode midpoint` (mặc định): chốt ranh giới chuyển frame tại trung điểm centisecond `round(0.5 * (pts[i-1] + pts[i]) / 10) * 10` để tránh lỗi làm tròn 23.976fps khiến `libass` trễ 10ms và hiện nhầm frame trước (`f111`, `f117`); giữ nguyên PTS gốc ở trường `pts_ms` hoặc truyền `--timing-mode raw`.
  - Tự động loại frame giữ nhịp anime (`1s/2s/3s`, giữ đúng `time_ms..end_ms`), trích `cols` cột dày, **chuẩn hóa chiều cao** (`max(h)/min(h) <= --max-height-ratio`), **chỉ làm mượt thời gian thích ứng** (mặc định `--temporal-smooth 1` để không kéo trễ ở cảnh vải vẫy mạnh 50–100 px/drawing), và xuất 1 tấm QA sheet chứa **toàn bộ unique frames**.
  - Với khăn/vải trắng nằm cạnh tay áo sáng màu hoặc tia sáng sparkle, hạ `--cloth-sat-max 10 --cloth-lum-min 205` để chống loang mask sang tay áo; dùng `--mask-mode ink-band` nếu vải hòa lẫn nền trắng.
  - `--paint-over` tự tách nét mực tối bên trong mặt nạ vải đã thu vào, loại bóng nếp nhăn xám trung tính, lấy màu trung vị vành đai quanh từng nét và xuất file `.ass` patch gọn (`Actor=SURF:<slug>.patch`).
- **Nhánh phi tuyến (`mild_nonrigid` / `severe_nonrigid`)**:
  - Chạy tracker CPU cục bộ:
    ```bash
    python3 scripts/surface_warp.py mesh-track \
      --frames-dir frames/ --roi 100,80,240,120 \
      --grid 6x6 --backend auto --smooth-window 3 --cadence 2 \
      --range 0 40 --output mesh_track.json --compact
    ```
  - `--range START END` lọc theo `frame_index` gộp cả 2 đầu (hữu ích cho clip nhiều shot); `--ref-frame` tính 0-based trong đoạn đã lọc.
  - `--cadence N` vẫn track từng frame liên tiếp bên trong để tránh đứt flow, sau đó xuất mỗi frame thứ `N` với `end_ms` kéo dài tới frame kế tiếp (frame cuối giữ tới hết clip).
  - `--backend auto` dùng PyrLK forward-backward và tự cứu điểm mất dấu (kể cả điểm đã rớt do gai `fb_err` / che khuất tạm thời ở frame trước) bằng **dense DIS optical flow**.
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
- **Bề mặt cong tham số, lưới dày & Depth/Normal 3D (`cylinder` / `sphere` / `bicubic_fbf` / `dense_mesh` / `ribbon_fbf` / `depth_mesh`)**:
  ```bash
  python3 scripts/surface_warp.py project spec_ribbon.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Tên sign khăn" --output report_project.json --compact
  ```
  - `render_mode: "vector"` (mặc định): xuất `\p1` đã chia đoạn Bézier thích ứng theo `max_curve_err` (mặc định `0.5 px`) và chặn cứng `max_cmds_per_frame <= 600`.
  - **Tự động chia chunk thống nhất (`auto_chunk: true`, mặc định)**: khi 1 chuỗi chữ dài (như `"GIA ĐÌNH RENTAROU"`) vượt `max_cmds_per_frame`, tool tự tách các glyph thành nhiều event cân bằng **bảo toàn lỗ chữ** (`A`, `D`, `Đ`, `O`, `R`...) nhưng **tất cả đều warp qua cùng 1 bề mặt & UV layout gốc** → không gãy khớp, không lệch chiều cao giữa 2 từ.
  - Với `surface: "ribbon_fbf"`, truyền thẳng `"ribbon_json": "auto_ribbon.json"` (tự nạp luôn `frames` đã dedup cadence `start_ms..end_ms`!), tùy chọn `"fit_mode": "fit"`, `"v_scale": 0.72`, `"u_range": [0.06, 0.94]`, `"height_mode": "regularized"`, `"max_height_ratio": 1.18`, `"normal_mode": "perpendicular"`.
  - Với `surface: "dense_mesh"`, truyền `grid_mesh` hoặc `mesh_keyframes` shape `(Nv>=2, Nu>=2, 2)` row-major `[row=v_idx][col=u_idx]` (mặc định `"interp": "catmull_rom"`, hoặc `"bilinear"`).
  - Với `surface: "bicubic_fbf"`, `grid_4x4` và `grid_keyframes[].grid_4x4` **bắt buộc dùng bố cục row-major `[row=v_idx][col=u_idx]`** (khớp `mesh_track` `reshape(ny, nx, 2)`, NumPy và OpenCV): `grid[0][0]` = trên-trái (`u=0, v=0`), `grid[0][3]` = trên-phải (`u=1, v=0`), `grid[3][0]` = dưới-trái (`u=0, v=1`), `grid[3][3]` = dưới-phải (`u=1, v=1`).
  - Với `cadence > 1`, frame được lấy mẫu cuối cùng tự kéo `end_ms` tới hết độ dài chuỗi/clip thay vì nháy 1 frame (42 ms).
  - Với `surface: "depth_mesh"`, truyền `"depth_json"` (`ass-studio.surface-depth.v1`, quy ước `"normal_convention": "toward_camera_pos_z"` với `nz > 0` hướng về camera), `"depth_frames"` nội tuyến, hoặc `"depth_png"` (chế độ CPU trực tiếp kèm `roi`, `fx`, `fy`, `depth_scale`, `invert_depth`). Hỗ trợ cả `render_mode: "vector"` (từng contour/lỗ an toàn) và `"per-char"`, tự cull góc nghiêng gắt (`normal_cull_cos`, mặc định `0.10`) và đổ bóng Lambertian OKLab (`"shading": true`, `"light_dir": [lx, ly, lz]` với `lz > 0` chiếu từ phía camera).
  - `render_mode: "per-char"`: giữ font native, tính Jacobian cục bộ từng grapheme (advance thật qua `fontTools`), tự fade `\alpha` khi tiến sát viền limb và cull khi `nz_cam > cull_nz_threshold` (hoặc `nz < normal_cull_cos` với `depth_mesh`).
- **Bề mặt phi tuyến (`delaunay` / `tps` / `mls_rigid` / `mls_similarity` / `per-char`)**:
  ```bash
  python3 scripts/surface_warp.py adhere spec_adhere.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Áo bay cảnh 03" --output report_adhere.json --compact
  ```
  - `mode: "delaunay"` (kiểu Mocha PowerMesh / Lockdown): tam giác hóa Delaunay trên `src_points` (dùng `scipy.spatial.Delaunay` nếu có, tự fallback sang Bowyer-Watson thuần NumPy — 0 dependency bắt buộc), nội suy barycentric piecewise-affine từng tam giác, kẹp mượt về cạnh gần nhất ngoài convex hull, và **bỏ qua tam giác có đỉnh bị che khuất** (`visibility`) để không bao giờ kéo cao su xuyên qua nếp gấp; báo cáo chi tiết `delaunay_stats.occluded_vertex_ratio`.
  - `mode: "mls_rigid"` (Schaefer et al., SIGGRAPH 2006) bảo toàn tuyệt đối khoảng cách và góc cục bộ trên lưới điểm CoTracker3/Mocha/Lockdown/`mesh-track` mà không làm kéo xiên/méo nét chữ; `"mls_similarity"` cho phép phóng/thu đồng đều cục bộ (`mls_alpha`, mặc định `1.0`).
- Tra schema đầy đủ trước khi viết spec:
  - `python3 scripts/surface_warp.py auto-ribbon --schema --compact`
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
