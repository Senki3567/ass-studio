# Sign FX Recipes: Choosing Mechanisms from Footage

Read after [typesetting-tracking.md](typesetting-tracking.md) when a sign needs multiple layers, masks, gradients, blur, or deformation. Prototype a short span on raw footage and keep text/font/shape sources editable. [Phos: Blur and Glow](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Blur%20and%20Glow/) and [Masking](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Masking/) cover foundational building blocks; layer counts and strengths are per-shot visual choices, never universal presets.

> **Quick Decision Matrix (Probe-First & MCP-First)**:
> - **Static sign / flat, gradient, or textured background**: Run `sign_cover.py probe f.png --roi x,y,w,h --out-mask text_mask.png --compact` (extracts `text_bbox`, `quad_corners`, `source_typography`, `estimated_blur`, OLS `background_model`) → `sign_cover.py reconstruct f.png --roi x,y,w,h --mode auto --output cover.ass --compact` (auto-routes `flat` / `gradient` / `vector-patch`), or `hikarisub` `visual_sample_frame_color` + `video_ink_bounds`. Size text via `libass_render.py --fit-box`, match footage blur via `blur_match.py`, detect font via `typesetting_fonts.py detect`, and match Rec.709 floors via `sdf_matcap.py sample-floor`/`floor-clamp`. Keep `ruler-crop` strictly as a **debug fallback**.
> - **Textured background / vector cleanplate / multi-layer FX**: Use `craft_bridge.py recipe cleanplate_to_ass_vector --compact` (or `pc_delete_fill_cleanplate` / `hikari_node_trace_vector`), `craft_bridge.py svg-to-ass --clip-drawing "m ..."`, and DepCtrl primitives (`motion_studio.py magic-gradient`, `double-border`, `extrude-3d`, `shape_ops.py`).
> - **Mandatory Acceptance Gate**: After every ASS edit, run `visual_evidence.py preview-burn ep.ass --video v.mkv --audit-frames ... --roi x,y,w,h --target-box x,y,w,h --diagnose --zoom 2 --crop-out qa_2x.png --force --compact` to verify numeric `seam_delta_rgb`/`leak_pixels`/`ink_bbox_delta` AND visually inspect cover-patch edges, `\blur`, and mid-fade frames.

| Visual Goal | Candidate Structure | Commonly Missed Check |
|---|---|---|
| Co-planar text with pan/rotate/scale | Text source + `\pos`/`\move`/`\frz`/`\fscx`/`\fscy` around pivot | Do Vietnamese diacritics, baseline, and outline track the background uniformly? |
| Bordered text, double border, glow | Legible fill on top; separate border/outer glow layers below with independent blur & alpha | Does layer stacking muddy/thicken strokes, bleed glow onto adjacent glyphs, or bloat bitmap area? |
| Board text covering original JP | Cover mask shape under text; clip/shape split by cover and occlusion zones | Are AA seams leaking? Does text fade expose original JP underneath? |
| Sign occluded by foreground object | Sign and occluder mask on separate zones/layers; FBF shape/clip only during overlap | First/last occlusion frames, object edges, motion blur, layer z-order |
| Wipe / gradient / color shift | Prefer native `\t`/`\clip` when sufficient; banded shapes or FBF when contour/color morphs | Banding, split Vietnamese diacritics, wrong BGR/alpha, harsh clip edges |

## Building & Isolating Multi-Layer Geometry

- Decompose the brief into text, JP cover mask, foreground occluders, and decorative layers. Build the minimal legible core first, then add functional layers one by one. "Softer" may mean blur, alpha, stroke weight, or easing—decide from the active frame and test one property at a time.
- When trimming shapes: record whether contours are in local or screen space, plus drawing/clip scale, anchor, and transforms. Test one clean cut on a static frame before running Booleans across a track. Compare clipped vs. unclipped silhouettes, holes, and AA edges; `merge` on drawing commands is not a geometric union.
- When seams or gaps appear: render each piece over a high-contrast background, then composite all layers to inspect alpha stacking, blur, and hard clip edges. Tune geometry/overlap cleanly—never thicken the entire text border just to hide a mask seam.
- For masks over textured/gradient or fading backgrounds, test the hardest mid-fade/mid-occlusion frame immediately. If a flat patch cannot match the texture, consider offsetting beside the sign, reconstructing local background, or another brief-appropriate strategy—stacking more flat colors will not hide exposed texture.
- To keep shapes/glyphs editable, retain original text/font/outline sources and transforms. After simplify/flatten/bake, compare before/after at target scale, especially Vietnamese diacritics, counters, and sharp corners; fewer vertices alone is only a data metric.

