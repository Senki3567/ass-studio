# Từ footage đến mô hình, hiệu ứng và phép kiểm

> **Quick-Start**: Khóa đúng thứ tự `Temporal → Surface Geometry → Layout/Mask → Local Easing → Photometric` · đo tọa độ & màu bằng `visual_evidence.py ruler-crop` · nghiệm thu bắt buộc trên ảnh phóng 2× bằng `visual_evidence.py preview-burn --compact`.

Đọc khi phải khớp sign, suy motion, dựng FX từ mẫu hoặc sửa một kết quả nhìn chưa đúng. Đây là quy trình chuyển bằng chứng thành thao tác dùng được với mọi harness có công cụ phù hợp, được điều phối bởi vòng lặp 4 vai trò (Decomposer $\rightarrow$ Architect $\rightarrow$ Executor $\rightarrow$ Perceptual Critic) trong [agent-motion-architecture.md](agent-motion-architecture.md). Không cần trình bày suy luận nội bộ dài; ghi quan sát, phép đo, giả thuyết được thử, kết quả và giới hạn đủ để lần sau tiếp tục.

## Chọn câu hỏi trước khi tạo ảnh

Chuyển prompt thành các đối tượng và thuộc tính có thể kiểm theo đúng thứ tự phân cấp (Temporal $\rightarrow$ Surface Geometry $\rightarrow$ Layout/Mask $\rightarrow$ Local Easing $\rightarrow$ Photometric): chữ nào, mặt phẳng nào, frame neo nào, nhịp nào đã duyệt, phần được phép thay. Ví dụ “bám bảng, glow ít hơn, giữ nhịp” gồm ba việc độc lập: fit motion của bảng, sửa alpha/blur lớp glow, bảo toàn absolute onset của highlight. Đọc [scene-contract.md](../core/scene-contract.md) để giữ mapping nguồn→event và sửa tiếp được.

| Câu hỏi đang cần giải | Lấy bằng chứng nào | Cách thử có thể bác bỏ giả thuyết |
|---|---|---|
| Cảnh có mấy pha, cut, cadence (1s/2s/3s) hoặc đổi motion ở đâu? | Contact sheet thưa + `motion_studio.py probe` để đo `frame_l1_diff`, sau đó frame kề ở điểm chuyển | Xem lại frame hai bên; không fit một curve qua cut hoặc ép nội suy 1s lên hoạt họa giữ 2s/3s |
| Sign dịch, zoom, xoay, shear hay perspective? | Cùng landmark ở nhiều frame, phân bố trên mặt sign | Fit mô hình đơn giản (`motion_fit.py`), xem residual từng điểm và điểm kiểm ngoài fit |
| Chuyển động thuộc về camera/bề mặt hay animation riêng của chữ? | Landmark nền + `motion_studio.py probe --track track.json` (khử trôi nền về reference) | Khóa track bề mặt rồi xem chữ đã khử trôi; chỉ thêm local curve khi phần dư có quy luật |
| Đường cong vào/ra là tuyến tính, power (`accel`), S-curve hay spring overshoot? | Chuỗi giá trị thuộc tính theo PTS + `motion_studio.py fit-curve` | So RMSE và cực trị đạo hàm; không dùng 1 tag `\t` đơn lẻ nếu dữ liệu có điểm uốn S-curve hoặc overshoot |
| Chữ lệch vì font/spacing hay vì track? | Glyph thật tại frame neo và các frame sau | Khóa track rồi so layout; khóa layout rồi so track |
| Blur thay đổi, motion blur có hướng hay scale thật sự đổi? | Core/cạnh rõ, footprint mờ (`edge_spread_px` ngang/dọc), nhiều cạnh khác hướng | So core trước; nếu chỉ nhòe dọc vector vận tốc thì dùng directional underlay/scale thay vì tăng `\blur` đẳng hướng |
| Mask khớp nhưng chữ trôi? | Raw, mask-only, text-only, composite cùng timestamp | Kiểm pivot/font transform riêng; không phá mask đang đúng |
| Intro/highlight/outro bị lệch? | Timeline absolute và event Start; frame sát chuyển pha | Tắt từng lớp/pha trên candidate để tìm lớp lỗi; kiểm tag relative clock qua `motion_studio.py compile` |
| Đổi chữ có phá gradient hoặc dấu Việt? | Chuỗi đã shape, base và lớp nhấn, full line | Render đúng font/glyph; không đo bằng tổng bbox chữ rời |
| Tối ưu có giữ hình không? | Baseline/candidate cùng font, resolution và timestamp | Diff RGBA trên ROI rồi đo CPU; kiểm vùng peak và frame nối |

