# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for jobs, job runs, task runs and dbt run history. Timestamps are epoch milliseconds."""
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from app import retry
from app.paths import data_file

DB_PATH = data_file("jobs.sqlite")

ACTIVE_RUN = ("pending", "running")

# Task-level settings kept next to the task config; stored per task run so a run reflects the job as it was launched.
TASK_SPEC_KEYS = ("description", "run_if", "outcomes", "timeout_seconds", "position", "retry")

_SCHEMA = """
create table if not exists jobs (
    id integer primary key autoincrement,
    name text not null,
    description text not null default '',
    kind text not null default 'job',
    owner text not null,
    tasks text not null,
    schedule text,
    tags text not null default '{}',
    max_concurrent integer not null default 1,
    created_at integer not null,
    updated_at integer not null,
    next_run_at integer
);
create table if not exists job_favorites (
    username text not null,
    job_id integer not null,
    primary key (username, job_id)
);
create table if not exists job_runs (
    id integer primary key autoincrement,
    job_id integer not null,
    job_name text not null,
    kind text not null,
    trigger text not null,
    status text not null,
    run_as text not null,
    created_at integer not null,
    start_time integer,
    end_time integer,
    error text
);
create index if not exists job_runs_job on job_runs(job_id);
create index if not exists job_runs_started on job_runs(coalesce(start_time, created_at) desc, id desc);
create table if not exists task_runs (
    run_id integer not null,
    task_key text not null,
    type text not null,
    depends_on text not null,
    config text not null,
    retries integer not null default 0,
    status text not null,
    attempt integer not null default 0,
    start_time integer,
    end_time integer,
    log text not null default '',
    dbt_run_id integer,
    error text,
    primary key (run_id, task_key)
);
create table if not exists dbt_runs (
    id integer primary key autoincrement,
    command text not null,
    args text not null,
    origin text not null default 'ui',
    status text not null,
    created_at integer not null,
    start_time integer,
    end_time integer,
    returncode integer,
    log text not null default '',
    nodes text not null default '[]',
    summary text not null default '{}'
);
-- The versions of a job and of each of its tasks (system.lakeflow.jobs and job_tasks): one row per change, a deletion is a row with delete_time set.
-- `hash` is the content hash of what the row describes, so a save that changes nothing adds no row. Times are epoch milliseconds.
create table if not exists job_versions (
    id integer primary key autoincrement,
    job_id integer not null,
    hash text not null,
    change_time integer not null,
    delete_time integer,
    create_time integer not null,
    name text not null,
    description text not null,
    owner text not null,
    run_as text,
    tags text not null,
    trigger_type text,
    trigger text,
    paused integer,
    timeout_seconds integer not null
);
create index if not exists job_versions_job on job_versions(job_id, id desc);
create table if not exists job_task_versions (
    id integer primary key autoincrement,
    job_id integer not null,
    task_key text not null,
    hash text not null,
    change_time integer not null,
    delete_time integer,
    task_type text not null,
    depends_on text not null,
    timeout_seconds integer not null
);
create index if not exists job_task_versions_task on job_task_versions(job_id, task_key, id desc);
"""

_lock = threading.RLock()
_ready = False

_JSON_JOB = ("tasks", "schedule", "tags", "parameters", "continuous", "file_arrival", "trigger_state", "notifications", "default_retry")

# Columns added after the first release; applied to databases created before them.
_MIGRATIONS = (
    ("jobs", "parameters", "text not null default '[]'"),
    ("jobs", "continuous", "text"),
    ("jobs", "file_arrival", "text"),
    ("jobs", "trigger_state", "text"),
    ("jobs", "notifications", "text not null default '{}'"),
    ("job_runs", "parameters", "text not null default '{}'"),
    ("task_runs", "spec", "text not null default '{}'"),
    ("task_runs", "output", "text"),
    ("job_runs", "git", "text"),
    ("task_runs", "attempts", "text not null default '[]'"),
    ("jobs", "default_retry", "text"),
    ("job_runs", "repairs", "integer not null default 0"),
    ("job_runs", "idempotency_token", "text"),
    ("jobs", "run_as", "text"),  # the identity every run executes as; null: whoever started the run, unattended runs as the owner
    ("jobs", "created_by", "text"),  # immutable, unlike owner; unknown when the creation version is gone
    ("jobs", "timeout_seconds", "integer not null default 0"),
    ("jobs", "hidden", "integer not null default 0"),  # 1: the one-time job behind a run submitted through /api/2.1/jobs/runs/submit; never listed or scheduled
    ("job_runs", "started_by", "text"),
    ("job_runs", "timed_out", "integer not null default 0"),
    ("task_runs", "parent", "text"),  # an iteration of a for each task: the key of that task
    ("task_runs", "iteration", "integer"),
    ("task_runs", "input", "text"),
    ("task_runs", "uid", "integer"),  # the id of this task run for the Jobs API (offset by TASK_RUN_ID_BASE there), unique across runs
)

TASK_RUN_ID_BASE = 1_000_000_000  # task run ids of the /api/2.1/jobs API sit above every job run id, so one number names one run


