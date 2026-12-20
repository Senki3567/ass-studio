# Báo cáo Kiểm toán Kiến trúc & Lộ trình Cập nhật Tiếp theo cho `ass-studio`

**Phạm vi kiểm toán:** Bản đầy đủ của repository `https://github.com/Senki3567/ass-studio` (nhánh `main`, commit `6c6d178285e756fb789d820d4b9a71ec2750d946`, ngày 20/12/2026).  
**Trọng tâm:** Đánh giá mức độ tổng quan, khả năng tái sử dụng cho AI Agent (Agent-First) so với tình trạng phình to và "ôm case" theo từng kịch bản test cụ thể.

## 1. Tóm tắt điều hành

`ass-studio` đã xây dựng được một bộ công cụ xử lý ASS/libass rất mạnh ở tầng nền tảng (tách frame chuẩn 0-based, render burn-in `libass` bảo toàn màu BT.709, tối ưu vector Bezier, Việt hóa font 2 tầng có recipe tái lập, tổ chức fold Aegisub và bộ 316+ unit test). Tuy nhiên, bản đầy đủ hiện tại đang tồn tại **một mâu thuẫn kiến trúc cốt lõi**:

- **`SKILL.md` (Luật 7) tuyên bố *Agent-First: Primitives over Monoliths*** — coi script là các công cụ nhỏ, tổng quan để agent kết hợp và tự quyết bằng thị giác.
- **Thực tế mã nguồn (155 file, 54.245 dòng Python, 36,04 MB)** lại đang phát triển ngược lại ở các phân hệ thị giác/warp: phình to thành các monolith nhiều nghìn dòng với hàng chục heuristic viết riêng cho từng ca test mẫu (rõ nhất là `surface_warp_ribbon.py`), trong khi lại thiếu đúng các **primitive có thể chỉnh sửa trực tiếp** để agent can thiệp khi kết quả lệch.

Hệ quả đã lộ rõ qua bài kiểm định `6c6d178` trên toàn bộ 30 frame duy nhất của cut khăn vẫy: dù đã đắp nhiều tầng fallback và `quality_gate` báo `PASS`, vẫn có **16–18/30 frame** bị lỗi nhìn thấy ngay bằng mắt thường (gập chữ 90° ở f102, vểnh ngược chữ cuối ở f45/f48/f60/f75/f78/f90, tràn mép khăn ở f57, lệch tâm và phập phồng cỡ chữ ở f84/f87/f111/f114).

Bản cập nhật tiếp theo **không nên tiếp tục vá thêm ngưỡng heuristic vào `auto-ribbon`**, mà cần tái cân bằng toàn bộ repo theo hướng: **thu gọn script về các primitive tổng quan có thể chỉnh sửa ở tầng trung gian, loại bỏ phân hệ chồng chéo, và tách tài nguyên nặng để repo đóng gói sạch cho mọi harness**.

## 2. Kiểm kê tổng thể bản đầy đủ của repository

### Quy mô hiện tại theo thư mục

| Thư mục | Số file | Dòng code / văn bản | Dung lượng | Ghi chú kiểm toán |
|---|---:|---:|---:|---|
| `scripts/` | 54 | 54.245 | 2.331 KB | Trung bình ~1.004 dòng/file; 10 file vượt 1.500 dòng; chứa cả 1 file test (`alignment/test_sub_align.py`) |
| `tests/` | 26 | 11.634 | 546 KB | Phủ tốt unit/integration, nhưng chưa có kiểm thử hình học chống gập góc đầu mút và độ ổn định tâm |
| `references/` | 55 | 4.333 | 534 KB | 8 thư mục con; riêng `typeset-motion/` có 14 file, `archive/` có 5 file lịch sử |
| `evals/` | 2 | 405 | 18 KB | Kiểm định hành vi CLI, gọn và hữu ích |
| `agents/` | 10 | 299 | 15 KB | Bộ cấu hình đa harness (Claude, OpenCode, OpenAI, roles) |
| Thư mục gốc | 6 | 191 | 21 KB | `SKILL.md` (9,9 KB), `AGENTS.md` (lệch bản với `SKILL.md`), `README.md`, `requirements.txt` |
| `models/` | 2 | 117 | 33.435 KB | `glyphdna.onnx` (33,4 MB) nằm trực tiếp trong Git, chiếm 92,8% dung lượng toàn repo |
| **Tổng cộng** | **155** | **71.224** | **36,04 MB** | Vượt ngưỡng đóng gói chuẩn (ví dụ giới hạn 100 file của nền tảng skill) |

