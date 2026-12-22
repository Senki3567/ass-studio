# Sổ tay Lệnh CLI (`ass-studio`) — Kiến Trúc 4 Lớp Agent-First

## Quick-Start (Đọc 40 dòng đầu — Đừng đọc trọn file chỉ để tra 1 cờ)

> **Quy tắc tiết kiệm token**: Cần cờ chi tiết của bất kỳ script nào → chạy `python3 scripts/<tool>.py [<subcmd>] --schema --compact` (trả JSON Schema `ass-studio.cli-schema.v1` + ví dụ tối thiểu, ~150 token thay vì nạp 5.000+ token).

| Tác vụ phổ biến | Lệnh copy-paste tối thiểu (28/28 entry-point đều hỗ trợ `--schema`, `--compact`, `--force`) |
|---|---|
| **QC 1 tập / đa tập** | `python3 scripts/studio_pipeline.py qc ep.ass --font-dir Fonts/ --out-dir qc/ --compact` |
| **Cổng bàn giao 1-lệnh** | `python3 scripts/studio_pipeline.py deliver-gate sign.ass --mode auto --output-profile candidate-file --strict --compact` (hoặc `--output-profile paste-snippet --paste-out paste.txt`) |
| **Đo sign 1-lệnh trước khi làm** | `python3 scripts/studio_pipeline.py sign-probe --video v.mkv --frames 100 120 140 --roi x,y,w,h --out-dir probe/ --compact` |
| **Visual QA (render + 2×)** | `python3 scripts/studio_pipeline.py visual-qa ep.ass --video v.mkv --frames 120 145 --out-dir vqa/ --compact` |
| **Đo tọa độ & màu ASS / mpv** | `python3 scripts/visual_evidence.py ruler-crop f.png --roi x,y,w,h --zoom 3 --points "x1,y1" --output r.png --force --compact` · `python3 scripts/visual_evidence.py mpv-probe ep.ass --video v.mkv --times 12.5 --roi x,y,w,h --compact` |
| **Kiểm Style độc lập & FBF/Fold** | `python3 scripts/ass_tools.py style-torture sign.ass --verify-render --strict --compact` · `python3 scripts/ass_tools.py fbf-audit sign.ass --fps 23.976 --strict --compact` |
| **Burn QA Tầng 1 → Tầng 2** | `python3 scripts/visual_evidence.py preview-burn ep.ass --video v.mkv --roi x,y,w,h --all-unique-sheet qa.png --force --compact` (sau đó zoom 2× chỉ `suspect_frames`: `--audit-frames 57,102 --zoom 2 --crop-out zoom2x.png`) |
| **Uốn cong Hybrid 85/15** | `surface_warp.py auto-ribbon --export-spline prop.json --select-keyframes` → `surface_warp.py spline-fbf spec.json --output-ass cand.ass --compact` → vá 2–5 frame bằng `--override-frames delta.json` |
| **Che khuất FBF (`\iclip`)** | `object_clip.py discover` → `object_clip.py segment --backend auto|onnx|color` → `object_clip.py apply --mode iclip` |
| **So khớp & Việt hóa font** | `font_db.py match-font orig.ttf --text "Câu đích"` · `font_vi_patch.py patch base.ttf --out patched.ttf` |
| **Sửa `.ass` khóa hash** | `ass_tools.py inspect ep.ass --compact` → `ass_tools.py patch ...` → `ass_tools.py compare orig.ass cand.ass --compact` |

> **Chuẩn tọa độ & thời gian**: `--roi x,y,w,h`, `--points "x1,y1;x2,y2"`, `--play-res WxH`, chỉ số frame `0-based` / PTS đồng nhất (`frame_0001.png..N` tự rebase về `0..N-1` khi thiếu `frames.json`).

---

## Bản Đồ Phân Tầng 4 Lớp (Entry-Point vs Module Nội Bộ)

