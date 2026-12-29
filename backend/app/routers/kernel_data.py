# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Governed data access for code that runs in a sandbox: volume files and table rows through the API, as the person who ran the cell.

A sandboxed kernel (or job task) cannot read the warehouse or the volume directories on disk, so `dbutils.fs`, `open_volume()` and `table()` in the
kernel worker (`app/kernel/fsapi.py`) call these routes with the cell's credential (`X-Lakehouse-Kernel`, accepted on exactly the paths listed in
`auth.middleware.KERNEL_POSTS`). Nothing here has its own rules:

* Volumes: the same two checks as the catalog router's volume routes, in the same order (`_need` with READ VOLUME for list, read and stat, WRITE VOLUME
  for write, delete and mkdir, then `_require_volume`), so a person sees the same 403 and 404 answers as in the catalog UI, and remote Unity Catalog
  volumes resolve through `eng.volume_root` the same way.
* Tables: the SQL router's `execute`, so grants, column masks, row filters, read-only environments, query history and quotas apply unchanged.

Paths are `/Volumes/<catalog>/<schema>/<volume>/<path>`. Every request opens the volume directory and walks the path one component at a time with
`O_NOFOLLOW` and directory descriptors, so a `..`, an absolute path, a link planted inside the volume or a link swapped in between two steps cannot lead out
of it, and a link is never read, written through or listed as its target. Nothing is read or written outside the volume.

