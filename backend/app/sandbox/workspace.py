# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where a sandboxed run lives on disk, and the file operations the platform does around it.

Layout (all under `<data dir>/sandbox/`, see `run_layout`):

    kernels/<run id>/         the run's own directory: api.sock (the API bridge), tmp/ (local runner only), bin/ (a copy of the worker, bound read-only)
    users/<principal>/scratch a person's scratch space; it survives kernel restarts and is the kernel's working directory and HOME
    ws/<run id>/              the read-only snapshot of the workspace files the person may read (filled by app/workspace_files/snapshot.py)
    pkgenvs/<hash>/           pip --target environments, read-only in kernels (filled by the package installer)
    <data dir>/apps/<app id>/ an app's own directory is its read-write workspace

The sandboxed process can write inside those directories and can plant anything in them, including symlinks and hard links. Everything the platform
does to a tree it shares with the process therefore works on file descriptors opened with O_NOFOLLOW (`prepare`, `remove_tree`, `tree_size`): a
link the process left behind is skipped or removed, never followed.
"""
import errno
import os
import re
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from app.paths import data_dir, data_root
from app.sandbox.spec import SandboxError

GROUP_ENV = "LAKEHOUSE_SANDBOX_GROUP"
DEFAULT_GROUP = "lakehouse-sandbox"
MAX_DEPTH = 64  # a tree deeper than this is not a notebook's scratch space; the walk stops there rather than recursing without end
_RUN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_PRINCIPAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_O_PROBE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)


@dataclass(frozen=True)
class RunLayout:
    kind: str
    run_id: str
    root: Path  # the run's directory (kernels/<id>, or the app's own directory)
    bin: Path  # the worker copy, bound read-only
    scratch: Path  # the working directory: the person's scratch (kernels) or the app directory
    home: Path
    tmp: Path  # TMPDIR for the local runner; inside a unit /tmp is private and the platform never sees it
    sock: Path  # the bridge socket
    ws: Path  # the workspace-file snapshot, read-only (bound by the caller through `ro_extra`)
    pkgenvs: Path  # parent of the pip target environments

    @property
    def rw(self) -> list[str]:
        """The directories the process may write. For a kernel its own directory and the person's scratch; for an app its directory."""
        return [str(self.root)] if self.scratch == self.root else [str(self.root), str(self.scratch)]


def sandbox_root() -> Path:
    return data_dir("sandbox")


def run_layout(kind: str, run_id: str, principal_id: str | None = None) -> RunLayout:
    """Where the run `run_id` of `kind` (`kernel`, `app` or `serving`) keeps its files. Pure: nothing is created. `principal_id` names the person whose scratch the
    kernel uses ("anonymous" when sign-in is off and there is none). A serving run (a model-serving endpoint) lives in `sandbox/serving/<id>` with its downloaded model."""
    if not _RUN_ID.match(run_id or ""):
        raise SandboxError("The sandbox run name is not valid.")
    if kind == "app":
        root = data_root() / "apps" / run_id
        return RunLayout(kind, run_id, root, root / "bin", root, root, root / ".tmp", root / "api.sock", sandbox_root() / "ws" / run_id, sandbox_root() / "pkgenvs")
    if kind == "serving":
        root = sandbox_root() / "serving" / run_id
        return RunLayout(kind, run_id, root, root / "bin", root, root, root / ".tmp", root / "api.sock", sandbox_root() / "ws" / run_id, sandbox_root() / "pkgenvs")
    if kind not in ("kernel", "pip"):
        raise SandboxError(f"Unknown run kind '{kind}'.")
    person = principal_id or "anonymous"
    if not _PRINCIPAL.match(person):
        raise SandboxError("The signed-in identity cannot be used as a sandbox directory name.")
    base = sandbox_root()
    root = base / ("kernels" if kind == "kernel" else "pip") / run_id
    scratch = base / "users" / person / "scratch"
    return RunLayout(kind, run_id, root, root / "bin", scratch, scratch, root / "tmp", root / "api.sock", base / "ws" / run_id, base / "pkgenvs")


def ensure_under(root: Path | str, path: Path | str) -> Path:
    """`path` made absolute and lexically normalised (so `..` is resolved before anything is tested), provided it is strictly inside `root`; SandboxError otherwise."""
    base = Path(os.path.abspath(root))
    target = Path(os.path.abspath(path))
    if target == base or base not in target.parents:
        raise SandboxError("That path is outside the sandbox directory.")
    return target


def reject_symlinks(root: Path | str, path: Path | str) -> None:
    """SandboxError when any component of `path` below `root` is a symlink (or a reparse of any other non-directory kind on the way)."""
    base = Path(os.path.abspath(root))
    target = ensure_under(base, path)
    current = base
    for part in target.relative_to(base).parts:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            return
        if stat.S_ISLNK(mode):
            raise SandboxError("A sandbox directory contains a symbolic link and was not used.")


def group_id(name: str | None = None) -> int | None:
    try:
        import grp
    except ImportError:  # pragma: no cover - not on this platform
        return None
    try:
        return grp.getgrnam(name or os.environ.get(GROUP_ENV) or DEFAULT_GROUP).gr_gid
    except KeyError:
        return None


def _shared_mode(mode: int, is_dir: bool) -> int:
    """The mode a path should have so the service user and the sandbox group can both read and write it and nobody else can touch it."""
    bits = stat.S_IMODE(mode)
    if is_dir:
        return (bits | 0o770 | stat.S_ISGID) & ~0o007
    keep_exec = 0o010 if bits & 0o100 else 0
    return ((bits | 0o660 | keep_exec) & ~0o007) & ~(stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX)


