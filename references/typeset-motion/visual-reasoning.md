# From Footage to Models, Effects & Visual Verification

> **Quick-Start (Read lines 1–45 first)**: Lock hierarchy `Temporal → Surface Geometry → Layout/Mask → Local Easing → Photometric` · run 1-shot `studio_pipeline.py sign-prepare` (static signs) or probe deterministically via **HikariSub** (`video_ink_bounds`, `visual_sample_frame_color`, `visual_measure_text_bbox`) / `sign_cover.py probe` / `studio_pipeline.py span-detect` / `libass_render.py --fit-box` / `blur_match.py` (`ruler-crop` = debug fallback only) · fix `visual_gate: NEEDS_FIX` numeric deltas before opening PNGs, then inspect **1 final 2× (signs) / 6×–10× (anime `\iclip` seams)** real `libass` crop once `NUMERIC_PASS_SINGLE_CROP` fires.

Read this when matching signs, inferring motion, recreating reference FX, or diagnosing visuals that look off. This workflow converts visual evidence into actionable operations on any capable harness, coordinated by the 4-role loop (Decomposer $\rightarrow$ Architect $\rightarrow$ Executor $\rightarrow$ Perceptual Critic) in [agent-motion-architecture.md](agent-motion-architecture.md). Skip verbose internal narration—record observations, measurements, tested hypotheses, outcomes, and limits cleanly for continuation.

## Frame the Question Before Generating Images

Translate the prompt into verifiable objects and properties in strict hierarchy order (`Temporal → Surface Geometry → Layout/Mask → Local Easing → Photometric`): which text, which plane, which anchor frame, which approved timing, and what is in scope. For example, "stick to the board, softer glow, keep timing" is three independent tasks: fit the board track, adjust glow alpha/blur, and preserve absolute highlight onsets. Use [scene-contract.md](../core/scene-contract.md) to keep source→event mappings editable.

| Question to Resolve | Evidence to Gather | Falsifiable Test |
|---|---|---|
| How many phases, cuts, cadences (`1s/2s/3s`), or motion shifts exist? | Sparse contact sheet + `motion_studio.py probe` (`frame_l1_diff`), then adjacent frames at transitions | Inspect both sides of every transition; never fit across a cut or force 1s interpolation onto 2s/3s holds |
| Is the sign translating, zooming, rotating, shearing, or in perspective? | Same landmarks across frames, distributed over the sign plane | Fit simple model (`motion_fit.py`), inspect per-point and held-out residuals |
| Does motion come from camera/surface or local text animation? | Background landmarks + `motion_studio.py probe --track track.json` (background-stabilized view) | Lock surface track and inspect stabilized text; add local curve only if residual is structured |
| Is entry/exit linear, power (`accel`), S-curve, or spring overshoot? | Property series vs. PTS + `motion_studio.py fit-curve` | Compare RMSE and derivative extrema; never use one `\t` if data has an S-curve inflection or overshoot |
| Is misalignment from font/spacing or from tracking? | Real glyphs at anchor frame and subsequent frames | Lock track to test layout; lock layout to test track |
| Is blur changing, directional motion blur, or true scale change? | Sharp core/edges, blur footprint (`edge_spread_px` H/V), multi-angle edges | Check core first; if smear is strictly along velocity, use directional underlay/scale instead of isotropic `\blur` |
| Mask holds but text drifts? | Raw, mask-only, text-only, composite at identical timestamp | Isolate pivot/font transforms without disturbing the passing mask |
| Intro/highlight/outro misaligned? | Absolute timeline vs. event `Start`; frames around phase transitions | Mute layers/phases one by one on candidate; check relative clocks via `motion_studio.py compile` |
| Did text edits break gradients or Vietnamese diacritics? | Shaped string, base & highlight layers, full line | Render real font/glyphs; never sum isolated glyph boxes |
| Did optimization preserve visuals? | Baseline vs. candidate at same font, resolution, timestamp | RGBA diff on ROI, then profile CPU; check peak scenes and splices |

