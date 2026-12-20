#!/usr/bin/env python3
"""FontForge subprocess contour helper for font_vi_patch.py (runs under /usr/bin/python3)."""

from __future__ import annotations

import json
import sys

try:
    import fontforge
except ImportError:
    fontforge = None  # type: ignore[assignment]


class _OpsRecorder:
    """Minimal segment pen recording FontForge cubic drawing ops."""

    def __init__(self):
        self.ops: list[list] = []

    def moveTo(self, pt):
        self.ops.append(["moveTo", [[float(pt[0]), float(pt[1])]]])

    def lineTo(self, pt):
        self.ops.append(["lineTo", [[float(pt[0]), float(pt[1])]]])

    def curveTo(self, pt1, pt2, pt3):
        self.ops.append(["curveTo", [[float(pt1[0]), float(pt1[1])], [float(pt2[0]), float(pt2[1])], [float(pt3[0]), float(pt3[1])]]])

    def qCurveTo(self, *pts):
        self.ops.append(["qCurveTo", [[float(p[0]), float(p[1])] for p in pts]])

    def closePath(self):
        self.ops.append(["closePath", []])

    def endPath(self):
        self.ops.append(["endPath", []])


def _replay_ops(pen, ops: list[list]) -> None:
    for op, args in ops:
        if op == "moveTo":
            pen.moveTo(tuple(args[0]))
        elif op == "lineTo":
            pen.lineTo(tuple(args[0]))
        elif op == "curveTo":
            pen.curveTo(tuple(args[0]), tuple(args[1]), tuple(args[2]))
        elif op == "qCurveTo":
            pen.qCurveTo(*(tuple(p) for p in args))
        elif op == "closePath":
            pen.closePath()
        elif op == "endPath":
            pen.endPath()


def _clean_glyph_outline(g: fontforge.glyph, *, is_distressed: bool = False, simplify_err: float = 0.0) -> None:
    """Normalize winding, insert missing extrema, optionally simplify, and round coordinates."""
    if not is_distressed:
        g.correctDirection()
        try:
            g.addExtrema()
        except Exception:
            pass
        if simplify_err > 0.0:
            try:
                g.simplify(float(simplify_err), ("setstarttoextremum",))
            except Exception:
                pass
        try:
            g.round()
        except Exception:
            pass


def _run_offset_contour(font: fontforge.font, ops: list[list], delta_r: float) -> list[list]:
    if abs(delta_r) < 1.0:
        return ops
    g = font.createChar(-1, "_tmp_off")
    g.clear()
    pen = g.glyphPen()
    _replay_ops(pen, ops)
    pen = None
    g.correctDirection()
    g.stroke("circular", float(2.0 * abs(delta_r)), "round", "round")

    out_layer = fontforge.layer()
    if delta_r > 0:
        for c in g.layers[1]:
            if c.isClockwise():
                out_layer += c
    else:
        for c in g.layers[1]:
            if not c.isClockwise():
                c2 = c.dup()
                c2.reverseDirection()
                out_layer += c2
    if len(out_layer) == 0:
        return ops
    g.layers[1] = out_layer
    g.removeOverlap()
    _clean_glyph_outline(g, is_distressed=False, simplify_err=0.8)
    if len(g.layers[1]) == 0:
        return ops
    rec = _OpsRecorder()
    g.draw(rec)
    return rec.ops if rec.ops else ops


def _run_weld(font: fontforge.font, contours_ops: list[list[list]]) -> list[list]:
    g = font.createChar(-1, "_tmp_weld")
    g.clear()
    pen = g.glyphPen()
    for ops in contours_ops:
        _replay_ops(pen, ops)
    pen = None
    g.correctDirection()
    g.removeOverlap()
    _clean_glyph_outline(g, is_distressed=False)
    if len(g.layers[1]) == 0:
        flat = []
        for ops in contours_ops:
            flat.extend(ops)
        return flat
    rec = _OpsRecorder()
    g.draw(rec)
    return rec.ops


