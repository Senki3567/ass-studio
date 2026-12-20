# Sổ tay Lệnh CLI (`ass-studio`)

Tài liệu tra cứu lệnh tầng 1 (chỉ nạp khi cần gọi script cụ thể). Chạy bằng Python 3 từ thư mục chứa `SKILL.md` (hoặc gọi bằng đường dẫn tuyệt đối tới `scripts/`).

> **Tiết kiệm token cho Agent:** Thêm cờ `--compact` hoặc đặt biến môi trường `ASS_STUDIO_COMPACT=1` ở các script chính để nhận JSON 1 dòng rút gọn kèm đường dẫn file báo cáo đầy đủ trên đĩa (không làm đổi hành vi mặc định khi bỏ qua cờ).

---

## 1. Lệnh Liên hoàn Một-Phát (Ưu tiên chạy cho Agent)

```bash
# Chạy toàn bộ cổng QC cho 1 tập (.ass): lint-tags + timing-qc + font-audit + overflow* + compare*
python3 scripts/studio_pipeline.py qc /path/to/ep.ass \
  --font-dir /path/to/Fonts --cuts-json /path/to/cuts.json \
  --out-dir /path/to/qc_out --compact

# Chạy toàn bộ vòng Render & Visual QA trong 1 lệnh: trích frame (tái dùng cache) -> libass_render -> sheet + scaffold -> guard LayoutRes 3D -> readability-check*
python3 scripts/studio_pipeline.py visual-qa /path/to/ep.ass \
  --video /path/to/video.mkv --frames 120 145 180 \
  --font-dir /path/to/Fonts --ruler-grid 100 --som-marks /path/to/marks.json --roi 100,80,400,200 \
  --strict-3d-headers --out-dir /path/to/vqa_out --compact

# Tự tra JSON Schema tối thiểu của các lệnh nhận spec JSON hoặc pipeline
python3 scripts/ass_tools.py patch --schema --compact
python3 scripts/studio_pipeline.py visual-qa --schema --compact
python3 scripts/motion_studio.py tps-warp --schema --compact

# Kiểm kê 6 Mega-Tool MCP gom miền (chạy server qua `uv run --with mcp python3 scripts/ass_studio_mcp.py`)
python3 scripts/ass_studio_mcp.py --list-tools --compact

# Kiểm toán đa tập: series-audit liên tập + qc từng tập, chỉ báo các tập/xung đột lỗi (thêm --with-overflow nếu muốn quét tràn khung từng tập)
python3 scripts/studio_pipeline.py series-qc /path/to/ep01.ass /path/to/ep02.ass \
  --font-dir /path/to/Fonts --with-overflow --out-dir /path/to/series_qc --compact

# Tổ chức Actor & Aegisub fold qua pipeline một-phát
python3 scripts/studio_pipeline.py organize /path/to/ep.ass \
  --output /path/to/ep.organized.ass --nest-subgroups --lint --compact

# Khảo sát môi trường (chỉ chạy khi thiếu công cụ hoặc lệnh lỗi — doctor-on-failure)
python3 scripts/studio_check.py --probe --compact
```

---

## 2. Kiểm toán, Chỉnh sửa & Tối ưu `.ass`

