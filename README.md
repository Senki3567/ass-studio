# ASS Studio — Hệ thống Làm Phụ đề ASS, Typesetting, Motion, Font Intelligence & Việt hóa Font 2 Tầng

Skill đa nền tảng (`Codex`, `Claude Code`, `OpenCode`, `Antigravity`) cho toàn bộ chu trình sản xuất phụ đề `.ass` chuyên sâu — từ **typeset sign & dịch ngược motion trên `libass`**, **karaoke/KFX**, **OCR/căn EN–VI/trực dịch JP**, **kiểm toán series nhiều tập**, đến **hệ sinh thái Font Intelligence (`FontDNA-V2`) & Việt hóa font 2 tầng (`M7.1` + tinh chỉnh tương tác)**.

---

## 1. ASS Studio làm được gì?

| Trụ cột năng lực | Chức năng chính |
|---|---|
| **1. Typeset Sign, Motion & Vector/EffectCraft** | Dịch ngược chuyển động từ raw (`probe` cadence 1s/2s/3s, `fit-curve` easing), track phẳng CV lai PyrLK + ECC (`motion_track.py`), giải phối cảnh 3D `quad-to-ass3d` ($d=312.5$), xử lý vector/wipe `\p1` (`shape_ops.py`), sinh font nét rung cel-ink (`cel_font.py`), biên dịch Declarative Motion IR (`scene.json` v2) đa phân đoạn `\t`/FBF, cầu nối MCP/CLI **VectorCraft** (`svg-to-ass`, vector mask `\p1`) & **EffectCraft** (`extract-keyframes`, `render-compare` 700ms GPU). |
| **2. Karaoke & KFX Compatibility** | Kiểm kê component/dialect/clock `\k` (`kfx_inspect.py`), tương thích Aegisub Automation (`Templater`, `karaOK`, `The0x539`), kiểm toán màu gradient/palette và chuyển layout lyric. |
| **3. Ba Workflow Ngôn ngữ Tích hợp** | **(a) OCR hardsub** (`ocr_worker.py` + rescue/PR), **(b) Căn EN–VI & hiệu đính theo JP** (`alignment/sub_align.py` giữ nguyên provenance/EN ẩn), **(c) Trực dịch JP** kèm `trans note`. |
| **4. Font Intelligence & Việt hóa Font 2 Tầng** | DB cục bộ `font_intel.sqlite` + neural embedding **FontDNA-V2** (`models/fontdna-v2/glyphdna.onnx`), tra cứu song song `fonts.typesetting.cc` & `vietfont.vn`, bù `cap_scale` chuẩn hóa chiều cao, **Tầng 1 Việt hóa thô tự động M7.1** (`11` profile thích ứng: Serif, Script, Condensed, Wide, Hollow 3D, Grunge, Hairline, Pixel 8-bit, Blackletter) và **Tầng 2 tinh chỉnh tương tác** theo phản hồi người dùng (`recipe.json` + `tweak` + VectorCraft SVG). |
| **5. Kiểm toán Kỹ thuật & Full-Scale Series** | Kiểm cú pháp tag (`lint-tags`), so dấu vân tay style (`compare --style-fingerprint`), timing (`timing-qc` CPS/flash/micro-gap/cut-bleed), độ phủ font & giải mã `[Fonts]` (`font-audit`), tràn lề pixel thực qua `libass` (`scan_layout_overflow.py`), tối ưu cache FBF near-lossless có 5 lớp bảo vệ (`ass_optimize.py`), quản trị đa tập (`series_bible.json`, `series-audit`), kho phụ đề `subs.typesetting.cc` / Hugging Face / SeaDex. |
| **6. Render & Kiểm chứng Thị giác** | Render RGBA cô lập font qua `libass.so.9` (`dfp=0`, `--summary-stats`), ghép bảng so khớp raw-overlay & kiểm chứng chuyên sâu (`visual_evidence.py`: `compare --hf-grain --native-crop`, `seam-check`, `blur-calib`, `preview-burn`), kiểm tra 5 trục Perceptual Critic ở native 1:1 và `\bord4`. |

---

## 2. Yêu cầu hệ thống & Cài đặt

