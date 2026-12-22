# Karaoke Templater Compatibility & Source Preservation

Read this when authoring or editing karaoke via Automation. Local reference guides (`kfx_guide_0x539.md`, `kfx_guide_arch1t3ch(1).md`, `kfx_guide_demo.md`) are learning examples, **not one unified syntax**. Lock the exact script name, commit/version, dependencies, target renderer, and ASS source before running. Verify live behavior against [The0x539](https://github.com/The0x539/Aegisub-Scripts/blob/trunk/doc/0x.KaraTemplater.md), [karaOK](https://github.com/slackingway/karaOK), and [Stock Aegisub](https://aegisub.org/docs/latest/automation/karaoke_templater/declaring_template_and_code_lines/).

## Minimal Compatibility Matrix

| Feature | Stock Aegisub | karaOK | The0x539 |
|---|---|---|---|
| Source lyric `Effect` | Empty, `Karaoke`, or `karaoke` | Check installed script; forked from stock—never assume markers untested | **Must** be `kara` or `karaoke`; empty is ignored |
| One output per whole line | `template pre-line` | `template line` | `template line` |
| Per-syllable template inside one line | `template line` | `template lsyl` | `mixin syl` attached to `template line` |
| Separate output per syllable | `template syl` | `template syl` | `template syl` |
| Modifier syntax | `code`/`template`, `fxgroup`, `all`, `multi` per stock docs | Inspect exact build README & source | `code`/`template`/`mixin`, `style`, `actor`, `t_actor`, `layer`, `if`/`unless`, `multi` |

Never port `Effect` tokens or expressions verbatim across columns. Even identical names like `template line` have different output units. In The0x539, `mixin` modifies events created by `template` (`template` creates events); `mixin line` injects at event start while `mixin syl`/`char` injects near its text unit; `t_actor` filters base templates while `actor` filters source lyrics. `noblank` skips whitespace only—**not** zero-duration syllables (use `nok0` when appropriate). `notext` suppresses appending lyric text to shapes/particles. Named loops (`loop name N`, `$loop_name`) are The0x539-specific and invalid in stock Aegisub.

Older arch1t3cht guides claim The0x539 lacks `multi`, whereas current The0x539 supports `template syl multi`—always log exact script versions. With `multi`, `#` marks repeated highlights of a syllable; check `syl` (current hit) vs. `msyl` (original syllable) and retime outputs so `#` never appears visibly. Re-check [The0x539 docs](https://github.com/The0x539/Aegisub-Scripts/blob/trunk/doc/0x.KaraTemplater.md) whenever updating.

## Special Profile: `nyaa.kara-templater.lua`

Muteki documentation (updated 2026-08-03) describes a **local build**, not standard stock Aegisub, karaOK, or The0x539 behavior. Besides macros, it registers an export filter—Myaamori `aegisub-cli` invokes macros only and cannot call the filter name. The package bundles `include/nyaa` without `nyaa/util`; ILL, Yutils, and other dependencies must still exist in the target install.

- `fbf` executes a warm-up pass so timing helpers set `line.startFrame`, `line.endFrame`, and `line.frameCount`, then emits one event per frame. During warm-up `frame.frame` may be `nil`; place `retime`/`settime` before frame-range expressions and guard absolute frame reads. `frame.j`/`frame.maxj` track progress within the locked output range only.
- `recalculate` builds a new geometric context from consecutive leading override tags before the first visible character. It reads static tags (font/scale/spacing/rotation/placement/color/alpha), ignores `\t`, and uses only the initial coordinates of `\move`. It is an initial-state snapshot, not an animation evaluator.
- `shape` extracts outlines via ILL in absolute script coordinates. Render with `\an7\pos(0,0)` unless justified to avoid double-applying positions. Whitespace produces no outline; use `shape notext` for pure drawings and `allowempty` for intentionally textless outputs.
- Combining `recalculate shape` is reliable only for parser-supported leading tags. Test on fixtures with Vietnamese diacritics, kerning, rotation, and real placement—never assume all tags/renderers bake identically.

Verify installed filename, hash, changelog, and dependency load logs before using this profile. Never copy its modifiers into The0x539 templates merely because both are named Karaoke Templater. [Muteki local build](https://mutekifansub.hu/public/karaoke-docs/en/).

## From Concept to KFX Generator

1. Build **one manual ASS oracle** for a representative line/syllable: layer, text/drawing, `Start`/`End`, and tags must render cleanly on their own.
2. Split effects into base, active highlight, accent/glow, particle/mask, and outro. Record each layer's input unit (`line/syl/word/char/frame`), phase, clock, and `Actor`/inline-fx guards. Drop any layer without a clear visual purpose before scaling.
3. Choose primitives: native `\t`/`\move` for linear/supported transforms; easing helpers or sampled segments for non-linear curves; FBF strictly when primitives cannot express shape, occlusion, or trajectory. Overshoot must be an intentional design choice, never a default synonym for "smooth."
4. Estimate line count before running: `source units × output templates × loop products × FBF frames`, summed across conditional branches. Mixins do not spawn events but multiply tags/text inside them. Compare actual vs. expected counts afterward and trace at least one generated event back to its source/component/loop.
5. Seed randomness deterministically from stable identities (line/syllable index) rather than re-seeding per frame. Archive implementation/version, dependencies, seeds, parameters, and source comments with output.

Easing libraries like `petzku.easings` emit stepped `\t` chains: large steps cut size but stutter; small steps inflate events/CPU. Verify curves, transitions, and target renderer—module presence never proves brief fit.

## Clocks, Layers & Effects

- `\k`, `\kf`, `\ko` use **centiseconds**; Lua/`karaskel` `syl.start_time`, `syl.duration`, and `line.start_time` use **milliseconds**. Filtering syllables `>= 550 ms` tests `syl.duration >= 550`, never `>= 55`. See [karaskel](https://aegisub.org/docs/latest/automation/lua/modules/karaskel.lua/).
- `template syl` outputs inherit the full source cue `Start`/`End` until `retime` runs. After `retime("syl", -180, 260)`, all `\t`, `\move`, and `\fad` times become relative to the **new output `Start`**. Track all three clocks: absolute video, source cue, and output-event relative. Check `retime` modes in the exact implementation docs.
- Give base, highlight, glow, and particles explicit z-order roles. Share positioning via `mixin`, place glow below readable fill. The0x539's `mixin char`/`util.xf` enables per-char gradients, but isolated character widths can drift from shaped kerning/ligatures/Vietnamese diacritics—verify on full-line renders. ASS colors are BGR.
- Use `util.fbf` or per-frame particles only when native tags cannot express the shape/motion. Lock seeds, cap event/bitmap budgets, and profile peak scenes. Editable lyrics and generators must always regenerate cleanly.

## Layered KFX Debugging

Isolate failures across 4 layers: script/dependency load; source/template selection; ASS generation; and renderer display. Match evidence to the failing layer:

| Symptom | Minimal Test | Fix Path |
|---|---|---|
| Module/syntax/API error | Load script on minimal fixture; inspect stack & registration | Fix dependency/version or syntax before touching design |
| Macro runs but emits 0 lines | Count source markers, Style/filters, event-creating templates, selection, Cancel branch | Fix scope/conditions; standalone `mixin` creates 0 lines in The0x539 |
| Event count explodes | Compute `inputs × units × loops × layers/FBF` vs. actual | Find runaway loops or missing `notext`/filters; never just delete output by hand |
| Output exists but invisible/misplaced | Inspect one generated event: `Text`, alpha, clip, `\p`, font, layer, `Start`/`End`, `\pos` | Render that single event on a fixture to separate tag bugs from generator bugs |
| Wrong rhythm or phase | Trace one syllable from source onset → output `Start` → `\t`/`\move` offset | Fix clock math while keeping approved source timing intact |

Start with 1 representative lyric and 1 component, adding code/mixins/loops incrementally. Lock random seeds across comparisons and record script versions/params. Any diagnostic fix tested on generated output must be ported back to source/template before delivery so re-applying preserves it. Scale to the full OP/ED only after source→output mapping, visuals, timing, and performance pass; keep unchecked items `UNKNOWN` when headless.

Run `python3 scripts/kfx_inspect.py file.ass` for a read-only pre-macro inventory. It separates explicit/implicit sources, components, `fx`, total `\k`, dialect signals, and mixed-implementation risks without executing Lua—always verify real generated ASS afterward.

## Safe Application Procedure

1. Lock baseline SHA-256 and work on a candidate copy; inspect `Comment`/`Dialogue`, `Effect`, `Style`, and `Actor`. Separate components, source lyrics, generated output, and unrelated `fx`. Both [Stock Aegisub](https://aegisub.org/docs/latest/automation/karaoke_templater/declaring_template_and_code_lines/) and The0x539 delete existing `fx` lines on re-apply—**never run on a master with unprotected unrelated `fx`**.
2. Audit `\k` lyric timing: individual onsets, total duration vs. cue, zero-duration syllables, spaces, and `multi` `#` markers. If shifting `Start` for lead-ins, prove every absolute onset stays unchanged.
3. Build a 1–2 line fixture with short/long notes, spaces/Vietnamese diacritics, cuts, and multi-highlights; run on candidate. For `aegisub-cli`, confirm macro registration, loaded dependencies, and 0-based selection ([aegisub-cli.md](aegisub-cli.md)).
4. Diff source→generated: event counts per `template`/`loop`, layer, `Style`, `Actor`, `Text`, `Start`/`End`, `Effect=fx`; hand-verify one absolute→relative clock conversion. Re-run on a copy of the **same source** to prove idempotence and out-of-scope safety.
5. Render phase start/mid/end, cut-adjacent frames, short notes, cue overlaps, and real fonts/glyphs. Roll out to remaining lines only after the fixture passes QC; archive source comments, script versions, configs, seeds, and output.

Examples in `kfx_guide_demo.md` include intentional errors for illustration—never copy them verbatim into production. Verify modifiers/functions against the installed build; online docs never prove a package is installed or headless-compatible.