## Vòng quan sát → đo (Active Probing) → fit → biên dịch → kiểm (Perceptual Critic)

1. **Khóa hệ tọa độ và thời gian.** Ghi video/ASS nguồn, kích thước native, SAR, crop, PlayRes/LayoutRes, frame gốc 0 và PTS. Chọn một frame neo rõ, có hình người dùng muốn giữ. Crop/ảnh ghép phục vụ đọc hình; mọi điểm đo phải quy về pixel native. Lưu ROI và tỷ lệ resize, kể cả khi chỉ ước lượng bằng mắt. Công cụ xem ảnh có thể thu nhỏ sheet thêm lần nữa; kiểm kích thước ảnh được model nhận và quy display→sheet→native, hoặc mở ROI native. Với phép đo subpixel, dùng quy ước pixel center trong manifest thay vì bỏ qua offset nửa pixel khi resize.
2. **Tách thành phần và dò tín hiệu định lượng (`probe`).** Chữ, box, nền, mask, glow, hạt, camera motion và motion riêng của glyph có thể khác nhau. Chạy `scripts/motion_studio.py probe` trên ROI chứa đối tượng để lấy tín hiệu khách quan (frame difference tìm bước nhảy pha/cadence, bbox/centroid foreground, tiến trình luminance/alpha, độ rộng biên `edge_spread`). Track feature thuộc đúng vật thể/mặt phẳng. Né nét đang được vẽ, vùng invert/fade hoặc occluded; nếu phải dùng chúng, ghi confidence hạn chế và kiểm bằng feature khác.
3. **Quan sát thưa rồi bổ sung có mục tiêu.** Đầu/giữa/cuối và cực trị thường đủ để chọn mô hình ban đầu. Thêm frame liền kề nơi residual tăng, đổi phase, cut, occlusion hoặc jitter. Nếu yêu cầu chính xác từng frame, đo/check toàn interval hoặc ghi rõ frame nào chỉ nội suy/ngoại suy; không biến một contact sheet thành tuyên bố đã kiểm mọi frame.
4. **Đo, fit hình học và fit đường cong (`motion_fit.py` & `motion_studio.py fit-curve`).** Có thể bắt đầu ước lượng thô từ hình để chọn vùng tìm. Tiếp theo dùng landmark, cạnh, silhouette hoặc registration để định lượng. Fit translation trước; nâng similarity/affine/projective khi residual có cấu trúc và các điểm phân bố đủ để phân biệt mô hình. Với các thuộc tính biến thiên theo thời gian (vị trí local, scale, góc, alpha, blur), dùng `motion_studio.py fit-curve` để tìm hàm tiến triển (`linear`, `power`/`accel`, `cubic-bezier`, `spring`, `step`) và các điểm chia đoạn `\t`.
5. **Kiểm ngoài dữ liệu fit.** Giữ lại landmark `role=check`, hoặc xem cạnh/glyph chưa dùng để fit. Fit tối thiểu có thể residual 0 nhưng vẫn sai. RANSAC chỉ là cách tìm đồng thuận; điểm bị loại phải xem lại để phân biệt bám nhầm với vật thể có motion khác. Xem overlay thật qua quỹ đạo trước khi nhận mô hình.
6. **Biên dịch qua Declarative Motion IR rồi render lại (`motion_studio.py compile` & `libass_render.py`).** Tách native→script scale, anchor, pivot và thứ tự compose. Một homography không tự có bộ tag ASS tương đương; chữ font cần kiểm riêng với mask/shape. Dùng `motion_studio.py compile` để sinh native multi-segment `\t` hoặc FBF có nội suy đúng trên đồng hồ tuyệt đối (tránh lỗi restart `\t`/`\fad` mỗi frame). Lưu phương án native tags hoặc FBF, ngưỡng sai số screen và vùng không thể biểu diễn đủ chính xác vào `scene.json`.
7. **Chấm 5 trục (Perceptual Critic) và sửa đơn biến theo phân cấp.** Khi lệch, mở ảnh composite + crop native 1:1, chấm 5 trục (`spatial_alignment`, `temporal_easing`, `mask_occlusion`, `photometric_blend`, `vietnamese_typography`) để xác định **Dominant Discrepancy**. Nếu đúng đầu nhưng trôi dần, kiểm drift/model; nếu lệch đều, kiểm offset/anchor; nếu chỉ sai đầu/cuối, kiểm easing/retime/clamp; nếu đúng hình học nhưng nhìn sai, kiểm font/shaping/blur/layer. Tuân thủ **Hierarchical Coordinate Descent**: khóa xong thời gian/hình học rồi mới chỉnh màu/blur; nếu phép sửa mới làm hỏng trục đã `accepted`, rollback ngay và ghi vào `falsified_hypotheses`.

