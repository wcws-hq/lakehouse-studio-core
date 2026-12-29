# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The last step of every parser: block ids, reading order, languages, rendering.

`finish(doc, options)` is called once by each parser after it has produced its blocks. It gives every block a stable id (`p<page>-b<n>`, n counted
from 1 in reading order on that page), puts the blocks of each page into reading order, detects the language of the document, its pages and its
longer blocks, and renders `text`/`markdown`/`stats` through `Document.render()`.

Reading order is a recursive XY-cut: a group of blocks is split at the widest empty band between rows or, failing that, the widest empty gutter
between columns, and the parts are read top to bottom or left to right. Headers come first on a page and footers last. Blocks without a box keep
the position they had in the incoming order.
"""
import threading
from collections import defaultdict
from typing import Any

from app.docintel.document import FURNITURE, BBox, Block, Document, LanguageGuess, Line, b_text, union_all
from app.docintel.models import ParseOptions

# ISO 639-1 codes of the languages the detector knows. A short list keeps detection fast and avoids rare-language false positives.
LANGUAGE_NAMES = ("ENGLISH", "GERMAN", "FRENCH", "SPANISH", "ITALIAN", "PORTUGUESE", "DUTCH", "POLISH", "RUSSIAN", "UKRAINIAN", "TURKISH", "SWEDISH", "DANISH", "BOKMAL",
                  "FINNISH", "CZECH", "GREEK", "HUNGARIAN", "ROMANIAN", "ARABIC", "HEBREW", "HINDI", "CHINESE", "JAPANESE", "KOREAN", "VIETNAMESE", "INDONESIAN",
                  "THAI", "BULGARIAN", "CROATIAN")
_CODE_OVERRIDES = {"nb": "no"}  # the detector says Bokmal; documents label it with the macro-language code
MIN_LETTERS = 20  # fewer letters than this are too little to tell a language
MIN_BLOCK_CHARS = 60  # a block gets its own language only when it is longer than this
MAX_BLOCK_DETECTIONS = 5000
PAGE_SAMPLE = 8000
DOC_SAMPLE_HEAD, DOC_SAMPLE_TAIL = 12000, 8000
MIN_CONFIDENCE, MIN_MARGIN = 0.45, 0.1  # the top guess must be this sure and this far ahead of the second
REPORT_FLOOR = 0.02  # guesses below this are left out of `Document.languages`

_lock = threading.Lock()
_detector: Any = None


def _build() -> Any:
    global _detector
    with _lock:
        if _detector is None:
            from lingua import Language, LanguageDetectorBuilder

            langs = [getattr(Language, n) for n in LANGUAGE_NAMES]
            _detector = LanguageDetectorBuilder.from_languages(*langs).with_minimum_relative_distance(0.1).build()
        return _detector


def _code(language: Any) -> str:
    code = language.iso_code_639_1.name.lower()
    return _CODE_OVERRIDES.get(code, code)


def _letters(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def guess_languages(text: str, top: int = 3) -> list[LanguageGuess]:
    """The most likely languages of `text` with their confidence, best first. Empty when the text is too short to tell."""
    if _letters(text) < MIN_LETTERS:
        return []
    values = _build().compute_language_confidence_values(text)
    return [LanguageGuess(code=_code(v.language), confidence=round(float(v.value), 4)) for v in values[:top] if v.value >= REPORT_FLOOR]


def _decide(guesses: list[LanguageGuess]) -> str | None:
    if not guesses or guesses[0].confidence < MIN_CONFIDENCE:
        return None
    if len(guesses) > 1 and guesses[0].confidence - guesses[1].confidence < MIN_MARGIN:
        return None
    return guesses[0].code


def detect_language(text: str) -> str | None:
    """The language of `text` as an ISO 639-1 code, or None when it is too short or too ambiguous."""
    return _decide(guess_languages(text, 2))


# ---------------------------------------------------------------- reading order

MIN_GUTTER = 0.02  # an empty column of at least this much of the page width separates two columns
MIN_ROW_GAP = 0.004  # an empty band of at least this much of the page height separates two rows of blocks
MIN_COLUMN_WIDTH = 0.2  # blocks narrower than this on average are label and value cells of a form, read across the row


def _widest_gap(blocks: list[Block], axis: str) -> tuple[float, list[Block], list[Block]] | None:
    """The widest empty stretch along `axis` ("x" or "y") that no block crosses, with the blocks on either side of it."""
    lo, hi = (lambda b: b.bbox.x0, lambda b: b.bbox.x1) if axis == "x" else (lambda b: b.bbox.y0, lambda b: b.bbox.y1)  # type: ignore[union-attr]
    ordered = sorted(blocks, key=lo)
    reach = hi(ordered[0])
    best: tuple[float, int] | None = None
    for i in range(1, len(ordered)):
        gap = lo(ordered[i]) - reach
        if gap > (MIN_GUTTER if axis == "x" else MIN_ROW_GAP) and (best is None or gap > best[0]):
            best = (gap, i)
        reach = max(reach, hi(ordered[i]))
    if best is None:
        return None
    return best[0], ordered[:best[1]], ordered[best[1]:]


def _wide(blocks: list[Block]) -> bool:
    return sum(b.bbox.x1 - b.bbox.x0 for b in blocks) / len(blocks) >= MIN_COLUMN_WIDTH  # type: ignore[union-attr]


def _split(group: list[Block]) -> tuple[list[Block], list[Block]] | None:
    cols = _widest_gap(group, "x")
    rows = _widest_gap(group, "y")
    # Columns of running text win over rows when both cuts exist (paragraphs of two columns often line up); narrow cells are a form and read across.
    if cols and rows and len(cols[1]) > 1 and len(cols[2]) > 1 and _wide(cols[1]) and _wide(cols[2]):
        return cols[1], cols[2]
    if rows:
        return rows[1], rows[2]
    if cols:
        return cols[1], cols[2]
    return None


def _cut(blocks: list[Block]) -> list[Block]:
    out: list[Block] = []
    stack = [blocks]
    while stack:  # explicit stack: a page with thousands of blocks must not hit the recursion limit
        group = stack.pop()
        if len(group) == 1:
            out.extend(group)
            continue
        parts = _split(group)
        if parts is None:
            out.extend(sorted(group, key=lambda b: (round(b.bbox.y0, 2), b.bbox.x0)))  # type: ignore[union-attr]
            continue
        stack.append(parts[1])
        stack.append(parts[0])
    return out


def _furniture(blocks: list[Block]) -> list[Block]:
    if blocks and all(b.bbox for b in blocks):
        return sorted(blocks, key=lambda b: (b.bbox.y0, b.bbox.x0))  # type: ignore[union-attr]
    return blocks


def _body(blocks: list[Block]) -> list[Block]:
    placed = [b for b in blocks if b.bbox]
    if not placed:
        return blocks
    ordered = _cut(placed)
    if len(placed) == len(blocks):
        return ordered
    reading = iter(ordered)  # blocks without a box stay at the index they came in at; the others fill the remaining places in reading order
    return [b if not b.bbox else next(reading) for b in blocks]


def xy_cut_order(blocks: list[Block]) -> list[Block]:
    """The blocks of ONE page in reading order. Headers first, footers last, the body by recursive XY-cut."""
    return (_furniture([b for b in blocks if b.type == "header"]) + _body([b for b in blocks if b.type not in FURNITURE])
            + _furniture([b for b in blocks if b.type == "footer"]))


# ---------------------------------------------------------------- OCR rows

ROW_OVERLAP = 0.6  # two OCR pieces are on the same row when they share this much of the shorter one's height
ROW_JOIN = 1.5  # ... and they are one line of text when the gap between them is at most this many line heights


def _share(a: BBox, b: BBox) -> float:
    """The part of the shorter box's height that both boxes cover."""
    return max(0.0, min(a.y1, b.y1) - max(a.y0, b.y0)) / max(min(a.y1 - a.y0, b.y1 - b.y0), 1e-9)


