# Problem-Solving Strategy by Subtitling Task Type

Read this when a request spans multiple steps, has an unclear root cause, or crosses harnesses/models. Motion is only one problem family. Fonts, geometry, animation, dialogue, audio, syncing, and delivery each require different evidence and checks. Read only the sections relevant to the task; a minor edit does not require running the full production pipeline.

## Framing a Completable Problem

From the prompt and active files, identify: the target object(s); the desired outcome; the authoritative source for meaning, structure, visuals, and timing; what is in scope to edit vs. already locked; and the final deliverable. Subjective requests like "more natural," "softer," or "cleaner" must be interpreted against the current build to choose a grounded trial—never mapped blindly to one fixed parameter. Ask only when a high-impact choice cannot be inferred; proceed on all clear, independent parts.

Classify the **unknown question**, not just the file extension or tool name. For the same `.ass` file, the real question might be "who is speaking?", "which font is actually loaded?", "which layer thickens the stroke?", "which cue owns this Vietnamese clause?", or "will this sync overwrite recent manual edits?". Every question must have a matching authoritative source and adjudicating check.

## Balancing Agent Judgment & Script Automation

This skill neither turns the Agent into a blind CLI runner nor forces the Agent to hand-author repetitive, token-heavy frames. Draw the boundary clearly before running commands:

- **Script Responsibilities (Deterministic Primitives & Multi-Frame Repetition)**: exact PTS/VFR frame extraction, 1-shot cover/typography/background probe & reconstruction (`sign_cover.py`), exact `\fs`/`\fsp` fit-box (`libass_render.py --fit-box`), single-pass span/flash/cut/cadence detection (`studio_pipeline.py span-detect`), numeric burn diagnostics (`visual_evidence.py preview-burn --diagnose`, `mpv-probe --diagnose`), auto-blur matching (`blur_match.py`), hash-locked parsing/patching (`ass_tools.py`), 3D/Bézier math (`quad-to-ass3d`, `bezier_fit`, `--smooth-contour`), 10ms-snapped FBF expansion, long multi-frame tracking (`motion_track --emit-ass`, `mesh-track`), and batch Tier-1 Vietnamese font patching + `diacritic_metrics` (`font_vi_patch.py`). Keep `visual_evidence.py ruler-crop` strictly as a **debug fallback** when numeric probes disagree with pixels.
- **Agent Responsibilities (Judgment, Minimalism & Aesthetics)**: inspect the scene to classify complexity before calling heavy pipelines; select the right model (`flat`/`gradient`/`vector-patch`, planar vs. ribbon vs. Lineart-First `C(s)`); handle exceptions (scene cuts, unusual shadows, textured/gradient cover patches blended with `\blur`); and perform the final numeric + 2× `libass` burn-in visual inspection instead of trusting `IoU` or `PASS` blindly.

## Method Map

