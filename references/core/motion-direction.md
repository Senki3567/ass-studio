# Đạo diễn & Thiết kế Motion (Original Creation)

Đọc khi **thiết kế mới** (OP/ED KFX, title card, stylized sign) — bổ sung cho vòng 4 vai trò vốn thiên về dịch ngược từ raw ở [agent-motion-architecture.md](../typeset-motion/agent-motion-architecture.md). Mọi ngưỡng số dưới đây là **mặc định (defaults)**, luôn ưu tiên **override theo bằng chứng footage/nhạc thực tế**.

## 1. Direction-Before-Keyframes (Chốt định hướng trước khi viết tag)

1. **Ba trụ cột (3 Pillars)**: *Emotional intent* (cảm xúc muốn gợi) → *Visual narrative* (setup → action → resolution) → *Motion craft* (trọng lượng, quỹ đạo, follow-through).
2. **Ba tính từ tâm trạng (3 Adjectives)**: chốt đúng **3 tính từ** (ví dụ: *sắc, lạnh, tiết chế*) làm bộ lọc loại bỏ mọi tham số sai chất.
3. **Ma trận Tone 2×2 (`Calm ↔ Kinetic` × `Soft ↔ Sharp`)**: chọn **1 ô** cho toàn bộ đoạn/OP/ED; trộn ô là nguyên nhân phổ biến nhất gây cảm giác chắp vá:
   - *Calm + Soft*: nhịp chậm, easing dài, hold rộng, 0% overshoot.
   - *Calm + Sharp*: chính xác, gọn, dứt khoát, overshoot 0–3%.
   - *Kinetic + Soft*: nảy, hữu cơ, spring/overshoot 10–20%.
   - *Kinetic + Sharp*: cắt nhanh, snap mạnh, nhấn đúng phách.
4. **Đặt tên Concept**: tóm tắt ý tưởng trong 1 tên gọi + 4–6 câu lý do (rationale) trước khi dựng `scene.json`.

## 2. Phân cấp 3 tầng & Kỷ luật Tiết chế (Restraint)

| Tầng | Vai trò | Cách chuyển động |
|---|---|---|
| **Hero** | Chủ thể duy nhất người xem cần nhìn | Chuyển động đậm nhất, easing rõ nhất, hạ cánh đúng nhịp |
| **Support** | Bóng đổ, viền phụ, phụ đề phụ trợ | Nhỏ hơn, nhanh hơn, settle trễ `40–80ms` (follow-through), không tranh mắt Hero |
| **Texture** | Grain, glow nền, drift nhẹ | Cực khẽ, tương phản thấp, vòng lặp mượt, không cắt gắt |

- **Luật tiết chế**: tối đa **1 Hero** (và 1 glowing hero) mỗi khung; khi $N \ge 3$ phần tử, **$\le 1/3$** chuyển động mạnh cùng lúc; tối đa **1 kiểu camera move** mỗi nhịp; tối đa **1 "wow" moment** mỗi đoạn; **hold tĩnh $\ge 0.3\text{s}$** (`7–20f`) sau mỗi cú hit.
- **Không animate**: chữ đang đọc (cấm loop-animate); không "transition cái transition" (tránh vừa quay vừa wipe vừa fade cùng lúc); không dùng overshoot cho nội dung nghiêm túc.
- **Vòng chốt *"Refine, do not add"***: ở lượt hoàn thiện cuối, **chỉ** tinh chỉnh cho khớp nhịp/cân đối/màu — **không** đắp thêm lớp trang trí mới.

## 3. Macro Arc, Nhịp cắt & Bố cục

- **Cung năng lượng (Macro Arc)**: `Establish → Develop → Climax → Resolve` (*năng lượng = đạo hàm tần suất cắt*).
- **Cut Craft**: ưu tiên hard cut hoặc **Cut on Action** (chuyển cảnh tại đỉnh motion khớp hướng vector) và **J/L overlap** (dòng sau lead-in `4–12f`, dòng trước lead-out `12–24f`). Không lạm dụng `\fad(300,300)` làm nạng che timing.
- **Bố cục tỷ lệ `PlayRes`**: rule of thirds (`W/3`, `2W/3`), lưới `unit = PlayResY / 135`, lề an toàn `5%` mỗi cạnh theo ink bbox cho chữ UI/không bám vật thể (**miễn trừ** sign track bám footage). Parallax theo `\layer`: nền `0.2`, trung cảnh `0.6`, tiền cảnh `1.2`.
- **Intent Notes trước IR**: ghi ngắn `PURPOSE / HERO / SUPPORT / TEXTURE / BEAT / BREAK+reason` trước khi biên dịch `scene.json` v2 (trường tùy chọn `direction` và `component.role` — chỉ dùng cho sáng tạo mới, không ép lên RE).

## 4. Quỹ đạo, Easing & Phân tầng Đọc được

- **Tách Spatial Path khỏi Temporal Easing**: phân biệt lỗi pivot/quỹ đạo (`\org`/`\pos`) với lỗi đường cong (`\t`). Mắt người dễ tha thứ cho khởi đầu nhanh nhưng rất kỵ kết thúc cụt — ưu tiên bật nhanh và **tail giảm tốc 80–90%**.
- **Ngưỡng mặc định (override bằng footage)**:
  - **Enter**: ease-out `cubic-bezier(0.16, 1, 0.3, 1)` (hoặc `Cubic` `(0.33, 1, 0.68, 1)`).
  - **Exit**: ease-in `cubic-bezier(0.7, 0, 0.84, 0)`, nhanh bằng **~0.5×** enter.
  - **Move (giữ trên màn hình)**: ease-in-out `(0.65, 0, 0.35, 1)`.
  - **Overshoot (playful)**: `(0.34, 1.56, 0.64, 1)` (10–20%); `linear` chỉ dùng cho loop vô hạn.
  - **Tối đa 2 đường easing chủ đạo** (1 in, 1 out) trong cùng 1 OP/ED.
  - **Stagger**: `40–80ms` giữa các item (grid dày `20–40ms`), **trần tổng reveal `600–800ms`** — vượt trần thì thu offset hoặc đổi sang stagger theo khoảng cách từ tâm.
- **Chẩn đoán lỗi nhanh**: *cứng/robot* → đang dùng `linear`/đối xứng cho enter, đổi sang ease-out · *lơ lửng/chậm* → cắt duration ~30%, làm gắt ease-out · *rẻ/rối* → xuất hiện cùng lúc (thiếu stagger) hoặc mọi vật thể dùng chung 1 duration bất kể kích thước · *máy móc* → thiếu anticipation (`60–120ms`), follow-through hoặc đường cong (arc).
- **Chromatic Restraint**: `1 primary + 1 accent + 2–3 hue-tinted neutrals (C = 0.005–0.02)`. Cảnh tối dùng `L = 0.70–0.85, C = 0.12–0.18` (tránh rung chroma 4:2:0 trên dấu tiếng Việt).
- **Tiered Readability Motion** (khi cần giảm kích thích/ưu tiên đọc): **Drop** (shake lớn, strobe, xoay toàn khung) / **Soften** (`\fad <= 200ms`) / **Keep** (fade nhẹ, đổi màu, motion mang nghĩa).