def _build_glyph_from_contours_ops(
    font: fontforge.font,
    name: str,
    contours_ops: list[list[list]],
    is_distressed: bool = False,
) -> fontforge.glyph:
    g = font.createChar(-1, name)
    g.clear()
    pen = g.glyphPen()
    for ops in contours_ops:
        _replay_ops(pen, ops)
    pen = None
    if not is_distressed:
        g.correctDirection()
    else:
        layer_b = fontforge.layer()
        max_i = -1
        max_area = -1.0
        for i, c in enumerate(g.layers[1]):
            bb = c.boundingBox()
            area = abs(bb[2] - bb[0]) * abs(bb[3] - bb[1])
            if area > max_area:
                max_area = area
                max_i = i
        for i, c in enumerate(g.layers[1]):
            c2 = c.dup()
            if i == max_i and not c2.isClockwise():
                c2.reverseDirection()
            layer_b += c2
        g.layers[1] = layer_b
    return g


def _run_weld_union(
    font: fontforge.font,
    base_ops: list[list[list]],
    add_ops: list[list[list]],
    is_distressed: bool = False,
    add_cuts_ops: list[list[list]] | None = None,
) -> list[list]:
    """Exact boolean union (Base U Add \\ Cuts): keeps base holes intact, forces Add CW, optional Cuts CCW."""
    gb = _build_glyph_from_contours_ops(font, "_tmp_base", base_ops, is_distressed=is_distressed)

    ga = font.createChar(-1, "_tmp_add")
    ga.clear()
    pa = ga.glyphPen()
    for ops in add_ops:
        _replay_ops(pa, ops)
    pa = None
    ga.removeOverlap()
    ga.correctDirection()

    layer = gb.layers[1]
    for c in ga.layers[1]:
        c2 = c.dup()
        if not c2.isClockwise():
            c2.reverseDirection()
        layer += c2
    if add_cuts_ops:
        gc = _build_glyph_from_contours_ops(font, "_tmp_add_cuts", add_cuts_ops, is_distressed=False)
        gc.removeOverlap()
        gc.correctDirection()
        for c in gc.layers[1]:
            c2 = c.dup()
            if c2.isClockwise():
                c2.reverseDirection()
            layer += c2
    gb.layers[1] = layer
    gb.removeOverlap()
    _clean_glyph_outline(gb, is_distressed=is_distressed)
    if len(gb.layers[1]) == 0:
        flat = []
        for ops in base_ops + add_ops:
            flat.extend(ops)
        return flat
    rec = _OpsRecorder()
    gb.draw(rec)
    return rec.ops


def _run_exclude(
    font: fontforge.font,
    base_ops: list[list[list]],
    cut_ops: list[list[list]],
    is_distressed: bool = False,
) -> list[list]:
    """Boolean difference (Base \\ Cut). Note FontForge `gc.exclude(gb.layers[1])` stores `gb \\ gc` in `gc`."""
    gb = _build_glyph_from_contours_ops(font, "_tmp_ex_base", base_ops, is_distressed=is_distressed)
    if not is_distressed:
        gb.removeOverlap()
        gb.correctDirection()
    gc = _build_glyph_from_contours_ops(font, "_tmp_ex_cut", cut_ops, is_distressed=False)
    gc.removeOverlap()
    gc.correctDirection()
    if len(gc.layers[1]) == 0 or len(gb.layers[1]) == 0:
        rec = _OpsRecorder()
        gb.draw(rec)
        return rec.ops
    gc.exclude(gb.layers[1])
    if not is_distressed:
        gc.removeOverlap()
        _clean_glyph_outline(gc, is_distressed=False)
    if len(gc.layers[1]) == 0:
        rec = _OpsRecorder()
        gb.draw(rec)
        return rec.ops
    rec = _OpsRecorder()
    gc.draw(rec)
    return rec.ops


def _shift_ops(ops: list[list], dx: float, dy: float) -> list[list]:
    """Translate FontForge cubic/quadratic drawing ops by (dx, dy)."""
    out: list[list] = []
    for op, args in ops:
        out.append([op, [[float(p[0]) + dx, float(p[1]) + dy] for p in args]])
    return out


