# CLI Command Reference (`ass-studio`) — 4-Layer Agent-First Architecture

## Quick-Start (Read First 40 Lines — Never Read the Whole File Just to Look Up One Flag)

> **Token-saving rule**: To inspect flags for any script, run `python3 scripts/<tool>.py [<subcmd>] --schema --compact` (returns JSON Schema `ass-studio.cli-schema.v1` + minimal example in ~150 tokens instead of loading 5,000+ tokens).

| Common Task | Minimal Copy-Paste Command (29/29 entry points support `--schema`, `--compact`, `--force`) |
|---|---|
| **Single / Multi-Episode QC** | `python3 scripts/studio_pipeline.py qc ep.ass --font-dir Fonts/ --out-dir qc/ --compact` |
| **1-Command Delivery Gate** | `python3 scripts/studio_pipeline.py deliver-gate sign.ass --mode auto --reuse-qc qc.json --output-profile candidate-file --strict --compact` (or `--output-profile paste-snippet --paste-out paste.txt`) |
| **1-Shot Sign Prepare (Full Pipeline)** | `python3 scripts/studio_pipeline.py sign-prepare --video v.mkv --start-s 10.0 --end-s 14.0 --roi x,y,w,h --text "BIỂN HIỆU" --font "Arial" --out-dir prep/ --compact` |
| **1-Shot Sign Cover Probe / Reconstruct / Snap-Mask** | `python3 scripts/sign_cover.py probe f.png --roi x,y,w,h --out-mask m.png --compact` · `reconstruct f.png --roi x,y,w,h --mode auto --output cover.ass --compact` · `snap-mask f.png --roi x,y,w,h --side right --mode iclip --compact` |
| **1-Command Pre-Typeset Sign & Span Probe** | `python3 scripts/studio_pipeline.py sign-probe --video v.mkv --frames 100 120 140 --roi x,y,w,h --out-dir probe/ --compact` (`--with-ruler` debug only) · `span-detect --video v.mkv --start-s 10 --end-s 15 --roi x,y,w,h --compact` |
| **Batched MCP Recipe + Fast Check** | `python3 scripts/craft_bridge.py recipe logo_trace --check --compact` (auto-batched `command_batch` + app availability in 1 call) |
| **Exact Text Fit-Box (`\fs`/`\fsp` Binary Search)** | `python3 scripts/libass_render.py --fit-box x,y,w,h --fit-text "Câu đích" --fit-font "Arial" --fit-an 5 --fit-fsp auto --play-res 1920x1080 --compact` |
| **Visual QA (Render + 2×)** | `python3 scripts/studio_pipeline.py visual-qa ep.ass --video v.mkv --frames 120 145 --out-dir vqa/ --compact` |
| **Numeric Burn Diagnostics / mpv Probe (`ruler-crop` = debug only)** | `python3 scripts/visual_evidence.py mpv-probe ep.ass --video v.mkv --times 12.5 --roi x,y,w,h --target-box x,y,w,h --diagnose --compact` · debug fallback: `ruler-crop f.png --roi x,y,w,h --zoom 3 --points "x1,y1" --output r.png --force --compact` |
| **Style Torture & FBF/Fold Audit** | `python3 scripts/ass_tools.py style-torture sign.ass --verify-render --strict --compact` · `python3 scripts/ass_tools.py fbf-audit sign.ass --fps 23.976 --strict --compact` |
| **Burn QA Tier 1 → Tier 2 (+ Numeric Diagnostics)** | `python3 scripts/visual_evidence.py preview-burn ep.ass --video v.mkv --roi x,y,w,h --target-box x,y,w,h --diagnose --all-unique-sheet qa.png --force --compact` (then 2× zoom on `suspect_frames` only: `--audit-frames 57,102 --zoom 2 --crop-out zoom2x.png`) |
| **Hybrid 85/15 Surface Warp** | `surface_warp.py auto-ribbon --export-spline prop.json --select-keyframes` → `surface_warp.py spline-fbf spec.json --output-ass cand.ass --compact` → patch 2–5 frames via `--override-frames delta.json` |
| **FBF Occlusion Masking (`\iclip`)** | `object_clip.py discover` → `object_clip.py segment --backend auto|onnx|color` → `object_clip.py apply --mode iclip` |
| **Font Matching & VI Patching** | `font_db.py match-font orig.ttf --text "Câu đích"` · `font_vi_patch.py patch base.ttf --out patched.ttf` |
| **Hash-Locked `.ass` Editing** | `ass_tools.py inspect ep.ass --compact` → `ass_tools.py patch ...` → `ass_tools.py compare orig.ass cand.ass --compact` |
| **Video-Driven Auto-Blur Match** | `python3 scripts/blur_match.py --frames-dir frames/ --point x,y --mode continuous --compact` |
| **Local Audio Timing & SubWave JSON** | `python3 scripts/audio_timing.py waveform ep.mkv --output ep.waveform.json --compact` → `audio_timing.py retime ep.ass --waveform ep.waveform.json --output cand.ass --compact` |
| **MKV Mux Preflight & Texture Fill** | `python3 scripts/font_pack.py mux-preflight ep.ass --font-dir Fonts/ --compact` · `python3 scripts/shape_ops.py texture-fill --base "..." --texture "..." --compact` |
| **3D Layered SVG & SDF+MatCap Chrome** | `python3 scripts/craft_bridge.py svg-to-ass sign.svg --mode layered --emit-silhouette --out sign.ass --compact` · `python3 scripts/sdf_matcap.py render --text "2026" --font Bold.ttf --matcap chrome --out chrome.ass --compact` |

