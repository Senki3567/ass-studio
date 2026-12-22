# Map Schema v4 & ASS Export

Read this document when writing alignment decisions or troubleshooting `compile-map` / `export` errors.

## Short Decisions per EN Cue

Write one JSON object per line in a `.jsonl` file, ordered by EN cue ID. `parts` uses `[vi_id]` for a full cue or `[vi_id,start,end]` for a slice of a cue. `start,end` are Unicode character offsets `[start,end)` into `source_text`. `text` is the Vietnamese dialogue to export.

```json
{"en":0,"parts":[[0]],"text":"Hẹn gặp lại.","reviewed":true}
{"en":1,"parts":[],"text":"","reviewed":true}
```

Set `reviewed: true` only after verifying meaning, essential coverage, absence of extra content, and speaker accuracy. For lines with no dedicated VI source, inspect the candidate window and related EN cues first. `compile-map` merely expands this confirmation into schema v4 flags; it does not evaluate semantics itself. Provide exactly one decision per EN ID. Source parts must stay in order and must not reuse the same VI characters across different EN cues. Only when needed, add `"repetitions":[[0,2]]` to declare that source part 0 is intentionally repeated twice, or `"note":"..."` to record the alignment rationale.

## Script-Generated Schema v4

```json
{
  "schema_version": 4,
  "complete": true,
  "source": {"en_file": "/abs/en.ass", "vi_file": "/abs/vi.srt"},
  "mappings": {
    "0": {
      "source_parts": [{"vi_id": 0}],
      "vi_text": "Hẹn gặp lại.",
      "semantic_review": {
        "meaning_matches": true,
        "coverage_complete": true,
        "no_extra_content": true,
        "speaker_matches": true
      }
    },
    "1": {
      "source_parts": [],
      "vi_text": "",
      "missing_review": {
        "candidate_window_checked": true,
        "concurrent_and_neighboring_en_checked": true
      }
    }
  }
}
```

Set review flags to `true` only after an actual comparison. `coverage_complete` checks essential meaning in context, not word-for-word identity. An entry with no assigned VI text requires empty `source_parts` and `vi_text`, plus both `missing_review` flags set to `true`. `repetitions` records provenance when intentionally repeating a selected VI phrase in the output, formatted as `[{"source_part_index": 0, "times": 2}]`.

The script computes `Effect` automatically: `merge` when one EN cue draws from multiple VI cues; `split` when distinct slices of one VI cue are assigned to multiple EN cues; `split+merge` when both occur; `missing` when the EN cue has no assigned VI text; empty when a single VI cue supplies the EN cue. `missing` does not prove the VI source lacks that meaning—check neighboring EN mappings before concluding.

`--offset` in `sanitize-sync` accepts `auto`, `none`, or a number of seconds. If `auto` is rejected or drifts relative to semantically verified anchors, rerun with an explicit offset or `none`. Use the same `--styles` selection in both `sanitize-sync` and `export`. Optional `--dialogue-out` exports dialogue-only lines. `convert-map` creates a draft only and does not certify semantic equivalence.
