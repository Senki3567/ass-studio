# Palette liên tục và bảo toàn màu khi đổi matrix

Đọc khi chỉnh gradient từng char/line, palette quay vòng, hoặc mask đổi màu sau resample/migration. Phần grade theo footage đã ở [visual-reasoning.md](../typeset-motion/visual-reasoning.md); tài liệu này xử lý invariants của màu và pipeline.

## Gradient có đủ palette và cùng phase

Lấy palette thực và các màu bị yêu cầu loại bỏ từ source, tách màu anchor khỏi màu nội suy. “Cả 6 màu quay vòng đều” cần đủ mọi màu tham gia cả chu kỳ, không chỉ màu mint xuất hiện ở đầu rồi chạy 5 màu còn lại. Số anchor khác số mã RGB duy nhất sau nội suy. Không tự tăng palette lên 8 khi brief cuối đã quay lại 6.

Định nghĩa tiến trình toàn sequence theo grapheme/độ dài nhìn thấy hoặc thời gian tùy effect. Mang phase qua ranh giới dòng, đừng reset ở mỗi dòng nếu yêu cầu nối màu. Chọn mật độ chu kỳ và nội suy riêng: tăng tốc vòng không thay việc làm mượt giữa char. Không tính override, dấu cách vô hình hoặc source reference như ký tự có màu trừ khi thiết kế cần.

Kiểm tra boundary màu cuối dòng → đầu dòng sau, độ nhảy RGB trong phần visible, đủ anchor xuất hiện và tỷ trọng phân bổ phù hợp. Punctuation/space có thể làm hue liên tục dù không thấy pixel; đối chiếu render mới chốt. Nếu style một dòng dùng gradient outline thì giữ kênh 3c riêng; không đổi thành gradient fill để đồng nhất script.

Với palette-only, chỉ sửa RGB các kênh được yêu cầu. Giữ alpha, outline/blur, timing, char positions, layer, tags và text; không blanket replace mọi `&H...&` vì alpha và nhiều data cũng có biểu diễn hex. Case 25 dòng từng cần xử lý riêng 12–13 và loại hai màu đơn trong khi bảo toàn border gradient.

## YCbCr Matrix không chỉ là nhãn

