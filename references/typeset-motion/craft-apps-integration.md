# Production Integration: VectorCraft & EffectCraft with ASS Studio

This document defines the technical architecture and production workflow for combining **VectorCraft** and **EffectCraft** inside `ass-studio`'s **4-Role Cognitive Loop**. Rather than cosmetic wrappers, these apps directly resolve bare-metal bottlenecks in sign authoring, vector drawing, perspective tracking, and visual verification.

---

## 1. Legacy Bottlenecks vs. Craft Apps Breakthroughs

| ASS Production Stage | Legacy Approach | Limitation / Failure Mode | Production Solution with Craft Apps |
|---|---|---|---|
| **Vector & Logo Drawing (`\p1`)** | Extract glyphs via `fontTools`, or eyeball `m x y b...` coordinates manually. | Cannot draw new anime logos, emblems, frames, or ribbons; no visual feedback while tuning Bézier handles. | **VectorCraft**: Construct Bézier paths on canvas, tune anchors, punch holes/union shapes with `pathfinder`; `craft_bridge.py svg-to-ass` auto-elevates $Q \to C$ into `\p1`. |
| **Occluder Masks (`\clip`)** | Rectangular bounding boxes or coarse low-vertex polygons. | Moving foreground characters (hair, hands, sleeves) crossing a sign either leak original text or get clipped off. | **VectorCraft**: Trace tight character silhouettes with Pen tool; export sub-pixel compound `\clip(m...)` or `\iclip(m...)`. |
| **Motion Tracking & Physics** | Manual 4-point landmarks (`motion_fit.py`), or Blender $\to$ AAE Export $\to$ Aegisub-Motion. | Manual clicks drift/jitter; cannot simulate wiggle, spring overshoot, inertia, or parent-child rigs. | **EffectCraft**: Run After Effects ExtendScript (`effectcraft.cli script`), evaluate expressions, and sample exact coordinates at video PTS via `extract-keyframes`. |
| **Visual Verification (Critic Loop)** | Mux video or compile ASS $\to$ `libass_render.py` $\to$ compare to raw frame. | When misaligned, hard to tell whether tracking drifted or ASS `\t` compilation distorted the curve. | **EffectCraft Dual-Diff**: Render reference frame from EffectCraft in ~700ms (`render-frame`), then dual-diff: Raw vs. EffectCraft (model accuracy) $\to$ EffectCraft vs. ASS (compiler fidelity). |

---

## 2. 4-Role Cognitive Loop Workflow

```mermaid
flowchart TD
    subgraph Role1["1. Decomposer (Signal Reverse-Engineering)"]
        R1_Raw["Video Raw Frames"] --> R1_VC["VectorCraft: Trace Foreground Occluder Contour Mask"]
        R1_Raw --> R1_EC["EffectCraft: Comp Surface Rigging & Tracking"]
    end

    subgraph Role2["2. Motion Architect (Creative Modeling)"]
        R1_VC --> R2_VC["VectorCraft: Boolean Pathfinder & Anchor Refinement"]
        R1_EC --> R2_EC["EffectCraft: Easing / Expressions / Parent-Child Simulation"]
    end

    subgraph Role3["3. Executor / Compiler (ASS Compilation)"]
        R2_VC --> R3_Bridge1["craft_bridge.py svg-to-ass: Elevate Q->C to \\p1 / \\clip"]
        R2_EC --> R3_Bridge2["craft_bridge.py extract & keyframes-to-ass: Emit multi-segment \\t or FBF"]
        R3_Bridge1 --> R3_ASS["Candidate .ass File"]
        R3_Bridge2 --> R3_ASS
    end

    subgraph Role4["4. Perceptual Critic (Dual-Diff Adversarial Judge)"]
        R3_ASS --> R4_Libass["libass_render.py"]
        R2_EC --> R4_ECRender["effectcraft.cli render-frame (700ms)"]
        R4_Libass --> R4_Diff["visual_evidence.py (Dual-Diff: Raw vs EC & EC vs ASS)"]
        R4_ECRender --> R4_Diff
        R4_Diff -->|Edge misalignment| R2_VC
        R4_Diff -->|Timing/motion drift| R2_EC
    end
```

---

## 3. Step-by-Step Execution

### Step 1: Decomposer & Precision Masking (VectorCraft)
1. Extract a representative frame showing the occluder over the sign via `video_frames.py`.
2. Open VectorCraft (or drive via MCP tools):
   - Place the frame as background reference.
   - Trace the occluder silhouette with `vectorcraft.draw_path`.
   - Inspect live canvas via `vectorcraft.render_preview` or `vectorcraft.ui_screenshot`.
3. Export mask to ASS:
   ```bash
   python3 scripts/craft_bridge.py svg-to-ass ~/snap/vectorcraft/current/ass_studio_work/mask.svg --format clip
   ```
   Output tag:
   `{\clip(m 450 320 b 480 310 520 340 540 380 l 450 380 c)}`

