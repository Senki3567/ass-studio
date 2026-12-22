# Evidence from Cross-Project Subtitling Sessions

This index extends [history-evidence.md](history-evidence.md). It records operational lessons without copying transcripts or credentials, and without turning Houseki-specific or single-OP choices into universal rules.

## Scope & Confidence

This expansion reviewed 18 relevant sessions—latest snapshots of 10 Codex chats and 8 ChatGPT chats. For 9 of the Codex sessions, user messages and outcomes were extracted from local rollouts, deduplicated, and stripped of system/approval chatter. "Reading a chat" does not mean re-opening every raw video/image/audio/artifact from that session or re-certifying historical outputs. Cloud snapshots omit expired attachment payloads; note that limitation when reusing findings.

| Source / Thread ID | Additional Lesson or Limitation | See Reference |
|---|---|---|
| Editable OP/ED — `01a0da12-2672-7e83-9f31-9a0aae430a02` | 4,038 rendered events; source/generator roundtrip; full-line spacing, border-under-fill, right alignment, and particle retargeting | `karaoke-design` |
| Houseki OCR/grouping — `01a0d86c-36b7-7520-9bf9-70d34d6aae7c` | Misread style inventory; scrambled karaoke order; OCR re-translated; ED reuse of 11 lines; provenance/rescue; source scope | `ocr-workflow`, `output-organization-folds` |
| Houseki sign-off & lyric exception — `01a0d957-ad44-79a1-ac9d-9bf60f7d2084` | Coverage != accuracy; ep 8 ED differed by 9 cues; at most one new `\N`; OP chapter had keyframe preroll; JP QC still incomplete | `ocr-workflow`, `dialogue-localization`, `full-scale-series-production` |
| Houseki review prep — `01a0ddc7-a45d-76c1-a1d6-2de4600e6f08` | Handoff required full JP dialogue audit, not just a pronoun pass; snapshot did not prove review was finished | `field-edits-qc` |
| Houseki sync revised — `01a0de4d-d818-7201-b63a-f1f41e749e3f` | Wrong folder/diff baseline; 350 Text and 745 Effect diffs; required preserving target notes during dialogue sync | `output-organization-folds` |
| Gradient — `01a101a2-376e-77a2-9341-7511cbc17bef` | Full 6 anchors and phase continuity across 25 lines; lines 12–13 kept border gradients; user reverted "8 colors" back to 6 | `color-palette-validation` |
| Shapery — `01a0f688-c0b3-7b31-9781-6c5d5720aca9` | Fit Curves/Flatten can enlarge paths; test parameters on copies only; shapes differ from vector clips; verify plugin/version | `geometry-animation`, `render-performance` |
| Image tracking — `01a0f6c1-c29c-77a1-9343-edc34f8a69c3` | 76 complete frames did not prove zero jitter; `\org` already followed track, correcting an earlier "static org" claim; actual text/font/perspective still open | `typesetting-tracking` |
| Chapter OP — `01a0da1d-5605-7c72-ba2e-650ac41eec1a` | Stream-copy by chapter keeping video/audio; never reuse one case's timestamps on another title | `full-scale-series-production` |
| EN-first skill — `01a0d2a4-533c-7e22-8b00-d9232a87db91` | Overlapping/split dialogue needs the exact matching VI span; never treat a VI cue as indivisible; never duplicate source text onto an unrelated cue | `dialogue-localization`, `ocr-workflow` |
| Cloud Houseki pronoun review — `6ab7c943-cea4-83ec-af5f-0a69ffa97404` | Mechanical `tôi–cậu` flattens character voice; similar old ZIP links; 495/496/4 diffs belonged to different baseline pairs | `dialogue-localization`, `output-organization-folds` |
| Cloud diff/LFS — `6abbd6d3-63a4-83ec-a479-c0db7fc86384` | "ASS text is always tiny" is false; inspect where bytes actually live before changing storage; never blindly copy old `.gitattributes` | `full-scale-series-production` |
| Matrix — `6aba92f8-6eac-83ec-a8fe-d8569e431522` | Header-only advice did not prove visual preservation; re-verify against primary docs and target pipeline | `color-palette-validation` |
| Size-capped Houseki hardsub — `6ab7a730-6a10-83ec-8ae1-107af02c5f17` | User wanted `< 20 MB` at 1080p; keep raw source to re-encode cleanly; font fallback is not automatically equivalent | `render-performance` |
| Separate video/audio/ASS/fonts — `6ac10000-d830-83ec-bcb8-d18ccedae4e8` | Align video/audio/sub clocks consistently; longer audio needs explicit trim scope; local encode success != cloud upload success | `render-performance` |
| 25-event ASS lyrics — `6ab6d4b3-a9bc-83ec-a2f8-0854fe4a6ffc` | Preserve exact format, count, source tags, and romaji `\k` when replacing only Vietnamese lyrics | `karaoke-design` |
| JP/VI CSV cue review — `6aba786c-2f1c-83ec-82e5-626cde017223` | Read chained cues before flagging missing nuance; `"ít nhất"` != `"khoảng"`; added inference distorts meaning | `dialogue-localization` |
| Comparing two translations — `6ac26d25-2018-83ec-b3a6-93c551b2fbe3` | Similarity scores skew on duplicates/typesetting/splits; shared phrasing proves neither independence nor copying; state metric and baseline | `dialogue-localization`, `output-organization-folds` |

## Additional Cross-Check from October 2026 Local Logs

