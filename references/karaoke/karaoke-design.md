# Karaoke có thiết kế, nhịp và nguồn chỉnh được

## 0. Ma Trận Chọn Chiến Lược Theo Độ Phức Tạp (Agent-First)

| Dạng karaoke / KFX | Chiến lược khuyên dùng | Cổng nghiệm thu bắt buộc |
|---|---|---|
| **Sửa nhỏ / kiểm timing / đổi style hoặc fade đơn giản** | Dùng `kfx_inspect.py` kiểm cấu trúc & clock → sửa trực tiếp source/native tag (`\k`, `\t`, `gradient-by-char`, `reveal-phantom`); **không** bake FBF toàn bài | `ass_tools.py compare` + `preview-burn --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png` tại nốt ngắn/dài |
| **KFX nhiều lớp / biến hình từng grapheme / đa tập OP-ED** | Tách rõ `sung_start/end` (content clock) khỏi visibility clock; dùng generator deterministic / `motion_studio.py compile` cho phần lặp nhiều syllable | Soi `qa_2x.png` đầu/giữa/cuối highlight, đoạn giao 2 câu + đo `libass_render.py --summary-stats` |

## Đọc nguồn và chốt ngôn ngữ hình

Tìm editable source, source comments, generator, config và output hiện hành. Nếu chỉ có rendered ASS, dựng lại nguồn từ các lớp chữ/nhịp bằng đối chiếu; không dùng mọi Dialogue effect như một cue lời riêng. Xác nhận câu, syllable, ngôn ngữ, chính tả, font/layout và timing. Giữ rendered master để so sánh khi thay dịch/font.

Nếu source dùng KFX Templater, đọc [kfx-templater-compatibility.md](kfx-templater-compatibility.md) trước khi sửa marker Effect hoặc chạy macro. Bản gốc, karaOK và The0x539 khác cú pháp; `fx` được sinh có thể bị dọn khi apply. Không chạy trên master nếu còn effect `fx` ngoài phần đang rebuild.

Xem OP thật: motifs, màu, camera, texture, cut và chỗ trống chữ. Đề xuất cơ chế có liên hệ với hình và đủ rõ để triển khai. Một motif filmstrip có thể vừa là cửa sổ hình vừa đưa chữ ra; nó không buộc có lỗ sprocket phức tạp, noise, particle hay glow. Làm đoạn đại diện cả intro và highlight; sửa theo phản hồi trên chính bản mới nhất.

## Hai đồng hồ và deadline từng chữ

Lưu nguồn timing thành các khoảng tuyệt đối `[sung_start_i, sung_end_i)`, text/syllable index và mapping glyph. Nếu người dùng đã time nhạc chuẩn, giữ toàn bộ các mốc này; không dời highlight để cứu intro, không bỏ syllable ngắn hay nhấn cuối câu. Duration `\k` thường tính bằng centisecond; `\kt` cần xét hỗ trợ của target.

Intro/outro là visibility clock riêng. Với glyph hoặc syllable i, cần `settled_i <= sung_start_i` nếu thiết kế yêu cầu chữ ổn định khi hát. Không mặc định `settled_last <= sung_start_first`: các chữ đầu ổn định có thể hát trong lúc chữ sau còn vào. Deadline cục bộ thường tạo chuyển động thong thả hơn một trigger chung cho cả dòng.

Nếu cue không đủ thời gian: xét gap, cut và yêu cầu người dùng trước khi mở rộng visibility window. Có thể rút intro vừa đủ, bắt đầu intro trước cue, cho out câu trước chồng in câu sau, hoặc bỏ intro cho dòng đầu ở cut; lựa chọn tùy brief. Không tự dịch đồng hồ hát. Chỉ hỏi khi lựa chọn thực sự còn xung đột chưa được người dùng giải quyết.

Một event karaoke native kéo Start sớm sẽ dịch cả nhịp tích lũy nếu không bù. Tách intro/base khỏi event nhấn dùng clock nguồn, hoặc tính bù rõ trong generator và chứng minh lại mọi khoảng. Đừng chỉ so tổng duration rồi bỏ lỡ mốc bên trong.