| Lớp | Vai trò đối với Agent | Script Entry-Point chính |
|---|---|---|
| **Lớp D — Orchestrators & Bridges** | Cổng gọi gọn 1-phát (ưu tiên dùng trước) | `studio_pipeline.py`, `ass_studio_mcp.py`, `colab_bridge.py`, `studio_check.py` |
| **Lớp A — Visual & Measurement Primitives** | Giúp Agent *nhìn, đo tọa độ/màu, burn-in soi 2× / all-unique-sheet* nhanh | `video_frames.py`, `visual_evidence.py`, `shot_detect.py`, `scan_layout_overflow.py`, `libass_render.py` |
| **Lớp B — ASS & Geometry Core Primitives** | Thao tác cấu trúc `.ass` khóa hash & toán học vector thuần | `ass_tools.py`, `ass_organize.py`, `ass_optimize.py`, `shape_ops.py`, `craft_bridge.py` |
| **Lớp C — Batch / FBF Automation Engines** | Chỉ gọi cho phần **lặp nhiều frame** hoặc **lặp nhiều glyph** | `motion_track.py`, `motion_studio.py`, `motion_fit.py`, `surface_warp.py`, `object_clip.py`, `font_db.py`, `typesetting_fonts.py`, `font_vi_patch.py`, `font_pack.py`, `cel_font.py`, `ocr_worker.py`, `alignment/sub_align.py`, `kfx_inspect.py`, `typesetting_subs.py` |

<details>
<summary><strong>Module nội bộ (Agent không cần gọi trực tiếp — chạy thẳng sẽ trả JSON `internal_module` trỏ về entry-point)</strong></summary>

- **Hạ tầng chung & hình học lõi**: `_common.py`, `agent_io.py`, `bezier_fit.py`, `depctrl_craft.py`.
- **Module con của `surface_warp.py`**: `surface_warp_core.py`, `surface_warp_shading.py`, `surface_warp_diagnose.py`, `surface_warp_mesh.py`, `surface_warp_ribbon.py`.
- **Module con của `object_clip.py`**: `object_clip_perception.py`, `object_clip_temporal.py`.
- **Module con của `font_vi_patch.py` & font QA**: `font_render.py`, `font_vi_profiles.py`, `font_outline_utils.py`, `font_vi_geometry.py`, `font_vi_ff_ops.py` (FontForge worker), `font_vi_qa.py`.
- **Module con của `alignment/sub_align.py` & kho sub**: `alignment/ass_parser.py`, `alignment/mapping.py`, `alignment/text_utils.py`, `typesetting_subs_mcp.py`.
- **Colab GPU workers** (chạy gián tiếp qua `colab_bridge.py`, trừ chế độ offline `external_depth_png`): `colab_workers/*`, `colab_embed_worker.py`, `colab_vector_worker.py`.

</details>

---

## Lớp D — Orchestrators & Bridges (Cổng Gọi Gọn Ưu Tiên)

```bash
# 1. Cổng QC 1 tập: lint-tags + timing-qc + font-audit + overflow* + compare*
python3 scripts/studio_pipeline.py qc /path/to/ep.ass \
  --font-dir /path/to/Fonts --cuts-json /path/to/cuts.json \
  --out-dir /path/to/qc_out --compact

# 2. Vòng Render & Visual QA tổng hợp: trích frame (tái dùng cache) -> libass_render -> sheet + scaffold -> guard LayoutRes 3D -> readability-check*
python3 scripts/studio_pipeline.py visual-qa /path/to/ep.ass \
  --video /path/to/video.mkv --frames 120 145 180 \
  --font-dir /path/to/Fonts --ruler-grid 100 --som-marks /path/to/marks.json --roi 100,80,400,200 \
  --strict-3d-headers --out-dir /path/to/vqa_out --compact

# 3. Kiểm toán đa tập (series-audit + qc từng tập)
python3 scripts/studio_pipeline.py series-qc /path/to/ep01.ass /path/to/ep02.ass \
  --font-dir /path/to/Fonts --with-overflow --out-dir /path/to/series_qc --compact

# 4. Tổ chức Actor & Aegisub fold qua pipeline 1-phát
python3 scripts/studio_pipeline.py organize /path/to/ep.ass \
  --output /path/to/ep.organized.ass --nest-subgroups --lint --compact

# 5. MCP 6 Mega-Tool (ass_qc, ass_edit, ass_visual [+ruler_crop/+preview_burn 2x], ass_motion, ass_font, ass_colab)
python3 scripts/ass_studio_mcp.py --list-tools --compact

# 6. Colab GPU offload có kiểm soát quota
python3 scripts/colab_bridge.py status --usage --compact
python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run --compact

# 7. Doctor-on-failure (chỉ chạy khi thiếu công cụ hoặc lệnh báo lỗi)
python3 scripts/studio_check.py --probe --compact
```

