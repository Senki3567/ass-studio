# Continuous Palettes & Color Preservation Across Matrix Changes

Read this when editing per-character/per-line gradients, cycling palettes, or masks whose colors shift after resampling/migration. Footage-relative grading lives in [visual-reasoning.md](../typeset-motion/visual-reasoning.md); this document covers color invariants and pipeline behavior.

## Full-Palette, Phase-Continuous Gradients

Extract the actual palette and any colors requested for removal from the source, separating anchor colors from interpolated values. "All 6 colors cycling evenly" requires every color to participate in the full cycle, not just mint appearing at the start while the remaining 5 cycle. Anchor count differs from unique RGB codes after interpolation. Never expand a palette to 8 when the final brief reverted to 6.

Define global sequence progress by visible grapheme/length or by time depending on the effect. Carry phase across line boundaries instead of resetting on each line when continuous color flow is requested. Choose cycle density and interpolation independently: speeding up the cycle does not replace smooth per-character interpolation. Do not count override tags, invisible spaces, or source references as colored characters unless the design calls for it.

Inspect end-of-line → start-of-next-line color continuity, visible RGB step deltas, full anchor coverage, and balanced distribution. Punctuation or spaces may advance hue continuously even with no visible pixels—verify by rendering. If a line's style uses an outline gradient, keep the `3c` channel separate rather than converting it into a fill gradient for script uniformity.

For palette-only edits, modify only the requested RGB channels. Preserve alpha, outline/blur, timing, character positions, layers, tags, and text; never blanket-replace every `&H...&` token since alpha and other fields also use hex notation. The 25-line reference case required special handling for lines 12–13 and removing two flat colors while preserving border gradients.

## YCbCr Matrix Is More Than a Label

