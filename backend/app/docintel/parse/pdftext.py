# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The fast path for PDFs that carry a text layer: PDFium only, no models.

Text runs come from PDFium's text page with their boxes and font sizes. Runs on one visual line become a line; lines that follow each other in the same
column and the same type size become a paragraph; paragraphs set in a clearly larger or bold face become headings; lines that repeat at the top or bottom
of most pages (running headers and footers, page numbers) are marked as such. Every block keeps its lines with their own boxes, so a citation can point at
one line. Tables are not reconstructed here (use `strategy` auto or layout for that).
"""
import ctypes
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.metadata import version as dist_version
from typing import Any, Literal

from app.docintel.document import BBox, Block, BlockSource, Document, Line, Page, PageImage, Provenance
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import DetectedType, ParseInput, RunContext, to_thread
from app.docintel.models import ParseOptions
from app.docintel.parse import images, invisible, layout
from app.docintel.parse.inputs import pdfium_lock

CANON = 2  # bump when the mapping to the canonical model changes (or what is hidden from the reader, `invisible.remove_hidden`)
MIN_TEXT_CHARS = 25  # a page with fewer non-space characters than this counts as having no text layer
RUN_GAP_EM = 2.0  # runs on one line further apart than this many ems are separate lines (columns, table cells)
HEADING_RATIO = 1.18  # a paragraph this much larger than the body text is a heading
EDGE = 0.12  # share of the page height at the top and the bottom where running headers and footers live
_BULLET = re.compile(r"^\s*(?:[\u2022\u25CF\u25E6\u25AA\u2023\u2043\-\u2013\*]|\(?\d{1,3}[.)]|\(?[a-zA-Z][.)])\s+")
_PAGE_NUMBER = re.compile(r"^(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?$", re.I)


def pdfium_version() -> str:
    return dist_version("pypdfium2")


def selected_pages(options: ParseOptions, total: int | None = None) -> list[int] | None:
    """The 1-based pages a parse is asked for (`page_range`, else the first `max_pages`), or None for all. With `total` the list is clipped to the document."""
    if options.page_range:
        pages = sorted({p for p in options.page_range if p >= 1})
        if total is not None:
            pages = [p for p in pages if p <= total]
            if not pages:
                raise DocIntelError("invalid_input", f"The page range lies outside the document, which has {total} pages.")
        return pages
    if options.max_pages:
        return list(range(1, (min(total, options.max_pages) if total else options.max_pages) + 1))
    return None


def open_pdf(path: Any, password: str | None) -> Any:
    """A PDFium document; password and damage problems become the stable error codes. Call under `pdfium_lock`."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    try:
        return pdfium.PdfDocument(str(path), password=password or None)
    except pdfium.PdfiumError as e:
        if e.err_code == raw.FPDF_ERR_PASSWORD:
            raise DocIntelError("encrypted_pdf", "The password does not open this PDF." if password else "This PDF is password protected. Supply the password in the parse options.") from e
        raise DocIntelError("corrupt_file", "The PDF could not be read.") from e


def text_layer_stats(path: Any, password: str | None) -> list[int]:
    """Characters (without white space) of the visible text layer of each page: text a reader cannot see (`invisible.remove_hidden`) does not count."""
    with pdfium_lock:
        pdf = open_pdf(path, password)
        try:
            invisible.remove_hidden(pdf)
            counts = []
            for i in range(len(pdf)):
                page = pdf[i]
                tp = page.get_textpage()
                counts.append(len("".join(tp.get_text_range().split())))
                tp.close()
                page.close()
            return counts
        finally:
            pdf.close()


# ---------------------------------------------------------------- geometry of one page


@dataclass
class Run:
    """A line of text as laid out on the displayed page, in points from the top-left."""

    text: str
    l: float
    t: float
    r: float
    b: float
    size: float
    bold: bool
    conf: float | None = None  # OCR confidence 0..1

    @property
    def height(self) -> float:
        return max(self.b - self.t, 0.1)


@dataclass
class Para:
    lines: list[Run] = field(default_factory=list)
    is_list: bool = False

    @property
    def last(self) -> Run:
        return self.lines[-1]

    def box(self) -> tuple[float, float, float, float]:
        return (min(x.l for x in self.lines), min(x.t for x in self.lines), max(x.r for x in self.lines), max(x.b for x in self.lines))

    def size(self) -> float:
        return statistics.median(x.size for x in self.lines)