### 2.1 Thư viện & công cụ cần thiết
- **Python 3.10+** với các gói trong [`requirements.txt`](requirements.txt): `numpy`, `Pillow`, `opencv-python`, `fonttools`, `onnxruntime` (tùy chọn `scipy`; `shapely` hoàn toàn tùy chọn và chỉ lazy-import cho `shape_ops.py boolean` giải tích, không cài vẫn dùng được `--fallback-raster` qua OpenCV).
- **Gói hệ thống bắt buộc** (ví dụ Ubuntu/Debian `apt`):
  - `libass9` (`libass.so.9` — đo chiều rộng pixel, render kiểm chứng & kiểm dấu Việt)
  - `ffmpeg`, `ffprobe` (trích frame/audio chuẩn PTS)
  - `python3-fontforge` (binding `fontforge` trên `/usr/bin/python3` cho hàn boolean `weld_union`, đục rỗng 3D `hollow_mark`, đục hạt rỗ `exclude`)
- **Công cụ tùy chọn theo tác vụ**: `blender` (camera/plane tracking), `aegisub-cli` (chạy Lua automation), MCP servers **VectorCraft** / **EffectCraft**.

### 2.2 Cài đặt Python & Kiểm tra môi trường
```bash
# 1. Cài gói Python (khuyên dùng venv hoặc python hệ thống; script tự dò .venv tại repo hoặc ~/.local/share/ass-studio/.venv)
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. Kiểm tra toàn bộ dependency, FontForge, libass, ONNX và Font DB
python3 scripts/studio_check.py --probe
```
Kiểm tra trong JSON trả về:
- `capabilities.rgba_render_prerequisites`: `true` (đủ `libass`, `PIL`, `numpy`)
- `capabilities.font_db_ready`: `true` (có `font_intel.sqlite`, `fontTools`, `cv2`)
- `capabilities.font_dna_onnx_ready`: `true` (có `models/fontdna-v2/glyphdna.onnx` + `onnxruntime`)
- `capabilities.vi_font_patch_ready`: `true` (đủ `libass`, `fontTools`, `cv2`, `/usr/bin/python3` `fontforge`)

### 2.3 Khởi tạo Font Intelligence DB (chỉ làm 1 lần trên máy mới)
`font_intel.sqlite` lưu ngoài Git tại `~/.local/share/ass-studio/font_intel.sqlite` (có thể đổi bằng biến môi trường `ASS_STUDIO_FONT_DB`):
```bash
python3 scripts/font_db.py index --font-dir ~/.local/share/fonts
python3 scripts/font_db.py enrich-cc
python3 scripts/font_db.py embed-dna --vi-only
python3 scripts/font_db.py stats
```

### 2.4 Đồng bộ Skill vào Harness
```bash
# Đồng bộ từ repo nguồn này sang ~/.gemini/config/skills/ass-studio (và kiểm tra CLI)
bash scripts/sync_skill.sh
```
Xem [references/harness-compatibility.md](references/harness-compatibility.md) khi dùng trên `Codex`, `Claude Code` hoặc `OpenCode`.

### 2.5 Cài đặt 7 Companion Skills bổ trợ (đồng bộ đa thiết bị)
Danh sách chuẩn của 7 skill bổ trợ (tùy chọn) được lưu trong [`companion-skills.json`](companion-skills.json) và tài liệu phân tầng [`references/companion-skills.md`](references/companion-skills.md) theo kiến trúc **Spec → Compile → Verify**:

| Companion Skill | Tầng bổ trợ | Lệnh cài chuẩn |
|---|---|---|
| `iart-ai/motion-design-skills` | Nguyên lý Motion, timing, spacing, typography | `npx skills add iart-ai/motion-design-skills` |
| `canvas-design` (`anthropics/skills`) | Art direction, bố cục poster/title card | `npx skills add https://github.com/anthropics/skills --skill canvas-design` |
| `iart-ai/web-animation-skills` | SVG path, morphing, stagger timeline, 60fps budget | `npx skills add iart-ai/web-animation-skills` |
| `iart-ai/webgl-animation-skills` | Particle systems, GLSL/3D math (xấp xỉ sang ASS) | `npx skills add iart-ai/webgl-animation-skills` |
| `haidrrrry/claude-remotion-skill` | Đồ thị chuyển động khai báo (`remotion-motion-graphics`) | `npx skills add https://github.com/haidrrrry/claude-remotion-skill --skill remotion-motion-graphics` |
| `kajisho5/ffmpeg-skill` | 41 tool FFmpeg/FFprobe, contact sheet, burn-in, mux | `npx ffmpeg-skill --all && npx ffmpeg-skill doctor` |
| `kajisho5/qc-skill` | Cổng QC tất định read-only cho thành phẩm phát hành | `git clone https://github.com/kajisho5/qc-skill.git && cd qc-skill && pip install -e .` |

