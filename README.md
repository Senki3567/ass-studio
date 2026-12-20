# ASS Studio — Hệ thống Làm Phụ đề ASS, Typesetting, Motion, Font Intelligence & Việt hóa Font 2 Tầng

Skill đa nền tảng (**Claude Code**, **Codex**, **OpenCode v2**, **Antigravity IDE + CLI**) cho toàn bộ chu trình sản xuất phụ đề `.ass` chuyên sâu — nạp ngữ cảnh theo 3 tầng tiết kiệm token, tích hợp pipeline kiểm chứng 1-lệnh, chuẩn hóa 3 vai trò subagent đọc-only (`Verifier`, `Critic`, `Auditor`) và tuân thủ chính sách **0 dependency bắt buộc mới**.

---

## 1. Năng lực Cốt lõi

| Trụ cột năng lực | Chức năng chính |
|---|---|
| **1. Typeset Sign, Motion & DepCtrl Craft** | Dịch ngược chuyển động từ raw (`probe`, `fit-curve`), track phẳng PyrLK + ECC + `--occlusion-guard` + `--color-track` (`motion_track.py`), giải phối cảnh 3D `quad-to-ass3d` ($d=312.5$), uốn bề mặt cong/cầu/spline/ribbon/depth FBF (`surface_warp.py`: `spline-fbf` 3–5 điểm điều khiển, `mesh-track`, `auto-ribbon --export-spline`, `project`, `adhere`, `shade-fbf`), che vật thể FBF `\clip`/`\iclip` & phát hiện bộ phận anime ONNX hợp nhất (`object_clip.py`: `discover`/`probe`/`detect`/`segment`/`apply`/`qa`), 11 primitive fansub thuần Python (`depctrl_craft.py`), xử lý vector `\p1` (`shape_ops.py`: `vtracer`/OpenCV, `skia-pathops`/Shapely/raster boolean, `offset`, `stroke-to-outline`, `feathered-wipe`, `merge-drawings`, `flip-mask`), `cel_font.py`, cầu nối **VectorCraft** / **EffectCraft** (`craft_bridge.py`) & GPU offload Colab (`colab_bridge.py`, `colab_workers/`). |
| **2. Karaoke & KFX** | Kiểm kê component/dialect/clock `\k` (`kfx_inspect.py`), tương thích Aegisub Automation (`Templater`, `karaOK`, `The0x539`), `aegisub-cli`, kiểm toán palette màu và chuyển layout lyric. |
| **3. Ba Workflow Ngôn ngữ** | **(a) OCR hardsub** (`ocr_worker.py`), **(b) Căn EN–VI & hiệu đính theo JP** (`alignment/sub_align.py`), **(c) Trực dịch JP** kèm `trans note`. |
| **4. Font Intelligence & Việt hóa 2 Tầng** | DB cục bộ `font_intel.sqlite` + **FontDNA-V2** (`models/fontdna-v2/manifest.json` hỗ trợ lazy-download kèm xác minh SHA-256 vào cache cục bộ), tra cứu song song `fonts.typesetting.cc`, bù `cap_scale`, **Tầng 1 Việt hóa M7.1** (11 profile, `recipe.json`, QA `\bord4`) và **Tầng 2 tinh chỉnh tương tác**, kèm `font_pack.py` (`font-subset`, `ass2ttf`). |
| **5. Kiểm toán, Tổ chức, Tối ưu & Series Full-Scale** | Pipeline 1-lệnh (`studio_pipeline.py`: `qc`, `visual-qa`, `series-qc`, `organize`) + cờ `--compact` (`agent_io.py`), gom 6 Mega-Tool MCP (`ass_studio_mcp.py`), chuẩn hóa Actor & Aegisub fold (`ass_organize.py`), kiểm cú pháp tag & `\fay` dấu Việt (`lint-tags`), timing (`timing-qc` + `shot_detect.py`), `font-audit`, `scan_layout_overflow.py`, `ass_optimize.py` (5 guard Dual-Clock + `--prune-invisible` + `--coalesce-gradients`), `series_bible.json`, kho phụ đề `subs.typesetting.cc`. |
| **6. Render & Kiểm chứng Thị giác (Agent-First)** | Render RGBA `libass.so.9` (`libass_render.py` + bắt font fallback im lặng `--fail-on-font-fallback`), đo lưới tọa độ & màu ASS `&HBBGGRR&` (`visual_evidence.py ruler-crop`), khung nhìn VLM (`--ruler-grid`, `--motion-trail`, `--auto-roi`, `--overlay-bbox`, `readability-check` OKLab 2 lớp, `seam-check`, `blur-calib`, `preview-burn --all-unique-sheet` soi 100% unique frames trong 1–3 contact sheet `[RAW | BURN]` và `--zoom 2 --crop-out --tonemap auto`), HDR PQ/HLG tone-map (`video_frames.py`). |

---

## 2. Cài đặt & Kiểm tra Môi trường

