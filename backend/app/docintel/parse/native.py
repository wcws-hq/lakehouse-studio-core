# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Parsers for formats that carry their own structure: text, Markdown, CSV, HTML, Word, PowerPoint, Excel and email.

Nothing here needs OCR or a layout model: the structure (headings, lists, tables with merged cells, slides, sheets) is read straight from the file and
mapped onto the canonical `Document`. Slides carry real boxes from their geometry; the other formats have no page geometry and sit on one page with
`unit="none"` (a spreadsheet gets one page per sheet, a deck one per slide).

Safety: a parser reads data only. It never runs macros, never fetches an external resource and never expands external entities (HTML is parsed by
libxml2's HTML parser, which loads no DTDs or network resources; the Office and email readers use XML parsers with entity resolution switched off).
"""
import abc
import asyncio
import csv
import importlib.metadata
import json
import re
import time
import zipfile
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from app.docintel.document import BBox, Block, Document, Figure, Page, Provenance, Table, TableCell, b_text
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import Cancelled, DetectedType, ParseInput, RunContext
from app.docintel.models import ParseOptions
from app.docintel.parse.layout import finish

CELL_LIMIT = 200_000  # cells read from one sheet or CSV file; the rest is dropped with a warning
LIST_LINES = 100  # a run of plain text without blank lines is cut into blocks of this many lines
_SPACES = re.compile(r"[ \t\f\v\u00a0\u200b\u2007\u202f]+")
_BREAK = "\ue000"  # stands for an explicit line break while whitespace is collapsed


def _clean(s: str) -> str:
    """Spaces collapsed, every line trimmed, blank lines dropped; line breaks kept."""
    lines = (_SPACES.sub(" ", ln).strip() for ln in s.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return "\n".join(ln for ln in lines if ln)


def _flat(s: str) -> str:
    return " ".join(s.split())


def _libs(*names: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in names:
        try:
            out[n] = importlib.metadata.version(n)
        except importlib.metadata.PackageNotFoundError:
            pass
    return out


def _block(page: int, kind: str, text: str = "", **kw: Any) -> Block:
    return Block(id="", type=kind, page=page, text=text, source="native", **kw)  # type: ignore[arg-type]


def _page(number: int = 1, *, width: float = 1.0, height: float = 1.0, unit: str = "none", name: str | None = None) -> Page:
    return Page(number=number, width=width, height=height, unit=unit, text_source="native", name=name)  # type: ignore[arg-type]


def _wanted(options: ParseOptions, total: int) -> list[int]:
    """The 1-based pages (slides, sheets) to parse: an explicit range, else the first `max_pages`, else all."""
    if options.page_range:
        return sorted({p for p in options.page_range if 1 <= p <= total})
    return list(range(1, min(total, options.max_pages or total) + 1))


def _iso(v: Any) -> str:
    return v.isoformat() if isinstance(v, (datetime, date)) else str(v)


class NativeParser(abc.ABC):
    """What the parsers below share: scoring, the thread hop, provenance, timing and error mapping."""

    id = ""
    label = ""
    version = "native-2"
    kinds: tuple[str, ...] = ()
    strategy = "native"
    libraries: tuple[str, ...] = ()

    def accepts(self, detected: DetectedType, options: ParseOptions) -> int:
        return 50 if detected.kind in self.kinds else 0

    async def parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext) -> Document:
        return await asyncio.to_thread(self._run, src, options, ctx)

    def _run(self, src: ParseInput, options: ParseOptions, ctx: RunContext) -> Document:
        started = time.monotonic()
        doc = Document(filename=src.filename, provenance=Provenance(parser=self.id, parser_version=self.version, strategy=self.strategy, libraries=_libs(*self.libraries),
                                                                    started_at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
        try:
            hint = self.build(doc, src, options, ctx)
            finish(doc, options, language_hint=hint)
        except (DocIntelError, Cancelled):
            raise
        except (zipfile.BadZipFile, KeyError) as e:
            raise DocIntelError("corrupt_file", f"The {self.label.lower()} could not be read. The file may be damaged or incomplete.", details={"error": str(e)[:200]}) from e
        except RecursionError as e:
            raise DocIntelError("parse_failed", f"The {self.label.lower()} is nested too deeply to read") from e
        except Exception as e:  # noqa: BLE001
            if type(e).__module__.split(".")[0] in ("lxml", "docx", "pptx", "openpyxl"):  # the format libraries' own "this is not a valid file" errors
                raise DocIntelError("corrupt_file", f"The {self.label.lower()} could not be read. The file may be damaged or incomplete.",
                                    details={"error": f"{type(e).__name__}: {e}"[:200]}) from e
            raise
        doc.provenance.timings_ms = {"parse": int((time.monotonic() - started) * 1000)}
        return doc

    @abc.abstractmethod
    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        """Fills `doc.pages`, `doc.blocks`, `doc.metadata`; returns a language hint (ISO 639-1) when the file states one."""


# ================================================================ text, markdown, csv


def decode_text(data: bytes) -> tuple[str, str]:
    """(text, encoding). A byte-order mark wins, then UTF-8, then the best guess of charset-normalizer, then Latin-1."""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, errors="replace"), enc
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    if len(data) < 512:  # too little text for a statistical guess; Windows-1252 is the likeliest legacy encoding
        try:
            return data.decode("cp1252"), "cp1252"
        except UnicodeDecodeError:
            pass
    from charset_normalizer import from_bytes

    best = from_bytes(data).best()
    if best is not None:
        return str(best), best.encoding
    return data.decode("latin-1"), "latin-1"


_BULLET = re.compile(r"^\s*(?:[-*+\u2022\u2013\u00b7]|\d{1,3}[.)])\s+")


def plain_blocks(text: str, page: int = 1) -> list[Block]:
    """Plain text as blocks: paragraphs split on blank lines (line breaks inside a paragraph kept), runs of bullet lines as lists."""
    out: list[Block] = []
    for para in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        for i in range(0, len(lines), LIST_LINES):
            chunk = lines[i:i + LIST_LINES]
            if len(chunk) >= 2 and all(_BULLET.match(ln) for ln in chunk):
                items = [_BULLET.sub("", ln, count=1) for ln in chunk]
                out.append(_block(page, "list", "\n".join(items), items=items, ordered=bool(re.match(r"\d", chunk[0]))))
            else:
                out.append(_block(page, "paragraph", "\n".join(_SPACES.sub(" ", ln) for ln in chunk)))
    return out


_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$")
_RULE = re.compile(r"^ {0,3}([-*_])([ \t]*\1){2,}[ \t]*$")
_IMAGE = re.compile(r"^\s*!\[([^\]]*)\]\(([^)\s]*)(?:\s+\"([^\"]*)\")?\)\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_PIPE = re.compile(r"(?<!\\)\|")


def _inline(s: str) -> str:
    """Inline Markdown as plain text: links keep their address in brackets, emphasis, code ticks and raw tags go."""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\(((?:https?://|mailto:)[^)\s]*)[^)]*\)", lambda m: m.group(1) if m.group(1) == m.group(2) else f"{m.group(1)} ({m.group(2)})", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", s)
    s = re.sub(r"<((?:https?://|mailto:)[^>\s]+)>", r"\1", s)
    s = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", s)
    s = re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"\1", s)
    s = re.sub(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])", r"\1", s)
    s = re.sub(r"~~(.+?)~~", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"</?[A-Za-z][^>]*>", "", s)
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~])", r"\1", s)
    return _flat(s)


def _table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [_inline(c.replace("\\|", "|")) for c in _PIPE.split(s)]


def _front_matter(lines: list[str]) -> tuple[dict[str, Any], int]:
    """A leading `---` block of `key: value` lines as metadata, and how many lines it takes."""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    for end in range(1, min(len(lines), 60)):
        if lines[end].strip() in ("---", "..."):
            meta: dict[str, Any] = {}
            for ln in lines[1:end]:
                if not ln.strip():
                    continue
                m = re.match(r"^([A-Za-z_][\w -]*):\s*(.*)$", ln)
                if not m:
                    return {}, 0
                value = m.group(2).strip().strip("\"'")
                if value:
                    meta[m.group(1).strip().lower()] = value
            return meta, end + 1
    return {}, 0


def markdown_blocks(text: str, page: int = 1) -> tuple[list[Block], dict[str, Any]]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    meta, i = _front_matter(lines)
    out: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(_block(page, "paragraph", _inline(" ".join(para))))
            para.clear()

    while i < len(lines):
        line = lines[i]
        if not line.strip():
            flush()
            i += 1
            continue
        fence = _FENCE.match(line)
        if fence:
            flush()
            marker, body = fence.group(1), []
            i += 1
            while i < len(lines) and not (lines[i].strip().startswith(marker[0] * len(marker)) and not lines[i].strip().strip(marker[0])):
                body.append(lines[i])
                i += 1
            i += 1
            out.append(_block(page, "code", "\n".join(body)))
            continue
        atx = _ATX.match(line)
        if atx:
            flush()
            if _inline(atx.group(2)):
                out.append(_block(page, "heading", _inline(atx.group(2)), level=len(atx.group(1))))
            i += 1
            continue
        setext = _SETEXT.match(line)
        if setext and para:
            out.append(_block(page, "heading", _inline(" ".join(para)), level=1 if setext.group(1)[0] == "=" else 2))
            para.clear()
            i += 1
            continue
        if _RULE.match(line):
            flush()
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_RULE.match(lines[i + 1]):
            flush()
            rows = [_table_row(line)]
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                rows.append(_table_row(lines[i]))
                i += 1
            out.append(_table_block(page, rows, header_rows=1))
            continue
        item = _ITEM.match(line)
        if item:
            flush()
            items, ordered = [], item.group(2)[0].isdigit()
            while i < len(lines):
                m = _ITEM.match(lines[i])
                if m and m.group(2)[0].isdigit() != ordered:
                    break  # a numbered list after a bulleted one (or the reverse) is a new list
                if m:
                    items.append(_inline(m.group(3)))
                elif lines[i].strip() and lines[i].startswith(("  ", "\t")) and items:
                    items[-1] = f"{items[-1]} {_inline(lines[i])}"  # a wrapped item
                elif not lines[i].strip() and i + 1 < len(lines) and _ITEM.match(lines[i + 1]):
                    pass
                else:
                    break
                i += 1
            items = [t for t in items if t]
            if items:
                out.append(_block(page, "list", "\n".join(items), items=items, ordered=ordered))
            continue
        if line.lstrip().startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                quote.append(lines[i].lstrip()[1:].strip())
                i += 1
            if _inline(" ".join(quote)):
                out.append(_block(page, "paragraph", _inline(" ".join(quote))))
            continue
        image = _IMAGE.match(line)
        if image:
            flush()
            alt = _flat(image.group(1)) or _flat(image.group(3) or "")
            out.append(_block(page, "figure", alt, figure=Figure()))
            i += 1
            continue
        para.append(line.strip())
        i += 1
    flush()
    title = next((b.text for b in out if b.type == "heading" and b.level == 1), None)
    if title and "title" not in meta:
        meta["title"] = title
    return [b for b in out if b.text or b.type in ("table", "figure")], meta


def _table_block(page: int, rows: list[list[str]], header_rows: int = 0, caption: str | None = None) -> Block:
    width = max((len(r) for r in rows), default=0)
    cells = [TableCell(row=r, col=c, text=t, header=r < header_rows) for r, row in enumerate(rows) for c, t in enumerate(row) if t or r < header_rows]
    return _block(page, "table", table=Table(rows=len(rows), cols=width, cells=cells, header_rows=header_rows, caption=caption))


_NUMBER = re.compile(r"^[+-]?[\d.,]+%?$")


def _delimiter(text: str) -> str:
    """The delimiter that splits the first lines into the most consistent number of columns (at least two); a comma when none does."""
    lines = [ln for ln in text.splitlines()[:40] if ln.strip()]
    best, best_score = ",", 0.0
    for cand in (",", ";", "\t", "|"):
        widths = [len(r) for r in csv.reader(lines, delimiter=cand)]
        modal = max(set(widths), key=widths.count) if widths else 1
        score = (widths.count(modal) / len(widths)) * (modal - 1) if modal > 1 else 0.0
        if score > best_score:
            best, best_score = cand, score
    return best


def csv_block(text: str, page: int, warnings: list[str]) -> Block | None:
    csv.field_size_limit(max(csv.field_size_limit(), len(text)))  # a cell may be as large as the file, which the file-size limit already bounds
    rows: list[list[str]] = []
    cells = 0
    for row in csv.reader(text.splitlines(), delimiter=_delimiter(text[:65536])):
        cleaned = [_flat(c) for c in row]
        if not any(cleaned):
            continue
        cells += len(cleaned)
        if cells > CELL_LIMIT:
            warnings.append(f"The table was cut at {CELL_LIMIT:,} cells; the rest was left out")
            break
        rows.append(cleaned)
    if not rows:
        return None
    first = rows[0]
    header = len(rows) > 1 and all(first) and not any(_NUMBER.match(c) for c in first)
    return _table_block(page, rows, header_rows=1 if header else 0)


class TextParser(NativeParser):
    id = "text"
    label = "Text, Markdown and CSV"
    kinds = ("text", "markdown", "csv")
    strategy = "text"
    libraries = ("charset-normalizer",)

    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        text, encoding = decode_text(Path(src.path).read_bytes())
        if encoding not in ("utf-8", "utf-8-sig"):
            doc.provenance.warnings.append(f"The text was not UTF-8 and was read as {encoding}")
        doc.pages = [_page()]
        kind = src.detected.kind
        if kind == "markdown":
            doc.blocks, meta = markdown_blocks(text)
            doc.metadata.update(meta)
        elif kind == "csv":
            block = csv_block(text, 1, doc.provenance.warnings)
            doc.blocks = [block] if block else []
        elif src.detected.ext == "json":
            doc.blocks = _json_blocks(text) or plain_blocks(text)
        else:
            doc.blocks = plain_blocks(text)
        ctx.check()
        return None


def _json_blocks(text: str) -> list[Block]:
    try:
        pretty = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        return []
    lines = pretty.split("\n")
    return [_block(1, "code", "\n".join(lines[i:i + LIST_LINES])) for i in range(0, len(lines), LIST_LINES)]


# ================================================================ HTML

_DROP = {"script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "canvas", "nav", "head", "link", "meta", "title", "button", "select", "option", "input", "textarea"}
_BLOCKS = {"p", "div", "section", "article", "main", "header", "footer", "aside", "blockquote", "ul", "ol", "dl", "table", "pre", "figure", "form", "fieldset", "details", "summary",
           "address", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "li", "dd", "dt", "caption", "center", "body", "html", "figcaption", "thead", "tbody", "tfoot", "tr", "td", "th",
           "legend", "menu", "dir"}
_SECTIONING = {"article", "section", "aside"}  # a header or footer inside one of these belongs to the section, not to the page


def _span(value: Any, cap: int) -> int:
    try:
        return max(1, min(int(str(value).strip()), cap))
    except (TypeError, ValueError):
        return 1


class _Html:
    """Walks a parsed HTML tree and produces blocks."""

    def __init__(self) -> None:
        from bs4.element import PreformattedString

        self.blocks: list[Block] = []
        self._skip_types = (PreformattedString,)

    # ---- inline text
    def text(self, nodes: list[Any], skip_lists: bool = False) -> str:
        from bs4.element import NavigableString

        parts: list[str] = []

        def visit(n: Any) -> None:
            if isinstance(n, self._skip_types):
                return
            if isinstance(n, NavigableString):
                parts.append(str(n))
                return
            name = n.name
            if name in _DROP or (skip_lists and name in ("ul", "ol")):
                return
            if name == "br":
                parts.append(_BREAK)
                return
            block = name in _BLOCKS
            if block:
                parts.append(" ")
            for c in n.children:
                visit(c)
            if block:
                parts.append(" ")

        for n in nodes:
            visit(n)
        joined = _SPACES.sub(" ", re.sub(r"\s+", " ", "".join(parts)))
        return "\n".join(ln.strip() for ln in joined.split(_BREAK) if ln.strip())

    # ---- structure
    def container(self, node: Any, sectioned: bool) -> None:
        from bs4.element import NavigableString

        buf: list[Any] = []
        for child in node.children:
            if isinstance(child, NavigableString):
                if not isinstance(child, self._skip_types):
                    buf.append(child)
                continue
            if child.name in _DROP or self.hidden(child):
                continue
            if child.name in _BLOCKS:
                self.flush(buf)
                self.element(child, sectioned)
            else:
                buf.append(child)
        self.flush(buf)

    @staticmethod
    def hidden(el: Any) -> bool:
        style = (el.get("style") or "").replace(" ", "").lower()
        return el.has_attr("hidden") or "display:none" in style or el.get("aria-hidden") == "true"

    def flush(self, buf: list[Any]) -> None:
        if not buf:
            return
        text = self.text(buf)
        if text:
            self.blocks.append(_block(1, "paragraph", text))
        else:
            for n in buf:
                for img in ([n] if getattr(n, "name", None) == "img" else n.find_all("img") if hasattr(n, "find_all") else []):
                    self.image(img)
        buf.clear()

    def image(self, img: Any, caption: str | None = None) -> None:
        alt = _flat(img.get("alt") or img.get("title") or "")
        if alt or caption:
            self.blocks.append(_block(1, "figure", alt or caption or "", figure=Figure(caption=caption)))

    def element(self, el: Any, sectioned: bool) -> None:
        name = el.name
        if len(name) == 2 and name[0] == "h" and name[1] in "123456":
            text = self.text([el])
            if text:
                self.blocks.append(_block(1, "heading", _flat(text), level=int(name[1])))
        elif name == "p":
            text = self.text([el])
            if text:
                self.blocks.append(_block(1, "paragraph", text))
            else:
                for img in el.find_all("img"):
                    self.image(img)
        elif name in ("ul", "ol", "menu", "dir"):
            self.list(el)
        elif name == "dl":
            self.definitions(el)
        elif name == "table":
            self.table(el)
        elif name == "pre":
            code = el.get_text().strip("\n").rstrip()
            if code.strip():
                self.blocks.append(_block(1, "code", code))
        elif name == "figure":
            self.figure(el, sectioned)
        elif name in ("header", "footer") and not sectioned:
            sub = _Html()
            sub.container(el, True)
            text = "\n".join(b_text(b) for b in sub.blocks)
            if text.strip():
                self.blocks.append(_block(1, name, text))
        elif name in _SECTIONING:
            self.container(el, True)
        elif name == "hr":
            return
        else:
            self.container(el, sectioned)

    def list(self, el: Any) -> None:
        items: list[str] = []

        def collect(lst: Any) -> None:
            for child in lst.children:
                if getattr(child, "name", None) != "li":
                    continue
                text = self.text(list(child.children), skip_lists=True)
                if text:
                    items.append(_flat(text))
                for nested in child.find_all(["ul", "ol"], recursive=False):
                    collect(nested)

        collect(el)
        if items:
            self.blocks.append(_block(1, "list", "\n".join(items), items=items, ordered=el.name == "ol"))

    def definitions(self, el: Any) -> None:
        term: str | None = None
        defs: list[str] = []

        def emit() -> None:
            line = ": ".join(x for x in (term, "; ".join(defs)) if x)
            if line:
                self.blocks.append(_block(1, "paragraph", line))

        for child in el.children:
            name = getattr(child, "name", None)
            if name == "dt":
                emit()
                term, defs = _flat(self.text([child])), []
            elif name == "dd":
                defs.append(_flat(self.text([child])))
        emit()

    def figure(self, el: Any, sectioned: bool) -> None:
        img = el.find("img")
        cap_el = el.find("figcaption")
        caption = _flat(self.text([cap_el])) if cap_el is not None else None
        if img is None:
            self.container(el, sectioned)
            return
        alt = _flat(img.get("alt") or img.get("title") or "")
        self.blocks.append(_block(1, "figure", alt or caption or "", figure=Figure(caption=caption or None)))

    def table(self, el: Any) -> None:
        rows = [tr for tr in el.find_all("tr") if tr.find_parent("table") is el]
        occupied: set[tuple[int, int]] = set()
        cells: list[TableCell] = []
        header_flags: dict[int, list[bool]] = {}
        n_cols = 0
        n_rows = len(rows)
        for r, tr in enumerate(rows):
            c = 0
            in_head = tr.find_parent(["thead"]) is not None
            for td in tr.find_all(["td", "th"], recursive=False):
                while (r, c) in occupied:
                    c += 1
                cs, rs = _span(td.get("colspan"), 500), _span(td.get("rowspan"), n_rows - r)
                header = td.name == "th" or in_head
                cells.append(TableCell(row=r, col=c, row_span=rs, col_span=cs, text=self.text([td]).replace("\n", " "), header=header))
                header_flags.setdefault(r, []).append(header)
                occupied.update((rr, cc) for rr in range(r, r + rs) for cc in range(c, c + cs))
                c += cs
            n_cols = max(n_cols, c)
        if not cells:
            return
        n_rows = max(n_rows, max(x.row + x.row_span for x in cells))
        n_cols = max(n_cols, max(x.col + x.col_span for x in cells))
        header_rows = 0
        while header_flags.get(header_rows) and all(header_flags[header_rows]):
            header_rows += 1
        cap = el.find("caption")
        caption = _flat(self.text([cap])) if cap is not None and cap.find_parent("table") is el else None
        self.blocks.append(_block(1, "table", table=Table(rows=n_rows, cols=n_cols, cells=cells, header_rows=header_rows, caption=caption or None)))


class HtmlParser(NativeParser):
    id = "html"
    label = "HTML page"
    kinds = ("html",)
    libraries = ("beautifulsoup4", "lxml")

    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        blocks, meta, lang = html_blocks(Path(src.path).read_bytes())
        doc.pages = [_page()]
        doc.blocks = blocks
        doc.metadata.update(meta)
        ctx.check()
        return lang


def html_blocks(data: bytes | str) -> tuple[list[Block], dict[str, Any], str | None]:
    """(blocks, metadata, language hint) of an HTML document or fragment."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(data, "lxml")
    meta: dict[str, Any] = {}
    if soup.title and soup.title.get_text().strip():
        meta["title"] = _flat(soup.title.get_text())
    for tag in soup.find_all("meta"):
        key = (tag.get("name") or tag.get("property") or "").lower()
        value = _flat(tag.get("content") or "")
        if value and key in ("author", "description", "keywords", "date", "article:published_time", "og:title", "og:description"):
            meta.setdefault(key.replace("og:", "").replace("article:", ""), value)
    html = soup.find("html")
    lang = (html.get("lang") or "").split("-")[0].lower() if html is not None else ""
    walker = _Html()
    walker.container(soup.body or soup, False)
    return walker.blocks, meta, lang if len(lang) == 2 else None


# ================================================================ Word

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SKIP_W = {"del", "txbxContent", "Fallback", "instrText", "delText"}  # deleted text, text boxes (their text is read as their own paragraphs), the legacy copy of a drawing, field codes


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _on(props: Any, tag: str) -> bool:
    """Whether a Word run or paragraph property such as `<w:vanish/>` is switched on."""
    node = props.find(_W + tag)
    return node is not None and node.get(_W + "val") not in ("0", "false", "off")


def _hidden_run(run: Any) -> bool:
    """Text a reader of the document does not see: marked hidden, or white without any shading or highlight behind it. White text inside a table is kept: the table style may
    shade it."""
    props = run.find(_W + "rPr")
    if props is None:
        return False
    if _on(props, "vanish"):
        return True
    color = props.find(_W + "color")
    if color is None or (color.get(_W + "val") or "").upper() not in ("FFFFFF", "FFF") or props.find(_W + "shd") is not None or props.find(_W + "highlight") is not None:
        return False
    for parent in run.iterancestors():
        name = _local(parent.tag)
        if name in ("tc", "tbl", "txbxContent"):
            return False
        if name == "p":
            ppr = parent.find(_W + "pPr")
            return ppr is None or ppr.find(_W + "shd") is None
    return True


def _walk(el: Any) -> Iterator[Any]:
    for ch in el:
        name = _local(ch.tag)
        if not name or name in _SKIP_W or (name == "r" and _hidden_run(ch)):
            continue
        yield ch
        yield from _walk(ch)


def _ptext(p: Any) -> str:
    parts: list[str] = []
    for ch in _walk(p):
        name = _local(ch.tag)
        if name == "t":
            parts.append(ch.text or "")
        elif name == "tab":
            parts.append("\t")
        elif name in ("br", "cr") and ch.get(_W + "type") in (None, "textWrapping"):
            parts.append("\n")
        elif name == "noBreakHyphen":
            parts.append("-")
    return _clean("".join(parts))


def _body_items(parent: Any) -> Iterator[Any]:
    """The paragraphs and tables of a body, header or cell in order, looking through content controls."""
    for child in parent.iterchildren():
        name = _local(child.tag)
        if name in ("p", "tbl"):
            yield child
        elif name in ("sdt", "customXml"):
            inner = child.find(_W + "sdtContent") if name == "sdt" else child
            if inner is not None:
                yield from _body_items(inner)


class DocxParser(NativeParser):
    id = "docx"
    label = "Word document"
    kinds = ("docx",)
    libraries = ("python-docx", "lxml")

    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        import docx
        from docx.opc.exceptions import PackageNotFoundError

        try:
            word = docx.Document(str(src.path))
        except PackageNotFoundError as e:
            raise DocIntelError("corrupt_file", "The Word document could not be read. The file may be damaged or incomplete.") from e
        return _DocxReader(word).read(doc, ctx)


class _DocxReader:
    """One Word document being read. The state lives here and not on the registered parser, so parses can run side by side."""

    def __init__(self, word: Any) -> None:
        self._doc = word
        self._numbering: dict[tuple[str, int], bool] = {}

    def read(self, doc: Document, ctx: RunContext) -> str | None:
        word = self._doc
        doc.pages = [_page()]
        hidden = sum(1 for run in word.element.body.iter(_W + "r") if _hidden_run(run))
        if hidden:
            doc.provenance.warnings.append(f"{hidden} hidden text run{'s' if hidden != 1 else ''} (text marked hidden, or white text on no background) {'was' if hidden == 1 else 'were'} ignored")
        header = self._furniture(word, "header")
        footer = self._furniture(word, "footer")
        body: list[Block] = []
        pending: list[str] = []
        pending_key: str | None = None
        pending_ordered = False

        def close() -> None:
            nonlocal pending, pending_key
            if pending:
                body.append(_block(1, "list", "\n".join(pending), items=list(pending), ordered=pending_ordered))
            pending, pending_key = [], None

        for n, el in enumerate(_body_items(word.element.body)):
            if n % 200 == 0:
                ctx.check()
            if _local(el.tag) == "tbl":
                close()
                block = self._table(el)
                if block:
                    body.append(block)
                continue
            text = _ptext(el)
            figures = self._figures(el)
            list_info = self._list_info(el)
            if text and list_info:
                key, ordered = list_info
                if pending_key != key:
                    close()
                    pending_key, pending_ordered = key, ordered
                pending.append(text)
            elif text:
                close()
                level = self._heading_level(el)
                if level:
                    body.append(_block(1, "heading", _flat(text), level=level))
                elif self._style_name(el).lower() in ("caption", "figure caption", "table caption"):
                    body.append(_block(1, "caption", text))
                else:
                    body.append(_block(1, "paragraph", text))
            if figures:
                close()
                body.extend(figures)
        close()
        doc.blocks = header + body + footer
        self._metadata(doc, word)
        lang = (word.core_properties.language or "").split("-")[0].lower()
        return lang if len(lang) == 2 else None

    # ---- styles and lists
    def _style(self, p: Any) -> Any:
        from docx.text.paragraph import Paragraph

        try:
            return Paragraph(p, self._doc._body).style
        except Exception:  # noqa: BLE001 - a broken style reference means "no style"
            return None

    def _style_name(self, p: Any) -> str:
        style = self._style(p)
        return (style.name or "") if style is not None else ""

    def _heading_level(self, p: Any) -> int | None:
        style = self._style(p)
        chain = []
        for _ in range(8):
            if style is None:
                break
            chain.append(style)
            m = re.fullmatch(r"heading\s*([1-9])", (style.name or "").strip().lower()) or re.fullmatch(r"heading([1-9])", (style.style_id or "").lower())
            if m:
                return min(int(m.group(1)), 6)
            if (style.name or "").strip().lower() == "title":
                return 1
            style = style.base_style
        for ppr in [p.find(_W + "pPr"), *(st.element.pPr for st in chain)]:  # an outline level marks a heading whatever the style is called
            lvl = ppr.find(_W + "outlineLvl") if ppr is not None else None
            value = lvl.get(_W + "val") if lvl is not None else None
            if value and value.isdigit() and int(value) < 9:
                return min(int(value) + 1, 6)
        return None

    def _list_info(self, p: Any) -> tuple[str, bool] | None:
        """(list key, ordered) when the paragraph is a list item."""
        ppr = p.find(_W + "pPr")
        num_id, ilvl = None, 0
        if ppr is not None:
            num = ppr.find(_W + "numPr")
            if num is not None:
                nid, lv = num.find(_W + "numId"), num.find(_W + "ilvl")
                num_id = nid.get(_W + "val") if nid is not None else None
                ilvl = int(lv.get(_W + "val")) if lv is not None and (lv.get(_W + "val") or "").isdigit() else 0
        style = self._style(p)
        name = ""
        depth = 0
        while num_id is None and style is not None and depth < 8:
            name = name or (style.name or "")
            sp = style.element.pPr
            num = sp.find(_W + "numPr") if sp is not None else None
            if num is not None and num.find(_W + "numId") is not None:
                num_id = num.find(_W + "numId").get(_W + "val")
            style, depth = style.base_style, depth + 1
        own = self._style_name(p)
        if num_id in (None, "0"):
            if own.startswith("List Bullet"):
                return "style:bullet", False
            if own.startswith("List Number"):
                return "style:number", True
            return None
        return f"num:{num_id}", self._is_ordered(num_id, ilvl, own)

    def _is_ordered(self, num_id: str, ilvl: int, style_name: str) -> bool:
        key = (num_id, ilvl)
        if key not in self._numbering:
            ordered = style_name.startswith("List Number")
            try:
                root = self._doc.part.numbering_part.element
                abstract = root.xpath(f'w:num[@w:numId="{num_id}"]/w:abstractNumId/@w:val')
                if abstract:
                    fmt = root.xpath(f'w:abstractNum[@w:abstractNumId="{abstract[0]}"]/w:lvl[@w:ilvl="{ilvl}"]/w:numFmt/@w:val')
                    if fmt:
                        ordered = fmt[0] not in ("bullet", "none")
            except Exception:  # noqa: BLE001 - a missing or odd numbering part falls back to the style name
                pass
            self._numbering[key] = ordered
        return self._numbering[key]

    # ---- pictures
    def _figures(self, p: Any) -> list[Block]:
        out: list[Block] = []
        for ch in _walk(p):
            name = _local(ch.tag)
            if name == "drawing":
                kinds = {_local(x.tag) for x in _walk(ch)}
                if "pic" in kinds or "chart" in kinds:
                    props = next((x for x in _walk(ch) if _local(x.tag) == "docPr"), None)
                    alt = _flat((props.get("descr") or props.get("title") or "") if props is not None else "")
                    out.append(_block(1, "figure", alt, figure=Figure(kind="chart" if "chart" in kinds else None)))
            elif name == "imagedata":  # legacy VML picture
                out.append(_block(1, "figure", _flat(ch.get("title") or ""), figure=Figure()))
        return out

    # ---- tables
    def _cell_text(self, tc: Any) -> str:
        parts: list[str] = []
        for el in _body_items(tc):
            if _local(el.tag) == "p":
                t = _ptext(el)
                if t:
                    parts.append(t)
            else:
                for tr in el.iterchildren(_W + "tr"):
                    row = " ".join(self._cell_text(tc2) for tc2 in tr.iterchildren(_W + "tc"))
                    if row.strip():
                        parts.append(_flat(row))
        return "\n".join(parts)

    def _bold(self, tc: Any) -> bool:
        from docx.text.paragraph import Paragraph

        seen = False
        for p in tc.iterchildren(_W + "p"):
            para = Paragraph(p, self._doc._body)
            for run in para.runs:
                if not run.text.strip():
                    continue
                seen = True
                bold = run.bold
                if bold is None:
                    bold = (run.style.font.bold if run.style is not None else None) or para.style.font.bold
                if not bold:
                    return False
        return seen

    def _table(self, tbl: Any) -> Block | None:
        cells: list[TableCell] = []
        open_merge: dict[int, TableCell] = {}
        marked_header = 0
        counting_header = True
        first_row_bold: list[bool] = []
        n_rows = n_cols = 0
        for r, tr in enumerate(tbl.iterchildren(_W + "tr")):
            n_rows = r + 1
            trpr = tr.find(_W + "trPr")
            before = trpr.find(_W + "gridBefore") if trpr is not None else None
            c = int(before.get(_W + "val")) if before is not None and (before.get(_W + "val") or "").isdigit() else 0
            if counting_header and trpr is not None and trpr.find(_W + "tblHeader") is not None:
                marked_header += 1
            else:
                counting_header = False
            for tc in tr.iterchildren(_W + "tc"):
                pr = tc.find(_W + "tcPr")
                span_el = pr.find(_W + "gridSpan") if pr is not None else None
                span = int(span_el.get(_W + "val")) if span_el is not None and (span_el.get(_W + "val") or "").isdigit() else 1
                span = max(1, min(span, 500))
                vm = pr.find(_W + "vMerge") if pr is not None else None
                continuing = vm is not None and vm.get(_W + "val") in (None, "continue")
                if continuing and c in open_merge:
                    open_merge[c].row_span += 1
                else:
                    cell = TableCell(row=r, col=c, col_span=span, text=self._cell_text(tc))
                    cells.append(cell)
                    if vm is not None:
                        open_merge[c] = cell
                    else:
                        open_merge.pop(c, None)
                    if r == 0:
                        first_row_bold.append(bool(cell.text) and self._bold(tc))
                c += span
            n_cols = max(n_cols, c)
        if not cells:
            return None
        header_rows = marked_header
        if not header_rows and n_rows >= 2 and any(first_row_bold) and all(b for b, x in zip(first_row_bold, [c for c in cells if c.row == 0]) if x.text):
            header_rows = 1
        for cell in cells:
            cell.header = cell.row < header_rows
        n_rows = max(n_rows, max(x.row + x.row_span for x in cells))
        return _block(1, "table", table=Table(rows=n_rows, cols=n_cols, cells=cells, header_rows=header_rows))

    # ---- headers, footers, properties
    def _furniture(self, word: Any, kind: str) -> list[Block]:
        out: list[Block] = []
        seen: set[str] = set()
        for section in word.sections:
            parts = [getattr(section, kind)]
            if section.different_first_page_header_footer:
                parts.append(getattr(section, f"first_page_{kind}"))
            if word.settings.odd_and_even_pages_header_footer:
                parts.append(getattr(section, f"even_page_{kind}"))
            for part in parts:
                if part.is_linked_to_previous:  # no definition of its own: inherited, and reading `.paragraphs` would create one
                    continue
                lines = [_ptext(el) if _local(el.tag) == "p" else " ".join(self._cell_text(tc) for tr in el.iterchildren(_W + "tr") for tc in tr.iterchildren(_W + "tc"))
                         for el in _body_items(part._element)]
                text = "\n".join(x for x in (_flat(t) for t in lines) if x)
                if text and text not in seen:
                    seen.add(text)
                    out.append(_block(1, kind, text))
        return out

    @staticmethod
    def _metadata(doc: Document, word: Any) -> None:
        cp = word.core_properties
        for key in ("title", "author", "subject", "keywords", "category", "comments", "last_modified_by", "language", "created", "modified"):
            value = getattr(cp, key, None)
            if value:
                doc.metadata[key] = _iso(value)


# ================================================================ PowerPoint


class PptxParser(NativeParser):
    id = "pptx"
    label = "PowerPoint presentation"
    kinds = ("pptx",)
    libraries = ("python-pptx", "lxml")

    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        from pptx import Presentation
        from pptx.exc import PackageNotFoundError

        try:
            prs = Presentation(str(src.path))
        except PackageNotFoundError as e:
            raise DocIntelError("corrupt_file", "The PowerPoint presentation could not be read. The file may be damaged or incomplete.") from e
        return _PptxReader(prs).read(doc, options, ctx)


class _PptxReader:
    """One presentation being read (see `_DocxReader`)."""

    def __init__(self, prs: Any) -> None:
        self._prs = prs
        self._w = float(prs.slide_width or 9144000)
        self._h = float(prs.slide_height or 6858000)
        self._number = 0

    def read(self, doc: Document, options: ParseOptions, ctx: RunContext) -> str | None:
        prs = self._prs
        slides = list(prs.slides)
        doc.page_count = len(slides)
        for number in _wanted(options, len(slides)):
            ctx.check()
            blocks, title = self._slide(slides[number - 1], number)
            doc.pages.append(_page(number, width=self._w / 12700, height=self._h / 12700, unit="slide", name=title))
            doc.blocks.extend(blocks)
        cp = prs.core_properties
        for key in ("title", "author", "subject", "keywords", "category", "comments", "last_modified_by", "language", "created", "modified"):
            value = getattr(cp, key, None)
            if value:
                doc.metadata[key] = _iso(value)
        lang = (cp.language or "").split("-")[0].lower()
        return lang if len(lang) == 2 else None

    # ---- geometry
    def _box(self, shape: Any, chain: list[Any]) -> BBox | None:
        if None in (shape.left, shape.top, shape.width, shape.height):
            return None
        return self._rect(float(shape.left), float(shape.top), float(shape.left + shape.width), float(shape.top + shape.height), chain)

    def _rect(self, x0: float, y0: float, x1: float, y1: float, chain: list[Any]) -> BBox | None:
        """A rectangle in the coordinates of its group, moved to slide coordinates through the enclosing groups (innermost first)."""
        for grp in chain:
            xfrm = grp._element.grpSpPr.xfrm
            if xfrm is None or xfrm.chOff is None or xfrm.chExt is None or not xfrm.chExt.cx or not xfrm.chExt.cy:
                return None
            sx, sy = grp.width / xfrm.chExt.cx, grp.height / xfrm.chExt.cy
            x0, x1 = grp.left + (x0 - xfrm.chOff.x) * sx, grp.left + (x1 - xfrm.chOff.x) * sx
            y0, y1 = grp.top + (y0 - xfrm.chOff.y) * sy, grp.top + (y1 - xfrm.chOff.y) * sy
        return BBox.from_abs(x0, y0, x1, y1, self._w, self._h)

    # ---- slide
    def _slide(self, slide: Any, number: int) -> tuple[list[Block], str | None]:
        from pptx.enum.shapes import PP_PLACEHOLDER

        self._number = number
        entries: list[tuple[float, float, list[Block]]] = []
        title: str | None = None
        title_types = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE}

        def visit(shapes: Any, chain: list[Any]) -> None:
            nonlocal title
            for shape in shapes:
                if self._shape_type(shape) == "group":
                    visit(shape.shapes, [shape, *chain])
                    continue
                box = self._box(shape, chain)
                blocks = self._shape_blocks(shape, box, chain, title_types)
                if blocks:
                    if title is None and any(b.type == "heading" and b.level == 1 for b in blocks):
                        title = next(b.text for b in blocks if b.type == "heading" and b.level == 1)
                    entries.append((box.y0 if box else 9.0, box.x0 if box else 9.0, blocks))

        visit(slide.shapes, [])
        entries.sort(key=lambda e: (round(e[0], 3), e[1]))  # stable: shapes without geometry keep their order at the end
        blocks = [b for _, _, group in entries for b in group]
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = _clean(slide.notes_slide.notes_text_frame.text)
            if notes:
                blocks.append(_block(number, "paragraph", f"Speaker notes: {notes}"))
        return blocks, title

    @staticmethod
    def _shape_type(shape: Any) -> str:
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        from pptx.shapes.picture import Picture
        from pptx.shapes.placeholder import PlaceholderPicture

        if isinstance(shape, (Picture, PlaceholderPicture)):
            return "picture"
        try:
            kind = shape.shape_type
        except NotImplementedError:
            return "other"
        if kind == MSO_SHAPE_TYPE.GROUP:
            return "group"
        if kind == MSO_SHAPE_TYPE.PICTURE:
            return "picture"
        return "other"

    def _shape_blocks(self, shape: Any, box: BBox | None, chain: list[Any], title_types: set[Any]) -> list[Block]:
        from pptx.enum.shapes import PP_PLACEHOLDER

        n = self._number
        if getattr(shape, "has_table", False) and shape.has_table:
            return [self._table(shape, box, chain)]
        if getattr(shape, "has_chart", False) and shape.has_chart:
            chart = shape.chart
            label = _flat(chart.chart_title.text_frame.text) if chart.has_title and chart.chart_title.has_text_frame else ""
            return [_block(n, "figure", label, bbox=box, figure=Figure(kind="chart"))]
        if self._shape_type(shape) == "picture":
            nv = shape._element.xpath(".//p:cNvPr")
            alt = _flat((nv[0].get("descr") or nv[0].get("title") or "") if nv else "")
            return [_block(n, "figure", alt, bbox=box, figure=Figure())]
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            return []
        ptype = shape.placeholder_format.type if shape.is_placeholder else None
        paragraphs = [(_clean(p.text.replace("\v", "\n")), p) for p in shape.text_frame.paragraphs]
        paragraphs = [(t, p) for t, p in paragraphs if t]
        if not paragraphs:
            return []
        text = "\n".join(t for t, _ in paragraphs)
        if ptype in title_types:
            return [_block(n, "heading", _flat(text), bbox=box, level=1)]
        if ptype in (PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.SLIDE_NUMBER):
            return [_block(n, "footer", text, bbox=box)]
        if ptype == PP_PLACEHOLDER.HEADER:
            return [_block(n, "header", text, bbox=box)]
        inherits_bullets = ptype in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT) and len(paragraphs) > 1
        out: list[Block] = []
        run: list[str] = []
        run_kind: tuple[bool, bool] | None = None  # (is a list, ordered)

        def close() -> None:
            nonlocal run, run_kind
            if run and run_kind:
                if run_kind[0]:
                    out.append(_block(n, "list", "\n".join(run), bbox=box, items=list(run), ordered=run_kind[1]))
                else:
                    out.append(_block(n, "paragraph", "\n".join(run), bbox=box))
            run, run_kind = [], None

        for t, p in paragraphs:
            ppr = p._p.pPr
            bullet, ordered = inherits_bullets, False
            if ppr is not None:
                if ppr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}buNone") is not None:
                    bullet = False
                elif ppr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}buAutoNum") is not None:
                    bullet, ordered = True, True
                elif ppr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}buChar") is not None:
                    bullet = True
            kind = (bullet, ordered if bullet else False)
            if kind != run_kind:
                close()
                run_kind = kind
            run.append(_flat(t) if bullet else t)
        close()
        return out

    def _table(self, shape: Any, box: BBox | None, chain: list[Any]) -> Block:
        tbl = shape.table
        cols = [float(c.width) for c in tbl.columns]
        rows = [float(r.height) for r in tbl.rows]
        left, top = float(shape.left or 0), float(shape.top or 0)
        xs = [left]
        for w in cols:
            xs.append(xs[-1] + w)
        ys = [top]
        for h in rows:
            ys.append(ys[-1] + h)
        cells: list[TableCell] = []
        for r, row in enumerate(tbl.rows):
            for c, cell in enumerate(row.cells):
                if cell.is_spanned:
                    continue
                rs, cs = (cell.span_height, cell.span_width) if cell.is_merge_origin else (1, 1)
                bbox = self._rect(xs[c], ys[r], xs[min(c + cs, len(cols))], ys[min(r + rs, len(rows))], chain)
                text = _flat(cell.text)
                cells.append(TableCell(row=r, col=c, row_span=rs, col_span=cs, text=text, header=bool(tbl.first_row and r == 0), bbox=bbox))
        return _block(self._number, "table", bbox=box, table=Table(rows=len(rows), cols=len(cols), cells=cells, header_rows=1 if tbl.first_row else 0))