def _migrate_retries(c: sqlite3.Connection) -> None:
    """Before retry policies a task had a number of immediate retries on any error. Give every stored task (and task run, so a repair of an old run
    behaves the same) the explicit policy it ran with. Idempotent: rows that already carry a `retry` key are left alone."""
    legacy = retry.IMMEDIATE.model_dump()
    for job_id, raw in c.execute("select id, tasks from jobs").fetchall():
        tasks = json.loads(raw)
        pending = [t for t in tasks if "retry" not in t]
        for t in pending:
            t["retry"] = legacy if t.get("retries") else None
        if pending:
            c.execute("update jobs set tasks=? where id=?", (json.dumps(tasks), job_id))
    for run_id, key, retries, raw in c.execute("select run_id, task_key, retries, spec from task_runs where spec not like '%\"retry\"%'").fetchall():
        c.execute("update task_runs set spec=? where run_id=? and task_key=?", (json.dumps({**json.loads(raw), "retry": legacy if retries else None}), run_id, key))


def _migrate_task_uids(c: sqlite3.Connection) -> None:
    """Give task runs written before task run ids existed one each, in the order they were written. Idempotent: rows that have one are left alone."""
    if c.execute("select 1 from task_runs where uid is null limit 1").fetchone():
        base = c.execute("select coalesce(max(uid), 0) from task_runs").fetchone()[0]
        c.execute("update task_runs set uid = ? + rowid where uid is null", (base,))
    c.execute("create index if not exists task_runs_uid on task_runs(uid)")
    c.execute("create index if not exists task_runs_parent on task_runs(run_id, parent)")


def _migrate_favorites(c: sqlite3.Connection) -> None:
    """A star used to be one flag on the job, shared by everyone. It is now one row per person: a star set before the change is kept for the job's owner
    (the person who set it is not recorded) and the flag column is dropped. Idempotent: databases without the column are left alone."""
    if "favorite" in {r[1] for r in c.execute("pragma table_info(jobs)")}:
        c.execute("insert or ignore into job_favorites(username, job_id) select owner, id from jobs where favorite=1")
        c.execute("alter table jobs drop column favorite")


def _migrate_versions(c: sqlite3.Connection) -> None:
    """Jobs saved before the history existed get it now: one first version each, dated at the job's last update. Idempotent: a job that has a version is left alone."""
    for row in c.execute("select * from jobs where hidden=0 and id not in (select job_id from job_versions)").fetchall():
        job = _job(row)
        _record_versions(c, job, job["updated_at"])  # type: ignore[index]


def now_ms() -> int:
    return int(time.time() * 1000)


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    with _lock:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            if not _ready:
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                for table, column, decl in _MIGRATIONS:
                    if column not in {r[1] for r in c.execute(f"pragma table_info({table})")}:
                        c.execute(f"alter table {table} add column {column} {decl}")
                        if table == "jobs" and column == "created_by":
                            # Recover only creation records, before seeding history for older jobs.
                            c.execute("update jobs set created_by = (select case when change_time = create_time then owner end"
                                      " from job_versions where job_id = jobs.id order by id limit 1)")
                _migrate_retries(c)
                _migrate_favorites(c)
                _migrate_task_uids(c)
                _migrate_versions(c)
                _ready = True
            yield c
            c.commit()
        finally:
            c.close()


def _loads(row: sqlite3.Row | None, keys: tuple[str, ...]) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for k in keys:
        if k in d and d[k] is not None:
            d[k] = json.loads(d[k])
    return d


def init_interrupted() -> None:
    """Runs that were active when the previous process died can never finish; close them out."""
    t = now_ms()
    with _db() as c:
        c.execute("update job_runs set status='failed', end_time=?, error='Interrupted by server restart' where status in ('pending','running')", (t,))
        c.execute("update task_runs set status='failed', end_time=?, error='Interrupted by server restart' where status='running'", (t,))
        c.execute("update task_runs set status='skipped' where status='pending' and run_id in (select id from job_runs where error='Interrupted by server restart')")
        c.execute("update dbt_runs set status='error', end_time=?, returncode=-1, "
                  "log=case when coalesce(log, '') = '' then '' else log || char(10) end || 'Interrupted by server restart' "
                  "where status in ('pending','running')", (t,))


# ---------------------------------------------------------------- jobs

def _job(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return _loads(row, _JSON_JOB)


def create_job(data: dict[str, Any]) -> dict[str, Any]:
    t = now_ms()
    with _db() as c:
        cur = c.execute(
            "insert into jobs(name, description, kind, owner, created_by, tasks, schedule, tags, max_concurrent, created_at, updated_at, next_run_at,"
            " parameters, continuous, file_arrival, trigger_state, notifications, default_retry, run_as, timeout_seconds, hidden)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (data["name"], data["description"], data["kind"], data["owner"], data["owner"], json.dumps(data["tasks"]),
             _dump(data["schedule"]), json.dumps(data["tags"]), data["max_concurrent"], t, t, data.get("next_run_at"),
             json.dumps(data.get("parameters", [])), _dump(data.get("continuous")), _dump(data.get("file_arrival")),
             _dump(data.get("trigger_state")), json.dumps(data.get("notifications") or _NO_NOTIFICATIONS), _dump(data.get("default_retry")),
             data.get("run_as"), data.get("timeout_seconds", 0), 1 if data.get("hidden") else 0))
        job = _job(c.execute("select * from jobs where id=?", (cur.lastrowid,)).fetchone())
        _record_versions(c, job, t)  # type: ignore[arg-type]
        return job  # type: ignore[return-value]


_NO_NOTIFICATIONS = {"destinations": [], "mute_skipped": False, "mute_canceled": False}


def _dump(value: Any) -> str | None:
    return json.dumps(value) if value is not None else None