Cài nhanh toàn bộ trên máy mới từ repo này:
```bash
bash scripts/install_companion_skills.sh --list
bash scripts/install_companion_skills.sh --dry-run --target all
bash scripts/install_companion_skills.sh --target all
```

---

## 3. Bản đồ Định tuyến Tác vụ ("Làm việc gì → Tìm đến đâu?")

| Bạn muốn làm gì? | Tài liệu đọc trước | Script / Công cụ | Lệnh khởi đầu nhanh |
|---|---|---|---|
| **Khảo sát & tìm font Việt / thay font gốc** | [font-selection.md](references/font-selection.md) | `scripts/font_db.py`, `scripts/typesetting_fonts.py` | `python3 scripts/font_db.py match-font orig.ttf --text "Câu đích" --remote --verify-libass` |
| **Việt hóa thô tự động font thiếu dấu (Tầng 1 M7.1)** | [font-selection.md](references/font-selection.md) (E1), [font-reconstruction.md](references/font-reconstruction.md) | `scripts/font_vi_patch.py`, `scripts/font_vi_ff_ops.py` | `python3 scripts/font_vi_patch.py patch orig.ttf --ass ep.ass --style Sign --scope sign --profile auto --save-recipe rec.json` |
| **Tinh chỉnh dấu/glyph theo yêu cầu người dùng (Tầng 2)** | [vi-font-refinement.md](references/vi-font-refinement.md) | `scripts/font_vi_patch.py` (`tweak`, `export-svg`, `render-p1`) | `python3 scripts/font_vi_patch.py tweak rec.json --set marks.hookabove.sx=1.12 --rebuild --verify-sheet qa.png` |
| **Dựng lại font / vẽ logo vector / mask sign** | [font-reconstruction.md](references/font-reconstruction.md), [craft-apps-integration.md](references/craft-apps-integration.md) | `scripts/craft_bridge.py`, MCP VectorCraft | `python3 scripts/craft_bridge.py svg-to-ass mask.svg --format clip` |
| **Làm sign mới / dịch ngược motion từ raw** | [agent-motion-architecture.md](references/agent-motion-architecture.md), [visual-reasoning.md](references/visual-reasoning.md) | `scripts/motion_studio.py`, `scripts/video_frames.py` | `python3 scripts/motion_studio.py probe frames.json --roi x0 y0 x1 y1 --output probe.json` |
| **Track phẳng trực tiếp từ chuỗi frame (PyrLK/ECC)** | [typesetting-tracking.md](references/typesetting-tracking.md), [motion-measurement.md](references/motion-measurement.md) | `scripts/motion_track.py` | `python3 scripts/motion_track.py --frames-dir frames/ --roi x,y,w,h --ref-frame 0 --out track.json` |
| **Track phối cảnh 3D / Blender / AAE** | [perspective-motion.md](references/perspective-motion.md), [blender-aae-motion.md](references/blender-aae-motion.md) | `scripts/motion_fit.py`, `motion_studio.py quad-to-ass3d` | `python3 scripts/motion_studio.py quad-to-ass3d --quad ... --ref-size W H --org X Y` |
| **Chuyển mask raster, wipe mờ & boolean `\p1`** | [geometry-animation.md](references/geometry-animation.md), [sign-fx-recipes.md](references/sign-fx-recipes.md) | `scripts/shape_ops.py` | `python3 scripts/shape_ops.py feathered-wipe --angle 0 --pos 500 --width 120 --bands 8` |
| **Làm FX đa lớp, `\clip` gradient, sóng/lắc/warp** | [sign-fx-recipes.md](references/sign-fx-recipes.md), [geometry-animation.md](references/geometry-animation.md) | `scripts/motion_studio.py`, MCP EffectCraft | `python3 scripts/motion_studio.py compile motion_spec.json --output-ass events.ass` |
| **Tối ưu cache FBF near-lossless (5 lớp bảo vệ)** | [render-performance.md](references/render-performance.md) | `scripts/ass_optimize.py` | `python3 scripts/ass_optimize.py --input fbf.ass --output opt.ass --verify-rgba` |
| **Sinh font TrueType nét rung cel-ink (wobble)** | [font-reconstruction.md](references/font-reconstruction.md), [sign-fx-recipes.md](references/sign-fx-recipes.md) | `scripts/cel_font.py` | `python3 scripts/cel_font.py orig.ttf --out orig_cel.ttf --wobble-px 0.8 --seed 42` |
| **Karaoke / KFX / Templater / Lua Automation** | [karaoke-design.md](references/karaoke-design.md), [kfx-templater-compatibility.md](references/kfx-templater-compatibility.md) | `scripts/kfx_inspect.py`, [aegisub-cli.md](references/aegisub-cli.md) | `python3 scripts/kfx_inspect.py karaoke.ass` |
| **OCR hardsub tiếng Việt từ video** | [ocr-workflow.md](references/ocr-workflow.md), [ocr-source-preservation.md](references/ocr-source-preservation.md) | `scripts/ocr_worker.py` | `python3 scripts/ocr_worker.py --help` |
| **Căn lời Việt đã có theo cue EN (+ JP đối chiếu)** | [alignment-workflow.md](references/alignment-workflow.md), [dialogue-localization.md](references/dialogue-localization.md) | `scripts/alignment/sub_align.py` | `python3 scripts/alignment/sub_align.py --help` |
| **Dịch trực tiếp từ tiếng Nhật có trans note** | [direct-japanese-workflow.md](references/direct-japanese-workflow.md) | Workflow trong tài liệu (agent-driven) | Đọc `references/direct-japanese-workflow.md` |
| **Kiểm toán kỹ thuật 1 file `.ass` / tràn lề** | [field-edits-qc.md](references/field-edits-qc.md), [timing-practice.md](references/timing-practice.md) | `scripts/ass_tools.py`, `scripts/scan_layout_overflow.py` | `python3 scripts/ass_tools.py lint-tags ep.ass && python3 scripts/scan_layout_overflow.py ep.ass` |
| **Quản trị dự án nhiều tập / đồng bộ bản sửa** | [full-scale-series-production.md](references/full-scale-series-production.md), [version-sync-organization.md](references/version-sync-organization.md) | `scripts/ass_tools.py series-audit`, `sync-fbf` | `python3 scripts/ass_tools.py series-audit ep01.ass ep02.ass` |
| **Tìm sub tham khảo (Local / Hugging Face / web)** | [user-subtitle-archives.md](references/user-subtitle-archives.md) | `scripts/typesetting_subs.py`, `typesetting_subs_mcp.py` | `python3 scripts/typesetting_subs.py search "Title"` |
| **Render kiểm chứng, hiệu chuẩn blur & đốt preview** | [visual-evals.md](references/visual-evals.md), [render-performance.md](references/render-performance.md) | `scripts/libass_render.py`, `scripts/visual_evidence.py` | `python3 scripts/libass_render.py ep.ass --times-ms ... --png-dir out/ --summary-stats` |

