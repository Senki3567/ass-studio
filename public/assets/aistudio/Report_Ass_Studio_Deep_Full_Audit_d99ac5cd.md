# Báo Cáo Kiểm Toán Tổng Thể Kiến Trúc `ass-studio` (Commit `e438044`)

Phạm vi kiểm toán: **toàn bộ 5 tầng kiến trúc** của kho mã đầy đủ `https://github.com/Senki3567/ass-studio` (`main`, HEAD `e438044`), được thực hiện song song bởi 5 luồng kiểm toán chuyên biệt (đọc trực tiếp mã nguồn, chữ ký CLI, luồng IPC/MCP, hàm dùng chung, heuristic, chi phí token, Colab offload, bộ kiểm thử và eval). Mọi trích dẫn `file:line` dưới đây đối chiếu trực tiếp trên commit `e438044`.

Các chỉ số nền đã xác thực tại `e438044`:
- Unit tests offline: **353/353 PASS** (`failures=0, errors=0, skipped=9`).
- Deterministic evals (`evals/run_evals.py --compact`): **9/9 PASS** (`pass_rate: 1.0`).
- Lean sync (`scripts/sync_skill.sh --targets claude`): **84 file, 0 `.pyc`, 2,780 KB**; `SKILL.md` = 9,272 B (57 dòng), `AGENTS.md` = 1,662 B (25 dòng).
- Kho tài liệu `references/`: **41 file `.md`, 3,876 dòng, 483,063 B (~120.8k token)**.
- Script ≥ 1,000 LOC: **20 file** (dẫn đầu: `surface_warp.py` 4,756 LOC, `font_vi_patch.py` 4,158 LOC, `font_db.py` 3,874 LOC, `motion_studio.py` 2,937 LOC, `visual_evidence.py` 2,438 LOC, `shape_ops.py` 2,328 LOC, `object_clip.py` 2,214 LOC, `ocr_worker.py` 2,155 LOC).
- Kích thước working tree (không tính `.git`): **41 MB** (chủ yếu do `models/fontdna-v2/glyphdna.onnx` **34.2 MB** vẫn đang bị Git track).

---

## 1. Bức Tranh Tổng Quan & Vấn Đề Xuyên Hệ Thống

Thay vì lặp lại góc nhìn cục bộ chỉ xoay quanh `surface_warp`, kết quả kiểm toán cả 5 tầng cho thấy **6 điểm nghẽn kiến trúc mang tính hệ thống** lặp lại trên toàn bộ repo:

1. **Sao chép hạ tầng dùng chung (`agent_io`, ASS parser, helper CV/PIL, libass renderer)** ở **mọi** tầng: `_AgentIOFallback` bị copy-paste **17+ lần** (7 file Core/MCP + 5 file OCR/Align/KFX/Archive + 5 file Fonts + `colab_bridge.py` + 5 `colab_workers/*.py`); parser ASS/timestamp tồn tại **4 bản độc lập** (`ass_tools.Document`, `alignment/ass_parser.py`, `ocr_worker.py`, `scan_layout_overflow.py`); `libass` ctypes/discovery bị nhân bản ít nhất **3 lần**.
2. **Bảo mật & Git Hygiene cấp P0**: Hai mật khẩu plaintext bị hardcode thẳng vào mã nguồn (`typesetting_subs.py:24` và `typesetting_fonts.py:32`), đồng thời trọng số `models/fontdna-v2/glyphdna.onnx` (**34,233,936 B**, quyền `+x`) vẫn bị track trong Git dù `.gitignore:29` và `manifest.json:13` đều ghi là đã loại trừ.
3. **Hybrid 85/15 & Suspect-First chưa đồng bộ toàn repo**: Mới chỉ `surface_warp.py` + `surface_warp_diagnose.py` triển khai đầy đủ vòng lặp `suspect_frames` / `override_frames` / delta. Toàn bộ các tầng còn lại (`motion_track.py`, `motion_studio.py`, `object_clip.py`, `ocr_worker.py`, `alignment/sub_align.py`, `kfx_inspect.py`, `font_vi_qa.py`, `studio_pipeline.py`, `ass_tools.py`, `scan_layout_overflow.py`, `ass_optimize.py`) **thiếu chuẩn `suspect_items` thống nhất** và thiếu cờ `--only-suspects` / patch delta theo ID.
4. **Phình to Monolith & vòng lặp import chéo (circular shims)**: 3 file vượt ~3,800–4,750 LOC (`surface_warp.py`, `font_vi_patch.py`, `font_db.py`), và các module tách ra (`surface_warp_*.py`, `object_clip_*.py`) lại import ngược lại module cha tạo chu trình phụ thuộc và nhân bản hàng chục hàm private.
5. **Heuristic/ngưỡng cứng không được đóng gói thành preset cấu hình**: Không chỉ `surface_warp_ribbon.py` mang giả định vải sáng màu anime mà cả `ocr_worker.py`, `alignment/`, `object_clip_perception.py`, `motion_track.py`, `font_vi_patch.py`, `scan_layout_overflow.py`, `ass_optimize.py`, `ass_organize.py` đều hardcode hàng loạt ngưỡng và tên actor/style cố định.
6. **Lãng phí token & tải ngữ cảnh**: `references/` nặng ~120.8k token với **37/41 file thiếu Quick-Start header** và trùng lặp lớn với `cli-reference.md`; nhiều script vẫn in `json.dumps(..., indent=2)` trực tiếp hoặc trả payload đầy đủ không phân trang/cắt lọc; `agent_io.py:105-108` cắt cụt mảng lồng nhau một cách âm thầm (`max_items=12`) mà không ghi metadata `*_total` / `*_truncated`.

---

