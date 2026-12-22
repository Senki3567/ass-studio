# ASS Data Model & Lossless File Operations

## Reading by Section and `Format:`

ASS is not standard CSV. Distinguish `[Script Info]`, `[V4+ Styles]`, `[Events]`, `[Fonts]`, `[Graphics]`, and `[Aegisub Extradata]`. A `Dialogue:` line placed after `[Aegisub Extradata]` may be ignored by Aegisub even if a custom parser finds it. Insert events before the next section header—never append blindly to EOF.

Parse `Format:` independently for Styles and Events, even if a file redefines `Format:` mid-section. `Name` in the standard format corresponds to the `Actor` field in the UI. When `Text` is the final column, split at most `(num_fields - 1)` times: all remaining commas belong to `Text`. Fields before `Text` have no CSV quoting mechanism for commas; write `Effect` notes with semicolons or alternate phrasing. For layouts that cannot be split unambiguously, stop automated edits and re-read the format—never guess.

Preserve BOM, encoding, and exact newlines; never run a whole-file normalizing exporter for a single-field edit. Preserve `Comment`/`Dialogue` types, layer/event order, margins, `Actor`, `Effect`, embedded fonts, project garbage, and out-of-scope extradata. A Git LFS pointer is not an ASS file: fetch the real object before parsing or rendering.

## Styles & Overrides

Distinguish style-inherited properties from active inline overrides. When migrating an event to a shared style, compare all fields: font/family, size, primary/secondary/outline/shadow color + alpha, bold/italic/underline/strikeout, scale, spacing, angle, border style, outline, shadow, alignment, margins, and encoding. Event margins set to `0` typically inherit from the style. `BorderStyle 3` and `Encoding` have no universal override-tag equivalent across all renderers: unless proven equivalent, keep a matching style or document the limitation.

Account for `\r` and `\rStyleName` resets, post-reset tags, transforms, and per-channel alpha; prepending an override at the start of `Text` can be wiped out by a later reset. Never modify a shared style definition just to fix one sign. If a project requires style consolidation, reproduce inherited attributes via overrides/event margins and render before/after with the real font. Commented source lines must also preserve their appearance if the user re-enables them.

Identify the actual font file and internal family name—never rely on the `.ttf` filename. Watch for fallback fonts on Vietnamese diacritics, italic/bold variants, and synthetic bold. Preserve approved shapes/glyphs; text outlines used to punch holes in boxes must match the exact font, shaping, and scale of the rendered text.

## Coordinate Systems & Time Clocks

`PlayRes` is the script coordinate space; video resolution, display resolution, pixel aspect ratio (SAR), and `LayoutRes` may differ. Track all four before fitting coordinates. `\pN` scales drawing coordinates by $2^{N-1}$; `\p4` coordinates are not `\p1` pixels. Vector clips also have their own scale factor. `\an` sets the anchor for `\pos`/`\move`; `\org` sets the rotation pivot, not the text position.

ASS `Start`/`End` timestamps use centiseconds. `\move`, `\t`, and `\fad`/`\fade` take milliseconds relative to the event; standard karaoke durations (`\k`, `\kf`, `\ko`) use centiseconds. ASS colors are BGR (`&HBBGGRR&`), and alpha `00` is opaque while `FF` is transparent. `\N`, `\n`, `\h`, resets, and functional tags are not prose to strip during editing. Never strip all `{...}` braces to replace `Text` and forget to reconstruct tags.

## Extradata, Folds & Source Provenance

Preserve `[Aegisub Extradata]` along with `{=id}` or multi-ID markers. Folds are extension metadata, not a universal ASS rendering standard. Inspect existing fold examples in the project. Allocate new IDs strictly greater than both defined and referenced IDs; group IDs must also be unique. Moving blocks must preserve internal order. Verify that folds enclose the full block and sections remain valid; reordering can change stacking order when layer and time overlap, so render-verify afterward.

## Helpers

`ass_tools.py inspect` reports sections, layout, styles/fonts, event types, time spans, concurrency peaks, out-of-section event lines, and undefined extradata IDs. `patch` is strictly for field-level edits on existing events; do not use it to auto-migrate styles, folds, insert events, or rewrite tags via generic regex. Complex structural operations require a dedicated generator with matching invariant checks.

Look up tag semantics as needed: [Aegisub ASS Override Tags](https://aegisub.org/docs/latest/ass_tags/). For renderer-specific differences, read the documentation or source code of the exact target version.
