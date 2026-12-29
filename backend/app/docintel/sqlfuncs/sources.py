# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the document argument of a SQL function may be.

* a document id (`doc_0123456789ab`) of a document in a project the caller may run in;
* a volume path, `catalog.schema.volume/folder/file.pdf` or `/Volumes/catalog/schema/volume/folder/file.pdf`, or an absolute server path that lies inside a catalog volume;
* the bytes of a file (a BLOB, for example a column read with `read_blob` from a volume, or a binary column of a table);
* plain text (a VARCHAR that is none of the above): the text is the document.

Nothing else is read: no URLs, no files outside volumes. The check that a path stays inside its volume, that the volume exists and the permissions of the caller are made by
Document Intelligence when it loads the source (`app.docintel.parse.inputs`), so a query cannot read what the caller could not.

A BLOB that holds plain text (no file signature, valid UTF-8) is treated as the text it holds, so the text and BLOB overloads of every function agree.
"""
import base64
import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any, Literal

DOC_ID = re.compile(r"^doc_[0-9a-f]{12}$")
VOLUME = re.compile(r"^(?:/Volumes/[^/\n]+/[^/\n]+/[^/\n]+(?:/[^\n]*)?|[A-Za-z0-9_][\w$-]*\.[\w$-]+\.[\w$-]+/[^\n]*)$", re.I)
ABSOLUTE = re.compile(r"^/[^\n]+$")
MAX_PATH = 4096

# (signature, extension)
_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", ".pdf"), (b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"GIF87a", ".gif"), (b"GIF89a", ".gif"), (b"II*\x00", ".tiff"), (b"MM\x00*", ".tiff"),
    (b"BM", ".bmp"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", ".doc"),
)

Kind = Literal["document_id", "volume", "path", "bytes", "text"]


@dataclass(frozen=True)
class Source:
    kind: Kind
    value: str | bytes
    filename: str | None = None  # for bytes and text

    def key(self) -> tuple[Any, ...]:
        """Identity for deduplicating rows of one call (bytes by their digest, so a repeated large file is hashed once)."""
        if isinstance(self.value, bytes):
            import hashlib

            return (self.kind, hashlib.sha256(self.value).hexdigest(), self.filename)
        return (self.kind, self.value, self.filename)


def _extension_of(data: bytes) -> str | None:
    head = data[:16]
    for sig, ext in _SIGNATURES:
        if head.startswith(sig):
            return ext
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"PK\x03\x04"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except (zipfile.BadZipFile, ValueError):
            return ".zip"
        for prefix, ext in (("word/", ".docx"), ("xl/", ".xlsx"), ("ppt/", ".pptx")):
            if any(n.startswith(prefix) for n in names):
                return ext
        return ".zip"
    return None


def _text_of(data: bytes) -> str | None:
    """The text a BLOB holds, or None when it is binary (a file signature, a NUL byte, or not UTF-8)."""
    if _extension_of(data) is not None or b"\x00" in data[:4096]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def classify(value: str | bytes | None, mode: str = "auto", filename: str | None = None) -> Source | None:
    """The source of one argument (None for NULL). `mode` is the `input` option: auto, text or path."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        text = _text_of(data)
        if text is None:
            return Source("bytes", data, filename or f"document{_extension_of(data) or '.bin'}")
        value = text
    text = value
    if mode == "text":
        return Source("text", text, filename or "text.txt")
    stripped = text.strip()
    single = "\n" not in stripped and len(stripped) <= MAX_PATH
    if mode == "path":
        if not stripped or not single:
            raise ValueError("The input option says path, but the value is not a path")
        return Source("volume" if VOLUME.match(stripped) else "path", stripped)
    if single and DOC_ID.match(stripped):
        return Source("document_id", stripped)
    if single and VOLUME.match(stripped):
        return Source("volume", stripped)
    if single and ABSOLUTE.match(stripped):
        return Source("path", stripped)
    return Source("text", text, filename or "text.txt")


def document_source(src: Source) -> Any:
    """The `DocInput` the service takes: a document id, or a `DocumentSource` it registers into the project first."""
    from app.docintel.models import DocumentSource

    if src.kind == "document_id":
        return src.value
    if src.kind in ("volume", "path"):
        return DocumentSource(kind=src.kind, path=str(src.value))
    data = src.value if isinstance(src.value, bytes) else str(src.value).encode("utf-8")
    return DocumentSource(kind="bytes", content_base64=base64.b64encode(data).decode("ascii"), filename=src.filename or "document.bin")