## Layout glyph và các lớp

Giữ grapheme cluster, dấu Việt, khoảng trắng và punctuation; chia codepoint đơn giản có thể tách dấu khỏi chữ. Dùng shaping/render của font thật, cả prefix và context kerning, để lấy vị trí glyph/syllable. Không cộng bounding box từng chữ rời rồi cho rằng bằng layout cả dòng. Giữ source Text nguyên bản; việc chuẩn hóa Unicode để đo không được âm thầm đổi câu đã duyệt.

Mỗi thành phần nên có vai trò rõ: base chưa hát, active highlight, film cửa sổ/shape, outro. Nếu chữ khởi đầu trong một ô film, xác định transform từ vị trí ô/cửa sổ đến vị trí chuẩn và tiến trình từng chữ; xem frame nơi nó rời ô, scale/position settle và giao với lớp đang hát. Một clip ngang cả dòng không tự tái hiện cơ chế này.

## Outro và continuous lines

Outro phải áp nhất quán lên base, active highlight và các bản sao của cùng glyph. Không để base tan hết mà layer đang hát vẫn hiện. Tính hạn biến mất theo `sung_end_i`, visibility window và alpha của mọi lớp; giữ nhấn đầy đủ tới mốc được yêu cầu. Không sinh highlight mới sau khi toàn glyph đã invisible.

Nếu brief yêu cầu đơn giản, fade alpha native từng grapheme thường đủ; ví dụ `\t(1200,1600,\alpha&HFF&)` dùng thời gian tương đối của đúng event. Giữ alpha ban đầu/từng kênh của thiết kế, không chèn global alpha làm mất khác biệt lớp.

Với câu nối sát, dùng một timeline phase/chuyển động chung để lead-in sau và lead-out trước chạy đều. Kiểm tra thật các đoạn giao, stack và readability; không xử lý mỗi câu độc lập rồi ráp mà chưa xem điểm nối.

## Palette, rung và deterministic generation

Palette theo grade đã đo có thể gồm trạng thái tự nhiên/lạnh, cut đổi tức thời và curve hồi màu; chuyển absolute video time sang relative `\t` riêng cho mỗi event. Giữ thứ tự ưu tiên màu palette và accent karaoke. Cảnh mới hoặc grade đã kết thúc không tự lặp nhịp màu cũ.

Nếu dùng rung phim, chọn cadence/biên độ theo footage và kích thước hiển thị, áp ở lớp cần nhấn. Pivot gần glyph hạn chế roll biến thành lệch vị trí lớn. Dùng seed và clock nhất quán; về vị trí chuẩn khi chuyển sang lớp đứng yên nếu cần. Không chia mọi base/shape thành FBF chỉ để rung một âm tiết.

## Kiểm chứng

Đối chiếu toàn bộ clock manifest, đầy đủ syllable và glyph, không gap/overlap nhấn sai. Render đầu/giữa/cuối mỗi khoảng nhấn quan trọng, nốt ngắn/dài, first cut, outro và giao hai câu. So source comments/font/layout và phần effect ngoài phạm vi. Đánh giá ở playback bình thường; crop phóng lớn chỉ hỗ trợ.

Giữ source ASS + generator + config, và output render tách rõ. Generator phải tái tạo được từ frozen input, không tự ghi đè các tập. Đo hiệu suất theo [render-performance.md](../qc-delivery/render-performance.md), rồi mới triển khai hàng loạt.

Đổi lời/font/alignment trên rendered master cần thêm kiểm chứng layout và source roundtrip (xem mục retarget bên dưới). Border/blur của mỗi char phải ở dưới fill các char liên quan khi thiết kế cần, không để viền char kế che ruột char trước. Palette quay vòng/phase xuyên dòng xem [color-palette-validation.md](../qc-delivery/color-palette-validation.md).

## Lưới nhịp BPM (chỉ FX) & J/L Overlap

