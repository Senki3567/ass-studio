# Shapes, Clips, Splits & Effect Clocks

Read this when trimming outlines against clips, converting fonts to drawings, tracking multi-part signs, or combining FBF and native animations. Related references: [agent-motion-architecture.md](agent-motion-architecture.md), [typesetting-tracking.md](typesetting-tracking.md), [font-reconstruction.md](../fonts/font-reconstruction.md).

## 0. Complexity-Based Strategy Matrix (Agent-First)

| Geometry / Animation Type | Recommended Minimal Strategy | Mandatory Acceptance Gate |
|---|---|---|
| **Static simple frames/patches/cuts** (rectangular board, wall corner, static hair strand) | Run `sign_cover.py probe` / `reconstruct` (cover) or `sign_cover.py snap-mask --mode iclip` (occluder edge), or native `photocraft` `select.toWorkPath` / `vectorcraft` / `hikarisub` `node.trace_image` (`ruler-crop` = debug fallback only) | `preview-burn --diagnose --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png` |
| **Analytical transforms / Booleans on glyphs or SVG** | Use `shape_ops.py` (`boolean`, `offset`, `stroke-to-outline`) or `craft_bridge.py svg-to-ass`; normalize origin to `[0..w]×[0..h]` for `\an5` | Inspect `qa_2x.png` at Vietnamese diacritics, counters, and cut seams |
| **Multi-phase animations / long FBF** | Compile via `motion_studio.py compile` (absolute PTS clock, CFR midpoint boundaries) instead of copy-pasting `\t`/`\fad` | `seam-check` at phase boundaries + `qa_2x.png` at start/mid/end |

## Trimming Shapes Against Clips ("Shape Clipper")

"Shape clipper" can mean either adding a `\clip` tag or analytically trimming the vector contour itself to drop the tag. Confirm from the request; if contour trimming is requested, adding `\clip` does not complete the task.

Transform both outline and clip into the same coordinate space before Boolean intersection: font units → layout advances → drawing scale → anchor/position/transform → screen space. Rectangular clips, vector clips, and inverse clips require proper intersection/difference; never intersect screen-space clips against untransformed local outlines. With `\frx`/`\fry` perspective, simple `\pos` translation is insufficient.

Prefer analytical curve/Boolean libraries. If flattening Béziers to polygons, set tolerance from target screen-space error, preserve holes and winding/fill rules, drop degenerate segments, and verify contour orientation. Vertex counts can spike—measure byte size and silhouette parity before/after. Keep exact shape paths for the final candidate; never simplify with unverified thresholds.

In two-sided splits, the moving raw/screen clip boundary can differ from each half's local clip. Lay out the full phrase around one shared center, trim both halves along the exact cut line, and apply separate tracks to each half. Never infer motion from spaces or font advances. Track raw wipe edges/landmarks and visible regions, including glyphs straddling the cut line.

The frame viewport already clips out-of-frame content: retain extra clips only for real wipes or occlusion. An inset clip can silently shave strokes instead of merely "optimizing." Applying `\blur` after silhouette trimming bleeds differently than clipping after blur; inspect composites along the cut seam and never promise pixel-identity from a Boolean op.

Compare font render, clipped shape, and trimmed shape on the same frame and renderer. Check counters, Vietnamese diacritics, cut seams, frame corners, blur, and position across the full trajectory. Strip only tags that were genuinely baked; preserve timing, colors, blur, and phases from the approved baseline.

### Geometric Invariants When Baking Drawings & Masks

