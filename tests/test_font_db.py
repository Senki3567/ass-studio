#!/usr/bin/env python3
"""End-to-end verification tests for Font Intelligence DB."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import font_db  # noqa: E402

DB_PATH = font_db.resolve_db_path(None)
CLI = SCRIPTS / "font_db.py"
FONTS_DIR = Path.home() / ".local/share/fonts"
CC_CLI = Path.home() / ".local/share/ass-studio/personal/typesetting_fonts.py"


def run_cli(*args):
    cmd = [sys.executable, str(CLI), *args, "--db", str(DB_PATH)]
    p = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def test_stats():
    st = run_cli("stats")
    assert st["total_unique_faces"] >= 5000
    assert st["vi_status"]["full"] >= 3400
    assert st["panose_garbage_or_default"] > 2500
    assert st["mixed_vi_nonvi_family_collisions"] >= 20
    assert st["fts_indexed_faces"] == st["total_unique_faces"]
    assert st["cc_families_cached"] >= 2500
    assert st["dna_embedded_faces"] >= 3400
    assert sum(st["visual_sources"].values()) == st["total_unique_faces"]
    assert "missing" not in st["visual_sources"]


def test_inspect_colliding_family_and_unindexed():
    info = run_cli("inspect", "Chinacat")
    assert len(info["family_collisions"]) >= 1
    assert info["vi_count"] == 134
    assert info["anatomy"]["a_story"] == "single"
    assert isinstance(info["cap_scale"], float) and info["cap_scale"] > 0.3
    assert "summary_text" in info and "VI 134/134" in info["summary_text"]
    assert isinstance(info.get("visual_description"), str) and len(info["visual_description"]) > 20
    assert isinstance(info.get("visual_tags"), list)
    assert isinstance(info.get("visual_moods"), list)


def test_match_font_cases(tmp_dir: Path):
    cases = [
        (FONTS_DIR / "BRUSHTYPE-SEMIBOLD.TTF", "Quán Cà Phê Đêm Hè — Ậ Ằ Ề Ỗ Ự!", {"marker_rounded", "rounded_display"}),
        (FONTS_DIR / "pastel crayon.ttf", "Nhật Ký Mùa Hạ — Đẹp rực rỡ!", {"crayon_chalk"}),
        (FONTS_DIR / "chinrg.ttf", "Trời ơi, sao lại thành ra thế này?!", {"rounded_display", "handwritten_comic"}),
        (FONTS_DIR / "Fonts/ArialRounded-ExtraBold.otf", "TIÊU ĐỀ BO TRÒN — Đêm Mùa Đông 2026!", {"marker_rounded", "rounded_display"}),
        (FONTS_DIR / "Fonts/Corpid-Bold.otf", "Thông báo hệ thống: Đã cập nhật dữ liệu!", {"sans_humanist", "sans_geometric"}),
    ]
    for idx, (src, text, expected_styles) in enumerate(cases):
        sheet = tmp_dir / f"case_{idx}.png"
        res = run_cli("match-font", str(src), "--text", text, "--top", "5", "--contact-sheet", str(sheet), "--verify-libass")
        assert res["query_source"]["style_primary"] in expected_styles, f"{src.name}: {res['query_source']}"
        assert isinstance(res["query_source"].get("visual_description"), str) and len(res["query_source"]["visual_description"]) > 15
        assert len(res["candidates"]) == 5
        for c in res["candidates"]:
            assert c["vi_count"] == 134
            assert c["case_behavior"] in ("mixed", "small_caps")
            assert isinstance(c.get("visual_description"), str) and len(c["visual_description"]) > 15
        for lv in res["libass_verification"]:
            assert lv["bitmap_count"] >= 1
            assert not lv["clipped_top"]
            assert not lv["clipped_bottom"]
        assert sheet.exists() and sheet.stat().st_size > 10000


def test_match_image(tmp_dir: Path):
    from PIL import Image, ImageDraw, ImageFont
    crop = tmp_dir / "probe_crayon.png"
    im = Image.new("RGB", (600, 110), (20, 24, 30))
    ft = ImageFont.truetype(str(FONTS_DIR / "pastel crayon.ttf"), 68)
    ImageDraw.Draw(im).text((24, 18), "SUMMER DIARY", fill=(240, 235, 220), font=ft)
    im.save(crop)

    sheet = tmp_dir / "probe_out.png"
    res = run_cli("match-image", str(crop), "--text", "Nhật Ký Mùa Hạ", "--top", "5", "--contact-sheet", str(sheet), "--verify-libass")
    assert res["measured_image_features"]["edge_roughness"] > 1.25
    assert res["measured_image_features"]["speckle_holes"] > 3.0
    styles = {c["style_primary"] for c in res["candidates"]}
    assert "crayon_chalk" in styles or "brush_dry" in styles
    assert isinstance(res["candidates"][0].get("visual_description"), str)
    assert sheet.exists()


def test_search_filters():
    res = run_cli("search", "--style", "pixel_bitmap", "--vi-only", "--top", "10")
    assert res["count"] >= 1
    for r in res["results"]:
        assert r["vi_count"] == 134
        assert r["style_primary"] == "pixel_bitmap"
    res2 = run_cli("search", "--style", "rounded_display", "--a-story", "single", "--crisp-diacritics", "--require-em-dash", "--top", "5")
    assert res2["count"] >= 1
    for r in res2["results"]:
        assert r["anatomy"]["a_story"] == "single"
        assert r["diacritic_quality"] == "crisp_separated"
        assert r["punct_flags"]["em_dash"] is True


def test_visual_fts_and_cc_cli():
    res = run_cli("search", "--vibe", "playful bubbly rounded cartoon", "--no-allcaps", "--top", "5")
    assert res["count"] >= 3
    for r in res["results"]:
        assert r["vi_count"] == 134
        assert r["case_behavior"] in ("mixed", "small_caps")
        assert isinstance(r.get("visual_description"), str) and len(r["visual_description"]) > 15

    res_mood = run_cli("search", "--mood", "playful", "--cc-tag", "brush-stroke", "--top", "5")
    assert res_mood["count"] >= 2
    for r in res_mood["results"]:
        assert "playful" in r["visual_moods"]
        assert "brush-stroke" in r["visual_tags"]

    if CC_CLI.is_file():
        subprocess.run([sys.executable, str(CC_CLI), "--help"], capture_output=True, text=True, check=True)


def test_brush_semantic_and_punct_guard():
    res = run_cli("match-font", str(FONTS_DIR / "ccprimalscream.otf"), "--text", "CHIẾN TRƯỜNG RỰC LỬA — HỒI KẾT!", "--top", "6")
    names = [c["recommended_ass_fn"] for c in res["candidates"]]
    assert "SVN-Apple" not in names and "000 Zzzap [TeddyBear]" not in names
    assert all("Shodo Gothic" not in nm for nm in names)
    assert any("Brush Up" in nm or "UrbanBarbarianGiant" in nm for nm in names)
    assert "match_quality" in res and "scoring_mode" in res
    for c in res["candidates"]:
        assert c["vi_count"] == 134
        assert c["missing_text_chars"] == []
        assert "visual_dist" in c

    # Chinacat neural handwriting guard: must NOT return geometric UI fonts (Quicksand / SF Pro)
    res_ch = run_cli("match-font", str(FONTS_DIR / "chinrg.ttf"), "--text", "Trời ơi, sao lại thành ra thế này?!", "--top", "5")
    if res_ch.get("scoring_mode", "").startswith("neural"):
        ch_names = [c["recommended_ass_fn"] for c in res_ch["candidates"]]
        assert all("Quicksand" not in nm and "SF Pro" not in nm for nm in ch_names), f"Geometric leak: {ch_names}"


def test_online_cc_integration(tmp_dir: Path):
    if not CC_CLI.is_file():
        return
    from PIL import Image, ImageDraw, ImageFont
    p_search = subprocess.run(
        [sys.executable, str(CC_CLI), "search", "--describe", "dry brush energetic", "--lang", "vie", "--limit", "2", "--verify-vi"],
        capture_output=True, text=True, check=True,
    )
    items = json.loads(p_search.stdout)["items"]
    assert len(items) >= 1 and items[0].get("description")
    assert "vi_block_check" in items[0]

    p_info = subprocess.run(
        [sys.executable, str(CC_CLI), "info", "965270"],
        capture_output=True, text=True, check=True,
    )
    info_j = json.loads(p_info.stdout)
    assert info_j["vi_block_check"]["full_vi_likely"] is True

    prev_png = tmp_dir / "web_prev.png"
    p_prev = subprocess.run(
        [sys.executable, str(CC_CLI), "preview", "965270", "--text", "Thử dấu Việt!", "--out", str(prev_png)],
        capture_output=True, text=True, check=True,
    )
    prev_j = json.loads(p_prev.stdout)
    assert prev_j["families"][0]["rendered_custom_text"] is True
    assert prev_png.exists() and prev_png.stat().st_size > 4000

    res_mf_rem = run_cli("match-font", str(FONTS_DIR / "ccprimalscream.otf"), "--remote", "--top", "3")
    assert "remote_error" not in res_mf_rem
    recs = res_mf_rem.get("remote_vi_recommendations", [])
    assert len(recs) >= 3
    assert any((r.get("vi_block_check") or {}).get("lat_ext_additional", 0) >= 90 for r in recs)

    crop = tmp_dir / "brushtype_probe.png"
    im = Image.new("RGB", (620, 120), (15, 20, 28))
    ft = ImageFont.truetype(str(FONTS_DIR / "BRUSHTYPE-SEMIBOLD.TTF"), 76)
    ImageDraw.Draw(im).text((24, 18), "Midnight Cafe", fill=(245, 240, 230), font=ft)
    im.save(crop)

    res_remote = run_cli("match-image", str(crop), "--remote", "--top", "3")
    assert len(res_remote.get("remote_identification", [])) >= 1
    assert "remote_error" not in res_remote
    top_names = [x["name"] for x in res_remote["remote_identification"]]
    assert any("BrushType" in nm for nm in top_names)


def main():
    online = "--online" in sys.argv[1:]
    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        test_stats()
        test_inspect_colliding_family_and_unindexed()
        test_match_font_cases(tmp_dir)
        test_match_image(tmp_dir)
        test_search_filters()
        test_visual_fts_and_cc_cli()
        test_brush_semantic_and_punct_guard()
        if online:
            test_online_cc_integration(tmp_dir)
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
