# Worked Cases & Safe Reuse

These cases document decisions and failure modes. File paths, hashes, and parameters are evidence from a specific project at a specific point in time—never defaults for other titles. When revisiting an old repo, inspect current files and log live hashes before re-running historical scripts.

## Ano Natsu (Waiting in the Summer) OP

Film-gate motif slides each character from the film window into its final line slot; only the actively sung Romaji trembles with 8mm gate jitter. Timing is governed by per-syllable/glyph deadlines, not waiting for the whole line's intro to finish before starting karaoke. The opening line at a cut may skip the intro; keep timed vocal onsets rather than shifting emphasis.

Source `op_fx/op_source.ass`; generator `op_fx/generate_op_fx.py` / `rebuild/build.py`; configs `palette.json`, `karaoke_motion.json`; output `op_effect.ass`. Example stats: 180 sung spans, 16,239 effect events, ~7.76 MB. Episode 1 first frame is `2800`; ASS `Start` (`116.780 s`) and first highlight (`116.980 s`) are distinct timestamps.

Opening OP color grading was surveyed via a full-song storyboard and adjacent frames; cyan recovery followed a measured curve rather than auto-repeating cyan on natural montage shots. `12 Hz` jitter, `< 1 px` horizontal shift, and tiny roll were 1080p-specific choices; no particle/noise layers were added. Benchmarks covered sequential warm-cache, fresh renderer, small cache, and bitmap area, explicitly noting weak-device playback remained unproven.

Deployed source comments + effects inside the same fold after dialogue under shared brief styles; 11 episodes had individual anchors, episode 12 / OVA were exceptions. Merging two Romaji/Vietnamese styles required preserving visual appearance—renaming styles alone was insufficient.

The NC raw matched first OP frame `234` to episode 1 frame `2800` (verified at start, middle, and end), capturing all 437 title events including unnamed layers. Output video: 2,208 frames, `92.094 s`, ~48 MB MP4. Re-verify paths after user moves videos; paths in old render reports do not necessarily match the current commit.

## TV / OVA Title

`typeset_ova_title/` holds sources, tracking/blur measurements, generators, and deployment scripts. The title features stroke progression, camera zoom/shake, box strips, and an inversion phase. Key fixes:

- Partially formed or inverted landmarks caused bad fits; anchored on crisp kana with absolute registration back to a clear frame to suppress drift.
- Cutout for `"hè"` in the box used real font outlines; hand-drawn cutout shapes mismatched color-changing text.
- Motion blur used a crisp core + dynamic underlay fitted to real footprint, not a single fake sigma or two ghost copies from adjacent frames.
- Events inserted after `[Aegisub Extradata]` were ignored by Aegisub; fixed insertion into `[Events]` rather than trusting a parser that merely found `Dialogue:` lines.
- Generators must read a frozen editable source, never re-consume an already deployed file and multiply effects.

Measured values, strip counts, crispness timestamps, and slide distances belong solely to this footage; re-measure for any new brief.

## Park Sign / KAIKOEN

The mask fit cleanly, yet glyphs warped/drifted when mixing fixed `\org`, 3D rotation, and `\move`. The fix fitted the real text on the opening frame with scene-appropriate 2D scale/roll/shear/position, kept masking intact, and verified all 83 frames. Max centroid error `< 0.13 px` was supporting evidence; what mattered was that visible glyph shape and alignment held. Never turn this case into a blanket ban on `\frx`/`\fry`/`\org`.

## OVA Dialogue & Review Notes

A 383-cue QC pass separated confirmed errors from needs-listening items, placing notes strictly in `Effect`. ASCII commas in `Effect` break ASS field parsing, so guarded patch plans enforced field scope and byte-identical BOM/CRLF. Never invent proper names from ambiguous audio; telephone pronouns and simultaneous speakers require context/audio rather than trusting `Actor` or transcript labels.

## Alignment & Karaoke Recovery

EN-first means locating the matching VI span per EN cue and verifying with JP; timing never decides `split`/`merge`/`missing`. Auditable `Full` outputs preserve `{EN}` comments and provenance by contract—never post-process them away. Independent direct-JP translations are separate deliverables when requested.

When recovering karaoke that only survives as rendered effects, keep the rendered master and reconstruct source lyrics/timing plus the generator. Swapping to a Vietnamese font requires testing real shaping and right-alignment; keep variants separate from the master when requested. "Having a source" is insufficient unless the generator reproduces the approved look.

## 13-Episode Dialogue Audit, ED Gradient Repair & Non-Destructive Annotations

- **Scope**: 13 episodes (12 TV + 1 OVA), 5,412 dialogue cues, 12 JP reference subs.
- **Gradient-preserving ED typo fix**: Fixed doubled words (`"cũng cũng"`, `"nửa nửa"`) on per-character `\3c&H...&` lines using linear RGB interpolation between anchor colors to preserve gradient smoothness. Synced `\fad(180,180)` → `\fad(200,200)` while strictly excluding lines with `0` (`\fad(0,200)`). Verified via actual rendered screenshots before sign-off.
- **Asset & style cleanup**: Synced episode 9 margins from `20,20,20,2` to `160,160,60,1` and matched dialogue colors across the series. Pruned 12 orphan styles. Extracted 2,783 lines of embedded fonts from episode 6 ASS after verifying the fonts already existed in `fonts/`.
- **Multi-agent team & anti-facade protocol**: Deployed dedicated roles (Orchestrator, Linguistic Worker, Timing Worker, Challenger, Forensic Auditor). Enforced forensic auditing: zero hardcoded results, automated test suites parsing directly from disk, and locked SHA-256 baseline hashes.
- **Non-destructive QC annotations**: Logged 38 findings as `Comment:` lines using style `Sign-CưongwtBas` and `{\an9\fnArial\fs40\bord2}`, pinned top-right at exact dialogue timestamps, preserving 100% of original `Dialogue:` count and wording.