---

## Lớp A — Visual & Measurement Primitives (Nhìn, Đo & Soi Burn-in 2×)

```bash
# Trích frame 0-based chính xác + manifest frames.json (tự động tone-map HDR khi --tonemap auto)
python3 scripts/video_frames.py /path/to/video.mkv --frames 0 24 48 --tonemap auto --output /path/to/frames --compact

# [Agent-First] Phóng đại ROI + lưới tọa độ video gốc + lấy mẫu màu ASS &HBBGGRR& để tự viết vector/ASS sạch
python3 scripts/visual_evidence.py ruler-crop /path/to/frames/frame_000000.png \
  --roi 1475,0,175,270 --zoom 3 --points "1610,20;1750,20" --output /path/to/ruler.png --force --compact

# [Cổng nghiệm thu mắt 1-lệnh] Burn libass thật + crop ROI phóng 2× (raw | burned | diff 8x), không cần xuất MP4 nếu chỉ soi PNG
python3 scripts/visual_evidence.py preview-burn /path/to/ep.ass \
  --video /path/to/video.mkv --audit-frames 0,24 --roi 1400,60,260,180 --zoom 2 \
  --crop-out /path/to/qa_2x.png --font-dir /path/to/Fonts --matrix auto --tonemap auto --force --compact

# [Soi 100% frame độc nhất FBF] Tự dedup cadence + crop ROI + ghép 1–3 contact sheet [RAW | BURN]
python3 scripts/visual_evidence.py preview-burn /path/to/ep.ass \
  --video /path/to/video.mkv --all-unique-sheet --range 0 48 --roi 120,80,640,320 \
  --crop-out /path/to/qa_all_unique.png --max-panels-per-sheet 12 --sheet-cols 3 --force --compact

# Xuất video preview MP4 đầy đủ (vẫn hỗ trợ đồng thời --audit-frames/--roi/--zoom/--crop-out)
python3 scripts/visual_evidence.py preview-burn /path/to/ep.ass \
  --video /path/to/video.mkv --out /path/to/preview.mp4 --font-dir /path/to/Fonts --matrix auto --tonemap auto --compact

# Các primitive đo đạc & kiểm chứng thị giác khác
python3 scripts/shot_detect.py detect /path/to/video.mkv --output /path/to/cuts.json --compact
python3 scripts/shot_detect.py sync-alass /path/to/ref.mkv /path/to/in.ass /path/to/out.ass --compact
python3 scripts/libass_render.py /path/to/ep.ass --font-dir /path/to/Fonts --size 1920x1080 --times-ms 1000 2000 --png-dir /path/to/rgba --report /path/to/render.json --summary-stats --fail-on-font-fallback --compact
python3 scripts/visual_evidence.py times /path/to/frames/frames.json --compact
python3 scripts/visual_evidence.py sheet /path/to/frames/frames.json --render-report /path/to/render.json --ruler-grid 100 --som-marks /path/to/marks.json --output /path/to/evidence --compact
python3 scripts/visual_evidence.py compare /path/to/before.png /path/to/after.png --auto-roi --ruler-grid 100 --overlay-bbox 100,80,400,200 --hf-grain --native-crop /path/to/crop.png --output /path/to/diff --compact
python3 scripts/visual_evidence.py readability-check /path/to/overlay.png /path/to/background.png --roi 100,80,400,200 --ring-px 6 --compact
python3 scripts/visual_evidence.py seam-check /path/to/ep.ass --boundaries-ms 12000,15000 --window-ms 1 --size 1920x1080 --report /path/to/seam.json --compact
python3 scripts/visual_evidence.py blur-calib --blurs 0.5,1,2,4,8 --play-res 1920x1080 --size 1920x1080 --target-sigma 1.8 --report /path/to/blur.json --compact
python3 scripts/scan_layout_overflow.py /path/to/ep.ass --font-dir /path/to/Fonts --fallback-font Arial --only-suspects --max-items 20 --json /path/to/overflow.json
```

