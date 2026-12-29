# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The environment cache: one `pip --target` directory per distinct requirement set, shared by everyone who asks for the same set.

    <data dir>/sandbox/pkgenvs/<key>/        site/ (what goes on PYTHONPATH, read-only for the code that uses it), meta.json, pip.log
    <data dir>/sandbox/pkgenvs/.locks/<key>  a lock file: one process builds a given key at a time
    <data dir>/sandbox/pkgenvs/.build-*/     a build in progress; renamed to <key> only after pip and the policy checks passed

The key is the sha256 of the canonical requirement set (sorted, hashes included), the Python version, the platform tag and the parts of the package policy that change what
a set resolves to (index, source builds, offline mode and then the wheel cache's content). The same set asked twice is a cache hit and runs nothing. Two callers
asking for the same new set at once build it once: the second waits on the lock and then finds the finished environment. A build that fails leaves nothing behind.

`hold(key, holder)` marks an environment as in use by a live kernel or app; eviction (least recently used first, above `max_envs`) never removes a held one.
"""
import fcntl
import hashlib
import json
import logging
import os
import secrets
import sys
import sysconfig
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from app import sandbox
from app.paths import data_dir

log = logging.getLogger("lakehouse.sandbox")

META = "meta.json"
LOCK_POLL = 0.2
STALE_BUILD_SECONDS = 4 * 3600.0

_holds: dict[str, set[str]] = {}  # key -> holders
_holds_lock = threading.Lock()


@dataclass(frozen=True)
class Env:
    key: str
    path: Path

    @property
    def site(self) -> Path:
        return self.path / "site"


def base() -> Path:
    return data_dir("sandbox") / "pkgenvs"


def platform_tag() -> str:
    return f"py{sys.version_info.major}{sys.version_info.minor}-{sysconfig.get_platform()}"


def key_for(canonical: str, fingerprint: str, extra: str = "") -> str:
    """The cache key of a canonical requirement set under a policy fingerprint (see policy.fingerprint)."""
    payload = "\n".join([canonical, f"python={sys.version_info.major}.{sys.version_info.minor}", f"platform={platform_tag()}", fingerprint, extra])
    return hashlib.sha256(payload.encode()).hexdigest()


def _meta(path: Path) -> dict[str, Any] | None:
    try:
        parsed = json.loads((path / META).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def lookup(key: str) -> Env | None:
    """The finished environment for `key`, marked as just used, or None."""
    path = base() / key
    meta = _meta(path)
    if meta is None or not (path / "site").is_dir():
        return None
    meta["last_used"] = time.time()
    try:
        _write_meta(path, meta)
    except OSError:
        pass
    return Env(key, path)


def _write_meta(path: Path, meta: dict[str, Any]) -> None:
    tmp = path / f".{META}.{os.getpid()}.{threading.get_ident()}"
    tmp.write_text(json.dumps(meta, indent=2, sort_keys=True), "utf-8")
    os.replace(tmp, path / META)


@contextmanager
def build_lock(key: str, cancelled: Callable[[], bool] = lambda: False) -> Iterator[None]:
    """Hold the build lock of `key`. Waits for another builder, checking `cancelled` while it waits (the caller then gets a Cancelled)."""
    locks = base() / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    fd = os.open(locks / key, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if cancelled():
                    raise InterruptedError("Cancelled while waiting for another install of the same packages") from None
                time.sleep(LOCK_POLL)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def new_build_dir(key: str) -> Path:
    """A fresh directory for a build of `key`, made with the sandbox group's access (the pip process writes into it)."""
    root = base()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f".build-{key[:12]}-{secrets.token_hex(3)}"
    path.mkdir()
    (path / "site").mkdir()
    return path


def commit(build: Path, key: str, meta: dict[str, Any]) -> Env:
    """Publish a finished build as the environment for `key` (atomic rename). The caller holds the build lock, so nothing else is publishing this key."""
    now = time.time()
    _write_meta(build, {**meta, "key": key, "created": now, "last_used": now})
    target = base() / key
    if target.exists():  # a damaged or half-removed environment from an earlier run: replace it
        sandbox.remove_tree(target)
    os.rename(build, target)
    return Env(key, target)


def discard(build: Path) -> None:
    sandbox.remove_tree(build)


# ---------------------------------------------------------------- use by live code

def hold(key: str, holder: str) -> None:
    with _holds_lock:
        _holds.setdefault(key, set()).add(holder)


def release(holder: str) -> None:
    """Forget every hold of `holder` (its kernel or app ended)."""
    with _holds_lock:
        for key in list(_holds):
            _holds[key].discard(holder)
            if not _holds[key]:
                del _holds[key]


def held() -> set[str]:
    with _holds_lock:
        return set(_holds)


# ---------------------------------------------------------------- housekeeping

def _size(path: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def listing() -> list[dict[str, Any]]:
    """[{key, last_used, created, bytes}] of every finished environment."""
    root = base()
    out: list[dict[str, Any]] = []
    if not root.is_dir():
        return out
    for entry in root.iterdir():
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        meta = _meta(entry)
        if meta is None:
            continue
        out.append({"key": entry.name, "last_used": float(meta.get("last_used") or 0), "created": float(meta.get("created") or 0), "bytes": int(meta.get("size") or _size(entry))})
    return out


def stats() -> dict[str, int]:
    envs = listing()
    return {"count": len(envs), "bytes": sum(e["bytes"] for e in envs)}


def evict(max_envs: int) -> list[str]:
    """Remove the least recently used environments above `max_envs`, never one that is held. Returns the keys removed. Also clears builds a crash left behind."""
    removed: list[str] = []
    _sweep_builds()
    envs = sorted(listing(), key=lambda e: e["last_used"])
    in_use = held()
    surplus = len(envs) - max_envs
    for env in envs:
        if surplus <= 0:
            break
        if env["key"] in in_use:
            continue
        with _try_lock(env["key"]) as got:
            if not got:
                continue
            sandbox.remove_tree(base() / env["key"])
        removed.append(env["key"])
        surplus -= 1
    return removed


@contextmanager
def _try_lock(key: str) -> Iterator[bool]:
    locks = base() / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    fd = os.open(locks / key, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _sweep_builds() -> None:
    root = base()
    if not root.is_dir():
        return
    now = time.time()
    for entry in root.iterdir():
        if entry.name.startswith(".build-"):
            try:
                if now - entry.stat().st_mtime > STALE_BUILD_SECONDS and not _build_running(entry.name):
                    sandbox.remove_tree(entry)
            except OSError:
                pass


_active_builds: set[str] = set()


def _build_running(name: str) -> bool:
    return name in _active_builds


def mark_build(path: Path, active: bool) -> None:
    (_active_builds.add if active else _active_builds.discard)(path.name)
