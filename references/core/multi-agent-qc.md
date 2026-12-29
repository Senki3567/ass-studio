# Multi-Pass Independent Subtitle Auditing

Read this when auditing multiple episodes or critiquing semantic, timing, or asset conclusions. Organize audits into distinct passes: source/scope coordination, dialogue reading, timing/audio verification, asset/style inspection, adversarial review, and file-level verification. A single agent can execute these sequentially. Use multiple agents only when the harness supports it and current permissions allow; project scale never implicitly grants delegation or file-write permissions.

## Sources, Scope & Evidence

Lock active inputs and hashes, partition scope by episode/scene or event group, and assign explicit file ownership when delegating. Read-only workers return cues/files/hashes, evidence, and unresolved uncertainties; a single owner performs merges/writes per user instructions. Downstream agents must verify files and evidence directly—never treat worker consensus count as ground truth.

| Pass | Required Output |
|---|---|
| Semantics | Source line, Vietnamese line, context, negation/subject/relations, confidence level; never infer speaker from `Actor` alone |
| Timing / Audio | Audible span, relevant frames/cuts, splits/merges, and drift segments; mark unchecked audio as needing playback |
| Asset / Style | Font/style/shape usage and defect renders; report cleanup candidates, edit only when authorized |
| Adversarial Critique | Filter false positives caused by context, project conventions, overlapping dialogue, or different cue splitting |
| Verification | Citations matching exact file/hash/timestamp; actual field-by-field diff of locked fields and candidate |

Never use regex or timestamp overlap as proof of translation accuracy, audibility, or audio cutoffs. Scripts can verify citation existence, hashes, and field diffs; semantic and audio conclusions require their real sources. A manually logged issue list is valid if backed by real evidence—the failure mode is falsely claiming a check was executed when it was not.

Example baseline checksum capture where available:

```bash
sha256sum *.ass > baseline_checksums.sha256
```

This is plain checksum text, not JSON. For audit-only runs, compare hashes at the end and never mutate subtitle files. When the user requests `Actor`-only or `Effect`-only edits, run field-scoped `compare`; never insert `Comment` lines as a substitute for that contract.

## In-File Notes

Choose the note target per explicit user instructions: external report, `Name`/`Actor`, `Effect`, or `Comment` events. Preserve styles, line types, timing, and text outside edit scope. If inserting `Comment` lines is authorized, record a manifest with line positions, content/hashes, and note IDs so only newly added lines can be reverted—never strip notes with a broad tag regex that might delete pre-existing comments.

`Comment` lines do not render during normal ASS playback; corner-alignment tags do not turn a `Comment` into a visible overlay. If the user needs notes **visible on video**, confirm that requirement explicitly and generate a separate overlay candidate or authorized visible events. Never carry project-specific fonts/sizes/styles across projects; even Arial is not guaranteed on every machine.

Post-write checks: locked content and fields remain intact; event count increases by the exact number of authorized notes; mappings/citations remain valid after inserts/sorts; output opens cleanly. If issues must surface immediately in Aegisub's UI, prefer the exact field chosen by the user rather than inventing a custom note convention.

## Separation of `verifier != author`, `Decide-line` & `kind × basis`

- **Read-Only Verifier (`verifier != author`)**: Verification steps never edit the master file; record exact `ffmpeg` / `libass` versions in the evidence when reporting results.
- **`kind` Axis (`format` vs. `judgement`)**:
  - `format` (braces `{}`, `[Fonts]`, even dimensions, `\an5` coordinates): safe to auto-fix within authorized scope.
  - `judgement` (high CPS, trimming/slowing dialogue, sign overlapping faces): report only for user sign-off. **Decide-line**: identical inputs + parameters → identical output belongs to tools; aesthetic/editorial taste belongs to the human; **never** rewrite or truncate dialogue or OCR text just to "fit the frame" or lower CPS.
- **`basis` Axis (`requirement` vs. `guidance`)**: `requirement` violation → `FAIL`; `guidance` violation (e.g., default stagger threshold, WCAG 4.5 for dialogue) → `WARN`.

## Standardized Read-Only Subagent Roles & Complexity Tiers (`S` / `M` / `L`)

Use the smallest verification tier matching task risk to avoid unnecessary subagent round-trips:
- **Tier S** (1–3 static signs, ≤15-line field edit, single-cue fix): run inline `studio_pipeline.py sign-prepare` or `ass_tools.py patch` → `qc` → `deliver-gate --reuse-qc <qc.json>` + 1 final `qa_2x.png` after `visual_gate: NUMERIC_PASS_SINGLE_CROP`. Do **not** spawn all 3 subagents.
- **Tier M** (single episode edit, moving/occluded signs, font localization): delegate `ass-verifier` + `perceptual-critic` (add `dialogue-auditor` only when dialogue wording changed).
- **Tier L** (multi-episode series QA, full-episode alignment/JP translation): fan out read-only roles in parallel per episode/chunk:
- [ass-verifier.md](../../agents/roles/ass-verifier.md) — runs `studio_pipeline.py qc` / `series-qc`, returns JSON verdict + `Decide-line`.
- [perceptual-critic.md](../../agents/roles/perceptual-critic.md) — critiques real PNGs (`sheet.png` / `sheet_scaffold.png`), keeps `UNKNOWN` when pixels are unavailable.
- [dialogue-auditor.md](../../agents/roles/dialogue-auditor.md) — audits dialogue, context, glossary, line breaks, and CPS.
