# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A warm document-conversion process: `python -m app.docintel.parse.worker` (started and supervised by `workers.WorkerPool`).

Docling pulls in torch and large models, so it runs in its own process: a crash or a memory spike here never takes the API down, and the models are
loaded once and reused for many documents. The protocol is one JSON object per line. Requests arrive on stdin; replies leave on the file descriptor
that was stdout when the process started (libraries print to stdout, so fd 1 is pointed at stderr right away).

    -> {"id", "path", "artifacts_dir", "pages": [1, 2] | null, "kind": "pdf"|"image"|"other", "ocr": "none"|"auto"|"force",
        "ocr_engine": "rapidocr"|"tesseract", "languages": ["de"], "tables": true, "images": true, "scratch": "/folder/for/a/turned/copy/of/a/sideways/image"}
       `{"cmd": "exit"}` ends the process. `pages` is a list of 1-based pages (Docling converts the span from the first to the last and the rest is dropped).
    <- {"event": "ready", "pid", "docling"}                                    once, after the libraries are imported
    <- {"id", "ok": true, "document": {...}, "timings_ms": {...}, "rss_mb"}    the canonical document (`Document.model_validate`-ready, not rendered)
    <- {"id", "ok": false, "code", "message"}                                  a failed job; the process stays up for the next one

