# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for Delta maintenance: one policy per table and the history of every run. Timestamps are epoch milliseconds.

The store holds no table data and makes no engine calls: runs carry counts, byte totals and a table id, never file names or values.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from app.paths import data_dir

DB_PATH = data_dir("quality") / "maintenance.sqlite"

RUNS_KEPT = 200  # per table and operation; the newest successful vacuum dry run is always kept (it is the evidence that unlocks real runs)

_SCHEMA = """
create table if not exists policies (
    fqn text primary key,
    engine text not null default 'duckdb',
    owner text not null,
    optimize text not null,
    vacuum text not null,
    checkpoint text not null,
    notify_on_failure integer not null default 1,
    notify_on_success integer not null default 0,
    vacuum_epoch integer not null,
    next_optimize_at integer,
    next_vacuum_at integer,
    next_checkpoint_at integer,
    created_at integer not null,
    updated_at integer not null,
    updated_by text not null
);
create table if not exists runs (
    id integer primary key autoincrement,
    fqn text not null,
    engine text not null,
    operation text not null,
    trigger text not null,
    dry_run integer not null default 0,
    status text not null,
    actor text not null,
    started_at integer not null,
    finished_at integer,
    error text,
    metrics text not null default '{}',
    retention_hours integer,
    table_id text
);
create index if not exists runs_table on runs(fqn, operation, id);
"""

# Columns added after the first release; applied to databases created before them.
_MIGRATIONS: tuple[tuple[str, str, str], ...] = ()

_JSON_POLICY = ("optimize", "vacuum", "checkpoint")
_lock = threading.RLock()
_ready = False


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    with _lock:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            if not _ready:
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                for table, column, decl in _MIGRATIONS:
                    if column not in {r[1] for r in c.execute(f"pragma table_info({table})")}:
                        c.execute(f"alter table {table} add column {column} {decl}")
                _ready = True
            yield c
            c.commit()
        finally:
            c.close()


# ---------------------------------------------------------------- policies

def _policy(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for k in _JSON_POLICY:
        d[k] = json.loads(d[k])
    d["notify_on_failure"] = bool(d["notify_on_failure"])
    d["notify_on_success"] = bool(d["notify_on_success"])
    d["next"] = {op: d.pop(f"next_{op}_at") for op in _JSON_POLICY}
    return d


def get_policy(fqn: str) -> dict[str, Any] | None:
    with _db() as c:
        return _policy(c.execute("select * from policies where fqn=?", (fqn,)).fetchone())


def all_policies() -> list[dict[str, Any]]:
    with _db() as c:
        return [_policy(r) for r in c.execute("select * from policies order by fqn")]  # type: ignore[misc]


def put_policy(fqn: str, *, engine: str, owner: str, optimize: dict, vacuum: dict, checkpoint: dict, notify_on_failure: bool,
               notify_on_success: bool, vacuum_epoch: int, next_at: dict[str, int | None], now: int, actor: str) -> dict[str, Any]:
    """Create the policy, or replace its settings (the owner and creation time of an existing policy stay)."""
    with _db() as c:
        c.execute(
            "insert into policies (fqn, engine, owner, optimize, vacuum, checkpoint, notify_on_failure, notify_on_success, vacuum_epoch,"
            " next_optimize_at, next_vacuum_at, next_checkpoint_at, created_at, updated_at, updated_by) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " on conflict(fqn) do update set engine=excluded.engine, optimize=excluded.optimize, vacuum=excluded.vacuum,"
            " checkpoint=excluded.checkpoint, notify_on_failure=excluded.notify_on_failure, notify_on_success=excluded.notify_on_success,"
            " vacuum_epoch=excluded.vacuum_epoch, next_optimize_at=excluded.next_optimize_at, next_vacuum_at=excluded.next_vacuum_at,"
            " next_checkpoint_at=excluded.next_checkpoint_at, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (fqn, engine, owner, json.dumps(optimize), json.dumps(vacuum), json.dumps(checkpoint), int(notify_on_failure), int(notify_on_success),
             vacuum_epoch, next_at.get("optimize"), next_at.get("vacuum"), next_at.get("checkpoint"), now, now, actor))
    return get_policy(fqn)  # type: ignore[return-value]


def delete_policy(fqn: str) -> bool:
    with _db() as c:
        return c.execute("delete from policies where fqn=?", (fqn,)).rowcount > 0


def forget_object(fqn: str) -> int:
    """A table was dropped (or every table under a dropped schema or catalog): its maintenance policy and run history go with it. Returns the policies removed."""
    like = fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
    under = "(lower(fqn) = lower(?) or lower(fqn) like ? escape '\\')"
    with _db() as c:
        c.execute(f"delete from runs where {under}", (fqn, like))
        return c.execute(f"delete from policies where {under}", (fqn, like)).rowcount


def due(now: int) -> list[dict[str, Any]]:
    """Policies with at least one operation whose next run time has passed."""
    with _db() as c:
        rows = c.execute("select * from policies where (next_optimize_at is not null and next_optimize_at <= ?)"
                         " or (next_vacuum_at is not null and next_vacuum_at <= ?)"
                         " or (next_checkpoint_at is not null and next_checkpoint_at <= ?)", (now, now, now)).fetchall()
        return [_policy(r) for r in rows]  # type: ignore[misc]


def set_next(fqn: str, operation: str, at: int | None) -> None:
    if operation not in _JSON_POLICY:
        raise ValueError(operation)
    with _db() as c:
        c.execute(f"update policies set next_{operation}_at=? where fqn=?", (at, fqn))