def _fix(fd: int, st: os.stat_result, is_dir: bool, gid: int | None) -> None:
    try:
        if gid is not None and st.st_gid != gid:
            os.fchown(fd, -1, gid)  # first: changing the group clears the setgid bit on some systems, and the chmod below puts it back
            st = os.fstat(fd)
        want = _shared_mode(st.st_mode, is_dir)
        if stat.S_IMODE(st.st_mode) != want:
            os.fchmod(fd, want)
    except PermissionError:
        pass  # not ours: the sandbox user created it, with group access already (its umask is 0007)


def _prepare_dir(dir_fd: int, gid: int | None, depth: int) -> None:
    if depth > MAX_DEPTH:
        return
    with os.scandir(dir_fd) as it:
        names = [e.name for e in it]
    for name in names:
        try:
            fd = os.open(name, _O_PROBE, dir_fd=dir_fd)  # a symlink fails here with ELOOP, a socket with ENXIO, and neither is followed
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                _fix(fd, st, True, gid)
                _prepare_dir(fd, gid, depth + 1)
            elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:  # a hard link may be a second name for a file the process must not be able to widen
                _fix(fd, st, False, gid)
        finally:
            os.close(fd)


def prepare(path: Path | str, *, root: Path | str | None = None, group: str | None = None) -> None:
    """Make `path` (created when missing) usable by the sandbox group without following any symlink: directories 2770, files group read and write,
    everything under it owned by the sandbox group, no access for others. Safe to call again. `root` (default: the data directory) must contain it."""
    target = ensure_under(root or data_root(), path)
    reject_symlinks(root or data_root(), target)
    target.mkdir(parents=True, exist_ok=True)
    gid = group_id(group)
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    try:
        st = os.fstat(fd)
        _fix(fd, st, True, gid)
        _prepare_dir(fd, gid, 0)
    finally:
        os.close(fd)


def materialize(layout: RunLayout, files: Iterable[Path]) -> None:
    """Create the run's directories and put a copy of each of `files` in its `bin/` (replacing an older copy). Calling it again changes nothing."""
    for directory in (layout.root, layout.bin, layout.tmp, layout.scratch):
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o700)
    layout.home.mkdir(parents=True, exist_ok=True)
    for src in files:
        dest = layout.bin / src.name
        tmp = dest.with_name(dest.name + ".part")
        shutil.copyfile(src, tmp)
        tmp.chmod(0o644)
        os.replace(tmp, dest)


def remove_tree(path: Path | str, *, fallback: Callable[[str], None] | None = None, root: Path | str | None = None) -> None:
    """Delete `path` and everything in it without following a symlink; calling it for a path that is gone is fine. When the sandbox left files this process
    may not delete, `fallback(path)` (the helper's `remove`) finishes the job."""
    target = ensure_under(root or data_root(), path)
    try:
        mode = os.lstat(target).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(mode):
        os.unlink(target)  # a symlink (or a file) in the directory's place: remove the name, never what it points to
        return
    shutil.rmtree(target, ignore_errors=True)
    if os.path.lexists(target):
        try:
            _loosen(target)
        except OSError:
            pass
        shutil.rmtree(target, ignore_errors=True)
    if os.path.lexists(target) and fallback is not None:
        fallback(str(target))


def _loosen(target: Path) -> None:
    """Give the owner back read and write access on directories the sandbox locked, so a plain delete can proceed."""
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _loosen_dir(fd, 0)
    finally:
        os.close(fd)


def _loosen_dir(dir_fd: int, depth: int) -> None:
    if depth > MAX_DEPTH:
        return
    with os.scandir(dir_fd) as it:
        names = [e.name for e in it]
    for name in names:
        try:
            if not stat.S_ISDIR(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
                continue
            os.chmod(name, 0o700, dir_fd=dir_fd)  # a directory the sandbox made unreadable cannot be opened until it is unlocked
            fd = os.open(name, _O_PROBE | os.O_DIRECTORY, dir_fd=dir_fd)
        except OSError:
            continue
        try:
            _loosen_dir(fd, depth + 1)
        finally:
            os.close(fd)


def open_regular(path: Path | str, flags: int, mode: int = 0o600) -> int:
    """`os.open` for a file a sandboxed process can also create or replace (a log): never through a symlink, never blocking on a FIFO the process planted,
    and only when the result is a regular file. OSError otherwise."""
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), mode)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file")
    return fd


def tree_size(paths: Iterable[Path | str], limit_bytes: int, budget_seconds: float = 1.0) -> tuple[int, bool]:
    """(bytes on disk, complete). Counts allocated blocks of everything under `paths` without following symlinks, stops as soon as the total passes
    `limit_bytes` or the time budget runs out (complete is then False, and the caller looks again later)."""
    deadline = time.monotonic() + budget_seconds
    total = 0
    stack = [str(p) for p in paths]
    seen: set[tuple[int, int]] = set()
    while stack:
        if time.monotonic() > deadline:
            return total, False
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(entry.path)
                    elif stat.S_ISREG(st.st_mode):
                        key = (st.st_dev, st.st_ino)
                        if st.st_nlink > 1 and key in seen:
                            continue
                        seen.add(key) if st.st_nlink > 1 else None
                        total += st.st_blocks * 512
                    if total > limit_bytes:
                        return total, True
        except OSError as e:
            if e.errno not in (errno.ENOENT, errno.EACCES, errno.ENOTDIR):
                raise
    return total, True
