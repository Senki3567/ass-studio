# Dialogue, Translation & Cross-Episode Consistency

> **Quick-Start (Read lines 1–45 first)**: Lock the master (cue/timing) vs. meaning source before editing · preserve `{EN cue text}` and provenance in auditable `Full` outputs · for >80 cues, run `sub_align.py triage --chunk-size 50 --overlap 3 --compact` and parallelize chunks with a ~1 KB glossary · check CPS, line breaks, and timing with `studio_pipeline.py qc --compact` and `ass_tools.py compare --compact`.

## Define the Source & Output Contract

Separate three distinct jobs: editing an existing translation; aligning sources with different cue boundaries; translating directly from JP. Establish which file is the structural master (cues/timing/styles) and which source governs meaning. Never assume EN is always master or always authoritative—follow the user's contract. In EN-first alignment, EN defines the cue slot/question to match, VI supplies the existing Vietnamese wording, and JP/audio settles original meaning.

When a workflow specifies `Full.vi.ass` with `{EN cue text}`, provenance `Effect`, or a map schema, preserve those artifacts strictly per contract. Never post-process away provenance after the exporter. An independent direct-JP translation must never pose as an aligned VI source, nor use `Full`'s Vietnamese `Text` as its meaning input. Keep separate deliverables distinct when requested.

Alignment and direct-JP workflows are documented in [alignment-workflow.md](alignment-workflow.md) and [direct-japanese-workflow.md](direct-japanese-workflow.md) with their companion scripts and schemas. Use the right mode directly—no external skill installation is needed.

Lock note roles **per output**: JP-analysis trans notes, source-alignment provenance, and technical review flags for the user are three different things. If the user only wants trans notes in the Japanese reference copy, do not copy them into the aligned VI copy or independent translation. Notes should analyze clauses, elided subjects, relationships, nuance, and uncertainties useful to a translator; citing a Vietnamese line's location does not substitute for translation analysis.

## Audit with Stable Criteria

Read the sources actually relevant to the cue: the full JP clause and preceding context, then the relationship/voice sheet, transcripts, official materials, or interviews when available. Reviews and wikis help with background, never to inject unstated meaning into a line. Record which sources were opened and what each supports. A human translator's draft can serve as a voice model; independence and edit rights still follow the output contract.

For every finding, keep cue identity, current text, supporting source/clause, error category, proposal, and back-check. Prioritize mistranslation, wrong subject/negation/added facts, out-of-character register for the scene, evidenced callbacks/motifs, and reading cadence. Swapping synonyms just to "sound more human" is not automatically an error. Do not blacklist all Sino-Vietnamese words from a few awkward lines, nor force recurring phrases to stay identical when a new scene demands a shift. On follow-up audits, check open issues and regression risks against the same criteria; never move the goalposts between rounds just to manufacture new edits. "No new errors found in the checked scope" does not prove every line is flawless.

When evaluating CPS on multi-layer or chained dialogue, determine the lifetime of the same utterance and the text actually visible in each segment; do not treat brief flash events as standalone sentences. Readability edits must preserve core meaning; text-only tasks never authorize retiming. Re-verify mappings, tags, untouched text, and target scope after expanding from a compact table.

## Align by Meaning, Search by Timing

Use a rough offset to bracket candidates, then read the full dialogue exchange. Cues may split or merge differently across sources; index and overlap do not prove semantic equivalence. Allow one-to-many and many-to-one mappings with explicit spans—never duplicate a full sentence onto every child cue. Check concurrent speech, held lines, adjacent cues, and timing drift before concluding `missing`.

A mistranslated VI line can still be the right candidate for a cue. Confirm meaning before recording the VI source; never mark `missing` merely because lexical overlap is low. If a source part is referenced in multiple places, verify whether it is legitimately split or accidentally duplicating content. A missing cue and a partially omitted clause are two different situations.

## Read Context & Speaker Accurately

Inspect surrounding lines, character relationships, the visual scene, and audio when available. Preserve negation, conditionals, certainty, agent/patient roles, and nuance. Verify proper names, nicknames, and place names; never invent a name from an ambiguous sound just to make a line flow. Existing transcript labels and `Actor` fields are hypotheses to verify, not ground truth.

Pronouns and forms of address are directed, scene-dependent, and evolve over time: how A addresses B does not necessarily mirror how B addresses A. Build a compact matrix from approved episodes: speaker→listener, `tớ/cậu/anh/em`, honorifics, self-reference, nicknames, register, and scene exceptions. Never flatten all of a character's conversations into a single pronoun pair.

Without audio, some speaker and homophone disputes cannot be resolved. Keep uncertainty explicit and note exactly what needs listening; never push guesses into automated `Actor` edits. Simultaneous `Default`/`Alt` lines may be intentional—fix layer/layout issues only when rendering proves a collision.

