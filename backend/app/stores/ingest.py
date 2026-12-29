# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Ingestion pipelines and their run history. Persisted in backend/data/ingest.sqlite (mode 600: configs hold secrets)."""
import json
import sqlite3
import threading
import time
from typing import Any

from app.git.vault import Vault
from app.ingest import models
from app.ingest.errors import Conflict, IngestError, NotFound
from app.paths import data_file
from app.stores import ml

DB_PATH = data_file("ingest.sqlite")
OBJECT_KIND = "ingestion-pipeline"  # the kind its access list and creator are recorded under (`ml.set_owner`, `permissions.OBJECT_KINDS`); the object is the pipeline id as text
_vault = Vault("ingest")

_SCHEMA = """
create table if not exists pipelines (
  id integer primary key autoincrement,
  name text not null unique,
  kind text not null,
  source text not null,
  target text not null,
  schedule text,
  next_run_at integer,
  created_at integer not null,
  updated_at integer not null
);
create table if not exists runs (
  id integer primary key autoincrement,
  pipeline_id integer not null references pipelines(id) on delete cascade,
  trigger text not null,
  status text not null,
  started_at integer not null,
  finished_at integer,
  rows_loaded integer not null default 0,
  tables text not null default '[]',
  schema_changes text not null default '[]',
  files text not null default '[]',
  error text,
  log text not null default ''
);
create index if not exists runs_pipeline on runs (pipeline_id, id desc);
create table if not exists ingest_state (
  pipeline_id integer primary key references pipelines(id) on delete cascade,
  generation integer not null default 0,
  rebuild integer not null default 0,
  level integer not null default 0,
  peak integer not null default 0,
  ceiling integer not null default 0,
  updated_at integer not null
);
create table if not exists ingest_tasks (
  pipeline_id integer not null references pipelines(id) on delete cascade,
  table_name text not null,
  source_name text not null,
  schema_name text,
  sig text not null,
  generation integer not null,
  mode text not null default 'full',
  note text not null default '',
  status text not null default 'pending',
  attempts integer not null default 0,
  rows_read integer not null default 0,
  chunks_total integer not null default 0,
  chunks_done integer not null default 0,
  last_cursor text,
  watermark text,
  plan text,
  error text,
  started_at integer,
  finished_at integer,
  run_id integer,
  primary key (pipeline_id, table_name)
);
create index if not exists ingest_tasks_status on ingest_tasks (pipeline_id, status);
create table if not exists ingest_chunks (
  pipeline_id integer not null,
  table_name text not null,
  chunk integer not null,
  lo text,
  hi text,
  status text not null default 'pending',
  attempts integer not null default 0,
  rows integer not null default 0,
  error text,
  primary key (pipeline_id, table_name, chunk),
  foreign key (pipeline_id, table_name) references ingest_tasks (pipeline_id, table_name) on delete cascade
);
"""

# Columns added after the first release. Pipelines saved before retry policies get the default policy.
_MIGRATIONS = (
    ("pipelines", "retry", f"text not null default '{json.dumps(models.parse_retry(None))}'"),
    ("pipelines", "notify_on_retry", "integer not null default 0"),
    ("runs", "attempts", "text not null default '[]'"),
    ("pipelines", "run_as", "text"),  # username a scheduled run acts as: whoever last saved the pipeline; null on rows saved before it was recorded
)

_lock = threading.Lock()
_ready = False


def now_ms() -> int:
    return int(time.time() * 1000)


def _seal(kind: str, source: dict) -> str:
    """Source config as stored JSON: every secret value is Fernet-sealed, the rest stays readable (clone rewrites its paths)."""
    return json.dumps(models.seal_secrets(kind, source, lambda v: models.SEAL_PREFIX + _vault.encrypt({"v": v})))


def _seal_existing(c: sqlite3.Connection) -> None:
    """Seal plaintext secrets of rows written before sealing existed. Rows that are already sealed are left alone."""
    c.execute("pragma secure_delete=on")
    changed = False
    for pid, kind, raw in c.execute("select id, kind, source from pipelines").fetchall():
        sealed = _seal(kind, json.loads(raw))
        if sealed != raw:
            c.execute("update pipelines set source = ? where id = ?", (sealed, pid))
            changed = True
    if changed:
        c.commit()
        c.execute("pragma wal_checkpoint(truncate)")


