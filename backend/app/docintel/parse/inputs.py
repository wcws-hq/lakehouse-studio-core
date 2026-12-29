# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a document is, whether it is safe to open, and where it comes from.

* `detect` tells the kind of a file from its content first (magic bytes, the zip layout of Office files, text heuristics) and from its name only
  when the content is not decisive. A name that lies does not matter: a PDF called `report.txt` is a PDF.
* `validate` rejects what must never reach a parser: encrypted or unreadable PDFs, zip bombs, decompression-bomb images, too many pages.
* `load_source` turns a `DocumentSource` (catalog volume, URL, base64 bytes, workspace file, server path) into a file, refusing anything outside
  a volume and anything the SSRF guard refuses.
"""
import asyncio
import base64
import binascii
import csv
import mimetypes
import re
import threading
import warnings
import zipfile
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from app.docintel.config import Limits
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import DetectedType, DocKind, to_thread
from app.docintel.models import DocumentSource

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

SUPPORTED: list[dict[str, Any]] = [
    {"kind": "pdf", "label": "PDF", "extensions": ["pdf"], "mime": "application/pdf"},
    {"kind": "docx", "label": "Word document", "extensions": ["docx"], "mime": _DOCX},
    {"kind": "pptx", "label": "PowerPoint presentation", "extensions": ["pptx"], "mime": _PPTX},
    {"kind": "xlsx", "label": "Excel workbook", "extensions": ["xlsx"], "mime": _XLSX},
    {"kind": "html", "label": "HTML page", "extensions": ["html", "htm", "xhtml"], "mime": "text/html"},
    {"kind": "markdown", "label": "Markdown", "extensions": ["md", "markdown"], "mime": "text/markdown"},
    {"kind": "text", "label": "Plain text", "extensions": ["txt", "text", "log", "json"], "mime": "text/plain"},
    {"kind": "csv", "label": "CSV or TSV table", "extensions": ["csv", "tsv"], "mime": "text/csv"},
    {"kind": "image", "label": "Image or scan", "extensions": ["png", "jpg", "jpeg", "tif", "tiff", "webp", "bmp", "gif"], "mime": "image/png",
     "mimes": ["image/png", "image/jpeg", "image/tiff", "image/webp", "image/bmp", "image/gif"]},
    {"kind": "eml", "label": "Email message", "extensions": ["eml"], "mime": "message/rfc822"},
]

_MIME_BY_EXT: dict[str, str] = {
    "pdf": "application/pdf", "docx": _DOCX, "pptx": _PPTX, "xlsx": _XLSX, "html": "text/html", "htm": "text/html", "xhtml": "application/xhtml+xml",
    "md": "text/markdown", "markdown": "text/markdown", "txt": "text/plain", "text": "text/plain", "log": "text/plain", "json": "application/json",
    "csv": "text/csv", "tsv": "text/tab-separated-values", "eml": "message/rfc822", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "tif": "image/tiff", "tiff": "image/tiff", "webp": "image/webp", "bmp": "image/bmp", "gif": "image/gif",
}
_KIND_BY_EXT: dict[str, DocKind] = {ext: s["kind"] for s in SUPPORTED for ext in s["extensions"]}
_IMAGE_BY_FILETYPE = {"png": "png", "jpg": "jpg", "tif": "tiff", "webp": "webp", "bmp": "bmp", "gif": "gif"}
_IMAGE_FAMILY = {"jpg": {"jpg", "jpeg"}, "tiff": {"tif", "tiff"}}  # a file name extension that means the same format keeps its spelling
_OFFICE_MAIN = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml", "xlsx": "xl/workbook.xml"}
_FILETYPE_UNSUPPORTED = {"doc": "Word 97-2003 (.doc)", "xls": "Excel 97-2003 (.xls)", "ppt": "PowerPoint 97-2003 (.ppt)", "zip": "ZIP archive"}

HEAD_BYTES = 16384
_ZIP_SIZE_FLOOR = 1024 * 1024  # expansion ratios only matter once the content is large enough to hurt
_ARCHIVE_SUFFIXES = (".zip", ".jar", ".war", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".cab", ".apk", ".odt", ".ods", ".odp")
_OFFICE_SUFFIXES = (".docx", ".xlsx", ".pptx")  # allowed only as unread embedded objects (a chart's workbook) under an `embeddings/` folder
_MAX_XML_MEMBER = 8 * 1024 * 1024

pdfium_lock = threading.Lock()  # PDFium is not thread-safe: every PDFium call in the package takes this one lock


def supported_text() -> str:
    return ", ".join(f"{s['label']} ({', '.join('.' + e for e in s['extensions'])})" for s in SUPPORTED)


def _unsupported(filename: str, what: str | None = None) -> DocIntelError:
    head = f"{what} is not a supported format." if what else f"{filename or 'This file'} is not a supported document type."
    return DocIntelError("unsupported_type", f"{head} Supported formats: {supported_text()}.", details={"filename": filename, "supported": [s["kind"] for s in SUPPORTED]})


def _ext(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


# ---------------------------------------------------------------- detection


def _read_head(path: Path) -> bytes:
    with open(path, "rb") as f:
        return f.read(HEAD_BYTES)


def _text_from(head: bytes) -> str | None:
    """The head decoded as text, or None when it is binary: NUL bytes (outside UTF-16/32) and a high share of control characters mean binary."""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if head.startswith(bom):
            return head[: len(head) - len(head) % (4 if "32" in enc else 2)].decode(enc, errors="replace")
    if b"\x00" in head:
        return None
    controls = sum(1 for b in head if b < 32 and b not in (9, 10, 12, 13, 27))
    if head and controls / len(head) > 0.05:
        return None
    return head.decode("utf-8", errors="replace")


def looks_binary(path: Path) -> bool:
    return _text_from(_read_head(path)) is None


_HTML_TAG = re.compile(r"<(?:!doctype\s+html|html|head|body|div|p|table|h[1-6]|ul|ol|li|span|a|br|img|section|article|main|title|meta)\b", re.I)
_MD_TABLE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_MD_LINK = re.compile(r"\[[^\]\n]+\]\([^)\n]+\)")
_HEADER_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):[ \t]")
_MAIL_HEADERS = {"from", "to", "cc", "subject", "date", "message-id", "mime-version", "received", "return-path", "content-type", "reply-to"}


def _is_html(text: str) -> bool:
    s = text.lstrip().lower()
    if s.startswith(("<!doctype html", "<html")) or "<html" in s[:2000]:
        return True
    return s.startswith("<") and bool(_HTML_TAG.search(s[:4000]))


def _is_eml(text: str) -> bool:
    lines = text.lstrip("\ufeff").splitlines()
    if lines and lines[0].startswith("From ") and ":" not in lines[0].split(" ", 2)[1]:  # an mbox separator line
        lines = lines[1:]
    names: list[str] = []
    for ln in lines:
        if not ln.strip():
            break
        m = _HEADER_LINE.match(ln)
        if m:
            names.append(m.group(1).lower())
        elif not ln[:1].isspace():
            return False
    return len(names) >= 2 and len(set(names) & _MAIL_HEADERS) >= 2 and bool(set(names) & {"from", "to", "subject", "date", "message-id"})


def _markdown_score(text: str) -> int:
    score = 0
    in_fence = False
    for ln in text.splitlines()[:300]:
        s = ln.strip()
        if s.startswith("```") or s.startswith("~~~"):
            score += 2 if not in_fence else 0
            in_fence = not in_fence
        elif in_fence:
            continue
        elif re.match(r"^#{1,6}\s+\S", s):
            score += 2
        elif _MD_TABLE.match(ln):
            score += 2
        elif re.match(r"^([-*+]|\d{1,3}[.)])\s+\S", s) or s.startswith("> "):
            score += 1
        elif _MD_LINK.search(s):
            score += 1
    return score


def _looks_csv(text: str, truncated: bool) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if truncated and len(lines) > 1:
        lines = lines[:-1]  # the last line of a cut-off head is partial
    lines = lines[:30]
    if len(lines) < 2 or lines[0].lstrip().startswith(("{", "[", "<")):
        return False
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines), delimiters=",;\t|")
    except csv.Error:
        return False
    widths = [len(r) for r in csv.reader(lines, dialect)]
    modal = max(set(widths), key=widths.count)
    return modal >= 2 and widths.count(modal) / len(widths) >= 0.8


def _text_type(text: str, truncated: bool, claimed: str) -> tuple[DocKind, str, str]:
    """(kind, ext, by) of a text file. Content decides; the claimed extension only breaks ties for formats whose content carries no marker."""
    if _is_eml(text):  # before HTML: a mail whose body is HTML still starts with headers
        return "eml", "eml", "content"
    if _is_html(text):
        return "html", claimed if claimed in ("html", "htm", "xhtml") else "html", "content"
    score = _markdown_score(text)
    if score >= (3 if claimed in ("md", "markdown") else 4):
        return "markdown", claimed if claimed in ("md", "markdown") else "md", "content"
    if _looks_csv(text, truncated):
        return "csv", claimed if claimed in ("csv", "tsv") else "csv", "content"
    if claimed in ("md", "markdown"):
        return "markdown", claimed, "extension"
    if claimed in ("csv", "tsv"):
        return "csv", claimed, "extension"
    if claimed == "json":
        return "text", "json", "extension"
    return "text", claimed if claimed in ("txt", "text", "log") else "txt", "content"


def _office_kind(path: Path) -> DocKind | None:
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except (zipfile.BadZipFile, OSError):
        return None
    for kind, main in _OFFICE_MAIN.items():
        if main in names:
            return kind  # type: ignore[return-value]
    return None


def _pdf_needs_password(path: Path) -> bool:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    with pdfium_lock:
        try:
            pdfium.PdfDocument(str(path)).close()
        except pdfium.PdfiumError as e:
            return e.err_code == raw.FPDF_ERR_PASSWORD
    return False


def _typed(kind: DocKind, ext: str, by: str = "content", encrypted: bool = False) -> DetectedType:
    return DetectedType(kind=kind, mime=_MIME_BY_EXT.get(ext) or "application/octet-stream", ext=ext, by=by, encrypted=encrypted)  # type: ignore[arg-type]


def detect(path: Path, filename: str) -> DetectedType:
    """The kind of the file at `path`. Raises `unsupported_type` (with the supported formats) when it is none of them."""
    import filetype

    claimed = _ext(filename)
    size = path.stat().st_size
    head = _read_head(path)
    if not head:  # an empty file has no content to judge; validate() reports it
        if claimed in _KIND_BY_EXT:
            return _typed(_KIND_BY_EXT[claimed], claimed, "extension")
        raise _unsupported(filename)
    if b"%PDF-" in head[:1024]:
        return _typed("pdf", "pdf", "content", encrypted=_pdf_needs_password(path))
    guess = filetype.guess(head)
    ft = guess.extension if guess else None
    if ft in _IMAGE_BY_FILETYPE:
        ext = _IMAGE_BY_FILETYPE[ft]
        return _typed("image", claimed if claimed in _IMAGE_FAMILY.get(ext, ()) else ext)
    if ft in ("zip", "docx", "xlsx", "pptx"):
        kind = _office_kind(path)
        if kind:
            return _typed(kind, kind)
        if claimed in _OFFICE_MAIN:
            return _typed(_KIND_BY_EXT[claimed], claimed, "extension")  # a damaged container: validate() says so
        raise _unsupported(filename, _FILETYPE_UNSUPPORTED["zip"])
    if ft in _FILETYPE_UNSUPPORTED:
        raise _unsupported(filename, _FILETYPE_UNSUPPORTED[ft])
    text = _text_from(head)
    if text is not None:
        kind, ext, by = _text_type(text, size > len(head), claimed)
        return _typed(kind, ext, by)
    if guess is not None:
        raise _unsupported(filename, f"A .{guess.extension} file")
    if claimed in _OFFICE_MAIN or claimed == "pdf" or _KIND_BY_EXT.get(claimed) == "image":
        return _typed(_KIND_BY_EXT[claimed], claimed, "extension")  # unrecognised bytes under a document extension: validate() reports the damage
    raise _unsupported(filename)


# ---------------------------------------------------------------- validation


def _corrupt(what: str, **details: Any) -> DocIntelError:
    return DocIntelError("corrupt_file", f"{what} The file may be damaged or incomplete; try exporting or saving it again.", details=details)


def _bomb(what: str, **details: Any) -> DocIntelError:
    return DocIntelError("decompression_bomb", f"{what} The file is refused because opening it could exhaust the server's memory.", details=details)


def _too_many(pages: int, limits: Limits, unit: str = "pages") -> DocIntelError:
    return DocIntelError("too_many_pages", f"The document has {pages} {unit}; the limit is {limits.max_pages}. Split the file or ask an administrator to raise the limit.",
                         details={"pages": pages, "limit": limits.max_pages})


def _validate_pdf(path: Path, limits: Limits, password: str | None) -> int:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    with pdfium_lock:
        try:
            pdf = pdfium.PdfDocument(str(path), password=password or None)
        except pdfium.PdfiumError as e:
            if e.err_code == raw.FPDF_ERR_PASSWORD:
                if password:
                    raise DocIntelError("encrypted_pdf", "The password does not open this PDF. Check it and try again.") from e
                raise DocIntelError("encrypted_pdf", "This PDF is password protected. Remove the password or supply it in the parse options.") from e
            raise _corrupt("The PDF could not be read.") from e
        try:
            pages = len(pdf)
        finally:
            pdf.close()
    if pages < 1:
        raise _corrupt("The PDF has no pages.")
    if pages > limits.max_pages:
        raise _too_many(pages, limits)
    return pages


def _guard_zip(zf: zipfile.ZipFile, compressed: int, limits: Limits) -> None:
    infos = zf.infolist()
    if len(infos) > limits.max_archive_entries:
        raise _bomb(f"The file holds {len(infos):,} parts; the limit is {limits.max_archive_entries:,}.", entries=len(infos))
    total = 0
    for i in infos:
        name = i.filename.lower()
        embedded = "/embeddings/" in f"/{name}"
        if name.endswith(_ARCHIVE_SUFFIXES) or (name.endswith(_OFFICE_SUFFIXES) and not embedded):
            raise _bomb(f"The file contains another archive ({i.filename}).", entry=i.filename)
        if i.file_size >= _ZIP_SIZE_FLOOR and i.file_size / max(i.compress_size, 1) > limits.max_uncompressed_factor:
            raise _bomb(f"The part {i.filename} expands more than {limits.max_uncompressed_factor} times.", entry=i.filename, size=i.file_size)
        total += i.file_size
        if total > limits.max_uncompressed_bytes:
            raise _bomb(f"The file expands beyond {limits.max_uncompressed_bytes // 1048576} MB.", size=total)
    if total >= _ZIP_SIZE_FLOOR and total / max(compressed, 1) > limits.max_uncompressed_factor:
        raise _bomb(f"The file expands {total // max(compressed, 1)} times; the limit is {limits.max_uncompressed_factor}.", size=total, compressed=compressed)


def _count_xml(zf: zipfile.ZipFile, member: str, tag: str) -> int:
    from lxml import etree

    info = zf.getinfo(member)
    if info.file_size > _MAX_XML_MEMBER:
        raise _bomb(f"The part {member} is unusually large.", entry=member)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    root = etree.fromstring(zf.read(member), parser)
    return sum(1 for el in root.iter() if isinstance(el.tag, str) and el.tag.rsplit("}", 1)[-1] == tag)


def _validate_office(path: Path, kind: str, limits: Limits) -> int | None:
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise _corrupt("The file is not a valid Office document.") from e
    with zf:
        _guard_zip(zf, path.stat().st_size, limits)  # before any part is read
        main = _OFFICE_MAIN[kind]
        if main not in zf.namelist():
            raise _corrupt("The Office document has no main part.")
        try:
            if kind == "xlsx":
                pages: int | None = _count_xml(zf, main, "sheet")
            elif kind == "pptx":
                pages = sum(1 for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
            else:
                pages = None
        except (zipfile.BadZipFile, ValueError, OSError) as e:
            raise _corrupt("The Office document could not be read.") from e
        except Exception as e:  # noqa: BLE001 - lxml.etree.XMLSyntaxError and friends
            if type(e).__module__.startswith("lxml"):
                raise _corrupt("The Office document has a damaged part.") from e
            raise
    if pages is not None and pages > limits.max_pages:
        raise _too_many(pages, limits, "sheets" if kind == "xlsx" else "slides")
    return pages


def _validate_image(path: Path, limits: Limits) -> int:
    from PIL import Image, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            im = Image.open(path)
    except Image.DecompressionBombError as e:
        m = re.search(r"([\d,]+) pixels", str(e))
        raise _bomb("The image is far larger than any scan or photo should be.", pixels=int(m.group(1).replace(",", "")) if m else None) from e
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as e:
        raise _corrupt("The image could not be read.") from e
    with im:
        frames = int(getattr(im, "n_frames", 1) or 1)
        if frames > limits.max_pages:
            raise _too_many(frames, limits, "frames")
        w, h = im.size
        if w * h > limits.max_image_pixels:
            raise _bomb(f"The image is {w} x {h} pixels ({w * h:,}); the limit is {limits.max_image_pixels:,}.", width=w, height=h)
        if im.format == "TIFF":  # each page of a TIFF has its own size
            for n in range(1, frames):
                im.seek(n)
                if im.size[0] * im.size[1] > limits.max_image_pixels:
                    raise _bomb(f"Page {n + 1} of the image is {im.size[0]} x {im.size[1]} pixels; the limit is {limits.max_image_pixels:,}.", page=n + 1)
    return frames


def validate(path: Path, detected: DetectedType, limits: Limits, password: str | None) -> int | None:
    """Raises a `DocIntelError` when the file must not be parsed; returns the page count when it is cheap to know (None for Word and text files)."""
    if detected.kind == "unknown":
        raise _unsupported(path.name)
    if path.stat().st_size == 0:
        raise _corrupt("The file is empty.")
    if detected.kind == "pdf":
        return _validate_pdf(path, limits, password)
    if detected.kind in _OFFICE_MAIN:
        return _validate_office(path, detected.kind, limits)
    if detected.kind == "image":
        return _validate_image(path, limits)
    if looks_binary(path):
        raise _unsupported(path.name, "A binary file")
    return None


# ---------------------------------------------------------------- sources


@dataclass
class FetchedSource:
    filename: str
    data: bytes | None
    path: Path | None
    descriptor: dict[str, Any]  # {"kind", "ref"}: where it came from, without secrets


def _volume_parts(path: str) -> tuple[str, str, str, str]:
    """`catalog.schema.volume[/relative/path]` or `/Volumes/catalog/schema/volume[/relative/path]` as (catalog, schema, volume, relative)."""
    text = (path or "").strip().replace("\\", "/")
    if "\x00" in text:
        raise DocIntelError("invalid_input", "The path contains an invalid character")
    if text.lower().startswith("/volumes/"):
        parts = text[len("/volumes/"):].split("/", 3)
        names, rel = parts[:3], parts[3] if len(parts) > 3 else ""
    else:
        first, _, rel = text.lstrip("/").partition("/")
        names = first.split(".")
    if len(names) != 3 or not all(n and n not in (".", "..") for n in names):
        raise DocIntelError("invalid_input", "Give a volume path as catalog.schema.volume/relative/path")
    return names[0], names[1], names[2], rel


def _engine(name: str | None) -> Any:
    from app.engines import EngineError, default_engine_name, get_engine

    try:
        return get_engine(name or default_engine_name())
    except EngineError as e:
        raise DocIntelError("not_found", str(e)) from e


def _volume_root(eng: Any, catalog: str, schema: str, volume: str) -> Path | None:
    """The directory of a volume, or None when the volume does not exist: the engine's own for Unity Catalog volumes, the local store otherwise."""
    from app.engines import EngineError
    from app.stores import catalog as store

    if hasattr(eng, "volume_root"):
        try:
            return eng.volume_root(catalog, schema, volume)
        except EngineError as e:
            raise DocIntelError("not_found", str(e)) from e
    if not store.volume_exists(eng.name, catalog, schema, volume):
        return None
    return store.volume_dir(eng.name, catalog, schema, volume)


