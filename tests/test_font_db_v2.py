#!/usr/bin/env python3
"""Unit & integration tests for Font Intelligence DB v2 (fontrec, 24-D attrs, VI craft, clustering, VLM, MCP)."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import font_db  # noqa: E402
import colab_bridge  # noqa: E402
import ass_studio_mcp  # noqa: E402
import studio_check  # noqa: E402

FONT_DB_CLI = SCRIPTS / "font_db.py"
EMBED_WORKER = SCRIPTS / "colab_embed_worker.py"
VLM_WORKER = SCRIPTS / "colab_workers" / "font_vlm_enrich_worker.py"
MANIFEST_PATH = ROOT / "models" / "fontrec" / "manifest.json"
DEJAVU_SANS = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
DEJAVU_SERIF = Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf")
DEJAVU_MONO = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")

NEW_FACES_COLUMNS = (
    "fontrec_emb_latin",
    "fontrec_emb_ja",
    "attr_vec_blob",
    "attr_vec_json",
    "anime_roles_json",
    "vi_craft_score",
    "vi_craft_flaws_json",
    "vi_craft_source",
    "style_cluster_id",
    "is_canonical_in_cluster",
)

EXPECTED_FTS_COLUMNS = [
    "face_uid",
    "family_id1",
    "cc_family_name",
    "visual_class",
    "visual_subclass",
    "visual_tags_json",
    "visual_moods_json",
    "visual_description",
    "summary_text",
]


def _make_unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    v /= np.linalg.norm(v)
    return v


def _make_silhouette(seed: int, dim: int = font_db.SIL_DIM) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(10, 250, size=dim, dtype=np.uint8)
    return arr.tobytes()


def _insert_synthetic_face(
    conn: sqlite3.Connection,
    face_uid: str,
    *,
    family: str = "SynthFont",
    subfamily: str = "Regular",
    primary_path: str | None = None,
    face_idx: int = 0,
    vi_count: int = 134,
    vi_fake_cmap: int = 0,
    vi_clip_win: int = 0,
    has_kern: int = 1,
    has_gpos_mark: int = 1,
    digits: int = 10,
    cjk_count: int = 0,
    case_behavior: str = "mixed",
    style_primary: str = "sans_humanist",
    weight_bucket: str = "regular",
    diacritic_quality: str = "crisp_separated",
    punct_flags: dict | None = None,
    anatomy: dict | None = None,
    visual_class: str = "sans",
    visual_subclass: str = "humanist-sans",
    visual_tags: list[str] | None = None,
    visual_moods: list[str] | None = None,
    visual_description: str = "Clean neutral sans typeface.",
    visual_source: str = "cc_catalog",
    anime_roles: list[str] | None = None,
    summary_text: str = "VI 134/134 clean sans",
    silhouette_blob: bytes | None = None,
    stroke_ratio: float = 0.14,
    slant_deg: float = 0.0,
    edge_roughness: float = 1.0,
    speckle_holes: float = 0.0,
    serif_flare: float = 0.0,
    tip_roundness: float = 0.3,
    pixel_o_score: float = 0.0,
    width_ratio: float = 0.78,
    baseline_jitter: float = 0.0,
    ink_components: float = 1.0,
    o_hv_contrast: float = 1.08,
    o_circularity: float = 0.88,
    mono_cv: float = 0.25,
    ink_density: float = 0.35,
    x_height_ratio: float = 0.72,
    stroke_cv: float = 0.12,
    fontrec_emb_latin: bytes | None = None,
    fontrec_emb_ja: bytes | None = None,
    dna_emb_mixed: bytes | None = None,
    attr_vec_dict: dict[str, float] | None = None,
    vi_craft_score: float | None = None,
    vi_craft_source: str | None = None,
    style_cluster_id: str | None = None,
    is_canonical_in_cluster: int | None = None,
) -> None:
    if primary_path is None:
        primary_path = str(DEJAVU_SANS) if DEJAVU_SANS.is_file() else ""
    if punct_flags is None:
        punct_flags = {"em_dash": True, "ellipsis": True, "curly_quotes": True, "percent": True}
    if anatomy is None:
        anatomy = {"a_story": "double", "g_story": "single", "O_shape": "round", "terminal_shape": "square", "stroke_modulation": "low_contrast"}
    if silhouette_blob is None:
        silhouette_blob = _make_silhouette(abs(hash(face_uid)) % (2**31))
    sha, fidx_s = (face_uid.split(":", 1) + ["0"])[:2]
    attr_blob = font_db._attr_dict_to_blob(attr_vec_dict) if attr_vec_dict is not None else None
    attr_json = json.dumps(attr_vec_dict, ensure_ascii=False) if attr_vec_dict is not None else None
    conn.execute(
        """
        INSERT INTO faces (
            face_uid, sha256, face_idx, primary_path, container_type,
            family_id1, subfamily_id2, full_name_id4, ps_name_id6, typo_family_id16, typo_subfamily_id17, all_names_json,
            vi_count, vi_status, vi_missing, has_d_stroke, has_horn, vi_fake_cmap,
            combining_count, has_gpos_mark, has_gsub_ccmp, has_kern, nfd_safe,
            ascii_upper, ascii_lower, digits, punct_count, cjk_count, legacy_encoding_hint,
            case_behavior, case_iou, win_ascent, win_descent, typo_ascender, typo_descender, upem,
            vi_ymax, vi_ymin, vi_clip_win, os2_weight, post_italic_angle, panose_json, panose_valid,
            cap_h_px, x_height_ratio, width_ratio, stroke_ratio, stroke_cv, slant_deg,
            baseline_jitter, edge_roughness, speckle_holes, ink_components, serif_flare,
            tip_roundness, o_hv_contrast, o_circularity, pixel_o_score, mono_cv, ink_density,
            silhouette_blob, style_primary, style_tags_json, weight_bucket, is_italic_measured,
            anatomy_json, diacritic_quality, use_case_roles_json, cap_scale, avg_advance_em,
            punct_flags_json, summary_text, cc_family_id, cc_family_name,
            visual_class, visual_subclass, visual_use, visual_tags_json, visual_moods_json,
            visual_defining_json, visual_description, visual_source, render_error,
            dna_emb_mixed, fontrec_emb_latin, fontrec_emb_ja,
            attr_vec_blob, attr_vec_json, anime_roles_json,
            vi_craft_score, vi_craft_flaws_json, vi_craft_source,
            style_cluster_id, is_canonical_in_cluster
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            face_uid, sha, int(face_idx), primary_path, "ttf",
            family, subfamily, f"{family} {subfamily}", family.replace(" ", ""), family, subfamily, "{}",
            vi_count, "full" if vi_count == 134 and not vi_fake_cmap else "partial", "", 1, 1, vi_fake_cmap,
            8, has_gpos_mark, 1, has_kern, 1,
            26, 26, digits, 20, cjk_count, None,
            case_behavior, 0.2, 1000, 250, 800, -200, 1000,
            950, -200, vi_clip_win, 400, 0.0, "[]", 0,
            90.0, x_height_ratio, width_ratio, stroke_ratio, stroke_cv, slant_deg,
            baseline_jitter, edge_roughness, speckle_holes, ink_components, serif_flare,
            tip_roundness, o_hv_contrast, o_circularity, pixel_o_score, mono_cv, ink_density,
            silhouette_blob, style_primary, "[]", weight_bucket, 0,
            json.dumps(anatomy), diacritic_quality, "[]", 0.72, 0.55,
            json.dumps(punct_flags), summary_text, None, None,
            visual_class, visual_subclass, "", json.dumps(visual_tags or []), json.dumps(visual_moods or []),
            "[]", visual_description, visual_source, None,
            dna_emb_mixed, fontrec_emb_latin, fontrec_emb_ja,
            attr_blob, attr_json, json.dumps(anime_roles or []),
            vi_craft_score, "[]", vi_craft_source,
            style_cluster_id, is_canonical_in_cluster,
        ),
    )


def _init_meta_stats(conn: sqlite3.Connection) -> None:
    mu = [0.0] * len(font_db.FEATURE_NAMES)
    sd = [1.0] * len(font_db.FEATURE_NAMES)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('feature_mean', ?)", (json.dumps(mu),))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('feature_std', ?)", (json.dumps(sd),))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)", (font_db.SCHEMA_VERSION,))
    conn.commit()


def _make_base_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    font_db.init_db(conn)
    _init_meta_stats(conn)
    return conn


def _capture_call(fn, *args, **kwargs) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*args, **kwargs)
    return rc, buf.getvalue()


