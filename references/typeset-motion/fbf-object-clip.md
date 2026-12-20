# Nhận Diện Chủ Thể & Clip Vật Thể Frame-by-Frame (`\clip` / `\iclip`)

## Quick-Start (Đọc 40 dòng đầu là đủ chạy)

> **Quy tắc Agent-First**: Vật cản tĩnh/đơn giản (1–3 lọn tóc tĩnh, cạnh tường) → dùng `visual_evidence.py ruler-crop --zoom 3` đọc tọa độ và viết thẳng `\iclip` 5–15 đỉnh (đừng vector hóa pixel răng cưa). Vật cản chuyển động nhiều frame → chạy chuỗi 4 lệnh dưới đây với công cụ hợp nhất `scripts/object_clip.py` (đã gộp ONNX `BiRefNet-ToonOut`/`ISNet-IS` & YOLO `detect`). Tra cờ chi tiết → `object_clip.py <subcmd> --schema --compact`.

```bash
# 1. Kiểm tra backend cục bộ + tự đề xuất chủ thể (Set-of-Mark M1..Mk):
python3 scripts/object_clip.py probe --ass ep.ass --frames-dir frames/ --compact
python3 scripts/object_clip.py discover --frames-dir frames/ --sign-roi x,y,w,h --out-dir disc/ --compact

# 2. Phân vùng FBF (chọn M1 từ discovery_som.png, hoặc --backend onnx|color|grabcut|diff|masks):
python3 scripts/object_clip.py segment --frames-dir frames/ --backend auto --proposals disc/proposals.json \
  --select M1 --cadence-dedup --smooth-contour 2.0 --vector-backend bezier --p-scale 4 --output masks.json --force --compact

# 3. Tiêm FBF \iclip (che khuất sign) hoặc \clip (lộ trong vật thể) — không sửa đè file gốc:
python3 scripts/object_clip.py apply --ass ep.ass --masks masks.json --mode iclip --slug occluder --fold --output ep_clip.ass --force --compact

# 4. Bắt buộc tự soi burn-in libass phóng 2× (không tin mù vào IoU/PASS):
python3 scripts/visual_evidence.py preview-burn ep_clip.ass --video v.mkv --audit-frames 0,12,24 --roi x,y,w,h --zoom 2 --crop-out clip_qa2x.png --force --compact
```

- **Nhận diện bộ phận anime (face/head/hand)**: `python3 scripts/object_clip.py detect --image f.png --model anime_parts.onnx --compact`
- **Ghi chú nguồn bổ trợ**: [geometry-animation.md](geometry-animation.md), [sign-fx-recipes.md](sign-fx-recipes.md), Colab GPU (`SAM 2.1`/`SAM 3`/`SAMURAI`/`MatAnyone 2`) qua `scripts/colab_bridge.py`.

---

## 0. Nguyên Tắc Cốt Lõi — Agent Suy Nghĩ Trước, Script Chỉ Là Đòn Bẩy

`object_clip.py` **không phải nút bấm "1-click ra sản phẩm hoàn hảo"**. Nhiệm vụ của script là tự động hóa các thao tác lặp lại tốn thời gian (trích frame, chống sôi nét cadence, bám biên nhiều frame, tiêm centisecond FBF), còn **khả năng quan sát, phán đoán hình học và quyết định phương pháp phải thuộc về Agent**:

1. **Quan sát cảnh trước khi chọn cách cắt**:
   - **Vật cản tĩnh hoặc hình học anime đơn giản** (1–3 lọn tóc nhọn tĩnh, cạnh tường, khung cửa, vai nhân vật đứng yên): **ĐỪNG** dùng phân vùng pixel raster thô rồi vector hóa ra đường răng cưa 40+ đỉnh. Hãy chạy `visual_evidence.py ruler-crop frame.png --roi x,y,w,h --zoom 3 --points "..." --output ruler.png --force --compact` để đọc trực tiếp tọa độ biên + mã màu ASS rồi viết thẳng đường Bézier sạch (`\iclip` chỉ 5–15 lệnh `m/l/b`) — vừa sắc tuyệt đối, vừa nhẹ, vừa không bao giờ răng cưa.
   - **Vật cản chuyển động cel-shaded** (tóc lắc, tay vẫy nhiều frame): Dùng script để tự động hóa phần lặp FBF, nhưng luôn bật `--smooth-contour 1.8` (hoặc `2.0–2.5`) + `--vector-backend bezier --p-scale 4` + `--cadence-dedup` để triệt tiêu răng cưa pixel; ưu tiên `color` + `--include-outline` + `--morph-close` thay vì `diff` nếu nền chữ gốc có rung 1px gây đốm đen bám mép.
