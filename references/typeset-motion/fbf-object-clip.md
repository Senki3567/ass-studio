# Subject Discovery & Frame-by-Frame Object Clipping (`\clip` / `\iclip`)

## Quick-Start (First 40 Lines Suffice to Run)

> **Agent-First Rule**: Static or simple occluders (1–3 static hair strands, wall edge) → run `visual_evidence.py ruler-crop --zoom 3` to read coordinates and author a clean 5–15 vertex `\iclip` directly (never vectorize jagged raster masks). **Anime character occluders** → ALWAYS exploit closed anime ink/colored lineart via **Lineart-First Single-Source `C(s)`** (`--lineart-first --recess-px 1.0`, plus `--emit-outline-ribbon` when AA halo or cut overlap needs a color-matched shape outline overlay). Leverage **PhotoCraft** (`select.subject` + `select.refineEdge` + `filter.stylize.findEdges`) or **EffectCraft** (`objectMatte.*` / `roto.*` + `layer.autoTrace`) upstream whenever connected! For detailed flags → `object_clip.py <subcmd> --schema --compact`.

```bash
# 1. Probe local backends + auto-propose subjects (Set-of-Mark M1..Mk):
python3 scripts/object_clip.py probe --ass ep.ass --frames-dir frames/ --compact
python3 scripts/object_clip.py discover --frames-dir frames/ --sign-roi x,y,w,h --out-dir disc/ --compact

# 2. FBF segmentation (select M1 from discovery_som.png, or --backend onnx|birefnet|isnetis|color|grabcut|diff|masks):
python3 scripts/object_clip.py segment --frames-dir frames/ --backend masks --masks-dir prior_masks/ \
  --lineart-first --recess-px 1.0 --cadence-dedup --smooth-contour 2.0 --vector-backend bezier --p-scale 4 --output masks.json --force --compact

# 3. Inject FBF \iclip (occlude sign) or \clip (reveal inside object) — never overwrites source:
python3 scripts/object_clip.py apply --ass ep.ass --masks masks.json --mode iclip --slug occluder --fold --output ep_clip.ass --force --compact

# 4. Mandatory 2× libass burn-in visual audit (never trust IoU/PASS blindly):
python3 scripts/visual_evidence.py preview-burn ep_clip.ass --video v.mkv --audit-frames 0,12,24 --roi x,y,w,h --zoom 2 --crop-out clip_qa2x.png --force --compact
```

- **Anime Part Detection (face/head/hand)**: `python3 scripts/object_clip.py detect --image f.png --model anime_parts.onnx --compact`
- **Related References**: [geometry-animation.md](geometry-animation.md), [sign-fx-recipes.md](sign-fx-recipes.md), Colab GPU (`SAM 2.1`/`SAM 3`/`SAMURAI`/`MatAnyone 2`) via `scripts/colab_bridge.py`.

---

## 0. Core Principle — Agent Judges First, Scripts Are Leverage

`object_clip.py` is **not a 1-click perfection button**. Scripts automate repetitive, time-consuming work (frame extraction, cadence anti-boiling, multi-frame contour tracking, centisecond FBF injection), while **scene observation, geometric judgment, and method selection remain with the Agent**:

1. **Inspect the Scene Before Choosing a Cut Method**:
   - **Static or simple anime geometry** (1–3 pointed hair strands, wall edge, doorframe, stationary shoulder): **DO NOT** run coarse raster segmentation and vectorize a jagged 40+ vertex polygon. Run `visual_evidence.py ruler-crop frame.png --roi x,y,w,h --zoom 3 --points "..." --output ruler.png --force --compact` to read exact boundary coordinates and ASS colors, then author a crisp 5–15 command `m/l/b` Bézier `\iclip` directly—razor sharp, lightweight, zero stair-stepping.
   - **Moving cel-shaded occluders** (swaying hair, waving hand across many frames): Use the script for FBF repetition, always enabling `--smooth-contour 1.8` (or `2.0–2.5`) + `--vector-backend bezier --p-scale 4` + `--cadence-dedup` to suppress pixel stair-stepping; prefer `color` + `--include-outline` + `--morph-close` over `diff` when 1px background jitter causes black speckles along edges.
