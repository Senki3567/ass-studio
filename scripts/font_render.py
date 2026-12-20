#!/usr/bin/env python3
"""Shared safe libass ctypes specimen renderer for ASS Studio font tools.

Internal helper module — imported by `font_db.py` and `font_vi_patch.py`.
Centralizes full `argtypes`/`restype` declarations, `find_library('ass')` None guard,
and deterministic `try/finally` resource cleanup.
"""

from __future__ import annotations

import ctypes as C
from pathlib import Path
import sys
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import _common


class _AssImage(C.Structure):
    pass


_AssImage._fields_ = [
    ("w", C.c_int),
    ("h", C.c_int),
    ("stride", C.c_int),
    ("bitmap", C.POINTER(C.c_ubyte)),
    ("color", C.c_uint32),
    ("x", C.c_int),
    ("y", C.c_int),
    ("next", C.POINTER(_AssImage)),
]


def _load_bound_libass() -> Any | None:
    """Load libass CDLL with complete argtypes/restype declarations, or return None."""
    lib_path = _common.find_libass_path()
    if not lib_path:
        return None
    a = C.CDLL(lib_path)
    a.ass_library_init.restype = C.c_void_p
    a.ass_renderer_init.argtypes = [C.c_void_p]
    a.ass_renderer_init.restype = C.c_void_p
    a.ass_set_frame_size.argtypes = [C.c_void_p, C.c_int, C.c_int]
    a.ass_set_storage_size.argtypes = [C.c_void_p, C.c_int, C.c_int]
    a.ass_set_fonts.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int, C.c_char_p, C.c_int]
    a.ass_add_font.argtypes = [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int]
    a.ass_read_memory.argtypes = [C.c_void_p, C.c_char_p, C.c_size_t, C.c_char_p]
    a.ass_read_memory.restype = C.c_void_p
    a.ass_render_frame.argtypes = [C.c_void_p, C.c_void_p, C.c_longlong, C.POINTER(C.c_int)]
    a.ass_render_frame.restype = C.POINTER(_AssImage)
    a.ass_free_track.argtypes = [C.c_void_p]
    a.ass_renderer_done.argtypes = [C.c_void_p]
    a.ass_library_done.argtypes = [C.c_void_p]
    return a