Size limits: a call carries at most MAX_CALL_BYTES (the API answers JSON bodies up to 32 MB and the sandbox bridge up to 16 MiB, and base64 adds a third),
so bigger files travel in chunks of one upload (`upload_id`, `offset`, `total`) and are committed once, whole, with an optional checksum. A file moved through
these routes is at most MAX_FILE_BYTES because the worker holds it in memory. A listing returns at most MAX_LIST entries.
"""
import base64
import binascii
import errno
import hashlib
import os
import shutil
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from app.engines import default_engine_name
from app.engines.base import quote_ident
from app.ops import quotas
from app.routers import catalog as catalog_router
from app.routers import sql as sql_router
from app.routers.settings import audit, current_principal, require
from app.stores import catalog as store

router = APIRouter(prefix="/api/kernel", tags=["kernel data"])

MAX_FILE_BYTES = 64 * 1024 * 1024  # one file through these routes (the worker keeps it in memory)
MAX_CALL_BYTES = 8 * 1024 * 1024  # decoded bytes in one request or response
MAX_LIST = 10_000
STAGE_PREFIX = ".kernel-upload-"  # a hidden file next to the target while chunks arrive; never listed
STAGE_MAX_AGE = 3600  # seconds after which a stage nobody finished is removed by the next write in that folder
_UPLOAD_ID = r"^[0-9a-f]{32}$"
_ROOT = "/Volumes"


# ---------- paths ----------

class PathBody(BaseModel):
    path: str = Field(max_length=4096)


class ReadBody(PathBody):
    offset: int = Field(0, ge=0)
    length: int = Field(MAX_CALL_BYTES, ge=1, le=MAX_CALL_BYTES)


class WriteBody(PathBody):
    """A whole file in `data` (base64), or one chunk of a file of `total` bytes. A chunked upload names itself with `upload_id` (32 hex characters chosen by the
    caller), places each chunk at `offset` and ends with `commit`, which moves the finished file into place (checked against `sha256` when given)."""
    data: str
    overwrite: bool = False
    upload_id: str | None = Field(None, pattern=_UPLOAD_ID)
    offset: int = Field(0, ge=0)
    total: int | None = Field(None, ge=0, le=MAX_FILE_BYTES)
    commit: bool = True
    sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _shape(self) -> "WriteBody":
        if self.upload_id is None and (self.total is not None or self.offset or not self.commit):
            raise ValueError("offset, total and commit belong to a chunked upload: give an upload_id")
        if self.upload_id is not None and self.total is None:
            raise ValueError("a chunked upload needs the total size of the file")
        return self


class DeleteBody(PathBody):
    recursive: bool = False


class TableBody(BaseModel):
    name: str = Field(min_length=1, max_length=1024)
    limit: int = Field(100_000, ge=1, le=100_000)
    columns: list[str] | None = Field(None, max_length=2000)


def _fail(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def _component(name: str, what: str) -> str:
    if not name or name in {".", ".."} or "\\" in name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name) or len(name.encode()) > 255:
        raise _fail(400, f"{what} names are at most 255 bytes and cannot be '.', '..' or contain backslashes or control characters")
    return name


def _parse(path: str) -> tuple[str, str, str, list[str]]:
    """(catalog, schema, volume, path inside the volume as components). `..` is refused wherever it appears; `.` and empty parts are dropped."""
    text = path.strip()
    if text.startswith("dbfs:"):
        text = text[len("dbfs:"):]
    parts = [x for x in text.split("/") if x not in ("", ".")]
    if len(parts) < 4 or parts[0] != _ROOT.strip("/") or not text.startswith("/"):
        raise _fail(400, f"use a path of the form {_ROOT}/<catalog>/<schema>/<volume>/<path>")
    if any(x == ".." for x in parts):
        raise _fail(400, "'..' is not allowed in a path")
    catalog, schema, volume, *inside = parts[1:]
    for label, value in (("catalog", catalog), ("schema", schema), ("volume", volume)):
        _component(value, label)
    return catalog, schema, volume, [_component(x, "file") for x in inside]


def _shown(catalog: str, schema: str, volume: str, inside: list[str]) -> str:
    return "/".join([_ROOT, catalog, schema, volume, *inside])


def _volume(p: dict, path: str, write: bool) -> tuple[Path, str, str, list[str]]:
    """(volume directory, volume fqn, the path as shown to the caller, components inside the volume) after the catalog router's own checks, in its order:
    the privilege first (403), then whether the volume exists (404)."""
    catalog, schema, volume, inside = _parse(path)
    eng = catalog_router._engine(None)
    fqn = f"{catalog}.{schema}.{volume}"
    if write:
        catalog_router._need(p, fqn, "CAN_EDIT", "WRITE VOLUME", "volume")
    else:
        catalog_router._need(p, fqn, "CAN_READ", "READ VOLUME", "volume")
    root = catalog_router._require_volume(eng, catalog, schema, volume)
    return root, fqn, _shown(catalog, schema, volume, inside), inside


# ---------- descriptor-relative file access ----------

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _is_link(name: str, dir_fd: int) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def _enter(dir_fd: int, name: str, create: bool, shown: str) -> int:
    """A descriptor for the directory `name` inside `dir_fd`, never through a link; created (with its parents, one step at a time) when `create`."""
    for attempt in (0, 1):
        try:
            return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
        except FileNotFoundError:
            if not create or attempt:
                raise _fail(404, f"{shown} does not exist in this volume")
            try:
                os.mkdir(name, 0o775, dir_fd=dir_fd)
            except FileExistsError:
                pass  # created between the two calls: open it on the second pass
        except OSError as e:
            if e.errno not in (errno.ELOOP, errno.ENOTDIR):
                raise
            if _is_link(name, dir_fd):
                raise _fail(400, f"{name} is a link; links inside a volume are never followed")
            raise _fail(409 if create else 400, f"{name} is a file, not a directory")
    raise AssertionError("unreachable")  # the loop returns or raises


@contextmanager
def _walk(root: Path, parts: list[str], shown: str, create: bool = False) -> Iterator[int]:
    """A descriptor for the directory at `parts` below the volume directory `root`, closed on exit. Every step refuses a link."""
    fds = [os.open(root.resolve(), _DIR_FLAGS)]
    try:
        for name in parts:
            fds.append(_enter(fds[-1], name, create, shown))
        yield fds[-1]
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _lstat(name: str, dir_fd: int) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _hash_fd(fd: int) -> str:
    h, offset = hashlib.sha256(), 0
    while chunk := os.pread(fd, 1024 * 1024, offset):
        h.update(chunk)
        offset += len(chunk)
    return h.hexdigest()


def _open_file(name: str, dir_fd: int, shown: str) -> int:
    """A read-only descriptor for a regular file, never through a link; a FIFO or device planted in a volume is refused instead of blocking the request."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except FileNotFoundError:
        raise _fail(404, f"{shown} does not exist in this volume")
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise _fail(400, f"{name} is a link; links inside a volume are never followed")
        raise
    mode = os.fstat(fd).st_mode
    if not stat.S_ISREG(mode):
        os.close(fd)
        raise _fail(400, f"{shown} is a directory, not a file" if stat.S_ISDIR(mode) else f"{shown} is not a regular file")
    return fd


def _decode(data: str) -> bytes:
    too_big = _fail(413, f"send at most {MAX_CALL_BYTES // 1024**2} MiB in one call; a longer file goes in chunks of one upload")
    if len(data) > MAX_CALL_BYTES * 4 // 3 + 16:  # before decoding, so an oversized call costs no memory
        raise too_big
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise _fail(400, "data is not valid base64")
    if len(raw) > MAX_CALL_BYTES:
        raise too_big
    return raw


def _modified_ms(st: os.stat_result) -> int:
    return int(st.st_mtime * 1000)


# ---------- routes: volumes ----------