def _run_hollow_mark(
    font: fontforge.font,
    contours_ops: list[list[list]],
    wall_w: float,
    inflate_w: float = 0.0,
    shadow_dx: float = 0.0,
    shadow_dy: float = 0.0,
) -> list[list]:
    """Create a true hollow outline contour (CW outer + CCW inner) with optional 3D shadow."""
    go = _build_glyph_from_contours_ops(font, "_tmp_hol_base", contours_ops, is_distressed=False)
    go.removeOverlap()
    go.correctDirection()
    rec_o = _OpsRecorder()
    go.draw(rec_o)
    outer_ops = rec_o.ops
    if inflate_w >= 1.0:
        inf_ops = []
        for single_ops in contours_ops:
            inf_ops.extend(_run_offset_contour(font, single_ops, inflate_w))
        if inf_ops:
            go2 = _build_glyph_from_contours_ops(font, "_tmp_hol_inf", [inf_ops], is_distressed=False)
            go2.removeOverlap()
            go2.correctDirection()
            if len(go2.layers[1]) > 0:
                go = go2
                rec_o = _OpsRecorder()
                go.draw(rec_o)
                outer_ops = rec_o.ops

    if wall_w < 1.5 or not outer_ops:
        return outer_ops

    inner_ops = _run_offset_contour(font, outer_ops, -wall_w)
    if not inner_ops:
        return outer_ops

    gi = _build_glyph_from_contours_ops(font, "_tmp_hol_in", [inner_ops], is_distressed=False)
    gi.removeOverlap()
    gi.correctDirection()
    if len(gi.layers[1]) == 0:
        return outer_ops

    obb = go.boundingBox()
    ibb = gi.boundingBox()
    o_area = max(1.0, (obb[2] - obb[0]) * (obb[3] - obb[1]))
    i_area = max(0.0, (ibb[2] - ibb[0]) * (ibb[3] - ibb[1]))
    if i_area < 0.04 * o_area or i_area >= 0.96 * o_area:
        return outer_ops

    outer_target = go.layers[1]
    if abs(shadow_dx) >= 1.0 or abs(shadow_dy) >= 1.0:
        shifted_ops = _shift_ops(outer_ops, shadow_dx, shadow_dy)
        go_ext = font.createChar(-1, "_tmp_hol_ext")
        go_ext.clear()
        pe = go_ext.glyphPen()
        _replay_ops(pe, outer_ops)
        _replay_ops(pe, shifted_ops)
        pe = None
        fixed_ext = fontforge.layer()
        for c in go_ext.layers[1]:
            c2 = c.dup()
            if not c2.isClockwise():
                c2.reverseDirection()
            fixed_ext += c2
        go_ext.layers[1] = fixed_ext
        go_ext.removeOverlap()
        go_ext.correctDirection()
        if len(go_ext.layers[1]) > 0:
            outer_target = go_ext.layers[1]

    gi.exclude(outer_target)
    gi.removeOverlap()
    _clean_glyph_outline(gi, is_distressed=False)
    if len(gi.layers[1]) == 0:
        return outer_ops
    rec = _OpsRecorder()
    gi.draw(rec)
    return rec.ops


def _run_weld_union_hollow(
    font: fontforge.font,
    base_ops: list[list[list]],
    add_outer_ops: list[list[list]],
    add_inner_ops: list[list[list]],
    shadow_dx: float = 0.0,
    shadow_dy: float = 0.0,
) -> list[list]:
    """Union hollow base with solid outer add (+ optional 3D shadow), then subtract inner hollow channel."""
    ext_outer_ops = list(add_outer_ops)
    if abs(shadow_dx) >= 1.0 or abs(shadow_dy) >= 1.0:
        ext_outer_ops.extend(_shift_ops(op, shadow_dx, shadow_dy) for op in add_outer_ops)
    merged_ops = _run_weld_union(font, base_ops, ext_outer_ops, is_distressed=False)
    if not add_inner_ops:
        return merged_ops
    gb = _build_glyph_from_contours_ops(font, "_tmp_wh_base", [merged_ops], is_distressed=False)
    gb.correctDirection()
    ga = _build_glyph_from_contours_ops(font, "_tmp_wh_in", add_inner_ops, is_distressed=False)
    ga.removeOverlap()
    ga.correctDirection()
    layer = gb.layers[1]
    for c in ga.layers[1]:
        c2 = c.dup()
        if c2.isClockwise():
            c2.reverseDirection()
        layer += c2
    gb.layers[1] = layer
    gb.removeOverlap()
    _clean_glyph_outline(gb, is_distressed=False)
    if len(gb.layers[1]) == 0:
        return merged_ops
    rec = _OpsRecorder()
    gb.draw(rec)
    return rec.ops