| Problem Family | Solution Strategy & Decisive Test | Deep Reference |
|---|---|---|
| Motion Architecture & Reverse Engineering | Split 4 roles (Decomposer $\rightarrow$ Architect $\rightarrow$ Executor $\rightarrow$ Critic); reverse-engineer phase/cadence/trajectory/easing from raw; compile via Declarative Motion IR and score on 5 axes | [agent-motion-architecture.md](../typeset-motion/agent-motion-architecture.md), [scene-contract.md](scene-contract.md) |
| Fonts & Layout | Filter by stroke anatomy, render candidate sheets with the full real sentence; lock geometry to test fonts, then lock font to test width/spacing. Check font selection, Vietnamese diacritics, baseline, and word spacing | [font-selection.md](../fonts/font-selection.md), [font-reconstruction.md](../fonts/font-reconstruction.md) |
| Shapes, Masks & Occlusion | Bring contours/clips into a single coordinate space; check Booleans, holes, and layer order. Test mask-only and text-only over real footage, especially mid-fade | [sign-fx-recipes.md](../typeset-motion/sign-fx-recipes.md), [geometry-animation.md](../typeset-motion/geometry-animation.md) |
| FX & Animation | Decompose phases and properties; keep an absolute clock and compile per-event via `motion_studio.py compile`. Mute layers/phases individually to isolate conflicts; inspect phase-transition frames and editable source | [geometry-animation.md](../typeset-motion/geometry-animation.md), [karaoke-design.md](../karaoke/karaoke-design.md) |
| Color, Alpha, Blur & Material | Separate foreground, background, alpha, softness, and color pipeline. Test each component on the same frame/renderer; never infer a unique base color from one blended pixel | [color-palette-validation.md](../qc-delivery/color-palette-validation.md), [render-performance.md](../qc-delivery/render-performance.md) |
| KFX & Automation | Pick the implementation, build a minimal repro, count expansions, and trace one output back to source/template. Separate module/selection, generator, tag, and renderer errors | [kfx-templater-compatibility.md](../karaoke/kfx-templater-compatibility.md), [aegisub-cli.md](../karaoke/aegisub-cli.md) |
| Motion & Perspective | Measure accurate landmarks/frames/PTS, remove background drift, fit the simplest sufficient model (`motion_fit.py` & `motion_studio.py`), test held-out points and real glyphs. Log missing/extrapolated frames | [visual-reasoning.md](../typeset-motion/visual-reasoning.md), [typesetting-tracking.md](../typeset-motion/typesetting-tracking.md), [perspective-motion.md](../typeset-motion/perspective-motion.md) |
| Timing & Sync | Listen to surrounding lines, verify real scene cuts and split/merge cues. Compare multiple anchors to distinguish constant offset, drift, or cut differences | [timing-practice.md](../qc-delivery/timing-practice.md), [render-performance.md](../qc-delivery/render-performance.md) |
| OCR & Rescue | Read full text regions/sequences, preserve images and verbatim transcripts; distinguish no-text, uncertain read, service failure, and insufficient probing | [ocr-workflow.md](../localization/ocr-workflow.md) |
| Translation & Editing | Resolve full-turn meaning, verify subjects/negation/relations, draft natural Vietnamese, then back-check meaning and reading pace; check overflow with `scan_layout_overflow.py` | [dialogue-localization.md](../localization/dialogue-localization.md), [direct-japanese-workflow.md](../localization/direct-japanese-workflow.md) |
| Source Alignment & Split/Merge | Match Vietnamese spans to the semantic question of each EN cue, expanding context as needed; check omissions, duplicates, cross-cue leakage, and provenance | [alignment-workflow.md](../localization/alignment-workflow.md), [map_schema.md](../localization/alignment/map_schema.md) |
| Edits, Sync & Roundtrip | Guard hashes/identities, run 3-way diffs on concurrent edits; keep explicit source mappings. Verify data preservation via no-edit export and bounded test edits | [field-edits-qc.md](../qc-delivery/field-edits-qc.md), [output-organization-folds.md](../qc-delivery/output-organization-folds.md) |
| Performance | Isolate peak scenes/costly layers, change one mechanism with a hypothesis, compare visual parity and profile in the same environment; check seek/cache and playback | [render-performance.md](../qc-delivery/render-performance.md) |
| Assets, Multi-Episode & Delivery | Verify real dependencies, per-episode variants, active sources, and target player. Re-open the final package/mux/encode, verify hashes/tracks/fonts, and inspect edge segments | [full-scale-series-production.md](../qc-delivery/full-scale-series-production.md) |

## Designing Small, Decisive Tests

Formulate a few testable hypotheses when the root cause is unclear. Pick a test where two hypotheses yield different outcomes: swap font while locking scale to test glyph shape; render without glow to inspect stroke weight; listen across the full span to check false cutoffs; run a 3-way diff (base/current/proposed) to catch sync conflicts. Keep what is verified and expand only where uncertainty remains. Do not assume every issue needs numerical optimization or rendering, and never use text-similarity scores to decide semantic meaning.

