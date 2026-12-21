# Render và hiệu suất softsub

> **Quick-Start**: Tách rõ **giảm bytes** với **giảm chi phí render** · ưu tiên giữ hit 5 tầng cache `libass` và cắt diện tích bitmap hình chữ nhật · tránh `\be` và `\t(\blur)` (dùng cross-fade `\alpha` 2 lớp tĩnh) · tối ưu tự động qua `ass_optimize.py --minify --factor-styles --split-islands --coalesce-gradients --prune-invisible --verify-rgba --compact` · tìm nút thắt máy yếu bằng `libass_render.py --summary-stats --hotspot-by layer --cache-mb 16`.

## Mô hình chi phí & 5 tầng cache của `libass`

`libass` xuất danh sách `ASS_Image` (mỗi node là 1 bitmap alpha đơn sắc + 1 màu RGBA + tọa độ `x, y`) để player blend lên video. **Tổng diện tích bitmap và tỷ lệ hit cache** quyết định tốc độ trên máy yếu; số event hay byte ASS nhỏ chưa chắc đã render nhanh hơn. Nguồn tham chiếu nền tảng: [arch1t3cht — renderer internals](https://gist.github.com/arch1t3cht/8cb1793beb72d30e334c7c46ff8c1080).

| Tầng pipeline `libass` | Khóa cache (đổi = **cache miss**) | Đổi vẫn **hit cache** | Nút thắt & quy tắc thực chiến |
|---|---|---|---|
| **1. Parse & Shape** | Chuỗi text/tag, tọa độ `\p` | — | File FBF 30–70 MB làm chậm load/seek & ngốn RAM; `\p1` đổi đỉnh từng frame = parse lại liên tục. |
| **2. `outline_cache`** | Glyph/`\p`, `\fn`, `\fs`, `\fsc*`, `\fr*`, `\fa*`, `\bord`, `\shad` | `\pos` nguyên, `\move`, `\c`, `\alpha`, rect `\clip` | Animate `\fsc*`/`\fr*`/`\bord` từng frame buộc vector-stroking lại mỗi frame. Ẩn viền bằng `\3a&HFF&` khi `Outline>0` vẫn tốn stroke thừa → luôn đặt `\bord0` trong Style. |
| **3. `bitmap_cache`** | Tầng 2 + **pha subpixel** + `\blur`/`\be` | `\pos` nguyên, `\c`, `\alpha`, rect `\clip` | Dịch chuyển subpixel (`\pos` thập phân lẻ đổi mỗi frame) phá tái sử dụng bitmap. `\blur` chi phí/pixel gần **$O(1)$ theo độ mạnh `S`**, nhưng **phình rộng/cao bitmap thêm `~7 × S` px** (scale theo `DisplayRes/LayoutRes`). **Cấm dùng `\be`** (chậm dần theo độ mạnh và lỗi scale). |
| **4. `composite_cache` & `\clip`** | Gộp run + `\blur` + trừ fill + `\shad` lẻ + vector `\clip` | Rect `\clip(x1,y1,x2,y2)`, `\shad` nguyên (theo pixel hiển thị) | **`\shad` nguyên** chỉ dịch tọa độ `(x,y)` (miễn phí); `\shad` lẻ phải copy/shift pixel. **Cấm dùng vector `\clip` hình chữ nhật** (hạ xuống rect `\clip`); giữ vector `\clip` nhỏ nhất có thể. |
| **5. `ASS_Image` overdraw** | Tổng số node & tổng diện tích blend | — | Gradient 100 dải `\clip` 1px hay nhiều lớp chồng tạo overdraw lớn, nghẽn iGPU cũ và Web WASM (`JASSUB`). |

**4 quy tắc ngược trực giác bắt buộc nhớ:**
1. **Bitmaps are Rectangles:** `libass` gộp toàn bộ glyph/shape trong cùng 1 *run* thành **một bitmap hình chữ nhật duy nhất** trước khi chạy `\blur`. Text chéo (`\frz45`), 2 cụm chữ cách xa nhau bởi `\N`/dấu cách trong cùng run, hoặc `\p1` có nhiều đảo tách rời đều buộc blur chạy trên cả khoảng trống rỗng ở giữa → tách đảo (`ass_optimize.py --split-islands`) để cắt 5–20× diện tích bitmap mà giữ nguyên 0 pixel sai lệch.
2. **Nghịch lý "Nén file có thể làm chậm render" (Cache Sharing):** Cắt bỏ contour ẩn của `\p1` *khác nhau theo từng frame* (kiểu `ASSWipe`) biến 1 shape dùng chung (hit cache) thành `N` shape khác nhau (miss cache 100%). Tương tự, **Bake vector `\clip` vào `\p1`** chỉ nên làm cho sign tĩnh/ít frame (nhanh hơn + blur được mép); với shape tĩnh lặp nhiều frame bị che bởi vector `\clip` động, **giữ nguyên shape gốc** (hoặc đóng gói `ass2ttf`) để hit cache.
3. **Static-Layer Alpha Cross-Fade:** Khi cần animate độ mờ, cross-fade `\alpha` giữa 1 lớp nét tĩnh và 1 lớp pre-blurred tĩnh thay vì chạy `\t(\blur)` mỗi frame phá `bitmap_cache`. Khi có `\bord > 0`, `libass` blur **outline**; khi `\bord0`, nó mới blur **fill**.
4. **Bẫy độ phân giải cửa sổ 4K/HiDPI:** Khi phát video 1080p trên màn 4K không bật `--blend-subtitles=video`, `mpv` render ASS ở độ phân giải cửa sổ (4× diện tích bitmap, 2× lề padding `\blur`). Đo nút thắt bằng `libass_render.py --summary-stats --hotspot-by layer --cache-mb 16` (và thử thêm `--size 3840x2160` nếu phát màn HiDPI) hoặc `bisect-to-isolate`.
5. **Cấm làm tròn về `0` hay xóa tag chỉ bằng nhìn số (*Zero-Discontinuity & Fansub Tricks*):** Nhiều tag ASS có **nhánh nhảy bậc tại đúng `0`** — giá trị `0` tắt hẳn một lớp render, còn bất kỳ số dương cực nhỏ nào (`0.0001`, `1e-7`) đều bật cả nhánh đó. Ví dụ kinh điển của cộng đồng FS: **shadow trick** (`\ko0\shad0.0001` hoặc `\1a&HFF&\shad0.0001` để dựng lớp shadow `\4c`/`\4a` chồng khít không lệch), `\k0`/`\ko0`/`\kf0` (đổi trạng thái màu/viền tức thì, không phải tag rác), `\bord0.0001` (bật nhánh outline và đổi đích `\blur` từ fill sang outline), hoặc `\frz0.0001`/`\fsp0.0001`. **Luật cứng:** không bao giờ tự làm tròn số nhỏ về `0` hay dùng sai số epsilon để xóa tag trùng Style (chỉ xóa khi bằng chính xác `==` mặc định Style); mọi phép tối ưu nghi ngờ ảnh hưởng hình phải kiểm chứng pixel trực tiếp trên `libass` (`--verify-rgba` / `inspect_frame`) và rollback ngay nếu lệch.

## Render đúng môi trường

Probe resolution/video SAR/colorspace; đọc PlayRes/LayoutRes/ScaledBorderAndShadow và font. Nạp font project, kiểm tra log fontselect/fallback và dấu Việt. Xem ASS standalone alpha lẫn composite trên raw, ở kích thước hiển thị mục tiêu. Target VSFilter/player khác có thể khác libass; đừng hứa tương thích từ một engine.

Helper `libass_render.py` dùng thư viện libass hệ thống, font dirs chỉ định và timestamps rõ. Không tự lấy font từ repo cũ. Nó trả số bitmap/diện tích và thời gian CPU ass_render_frame; thời gian tạo PNG/composite không nằm trong con số CPU đó.

```bash
python3 scripts/libass_render.py effect.ass --font-dir Fonts --size 1920x1080 --storage-size 1920x1080 --times-ms 116783 117250 118000 --png-dir work/rgba --report work/render.json
python3 scripts/libass_render.py effect.ass --font-dir Fonts --size 1280x720 --storage-size 1920x1080 --times-ms 116783 117250 118000 --cache-mb 16 --fresh --report work/profile.json
```

Storage size là kích thước mã hóa gốc, không de-squeeze. Với PAR khác, dùng `--pixel-aspect` theo video/target; mặc định 0 để libass suy ra. LayoutRes hợp lệ có thể ưu tiên hơn cấu hình API, nên đối chiếu header và [API libass](https://github.com/libass/libass/blob/master/libass/ass.h). PNG RGBA là overlay, chưa phải ảnh kiểm chứng với footage. Composite tại đúng PTS và màu/render setup, hoặc dùng ffmpeg `ass`/player để burn-in một số frame. Không alpha-composite bitmap premultiplied như straight alpha hai lần. Helper PNG không tái hiện toàn bộ color-management/HDR/player blend; khi kiểm chứng màu cuối cùng, dùng pipeline/video/player mục tiêu và metadata colorspace thực.

## Thiết kế phép đo

Chọn mốc có intro phức tạp, karaoke, nốt dài/ngắn, nhiều event đồng thời, outro và overlap. Đo cùng timestamps, fonts, resolution, cache và machine load cho baseline/candidate. Dùng profile tuần tự giữ cache và renderer mới mỗi mẫu để xét seek/cold path; renderer mới vẫn không là toàn bộ cold start của process/font/track.

Báo median/P95/max, mẫu vượt frame budget, số event đồng thời, diện tích bitmap, file bytes và event count; gắn hash output. `1000/fps` là toàn bộ frame budget, decoder/blend/display còn dùng một phần nên CPU libass dưới ngưỡng chưa đủ hứa playback máy yếu. Một máy phát nhanh không chứng minh máy yếu cũng nhanh; nếu có mục tiêu máy/player thực thì thử trên nó. Giữ giới hạn đo rõ.

Với thay đổi nhỏ dễ lẫn nhiễu đo, chạy baseline/candidate xen kẽ theo cặp cùng mốc, lặp đủ để thấy phân bố; không đo hết bản A rồi hết bản B trong hai trạng thái tải khác nhau. Phân biệt wall time và CPU time của đúng vùng render: wall time có thể gồm chờ lịch chạy, process CPU có thể gồm luồng khác. Ghi loại đồng hồ và chi phí được tính; mức cải thiện nhỏ hơn dao động chưa đủ kết luận tăng tốc.

Đọc ảnh để biết còn chữ và đúng phase; một benchmark nhanh nhưng mất lớp chữ là thất bại. Không rerun các kiểm tra to khi chưa có thay đổi mới hoặc lo ngại cụ thể.

## Chọn nơi cần tối ưu từ triệu chứng

| Triệu chứng | Phép cô lập | Quyết định sau phép thử |
|---|---|---|
| File nhỏ hơn nhưng render không nhanh hơn | Cùng timeline/font/cache, so CPU và bitmap với baseline | Giữ kết luận giảm bytes riêng; tìm raster/blur/cache thay vì tiếp tục xóa văn bản |
| Chỉ một đoạn peak tốn CPU | Render sign/lớp riêng và full ASS tại cùng timestamp | Tìm layer/footprint gây tốn rồi đổi cơ chế có mục tiêu; kiểm overlap toàn cảnh sau đó |
| Sequential nhanh, seek chậm | So cache warm và fresh renderer/process với giới hạn phép đo rõ | Đánh giá cache miss/font/setup; không hứa playback chỉ từ median warm |
| Benchmark nhanh nhưng mất hình | So event active, alpha, font, RGBA/crop và composite | Loại candidate sai appearance trước khi đánh giá hiệu năng |
| Overlay đúng nhưng player drop | Video không sub, baseline, candidate trên cùng đoạn | Khoanh decode/raster/blend/display (xem mục Khảo sát Playback cuối tài liệu này) |

Giả thuyết tối ưu cần ghi thay đổi cụ thể và kết quả mong đợi: giảm bitmap rỗng bằng chia shape; giữ outline dùng chung để thử cache; thay nhiều event bằng native tag khi hình/clock cho phép. Mỗi thay đổi phải qua cả gate hình và phép đo liên quan. Không tích lũy các mẹo chưa đo rồi báo một tổng tốc độ không thể quy nguyên nhân.

## Tối ưu có điều kiện

Ưu tiên giảm lớp thừa và footprint lớn; không tự làm mỏng chữ/blur hoặc phá masking để giảm chi phí. Thử native move/t/alpha, chia highlight thay vì cả dòng, một shape ghép thay nhiều shape khi cache/appearance cho phép, dùng cadence rung vừa đủ, tránh tạo noise/fullscreen overlay nhiều lớp. Tách giảm dung lượng khỏi giảm render cost.

Giữ shape/source có thể reuse; kiểm chứng renderer ở vài scale. Drawing Fit Curves/Flatten/Simplify có thể tăng số tọa độ và bytes; đo output, silhouette và cache. Thử một thay đổi rồi xem cả visual và profile, không tích nhiều “tối ưu” chưa đo.

Với contour nhiều component, có thể chọn candidate theo từng component bằng render trước/sau, rồi bắt buộc kiểm lại bản kết hợp. So premultiplied RGBA hoặc composite trên nền phù hợp để không coi RGB rác ở alpha 0 là thay đổi nhìn thấy. Kiểm nhiều kích thước target, extrema/bbox, counter và dấu; sai số hình học nhỏ không bảo đảm AA/raster giống. Exact ở một scale không chứng minh exact ở scale khác. Đọc [perspective-motion.md](../typeset-motion/perspective-motion.md) để phân biệt bảo toàn baseline với bám đúng footage.

## Bảo toàn khi bake chữ, gọt shape và đóng gói glyph

Đối chiếu end-to-end với **bản hình được duyệt trước tối ưu**, kèm checkpoint từng phép chuyển. So hai intermediate sau cùng có thể bỏ sót một lỗi đã lọt vào cả hai. Đặc biệt kiểm frame ngay trước/tại/sau ranh shape → chữ native hoặc FBF → transform, các trạng thái fade/mask và các scale mục tiêu; số mốc lớn không cứu được baseline hoặc đường nạp font sai.

Text → outline → glyph cần giữ shaping/layout thật: giãn chữ kể cả `\fsp` âm, kerning, advance/sidebearing, baseline, `\pbo`, alignment/pivot, drawing scale và transform. Dùng ink render của chữ native làm đối chứng; một contour giống hình nhưng metrics khác vẫn gây nhảy khi chuyển về chữ thường. Nếu converter chưa hỗ trợ tag/phase mới, dừng ở phần đó hoặc giữ native, không lặng lẽ bỏ tag để xuất được hình.

Với font sinh, gắn hash/names rõ để biết bản nào được dùng. Sau khi ghép `[Fonts]`, **giải mã lại attachment từ ASS cuối và so bytes/hash** với font chuẩn. Dữ liệu uuencode có thể có dòng bắt đầu `[`; không tách section bằng điều kiện mọi dòng bắt đầu `[` rồi cắt mất payload. Dùng header section hợp lệ trong ngữ cảnh, giữ newline và toàn block; mở lại chính ASS đã ghép để kiểm. Lỗi này từng không lộ vì font đúng cài trên máy đã che attachment hỏng.

Khi tuyên bố font portable và Aegisub preview đúng, kiểm riêng đường nạp attachment/project với đường nạp font đã cài; ghi fontselect/file/hash thật và loại trừ fallback che lỗi. Cài font hoặc gỡ bản cũ chỉ khi được giao, giới hạn theo family/file có usage đã kiểm và giữ bản khôi phục; không xóa font khác chỉ vì tên gần giống. Font mới/đổi family có thể cần ứng dụng nạp lại cache; không tự đóng Aegisub đang có sửa chưa lưu. Giữ source chữ/comment cùng mapping/generator để lời mới còn tái sinh được, không chỉ giao PUA glyph đã bake.

## Khi có yêu cầu render encode

Giữ input gốc, audio và FPS; map stream rõ, chỉ burn-in các cue được chọn. User yêu cầu không reencode thì dùng stream-copy và nêu giới hạn keyframe; user yêu cầu encode thì chọn codec/quality phù hợp kích thước và player. Một cấu hình moderate đã dùng là 1080p H.264 CRF 21/AAC 192k, đây là điểm bắt đầu theo yêu cầu cụ thể, không chuẩn bắt buộc.

Kiểm tra output thực: duration, count/FPS, audio, frame trước/tại cut, title, kara/grade/outro và đuôi video. Encode log không có lỗi và output tồn tại chưa chứng minh sync hoặc font đúng.

Các trường hợp shape lặp có thể thử reuse outline qua glyph/font nhúng rồi đo lại; xem mục Khảo sát Playback bên dưới để phân biệt giảm MB, giảm CPU và playback đúng. Không chuyển giải pháp chẩn đoán player thành lời hứa đã tối ưu chính ASS.

## Dual-Clock FBF (near-lossless) và cảnh báo phình vector grain

- **Cảnh báo phình vector grain:** không xuất hạt phim/texture nhiễu bằng hàng nghìn lệnh drawing `\p1` lặp lại. Thực nghiệm cho thấy chuyển vector grain sang font glyph `\fnGrain` giảm dung lượng từ **~10.5 MB xuống ~705 KB** (`10,538.8 KB -> 705.3 KB`). Sau khi ghép/sửa, khóa chính xác tên family (ví dụ tránh trôi `\fnGrain Medium` ↔ `\fnGrain`).
  - *Tối ưu cache glyph grain:* dùng bảng ký tự nhỏ (khoảng `16–20` glyph thay vì cả `52` chữ cái `A–Za–z`), **1 cỡ `\fs` duy nhất**, `\pos` số nguyên, không xoay và không `\blur` (xoay vòng vài pool lưới nhỏ) để tránh spike cold-cache và giảm `p95` khung đầu.
- **Dual-Clock FBF là *near-lossless*, không phải lossless tuyệt đối:** tách đồng hồ của lớp hình học/mask (biến đổi chậm hoặc chỉ rung subpixel) khỏi đồng hồ của lớp hạt/texture grain (đổi mỗi frame). Gom các frame mask liên tiếp có độ lệch subpixel nhỏ về cùng tâm nhóm `(mx, my)` (ví dụ ngưỡng `0.25 px`) có thể giảm ~54–56% dung lượng và ~58% số dòng, nhưng vẫn phát sinh sai số nhỏ (~`0.13 px` trung bình, `0.25 px` tối đa, bước nhảy giữa hai nhóm ~`0.45 px`).
  - *Nén quỹ đạo bằng `\move` tuyến tính (RDP/greedy):* với shape tĩnh dung lượng lớn đang rung/trượt subpixel, gom các chuỗi frame gần thẳng thành đoạn `\move(x0,y0,x1,y1,t1,t2)` không chồng lấp thay vì lặp nhiều dòng `\pos` nhảy bậc. Có thể nới ngưỡng sai số lên `~0.20 px` để giảm mạnh số dòng mà chuyển động vẫn mượt (lưu ý `lint-tags` có thể báo advisory `move_velocity_jump` vô hại khi mô phỏng rung phi tuyến). Đồng thời bỏ các tag thừa như `\bord0\shad0` nếu Style gốc đã đặt `Outline=0, Shadow=0`.
- **5 guard bắt buộc khi gom span Dual-Clock (từ chối gom nếu vi phạm bất kỳ guard nào):**
  1. **Khớp byte-for-byte ngoài vị trí:** mọi tag/text ngoài phép tịnh tiến `\pos`/`\clip` phải giống hệt nhau; không bao giờ gom event chứa `\t`, `\move`, `\fad`, hoặc màu/alpha/blur/grain đang animate.
  2. **Loại trừ tường minh & tự động:** tôn trọng cờ loại trừ theo actor/layer (`--keep-fbf-actor`, `--keep-fbf-layer`) và tự động bỏ qua event có text/shape/grain thay đổi.
  3. **Guard dịch chuyển góc bbox (rotation/scale):** khi có `\frz`, `\fscx`, `\fscy`, `\fax`, `\fay`, phải kiểm tra độ dịch chuyển lớn nhất của **4 góc bbox** `<= max_px_err`, không chỉ kiểm tâm `(dx, dy)`.
  4. **Guard đồng bộ `clip` ghép cặp:** các lớp FBF gắn theo mask (như `grain_hi`/`grain_lo`) phải kéo `\clip` bám đúng tọa độ `(mx, my)` của nhóm mask đang giữ, nếu không grain sẽ trượt khỏi mép mask.
  5. **Guard độ sắc nét & smooth-pan judder:** không dùng ngưỡng `> 0.10 px` khi `\blur < 1.5` **hoặc** khi phát hiện vận tốc đơn điệu (pan mượt) qua `>= 4` frame liên tiếp; ngưỡng `0.25 px` chỉ an toàn trên mask mềm (`\blur >= 2.0`) có rung nhiễu nhẹ, nếu không bước nhảy ~`0.45 px` sẽ lộ giật 2s/3s.

Luôn chạy cổng kiểm chứng RGBA diff (`libass_render.py` + `visual_evidence.py compare`) trên các frame mẫu trước/sau khi gom và ghi rõ kết quả là **near-lossless**.

### Bộ pass tối ưu tự động trong `ass_optimize.py` & Profiler điểm nghẽn trong `libass_render.py`

| Cờ CLI | Bản chất | Tác dụng chính |
|---|---|---|
| `ass_optimize.py --minify` | **Lossless 100%** | Gộp `{...}{...}` liền kề (tránh `\k*`), xóa tag trùng Style/bị ghi đè, rút gọn hex `&H00...&` & số thập phân, chuẩn hóa `\p1`, **hạ vector `\clip` chữ nhật 4 đỉnh → rect `\clip`**, phát hiện `\be`, `Outline>0` + `\3a&HFF&`, `\shad` lẻ và ứng viên `ass2ttf`. |
| `ass_optimize.py --factor-styles` | **Lossless 100%** | Rút cụm tag tĩnh lặp lại ở đầu nhóm FBF lớn (`>= 10` dòng) lên `[V4+ Styles]` để giảm dung lượng mà giữ nguyên cây render. |
| `ass_optimize.py --split-islands` | **Lossless 100%** | Tách các subpath `m ...` tách rời có khoảng trống rỗng lớn (sparsity `< 0.35`, guard an toàn cả biên `\blur`/`\bord`) trong `\p1` thành nhiều dòng nhỏ để cắt 5–20× diện tích raster/blur. |
| `ass_optimize.py --fit-move` | **Near-lossless** | Nén chuỗi FBF tịnh tiến thành các đoạn `\move(x0,y0,x1,y1,t1,t2)` bằng thuật toán RDP theo `--max-px-err` (giữ guard thứ tự blend cùng layer), cắt mạnh dung lượng và giữ hit `outline_cache`. |
| `libass_render.py --hotspot-by layer\|actor\|style` | **Profiler** | Tự cô lập và xếp hạng nhóm ngốn CPU, `bitmap_area_pixels`, `max_single_bitmap_area_pixels` và `overdraw_ratio` tại frame peak thay cho bisect thủ công. |

## Encode với giới hạn dung lượng hoặc nguồn tách rời

Khi user giữ 1080p nhưng đặt trần bytes, chọn codec/preset theo target decode và đo chất lượng chữ/sign trên nền chuyển động. CRF là quality control, không bảo đảm trần file; có thể ước tính video bitrate `8 * target_bytes / duration_seconds - audio_bitrate - overhead`, chừa margin rồi dùng bitrate control/two-pass khi cần. Không dùng giới hạn ghi file để cắt đứt output và gọi đó là encode đạt duration. Encode lại từ raw để tránh generation loss; giữ resolution nếu đã được yêu cầu.

Video, audio và ASS riêng có thể dùng cùng absolute timeline hoặc clip-relative clocks khác nhau. Probe cả hai nguồn, xác minh sync/cut rồi áp một phép đổi đồng hồ thống nhất. Burn ASS trước trim ở timeline gốc hoặc shift cue khi burn sau trim: chọn một cách, không trừ offset hai lần. Audio dài hơn hình cần cắt theo deliverable đã yêu cầu, không suy sync từ duration bằng nhau. Kiểm tra đầu/đuôi và nhiều anchor giữa clip.

Font mapping thay bằng font gần giống không là font đúng; nếu phải fallback cần nói rõ và xem glyph/layout thật. Zip font chỉ là nguồn attachment, giải nén vào folder task rồi nạp renderer, không tự cài hệ thống. Kiểm tra decoded output, audio sync, bytes/resolution, actual subtitle frames và metadata; upload/library failure không phủ định local file nhưng phải báo đúng phần nào đã giao thành công.

Với matrix/palette đọc [color-palette-validation.md](color-palette-validation.md). Giữ file cũ và variant đã yêu cầu riêng, không ghi đè một bản render tốt chỉ để thử codec khác.

## Ngân sách Softsub theo đích phát (Desktop `mpv` vs Web `JASSUB` WASM) & Cổng Telemetry

| Chỉ số kỹ thuật | Desktop `mpv` (native CPU) | Web `JASSUB` / `SubtitlesOctopus` (WASM) | Công cụ kiểm soát trong `ass-studio` |
|---|---|---|---|
| Frame render budget (23.976 fps) | `<= 12–16 ms` ở peak (để chừa decode/blend) | `<= 6–8 ms` ở peak (WASM chậm ~3–5×, dễ giật UI) | `libass_render.py --summary-stats --fresh` |
| Gradient nhiều lớp | Cho phép strip `--coalesce` (`<= 40` dòng) | Ưu tiên `magic-gradient` (2–3 lớp) hoặc `gradient-by-char` | `motion_studio.py magic-gradient`, `ass_optimize.py --coalesce-gradients` |
| Shape phức tạp lặp nhiều frame | `<= 2,000` đỉnh tổng / frame | `<= 400` đỉnh tổng / frame; đóng gói `ass2ttf` khi lặp nhiều | `ass_tools.py ass2ttf`, `ass_optimize.py --prune-invisible` |
| Font fallback im lặng | Bắt buộc = `0` fallback trước khi bàn giao | Bắt buộc = `0` fallback + nhúng/subset đủ glyph | `libass_render.py --fail-on-font-fallback` (hook `ass_set_message_cb`) |
| Tương thích tag / bảo mật | Cấm `BorderStyle=4`, `Encoding=-1`, `\fay` trên dấu Việt (`libass < 0.17.5`), NUL/Automation header (`CVE-2026-92705`) | Cùng quy tắc trên + tránh attachment font > 5 MB | `ass_tools.py lint-tags --strict`, `ass_tools.py font-subset` |

- **Cổng font subsetting & tuân thủ EULA (`ass_tools.py font-subset`):** trước khi subset/đổi tên font đính kèm MKV hoặc Web, kiểm tra giấy phép font (OFL/Apache/MIT cho phép subset; font thương mại có thể cấm sửa đổi hoặc giới hạn phân phối). Luôn giữ `layout_features=['*']` để không làm rơi GPOS mark-anchoring của dấu tiếng Việt và luôn render lại qua `libass_render.py --fail-on-font-fallback` sau khi subset.

---

## Khảo sát Playback, Drop Frame & Định lý Sync FBF Chống Dead-Zone

- **Phân biệt nguyên nhân drop frame**: Tách biệt **quá tải render** (CPU/draw-call/blur lớn — kiểm bằng `mpv -v` và `libass_render.py --summary-stats`) với **rụng frame do lệch pha timestamp / dead-zone** (sự kiện FBF 10ms rơi vào khoảng chết 31.7ms giữa 2 frame 23.976fps khiến `start_ms <= pts_ms < end_ms` sai).
- **Hai điều cấm khi sync FBF WEB ↔ BD**: (1) Cấm tính thời lượng qua số nguyên frame `round(t_end*fps) - round(t_start*fps)` làm dòng 10ms biến thành `0.00s`; (2) Cấm tự ý kéo dài duration lên `0.04s` làm đè layer animation khi chưa được phép.
- **Định lý bao phủ Millisecond Floor Division (`ass_tools.py sync-fbf --rounding floor`)**: Với $N_{\text{target}} = \operatorname{round}(t_{\text{start\_orig}} \cdot \text{fps}) + \text{offset\_frames}$ và $\text{pts\_ms} = \operatorname{round}(N_{\text{target}} \cdot 1001000 / 24000)$, lấy $\text{Start}_{\text{cs}} = \lfloor \text{pts\_ms} / 10 \rfloor$, $\text{Start}_{\text{ms}} = 10 \cdot \text{Start}_{\text{cs}}$, $\text{End}_{\text{ms}} = \text{Start}_{\text{ms}} + \text{Duration}_{\text{orig\_ms}}$ $\implies \text{Start}_{\text{ms}} \le \text{pts\_ms} < \text{End}_{\text{ms}}$ luôn đúng 100%. Khi sync theo chuẩn Aegisub/SubKt trung điểm giữa hai frame, bật `--rounding midframe`; sync thoại theo audio dùng `shot_detect.py sync-alass`. Kiểm biên cuối exclusive `[Start, End)` để không hụt 1cs ở frame cuối.

