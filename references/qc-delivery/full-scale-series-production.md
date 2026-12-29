# Full-Scale Series Production & Automated Audit Gates

> **Quick-Start**: Lock `series_bible.json` (mirrored in `memory` MCP + `anilist` canonical names) before splitting episodes · batch recurring title cards in **VectorCraft** (`batch_episodic_signs`) · run **HikariSub** (`hikari_timing_qc_mux`: `fonts_audit`/`collect`, `qc_audit`, `mux_plan`) + `studio_pipeline.py series-qc ep*.ass --out-dir series_qc/ --compact` and `ass_organize.py organize --compact` before packaging.

Read this when producing subtitles for a multi-episode TV/anime series (12–26 episodes), a multi-part film series, or taking over a large multi-contributor subtitle project.

This document standardizes the **5-layer ASS file architecture**, the project bible (`series_bible.json`), and **4 automated audit gates** in `scripts/ass_tools.py` to enforce technical consistency and stop defects from propagating across episodes.

## 1. Five Technical Layers of a Standard ASS File

Each `.ass` file in a production series follows a strict 5-layer structure rather than free-form text:

| Layer | ASS Section | Role & Invariants | Common Pitfalls to Avoid |
|---|---|---|---|
| **Layer 1 — Canvas & Space** | `[Script Info]` | Locks `PlayResX`, `PlayResY`, `YCbCr Matrix` (typically `TV.709`), `WrapStyle: 2` (intentional manual line breaking), and `ScaledBorderAndShadow: yes`. | Changing `PlayRes` between episodes scales every font/border; wrong matrix shifts colors. |
| **Layer 2 — Unified Styles** | `[V4+ Styles]` | Standard style set: `Default`, `Alt`, `Narrator`, `OS`, `Signs`, `Flashback`, `OP`, `ED`. Names, fonts, sizes, colors, and margins of core styles must match 100% across episodes. | Duplicating junk styles (`Default_1`, `Style1`, `Copy of Signs`); drifting dialogue font size mid-series. |
| **Layer 3 — Timeline & Events** | `[Events]` | `Dialogue` (spoken lines) and `Comment` (context notes, trans notes, KFX templates). Strict field separation: `Text` (rendered copy), `Name`/`Actor` (speaker/role), `Effect` (technical directives). | Mixing dialogue into sign styles; leaking translation analysis into visible lines; stripping `{EN}` provenance on aligned files. |
| **Layer 4 — Embedded Fonts** | `[Fonts]` | Embedded font binaries encoded in ASS uuencode (`fontname: <FamilyName>_0.ttf`). | Decode corruption ruining embedded fonts; splitting headers from payloads; placing `[Fonts]` between Styles and Events. |
| **Layer 5 — Project Metadata** | `[Aegisub Project Garbage]` / `[Aegisub Extradata]` | Stores Aegisub video/audio/timecode paths, grid anchors, and macro/fold metadata. Must stay intact at the end of the file. | Appending new events after `[Aegisub Extradata]`, making Aegisub ignore them. |

## 2. Project Bible (`series_bible.json`)

To keep terminology, pronouns, and technical contracts aligned across episodes, maintain `series_bible.json` at the project root:

```json
{
  "schema": "ass-studio.series-bible.v1",
  "series_title": "Ano Natsu de Matteru",
  "technical_contract": {
    "play_res_x": 1920,
    "play_res_y": 1080,
    "ycbcr_matrix": "TV.709",
    "wrap_style": 2,
    "scaled_border_and_shadow": "yes"
  },
  "character_glossary": [
    {
      "actor_id": "ichika",
      "canonical_name": "Takatsuki Ichika",
      "japanese": "貴月 イチカ",
      "style": "Default",
      "relationships": [
        {
          "with": "kaito",
          "stage_episodes": [1, 9],
          "self_pronoun": "tôi",
          "other_pronoun": "cậu",
          "note": "Early acquaintance stage"
        },
        {
          "with": "kaito",
          "stage_episodes": [10, 12],
          "self_pronoun": "em",
          "other_pronoun": "anh",
          "note": "After episode 10 confession scene"
        }
      ]
    }
  ],
  "terminology_map": {
    "Rinon": "Rinon",
    "Men in Black": "Đặc vụ áo đen",
    "Federation": "Liên bang Ngân hà"
  },
  "shared_assets": {
    "op_style": "OP - Japanese",
    "op_translation_style": "OP - Vietnamese",
    "ed_style": "ED - Japanese",
    "ed_translation_style": "ED - Vietnamese"
  }
}
```