```bash
python3 scripts/ass_tools.py inspect /path/to/file.ass --compact
python3 scripts/ass_tools.py lint-tags /path/to/file.ass --max-vel-ratio 2.0 --strict --compact
python3 scripts/ass_tools.py timing-qc /path/to/file.ass --styles Default,Alt --bleed-scene-cuts /path/to/cuts.json --compact
python3 scripts/ass_tools.py font-audit /path/to/file.ass --font-dir /path/to/Fonts --compact
python3 scripts/ass_tools.py series-audit /path/to/ep01.ass /path/to/ep02.ass --fail-on-style-conflict --compact
python3 scripts/ass_tools.py sync-fbf /path/to/source.ass --offset-frames 3711 --rounding floor --output /path/to/synced.ass
python3 scripts/ass_tools.py patch /path/to/file.ass /path/to/plan.json --output /path/to/candidate.ass
python3 scripts/ass_tools.py compare /path/to/before.ass /path/to/after.ass --allowed-fields Effect --style-fingerprint --compact
python3 scripts/ass_tools.py font-subset /path/to/file.ass --font-dir /path/to/Fonts --out-dir /path/to/subset_fonts
python3 scripts/ass_tools.py ass2ttf --shapes-json /path/to/shapes.json --output /path/to/shapes.ttf --family "SignShapes"
python3 scripts/scan_layout_overflow.py /path/to/file.ass --font-dir /path/to/Fonts --json /path/to/overflow.json
python3 scripts/ass_optimize.py --input /path/to/fbf.ass --output /path/to/opt.ass --prune-invisible --coalesce-gradients --max-px-err 0.25 --verify-rgba --report /path/to/opt.json --compact
python3 scripts/kfx_inspect.py /path/to/karaoke.ass

# Tổ chức Actor taxonomy & Aegisub `_aegi_folddata` fold
python3 scripts/ass_organize.py organize /path/to/ep.ass --output /path/to/ep.organized.ass --nest-subgroups --fold-style aegisub --lang vi --preserve-dialogue-actor --compact
python3 scripts/ass_organize.py wrap /path/to/ep.ass --output /path/to/ep.wrapped.ass --group 03_SURFACE --title "Bottle Label" --lines 12:48 --collapsed --compact
python3 scripts/ass_organize.py lint /path/to/ep.organized.ass --strict --compact
python3 scripts/ass_organize.py inspect-folds /path/to/ep.organized.ass --compact
python3 scripts/ass_organize.py strip-folds /path/to/ep.organized.ass --output /path/to/ep.stripped.ass --compact
```

---

## 3. Video, Cắt cảnh, Render `libass` & Kiểm chứng Thị giác

```bash
python3 scripts/video_frames.py /path/to/video.mkv --frames 2799 2800 2801 --tonemap auto --output /path/to/frames
python3 scripts/shot_detect.py detect /path/to/video.mkv --output /path/to/cuts.json --compact
python3 scripts/shot_detect.py sync-alass /path/to/ref.mkv /path/to/in.ass /path/to/out.ass
python3 scripts/libass_render.py /path/to/file.ass --font-dir /path/to/Fonts --size 1920x1080 --times-ms 116742 116783 --png-dir /path/to/rgba --report /path/to/render.json --summary-stats --fail-on-font-fallback --compact
python3 scripts/visual_evidence.py times /path/to/frames.json
python3 scripts/visual_evidence.py sheet /path/to/frames.json --render-report /path/to/render.json --ruler-grid 100 --som-marks /path/to/marks.json --output /path/to/evidence --compact
python3 scripts/visual_evidence.py compare /path/to/before.png /path/to/after.png --auto-roi --ruler-grid 100 --overlay-bbox 100,80,400,200 --som-marks /path/to/marks.json --hf-grain --native-crop /path/to/crop.png --output /path/to/diff --compact
python3 scripts/visual_evidence.py readability-check /path/to/overlay.png /path/to/background.png --roi 100,80,400,200 --ring-px 6 --compact
python3 scripts/visual_evidence.py seam-check /path/to/file.ass --boundaries-ms 12000,15000 --window-ms 1 --size 1920x1080 --report /path/to/seam.json --compact
python3 scripts/visual_evidence.py blur-calib --blurs 0.5,1,2,4,8 --playres 1920x1080 --size 1920x1080 --target-sigma 1.8 --report /path/to/blur.json --compact
python3 scripts/visual_evidence.py preview-burn /path/to/file.ass --video /path/to/video.mkv --out /path/to/preview.mp4 --font-dir /path/to/Fonts --matrix auto --tonemap auto
```

---

## 4. Tracking, Motion IR, 3D, DepCtrl Craft, Vector `\p1` & Craft Apps

