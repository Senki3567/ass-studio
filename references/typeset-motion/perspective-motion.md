# Perspective Tracking: From Evidence to Final Render

Read this when text must stick to a surface across camera motion, when the center aligns but size/perspective drifts, when layers slip relative to each other, or when re-anchoring on an approved track. Applies to signboards, paper, screens, walls, and other planes—independent of any specific shot or preset.

This guide complements decision-making in [visual-reasoning.md](visual-reasoning.md) without replacing the measurement pipeline in [typesetting-tracking.md](typesetting-tracking.md). Read only the sections relevant to the current defect; never force a pure-translation sign through a full projective workflow.

## 0. Native MCP Tracking & Verification Escalation

Match the tracking engine to the shot's true degrees of freedom instead of hand-coding trackers or forcing planar homographies onto every shot (pull exact command sequences via `python3 scripts/craft_bridge.py recipe <task> --compact`):

| Shot Motion Class | Optimal Native MCP Route | Bridge / Verification Handoff |
|---|---|---|
| **Static perspective board / simple 2D plane** | **HikariSub** (`hikari_typeset_verify`: `visual_solve_perspective`, `typeset_perspective`) | Atomic `typeset_check` → `document_apply` → `media_burn_clip` (no need to open a compositor). |
| **Rigid 4-corner planar board under camera motion** | **EffectCraft** (`perspective_track`: `track.motion` / `track.mask` corner-pin) | `craft_bridge.py extract-cornerpin` (or `motion_fit.py` CSV when headless) → inject via **HikariSub** `motion_apply_tracking`. |
| **3D camera dolly / orbit with depth parallax** | **EffectCraft** (`ec_camera_3d_solve`: `track.camera`) or Blender camera track | `craft_bridge.py extract-keyframes` → verify residual spread across depths before emitting ASS 3D / baked shapes. |
| **Non-rigid / bending paper / swaying cloth** | **EffectCraft** (`ec_puppet_warp_rig`: `puppet.*` + `paths.pointsFollowNulls`) | Never force a single planar homography when regional residuals bend; use puppet/null rig or `surface_warp.py` ([non-rigid-surface-warp.md](non-rigid-surface-warp.md)). |
| **Foreground anime character passing over tracked sign** | **EffectCraft** (`ec_object_matte_clip`) or **PhotoCraft** (`pc_subject_clip`) → **Lineart-First `C(s)`** | Keep occluder track completely separate from plane `H`; lock ink centerline via `object_clip.py segment --lineart-first --recess-px 1.0` ([fbf-object-clip.md](fbf-object-clip.md)). |
| **Pre-batch Photometric & Geometry Lock** | **EffectCraft** (`scopes.analyze` + ~700ms GPU `render_frame`) · **HikariSub** (`typeset_check`) | Run `craft_bridge.py render-compare` (Dual-Diff against `libass`) on start/mid/extrema before batch-emitting FBF lines. |

## 1. Establish What Must Stay Fixed Relative to What

Distinguish scene-locked text, screen-locked graphics, and text with independent local animation on a moving surface. A constant screen-space offset suits screen-locked graphics; on scene-locked signs it causes drift whenever the camera pans, rotates, or zooms.

Choose the surface model before choosing a tracker. A homography maps two views of a rigid plane under an ideal pinhole camera. Depth parallax, curved surfaces, bending paper, rolling shutter, or strong lens distortion can violate a single homography. If residuals vary systematically by region, question the planar assumption and segment the surface or switch to a deformable/3D model when data supports it—never add parameters blindly to hide a wrong assumption.

Log concisely: source/hash; frame range and PTS; target object/surface; native resolution and ASS mapping; reference-frame design; locked parts; and open unknowns. The reference frame is a clear authoring coordinate frame, not necessarily the first or last frame. If the user approved a specific frame, preserve it unless asked to change it.

## 2. Select Observations That Can Discriminate Errors