### Step 2: Motion Modeling & Keyframe Sampling (EffectCraft)
1. Build the motion comp in EffectCraft (no commercial After Effects required):
   - Execute ExtendScript directly:
     ```bash
     /snap/bin/effectcraft.cli script --eval '
     var comp = app.project.activeItem;
     var layer = comp.layer("SignText");
     // Apply spring overshoot expression
     layer.property("Position").expression = "var freq=3; var decay=5; var n=0; if (numKeys>0){...};";
     '
     ```
2. Sample exact position/rotation at video PTS frames:
   ```bash
   python3 scripts/craft_bridge.py extract-keyframes \
       --project ~/snap/effectcraft/current/ass_studio_work/sign.ecproj \
       --layer "SignText" \
       --start-s 1.250 --end-s 3.500 --fps 23.976 \
       --output ~/snap/effectcraft/current/ass_studio_work/track_data.json
   ```

### Step 3: Smart Compilation to ASS (`craft_bridge.py`)
1. **Smooth Trajectories (Piecewise Polynomial)**:
   Compile into chained `\t(t1, t2, \pos(x,y)\frz...)` to avoid hundreds of redundant events and preserve `libass` bitmap cache:
   ```bash
   python3 scripts/craft_bridge.py keyframes-to-ass \
       ~/snap/effectcraft/current/ass_studio_work/track_data.json \
       --mode t --style Sign_Kanji --text "日本語看板"
   ```
2. **High-Frequency Camera Shake / 3D Homography**:
   Compile to cadence-locked Frame-by-Frame (FBF) with absolute PTS locking so tags never restart:
   ```bash
   python3 scripts/craft_bridge.py keyframes-to-ass \
       ~/snap/effectcraft/current/ass_studio_work/track_data.json \
       --mode fbf --fps 23.976 --style Sign_Kanji --text "日本語看板"
   ```

### Step 4: Dual-Diff Verification Loop (Perceptual Critic)
Never wait for a full episode encode to discover drift. Run 2-tier verification immediately:
1. **Tier 1 (Motion Model Accuracy)**:
   Render frame at $t = 2.0\text{s}$ in EffectCraft:
   ```bash
   /snap/bin/effectcraft.cli render-frame --time 2.0 --out ~/snap/effectcraft/current/ass_studio_work/ec_ref.png
   ```
   Compare `ec_ref.png` against the raw frame with `visual_evidence.py compare`. If difference $> 5\%$, refine tracking/expressions in EffectCraft.
2. **Tier 2 (ASS Compilation Fidelity)**:
   Render the corresponding ASS frame via `libass_render.py` $\to$ `ass_cand.png`.
   Compare `ass_cand.png` against `ec_ref.png`. This isolates 100% of tag syntax errors or `libass` interpolation discrepancies.

---

## 4. Bare-Metal System Constraints (Mandatory)

1. **Snap Sandbox Boundary (AppArmor Strict Confinement)**:
   - **FORBIDDEN**: Passing `/tmp/...` or hidden dot-directory paths (such as `~/.gemini/...`) to `vectorcraft.cli` or `effectcraft.cli`. Snap fails with `Permission denied (os error 13)` or `No such file (os error 2)`.
   - **REQUIRED**: Store all intermediate files (SVG, rendered PNGs, keyframe JSONs) under:
     - `~/snap/vectorcraft/current/ass_studio_work/`
     - `~/snap/effectcraft/current/ass_studio_work/`
     - Or a standard non-hidden working directory under `$HOME/`.
2. **Bézier Degree Elevation ($Q \to C$)**:
   - TrueType outlines and many design SVGs use Quadratic Béziers ($P_0, P_1, P_2$).
   - ASS `\p1` drawings **only accept** Cubic Béziers (`b x1 y1 x2 y2 x3 y3`).
   - `craft_bridge.py` automatically applies exact analytical degree elevation:
     $$C_1 = P_0 + \frac{2}{3}(P_1 - P_0), \quad C_2 = P_2 + \frac{2}{3}(P_1 - P_2)$$
     guaranteeing 100% geometric fidelity to the original vector artwork.
3. **Render Throughput**:
   - `effectcraft.cli render-frame` renders $1920 \times 1080$ on GPU in ~700 ms, fast enough for tight multi-round reflection loops without stalling the agent session.

---

## 5. Blender → AAE → Aegisub-Motion Pipeline

- **Track Capture**: Lock fps/timecodes, native resolution, and exact frame mapping between Blender (**1-based**), video frames/PTS (**0-based**), and ASS `Start`; map VFR strictly by real PTS. Use point tracks for translation/similarity and plane/corner tracks (Power Pin) for perspective; verify corner winding order with an asymmetric test glyph before applying real text; disable Auto export unless desired.
- **Smoothing & ASS Import**: AAE `position` uses a top-left origin normalized by frame height (`0..1.778` at 16:9); `power_pin` is relative to position. Inspect residuals and outliers (modified Z-score > 3 is a review flag, never auto-delete); split sections at scene cuts. When importing into Aegisub-Motion, verify selected frame range, use `Relative` anchored at the verified typeset reference frame, enable exact channels (`x/y`, `\org`, scale/rotation, clip, border/shadow/blur), and archive original `.blend`/AAE files instead of relying on `Derive Track`. Always render-verify first, second, last, cut-adjacent, and suspected-drift frames with real glyphs.
