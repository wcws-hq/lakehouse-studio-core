# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Content-addressed storage of original documents and of other bulky artifacts (parsed models, classifier files), optionally encrypted at rest.

Layout under `data_dir("docintel")`: `blobs/<first two hex of sha256>/<sha256>` (plain) or `<sha256>.enc` (encrypted). Equal files are stored once; a blob is
removed only when no document row refers to it. Encryption uses the environment's Fernet key (`Vault("docintel")`, `data/docintel/secret.key`, mode 600) in
4 MB frames (`DIE1` magic, then `<4-byte length><token>` frames), so a large file is never held in memory twice. Everything is written to a temp file and
renamed, so a crash never leaves a half-written blob under its final name.
"""
import hashlib
import os
import re
import shutil
import struct
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

from app.docintel.errors import DocIntelError
from app.git.vault import Vault, VaultError
from app.stores import docintel as store

MAGIC = b"DIE1"
FRAME = 4 * 1024 * 1024
_vault = Vault("docintel")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


MAX_NAME_BYTES = 150


def safe_name(name: str | None) -> str:
    """A file name that is safe to show and to use as a scratch file name: the last component of a POSIX or Windows path, control characters and text-direction overrides
    (which make `report\u202egpj.exe` read as `reportexe.jpg`) replaced, at most `MAX_NAME_BYTES` bytes of UTF-8 (a file system refuses 255 bytes or more) with the
    extension kept. Never empty."""
    base = re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "_", re.split(r"[\\/]", name or "")[-1]).strip(" .")
    if len(base.encode()) > MAX_NAME_BYTES:
        stem, dot, ext = base.rpartition(".")
        if dot and len(ext.encode()) <= 11:
            ext = "." + ext
        else:
            stem, ext = base, ""
        base = stem.encode()[:MAX_NAME_BYTES - len(ext.encode())].decode(errors="ignore") + ext
    return base or "document"


def rel_path(sha: str, encrypted: bool) -> str:
    return f"blobs/{sha[:2]}/{sha}{'.enc' if encrypted else ''}"


def _encrypt_to(src: BinaryIO, dst: BinaryIO) -> None:
    dst.write(MAGIC)
    for chunk in iter(lambda: src.read(FRAME), b""):
        token = _vault.encrypt_bytes(chunk)
        dst.write(struct.pack(">I", len(token)))
        dst.write(token)


def _decrypt_to(src: BinaryIO, dst: BinaryIO) -> None:
    if src.read(4) != MAGIC:
        raise DocIntelError("corrupt_file", "The stored file is not in the expected encrypted format")
    while True:
        head = src.read(4)
        if not head:
            return
        (n,) = struct.unpack(">I", head)
        try:
            dst.write(_vault.decrypt_bytes(src.read(n)))
        except VaultError as e:
            raise DocIntelError("internal", str(e)) from e


def put_file(src: Path, sha: str, encrypt: bool) -> str:
    """Stores the file `src` under its hash; returns the relative path. A blob that already exists (in either form) is reused as it is."""
    for enc in (encrypt, not encrypt):
        existing = store.root() / rel_path(sha, enc)
        if existing.exists():
            return rel_path(sha, enc)
    rel = rel_path(sha, encrypt)
    dst = store.root() / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            if encrypt:
                _encrypt_to(inp, out)
            else:
                shutil.copyfileobj(inp, out, 1 << 20)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return rel


def put_bytes(data: bytes, encrypt: bool) -> tuple[str, str]:
    """(sha256, relative path)."""
    sha = sha256_bytes(data)
    with tempfile.NamedTemporaryFile(prefix="di-", dir=_tmp_root(), delete=False) as f:
        f.write(data)
        tmp = Path(f.name)
    try:
        return sha, put_file(tmp, sha, encrypt)
    finally:
        tmp.unlink(missing_ok=True)


def _tmp_root() -> Path:
    p = store.root() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextmanager
def scratch(prefix: str = "di-") -> Iterator[Path]:
    """A private temporary directory under the Document Intelligence folder (same disk as the data, removed afterwards)."""
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=_tmp_root()))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@contextmanager
def open_path(rel: str, encrypted: bool, name: str = "document") -> Iterator[Path]:
    """A readable plaintext path named like the document: a symlink to a plain blob (read-only use) or a decrypted scratch copy of an encrypted one; removed afterwards."""
    src = store.abs_path(rel)
    if src is None or not src.exists():
        raise DocIntelError("not_found", "The stored file is gone (it may have been purged)")
    with scratch() as d:  # the readable path carries the document's own file name (extension), which some readers use to choose a format
        out = d / safe_name(name)
        if encrypted:
            with src.open("rb") as inp, out.open("wb") as dst:
                _decrypt_to(inp, dst)
            os.chmod(out, 0o600)
        else:
            out.symlink_to(src)
        yield out


def read_bytes(rel: str, encrypted: bool) -> bytes:
    with open_path(rel, encrypted) as p:
        return p.read_bytes()


def put_text(text: str, rel: str, encrypt: bool) -> None:
    """Writes a text artifact (a parsed model's JSON) at `rel` relative to the Document Intelligence folder, atomically, encrypted when asked."""
    dst = store.root() / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as out:
            if encrypt:
                import io
                _encrypt_to(io.BytesIO(data), out)
            else:
                out.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_text(rel: str, encrypted: bool) -> str:
    p = store.abs_path(rel)
    if p is None or not p.exists():
        raise DocIntelError("not_found", "The stored artifact is gone (it may have been purged)")
    if not encrypted:
        return p.read_text("utf-8")
    import io
    out = io.BytesIO()
    with p.open("rb") as inp:
        _decrypt_to(inp, out)  # type: ignore[arg-type]
    return out.getvalue().decode("utf-8")


def delete_blob(sha: str, exclude_document: str | None = None) -> bool:
    """Removes the blob of `sha` unless another document row still uses it. Returns whether a file was removed."""
    if store.blob_referenced(sha, exclude_document):
        return False
    removed = False
    for enc in (False, True):
        p = store.root() / rel_path(sha, enc)
        if p.exists():
            _shred(p)
            removed = True
    return removed


def _shred(p: Path) -> None:
    """Overwrite with zeros then unlink (best effort: copy-on-write disks may keep old blocks; encrypted storage is the real protection)."""
    try:
        size = p.stat().st_size
        with p.open("r+b") as f:
            f.write(b"\0" * min(size, 64 * 1024 * 1024))
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    p.unlink(missing_ok=True)


def delete_tree(rel: str) -> None:
    p = store.abs_path(rel)
    if p is not None and p.exists():
        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else _shred(p)


def total_bytes() -> int:
    n = 0
    for dirpath, _, names in os.walk(store.root()):
        for name in names:
            try:
                n += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return n
