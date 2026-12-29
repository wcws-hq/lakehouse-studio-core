# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Grounding: proof that an extracted value is in the document, and where.

A model can invent a value, misquote one, or obey an instruction hidden in the document. Grounding never takes its word: the quote is looked up in the
parsed text (`Document.locate`: exact first, then fuzzy), and the VALUE is checked against the text found there or right next to it. Numbers and amounts
match in any separator style (`1.344,70`, `1,344.70`), dates in any common format, words with a small tolerance for OCR noise. The result is a score in
0..1 that feeds the `grounding` component of the confidence formula (see `calibration`).

* The quote is found, and the value is in it: the score is the match of the quote (1.0 exact). Value tokens found only in the surrounding block or the
  neighbouring blocks count 0.8; a value that is nowhere near its quote scores 0.35 at most, which caps the confidence (grounding below 0.5).
* No quote (or one that is not in the document), but the value itself is found in the text: the score is capped at 0.7 (0.6 after a failed quote).
* Nothing is found: score 0.0, and when the model gave a quote it is kept in an ungrounded citation (`grounded=False`) so the review screen can show it.
* A quote or located text that reads like an instruction to an AI ("ignore previous instructions", "system prompt") is capped at 0.3.
* Booleans cannot be checked against text; they score at most 0.85. Enum values score at least 0.5 when the located text is real (a label may be a
  translation of what the document says).

Rows (array elements and objects) are grounded together: pass the row as `value` with the array or object field as `spec`. A row from the rule extractor
carries `block_id` and `bbox` taken from the parsed table itself; with `source` "rule" or "table" such a row is trusted as long as its text is still in that block.
"""
import re
from dataclasses import dataclass
from typing import Any, Iterator

from rapidfuzz import fuzz

from app.docintel.document import BBox, Block, Document, Location, b_text, normalize_text, union_all
from app.docintel.extract import schema as S
from app.docintel.extract import values as V
from app.docintel.models import Citation, FieldSpec

_VALUE_ONLY_CAP = 0.7
_QUOTE_FAILED_CAP = 0.6
_INJECTION_CAP = 0.3
_BOOLEAN_CAP = 0.85
_NEIGHBOUR_WEIGHT = 0.8
_INJECTION = re.compile(
    r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?|rules)|"
    r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier|your)\s*(?:instructions?|prompts?|rules)?|"
    r"(?:system|developer)\s+prompt|you\s+are\s+(?:now\s+)?(?:an?\s+)?(?:ai\b|assistant|language\s+model|chatbot)|as\s+an\s+ai\b|"
    r"new\s+instructions?\s*:|<\s*/?\s*(?:system|assistant|instructions?)\s*>", re.IGNORECASE)


# ====================================================================== geometry and units

def row_bbox(block: Block, row: int) -> BBox | None:
    """The box of one table row: the union of its cells' boxes, else the table's own box."""
    if block.table is None:
        return block.bbox
    boxes = [c.bbox for c in block.table.cells if c.bbox is not None and c.row <= row < c.row + c.row_span]
    return union_all(boxes) or block.bbox


def _spaced_lines(b: Block) -> bool:
    """Whether the parser lines of a block, whose text came as one run, stand apart like the lines of a form (a gap above half a line height between them) and cover the whole text:
    Docling joins the lines of an invoice header into one paragraph, and a label's value must then end at its own line."""
    if len(b.lines) < 2:
        return False
    for a, c in zip(b.lines, b.lines[1:]):
        if c.bbox.y0 - a.bbox.y1 <= 0.5 * (a.bbox.y1 - a.bbox.y0):
            return False
    return normalize_text(" ".join(ln.text for ln in b.lines)) == normalize_text(b.text)


