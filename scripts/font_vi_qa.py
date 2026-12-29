#!/usr/bin/env python3
"""Vietnamese Font QA, Windows/GDI Compatibility Audit & Diacritic Consistency.

Clean-room QA module for `ass-studio` (`font_vi_patch.py`). Verifies and optionally
repairs OpenType/SFNT issues that do not surface on Linux `libass` but break rendering
on Windows GDI/DirectWrite/Word/VSFilter:
  1. Real ink bounds vs `OS/2.usWinAscent` / `usWinDescent` (stacked-cap clipping).
  2. `OS/2.fsSelection` bit 7 (`USE_TYPO_METRICS`) clipping trap when `sTypoAscender`
     is lower than actual Vietnamese stacked-capital ink (preserving locked-baseline
     metrics by default for ASS/libass unless `compat_word=True`).
  3. `OS/2.ulCodePageRange1` bit 8 (Windows-1258 Vietnamese) & Unicode range bits
     (with OS/2 v0 -> v1 upgrade guard) + false monospace flag sanitization.
  4. True Type-2 CFF CharString width vs `hmtx` advance width parity via
     `fontTools.misc.psCharStrings.T2WidthExtractor` (including CID `FDSelect`/`FDArray`).
  5. TrueType `lsb` vs `glyf.xMin` parity relative to base glyph offset (`.ttf`),
     handling `đ->d`, `Đ->D`, and `i+above->dotlessi`.
  6. FreeType v35 (GDI/Word) + v40 (ClearType) pedantic hinting verification via `ctypes`.
  7. Duplicate feature tags inside `GSUB` / `GPOS` `LangSys` tables.
  8. Italic-deskewed diacritic consistency (`y`, 1/4-top `dx`, stacked `sdx`/`sdy`)
     and stroke-relative mark clearance audit.
  9. Source font license & `fsType` inspection (`nameID 0, 7, 13, 14`).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import math
import statistics
import unicodedata
from pathlib import Path
from typing import Any

from fontTools.misc.psCharStrings import T2WidthExtractor
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

VI_LOWER = "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
VI_UPPER = VI_LOWER.upper()
VI_ALL = VI_LOWER + VI_UPPER

# OS/2 bit constants (per OpenType OS/2 specification)
BIT_USE_TYPO_METRICS = 1 << 7          # OS/2.fsSelection bit 7
BIT_CP1258_VIETNAMESE = 1 << 8         # OS/2.ulCodePageRange1 bit 8
BIT_UNI_LATIN1_SUP = 1 << 1            # U+0080..00FF
BIT_UNI_LATIN_EXT_A = 1 << 2           # U+0100..017F (Ă ă Đ đ Ĩ ĩ Ũ ũ)
BIT_UNI_LATIN_EXT_B = 1 << 3           # U+0180..024F (Ơ ơ Ư ư)
BIT_UNI_COMBINING = 1 << 6             # U+0300..036F
BIT_UNI_LATIN_EXT_ADD = 1 << 29        # U+1E00..1EFF (Vietnamese stacked precomposed)


def _glyph_ink_bounds(tt: TTFont, gname: str) -> tuple[float, float, float, float] | None:
    gs = tt.getGlyphSet()
    if gname not in gs:
        return None
    bp = BoundsPen(gs)
    gs[gname].draw(bp)
    return bp.bounds


def _flatten_rings(tt: TTFont, gname: str, steps: int = 10) -> list[list[tuple[float, float]]]:
    gs = tt.getGlyphSet()
    if gname not in gs:
        return []
    rec = DecomposingRecordingPen(gs)
    gs[gname].draw(rec)
    rings: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    pt = (0.0, 0.0)
    for op, args in rec.value:
        if op == "moveTo":
            if len(cur) >= 3:
                rings.append(cur)
            pt = (float(args[0][0]), float(args[0][1]))
            cur = [pt]
        elif op == "lineTo":
            pt = (float(args[0][0]), float(args[0][1]))
            cur.append(pt)
        elif op == "curveTo":
            p0 = pt
            p1, p2, p3 = (
                (float(args[0][0]), float(args[0][1])),
                (float(args[1][0]), float(args[1][1])),
                (float(args[2][0]), float(args[2][1])),
            )
            for i in range(1, steps + 1):
                t = i / steps
                mt = 1.0 - t
                cur.append((
                    mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0],
                    mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1],
                ))
            pt = p3
        elif op == "qCurveTo":
            pts = [p for p in args if p is not None]
            if not pts:
                continue
            qsteps = max(4, steps // 2)
            for idx, ctrl in enumerate(pts):
                if idx == len(pts) - 1:
                    p2 = (float(ctrl[0]), float(ctrl[1]))
                    p1 = p2
                else:
                    p1 = (float(ctrl[0]), float(ctrl[1]))
                    nxt = pts[idx + 1]
                    if idx == len(pts) - 2:
                        p2 = (float(nxt[0]), float(nxt[1]))
                    else:
                        p2 = (0.5 * (p1[0] + float(nxt[0])), 0.5 * (p1[1] + float(nxt[1])))
                p0 = pt
                for i in range(1, qsteps + 1):
                    t = i / qsteps
                    mt = 1.0 - t
                    cur.append((
                        mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
                        mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1],
                    ))
                pt = p2
                if idx == len(pts) - 2:
                    break
        elif op in ("closePath", "endPath"):
            if len(cur) >= 3:
                rings.append(cur)
            cur = []
    if len(cur) >= 3:
        rings.append(cur)
    return rings


def measure_vi_ink_extents(tt: TTFont) -> dict[str, Any]:
    """Measure true ink Y-min/Y-max across all glyphs and specifically Vietnamese glyphs."""
    cm = tt.getBestCmap() or {}
    all_ymax = 0.0
    all_ymin = 0.0
    vi_ymax = 0.0
    vi_ymin = 0.0
    tallest_vi: tuple[str, float] | None = None
    lowest_vi: tuple[str, float] | None = None
    present_vi = 0
    empty_vi: list[str] = []

    for gname in tt.getGlyphOrder():
        bb = _glyph_ink_bounds(tt, gname)
        if not bb:
            continue
        all_ymin = min(all_ymin, float(bb[1]))
        all_ymax = max(all_ymax, float(bb[3]))

    for ch in VI_ALL:
        gname = cm.get(ord(ch))
        if not gname:
            continue
        bb = _glyph_ink_bounds(tt, gname)
        if not bb:
            empty_vi.append(ch)
            continue
        present_vi += 1
        y0, y1 = float(bb[1]), float(bb[3])
        if tallest_vi is None or y1 > tallest_vi[1]:
            tallest_vi = (ch, y1)
        if lowest_vi is None or y0 < lowest_vi[1]:
            lowest_vi = (ch, y0)
        vi_ymax = max(vi_ymax, y1)
        vi_ymin = min(vi_ymin, y0)

    return {
        "all_ymax": round(all_ymax, 2),
        "all_ymin": round(all_ymin, 2),
        "vi_ymax": round(vi_ymax, 2),
        "vi_ymin": round(vi_ymin, 2),
        "tallest_vi_char": tallest_vi[0] if tallest_vi else None,
        "tallest_vi_ymax": round(tallest_vi[1], 2) if tallest_vi else None,
        "lowest_vi_char": lowest_vi[0] if lowest_vi else None,
        "lowest_vi_ymin": round(lowest_vi[1], 2) if lowest_vi else None,
        "present_vi_count": present_vi,
        "empty_vi_chars": empty_vi,
    }


def find_duplicate_ot_features(tt: TTFont) -> list[dict[str, Any]]:
    """Detect duplicate feature tags referenced within the same GSUB/GPOS LangSys."""
    dups: list[dict[str, Any]] = []
    for table_tag in ("GSUB", "GPOS"):
        if table_tag not in tt:
            continue
        tbl = tt[table_tag].table
        if not getattr(tbl, "ScriptList", None) or not getattr(tbl, "FeatureList", None):
            continue
        f_records = tbl.FeatureList.FeatureRecord
        for srec in tbl.ScriptList.ScriptRecord:
            lang_entries: list[tuple[str, Any]] = []
            if srec.Script.DefaultLangSys is not None:
                lang_entries.append(("dflt", srec.Script.DefaultLangSys))
            for lrec in (srec.Script.LangSysRecord or []):
                lang_entries.append((lrec.LangSysTag, lrec.LangSys))
            for lang_tag, lang_sys in lang_entries:
                seen: dict[str, list[int]] = {}
                for fidx in (lang_sys.FeatureIndex or []):
                    if 0 <= fidx < len(f_records):
                        ftag = f_records[fidx].FeatureTag
                        seen.setdefault(ftag, []).append(int(fidx))
                for ftag, idxs in seen.items():
                    if len(idxs) > 1:
                        dups.append({
                            "table": table_tag,
                            "script": srec.ScriptTag,
                            "lang": lang_tag,
                            "feature": ftag,
                            "indices": idxs,
                        })
    return dups


def dedup_ot_features(tt: TTFont) -> int:
    """Merge duplicate feature references inside each GSUB/GPOS LangSys. Returns count merged."""
    merged = 0
    for table_tag in ("GSUB", "GPOS"):
        if table_tag not in tt:
            continue
        tbl = tt[table_tag].table
        if not getattr(tbl, "ScriptList", None) or not getattr(tbl, "FeatureList", None):
            continue
        f_records = tbl.FeatureList.FeatureRecord
        for srec in tbl.ScriptList.ScriptRecord:
            lang_entries: list[Any] = []
            if srec.Script.DefaultLangSys is not None:
                lang_entries.append(srec.Script.DefaultLangSys)
            for lrec in (srec.Script.LangSysRecord or []):
                lang_entries.append(lrec.LangSys)
            for lang_sys in lang_entries:
                keep_by_tag: dict[str, int] = {}
                new_indices: list[int] = []
                for fidx in (lang_sys.FeatureIndex or []):
                    if not (0 <= fidx < len(f_records)):
                        continue
                    ftag = f_records[fidx].FeatureTag
                    if ftag not in keep_by_tag:
                        keep_by_tag[ftag] = fidx
                        new_indices.append(fidx)
                    else:
                        primary = f_records[keep_by_tag[ftag]].Feature
                        dup_feat = f_records[fidx].Feature
                        existing = set(primary.LookupListIndex or [])
                        for lidx in (dup_feat.LookupListIndex or []):
                            if lidx not in existing:
                                primary.LookupListIndex.append(lidx)
                                existing.add(lidx)
                        merged += 1
                lang_sys.FeatureIndex = new_indices
    return merged


def check_cff_charstring_widths(tt: TTFont, *, only_vi: bool = False) -> list[dict[str, Any]]:
    """Verify Type-2 CFF CharString widths match `hmtx` advances with zero false negatives.

    Uses `T2WidthExtractor` (handling `defaultWidthX`, `nominalWidthX`, local/global
    subroutines, and CID `FDSelect`/`FDArray`).
    """
    if "CFF " not in tt:
        return []
    cff = tt["CFF "].cff
    top = cff.topDictIndex[0]
    hmtx = tt["hmtx"].metrics
    cs_table = top.CharStrings
    global_subrs = getattr(cff, "GlobalSubrs", [])
    is_cid = hasattr(top, "FDArray") and hasattr(top, "FDSelect") and top.FDSelect is not None

    if only_vi:
        cm = tt.getBestCmap() or {}
        glyphs = sorted({cm[ord(ch)] for ch in VI_ALL if ord(ch) in cm})
    else:
        glyphs = list(tt.getGlyphOrder())

    mismatches: list[dict[str, Any]] = []
    for gid, gname in enumerate(glyphs):
        if gname not in cs_table or gname not in hmtx:
            continue
        if is_cid:
            real_gid = tt.getGlyphID(gname)
            fd_idx = top.FDSelect[real_gid]
            priv = top.FDArray[fd_idx].Private
        else:
            priv = top.Private
        nominal_w = float(getattr(priv, "nominalWidthX", 0.0))
        default_w = float(getattr(priv, "defaultWidthX", 0.0))
        local_subrs = getattr(priv, "Subrs", [])
        cs = cs_table[gname]
        try:
            extractor = T2WidthExtractor(
                local_subrs,
                global_subrs,
                nominal_w,
                default_w,
                priv,
            )
            extractor.execute(cs)
            actual_w = float(extractor.width) if extractor.width is not None else default_w
        except Exception as exc:
            mismatches.append({
                "glyph": gname,
                "hmtx_width": float(hmtx[gname][0]),
                "cff_width": None,
                "error": str(exc),
            })
            continue
        hm_adv = float(hmtx[gname][0])
        if abs(actual_w - hm_adv) > 0.5:
            mismatches.append({
                "glyph": gname,
                "hmtx_width": hm_adv,
                "cff_width": actual_w,
            })
    return mismatches


def _resolve_vi_base_glyph(ch: str, cm: dict[int, str], glyf: Any) -> str | None:
    """Resolve the TrueType base glyph for Vietnamese `ch` (`đ->d`, `i+above->dotlessi`)."""
    if ch == "đ":
        return cm.get(ord("d"))
    if ch == "Đ":
        return cm.get(ord("D"))
    nfd = unicodedata.normalize("NFD", ch)
    base_ch = nfd[0]
    marks = set(nfd[1:])
    above_marks = {"\u0300", "\u0301", "\u0302", "\u0303", "\u0306", "\u0309"}
    if base_ch == "i" and (marks & above_marks):
        dotless = cm.get(0x0131) or ("dotlessi" if "dotlessi" in glyf else None)
        if dotless and dotless in glyf:
            return dotless
    return cm.get(ord(base_ch))


def check_ttf_vi_lsb(tt: TTFont, src_tt: TTFont | None = None) -> list[dict[str, Any]]:
    """Verify `hmtx` LSB matches `glyf.xMin + base_offset` for Vietnamese glyphs in `.ttf`."""
    if "glyf" not in tt:
        return []
    glyf = tt["glyf"]
    hmtx = tt["hmtx"].metrics
    cm = tt.getBestCmap() or {}
    ref_tt = src_tt if (src_tt is not None and "glyf" in src_tt) else tt
    ref_cm = ref_tt.getBestCmap() or {}
    ref_glyf = ref_tt["glyf"]
    ref_hmtx = ref_tt["hmtx"].metrics

    mismatches: list[dict[str, Any]] = []
    for ch in VI_ALL:
        gname = cm.get(ord(ch))
        if not gname or gname not in glyf or gname not in hmtx:
            continue
        g = glyf[gname]
        if g.numberOfContours == 0:
            continue
        g.recalcBounds(glyf)
        xmin = int(getattr(g, "xMin", 0))
        lsb = int(hmtx[gname][1])

        # Preserve pre-existing untouched Latin-1 source glyphs unless A36 failure (lsb==0, xMin!=0)
        if src_tt is not None and ord(ch) < 0x180 and ch not in ("đ", "Đ") and ord(ch) in ref_cm:
            src_gn = ref_cm[ord(ch)]
            if src_gn in ref_hmtx and lsb == int(ref_hmtx[src_gn][1]) and not (lsb == 0 and abs(xmin) > 2):
                continue

        expected_delta = 0
        ref_ch = ch.upper() if (ch != ch.upper() and cm.get(ord(ch)) == cm.get(ord(ch.upper()))) else ch
        bg = _resolve_vi_base_glyph(ref_ch, ref_cm, ref_glyf)
        if bg and bg in ref_glyf and bg in ref_hmtx:
            sg = ref_glyf[bg]
            if sg.numberOfContours != 0:
                expected_delta = int(ref_hmtx[bg][1]) - int(getattr(sg, "xMin", 0))

        if abs((lsb - xmin) - expected_delta) > 2:
            mismatches.append({
                "char": ch,
                "glyph": gname,
                "lsb": lsb,
                "xMin": xmin,
                "expected_delta": expected_delta,
            })
    return mismatches


def check_ttf_freetype_hinting(
    font_path: str | Path,
    *,
    face_idx: int = 0,
    sizes: tuple[int, ...] = (9, 11, 12, 14, 16, 20, 24, 32, 48, 72),
) -> dict[str, Any]:
    """Verify TrueType hinting bytecode under FreeType interpreter v35 (GDI/Word) & v40."""
    tt = TTFont(str(font_path), fontNumber=face_idx, recalcBBoxes=False)
    try:
        if "glyf" not in tt or ("fpgm" not in tt and "prep" not in tt):
            return {"status": "SKIPPED", "reason": "no_tt_hinting_tables", "failed_glyphs": []}
        glyph_order = list(tt.getGlyphOrder())
    finally:
        tt.close()

    lib_name = ctypes.util.find_library("freetype")
    if not lib_name:
        return {"status": "SKIPPED", "reason": "libfreetype_unavailable", "failed_glyphs": []}

    ft = ctypes.CDLL(lib_name)
    ft.FT_Init_FreeType.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    ft.FT_Init_FreeType.restype = ctypes.c_int
    ft.FT_Done_FreeType.argtypes = [ctypes.c_void_p]
    ft.FT_Done_FreeType.restype = ctypes.c_int
    ft.FT_New_Face.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)]
    ft.FT_New_Face.restype = ctypes.c_int
    ft.FT_Done_Face.argtypes = [ctypes.c_void_p]
    ft.FT_Done_Face.restype = ctypes.c_int
    ft.FT_Set_Pixel_Sizes.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
    ft.FT_Set_Pixel_Sizes.restype = ctypes.c_int
    ft.FT_Load_Glyph.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int32]
    ft.FT_Load_Glyph.restype = ctypes.c_int
    ft.FT_Property_Set.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p]
    ft.FT_Property_Set.restype = ctypes.c_int

    FT_LOAD_NO_BITMAP = 1 << 3
    FT_LOAD_PEDANTIC = 1 << 7
    flags = FT_LOAD_PEDANTIC | FT_LOAD_NO_BITMAP

    lib = ctypes.c_void_p()
    if ft.FT_Init_FreeType(ctypes.byref(lib)) != 0:
        return {"status": "FAIL", "reason": "FT_Init_FreeType_failed", "failed_glyphs": []}

    failed: list[dict[str, Any]] = []
    versions_checked: list[int] = []
    try:
        for ver in (35, 40):
            c_ver = ctypes.c_uint(ver)
            if ft.FT_Property_Set(lib, b"truetype", b"interpreter-version", ctypes.byref(c_ver)) != 0:
                continue
            versions_checked.append(ver)
            face = ctypes.c_void_p()
            if ft.FT_New_Face(lib, str(font_path).encode("utf-8"), face_idx, ctypes.byref(face)) != 0:
                return {"status": "FAIL", "reason": "FT_New_Face_failed", "failed_glyphs": []}
            try:
                seen_gid: set[tuple[int, int]] = set()
                for px in sizes:
                    ft.FT_Set_Pixel_Sizes(face, 0, int(px))
                    for gi, gname in enumerate(glyph_order):
                        if (ver, gi) in seen_gid:
                            continue
                        err = ft.FT_Load_Glyph(face, gi, flags)
                        if err != 0:
                            seen_gid.add((ver, gi))
                            failed.append({"interpreter": ver, "px": px, "gid": gi, "glyph": gname, "ft_err": hex(err)})
                            if len(failed) >= 40:
                                break
                    if len(failed) >= 40:
                        break
            finally:
                ft.FT_Done_Face(face)
    finally:
        ft.FT_Done_FreeType(lib)

    return {
        "status": "PASS" if not failed else "FAIL",
        "versions_checked": versions_checked,
        "failed_glyphs": failed[:20],
    }


def inspect_font_license(tt: TTFont) -> dict[str, Any]:
    """Extract copyright, trademark, license text/URL and OS/2 fsType flags."""
    name_tbl = tt["name"] if "name" in tt else None

    def _get(nid: int) -> str:
        if name_tbl is None:
            return ""
        val = name_tbl.getDebugName(nid)
        return str(val).strip() if val else ""

    fs_type = int(getattr(tt["OS/2"], "fsType", 0)) if "OS/2" in tt else 0
    low_bits = fs_type & 0x000F
    embed_mode = (
        "installable" if low_bits == 0 else
        "restricted" if (low_bits & 0x0002) else
        "preview_print" if (low_bits & 0x0004) else
        "editable" if (low_bits & 0x0008) else "unknown"
    )
    lic_str = _get(13)
    lic_url = _get(14)
    cop = _get(0)
    combined = f"{cop} {lic_str} {lic_url}".lower()
    is_open = any(k in combined for k in ("ofl", "open font license", "apache", "mit license", "ubuntu font", "gpl"))
    return {
        "copyright": cop[:240],
        "trademark": _get(7)[:160],
        "license": lic_str[:240],
        "license_url": lic_url[:240],
        "fsType": fs_type,
        "embed_mode": embed_mode,
        "likely_open_license": is_open,
    }


def audit_windows_compat(
    font_path: str | Path,
    src_path: str | Path | None = None,
    *,
    face_idx: int = 0,
    check_hinting: bool = True,
) -> dict[str, Any]:
    """Run non-destructive Windows/GDI/Word & OpenType compatibility audit."""
    tt = TTFont(str(font_path), fontNumber=face_idx, recalcBBoxes=False)
    src_tt = TTFont(str(src_path), fontNumber=face_idx, recalcBBoxes=False) if src_path else None
    try:
        ext = measure_vi_ink_extents(tt)
        os2 = tt["OS/2"] if "OS/2" in tt else None
        win_a = int(getattr(os2, "usWinAscent", 0)) if os2 else 0
        win_d = int(getattr(os2, "usWinDescent", 0)) if os2 else 0
        typo_a = int(getattr(os2, "sTypoAscender", 0)) if os2 else 0
        typo_d = int(getattr(os2, "sTypoDescender", 0)) if os2 else 0
        fs_sel = int(getattr(os2, "fsSelection", 0)) if os2 else 0
        cp_r1 = int(getattr(os2, "ulCodePageRange1", 0)) if (os2 and hasattr(os2, "ulCodePageRange1")) else 0

        use_typo = bool(fs_sel & BIT_USE_TYPO_METRICS)
        ink_top = float(ext["all_ymax"])
        ink_bot = abs(min(0.0, float(ext["all_ymin"])))
        win_ascent_overflow = max(0.0, round(ink_top - win_a, 2))
        win_descent_overflow = max(0.0, round(ink_bot - win_d, 2))
        typo_clip_risk = bool(use_typo and (typo_a < ink_top or abs(min(0, typo_d)) < ink_bot))
        cp1258_set = bool(cp_r1 & BIT_CP1258_VIETNAMESE)

        dup_feats = find_duplicate_ot_features(tt)
        cff_mismatches = check_cff_charstring_widths(tt, only_vi=False)
        lsb_mismatches = check_ttf_vi_lsb(tt, src_tt)
        hint_res = (
            check_ttf_freetype_hinting(font_path, face_idx=face_idx)
            if check_hinting and "glyf" in tt
            else {"status": "SKIPPED", "failed_glyphs": []}
        )

        warnings: list[str] = []
        if win_ascent_overflow > 0:
            warnings.append(f"usWinAscent ({win_a}) < ink_ymax ({ink_top:.0f}, overflow {win_ascent_overflow:.0f}u; GDI/Word may clip stacked caps)")
        if win_descent_overflow > 0:
            warnings.append(f"usWinDescent ({win_d}) < ink_ymin ({ink_bot:.0f}, overflow {win_descent_overflow:.0f}u)")
        if typo_clip_risk:
            warnings.append(f"USE_TYPO_METRICS (fsSelection bit 7) enabled while sTypoAscender ({typo_a}) < ink_ymax ({ink_top:.0f}); Word may clip stacked caps")
        if ext["present_vi_count"] > 0 and not cp1258_set:
            warnings.append("OS/2 ulCodePageRange1 bit 8 (Windows-1258 Vietnamese) is not set")
        if dup_feats:
            warnings.append(f"Duplicate GSUB/GPOS feature tags in LangSys: {len(dup_feats)}")
        if cff_mismatches:
            warnings.append(f"CFF charstring width mismatches vs hmtx: {len(cff_mismatches)}")
        if lsb_mismatches:
            warnings.append(f"TTF Vietnamese lsb != xMin mismatches: {len(lsb_mismatches)}")
        if hint_res.get("status") == "FAIL":
            warnings.append(f"FreeType hinting failures: {len(hint_res.get('failed_glyphs') or [])}")

        passed = (
            win_ascent_overflow == 0
            and win_descent_overflow == 0
            and not typo_clip_risk
            and (cp1258_set or ext["present_vi_count"] == 0)
            and not dup_feats
            and not cff_mismatches
            and not lsb_mismatches
            and hint_res.get("status") != "FAIL"
        )
        suspect_items: list[dict[str, Any]] = []
        if win_ascent_overflow > 0:
            suspect_items.append({"id": "win_ascent", "severity": "error", "score": float(win_ascent_overflow), "reason": "usWinAscent_overflow", "overflow_u": win_ascent_overflow, "suggested_flag": "--compat-word"})
        if win_descent_overflow > 0:
            suspect_items.append({"id": "win_descent", "severity": "error", "score": float(win_descent_overflow), "reason": "usWinDescent_overflow", "overflow_u": win_descent_overflow, "suggested_flag": "--compat-word"})
        if typo_clip_risk:
            suspect_items.append({"id": "typo_clip", "severity": "error", "score": 50.0, "reason": "USE_TYPO_METRICS_clip_risk", "suggested_flag": "--compat-word"})
        if ext["present_vi_count"] > 0 and not cp1258_set:
            suspect_items.append({"id": "cp1258", "severity": "warn", "score": 25.0, "reason": "missing_cp1258_bit8", "suggested_flag": "--fix"})
        if dup_feats:
            suspect_items.append({"id": "dup_ot_features", "severity": "warn", "score": float(len(dup_feats) * 10), "reason": "duplicate_ot_features", "count": len(dup_feats), "suggested_flag": "--fix"})
        if cff_mismatches:
            suspect_items.append({"id": "cff_widths", "severity": "error", "score": float(len(cff_mismatches) * 10), "reason": "cff_width_mismatch", "count": len(cff_mismatches)})
        if lsb_mismatches:
            suspect_items.append({"id": "ttf_lsb", "severity": "warn", "score": float(len(lsb_mismatches) * 5), "reason": "ttf_lsb_mismatch", "count": len(lsb_mismatches)})
        if hint_res.get("status") == "FAIL":
            suspect_items.append({"id": "ft_hinting", "severity": "error", "score": 80.0, "reason": "freetype_hinting_fail", "count": len(hint_res.get("failed_glyphs") or [])})
        suspect_items.sort(key=lambda x: (0 if x["severity"] == "error" else 1, -float(x["score"]), x["id"]))

        return {
            "passed": passed,
            "ink_extents": ext,
            "usWinAscent": win_a,
            "usWinDescent": win_d,
            "sTypoAscender": typo_a,
            "sTypoDescender": typo_d,
            "use_typo_metrics": use_typo,
            "win_ascent_overflow_u": win_ascent_overflow,
            "win_descent_overflow_u": win_descent_overflow,
            "typo_clip_risk": typo_clip_risk,
            "codepage_1258_set": cp1258_set,
            "duplicate_ot_features": dup_feats,
            "cff_width_mismatches": cff_mismatches[:20],
            "ttf_lsb_mismatches": lsb_mismatches[:20],
            "freetype_hinting": hint_res,
            "warnings": warnings,
            "suspect_count": len(suspect_items),
            "suspect_items": suspect_items,
        }
    finally:
        tt.close()
        if src_tt is not None:
            src_tt.close()


def fix_windows_compat(tt: TTFont, *, compat_word: bool = False) -> dict[str, Any]:
    """Apply safe in-place OpenType/OS/2 compatibility fixes to a TTFont.

    - Always safe for ASS/libass (does NOT shift baseline or line-height):
        * Upgrades OS/2 v0 -> v1 if needed, sets `ulCodePageRange1` bit 8 (Windows-1258)
          and exact Vietnamese Unicode range bits (`Latin-1 Sup`, `Ext-A`, `Ext-B`, `Combining`, `Ext-Add`).
        * Clears false monospace flags (`post.isFixedPitch`, CFF `isFixedPitch`, `panose.bProportion == 9`)
          when the font is proportional (> 3 distinct advance widths).
        * Deduplicates duplicate feature tags inside GSUB/GPOS `LangSys`.
    - Only when `compat_word=True` (for Word/Office/GDI use outside locked-metric ASS):
        * Raises `usWinAscent` / `usWinDescent` to match true ink bounds (preserving `hhea`/`sTypo`).
        * Clears `fsSelection` bit 7 (`USE_TYPO_METRICS`) if `sTypoAscender` would clip ink.
    """
    actions: list[str] = []
    ext = measure_vi_ink_extents(tt)
    os2 = tt["OS/2"] if "OS/2" in tt else None
    cm = tt.getBestCmap() or {}

    if os2 is not None and ext["present_vi_count"] > 0:
        if int(getattr(os2, "version", 0)) < 1:
            os2.version = 1
            if not hasattr(os2, "ulCodePageRange1"):
                os2.ulCodePageRange1 = 0
            if not hasattr(os2, "ulCodePageRange2"):
                os2.ulCodePageRange2 = 0
            actions.append("upgraded_os2_to_v1")

        if hasattr(os2, "ulCodePageRange1"):
            old_cp = int(os2.ulCodePageRange1)
            new_cp = old_cp | BIT_CP1258_VIETNAMESE
            if new_cp != old_cp:
                os2.ulCodePageRange1 = new_cp
                actions.append("enabled_cp1258_bit8")

        if hasattr(os2, "ulUnicodeRange1"):
            old_u1 = int(os2.ulUnicodeRange1)
            add_bits = BIT_UNI_LATIN1_SUP | BIT_UNI_LATIN_EXT_A | BIT_UNI_LATIN_EXT_ADD
            if any(cp in cm for cp in (0x01A0, 0x01A1, 0x01AF, 0x01B0)):
                add_bits |= BIT_UNI_LATIN_EXT_B
            if any(cp in cm for cp in (0x0300, 0x0301, 0x0303, 0x0309, 0x0323)):
                add_bits |= BIT_UNI_COMBINING
            new_u1 = old_u1 | add_bits
            if new_u1 != old_u1:
                os2.ulUnicodeRange1 = new_u1
                actions.append("enabled_vi_unicode_ranges")

        if compat_word:
            req_win_a = int(math.ceil(max(0.0, float(ext["all_ymax"]))))
            req_win_d = int(math.ceil(abs(min(0.0, float(ext["all_ymin"])))))
            if req_win_a > int(os2.usWinAscent):
                os2.usWinAscent = req_win_a
                actions.append(f"raised_usWinAscent={req_win_a}")
            if req_win_d > int(os2.usWinDescent):
                os2.usWinDescent = req_win_d
                actions.append(f"raised_usWinDescent={req_win_d}")
            if (int(os2.fsSelection) & BIT_USE_TYPO_METRICS) and (
                int(os2.sTypoAscender) < req_win_a or abs(min(0, int(os2.sTypoDescender))) < req_win_d
            ):
                os2.fsSelection = int(os2.fsSelection) & ~BIT_USE_TYPO_METRICS
                actions.append("cleared_USE_TYPO_METRICS_bit7")

    # Monospace flag sanitization for proportional fonts
    if "hmtx" in tt:
        advs = {int(v[0]) for v in tt["hmtx"].metrics.values() if int(v[0]) > 0}
        if len(advs) > 3:
            if "post" in tt and getattr(tt["post"], "isFixedPitch", 0):
                tt["post"].isFixedPitch = 0
                actions.append("cleared_post_isFixedPitch")
            if "CFF " in tt:
                top = tt["CFF "].cff.topDictIndex[0]
                if getattr(top, "isFixedPitch", False):
                    top.isFixedPitch = False
                    actions.append("cleared_cff_isFixedPitch")
            if os2 is not None and getattr(os2, "panose", None) is not None:
                if getattr(os2.panose, "bProportion", 0) == 9:
                    os2.panose.bProportion = 0
                    actions.append("cleared_panose_monospace")

    merged = dedup_ot_features(tt)
    if merged:
        actions.append(f"dedup_ot_features={merged}")

    return {"actions": actions, "ink_extents": ext}


def _estimate_stem_slant_deg(tt: TTFont, x_h: float) -> float:
    """Estimate true italic slant angle (deg) from straight stems (`l`, `I`, `H`)."""
    cm = tt.getBestCmap() or {}
    angles: list[float] = []
    for ch in ("l", "I", "H"):
        gn = cm.get(ord(ch))
        if not gn:
            continue
        rings = _flatten_rings(tt, gn, steps=8)
        pts = [p for r in rings for p in r]
        if len(pts) < 8:
            continue
        y0 = min(p[1] for p in pts)
        y1 = max(p[1] for p in pts)
        h = y1 - y0
        if h < 0.4 * x_h:
            continue
        # Sample leftmost X across 15 slices in [25%, 75%] height
        xs_s: list[float] = []
        ys_s: list[float] = []
        band_half = max(2.0, 0.025 * h)
        for k in range(15):
            yk = y0 + (0.25 + 0.50 * (k / 14.0)) * h
            near = [p[0] for p in pts if abs(p[1] - yk) <= band_half]
            if near:
                xs_s.append(min(near))
                ys_s.append(yk)
        if len(ys_s) < 6:
            continue
        my = sum(ys_s) / len(ys_s)
        mx = sum(xs_s) / len(xs_s)
        syy = sum((y - my) ** 2 for y in ys_s)
        if syy <= 1e-6:
            continue
        slope = sum((y - my) * (x - mx) for x, y in zip(xs_s, ys_s)) / syy
        # Reject non-linear/curved stems via residual std
        res = [x - (slope * (y - my) + mx) for x, y in zip(xs_s, ys_s)]
        std = math.sqrt(sum(r * r for r in res) / len(res))
        if std < 0.025 * max(1.0, x_h):
            angles.append(math.degrees(math.atan(slope)))
    if not angles:
        post_it = -float(getattr(tt["post"], "italicAngle", 0.0) or 0.0) if "post" in tt else 0.0
        return round(post_it, 2) if abs(post_it) >= 1.5 else 0.0
    med = float(statistics.median(angles))
    return 0.0 if abs(med) < 1.5 else round(med, 2)


def _deskew_rings(rings: list[list[tuple[float, float]]], tan_s: float) -> list[list[tuple[float, float]]]:
    if abs(tan_s) < 1e-6:
        return rings
    return [[(x - y * tan_s, y) for x, y in r] for r in rings]


def _rings_bbox(rings: list[list[tuple[float, float]]]) -> tuple[float, float, float, float] | None:
    pts = [p for r in rings for p in r]
    if not pts:
        return None
    return (
        min(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[0] for p in pts),
        max(p[1] for p in pts),
    )


def _quarter_top_axis_x(rings: list[list[tuple[float, float]]]) -> float | None:
    """Compute horizontal midpoint of ink in the top 25% band of a deskewed base glyph."""
    bb = _rings_bbox(rings)
    if not bb:
        return None
    y_bot = max(0.0, bb[1])
    y_top = bb[3]
    y_cut = y_top - 0.25 * max(1.0, y_top - y_bot)
    xs = [p[0] for r in rings for p in r if p[1] >= y_cut]
    if not xs:
        return 0.5 * (bb[0] + bb[2])
    return 0.5 * (min(xs) + max(xs))


def audit_diacritic_consistency(
    font_path: str | Path,
    *,
    face_idx: int = 0,
    max_y_dev_ratio: float = 0.05,
    max_dx_dev_ratio: float = 0.05,
    max_stack_dev_ratio: float = 0.04,
) -> dict[str, Any]:
    """Italic-deskewed quantitative diacritic consistency audit (`y`, `dx`, `sdx`/`sdy`).

    Deskews outlines by measured stem slant (`l/I/H`), segments mark contours above
    each base letter's top, and checks:
      - `y`: vertical top/bottom consistency per `(case, mark_class)` (default `0.05 * H`).
      - `dx`: horizontal offset from base glyph's 1/4-top optical axis (default `0.05 * H`).
      - `sdx` / `sdy`: stacked tone offset relative to circumflex/breve (default `0.04 * H`).
    """
    tt = TTFont(str(font_path), fontNumber=face_idx, recalcBBoxes=False)
    try:
        cm = tt.getBestCmap() or {}
        x_bb = _glyph_ink_bounds(tt, cm.get(ord("x"), "")) if ord("x") in cm else None
        h_bb = _glyph_ink_bounds(tt, cm.get(ord("H"), "")) if ord("H") in cm else None
        x_h = float(x_bb[3] - x_bb[1]) if x_bb and (x_bb[3] > x_bb[1]) else 500.0
        cap_h = float(h_bb[3] - h_bb[1]) if h_bb and (h_bb[3] > h_bb[1]) else 700.0
        slant_deg = _estimate_stem_slant_deg(tt, x_h)
        tan_s = math.tan(math.radians(slant_deg))

        base_axis_cache: dict[str, tuple[float, float]] = {}

        def _base_info(base_ch: str) -> tuple[float, float] | None:
            if base_ch in base_axis_cache:
                return base_axis_cache[base_ch]
            gn = cm.get(ord(base_ch))
            if not gn:
                return None
            rings = _deskew_rings(_flatten_rings(tt, gn, steps=8), tan_s)
            bb = _rings_bbox(rings)
            ax = _quarter_top_axis_x(rings)
            if not bb or ax is None:
                return None
            base_axis_cache[base_ch] = (ax, bb[3])
            return (ax, bb[3])

        y_groups: dict[str, list[tuple[str, float]]] = {}
        dx_groups: dict[str, list[tuple[str, float]]] = {}
        sdx_groups: dict[str, list[tuple[str, float]]] = {}
        sdy_groups: dict[str, list[tuple[str, float]]] = {}

        for ch in VI_ALL:
            if ch in ("đ", "Đ"):
                continue
            gname = cm.get(ord(ch))
            if not gname:
                continue
            nfd = unicodedata.normalize("NFD", ch)
            base = nfd[0]
            marks = set(nfd[1:])
            if "\u0323" in marks and len(marks) == 1:
                continue
            if base in ("i", "I", "y", "Y"):
                continue
            has_circ = "\u0302" in marks
            has_breve = "\u0306" in marks
            has_horn = "\u031b" in marks
            top_tones = marks & {"\u0301", "\u0300", "\u0309", "\u0303"}
            if not (has_circ or has_breve or has_horn or top_tones):
                continue

            rings = _deskew_rings(_flatten_rings(tt, gname, steps=8), tan_s)
            bb = _rings_bbox(rings)
            if not bb:
                continue

            case_k = "uc" if ch.isupper() else "lc"
            ref_h = cap_h if ch.isupper() else x_h
            tone_tag = (
                "acute" if "\u0301" in top_tones else
                "grave" if "\u0300" in top_tones else
                "hook" if "\u0309" in top_tones else
                "tilde" if "\u0303" in top_tones else ""
            )
            if has_circ and tone_tag:
                mk_k = f"circ_{tone_tag}"
            elif has_breve and tone_tag:
                mk_k = f"breve_{tone_tag}"
            elif has_horn and tone_tag:
                mk_k = f"horn_{tone_tag}"
            elif has_circ:
                mk_k = "circ"
            elif has_breve:
                mk_k = "breve"
            elif has_horn:
                mk_k = "horn"
            else:
                mk_k = f"single_{tone_tag}"
            gkey = f"{case_k}:{mk_k}"
            y_groups.setdefault(gkey, []).append((ch, float(bb[3])))

            # Segment mark contours above base top for dx / stacked sdx, sdy
            binfo = _base_info(base)
            if binfo is not None and not has_horn:
                base_ax, base_top = binfo
                above_bbs: list[tuple[float, float, float, float]] = []
                for r in rings:
                    rbb = _rings_bbox([r])
                    if rbb and rbb[1] > base_top - 0.04 * ref_h:
                        above_bbs.append(rbb)
                if above_bbs:
                    # Merge overlapping contours into mark clusters
                    clusters: list[list[float]] = []
                    for rbb in sorted(above_bbs, key=lambda b: b[1]):
                        merged_c = False
                        for cl in clusters:
                            if not (rbb[2] < cl[0] - 2 or rbb[0] > cl[2] + 2 or rbb[3] < cl[1] - 2 or rbb[1] > cl[3] + 2):
                                cl[0] = min(cl[0], rbb[0])
                                cl[1] = min(cl[1], rbb[1])
                                cl[2] = max(cl[2], rbb[2])
                                cl[3] = max(cl[3], rbb[3])
                                merged_c = True
                                break
                        if not merged_c:
                            clusters.append([rbb[0], rbb[1], rbb[2], rbb[3]])
                    clusters.sort(key=lambda c: c[1])
                    first_cx = 0.5 * (clusters[0][0] + clusters[0][2])
                    dx_groups.setdefault(gkey, []).append((ch, (first_cx - base_ax) / max(1.0, ref_h)))
                    if (has_circ or has_breve) and top_tones and len(clusters) >= 2:
                        tone_key = f"{case_k}:{'circ' if has_circ else 'breve'}_{next(iter(top_tones))}"
                        mod_cl = clusters[0]
                        tone_cl = clusters[-1]
                        mod_cx = 0.5 * (mod_cl[0] + mod_cl[2])
                        tone_cx = 0.5 * (tone_cl[0] + tone_cl[2])
                        sdx_groups.setdefault(tone_key, []).append((ch, (tone_cx - mod_cx) / max(1.0, ref_h)))
                        sdy_groups.setdefault(tone_key, []).append((ch, (tone_cl[1] - mod_cl[3]) / max(1.0, ref_h)))

        outliers: list[dict[str, Any]] = []
        group_stats: dict[str, dict[str, Any]] = {}

        for gkey, items in sorted(y_groups.items()):
            if len(items) < 3:
                continue
            ref_h = cap_h if gkey.startswith("uc:") else x_h
            ys = [y for _, y in items]
            med = float(statistics.median(ys))
            max_dev = 0.0
            for ch, y in items:
                dev_ratio = abs(y - med) / max(1.0, ref_h)
                max_dev = max(max_dev, dev_ratio)
                if dev_ratio > max_y_dev_ratio:
                    outliers.append({
                        "metric": "y",
                        "group": gkey,
                        "char": ch,
                        "value": round(y, 1),
                        "median": round(med, 1),
                        "dev_ratio": round(dev_ratio, 4),
                    })
            group_stats[gkey] = {
                "count": len(items),
                "median_ymax": round(med, 1),
                "max_y_dev_ratio": round(max_dev, 4),
            }

        for gkey, items in sorted(dx_groups.items()):
            if len(items) < 3:
                continue
            vals = [v for _, v in items]
            med = float(statistics.median(vals))
            for ch, v in items:
                dev = abs(v - med)
                if dev > max_dx_dev_ratio:
                    outliers.append({
                        "metric": "dx",
                        "group": gkey,
                        "char": ch,
                        "value": round(v, 4),
                        "median": round(med, 4),
                        "dev_ratio": round(dev, 4),
                    })

        for metric_name, grp in (("sdx", sdx_groups), ("sdy", sdy_groups)):
            for gkey, items in sorted(grp.items()):
                if len(items) < 3:
                    continue
                vals = [v for _, v in items]
                med = float(statistics.median(vals))
                for ch, v in items:
                    dev = abs(v - med)
                    if dev > max_stack_dev_ratio:
                        outliers.append({
                            "metric": metric_name,
                            "group": gkey,
                            "char": ch,
                            "value": round(v, 4),
                            "median": round(med, 4),
                            "dev_ratio": round(dev, 4),
                        })

        outliers.sort(key=lambda o: (-float(o.get("dev_ratio", 0.0)), str(o.get("metric", "")), str(o.get("char", ""))))
        _metric_to_set = {"y": "dy", "dx": "dx", "sdx": "tone_dx", "sdy": "tone_dy"}
        suspect_items = [
            {
                "id": f"diac:{o['metric']}:{o['char']}",
                "severity": "error" if float(o["dev_ratio"]) >= 0.14 else "warn",
                "score": round(float(o["dev_ratio"]) * 100.0, 2),
                "reason": f"diacritic_{o['metric']}_outlier",
                "char": o["char"],
                "group": o["group"],
                "dev_ratio": o["dev_ratio"],
                "suggested_set": f"glyphs.{o['char']}.{_metric_to_set.get(o['metric'], 'dy')}=...",
            }
            for o in outliers[:32]
        ]

        return {
            "passed": len(outliers) == 0,
            "slant_deg_measured": slant_deg,
            "x_height": round(x_h, 1),
            "cap_height": round(cap_h, 1),
            "groups": group_stats,
            "outliers": outliers[:32],
            "suspect_count": len(outliers),
            "suspect_items": suspect_items,
        }
    finally:
        tt.close()


_DEFAULT_DIACRITIC_SAMPLES = (
    "á", "à", "ả", "ã", "ạ", "ă", "â", "ấ", "ầ", "ắ", "ề", "ệ",
    "ộ", "ơ", "ớ", "ư", "ứ", "ự", "đ", "Đ", "Ơ", "Ư", "Ấ", "Ề", "Ự",
)


def _ring_area_perim(ring: list[tuple[float, float]]) -> tuple[float, float]:
    """Return signed polygon area (shoelace) and perimeter for a closed ring."""
    n = len(ring)
    if n < 3:
        return 0.0, 0.0
    area2 = 0.0
    perim = 0.0
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        area2 += x0 * y1 - x1 * y0
        perim += math.hypot(x1 - x0, y1 - y0)
    return 0.5 * area2, perim


def _estimate_base_stem_width(tt: TTFont, tan_s: float, x_h: float) -> float | None:
    """Measure median horizontal stem stroke width from straight glyphs (I/l/H/n)."""
    cm = tt.getBestCmap() or {}
    widths: list[float] = []
    for ch in ("I", "l", "H", "n"):
        gn = cm.get(ord(ch))
        if not gn:
            continue
        rings = _deskew_rings(_flatten_rings(tt, gn, steps=8), tan_s)
        bb = _rings_bbox(rings)
        if not bb or (bb[3] - bb[1]) < 0.4 * x_h:
            continue
        y0, y1 = bb[1], bb[3]
        for frac in (0.40, 0.50, 0.60):
            ys = y0 + frac * (y1 - y0)
            xs: list[float] = []
            for r in rings:
                rn = len(r)
                for i in range(rn):
                    ax, ay = r[i]
                    bx, by = r[(i + 1) % rn]
                    if (ay <= ys < by) or (by <= ys < ay):
                        t = (ys - ay) / (by - ay)
                        xs.append(ax + t * (bx - ax))
            xs.sort()
            if len(xs) >= 2:
                runs = [xs[j + 1] - xs[j] for j in range(0, len(xs) - 1, 2) if xs[j + 1] - xs[j] > 1.0]
                if runs:
                    widths.append(min(runs))
    return float(statistics.median(widths)) if widths else None


def _estimate_cluster_stroke_width(rings: list[list[tuple[float, float]]]) -> float | None:
    """Estimate mean stroke thickness of mark contours via 2 * |net_area| / perimeter."""
    if not rings:
        return None
    total_area = 0.0
    total_perim = 0.0
    for r in rings:
        a, p = _ring_area_perim(r)
        total_area += a
        total_perim += p
    net_area = abs(total_area)
    if total_perim <= 1e-6 or net_area <= 1e-6:
        return None
    # Subtract hole perimeters cleanly isn't needed for thin strokes; clamp sanity ratio.
    return float(2.0 * net_area / total_perim)


def _cluster_rings_by_bbox(
    rings_with_bb: list[tuple[list[tuple[float, float]], tuple[float, float, float, float]]],
    pad: float = 2.0,
) -> list[dict[str, Any]]:
    """Merge overlapping/adjacent rings into distinct mark clusters sorted bottom-to-top."""
    clusters: list[dict[str, Any]] = []
    for r, rbb in sorted(rings_with_bb, key=lambda item: item[1][1]):
        merged = False
        for cl in clusters:
            bb = cl["bbox"]
            if not (rbb[2] < bb[0] - pad or rbb[0] > bb[2] + pad or rbb[3] < bb[1] - pad or rbb[1] > bb[3] + pad):
                cl["bbox"] = (
                    min(bb[0], rbb[0]),
                    min(bb[1], rbb[1]),
                    max(bb[2], rbb[2]),
                    max(bb[3], rbb[3]),
                )
                cl["rings"].append(r)
                merged = True
                break
        if not merged:
            clusters.append({"bbox": rbb, "rings": [r]})
    clusters.sort(key=lambda cl: cl["bbox"][1])
    return clusters


def measure_diacritic_metrics(
    font_path: str | Path,
    text: str | None = None,
    *,
    face_idx: int = 0,
    max_samples: int = 40,
) -> list[dict[str, Any]]:
    """Compute exact UPM per-glyph diacritic geometry for Tier-2 tweak decisions.

    Returns a list of dicts with keys:
      - `char`
      - `base_to_mark_gap_upm`
      - `mark_to_tone_gap_upm`
      - `mark_vs_stem_stroke_ratio`
      - `right_clearance_upm`
      - `slant_delta_deg`
    """
    tt = TTFont(str(font_path), fontNumber=face_idx, recalcBBoxes=False)
    try:
        cm = tt.getBestCmap() or {}
        hmtx = tt["hmtx"].metrics if "hmtx" in tt else {}
        x_bb = _glyph_ink_bounds(tt, cm.get(ord("x"), "")) if ord("x") in cm else None
        h_bb = _glyph_ink_bounds(tt, cm.get(ord("H"), "")) if ord("H") in cm else None
        x_h = float(x_bb[3] - x_bb[1]) if x_bb and (x_bb[3] > x_bb[1]) else 500.0
        cap_h = float(h_bb[3] - h_bb[1]) if h_bb and (h_bb[3] > h_bb[1]) else 700.0
        slant_deg = _estimate_stem_slant_deg(tt, x_h)
        tan_s = math.tan(math.radians(slant_deg))
        base_stem_w = _estimate_base_stem_width(tt, tan_s, x_h)

        # Pick unique Vietnamese glyphs present in text (falling back to canonical samples).
        if text:
            seen_ch: set[str] = set()
            candidates: list[str] = []
            for ch in unicodedata.normalize("NFC", text):
                if ch in VI_ALL and ch not in seen_ch and ord(ch) in cm:
                    seen_ch.add(ch)
                    candidates.append(ch)
            if not candidates:
                candidates = [ch for ch in _DEFAULT_DIACRITIC_SAMPLES if ord(ch) in cm]
        else:
            candidates = [ch for ch in _DEFAULT_DIACRITIC_SAMPLES if ord(ch) in cm]
        candidates = candidates[:max(1, int(max_samples))]

        base_cache: dict[str, tuple[tuple[float, float, float, float], float] | None] = {}

        def _get_base_info(base_ch: str, marks: set[str] | None = None):
            above_marks = {"\u0300", "\u0301", "\u0302", "\u0303", "\u0306", "\u0309"}
            use_dotless = base_ch == "i" and bool(marks and (marks & above_marks))
            cache_key = "dotlessi" if use_dotless else base_ch
            if cache_key in base_cache:
                return base_cache[cache_key]
            gn = None
            if use_dotless:
                gn = cm.get(0x0131) or ("dotlessi" if "dotlessi" in tt.getGlyphOrder() else None)
            if not gn:
                lookup_ch = "d" if base_ch == "đ" else ("D" if base_ch == "Đ" else base_ch)
                gn = cm.get(ord(lookup_ch))
            if not gn:
                base_cache[cache_key] = None
                return None
            b_rings = _deskew_rings(_flatten_rings(tt, gn, steps=8), tan_s)
            b_bb = _rings_bbox(b_rings)
            b_ax = _quarter_top_axis_x(b_rings)
            if not b_bb or b_ax is None:
                base_cache[cache_key] = None
                return None
            base_cache[cache_key] = (b_bb, b_ax)
            return base_cache[cache_key]

        results: list[dict[str, Any]] = []
        for ch in candidates:
            gn = cm.get(ord(ch))
            if not gn:
                continue
            raw_rings = _flatten_rings(tt, gn, steps=8)
            raw_bb = _rings_bbox(raw_rings)
            if not raw_bb:
                continue
            adv_w = float(hmtx[gn][0]) if gn in hmtx else float(raw_bb[2])
            right_clearance = round(adv_w - float(raw_bb[2]), 2)

            deskew_rings = _deskew_rings(raw_rings, tan_s)
            nfd = unicodedata.normalize("NFD", ch)
            base_ch = nfd[0]
            marks = set(nfd[1:])
            has_circ = "\u0302" in marks
            has_breve = "\u0306" in marks
            has_horn = "\u031b" in marks
            has_dot_below = "\u0323" in marks
            top_tones = marks & {"\u0301", "\u0300", "\u0309", "\u0303"}
            ref_h = cap_h if ch.isupper() else x_h

            binfo = _get_base_info(base_ch, marks)
            base_to_mark_gap = None
            mark_to_tone_gap = None
            mark_vs_stem_ratio = None
            slant_delta_deg = 0.0

            if binfo is not None:
                b_bb, b_ax = binfo
                base_bot, base_top = b_bb[1], b_bb[3]
                above_items: list[tuple[list[tuple[float, float]], tuple[float, float, float, float]]] = []
                below_items: list[tuple[list[tuple[float, float]], tuple[float, float, float, float]]] = []
                for r in deskew_rings:
                    rbb = _rings_bbox([r])
                    if not rbb:
                        continue
                    if rbb[1] > base_top - 0.04 * ref_h:
                        above_items.append((r, rbb))
                    elif rbb[3] < base_bot + 0.04 * ref_h:
                        below_items.append((r, rbb))

                above_clusters = _cluster_rings_by_bbox(above_items) if above_items else []
                below_clusters = _cluster_rings_by_bbox(below_items) if below_items else []

                if above_clusters:
                    # For compact side-by-side stacked glyphs (e.g. DejaVu Sans `ấ`), distinct
                    # modifier and tone contours can slightly overlap in Y and merge into 1 bbox.
                    if (has_circ or has_breve) and top_tones and len(above_clusters) < 2 and len(above_items) >= 2:
                        sorted_items = sorted(above_items, key=lambda it: 0.5 * (it[1][1] + it[1][3]))
                        first_cl = {"bbox": sorted_items[0][1], "rings": [sorted_items[0][0]]}
                        tone_cl = {"bbox": sorted_items[-1][1], "rings": [sorted_items[-1][0]]}
                        base_to_mark_gap = round(float(first_cl["bbox"][1] - base_top), 2)
                        mark_to_tone_gap = round(float(tone_cl["bbox"][1] - first_cl["bbox"][3]), 2)
                    else:
                        first_cl = above_clusters[0]
                        base_to_mark_gap = round(float(first_cl["bbox"][1] - base_top), 2)
                        if (has_circ or has_breve) and top_tones and len(above_clusters) >= 2:
                            mod_cl = above_clusters[0]
                            tone_cl = above_clusters[-1]
                            mark_to_tone_gap = round(float(tone_cl["bbox"][1] - mod_cl["bbox"][3]), 2)

                    all_mark_rings = [r for cl in above_clusters for r in cl["rings"]]
                    mark_sw = _estimate_cluster_stroke_width(all_mark_rings)
                    if mark_sw is not None and base_stem_w is not None and base_stem_w > 1e-6:
                        mark_vs_stem_ratio = round(mark_sw / base_stem_w, 3)

                    first_cx = 0.5 * (first_cl["bbox"][0] + first_cl["bbox"][2])
                    first_cy = 0.5 * (first_cl["bbox"][1] + first_cl["bbox"][3])
                    dy = first_cy - base_top
                    if dy > 0.05 * ref_h:
                        slant_delta_deg = round(math.degrees(math.atan2(first_cx - b_ax, dy)), 2)
                elif has_dot_below and below_clusters:
                    dot_cl = below_clusters[-1]
                    base_to_mark_gap = round(float(base_bot - dot_cl["bbox"][3]), 2)
                    mark_sw = _estimate_cluster_stroke_width(dot_cl["rings"])
                    if mark_sw is not None and base_stem_w is not None and base_stem_w > 1e-6:
                        mark_vs_stem_ratio = round(mark_sw / base_stem_w, 3)
                elif has_horn:
                    # Measure protruding horn horizontally relative to deskewed base right edge.
                    horn_rings: list[list[tuple[float, float]]] = []
                    for r in deskew_rings:
                        rbb = _rings_bbox([r])
                        if rbb is not None and rbb[0] > b_bb[2] - 0.15 * ref_h:
                            horn_rings.append(r)
                    if horn_rings:
                        mark_sw = _estimate_cluster_stroke_width(horn_rings)
                        if mark_sw is not None and base_stem_w is not None and base_stem_w > 1e-6:
                            mark_vs_stem_ratio = round(mark_sw / base_stem_w, 3)

            results.append({
                "char": ch,
                "base_to_mark_gap_upm": base_to_mark_gap,
                "mark_to_tone_gap_upm": mark_to_tone_gap,
                "mark_vs_stem_stroke_ratio": mark_vs_stem_ratio,
                "right_clearance_upm": right_clearance,
                "slant_delta_deg": slant_delta_deg,
            })
        return results
    finally:
        tt.close()


if __name__ == "__main__":
    import json as _json
    import sys as _sys
    print(_json.dumps({
        "ok": False,
        "error": {
            "code": "internal_module",
            "message": "font_vi_qa.py is an internal helper module, not a standalone CLI entry-point.",
            "use_entrypoint": "python3 scripts/font_vi_patch.py qa --schema --compact",
        },
    }, ensure_ascii=False, separators=(",", ":")), file=_sys.stderr)
    raise SystemExit(2)
