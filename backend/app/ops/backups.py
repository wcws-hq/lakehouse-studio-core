# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Backups of one environment: consistent archives of its state, stored outside the data root, optionally encrypted.

A backup is `clone.snapshot()` of the live environment into a staging directory (SQLite stores through the online backup API, the DuckDB
warehouse under the engine's exclusive lock, the dbt project, and unless left out Delta tables, vector indexes, Git repositories, volumes and other
files), packed into `<control dir>/backups/<environment>/<id>.tar.gz` (streamed, gzip, optionally AES-256-GCM, see `backup_crypto`). Next to it
`<id>.json` is the manifest. The manifests are the source of truth: listing scans the folder, there are no database rows. Because the folder is in
the control directory, backups are not part of the data root (a clone never copies them) and survive the deletion of the environment.

Archive layout: `lakehouse-backup.json` (what the manifest says plus the recorded staging root), `root/` (the data root), `warehouse/<file>` (the
DuckDB file and its WAL), `dbt_project/`. A restore (see `app.env.restore`) extracts it and runs `clone.snapshot()` again with the recorded
staging root as an extra source spelling, so absolute paths, ports and run state are rewritten for the target.

One backup at a time per environment: a flock on `<folder>/.lock` is held while it runs, in whichever process runs it (the instance for
manual and scheduled backups, the control plane for the safety backup before an in-place restore). A manifest that says `running` while the lock is free
belongs to a process that died; listing marks it failed.

