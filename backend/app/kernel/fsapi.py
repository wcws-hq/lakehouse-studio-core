# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Governed file and table access for notebook and job code: `dbutils.fs`, `read_volume`, `write_volume`, `open_volume`, `volumes` and `table`.

Loaded by path by `worker.py` (like the masking code), so it imports nothing from `app` and needs only the standard library and pandas. The worker hands it
the function that posts to the API as the person who ran the cell (`configure`); the routes are in `app/routers/kernel_data.py` and apply the same checks
as the catalog UI (READ VOLUME, WRITE VOLUME, SELECT, masks, row filters).

Why these exist: a sandboxed cell cannot read the warehouse or the volume directories on disk. A `/Volumes/...` string given to `open()`, `pd.read_csv()` or
`os.listdir()` therefore cannot work, and nothing here pretends otherwise: there is no FUSE mount and `open` is not patched (replacing a builtin hides what is
happening and breaks code that relies on it). Instead `hint` explains the failure in the cell's error, and `open_volume()` returns a file object that every
library accepts.

A file moved through these helpers is held in memory, at most MAX_FILE_BYTES; it travels in chunks of at most CHUNK_BYTES. For more data use `sql()` and `table()`.
Errors are plain Python exceptions that carry the API's sentence: FileNotFoundError (404), PermissionError (403), FileExistsError (409), ValueError (400, 413).
"""
import base64
import hashlib
import io
import os
import posixpath
import shutil
import uuid
import warnings
from collections import namedtuple
from types import SimpleNamespace
from typing import Callable

import pandas as pd

MAX_FILE_BYTES = 64 * 1024 * 1024
CHUNK_BYTES = 8 * 1024 * 1024
ROOT = "/Volumes"
_FILE_TIMEOUT, _META_TIMEOUT, _TABLE_TIMEOUT = 120, 60, 300
_ERRORS = {400: ValueError, 403: PermissionError, 404: FileNotFoundError, 409: FileExistsError, 413: ValueError}

_post: Callable[[str, dict, float], dict] | None = None


def configure(post: Callable[[str, dict, float], dict]) -> None:
    """`post(path, payload, timeout)` returns the JSON answer or raises RuntimeError with the API's sentence (and its HTTP status in `.status` when it has one)."""
    global _post
    _post = post


def _call(path: str, payload: dict, timeout: float) -> dict:
    if _post is None:
        raise RuntimeError("the file helpers are not connected to the API in this process")
    try:
        return _post(path, payload, timeout)
    except RuntimeError as e:
        out = _ERRORS.get(getattr(e, "status", None), RuntimeError)(str(e))
        out.lakehouse_api = True  # raised by these helpers, so `hint` leaves it alone
        raise out from None


def hint(error: BaseException) -> str | None:
    """A sentence for the cell's error when `error` is code reaching for a volume as if it were a local file: `open('/Volumes/...')`, `pd.read_csv('/Volumes/...')`,
    `os.listdir(...)`. Nothing about the error changes; the sentence is added to what the cell shows."""
    if getattr(error, "lakehouse_api", False) or not isinstance(error, OSError):
        return None
    if f"{ROOT}/" not in f"{getattr(error, 'filename', '')} {error}":
        return None
    return ("Volume paths are not files on this machine. Read one with read_volume(path) or open_volume(path) (pd.read_csv(open_volume(path)) works), "
            "write with write_volume(path, data) or open_volume(path, 'w'), and list or copy with dbutils.fs.")


# ---------------------------------------------------------------- endpoints: a volume path or a local path

def _volume_path(path: str) -> str | None:
    """The normalised /Volumes/... path, or None for anything else (a local path of this sandbox)."""
    text = str(path).strip()
    if text.startswith("dbfs:"):
        text = text[len("dbfs:"):]
    return text if text.startswith(ROOT + "/") else None


def _need_volume(path: str) -> str:
    volume = _volume_path(path)
    if volume is None:
        raise ValueError(f"{path!r} is not a volume path. Volumes are at {ROOT}/<catalog>/<schema>/<volume>/<path>; this workspace has no other file system "
                         "to list, remove or move in (a local scratch folder is reached with plain Python)")
    return volume


class _Vol:
    def __init__(self, path: str) -> None:
        self.path = _need_volume(path).rstrip("/") or ROOT

    def stat(self) -> tuple[bool, int] | None:
        try:
            r = _call("/api/kernel/volumes/stat", {"path": self.path}, _META_TIMEOUT)
        except FileNotFoundError:
            return None
        return bool(r["is_dir"]), r["size"] or 0

    def names(self) -> list[str]:
        return [e["name"] for e in _list(self.path)[0]]

    def join(self, name: str) -> "_Vol":
        return _Vol(posixpath.join(self.path, name))

    def read(self) -> bytes:
        return read_volume(self.path)

    def write(self, data: bytes) -> None:
        write_volume(self.path, data, overwrite=True)  # dbutils.fs.cp replaces an existing file

    def mkdirs(self) -> None:
        _call("/api/kernel/volumes/mkdir", {"path": self.path}, _META_TIMEOUT)

    def remove(self, recurse: bool) -> None:
        _call("/api/kernel/volumes/delete", {"path": self.path, "recursive": recurse}, _FILE_TIMEOUT)