# ================================================================ Excel

_MAIN_NS = ("http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://purl.oclc.org/ooxml/spreadsheetml/main")
_BLANK_ROW_CAP = 1000  # this many empty rows in a row means the used range is over (spreadsheets often declare a huge formatted range)


def _format_number(v: float, fmt: str) -> str:
    """A number as the sheet shows it when its format says how many decimals, a percent sign or thousands separators; otherwise the plain value."""
    section = (fmt or "General").split(";")[0]
    pct = "%" in section
    if re.search(r"[eE][+-]", section):
        return format(v, ".15g")
    m = re.search(r"0\.(0+)", section)
    decimals = len(m.group(1)) if m else (0 if re.search(r"[0#]", section) and "General" not in section and "." not in section else None)
    if decimals is None:
        s = format(v, ".15g")
        if "e" in s:
            s = format(float(s), "f").rstrip("0").rstrip(".")
        return s
    value = v * 100 if pct else v
    out = f"{value:,.{decimals}f}" if re.search(r"#,##|0,0", section) else f"{value:.{decimals}f}"
    return out + ("%" if pct else "")


def _cell_text(cell: Any) -> str:
    v = cell.value
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == dtime(0, 0) else v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dtime):
        return v.isoformat(timespec="seconds")
    if isinstance(v, timedelta):
        total = int(v.total_seconds())
        return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"
    if isinstance(v, (int, float)):
        return _format_number(float(v), getattr(cell, "number_format", "General") or "General")
    return _SPACES.sub(" ", str(v)).strip()


