# Editable Sources & Operational State for Prompt-Driven Continuation

Read this when building multi-layer signs/FX, using generators/compilers, or continuing across multiple turns and harnesses. A prompt like "shift slightly left, keep timing and mask" must map to the exact source object, position parameters, locked components, and output mapping. Do not build a custom natural-language parser; the agent reads the request, plans a scoped edit per [agent-motion-architecture.md](../typeset-motion/agent-motion-architecture.md), and runs verifiable tools.

## Canonical Operational State (`ass-studio.scene.v2`)

Keep `scene.json` in the project working directory (backward-compatible with `v1`, extended with a declarative motion graph and multi-round trajectory memory). Populate only the fields needed, but preserve the following structure whenever multiple layers, tracks, or refinement rounds are active:

```json
{
  "schema": "ass-studio.scene.v2",
  "object_id": "hallway-sign-01",
  "source": {
    "ass": "source.ass",
    "sha256": "<actual hash>",
    "video": "raw.mkv",
    "video_identity": "<actual hash or size+mtime pending hash>"
  },
  "frame_space": {
    "native_size": [1920, 1080],
    "play_res": [1920, 1080],
    "reference_frame_0based": 100,
    "ass_time_equals_pts_ms_plus": 0,
    "cadence": "2s-hold-or-1s-camera"
  },
  "timeline_phases": [
    {"id": "entry", "frames": [90, 100], "pts_ms": [3754, 4171], "status": "accepted"},
    {"id": "steady", "frames": [100, 148], "pts_ms": [4171, 6173], "status": "accepted"},
    {"id": "exit", "frames": [148, 160], "pts_ms": [6173, 6673], "status": "candidate"}
  ],
  "editable": {
    "file": "<project_generator_or_motion_spec.json>",
    "config": "design.json",
    "track": "track.json",
    "probe": "probe.json"
  },
  "components": [
    {"id": "mask", "role": "cover-original", "layer": 0, "source_key": "mask-01", "status": "accepted"},
    {"id": "glow", "role": "underlay", "layer": 1, "source_key": "glow-01", "status": "candidate"},
    {"id": "fill", "role": "translated-text", "layer": 2, "source_key": "text-01", "status": "accepted"}
  ],
  "motion_graph": {
    "clocks": {
      "timeline": "video_pts_ms",
      "content": "immutable_lyric_onsets"
    },
    "surface_track": "track.json",
    "curves": [
      {
        "component": "glow",
        "property": "alpha",
        "keyframes": [
          {"time_ms": 3754, "value": 255},
          {"time_ms": 4171, "value": 96, "easing": {"type": "power", "gamma": 0.65}}
        ]
      }
    ],
    "compilation_mode": "hybrid_multi_segment"
  },
  "locked": ["lyric-absolute-onsets", "mask-contour", "surface-track-v1"],
  "last_request": "Reduce glow opacity during steady hold without altering entry cadence",
  "candidate": "candidate.ass",
  "checks": {
    "field_scope": "accepted",
    "numerical_track": "accepted",
    "spatial_alignment": "accepted",
    "temporal_easing": "accepted",
    "mask_occlusion": "accepted",
    "photometric_blend": "candidate",
    "vietnamese_typography": "accepted"
  },
  "iteration_history": [
    {
      "round": 1,
      "hypothesis_tested": "Lower glow alpha from &H40& to &H60& on layer 1",
      "parameter_diff": {"glow.alpha_steady": "64 -> 96"},
      "evidence_inspected": ["work/evidence/sheet.png", "frames 95, 100, 124, 154"],
      "critic_verdict": "Core text is clearer; exit fade at frame 154 still slightly bright",
      "dominant_discrepancy": "Exit phase glow alpha needs faster decay"
    }
  ],
  "falsified_hypotheses": [
    {
      "hypothesis": "Single \\frx12\\fry-8 tag on full line without per-corner projection",
      "reason": "Right edge drifts 5.4px upward at frame 138; rejected in favor of planar track fit"
    }
  ]
}
```