2. **Never Trust `IoU` or `quality_gate = PASS` Blindly**:
   - A mask with `IoU = 0.90+` can still be **jagged, aliased, or leak original text specks** when actually burned by `libass`.
   - Always open a 2× zoomed `libass` burn-in cropped around the sign + occluder edge via `visual_evidence.py preview-burn ep.ass --video v.mkv --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png --force --compact`. If you spot jagged cut edges, leaked original strokes, or a flat/artificial paint-over patch—**do not deliver**; fix the cut method, contour smoothing, or background blend and re-verify.
3. **Paint-Over Patches Must Blend into Anime Artwork**:
   - Never slap a flat monochrome rectangle over a textured wooden sign or shaded wall; sample multi-zone colors or gradients, feather edges with calibrated `\blur`, and match the raw frame's text softness (`\blur`).

---

## 1. Standard 6-Stage Pipeline (Stage 0 → Stage 5)

```
[0] discover   ──▶  [1] probe  ──▶  [2] segment  ──▶  [3] stabilize + PlayRes Bézier  ──▶  [4] apply  ──▶  [5] qa
(propose subjects,  (read ASS,      (--proposals +    (cadence-dedup anti-boiling,         (inject FBF      (Quality Gate
 emit SoM M1..Mk &   frames,         --select M1,M2    DIS flow smoothing, depth-order      \clip/\iclip,    PASS|WARN|FAIL,
 discovery_som.png)  backends)       or bbox/prompt)   gate, Marching Squares + Bézier)     soft-bands)      header-strip QA)
```

- **Safety Rule**: never overwrite the original `.ass`; always write a candidate and verify via `ass_tools.py compare`.
- **Stage 0 — Set-of-Mark Grounding (`discover`)**: instead of guessing pixel coordinates, run `object_clip.py discover` to fuse proposals (anime YOLO ONNX `person/head/face/hand` + `BiRefNet-ToonOut`/`ISNet-IS` + motion blobs + LAB saliency), emitting `proposals.json`, `som_marks.json`, and labeled grid `discovery_som.png` (`M1..Mk`). Inspect `discovery_som.png` and pass `--proposals proposals.json --select M1,M2` to `segment` (or check face/hand collisions via `safe-zones`).
- **Tag Mode**:
  - `--mode iclip` (**occlude sign**): object passes *in front of* the sign → subtract object region from sign (pass `--sign-roi` to allocate fine curve precision inside the sign and coarse simplification outside).
  - `--mode clip` (**reveal inside object**): text appears *only inside* a moving screen/board/object.
- **`Actor` Labels & Folds** (per `ass_organize.py`):
  - Clipped FBF lines: `CLIP:<slug>.mask` (or preserve source role suffix via `--preserve-role`: e.g., `SIGN:board.header` → `CLIP:<slug>.header` and backup `SRC:<slug>.header`).
  - Original `Comment:` backup: `SRC:<slug>` (or `SRC:<slug>.<role>` with `--preserve-role`).
  - Fold group: `04_CLIP` (`--fold`, `--fold-title`).

---

## 2. Backend Selection Decision Tree

