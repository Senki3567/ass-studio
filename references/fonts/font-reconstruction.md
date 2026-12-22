# Font Reconstruction from Signs & Vietnamese Diacritic Design

> **Quick-Start**: Localize source fonts in 2 tiers: Tier 1 batch patching (`font_vi_patch.py plan` → `patch` → `verify`) followed by Tier 2 per-mark refinement (`font_vi_patch.py tweak --set ... --rebuild --compact`), always inspecting both normal and `\bord4` QA sheets.

Read this when a project requires custom glyphs reconstructed from footage, font-editable lettering, or cohesive Vietnamese diacritics. Reconstructing exact footage glyphs and finding a similar existing font are distinct tasks; never substitute a lookalike font when reconstruction was requested.

## 2-Tier Architecture: Automated Draft Patching (`M7.1`) → Interactive Refinement ([vi-font-refinement.md](vi-font-refinement.md))

When an existing font file (`.ttf`/`.otf`/`.ttc`) lacks Vietnamese diacritics and the user **must keep the original font** (no swap to a similar font), split responsibilities cleanly into 2 tiers:

| Tier | Scope | Tool / Command | Output & Handoff Contract |
|---|---|---|---|
| **Tier 1: Automated Draft Patching (`M7.1`)** | Flow E1 (`font-selection.md`) — build a topology/metrics-clean foundation for batches or single signs | `font_vi_patch.py plan` → `patch --scope sign --profile auto --save-recipe` → `verify` | `Orig_VI_xxxxxx.ttf` + `sign_recipe.json` + `qa_sheet.png` & `qa_bord4.png` |
| **Tier 2: Interactive Feedback Refinement** | [vi-font-refinement.md](vi-font-refinement.md) — tune mark shapes, stacking, 3D shadows, distressed speckles, or hand-draw glyphs | `font_vi_patch.py tweak <recipe.json> --profile / --set ... --rebuild --verify-sheet` or `export-svg` → VectorCraft → `svg_path` | Refined font + updated `recipe.json` + fresh QA sheets visually inspected via `read_file` |

> **Agent Role in the 2-Tier Workflow**: Tier 1 (`font_vi_patch.py`) automates 85–90% of repetitive mechanics (`OS/2` locking, boolean welding, batch placement); **never** treat technical `PASS` as done. Always inspect `qa_sheet.png` and `qa_bord4.png` visually on difficult combinations (`Đ/đ`, `ư/ơ`, stacked `Ấ/Ế/Ố/Ự`), then proactively escalate to Tier 2 (`tweak`/`export-svg`) or switch strategy if marks do not harmonize with the original strokes.

### Core Engineering Rules of the M7.1 Engine
1. **Tier-0 Lookup & Routing (`plan --profile auto`)**:
   - If a verified Vietnamese version already exists in the local DB (`USE_EXISTING_VI`), on `fonts.typesetting.cc`, or in `https://vietfont.vn/cua-hang/rows.json?n=2045`, use it directly (still verify `cap_scale` and `usWinAscent`).
   - For `GO_SIGN_PATCH` / `CONDITIONAL_SIGN_PATCH` (both `glyf` TTF and non-CID `CFF` OTF), `analyze_font_profile()` selects among 10 profiles (`standard_sans`, `high_contrast_serif`, `script_italic`, `condensed_narrow`, `wide_heavy_display`, `hollow_outline` with 3D `hollow_shadow_dx/dy`, `distressed_textured` with `erode_and_speckle`, `allcaps_compact`, `hairline_light`, `angular_pixel_display` covering 8-bit `pixel_grid` and Blackletter with `0x00D0` `eth_verify`). Always run boolean union welding (`font_vi_ff_ops.py`), byte-lock `OS/2.usWinAscent/Descent` + `hhea`, and preserve the `ITALIC` flag (`0x0001`).
   - **Never use neural raster-to-trace or LLM-generated SVG curves** (`FontDiffuser`, `VQ-Font`, `StarVector`, `VecGlypher`): they produce jagged nodes, self-intersections, and broken stem weights.
   - For CID-keyed `CFF`, broken `cmap`, or ultra-thin chalk/rough fonts (`edge_roughness >= 1.20` + `stroke_ratio <= 0.08`, e.g., `DK Crayon Crumble`), route to Mode C (`render-p1` `\p1`) or a `FontDNA-V2` twin.
2. **Handoff to Tier 2 ([vi-font-refinement.md](vi-font-refinement.md))**: Always save `--save-recipe <recipe.json>` in Tier 1 and open `qa_sheet.png`/`qa_bord4.png` via `read_file`. When fine per-mark or per-glyph tweaks are needed, continue in [vi-font-refinement.md](vi-font-refinement.md) (`tweak` or `export-svg` → VectorCraft).

---

## Gather Complete Reference Samples Before Tracing

Inspect multiple sharp native frames at identical scale with no test subtitles overlaid. Letters inside wipes, splits, or occlusions may only be half visible—never treat a partial view as the full silhouette. (In the JAPAN BRANCH case, the left stem of `B` was drawn too thin because two moving halves overlapped; wait for a fully unobstructed frame before locking proportions.)

Rectify perspective/scale of the ROI onto the reference frame when needed. Keep reference crops and traced contours separate; never trace blur, grain, or antialiasing into noisy vertices. Derive construction rules from visible letters: stem weight, terminals, joins, counters, cap height, baseline, aperture, and aspect ratio. Infer missing characters from those rules and note which glyphs were designed by extrapolation.

