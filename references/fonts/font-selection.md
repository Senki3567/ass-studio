# Chọn font, kiểm glyph và quản lý bộ font

> **Quick-Start**: Đừng đoán font theo tên file hay `PANOSE` · tra kho máy bằng `font_db.py match-font` / `search --compact`, tra web catalog bằng `typesetting_fonts.py search --lang vie --compact`, và luôn kiểm tra dấu Việt + fallback bằng `ass_tools.py font-audit --compact`.

Đọc khi cần tìm font cho sign/thoại/karaoke, thay thế font gốc thiếu dấu tiếng Việt, sửa fallback hoặc chuẩn bị attachment. Nếu người dùng yêu cầu dựng chính glyph từ hình, chuyển sang [font-reconstruction.md](font-reconstruction.md); một font gần giống không thay thế bản dựng.

## Kiến trúc song song: DB cục bộ (`font_db.py`) ⇄ Web Catalog (`typesetting_fonts.py`)

Tuyệt đối **không đoán phong cách font theo tên file hay `PANOSE`** (khảo sát 5,094 face trong `~/.local/share/fonts/`: 58.1% có `PANOSE` trống/mặc định, 575 `all-caps`, 169 `vi_fake_cmap`, 27 tên family xung đột giữa bản có dấu và không dấu). Luôn dùng kết hợp 2 công cụ liên thông hai chiều:

- **`scripts/font_db.py` (DB cục bộ `font_intel.sqlite`)**: Dùng cho kho font **có sẵn ngay trên máy** (3,420 face đủ 134/134 dấu Việt, 3,421 face có neural embedding `FontDNA-V2` 256-D, 100% có `visual_description`/`visual_tags`/`visual_moods` + FTS5 + `anatomy` + `cap_scale`/`avg_advance_em` + `libass.so.9` render). Tự động gọi ONNX từ `.venv` nên chạy thẳng bằng `python3 scripts/font_db.py ...`.
- **`scripts/typesetting_fonts.py` (Web `https://fonts.typesetting.cc`)**: Dùng cho kho catalog trực tuyến hàng trăm nghìn font (tìm bằng mô tả tự nhiên `--describe --lang vie`, phát hiện/nhận diện chữ trên ảnh frame `detect --identify`, xem trước câu tiếng Việt qua `/subset` mà không cần tải file, kiểm toán `.ass`, và tải bổ sung). **Mọi kết quả từ `search`, `family`, `identify` tự động đối chiếu ngược vào `font_intel.sqlite` và gắn cờ `installed_locally` + `local_faces` (`\fn`, `Bold`, `cap_scale`, `path`)** để biết ngay font nào đã có sẵn trên máy.

### Quy trình chọn & thay thế font theo từng bài toán

1. **Hiểu 1 font cụ thể (kỹ thuật + visual + xung đột tên, 0 token ảnh)**:
   ```bash
   python3 scripts/font_db.py inspect /path/to/font_or_family
   ```
   Đọc `visual_description`, `visual_tags`, `visual_moods`, `anatomy` (`a_story`, `g_story`, `O_shape`, `terminal_shape`), `cap_scale`, `avg_advance_em`, `vi_count`, `vi_fake_cmap`, `case_behavior`, `punct_flags`, `family_collisions`.

2. **Luồng A — Có file `.ttf/.otf/.ttc` gốc thiếu dấu tiếng Việt → tìm bản thay thế sát nhất**:
   ```bash
   python3 scripts/font_db.py match-font /path/to/orig.ttf \
     --text "Câu tiếng Việt đích" --remote \
     --contact-sheet /path/to/compare.png --verify-libass
   ```
   - Xếp hạng bằng `FontDNA-V2` neural embedding + độ khớp vật lý (`width`, `stroke`, `slant`, `roughness`, `tip_roundness`) + lọc chặt ký tự thiếu trong `--text` (chặn bẫy thiếu `—` gây hộp `.notdef`).
   - Kiểm tra **`match_quality`**:
     - `high` (`dna_sim >= 0.85`): kho máy có bản thay thế rất sát, chốt trực tiếp từ local.
     - `medium` (`0.75–0.85`): kiểm chứng thêm bằng contact sheet (đã tự chuẩn hóa chiều cao theo `cap_scale`) và đối chiếu `remote_vi_recommendations`.
     - `low_recommend_remote` (`< 0.75`): kho máy thiếu phong cách này → dùng ngay `remote_vi_recommendations` và xem thử chữ Việt qua `typesetting_fonts.py preview --text`.

