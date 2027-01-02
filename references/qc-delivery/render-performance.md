# Softsub Rendering & Performance

> **Quick-Start**: Separate **byte reduction** from **render-cost reduction** · prioritize hits across `libass`'s 5 cache tiers and shrink rectangular bitmap area · avoid `\be` and `\t(\blur)` (cross-fade `\alpha` between 2 static layers instead) · optimize automatically via `ass_optimize.py --minify --factor-styles --split-islands --coalesce-gradients --prune-invisible --verify-rgba --compact` · locate weak-hardware bottlenecks via `libass_render.py --summary-stats --hotspot-by layer --cache-mb 16`.

## Cost Model & `libass`'s 5 Cache Tiers

`libass` outputs a linked list of `ASS_Image` nodes (each a single-channel alpha bitmap + RGBA color + `(x, y)` offset) for the player to blend over video. **Total bitmap area and cache hit rate** govern weak-device speed; fewer events or smaller ASS byte size do not guarantee faster rendering. Foundational reference: [arch1t3cht — renderer internals](https://gist.github.com/arch1t3cht/8cb1793beb72d30e334c7c46ff8c1080).

| `libass` Pipeline Tier | Cache Key (changing = **cache miss**) | Changes That Stay **cache hit** | Bottlenecks & Practical Rules |
|---|---|---|---|
| **1. Parse & Shape** | Text/tag strings, `\p` coordinates | — | 30–70 MB FBF files slow load/seek and eat RAM; `\p1` changing vertices every frame reparses continuously. |
| **2. `outline_cache`** | Glyph/`\p`, `\fn`, `\fs`, `\fsc*`, `\fr*`, `\fa*`, `\bord`, `\shad` | Integer `\pos`, `\move`, `\c`, `\alpha`, rect `\clip` | Animating `\fsc*`/`\fr*`/`\bord` per frame forces re-stroking every frame. Hiding borders with `\3a&HFF&` while `Outline>0` still pays stroke cost → always set `\bord0` in Style. |
| **3. `bitmap_cache`** | Tier 2 + **subpixel phase** + `\blur`/`\be` | Integer `\pos`, `\c`, `\alpha`, rect `\clip` | Changing fractional `\pos` every frame breaks bitmap reuse. `\blur` cost/pixel is near **$O(1)$ in strength `S`**, but **expands bitmap width/height by `~7 × S` px** (scaled by `DisplayRes/LayoutRes`). **Never use `\be`** (scales poorly with strength and resolution). |
| **4. `composite_cache` & `\clip`** | Merged run + `\blur` + fill subtraction + fractional `\shad` + vector `\clip` | Rect `\clip(x1,y1,x2,y2)`, integer `\shad` (in display pixels) | **Integer `\shad`** only shifts `(x,y)` (free); fractional `\shad` must copy/shift pixels. **Never use a rectangular vector `\clip`** (downgrade to rect `\clip`); keep vector `\clip` bounds as tight as possible. |
| **5. `ASS_Image` overdraw** | Total node count & total blended area | — | 100-strip 1px `\clip` gradients or heavy layer stacks create huge overdraw, choking old iGPUs and Web WASM (`JASSUB`). |

**5 counter-intuitive rules to keep top of mind:**
1. **Bitmaps are Rectangles:** `libass` merges all glyphs/shapes in a *run* into **one single rectangular bitmap** before running `\blur`. Angled text (`\frz45`), two words separated by `\N`/spaces in one run, or a `\p1` with separated islands all force blur across empty space in between → split islands (`ass_optimize.py --split-islands`) to cut bitmap area 5–20× with 0-pixel difference.
2. **File-Size vs. Render-Speed Paradox (Cache Sharing):** Clipping out occluded `\p1` contours *differently every frame* (like `ASSWipe`) turns 1 shared cached shape into `N` unique shapes (100% cache miss). Likewise, **baking vector `\clip` into `\p1`** helps only on static/short signs (faster + allows edge blur); on a static shape repeated across many frames under a moving vector `\clip`, **keep the original shape** (or pack via `ass2ttf`) so it hits cache.
3. **Static-Layer Alpha Cross-Fade:** To animate blurriness, cross-fade `\alpha` between one crisp static layer and one pre-blurred static layer instead of running `\t(\blur)` every frame and thrashing `bitmap_cache`. When `\bord > 0`, `libass` blurs the **outline**; only when `\bord0` does it blur the **fill**.
4. **4K/HiDPI Window Resolution Trap:** Playing 1080p video on a 4K display without `--blend-subtitles=video` makes `mpv` render ASS at window resolution (4× bitmap area, 2× `\blur` padding). Profile hotspots with `libass_render.py --summary-stats --hotspot-by layer --cache-mb 16` (and test `--size 3840x2160` for HiDPI) or `bisect-to-isolate`.
5. **Never Round to `0` or Strip Tags by Eye (*Zero-Discontinuity & Fansub Tricks*):** Many ASS tags have a **step discontinuity at exact `0`** — `0` disables a render pass entirely, whereas any tiny positive value (`0.0001`, `1e-7`) enables that pass. Classic fansub tricks: **shadow trick** (`\ko0\shad0.0001` or `\1a&HFF&\shad0.0001` to stack a zero-offset `\4c`/`\4a` shadow layer), `\k0`/`\ko0`/`\kf0` (instant color/border state switch, not junk), `\bord0.0001` (enables outline pass and redirects `\blur` from fill to outline), or `\frz0.0001`/`\fsp0.0001`. **Hard rule:** never round small positives to `0` or use an epsilon to strip style-matching tags (strip only on exact `==` equality to the Style default); verify any visually risky optimization directly in `libass` (`--verify-rgba` / `inspect_frame`) and roll back immediately on pixel diff.

## Render in the Right Environment

Probe video resolution, SAR, and colorspace; read `PlayRes`/`LayoutRes`/`ScaledBorderAndShadow` and fonts. Load project fonts, inspect `fontselect`/fallback logs, and verify Vietnamese diacritics. Inspect both standalone ASS alpha and composited frames over raw at target display size. VSFilter and other renderers can differ from `libass`—never promise cross-engine parity from one engine.

`libass_render.py` uses system `libass`, explicit `--font-dir`, and explicit timestamps (never pulling fonts from unrelated repos). It reports bitmap count/area and `ass_render_frame` CPU time; PNG encoding and compositing time are excluded from that CPU number.

```bash
python3 scripts/libass_render.py effect.ass --font-dir Fonts --size 1920x1080 --storage-size 1920x1080 --times-ms 116783 117250 118000 --png-dir work/rgba --report work/render.json
python3 scripts/libass_render.py effect.ass --font-dir Fonts --size 1280x720 --storage-size 1920x1080 --times-ms 116783 117250 118000 --cache-mb 16 --fresh --report work/profile.json
```

`--storage-size` is the raw encoded size, not de-squeezed. For non-square PAR, pass `--pixel-aspect` per video/target (default `0` lets `libass` infer). Valid `LayoutRes` headers can override API settings—verify against the header and [libass API](https://github.com/libass/libass/blob/master/libass/ass.h). RGBA PNGs are overlays, not composited footage proofs. Composite at exact PTS under matching color/render settings, or use `ffmpeg`/`mpv` to inspect real frames. Never double-premultiply premultiplied alpha bitmaps as straight alpha. Helper PNGs do not emulate full color management, HDR, or player blending; for final color sign-off, use the target player/pipeline and real colorspace metadata.

## Designing Benchmarks

Pick timestamps covering complex intros, karaoke, long/short notes, heavy concurrent events, outros, and overlaps. Measure baseline and candidate with identical timestamps, fonts, resolution, cache, and system load. Run both sequential warm-cache profiles and `--fresh` per-sample renderer profiles to test seek/cold paths (noting `--fresh` still excludes full process/font/track cold start).

Report median/P95/max, samples exceeding frame budget, concurrent event count, bitmap area, file bytes, and event count, tagged with output hash. `1000/fps` is the entire frame budget—decode, blend, and display share it, so `libass` CPU below budget does not guarantee smooth weak-device playback. Fast playback on a workstation does not prove low-end smoothness; test on the real target when available and state measurement limits clearly.

For small deltas easily masked by noise, interleave baseline and candidate in pairs at identical timestamps across enough repetitions to see the distribution—never benchmark all of A then all of B under different system load. Distinguish wall time from scoped render CPU time; state which clock and costs are included, and do not claim a speedup smaller than measurement variance.

Always visually inspect rendered frames to confirm text and phases are intact; a fast benchmark that dropped a layer is a failure. Do not re-run heavy benchmarks without new changes or a specific concern.

## Symptom-Driven Optimization

| Observed Symptom | Isolation Test | Post-Test Decision |
|---|---|---|
| Smaller file, not faster to render | Same timeline/fonts/cache, compare CPU & bitmap area vs. baseline | Report byte savings separately; hunt raster/blur/cache costs instead of stripping more text |
| CPU spikes only in one segment | Render isolated signs/layers vs. full ASS at peak timestamp | Find the costly layer/footprint and change its mechanism; recheck full-scene overlap |
| Sequential fast, seek slow | Compare warm cache vs. fresh renderer/process with clear scope | Target cache misses / font / setup; never promise smooth playback from warm median alone |
| Fast benchmark, missing visuals | Inspect active events, alpha, fonts, RGBA crops, and composite | Reject broken-appearance candidates before scoring performance |
| Overlay clean, player still drops | Compare unsubbed raw, baseline, and candidate over same segment | Isolate decode vs. raster vs. blend vs. display (see Playback & FBF Sync section below) |

State an explicit hypothesis per optimization (exact change + expected effect): cut empty bitmap area by splitting islands; keep shared outlines to test cache hits; replace multi-event runs with native tags where appearance/clocks allow. Every change must pass both visual and performance gates. Never stack unmeasured tweaks and claim an unattributable speedup.

## Conditional Optimizations

Prioritize cutting redundant layers and huge footprints; never thin out strokes/blurs or break masking just to save CPU. Test native `\move`/`\t`/`\alpha`, splitting only the highlight instead of the whole line, merging shapes when cache/appearance permit, sensible jitter cadence, and avoiding multi-layer fullscreen noise. Keep byte reduction distinct from render-cost reduction.

Keep reusable shapes/sources and test across multiple output scales. Drawing Fit Curves / Flatten / Simplify can actually increase coordinates and bytes—measure output size, silhouette, and cache behavior. Test one change at a time visually and in the profiler rather than stacking unmeasured "optimizations."

For multi-component contours, you may select per-component candidates via before/after renders, then re-verify the combined output. Compare premultiplied RGBA or composite over a real background so garbage RGB at `alpha=0` is not flagged as a visible diff. Check multiple target scales, extrema/bboxes, counters, and diacritics; small geometric error does not guarantee identical AA/rasterization, and exactness at one scale does not prove exactness at another. See [perspective-motion.md](../typeset-motion/perspective-motion.md) to separate baseline preservation from footage tracking.

## Preserving Fidelity When Baking Text, Trimming Shapes & Packing Glyphs

Compare end-to-end against the **pre-optimization approved visual baseline**, with checkpoints at each transform. Comparing only two late intermediates can hide an error already baked into both. Pay special attention to frames immediately before/at/after shape → native text or FBF → transform handoffs, fade/mask states, and target scales; high sample count cannot save a wrong baseline or font path.

Text → outline → glyph conversion must preserve real shaping/layout: letter spacing including negative `\fsp`, kerning, advance/sidebearings, baseline, `\pbo`, alignment/pivot, drawing scale, and transforms. Use rendered ink of native text as ground truth; a visually similar contour with shifted metrics will jump at the handoff back to native text. If a converter does not support a tag/phase, stop there or keep native—never silently drop tags to force output.

Tag generated fonts with clear names/hashes. After embedding in `[Fonts]`, **decode the attachment back out of the final ASS and verify bytes/hash** against the source font. Uuencode payloads can contain lines starting with `[`; never split sections on any line starting with `[` or you will truncate payloads. Match valid section headers in context, preserve newlines and full blocks, and reopen the merged ASS to verify. This bug previously hid behind an identically named system-installed font masking a corrupted attachment.

When claiming a font is portable and previews cleanly in Aegisub, test the attachment/project font path separately from system-installed fonts; log actual `fontselect`/file/hash and rule out silent fallback. Install or remove system fonts only when asked, scoped to verified families/files with a backup—never delete unrelated fonts with similar names. New/renamed fonts may require an app cache reload; never kill an open Aegisub window with unsaved edits. Preserve editable text/comments plus mapping/generators so new copy can be regenerated, not just baked PUA glyphs.

## Render Encoding Requests

Preserve original input, audio, and FPS; map streams explicitly and burn in only selected cues. If the user forbids re-encoding, use stream-copy and note keyframe-boundary limits; if encoding is requested, pick codec/quality appropriate to size and target player. One moderate starting point used in practice is 1080p H.264 CRF 21 / AAC 192k—a task-specific baseline, not a universal mandate.

Verify real output: duration, frame count/FPS, audio, frames before/at cuts, titles, karaoke/grading/outro, and video tail. A clean encode log and non-empty file do not prove sync or correct fonts.

Repeated shapes can test outline reuse via embedded glyphs/fonts and re-benchmark; see the Playback Investigation section below to separate MB reduction, CPU reduction, and smooth playback. Never pass off player diagnostics as proof that the ASS itself was optimized.

## Dual-Clock FBF (Near-Lossless) & Vector Grain Bloat Warning

- **Vector grain bloat warning:** never emit film grain/noise textures as thousands of repeated `\p1` drawings. Benchmarks showed converting vector grain to a `\fnGrain` glyph font shrank file size from **~10.5 MB to ~705 KB** (`10,538.8 KB -> 705.3 KB`). After merging/editing, lock the exact family name (avoiding `\fnGrain Medium` ↔ `\fnGrain` drift).
  - *Grain glyph cache tuning:* use a compact character pool (~`16–20` glyphs instead of all `52` `A–Za–z` letters), **one single `\fs` size**, integer `\pos`, zero rotation, and zero `\blur` (cycling a few small tile pools) to avoid cold-cache spikes and cut first-frame `p95`.
- **Dual-Clock FBF is *near-lossless*, not bit-exact lossless:** decouple the clock of slow/subpixel-jittering geometry/mask layers from the per-frame grain/texture clock. Clustering consecutive mask frames within a small subpixel radius around group centroid `(mx, my)` (e.g., `0.25 px`) can cut size ~54–56% and line count ~58%, at the cost of small positional error (~`0.13 px` mean, `0.25 px` max, ~`0.45 px` step between groups).
  - *Linear `\move` trajectory compression (RDP/greedy):* for large static shapes with subpixel jitter/drift, compress near-linear frame runs into non-overlapping `\move(x0,y0,x1,y1,t1,t2)` segments instead of stepped `\pos` lines. Loosening error tolerance to `~0.20 px` cuts line count sharply while staying smooth (note `lint-tags` may emit harmless `move_velocity_jump` advisories on nonlinear jitter). Also strip redundant `\bord0\shad0` when the Style already defines `Outline=0, Shadow=0`.
- **5 mandatory guards for Dual-Clock span clustering (abort cluster if any fails):**
  1. **Byte-for-byte match outside position:** all tags/text outside `\pos`/`\clip` translation must be identical; never cluster events with `\t`, `\move`, `\fad`, or animated color/alpha/blur/grain.
  2. **Explicit & automatic exclusions:** honor actor/layer exclusion flags (`--keep-fbf-actor`, `--keep-fbf-layer`) and automatically skip events whose text/shape/grain changes.
  3. **Bbox-corner displacement guard (rotation/scale):** when `\frz`, `\fscx`, `\fscy`, `\fax`, or `\fay` is present, verify maximum displacement across all **4 bbox corners** `<= max_px_err`, not just centroid `(dx, dy)`.
  4. **Coupled `clip` sync guard:** FBF layers bound to a mask (e.g., `grain_hi`/`grain_lo`) must shift their `\clip` to match the held mask cluster's `(mx, my)`, or grain will slip off the mask edge.
  5. **Sharpness & smooth-pan judder guard:** never use threshold `> 0.10 px` when `\blur < 1.5` **or** when monotonic velocity (smooth pan) spans `>= 4` consecutive frames; `0.25 px` is safe only on soft masks (`\blur >= 2.0`) with slight jitter, otherwise ~`0.45 px` steps will show 2s/3s judder.

Always run RGBA diff verification (`libass_render.py` + `visual_evidence.py compare`) on sample frames before/after clustering and label the result **near-lossless**.

### Automated Optimization Passes in `ass_optimize.py` & Hotspot Profiler in `libass_render.py`

| CLI Flag | Nature | Primary Effect |
|---|---|---|
| `ass_optimize.py --minify` | **100% Lossless** | Merges adjacent `{...}{...}` blocks (preserving `\k*`), drops style-redundant/overridden tags, shortens `&H00...&` hex & decimals, normalizes `\p1`, **downgrades 4-vertex rectangular vector `\clip` → rect `\clip`**, flags `\be`, `Outline>0` + `\3a&HFF&`, fractional `\shad`, and `ass2ttf` candidates. |
| `ass_optimize.py --factor-styles` | **100% Lossless** | Hoists repeated static leading tags from large FBF groups (`>= 10` lines) into `[V4+ Styles]` to cut bytes with identical render tree. |
| `ass_optimize.py --split-islands` | **100% Lossless** | Splits separated `\p1` `m ...` subpaths with large empty voids (sparsity `< 0.35`, safe `\blur`/`\bord` padding guard) into smaller lines to cut raster/blur area 5–20×. |
| `ass_optimize.py --fit-move` | **Near-lossless** | Compresses translating FBF runs into `\move(x0,y0,x1,y1,t1,t2)` segments via RDP under `--max-px-err` (preserving same-layer blend order), cutting size while keeping `outline_cache` hits. |
| `libass_render.py --hotspot-by layer\|actor\|style` | **Profiler** | Isolates and ranks groups by CPU, `bitmap_area_pixels`, `max_single_bitmap_area_pixels`, and `overdraw_ratio` at peak frames instead of manual bisecting. |

## Encoding Under Size Caps or Split Sources

When keeping 1080p under a byte cap, select codec/preset for the target decoder and inspect text/signs over motion. CRF controls quality, not file size; estimate video bitrate via `8 * target_bytes / duration_seconds - audio_bitrate - overhead`, leave headroom, and use bitrate control / two-pass when needed. Never truncate a write at a file-size limit and claim it meets duration. Always re-encode from raw to avoid generation loss and keep requested resolution.

Separate video, audio, and ASS files may use matching absolute timelines or different clip-relative clocks. Probe all sources, verify sync/cuts, and apply one unified clock transform. Either burn ASS before trimming on the original timeline or shift cues when burning after trimming—pick one, never subtract the offset twice. Longer audio should be trimmed per deliverable spec rather than assuming sync from equal durations. Verify start, tail, and mid-clip anchors.

Substituting a look-alike font is not the real font; if fallback is unavoidable, state it clearly and inspect real glyphs/layout. Font ZIPs are attachment sources—extract into a task directory and load via renderer instead of installing system-wide. Verify decoded output, audio sync, bytes/resolution, actual subtitle frames, and metadata; an upload/library failure does not invalidate a local file, but report accurately what succeeded.

For matrix/palette rules see [color-palette-validation.md](color-palette-validation.md). Keep prior files and requested variants separate—never overwrite a good render just to test another codec.

## Target Playback Budgets (Desktop `mpv` vs. Web `JASSUB` WASM) & Telemetry Gates

| Technical Metric | Desktop `mpv` (native CPU) | Web `JASSUB` / `SubtitlesOctopus` (WASM) | Control Tool in `ass-studio` |
|---|---|---|---|
| Frame render budget (23.976 fps) | `<= 12–16 ms` peak (headroom for decode/blend) | `<= 6–8 ms` peak (WASM is ~3–5× slower, stalls UI) | `libass_render.py --summary-stats --fresh` |
| Multi-layer gradients | Allows `--coalesce` strips (`<= 40` lines) | Prefer `magic-gradient` (2–3 layers) or `gradient-by-char` | `motion_studio.py magic-gradient`, `ass_optimize.py --coalesce-gradients` |
| Repeated complex shapes | `<= 2,000` total vertices / frame | `<= 400` total vertices / frame; pack via `ass2ttf` | `ass_tools.py ass2ttf`, `ass_optimize.py --prune-invisible` |
| Silent font fallback | Mandatory `0` fallbacks before delivery | Mandatory `0` fallbacks + embed/subset full glyph set | `libass_render.py --fail-on-font-fallback` (`ass_set_message_cb` hook) |
| Tag / security compatibility | Forbid `BorderStyle=4`, `Encoding=-1`, `\fay` on VI diacritics (`libass < 0.17.5`), NUL/Automation headers (`CVE-2026-92705`) | Same rules + keep font attachments `<= 5 MB` | `ass_tools.py lint-tags --strict`, `ass_tools.py font-subset` |

- **Font subsetting & EULA gate (`ass_tools.py font-subset`):** before subsetting or renaming fonts attached to MKV or Web, check font licenses (OFL/Apache/MIT permit subsetting; commercial fonts may forbid modification or redistribution). Always keep `layout_features=['*']` (or compact `['kern','mark','mkmk','liga','calt','ccmp','locl']`) so Vietnamese GPOS mark-anchoring stays intact, and always re-render with `libass_render.py --fail-on-font-fallback` after subsetting.

## Standalone Byte-Cap Packing (`< 5 MB`: `ass2ttf` + Embedded `[Fonts]`)

When a user requires a single self-contained `.ass` under a strict raw-byte cap (e.g., `< 5 MB`) with all required fonts embedded in `[Fonts]`:

1. **Measure byte breakdown first (and note the MKV `zlib` alternative):** separate `Grain` FBF lines, `\clip` payload (unshareable in ASS), inline `\p` drawings, `tags+text`, `Styles`, and `[Fonts]`. If the target is MKV rather than raw `.ass`, container `zlib` compression typically shrinks a 20+ MB FBF ASS to `~2 MB` **100% bit-exact without dropping grain**.
2. **Full-ascent `ass2ttf` with 2-pass net-positive pruning (`font_pack.py`):**
   - Compile shapes with **`ascent = upem, descent = 0`** (`upem = 4096`) and `post.formatType = 3.0` (`~90 KB` saved with 0 visual diff). Using `ascent = 0.85 * upem` wastes 15% of coordinate precision and truncates full-frame `1920×1080` shapes by `0.34 px` (`MaxDiff ~82`); full-ascent `upem = 4096` makes `1080/1920 × 4096 = 2304.0` exact and simplifies `fs = max(w, h)`.
   - Run 2-pass net-positive pruning (`embed_size_factor = 1.35` when uuencoded in `[Fonts]`): drop shapes where `count * (len(body) - 4) <= 1.35 * (glyf_bytes + 14)`, preventing single-use shapes from bloating the embedded TTF.
3. **Aggressive lossless Style factoring (including `\ko0` and static tags outside `\t(...)`):**
   - Never skip `\ko0` shadow-trick lines in `minify`/`factor-styles`—keep `\ko0` inline while hoisting static `\fn`/`\fs`/`\bord`/`\shad`/`\1a`–`\4a`/`\c`–`\4c` into `[V4+ Styles]`. Always split full 8-hex `AABGR` before shortening colors (never slice `&HFFFFFF` as `[2:4]`, which corrupts alpha to `FF`).
   - Keep standard ASS syntax whenever headroom allows: **`0.77`** (not `.77`) on `\p` coordinates (`0` `lint-tags` errors), standard **`Dialogue: L,...,0,0,0,,`**, and standard **80-char** `[Fonts]` uuencode wrapping.
4. **4 mandatory `fontTools.subset` invariants for embedded `libass` fonts:**
   - Strip legacy `('hdmx', 'LTSH', 'VDMX')` tables before subsetting (prevents `IndexError` in `_h_d_m_x.py` on Vietnamese TTFs).
   - Always keep metric-reference ASCII glyphs **`'O0 '`** (`{0x20, 0x30, 0x4F}`) so FreeType/`libass` preserves exact cap-height and baseline.
   - Always set **`options.name_languages = ['*']`** (prevents `libass` `Error getting metadata for embedded font`) and **`options.hinting = True`** (mandatory for `0.0000` MAE on hinted fonts).
5. **Isolated standalone verification gate (zero system-font leakage):**
   - Verify `[Fonts]` round-trip SHA-256 (`font_pack.verify_embedded_fonts_roundtrip`) + `ass_tools.py lint-tags` (`0` errors) + `ffmpeg -vf ass=...:fontsdir=<empty>` (`0` warnings).
   - Render key timestamps covering **every embedded font** with `python3 scripts/libass_render.py cand.ass --extract-fonts --no-system-fonts --fail-on-font-fallback --size 1920x1080 --times-ms ...` and diff premultiplied RGBA against the pre-optimization baseline.

## Playback Investigation, Dropped Frames & Dead-Zone-Proof FBF Sync Theorem

- **Separate drop-frame causes**: Distinguish **render overload** (heavy CPU/draw-calls/blur — check via `mpv -v` and `libass_render.py --summary-stats`) from **timestamp phase / dead-zone frame drops** (a 10ms FBF event landing inside the 31.7ms dead zone between two 23.976fps frames so `start_ms <= pts_ms < end_ms` evaluates false).
- **Two strict prohibitions when syncing WEB ↔ BD FBF**: (1) Never compute duration via integer frame counts `round(t_end*fps) - round(t_start*fps)`, which collapses 10ms lines to `0.00s`; (2) Never silently stretch duration to `0.04s`, which causes animation layer overlap unless explicitly authorized.
- **Millisecond Floor-Division Coverage Theorem (`ass_tools.py sync-fbf --rounding floor`)**: With $N_{\text{target}} = \operatorname{round}(t_{\text{start\_orig}} \cdot \text{fps}) + \text{offset\_frames}$ and $\text{pts\_ms} = \operatorname{round}(N_{\text{target}} \cdot 1001000 / 24000)$, set $\text{Start}_{\text{cs}} = \lfloor \text{pts\_ms} / 10 \rfloor$, $\text{Start}_{\text{ms}} = 10 \cdot \text{Start}_{\text{cs}}$, $\text{End}_{\text{ms}} = \text{Start}_{\text{ms}} + \text{Duration}_{\text{orig\_ms}}$ $\implies \text{Start}_{\text{ms}} \le \text{pts\_ms} < \text{End}_{\text{ms}}$ holds 100% of the time. For Aegisub/SubKt mid-frame midpoint rounding, enable `--rounding midframe`; for audio-based dialogue sync, use `shot_detect.py sync-alass`. Verify the exclusive end boundary `[Start, End)` so the final frame does not drop by 1cs.
