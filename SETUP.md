# ASS Studio — Full Setup & Native MCP Integration Guide

`ass-studio` works out of the box with pure-Python CLI fallbacks (Tier 1), but reaches full studio-grade speed and visual precision when paired with **4 native MCP desktop apps** (**HikariSub**, **VectorCraft**, **PhotoCraft**, **EffectCraft**) plus optional domain MCP servers.

> **Why install the companion MCP apps?**
> Instead of forcing an AI agent to hand-code `\p1` Bézier paths, approximate anime masks with crude OpenCV thresholds, or write throwaway FFmpeg burn/karaoke glue, connecting these native apps lets the agent operate real Rust-native vector, raster, compositor, and subtitle engines directly via structured MCP tools—while `ass-studio` bridges them cleanly into verified `.ass` files.

---

## 1. Tier 1 — Core Runtime (Required Baseline)

Install these first so `ass-studio` works standalone on any Linux/macOS machine (including headless/CI environments):

### System Packages (Ubuntu / Debian example)
```bash
sudo apt update && sudo apt install -y \
  python3 python3-venv python3-fontforge \
  libass9 ffmpeg mpv
```
- **Required**: `python3` (`3.10+`), `libass9` (`libass.so.9`), `ffmpeg` + `ffprobe`, `mpv` (accurate `BT.709` color probe via `mpv --no-config --vo=image`), `python3-fontforge` (for M7.1 Vietnamese font patching).
- **Optional**: `blender` (3D tracking), `aegisub-cli` (legacy Lua automation if HikariSub is not installed), `alass` (subtitle retiming).

### Python Environment & Font Intelligence DB
```bash
cd /path/to/ass-studio
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# One-time local Font Intelligence DB setup (optional, needed for font matching):
python3 scripts/font_db.py index --font-dir ~/.local/share/fonts
python3 scripts/font_db.py enrich-cc
python3 scripts/font_db.py embed-dna --vi-only --download-model
python3 scripts/font_db.py stats
```

### Sync Skill & Subagents to Your AI Harness
```bash
# Preview destinations without writing:
bash scripts/sync_skill.sh --dry-run

# Sync lean core to Claude Code, Codex, OpenCode, Antigravity IDE + CLI:
bash scripts/sync_skill.sh

# Include Colab GPU workers and 3 read-only verifier subagents:
bash scripts/sync_skill.sh --with-colab --with-agents
```

---

## 2. Tier 2 — Recommended Native MCP Apps (Studio Production Suite)

Install any or all of these native apps to unlock the **23 verified MCP playbooks** (`craft_bridge.py recipe list --compact`):

| App | Binary / Install | What It Unlocks in `ass-studio` |
|---|---|---|
| **HikariSub** (`https://hikarisub.org`) | `/usr/bin/hikarisub` (`0.1.0-rc.5+`) | **172 native subtitle ops** (`--mcp --mcp-profile progressive`, 20 compact core tools + `search_tools`): live ASS/HSS editing, exact video color/bbox/perspective probing (`visual_sample_frame_color`, `visual_solve_perspective`), atomic ink render-check (`typeset_check`, `media_burn_clip`), karaoke onset snap & WhisperX/MFA forced align, 47-node procedural FX, built-in Aegisub Lua/MoonScript Automation host (`a-mo.Aegisub-Motion`, `gradient-factory`, `SubInspector`), timing/font audit/collect, QC, and atomic MKV muxing (`hikarisub compile/convert/mux`). |
| **VectorCraft** (ArtCraft Suite) | `/usr/bin/vectorcraft-cli` (or Snap) | Complex `\p1` logos/emblems/ribbons, Text-on-Path, `imageTrace.make` + RMSE diff, analytical Bézier offset & outline ribbons (`object.path.{simplify,smooth,offsetPath,outlineStroke}`), 3D Extrude (`effect.apply` `threeD.extrude`), batch episodic title cards (`action.batch`, `addon.document.batchTraceFolder`), and **Tier-2 Vietnamese font glyph polishing** (`importFontOutlines` → `exportFont`). |
| **PhotoCraft** (ArtCraft Suite) | `/usr/bin/photocraft-cli` (or Snap) | AI foreground subject cutouts (`select.subject` + `select.refineEdge`) feeding **Anime Lineart-First `C(s)` clipping**, direct selection-to-vector SVG (`select.toWorkPath` → `path.toShape`), channel/border ink isolation (`select.colorRange`, `select.modify.border`), lineart filters (`filter.stylize.findEdges`), `edit.contentAwareFill` cleanplates, and MatCap lighting spheres. |
| **EffectCraft** (ArtCraft Suite) | `/usr/bin/effectcraft-cli` (or Snap) | Local temporal `objectMatte.*` & SAM 2.1 Roto + `layer.autoTrace` (`extract-masks`), 4-corner planar & 3D camera tracking (`track.{motion,mask,camera}`, `extract-cornerpin`), Puppet/Null non-rigid warp rigs (`puppet.*`, `paths.pointsFollowNulls`), temporal video `layer.newContentAwareFill`, per-char `text.animator*`, beat-reactive `keys.audioToKeyframes`, Rec.709 `scopes.analyze`, and ~700 ms GPU **Dual-Diff Critic** (`render_frame` → `render-compare`). |
| **ArtCraft Launcher** *(optional unified gateway)* | `/usr/bin/craft-ai-mcp --stdio` | Single lazy-discovery gateway (`list_apps` → `find_commands` → `describe_command` → `run_command`) when connecting 3+ ArtCraft apps with minimal upfront tool overhead. |

