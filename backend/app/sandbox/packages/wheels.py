# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The wheel cache: wheel files an administrator uploaded (`<data dir>/sandbox/wheels/`).

Offline mode installs only from here (`pip --no-index --find-links`), so this is how private and pre-approved packages reach a server that may not talk to an index at
all. A file is stored under its own wheel file name (an upload with the same name replaces it), its sha256 is recorded in `.wheels.json` next to it, and only an
administrator can add or remove one. The folder is read-only inside the sandbox.
"""
import hashlib
import json
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from packaging.utils import InvalidWheelFilename, parse_wheel_filename

from app.paths import data_dir
from app.sandbox import store

MAX_WHEEL_BYTES = 500 * 1024 * 1024
MAX_WHEELS = 500
INDEX = ".wheels.json"
_NAME = re.compile(r"^[A-Za-z0-9_.+!-]{1,200}\.whl$")
_lock = threading.Lock()


class WheelError(ValueError):
    """An upload or delete that cannot be done; the text is plain and safe to show."""


class TooLarge(WheelError):
    pass


class Missing(WheelError):
    pass


def directory() -> Path:
    return data_dir("sandbox") / "wheels"


def _index() -> dict[str, dict[str, Any]]:
    try:
        parsed = json.loads((directory() / INDEX).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def listing() -> list[dict[str, Any]]:
    """[{name, size, sha256, uploaded_at}] for every wheel on disk, by name. A file put there by hand is listed with its hash computed."""
    root = directory()
    if not root.is_dir():
        return []
    with _lock:
        recorded = _index()
        out, changed = [], False
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            if not _NAME.match(entry.name) or entry.is_symlink() or not entry.is_file():
                continue
            st = entry.stat()
            info = recorded.get(entry.name)
            if not info or info.get("size") != st.st_size or info.get("mtime") != st.st_mtime_ns:
                info = {"size": st.st_size, "mtime": st.st_mtime_ns, "sha256": _sha256(entry), "uploaded_at": _iso(st.st_mtime)}
                recorded[entry.name] = info
                changed = True
            out.append({"name": entry.name, "size": st.st_size, "sha256": info["sha256"], "uploaded_at": info["uploaded_at"]})
        stale = [n for n in recorded if n not in {o["name"] for o in out}]
        for n in stale:
            del recorded[n]
        if changed or stale:
            store.write_json(root / INDEX, recorded)
    return out


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def digest() -> str:
    """One hash over every wheel's name and content hash: part of the cache key of an offline environment."""
    h = hashlib.sha256()
    for w in listing():
        h.update(f"{w['name']}\0{w['sha256']}\n".encode())
    return h.hexdigest()


def check_name(name: Any) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise WheelError("The file name must look like name-1.0-py3-none-any.whl (letters, digits and . _ + ! - only).")
    try:
        parse_wheel_filename(name)
    except InvalidWheelFilename:
        raise WheelError("The file name is not a wheel name. Expected name-version-pythontag-abitag-platformtag.whl") from None
    return name


def add(name: str, source: BinaryIO) -> dict[str, Any]:
    """Store the wheel read from `source` under `name`. WheelError for a bad name or a file that is not a wheel, TooLarge past the cap."""
    check_name(name)
    root = directory()
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f".upload-{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}.tmp"
    size = 0
    h = hashlib.sha256()
    try:
        with tmp.open("wb") as out:
            while block := source.read(1024 * 1024):
                size += len(block)
                if size > MAX_WHEEL_BYTES:
                    raise TooLarge(f"The wheel is larger than {MAX_WHEEL_BYTES // (1024 * 1024)} MB.")
                h.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        if size == 0:
            raise WheelError("The file is empty.")
        _validate_zip(tmp)
        with _lock:
            if not (root / name).exists() and len(listing_names(root)) >= MAX_WHEELS:
                raise WheelError(f"The wheel cache holds at most {MAX_WHEELS} files; delete some first.")
            os.replace(tmp, root / name)
            recorded = _index()
            st = (root / name).stat()
            recorded[name] = {"size": st.st_size, "mtime": st.st_mtime_ns, "sha256": h.hexdigest(), "uploaded_at": _iso(time.time())}
            store.write_json(root / INDEX, recorded)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return {"name": name, "size": size, "sha256": h.hexdigest(), "uploaded_at": recorded[name]["uploaded_at"]}


def listing_names(root: Path) -> list[str]:
    return [e.name for e in root.iterdir() if _NAME.match(e.name) and e.is_file()]


def _validate_zip(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
    except (zipfile.BadZipFile, OSError):
        raise WheelError("The file is not a valid wheel (it is not a zip archive).") from None
    if not any(n.split("/")[0].endswith(".dist-info") and n.endswith("/METADATA") for n in names):
        raise WheelError("The file is not a valid wheel: it has no .dist-info/METADATA.")
    if any(n.startswith("/") or ".." in Path(n).parts for n in names):
        raise WheelError("The wheel contains a file path that points outside the package, so it was not stored.")


def remove(name: str) -> None:
    """Delete a wheel. Missing when it is not in the cache."""
    check_name(name)
    root = directory()
    with _lock:
        target = root / name
        if not target.is_file() or target.is_symlink():
            raise Missing(f"There is no wheel named {name} in the cache.")
        target.unlink()
        recorded = _index()
        if recorded.pop(name, None) is not None:
            store.write_json(root / INDEX, recorded)