class _Local:
    def __init__(self, path: str) -> None:
        text = str(path).strip()
        self.path = os.path.abspath(text[len("file:"):] if text.startswith("file:") else text)

    def stat(self) -> tuple[bool, int] | None:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        return os.path.isdir(self.path), st.st_size

    def names(self) -> list[str]:
        return os.listdir(self.path)

    def join(self, name: str) -> "_Local":
        return _Local(os.path.join(self.path, name))

    def read(self) -> bytes:
        if os.path.getsize(self.path) > MAX_FILE_BYTES:
            raise ValueError(f"{self.path} is larger than {MAX_FILE_BYTES // 1024**2} MiB, the most that moves through these helpers")
        with open(self.path, "rb") as f:
            return f.read()

    def write(self, data: bytes) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "wb") as f:
            f.write(data)

    def mkdirs(self) -> None:
        os.makedirs(self.path, exist_ok=True)

    def remove(self, recurse: bool) -> None:
        if not os.path.isdir(self.path):
            os.remove(self.path)
        elif recurse:
            shutil.rmtree(self.path)
        else:
            os.rmdir(self.path)


def _endpoint(path: str) -> "_Vol | _Local":
    return _Vol(path) if _volume_path(path) is not None else _Local(path)


# ---------------------------------------------------------------- volume files

def _list(path: str) -> tuple[list[dict], bool]:
    r = _call("/api/kernel/volumes/list", {"path": path}, _META_TIMEOUT)
    return r["entries"], bool(r["truncated"])


def read_volume(path: str) -> bytes:
    """The bytes of the file at `/Volumes/<catalog>/<schema>/<volume>/<path>`; needs READ VOLUME on the volume. At most 64 MiB."""
    volume = _need_volume(path)
    chunks, offset, size = [], 0, None
    while size is None or offset < size:
        r = _call("/api/kernel/volumes/read", {"path": volume, "offset": offset, "length": CHUNK_BYTES}, _FILE_TIMEOUT)
        if size is None:
            size = r["size"]
            if size > MAX_FILE_BYTES:
                raise ValueError(f"{volume} is {size} bytes; read_volume() and open_volume() hold a file in memory and take at most {MAX_FILE_BYTES // 1024**2} MiB. "
                                 "Query large data with sql() or table() instead")
        data = base64.b64decode(r["data"])
        if not data and not r["eof"]:
            raise RuntimeError(f"{volume} changed while it was being read; read it again")
        chunks.append(data)
        offset += len(data)
        if r["eof"]:
            break
    return b"".join(chunks)


def write_volume(path: str, data: bytes, overwrite: bool = False) -> None:
    """Write `data` to a file in a volume; needs WRITE VOLUME. A file that already holds exactly these bytes is left as it is (so a retry is safe); a different
    existing file needs `overwrite=True`, else FileExistsError. Missing folders are created. At most 64 MiB."""
    volume = _need_volume(path)
    raw = bytes(data) if isinstance(data, (bytearray, memoryview)) else data
    if not isinstance(raw, bytes):
        raise TypeError("write_volume() takes bytes; encode text first (dbutils.fs.put() writes a string)")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"{len(raw)} bytes is more than the {MAX_FILE_BYTES // 1024**2} MiB that write_volume() sends; split the data or load it with a SQL statement")
    if len(raw) <= CHUNK_BYTES:
        _call("/api/kernel/volumes/write", {"path": volume, "data": base64.b64encode(raw).decode("ascii"), "overwrite": overwrite}, _FILE_TIMEOUT)
        return
    upload, digest = uuid.uuid4().hex, hashlib.sha256(raw).hexdigest()
    for offset in range(0, len(raw), CHUNK_BYTES):
        part = raw[offset:offset + CHUNK_BYTES]
        last = offset + len(part) >= len(raw)
        _call("/api/kernel/volumes/write", {"path": volume, "data": base64.b64encode(part).decode("ascii"), "overwrite": overwrite, "upload_id": upload,
                                            "offset": offset, "total": len(raw), "commit": last, **({"sha256": digest} if last else {})}, _FILE_TIMEOUT)