Read [geometry-animation.md](geometry-animation.md) when shapes change across phases; [color-palette-validation.md](../qc-delivery/color-palette-validation.md) for color/alpha issues; [typesetting-tracking.md](typesetting-tracking.md) when shape is right but slips off the object.

## Masks & Fades

A mask covering original JP must stay opaque while translated text fades in/out; if the mask fades simultaneously, the original text bleeds through. Choose by footage: offset outside the original region, shorten fades, extend mask duration, color-match background, or reconstruct a short clean plate. Always render **mid-fade** frames, not just steady state. Phos documents moving-background options; never treat one approach as universal.

With Shapery: `Clip to Shape` creates an editable mask, `Shape to Clip` reuses contours, and `Shape Clipper` trims geometry outside the clip instead of leaving a hard clip edge. `Shape Expand` bakes tags into contours; `Shape Merge` merely concatenates drawing commands (not boolean union); `Pathfinder` performs union/intersect/difference. Verify hole contours and winding afterward. `Simplify`/`Flatten` alter geometry and require silhouette before/after checks. Run macros only on a copy and diff all `Text`, `Style`, timing, and out-of-selection events.

## Organic Text-Hugging Backgrounds & Morphing

For clouds, smoke, or scalloped speech/title shapes wrapping two lines, anchor on the **rendered ink region** of each line (including outline/blur)—never raw font bounding boxes or one shared `\an`. Two lines of unequal length often need stepped shoulders in the silhouette. Keep padding relative to glyph edges and check top, bottom, and sides independently; trimming global peaks to fix one protrusion can starve margins on other lines. Align JP–VI edges by real rendered ink since font sidebearings differ; propagate position offsets across intro, stable, continuous, outro, and masks—not just steady frames.

"Organic" requires observable visual rules: varied lobe radii/spacing/heights, balanced density, and per-line variation. Uniform circles or random jitter do not look like clouds. Lock pattern seeds per object to prevent frame-to-frame boiling; test short lines, long lines, and asymmetric pairs before batching. When asked to fix only a step drop or tall peak on an approved build, preserve the approved silhouette elsewhere instead of regenerating every line from scratch.