# What a save replaces. `next_run_at` and `trigger_state` are the scheduler's own bookkeeping (when the job fires next, which files a watched folder held), not settings: a save
# that changes nothing else leaves both alone, so an overdue fire is not pushed out and a watched folder is not scanned again from nothing.
_SETTINGS = ("name", "description", "tasks", "schedule", "continuous", "file_arrival", "parameters", "notifications", "tags", "max_concurrent", "default_retry")
_OPTIONAL = ("run_as", "timeout_seconds")  # replaced only when the caller carries them


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value: Any) -> str:
    """The content hash of `value`: sha256 of its canonical JSON, the approach of `env.assets.payload_hash` (repeated here, that module imports this store)."""
    return hashlib.sha256(_canon(value).encode("utf-8")).hexdigest()


def _settings(job: dict[str, Any]) -> dict[str, Any]:
    out = {k: job.get(k) for k in _SETTINGS}
    out["parameters"] = job.get("parameters") or []
    out["notifications"] = job.get("notifications") or _NO_NOTIFICATIONS  # a database from before notifications holds '{}'
    return out


def same_settings(current: dict[str, Any], data: dict[str, Any]) -> bool:
    """True when saving `data` over the stored job `current` would change nothing: the same settings (content only: no ids, times or scheduler state), and the same `run_as`
    and `timeout_seconds` where `data` carries them. The task positions on the canvas count, so moving a task is still saved."""
    return _canon(_settings(current)) == _canon(_settings(data)) and all(current.get(k) == data[k] for k in _OPTIONAL if k in data)


def _trigger(job: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None, bool | None]:
    """The trigger of a job as the history keeps it: Databricks' trigger type, one struct of the details, and whether the trigger is paused. A job has at most one trigger."""
    blank = {"type": None, "cron_expression": None, "timezone": None, "path": None, "min_interval_seconds": None, "wait_seconds": None, "paused": None}
    if s := job.get("schedule"):
        return "CRON", {**blank, "type": "CRON", "cron_expression": s["cron"], "timezone": s.get("timezone"), "paused": bool(s.get("paused"))}, bool(s.get("paused"))
    if c := job.get("continuous"):
        return "CONTINUOUS", {**blank, "type": "CONTINUOUS", "paused": bool(c.get("paused"))}, bool(c.get("paused"))
    if f := job.get("file_arrival"):
        return "FILE_ARRIVAL", {**blank, "type": "FILE_ARRIVAL", "path": f["path"], "min_interval_seconds": f.get("min_interval_seconds"),
                                "wait_seconds": f.get("wait_seconds"), "paused": False}, False
    return None, None, None


def _task_versions(c: sqlite3.Connection, job_id: int) -> dict[str, sqlite3.Row]:
    """The newest history row of every task the job ever had."""
    rows = c.execute("select * from job_task_versions where id in (select max(id) from job_task_versions where job_id=? group by task_key)", (job_id,))
    return {r["task_key"]: r for r in rows}


def _record_versions(c: sqlite3.Connection, job: dict[str, Any], t: int) -> None:
    """Writes the history rows of `job` as it is now, in the caller's transaction: one `job_versions` row when the job's content differs from its newest version, and one
    `job_task_versions` row for each task that is new or changed (a task that is gone gets a row with `delete_time`). A task's place on the canvas is not content. The one-time
    jobs behind submitted runs are not recorded."""
    if job.get("hidden"):
        return
    tasks = [{k: v for k, v in task.items() if k != "position"} for task in job["tasks"]]
    digest = _digest({**_settings({**job, "tasks": tasks}), "owner": job["owner"], "run_as": job.get("run_as"), "timeout_seconds": job.get("timeout_seconds") or 0})
    last = c.execute("select hash, delete_time from job_versions where job_id=? order by id desc limit 1", (job["id"],)).fetchone()
    if last is None or last["delete_time"] is not None or last["hash"] != digest:
        trigger_type, trigger, paused = _trigger(job)
        c.execute("insert into job_versions(job_id, hash, change_time, create_time, name, description, owner, run_as, tags, trigger_type, trigger, paused, timeout_seconds)"
                  " values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (job["id"], digest, t, job["created_at"], job["name"], job["description"], job["owner"], job.get("run_as"), json.dumps(job["tags"]), trigger_type, _dump(trigger),
                   None if paused is None else int(paused), job.get("timeout_seconds") or 0))
    known = _task_versions(c, job["id"])
    for task in tasks:
        h, prior = _digest(task), known.get(task["task_key"])
        if prior is None or prior["delete_time"] is not None or prior["hash"] != h:
            c.execute("insert into job_task_versions(job_id, task_key, hash, change_time, task_type, depends_on, timeout_seconds) values (?,?,?,?,?,?,?)",
                      (job["id"], task["task_key"], h, t, task["type"], json.dumps(task.get("depends_on") or []), task.get("timeout_seconds") or 0))
    kept = {task["task_key"] for task in tasks}
    for key, prior in known.items():
        if key not in kept and prior["delete_time"] is None:
            _record_task_deleted(c, prior["id"], t)


def _record_task_deleted(c: sqlite3.Connection, version_id: int, t: int) -> None:
    c.execute("insert into job_task_versions(job_id, task_key, hash, change_time, delete_time, task_type, depends_on, timeout_seconds)"
              " select job_id, task_key, hash, ?1, ?1, task_type, depends_on, timeout_seconds from job_task_versions where id=?2", (t, version_id))


def _record_deleted(c: sqlite3.Connection, job_id: int, t: int) -> None:
    """The deletion of a job: a row with `delete_time` for the job and for each task it still had."""
    last = c.execute("select id, delete_time from job_versions where job_id=? order by id desc limit 1", (job_id,)).fetchone()
    if last is None or last["delete_time"] is not None:
        return
    c.execute("insert into job_versions(job_id, hash, change_time, delete_time, create_time, name, description, owner, run_as, tags, trigger_type, trigger, paused, timeout_seconds)"
              " select job_id, hash, ?1, ?1, create_time, name, description, owner, run_as, tags, trigger_type, trigger, paused, timeout_seconds from job_versions where id=?2",
              (t, last["id"]))
    for prior in _task_versions(c, job_id).values():
        if prior["delete_time"] is None:
            _record_task_deleted(c, prior["id"], t)


