# ASS-Native Hardsub OCR

## 0. Scope-Based Strategy Matrix (Agent-First)

| Task Scope | Recommended Strategy | Mandatory Acceptance Check |
|---|---|---|
| **1–5 isolated cues/signs or a few `[UNCERTAIN]` frames** | Extract only the target frames (`video_frames.py`, optional ROI crop via `ruler-crop` for visual inspection only) and let the Agent read verbatim text directly from real pixels — do **not** spin up a heavy batch manifest | Verify every character against the raw crop; keep verbatim wording, never infer from EN |
| **Full episode / multi-episode long hardsub** | Run `scripts/ocr_worker.py` (`preflight` → `batch-extract` → Gemini OCR/rescue → checkpoint resume) for repetitive hundreds of cues; Agent handles semantic PR and reviews `[UNCERTAIN]` cues in `review_report.json` | Check coverage/provenance + inspect `[UNCERTAIN]` on real frames + `ass_tools.py compare` |

## 1. Invariants

- This workflow handles **ASS only**. Legacy SRT parsing/export may remain in the script for backward compatibility, but it is **outside this SOP** and must not be extended.
- The source ASS is immutable. Output is always a new file ending in `_vi.ass`; never overwrite the source.
- Preserve timing, styles, out-of-scope ASS fields, and leading override tags. Keep the EN source as an inline comment `{en_ref}`; never let EN render visibly on video.
- Scripts perform mechanical I/O only: ASS parsing, `ffprobe`/`ffmpeg`, crop/scale, contact sheets, manifests, schema validation, checkpoints, provenance, and export.
- **No linguistic inference in scripts**: no regex punctuation/spelling fixes, no similarity scoring, no auto-merge/copy/missing, no keyword heuristics, no automated line-break decisions.
- The Gemini worker performs image OCR only. It does not translate, explain, or insert `\N`.
- **No re-translation at any step**: Vietnamese text visibly burned into the hardsub (via OCR/rescue) is the sole wording source. EN is only a reference anchor to map Vietnamese spans onto EN cues; never use EN to author Vietnamese lines.
- The agent may adjust sentence boundaries during split/merge: move OCR'd Vietnamese spans to their matching EN cues, add punctuation or `\N` as needed, while preserving the fansub's exact wording, pronouns, meaning, and order. Fix only evidenced OCR/typo errors; never paraphrase, swap synonyms, drop meaning, or inject ideas from EN. If Vietnamese text is absent, use rescue or a missing state rather than guessing from EN.
- Never select `DIRECT` merely because cue numbers match or timestamps are close. Compare the core meaning of each EN–VI pair within neighboring context; EN and VI may be independent translations from Japanese, so accept natural non-literal phrasing when meaning and utterance function align.
- Distinguish phrasing variance from semantic mismatch: flag suspicion only on clear contradiction, flipped negation/agent/object, a missing key clause, or an unrelated VI line. When suspicious, search neighboring OCR'd VI cues first; move only text backed by OCR/rescue evidence. Never rewrite VI from EN.
- If context review still cannot distinguish free translation from a semantic/cue mismatch, assign `NEED_SEMANTIC_REVIEW`. Keep the existing VI visible and record that label in `Effect`; do not turn it into `MISSING` or rewrite it to match EN. It is a human-review flag, not an OCR-rescue flag.
- Standard semantic PR is text-only. The agent inspects images only when `review_report.json` exists after Gemini rescue and cues remain `[UNCERTAIN]`.

## 2. OCR Configuration in the Integrated Skill

The integrated worker reads API keys from `~/.config/ass-studio/ocr_api_keys` (mode `600`; backward-compatible fallback `~/.config/hardsub-ocr/api_keys`), `HARDSUB_GEMINI_API_KEYS_FILE`, `HARDSUB_GEMINI_API_KEYS`, or `GEMINI_API_KEY`. The skill repo/ZIP contains no credentials; existing local OCR config on the host machine can be kept. Never print keys in logs or outputs.

