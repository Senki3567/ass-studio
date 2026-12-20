# Dựng font từ sign và thiết kế dấu Việt

> **Quick-Start**: Việt hóa font gốc theo 2 tầng: Tầng 1 dựng hàng loạt (`font_vi_patch.py plan` → `patch` → `verify`) rồi Tầng 2 tinh chỉnh từng dấu (`font_vi_patch.py tweak --set ... --rebuild --compact`), luôn soi cả sheet thường lẫn sheet `\bord4`.

Đọc khi người dùng cần bộ chữ riêng từ footage, chữ editable bằng font, hoặc glyph/dấu chưa đồng bộ. Dựng giống hình gốc và tìm font tương tự là hai nhiệm vụ khác nhau; yêu cầu dựng từ hình không được thay bằng chọn font gần giống.

## Kiến trúc 2 Tầng: Việt hóa thô tự động (`M7.1`) → Tinh chỉnh tương tác ([vi-font-refinement.md](vi-font-refinement.md))

Khi có sẵn file font gốc (`.ttf`/`.otf`/`.ttc`) thiếu dấu Việt và người dùng **bắt buộc giữ nguyên font gốc** (không đổi sang font tương tự), tách rạch ròi 2 tầng trách nhiệm:

| Tầng | Phạm vi | Công cụ / Lệnh | Đầu ra & Hợp đồng bàn giao |
|---|---|---|---|
| **Tầng 1: Việt hóa thô tự động (`M7.1`)** | Luồng E1 (`font-selection.md`) — tạo nền tảng sạch topology/metrics hàng loạt hoặc từng sign | `font_vi_patch.py plan` → `patch --scope sign --profile auto --save-recipe` → `verify` | `Orig_VI_xxxxxx.ttf` + `sign_recipe.json` + `qa_sheet.png` & `qa_bord4.png` |
| **Tầng 2: Tinh chỉnh tương tác theo phản hồi** | [vi-font-refinement.md](vi-font-refinement.md) — nắn dáng dấu, vị trí chồng, bóng 3D, hạt rỗ hoặc vẽ tay glyph theo mắt người / yêu cầu user | `font_vi_patch.py tweak <recipe.json> --profile / --set ... --rebuild --verify-sheet` hoặc `export-svg` → VectorCraft → `svg_path` | Font đã tinh chỉnh + `recipe.json` cập nhật + ảnh QA mới đã xem qua `read_file` |

> **Vai trò Agent trong quy trình 2 Tầng**: Tầng 1 (`font_vi_patch.py`) là đòn bẩy tự động hóa 85–90% công đoạn lặp (khóa `OS/2`, hàn boolean, căn dấu hàng loạt); **không** coi `PASS` kỹ thuật là kết thúc. Agent bắt buộc mở `qa_sheet.png` và `qa_bord4.png` soi bằng mắt các tổ hợp khó (`Đ/đ`, `ư/ơ`, dấu chồng `Ấ/Ế/Ố/Ự`) rồi chủ động chuyển sang Tầng 2 (`tweak`/`export-svg`) hoặc đổi chiến lược khi dáng dấu chưa hòa vào nét gốc.

### Quy tắc kỹ thuật cốt lõi của động cơ M7.1
1. **Kiểm tra Tier 0 & Phân luồng (`plan --profile auto`)**:
   - Nếu đã có bản Việt hóa thật trong DB (`USE_EXISTING_VI`) hoặc trên `fonts.typesetting.cc` / `https://vietfont.vn/cua-hang/rows.json?n=2045`, dùng lại trực tiếp (vẫn kiểm `cap_scale` và `usWinAscent`).
   - Với `GO_SIGN_PATCH` / `CONDITIONAL_SIGN_PATCH` (cả `glyf` TTF lẫn `CFF` OTF không CID), `analyze_font_profile()` tự chọn trong 10 profile (`standard_sans`, `high_contrast_serif`, `script_italic`, `condensed_narrow`, `wide_heavy_display`, `hollow_outline` hỗ trợ bóng 3D `hollow_shadow_dx/dy`, `distressed_textured` với `erode_and_speckle`, `allcaps_compact`, `hairline_light`, `angular_pixel_display` cho cả pixel 8-bit `pixel_grid` và Blackletter có kiểm chứng `0x00D0` `eth_verify`). Luôn hàn boolean union (`font_vi_ff_ops.py`), khóa cứng byte-for-byte `OS/2.usWinAscent/Descent` + `hhea`, và giữ cờ `ITALIC` (`0x0001`).
   - **Tuyệt đối không dùng AI/neural raster-to-trace hay LLM sinh trực tiếp đường cong SVG** (`FontDiffuser`, `VQ-Font`, `StarVector`, `VecGlypher`) vì tạo node răng cưa, self-intersection và hỏng stem weight.
   - Với CID-keyed `CFF`, `cmap` hỏng, hoặc font phấn/rỗ nét siêu mảnh (`edge_roughness >= 1.20` + `stroke_ratio <= 0.08` như `DK Crayon Crumble`), chuyển sang Mode C (`render-p1` `\p1`) hoặc thay bằng song sinh `FontDNA-V2`.