- **Analytical-First (vector/Boolean before raster `findContours`):** whenever a vector source exists (glyph/SVG/drawing), prefer analytical transforms and Booleans (e.g., optional `shapely` with `orient(poly, sign=1.0)` to enforce outer/hole winding) over rasterizing and running `cv2.findContours` + `approxPolyDP`. This preserves straight edges, prevents stair-stepping/hole drift, and drastically cuts coordinate bytes (fall back to `cv2` raster only when no vector source exists).
- **`\an5` `[0..w]×[0..h]` Invariant (`xmin = ymin = 0`):** not just negative coordinates—**any** non-zero origin `(xmin, ymin) != (0, 0)` (positive or negative) causes `libass` to shift an `\an5` drawing by `(xmin * sx, ymin * sy)` (where `sx = fscx/100`, `sy = fscy/100`). Always normalize every `\p>0` drawing to `[0..w]×[0..h]` (`xmin == 0`, `ymin == 0`) and fold the offset `(bx, by)` into `\pos`.
- **Consistent `\pos(0,0)` When Baking:** never bake coordinates conditionally (e.g., baking only when `|ang| > 0.035°` while leaving `\pos(dx, dy)` on other frames), which introduces subpixel jumps between adjacent frames. Once coordinates are baked to screen space, keep `\pos(0,0)` uniformly across the entire sequence.
- **Avoid 2× Mask Drift:** never render an ASS mask at 2× resolution (e.g., `3840x2160`) to apply to a `1920x1080` target, because 3D projection and `libass` subpixel layout can diverge from target `PlayRes`. Render at exact target `PlayRes` first, then bilinear-upscale the alpha channel (e.g., 2×) before thresholding if smoother contours are needed.

## Building Animations from Briefs or References (Declarative Motion IR)

Define meaningful effect phases: anticipation/entry, settle, emphasis, hold, state transition, and exit (not every effect needs all phases). For each component, pick the properties that actually change (shape/position/scale/alpha/color/blur/clip), absolute timestamps, and endpoint states. Words like "bounce," "dissolve," or "wipe" do not uniquely specify trajectory, layer count, or easing.