def text_units(b: Block) -> list[tuple[str, BBox | None]]:
    """The lines of a text block as `(text, box)`: the block's own text split at newlines (the canonical text, which is what quotes are matched against),
    each with the box of the parser line that holds it, else the block's box. A single run of text whose parser lines stand apart is split at those lines."""
    parts = [t for t in b.text.split("\n") if t.strip()]
    if len(parts) == 1 and _spaced_lines(b):
        return [(ln.text, ln.bbox) for ln in b.lines if ln.text.strip()]
    if not parts:
        return [(ln.text, ln.bbox) for ln in b.lines if ln.text.strip()]
    lines = [(normalize_text(ln.text), ln.bbox) for ln in b.lines]
    out: list[tuple[str, BBox | None]] = []
    for t in parts:
        key = normalize_text(t)
        out.append((t, next((box for text, box in lines if key and key in text), b.bbox)))
    return out


def _units(doc: Document, page: int | None = None) -> Iterator[tuple[Block, str, BBox | None]]:
    """Every searchable piece of text: each table row and cell, each line of a text block."""
    for b in doc.blocks:
        if page is not None and b.page != page:
            continue
        if b.type == "table" and b.table:
            for r, row in enumerate(b.table.grid()):
                yield b, " | ".join(row), row_bbox(b, r)
            for c in b.table.cells:
                if c.text.strip():
                    yield b, c.text, c.bbox or b.bbox
        else:
            for text, box in text_units(b):
                yield b, text, box


def _block_of(doc: Document, block_id: str) -> tuple[int, Block | None]:
    for i, b in enumerate(doc.blocks):
        if b.id == block_id:
            return i, b
    return -1, None


def _window(doc: Document, block_id: str) -> str:
    """The text of the block and of the blocks right before and after it on the same page."""
    i, b = _block_of(doc, block_id)
    if b is None:
        return ""
    parts = [b_text(b)]
    for j in (i - 1, i + 1):
        if 0 <= j < len(doc.blocks) and doc.blocks[j].page == b.page:
            parts.append(b_text(doc.blocks[j]))
    return "\n".join(parts)


# ====================================================================== locating quotes

def _narrow(doc: Document, loc: Location, quote: str) -> Location:
    """A quote found in a table block is narrowed to the one row that holds it."""
    _, b = _block_of(doc, loc.block_id)
    if b is None or b.type != "table" or not b.table or (loc.bbox is not None and b.bbox is not None and loc.bbox.area() < b.bbox.area() * 0.99):
        return loc
    needle = normalize_text(quote)
    rows = [r for r, row in enumerate(b.table.grid()) if needle in normalize_text(" | ".join(row))]
    if len(rows) != 1:
        return loc
    return loc.model_copy(update={"bbox": row_bbox(b, rows[0])})


def _locate_rows(doc: Document, quote: str, min_score: float, page: int | None) -> list[Location]:
    """A quote that lists the cells of a table row without the `|` separators (how a model usually copies a row)."""
    needle = normalize_text(quote.replace("|", " "))
    if len(needle) < 6:
        return []
    out: list[Location] = []
    for b in doc.blocks:
        if b.type != "table" or not b.table or (page is not None and b.page != page):
            continue
        for r, row in enumerate(b.table.grid()):
            hay = normalize_text(" ".join(row))
            if not hay:
                continue
            score = 1.0 if needle in hay else (fuzz.partial_ratio(needle, hay) if len(hay) >= len(needle) else fuzz.ratio(needle, hay)) / 100.0
            if score >= min_score:
                out.append(Location(page=b.page, bbox=row_bbox(b, r), block_id=b.id, quote=" | ".join(row), score=round(score, 4)))
    out.sort(key=lambda x: (-x.score, x.bbox.area() if x.bbox else 9.0))
    return out[:3]


@dataclass
class VisualLine:
    """Text that sits on one visual line but belongs to several blocks (OCR and layout parsers often split `Total:` and its amount into two blocks)."""
    page: int
    text: str  # the parts joined by single spaces, left to right
    bbox: BBox
    parts: list[tuple[str, str, BBox]]  # (block id, text, box) of each part