2. **Chuyển tiếp sang Tầng 2 ([vi-font-refinement.md](vi-font-refinement.md))**: Luôn lưu `--save-recipe <recipe.json>` ở Tầng 1 và tự mở `qa_sheet.png`/`qa_bord4.png` bằng `read_file`. Nếu người dùng muốn chỉnh chi tiết từng dấu/glyph, chuyển sang [vi-font-refinement.md](vi-font-refinement.md) (`tweak` hoặc `export-svg` → VectorCraft).

---

## Chọn mẫu đủ hình trước khi trace

Xem nhiều native frame rõ, cùng kích thước và không có sub thử nghiệm. Chữ trong wipe/split/occlusion có thể chỉ hiện một nửa: không lấy phần nhìn thấy làm silhouette đầy đủ. Case JAPAN BRANCH từng làm thân trái B quá mỏng vì B đang bị hai nửa chuyển động che nhau; cần frame mở đủ trước khi quyết định tỷ lệ.

Rectify phối cảnh/scale của ROI về frame tham chiếu nếu cần. Lưu ảnh mẫu và đường bao đã dựng riêng; đừng trace blur, grain hay antialias thành nhiều điểm vụn. Lấy các chữ có thật làm bộ quy tắc: thân nét, đường vát, góc nối, counter, cap height, baseline, độ mở và tỷ lệ ngang. Chữ chưa có mẫu được suy ra từ quy tắc ấy, ghi rõ phần tự thiết kế.

## Dựng font editable thật

Có thể dùng FontTools và pen phù hợp để tạo TTF/OTF từ contour, nhưng xem đúng API của phiên bản được cài trước khi viết generator. Giữ outlines, metrics, cmap và tên family/style trong nguồn; đừng chỉ giao một shape ráp chữ nếu yêu cầu font chỉnh sửa được. Dựng các chữ cần cho sign trước; không cần tự vẽ cả alphabet khi không có nhu cầu.

Dùng cùng hệ đơn vị cho mọi glyph. Tách chiều rộng đường bao, advance, left/right bearing và kerning; bbox giống nhau không chứng minh spacing đều. Tên family trong ASS phải là tên nội bộ của font, không phải tên file. Cập nhật phiên bản hoặc nạp lại renderer/font cache khi đổi font; kiểm tra log fontselect để tránh render font cũ hoặc fallback.

Chữ A và các A có dấu phải reuse cùng thân và metrics. Thiết kế dấu theo độ dày, góc, điểm kết thúc và khoảng trắng của bộ chữ; dấu giống một chữ nhỏ đặt lên trên chưa chắc hợp phong cách. Kiểm tra tổ hợp dấu mũ + dấu thanh, dấu nặng dưới baseline, Đ và các chữ có dấu ở cả kích thước sử dụng lẫn bảng glyph.

Bounds dọc phải chứa glyph cao/thấp nhất gồm dấu; kiểm tra ascender/descender và các metric dọc mà renderer sử dụng. Không nới khung rồi vô tình đổi vị trí/scale chữ: render cùng baseline trước/sau. Kiểm tra NFC và chuỗi dấu kết hợp theo nội dung thật; có glyph precomposed không tự bảo đảm mọi combining sequence đều được shaping đúng.

## Kiểm tra hình và spacing

