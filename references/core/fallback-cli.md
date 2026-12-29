# Headless / No-MCP Pure-Python Fallback CLI Reference

> **When to Load This File**: Load **ONLY** when native MCP apps (`hikarisub`, `photocraft`, `effectcraft`, `vectorcraft`) are unavailable (e.g., headless Linux server, CI container, Colab runtime, or minimal harness). On desktop sessions where those MCPs are connected, **always route through the optimal native MCP app first** (see [external-mcp-tools.md](external-mcp-tools.md)).

| Stage (Normally Handled by Native MCP) | Native MCP Preferred | Pure-Python Fallback CLI | Detailed Doc |
|---|---|---|---|
| **2D/Planar Motion Tracking & Span Scan** | `effectcraft` (`track.*`) · `hikarisub` (`motion.*`) | `python3 scripts/motion_track.py --frames-dir frames/ --roi x,y,w,h --mode hybrid --emit-ass tracked.ass --compact` · `studio_pipeline.py span-detect` | [typesetting-tracking.md](../typeset-motion/typesetting-tracking.md) |
| **Audio Waveform / Onset / Timing** | `hikarisub` (`audio.*`, `timing.*`, `karaoke.*`, `align.run`) | `python3 scripts/audio_timing.py waveform ep.mkv --output ep.waveform.json --compact` | [timing-practice.md](../qc-delivery/timing-practice.md) |
| **Cover Probe, Snap-Mask, Fit-Box & Burn Diagnostics** | `hikarisub` (`visual.*`, `video.{colours,ink_bounds}`, `typeset.check`, `media.burn_clip`) | `python3 scripts/sign_cover.py probe f.png --roi x,y,w,h --compact` · `reconstruct` · `snap-mask` · `libass_render.py --fit-box` · `preview-burn --diagnose` (`ruler-crop` debug only) | [visual-reasoning.md](../typeset-motion/visual-reasoning.md) |
| **Foreground Prior Masks (No PhotoCraft / EffectCraft)** | `photocraft` (`select.subject` + `refineEdge`) · `effectcraft` (`objectMatte.*` / `roto.*`) | `python3 scripts/object_clip.py segment --frames-dir frames/ --backend onnx\|grabcut\|color\|diff --lineart-first ...` | [fbf-object-clip.md](../typeset-motion/fbf-object-clip.md) |
| **Karaoke / KFX Inspection & Legacy Lua Automation** | `hikarisub` (`karaoke.*`, `effects.*`, `automation.{macros,run}`; `run_macro` plugins-only) | `python3 scripts/kfx_inspect.py karaoke.ass --compact` · `aegisub-cli` | [karaoke-design.md](../karaoke/karaoke-design.md) · [aegisub-cli.md](../karaoke/aegisub-cli.md) |
| **Font Collection & Mux Preflight** | `hikarisub` (`fonts.audit`, `fonts.collect`, `mux.*`) | `python3 scripts/font_pack.py mux-preflight ep.ass --font-dir Fonts/ --compact` | [full-scale-series-production.md](../qc-delivery/full-scale-series-production.md) |
| **Reference Subtitle Lookup** | `typesetting-subs` MCP · `huggingface` MCP | `python3 scripts/typesetting_subs.py --help` | [user-subtitle-archives.md](../localization/user-subtitle-archives.md) |

Full 29-script CLI catalog (only open first 40 lines or run `--schema --compact`): [cli-reference.md](cli-reference.md).