def _to_page(x: float, y: float, rot: int, w0: float, h0: float) -> tuple[float, float]:
    """A PDF point (origin bottom-left of the unrotated page) as a point of the displayed page (origin top-left)."""
    if rot == 90:
        return y, x
    if rot == 180:
        return w0 - x, y
    if rot == 270:
        return h0 - y, w0 - x
    return x, h0 - y


def _font(tp: Any, rect: tuple[float, float, float, float]) -> tuple[float, bool]:
    """Font size and boldness of the text in `rect`, read from the character at its centre (or nearer its ends when the centre falls in a gap)."""
    import pypdfium2.raw as raw

    l, b, r, t = rect
    for fx in (0.5, 0.15, 0.85):
        idx = raw.FPDFText_GetCharIndexAtPos(tp.raw, l + (r - l) * fx, (b + t) / 2, 2.0, 2.0)
        if idx >= 0:
            size = float(raw.FPDFText_GetFontSize(tp.raw, idx)) or (t - b) / 1.2
            buf, flags = ctypes.create_string_buffer(128), ctypes.c_int(0)
            raw.FPDFText_GetFontInfo(tp.raw, idx, buf, 128, ctypes.byref(flags))
            name = buf.value.decode("latin-1").lower()
            return size, any(k in name for k in ("bold", "black", "heavy")) or bool(flags.value & 0x40000)
    return (t - b) / 1.2, False


def _read_page(page: Any) -> tuple[float, float, int, list[Run]]:
    """(width, height, rotation, lines) of a PDFium page; lines are merged text runs in points on the displayed page."""
    w, h = page.get_size()
    rot = page.get_rotation()
    l0, b0, r0, t0 = page.get_bbox()
    w0, h0 = r0 - l0, t0 - b0
    tp = page.get_textpage()
    try:
        runs: list[Run] = []
        for i in range(tp.count_rects()):
            rect = tp.get_rect(i)
            text = tp.get_text_bounded(*rect).replace("\r", " ").replace("\n", " ").strip()
            if not text:
                continue
            size, bold = _font(tp, rect)
            (x0, y0), (x1, y1) = _to_page(rect[0] - l0, rect[1] - b0, rot, w0, h0), _to_page(rect[2] - l0, rect[3] - b0, rot, w0, h0)
            runs.append(Run(text, min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1), size, bold))
    finally:
        tp.close()
    return float(w), float(h), rot, _merge_runs(runs)


def _merge_runs(runs: list[Run]) -> list[Run]:
    """Runs on the same visual row that nearly touch form one line; a wide gap (a column or a table cell) starts another line."""
    rows: list[list[Run]] = []
    for run in sorted(runs, key=lambda x: ((x.t + x.b) / 2, x.l)):
        cy = (run.t + run.b) / 2
        row = next((r for r in reversed(rows[-4:]) if abs(cy - sum((x.t + x.b) / 2 for x in r) / len(r)) <= 0.5 * min(run.height, min(x.height for x in r))), None)
        if row is None:
            rows.append([run])
        else:
            row.append(run)
    lines: list[Run] = []
    for row in rows:
        row.sort(key=lambda x: x.l)
        cur = row[0]
        for nxt in row[1:]:
            gap = nxt.l - cur.r
            if gap <= RUN_GAP_EM * max(cur.size, nxt.size):
                joiner = " " if gap > 0.1 * max(cur.size, nxt.size) and not cur.text.endswith(" ") else ""
                cur = Run(cur.text + joiner + nxt.text, cur.l, min(cur.t, nxt.t), nxt.r, max(cur.b, nxt.b), max(cur.size, nxt.size), cur.bold and nxt.bold)
            else:
                lines.append(cur)
                cur = nxt
        lines.append(cur)
    return sorted(lines, key=lambda x: (x.t, x.l))


def group_paragraphs(lines: list[Run]) -> list[Para]:
    open_paras: list[Para] = []
    for line in lines:
        marker = bool(_BULLET.match(line.text))
        best: Para | None = None
        best_gap = 0.0
        for p in open_paras:
            last = p.last
            gap = line.t - last.b
            same_size = max(line.size, last.size) / max(min(line.size, last.size), 0.1) <= 1.12 and line.bold == last.bold
            overlap = min(line.r, last.r) - max(line.l, last.l)
            aligned = overlap >= 0.3 * min(line.r - line.l, last.r - last.l) or abs(line.l - last.l) <= 2 * line.size
            if not (same_size and aligned and -0.3 * line.height <= gap <= 0.9 * line.size):
                continue
            if marker and not p.is_list:
                continue
            if best is None or gap < best_gap:
                best, best_gap = p, gap
        if best is None:
            best = Para(is_list=marker)
            open_paras.append(best)
        best.lines.append(line)
    return open_paras