## 2. Tầng 1 — Core, I/O, MCP, Pipeline, Organize & Optimize

### Điểm mạnh cần giữ nguyên
- **`ass_tools.Document` (`scripts/ass_tools.py:123-227`)**: Bảo toàn BOM, encoding, kiểu xuống dòng và khối `[Fonts]`/`[Graphics]` uuencoded (`ass_tools.py:158-176`). Lệnh `patch` kiểm tra chặt `baseline_sha256`, `allowed_fields`, `expect`, đọc lại kiểm chứng file nguồn không đổi và chạy `compare` hậu ghi (`ass_tools.py:391-513`).
- **Nguyên tắc `UNKNOWN != PASS`**: Thực thi nghiêm túc trong `studio_pipeline.run_qc` (`235-267, 298-316`) và `run_visual_qa` (`582-675`).
- **`ass_organize.py`**: `_aegi_folddata` idempotent (`236-301`), tự dọn các fold tổng hợp cũ (`1352-1353`), cấp phát ID an toàn (`773-787`) và kiểm chứng `payload_multiset_match` (`1540-1554`).
- **Cổng kiểm tra đóng gói (`scripts/sync_skill.sh`)**: Kiểm soát ngân sách `SKILL.md` ≤ 10 KB (`96-107`), `py_compile`, và ngân sách lean sync (85 file / 5,120 KB tại `394-398`).

### Bug thực tế, code trùng lặp & dead code
- **`_AgentIOFallback` copy-paste 7 lần**: `studio_pipeline.py:24-66`, `studio_check.py:204-234`, `ass_studio_mcp.py:22-63`, `ass_organize.py:36-92`, `scan_layout_overflow.py:301-323`, `ass_tools.py:1457-1499`, `ass_optimize.py:1248-1278`.
- **Parser ASS & discovery bị nhân bản thiếu an toàn**:
  - `scan_layout_overflow.py:155-224` (`parse_ass`) viết lại parser ASS **không có** lá chắn bảo vệ khối uuencoded `[Fonts]`/`[Graphics]`.
  - `ass_organize.py:716-730` lặp lại `_locate_sections`.
  - `scan_layout_overflow.py:33-43` lặp lại logic dò `libass` của `studio_check.py:152-161`.
  - `studio_pipeline.py:841-851` (`_parse_size`) và `ass_optimize.py:1205-1212` (`_parse_res`) lặp lại `agent_io.parse_play_res` (`231-243`).
  - `ass_tools.py:1615-1616` chỉ đọc JSON dạng list hoặc `cuts_ms`, trong khi `studio_pipeline.py:137-154` (`_load_cuts_ms`) hỗ trợ thêm `cuts[].time_ms`.
- **Cờ bị bỏ qua / dead flag / sai lệch hợp đồng CLI**:
  - `sync-fbf` (`ass_tools.py:1438, 1628-1635, 1313-1389`) **bỏ qua `--force`** và thiếu guard chống ghi đè; `ass2ttf` (`1452, 1645-1647`) cũng bỏ qua `--force`.
  - `ass_tools.py:1421` khai báo `--check-vietnamese` nhưng là no-op (không có tác dụng).
  - `sync_fbf_document` (`ass_tools.py:1339`) giả định cứng 10 trường `Format:` (`body.split(",", 9)`).
  - **Lệch chuẩn `--allowed-fields` qua MCP**: `ass_studio_mcp.py:264` truyền chuỗi nối bằng dấu phẩy cho `studio_pipeline.py qc`, còn dòng `319` lại truyền các token `nargs='+'` cho `ass_tools.py compare`.
  - `ass_optimize.py:1375` in thẳng `ERROR: ...` thay vì gọi `agent_io.emit_error(...)`.
- **Phình to lớp MCP (`ass_studio_mcp.py`)**: Dòng `183` spawn subprocess mới cho mỗi lời gọi tool; lặp lại chữ ký tham số giữa `dispatch_*` (`220-907`) và `@mcp2.tool` (`919-1132`); tồn tại alias kép `playres`/`play_res` (`492-493, 1020-1021`).

### Heuristic cứng & rủi ro chi phí/token
- `scan_layout_overflow.py`: mặc định `style_prefix='Dial'` (`234`), bỏ qua dòng có `\pos(` (`252-253`), tạo/giải phóng ASS track cho từng dòng ở mốc cứng `t=2000ms` (`107-138`), fallback cứng font `b'Arial'` (`105`).
- `ass_optimize.py`: ngưỡng cứng `SHARP_BLUR_MIN=1.5`, `GUARDED_MAX_THRESH_PX=0.10`, `MONOTONIC_MIN_FRAMES=4`, `MONOTONIC_COS_MIN=0.80` (`53-56`), và dò hạt nhiễu theo substring `GRAIN_NAME_RE` (`32, 383`).
- `ass_organize.py`: cứng tên actor `fold-strip`/`fold-shadow` (`597-603`) và ngưỡng thời lượng `0 < dur_ms <= 60` (`618`); trong khi `ass_tools.py:664` lại dùng `<= 50` ms cho `fbf_restart_tag`.
- **Rò rỉ token**: `studio_pipeline.py:961, 991, 1012` in JSON có thụt lề kèm cây `*_full` nếu không bật `--compact`. Không có cờ `--only-suspects` / `--max-items` trong `agent_io.py`, `studio_pipeline.py`, `ass_tools.py`, `scan_layout_overflow.py`, `ass_optimize.py`. `agent_io.py:105-108` cắt cụt âm thầm mảng con (`depth > 0`, `max_items=12`) mà thiếu metadata tổng số phần tử. `ass_studio_mcp.py:200-201, 214` chuyển tiếp nguyên văn `stdout`/`stderr` không giới hạn khi CLI lỗi. `audit_series` (`ass_tools.py:1244-1294`) đổ toàn bộ `actor_inventory` và styles cho mỗi điểm lệch.