| Object / Scene Characteristics | Recommended Backend | Command / Notes |
|---|---|---|
| Fine hair strands, flowing clothes, motion blur, soft alpha matting needed | **`sam2+matanyone` / `birefnet+matanyone` (Colab GPU) → `masks`** | Run `colab_bridge.py run roto --mode ephemeral --gpu T4 -- --roto-backend sam2+matanyone ...` (prefers `MatAnyone 2`, falls back to v1), feed into `object_clip.py segment --backend masks --soft-bands 2` |
| Crowded scene, long cross-occlusion / re-entry, target-jump rejection | **`samurai` (Colab GPU) → `masks`** | SAM 2.1 + motion-aware Kalman filter (`--roto-backend samurai`), supports `--neg-points`, `--prompts-json`, `--objects` |
| Open-vocabulary text prompt without manual clicks | **`sam3` / `grounded-sam2` (Colab GPU) → `masks`** | Pass `--text-prompt "anime girl foreground"` (`--roi` optional) |
| Anime character / cel animation (local CPU with `onnxruntime`) | **`onnx`** / **`birefnet`** (prefer `BiRefNet-ToonOut`) or **`isnetis`** | `object_clip.py` auto-detects architecture (`--arch auto\|birefnet\|isnetis` in `probe`, `--backend onnx\|birefnet\|isnetis` in `segment`, and `detect` for YOLO anime parts), returning `0..255` soft alpha ready for Marching Squares + Bézier |
| Clear color/luminance edge contrast with only a bbox or seed points | **`grabcut`** (local CPU) | Pass `--proposals ... --select M1` or `--roi`/`--points`/`--neg-points`; propagates masks via dense DIS optical flow (fallback PyrLK) |
| **Uniform / flat cel color** distinct from background | **`color`** (local CPU) | Pass `--target-rgb #RRGGBB` or `--points x,y` + `--color-space lab\|hsv\|bgr` + `--color-tol` |
| **Static background** (or clean plate available), only foreground moves | **`diff`** (local CPU) | Pass `--clean-plate bg.png` or `--ref-frame K` + `--diff-thresh` |
| Pre-existing PNG mask/alpha sequence from AE / Blender / manual roto | **`masks`** (local CPU) | Pass `--masks-dir masks/` or `--masks-manifest roto_manifest.json` (`--invert-mask` if inverted) |

---

## 3. Step-by-Step Commands

### Stage 0 — Subject Discovery, Set-of-Mark (`discover`) & Safe Zones (`safe-zones`)

```bash
python3 scripts/object_clip.py discover \
  --frames-dir frames/ --sign-roi 520,260,500,140 \
  --model models/birefnet_toonout.onnx \
  --detector-models models/anime_face.onnx,models/anime_hand.onnx \
  --out-dir disc_out/ --compact

# Check whether sign/dialogue placement collides with character faces or hands:
python3 scripts/object_clip.py safe-zones \
  --proposals disc_out/proposals.json --check-box 520,260,500,140 --compact
```

### Stage 1 — Probe (`probe`)

```bash
python3 scripts/object_clip.py probe --ass ep.ass --frames-dir frames/ --model models/birefnet_toonout.onnx --lines 42 --compact
```

### Stages 2 & 3 — Segment, Anti-Boiling, Depth Gate & Bézier Vectorization (`segment`)

Local CPU from Stage-0 SoM + anime anti-boiling (`--cadence-dedup`) + DIS flow smoothing + foreground/background depth gate (`--depth-dir` + `--occlusion-gate auto`) + subpixel Bézier curves (`--vector-backend bezier --p-scale 2`):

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

From Colab GPU output (`sam2+matanyone`, `samurai`, or `sam3`):

```bash
python3 scripts/colab_bridge.py run roto --mode ephemeral --gpu T4 --dry-run --compact \
  -- --frames-dir frames/ --roto-backend sam2+matanyone --box 640,220,260,340 --neg-points "540,280" --out-dir roto_out/

python3 scripts/object_clip.py segment \
  --frames-dir frames/ --backend masks --masks-manifest roto_out/roto_manifest.json \
  --sign-roi 520,260,500,140 --cadence-dedup --temporal-window 3 \
  --vector-backend bezier --p-scale 2 --soft-bands 2 --max-vertices 200 \
  --ass ep.ass --output clip_masks.json --compact
```

### Stage 4 — Inject FBF `\clip`/`\iclip` into ASS (`apply`)

- Snaps timestamps to **10ms (centisecond) midpoints** to prevent 1-frame gaps in `libass`/Aegisub.
- Supports `--soft-bands 2|3` (when `masks.json` contains `soft_band_drawings`) to stack feathered `\alpha` `\iclip` layers for hair/motion blur.
- Refuses by default if the source line contains `\fad`/`\fade`/`\t`/`\move`/`\k`—bake with `motion_studio.py fbf-bake` first (pass `--allow-time-tags` only when accepting the risk).

```bash
python3 scripts/object_clip.py apply \
  --ass ep.ass --masks clip_masks.json --lines 42 \
  --mode iclip --soft-bands 2 --slug hair --on-existing-clip intersect \
  --fold --output ep_clipped.ass --report apply_report.json --compact
```