3. **Luồng B — Tìm theo ý định / sắc thái thị giác (song song Local FTS5 + Web Semantic `describe`)**:
   ```bash
   # Kho máy (tức thì, sẵn sàng dùng ngay)
   python3 scripts/font_db.py search --vibe "playful bubbly rounded cartoon" --no-allcaps --text "Câu tiếng Việt đích"
   python3 scripts/font_db.py search --mood friendly --cc-tag brush-stroke --crisp-diacritics --no-allcaps

   # Kho web lang=vie (tự gắn cờ installed_locally để ưu tiên font đã cài sẵn trên máy)
   python3 scripts/typesetting_fonts.py search --describe "hand-painted dry brush strokes energetic" --lang vie --verify-vi
   ```

4. **Luồng C — Có ảnh frame anime hoặc crop sign (không có file font gốc)**:
   ```bash
   # Nếu là cả frame lớn chưa crop: tự phát hiện dòng chữ & nhận diện font (có gắn cờ installed_locally)
   python3 scripts/typesetting_fonts.py detect /path/to/frame.png --identify --max-lines 4

   # Nếu đã crop dòng chữ: so khớp trực tiếp kho Việt cục bộ (FontDNA-V2) + web identify
   python3 scripts/font_db.py match-image /path/to/sign_crop.png --remote \
     --text "Câu tiếng Việt đích" --contact-sheet /path/to/img_match.png --verify-libass
   ```

5. **Luồng D — Xem thử, kiểm toán và tải bổ sung font online khi kho máy chưa có**:
   ```bash
   # Kiểm tra GPOS/GSUB và độ phủ khối Latin Extended Additional (Việt)
   python3 scripts/typesetting_fonts.py info <family_id>

   # Render thử chính câu tiếng Việt đích qua /subset (~5KB, không cần tải cả file font)
   python3 scripts/typesetting_fonts.py preview <id1> <id2> --text "Câu tiếng Việt đích" --out /path/to/preview.png

   # Kiểm toán tên/biến thể/faux bold trong file .ass
   python3 scripts/typesetting_fonts.py ass-fonts /path/to/episode.ass

   # Tải file SFNT hoặc zip khi người dùng chốt dùng font mới (sau đó chạy index + enrich-cc + embed-dna)
   python3 scripts/typesetting_fonts.py download <family_id> --mode hero --out ~/.local/share/fonts
   ```