def _run_import_svg(font: fontforge.font, svg_path: str) -> list[list]:
    """Import an UPM-calibrated SVG outline into FontForge and return cubic ops."""
    g = font.createChar(-1, "_tmp_svg")
    g.clear()
    g.importOutlines(svg_path)
    g.removeOverlap()
    _clean_glyph_outline(g, is_distressed=False)
    rec = _OpsRecorder()
    g.draw(rec)
    return rec.ops


def main() -> int:
    if len(sys.argv) < 3:
        sys.stderr.write("Usage: font_vi_ff_ops.py <in.json> <out.json>\n")
        return 2
    if fontforge is None:
        sys.stderr.write("ERROR: python3-fontforge is not installed in this Python interpreter.\n")
        return 2
    in_path, out_path = sys.argv[1], sys.argv[2]
    with open(in_path, "r", encoding="utf-8") as f:
        payload = json.load(f)

    font = fontforge.font()
    font.em = int(payload.get("upem", 1000))
    results: dict[str, dict] = {}

    for key, task in payload.get("tasks", {}).items():
        op = task["op"]
        c_ops = task.get("contours_ops", [])
        try:
            if op == "offset":
                delta_r = float(task["delta_r"])
                out_ops = []
                for single_ops in c_ops:
                    out_ops.extend(_run_offset_contour(font, single_ops, delta_r))
                results[key] = {"ok": True, "ops": out_ops}
            elif op == "weld":
                out_ops = _run_weld(font, c_ops)
                results[key] = {"ok": True, "ops": out_ops}
            elif op == "weld_union":
                base_ops = task["base_ops"]
                add_ops = task["add_ops"]
                is_distressed = bool(task.get("is_distressed", False))
                add_cuts_ops = task.get("add_cuts_ops")
                out_ops = _run_weld_union(font, base_ops, add_ops, is_distressed=is_distressed, add_cuts_ops=add_cuts_ops)
                results[key] = {"ok": True, "ops": out_ops}
            elif op == "exclude":
                base_ops = task["base_ops"]
                cut_ops = task["cut_ops"]
                is_distressed = bool(task.get("is_distressed", False))
                out_ops = _run_exclude(font, base_ops, cut_ops, is_distressed=is_distressed)
                results[key] = {"ok": True, "ops": out_ops}
            elif op == "hollow_mark":
                wall_w = float(task["wall_w"])
                inflate_w = float(task.get("inflate_w", 0.0))
                shadow_dx = float(task.get("shadow_dx", 0.0))
                shadow_dy = float(task.get("shadow_dy", 0.0))
                out_ops = _run_hollow_mark(font, c_ops, wall_w=wall_w, inflate_w=inflate_w, shadow_dx=shadow_dx, shadow_dy=shadow_dy)
                results[key] = {"ok": True, "ops": out_ops}
            elif op == "weld_union_hollow":
                base_ops = task["base_ops"]
                add_outer_ops = task["add_outer_ops"]
                add_inner_ops = task.get("add_inner_ops", [])
                shadow_dx = float(task.get("shadow_dx", 0.0))
                shadow_dy = float(task.get("shadow_dy", 0.0))
                out_ops = _run_weld_union_hollow(font, base_ops, add_outer_ops, add_inner_ops, shadow_dx=shadow_dx, shadow_dy=shadow_dy)
                results[key] = {"ok": True, "ops": out_ops}
            elif op == "import_svg":
                svg_path = task["svg_path"]
                out_ops = _run_import_svg(font, svg_path)
                results[key] = {"ok": True, "ops": out_ops}
            else:
                results[key] = {"ok": False, "error": f"Unknown op {op}"}
        except Exception as exc:
            flat = []
            for single_ops in (c_ops or (task.get("base_ops", []) + task.get("add_ops", []))):
                flat.extend(single_ops)
            results[key] = {"ok": False, "error": str(exc), "ops": flat}

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"results": results}, f)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