Các phép tính nên ghi thành dữ liệu/script tái chạy khi vượt vài mốc thủ công. Không cần pipeline nặng cho một sign đứng yên; nhưng phép ước lượng bằng mắt phải được kiểm bằng render và không được gọi là phép đo chính xác.

## Thủ pháp dùng lại

- **Chồng bán trong và difference:** sau khi đưa ảnh về cùng không gian, overlay giúp thấy cạnh đôi, diff giúp tìm vùng lệch. Ánh sáng, texture, antialias và blur cũng tạo diff; không coi toàn bộ diff là chuyển động. Đăng ký nền trước khi đo grade; dùng mask/ROI loại vùng không liên quan.
- **Đường tham số theo thời gian:** plot dx/dy, scale, angle unwrap và residual theo PTS. Bước nhảy ở cut cần section; plateau có thể là anime giữ frame (`cadence 2s/3s`); rung tuần hoàn cần so raw, không tự smooth. Nội suy chỉ trong cùng phase/đoạn tin cậy, không vượt cut hoặc tự lấp occlusion dài.
- **Thử độ nhạy (Sensitivity Probing):** thay nhỏ một tham số trên candidate rồi render cùng frame để xác định dấu/đơn vị/pivot (ví dụ đạo hàm thực nghiệm $\Delta \text{pixel} / \Delta \text{tag}$). Chọn bước theo kích thước video; so sai số mép/glyph, không chọn số “đẹp”. Fit tham số ít tương tác trước, kiểm lại sau khi ghép các lớp.
- **Tách lớp khi chẩn đoán:** render base, outline, glow, mask, highlight riêng rồi composite. Nếu chỉ lỗi một lớp, sửa nguồn của lớp đó và giữ phase/track đã duyệt. Tắt lớp là phép thử trên candidate, không tự xóa khỏi bản giao.
- **Tìm biên lỗi trong thời gian:** khi đầu/cuối tốt nhưng giữa lỗi, chia đôi interval để khoanh vùng rồi xem frame kề. Với flash/gap, kiểm `[Start, End)` và rounding; với FBF, kiểm `\t`/`\fad` có khởi động lại theo mỗi Start mới không.
- **Kiểm đồng hồ bằng một điểm neo:** ghi một onset absolute, output Start và offset tag tương ứng. Tính tay một ví dụ hoặc kiểm qua `motion_studio.py compile` trước khi sinh cả bài. Với nhiều lớp, dùng cùng timeline nguồn và mapping từng lớp, không copy mù tags khi đổi Start.

## Công cụ ảnh và điều kiện dừng

`scripts/visual_evidence.py times` nhận manifest của `video_frames.py`, lấy PTS thực cộng offset rồi floor tới ms cho libass để tránh làm tròn qua biên cue. Dùng các mốc đó với `libass_render.py`, sau đó `sheet --render-report ...` ghép raw–RGBA theo timestamp đã chọn. `evidence.json` lưu mapping crop/resize→native; xem sheet bằng công cụ ảnh thật của harness. Khi xem thumbnail không đủ nhận nét/dấu, mở crop native. `compare` đo sai khác premultiplied RGBA và xuất heatmap, không tự chấm thiết kế đẹp/xấu.

### Hiệu chuẩn `\blur` thực nghiệm, bẫy MAE và quy tắc crop native 1:1