6. **Luồng E — Bắt buộc giữ nguyên font gốc thiếu dấu Việt (tách rõ 2 tầng: Việt hóa thô tự động → Tinh chỉnh tương tác)**:
   - **Tầng E1 — Quy trình Việt hóa thô tự động (`font_vi_patch.py` M7.1, chạy trực tiếp trong `ass-studio`)**:
     1. **Kiểm tra Tier 0 trước**: Tra `font_db.py`, `typesetting_fonts.py search`, và kho mở `https://vietfont.vn/cua-hang/rows.json?n=2045` (nếu có bản Việt hóa sẵn đạt chuẩn `USE_EXISTING_VI`, dùng luôn sau khi kiểm `cap_scale` và `usWinAscent`).
     2. **Phân luồng & vá thô tự động (`--profile auto --scope sign`)**:
        ```bash
        python3 scripts/font_vi_patch.py plan /path/to/orig.ttf --ass episode.ass --style Sign_Title --profile auto
        python3 scripts/font_vi_patch.py patch /path/to/orig.ttf --ass episode.ass --style Sign_Title \
          --scope sign --profile auto --out-dir /path/to/Fonts --save-recipe /path/to/Fonts/sign_recipe.json \
          --patch-ass /path/to/episode_vi.ass
        python3 scripts/font_vi_patch.py verify /path/to/orig.ttf /path/to/Fonts/Orig_VI_xxxxxx.ttf \
          --text "Câu tiếng Việt đích" --out-sheet /path/to/qa.png --out-bord4 /path/to/qa_bord4.png
        ```
        - **Đầu ra của Tầng E1**: font vá thô `Orig_VI_xxxxxx.ttf` + file công thức `sign_recipe.json` + ảnh kiểm chứng `qa.png` / `qa_bord4.png` đạt đủ 4 cổng kỹ thuật (`win_locked=True`, `base_px_diff=0`, `collisions=0`, không seam `\bord4`). Bản thô M7.1 đã tự động nhận diện 10 archetype (từ Sans/Didone/Script/Condensed/Wide đến Hollow 3D, Grunge, Hairline, Pixel 8-bit, Blackletter), nhưng **chưa phải bản art-directed cuối cùng** cho mọi font display đặc thù.
        - **Cổng định tuyến ngoại lệ (`BLOCK_TO_P1_OR_TWIN`)**: CID-keyed `CFF`, `cmap` hỏng, hoặc font phấn/rỗ nét siêu mảnh (`edge_roughness >= 1.20` + `stroke_ratio <= 0.08` như `DK Crayon Crumble`) → chuyển `font_vi_patch.py render-p1` (`\p1`) hoặc thay bằng song sinh `FontDNA-V2`.
        - **Cảnh báo bản quyền (`OS/2.fsType`)**: `fsType=0` với `nameID 13` trống không đồng nghĩa open-license; giữ phạm vi `--scope sign` gắn riêng vào MKV/local trừ khi có giấy phép phát hành lại.
   - **Tầng E2 — Tinh chỉnh tương tác theo yêu cầu người dùng ([vi-font-refinement.md](vi-font-refinement.md))**:
     - Khi đọc `qa.png`/`qa_bord4.png` thấy dấu chưa ăn nhập hoàn toàn với chữ gốc hoặc người dùng góp ý chi tiết (vd. *"dấu hơi mảnh/dày"*, *"đổi kiểu xếp dấu chồng"*, *"tăng/giảm bóng 3D hollow"*, *"vẽ lại glyph Đ bằng vector"*), **chuyển sang quy trình [vi-font-refinement.md](vi-font-refinement.md)** với gói `sign_recipe.json` + ảnh QA để thực hiện vòng lặp `tweak` / `export-svg` → VectorCraft → `--rebuild --verify-sheet`.

### Lưu ý bắt buộc khi áp dụng vào `.ass`
- **Bù chiều cao (`\fs`) theo `cap_scale` thay vì ép méo `\fscx`**: Hệ số bù = `src.cap_scale / cand.cap_scale` (hiển thị sẵn `scale=1.xx` trên contact sheet). Giữ `\fscx == \fscy` để không bóp méo dáng chữ `O`/nét dọc; nếu cần khớp bề ngang sign cũ hãy chỉnh nhẹ `\fsp` (tracking).
- **Cờ `Bold`/`Italic` và `collision_warning`**: Luôn dùng đúng `recommended_ass_fn`, `recommended_ass_bold`, `recommended_ass_italic`. Nếu có `collision_warning` (cùng `nameID 1/16` với font không dấu), ưu tiên family không xung đột hoặc đính kèm đúng file font.
- **Kiểm tra bẫy Trial watermark & dấu câu**: Các font có chữ `Trial` (vd. `LNTH-Arturo Trial`) có thể nhúng watermark `"PERSONAL USE ONLY"` ở dấu `!` hoặc dấu câu; các font `UTM`/`SVN` cũ hay thiếu `—` (`U+2014`) hoặc vẽ thành hộp cảnh báo. Luôn đọc `missing_text_chars` và nhìn 1 lượt contact sheet `--verify-libass` trước khi chốt.
- **Cập nhật DB tăng dần khi cài thêm font mới**:
  ```bash
  python3 scripts/font_db.py index && python3 scripts/font_db.py enrich-cc && python3 scripts/font_db.py embed-dna --vi-only
  ```