def _contain(root: Path, rel: str) -> Path:
    """`rel` inside `root`, symlinks resolved; anything that ends up outside the volume is refused."""
    base = root.resolve()
    target = (base / rel.strip("/")).resolve() if rel.strip("/") else base
    if target != base and base not in target.parents:
        raise DocIntelError("forbidden", "The path leaves the volume. Use a path inside the volume.", details={"path": rel})
    return target


def _require_volume_read(fqn: str) -> None:
    """READ VOLUME on `catalog.schema.volume` (granted on the volume, its schema or its catalog), for whoever the load runs as: the caller, or the identity a batch or job runs as."""
    from app.governance import write_access
    from app.governance.rewrite import DataPolicyDenied

    try:
        write_access.read_volume(fqn)
    except DataPolicyDenied as e:
        raise DocIntelError("forbidden", str(e)) from e


def resolve_volume_path(path: str, engine: str | None = None) -> tuple[Path, Path]:
    """(volume directory, target) for `catalog.schema.volume[/relative/path]`; both resolved, the target inside the volume and existing (a file or a folder).
    Blocking: call it from a thread."""
    catalog, schema, volume, rel = _volume_parts(path)
    _require_volume_read(f"{catalog}.{schema}.{volume}")
    root = _volume_root(_engine(engine), catalog, schema, volume)
    if root is None or not root.is_dir():
        raise DocIntelError("not_found", f"The volume {catalog}.{schema}.{volume} does not exist")
    target = _contain(root, rel)
    if not target.exists():
        raise DocIntelError("not_found", f"{rel or '/'} does not exist in the volume {catalog}.{schema}.{volume}")
    return root.resolve(), target


