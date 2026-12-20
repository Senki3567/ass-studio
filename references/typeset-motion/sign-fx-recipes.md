# FX cho sign: chọn cơ chế theo footage

Đọc sau [typesetting-tracking.md](typesetting-tracking.md) khi sign cần nhiều lớp, mask, gradient, blur hoặc biến hình. Dựng một đoạn ngắn trên footage gốc và giữ text/font/shape nguồn chỉnh được. [Phos: Blur and Glow](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Blur%20and%20Glow/) và [Masking](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Masking/) mô tả những thành phần cơ bản; số layer/cường độ là lựa chọn theo ảnh, không là preset chung.

> **Ma trận chọn nhanh (Agent-First)**:
> - **Sign tĩnh / nền phẳng hoặc gradient nhẹ**: Dùng `visual_evidence.py ruler-crop --points "..."` lấy đúng tọa độ + mã màu ASS `&HBBGGRR&` đa điểm rồi viết thẳng 1–4 dòng ASS (`\p1` nền mềm `\blur` + chữ) — **không** gọi engine nặng.
> - **Sign có nền vân phức tạp / nhiều lớp FX / lặp nhiều frame**: Dùng primitive DepCtrl (`motion_studio.py magic-gradient`, `double-border`, `extrude-3d`, `shape_ops.py`) kết hợp tinh chỉnh thẩm mỹ của Agent.
> - **Cổng nghiệm thu bắt buộc**: Sau khi sửa ASS, luôn chạy `visual_evidence.py preview-burn ep.ass --video v.mkv --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png --force --compact` để soi bằng mắt viền đè nền, độ `\blur` và vùng giữa fade.

| Hình cần đạt | Cấu trúc ứng viên | Kiểm tra dễ bỏ sót |
|---|---|---|
| Chữ cùng bề mặt, chỉ tịnh tiến/xoay/scale | Text source + `\pos`/`\move`/`\frz`/`\fscx`/`\fscy` quanh pivot | Chữ Việt, baseline và outline có cùng chuyển động với nền không? |
| Chữ có viền, viền kép, glow | Fill đọc được ở trên; từng viền/outer glow riêng dưới, blur và alpha của glow độc lập | Chồng lớp làm nét dày/đục quá, glow che glyph kế, bitmap quá rộng |
| Chữ nằm trên bảng phải che JP gốc | Mask shape dưới chữ; clip/shape chia theo vùng che và occlusion | Mép antialias có hở; fade chữ làm JP gốc lộ bên dưới |
| Chữ bị vật thể trong cảnh che | Sign và mask occluder theo hai vùng/layer; có thể shape/clip FBF ở đoạn giao | Frame đầu/cuối che khuất, rìa vật thể, motion blur, thứ tự layer |
| Wipe/gradient/chuyển màu | Ưu tiên `\t`/`\clip` native khi đủ; chia band/shape hoặc FBF nếu biên/màu theo hình biến đổi | Banding, dấu Việt bị tách, sai BGR/alpha, clip mép cứng |

## Cách dựng và khoanh lỗi hình học nhiều lớp

- Tách yêu cầu thành chữ, phần che chữ gốc, vật thể che phía trước và lớp trang trí. Dựng bản tối thiểu đọc được trước, rồi thêm từng lớp có chức năng. “Mềm hơn” có thể là blur, alpha, độ nặng nét hoặc easing; chọn bằng ảnh hiện hành và thử riêng các thuộc tính ấy.
- Với cắt/gọt shape: ghi contour đang ở local hay screen space, drawing/clip scale, anchor và transform. Thử một đường cắt rõ trên bản tĩnh trước khi áp Boolean cả track. So silhouette có/không clip, holes và mép antialias; `merge` drawing commands không thay phép hợp hình học.
- Khi có đường nối/hở: render từng miếng trên nền tương phản, rồi render toàn bộ để kiểm alpha chồng, blur và cạnh clip cứng. Chỉnh hình học/overlap có kiểm soát; không tăng outline toàn chữ chỉ để che một seam ở mask.
- Với mask trên nền có texture/gradient hoặc đang fade, thử ngay frame khó nhất giữa fade/occlusion. Nếu mask phẳng không tái tạo được nền, cân nhắc đặt dịch cạnh sign, dựng nền cục bộ hoặc cơ chế khác theo brief; thêm nhiều lớp màu phẳng chưa giải quyết được texture bị lộ.
- Để làm shape/glyph editable, giữ text/font/outline gốc và phép biến đổi. Sau simplify/flatten/bake, so bản cũ và mới ở scale mục tiêu, đặc biệt dấu/counter/góc nhọn; số điểm ít hơn chỉ là một đặc tính dữ liệu.