# ---------------------------------------------------------------- runs

def _run(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["metrics"] = json.loads(d["metrics"] or "{}")
    d["dry_run"] = bool(d["dry_run"])
    return d


def _prune(c: sqlite3.Connection, fqn: str, operation: str) -> None:
    c.execute(
        "delete from runs where fqn=? and operation=? and id not in (select id from runs where fqn=? and operation=? order by id desc limit ?)"
        " and id != coalesce((select max(id) from runs where fqn=? and operation='vacuum' and dry_run=1 and status='success'), -1)",
        (fqn, operation, fqn, operation, RUNS_KEPT, fqn))


def start_run(fqn: str, engine: str, operation: str, trigger: str, dry_run: bool, actor: str, now: int, retention_hours: int | None = None) -> int:
    with _db() as c:
        return c.execute("insert into runs (fqn, engine, operation, trigger, dry_run, status, actor, started_at, retention_hours)"
                         " values (?,?,?,?,?,'running',?,?,?)", (fqn, engine, operation, trigger, int(dry_run), actor, now, retention_hours)).lastrowid or 0


def finish_run(run_id: int, status: str, now: int, *, error: str | None = None, metrics: dict[str, Any] | None = None,
               dry_run: bool | None = None, table_id: str | None = None) -> dict[str, Any]:
    with _db() as c:
        c.execute("update runs set status=?, finished_at=?, error=?, metrics=?, dry_run=coalesce(?, dry_run), table_id=coalesce(?, table_id) where id=?",
                  (status, now, error, json.dumps(metrics or {}), None if dry_run is None else int(dry_run), table_id, run_id))
        row = c.execute("select * from runs where id=?", (run_id,)).fetchone()
        _prune(c, row["fqn"], row["operation"])
        return _run(c.execute("select * from runs where id=?", (run_id,)).fetchone())  # type: ignore[return-value]


def add_skipped(fqn: str, engine: str, operation: str, trigger: str, dry_run: bool, actor: str, now: int, reason: str) -> dict[str, Any]:
    with _db() as c:
        rid = c.execute("insert into runs (fqn, engine, operation, trigger, dry_run, status, actor, started_at, finished_at, error)"
                        " values (?,?,?,?,?,'skipped',?,?,?,?)", (fqn, engine, operation, trigger, int(dry_run), actor, now, now, reason)).lastrowid
        _prune(c, fqn, operation)
        return _run(c.execute("select * from runs where id=?", (rid,)).fetchone())  # type: ignore[return-value]


def close_interrupted(now: int) -> int:
    """Runs that were active when the previous process died can never finish; close them out as failed."""
    with _db() as c:
        return c.execute("update runs set status='failed', finished_at=?, error='Interrupted by server restart' where status='running'", (now,)).rowcount


def list_runs(fqn: str | None, limit: int, visible: Callable[[str], bool], offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first, for one table or for all; of all, only the runs of tables `visible` accepts (limit and offset count those).
    `after` is a keyset resume clause (app.pagination.sql_after over id) and replaces `offset`."""
    cond, args = (f" and {after[0]}", after[1]) if after and after[0] else ("", [])
    with _db() as c:
        rows = (c.execute(f"select * from runs where fqn=?{cond} order by id desc limit ? offset ?", (fqn, *args, limit, offset)) if fqn
                else c.execute(f"select * from runs where 1=1{cond} order by id desc", args))
        out: list[dict[str, Any]] = []
        skip = 0 if fqn else offset  # one table: the offset is applied in SQL
        for r in rows:
            if len(out) == limit:
                break
            if visible(r["fqn"]):
                if skip:
                    skip -= 1
                    continue
                out.append(_run(r))  # type: ignore[arg-type]
        return out


def latest_runs() -> dict[tuple[str, str], dict[str, Any]]:
    """The newest run per (table, operation) that actually ran (skipped runs are left out)."""
    with _db() as c:
        rows = c.execute("select * from runs where id in (select max(id) from runs where status != 'skipped' group by fqn, operation)").fetchall()
    return {(r["fqn"], r["operation"]): _run(r) for r in rows}  # type: ignore[misc]


def latest_dry_runs() -> dict[str, dict[str, Any]]:
    """The newest successful vacuum dry run per table (the bytes a real run could reclaim, as last estimated)."""
    with _db() as c:
        rows = c.execute("select * from runs where id in (select max(id) from runs where operation='vacuum' and dry_run=1 and status='success' group by fqn)").fetchall()
    return {r["fqn"]: _run(r) for r in rows}  # type: ignore[misc]


def qualifying_dry_run(fqn: str, retention_hours: int, table_id: str | None, since: int) -> dict[str, Any] | None:
    """A successful vacuum dry run of this table with this retention finished at or after `since`, or None."""
    with _db() as c:
        row = c.execute("select * from runs where fqn=? and operation='vacuum' and dry_run=1 and status='success' and retention_hours=?"
                        " and coalesce(table_id, '')=coalesce(?, '') and finished_at >= ? order by id desc limit 1", (fqn, retention_hours, table_id, since)).fetchone()
    return _run(row)


def previous_finished(fqn: str, operation: str, before_id: int) -> dict[str, Any] | None:
    """The run of this operation that finished (success or failed) just before run `before_id`."""
    with _db() as c:
        return _run(c.execute("select * from runs where fqn=? and operation=? and id < ? and status in ('success','failed') order by id desc limit 1",
                              (fqn, operation, before_id)).fetchone())
