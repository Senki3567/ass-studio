# Clip Vật Thể Frame-by-Frame (`\clip` / `\iclip`)

Dùng playbook này khi cần nhận diện **1 vật thể cụ thể** (tay, tóc, vũ khí, cột, xe, nhân vật) qua chuỗi frame và sinh thẻ `\clip` hoặc `\iclip` FBF bám đúng biên vật thể lên dòng sign/phụ đề ASS. Công cụ chính: `scripts/object_clip.py` (kết hợp `scripts/occlusion_clip.py` cho `isnetis.onnx` và `scripts/colab_bridge.py` cho `SAM 2.1`).

Nguồn bổ trợ: [geometry-animation.md](geometry-animation.md), [sign-fx-recipes.md](sign-fx-recipes.md), [colab-gpu-offload.md](colab-gpu-offload.md).

---

## 1. Quy Trình 5 Giai Đoạn Chuẩn

```
[1] probe  ──▶  [2] segment  ──▶  [3] stabilize + PlayRes vector  ──▶  [4] apply  ──▶  [5] qa
(đọc ASS,       (chọn backend     (lọc CC, morph, temporal vote,      (inject FBF      (metrics +
 frames,         theo vật thể)     scale -> PlayRes, RDP/Bezier)       \clip/\iclip,    overlay PNG +
 backends)                                                             Actor, fold)     contact sheet)
```

- **Luật an toàn**: không bao giờ ghi đè file `.ass` gốc; luôn xuất candidate và kiểm đối chiếu bằng `ass_tools.py compare`.
- **Chế độ chọn tag**:
  - `--mode iclip` (**che khuất sign**): vật thể đi *trước* sign -> loại vùng vật thể khỏi sign (nên truyền `--sign-roi` để polygon gọn).
  - `--mode clip` (**lộ sign bên trong vật thể**): chữ chỉ hiển thị *bên trong* màn hình/tấm bảng/vật thể di chuyển.
- **Nhãn `Actor` & Fold** (theo chuẩn `ass_organize.py`):
  - Dòng FBF đã clip: `CLIP:<slug>.mask` (hoặc giữ hậu tố vai trò nguồn bằng `--preserve-role`: ví dụ `SIGN:board.header` → `CLIP:<slug>.header` và backup `SRC:<slug>.header`).
  - Dòng gốc sao lưu `Comment:`: `SRC:<slug>` (hoặc `SRC:<slug>.<role>` khi bật `--preserve-role`).
  - Nhóm fold: `04_CLIP` (`--fold`, `--fold-title`)

---

## 2. Cây Quyết Định Chọn Backend Phân Vùng

| Đặc điểm vật thể / cảnh | Backend khuyến nghị | Lệnh / Ghi chú |
|---|---|---|
| Vật thể phức tạp, biến dạng mạnh, motion blur, ít tương phản với nền, tóc mảnh | **`sam2` (Colab GPU) → `masks`** | Chạy `colab_bridge.py run roto --mode ephemeral --gpu T4` lấy `roto_manifest.json`, sau đó nạp vào `object_clip.py segment --backend masks --masks-manifest roto_manifest.json` |
| Toàn bộ **nhân vật anime** đi ngang che sign (local CPU có sẵn `onnxruntime` + `isnetis.onnx`) | **`isnetis`** | Ủy quyền trực tiếp cho `occlusion_clip.py`; chạy `--sign-roi` để cắt đúng vùng sign |
| Vật thể rõ biên tương phản màu/sáng với nền, chỉ có bbox/điểm neo | **`grabcut`** (local CPU) | Truyền `--roi x,y,w,h` (tùy chọn `--points`, `--neg-points`, `--ref-frame`); tự kéo mask giữa frame bằng PyrLK |
| Vật thể có **màu đồng nhất / cel phẳng** khác nền | **`color`** (local CPU) | Truyền `--target-rgb #RRGGBB` hoặc `--points x,y` + `--color-space lab|hsv|bgr` + `--color-tol` |
| Nền **tĩnh** (hoặc có clean-plate), chỉ vật thể chuyển động | **`diff`** (local CPU) | Truyền `--clean-plate bg.png` hoặc `--ref-frame K` + `--diff-thresh` |
| Đã có chuỗi mask PNG từ AE / Blender / roto thủ công | **`masks`** (local CPU) | Truyền `--masks-dir masks/` hoặc `--masks-manifest roto_manifest.json` (dùng `--invert-mask` nếu cần đảo cực) |