Theo [hướng dẫn libass](https://github.com/libass/libass/wiki/ASS-File-Format-Guide#ycbcr-matrix), header và range/matrix video liên quan cách host diễn giải màu; một số host xử lý khác nhau. [Aegisub Resampler](https://aegisub.org/docs/latest/resolution_resampler/) hỗ trợ resample, nhưng thay aspect ratio không bảo toàn chính xác blur/rotation 3D. Không lấy thay header hay công thức convert làm bằng chứng đã giữ ngoại hình.

Một chat cũ đưa lời khuyên “chỉ đổi header sang TV.709 và giữ tags”. Không dùng nó thành fix chung: header đổi có thể đổi pixel hiển thị, còn converter cũng thay style/tag. Trước tiên xác định mục tiêu: giữ appearance của bản đã QC, hay author lại theo metadata raw mới. Tạo copy và giữ bản render trước làm tham chiếu.

## Phép so có kiểm soát

Ghi raw hash, matrix/range/transfer/primaries/SAR, ASS header, colors trong style/override/t, renderer/player/video provider và display pipeline. So raw **không sub** trước/sau để biết video provider có đổi diễn giải hình hay không. Nếu nền thay mà sub không, đo màu mask trong screenshot mới có thể làm người sửa đuổi theo sai pipeline.

Chụp cùng native PTS ở cấu hình cố định. So vùng mask opaque, mép antialias/blur, màu fill/outline và alpha trên nền thật; translucent màu phụ thuộc nền. Thử header-only riêng với full conversion để biết thay đổi nào gây sai, đừng đổi cả matrix, range và palette trong một phép thử. Giữ fonts và render resolution giống nhau.

Nếu cần appearance match sau migration, tìm màu/alpha theo target render với scene sample; đối chiếu toàn palette và các frame grade. Rounding/clipping, color-management và HDR có thể cản equality tuyệt đối. Overlay RGBA từ helper libass không mô phỏng mọi host color mangling/blend, nên nó không đủ nghiệm thu matrix. Báo metric/diff và target đã thử thay vì hứa “601→709 giữ nguyên 100%”.

### Pipeline FFmpeg burn-in chuẩn `RGB24 -> BT.709` (tương thích FFmpeg 6.x–8.x)

Không chạy `-vf ass=...` trực tiếp trên luồng `yuv420p`, vì FFmpeg có thể suy đoán sai ma trận BT.601 hoặc làm nhòe màu do chroma subsampling. **Lưu ý FFmpeg >= 7.1**: truyền `-colorspace/-color_primaries/-color_trc` ở output sẽ đẩy ngược vào quá trình `libavfilter` negotiation — hãy gắn metadata bằng `setparams` ở cuối `-vf` kết hợp `-x264-params` VUI thay vì cờ output. Đồng thời xử lý rõ `color_range` (`pc` → `tv`), `pal8`, lọc bỏ `attached_pic` (cover art) khi chọn `-map`, và cảnh báo nếu nguồn là HDR:

```bash
ffmpeg -i input.mp4 \
  -map 0:v:0 -map 0:a? -sn -dn \
  -vf "scale=in_color_matrix=bt709:in_range=tv:out_color_matrix=bt709:out_range=full,format=rgb24,ass=sub.ass,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv" \
  -c:v libx264 -x264-params colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off \
  output_preview.mp4
```

Kiểm chứng gamma số bằng **test-patch 50% grey (`RGB 128`)** (nhảy lên `150+` chứng tỏ lệch gamma Rec.709 `2.4` vs sRGB `2.2` vs QuickTime `~1.96`; không duyệt màu trên QuickTime). Nếu đường dẫn chứa `[brackets]` hoặc dấu cách, tạo symlink tạm trong thư mục sạch (hoặc dùng `scripts/visual_evidence.py preview-burn`).

### Cân màu mask & nghiệm thu `YCbCr Matrix`: bắt buộc đo bằng `mpv` thật (cấm dùng `ffmpeg -vf ass`)

- **Tách bạch hai mục đích:** chuỗi FFmpeg ở trên (kể cả `visual_evidence.py preview-burn`) chỉ dùng để **preview bố cục, tracking, cadence và encode hardsub** — **cấm dùng `ffmpeg -vf ass` làm thước đo cân màu mask** hoặc nghiệm thu `YCbCr Matrix`.
- **Bẫy lệch ma trận 601→709 của FFmpeg:** `ffmpeg -vf ass` (nhất là chạy trực tiếp) thường chuyển màu ASS theo BT.601 rồi ép lên khung BT.709, làm màu nóng/bão hòa (như cam) bị đẩy sáng giả khoảng `+9..10 R, +9 G` chỉ riêng trong FFmpeg. Ngay cả khi bọc qua `format=rgb24`, `vf_subtitles` vẫn bỏ qua header `YCbCr Matrix` trong file ASS và chịu thêm sai số nén `yuv420p`/H.264. Nếu kéo tối màu mask xuống để đạt `Δ=0` trong FFmpeg, khi mở bằng `mpv` hoặc Aegisub thật (đọc đúng `YCbCr Matrix: TV.709`) vùng mask sẽ tụt ngược `-9..10 RGB` thành mảng tối/đỏ sậm.
- **Chuẩn đo & cân màu mask:** luôn render khung PNG trực tiếp bằng `mpv` sạch (tắt config/shader cá nhân để tránh lệch color-management) tại đúng timestamp cần đo, rồi so màu mask với vùng nền liền kề ngay trên ảnh đó:

```bash
mpv --no-config --vo=image --vo-image-format=png --vo-image-outdir=work/mpv_qc \
  --sub-file=candidate.ass --start=00:01:23.450 --frames=1 raw.mkv
```

Nếu máy không có `mpv`, lấy ảnh xuất trực tiếp từ Aegisub hoặc player đích và ghi rõ renderer đã dùng trong báo cáo QC.

## Tìm nguyên nhân sai màu, alpha và softness

Giữ cùng frame, renderer, font và background, rồi thử từng thành phần. Màu composite có thể đổi do foreground, alpha, border/glow hoặc video pipeline. Mô hình blend đơn giản `C = alpha*F + (1-alpha)*B` giúp nhận ra rằng một pixel C không xác định duy nhất cả F và alpha; color management/gamma/host còn có thể làm phép so phức tạp hơn. Lấy vùng opaque để đo màu fill, mép/halo để xét blur và nhiều nền tương ứng để xét alpha nếu có dữ liệu. Đừng đổi palette cả bài để chữa một mask bán trong chỉ sai trên một nền.

Khi chữ nhìn quá mờ/đậm, render fill-only rồi thêm outline, blur và glow từng bước. So core nét, độ rộng halo, opacity và chiều vệt riêng. Tăng blur và tăng alpha có thể cho footprint khác nhau dù bbox gần giống; motion trail có hướng cần bằng chứng riêng, không tự thêm bản sao chữ ở frame kế. Giữ các lớp có vai trò rõ để sửa tiếp đúng tham số.

Khi màu đổi theo cảnh, dùng cùng ROI đã đăng ký hình và so raw không sub trước. Tách grade thật của footage, thay bề mặt/ánh sáng và cách player diễn giải video. Chỉ tạo curve màu/alpha của sub sau khi xác định sự thay đổi cần theo; giữ bước nhảy ở cut nếu raw thực sự có nó.

## Sửa chữ mà giữ thiết kế gradient

Trước khi thay text, xác định gradient đang phụ thuộc vào index glyph, vị trí x, grapheme, syllable, thời gian hay phase toàn sequence; kênh fill/outline và alpha nào được phép đổi. Giữ những anchor/phase/clock đã duyệt rồi tính lại mapping cho chuỗi mới bằng đúng cơ chế đó. Một gradient theo vị trí hình học không thể bảo toàn chỉ bằng phân bố đều theo số ký tự.

Nội suy RGB theo `i/(M-1)` chỉ nên giữ khi nguồn thực sự dùng sRGB (hoặc 2 màu rất gần nhau). Lưu ý `libass \t(\c)` luôn nội suy tuyến tính trên **8-bit RGB**, dễ tạo vùng giữa xám/đục khi chuyển qua 2 màu bổ túc (xanh→vàng, xanh→đỏ). Với gradient mới hoặc OP/ED, ưu tiên **OKLab / OKLCH** (dùng `motion_studio.py clip-gradient --space oklab|oklch`, ma trận Ottosson); **bắt buộc guard `C < 0.02 → rơi về OKLab`** khi dùng OKLCH để tránh dải cầu vồng trên màu trung tính (xám/trắng/đen) do góc `H` suy biến. Với palette nền tối, ưu tiên `L = 0.70–0.85, C = 0.12–0.18` và thêm 3–5% grain để khử banding. Ghi ASS theo `&HBBGGRR&` và giữ alpha đảo ngược; không blanket replace mọi số hex hoặc tách dấu kết hợp thành ký tự độc lập.

Kiểm cả câu sau sửa bằng font đã shape: điểm nối màu, khoảng trắng/dấu câu, dấu Việt, outline và highlight/outro. Thử chuỗi dài/ngắn hoặc xóa một cụm lặp trên candidate để xác minh mapping vẫn hợp lý; no-edit roundtrip chỉ chứng minh trường hợp nguyên bản.

## Nguồn HDR (PQ/HLG/BT.2020), sRGB Gamma Dark Fringe & Tương phản OKLab hai lớp

- **Phát hiện và Tone-map nguồn HDR trước khi lấy mẫu/preview:** khi video gốc có `color_transfer` là `smpte2084` (PQ) hoặc `arib-std-b67` (HLG) hoặc `color_primaries=bt2020`, tuyệt đối không lấy mẫu RGB thô hay chạy `ass=` trực tiếp (ảnh sẽ xám đục và màu lệch hoàn toàn). Dùng `video_frames.py --tonemap auto` và `visual_evidence.py preview-burn --tonemap auto` (chèn chuỗi `zscale` tuyến tính + `tonemap=hable:desat=0` về `BT.709 SDR` trước bộ lọc `ass=`, đồng thời giữ lớp `format=rgb24` chống sọc 4:2:0).
- **Cấu hình player HDR (`mpv`):** ASS chỉ mã hóa màu SDR 8-bit; khi phát trên màn HDR, khuyến nghị người xem/pipeline phát đặt `--sub-hdr-peak=100` đến `203` nits (tránh phụ đề trắng chói 1000 nits) và chú ý `--blend-subtitles=yes` (blend trong không gian video trước color management) so với `no` (blend ở cuối theo display space) có thể làm sai khác rõ độ sáng halo/alpha.
- **Bù sRGB Gamma Dark Fringe trên chữ/viền bán trong:** vì `libass` và nhiều player blend alpha trong miền sRGB gamma-encoded (~2.2) thay vì ánh sáng tuyến tính, biên chống răng cưa giữa hai màu bổ túc độ chói cao (ví dụ đỏ rực trên xanh lục) thường sinh viền tối mỏng (*dark fringe*). Khi gặp viền tối này trên sign sạch, tăng nhẹ `\blur0.5–0.8` kết hợp tách lớp viền mềm mỏng trùng tông nền thay vì cố tăng độ bão hòa lõi.
- **Đo độ dễ đọc hai lớp bằng OKLab $\Delta L$ (`visual_evidence.py readability-check`):** không chỉ kiểm tương phản lõi chữ–nền thô; đo tách biệt hai lớp bằng công thức OKLab (Public Domain, không phụ thuộc gói license đặc thù): (1) **Core vs Border** (chữ với viền) và (2) **Outer Sign vs Background Ring `3–8 px`** (viền/chữ với vòng nền ngay sát mép). Mục tiêu tối thiểu cho thoại và sign đọc rõ: `OKLab |ΔL| >= 0.45` (hoặc WCAG `>= 4.5:1`); cảnh báo nếu `< 0.35`.