def _groups(cells: set[tuple[int, int]], axis: int) -> list[set[tuple[int, int]]]:
    """The cells split into runs of consecutive rows (axis 0) or columns (axis 1); an empty row or column ends a run."""
    index = sorted({c[axis] for c in cells})
    run_of: dict[int, int] = {}
    run = 0
    for i, v in enumerate(index):
        if i and v != index[i - 1] + 1:
            run += 1
        run_of[v] = run
    out: list[set[tuple[int, int]]] = [set() for _ in range(run + 1)]
    for c in cells:
        out[run_of[c[axis]]].add(c)
    return out


def _regions(cells: set[tuple[int, int]]) -> list[set[tuple[int, int]]]:
    done: list[set[tuple[int, int]]] = []
    stack = [cells]
    while stack:
        part = stack.pop()
        for axis in (0, 1):
            groups = _groups(part, axis)
            if len(groups) > 1:
                stack.extend(groups)
                break
        else:
            done.append(part)
    return sorted(done, key=lambda s: (min(r for r, _ in s), min(c for _, c in s)))


def _sheet_index(zf: zipfile.ZipFile) -> dict[str, tuple[str, str]]:
    """sheet name -> (state, part path) from the workbook and its relationships."""
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    rels: dict[str, str] = {}
    names = zf.namelist()
    rel_part = "xl/_rels/workbook.xml.rels"
    if rel_part in names:
        for el in etree.fromstring(zf.read(rel_part), parser):
            rels[el.get("Id") or ""] = el.get("Target") or ""
    out: dict[str, tuple[str, str]] = {}
    for el in etree.fromstring(zf.read("xl/workbook.xml"), parser).iter():
        if _local(el.tag) != "sheet":
            continue
        rid = next((v for k, v in el.attrib.items() if _local(k) == "id"), "")
        target = rels.get(rid, "")
        part = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        out[el.get("name") or ""] = (el.get("state") or "visible", part)
    return out