*Giới hạn kiểm toán tầng 1*: Chưa mở chi tiết `{dialogue-auditor,perceptual-critic}.md` trong `agents/{roles,claude,opencode}/`.

---

## 3. Tầng 2 — Fonts & Việt Hóa Phông Chữ (12,151 LOC)

| File | LOC | Vai trò chính |
|---|---:|---|
| `scripts/font_vi_patch.py` | 4,158 | Recipe/profiles, SFNT/contour, donor search, engine M7, ASS patch, CLI |
| `scripts/font_db.py` | 3,874 | SQLite/FTS index, morphology, FontDNA-V2 ONNX, CC enrich, libass render, CLI |
| `scripts/font_vi_qa.py` | 969 | Tương thích Windows/GDI/Word, hinting/LSB/license, QA dấu tiếng Việt |
| `scripts/font_vi_geometry.py` | 870 | Flatten contour, stroke median, cubic refit, horn autokern, slant |
| `scripts/typesetting_fonts.py` | 783 | HTTP client `fonts.typesetting.cc` + đối chiếu SQLite cục bộ |
| `scripts/cel_font.py` | 545 | Biến dạng cel-boil thủ tục cho font |
| `scripts/font_pack.py` | 508 | Subsetting font theo ASS & biên dịch ASS2TTF |
| `scripts/font_vi_ff_ops.py` | 444 | Worker subprocess FontForge (offset/weld/hollow/SVG import) |

### Điểm mạnh cần giữ nguyên
- **Tách vệ tinh sạch**: `font_vi_geometry.py`, `font_vi_qa.py`, `font_vi_ff_ops.py` cô lập rõ toán hình học, QA và IPC FontForge (`font_vi_qa.py:958-969` chủ động từ chối chạy CLI độc lập).
- **Nạp model theo manifest & SHA-256**: `models/fontdna-v2/manifest.json:1-15` + `font_db.py:1558-1686` ghim SHA-256 (`5f1feeb...`), chỉ tự tải khi bật `ASS_STUDIO_AUTO_DOWNLOAD_MODELS` (`1638`), ghi nguyên tử qua `.part.<pid>` + `os.replace` (`1651-1676`).
- **Render libass cô lập**: `font_db.py:2496-2618` dùng `dfp=0` (`ASS_FONTPROVIDER_NONE`, `2554`) chặn rơi về font hệ thống khi kiểm chứng.
- **Vòng lặp recipe tất định & Gates 1–4**: `font_vi_patch.py:351-382` định nghĩa schema `ass-studio.vi-patch-recipe.v1`, tách `profile_overrides` khỏi `global.*` cũ (`443-470`), kiểm chứng win-metric lock, baseline pixel diff, fake cmap, topology và `\bord4` (`3432-3585`).

### Phình to monolith & ranh giới tách module rõ ràng
- **`scripts/font_db.py` (3,874 LOC)** đang trộn 5 miền:
  1. `L34-1101` → `font_anatomy.py` (SFNT, fake-cmap, raster morphology, phân loại kiểu dáng)
  2. `L1104-1552, L2238-2361` → `font_index.py` (SQLite schema/FTS/upsert/stats & `cmd_index`)
  3. `L1555-1992` → `font_dna.py` (FontDNA-V2 manifest, ONNX session, specimen I/O)
  4. `L1995-2235` → `cmd_enrich_cc` (chồng lấn trách nhiệm với `typesetting_fonts.py`)
  5. `L2482-2710` → `font_render.py` (libass/PIL specimen & contact-sheet)
- **`scripts/font_vi_patch.py` (4,158 LOC)** đang trộn 5 miền:
  1. `L182-473` → `font_vi_profiles.py` (`PROFILES` / `resolve_profile_params`)
  2. `L568-855` → tái sử dụng `font_vi_geometry.py` thay vì giữ contour/winding/raster/FF IPC nội bộ
  3. `L862-1765` → `font_vi_marks.py` (tìm donor, trích dấu gốc, dấu tham số/pixel, `_measure_metrics_m7` 336 LOC, `analyze_font_profile`)
  4. `L1768-3313` → pipeline theo stage (`run_localization_m7` dài **709 LOC** trong một hàm duy nhất, `L2605-3313`, kèm `_finalize_patched_font` `L2408-2602`)
  5. `L3323-4154` → vá ASS, `run_verify`, CLI

### Bug bảo mật, trùng lặp & nuốt lỗi âm thầm
- **Hardcode mật khẩu & domain**: `typesetting_fonts.py:32` nhúng `DEFAULT_PASSWORD = "SansSerifSloth"` và hardcode `https://fonts.typesetting.cc` (`115, 156, 172, 442`).
- **Bug ctypes nghiêm trọng (rủi ro cắt cụt con trỏ 64-bit)**: `font_vi_patch.py:3515-3556` copy inline khối render `libass` ctypes từ `font_db.py:2496-2618` nhưng **bỏ mất `argtypes`** và **thiếu guard kiểm tra `find_library("ass") is None`**.
- **Trùng lặp lớn giữa 4 file font**:
  - `resolve_db_path` và heuristic bold/italic (`bold/heavy/black/demi/semibold`): lặp giữa `font_db.py:34-39, 121-128, 2557-2558`, `font_vi_patch.py:3536-3537`, `typesetting_fonts.py:33-99`.
  - Contour flatten / winding / resample: `_flatten_glyph_contours` (`font_vi_geometry.py:48-111`), `_flatten_rings` (`font_vi_qa.py:61-127`), `_make_polyline_pen` (`cel_font.py:50-111`); `signed_area` (`font_vi_patch.py:687-696` vs `font_vi_geometry.py:36-45`); `_resample_ring` (`font_vi_geometry.py:114-143`) vs `_resample_closed_contour` (`cel_font.py:122-151`).
  - `_load_agent_io()` lặp lại 5 lần: `font_db.py:3675-3725`, `font_vi_patch.py:3963-4022`, `typesetting_fonts.py:457-507`, `font_pack.py:399-455`, `cel_font.py:444-487`.