### Stage 5 — Subject Quality Gate & Visual Verification (`qa`)

`qa` runs `evaluate_subject_quality_gate` (`PASS` | `WARN` | `FAIL`) checking OOB, empty spikes, mid-span IoU, `area_jitter_p95`, `vertex_over_budget_frames`, and `gated_background_frames` with actionable `agent_hints`. Overlay PNGs place metadata in a dedicated 28px top header strip (**never drawing text over raw video pixels**):

```bash
python3 scripts/object_clip.py qa \
  --masks clip_masks.json --frames-dir frames/ --out-dir clip_qa/ --compact
python3 scripts/studio_pipeline.py visual-qa ep_clipped.ass --video video.mkv --frames 10 24 38 --out-dir vqa/ --compact
python3 scripts/ass_tools.py compare ep.ass ep_clipped.ass --compact
```

---

## 4. Anime Character Lineart-First Protocol & Shape Outline Overlay (Mandatory for Anime Characters)

Most foreground occluders in anime typesetting are **2D cel-shaded anime characters**, which almost always have **distinctive closed ink or colored lineart** (black ink or Studio Bind-style brown/purple/pink outlines). Treating them like photorealistic matting targets fails systematically:

### Why Matting-First Fails (Empirical Root Causes)
1. **Non-uniform boundary drift (`±1–3 px`)**: Soft mattes (`BiRefNet`, `SAM`, `MatAnyone`, GenAI) predict alpha blobs, not ink centerlines. Some segments land outside the ink (leaking old background/JP logo halo), while others bite inside thin hair tips or fingers.
2. **Blind dilate/erode cannot fix uneven distance**: Shifting an uneven mask uniformly fixes one spot while creating bleed-through or jagged bites elsewhere.
3. **Double-line splitting**: Painting an outline ribbon over a drifted mask splits the character's original ink stroke into **two thin parallel lines**.

### The Correct Architecture: Lineart-First Single-Source `C(s)`
1. **Lock onto the lineart centerline `C(s)` FIRST** (`scripts/object_clip_lineart.py` via `object_clip.py segment --lineart-first`):
   - Extract lineart ridge map $L(x,y)$ fusing luminance dark-stroke blackhat + Scharr edges + CIELAB `(a*, b*)` chromatic gradients (`--colored-ink-weight 0.65`, handles colored anime lineart). Pass `--clean-ref cleanplate.png` when a static background/JP logo sits behind the character so static ridges are suppressed without breaking crossing character ink.
   - Close micro-gaps (`--gap-close-px 2`) and partition flat cel interiors strictly inside lineart barriers.
   - Use any coarse subject prior (PhotoCraft `select.subject`, EffectCraft `objectMatte.*`/`roto.*`, ONNX `BiRefNet-ToonOut`, Colab `SAM 2.1`) **strictly to score cel region INTERIORS** — **never copy the prior's drifted edges**.
   - Assign barrier pixels by medial-axis distance between selected character interiors and background interiors → the outer boundary locks **100% onto the exact ink centerline `C(s)`**, which simultaneously defines the exact subject mask.
2. **Derive BOTH Outputs from the Exact Same `C(s)`**:
   - **Uniformly recessed `\iclip`** (`--recess-px 1.0`, subpixel Euclidean SDF): shifts `C(s)` inward by an identical distance everywhere (`0.8–1.2 px`), stripping original AA halo/old-BG bleed cleanly with zero thick/thin jitter.
   - **Optional Shape Outline Overlay (`--emit-outline-ribbon`)**: when the recessed cut eats visibly into character lineart or bright/dark AA fringe still leaks, enable `--emit-outline-ribbon` in both `segment` and `apply`. This generates a **single-source `Layer 6` (absolute, configurable via `--ribbon-layer`) `\p` vector ribbon** spanning `[-outer_px, +inner_px]` (default `-0.8..+1.1 px`) centered **strictly on the same `C(s)`**, sampling original raw ink colors at peak ridge pixels (K-clustered `--ribbon-colors 8`), matched `\blur` (`--ribbon-blur 0.55`), and **spatially tiled (`--ribbon-tile-px 320`)** so `libass` bitmap cache never bloats. Because both `\iclip` and the outline ribbon share `C(s)`, double-line splitting is mathematically eliminated.