def _volume_file(path: str, engine: str | None) -> FetchedSource:
    catalog, schema, volume, rel = _volume_parts(path)
    root, target = resolve_volume_path(path, engine)
    if not target.is_file():
        raise DocIntelError("invalid_input", f"{rel or '/'} is a folder, not a file")
    return FetchedSource(filename=target.name, data=None, path=target, descriptor={"kind": "volume", "ref": f"{catalog}.{schema}.{volume}/{target.relative_to(root).as_posix()}"})


def _known_volume_roots() -> list[tuple[str, Path]]:
    """(`catalog.schema.volume`, directory) of every volume on every engine, for matching a server path."""
    from app.engines import EngineError, engine_names
    from app.stores import catalog as store

    out: list[tuple[str, Path]] = []
    for name in engine_names():
        try:
            eng = _engine(name)
            if hasattr(eng, "volume_root"):
                for (catalog, schema), names in eng.volumes().items():
                    for v in names:
                        root = eng.volume_root(catalog, schema, v)
                        if root is not None:
                            out.append((f"{catalog}.{schema}.{v}", root.resolve()))
            else:
                for v in store.volumes_of(name):
                    out.append((f"{v['catalog']}.{v['schema']}.{v['name']}", store.volume_dir(name, v["catalog"], v["schema"], v["name"]).resolve()))
        except (EngineError, DocIntelError, OSError):
            continue
    return out


