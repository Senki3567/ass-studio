# Interactive Vietnamese Font Refinement (`vi-font-refinement` — Tier 2)

Standard specification for **Tier 2 — User-Guided Vietnamese Diacritic & Glyph Refinement** (built directly into `ass-studio`, following **Tier 1: Automated M7.1 Draft Patching** via `scripts/font_vi_patch.py`).

## 1. Responsibility Split (Tier 1 Automated Draft vs. Tier 2 Interactive Refinement)

| | Tier 1: Automated Draft (`font-selection.md` Flow E1) | Tier 2: Interactive Refinement (`vi-font-refinement.md`) |
|---|---|---|
| **Goal** | Quickly build a technically clean Vietnamese base font for `.ass` / batch signs | Polish the draft to match exact visual expectations or user critique |
| **Inputs** | Original unaccented font (`orig.ttf/otf/ttc`) + `.ass` | **Tier-1 Handoff Bundle**: `Orig_VI_xxxxxx.ttf` + `sign_recipe.json` + `qa_sheet.png`/`qa_bord4.png` |
| **Core Actions** | `plan --profile auto` → `patch --scope sign --save-recipe` → `verify` | Inspect QA sheets → map feedback to `tweak --profile / --set` (4 levels) or `export-svg` → VectorCraft → `--rebuild --verify-sheet` |
| **Exit Criteria** | `win_locked=True`, `base_px_diff=0`, `collisions=0`, full glyph coverage | Resolves targeted visual flaws without breaking any of the 4 technical invariants |

> If starting directly from an original font without a `recipe.json`, run a quick Tier-1 bootstrap first (use `typesetting_fonts.py detect frame.png --identify` first if the source font family is unknown):
> ```bash
> python3 scripts/font_vi_patch.py patch /path/to/orig.ttf --scope sign --text "Câu đích" --profile auto \
>   --out-font /path/to/Fonts/Orig_VI.ttf --save-recipe /path/to/Fonts/sign_recipe.json
> python3 scripts/font_vi_patch.py verify /path/to/orig.ttf /path/to/Fonts/Orig_VI.ttf \
>   --text "Câu đích" --out-sheet /path/to/qa_v0.png --out-bord4 /path/to/qa_v0_bord4.png --compact
> ```
> `verify` emits additive **`diacritic_metrics`** (`[{char, base_to_mark_gap_upm, mark_to_tone_gap_upm, mark_vs_stem_stroke_ratio, right_clearance_upm, slant_delta_deg}]`) computed from actual `fontTools` contours / rendered alpha bbox so Level 1–3 `tweak` edits use **exact measured UPM deltas** instead of guessing from screenshots.

## 2. Hard Technical Invariants (Never Break During `tweak`)
1. **Locked Vertical Metrics (`OS/2.usWinAscent/Descent`, `hhea`)**: Never expand vertical bounds because `libass` derives `\fs` scaling from `usWinAscent + usWinDescent`.
2. **Contour Winding (`CW/CCW`) & `weld_union`**: Keep `Đ/đ/Ơ/ơ` = `(cw=1, ccw=1)` and `Ư/ư` = `(cw=1, ccw=0)` on clean fonts; preserve internal `CCW` cutouts on `hollow_outline` and `distressed_textured` faces so fills never invert or leak `\bord` seams.
3. **Preserve `ITALIC` Flag (`0x0001`)**: Normalize output weight to `usWeightClass=400`/`Bold=0`, while preserving the `ITALIC` bit on slanted faces so `base_px_diff == 0` in `libass`.

## 3. 4-Level Refinement Loop (`tweak`)

Always read **`diacritic_metrics`** from `verify --compact` JSON AND open `qa_sheet.png` & `qa_bord4.png` via `read_file` before tweaking (size adjustments from measured `base_to_mark_gap_upm`, `mark_to_tone_gap_upm`, `mark_vs_stem_stroke_ratio`, `right_clearance_upm`, and `slant_delta_deg`, never blind UPM guesses), escalating from coarse to fine:

### Level 1 — Switch M7.1 Profile or Global Parameters (`--profile`, `--set`)
List all 11 profiles with `python3 scripts/font_vi_patch.py --list-profiles` (`auto`, `standard_sans`, `high_contrast_serif`, `script_italic`, `condensed_narrow`, `wide_heavy_display`, `hollow_outline`, `distressed_textured`, `allcaps_compact`, `hairline_light`, `angular_pixel_display`).
```bash
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --profile allcaps_compact \
  --set stack_layout=compact_side \
  --set mark_scale_x=0.88 \
  --set hollow_shadow_dx=24 --set hollow_shadow_dy=10 \
  --set global.dcroat_bar_thickness_mult=1.20 \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v2.png --verify-bord4 /path/to/qa_v2_bord4.png
```

