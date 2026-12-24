# 3D Typography, Complex Materials & Scene-Matched Lighting in `libass`

This reference establishes the 3-layer production architecture for 3D extruded typography, metallic/beveled materials, and physically grounded scene-matched lighting inside `libass` (primarily targeting desktop `mpv` / `libass`).

## 1. Architectural Separation (3 Layers)

Because `libass` has no shaders, blend modes (only Porter-Duff `source-over`), or native gradients on `\p1`, and supports only `nonzero` winding plus one `\clip`/`\iclip` per event, separate every complex sign into 3 independent layers:

1. **Geometry & Depth**: 3D extrusion (`vectorcraft` MCP `threeD.extrude` → `craft_bridge.py svg-to-ass --mode layered`) or chiseled bevel height field (`sdf_matcap.py render`).
2. **Material & Surface**: Shaded vector facets with AA seam protection, or 12–16 stacked painter's-order MatCap bands derived from a 2D SDF normal map.
3. **Scene Lighting & Optics**: Plate Black/White Floor clamping → directional shadow inside a clean **Ink Clip** → light wrap/bloom inside a **Surface Clip** → grounded contact shadow and optical PSF `\blur` / zero-mean grain.

---

## 2. Layer 1: 3D Extruded Typography (`vectorcraft` → `craft_bridge.py --mode layered`)

### When to Use VectorCraft 3D vs. Ban List
- **USE** `vectorcraft` MCP `threeD.extrude` (`render.mode: "shaded"`, `bevel: "classic"|"rounded"`, `effect.expandAppearance`, export SVG) for extruded 3D blocks, perspective depth, and shaded planar/curved faces. Vietnamese diacritics (`Á`, `Ạ`, `Ố`, `Ư`) extrude cleanly.
- **NEVER USE** `vectorcraft` `threeD.inflate` with `render.mode: "shaded"` and high `metallic` for ASS metallic/chrome signs: it explodes into 3,000+ square-grid facets (>1 MB SVG) with spiky edge artifacts and pitch-black diffuse faces (no environment map). Use `sdf_matcap.py render` instead.

### Compiling Multi-Color 3D SVG to ASS
```bash
python3 scripts/craft_bridge.py svg-to-ass sign_3d.svg \
  --mode layered --coalesce local --delta-e 0.02 --seam-bord 0.35 \
  --emit-silhouette --black-floor 24,28,44 --white-floor 242,224,198 \
  --out sign_3d.ass --compact
```

### Mandatory Performance & Visual Rules
1. **AA Seam Guard (`--seam-bord 0.35`, default):** Abutting `\p1` facets with `\bord0` suffer ~0.5 px anti-aliasing cracks (spiderweb seams). Emitting `\3c<fill>\bord0.35` eliminates ~99% of seam leak pixels.
2. **Spatial-Locality Coalescing (`--coalesce local`, default):**
   - Naive global OKLab coalescing merges distant same-color facets across different glyphs into one event, causing `libass` to allocate a massive sparse rectangular bitmap (5×+ bitmap-area explosion).
   - `--coalesce local` (`--max-gap 80 --max-waste 2.5`) keeps `bitmap_area_pixels` compact and minimizes `--fresh` rasterization cost — mandatory for tracked/animated signs where every frame is a cache miss.
   - Use `--coalesce global` **only** on completely static signs where warm-cache event count matters more than bitmap area.
3. **Budget Check:** Profile every layered 3D sign with `scripts/libass_render.py --fresh --summary-stats` and visually inspect a 2× `mpv --no-config --vo=image` burn-in.

---

## 3. Layer 2: Metallic / Chrome Chiseled Bevel (`scripts/sdf_matcap.py`)

Replaces heavy 3D raytracing with a pure-Python + Pillow 2D Signed Distance Field (exact Felzenszwalb-Huttenlocher EDT) → chiseled bevel normal map $(n_x, n_y, n_z)$ → Sloan Lit Sphere (MatCap) lookup → stacked painter's-order ASS layers.

```bash
python3 scripts/sdf_matcap.py render \
  --text "2026\nSÁNG" --font /path/to/BoldFont.ttf --font-size 180 \
  --matcap chrome --bevel-width 22 --layers 12 --blur 1.2 \
  --black-floor 24,28,44 --white-floor 242,224,198 \
  --out chrome_title.ass --compact
```

- **Presets & Custom Spheres:** `--matcap` accepts `chrome`, `gold`, `silver`, `copper`, or `file:/path/to/custom_matcap.png` (for matching a specific anime sign's reflection sphere).
- **Why Stacked Layers Beat Mosaic Cutouts Here:** Each layer $k$ covers all interior pixels with luminance $\ge T_k$, so brighter bands sit directly over darker bands with zero AA seams, typically compiling to **12–16 events (~35 KB, <1 ms warm render)**.
- **Known Edge Case:** Single-channel 2D EDT can show a tiny rounded dimple at sharp concave medial-axis junctions (e.g., diagonal meeting vertical stem in `N`); keep `--bevel-width` proportional to stroke width (~0.35–0.45× stem width) to minimize it.

---

## 4. Layer 3: Scene-Matched Lighting & Optical Compositing

Always execute lighting integration in Steve Wright's compositing order:

1. **Black/White Floor Clamp First (Zero Extra Cost):**
   Measure the plate's true P2 black floor and P98 white floor near the sign:
   ```bash
   python3 scripts/sdf_matcap.py sample-floor frame.png --roi x,y,w,h --compact
   ```
   Pass `--black-floor R,G,B --white-floor R,G,B` directly to `craft_bridge.py --mode layered` or `sdf_matcap.py render`, or post-grade an existing ASS file via `sdf_matcap.py floor-clamp`. Never leave crushed `(0,0,0)` darks on a lifted cool-navy/hazy anime plate.
2. **Directional Shadow Inside Ink Clip:**
   Darken shadow-side regions using a soft `\blur` polygon tinted to the plate's black floor, strictly clipped to the sign's **Union Outer Silhouette** (`Ink Clip`) so zero dark halo bleeds onto the background.
3. **Contact Shadow & Warm Light Wrap / Bloom Spill (Surface Clip):**
   Place a subtle offset contact shadow (tinted to the plate's black floor) on `Layer 0` behind the sign, and allow warm key-light halation to spill gently beyond the lit edge onto the surrounding surface.
4. **Optical PSF `\blur` & Zero-Mean Film Grain:**
   Match lens softness on outer edges/lighting layers and add subtle zero-mean light+dark grain dots inside the `Ink Clip` if the plate has visible film grain.

---

## 5. Three Verified `libass` Compositing Traps (Hard Bans)

1. **NEVER concatenate raw 3D facets into `\clip(...)`:** Overlapping facets with opposite CW/CCW winding cancel out under `libass` `nonzero` winding, punching triangular holes through shadows/clips and bloating file size by ~20×. Always use `--emit-silhouette` (clean single-winding union contour) for `Ink Clip` and `Contact Shadow`.
2. **NEVER cut a rectangular `\clip(...)` across a lit/bloom region:** A hard clip boundary intersecting the sign creates a visible straight seam inside the glow. Cover the entire sign bounding box or feather falloff via blurred geometry.
3. **NEVER apply optical PSF `\blur` uniformly to individual abutting 3D facets:** Blurring each facet softens shared internal edges even with `\bord0.35`, revealing faint internal seams. Keep internal facets sharp (`\blur0\bord0.35`) and apply optical `\blur` only to outer silhouette overlays, contact shadows, and lighting layers.