```bash
# Tracking phẳng CV (PyrLK + ECC + occlusion guard + color tracking) & Fit landmark
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --ref-frame 0 --mode hybrid --model euclidean --occlusion-guard --out /path/to/track.json --compact
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --color-track --ring-px 6 --out /path/to/color_track.json --compact
python3 scripts/motion_fit.py /path/to/points.csv --model similarity --threshold-px 1.5 --output /path/to/track.json

# Motion Studio: probe, fit-curve, compile, 3D, text-to-shape, gradient & warp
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

# Uốn bề mặt cong/cầu/phi tuyến FBF (`surface_warp.py`)
python3 scripts/surface_warp.py diagnose --frames-dir /path/to/frames --roi 100,80,320,180 --surface-hint auto --compact
python3 scripts/surface_warp.py mesh-track --frames-dir /path/to/frames --roi 100,80,240,120 --grid 6x6 --backend auto --arap-iters 6 --cadence 2 --range 0 40 --qa-sheet /path/to/mesh_qa.png --output /path/to/mesh_track.json --compact
python3 scripts/surface_warp.py auto-ribbon --frames-dir /path/to/frames --frames-json /path/to/frames/frames.json --range 39 128 --roi 170,0,1520,1040 --mask-mode auto --extract-mode medial --trim-ends 0.06 --bridge-open-px 5 --timing-mode midpoint --cols 24 --max-height-ratio 1.20 --paint-over --paint-over-ass /path/to/patch.ass --qa-sheet /path/to/qa.png --distortion-heatmap --output /path/to/auto_ribbon.json --compact  # mask-mode: auto|bright-cloth|ink-band|source-text|external (+ --mask-dir)
python3 scripts/surface_warp.py project /path/to/project_spec.json --output-ass /path/to/surface.ass --template-ass /path/to/ep.ass --fold-title "Bottle" --compact  # surface: cylinder|sphere|bicubic_fbf|dense_mesh|ribbon_fbf|depth_mesh (uv_mode: auto|geodesic|linear, depth_jump_thresh, refit_bezier, shading)
python3 scripts/surface_warp.py adhere /path/to/adhere_spec.json --output-ass /path/to/adhere.ass --template-ass /path/to/ep.ass --actor SURF:cloth.fill --compact  # mode: tps|mls_rigid|mls_similarity|delaunay|per-char (refit_bezier, use_scipy)
python3 scripts/surface_warp.py shade-fbf /path/to/shade_spec.json --output-ass /path/to/shade_fbf.ass --expanded --compact  # mode: strip|shadow-layer|cel-shadow

# 11 Primitive DepCtrl Craft thuần Python (đều gọi qua motion_studio.py)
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

# Hình học \p1, Mask nhân vật che (ONNX tùy chọn), Colab Vector & Craft Bridge
python3 scripts/shape_ops.py mask-to-ass --input /path/to/mask.png --backend bezier --sign-roi 120,100,200,120 --epsilon 1.5 --scale 2 --compact  # backend: auto|opencv|bezier|vtracer
python3 scripts/shape_ops.py offset --drawing "m 0 0 l 100 0 100 50 0 50" --delta 4 --join round
python3 scripts/shape_ops.py stroke-to-outline --drawing "m 0 0 l 100 0 100 50" --width 6
python3 scripts/shape_ops.py merge-drawings --spec /path/to/shapes.json
python3 scripts/shape_ops.py flip-mask --drawing "m 20 20 l 80 20 80 80 20 80" --frame-box 0 0 100 100
python3 scripts/shape_ops.py feathered-wipe --angle 0 --pos 500 --width 120 --bands 8
python3 scripts/shape_ops.py boolean --op difference --backend auto --a "m 0 0 l 100 0 100 100 0 100" --b "m 20 20 l 80 20 80 80 20 80" --fallback-raster
python3 scripts/occlusion_clip.py check --model /path/to/birefnet_toonout.onnx  # arch: auto|birefnet|isnetis
python3 scripts/occlusion_clip.py detect --image /path/to/frame.png --model /path/to/anime_face.onnx --compact

# Nhận diện chủ thể, Set-of-Mark & Mask vật thể che FBF `\clip` / `\iclip` (`object_clip.py`)
python3 scripts/object_clip.py discover --frames-dir /path/to/frames --sign-roi 120,100,200,120 --out-dir /path/to/disc_out --compact
python3 scripts/object_clip.py safe-zones --proposals /path/to/disc_out/proposals.json --check-box 120,100,200,120 --compact
python3 scripts/object_clip.py probe --ass /path/to/ep.ass --frames-dir /path/to/frames --compact
python3 scripts/object_clip.py segment --frames-dir /path/to/frames --backend birefnet --model /path/to/birefnet_toonout.onnx --proposals /path/to/disc_out/proposals.json --select M1 --sign-roi 120,100,200,120 --cadence-dedup --vector-backend bezier --p-scale 2 --depth-dir /path/to/depth --occlusion-gate auto --soft-bands 2 --ass /path/to/ep.ass --output /path/to/masks.json --compact
python3 scripts/object_clip.py apply --ass /path/to/ep.ass --masks /path/to/masks.json --output /path/to/ep.clipped.ass --mode iclip --soft-bands 2 --apply-mode auto --on-existing-clip intersect --slug obj --preserve-role --fold --compact
python3 scripts/object_clip.py qa --masks /path/to/masks.json --out-dir /path/to/clip_qa --compact
python3 scripts/colab_vector_worker.py prepare --input-dir /path/to/sign_crops --output /path/to/batch.json
python3 scripts/colab_bridge.py status --usage --compact
python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run --compact
python3 scripts/colab_workers/mesh_track_roto_worker.py --task roto --roto-backend sam2+matanyone --frames-dir /path/to/frames --box 100,80,240,320 --neg-points "20,20" --out-dir /path/to/roto_out --compact  # tracker: auto|cotracker3|alltracker|spatracker2|pyrlk; roto: auto|sam2|sam3|grounded-sam2|samurai|matanyone|sam2+matanyone|birefnet+matanyone
python3 scripts/colab_workers/surface_depth_worker.py --backend external_depth_png --depth-dir /path/to/depth_pngs --roi 100,80,240,120 --grid 12x8 --temporal-stabilize global_roi --play-res 1920x1080 --out-json /path/to/surface_depth.json --compact  # backend: depth_anything_v2|external_depth_png|moge2|video_depth_anything|normalcrafter|lotus2
python3 scripts/colab_workers/audio_align_worker.py --audio /path/to/ep.wav --language ja --output /path/to/audio_evidence.json --compact
python3 scripts/colab_workers/ocr_sr_sign_scan_worker.py --task sign-scan --input-dir /path/to/frames --cuts-json /path/to/cuts.json --out-dir /path/to/sign_scan --compact  # --task curved-text --curved-backend deepsolo|hisam|paddle_poly -> auto-ribbon.v1
python3 scripts/colab_workers/param_opt_worker.py --raw-png /path/to/raw.png --spec-json /path/to/opt_spec.json --font-dir /path/to/Fonts --max-evals 60 --output /path/to/opt_report.json --compact
python3 scripts/craft_bridge.py check
python3 scripts/craft_bridge.py svg-to-ass /path/to/mask.svg --parser auto --normalize-svg --format clip
python3 scripts/craft_bridge.py extract-keyframes --project /path/to/sign.ecproj --layer "SignText" --start-s 0.0 --end-s 2.0 --fps 23.976 --output /path/to/track_data.json
python3 scripts/craft_bridge.py keyframes-to-ass /path/to/track_data.json --mode fbf --fps 23.976 --style Sign_Motion --text "TYPESET_SIGN"
python3 scripts/craft_bridge.py render-compare /path/to/candidate.ass --time-s 1.0 --ec-png /path/to/ec_ref.png --output /path/to/diff_out
```