A 2026-10-20 audit inventoried Codex logs (including `.jsonl.zst`) and Antigravity SQLite history, extracting user messages and visible replies while separating sub-sessions/approvals from independent threads; missing search-index entries in Antigravity were verified against raw steps. The rows below are **historical evidence**, not fresh benchmarks or model rankings. Historical media was not all re-inspected; "agent reported checked" differs from "user approved" and "artifact independently verified."

| Source & Locator | Feedback → Required Fix → Observed Final State | Applies To |
|---|---|---|
| AG `27d4338d-de74-4a5c-a329-478e52eff9e8`, user 1187–1560 | Repeated translation passes kept churning lines; user noted lack of rubric. Lock criteria and separate meaning/voice/callback errors from word taste; more rounds != higher quality | `problem-solving`; `dialogue-localization` |
| Codex `01a12517-ac4b-7c72-bc8e-230c713671bd`; AG `ed660187-2553-4dcf-a535-521373d938a5`, user 286 | Real audio/transcript uploaded, still insufficient to prove every Actor; default `MATCH`, cross-batch speaker IDs, and blanket notes needed fixing. Ended with candidate/report, not full-film voice proof | `field-edits-qc` |
| Codex `01a12ee8-86fc-77e0-a737-85d9f71e8564`, user 763–781 | Converting `Dialogue` to `Comment` was misreported as deletion. Compact tables must retain kind/membership and expand only edited `Text`; Actor review stays outside export | `output-organization-folds` |
| AG `9146b445-45a8-46cd-966f-991c26e2f8c1`, user 0/165/207 | Built compact sheet, added columns via old grouping logic, and changed theme while user was editing. Require stable IDs/headers and fresh reads; dry-run != final import | `output-organization-folds` |
| AG `6ea790e8-0cda-4594-ad08-3b24c9f07999`, user 291–841; Codex `01a1449b-7a78-7b63-a4a4-2bbe6dc30a70` | User approved final frame; initial motion/handoff failed. Codex fixed perspective, then tone/sharpness against real surface, moved anchor, and integrated after sign-off. Never turn one "no `\fry`" lesson into a universal ban | `perspective-motion`; `scene-contract` |
| AG `27d4338d-de74-4a5c-a329-478e52eff9e8`, user 2762–4033 | Clouds shifted color over time instead of spatial patches; symmetry/coverage off; lead-in particles hid fade block. User rejected and requested handoff; visuals did not pass | `sign-fx-recipes` |
| Codex `01a14dfa-0bd7-7753-855e-11bdbafe59a2`, user 582–1188 | Evolved from single expanding dot to multi-region merge, trimmed detail/margins/duration, linked mask–text fade; dropped continuous slide after user feedback. User then authorized optimization and master install | `scene-contract`; `sign-fx-recipes` |
| Codex `01a14f0d-84bc-7dc2-a306-66bf144505d6`, user 1170–1950; artifact `ed-audit-20261018/REPORT.vi.md` | Optimization caused layout jumps, lost spacing, and corrupted attachment despite many render checks. Re-verify native text, font decode/hash, attachment-only vs. installed-only paths; keep target limits explicit | `render-performance` |
| AG `75ca1624-c6c2-4bf5-b4dd-ebdf2411c5e4`, user 263/1103/1162/1266 | Resumed wrong task; reverted to wrong checkpoint until user corrected. Handoffs must bind final request and exact snapshot; "inspect only" forbids running edits | `scene-contract`; `output-organization-folds` |
| Codex `01a15038-844d-7a00-9fa8-226034bfd2cc`, user 529–1641 | Full rebuild degraded `an2`; user only asked to fix clipped tips and tall peaks. Audit the whole shape family and keep margins when lowering peaks; user approved master install after targeted fixes | `problem-solving`; `sign-fx-recipes` |
| Codex `01a15038-844d-7a00-9fa8-226034bfd2cc`, user 2073/2127; AG `75ca1624-c6c2-4bf5-b4dd-ebdf2411c5e4`, user 1335–1480 | Rendered sub+audio on standalone canvas with padding; later variant switched to white background and bottom pad instead of shifting ASS. Completed render != user visual sign-off | `full-scale-series-production` |
| AG `412ec1a4-86af-41c8-bf7f-8ba0b7eeeb93`, user 1111–1796 | Sign folds skipped, renders missing/merged, cleanup wiped uncommitted manual edits. No final user confirmation of full recovery; never treat as a success case | `full-scale-series-production`; `output-organization-folds` |

## Practices to Carry Into New Tasks

- **Right source:** raw frames / OCR VI, revised drafts, and EN master play distinct roles. Visual style, name, or `Actor` never determines role or meaning alone.
- **Right version:** hashes, links, archives, and sync targets must share the compared baseline. An old "final" report never certifies current state.
- **Right scope:** OCR-only never re-translates; a pronoun pass is not a full JP review; line breaking never changes wording; stable grouping never re-sorts karaoke; cleanup never deletes raw sources.
- **Right verification:** cue/frame counts and coverage do not substitute for accuracy, actual glyph renders, playback checks, and inspecting the delivered package. State everything unmeasured, unlistened, or unresolved.

## Cases Never to Promote into Universal Rules

Fonts, margins, CPS, sizes, clips, alignments, and pronoun sets from one project never auto-apply to another. A Shapery guide for an older build does not prove newer builds share identical UI/behavior. A byte-identical original roundtrip does not prove an effect works on new lyrics. Keyframes are not scene cuts; re-encoding, stream-copy, and HEVC are task-specific choices, not defaults.

Sessions containing self-contradictory proposals, unverified reports, or deleted files should be used to choose *what to test*, never to copy conclusions. For concrete numbers or fixes, re-read current sources and primary docs first.
