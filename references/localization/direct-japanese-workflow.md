# Direct Japanese → Vietnamese Translation Workflow on an EN Frame

## Inputs & Roles

- **EN ASS** defines cue order, timing, style, actor, tags, and output boundaries.
- **`Full.vi.ass` from the integrated alignment workflow** provides the aligned structural shell and starting point for the second file. Use it to preserve cues, inspect what was edited, and compare post-translation; never use its Vietnamese text as your meaning source or phrasing template.
- **JP ASS** is the authoritative source for meaning, interpretation, and nuance. Japanese timing and cue boundaries may differ from EN.
- **Approved Vietnamese episodes** guide character voice, terminology, and spelling; they must never override JP meaning.

## Producing the Second File

1. Read EN, `Full`, and JP together by meaning, actor, and adjacent turns—never pair by timing or cue index alone.
2. Copy `Full` to a new file. Preserve cues, order, timing, style, actor, tags, and all other event fields; replace only visible `Text` with the direct Japanese translation and `Effect` with the trans note. If `Text` carries hidden `{EN}` comments per project convention, keep them intact and confirm they do not render. Never modify `Full`. By default, place the new file beside `Full` with suffix `.vi.from-jp.ass`, or use the user-specified filename/folder.
3. Map Japanese lines to the corresponding EN cue by meaning. Allow JP cues to merge, split, or shift in time; do not force 1:1 cue matching. Use EN as a diagnostic aid to spot interpretations, then verify against JP. Translate directly from JP, preserving elided subjects, forms of address/honorifics, negation, conditionals, certainty, discourse particles, repetition, and trailing-off lines. The Vietnamese line may run longer if needed to stay faithful—prioritize clarity and fidelity to the original.
4. Track names and nicknames across the story, especially Japanese words that also read as common nouns. Separate what is explicitly in the script from what is inferred from context. When EN and JP diverge, translate from JP and explain the impact in the note when it matters for editing.
5. Mark `missing` only when no corresponding JP utterance exists after inspecting adjacent cues and merged spans. Track JP gaps independently from VI-source gaps in `Full`. If JP content has no dedicated EN cue, fold it into a natural neighboring cue when appropriate; otherwise report its location and reason without inserting extra events on your own.

## Trans Notes in `Effect`

Write a dedicated Vietnamese trans note for **every dialogue cue**. Each note must help a translator/editor pick the final Vietnamese line: state the actual meaning in context; explain key Japanese words/structures and how they shift nuance or implication; spell out elided subjects, forms of address, relationships, politeness level, and links to adjacent cues when a sentence spans cues. Note name/nickname readings or JP–EN divergences whenever they affect translation choices.

Be specific enough to be actionable—never write generic labels like `"thân mật"`, `"buồn"`, or `"ngạc nhiên"`, yet do not pad simple interjections just to fill space. Do not open with a raw JP quote followed by a colon, and do not copy full Japanese sentences unless doing so genuinely clarifies the point. If a transcript looks slightly misheard but context makes the meaning certain, record the reading and evidence; request an audio re-check only when at least two plausible hearings would change the translation.

Per the current Waiting in the Summer project convention, prefix every `Effect` note with four leading spaces. For other projects, follow their established format or explicit user instructions. Avoid ASCII commas inside `Effect` because commas delimit ASS event fields.

## Token Discipline & Output Verification

Maintain a compact (~1 KB) lookup sheet for terminology, relationships, and recurring lines instead of reloading full reference episodes into every batch. For episodes >80 cues, run `sub_align.py triage --in-data data.json --chunk-size 50 --overlap 3 --compact` to partition cues into disjoint ranges and translate chunks in parallel (passing only the compact glossary + 3-cue context overlap) rather than sequentially in one growing context. Never skip any dialogue cue.

Before delivery:
- Confirm every EN dialogue cue has either a translation or a justified `missing` marker, plus a matching trans note.
- Confirm the new file preserves all cues, timing, styles, actors, and tags from `Full`/EN.
- Confirm `Full` itself is untouched and that the direct translation follows JP rather than drifting toward `Full`'s wording.
- Confirm `Effect` indentation matches project convention and punctuation does not break ASS field structure.

## Tools in ASS Studio

Use the parser documented in [ass-model.md](../core/ass-model.md) and `scripts/ass_tools.py` to inspect, patch, and compare the separate output once the JP mapping and translation decisions are finalized. The `Full` shell supplies only structural fields and hidden `{EN}` comments—not source text to paraphrase. Scope the patch plan to `Text` + `Effect` with expected cue identity; never edit the original `Full` file. No external skill is required.