---

## 5. Font Intelligence, Việt hóa Font 2 Tầng & Cel-Ink

```bash
# Tra cứu DB cục bộ + FontDNA-V2 & catalog fonts.typesetting.cc
python3 scripts/font_db.py inspect /path/to/font_or_family
python3 scripts/font_db.py match-font /path/to/orig.ttf --text "Câu tiếng Việt đích" --remote --contact-sheet /path/to/compare.png --verify-libass
python3 scripts/font_db.py search --vibe "playful bubbly rounded cartoon" --no-allcaps --text "Câu tiếng Việt đích"
python3 scripts/font_db.py match-image /path/to/sign_crop.png --remote --text "Câu tiếng Việt đích" --contact-sheet /path/to/img_match.png --verify-libass
python3 scripts/typesetting_fonts.py search --describe "hand-painted dry brush strokes energetic" --lang vie --verify-vi
python3 scripts/typesetting_fonts.py detect /path/to/frame.png --identify --max-lines 4
python3 scripts/typesetting_fonts.py preview <id1> <id2> --text "Câu tiếng Việt đích" --out /path/to/preview.png
python3 scripts/typesetting_fonts.py ass-fonts /path/to/episode.ass
python3 scripts/typesetting_fonts.py download <family_id> --mode hero --out ~/.local/share/fonts

# Tầng 1: Việt hóa thô tự động (M7.1)
python3 scripts/font_vi_patch.py --list-profiles
python3 scripts/font_vi_patch.py plan /path/to/orig.ttf --ass /path/to/episode.ass --style Sign_Title --profile auto
python3 scripts/font_vi_patch.py patch /path/to/orig.ttf --ass /path/to/episode.ass --style Sign_Title --scope sign --profile auto --out-dir /path/to/Fonts --save-recipe /path/to/Fonts/sign_recipe.json --patch-ass /path/to/episode_vi.ass
python3 scripts/font_vi_patch.py verify /path/to/orig.ttf /path/to/Fonts/Orig_VI.ttf --text "Câu tiếng Việt đích" --out-sheet /path/to/qa.png --out-bord4 /path/to/qa_bord4.png

# Tầng 2: Tinh chỉnh tương tác & Cel-Ink font
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json --set marks.hookabove.sx=1.12 --rebuild --out-font /path/to/Fonts/Orig_VI.ttf --verify-sheet /path/to/qa_v2.png --verify-bord4 /path/to/qa_v2_bord4.png
python3 scripts/font_vi_patch.py export-svg /path/to/orig.ttf --chars "Đ,Ơ,Ự" --out-dir /path/to/svg_edit
python3 scripts/font_vi_patch.py render-p1 /path/to/orig.otf --text "Đêm Hè" --fontsize 64
python3 scripts/cel_font.py /path/to/orig.ttf --out /path/to/orig_cel.ttf --wobble-px 0.8 --step-px 4 --seed 42 --strip-hinting
```