> **Coordinate & Time Conventions**: `--roi x,y,w,h`, `--points "x1,y1;x2,y2"`, `--play-res WxH`, consistent `0-based` frame indices / PTS (`frame_0001.png..N` automatically rebases to `0..N-1` when `frames.json` is absent).

---

## 4-Layer Architecture Map (Entry Points vs. Internal Modules)

| Layer | Role for the Agent | Primary Entry-Point Scripts |
|---|---|---|
| **Layer D — Orchestrators & Bridges** | 1-shot high-level gates (prefer first) | `studio_pipeline.py`, `ass_studio_mcp.py`, `colab_bridge.py`, `studio_check.py` |
| **Layer A — Visual & Measurement Primitives** | Deterministic *cover probe/reconstruct/snap-mask, fit-box, blur match, numeric burn diagnostics, 2× burn-in / all-unique-sheet* inspection | `sign_cover.py`, `video_frames.py`, `visual_evidence.py`, `blur_match.py`, `shot_detect.py`, `scan_layout_overflow.py`, `libass_render.py` |
| **Layer B — ASS & Geometry Core Primitives** | Hash-locked `.ass` structure ops & pure vector math | `ass_tools.py`, `ass_organize.py`, `ass_optimize.py`, `shape_ops.py`, `craft_bridge.py`, `sdf_matcap.py` |
| **Layer C — Batch / FBF Automation Engines** | Invoke only for **multi-frame** or **multi-glyph** repetition | `motion_track.py`, `motion_studio.py`, `motion_fit.py`, `surface_warp.py`, `object_clip.py`, `audio_timing.py`, `font_db.py`, `typesetting_fonts.py`, `font_vi_patch.py`, `font_pack.py`, `cel_font.py`, `ocr_worker.py`, `alignment/sub_align.py`, `kfx_inspect.py`, `typesetting_subs.py` |

<details>
<summary><strong>Internal Modules (Do not invoke directly — direct execution returns an `internal_module` JSON pointing to the entry point)</strong></summary>

- **Shared infrastructure & core geometry**: `_common.py`, `ass_core.py`, `agent_io.py`, `bezier_fit.py`, `depctrl_craft.py`.
- **`surface_warp.py` submodules**: `surface_warp_core.py`, `surface_warp_shading.py`, `surface_warp_diagnose.py`, `surface_warp_mesh.py`, `surface_warp_ribbon.py`.
- **`object_clip.py` submodules**: `object_clip_perception.py`, `object_clip_temporal.py`.
- **`font_vi_patch.py` & font QA submodules**: `font_render.py`, `font_vi_profiles.py`, `font_outline_utils.py`, `font_vi_geometry.py`, `font_vi_ff_ops.py` (FontForge worker), `font_vi_qa.py`.
- **`alignment/sub_align.py` & archive submodules**: `alignment/ass_parser.py`, `alignment/mapping.py`, `alignment/text_utils.py`, `typesetting_subs_mcp.py`.
- **Colab GPU workers** (invoked via `colab_bridge.py`, except offline `external_depth_png` mode): `colab_workers/*`, `colab_embed_worker.py`, `colab_vector_worker.py`.

</details>

---

