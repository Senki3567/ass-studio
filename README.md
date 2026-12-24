# ASS Studio — End-to-End ASS Subtitling, Typesetting, Motion, Font Intelligence & 2-Tier Vietnamese Font Localization

Cross-harness skill (**Claude Code**, **Codex**, **OpenCode v2**, **Antigravity IDE + CLI**) covering the full deep `.ass` subtitle production lifecycle — featuring 3-tier token-efficient context loading, 1-command verification pipelines, 3 standardized read-only subagent roles (`Verifier`, `Critic`, `Auditor`), and a **zero mandatory new dependencies** policy.

---

## 1. Core Capabilities

| Capability Pillar | Primary Functions |
|---|---|
| **1. Sign Typesetting, Motion & DepCtrl Craft** | Motion reverse-engineering from raw footage (`probe`, `fit-curve`), planar tracking with PyrLK + ECC + `--occlusion-guard` + `--color-track` (`motion_track.py`), 3D perspective solving `quad-to-ass3d` ($d=312.5$), curved/spherical/spline/ribbon/depth FBF surface warping (`surface_warp.py`: 3–5 control-point `spline-fbf`, `mesh-track`, `auto-ribbon --export-spline`, `project`, `adhere`, `shade-fbf`), FBF object masking `\clip`/`\iclip` & unified ONNX anime part detection (`object_clip.py`: `discover`/`probe`/`detect`/`segment`/`apply`/`qa`), 11 pure-Python fansub primitives (`depctrl_craft.py`), `\p1` vector ops (`shape_ops.py`: `vtracer`/OpenCV, `skia-pathops`/Shapely/raster boolean, `offset`, `stroke-to-outline`, `feathered-wipe`, `merge-drawings`, `flip-mask`), `cel_font.py`, **VectorCraft** / **EffectCraft** bridge (`craft_bridge.py`), and Colab GPU offload (`colab_bridge.py`, `colab_workers/`). |
| **2. Karaoke & KFX** | Component/dialect/`\k` clock inventory (`kfx_inspect.py`), Aegisub Automation compatibility (`Templater`, `karaOK`, `The0x539`), `aegisub-cli`, color palette auditing, and lyric layout retargeting. |
| **3. Three Localization Workflows** | **(a) Hardsub OCR** (`ocr_worker.py`), **(b) EN–VI Alignment & JP-verified proofreading** (`alignment/sub_align.py`), **(c) Direct JP Translation** with `trans note`. |
| **4. Font Intelligence & 2-Tier Vietnamese Localization** | Local `font_intel.sqlite` DB + **FontDNA-V2** (`models/fontdna-v2/manifest.json` with SHA-256 verified lazy-download into local cache), parallel `fonts.typesetting.cc` lookup, `cap_scale` compensation, **Tier 1 M7.1 Vietnamese patching** (11 profiles, `recipe.json`, `\bord4` QA) and **Tier 2 interactive refinement**, plus `font_pack.py` (`font-subset`, `ass2ttf`). |
| **5. Auditing, Organization, Optimization & Full-Scale Series** | 1-command pipeline (`studio_pipeline.py`: `qc`, `visual-qa`, `series-qc`, `deliver-gate`, `sign-probe`, `organize`) + `--compact` (`agent_io.py`), 6-Mega-Tool MCP server (`ass_studio_mcp.py`), Actor & Aegisub fold standardization (`ass_organize.py`), tag syntax & Vietnamese `\fay` checks (`lint-tags`), `style-torture` & `fbf-audit`, timing (`timing-qc` + `shot_detect.py`), `font-audit`, `scan_layout_overflow.py`, `ass_optimize.py` (5 Dual-Clock guards + `--prune-invisible` + `--coalesce-gradients`), `series_bible.json`, and `subs.typesetting.cc` archive lookup. |
| **6. Rendering & Visual Verification (Agent-First)** | `libass.so.9` RGBA rendering (`libass_render.py` + silent fallback trap `--fail-on-font-fallback`), coordinate & ASS `&HBBGGRR&` color probing (`visual_evidence.py ruler-crop`), `mpv-probe` (`mpv --no-config --vo=image`), VLM viewports (`--ruler-grid`, `--motion-trail`, `--auto-roi`, `--overlay-bbox`, 2-layer OKLab `readability-check`, `seam-check`, `blur-calib`, `preview-burn --all-unique-sheet` inspecting 100% unique frames in 1–3 `[RAW | BURN]` contact sheets and `--zoom 2 --crop-out --tonemap auto`), HDR PQ/HLG tone-mapping (`video_frames.py`). |

