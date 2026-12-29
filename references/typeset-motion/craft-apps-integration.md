# Production Integration: ArtCraft Suite (VectorCraft, EffectCraft, PhotoCraft & `craft-ai-mcp`) with ASS Studio

This document defines the technical architecture and production workflow for combining the **ArtCraft Suite** (**VectorCraft**, **EffectCraft**, **PhotoCraft**, and the unified **`craft-ai-mcp`** gateway) inside `ass-studio`'s **4-Role Cognitive Loop**. Rather than cosmetic wrappers, these Rust-native MCP apps directly resolve bare-metal bottlenecks in sign authoring, vector drawing, foreground masking, cleanplate preparation, perspective tracking, and visual verification.

---

## 1. Legacy Bottlenecks vs. ArtCraft Suite Breakthroughs

| ASS Production Stage | Legacy Approach | Limitation / Failure Mode | Production Solution with ArtCraft Suite |
|---|---|---|---|
| **Vector, Curved & 3D Signs (`\p1`)** | Extract glyphs via `fontTools`, or eyeball `m x y b...` coordinates manually. | Cannot draw new anime logos, emblems, curved text, or 3D extruded bevels; no visual feedback while tuning Bézier handles. | **VectorCraft**: Construct Bézier paths, Text-on-Path, Live Blends, `pathfinder` booleans, and `effect.apply` (`threeD.extrude`); `craft_bridge.py svg-to-ass` auto-elevates $Q \to C$ (`--mode single\|layered --emit-silhouette`). |
| **Occluder Masks (`\iclip`), Cleanplates & MatCap** | Rectangular bounding boxes, coarse hand-clicked polygons, or blurry solid rectangles over textured signs. | Hair/hands crossing a sign leak or clip awkwardly; covering wood/brick/gradient signs with flat `\p1` patches looks pasted-on. | **PhotoCraft**: Paint/select tight foreground alpha masks → `craft_bridge.py mask-to-ass --format iclip`; build textured cleanplates or extract 2D MatCap spheres for `sdf_matcap.py --matcap file:matcap.png`. |
| **Motion Tracking, Rigs & Physics** | Manual 4-point landmarks (`motion_fit.py`), or Blender $\to$ AAE Export $\to$ Aegisub-Motion. | Manual clicks drift/jitter; cannot simulate wiggle, spring overshoot, inertia, or parent-child multi-layer sign rigs. | **EffectCraft**: Run AE ExtendScript (`effectcraft-cli script`), evaluate expressions & Null parent rigs, and sample exact coordinates at video PTS via `extract-keyframes`. |
| **Visual Verification (Critic Loop)** | Mux video or compile ASS $\to$ `libass_render.py` $\to$ compare to raw frame. | When misaligned, hard to tell whether tracking drifted or ASS `\t` compilation distorted the curve. | **EffectCraft Dual-Diff**: Render GPU reference frame in ~700 ms (`render-frame`), then dual-diff: Raw vs. EffectCraft (model accuracy) $\to$ EffectCraft vs. ASS (compiler fidelity). |
| **Multi-App MCP Context Overhead** | Connect 3–5 standalone Craft MCP servers simultaneously. | Hundreds of raw command schemas bloat agent prompt tokens before work begins. | **`craft-ai-mcp` Gateway**: Single stdio MCP exposing bounded on-demand discovery (`list_apps` → `find_commands` → `describe_command` → `run_command`), spinning up each app's CLI MCP lazily. |

---

## 2. 4-Role Cognitive Loop Workflow

