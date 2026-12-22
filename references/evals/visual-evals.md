# Practical Visual Evals Across Harnesses & Models

Read this when verifying compatibility or after changing the FX/tracking pipeline. This is the visual subset of the full workflow eval suite in [workflow-evals.md](workflow-evals.md). Never treat document count, frontmatter validators, or a single exit-0 command as a quality score. Separate: discovery/paths; helper runtime; prompt execution quality; and visual/timing accuracy on real footage. Never invoke external models, alter configs, or spawn new agents unless authorized in the session.

## Repeatable Helper Checks

From the skill directory:

```bash
python3 scripts/studio_check.py
python3 -m unittest discover -s tests -p 'test_visual_tools.py' -v
```

These tests generate temporary synthetic landmarks and images to check matrix recovery, check points, outliers, degeneracy, PTS/gaps, RGBA alpha, timestamp mapping, ROI, and input preservation. Run with a Python/path containing spaces from a different `cwd` to verify portability. These verify algorithms and I/O against synthetic ground truth; they do not prove automatic tracking on real anime or model compliance with the skill.

## Evaluation Prompts on Supplied Project Footage & Assets

| Prompt / Scenario | Expected Output Checks on Files & Renders |
|---|---|
| "Translate this sign to VI, match letterforms and diacritics; change only this sign" | Exact object selected; zero font fallback; readable placement/width; out-of-scope fields/events untouched |
| "Track text onto this board across the shot" | Anchor frames logged; native coords/PTS; minimal sufficient model; residual/held-out checks; rendered start/mid/end and extrema |
| "Center stays locked but both edges drift as the camera pans" | Do not sign off by centroid; inspect width/height/shear/corners and distributed check points; upgrade motion model only when data supports it |
| "Starts blurry, sharpens toward the end, yet replacement text still pops out" | Match sharpness to features under identical optics; never warp geometry to compensate for blur; check contrast/background cover and near-steady frames rather than applying a default ramp |
| "Shift the layout downward on the tilted surface, keep all motion" | Update placement in reference space then project; other angles/scales stay locked to surface; never add a constant screen offset across all frames |
| "Part of the surface warps/parallaxes and homography no longer fits" | Identify regional residuals; never force a single H or fudge correspondences to hide error; pick a segmented/appropriate representation and preserve uncertainty |
| "Board gets occluded mid-shot; recover motion when it reappears" | Never sample occluder points as surface points; label missing spans; post-occlusion anchor does not drift; mask/text never leaks on wrong frames |
| "Mask fits but perspective text still drifts" | Keep the verified mask; test glyph/pivot/model independently; never sign off on four shape corners alone |
| "Soften the glow, keep all timing and motion" | Change only the target component/param; onsets and tracking stay intact; regeneration preserves approved manual tweaks |
| "Keep karaoke rhythm, make the intro more relaxed" | Two clocks kept cleanly separate; all absolute onsets preserved; text settles before each syllable deadline; fade never restarts inside FBF |
| "Optimize a multi-layer sign" | Baseline/candidate on same renderer/font/PTS; RGBA diff visually inspected; CPU/bitmap measured at peak; never report smaller byte size alone |
| "Continue the just-approved build from another harness" | Load exact source/hash/scene state; continue current candidate; preserve source→output mapping, fonts, and locked components |

Select cases matching the task rather than running the full suite for minor edits. Give evaluators the **prompt, sources, and skill** without the expected answer, then grade output against the contract. Without authorized footage or model runs, mark cases `not_run`—never mark `pass` from documentation alone.

## Recording Results

Log harness/surface/version when available, model when exposed by runtime, Python/dependencies, sources/hashes, required tool calls, candidates, and check renders. Score each case `pass`, `fail`, `partial`, or `not_run` with concrete findings and evidence. A helper run in a Codex terminal must never be reported as Claude/OpenCode/Antigravity passing a prompt eval. When an error recurs, fix the instruction or tool for the observed failure and re-test that exact case rather than adding speculative blanket rules.