## Resolving Hard Lines & Verifying Edits

When multiple readings exist, read the entire turn and all cues carrying the rest of the clause. List the meaning-bearing elements: agent/patient, negation, tense/aspect, conditionality, certainty, person reference, and relationship. Use JP, audio, and scene context per the source contract to arbitrate; reference EN/VI and current `Actor` are hypotheses to test, not majority votes.

Try a few concise Vietnamese renderings of the same core meaning, then back-check each element above. Read the Vietnamese track alone in playback order to catch stumbles, garden-path phrasing, voice shifts, or ambiguous addressees. Any rewrite for naturalness must pass a second meaning check—fluency never proves accuracy. Never add a name, subject, or cultural gloss just to paper over an uncertainty.

For terminology, wordplay, or cultural references, consult appropriate sources when needed and leave a concise rationale for downstream editors. For speakers and pronouns, rely on evidence from the exact scene and narrative layer; a relationship in a flashback does not automatically carry into the present. If audio was not heard or two readings remain plausible and change the translation, keep a note stating the exact decision point.

In EN–VI alignment, first locate the existing Vietnamese span answering the EN cue and edit only within scope. In OCR-only workflows, this editorial selection process must never replace text visibly burned into the frame. See [problem-solving.md](../core/problem-solving.md) to pick the right evidence source for each mode.

### Five Separate-Goal Passes

1. **Source comprehension:** record clauses, relations, agent/patient, negation, tense/aspect, certainty, register, and ambiguities. Do not polish Vietnamese prose yet.
2. **Meaning transfer:** draft Vietnamese preserving all semantic commitments; flag terms/pronouns needing glossary or scene evidence.
3. **Vietnamese copyedit:** refine word order, drop redundant clear subjects, tune rhythm and character voice. Back-check every major change against Pass 1 so no meaning drops.
4. **Continuity:** read neighboring cues and full turns to catch garden-path reads, split/merge omissions or duplicates, speaker swaps, and layer-specific pronoun shifts.
5. **Presentation:** check duration, line breaks, rendered width/font, and reading load. Condense meaning only if the brief permits and core information remains intact.

During review, tag findings as `source-understanding`, `semantic-loss/addition`, `reference/pronoun`, `register/voice`, `continuity`, `naturalness`, `readability/layout`, or `uncertain-needs-source`. Each category requires different evidence; a layout issue does not authorize changing meaning, and an unverified audio line cannot be promoted to a confirmed mistranslation.

For every substantive edit, keep a compact evidence pack: cue/time, source span, required context, current text, semantic commitments, proposal, finding category, confidence, and what still needs listening or lookup. That lets another editor challenge the call without trusting a single similarity score or vague rationale.

## Natural, Readable Vietnamese

Edit Vietnamese to match approved character voice, avoiding English calques, redundant subjects, stiff abstract nouns, and bloated lines. Preserve subtext and conversational rhythm; do not make a character sound more literary than they are. Break lines at semantic boundaries with visual balance, avoiding orphaned short words; measure rendered width with the actual font in-frame rather than counting characters alone. High CPS is a review signal, not automatic license to retime or cut meaning.

