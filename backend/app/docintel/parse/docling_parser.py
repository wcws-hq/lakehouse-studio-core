# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Layout analysis, table structure and OCR with Docling, run in a warm worker process (`workers.WorkerPool`, `worker.py`).

This class turns `ParseOptions` into a worker job, prepares the input (a decrypted copy of a password-protected PDF, an upright copy of an image whose
orientation or format Docling should not have to guess) and wraps the worker's answer into the canonical `Document`. The worker does the conversion to the
canonical model itself, so no Docling object ever reaches this process.
"""
import contextlib
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

from app.docintel import blobs, config
from app.docintel.document import Document, Provenance
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import DetectedType, ParseInput, RunContext, to_thread
from app.docintel.models import ParseOptions
from app.docintel.parse import invisible, layout, ocr, pdftext, workers
from app.docintel.parse.inputs import pdfium_lock

CANON = 4  # bump when the mapping to the canonical model changes (worker.py `_convert`, layout.finish) or what the worker reads (`invisible.remove_hidden`, `rapid.upright_copy`)
_OFFICE_FALLBACK = ("docx", "pptx", "html")
LOST_MIN = 200  # a page with fewer text-layer characters than this is not checked for lost text
LOST_SHARE = 0.2  # layout analysis that keeps less than this share of a page's text layer has lost the page


def _installed(name: str) -> str | None:
    try:
        return dist_version(name)
    except PackageNotFoundError:
        return None


def docling_version() -> str:
    return _installed("docling") or "unknown"


def ocr_mode(kind: str, options: ParseOptions, char_counts: list[int] | None) -> str:
    """How the worker should use OCR: `none`, `auto` (Docling recognises text in bitmap regions, so a page that already has text is left alone) or `force`.
    `char_counts` is the text-layer size per page (see `pdftext.text_layer_stats`), needed for PDFs with strategy `auto`."""
    if kind == "image":
        return "force" if options.strategy == "ocr" else "auto"
    if kind != "pdf" or options.strategy in ("fast", "layout"):
        return "none"
    if options.strategy == "ocr":
        return "force"
    pages = pdftext.selected_pages(options, len(char_counts) if char_counts is not None else None)
    counts = [c for i, c in enumerate(char_counts or [], 1) if pages is None or i in pages]
    return "auto" if any(c < pdftext.MIN_TEXT_CHARS for c in counts) else "none"


def _visible_copy(path: Path, password: str | None, encrypted: bool, folder: Path) -> tuple[Path, list[str]]:
    """(the PDF for the worker, warnings): the file itself when it has no password protection and no hidden text, else a copy in the scratch folder without the protection (the
    worker never sees the password) and without the text a reader cannot see (`invisible.remove_hidden`)."""
    import pypdfium2.raw as raw

    with pdfium_lock:
        pdf = pdftext.open_pdf(path, password)
        try:
            warnings = invisible.remove_hidden(pdf)
            if not (password or encrypted or warnings):
                return path, []
            out = folder / "visible.pdf"
            pdf.save(str(out), flags=raw.FPDF_REMOVE_SECURITY)
        finally:
            pdf.close()
    return out, warnings


def _pages(numbers: list[int]) -> str:
    return f"page {numbers[0]}" if len(numbers) == 1 else f"pages {', '.join(map(str, numbers[:10]))}" + (" and more" if len(numbers) > 10 else "")


def _lost_pages(doc: Document, counts: list[int]) -> list[int]:
    """The pages whose text layer is large but of which layout analysis kept less than `LOST_SHARE`: Docling drops the text of a page it takes for a picture, which happens
    to pages set very small or very large."""
    return [p.number for p in doc.pages if p.number <= len(counts) and counts[p.number - 1] >= LOST_MIN
            and len("".join(doc.page_text(p.number).split())) < LOST_SHARE * counts[p.number - 1]]


def _upright_image(path: Path, folder: Path) -> Path:
    """The file itself when it is a plain single-frame image in a common colour mode; otherwise a PNG (or multi-frame TIFF) with the orientation applied and the
    colour mode flattened to RGB or grey."""
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        frames = int(getattr(im, "n_frames", 1) or 1)
        oriented = (im.getexif().get(0x0112) or 1) == 1
        if frames == 1 and oriented and im.format in ("PNG", "JPEG", "TIFF", "WEBP", "BMP") and im.mode in ("RGB", "L"):
            return path
        pages = []
        for n in range(frames):
            im.seek(n)
            pages.append(ocr.to_rgb(ImageOps.exif_transpose(im)))
    if len(pages) == 1:
        out = folder / "image.png"
        pages[0].save(out, format="PNG")
    else:
        out = folder / "image.tiff"
        pages[0].save(out, format="TIFF", save_all=True, append_images=pages[1:], compression="tiff_lzw")
    return out


class DoclingParser:
    id = "docling"
    label = "Docling (layout, tables, OCR)"
    version = f"docling-{docling_version()}/canon-{CANON}"

    def accepts(self, detected: DetectedType, options: ParseOptions) -> int:
        if detected.kind in _OFFICE_FALLBACK:
            return 5
        if detected.kind in ("pdf", "image") and options.ocr_engine in ocr.DOCLING_HANDLED:
            return 40
        return 0

    async def parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext) -> Document:
        kind = src.detected.kind
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with contextlib.ExitStack() as stack:
            path, counts, hidden, scratch = src.path, None, [], None
            if kind == "pdf":
                path, hidden = await to_thread(_visible_copy, src.path, options.password, src.detected.encrypted, stack.enter_context(blobs.scratch()))
                if options.strategy in ("auto", "layout"):
                    counts = await to_thread(pdftext.text_layer_stats, path, None)
            elif kind == "image":
                scratch = stack.enter_context(blobs.scratch())
                path = await to_thread(_upright_image, src.path, scratch)
            mode = ocr_mode(kind, options, counts)
            engine = ocr.resolve_engine(options) if mode != "none" else None
            ctx.check()
            job: dict[str, Any] = {"path": str(path), "artifacts_dir": str(ctx.artifacts_dir) if options.images and ctx.artifacts_dir is not None else None,
                                   "pages": pdftext.selected_pages(options), "ocr": mode, "ocr_engine": "tesseract" if engine is not None and engine.id == "tesseract" else "rapidocr",
                                   "languages": options.languages, "tables": options.tables, "images": options.images, "kind": kind if kind in ("pdf", "image") else "other",
                                   "scratch": str(scratch) if scratch is not None else None}
            reply = await workers.pool().run(job, timeout=config.limits(ctx.project_settings).parse_timeout_seconds, cancel=ctx.cancel)
            metadata = await to_thread(pdftext.pdf_metadata, path, None) if kind == "pdf" else {}
            libraries = {k: v for k in ("docling", "docling-core", "docling-ibm-models", "docling-parse") if (v := _installed(k))}
            if engine is not None:
                libraries.update({k: v for k in ("rapidocr", "onnxruntime") if (v := _installed(k))})
            data = reply["document"]
            provenance = Provenance(parser=self.id, parser_version=self.version, ocr_engine=engine.id if engine else None, ocr_engine_version=engine.version if engine else None,
                                    options=options.key_dict(), strategy="ocr" if mode != "none" else "layout", libraries=libraries,
                                    timings_ms={f"docling_{k}": v for k, v in reply.get("timings_ms", {}).items()}, warnings=[*hidden, *data.get("provenance", {}).get("warnings", [])],
                                    started_at=started, worker_pid=reply.get("pid"))
            doc = Document.model_validate({**data, "filename": src.filename, "mime": src.detected.mime, "file_sha256": src.sha256, "metadata": metadata,
                                           "provenance": provenance.model_dump()})
            lost = _lost_pages(doc, counts) if counts is not None else []
            if lost:  # the page was too dense for layout analysis: read its text layer, without tables or layout, rather than lose its text
                restored = await to_thread(pdftext.read_pages, path, options, ctx, lost)
                doc.blocks = [b for b in doc.blocks if b.page not in lost] + restored
                for page in doc.pages:
                    if page.number in lost:
                        page.text_source = "text_layer"
                doc.provenance.warnings.append(f"Layout analysis lost most of the text on {_pages(lost)}; the text layer was read instead, without tables or layout")
        return layout.finish(doc, options, language_hint=options.languages[0] if options.languages else None)

