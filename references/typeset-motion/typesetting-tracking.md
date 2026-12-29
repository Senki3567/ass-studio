# Sign Typesetting & Footage-Driven Tracking

When rebuilding a measurement workflow from scratch or breaking out of guesswork parameter loops, read [visual-reasoning.md](visual-reasoning.md). Once landmarks are collected across frames, see the transform fitting section (`motion_fit.py`) below; [scene-contract.md](../core/scene-contract.md) tracks source mappings for follow-up edits.

## 0. Optimal-App Stage Routing (MCP-First Before Python/FFmpeg)

Before writing custom Python/FFmpeg glue or hand-tuning tags blindly, check connected native MCP apps (`python3 scripts/craft_bridge.py check --compact`) and route each typesetting stage to its strongest engine (fetch exact command chains via `craft_bridge.py recipe <task> --compact`):

| Stage | Optimal Native MCP App & Recipe | How & When to Leverage (vs. Pure-Python Fallback) |
|---|---|---|
| **1. Color, BBox & Perspective Probe** | **HikariSub** (`hikari_typeset_verify`: `search_tools({"group":"visual"})` → `visual_sample_frame_color`, `visual_measure_text_bbox`, `visual_solve_perspective`) | Samples exact ASS `&HBBGGRR&` directly from the active video renderer (zero `ffmpeg` 601/709 matrix shift) and solves VT3 perspective tags from real ink bounds. Fall back to `visual_evidence.py ruler-crop` + `mpv --no-config --vo=image` when headless. |
| **2. Cleanplates & Complex Signs / Logos** | **PhotoCraft** (`pc_cleanplate_inpaint`) · **EffectCraft** (`ec_video_cleanplate`, `cleanplate_scopes`) · **VectorCraft** (`logo_trace`, `vc_clip_offset_ribbon`, `sign_3d_tracked`) | Static cleanplate → PhotoCraft `contentAwareFill`; moving camera cleanplate → EffectCraft tracked mask + temporal `layer.newContentAwareFill` + `scopes.analyze` Rec.709 floor check. Complex emblems/curved/3D signs → VectorCraft → `craft_bridge.py svg-to-ass --mode layered --emit-silhouette`. Keep trivial flat signs (`<15` vertices) in pure ASS. |
| **3. Surface & Camera Tracking** | **EffectCraft** (`perspective_track`, `ec_camera_3d_solve`, `ec_puppet_warp_rig`) → **HikariSub** (`motion_apply_tracking`) | Planar 4-corner boards → EffectCraft `track.motion`/`track.mask` → `craft_bridge.py extract-cornerpin`; 3D dolly/parallax → `ec_camera_3d_solve`; deforming cloth/paper → `ec_puppet_warp_rig` (or `surface_warp.py`). Use `motion_fit.py` CSV when working from manual/headless landmarks. |
| **4. Anime Character Occlusion (`\iclip`)** | **PhotoCraft** (`pc_subject_clip`, `pc_channel_border_isolate`) or **EffectCraft** (`ec_object_matte_clip`, `occlusion_roto`) → **Lineart-First `C(s)`** | Never trust soft matting edges directly (`±1–3 px` non-uniform drift) or paint outlines over drifted masks (causes double-line splitting). Feed coarse masks into `object_clip.py segment --lineart-first --recess-px 1.0 --emit-outline-ribbon` so `\iclip` and optional tiled `320×320` Layer 6 outline ribbon derive from one ink centerline `C(s)` ([fbf-object-clip.md](fbf-object-clip.md)). |
| **5. Atomic Render-Check & Dual-Diff** | **HikariSub** (`typeset_check` → `document_apply` → `media_burn_clip`) · **EffectCraft** (`render_frame` → `craft_bridge.py render-compare`) | Validate Frame 0 + extrema with atomic ink diff *before* batch-emitting FBF lines. For anime character clips, escalate visual QA to **6×–10× native zoom** around contact seams alongside `object_clip.py qa` `lineart_uniformity_summary`. |

See [hikarisub-integration.md](hikarisub-integration.md) and [craft-apps-integration.md](craft-apps-integration.md) for full tool groups and cross-app handoffs.

## From Footage to Design

Understand the sign's role: in-world board, credit, phone screen, title card, or decorative graphic. Lock legible copy and visual hierarchy; choose fonts by stroke anatomy, width, weight, and spacing visible on screen—never merely by broad serif/sans category. Place baseline, anchor, width, and line spacing using real rendered glyphs. Font metric boxes rarely match visible ink edges, especially uppercase `Đ` and Vietnamese diacritics.