def _db() -> sqlite3.Connection:
    global _ready
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("pragma foreign_keys=on")
    if not _ready:
        with _lock:
            if not _ready:
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                for table, column, decl in _MIGRATIONS:
                    if column not in {r[1] for r in c.execute(f"pragma table_info({table})")}:
                        c.execute(f"alter table {table} add column {column} {decl}")
                c.commit()
                _seal_existing(c)
                DB_PATH.chmod(0o600)
                _ready = True
    return c


def _pipeline(r: sqlite3.Row) -> dict[str, Any]:
    source = models.open_secrets(r["kind"], json.loads(r["source"]), lambda token: _vault.decrypt(token)["v"])
    return {"id": r["id"], "name": r["name"], "kind": r["kind"], "source": source, "target": json.loads(r["target"]),
            "schedule": json.loads(r["schedule"]) if r["schedule"] else None, "next_run_at": r["next_run_at"],
            "retry": json.loads(r["retry"]), "notify_on_retry": bool(r["notify_on_retry"]), "run_as": r["run_as"],
            "created_at": r["created_at"], "updated_at": r["updated_at"]}


def _run(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": r["id"], "pipeline_id": r["pipeline_id"], "trigger": r["trigger"], "status": r["status"], "started_at": r["started_at"],
            "finished_at": r["finished_at"], "duration_ms": (r["finished_at"] - r["started_at"]) if r["finished_at"] else None,
            "rows_loaded": r["rows_loaded"], "tables": json.loads(r["tables"]), "schema_changes": json.loads(r["schema_changes"]),
            "files": json.loads(r["files"]), "attempts": json.loads(r["attempts"]), "error": r["error"], "log": r["log"]}


# ---------- pipelines ----------

def create_pipeline(name: str, kind: str, source: dict, target: dict, schedule: dict | None, next_run_at: int | None,
                    retry: dict, notify_on_retry: bool, *, run_as: str | None = None, created_by: str) -> dict[str, Any]:
    """Every creation path (the create route, an upload, a promotion from another environment) passes `created_by`: the creator always manages the pipeline (`ingestion-pipeline`
    in the resolver), and a pipeline nobody recorded would be closed to everyone but administrators."""
    t = now_ms()
    with _db() as c:
        if c.execute("select 1 from pipelines where name = ?", (name,)).fetchone():
            raise Conflict(f"A pipeline named '{name}' already exists")
        cur = c.execute("insert into pipelines (name,kind,source,target,schedule,next_run_at,retry,notify_on_retry,run_as,created_at,updated_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                        (name, kind, _seal(kind, source), json.dumps(target), json.dumps(schedule) if schedule else None, next_run_at,
                         json.dumps(retry), int(notify_on_retry), run_as, t, t))
        ml.set_owner(OBJECT_KIND, str(cur.lastrowid), created_by)
        return get_pipeline(cur.lastrowid, c)