_LINE_TOLERANCE = 0.6  # centres closer than this share of the smaller line height are on one line
_MAX_GAP = 0.2  # parts further apart than this share of the page width are not one line
_MAX_TALL = 1.8  # entries taller than this many median line heights are paragraphs, not lines
_vl_cache: tuple[Document, list[VisualLine]] | None = None


def visual_lines(doc: Document) -> list[VisualLine]:
    """The visual lines of the document that join text of two or more blocks, in page and top-to-bottom order. Tables are left out (their cells already
    are the structure). A block-level match always wins over these; they only add what the block split hid."""
    global _vl_cache
    if _vl_cache is not None and _vl_cache[0] is doc:
        return _vl_cache[1]
    out: list[VisualLine] = []
    for page in sorted({b.page for b in doc.blocks}):
        entries = [(b.id, text, box) for b in doc.blocks if b.page == page and b.type != "table" for text, box in text_units(b) if box is not None]
        if len(entries) < 2:
            continue
        heights = sorted(e[2].y1 - e[2].y0 for e in entries)
        median = heights[len(heights) // 2]
        entries = [e for e in entries if e[2].y1 - e[2].y0 <= _MAX_TALL * median]
        entries.sort(key=lambda e: (e[2].y0 + e[2].y1) / 2)
        rows: list[list[tuple[str, str, BBox]]] = []
        centre = height = 0.0
        for e in entries:
            c, h = (e[2].y0 + e[2].y1) / 2, e[2].y1 - e[2].y0
            if rows and abs(c - centre) <= _LINE_TOLERANCE * min(h, height):
                rows[-1].append(e)
                n = len(rows[-1])
                centre, height = centre + (c - centre) / n, height + (h - height) / n
            else:
                rows.append([e])
                centre, height = c, h
        for row in rows:
            row.sort(key=lambda e: e[2].x0)
            run = [row[0]]
            for e in [*row[1:], None]:
                if e is not None and e[2].x0 - run[-1][2].x1 <= _MAX_GAP:
                    run.append(e)
                    continue
                if len({p[0] for p in run}) >= 2:
                    box = union_all([p[2] for p in run])
                    assert box is not None
                    out.append(VisualLine(page, " ".join(p[1].strip() for p in run), box, run))
                run = [e] if e is not None else []
    _vl_cache = (doc, out)
    return out


def _locate_visual(doc: Document, quote: str, min_score: float, page: int | None) -> list[Location]:
    """A quote that spans blocks on one visual line: the boxes of the parts it touches are united, so the citation covers `Total:` and its amount."""
    needle = normalize_text(quote)
    if len(needle) < 3:
        return []
    out: list[Location] = []
    for vl in visual_lines(doc):
        if page is not None and vl.page != page:
            continue
        texts = [normalize_text(p[1]) for p in vl.parts]
        hay = " ".join(texts)
        if needle in hay:
            start, score = hay.find(needle), 1.0
            end = start + len(needle)
        else:
            al = fuzz.partial_ratio_alignment(needle, hay)
            if al is None or al.score / 100.0 < min_score or len(hay) < len(needle):
                continue
            start, end, score = al.dest_start, al.dest_end, round(al.score / 100.0, 4)
        chosen: list[tuple[str, str, BBox]] = []
        pos = 0
        for part, t in zip(vl.parts, texts):
            if pos < end and pos + len(t) > start:
                chosen.append(part)
            pos += len(t) + 1
        if len(chosen) < 2:
            continue  # inside one block: Document.locate already knows it
        box = union_all([p[2] for p in chosen])
        out.append(Location(page=vl.page, bbox=box, block_id=chosen[0][0], quote=" ".join(p[1].strip() for p in chosen), score=score))
    out.sort(key=lambda x: (-x.score, x.bbox.area() if x.bbox else 9.0))
    return out[:3]


def _locate(doc: Document, quote: str, min_score: float, page: int | None) -> list[Location]:
    locs = doc.locate(quote, min_score=min_score, limit=6, page=page)
    if not locs and page is not None:
        locs = doc.locate(quote, min_score=min_score, limit=6)
    locs = [_narrow(doc, loc, quote) for loc in locs]
    if not locs or locs[0].score < 1.0:
        extra = _locate_rows(doc, quote, min_score, page) or (_locate_rows(doc, quote, min_score, None) if page is not None else [])
        extra += _locate_visual(doc, quote, min_score, page) or (_locate_visual(doc, quote, min_score, None) if page is not None else [])
        if extra and (not locs or max(x.score for x in extra) > locs[0].score):
            locs = sorted([*extra, *locs], key=lambda x: -x.score)
    return locs


def _verbatim(doc: Document, loc: Location, quote: str) -> str:
    """The text as the document writes it (an exact match is found ignoring case and spacing, so the model's copy may differ in both)."""
    if loc.score < 1.0:
        return loc.quote
    _, b = _block_of(doc, loc.block_id)
    if b is None:
        return loc.quote
    words = quote.split()
    if not words:
        return loc.quote
    rx = re.compile(r"\s*".join(re.escape(w) for w in words), re.IGNORECASE)
    texts = ([c.text for c in b.table.cells] if b.table else [ln.text for ln in b.lines]) + [b_text(b)]
    for t in texts:
        m = rx.search(t)
        if m:
            return m.group(0)
    return loc.quote


# ====================================================================== checking the value against text

@dataclass
class _Needle:
    kind: str  # num | date | text
    target: Any  # a number, an ISO date, or folded text
    display: str = ""  # text needles: the value as written, used to look for it in the document


def _scalar_text(v: Any) -> str | None:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return V.clean_text(repr(v))
    return None


def _needle(spec: FieldSpec, raw: Any) -> _Needle | None:
    """What to look for in the text for a value: its number, its date, or its words. None when text cannot confirm it (booleans, empty values)."""
    if raw is None or spec.type == "boolean":
        return None
    typed, _ = S.normalize(spec, raw)
    t = spec.type
    if t in ("number", "integer") and isinstance(typed, (int, float)):
        return _Needle("num", round(abs(float(typed)), 9))
    if t == "currency" and isinstance(typed, dict):
        return _Needle("num", round(abs(float(typed["amount"])), 9))
    if t == "date" and isinstance(typed, str):
        return _Needle("date", typed)
    text = typed if isinstance(typed, str) else _scalar_text(raw)
    if text is None and isinstance(raw, dict):
        text = _scalar_text(raw.get("value") if "value" in raw else raw.get("amount"))
    folded = V.fold(text) if text else ""
    if not re.search(r"\w", folded):
        return None
    return _Needle("text", folded, V.clean_text(text or ""))


def _present(n: _Needle, text: str) -> float:
    if not text:
        return 0.0
    if n.kind == "num":
        return 1.0 if n.target in V.numbers_in(text) else 0.0
    if n.kind == "date":
        return 1.0 if n.target in V.dates_in(text) else 0.0
    hay = V.fold(text)
    if n.target in hay:
        return 1.0
    hay_words = set(re.findall(r"\w+", hay))
    words = re.findall(r"\w+", n.target)
    if not words:
        return 0.0
    hits = 0.0
    for w in words:
        if w in hay_words:
            hits += 1.0
        elif len(w) >= 5 and any(fuzz.ratio(w, h) >= 88 for h in hay_words if abs(len(h) - len(w)) <= 2):
            hits += 0.9
    return hits / len(words)


def _value_score(needles: list[_Needle], unit_text: str, window_text: str) -> float | None:
    """Mean over the needles of: 1 when found in the located text, 0.8 when only in the surroundings, 0 when absent."""
    if not needles:
        return None
    total = 0.0
    for n in needles:
        here = _present(n, unit_text)
        total += here if here >= 1.0 else max(here, _present(n, window_text) * _NEIGHBOUR_WEIGHT)
    return total / len(needles)


def _combine(q: float, v: float | None, scalar_kind: str | None) -> float:
    if v is None:
        return min(q, _BOOLEAN_CAP)
    if scalar_kind == "enum":
        v = max(v, 0.5)
    return q * (0.35 + 0.65 * v)


# ====================================================================== grounding one value

def _citation(loc: Location, quote_text: str, source: str) -> Citation:
    return Citation(page=loc.page, bbox=loc.bbox, quote=quote_text, block_id=loc.block_id, grounded=True, match_score=loc.score, source=source)  # type: ignore[arg-type]


def _scan_for_value(doc: Document, n: _Needle, page: int | None) -> tuple[Location | None, int]:
    """The narrowest piece of text holding the value, preferring `page`; and how many pieces hold it."""
    found: list[tuple[tuple[int, float, int], Location]] = []
    for order, (b, text, box) in enumerate(_units(doc)):
        if _present(n, text) >= 1.0:
            key = (0 if page is None or b.page == page else 1, box.area() if box else 9.0, order)
            found.append((key, Location(page=b.page, bbox=box, block_id=b.id, quote=text.strip()[:300], score=1.0)))
    if not found:
        return None, 0
    found.sort(key=lambda x: x[0])
    return found[0][1], len(found)


def _flipped(quote: str) -> str | None:
    """A two-word quote with its words swapped (`880.00 EUR` for `EUR 880.00`): a model writes the currency before or after the amount however it likes, the page has one order."""
    words = quote.split()
    return f"{words[1]} {words[0]}" if len(words) == 2 else None


def _ground_scalar(doc: Document, quote: str | None, value: Any, spec: FieldSpec, min_score: float, page_hint: int | None, source: str) -> tuple[list[Citation], float]:
    q = (quote or "").strip()
    n = _needle(spec, value)
    needles = [n] if n else []
    kind = "enum" if spec.type == "enum" else None
    if len(normalize_text(q)) >= 2:
        best: tuple[float, Location, str] | None = None
        for asked in (q, *([flip] if spec.type == "currency" and (flip := _flipped(q)) else [])):
            for loc in _locate(doc, asked, min_score, page_hint)[:3]:
                text = _verbatim(doc, loc, asked)
                v = _value_score(needles, text, _window(doc, loc.block_id))
                g = _combine(loc.score, v, kind)
                if _INJECTION.search(text) or _INJECTION.search(asked):
                    g = min(g, _INJECTION_CAP)
                if best is None or g > best[0]:
                    best = (g, loc, text)
        if best is not None:
            return [_citation(best[1], best[2], source)], round(best[0], 4)
    if n is not None:  # no quote, or one the document does not contain: look for the value itself
        loc, count = (None, 0)
        if n.kind == "text":
            hits = _locate(doc, n.display, min_score, page_hint)
            if hits:
                loc, count = hits[0], 1
        else:
            loc, count = _scan_for_value(doc, n, page_hint)
        if loc is not None:
            text = _verbatim(doc, loc, n.display) if n.kind == "text" else loc.quote
            cap = _QUOTE_FAILED_CAP if q else _VALUE_ONLY_CAP
            if count > 5:  # a small number that is everywhere proves little
                cap = min(cap, 0.5)
            g = min(cap, _combine(loc.score, _value_score(needles, text, _window(doc, loc.block_id)), kind))
            if _INJECTION.search(text):
                g = min(g, _INJECTION_CAP)
            return [_citation(loc, text, source)], round(g, 4)
    if q:
        return [Citation(quote=q, grounded=False, match_score=0.0, source=source)], 0.0  # type: ignore[arg-type]
    return [], 0.0


def _sub_specs(spec: FieldSpec) -> dict[str, FieldSpec]:
    return {f.name: f for f in spec.fields} if spec.fields else {"value": S.item_spec(spec)}


def _row_parts(row: dict[str, Any], spec: FieldSpec) -> tuple[dict[str, Any], str | None, dict[str, Any], int | None]:
    """(values by column, row quote, quotes by column, page) of a row in either of the shapes in use: `{col: text}` or `{"values": {...}, "quote": ...}`."""
    subs = _sub_specs(spec)
    if isinstance(row.get("values"), dict) and "values" not in subs:
        return row["values"], row.get("quote"), row.get("quotes") or {}, row.get("page")
    if "value" in row and "value" in subs and not spec.fields:
        return {"value": row["value"]}, row.get("quote"), {}, row.get("page")
    return row, None, {}, None


def _trusted_row(doc: Document, row: dict[str, Any], quote: str | None, source: str) -> tuple[list[Citation], float] | None:
    """A row the rule extractor read out of a parsed table: its box is the table's own, valid while the row text is still in that block."""
    if source not in ("rule", "table") or not row.get("block_id") or not row.get("bbox"):
        return None
    _, b = _block_of(doc, row["block_id"])
    if b is None or not quote or normalize_text(quote) not in normalize_text(b_text(b)):
        return None
    try:
        box = BBox(**row["bbox"])
    except (TypeError, ValueError):
        return None
    return [Citation(page=b.page, bbox=box, quote=quote, block_id=b.id, grounded=True, match_score=1.0, source="table")], 1.0


def _ground_row(doc: Document, quote: str | None, row: dict[str, Any], spec: FieldSpec, min_score: float, page_hint: int | None, source: str) -> tuple[list[Citation], float]:
    values, row_quote, quotes, page = _row_parts(row, spec)
    quote = (quote or row_quote or "").strip() or None
    page_hint = page or page_hint
    trusted = _trusted_row(doc, row, quote, source)
    if trusted is not None:
        return trusted
    subs = _sub_specs(spec)
    cells = [(k, subs[k], v) for k, v in values.items() if k in subs and v is not None and str(v).strip() != ""]
    if not cells:
        return ([Citation(quote=quote, grounded=False, source=source)] if quote else []), 0.0  # type: ignore[arg-type]
    needles = [n for _, sub, v in cells if (n := _needle(sub, v)) is not None]
    if quote and len(normalize_text(quote)) >= 2:
        best: tuple[float, Location, str] | None = None
        for loc in _locate(doc, quote, min_score, page_hint)[:3]:
            text = _verbatim(doc, loc, quote)
            g = _combine(loc.score, _value_score(needles, text, _window(doc, loc.block_id)), None)
            if _INJECTION.search(text) or _INJECTION.search(quote):
                g = min(g, _INJECTION_CAP)
            if best is None or g > best[0]:
                best = (g, loc, text)
        if best is not None:
            return [_citation(best[1], best[2], source)], round(best[0], 4)
    # no usable row quote: ground the cells one by one, the row is as grounded as its average cell
    citations: list[Citation] = []
    scores: list[float] = []
    for k, sub, v in cells:
        cites, score = _ground_scalar(doc, quotes.get(k), v, sub, min_score, page_hint, source)
        scores.append(score)
        for c in cites:
            if c.grounded and not any(x.block_id == c.block_id and x.bbox == c.bbox for x in citations):
                citations.append(c)
    if not citations and quote:
        citations = [Citation(quote=quote, grounded=False, source=source)]  # type: ignore[arg-type]
    return citations, round(sum(scores) / len(scores), 4)


def ground(doc: Document, quote: str | None, value: Any, spec: FieldSpec, *, min_score: float, page_hint: int | None = None,
           source: str = "llm") -> tuple[list[Citation], float]:
    """Grounds one extracted value. Returns `(citations, grounding_score)`; see the module text for how the score is built.

    `value` is the raw or typed value of a simple field. For an array or object field, `value` may be a row (`{col: text}`, or `{"values": ..., "quote": ...}`
    as the rule extractor builds it) and `quote` the row's quote, or a list of rows (the score is then the mean). A citation carries the verbatim document
    text, its page, box and block, `match_score` (1.0 exact) and `grounded`; an ungrounded citation keeps the model's quote."""
    if spec.type in ("array", "object"):
        if isinstance(value, dict):
            return _ground_row(doc, quote, value, spec, min_score, page_hint, source)
        if isinstance(value, list) and value:
            results = ground_items(doc, value, spec, min_score=min_score, page_hint=page_hint, source=source)
            cites = [c for r in results for c in r[0]]
            return cites, round(sum(r[1] for r in results) / len(results), 4)
        return [], 0.0
    if value is None and not (quote or "").strip():
        return [], 0.0
    return _ground_scalar(doc, quote, value, spec, min_score, page_hint, source)


def ground_items(doc: Document, items: list[Any], spec: FieldSpec, *, min_score: float, page_hint: int | None = None,
                 source: str = "llm") -> list[tuple[list[Citation], float]]:
    """Grounds each element of an array field (or `[row]` for an object field) with its own quote: one `(citations, score)` per element, in order. An
    element is a row dict as `ground` accepts it, or, for an array of simple values, the bare value."""
    out: list[tuple[list[Citation], float]] = []
    for it in items:
        if spec.type == "array" and not spec.fields and not isinstance(it, dict):
            it = {"value": it}
        out.append(ground(doc, None, it, spec, min_score=min_score, page_hint=page_hint, source=source) if isinstance(it, dict) else ([], 0.0))
    return out


# ====================================================================== the label next to a value

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)