Set `HARDSUB_GEMINI_OCR_MODELS` and `HARDSUB_GEMINI_RESCUE_MODELS` to models enabled on the active project. `ocr-doctor` checks both allowlists before a run; primary OCR invokes rescue only if `[UNCERTAIN]` cues actually occur. Historical model names/quotas are not stable defaults. Checkpoints and key/model pools support resume; do not treat multiple keys in the same project as separate quota pools or rotate keys to bypass limits.

Reference docs:
- Models API: https://ai.google.dev/api/models
- GenerateContent: https://ai.google.dev/api/generate-content
- Structured output: https://ai.google.dev/gemini-api/docs/structured-output
- Rate limits: https://ai.google.dev/gemini-api/docs/rate-limits

## 3. Exit Codes

| Code | Status |
|---:|---|
| `0` | Success |
| `64` | Input, config, or technical precondition failure |
| `65` | Frame capture / JPEG / I/O failure |
| `66` | JSON / schema / coverage failure |
| `75` | All available key/model pairs returned HTTP 429 for the current batch; resumable |
| `76` | Stale source/artifact or provenance mismatch |
| `77` | Gemini rescue still has `[UNCERTAIN]` cues; agent review required via `review_report.json` |

Never convert a technical failure into `MISSING`.

## 4. Preflight & Doctor

### 4.1 Exact Pairing

```bash
python3 scripts/ocr_worker.py \
  preflight --video-dir "/path/videos" --sub-dir "/path/subs"
```

Pairing requires an **exact basename match** between video and `.ass`. Never fuzzy-glob to guess episodes.

Preflight lists exact pairs plus style counts to verify scope; use styles specified by the user or confirmed via event roles, and ask only if ambiguity would affect output. Stop before extraction if any video lacks an ASS, any ASS lacks a video, or a requested episode is missing.

If video and ASS filenames differ, pair them only after confirming exact per-episode paths. Create video symlinks in a staging video directory under `/tmp` and copy the ASS files into a separate staging ASS directory using the same chosen episode basename, then rerun preflight on staging. Never copy multi-GB videos, never fuzzy-match, and never rename/move original source files. Record the staging → original mapping and keep staging until export/rescue finishes, as the manifest checks source identity against staging paths.

### 4.2 Technical & Gemini Doctor

```bash
python3 scripts/ocr_worker.py \
  ocr-doctor --video "/exact/episode.mkv" --sub "/exact/episode.ass" --styles "Default"
```

Doctor checks:
- `ffmpeg`, `ffprobe`, Pillow;
- video stream, duration, and dimensions;
- ASS validity and selected styles;
- malformed timestamps / empty cues;
- local key file or environment variables;
- model listing and `generateContent` support for both allowlists.

## 5. Primary Extraction

Once styles, episodes, and output targets are confirmed from the request and preflight (do not re-ask if already specified):

```bash
python3 scripts/ocr_worker.py \
  batch-extract \
  --video-dir "/path/videos" \
  --sub-dir "/path/subs" \
  --styles "Default" \
  --out-base /tmp/sub_ocr
```

Defaults:
- bottom 24% crop; tile width scaled to 560 px with Lanczos;
- safe interval clamped against previous/next cues and video duration;
- frame sampled at 50% of the safe interval;
- 3-column contact sheets, max 20 cues per sheet;
- atomic JPEG capture verified with Pillow, one decoder retry;
- prefill `[EMPTY]` only when a crop is nearly uniform; **never** treat a dark image as empty.

Each `ep.../batch_manifest.json` stores `run_id`, source identity, video metadata, crop/style config, cue timestamps, batch label map, capture status, and prefilled labels.

If a run with identical source/config already exists, preserve it for resume. To start fresh:

```bash
... batch-extract ... --replace-run
```

Never delete artifacts silently.

## 6. Gemini OCR Worker