2. **Không bao giờ tin mù vào `IoU` hay `quality_gate = PASS`**:
   - Một mask có `IoU = 0.90+` vẫn có thể **nham nhở, răng cưa, hoặc lộ đốm chữ gốc** khi burn thật qua `libass`.
   - Bắt buộc mở ảnh burn-in `libass` phóng to 2× (crop đúng vùng sign + mép vật cản) bằng 1 lệnh `visual_evidence.py preview-burn ep.ass --video v.mkv --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png --force --compact` để tự kiểm bằng mắt. Nếu thấy mép cắt răng cưa, lộ viền chữ cũ hoặc miếng đè nền bị phẳng thô — **tuyệt đối không bàn giao**, phải sửa phương pháp cắt / làm mượt biên / xử lý nền đè rồi render kiểm lại.
3. **Miếng đè nền (paint-over) phải hòa vào khung anime**:
   - Không dán một hình chữ nhật đơn sắc phẳng lên bảng gỗ/tường có vân sáng tối; luôn lấy mẫu màu đa vùng/gradient, làm mềm biên (`\blur`) vừa đủ và khớp độ mềm nét chữ (`\blur`) của khung hình gốc.

---

## 1. Quy Trình 6 Giai Đoạn Chuẩn (Stage 0 → Stage 5)

```
[0] discover   ──▶  [1] probe  ──▶  [2] segment  ──▶  [3] stabilize + PlayRes Bézier  ──▶  [4] apply  ──▶  [5] qa
(đề xuất chủ thể,   (đọc ASS,       (--proposals +    (cadence-dedup chống sôi nét,       (inject FBF      (Quality Gate
 xuất SoM M1..Mk &   frames,         --select M1,M2    DIS flow smoothing, depth-order     \clip/\iclip,    PASS|WARN|FAIL,
 discovery_som.png)  backends)       hoặc bbox/prompt) gate, Marching Squares + Bézier)    soft-bands)      header-strip QA)
```

- **Luật an toàn**: không bao giờ ghi đè file `.ass` gốc; luôn xuất candidate và đối chiếu bằng `ass_tools.py compare`.
- **Stage 0 — Set-of-Mark Grounding (`discover`)**: thay vì đoán mò tọa độ pixel bằng mắt, chạy `object_clip.py discover` để tự gom đề xuất (anime YOLO ONNX `person/head/face/hand` + `BiRefNet-ToonOut`/`ISNet-IS` + motion blobs + LAB saliency), xuất `proposals.json`, `som_marks.json` và ảnh lưới `discovery_som.png` gắn nhãn `M1..Mk`. Agent chỉ cần nhìn `discovery_som.png` rồi chọn `--proposals proposals.json --select M1,M2` ở bước `segment` (hoặc tính vùng tránh mặt bằng `safe-zones`).
- **Chế độ chọn tag**:
  - `--mode iclip` (**che khuất sign**): vật thể đi *trước* sign → loại vùng vật thể khỏi sign (nên truyền `--sign-roi` để tối ưu hóa độ mịn biên trong vùng sign và giản lược thô bên ngoài).
  - `--mode clip` (**lộ sign bên trong vật thể**): chữ chỉ hiển thị *bên trong* màn hình/tấm bảng/vật thể di chuyển.
- **Nhãn `Actor` & Fold** (theo chuẩn `ass_organize.py`):
  - Dòng FBF đã clip: `CLIP:<slug>.mask` (hoặc giữ hậu tố vai trò nguồn bằng `--preserve-role`: ví dụ `SIGN:board.header` → `CLIP:<slug>.header` và backup `SRC:<slug>.header`).
  - Dòng gốc sao lưu `Comment:`: `SRC:<slug>` (hoặc `SRC:<slug>.<role>` khi bật `--preserve-role`).
  - Nhóm fold: `04_CLIP` (`--fold`, `--fold-title`).

---

## 2. Cây Quyết Định Chọn Backend Phân Vùng