def _merges(zf: zipfile.ZipFile, part: str) -> list[tuple[int, int, int, int]]:
    """Merged ranges (min_col, min_row, max_col, max_row) of a sheet, streamed from its XML."""
    from lxml import etree
    from openpyxl.utils.cell import range_boundaries

    if part not in zf.namelist():
        return []
    out: list[tuple[int, int, int, int]] = []
    with zf.open(part) as f:
        for _, el in etree.iterparse(f, events=("end",), tag=("{*}mergeCell", "{*}row"), resolve_entities=False, no_network=True, load_dtd=False):
            if _local(el.tag) == "mergeCell":
                ref = el.get("ref") or ""
                if ":" in ref:
                    out.append(tuple(range_boundaries(ref)))  # type: ignore[arg-type]
            else:
                el.clear()
    return out


class XlsxParser(NativeParser):
    id = "xlsx"
    label = "Excel workbook"
    kinds = ("xlsx",)
    libraries = ("openpyxl", "lxml")

    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        import openpyxl

        warnings = doc.provenance.warnings
        with zipfile.ZipFile(src.path) as zf:
            index = _sheet_index(zf)
            wb = openpyxl.load_workbook(str(src.path), read_only=True, data_only=True, keep_links=False)
            try:
                visible = []
                for ws in wb.worksheets:
                    state, part = index.get(ws.title, ("visible", ""))
                    if state != "visible":
                        warnings.append(f"The hidden sheet '{ws.title}' was skipped")
                        continue
                    visible.append((ws, part))
                doc.page_count = len(visible)
                for number in _wanted(options, len(visible)):
                    ctx.check()
                    ws, part = visible[number - 1]
                    doc.pages.append(_page(number, name=ws.title))
                    doc.blocks.extend(self._sheet(ws, zf, part, number, warnings, ctx))
                props = wb.properties
                for key, attr in (("title", "title"), ("author", "creator"), ("subject", "subject"), ("keywords", "keywords"), ("category", "category"),
                                  ("comments", "description"), ("last_modified_by", "lastModifiedBy"), ("created", "created"), ("modified", "modified")):
                    value = getattr(props, attr, None)
                    if value:
                        doc.metadata[key] = _iso(value)
            finally:
                wb.close()
        return None

    def _sheet(self, ws: Any, zf: zipfile.ZipFile, part: str, number: int, warnings: list[str], ctx: RunContext) -> list[Block]:
        texts: dict[tuple[int, int], str] = {}
        ws.reset_dimensions()  # the declared used range is often wrong or huge; read what is there
        blank_run = 0
        for r, row in enumerate(ws.iter_rows(), start=1):
            if r % 20000 == 0:
                ctx.check()
            seen = False
            for c, cell in enumerate(row, start=1):
                text = _cell_text(cell)
                if text:
                    texts[(r, c)] = text
                    seen = True
            blank_run = 0 if seen else blank_run + 1
            if blank_run > _BLANK_ROW_CAP:
                break
            if len(texts) > CELL_LIMIT:
                warnings.append(f"The sheet '{ws.title}' was cut at {CELL_LIMIT:,} cells; the rest was left out")
                break
        out: list[Block] = [_block(number, "heading", ws.title, level=2)]
        if not texts:
            return out
        merges = _merges(zf, part) if part else []
        covered: set[tuple[int, int]] = set()
        origins: dict[tuple[int, int], tuple[int, int]] = {}
        for c0, r0, c1, r1 in merges:
            if (r0, c0) not in texts and not any((r, c) in texts for r in range(r0, min(r1, r0 + 50) + 1) for c in range(c0, min(c1, c0 + 50) + 1)):
                continue
            origins[(r0, c0)] = (r1 - r0 + 1, c1 - c0 + 1)
            covered.update((r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1) if (r, c) != (r0, c0))
        occupied = set(texts) | set(origins) | covered
        for region in _regions(occupied):
            r_min, c_min = min(r for r, _ in region), min(c for _, c in region)
            r_max, c_max = max(r for r, _ in region), max(c for _, c in region)
            filled = [p for p in region if p in texts]
            if len(filled) == 1:  # a lone value (a title in a merged banner) reads as a paragraph, not as a one-cell table
                out.append(_block(number, "paragraph", texts[filled[0]]))
                continue
            header_rows = 1 if r_max > r_min else 0
            cells = []
            for pos in sorted(region):
                if pos in covered:
                    continue
                rs, cs = origins.get(pos, (1, 1))
                rs, cs = min(rs, r_max - pos[0] + 1), min(cs, c_max - pos[1] + 1)
                text = texts.get(pos, "")
                if text or pos in origins:
                    cells.append(TableCell(row=pos[0] - r_min, col=pos[1] - c_min, row_span=rs, col_span=cs, text=text, header=bool(header_rows) and pos[0] == r_min))
            out.append(_block(number, "table", table=Table(rows=r_max - r_min + 1, cols=c_max - c_min + 1, cells=cells, header_rows=header_rows)))
        return out


