# Timing Dialogue & Lyrics from Audio, Cuts & PTS

Read this when authoring or editing timing. Community timing guides describe multiple styles; any group's default millisecond offsets are starting points, not universal law. Timing postprocessors (TPP) do not replace manual QC, and encoded keyframes are not a complete list of scene cuts. [unanimated: Timing Basics](https://unanimated.github.io/timing-basics.htm), [Timing without TPP](https://unanimated.github.io/timing-without-tpp.htm), [Timing Notes](https://unanimated.github.io/timing-notes.htm), [yaneura: timing links and QC warning](https://yaneura.neocities.org/fansub).

## Evidence Before Editing

Confirm the exact video/audio master, audio delay, CFR/VFR status, and timecodes. Use waveform plus actual listening to mark speech onset/offset, silences, speakers, and overlaps; use real frames/PTS to log cuts. Scene detectors and keyframe files only suggest places to inspect—encoded keyframes are not always scene cuts, and real cuts do not always align with keyframes. Never infer speech solely from a waveform or English text.

For each cue, record heard `speech_start`/`speech_end`, proposed cue `Start`/`End`, nearest cut, and rationale for any offset. For lyrics, log per-syllable/vowel onsets or musical beats against the approved source, keeping absolute timestamps before generating `\k` and effects. When audio is missing or from a different master, flag it for listening/verification instead of inventing false precision.

An auditable timing record includes: cue identity/hash; speaker or `unknown`; `audio_span`; before/after `Start`/`End`; preceding/following cuts; neighboring cues and gap/overlap; decision type (`onset`, `lead`, `link`, `snap`, `split`, `merge`, `shift`); rationale and confidence. You do not need a full table for clean cues, but it is required for batch shifts, disputed cues, and exceptions.

## MCP-Assisted Timing Workflow (HikariSub + Evidence Discipline)

When **HikariSub** MCP is connected (`craft_bridge.py recipe hikari_timing_qc_mux --compact`), use its native media/timing engine to speed up mechanical passes without bypassing audio/frame evidence:

1. **Probe Real Media & Candidates**: Pull exact stream metadata, keyframes, and audio energy regions via `video_info`, `video_keyframes`, `audio_peaks`, and `audio_silence_segments` (via `search_tools({"group":"media"})`; or run off-UI-thread WhisperX/MFA rough alignment via `document_script` calling `align.run`). Treat keyframes and silence segments as **candidates to verify**, never ground truth—always cross-check cuts with `shot_detect.py` or actual video frames.
2. **Apply Atomic, Diffable Hygiene**: Load `search_tools({"group":"timing"})` to run `timing_snap_to_keyframes`, `timing_fix_overlaps`, and `timing_apply_lead` (or batch multiple ops inside one undoable JS/TS transaction via `document_script` with `dry_run: true` first) on a candidate copy, then immediately inspect before/after diffs with `document_compare` or `ass_tools.py compare` to catch TPP-style side effects (cut clips, swallowed short cues, false chain-links).
3. **Dual Timing Gate**: Run **HikariSub** `qc_audit` + `problems_list` alongside `studio_pipeline.py qc <cand.ass> --cuts-json scene_cuts.json --compact` before your continuous playback QC pass ([hikarisub-integration.md](../typeset-motion/hikarisub-integration.md)).

## Three-Pass Workflow