Distinguish **spatial** color variation (co-existing light/blue patches) from temporal color transitions; a cloud-material brief does not imply a single `\t` color shift on the whole block. For "small blobs coalescing into a mass then dispersing," track actual geometry across phases—scaling a few dots while fading in a separate static block fails the mechanism. `\t` interpolates only renderer-supported tags and cannot morph arbitrary drawing/vector-clip paths; use a generator or FBF when contours genuinely deform. [Aegisub: Animated transform](https://aegisub.org/docs/latest/ass_tags/#animated-transform).

Share phase windows between text and background when the brief links them. Mask reveal, alpha fade, and blur are independent controls that may be combined. Preserve approved continuous phases—never add unrequested slide/bounce to look "smoother." Check transition splices from both sides for shared progress, coverage/opacity, and per-layer motion, inspecting start–mid–end of each phase rather than only the final cloud.

## Optical Clips, Zero-Mean Grain, Feathered Wipes & Tag Preservation

- **Surface Clip (Halation/Glow) vs. Ink Clip (Dark Shade):** separate clip boundaries by light physics. Dark stroke shading/shadows (`TextShade*`) must clip tightly to the **ink clip** (`text_clip_p2`, exact glyph ink boundary) so darkness never bleeds onto the background; conversely, bloom/halation/glow layers (`TextLight*`) must clip to the **surface clip** (`outer_p2`, paper/board boundary) so light spills naturally past stroke edges.
- **Zero-Mean Grain (`mean_rgb ± Δ`, matched `\1a`):** to add film grain without shifting average sign brightness/hue, always pair symmetric light/dark grain `grain_hi = mean_rgb + Δ` and `grain_lo = mean_rgb - Δ` with **identical `\1a`** (e.g., `mean_rgb ± 60` or channel-weighted `core_rgb ± (34, 8, 10)`). Cross-check high-frequency noise `HF std` (`im - GaussianBlur(im, sigma=1.5)`) inside the mask against the surrounding background ring.
  - *2-Tier Color Separation:* avoid one shared grain palette across differently colored background and text. When skipping glyph-clipped grain, place `grain_bg` **under** text (chroma/luma matched to background) and `grain_over` **over** text (alpha-balanced black/white so `mean_delta ≈ 0` on both dark and light zones).
  - *Flicker-Tracked Grain:* when background color flickers by `dRGB_k` per frame, add the same `dRGB_k` to `grain_bg` to keep contrast `C - B` constant across the shot.
- **Thinning/Thickening Strokes (Offsetting & SDF Fallback):** when a font lacks the exact weight, prefer `shape_ops.py offset` (equivalent to Aegisub/Shapery offsetting) on clean vector shapes for smooth edges and low vertex count. If forced to thin 3D/rasterized text, use SDF (`cv2.distanceTransform` on supersampled alpha) with small-diacritic protection, verify identical connected-component count before/after, emit `\p2` normalized to `(0, 0)` with `\an7`, and **always preserve a `Comment:` with the real text at the anchor frame** so prose remains editable.
- **`erode` Before Core Color Sampling:** erode masks (`cv2.erode`) before averaging core colors (using normalized-convolution masked Gaussian denoise when needed) to exclude edge AA, halation, or background bleed.
- **Minimal Organic Masks Without Hard Outer `\clip`:** avoid wrapping mask layers in a hard outer `\clip` (creates visible vertical seams on soft/gradient backgrounds). Build minimal organic silhouettes with calibrated `\blur` and controlled overlap instead.
- **Preserve User-Intent Tags:** when regenerating, optimizing, or localizing signs from a base script, **never** silently strip intentional author tricks—e.g., `\bord0.46\shad0.001\1a&HFF&\3a&HFF&\4c` (hiding fill/border and using a micro-shadow to color/soften strokes). Always compare style fingerprints before/after.
- **N-Band Feathered Wipe vs. Sutherland-Hodgman Grain Clip:** distinguish these two mechanisms instead of pairing a hard half-plane `\clip` with a black `\p1` curtain (which creates a dark band along the wipe edge):
  - *Feathered Text Wipe (N-Band):* partition the wipe edge into `N` **disjoint** angled parallelogram bands (`\clip(1,...)`) with stepped opacity (e.g., 7 bands at `[0.10, 0.24, 0.42, 0.62, 0.80, 0.92, 1.00]` across `[-6, +6] px`).
  - *Clipping Grain/Stroke Polygons (Sutherland-Hodgman):* because ASS permits only **one** `\clip` per event, when a grain/stroke layer already consumes `\clip` for the text silhouette and must also cross a wipe, intersect the silhouette polygon with the wipe half-plane (`a*x + b*y + c >= 0`) via Sutherland-Hodgman and emit one clean `\clip`.
- **Shot-Specific Recipes (Keep Out of Core CLI):** effects like **Voronoi shatter** (analytical fragmentation via optional `shapely.ops.voronoi_diagram` + `orient()` + `[0..w]×[0..h]` normalization) or **K-means gouache** (clean-plate vectorization such as `K=28` + `MORPH_CLOSE`) depend heavily on art direction, `K`/shatter parameters, and risk banding if blindly automated; keep them as per-shot custom scripts rather than core CLI subcommands.

## DepCtrl Craft & CPU Vector Tool Matrix

Classic DependencyControl fansub recipes are standardized as pure-Python CLI commands across `motion_studio.py` (`depctrl_craft.py`), `shape_ops.py`, `ass_optimize.py`, and `font_pack.py`:

| Practical Task | Recommended Command | When to Prefer / Trap Avoidance |
|---|---|---|
| Soft arbitrary-angle gradient, cache/JASSUB-friendly | `motion_studio.py magic-gradient` | Uses only 2–3 `\blur` layers instead of 40–120 strips; ideal for soft boards/cards |
| Crisp multi-stop horizontal/vertical gradient | `motion_studio.py clip-gradient --space oklab --coalesce` (or `ass_optimize.py --coalesce-gradients`) | `--coalesce` merges identical-BGR adjacent strips, cutting 30–60% of lines with zero pixel loss |
| Single-line per-character gradient | `motion_studio.py gradient-by-char` | NFC-safe grapheme splitting for Vietnamese diacritics; keeps one single event |
| Typewriter / progressive reveal without center shift | `motion_studio.py reveal-phantom` | Wraps unrevealed text in `{\alpha&HFF&}` to preserve shaping & `\an5`/`\an2` alignment |
| Clean double border + separated glow | `motion_studio.py double-border` | Separates glow (`\1a&HFF&`), outer border, and core fill to avoid muddy strokes |
| 3D extruded shadow | `motion_studio.py extrude-3d` | Painter's-algorithm back-to-front stacking; sets `\shad0` on extrusion layers |
| Bake `\move`/`\fad`/`\t` into static FBF | `motion_studio.py fbf-bake` / `fbf-transform` | Prevents `\t`/`\fad` restarts when merging with FBF tracked signs |
| Per-char cascade / spring bounce / velocity motion blur | `motion_studio.py cascade` / `motion-blur` | `motion-blur` computes true `(dx, dy)` velocity for `\blur` or directional ghosts |
| Resample 3D sign across `PlayRes` / aspect ratio | `motion_studio.py resample-perspective` | Co-scales `\pos`, `\org`, `\fscx`, `\fscy`, `\frx`, `\fry`, `\frz`, `\fax` consistently |
| Align / distribute multiple signs | `motion_studio.py align-distribute` | Supports `left/center/right/top/middle/bottom/distribute-h/distribute-v` |
| Shape offset, open stroke → closed outline, merge/flip mask | `shape_ops.py offset` / `stroke-to-outline` / `merge-drawings` / `flip-mask` | Prefers `pyclipr` (Clipper2) with pure-Python fallback; avoids `libass` open-path auto-close |
| Smooth non-staircase mask vectorization / Bézier Booleans | `shape_ops.py mask-to-ass --backend vtracer` / `boolean --backend pathops` | `vtracer` defaults to `hierarchical=cutout` against double-alpha blur; `skia-pathops` keeps `b` curves |
| Full SVG (`<rect>`, `<circle>`, `<g transform>`, `stroke`) | `craft_bridge.py svg-to-ass --parser auto --normalize-svg` | Lazy-imports `picosvg` + `svgelements`; supports elliptical arcs `A`/`a` even in fallback |
| Repeating static vector shapes (particles/logos/grain) | `ass_tools.py ass2ttf` (`font_pack.py`) | Packs `\p1` into `.ttf` to hit `libass` glyph bitmap cache above ~500 vertices across many frames |
| Foreground character occlusion (`\iclip`) | `object_clip.py segment --backend onnx --model isnetis.onnx` | Optional CPU ONNX (`BiRefNet-ToonOut` / `ISNet-IS` built into `object_clip.py`); full FBF workflow in [fbf-object-clip.md](fbf-object-clip.md) |

## Motion & Render Budget

Native transforms keep line counts low and sources clean for simple motion; use FBF only where shape, occlusion, or perspective genuinely changes. If animation holds on 2s, verify cadence per span rather than assuming "2s" everywhere. When emitting FBF, use real PTS, gapless non-overlapping `[Start, End)`, and inspect cuts and fading lines. For heavy band/glow/clip stacks, profile peak regions per [render-performance.md](../qc-delivery/render-performance.md) and keep rollback-ready candidates. [Phos: Frame by Frame](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Frame%20by%20Frame/) covers FBF tools; always verify cadence directly from footage.

---

## Pure-Python Community Automation Math (`motion_studio.py`)

When running headless or without `aegisub-cli`, `scripts/motion_studio.py` reproduces classic community macros accurately on `libass`:

- **Inverse 3D Perspective (`quad-to-ass3d` — `arch.Perspective`)**: Standard `libass` focal length $d = 312.5$, internal rotation order $R = R_y(-\text{fry}) \cdot R_x(-\text{frx}) \cdot R_z(-\text{frz})$ after `\org`, `\fax`, `\fscx/\fscy`; non-linear solver fitting 4 corners $[TL, TR, BR, BL]$. When $|\text{frx}| > 85^\circ$ or $|\text{fry}| > 85^\circ$, switch to `text-to-shape` + `transform-shape` ($3\times 3$ homography preserving contour winding).
- **Text to Vector (`text-to-shape` — `Yutils`/`Shapery`)**: Extracts `glyf`/`CFF` via `fontTools`, elevates quadratic Béziers to cubic ($C_1 = P_0 + \frac{2}{3}(P_1 - P_0)$, $C_2 = P_2 + \frac{2}{3}(P_1 - P_2)$), flips Y axis, and accumulates `advanceWidth`.
- **Border-Safe Clip Gradients (`clip-gradient`)**: Places a `\1a&HFF&` base layer below for borders/shadows and stacks `\bord0\shad0` clipped fill strips on top.
- **Trajectory Extrapolation (`extrapolate-track`) & Warp Engines**: Degree $1..4$ LOOCV polynomials with Occam's Razor to avoid Runge oscillation; also provides `wobble` (`camera_shake`, $C^1$ `inertial_overshoot`), `wave` (tangent angle), `path-motion` (arc-length), and `envelope-warp` ($4\times 4$ bicubic Bézier).

## Multi-Layer Chromatic Font Grain (`\fnGrain Medium` / Cel Film Grain)
When matching 1990s/cel-anime film grain with a speckle font (`Grain-Medium.ttf`) instead of `\p1` vector shapes:
- **Never clip text grain to a rectangular bounding box** around letters: bright text-grain dots will bleed onto the dark background between glyphs. Render the exact `libass` text core onto black (`1920x1080`), trace tight letter-stroke silhouettes (`cv2.findContours` + `approxPolyDP`), shift per frame by `(dx, dy)`, and use those exact letter contours as the `\clip(...)` for text grain.
- **Separate region clips cleanly**: background mask grain uses `mask_poly - slot_poly`; dark border/slot grain uses `slot_poly`; lettering grain uses exact letter silhouettes.
- **Single-clip rule with occlusion**: `libass` allows only one `\clip` or `\iclip` per event. When a grain-clipped region is partially occluded, compute `shapely` polygon difference (`region_poly.difference(occluder_poly)`) and emit a single `\clip(m ...)`.
- **Match the real chromatic palette & multi-scale texture**: sample actual pixel quantiles (`p15`/`p85`, cool/warm/green shifts) from an un-occluded source patch before picking grain colors (e.g., on dark teal where `R≈0`, avoid bright white/beige dots). Stack **multi-scale layers** — medium cel-mottle (`\blur1.5–1.7`, low opacity `\1a&HEC&–&HF0&`) + fine micro-grain (`\blur0.85–0.95`, `\1a&HE6&–&HEA&`) using dense overlapping character grids (`\fsp` negative `-0.55×` to `-0.62× \fs`), rotating `\frz` in `{0, 90, 180, 270}` on 1s.
- **Font family name**: honor the user's target Aegisub/Fontconfig name (e.g., `\fnGrain Medium` when explicitly requested for Linux/Fontconfig Aegisub, or `\fnGrain` for Windows DirectWrite/VSFilter cross-platform compatibility). Exclude artifact glyphs (`M`, `?`) in `Grain-Medium.ttf`.

## Reusable ASS Craft Principles & Low-Event Recipes

Generalizable, `libass`-safe techniques for achieving complex visual effects with minimal event budgets:

### 1. Glow, Shadow & Stroke Architecture
- **Shadow-Only Chromatic Glow & Double-Blur Halo**: Stack two shadow-only layers beneath the fill—a tight inner halo (`\ko0\shad0.01\alpha&HFF&\4a&H30&\4c<inner>&\bord0.7\blur0.8`) and a wide outer bloom (`\4a&HA0&\4c<outer>&\blur2`), or opposite-offset chromatic shadows (`\xshad+dx\yshad+dy` vs. `\xshad-dx\yshad-dy`). Keep `\shad0.01` (nonzero keeps the shadow pass active at sub-pixel offset) and `\ko0` (casts shadow from the full glyph+border silhouette without a fill cutout seam). Never minify `\shad0.01` or `\ko0` to `0`.
- **Anti-Cull Shadow Halo Strobe**: Set fill and border to `&HFE&` (0.4% alpha) instead of `&HFF&` (`\1a&HFE&\3a&HFE&\bord2\shad0.01\blur10\4c<color>&`) to prevent renderer culling while keeping the expanded shadow silhouette active; snap the flash off cleanly with a zero-duration `\t(t,t,\4a&HFF&)`.
- **Border-Bleed Fade Guard & Pre-`\t` Baseline Injection**: On lower border/glow layers of a `\fad(fin,fout)` sign, mask fill bleed mid-fade with `\1a&HFF&\t(fin-45,fin,\1a&H00&)\t(dur-fout,dur-fout+45,\1a&HFF&)`. Before any `\t(...\3c|\bord|\blur...)`, emit the style's explicit baseline tag so `libass` interpolates smoothly instead of snapping.
- **Single-Event Directional Extrusion & Anisotropic Stroke**: Use a large directional shadow (`\xshad-dx\4c<color>&` + `\clip`) instead of duplicating a backing text layer for bold offset-highlight or drop-block titles—halving tracked event counts. Use `\xbord`/`\ybord` independently (`\shad0`) to weight vertical vs. horizontal stroke thickness on tall/condensed display fonts; never pass parenthesized pairs to scalar tags (e.g., `\fsp(a,b)` is invalid and resets to `0`).

### 2. Geometry, Gradients & Masking
- **Reusable Unit-Square Backing & Asymmetric-Accel Reveal**: Represent rectangular cards as a 10-byte `100×100` unit square (`m 0 0 l 100 0 100 100 0 100`) scaled via `\fscx`/`\fscy`, with an `\iclip(rounded-rect)\alpha&HF8&\blur0.85\p1` soft outer shadow beneath. Decouple reveal easing—linear fade (`accel=1`) on the backing card and fast-in deceleration (`accel≈0.3`) on foreground text—so copy becomes legible before the card finishes settling.
- **Complementary `\clip` + `\iclip` Zero-Seam Dual-Zone Split**: Place two identical events on the same `Layer` sharing the exact same vector polygon path—one inside `\clip(m ...)` and one inside `\iclip(m ...)`—with distinct fill/border/glow styling to split signs along arbitrary seams with zero overlap or sub-pixel gap.
- **Single-Layer Triangular-Sum Vector Blur Gradients**: Space `\p1` bars or opposite-winding Bézier rings (`k=0.5522847498`) with arithmetic widths `[N, N-1, ..., 1]` and gaps `[1, 2, ..., N]` scaled by `(span / 2) / (N*(N+1)/2)`, then apply `\blur` (`shape_ops.py vector-gradient`) to produce smooth gradients in 1 event.
- **Zero-Clip Per-Character Horizontal Gradient**: On perspective-tracked signs (`\org\frx\fry\frz`), interpolate color per character inline (`A{\c&H...&}B{\c&H...&}C...`) instead of stacking `\clip` strips (1 event/frame instead of 20–40/frame).
- **Per-Scanline Horizontal-Strip Gradient & Glitch Slice**: For vertical gradients on heavily scaled display titles (`\fscx/\fscy >> 100`), slice into `2px`-tall `\clip(x1,y,x2,y+2)` strips stepping `\c` smoothly without converting glyphs to heavy vector curves. For brief scanline glitch-in transitions (1–2 frames), loop `1px` strips (`\clip(0,y,W,y+1)\pos(x+jitter,y)\blur4`, optionally doubled with a `\bord0` fill pass) before snapping to the clean static line.

### 3. Zero-FBF Animation & Kinetic Timing
- **2D Camera Jitter & RGB Chromatic Aberration via Chained `\t(\xshad/\yshad)`**: Because `\pos` is not animatable inside `\t()` while `\xshad`/`\yshad` are, drive continuous 2D shake and multi-channel RGB chromatic split on 2–3 shadow-only layers (`\1a&HFE&\3a&HFE&`) using chained short-interval `\t(t0,t1,\xshad<dx>\yshad<dy>)` segments with zero FBF explosion.
- **Analog Flicker & Neon Pulse via Piecewise `\t(...,0.01,\4a)`**: Drive a single shadow-glow line (`\alpha&HFF&\ko0\shad0.01\bord3\blur`) with chained frame-length `\t(t0,t1,0.01,\4a&HXX&)` ramps (1–2ms overlap). Ultra-low `accel=0.01` snaps alpha quickly and holds across the window, simulating fluorescent/neon flicker in 1 event.
- **3D Card-Flip Edge-On Color Swap & Constant-Area Squash-and-Stretch**: Pair `\fry0\t(t0,t1,accel,\fry180)` with a zero-duration `\t(t_mid,t_mid,\c<back>&\3c<back>&)` timed to the exact `\fry=90°` edge-on crossing (accounting for `accel`) to flip front/back colors in 1 line. For elastic comic bounce, chain constant-area inverse scale pairs (`fscx * fscy ≈ 10000`) with alternating ease-out (`accel<1`) and ease-in (`accel>1`) before settling to `100/100`.
- **3D Unfold-In, Delayed Wind-Scatter & Particle Bursts**: Unfold characters from edge-on shear (`\fax\fry90` → `\t(0,d,\fry0\fax0)\fad(d,0)`). For delayed scatter, pair `\move(x1,y1,x2,y2,t_hold,t_end)` with an initial swell `\t(0,t_hold,\fscx\fscy)` followed by 3-axis tumble `\t(t_hold,t_end,\frx\fry\frz)` + fade; for bursts, spawn small `\p1` vector particles with ease-out (`accel≈0.2`). Always close every `\t(` with `)` before trailing `\fad(...)` or `\p1`.

### 4. Layout & Typography Stability
- **Single-Event Arc / Curved Text**: Place `\org(cx,cy)` at the arc center and set each character's `\fsp` to `-advanceWidth` so every glyph collapses back onto `\pos(cx,cy+R)` before rotating to its individual `\frz`, keeping the full curved phrase in 1 event with unified `\fad`/`\t`.
- **Phantom-Line `\an5` Alignment Lock**: When independently styled or `\t(\clip)`-wiped rows must share a 3D perspective plane (`\an5\frx\fry\frz\org\pos`), append an invisible spacer line (`\N{\fs<size>\alpha&HFF&}SPACER`) to lock identical multi-line vertical centroids across layers.
- **Full-String Invisible-Tail Typewriter Reveal**: Keep the entire final string in every reveal step and hide only the unrevealed suffix with `\alpha&HFF&`, re-asserting any partial `\3a` after `\alpha&H00&`. This eliminates kerning jitter, `\an5`/`\an2` re-centering jumps, and line-wrap reflow—especially critical for accented/diacritic scripts such as Vietnamese. Always write valid `&H..&` hex literals with `H`.
- **Anti-Reflow Wrap Lock (`\q2`)**: Prepend `{\q2}` on manually balanced multi-line dialogue or title lines with explicit `\N` breaks so player font-metric differences never trigger unintended extra wraps.

### 5. Template & Automation Architecture
- **Actor-Tag Metadata DSL**: Embed lightweight per-line overrides in `line.actor` (e.g., `[oX_Y]`, `[aN]`, `[fsN]`), parse them via `code once` helpers, and strip them on output (`cleanActor()`) so a single template drives heterogeneous signs without duplicating template rules.
- **FPS-Adaptive Frame Duration**: In frame-timed automation/KaraTemplater scripts, compute `frame_dur` dynamically from video frame timestamps (`(ms_from_frame(100) - ms_from_frame(1)) / 99`) with a safe headless fallback (`33ms` or `41.7ms`) instead of hardcoding a single frame rate.