Đọc [geometry-animation.md](geometry-animation.md) khi shape đổi theo phase; [color-palette-validation.md](../qc-delivery/color-palette-validation.md) khi lỗi đến từ alpha/màu; [typesetting-tracking.md](typesetting-tracking.md) khi layer đúng hình nhưng lệch vật thể.

## Mask và fade

Mask che JP gốc phải còn che trong suốt lúc chữ dịch đang fade; nếu mask cũng fade, chữ cũ có thể lộ. Chọn cách theo footage: đặt dịch ngoài vùng gốc, rút fade, mở rộng thời lượng mask, điều màu nền, hoặc tái dựng nền ngắn. Render frame trong **giữa fade**, không chỉ trạng thái hoàn tất. Phos nêu các lựa chọn và ví dụ nền chuyển động; không tự coi một cách là mặc định.

Với Shapery, `Clip to Shape` để tạo mask chỉnh được, `Shape to Clip` để tái dùng biên, `Shape Clipper` có thể loại phần shape ngoài clip thay vì giữ một mép clip cứng. `Shape Expand` bake tag vào contour, `Shape Merge` chỉ nối drawing commands, không tự boolean union; `Pathfinder` mới làm union/intersect/difference. Kiểm contour lỗ và winding sau thao tác. `Simplify`/`Flatten` thay đường hình, phải so silhouette trước/sau. Những macro này chỉ áp trên bản sao, so toàn bộ Text, Style, timing và các event ngoài selection.

## Nền hữu cơ ôm chữ và chuyển hình

Với mây/khói hoặc nền nhiều búp ôm hai dòng, lấy vùng **ink đã render** của từng dòng cùng outline/blur cần giữ làm căn cứ, không chỉ bounding box font hay chung một `\an`. Hai dòng dài ngắn khác nhau có thể cần vai/bậc trong silhouette. Giữ khoảng đệm theo đường chữ và kiểm riêng mép trên/dưới/hai bên; gọt đỉnh toàn cục để sửa một chỗ nhô có thể làm mất margin ở câu khác. Căn mép Nhật–Việt theo ink thật vì sidebearing font khác nhau; bù vị trí phải đi theo mọi state intro/stable/continuous/outro và mask, không chỉ frame ổn định.

“Tự nhiên” cần hình mẫu và ràng buộc quan sát được: nhịp búp lớn nhỏ/khoảng cách/độ cao khác nhau, mật độ phù hợp và biến thể theo từng cặp chữ. Random noise hoặc chuỗi hình tròn bán kính đều không tự thành mây. Giữ mẫu/seed nhất quán trong một đối tượng để không rung hình giữa frame; kiểm câu ngắn, câu dài và cặp lệch độ dài trước khi nhân toàn bài. Khi yêu cầu chỉ sửa bước hụt và đỉnh cao trên bản đã chốt, giữ các đặc điểm tốt của bản đó thay vì tạo một silhouette mới cho mọi câu.