### Phân loại 54 script theo mức độ tổng quan

| Nhóm đánh giá | Các file đại diện (kèm số dòng) | Thực trạng & nhận định |
|---|---|---|
| **A. Primitive tổng quan tốt (giữ và phát huy)** | `visual_evidence.py` (2.117), `shape_ops.py` (2.329), `ass_tools.py` (1.672), `ass_organize.py` (1.853), `ass_optimize.py` (1.381), `libass_render.py` (465), `bezier_fit.py` (324), `video_frames.py` (297), `agent_io.py` (405), `font_pack.py` (509), `shot_detect.py` (391) | Đúng bản chất công cụ nền tảng: xác định (deterministic), không gắn với một cảnh mẫu cụ thể, làm tốt những việc AI khó tự tính bằng tay (tọa độ sub-pixel, render `libass`, tối ưu Bezier, tổ chức fold). |
| **B. Monolith có dấu hiệu "ôm case" bằng heuristic** | `surface_warp_ribbon.py` (1.933), `surface_warp.py` (3.838), `surface_warp_mesh.py` (964), `surface_warp_diagnose.py` (566) — tổng **7.301 dòng** | Tích tụ quá nhiều nhánh đặc thù cho cảnh khăn trắng vẫy nền sáng; thiếu chế độ điều khiển ít bậc tự do (low-DOF) cho agent tự sửa từng frame. |
| **C. Phân hệ chồng chéo / ranh giới mờ** | `object_clip.py` + `object_clip_temporal.py` + `object_clip_perception.py` (3.651) **vs.** `occlusion_clip.py` (915); `studio_pipeline.py` (1.052) + `studio_check.py` (225) + `scan_layout_overflow.py` (374); `ass_studio_mcp.py` (1.184) + `typesetting_subs_mcp.py` (93) | Hai hệ thống cắt che khuất tồn tại song song; nhiều điểm vào kiểm toán/chạy lệnh gây loãng định tuyến; lớp MCP lặp lại một phần logic bọc CLI. |
| **D. Tải nặng đóng gói & thành phần phụ trợ ngoài lõi** | `colab_workers/*` (6 file, 3.810 dòng) + `colab_bridge.py` (487) + `colab_embed_worker.py` (173) + `colab_vector_worker.py` (245) — tổng **4.715 dòng**; `models/fontdna-v2/glyphdna.onnx` (33,4 MB); `font_db.py` (3.729) + `font_vi_patch.py` (4.159) | Colab GPU worker và model ONNX 33,4 MB gắn chặt trong cây repo lõi khiến việc cài đặt skill nặng và dễ chạm trần số lượng file/dung lượng trên các harness không dùng Colab. |

## 3. Phân tích sâu 5 nút thắt kiến trúc cần giải quyết

### Nút thắt 1: `surface_warp_ribbon.py` đang giải một ca test thay vì cung cấp primitive tổng quan
Kiểm tra trực tiếp mã nguồn `scripts/surface_warp_ribbon.py` (1.933 dòng) cho thấy:
- Chứa 32 tham chiếu tới các chế độ tách mask theo đặc trưng cảnh cụ thể (`bright-cloth`, `ink-band`, `source-text`), 31 tham chiếu tới `sparkle` / `bridge_open`, và 42 tham chiếu tới chuỗi vá ngoại lệ (`outlier`, `spike`, `fallback`, `medial_open_19`, `columns_fallback`, `_ribbon_mask_coverage`, `_accepts_fallback` với các ngưỡng cứng `0.03`, `1.05`, `10.0 px`).
- Ngay cả tài liệu chuẩn `references/core/cli-reference.md` (dòng 193) cũng đưa nguyên dải tham số của chính cut test (`--range 39 128 --roi 170,0,1520,1040 --trim-ends 0.06 --bridge-open-px 5`) làm ví dụ lệnh mặc định.
- **Vấn đề cốt lõi:** Khi script cố tự đoán toàn bộ hình học bề mặt bằng skeleton 24 cột không có lớp trung gian gọn nhẹ để agent sửa, mọi nhiễu ở đầu mút (góc khăn chạm tay, mép khăn ra ngoài ROI, nền sáng dính tay áo) đều biến trực tiếp thành lỗi trên chữ: xoắn chữ đầu/cuối, tràn mép, trượt tâm ngang và phập phồng cỡ chữ — trong khi `quality_gate` vẫn chấm `PASS` vì chỉ đo `max_height_ratio_reg`, `collapsed_frame_count`, `empty_frame_count`.

