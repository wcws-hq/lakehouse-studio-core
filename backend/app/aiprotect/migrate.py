# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sealing of AI content that already exists (migration), re-sealing under a newer data key (key rotation), and the verifier.

Every store that seals AI content registers a `Target` at import time. A job walks the targets one after the other in batches of `BATCH_ROWS` rows
and pauses `THROTTLE_SECONDS` between batches, so the API stays responsive and no write lock is held for long. Progress is kept in the keyring
database (table `jobs`): the cursor of every target is committed after each batch, so a job resumes after a restart and never starts over. A batch
whose cursor was not committed (a crash between the Target's write and our commit) is processed again; `Target.reseal_batch` is idempotent, so that is
a no-op for rows that are already sealed under the current key.

Only one job runs at a time: `start` while one is queued or running returns that job.
"""
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from app import workers
from app.paths import data_dir, data_root

log = logging.getLogger("uvicorn.error")

BATCH_ROWS = 200  # rows a target seals or re-seals in one transaction
THROTTLE_SECONDS = 0.05  # pause between batches so readers and writers of the same database get the lock
LEASE_SECONDS = 120  # a running job whose owner process is not ours and whose heartbeat is older than this is adopted
MARKER_MIN_CHARS = 4
MARKER_MAX_CHARS = 200
SCAN_CHUNK_BYTES = 4 * 1024 * 1024
SCAN_MAX_FILE_BYTES = 4 * 1024 * 1024 * 1024  # a larger file is reported as not scanned instead of read for minutes
VERIFY_MAX_SECONDS = 240  # the whole file scan stops here and reports `incomplete`
SCAN_SUFFIXES = (".sqlite", ".sqlite3", ".sqlite-wal", ".db", ".db-wal")
ML_STORE_DIR = "ml"  # the MLflow store (backend database and artifacts) lives in data_dir("ml") (app/ml/__init__.py)
AUTO_MIGRATE_SETTING = "ai_protection.auto_migrate"
KINDS = ("migrate", "reseal")
ACTIVE = ("queued", "running")


class MigrationError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Target:
    """One store with sealed columns. See `ai-governance-contract.md`."""
    name: str
    label: str
    count: Callable[[], tuple[int, int]]  # (sealed rows, plaintext rows)
    reseal_batch: Callable[[int, str | None], tuple[int, str | None]]  # (limit, cursor) -> (rows processed, next cursor; None when the target is finished)
    plaintext_scan: Callable[[str], list[str]]  # marker -> ["table.column", ...] where it is still readable in clear on disk
    version_counts: Callable[[], dict[int, int]] | None = None  # data key version -> sealed rows, when the store can tell


_targets: dict[str, Target] = {}


def register_target(t: Target) -> None:
    """Idempotent: registering a name again replaces the earlier registration (module reload)."""
    _targets[t.name] = t


def targets() -> list[Target]:
    return sorted(_targets.values(), key=lambda t: t.name)


# ---------------------------------------------------------------- storage

_SCHEMA = """
create table if not exists jobs (
    id text primary key, kind text not null, state text not null, dry_run integer not null default 0,
    targets text not null default '{}', done integer not null default 0, total integer not null default 0,
    created_at text not null, started_at text, finished_at text, error text, actor text,
    owner_pid integer, heartbeat text, cancel_requested integer not null default 0, rate real not null default 0,
    key_version integer, info text not null default '{}'
)"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def _read() -> Iterator[Any]:
    from app.aiprotect import keyring  # local: keyring imports this module's Target through the package
    conn = keyring.connect()
    try:
        conn.execute(_SCHEMA)
        yield conn
    finally:
        conn.close()


@contextmanager
def _tx() -> Iterator[Any]:
    """One write transaction on the keyring database. Never call into `keyring` while inside it: that opens a second connection and waits for this one."""
    with _read() as conn:
        conn.execute("begin immediate")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _row(job_id: str | None) -> Any:
    with _read() as c:
        if job_id:
            return c.execute("select * from jobs where id = ?", (job_id,)).fetchone()
        return c.execute("select * from jobs order by created_at desc, rowid desc limit 1").fetchone()


# ---------------------------------------------------------------- status

def _percent(done: int, total: int, finished: bool) -> float:
    if finished:
        return 100.0
    if total <= 0:
        return 0.0
    return round(min(100.0, 100.0 * done / total), 1)


def _public(row: Any) -> dict[str, Any]:
    progress = json.loads(row["targets"])
    finished = row["state"] == "done"
    rate = float(row["rate"] or 0)
    remaining = max(0, row["total"] - row["done"])
    out_targets = {name: {"state": t["state"], "done": t["done"], "total": t["total"], "percent": _percent(t["done"], t["total"], t["state"] == "done"),
                          "plaintext": t["plaintext"], "sealed": t["sealed"]} for name, t in progress.items()}
    return {"id": row["id"], "kind": row["kind"], "state": row["state"], "dry_run": bool(row["dry_run"]), "done": row["done"], "total": row["total"],
            "percent": _percent(row["done"], row["total"], finished), "rows_per_second": round(rate, 1),
            "eta_seconds": round(remaining / rate) if row["state"] == "running" and rate > 0 else None,
            "targets": out_targets, "error": row["error"], "actor": row["actor"], "created_at": row["created_at"],
            "started_at": row["started_at"], "finished_at": row["finished_at"], "retired_key_versions": json.loads(row["info"]).get("retired", [])}


def status(job_id: str | None = None) -> dict[str, Any]:
    """The job `job_id`, else the running one, else the last one; {"state": "none"} when no job ever ran."""
    row = _row(job_id)
    if row is None:
        if job_id:
            raise MigrationError("no such job", 404)
        return {"id": None, "state": "none", "kind": None, "dry_run": False, "done": 0, "total": 0, "percent": 0.0, "rows_per_second": 0.0, "eta_seconds": None,
                "targets": {}, "error": None, "actor": None, "created_at": None, "started_at": None, "finished_at": None, "retired_key_versions": []}
    return _public(row)


# ---------------------------------------------------------------- runner

_lock = threading.Lock()
_runners: dict[str, threading.Thread] = {}


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _orphaned(row: Any) -> bool:
    """An active job that no thread of ours runs and that no live process owns."""
    t = _runners.get(row["id"])
    if t is not None and t.is_alive():
        return False
    if row["owner_pid"] == os.getpid():
        return True
    beat = row["heartbeat"]
    stale = beat is None or (datetime.now(timezone.utc) - datetime.fromisoformat(beat)).total_seconds() > LEASE_SECONDS
    return stale or not _pid_alive(row["owner_pid"])


def _spawn(job_id: str) -> None:
    workers.require_primary("the AI content migration")
    t = threading.Thread(target=_run, args=(job_id,), name=f"ai-migrate-{job_id[:8]}", daemon=True)
    _runners[job_id] = t
    t.start()


def _claim_active(c: Any) -> tuple[Any, bool]:
    """(the queued or running job, whether this process must run it)."""
    row = c.execute("select * from jobs where state in ('queued','running') order by created_at desc limit 1").fetchone()
    if row is None:
        return None, False
    adopt = _orphaned(row)
    if adopt:
        c.execute("update jobs set owner_pid = ?, heartbeat = ? where id = ?", (os.getpid(), _now(), row["id"]))
    return row, adopt


def start(kind: str, dry_run: bool = False, actor: str | None = None) -> dict[str, Any]:
    """Begin a job, or return the one that is already queued or running (so a double submit or a retry is harmless). `created` says which of the two."""
    workers.require_primary("the AI content migration")
    if kind not in KINDS:
        raise MigrationError(f"kind must be one of {', '.join(KINDS)}", 422)
    if not dry_run:
        from app.aiprotect import sealing_enabled
        if not sealing_enabled():
            raise MigrationError("AI data protection is turned off; turn it on before sealing or re-sealing existing content", 409)
    created = False
    with _lock:
        with _tx() as c:
            row, adopt = _claim_active(c)
            if row is None:
                created = True
                job_id = uuid.uuid4().hex[:12]
                c.execute("insert into jobs (id, kind, state, dry_run, created_at, actor, owner_pid, heartbeat) values (?,?,?,?,?,?,?,?)",
                          (job_id, kind, "queued", int(dry_run), _now(), actor, os.getpid(), _now()))
                adopt = True
            else:
                job_id = row["id"]
        if adopt:
            _spawn(job_id)
    return {**status(job_id), "created": created}


def cancel(job_id: str) -> dict[str, Any]:
    """Ask a queued or running job to stop after its current batch. Finished jobs are returned unchanged."""
    with _lock:
        with _tx() as c:
            row = c.execute("select * from jobs where id = ?", (job_id,)).fetchone()
            if row is None:
                raise MigrationError("no such job", 404)
            if row["state"] in ACTIVE:
                if _orphaned(row):
                    c.execute("update jobs set state = 'cancelled', finished_at = ? where id = ?", (_now(), job_id))
                else:
                    c.execute("update jobs set cancel_requested = 1 where id = ?", (job_id,))
    return status(job_id)


def resume() -> dict[str, Any] | None:
    """Continue a job a dead process left running (called once at startup). Returns the job, or None when nothing needed resuming."""
    with _lock:
        with _tx() as c:
            row, adopt = _claim_active(c)
        if row is None or not adopt:
            return None
        _spawn(row["id"])
        return status(row["id"])


def auto_start() -> dict[str, Any] | None:
    """Start a migration when sealing is on, the setting allows it and some target still holds plaintext rows. Idempotent."""
    from app.aiprotect import sealing_enabled
    from app.stores import settings
    if not sealing_enabled() or not settings.get_setting(AUTO_MIGRATE_SETTING):
        return None
    for t in targets():
        if t.count()[1] > 0:
            return start("migrate", actor="system")
    return None


def _startup() -> None:
    try:
        if resume() is None:
            auto_start()
    except Exception:  # noqa: BLE001 - a failing migration must never stop the server from starting
        log.exception("AI content migration could not start")


def on_startup() -> None:
    """Called from the app lifespan. Runs in a thread: counting plaintext rows may take a moment and must not delay the server."""
    threading.Thread(target=_startup, name="ai-migrate-startup", daemon=True).start()


def _run(job_id: str) -> None:
    try:
        _execute(job_id)
    except Exception as e:  # noqa: BLE001 - recorded on the job; BaseException (a killed thread) leaves the job running for `resume`
        log.exception("AI migration job %s failed", job_id)
        _finish(job_id, "failed", str(e)[:500] or e.__class__.__name__)
    finally:
        with _lock:
            _runners.pop(job_id, None)


def _finish(job_id: str, state: str, error: str | None = None, info: dict[str, Any] | None = None) -> None:
    with _tx() as c:
        c.execute("update jobs set state = ?, error = ?, finished_at = ?, info = coalesce(?, info) where id = ? and state in ('queued','running')",
                  (state, error, _now(), json.dumps(info) if info is not None else None, job_id))


def _save(job_id: str, progress: dict[str, Any], rate: float) -> bool:
    """Commit the cursors and counts. False when the job was cancelled (or ended) meanwhile."""
    done = sum(t["done"] for t in progress.values())
    with _tx() as c:
        cur = c.execute("update jobs set targets = ?, done = ?, total = ?, rate = ?, heartbeat = ?, owner_pid = ? where id = ? and state = 'running'",
                        (json.dumps(progress), done, sum(t["total"] for t in progress.values()), rate, _now(), os.getpid(), job_id))
        if cur.rowcount == 0:
            return False
        return not c.execute("select cancel_requested from jobs where id = ?", (job_id,)).fetchone()["cancel_requested"]


def _execute(job_id: str) -> None:
    from app.aiprotect import authz
    with _tx() as c:
        job = c.execute("select * from jobs where id = ?", (job_id,)).fetchone()
        if job is None or job["state"] not in ACTIVE:
            return
        c.execute("update jobs set state = 'running', started_at = coalesce(started_at, ?), heartbeat = ?, owner_pid = ? where id = ?",
                  (_now(), _now(), os.getpid(), job_id))
    kind, dry_run = job["kind"], bool(job["dry_run"])
    progress: dict[str, Any] = json.loads(job["targets"])
    if not progress:  # first start of this job; a resumed job keeps its cursors
        for t in targets():
            sealed, plain = t.count()
            nothing = (plain == 0) if kind == "migrate" else (sealed + plain == 0)
            progress[t.name] = {"state": "done" if nothing or dry_run else "pending", "cursor": None, "done": 0, "total": 0 if nothing else sealed + plain,
                                "sealed": sealed, "plaintext": plain}
        from app.aiprotect import keyring
        version = keyring.current_version()
        with _tx() as c:
            c.execute("update jobs set key_version = ? where id = ?", (version, job_id))
        if not _save(job_id, progress, 0.0):
            return _finish_cancelled(job_id)
    if dry_run:
        return _finish(job_id, "done")
    by_name = {t.name: t for t in targets()}
    run_started, run_rows = time.monotonic(), 0
    with authz.system(f"ai-protection {kind} job {job_id}"):  # one audit row for the whole job
        for name, entry in progress.items():
            t = by_name.get(name)
            if t is None or entry["state"] == "done":
                continue
            entry["state"] = "running"
            while True:
                processed, nxt = t.reseal_batch(BATCH_ROWS, entry["cursor"])
                if nxt is not None and nxt == entry["cursor"] and processed == 0:
                    raise MigrationError(f"target {name} did not advance past cursor {nxt}")
                entry["done"] += processed
                entry["cursor"] = nxt
                run_rows += processed
                if nxt is None:
                    entry["state"] = "done"
                if not _save(job_id, progress, run_rows / max(time.monotonic() - run_started, 1e-6)):
                    return _finish_cancelled(job_id)
                if nxt is None:
                    break
                time.sleep(THROTTLE_SECONDS)
    info = {"retired": _retire_drained(job_id)} if kind == "reseal" else None
    _finish(job_id, "done", info=info)
    if _rotated_during(job_id):  # rows this job sealed under the older key still need the newer one: one more pass
        start("reseal", actor=job["actor"])


def _finish_cancelled(job_id: str) -> None:
    _finish(job_id, "cancelled")


def _rotated_during(job_id: str) -> bool:
    from app.aiprotect import keyring
    with _read() as c:
        started_with = c.execute("select key_version from jobs where id = ?", (job_id,)).fetchone()["key_version"]
    return started_with is not None and keyring.current_version() != started_with


def _retire_drained(job_id: str) -> list[int]:
    """After a completed reseal, retire every data key older than the one the job sealed under. `rotation.retire_data_key` refuses a version that a
    target still reports rows on. A rotation that happened while the job ran leaves its own newer rows to the next job."""
    from app.aiprotect import keyring, rotation
    with _read() as c:
        started_with = c.execute("select key_version from jobs where id = ?", (job_id,)).fetchone()["key_version"]
    if started_with is None or keyring.current_version() != started_with:
        return []
    retired: list[int] = []
    for v in keyring.data_key_versions():
        if v >= started_with:
            continue
        try:
            if rotation.retire_data_key(v):
                retired.append(v)
        except Exception as e:  # noqa: BLE001 - already retired, or still referenced: left for a later job
            log.info("data key version %s not retired: %s", v, e)
    return retired


# ---------------------------------------------------------------- verifier

def _scan_file(path: Path, needle: bytes, deadline: float) -> bool | None:
    """True when `needle` occurs in the file; None when the time ran out first. Reads in chunks that overlap by len(needle) - 1."""
    keep = len(needle) - 1
    tail = b""
    with path.open("rb") as f:
        while chunk := f.read(SCAN_CHUNK_BYTES):
            if needle in tail + chunk:
                return True
            tail = (tail + chunk)[-keep:] if keep else b""
            if time.monotonic() > deadline:
                return None
    return False


def _scan_paths() -> Iterator[Path]:
    seen: set[Path] = set()
    ml = data_dir(ML_STORE_DIR)
    for root, whole in ((data_root(), False), (ml, True)):
        for base, _dirs, files in os.walk(root):
            for name in files:
                p = Path(base) / name
                if p not in seen and (whole or name.endswith(SCAN_SUFFIXES)):
                    seen.add(p)
                    yield p


def verify(marker: str | None = None) -> dict[str, Any]:
    """Assert that nothing is stored in clear: every target reports 0 plaintext rows and, when a unique `marker` is given, it is found nowhere on
    disk (targets' own columns, and the raw bytes of every sqlite or db file under the data root and of the whole MLflow store)."""
    if marker is not None and not MARKER_MIN_CHARS <= len(marker) <= MARKER_MAX_CHARS:
        raise MigrationError(f"marker must be {MARKER_MIN_CHARS} to {MARKER_MAX_CHARS} characters", 422)
    rows: dict[str, int] = {}
    hits: list[str] = []
    errors: list[str] = []
    for t in targets():
        try:
            rows[t.name] = t.count()[1]
            if marker:
                hits += [f"{t.name}: {where}" for where in t.plaintext_scan(marker)]
        except Exception as e:  # noqa: BLE001 - a target that cannot answer means the store is not verified
            errors.append(f"{t.name}: {str(e)[:200]}")
    files = scanned = 0
    incomplete = False
    if marker:
        needle = marker.encode()
        deadline = time.monotonic() + VERIFY_MAX_SECONDS
        for p in _scan_paths():
            try:
                size = p.stat().st_size
                if size > SCAN_MAX_FILE_BYTES:
                    errors.append(f"{p}: larger than {SCAN_MAX_FILE_BYTES // 2**30} GiB, not scanned")
                    continue
                found = _scan_file(p, needle, deadline)
            except OSError as e:
                errors.append(f"{p}: {e.strerror or e.__class__.__name__}")
                continue
            if found is None:
                incomplete = True
                break
            files += 1
            scanned += size
            if found:
                hits.append(str(p))
    ok = not errors and not incomplete and not hits and not any(rows.values())
    return {"ok": ok, "plaintext_rows_by_target": rows, "marker_hits": hits, "scanned_files": files, "scanned_bytes": scanned, "incomplete": incomplete, "errors": errors}