def _server_path(path: str) -> FetchedSource:
    raw = (path or "").strip()
    if not raw or "\x00" in raw or not Path(raw).expanduser().is_absolute():
        raise DocIntelError("invalid_input", "Give an absolute path inside a catalog volume")
    target = Path(raw).expanduser().resolve()
    for ref, root in _known_volume_roots():
        if root in target.parents:
            _require_volume_read(ref)
            if not target.is_file():
                raise DocIntelError("not_found", f"{raw} is not a file")
            return FetchedSource(filename=target.name, data=None, path=target, descriptor={"kind": "path", "ref": f"{ref}/{target.relative_to(root).as_posix()}"})
    raise DocIntelError("forbidden", "Only files inside a catalog volume can be read by path. Upload the file or give a volume path instead.")


_CONTROL = re.compile(r"[\x00-\x1f\x7f/\\]")


def _clean_filename(name: str) -> str:
    return _CONTROL.sub("_", name).strip(" .")[:200]


def _url_filename(content_disposition: str | None, url: str, content_type: str | None) -> str:
    name = ""
    if content_disposition:
        msg = EmailMessage()
        msg["content-disposition"] = content_disposition
        try:
            name = msg.get_filename() or ""
        except Exception:  # noqa: BLE001 - a malformed header only means there is no usable name
            name = ""
    name = _clean_filename(name) or _clean_filename(unquote(Path(urlsplit(url).path).name))
    if name and _ext(name):
        return name
    mime = (content_type or "").split(";")[0].strip().lower()
    ext = next((e for e, m in _MIME_BY_EXT.items() if m == mime), None) or (mimetypes.guess_extension(mime) or "").lstrip(".")
    return f"{name or 'download'}.{ext}" if ext else (name or "download")


