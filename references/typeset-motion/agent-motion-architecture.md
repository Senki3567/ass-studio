# Agent Motion Operating Architecture & Video Reverse Engineering

Read this when executing complex sign typesetting, recreating KFX/karaoke effects from a reference, or reproducing text motion/deformation directly from raw video. This document defines **cognitive role separation, parameter reverse engineering, Declarative Motion IR, multi-turn state management, and the Perception-Reflection Loop**.

The tools and formulas in [visual-reasoning.md](visual-reasoning.md), [perspective-motion.md](perspective-motion.md), [geometry-animation.md](geometry-animation.md), and [scene-contract.md](../core/scene-contract.md) are orchestrated uniformly by this architecture.

## 0. Complexity-Based Strategy Matrix (Agent-First)

Do not force every sign or motion through full 4-step RE + `scene.json` + FBF compilation when the scene is simple:

| Scene Complexity | Recommended Minimal Strategy | Mandatory Acceptance Gate |
|---|---|---|
| **Static / mild linear motion** (stationary sign, `\move`, `\fad`, 1–2 `\t` segments) | Run `sign_cover.py probe`/`reconstruct` + `libass_render.py --fit-box` (or HikariSub `hikari_auto_typeset`); keep `ruler-crop` as debug fallback only — **do not** build a `motion_graph` or bake FBF | `preview-burn --diagnose --target-box ... --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png` |
| **Clear planar pan/zoom/rotation** (multi-frame trajectory lock) | `motion_track.py` (Layer C) → `motion_studio.py probe`/`compile` for multi-frame repetition; Agent manually refines anchor, paint-over color, and cut boundaries | Inspect `qa_2x.png` at start/mid/end + velocity extrema |
| **Multi-phase / 3D perspective / non-linear / multi-layer KFX** | Run the full 4-Role Loop + Declarative Motion IR + Coordinate Descent below | `studio_pipeline.py visual-qa` + `preview-burn --roi --zoom 2` across all 5 Perceptual Critic axes |

## 1. 4-Role Cognitive Loop

A VLM/LLM cannot inspect a raw 1920×1080 frame and emit hundreds of accurate ASS tag lines in one shot. To avoid guessing parameters while looking at pixels, separate every cycle into **4 distinct sequential roles** inside an analyze–synthesize loop (`probe → model → compile → render → critique → revise`):

| Role | Core Responsibility | Inputs | Required Outputs | Hard Prohibitions |
|---|---|---|---|---|
| **1. Decomposer / Reverse-Engineer** | Inspect raw video, segment time phases, separate spatial layers, and measure quantitative signals (trajectory, cadence, velocity curves, color/alpha/blur) | Raw video, `frames.json`, ROI crops, `motion_studio.py probe` | **Reverse-Engineered Motion Spec** (phase boundaries, cadence, measurement table, fitted curve families) | Never emit raw ASS tag strings or guess easing names ("bounce", "elastic") without measured data |
| **2. Motion Architect** (Remotion-style modeling) | Translate the Motion Spec into Declarative Motion IR and choose the ASS compilation strategy | Motion Spec, `scene.json`, Vietnamese text/font metrics | Updated `motion_graph` in `scene.json` or generator config for `motion_studio.py compile` | Never hand-edit hundreds of baked FBF lines or mix singing clocks with intro clocks |
| **3. Executor / Compiler** | Compile IR into a candidate `.ass`, render via `libass` at key frames, and assemble comparison sheets | `scene.json` / generator, `libass_render.py`, `visual_evidence.py` | `candidate.ass`, composite contact sheets, 1:1 native crops, and RGBA diffs | Never claim "matched" merely because a script returned `exit 0` or the ASS parses cleanly |
| **4. Perceptual Critic / Verifier** (Adversarial Visual Judge) | Inspect composite sheets + native crops, score 5 independent axes, identify the **Dominant Discrepancy**, and decide advance vs. rollback | `sheet.png`, native crops, `scene.json`, prior round history | `critic_verdict` on 5 axes, updated `iteration_history` and `falsified_hypotheses` | Never approve from tiny thumbnails or allow multi-axis edits that obscure root cause |

