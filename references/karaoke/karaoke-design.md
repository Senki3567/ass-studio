# Karaoke Design: Visual Language, Dual Clocks & Editable Sources

## 0. Complexity-Based Strategy Matrix (Agent-First)

| Karaoke / KFX Task | Recommended Strategy (MCP-First → Python Fallback) | Mandatory Acceptance Gate |
|---|---|---|
| **Syllable timing, onset snap & forced alignment** | **HikariSub** (`hikari_karaoke_fx`: `search_tools({"group":"karaoke"})` → `karaoke_split`, `karaoke_onsets`, `karaoke_snap`, `audio_peaks`, `japanese_tokenize`, or `document_script` for `karaoke.align` / `align.run` WhisperX/MFA) → validate via `karaoke_check`; never quantize `\k` to a BPM grid | `karaoke_check` + `kfx_inspect.py` clock manifest + real playback on short/long notes |
| **Minor edits / style or simple fade tweaks / Lua templates** | **HikariSub** `effects_preview` + `document_script` (`effects.apply` for 47-node FX, or `automation.macros` + `automation.run` on built-in Aegisub Lua host for `gradient-factory`, `SubInspector`; `automation.run_macro` is plugins-only) → or inspect via `kfx_inspect.py` and edit native `\k`/`\t` directly; **do not** bake whole-song FBF | `ass_tools.py compare` + **HikariSub** `media_burn_clip` or `preview-burn --audit-frames ... --roi x,y,w,h --zoom 2 --crop-out qa_2x.png` |
| **Beat-reactive pulses & per-character kinetic KFX** | **EffectCraft** `audio_kfx` (`keys.audioToKeyframes` → `craft_bridge.py extract-audio-kfx`) for FX accents only, or `ec_text_animator_kfx` (`text.animator*` → `extract-keyframes`) for per-char kinetics | Dual-Diff (`craft_bridge.py render-compare`) + `qa_2x.png` on beat accents & line overlaps |
| **Multi-layer KFX / grade-linked OP-ED / multi-episode reuse** | Decouple `sung_start/end` (content clock) from visibility clock; compile deterministically via `motion_studio.py compile` or **HikariSub** `.hss` + `document_script` (`effects.apply`) | Inspect `qa_2x.png` at highlight start/mid/end, line transitions + profile via `libass_render.py --summary-stats` |

## Read Sources & Lock Visual Grammar

Locate editable sources, source comments, generators, configs, and active outputs. If only a rendered ASS exists, reconstruct source lines by cross-checking layers and timing—never treat every rendered `Dialogue` effect as a separate lyric cue. Verify phrasing, syllables, language, spelling, font/layout, and timing. Keep the rendered master as a comparison baseline when swapping lyrics or fonts.

If sources use Karaoke Templater, read [kfx-templater-compatibility.md](kfx-templater-compatibility.md) before editing `Effect` markers or running macros. Stock Aegisub, karaOK, and The0x539 differ in syntax, and re-applying deletes existing `fx` lines—never run on a master containing unrelated `fx` lines.

Watch the actual OP/ED: motifs, palette, camera, texture, cuts, and safe text zones. Propose a footage-grounded mechanism concrete enough to implement. A filmstrip motif can frame and reveal text without needing complex sprocket holes, noise, particles, or glow. Prototype one representative phrase covering intro + highlight, then iterate directly on the latest build.

## Dual Clocks & Per-Character Deadlines

Store source timing as immutable absolute intervals `[sung_start_i, sung_end_i)`, text/syllable indices, and glyph mappings. When music timing is approved, lock every timestamp—never shift highlights to rescue an intro, drop short syllables, or clip final emphasis. Standard `\k` durations use centiseconds; verify target renderer support before using `\kt`.

Intro/outro runs on an independent visibility clock. Each glyph or syllable `i` requires `settled_i <= sung_start_i` if design calls for settled text when sung. Do not assume `settled_last <= sung_start_first`: early syllables can begin highlighting while trailing characters are still entering. Local per-syllable deadlines produce far more natural pacing than a single line-wide trigger.