---

## 3. Lệnh Từng Bước

### Giai đoạn 1 — Khảo sát (`probe`)

Kiểm tra `PlayResX/Y`, số dòng mục tiêu, cảnh báo tag thời gian (`\fad`/`\t`/`\move`/`\k`), `\clip` có sẵn, kích thước video và backend sẵn sàng:

```bash
python3 scripts/object_clip.py probe --ass ep.ass --frames-dir frames/ --lines 42 --compact
```

*(Tùy chọn truyền `--model models/isnetis.onnx` để kiểm trạng thái `isnetis`. Trường `is_likely_fbf` dùng heuristic độ dài cue trung vị `<= 1.6 * frame_ms` nên sign tĩnh nhiều layer không bị gắn cờ nhầm là FBF.)*

### Giai đoạn 2 & 3 — Phân vùng, ổn định thời gian & vector hóa (`segment`)

Local CPU (ví dụ GrabCut + lọc 1 vật thể + làm mượt 3 frame + tự scale sang `PlayRes` từ file `.ass`):

```bash
python3 scripts/object_clip.py segment \
  --frames-dir frames/ --backend grabcut \
  --roi 640,220,260,340 --sign-roi 520,260,500,140 \
  --track-cc --fill-holes --morph-close 1 --dilate-px 1 --temporal-window 3 \
  --max-vertices 200 --p-scale 1 --ass ep.ass \
  --save-masks-dir clip_masks/ --output clip_masks.json --compact
```

Từ đầu ra Colab SAM 2.1 (`roto_manifest.json`):

```bash
python3 scripts/colab_bridge.py run roto --mode ephemeral --gpu T4 --dry-run --compact \
  -- --frames-dir frames/ --roi 640,220,260,340 --points "770,360" --out-dir roto_out/

python3 scripts/object_clip.py segment \
  --frames-dir frames/ --backend masks --masks-manifest roto_out/roto_manifest.json \
  --sign-roi 520,260,500,140 --temporal-window 3 --max-vertices 200 \
  --ass ep.ass --output clip_masks.json --compact
```

### Giai đoạn 4 — Tiêm thẻ FBF `\clip`/`\iclip` vào file ASS (`apply`)

- **Dòng tĩnh → tách FBF**: tự tách theo trung điểm CFR/PTS (bảo toàn đầu/đuôi không bị che), gộp frame có drawing trùng (`--no-coalesce` nếu muốn giữ từng frame), lưu bản gốc dạng `Comment:` với `Actor=SRC:<slug>`.
  - Nếu dòng gốc chứa `\fad`/`\fade`/`\t`/`\move`/`\k`, lệnh mặc định **từ chối** để tránh lỗi restart trên từng frame FBF. Hãy bake bằng `motion_studio.py fbf-bake` trước (chỉ dùng `--allow-time-tags` khi chắc chắn chấp nhận rủi ro).