---

## Lớp B — ASS & Geometry Core Primitives (Cấu Trúc An Toàn & Hình Học Thuần)

```bash
# Kiểm tra, vá khóa hash, so sánh scope, lint, timing, font, sync FBF, subset & ASS2TTF (tất cả đều có --schema)
python3 scripts/ass_tools.py inspect /path/to/ep.ass --compact
python3 scripts/ass_tools.py patch /path/to/ep.ass /path/to/plan.json --output /path/to/candidate.ass --compact
python3 scripts/ass_tools.py compare /path/to/before.ass /path/to/after.ass --allowed-fields Effect --style-fingerprint --compact
python3 scripts/ass_tools.py lint-tags /path/to/ep.ass --max-vel-ratio 2.0 --strict --compact
python3 scripts/ass_tools.py timing-qc /path/to/ep.ass --styles Default,Alt --bleed-scene-cuts /path/to/cuts.json --compact
python3 scripts/ass_tools.py font-audit /path/to/ep.ass --font-dir /path/to/Fonts --compact
python3 scripts/ass_tools.py series-audit /path/to/ep01.ass /path/to/ep02.ass --fail-on-style-conflict --compact
python3 scripts/ass_tools.py sync-fbf /path/to/source.ass --offset-frames 3711 --rounding floor --output /path/to/synced.ass --compact
python3 scripts/ass_tools.py font-subset /path/to/ep.ass --font-dir /path/to/Fonts --out-dir /path/to/subset_fonts --compact
python3 scripts/ass_tools.py ass2ttf --shapes-json /path/to/shapes.json --output /path/to/shapes.ttf --family "SignShapes" --compact

# Tổ chức Actor taxonomy & Aegisub `_aegi_folddata` fold
python3 scripts/ass_organize.py organize /path/to/ep.ass --output /path/to/ep.organized.ass --nest-subgroups --fold-style aegisub --lang vi --preserve-dialogue-actor --compact
python3 scripts/ass_organize.py wrap /path/to/ep.ass --output /path/to/ep.wrapped.ass --group 03_SURFACE --title "Bottle Label" --lines 12:48 --collapsed --compact
python3 scripts/ass_organize.py lint /path/to/ep.organized.ass --strict --compact
python3 scripts/ass_organize.py inspect-folds /path/to/ep.organized.ass --compact
python3 scripts/ass_organize.py strip-folds /path/to/ep.organized.ass --output /path/to/ep.stripped.ass --compact

# Tối ưu FBF & gộp gradient (kèm đối chiếu RGBA qua libass)
python3 scripts/ass_optimize.py --input /path/to/fbf.ass --output /path/to/opt.ass --prune-invisible --coalesce-gradients --max-px-err 0.25 --verify-rgba --report /path/to/opt.json --compact

# Hình học vector `\p1` & cầu nối SVG / Craft Apps
python3 scripts/shape_ops.py mask-to-ass --input /path/to/mask.png --backend bezier --sign-roi 120,100,200,120 --epsilon 1.5 --scale 2 --compact
python3 scripts/shape_ops.py offset --drawing "m 0 0 l 100 0 100 50 0 50" --delta 4 --join round
python3 scripts/shape_ops.py stroke-to-outline --drawing "m 0 0 l 100 0 100 50" --width 6
python3 scripts/shape_ops.py merge-drawings --spec /path/to/shapes.json
python3 scripts/shape_ops.py flip-mask --drawing "m 20 20 l 80 20 80 80 20 80" --frame-box 0 0 100 100
python3 scripts/shape_ops.py feathered-wipe --angle 0 --pos 500 --width 120 --bands 8
python3 scripts/shape_ops.py boolean --op difference --backend auto --a "m 0 0 l 100 0 100 100 0 100" --b "m 20 20 l 80 20 80 80 20 80" --fallback-raster
python3 scripts/craft_bridge.py check
python3 scripts/craft_bridge.py svg-to-ass /path/to/mask.svg --parser auto --normalize-svg --format clip
python3 scripts/craft_bridge.py extract-keyframes --project /path/to/sign.ecproj --layer "SignText" --start-s 0.0 --end-s 2.0 --fps 23.976 --output /path/to/track_data.json
python3 scripts/craft_bridge.py keyframes-to-ass /path/to/track_data.json --mode fbf --fps 23.976 --style Sign_Motion --text "TYPESET_SIGN"
python3 scripts/craft_bridge.py render-compare /path/to/candidate.ass --time-s 1.0 --ec-png /path/to/ec_ref.png --output /path/to/diff_out
```

