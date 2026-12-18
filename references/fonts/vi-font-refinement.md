# Tinh chỉnh Font Việt hóa Tương tác (`vi-font-refinement` — Tầng 2)

Tài liệu quy chuẩn cho **Tầng 2 — Tinh chỉnh dấu và glyph tiếng Việt theo yêu cầu người dùng** (tích hợp trực tiếp bên trong `ass-studio`, đứng sau bước **Tầng 1: Việt hóa thô tự động M7.1** của `scripts/font_vi_patch.py`).

## 1. Phân tách trách nhiệm (Tầng 1 Tự động thô vs Tầng 2 Tinh chỉnh tương tác)

| | Tầng 1: Việt hóa thô tự động (`font-selection.md` Luồng E1) | Tầng 2: Tinh chỉnh tương tác (`vi-font-refinement.md`) |
|---|---|---|
| **Mục tiêu** | Tạo nhanh bản Việt hóa nền sạch kỹ thuật cho `.ass` / hàng loạt sign | Biến bản thô thành bản ưng mắt theo phản hồi cụ thể của người dùng hoặc kiểm tra thị giác |
| **Đầu vào** | Font gốc chưa có dấu (`orig.ttf/otf/ttc`) + `.ass` | **Gói bàn giao từ Tầng 1**: `Orig_VI_xxxxxx.ttf` + `sign_recipe.json` + `qa_sheet.png`/`qa_bord4.png` |
| **Thao tác chính** | `plan --profile auto` → `patch --scope sign --save-recipe` → `verify` | Đọc ảnh QA → ánh xạ phản hồi sang `tweak --profile / --set` (4 cấp độ) hoặc `export-svg` → VectorCraft → `--rebuild --verify-sheet` |
| **Tiêu chí xong** | `win_locked=True`, `base_px_diff=0`, `collisions=0`, đủ glyph | Khắc phục đúng sạn thị giác người dùng chỉ định mà không phá 4 cổng bất biến kỹ thuật |

> Nếu bắt đầu trực tiếp từ 1 file font gốc chưa có `recipe.json`, chạy nhanh bootstrap Tầng 1 trước:
> ```bash
> python3 scripts/font_vi_patch.py patch /path/to/orig.ttf --scope sign --text "Câu đích" --profile auto \
>   --out-font /path/to/Fonts/Orig_VI.ttf --save-recipe /path/to/Fonts/sign_recipe.json
> python3 scripts/font_vi_patch.py verify /path/to/orig.ttf /path/to/Fonts/Orig_VI.ttf \
>   --text "Câu đích" --out-sheet /path/to/qa_v0.png --out-bord4 /path/to/qa_v0_bord4.png
> ```

## 2. Bất biến kỹ thuật bắt buộc (không được phá khi `tweak`)
1. **Khóa cứng Vertical Metrics (`OS/2.usWinAscent/Descent`, `hhea`)**: Không bao giờ nới khung dọc vì `libass` dùng `usWinAscent + usWinDescent` làm thước đo `\fs`.
2. **Chiều contour (`CW/CCW`) & `weld_union`**: Giữ `Đ/đ/Ơ/ơ` = `(cw=1, ccw=1)` và `Ư/ư` = `(cw=1, ccw=0)` trên font sạch; giữ nguyên các lỗ `CCW` nội tại trên font `hollow_outline` và `distressed_textured` để không lật ngược màu hay hở seam `\bord`.
3. **Bảo toàn `ITALIC` flag (`0x0001`)**: Trọng số xuất về `usWeightClass=400`/`Bold=0`, nhưng giữ bit `ITALIC` cho font nghiêng để `base_px_diff == 0` trên `libass`.

## 3. Quy trình Tinh chỉnh 4 Cấp độ (`tweak` Loop)

Luôn mở `qa_sheet.png` & `qa_bord4.png` bằng `read_file` trước khi chỉnh, ưu tiên từ cấp thô tới cấp chi tiết:

### Cấp 1 — Đổi Profile M7.1 hoặc Tham số Toàn cục (`--profile`, `--set`)
Xem đủ 11 profile bằng `python3 scripts/font_vi_patch.py --list-profiles` (`auto`, `standard_sans`, `high_contrast_serif`, `script_italic`, `condensed_narrow`, `wide_heavy_display`, `hollow_outline`, `distressed_textured`, `allcaps_compact`, `hairline_light`, `angular_pixel_display`).
```bash
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --profile allcaps_compact \
  --set stack_layout=compact_side \
  --set mark_scale_x=0.88 \
  --set hollow_shadow_dx=24 --set hollow_shadow_dy=10 \
  --set global.dcroat_bar_thickness_mult=1.20 \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v2.png --verify-bord4 /path/to/qa_v2_bord4.png
```

### Cấp 2 — Tinh chỉnh theo Từng Loại Dấu (`marks.<tên_dấu>.*`)
```bash
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --set marks.hookabove.weight_delta=8 --set marks.hookabove.sx=1.10 \
  --set marks.tilde.sy=0.92 \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v3.png --verify-bord4 /path/to/qa_v3_bord4.png
```