- **Dòng đã là FBF** (ví dụ sign track hoặc kết quả `surface_warp.py`): tự ghép mỗi event theo PTS gần nhất trong `--pts-tol-ms`.
- **Xung đột `\clip` cũ**: chọn `--on-existing-clip error|replace|intersect|difference` (`intersect`/`difference` tính đúng theo vùng nhìn thấy $V$ qua `shape_ops.boolean_op`: ví dụ `\iclip(A)` giao `\iclip(B)` ra `\iclip(A ∪ B)`, `\clip(A)` giao `--mode iclip B` ra `\clip(A - B)`).
- **Chọn nhiều dòng tĩnh hay FBF**: mặc định `--apply-mode auto` dựa trên độ dài cue trung vị (`<= 1.6 * frame_ms` là FBF có sẵn, dài hơn là tách dòng tĩnh); có thể ép bằng `--apply-mode split|existing-fbf`.
- **Giữ hậu tố vai trò layer**: thêm `--preserve-role` để chuyển `SIGN:board.header` → `CLIP:<slug>.header` và backup `SRC:<slug>.header` thay vì gộp hết về `.mask`.

```bash
python3 scripts/object_clip.py apply \
  --ass ep.ass --masks clip_masks.json --lines 42 \
  --mode iclip --slug hand --on-existing-clip intersect \
  --fold --output ep_clipped.ass --report apply_report.json --compact
```

### Giai đoạn 5 — Kiểm chứng định lượng & hình ảnh (`qa`)

Sinh thống kê `entry_frames`, `exit_frames`, `empty_spike_frames`, `low_iou_frames`, `oob_frames`, `iou_prev_min`/`p05` (tính riêng trên các cặp active→active giữa đoạn để không báo động giả tại frame vật thể ra/vào), `vertex_count_p95`/`max`, `warnings` (liệt kê rõ mọi lý do khiến `status == "WARN"`), và render overlay + contact sheet tại các frame tới hạn (đầu, đỉnh diện tích, bước nhảy IoU xấu nhất, cuối):

```bash
python3 scripts/object_clip.py qa \
  --masks clip_masks.json --frames-dir frames/ \
  --out-dir clip_qa/ --compact
```

Sau đó kiểm chứng pixel thật cùng phụ đề đã render:

```bash
python3 scripts/studio_pipeline.py visual-qa ep_clipped.ass --video video.mkv --frames 10 24 38 --out-dir vqa/ --compact
python3 scripts/ass_tools.py compare ep.ass ep_clipped.ass --compact
```

---

## 4. Bẫy Thường Gặp & Cách Xử Lý

1. **Lệch tọa độ video vs `PlayRes`**: luôn truyền `--ass ep.ass` hoặc `--play-res WxH` ở bước `segment`; bước `apply` sẽ báo lỗi cứng nếu `mask.play_res != ASS.PlayRes`.
2. **Nháy 1 frame (empty spike) / lỗ thủng bên trong mask**: bật `--track-cc`, `--fill-holes` (flood-fill lỗ trong mà vẫn **giữ nguyên góc lõm ngoài**, tốt hơn `--morph-close 5`), `--temporal-window 3` (tự reset tại hard cut khi `IoU < --cut-iou`).
3. **Bùng nổ số đỉnh gây lag `libass`/JASSUB**: đặt `--max-vertices 200` (tự tăng `epsilon` RDP từng bước); nếu cần cong mượt ít đỉnh hơn, bật `--vector-backend vtracer` (khi đã cài `vtracer`).
4. **Hở mép anti-alias khi `\iclip`**: thêm `--dilate-px 1` (hoặc `2` nếu nhân vật có motion blur mạnh); kiểm tra trực tiếp trên `contact_sheet.png` và frame native 1:1.
5. **Vật thể tiền cảnh bị out-of-focus (DoF blur) khi nét lấy vào sign hậu cảnh**: quầng blur loang rộng ra ngoài biên thực, nếu cắt `\iclip` sát rìa ngoài quầng blur sẽ làm lộ nền gốc phía sau halo — tăng nhẹ `--erode-px` để ăn sâu hơn một chút vào lõi đặc của vật thể (chấp nhận tỉa nhẹ phần rìa mờ).
6. **Đảo nhầm `\clip` vs `\iclip`**: `\iclip(mask)` **ẩn** vùng trong mask (dùng khi vật thể che chữ); `\clip(mask)` **chỉ hiện** vùng trong mask (dùng khi chữ nằm trong vật thể).
