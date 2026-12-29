# Complex Surface Modeling & FBF Surface Adherence (Curved, Spherical, Cloth, Skin)

## Quick-Start Hybrid 85/15 (First 40 Lines Suffice to Run)

> **Token-Saving Principle**: Scripts handle ~85% of repetitive geometric work (`keyframe-select`, MAD-based `suspect_frames` screening, compact Tier-1 rendering). The Agent spends vision/output tokens strictly on inspecting and patching **~15% genuinely off frames** via `--override-frames delta.json` (never rewrite an entire 30-frame JSON). For detailed flags → `surface_warp.py <subcmd> --schema --compact`.

```bash
# 1. Propose compact extrema keyframes (5–8 keyframes, 4–5 control_points/keyframe) + auto-flag suspect_frames:
python3 scripts/surface_warp.py auto-ribbon --frames-dir frames/ --roi x,y,w,h \
  --control-points 5 --export-spline spline_kf.json --select-keyframes --force --compact
# (Or decimate an existing ribbon/spline JSON:)
python3 scripts/surface_warp.py keyframe-select prop.json --min-keyframes 5 --max-keyframes 8 --output spline_kf.json --force --compact

# 2. Compile spline_fbf -> inspect "suspect_frames" and "zoom_audit_cmd" in --compact JSON:
python3 scripts/surface_warp.py spline-fbf spec.json --output-ass cand.ass --force --compact

# 3. 2-Tier Visual QA (Tier 1: 1–2 compact 320px-tile overview sheets -> Tier 2: 2× zoom on suspect_frames only):
python3 scripts/visual_evidence.py preview-burn cand.ass --video v.mkv --roi x,y,w,h \
  --all-unique-sheet qa_tier1.png --force --compact
# Execute the exact `zoom_audit_cmd` returned (e.g., --audit-frames 57,102 --zoom 2 --crop-out qa_zoom2x.png)

# 4. Patch ONLY drifted frames via delta JSON (2–5 frames; leaves 100% of remaining frames untouched):
python3 scripts/surface_warp.py spline-fbf spec.json --override-frames delta.json --output-ass cand_v2.ass --force --compact
```