- **Python 3.10+**: xem [`requirements.txt`](requirements.txt). Các script cốt lõi (`ass_tools.py`, `studio_pipeline.py`, `depctrl_craft.py`, `kfx_inspect.py`, `studio_check.py`, `alignment/sub_align.py`) chạy bằng thư viện chuẩn; thư viện nâng cao (`uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, `onnxruntime`) đều lazy-import tùy chọn có fallback.
- **Gói hệ thống khuyến nghị**: `libass9`, `ffmpeg`, `ffprobe`, `python3-fontforge` (tùy chọn: `blender`, `aegisub-cli`, `alass`).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/studio_check.py --probe --compact
```

### Khởi tạo Font Intelligence DB (chỉ làm 1 lần trên máy mới)
```bash
python3 scripts/font_db.py index --font-dir ~/.local/share/fonts
python3 scripts/font_db.py enrich-cc
python3 scripts/font_db.py embed-dna --vi-only --download-model
python3 scripts/font_db.py stats
```

### Đồng bộ Đa Harness (`Claude Code`, `Codex`, `OpenCode`, `Antigravity IDE + CLI`)
```bash
# Kiểm thử không ghi
bash scripts/sync_skill.sh --dry-run

# Đồng bộ bản core gọn (<= 85 file, < 5 MB; loại tests/, evals/, colab_workers/, archive/)
bash scripts/sync_skill.sh

# Đồng bộ kèm Colab GPU workers và 3 subagent đọc-only
bash scripts/sync_skill.sh --targets claude,codex,opencode,antigravity-ide,antigravity-cli --with-colab --with-agents
```
Chi tiết adapter từng harness xem tại [references/core/harness-compatibility.md](references/core/harness-compatibility.md).

---

## 3. Tổ chức Kho & Kiến trúc Nạp Ngữ cảnh 3 Tầng

- **Tầng 0 (Cổng nạp mặc định, < 10 KB)**: [`SKILL.md`](SKILL.md) — Luật bất biến, định tuyến tác vụ, tra bẫy nhanh và quy tắc gọi subagent. Cổng dự án siêu gọn cho Codex/repo discovery tại [`AGENTS.md`](AGENTS.md).
- **Tầng 1 (Playbook theo 6 nhóm miền tác vụ trong `references/`)**:
  - `references/core/` — Chiến lược, ASS model, đa harness, `scene.json`, multi-agent QC, đạo diễn motion và **Sổ tay CLI đầy đủ** ([`cli-reference.md`](references/core/cli-reference.md)).
  - `references/typeset-motion/` — Typeset sign, tracking, phối cảnh 3D, hình học `\p1`, công thức FX, kiến trúc Agent Motion, thuật toán cộng đồng, VectorCraft/EffectCraft, Blender/AAE, video & visual reasoning.
  - `references/fonts/` — Tra cứu font (`font-selection.md`), dựng font & M7.1 (`font-reconstruction.md`), tinh chỉnh dấu Việt Tầng 2 (`vi-font-refinement.md`).
  - `references/karaoke/` — Thiết kế karaoke, Templater/karaOK/The0x539, `aegisub-cli`, automation & retarget lyric.
  - `references/localization/` — OCR hardsub, căn EN–VI (`alignment/`), trực dịch JP, thoại/xưng hô & kho phụ đề.
  - `references/qc-delivery/` — Timing, sửa trường/QC, đồng bộ phiên bản, màu/palette, sản xuất series nhiều tập, hiệu năng render, playback & phát hành.
- **Tầng 2 (Ngoài nạp mặc định — chỉ mở khi cần)**:
  - `references/archive/` — Case thực tế, bài học liên dự án, lịch sử & nguồn nghiên cứu.
  - `references/evals/` — Bộ bài kiểm định workflow & thị giác cho harness/model.
- **Subagent Đọc-Only & Adapter (`agents/`)**:
  - `agents/roles/` — 3 đặc tả vai trò chuẩn đọc-only (`ass-verifier`, `perceptual-critic`, `dialogue-auditor`).
  - `agents/openai.yaml` — Metadata giao diện Codex.
  - `agents/claude/` & `agents/opencode/` — Manifest đọc-only tương thích Claude Code và OpenCode v2.
- **Công cụ thực thi (`scripts/`)**: Bao gồm bộ chạy liên hoàn [`studio_pipeline.py`](scripts/studio_pipeline.py), MCP server 6 Mega-Tool [`ass_studio_mcp.py`](scripts/ass_studio_mcp.py), helper output gọn [`agent_io.py`](scripts/agent_io.py), các công cụ ASS/Organize/Motion/Surface-Warp/Object-Clip/Font/Visual/OCR/Alignment/Colab (`colab_bridge.py`, `colab_workers/`) và script đồng bộ [`sync_skill.sh`](scripts/sync_skill.sh).
- **Bộ eval hồi quy (`evals/`)**: [`evals/run_evals.py`](evals/run_evals.py) chạy kiểm thử đầu-cuối trên fixture [`evals/fixtures/golden_ep.ass`](evals/fixtures/golden_ep.ass) (chỉ dùng trong repo nguồn, không copy sang bản sync).

---

## 4. Kiểm thử & Quy trình Phát triển

```bash
# Kiểm tra cú pháp và bộ test không phụ thuộc thư viện ngoài
python3 -m py_compile scripts/*.py scripts/alignment/*.py scripts/colab_workers/*.py tests/*.py evals/*.py
python3 -m unittest tests/test_skill_hygiene.py tests/test_agent_first_contracts.py tests/test_wave_upgrades.py tests/test_ass_tools.py tests/test_ass_optimize.py tests/test_ass_organize.py tests/test_ass_studio_mcp.py tests/test_craft_bridge.py tests/test_kfx_inspect.py tests/test_typesetting_subs.py tests/test_cross_track_integration.py tests/test_sub_align.py
python3 evals/run_evals.py --compact

# Trên máy có đủ dependency (libass, PIL, cv2, fontTools, FontForge):
python3 -m unittest discover -s tests -p "test_*.py" -v
```

### Quy trình cập nhật (Single Source of Truth)
1. Sửa code/tài liệu trực tiếp tại repo nguồn `ass-studio`.
2. Chạy suite kiểm thử liên quan (bắt buộc qua `test_skill_hygiene.py` để bảo đảm trần kích thước `SKILL.md` và 0 link gãy).
3. Đồng bộ sang harness: `bash scripts/sync_skill.sh --with-agents`.
4. Commit & push lên GitHub.