---

## Lớp C — Batch / FBF Automation Engines (Chỉ Gọi Khi Lặp Nhiều Frame / Glyph)

### C.1 Tracking, Motion IR, 3D & 11 DepCtrl Craft Primitives

```bash
# Tracking phẳng CV (PyrLK + ECC + occlusion guard + color tracking) & Fit landmark CSV
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --ref-frame 0 --mode hybrid --model euclidean --occlusion-guard --only-suspects --max-items 20 --out /path/to/track.json --compact
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --color-track --ring-px 6 --out /path/to/color_track.json --compact
python3 scripts/motion_fit.py /path/to/points.csv --model similarity --threshold-px 1.5 --output /path/to/track.json

# Motion Studio: probe, fit-curve, compile, 3D, text-to-shape (hỗ trợ multi-line \N), gradient & warp
python3 scripts/motion_studio.py probe /path/to/frames/frames.json --roi 100 80 600 320 --track /path/to/track.json --output /path/to/probe.json --compact
python3 scripts/motion_studio.py fit-curve /path/to/series.json --output /path/to/curve.json --compact
python3 scripts/motion_studio.py compile /path/to/motion_spec.json --output-report /path/to/compiled.json --output-ass /path/to/events.ass --compact
python3 scripts/motion_studio.py quad-to-ass3d --quad 520 410 841.52 343.37 995.14 439.56 580.18 484.71 --ref-size 200 100 --org 480 390
python3 scripts/motion_studio.py text-to-shape --text "Đêm Hè" --font /path/to/font.ttf --fontsize 64 --shaper auto --kern --normalize-origin --anchor an5
python3 scripts/motion_studio.py clip-gradient /path/to/gradient_spec.json --space oklab --coalesce --output-ass /path/to/grad.ass
python3 scripts/motion_studio.py transform-shape --drawing "m 0 0 l 100 0 100 50 0 50 c" --matrix 1 0 10 0 1 20 0 0 1 --p-scale 1
python3 scripts/motion_studio.py extrapolate-track /path/to/series.json --count 10 --direction end
python3 scripts/motion_studio.py wobble /path/to/wobble_spec.json
python3 scripts/motion_studio.py wave /path/to/wave_spec.json
python3 scripts/motion_studio.py path-motion /path/to/path_spec.json
python3 scripts/motion_studio.py envelope-warp --drawing "m 0 0 l 150 0 150 75 0 75 c" --grid-json /path/to/grid.json --max-curve-err 0.5
python3 scripts/motion_studio.py tps-warp /path/to/tps_spec.json --output-ass /path/to/cloth.ass --compact
python3 scripts/motion_studio.py per-char-warp /path/to/char_spec.json --output-ass /path/to/skin.ass --compact
python3 scripts/motion_studio.py fold-shading /path/to/fold_spec.json --output-ass /path/to/shade.ass --compact

# 11 DepCtrl Craft Primitives thuần Python (gọi qua motion_studio.py)
python3 scripts/motion_studio.py magic-gradient /path/to/magic_spec.json --output-ass /path/to/magic.ass
python3 scripts/motion_studio.py gradient-by-char /path/to/gbc_spec.json --output-ass /path/to/gbc.ass
python3 scripts/motion_studio.py reveal-phantom /path/to/phantom_spec.json --output-ass /path/to/phantom.ass
python3 scripts/motion_studio.py double-border /path/to/border_spec.json --output-ass /path/to/border.ass
python3 scripts/motion_studio.py extrude-3d /path/to/extrude_spec.json --output-ass /path/to/extrude.ass
python3 scripts/motion_studio.py fbf-bake /path/to/bake_spec.json --output-ass /path/to/baked.ass
python3 scripts/motion_studio.py fbf-transform /path/to/fbft_spec.json
python3 scripts/motion_studio.py cascade /path/to/cascade_or_bounce_spec.json
python3 scripts/motion_studio.py motion-blur /path/to/mblur_spec.json
python3 scripts/motion_studio.py resample-perspective /path/to/resample_spec.json
python3 scripts/motion_studio.py align-distribute /path/to/align_spec.json
```

