# QC & Scoped Field Edits

## Scope First, Edits Second

Read the current file, confirm targets by kind, timing, style, `Name`/`Actor`, and `Text`, and record the baseline hash before editing. Inspect the evidence source and relevant context. Reporting an error never grants permission to edit. A user editing in Aegisub may save a new baseline while the agent is analyzing—always re-read and re-hash before writing.

For `Effect`-only edits, modify only `Effect` on specified cues; keep `Text`, `Actor`, timing, `Style`, margins, `Layer`, line type, ordering, sections, newlines, and BOM intact. `Effect` must not contain ASCII commas—use semicolons, never CSV quoting. For `Text`-only edits, preserve functional tags and all other fields; verify tags explicitly when the user requires them untouched.

Never treat `Cue`/`Actor` as audio truth. Separate "confirmed error," "needs listening," and "translation choice"; notes must state the concrete issue and rationale rather than slapping on vague flags. Never turn an uncertainty into a fabricated line or character name.

## Full-Dialogue Actor Verification

Build the dialogue corpus by actual event role: a style containing `JPN` can still hold Vietnamese dialogue, and `Dialogue:` lines can be signs, shapes, or ED lyrics. Group layers of the same utterance so it is audited once, while retaining every member, kind, and ordinal. Use timing to locate audio segments; an `Actor`-only task never grants permission to retime or put retimes into a patch plan.

Maintain a ledger per cue/cluster: audio segment processed and offset, speaker determination, identification source, and status (`khớp / có vấn đề / còn bất định / chưa kiểm` — matched / issue / uncertain / unchecked). Default status is unchecked; existing labels, high confidence, transcripts, or mere presence of an audio file do not count as listened. Status totals must cover the exact corpus without counting each styling layer as a separate utterance. Unflagged cues must still be checked when the request is a full-episode audit.

Speaker IDs from diarization are per-run cluster labels that collide across batches or scenes—never map `spk:4` globally to one character for an entire film. Cross-check every scene against confirmed voice anchors and adjacent context; for short or overlapping lines, widen the audio window and attribute each span if distinguishable. Transcripts with character names and visuals are supporting evidence only, never substitutes for voice verification when audio is the primary source.

The handoff table lists confirmed errors and remaining uncertainties after audit, with enough evidence for the user to check exact segments. Never dump all unlistened cues as an "Actor error list" or offload hundreds of generic flags to the user and call the audit complete. If the runtime cannot process audio, state exactly what was not checked and hand off the corpus/lookup for an audio-capable tool; never certify speaker identity from text alone. See [harness-compatibility.md](../core/harness-compatibility.md).

## Guarded Patch Plans

`ass_tools.py patch` requires a baseline hash and a plan. It writes a new candidate file rather than overwriting the live file. Each edit specifies a 1-based physical line, `kind`, expected values (`expect`), and new field values (`set`). Use field names from `Format`; `Actor` aliases `Name`.

```json
{
  "baseline_sha256": "SHA256-of-current-file",
  "allowed_fields": ["Effect"],
  "edits": [{
    "line": 42,
    "kind": "Dialogue",
    "expect": {
      "Start": "0:00:12.34",
      "End": "0:00:15.00",
      "Style": "Default",
      "Name": "Ichika",
      "Text": "Câu hiện tại."
    },
    "set": {"Effect": "CẦN NGHE — lời gốc có hai cách hiểu; giữ bản hiện tại"}
  }]
}
```

```bash
python3 scripts/ass_tools.py inspect current.ass
python3 scripts/ass_tools.py patch current.ass plan.json --output candidate.ass
python3 scripts/ass_tools.py compare current.ass candidate.ass --allowed-fields Effect
```

Populate the hash and expected text from the real file, never from examples. If the hash or expected values mismatch, the helper stops: inspect the diff, reconcile the user's edits, and regenerate the plan—never bypass guards to push through. Overwrite an existing candidate only with deliberate `--force`.

## Diffing What Changed

For field edits, `compare` must prove only allowed fields changed and all non-event lines are byte-identical. For broader operations, pick the matching invariant: palette-only preserves geometry/alpha/non-RGB tags; style migration preserves rendered appearance; tracking preserves masks; reordering preserves all event payloads outside markers/layout; deployment preserves unrelated events/styles/fonts.

`ass_tools.py compare` does not certify equivalence across reorders or insertions; it intentionally flags structural changes whenever line count, format, or kind changes. Use identity-preserving multiset matching in a dedicated script, and render to verify stacking order.

Parsing, counts, and hashes prove structure. Visual edits require real renders of target events over video. Dialogue edits require source/meaning evidence—pixel equality never proves a translation is right.

## Installing the Approved Output

Once edits are authorized and the candidate is verified, re-read the baseline and write to the exact user-chosen target path; keep a recoverable backup for large changes. Report the exact count of modified cues/fields and any remaining uncertainties. Do not stop at a candidate file when the user asked to update the main file.

## Non-Destructive In-File QC Annotations

When the user wants errors flagged directly inside the file for review in Aegisub without altering dialogue:
- Use the exact field the user chose: `Actor`/`Name`, `Effect`, or `Comment`. "Do not edit dialogue" does not grant permission to insert events or alter styles/metadata.
- If adding `Comment:` lines is permitted, record the related cue's timing/identity and keep a manifest of inserted lines; follow project conventions if present. Standard `Comment:` lines do not display during playback, so corner-alignment tags do not guarantee an on-video overlay.
- If notes must appear on video, confirm that display requirement and produce a dedicated candidate—never turn QC notes into `Dialogue:` lines in a release file.
- Diff fields, kinds, ordering, sections, and bytes outside scope. Report added lines only when actually authorized; when reverting, identify inserted notes via the manifest rather than deleting every comment matching a tag pattern. See [multi-agent-qc.md](../core/multi-agent-qc.md).
