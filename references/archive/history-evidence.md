# Lessons from the Ano Natsu Repo Session History

This is an evidence/case index to pick the right diagnostic approach—not a set of universal rules or a transcript dump. Consult it when tackling custom fonts, split clips, missing frames, scene-dependent pronouns, render performance, or reusing approved builds. Numbers below are **historically reported results**, not fresh benchmarks on current files.

## Surveyed Scope

This pass inventoried 41 JSONL rollouts whose session `cwd` pointed into the repo, extracting and deduplicating user messages and final outcomes while excluding duplicate forks and approval-review logs from creative evidence. It also reviewed episode 10 alignment and OVA QC threads from another workspace on the same show. Active and archived thread lists were checked for related sources. Do not treat 41 logs as 41 independent chats, and do not claim every embedded image/audio or inaccessible thread was re-audited.

| Thread / ID | Evidence Extracted | Applied References |
|---|---|---|
| Motion tracking for typesetting — `01a0fdb9-c5cd-70b1-aa6b-7aa83820c26f` | 123-frame track & sampling bug; `mpv` playback; trim/apply fixes; EP06 multi-shape; building `JAPAN BRANCH`, Vietnamese diacritics, split/trimmed shapes; `"Hết"` fade/blur extrapolation; OVA/TV titles & Kaikoen | `font-reconstruction`, `geometry-animation`, `render-performance`, `typesetting-tracking` |
| 10-episode subtitle review — `01a0f81d-3709-78d0-9d0d-27eb5f5297b4` | `Text`/`Actor`/`Effect` separation; `Senpai` suffix rule; compound Actors; post-confession pronoun shift; group address & play-within-a-play; baseline saved mid-audit | `dialogue-localization`, `field-edits-qc` |
| Font LFS fix — `01a1025f-a27c-7732-81d7-77e43996b885` | Regular font files vs. LFS pointers, exact path tracking, unpushed commits | `full-scale-series-production` |
| Waiting in the Summer processing — `01a0ec20-bf7f-71a1-9ec0-c8796d4595ca` | `Full` post-processed and stripped of `{EN}`/provenance, requiring exporter restoration; independent direct-JP track | `dialogue-localization` |
| Generalizing skill roles — `01a0d412-f33c-78f0-bdfd-138e8b5923ca` | Conflicting OVA audio readings; no invented names/Actor edits when uncertain; preserving 383 cues and allowed fields only | `dialogue-localization`, `field-edits-qc` |

An older chat about an ASS syntax-highlighting extension was surveyed but not turned into installation instructions: syntax highlighting cannot verify rendering or voice. Approval logs are never promoted into authoritative workflows or commands.

## Case 1 — Incomplete Reference Letters & Uneven Custom Fonts

Letter `B` was sampled while a split occluded part of it, producing a malformed left stem. Once rebuilt, diacritics were still rejected for mismatching stroke grammar. The initial metrics table matched cap height but ignored `A`/`T`/`J` widths and diacritics exceeding vertical bounds. The fix used a **same-scale glyph chart**, corrected both base stems and accented variants, and compared real phrases. Lesson: matching one metric dimension does not make a font cohesive.

The user then tuned the final file further and asked to comment out 77 font lines and replace them with 77 FBF clip-trimmed shapes while keeping their edited blur. That had to start from the just-approved file—converting from an earlier draft would wipe user edits. Trimming shapes differs from adding clips, and screen edges clip naturally without inset clips cutting strokes.

## Case 2 — Leading Fade/Blur Must Not Freeze

Sign `"Hết"` had a placed end anchor. Reports tracked 75 clear frames and extrapolated the first 23, but the initial fade/blur segment stood still instead of moving with the film. The fix used the sign-to-frame relation from the clear span plus an entry motion model covering translation/scale/rotation. Lesson: low alpha never justifies dropping tracking, and whole-sign curves must never restart on every FBF event.

## Case 3 — Smaller MB Without Solving Playback

EP06 had heavy font-derived shapes and FBF transforms. Historical reports shrank the ASS from `71.8 MB → 3.65 MB` via embedded-font outline reuse and layer reduction, cutting sign render time `26.4 → 14.0 ms/frame`. Fullscreen `mpv` still dropped frames even without subtitles. The honest handoff was "effect is lighter, playback still constrained"—never "runs smoothly on weak hardware." Old folders/sources may have been cleaned up; never assume they still exist to rerun.

## Case 4 — Correct in Stills, Broken in Time or Section Placement

A 123-frame track had several mask frames sampling the previous frame's overlay; native `\move` fixed preview frames but not full playback. A 93-line title box was inserted after `[Aegisub Extradata]`: test renders showed it, yet Aegisub ignored it. Episode 6 had embedded `[Fonts]` between Styles and Events, causing prefix-based style insertion to land in the wrong section. Lesson: always render the **fully integrated deliverable**, check structure, and verify in the real target—synthetic helper headers can mask deliverable bugs.

## Case 5 — Edit One Component, Keep Approved Components Intact

A title featured shake settle, stroke reveal, box strip fill, inversion, and dynamic blur. The user iteratively removed bounce, shortened slide distance, and dropped overshoot/retract while keeping the v14 reveal. An accidental full rebuild was rejected. Maintain a per-component approved manifest; scoped edits never mean reverting the whole effect to an older build. Underlay fires only on the blur pulse, core stays crisp, and box/inversion keep baseline curves.

## Case 6 — Pronouns Do Not Flip Globally per Episode

In episode 10, the initial confession scene kept prior pronouns, shifting to `anh–em` only the next day. In episode 11, Ichika addressing the whole group did not necessarily use `em`. In episode 12 / OVA, in-universe film footage followed scripted roles and time periods. Earlier reports conflicted, so pronoun matrices must bind to scene, addressee, and user sign-off—never "flip everything from episode 10 onward."

## Case 7 — Multi-Episode Audits & Limits of Old Reports

Antigravity source `0c2667f7-09f9-410c-9cc2-319af79513dc`: step 284 requested ED lyric edits preserving gradients/alignment, scoped episode 9 dialogue field sync, style cleanup, and embedded font migration; step 381 asked for post-edit renders/QC; step 489 changed only fade `180 → 200` while keeping `0`. These are **project-specific decisions**, not universal presets.

Cue, style, font, and comment counts in old reports are agent-reported figures; the historical audit did not re-render the entire corpus to certify "perfect preservation." Multi-agent role names, "forensic" labels, or a script printing `PASS` never prove audio was heard, meaning was verified, or visuals held. Per-character RGB interpolation is only one mechanism—always check the source gradient per [color-palette-validation.md](../qc-delivery/color-palette-validation.md).

Follow-up source `412ec1a4-86af-41c8-bf7f-8ba0b7eeeb93` documented another failure: a sign gallery missed/merged signs despite folds, and subsequent cleanup/restore lost uncommitted manual edits. The agent's final reply claimed recovery from backups, with no user confirmation that every manual edit returned intact. Never cite that outcome as a verified rollback procedure. See [full-scale-series-production.md](../qc-delivery/full-scale-series-production.md) and [output-organization-folds.md](../qc-delivery/output-organization-folds.md).

## How to Reuse Evidence

Check current files and current requirements first. Use past cases to pick measurements and failure checks—never copy frames, scales, styles, or voices into another project. When re-verifying, distinguish: what the user asked; what an agent reported; what artifacts/logs confirm; and what fresh measurements show. Legacy `TECHNICAL_QC.md` docs and logs in the repo include superseded temporary styles; current truth comes only from the active ASS, raw video, and fonts.
