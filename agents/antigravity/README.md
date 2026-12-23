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