- **Công thức `blur_calib` thực nghiệm (`libass`):** trên cạnh bậc thang đủ rộng (khi `ScaledBorderAndShadow: yes`), độ rộng biên chuyển `10% -> 90%` của `libass` tuân theo:
  `W_{10->90} ≈ 2.13 * blur * (RenderH / PlayResY)`
  và vì cạnh Gaussian `10% -> 90%` bằng `2.5631 * sigma`, ta có quy đổi xấp xỉ **`sigma ≈ 0.831 * blur`** (ở `PlayRes == RenderRes`; loại bỏ các phỏng đoán cũ như `sigma = 0.55 * blur`). Luôn hiệu chuẩn động theo đúng `PlayRes`/`RenderRes` mục tiêu (ví dụ qua `scripts/visual_evidence.py blur-calib`), không hardcode hằng số mù. Lưu ý trong `libass 0.17.1`, `ScaledBorderAndShadow` chỉ điều khiển tỷ lệ `\bord`, còn `\blur` scale theo `frame_size / storage_size` (`blur-calib` mặc định `storage_size = playres` nên `size != playres` vẫn scale theo `RenderH / PlayResY`, và cung cấp `--storage-size` để khớp cấu hình render thực tế).
- **Cảnh báo chồng đuôi ở nét mảnh (thin-stroke tail-overlap):** khi đo trên nét hoặc thanh quá hẹp, hai đuôi Gaussian đối diện chồng lên nhau làm đỉnh sáng `pmax` tụt xuống (ví dụ `211 -> 198 -> 173` tại `blur=25, 35` trên thanh rộng `80 px`), làm sai lệch phép đo `W_{10->90}`. Luôn hiệu chuẩn trên cạnh/thanh đủ rộng (hoặc kiểm tra `pmax` không tụt dưới ngưỡng đỉnh).
- **Không bao giờ tin `\blur` kế thừa từ script hơn footage raw:** script cũ hoặc bản mẫu có thể mang giá trị `\blur` chưa hiệu chuẩn (lệch tới `2.7×–3.8×`). Luôn đo độ mềm biên trực tiếp trên footage raw rồi quy đổi ngược sang `\blur`.
- **Bẫy MAE (MAE trap):** một giá trị MAE RGB thấp (ví dụ `1.3–1.6 RGB`) vẫn có thể **che giấu lỗi banding, làm phẳng hạt dithering hữu cơ hoặc hở seam** ở độ phân giải 1080p. Luôn kết hợp kiểm tra `HF std` (so độ nhiễu cao tần bên trong ROI với vòng nền) và nhìn ảnh thực thay vì chỉ chốt theo MAE.
- **Quy tắc bắt buộc mở crop 1:1 native-res song song thumbnail:** ảnh contact sheet thu nhỏ (như `480×270`) sẽ xóa nhòa dấu hiệu banding, phẳng hạt, aliasing, seam mask và lệch dấu tiếng Việt. Mọi vòng nghiệm thu hình ảnh phải mở **ảnh crop 1:1 ở độ phân giải native** ngay cạnh sheet tổng quan.

### Visual Contract Rubric 6 trục & Bộ khung giảm ảo giác không gian cho VLM

Khi chấm ảnh bằng VLM (Perceptual Critic), luôn tách hai bản xem: **ảnh sạch (`clean`)** để đánh giá thẩm mỹ/hòa cảnh và **ảnh có khung đo (`scaffold`)** (`visual_evidence.py sheet --ruler-grid --motion-trail ...` hoặc `compare --auto-roi --ruler-grid --overlay-bbox`) để khóa tọa độ pixel tuyệt đối — tránh để VLM ước lượng lệch 2–10 px bằng mắt thường. Với sign/lỗi nhỏ trên khung 1080p, bật `--auto-roi` (`ViCrop`-style auto-zoom) để phóng đúng vùng khác biệt/sign trước khi nhận xét.

Mỗi lỗi trong báo cáo Perceptual Critic bắt buộc ghi ở dạng **localized critique (`UICrit` / `AesEval-Bench`)**: `[trục] [bbox=[x0,y0,x1,y1]] [severity: critical|major|minor] [đo lường: px / ΔL / WCAG] -> [nguyên nhân & 1 thao tác sửa đơn biến]`.