```mermaid
flowchart TD
    subgraph Role1["1. Decomposer (Signal Reverse-Engineering)"]
        R1_Raw["Video Raw Frames"] --> R1_PC["PhotoCraft: Cleanplate / Alpha Occluder Mask / MatCap Sample"]
        R1_Raw --> R1_VC["VectorCraft: Vector Logo / Contour Trace"]
        R1_Raw --> R1_EC["EffectCraft: Comp Surface Rigging & Tracking"]
    end

    subgraph Role2["2. Motion Architect (Creative Modeling)"]
        R1_VC --> R2_VC["VectorCraft: Pathfinder / Text-on-Path / 3D Extrude"]
        R1_EC --> R2_EC["EffectCraft: Easing / Expressions / Parent-Child Null Rigs"]
    end

    subgraph Role3["3. Executor / Compiler (ASS Compilation)"]
        R1_PC --> R3_Bridge0["craft_bridge.py mask-to-ass / sdf_matcap.py"]
        R2_VC --> R3_Bridge1["craft_bridge.py svg-to-ass: Elevate Q->C (single or layered 3D)"]
        R2_EC --> R3_Bridge2["craft_bridge.py extract & keyframes-to-ass: Multi-segment \\t or FBF"]
        R3_Bridge0 --> R3_ASS["Candidate .ass File"]
        R3_Bridge1 --> R3_ASS
        R3_Bridge2 --> R3_ASS
    end

    subgraph Role4["4. Perceptual Critic (Dual-Diff Adversarial Judge)"]
        R3_ASS --> R4_Libass["libass_render.py"]
        R2_EC --> R4_ECRender["effectcraft-cli render-frame (700ms)"]
        R4_Libass --> R4_Diff["visual_evidence.py (Dual-Diff: Raw vs EC & EC vs ASS)"]
        R4_ECRender --> R4_Diff
        R4_Diff -->|Edge / mask mismatch| R2_VC
        R4_Diff -->|Timing / motion drift| R2_EC
    end
```

---

## 3. Step-by-Step Execution (ArtCraft-First Mandate, MCP-First, CLI Fallback)

> **ArtCraft-First Execution Mandate (Maximize When Present)**:
> Whenever `vectorcraft`, `effectcraft`, `photocraft`, or `craft-ai-mcp` are available in the active session (connected MCP tools or `craft_bridge.py check` reporting native/snap binaries), **treat ArtCraft Suite as the primary production engine and maximize its use across every eligible stage**:
> - **Route through ArtCraft first** for: vector logos/emblems/curved/3D signs & episodic batch SVGs (`vectorcraft`), Tier-2 Vietnamese font glyph completion (`vectorcraft` + `font-assist`), `contentAware` cleanplates / alpha `\iclip` masks / MatCap spheres (`photocraft`), Roto/AutoTrace animated masks (`effectcraft` → `extract-masks`), 4-corner planar perspective tracking (`effectcraft` → `extract-cornerpin`), beat-reactive audio KFX (`effectcraft` → `extract-audio-kfx`), AE expressions / Null rigs (`effectcraft` → `extract-keyframes`), Rec.709 color scopes, and Dual-Diff Critic (`render-compare`).
> - **Pull playbooks immediately**: Run `craft_bridge.py recipe <task> --compact` (or `ass_motion(action="craft_recipe")`) before authoring to get exact verified MCP command sequences instead of guessing flags or abandoning MCP.
> - **When NOT to use ArtCraft**: Keep trivial flat 2D signs (`<15` vertices, basic `\pos`/`\an` text) in direct ASS, and fall back to pure-Python/OpenCV or Colab only when ArtCraft is genuinely absent from the runtime.
> - **Transport & Paths**: Drive ArtCraft **via MCP tools first** (structured JSON, undoable history, `command_batch`, live preview), falling back to native `/usr/bin/<app>-cli` (or `/snap/bin/<app>.cli` on Snap) only on harnesses without MCP. Native `.deb` installs read/write via configured `--automation-read-root` / `--automation-write-root` on **both PhotoCraft and EffectCraft** (keep VectorCraft plain `vectorcraft-cli mcp` for GUI attachment); only Snap installs require staging under `~/snap/<app>/current/ass_studio_work/`.

### Step 0: Unified Discovery via `craft-ai-mcp` (When Gateway Is Connected)
Instead of guessing raw command names across apps, follow the 4-step lazy discovery pattern:
1. `list_apps` — confirm which Craft apps are installed and reachable.
2. `find_commands(app, query)` — locate exact command IDs (e.g., `extrude`, `pathfinder`, `mask`, `export`).
3. `describe_command(app, command)` — read exact parameter schema before calling.
4. `run_command(app, command, args)` + `screenshot` — execute and visually verify before bridging into ASS.

