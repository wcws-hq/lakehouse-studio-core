# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OCR engines and the generic page-by-page OCR parser.

`RapidOcrEngine` and `TesseractCliEngine` implement the `OcrEngine` protocol. Docling uses the same two engines inside its own pipeline (`docling_parser`);
`OcrPagesParser` is the path for any other registered `OcrEngine` (a plugin, a cloud service) and the fallback when Docling cannot run: it renders each
page, recognises it with the chosen engine and assembles paragraphs from the lines by geometry. It finds no tables; use Docling for those.
"""
import csv
import io
import shutil
import statistics
import subprocess
import threading
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as dist_version
from importlib.util import find_spec
from typing import Any, Iterator

from app.docintel import registry
from app.docintel.document import Document, PageImage, Provenance
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import DetectedType, OcrEngine, OcrLine, ParseInput, RunContext, to_thread
from app.docintel.models import ParseOptions
from app.docintel.parse import images, layout, pdftext, rapid
from app.docintel.parse.inputs import pdfium_lock
from app.docintel.parse.offline import ModelNotInstalled
from app.subprocess_env import scrubbed

CANON = 2  # layout.reflow_ocr_rows joins OCR pieces into lines
OCR_DPI = 200  # PDF pages are drawn at this resolution for recognition
OCR_MAX_SIDE = 3000  # pixels on the long side
TESSERACT_TIMEOUT = 180
DOCLING_HANDLED = ("auto", "docling-rapidocr", "rapidocr", "tesseract")  # engine names Docling runs itself

# ISO 639-1 -> Tesseract language data names.
_TESSERACT_LANGS = {"en": "eng", "de": "deu", "fr": "fra", "es": "spa", "it": "ita", "pt": "por", "nl": "nld", "pl": "pol", "ru": "rus", "uk": "ukr", "tr": "tur", "sv": "swe",
                    "da": "dan", "no": "nor", "fi": "fin", "cs": "ces", "el": "ell", "hu": "hun", "ro": "ron", "ar": "ara", "he": "heb", "hi": "hin", "zh": "chi_sim", "ja": "jpn",
                    "ko": "kor", "vi": "vie", "id": "ind", "th": "tha", "bg": "bul", "hr": "hrv", "sk": "slk", "sl": "slv", "ca": "cat", "lt": "lit", "lv": "lav", "et": "est"}


def _package_version(name: str) -> str:
    try:
        return dist_version(name)
    except PackageNotFoundError:
        return "unknown"


# ---------------------------------------------------------------- RapidOCR


class RapidOcrEngine:
    """PP-OCR models on ONNX Runtime through the `rapidocr` package. One multilingual recogniser serves about fifty languages."""

    id = "rapidocr"
    label = "RapidOCR (PP-OCR, ONNX Runtime)"
    version = f"rapidocr-{_package_version('rapidocr')}/PP-OCRv6-small"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engines: dict[str, Any] = {}
        self._served_codes: frozenset[str] | None = None

    def available(self) -> bool:
        return find_spec("rapidocr") is not None

    def _engine(self, code: str) -> Any:
        engine = self._engines.get(code)
        if engine is None:
            try:
                engine = rapid.build(code)
            except ModelNotInstalled as e:
                raise DocIntelError("ocr_unavailable", str(e)) from e
            self._engines[code] = engine
        return engine

    def recognize(self, image: Any, languages: list[str]) -> list[OcrLine]:
        import numpy as np

        with self._lock:
            engine = self._engine(self._code(languages))
            result = engine(np.asarray(image.convert("RGB")))
        if result is None or result.boxes is None or result.txts is None:
            return []
        lines = []
        for box, text, score in zip(result.boxes, result.txts, result.scores if result.scores is not None else [None] * len(result.txts)):
            if text and str(text).strip():
                xs, ys = [float(p[0]) for p in box], [float(p[1]) for p in box]
                lines.append(OcrLine(text=str(text).strip(), box=(min(xs), min(ys), max(xs), max(ys)), confidence=None if score is None else float(score)))
        return lines

    def _code(self, languages: list[str]) -> str:
        """The first hinted language the multilingual model serves, else Chinese-and-English, which also reads Latin text."""
        served = self._served()
        return next((code for lang in languages if (code := lang.lower().split("-")[0]) in served), "ch")

    def _served(self) -> frozenset[str]:
        if self._served_codes is None:
            from rapidocr import ModelType, OCRVersion
            from rapidocr.utils.model_resolver import list_supported_langs
            from rapidocr.utils.typings import TaskType

            self._served_codes = frozenset(str(x) for x in list_supported_langs(TaskType.REC, OCRVersion.PPOCRV6, ModelType.SMALL))
        return self._served_codes


# ---------------------------------------------------------------- Tesseract


class TesseractCliEngine:
    """The `tesseract` command line program (TSV output); needs the binary and the language data of the languages asked for."""

    id = "tesseract"
    label = "Tesseract (command line)"

    def __init__(self) -> None:
        self._info: tuple[str, frozenset[str]] | None = None

    @property
    def version(self) -> str:  # type: ignore[override]
        return f"tesseract-{self._probe()[0]}"

    def available(self) -> bool:
        return shutil.which("tesseract") is not None

    def _probe(self) -> tuple[str, frozenset[str]]:
        """(version, installed language data names), asked of the program once."""
        if self._info is None:
            if not self.available():
                return "unavailable", frozenset()
            ask = lambda *args: subprocess.run(["tesseract", *args], capture_output=True, text=True, timeout=30, env=scrubbed())  # noqa: E731
            banner = ask("--version")
            first = ((banner.stdout or banner.stderr).splitlines() or [""])[0].split()
            self._info = (first[-1] if first else "unknown", frozenset(x.strip() for x in ask("--list-langs").stdout.splitlines()[1:] if x.strip()))
        return self._info

    def recognize(self, image: Any, languages: list[str]) -> list[OcrLine]:
        if not self.available():
            raise DocIntelError("ocr_unavailable", "Tesseract is not installed on this machine.")
        installed = self._probe()[1]
        wanted = [name for lang in languages if (name := _TESSERACT_LANGS.get(lang.lower().split("-")[0])) and name in installed]
        args = ["tesseract", "stdin", "stdout", "--psm", "3", *(["-l", "+".join(wanted)] if wanted else []), "tsv"]
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="PNG")
        try:
            done = subprocess.run(args, input=buf.getvalue(), capture_output=True, timeout=TESSERACT_TIMEOUT, env=scrubbed({"OMP_THREAD_LIMIT": "1"}))
        except subprocess.TimeoutExpired as e:
            raise DocIntelError("parse_timeout", f"Tesseract took longer than {TESSERACT_TIMEOUT} seconds on one page.") from e
        if done.returncode != 0:
            raise DocIntelError("parse_failed", "Tesseract could not read the page: " + (done.stderr.decode("utf-8", "replace").strip().splitlines() or ["unknown error"])[-1][:200])
        return _tsv_lines(done.stdout.decode("utf-8", "replace"))


def _tsv_lines(tsv: str) -> list[OcrLine]:
    """Words of Tesseract's TSV grouped into lines (block, paragraph and line number), with the mean word confidence."""
    groups: dict[tuple[str, str, str, str], list[dict[str, str]]] = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row.get("level") == "5" and (row.get("text") or "").strip() and float(row.get("conf") or -1) >= 0:
            groups.setdefault((row["page_num"], row["block_num"], row["par_num"], row["line_num"]), []).append(row)
    lines = []
    for words in groups.values():
        l, t = min(int(w["left"]) for w in words), min(int(w["top"]) for w in words)
        r, b = max(int(w["left"]) + int(w["width"]) for w in words), max(int(w["top"]) + int(w["height"]) for w in words)
        lines.append(OcrLine(text=" ".join(w["text"].strip() for w in words), box=(float(l), float(t), float(r), float(b)), confidence=round(statistics.mean(float(w["conf"]) for w in words) / 100, 4)))
    return lines