| Observation | What It Constrains | What It Cannot Prove Alone |
|---|---|---|
| Single center / point | Position of that point | Width, height, roll, shear, foreshortening |
| Two long edges at multiple heights | Horizontal envelope, convergence, edge slope | Vertical position along the plane without vertical landmarks |
| Corners & distributed surface texture | Over-constrained geometric transform | Font/glyph quality or photometric blend |
| Distinct interior strokes/details | Correspondence, axial shifts, local scale | Full plane if details cluster in one corner |
| Foreground occluder edge | Occlusion & layer ordering | Motion of the occluded plane |

Avoid ambiguous correspondences on repeating patterns or neighboring objects. Tightly clustered points can yield near-zero training error while extrapolating badly across the rest of the sign. Spread landmarks across the text region and hold out independent check points; if a corner is obscured, measure visible features instead of inventing exact corner coordinates.

Sample to catch change: start/mid/end, scale/angle extrema, direction reversals, focus transitions, both sides of occlusions, and splices. After sparse sampling, add frames wherever the model remains uncertain. Checking only a few clean frames never proves the whole trajectory.

## 3. Select the Model from Residuals, Not Effect Names

Escalate `translation → similarity → affine → projective` only as residuals demand. Minimum non-degenerate correspondences are 1/2/3/4 respectively; the minimum count solves the fit but provides zero validation. See landmark spread and held-out error in [typesetting-tracking.md](typesetting-tracking.md).

| Post-Render Symptom | Hypothesis to Test | Discriminating Check |
|---|---|---|
| Whole group shifts by one constant vector | Offset, timestamp, or crop conversion bug | Compare native landmarks at exact PTS before touching font |
| Center holds, edges expand/contract symmetrically | Scale or width/height error | Compare edges and landmark distances, not centroid alone |
| One side matches, opposite drifts; error varies by height | Shear, perspective, or wrong plane | Check points across multiple regions and heights |
| Mask/shape holds, glyphs drift | Local→screen, pivot, shaping, or tag model bug | Render real glyphs from the same source, isolated from mask |
| Error grows steadily then jumps after occlusion | Drift accumulation or identity swap | Re-register against reference and pre/post-occlusion landmarks |
| Fitted size shifts when only grade/blur changes | Geometry absorbing appearance change | Lock geometry, normalize contrast, or track stable edges |

Screen-space horizontal and vertical scales can vary independently; never force 1:1 scale if data contradicts it. Conversely, sparse data is not license for unconstrained anisotropic distortion. Validate higher-DOF models on held-out points and in-between frames, not merely lower training residuals.

Prefer absolute constraints back to the reference frame; frame-to-frame chaining bridges gaps but accumulates drift. After cuts, plane changes, or tracking loss, start a fresh segment/correspondence set. Tag every frame as `measured`, `interpolated`, or `extrapolated` and flag low-confidence spans. Interpolate only within coherent motion phases; smoothing must separate tracker noise from real camera shake rather than flattening everything.

## 4. One Shared Transform for Co-Planar Components

Pick and document one convention—e.g., column vectors `q_f ∼ H_f x_ref`, where `H` maps reference→frame followed by homogeneous division. Never invert matrices by guesswork. Convert crop/resize/SAR/PlayRes once with verification; `motion_fit.py` takes native pixels, never thumbnail coordinates.

Text, cover mask, border, shadow, and clip may originate in different coordinate systems. Bring all **co-planar** components into the shared reference frame before applying `H`. Split motions only when components genuinely move independently; an occluder mask on a separate foreground object requires its own track. Check all four sides and interior alignment, not just overlapping centroids.

Two representations to weigh per shot:

- **Native ASS:** preserves editable font/layout using `\pos`/`\fscx`/`\fscy`/`\frz`/`\fax`/`\frx`/`\fry` when the renderer reproduces the geometry. Verify `\an`, `\org`, drawing scale, and transform order by rendering the actual glyphs. Never copy matrix entries into independent tags or stack 3D angles on top of perspective-compensated scale without checking double-counting.
- **Baked Geometry:** when native tags cannot keep layers locked, extract the reference silhouette from the approved renderer/font/tags, transform contours to reference screen space, and project all layers together. Preserve editable sources and component→event mappings. Never feed untransformed local drawing coordinates directly into a screen-space `H`. Preserve holes/winding and scale properly for `\pN` output.

