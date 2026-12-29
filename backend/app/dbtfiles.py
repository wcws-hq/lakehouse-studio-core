# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The files of this environment's dbt project that the dbt editor may read, create, change and delete.

Only ordinary project files are reachable: SQL, YAML and Markdown under `models/`, CSV under `seeds/`, SQL under `macros/`, SQL and YAML under `tests/` and
`snapshots/`. `dbt_project.yml`, the profile, `target/`, `logs/`, `dbt_packages/`, hidden names and anything else are refused. A path is checked name by name
(no `..`, no absolute path, no backslash, no hidden or reserved folder, a fixed alphabet and length) and every folder and file that exists on the way is checked for
being a link, so a link planted in the project cannot lead the editor out of it. A write is a temporary file in the same folder renamed over the target, under an
exclusive lock on the project folder (held across processes), and it needs the etag of the content the editor opened: a file that changed since answers 409.
"""
import fcntl
import hashlib
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app import dbtmeta

MAX_BYTES = 1024 * 1024  # a project file is text people read and review; a larger one belongs in a seed loaded by other means
MAX_DEPTH = 6  # folders below `models/` and the rest
MAX_PATH = 200
MAX_FILES = 5000

FOLDERS: dict[str, frozenset[str]] = {
    "models": frozenset({".sql", ".yml", ".yaml", ".md"}),
    "seeds": frozenset({".csv"}),
    "macros": frozenset({".sql"}),
    "tests": frozenset({".sql", ".yml", ".yaml"}),
    "snapshots": frozenset({".sql", ".yml", ".yaml"}),
}
_RESERVED = {"target", "logs", "dbt_packages", "dbt_modules"}
_FOLDER_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,62}")
_CODE_STEM = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")  # SQL and CSV files name a model, seed or macro: a valid SQL identifier
_DOC_STEM = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}")
IDENTIFIER = _CODE_STEM


class FileProblem(Exception):
    """A request the editor refuses; `status` is the HTTP status and the message is meant for the person."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _root() -> Path:
    return Path(os.path.realpath(dbtmeta.DBT_DIR))


def normalize(rel: str) -> str:
    """The project-relative path in its canonical form, or FileProblem(422) saying what is wrong with it."""
    if not isinstance(rel, str) or not rel.strip():
        raise FileProblem(422, "Give the path of a project file, for example models/staging/stg_orders.sql.")
    if len(rel) > MAX_PATH:
        raise FileProblem(422, f"The path is longer than {MAX_PATH} characters.")
    if "\x00" in rel or "\\" in rel or rel.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", rel):
        raise FileProblem(422, "The path must be relative to the project and use '/' between folders.")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise FileProblem(422, "The path cannot contain empty parts, '.' or '..'.")
    if len(parts) < 2 or len(parts) > MAX_DEPTH + 1:
        raise FileProblem(422, f"The path must name a file inside one of {', '.join(FOLDERS)} (at most {MAX_DEPTH} levels deep).")
    top = parts[0]
    if top not in FOLDERS:
        raise FileProblem(422, f"Files can be edited under {', '.join(FOLDERS)} only, not under '{top}'.")
    for p in parts[1:-1]:
        if p in _RESERVED or p.startswith(".") or not _FOLDER_NAME.fullmatch(p):
            raise FileProblem(422, f"The folder name '{p}' is not allowed: use letters, digits, '_' and '-', starting with a letter, digit or '_'.")
    name = parts[-1]
    stem, dot, ext = name.rpartition(".")
    ext = f".{ext.lower()}"
    if not dot or ext not in FOLDERS[top]:
        raise FileProblem(422, f"A file under {top}/ must end in {', '.join(sorted(FOLDERS[top]))}.")
    rule = _DOC_STEM if ext in (".yml", ".yaml", ".md") else _CODE_STEM
    if not rule.fullmatch(stem):
        what = "letters, digits and '_', starting with a letter or '_' (it becomes the name dbt uses)" if rule is _CODE_STEM else "letters, digits, '_', '-' and '.'"
        raise FileProblem(422, f"The file name '{name}' is not allowed: use {what}.")
    return "/".join(parts[:-1] + [f"{stem}{ext}"])


def etag_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


def _locate(rel: str) -> Path:
    """The absolute path of `rel`, refusing a link at any level that exists. The project folder itself may be a link (environments are mounted that way)."""
    root = _root()
    cur = root
    for part in rel.split("/"):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(st.st_mode):
            raise FileProblem(422, f"'{rel}' goes through a link, which the editor does not follow.")
    return root / rel