- **Minimal `delta.json` example**: `{"frames": [{"frame_index": 57, "control_points": [[x0,y0],[x1,y1],[x2,y2],[x3,y3]], "height_px": 48.0}]}`
- **Quick Surface Routing**: 4-corner planar → `motion_studio.py quad-to-ass3d`; cylinder/sphere → `surface_warp.py project` (`cylinder`/`sphere`); cloth/scarf/curved FBF surface → **`spline_fbf` (#1 default)**; deep multi-axis folds → `mesh-track` + `adhere`. Core tools: `scripts/surface_warp.py`, `scripts/motion_studio.py`, `scripts/colab_workers/mesh_track_roto_worker.py`.

---

## 1. Surface Model Selection Decision Tree (Stage 0)

| Surface & FBF Motion Characteristics | Tier | Primary Command | Rationale |
|---|---|---|---|
| Planar, 4 perspective-tilted corners (signboard, screen, wall) | `planar_3d` | `motion_track.py --model homography` + `motion_studio.py quad-to-ass3d` | Lightest; retains native vector fonts (`\frx`/`\fry`/`\fax`) |
| Cylinder / tube / bottle / can / arm / rolled banner rotating FBF | `cylindrical_3d` | `surface_warp.py project` (`"surface": "cylinder"`) | Exact 3D projection $d=312.5$ (matches `libass`), back-face culling, supports `vector` or `per-char` |
| Sphere / ellipsoid / ball / hat / cheek / balloon with yaw/pitch/roll/squash FBF | `spherical_3d` | `surface_warp.py project` (`"surface": "sphere"`) | Preserves bi-axial curvature, supports `radius_x/y/z`, limb fade & OKLab Lambertian shading |
| Hand-keyframed 4×4 Bézier deformation (curved banner, flexing label) | `bicubic_fbf` | `surface_warp.py project` (`"surface": "bicubic_fbf"`) | Interpolates 4×4 **row-major `[row=v_idx][col=u_idx]`** grid (`[0][3]` = top-right `u=1,v=0`, `[3][0]` = bottom-left `u=0,v=1`) + adaptive Bézier subdivision |
| Arbitrary dense $N_v \times N_u$ grid (scarf/flag with local S-waves, multi-peak folds) | `dense_mesh` | `surface_warp.py project` (`"surface": "dense_mesh"`) | $O(1)$ C1 `catmull_rom` or `bilinear` interpolation over any row-major `[v][u]` grid ($N_u=16\text{–}32, N_v=2\text{–}5$); not limited to 4×4 |
| Low-DOF FBF text curve (3–5 control points/frame; text curving on dark cloth/scarf/curved sign) | `spline_fbf` | `surface_warp.py spline-fbf` (or `auto-ribbon --export-spline` → hand-fix drifted frames → `spline-fbf`) | **#1 Agent Priority**: only 3–5 control points/frame + locked `height_px`, smooth natural cubic/Bézier interpolation that never kinks letter ends, 100% hand-tunable after inspecting `all-unique-sheet` |
| Waving banner / scarf / ribbon FBF (automated proposal / dense columns) | `ribbon_fbf` | `surface_warp.py auto-ribbon` (`--export-spline`) → `surface_warp.py project` (`"surface": "ribbon_fbf"` or `"spline_fbf"`) | Use `auto-ribbon` as a **proposal generator** emitting 4–5 compact `control_points` + `endpoint_bend_deg`/`center_drift_px` flags so the Agent only edits drifted frames |
| Complex 3D body / armor / face / terrain from Depth Anything V2 or Normal Map | `depth_mesh` | `colab_bridge.py run depth-surface` (or `depth_png`) → `surface_warp.py project` (`"surface": "depth_mesh"`) | Consumes `ass-studio.surface-depth.v1` (`toward_camera_pos_z`, `nz > 0` facing camera) or local `depth_png`; auto-culls grazing/back faces (`normal_cull_cos`) & applies OKLab Lambertian shading via `dot(normal, light_dir)` |
| Skin / shoulder / lightly creased shirt without sharp folds crossing strokes | `mild_nonrigid` | `surface_warp.py mesh-track` → `surface_warp.py adhere` (`"mode": "per-char"` or `"mls_rigid"`) | Local per-grapheme Jacobian + real `fontTools` advances (or MLS rigid preserving angles/proportions without shear distortion); 5–10× lighter than `\p1` |
| Strongly billowing cloth, flags, deep folds slicing across glyph strokes (Mocha PowerMesh / Lockdown) | `severe_nonrigid` | `surface_warp.py mesh-track` (or Colab CoTracker3) → `surface_warp.py adhere` (`"mode": "delaunay"`, `"tps"`, or `"mls_rigid"`) | Piecewise-affine `delaunay` triangles (`scipy` or pure-NumPy Bowyer-Watson, dropping triangles with occluded vertices to prevent stretching across folds) / TPS / Schaefer 2006 MLS Rigid/Similarity |

> **Agent-First Balance & Scoped Automation**:
> - Use deterministic CLI tools (`auto-ribbon`, `mesh-track`) for **repetitive multi-frame mechanics** (`1s/2s/3s` cadence dedup, per-frame ribbon/grid extraction, height regularization, contact-sheet rendering)—**never** treat them as a 1-click black box.
> - **Agent owns decisions & exceptions**: run `surface_warp.py diagnose` + `sign_cover.py probe` / `studio_pipeline.py span-detect` first to pick the simplest model (keep `ruler-crop` as a debug fallback only; never force soft-cloth ribbon onto a flat 2D pan/zoom board); choose line breaks (`\N`), textured paint-over colors, `\blur`, and split segments at whip/cut jumps (`whip_jump_frames`); always inspect numeric `preview-burn --diagnose` + 2× `libass` burn-in renders instead of trusting `quality_gate = PASS`.

---

## 2. 7-Step Production Pipeline (S0 → S6)

### S0 — Automated Surface Diagnosis (`diagnose`) & Frame Extraction
1. Extract raw frames (preserving true PTS) via `scripts/video_frames.py`.
2. Run Stage-0 diagnosis to measure cel-shading flatness, texture density, non-linear motion amplitude, and anime cadence, receiving a ready-to-run command template:
   ```bash
   python3 scripts/surface_warp.py diagnose \
     --frames-dir frames/ --roi 100,80,320,180 --surface-hint auto --compact
   ```
   - Returns `routing.tier`, `routing.recommended_backend` (`local_cpu` / `alltracker_colab` / `cotracker3_colab` / `moge2_colab` / `matanyone_colab`), `routing.recommended_cadence`, `routing.shading_recommendation` (`cel-shadow` for flat anime), and `routing.command_template`.
   - If local `cv2`/`numpy` are missing, `pixel_analysis_status` stays `"UNKNOWN"` (never fake `PASS`) while still routing accurately from `--surface-hint`.

### S1 — Capture Surface Motion
- **Parametric Branch (`cylinder` / `sphere` / `bicubic_fbf` / `dense_mesh`)**:
  - Record keyframes for `center`, `yaw_deg`, `pitch_deg`, `roll_deg`, `radius` (`radius_x/y/z`), `bend`, `scale_x/y`, `grid_4x4`, or `mesh_keyframes` (shape `(Nv, Nu, 2)` row-major).
  - If the entire object also translates/zooms in 2D (camera pan/zoom), run `scripts/motion_track.py` to generate `track.json` and pass `"carrier_track_json"` to decouple carrier motion from surface rotation.
- **Curve Proposal Branch (`auto-ribbon` → hand-tuned `spline_fbf` or `ribbon_fbf`)**:
  ```bash
  python3 scripts/surface_warp.py auto-ribbon \
    --frames-dir frames/ --frames-json frames/frames.json \
    --range 0 48 --roi 120,80,640,320 \
    --mask-mode auto --extract-mode medial --trim-ends 0.06 --bridge-open-px 5 --timing-mode midpoint --cols 24 \
    --control-points 4 --export-spline spline_proposal.json \
    --height-mode regularized --max-height-ratio 1.20 \
    --paint-over --paint-over-ass patch.ass --slug curved_sign \
    --qa-sheet auto_ribbon_qa.png --distortion-heatmap --output auto_ribbon.json --force --compact
  ```
  - **Canonical Agent-First Loop for Curved/Waving Surfaces**: `auto-ribbon --export-spline spline_proposal.json` outputs a compact 4–5 control-point/frame proposal (`ass-studio.spline-fbf.v1`) with generic geometry flags (`endpoint_bend_deg`, `center_drift_px`). Compile with `surface_warp.py spline-fbf`, inspect **100% unique frames** via `visual_evidence.py preview-burn --all-unique-sheet`, manually adjust only the 3–5 control points on drifted/kinked frames, and recompile.
  - `--mask-mode`: supports `auto` (cascades `external` if `--mask-dir` is passed → `bright-cloth` → `ink-band` → `source-text`), `bright-cloth`, `ink-band`, `source-text`, and `external` (reads PNG masks or `roto_manifest.json` from SAM 2.1 / MatAnyone via `--mask-dir`).
  - `--distortion-heatmap`: color-codes ribbon segments green→yellow→red by local height deviation and draws UV reference ticks (`0, 0.25, 0.5, 0.75, 1.0`) on the QA sheet; black text header sits **ABOVE** each tile so it never obscures the top edge.
  - `--extract-mode medial` (default): extracts intrinsic medial axis (Zhang-Suen thinning + 2-pass Dijkstra geodesic + full-res normal rays); use `--extract-mode columns` only as fallback for strictly horizontal banners.
  - `--timing-mode midpoint` (default): locks frame transitions to centisecond midpoints to prevent 23.976fps rounding gaps in `libass`.
  - For curved text over busy textures, offload to Colab GPU `ocr_sr_sign_scan_worker.py --task curved-text --curved-backend deepsolo|hisam|paddle_poly` to emit `ass-studio.auto-ribbon.v1` directly.
- **Non-Rigid Mesh Branch (`mild_nonrigid` / `severe_nonrigid`)**:
  - Run the local CPU tracker with ARAP edge-length regularization + distortion heatmap QA:
    ```bash
    python3 scripts/surface_warp.py mesh-track \
      --frames-dir frames/ --roi 100,80,240,120 \
      --grid 6x6 --backend auto --smooth-window 3 --arap-iters 6 --arap-weight 0.35 \
      --cadence 2 --range 0 40 --qa-sheet mesh_qa.png --output mesh_track.json --compact
    ```
  - `--arap-iters` (Jacobi isometric/ARAP regularization, try `4–10` for billowing cloth): restores triangle edge lengths toward the reference frame without killing real motion, cutting `uv_stretch_p95` and eliminating mesh foldovers (`jacobian_inversions_total`).
  - Inspect `quality` and `quality_gate` (`PASS` / `WARN` / `FAIL` with actionable `hints`):
    - If `min_visible_ratio < 0.65`, `jacobian_inversions_total > 0`, or fast-moving flat cel-shaded cloth fails locally → escalate to Colab GPU (`mesh_track_roto_worker.py --tracker-backend alltracker|cotracker3|spatracker2` and/or `--roto-backend matanyone|sam2`).
- **3D Depth / Surface Normals Branch (`depth_mesh`)**:
  - Run Colab GPU `surface_depth_worker.py` with `--backend moge2` (estimates real FOV `intrinsics.source="moge2_estimated"` + metric 3D points + normals), `video_depth_anything` (temporally consistent video depth), `normalcrafter` (anime video normals), `lotus2`, `depth_anything_v2`, or local `external_depth_png`.
  - Enable `--temporal-stabilize global_roi` (or `auto` / `cadence_median`) to lock scale+shift on the ROI and stop depth breathing across frames; check `quality.depth_temporal_jitter_rms` and `quality.normal_temporal_jitter_deg`.

### S2 — Prepare Glyphs & Align ROI/UV Coordinates
- **Critical Trap**: `text_to_ass_shape()` emits glyphs near origin `(0, 0)`, whereas `mesh_track.json` stores `src_points` in screen coordinates `(x, y, w, h)`. Warping directly without alignment forces TPS to extrapolate far outside the control grid and shreds the letters.
- `surface_warp.py adhere` automatically maps glyphs into the mesh ROI via `"fit_mode"`:
  - `"fit"` (default): preserve aspect ratio, center-fit inside ROI (minus `padding_px`).
  - `"center"`: keep pixel size, center inside ROI.
  - `"stretch"`: stretch to exact `[x, y, w, h]` box (use when `roi` was measured tightly around original text).
  - `"none"`: preserve raw coordinates (only when `drawing` is already in screen coordinates).
- If calling `motion_studio.py tps-warp` directly, pass `"align_to_roi": "fit"` (and optionally `"src_bbox": [x, y, w, h]`).

### S3 — FBF Surface Deformation / Projection
- **Parametric Curved, Dense Mesh & 3D Depth/Normal (`cylinder` / `sphere` / `bicubic_fbf` / `dense_mesh` / `ribbon_fbf` / `depth_mesh`)**:
  ```bash
  python3 scripts/surface_warp.py project spec_ribbon.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Scarf Sign" --output report_project.json --compact
  ```
  - `render_mode: "vector"` (default): emits `\p1` with adaptive Bézier subdivision per `max_curve_err` (default `0.5 px`) and hard cap `max_cmds_per_frame <= 600`.
  - **Post-Warp Curve Compression (`"refit_bezier": true`)**: runs pure-Python Schneider (1990) cubic Bézier fitting after warping (`refit_max_err: 0.6`, `refit_cusp_deg: 35.0`), cutting `\p1` commands by 30–65% while keeping sharp corners/cusps—supported in both `project` and `adhere` (`tps`/`mls_rigid`/`mls_similarity`/`delaunay`).
  - **Unified Auto-Chunking (`auto_chunk: true`, default)**: when a long phrase exceeds `max_cmds_per_frame`, automatically splits glyphs into balanced events **preserving letter counters/holes** while warping every chunk through the **exact same surface & UV layout**.
  - For `surface: "ribbon_fbf"`, pass `"ribbon_json": "auto_ribbon.json"` directly (auto-loads cadence-deduped `start_ms..end_ms` frames), with optional `"fit_mode": "fit"`, `"v_scale": 0.72`, `"u_range": [0.06, 0.94]`, `"height_mode": "regularized"`, `"max_height_ratio": 1.18`, `"normal_mode": "perpendicular"`.
  - For `surface: "dense_mesh"`, pass `grid_mesh` or `mesh_keyframes` of shape `(Nv>=2, Nu>=2, 2)` row-major `[row=v_idx][col=u_idx]` (default `"interp": "catmull_rom"`, or `"bilinear"`).
  - For `surface: "bicubic_fbf"`, `grid_4x4` and `grid_keyframes[].grid_4x4` **must use row-major `[row=v_idx][col=u_idx]` layout**.
  - For `surface: "depth_mesh"`, pass `"depth_json"`, `"depth_frames"`, or `"depth_png"`. Default `"uv_mode": "auto"` uses **3D geodesic arc-length parameterization (`geodesic`)** when `pts_3d` exists to prevent glyph squashing on steeply curved edges, and automatically drops quads bridging depth discontinuities (`"depth_jump_thresh": 0.12`). Supports `normal_cull_cos` (default `0.10`) and OKLab Lambertian shading (`"shading": true`).
  - `render_mode: "per-char"`: keeps native font, computes per-grapheme local Jacobian (real advances via `fontTools`), auto-fades `\alpha` near the limb, and culls when `nz_cam > cull_nz_threshold` (or `nz < normal_cull_cos` for `depth_mesh`).
- **Non-Rigid Surfaces (`delaunay` / `tps` / `mls_rigid` / `mls_similarity` / `per-char`)**:
  ```bash
  python3 scripts/surface_warp.py adhere spec_adhere.json \
    --template-ass master.ass --output-ass candidate.ass \
    --fold-title "Scene 03 Cloth" --output report_adhere.json --compact
  ```
  - `mode: "delaunay"` (Mocha PowerMesh / Lockdown style): Delaunay triangulation on `src_points` (`scipy` or pure-NumPy Bowyer-Watson), piecewise-affine barycentric interpolation, skipping triangles with occluded vertices (`visibility`); emits `delaunay_stats` + `quality_gate`.
  - `mode: "mls_rigid"` (Schaefer et al., SIGGRAPH 2006) strictly preserves local distances and angles across the mesh without shearing strokes; `"mls_similarity"` allows local uniform scaling (`mls_alpha`, default `1.0`).
  - **For `spline-fbf` (`surface: "spline_fbf"`)**:
    ```bash
    python3 scripts/surface_warp.py spline-fbf spec_spline.json \
      --template-ass master.ass --output-ass candidate.ass \
      --fold-title "Curved Sign" --output report_spline.json --compact
    ```
    Requires only 3–5 `control_points` per frame/keyframe (supports keyframe interpolation, `spline_basis: "natural_cubic" | "bezier"`, `height_px` + `lock_shot_height: true`, `anchor: "center" | "left" | "right" | float`, `scale_mode: "uniform_height" | "fit_arc"`, and works in both `render_mode: "vector"` and `"per-char"`).
- Inspect full schemas before authoring specs:
  - `python3 scripts/surface_warp.py diagnose --schema --compact`
  - `python3 scripts/surface_warp.py spline-fbf --schema --compact`
  - `python3 scripts/surface_warp.py auto-ribbon --schema --compact`
  - `python3 scripts/surface_warp.py mesh-track --schema --compact`
  - `python3 scripts/surface_warp.py project --schema --compact`
  - `python3 scripts/surface_warp.py adhere --schema --compact`
  - `python3 scripts/surface_warp.py shade-fbf --schema --compact`

### S4 — FBF Lighting / Fold Shading & Anime Cel-Shadow
- **For `cylinder`/`sphere`/`depth_mesh`**: enable `"lambert_shading": true` (or `"shading": true`), `"ambient": 0.45`, `"base_color_rgb": [R, G, B]`, `"light_dir": [lx, ly, lz]` directly inside `project`.
- **For cloth/skin with frame-varying fold shadows**: run `shade-fbf` (or embed a `"fold_shading"` block in `adhere`):
  ```bash
  python3 scripts/surface_warp.py shade-fbf spec_shade.json \
    --output-ass shade.ass --output report_shade.json --compact
  ```
  - `mode: "cel-shadow"` (**recommended for flat anime**): quantizes ROI luminance into 2–3 crisp anime shadow tiers (`cel_levels: 2|3`, deterministic 1D k-means), soft-hard edge (`cel_blur: 0.6`), intersects with warped text (`shape_ops.py boolean` or `\clip` fallback), and outputs natural OKLab colors instead of muddy soft gradients.
  - `mode: "strip"`: splits into `N` vertical/horizontal strips, auto-runs `cv2.inpaint` if `text_mask_png` is supplied, modulates OKLab `L`, and merges near-identical adjacent strips.
  - `mode: "shadow-layer"`: extracts dark shadow contours per frame, intersects with `warped_drawings_by_time`, and overlays `\alpha` + `\blur`.
  - With `--compact`, `shade-fbf` omits raw `lines` from stdout (returning `line_count` and `output_ass`; full JSON written to `--output` remains intact).

### S5 — Safe ASS Export & Actor/Fold Organization
- Always write to a **candidate** file (`--output-ass`), **never** overwrite the source. With `--template-ass`, BOM, newlines, `[Script Info]` (`LayoutResX/Y`, `ScaledBorderAndShadow`), `[V4+ Styles]`, `[Fonts]`, and non-fold extradata are preserved verbatim.
- Default naming convention (compatible with Track 3 `ass_organize.py`):
  - `Actor`: `SURF:<slug>.fill` (`\p1` vector), `SURF:<slug>.char` (per-char), `SURF:<slug>.shade` (OKLab strip), `SURF:<slug>.shadow` (shadow layer).
  - Fold group: `03_SURFACE` (writes standard Aegisub `_aegi_folddata` when `ass_organize.py` is available; falls back safely to comments standalone).

### S6 — Performance & Visual QA Verification
1. Verify `libass` command budget (target `max_cmd_count <= 600`; **Vietnamese brush fonts** with rough edges and stacked diacritics easily hit 600–1,000+ cmds/frame on long strings, causing seek lag or truncation):
   - **Split by short word/phrase**: emit separate events per word/line (distinct sub-slug or layer) so each polygon stays under `600 cmds/frame`.
   - **Relax `max_curve_err`**: raise from `0.5` to `0.8–1.5 px` (especially under light `\blur`) before raising `max_cmds_per_frame`.
   - **Prefer `per-char`** whenever curvature does not crease across a glyph body.
   ```bash
   python3 scripts/libass_render.py candidate.ass --summary-stats
   python3 scripts/ass_optimize.py candidate.ass --output candidate_opt.ass --compact
   ```
2. Run Visual QA across **100% unique frames** of the shot via `visual_evidence.py preview-burn --all-unique-sheet --roi x,y,w,h --crop-out qa_all_unique.png` (or `studio_pipeline.py visual-qa` for sampled frames); fix any drifted/kinked frame directly on its `control_points` and re-burn.
3. Run `python3 scripts/ass_tools.py compare master.ass candidate.ass` to confirm zero unintended edits elsewhere.

---

## 3. Quick Common-Bug Checklist

- [ ] Missing `LayoutResX/Y` or `ScaledBorderAndShadow` in temp render script → distorted 3D perspective.
- [ ] Adaptive subdivision disabled when straight strokes cross a crease → sharp angular kinks.
- [ ] Crowded `per-char` text on curved surface missing `font` → uniform `char_advance_px` breaks kerning.
- [ ] `mesh-track` reports `jacobian_inversions_total > 0` → mesh foldover; increase `smooth_window`, tighten `fb_thresh`, or switch to Colab CoTracker3.
- [ ] `project` reports `culled_count == frame_count` → `yaw_deg` / `pitch_deg` exceeds 90° facing away from camera; check rotation sign and `cull_nz_threshold`.
- [ ] `adhere` invoked with `text` + `font` but `fit_mode: "none"` → text stays at `(0, 0)` outside the ROI.