| Đặc điểm vật thể / cảnh | Backend khuyến nghị | Lệnh / Ghi chú |
|---|---|---|
| Tóc mảnh, váy áo chuyển động, motion blur, cần alpha matting mềm | **`sam2+matanyone` / `birefnet+matanyone` (Colab GPU) → `masks`** | Chạy `colab_bridge.py run roto --mode ephemeral --gpu T4 -- --roto-backend sam2+matanyone ...` (ưu tiên `MatAnyone 2` → fallback v1), nạp vào `object_clip.py segment --backend masks --soft-bands 2` |
| Cảnh đông nhân vật, bị che khuất chéo dài (re-entry), cần lọc nhảy mục tiêu | **`samurai` (Colab GPU) → `masks`** | SAM 2.1 + bộ lọc Kalman motion-aware (`--roto-backend samurai`), hỗ trợ `--neg-points`, `--prompts-json`, `--objects` |
| Mở khóa theo mô tả ngữ nghĩa (open-vocabulary) không cần chấm tay | **`sam3` / `grounded-sam2` (Colab GPU) → `masks`** | Truyền `--text-prompt "anime girl foreground"` (không bắt buộc `--roi`) |
| Nhân vật anime / cel animation (local CPU có `onnxruntime`) | **`onnx`** / **`birefnet`** (ưu tiên `BiRefNet-ToonOut`) hoặc **`isnetis`** | `object_clip.py` tự nhận kiến trúc (`--arch auto\|birefnet\|isnetis` trong `probe`, `--backend onnx\|birefnet\|isnetis` trong `segment`, và lệnh `detect` cho YOLO anime part), trả soft alpha `0..255` chuẩn cho Marching Squares + Bézier |
| Vật thể rõ biên tương phản màu/sáng với nền, chỉ có bbox/điểm neo | **`grabcut`** (local CPU) | Truyền `--proposals ... --select M1` hoặc `--roi`/`--points`/`--neg-points`; tự kéo mask bằng dense DIS optical flow (fallback PyrLK) |
| Vật thể có **màu đồng nhất / cel phẳng** khác nền | **`color`** (local CPU) | Truyền `--target-rgb #RRGGBB` hoặc `--points x,y` + `--color-space lab\|hsv\|bgr` + `--color-tol` |
| Nền **tĩnh** (hoặc có clean-plate), chỉ vật thể chuyển động | **`diff`** (local CPU) | Truyền `--clean-plate bg.png` hoặc `--ref-frame K` + `--diff-thresh` |
| Đã có chuỗi mask/alpha PNG từ AE / Blender / roto thủ công | **`masks`** (local CPU) | Truyền `--masks-dir masks/` hoặc `--masks-manifest roto_manifest.json` (`--invert-mask` nếu đảo cực) |

---

## 3. Lệnh Từng Bước

### Giai đoạn 0 — Tự đề xuất chủ thể & Set-of-Mark (`discover`) & Vùng an toàn (`safe-zones`)

```bash
python3 scripts/object_clip.py discover \
  --frames-dir frames/ --sign-roi 520,260,500,140 \
  --model models/birefnet_toonout.onnx \
  --detector-models models/anime_face.onnx,models/anime_hand.onnx \
  --out-dir disc_out/ --compact

# Kiểm tra vị trí đặt sign/thoại có đè mặt hay tay nhân vật không:
python3 scripts/object_clip.py safe-zones \
  --proposals disc_out/proposals.json --check-box 520,260,500,140 --compact
```

### Giai đoạn 1 — Khảo sát (`probe`)

```bash
python3 scripts/object_clip.py probe --ass ep.ass --frames-dir frames/ --model models/birefnet_toonout.onnx --lines 42 --compact
```

### Giai đoạn 2 & 3 — Phân vùng, chống sôi nét, kiểm chiều sâu & vector hóa Bézier (`segment`)

Local CPU từ kết quả Stage-0 SoM + chống sôi nét anime (`--cadence-dedup`) + DIS flow smoothing + cổng kiểm vật thể đi trước/sau sign (`--depth-dir` + `--occlusion-gate auto`) + đường cong Bézier subpixel (`--vector-backend bezier --p-scale 2`):

```bash
python3 scripts/object_clip.py segment \
  --frames-dir frames/ --backend birefnet --model models/birefnet_toonout.onnx \
  --proposals disc_out/proposals.json --select M1 \
  --sign-roi 520,260,500,140 --outside-epsilon 4.0 \
  --cadence-dedup --temporal-window 3 --track-cc --fill-holes \
  --depth-dir depth_pngs/ --occlusion-gate auto --soft-bands 2 \
  --vector-backend bezier --p-scale 2 --max-vertices 200 --ass ep.ass \
  --save-masks-dir clip_masks/ --output clip_masks.json --compact
```

Từ đầu ra Colab GPU (`sam2+matanyone`, `samurai`, hoặc `sam3`):

```bash
python3 scripts/colab_bridge.py run roto --mode ephemeral --gpu T4 --dry-run --compact \
  -- --frames-dir frames/ --roto-backend sam2+matanyone --box 640,220,260,340 --neg-points "540,280" --out-dir roto_out/

python3 scripts/object_clip.py segment \
  --frames-dir frames/ --backend masks --masks-manifest roto_out/roto_manifest.json \
  --sign-roi 520,260,500,140 --cadence-dedup --temporal-window 3 \
  --vector-backend bezier --p-scale 2 --soft-bands 2 --max-vertices 200 \
  --ass ep.ass --output clip_masks.json --compact
```