- **Quy tắc bất biến**: `sung_start/end` là ground truth — **cấm quantize `\k`** theo BPM. Lưới beat chỉ dùng để lái FX accent hoặc suy ngược BPM từ median IOI của sung onsets:
  $$f_k = \operatorname{round}\!\left(t_{\text{beat1}} \cdot \text{fps} + k \cdot \frac{60}{\text{BPM}} \cdot \text{fps}\right)$$
  (cộng dồn trước khi làm tròn để tránh trôi tích lũy; báo sai lệch residual khi snap FX trong `<= 1–2f`). Audio/SFX/onset luôn đi trước hoặc đúng nhịp — không dời sub trễ sau onset.
- **J/L overlap & hold mặc định** (override bằng footage): dòng sau lead-in `6–12f` trước cue, dòng trước lead-out `12–24f` sau cue; dòng cuối hold `>= 0.5s`; stagger ký tự `40–80ms`, trần tổng reveal `600–800ms`. Xem thêm [problem-solving.md](../core/problem-solving.md).

---

## Chọn tự động hóa: Templater, Generator, `aegisub-cli` & `motion_studio.py`

- **Karaoke Templater vs Generator**: Templater hợp khi nguồn là `\k`/`\kf`/`\ko` có quy tắc lặp theo line/syllable/char và giữ template trong ASS — bắt buộc chọn đúng implementation ([kfx-templater-compatibility.md](kfx-templater-compatibility.md): Aegisub gốc vs The0x539 khác nhau ở source/output và xóa `fx` cũ). Generator Python tất định hợp khi có nhiều clock, trajectory đo trên video, màu theo grade hoặc shape phức tạp; sinh idempotent từ source có seed/config rõ, không dùng output đã sinh làm input.
- **`aegisub-cli` & thuần Python thay thế**: `aegisub-cli` chỉ chạy macro Automation (không gọi export filter; xem [aegisub-cli.md](aegisub-cli.md)). Khi headless hoặc thiếu DependencyControl/GUI, gọi trực tiếp thuật toán tương đương trong `scripts/motion_studio.py`: `quad-to-ass3d` ($d=312.5$), `text-to-shape`, `clip-gradient --separate-border-layer` (chi tiết trong [sign-fx-recipes.md](../typeset-motion/sign-fx-recipes.md)). Với tracking từ Blender → AAE, xem [craft-apps-integration.md](../typeset-motion/craft-apps-integration.md) và [typesetting-tracking.md](../typeset-motion/typesetting-tracking.md).
- **Ranh giới renderer**: `PlayRes` ảnh hưởng vị trí/cỡ; `LayoutRes` ảnh hưởng blur, phối cảnh `\frx`/`\fry` và độ rộng chữ. Đánh giá hiệu năng qua bitmap/cache/lớp thực tế trên `libass` ([render-performance.md](../qc-delivery/render-performance.md)), không suy từ số dòng ASS.

---

## Dịch lời nhạc, khôi phục source & retarget layout

- **Hợp đồng lời nhạc**: Đọc trọn mạch từ ngôn ngữ gốc, giữ hình tượng/chủ thể/phủ định và cấu trúc số lượng event được giao (ví dụ đúng N event gốc khi chỉ thay lời Việt, không tự gộp dòng hay bỏ cụm upper/lower khi chưa yêu cầu).
- **Khôi phục source & đổi số glyph**: Inventory base/highlight/border/particle/clip theo cue/syllable, giữ master nguyên làm ground truth. Khi đổi lời/font, không map mù theo tỷ lệ index làm rớt dấu/cụm âm tiết; đo advance/kerning trên chuỗi shaped liền có đủ dấu cách thay vì cộng bbox glyph rời.
- **Tách lỗi spacing và viền**: Ưu tiên 1 chuỗi shaped liên tục nếu chỉ đổi màu theo âm tiết; khi buộc tách char/syllable, tách border/blur xuống lớp dưới để viền char B không đè lên ruột char A; không dùng `\clip` để che sai spacing.
- **Biến thể căn lề (Layout variants)**: Căn phải/trái không chỉ đổi `Alignment` — phải dịch đồng bộ origin toàn dòng, Event `MarginL/R`, glyph, clips và particle anchors, rồi test trên câu dài/ngắn/dấu Việt trên video thật.

