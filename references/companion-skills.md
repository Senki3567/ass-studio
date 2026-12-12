# Kiến trúc Tầng Companion Skills cho ASS Studio

Tài liệu này quy định cách **ASS Studio** phối hợp với **7 companion skills bổ trợ** (lưu danh sách chuẩn tại [`../companion-skills.json`](../companion-skills.json)) mà vẫn giữ nguyên cấu trúc mô-đun gọn sạch, không làm phình `SKILL.md` và không xung đột với các bất biến kỹ thuật của `libass`.

## 1. Mô hình tích hợp 3 tầng (Spec → Compile → Verify)

Bản chất của typesetting sign, motion FX và karaoke trên `.ass` là đưa tư duy thiết kế/hoạt họa (design, typography, motion, vector, particle/3D) về một định dạng softsub có thể biên dịch và kiểm chứng trên `libass`. Vì vậy, hệ sinh thái được phân tách cứng thành 3 tầng trách nhiệm:

| Tầng | Vai trò | Thành phần phụ trách | Đầu ra chuẩn |
|---|---|---|---|
| **Tầng 1 — Spec (Tư duy Design, Motion & Toán học)** | Đề xuất ý tưởng thị giác, nguyên lý chuyển động, nhịp điệu, đường dẫn SVG, mô hình hạt/3D, đồ thị choreography | 5 skill bổ trợ: `motion-design-skills`, `canvas-design`, `web-animation-skills`, `webgl-animation-skills`, `claude-remotion-skill` | Nguyên lý thiết kế, SVG path, tham số easing/spring, ý tưởng bố cục, `scene.json` v2 |
| **Tầng 2 — Compile (Động cơ ASS Core)** | Chuyển toàn bộ đặc tả sang mã `.ass` hợp lệ, chuẩn tiếng Việt, chuẩn `libass` và bảo toàn cấu trúc file | **ASS Studio Core**: `motion_studio.py`, `craft_bridge.py`, `font_db.py`, `font_vi_patch.py`, `ass_tools.py`, `kfx_inspect.py` | Candidate `.ass`, font Việt hóa `*_VI.ttf/otf`, `scene.json` v2 |
| **Tầng 3 — Verify & Deliver (Kiểm chứng & Đóng gói)** | Trích frame, render đối chứng pixel `libass`, kiểm toán nội bộ ASS, thao tác FFmpeg và QC container phát hành | **ASS Studio Core** (`video_frames.py`, `libass_render.py`, `visual_evidence.py`, `ass_tools.py`, `scan_layout_overflow.py`) + 2 skill bổ trợ: `ffmpeg-skill`, `qc-skill` | Báo cáo 5 trục Perceptual Critic, contact sheet, phán quyết QC pass/fail |

**Nguyên tắc bất khả xâm phạm (Optionality):** Toàn bộ 7 companion skills là **tùy chọn**. Khi chạy trên một thiết bị chưa cài companion skills, ASS Studio vẫn vận hành độc lập 100% bằng tài liệu và script nội tại (xem cột *Fallback độc lập* bên dưới).

## 2. Bản đồ định tuyến 7 Companion Skills vào 4-Role Cognitive Loop

| Companion Skill | Nhóm tầng | Vai trò trong 4-Role Loop | Tầng Coordinate Descent | Dùng khi nào | Công cụ ASS Studio tiếp nhận | Fallback độc lập |
|---|---|---|---|---|---|---|
| **`iart-ai/motion-design-skills`** | Design & Motion Spec | Decomposer, Motion Architect | Tier 1 (Cadence), Tier 4 (Easing), Tier 5 (Blend) | Thiết kế timing, spacing, anticipation, overshoot, follow-through, nhịp typography | `scene.json` v2, `motion_studio.py` (`fit-curve`, `compile`, `wobble`, `wave`) | `agent-motion-architecture.md`, `sign-fx-recipes.md` |
| **`canvas-design`** (`anthropics/skills`) | Design & Motion Spec | Motion Architect, Perceptual Critic | Tier 3 (Layout), Tier 5 (Blend) | Art direction, bố cục poster/title card/hero sign, phân cấp thị giác, khoảng trắng | `font_db.py`, `typesetting_fonts.py`, `font_vi_patch.py`, `libass_render.py` | `font-selection.md`, `typesetting-tracking.md`, `visual-evals.md` |
| **`iart-ai/web-animation-skills`** | Vector & Timeline Spec | Motion Architect, Executor | Tier 3 (Mask/Shape), Tier 4 (Easing), Tier 5 (Perf) | Thiết kế SVG path/morph, reveal theo đường dẫn, stagger timeline, ngân sách 60fps | `craft_bridge.py svg-to-ass`, `motion_studio.py` (`text-to-shape`, `transform-shape`, `path-motion`, `envelope-warp`) | `geometry-animation.md`, `craft-apps-integration.md`, `render-performance.md` |
| **`iart-ai/webgl-animation-skills`** | Procedural & 3D Math Spec | Motion Architect, Executor | Tier 2 (Surface 3D), Tier 4 (Easing), Tier 5 (Blend/Perf) | Mô hình hệ hạt (particles) cho KFX/sign, toán chiếu 3D, xấp xỉ glow/gradient đa tầng | `motion_studio.py` (`quad-to-ass3d`, `clip-gradient`, `compile`), KFX Lua/Python generator | `perspective-motion.md`, `community-automation-algorithms.md`, `karaoke-design.md` |
| **`haidrrrry/claude-remotion-skill`** (`remotion-motion-graphics`) | Declarative Choreography | Motion Architect, Perceptual Critic | Tier 1 (Cadence), Tier 4 (Easing) | Dựng đồ thị chuyển động khai báo theo frame, spring physics, kinetic typography, kiểm frame FFmpeg | `scene.json` v2 (`motion_graph`, đồng hồ kép `settled_by_ms <= sung_start_ms`), `motion_studio.py compile` | `agent-motion-architecture.md`, `scene-contract.md` |
| **`kajisho5/ffmpeg-skill`** | Media Pipeline | Decomposer, Perceptual Critic, Delivery | Tier 1 (Media/Cut), Tier 5 (Delivery) | Probe codec/HDR/YCbCr, tách audio time thoại/karaoke, tìm scene-cut, burn-in preview, remux MKV | Bổ trợ song song `video_frames.py` và `delivery-projects.md` | `video_frames.py`, `video-evidence.md`, `delivery-projects.md` |
| **`kajisho5/qc-skill`** | Delivery QC | Perceptual Critic, Delivery | Tier 5 (Final Audit) | Cổng QC tất định (read-only pass/fail) cho video/audio/subtitle/container trước khi phát hành | Chạy sau bộ cổng nội bộ `ass_tools.py` + `scan_layout_overflow.py` + `libass_render.py` | `ass_tools.py`, `scan_layout_overflow.py`, `field-edits-qc.md` |