Measure sign and camera motion, original-text cover area, background texture, occluders, color/opacity, outline, and blur. Build a static mock composite on a sharp reference frame before animating. Entry effects should match the scene's visual grammar (assembling strokes, film cells, zoom, invert, strip boxes) with a concrete mechanism—never bolt on glow, particles, or bounce for lack of ideas.

- **Fast Pre-Track Measurement (`ruler-crop`)**: For static signs, straight edges, or sampling exact coordinates and multi-point background colors (including multi-band/gradient cover patches), run `python3 scripts/visual_evidence.py ruler-crop frame.png --roi x,y,w,h --zoom 3 --points "x1,y1;x2,y2" --output ruler.png --force --compact` to read native coordinates and ASS `&HBBGGRR&` colors directly before invoking an FBF tracker.

## Pick the Simplest Sufficient Tracking Model

- **Translation**: landmarks translate uniformly with constant size/angle; try native `\pos`/`\move`.
- **Similarity**: translation + rotation + uniform scale around a clean pivot.
- **Affine**: adds anisotropic scale/shear only when supported by residuals.
- **Projective**: planar board under perspective distortion; track corners/homography then map to a feasible ASS 3D model or controlled FBF shapes.

Start simple and increase DOF only when residuals show structure. ASS 3D rotation is not an arbitrary homography emitter; a homography that fits a mask shape does not guarantee a font renders identically. Verify real `fn/fs/an/org/frx/fry/frz/fax/fay/fscx/fscy` renders before propagating across the whole track.

Pick stable landmarks—avoid growing strokes, inverting colors, thickening boxes, and occluded regions. Anchor tracking absolutely to a sharp reference frame to prevent drift accumulation; adjacent-frame chaining can bridge spans if re-anchored to the reference. Log measured, interpolated, and extrapolated frames plus confidence separately. Never smooth out real camera shake just to make curves pretty, and never keep tracker jitter as fake film shake.

When importing Blender tracks, read [craft-apps-integration.md](craft-apps-integration.md) (Blender → AAE section) for 1-based frame mapping, Power Pin, normalized units, smoothing, and `Trim`/`Relative` import. For multi-layer masks/fades, see [sign-fx-recipes.md](sign-fx-recipes.md).

## Reproducible Measurement

Select a crisp reference frame as template and define the landmark ROI; store all coordinates in **native video pixels**, never contact-sheet crops. For similarity around pivot `C`, the model is `x_current = C + s R(theta) (x_reference - C) + d`. Warp the template into the current ROI and fit `s/theta/dx/dy` on edge or luminance residuals; robust losses like `soft_l1` reject outliers. Feature matching + RANSAC can initialize before refinement. Bound search windows from observed motion—never use arbitrary bounds to force an answer.

Fit blur separately or jointly when data permits; normalize brightness/contrast across grade shifts so the fitter does not mistake darkening for thicker strokes. Record per native frame: PTS, model parameters, residual, landmark/ROI, and `measured`/`interpolated`/`extrapolated`. Inspect landmark overlays to catch trackers locking onto moving text or background edges; reject untrusted frames before interpolating.

When measuring glyphs, render one line with the exact style/font/tags at the reference frame. Fit edges from the visible alpha bbox at a consistent threshold, checking baseline, Vietnamese diacritics, and outlines. Individual glyph boxes omit kerning/advances: measure full prefixes/strings in real shaping context. Convert the fitted transform into `\pos`/scale/rotation around the right anchor or transformed shape vertices, then re-render the real glyphs to verify mapping before scaling to the full trajectory.

## Render, Measure, Revise

Align native raw frames and ASS overlays in the same coordinate space. Inspect visible glyphs, angles, scale, baseline, centroid, box corners, and edge error across the whole trajectory. Check at minimum start/mid/end, extrema, and splice neighbors; for short complex tracks, inspect every frame. Low MSE can be misleading when most pixels are transparent background.

If the cover mask holds but text warps/drifts, lock the mask and refit text alone: check for pivot amplification, try removing distant `\org` or simplifying 3D to 2D where footage permits, and verify both glyph shape and trajectory. Never strip perspective from signs arbitrarily.

## Masking & Shapes

Preserve outer contours and hole order; verify winding/rendering on letter cutouts. Never assume two semi-transparent shapes sum to full opacity. Adjacent shapes with blur/antialiasing can leak seams—inspect both zoomed and normal playback.

- **Anime Character Occluders (Lineart-First Single-Source `C(s)`)**: Anime characters have closed dark/colored ink outlines; raw neural matting or feathered selections routinely drift `±1–3 px` non-uniformly along hair and collars, causing bright AA halos or **double-line splitting** if an outline is overlaid on a drifted mask. Use **PhotoCraft** (`pc_subject_clip` / `pc_channel_border_isolate`) or **EffectCraft** (`ec_object_matte_clip`) only as a coarse prior, then lock the boundary onto the real ink centerline `C(s)` via `object_clip.py segment --lineart-first --recess-px 1.0 --emit-outline-ribbon` (or **VectorCraft** `vc_clip_offset_ribbon` for analytical Bézier offset/ribbon on clean vectors). Audit contact edges at **6×–10× zoom** before accepting ([fbf-object-clip.md](fbf-object-clip.md)).