def get_pipeline(pid: int, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    c = conn or _db()
    r = c.execute("select * from pipelines where id = ?", (pid,)).fetchone()
    if r is None:
        raise NotFound(f"Pipeline {pid} does not exist")
    return _pipeline(r)


def list_pipelines() -> list[dict[str, Any]]:
    with _db() as c:
        return [_pipeline(r) for r in c.execute("select * from pipelines order by name collate nocase")]


def exists(ident: str) -> bool:
    """Whether `ident` (the id as text, the way an access list names the pipeline) is a saved pipeline."""
    with _db() as c:
        return ident.isdigit() and c.execute("select 1 from pipelines where id = ?", (int(ident),)).fetchone() is not None


def update_pipeline(pid: int, name: str, source: dict, target: dict, schedule: dict | None, next_run_at: int | None,
                    retry: dict, notify_on_retry: bool, *, run_as: str | None) -> dict[str, Any]:
    with _db() as c:
        kind = get_pipeline(pid, c)["kind"]
        if c.execute("select 1 from pipelines where name = ? and id != ?", (name, pid)).fetchone():
            raise Conflict(f"A pipeline named '{name}' already exists")
        c.execute("update pipelines set name=?, source=?, target=?, schedule=?, next_run_at=?, retry=?, notify_on_retry=?, run_as=?, updated_at=? where id=?",
                  (name, _seal(kind, source), json.dumps(target), json.dumps(schedule) if schedule else None, next_run_at, json.dumps(retry),
                   int(notify_on_retry), run_as, now_ms(), pid))
        return get_pipeline(pid, c)


def set_next_run(pid: int, next_run_at: int | None) -> None:
    with _db() as c:
        c.execute("update pipelines set next_run_at=? where id=?", (next_run_at, pid))


def delete_pipeline(pid: int) -> None:
    """The pipeline, its runs, its access list and its creator record: an id is never reused, but nothing about a deleted pipeline stays behind."""
    with _db() as c:
        get_pipeline(pid, c)
        c.execute("delete from pipelines where id = ?", (pid,))
    ml.delete_acl(OBJECT_KIND, str(pid))


def due_pipelines(t: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [_pipeline(r) for r in c.execute("select * from pipelines where schedule is not null and next_run_at is not null and next_run_at <= ?", (t,))]


# ---------- runs ----------

def start_run(pid: int, trigger: str) -> dict[str, Any]:
    with _db() as c:
        cur = c.execute("insert into runs (pipeline_id, trigger, status, started_at) values (?,?, 'running', ?)", (pid, trigger, now_ms()))
        return _run(c.execute("select * from runs where id = ?", (cur.lastrowid,)).fetchone())


def finish_run(rid: int, status: str, rows_loaded: int, tables: list, schema_changes: list, files: list, error: str | None, log: str,
               attempts: list) -> None:
    with _db() as c:
        c.execute("update runs set status=?, finished_at=?, rows_loaded=?, tables=?, schema_changes=?, files=?, error=?, log=?, attempts=? where id=?",
                  (status, now_ms(), rows_loaded, json.dumps(tables), json.dumps(schema_changes), json.dumps(files), error, log, json.dumps(attempts), rid))


def set_run_progress(rid: int, attempts: list, log: str) -> None:
    """Attempt history and log of a run that is still going, so the page shows a retry wait while it happens."""
    with _db() as c:
        c.execute("update runs set attempts=?, log=? where id=?", (json.dumps(attempts), log, rid))



def get_run(rid: int) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from runs where id = ?", (rid,)).fetchone()
    if r is None:
        raise NotFound(f"Run {rid} does not exist")
    return _run(r)


def last_success(pid: int) -> int | None:
    """Id of the latest successful run of a pipeline, else None."""
    with _db() as c:
        return c.execute("select max(id) from runs where pipeline_id = ? and status = 'success'", (pid,)).fetchone()[0]


def unused_name(name: str) -> str:
    """`name`, or `name (2)`, `name (3)` and so on when a pipeline already has it."""
    with _db() as c:
        taken = {r[0].lower() for r in c.execute("select name from pipelines")}
    candidate, n = name, 1
    while candidate.lower() in taken:
        n += 1
        candidate = f"{name} ({n})"
    return candidate


def list_runs(pid: int, limit: int = 50) -> list[dict[str, Any]]:
    with _db() as c:
        return [_run(r) for r in c.execute("select * from runs where pipeline_id = ? order by id desc limit ?", (pid, limit))]


def last_runs() -> dict[int, dict[str, Any]]:
    """Most recent run of every pipeline, keyed by pipeline id."""
    with _db() as c:
        rows = c.execute("select * from runs where id in (select max(id) from runs group by pipeline_id)").fetchall()
    return {r["pipeline_id"]: _run(r) for r in rows}


def fail_interrupted() -> int:
    """Runs left 'running' by a previous process can never finish. Mark them failed so the pipeline can run again, and the tables they were reading as failed too: the
    next run of the pipeline resumes them (the chunks that were being read go back to pending; what was committed stays done)."""
    with _db() as c:
        cur = c.execute("update runs set status='failed', finished_at=?, error='The API process stopped while this run was in progress' "
                        "where status='running'", (now_ms(),))
        c.execute("update ingest_tasks set status='failed', finished_at=?, error='The API process stopped while this table was being read' where status='running'", (now_ms(),))
        c.execute("update ingest_chunks set status='pending' where status='running'")
        return cur.rowcount


# ---------- per-table tasks of a database pipeline (see ingest/database.py) ----------
# One row per (pipeline, target table): what the current pass over the pipeline still has to do for it. A pass (`generation`) is complete when every task is done or skipped; a
# run that stops early (an error, a cancel, a restart) leaves the rest pending or failed, and the next run resumes that same pass. Each task has one chunk row per unit of
# work (one for a table read whole, one per key range for a split table); a chunk that is done was committed to the target and is never read again in this pass.

TASK_STATUSES = ("pending", "running", "done", "failed", "skipped")
_OPEN = ("pending", "running", "failed")


def _task(r: sqlite3.Row) -> dict[str, Any]:
    return {"table": r["table_name"], "source": r["source_name"], "schema_name": r["schema_name"], "generation": r["generation"], "mode": r["mode"], "note": r["note"],
            "status": r["status"], "attempts": r["attempts"], "rows_read": r["rows_read"], "chunks_total": r["chunks_total"], "chunks_done": r["chunks_done"],
            "last_cursor": r["last_cursor"], "error": r["error"], "started_at": r["started_at"], "finished_at": r["finished_at"],
            "duration_ms": (r["finished_at"] - r["started_at"]) if r["started_at"] and r["finished_at"] and r["finished_at"] >= r["started_at"] else None,
            "run_id": r["run_id"], "watermark": json.loads(r["watermark"]) if r["watermark"] else None, "plan": json.loads(r["plan"]) if r["plan"] else None}


def begin_pass(pid: int, run_id: int, specs: Any, *, full_reload: bool, retry_failed: bool, continue_failed: bool, seeds: dict[str, Any]) -> dict[str, Any]:
    """Make the task list match the pipeline's tables and decide which pass this run belongs to. `specs` yields {table, source, schema, sig} for every configured table
    (a generator: the list is never copied). A pass that was cut short (tasks still pending or running) is resumed unless `full_reload`; a pass whose tables all ran but some failed is
    resumed only when `continue_failed` (a person pressing Run: finish what failed without reading the rest again), not for a scheduled run, which starts a new pass so that
    one table that keeps failing never keeps the others from being refreshed; otherwise a new pass starts with every table pending
    (`rebuild`: the pass was started as a full reload, which every table planned in it, now or after a restart, follows). With `retry_failed` only the failed tasks are queued. A table whose `sig` (source name, schema, cursor, key) changed forgets its high-water mark and starts over. `seeds` are
    high-water marks to start from (the pipeline's dlt state from before tasks existed), used only for a table that has no task yet.
    Returns generation, rebuild, resumed, queued (tasks this run will work on), done, reset (tables that started over) and removed (table name and plan of tasks whose table was
    taken out of the pipeline)."""
    now = now_ms()
    with _db() as c:
        c.execute("create temp table if not exists cfg (seq integer primary key, name text not null unique, source text not null, schema text, sig text not null)")
        c.execute("delete from cfg")
        for seq, spec in enumerate(specs):
            try:
                c.execute("insert into cfg values (?,?,?,?,?)", (seq, spec["table"], spec["source"], spec["schema"], spec["sig"]))
            except sqlite3.IntegrityError as e:
                raise Conflict(f"Two source tables load into the target table '{spec['table']}'. Give them different names with the prefix, or leave one out.") from e
        row = c.execute("select generation, rebuild from ingest_state where pipeline_id = ?", (pid,)).fetchone()
        (gen, rebuild), fresh = ((row[0], bool(row[1])), False) if row else ((0, False), True)
        removed = [(r["table_name"], json.loads(r["plan"]) if r["plan"] else None)
                   for r in c.execute("select table_name, plan from ingest_tasks where pipeline_id = ? and table_name not in (select name from cfg)", (pid,))]
        c.execute("delete from ingest_tasks where pipeline_id = ? and table_name not in (select name from cfg)", (pid,))
        cut_short = c.execute("select count(*) from ingest_tasks where pipeline_id = ? and status in ('pending','running')", (pid,)).fetchone()[0]
        failed = c.execute("select count(*) from ingest_tasks where pipeline_id = ? and status in ('failed','running')", (pid,)).fetchone()[0]
        if retry_failed and (gen == 0 or failed == 0):
            raise IngestError("This pipeline has no failed tables to retry")
        resumed = gen > 0 and (retry_failed or (not full_reload and (cut_short > 0 or (continue_failed and failed > 0))))
        if not resumed:
            gen += 1
            rebuild = full_reload
            c.execute("delete from ingest_chunks where pipeline_id = ?", (pid,))
            c.execute("update ingest_tasks set generation=?, status='pending', attempts=0, rows_read=0, chunks_total=0, chunks_done=0, plan=null, error=null, started_at=null, "
                      "finished_at=null where pipeline_id=?", (gen, pid))
            if full_reload:
                c.execute("update ingest_tasks set watermark=null, last_cursor=null where pipeline_id=?", (pid,))
        reset = [r[0] for r in c.execute("select t.table_name from ingest_tasks t join cfg on cfg.name = t.table_name where t.pipeline_id = ? and t.sig <> cfg.sig", (pid,))]
        if reset:
            c.execute("delete from ingest_chunks where pipeline_id = ? and table_name in (select t.table_name from ingest_tasks t join cfg on cfg.name = t.table_name "
                      "where t.pipeline_id = ? and t.sig <> cfg.sig)", (pid, pid))
            c.execute("update ingest_tasks set watermark=null, last_cursor=null, plan=null, status='pending', attempts=0, rows_read=0, chunks_total=0, chunks_done=0, error=null, "
                      "started_at=null, finished_at=null, generation=?, sig=(select sig from cfg where cfg.name = ingest_tasks.table_name) "
                      "where pipeline_id=? and table_name in (select name from cfg) and sig <> (select sig from cfg where cfg.name = ingest_tasks.table_name)", (gen, pid))
        c.execute("update ingest_tasks set source_name=(select source from cfg where cfg.name = ingest_tasks.table_name), schema_name=(select schema from cfg where cfg.name = ingest_tasks.table_name) "
                  "where pipeline_id=?", (pid,))
        c.execute("insert into ingest_tasks (pipeline_id, table_name, source_name, schema_name, sig, generation) select ?, name, source, schema, sig, ? from cfg "
                  "where name not in (select table_name from ingest_tasks where pipeline_id = ?) order by seq", (pid, gen, pid))
        if fresh:
            for name, mark in seeds.items():
                c.execute("update ingest_tasks set watermark=? where pipeline_id=? and table_name=?", (json.dumps(mark), pid, name))
        if resumed:
            c.execute("update ingest_tasks set status='failed', error=coalesce(error, 'The run stopped while this table was being read'), finished_at=? where pipeline_id=? and status='running'", (now, pid))
            queue = "status = 'failed'" if retry_failed else "status in ('pending','failed')"
            c.execute(f"update ingest_chunks set status='pending', error=null where pipeline_id=? and status in ('failed','running') and table_name in "
                      f"(select table_name from ingest_tasks where pipeline_id=? and {queue})", (pid, pid))
            c.execute(f"update ingest_tasks set status='pending', error=null, run_id=? where pipeline_id=? and {queue}", (run_id, pid))
        else:
            c.execute("update ingest_tasks set run_id=? where pipeline_id=?", (run_id, pid))
        c.execute("insert into ingest_state (pipeline_id, generation, rebuild, updated_at) values (?,?,?,?) on conflict(pipeline_id) do update set generation=excluded.generation, "
                  "rebuild=excluded.rebuild, updated_at=excluded.updated_at", (pid, gen, int(rebuild), now))
        queued = c.execute("select count(*) from ingest_tasks where pipeline_id=? and run_id=? and status='pending'", (pid, run_id)).fetchone()[0]
        done = c.execute("select count(*) from ingest_tasks where pipeline_id=? and status in ('done','skipped')", (pid,)).fetchone()[0]
    return {"generation": gen, "rebuild": rebuild, "resumed": resumed, "queued": queued, "done": done, "reset": reset, "removed": removed}


def next_unplanned(pid: int, run_id: int) -> dict[str, Any] | None:
    """The next table of this run that has not been planned yet (what to read, in which ranges)."""
    with _db() as c:
        r = c.execute("select * from ingest_tasks where pipeline_id=? and run_id=? and status='pending' and plan is null order by rowid limit 1", (pid, run_id)).fetchone()
    return _task(r) if r else None


def next_unfinished(pid: int, run_id: int) -> dict[str, Any] | None:
    """A table of this run whose chunks are all committed but that has not been completed (a run stopped between the last chunk and the swap)."""
    with _db() as c:
        r = c.execute("select * from ingest_tasks where pipeline_id=? and run_id=? and status in ('pending','running') and plan is not null and chunks_total > 0 "
                      "and chunks_done >= chunks_total order by rowid limit 1", (pid, run_id)).fetchone()
    return _task(r) if r else None


def next_chunks(pid: int, run_id: int, limit: int) -> list[dict[str, Any]]:
    """Up to `limit` chunks of this run that are ready to read: pending chunks of planned tables, tables that were started first. Each carries its task."""
    with _db() as c:
        rows = c.execute("select t.*, k.chunk as k_chunk, k.lo as k_lo, k.hi as k_hi, k.attempts as k_attempts from ingest_chunks k join ingest_tasks t "
                         "on t.pipeline_id = k.pipeline_id and t.table_name = k.table_name where k.pipeline_id=? and k.status='pending' and t.run_id=? and t.status in ('pending','running') "
                         "and t.plan is not null order by (t.status = 'running') desc, t.rowid, k.chunk limit ?", (pid, run_id, limit)).fetchall()
    return [{**_task(r), "chunk": r["k_chunk"], "lo": json.loads(r["k_lo"]) if r["k_lo"] is not None else None,
             "hi": json.loads(r["k_hi"]) if r["k_hi"] is not None else None, "chunk_attempts": r["k_attempts"]} for r in rows]


def plan_task(pid: int, table: str, mode: str, note: str, plan: dict[str, Any], chunks: list[tuple[int, Any, Any]]) -> None:
    """Record how a table will be read and its chunks (index, low bound, high bound; the bounds are JSON values or None for open ends)."""
    with _db() as c:
        c.execute("delete from ingest_chunks where pipeline_id=? and table_name=?", (pid, table))
        c.executemany("insert into ingest_chunks (pipeline_id, table_name, chunk, lo, hi) values (?,?,?,?,?)",
                      [(pid, table, i, None if lo is None else json.dumps(lo), None if hi is None else json.dumps(hi)) for i, lo, hi in chunks])
        c.execute("update ingest_tasks set mode=?, note=?, plan=?, chunks_total=?, chunks_done=0, rows_read=0 where pipeline_id=? and table_name=?",
                  (mode, note, json.dumps(plan), len(chunks), pid, table))


def clear_plan(pid: int, table: str) -> None:
    """Throw a table's progress away: it is planned again from the start (its chunks and rows read are forgotten)."""
    with _db() as c:
        c.execute("delete from ingest_chunks where pipeline_id=? and table_name=?", (pid, table))
        c.execute("update ingest_tasks set plan=null, status='pending', chunks_total=0, chunks_done=0, rows_read=0, error=null where pipeline_id=? and table_name=?", (pid, table))


def start_chunks(pid: int, units: list[dict[str, Any]]) -> None:
    now = now_ms()
    with _db() as c:
        for u in units:
            c.execute("update ingest_chunks set status='running', attempts=attempts+1 where pipeline_id=? and table_name=? and chunk=?", (pid, u["table"], u["chunk"]))
            c.execute("update ingest_tasks set attempts = attempts + (status = 'pending'), status='running', started_at=coalesce(started_at, ?), finished_at=null "
                      "where pipeline_id=? and table_name=?", (now, pid, u["table"]))


def finish_chunk(pid: int, table: str, chunk: int, rows: int) -> tuple[int, int]:
    """The chunk is committed to the target. Returns the chunks done and the chunks of the table."""
    with _db() as c:
        c.execute("update ingest_chunks set status='done', rows=?, error=null where pipeline_id=? and table_name=? and chunk=?", (rows, pid, table, chunk))
        c.execute("update ingest_tasks set rows_read = rows_read + ?, chunks_done = chunks_done + 1 where pipeline_id=? and table_name=?", (rows, pid, table))
        r = c.execute("select chunks_done, chunks_total from ingest_tasks where pipeline_id=? and table_name=?", (pid, table)).fetchone()
    return r[0], r[1]


def finish_task(pid: int, table: str, status: str, watermark: Any, cursor_text: str | None) -> None:
    """The table is complete for this pass (`done`), or had nothing to read (`skipped`). A watermark of None keeps the one the table already has."""
    with _db() as c:
        c.execute("update ingest_tasks set status=?, finished_at=?, error=null, watermark=coalesce(?, watermark), last_cursor=coalesce(?, last_cursor) where pipeline_id=? and table_name=?",
                  (status, now_ms(), None if watermark is None else json.dumps(watermark), cursor_text, pid, table))


def fail_task(pid: int, table: str, error: str, chunk: int | None = None) -> None:
    with _db() as c:
        if chunk is not None:
            c.execute("update ingest_chunks set status='failed', error=? where pipeline_id=? and table_name=? and chunk=?", (error, pid, table, chunk))
        c.execute("update ingest_tasks set status='failed', finished_at=?, error=? where pipeline_id=? and table_name=?", (now_ms(), error, pid, table))


def release_running(pid: int, run_id: int, status: str, error: str | None) -> None:
    """A run ends while some of its tables are still being read: they go back to `status` (pending after a cancel, failed after an error) and their chunks to pending."""
    with _db() as c:
        c.execute("update ingest_chunks set status='pending' where pipeline_id=? and status='running' and table_name in (select table_name from ingest_tasks where pipeline_id=? and run_id=? and status='running')",
                  (pid, pid, run_id))
        c.execute("update ingest_tasks set status=?, error=?, finished_at=? where pipeline_id=? and run_id=? and status='running'",
                  (status, error, now_ms() if status == "failed" else None, pid, run_id))


def reset_chunk(pid: int, table: str, chunk: int) -> None:
    with _db() as c:
        c.execute("update ingest_chunks set status='pending' where pipeline_id=? and table_name=? and chunk=?", (pid, table, chunk))


def pending_chunks(pid: int, table: str) -> list[int]:
    with _db() as c:
        return [r[0] for r in c.execute("select chunk from ingest_chunks where pipeline_id=? and table_name=? and status <> 'done' order by chunk", (pid, table))]


def get_task(pid: int, table: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from ingest_tasks where pipeline_id=? and table_name=?", (pid, table)).fetchone()
    if r is None:
        raise NotFound(f"Table {table} is not part of pipeline {pid}")
    return _task(r)


def task_counts(pid: int) -> dict[str, int]:
    with _db() as c:
        found = dict(c.execute("select status, count(*) from ingest_tasks where pipeline_id=? group by status", (pid,)).fetchall())
    return {s: found.get(s, 0) for s in TASK_STATUSES}


def set_concurrency(pid: int, level: int, peak: int, ceiling: int) -> None:
    with _db() as c:
        c.execute("update ingest_state set level=?, peak=?, ceiling=?, updated_at=? where pipeline_id=?", (level, peak, ceiling, now_ms(), pid))


def task_state(pid: int) -> dict[str, Any] | None:
    """The pass a pipeline is in, its concurrency, and the counts and rows of its tables; None while it has never run tasks."""
    with _db() as c:
        s = c.execute("select * from ingest_state where pipeline_id=?", (pid,)).fetchone()
        if s is None:
            return None
        rows = c.execute("select coalesce(sum(rows_read), 0) from ingest_tasks where pipeline_id=?", (pid,)).fetchone()[0]
        last = c.execute("select id, started_at, finished_at, status from runs where pipeline_id=? order by id desc limit 1", (pid,)).fetchone()
        run_rows = c.execute("select coalesce(sum(rows_read), 0) from ingest_tasks where pipeline_id=? and run_id=?", (pid, last["id"] if last else -1)).fetchone()[0]
    counts = task_counts(pid)
    seconds = ((last["finished_at"] or now_ms()) - last["started_at"]) / 1000 if last else 0
    return {"generation": s["generation"], "counts": counts, "total": sum(counts.values()), "rows": rows,
            "rows_per_second": round(run_rows / seconds, 1) if seconds > 0 and run_rows else 0,
            "concurrency": {"current": s["level"], "peak": s["peak"], "ceiling": s["ceiling"]}}


def list_tasks(pid: int, status: str | None, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    """A page of the pipeline's tables in the order they are configured, optionally only those with `status`, and how many there are with that status."""
    where, args = ("pipeline_id=? and status=?", (pid, status)) if status else ("pipeline_id=?", (pid,))
    with _db() as c:
        total = c.execute(f"select count(*) from ingest_tasks where {where}", args).fetchone()[0]
        rows = c.execute(f"select * from ingest_tasks where {where} order by rowid limit ? offset ?", (*args, limit, offset)).fetchall()
    return [{k: v for k, v in _task(r).items() if k not in ("watermark", "plan")} for r in rows], total


def leftovers(pid: int) -> tuple[list[str], bool]:
    """What a pipeline may have left in its target: the hidden build tables of tables not yet swapped in, and whether any write was committed (so markers exist)."""
    with _db() as c:
        plans = [json.loads(r[0]) for r in c.execute("select plan from ingest_tasks where pipeline_id=? and plan is not null and status <> 'done'", (pid,))]
        committed = c.execute("select 1 from ingest_chunks where pipeline_id=? and status='done' limit 1", (pid,)).fetchone() is not None
    return [pl["build"] for pl in plans if pl.get("build")], committed