- **Ngưỡng profile & fallback cứng**: `font_vi_patch.py:1680-1738` (`slant >= 11.0`, `hv >= 2.2`, `wr < 0.68`, `adv_o_cap < 0.66`, `stk >= 0.16`, `headroom_r < 0.12`), `cmd_plan` (`3665-3669`, `rough >= 1.20`, `speck >= 2.5`, `sratio <= 0.08`). `font_db.py:1573-1582` fallback manifest `"urls": [], "sha256": None` nếu thiếu JSON; giả định cứng `~/.local/share/ass-studio/` (`34-39, 1691-1695`).
- **Nuốt lỗi `except Exception: pass/continue` âm thầm**: **26 điểm** (`font_db.py`: 10, `font_vi_patch.py`: 8 gồm `cmd_plan` `3648, 3709` và `run_verify` `3478`, `font_vi_ff_ops.py`: 3, `font_pack.py`: 2, `cel_font.py`: 2, `typesetting_fonts.py`: 1).

### Vấn đề chi phí/token & Agent-First
- **In JSON thụt lề mặc định**: `json.dumps(..., indent=2)` trực tiếp tại `typesetting_fonts.py` (13 chỗ), `font_vi_patch.py` (9), `font_db.py` (5), `cel_font.py` (1).
- **Outliers chưa xếp hạng & bị cắt cụt**: `font_vi_qa.py:883-953` gom `outliers` theo thứ tự chèn (`y`, `dx`, `sdx`/`sdy`) rồi cắt `outliers[:32]` (`952`) — không có điểm mức độ nghiêm trọng, không có `suspect_items` ranking, không gợi ý khóa `--set` để sửa.
- **Vòng lặp `cmd_tweak` thiếu validation**: `font_vi_patch.py:3765-3819` nhận chuỗi `--set` tự do; `_apply_set_kv` (`408-414`) âm thầm tạo nested dict bất kỳ nếu gõ sai key và in lại toàn bộ `profile_params` + `rebuild` + `verify` sau mỗi vòng lặp.

---

## 4. Tầng 3 — OCR, Căn Chỉnh EN–VI, Kho Phụ Đề & Karaoke/KFX

Các file kiểm toán: `scripts/ocr_worker.py` (2,155 LOC), `scripts/alignment/{sub_align,ass_parser,mapping,text_utils}.py`, `scripts/typesetting_subs.py`, `scripts/typesetting_subs_mcp.py`, `scripts/kfx_inspect.py`.

### Điểm mạnh cần giữ nguyên
- **Kiểm soát nguồn gốc & chống dữ liệu cũ (`ocr_worker.py:53-70, 586-627, 1304-1324`)**: Nhận diện nguồn nhẹ bằng `{path, size, mtime_ns}`, ghi nguyên tử (`365-396`) và mã thoát ngữ nghĩa (`64–77`, `45-50`).
- **Gemini OCR pool & checkpoint (`ocr_worker.py:681-697, 758-780, 893-919`)**: Xác thực capability theo key, xoay vòng round-robin và tạm ngưng cặp `(key, model)` khi gặp HTTP `429`, lưu checkpoint theo batch để tiếp tục mượt mà.
- **Kiểm chứng alignment schema v4 (`alignment/mapping.py:12-125`, `sub_align.py:491-536`)**: Ràng buộc cơ học ranh giới từ theo character offset, không chồng lấn quyền sở hữu, suy dẫn cờ `split`/`merge`/`missing`, xuất staging có UTF-8 BOM + kiểm tra số lượng event/field.
- **Kiểm toán KFX trung thực (`kfx_inspect.py:14, 70-165`)**: Tái sử dụng `ass_tools.Document`, chỉ đọc, công bố rõ `lua_not_executed` và giới hạn phân tích từ vựng.
- **Chịu lỗi mạng (`typesetting_subs.py:93-110, 137-144, 178-184`)**: Retry khi `IncompleteRead`/ngắt kết nối kèm backoff, tự đăng nhập lại khi `302`/`401`.

### Bug bảo mật & code trùng lặp
- **Hardcode mật khẩu kho phụ đề**: `typesetting_subs.py:24, 273` chứa `DEFAULT_PASSWORD = "SlothStationAlpha"` (cũng lặp lại trong `typesetting_subs_mcp.py:5`), lưu không mã hóa tại `~/.config/ass-studio/typesetting_subs.json` (`23, 63-70`). Kiểm tra lỗi đăng nhập bằng chuỗi HTML cứng `"Wrong password"` (`119`). Docstring ghi `/api/scripts/{fid}` (`5, 172`) nhưng code gọi `/api/scripts/{fid}/download` (`174`).
- **3 bản ASS/timestamp parser độc lập**: `ass_tools.py:73-78, 123` bị lặp bởi `alignment/ass_parser.py:22-45, 106-199` và `ocr_worker.py:175-218, 220-284`. Chỉ duy nhất `kfx_inspect.py:14` tái sử dụng `ass_tools.Document`.
- **5 bản fallback `agent_io`**: `ocr_worker.py:1643-1665`, `alignment/sub_align.py:570-620`, `typesetting_subs.py:208-263`, `kfx_inspect.py:172-215`, `ass_studio_mcp.py:22-63`.
- **Trùng lặp nội bộ & MCP tách rời**:
  - `ocr_worker.py:1100-1148` vs `1151-1207` lặp lại gần như toàn bộ logic xuất ASS.
  - `sub_align.py:341-351` (`_atomic_json`) lặp lại `ocr_worker.py:365-380` (`_atomic_json_dump`).
  - `typesetting_subs_mcp.py:17-92` chạy server `FastMCP("typesetting-subs")` riêng biệt thay vì hợp nhất vào `ass_studio_mcp.py`, lặp lại xử lý lỗi và trả JSON `indent=2` dài dòng (`35-38, 52, 70`).