After each trial, log a brief observation and decision with artifact/cue/frame references into `iteration_history` (and `falsified_hypotheses` if rejected)—no verbose chain-of-thought narration. If the evidence cannot adjudicate, switch data source or method instead of tweaking parameters in a loop. Tools execute and record checks; the model must still ask the right question and read real outputs.

## Handling Feedback & Closing Revision Loops

At the start of a review pass, define criteria in observable terms: which meanings/relations must hold, which visual components are locked, which defects are being fixed, and which check adjudicates them. Distinguish evidence-backed defects from equally valid stylistic alternatives. "Audit further" does not require inventing new edits; finding zero new defects is a valid result within the inspected scope. Never generalize one project's vocabulary, iteration cap, or severity scale into a universal rule.

For rejected builds, record concisely: **feedback → root cause to verify → what changed → what stayed locked → post-fix evidence**. A single circled defect may expose a systemic generator bug: scan the full output family, especially short/long text and phase boundaries. If the same bug returns after **at most 3 rounds** (default cap against token blowout), roll back to the latest accepted baseline, log the failed mechanism in `falsified_hypotheses`, and either switch to an alternative mechanism with a control or escalate to the user—never stack parameter patches that degrade working parts. "The old version was better except for two bugs" means fixing those two bugs on the old version; "rebuild from scratch" is a separate scope.

A full translation pass needs stable criteria for meaning, context/register, consistency, and reading pace (see [dialogue-localization.md](../localization/dialogue-localization.md)). An FX pass needs per-component/phase approval states and the 5 Perceptual Critic axes in [scene-contract.md](scene-contract.md) and [agent-motion-architecture.md](../typeset-motion/agent-motion-architecture.md). Once all requested criteria pass within verifiable scope and no confirmed defects remain, deliver—state concrete uncertainties instead of promising "perfection" or starting unrequested aesthetic loops.

## Harness Leverage Without Losing Rigor

Consult [harness-compatibility.md](harness-compatibility.md) to pick granted file/shell/image/audio/API tools. Shell excels at transforms, counts, and guards; vision at geometry, glyphs, and occlusion; audio at onsets and speakers; text reasoning at semantics and sources. I/O scripts in language workflows must never infer meaning via heuristics. Call external services/models only when authorized and necessary.

Harness handoffs must carry **sources, verified decisions, falsified hypotheses, unknowns, and next actions**—never just tool names or a `PASS` stamp. For multi-step tasks, keep a compact task state (`sources+roles+hash`, `scope`, `questions`, `decisions+evidence`, `falsified_hypotheses`, `candidate`, `checks`, `next_action`). Multi-layer signs/FX also use [scene-contract.md](scene-contract.md); text-only tasks do not need frame/track manifests.

## Acceptance Criteria by Request

Match the verification check to the claim: field diff for scope; semantic review for translation; source pixels for OCR; audio playback for timing/speakers; real render for visuals; renderer profiling for performance; re-opening the final artifact for delivery. Report separately what was read, executed, verified, and left unverified. For a localized fix, stop testing once the related risk is cleared; for full-scope requests, never extrapolate from one sample clip to claim full completion.

[workflow-evals.md](../evals/workflow-evals.md) provides cross-domain practice cases so improvements track real failure modes and coverage rather than overfitting to one showcase example.

## Reporting Discipline & VDC Tuple

- **Two-Layer Status + `UNKNOWN`**: separate execution status (`completed | failed`) from acceptance verdict (`PASS | WARN | FAIL | UNKNOWN`). Mark every unverified item `UNKNOWN` with its reason (and list it in `unverified[]`)—**never** coerce to `PASS` or `FAIL`.
- **VDC Tuple** for every quantitative check: `(property, expected, measured, delta, tolerance, provenance)`.
- **Execution Honesty**: quote tool errors **verbatim**; **never** write `Done (partially):` (state what completed and note gaps explicitly); **never** describe an unrun patch; tag unexplained failures `attribution: unresolved` instead of retrying blindly.
- **Bundle-Once Ask & One-Call Anti-Ceremony**: ask only when `(changes output) ∧ (cannot be inferred) ∧ (cannot be probed)`, bundled as **1 default recommendation + 1 alternative**. Skip redundant pre-probes/dry-runs/re-probes when tools validate I/O themselves; run `studio_check.py --probe` only on failure or missing tools.

