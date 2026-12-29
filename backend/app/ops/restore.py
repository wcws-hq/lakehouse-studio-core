# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Restoring a backup (control-plane side: it runs in the proxy process, which can stop and start environments).

Two ways, both driven by a job record the UI polls (`<control dir>/restore-jobs/<id>.json`):

* Into a NEW environment: the archive is extracted to a scratch directory and `clone.snapshot()` copies it into the new environment's directories
  with the staging root the backup recorded rewritten to the new root (so paths, ports and run state belong to the new environment). The environment is
  created through `provision.create`, like any other.
* IN PLACE: the archive is verified, extracted and rewritten into `<root>.restore-new` while the environment still runs; then a safety backup of
  the current state is taken (kind `pre-restore`), the instance is stopped, the current state is moved aside into `<root>.restore-old`, the new state
  is moved in, and the instance is started. Every move is journaled; if one fails, all moves are undone and the instance is started again with
  its old data. Paths the backup does not carry (see `clone.not_captured`: control directory, managed PostgreSQL, Managed PostgreSQL clusters, backup repositories and runtime files, Spark metastore, Unity Catalog
  metadata, key files and credential stores of a backup made without secrets, and trees a backup without Delta data left out) are left alone.

A restore leaves `<root>.restore-old` behind when the restored environment does not start, and refuses to run while one exists.
"""
import asyncio
import json
import os
import shutil
import sqlite3
import tarfile
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool

from app.env import clone, provision
from app.env.manager import Manager
from app.ops import backup_crypto as crypto
from app.ops import backups
from app.paths import control_dir
from app.stores import environments as control

JOB_STEPS_NEW = (("verify", "Check the backup"), ("extract", "Unpack the archive"), ("copy", "Copy the state into the new environment"), ("register", "Register and start the environment"))
JOB_STEPS_IN_PLACE = (("verify", "Check the backup"), ("extract", "Unpack and prepare the state"), ("safety", "Take a safety backup of the current state"),
                      ("stop", "Stop the environment"), ("replace", "Replace the state"), ("start", "Start the environment"))
KEEP_JOBS = 50
_active: set[str] = set()  # environments with a restore running in this process
_live_jobs: set[str] = set()
_tasks: set[asyncio.Task[None]] = set()
_lock = threading.Lock()


# ---------------------------------------------------------------- job records

def _jobs_dir() -> Path:
    path = control_dir() / "restore-jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _save(job: dict[str, Any]) -> None:
    path = _jobs_dir() / f"{job['id']}.json"
    part = path.with_suffix(".part")
    part.write_text(json.dumps(job, indent=1))
    os.replace(part, path)


def new_job(mode: str, *, environment: str, source_environment: str, backup_id: str, actor: str) -> dict[str, Any]:
    steps = JOB_STEPS_NEW if mode == "new-environment" else JOB_STEPS_IN_PLACE
    job = {"id": uuid.uuid4().hex[:12], "mode": mode, "environment": environment, "source_environment": source_environment, "backup_id": backup_id, "actor": actor,
           "state": "running", "steps": [{"key": k, "label": label, "state": "pending"} for k, label in steps], "detail": None, "error": None,
           "pre_restore_backup_id": None, "started_at": backups._now(), "finished_at": None}
    old = sorted(_jobs_dir().glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[KEEP_JOBS:]
    for f in old:
        f.unlink(missing_ok=True)
    _save(job)
    with _lock:
        _live_jobs.add(job["id"])
    return job


def get_job(job_id: str) -> dict[str, Any]:
    if not job_id.isalnum():
        raise HTTPException(status_code=404, detail="Restore job not found.")
    try:
        job = json.loads((_jobs_dir() / f"{job_id}.json").read_text())
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="Restore job not found.") from None
    if job["state"] == "running" and job_id not in _live_jobs:  # the control plane restarted while it ran
        job = _finish(job, error="The restore was interrupted because the server restarted. Check the environment and its backups before trying again.")
    return job


def _step(job: dict[str, Any], key: str, state: str = "running", detail: str | None = None) -> None:
    for s in job["steps"]:
        if s["key"] == key:
            s["state"] = state
    if detail is not None:
        job["detail"] = detail
    _save(job)


def _finish(job: dict[str, Any], error: str | None = None) -> dict[str, Any]:
    job.update(state="failed" if error else "ok", error=error, finished_at=backups._now(), detail=None)
    if error:
        for s in job["steps"]:
            if s["state"] == "running":
                s["state"] = "failed"
    _save(job)
    with _lock:
        _live_jobs.discard(job["id"])
    return job


def claim(slug: str) -> None:
    """409 when a restore into/of this environment is already running."""
    with _lock:
        if slug in _active:
            raise HTTPException(status_code=409, detail="A restore of this environment is already running.")
        _active.add(slug)


def release(slug: str) -> None:
    with _lock:
        _active.discard(slug)


def spawn(coro: Any) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _error_text(e: BaseException) -> str:
    if isinstance(e, HTTPException):
        return str(e.detail)
    if isinstance(e, (backups.BackupError, clone.CloneError, crypto.CryptoError, OSError)):
        return str(e)
    return f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- checks and extraction

def preflight(source_slug: str, backup_id: str, passphrase: str | None) -> dict[str, Any]:
    """The manifest of a backup that can be restored; a wrong or missing passphrase is reported now (the check reads the first block only)."""
    m = backups.get_manifest(source_slug, backup_id)
    if m["status"] != "ok":
        raise backups.Invalid("Only a finished backup can be restored.")
    path = backups.archive_path(source_slug, backup_id)
    if not path.is_file():
        raise backups.NotFound("The archive file is missing from the backup folder.")
    unpacked = int((m.get("contents") or {}).get("bytes") or 0)
    free = shutil.disk_usage(backups.folder(source_slug)).free
    if free < 2 * unpacked:
        raise backups.Invalid(f"There is not enough free disk space to restore this backup: it unpacks to {unpacked / 1_073_741_824:.1f} GB and the restore needs twice that "
                              f"while it works, but only {free / 1_073_741_824:.1f} GB is free.")
    if m["encrypted"]:
        if not passphrase:
            raise backups.Invalid("This backup is encrypted. Enter its passphrase.")
        try:
            with open(path, "rb") as f:
                reader = crypto.DecryptReader(f, passphrase)
                reader.read(1)
        except crypto.CryptoError as e:
            raise backups.Invalid(str(e)) from None
    import duckdb
    theirs = tuple(int(x) for x in str(m["app"].get("duckdb", "0")).split(".")[:2] if x.isdigit())
    ours = tuple(int(x) for x in duckdb.__version__.split(".")[:2])
    if theirs > ours:
        raise backups.Invalid(f"This backup was made with DuckDB {m['app']['duckdb']}, which is newer than the installed {duckdb.__version__}. Upgrade first.")
    return m


def verify_checksum(source_slug: str, m: dict[str, Any]) -> None:
    if crypto.sha256_file(backups.archive_path(source_slug, m["id"])) != m["sha256"]:
        raise backups.Invalid("The archive changed after the backup was made: its checksum does not match the manifest. Restore refused.")


def _safe(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
    name = Path(member.name)
    if name.is_absolute() or ".." in name.parts:
        raise backups.Invalid(f"The archive holds an unsafe path ({member.name}). Restore refused.")
    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
        return None  # devices, pipes
    real = os.path.realpath(os.path.join(dest, member.name))
    base = os.path.realpath(dest)
    if real != base and not real.startswith(base + os.sep):
        raise backups.Invalid(f"The archive tries to write outside its folder ({member.name}). Restore refused.")
    if member.islnk() and not os.path.realpath(os.path.join(dest, member.linkname)).startswith(base + os.sep):
        raise backups.Invalid(f"The archive links outside its folder ({member.name}). Restore refused.")
    try:
        return tarfile.data_filter(member, dest)  # no links out of the folder, no setuid or group/other write bits, no ownership
    except tarfile.FilterError as e:
        raise backups.Invalid(f"The archive holds an unsafe entry: {e}. Restore refused.") from None


def extract(source_slug: str, backup_id: str, dest: Path, passphrase: str | None) -> dict[str, Any]:
    """Unpack the archive into `dest` (streamed, member by member); returns the inner manifest (`lakehouse-backup.json`)."""
    import gzip
    import io
    import zlib
    path = backups.archive_path(source_slug, backup_id)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "rb") as f:
            source = io.BufferedReader(crypto.DecryptReader(f, passphrase or ""), 1 << 20) if crypto.is_encrypted(path) else f
            with gzip.GzipFile(fileobj=source) as gz, tarfile.open(fileobj=gz, mode="r|") as tar:  # type: ignore[arg-type]
                tar.extractall(dest, filter=lambda member, to: _safe(member, to))
    except crypto.CryptoError as e:
        raise backups.Invalid(str(e)) from None
    except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
        raise backups.BackupError(f"The archive cannot be read: {e}") from None
    try:
        return json.loads((dest / backups.INNER_MANIFEST).read_text())
    except (OSError, ValueError):
        raise backups.BackupError("The archive is not a Lakehouse Studio backup: its manifest is missing.") from None


def _scratch(source_slug: str, job_id: str) -> Path:
    return backups.folder(source_slug) / f".extract-{job_id}"


def _copy_in(extracted: Path, inner: dict[str, Any], dst_root: Path, dst_duckdb: Path, dst_dbt: Path, *, port_shift: int, say: Callable[[str], None],
             logical: Path | None = None, unbound: clone.UnboundViews = "fail") -> dict[str, Any]:
    files = sorted(p for p in (extracted / "warehouse").glob("*") if not p.name.endswith((".wal", ".part")))
    src_duckdb = files[0] if files else extracted / "warehouse" / dst_duckdb.name
    # Views kept as they were in a backup (no data in it) still name the source root, so that is rewritten as well as the staging root.
    return clone.snapshot(extracted / "root", src_duckdb, extracted / "dbt_project", dst_root, dst_duckdb, dst_dbt, exclude_secrets=False, progress=say,
                          port_shift=port_shift, also_roots=(Path(inner["staging_root"]), Path(inner["source_root"])), dst_logical=logical, unbound_views=unbound)


def _write_marker(root: Path, details: dict[str, Any]) -> None:
    marker = root / backups.RESTORED_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(details))


async def _remove(*paths: Path) -> None:
    """Delete folders off the event loop: the previous state of an environment can hold gigabytes, and this loop also serves the launcher and the account console."""
    await run_in_threadpool(lambda: [shutil.rmtree(p, ignore_errors=True) for p in paths])


# ---------------------------------------------------------------- into a new environment

async def run_new(manager: Manager, job: dict[str, Any], source_slug: str, m: dict[str, Any], body: provision.CreateBody, passphrase: str | None, actor: str) -> None:
    scratch = _scratch(source_slug, job["id"])
    try:
        _step(job, "verify")
        await run_in_threadpool(verify_checksum, source_slug, m)
        _step(job, "verify", "done")

        def populate(dst_root: Path, dst_duckdb: Path, dst_dbt: Path, offset: int) -> None:
            _step(job, "extract")
            inner = extract(source_slug, m["id"], scratch, passphrase)
            _step(job, "extract", "done")
            _step(job, "copy")
            stats = _copy_in(scratch, inner, dst_root, dst_duckdb, dst_dbt, port_shift=offset - int(inner.get("port_offset", 0)), say=lambda t: _step(job, "copy", "running", t),
                             unbound="drop" if inner["options"]["skip_prefixes"] else "fail")
            if not inner["options"]["include_secrets"]:
                clone.revoke_share_tokens(dst_root)  # a backup without secrets must not give a new environment working credentials
            _write_marker(dst_root, {"actor": actor, "backup_id": m["id"], "mode": "new-environment", "source_environment": source_slug, "restored_at": backups._now(),
                                     "views_dropped": stats["views_dropped"]})
            _step(job, "copy", "done")

        _step(job, "register")
        env = await provision.create(manager, body, actor, populate=populate, audit_extra={"restored_from_backup": m["id"], "source_environment": source_slug})
        job["environment"] = env["slug"]
        _step(job, "register", "done")
        control.audit(actor, "environment.restore", env["slug"], {"mode": "new-environment", "backup_id": m["id"], "source_environment": source_slug})
        _finish(job)
    except Exception as e:  # noqa: BLE001 - reported through the job record
        message = _error_text(e)
        control.audit(actor, "environment.restore", body.slug or provision.slugify(body.name), {"mode": "new-environment", "backup_id": m["id"], "error": message}, "failure")
        _finish(job, message)
    finally:
        try:
            await _remove(scratch)
        finally:
            release(body.slug or provision.slugify(body.name))


# ---------------------------------------------------------------- in place

def _ls(path: Path) -> list[str]:
    return os.listdir(path) if path.is_dir() and not path.is_symlink() else []


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _covered(rel: str, protected: list[str]) -> bool:
    return any(rel == p or rel.startswith(p + "/") for p in protected)


class _UndoFailed(backups.BackupError):
    """The replacement failed and its moves could not all be undone: the environment must not be started on a half-replaced state."""


class _Journal:
    """Every move of the replacement, so that all of them can be undone in reverse order."""

    def __init__(self) -> None:
        self.moves: list[tuple[Path, Path]] = []

    def move(self, src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        self.moves.append((src, dst))

    def undo(self) -> None:
        for src, dst in reversed(self.moves):
            if _present(dst):
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
        self.moves.clear()


def _swap(live: Path, new: Path, aside: Path, rel: str, protected: list[str], journal: _Journal) -> None:
    """Make `live` match `new`: every live entry moves to `aside` and the new one takes its place, except entries the backup does not carry
    (`protected` prefixes absent from `new`), which stay; a directory that contains such entries is merged name by name."""
    for name in sorted(set(_ls(live)) | set(_ls(new))):
        r, lp, np_ = f"{rel}{name}", live / name, new / name
        if _covered(r, protected) and not _present(np_):
            continue
        if any(p.startswith(r + "/") for p in protected) and lp.is_dir() and not lp.is_symlink() and (not _present(np_) or (np_.is_dir() and not np_.is_symlink())):
            _swap(lp, np_, aside / name, r + "/", protected, journal)
            continue
        if _present(lp):
            journal.move(lp, aside / name)
        if _present(np_):
            journal.move(np_, lp)


def _carry_schedule(new_root: Path, live_root: Path) -> None:
    """A backup made without secrets has no backup schedule (it holds a sealed passphrase); keep the live one so scheduled backups continue after the restore."""
    row = backups.read_schedule_row(live_root / "ops" / "ops.sqlite")
    if row is None:
        return
    db = new_root / "ops" / "ops.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db, timeout=10)) as c:
        c.execute("create table if not exists kv (key text primary key, value text not null, updated_at text not null default (datetime('now')))")
        if c.execute("select 1 from kv where key = ?", (backups.SCHEDULE_KEY,)).fetchone() is None:
            c.execute("insert into kv (key, value) values (?, ?)", (backups.SCHEDULE_KEY, row))
        c.commit()


def replace_state(env: dict[str, Any], prepared: Path, inner: dict[str, Any], marker: dict[str, Any]) -> Path:
    """Swap the prepared state (`prepared/root|warehouse|dbt_project`) in for the current one. All-or-nothing: on any failure every move is undone and the
    error raised. Returns the folder holding the previous state (`<root>.restore-old`)."""
    root, duck, dbt = Path(env["data_root"]).resolve(), Path(env["duckdb_file"]).resolve(), Path(env["dbt_dir"]).resolve()
    old = root.with_name(root.name + ".restore-old")
    options = inner["options"]
    protected = clone.not_captured(root, not options["include_secrets"], tuple(options["skip_prefixes"]))
    for inside in (duck, duck.with_name(duck.name + ".wal"), duck.with_name(duck.name + ".tmp"), dbt):  # handled below, not as part of the root walk
        if root in inside.parents:
            protected.append(inside.relative_to(root).as_posix())
    journal = _Journal()
    try:
        if not options["include_secrets"]:
            _carry_schedule(prepared / "root", root)
        _write_marker(prepared / "root", marker)
        for suffix in ("", ".wal"):
            live, new = duck.with_name(duck.name + suffix), prepared / "warehouse" / (duck.name + suffix)
            if _present(live):
                journal.move(live, old / "warehouse" / live.name)
            if _present(new):
                journal.move(new, live)
        if _present(dbt):
            journal.move(dbt, old / "dbt_project")
        if _present(prepared / "dbt_project"):
            journal.move(prepared / "dbt_project", dbt)
        _swap(root, prepared / "root", old / "root", "", protected, journal)
        if duck.is_file():
            clone.repoint_views(duck, (prepared / "root").resolve(), root)  # the views were pointed at the prepared copy while it was the only place that held the data
    except BaseException:
        try:
            journal.undo()
        except OSError as undo_error:
            raise _UndoFailed(f"The restore failed and the previous state could not be put back automatically ({undo_error}). It is in {old}.") from None
        raise
    return old


async def run_in_place(manager: Manager, job: dict[str, Any], env: dict[str, Any], m: dict[str, Any], passphrase: str | None, actor: str) -> None:
    slug = env["slug"]
    root, duck = Path(env["data_root"]).resolve(), Path(env["duckdb_file"]).resolve()
    new_dir = root.with_name(root.name + ".restore-new")
    old_dir = root.with_name(root.name + ".restore-old")
    scratch = _scratch(slug, job["id"])
    stopped = replaced = False
    try:
        if _present(old_dir):
            raise backups.Busy(f"An earlier restore did not finish cleanly: the previous state of this environment is still in {old_dir}. Check it, then remove that folder.")
        await _remove(new_dir)
        _step(job, "verify")
        await run_in_threadpool(verify_checksum, slug, m)
        _step(job, "verify", "done")

        _step(job, "extract")
        inner = await run_in_threadpool(extract, slug, m["id"], scratch, passphrase)
        shift = env["port_offset"] - int(inner.get("port_offset", 0))
        await run_in_threadpool(_copy_in, scratch, inner, new_dir / "root", new_dir / "warehouse" / duck.name, new_dir / "dbt_project", port_shift=shift,
                                say=lambda t: _step(job, "extract", "running", t), logical=root, unbound="keep" if inner["options"]["skip_prefixes"] else "fail")
        await _remove(scratch)
        _step(job, "extract", "done")

        _step(job, "safety", detail="Backing up the current state (all data, no secrets)")
        target = backups.Target(slug, root, duck, Path(env["dbt_dir"]).resolve(), env["port_offset"])
        safety = await run_in_threadpool(backups.run, target, kind="pre-restore", actor=actor, include_delta=True, include_secrets=False, passphrase=None,
                                         note=f"Before restoring {m['id']}")
        job["pre_restore_backup_id"] = safety["id"]
        _step(job, "safety", "done")

        _step(job, "stop")
        await manager.stop(slug)
        stopped = True
        _step(job, "stop", "done")

        _step(job, "replace")
        marker = {"actor": actor, "backup_id": m["id"], "mode": "in-place", "pre_restore_backup_id": safety["id"], "restored_at": backups._now()}
        await run_in_threadpool(replace_state, env, new_dir, inner, marker)
        replaced = True
        _step(job, "replace", "done")

        _step(job, "start")
        await manager.start(slug)
        if not await manager.ensure(slug, 240.0):
            raise backups.BackupError(f"The restored state is in place but the environment did not start. The previous state is kept in {old_dir}; see data/logs/{slug}.log.")
        _step(job, "start", "done")
        await _remove(old_dir)
        control.audit(actor, "environment.restore", slug, {"mode": "in-place", "backup_id": m["id"], "pre_restore_backup_id": safety["id"]})
        _finish(job)
    except Exception as e:  # noqa: BLE001 - reported through the job record
        control.audit(actor, "environment.restore", slug, {"mode": "in-place", "backup_id": m["id"], "error": _error_text(e), "replaced": replaced}, "failure")
        message = _error_text(e)
        if stopped and not replaced and not isinstance(e, _UndoFailed):
            message += " The previous state was kept."
            try:
                await manager.start(slug)
            except Exception as start_error:  # noqa: BLE001 - the restore already failed: say that the environment is still stopped
                message += f" The environment could not be started again ({_error_text(start_error)}). Start it from the Environments page."
        _finish(job, message)
    finally:
        try:
            await _remove(scratch, new_dir)
        finally:
            release(slug)