def _load_vlm_worker_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("font_vlm_enrich_worker", str(VLM_WORKER))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_embed_worker_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("colab_embed_worker", str(EMBED_WORKER))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestFontDbV2(unittest.TestCase):
    def test_schema_migration_idempotency_fresh_and_prev2(self):
        with tempfile.TemporaryDirectory() as td:
            # Fresh DB: init_db run twice
            fresh = Path(td) / "fresh.sqlite"
            conn = sqlite3.connect(str(fresh))
            font_db.init_db(conn)
            font_db.init_db(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(faces)").fetchall()}
            for c in NEW_FACES_COLUMNS:
                self.assertIn(c, cols)
            fts_cols = [r[1] for r in conn.execute("PRAGMA table_info(faces_fts)").fetchall()]
            self.assertEqual(fts_cols, EXPECTED_FTS_COLUMNS)
            self.assertEqual(len(fts_cols), 9)
            idxs = {r[1] for r in conn.execute("PRAGMA index_list(faces)").fetchall()}
            self.assertIn("idx_faces_cluster", idxs)
            self.assertIn("idx_faces_vi_craft", idxs)
            conn.close()

            # Simulated pre-v2 DB lacking the 10 v2 columns and visual/dna columns
            prev2 = Path(td) / "prev2.sqlite"
            c2 = sqlite3.connect(str(prev2))
            c2.executescript(
                """
                CREATE TABLE faces (
                    face_uid TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    face_idx INTEGER NOT NULL,
                    primary_path TEXT NOT NULL,
                    family_id1 TEXT,
                    vi_count INTEGER,
                    vi_status TEXT,
                    vi_fake_cmap INTEGER,
                    case_behavior TEXT,
                    style_primary TEXT,
                    weight_bucket TEXT,
                    summary_text TEXT
                );
                CREATE VIRTUAL TABLE faces_fts USING fts5(
                    face_uid UNINDEXED,
                    family_id1,
                    cc_family_name,
                    visual_class,
                    visual_subclass,
                    visual_tags_json,
                    visual_moods_json,
                    visual_description,
                    summary_text
                );
                """
            )
            font_db.init_db(c2)
            font_db.init_db(c2)
            cols2 = {r[1] for r in c2.execute("PRAGMA table_info(faces)").fetchall()}
            for c in NEW_FACES_COLUMNS:
                self.assertIn(c, cols2)
            fts_cols2 = [r[1] for r in c2.execute("PRAGMA table_info(faces_fts)").fetchall()]
            self.assertEqual(fts_cols2, EXPECTED_FTS_COLUMNS)
            idxs2 = {r[1] for r in c2.execute("PRAGMA index_list(faces)").fetchall()}
            self.assertIn("idx_faces_cluster", idxs2)
            self.assertIn("idx_faces_vi_craft", idxs2)
            c2.close()

    def test_fontrec_manifest_integrity(self):
        self.assertTrue(MANIFEST_PATH.is_file())
        man = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        self.assertEqual(man["schema"], "ass-studio.model-manifest.v1")
        self.assertEqual(man["env_override"], "ASS_STUDIO_FONTREC_MODEL")
        self.assertEqual(man["default_variant"], "fp16")
        hex64 = re.compile(r"^[0-9a-f]{64}$")
        self.assertRegex(man["sha256"], hex64)
        self.assertEqual(man["filename"], "fontrec_fp16.onnx")
        self.assertEqual(man["size_bytes"], 176394892)

        variants = man["variants"]
        self.assertIn("fp16", variants)
        self.assertIn("q8", variants)
        self.assertEqual(variants["fp16"]["sha256"], man["sha256"])
        self.assertEqual(variants["fp16"]["size_bytes"], man["size_bytes"])
        self.assertRegex(variants["q8"]["sha256"], hex64)
        self.assertEqual(variants["q8"]["size_bytes"], 88989819)
        self.assertEqual(variants["q8"]["filename"], "fontrec_q8.onnx")

    def test_fontrec_windows_geometry_and_worker_parity(self):
        embed_mod = _load_embed_worker_module()

        # 1. Short horizontal image -> padded with border mean to (128, 512, 3)
        short = np.full((64, 100, 3), 210, dtype=np.uint8)
        short[10:54, 20:80] = 30
        wins_s = font_db._fontrec_windows(short)
        self.assertEqual(len(wins_s), 1)
        self.assertEqual(wins_s[0].shape, (128, 512, 3))
        self.assertEqual(wins_s[0].dtype, np.uint8)
        # Right padded area should match border mean (~210)
        self.assertGreater(float(wins_s[0][:, 400:].mean()), 200.0)
        # Worker parity (font_db uses pure-PIL LANCZOS/BICUBIC for zero-cv2; worker uses cv2)
        w_short = embed_mod._fontrec_windows(Image.fromarray(short, mode="RGB"))
        self.assertEqual(len(w_short), 1)
        self.assertEqual(wins_s[0].shape, w_short[0].shape)
        self.assertLess(float(np.abs(wins_s[0].astype(np.float32) - w_short[0].astype(np.float32)).mean()), 2.0)

        # 2. Wide image -> multiple overlapping 512px windows
        wide = np.full((128, 1200, 3), 255, dtype=np.uint8)
        wide[:, 100:200] = 0
        wide[:, 1000:1100] = 128
        wins_w = font_db._fontrec_windows(wide)
        self.assertGreaterEqual(len(wins_w), 4)
        for win in wins_w:
            self.assertEqual(win.shape, (128, 512, 3))
        w_wide = embed_mod._fontrec_windows(Image.fromarray(wide, mode="RGB"))
        self.assertEqual(len(wins_w), len(w_wide))
        self.assertLess(float(np.abs(wins_w[-1].astype(np.float32) - w_wide[-1].astype(np.float32)).mean()), 2.0)

        # 3. Tall vertical image (h > 1.4*w) -> rotated 90 deg CCW before scaling
        tall = np.full((240, 80, 3), 240, dtype=np.uint8)
        tall[:40, :] = 10  # top strip -> after 90 deg CCW rot, moves to LEFT strip
        wins_t = font_db._fontrec_windows(tall)
        self.assertEqual(len(wins_t), 1)
        self.assertEqual(wins_t[0].shape, (128, 512, 3))
        # Dark strip should now be near x=0..64, light near x=250..350
        self.assertLess(float(wins_t[0][:, :40].mean()), 60.0)
        self.assertGreater(float(wins_t[0][:, 200:300].mean()), 200.0)
        w_tall = embed_mod._fontrec_windows(Image.fromarray(tall, mode="RGB"))
        self.assertEqual(wins_t[0].shape, w_tall[0].shape)
        self.assertLess(float(np.abs(wins_t[0].astype(np.float32) - w_tall[0].astype(np.float32)).mean()), 2.0)

        # 4. 2D grayscale & RGBA accepted cleanly
        gray2d = np.full((64, 120), 180, dtype=np.uint8)
        self.assertEqual(font_db._fontrec_windows(gray2d)[0].shape, (128, 512, 3))
        rgba = np.full((64, 120, 4), 180, dtype=np.uint8)
        self.assertEqual(font_db._fontrec_windows(rgba)[0].shape, (128, 512, 3))

    def test_attr_24_names_cross_worker_equality(self):
        vlm_mod = _load_vlm_worker_module()
        self.assertEqual(len(font_db.ATTR_24_NAMES), 24)
        self.assertEqual(tuple(font_db.ATTR_24_NAMES), tuple(vlm_mod.ATTR_24_NAMES))
        self.assertEqual(tuple(font_db.ANIME_ROLE_VOCAB), tuple(vlm_mod.ANIME_ROLES))

    def test_synth_visual_description_no_caps_only_story_bug(self):
        row = {
            "style_primary": "sans_geometric",
            "weight_bucket": "bold",
            "case_behavior": "all_caps",
            "anatomy_json": json.dumps({"a_story": "caps_only", "g_story": "caps_only", "O_shape": "round", "terminal_shape": "square", "stroke_modulation": "monoline"}),
        }
        _, _, _, _, desc = font_db._synth_visual_description(row)
        self.assertNotIn("caps_only-story", desc)
        self.assertIn("uppercase-only", desc.lower())

    def test_match_image_and_match_font_fontrec_and_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_path = td_p / "fr.sqlite"
            conn = _make_base_db(db_path)

            q_vec = _make_unit_vec(512, 101)
            # Create 12 faces so min_pool = max(10, 12//4) = 10 is satisfied
            for i in range(12):
                if i == 7:
                    emb = q_vec.astype(np.float16).tobytes()
                else:
                    emb = _make_unit_vec(512, 200 + i).astype(np.float16).tobytes()
                _insert_synthetic_face(
                    conn,
                    f"aaaa{i:08d}:0",
                    family=f"TestFont{i:02d}",
                    primary_path=str(DEJAVU_SANS),
                    fontrec_emb_latin=emb,
                    vi_craft_score=85.0 if i == 7 else 60.0,
                )
            conn.commit()
            conn.close()

            crop = td_p / "probe.png"
            im = Image.new("RGB", (400, 100), (255, 255, 255))
            ft = ImageFont.truetype(str(DEJAVU_SANS), 64)
            ImageDraw.Draw(im).text((16, 16), "HELLO", fill=(0, 0, 0), font=ft)
            im.save(crop)

            # 1. match-image with mocked fontrec embedding -> picks TestFont07 #1
            args_img = argparse.Namespace(
                db=str(db_path), image=str(crop), invert=False, remote=False,
                script="latin", variant="fp16", no_fontrec=False,
                vi_only=False, no_allcaps=False, style=None,
                canonical_only=False, min_vi_craft=None, top=5,
                text=None, contact_sheet=None, verify_libass=False,
            )
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=q_vec):
                rc, out = _capture_call(font_db.cmd_match_image, args_img)
            self.assertEqual(rc, 0)
            res = json.loads(out)
            self.assertEqual(res["scoring_mode"], "fontrec_morph")
            self.assertEqual(res["candidates"][0]["family_id1"], "TestFont07")
            self.assertGreater(res["candidates"][0]["fontrec_sim"], 0.99)

            # 2. match-image with --no-fontrec -> falls back cleanly
            args_img_nofr = argparse.Namespace(**{**vars(args_img), "no_fontrec": True})
            with mock.patch.object(font_db, "_embed_image_dna", return_value=None):
                rc, out = _capture_call(font_db.cmd_match_image, args_img_nofr)
            self.assertEqual(rc, 0)
            res_fb = json.loads(out)
            self.assertEqual(res_fb["scoring_mode"], "morph_only")
            self.assertIsNone(res_fb["candidates"][0]["fontrec_sim"])

            # 3. match-image when fontrec model returns None -> fallback cleanly
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=None), \
                 mock.patch.object(font_db, "_embed_image_dna", return_value=None):
                rc, out = _capture_call(font_db.cmd_match_image, args_img)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["scoring_mode"], "morph_only")

            # 4. match-font with mocked fontrec embedding -> TestFont07 #1, neural_fontrec
            args_mf = argparse.Namespace(
                db=str(db_path), source=str(DEJAVU_SANS), face_idx=0,
                vi_mode="any", allow_allcaps=True, allow_missing_chars=False,
                exclude_self=False, keep_clones=True, style=None, nfd_safe=False,
                text=None, top=5, contact_sheet=None, verify_libass=False, remote=False,
                canonical_only=False, min_vi_craft=None,
            )
            with mock.patch.object(font_db, "_embed_font_fontrec", return_value=q_vec), \
                 mock.patch.object(font_db, "_embed_font_dna", return_value=(None, None, None)):
                rc, out = _capture_call(font_db.cmd_match_font, args_mf)
            self.assertEqual(rc, 0)
            res_mf = json.loads(out)
            self.assertEqual(res_mf["scoring_mode"], "neural_fontrec")
            self.assertEqual(res_mf["candidates"][0]["family_id1"], "TestFont07")
            self.assertGreater(res_mf["candidates"][0]["fontrec_sim"], 0.99)

            # 5. match-font fallback when fontrec unavailable
            with mock.patch.object(font_db, "_embed_font_fontrec", return_value=None), \
                 mock.patch.object(font_db, "_embed_font_dna", return_value=(None, None, None)):
                rc, out = _capture_call(font_db.cmd_match_font, args_mf)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["scoring_mode"], "morph_visual")

    def test_audit_vi_craft_flaws_bootstrap_and_vlm_preservation(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_path = td_p / "audit.sqlite"
            conn = _make_base_db(db_path)

            # Good face
            _insert_synthetic_face(conn, "good0001:0", family="GoodSans", primary_path=str(DEJAVU_SANS))
            # Flawed face: vi_clip_win=1, missing em_dash, merged_marks
            _insert_synthetic_face(
                conn,
                "bad00001:0",
                family="BadClip",
                primary_path=str(DEJAVU_SANS),
                vi_clip_win=1,
                punct_flags={"em_dash": False, "ellipsis": True, "curly_quotes": True, "percent": True},
                diacritic_quality="merged_marks:Ậ",
            )
            # Fake cmap face
            _insert_synthetic_face(conn, "fake0001:0", family="FakeFont", vi_fake_cmap=1, primary_path=str(DEJAVU_SANS))
            # Existing VLM-audited face -> must be preserved unless --force
            _insert_synthetic_face(
                conn,
                "vlm00001:0",
                family="VlmVerified",
                primary_path=str(DEJAVU_SANS),
                vi_craft_score=97.5,
                vi_craft_source="vlm",
                attr_vec_dict={k: 55.0 for k in font_db.ATTR_24_NAMES},
            )
            conn.commit()
            conn.close()

            # Direct \bord4 fusion unit check with huge dilation kernel -> flags bord4_fusion
            big_k = np.ones((29, 29), dtype=np.uint8)
            r_row = {
                "primary_path": str(DEJAVU_SANS),
                "face_idx": 0,
                "vi_count": 134,
                "vi_fake_cmap": 0,
                "vi_clip_win": 0,
                "has_kern": 1,
                "has_gpos_mark": 1,
                "digits": 10,
                "diacritic_quality": "crisp_separated",
                "punct_flags_json": json.dumps({"em_dash": True, "ellipsis": True, "curly_quotes": True, "percent": True}),
                "render_error": None,
            }
            fused_sc, fused_flaws = font_db._audit_single_vi_craft(r_row, big_k, big_k)
            self.assertTrue(any(f.startswith("bord4_fusion:") for f in fused_flaws), fused_flaws)
            self.assertLess(fused_sc, 85.0)

            # Run audit-vi-craft without --force
            args = argparse.Namespace(db=str(db_path), vi_only=False, force=False)
            rc, out = _capture_call(font_db.cmd_audit_vi_craft, args)
            self.assertEqual(rc, 0)
            rep = json.loads(out)
            self.assertEqual(rep["audited_faces"], 3)

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            rows = {r["face_uid"]: dict(r) for r in conn.execute("SELECT * FROM faces").fetchall()}
            conn.close()

            self.assertEqual(rows["fake0001:0"]["vi_craft_score"], 0.0)
            self.assertIn("fake_cmap", json.loads(rows["fake0001:0"]["vi_craft_flaws_json"]))
            bad_flaws = json.loads(rows["bad00001:0"]["vi_craft_flaws_json"])
            self.assertIn("gdi_clip_win", bad_flaws)
            self.assertIn("missing_em_dash", bad_flaws)
            self.assertLess(rows["bad00001:0"]["vi_craft_score"], rows["good0001:0"]["vi_craft_score"])
            # Heuristic attr_vec bootstrapped
            self.assertIsNotNone(rows["good0001:0"]["attr_vec_blob"])
            self.assertEqual(len(rows["good0001:0"]["attr_vec_blob"]), len(font_db.ATTR_24_NAMES) * 4)
            # VLM face untouched
            self.assertEqual(rows["vlm00001:0"]["vi_craft_source"], "vlm")
            self.assertEqual(rows["vlm00001:0"]["vi_craft_score"], 97.5)

            # Run with --force -> overwrites vlm face
            args_f = argparse.Namespace(db=str(db_path), vi_only=False, force=True)
            rc, _ = _capture_call(font_db.cmd_audit_vi_craft, args_f)
            self.assertEqual(rc, 0)
            conn = sqlite3.connect(str(db_path))
            src_after = conn.execute("SELECT vi_craft_source FROM faces WHERE face_uid='vlm00001:0'").fetchone()[0]
            conn.close()
            self.assertEqual(src_after, "heuristic")

    def test_cluster_clones_merge_and_canonical_election(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "clones.sqlite"
            conn = _make_base_db(db_path)

            sil_a = _make_silhouette(11)
            sil_b = _make_silhouette(999)
            fr_a = _make_unit_vec(512, 11).astype(np.float16).tobytes()
            fr_b = _make_unit_vec(512, 999).astype(np.float16).tobytes()

            # Clone pair: identical silhouettes & fontrec vectors; fake/non-VI vs low-craft VI vs high-craft VI
            _insert_synthetic_face(conn, "cl_nonvi:0", family="CloneNonVI", vi_count=0, vi_fake_cmap=0, vi_craft_score=99.0, silhouette_blob=sil_a, fontrec_emb_latin=fr_a)
            _insert_synthetic_face(conn, "cl_fake:0", family="CloneFake", vi_count=134, vi_fake_cmap=1, vi_craft_score=99.0, silhouette_blob=sil_a, fontrec_emb_latin=fr_a)
            _insert_synthetic_face(conn, "cl_low:0", family="CloneLow", vi_count=134, vi_fake_cmap=0, vi_craft_score=65.0, vi_clip_win=1, has_kern=0, punct_flags={"em_dash": False}, silhouette_blob=sil_a, fontrec_emb_latin=fr_a)
            _insert_synthetic_face(conn, "cl_best:0", family="CloneBest", vi_count=134, vi_fake_cmap=0, vi_craft_score=92.0, vi_clip_win=0, has_kern=1, punct_flags={"em_dash": True}, silhouette_blob=sil_a, fontrec_emb_latin=fr_a)

            # Distinct face
            _insert_synthetic_face(conn, "dist_01:0", family="DistinctFont", vi_count=134, vi_fake_cmap=0, vi_craft_score=80.0, silhouette_blob=sil_b, fontrec_emb_latin=fr_b, stroke_ratio=0.32, slant_deg=12.0)
            conn.commit()
            conn.close()

            args = argparse.Namespace(db=str(db_path), threshold_fr=0.96, threshold_dna=0.97, threshold_sil=0.985)
            rc, out = _capture_call(font_db.cmd_cluster_clones, args)
            self.assertEqual(rc, 0)
            rep = json.loads(out)
            self.assertEqual(rep["style_clusters"], 2)
            self.assertEqual(rep["multi_face_clone_clusters"], 1)
            self.assertEqual(rep["deduplicated_clones"], 3)

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            rows = {r["face_uid"]: dict(r) for r in conn.execute("SELECT face_uid, style_cluster_id, is_canonical_in_cluster FROM faces").fetchall()}
            conn.close()

            # All 4 clones share one cluster ID; DistinctFont has another
            clone_cids = {rows[u]["style_cluster_id"] for u in ("cl_nonvi:0", "cl_fake:0", "cl_low:0", "cl_best:0")}
            self.assertEqual(len(clone_cids), 1)
            self.assertNotEqual(next(iter(clone_cids)), rows["dist_01:0"]["style_cluster_id"])
            # Canonical election picks cl_best:0
            self.assertEqual(rows["cl_best:0"]["is_canonical_in_cluster"], 1)
            for u in ("cl_nonvi:0", "cl_fake:0", "cl_low:0"):
                self.assertEqual(rows[u]["is_canonical_in_cluster"], 0)
            self.assertEqual(rows["dist_01:0"]["is_canonical_in_cluster"], 1)

    def test_match_attrs_preset_partial_and_filters(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "attrs.sqlite"
            conn = _make_base_db(db_path)

            horror_vec = {k: 10.0 for k in font_db.ATTR_24_NAMES}
            horror_vec.update(font_db.ATTR_PRESETS["horror_sign"])
            dlg_vec = {k: 10.0 for k in font_db.ATTR_24_NAMES}
            dlg_vec.update(font_db.ATTR_PRESETS["dialogue_clean"])

            _insert_synthetic_face(conn, "hor_canon:0", family="HorrorCanon", attr_vec_dict=horror_vec, vi_craft_score=88.0, is_canonical_in_cluster=1)
            _insert_synthetic_face(conn, "hor_clone:0", family="HorrorClone", attr_vec_dict=horror_vec, vi_craft_score=40.0, is_canonical_in_cluster=0)
            _insert_synthetic_face(conn, "dlg_clean:0", family="DialogueClean", attr_vec_dict=dlg_vec, vi_craft_score=94.0, is_canonical_in_cluster=1)
            conn.commit()
            conn.close()

            # Preset horror_sign with --canonical-only & --min-vi-craft 70
            args_h = argparse.Namespace(
                db=str(db_path), preset="horror_sign", attrs=None,
                vi_only=True, no_allcaps=False, canonical_only=True, min_vi_craft=70.0,
                text=None, top=5, contact_sheet=None, verify_libass=False,
            )
            rc, out = _capture_call(font_db.cmd_match_attrs, args_h)
            self.assertEqual(rc, 0)
            res_h = json.loads(out)
            self.assertEqual(res_h["candidates"][0]["family_id1"], "HorrorCanon")
            fams_h = [c["family_id1"] for c in res_h["candidates"]]
            self.assertNotIn("HorrorClone", fams_h)

            # Partial attrs matching dialogue_clean
            args_d = argparse.Namespace(
                db=str(db_path), preset=None,
                attrs=json.dumps({"dialogue_readability": 96, "calm_neutral": 85, "horror_jagged": 0}),
                vi_only=True, no_allcaps=False, canonical_only=False, min_vi_craft=None,
                text=None, top=5, contact_sheet=None, verify_libass=False,
            )
            rc, out = _capture_call(font_db.cmd_match_attrs, args_d)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["candidates"][0]["family_id1"], "DialogueClean")

    def test_vi_vibe_expansion_and_anime_role_fts(self):
        # All 7 required Vietnamese phrases must expand to non-empty English/tag tokens
        phrases = ("cổ trang", "kinh dị", "truyện tranh", "dễ thương", "nét cọ", "phấn bảng", "nghiêm túc")
        for ph in phrases:
            toks = font_db._expand_vi_vibe_query(ph)
            self.assertGreaterEqual(len(toks), 3, f"Phrase {ph!r} did not expand: {toks}")
            # Must contain at least one ASCII synonym token from VI_VIBE_SYNONYMS
            self.assertTrue(any(t in font_db.VI_VIBE_SYNONYMS[ph] for t in toks), f"{ph}: {toks}")

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "vibe.sqlite"
            conn = _make_base_db(db_path)
            _insert_synthetic_face(
                conn, "role_hor:0", family="SpookySign",
                visual_tags=["horror", "jagged", "distressed"],
                visual_moods=["dark", "scary"],
                anime_roles=["horror_jagged"],
                vi_craft_score=85.0,
            )
            _insert_synthetic_face(
                conn, "role_cute:0", family="BubblePop",
                visual_tags=["cute", "rounded", "playful"],
                visual_moods=["friendly", "playful"],
                anime_roles=["cute_rounded_title"],
                vi_craft_score=90.0,
            )
            font_db._rebuild_fts(conn)
            conn.close()

            # Verify FTS search for Vietnamese vibe "kinh dị" hits SpookySign
            p = subprocess.run(
                [sys.executable, str(FONT_DB_CLI), "search", "--vibe", "kinh dị", "--db", str(db_path), "--top", "5"],
                capture_output=True, text=True, check=True,
            )
            res_v = json.loads(p.stdout)
            self.assertGreaterEqual(res_v["count"], 1)
            self.assertEqual(res_v["results"][0]["family_id1"], "SpookySign")

            # Verify --anime-role matches via FTS concat in visual_tags_json (9 cols preserved)
            p2 = subprocess.run(
                [sys.executable, str(FONT_DB_CLI), "search", "--anime-role", "cute_rounded_title", "--db", str(db_path), "--top", "5"],
                capture_output=True, text=True, check=True,
            )
            res_r = json.loads(p2.stdout)
            self.assertEqual(res_r["count"], 1)
            self.assertEqual(res_r["results"][0]["family_id1"], "BubblePop")

    def test_export_specimens_and_import_embeddings_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_path = td_p / "emb.sqlite"
            conn = _make_base_db(db_path)
            _insert_synthetic_face(conn, "lat01:0", family="LatFont", primary_path=str(DEJAVU_SANS), cjk_count=0)
            _insert_synthetic_face(conn, "cjk01:0", family="CjkFont", primary_path=str(DEJAVU_SANS), cjk_count=500)
            _insert_synthetic_face(conn, "bad01:0", family="BadVecFont", primary_path=str(DEJAVU_SANS), cjk_count=0)
            conn.commit()
            conn.close()

            spec_zip = td_p / "specimens.zip"
            args_exp = argparse.Namespace(db=str(db_path), out=str(spec_zip), vi_only=False, force=True)
            rc, out = _capture_call(font_db.cmd_export_specimens, args_exp)
            self.assertEqual(rc, 0)
            self.assertTrue(spec_zip.is_file())
            with zipfile.ZipFile(spec_zip, "r") as zf:
                man = json.loads(zf.read("manifest.json"))
                self.assertGreaterEqual(len(man), 2)
                by_uid = {m["face_uid"]: m for m in man}
                self.assertTrue(by_uid["lat01:0"]["fr"])
                self.assertEqual(by_uid["lat01:0"]["fr_ja"], [])
                # All exported fr PNGs exist in zip
                for pth in by_uid["lat01:0"]["fr"]:
                    self.assertIn(pth, zf.namelist())

            # Import embeddings with valid + malformed (zero-norm & NaN) vectors
            v_lat = _make_unit_vec(512, 7)
            v_ja = _make_unit_vec(512, 8)
            v_zero = np.zeros(512, dtype=np.float32)
            v_nan = np.full(512, np.nan, dtype=np.float32)
            npz_path = td_p / "embeddings.npz"
            np.savez(
                npz_path,
                uids=np.array(["lat01:0", "cjk01:0", "bad01:0"]),
                fontrec_latin=np.stack([v_lat, v_zero, v_nan]).astype(np.float16),
                fontrec_ja=np.stack([v_zero, v_ja, v_nan]).astype(np.float16),
            )
            args_imp = argparse.Namespace(db=str(db_path), npz=str(npz_path))
            rc, out = _capture_call(font_db.cmd_import_embeddings, args_imp)
            self.assertEqual(rc, 0)
            imp = json.loads(out)
            self.assertEqual(imp["fontrec_latin_imported"], 1)
            self.assertEqual(imp["fontrec_ja_imported"], 1)

            conn = sqlite3.connect(str(db_path))
            r_lat = conn.execute("SELECT fontrec_emb_latin, fontrec_emb_ja FROM faces WHERE face_uid='lat01:0'").fetchone()
            r_cjk = conn.execute("SELECT fontrec_emb_latin, fontrec_emb_ja FROM faces WHERE face_uid='cjk01:0'").fetchone()
            r_bad = conn.execute("SELECT fontrec_emb_latin, fontrec_emb_ja FROM faces WHERE face_uid='bad01:0'").fetchone()
            conn.close()
            self.assertIsNotNone(r_lat[0])
            self.assertEqual(len(r_lat[0]), 512 * 2)
            self.assertIsNone(r_lat[1])  # zero-norm guarded
            self.assertIsNone(r_cjk[0])  # zero-norm guarded
            self.assertIsNotNone(r_cjk[1])
            self.assertIsNone(r_bad[0])  # NaN guarded
            self.assertIsNone(r_bad[1])

    def test_export_vlm_sheets_and_import_vlm_enrichment(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_path = td_p / "vlm.sqlite"
            conn = _make_base_db(db_path)
            _insert_synthetic_face(conn, "v_ok:0", family="OkFont", primary_path=str(DEJAVU_SANS), visual_source="local_synth")
            _insert_synthetic_face(conn, "v_fake:0", family="FakeCmapFont", primary_path=str(DEJAVU_SANS), vi_fake_cmap=1, visual_source="local_synth")
            _insert_synthetic_face(conn, "v_clip:0", family="ClippedFont", primary_path=str(DEJAVU_SANS), vi_clip_win=1, visual_source="local_synth")
            conn.commit()
            conn.close()

            sheets_zip = td_p / "vlm_sheets.zip"
            args_ex = argparse.Namespace(db=str(db_path), out=str(sheets_zip), scope="weak", limit=10, force=False)
            rc, out = _capture_call(font_db.cmd_export_vlm_sheets, args_ex)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["sheets_exported"], 3)

            with zipfile.ZipFile(sheets_zip, "r") as zf:
                man = json.loads(zf.read("manifest.json"))
                self.assertEqual(len(man), 3)
                im = Image.open(io.BytesIO(zf.read(man[0]["sheet_path"])))
                self.assertEqual(im.mode, "RGB")
                self.assertEqual(im.size, (1120, 600))

            # Prepare JSONL: ok (out-of-range clamped), fake (score forced 0), clip (capped/penalized), missing uid, invalid JSON
            jsonl_p = td_p / "vlm_enrichment.jsonl"
            records = [
                json.dumps({
                    "face_uid": "v_ok:0",
                    "model": "Qwen3-VL-8B",
                    "visual_class": "sans",
                    "visual_subclass": "humanist-sans",
                    "visual_tags": ["clean-vlm-tag"],
                    "visual_moods": ["calm"],
                    "anime_roles": ["dialogue_clean"],
                    "visual_description": "UniqueVLMSentinel crisp dialogue font.",
                    "attr_vec": {"weight_visual": 150.0, "horror_jagged": -25.0, "dialogue_readability": 92.0},
                    "vi_craft_score": 120.0,
                    "vi_bord4_clean": True,
                    "vi_mark_weight_match": 0.9,
                    "vi_flaws": [],
                    "vi_audit_notes": "Clean.",
                }),
                json.dumps({
                    "face_uid": "v_fake:0",
                    "model": "Qwen3-VL-8B",
                    "vi_craft_score": 95.0,
                    "vi_bord4_clean": True,
                    "vi_flaws": [],
                    "attr_vec": {"weight_visual": 50.0},
                }),
                json.dumps({
                    "face_uid": "v_clip:0",
                    "model": "Qwen3-VL-8B",
                    "vi_craft_score": 92.0,
                    "vi_bord4_clean": False,
                    "vi_flaws": [],
                    "attr_vec": {"weight_visual": 50.0},
                }),
                json.dumps({"face_uid": "missing_uid:0", "vi_craft_score": 80.0}),
                "{not valid json",
            ]
            jsonl_p.write_text("\n".join(records) + "\n", encoding="utf-8")

            args_im = argparse.Namespace(db=str(db_path), jsonl=str(jsonl_p))
            rc, out = _capture_call(font_db.cmd_import_vlm_enrichment, args_im)
            self.assertEqual(rc, 0)
            imp = json.loads(out)
            self.assertEqual(imp["imported"], 3)
            self.assertEqual(imp["skipped_missing_uid"], 1)
            self.assertEqual(imp["skipped_invalid"], 1)

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            rows = {r["face_uid"]: dict(r) for r in conn.execute("SELECT * FROM faces").fetchall()}
            fts_hit = conn.execute("SELECT face_uid FROM faces_fts WHERE faces_fts MATCH 'UniqueVLMSentinel'").fetchall()
            conn.close()

            # Clamping 0..100 verified
            ok_attr = json.loads(rows["v_ok:0"]["attr_vec_json"])
            self.assertEqual(ok_attr["weight_visual"], 100.0)
            self.assertEqual(ok_attr["horror_jagged"], 0.0)
            self.assertEqual(rows["v_ok:0"]["vi_craft_score"], 100.0)
            self.assertEqual(rows["v_ok:0"]["vi_craft_source"], "vlm")
            # Hard penalties preserved
            self.assertEqual(rows["v_fake:0"]["vi_craft_score"], 0.0)
            self.assertIn("fake_cmap", json.loads(rows["v_fake:0"]["vi_craft_flaws_json"]))
            self.assertLessEqual(rows["v_clip:0"]["vi_craft_score"], 75.0)
            clip_flaws = json.loads(rows["v_clip:0"]["vi_craft_flaws_json"])
            self.assertIn("gdi_clip_win", clip_flaws)
            self.assertIn("bord4_fusion:vlm", clip_flaws)
            # FTS rebuilt
            self.assertEqual([r[0] for r in fts_hit], ["v_ok:0"])

    def test_colab_workers_cli_json_extraction_and_bridge(self):
        # 1. Zero heavy top-level imports in colab_embed_worker.py & font_vlm_enrich_worker.py
        probe = (
            "import sys; sys.path.insert(0, 'scripts'); "
            "import colab_embed_worker; "
            "import importlib.util; "
            "s=importlib.util.spec_from_file_location('vw', 'scripts/colab_workers/font_vlm_enrich_worker.py'); "
            "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
            "bad=[k for k in ('torch','transformers','vllm','onnxruntime','google.genai') if k in sys.modules]; "
            "assert not bad, bad; print('CLEAN')"
        )
        p_imp = subprocess.run([sys.executable, "-c", probe], cwd=str(ROOT), capture_output=True, text=True, check=True)
        self.assertEqual(p_imp.stdout.strip(), "CLEAN")

        # 2. --help & --schema for both workers
        for script in (EMBED_WORKER, VLM_WORKER):
            p_h = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, check=True)
            self.assertIn("--schema", p_h.stdout)
            p_s = subprocess.run([sys.executable, str(script), "--schema"], capture_output=True, text=True, check=True)
            sj = json.loads(p_s.stdout)
            self.assertEqual(sj["schema"], "ass-studio.cli-schema.v1")

        # 3. VLM JSON extraction: <think> tags, code fences, decoy braces, clamping, role filtering
        vlm = _load_vlm_worker_module()
        payload = {
            "visual_class": "Display",
            "visual_subclass": "Brush",
            "visual_tags": ["Brush", "brush", "Dry"],
            "visual_moods": ["Intense"],
            "anime_roles": ["brush_action", "invalid_role_xyz"],
            "visual_description": "  Bold  brush  strokes.  ",
            "attr_vec": {k: (150.0 if i == 0 else (-10.0 if i == 1 else 50.0)) for i, k in enumerate(vlm.ATTR_24_NAMES)},
            "vi_craft_score": 140.0,
            "vi_bord4_clean": "true",
            "vi_mark_weight_match": 1.8,
            "vi_flaws": ["none", "NONE"],
            "vi_audit_notes": "Ok",
        }
        noisy = (
            "<think>Maybe {decoy: 1} and {invalid json here}</think>\n"
            "Note {not json} prefix.\n```json\n"
            + json.dumps(payload)
            + "\n```\nTrailing {another: decoy}."
        )
        parsed = vlm.parse_and_validate_enrichment(noisy, face_uid="u1:0", model="test-vlm")
        self.assertEqual(parsed["attr_vec"][vlm.ATTR_24_NAMES[0]], 100.0)
        self.assertEqual(parsed["attr_vec"][vlm.ATTR_24_NAMES[1]], 0.0)
        self.assertEqual(parsed["vi_craft_score"], 100.0)
        self.assertEqual(parsed["vi_mark_weight_match"], 1.0)
        self.assertTrue(parsed["vi_bord4_clean"])
        self.assertEqual(parsed["anime_roles"], ["brush_action"])
        self.assertEqual(parsed["visual_tags"], ["brush", "dry"])
        self.assertEqual(parsed["visual_description"], "Bold brush strokes.")

        # 4. --resume trailing-newline guard
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            zpath = td_p / "sheets.zip"
            im = Image.new("RGB", (64, 64), (255, 255, 255))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("vlm/0.png", buf.getvalue())
                zf.writestr("vlm/1.png", buf.getvalue())
                zf.writestr("manifest.json", json.dumps([
                    {"idx": 0, "face_uid": "done:0", "sheet_path": "vlm/0.png"},
                    {"idx": 1, "face_uid": "todo:0", "sheet_path": "vlm/1.png"},
                ]))
            out_j = td_p / "out.jsonl"
            # Intentionally omit trailing newline
            out_j.write_text(json.dumps({"face_uid": "done:0", "model": "m"}), encoding="utf-8")

            class _FakeBackend:
                def __init__(self, *a, **kw):
                    pass
                def generate_batch(self, items):
                    return [json.dumps(payload)] * len(items)

            with mock.patch.object(vlm, "_TransformersBackend", _FakeBackend), \
                 contextlib.redirect_stdout(io.StringIO()):
                rc = vlm.main([str(zpath), str(out_j), "--backend", "transformers", "--resume", "--compact"])
            self.assertEqual(rc, 0)
            lines = out_j.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0])["face_uid"], "done:0")
            self.assertEqual(json.loads(lines[1])["face_uid"], "todo:0")

        # 5. colab_bridge.py run font-vlm --dry-run
        self.assertIn("font-vlm", colab_bridge.WORKER_REGISTRY)
        p_br = subprocess.run(
            [sys.executable, str(SCRIPTS / "colab_bridge.py"), "run", "font-vlm", "--dry-run", "--compact", "--", "sheets.zip", "out.jsonl"],
            capture_output=True, text=True, check=True,
        )
        br_j = json.loads(p_br.stdout)
        self.assertTrue(br_j["dry_run"])
        self.assertEqual(br_j["worker"], "font-vlm")
        self.assertEqual(br_j["forwarded_args"], ["sheets.zip", "out.jsonl"])

    def test_mcp_and_studio_check_registration(self):
        self.assertIn("match_attrs", ass_studio_mcp.TOOL_CATALOG["ass_font"]["actions"])
        self.assertIn("run_font_vlm", ass_studio_mcp.TOOL_CATALOG["ass_colab"]["actions"])
        err = json.loads(ass_studio_mcp.dispatch_ass_font("match_attrs"))
        self.assertFalse(err["ok"])
        self.assertEqual(err["error"]["code"], "missing_arg")

        env = studio_check.inspect_environment(probe=False)
        self.assertIn("font_assets", env)
        self.assertIn("fontrec_onnx", env["font_assets"])
        self.assertIn("available", env["font_assets"]["fontrec_onnx"])
        self.assertIn("manifest_available", env["font_assets"]["fontrec_onnx"])

    def test_audit_fixes_ja_pool_text_filter_flaws_and_notebook_parity(self):
        # 1. Notebook embedded worker parity check
        nb_p = ROOT / "scripts" / "colab_workers" / "ass_studio_font_db_v2.ipynb"
        nb = json.loads(nb_p.read_text(encoding="utf-8"))
        vlm_disk = (SCRIPTS / "colab_workers" / "font_vlm_enrich_worker.py").read_text(encoding="utf-8")
        emb_disk = (SCRIPTS / "colab_embed_worker.py").read_text(encoding="utf-8")
        checked = set()
        for c in nb["cells"]:
            if c["cell_type"] == "code":
                src = "".join(c["source"])
                if src.startswith("%%writefile /content/font_vlm_enrich_worker.py\n"):
                    self.assertEqual(src.split("\n", 1)[1], vlm_disk)
                    checked.add("vlm")
                elif src.startswith("%%writefile /content/colab_embed_worker.py\n"):
                    self.assertEqual(src.split("\n", 1)[1], emb_disk)
                    checked.add("embed")
        self.assertEqual(checked, {"vlm", "embed"})

        # 2. Sparse --script ja fontrec pool (<25% of rows), --text filter, and vi_craft_flaws exposure
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "sparse_ja.sqlite"
            conn = sqlite3.connect(str(db_p))
            font_db.init_db(conn)
            q_ja = np.zeros(512, dtype=np.float32)
            q_ja[7] = 1.0
            other_ja = np.zeros(512, dtype=np.float32)
            other_ja[9] = 1.0
            for i in range(24):
                _insert_synthetic_face(
                    conn,
                    f"lat_{i}:0",
                    family=f"LatinFont{i}",
                    primary_path=f"/fake/lat_{i}.ttf",
                    fontrec_emb_latin=_make_unit_vec(512, 100 + i).astype(np.float16).tobytes(),
                    vi_craft_score=80.0,
                )
            _insert_synthetic_face(
                conn,
                "ja_target:0",
                family="JaTargetFont",
                primary_path="/fake/ja_target.ttf",
                fontrec_emb_ja=q_ja.astype(np.float16).tobytes(),
                vi_craft_score=88.0,
            )
            _insert_synthetic_face(
                conn,
                "ja_other:0",
                family="JaOtherFont",
                primary_path="/fake/ja_other.ttf",
                fontrec_emb_ja=other_ja.astype(np.float16).tobytes(),
                vi_craft_score=88.0,
            )
            conn.execute(
                "UPDATE faces SET vi_craft_flaws_json=? WHERE face_uid=?",
                (json.dumps(["demo_stamp_test"]), "ja_target:0"),
            )
            conn.commit()
            font_db._refresh_feature_stats(conn)
            conn.close()

            probe_img = td_p / "ja_probe.png"
            im = Image.new("RGB", (320, 96), (255, 255, 255))
            ImageDraw.Draw(im).rectangle([20, 20, 300, 76], fill=(20, 20, 20))
            im.save(probe_img)

            args_ja = argparse.Namespace(
                image=str(probe_img), db=str(db_p), invert=False, vi_only=True,
                no_allcaps=False, style=None, top=5, text=None, contact_sheet=None,
                verify_libass=False, remote=False, script="ja", variant="fp16",
                canonical_only=False, min_vi_craft=None, no_fontrec=False,
            )
            buf = io.StringIO()
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=q_ja), \
                 contextlib.redirect_stdout(buf):
                rc = font_db.cmd_match_image(args_ja)
            self.assertEqual(rc, 0)
            out_ja = json.loads(buf.getvalue())
            self.assertEqual(out_ja["scoring_mode"], "fontrec_morph")
            self.assertEqual(len(out_ja["candidates"]), 2)
            self.assertEqual(out_ja["candidates"][0]["face_uid"], "ja_target:0")
            self.assertEqual(out_ja["candidates"][0]["vi_craft_flaws"], ["demo_stamp_test"])

            # --text filtering on match-image skips missing glyph font first
            args_txt = argparse.Namespace(
                image=str(probe_img), db=str(db_p), invert=False, vi_only=True,
                no_allcaps=False, style=None, top=1, text="Đêm — thử", contact_sheet=None,
                verify_libass=False, remote=False, script="ja", variant="fp16",
                canonical_only=False, min_vi_craft=None, no_fontrec=False,
            )
            def _fake_check(path_str, face_idx, text):
                return ["—"] if "ja_target" in path_str else []

            buf2 = io.StringIO()
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=q_ja), \
                 mock.patch.object(font_db, "_check_text_in_tt", side_effect=_fake_check), \
                 contextlib.redirect_stdout(buf2):
                rc2 = font_db.cmd_match_image(args_txt)
            self.assertEqual(rc2, 0)
            out_txt = json.loads(buf2.getvalue())
            self.assertEqual(out_txt["candidates"][0]["face_uid"], "ja_other:0")
            self.assertEqual(out_txt["candidates"][0]["missing_text_chars"], [])

            # match-attrs also exposes vi_craft_flaws
            args_ma = argparse.Namespace(
                attrs='{"weight_visual": 50}', preset=None, db=str(db_p), vi_only=True,
                no_allcaps=False, canonical_only=False, min_vi_craft=None,
                text=None, top=5, contact_sheet=None, verify_libass=False,
            )
            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc3 = font_db.cmd_match_attrs(args_ma)
            self.assertEqual(rc3, 0)
            out_ma = json.loads(buf3.getvalue())
            self.assertTrue(all("vi_craft_flaws" in c for c in out_ma["candidates"]))

    def test_multi_root_vault_offline_safety_and_hybrid_semantic(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sys_dir = td_p / "sys_fonts"
            vault_dir = td_p / "FontVault"
            vf_dir = vault_dir / "vietfont-vn" / "demo-sans"
            sys_dir.mkdir(parents=True)
            vf_dir.mkdir(parents=True)
            shutil.copy2(DEJAVU_SANS, sys_dir / "SysDeja.ttf")
            shutil.copy2(DEJAVU_SERIF, vf_dir / "VaultSerif.ttf")
            db_p = td_p / "vault.sqlite"

            # 1. Index system dir first
            rc1, _ = _capture_call(
                font_db.cmd_index,
                argparse.Namespace(
                    font_dir=[str(sys_dir)], include_system=False, append=False,
                    source_root="system", db=str(db_p), workers=1, rebuild=False,
                ),
            )
            self.assertEqual(rc1, 0)

            # 2. Index vault dir with --append -> preserves system faces, tags vault source_root
            rc2, _ = _capture_call(
                font_db.cmd_index,
                argparse.Namespace(
                    font_dir=[str(vault_dir)], include_system=False, append=True,
                    source_root=None, db=str(db_p), workers=1, rebuild=False,
                ),
            )
            self.assertEqual(rc2, 0)

            # 3. Re-index ONLY sys_dir WITHOUT --append -> scoped pruning MUST NOT wipe vault faces!
            rc3, _ = _capture_call(
                font_db.cmd_index,
                argparse.Namespace(
                    font_dir=[str(sys_dir)], include_system=False, append=False,
                    source_root="system", db=str(db_p), workers=1, rebuild=False,
                ),
            )
            self.assertEqual(rc3, 0)

            conn = sqlite3.connect(str(db_p))
            roots = dict(conn.execute("SELECT source_root, COUNT(*) FROM faces GROUP BY source_root").fetchall())
            self.assertEqual(roots.get("system"), 1)
            self.assertEqual(roots.get("vault:vietfont-vn"), 1)

            # 4. Simulate license metadata populated on vault face (external tool / enrichment)
            conn.execute(
                "UPDATE faces SET license = ? WHERE source_root = 'vault:vietfont-vn'",
                ("OFL-1.1",),
            )
            conn.commit()
            conn.close()

            # 5. Test --source-root, --license, and offline-drive safety (--available-only)
            rc_s1, out_s1 = _capture_call(
                font_db.cmd_search,
                argparse.Namespace(
                    db=str(db_p), style=None, tag=None, a_story=None, g_story=None,
                    role=None, anime_role=None, require_em_dash=False, crisp_diacritics=False,
                    weight=None, slant="any", vi_only=False, no_allcaps=False, nfd_safe=False,
                    canonical_only=False, min_vi_craft=None, min_roughness=None, max_roughness=None,
                    vibe=None, mood=None, cc_tag=None, subclass=None, query=None, text=None,
                    source_root="vault:vietfont-vn", license="OFL", available_only=True,
                    no_semantic=True, download_text_model=False, top=10, contact_sheet=None, verify_libass=False,
                ),
            )
            self.assertEqual(rc_s1, 0)
            res_s1 = json.loads(out_s1)
            self.assertEqual(res_s1["count"], 1)
            self.assertEqual(res_s1["results"][0]["source_root"], "vault:vietfont-vn")
            self.assertEqual(res_s1["results"][0]["license"], "OFL-1.1")
            self.assertTrue(res_s1["results"][0]["file_available"])

            # 6. Simulate unplugged External drive -> file_available=False, no crash on --text, filtered by --available-only
            shutil.rmtree(vault_dir)
            rc_off, out_off = _capture_call(
                font_db.cmd_search,
                argparse.Namespace(
                    db=str(db_p), style=None, tag=None, a_story=None, g_story=None,
                    role=None, anime_role=None, require_em_dash=False, crisp_diacritics=False,
                    weight=None, slant="any", vi_only=False, no_allcaps=False, nfd_safe=False,
                    canonical_only=False, min_vi_craft=None, min_roughness=None, max_roughness=None,
                    vibe=None, mood=None, cc_tag=None, subclass=None, query=None, text="ABC",
                    source_root="vault", license=None, available_only=False,
                    no_semantic=True, download_text_model=False, top=10, contact_sheet=None, verify_libass=False,
                ),
            )
            self.assertEqual(rc_off, 0)
            self.assertFalse(json.loads(out_off)["results"][0]["file_available"])

            rc_av, out_av = _capture_call(
                font_db.cmd_search,
                argparse.Namespace(
                    db=str(db_p), style=None, tag=None, a_story=None, g_story=None,
                    role=None, anime_role=None, require_em_dash=False, crisp_diacritics=False,
                    weight=None, slant="any", vi_only=False, no_allcaps=False, nfd_safe=False,
                    canonical_only=False, min_vi_craft=None, min_roughness=None, max_roughness=None,
                    vibe=None, mood=None, cc_tag=None, subclass=None, query=None, text=None,
                    source_root="vault", license=None, available_only=True,
                    no_semantic=True, download_text_model=False, top=10, contact_sheet=None, verify_libass=False,
                ),
            )
            self.assertEqual(rc_av, 0)
            self.assertEqual(json.loads(out_av)["count"], 0)

            # 8. Hybrid Granite semantic vibe search (mocked 384-D vector)
            conn = sqlite3.connect(str(db_p))
            uids = [r[0] for r in conn.execute("SELECT face_uid FROM faces ORDER BY source_root").fetchall()]
            v_a = _make_unit_vec(384, 51)
            v_b = _make_unit_vec(384, 99)
            conn.execute("UPDATE faces SET text_emb=? WHERE face_uid=?", (v_a.astype(np.float16).tobytes(), uids[0]))
            conn.execute("UPDATE faces SET text_emb=? WHERE face_uid=?", (v_b.astype(np.float16).tobytes(), uids[1]))
            conn.commit()
            conn.close()

            with mock.patch.object(font_db, "_embed_text_granite", return_value=v_b):
                rc_sem, out_sem = _capture_call(
                    font_db.cmd_search,
                    argparse.Namespace(
                        db=str(db_p), style=None, tag=None, a_story=None, g_story=None,
                        role=None, anime_role=None, require_em_dash=False, crisp_diacritics=False,
                        weight=None, slant="any", vi_only=False, no_allcaps=False, nfd_safe=False,
                        canonical_only=False, min_vi_craft=None, min_roughness=None, max_roughness=None,
                        vibe="unseen semantic query xyz", mood=None, cc_tag=None, subclass=None, query=None, text=None,
                        source_root=None, license=None, available_only=False,
                        no_semantic=False, download_text_model=False, top=5, contact_sheet=None, verify_libass=False,
                    ),
                )
            self.assertEqual(rc_sem, 0)
            res_sem = json.loads(out_sem)
            self.assertEqual(res_sem["vibe_mode"], "granite_semantic")
            self.assertEqual(res_sem["results"][0]["face_uid"], uids[1])
            self.assertGreater(res_sem["results"][0]["text_sim"], 0.99)

    def test_enrich_cc_preserves_vlm_descriptions(self):
        with tempfile.TemporaryDirectory() as td:
            db_p = Path(td) / "vlm_guard.sqlite"
            conn = _make_base_db(db_p)
            _insert_synthetic_face(
                conn,
                "vlm_keep:0",
                family="VlmProtectedFont",
                visual_source="vlm:gemini-agent-native",
                visual_description="Hand-audited VLM description that must survive enrich-cc.",
                vi_craft_source="vlm",
            )
            _insert_synthetic_face(
                conn,
                "non_vlm:0",
                family="PlainSynthFont",
                visual_source="local_synth",
                visual_description="Old synth description.",
                vi_craft_source="heuristic",
            )
            conn.commit()
            conn.close()

            class _FakeCCClient:
                def __init__(self, *a, **kw):
                    pass

                def lookup_hashes(self, shas, paths_limit=1):
                    return [
                        {
                            "hash": "vlm_keep",
                            "files": [{"faces": [{"family": {"id": 42, "name": "CC Override"}}]}],
                        }
                    ]

                def get_families_batch(self, fids, workers=4):
                    return {
                        42: {
                            "id": 42,
                            "name": "CC Override",
                            "tags": {
                                "classification": "serif",
                                "subclass": "old-style",
                                "use": "text",
                                "tags": ["cc-tag"],
                                "moods": ["formal"],
                                "defining": ["serif"],
                                "description": "Should NEVER overwrite VLM.",
                            },
                        }
                    }

            personal_dir = Path(os.environ.get("ASS_STUDIO_PERSONAL_DIR", str(Path.home() / ".local" / "share" / "ass-studio" / "personal")))
            fake_mod = type(sys)("typesetting_fonts")
            fake_mod.TypesettingFontsClient = _FakeCCClient

            args = argparse.Namespace(
                db=str(db_p), password=None, workers=1, skip_name_lookup=True, max_name_queries=0
            )
            with mock.patch.dict(sys.modules, {"typesetting_fonts": fake_mod}):
                rc, out = _capture_call(font_db.cmd_enrich_cc, args)
            self.assertEqual(rc, 0)
            rep = json.loads(out)
            self.assertEqual(rep["enrichment_sources"].get("vlm_preserved"), 1)

            conn = sqlite3.connect(str(db_p))
            conn.row_factory = sqlite3.Row
            rows = {r["face_uid"]: dict(r) for r in conn.execute("SELECT * FROM faces").fetchall()}
            conn.close()

            self.assertEqual(rows["vlm_keep:0"]["visual_source"], "vlm:gemini-agent-native")
            self.assertEqual(
                rows["vlm_keep:0"]["visual_description"],
                "Hand-audited VLM description that must survive enrich-cc.",
            )
            self.assertEqual(rows["non_vlm:0"]["visual_source"], "local_synth")

    def test_missing_embedding_never_beats_real_fontrec_match(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "partial_fr.sqlite"
            conn = _make_base_db(db_p)

            q_vec = _make_unit_vec(512, 77)
            # 12 fonts with fontrec (1 real match at sim ~0.42, 11 orthogonal ~0.0)
            orth = _make_unit_vec(512, 88)
            orth = orth - float(orth @ q_vec) * q_vec
            orth /= np.linalg.norm(orth)
            mid_vec = 0.42 * q_vec + float(np.sqrt(1.0 - 0.42**2)) * orth
            mid_vec /= np.linalg.norm(mid_vec)

            _insert_synthetic_face(
                conn, "real_match:0", family="RealVaultMatch",
                fontrec_emb_latin=mid_vec.astype(np.float16).tobytes(),
                stroke_ratio=0.35, edge_roughness=1.9, vi_craft_score=80.0,
            )
            for i in range(11):
                _insert_synthetic_face(
                    conn, f"other_{i}:0", family=f"OtherFont{i}",
                    fontrec_emb_latin=_make_unit_vec(512, 200 + i).astype(np.float16).tobytes(),
                    vi_craft_score=80.0,
                )
            # 12 unembedded fonts (fontrec=None) with tiny morph distance
            for i in range(12):
                _insert_synthetic_face(
                    conn, f"unemb_{i}:0", family=f"UnembeddedFont{i}",
                    fontrec_emb_latin=None, vi_craft_score=95.0,
                )
            conn.commit()
            font_db._refresh_feature_stats(conn)
            conn.close()

            probe_img = td_p / "probe.png"
            im = Image.new("RGB", (320, 96), (255, 255, 255))
            ImageDraw.Draw(im).rectangle([20, 20, 300, 76], fill=(20, 20, 20))
            im.save(probe_img)

            args = argparse.Namespace(
                image=str(probe_img), db=str(db_p), invert=False, vi_only=True,
                no_allcaps=False, style=None, top=5, text=None, contact_sheet=None,
                verify_libass=False, remote=False, script="latin", variant="fp16",
                canonical_only=False, min_vi_craft=None, no_fontrec=False,
                source_root=None, license=None, available_only=False,
            )
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=q_vec):
                rc, out = _capture_call(font_db.cmd_match_image, args)
            self.assertEqual(rc, 0)
            res = json.loads(out)
            self.assertEqual(res["scoring_mode"], "fontrec_morph")
            self.assertEqual(res["candidates"][0]["family_id1"], "RealVaultMatch")
            self.assertIsNotNone(res["candidates"][0]["fontrec_sim"])
            self.assertEqual(res["candidates"][0]["ass_fontname"], "RealVaultMatch")
            self.assertIn("embedding_coverage", res)
            self.assertEqual(res["embedding_coverage"]["missing_fontrec"], 12)
            self.assertIsNotNone(res["embedding_coverage"]["warning"])

    def test_match_glyphs_accented_strip_and_zero_cv2(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "glyphs.sqlite"
            conn = _make_base_db(db_p)

            # Build real 12x12 silhouette for DEJAVU_SANS and a distinct one for DEJAVU_SERIF
            f_sans = font_db._extract_from_external_font(DEJAVU_SANS, 0)
            f_serif = font_db._extract_from_external_font(DEJAVU_SERIF, 0)
            _insert_synthetic_face(
                conn, "sans_g:0", family="DejaSansTarget", primary_path=str(DEJAVU_SANS),
                silhouette_blob=f_sans["silhouette_blob"], vi_craft_score=90.0,
            )
            _insert_synthetic_face(
                conn, "serif_g:0", family="DejaSerifOther", primary_path=str(DEJAVU_SERIF),
                silhouette_blob=f_serif["silhouette_blob"], vi_craft_score=90.0,
            )
            conn.commit()
            conn.close()

            # Render Vietnamese accented 'ế' from DEJAVU_SANS (auto-maps to slot 'e' + largest-CC strips diacritics)
            ft = ImageFont.truetype(str(DEJAVU_SANS), 96)
            g_e = td_p / "glyph_e_hat.png"
            im_e = Image.new("L", (160, 180), 255)
            ImageDraw.Draw(im_e).text((30, 30), "ế", fill=0, font=ft)
            im_e.save(g_e)

            g_g = td_p / "glyph_G.png"
            im_g = Image.new("L", (160, 180), 255)
            ImageDraw.Draw(im_g).text((30, 30), "G", fill=0, font=ft)
            im_g.save(g_g)

            args = argparse.Namespace(
                db=str(db_p), glyph=[f"ế={g_e}", f"G={g_g}"], invert=False, strip_diacritics=True,
                vi_only=True, canonical_only=False, min_vi_craft=None, source_root=None,
                license=None, available_only=False, style=None, text=None, top=5,
                contact_sheet=None, verify_libass=False,
            )
            with mock.patch.object(font_db, "cv2", None):
                rc, out = _capture_call(font_db.cmd_match_glyphs, args)
            self.assertEqual(rc, 0)
            res = json.loads(out)
            self.assertEqual(res["scoring_mode"], "silhouette_slots")
            self.assertEqual(res["faces_searched"], 2)
            self.assertEqual(res["candidates"][0]["family_id1"], "DejaSansTarget")
            self.assertEqual(res["candidates"][0]["ass_fontname"], "DejaSansTarget")
            self.assertGreater(res["candidates"][0]["iou"], 0.70)

    def test_preprocess_fontrec_image_crop_rotate_color_threshold_invert(self):
        # 1. Crop (tuple + string + safe clamping)
        base = np.full((100, 200, 3), 220, dtype=np.uint8)
        base[20:60, 40:120] = (10, 20, 30)
        c1 = font_db._preprocess_fontrec_image(base, crop=(40, 20, 80, 40))
        self.assertEqual(c1.shape, (40, 80, 3))
        self.assertEqual(tuple(c1[0, 0]), (10, 20, 30))
        c2 = font_db._preprocess_fontrec_image(base, crop="-10, 90, 500, 500")
        self.assertEqual(c2.shape, (10, 200, 3))
        with self.assertRaises(ValueError):
            font_db._preprocess_fontrec_image(base, crop="10,10,0,20")

        # 2. Rotation (expand=True, border-mean fill, safe huge-canvas guard)
        bar = np.full((40, 120, 3), 200, dtype=np.uint8)
        bar[15:25, 10:110] = 20
        rot = font_db._preprocess_fontrec_image(bar, rotate_deg=90.0)
        self.assertEqual(rot.shape[:2], (120, 40))
        # Border fill stays ~200
        rot45 = font_db._preprocess_fontrec_image(bar, rotate_deg=45.0)
        self.assertGreater(rot45.shape[0], 40)
        self.assertGreater(float(rot45[0, 0, 0]), 180.0)
        # Absurdly huge rotated canvas rejected safely
        huge = np.zeros((7000, 7000, 3), dtype=np.uint8)
        with self.assertRaises(ValueError):
            font_db._preprocess_fontrec_image(huge, rotate_deg=45.0)

        # 3. Color-key isolation: exact Euclidean RGB distance sqrt((dr^2+dg^2+db^2)/3) <= color_range
        # Target #FF0000 = (255, 0, 0), range=35.0
        # Pixel A (255, 30, 30) -> sqrt((0 + 900 + 900)/3) = sqrt(600) = 24.49 <= 35 -> black 0
        # Pixel B (200, 50, 50) -> sqrt((3025 + 2500 + 2500)/3) = 51.72 > 35 -> white 255
        img_col = np.full((20, 20, 3), (200, 50, 50), dtype=np.uint8)
        img_col[5:15, 5:15] = (255, 30, 30)
        iso = font_db._preprocess_fontrec_image(img_col, color_hex="#FF0000", color_range=35.0)
        self.assertEqual(tuple(iso[10, 10]), (0, 0, 0))
        self.assertEqual(tuple(iso[0, 0]), (255, 255, 255))
        # Also supports no-# hex
        iso2 = font_db._preprocess_fontrec_image(img_col, color_hex="ff0000", color_range=35.0)
        np.testing.assert_array_equal(iso, iso2)

        # 4. Threshold (luminance < T -> black 0, else white 255)
        grad = np.zeros((10, 20, 3), dtype=np.uint8)
        grad[:, :10] = 60
        grad[:, 10:] = 200
        thr = font_db._preprocess_fontrec_image(grad, threshold=128)
        self.assertEqual(int(thr[5, 2, 0]), 0)
        self.assertEqual(int(thr[5, 15, 0]), 255)
        with self.assertRaises(ValueError):
            font_db._preprocess_fontrec_image(grad, threshold=300)

        # 5. Invert applied cleanly to RGB before _fontrec_windows
        inv = font_db._preprocess_fontrec_image(grad, invert=True)
        self.assertEqual(int(inv[5, 2, 0]), 195)
        self.assertEqual(int(inv[5, 15, 0]), 55)

        # Verify _embed_image_fontrec forwards invert=True before _fontrec_windows
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "dark.png"
            Image.fromarray(np.full((40, 100, 3), 20, dtype=np.uint8), mode="RGB").save(p)
            seen_means: list[float] = []

            class _CaptureSess:
                def get_inputs(self):
                    return [argparse.Namespace(name="x")]

                def get_outputs(self):
                    return [argparse.Namespace(name="y")]

                def run(self, _outs, feed):
                    batch = feed["x"]
                    seen_means.append(float(batch.mean()))
                    v = np.zeros((batch.shape[0], 512), dtype=np.float32)
                    v[:, 0] = 1.0
                    return [v]

            font_db._embed_image_fontrec(p, sess=_CaptureSess(), invert=False)
            font_db._embed_image_fontrec(p, sess=_CaptureSess(), invert=True)
            self.assertLess(seen_means[0], 30.0)
            self.assertGreater(seen_means[1], 225.0)

    def test_zero_cv2_fontrec_windows_and_pure_fontrec_match_image(self):
        with mock.patch.object(font_db, "cv2", None):
            # _fontrec_windows works with cv2=None (both downscale & upscale)
            big = np.full((256, 400, 3), 230, dtype=np.uint8)
            big[40:200, 50:350] = 15
            small = np.full((64, 120, 3), 230, dtype=np.uint8)
            small[10:50, 20:100] = 15
            self.assertEqual(font_db._fontrec_windows(big)[0].shape, (128, 512, 3))
            self.assertEqual(font_db._fontrec_windows(small)[0].shape, (128, 512, 3))

            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                db_p = td_p / "pure_fr.sqlite"
                conn = _make_base_db(db_p)
                q_vec = np.zeros(512, dtype=np.float32)
                q_vec[0] = 1.0
                other_vec = np.zeros(512, dtype=np.float32)
                other_vec[1] = 1.0
                # Insert two faces (deliberately give BestFont bad morph features to verify no morph contamination)
                _insert_synthetic_face(
                    conn, "best:0", family="BestFont", primary_path=str(DEJAVU_SANS),
                    fontrec_emb_latin=q_vec.astype(np.float16).tobytes(),
                    stroke_ratio=0.99, edge_roughness=4.9,
                )
                _insert_synthetic_face(
                    conn, "worst:0", family="WorstFont", primary_path=str(DEJAVU_SERIF),
                    fontrec_emb_latin=other_vec.astype(np.float16).tobytes(),
                    stroke_ratio=0.12, edge_roughness=1.0,
                )
                conn.commit()
                conn.close()

                probe = td_p / "probe.png"
                Image.new("RGB", (180, 60), (255, 255, 255)).save(probe)

                for mode in ("auto", "fontrec"):
                    args = argparse.Namespace(
                        db=str(db_p), image=str(probe), crop=None, rotate=0.0,
                        color=None, color_range=35.0, threshold=None, invert=False,
                        mode=mode, script="auto", variant="fp16", no_fontrec=False,
                        vi_only=True, no_allcaps=False, canonical_only=False,
                        min_vi_craft=None, source_root=None, license=None,
                        available_only=False, style=None, remote=False, text=None,
                        top=5, contact_sheet=None, verify_libass=False,
                    )
                    with mock.patch.object(font_db, "_embed_image_fontrec", return_value=q_vec):
                        rc, out = _capture_call(font_db.cmd_match_image, args)
                    self.assertEqual(rc, 0)
                    res = json.loads(out)
                    self.assertEqual(res["scoring_mode"], "fontrec_only")
                    self.assertEqual(res["candidates"][0]["family_id1"], "BestFont")
                    self.assertIsNone(res["candidates"][0]["morph_distance"])
                    self.assertEqual(res["candidates"][0]["matched_script_key"], "latin")
                    self.assertGreater(res["candidates"][0]["fontrec_sim"], 0.99)

    def test_multikey_max_pooling_beats_averaged_centroid_and_schema_compat(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "multikey.sqlite"
            conn = _make_base_db(db_p)

            # Verify faces_fts stays 9 columns and face_fontrec_keys + index exist
            fts_cols = [r[1] for r in conn.execute("PRAGMA table_info(faces_fts)").fetchall()]
            self.assertEqual(len(fts_cols), 9)
            idx_names = {r[1] for r in conn.execute("PRAGMA index_list(face_fontrec_keys)").fetchall()}
            self.assertIn("idx_face_fontrec_keys_script", idx_names)

            e0 = np.zeros(512, dtype=np.float32); e0[0] = 1.0  # pure "vi" direction
            e1 = np.zeros(512, dtype=np.float32); e1[1] = 1.0  # pure "latin" direction
            avg = (e0 + e1) / np.linalg.norm(e0 + e1)  # blurred centroid (~0.7071 cosine to e0)

            _insert_synthetic_face(conn, "multi:0", family="MultiKeyFont", primary_path=str(DEJAVU_SANS))
            _insert_synthetic_face(
                conn, "avg:0", family="BlurredCentroidFont", primary_path=str(DEJAVU_SERIF),
                fontrec_emb_latin=avg.astype(np.float16).tobytes(),
            )
            _insert_synthetic_face(
                conn, "legacy:0", family="LegacyLatinOnly", primary_path=str(DEJAVU_SANS),
                fontrec_emb_latin=(0.6 * e0 + 0.8 * e1).astype(np.float16).tobytes(),
            )
            conn.execute(
                "INSERT INTO face_fontrec_keys (face_uid, script_key, emb, model_tag, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("multi:0", "vi", e0.astype(np.float16).tobytes(), "test", "2026-01-01T00:00:01Z"),
            )
            conn.execute(
                "INSERT INTO face_fontrec_keys (face_uid, script_key, emb, model_tag, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("multi:0", "latin", e1.astype(np.float16).tobytes(), "test", "2026-01-01T00:00:02Z"),
            )
            conn.commit()
            conn.close()

            probe = td_p / "q.png"
            Image.new("RGB", (160, 50), (255, 255, 255)).save(probe)

            # Query along e0 with --script auto: MultiKeyFont max-pools to ~1.0 ("vi"), beating BlurredCentroidFont (~0.707)
            args = argparse.Namespace(
                db=str(db_p), image=str(probe), crop=None, rotate=0.0,
                color=None, color_range=35.0, threshold=None, invert=False,
                mode="fontrec", script="auto", variant="fp16", no_fontrec=False,
                vi_only=True, no_allcaps=False, canonical_only=False,
                min_vi_craft=None, source_root=None, license=None,
                available_only=False, style=None, remote=False, text=None,
                top=5, contact_sheet=None, verify_libass=False,
            )
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=e0):
                rc, out = _capture_call(font_db.cmd_match_image, args)
            self.assertEqual(rc, 0)
            res = json.loads(out)
            self.assertEqual(res["candidates"][0]["family_id1"], "MultiKeyFont")
            self.assertEqual(res["candidates"][0]["matched_script_key"], "vi")
            self.assertGreater(res["candidates"][0]["fontrec_sim"], 0.99)
            self.assertEqual(res["candidates"][1]["family_id1"], "BlurredCentroidFont")
            self.assertAlmostEqual(res["candidates"][1]["fontrec_sim"], 0.7071, places=2)
            self.assertEqual(res["candidates"][1]["matched_script_key"], "latin")

            # Filtering to --script latin excludes "vi" key -> BlurredCentroidFont (~0.707) beats MultiKeyFont (0.0)
            args.script = "latin"
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=e0):
                rc2, out2 = _capture_call(font_db.cmd_match_image, args)
            self.assertEqual(rc2, 0)
            res2 = json.loads(out2)
            self.assertEqual(res2["candidates"][0]["family_id1"], "BlurredCentroidFont")
            self.assertEqual(res2["candidates"][0]["matched_script_key"], "latin")

            # Verify cmd_embed_fontrec --scripts vi,latin populates face_fontrec_keys + legacy fontrec_emb_latin
            conn2 = sqlite3.connect(str(db_p))
            _insert_synthetic_face(conn2, "emb_t:0", family="EmbedTarget", primary_path=str(DEJAVU_SANS))
            conn2.commit()
            conn2.close()

            class _FakeSess:
                def get_inputs(self):
                    return [argparse.Namespace(name="x")]

                def get_outputs(self):
                    return [argparse.Namespace(name="y")]

                def run(self, _outs, feed):
                    n = feed["x"].shape[0]
                    v = np.zeros((n, 512), dtype=np.float32)
                    v[:, 3] = 1.0
                    return [v]

            emb_args = argparse.Namespace(
                db=str(db_p), model=None, variant="fp16", download_model=False,
                threads=1, script="both", scripts="vi,latin", vi_only=True,
                limit=10, force=False,
            )
            with mock.patch.object(font_db, "_get_fontrec_session", return_value=_FakeSess()):
                rc_e, out_e = _capture_call(font_db.cmd_embed_fontrec, emb_args)
            self.assertEqual(rc_e, 0)
            res_e = json.loads(out_e)
            self.assertGreaterEqual(res_e["keys_embedded"]["vi"], 1)
            self.assertGreaterEqual(res_e["keys_embedded"]["latin"], 1)
            conn3 = sqlite3.connect(str(db_p))
            ks = {r[0] for r in conn3.execute("SELECT script_key FROM face_fontrec_keys WHERE face_uid='emb_t:0'").fetchall()}
            self.assertEqual(ks, {"vi", "latin"})
            leg_lat = conn3.execute("SELECT fontrec_emb_latin FROM faces WHERE face_uid='emb_t:0'").fetchone()[0]
            self.assertIsNotNone(leg_lat)
            conn3.close()

    def test_render_fontrec_line_x_height_normalization(self):
        if not DEJAVU_SANS.is_file():
            self.skipTest("DejaVuSans.ttf not found")
        # target_x_height=100 should normalize 'x' ink height to ~100px regardless of size arg
        im_a = font_db._render_fontrec_line(str(DEJAVU_SANS), 0, "xxx", size=48, target_x_height=100)
        im_b = font_db._render_fontrec_line(str(DEJAVU_SANS), 0, "xxx", size=96, target_x_height=100)
        self.assertIsNotNone(im_a)
        self.assertIsNotNone(im_b)
        # Ink height = image height minus 16px (8px top + 8px bottom margin)
        h_a = im_a.size[1] - 16
        h_b = im_b.size[1] - 16
        self.assertEqual(h_a, h_b)
        self.assertAlmostEqual(h_a, 100, delta=6)

        # target_x_height=50 -> roughly half height
        im_50 = font_db._render_fontrec_line(str(DEJAVU_SANS), 0, "xxx", size=96, target_x_height=50)
        self.assertIsNotNone(im_50)
        h_50 = im_50.size[1] - 16
        self.assertAlmostEqual(h_50, 50, delta=5)

        # target_x_height=None preserves backwards-compatible raw size scaling
        im_raw_48 = font_db._render_fontrec_line(str(DEJAVU_SANS), 0, "xxx", size=48, target_x_height=None)
        im_raw_96 = font_db._render_fontrec_line(str(DEJAVU_SANS), 0, "xxx", size=96, target_x_height=None)
        self.assertIsNotNone(im_raw_48)
        self.assertIsNotNone(im_raw_96)
        self.assertLess(im_raw_48.size[1], im_raw_96.size[1])

    def test_fontrec_fp16_sidecar_cache_build_invalidation_and_fallbacks(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "cache_test.sqlite"
            conn = _make_base_db(db_p)
            v1 = np.zeros(512, dtype=np.float32); v1[0] = 1.0
            v2 = np.zeros(512, dtype=np.float32); v2[1] = 1.0
            _insert_synthetic_face(
                conn, "c1:0", family="CacheOne", primary_path=str(DEJAVU_SANS),
                fontrec_emb_latin=v1.astype(np.float16).tobytes(),
            )
            conn.commit()

            # 1. First load builds sidecar files
            mat1, uids1, keys1, hit1 = font_db._load_or_build_fontrec_cache(conn, db_p)
            self.assertFalse(hit1)
            self.assertEqual(mat1.dtype, np.float16)
            self.assertEqual(mat1.shape, (1, 512))
            self.assertEqual(uids1, ["c1:0"])
            self.assertEqual(keys1, ["latin"])
            npy_p, meta_p = font_db._fontrec_cache_paths(db_p)
            self.assertTrue(npy_p.is_file())
            self.assertTrue(meta_p.is_file())

            # 2. Second load hits cache
            mat2, uids2, keys2, hit2 = font_db._load_or_build_fontrec_cache(conn, db_p)
            self.assertTrue(hit2)
            np.testing.assert_array_equal(mat1, mat2)

            # 3. Adding a key in face_fontrec_keys invalidates cache via fingerprint
            conn.execute(
                "INSERT INTO face_fontrec_keys (face_uid, script_key, emb, model_tag, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("c1:0", "vi", v2.astype(np.float16).tobytes(), "test", "2026-01-01T00:00:05.123456+00:00"),
            )
            conn.commit()
            mat3, uids3, keys3, hit3 = font_db._load_or_build_fontrec_cache(conn, db_p)
            self.assertFalse(hit3)
            self.assertEqual(mat3.shape, (2, 512))
            self.assertEqual(set(keys3), {"vi", "latin"})

            # 4. Subsequent load hits updated cache
            _, _, _, hit4 = font_db._load_or_build_fontrec_cache(conn, db_p)
            self.assertTrue(hit4)

            # 4b. In-place UPDATE faces SET fontrec_emb_latin = ? invalidates cache even when row count is unchanged
            v3 = np.zeros(512, dtype=np.float32); v3[2] = 1.0
            conn.execute(
                "UPDATE faces SET fontrec_emb_latin = ? WHERE face_uid = ?",
                (v3.astype(np.float16).tobytes(), "c1:0"),
            )
            conn.commit()
            mat5, uids5, keys5, hit5 = font_db._load_or_build_fontrec_cache(conn, db_p)
            self.assertFalse(hit5)
            lat_idx = [i for i, k in enumerate(keys5) if k == "latin"][0]
            self.assertGreater(float(mat5[lat_idx, 2]), 0.99)
            conn.close()

            # 5. Graceful fallback on :memory: DB (no files written)
            mem = sqlite3.connect(":memory:")
            font_db.init_db(mem)
            _insert_synthetic_face(
                mem, "m1:0", family="MemFace", primary_path=str(DEJAVU_SANS),
                fontrec_emb_latin=v1.astype(np.float16).tobytes(),
            )
            mem.commit()
            mat_m, uids_m, keys_m, hit_m = font_db._load_or_build_fontrec_cache(mem, ":memory:")
            self.assertFalse(hit_m)
            self.assertEqual(mat_m.shape, (1, 512))
            self.assertEqual(uids_m, ["m1:0"])
            mem.close()

            # 6. Graceful fallback on read-only directory
            ro_dir = td_p / "ro_dir"
            ro_dir.mkdir()
            ro_db = ro_dir / "ro.sqlite"
            conn_ro = _make_base_db(ro_db)
            _insert_synthetic_face(
                conn_ro, "r1:0", family="ReadOnlyFace", primary_path=str(DEJAVU_SANS),
                fontrec_emb_latin=v1.astype(np.float16).tobytes(),
            )
            conn_ro.commit()
            try:
                os.chmod(ro_dir, 0o555)
                mat_ro, uids_ro, keys_ro, hit_ro = font_db._load_or_build_fontrec_cache(conn_ro, ro_db)
                self.assertFalse(hit_ro)
                self.assertEqual(mat_ro.shape, (1, 512))
                self.assertEqual(uids_ro, ["r1:0"])
            finally:
                os.chmod(ro_dir, 0o755)
                conn_ro.close()

    def test_fontrec_fp16_sidecar_cache_wal_empty_mtime_preserved_and_write_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "wal_cache.sqlite"
            wal_p = Path(str(db_p) + "-wal")

            conn = _make_base_db(db_p)
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            v1 = np.zeros(512, dtype=np.float32); v1[0] = 1.0
            v2 = np.zeros(512, dtype=np.float32); v2[1] = 1.0
            _insert_synthetic_face(
                conn, "w1:0", family="WalFont", primary_path=str(DEJAVU_SANS),
                fontrec_emb_latin=v1.astype(np.float16).tobytes(),
            )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()

            # 1. Cold load builds sidecar cache
            conn1 = sqlite3.connect(str(db_p))
            mat1, uids1, keys1, hit1 = font_db._load_or_build_fontrec_cache(conn1, db_p)
            self.assertFalse(hit1)
            self.assertEqual(mat1.shape, (1, 512))
            self.assertEqual(uids1, ["w1:0"])
            self.assertEqual(keys1, ["latin"])
            conn1.close()

            # 2. Recreate/touch an empty 0-byte -wal file with a future mtime -> must preserve cache hit
            wal_p.write_bytes(b"")
            st0 = wal_p.stat()
            self.assertEqual(st0.st_size, 0)
            future_ns = st0.st_mtime_ns + 10_000_000_000
            os.utime(wal_p, ns=(future_ns, future_ns))

            conn2 = sqlite3.connect(str(db_p))
            fp2 = font_db._fontrec_cache_fingerprint(conn2, db_p)
            self.assertEqual(fp2[-2:], (0, 0))
            mat2, _, _, hit2 = font_db._load_or_build_fontrec_cache(conn2, db_p)
            self.assertTrue(hit2)
            np.testing.assert_array_equal(mat1, mat2)

            # Also verify cmd_match_image reports fontrec_cache_hit=True on a fresh connection
            probe = td_p / "probe.png"
            Image.new("RGB", (120, 40), (255, 255, 255)).save(probe)
            args = argparse.Namespace(
                db=str(db_p), image=str(probe), crop=None, rotate=0.0,
                color=None, color_range=35.0, threshold=None, invert=False,
                mode="fontrec", script="auto", variant="fp16", no_fontrec=False,
                vi_only=True, no_allcaps=False, canonical_only=False,
                min_vi_craft=None, source_root=None, license=None,
                available_only=False, style=None, remote=False, text=None,
                top=5, contact_sheet=None, verify_libass=False,
            )
            conn2.close()
            wal_p.write_bytes(b"")
            os.utime(wal_p, ns=(future_ns + 5_000_000_000, future_ns + 5_000_000_000))
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=v1):
                rc, out = _capture_call(font_db.cmd_match_image, args)
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out)["fontrec_cache_hit"])

            # 3. Real WAL write (wal_size > 0, uncheckpointed UPDATE) must invalidate cache
            conn3 = sqlite3.connect(str(db_p))
            conn3.execute("PRAGMA wal_autocheckpoint=0")
            conn3.execute(
                "UPDATE faces SET fontrec_emb_latin = ? WHERE face_uid = ?",
                (v2.astype(np.float16).tobytes(), "w1:0"),
            )
            conn3.commit()
            self.assertTrue(wal_p.is_file())
            self.assertGreater(wal_p.stat().st_size, 0)
            fp3 = font_db._fontrec_cache_fingerprint(conn3, db_p)
            self.assertGreater(fp3[-1], 0)
            self.assertGreater(fp3[-2], 0)
            mat3, _, _, hit3 = font_db._load_or_build_fontrec_cache(conn3, db_p)
            self.assertFalse(hit3)
            self.assertGreater(float(mat3[0, 1]), 0.99)
            conn3.close()

    def test_match_image_qa_guards_bad_vectors_bad_preproc_and_auto_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            db_p = td_p / "qa_guards.sqlite"
            conn = _make_base_db(db_p)
            v1 = np.zeros(512, dtype=np.float32); v1[0] = 1.0
            _insert_synthetic_face(
                conn, "g1:0", family="GuardFont", primary_path=str(DEJAVU_SANS),
                fontrec_emb_latin=v1.astype(np.float16).tobytes(),
            )
            conn.commit()
            conn.close()

            # Solid white image (no text components -> _extract_image_probe_features raises ValueError)
            blank = td_p / "blank.png"
            Image.new("RGB", (120, 40), (255, 255, 255)).save(blank)

            def _mk_args(**kw):
                base = dict(
                    db=str(db_p), image=str(blank), crop=None, rotate=0.0,
                    color=None, color_range=35.0, threshold=None, invert=False,
                    mode="fontrec", script="auto", variant="fp16", no_fontrec=False,
                    vi_only=True, no_allcaps=False, canonical_only=False,
                    min_vi_craft=None, source_root=None, license=None,
                    available_only=False, style=None, remote=False, text=None,
                    top=5, contact_sheet=None, verify_libass=False,
                )
                base.update(kw)
                return argparse.Namespace(**base)

            # 1. Zero-norm, NaN, and dim-mismatched query vectors must be rejected (rc=2 in pure fontrec)
            for bad_q in (
                np.zeros(512, dtype=np.float32),
                np.full(512, np.nan, dtype=np.float32),
                np.ones(256, dtype=np.float32),
            ):
                with mock.patch.object(font_db, "_embed_image_fontrec", return_value=bad_q):
                    rc, _ = _capture_call(font_db.cmd_match_image, _mk_args(mode="fontrec"))
                self.assertEqual(rc, 2)

            # 2. Bad preprocessing args return clean rc=2 instead of raw traceback
            for bad_kw in (
                {"crop": "bad_crop"},
                {"color": "not_hex"},
                {"threshold": 999},
            ):
                rc, _ = _capture_call(font_db.cmd_match_image, _mk_args(**bad_kw))
                self.assertEqual(rc, 2)

            # 3. In --mode auto, when raw cv2 probe fails ("No text components"), fall back gracefully to fontrec_only
            with mock.patch.object(font_db, "_embed_image_fontrec", return_value=v1):
                rc, out = _capture_call(font_db.cmd_match_image, _mk_args(mode="auto"))
            self.assertEqual(rc, 0)
            res = json.loads(out)
            self.assertEqual(res["scoring_mode"], "fontrec_only")
            self.assertEqual(res["candidates"][0]["family_id1"], "GuardFont")


if __name__ == "__main__":
    unittest.main()