## Layer D — Orchestrators & Bridges (Preferred 1-Shot Gates)

```bash
# 1. Single-episode QC gate: lint-tags + timing-qc + font-audit + overflow* + compare*
python3 scripts/studio_pipeline.py qc /path/to/ep.ass \
  --font-dir /path/to/Fonts --cuts-json /path/to/cuts.json \
  --out-dir /path/to/qc_out --compact

# 2. Unified Render & Visual QA loop: extract frames (cache reuse) -> libass_render -> sheet + scaffold -> 3D LayoutRes guard -> readability-check*
python3 scripts/studio_pipeline.py visual-qa /path/to/ep.ass \
  --video /path/to/video.mkv --frames 120 145 180 \
  --font-dir /path/to/Fonts --ruler-grid 100 --som-marks /path/to/marks.json --roi 100,80,400,200 \
  --strict-3d-headers --out-dir /path/to/vqa_out --compact

# 3. Multi-episode audit (series-audit + per-episode qc)
python3 scripts/studio_pipeline.py series-qc /path/to/ep01.ass /path/to/ep02.ass \
  --font-dir /path/to/Fonts --with-overflow --out-dir /path/to/series_qc --compact

# 4. 1-shot Actor & Aegisub fold organization
python3 scripts/studio_pipeline.py organize /path/to/ep.ass \
  --output /path/to/ep.organized.ass --nest-subgroups --lint --compact

# 5. 6-Mega-Tool MCP server (ass_qc [+span_detect], ass_edit, ass_visual [+sign_prepare/+cover_probe/+cover_reconstruct/+snap_mask/+fit_box/+preview_burn/+mpv_probe], ass_motion [27 batched recipes], ass_font, ass_colab)
python3 scripts/ass_studio_mcp.py --list-tools --compact

# 5b. Single-pass bounded-memory span, fade, flash, cut & cadence detection
python3 scripts/studio_pipeline.py span-detect --video /path/to/video.mkv --start-s 10.0 --end-s 15.0 --roi 100,80,400,200 --diff-thresh 2.5 --flash-luma-jump 45.0 --compact

# 6. Quota-controlled Colab GPU offload
python3 scripts/colab_bridge.py status --usage --compact
python3 scripts/colab_bridge.py run mesh-track --mode ephemeral --gpu T4 --dry-run --compact

# 7. Doctor-on-failure (run only when a tool is missing or a command errors)
python3 scripts/studio_check.py --probe --compact
```

---

## Layer A — Visual & Measurement Primitives (View, Measure & 2× Burn-In)