### Enable Live GUI Agent Control (Optional but Recommended)
So the agent can draw directly in your open app window (letting you watch edits live):
- **ArtCraft Suite (Launcher)**: Open **ArtCraft Launcher → Settings → AI agents** and enable agent control for VectorCraft, PhotoCraft, and EffectCraft.
- **VectorCraft standalone**: Open **Preferences → AI Integrations** → turn on **"Let AI agents use this window"** and **Allow Agent Control**.
- **HikariSub**: Open your `.ass`/`.hss` + video in HikariSub; `hikarisub --mcp` automatically attaches to the running window over stdio.

---

## 3. Tier 3 — Optional Domain MCP Servers & Cloud GPU

| MCP Server | Purpose in `ass-studio` |
|---|---|
| **`anilist`** (`npx -y anilist-mcp`) | Look up official anime/character names, gender, relationships, pronouns/register, OP/ED staff credits, and SeaDex `alID`. |
| **`memory`** (`npx -y @modelcontextprotocol/server-memory`) | Persist cross-episode `series_bible` terminology, character pronouns, and recurring sign styles across sessions. |
| **`huggingface`** | Browse/fetch personal cloud subtitle & font archives (`hf_fs`) without hand-written HTTP scrapers. |
| **`colab-mcp`** + `scripts/colab_bridge.py` | Offload heavy GPU models (`SAM 2.1`, `MatAnyone 2`, `SAMURAI`, `CoTracker3`, `Depth Anything V2`, `Qwen3-ForcedAligner`) to Google Colab. |

---

## 4. MCP Configuration (Copy-Paste Templates)

Add the servers you installed to your client's MCP configuration file:
- **Antigravity IDE / CLI**: `~/.gemini/config/mcp_config.json`
- **Claude Code**: `~/.claude.json` (or project `.mcp.json`)
- **OpenCode**: `~/.config/opencode/opencode.json` (under `mcp`)
- **Codex**: `~/.codex/config.toml` (translated to `[mcp_servers.<name>]`)

### Recommended `mcpServers` JSON (Native `.deb` / AppImage Linux Install)
Replace `<PROJECTS_DIR>`, `<MEDIA_DIR>`, `<HOME>`, and `<SKILL_ROOT>` with your real absolute paths:

```json
{
  "mcpServers": {
    "hikarisub": {
      "command": "/usr/bin/hikarisub",
      "args": ["--mcp", "--mcp-profile", "progressive"]
    },
    "vectorcraft": {
      "command": "/usr/bin/vectorcraft-cli",
      "args": ["mcp"]
    },
    "photocraft": {
      "command": "/usr/bin/photocraft-cli",
      "args": [
        "mcp",
        "--automation-read-root", "<PROJECTS_DIR>",
        "--automation-read-root", "<MEDIA_DIR>",
        "--automation-read-root", "<HOME>/Documents/ArtCraft/Agents",
        "--automation-write-root", "<PROJECTS_DIR>"
      ]
    },
    "effectcraft": {
      "command": "/usr/bin/effectcraft-cli",
      "args": [
        "mcp",
        "--automation-read-root", "<PROJECTS_DIR>",
        "--automation-read-root", "<MEDIA_DIR>",
        "--automation-read-root", "<HOME>/Documents/ArtCraft/Agents",
        "--automation-write-root", "<PROJECTS_DIR>"
      ]
    },
    "anilist": {
      "command": "npx",
      "args": ["-y", "anilist-mcp"]
    },
    "memory": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-memory"]
    }
  }
}
```

> **Optional — Bundled `ass-studio` 6-Mega-Tool MCP Server**:
> Antigravity plugin sync (`sync_skill.sh`) wires this automatically. On other harnesses (Claude Code / OpenCode / Codex), add:
> ```json
> "ass-studio": {
>   "command": "uv",
>   "args": ["run", "--with", "mcp<2", "python3", "<SKILL_ROOT>/scripts/ass_studio_mcp.py"]
> }
> ```

### Critical Setup Traps (Read Before Reloading MCP!)
1. **PhotoCraft & EffectCraft MUST have `--automation-read-root` + `--automation-write-root` (and NO `--headless`)**:
   - Without root flags, headless sessions return `{"read_folder": null, "write_folder": null}` and refuse **all** file I/O.
   - `--automation-read-root` is **repeatable**—add every directory holding your `.mkv`/`.ass`/project files (e.g., Desktop, external `/media/...` drives, and `~/Documents/ArtCraft/Agents`).
   - Use **one** `--automation-write-root` (ideally scoped to your working folder, e.g., `<PROJECTS_DIR>/work`) and **omit `--headless`** so GUI attachment still works when the desktop window is open.
2. **VectorCraft MUST stay plain `["mcp"]`**:
   - Unlike PhotoCraft/EffectCraft, passing `--automation-read-root` to `vectorcraft-cli mcp` **implies `--headless`** and disconnects it from your open VectorCraft window. Plain `["mcp"]` attaches to the live window and uses `~/Documents/ArtCraft/Agents/VectorCraft` automatically.
3. **HikariSub MUST use `--mcp-profile progressive`**:
   - Exposes only 20 compact core tools upfront (`search_tools`, `document_script`, `document_apply`, `lines_*`, `video_*`, etc.) and lazy-loads any of the remaining 152 operations on demand via `search_tools({ "group": "..." })`—avoiding context bloat.
4. **Snap Installs (`/snap/bin/<app>.cli`)**:
   - AppArmor blocks `/tmp/` and hidden dotfiles (`~/.gemini/`). Stage exchange files under `~/snap/<app>/current/ass_studio_work/`.
5. **Protect Credentials in `mcp_config.json`**:
   - If you also store tokens (e.g. GitHub / Hugging Face) in your MCP config, restrict permissions immediately:
     ```bash
     chmod 600 ~/.gemini/config/mcp_config.json
     ```

---

## 5. Verify Your Setup (3-Command Check)

After saving your MCP config and restarting/reloading your AI client, run:

```bash
# 1. Verify Python, libass, ffmpeg, mpv, FontForge, ArtCraft & HikariSub binaries:
python3 scripts/studio_check.py --probe --compact

# 2. Verify ArtCraft Suite, craft-ai-mcp gateway & HikariSub readiness:
python3 scripts/craft_bridge.py check --compact

# 3. Verify all 23 low-token MCP playbooks are reachable:
python3 scripts/craft_bridge.py recipe list --compact
```

Then inside your AI chat session, confirm live MCP wiring:
- Call `photocraft.agent_folders` and `effectcraft.agent_folders` → both must return non-null `read_folder` / `write_folder`.
- Call `vectorcraft.agent_folders` → confirms `Documents/ArtCraft/Agents/VectorCraft` (or your configured GUI folder).
- Call `hikarisub.documents_list` (or `hikarisub.search_tools` with `{"group": "typeset"}`) → confirms HikariSub progressive MCP is live.

### Troubleshooting Quick Table