## Từ hình đến danh sách ứng viên

Trích frame rõ ở đúng kích thước và màu; xét vai trò sign, kích cỡ xem, mật độ chữ, ngữ cảnh thiết kế. Đo nét chính, serif/đầu nét, tỷ lệ cao:rộng, x-height/cap height, dáng chữ đặc trưng, độ nặng, spacing, độ nghiêng, counter và độ tròn. Phân loại thư viện theo nhóm hữu ích khi tìm (serif, sans, brush, handwritten, pixel, digital, chalk, display...) rồi lọc ứng viên bằng những nét thực thấy. [Phos: font collection and categories](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Font/).

PANOSE chỉ dùng để tham khảo khi `panose_valid = 1`; không lấy khoảng cách PANOSE làm phán quyết cho Kanji hoặc dấu tiếng Việt. [Monotype: PANOSE Metrics Guide](https://monotype.github.io/panose/pan2.htm).

## Cách phân xử lỗi font, layout và weight

Khi “chưa giống”, thử phân biệt các nguyên nhân thay vì thay đồng thời font, scale, spacing và border:

1. Chọn vài ứng viên có dáng nét/counter phù hợp, render **cùng toàn câu**, cùng baseline, kích cỡ và renderer; giữ mẫu chữ Việt thực dùng. Một bảng ứng viên cần cho thấy dáng nét và khoảng từ, không resize từng glyph cho vừa cùng hộp. Nếu font không có dấu, kiểm chính glyph được fallback trước khi loại/sửa layout.
2. Khóa font và thử fit chiều cao/chiều rộng tổng thể; sau đó xét advance, spacing, line break và anchor. Scale ngang có thể khớp width mà làm nét/counter sai, nên kiểm các chữ đặc trưng thay vì chỉ bbox toàn câu. Với JP gốc và VI dịch, cần giữ phong cách và hierarchy, không ép hai chuỗi khác nội dung phải trùng silhouette.
3. Khi chữ quá đậm/mờ, render fill-only, rồi thêm border và blur lần lượt. Nếu fill đã đúng, sửa layer/outline thay vì đổi font weight; nếu chỉ vài cặp chữ sát nhau, kiểm shaping/bearing/kerning trước khi tăng spacing cả dòng.
4. Khi ảnh thử và player khác nhau, kiểm file font/face nội bộ, log fontselect, attachment và cache của **đúng** môi trường. Đổi renderer hoặc reload có thể là phép chẩn đoán; không tự thay nội dung/font để chữa một lỗi nạp asset.

## Thử bằng chữ thật

Đọc family/style nội bộ thay vì tên file; phân biệt TTF/OTF/TTC và face trong collection. Tạo mẫu toàn câu bằng renderer target, cùng font size, scale, outline, shadow, blur, matrix và background của cảnh. Thử chữ đặc trưng và chuỗi tiếng Việt thực dùng: Đ/đ, ă/â/ê/ô/ơ/ư, dấu thanh trên nguyên âm và tổ hợp dài (`Ậ Ằ Ề Ỗ Ự`). Kiểm tra glyph missing, font fallback cục bộ (như dấu `—` `U+2014`), bold/italic giả, dấu bị lệch, advance/kerning và ngắt dòng.

## Đóng gói

Giữ thư viện tìm kiếm riêng với font **thực dùng** của bản giao. Đối chiếu `\fn`, Style và file/face nội bộ; gom attachment đúng các font cần, bảo đảm giấy phép/cách phân phối nếu phát hành. MKV attachment, ASS `[Fonts]`, thư mục font nạp trực tiếp và font cài trên hệ thống là các cơ chế khác nhau; kiểm target bằng log chọn font và still thực.