class _WriteBuffer(io.BytesIO):
    """The file object of `open_volume(path, 'wb')`: bytes collect in memory and go to the volume when it is closed, unless the `with` block failed."""

    def __init__(self, path: str, overwrite: bool, initial: bytes = b"") -> None:
        super().__init__(initial)
        self.seek(0, io.SEEK_END)
        self.path, self.overwrite, self.discard = path, overwrite, False

    def write(self, data) -> int:
        if self.tell() + len(data) > MAX_FILE_BYTES:
            raise ValueError(f"a file written through open_volume() is held in memory and holds at most {MAX_FILE_BYTES // 1024**2} MiB")
        return super().write(data)

    def close(self) -> None:
        if not self.closed and not self.discard:
            try:
                write_volume(self.path, self.getvalue(), self.overwrite)
            except BaseException:
                self.discard = True  # a second close() (the context manager's) must not send it again
                super().close()
                raise
        super().close()

    def __exit__(self, kind, value, trace) -> None:
        self.discard = self.discard or kind is not None
        self.close()


class _TextWriter(io.TextIOWrapper):
    def __exit__(self, kind, value, trace) -> None:
        if kind is not None and isinstance(self.buffer, _WriteBuffer):
            self.buffer.discard = True
        self.close()


def open_volume(path: str, mode: str = "r", encoding: str = "utf-8", newline: str | None = None):
    """A file object for a volume file, like `open()`: modes r, rb, w, wb, a, ab, x, xb. The file is read whole when opened and written whole when closed, so
    close it (or use `with`); an exception inside the `with` block sends nothing. `w` replaces an existing file, `x` fails if one exists, `a` appends.
    Works wherever a file object does: `pd.read_csv(open_volume(p))`, `df.to_parquet(open_volume(p, 'wb'))`."""
    binary = "b" in mode
    kind = mode.replace("b", "").replace("t", "")
    if kind not in ("r", "w", "a", "x") or mode.count("b") > 1 or "+" in mode:
        raise ValueError(f"mode {mode!r} is not supported; use r, rb, w, wb, a, ab, x or xb")
    if kind == "r":
        raw = io.BytesIO(read_volume(path))
        raw.name = path
        return raw if binary else io.TextIOWrapper(raw, encoding=encoding, newline=newline)
    initial = b""
    if kind == "a":
        try:
            initial = read_volume(path)
        except FileNotFoundError:
            pass
    buffer = _WriteBuffer(path, overwrite=kind != "x", initial=initial)
    return buffer if binary else _TextWriter(buffer, encoding=encoding, newline=newline, write_through=True)


# ---------------------------------------------------------------- dbutils.fs

FileInfo = namedtuple("FileInfo", ["path", "name", "size", "modificationTime"])


def _info(parent: str, entry: dict) -> FileInfo:
    name = entry["name"] + ("/" if entry["is_dir"] else "")
    return FileInfo("dbfs:" + posixpath.join(parent, name), name, 0 if entry["is_dir"] else (entry["size"] or 0), entry["modified_ms"])


_HELP = {
    "ls": "ls(dir: String): Seq -> Lists the contents of a directory",
    "head": "head(file: String, max_bytes: int = 65536): String -> Returns up to the first 'max_bytes' bytes of the given file as a String encoded in UTF-8",
    "cp": "cp(from: String, to: String, recurse: boolean = false): boolean -> Copies a file or directory, between volumes or to and from this notebook's local folders",
    "mv": "mv(from: String, to: String, recurse: boolean = false): boolean -> Moves a file or directory: a copy followed by a delete",
    "put": "put(file: String, contents: String, overwrite: boolean = false): boolean -> Writes the given String out to a file, encoded in UTF-8",
    "rm": "rm(dir: String, recurse: boolean = false): boolean -> Removes a file or directory",
    "mkdirs": "mkdirs(dir: String): boolean -> Creates the given directory if it does not exist, also creating any necessary parent directories",
}
_NO_MOUNTS = ("mount", "mounts", "unmount", "refreshMounts", "updateMount")