### C.2 Surface Warp Phi Tuyến FBF (`surface_warp.py`)

```bash
python3 scripts/surface_warp.py diagnose --frames-dir /path/to/frames --roi 100,80,320,180 --surface-hint auto --compact
python3 scripts/surface_warp.py spline-fbf /path/to/spline_spec.json --override-frames /path/to/delta.json --output-ass /path/to/spline.ass --template-ass /path/to/ep.ass --fold-title "Curved Sign" --compact
python3 scripts/surface_warp.py keyframe-select /path/to/auto_ribbon.json --min-keyframes 5 --max-keyframes 8 --error-tol 4.0 --output /path/to/spline_kf.json --compact
python3 scripts/surface_warp.py mesh-track --frames-dir /path/to/frames --roi 100,80,240,120 --grid 6x6 --backend auto --anchor-frame 0 --arap-iters 6 --cadence 2 --range 0 40 --qa-sheet /path/to/mesh_qa.png --output /path/to/mesh_track.json --compact
python3 scripts/surface_warp.py auto-ribbon --frames-dir /path/to/frames --frames-json /path/to/frames/frames.json --range 0 48 --roi 120,80,640,320 --preset general_sign --mask-mode auto --extract-mode medial --trim-ends 0.06 --bridge-open-px 5 --timing-mode midpoint --cols 24 --control-points 4 --export-spline /path/to/spline_proposal.json --select-keyframes --max-height-ratio 1.20 --paint-over --paint-over-ass /path/to/patch.ass --qa-sheet /path/to/qa.png --distortion-heatmap --output /path/to/auto_ribbon.json --compact
python3 scripts/surface_warp.py project /path/to/project_spec.json --override-frames /path/to/delta.json --output-ass /path/to/surface.ass --template-ass /path/to/ep.ass --fold-title "Bottle" --compact
python3 scripts/surface_warp.py adhere /path/to/adhere_spec.json --output-ass /path/to/adhere.ass --template-ass /path/to/ep.ass --actor SURF:cloth.fill --compact
python3 scripts/surface_warp.py shade-fbf /path/to/shade_spec.json --output-ass /path/to/shade_fbf.ass --expanded --compact
```