---

## End-to-End Single-Episode Production Workflow

1. **Lock Sources & Output Contract**: Inventory video, audio, timecodes/keyframes, source ASS/SRT, hardsub/VobSub, fonts/attachments, and target player; log hashes, real fps/PTS, SAR/DAR, and color matrix/range. Select the exact language mode (Hardsub OCR · EN–VI Alignment · Direct JP Translation) and distinguish editable sources, renderable ASS, MKV softsubs, and hardsubbed video.
2. **Build Auditable Structure**: Populate `[Script Info]` (`PlayRes`/`LayoutRes`), `[V4+ Styles]`, and `[Events]`; retain `Comment` lines as source/notes and keep the 3 clocks separate (media PTS · cue `[Start, End)` · relative syllable/animation clock). See [ass-model.md](ass-model.md).
3. **Edit & Time from Evidence**: Lock meaning before line-breaking/CPS; time to real speech and scene cuts ([timing-practice.md](../qc-delivery/timing-practice.md)).
4. **Signs & Karaoke**: Inventory signs by scene, verify a 2× prototype over raw before scaling out; keep tracking data, generators/configs, and sources separate from generated output ([karaoke-design.md](../karaoke/karaoke-design.md)).
5. **4-Layer QC & Delivery**: Content (meaning/pronouns/Vietnamese diacritics) · Timing (onset/bleed/gap/drift) · Visuals (real fonts/fallbacks/matrix/layers/masks/edges) · Technical (parse/fonts/mux/sync). Re-open the final artifact (MKV/ZIP/video) to verify instead of trusting exit 0.

---

## Motion Direction & Original Design (Original Creation)

Apply when **designing from scratch** (OP/ED KFX, title cards, stylized signs); all thresholds below are defaults—always override them with actual footage and music.

- **Direction-Before-Keyframes**: Lock **3 Pillars** (*Emotional intent → Visual narrative → Motion craft*), **3 mood adjectives**, and **1 quadrant** in the 2×2 Tone Matrix (`Calm ↔ Kinetic` × `Soft ↔ Sharp`: *Calm+Soft* 0% overshoot · *Calm+Sharp* 0–3% · *Kinetic+Soft* 10–20% spring · *Kinetic+Sharp* beat-locked snap).
- **3-Tier Hierarchy & Restraint**: At most **1 Hero** per frame; **Support** settles `40–80ms` later; **Texture** stays low-contrast with subtle drift. When $N \ge 3$ elements exist, $\le 1/3$ move aggressively at once; hold static $\ge 0.3\text{s}$ after impact; never loop-animate text while it is being read; final pass rule: *"Refine, do not add."*
- **Macro Arc & Composition**: `Establish → Develop → Climax → Resolve`; prefer hard cuts, Cut on Action, or J/L overlaps (`4–12f` in, `12–24f` out) over overusing `\fad(300,300)`. Keep `5%` safe margins for UI text (exempt for scene-tracked signs).
- **Easing & Chromatic Restraint**: Decouple spatial path from temporal easing; favor an `80–90%` deceleration tail — Enter `cubic-bezier(0.16, 1, 0.3, 1)`, Exit `(0.7, 0, 0.84, 0)` at `~0.5×` enter duration, Move `(0.65, 0, 0.35, 1)`, max 2 primary easings per OP/ED; stagger `40–80ms` (reveal cap `600–800ms`). Palette: `1 primary + 1 accent + 2–3 hue-tinted neutrals`; dark scenes `L = 0.70–0.85, C = 0.12–0.18`.