### Level 2 — Per-Diacritic-Class Tuning (`marks.<mark_name>.*`)
```bash
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --set marks.hookabove.weight_delta=8 --set marks.hookabove.sx=1.10 \
  --set marks.tilde.sy=0.92 \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v3.png --verify-bord4 /path/to/qa_v3_bord4.png
```

### Level 3 — Per-Glyph Tuning (`glyphs.<char>.*`)
```bash
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --set glyphs.Ề.dx_tone=-28 --set glyphs.Ề.dy_tone=-12 --set glyphs.ớ.adv_delta=35 \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v4.png --verify-bord4 /path/to/qa_v4_bord4.png
```

### Level 4 — Manual Vector Sculpting (`export-svg` → VectorCraft → `svg_path` / `render-p1`)
```bash
python3 scripts/font_vi_patch.py export-svg /path/to/Fonts/Orig_VI.ttf --chars "Đ,Ơ,Ự" --out-dir /path/to/svg_edit
python3 scripts/font_vi_patch.py tweak /path/to/Fonts/sign_recipe.json \
  --set glyphs.Đ.svg_path=/path/to/svg_edit/U+0110_Đ.svg \
  --rebuild --out-font /path/to/Fonts/Orig_VI.ttf \
  --verify-sheet /path/to/qa_v5.png --verify-bord4 /path/to/qa_v5_bord4.png

# Or emit ASS \p1 vectors directly (for short 1–3 word signs / CID-CFF)
python3 scripts/font_vi_patch.py render-p1 /path/to/orig.otf --text "Đêm Hè" --fontsize 72
```

## 4. User Feedback → `tweak --set` Parameter Map

| User Feedback | `recipe.json` Parameter | Reference Values (at `UPM=1000`; double for `UPM=2000`) |
|---|---|---|
| *"All marks are too small / too large"* | `global.mark_scale_x`, `global.mark_scale_y` | `1.12` (+12%) / `0.88` (-12%) |
| *"All marks are too thin / too heavy"* | `global.mark_weight_delta` | `+6` to `+14` (heavier), `-4` to `-10` (thinner; auto-clamped safely) |
| *"Marks sit too close / too far from base"* | `global.gap_base_mult` | `1.25` (higher) / `0.78` (closer) |
| *"Stacked marks (`Ậ/Ằ/Ề/Ỗ`) touch / feel detached"* | `global.gap_stack_mult` | `1.30` (spread apart) / `0.75` (tighten) |
| *"Specific mark (`acute`, `grave`, `hookabove`, `tilde`, `dotbelow`, `circumflex`, `breve`) needs adjustment"* | `marks.<mark_name>.sx`, `.sy`, `.weight_delta`, `.shear_deg`, `.dx`, `.dy` | Adjust scale, stroke weight, slant, or offset per mark class |
| *"Mark slant doesn't match italic angle"* | `global.slant_override_deg` | Positive degrees leaning right (e.g., `12.0`, `18.0`) |
| *"`Đ/đ` crossbar is too thin/thick or high/low"* | `global.dcroat_bar_thickness_mult`, `global.dcroat_y_frac` | `1.25` (+25% thicker); `0.45`–`0.56` (height fraction on stem) |
| *"`Ơ/ơ/Ư/ư` horn size or position is off"* | `global.horn_scale`, `global.horn_dx`, `global.horn_dy` | `horn_scale=0.88`..`1.15`; `dx`/`dy` in UPM (`-20`..`+25`) |
| *"Pre-stacked donor marks look clunky; want separate SDF assembly"* | `global.disable_prestacked` | `true` (disables pre-stacked donor, switches to layered SDF assembly) |
| *"Marks on one specific glyph (`Ề`, `Ỗ`, `ớ`, `ả`) are off"* | `glyphs.<char>.dx_tone`, `.dy_tone`, `.dx_mark`, `.dy_mark`, `.sx_mark`, `.sy_mark` | `dx_tone=-25`, `dy_tone=+18` |
| *"`Ơ/Ư` collides with or gaps too wide before next letter"* | `glyphs.<char>.adv_delta` | `+40` (widen right side), `-30` (tighten) |
| *"3D hollow shadow depth looks wrong or should be flat"* | `hollow_shadow_dx`, `hollow_shadow_dy` | `auto` (measured), `28` / `12` (deeper extrusion), `0` (flat outline) |
| *"Grunge speckles too heavy/sparse or skip donor"* | `texture_mode`, `donor_policy` | `erode_only` / `erode_and_speckle`, `prefer_native_or_synth` |
| *"Switch overall diacritic style (condensed/serif/script...)"* | `profile` (or `--profile <name>`) | `condensed_narrow`, `allcaps_compact`, `high_contrast_serif`, `script_italic`... |
| *"Replace 1 glyph with a hand-edited / VectorCraft SVG"* | `glyphs.<char>.svg_path` | Absolute `.svg` path with standard `viewBox="0 0 UPM UPM"` |