Neither ban `\frx`/`\fry` universally nor treat them as an arbitrary homography emitter. Baked contours can differ from hinted font rasterization at other scales; test at the anchor and target scales before replacing a baseline. When sampling curves to polygons, set density from screen-space error across the entire trajectory, not just the reference frame.

Before emitting a full shot, test known corners and real glyphs on a few maximally distinct frames. Verify identity at the reference frame, matrix direction, scale, and pivot. Near-zero homogeneous denominators, face flips, or self-intersecting quads must be investigated before batch generation.

### 3D Flip Direction Probe (`\fry` / `\frx`)

During a 3D flip across edge-on (`±90°`/`270°`), checking centroids or bounding boxes easily misses a reversed spin direction because projections look symmetric at `0°/180°` and collapse to a thin line at `90°`. Probe signed edge-length differences on **both halves** of the flip (before and after passing edge-on):

- **`\fry` (horizontal flip around Y):** measure sign of `h_L - h_R` (left edge height minus right edge height).
- **`\frx` (vertical flip around X):** measure sign of `w_T - w_B` (top edge width minus bottom edge width).

Match the sign sequence between raw footage and `libass` render on both halves to lock spin direction (e.g., `\fry180 → 270` then `-90 → 0` instead of `\fry180 → 90 → 0`). If the sign flips on either half, fix the angle sign/branch rather than compensating with `\fscx`/`\fscy`.

## 5. Decouple Geometry from Color & Sharpness

First locate a reference detail **on the same plane or under the same optics** with observable edges/texture across time. Color and sharpness from a different depth or material are not valid references for the sign. Use the reference to gauge relative change; original hand-drawn ink and replacement fonts have different intrinsic stroke weight and softness.

Lock reliable geometry first, tune appearance next, then re-check geometry. Fit jointly only when data cleanly separates variables. If changing blur pushes the fitter to alter scale/offset to cut loss, the problem is under-constrained. Solutions hitting bounds, low-contrast spans, or near-equivalent optima must stay labeled uncertain.

**Sharpness:** distinguish optical defocus, directional motion blur, artwork softness, and AA/rasterization. Compare edge profiles, stroke width, contrast, and legibility at both 1:1 native crop and real viewing scale; thin strokes need different blur than thick strokes to blend. `\blur` is a renderer parameter, not raw pixel sigma—calibrate on the actual pipeline when mapping. Blur ramps over time/zoom are candidate models that must pass observed milestones, especially near camera settle. Never use blur to hide position/size errors.

**Color & Grade:** compare regions of matching material, avoiding specular highlights, occluders, or frame-varying textures. One pixel or dark patch does not define a full-luminance grade; extrapolating from dark text onto a bright background can make cover patches pop out. Preserve approved endpoints and fit only data-supported shifts; verify across multiple luminance levels when applying one transform to multiple materials. Composited raw pixels do not uniquely determine foreground color and alpha.

Inspect every sharpness transition, not just start and end. Correct geometry that still "pops out" may stem from cover patch, contrast, saturation, opacity, blur footprint, or shadow; toggle one component at a time to isolate rather than tweaking everything together. When core and motion trail behave differently, test splitting layers if supported by data—watch for unintended stroke thickening.

## 6. Re-Anchoring on an Approved Track

Distinguish repositioning the design **on the reference plane** from shifting graphics **in screen space**. When re-anchoring is requested, create a new source revision changing only placement; keep font, size, and appearance locked unless asked otherwise. Prior anchor approval never blocks a new user request.

Given `H` (reference→frame), existing screen-space correction `A`, and desired reference-plane shift `TΔ`:

```text
Before:      q ∼ A H x
Re-anchored: q_new ∼ A H TΔ x
Baked q:     q_new ∼ (A H TΔ H⁻¹ A⁻¹) q
```