```bash
python3 scripts/ocr_worker.py \
  ocr-vlm /tmp/sub_ocr/epXX/batches /tmp/sub_ocr/epXX/ocr_raw.json
```

Gemini receives inline JPEGs and structured JSON. The response schema sends only API-supported `type`/`properties`/`required` fields (never `additionalProperties`); the worker validates exact manifest key equality locally. Each batch must return strictly the keys in the manifest. Valid values:

- flat plain text;
- `[EMPTY]`;
- `[UNCERTAIN]`.

Never return an empty string: use `[EMPTY]` for blank tiles and `[UNCERTAIN]` for illegible tiles. No `\N`, no translation, no prose.

Worker behavior:
- retries response/schema/timeout errors on the exact batch;
- checkpoints per batch;
- primary OCR validates the rescue allowlist and invokes rescue only when `[UNCERTAIN]` actually appears; initial `ocr-doctor` still checks both allowlists;
- HTTP 429 temporarily benches that key/model pair, trying the next key then next model; HTTP 503 switches to the next fallback model if available; other transient errors retry per batch before rotating;
- exits `75` only when every available key/model pair for that batch ended in 429; exhausting fallback models on 503 is a transient failure (`64`), not quota exhaustion;
- resume skips already-checkpointed batches.

### 6.1 Automatic Uncertain Rescue

When primary OCR returns `[UNCERTAIN]`, the script extracts three raw frames at 35% / 50% / 65% of the safe interval and submits them to `HARDSUB_GEMINI_RESCUE_MODELS`.

Never threshold, sharpen, contrast-stretch, or alter pixels to guess text.

If rescue remains `[UNCERTAIN]`:
- writes `review_report.json` with exact image paths;
- writes OCR artifacts and provenance;
- exits `77`;
- only at this point may the agent visually inspect the images listed in `review_report.json`.

## 7. Text-Only Semantic PR

```bash
python3 scripts/ocr_worker.py \
  prepare-pr episode.ass ocr_raw.json pr_tasks.json --styles "Default"
```

`pr_tasks.json` holds a shared contract and compact per-cue payloads:

```json
{
  "id": "42",
  "en": "English reference",
  "ocr": "Văn bản OCR",
  "source_state": "OCR"
}
```

To read all cues without repeating JSON/contract boilerplate in context, use the read-only view:

```bash
python3 scripts/ocr_worker.py \
  pr-view pr_tasks.json
```

`pr-view` prints one line per cue as `id<TAB>EN<TAB>VI OCR`, showing `source_state` only when it differs from `OCR`. Re-read tricky ranges with `--start ID --count N`. The agent must semantically review the **entire** view in order, including lines that look matched—never rubber-stamp or skip cues because the format is compact. For each cue, verify whether core meaning and utterance function align, checking neighbors whenever drift appears; note only suspicious cues with brief reasons. `DIRECT` confirms the existing OCR text fits the cue after this review—it does not mean the VI was re-translated or matches EN word-for-word. `pr_tasks.json` and its provenance remain the source of truth for producing `pr_done.json`.

Standard semantic PR does not require opening contact sheets; technical diagnostics come from the worker. The orchestrating agent may inspect diagnostics and fix scoped technical errors, without probing or printing keys. The agent decides:
- `DIRECT`
- `MERGE_N1`
- `COPY_M`
- `MISSING_ROLLOVER`
- `DUP_CASCADE`
- `MISSING`
- `NEED_SEQ_PROBE`
- `NEED_SEMANTIC_REVIEW`
- minimal copyedits and `\N` line breaks.

Use the OCR/rescue Vietnamese text itself as the sole wording source. EN only helps place boundaries when a sentence splits, merges, or shifts across cues. Moving OCR'd spans across cues, adjusting punctuation/`\N`, and fixing evidenced OCR/typo errors are allowed; re-translating, smoothing prose, changing pronouns/synonyms, adding meaning from EN, or filling gaps from EN are forbidden. Preserve Vietnamese span order and use the proper method token to record splits, merges, or gaps.