def _interleaved(block: Block, texts: list[Block]) -> bool:
    """A text cluster that a line of another block sits inside of: the layout model drew one box around pieces of several lines."""
    return any(block.bbox.contains(*ln.bbox.center()) for o in texts if o is not block for ln in o.lines)  # type: ignore[union-attr]


def _one_row(block: Block) -> bool:
    return all(_share(block.lines[0].bbox, ln.bbox) >= ROW_OVERLAP for ln in block.lines)


def _rows(pieces: list[tuple[Line, Block]], width: float, height: float) -> list[list[tuple[Line, Block]]]:
    """The pieces as lines of text: grouped into rows by vertical overlap, then joined left to right while the gap stays under `ROW_JOIN` line heights."""
    rows: list[list[tuple[Line, Block]]] = []
    for piece in sorted(pieces, key=lambda p: p[0].bbox.y0 + p[0].bbox.y1):
        row = next((r for r in rows if _share(r[0][0].bbox, piece[0].bbox) >= ROW_OVERLAP), None)
        if row is None:
            rows.append([piece])
        else:
            row.append(piece)
    lines: list[list[tuple[Line, Block]]] = []
    for row in rows:
        row.sort(key=lambda p: p[0].bbox.x0)
        current = [row[0]]
        for piece in row[1:]:
            prev = current[-1][0].bbox
            line_height = max(prev.y1 - prev.y0, piece[0].bbox.y1 - piece[0].bbox.y0) * height
            if (piece[0].bbox.x0 - prev.x1) * width <= ROW_JOIN * line_height:
                current.append(piece)
            else:
                lines.append(current)
                current = [piece]
        lines.append(current)
    return lines