```bash
# Exact 0-based frame extraction + frames.json manifest (auto HDR tone-mapping with --tonemap auto)
python3 scripts/video_frames.py /path/to/video.mkv --frames 0 24 48 --tonemap auto --output /path/to/frames --compact

# [Primary] 1-shot deterministic sign cover probe (text bbox, quad_corners, fill/border/blur, background OLS model & optional mask PNG)
python3 scripts/sign_cover.py probe /path/to/frames/frame_000000.png --roi 1475,0,175,270 --play-res 1920x1080 --pad-px 4 --out-mask /path/to/text_mask.png --force --compact
python3 scripts/sign_cover.py reconstruct /path/to/frames/frame_000000.png --roi 1475,0,175,270 --mode auto --colors 8 --seam-bord 0.35 --play-res 1920x1080 --output /path/to/cover.ass --force --compact
python3 scripts/sign_cover.py snap-mask /path/to/frames/frame_000000.png --roi 1475,0,175,270 --side right --mode iclip --recess-px 0.8 --max-vertices 16 --play-res 1920x1080 --compact

# [Debug Fallback Only] Zoomed ROI + coordinate grid for inspecting discrepancies (never primary coordinate entry)
python3 scripts/visual_evidence.py ruler-crop /path/to/frames/frame_000000.png \
  --roi 1475,0,175,270 --zoom 3 --points "1610,20;1750,20" --output /path/to/ruler.png --force --compact

# [1-Command Visual Acceptance Gate + Numeric Diagnostics] Real libass burn + 2× ROI crop (raw | burned | diff 8x) + seam_delta_rgb/leak_pixels/ink_bbox_delta
python3 scripts/visual_evidence.py preview-burn /path/to/ep.ass \
  --video /path/to/video.mkv --audit-frames 0,24 --roi 1400,60,260,180 --target-box 1410,70,240,120 --diagnose --zoom 2 \
  --crop-out /path/to/qa_2x.png --font-dir /path/to/Fonts --matrix auto --tonemap auto --force --compact

# [100% Unique-Frame FBF Audit] Auto cadence dedup + ROI crop + 1–3 [RAW | BURN] contact sheets
python3 scripts/visual_evidence.py preview-burn /path/to/ep.ass \
  --video /path/to/video.mkv --all-unique-sheet --range 0 48 --roi 120,80,640,320 \
  --crop-out /path/to/qa_all_unique.png --max-panels-per-sheet 12 --sheet-cols 3 --force --compact

# Full MP4 preview export (also supports --audit-frames/--roi/--zoom/--crop-out simultaneously)
python3 scripts/visual_evidence.py preview-burn /path/to/ep.ass \
  --video /path/to/video.mkv --out /path/to/preview.mp4 --font-dir /path/to/Fonts --matrix auto --tonemap auto --compact

# Additional measurement & visual verification primitives
python3 scripts/shot_detect.py detect /path/to/video.mkv --output /path/to/cuts.json --compact
python3 scripts/shot_detect.py sync-alass /path/to/ref.mkv /path/to/in.ass /path/to/out.ass --compact
python3 scripts/libass_render.py /path/to/ep.ass --font-dir /path/to/Fonts --size 1920x1080 --times-ms 1000 2000 --png-dir /path/to/rgba --report /path/to/render.json --summary-stats --fail-on-font-fallback --compact
python3 scripts/libass_render.py --fit-box 100,80,400,120 --fit-text "Câu đích" --fit-font "Arial" --fit-an 5 --fit-fsp auto --play-res 1920x1080 --font-dir /path/to/Fonts --compact
python3 scripts/visual_evidence.py times /path/to/frames/frames.json --compact
python3 scripts/visual_evidence.py sheet /path/to/frames/frames.json --render-report /path/to/render.json --ruler-grid 100 --som-marks /path/to/marks.json --output /path/to/evidence --compact
python3 scripts/visual_evidence.py compare /path/to/before.png /path/to/after.png --auto-roi --ruler-grid 100 --overlay-bbox 100,80,400,200 --hf-grain --native-crop /path/to/crop.png --output /path/to/diff --compact
python3 scripts/visual_evidence.py readability-check /path/to/overlay.png /path/to/background.png --roi 100,80,400,200 --ring-px 6 --compact
python3 scripts/visual_evidence.py seam-check /path/to/ep.ass --boundaries-ms 12000,15000 --window-ms 1 --size 1920x1080 --report /path/to/seam.json --compact
python3 scripts/visual_evidence.py blur-calib --blurs 0.5,1,2,4,8 --play-res 1920x1080 --size 1920x1080 --target-sigma 1.8 --report /path/to/blur.json --compact
python3 scripts/scan_layout_overflow.py /path/to/ep.ass --font-dir /path/to/Fonts --fallback-font Arial --only-suspects --max-items 20 --json /path/to/overflow.json
```

---

## Layer B — ASS & Geometry Core Primitives (Safe Structure & Pure Vector Math)