## 3. Studio MCP Acceleration Across 12–26 Episodes

Before running final Python audit gates, leverage connected MCP servers to eliminate repetitive cross-episode drift:

- **Canonical Metadata & Cross-Session Glossary (`anilist` + `memory` MCP)**: Pull official character names, gender, relationships, and OP/ED credits via `anilist`, and mirror `series_bible.json` pronoun stages and recurring sign specs into `memory` MCP so later episodes/sessions never drift on honorifics or terminology.
- **Batch Recurring Signs & Episodic Title Cards (`VectorCraft` MCP)**: Author recurring eyecatches, episode titles, and next-episode cards once using datasets (`craft_bridge.py recipe batch_episodic_signs --compact`: `action.batch`, `addon.document.batchTraceFolder`) → `craft_bridge.py svg-to-ass --batch-dir` so every episode shares identical geometry, winding, and styling ([craft-apps-integration.md](../typeset-motion/craft-apps-integration.md)).
- **Modular `.hss` Styles, Font Collection, QC & Atomic MKV Mux (`HikariSub` MCP & CLI)**: Use `hikarisub convert ep.ass -o ep.hss --extract-styles styles.hss` / `hikarisub compile` for shared multi-episode style sheets, and run `hikari_timing_qc_mux` (`document_resample`, `fonts_audit`, `fonts_collect`, `qc_audit`, `mux_plan` dry-run → CLI `hikarisub mux`) in tandem with `studio_pipeline.py deliver-gate --strict` ([hikarisub-integration.md](../typeset-motion/hikarisub-integration.md)).

## 4. Four Automated Audit Gates (`scripts/ass_tools.py`)

Before packaging any episode for delivery, run all four automated audit gates:

```mermaid
flowchart LR
    FileASS["Episode .ass File"] --> Gate1["Gate 1: lint-tags (Tag Syntax)"]
    Gate1 --> Gate2["Gate 2: timing-qc (CPS & Scene Cuts)"]
    Gate2 --> Gate3["Gate 3: font-audit (Fonts & VI Diacritics)"]
    Gate3 --> Gate4["Gate 4: series-audit (Cross-Episode Consistency)"]
    Gate4 --> ReleaseReady["Clean Release Candidate"]
```

### Gate 1: Tag Syntax Audit (`lint-tags`)
```bash
python3 scripts/ass_tools.py lint-tags episode_01.ass --strict
```
- Flags malformed override tags: unclosed braces (`{` missing `}`), stray `\}` escapes, missing backslashes (`bord2` instead of `\bord2`).
- Detects **duplicate singleton block tags** in the same brace block (e.g., `{\pos(100,200)\an5\pos(300,400)}`), which causes undefined renderer behavior.
- Catches hallucinated non-ASS tags often emitted by LLMs: `\opacity`, `\scale`, `\rotate`, `\glow`.

### Gate 2: Reading Speed & Scene-Cut Audit (`timing-qc`)
```bash
python3 scripts/ass_tools.py timing-qc episode_01.ass --cps-warn 25.0 --flash-ms 100 --bleed-scene-cuts scene_cuts.json
```
- **Characters Per Second (CPS)**: Warns above `25.0` CPS (too fast to read comfortably).
- **Flash Cues**: Flags lines shorter than `100ms`.
- **Micro-gaps**: Flags 1–2 frame gaps between consecutive dialogue lines (either snap flush or widen to at least `120ms`).
- **Scene-Cut Bleeds**: Checks dialogue crossing scene cuts within `±2` frames, with automatic exemption for overlapping 1:N multi-speaker clusters.