### C.3 Object Clip & Che Khuất FBF Hợp Nhất (`object_clip.py`)

```bash
python3 scripts/object_clip.py discover --frames-dir /path/to/frames --sign-roi 120,100,200,120 --out-dir /path/to/disc_out --compact
python3 scripts/object_clip.py safe-zones --proposals /path/to/disc_out/proposals.json --check-box 120,100,200,120 --compact
python3 scripts/object_clip.py probe --ass /path/to/ep.ass --frames-dir /path/to/frames --model /path/to/birefnet_toonout.onnx --arch auto --compact
python3 scripts/object_clip.py detect --image /path/to/frame.png --model /path/to/anime_face.onnx --compact
python3 scripts/object_clip.py segment --frames-dir /path/to/frames --backend onnx --model /path/to/birefnet_toonout.onnx --points "150,120;180,140" --neg-points "50,50" --include-outline --smooth-contour 1.8 --sign-roi 120,100,200,120 --cadence-dedup --vector-backend bezier --p-scale 4 --ass /path/to/ep.ass --output /path/to/masks.json --compact
python3 scripts/object_clip.py apply --ass /path/to/ep.ass --masks /path/to/masks.json --output /path/to/ep.clipped.ass --mode iclip --soft-bands 2 --apply-mode auto --on-existing-clip intersect --slug obj --preserve-role --fold --compact
python3 scripts/object_clip.py qa --masks /path/to/masks.json --out-dir /path/to/clip_qa --compact
```

### C.4 Font Intelligence, Việt Hóa 2 Tầng (M7.1) & Cel-Ink

```bash
# Tra cứu DB cục bộ + FontDNA-V2 (manifest lazy-download) & catalog fonts.typesetting.cc (tất cả hỗ trợ --schema --compact)
python3 scripts/font_db.py inspect /path/to/font_or_family --compact
python3 scripts/font_db.py embed-dna --vi-only --download-model --compact
python3 scripts/font_db.py match-font /path/to/orig.ttf --text "Câu tiếng Việt đích" --remote --contact-sheet /path/to/compare.png --verify-libass --compact
python3 scripts/font_db.py search --vibe "playful bubbly rounded cartoon" --no-allcaps --text "Câu tiếng Việt đích" --compact
python3 scripts/font_db.py match-image /path/to/sign_crop.png --remote --text "Câu tiếng Việt đích" --contact-sheet /path/to/img_match.png --verify-libass --compact
python3 scripts/typesetting_fonts.py search --describe "hand-painted dry brush strokes energetic" --lang vie --verify-vi --compact
python3 scripts/typesetting_fonts.py detect /path/to/frame.png --identify --max-lines 4 --compact
python3 scripts/typesetting_fonts.py preview <id1> <id2> --text "Câu tiếng Việt đích" --out /path/to/preview.png --compact
python3 scripts/typesetting_fonts.py ass-fonts /path/to/episode.ass --compact
python3 scripts/typesetting_fonts.py download <family_id> --mode hero --out ~/.local/share/fonts --compact

# Tầng 1 (Việt hóa hàng loạt) & Tầng 2 (tinh chỉnh tương tác) + Cel-Ink + Subset/ASS2TTF
python3 scripts/font_vi_patch.py --list-profiles --compact
python3 scripts/font_vi_patch.py plan /path/to/orig.ttf --ass /path/to/episode.ass --style Sign_Title --profile auto --compact
python3 scripts/font_vi_patch.py patch /path/to/orig.ttf --ass /path/to/episode.ass --style Sign_Title --scope sign --profile auto --out-dir /path/to/Fonts --save-recipe /path/to/Fonts/sign_recipe.json --patch-ass /path/to/episode_vi.ass --compact
python3 scripts/font_vi_patch.py verify /path/to/orig.ttf /path/to/Fonts/Orig_VI.ttf --text "Câu tiếng Việt đích" --out-sheet /path/to/qa.png --out-bord4 /path/to/qa_bord4.png --compact
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json --set marks.hookabove.sx=1.12 --rebuild --out-font /path/to/Fonts/Orig_VI.ttf --verify-sheet /path/to/qa_v2.png --verify-bord4 /path/to/qa_v2_bord4.png --compact
python3 scripts/font_vi_patch.py export-svg /path/to/orig.ttf --chars "Đ,Ơ,Ự" --out-dir /path/to/svg_edit --compact
python3 scripts/font_vi_patch.py render-p1 /path/to/orig.otf --text "Đêm Hè" --fontsize 64 --compact
python3 scripts/font_pack.py subset /path/to/ep.ass --font-dir /path/to/Fonts --out-dir /path/to/subset_fonts --compact
python3 scripts/cel_font.py /path/to/orig.ttf --out /path/to/orig_cel.ttf --wobble-px 0.8 --step-px 4 --seed 42 --strip-hinting --compact
```