---

## 4. Cấu trúc Repository

```text
ass-studio/
├── SKILL.md                      # Cổng nạp chính & bản đồ điều hướng skill cho Agent
├── README.md                     # Tài liệu tổng quan hệ thống (file này)
├── companion-skills.json         # Manifest chuẩn (Single Source of Truth) của 7 companion skills
├── requirements.txt              # Danh sách gói Python & system dependencies
├── agents/openai.yaml            # Metadata đăng ký agent (OpenAI/Codex format)
├── models/fontdna-v2/            # Neural model FontDNA-V2 ONNX (glyphdna.onnx, 33MB)
├── scripts/                      # Toàn bộ CLI & engine thực thi độc lập
│   ├── sync_skill.sh             # Đồng bộ repo sang ~/.gemini/config/skills/ass-studio (hỗ trợ --with-companions)
│   ├── install_companion_skills.sh # Cài đặt & đồng bộ 7 companion skills đa thiết bị từ companion-skills.json
│   ├── studio_check.py           # Khảo sát môi trường (libass, ffmpeg, FontForge, ONNX, DB)
│   ├── font_db.py                # DB font cục bộ + FontDNA-V2 + libass verify
│   ├── typesetting_fonts.py      # Client fonts.typesetting.cc (search/detect/preview/download)
│   ├── font_vi_patch.py          # Động cơ Việt hóa M7.1 (11 profile) & tinh chỉnh recipe/tweak
│   ├── font_vi_ff_ops.py         # Helper FontForge subprocess (offset, weld, hollow, exclude, SVG)
│   ├── colab_embed_worker.py     # Tách tải GPU Colab tính FontDNA-V2 + DINOv2 embedding
│   ├── ass_optimize.py           # Tối ưu cache FBF near-lossless Dual-Clock (5 guard, tùy chọn --verify-rgba)
│   ├── ass_tools.py              # Kiểm toán ASS (inspect, lint-tags, timing-qc, font-audit, series-audit, patch, compare --style-fingerprint)
│   ├── cel_font.py               # Sinh font TrueType nét rung cel-ink từ .ttf gốc (fontTools/numpy/cv2)
│   ├── scan_layout_overflow.py   # Đo chiều rộng pixel unwrapped qua libass so với margin
│   ├── kfx_inspect.py            # Kiểm kê cấu trúc KFX/karaoke dialect & clock \k
│   ├── video_frames.py           # Trích frame chuẩn PTS bằng ffmpeg/ffprobe
│   ├── motion_fit.py             # Fit transform (similarity/affine/homography) từ landmarks
│   ├── motion_track.py           # Planar tracker CV lai PyrLK + ECC xuất ass-studio.motion.v1 JSON
│   ├── motion_studio.py          # Probe, fit-curve, compile Motion IR, quad-to-ass3d, text-to-shape, gradient/warp
│   ├── shape_ops.py              # Thao tác hình học \p1 (normalize, mask-to-ass, clip-halfplane, feathered-wipe, boolean)
│   ├── craft_bridge.py           # Cầu nối VectorCraft & EffectCraft
│   ├── libass_render.py          # Render RGBA ASS qua libass.so.9 (hỗ trợ --summary-stats)
│   ├── visual_evidence.py        # Ghép sheet, compare (--hf-grain/--native-crop), seam-check, blur-calib, preview-burn
│   ├── ocr_worker.py             # Pipeline OCR hardsub (extract/checkpoint/Gemini/rescue/export)
│   ├── typesetting_subs.py       # Client kho phụ đề subs.typesetting.cc
│   ├── typesetting_subs_mcp.py   # MCP wrapper cho subs.typesetting.cc
│   └── alignment/                # Bộ căn EN–VI bảo toàn provenance (`sub_align.py`, `ass_parser.py`, `mapping.py`, ...)
├── references/                   # Tài liệu chuyên sâu theo domain (được SKILL.md dẫn trực tiếp)
└── tests/                        # Suite kiểm thử tự động cho toàn bộ module

# Dữ liệu ngoài Git (lưu cục bộ theo máy):
# ~/.local/share/ass-studio/font_intel.sqlite   (chỉ mục ~5,094 face + FTS5 + DNA embeddings)
# ~/.config/ass-studio/                         (cấu hình/session client web nếu đăng nhập)
```