```bash
# Inspect, hash-locked patch, scope compare, lint, timing, fonts, FBF sync, subset & ASS2TTF (all support --schema)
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

# Actor taxonomy & Aegisub `_aegi_folddata` fold organization
python3 scripts/ass_organize.py organize /path/to/ep.ass --output /path/to/ep.organized.ass --nest-subgroups --fold-style aegisub --lang vi --preserve-dialogue-actor --compact
python3 scripts/ass_organize.py wrap /path/to/ep.ass --output /path/to/ep.wrapped.ass --group 03_SURFACE --title "Bottle Label" --lines 12:48 --collapsed --compact
python3 scripts/ass_organize.py lint /path/to/ep.organized.ass --strict --compact
python3 scripts/ass_organize.py inspect-folds /path/to/ep.organized.ass --compact
python3 scripts/ass_organize.py strip-folds /path/to/ep.organized.ass --output /path/to/ep.stripped.ass --compact

# FBF optimization & gradient coalescing (with libass RGBA parity verification)
python3 scripts/ass_optimize.py --input /path/to/fbf.ass --output /path/to/opt.ass --prune-invisible --coalesce-gradients --max-px-err 0.25 --verify-rgba --report /path/to/opt.json --compact

# Vector `\p1` geometry & SVG / Craft Apps bridge
python3 scripts/shape_ops.py mask-to-ass --input /path/to/mask.png --backend bezier --sign-roi 120,100,200,120 --epsilon 1.5 --scale 2 --compact
python3 scripts/shape_ops.py offset --drawing "m 0 0 l 100 0 100 50 0 50" --delta 4 --join round
python3 scripts/shape_ops.py stroke-to-outline --drawing "m 0 0 l 100 0 100 50" --width 6
python3 scripts/shape_ops.py merge-drawings --spec /path/to/shapes.json
python3 scripts/shape_ops.py flip-mask --drawing "m 20 20 l 80 20 80 80 20 80" --frame-box 0 0 100 100
python3 scripts/shape_ops.py feathered-wipe --angle 0 --pos 500 --width 120 --bands 8
python3 scripts/shape_ops.py boolean --op difference --backend auto --a "m 0 0 l 100 0 100 100 0 100" --b "m 20 20 l 80 20 80 80 20 80" --fallback-raster
python3 scripts/craft_bridge.py check
python3 scripts/craft_bridge.py recipe list --compact
python3 scripts/craft_bridge.py svg-to-ass /path/to/mask.svg --parser auto --normalize-svg --format clip --clip-drawing "m 0 0 l 100 0 100 50 0 50"
python3 scripts/craft_bridge.py svg-to-ass --batch-dir /path/to/svgs --mode layered --clip-mask /path/to/cover_mask.png --out /path/to/ass_dir --compact
python3 scripts/sdf_matcap.py sample-floor /path/to/frame.png --roi 100,80,400,200 --compact
python3 scripts/sdf_matcap.py floor-clamp /path/to/sign.ass --black-floor 12,16,24 --white-floor 238,240,242 --out /path/to/clamped.ass --compact
python3 scripts/craft_bridge.py mask-to-ass /path/to/occluder.png --format iclip --compact
python3 scripts/craft_bridge.py extract-masks --masks-json /path/to/masks.json --format iclip --dedupe-tol 0.5 --out /path/to/occ.ass --compact
python3 scripts/craft_bridge.py extract-cornerpin --pins-json /path/to/pins.json --ref-size 300 120 --out /path/to/track3d.ass --compact
python3 scripts/craft_bridge.py extract-audio-kfx --audio-json /path/to/audio.json --mode t --target both --out /path/to/beat.ass --compact
python3 scripts/craft_bridge.py font-assist /path/to/MyFont.ttf --compact
python3 scripts/craft_bridge.py extract-keyframes --project /path/to/sign.ecproj --layer "SignText" --start-s 0.0 --end-s 2.0 --fps 23.976 --output /path/to/track_data.json
python3 scripts/craft_bridge.py keyframes-to-ass /path/to/track_data.json --mode fbf --fps 23.976 --style Sign_Motion --text "TYPESET_SIGN"
python3 scripts/craft_bridge.py render-compare /path/to/candidate.ass --time-s 1.0 --ec-png /path/to/ec_ref.png --output /path/to/diff_out
```

---

## Layer C — Batch / FBF Automation Engines (Invoke Only for Multi-Frame / Multi-Glyph Repetition)

### C.1 Tracking, Motion IR, 3D & 11 DepCtrl Craft Primitives