### Step 1: Decomposer & Vector Authoring (`vectorcraft` MCP)
1. Extract a representative frame showing the sign or foreground occluder via `video_frames.py`.
2. Drive **VectorCraft via MCP**:
   - Pull the verified sequence via `craft_bridge.py recipe logo_trace --compact` (or `sign_3d_tracked` / `batch_episodic_signs` / `font_vi_tier2`), or inspect state via `vectorcraft.doc_inspect`.
   - Open/place the reference frame (`vectorcraft.open_file`), then build logos, emblems, ribbons, curved text, or occluder silhouettes with `vectorcraft.draw_path`, `vectorcraft.draw_shape`, `vectorcraft.add_text`, `vectorcraft.set_paint`, `vectorcraft.apply_effect`, `vectorcraft.transform`, and boolean `vectorcraft.pathfinder` (chain steps with `vectorcraft.command_batch`).
   - Inspect live canvas via `vectorcraft.render_preview` (or `vectorcraft.ui_screenshot`).
   - Export SVG into the workspace (`work/sign.svg`; on Snap installs use `~/snap/vectorcraft/current/ass_studio_work/sign.svg`) or copy via `clipboard.exportSvg` for stdin piping.
3. Convert SVG to ASS (`\p1`, `\clip`/`\iclip`, or layered 3D events) via `craft_bridge.py` (or `ass_motion` action `craft_bridge`, `subcmd: "svg-to-ass"`):
   ```bash
   python3 scripts/craft_bridge.py svg-to-ass work/mask.svg --format clip --compact
   python3 scripts/craft_bridge.py svg-to-ass work/sign3d.svg --mode layered --emit-silhouette --out sign3d.ass --compact
   ```

### Step 2: Raster Masking, Lineart Extraction, Cleanplates & MatCap Sampling (`photocraft` MCP — 961 Commands)
1. Open the extracted video frame in **PhotoCraft** (via `photocraft` MCP or `craft-ai-mcp`). Pull verified sequences via `craft_bridge.py recipe pc_subject_clip` / `pc_lineart_extract` / `pc_cleanplate_inpaint`.
2. Keep input/output images inside PhotoCraft's configured `--automation-read-root` / `--automation-write-root` (or `~/snap/photocraft/current/ass_studio_work/` on Snap builds; never `/tmp/` or `~/.gemini/`).
3. **Foreground Subject Cutout & Refine Edge → Lineart-First `\iclip(...)`**:
   - Use native AI selection & edge tools instead of hand-coding OpenCV thresholds: `select.subject` (or `select.object` / `select.colorRange` / `select.magicWand`) → `select.refineEdge` → `select.modify.contract` / `select.modify.smooth` → export alpha PNG (`occluder.png`) or convert directly via `select.toWorkPath` / `select.convertToShape`.
   - For **anime characters**, feed the exported prior PNG into `object_clip.py segment --backend masks --lineart-first --recess-px 1.0 --emit-outline-ribbon` so the final contour locks 100% onto anime ink centerlines `C(s)`. For non-lined objects, trace directly:
     ```bash
     python3 scripts/craft_bridge.py mask-to-ass work/occluder.png \
         --format iclip --simplify-eps 1.2 --min-area 12 --compact
     ```
4. **Lineart Ridge Assist & Halo Removal**:
   - Use `filter.stylize.findEdges`, `filter.stylize.traceContour`, `filter.other.highPass`, and `filter.other.colorToAlpha` to isolate anime ink strokes or strip colored bleed halos before feeding into `object_clip_lineart.py`.
5. **Content-Aware Cleanplates & MatCap Spheres**:
   - Run `select.object` → `select.modify.expand` → `edit.contentAwareFill` (or `edit.fill` `contentAware`) → `doc_export` to generate textured cleanplates (used both for `--clean-ref` static ridge suppression and `sdf_matcap.py sample-floor`).
   - Sample or paint a square metallic/ceramic lighting sphere (`matcap.png`) and feed to `sdf_matcap.py render --matcap file:matcap.png`.

### Step 3: Temporal Roto/ObjectMatte, Tracking, Expressions & Video Cleanplates (`effectcraft` MCP)
1. Build the motion/roto comp in **EffectCraft via MCP** (no commercial After Effects required; pull recipes via `craft_bridge.py recipe ec_object_matte_clip` / `occlusion_roto` / `perspective_track` / `ec_video_cleanplate` / `audio_kfx`):
   - **Temporal Foreground Occlusion**: `objectMatte.apply` → `objectMatte.propagate` → `objectMatte.freeze` (or `roto.model.select` → `roto.stroke` → `roto.propagate`) → `layer.autoTrace` (or `track.mask` + `mask.interpolate`) → `craft_bridge.py extract-masks --format iclip` (or export alpha masks into `object_clip.py --lineart-first`).
   - **Motion, Perspective, Camera & Face Tracking**: `track.motion` (`perspective` / `transform`), `track.camera`, `track.warpStabilizer`, `track.extractFaceMeasurements`, and `ec.distort.ccpowerpin` → `craft_bridge.py extract-cornerpin`.
   - **Temporal Video Cleanplate & Rec.709 Calibration**: `mask.new` → `track.mask` → `layer.newContentAwareFill` → `scopes.analyze` (`waveformLuma`, `rec709`).
   - **Expressions, Null Rigs & Physics**: animate with `set_property` / `add_keyframe` / `keys.wiggle` / `keys.smooth` / `prop.setExpression` → bake with `prop.convertExpressionToKeyframes` (or `effectcraft.run_script`) → preview via `render_preview` and save via `save_project`.