@router.post("/volumes/list")
def volume_list(body: PathBody, p: dict = Depends(current_principal)):
    root, _, shown, inside = _volume(p, body.path, write=False)
    with _walk(root, inside, shown) as fd:
        entries, more = [], False
        with os.scandir(fd) as it:
            for entry in it:
                if entry.name.startswith(STAGE_PREFIX):
                    continue
                if len(entries) >= MAX_LIST:
                    more = True
                    break
                st = entry.stat(follow_symlinks=False)
                link, is_dir = stat.S_ISLNK(st.st_mode), stat.S_ISDIR(st.st_mode)
                entries.append({"name": entry.name, "is_dir": is_dir, "is_link": link, "size": None if is_dir or link else st.st_size, "modified_ms": _modified_ms(st)})
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower(), e["name"]))
    return {"path": shown, "entries": entries, "truncated": more}


@router.post("/volumes/stat")
def volume_stat(body: PathBody, p: dict = Depends(current_principal)):
    root, _, shown, inside = _volume(p, body.path, write=False)
    if not inside:
        with _walk(root, [], shown) as fd:
            st = os.fstat(fd)
        return {"path": shown, "is_dir": True, "size": None, "modified_ms": _modified_ms(st)}
    with _walk(root, inside[:-1], shown) as fd:
        st = _lstat(inside[-1], fd)
        if st is None:
            raise _fail(404, f"{shown} does not exist in this volume")
        if stat.S_ISLNK(st.st_mode):
            raise _fail(400, f"{inside[-1]} is a link; links inside a volume are never followed")
    is_dir = stat.S_ISDIR(st.st_mode)
    return {"path": shown, "is_dir": is_dir, "size": None if is_dir else st.st_size, "modified_ms": _modified_ms(st)}


@router.post("/volumes/read")
def volume_read(body: ReadBody, p: dict = Depends(current_principal)):
    root, _, shown, inside = _volume(p, body.path, write=False)
    if not inside:
        raise _fail(400, f"{shown} is a directory, not a file")
    with _walk(root, inside[:-1], shown) as parent:
        fd = _open_file(inside[-1], parent, shown)
    try:
        size = os.fstat(fd).st_size
        data = os.pread(fd, body.length, body.offset)
    finally:
        os.close(fd)
    return {"path": shown, "size": size, "offset": body.offset, "data": base64.b64encode(data).decode("ascii"), "eof": body.offset + len(data) >= size}


def _sweep_stale(dir_fd: int) -> None:
    """Remove uploads that were started and never finished (the kernel died mid-way) from this folder."""
    cutoff, seen = time.time() - STAGE_MAX_AGE, 0
    with os.scandir(dir_fd) as it:
        for entry in it:
            seen += 1
            if seen > MAX_LIST:
                return
            if entry.name.startswith(STAGE_PREFIX):
                st = entry.stat(follow_symlinks=False)
                if st.st_mtime < cutoff and stat.S_ISREG(st.st_mode):
                    try:
                        os.unlink(entry.name, dir_fd=dir_fd)
                    except FileNotFoundError:
                        pass


def _put_bytes(fd: int, data: bytes, offset: int) -> None:
    done = 0
    while done < len(data):
        done += os.pwrite(fd, data[done:], offset + done)