Functions here take a `Target` (the environment's paths) so the control plane can back up an environment it is not running in. Audit and
notifications are done by the instance side only (`Hooks`).
"""
import io
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tarfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import duckdb

from app import diagnostics, workers
from app.env import clone
from app.ops import backup_crypto as crypto
from app.paths import control_dir, data_root, dbt_dir, duckdb_file, env_slug
from app.stores import ops as ops_store

log = logging.getLogger("uvicorn.error")

FORMAT = 1
INNER_MANIFEST = "lakehouse-backup.json"
ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
KINDS = ("manual", "scheduled", "pre-restore")
MIN_PASSPHRASE = 8
KEEP_FAILED = 5
KEEP_PRE_RESTORE = 3
DEFAULT_RETENTION = 10
SCHEDULE_KEY, STATE_KEY = "backup_schedule", "backup_state"
SCHEDULER_THREAD = "ops-backups"
TICK_SECONDS = 30.0
RESTORED_MARKER = Path("ops") / "restored.json"  # relative to the data root; written by a restore, read and removed by on_start()

# What `include_delta=False` leaves out: the bulk file trees and the downloaded caches (Unity Catalog server jars, Spark ivy), which are fetched
# again when needed. SQLite stores, the warehouse, the dbt project and small configuration files stay.
BULK_PREFIXES = ("lake/delta", "lake/chdb", "vector/lance", "vector/uploads", "git/repos", "volumes", "ingest/uploads", "ml/artifacts", "sandbox/serving",
                 "lake/uc/dist", "spark/ivy")


class BackupError(Exception):
    """A backup operation was refused or failed; the message is meant for the user."""
    status = 400


class NotFound(BackupError):
    status = 404


class Busy(BackupError):
    status = 409


class Invalid(BackupError):
    status = 422


@dataclass(frozen=True)
class Target:
    """The environment a backup is taken from or restored into."""
    slug: str
    root: Path
    duckdb: Path
    dbt: Path
    port_offset: int


def current() -> Target:
    from app.paths import port_offset
    return Target(env_slug() or "default", data_root(), duckdb_file(), dbt_dir(), port_offset())


@dataclass
class Hooks:
    """What only the instance does around a backup: audit rows, notifications and retention (`keep` = how many to keep, None = no pruning)."""
    audit: Callable[[str, str, str, dict[str, Any]], None] | None = None
    notify: bool = False
    keep: int | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


# ---------------------------------------------------------------- folder, manifests, lock

def folder(slug: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", slug):
        raise Invalid("Invalid environment name.")
    path = control_dir() / "backups" / slug
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _check_id(backup_id: str) -> str:
    if not ID_RE.fullmatch(backup_id or ""):
        raise NotFound("Backup not found.")
    return backup_id


def archive_path(slug: str, backup_id: str) -> Path:
    return folder(slug) / f"{_check_id(backup_id)}.tar.gz"


def _manifest_path(slug: str, backup_id: str) -> Path:
    return folder(slug) / f"{_check_id(backup_id)}.json"


def _write(slug: str, manifest: dict[str, Any]) -> None:
    path = _manifest_path(slug, manifest["id"])
    part = path.with_suffix(".json.part")
    part.write_text(json.dumps(manifest, indent=1))
    os.replace(part, path)


def _try_lock(slug: str, wait: float = 0.0) -> int | None:
    import fcntl
    fd = os.open(folder(slug) / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.05)


def _unlock(fd: int) -> None:
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def _scan(slug: str) -> list[dict[str, Any]]:
    out = []
    for f in folder(slug).glob("*.json"):
        if not ID_RE.fullmatch(f.stem):
            continue
        try:
            out.append(json.loads(f.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda m: m.get("created_at", ""), reverse=True)


def list_manifests(slug: str) -> list[dict[str, Any]]:
    """Every backup of the environment, newest first. A manifest left `running` by a process that died is marked failed."""
    items = _scan(slug)
    if any(m.get("status") == "running" for m in items):
        fd = _try_lock(slug)
        if fd is not None:  # nobody holds the lock, so nobody is running a backup
            try:
                for m in items:
                    if m.get("status") == "running":
                        m.update(status="failed", error="The backup was interrupted: the server stopped while it ran.", finished_at=_now(), stage=None)
                        _write(slug, m)
                        (folder(slug) / f"{m['id']}.tar.gz.part").unlink(missing_ok=True)
            finally:
                _unlock(fd)
    return items


def get_manifest(slug: str, backup_id: str) -> dict[str, Any]:
    path = _manifest_path(slug, backup_id)
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise NotFound("Backup not found.") from None


def public(m: dict[str, Any]) -> dict[str, Any]:
    """The manifest as the API shows it (no server paths)."""
    return {k: v for k, v in m.items() if k not in ("staging_root", "source_root")}


def running(slug: str) -> dict[str, Any] | None:
    return next((m for m in list_manifests(slug) if m.get("status") == "running"), None)


# ---------------------------------------------------------------- create

def _validate(include_secrets: bool, passphrase: str | None) -> None:
    if passphrase is not None and len(passphrase) < MIN_PASSPHRASE:
        raise Invalid(f"The passphrase must have at least {MIN_PASSPHRASE} characters.")
    if include_secrets and not passphrase:
        raise Invalid("A backup that includes secrets must be encrypted. Set a passphrase, or leave secrets out.")


def _begin(target: Target, *, kind: str, actor: str, include_delta: bool, include_secrets: bool, encrypted: bool, note: str) -> tuple[dict[str, Any], int]:
    fd = _try_lock(target.slug, wait=2.0)
    if fd is None:
        raise Busy("Another backup of this environment is running. Wait for it to finish.")
    try:
        manifest = {
            "id": f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}", "created_at": _now(), "finished_at": None,
            "created_by": actor, "environment": target.slug, "kind": kind, "note": (note or "").strip()[:200],
            "options": {"include_delta": include_delta, "include_secrets": include_secrets,
                        "skip_prefixes": [] if include_delta else list(BULK_PREFIXES)},
            "encrypted": encrypted, "size_bytes": None, "sha256": None, "contents": None, "status": "running", "stage": "Starting", "error": None,
            "duration_s": None, "staging_root": None, "source_root": str(target.root), "port_offset": target.port_offset,
            "app": {"format": FORMAT, "duckdb": duckdb.__version__, "sqlite": sqlite3.sqlite_version, "python": ".".join(map(str, sys.version_info[:3]))},
            "last_verified": None,
        }
        manifest["staging_root"] = str((folder(target.slug) / f".staging-{manifest['id']}" / "root").resolve())  # the root every path in the copy names
        _write(target.slug, manifest)
        return manifest, fd
    except BaseException:
        _unlock(fd)
        raise


def start(target: Target, *, kind: str = "manual", actor: str, include_delta: bool, include_secrets: bool, passphrase: str | None, note: str = "",
          hooks: Hooks | None = None) -> dict[str, Any]:
    """Start a backup on a background thread and return its manifest (status `running`)."""
    _validate(include_secrets, passphrase)
    manifest, fd = _begin(target, kind=kind, actor=actor, include_delta=include_delta, include_secrets=include_secrets, encrypted=bool(passphrase), note=note)
    try:
        threading.Thread(target=_execute, args=(target, manifest, passphrase, fd, hooks or Hooks()), name=f"ops-backup-{manifest['id']}", daemon=True).start()
    except BaseException:
        _unlock(fd)
        raise
    return public(manifest)


def run(target: Target, *, kind: str, actor: str, include_delta: bool, include_secrets: bool, passphrase: str | None, note: str = "",
        hooks: Hooks | None = None) -> dict[str, Any]:
    """Take a backup in the calling thread; returns the finished manifest or raises BackupError."""
    _validate(include_secrets, passphrase)
    manifest, fd = _begin(target, kind=kind, actor=actor, include_delta=include_delta, include_secrets=include_secrets, encrypted=bool(passphrase), note=note)
    done = _execute(target, manifest, passphrase, fd, hooks or Hooks())
    if done["status"] != "ok":
        raise BackupError(done["error"] or "The backup failed.")
    return done


def _execute(target: Target, m: dict[str, Any], passphrase: str | None, lock_fd: int, hooks: Hooks) -> dict[str, Any]:
    slug, started = target.slug, time.monotonic()
    root = folder(slug)
    staging, part = root / f".staging-{m['id']}", root / f"{m['id']}.tar.gz.part"

    def stage(text: str) -> None:
        m["stage"] = text
        _write(slug, m)

    try:
        from app.ops import tracing
        with tracing.span("backup.create", environment=slug, kind=m["kind"], encrypted=m["encrypted"]):
            for old in root.glob(".staging-*"):  # leftovers of a backup that died; we hold the lock, so none is in use
                shutil.rmtree(old, ignore_errors=True)
            opts = m["options"]
            stats = clone.snapshot(target.root, target.duckdb, target.dbt, staging / "root", staging / "warehouse" / target.duckdb.name, staging / "dbt_project",
                                   exclude_secrets=not opts["include_secrets"], progress=stage, skip_prefixes=tuple(opts["skip_prefixes"]), unbound_views="keep")
            stage("Packing the archive")
            size, digest = _pack(staging, part, m, stats, passphrase)
            os.replace(part, root / f"{m['id']}.tar.gz")
        m.update(status="ok", size_bytes=size, sha256=digest, stage=None, error=None, finished_at=_now(), duration_s=round(time.monotonic() - started, 1),
                 contents={"files": stats["files"], "bytes": stats["bytes"], "sqlite_databases": stats["sqlite_databases"], "warehouse": stats["warehouse"],
                           "dbt_files": stats["dbt_files"], "left_out": [s["path"] for s in stats["skipped"]][:80]})
        _write(slug, m)
        diagnostics.succeeded("backup.run", f"environment:{slug}")
    except Exception as e:  # noqa: BLE001 - the manifest is how the failure is reported
        diagnostics.capture("background", e, source="backup.run", group=f"environment:{slug}", context={"backup_id": m["id"], "environment": slug, "kind": m["kind"]})
        part.unlink(missing_ok=True)
        text = str(e) if isinstance(e, (clone.CloneError, BackupError, crypto.CryptoError, OSError)) else f"{type(e).__name__}: {e}"
        m.update(status="failed", error=text[:500], stage=None, finished_at=_now(), duration_s=round(time.monotonic() - started, 1))
        _write(slug, m)
        log.exception("backup %s of %s failed", m["id"], slug)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        _unlock(lock_fd)
    _after(target, m, hooks)
    return m


def _pack(staging: Path, part: Path, m: dict[str, Any], stats: dict[str, Any], passphrase: str | None) -> tuple[int, str]:
    inner = {"format": FORMAT, "id": m["id"], "environment": m["environment"], "created_at": m["created_at"], "options": m["options"],
             "staging_root": m["staging_root"], "source_root": m["source_root"], "port_offset": m["port_offset"], "app": m["app"],
             "secrets_excluded": stats["secrets_excluded"]}
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as raw:
        hashing = crypto.HashingWriter(raw)
        sink = crypto.EncryptWriter(hashing, passphrase) if passphrase else hashing
        with tarfile.open(fileobj=sink, mode="w:gz", compresslevel=6) as tar:  # type: ignore[arg-type]
            body = json.dumps(inner, indent=1).encode()
            info = tarfile.TarInfo(INNER_MANIFEST)
            info.size, info.mtime, info.mode = len(body), int(time.time()), 0o600
            tar.addfile(info, io.BytesIO(body))
            for name in ("root", "warehouse", "dbt_project"):
                if (staging / name).exists():
                    tar.add(staging / name, arcname=name)
        if passphrase:
            sink.close()  # type: ignore[union-attr]  # writes the final encrypted block
        raw.flush()
        os.fsync(raw.fileno())
    return hashing.size, hashing.digest.hexdigest()


def _after(target: Target, m: dict[str, Any], hooks: Hooks) -> None:
    ok = m["status"] == "ok"
    deleted: list[str] = []
    if ok and hooks.keep is not None:
        deleted = prune(target.slug, hooks.keep)
    if m["kind"] == "pre-restore":
        prune_kinds(target.slug)
    if hooks.audit:
        for gone in deleted:
            hooks.audit("system", "backup.delete", gone, {"reason": "retention", "kept": hooks.keep})
    if hooks.notify:
        from app import notify
        what = "scheduled backup" if m["kind"] == "scheduled" else "backup"
        notify.emit("backup.finished" if ok else "backup.failed", {
            "title": f"Backup of {m['environment']} {'finished' if ok else 'failed'}",
            "body": f"The {what} {m['id']} " + (f"is stored ({_mb(m['size_bytes'])})." if ok else f"failed: {m['error']}"),
            "url": "/settings/backups", "owner": m["created_by"] if m["created_by"] != "system" else None, "backup_id": m["id"]})


def _mb(size: int | None) -> str:
    return f"{(size or 0) / 1_048_576:.1f} MB"


# ---------------------------------------------------------------- delete, retention

def _remove_files(slug: str, backup_id: str) -> None:
    for suffix in (".tar.gz", ".tar.gz.part", ".json", ".json.part"):
        (folder(slug) / f"{backup_id}{suffix}").unlink(missing_ok=True)


def delete(slug: str, backup_id: str) -> dict[str, Any]:
    m = get_manifest(slug, backup_id)
    if m.get("status") == "running":
        raise Busy("This backup is still running. Delete it when it has finished.")
    _remove_files(slug, backup_id)
    return public(m)


def prune(slug: str, keep: int) -> list[str]:
    """Delete the oldest manual and scheduled backups beyond `keep` (the newest successful one is never deleted) and failed records beyond the newest few."""
    items = [m for m in list_manifests(slug) if m.get("kind") in ("manual", "scheduled")]
    ok = [m for m in items if m["status"] == "ok"]
    gone = [m["id"] for m in ok[max(keep, 1):]]
    gone += [m["id"] for m in [m for m in items if m["status"] == "failed"][KEEP_FAILED:]]
    for backup_id in gone:
        _remove_files(slug, backup_id)
    return gone


def prune_kinds(slug: str) -> None:
    """Safety backups taken before an in-place restore: the newest few are kept."""
    for m in [m for m in list_manifests(slug) if m.get("kind") == "pre-restore" and m["status"] in ("ok", "failed")][KEEP_PRE_RESTORE:]:
        _remove_files(slug, m["id"])


# ---------------------------------------------------------------- verify

def test_read(path: Path, passphrase: str | None) -> dict[str, Any]:
    """Read the whole archive through decryption, gzip and tar (so every checksum inside is checked). Returns {members, bytes}; raises BackupError."""
    import gzip
    import zlib
    try:
        with open(path, "rb") as f:
            source = io.BufferedReader(crypto.DecryptReader(f, passphrase or ""), 1 << 20) if crypto.is_encrypted(path) else f
            gz = gzip.GzipFile(fileobj=source)  # type: ignore[arg-type]
            members = total = 0
            seen_inner = False
            with tarfile.open(fileobj=gz, mode="r|") as tar:
                for member in tar:
                    members += 1
                    total += member.size
                    seen_inner = seen_inner or member.name == INNER_MANIFEST
            while gz.read(1 << 20):  # the gzip trailer (CRC and length) is checked when the stream ends
                pass
    except crypto.CryptoError as e:
        raise BackupError(str(e)) from None
    except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
        raise BackupError(f"The archive cannot be read: {e}") from None
    if not seen_inner:
        raise BackupError("The archive is not a Lakehouse Studio backup: its manifest is missing.")
    return {"members": members, "bytes": total}


def verify(slug: str, backup_id: str, passphrase: str | None, actor: str) -> dict[str, Any]:
    """Recompute the SHA-256 of the stored file and compare it with the manifest; read the whole archive when it is not encrypted or a passphrase is given."""
    m = get_manifest(slug, backup_id)
    if m["status"] != "ok":
        raise Invalid("Only a finished backup can be verified.")
    path = archive_path(slug, backup_id)
    if not path.is_file():
        raise NotFound("The archive file is missing from the backup folder.")
    digest = crypto.sha256_file(path)
    result: dict[str, Any] = {"checksum_ok": digest == m["sha256"], "readable": None, "members": None, "error": None}
    if not result["checksum_ok"]:
        result["error"] = "The file changed after the backup was made: its checksum does not match the manifest."
    elif m["encrypted"] and not passphrase:
        result["error"] = None  # checksum only: reading inside needs the passphrase
    else:
        try:
            read = test_read(path, passphrase)
            result.update(readable=True, members=read["members"])
        except BackupError as e:
            result.update(readable=False, error=str(e))
    result["ok"] = result["checksum_ok"] and result["readable"] is not False
    m["last_verified"] = {"at": _now(), "by": actor, "checksum_ok": result["checksum_ok"], "readable": result["readable"], "error": result["error"]}
    _write(slug, m)
    return result


# ---------------------------------------------------------------- schedule

def default_schedule() -> dict[str, Any]:
    return {"enabled": False, "mode": "interval", "interval_hours": 24, "daily_time": "02:00", "retention_count": DEFAULT_RETENTION, "include_delta": False,
            "passphrase_sealed": "", "updated_at": _now(), "updated_by": None}


def _schedule() -> dict[str, Any]:
    return {**default_schedule(), **ops_store.kv_get(SCHEDULE_KEY, {})}


def next_run(s: dict[str, Any], state: dict[str, Any]) -> datetime | None:
    if not s["enabled"]:
        return None
    base = _parse(max(filter(None, [state.get("last_attempt_at"), s["updated_at"]])))
    if s["mode"] == "interval":
        return base + timedelta(hours=s["interval_hours"])
    hour, minute = (int(x) for x in s["daily_time"].split(":"))
    due = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due if due > base else due + timedelta(days=1)


def schedule_view() -> dict[str, Any]:
    s = _schedule()
    nxt = next_run(s, ops_store.kv_get(STATE_KEY, {}))
    return {"enabled": s["enabled"], "mode": s["mode"], "interval_hours": s["interval_hours"], "daily_time": s["daily_time"],
            "retention_count": s["retention_count"], "include_delta": s["include_delta"], "encrypt": bool(s["passphrase_sealed"]),
            "passphrase_set": bool(s["passphrase_sealed"]), "updated_at": s["updated_at"], "updated_by": s["updated_by"],
            "next_run_at": nxt.isoformat(timespec="seconds") if nxt else None}


def save_schedule(body: dict[str, Any], actor: str) -> dict[str, Any]:
    from app.git.vault import Vault
    s = _schedule()
    if body["mode"] == "interval" and not 1 <= body["interval_hours"] <= 720:
        raise Invalid("The interval must be between 1 and 720 hours.")
    if body["mode"] == "daily" and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", body["daily_time"]):
        raise Invalid("The daily time must look like 02:30 (UTC).")
    if not 1 <= body["retention_count"] <= 365:
        raise Invalid("Keep between 1 and 365 backups.")
    sealed = s["passphrase_sealed"]
    if not body["encrypt"]:
        sealed = ""
    elif body.get("passphrase"):
        if len(body["passphrase"]) < MIN_PASSPHRASE:
            raise Invalid(f"The passphrase must have at least {MIN_PASSPHRASE} characters.")
        sealed = Vault("ops").encrypt({"passphrase": body["passphrase"]})
    elif not sealed:
        raise Invalid("Set a passphrase to encrypt scheduled backups, or turn encryption off.")
    ops_store.kv_set(SCHEDULE_KEY, {
        "enabled": body["enabled"], "mode": body["mode"], "interval_hours": body["interval_hours"], "daily_time": body["daily_time"],
        "retention_count": body["retention_count"], "include_delta": body["include_delta"], "passphrase_sealed": sealed, "updated_at": _now(), "updated_by": actor})
    return schedule_view()


def retention() -> int:
    return _schedule()["retention_count"]


# ---------------------------------------------------------------- status and health

def health() -> dict[str, Any]:
    """Backup health for the operations page and the metrics: see the keys below."""
    s, state = _schedule(), ops_store.kv_get(STATE_KEY, {})
    slug = env_slug() or "default"
    items = list_manifests(slug)
    ok = [m for m in items if m["status"] == "ok"]
    failed = [m for m in items if m["status"] == "failed"]
    now = datetime.now(timezone.utc)
    last_ok_at = ok[0]["finished_at"] or ok[0]["created_at"] if ok else None
    age = round((now - _parse(last_ok_at)).total_seconds() / 3600, 2) if last_ok_at else None
    healthy: bool | None = None
    if s["enabled"]:
        window = 2 * (s["interval_hours"] if s["mode"] == "interval" else 24)
        healthy = age <= window if age is not None else (now - _parse(s["updated_at"])).total_seconds() / 3600 <= window
    nxt = next_run(s, state)
    return {"healthy": healthy, "age_hours": age, "last_ok_at": last_ok_at, "last_failed_at": (failed[0]["finished_at"] or failed[0]["created_at"]) if failed else None,
            "last_error": failed[0]["error"] if failed else None, "next_run_at": nxt.isoformat(timespec="seconds") if nxt else None, "count": len(ok),
            "total_bytes": sum(m.get("size_bytes") or 0 for m in ok), "schedule_enabled": bool(s["enabled"])}


def status() -> dict[str, Any]:
    slug = env_slug() or "default"
    run_now = next((m for m in list_manifests(slug) if m["status"] == "running"), None)
    return {**health(), "running": public(run_now) if run_now else None, "retention_count": retention()}


# ---------------------------------------------------------------- scheduler and start-up

_scheduler: threading.Thread | None = None
_scheduler_lock = threading.Lock()


def _instance_hooks(keep: int | None) -> Hooks:
    from app.stores import settings as settings_store

    def audit(actor: str, action: str, backup_id: str, details: dict[str, Any]) -> None:
        settings_store.record_audit(actor, action, "backup", backup_id, None, details)
    return Hooks(audit=audit, notify=True, keep=keep)


def instance_hooks() -> Hooks:
    return _instance_hooks(retention())


def _tick() -> None:
    s = _schedule()
    if not s["enabled"]:
        return
    state = ops_store.kv_get(STATE_KEY, {})
    due = next_run(s, state)
    if due is None or datetime.now(timezone.utc) < due:
        return
    ops_store.kv_set(STATE_KEY, {**state, "last_attempt_at": _now()})  # a failure waits for the next slot instead of retrying in a loop
    passphrase = None
    if s["passphrase_sealed"]:
        from app.git.vault import Vault, VaultError
        try:
            passphrase = Vault("ops").decrypt(s["passphrase_sealed"])["passphrase"]
        except (VaultError, KeyError) as e:
            slug = current().slug
            diagnostics.capture("background", "The scheduled backup could not start: its passphrase could not be unsealed", source="backup.run", group=f"environment:{slug}",
                                context={"environment": slug, "kind": "scheduled"})
            _record_failure(current(), f"The scheduled backup could not start: {e}")
            return
    try:
        manifest = run(current(), kind="scheduled", actor="system", include_delta=s["include_delta"], include_secrets=False, passphrase=passphrase,
                       note="Scheduled", hooks=instance_hooks())
        _audit_system("backup.create", manifest["id"], {"kind": "scheduled", "encrypted": manifest["encrypted"], "include_delta": s["include_delta"]})
    except Busy:
        ops_store.kv_set(STATE_KEY, {**state})  # another backup was running: try again at the next tick
    except BackupError as e:
        log.warning("scheduled backup failed: %s", e)
        _audit_system("backup.create", "-", {"kind": "scheduled", "error": str(e)}, outcome="failed")


def _audit_system(action: str, backup_id: str, details: dict[str, Any], outcome: str = "success") -> None:
    from app.stores import settings as settings_store
    settings_store.record_audit("system", action, "backup", backup_id, None, details, outcome)


def _record_failure(target: Target, error: str) -> None:
    manifest, fd = _begin(target, kind="scheduled", actor="system", include_delta=False, include_secrets=False, encrypted=False, note="Scheduled")
    try:
        manifest.update(status="failed", error=error[:500], stage=None, finished_at=_now(), duration_s=0.0)
        _write(target.slug, manifest)
    finally:
        _unlock(fd)
    _after(target, manifest, instance_hooks())


def _loop() -> None:
    while True:
        try:
            _tick()
        except Exception as e:  # noqa: BLE001 - the scheduler must outlive any single failure
            diagnostics.capture("background", e, source="scheduler:ops-backups")
            log.exception("backup scheduler")
        time.sleep(TICK_SECONDS)


def start_scheduler() -> None:
    """Start the daemon thread that runs scheduled backups (idempotent). Called from the application's lifespan hook."""
    global _scheduler
    if not workers.is_primary():
        return
    with _scheduler_lock:
        if _scheduler is not None and _scheduler.is_alive():
            return
        _scheduler = threading.Thread(target=_loop, name=SCHEDULER_THREAD, daemon=True)
        _scheduler.start()


def on_start() -> None:
    """Called once from the lifespan hook: record the audit entry of a restore that has just replaced this environment's state, then remove the marker."""
    if not workers.is_primary():
        return
    marker = data_root() / RESTORED_MARKER
    try:
        details = json.loads(marker.read_text())
    except (OSError, ValueError):
        return
    try:
        from app.stores import settings as settings_store
        settings_store.record_audit(details.get("actor", "system"), "backup.restore", "backup", details.get("backup_id"), None, details)
    finally:
        marker.unlink(missing_ok=True)


def read_schedule_row(db: Path) -> Any:
    """The raw `backup_schedule` kv value of an ops database file (used by an in-place restore to carry the schedule over); None when absent."""
    if not db.is_file():
        return None
    try:
        with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=10) as c:
            row = c.execute("select value from kv where key = ?", (SCHEDULE_KEY,)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None