### C.5 OCR, Căn EN–VI, Karaoke & Kho Phụ Đề

```bash
python3 scripts/ocr_worker.py --schema --compact
python3 scripts/alignment/sub_align.py --schema --compact
python3 scripts/kfx_inspect.py /path/to/karaoke.ass --only-suspects --compact
# Đặt biến môi trường ASS_STUDIO_SUBS_PASSWORD (hoặc login 1 lần để lưu token chmod 600)
python3 scripts/typesetting_subs.py login --password <PASS> --compact
python3 scripts/typesetting_subs.py search "<anime_title>" --compact
python3 scripts/typesetting_subs.py download 123 --output /path/to/subs --compact
```

### C.6 Colab GPU Offload Workers (Chạy qua `colab_bridge.py` hoặc offline)

```bash
python3 scripts/colab_workers/mesh_track_roto_worker.py --task roto --roto-backend sam2+matanyone --frames-dir /path/to/frames --box 100,80,240,320 --neg-points "20,20" --out-dir /path/to/roto_out --compact
python3 scripts/colab_workers/surface_depth_worker.py --backend external_depth_png --depth-dir /path/to/depth_pngs --roi 100,80,240,120 --grid 12x8 --temporal-stabilize global_roi --play-res 1920x1080 --out-json /path/to/surface_depth.json --compact
python3 scripts/colab_workers/audio_align_worker.py --audio /path/to/ep.wav --language ja --output /path/to/audio_evidence.json --compact
python3 scripts/colab_workers/ocr_sr_sign_scan_worker.py --task sign-scan --input-dir /path/to/frames --cuts-json /path/to/cuts.json --out-dir /path/to/sign_scan --compact
python3 scripts/colab_workers/param_opt_worker.py --raw-png /path/to/raw.png --spec-json /path/to/opt_spec.json --font-dir /path/to/Fonts --max-evals 60 --output /path/to/opt_report.json --compact
python3 scripts/colab_vector_worker.py prepare --input-dir /path/to/sign_crops --output /path/to/batch.json
```

---

## Chính Sách Dependency & Bảo Toàn Dữ Liệu

- **0 dependency bắt buộc mới**: `ass_tools.py`, `studio_pipeline.py`, `agent_io.py`, `depctrl_craft.py`, `kfx_inspect.py`, `studio_check.py`, `alignment/sub_align.py` chạy thuần thư viện chuẩn Python 3.
- **Lazy-import tùy chọn có fallback sạch**: `uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, `onnxruntime` chỉ nạp khi gọi chế độ tương ứng.
- **Bảo toàn dữ liệu**: `ass_tools.py` giữ nguyên BOM, newline, thứ tự dòng và bảo vệ section `[Fonts]` khỏi dòng uuencode bắt đầu bằng `[`. `kfx_inspect.py` chỉ kiểm kê cấu trúc/clock, không chạy Lua và không tự xóa dòng `fx`.