### Cấp 3 — Tinh chỉnh Riêng Từng Glyph (`glyphs.<ký_tự>.*`)
```bash
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --set glyphs.Ề.dx_tone=-28 --set glyphs.Ề.dy_tone=-12 --set glyphs.ớ.adv_delta=35 \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v4.png --verify-bord4 /path/to/qa_v4_bord4.png
```

### Cấp 4 — Nắn Vector Thủ công (`export-svg` → VectorCraft → `svg_path` / `render-p1`)
```bash
python3 scripts/font_vi_patch.py export-svg /path/to/Fonts/Orig_VI.ttf --chars "Đ,Ơ,Ự" --out-dir /path/to/svg_edit
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --set glyphs.Đ.svg_path=/path/to/svg_edit/U+0110_Đ.svg \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v5.png --verify-bord4 /path/to/qa_v5_bord4.png

# Hoặc xuất vector ASS \p1 trực tiếp (cho sign ngắn 1–3 chữ / CID-CFF)
python3 scripts/font_vi_patch.py render-p1 /path/to/orig.otf --text "Đêm Hè" --fontsize 72
```

## 4. Bảng ánh xạ Phản hồi Người dùng → Tham số `tweak --set`

| Phản hồi của người dùng | Tham số `recipe.json` | Giá trị tham khảo (trên `UPM=1000`, nhân đôi nếu `UPM=2000`) |
|---|---|---|
| *"Toàn bộ dấu hơi nhỏ / to quá"* | `global.mark_scale_x`, `global.mark_scale_y` | `1.12` (to hơn 12%) / `0.88` (nhỏ lại 12%) |
| *"Toàn bộ dấu hơi mảnh / dày quá"* | `global.mark_weight_delta` | `+6` đến `+14` (dày lên), `-4` đến `-10` (mảnh đi; tự kẹp an toàn) |
| *"Dấu đặt hơi sát / hơi xa thân chữ"* | `global.gap_base_mult` | `1.25` (nâng cao hơn) / `0.78` (hạ sát hơn) |
| *"Hai dấu chồng (`Ậ/Ằ/Ề/Ỗ`) hơi dính / hơi rời"* | `global.gap_stack_mult` | `1.30` (tách ra) / `0.75` (kéo gọn lại) |
| *"Dấu riêng (`acute`, `grave`, `hookabove`, `tilde`, `dotbelow`, `circumflex`, `breve`) cần chỉnh"* | `marks.<tên_dấu>.sx`, `.sy`, `.weight_delta`, `.shear_deg`, `.dx`, `.dy` | Chỉnh tỷ lệ, độ dày, độ nghiêng hoặc vị trí riêng họ dấu |
| *"Dấu nghiêng chưa khớp độ xiên chữ"* | `global.slant_override_deg` | Số độ dương nghiêng phải (vd. `12.0`, `18.0`) |
| *"Thanh ngang `Đ/đ` mảnh/dày hoặc cao/thấp"* | `global.dcroat_bar_thickness_mult`, `global.dcroat_y_frac` | `1.25` (dày thêm 25%); `0.45`–`0.56` (tỷ lệ chiều cao trên thân) |
| *"Móc `Ơ/ơ/Ư/ư` to/nhỏ, lệch trái/phải/cao/thấp"* | `global.horn_scale`, `global.horn_dx`, `global.horn_dy` | `horn_scale=0.88`..`1.15`; `dx`/`dy` theo đơn vị UPM (`-20`..`+25`) |
| *"Cụm dấu chồng mượn từ donor bị thô, muốn tự ghép tách lớp"* | `global.disable_prestacked` | `true` (tắt pre-stacked donor, chuyển sang ghép tách lớp SDF) |
| *"Dấu trên đúng một chữ cụ thể (`Ề`, `Ỗ`, `ớ`, `ả`) bị lệch/nhỏ"* | `glyphs.<ký_tự>.dx_tone`, `.dy_tone`, `.dx_mark`, `.dy_mark`, `.sx_mark`, `.sy_mark` | `dx_tone=-25`, `dy_tone=+18` |
| *"Chữ `Ơ/Ư` bị sát hoặc hở quá so với chữ bên phải"* | `glyphs.<ký_tự>.adv_delta` | `+40` (nới rộng phải), `-30` (thu hẹp) |
| *"Chữ rỗng 3D có bóng dày/mỏng chưa khớp hoặc muốn phẳng"* | `hollow_shadow_dx`, `hollow_shadow_dy` | `auto` (tự đo), `28` / `12` (tăng bóng khối), `0` (viền phẳng không bóng) |
| *"Bản vá grunge rỗ quá nhiều/ít hoặc muốn bỏ mượn donor"* | `texture_mode`, `donor_policy` | `erode_only` / `erode_and_speckle`, `prefer_native_or_synth` |
| *"Muốn chuyển hẳn phong cách ghép dấu (condensed/serif/script...)"* | `profile` (hoặc `--profile <tên>`) | `condensed_narrow`, `allcaps_compact`, `high_contrast_serif`, `script_italic`... |
| *"Thay hẳn 1 chữ bằng SVG đã nắn tay / VectorCraft"* | `glyphs.<ký_tự>.svg_path` | Đường dẫn tuyệt đối file `.svg` chuẩn `viewBox="0 0 UPM UPM"` |

