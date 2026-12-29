# Aligning & Editing Vietnamese Subtitles to an EN Master

This workflow produces a **Vietnamese subtitle normalized to an EN master** from an existing Vietnamese translation. The EN ASS defines cue boundaries, ordering, and output structure; the VI file is the source of Vietnamese wording to locate and edit; JP verifies original meaning. Output is `Full.vi.ass`. Run the [direct Japanese translation workflow](direct-japanese-workflow.md) afterward if the user also wants a separate direct-from-JP translation with trans notes.

## Procedure

1. Identify the exact EN, VI, and JP files in the user-specified directory. Sync VI to EN before mapping: check multiple semantic anchors at the start, middle, and end; use timing only to narrow candidates. Never let an unverified auto-offset decide which lines match.
2. For each EN cue, locate the VI span expressing that utterance across the surrounding dialogue sequence. Factor in `Actor`, neighboring lines, and JP when needed. One-to-many and many-to-one semantic mappings are allowed; a mistranslated VI cue is an edit candidate, not `missing`. Record the selected VI source only after confirming meaning.
3. Use approved Vietnamese episodes as the reference for voice, character relationships, pronouns, terminology, forms of address, colloquial register, cadence, and spelling. Build a compact lookup sheet; for recurring scenes or callbacks, compare against approved episodes if the JP carries the same meaning here. Do not copy old lines when context or source wording has changed.
4. Edit the selected Vietnamese text to fix mistranslations, missing/extra meaning, names, pronouns, stiff phrasing, and typos. Follow JP meaning where EN diverges; never translate directly from EN and pass it off as the VI source. Preserve negation, conditionals, certainty, subtext, and the distinction between proper names/nicknames and common nouns.
5. Mark `missing` only after searching broadly in VI and checking adjacent/concurrent EN cues, merged spans, and timing shifts. If the user confirms a line is genuinely missing and asks to fill it, use JP and reliable context; without explicit confirmation/authorization, keep the missing state explicit.
6. Audit all dialogue cues for meaning and voice. The exporter preserves hidden `{EN}` comments and `split`/`merge`/`missing` provenance per schema. Keep review notes separate in the map/report; never strip provenance from the `Full` output on your own. If the user requests a final clean-edit copy that retains only unresolved notes, create or edit it in a separate scoped file and prove `Text`/format are unchanged outside scope. Re-read the current file before resuming so the user's latest edits are preserved.

## Tools & References

Use `scripts/alignment/sub_align.py` to preflight source pairs, sanitize/sync, generate review clusters, compile decisions, and export against the EN master. Read [map_schema.md](alignment/map_schema.md) when writing maps or troubleshooting export errors. Per-cue semantic alignment rules and Vietnamese wording/line-break standards are in the final two sections below.

Keep batches small enough to retain dialogue context. Do not load full reference episodes into every turn; maintain a compact voice/glossary/callback sheet and expand only on difficult passages. Review every dialogue cue even when it looks matched. Preserve timing, order, style, actor, and functional tags from the EN master.

## Running the Aligner in ASS Studio

Run from the skill directory using the task's actual file paths. Specify `--styles` explicitly whenever signs/songs share a style; the default list is only a parser heuristic. Alignment IDs are **0-indexed**, unlike OCR IDs which are usually **1-indexed**.

```bash
python3 scripts/alignment/sub_align.py preflight --en-dir /path/en --vi-dir /path/vi --inspect-styles
python3 scripts/alignment/sub_align.py sanitize-sync --en-file /path/en.ass --vi-file /path/vi.ass --styles Default,Alt --offset none --out-data /path/work/data.json
python3 scripts/alignment/sub_align.py cluster --in-data /path/work/data.json --out-candidates /path/work/candidates.json
python3 scripts/alignment/sub_align.py triage --in-data /path/work/data.json --in-candidates /path/work/candidates.json --chunk-size 50 --overlap 3 --out-plan /path/work/triage.json --compact
python3 scripts/alignment/sub_align.py review --in-data /path/work/data.json --start-en 0 --count 16
python3 scripts/alignment/sub_align.py compile-map --in-data /path/work/data.json --in-decisions /path/work/decisions.jsonl --out-map /path/work/map.json
python3 scripts/alignment/sub_align.py export --en-file /path/en.ass --in-data /path/work/data.json --map-pr-file /path/work/map.json --styles Default,Alt --out-file /path/output.Full.vi.ass
```