---

## 5. Danh mục đầy đủ Tài liệu Tham chiếu (`references/`)

### 5.1 Nền tảng & Định hướng vận hành
- [`problem-solving.md`](references/problem-solving.md) — Khung chọn phương pháp, nguồn sự thật và phép thử quyết định theo bản chất bài toán.
- [`production-workflow.md`](references/production-workflow.md) — Quy trình tổng từ nguồn tới bản giao cho một tập/phát hành.
- [`harness-compatibility.md`](references/harness-compatibility.md) — Tương thích đường dẫn & công cụ trên Codex, Claude Code, OpenCode, Antigravity.
- [`ass-model.md`](references/ass-model.md) — Cấu trúc file `.ass`, AST override tags, section `[Fonts]` và quy tắc giữ nguyên định dạng.
- [`companion-skills.md`](references/companion-skills.md) — Kiến trúc tích hợp 7 companion skills bổ trợ theo 3 tầng Spec → Compile → Verify, chống rò rỉ cú pháp và fallback độc lập.

### 5.2 Font chữ & Việt hóa Font 2 Tầng
- [`font-selection.md`](references/font-selection.md) — Tra cứu song song `font_db.py` + `typesetting_fonts.py`, bù `cap_scale`, tránh bẫy PANOSE/fake-cmap/Trial, **Luồng E1 (Việt hóa thô tự động M7.1)**.
- [`font-reconstruction.md`](references/font-reconstruction.md) — Dựng font từ footage, quy tắc hình thái dấu Việt và kiến trúc 2 tầng.
- [`vi-font-refinement.md`](references/vi-font-refinement.md) — **Tầng 2**: Quy trình tinh chỉnh tương tác 4 cấp độ (`--profile`, `--set`, `marks.*`, `glyphs.*`, VectorCraft `export-svg`, `hollow_shadow_dx/dy`) theo phản hồi người dùng.