### Heuristic cứng & rủi ro chi phí/token
- **`ocr_worker.py`**: Tỷ lệ crop cứng `0.24`/`0.74`/`0.02` và `scale=560:-2` (`331-340`); `batch-extract` khóa `crop_mode="bottom"` (`1828, 1849`); `max(stat.stddev) < 1.0` (`399-402`) nhạy với nhiễu letterbox/fade; `parse_sub_file` giả định 10 trường (`249-250`); `_parse_flag_values` tự viết (`1266-1281`) vỡ với `--flag=val` hoặc số âm; strip regex cứng `r"^\[(?:NEED_FIX:)?[A-Z_]+\]\s*"` (`262`).
- **`alignment/`**: `detect_global_time_offset` chỉ lấy mẫu `60` cue đầu (`ass_parser.py:261, 271-272`) — dễ trượt nếu có cold-open/OP lệch thời gian; tỷ lệ độ dài cứng `0.3–3.0` (`280, 302`) và phần dư `1.25s` (`302`); `is_dialogue_style` dựa trên blocklist tiếng Anh cố định (`95-98`); `temporal_vi_candidates` cứng `overlap > 0.3 or iou > 0.15 or abs(start) <= 5.0` (`sub_align.py:48-57`); regex `extract_ep_num` (`79-92`) và `series_signature` (`94-98`) giòn.
- **`kfx_inspect.py`**: Tập token phương ngữ (`19-24`) dễ báo dương tính giả trên từ khóa dùng chung (`131-133`); `implicit_source_candidate` chỉ kiểm tra `Effect` trống + `\k`/`\kt` (`65-66`).
- **Thiếu Suspect-First & delta patch**:
  - `ocr_worker.py pr-view` chỉ phân trang `--start`/`--count` (`1967-1995`), chưa lọc được `REVIEW_REQUIRED`, `UNSAFE_OVERLAP`, `PRE_EMPTY_UNIFORM`, `MISSING`.
  - `sub_align.py review` chỉ cắt `--start-en`/`--count` (`297-339`); `compile-map` bắt buộc nạp lại cả JSONL toàn tập (`441-445`), chưa có patch delta theo `en_id`.
  - `kfx_inspect.py:152-158` đổ toàn bộ danh sách karaoke clock/dialect hits, thiếu `--only-warnings`/`--limit`.
  - Cả 3 định dạng cảnh báo (`review_report.json`, string phẳng trong `mapping.py:128-153`, dict phẳng trong `kfx_inspect.py:113-141`) không tương thích và không xếp hạng.

---

## 5. Tầng 4 — Motion Tracking, Geometry, Surface Warp, Object Clip, Visual Evidence & Media (18 file / 25,780 LOC)

### Điểm mạnh cần giữ nguyên
- **Quality gate thuần Python**: `evaluate_surface_quality_gate` (`surface_warp_diagnose.py:59-290`) và `evaluate_subject_quality_gate` (`object_clip_perception.py:1165-1283`) tách logic chấm PASS/WARN/FAIL và gợi ý sửa khỏi phụ thuộc CV/ONNX nặng.
- **Hợp đồng tọa độ & nguồn gốc tường minh**: `motion_track.py:996-1020` (`ass-studio.motion.v1`) khai báo rõ `roi_requested` vs `roi`, `coordinate_space`, `unmeasured_frame_intervals`, `limits`; `surface_warp.py:2945-2960` (`ass-studio.surface-project.v1`) có `quality_gate`, `chunked_frame_count`, `budget_exceeded`.
- **Caching ONNX & cascade an toàn**: `motion_track.py:223-249` lazy-import `onnxruntime` và cache session theo `(resolved_path, mtime_ns)`. `surface_warp_ribbon.py:1424-1497` cascade sạch `external -> bright-cloth -> ink-band -> source-text`.
- **Ngân sách sheet Tier-1**: `_save_all_unique_sheets` (`visual_evidence.py:1621-1704`) giới hạn sub-tile mặc định `320px` (`max_panels_per_sheet=16`) và phân trang thay vì xuất ảnh khổng lồ.

### Heuristic đặc thù trường hợp & giả định giòn
- **`scripts/surface_warp_ribbon.py` (nặng giả định vải/khăn sáng màu anime)**:
  - `_extract_bright_cloth_mask` (`115-192`): cứng `lum_min=200.0`, `sat_max=16.0`, open `3x3`, close `7x7`, phạt chạm viền `0.35`/`0.75`. `_expand_cloth_mask_for_paint` (`195-245`): collar elip `71x71`, `soft_lum=max(155, lum_min-30)`, trần diện tích `1.55x`.
  - `_apply_sparkle_bridge_guard` (`629-673`): viết riêng để chặn cầu lấp lánh nối vải vào nền trời (`k_adapt=min(19, round(0.12*max_d))`, erosion `0.35*max_d`, fallback `0.25*orig_sum`).
  - `_extract_ribbon_medial` (`676-780`): `max_skel_dim=240`, kernel close cố định `(5, 9, 15, 21)`, luật tỉa nhánh góc cứng `>52°`.
  - `_make_crease_preserving_paint_over` (`1020-1126`): cứng `cloth_bg = (lum >= 185) & (sat <= 14)`, nhánh mực màu `lum < 105 & sat < 120`, dải nếp nhăn `185..243`, màu fallback `[252, 251, 253]` (`1096-1104`).
  - `run_auto_ribbon` (`1263-1266, 1443-1447`): ghi đè mặc định `lum_min=205, sat_max=12`, lọc `0.03 <= fill_ratio <= 0.80` và `border_touch_ratio < 0.45`.