## 5. M7.1 Profile Parameters (`--profile` & `--set <key>=<val>`)

| M7.1 Parameter | Valid Values | Quick Purpose |
|---|---|---|
| `stack_layout` | `vertical`, `compact_vertical`, `compact_side`, `compact_pixel` | Change stacked mark layout (`compact_side` tucks acute/grave/hook beside `^`) |
| `mark_style` | `auto`, `smooth`, `angular_geometric`, `blackletter_nib`, `pixel_grid` | Synthesized mark geometry (`pixel_grid` snaps to 8-bit square grid) |
| `horn_attach` | `standard`, `didone_ball`, `calligraphic_exit`, `tight_condensed`, `angular_chamfer`, `blackletter_nib`, `pixel_grid`, `hollow` | Style and attachment geometry for `Ơ/ơ/Ư/ư` horns |
| `dcroat_mode` | `standard`, `hairline_serif`, `condensed`, `heavy_slab`, `blackletter_diamond`, `pixel_grid`, `hollow` | `Đ/đ` bar style (`dcroat_max_cap_frac` raises thickness cap up to `0.26*cap_h`) |
| `hollow_mode` / `texture_mode` | `none`/`outline_match`; `none`/`erode_only`/`erode_and_speckle` | Toggle hollow mark cutout or grunge edge erosion + speckles |
| `hollow_shadow_dx` / `hollow_shadow_dy` | `auto` or float UPM | 3D extruded shadow offset for hollow outline faces |
| `donor_policy` | `dna_best`, `prefer_native_or_synth`, `pixel_synth` | Borrow marks from FontDNA-V2 donor vs. synthesize from style |
| `weight_match_mode` | `standard`, `hairline_true`, `didone_contrast`, `heavy_match`, `brush_bold` | Stroke weight matching mode (`min_stroke_floor` sets thin-stroke floor) |
| `slant_follow` / `max_mark_slant_deg` | `0.0`–`1.0`; default `18.0` (`24.0` for `script_italic`) | Controls how strongly marks follow italic slant |
| `eth_verify` / `pixel_grid_step` | `true`/`false`; float UPM (`0` = auto) | Verify `0x00D0` matches `D`; manually lock pixel grid step |

After **every** `--rebuild`, verify `win_locked == true`, `base_px_diff == 0`, `collisions == 0`, `missing_vi == []`, and inspect both `--verify-sheet` and `--verify-bord4` via `read_file`.

## 6. Cel-Ink Hand-Drawn Wobble Font Workflow (`scripts/cel_font.py`)

For hand-drawn cel titles needing subtle organic edge wobble without baking entire text into bloated `\p2` drawings, generate a TrueType (`glyf` TTF) variant via `scripts/cel_font.py` after finalizing diacritics:

```bash
python3 scripts/cel_font.py input.ttf --out output_cel.ttf \
  --wobble-px 0.45 --step-px 2.0 --ref-fontsize 120 \
  --family-suffix " Cel" --seed 42 --strip-hinting
```

- **Mechanism:** scales wobble amplitude by `head.unitsPerEm` and `--ref-fontsize` (no hardcoded divisor), resamples contours, applies seeded 3-harmonic normal noise + 3-tap `[0.18, 0.64, 0.18]` smoothing, emits all-off-curve quadratic B-splines (`qCurveTo`), updates `name` IDs `1, 2, 3, 4, 6, 16, 17`, and strips hinting tables (`prep`, `cvt `, `fpgm`) when `--strip-hinting` is set.
- **Hard Limits:** supports TTF (`glyf`) only (not CFF/OTF directly). **Desync Warning:** if companion layers (shade/grain) in the `.ass` use baked text clips (e.g., `text_clip_p2`), editing the text content in ASS **will desync** those clips until they are re-rendered and re-extracted at target `PlayRes`.