def _commit(dir_fd: int, stage: str, name: str, shown: str, overwrite: bool, expect: str | None) -> bool:
    """Move the finished stage to `name`. False when the target already holds exactly these bytes (a retry, or the same data written again): nothing changes
    and it succeeds whatever `overwrite` says. A different existing file needs `overwrite`; the move is one rename, so a reader never sees half a file."""
    sfd = os.open(stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        digest, size = _hash_fd(sfd), os.fstat(sfd).st_size
    finally:
        os.close(sfd)
    if expect is not None and digest != expect:
        raise _fail(400, f"the bytes received do not match the checksum sent for {shown}; send the file again")
    current = _lstat(name, dir_fd)
    if current is not None:
        if stat.S_ISDIR(current.st_mode):
            raise _fail(409, f"{shown} is a directory; choose another file name")
        if stat.S_ISLNK(current.st_mode):
            raise _fail(400, f"{name} is a link; a link is never written through")
        if current.st_size == size:
            tfd = _open_file(name, dir_fd, shown)
            try:
                if _hash_fd(tfd) == digest:
                    return False
            finally:
                os.close(tfd)
        if not overwrite:
            raise _fail(409, f"{shown} already exists; pass overwrite=True to replace it")
        os.rename(stage, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        return True
    try:
        os.link(stage, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)  # refuses an existing name, so two writers cannot both create it
    except FileExistsError:
        raise _fail(409, f"{shown} already exists; pass overwrite=True to replace it")
    os.unlink(stage, dir_fd=dir_fd)
    return True


@router.post("/volumes/write")
def volume_write(body: WriteBody, p: dict = Depends(current_principal)):
    root, fqn, shown, inside = _volume(p, body.path, write=True)
    if not inside:
        raise _fail(400, "give a file name after the volume")
    raw = _decode(body.data)
    whole = body.upload_id is None
    total = len(raw) if whole else body.total
    if body.offset + len(raw) > total:
        raise _fail(400, "the chunk runs past the total size announced for the file")
    quotas.check_storage(len(raw))
    name = inside[-1]
    stage = STAGE_PREFIX + (uuid.uuid4().hex if whole else body.upload_id)
    with _walk(root, inside[:-1], shown, create=True) as fd:
        existing = _lstat(name, fd)
        if existing is not None and stat.S_ISDIR(existing.st_mode):
            raise _fail(409, f"{shown} is a directory; choose another file name")
        if body.offset == 0:
            _sweep_stale(fd)
        sfd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o664, dir_fd=fd)
        try:
            _put_bytes(sfd, raw, body.offset)
            staged = os.fstat(sfd).st_size
        finally:
            os.close(sfd)
        if not body.commit:
            return {"path": shown, "size": staged, "committed": False, "changed": False}
        try:
            if staged != total:
                raise _fail(409, f"the upload of {shown} is incomplete: {staged} of {total} bytes received")
            changed = _commit(fd, stage, name, shown, body.overwrite, body.sha256)
        finally:
            try:
                os.unlink(stage, dir_fd=fd)
            except FileNotFoundError:
                pass
    if changed:
        store.add_event(fqn, "UPLOAD FILE", p["username"], "/".join(inside))
        audit(p, "volume.file.write", "volume", fqn, fqn.rsplit(".", 1)[-1], {"path": shown, "bytes": total, "via": "kernel"})
    return {"path": shown, "size": total, "committed": True, "changed": changed}


@router.post("/volumes/mkdir")
def volume_mkdir(body: PathBody, p: dict = Depends(current_principal)):
    root, _, shown, inside = _volume(p, body.path, write=True)
    if not inside:
        raise _fail(400, "give a directory name after the volume")
    with _walk(root, inside[:-1], shown, create=True) as fd:
        existing = _lstat(inside[-1], fd)
        if existing is not None:
            if stat.S_ISDIR(existing.st_mode):
                return {"path": shown, "created": False}
            raise _fail(409, f"{shown} cannot be created: a file is in the way")
        try:
            os.mkdir(inside[-1], 0o775, dir_fd=fd)
        except FileExistsError:
            return {"path": shown, "created": False}  # made by a concurrent call: the directory is there, which is what was asked
    return {"path": shown, "created": True}


@router.post("/volumes/delete")
def volume_delete(body: DeleteBody, p: dict = Depends(current_principal)):
    root, fqn, shown, inside = _volume(p, body.path, write=True)
    if not inside:
        raise _fail(400, "the volume itself is dropped with DROP VOLUME, not deleted as a path")
    name = inside[-1]
    with _walk(root, inside[:-1], shown) as fd:
        st = _lstat(name, fd)
        if st is None:
            raise _fail(404, f"{shown} does not exist in this volume")
        if stat.S_ISDIR(st.st_mode):
            if body.recursive:
                shutil.rmtree(name, dir_fd=fd)
            else:
                try:
                    os.rmdir(name, dir_fd=fd)
                except OSError as e:
                    if e.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        raise _fail(409, f"{shown} is not empty; delete with recurse=True to remove it and everything in it")
                    raise
        else:
            os.unlink(name, dir_fd=fd)  # a link is removed itself, never its target
    store.add_event(fqn, "DELETE FILE", p["username"], "/".join(inside))
    audit(p, "volume.file.delete", "volume", fqn, fqn.rsplit(".", 1)[-1], {"path": shown, "recursive": body.recursive, "via": "kernel"})
    return {"path": shown, "deleted": True}


# ---------- routes: tables ----------

@router.post("/tables/read")
def table_read(body: TableBody, p: dict = Depends(current_principal)):
    """The rows of a table for `table("catalog.schema.table")` in a sandboxed notebook: a `select` run by the SQL router's own `execute`, so grants, column
    masks, row filters, read-only environments, quotas and the query history behave exactly as for `sql()`."""
    require("sql.execute")(p)
    parts = body.name.strip().split(".")
    if not 1 <= len(parts) <= 3 or any(not x or any(ord(ch) < 32 or ord(ch) == 127 for ch in x) for x in parts):
        raise _fail(400, "name the table as table, schema.table or catalog.schema.table")
    engine = default_engine_name()
    columns = "*" if body.columns is None else ", ".join(quote_ident(c, engine) for c in body.columns)
    if body.columns is not None and (not body.columns or any(not c or any(ord(ch) < 32 or ord(ch) == 127 for ch in c) for c in body.columns)):
        raise _fail(400, "columns must be a list of column names")
    statement = f"select {columns} from {'.'.join(quote_ident(x, engine) for x in parts)}"
    request = sql_router.SqlRequest(statement=statement, row_limit=body.limit, source="Notebook table()")
    return sql_router.execute(request, p)