- **`scripts/object_clip_perception.py`**:
  - `detect_anime_parts_onnx` (`430-436, 463-485`): nhận diện layout YOLO bằng ngưỡng cứng (`rows <= 128 and cols >= 256`, `cols == 6 and col4_max <= 1.05`), cố định `CPUExecutionProvider`, **không cache ONNX session** (khác `motion_track.py:223-249`).
  - `evaluate_depth_order_gate` (`1060-1114`): `depth_margin=0.03` cứng; nhánh fallback theo flow (`rel_motion > 1.2`, `mag_b > 2.5 and mag_s < 0.35*mag_b`) trả về `is_foreground=True` khi chuyển động mơ hồ.
- **`scripts/motion_track.py`**: `_try_onnx_reanchor` (`297-304`) cứng biên ROI `24px`; `track_sequence` (`909-917`) cứng `overlap < 0.25`, kiểm tra đứng yên (`raw_mae < 0.25`, `disp < 0.05`) và chỉ so `warped_mae >= raw_mae` theo cường độ sáng.

### Phình to monolith, circular shims & trùng lặp chéo
- **Quy mô phình to**: `surface_warp.py` **4,756 LOC** (riêng `project_surface_sequence` `1936-2992` dài **1,057 LOC**, `adhere_surface_sequence` `3574-4034` dài **461 LOC**), `motion_studio.py` **2,937 LOC** (`main`: 526 LOC), `visual_evidence.py` **2,438 LOC**, `shape_ops.py` **2,328 LOC**, `object_clip.py` **2,214 LOC** (`run_segment`: 462 LOC).
- **Circular shims**: `surface_warp.py:4040-4070` import `surface_warp_mesh`, `surface_warp_ribbon`, `surface_warp_diagnose`, trong khi cả 3 lại import ngược `surface_warp as sw` và bọc lại 15+ hàm private. Chu trình tương tự xảy ra giữa `object_clip.py:413-429` và `object_clip_perception.py:29` / `object_clip_temporal.py:29`.
- **Trùng lặp helper xuyên module**:
  - `parse_roi` (5×), `clamp_roi` (3×), `parse_roi_xywh` (`visual_evidence.py:64`), parse ROI CSV (`craft_bridge.py:860-871`).
  - `_numpy` (8×), `_cv2` (6×), `_cv2_np` (2×), `_imaging` (2×), `_load_agent_io`/`_get_agent_io` (`motion_fit.py:237`, `craft_bridge.py:879`, `shape_ops.py:1986`).
  - Định dạng ASS (`_format_ass_time` 4×, `_format_ass_bgr` 3×, `_format_ass_alpha` 3×, `_fmt_num` 3×) và chuyển đổi OKLab (`motion_studio.py:1191, 1207` vs `depctrl_craft.py:83, 102`).
  - **4 bộ tạo contact-sheet riêng lẻ**: `surface_warp_ribbon.py:1129`, `surface_warp_mesh.py:281`, `object_clip.py:1645`, `visual_evidence.py:419, 1621`.
  - **2 bộ fold shading**: `surface_warp.py:3179` (`generate_fold_shading_fbf`) và `motion_studio.py:2235` (`generate_fold_shading`).

### Chênh lệch áp dụng Hybrid 85/15 & chi phí render/token
- **Đã áp dụng**: `surface_warp.py:1501-1600, 2331-2373, 2910-2944` + `surface_warp_diagnose.py:306-479`.
- **Chưa áp dụng**: `motion_track.py` dùng từ `hybrid` cho PyrLK+ECC (`17, 735, 820-884`) nhưng có **0** hook `suspect_frames`/`override_frames`/`quality_gate`. `object_clip.py` có `evaluate_subject_quality_gate` nhưng **0** `suspect_frames`/`zoom_audit_cmd`. `motion_studio.py` có **0** `suspect_frames`/`quality_gate`.
- **Áp lực vision token & render lặp**: `visual_evidence.py:1638-1642` cho phép tới `48` panel, `tile_width=960`, `zoom=8`; `motion_track.py:947-1020` in dict từng frame kèm đường dẫn tuyệt đối và ma trận 3×3; `craft_bridge.py:875` in `json.dumps(diff_report, indent=2)` không điều kiện và dòng `839-855` gọi `libass_render.py` qua subprocess (`--force`) thay vì tái sử dụng `Renderer` in-process; `object_clip.py:1699-1708` tự đọc và resize lại frame gốc ngoài `visual_evidence`.

*Giới hạn kiểm toán tầng 4*: `bezier_fit.py`, `video_frames.py`, `shot_detect.py`, `libass_render.py` và thân giữa `surface_warp.py` (`2031-2894`, `3574-4034`) được kiểm tra qua AST, đồ thị import và symbol sizing thay vì đọc từng dòng.

---

## 6. Tầng 5 — Docs, Token Footprint, Colab Offload, Tests & Evals