```bash
# CV planar tracking (PyrLK + ECC + occlusion guard + color tracking + direct ASS emit) & CSV landmark fit
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --ref-frame 0 --mode hybrid --model euclidean --occlusion-guard --only-suspects --max-items 20 --out /path/to/track.json --compact
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --ref-frame 0 --mode hybrid --emit-ass /path/to/tracked.ass --ass-mode auto --style Default --text "Biển hiệu" --play-res 1920x1080 --compact
python3 scripts/motion_track.py --frames-dir /path/to/frames --roi 100,80,400,200 --color-track --ring-px 6 --out /path/to/color_track.json --compact
python3 scripts/motion_fit.py /path/to/points.csv --model similarity --threshold-px 1.5 --output /path/to/track.json

# Motion Studio: probe, fit-curve, compile, 3D, text-to-shape (multi-line \N supported), gradient & warp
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

# 11 pure-Python DepCtrl Craft Primitives (invoked via motion_studio.py)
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

### C.2 Non-Linear FBF Surface Warping (`surface_warp.py`)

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

### C.3 Unified FBF Object Clip & Occlusion (`object_clip.py`)

```bash
python3 scripts/object_clip.py discover --frames-dir /path/to/frames --sign-roi 120,100,200,120 --out-dir /path/to/disc_out --compact
python3 scripts/object_clip.py safe-zones --proposals /path/to/disc_out/proposals.json --check-box 120,100,200,120 --compact
python3 scripts/object_clip.py probe --ass /path/to/ep.ass --frames-dir /path/to/frames --model /path/to/birefnet_toonout.onnx --arch auto --compact
python3 scripts/object_clip.py detect --image /path/to/frame.png --model /path/to/anime_face.onnx --compact
python3 scripts/object_clip.py segment --frames-dir /path/to/frames --backend onnx --model /path/to/birefnet_toonout.onnx --points "150,120;180,140" --neg-points "50,50" --include-outline --smooth-contour 1.8 --sign-roi 120,100,200,120 --cadence-dedup --vector-backend bezier --p-scale 4 --ass /path/to/ep.ass --output /path/to/masks.json --compact
python3 scripts/object_clip.py apply --ass /path/to/ep.ass --masks /path/to/masks.json --output /path/to/ep.clipped.ass --mode iclip --soft-bands 2 --apply-mode auto --on-existing-clip intersect --slug obj --preserve-role --fold --compact
python3 scripts/object_clip.py qa --masks /path/to/masks.json --out-dir /path/to/clip_qa --compact
```

### C.4 Font Intelligence, 2-Tier Vietnamese Localization (M7.1) & Cel-Ink

```bash
# Local DB + FontDNA-V2 (manifest lazy-download) & fonts.typesetting.cc catalog (all support --schema --compact)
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

# Tier 1 (batch VI patching) & Tier 2 (interactive refinement) + Cel-Ink + Subset/ASS2TTF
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

### C.5 OCR, EN–VI Alignment, Karaoke & Subtitle Archives

```bash
python3 scripts/ocr_worker.py --schema --compact
python3 scripts/alignment/sub_align.py --schema --compact
python3 scripts/kfx_inspect.py /path/to/karaoke.ass --only-suspects --compact
# Set env var ASS_STUDIO_SUBS_PASSWORD (or log in once to store a chmod 600 token)
python3 scripts/typesetting_subs.py login --password <PASS> --compact
python3 scripts/typesetting_subs.py search "<anime_title>" --compact
python3 scripts/typesetting_subs.py download 123 --output /path/to/subs --compact
```

### C.6 Colab GPU Offload Workers (Invoked via `colab_bridge.py` or Offline)

```bash
python3 scripts/colab_workers/mesh_track_roto_worker.py --task roto --roto-backend sam2+matanyone --frames-dir /path/to/frames --box 100,80,240,320 --neg-points "20,20" --out-dir /path/to/roto_out --compact
python3 scripts/colab_workers/surface_depth_worker.py --backend external_depth_png --depth-dir /path/to/depth_pngs --roi 100,80,240,120 --grid 12x8 --temporal-stabilize global_roi --play-res 1920x1080 --out-json /path/to/surface_depth.json --compact
python3 scripts/colab_workers/audio_align_worker.py --audio /path/to/ep.wav --language ja --output /path/to/audio_evidence.json --compact
python3 scripts/colab_workers/ocr_sr_sign_scan_worker.py --task sign-scan --input-dir /path/to/frames --cuts-json /path/to/cuts.json --out-dir /path/to/sign_scan --compact
python3 scripts/colab_workers/param_opt_worker.py --raw-png /path/to/raw.png --spec-json /path/to/opt_spec.json --font-dir /path/to/Fonts --max-evals 60 --output /path/to/opt_report.json --compact
python3 scripts/colab_vector_worker.py prepare --input-dir /path/to/sign_crops --output /path/to/batch.json
```

---

## Dependency & Data-Preservation Policy

- **Zero Mandatory New Dependencies**: `ass_core.py`, `ass_tools.py`, `studio_pipeline.py`, `agent_io.py`, `depctrl_craft.py`, `kfx_inspect.py`, `studio_check.py`, and `alignment/sub_align.py` run on Python 3 stdlib only.
- **Optional Lazy-Imports with Clean Fallbacks**: `uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, and `onnxruntime` are loaded only when their mode is invoked.
- **Data Preservation**: `ass_tools.py` preserves BOM, newlines, and event order, and guards `[Fonts]` against uuencoded lines starting with `[`. `kfx_inspect.py` inventories structure/clocks only—it never runs Lua or deletes `fx` lines.