---

## 2. Installation & 2-Tier Requirements

### Tier 1 — Core Runtime (Required for All ASS Workflows)
- **Python 3.10+**: see [`requirements.txt`](requirements.txt). Core scripts (`ass_core.py`, `ass_tools.py`, `studio_pipeline.py`, `depctrl_craft.py`, `kfx_inspect.py`, `studio_check.py`, `alignment/sub_align.py`, `craft_bridge.py`) run on stdlib or pure-Python fallbacks; advanced libraries (`uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, `onnxruntime`) are optional lazy-imports.
- **System packages**: `libass9` (`libass.so.9`), `ffmpeg`, `ffprobe`, `mpv` (for `mpv-probe` & burn-in QA), `python3-fontforge` (for M7.1 boolean ops). Optional: `blender`, `aegisub-cli`, `alass`.

### Tier 2 — ArtCraft Production Suite (Recommended / Essential for Advanced Typesetting, 3D, Local Roto & Font Tier-2)
- **ArtCraft Launcher** (`artcraft-launcher`, unified MCP gateway `craft-ai-mcp --stdio`, shared `craft-font`)
- **VectorCraft** (`vectorcraft-cli`) — complex `\p1` logos, `imageTrace.make`, `threeD.extrude`, Text-on-Path, `action.batch`, and Font Tier-2 Vietnamese authoring
- **EffectCraft** (`effectcraft-cli`) — local SAM 2.1 Roto + `layer.autoTrace`, planar corner-pin tracking, `keys.audioToKeyframes`, Rec.709 `scopes.analyze`, and 700ms GPU Dual-Diff
- **PhotoCraft** (`photocraft-cli`) — foreground alpha `\iclip` masks, `contentAware` cleanplates, and MatCap sampling (configure MCP with `--automation-read-root <projects_dir> --automation-write-root <projects_dir>` **without `--headless`** so both headless I/O and live GUI attachment work)
- *Graceful fallback*: If Tier 2 is not installed, `ass-studio` remains fully functional via pure-Python CLIs (`shape_ops.py`, `motion_track.py`, `sdf_matcap.py`) and optional Colab GPU offload (`colab_bridge.py`).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/studio_check.py --probe --compact
python3 scripts/craft_bridge.py check --compact
```

### Initialize Font Intelligence DB (one-time setup on a new machine)
```bash
python3 scripts/font_db.py index --font-dir ~/.local/share/fonts
python3 scripts/font_db.py enrich-cc
python3 scripts/font_db.py embed-dna --vi-only --download-model
python3 scripts/font_db.py stats
```

### Multi-Harness Sync (`Claude Code`, `Codex`, `OpenCode`, `Antigravity IDE + CLI`)
```bash
# Dry-run without writing
bash scripts/sync_skill.sh --dry-run

# Sync lean core (<= 100 files, < 5 MB; excludes tests/, evals/, colab_workers/, archive/, dist/)
bash scripts/sync_skill.sh

# Sync with Colab GPU workers and 3 read-only subagents
bash scripts/sync_skill.sh --targets claude,codex,opencode,antigravity-ide,antigravity-cli --with-colab --with-agents

# Package lean Gemini zip (<= 100 files guard)
bash scripts/sync_skill.sh --gemini-zip
```
See [references/core/harness-compatibility.md](references/core/harness-compatibility.md) for per-harness adapter details.

---

## 3. Repository Structure & 3-Tier Context Architecture

- **Tier 0 (Default Entry Gate, < 10 KB)**: [`SKILL.md`](SKILL.md) — Core invariants, task routing, quick trap lookup, and subagent delegation rules. Ultra-compact project entry point for Codex/repo discovery in [`AGENTS.md`](AGENTS.md).
- **Tier 1 (Domain Playbooks across 6 groups in `references/`)**:
  - `references/core/` — Strategy, ASS model, multi-harness compatibility, `scene.json`, multi-agent QC, and the **Full CLI Reference** ([`cli-reference.md`](references/core/cli-reference.md)).
  - `references/typeset-motion/` — Sign typesetting, tracking, 3D perspective, `\p1` geometry, FX recipes, Agent Motion architecture, non-rigid surface warp, FBF object clip, Colab GPU offload, VectorCraft/EffectCraft, and video/visual reasoning.
  - `references/fonts/` — Font lookup (`font-selection.md`), reconstruction & M7.1 (`font-reconstruction.md`), and Tier-2 Vietnamese diacritic refinement (`vi-font-refinement.md`).
  - `references/karaoke/` — Karaoke design, Templater/karaOK/The0x539 compatibility, and `aegisub-cli`.
  - `references/localization/` — Hardsub OCR, EN–VI alignment (`alignment/`), direct JP translation, dialogue localization, and subtitle archives.
  - `references/qc-delivery/` — Timing, field edits/QC, output organization & folds, color/palette validation, full-scale series production, and render performance.
- **Tier 2 (Excluded from Default Load — Open Only When Needed)**:
  - `references/archive/` — Worked cases, cross-project evidence, history, and research sources.
  - `references/evals/` — Workflow and visual evaluation suites for harnesses/models.
- **Read-Only Subagents & Adapters (`agents/`)**:
  - `agents/roles/` — 3 canonical read-only role specs (`ass-verifier`, `perceptual-critic`, `dialogue-auditor`).
  - `agents/openai.yaml` — Codex UI metadata.
  - `agents/claude/` & `agents/opencode/` — Read-only manifests compatible with Claude Code and OpenCode v2.
- **Execution Scripts (`scripts/`)**: Includes the unified pipeline [`studio_pipeline.py`](scripts/studio_pipeline.py), shared core [`ass_core.py`](scripts/ass_core.py), 6-Mega-Tool MCP server [`ass_studio_mcp.py`](scripts/ass_studio_mcp.py), compact output helper [`agent_io.py`](scripts/agent_io.py), ASS/Organize/Motion/Surface-Warp/Object-Clip/Font/Visual/OCR/Alignment/Colab tools (`colab_bridge.py`, `colab_workers/`), and sync script [`sync_skill.sh`](scripts/sync_skill.sh).
- **Regression Eval Suite (`evals/`)**: [`evals/run_evals.py`](evals/run_evals.py) and [`evals/agent_benchmark.py`](evals/agent_benchmark.py) run end-to-end checks on [`evals/fixtures/golden_ep.ass`](evals/fixtures/golden_ep.ass) (source repo only; excluded from synced copies).

---

## 4. Testing & Development Workflow

```bash
# Syntax check and zero-external-dependency unit test suite
python3 -m py_compile scripts/*.py scripts/alignment/*.py scripts/colab_workers/*.py tests/*.py evals/*.py
python3 -m unittest tests/test_skill_hygiene.py tests/test_delivery_gates.py tests/test_agent_first_contracts.py tests/test_wave_upgrades.py tests/test_ass_tools.py tests/test_ass_optimize.py tests/test_ass_organize.py tests/test_ass_studio_mcp.py tests/test_craft_bridge.py tests/test_kfx_inspect.py tests/test_typesetting_subs.py tests/test_cross_track_integration.py tests/test_sub_align.py
python3 evals/run_evals.py --compact
python3 evals/agent_benchmark.py self-test --compact

# On machines with full dependencies (libass, PIL, cv2, fontTools, FontForge):
python3 -m unittest discover -s tests -p "test_*.py" -v
```

### Update Workflow (Single Source of Truth)
1. Edit code and documentation directly in the source `ass-studio` repository.
2. Run the relevant test suites (`test_skill_hygiene.py` is mandatory to enforce the `SKILL.md` byte cap and zero broken links).
3. Sync to harnesses: `bash scripts/sync_skill.sh --with-agents`.
4. Commit and push to GitHub.