When matching reference video, run `python3 scripts/motion_studio.py probe` first to extract event order, cadence (1s/2s/3s), and silhouette rhythm, then run `python3 scripts/motion_studio.py fit-curve` to recover curve families (`linear`, `power`/`accel`, `cubic-bezier`, `spring`, `step`). For original designs, prototype one minimal mechanism matching the brief and verify readability. Choose native tags, shape pieces, clip bands, or FBF according to the transform type; keep the simplest mechanism that faithfully expresses the motion. Verify renderer support for every animated tag—not all overrides animate inside `\t`. [Aegisub tags](https://aegisub.org/docs/latest/ass_tags/).

When an effect misfires, lock passing phases and mute layers/transforms one by one on a candidate. Check tag order, initial state, time overlaps, and event-relative clocks. When multiple `\t` tags target the same property, inspect the overlap frame—adjacent transforms do not automatically form a smooth curve. Tune easing only after endpoints, deadlines, and units are verified.

To keep generators/compilers prompt-editable, separate design parameters (amplitude, duration, density, seed, palette) from source data (lyrics, onsets, approved glyph/layout) in `scene.json` (`motion_graph`). Test modifying one parameter and swapping short/long/diacritic text to confirm regeneration does not overfit the initial sample. Acceptance requires right mechanism, legibility, accurate timestamps, and intact locked parts; see [scene-contract.md](../core/scene-contract.md).

### Layer Graph & Curves Before Emitting Hundreds of Events

Model every output layer as a `layer_dag` node recording glyph/shape source, alpha/blur/border blending, z-order, active phases, and motion/mask dependencies. Record edges ("occludes", "inherits transform", "shares clock", "derived from"). This catches glow outliving fill, particles pivoting differently from text, masks clipping foreground elements, or orphaned generated layers.

Store endpoints and progression functions separately for animated properties. Native `\t` supports power acceleration (`accel` $= \gamma$ for $u^\gamma$) but cannot directly represent S-curves (`cubic-bezier`) or `spring` overshoot; use `scripts/motion_studio.py fit-curve` or `compile` to approximate via multi-segment `\t` or cadence-locked FBF, then inspect splice frames. Never force "bounce/back/elastic" if the reference settles cleanly without overshoot.

When reverse-engineering from reference video, separate camera/object motion ($\mathcal{T}_{\text{surface}}$) from local text animation ($\mathcal{T}_{\text{local}}$) using background landmarks (`motion_studio.py probe --track track.json`) or settled phases. If separation is ambiguous, record competing hypotheses and run a discriminating test (e.g., locked surface track vs. independent local drift). Never bake both together and label the composite as surface motion.

## Split Halves & Multi-Layer Composition

A sign may combine global camera motion with independent per-piece motion: compose transforms in the measured order. Track left/right halves or text/box separately when their motions diverge—never fit one shared bounding box and extrapolate to the whole sign.

If the user anchored at the final frame, preserve geometry at that frame and propagate tracking backward; if anchored at the start, preserve the start. When re-anchoring is requested, update placement on the reference plane and propagate through the track (see compose/reanchor rules in [perspective-motion.md](perspective-motion.md)). Never shift the anchor to a mid-frame for convenience and drift an approved layout. Co-planar pieces and masks must share identical native PTS and motion models.

## FBF Must Never Restart Fades or Transforms

ASS time tags are relative to the **containing event's `Start`**. Splitting an event into per-frame events while copying `\fad`/`\t` verbatim restarts the animation on every frame. Keep curves on the global video PTS clock and compile via `python3 scripts/motion_studio.py compile`: for frame event $i$ spanning `[Start_i, End_i)`, the compiler evaluates global curves at exact frame PTS or converts absolute milestones to `T_boundary - Start_i`. If negative or out-of-range offsets are needed, test the target renderer or bake values rather than assuming clamping behavior.

An 850 ms fade on the original line does not mean every 42 ms FBF event fades for 850 ms from zero. Evaluate alpha from the global curve at real PTS (computed by `motion_studio.py compile`) and emit constant values or verified native segments. Offset-adjusted `\fade` can work when verified, but no single tag string fits every FBF slice. Native karaoke interactions anchored to `Start` must also be checked per [karaoke-design.md](../karaoke/karaoke-design.md).

Maintain an independent phase table: shake settle, stroke completion, box fill, inversion, blur pulse, exit. Milestones may differ; continuing stroke growth does not justify ongoing shake after the phrase settles. When asked to "remove stroke overshoot," keep approved reveal curves and slide spans intact and strip only the overshoot/retract phase—never rebuild the whole effect for a targeted tweak.

**CFR Midpoint FBF Boundaries `(k ± 0.5)/FPS` & `>= 15 ms` PTS Margin:** because ASS quantizes timestamps to centiseconds (`10 ms`), place every FBF cue at CFR midpoints `[(k - 0.5)/FPS, (k + 0.5)/FPS)` rounded to centiseconds, and verify that both `Start` and `End` maintain a `>= 15 ms` safety margin from frame `k`'s real PTS (at 23.976/24 fps) to prevent 1-frame flickers, gaps, or rounding misalignment.

## Extrapolating Through Blurred Regions

Measure tracks on sharp frames and fit a model to extrapolate into blurred/faded frames. Label extrapolated spans with confidence intervals. If fixed background edges/frames remain visible, measure background motion and sign-to-frame relation on clear segments to constrain extrapolation instead of freezing text during fades.

Blur-ins often combine angled translation, scale, and rotation; a single `\t(\blur...)` cannot reproduce all of them. Distinguish base softness, directional blur (measured via `edge_spread_x` vs. `edge_spread_y` in `motion_studio.py probe`), stroke core, and motion-only underlays. Inspect frames before/after pulses and box fills to avoid lingering underlays thickening or muddying the text. Document measured models vs. design choices—never invent bounce or jitter when raw footage only translates cleanly.

## `libass` Auto-Close Trap & Draw-On / Smoothing Formulas

- **`libass` Auto-Close Trap on Open `\p1`**: `libass.so.9` (0.17.1) **automatically closes a chord** from the last vertex back to the first vertex on open polylines (`\p1` + `\1a&HFF&\bordW`). For *stroke draw-on* effects, **never** use open polylines—use a **double-back spine** (trace forward then reverse back to start) or a **closed ribbon polygon** (`\bord0`).
- **FPS-Independent Smoothing**: `x += (target - x) * (1 - exp(-λ * dt))` (safe across VFR and 23.976/29.97/60fps conversions).
- **Deterministic RNG & Seamless Loops**: every procedural generator must be a pure function `f(seed, item_idx, frame_idx)` (no rolling state) so partial re-renders stay identical; for seamless loops of period $P$, lock `freq = k / P` (`loop_period_s`).
- **Inertial Overshoot & Directional Motion Blur**: overshoot anchored at `t_arrive` follows `offset(t) = v · A · sin(2πft) · exp(-d·t)` with $A = 1/(2\pi f)$ [in **seconds**] to preserve $C^1$ velocity continuity; when displacement exceeds `> 1.5% PlayResX / frame`, prefer a directional underlay over increasing isotropic `\blur`.