```bash
# Lineart-First single-source C(s) from PhotoCraft/EffectCraft/Colab coarse prior masks:
python3 scripts/object_clip.py segment \
  --frames-dir frames/ --backend masks --masks-dir prior_masks/ \
  --lineart-first --clean-ref cleanplate.png --recess-px 1.0 --colored-ink-weight 0.65 \
  --emit-outline-ribbon --ribbon-outer-px 0.8 --ribbon-inner-px 1.1 --ribbon-colors 8 --ribbon-tile-px 320 \
  --cadence-dedup --vector-backend bezier --p-scale 4 --ass ep.ass \
  --output clip_masks.json --force --compact

# Inject recessed \iclip + tiled Layer 6 outline ribbon (auto-deduped per span):
python3 scripts/object_clip.py apply \
  --ass ep.ass --masks clip_masks.json --mode iclip --emit-outline-ribbon \
  --slug char_clip --fold --output ep_clip.ass --force --compact

# Verify uniformity (offset_std_px <= 0.85) + mandatory 6x-10x burn-in audit:
python3 scripts/object_clip.py qa --masks clip_masks.json --frames-dir frames/ --out-dir clip_qa/ --force --compact
```

### Upstream MCP Leverage for Prior Masks & Cleanplates
- **PhotoCraft MCP** (`craft_bridge.py recipe pc_subject_clip` / `pc_cleanplate_inpaint`): `select.subject` → `select.refineEdge` → `select.modify.contract` for clean keyframe priors; `edit.contentAwareFill` for `--clean-ref` cleanplates.
- **EffectCraft MCP** (`craft_bridge.py recipe ec_object_matte_clip` / `occlusion_roto`): `objectMatte.apply`/`propagate` or `roto.*` → `layer.autoTrace` for temporal video priors; `layer.newContentAwareFill` for moving-camera cleanplates.
- **VectorCraft MCP**: polish any stubborn keyframe vector contours cleanly before bridging back via `craft_bridge.py svg-to-ass`.

---

## 5. Common Traps & Fixes

1. **Line boiling on 2s/3s anime**: enable `--cadence-dedup` (groups held cel frames to share one mask & vector), combined with `--vector-backend bezier --p-scale 2`.
2. **Character passes *behind* the sign but still triggers `\iclip`**: supply `--depth-dir` (Depth Anything V2 / Metric3D) + `--occlusion-gate auto` to verify depth ordering before emitting contours.
3. **Video vs. `PlayRes` coordinate mismatch**: always pass `--ass ep.ass` or `--play-res WxH` during `segment`; `apply` hard-fails if `mask.play_res != ASS.PlayRes`.
4. **1-frame flicker / holes / vertex budget overflow**: enable `--track-cc`, `--fill-holes`, `--temporal-window 3` (defaults to DIS flow warping), `--sign-roi` + `--outside-epsilon 4.0`, and `--max-vertices 200`.
5. **Anti-alias edge leaks or fine hair / DoF blur**: use `--soft-bands 2` with soft alpha (`birefnet`/`matanyone`), or apply subtle `--dilate-px 1` (hard borders) / `--erode-px 1` (wide DoF blur halos).
6. **Inverted `\clip` vs. `\iclip`**: `\iclip(mask)` **hides** the interior of the mask (object occludes text); `\clip(mask)` **reveals only** the interior (text lives inside the object).

## Combining Occlusion with Region-Clipped Grain & High-Zoom QA
- **Base layers vs. grain layers**: Apply `\iclip(m ...)` directly to base mask/slot/text layers on partially occluded frames. For font-grain layers that already consume `\clip(...)` for their color region, compute `region_poly.difference(occluder_poly)` via `shapely` and emit a single clean `\clip(m ...)`.
- **6×–10× close-up QA gate**: Full-frame thumbnails hide `2–3 px` dark-border overhang and sparse bright grain dots bleeding outside letters. Always inspect a `6×–10×` side-by-side (`RAW` vs `BURNED` in `BT.709 RGB` space) close-up on every sign plus all partial-occlusion and flash boundary frames before finalizing.