### Điểm mạnh cần giữ nguyên
- **Tier-0 gọn sạch**: `SKILL.md` (57 dòng / 9,272 B / ~2.3k token) và `AGENTS.md` (25 dòng / 1,662 B / ~415 token).
- **Cổng hygiene mạnh**: `tests/test_skill_hygiene.py` (717 LOC) kiểm ngân sách dung lượng (`60`), cấm đường dẫn cá nhân (`68`), cấm link hỏng (`109`), đối chiếu cờ CLI trong tài liệu với code thật (`132`), kiểm fallback độc lập (`624`) và đóng gói `sync_skill.sh` (`561`).
- **Bộ eval khả thi & Colab có bảo vệ SSRF**: `evals/run_evals.py` (9 case tất định); `colab_bridge.py` mặc định `--mode ephemeral` + `--gpu T4` (`231-232, 265-290`), dọn session trong `finally:` (`361-364`); `colab_vector_worker.py:46-80` chặn IP metadata cloud và kiểm redirect.
- **Độ phủ file test rộng**: 29 file test (17,545 LOC); **48/50** script dưới `scripts/` có mặt trong `tests/`.

### Phình to ngữ cảnh `references/` & mâu thuẫn tài liệu–mã nguồn
- **41 file `.md`, 3,876 dòng, 483,063 B (~120.8k token)**; 6 file nặng nhất: `cli-reference.md` (24,947 B), `dialogue-localization.md` (23,306 B), `non-rigid-surface-warp.md` (23,245 B), `ocr-workflow.md` (20,187 B), `render-performance.md` (19,479 B), `sign-fx-recipes.md` (19,209 B).
- **37/41 file thiếu Quick-Start header** trong 35 dòng đầu (chỉ 4 file có: `cli-reference.md`, `vi-font-refinement.md`, `fbf-object-clip.md`, `non-rigid-surface-warp.md`).
- **Trùng lặp nội dung (6-gram shingles ≥ 25)**: `cli-reference.md` trùng mạnh với `font-selection.md` (149), `non-rigid-surface-warp.md` (85), `vi-font-refinement.md` (59), `fbf-object-clip.md` (26); `font-reconstruction.md` ↔ `font-selection.md` (34); `agent-motion-architecture.md` ↔ `geometry-animation.md` (30).
- **Mâu thuẫn giữa doc và code**:
  - `models/fontdna-v2/manifest.json:13` + `.gitignore:29` nói loại trừ `.onnx`, nhưng `git ls-files -s models/` vẫn trả `100755 ... models/fontdna-v2/glyphdna.onnx` (**34,233,936 B**).
  - `references/typeset-motion/colab-gpu-offload.md:18-27` bỏ sót worker `curved-text` đã đăng ký ở `colab_bridge.py:82`.
  - `SKILL.md:22` & `cli-reference.md:7` ghi `28 entry-point` / `28/28`, trong khi `scripts/` có 50 module `.py` và không có test khóa con số `28`.
  - `README.md:22` liệt kê deps tùy chọn (`uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`) nhưng `requirements.txt:1-18` không hề ghi chú.

### Dấu vết đặc thù trường hợp, tài liệu lỗi thời & Colab hygiene
- Tên anime cụ thể còn sót: `Kaguya` / `Chou Kaguya-hime` (`aid: 19701`) trong `references/core/cli-reference.md:261` và `tests/test_typesetting_subs.py:45-66`.
- Tham chiếu skill cũ đã tách/xóa: `~/.config/hardsub-ocr/api_keys` (`ocr-workflow.md:28`), `hardsub-ocr/scripts/extract_tiles.py` và `softsub-align/scripts/test_sub_align.py` (`archive/integration-sources.md:3, 13-17`).
- Tên script chưa tồn tại: `generator.py` (`core/scene-contract.md:32`), `generate_op_fx.py` (`archive/worked-cases.md:9`).
- **Colab boilerplate & coupling**:
  - `_AgentIOFallback` lặp lại trong `colab_bridge.py:27-65` và 5 `colab_workers/*.py`.
  - `ASS_WORKER_ARGS` JSON parse lặp 7 lần (thiếu `try/except JSONDecodeError` ở 5 worker con).
  - Đường dẫn Drive cứng `/content/drive/MyDrive/ass_studio_cache/models` lặp 5 lần (`colab_bridge.py:68`, `audio_align_worker.py:112, 258`, `mesh_track_roto_worker.py:929, 1267`, `ocr_sr_sign_scan_worker.py:176, 453`, `surface_depth_worker.py:105`) + 1 lần trong doc.
  - `sibling_deps` quản lý tay trong `colab_bridge.py:72-89`; các worker `audio`/`mesh-track`/`depth-surface`/`ocr-sr`/`sign-scan`/`curved-text` khai `[]` và lệ thuộc hoàn toàn vào inline fallback.
- **Lỗ hổng test & eval**: `scripts/font_vi_ff_ops.py` và `scripts/typesetting_subs_mcp.py` không có bất kỳ tham chiếu nào trong `tests/`. `evals/run_evals.py` thiếu eval case cho `ocr_worker.py`, `alignment/sub_align.py`, `kfx_inspect.py`, `font_vi_patch.py` và `ass_organize.py`.

---

## 7. Lộ Trình Tái Cấu Trúc Tổng Thể (4 Đợt Ưu Tiên)