### 5.3 Typesetting, Motion, 3D & Craft
- [`agent-motion-architecture.md`](references/agent-motion-architecture.md) — Kiến trúc 4 vai trò (Decomposer → Motion Architect → Executor → Perceptual Critic) & Hierarchical Coordinate Descent.
- [`community-automation-algorithms.md`](references/community-automation-algorithms.md) — Giải phẫu thuật toán `arch.Perspective`, `ILL/Shapery`, `Gradient Everything`, `Inner Glow`, `libass` internals.
- [`typesetting-tracking.md`](references/typesetting-tracking.md) — Quy trình làm sign, đo layout, masking, blur và tracking thực chiến.
- [`perspective-motion.md`](references/perspective-motion.md) — Xử lý camera đổi góc/scale, nhiều lớp bám một mặt phẳng, `quad-to-ass3d`.
- [`motion-measurement.md`](references/motion-measurement.md) — Fit transform theo frame, xử lý outlier và frame thiếu.
- [`geometry-animation.md`](references/geometry-animation.md) — Xử lý vector `\p1`, ma trận `transform-shape`, Declarative Motion IR, FBF và ngoại suy fade/blur.
- [`sign-fx-recipes.md`](references/sign-fx-recipes.md) — Công thức FX sign nhiều lớp, mask/fade, glow và FBF.
- [`scene-contract.md`](references/scene-contract.md) — Hợp đồng lưu đồ thị `scene.json` v2 (`motion_graph`, `iteration_history`, `falsified_hypotheses`).
- [`craft-apps-integration.md`](references/craft-apps-integration.md) — Tích hợp MCP/CLI VectorCraft & EffectCraft (`craft_bridge.py`).
- [`blender-aae-motion.md`](references/blender-aae-motion.md) — Quy trình track Blender → AAE → Aegisub-Motion & smoothing.
- [`visual-reasoning.md`](references/visual-reasoning.md) — Suy luận FX/motion từ raw và khoanh vùng nguyên nhân lỗi hình.
- [`video-evidence.md`](references/video-evidence.md) — Lấy frame chuẩn PTS/cut/audio/grade từ raw video.

### 5.4 Karaoke & KFX
- [`karaoke-design.md`](references/karaoke-design.md) — Thiết kế intro/highlight/outro, glyph & timing karaoke.
- [`automation-tooling.md`](references/automation-tooling.md) — Chọn Karaoke Templater, Blender/AAE hay generator riêng.
- [`kfx-templater-compatibility.md`](references/kfx-templater-compatibility.md) — Tương thích Templater gốc, `karaOK`, `The0x539`, clock `\k` và dòng `fx`.
- [`aegisub-cli.md`](references/aegisub-cli.md) — Chạy Automation macro cộng đồng qua `aegisub-cli`, giới hạn & fork.
- [`lyrics-layout-retargeting.md`](references/lyrics-layout-retargeting.md) — Biên dịch lyric, khôi phục/đổi font và bố cục karaoke.