### Nút thắt 2: Quy trình Visual QA thiếu bước "soi đủ toàn bộ frame duy nhất"
`visual_evidence.py preview-burn` là một primitive rất tốt (bảo toàn ma trận màu BT.709, hỗ trợ `--roi` và `--zoom 2`). Tuy nhiên, hướng dẫn hiện hành trong `SKILL.md` và `cli-reference.md` chỉ gợi ý lấy mẫu 2–6 frame (`--audit-frames 0,24`). Với cảnh FBF hoặc bề mặt biến dạng theo chu kỳ (30 frame duy nhất), việc lấy mẫu vài frame tạo ra điểm mù nghiêm trọng: 6 frame đẹp có thể che giấu 16–18 frame hỏng nằm xen kẽ.

### Nút thắt 3: Chồng chéo giữa `object_clip.py` và `occlusion_clip.py`
Repo hiện duy trì song song hai cụm CLI cho cùng một bài toán cắt che khuất (`\iclip`):
- `object_clip.py` (+ `object_clip_perception.py`, `object_clip_temporal.py`): 3.651 dòng, có đủ `probe`, `discover`, `segment`, `apply`, `qa`, `safe-zones`.
- `occlusion_clip.py`: 915 dòng, có `check`, `detect`, `clip` riêng cho ONNX (`birefnet_toonout.onnx`, `anime_face.onnx`).
Hai hệ thống tách rời khiến agent phải phân vân nên gọi công cụ nào, trùng lặp logic parse ROI/PlayRes/compact JSON, và tăng thêm số file trong gói skill.

### Nút thắt 4: Đóng gói cồng kềnh và trộn lẫn tài nguyên dev/GPU vào skill lõi
- Bản đầy đủ có **155 file** và **36,04 MB**, trong khi nhiều nền tảng nạp skill giới hạn số lượng file (≤ 100 file) hoặc dung lượng gói.
- `models/fontdna-v2/glyphdna.onnx` (33,4 MB) nằm trực tiếp trong Git thay vì tải theo nhu cầu (lazy download từ Release/HF khi người dùng thật sự gọi `font_db.py match-image`).
- `scripts/alignment/test_sub_align.py` (358 dòng) nằm nhầm trong `scripts/` thay vì `tests/`.
- `references/archive/` (5 file lịch sử) và `references/evals/` (2 file) nằm chung trong cây `references/` mà agent thường quét.

### Nút thắt 5: Tài liệu điều hướng lệch nhịp và quá tải định tuyến
- `AGENTS.md` (dòng 7) vẫn ghi *"nắm 6 bất biến cốt lõi"* trong khi `SKILL.md` đã nâng lên **7 bất biến** từ commit `548d4da`.
- `SKILL.md` tuy gọn về số dòng (58 dòng) nhưng nén tới hơn 40 liên kết sang 55 file trong `references/`, làm tăng chi phí đọc và rủi ro agent mở nhầm playbook hoặc bỏ sót hướng dẫn chính.

## 4. Kiến trúc mục tiêu: Phân vai rạch ròi giữa Script và Agent

Nguyên tắc dẫn đường cho lần cập nhật tiếp theo là **kéo quyền nhận thức về cho Agent, kéo phần toán/render về cho Script**:

| Tầng việc | Script (Tổng quan, xác định, ít giả định) | Agent (Nhận thức, quyết định, tinh chỉnh theo từng task) |
|---|---|---|
| **Phân tích cảnh & chọn phương pháp** | `video_frames.py`, `shot_detect.py`, `visual_evidence.py sheet/ruler-crop`: trích frame 0-based, lưới tọa độ và màu thực. | Nhìn ảnh gốc để phân loại bề mặt (phẳng, phối cảnh 4 điểm, cong đơn giản, hay biến dạng FBF) và chọn đúng primitive nhẹ nhất. |
| **Bề mặt cong / phi tuyến (Ribbon & Mesh)** | Cung cấp **primitive `control-spline` / `quad-grid` ít điểm** (3–5 điểm kiểm soát đường tâm + chiều rộng đều + neo tâm chữ theo tỉ lệ cung) xuất/nhập dạng JSON dễ đọc. Tách hẳn bộ đoán tự động (`propose-ribbon`) thành bước khởi tạo tùy chọn, không bắt buộc. | Dùng bản nháp khởi tạo (hoặc tự chấm 3–5 điểm trên lưới `ruler-crop`), rồi **trực tiếp sửa tọa độ điểm kiểm soát** ở những frame bị xoắn/lệch sau khi soi ảnh burn. |
| **Che khuất (`\iclip`)** | Hợp nhất thành một giao diện thống nhất (`object_clip.py`) hỗ trợ cả backend nhẹ (màu/đa giác do agent chỉ định) lẫn backend ONNX tùy chọn. | Xác định vật che khuất bằng mắt, chọn vùng và kiểm chứng viền cắt trên ảnh burn 2×. |
| **Kiểm chứng thị giác (Visual QA)** | Thêm chế độ xuất **bảng đối chiếu toàn bộ frame duy nhất (`all-unique-sheet`)** đặt cạnh nhau `[Gốc | Burn]` theo ROI, và chỉ chạy zoom 2× cho những frame agent đánh dấu có vấn đề. | Quét 1 lượt toàn bộ bảng `all-unique-sheet` để bắt 100% frame lỗi thay vì đoán từ 4–6 frame mẫu; chỉ sửa đúng các frame sai. |
| **Đóng gói & phân phối** | Tách rõ **Core Skill** (< 85 file, < 5 MB) khỏi thành phần tùy chọn (`colab_workers/`, model ONNX, `tests/`, `evals/`, `archive/`). | Hoạt động nhất quán trên mọi harness (Claude Code, Gemini, OpenCode, CLI) mà không phải cắt xén thủ công mỗi lần cài. |

## 5. Lộ trình đề xuất cho lần cập nhật tiếp theo

### Ưu tiên P0 — Trả `surface_warp` và `visual_evidence` về đúng triết lý Agent-First
1. **Thêm primitive `spline_fbf` (3–5 điểm kiểm soát) vào `surface_warp.py`:**
   - Cho phép truyền trực tiếp danh sách điểm kiểm soát `(x, y)` dọc trục giữa + chiều cao chuẩn hóa (`height_px`) + neo tâm (`anchor: center`, khóa `scale_mode: uniform_height | fit_arc`) cho từng frame hoặc nội suy giữa các keyframe.
   - Khi chiếu chữ theo `spline_fbf`, tiếp tuyến ở 2 đầu tự động mượt theo đường cong bậc 2/3, triệt tiêu tận gốc lỗi ngoặt góc cục bộ của medial-axis và lỗi phập phồng cỡ chữ khi mask hai đầu bị nhiễu.
2. **Định vị lại `auto-ribbon` thành bước đề xuất (proposal) thay vì hộp đen cuối cùng:**
   - Xuất thêm biểu diễn gọn dạng `control_points` (4–5 điểm/frame) để agent có thể sửa trực tiếp bằng tay/JSON ở các frame lệch mà không cần sửa 24 cột.
   - Đóng băng việc thêm heuristic theo từng cảnh cụ thể (không thêm nhánh kiểu `sparkle`/`bright-cloth` mới); chuyển dần logic lọc nhiễu về các bước hình học tổng quan (làm mượt độ cong đầu mút, kiểm tra độ trượt tâm liên frame).