### Giai đoạn 4 — Tiêm thẻ FBF `\clip`/`\iclip` vào file ASS (`apply`)

- Tự căn mốc thời gian theo trung điểm **bội số 10ms (centisecond)** chống khe hở 1 frame trên `libass`/Aegisub.
- Hỗ trợ `--soft-bands 2|3` (khi `masks.json` có `soft_band_drawings`) để chồng lớp `\iclip` có chuyển sắc `\alpha` mượt cho tóc/motion blur.
- Nếu dòng gốc chứa `\fad`/`\fade`/`\t`/`\move`/`\k`, lệnh mặc định từ chối — hãy bake bằng `motion_studio.py fbf-bake` trước (chỉ dùng `--allow-time-tags` khi chấp nhận rủi ro).

```bash
python3 scripts/object_clip.py apply \
  --ass ep.ass --masks clip_masks.json --lines 42 \
  --mode iclip --soft-bands 2 --slug hair --on-existing-clip intersect \
  --fold --output ep_clipped.ass --report apply_report.json --compact
```

### Giai đoạn 5 — Subject Quality Gate & Kiểm chứng hình ảnh (`qa`)

`qa` chạy `evaluate_subject_quality_gate` (`PASS` | `WARN` | `FAIL`) kiểm tra OOB, empty spikes, mid-span IoU, `area_jitter_p95`, `vertex_over_budget_frames`, `gated_background_frames` kèm `agent_hints` gợi ý cách sửa. Overlay PNG gắn dải header riêng 28px ở trên cùng (**không đè chữ lên pixel video gốc**):

```bash
python3 scripts/object_clip.py qa \
  --masks clip_masks.json --frames-dir frames/ --out-dir clip_qa/ --compact
python3 scripts/studio_pipeline.py visual-qa ep_clipped.ass --video video.mkv --frames 10 24 38 --out-dir vqa/ --compact
python3 scripts/ass_tools.py compare ep.ass ep_clipped.ass --compact
```

---

## 4. Bẫy Thường Gặp & Cách Xử Lý

1. **Sôi nét (line boiling) trên anime vẽ 2s/3s**: bật `--cadence-dedup` (tự gom frame đứng cel chung 1 mask & 1 vector), kết hợp `--vector-backend bezier --p-scale 2`.
2. **Nhân vật đi *phía sau* sign nhưng vẫn bị cắt nhầm `\iclip`**: truyền `--depth-dir` (Depth Anything V2 / Metric3D) + `--occlusion-gate auto` để tự kiểm tra độ sâu tiền cảnh/hậu cảnh trước khi xuất contour.
3. **Lệch tọa độ video vs `PlayRes`**: luôn truyền `--ass ep.ass` hoặc `--play-res WxH` ở bước `segment`; `apply` báo lỗi cứng nếu `mask.play_res != ASS.PlayRes`.
4. **Nháy 1 frame / lỗ thủng / tràn ngân sách đỉnh**: bật `--track-cc`, `--fill-holes`, `--temporal-window 3` (mặc định dùng DIS flow warping), đặt `--sign-roi` + `--outside-epsilon 4.0` và `--max-vertices 200`.
5. **Hở mép anti-alias hoặc tóc mảnh / DoF blur**: dùng `--soft-bands 2` với alpha mềm (`birefnet`/`matanyone`), hoặc chỉnh nhẹ `--dilate-px 1` (viền gắt) / `--erode-px 1` (quầng DoF blur loang rộng).
6. **Đảo nhầm `\clip` vs `\iclip`**: `\iclip(mask)` **ẩn** vùng trong mask (vật thể che chữ); `\clip(mask)` **chỉ hiện** vùng trong mask (chữ nằm trong vật thể).
## Combining Occlusion with Region-Clipped Grain & High-Zoom QA
- **Base layers vs. grain layers**: Apply `\iclip(m ...)` directly to base mask/slot/text layers on partially occluded frames. For font-grain layers that already consume `\clip(...)` for their color region, compute `region_poly.difference(occluder_poly)` via `shapely` and emit a single clean `\clip(m ...)`.
- **6×–10× close-up QA gate**: Full-frame thumbnails hide `2–3 px` dark-border overhang and sparse bright grain dots bleeding outside letters. Always inspect a `6×–10×` side-by-side (`RAW` vs `BURNED` in `BT.709 RGB` space) close-up on every sign plus all partial-occlusion and flash boundary frames before finalizing.