When a cue lacks lead-in time, evaluate gaps, cuts, and user preferences before widening visibility windows: shorten the intro, start lead-in early, overlap previous lead-out with next lead-in, or skip intro on a cut-locked first line. Never shift the singing clock. Ask only when competing choices remain unresolved by the brief.

Pulling a native karaoke event's `Start` earlier shifts all cumulative `\k` timings unless compensated. Separate intro/base layers from source-clocked highlight events, or compute explicit offsets in the generator and verify every single interval—never check total duration alone.

## Glyph Layout & Layering

Preserve grapheme clusters, Vietnamese diacritics, spaces, and punctuation—naive codepoint splitting detaches diacritics. Measure glyph/syllable positions through real font shaping/rendering with full prefix and kerning context; never sum isolated glyph bounding boxes. Keep approved source `Text` intact; Unicode normalization for measurement must never silently alter approved prose.

Assign every layer a clear role: unsung base, active highlight, framing shape/window, and outro. If letters emerge from a film cell, define the exact transform from cell to resting position and inspect exit frames, settle, and overlap with active highlights—a simple line-wide horizontal clip does not replicate that mechanism.

## Outros & Continuous Lines

Apply outros consistently across base, active highlight, and duplicate glyph layers—never let the base vanish while an active highlight lingers. Compute exit deadlines from `sung_end_i`, visibility windows, and per-layer alpha, preserving full emphasis through the requested hold and emitting zero new highlights once the glyph is invisible.

For clean briefs, per-grapheme native alpha fades suffice—e.g., `\t(1200,1600,\alpha&HFF&)` relative to each event's own `Start`. Preserve per-channel alpha differences instead of clobbering them with global `\alpha`.

For back-to-back lines, drive lead-out and lead-in from one shared phase timeline so pacing stays seamless. Inspect overlap frames, z-order stacking, and readability directly rather than authoring lines in isolation.

## Palettes, Film Shake & Deterministic Generation

Measured grade-linked palettes (neutral/cold states, instant cut switches, recovery curves) must map absolute video time into each event's relative `\t`. Preserve palette priority and karaoke accents; do not loop stale color shifts after a scene cut or grade recovery.

For film shake, match cadence and amplitude to footage and display size, applying only to intended layers. Place pivots near glyphs so roll does not cause huge positional swings. Use deterministic seeds and shared clocks, returning to resting coordinates when handing off to static layers. Never bake every static base/shape into FBF just to shake one syllable.

## Verification

Audit the full clock manifest for complete syllables/glyphs with zero unintended gaps or overlaps. Render start/mid/end of key highlights, shortest and longest notes, first cut, outro, and line-to-line overlaps. Verify source comments, fonts, layouts, and out-of-scope effects. Judge pacing at real-time playback—zoomed crops are diagnostic aids only.

Keep source ASS + generator + config strictly separate from rendered output. Generators must reproduce bit-for-bit from frozen inputs and never overwrite episodes in place. Profile performance per [render-performance.md](../qc-delivery/render-performance.md) before scaling across episodes.

Replacing lyrics, fonts, or alignment on a rendered master requires layout and roundtrip verification (see retargeting below). Place per-character borders/blur beneath fills so trailing character outlines never cover preceding character interiors. For cycling/cross-line palettes, see [color-palette-validation.md](../qc-delivery/color-palette-validation.md).

## BPM Beat Grids (FX Only) & J/L Overlaps

- **Hard Invariant**: `sung_start/end` is ground truth—**never quantize `\k`** to a BPM grid. Use beat grids strictly for FX accents or to infer BPM from median sung-onset IOI:
  $$f_k = \operatorname{round}\!\left(t_{\text{beat1}} \cdot \text{fps} + k \cdot \frac{60}{\text{BPM}} \cdot \text{fps}\right)$$
  (accumulate before rounding to avoid cumulative drift; log residuals when snapping FX within `<= 1–2f`). Audio/SFX/onsets lead or align on beat—never lag subtitles behind onsets.
- **Default J/L Overlaps & Holds** (override with footage): next-line lead-in `6–12f` before cue; previous-line lead-out `12–24f` after cue; final line hold `>= 0.5s`; character stagger `40–80ms`; total reveal cap `600–800ms`. See [problem-solving.md](../core/problem-solving.md).