## 5. Tham số Profile M7.1 (`--profile` & `--set <key>=<val>`)

| Tham số M7.1 | Giá trị hợp lệ | Công dụng nhanh |
|---|---|---|
| `stack_layout` | `vertical`, `compact_vertical`, `compact_side`, `compact_pixel` | Đổi kiểu xếp dấu chồng (`compact_side` đặt sắc/huyền/hỏi gọn bên vai `^`) |
| `mark_style` | `auto`, `smooth`, `angular_geometric`, `blackletter_nib`, `pixel_grid` | Đổi hình học dấu tổng hợp (`pixel_grid` bám lưới vuông 8-bit) |
| `horn_attach` | `standard`, `didone_ball`, `calligraphic_exit`, `tight_condensed`, `angular_chamfer`, `blackletter_nib`, `pixel_grid`, `hollow` | Kiểu dáng và điểm gắn móc `Ơ/ơ/Ư/ư` |
| `dcroat_mode` | `standard`, `hairline_serif`, `condensed`, `heavy_slab`, `blackletter_diamond`, `pixel_grid`, `hollow` | Kiểu thanh ngang `Đ/đ` (`dcroat_max_cap_frac` mở trần độ dày tới `0.26*cap_h`) |
| `hollow_mode` / `texture_mode` | `none`/`outline_match`; `none`/`erode_only`/`erode_and_speckle` | Bật/tắt đục rỗng dấu hoặc bào viền + đục hạt rỗ grunge |
| `hollow_shadow_dx` / `hollow_shadow_dy` | `auto` hoặc float UPM | Độ lệch bóng khối 3D cho chữ viền rỗng |
| `donor_policy` | `dna_best`, `prefer_native_or_synth`, `pixel_synth` | Chọn mượn dấu donor FontDNA-V2 hay tự tổng hợp theo style |
| `weight_match_mode` | `standard`, `hairline_true`, `didone_contrast`, `heavy_match`, `brush_bold` | Chế độ khớp độ dày nét (`min_stroke_floor` chỉnh sàn nét mảnh) |
| `slant_follow` / `max_mark_slant_deg` | `0.0`–`1.0`; mặc định `18.0` (`24.0` cho `script_italic`) | Kiểm soát độ bám góc nghiêng |
| `eth_verify` / `pixel_grid_step` | `true`/`false`; float UPM (`0` = tự đo) | Xác minh `0x00D0` khớp `D`; ép bước lưới pixel thủ công |

Sau **mỗi lần** `--rebuild`, xác minh `win_locked == true`, `base_px_diff == 0`, `collisions == 0`, `missing_vi == []` và mở cả `--verify-sheet` lẫn `--verify-bord4` bằng `read_file`.

## 6. Ghi chú workflow font rung nét mực `cel-ink` (`scripts/cel_font.py`)

Với title cel vẽ tay cần độ rung hữu cơ nhẹ mà không muốn bake toàn bộ chữ sang drawing `\p2` (gây phình file ASS), có thể tạo biến thể TrueType (`glyf` TTF) bằng `scripts/cel_font.py` sau khi chốt bộ dấu:

```bash
python3 scripts/cel_font.py input.ttf --out output_cel.ttf \
  --wobble-px 0.45 --step-px 2.0 --ref-fontsize 120 \
  --family-suffix " Cel" --seed 42 --strip-hinting
```

- **Cơ chế:** tham số hóa biên độ rung theo `head.unitsPerEm` và `--ref-fontsize` (không hardcode hệ số chia cố định), lấy mẫu lại contour, áp nhiễu pháp tuyến 3 hài có seed + làm mượt 3-tap `[0.18, 0.64, 0.18]`, xuất quadratic B-spline all-off-curve (`qCurveTo`), cập nhật `name` IDs `1, 2, 3, 4, 6, 16, 17` và xóa bảng hinting (`prep`, `cvt `, `fpgm`) khi bật `--strip-hinting`.
- **Giới hạn bắt buộc nhớ:** chỉ hỗ trợ TTF (`glyf`), không áp trực tiếp cho CFF/OTF. **Cảnh báo desync:** nếu các lớp phụ (shade/grain) trong file ASS vẫn dùng `clip` chữ đã bake sẵn (ví dụ `text_clip_p2`), việc sửa nội dung text trong ASS **vẫn sẽ làm lệch (desync)** các clip đó cho tới khi render/trích lại clip mới ở đúng `PlayRes` mục tiêu.