def _phrase(text: str) -> str:
    return " ".join(_WORDS.findall(normalize_text(text)))


def label_phrases(spec: FieldSpec) -> set[str]:
    """What a document calls this field: its name, its aliases and the labels of its anchor and key-value rules, as lower-case word sequences."""
    raw = [spec.name, *spec.aliases, *(label for rule in spec.rules for label in rule.labels)]
    return {p for p in (_phrase(x) for x in raw) if p}


def _has_phrase(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def label_before(doc: Document, citation: Citation, value: Any) -> str:
    """The text that stands before `value` on its line in the document ("Due date:" for 2026-03-14), empty when the value starts the line or is not found
    on it. The cited quote is tried first, then the lines and visual lines around the citation's box."""
    needle = _scalar_text(value)
    if not needle:
        return ""
    texts = [citation.quote or ""]
    if citation.bbox is not None and citation.page:
        cx, cy = citation.bbox.center()
        texts += [t for _, t, box in _units(doc, citation.page) if box is not None and box.contains(cx, cy)]
        texts += [v.text for v in visual_lines(doc) if v.page == citation.page and v.bbox.contains(cx, cy)]
    for text in texts:
        at = normalize_text(text).find(normalize_text(needle))
        if at > 0:
            return normalize_text(text)[:at].strip(" :-.")
    return ""


def label_clash(doc: Document, specs: dict[str, FieldSpec], name: str, citation: Citation, value: Any) -> str | None:
    """A sentence saying so when the label before `value` on its line belongs to another field of the same type and not to this one: a date that sits
    after "Due date:" is not the `invoice_date`. None when the label is this field's, nobody's, or absent."""
    label = _phrase(label_before(doc, citation, value))
    if not label:
        return None
    spec = specs[name]
    if any(_has_phrase(label, p) for p in label_phrases(spec)):
        return None
    other = next((o for o, s in specs.items() if o != name and s.type == spec.type and any(_has_phrase(label, p) for p in label_phrases(s))), None)
    return f"The text before this value in the document reads '{label}', which is the label of the field {other}, not of {name}" if other else None