@contextmanager
def _locked() -> Iterator[None]:
    """Exclusive lock on the project folder (an flock on its descriptor), so two requests, in this process or another, never interleave their check and rename."""
    fd = os.open(_root(), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing releases the lock


def _read_bytes(path: Path, rel: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        raise FileProblem(404, f"{rel} does not exist.") from None
    except OSError as e:
        raise FileProblem(422, f"{rel} cannot be opened: {e.strerror}.") from None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise FileProblem(422, f"{rel} is not a regular file.")
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise FileProblem(413, f"{rel} is larger than {MAX_BYTES // 1024} KiB, which is the most the editor opens.")
    return data


def _text(data: bytes, rel: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise FileProblem(415, f"{rel} is not UTF-8 text, so the editor cannot open it.") from None


def _describe(rel: str, data: bytes, path: Path) -> dict[str, Any]:
    return {"path": rel, "folder": rel.split("/", 1)[0], "size": len(data), "etag": etag_of(data), "modified": int(path.stat().st_mtime * 1000)}


def read(rel: str) -> dict[str, Any]:
    rel = normalize(rel)
    path = _locate(rel)
    data = _read_bytes(path, rel)
    return {**_describe(rel, data, path), "content": _text(data, rel)}


def list_files() -> list[dict[str, Any]]:
    """Every editable file of the project, sorted by path (path, folder, size, modified in epoch milliseconds). Links, hidden and reserved folders are not followed."""
    root = _root()
    out: list[dict[str, Any]] = []

    def walk(rel: str, depth: int) -> None:
        if depth > MAX_DEPTH or len(out) >= MAX_FILES:
            return
        try:
            entries = sorted(os.scandir(root / rel), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            child = f"{rel}/{e.name}"
            if e.is_symlink() or e.name.startswith(".") or e.name in _RESERVED:
                continue
            if e.is_dir(follow_symlinks=False):
                walk(child, depth + 1)
            elif e.is_file(follow_symlinks=False):
                try:
                    normalize(child)
                except FileProblem:
                    continue
                st = e.stat(follow_symlinks=False)
                if len(out) < MAX_FILES:
                    out.append({"path": child, "folder": child.split("/", 1)[0], "size": st.st_size, "modified": int(st.st_mtime * 1000)})

    for top in FOLDERS:
        if (root / top).is_dir() and not (root / top).is_symlink():
            walk(top, 1)
    return sorted(out, key=lambda f: f["path"])


def _duplicate_name(rel: str) -> str | None:
    """The path of another model or seed file with the same name: dbt's `ref()` needs model, seed and snapshot names to be unique in the project."""
    top, _, name = rel.partition("/")
    stem, ext = os.path.splitext(name.rsplit("/", 1)[-1])
    if not ((top == "models" and ext == ".sql") or (top == "seeds" and ext == ".csv")):
        return None
    for folder, wanted in (("models", ".sql"), ("seeds", ".csv")):
        base = _root() / folder
        for dirpath, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _RESERVED]
            for f in files:
                s, e = os.path.splitext(f)
                other = f"{folder}/{os.path.relpath(os.path.join(dirpath, f), base)}"
                if e.lower() == wanted and s.lower() == stem.lower() and other.lower() != rel.lower():
                    return other
    return None


def _check_content(rel: str, content: Any) -> bytes:
    if not isinstance(content, str):
        raise FileProblem(422, "The content must be text.")
    if "\x00" in content:
        raise FileProblem(422, "The content contains a NUL character, which a project file cannot hold.")
    data = content.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise FileProblem(413, f"{rel} would be {len(data) // 1024} KiB. The editor writes files up to {MAX_BYTES // 1024} KiB.")
    return data


def _replace(path: Path, data: bytes, mode: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".lh-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def create(rel: str, content: str) -> dict[str, Any]:
    """Create a new file; 409 when the name is taken (in any letter case) or another model or seed already has it."""
    rel = normalize(rel)
    data = _check_content(rel, content)
    with _locked():
        path = _locate(rel)
        if path.parent.exists():
            for sibling in os.listdir(path.parent):
                if sibling.lower() == path.name.lower():
                    raise FileProblem(409, f"{rel.rsplit('/', 1)[0]}/{sibling} already exists. Open it to edit it, or choose another name.")
        other = _duplicate_name(rel)
        if other:
            raise FileProblem(409, f"dbt model and seed names must be unique and {other} already has the name '{Path(rel).stem}'. Choose another name.")
        path.parent.mkdir(parents=True, exist_ok=True)
        _replace(path, data, 0o644)
        return {**_describe(rel, data, path), "changed": True}


def update(rel: str, content: str, etag: str) -> dict[str, Any]:
    """Replace the content of an existing file that still has the content `etag` stands for; 409 when it changed, 404 when it is gone."""
    rel = normalize(rel)
    data = _check_content(rel, content)
    with _locked():
        path = _locate(rel)
        current = _read_bytes(path, rel)
        if etag_of(current) != etag:
            raise FileProblem(409, f"{rel} was changed by someone else after you opened it, so nothing was saved. Reload it to see their version.")
        if current == data:
            return {**_describe(rel, data, path), "changed": False}
        _replace(path, data, stat.S_IMODE(path.stat().st_mode) or 0o644)
        return {**_describe(rel, data, path), "changed": True}


def delete(rel: str, etag: str) -> None:
    """Delete a file that still has the content `etag` stands for, and the folders it leaves empty (never the top folders)."""
    rel = normalize(rel)
    with _locked():
        path = _locate(rel)
        if etag_of(_read_bytes(path, rel)) != etag:
            raise FileProblem(409, f"{rel} was changed by someone else after you opened it, so it was not deleted. Reload it first.")
        os.unlink(path)
        parent, top = path.parent, _root() / rel.split("/", 1)[0]
        while parent != top and parent.is_relative_to(top):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


def refresh() -> str | None:
    """Re-parse the project now so the explorer, lineage and docs show what was just written. Returns dbt's message when the project does not parse, else None.
    The write itself stands either way: a half-written model is a normal state of editing."""
    try:
        dbtmeta.load_graph(force=True)
    except dbtmeta.ManifestError as e:
        return str(e)
    return None
