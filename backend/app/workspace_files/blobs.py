# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The content of workspace files, on disk under data_dir('workspace_files')/<first two characters of the id>/<id>/<sha256 of the content>.

Why files and not the SQLite row: a body of up to 50 MiB would be read into memory by every listing that selects the row, and SQLite rewrites whole pages on each save.
Why the sha256 in the file name: a blob is never modified. A save writes the new content to a temporary file (fsync), moves it into place under its own name and only then
does the row point at it; the old blob is removed after the row committed. A crash or a rolled back save leaves an unused blob, never a row whose bytes do not match
(`sweep` collects the leftovers). Saving the same content again finds the blob already there and changes nothing.

Blobs are mode 0600 inside 0700 directories, owned by the platform user. The sandboxed runs never see this directory: they get a read-only copy (snapshot.py).
"""
import codecs
import hashlib
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.paths import data_dir

_CHUNK = 1024 * 1024
GRACE_SECONDS = 3600  # an unreferenced blob younger than this may belong to a save that has not committed yet
_ID = re.compile(r"^[0-9a-f]{12}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


class FileTooLarge(ValueError):
    """The body is over the limit given (the router answers 413)."""


@dataclass
class Staged:
    """A body that was written to a temporary file and hashed. `place` consumes it; `discard` removes it when it is not used."""
    path: Path
    size: int
    sha256: str
    text: bool  # valid UTF-8 without NUL bytes: the editor can open it


def root() -> Path:
    return data_dir("workspace_files")


def _dir(file_id: str) -> Path:
    if not _ID.match(file_id):
        raise ValueError("not a file id")
    return root() / file_id[:2] / file_id


def blob_path(file_id: str, sha256: str) -> Path:
    if not _SHA.match(sha256):
        raise ValueError("not a content hash")
    return _dir(file_id) / sha256


def stage(source: BinaryIO | bytes, max_bytes: int) -> Staged:
    """Writes `source` to a private temporary file while hashing it and checking that it is text, never holding more than one chunk in memory. Raises FileTooLarge when
    the body is longer than `max_bytes` (nothing is left behind)."""
    incoming = root() / ".incoming"
    incoming.mkdir(mode=0o700, exist_ok=True)
    tmp = incoming / uuid.uuid4().hex
    digest, size, text = hashlib.sha256(), 0, True
    decoder = codecs.getincrementaldecoder("utf-8")()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            def take(chunk: bytes) -> None:
                nonlocal size, text
                size += len(chunk)
                if size > max_bytes:
                    raise FileTooLarge(f"a file can be at most {max_bytes // (1024 * 1024)} MiB")
                digest.update(chunk)
                out.write(chunk)
                if text and b"\0" in chunk:
                    text = False
                if text:
                    try:
                        decoder.decode(chunk)
                    except UnicodeDecodeError:
                        text = False

            if isinstance(source, bytes):
                for i in range(0, len(source), _CHUNK):
                    take(source[i:i + _CHUNK])
            else:
                while chunk := source.read(_CHUNK):
                    take(chunk)
            if text:
                try:
                    decoder.decode(b"", final=True)
                except UnicodeDecodeError:
                    text = False
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return Staged(tmp, size, digest.hexdigest(), text)


def discard(staged: Staged) -> None:
    staged.path.unlink(missing_ok=True)


def place(staged: Staged, file_id: str) -> Path:
    """Moves the staged body into the file's directory under its hash. A body that is already there is not written twice."""
    dest = blob_path(file_id, staged.sha256)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if dest.exists():
        discard(staged)
    else:
        os.replace(staged.path, dest)
    return dest


def open_blob(file_id: str, sha256: str) -> Path:
    """The path of the content; FileNotFoundError when it is not on disk."""
    p = blob_path(file_id, sha256)
    if not p.is_file():
        raise FileNotFoundError(p.name)
    return p


def read(file_id: str, sha256: str, limit: int | None = None) -> bytes:
    with open(open_blob(file_id, sha256), "rb") as f:
        return f.read() if limit is None else f.read(limit + 1)


def copy(src_id: str, sha256: str, dst_id: str) -> Path:
    """Gives `dst_id` the same content. A hard link when the file system allows (a blob is never written to, so both ids can share it), else a copy."""
    src = open_blob(src_id, sha256)
    dest = blob_path(dst_id, sha256)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.link(src, dest)
    except FileExistsError:
        pass
    except OSError:
        tmp = dest.with_name(f".{uuid.uuid4().hex}")
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    return dest


def prune(file_id: str, keep_sha256: str) -> None:
    """Removes every blob of the file except the one the row points at (called after a save committed)."""
    d = _dir(file_id)
    try:
        for p in d.iterdir():
            if p.name != keep_sha256:
                p.unlink(missing_ok=True)
    except FileNotFoundError:
        pass


def drop(file_ids: list[str]) -> None:
    """Removes the content of files that were deleted for good."""
    for fid in file_ids:
        shutil.rmtree(_dir(fid), ignore_errors=True)


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except FileNotFoundError:
        return float("inf")  # gone already: nothing to remove


def sweep(live: dict[str, str], *, now: float | None = None) -> int:
    """Removes what no row points at: directories of files that are gone, blobs a later save replaced, temporary files of uploads that died. Anything younger than
    `GRACE_SECONDS` stays (it may belong to a request that has not committed). `live` is file id -> sha256. Returns how many entries were removed; running it again removes none."""
    cutoff = (now if now is not None else time.time()) - GRACE_SECONDS
    removed = 0
    base = root()
    for shard in base.iterdir():
        if shard.name == ".incoming":
            for p in shard.iterdir():
                if _mtime(p) < cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
            continue
        if not shard.is_dir():
            continue
        for d in shard.iterdir():
            if not d.is_dir():
                continue
            keep = live.get(d.name)
            if keep is None:
                if _mtime(d) < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1
                continue
            for p in d.iterdir():
                if p.name != keep and _mtime(p) < cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
        try:
            shard.rmdir()
        except OSError:
            pass
    return removed