| Symptom | Root Cause | Fix |
|---|---|---|
| `effectcraft` or `photocraft` returns `{"read_folder": null, "write_folder": null}` | Missing `--automation-read-root` / `--automation-write-root` in `mcp_config.json` | Add both flags (without `--headless`) and reload MCP |
| PhotoCraft cannot open project files on `/media/...` | Only one read root (e.g. `Desktop`) was configured | Repeat `--automation-read-root /media/<user>` in `photocraft` args |
| VectorCraft ignores the open desktop window | `--automation-read-root` or `--headless` was passed, or GUI AI toggle is off | Set VectorCraft args to `["mcp"]` and enable **Preferences → AI Integrations** |
| HikariSub tools like `typeset_check` or `visual_sample_frame_color` are missing | Progressive profile lazy-loads tool groups | Call `search_tools({ "group": "typeset" })` or `search_tools({ "group": "visual" })` first |
| `Snap app fails with os error 13 / Permission denied on /tmp` | Snap AppArmor confinement | Move exchange files to `~/snap/<app>/current/ass_studio_work/` |

---

## 6. Optional Components vs. Data You Build Locally

Everything below separates **optional installs** from **local runtime data** stored outside the repo (`~/.local/share/ass-studio/` and `~/.cache/ass-studio/` — never committed to git or overwritten by `sync_skill.sh`).

### Optional Components (Install Only What You Use)
- **Colab GPU offload**: pass `--with-colab` to `bash scripts/sync_skill.sh` and connect `colab-mcp` only if offloading heavy vision/audio/font-embedding jobs.
- **Native Desktop MCP apps**: `hikarisub`, `photocraft`, `effectcraft`, `vectorcraft` (Section 2 & 4). Core ASS editing/QC works headlessly via Python fallbacks if omitted.
- **Domain MCPs**: `anilist`, `memory`, `huggingface` (bring your own accounts/datasets).
- **Read-only subagents**: pass `--with-agents` to `sync_skill.sh`.
- **Optional Python libraries**: `onnxruntime` (neural font matching & local vision), `uharfbuzz`, `vtracer`, `picosvg`, `skia-pathops`, `pyclipr`, `shapely`.
- **Optional local extensions**: private scripts or password-gated catalog clients belong in `~/.local/share/ass-studio/personal/` (override via `ASS_STUDIO_PERSONAL_DIR`), not inside the repo.

### Local Data You Build on Your Machine (Required for Best Font Search)
1. **Build `font_intel.sqlite` from your own fonts** (measures true Unicode Vietnamese coverage, fake cmaps, `nfd_safe`, `cap_scale`, anatomy, and FTS5 index):
   ```bash
   python3 scripts/font_db.py index --font-dir ~/.local/share/fonts --workers 4
   # Add extra/external folders safely without pruning existing roots:
   python3 scripts/font_db.py index --font-dir /path/to/more/fonts --append --workers 4
   ```
2. **Audit diacritics & cluster renamed clones** (zero GPU):
   ```bash
   python3 scripts/font_db.py audit-vi-craft
   python3 scripts/font_db.py cluster-clones
   python3 scripts/font_db.py stats --compact
   ```
3. **Download optional ONNX models & compute neural embeddings** (improves `match-image` and `match-font`; without ONNX both fall back cleanly to morphology + FTS5):
   ```bash
   pip install onnxruntime
   # Small library (CPU):
   python3 scripts/font_db.py embed-fontrec --vi-only --variant fp16 --download-model --threads 4
   python3 scripts/font_db.py embed-dna --vi-only --download-model --threads 4
   # Large library (thousands of fonts — use GPU/Colab instead of CPU):
   python3 scripts/font_db.py export-specimens --out work/specimens.zip
   # Run scripts/colab_embed_worker.py on GPU, then:
   python3 scripts/font_db.py import-embeddings work/embeddings.npz
   ```
4. **Verify font search works on your machine**:
   ```bash
   python3 scripts/font_db.py search --vibe "bold rounded playful" --canonical-only --top 5 --compact
   python3 scripts/font_db.py match-attrs --preset horror_sign --canonical-only --top 5 --compact
   ```
   *(If you store fonts on a removable drive, `font_db.py` tracks `file_available` and scopes pruning only to mounted `--font-dir` paths; pass `--available-only` to hide unplugged entries.)*