1. **Rough pass from audio:** listen across sufficient context, marking turns and speech regions. Waveforms aid navigation, but soft consonants, breaths, music/SFX, and overlapping speech require real listening. When translated sources split/merge differently, group child cues into one utterance span before judging cutoffs.
2. **Fine pass per boundary:** listen before and after `Start` and `End` in normal playback; tune to speech onset/end, reading cadence, and the next cue. Verify cuts on real frames; snap or bridge across cuts based on shot and speaker, never encoded keyframes. For signs, `Start`/`End` follow exact visual appearance/disappearance frames; for dialogue, speech onset/end and readability govern.
3. **Continuous QC pass:** watch the full segment without pausing on every cue. Catch flashes, excessive lead-in/out, awkward gaps, speaker switches, overlaps, cut bleeds, and post-OP/recap drift. Diff before/after TPP and fix exceptions manually rather than re-running postprocessors. [unanimated: timing without TPP](https://unanimated.github.io/timing-without-tpp.htm) explains why rough timing can be faster without leaning entirely on TPP.

## Choosing Cue Boundaries

- Place `Start` near speech onset while accounting for viewer perception and cuts. Place `End` with enough reading time after speech finishes when the shot allows; never bleed across a shot cut so a line lingers into an unrelated scene.
- Between consecutive cues, prioritize speaker clarity and semantic cadence. Do not overlap or chain-link every silence out of habit. When two people speak simultaneously, model two cues/layers per display requirements rather than mashing them into one line.
- For long lines, verify whether viewers can read them at real playback speed; split at semantic units, not blindly at punctuation or a fixed character cap. After any split/merge, listen and inspect the whole neighborhood.
- Snap to a cut when meaning and shot boundaries align. Otherwise preserve speech rhythm—a cut alone never forces a cue to terminate there. Check frames before, at, and after cuts for bleed.

ASS `Start`/`End` quantize to centiseconds while video has its own frame PTS. Round toward the exact first/last frame that should display; treat intervals as half-open `[Start, End)` and verify via render on both sides of the boundary. VFR cannot be verified by assuming a fixed `frame = round(t * fps)`. TPP lead-in/lead-out can improve averages while introducing overlaps, cut clips, or broken short cues—always run on a copy, inspect timing diffs, and manually QC exceptions instead of re-running blindly. See [visual-reasoning.md](../typeset-motion/visual-reasoning.md) for PTS measurement and frame extraction.

When two speakers interrupt each other, distinguish **truly simultaneous speech** from a fast turn handoff. If both lines do not need to appear simultaneously for comprehension, switching right as the second speaker begins can read cleaner; if simultaneity matters, keep two events and verify position/layer. Never let TPP chain-link two independent lines and create false overlap conclusions. [unanimated: Timing Notes](https://unanimated.github.io/timing-notes.htm) covers this case specifically. Do not treat English guide numbers for lead-in/CPS as hard rules for Vietnamese or every genre.

Batch operations must state explicit invariants: shifts preserve duration and internal spacing; linking alters only selected boundaries; snapping must not introduce overlaps or unacceptable reading load; split/merge preserves full wording and speaker order. Run on a candidate, summarize modified cues by type, then spot-check start–middle–end plus every version/cut boundary. A batch with uniform deltas can still be wrong if it crosses a version-shifted OP or recap.

## Diagnosing "Out-of-Sync" Timing

| Observed Pattern | Additional Evidence Needed | Corrective Action |
|---|---|---|
| Multiple anchors off by roughly a constant | Listen/inspect independent start–middle–end anchors on the exact media master | Test a global offset, then re-verify anchors and cuts; do not force clustering if no jump exists |
| Drift grows steadily toward the end | Media timebase/rate and delta vs. timestamp | Diagnose rate/FPS drift first; never hand-drag cues to mask a global speed error |
| Jumps only after OP, recap, or insert | Frames/lines on both sides of the boundary and release differences | Segment/anchor on real cuts; leave unaffected regions untouched |
| Line flagged as "cutoff" while next cue continues the thought | Full utterance audio and split/merge mapping | Check total span first, then internal boundaries; avoid flagging every child cue as cutoff |
| Text feels rushed despite accurate speech edges | Real playback, wording/line breaks, and scene breathing room | Adjust splits/merges, copy, or timing within authorized scope; raw CPS alone never decides |
| Only player/preview looks off | Same native frame/PTS, active events, fonts, and playback pipeline | Check [render-performance.md](render-performance.md); never alter source timing before locating where drift occurs |

When music/SFX obscures speech, listen to a wider window or alternate supplied audio channels; spectrograms help locate energy regions but never prove speaker identity or words. After every edit class, verify both the modified region and independent check anchors; keep remaining uncertainty explicit instead of asserting unsupported precision.

## Final Pass

Scan sequentially in playback order for flashes, ultra-short cues, awkward micro-gaps, out-of-order events, cut bleeds, a character's line lingering after someone else starts speaking, and OP/ED rhythmic drift against audio. After a full-episode retime, verify start, middle, and end to distinguish constant offset from drift. Report any cues not verified by audio; modify `Start`/`End` only when within authorized scope.