def _url_source(url: str, limits: Limits) -> FetchedSource:
    import httpx

    from app import netsafe

    if not url or not url.strip():
        raise DocIntelError("invalid_input", "Give the address of the document")
    try:
        got = netsafe.fetch(url, max_bytes=limits.max_file_bytes, schemes=("https", "http"))
    except netsafe.Unresolvable as e:
        raise DocIntelError("fetch_failed", str(e)) from e
    except netsafe.UnsafeTarget as e:
        message = str(e)
        if "larger than" in message:
            raise DocIntelError("file_too_large", f"The document is larger than the {limits.max_file_bytes // 1048576} MB limit", details={"limit": limits.max_file_bytes}) from e
        if "took longer" in message:
            raise DocIntelError("fetch_failed", message) from e
        raise DocIntelError("url_blocked", message) from e
    except httpx.HTTPError as e:
        raise DocIntelError("fetch_failed", f"The document could not be downloaded: {e}") from e
    if got.status >= 400:
        raise DocIntelError("fetch_failed", f"The server answered {got.status} for this address", details={"status": got.status}, retryable=got.status >= 500 or got.status == 429)
    parts = urlsplit(url.strip())
    ref = f"{parts.scheme}://{parts.hostname}{f':{parts.port}' if parts.port else ''}{parts.path}"  # no query string, user info or fragment
    name = _url_filename(got.headers.get("content-disposition"), got.url, got.headers.get("content-type"))
    return FetchedSource(filename=name, data=got.body, path=None, descriptor={"kind": "url", "ref": ref})


