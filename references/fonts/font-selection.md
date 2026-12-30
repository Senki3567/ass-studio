# Font Selection, Glyph Auditing & Font Package Management

> **Quick-Start**: Never guess fonts from filenames or `PANOSE` · search local inventory with `font_db.py match-font` / `match-image` / `match-attrs` / `search --compact`, and always audit Vietnamese glyphs + fallbacks via `ass_tools.py font-audit --compact`.

Read this when selecting fonts for signs, dialogue, or karaoke, replacing a source font missing Vietnamese diacritics, fixing fallbacks, or preparing attachments. If the user requires reconstructing exact glyphs from footage, switch to [font-reconstruction.md](font-reconstruction.md); a lookalike font cannot replace reconstruction.

## Local Architecture: `font_db.py` (`font_intel.sqlite`)

Never **guess font style from filenames or `PANOSE`** (an audit of 5,094 faces in `~/.local/share/fonts/` found 58.1% with blank/default `PANOSE`, 575 `all-caps`, 169 `vi_fake_cmap`, and 27 family-name collisions between accented and unaccented variants). Use `font_db.py` as the portable local engine (optional external catalog clients placed in `$ASS_STUDIO_PERSONAL_DIR` or `~/.local/share/ass-studio/personal/` are loaded lazily when running `--remote` or `enrich-cc`):

- **`scripts/font_db.py` (Local DB `font_intel.sqlite`)**: Covers **locally installed fonts** (including optional multi-root/external font dirs via `--append`, `source_root`, `license`, `file_available`, `--source-root`, `--license`, `--available-only`, `FontDNA-V2` + `seproDev/fontrec` FP16 neural embeddings, `visual_description`/`visual_tags`/`visual_moods` + FTS5 + `anatomy` + `cap_scale`/`avg_advance_em` + `libass.so.9` rendering). Auto-invokes ONNX from `.venv`, so run directly with `python3 scripts/font_db.py ...`. (`models/fontrec/manifest.json` resolves `fontrec_fp16.onnx`, overridable via `ASS_STUDIO_FONTREC_MODEL`.)

### Font Selection & Replacement Workflows by Scenario

1. **Inspect One Specific Font (Technical + Visual + Collisions, Zero Image Tokens)**:
   ```bash
   python3 scripts/font_db.py inspect /path/to/font_or_family
   ```
   Read `visual_description`, `visual_tags`, `visual_moods`, `anatomy` (`a_story`, `g_story`, `O_shape`, `terminal_shape`), `cap_scale`, `avg_advance_em`, `vi_count`, `vi_fake_cmap`, `case_behavior`, `punct_flags`, and `family_collisions`.

2. **Flow A — Source `.ttf/.otf/.ttc` Lacks Vietnamese Diacritics → Find Closest Replacement**:
   ```bash
   python3 scripts/font_db.py match-font /path/to/orig.ttf \
     --text "Câu tiếng Việt đích" --canonical-only --min-vi-craft 0.7 \
     --remote --contact-sheet /path/to/compare.png --verify-libass
   ```
   - Ranks via ensemble `FontDNA-V2` + `fontrec` embeddings + physical metrics (`width`, `stroke`, `slant`, `roughness`, `tip_roundness`) + strict filtering for missing glyphs in `--text` (catches missing `—` `.notdef` boxes).
   - Use `--canonical-only` to collapse renamed Vietnamese clones (built via `cluster-clones`) and `--min-vi-craft` to filter out low-craft diacritic builds (scored via `audit-vi-craft`).
   - Check **`match_quality`**:
     - `high` (`dna_sim >= 0.85`): strong local match available; pick directly from local DB.
     - `medium` (`0.75–0.85`): verify on the `cap_scale`-normalized contact sheet and cross-check `remote_vi_recommendations`.
     - `low_recommend_remote` (`< 0.75`): local library lacks this style → consult `remote_vi_recommendations` if an optional catalog client is configured.

