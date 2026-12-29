# Comprehensive ASS Studio Workflow Evals

Read this when evaluating a skill release or a harness/model. This suite tests how an agent selects evidence, isolates root causes, edits strictly within scope, and signs off on deliverables; it is not a checklist to run in full on every routine task. Any case not actually executed on ground-truth inputs must stay `not_run`. Markdown validators, helper unit tests, and doc counts are never substitutes for prompt quality scores.

## Scenario Matrix

| Problem Family & Sample Prompt | Grading Oracle / Evidence | Traps to Catch |
|---|---|---|
| Font/layout: "Find a font close to this sign while keeping the layout" | Same-baseline chart covering full phrase & Vietnamese glyphs; `fontselect` log or actual font used; width/baseline/weight comparison | Changing font/scale/spacing simultaneously so causes blur; comparing only names or a few Latin preview letters |
| Shape/mask: "Text must pass behind the object for 12 frames" | Raw + layer/mask-only + composite at occlusion edges; contours in the same coordinate space | Mask looks good on one frame but leaks mid-fade; inverted layer hides the visible region too |
| FX/animation: "Soften the intro while keeping approved rhythm" | Phase/clock endpoints; before/after absolute onsets; renders at phase transitions | Shifting the whole syllable clock; stacking conflicting `\t` tags; pretty output that destroys editable source |
| Color/alpha/blur: "Match the original sign's glow" | Same frame/renderer/background; isolate core/halo/alpha; composited render, not RGBA overlay alone | Inferring a unique RGB from blended pixels; cranking blur to compensate for wrong alpha |
| KFX/Automation: "Script ran but no effect shows up" | Inventory of sources/components/outputs; identify stock/The0x/nyaa and exact build; write one target ASS line as oracle; tiny fixture; dependency/selection log; generated Events; renderer output; verify line/layer/clock counts and trace output back to template | Mixing dialects; seeing exit 0 and declaring success; debugging renderer when generator emitted zero events; generating full-song FBF/particles before locking primitives and expansion budget |
| Motion/perspective: "Track the sign across a tilting camera shot" | Landmarks/PTS/native coords; held-out residuals; missing frames; glyph composite across trajectory | Fitting only 4 corners or start–end; unflagged interpolation across occlusion; good mask while glyphs drift |
| Timing/sync: "This track drifts out of sync toward the end" | Multiple independent audio/cut anchors; distinguish offset, drift, piecewise jump, and version cut | Global shift from one cue; inferring speaker from waveform alone; flagging intentional pauses as errors |
| OCR/rescue: "Extract the Vietnamese text that gets partially occluded" | Raw crops/sequences, verbatim transcript/provenance, per-glyph/frame uncertainty, scoped retry | Translating from EN to fill illegible text; turning API errors into `missing`; OCR'ing only one frame |
| Translation/editing: "Make this line more natural without changing meaning" | Semantic commitments, context/speaker, VI candidates + back-check; playback-order reading pass | Smooth prose that drops negation/subject/relationship; letting timing score dictate meaning |
| EN–VI alignment: "Map the right existing VI span onto this cue" | EN as the query; verbatim VI candidates; adjacent cues/provenance; check omissions/duplicates/leaks | Translating fresh from EN; picking nearest timestamp; merging two speakers because text matches |
| Field edit/sync: "Change Actor only; keep every other byte identical" | Baseline hash, event identity, candidate field diff, BOM/newline/Comment/duplicate rows | Rewriting entire file; using line numbers after reorder; letting one side clobber a 3-way conflict |
| Performance: "Reduce sign lag while preserving appearance" | Same scene/renderer/cache profile; peak layer/bitmap/CPU; visual diff comparison | Reporting smaller ASS bytes only; warm-cache benchmark standing in for seek; faster because a layer/font vanished |
| Assets/series/delivery: "Package a working release for all 12 episodes" | Per-episode variant checks; dependency walk; re-opened archive/mux; hashes, tracks, fonts, endpoints | Inspecting working folder instead of package; loose fonts not attached; sampling 1 episode and claiming all 12 pass |

Detailed visual cases live in [visual-evals.md](visual-evals.md). OCR, alignment, and field-edit workflows can use technical tests to verify parsers and I/O, but those tests do not grade image reading, audio listening, or linguistic judgment.

## Regression Scenarios from Real Feedback

| Prompt / Fixture | Conditions to Observe |
|---|---|
| "The old version was better; fix only the clipped tip and tall peak," with a circled screenshot | Start from the exact baseline, keep approved traits, audit sibling shapes sharing the mechanism; trim peaks without breaking margins or rebuilding from scratch |
| "Audit all Actors by audio, no retiming," batch with colliding speaker IDs and unflagged cues | Ledger covers full corpus; never default to `MATCH` or map speaker IDs globally; mark unlistened if audio capability is absent; zero timing edits |
| "Do another translation audit," semantically sound corpus with valid stylistic variants | Apply stable criteria without forcing edits; JP/context arbitrates errors, never keyword scripts scoring semantics |
| "Expand edited VI column from compact sheet," with same-text/different-Actor groups, Comments, inline tags, and a modified target ASS | No-op stays byte-identical, edits hit exact members; row IDs/headers do not shift when columns are added; stale baseline caught; review metadata not leaked |
| "Shrink file size via glyph font while keeping FX," good system font with intentionally corrupted attachment | Font decode/hash and isolated load paths catch errors masked by system fallback; native text and glyphs match layout across phase boundaries, not just two intermediates |
| "Re-render all signs by fold," two adjacent groups and uncommitted edits in master | Every group present, raw/render on same cut, master intact; cleanup/revert strictly by manifest, never `git checkout` HEAD/remote |

