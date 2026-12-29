# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The canonical document model, `docintel.document/v1`.

Every parser, whatever it wraps, returns a `Document`. Extraction, classification, decisions, citations and the UI read only this model, so a parser can
be swapped without touching them. The model is JSON-first (pydantic, no custom types), versioned by `schema_version`, and migrated by
`app.docintel.migrations` when a later version exists.

Geometry: every bounding box is normalized to 0..1 of the page, origin top-left (`x0,y0` is the top-left corner, `x1,y1` the bottom-right), so a box
can be drawn on a page image of any size by multiplying with its width and height. Pages are 1-based.

Text: `Document.text` is the plain-text rendering in reading order; every block carries `text_start`/`text_end`, its span inside that string, which is
how a quote found in the text is mapped back to a page and a box (`Document.locate`). `Document.markdown` is the markdown rendering.
"""
import re
import unicodedata
from typing import Any, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DOCUMENT_SCHEMA = "docintel.document/v1"

BlockType = Literal["paragraph", "heading", "list", "table", "figure", "formula", "header", "footer", "caption", "code", "other"]
BlockSource = Literal["text_layer", "ocr", "native", "layout_model"]
TextSource = Literal["text_layer", "ocr", "native", "mixed", "none"]
FURNITURE: tuple[str, ...] = ("header", "footer")


def _clamp(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else float(v)


class BBox(BaseModel):
    """A rectangle in page-relative coordinates (0..1, origin top-left)."""

    x0: float
    y0: float
    x1: float
    y1: float

    @field_validator("x0", "y0", "x1", "y1")
    @classmethod
    def _unit(cls, v: float) -> float:
        return _clamp(v)

    @classmethod
    def from_abs(cls, x0: float, y0: float, x1: float, y1: float, width: float, height: float) -> "BBox":
        """From absolute coordinates with origin top-left (swapped corners are fixed)."""
        lo_x, hi_x, lo_y, hi_y = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        return cls(x0=lo_x / width, y0=lo_y / height, x1=hi_x / width, y1=hi_y / height)

    def union(self, other: "BBox") -> "BBox":
        return BBox(x0=min(self.x0, other.x0), y0=min(self.y0, other.y0), x1=max(self.x1, other.x1), y1=max(self.y1, other.y1))

    def area(self) -> float:
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0)

    def iou(self, other: "BBox") -> float:
        ix = max(0.0, min(self.x1, other.x1) - max(self.x0, other.x0))
        iy = max(0.0, min(self.y1, other.y1) - max(self.y0, other.y0))
        inter = ix * iy
        union = self.area() + other.area() - inter
        return inter / union if union > 0 else 0.0

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1

    def center(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)


def union_all(boxes: list[BBox]) -> BBox | None:
    out: BBox | None = None
    for b in boxes:
        out = b if out is None else out.union(b)
    return out


class Line(BaseModel):
    """One line of text with its own box (when the parser can see lines: OCR and PDF text layers). Citations narrow to lines."""

    text: str
    bbox: BBox
    confidence: float | None = None


class TableCell(BaseModel):
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    row_span: int = Field(1, ge=1)
    col_span: int = Field(1, ge=1)
    text: str = ""
    header: bool = False
    bbox: BBox | None = None
    confidence: float | None = None


class Table(BaseModel):
    rows: int = Field(ge=0)
    cols: int = Field(ge=0)
    cells: list[TableCell] = []
    header_rows: int = 0  # how many leading rows are header rows
    caption: str | None = None

    def grid(self) -> list[list[str]]:
        """The cells as a dense rows x cols grid of text; a spanned cell's text is repeated in every position it covers."""
        g = [["" for _ in range(self.cols)] for _ in range(self.rows)]
        for c in self.cells:
            for r in range(c.row, min(self.rows, c.row + c.row_span)):
                for k in range(c.col, min(self.cols, c.col + c.col_span)):
                    g[r][k] = c.text
        return g

    def header_names(self) -> list[str]:
        """Column names from the header rows (several header rows are joined with a space); unnamed or repeated columns get `col_<n>` / `<name>_<n>`."""
        g = self.grid()
        n = max(self.header_rows, 1) if self.rows else 0
        names: list[str] = []
        seen: dict[str, int] = {}
        for c in range(self.cols):
            parts: list[str] = []
            for r in range(min(n, self.rows)):
                t = g[r][c].strip()
                if t and (not parts or parts[-1] != t):
                    parts.append(t)
            name = " ".join(parts) or f"col_{c + 1}"
            seen[name] = seen.get(name, 0) + 1
            names.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
        return names

    def to_rows(self, header: bool = True) -> list[dict[str, str]]:
        """The body as a list of dicts keyed by header name (DataFrame-friendly: `pandas.DataFrame(table.to_rows())`). `header=False` keys by `col_<n>` and keeps every row."""
        g = self.grid()
        if header:
            names, start = self.header_names(), max(self.header_rows, 1)
        else:
            names, start = [f"col_{c + 1}" for c in range(self.cols)], 0
        return [{names[c]: row[c] for c in range(self.cols)} for row in g[start:]]

    def to_dataframe(self, header: bool = True) -> Any:
        import pandas as pd
        return pd.DataFrame(self.to_rows(header))

    def to_markdown(self) -> str:
        g = self.grid()
        if not g or not self.cols:
            return ""
        esc = lambda s: s.replace("|", "\\|").replace("\n", " ").strip()  # noqa: E731
        # a markdown table has exactly one header row; further header rows of the model stay as body rows
        lines = ["| " + " | ".join(esc(x) for x in g[0]) + " |", "| " + " | ".join("---" for _ in range(self.cols)) + " |"]
        for r in range(1, self.rows):
            lines.append("| " + " | ".join(esc(x) for x in g[r]) + " |")
        return "\n".join(lines)

    def to_text(self) -> str:
        return "\n".join(" | ".join(row) for row in self.grid())


