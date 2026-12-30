# ASS Studio for Antigravity

Native Antigravity plugin bundling the `ass-studio` skill, 4 agents (1 primary + 3 read-only verifiers), 6-mega-tool MCP server (`scripts/ass_studio_mcp.py`), and `.ass` safety/lint lifecycle hooks.

## Included Components

- **Skill**: `skills/ass-studio/SKILL.md` (progressive disclosure; zero token cost when inactive).
- **Agents**:
  - `ass-studio` (primary + subagent)
  - `ass-verifier` (read-only technical QC verifier)
  - `perceptual-critic` (read-only visual & motion critic)
  - `dialogue-auditor` (read-only dialogue & localization auditor)
- **MCP Server**: `ass-studio` (`ass_qc`, `ass_edit`, `ass_visual`, `ass_motion`, `ass_font`, `ass_colab`).
- **Hooks**: `hooks.json` + `hooks/ass_guard.py` (baseline `.ass` overwrite guard + automatic `lint-tags` check on edited `.ass` files; fast-exits for non-`.ass` files).

## Recommended Companion MCP Apps

For full studio speed and accuracy, also install and wire these native MCP servers in `~/.gemini/config/mcp_config.json` (see [`../../SETUP.md`](../../SETUP.md) for copy-paste JSON, GUI toggles, and troubleshooting):

- **HikariSub** (`hikarisub --mcp --mcp-profile progressive`) — live ASS/HSS editing, color/perspective probe, `typeset_check`, `media_burn_clip`, karaoke/align, 47-node FX, Aegisub Lua macros, timing/fonts/QC, and atomic MKV mux.
- **VectorCraft** (`vectorcraft-cli mcp` — keep plain without `--automation-read-root` to stay connected to GUI) — vector logos, analytical Bézier offset/ribbon, 3D Extrude, and Font Tier-2.
- **PhotoCraft** (`photocraft-cli mcp --automation-read-root <dir> --automation-write-root <dir>`, no `--headless`) — AI subject cutouts for Anime Lineart-First `C(s)` clipping, direct WorkPath SVG, and `contentAwareFill` cleanplates.
- **EffectCraft** (`effectcraft-cli mcp --automation-read-root <dir> --automation-write-root <dir>`, no `--headless`) — `objectMatte.*` / SAM 2.1 Roto, planar & 3D camera tracking, Puppet/Null rigs, audio KFX, Rec.709 scopes, and Dual-Diff Critic.
- **Domain MCPs** *(optional)*: `anilist`, `memory`, `huggingface`, `colab-mcp` (plus any user-configured subtitle archive MCP).

Verify everything after reloading MCP:
```bash
python3 scripts/studio_check.py --probe --compact
python3 scripts/craft_bridge.py check --compact
python3 scripts/craft_bridge.py recipe list --compact
```