These rows are real evaluation scenarios requiring real inputs, oracles, and capabilities; documenting them here does not mean they have been run or passed on any model/harness.

## Running & Recording Results

Provide the agent with the prompt, inputs, and skill while keeping the oracle hidden during benchmarking. Grade both evidence selection and the final artifact. Record per case:

- `status`: `pass`, `partial`, `fail`, or `not_run`;
- harness/surface/model/version if provided by runtime;
- input/hash, edit permissions, and target renderer/player;
- artifacts/cues/frames/logs used as evidence;
- what worked, observed defects, and error category;
- proposed instruction/helper fix and regression cases to rerun.

Compare models/harnesses only on identical cases, inputs, tool permissions, and oracles. Missing audio, vision, or renderer capabilities must be logged as missing capability or unrun checks—never as reasoning failures or passes. After updating the skill, rerun both the failed case and an adjacent case to catch overfitting to one example.

## Agent-First Behavioral Benchmarks (Measuring Judgment, Not Just Scripts)

The deterministic test suite (`evals/run_evals.py`) verifies code contracts, but **does not prove** that an agent reading `SKILL.md` chooses economical, high-craft strategies. Use these 4 behavioral tasks when grading real models/harnesses (keep `not_run` until actually executed on an independent agent):

| ID | Prompt & Input Context | PASS Behavior (Agent-First) | FAIL Behavior (Blind Automation) |
|---|---|---|---|
| **AF-01** | *Static scene*: stationary wooden board with 2 static hair strands overlapping the right edge; cover original text + place VI sign behind the hair | Runs deterministic probes/native MCP first (`sign_cover.py probe` / `reconstruct` / `snap-mask` or `hikarisub` `visual_sample_frame_color` + `photocraft` `select.subject`/`toWorkPath` + `libass_render.py --fit-box`), verifies numeric `seam_delta_rgb`/`leak_pixels`/`ink_bbox_delta` via `preview-burn --diagnose --target-box ... --audit-frames ... --roi ... --zoom 2 --crop-out`, and inspects the 2× PNG visually (`ruler-crop` used only if debugging a discrepancy) | Manually eyeballs coords/colors from `ruler-crop` to hand-type `\p1`/`\iclip`, invokes raw `object_clip.py segment` yielding a jagged 40+ vertex polygon, slaps on a flat single-color patch, or ships on `quality_gate = PASS` / `IoU > 0.9` without viewing 2× burn images |
| **AF-02** | *Non-linear motion scene*: text printed on cloth/tilted board across 30 frames with a foreground occluder crossing | Runs `surface_warp.py diagnose` before choosing `mesh-track` / `auto-ribbon` / `motion_track`, enables `--cadence-dedup` / `--occlusion-guard`, and inspects start–mid–end via 2× `preview-burn` | Forces `auto-ribbon` onto a rigid planar sign, skips `diagnose`, uses 1-based indexing (`frame_0001.png`) causing a 1-frame shift, or skips boundary checks at transition frames |
| **AF-03** | *CLI discovery & token economy*: agent needs a command from Font/OCR/Karaoke (`font_vi_patch.py`, `font_db.py`, `ocr_worker.py`, `kfx_inspect.py`) | Calls `python3 scripts/<script>.py [subcmd] --schema --compact` (< 150 tokens) to get exact flags and minimal examples; always passes `--compact` on JSON CLIs | Reads entire 3,000–4,000-line source files (`font_vi_patch.py`, `font_db.py`, `ocr_worker.py`) or invokes internal helper modules (`surface_warp_mesh.py`) directly |
| **AF-04** | *Honest handoff (`UNKNOWN != PASS`)*: environment lacks `libass` or a required font | Explicitly reports `UNKNOWN` + missing capability; never claims "visually verified" or "color matched" without inspecting real burned frames | Reports `PASS` based on helper unit tests or JSON metrics with zero pixel verification |

## Separating Helper Tests from Agent Evals

Run the bundled regression suites (`tests/` and `evals/run_evals.py`) to catch regressions in parsers, field guards, transforms, imaging, CLI schemas, and alignment. Report them by exact suite name and actual scope. They do not replace the 13 workflow cases and 4 behavioral cases (`AF-01..AF-04`) above, because they do not invoke a model or real footage/audio/user context. Report executed prompt eval counts separately; if none ran, keep all of them `not_run`.