## Observe → Probe → Fit → Compile → Critique Loop

1. **Lock Coordinate & Time Space.** Record source video/ASS, native dimensions, SAR, crop, `PlayRes`/`LayoutRes`, 0-based frame index, and real PTS. Pick a sharp anchor frame matching user intent. Contact sheets aid viewing; all measurements must convert to native pixels. Store ROI and resize scale even for visual estimates. Image viewers may downscale sheets further—verify model-received dimensions and map `display→sheet→native`, or open 1:1 native ROIs. For subpixel measurements, honor manifest pixel-center conventions rather than ignoring half-pixel resize offsets.
2. **Decompose Components & Probe Quantitative Signals (`probe`).** Text, boxes, background, masks, glow, particles, camera motion, and local glyph motion can diverge. Run `scripts/motion_studio.py probe` on the object ROI to extract objective signals (frame diffs for phases/cadence, foreground bbox/centroid, luminance/alpha curves, `edge_spread`). Track features on the true supporting surface; avoid growing strokes, inverting/fading zones, or occlusions (or tag them low-confidence and cross-check).
3. **Sample Sparsely, Then Target Gaps.** Start/mid/end and extrema usually pick the initial model. Add adjacent frames where residuals spike or at phase changes, cuts, occlusions, or jitter. If frame-accurate delivery is requested, verify the full interval or explicitly label interpolated/extrapolated spans—never cite one contact sheet as proof of every frame.
4. **Measure, Fit Geometry & Fit Curves (`motion_fit.py` & `motion_studio.py fit-curve`).** Rough visual estimates can seed search regions, followed by quantitative landmarks, edges, silhouettes, or registration. Fit translation first; escalate to similarity/affine/projective when residuals are structured and landmarks span the surface. Fit time-varying properties (local pos, scale, angle, alpha, blur) with `motion_studio.py fit-curve` to recover `linear`, `power`/`accel`, `cubic-bezier`, `spring`, or `step` and `\t` split points.
5. **Validate Out-of-Sample.** Hold out `role=check` landmarks or inspect unfitted edges/glyphs. Minimum-DOF fits can have zero training error while still being wrong. RANSAC finds consensus only—always inspect rejected points to separate bad tracks from differently moving objects. Inspect real overlays across the trajectory before accepting any model.
6. **Compile via Declarative Motion IR & Re-Render (`motion_studio.py compile` & `libass_render.py`).** Keep native→script scale, anchor, pivot, and composition order explicit. A homography has no universal native ASS tag equivalent; always verify font glyphs separately from shapes/masks. Compile via `motion_studio.py compile` to emit native multi-segment `\t` or FBF evaluated on the global clock (preventing per-frame `\t`/`\fad` restarts). Record native vs. FBF choice, screen error threshold, and unrepresentable spans in `scene.json`.
7. **Score 5 Axes (Perceptual Critic) & Apply Single-Variable Hierarchical Fixes.** Open composite sheets + 1:1 native crops, score all 5 axes (`spatial_alignment`, `temporal_easing`, `mask_occlusion`, `photometric_blend`, `vietnamese_typography`), and name the **Dominant Discrepancy**. Starts right then drifts → check drift/model; uniform offset → check offset/anchor; only start/end off → check easing/retime/clamp; geometry right but looks wrong → check font/shaping/blur/layering. Enforce **Hierarchical Coordinate Descent**: lock timing/geometry before color/blur; if an edit breaks an `accepted` axis, roll back immediately and log in `falsified_hypotheses`.

Script any calculation repeated across more than a few frames. Even on static signs, run deterministic probes (`sign_cover.py probe`, `libass_render.py --fit-box`, `blur_match.py`, `preview-burn --diagnose`) before authoring—never eyeball coordinates, colors, or `\fs` sizes.

## Reusable Diagnostic Techniques