def render_libass_specimen(
    font_path: str | Path,
    family_name: str,
    text: str,
    *,
    width: int = 1100,
    height: int | None = None,
    font_size: int = 44,
    bold: bool = False,
    italic: bool = False,
    primary_color: str = "&H00141414",
    outline_color: str = "&H00FFFFFF",
    outline: float = 1.5,
    bg_rgb: tuple[float, float, float] = (248.0, 248.0, 248.0),
    capture_messages: bool = True,
) -> tuple[Any | None, dict[str, Any]]:
    """Render an isolated single-font ASS line via libass with safe ctypes bindings.

    Returns `(PIL.Image | None, meta_dict)`. Never crashes when libass is missing.
    """
    a = _load_bound_libass()
    if a is None:
        return None, {"error": "libass unavailable", "rendered_layers": 0}

    np = _common.lazy_numpy("render_libass_specimen")
    Image, _, _ = _common.lazy_pil("render_libass_specimen")

    w = int(width)
    h = int(height) if height is not None else max(90, int(font_size * 2.1))
    libass_msgs: list[str] = []
    msg_cb_ref = None

    lib = None
    ren = None
    track = None
    try:
        lib = a.ass_library_init()
        if not lib:
            return None, {"error": "ass_library_init returned NULL", "rendered_layers": 0}

        if capture_messages:
            MSG_CB = C.CFUNCTYPE(None, C.c_int, C.c_char_p, C.c_void_p, C.c_void_p)
            a.ass_set_message_cb.argtypes = [C.c_void_p, MSG_CB, C.c_void_p]

            @MSG_CB
            def _on_msg(level, fmt, _va_args, _data_ptr):
                if level <= 4 and fmt:
                    libass_msgs.append(fmt.decode("utf-8", errors="replace"))

            msg_cb_ref = _on_msg
            a.ass_set_message_cb(lib, msg_cb_ref, None)

        fp = Path(font_path)
        data = fp.read_bytes()
        a.ass_add_font(lib, fp.name.encode("utf-8"), data, len(data))

        ren = a.ass_renderer_init(lib)
        if not ren:
            return None, {"error": "ass_renderer_init returned NULL", "rendered_layers": 0}

        a.ass_set_frame_size(ren, w, h)
        a.ass_set_storage_size(ren, w, h)
        # dfp=0 (ASS_FONTPROVIDER_NONE) isolates rendering strictly to attached font memory.
        a.ass_set_fonts(ren, None, None, 0, None, 0)

        bf = -1 if bold else 0
        itf = -1 if italic else 0
        ass_txt = (
            f"[Script Info]\n"
            f"ScriptType: v4.00+\n"
            f"PlayResX: {w}\n"
            f"PlayResY: {h}\n"
            f"WrapStyle: 2\n\n"
            f"[V4+ Styles]\n"
            f"Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Test,{family_name},{font_size},{primary_color},&H000000FF,{outline_color},&H00000000,{bf},{itf},0,0,100,100,0,0,1,{outline},0,4,16,16,8,1\n\n"
            f"[Events]\n"
            f"Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            f"Dialogue: 0,0:00:00.00,0:00:05.00,Test,,0,0,0,,{text}\n"
        ).encode("utf-8")

        track = a.ass_read_memory(lib, ass_txt, len(ass_txt), None)
        if not track:
            return None, {"error": "ass_read_memory returned NULL", "rendered_layers": 0, "libass_msgs": libass_msgs}

        changed = C.c_int()
        head = a.ass_render_frame(ren, track, 1000, C.byref(changed))

        canvas = np.empty((h, w, 3), dtype=np.float32)
        canvas[:, :, 0] = bg_rgb[0]
        canvas[:, :, 1] = bg_rgb[1]
        canvas[:, :, 2] = bg_rgb[2]

        min_x, max_x, min_y, max_y = w, 0, h, 0
        cnt = 0
        cur = head
        while cur:
            z = cur.contents
            left, top = max(z.x, 0), max(z.y, 0)
            right, bottom = min(z.x + z.w, w), min(z.y + z.h, h)
            if z.w > 0 and z.h > 0 and (z.color & 255) != 255:
                cnt += 1
                min_x = min(min_x, z.x)
                max_x = max(max_x, z.x + z.w)
                min_y = min(min_y, z.y)
                max_y = max(max_y, z.y + z.h)
                if left < right and top < bottom:
                    bm = np.ctypeslib.as_array(z.bitmap, shape=(z.h * z.stride,)).reshape(z.h, z.stride)
                    alpha = bm[top - z.y:bottom - z.y, left - z.x:right - z.x].astype(np.float32) / 255.0
                    alpha *= (255 - (z.color & 255)) / 255.0
                    rgb = np.array([(z.color >> 24) & 255, (z.color >> 16) & 255, (z.color >> 8) & 255], dtype=np.float32)
                    reg = canvas[top:bottom, left:right]
                    canvas[top:bottom, left:right] = rgb * alpha[:, :, None] + reg * (1.0 - alpha[:, :, None])
            cur = z.next

        img = Image.fromarray(np.rint(np.clip(canvas, 0, 255)).astype(np.uint8))
        bbox = [int(min_x), int(min_y), int(max_x), int(max_y)] if cnt > 0 else None
        return img, {
            "rendered_layers": cnt,
            "bbox": bbox,
            "libass_msgs": libass_msgs,
            "clipped_top": bool(cnt > 0 and min_y < 0),
            "clipped_bottom": bool(cnt > 0 and max_y > h),
        }
    finally:
        if track and a is not None:
            a.ass_free_track(track)
        if ren and a is not None:
            a.ass_renderer_done(ren)
        if lib and a is not None:
            a.ass_library_done(lib)


if __name__ == "__main__":
    _common.fail_internal_module("font_render.py", "python3 scripts/font_db.py --schema --compact")