2. Sample exact position/scale/rotation/opacity at video PTS frames via `craft_bridge.py` (`subcmd: "extract-keyframes"`):
   ```bash
   python3 scripts/craft_bridge.py extract-keyframes \
       --project work/sign.ecproj \
       --layer "SignText" --start-s 1.250 --end-s 3.500 --fps 23.976 \
       --output work/track_data.json --compact
   ```
3. Compile into chained `\t(...)` (smooth trajectories) or cadence-locked FBF (camera shake / curved paths):
   ```bash
   python3 scripts/craft_bridge.py keyframes-to-ass \
       work/track_data.json \
       --mode t --style Sign_Kanji --text "日本語看板" --compact
   ```

### Step 4: Dual-Diff Verification Loop (Perceptual Critic)
1. **Tier 1 (Motion Model Accuracy)**: Render reference frame via `effectcraft.render_frame` (~700 ms GPU) and diff against the raw frame using `visual_evidence.py compare`. If difference $> 5\%$, refine tracking/expressions in EffectCraft.
2. **Tier 2 (ASS Compilation Fidelity)**: Run `craft_bridge.py render-compare cand.ass --time-s 2.0 --ec-png work/ec_ref.png --roi x,y,w,h --output diff_out/ --compact` to isolate ASS tag/interpolation drift from model error.

---

## 4. Deep-Leverage Recipes (High-Value Production Patterns)

