# ASS Studio — End-to-End ASS Subtitling, Typesetting, Motion, Font Intelligence & 2-Tier Vietnamese Font Localization

Cross-harness skill (**Claude Code**, **Codex**, **OpenCode v2**, **Antigravity IDE + CLI**) covering the full deep `.ass` subtitle production lifecycle — featuring 3-tier token-efficient context loading, 1-command verification pipelines, 3 standardized read-only subagent roles (`Verifier`, `Critic`, `Auditor`), and a **zero mandatory new dependencies** policy.

---

## 1. Core Capabilities

| Capability Pillar | Primary Functions |
|---|---|
| **1. Sign Typesetting, Motion, Lineart-First Clip & Native MCP Bridges** | Motion reverse-engineering (`probe`, `fit-curve`), 3D perspective solving `quad-to-ass3d` ($d=312.5$), curved/spherical/spline/ribbon/depth FBF surface warping (`surface_warp.py`), **Anime Lineart-First Single-Source `C(s)` clipping & tiled `320×320` shape outline ribbons** (`object_clip.py --lineart-first --recess-px 1.0 --emit-outline-ribbon`, `object_clip_lineart.py`), `\p1` vector ops (`shape_ops.py`), `sdf_matcap.py`, **HikariSub + ArtCraft Suite (VectorCraft / PhotoCraft / EffectCraft)** MCP bridge & **23 verified playbooks** (`craft_bridge.py`), and Colab GPU offload (`colab_bridge.py`). |
| **2. Karaoke & KFX** | **HikariSub** native karaoke onset snap, WhisperX/MFA forced alignment, 47-node procedural FX & Aegisub Lua Automation (`hikarisub-integration.md`), **EffectCraft** beat-reactive `extract-audio-kfx`, plus standalone `kfx_inspect.py`, Templater/karaOK/The0x539 compatibility, and `aegisub-cli`. |
| **3. Three Localization Workflows** | **(a) Hardsub OCR** (`ocr_worker.py`), **(b) EN–VI Alignment & JP-verified proofreading** (`alignment/sub_align.py`), **(c) Direct JP Translation** with `trans note`. |
| **4. Font Intelligence & 2-Tier Vietnamese Localization** | Local `font_intel.sqlite` DB (built on **your** machine's fonts) + **FontDNA-V2** & **fontrec** (`models/*/manifest.json`, SHA-256 verified lazy-download into local cache), `cap_scale` compensation, **Tier 1 M7.1 Vietnamese patching** (11 profiles, `recipe.json`, `\bord4` QA) and **Tier 2 interactive refinement**, plus `font_pack.py` (`font-subset`, `ass2ttf`). |
| **5. Auditing, Organization, Optimization & Full-Scale Series** | 1-command pipeline (`studio_pipeline.py`: `qc`, `visual-qa`, `series-qc`, `deliver-gate`, `sign-probe`, `organize`) + `--compact` (`agent_io.py`), 6-Mega-Tool MCP server (`ass_studio_mcp.py`), Actor & Aegisub fold standardization (`ass_organize.py`), tag syntax & Vietnamese `\fay` checks (`lint-tags`), `style-torture` & `fbf-audit`, timing (`timing-qc` + `shot_detect.py`), `font-audit`, `scan_layout_overflow.py`, `ass_optimize.py` (5 Dual-Clock guards + `--prune-invisible` + `--coalesce-gradients`), and `series_bible.json`. |
| **6. Rendering & Visual Verification (Agent-First)** | `libass.so.9` RGBA rendering (`libass_render.py` + silent fallback trap `--fail-on-font-fallback`), coordinate & ASS `&HBBGGRR&` color probing (`visual_evidence.py ruler-crop`), `mpv-probe` (`mpv --no-config --vo=image`), VLM viewports (`--ruler-grid`, `--motion-trail`, `--auto-roi`, `--overlay-bbox`, 2-layer OKLab `readability-check`, `seam-check`, `blur-calib`, `preview-burn --all-unique-sheet` inspecting 100% unique frames in 1–3 `[RAW | BURN]` contact sheets and `--zoom 2 --crop-out --tonemap auto`), HDR PQ/HLG tone-mapping (`video_frames.py`). |

---

## 2. Installation & 3-Tier Setup (Full Guide → [`SETUP.md`](SETUP.md))

> **New user? Start with [`SETUP.md`](SETUP.md)** for step-by-step installation, copy-paste `mcp_config.json` templates (Antigravity, Claude Code, OpenCode, Codex), GUI AI toggles, critical `--automation-read-root` traps, and a 3-command verification checklist.

### Tier 1 — Core Runtime (Required Baseline)
- **Python 3.10+**: see [`requirements.txt`](requirements.txt). Core scripts run on stdlib or pure-Python fallbacks; advanced libraries (`uharfbuzz`, `vtracer`, `svgelements`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, `onnxruntime`) are optional lazy-imports.
- **System packages**: `libass9` (`libass.so.9`), `ffmpeg`, `ffprobe`, `mpv` (for `mpv-probe` & burn-in QA), `python3-fontforge` (for M7.1 boolean ops). Optional: `blender`, `aegisub-cli`, `alass`.

### Tier 2 — Recommended Native MCP Studio Suite (Optimal Production Engine)
Install these native desktop apps and connect them via MCP (see [`SETUP.md`](SETUP.md#4-mcp-configuration-copy-paste-templates)) so agents use real studio engines instead of pure-Python approximations:
- **HikariSub** (`hikarisub --mcp --mcp-profile progressive`) — 172 native subtitle ops (20 compact core tools + `search_tools`), live ASS/HSS editing, exact color/bbox/perspective probing, atomic ink render-check (`typeset_check`, `media_burn_clip`), karaoke onset snap & forced align, 47-node FX, Aegisub Lua host, timing/font/QC, and atomic MKV mux (`hikarisub compile/convert/mux`).
- **VectorCraft** (`vectorcraft-cli mcp` — keep plain without `--automation-read-root` so live GUI attaches) — complex `\p1` logos, `imageTrace.make`, analytical Bézier offset & outline ribbons (`object.path.{offsetPath,outlineStroke}`), 3D Extrude (`effect.apply` `threeD.extrude`), `action.batch`, and Font Tier-2 Vietnamese authoring.
- **PhotoCraft** (`photocraft-cli mcp` with repeatable `--automation-read-root` + `--automation-write-root`, no `--headless`) — AI subject cutouts (`select.subject` + `refineEdge`) for Anime Lineart-First `C(s)` clipping, direct WorkPath SVG, lineart filters, `contentAwareFill` cleanplates, and MatCap spheres.
- **EffectCraft** (`effectcraft-cli mcp` with repeatable `--automation-read-root` + `--automation-write-root`, no `--headless`) — local `objectMatte.*` / SAM 2.1 Roto + `layer.autoTrace`, planar & 3D camera tracking, Puppet/Null warp rigs, video `newContentAwareFill`, `keys.audioToKeyframes`, Rec.709 `scopes.analyze`, and 700ms GPU Dual-Diff.
- **ArtCraft Launcher** *(optional)* — unified `craft-ai-mcp --stdio` gateway + GUI AI-control switch.

### Tier 3 — Optional Domain MCPs & Cloud GPU
- **`anilist`**, **`memory`**, **`huggingface`**, and **`colab-mcp`** (`colab_bridge.py`).
- *Graceful fallback*: If Tier 2/3 apps are not installed, `ass-studio` remains functional via pure-Python CLIs ([`references/core/fallback-cli.md`](references/core/fallback-cli.md)).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/studio_check.py --probe --compact
python3 scripts/craft_bridge.py check --compact
```

### Optional Components vs. User-Built Local Data (Fresh Install Guide)

- **Optional Components (choose only what you need)**:
  - **Colab GPU offload** (`--with-colab` during `sync_skill.sh`, plus `colab-mcp`): heavy vision/audio workers (`SAM 2.1`, `MatAnyone 2`, `CoTracker3`, `Depth Anything V2`, batch font embedding).
  - **Native Desktop MCP apps**: `hikarisub`, `photocraft`, `effectcraft`, `vectorcraft` (graceful pure-Python fallback if absent).
  - **External MCPs**: `anilist`, `memory`, `huggingface` (configure with your own accounts/datasets).
  - **Optional Python/CLI extras**: `onnxruntime`, `uharfbuzz`, `vtracer`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`, `blender`, `aegisub-cli`, `alass`.
  - **Read-only subagents**: pass `--with-agents` to `sync_skill.sh`.
- **User-Built Local Data (lives in `~/.local/share/ass-studio/` & `~/.cache/ass-studio/`, never in git)**:
  1. **Scan your own fonts → `font_intel.sqlite`** (required for local font search/matching; use `--append` for secondary/external font drives without wiping existing rows):
     ```bash
     python3 scripts/font_db.py index --font-dir ~/.local/share/fonts --workers 4
     # Optional extra/external directory (safe additive indexing):
     # python3 scripts/font_db.py index --font-dir /path/to/extra_fonts --append --workers 4
     ```
  2. **Audit glyphs & deduplicate clones** (zero GPU — scores Vietnamese craft, builds 24-D `attr_vec`, collapses renamed clones):
     ```bash
     python3 scripts/font_db.py audit-vi-craft
     python3 scripts/font_db.py cluster-clones
     python3 scripts/font_db.py stats --compact
     ```
  3. **Optional ONNX neural search models** (lazy-downloaded via SHA-256 manifests in `models/fontdna-v2/` and `models/fontrec/`; without them `match-image`/`match-font` degrade gracefully to `morph` & `FTS5`):
     ```bash
     pip install onnxruntime
     python3 scripts/font_db.py embed-fontrec --vi-only --variant fp16 --download-model --threads 4
     python3 scripts/font_db.py embed-dna --vi-only --download-model --threads 4
     # For thousands of fonts, prefer GPU/Colab: export-specimens -> colab_embed_worker.py -> import-embeddings
     ```
  4. **Project-level data** (created per show in your workspace): `series_bible.json`, `scene.json`, glossary notes (`memory` MCP), and selected `Fonts/`.

*Personal machine-only extensions (private subtitle archives, password-gated web catalogs, custom vault sync scripts) stay outside the repo in `$ASS_STUDIO_PERSONAL_DIR` (default `~/.local/share/ass-studio/personal/`) and are lazy-loaded only when present.*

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

- **Tier 0 (Default Entry Gate, `<= 16 KB`, currently ~11 KB)**: [`SKILL.md`](SKILL.md) — Core invariants, MCP-primary task routing, Anime Lineart-First `C(s)` clipping, quick trap lookup, and subagent delegation rules. Ultra-compact project entry point in [`AGENTS.md`](AGENTS.md); full human onboarding in [`SETUP.md`](SETUP.md).
- **Tier 1 (Domain Playbooks across 6 groups in `references/`)**:
  - `references/core/` — Strategy, ASS model, external MCP routing (`external-mcp-tools.md`), headless fallback CLIs (`fallback-cli.md`), multi-harness compatibility, `scene.json`, multi-agent QC, and the **Full CLI Reference** ([`cli-reference.md`](references/core/cli-reference.md)).
  - `references/typeset-motion/` — Sign typesetting, tracking, 3D perspective, `\p1` geometry, FX recipes, Agent Motion architecture, non-rigid surface warp, Anime Lineart-First FBF object clip, Colab GPU offload, ArtCraft Suite (`craft-apps-integration.md`), **HikariSub** (`hikarisub-integration.md`), and visual reasoning.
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
python3 -m unittest tests/test_skill_hygiene.py tests/test_lineart_clip.py tests/test_delivery_gates.py tests/test_agent_first_contracts.py tests/test_wave_upgrades.py tests/test_ass_tools.py tests/test_ass_optimize.py tests/test_ass_organize.py tests/test_ass_studio_mcp.py tests/test_craft_bridge.py tests/test_kfx_inspect.py tests/test_cross_track_integration.py tests/test_sub_align.py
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