# ---------------------------------------------------------------- choosing an engine


def resolve_engine(options: ParseOptions) -> OcrEngine:
    """The engine named in `options.ocr_engine`; `auto` is RapidOCR, or Tesseract when RapidOCR is not installed. Raises `ocr_unavailable` when it cannot run."""
    name = options.ocr_engine
    if name in ("auto", "docling-rapidocr"):
        for candidate in ("rapidocr", "tesseract"):
            engine = registry.find("ocr", candidate)
            if engine is not None and engine.available():
                return engine
        raise DocIntelError("ocr_unavailable", "No OCR engine is installed on this machine.")
    engine = registry.find("ocr", name)
    if engine is None or not engine.available():
        raise DocIntelError("ocr_unavailable", f"The OCR engine '{name}' is not available on this machine.")
    return engine


# ---------------------------------------------------------------- the generic OCR parser


def to_rgb(frame: Any) -> Any:
    """An RGB copy of an image frame: transparency flattened onto white, 16-bit and palette modes converted."""
    from PIL import Image

    if frame.mode in ("I;16", "I;16L", "I;16B", "I"):
        frame = frame.point(lambda v: v * (1 / 256)).convert("L")
    if "A" in frame.getbands() or frame.info.get("transparency") is not None:
        rgba = frame.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return frame.convert("RGB")