HISTORY_RETENTION_DAYS = 365  # Databricks' free retention of system.lakeflow.jobs and job_tasks
_HISTORY_KEYS = {"job_versions": "job_id", "job_task_versions": "job_id, task_key"}


def versions(table: str) -> list[dict[str, Any]]:
    """The rows of `job_versions` or `job_task_versions` that are inside the retention window, and the newest row of every job or task however old, newest change first."""
    key = _HISTORY_KEYS[table]
    floor = now_ms() - HISTORY_RETENTION_DAYS * 86_400_000
    with _db() as c:
        return [dict(r) for r in c.execute(f"select * from {table} where change_time >= ? or id in (select max(id) from {table} group by {key}) order by change_time desc, id desc", (floor,))]


def purge_old_versions(before_ms: int) -> int:
    """Delete history rows older than `before_ms` except the newest row of every job and task (what is left says how the job or task ended). Returns how many rows went;
    calling it again removes nothing more."""
    with _db() as c:
        return sum(c.execute(f"delete from {table} where change_time < ? and id not in (select max(id) from {table} group by {key})", (before_ms,)).rowcount
                   for table, key in _HISTORY_KEYS.items())


def update_job(job_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
    """Replace a job's settings. `run_as` and `timeout_seconds` change only when `data` carries them, so callers that predate them keep what is stored. Settings that equal the
    stored ones change nothing: no write, `updated_at` and `next_run_at` stay, no history row, and the stored job is returned."""
    optional = [k for k in _OPTIONAL if k in data]
    with _db() as c:
        current = _job(c.execute("select * from jobs where id=?", (job_id,)).fetchone())
        if current is None or same_settings(current, data):
            return current
        t = now_ms()
        c.execute(
            "update jobs set name=?, description=?, tasks=?, schedule=?, tags=?, max_concurrent=?, updated_at=?, next_run_at=?,"
            " parameters=?, continuous=?, file_arrival=?, trigger_state=?, notifications=?, default_retry=?" + "".join(f", {k}=?" for k in optional) + " where id=?",
            (data["name"], data["description"], json.dumps(data["tasks"]), _dump(data["schedule"]), json.dumps(data["tags"]),
             data["max_concurrent"], t, data.get("next_run_at"), json.dumps(data.get("parameters", [])), _dump(data.get("continuous")),
             _dump(data.get("file_arrival")), _dump(data.get("trigger_state")), json.dumps(data.get("notifications") or _NO_NOTIFICATIONS),
             _dump(data.get("default_retry")), *(data[k] for k in optional), job_id))
        job = _job(c.execute("select * from jobs where id=?", (job_id,)).fetchone())
        _record_versions(c, job, t)  # type: ignore[arg-type]
        return job


def get_job(job_id: int) -> dict[str, Any] | None:
    with _db() as c:
        return _job(c.execute("select * from jobs where id=?", (job_id,)).fetchone())


def owner_index() -> dict[str, str]:
    """Every job id (as text), hidden ones too, with its creator, in one query (the resolver's bulk mode)."""
    with _db() as c:
        return {str(r["id"]): r["owner"] for r in c.execute("select id, owner from jobs")}


def list_jobs(include_hidden: bool = False) -> list[dict[str, Any]]:
    """Every saved job by name. The one-time jobs behind submitted runs (`hidden`) are left out unless asked for."""
    with _db() as c:
        where = "" if include_hidden else " where hidden=0"
        return [_job(r) for r in c.execute(f"select * from jobs{where} order by lower(name)")]  # type: ignore[misc]


def favorites_of(username: str) -> set[int]:
    with _db() as c:
        return {r[0] for r in c.execute("select job_id from job_favorites where username=?", (username,))}


def set_favorite(username: str, job_id: int, favorite: bool) -> None:
    with _db() as c:
        if favorite:
            c.execute("insert or ignore into job_favorites(username, job_id) values (?,?)", (username, job_id))
        else:
            c.execute("delete from job_favorites where username=? and job_id=?", (username, job_id))


def set_owner(job_id: int, owner: str) -> None:
    with _db() as c:
        row = c.execute("select owner from jobs where id=?", (job_id,)).fetchone()
        if row is None or row["owner"] == owner:
            return
        t = now_ms()
        c.execute("update jobs set owner=?, updated_at=? where id=?", (owner, t, job_id))
        _record_versions(c, _job(c.execute("select * from jobs where id=?", (job_id,)).fetchone()), t)  # type: ignore[arg-type]


def set_run_as(job_id: int, run_as: str | None) -> None:
    with _db() as c:
        row = c.execute("select run_as from jobs where id=?", (job_id,)).fetchone()
        if row is None or row["run_as"] == run_as:
            return
        t = now_ms()
        c.execute("update jobs set run_as=?, updated_at=? where id=?", (run_as, t, job_id))
        _record_versions(c, _job(c.execute("select * from jobs where id=?", (job_id,)).fetchone()), t)  # type: ignore[arg-type]


def set_next_run(job_id: int, next_run_at: int | None) -> None:
    with _db() as c:
        c.execute("update jobs set next_run_at=? where id=?", (next_run_at, job_id))


def due_jobs(t: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [_job(r) for r in c.execute("select * from jobs where next_run_at is not null and next_run_at <= ?", (t,))]  # type: ignore[misc]


def delete_job(job_id: int) -> None:
    with _db() as c:
        _record_deleted(c, job_id, now_ms())
        c.execute("delete from task_runs where run_id in (select id from job_runs where job_id=?)", (job_id,))
        c.execute("delete from job_runs where job_id=?", (job_id,))
        c.execute("delete from job_favorites where job_id=?", (job_id,))
        c.execute("delete from jobs where id=?", (job_id,))


# ---------------------------------------------------------------- job runs

def run_by_token(job_id: int, token: str) -> int | None:
    """The run an earlier Run now with this idempotency token started, if it still exists."""
    with _db() as c:
        row = c.execute("select id from job_runs where job_id=? and idempotency_token=?", (job_id, token)).fetchone()
        return row[0] if row else None


def submit_run_by_token(owner: str, token: str) -> int | None:
    """The run an earlier `runs/submit` by `owner` with this idempotency token started, if it still exists. Each submitted run has a job of its own, so the token is
    looked up across the one-time jobs of that person."""
    with _db() as c:
        row = c.execute("select r.id from job_runs r join jobs j on j.id = r.job_id where j.hidden=1 and j.owner=? and r.idempotency_token=?", (owner, token)).fetchone()
        return row[0] if row else None


def _next_uid(c: sqlite3.Connection) -> int:
    return c.execute("select coalesce(max(uid), 0) + 1 from task_runs").fetchone()[0]


def create_run(job: dict[str, Any], trigger: str, run_as: str, parameters: dict[str, str], git: dict[str, Any] | None = None, token: str | None = None,
               started_by: str | None = None) -> int:
    with _db() as c:
        cur = c.execute(
            "insert into job_runs(job_id, job_name, kind, trigger, status, run_as, created_at, parameters, git, idempotency_token, started_by) values (?,?,?,?,?,?,?,?,?,?,?)",
            (job["id"], job["name"], job["kind"], trigger, "pending", run_as, now_ms(), json.dumps(parameters), _dump(git), token, started_by))
        run_id = cur.lastrowid
        for t in job["tasks"]:
            retries, options = (0, None) if t["type"] == "for_each" else retry.resolve_task(t, job.get("default_retry"))  # a for each task retries through the task it loops over
            effective = {**t, "retries": retries, "retry": options}  # a run keeps the policy the job had when it was launched
            config = t["config"]
            if t["type"] == "for_each":  # the same for the task it loops over: its iterations run with the policy the job had now
                nested_retries, nested_options = retry.resolve_task(config["task"], job.get("default_retry"))
                config = {**config, "task": {**config["task"], "retries": nested_retries, "retry": nested_options}}
            c.execute(
                "insert into task_runs(run_id, task_key, type, depends_on, config, retries, status, spec, uid) values (?,?,?,?,?,?,'pending',?,?)",
                (run_id, t["task_key"], t["type"], json.dumps(t["depends_on"]), json.dumps(config), retries,
                 json.dumps({k: effective[k] for k in TASK_SPEC_KEYS if k in effective}), _next_uid(c)))
        return run_id  # type: ignore[return-value]


def count_active_runs(job_id: int) -> int:
    with _db() as c:
        return c.execute("select count(*) from job_runs where job_id=? and status in ('pending','running')", (job_id,)).fetchone()[0]


def update_run(run_id: int, **fields: Any) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    with _db() as c:
        c.execute(f"update job_runs set {sets} where id=?", (*fields.values(), run_id))


def add_run_git(run_id: int, entry: dict[str, Any]) -> None:
    """Record the commit a task ran from: run.git = {"push": {...}|absent, "tasks": [{task_key, repo_id, repo, branch, sha}]}."""
    with _db() as c:
        row = c.execute("select git from job_runs where id=?", (run_id,)).fetchone()
        git = json.loads(row["git"]) if row and row["git"] else {}
        git["tasks"] = [t for t in git.get("tasks", []) if t["task_key"] != entry["task_key"]] + [entry]
        c.execute("update job_runs set git=? where id=?", (json.dumps(git), run_id))


def get_run(run_id: int) -> dict[str, Any] | None:
    with _db() as c:
        row = c.execute("select * from job_runs where id=?", (run_id,)).fetchone()
        if row is None:
            return None
        d = _loads(row, ("parameters", "git")) or {}
        d.pop("idempotency_token", None)  # the caller's own dedupe key is not part of the run
        d["tasks"] = task_runs(run_id, c)
        return d


def list_runs(job_id: int | None, kind: str | None, statuses: list[str] | None, start: int | None, end: int | None,
              q: str | None, run_as: str | None, limit: int, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest start first, the run id as the tiebreaker. `after` is a keyset resume clause (app.pagination.sql_after over coalesce(start_time, created_at), id)."""
    where, args = [], []
    if job_id is not None:
        where.append("job_id=?"); args.append(job_id)
    if kind:
        where.append("kind=?"); args.append(kind)
    if statuses:
        where.append(f"status in ({','.join('?' * len(statuses))})"); args.extend(statuses)
    if start is not None:
        where.append("coalesce(start_time, created_at) >= ?"); args.append(start)
    if end is not None:
        where.append("coalesce(start_time, created_at) <= ?"); args.append(end)
    if run_as:
        where.append("run_as=?"); args.append(run_as)
    if q:
        where.append("(cast(id as text) like ? or lower(job_name) like ?)"); args.extend([f"%{q}%", f"%{q.lower()}%"])
    if after and after[0]:
        where.append(after[0]); args.extend(after[1])
    sql = "select * from job_runs" + (" where " + " and ".join(where) if where else "") + " order by coalesce(start_time, created_at) desc, id desc limit ? offset ?"
    with _db() as c:
        out = []
        for row in c.execute(sql, (*args, limit, offset)).fetchall():
            d = _loads(row, ("parameters", "git")) or {}
            d.pop("idempotency_token", None)
            d["tasks"] = task_runs(d["id"], c, with_log=False, with_output=False)
            out.append(d)
        return out


def recent_runs(job_id: int, n: int) -> list[dict[str, Any]]:
    with _db() as c:
        rows = c.execute("select id, status, start_time, end_time, created_at from job_runs where job_id=? order by id desc limit ?", (job_id, n))
        return [dict(r) for r in rows]


def recent_runs_by_job(job_ids: list[int], n: int) -> dict[int, list[dict[str, Any]]]:
    """`recent_runs` for many jobs at once: {job id: its newest `n` runs, newest first}, one query per 500 jobs instead of one per job."""
    out: dict[int, list[dict[str, Any]]] = {job_id: [] for job_id in job_ids}
    with _db() as c:
        for i in range(0, len(job_ids), 500):
            part = job_ids[i:i + 500]
            rows = c.execute("select id, status, start_time, end_time, created_at, job_id from (select *, row_number() over (partition by job_id order by id desc) as rn "
                             f"from job_runs where job_id in ({','.join('?' * len(part))})) where rn <= ? order by id desc", (*part, n))
            for r in rows:
                d = dict(r)
                out[d.pop("job_id")].append(d)
    return out


def count_runs(job_ids: list[int], status: str) -> int:
    """How many runs with `status` the given jobs have."""
    if not job_ids:
        return 0
    with _db() as c:
        return c.execute(f"select count(*) from job_runs where status=? and job_id in ({','.join('?' * len(job_ids))})", (status, *job_ids)).fetchone()[0]


def drop_orphan_submits() -> list[int]:
    """A submitted run's one-time job lives as long as its run: once the run is deleted or purged the job goes too. Returns the ids of the jobs removed, so the caller can drop
    their access lists."""
    with _db() as c:
        ids = [r[0] for r in c.execute("select id from jobs where hidden=1 and id not in (select job_id from job_runs)")]
        c.execute("delete from jobs where hidden=1 and id not in (select job_id from job_runs)")
        return ids


def delete_run(run_id: int) -> None:
    with _db() as c:
        c.execute("delete from task_runs where run_id=?", (run_id,))
        c.execute("delete from job_runs where id=?", (run_id,))


RUN_RETENTION_DAYS = 60  # Databricks keeps job runs for 60 days (docs.databricks.com/gcp/en/jobs/monitor)


def purge_old_runs(before_ms: int) -> int:
    """Delete finished runs that ended before `before_ms`, with their task runs and the dbt invocations those tasks made. Active runs are never touched.
    Returns how many runs were removed; calling it again removes nothing more."""
    with _db() as c:
        ids = [r[0] for r in c.execute("select id from job_runs where status not in ('pending','running') and coalesce(end_time, start_time, created_at) < ?", (before_ms,))]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            c.execute(f"delete from dbt_runs where id in (select dbt_run_id from task_runs where run_id in ({marks}) and dbt_run_id is not null)", chunk)
            c.execute(f"delete from task_runs where run_id in ({marks})", chunk)
            c.execute(f"delete from job_runs where id in ({marks})", chunk)
        return len(ids)


def run_ids_by_status(statuses: tuple[str, ...]) -> list[int]:
    with _db() as c:
        return [r[0] for r in c.execute(f"select id from job_runs where status in ({','.join('?' * len(statuses))})", statuses)]


# ---------------------------------------------------------------- task runs

ITERATION_STATUSES = ("pending", "running", "success", "failed", "cancelled", "skipped")


def iteration_counts(run_id: int, c: sqlite3.Connection, parent: str | None = None) -> dict[str, dict[str, int]]:
    """Per for each task of the run (or only `parent`): how many iterations are in each status."""
    sql, args = "select parent, status, count(*) from task_runs where run_id=? and parent is not null", [run_id]
    if parent is not None:
        sql, args = sql + " and parent=?", [*args, parent]
    out: dict[str, dict[str, int]] = {}
    for key, status, n in c.execute(sql + " group by parent, status", args):
        counts = out.setdefault(key, {s: 0 for s in ITERATION_STATUSES})
        counts[status] = n
    for counts in out.values():
        counts["total"] = sum(counts[s] for s in ITERATION_STATUSES)
    return out


def iteration_summary(run_id: int, parent: str) -> dict[str, int]:
    """The iterations of one for each task by status, plus `total`."""
    with _db() as c:
        return iteration_counts(run_id, c, parent).get(parent) or {**{s: 0 for s in ITERATION_STATUSES}, "total": 0}


def task_runs(run_id: int, c: sqlite3.Connection | None = None, with_log: bool = False, with_output: bool = True) -> list[dict[str, Any]]:
    """The task runs of a run in the order they were made. The iterations of a for each task are not in the list: its own entry carries their counts as `iterations`
    (see `iterations` for the rows)."""
    cols = "run_id, task_key, type, depends_on, config, retries, status, attempt, attempts, start_time, end_time, dbt_run_id, error, spec, uid"
    if with_output:
        cols += ", output"
    if with_log:
        cols += ", log"
    sql = f"select {cols} from task_runs where run_id=? and parent is null order by rowid"
    if c is not None:
        rows = [_loads(r, ("depends_on", "config", "spec", "output", "attempts")) for r in c.execute(sql, (run_id,))]
        counts = iteration_counts(run_id, c) if any(d["type"] == "for_each" for d in rows) else {}  # type: ignore[index]
        for d in rows:
            d.update(d.pop("spec") or {})  # type: ignore[union-attr]
            if d["type"] == "for_each":  # type: ignore[index]
                d["iterations"] = counts.get(d["task_key"]) or {**{s: 0 for s in ITERATION_STATUSES}, "total": 0}  # type: ignore[index]
        return rows  # type: ignore[return-value]
    with _db() as conn:
        return task_runs(run_id, conn, with_log, with_output)


def create_iterations(run_id: int, parent: str, nested: dict[str, Any], inputs: list[Any]) -> None:
    """One pending task run per input of a for each task, keyed `<parent>#<index>`. `nested` is the stored nested task (type, config, retries, retry, timeout_seconds,
    description) with its configuration still holding the `{{input}}` references. Calling it again for a parent that has iterations changes nothing."""
    with _db() as c:
        if c.execute("select 1 from task_runs where run_id=? and parent=? limit 1", (run_id, parent)).fetchone():
            return
        spec = json.dumps({k: nested.get(k) for k in ("description", "timeout_seconds", "retry") if k in nested})
        for i, value in enumerate(inputs):
            c.execute(
                "insert into task_runs(run_id, task_key, type, depends_on, config, retries, status, spec, parent, iteration, input, uid) values (?,?,?,'[]',?,?,'pending',?,?,?,?,?)",
                (run_id, f"{parent}#{i}", nested["type"], json.dumps(nested["config"]), nested.get("retries") or 0, spec, parent, i, json.dumps(value), _next_uid(c)))


def iterations(run_id: int, parent: str, status: str | None = None, offset: int = 0, limit: int | None = None, with_output: bool = False,
               after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """The iteration rows of a for each task in input order, with their stored `input` (parsed), status, timings, error and attempt. Optionally one status and a page.
    `after` is a keyset resume clause (app.pagination.sql_after over iteration, ascending)."""
    cols = "task_key, type, config, retries, status, attempt, attempts, start_time, end_time, error, spec, iteration, input, uid" + (", output" if with_output else "")
    sql, args = f"select {cols} from task_runs where run_id=? and parent=?", [run_id, parent]
    if status:
        sql, args = sql + " and status=?", [*args, status]
    if after and after[0]:
        sql, args = f"{sql} and {after[0]}", [*args, *after[1]]
    sql += " order by iteration"
    if limit is not None:
        sql, args = sql + " limit ? offset ?", [*args, limit, offset]
    with _db() as c:
        rows = [_loads(r, ("config", "spec", "output", "attempts", "input")) for r in c.execute(sql, args)]
    for d in rows:
        d.update(d.pop("spec") or {})  # type: ignore[union-attr]
    return rows  # type: ignore[return-value]


def task_run_by_uid(uid: int) -> dict[str, Any] | None:
    """The task run (or iteration) with this id: its run id and key, for the Jobs API."""
    with _db() as c:
        row = c.execute("select run_id, task_key from task_runs where uid=?", (uid,)).fetchone()
        return dict(row) if row else None


def update_task(run_id: int, task_key: str, **fields: Any) -> None:
    if "output" in fields and fields["output"] is not None:
        fields["output"] = json.dumps(fields["output"])
    sets = ", ".join(f"{k}=?" for k in fields)
    with _db() as c:
        c.execute(f"update task_runs set {sets} where run_id=? and task_key=?", (*fields.values(), run_id, task_key))


# A task log stops growing at this many characters, and a poll returns at most one chunk, so a task that prints without end
# can neither fill the database nor make the run page read megabytes on every poll.
MAX_LOG_CHARS = 5_000_000
LOG_CHUNK_CHARS = 262_144
LOG_TRUNCATED = "\n[log truncated: this task wrote more than 5 million characters]\n"


def append_task_log(run_id: int, task_key: str, text: str) -> None:
    with _db() as c:
        c.execute(
            "update task_runs set log = case"
            " when length(log) >= ?1 then log"
            " when length(log) + length(?2) <= ?1 then log || ?2"
            " else substr(log || ?2, 1, ?1) || ?3 end"
            " where run_id=?4 and task_key=?5", (MAX_LOG_CHARS, text, LOG_TRUNCATED, run_id, task_key))


def task_log(run_id: int, task_key: str, offset: int) -> dict[str, Any] | None:
    """The log from `offset` (at most one chunk). `more` says that the log goes on past the returned `offset`."""
    offset = max(0, offset)
    with _db() as c:
        row = c.execute("select status, length(log) as size, substr(log, ?, ?) as text from task_runs where run_id=? and task_key=?",
                        (offset + 1, LOG_CHUNK_CHARS, run_id, task_key)).fetchone()
        if row is None:
            return None
        text = row["text"] or ""
        end = offset + len(text)
        return {"status": row["status"], "offset": end, "text": text, "more": end < row["size"]}


def set_task_attempts(run_id: int, task_key: str, attempts: list[dict[str, Any]]) -> None:
    """Replace a task run's attempt history (see app.retry.attempt_record)."""
    with _db() as c:
        c.execute("update task_runs set attempts=? where run_id=? and task_key=?", (json.dumps(attempts), run_id, task_key))


_RESET_TASK = ("update task_runs set status='pending', start_time=null, end_time=null, error=null, dbt_run_id=null, output=null, attempts='[]',"
               " log = case when log = '' then '' else log || char(10) || '--- repair ---' || char(10) end")


def reset_for_repair(run_id: int, parameters: dict[str, str] | None, only: list[str] | None = None) -> list[str]:
    """Reset the tasks that did not succeed (or, with `only`, exactly those task keys, even ones that succeeded) so the run can be executed again; optionally replace the run's
    parameters. A for each task takes its iterations along: the ones that did not succeed, or all of them when the task itself is run again after succeeding."""
    with _db() as c:
        if only is None:
            keys = [r[0] for r in c.execute("select task_key from task_runs where run_id=? and parent is null and status != 'success'", (run_id,))]
            c.execute(_RESET_TASK + " where run_id=? and status != 'success'", (run_id,))  # iterations that did not succeed are in the same table
        else:
            keys = []
            for key, status in c.execute("select task_key, status from task_runs where run_id=? and parent is null", (run_id,)).fetchall():
                if key not in only:
                    continue
                keys.append(key)
                c.execute(_RESET_TASK + " where run_id=? and task_key=?", (run_id, key))
                c.execute(_RESET_TASK + " where run_id=? and parent=?" + ("" if status == "success" else " and status != 'success'"), (run_id, key))
        c.execute("update job_runs set status='pending', end_time=null, error=null, timed_out=0, repairs=repairs+1 where id=?", (run_id,))
        if parameters is not None:
            c.execute("update job_runs set parameters=? where id=?", (json.dumps(parameters), run_id))
        return keys


def latest_run(job_id: int) -> dict[str, Any] | None:
    with _db() as c:
        row = c.execute("select id, status, trigger, start_time, end_time, created_at from job_runs where job_id=? order by id desc limit 1", (job_id,)).fetchone()
        return dict(row) if row else None


def streak_of_failures(job_id: int, limit: int = 8) -> int:
    """Consecutive most recent runs that failed (used as the continuous trigger's backoff exponent)."""
    with _db() as c:
        n = 0
        for r in c.execute("select status from job_runs where job_id=? and status not in ('pending','running') order by id desc limit ?", (job_id, limit)):
            if r[0] != "failed":
                break
            n += 1
        return n


def set_trigger_state(job_id: int, state: dict[str, Any] | None) -> None:
    with _db() as c:
        c.execute("update jobs set trigger_state=? where id=?", (_dump(state), job_id))


def jobs_with_trigger(column: str) -> list[dict[str, Any]]:
    assert column in ("continuous", "file_arrival")
    with _db() as c:
        return [_job(r) for r in c.execute(f"select * from jobs where {column} is not null")]  # type: ignore[misc]


# ---------------------------------------------------------------- dbt runs

def create_dbt_run(command: str, args: dict[str, Any], origin: str) -> int:
    with _db() as c:
        cur = c.execute("insert into dbt_runs(command, args, origin, status, created_at) values (?,?,?,?,?)",
                        (command, json.dumps(args), origin, "pending", now_ms()))
        return cur.lastrowid  # type: ignore[return-value]


def update_dbt_run(run_id: int, **fields: Any) -> None:
    for k in ("nodes", "summary"):
        if k in fields:
            fields[k] = json.dumps(fields[k])
    sets = ", ".join(f"{k}=?" for k in fields)
    with _db() as c:
        c.execute(f"update dbt_runs set {sets} where id=?", (*fields.values(), run_id))


def get_dbt_run(run_id: int, with_log: bool = True) -> dict[str, Any] | None:
    cols = "id, command, args, origin, status, created_at, start_time, end_time, returncode, nodes, summary" + (", log" if with_log else "")
    with _db() as c:
        return _loads(c.execute(f"select {cols} from dbt_runs where id=?", (run_id,)).fetchone(), ("args", "nodes", "summary"))


def list_dbt_runs(limit: int, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by the run id. `after` is a keyset resume clause (app.pagination.sql_after over id) and replaces `offset`."""
    with _db() as c:
        where, args = (f"where {after[0]} ", after[1]) if after and after[0] else ("", [])
        rows = c.execute(f"select id, command, args, origin, status, created_at, start_time, end_time, returncode, summary from dbt_runs {where}order by id desc limit ? offset ?",
                         (*args, limit, offset))
        return [_loads(r, ("args", "summary")) for r in rows]  # type: ignore[misc]


def latest_node_results() -> dict[str, dict[str, Any]]:
    """Most recent per-node result across all dbt runs that executed nodes, keyed by unique_id."""
    out: dict[str, dict[str, Any]] = {}
    with _db() as c:
        for r in c.execute("select id, command, end_time, nodes from dbt_runs where nodes != '[]' and command != 'source freshness' order by id asc"):
            for n in json.loads(r["nodes"]):
                out[n["unique_id"]] = {**n, "run_id": r["id"], "command": r["command"], "ended_at": r["end_time"]}
    return out


def node_history(unique_id: str, limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with _db() as c:
        for r in c.execute("select id, command, end_time, nodes from dbt_runs where nodes like ? order by id desc", (f'%"{unique_id}"%',)):
            for n in json.loads(r["nodes"]):
                if n["unique_id"] == unique_id:
                    out.append({**n, "run_id": r["id"], "command": r["command"], "ended_at": r["end_time"]})
            if len(out) >= limit:
                break
    return out


def latest_freshness() -> dict[str, Any] | None:
    with _db() as c:
        row = c.execute("select id, end_time, nodes from dbt_runs where command='source freshness' and nodes != '[]' order by id desc limit 1").fetchone()
        if row is None:
            return None
        return {"run_id": row["id"], "ended_at": row["end_time"], "sources": json.loads(row["nodes"])}