Before marking `MISSING`, inspect adjacent EN cues and adjacent OCR'd VI spans for rollover, multi-cue drift, or a single VI sentence spanning multiple EN cues. If mapping remains uncertain, request the appropriate rescue (`NEED_SEQ_PROBE` or `MISSING` to trigger probing) rather than assuming the video has no subtitle. Keep `MISSING` only after rescue finds no Vietnamese text.

Before `merge-pr`, trace every `vi` string back to `ocr`/rescue text and neighboring VI cues: every meaningful Vietnamese phrase in `vi` must trace to OCR/rescue evidence (excluding clear OCR typo fixes). If anything cannot be traced, fix the PR decision or send the cue to rescue—do not export ASS. Double-check `DIRECT` cues for residual contradictions or cue drift; do not demand literal EN matching since both may translate Japanese independently. `report.json` `matched`/`coverage_pct` measures cue coverage only, not semantic accuracy. Do not import ad-hoc language rules from past episodes.

`pr_done.json` must carry exact run provenance:

```json
{
  "run_id": "<run_id from pr_tasks.json>",
  "decisions": {
    "1": {"vi": "...", "method": "DIRECT"},
    "2": {"vi": "", "method": "MISSING"}
  }
}
```

Merge decisions:

```bash
python3 scripts/ocr_worker.py \
  merge-pr pr_tasks_locked.json pr_done.json pr_merged.json
```

`run_id`, source identity, and coverage must match; stale PR files are rejected.

## 8. Export ASS

```bash
python3 scripts/ocr_worker.py \
  export episode.ass pr_merged.json episode_vi.ass \
  --styles "Default" \
  --report /tmp/sub_ocr/epXX/report.json
```

Output must end in `_vi.ass`; source is never overwritten.

`Effect` reflects the agent-selected method. `{en_ref}` is placed before the VI text as an ASS inline comment. Lines outside the target styles remain untouched from the source.

## 9. Targeted Rescue After PR

`batch-rescue` runs only after PR/report, bound to the exact source identities in the primary manifest and report provenance. It **never** globs for approximate videos or ASS files.

```bash
python3 scripts/ocr_worker.py \
  batch-rescue --out-base /tmp/sub_ocr
```

Default report-method routing:
- `MISSING` → Top 50% probe;
- `MISSING_ROLLOVER` and `DUP_CASCADE` do not auto-rescue; rerun only if the agent/harness explicitly passes `--top-ids` or `--full-ids`;
- `NEED_SEQ_PROBE` → Bottom 25% + 75% probes.

Explicit rescue IDs may be requested by the agent/harness:

```bash
... batch-rescue --out-base /tmp/sub_ocr --top-ids 12,18 --full-ids 44 --seq-ids 51 --replace-rescue
```

Rescue generates a separate v2 manifest and 3-column contact sheets while preserving existing artifacts. It never mutates the ASS/output directly.

Run Gemini OCR on rescue sheets:

```bash
python3 scripts/ocr_worker.py \
  ocr-vlm /tmp/sub_ocr/rescue/batches /tmp/sub_ocr/rescue/rescue_raw.json
```

Prepare text-only rescue PR tasks:

```bash
python3 scripts/ocr_worker.py \
  prepare-rescue-pr /tmp/sub_ocr/rescue/rescue_raw.json /tmp/sub_ocr/rescue/rescue_tasks.json
```

The agent decides final rescue text and line breaks, especially for `SEQ_SPLIT`; the script never joins two halves semantically.

`rescue_done.json`:

```json
{
  "run_id": "<rescue run_id>",
  "decisions": {
    "01:51": {"vi": "vế đầu\\Nvế sau", "method": "SEQ_SPLIT"}
  }
}
```

Apply explicitly:

```bash
python3 scripts/ocr_worker.py \
  batch-rescue-apply /tmp/sub_ocr/rescue/rescue_done.json --out-base /tmp/sub_ocr
```