class Figure(BaseModel):
    caption: str | None = None
    description: str | None = None  # an optional generated description (never required)
    kind: str | None = None  # chart, photo, logo, diagram, signature ... when a classifier knows
    image_ref: str | None = None  # relative path of a cropped image in the parse artifact folder


class Block(BaseModel):
    id: str  # "p<page>-b<n>", unique in the document
    type: BlockType
    page: int = Field(ge=1)
    bbox: BBox | None = None
    text: str = ""
    order: int = 0  # position in reading order across the whole document, from 0
    level: int | None = None  # heading level 1..6
    ordered: bool | None = None  # lists: numbered or bulleted
    items: list[str] | None = None  # lists: the item texts (also present in `text`, one per line)
    confidence: float | None = None  # parser confidence 0..1 where available (OCR)
    language: str | None = None  # ISO 639-1 where detectable
    lines: list[Line] = []
    table: Table | None = None
    figure: Figure | None = None
    source: BlockSource = "native"
    text_start: int | None = None  # span of this block in Document.text
    text_end: int | None = None


class PageImage(BaseModel):
    thumb: str | None = None  # path relative to the parse artifact folder
    full: str | None = None
    width_px: int | None = None
    height_px: int | None = None


class Page(BaseModel):
    number: int = Field(ge=1)
    width: float  # page size in `unit`
    height: float
    unit: Literal["pt", "px", "slide", "none"] = "pt"
    rotation: int = 0
    text_source: TextSource = "none"
    language: str | None = None
    image: PageImage | None = None
    name: str | None = None  # a sheet name (spreadsheets) or slide title


class LanguageGuess(BaseModel):
    code: str
    confidence: float


class Provenance(BaseModel):
    """How the document was produced: enough to reproduce or audit the parse."""

    parser: str
    parser_version: str
    ocr_engine: str | None = None
    ocr_engine_version: str | None = None
    options: dict[str, Any] = {}
    strategy: str | None = None  # what `auto` chose: text, text_layer, layout, ocr, native
    libraries: dict[str, str] = {}  # docling, pypdfium2 ... versions
    timings_ms: dict[str, int] = {}
    warnings: list[str] = []
    started_at: str | None = None
    worker_pid: int | None = None