The conversion to the canonical model happens here, so heavy Docling objects never cross the pipe. The process ends when stdin closes, when its parent
dies, or with exit code 87 when its memory use passes `LAKEHOUSE_DOCINTEL_WORKER_MAX_RSS_MB`.
"""
import gc
import json
import math
import os
import re
import shutil
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from app.docintel.parse import images, rapid
from app.docintel.parse.offline import ModelNotInstalled, forbid_downloads

EXIT_MEMORY = 87
EXIT_IMPORT = 3
PAGE_IMAGE_SCALE = images.RENDER_SCALE
OCR_SCALE_PDF = 2.0
OCR_SCALE_IMAGE = 1.0  # an image is already at scanner resolution
MAX_CONVERTERS = 4  # each holds its own models in memory
_CORRUPT_HINT = re.compile(r"not valid|invalid|corrupt|damaged|malformed|cannot identify|could not be loaded|data format|unsupported image|truncated|failed to load", re.I)
_LABEL_TYPE = {"title": "heading", "section_header": "heading", "page_header": "header", "page_footer": "footer", "code": "code", "formula": "formula", "caption": "caption",
               "document_index": "other", "text": "paragraph", "paragraph": "paragraph", "reference": "paragraph", "footnote": "paragraph", "handwritten_text": "paragraph",
               "list_item": "list", "checkbox_selected": "paragraph", "checkbox_unselected": "paragraph"}


class JobError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


# ---------------------------------------------------------------- process plumbing


def _limit_mb() -> int:
    return int(os.environ.get("LAKEHOUSE_DOCINTEL_WORKER_MAX_RSS_MB", "4096"))


def _watch() -> None:
    """Exits when the memory limit is passed or the API process is gone. macOS ignores RLIMIT_AS, so memory is measured here."""
    import psutil

    me, parent, limit = psutil.Process(), os.getppid(), _limit_mb() * 1024 * 1024
    while True:
        time.sleep(0.5)
        if os.getppid() != parent:
            os._exit(0)
        if me.memory_info().rss > limit:
            os._exit(EXIT_MEMORY)


def _cap_address_space() -> None:
    if sys.platform.startswith("linux"):
        import resource

        # Virtual size runs well above resident size (thread stacks, mapped model files), so the ceiling is a multiple of the memory limit.
        cap = max(_limit_mb() * 3, 8192) * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))


# ---------------------------------------------------------------- converters


def _docling_langs(engine: str, languages: list[str]) -> list[str]:
    if engine == "tesseract":
        return [f"iso:{x}" for x in languages]
    return [f"iso:{x}" for x in languages[:1]] or ["latin"]  # one language per run; Latin script covers most western documents when none is hinted


def _ocr_options(engine: str, languages: list[str], full_page: bool, scale: float) -> Any:
    from docling.datamodel.pipeline_options import OcrMode, RapidOcrOptions, TesseractCliOcrOptions

    mode = OcrMode.FULL_PAGE if full_page else OcrMode.DEFAULT
    langs = _docling_langs(engine, languages)
    if engine == "tesseract":
        if not shutil.which("tesseract"):
            raise JobError("ocr_unavailable", "Tesseract is not installed on this machine.")
        return TesseractCliOcrOptions(lang=langs, mode=mode, scale=scale)
    if engine == "rapidocr":
        return RapidOcrOptions(lang=langs, mode=mode, scale=scale)
    raise JobError("ocr_unavailable", f"The OCR engine '{engine}' is not available in the document converter.")


class Converters:
    """Docling pipelines by option set, most recently used last. Loading one costs seconds, so they are kept; the oldest is dropped past `MAX_CONVERTERS`."""

    def __init__(self) -> None:
        self._items: OrderedDict[tuple, tuple[Any, list[str]]] = OrderedDict()

    def get(self, ocr: str, engine: str, languages: list[str], tables: bool, scale: float) -> tuple[Any, list[str]]:
        """The pipeline for these options and the warnings that belong to it (a language without a model falls back to the default one)."""
        key = (ocr, engine, tuple(languages), tables, scale)
        if key in self._items:
            self._items.move_to_end(key)
            return self._items[key]
        try:
            entry = (self._build(ocr, engine, languages, tables, scale), [])
        except JobError:
            raise
        except Exception as e:  # noqa: BLE001
            if ocr != "none" and languages and (_missing_model(e) or re.search(r"language", str(e), re.I)):
                conv, inner = self.get(ocr, engine, [], tables, scale)
                entry = (conv, [f"The OCR engine has no model for the language '{languages[0]}'; the default model was used.", *inner])
            elif _missing_model(e):
                raise JobError("ocr_unavailable", str(e)) from e
            else:
                raise JobError("parser_unavailable", _unavailable(e)) from e
        self._items[key] = entry
        while len(self._items) > MAX_CONVERTERS:
            self._items.popitem(last=False)
        gc.collect()
        return entry

    def shrink(self) -> None:
        while len(self._items) > 1:
            self._items.popitem(last=False)
        gc.collect()

    @staticmethod
    def _build(ocr: str, engine: str, languages: list[str], tables: bool, scale: float) -> Any:
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

        opts = PdfPipelineOptions(do_ocr=ocr != "none", do_table_structure=tables, generate_page_images=True, images_scale=PAGE_IMAGE_SCALE)
        if ocr != "none":
            opts.ocr_options = _ocr_options(engine, languages, ocr == "force", scale)
        if os.environ.get("OMP_NUM_THREADS", "").isdigit():
            opts.accelerator_options = AcceleratorOptions(num_threads=int(os.environ["OMP_NUM_THREADS"]))
        conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts), InputFormat.IMAGE: ImageFormatOption(pipeline_options=opts)})
        conv.initialize_pipeline(InputFormat.PDF)
        return conv


def _missing_model(e: BaseException | None) -> bool:
    while e is not None:
        if isinstance(e, ModelNotInstalled):
            return True
        e = e.__cause__ or e.__context__
    return False


def _unavailable(e: Exception) -> str:
    text = str(e)
    if re.search(r"offline|not found in cache|LocalEntryNotFound|artifacts|download|connection", text, re.I) or type(e).__name__ in ("LocalEntryNotFoundError", "OfflineModeIsEnabled"):
        return "The document analysis models are not installed on this machine and downloads are turned off."
    return f"The document converter could not start: {_one_line(text)}"


def _one_line(text: str) -> str:
    line = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), "")
    return re.split(r" ?\b[0-9a-f]{32,}\b", line)[0].rstrip(": ")[:300] or "unknown error"


# ---------------------------------------------------------------- geometry


class Cell:
    """A text cell of a page as Docling saw it (a line from OCR, a word or line from a text layer)."""

    __slots__ = ("l", "t", "r", "b", "text", "conf", "ocr")

    def __init__(self, l: float, t: float, r: float, b: float, text: str, conf: float | None, ocr: bool) -> None:
        self.l, self.t, self.r, self.b, self.text, self.conf, self.ocr = l, t, r, b, text, conf, ocr

    @property
    def cx(self) -> float:
        return (self.l + self.r) / 2

    @property
    def cy(self) -> float:
        return (self.t + self.b) / 2


def _top_left(bb: Any, height: float) -> tuple[float, float, float, float]:
    t = bb.to_top_left_origin(height)
    return (min(t.l, t.r), min(t.t, t.b), max(t.l, t.r), max(t.t, t.b))


def _page_cells(page: Any, height: float) -> list[Cell]:
    out: list[Cell] = []
    seen: set[tuple[str, int, int, int, int]] = set()  # overlapping clusters can hold the same cell; a line must not be counted twice
    layout = getattr(getattr(page, "predictions", None), "layout", None)
    for cluster in getattr(layout, "clusters", None) or []:
        for c in cluster.cells:
            if not (c.text or "").strip():
                continue
            l, t, r, b = _top_left(c.rect.to_bounding_box(), height)
            sig = (c.text, round(l), round(t), round(r), round(b))
            if sig not in seen:
                seen.add(sig)
                out.append(Cell(l, t, r, b, c.text, c.confidence if c.from_ocr else None, bool(c.from_ocr)))
    return out


def _inside(c: Cell, box: tuple[float, float, float, float], slack: float = 1.0) -> bool:
    return box[0] - slack <= c.cx <= box[2] + slack and box[1] - slack <= c.cy <= box[3] + slack


def _mean(values: list[float | None]) -> float | None:
    good = [v for v in values if v is not None and math.isfinite(v)]
    return round(sum(good) / len(good), 4) if good else None


def _lines(cells: list[Cell], w: float, h: float) -> list[dict[str, Any]]:
    """Cells grouped into visual lines: cells whose vertical centres are close share a line, left to right."""
    rows: list[list[Cell]] = []
    for c in sorted(cells, key=lambda x: (x.cy, x.l)):
        row = rows[-1] if rows else None
        if row and abs(c.cy - sum(x.cy for x in row) / len(row)) <= 0.5 * max(c.b - c.t, max(x.b - x.t for x in row)):
            row.append(c)
        else:
            rows.append([c])
    out = []
    for row in rows:
        row.sort(key=lambda x: x.l)
        text = " ".join(x.text.strip() for x in row).strip()
        if text:
            confs = [x.conf for x in row if x.conf is not None]
            out.append({"text": text, "bbox": _bbox(min(x.l for x in row), min(x.t for x in row), max(x.r for x in row), max(x.b for x in row), w, h), "confidence": _mean(confs)})
    return out


def _bbox(l: float, t: float, r: float, b: float, w: float, h: float) -> dict[str, float]:
    clamp = lambda v: 0.0 if v < 0 else 1.0 if v > 1 else round(v, 5)  # noqa: E731
    return {"x0": clamp(l / w), "y0": clamp(t / h), "x1": clamp(r / w), "y1": clamp(b / h)}


# ---------------------------------------------------------------- conversion to the canonical model


class _Draft:
    """A block before cells are attached: its box in page coordinates (top-left origin) and its dict form."""

    def __init__(self, page: int, type_: str, box: tuple[float, float, float, float] | None, **fields: Any) -> None:
        self.page, self.box = page, box
        self.data: dict[str, Any] = {"type": type_, "page": page, **fields}
        self.cells: list[Cell] = []


def _convert(conv_res: Any, job: dict[str, Any], out_dir: Path | None, rotations: dict[int, int]) -> dict[str, Any]:
    from docling_core.types.doc import ListItem, PictureItem, SectionHeaderItem, TableItem, TextItem

    doc = conv_res.document
    wanted = set(job["pages"]) if job.get("pages") else None
    paged = bool(doc.pages)
    page_sizes = {n: (float(p.size.width), float(p.size.height)) for n, p in doc.pages.items() if wanted is None or n in wanted} if paged else {1: (1.0, 1.0)}
    pages_by_no = {p.page_no: p for p in conv_res.pages}
    captions = {r.cref for it, _ in doc.iterate_items() if isinstance(it, (TableItem, PictureItem)) for r in it.captions}
    drafts: list[_Draft] = []
    open_list: tuple[str, _Draft] | None = None

    def place(item: Any) -> tuple[int, tuple[float, float, float, float] | None] | None:
        provs = getattr(item, "prov", None) or []
        if not paged or not provs:
            return (1, None) if not paged else None
        n = provs[0].page_no
        if n not in page_sizes:
            return None
        boxes = [_top_left(p.bbox, page_sizes[n][1]) for p in provs if p.page_no == n]
        return n, (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))

    for item, _level in doc.iterate_items():
        if item.self_ref in captions:
            continue
        where = place(item)
        if where is None:
            continue
        page, box = where
        if isinstance(item, ListItem):
            parent = item.parent.resolve(doc) if item.parent else None
            ref = parent.self_ref if parent is not None else item.self_ref
            text = (item.text or "").strip()
            if open_list and open_list[0] == ref and open_list[1].page == page:
                d = open_list[1]
                d.data["items"].append(text)
                if box and d.box:
                    d.box = (min(d.box[0], box[0]), min(d.box[1], box[1]), max(d.box[2], box[2]), max(d.box[3], box[3]))
            else:
                d = _Draft(page, "list", box, items=[text], ordered="ordered" in str(getattr(getattr(parent, "label", None), "value", "")))
                drafts.append(d)
                open_list = (ref, d)
            continue
        open_list = None
        if isinstance(item, TableItem):
            drafts.append(_table_draft(item, doc, page, box, page_sizes[page][1], page_sizes[page][0]))
        elif isinstance(item, PictureItem):
            cap = item.caption_text(doc).strip() or None
            drafts.append(_Draft(page, "figure", box, figure={"caption": cap}))
        elif isinstance(item, TextItem):
            label = item.label.value
            text = (item.text or getattr(item, "orig", "") or "").strip()
            if not text:
                continue
            for k, (pg, pbox, ptext) in enumerate(_page_parts(item, page, box, text, page_sizes)):
                if k == 0 and label == "checkbox_selected":
                    ptext = "[x] " + ptext
                elif k == 0 and label == "checkbox_unselected":
                    ptext = "[ ] " + ptext
                fields: dict[str, Any] = {"text": ptext}
                if isinstance(item, SectionHeaderItem):
                    fields["level"] = min(6, item.level + 1)
                elif label == "title":
                    fields["level"] = 1
                drafts.append(_Draft(pg, _LABEL_TYPE.get(label, "paragraph"), pbox, **fields))

    pages_out = []
    for n in sorted(page_sizes):
        w, h = page_sizes[n]
        cells = _page_cells(pages_by_no[n], h) if n in pages_by_no else []
        _attach_cells([d for d in drafts if d.page == n], cells, (w, h), has_cells=bool(cells))
        ocr_n = sum(1 for c in cells if c.ocr)
        source = "mixed" if 0 < ocr_n < len(cells) else "ocr" if ocr_n else "text_layer" if cells else "native" if not paged else "none"
        image = _save_page_image(doc.pages[n], n, out_dir) if paged and out_dir and job.get("images", True) else None
        pages_out.append({"number": n, "width": w, "height": h, "unit": "none" if not paged else "px" if job.get("kind") == "image" else "pt", "rotation": rotations.get(n, 0),
                          "text_source": source, "image": image})

    blocks: list[dict[str, Any]] = []
    counters: dict[int, int] = {}
    for d in drafts:
        w, h = page_sizes[d.page]
        counters[d.page] = counters.get(d.page, 0) + 1
        data = {**d.data, "id": f"p{d.page}-b{counters[d.page]}", "order": len(blocks), "bbox": _bbox(*d.box, w, h) if d.box else None}
        if d.data["type"] == "figure" and out_dir and d.box and paged and job.get("images", True):
            ref = _crop_figure(doc.pages.get(d.page), d, out_dir, counters[d.page], (w, h))
            if ref:
                data["figure"] = {**data["figure"], "image_ref": ref}
        blocks.append(data)
    return {"pages": pages_out, "blocks": blocks, "page_count": len(pages_out), "metadata": {}}


def _page_parts(item: Any, page: int, box: tuple[float, float, float, float] | None, text: str, page_sizes: dict[int, tuple[float, float]]) -> list[tuple[int, tuple[float, float, float, float] | None, str]]:
    """`(page, box, text)` per page a Docling text item covers. A paragraph that runs over a page break is one item with a provenance entry per page, each with the span of the
    text it holds, so the text is cut at those spans and every part is placed on its own page; an item on one page, or with spans that do not fit its text, stays whole."""
    raw = item.text or ""
    by_page: dict[int, list[Any]] = {}
    for p in getattr(item, "prov", None) or []:
        by_page.setdefault(p.page_no, []).append(p)
    if len(by_page) < 2 or any(not 0 <= p.charspan[0] < p.charspan[1] <= len(raw) for ps in by_page.values() for p in ps):
        return [(page, box, text)]
    parts = []
    for n, ps in by_page.items():
        piece = raw[min(p.charspan[0] for p in ps):max(p.charspan[1] for p in ps)].strip()
        if n in page_sizes and piece:
            boxes = [_top_left(p.bbox, page_sizes[n][1]) for p in ps]
            parts.append((n, (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)), piece))
    return parts or [(page, box, text)]


def _table_draft(item: Any, doc: Any, page: int, box: tuple[float, float, float, float] | None, h: float, w: float) -> _Draft:
    data = item.data
    cells: list[dict[str, Any]] = []
    header_rows: set[int] = set()
    body_rows: set[int] = set()
    for c in data.table_cells:
        row, col = c.start_row_offset_idx, c.start_col_offset_idx
        (header_rows if c.column_header else body_rows).add(row)
        cb = _top_left(c.bbox, h) if c.bbox is not None else None
        cells.append({"row": row, "col": col, "row_span": max(1, c.end_row_offset_idx - row), "col_span": max(1, c.end_col_offset_idx - col), "text": (c.text or "").strip(),
                      "header": bool(c.column_header), "bbox": _bbox(*cb, w, h) if cb else None, "_box": cb})
    lead = 0
    while lead in header_rows and lead not in body_rows:
        lead += 1
    return _Draft(page, "table", box, table={"rows": data.num_rows, "cols": data.num_cols, "cells": cells, "header_rows": lead, "caption": item.caption_text(doc).strip() or None})


def _attach_cells(drafts: list[_Draft], cells: list[Cell], size: tuple[float, float], has_cells: bool) -> None:
    """Gives each page cell to the smallest block that contains its centre, then sets lines, source and confidence of the blocks and of the table cells."""
    holders = [d for d in drafts if d.box and d.data["type"] != "figure"]
    for c in cells:
        best = None
        for d in holders:
            if _inside(c, d.box) and (best is None or _area(d.box) < _area(best.box)):  # type: ignore[arg-type]
                best = d
        if best is not None:
            best.cells.append(c)
    for d in drafts:
        table = d.data.get("table")
        if table:
            for tc in table["cells"]:
                cb = tc.pop("_box")
                tc["confidence"] = _mean([c.conf for c in d.cells if c.ocr and c.conf is not None and cb and _inside(c, cb)])
        if not d.cells:
            d.data["source"] = "layout_model" if has_cells else "native"
            continue
        ocr = [c for c in d.cells if c.ocr]
        d.data["source"] = "ocr" if len(ocr) * 2 >= len(d.cells) else "text_layer"
        d.data["confidence"] = _mean([c.conf for c in ocr if c.conf is not None])
        if not table:
            d.data["lines"] = _lines(d.cells, *size)


def _area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


# ---------------------------------------------------------------- page images


def _save_page_image(page: Any, n: int, out_dir: Path) -> dict[str, Any] | None:
    ref = getattr(page, "image", None)
    pil = ref.pil_image if ref is not None else None
    return images.save_page_image(pil, n, out_dir) if pil is not None else None


def _crop_figure(page: Any, d: _Draft, out_dir: Path, index: int, size: tuple[float, float]) -> str | None:
    ref = getattr(page, "image", None)
    pil = ref.pil_image if ref is not None else None
    if pil is None or d.box is None:
        return None
    sx, sy = pil.width / size[0], pil.height / size[1]
    crop = pil.convert("RGB").crop((int(d.box[0] * sx), int(d.box[1] * sy), int(d.box[2] * sx) + 1, int(d.box[3] * sy) + 1))
    if crop.width < 8 or crop.height < 8:
        return None
    name = f"f{d.page}-{index}.png"
    crop.save(out_dir / name, format="PNG")
    return name


# ---------------------------------------------------------------- jobs


def _rotations(path: Path) -> dict[int, int]:
    """Page rotations of a PDF (Docling reports pages as drawn, so the rotation is recorded for the record only)."""
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(str(path))
        try:
            return {i + 1: int(pdf[i].get_rotation()) for i in range(len(pdf))}
        finally:
            pdf.close()
    except Exception:  # noqa: BLE001 - informational only
        return {}


def _failure(e: BaseException) -> JobError:
    if isinstance(e, JobError):
        return e
    if isinstance(e, MemoryError):
        return JobError("parse_memory", "The document needs more memory than a converter process may use.")
    text = str(e)
    reason = _one_line(text)
    if _CORRUPT_HINT.search(text):
        return JobError("corrupt_file", f"The file looks damaged and could not be read ({reason}).")
    return JobError("parse_failed", f"The file could not be converted ({reason}).")


def run_job(job: dict[str, Any], converters: Converters) -> dict[str, Any]:
    path = Path(job["path"])
    out_dir = Path(job["artifacts_dir"]) if job.get("artifacts_dir") else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    ocr, engine, kind = job.get("ocr", "auto"), job.get("ocr_engine", "rapidocr"), job.get("kind", "pdf")
    t0 = time.perf_counter()
    conv, warnings = converters.get(ocr, engine, list(job.get("languages") or []), bool(job.get("tables", True)), OCR_SCALE_IMAGE if kind == "image" else OCR_SCALE_PDF)
    if kind == "image" and job.get("scratch"):
        try:
            path, turned = rapid.upright_copy(path, Path(job["scratch"]))
        except Exception as e:  # noqa: BLE001 - the check is a courtesy: without it Docling reads the image as it is
            turned = [f"The orientation of the page could not be checked ({_one_line(str(e))})"]
        warnings = [*warnings, *turned]
    t1 = time.perf_counter()
    kwargs: dict[str, Any] = {"page_range": (min(job["pages"]), max(job["pages"]))} if job.get("pages") else {}
    try:
        result = conv.convert(path, raises_on_error=True, **kwargs)
    except Exception as e:  # noqa: BLE001
        raise _failure(e) from e
    t2 = time.perf_counter()
    try:
        document = _convert(result, job, out_dir, _rotations(path) if kind == "pdf" else {})
    finally:
        del result
        gc.collect()
    document["provenance"] = {"parser": "docling", "parser_version": "", "warnings": warnings}
    return {"document": document, "timings_ms": {"load": round((t1 - t0) * 1000), "convert": round((t2 - t1) * 1000), "map": round((time.perf_counter() - t2) * 1000)}}


def main() -> None:
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    lock = threading.Lock()

    def send(message: dict[str, Any]) -> None:
        line = json.dumps(message, ensure_ascii=False, allow_nan=False)
        with lock:
            proto.write(line + "\n")
            proto.flush()

    _cap_address_space()
    try:
        import docling

        version = getattr(docling, "__version__", None)
        if version is None:
            from importlib.metadata import version as dist_version

            version = dist_version("docling")
        from docling.document_converter import DocumentConverter  # noqa: F401 - import cost is paid before the first job
    except Exception as e:  # noqa: BLE001
        print(f"docling could not be imported: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        os._exit(EXIT_IMPORT)
    forbid_downloads()
    threading.Thread(target=_watch, name="watchdog", daemon=True).start()
    send({"event": "ready", "pid": os.getpid(), "docling": version})
    converters = Converters()
    import psutil

    me = psutil.Process()
    for line in sys.stdin:
        if not line.strip():
            continue
        job = json.loads(line)
        if job.get("cmd") == "exit":
            break
        try:
            reply = {"id": job["id"], "ok": True, **run_job(job, converters)}
        except BaseException as e:  # noqa: BLE001 - a failed job must not end the process
            err = _failure(e)
            reply = {"id": job.get("id"), "ok": False, "code": err.code, "message": err.message}
        rss = me.memory_info().rss
        if rss > 0.7 * _limit_mb() * 1048576:
            converters.shrink()  # keep headroom below the hard limit: drop the pipelines used least recently
        reply["rss_mb"] = round(me.memory_info().rss / 1048576)
        send(reply)


if __name__ == "__main__":
    main()