class _Fs:
    """`dbutils.fs` for volumes. Paths are /Volumes/<catalog>/<schema>/<volume>/<path> (a `dbfs:` prefix is accepted); `cp` and `mv` also take local paths
    of this notebook's scratch folder (`file:/tmp/x`). Access is checked as you, with READ VOLUME to read and WRITE VOLUME to change."""

    def ls(self, dir: str) -> list[FileInfo]:
        volume = _need_volume(dir).rstrip("/")
        try:
            entries, truncated = _list(volume)
        except ValueError as listing:  # a file: DBFS lists it as itself
            try:
                r = _call("/api/kernel/volumes/stat", {"path": volume}, _META_TIMEOUT)
            except (ValueError, FileNotFoundError):
                raise listing from None
            if r["is_dir"]:
                raise listing from None
            return [FileInfo("dbfs:" + volume, posixpath.basename(volume), r["size"] or 0, r["modified_ms"])]
        if truncated:
            warnings.warn("The listing stops at 10,000 entries; this folder has more.", stacklevel=2)
        return [_info(volume, e) for e in entries]

    def head(self, file: str, max_bytes: int = 65536) -> str:
        volume = _need_volume(file)
        if max_bytes < 0:
            raise ValueError("max_bytes cannot be negative")
        data, size = b"", None
        while len(data) < max_bytes:
            r = _call("/api/kernel/volumes/read", {"path": volume, "offset": len(data), "length": min(CHUNK_BYTES, max_bytes - len(data))}, _FILE_TIMEOUT)
            size, part = r["size"], base64.b64decode(r["data"])
            data += part
            if not part or r["eof"]:
                break
        if size is not None and size > len(data):
            print(f"[Truncated to first {max_bytes} bytes]")
        return data.decode("utf-8", errors="replace")

    def put(self, file: str, contents: str, overwrite: bool = False) -> bool:
        data = str(contents).encode("utf-8")
        write_volume(file, data, overwrite)
        print(f"Wrote {len(data)} bytes.")
        return True

    def mkdirs(self, dir: str) -> bool:
        _Vol(dir).mkdirs()
        return True

    def rm(self, dir: str, recurse: bool = False) -> bool:
        try:
            _Vol(dir).remove(recurse)
        except FileNotFoundError:
            return False  # DBFS answers False for a path that is not there
        return True

    def cp(self, from_: str, to: str, recurse: bool = False) -> bool:
        _copy(_endpoint(from_), _endpoint(to), str(to).endswith("/"), recurse)
        return True

    def mv(self, from_: str, to: str, recurse: bool = False) -> bool:
        source, target = _endpoint(from_), _endpoint(to)
        if target.path.startswith(source.path.rstrip("/") + "/"):
            raise ValueError(f"cannot move {source.path} into itself")  # the delete after the copy would remove the copy too
        moved = _copy(source, target, str(to).endswith("/"), recurse)
        if moved.path != source.path:  # moving a file onto itself must not delete it
            source.remove(True)  # a move is a copy followed by a delete
        return True

    def help(self, command: str | None = None) -> None:
        if command is not None and command not in _HELP:
            raise ValueError(f"no such command: {command}")
        print("\n".join(["The file system utility for volumes: /Volumes/<catalog>/<schema>/<volume>/<path>", ""] + [_HELP[c] for c in ([command] if command else _HELP)]))

    def __getattr__(self, name: str):
        if name in _NO_MOUNTS:
            raise NotImplementedError(f"dbutils.fs.{name} is not available: this workspace has no DBFS mounts. Use volumes at {ROOT}/<catalog>/<schema>/<volume>/")
        raise AttributeError(name)


def _copy(source, dest, into_dir: bool, recurse: bool):
    """Copy a file or folder and return where it went. A destination that is an existing folder (or written with a trailing slash) receives the source under
    its own name; an existing file at the destination is replaced."""
    found = source.stat()
    if found is None:
        raise FileNotFoundError(f"{source.path} does not exist")
    target = dest.stat()
    if (target is not None and target[0]) or into_dir:
        dest = dest.join(posixpath.basename(source.path.rstrip("/")))
    _transfer(source, dest, found[0], recurse)
    return dest


def _transfer(source, dest, is_dir: bool, recurse: bool) -> None:
    if not is_dir:
        dest.write(source.read())
        return
    if not recurse:
        raise ValueError(f"{source.path} is a directory; pass recurse=True to copy it and everything in it")
    dest.mkdirs()
    for name in source.names():
        child = source.join(name)
        kind = child.stat()
        if kind is not None:
            _transfer(child, dest.join(name), kind[0], True)


# ---------------------------------------------------------------- tables

def table(name: str, limit: int = 100_000, columns: list[str] | None = None) -> "pd.DataFrame":
    """The rows of `catalog.schema.table` (or `schema.table`, `table`) as a pandas DataFrame, read as you: your SELECT grant, column masks and row filters apply,
    exactly as for `sql()`. At most `limit` rows (100,000 is the ceiling); `df.attrs['truncated']` is True when there were more."""
    data = _call("/api/kernel/tables/read", {"name": name, "limit": int(limit), **({"columns": list(columns)} if columns is not None else {})}, _TABLE_TIMEOUT)
    df = pd.DataFrame(data["rows"], columns=[c["name"] for c in data["columns"]])
    df.attrs["truncated"] = bool(data.get("truncated"))
    return df


fs = _Fs()
volumes = SimpleNamespace(read=read_volume, write=write_volume, open=open_volume, exists=lambda path: _Vol(path).stat() is not None)