### 5.5 Ngôn ngữ & Kho Phụ đề
- [`ocr-workflow.md`](references/ocr-workflow.md) & [`ocr-source-preservation.md`](references/ocr-source-preservation.md) — Quy trình OCR hardsub trọn gói và bảo toàn nguồn.
- [`alignment-workflow.md`](references/alignment-workflow.md) & [`alignment/`](references/alignment/) (`alignment_rubric.md`, `map_schema.md`, `vietnamese_grammar_rules.md`) — Căn EN–VI có bảo toàn cue gốc.
- [`direct-japanese-workflow.md`](references/direct-japanese-workflow.md) — Dịch trực tiếp từ tiếng Nhật kèm trans note trong Effect.
- [`dialogue-localization.md`](references/dialogue-localization.md) — Dịch, xưng hô, lời lặp giữa các tập & ngắt dòng theo pixel `libass`.
- [`user-subtitle-archives.md`](references/user-subtitle-archives.md) — Tra cứu kho phụ đề local, Hugging Face (`CuongBa956/Subtitles`), SeaDex, torrent và `subs.typesetting.cc`.

### 5.6 Kiểm toán, Hiệu năng, Series & Phát hành
- [`timing-practice.md`](references/timing-practice.md) — Time thoại/karaoke từ audio & scene cut; kiểm CPS/flash/micro-gap/cut-bleed.
- [`field-edits-qc.md`](references/field-edits-qc.md) — Sửa trường có kiểm soát & QC theo bằng chứng.
- [`version-sync-organization.md`](references/version-sync-organization.md) — So phiên bản, sync Text/Effect, stable grouping & dọn tag.
- [`color-palette-validation.md`](references/color-palette-validation.md) — Gradient, chu kỳ palette & migration matrix màu.
- [`full-scale-series-production.md`](references/full-scale-series-production.md) — Quản trị dự án nhiều tập, `series_bible.json` và cổng `series-audit`.
- [`multi-agent-qc.md`](references/multi-agent-qc.md) — Kiểm toán nhiều tập với checksum baseline & delegation.
- [`render-performance.md`](references/render-performance.md) — Đo cache, bitmap và tối ưu hiệu năng render softsub.
- [`playback-diagnostics.md`](references/playback-diagnostics.md) — Chẩn đoán playback lệch/drop hoặc trim thừa frame.
- [`delivery-projects.md`](references/delivery-projects.md) — Triển khai qua tập, mux attachment, render encode & Git/LFS.

### 5.7 Bằng chứng, Lịch sử & Đánh giá
- [`workflow-evals.md`](references/workflow-evals.md) & [`visual-evals.md`](references/visual-evals.md) — Bộ tiêu chí đánh giá workflow và thị giác 5 trục.
- [`worked-cases.md`](references/worked-cases.md) — Các ca thực tế và lỗi đã xử lý.
- [`cross-project-evidence.md`](references/cross-project-evidence.md), [`history-evidence.md`](references/history-evidence.md), [`integration-sources.md`](references/integration-sources.md), [`research-sources.md`](references/research-sources.md) — Tổng hợp bài học liên dự án và nguồn đối chiếu.

---

## 6. Kiểm thử & Quy trình Phát triển

### Chạy kiểm thử trong repo
```bash
# Kiểm tra môi trường
python3 scripts/studio_check.py --probe

# Suite Font Intelligence DB & FontDNA-V2 (thêm --online để test API web)
python3 tests/test_font_db.py

# Suite Việt hóa M7.1 (11 tests: TTF/CFF/hollow 3D/hairline/pixel/blackletter/italic/tweak)
python3 tests/test_font_vi_patch.py -v

# Các suite ASS, Motion, KFX, Craft, Visual & Alignment
python3 -m unittest discover -s tests -p "test_*.py" -v
python3 scripts/alignment/test_sub_align.py
```

### Quy trình sửa đổi & phát hành (Single Source of Truth)
1. Sửa code/tài liệu trực tiếp tại repo này (`/home/cuongba956/Desktop/ass-studio`).
2. Chạy test liên quan trong `tests/`.
3. Đồng bộ sang skill đang cài: `bash scripts/sync_skill.sh`.
4. Commit & push lên GitHub (`git push origin main`).