Per the [libass ASS File Format Guide](https://github.com/libass/libass/wiki/ASS-File-Format-Guide#ycbcr-matrix), the matrix header interacts with video range/matrix in how hosts interpret colors, and hosts differ. [Aegisub Resampler](https://aegisub.org/docs/latest/resolution_resampler/) assists with resampling, but aspect-ratio changes do not preserve blur or 3D rotations exactly. Never treat a header edit or formula conversion as proof that visual appearance was preserved.

An old chat suggested "just change the header to `TV.709` and keep tags." Do not apply that as a universal fix: changing the header can alter rendered pixels, and converters also modify styles/tags. First clarify the goal: preserve the QC'd appearance, or re-author for the new raw's metadata. Work on a copy and keep prior renders as reference.

## Controlled Comparisons

Record raw hash, matrix/range/transfer/primaries/SAR, ASS header, colors across styles/overrides/`\t`, renderer/player/video provider, and display pipeline. Compare the raw **without subtitles** before and after to verify whether the video provider changed image interpretation. If the background shifted while subtitles did not, sampling mask colors in a new screenshot will send you chasing the wrong pipeline.

Capture at identical native PTS under a fixed configuration. Compare opaque mask interiors, antialiased/blurred edges, fill/outline colors, and alpha over real footage; translucent colors depend on the background. Test header-only edits separately from full conversions to isolate which change caused a shift—never alter matrix, range, and palette in a single test. Keep fonts and render resolution identical.

When appearance matching is needed after migration, fit colors/alpha against the target renderer using scene samples across the full palette and graded frames. Rounding/clipping, color management, and HDR can prevent bit-exact equality. RGBA overlays from the `libass` helper do not emulate every host's color mangling or blending, so they are insufficient for matrix sign-off. Report metrics/diffs and tested targets instead of promising "100% lossless 601→709."

### Standard `RGB24 -> BT.709` FFmpeg Burn-In Pipeline (FFmpeg 6.x–8.x)

Never run `-vf ass=...` directly on `yuv420p`, as FFmpeg may assume BT.601 or blur colors via chroma subsampling. **FFmpeg >= 7.1 note**: passing output flags `-colorspace/-color_primaries/-color_trc` pushes back into `libavfilter` negotiation—tag metadata with `setparams` at the end of `-vf` plus `-x264-params` VUI instead of output flags. Also handle `color_range` (`pc` → `tv`), `pal8`, exclude `attached_pic` (cover art) in `-map`, and warn on HDR sources:

```bash
ffmpeg -i input.mp4 \
  -map 0:v:0 -map 0:a? -sn -dn \
  -vf "scale=in_color_matrix=bt709:in_range=tv:out_color_matrix=bt709:out_range=full,format=rgb24,ass=sub.ass,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv" \
  -c:v libx264 -x264-params colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off \
  output_preview.mp4
```

Verify numeric gamma with a **50% grey test patch (`RGB 128`)** (jumping to `150+` signals a Rec.709 `2.4` vs. sRGB `2.2` vs. QuickTime `~1.96` gamma shift; never approve color in QuickTime). If paths contain `[brackets]` or spaces, create a temporary symlink in a clean directory (or use `scripts/visual_evidence.py preview-burn`).

### Mask Color Matching & `YCbCr Matrix` Sign-Off: Measure in Real `mpv` (Never `ffmpeg -vf ass`)

- **Separate the two purposes:** the FFmpeg chain above (including `visual_evidence.py preview-burn`) is strictly for **layout, tracking, cadence previews, and hardsub encoding** — **never use `ffmpeg -vf ass` to color-match masks** or sign off on `YCbCr Matrix`.
- **FFmpeg 601→709 matrix trap:** `ffmpeg -vf ass` (especially direct runs) often converts ASS colors via BT.601 onto a BT.709 frame, artificially brightening warm/saturated hues (e.g., orange) by ~`+9..10 R, +9 G` inside FFmpeg alone. Even wrapped in `format=rgb24`, `vf_subtitles` ignores the ASS `YCbCr Matrix` header and adds `yuv420p`/H.264 compression error. Darkening a mask to hit `Δ=0` in FFmpeg will cause it to drop `-9..10 RGB` into a dark/muddy patch in real `mpv` or Aegisub (which properly honor `YCbCr Matrix: TV.709`).
- **Authoritative mask measurement:** always render a PNG frame directly with a clean `mpv` instance (user config/shaders disabled to prevent color-management drift) at the exact timestamp, then compare mask color against adjacent background pixels on that image:

```bash
mpv --no-config --vo=image --vo-image-format=png --vo-image-outdir=work/mpv_qc \
  --sub-file=candidate.ass --start=00:01:23.450 --frames=1 raw.mkv
```

If `mpv` is unavailable, capture directly from Aegisub or the target player and record the exact renderer in the QC report.

## Isolating Color, Alpha & Softness Mismatches

Hold frame, renderer, font, and background constant, then vary one factor at a time. Composite color shifts can stem from foreground, alpha, border/glow, or the video pipeline. The simple blend model `C = alpha*F + (1-alpha)*B` shows that a single pixel `C` cannot uniquely determine both `F` and `alpha`; color management, gamma, and host blending complicate it further. Sample opaque interiors for fill color, edges/halos for blur, and multiple backgrounds for alpha where available. Never alter an entire song's palette to fix one semi-transparent mask that only looks off over a single shot.

When text looks too soft or heavy, render fill-only first, then layer outline, blur, and glow incrementally. Compare stroke core, halo width, opacity, and streak direction separately. Increasing blur vs. increasing alpha yields different footprints even with similar bounding boxes; directional motion trails require direct evidence rather than fabricating ghost copies on adjacent frames. Keep layer roles distinct so subsequent tuning targets the right parameter.

When colors shift across a shot, use the same registered ROI and compare unsubbed raw first. Separate real footage grading, lighting/surface changes, and player interpretation. Author subtitle color/alpha curves only after confirming what actually needs tracking; keep hard jumps at cuts if the raw actually cuts.

## Editing Text While Preserving Gradient Design

Before changing text, identify whether the gradient depends on glyph index, x-position, grapheme, syllable, time, or global sequence phase, and which fill/outline/alpha channels may change. Keep approved anchors, phase, and clocks, then recompute the mapping for the new string using that exact mechanism. A geometric-position gradient cannot be preserved simply by distributing colors evenly by character count.

Linear sRGB interpolation via `i/(M-1)` should be kept only when the source actually uses sRGB (or two very close hues). Note that `libass \t(\c)` always interpolates linearly in **8-bit RGB**, which creates muddy/grey midpoints between complementary hues (blue→yellow, green→red). For new gradients or OP/EDs, prefer **OKLab / OKLCH** (`motion_studio.py clip-gradient --space oklab|oklch`, Ottosson matrices); **enforce the `C < 0.02 → fall back to OKLab` guard** in OKLCH to prevent rainbow banding on neutrals (grey/white/black) from degenerate hue `H`. On dark backgrounds, favor `L = 0.70–0.85, C = 0.12–0.18` and add 3–5% grain to suppress banding. Emit ASS colors as `&HBBGGRR&` with inverted alpha; never blanket-replace hex tokens or split combining marks into standalone characters.

Verify the edited line with the actual shaped font: color joins, spaces/punctuation, Vietnamese diacritics, outlines, and highlights/outros. Test longer/shorter strings or deleted repeats on a candidate to confirm the mapping generalizes; a no-edit roundtrip proves only the untouched original.

## HDR Sources (PQ/HLG/BT.2020), sRGB Gamma Dark Fringe & Dual-Layer OKLab Contrast

- **Detect & tone-map HDR sources before sampling/previewing:** when raw video has `color_transfer` of `smpte2084` (PQ) or `arib-std-b67` (HLG) or `color_primaries=bt2020`, never sample raw RGB or run `ass=` directly (output turns washed-out grey with severe color drift). Use `video_frames.py --tonemap auto` and `visual_evidence.py preview-burn --tonemap auto` (inserting linear `zscale` + `tonemap=hable:desat=0` down to `BT.709 SDR` before `ass=`, while retaining `format=rgb24` against 4:2:0 chroma artifacts).
- **HDR player configuration (`mpv`):** ASS encodes 8-bit SDR colors only; on HDR displays, recommend `--sub-hdr-peak=100` to `203` nits (avoiding blinding 1000-nit white subs) and note that `--blend-subtitles=yes` (blending in video space pre-color-management) vs. `no` (blending post-CMS in display space) noticeably alters halo/alpha brightness.
- **Compensate sRGB gamma dark fringe on semi-transparent text/borders:** because `libass` and many players alpha-blend in gamma-encoded sRGB (~2.2) rather than linear light, antialiased edges between high-luminance complementary colors (e.g., bright red over green) produce a thin *dark fringe*. On clean signs, counter it with a subtle `\blur0.5–0.8` plus a thin soft border tinted toward the background instead of cranking core saturation.
- **Dual-layer OKLab $\Delta L$ readability check (`visual_evidence.py readability-check`):** go beyond raw core-vs-background contrast; measure two layers separately using Public Domain OKLab math: (1) **Core vs Border** (glyph vs. outline) and (2) **Outer Sign vs Background Ring `3–8 px`** (outer edge vs. immediate surrounding ring). Minimum target for legible dialogue and signs: `OKLab |ΔL| >= 0.45` (or WCAG `>= 4.5:1`); warn below `0.35`.