Replace all example placeholders with real values or mark them unverified—never fabricate hashes or measurements. Store paths relative **to the scene file**, not to an arbitrary harness `cwd`. Scene mappings do not need to be written into ASS `Actor`/`Effect` fields when those fields are locked by the user.

## Sliding Window Trajectory Memory & Anti-Regression Guards

Across multi-turn iterations or subagent handoffs:
- **Bounded History Window (`iteration_history`)**: Retain only the 3–5 most recent rounds via Sliding Window Memory ($M_{t+1} = \text{Tail}_L(M_t \cup \{(p_t, c_t)\})$). Successful prior decisions are crystallized into `motion_graph` and the `accepted` snapshot, keeping context compact without losing design state.
- **Rejected Hypothesis Ledger (`falsified_hypotheses`)**: Log every tested mechanism or parameter combination that increased residual error, exposed a mask, caused text jitter, or was rejected by the user, along with its quantitative/visual reason. Always check this array before proposing a new trial to avoid repeating dead ends.
- **Monotonic Progress Guard**: Each component (`mask`, `fill`, `glow`, `intro`, `steady`, `outro`) and each of the 5 `checks` axes tracks its own status (`accepted`, `candidate`, `rejected`, `pending`). If a `candidate` change breaks an already `accepted` axis, roll back to the latest `accepted` snapshot instead of stacking band-aid patches.

## Mapping & Follow-Up Edits

Record `object_id`/`component_id`/`source_key` in the source/config and output manifest; when needed, store the source event index **paired with a fingerprint** (line type + field values/hash) and the generated event indices for the current output hash. Indices shift after inserts/sorts/macros—never treat an index as a permanent ID. After manual Aegisub edits, re-read the baseline and reconcile mappings before regenerating.

If the generator/compiler (`scripts/motion_studio.py compile`) supports roundtripping approved edits, update source parameters in `motion_graph`/config and recompile. If the master was hand-edited outside the generator, diff the changes first; either patch the affected fields/layers directly on the active master or back-port the edits into source. Never rebuild from a stale config and overwrite approved work. Source lyrics and generated `fx` require clear ownership before reapplying Templater.

On each new prompt, note concisely: target objects/components, properties to change in hierarchy order (Temporal $\rightarrow$ Geometry $\rightarrow$ Layout/Mask $\rightarrow$ Local Easing $\rightarrow$ Photometric), locked parts, candidate path, and required checks. "Softer" may mean opacity, blur footprint, density, or motion amplitude; use the raw footage, brief, and last accepted render to choose a grounded trial, asking only when the result hinges on an uninferable preference. Render the affected region and boundaries, verify locked parts, and update scene state with real results.

## Harness Switching & Resuming After Context Loss

Maintain independent approval states for layout, shape, color/material, intro, continuous, outro, lyrics, and optimization when they are edited separately. Each part can be `accepted`, `candidate`, `rejected`, or `not_checked`, bound to its exact hash/artifact and latest feedback. Never assume an entire effect is approved because one component was praised, nor rebuild a locked continuous phase just because a lead-in was rejected. For shifts, scales, or anchor changes, follow mappings across text, masks, shapes, pivots, and every phase transition while preserving recent manual user edits.

When asked to "continue where we left off," verify the latest request and current artifacts on disk before running anything. Chat titles, stale handoffs, or lingering encode processes are not authoritative for the active task. A handoff records which build was accepted/rejected, which snapshot to restore, `falsified_hypotheses`, remaining `dominant_discrepancy`, and unfinished steps. A "check-only, do not edit" instruction permits inspection only—never resume a paused mutating pipeline.

Handoffs preserve source paths/hashes, latest candidate, measurement/track/probe files, font/renderer versions, inspected frames/timestamps, and open issues. The receiving harness must open those artifacts directly; a prose summary or `VERIFIED` label never substitutes for evidence. Carry only actionable decisions, not full chat transcripts or internal reasoning. If image/audio tools are unavailable, mark those checks `pending`/`unavailable`, finish independent work, and state the exact limitation.