3. **Flow B — Search by Intent / Visual Vibe (Local FTS5 + Web Semantic `describe`)**:
   ```bash
   # Local inventory (instant, ready to use; supports English & Vietnamese --vibe + --anime-role)
   python3 scripts/font_db.py search --vibe "chữ tròn dễ thương nét cọ" --anime-role sign_title --canonical-only --min-vi-craft 0.7 --no-allcaps --text "Câu tiếng Việt đích"
   python3 scripts/font_db.py search --mood friendly --cc-tag brush-stroke --crisp-diacritics --no-allcaps
   ```

4. **Flow C — Anime Frame / Sign Crop (Offline `fontrec` + `FontDNA-V2`) & Zero-GPU Cross-Script JP→VI (`match-attrs`)**:
   ```bash
   # Clean image-identify workflow: crop + deskew + RGB color-key isolation + pure fontrec (zero cv2)
   # Preprocessing: --crop X,Y,W,H | --rotate DEG | --color #RRGGBB --color-range 35 | --threshold T | --invert
   # Modes: --mode auto (hybrid w/ cv2, auto-fallback to fontrec if cv2 absent) | fontrec (pure cosine, scoring_mode="fontrec_only") | hybrid
   # Multi-key scripts: --script auto|all|vi|latin|ja|ko|zh|cyrillic (max-pools face_fontrec_keys -> matched_script_key; <10ms via .fontrec.fp16.npy cache)
   python3 scripts/font_db.py match-image /path/to/sign_crop.png \
     --crop 10,20,300,80 --rotate -3.5 --color "#FFFFFF" --color-range 35 \
     --mode fontrec --script auto --canonical-only --min-vi-craft 0.7 \
     --text "Câu tiếng Việt đích" --contact-sheet /path/to/img_match.png --verify-libass

   # 100% full-DB partial-slot silhouette search (zero-GPU, zero-cv2, works even if external drive is unmounted;
   # accepts CHAR in AEGHORSaeg or Vietnamese accented variants like ế/á/â with --strip-diacritics)
   python3 scripts/font_db.py match-glyphs \
     --glyph G=/path/to/glyph_G.png --glyph á=/path/to/glyph_a.png \
     --strip-diacritics --canonical-only --top 10 --compact

   # Zero-GPU cross-script JP->VI retrieval from structured attributes or presets
   python3 scripts/font_db.py match-attrs --preset cute_rounded_jp \
     --vi-only --no-allcaps --canonical-only --min-vi-craft 0.7 \
     --text "Câu tiếng Việt đích" --top 12 --contact-sheet /path/to/attrs_match.png --verify-libass
   python3 scripts/font_db.py match-attrs --attrs '{"class":"brush","weight":"bold","slant":"upright"}' \
     --vi-only --canonical-only --text "Câu tiếng Việt đích" --verify-libass
   ```
   - **Same-Script vs. Cross-Script Caveat**: `match-image` (`fontrec` multi-key max-pooling over `face_fontrec_keys`, using `x_height`-normalized pangrams per script) is built for **same-script** identification (e.g., Latin/VI sign crop → VI fonts, or JP sign crop → JP fonts via `--script ja`). For **cross-script JP→VI** replacement (matching a Japanese anime sign's weight/vibe/anatomy to a Vietnamese font), use `match-attrs` (`--preset` / `--attrs`) instead of comparing JP glyph vectors directly against Latin/VI vectors.
   - **Sidecar Cache**: `match-image` auto-builds `<db_stem>.fontrec.fp16.npy` + `<db_stem>.fontrec.meta.json` (invalidated automatically via DB fingerprint; graceful SQLite fallback for `:memory:` or read-only directories) and reports `fontrec_cache_hit` + `matched_script_key` in JSON output.

5. **Flow E — Must Keep Original Font Missing Vietnamese (2-Tier: Automated Draft → Interactive Refinement)**:
   - **Tier E1 — Automated Draft Patching (`font_vi_patch.py` M7.1 inside `ass-studio`)**:
     1. **Check Tier 0 First**: Query `font_db.py` (or open-license VI sources such as `https://vietfont.vn`) to see if a clean localized version already exists (`USE_EXISTING_VI` — verify `cap_scale` and `usWinAscent`).
     2. **Route & Patch (`--profile auto --scope sign`)**:
        ```bash
        python3 scripts/font_vi_patch.py plan /path/to/orig.ttf --ass episode.ass --style Sign_Title --profile auto
        python3 scripts/font_vi_patch.py patch /path/to/orig.ttf --ass episode.ass --style Sign_Title \
          --scope sign --profile auto --out-dir /path/to/Fonts --save-recipe /path/to/Fonts/sign_recipe.json \
          --patch-ass /path/to/episode_vi.ass
        python3 scripts/font_vi_patch.py verify /path/to/orig.ttf /path/to/Fonts/Orig_VI_xxxxxx.ttf \
          --text "Câu tiếng Việt đích" --out-sheet /path/to/qa.png --out-bord4 /path/to/qa_bord4.png
        ```
        - **Tier E1 Outputs**: patched draft font `Orig_VI_xxxxxx.ttf` + `sign_recipe.json` + `qa.png` / `qa_bord4.png` passing all 4 technical gates (`win_locked=True`, `base_px_diff=0`, `collisions=0`, zero `\bord4` seams). M7.1 auto-detects 10 archetypes (Sans/Didone/Script/Condensed/Wide through Hollow 3D, Grunge, Hairline, Pixel 8-bit, Blackletter), but is **not yet the final art-directed pass** for bespoke display faces.
        - **Exception Gate (`BLOCK_TO_P1_OR_TWIN`)**: CID-keyed `CFF`, broken `cmap`, or ultra-thin rough chalk fonts (`edge_roughness >= 1.20` + `stroke_ratio <= 0.08`, e.g., `DK Crayon Crumble`) → route to `font_vi_patch.py render-p1` (`\p1`) or a `FontDNA-V2` twin.
        - **License Caution (`OS/2.fsType`)**: `fsType=0` with empty `nameID 13` does not imply an open license; keep `--scope sign` scoped to local/MKV attachment unless redistribution is licensed.
   - **Tier E2 — Interactive User-Guided Refinement ([vi-font-refinement.md](vi-font-refinement.md))**:
     - When `qa.png`/`qa_bord4.png` shows disharmonious marks or the user gives specific notes (e.g., *"marks slightly thin/thick"*, *"switch stacking layout"*, *"adjust 3D hollow shadow"*, *"redraw Đ in vector"*), switch to [vi-font-refinement.md](vi-font-refinement.md) with `sign_recipe.json` + QA sheets for `tweak` / `export-svg` → VectorCraft → `--rebuild --verify-sheet`.

### Mandatory Rules When Applying Fonts in `.ass`
- **Compensate Height (`\fs`) via `cap_scale` Instead of Distorting `\fscx`**: Factor = `src.cap_scale / cand.cap_scale` (printed as `scale=1.xx` on contact sheets). Keep `\fscx == \fscy` to preserve `O` curves and vertical stems; adjust width subtly with `\fsp` (tracking) if matching legacy sign width.
- **`Bold`/`Italic` Flags & `collision_warning`**: Always apply `recommended_ass_fn`, `recommended_ass_bold`, and `recommended_ass_italic`. If `collision_warning` fires (shared `nameID 1/16` with an unaccented font), prefer a non-colliding family or attach the exact font file.
- **Trial Watermarks & Punctuation Traps**: `Trial` fonts (e.g., `LNTH-Arturo Trial`) may embed `"PERSONAL USE ONLY"` watermarks on `!` or punctuation; legacy `UTM`/`SVN` fonts often lack `—` (`U+2014`) or draw a warning box. Always inspect `missing_text_chars` and review the `--verify-libass` contact sheet once before finalizing.
- **Local DB Maintenance, Craft Audit & Clone Clustering (After Installing New Fonts)**:
  ```bash
  python3 scripts/font_db.py index && python3 scripts/font_db.py enrich-cc
  python3 scripts/font_db.py embed-dna --vi-only && python3 scripts/font_db.py embed-fontrec --scripts auto --vi-only
  python3 scripts/font_db.py audit-vi-craft && python3 scripts/font_db.py cluster-clones
  ```
- **Colab GPU DB Enrichment Pipeline (Embeddings + VLM Semantic Tags)**:
  ```bash
  # 1. Dual neural embeddings (FontDNA-V2 + seproDev/fontrec FP16; add --with-dino for DINOv2)
  python3 scripts/font_db.py export-specimens --out-dir work/specimens/
  python3 scripts/colab_bridge.py run embed --mode ephemeral --gpu T4 --dry-run --compact -- --specimens-dir work/specimens/ --out-dir work/embeds/
  python3 scripts/font_db.py import-embeddings work/embeds/

  # 2. VLM semantic/mood/anime-role enrichment (Qwen3-VL-8B/32B-FP8 or gemini)
  python3 scripts/font_db.py export-vlm-sheets --out-dir work/vlm_sheets/
  python3 scripts/colab_bridge.py run font-vlm --mode ephemeral --gpu T4 --dry-run --compact -- --sheets-dir work/vlm_sheets/ --out-jsonl work/vlm_enrichment.jsonl
  python3 scripts/font_db.py import-vlm-enrichment work/vlm_enrichment.jsonl
  ```

## From Reference Frame to Candidate Shortlist

Extract sharp frames at native size and color; consider sign role, viewing size, density, and graphic context. Measure stem weight, serifs/terminals, aspect ratio, x-height/cap height, signature glyphs, weight, spacing, slant, counters, and roundness. Group candidates by visual class (serif, sans, brush, handwritten, pixel, digital, chalk, display) and filter by observed anatomy. [Phos: font collection and categories](https://phoscity.github.io/Phos-Fansubbing-Guide/Typesetting/Font/).

Treat `PANOSE` as advisory only when `panose_valid = 1`; never rely on PANOSE distance for Kanji or Vietnamese diacritics. [Monotype: PANOSE Metrics Guide](https://monotype.github.io/panose/pan2.htm).

## Isolating Font, Layout & Weight Errors

When a sign "doesn't match yet," isolate causes instead of changing font, scale, spacing, and border simultaneously:

1. Pick a few anatomically close candidates and render the **entire real Vietnamese phrase** on the same baseline, size, and renderer. Specimen sheets must show true stroke weight and word spacing—never stretch individual glyphs into uniform boxes. If diacritics are missing, inspect which exact glyph triggered fallback before discarding or re-laying out.
2. Lock the font and fit overall height/width; then tune advance, spacing, line breaks, and anchor. Horizontal scaling can match width while ruining stems/counters, so inspect signature glyphs rather than total bbox alone. Match style and visual hierarchy between JP source and VI translation rather than forcing different strings into identical silhouettes.
3. If text looks too heavy or muddy, render fill-only first, then add border and blur sequentially. If fill is right, tune layers/outline rather than swapping weight; if only specific pairs crowd, inspect shaping/sidebearings/kerning before increasing whole-line `\fsp`.
4. When test renders and player output diverge, audit the exact font file/internal face, fontselect logs, attachments, and font cache in the **target** environment. Never alter copy or swap fonts to work around an asset-loading bug.

## Testing with Real Copy

Read internal family/style names rather than filenames; distinguish TTF/OTF/TTC and faces within collections. Render the full real sentence in the target renderer at actual font size, scale, border, shadow, blur, color matrix, and scene background. Test signature Vietnamese glyphs and stacked combinations: `Đ/đ`, `ă/â/ê/ô/ơ/ư`, toned vowels, and tall stacks (`Ậ Ằ Ề Ỗ Ự`). Check missing glyphs, partial fallback (e.g., `—` `U+2014`), faux bold/italic, drifted marks, kerning, and line breaks.

## Packaging

Keep your browsing library separate from **actually used** delivery fonts. Reconcile `\fn`, Styles, and internal font faces; bundle only required fonts and respect licensing/distribution rules. MKV attachments, ASS `[Fonts]`, direct font directories, and system-installed fonts behave differently—verify on the target player with fontselect logs and real stills.