def _list_items(p: Para) -> tuple[list[str], bool]:
    items: list[str] = []
    ordered = False
    for line in p.lines:
        m = _BULLET.match(line.text)
        if m:
            ordered = ordered or bool(re.search(r"[\d\w]", m.group(0)))
            items.append(line.text[m.end():].strip())
        elif items:
            items[-1] += " " + line.text.strip()
        else:
            items.append(line.text.strip())
    return items, ordered


# ---------------------------------------------------------------- document level


@dataclass
class PageData:
    """One page ready to become blocks: its size in points or pixels, the paragraphs found on it and its stored image."""

    width: float
    height: float
    rotation: int
    paras: list[Para]
    image: PageImage | None
    unit: Literal["pt", "px"] = "pt"


def _furniture(pages: dict[int, PageData]) -> set[int]:
    """Ids (`id(para)`) of paragraphs that are running headers, footers or page numbers."""
    if len(pages) < 2:
        return set()
    seen: dict[str, set[int]] = {}
    edge: list[tuple[str, Para]] = []
    for n, data in pages.items():
        for p in data.paras:
            _, t, _, b = p.box()
            if len(p.lines) <= 2 and (b / data.height <= EDGE or t / data.height >= 1 - EDGE):
                key = re.sub(r"\d+", "#", " ".join(x.text for x in p.lines).lower()).strip()
                seen.setdefault(key, set()).add(n)
                edge.append((key, p))
    need = max(3, int(0.6 * len(pages) + 0.999)) if len(pages) >= 3 else len(pages) + 1
    return {id(p) for key, p in edge if len(seen[key]) >= need or _PAGE_NUMBER.match(" ".join(x.text for x in p.lines).strip())}


def _heading_levels(paras: list[Para], body: float) -> dict[float, int]:
    sizes = sorted({round(p.size() * 2) / 2 for p in paras if p.size() >= body * HEADING_RATIO}, reverse=True)
    return {s: min(i + 1, 6) for i, s in enumerate(sizes)}


def _is_heading(p: Para, text: str, siblings: list[Para], body: float) -> bool:
    """Larger than the body text, or a short bold line standing alone. A table header or a label next to its value is not a heading."""
    if sum(c.isdigit() for c in text) > 0.25 * len(text) or text.endswith(":"):
        return False
    if p.size() >= body * HEADING_RATIO:
        return True
    if not (p.lines[0].bold and p.size() >= body * 0.98 and len(p.lines) <= 2 and len(text) <= 100):
        return False
    l, t, r, b = p.box()
    return not any(o is not p and min(b, o.box()[3]) - max(t, o.box()[1]) > 0.5 * (b - t) for o in siblings)


def _mean(values: list[float | None]) -> float | None:
    got = [v for v in values if v is not None]
    return round(sum(got) / len(got), 4) if got else None