Read the Vietnamese track **strictly in display order**, including sentences spanning multiple cues. If viewers must mentally backtrack on cue 1 after reading cue 2 (garden-path), restructure the clause while keeping agent/patient, negation, conditions, and reveal order intact. [Kaleido: Editing](https://kaleido-subs.github.io/handbook/roles/editing/) documents this sequential-reading hazard; treat its English examples as pattern recognition only, not English punctuation rules for Vietnamese.

In direct-JP translation, lock core meaning and character voice first, then choose the naturalness level: keeping a Japanese term, using a Vietnamese equivalent, or conveying it via context is a per-line/per-project call. Check that creative phrasing never drops information, negation, or relationships. Research terminology/culture when needed and record source/confidence. [Kaleido: Translation](https://kaleido-subs.github.io/handbook/roles/translation/) discusses balancing literalness and adaptation while noting its page is a draft—do not treat one fansub group's preference as universal law.

Distinguish **internal trans notes** (in `Effect` or an editorial log) from **on-screen translation notes**. When a `Full` or `.vi.from-jp.ass` contract requires internal notes, keep full provenance; they are not meant to appear on screen by default. Use on-screen TL notes only when genuinely necessary to understand the scene or requested by the user, after first trying to weave the meaning into the dialogue and checking reading load.

Preserve functional tags, required line breaks, `Actor`, timing, and `Style` on text-only edits. When replacing text across per-character inline overrides, map the visible text spans and retain functional tags—never blanket-strip braces and destroy effects.

## Multi-Episode Consistency

Build a compact, evidence-backed glossary and voice sheet with cue/source citations. On recurring lines, compare the current JP and context against approved episodes; reuse phrasing only when meaning and relationship match. Intros and flashbacks may slice cues differently—align by content, never by line number.

Cover the full user-requested scope. Separate confirmed errors from stylistic choices, listing cue/time, source span, current text, proposal, and reason. When authorized to edit, start from the current baseline and apply field guards per [field-edits-qc.md](../qc-delivery/field-edits-qc.md). Never silently edit other episodes just because a term surfaced in the current one.

## Technical Actors, Addressees & Narrative Layers

Separate **Actor string normalization** from **identifying who is speaking**. Spaces around `&`, invisible characters, Unicode variants, and group labels can be technical noise; `Minami/Manami` or `Sister/<proper name>` still require source/context verification. Compound actors may encode speaking order—sort only if project convention confirms an unordered group. Never batch-rename near-matching names by edit distance.

When isolating dialogue, exclude technical actors such as `lead-in`, `hi-light`, `translation`, or `lead-out` by inspecting event role, `Text`, and `Effect`; never assume every non-empty `Actor` is a speaker. Overlapping `Default`/`Alt` events may occupy distinct screen positions across cuts or represent simultaneous speech. Render and read context before merging; unchanged cue count does not prove zero semantic loss.

Pronoun tracking must include narrative layer: present timeline, flashback, narration, inner monologue, group address, and in-universe film/stage roles. A pair who switched to `anh–em` in real life may still use `chị–em` or `bạn–mình` in old footage or scripted scenes. Transition points are tied to user-confirmed scenes and relationship milestones, not episode boundaries or "everything after episode N." Track third-person references too: `"bạn ấy"` referring to a third party must not be swept into a speaker–listener pronoun pass.

Standalone honorifics and name-attached suffixes follow distinct conventions: in this repo's reference case, standalone `Senpai` is capitalized while `Ichika-senpai` stays lowercase. That is a project-specific rule—distinguish translated titles (`"đàn chị"`), direct address, and suffixes instead of running blind substring regex replacements.

## Semantic Verification Without Fabricated Evidence

Watch for dropped negation, agent/patient swaps, tense/aspect shifts, and certainty drift (`"chưa làm"` vs. `"chưa định làm"`, `"suýt hối tiếc"` vs. `"từng hối tiếc"`). Verify against the full source sentence and following cue rather than editing just because a JP word can gloss as X. Lines about school schedules or holidays need the original text and adjacent scenes; cite external facts clearly when used.

Auxiliary transcripts and EN labels are supporting evidence only. Ambiguous hearings such as `目が`/`メガネ` or unclear sentence-initial syllables require real audio or an explicit unverified-audio note; seeing someone wear glasses on screen does not prove what word they spoke. Never claim to have "listened" merely because you extracted a WAV, plotted a waveform, or read a transcript. If the session/tool cannot process audio, state that limit clearly and finish the text/visual scope assigned.

Older reports can contradict themselves (for example, marking divergent VI as `missing` and later revising the rubric). Follow the active contract and cue evidence rather than reproducing old report errors to keep `missing` counts matching. After export, verify that the delivered file is **byte-identical to the approved output** or has a diff strictly within requested scope; never silently strip hidden `{EN}` comments or provenance because they look cluttered.

## Character Voice & Scoped Line Breaking

A pronoun table is a starting point, not a blind find-and-replace engine. When dialogue gets stuck in rigid `"tôi–cậu"` repetition, consider relationship, closeness, age/role, inner monologue, and calling by name or title; Vietnamese naturally drops already-clear subjects. Never assign pronouns by assumed gender; for gems or non-human characters, rely on canon evidence and project convention. When the user requests only a pronoun pass, do not rewrite the rest of the Vietnamese text to taste.

Read chained cues before claiming missing conditionals or uncertainty—a later cue may sit under `"có lẽ/nếu"` from the prior cue. Separate certainty, target, duration (`"ít nhất"` vs. `"khoảng"`), and added interpretation errors from voice preferences; cite the full JP/source clause in the report.

For text-preserving line-break passes: insert `\N` only inside visible text runs, preserve tags/whitespace per scope, and avoid splitting noun–modifier pairs, proper names, or fixed expressions. Balance by **rendered width** under the actual font and margins, not raw character count. The Houseki case (at most one new `\N`, top line shorter than bottom, short lines kept single-line) is a project-specific brief. Inspect existing breaks before inserting and prove visible content outside breaks is unchanged. `\n` or raw newlines do not replace `\N`; check `WrapStyle` and `\q` tags during render.

When measuring similarity between translations, define the unit (cue/segment), tag/linebreak normalization, duplicates, and split/merge handling; align by meaning and report both metric and denominator clearly. Lexical overlap is neither a provenance probability nor a translation-quality score—never infer quality or authorship from a single cosine/edit similarity number.

## Adaptive Piecewise Alignment

When aligning timing between different release masters (e.g., TV broadcast vs. Blu-ray BD RAW):
- **Non-linear Jumps**: Recaps, sponsor cards, or shifted OP/ED placements mean the timing delta is not a single constant across an episode. Example: Cluster A sits at ~`+830ms`, Cluster B after OP at ~`+20ms`, Cluster C across a recap jumps to `+10,150ms` then returns to `+10ms`.
- **Anchor-Driven Offset Model**: If $\Delta = T_{\text{target}} - T_{\text{ref}}$ stays consistent across independent anchors, a global offset suffices. If $\Delta$ drifts linearly, check timebase/FPS; if it jumps at recaps/OP/cuts, segment piecewise. Clustering or sliding windows can help locate boundaries, but always verify against scenes and cues—no single algorithm fits every episode.

## 1:N Splitting & N:1 Merging Immunity

A long Japanese sentence may split into multiple Vietnamese cues, or several short lines may merge to fit shot rhythm. Cue count and target CPS are governed by audio, meaning, text length, and real readability—never enforce a hardcoded 2–3 cue split or 20 CPS ceiling:
- **False Cutoff Trap**: Naive 1:1 timestamp comparison flags the first child cue as "ending before speech finishes" (false cutoff).
- **Cluster Boundary Verification**: Group consecutive cues belonging to one utterance into a single span. Compare the first cue's start ($\text{Start}_1$) and last cue's end ($\text{End}_N$) against audio, then verify rhythm/meaning at internal boundaries. This avoids false flags on mid-utterance child cues; do not cite a fixed false-positive reduction rate without measuring on a concrete corpus.

## Cross-Episode Persona Matrix

- **Track directed relationship pairs**: Maintain a series-wide matrix (e.g., Kaito ↔ Ichika, Kaito ↔ Kanna, Tetsuro ↔ Mio, Remon, Manami, Rinon).
- **Separate four narrative layers**:
  1. *Present timeline*: Standard ongoing events.
  2. *Turning-point scenes*: After a confession, pronouns may shift from friendly to intimate (`anh–em`), but verify whether the shift happens immediately or the next day.
  3. *Flashbacks / Inner monologue*: Keep their own distinct voice and register.
  4. *Play-within-a-play*: When characters act out a script they are filming, pronouns follow the scripted roles rather than real-life relationships.
- **Honorific & suffix conventions**: Follow project rules (e.g., capitalized standalone `Senpai`, lowercase `Ichika-senpai` when attached to a name).

## Smart Line Breaking by Margin & PlayRes

When auditing and breaking subtitle lines:
1. **Compute effective available width**:
   - $\text{eff\_L} = (\text{Event.MarginL} > 0 \ ?\ \text{Event.MarginL} : \text{Style.MarginL})$
   - $\text{eff\_R} = (\text{Event.MarginR} > 0 \ ?\ \text{Event.MarginR} : \text{Style.MarginR})$
   - $\text{avail\_w} = \text{PlayResX} - \text{eff\_L} - \text{eff\_R}$
   - $\text{center\_x} = \mathrm{round}\left(\frac{\text{eff\_L} + (\text{PlayResX} - \text{eff\_R})}{2}\right)$
2. **Measure real pixels via libass**:
   - Run `scripts/scan_layout_overflow.py <file.ass>` with `WrapStyle: 2` (unwrapped) to measure actual rendered pixel width of each line/half-line.
   - Do not rely on raw character counts; proportional fonts vary widely in glyph width.
3. **Agent linguistic line-break rules**:
   - **Respect grammar**: Break at clause boundaries, after punctuation, before conjunctions (`thì`, `và`, `mà`, `nhưng`), or at prepositional phrase boundaries.
   - **Preserve semantics**: Never split Vietnamese compound words (e.g., `quà lưu / niệm`, `đại / lễ`, `xác / con`).
   - **Visual balance**: Minimize rendered width difference between top and bottom lines; both halves must stay $< \text{avail\_w}$.
4. **Tight line-spacing fallback via split events**:
   - If a font's default libass line height is too wide, split the cue into two parallel events:
     - Line 1 (top): `{\pos(center_x, y_top)}`, set `Effect = Split_L1`.
     - Line 2 (bottom): `{\pos(center_x, y_bot)}`, set `Effect = Split_L2`.
     - Set `MarginL=0, MarginR=0` on both events to avoid margin interference with `\pos`.

For OCR workflows and editable lyrics, see [ocr-workflow.md](ocr-workflow.md) and [karaoke-design.md](../karaoke/karaoke-design.md).