### Đợt P0 — Vá Bảo Mật, Bug Thực Tế, Git Hygiene & Cắt Chu Trình Import
1. **Gỡ bỏ theo dõi Git `models/fontdna-v2/glyphdna.onnx`** (`git rm --cached`), bỏ bit `+x`, thêm test chặn commit `*.onnx > 1 MB` trong `tests/test_skill_hygiene.py`.
2. **Xóa 2 mật khẩu plaintext hardcode**: `typesetting_subs.py:24` (`SlothStationAlpha`) và `typesetting_fonts.py:32` (`SansSerifSloth`), bắt buộc nạp qua env/config; sửa docstring endpoint `typesetting_subs.py:5, 172`.
3. **Vá bug ctypes & cờ CLI**: Thay khối `libass` inline ở `font_vi_patch.py:3515-3556` bằng helper chung trong `font_db.py` (có `argtypes` và `None` guard); sửa `--force` bị bỏ qua ở `sync-fbf`/`ass2ttf`, xóa hoặc hiện thực `--check-vietnamese` (`ass_tools.py:1421`), thống nhất định dạng `--allowed-fields` trong `ass_studio_mcp.py:264, 319`, dùng `agent_io.emit_error` tại `ass_optimize.py:1375`.
4. **Rút trích `scripts/_common.py` để xóa copy-paste & circular shims**: Gom `load_agent_io` (xóa 17+ bản `_AgentIOFallback`), `_numpy`/`_cv2`/`_imaging`, `parse_roi`/`clamp_roi`, `atomic_json_dump`, `file_identity`, format ASS time/color/alpha, OKLab, `libass` discovery. Cắt vòng import ngược trong `surface_warp_*.py` và `object_clip_*.py`.

### Đợt P1 — Thống Nhất Nền Tảng Agent-First & Hybrid 85/15 Toàn Repo
1. **Thống nhất ASS parser**: Đưa `ocr_worker.py`, `alignment/ass_parser.py` và `scan_layout_overflow.py` về dùng chung `ass_tools.Document` (có bảo vệ `[Fonts]`/`[Graphics]` và `Format:` tùy biến).
2. **Chuẩn hóa schema `suspect_items` + delta patch xuyên suốt 5 tầng**:
   - Schema chung: `{id/frame/cue_id, severity, code, score, evidence, suggested_action}`.
   - Triển khai `--only-suspects` / patch delta cho: `motion_track.py`, `motion_studio.py`, `object_clip.py`, `ocr_worker.py pr-view`, `alignment/sub_align.py review`/`compile-map`, `kfx_inspect.py`, `font_vi_qa.py` (xếp hạng `outliers` kèm gợi ý `--set` + validate key trong `_apply_set_kv`), `studio_pipeline.py`, `ass_tools.py audit_series`.
3. **Sửa rò rỉ token & render lặp**:
   - Thêm metadata `*_total` / `*_truncated` cho truncation ở `agent_io.py:105-108`.
   - Buộc tôn trọng `--compact` tại mọi `json.dumps(..., indent=2)` (`font_db`, `font_vi_patch`, `typesetting_fonts`, `cel_font`, `craft_bridge`, `motion_track`, `studio_pipeline`).
   - Giới hạn độ dài `stdout`/`stderr` trong `ass_studio_mcp.py:200-201, 214`; hợp nhất `typesetting_subs_mcp.py` vào `ass_studio_mcp.py`.
   - Gom 4 contact-sheet generator về `visual_evidence.py`; để `craft_bridge.py:839` gọi `libass_render.Renderer` trực tiếp thay vì subprocess.
4. **Tối ưu tài liệu & đóng gói `requirements`**:
   - Bổ sung khối Quick-Start ≤ 10 dòng cho top 10 file `references/` nặng nhất; cắt các khối CLI lặp lại bằng con trỏ về `--schema --compact` / `cli-reference.md`; thêm `curved-text` vào `colab-gpu-offload.md`.
   - Bổ sung nhóm `# Optional:` trong `requirements.txt` (hoặc `requirements-optional.txt`) khớp `README.md:22`.

### Đợt P2 — Tách Monolith & Đưa Heuristic Về Preset Cấu Hình
1. **Tách `surface_warp.py` (4,756 LOC)**: Rút `surface_warp_core.py` (MLS/Delaunay/spline), `surface_warp_shading.py` (gộp `fold_shading` với `motion_studio.py`), và tách `project_surface_sequence` (1,057 LOC) theo strategy từng bề mặt.
2. **Tách `font_vi_patch.py` (4,158 LOC) & `font_db.py` (3,874 LOC)**: Rút `font_vi_profiles.py`, `font_vi_marks.py`, chia `run_localization_m7` (709 LOC) theo stage; rút `font_anatomy.py`, `font_index.py`, `font_dna.py`, `font_render.py`; tách `font_outline_utils.py` dùng chung với `font_vi_qa.py` và `cel_font.py`. Thay 26 điểm `except Exception: pass` bằng structured warning.
3. **Preset hóa heuristic cứng**: Đưa ngưỡng `surface_warp_ribbon.py` (cloth/sparkle/crease) vào named preset; thêm ONNX session cache cho `object_clip_perception.py:463`; mở `--crop-mode`/`--crop-box` cho `ocr_worker.py batch-extract` và thay `_parse_flag_values` bằng `argparse`; lấy mẫu offset đầu/giữa/cuối trong `detect_global_time_offset`; gộp 2 nhánh xuất ASS trong `ocr_worker.py`.

### Đợt P3 — Colab Hygiene, Khử Dấu Vết Case Cũ & Đóng Lỗ Hổng Eval
1. Guard `json.loads(os.environ["ASS_WORKER_ARGS"])` ở 5 `colab_workers/*.py`, rút `ASS_STUDIO_COLAB_CACHE` thành 1 hằng chung, thêm test kiểm tự động `sibling_deps` khớp import thực tế.
2. Dọn tham chiếu cũ (`hardsub-ocr`, `softsub-align`, `generator.py`, `generate_op_fx.py`, `Kaguya` trong `cli-reference.md:261`).
3. Thêm unit test cho `typesetting_subs_mcp.py`, contract/mock test cho `font_vi_ff_ops.py`, và bổ sung eval case cho `ocr_worker.py`, `alignment/sub_align.py`, `kfx_inspect.py`, `font_vi_patch.py`, `ass_organize.py`.