def assemble(data: dict[int, PageData], source: BlockSource) -> tuple[list[Page], list[Block]]:
    """Pages and blocks (in page order, not yet in final reading order) from the paragraphs of each page. `source` is `text_layer` or `ocr`."""
    all_paras = [p for d in data.values() for p in d.paras]
    weighted = [x.size for p in all_paras for x in p.lines for _ in range(max(1, len(x.text) // 10))]
    body = statistics.median(weighted) if weighted else 10.0
    levels = _heading_levels(all_paras, body)
    furniture = _furniture(data)
    out_pages: list[Page] = []
    blocks: list[Block] = []
    for n, d in data.items():
        out_pages.append(Page(number=n, width=d.width, height=d.height, unit=d.unit, rotation=d.rotation, text_source=source if d.paras else "none", image=d.image))
        for p in d.paras:
            l, t, r, b = p.box()
            lines = [Line(text=x.text, bbox=BBox.from_abs(x.l, x.t, x.r, x.b, d.width, d.height), confidence=x.conf) for x in p.lines]
            common: dict[str, Any] = {"page": n, "bbox": BBox.from_abs(l, t, r, b, d.width, d.height), "lines": lines, "source": source, "confidence": _mean([x.conf for x in p.lines])}
            items, ordered = _list_items(p) if p.is_list else ([], False)
            as_list = len(items) >= 2  # one numbered line is a numbered heading or sentence, not a list
            text = "\n".join(items) if as_list else " ".join(x.text for x in p.lines)
            if id(p) in furniture:
                blocks.append(Block(id="", type="header" if (t + b) / 2 / d.height < 0.5 else "footer", text=text, **common))
            elif as_list:
                blocks.append(Block(id="", type="list", text=text, items=items, ordered=ordered, **common))
            elif _is_heading(p, text, d.paras, body):
                blocks.append(Block(id="", type="heading", text=text, level=levels.get(round(p.size() * 2) / 2, 3), **common))
            else:
                blocks.append(Block(id="", type="paragraph", text=text, **common))
    for i, b in enumerate(blocks):
        b.order = i
    return out_pages, blocks


def _build(pdf: Any, options: ParseOptions, ctx: RunContext, pages: list[int]) -> tuple[list[Page], list[Block], list[str]]:
    warnings: list[str] = []
    data: dict[int, PageData] = {}
    for n in pages:
        ctx.check()
        with pdfium_lock:
            page = pdf[n - 1]
            try:
                w, h, rot, lines = _read_page(page)
                image = None
                if options.images and ctx.artifacts_dir is not None:
                    image = page.render(scale=images.render_scale(w, h)).to_pil()
            finally:
                page.close()
        stored = PageImage(**images.save_page_image(image, n, ctx.artifacts_dir)) if image is not None else None  # type: ignore[arg-type]
        data[n] = PageData(w, h, rot, group_paragraphs(lines), stored)
        if not lines:
            warnings.append(f"Page {n} has no text layer. Use the strategy 'auto' or 'ocr' to read it.")
    return (*assemble(data, "text_layer"), warnings)


def read_pages(path: Any, options: ParseOptions, ctx: RunContext, pages: list[int]) -> list[Block]:
    """The text-layer blocks of the 1-based `pages` of a PDF that needs no password: no page images, no tables, ids and reading order still to be given by `layout.finish`."""
    with pdfium_lock:
        pdf = open_pdf(path, None)
    try:
        return _build(pdf, options.model_copy(update={"images": False}), ctx, pages)[1]
    finally:
        with pdfium_lock:
            pdf.close()


def _metadata(pdf: Any) -> dict[str, Any]:
    try:
        raw = pdf.get_metadata_dict(skip_empty=True)
    except Exception:  # noqa: BLE001 - metadata is optional
        return {}
    return {k.lower(): v for k, v in raw.items() if isinstance(v, str) and v.strip()}


def pdf_metadata(path: Any, password: str | None) -> dict[str, Any]:
    """Title, author, creation date and the like as the PDF states them (lower-case keys, empty values left out)."""
    with pdfium_lock:
        pdf = open_pdf(path, password)
        try:
            return _metadata(pdf)
        finally:
            pdf.close()


class PdfTextParser:
    id = "pdf-text"
    label = "PDF text layer (PDFium)"
    version = f"pypdfium2-{pdfium_version()}/canon-{CANON}"

    def accepts(self, detected: DetectedType, options: ParseOptions) -> int:
        return 60 if detected.kind == "pdf" and options.strategy == "fast" else 0

    async def parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext) -> Document:
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return await to_thread(self._parse, src, options, ctx, started)

    def _parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext, started: str) -> Document:
        with pdfium_lock:
            pdf = open_pdf(src.path, options.password)
            total = len(pdf)
        try:
            with pdfium_lock:
                hidden = invisible.remove_hidden(pdf)  # only the open copy loses what a reader cannot see; the file is untouched
            pages = selected_pages(options, total) or list(range(1, total + 1))
            out_pages, blocks, warnings = _build(pdf, options, ctx, pages)
            with pdfium_lock:
                metadata = _metadata(pdf)
        finally:
            with pdfium_lock:
                pdf.close()
        doc = Document(filename=src.filename, mime=src.detected.mime, file_sha256=src.sha256, pages=out_pages, blocks=blocks, page_count=len(out_pages), metadata=metadata,
                       provenance=Provenance(parser=self.id, parser_version=self.version, options=options.key_dict(), strategy="text_layer", libraries={"pypdfium2": pdfium_version()},
                                             warnings=[*hidden, *warnings], started_at=started))
        return layout.finish(doc, options)