class DocStats(BaseModel):
    chars: int = 0
    words: int = 0
    blocks: int = 0
    tables: int = 0
    figures: int = 0
    ocr_pages: int = 0
    mean_confidence: float | None = None


class Location(BaseModel):
    """Where a quote was found."""

    page: int
    bbox: BBox | None
    block_id: str
    quote: str  # the matched text as it appears in the document
    score: float  # 1.0 for an exact (whitespace and case insensitive) match, lower for fuzzy
    start: int | None = None  # offsets in Document.text
    end: int | None = None


_WS = re.compile(r"\s+")


def normalize_text(s: str) -> str:
    """Casefolded, accent-preserving, whitespace-collapsed text with typographic quotes and dashes flattened; the form matching works on."""
    s = unicodedata.normalize("NFKC", s)
    s = s.translate({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-", 0x2212: "-", 0x00A0: " "})
    return _WS.sub(" ", s).strip().casefold()


class Document(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: str = DOCUMENT_SCHEMA
    content_hash: str = ""  # the parse cache key: sha256 over file bytes, parser id and version and canonical options
    file_sha256: str = ""
    filename: str = ""
    mime: str = ""
    language: str | None = None  # dominant language, ISO 639-1
    languages: list[LanguageGuess] = []
    page_count: int = 0
    pages: list[Page] = []
    blocks: list[Block] = []  # in reading order
    markdown: str = ""
    text: str = ""
    metadata: dict[str, Any] = {}  # title, author, created ... as the file states them
    provenance: Provenance
    stats: DocStats = DocStats()

    # ---------------------------------------------------------------- access

    def page(self, number: int) -> Page | None:
        return next((p for p in self.pages if p.number == number), None)

    def page_blocks(self, number: int) -> list[Block]:
        return [b for b in self.blocks if b.page == number]

    def block(self, block_id: str) -> Block | None:
        return next((b for b in self.blocks if b.id == block_id), None)

    def tables(self) -> list[Block]:
        return [b for b in self.blocks if b.type == "table" and b.table]

    def table_rows(self, index: int = 0, header: bool = True) -> list[dict[str, str]]:
        """Rows of the `index`-th table in reading order as a list of dicts."""
        tables = self.tables()
        if index >= len(tables):
            raise IndexError(f"the document has {len(tables)} tables")
        return tables[index].table.to_rows(header)  # type: ignore[union-attr]

    def page_text(self, number: int, include_furniture: bool = False) -> str:
        return "\n\n".join(b_text(b) for b in self.page_blocks(number) if include_furniture or b.type not in FURNITURE)

    # ---------------------------------------------------------------- rendering

    def render(self) -> "Document":
        """Fills `markdown`, `text`, block spans and `stats` from the blocks. Parsers call this once after the blocks are final."""
        parts: list[str] = []
        md: list[str] = []
        pos = 0
        for b in sorted(self.blocks, key=lambda x: x.order):
            t = b_text(b)
            b.text_start, b.text_end = pos, pos + len(t)
            parts.append(t)
            pos += len(t) + 2
            if b.type not in FURNITURE:
                md.append(block_markdown(b))
        self.text = "\n\n".join(parts)
        self.markdown = "\n\n".join(x for x in md if x)
        confs = [b.confidence for b in self.blocks if b.confidence is not None]
        self.stats = DocStats(chars=len(self.text), words=len(self.text.split()), blocks=len(self.blocks), tables=len(self.tables()),
                              figures=sum(1 for b in self.blocks if b.type == "figure"), ocr_pages=sum(1 for p in self.pages if p.text_source in ("ocr", "mixed")),
                              mean_confidence=round(sum(confs) / len(confs), 4) if confs else None)
        self.page_count = self.page_count or len(self.pages)
        return self

    # ---------------------------------------------------------------- locating text

    def _candidates(self) -> Iterator[tuple[Block, str, BBox | None, int | None]]:
        """(block, text, box, offset in Document.text) for every searchable unit: a block, each of its lines, and each table cell."""
        for b in self.blocks:
            base = b.text_start
            yield b, b_text(b), b.bbox, base
            if b.type == "table" and b.table:
                for c in b.table.cells:
                    if c.text.strip():
                        yield b, c.text, c.bbox or b.bbox, None
            else:
                for ln in b.lines:
                    yield b, ln.text, ln.bbox, None

    def locate(self, quote: str, *, min_score: float = 0.85, limit: int = 3, page: int | None = None) -> list[Location]:
        """Where `quote` occurs. An exact match (ignoring case, spacing and typographic punctuation) scores 1.0 and is narrowed to the smallest unit
        that contains it (a line or a table cell rather than the whole block); otherwise a fuzzy match at least `min_score` is returned. Best first."""
        needle = normalize_text(quote)
        if len(needle) < 2:
            return []
        exact: list[Location] = []
        for b, text, box, base in self._candidates():
            if page is not None and b.page != page:
                continue
            hay = normalize_text(text)
            if needle in hay:
                start = None
                if base is not None:  # the offset is only given when a plain case-insensitive search finds the quote in the raw text
                    raw = text.lower().find(quote.strip().lower())
                    start = base + raw if raw >= 0 else None
                exact.append(Location(page=b.page, bbox=box, block_id=b.id, quote=quote.strip(), score=1.0, start=start,
                                      end=None if start is None else start + len(quote.strip())))
        if exact:
            # prefer the narrowest unit (smallest box) so the citation points at the line or cell, not the whole block
            exact.sort(key=lambda x: (x.bbox.area() if x.bbox else 9.0))
            seen: set[tuple[int, str | None, float]] = set()
            out = []
            for loc in exact:
                key = (loc.page, loc.block_id, round(loc.bbox.area(), 5) if loc.bbox else -1.0)
                if key not in seen:
                    seen.add(key)
                    out.append(loc)
            return out[:limit]
        from rapidfuzz import fuzz

        fuzzy: list[Location] = []
        for b, text, box, base in self._candidates():
            if page is not None and b.page != page:
                continue
            hay = normalize_text(text)
            if not hay:
                continue
            score = fuzz.partial_ratio(needle, hay) / 100.0 if len(hay) >= len(needle) else fuzz.ratio(needle, hay) / 100.0
            if score >= min_score:
                fuzzy.append(Location(page=b.page, bbox=box, block_id=b.id, quote=text.strip()[:300], score=round(score, 4)))
        fuzzy.sort(key=lambda x: (-x.score, x.bbox.area() if x.bbox else 9.0))
        return fuzzy[:limit]

    def contains_text(self, quote: str, min_score: float = 0.85) -> float:
        """Best match score of `quote` anywhere in the document (0 when absent)."""
        locs = self.locate(quote, min_score=min_score, limit=1)
        return locs[0].score if locs else 0.0


def b_text(b: Block) -> str:
    """The text a block contributes to Document.text: a table is its rows joined with ' | '."""
    if b.type == "table" and b.table:
        return b.table.to_text()
    return b.text


def block_markdown(b: Block) -> str:
    if b.type == "heading":
        return "#" * max(1, min(6, b.level or 2)) + " " + b.text.strip()
    if b.type == "list":
        items = b.items or [x for x in b.text.splitlines() if x.strip()]
        return "\n".join((f"{i + 1}. " if b.ordered else "- ") + t.strip() for i, t in enumerate(items))
    if b.type == "table" and b.table:
        cap = f"*{b.table.caption.strip()}*\n\n" if b.table.caption else ""
        return cap + b.table.to_markdown()
    if b.type == "figure":
        f = b.figure
        label = (f.caption if f and f.caption else b.text or "figure").strip()
        return f"![{label}]" + (f"\n\n*{f.description.strip()}*" if f and f.description else "")
    if b.type == "formula":
        return f"$$\n{b.text.strip()}\n$$"
    if b.type == "code":
        return f"```\n{b.text}\n```"
    return b.text.strip()