def _bytes_source(src: DocumentSource, limits: Limits) -> FetchedSource:
    name = _clean_filename(Path(src.filename or "").name)
    if not name:
        raise DocIntelError("invalid_input", "Give the file name together with the base64 content")
    text = "".join((src.content_base64 or "").split())
    if text.startswith("data:"):
        text = text.partition(",")[2]
    if not text:
        raise DocIntelError("invalid_input", "The base64 content is empty")
    if len(text) > limits.max_file_bytes // 3 * 4 + 8:
        raise DocIntelError("file_too_large", f"The file is larger than the {limits.max_file_bytes // 1048576} MB limit", details={"limit": limits.max_file_bytes})
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as e:
        raise DocIntelError("invalid_input", "The content is not valid base64") from e
    if len(data) > limits.max_file_bytes:
        raise DocIntelError("file_too_large", f"The file is larger than the {limits.max_file_bytes // 1048576} MB limit", details={"limit": limits.max_file_bytes})
    return FetchedSource(filename=name, data=data, path=None, descriptor={"kind": "bytes", "ref": name})


def _workspace_source(workspace_id: str | None, limits: Limits) -> FetchedSource:
    """The workspace keeps folders, notebooks and queries. A saved query is the one plain file among them (its SQL text); the rest are refused."""
    from fastapi import HTTPException

    from app.governance.context import current_principal
    from app.routers.ml_permissions import require_level
    from app.stores import workspace

    if not workspace_id:
        raise DocIntelError("invalid_input", "Give the workspace item id")
    gone = DocIntelError("not_found", f"The workspace item {workspace_id} does not exist")  # the same answer for a missing item and one the caller cannot view
    try:
        node = workspace.get_node(workspace_id)
    except LookupError as e:
        raise gone from e
    try:
        require_level(current_principal(), node["kind"], workspace_id, "CAN_VIEW")
    except HTTPException as e:
        raise gone from e
    if node["kind"] != "query":
        raise DocIntelError("invalid_input", f"{node['name']} is a {node['kind']}, not a file. Export it as a file first, or choose a saved query.")
    data = str((node.get("content") or {}).get("sql") or "").encode("utf-8")
    if len(data) > limits.max_file_bytes:
        raise DocIntelError("file_too_large", f"The file is larger than the {limits.max_file_bytes // 1048576} MB limit", details={"limit": limits.max_file_bytes})
    name = _clean_filename(node["name"]) or "query"
    return FetchedSource(filename=name if _ext(name) else f"{name}.sql", data=data, path=None, descriptor={"kind": "workspace", "ref": workspace_id})


async def load_source(src: DocumentSource, limits: Limits) -> FetchedSource:
    """The file a `DocumentSource` points at: a volume file is returned in place (no copy), the rest as bytes."""
    if src.kind == "volume":
        return await to_thread(_volume_file, src.path or "", src.catalog_engine)
    if src.kind == "path":
        return await to_thread(_server_path, src.path or "")
    if src.kind == "url":
        return await to_thread(_url_source, src.url or "", limits)
    if src.kind == "bytes":
        return await asyncio.to_thread(_bytes_source, src, limits)
    if src.kind == "workspace":
        return await to_thread(_workspace_source, src.workspace_id, limits)
    raise DocIntelError("invalid_input", f"Unknown source kind: {src.kind}")