3. **Bổ sung chế độ `all-unique-sheet` cho `visual_evidence.py preview-burn`:**
   - Tự động gom toàn bộ frame duy nhất theo cadence (hoặc danh sách frame từ file `.ass` / `frames.json`), cắt theo `--roi` và ghép thành 1–3 ảnh lưới `[RAW | BURN]` đủ lớn để agent soi 100% frame trong một lượt.

### Ưu tiên P1 — Giảm chồng chéo mã nguồn và tách tải nặng khỏi lõi
4. **Hợp nhất `occlusion_clip.py` vào `object_clip.py`:**
   - Đưa `detect` / `birefnet` / `anime_face` ONNX thành một backend tùy chọn (`--backend onnx`) trong `object_clip.py`, loại bỏ sự trùng lặp hai hệ thống cắt che khuất.
5. **Tách `models/fontdna-v2/glyphdna.onnx` (33,4 MB) khỏi Git:**
   - Lưu model dưới dạng GitHub Release asset (kèm SHA-256 trong `models/fontdna-v2/manifest.json`) và cho `font_db.py` tự tải vào cache local khi cần, giảm dung lượng repo từ **36 MB xuống ~2,6 MB**.
6. **Tổ chức lại cấu trúc phát hành (Core vs. Extras):**
   - Tạo script đóng gói chuẩn (hoặc cấu trúc rõ trong `sync_skill.sh`) phân tách phần **skill runtime cốt lõi** (mục tiêu **≤ 85 file**, gồm `SKILL.md`, `scripts/` lõi và `references/` cốt lõi) với phần mở rộng (`colab_workers/`, `tests/`, `evals/`, `references/archive/`).
   - Di chuyển `scripts/alignment/test_sub_align.py` về đúng thư mục `tests/`.

### Ưu tiên P2 — Dọn tài liệu, đồng bộ đa harness và nâng chất lượng kiểm định
7. **Đồng bộ tài liệu & bỏ ví dụ gắn chết với 1 cut test:**
   - Cập nhật `AGENTS.md` khớp 7 luật bất biến của `SKILL.md`.
   - Thay ví dụ hardcoded `--range 39 128 --roi 170,0,1520,1040` trong `references/core/cli-reference.md` bằng mẫu tổng quan mang tính minh họa.
   - Rút gọn cây `references/` (gộp các file ngắn/trùng ý trong `typeset-motion/` và chuyển `archive/` ra khỏi luồng định tuyến chính của `SKILL.md`).
8. **Nâng cấp bộ `evals/` theo hướng đa dạng bề mặt:**
   - Bổ sung ít nhất 3 loại cảnh khác nhau (bảng phẳng có phối cảnh, vật thể cong/nếp gấp tối màu, biển có vật che khuất đi ngang) thay vì tối ưu quá sâu quanh một cut khăn trắng.
   - Đánh giá thành công bằng vòng lặp **Agent đề xuất → soi `all-unique-sheet` → tự sửa frame lỗi → đạt sạch mắt trên 100% frame**, thay vì chỉ chấm điểm một lệnh chạy tự động duy nhất.

## 6. Tiêu chí nghiệm thu (Definition of Done) cho bản cập nhật tiếp theo

- **Tính tổng quan:** Một agent mới dùng đúng `SKILL.md` và primitive `spline_fbf` / `object_clip` xử lý đạt chuẩn mắt trên ít nhất 3 loại bề mặt khác nhau mà không cần thêm cờ heuristic riêng cho từng cảnh.
- **Khả năng kiểm chứng toàn diện:** `visual_evidence.py` xuất được bảng soi toàn bộ frame duy nhất (`all-unique-sheet`) cho mọi shot FBF; báo cáo bàn giao không bao giờ bỏ sót lỗi ở các frame xen kẽ.
- **Độ gọn khi phân phối:** Repo lõi (không tính model tải động và bộ test) có **≤ 85 file** và **< 5 MB**, cài trực tiếp được lên mọi harness mà không cần lọc tay.
- **Tính nhất quán:** `SKILL.md`, `AGENTS.md`, `cli-reference.md` thống nhất 100% về số luật, danh mục công cụ và không còn phân hệ trùng lặp (`occlusion_clip.py` đã hợp nhất).
- **An toàn hồi quy:** Toàn bộ unit test offline và eval hành vi CLI giữ nguyên tỷ lệ đạt 100%.