# ================================================================ email


class EmlParser(NativeParser):
    id = "eml"
    label = "Email message"
    kinds = ("eml",)
    libraries = ("beautifulsoup4", "lxml")
    HEADERS = (("From", "from"), ("To", "to"), ("Cc", "cc"), ("Date", "date"), ("Subject", "subject"))

    def build(self, doc: Document, src: ParseInput, options: ParseOptions, ctx: RunContext) -> str | None:
        import email
        from email import policy

        with open(src.path, "rb") as f:
            msg = email.message_from_binary_file(f, policy=policy.default)
        doc.pages = [_page()]
        lines = []
        for label, key in self.HEADERS:
            value = _flat(str(msg.get(key) or ""))
            if value:
                lines.append(f"{label}: {value}")
                doc.metadata[key] = value
        if msg.get("message-id"):
            doc.metadata["message_id"] = str(msg["message-id"]).strip()
        if doc.metadata.get("subject"):
            doc.metadata["title"] = doc.metadata["subject"]
        blocks = [_block(1, "paragraph", "\n".join(lines))] if lines else []
        blocks.extend(self._body(msg))
        attachments = [self._describe(part) for part in msg.walk() if part is not msg and not part.is_multipart() and self._is_attachment(part)]
        if attachments:
            blocks.append(_block(1, "heading", "Attachments", level=2))
            blocks.append(_block(1, "list", "\n".join(attachments), items=attachments, ordered=False))
        doc.blocks = blocks
        ctx.check()
        return None

    @staticmethod
    def _is_attachment(part: Any) -> bool:
        return part.get_content_disposition() == "attachment" or (bool(part.get_filename()) and part.get_content_maintype() != "text") or part.get_content_type() == "message/rfc822"

    @staticmethod
    def _describe(part: Any) -> str:
        name = part.get_filename() or "unnamed"
        size = len(part.get_payload(decode=True) or b"") if part.get_content_type() != "message/rfc822" else 0
        kind = part.get_content_type()
        return f"{name} ({kind}, {size:,} bytes)" if size else f"{name} ({kind})"

    @staticmethod
    def _text_of(part: Any) -> str:
        try:
            return part.get_content()
        except (LookupError, UnicodeError, ValueError):
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")

    def _body(self, msg: Any) -> list[Block]:
        plain = html = None
        for part in msg.walk():
            if part.is_multipart() or part.get_content_disposition() == "attachment":
                continue
            kind = part.get_content_type()
            if kind == "text/plain" and plain is None:
                plain = self._text_of(part)
            elif kind == "text/html" and html is None:
                html = self._text_of(part)
        html_blocks_: list[Block] = html_blocks(html)[0] if html and html.strip() else []
        html_len = sum(len(b_text(b)) for b in html_blocks_)
        if plain and plain.strip() and (not html_blocks_ or len(plain.strip()) >= 0.4 * html_len):
            return plain_blocks(plain)
        return html_blocks_ or (plain_blocks(plain) if plain else [])