---

## Choosing Automation: HikariSub, EffectCraft, Templater, `aegisub-cli` & `motion_studio.py`

- **HikariSub MCP (`hikari_karaoke_fx`) First**: When `hikarisub` is connected (`craft_bridge.py check --compact`), prefer its native karaoke/audio engine (`search_tools({"group":"karaoke"})` → `karaoke_split`, `karaoke_onsets`, `karaoke_snap`, `karaoke_template_preview`, `karaoke_check`, plus `document_script` for `align.run`), its 47-node procedural FX graph (`effects_graphs`/`effects_preview` + `document_script` `effects.apply`), and its built-in **Aegisub Lua/MoonScript host** (`automation_macros` + `document_script` `automation.run` for `a-mo.Aegisub-Motion`, `gradient-factory`, `SubInspector`; `automation.run_macro` is plugins-only) over manual `aegisub-cli` setup ([hikarisub-integration.md](../typeset-motion/hikarisub-integration.md)).
- **EffectCraft MCP (`audio_kfx`, `ec_text_animator_kfx`)**: Use `keys.audioToKeyframes` → `craft_bridge.py extract-audio-kfx` to drive beat-reactive scale/glow/alpha pulses (strictly as FX accents—never shift `sung_start/end`), and `text.animator*` → `extract-keyframes` for per-character kinetic sweeps ([craft-apps-integration.md](../typeset-motion/craft-apps-integration.md)).
- **Karaoke Templater vs. Python Generator**: Use Templater when sources are `\k`/`\kf`/`\ko` with line/syllable/char rules stored inside the ASS—always match the exact implementation ([kfx-templater-compatibility.md](kfx-templater-compatibility.md): stock Aegisub vs. The0x539 differ on source markers and old `fx` deletion). Use deterministic Python generators for multi-clock effects, tracked video trajectories, grade-matched palettes, or complex shapes; generate idempotently from frozen sources + seed/config, never feeding generated output back as input.
- **`aegisub-cli` & Pure-Python Equivalents**: When headless without HikariSub, `aegisub-cli` executes Automation macros only (never export filters; see [aegisub-cli.md](aegisub-cli.md)), or call `scripts/motion_studio.py` directly: `quad-to-ass3d` ($d=312.5$), `text-to-shape`, `clip-gradient --separate-border-layer` (details in [sign-fx-recipes.md](../typeset-motion/sign-fx-recipes.md)). For Blender → AAE tracking, see [craft-apps-integration.md](../typeset-motion/craft-apps-integration.md) and [typesetting-tracking.md](../typeset-motion/typesetting-tracking.md).
- **Renderer Boundaries**: `PlayRes` governs coordinates/sizes; `LayoutRes` governs blur, `\frx`/`\fry` perspective, and text width. Judge performance by real `libass` bitmaps/cache/layers ([render-performance.md](../qc-delivery/render-performance.md)), never raw line count.

---

## Lyric Translation, Source Recovery & Layout Retargeting

- **Lyric Contract**: Read full songs from the original language, preserving imagery, subjects, negation, and exact requested event structure (e.g., exact N source events when replacing Vietnamese text only—never merge lines or drop upper/lower blocks unasked).
- **Source Recovery & Glyph-Count Changes**: Inventory base/highlight/border/particle/clip per cue/syllable while keeping the master untouched as ground truth. When swapping lyrics/fonts, never remap blindly by proportional character index (drops diacritics/clusters); measure advances/kerning on full shaped strings including spaces rather than summing isolated glyph boxes.
- **Isolate Spacing vs. Border Defects**: Prefer one continuous shaped string when only syllable color changes; when forced to split chars/syllables, move borders/blur to a lower layer so char B's outline never overlaps char A's fill; never use `\clip` to hide bad spacing.
- **Alignment Variants**: Switching left/right alignment is never just editing `Alignment`—shift line origin, Event `MarginL/R`, glyphs, clips, and particle anchors together, then test short, long, and accented Vietnamese lines over real video.