Multiply right-to-left and divide homogeneously at the end. The baked formula requires invertible `A` and `H`; for non-linear corrections, apply the corresponding inverse map or regenerate from source. Editing reference placement and regenerating through the same track is far less error-prone. Shifting by constant screen pixels across all frames is valid only for explicit screen-space shifts or pure translation.

If the target is "centered on frame N," specify which center: panel, visible glyph bbox, or design anchor—solve the reference displacement from the projected geometry at frame N rather than assuming `\pos` or font metrics equal visual center. For native tags, shifting `\pos` may also require shifting `\org` and clips; verify in the renderer instead of editing `\pos` alone.

## 7. Timing & Trajectory Acceptance

Use 0-based native frame indices with real PTS, mapped to the ASS clock via a verified offset. FBF events must cover display timestamps under the pipeline's `[start, end)` convention. Because ASS quantizes to centiseconds, verify active events at every target PTS and on immediately adjacent frames before/after the span—never assume `frame/fps` or event counts guarantee accuracy. High-FPS footage can exceed centisecond resolution.

All co-planar layers must share one camera/phase clock; ongoing fades/animations must never restart on each FBF event. Verify native↔drawing handoffs, mask/text sync, and hold spans. See [geometry-animation.md](geometry-animation.md) for animation clocks.

Separate what each check actually proves:

| Check | Proves | Does Not Prove |
|---|---|---|
| Fit residual + held-out points | Model fits measured observations at checked regions/times | Real glyphs/renders or unmeasured frames |
| EffectCraft GPU Dual-Diff (`render-compare`) / HikariSub `typeset_check` | Pixel delta between reference compositor and `libass` on checked frames | Uninspected frames, temporal jitter, or 6×–10× anime seam halos |
| Real-glyph composite over raw (2× signs; 6×–10× anime `\iclip` seams) | Placement, perspective, cel-ink uniformity, and appearance on inspected frames | Uninspected frames |
| Pre/post-optimization RGBA diff | Visual parity with baseline on rendered set | That baseline matched footage |
| Integration field diff | Structural/event edits stayed in scope | That inherited fonts/styles still render identically |
| Paired benchmark | Cost on measured setup and timestamps | All players/machines or full-video playback |

Inspect start/mid/end, extrema, and splice neighbors; if full-trajectory accuracy is requested, cover the full interval and state which frames were checked numerically vs. visually. Pair 1:1 native crops (sharpness/offset) with wider context (balance/blending); upscaled thumbnails cannot replace either.

## 8. Optimization & Master Integration

Lock visuals before optimizing representation. Lowering coordinate precision, shifting local origins, simplifying contours, reusing shapes/fonts, or converting FBF to native are all conditional candidates. Preserve extrema, bbox, layout, and holes; small tolerances or fewer vertices do not guarantee identical rasterization. See [render-performance.md](../qc-delivery/render-performance.md) for profiling and selection.

Integrate by identity/role/source mapping—never select all active lines in a time window and overwrite them. When asked to comment out the old version and place the new build in a fold directly underneath, preserve the old payload, use the file's real fold/extradata mechanism, and allocate unique IDs. Never carry style names, fold numbers, or frame ranges from another project.

Switching to a master file's shared style can alter un-overridden attributes (font, size, margins, border, color). Re-render the **integrated master**, inspect overlapping regions, and diff out-of-scope lines; standalone parity is insufficient. Follow backup/hash guards and post-write verification in [full-scale-series-production.md](../qc-delivery/full-scale-series-production.md).

## When Stuck or Switching Models

Write a readable checkpoint: active question; inputs/hashes; frame/PTS range; measurement source & confidence; tested models & residuals; active source/generator; inspected renders; locked parts; open defects; and next test. Label every parameter with name, units, coordinate space, and provenance (`measured`, `fitted`, or `authoring`)—never bare anonymous numbers.

Hand the next model the problem and artifacts and require evidence before changing models. When repeated tweaks fail to improve the same symptom on rendered frames, step back and audit correspondence, timing, coordinate conversion, or model class—never tweak numbers randomly or mask errors with blur. This workflow structures data-driven reasoning; it does not guarantee every model can measure pixels accurately on its own.