Phân biệt đổi màu **theo không gian** (mảng sáng/xanh cùng tồn tại) với đổi màu theo thời gian; lời yêu cầu chất liệu mây không tự là một `\t` đổi màu toàn khối. Với “nhiều mảng nhỏ hợp thành khối lớn rồi rã”, phải theo dõi chính cấu trúc hình qua phase; vài hạt phóng to cộng một khối nền fade-in độc lập không đáp ứng cơ chế ấy. `\t` chỉ nội suy các thuộc tính được renderer hỗ trợ, không morph đường drawing/vector clip tùy ý; dùng generator/FBF khi contour thật sự đổi. [Aegisub: Animated transform](https://aegisub.org/docs/latest/ass_tags/#animated-transform).

Đặt cửa sổ phase chung cho chữ và nền khi brief yêu cầu chúng liên kết. Mask reveal, alpha fade và blur là các lớp điều khiển khác nhau; người dùng có thể muốn kết hợp cả ba. Giữ continuous đã duyệt, không tự thêm trượt/bounce để “mượt hơn”. Kiểm đoạn nối cả hai phía với tiến trình dùng chung, độ phủ/độ đục và motion của từng lớp, rồi xem đầu–giữa–cuối pha thay vì chỉ hình mây hoàn chỉnh.

## Clip quang học, Zero-Mean Grain, Wipe mềm và bảo toàn tag

- **Surface clip (halation/glow) vs ink clip (dark shade):** tách hai phạm vi cắt theo vật lý ánh sáng. Các lớp bóng tối/bóng đổ trên nét chữ (`TextShade*`) phải clip chặt theo **ink clip** (`text_clip_p2`, đúng biên mực chữ) để không lem tối ra nền; ngược lại, các lớp lóe sáng/quầng quang (`halation`/`glow`, `TextLight*`) phải clip theo **surface clip** (`outer_p2`, biên bề mặt giấy/bảng) để ánh sáng lan tự nhiên qua mép nét chữ.
- **Zero-Mean Grain (`mean_rgb ± Δ`, cùng `\1a`):** để thêm nhiễu hạt phim mà không làm lệch tông sáng/màu trung bình của sign, luôn dựng cặp hạt sáng–tối đối xứng `grain_hi = mean_rgb + Δ` và `grain_lo = mean_rgb - Δ` với **cùng giá trị `\1a`** (ví dụ `mean_rgb ± 60` hoặc lệch theo kênh như `core_rgb ± (34, 8, 10)`). Kiểm chéo độ nhiễu cao tần `HF std` (`im - GaussianBlur(im, sigma=1.5)`) bên trong vùng mask so với vòng nền ngoài.
  - *Tách 2 tầng theo vùng màu:* tránh dùng chung 1 bộ màu grain cho cả nền và chữ khác màu. Khi không muốn tốn glyph-clip riêng cho chữ, đặt `grain_bg` **dưới** chữ (bù chroma/luma theo màu nền) và `grain_over` **trên** chữ (đen/trắng cân bằng alpha để `mean_delta ≈ 0` trên cả vùng tối lẫn vùng sáng).
  - *Grain động theo flicker nền:* khi màu nền dao động `dRGB_k` giữa các frame, cộng cùng `dRGB_k` vào màu `grain_bg` để giữ hiệu màu `C - B` ổn định qua cả shot.
- **Làm mỏng/dày nét chữ (offsetting & SDF fallback):** khi font thiếu weight phù hợp, ưu tiên `shape_ops.py offset` (tương đương offsetting trong Aegisub/Shapery) trên shape sạch để giữ biên mượt và số đỉnh gọn. Nếu buộc phải làm mỏng chữ đã có phối cảnh 3D/raster, dùng SDF (`cv2.distanceTransform` trên alpha supersampled) kèm giới hạn bảo vệ dấu nhỏ, kiểm chứng số connected components trước/sau không đổi, xuất `\p2` chuẩn hóa về `(0, 0)` với `\an7`, và **bắt buộc giữ nguyên `Comment:` chữ thật ở frame neo** để còn sửa văn bản về sau.
- **`erode` trước khi lấy mẫu màu lõi (core color sampling):** thu nhỏ mask bằng phép bào mòn (`cv2.erode`) trước khi tính trung bình màu lõi (và dùng normalized-convolution masked Gaussian denoise khi cần) để loại bỏ pixel antialias, halation hoặc viền nền bị pha trộn tại mép chữ.
- **Mask hữu cơ tối giản không đặt `\clip` cứng bên ngoài:** tránh bọc các lớp mask bằng một `\clip` ngoài cạnh cứng (dễ tạo đường nối dọc/seam lộ rõ trên nền mềm hoặc gradient). Hãy xây silhouette mask tối giản, hữu cơ kèm `\blur` và overlap có kiểm soát thay vì cắt cụt bằng `\clip` cứng.
- **Bảo toàn tag thể hiện ý đồ người dùng (User-Intent tags):** khi tái sinh/tối ưu/Việt hóa sign từ script nền, **không** lặng lẽ xóa các thủ pháp styling đặc thù của tác giả — ví dụ bộ tag `\bord0.46\shad0.001\1a&HFF&\3a&HFF&\4c` (ẩn fill/viền gốc, dùng shadow siêu nhỏ để dựng màu/mềm nét). Luôn đối chiếu dấu vân tay style trước/sau trước khi chốt.
- **Wipe mềm N-band (N-band feathered wipe) vs Sutherland-Hodgman grain-clip:** phân biệt rõ hai cơ chế khác nhau, tránh dùng một nửa mặt phẳng `\clip` cứng cộng rèm đen `\p1` (dễ lộ vạch tối tại biên wipe):
  - *Wipe mềm cho chữ (N-band feathered wipe):* chia vùng biên wipe thành `N` dải hình bình hành nghiêng **rời nhau** (`\clip(1,...)`) với alpha tăng dần theo bậc (ví dụ 7 dải với độ đục `[0.10, 0.24, 0.42, 0.62, 0.80, 0.92, 1.00]` trải trên `[-6, +6] px`).
  - *Cắt polygon hạt/nét (Sutherland-Hodgman):* vì ASS chỉ cho phép **một** `\clip` trên mỗi event, khi lớp grain/nét đã cần `\clip` theo silhouette chữ mà vẫn phải đi qua wipe, hãy giao hình học đa giác silhouette với nửa mặt phẳng wipe (`a*x + b*y + c >= 0`) bằng thuật toán Sutherland-Hodgman rồi xuất kết quả thành `\clip` duy nhất.
- **Công thức đặc thù từng shot (không đưa vào core CLI):** các hiệu ứng như **Voronoi shatter** (vỡ mảnh giải tích bằng `shapely.ops.voronoi_diagram` tùy chọn + `orient()` + chuẩn hóa `[0..w]×[0..h]`) hay **K-means gouache** (vector hóa clean-plate như `K=28` + `MORPH_CLOSE`) phụ thuộc mạnh vào đạo diễn cảnh, tham số `K`/biên độ vỡ và dễ gây banding nếu tự động hóa mù; giữ chúng ở mức recipe viết script riêng theo từng shot, **không** ép vào core CLI.

## Ma trận chọn công cụ DepCtrl Craft & Vector CPU

Các công thức fansub truyền thống (DependencyControl) đã được chuẩn hóa thành lệnh CLI thuần Python trong `motion_studio.py` (`depctrl_craft.py`), `shape_ops.py`, `ass_optimize.py` và `font_pack.py`:

| Bài toán thực chiến | Lệnh khuyên dùng | Khi nào ưu tiên / lưu ý tránh bẫy |
|---|---|---|
| Gradient mềm góc bất kỳ, cần nhẹ cache / JASSUB | `motion_studio.py magic-gradient` | Chỉ tốn 2–3 layer `\blur` thay vì 40–120 strip; ưu tiên cho bảng/thẻ nền mềm |
| Gradient sắc nét nhiều stop theo trục ngang/dọc | `motion_studio.py clip-gradient --space oklab --coalesce` (hoặc `ass_optimize.py --coalesce-gradients`) | `--coalesce` gộp các dải cạnh kề trùng màu BGR, cắt 30–60% số dòng mà giữ nguyên pixel |
| Gradient theo từng ký tự trong 1 dòng duy nhất | `motion_studio.py gradient-by-char` | Tách grapheme NFC an toàn cho dấu tiếng Việt; giữ 1 dòng duy nhất |
| Typewriter / hiện chữ dần không nhảy căn giữa | `motion_studio.py reveal-phantom` | Bọc phần chưa hiện bằng `{\alpha&HFF&}` để giữ nguyên shaping & `\an5`/`\an2` |
| Viền kép + Glow tách lõi sạch | `motion_studio.py double-border` | Tách lớp glow (`\1a&HFF&`), lớp viền ngoài và lớp lõi chữ để không đục nét |
| Bóng khối 3D (Extruded Shadow) | `motion_studio.py extrude-3d` | Xếp từ sau ra trước theo painter's algorithm; tắt `\shad0` trên lớp đùn |
| Bake `\move`/`\fad`/`\t` thành FBF tĩnh | `motion_studio.py fbf-bake` / `fbf-transform` | Tránh lỗi restart `\t`/`\fad` khi ghép vào sign FBF đã track |
| Cascade từng chữ / nảy đàn hồi / motion blur vận tốc | `motion_studio.py cascade` / `motion-blur` | `motion-blur` tính vận tốc `(dx,dy)` thực để bơm `\blur` hoặc directional ghosts |
| Đổi PlayRes / tỷ lệ khung cho sign 3D | `motion_studio.py resample-perspective` | Quy đổi đồng bộ `\pos`, `\org`, `\fscx`, `\fscy`, `\frx`, `\fry`, `\frz`, `\fax` |
| Căn thẳng hàng / dàn đều nhiều sign | `motion_studio.py align-distribute` | Hỗ trợ `left/center/right/top/middle/bottom/distribute-h/distribute-v` |
| Co giãn biên shape (`offset`), stroke mở → outline kín, gộp/lật mask | `shape_ops.py offset` / `stroke-to-outline` / `merge-drawings` / `flip-mask` | Ưu tiên `pyclipr` (Clipper2) nếu có, tự fallback pure-Python; tránh `libass` auto-close nét mở |
| Vector hóa mask mượt không bậc thang / Boolean giữ cong Bézier | `shape_ops.py mask-to-ass --backend vtracer` / `boolean --backend pathops` | `vtracer` mặc định `hierarchical=cutout` chống double-alpha blur; `skia-pathops` giữ đường `b` |
| SVG đầy đủ (`<rect>`, `<circle>`, `<g transform>`, `stroke`) | `craft_bridge.py svg-to-ass --parser auto --normalize-svg` | Lazy-import `picosvg` + `svgelements`; hỗ trợ sẵn cung elip `A`/`a` cả ở fallback |
| Chữ shape tĩnh lặp lại hàng trăm lần (particle/logo/grain) | `ass_tools.py ass2ttf` (`font_pack.py`) | Đóng gói `\p1` thành `.ttf` để ăn glyph bitmap cache `libass` khi vượt ngưỡng ~500 đỉnh/lặp nhiều frame |
| Tự cắt vật thể che (character occlusion `\iclip`) | `object_clip.py segment --backend onnx --model isnetis.onnx` | ONNX CPU tùy chọn (`BiRefNet-ToonOut` / `ISNet-IS` tích hợp sẵn trong `object_clip.py`); quy trình FBF đầy đủ (`discover`/`probe`/`detect`/`segment`/`apply`/`qa`) xem [fbf-object-clip.md](fbf-object-clip.md) |

## Chuyển động và ngân sách render

Native transform giữ số dòng thấp và nguồn gọn khi chuyển động đơn giản; FBF chỉ cho phần thực sự thay shape/occlusion/perspective. Nếu video hoạt họa giữ ảnh hai frame liên tiếp, có thể thử cadence tương ứng nhưng xác nhận từng span; không áp “2s” lên mọi cảnh. Khi chia FBF, dùng PTS thật, `[Start, End)` không hở/đè, chú ý cut và line đang fade. Khi nhiều band/glow/clip, benchmark vùng peak theo bitmap/cache như [render-performance.md](../qc-delivery/render-performance.md), giữ candidate dễ rollback. [Phos: Frame by Frame](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Frame%20by%20Frame/) cho công cụ FBF; vẫn phải xem footage để quyết định cadence.

---

## Giải phẫu Thuật toán Automation Cộng đồng thuần Python (`motion_studio.py`)

Khi headless hoặc không dùng `aegisub-cli`, `scripts/motion_studio.py` tái hiện chính xác toán học các macro kinh điển trên `libass`:

- **Giải ngược phối cảnh 3D (`quad-to-ass3d` — `arch.Perspective`)**: Tiêu cự chuẩn `libass` $d = 312.5$, thứ tự quay nội bộ $R = R_y(-\text{fry}) \cdot R_x(-\text{frx}) \cdot R_z(-\text{frz})$ sau `\org`, `\fax`, `\fscx/\fscy`; tối ưu hóa phi tuyến khớp 4 góc $[TL, TR, BR, BL]$. Khi $|\text{frx}| > 85^\circ$ hoặc $|\text{fry}| > 85^\circ$, chuyển sang `text-to-shape` + `transform-shape` (chiếu đồng nhất $3\times 3$ giữ nguyên winding contour).
- **Chuyển văn bản sang Vector (`text-to-shape` — `Yutils`/`Shapery`)**: Trích `glyf`/`CFF` qua `fontTools`, nâng Bézier bậc 2 lên bậc 3 ($C_1 = P_0 + \frac{2}{3}(P_1 - P_0)$, $C_2 = P_2 + \frac{2}{3}(P_1 - P_2)$), lật trục $Y$ và cộng `advanceWidth`.
- **Cắt dải Gradient chống sọc viền (`clip-gradient`)**: Tách lớp nền `\1a&HFF&` giữ viền/bóng xuống dưới và đặt các dải ruột `\bord0\shad0` kèm `\clip` lên trên.
- **Ngoại suy quỹ đạo (`extrapolate-track`) & Động cơ biến dạng**: Dùng LOOCV đa thức bậc $1..4$ có Occam's Razor tránh hiện tượng Runge; hỗ trợ thêm `wobble` (`camera_shake`, `inertial_overshoot` $C^1$), `wave` (góc tiếp tuyến), `path-motion` (arc-length) và `envelope-warp` (Bézier bicubic $4\times 4$).
## Multi-Layer Chromatic Font Grain (`nGrain Medium` / Cel Film Grain)
When matching 1990s/cel-anime film grain with a speckle font (`Grain-Medium.ttf`) instead of `\p1` vector shapes:
- **Never clip text grain to a rectangular bounding box** around letters: bright text-grain dots will bleed onto the dark background between glyphs. Render the exact `libass` text core onto black (`1920x1080`), trace tight letter-stroke silhouettes (`cv2.findContours` + `approxPolyDP`), shift per frame by `(dx, dy)`, and use those exact letter contours as the `\clip(...)` for text grain.
- **Separate region clips cleanly**: background mask grain uses `mask_poly - slot_poly`; dark border/slot grain uses `slot_poly`; lettering grain uses exact letter silhouettes.
- **Single-clip rule with occlusion**: `libass` allows only one `\clip` or `\iclip` per event. When a grain-clipped region is partially occluded, compute `shapely` polygon difference (`region_poly.difference(occluder_poly)`) and emit a single `\clip(m ...)`.
- **Match the real chromatic palette & multi-scale texture**: sample actual pixel quantiles (`p15`/`p85`, cool/warm/green shifts) from an un-occluded source patch before picking grain colors (e.g., on dark teal where `R≈0`, avoid bright white/beige dots). Stack **multi-scale layers** — medium cel-mottle (`lur1.5–1.7`, low opacity `a&HEC&–&HF0&`) + fine micro-grain (`lur0.85–0.95`, `a&HE6&–&HEA&`) using dense overlapping character grids (`sp` negative `-0.55×` to `-0.62× s`), rotating `rz` in `{0, 90, 180, 270}` on 1s.
- **Font family name**: honor the user's target Aegisub/Fontconfig name (e.g., `nGrain Medium` when explicitly requested for Linux/Fontconfig Aegisub, or `nGrain` for Windows DirectWrite/VSFilter cross-platform compatibility). Exclude artifact glyphs (`M`, `?`) in `Grain-Medium.ttf`.