## 3. Ranh giới biên dịch cứng (Chống rò rỉ định dạng)

Khi kết hợp các skill thiết kế/web/Remotion/WebGL vào bài toán phụ đề, agent **bắt buộc** giữ 5 ranh giới sau:

1. **Cấm rò rỉ cú pháp ngoài ASS**: Tuyệt đối không đưa CSS `@keyframes`, HTML/SVG raw, React/Remotion `.tsx`, mã GSAP, GLSL shader hoặc Three.js vào file `.ass`. Mọi ý tưởng từ các skill này chỉ được giữ ở mức đặc tả (spec) rồi biên dịch sang override tags hợp lệ của `libass` (`\pos`, `\move`, `\t`, `\clip`, `\p1`, FBF).
2. **Bảo toàn toán học 3D nội bộ của `libass`**: Khi tham khảo 3D từ `webgl-animation-skills`, phép chiếu cuối cùng phải đi qua `motion_studio.py quad-to-ass3d` (tiêu cự nội bộ $d = 312.5$, thứ tự quay $Y \leftarrow X \leftarrow Z$, shear trước scale) hoặc `transform-shape` cho vector `\p1`.
3. **Bảo toàn chuẩn Font tiếng Việt**: `canvas-design` giúp định hướng thẩm mỹ bố cục, nhưng việc chọn/thay/Việt hóa font bắt buộc đi qua `font_db.py` (`vi_count = 134`, `vi_fake_cmap = 0`, bù `cap_scale`) hoặc `font_vi_patch.py` M7.1; không tự chọn font tiếng Anh thiếu dấu từ thư mục font của `canvas-design`.
4. **Phân định rạch ròi `video_frames.py` vs `ffmpeg-skill`**:
   - Dùng `scripts/video_frames.py` cho mọi phép đo tracking/landmark/composite cần chỉ số frame 0-based và PTS tuyệt đối khớp `motion_fit.py` / `visual_evidence.py`.
   - Dùng `ffmpeg-skill` cho thao tác media rộng hơn: probe tổng thể, tách audio, phát hiện scene-cut, ghép contact sheet nhanh, encode hardsub xem thử hoặc mux MKV.
5. **Phân định rạch ròi `ass_tools.py` vs `qc-skill`**:
   - Dùng `ass_tools.py` (`lint-tags`, `timing-qc`, `font-audit`, `series-audit`) và `scan_layout_overflow.py` cho mọi lỗi bên trong file `.ass`.
   - Dùng `qc-skill` làm cổng kiểm định tất định (read-only) trên thành phẩm video/container sau mux/encode. Vì `qc-skill` không sửa file, mọi bản vá `.ass` phải quay lại `ass_tools.py patch` (khóa `baseline_sha256`) hoặc sửa nguồn `scene.json`.

## 4. Đồng bộ và cài đặt đa thiết bị

Danh sách 7 skill được lưu cố định trong [`companion-skills.json`](../companion-skills.json) ngay trong repo `ass-studio`. Khi chuyển sang máy mới hoặc thiết lập thêm harness:

```bash
# 1. Xem danh sách 7 companion skills và lệnh cài chuẩn
bash scripts/install_companion_skills.sh --list

# 2. Chạy thử (dry-run) để kiểm tra trước các lệnh sẽ thực thi
bash scripts/install_companion_skills.sh --dry-run --target all

# 3. Cài toàn bộ 7 companion skills (hoặc chọn đích: gemini | claude | codex | cursor | opencode | all)
bash scripts/install_companion_skills.sh --target all

# 4. Hoặc chỉ cài một tập con cần thiết
bash scripts/install_companion_skills.sh --target claude --only motion-design-skills,canvas-design,ffmpeg-skill
```

Sau khi cập nhật repo `ass-studio`, dùng `bash scripts/sync_skill.sh` để đồng bộ skill chính (kèm `companion-skills.json` và `install_companion_skills.sh`) sang thư mục skill của harness đang dùng; thêm cờ `--with-companions` nếu muốn kích hoạt luôn bộ cài companion skills.