Convert fonts to shapes only when cutouts or piece effects require it and copy is locked; retain editable text/layout sources. Keep drawing scale (`\p1`/`\p4`), clip scale, anchor, bbox, and transforms consistent. Simplify only after silhouette and render comparison—never assume "Simplify" preserves look.

Native transforms/moves fit simple motion; FBF fits shape, occlusion, or perspective changes that native tags cannot express. Never force one method onto every sign. For FBF, use true PTS, controlled resampling, shared shape groups, and profiling.

## Motion Blur, Phase Transitions & Generators

Match motion blur along the observed smear vector from raw—never borrow next-frame ghosts blindly. When raw shows a sharp core with changing smear, combine a steady core with a conditional underlay. Measure underlay footprint, offset, and opacity so stacked blur layers do not make text heavier than raw.

All components of one title share a common phase and tracking clock. When switching between native font and baked shape/box, match silhouette, alpha, and color across the splice frame. Keep generators reading a fixed immutable source rather than feeding deployed output back in and double-applying effects.

Deliver sources, generator/config, tracking measurements, and target ASS; tie every measurement file to the exact video hash. Matching frame 0 alone never completes a sign.

For reconstructing glyphs from raw or fixing mismatched Vietnamese diacritics, read [font-reconstruction.md](../fonts/font-reconstruction.md). For splits/wipes and baking clips into geometry, read [geometry-animation.md](geometry-animation.md). When individual frames match but playback drifts, read [render-performance.md](../qc-delivery/render-performance.md) before changing tracking by guesswork.

When camera angle/scale changes, multiple components share a plane, or a sign pops out despite a centered position, read [perspective-motion.md](perspective-motion.md).

---

## Fitting Frame Transforms from Landmarks (`scripts/motion_fit.py`)

- **Input CSV**: Lock `reference_x`/`reference_y` on the anchor frame per segment, measure `x`/`y` in **native video pixels** with `frame_index_0based` and true `pts_ms`; flag obscured points with `status=occluded` and hold out `role=check` landmarks for independent validation.
- **Fit & Interpret Results**:
  ```bash
  python3 scripts/motion_fit.py work/points.csv --model similarity --threshold-px 1.5 --output work/similarity.json
  python3 scripts/motion_fit.py work/points.csv --model homography --ransac --seed 7 --threshold-px 2 --output work/projective.json
  ```
  Matrices map **reference → current** (`[x,y,1]`); origin translation differs from `\pos` around pivot `C` (`M*C`); verify the sign of `rotation_clockwise_deg_y_down` before assigning `\frz`. Exit `0` passes numeric gates only (never replaces visual inspection); exit `3` flags `needs_review`/`failed` frames; `unmeasured_frame_intervals` are never auto-interpolated. Use `visual_evidence.py sheet ... --points-csv work/points.csv` to visually inspect landmarks.

## Aegisub FBF Frame-Boundary Alignment & Cel-Ink Snap
- **Avoid Double-Half-Frame Shift (1-frame early bug)**: An Aegisub start timestamp (e.g., `0:40:39.54` for `Video Position: 58491` at `24000/1001 fps`) is **already** the midpoint `(N - 0.5) / fps` before frame `N`. Adding clip-relative midpoints on top of that start time subtracts half a frame twice, shifting every FBF line 1 full frame early (causing leaks onto white flash frames and 1-frame tracking desync). Always compute episode FBF spans directly from `(start_frame + k - 0.5) / fps` to `(start_frame + k + 0.5) / fps` and assert `start_cs <= pts_k < end_cs` for every frame.
- **All-frame flash scan**: Before generating FBF lines, compute `mean_Y` and frame-to-frame `MAD` across **all** frames (not just sampled keyframes) to detect single-frame white/mint flashes and suppress sign events completely on flash frames.
- **Per-object direct tracking under occlusion**: When an explosion or foreground object sweeps across the scene, track each sign directly on its own un-occluded rigid surface/rim (falling back to the nearest rigid rim on late frames) rather than relying on a single distant background anchor.
- **Cel-ink snap after homography**: After projecting a primary sign onto secondary perspective planes via homography, zoom `10×` on Frame 0 to snap any added dark border/slot lines directly onto the real hand-drawn cel ink centerline (projected lines often sit `2–5 px` off on distant cel-animated planes).