**Parallel chunked map-reduce (>80 cues)**: avoid 20 sequential `review` batches in one context ($O(N^2)$ token growth). Run `sub_align.py triage` (strictly mechanical timestamp/candidate-count partitioning — zero linguistic heuristics) to emit disjoint 40–60 cue `owned` ranges with read-only `context_before`/`context_after` overlaps, distribute chunks with one compact (~1 KB) voice/glossary sheet to parallel workers, then merge JSONL decisions into `compile-map`.

`--offset none` in the example does not replace an actual offset survey; pass `auto` or a verified second offset when needed. `cluster` and `review` only surface candidates—they never confirm a match. The agent populates each cue's `source_parts` and `reviewed` flag after reading the meaning. `compile-map` / `export` validate schema, source identity, and coverage while preserving EN structural fields; boolean `true` flags are not automatic linguistic sign-off.

The integrated build keeps the existing alignment code intact. Before exporting, verify parser format support on the real input and diff structural fields afterward; do not use the aligner in place of field-edit helpers to arbitrarily edit complex typeset ASS files. If custom `Format` lines or functional inline tags would not be preserved, keep the source intact and handle via `ass-model` / `field-edits-qc` instead of forcing the parser through. The VI source may be ASS or SRT; an SRT source does not strip the ASS master structure from the output.

## Per-Cue Alignment Rubric

The unit to resolve is always the EN cue; VI is where you find the corresponding translation evidence.

1. **Decision loop per EN cue**: Read the target EN cue and its adjacent/concurrent EN context (core meaning, speaker, new turn vs. continuation; never treat line length or style as a proxy for meaning). Inspect nearby VI cues both before and after, widening the window if needed (`cluster` does not cover every case). Match by meaning and utterance function rather than word count; select a full cue, a slice, or multiple spans. An unused VI cue is never by itself a reason to assign it to the current EN cue. After finishing all EN cues, read the full dialogue flow to catch dropped, duplicated, or misplaced ideas.
2. **When cue boundaries differ**: Split along actual semantic boundaries present in the VI source, never by character count or because cue counts differ. Never invent new VI lines just so every EN cue has text. Reference a full cue with `vi_id`; reference a slice with `[start,end)` into `source_text` in source order, without assigning the same VI characters to two EN cues.
3. **Overlapping cues & speakers**: When multiple EN cues share a VI region, read them as a group to separate speakers, then emit results per EN ID. Keep speaker dashes (`-`) when the target EN cue contains multiple speakers; remove them when the target EN cue has only one speaker.
4. **Unlocated VI lines (`missing`)**: Use `missing` only after searching widely around the expected time, checking timing drift, and inspecting adjacent/concurrent EN cues. `Effect` (`split`/`merge`/`missing`) is computed by the script from actual source references; `missing_review` / `semantic_review` flags are not self-justifying evidence.
5. **Style pass & JP verification**: Distill concise character/relationship notes from approved Vietnamese episodes (pronouns, terminology, register, cadence). Use JP to verify meaning and resolve EN divergences, not to replace the VI source. Retain hidden `{EN}` and split/merge tags in the auditable `Full` output; strip provenance only when the user explicitly requests a separate final-edit file.

## Vietnamese Wording & Line-Break Standards

- **Preserve the source translation**: Maintain established meaning, politeness level, and pronouns; do not rewrite Vietnamese just to mirror English syntax. Fix clear typos/punctuation and extra whitespace while preserving ASS tags and intentional phrasing. Never inject content absent from the VI source.
- **Readable line breaks (`\N`)**: Prefer natural phrase/clause boundaries; avoid splitting compound words, proper names, numbers with units, or tight collocations. Balance visual line width, reading speed, and cut rhythm rather than enforcing a rigid character cap. Keep speaker dashes (`-`) only when a target cue truly contains two speakers. When no wording fix or reflow is needed, keep the selected source span verbatim.
