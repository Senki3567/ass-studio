# Biến Dạng Bề Mặt Phi Tuyến (Vải Bay, Da Người & Quần Áo)

Playbook cho sign dán lên bề mặt mềm hoặc cong thay đổi theo thời gian: lá cờ phấp phới, áo nhăn theo gió, chữ in trên má/vai/lưng nhân vật.

## 1. Cây Quyết Định Chọn Kỹ Thuật

| Đặc điểm bề mặt | Công cụ khuyên dùng | Lệnh chính | Tại sao chọn |
|---|---|---|---|
| Phẳng 4 góc nghiêng phối cảnh (bảng, màn hình) | 3D native `\frx`/`\fry` | `quad-to-ass3d` | Nhẹ nhất; giữ vector font native |
| Cong nhẹ / xoay nhẹ (má, cánh tay, áo ít nhăn) | Jacobian cục bộ từng chữ | `per-char-warp` | Không cần `\p1` FBF; nhẹ hơn 5–10×; giữ font gốc |
| Vải phấp phới, nếp gấp cắt ngang nét chữ | Thin-Plate Spline + Adaptive Subdivision | `tps-warp` | Tự chẻ đoạn thẳng `l` thành `b` để uốn mượt qua nếp gấp |
| Bề mặt uốn 4×4 tĩnh (banner, chai lọ) | Lưới 4×4 Bézier patch | `envelope-warp` | Đã tự động chẻ đoạn trước khi warp (`--max-curve-err 0.5`) |
| Bóng tối/sáng theo nếp gấp vải hoặc da | OKLab Luminance Fold Shading | `fold-shading` | `libass` không có `Multiply`; bù tối/sáng bằng dải OKLab hoặc shadow layer |

---

## 2. Chuỗi Thực Hiện Chuẩn (Mesh Track → Warp → Fold Shading → QC)

1. **Lấy lưới điểm chuyển động (`mesh_track.json`):**
   - Dùng `colab_bridge.py run mesh-track` (hoặc `mesh_track_roto_worker.py` chế độ CPU PyrLK) gieo lưới $6 \times 6$ trên vùng vải/da.
   - Schema đầu vào chuẩn cho cả `tps-warp` và `per-char-warp`:
     ```json
     {
       "src_points": [[x0, y0], ...],
       "cadence": 2,
       "frames": [
         {"time_ms": 1000, "end_ms": 1083, "dst_points": [[x0, y0], ...], "visibility": [1, 1, ...]}
       ]
     }
     ```
   - Kiểm tra schema trực tiếp bằng `python3 scripts/motion_studio.py tps-warp --schema --compact`.

2. **Biến dạng chữ & khóa cadence:**
   - **Vải bay mạnh:** dùng `tps-warp` kèm `cadence: 2` hoặc `3` (trùng cadence `2s`/`3s` của footage anime để giảm nửa số frame mà không gãy mắt). Giữ `max_cmds_per_frame <= 600`.
   - **Da / quần áo ít nhăn:** dùng `per-char-warp` (truyền `chars` hoặc `text` + `x0, y0, char_advance_px`) để xuất tag native `\pos`, `\frz`, `\fscx`, `\fscy`, `\fax`.

3. **Ánh sáng nếp gấp (`fold-shading`):**
   - `--mode strip`: chia `N` dải dọc/ngang, lấy mẫu clean-plate (tự `cv2.inpaint` nếu cấp `text_mask_png`), biến điệu độ sáng `L` trong OKLab và gộp dải trùng.
   - `--mode shadow-layer`: tách contour vùng bóng tối của nếp gấp, giao trực tiếp với `warped_drawing` (`shape_ops.py boolean --op intersection`) rồi phủ lớp bóng `\alpha` + `\blur`.

4. **Bẫy hiệu năng `libass` (bắt buộc kiểm tra):**
   - Chữ Việt nhiều dấu + chẻ đoạn quá dày dễ nổ > 1.000 lệnh/frame → lag seek/play.
   - Không tắt adaptive subdivision khi nét thẳng cắt qua nếp gấp; không nâng `--max-curve-err` quá nhỏ (`< 0.25 px`) trừ khi quay cận cảnh.
   - Luôn chạy `libass_render.py ... --summary-stats` và `ass_optimize.py` trước khi bàn giao.