`batch-rescue-apply` updates only the PR artifact and `_vi.ass` identified by report provenance; it never modifies the source ASS.

After `batch-rescue-apply`, `pr_merged.json` already contains rescue updates. Never rerun `merge-pr` afterward because it rebuilds `pr_merged.json` from `pr_tasks_locked.json` and `pr_done.json`, wiping all post-merge rescue edits. If a re-merge is needed, reapply saved rescue decisions before exporting.

## 10. Method Contract

| Method | Effect | Visible VI |
|---|---|---|
| `DIRECT` | empty | VI |
| `MERGE_N1` | `MERGE_N1` | agent-merged VI |
| `MERGED_INTO` | `MERGED_INTO` | empty |
| `COPY_M` | `COPY_M` | shared VI decided by agent |
| `DUP_CASCADE` | `DUP_CASCADE` | empty |
| `MISSING_ROLLOVER` | `MISSING_ROLLOVER` | empty |
| `RESCUE_CAND` | `RESCUE_CAND` | VI |
| `TOP_RESCUE` | `TOP_RESCUE` | VI |
| `RESCUE` | `RESCUE` | VI |
| `SEQ_SPLIT` | `SEQ_SPLIT` | VI, may contain one agent-placed `\N` |
| `NEED_SEQ_PROBE` | `NEED_SEQ_PROBE` | intermediate state prior to rescue |
| `NEED_SEMANTIC_REVIEW` | `NEED_SEMANTIC_REVIEW` | existing VI stays visible; needs semantic/alignment review |
| `MISSING` | `MISSING` | empty |

## 11. Agent Handoff Rules

- Process a full episode/run by default; do not split arbitrarily on fixed token quotas.
- Chunk PR text into windows only when the harness actually hits a context limit.
- Do not open standard OCR contact sheets in the agent.
- Never probe or print API keys. The worker handles retries/checkpoints; the orchestrating agent may inspect schema/`ffmpeg` diagnostics and fix integration issues with evidence, never converting technical failures into missing lines.
- The agent inspects images from `review_report.json` only when Gemini rescue leaves cues unresolved.
- Never turn missing OCR runs or technical failures into `MISSING`.

## 12. Preserving Source Text, Isolating Errors Before Rescue & Reusing Lyrics

- **Separate OCR, alignment, and translation**: Keep three layers distinct (frame/PTS evidence · verbatim OCR · distribution across ASS cues). EN helps place cue boundaries when needed, **never** replacing the hardsub as the Vietnamese wording source; rewriting or polishing prose from EN is prohibited in OCR-only workflows. Content gates must compare final output against **the Vietnamese text in the frames**, not just EN or coverage stats.
- **Pick the right source and frame**: Verify hardsub video and ASS by episode number, scene, and offset (never fuzzy-match basenames across release groups); use symlink staging instead of copying large videos; avoid expiring portal paths (`/run/user/.../doc/...`). Sample frames where text is crisp, avoiding intros/outros/cuts and cropped top subtitles; if a single cue contains sequential or simultaneous lines, capture a sequence probe instead of one midpoint frame.
- **Isolate root cause before rescuing**: Check the pipeline in order (right video/offset → crisp frame → crop/tile captures both lines and diacritics → request/parse succeeded → only then evaluate OCR recognition). Never treat service/parse failures as `[EMPTY]`; never fill lines from EN/audio and claim OCR read them. Rescue only suspicious regions using existing checkpoints/caches; never leak keys/tokens/credentials in logs or examples.
- **Acceptance & lyric reuse**: Coverage (`non-empty cues / total cues`) does not equal OCR accuracy—report blank, uncertain, rescue, and semantic-review counts separately; check negation, proper names, look-alike words, Vietnamese diacritics, truncated lines, duplicates, and speaker swaps. For recurring lyrics (OP/ED), reuse across episodes only after verifying that visuals and lyrics truly match (never infer from style names alone, as special episodes may change line count or lyrics), and still verify timing/offset per episode.