def reflow_ocr_rows(doc: Document) -> None:
    """Puts text that OCR cut into pieces back on its visual line.

    The layout model groups OCR pieces into text clusters by box, and a cluster can take pieces of several lines of a form (`Invoice` and `date: ...` of
    one line, `Due` of the next, `INV-...` of the one above), which reads as "Due INV-2026-0142" and puts a label next to the wrong value. The pieces
    themselves carry correct boxes. Every OCR paragraph that is one line, lies in one row, or has a line of another block inside its box is cut into its
    lines, and the lines are put back together as visual lines (`_rows`). Multi-line paragraphs that nothing interleaves with, tables, headings and
    everything that is not OCR text are left as they are."""
    sizes = {p.number: (p.width, p.height) for p in doc.pages}
    by_page: dict[int, list[Block]] = defaultdict(list)
    for b in doc.blocks:
        by_page[b.page].append(b)
    for number, blocks in by_page.items():
        texts = [b for b in blocks if b.type == "paragraph" and b.source == "ocr" and b.bbox and b.lines]
        cut = [b for b in texts if len(b.lines) == 1 or _one_row(b) or _interleaved(b, texts)]
        if len(cut) < 2:
            continue
        position = {id(b): i for i, b in enumerate(blocks)}
        anchored: dict[int, list[Block]] = defaultdict(list)  # index of the first block a line came from -> the blocks that replace its pieces
        for line in _rows([(ln, b) for b in cut for ln in b.lines], *sizes.get(number, (1.0, 1.0))):
            at = min(position[id(b)] for _, b in line)
            if len(line) == 1 and len(line[0][1].lines) == 1:
                anchored[at].append(line[0][1])  # a single-line block that nothing joined stays as it is
                continue
            text = " ".join(ln.text.strip() for ln, _ in line if ln.text.strip())
            box = union_all([ln.bbox for ln, _ in line])
            scores = [ln.confidence for ln, _ in line if ln.confidence is not None]
            confidence = round(sum(scores) / len(scores), 4) if scores else None
            anchored[at].append(Block(id="", type="paragraph", page=number, bbox=box, text=text, confidence=confidence, source="ocr",
                                      lines=[Line(text=text, bbox=box, confidence=confidence)]))
        dropped = {id(b) for b in cut}
        by_page[number] = [x for i, b in enumerate(blocks) for x in ([] if id(b) in dropped else [b]) + anchored.get(i, [])]
    doc.blocks = [b for n in sorted(by_page) for b in by_page[n]]


def _sample(text: str) -> str:
    if len(text) <= DOC_SAMPLE_HEAD + DOC_SAMPLE_TAIL:
        return text
    return text[:DOC_SAMPLE_HEAD] + "\n" + text[-DOC_SAMPLE_TAIL:]


def _assign_ids(ordered: list[Block]) -> None:
    used = {b.id for b in ordered if b.id}
    seen: set[str] = set()
    counters: dict[int, int] = defaultdict(int)
    for b in ordered:
        counters[b.page] += 1
        if b.id and b.id not in seen:
            seen.add(b.id)
            continue
        n = counters[b.page]
        candidate = f"p{b.page}-b{n}"
        while candidate in used or candidate in seen:
            n += 1
            candidate = f"p{b.page}-b{n}"
        b.id = candidate
        used.add(candidate)
        seen.add(candidate)


def finish(doc: Document, options: ParseOptions, *, language_hint: str | None = None) -> Document:
    """Ids, reading order, languages and rendering. `language_hint` (ISO 639-1) is used for a document or page whose text is too short to detect."""
    reflow_ocr_rows(doc)
    by_page: dict[int, list[Block]] = defaultdict(list)
    for b in doc.blocks:
        by_page[b.page].append(b)
    ordered: list[Block] = []
    for number in sorted(by_page):
        ordered.extend(xy_cut_order(by_page[number]) if options.reorder else by_page[number])
    _assign_ids(ordered)
    for i, b in enumerate(ordered):
        b.order = i
    doc.blocks = ordered
    doc.pages = sorted(doc.pages, key=lambda p: p.number)
    _languages(doc, language_hint)
    return doc.render()


def _languages(doc: Document, hint: str | None) -> None:
    detections = 0
    pages: dict[int, list[str]] = defaultdict(list)
    for b in doc.blocks:
        if b.type in ("paragraph", "heading", "list", "caption", "other") and len(b.text) > MIN_BLOCK_CHARS and detections < MAX_BLOCK_DETECTIONS:
            detections += 1
            b.language = detect_language(b.text) or b.language
        if b.type not in FURNITURE:
            pages[b.page].append(b_text(b))
    texts: list[str] = []
    for p in doc.pages:
        text = "\n\n".join(pages.get(p.number, []))
        texts.append(text)
        p.language = detect_language(text[:PAGE_SAMPLE]) or p.language
    guesses = guess_languages(_sample("\n\n".join(texts)))
    doc.languages = guesses
    doc.language = _decide(guesses) or (hint.lower() if hint else None)