---

## 6. OCR, Căn EN–VI & Kho Phụ đề

```bash
python3 scripts/ocr_worker.py --help
python3 scripts/alignment/sub_align.py --help
python3 scripts/typesetting_subs.py login --password <PASS>
python3 scripts/typesetting_subs.py search Kaguya
python3 scripts/typesetting_subs.py download 123 --output /path/to/subs
```

---

## 7. Chính sách Dependency & Lưu ý Kỹ thuật Nhanh

- **0 dependency bắt buộc mới**: `ass_tools.py`, `studio_pipeline.py`, `agent_io.py`, `depctrl_craft.py`, `kfx_inspect.py`, `studio_check.py`, `alignment/sub_align.py` chạy thuần thư viện chuẩn Python 3.
- **Lazy-import tùy chọn có fallback sạch**: `uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, `onnxruntime` chỉ được nạp khi gọi đúng chế độ tương ứng; nếu thiếu sẽ tự fallback hoặc báo rõ lệnh cài.
- **Bảo toàn dữ liệu**: `ass_tools.py` giữ nguyên BOM, newline, thứ tự dòng và bảo vệ section `[Fonts]` khỏi dòng uuencode bắt đầu bằng `[`. `kfx_inspect.py` chỉ kiểm kê cấu trúc/clock, không chạy Lua và không tự xóa dòng `fx`.