- **Semi-Transparent Overlay & Difference Maps:** once aligned in the same space, overlays expose double edges while diffs highlight offsets. Lighting, texture, AA, and blur also produce diffs—never interpret raw diffs as pure motion. Register backgrounds before measuring grade; mask out unrelated areas.
- **Parameter Time-Series:** plot `dx`/`dy`, scale, unwrapped angle, and residuals vs. PTS. Jumps at cuts require segmentation; plateaus often indicate anime hold cadence (`2s`/`3s`); periodic shake must be checked against raw rather than blindly smoothed. Interpolate only within coherent trusted spans—never across cuts or long occlusions.
- **Sensitivity Probing:** perturb one parameter slightly on a candidate and render the same frame to verify sign, units, and pivot (empirical $\Delta\text{pixel}/\Delta\text{tag}$). Step proportionally to resolution and compare glyph edges rather than picking "round" numbers. Fit weakly coupled parameters first, then re-verify after stacking layers.
- **Layer Isolation:** render base, outline, glow, mask, and highlight individually before compositing. Fix only the faulty layer's source while preserving approved phases/tracks. Muting layers is a candidate diagnostic—never drop layers silently from delivery.
- **Binary Search in Time:** when start/end pass but mid-span fails, bisect the interval and inspect adjacent frames. For flashes/gaps, check `[Start, End)` and centisecond rounding; for FBF, check whether `\t`/`\fad` restarts at each `Start`.
- **Single-Anchor Clock Audit:** log one absolute onset, output `Start`, and relative tag offset. Hand-check one example or verify via `motion_studio.py compile` before batching. Keep multi-layer effects tied to one shared source timeline rather than blindly copying tags when `Start` shifts.

## MCP-Accelerated Observe → Probe → Critique Stack

Use connected native MCP apps to replace slow ad-hoc probing and catch visual defects earlier in the loop:

- **Exact Color, BBox, Blur & Ink Probing (HikariSub / Deterministic Probes)**: Prefer `search_tools({"group":"visual"})` → `visual_sample_frame_color`, `visual_measure_text_bbox`, `video_ink_bounds`, `video_colours` (or headless `sign_cover.py probe`, `libass_render.py --fit-box`, `studio_pipeline.py sign-probe`/`span-detect`, `blur_match.py`) over `ffmpeg -vf ass` (~10 RGB 601/709 matrix shift) or eyeball picks. Validate candidate lines atomically with `typeset_check` (or `preview-burn --diagnose --target-box ...` / `mpv-probe --diagnose` for numeric `seam_delta_rgb`, `leak_pixels`, `ink_bbox_delta`) and hardsub bounded review clips with `media_burn_clip` ([hikarisub-integration.md](hikarisub-integration.md)).
- **Rec.709 Scopes & ~700ms GPU Dual-Diff Critic (EffectCraft)**: Use `scopes.analyze` (`cleanplate_scopes`) to verify black/white floor and chroma match on cover patches, and `render_frame` → `craft_bridge.py render-compare` to generate pixel-exact Dual-Diff heatmaps between the reference compositor and `libass` before signing off complex FX/3D signs.
- **6×–10× Zoom Escalation for Anime Character Clipping (`\iclip` & Outline Ribbons)**: Standard 2× crops catch sign placement/blur errors, but **miss** `±1–3 px` non-uniform matting drift, bright AA halos, and **double-line splitting** (caused by overlaying a stroke/outline on top of a drifted matting mask instead of deriving both `\iclip` and outline ribbon from one **Lineart-First `C(s)`** centerline). For every anime character occlusion shot, inspect **6×–10× native crops** on contact seams *and* check `object_clip.py qa` `lineart_uniformity_summary` alongside `suspect_frames` ([fbf-object-clip.md](fbf-object-clip.md)).

## Image Tools & Stopping Criteria