Tạo bảng glyph ở **cùng font size và cùng tỷ lệ**, cùng baseline, có ô metric và mép nét nhìn thấy. Không resize từng glyph về cùng bbox để chứng minh “đều”. So thân nét, chiều cao, độ rộng chủ đích và trọng lượng quang học. Chữ I/B có thể hẹp hơn H/N mà vẫn đúng; A có cạnh vát có thể nhìn nhỏ dù cap height bằng nhau. Sửa theo hình gốc và cảm quan có đo đạc, không ép tất cả chữ bằng chiều rộng.

Render toàn câu, các cặp có dấu và chữ hai bên dấu cách bằng đúng shaping engine. Chỉnh bearing/kerning khi cần; đừng chữa mọi lỗi spacing bằng dịch từng char trong ASS vì làm nguồn khó sửa. Nếu có splitting, dựng layout **toàn câu một lần** quanh tâm/anchor đã chốt rồi mới tách; không căn giữa hai nửa riêng.

Cần xem silhouette/counter khi blur=0 trước, sau đó render blur thực tế. Nếu font thành shape, so dấu, counter, baseline, advance và điểm nối với bản font ở cùng scale. Giữ dòng font/source dưới dạng comment hoặc file editable theo yêu cầu, kèm generator; outline đã duyệt là nguồn để tạo shape, không trace lại video ở bước cuối.

## Đưa font vào target

Font bên cạnh ASS không đảm bảo player/editor tự nạp. Nạp trực tiếp khi render thử, attach font khi mux nếu phù hợp target, hoặc cài font khi được yêu cầu. Font nhúng trong ASS cần đúng mã hóa/section và phải thử trên target thật; không coi mọi player hỗ trợ như nhau. Xem [render-performance.md](../qc-delivery/render-performance.md) và [geometry-animation.md](../typeset-motion/geometry-animation.md).

## 6. Kiểm định Tương thích Windows/GDI, Hình học Dấu & Auto-Kerning (`font_vi_qa.py`, `font_vi_geometry.py`)

- **Luôn tự động bật khi `patch`:** `OS/2.ulCodePageRange1` bit 8 (Windows-1258 Vietnamese) + dải Unicode Việt, và gộp trùng feature tag trong `GSUB`/`GPOS` `LangSys` mà **không** phá khóa `usWinAscent`/`usWinDescent` của ASS.
- **Khóa dòng ASS vs Tương thích Word/GDI:** Mặc định giữ `win_locked=True` để khớp baseline tuyệt đối trên `libass`/Aegisub. Chỉ truyền `--compat-word` khi font cần dùng thêm cho Word/Office/GDI để nâng `usWinAscent`/`usWinDescent` bằng mực thật dấu chồng chữ hoa (`Ấ Ầ Ế Ề Ố Ồ Ễ Ỗ`) và tắt `USE_TYPO_METRICS` (bit 7) nếu `sTypoAscender` thấp hơn mực.
- **Auto-kerning sau râu (`--autokern-horn`):** Đo khoảng hở thực tế theo lát ngang (`shapely` tùy chọn) và sinh lookup `PairPos` cho `kern` sau `ơ ư Ơ Ư` (và các chữ tổ hợp có râu) để khép các cặp hay hở (`ươ`, `ưa`, `ơi`, `ơn`).
- **Kiểm tra độc lập bất kỳ font Việt hóa nào (`qa`):**
  ```bash
  python3 scripts/font_vi_patch.py qa Font_VI.ttf --src Font_Orig.ttf
  python3 scripts/font_vi_patch.py qa Font_VI.ttf --fix --compat-word --autokern-horn --out-font Font_VI_fixed.ttf
  ```
- **Nguyên tắc hình học dấu & Plan B không cần font mẫu:**
  - `plan` tự chạy `measure_self_median_strokes` (đo trung vị nét đứng `H/I/l/n`, nét ngang mảnh `H/E/e/o`, giọt đầu nét `r/a/c/f/g` bằng `cv2.distanceTransform`, không dùng `skimage`) và `measure_acute_grave_slant` (đo độ lệch đối xứng sắc/huyền gốc).
  - `refit_contours_extrema_cubic` tối giản contour dấu dựng mới theo cực trị ngang/dọc + góc nhọn trên nền `bezier_fit.py`.
  - `verify` tự gắn thêm báo cáo `windows_compat` (overflow mực, `USE_TYPO_METRICS`, bit 1258, `CFF` width, `TTF lsb`, trùng `GSUB/GPOS`) và `diacritic_consistency` (độ đồng bộ chiều cao đỉnh dấu theo nhóm chữ).