| App | High-Leverage Pattern | Why It Beats Manual ASS | Bridge Command |
|---|---|---|---|
| **VectorCraft** | **Text-on-Path** (curved banners, arched logos, circular seals) → `expandAppearance` | Exact kerning & tangent rotation along arbitrary Béziers (impossible with `\frz` per-char guesswork) | `craft_bridge.py svg-to-ass arc.svg --format drawing` |
| **VectorCraft** | **Precision Logo Trace** (`imageTrace.make` `overlapping` → `recolor.reduce` → `select.object.hairlineSlivers` → `document.compare` → `clipboard.exportSvg`) | Clean seam-free vectors verified by RMSE before ASS export, no Colab GPU needed | `craft_bridge.py svg-to-ass - --mode layered --emit-silhouette` |
| **VectorCraft** | **Font Tier-2 Vietnamese Patching** (`importFontOutlines` → `fontCoverage` → `suggestKerning` → `exportFont`) | Visual diacritic craft + optical kerning instead of blind FontForge composition | `craft_bridge.py font-assist MyFont.ttf` → `font_vi_qa.py` |
| **VectorCraft** | **Batch Episodic Signs** (`action.batch` via `datasets`) | 100% consistent title cards / recurring signs across 12–24 episodes | `craft_bridge.py svg-to-ass --batch-dir svgs/ --mode layered --out ass_dir/` |
| **VectorCraft** | **`effect.apply` (`threeD.extrude`, shaded) + `recolor.pickTheme`** | True 3D depth with scene-matched palette & Vietnamese diacritics intact (use `sdf_matcap.py` for metallic chrome) | `craft_bridge.py svg-to-ass ext3d.svg --mode layered --emit-silhouette` |
| **VectorCraft** | **Analytical Bezier Offset, Smooth & Outline Ribbon** (`object.path.{simplify,smooth,offsetPath,outlineStroke}`, `addon.document.batchTraceFolder`) | Exact mathematical Bezier recess (`-1.0 px`) & smooth vector outline ribbons without raster sawtooth, plus batch FBF tracing | `craft_bridge.py recipe vc_clip_offset_ribbon` · `vc_batch_trace_fbf` |
| **PhotoCraft** | **AI Subject Cutout, Direct WorkPath SVG, Channel/Border Isolation & Content-Aware Fill** (`select.{subject,refineEdge,toWorkPath}`, `path.toShape`, `layer.smartObjects.exportSvg`, `channel.split`, `select.modify.border`, `filter.stylize.findEdges`, `edit.contentAwareFill`) | Native subject priors, direct selection→vector SVG, anime ink band isolation, and textured cleanplates | `craft_bridge.py recipe pc_subject_clip` · `pc_direct_vector_clip` · `pc_channel_border_isolate` |
| **EffectCraft** | **Local `objectMatte.*` / SAM 2.1 Roto + `layer.autoTrace` + `track.mask`** | 100% local temporal foreground masks & animated Bézier clips (no Colab roundtrip) | `craft_bridge.py recipe ec_object_matte_clip` · `extract-masks --format iclip` |
| **EffectCraft** | **Planar, 3D Camera & Puppet/Null Warp Tracking + Video Cleanplate** (`track.{motion,camera}`, `camera.createFromSolve`, `puppet.{addPin,follow}`, `paths.pointsFollowNulls`, `warp.analyze`, `layer.newContentAwareFill`, `scopes.analyze`) | 4-corner planar, full 3D camera solve, non-rigid pin/Null mesh rigs, temporal cleanplates, and Rec.709 floor verification | `craft_bridge.py recipe ec_camera_3d_solve` · `ec_puppet_warp_rig` · `ec_video_cleanplate` |
| **EffectCraft** | **Per-Char Text Animators, Audio KFX & Expressions** (`text.animatorProperties`, `text.animatorFontAxes`, `keys.audioToKeyframes`, `prop.convertExpressionToKeyframes`, `keys.wiggle`) | Kinetic per-char KFX prototyping, beat-synced `\fscx`/`\fscy`/`\blur` pulses, and expression-driven rigs | `craft_bridge.py recipe ec_text_animator_kfx` · `extract-audio-kfx` · `extract-keyframes` |
| **HikariSub** | **Live Typeset/Render-Check, Karaoke/Align, 47-Node FX, Aegisub Lua & Atomic Mux** (`hikarisub --mcp --mcp-profile progressive`) | Direct ASS/HSS editing (`document_script`, `search_tools`), ink verification, vocal onset snap, Lua macros & font-collected MKV mux — see [hikarisub-integration.md](hikarisub-integration.md) | `craft_bridge.py recipe hikari_typeset_verify` · `hikari_karaoke_fx` · `hikari_timing_qc_mux` |

> **Zero-Token-Bloat Recipe Lookup**: Never dump 260 KB of `command_list` into agent context. Call `python3 scripts/craft_bridge.py recipe list --compact` (or MCP `ass_motion(action="craft_recipe", subcmd="<task>")`) for all **23 verified MCP playbooks** (`occlusion_roto`, `perspective_track`, `logo_trace`, `sign_3d_tracked`, `cleanplate_scopes`, `font_vi_tier2`, `audio_kfx`, `batch_episodic_signs`, `pc_subject_clip`, `pc_lineart_extract`, `pc_cleanplate_inpaint`, `pc_direct_vector_clip`, `pc_channel_border_isolate`, `ec_object_matte_clip`, `ec_video_cleanplate`, `ec_puppet_warp_rig`, `ec_camera_3d_solve`, `ec_text_animator_kfx`, `vc_clip_offset_ribbon`, `vc_batch_trace_fbf`, `hikari_typeset_verify`, `hikari_karaoke_fx`, `hikari_timing_qc_mux`).