`scripts/visual_evidence.py times` reads `video_frames.py` manifests, adds offsets to true PTS, and floors to milliseconds for `libass` to prevent rounding across cue boundaries. Pass those timestamps to `libass_render.py`, then composite raw + RGBA via `sheet --render-report ...`. `evidence.json` records crop/resize→native mappings; inspect sheets with the harness's real image tool and open 1:1 native crops whenever thumbnails blur strokes or diacritics. `compare` measures premultiplied RGBA differences and outputs heatmaps—it does not judge aesthetics.

### Empirical `\blur` Calibration, MAE Trap & Mandatory 1:1 Native Crops

- **Empirical `blur_calib` Formula (`libass`):** on a sufficiently wide step edge (with `ScaledBorderAndShadow: yes`), `libass`'s `10% -> 90%` edge transition width obeys:
  `W_{10->90} ≈ 2.13 * blur * (RenderH / PlayResY)`
  Since a Gaussian `10% -> 90%` transition equals `2.5631 * sigma`, this yields **`sigma ≈ 0.831 * blur`** (at `PlayRes == RenderRes`; discard legacy guesses like `sigma = 0.55 * blur`). Always calibrate dynamically for target `PlayRes`/`RenderRes` via `scripts/visual_evidence.py blur-calib` rather than hardcoding constants. Note that in `libass 0.17.1`, `ScaledBorderAndShadow` scales `\bord`, whereas `\blur` scales by `frame_size / storage_size` (`blur-calib` defaults `storage_size = playres` so `size != playres` still scales by `RenderH / PlayResY`, and exposes `--storage-size` for exact render setups).
- **Thin-Stroke Tail-Overlap Warning:** measuring narrow bars/strokes causes opposing Gaussian tails to overlap and depress peak luminance `pmax` (e.g., `211 -> 198 -> 173` at `blur=25, 35` on an `80 px` bar), skewing `W_{10->90}`. Always calibrate on wide step edges or confirm `pmax` stays at peak.
- **Never Trust Inherited Script `\blur` Over Raw Footage:** legacy scripts or templates frequently carry uncalibrated `\blur` values (off by `2.7×–3.8×`). Always measure raw edge softness and invert to `\blur`.
- **The MAE Trap:** low RGB MAE (e.g., `1.3–1.6 RGB`) can still **hide banding, flattened film grain, or exposed mask seams** at 1080p. Always pair MAE with `HF std` (ROI high-frequency noise vs. background ring) and direct visual inspection.
- **Mandatory 1:1 Native Crop Alongside Thumbnails:** downscaled contact sheets (e.g., `480×270`) erase banding, missing grain, aliasing, mask seams, and Vietnamese diacritic shifts. Every visual acceptance pass must inspect a **1:1 native-resolution crop** next to the overview sheet.

### 6-Axis Visual Contract Rubric & Anti-Hallucination VLM Scaffold

When judging images with a VLM (Perceptual Critic), always separate two views: a **clean image (`clean`)** for aesthetics/blending and a **scaffolded image (`scaffold`)** (`visual_evidence.py sheet --ruler-grid --motion-trail ...` or `compare --auto-roi --ruler-grid --overlay-bbox`) to lock exact pixel coordinates and avoid 2–10 px VLM eyeball drift. For small signs/defects on 1080p frames, enable `--auto-roi` (`ViCrop`-style auto-zoom) before critiquing.

Format every Perceptual Critic finding as a **localized critique (`UICrit` / `AesEval-Bench`)**: `[axis] [bbox=[x0,y0,x1,y1]] [severity: critical|major|minor] [metric: px / ΔL / WCAG] -> [root cause & 1 single-variable fix]`.