def _sources(src: ParseInput, options: ParseOptions) -> Iterator[tuple[int, Any, float, float, str, int]]:
    """(page number, RGB image for recognition, page width, page height, unit, rotation) of the pages asked for."""
    if src.detected.kind == "pdf":
        with pdfium_lock:
            pdf = pdftext.open_pdf(src.path, options.password)
            total = len(pdf)
        try:
            for n in pdftext.selected_pages(options, total) or range(1, total + 1):
                with pdfium_lock:
                    page = pdf[n - 1]
                    try:
                        w, h = page.get_size()
                        scale = min(OCR_DPI / 72, OCR_MAX_SIDE / max(w, h))
                        img, rot = page.render(scale=scale).to_pil().convert("RGB"), int(page.get_rotation())
                    finally:
                        page.close()
                yield n, img, float(w), float(h), "pt", rot
        finally:
            with pdfium_lock:
                pdf.close()
        return
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        im = Image.open(src.path)
    except (UnidentifiedImageError, OSError) as e:
        raise DocIntelError("corrupt_file", "The image could not be read.") from e
    with im:
        frames = int(getattr(im, "n_frames", 1) or 1)
        for n in pdftext.selected_pages(options, frames) or range(1, frames + 1):
            im.seek(n - 1)
            frame = to_rgb(ImageOps.exif_transpose(im))  # the orientation the camera or scanner recorded is applied
            yield n, frame, float(frame.width), float(frame.height), "px", 0


class OcrPagesParser:
    id = "ocr-pages"
    label = "Page OCR (any registered OCR engine)"
    version = f"ocr-pages/canon-{CANON}"

    def accepts(self, detected: DetectedType, options: ParseOptions) -> int:
        if detected.kind not in ("pdf", "image") or options.ocr_engine in DOCLING_HANDLED:
            return 0
        return 20 if registry.find("ocr", options.ocr_engine) is not None else 0

    async def parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext) -> Document:
        engine = resolve_engine(options)
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return await to_thread(self._parse, src, options, ctx, engine, started)

    def _parse(self, src: ParseInput, options: ParseOptions, ctx: RunContext, engine: OcrEngine, started: str) -> Document:
        data: dict[int, pdftext.PageData] = {}
        warnings: list[str] = []
        for n, img, w, h, unit, rot in _sources(src, options):
            ctx.check()
            lines = engine.recognize(img, options.languages)
            ctx.check()
            stored = PageImage(**images.save_page_image(img, n, ctx.artifacts_dir)) if options.images and ctx.artifacts_dir is not None else None
            runs = [pdftext.Run(x.text, x.box[0], x.box[1], x.box[2], x.box[3], max(1.0, (x.box[3] - x.box[1]) / 1.2), False, x.confidence) for x in sorted(lines, key=lambda x: (x.box[1], x.box[0]))]
            data[n] = pdftext.PageData(img.width if unit == "px" else w, img.height if unit == "px" else h, rot, pdftext.group_paragraphs(_to_page(runs, img.width, img.height, w, h, unit)), stored, unit)  # type: ignore[arg-type]
            if not runs:
                warnings.append(f"No text was recognised on page {n}.")
        pages, blocks = pdftext.assemble(data, "ocr")
        doc = Document(filename=src.filename, mime=src.detected.mime, file_sha256=src.sha256, pages=pages, blocks=blocks, page_count=len(pages),
                       provenance=Provenance(parser=self.id, parser_version=self.version, ocr_engine=engine.id, ocr_engine_version=engine.version, options=options.key_dict(), strategy="ocr",
                                             libraries={"pillow": _package_version("pillow"), "pypdfium2": pdftext.pdfium_version()}, warnings=warnings, started_at=started))
        return layout.finish(doc, options)


def _to_page(runs: list[pdftext.Run], img_w: int, img_h: int, page_w: float, page_h: float, unit: str) -> list[pdftext.Run]:
    """Line boxes from image pixels to page units (points for a PDF drawn at `OCR_DPI`; images keep their pixels)."""
    if unit == "px":
        return runs
    kx, ky = page_w / img_w, page_h / img_h
    return [pdftext.Run(r.text, r.l * kx, r.t * ky, r.r * kx, r.b * ky, r.size * ky, r.bold, r.conf) for r in runs]


