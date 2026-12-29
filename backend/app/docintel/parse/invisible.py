# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Text in a PDF that a reader cannot see, and that must not reach extraction: white text on a page with nothing coloured on it, text outside the page or far wider than it,
and invisible text (render mode 3) on a page that has no picture for it to belong to.

Such text is a classic way to plant fake values or instructions that a person never sees but a parser reads. `remove_hidden` takes it out of the open document, so every parser
reads the same visible content, and says what it removed. Invisible text over a scanned page picture (the text layer that OCR software adds) is kept. White text is only taken
for hidden on a page that has no coloured shape and no picture at all (nothing it could sit on); on any other page it is kept. Text inside form XObjects is not inspected.
"""
import ctypes
import math
from typing import Any

import pypdfium2.raw as raw

OVERSIZE = 4  # text whose box is this many times wider than the page is mostly off it (and costs layout analysis minutes)
WHITE = 250  # a colour channel at or above this counts as white
SHOWN = 3  # hidden texts quoted in the warning
SHOWN_CHARS = 60
_PICTURES = (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_SHADING, raw.FPDF_PAGEOBJ_FORM)


def _color(read: Any, obj: Any) -> tuple[int, int, int, int] | None:
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    return (r.value, g.value, b.value, a.value) if read(obj.raw, r, g, b, a) else None


def _white(color: tuple[int, int, int, int] | None) -> bool:
    return color is not None and min(color[:3]) >= WHITE


def _filled_background(obj: Any) -> bool:
    """Whether a path object paints a coloured (not white) area."""
    fill, stroke = ctypes.c_int(), ctypes.c_int()
    if not raw.FPDFPath_GetDrawMode(obj.raw, fill, stroke) or not fill.value:
        return False
    color = _color(raw.FPDFPageObj_GetFillColor, obj)
    return color is not None and color[3] > 0 and not _white(color)


def _hidden_on_page(page: Any, textpage: Any) -> list[tuple[Any, str, str]]:
    """(text object, why, its text) of every hidden text object on the page."""
    page_box = page.get_bbox()
    objs = list(page.get_objects(max_depth=0, textpage=textpage))
    pictured = any(o.type in _PICTURES for o in objs)
    backdrops: list[tuple[float, float, float, float]] = []
    out: list[tuple[Any, str, str]] = []
    for obj in objs:
        kind = obj.type
        if kind in _PICTURES:
            backdrops.append(obj.get_bounds())
        elif kind == raw.FPDF_PAGEOBJ_PATH and _filled_background(obj):
            backdrops.append(obj.get_bounds())
        elif kind == raw.FPDF_PAGEOBJ_TEXT:
            box = obj.get_bounds()
            if not all(math.isfinite(v) for v in box):
                continue
            mode = raw.FPDFTextObj_GetTextRenderMode(obj.raw)
            color = _color(raw.FPDFPageObj_GetFillColor, obj)
            why = None
            if mode == 3 and not pictured:
                why = "invisible text"
            elif box[2] < page_box[0] or box[0] > page_box[2] or box[3] < page_box[1] or box[1] > page_box[3]:
                why = "text outside the page"
            elif box[2] - box[0] > OVERSIZE * (page_box[2] - page_box[0]):
                why = "text far wider than the page"
            elif mode == 0 and color is not None and (color[3] == 0 or _white(color)) and not backdrops:
                why = "text the colour of the page"
            text = " ".join(obj.extract().split())[:SHOWN_CHARS] if why else ""
            if text:  # an object with no visible characters (a space, an empty run) hides nothing
                out.append((obj, why, text))
    return out


def remove_hidden(pdf: Any) -> list[str]:
    """Removes the hidden text objects from an open PDFium document (in memory; the file is untouched) and returns the warnings to report: none when nothing was hidden.
    Call it under `pdfium_lock`."""
    removed: list[tuple[int, str, str]] = []
    for n in range(len(pdf)):
        page = pdf[n]
        try:
            textpage = page.get_textpage()
            try:
                found = _hidden_on_page(page, textpage)
            finally:
                textpage.close()
            for obj, why, text in found:
                page.remove_obj(obj)
                obj.close()  # a detached object is not closed with its page
                removed.append((n + 1, why, text))
            if found:
                page.gen_content()
        finally:
            page.close()
    if not removed:
        return []
    reasons = ", ".join(sorted({why for _, why, _ in removed}))
    pages = sorted({n for n, _, _ in removed})
    where = f"page {pages[0]}" if len(pages) == 1 else f"pages {', '.join(map(str, pages[:10]))}" + (" and more" if len(pages) > 10 else "")
    quoted = "; ".join(f"\"{text[:SHOWN_CHARS]}\"" for _, _, text in removed[:SHOWN] if text)
    return [f"{len(removed)} hidden text object{'s' if len(removed) != 1 else ''} ({reasons}) on {where} {'was' if len(removed) == 1 else 'were'} ignored" + (f": {quoted}" if quoted else "")]