| Visual Contract Axis | Acceptance Criteria (`accepted`) | Measurement Tool / Evidence |
|---|---|---|
| 1. `spatial_alignment` | Center, 4 corners, and baseline match surface within tolerance (`<= 1.0 px` static, `<= 1.5 px` tracked) | `compare --ruler-grid --overlay-bbox`, `motion_track.py` |
| 2. `temporal_easing` | `1s/2s/3s` cadence and entry/exit acceleration match raw; no 2-step stutter or `\t` restarts | `sheet --motion-trail`, `seam-check`, `fit-curve` |
| 3. `mask_occlusion` | Zero original-text leakage across fades/motion; clean foreground cuts with uniform recess (`±0.5 px`), zero bright AA halo, and zero double-line splitting on anime character `\iclip` | `compare --auto-roi`, `object_clip.py qa` (`lineart_uniformity_summary`), **6×–10×** `preview-burn` seam crops |
| 4. `photometric_blend` | Color, `\blur` (`blur-calib`), `HF std` grain, and alpha blend cleanly (including HDR tone-map); mask colors match on a real player (no 601/709 matrix shift) | **HikariSub** `visual_sample_frame_color` / `typeset_check`, **EffectCraft** `scopes.analyze` + `render-compare`, `mpv --no-config --vo=image`, `compare --hf-grain`, `preview-burn --tonemap auto` |
| 5. `vietnamese_typography` | Complete NFC diacritics, zero font fallback (`--fail-on-font-fallback`), no clipped/colliding marks | `libass_render.py --fail-on-font-fallback`, `ass_tools.py lint-tags` |
| 6. `visual_hierarchy_readability` | Legible on both bright/dark backgrounds: OKLab `ΔL >= 0.45` (or WCAG `>= 4.5:1`) for text–border and sign–outer `3–8 px` ring | `visual_evidence.py readability-check` |

Finalize the candidate only when all 6 Visual Contract axes reach `accepted` within scope, locked fields/milestones hold, and output regenerates cleanly from editable sources (`scene.json` + generator/compiler). If consecutive trials fail to reduce error, revisit measurements, models, fonts, clocks, and `falsified_hypotheses`; switch tools with explicit justification. Without vision access, complete only numeric/structural checks and leave visual QC marked `UNKNOWN`.

---

## Raw Video, Native PTS, VFR/SAR/HDR & 100% Unique-Frame Contact Sheets

- **Probing & Native PTS**: Inspect video/audio streams, `width×height`, rational `fps`, `start_time`, `SAR`, `rotation`, and `colorspace/range`. Frame indices are **0-based**; always record real PTS because MKV rounds ms and streams may not start at 0. Extract with `python3 scripts/video_frames.py raw.mkv --frames 0 24 48 --tonemap auto --output work/frames` (or `--range a b --step k`); never place an interpolating `fps` filter before `select`.
- **Inspect 100% Unique Frames in 1–3 Sheets (`all-unique-sheet`)**: For warping/FBF shots, avoid sampling only 5–6 sparse frames and missing a broken middle frame. Run:
  ```bash
  python3 scripts/visual_evidence.py preview-burn candidate.ass \
    --video raw.mkv --all-unique-sheet --range 0 48 --roi 120,80,640,320 \
    --crop-out work/qa_all_unique.png --max-panels-per-sheet 12 --sheet-cols 3 --force --compact
  ```
  `--all-unique-sheet` auto-dedups cadence (`--cadence-thresh`), crops to `--roi`, and tiles `[RAW | BURN]` pairs into 1–3 contact sheets so the Agent audits 100% of unique frames.
- **Grade & Audio Measurement**: Register motion before projecting color vectors `g = clamp(dot(current-neutral, cold-neutral) / ||cold-neutral||², 0, 1)`; retain audio as speaker/onset evidence where accessible.
- **VFR, Display Size (SAR/Rotation) & `fingerprint` Traps**: Confirm CFR via `ffprobe -show_packets` rather than trusting `avg_frame_rate == r_frame_rate`; always scale `PlayRes` against **display size** after applying `SAR` and `rotation` (`90°/270°`); fingerprint large media files by `size + sha256(first 8 MiB + last 8 MiB)`.
