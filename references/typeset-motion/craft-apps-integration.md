# Production Integration: ArtCraft Suite (VectorCraft, EffectCraft, PhotoCraft & `craft-ai-mcp`) with ASS Studio

This document defines the technical architecture and production workflow for combining the **ArtCraft Suite** (**VectorCraft**, **EffectCraft**, **PhotoCraft**, and the unified **`craft-ai-mcp`** gateway) inside `ass-studio`'s **4-Role Cognitive Loop**. Rather than cosmetic wrappers, these Rust-native MCP apps directly resolve bare-metal bottlenecks in sign authoring, vector drawing, foreground masking, cleanplate preparation, perspective tracking, and visual verification.

---

## 1. Legacy Bottlenecks vs. ArtCraft Suite Breakthroughs

| ASS Production Stage | Legacy Approach | Limitation / Failure Mode | Production Solution with ArtCraft Suite |
|---|---|---|---|
| **Vector, Curved & 3D Signs (`\p1`)** | Extract glyphs via `fontTools`, or eyeball `m x y b...` coordinates manually. | Cannot draw new anime logos, emblems, curved text, or 3D extruded bevels; no visual feedback while tuning Bézier handles. | **VectorCraft**: Construct Bézier paths, Text-on-Path, Live Blends, `pathfinder` booleans, and `threeD.extrude`; `craft_bridge.py svg-to-ass` auto-elevates $Q \to C$ (`--mode single\|layered --emit-silhouette`). |
| **Occluder Masks (`\iclip`), Cleanplates & MatCap** | Rectangular bounding boxes, coarse hand-clicked polygons, or blurry solid rectangles over textured signs. | Hair/hands crossing a sign leak or clip awkwardly; covering wood/brick/gradient signs with flat `\p1` patches looks pasted-on. | **PhotoCraft**: Paint/select tight foreground alpha masks → `craft_bridge.py mask-to-ass --format iclip`; build textured cleanplates or extract 2D MatCap spheres for `sdf_matcap.py --matcap file:matcap.png`. |
| **Motion Tracking, Rigs & Physics** | Manual 4-point landmarks (`motion_fit.py`), or Blender $\to$ AAE Export $\to$ Aegisub-Motion. | Manual clicks drift/jitter; cannot simulate wiggle, spring overshoot, inertia, or parent-child multi-layer sign rigs. | **EffectCraft**: Run AE ExtendScript (`effectcraft.cli script`), evaluate expressions & Null parent rigs, and sample exact coordinates at video PTS via `extract-keyframes`. |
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
        R2_EC --> R4_ECRender["effectcraft.cli render-frame (700ms)"]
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
> - **Transport & Paths**: Drive ArtCraft **via MCP tools first** (structured JSON, undoable history, `command_batch`, live preview), falling back to native `/usr/bin/<app>-cli` (or `/snap/bin/<app>.cli` on Snap) only on harnesses without MCP. Native `.deb` installs read/write directly in the workspace (or PhotoCraft's `--automation-read-root` / `--automation-write-root`); only Snap installs require staging under `~/snap/<app>/current/ass_studio_work/`.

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

### Step 2: Raster Masking, Cleanplates & MatCap Sampling (`photocraft` MCP)
1. Open the extracted video frame in **PhotoCraft** (via `photocraft` MCP or `craft-ai-mcp`).
2. Keep input/output images inside PhotoCraft's configured `--automation-read-root` / `--automation-write-root` (or `~/snap/photocraft/current/ass_studio_work/` on Snap builds; never `/tmp/` or `~/.gemini/`).
3. **Foreground Occluder Alpha Mask → `\iclip(...)`**:
   - Isolate foreground hair, hands, or sleeves on a transparent layer and export PNG with alpha (`occluder.png`).
   - Trace directly into clean `nonzero`-winding ASS contours (auto-detects alpha vs. luma, filters noise specks via `--min-area`):
     ```bash
     python3 scripts/craft_bridge.py mask-to-ass work/occluder.png \
         --format iclip --simplify-eps 1.2 --min-area 12 --compact
     ```
4. **MatCap Sphere Extraction → `sdf_matcap.py`**:
   - Sample or paint a square metallic/ceramic lighting sphere from the scene's original sign highlights (`matcap.png`), then feed it to `sdf_matcap.py render --matcap file:matcap.png` (or `ass_motion` action `sdf_matcap`, `subcmd: "render"`).
5. **Complex Textured Cleanplate Reference**:
   - Use PhotoCraft layers/inpainting/adjustments to inspect true underlying background tones and grain before building ASS surface masks or sampling `black_floor`/`white_floor` via `sdf_matcap.py sample-floor`.

### Step 3: Motion Modeling & Keyframe Sampling (`effectcraft` MCP)
1. Build the motion comp in **EffectCraft via MCP** (no commercial After Effects required):
   - Discover commands via `effectcraft.command_list`; create comp & layers via `effectcraft.command_run` / `effectcraft.command_batch` (`comp.new`, `layer.newText`, `layer.newSolid`).
   - Animate transforms & effects with `effectcraft.set_property`, `effectcraft.add_keyframe`, `effectcraft.add_effect`; inspect exact property paths via `effectcraft.get_comp`, `effectcraft.get_layer`, `effectcraft.get_property`.
   - For AE expressions (spring overshoot, wiggle, inertia, parent-child Null rigs), execute ExtendScript via `effectcraft.run_script` (CLI fallback: `/snap/bin/effectcraft.cli script --eval '...'`).
   - Preview via `effectcraft.render_preview` and save via `effectcraft.save_project` to `~/snap/effectcraft/current/ass_studio_work/sign.ecproj`.
2. Sample exact position/scale/rotation/opacity at video PTS frames via `craft_bridge.py` (`subcmd: "extract-keyframes"`):
   ```bash
   python3 scripts/craft_bridge.py extract-keyframes \
       --project ~/snap/effectcraft/current/ass_studio_work/sign.ecproj \
       --layer "SignText" --start-s 1.250 --end-s 3.500 --fps 23.976 \
       --output ~/snap/effectcraft/current/ass_studio_work/track_data.json --compact
   ```
3. Compile into chained `\t(...)` (smooth trajectories) or cadence-locked FBF (camera shake / curved paths):
   ```bash
   python3 scripts/craft_bridge.py keyframes-to-ass \
       ~/snap/effectcraft/current/ass_studio_work/track_data.json \
       --mode t --style Sign_Kanji --text "日本語看板" --compact
   ```

### Step 4: Dual-Diff Verification Loop (Perceptual Critic)
1. **Tier 1 (Motion Model Accuracy)**: Render reference frame via `effectcraft.render_frame` (~700 ms GPU) and diff against the raw frame using `visual_evidence.py compare`. If difference $> 5\%$, refine tracking/expressions in EffectCraft.
2. **Tier 2 (ASS Compilation Fidelity)**: Run `craft_bridge.py render-compare cand.ass --time-s 2.0 --ec-png ~/snap/effectcraft/current/ass_studio_work/ec_ref.png --roi x,y,w,h --output diff_out/ --compact` to isolate ASS tag/interpolation drift from model error.

---

## 4. Deep-Leverage Recipes (High-Value Production Patterns)

| App | High-Leverage Pattern | Why It Beats Manual ASS | Bridge Command |
|---|---|---|---|
| **VectorCraft** | **Text-on-Path** (curved banners, arched logos, circular seals) → `expandAppearance` | Exact kerning & tangent rotation along arbitrary Béziers (impossible with `\frz` per-char guesswork) | `craft_bridge.py svg-to-ass arc.svg --format drawing` |
| **VectorCraft** | **Precision Logo Trace** (`imageTrace.make` `overlapping` → `recolor.reduce` → `select.object.hairlineSlivers` → `document.compare` → `clipboard.exportSvg`) | Clean seam-free vectors verified by RMSE before ASS export, no Colab GPU needed | `craft_bridge.py svg-to-ass - --mode layered --emit-silhouette` |
| **VectorCraft** | **Font Tier-2 Vietnamese Patching** (`importFontOutlines` → `fontCoverage` → `suggestKerning` → `exportFont`) | Visual diacritic craft + optical kerning instead of blind FontForge composition | `craft_bridge.py font-assist MyFont.ttf` → `font_vi_qa.py` |
| **VectorCraft** | **Batch Episodic Signs** (`action.batch` via `datasets`) | 100% consistent title cards / recurring signs across 12–24 episodes | `craft_bridge.py svg-to-ass --batch-dir svgs/ --mode layered --out ass_dir/` |
| **VectorCraft** | **`threeD.extrude` (shaded) + `recolor.pickTheme`** | True 3D depth with scene-matched palette & Vietnamese diacritics intact (use `sdf_matcap.py` for metallic chrome) | `craft_bridge.py svg-to-ass ext3d.svg --mode layered --emit-silhouette` |
| **PhotoCraft** | **Foreground Alpha Occluder Mask** & **`edit.fill` (`contentAware`) Cleanplate** | Tight hair/hand cutouts + textured cleanplates for Rec.709 floor sampling | `craft_bridge.py mask-to-ass occluder.png --format iclip` |
| **EffectCraft** | **Local SAM 2.1 Roto + `layer.autoTrace`** (`roto.model.select` → `roto.stroke` → `roto.propagate` → `layer.autoTrace`) | 100% local animated Bézier occlusion masks (no Colab SAM 2.1 roundtrip) | `craft_bridge.py extract-masks --project comp.ecproj --format iclip --dedupe-tol 0.5` |
| **EffectCraft** | **Planar Perspective Track** (`track.motion` `perspective` / `ec.distort.ccpowerpin`) | 4-corner perspective lock converted directly to native ASS 3D perspective tags | `craft_bridge.py extract-cornerpin --project comp.ecproj --ref-size 300 120` |
| **EffectCraft** | **Beat-Reactive Karaoke / KFX** (`keys.audioToKeyframes`) | Automatic beat-synced `\fscx`/`\fscy`/`\blur` pulses from OP/ED audio | `craft_bridge.py extract-audio-kfx --project comp.ecproj --target both --mode t` |
| **EffectCraft** | **Broadcast Scopes & Parent-Child Null Rigs** (`scopes.analyze` `rec709`, `edit.pasteSvg`, `file.import`) | Exact Rec.709 black/white floor verification + multi-layer sign rigging | `craft_bridge.py extract-keyframes --layer <Child>` |

> **Zero-Token-Bloat Recipe Lookup**: Never dump 260 KB of `command_list` into agent context. Call `python3 scripts/craft_bridge.py recipe list --compact` (or MCP `ass_motion(action="craft_recipe", subcmd="<task>")`) for exact verified MCP command sequences (`occlusion_roto`, `perspective_track`, `logo_trace`, `sign_3d_tracked`, `cleanplate_scopes`, `font_vi_tier2`, `audio_kfx`, `batch_episodic_signs`).

### Cross-App Production Playbooks
1. **3D/Logo Sign Tracked (`VectorCraft → EffectCraft → ASS`)**: `recolor.pickTheme` + `threeD.extrude` / `imageTrace.make` in VectorCraft → `edit.pasteSvg` into EffectCraft + `track.motion` → `craft_bridge.py svg-to-ass` + `extract-keyframes`.
2. **Cleanplate + Rec.709 Floor Match (`PhotoCraft → EffectCraft → ASS`)**: `edit.fill` (`contentAware`) in PhotoCraft → `file.import` into EffectCraft + `scopes.analyze` (`waveformLuma`, `rec709`) → `sdf_matcap.py floor-clamp` + `visual_evidence.py mpv-probe`.
3. **Font Tier-2 Pipeline (`craft_bridge font-assist → VectorCraft → font_vi_qa → font_pack`)**: Audit missing 134 Vietnamese diacritics → refine & kern in VectorCraft → verify in `libass` via `font_vi_qa.py`.

---

## 5. Bare-Metal System Constraints (Mandatory)

1. **MCP Launch Flags & Sandbox Boundaries**:
   - **Native `.deb`/AppImage (`/usr/bin/*-cli`)**: Direct access to standard user directories; for **PhotoCraft**, pass `--automation-read-root <dir> --automation-write-root <dir>` to `photocraft-cli mcp` **without `--headless`** (keeps headless file I/O working when Launcher's AI toggle is off while still attaching to an open PhotoCraft GUI window when enabled). For the unified gateway, always invoke `craft-ai-mcp --stdio`.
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