| Trục Visual Contract | Tiêu chí đạt (`accepted`) | Công cụ đo / bằng chứng |
|---|---|---|
| 1. `spatial_alignment` | Tâm, 4 góc và baseline khớp bề mặt trong ngưỡng (`<= 1.0 px` sign tĩnh, `<= 1.5 px` track) | `compare --ruler-grid --overlay-bbox`, `motion_track.py` |
| 2. `temporal_easing` | Cadence 1s/2s/3s và gia tốc vào/ra đúng raw; không giật 2-step hay restart `\t` | `sheet --motion-trail`, `seam-check`, `fit-curve` |
| 3. `mask_occlusion` | Không lộ chữ gốc trong fade/motion; vật thể phía trước cắt mượt không hở seam | `compare --auto-roi`, `object_clip.py` |
| 4. `photometric_blend` | Màu, `\blur` (`blur-calib`), `HF std` hạt phim và alpha hòa nền (kể cả HDR tone-map); cân màu mask khớp trên player thật (không lệch ma trận 601/709) | `mpv --no-config --vo=image` (cân màu mask), `compare --hf-grain`, `preview-burn --tonemap auto` |
| 5. `vietnamese_typography` | Đủ dấu NFC, không fallback font (`--fail-on-font-fallback`), dấu không chạm viền/chồng nhau | `libass_render.py --fail-on-font-fallback`, `ass_tools.py lint-tags` |
| 6. `visual_hierarchy_readability` | Đọc rõ trên cả nền sáng/tối: OKLab `ΔL >= 0.45` (hoặc WCAG `>= 4.5:1`) cho cặp chữ–viền và sign–vòng nền ngoài `3–8 px` | `visual_evidence.py readability-check` |

Chốt candidate khi cả 6 trục của Visual Contract đạt `accepted` trong phạm vi yêu cầu, giữ các mốc/field đã khóa và tái tạo được từ nguồn editable (`scene.json` + generator/compiler). Nếu phép thử liên tiếp không giảm lỗi, xem lại dữ liệu đo/mô hình/font/clock và danh sách `falsified_hypotheses`; đổi công cụ khi có lý do cụ thể. Với điểm còn mơ hồ, lưu frame và điều cần xác minh thay vì tiếp tục thêm tham số. Thiếu khả năng xem ảnh thì chỉ có thể hoàn thành phần số/cấu trúc và phải giữ trạng thái visual QC chưa kiểm.

---

## Video gốc, Native PTS, VFR/SAR/HDR & Contact Sheet 100% Frame Độc Nhất

- **Khảo sát & Native PTS**: Probe stream video/audio, `width×height`, `fps` rational, `start_time`, `SAR`, `rotation`, `colorspace/range`. Chỉ số frame là **0-based**; lưu kèm actual PTS vì MKV làm tròn ms và stream có thể không bắt đầu tại 0. Trích bằng `python3 scripts/video_frames.py raw.mkv --frames 0 24 48 --tonemap auto --output work/frames` (hoặc `--range a b --step k`); không bật bộ lọc nội suy `fps` trước `select`.
- **Kiểm 100% frame độc nhất trong 1–3 ảnh (`all-unique-sheet`)**: Với shot biến dạng/FBF, tránh chỉ lấy mẫu 5–6 frame rời rạc rồi bỏ sót frame gãy ở giữa. Chạy:
  ```bash
  python3 scripts/visual_evidence.py preview-burn candidate.ass \
    --video raw.mkv --all-unique-sheet --range 0 48 --roi 120,80,640,320 \
    --crop-out work/qa_all_unique.png --max-panels-per-sheet 12 --sheet-cols 3 --force --compact
  ```
  Mode `--all-unique-sheet` tự dedup cadence (`--cadence-thresh`), crop đúng `--roi` và ghép cặp `[RAW | BURN]` thành 1–3 trang contact sheet để Agent quét toàn bộ 100% unique frames.
- **Đo grade & audio**: Đăng ký chuyển động trước khi chiếu vector màu `g = clamp(dot(current-neutral, cold-neutral) / ||cold-neutral||², 0, 1)`; giữ audio làm bằng chứng speaker/onset khi truy cập được.
- **Bẫy VFR, Display Size (SAR/Rotation) & `fingerprint`**: Xác minh CFR bằng `ffprobe -show_packets` thay vì chỉ nhìn `avg_frame_rate == r_frame_rate`; luôn quy đổi `PlayRes` theo **display size** sau khi áp `SAR` và `rotation` (`90°/270°`); định danh file lớn bằng `size + sha256(first 8 MiB + last 8 MiB)`.