## 2. 4-Step Video Reverse Engineering Workflow

When tasked with replacing moving/deforming original on-screen text (or matching a reference effect) so translated text matches seamlessly:

### Step RE-1 — Temporal, Cadence & Phase Discovery
1. **Coarse-to-Fine Phase Seeking**:
   - Run `video_frames.py --range <start> <end> --step <k>` to build a sparse contact sheet covering the object's full lifespan.
   - Around every suspected event (appearance, direction change, settle, flash, fade start, exit, or scene cut), extract adjacent frames to lock exact `frame_index_0based` and real `pts_ms`.
2. **Measure Actual Animation Cadence**:
   - Run `python3 scripts/motion_studio.py probe <frames.json> --roi x0 y0 x1 y1 --output work/probe.json` to measure consecutive frame variation (`frame_l1_diff`).
   - Distinguish smooth **1s (24fps)** camera pans from **2s (12fps)** / **3s (8fps)** held animation, or 1s backgrounds with 2s hand-drawn lettering. If the original holds on 2s/3s and ASS interpolates on 1s, text will slide off the artwork on hold frames.
3. **Build the Phase Table**:
   - Partition the timeline into disjoint phases: e.g., `entry_slide` $\rightarrow$ `overshoot_settle` $\rightarrow$ `steady_hold` $\rightarrow$ `highlight_pulse` $\rightarrow$ `exit_fade`. Each phase stores `[start_frame, end_frame]`, `[start_pts_ms, end_pts_ms)`, and active changing properties.

### Step RE-2 — Decouple Surface Motion from Local Animation (Motion Decoupling)
On-screen text moves due to **two independent sources**: the motion of its supporting surface in the scene ($\mathcal{T}_{\text{surface}}$) and the text's own animation on that surface ($\mathcal{T}_{\text{local}}$):
$$\mathbf{q}_{\text{screen}}(t) = \mathcal{T}_{\text{surface}}(t) \circ \mathcal{T}_{\text{local}}(t) \circ \mathbf{x}_{\text{ref}}$$

1. **Lock $\mathcal{T}_{\text{surface}}(t)$ First**:
   - Measure landmarks belonging to the **supporting object/surface** (4 sign corners, doorframe, paper edges, wall pattern—never growing or sliding letter strokes) and fit via `scripts/motion_fit.py` (`translation`, `similarity`, `affine`, or `homography`).
2. **Stabilize Background to Expose $\mathcal{T}_{\text{local}}(t)$**:
   - Pass `--track work/track.json` into `scripts/motion_studio.py probe` to warp all frames into the `reference_frame` plane.
   - Inspect in stabilized reference space: if text is stationary, $\mathcal{T}_{\text{local}} = I$ (surface tracking alone suffices); if text still scales, slides, shakes, or draws on, measure $\mathcal{T}_{\text{local}}(t)$ cleanly in reference space.

### Step RE-3 — Inverse Parameter, Easing & Photometric Recovery
On each phase $[t_0, t_1]$, normalize time $u = \frac{t - t_0}{t_1 - t_0} \in [0, 1]$ and property value $v(u) = \frac{\theta(t) - \theta(t_0)}{\theta(t_1) - \theta(t_0)}$:

1. **Curve Family Identification** via `python3 scripts/motion_studio.py fit-curve`:
   - **Linear (`linear`)**: $v(u) = u$, constant velocity $\rightarrow$ maps to `\move(x0,y0,x1,y1,t0,t1)` or `\t(t0,t1,\tag)`.
   - **Monotonic Power (`power` / ASS `accel`)**: $v(u) = u^\gamma$ ($\gamma > 1$: ease-in; $0 < \gamma < 1$: ease-out) $\rightarrow$ maps directly to `\t(t0, t1, accel, \tag)` with `accel` $= \gamma$.
   - **S-Curve (`cubic-bezier` ease-in-out)**: Zero velocity at both ends, peak in the middle. A single ASS `\t` only has monotonic `accel` and **cannot** represent an S-curve accurately $\rightarrow$ split at inflection point $u^*$ into 2–4 piecewise `\t` segments, or bake FBF when paired with non-linear `\pos`.
   - **Overshoot / Damped Spring (`spring` / `overshoot`)**: $v(u)$ exceeds $1.0$ at $u_{\text{peak}}$ then settles to $1.0$ $\rightarrow$ split at derivative extrema ($v'(u) = 0$) into separate `\t` segments (e.g., segment 1: $0 \to 1.12$ with `accel` $< 1$; segment 2: $1.12 \to 1.0$ with `accel` $> 1$), or emit cadence-locked FBF.
   - **Stepped Hold (`step` / `hold`)**: Constant for $k$ frames then jumps $\rightarrow$ emit discrete events aligned to hold boundaries.
2. **Inverse Photometrics**:
   - **Color & Opacity (`c`, `alpha`)**: Sample the opaque core for foreground $F$ and adjacent background $B$; solve $C(t) = \alpha(t) F + (1 - \alpha(t)) B$ across fade frames to recover true $\alpha(t)$ (distinguishing linear `\fad` from non-linear fades or color-grade shifts).
   - **Blur & Motion Smear (`blur`, `fscx/fscy`, `underlay`)**: Measure edge transition width (`edge_spread_px` in `probe`). Uniform widening across all directions (camera out-of-focus) $\rightarrow$ increase `\blur`. Smearing strictly along velocity vector $(\Delta x, \Delta y)$ while perpendicular edges stay crisp $\rightarrow$ **directional motion blur**; model with velocity-offset underlay layers or axis-aligned scaling rather than isotropic `\blur` that mushes the glyphs.

### Step RE-4 — Translation Retargeting & Compilation
1. **Reference-Plane Semantic Anchoring**:
   - Vietnamese text often differs in length and ascender/descender height (diacritics + tone marks) from source JP/EN text.
   - Place Vietnamese text on `reference_frame` and measure its **actual rendered ink bounding box** via `libass_render.py` (never rely on theoretical font metrics).
   - Align ink center or design alignment edge to the original text on the reference plane, then apply $\mathcal{T}_{\text{surface}}(t) \circ \mathcal{T}_{\text{local}}(t)$.
2. **Declarative Motion Compilation (`motion_studio.py compile`)**:
   - Never hand-compute FBF lines or copy-paste `\t`/`\fad`. Feed the spec to the compiler so it converts **Global Video PTS Clock** to **Event-Relative Clock** ($t_{\text{rel}} = t_{\text{abs}} - \text{Start}_i$).
   - For FBF output, all `alpha`, `blur`, `color`, `scale`, and `rotation` curves are **evaluated at frame $i$'s exact PTS**, eliminating the classic bug where every 42ms FBF event restarts `\fad(850,0)` or `\t` from zero.

## 3. Declarative Motion IR (Remotion Mindset for ASS)

Inspired by Remotion's frame-pure functions (`useCurrentFrame()`, `interpolate()`, `spring()`) and After Effects scene graphs, complex effects in `ass-studio` are modeled in 4 declarative blocks before emitting ASS lines:

1. **`clocks` (Dual-Clock System)**:
   - `timeline_clock`: Bound to video `pts_ms` and camera/object phase milestones.
   - `content_clock`: Bound to immutable absolute syllable/lyric onsets `[sung_start_i, sung_end_i)` or approved dialogue timestamps.
   - Invariant: Adjusting `intro`/`outro` on `timeline_clock` reshapes lead-in/out curves only and never shifts `content_clock`. Every syllable $i$ must satisfy $t_{\text{settled}, i} \le \text{sung\_start}_i$.
2. **`layer_dag` (Directed Layer Graph)**:
   - Explicit nodes: `mask_bg` (Layer $L_0$) $\rightarrow$ `ambient_glow` ($L_1$) $\rightarrow$ `border_stroke` ($L_2$, split so trailing glyph borders never overlap preceding glyph fills) $\rightarrow$ `base_fill` ($L_3$) $\rightarrow$ `active_highlight` ($L_4$) $\rightarrow$ `foreground_occluder_clip` (dependency edge clipping lower layers).
3. **`tracks` & `curves` (Parameter Modulators)**:
   - Define every animated property declaratively:
     ```json
     {
       "property": "fscx",
       "clock": "timeline",
       "keyframes": [
         {"time_ms": 1000, "value": 140.0},
         {"time_ms": 1250, "value": 96.0, "easing": {"type": "power", "gamma": 0.45}},
         {"time_ms": 1380, "value": 100.0, "easing": {"type": "power", "gamma": 1.8}}
       ]
     }
     ```
4. **`compilation_policy` (ASS Emission Strategy)**:
   - `native_tags`: Prefer for mild planar motion (translation/similarity) when all curves fit native `\t` properties (scale, rotation, alpha, blur, color, rectangular clip) with modest segment count.
   - `hybrid_multi_segment`: Split a long event into $K$ segments at inflection points or chain `\t(t1,t2,accel,...)` on one event.
   - `baked_fbf`: Auto-activate for strong 3D homography, non-linear `\pos` paths (since `\move` is strictly linear and `\pos` cannot animate inside `\t`), or frame-deforming vector `\clip`/`\p1`.

## 4. Hierarchical Convergence & 5-Axis Perceptual Critic Protocol

To prevent circular tweaking (breaking prior passes or masking tracking drift with heavy blur/borders), refinement loops enforce two ironclad rules:

### Rule 1: Hierarchical Coordinate Descent
Unlock tier $k+1$ only after tier $k$ reaches `accepted`:
- **Tier 1 — Temporal & Phase Boundaries**: Start/end frames, cuts, cadence, and phase transitions.
- **Tier 2 — Surface Geometry & Reference Anchor**: Anchor position, scale, rotation, and planar perspective (`track.json` + reference placement).
- **Tier 3 — Glyph Layout, Typography & Masking**: Vietnamese font, diacritics, letter/line spacing, cover mask, and occluder clips.
- **Tier 4 — Local Animation & Easing Curves**: Slide amplitude, bounce/settle, karaoke highlight rhythm, stroke draw-on.
- **Tier 5 — Photometric Blend & Render Budget**: Grade-matched color, `\alpha`, `\blur`/glow, and bitmap/cache footprint.

**No Cross-Tier Masking**: Never tweak Tier 5 (`\blur`, `\bord`, `\alpha`) to hide unresolved Tier 2 errors (tracking drift) or Tier 3 errors (undersized cover mask leaking original text).

### Rule 2: 5-Axis Perceptual Critic Rubric & Anti-Regression
After every candidate render, switch to **Perceptual Critic**, open `sheet.png` and 1:1 native crops, and record scores in `scene.json`:
1. `spatial_alignment`: Center, 4-corner, baseline, and perspective convergence across start/mid/end/extrema.
2. `temporal_easing`: Boundary frame accuracy, cadence lock, and acceleration/settle feel at phase transitions.
3. `mask_occlusion`: Zero original-text leakage throughout fades; zero antialias seams between shape pieces; zero foreground overlap.
4. `photometric_blend`: Color harmony, contrast, and edge softness matched to co-planar raw details under the same optics.
5. `vietnamese_typography`: Crisp Vietnamese diacritics, zero silent font fallback, zero fused strokes or neighboring-border bleed.

If a revision fails to reduce the target discrepancy or regresses any `accepted` axis:
- **Roll back immediately** to the latest `accepted` snapshot.
- Log the hypothesis and concrete failure reason into `falsified_hypotheses` in `scene.json` so subsequent turns or handoff subagents never repeat it.
