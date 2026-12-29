# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Images for `ai_query`: the `files` argument and image parts inside a request given as a chat message list.

What may be an image
* the bytes of a file (a BLOB, for example the `content` column of `read_blob(...)`);
* a path: a volume path (`catalog.schema.volume/folder/img.png`, `/Volumes/catalog/schema/volume/...`), an absolute server path that lies inside a volume (both read by Document
  Intelligence's own source loader, so READ VOLUME, the containment of the path in its volume and the file guard apply for the person who runs the statement), or a workspace file
  (`/Workspace/Users/jane/img.png`, read when the person holds CAN_VIEW on it, the rule the workspace files API applies to a download);
* inside a request message list: a `data:image/<png|jpeg|webp|gif>;base64,...` URI. An http(s) address is refused: the database never fetches a URL for the model.

A BLOB that holds short UTF-8 text is read as that text, exactly as `sources.classify` does for the document functions, so the BLOB and VARCHAR overloads of the macro agree.

Type by content only: the first bytes decide (PNG, JPEG, WebP, GIF), never a file name or a claimed type. Anything else is refused with what it is and the supported list.

Nothing is read while the statement is planned. A `Call` holds a small reference (a path, a digest) and the bytes only ride along in a field excluded from equality, so a vector of
2048 rows never holds 2048 encoded images: `load` reads, checks and digests the images of one call inside the bounded computation, and `chat_messages` encodes them for that one request.
The statement may read at most `MAX_STATEMENT_BYTES` of images in all (`Budget`).
"""
import asyncio
import base64
import binascii
import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.docintel.errors import DocIntelError
from app.docintel.interfaces import to_thread
from app.docintel.sqlfuncs import sources

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # one image
MAX_IMAGES = 8  # in one request
MAX_STATEMENT_BYTES = 256 * 1024 * 1024  # all the images one statement reads
MAX_REQUEST_DATA_CHARS = MAX_IMAGES * (MAX_IMAGE_BYTES // 3 + 1) * 4  # how much longer than a plain request a message list with image data URIs may be
MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
SUPPORTED = "PNG, JPEG, WebP and GIF"
_WORKSPACE = re.compile(r"^/workspace(?:/|$)", re.I)
_DATA_URI = re.compile(r"^data:(image/[A-Za-z0-9.+-]+);base64,(.*)$", re.S)
_SHOWN = 120  # characters of a path or value quoted in a message

Source = Literal["volume", "path", "workspace", "bytes", "data"]


@dataclass(frozen=True)
class Image:
    """One image of a request, by reference. `ref` is the identity: the path, the workspace path, or the sha256 of the bytes (of the data URI text for `data`). `data` carries
    the BLOB (bytes) or the base64 text of a data URI and is not part of equality or of the hash, so rows that name the same image are one call."""
    source: Source
    ref: str
    media: str = ""  # the media type a data URI declares
    detail: str = ""  # the `detail` of an image_url part ("auto", "low", "high"), sent as given
    data: bytes | str | None = field(default=None, compare=False, repr=False)

    @property
    def label(self) -> str:
        if self.source == "bytes":
            return "The image bytes"
        if self.source == "data":
            return "An image of the request"
        return f"The image at {self.ref[:_SHOWN]}"


@dataclass(frozen=True)
class Loaded:
    media_type: str
    data: bytes
    sha256: str
    detail: str = ""


class Budget:
    """The image bytes one statement may still read."""

    def __init__(self, limit: int | None = None) -> None:
        self._limit = MAX_STATEMENT_BYTES if limit is None else limit
        self._used = 0
        self._lock = threading.Lock()

    def take(self, n: int) -> None:
        with self._lock:
            if self._used + n > self._limit:
                raise DocIntelError("quota_exceeded", f"This statement has already read {self._used // 1048576} MiB of images, and the most a statement may read is {self._limit // 1048576} MiB. "
                                    "Narrow the query or send fewer, smaller images.", retryable=False)
            self._used += n


# ---------------------------------------------------------------------------- what the bytes are

def sniff(data: bytes) -> str | None:
    """`png`, `jpeg`, `webp` or `gif` when the first bytes are the signature of a complete header, else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png" if len(data) >= 33 and data[12:16] == b"IHDR" else None
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg" if len(data) >= 4 else None
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif" if len(data) >= 13 else None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp" if len(data) >= 20 and data[12:16] in (b"VP8 ", b"VP8L", b"VP8X") else None
    return None


def _bytes(n: int) -> str:
    return f"{n:,} byte{'' if n == 1 else 's'}"


def describe(data: bytes) -> str:
    """What a file that is not a supported image is, for a refusal (from its first bytes only)."""
    n = len(data)
    if n == 0:
        return "empty (0 bytes)"
    for head, name in ((b"\x89PNG", "PNG"), (b"\xff\xd8\xff", "JPEG"), (b"GIF8", "GIF"), (b"RIFF", "WebP")):
        if data.startswith(head) and (name != "WebP" or data[8:12] == b"WEBP"):
            return f"a {name} image that is cut off or damaged ({_bytes(n)})"
    if data.startswith(b"%PDF-"):
        return "a PDF document"
    if data[:2] == b"BM" and n >= 14 and data[6:10] == b"\x00\x00\x00\x00":
        return "a BMP image"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "a TIFF image"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif"):
        return "a HEIC or AVIF image"
    head = data[:2048].lstrip().lower()
    if b"\x00" not in data[:4096]:
        try:
            data[:4096].decode("utf-8")
        except UnicodeDecodeError:
            return f"unrecognized data ({_bytes(n)})"
        if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
            return "an SVG image"
        return f"text ({_bytes(n)})"
    return f"unrecognized data ({_bytes(n)})"


def _not_an_image(label: str, data: bytes) -> DocIntelError:
    return DocIntelError("unsupported_type", f"{label} is {describe(data)}, not an image this function can send. The supported formats are {SUPPORTED}, recognized from the first bytes of the file, not from its name.")


def _too_large(label: str, size: int) -> DocIntelError:
    return DocIntelError("file_too_large", f"{label} is {size:,} bytes. The most one image may be is {MAX_IMAGE_BYTES // 1048576} MiB ({MAX_IMAGE_BYTES:,} bytes). Resize or compress it first.")


# ---------------------------------------------------------------------------- the arguments (planning: nothing is read)

def _bad_files(value: str, blob: bytes | None = None) -> ValueError:
    shown = f"({describe(blob)})" if blob is not None else f'"{value[:40]}"'
    return ValueError(f'Provided value {shown} is not supported by argument "files". Supported values are: the bytes of an image ({SUPPORTED}; a BLOB), '
                      "a volume path (catalog.schema.volume/dir/image.png or /Volumes/...) or a /Workspace/ file path")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _from_bytes(data: bytes) -> Image:
    # an image over the limit is refused when it is read; the size is enough to tell such rows apart, so no large digest is computed for them
    return Image("bytes", f"oversize:{len(data)}" if len(data) > MAX_IMAGE_BYTES else _digest(data), data=data)


def from_files(value: str | bytes | bytearray | memoryview | None) -> Image | None:
    """The image the `files` argument of a row names (None for NULL). Raises ValueError, with the plain message, for a value that cannot be an image or a path to one."""
    if value is None:
        return None
    blob: bytes | None = None
    if isinstance(value, (bytes, bytearray, memoryview)):
        blob = bytes(value)
        source = sources.classify(blob) if blob else None
        if source is None or source.kind == "bytes":
            return _from_bytes(blob)
        text = str(source.value)
    else:
        text = value
    stripped = text.strip()
    if not stripped:
        raise _bad_files("", blob)
    if "\n" not in stripped and len(stripped) <= sources.MAX_PATH and _WORKSPACE.match(stripped):
        return Image("workspace", stripped)
    source = sources.classify(stripped)
    if source is None or source.kind in ("document_id", "text"):
        raise _bad_files(stripped, blob)
    return Image("volume" if source.kind == "volume" else "path", str(source.value))


def from_part(part: dict[str, Any]) -> Image:
    """The image of an `image_url` part of a request. Raises ValueError for anything but a `data:image/...;base64,` URI of a supported type."""
    spec = part.get("image_url")
    url = spec.get("url") if isinstance(spec, dict) else spec
    if not isinstance(url, str) or not url.strip():
        raise ValueError("An image_url part needs a url, a data:image/png;base64,... URI")
    url = url.strip()
    if url[:5].lower() != "data:":
        raise ValueError("A request may not point to an image by web address: the database never fetches a URL for the model. Pass the image bytes with the files argument, "
                         "or put them in the request as a data:image/png;base64,... URI")
    found = _DATA_URI.match(url)
    if found is None:
        raise ValueError("An image_url data URI must look like data:image/png;base64,<base64 text>")
    media = found.group(1).lower()
    if media not in MEDIA_TYPES.values():
        raise ValueError(f"The image type {media} is not supported. The supported types are {', '.join(MEDIA_TYPES.values())}")
    detail = spec.get("detail", "") if isinstance(spec, dict) else ""
    if detail not in ("", "auto", "low", "high"):
        raise ValueError("The detail of an image_url part must be auto, low or high")
    return Image("data", hashlib.sha256(url.encode()).hexdigest(), media=media, detail=detail, data=found.group(2))


def of(messages: tuple[tuple[str, Any], ...]) -> list[Image]:
    """The images of a request's messages, in order."""
    return [p for _, content in messages if not isinstance(content, str) for p in content if isinstance(p, Image)]


def attach(messages: list[tuple[str, Any]], image: Image) -> list[tuple[str, Any]]:
    """The `files` image goes after the text of the last user message, or into a new user message when the list has none."""
    for i in range(len(messages) - 1, -1, -1):
        role, content = messages[i]
        if role == "user":
            parts = tuple(content) if not isinstance(content, str) else ((content,) if content else ())
            return [*messages[:i], (role, (*parts, image)), *messages[i + 1:]]
    return [*messages, ("user", (image,))]


# ---------------------------------------------------------------------------- reading (inside the bounded computation)

def _read_file(path: Path, label: str) -> bytes:
    size = path.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise _too_large(label, size)
    with path.open("rb") as f:
        data = f.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise _too_large(label, len(data))
    return data


def _workspace_file(path: str, label: str) -> bytes:
    from app.auth import rbac
    from app.docintel import access
    from app.stores import workspace as ws

    me = access.principal()
    missing = DocIntelError("not_found", f"No file at {path[:_SHOWN]} in the workspace, or you may not view it")  # one answer for a missing file and one the person cannot see
    if not me.get("id") or me.get("anonymous"):
        raise DocIntelError("forbidden", "Sign in to read a workspace file")
    try:
        node = ws.find_by_path(path, ws.ROOT_ID, ws.home_for(me["username"]))
    except LookupError as e:
        raise missing from e
    if node["kind"] != "file" or not rbac.can_object(me["id"], "file", node["id"], "CAN_VIEW"):
        raise missing
    try:
        node, blob = ws.file_blob(node["id"])
    except LookupError as e:
        raise missing from e
    if (node.get("size") or 0) > MAX_IMAGE_BYTES:
        raise _too_large(label, int(node["size"]))
    return _read_file(blob, label)


def _decode(image: Image) -> bytes:
    payload = str(image.data)
    if len(payload) > (MAX_IMAGE_BYTES // 3 + 1) * 4:
        raise _too_large(image.label, len(payload) * 3 // 4)
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as e:
        raise DocIntelError("invalid_input", f"{image.label} is not valid base64") from e


async def _bytes_of(image: Image) -> bytes:
    if image.source == "bytes":
        data = bytes(image.data or b"")  # type: ignore[arg-type]
        if len(data) > MAX_IMAGE_BYTES:
            raise _too_large(image.label, len(data))
        return data
    if image.source == "data":
        return await asyncio.to_thread(_decode, image)
    if image.source == "workspace":
        return await to_thread(_workspace_file, image.ref, image.label)
    from app.docintel import config
    from app.docintel.models import DocumentSource
    from app.docintel.parse import inputs

    fetched = await inputs.load_source(DocumentSource(kind=image.source, path=image.ref), config.limits())  # READ VOLUME, containment, the file guard: Document Intelligence's own check
    if fetched.path is None:
        raise DocIntelError("invalid_input", f"{image.label} cannot be read")
    return await to_thread(_read_file, fetched.path, image.label)


async def load(budget: Budget, images: list[Image]) -> list[Loaded]:
    """Reads, counts against the statement's budget and checks every image of one call. A file that is not a supported image is refused by what it is; a data URI whose bytes are another
    type than it declares is refused too."""
    out: list[Loaded] = []
    for image in images:
        data = await _bytes_of(image)
        budget.take(len(data))
        kind = sniff(data)
        if kind is None:
            raise _not_an_image(image.label, data)
        if image.media and image.media != MEDIA_TYPES[kind]:
            raise DocIntelError("invalid_input", f"{image.label} says it is {image.media}, but its bytes are {MEDIA_TYPES[kind]}")
        out.append(Loaded(MEDIA_TYPES[kind], data, _digest(data), image.detail))
    return out


def chat_messages(messages: tuple[tuple[str, Any], ...], loaded: list[Loaded]) -> list[dict[str, Any]]:
    """The OpenAI chat messages of a call. A text message stays a string; one with images becomes content parts, text parts and `image_url` parts in order."""
    out: list[dict[str, Any]] = []
    index = 0
    for role, content in messages:
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        parts: list[dict[str, Any]] = []
        for part in content:
            if isinstance(part, str):
                parts.append({"type": "text", "text": part})
                continue
            image = loaded[index]
            spec = {"url": f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"}
            if image.detail:
                spec["detail"] = image.detail
            parts.append({"type": "image_url", "image_url": spec})
            index += 1
        out.append({"role": role, "content": parts})
    return out