### Gate 3: Font & Vietnamese Diacritic Audit (`font-audit`)
```bash
python3 scripts/ass_tools.py font-audit episode_01.ass --font-dir Fonts/ --check-vietnamese
```
- Cross-checks all fonts in `[V4+ Styles]` against installed system fonts, `--font-dir`, or embedded `[Fonts]`.
- Decodes `[Fonts]` uuencode payloads back into raw bytes and verifies SHA-256 hashes to catch corrupted attachments.
- Scans font `cmap` tables to ensure 100% coverage of Vietnamese diacritics (`Đ`, `đ`, `ơ`, `ư`, `ạ`, `ễ`, `ở`, `ỹ`, etc.) with zero tofu or silent fallback.

### Gate 4: Cross-Episode Consistency Audit (`series-audit`)
```bash
python3 scripts/ass_tools.py series-audit ep01.ass ep02.ass ep03.ass --strict-styles
```
- Compares technical headers: `PlayResX`, `PlayResY`, `YCbCr Matrix` (flags e.g. ep01 `TV.709` vs. ep02 `TV.601`).
- Compares `[V4+ Styles]`: detects color/font/size drift or styles missing in some episodes.
- Compares `Actor` lists: flags typos/drift in character names (e.g., ep01 `Ichika`, ep02 `Ichika-senpai`, ep03 `Itchika`).

## 5. Delivery Governance & Version Control

1. **Lock Baseline Checksums**: Record pre-edit hashes for every change (`scripts/ass_tools.py compare`).
2. **Never Overwrite Blindly**: Every macro, generator, or script writes to a candidate file first, passes all 4 audit gates plus render verification, and only then replaces the master.
3. **Track Fonts via Git LFS**: Manage binary fonts (`.ttf`, `.otf`, `.ttc`) with Git LFS; never commit empty font files or broken LFS pointers to a release repo.

## 6. Multi-Episode Deployment, NC Renders, Git/LFS & Container Traps

- **Verify the actual artifact being delivered**: Re-open the final ZIP/MKV/ASS/video (list contents, test extract, verify manifest hashes, probe tracks/language/default flags, verify font attachments, and inspect start–middle–end) rather than trusting exit code `0` from the packager.
- **Deploying OP/ED/Title across episodes**: Always compile from a frozen editable source; verify each episode's cut, FPS, `start_time`, and own anchor; replace old blocks via explicit selectors (style/actor/fold + content) rather than blindly wiping all lines in a time window; update absolute clocks in config before compiling; stage per episode and verify baseline hashes before installing.
- **NC & variant renders**: Probe NCOP head/tail (never assume it starts on the first lyric); export standalone synced ASS without burning in out-of-scope tracks; check timebases across MKV ↔ MP4; when targeting a byte cap, always encode from raw rather than re-encoding a prior compressed render.
- **Git & Git LFS**: Stage only deliverables, never leak tokens/credentials, use `git lfs track --filename` for paths with brackets/spaces, and verify real LFS pointers and uploaded objects after pushing.
- **Container, Alpha & BT.1702 Traps**:
  - `-c copy` can seek early by up to `1 GOP`; probe `elst` atoms and video/audio `start_time` after remuxing, and align ASS to the **actual output clip start**.
  - Export alpha-preserving overlays with `ProRes 4444`, `qtrle`, `PNG`, or `VP9` (`libvpx-vp9`), never `H.264`.
  - **BT.1702**: avoid bright flashes `> 3 flashes/s` covering `> 25%` of screen area.
  - **Delivery Manifest**: verify subtitle duration vs. video, complete `.ass` + fonts + MKV + chapters + exact `ffmpeg`/`libass` versions.