## Building Truly Editable Fonts

Use `fontTools` and appropriate pens to build TTF/OTF from contours, verifying the exact API of the installed version before writing a generator. Preserve outlines, metrics, `cmap`, and internal family/style names in source—never deliver a stitched `\p1` shape when an editable font was requested. Build only the glyphs required for the sign first; do not draw a full alphabet unless needed.

Use one consistent unit system across all glyphs. Separate outline width, advance, left/right sidebearings, and kerning; identical bounding boxes do not guarantee even spacing. The `\fn` family name in ASS must match the font's internal name, not its filename. Bump version or clear renderer/font caches when updating fonts, and check fontselect logs to prevent stale or fallback loads.

Base `A` and accented `A` variants must reuse the exact same stem and metrics. Design diacritics to match the face's stroke weight, angle, terminals, and whitespace—shrinking a random mark on top rarely fits. Inspect stacked circumflex/breve + tone marks, dot-below under baseline, `Đ/đ`, and accented letters at both target render size and specimen sheet scale.

Vertical bounds must contain the tallest/lowest accented glyphs; check ascender/descender and renderer vertical metrics. Never expand vertical bounds and accidentally shift scale/position—compare renders on the same baseline before/after. Verify both NFC precomposed glyphs and combining sequences on real copy; having precomposed glyphs does not guarantee combining marks shape properly.

## Visual & Spacing Verification

Build specimen sheets at **identical font size and scale** on a shared baseline with metric boxes and visible ink bounds. Never rescale individual glyphs to the same box to prove "uniformity." Compare stem weight, optical height, intentional width, and optical balance (`I`/`B` are naturally narrower than `H`/`N`; pointed `A` may look optically shorter at equal cap height). Adjust by measured reference and visual balance, never forcing monospaced widths.

Render full sentences, accented pairs, and word spaces through the real shaping engine. Fix spacing via sidebearings/kerning instead of per-character ASS positioning hacks that ruin editability. For split signs, lay out the **entire phrase once** around the locked anchor before splitting—never center each half independently.

Inspect silhouettes/counters at `blur=0` first, then with real scene blur. If converting the font to shapes, verify diacritics, counters, baseline, advances, and joins against the font render at identical scale. Keep editable font/source lines (as comments or source files) alongside generators; approved outlines drive downstream shapes rather than re-tracing video at the end.

## Delivering Fonts to the Target Environment

Placing a font beside an `.ass` file does not guarantee players or editors load it. Load directly during test renders, attach in MKV when targeting softsubs, or install locally if requested. Embedded ASS `[Fonts]` require valid uuencoding/section formatting and target-player verification—support varies across players. See [render-performance.md](../qc-delivery/render-performance.md) and [geometry-animation.md](../typeset-motion/geometry-animation.md).

## Windows/GDI Compatibility, Diacritic Geometry & Auto-Kerning (`font_vi_qa.py`, `font_vi_geometry.py`)

- **Auto-Enabled on `patch`:** sets `OS/2.ulCodePageRange1` bit 8 (Windows-1258 Vietnamese) + Vietnamese Unicode ranges, and deduplicates `GSUB`/`GPOS` `LangSys` feature tags **without** breaking ASS `usWinAscent`/`usWinDescent` locks.
- **ASS Line Lock vs. Word/GDI Compatibility:** defaults to `win_locked=True` for exact `libass`/Aegisub baseline parity. Pass `--compat-word` only when the font must also work in Word/Office/GDI, raising `usWinAscent`/`usWinDescent` to cover real stacked uppercase ink (`Ấ Ầ Ế Ề Ố Ồ Ễ Ỗ`) and clearing `USE_TYPO_METRICS` (bit 7) if `sTypoAscender` sits below ink.
- **Post-Horn Auto-Kerning (`--autokern-horn`):** measures horizontal scanline gaps (optional `shapely`) and emits `kern` `PairPos` lookups after `ơ ư Ơ Ư` (and horned compounds) to tighten chronically loose pairs (`ươ`, `ưa`, `ơi`, `ơn`).
- **Standalone QA on Any Localized Font (`qa`):**
  ```bash
  python3 scripts/font_vi_patch.py qa Font_VI.ttf --src Font_Orig.ttf
  python3 scripts/font_vi_patch.py qa Font_VI.ttf --fix --compat-word --autokern-horn --out-font Font_VI_fixed.ttf
  ```
- **Diacritic Geometry & Donor-Free Plan B:**
  - `plan` automatically runs `measure_self_median_strokes` (measuring median vertical stems on `H/I/l/n`, thin horizontals on `H/E/e/o`, and terminals on `r/a/c/f/g` via `cv2.distanceTransform`, no `skimage`) and `measure_acute_grave_slant` (measuring native acute/grave slant symmetry).
  - `refit_contours_extrema_cubic` simplifies synthesized mark contours at horizontal/vertical extrema and sharp corners via `bezier_fit.py`.
  - `verify` attaches `windows_compat` (ink overflow, `USE_TYPO_METRICS`, bit 1258, `CFF` width, `TTF lsb`, duplicate `GSUB/GPOS`) and `diacritic_consistency` (peak-height uniformity across letter groups).