### Cross-App Production Playbooks
1. **Anime Character Occlusion (`PhotoCraft / EffectCraft → Lineart-First C(s) → VectorCraft → HikariSub`)**: Cut coarse prior (`photocraft.select.subject` or `effectcraft.objectMatte.*`) + cleanplate (`edit.contentAwareFill`) → lock onto ink centerline `C(s)` via `object_clip.py --lineart-first --recess-px 1.0 --emit-outline-ribbon` → polish stubborn vectors in VectorCraft if needed → verify & burn preview clip in HikariSub (`typeset.check` + `media.burn_clip`).
2. **3D/Logo Sign Tracked (`VectorCraft → EffectCraft → HikariSub / ASS`)**: `recolor.pickTheme` + `effect.apply` (`threeD.extrude`) / `imageTrace.make` in VectorCraft → `edit.pasteSvg` into EffectCraft + `track.motion` → `craft_bridge.py svg-to-ass` + `extract-keyframes` → HikariSub `typeset_check` (via `search_tools` group `"typeset"`).
3. **Cleanplate + Rec.709 Floor Match (`PhotoCraft → EffectCraft → ASS`)**: `edit.contentAwareFill` in PhotoCraft → `file.import` into EffectCraft + `scopes.analyze` (`waveformLuma`, `rec709`) → `sdf_matcap.py floor-clamp` + `visual_evidence.py mpv-probe`.
4. **Font Tier-2 Pipeline (`craft_bridge font-assist → VectorCraft → font_vi_patch verify → HikariSub fonts.collect / mux`)**: Audit missing 134 Vietnamese diacritics → refine & kern in VectorCraft → verify in `libass` via `font_vi_patch.py verify` → HikariSub `fonts_collect` (via `search_tools({"group":"fonts"})`) + `hikarisub mux`.

---

## 5. Bare-Metal System Constraints (Mandatory)

1. **MCP Launch Flags & Sandbox Boundaries**:
   - **Native `.deb`/AppImage (`/usr/bin/*-cli`)**:
     - **PhotoCraft & EffectCraft**: Pass repeatable `--automation-read-root <dir>` (include workspace, external media volumes, and `~/Documents/ArtCraft/Agents`) + one `--automation-write-root <dir>` **without `--headless`**! Without these flags, headless EffectCraft/PhotoCraft return `{"read_folder":null,"write_folder":null}` and refuse all file I/O. Verify anytime via `agent_folders`.
     - **VectorCraft**: Keep plain `vectorcraft-cli mcp` **without** `--automation-read-root` (passing root flags to VectorCraft implies `--headless` and disconnects it from the live GUI window; GUI mode already grants `~/Documents/ArtCraft/Agents/VectorCraft`).
     - **HikariSub**: Launch via `hikarisub --mcp --mcp-profile progressive` (exposes 20 compact core tools + `search_tools` lazy-loader for all 172 operations).
     - **Unified Gateway**: Invoke `craft-ai-mcp --stdio`.
   - **Snap Installs (`/snap/bin/*.cli`)**: AppArmor strict confinement blocks `/tmp/...` and hidden dot-directories (`~/.gemini/...`) with `os error 13/2`. Stage exchange files under `~/snap/<app>/current/ass_studio_work/` or a standard non-hidden directory under `$HOME/`.
   - Run `python3 scripts/craft_bridge.py check --compact` to verify installed binaries (`native` vs `snap`), sandbox writability, and `craft-ai-mcp` gateway status.
2. **Bézier Degree Elevation ($Q \to C$)**:
   - TrueType outlines and many design SVGs use Quadratic Béziers ($P_0, P_1, P_2$), while ASS `\p1` only accepts Cubic Béziers (`b x1 y1 x2 y2 x3 y3`).
   - `craft_bridge.py` automatically applies exact analytical degree elevation:
     $$C_1 = P_0 + \frac{2}{3}(P_1 - P_0), \quad C_2 = P_2 + \frac{2}{3}(P_1 - P_2)$$
3. **Render Throughput**:
   - `effectcraft-cli render-frame` renders $1920 \times 1080$ on GPU in ~700 ms, fast enough for tight multi-round reflection loops.

---

## 6. Blender → AAE → Aegisub-Motion Pipeline

- **Track Capture**: Lock fps/timecodes, native resolution, and exact frame mapping between Blender (**1-based**), video frames/PTS (**0-based**), and ASS `Start`; map VFR strictly by real PTS. Use point tracks for translation/similarity and plane/corner tracks (Power Pin) for perspective; verify corner winding order with an asymmetric test glyph before applying real text; disable Auto export unless desired.
- **Smoothing & ASS Import**: AAE `position` uses a top-left origin normalized by frame height (`0..1.778` at 16:9); `power_pin` is relative to position. Inspect residuals and outliers (modified Z-score > 3 is a review flag, never auto-delete); split sections at scene cuts. When importing into Aegisub-Motion, verify selected frame range, use `Relative` anchored at the verified typeset reference frame, enable exact channels (`x/y`, `\org`, scale/rotation, clip, border/shadow/blur), and archive original `.blend`/AAE files instead of relying on `Derive Track`. Always render-verify first, second, last, cut-adjacent, and suspected-drift frames with real glyphs.
