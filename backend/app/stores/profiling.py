# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for data profiles: one configuration per table, its runs, the profile metrics of every run (one row per column) and the drift of every run
against the run before it. Timestamps are epoch ms.

What is stored are counts, percentages, ranges and, for a column with few distinct values, the value counts. A column a data policy masks for the account that ran the profile
and a column tagged `pii.*` keep no value at all (see `app.quality.profiling`). The store holds no engine calls and never table rows.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.paths import data_dir

RUNS_KEEP = 200  # runs kept per table; older ones go with their metrics and drift

_SCHEMA = """
create table if not exists configs (
    fqn text primary key,
    engine text not null default '',
    mode text not null,
    timestamp_column text,
    granularity text,
    sample_rows integer not null,
    cron text,
    timezone text not null default 'UTC',
    enabled integer not null default 1,
    owner text not null,
    next_run_at integer,
    created_at integer not null,
    updated_at integer not null
);
create table if not exists runs (
    id integer primary key autoincrement,
    fqn text not null,
    engine text not null default '',
    status text not null,
    trigger text not null,
    run_by text,
    slot integer,
    mode text not null,
    timestamp_column text,
    granularity text,
    window_start integer,
    window_end integer,
    sample_rows integer not null,
    started_at integer not null,
    finished_at integer,
    row_count integer,
    rows_profiled integer,
    sampled integer not null default 0,
    columns_profiled integer not null default 0,
    columns_masked integer not null default 0,
    error text
);
create index if not exists runs_fqn on runs(fqn, id);
create unique index if not exists runs_slot on runs(fqn, slot) where slot is not null;
create table if not exists metrics (
    run_id integer not null,
    position integer not null,
    column_name text not null,
    data_type text not null,
    status text not null,
    reason text,
    count integer,
    num_nulls integer,
    percent_null real,
    distinct_count integer,
    percent_distinct real,
    min_value,
    max_value,
    avg real,
    stddev real,
    distribution text,
    distribution_rows integer,
    histogram text,
    primary key (run_id, column_name)
) without rowid;
create table if not exists drift (
    run_id integer not null,
    compared_run_id integer not null,
    column_name text not null,
    data_type text not null,
    row_count_delta integer,
    percent_null_delta real,
    avg_delta real,
    distinct_delta integer,
    psi real,
    js_distance real,
    basis text,
    level text,
    primary key (run_id, column_name)
) without rowid;
"""

_lock = threading.RLock()
_ready: Path | None = None


def _path() -> Path:
    return data_dir("quality") / "profiling.sqlite"


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    with _lock:
        path = _path()
        c = sqlite3.connect(path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            if _ready != path:
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                _ready = path
            yield c
            c.commit()
        finally:
            c.close()


def _config(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["engine"] = d["engine"] or None
    return d


def _run(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    d = dict(r)
    d["sampled"] = bool(d["sampled"])
    d["engine"] = d["engine"] or None
    return d


# ---------------------------------------------------------------- configuration

def get_config(fqn: str) -> dict[str, Any] | None:
    with _db() as c:
        return _config(c.execute("select * from configs where fqn=?", (fqn,)).fetchone())


def save_config(fqn: str, v: dict[str, Any], now: int) -> dict[str, Any]:
    """Create or replace the configuration of a table. `created_at` of an existing one is kept."""
    with _db() as c:
        c.execute(
            "insert into configs (fqn, engine, mode, timestamp_column, granularity, sample_rows, cron, timezone, enabled, owner, next_run_at, created_at, updated_at) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict (fqn) do update set engine=excluded.engine, mode=excluded.mode, timestamp_column=excluded.timestamp_column, "
            "granularity=excluded.granularity, sample_rows=excluded.sample_rows, cron=excluded.cron, timezone=excluded.timezone, enabled=excluded.enabled, "
            "owner=excluded.owner, next_run_at=excluded.next_run_at, updated_at=excluded.updated_at",
            (fqn, v["engine"] or "", v["mode"], v["timestamp_column"], v["granularity"], v["sample_rows"], v["cron"], v["timezone"], int(v["enabled"]), v["owner"],
             v["next_run_at"], now, now))
    return get_config(fqn)  # type: ignore[return-value]


def delete_profile(fqn: str) -> bool:
    """The configuration of a table with all its runs, metrics and drift. False when the table had no profile."""
    with _db() as c:
        c.execute("delete from metrics where run_id in (select id from runs where fqn=?)", (fqn,))
        c.execute("delete from drift where run_id in (select id from runs where fqn=?)", (fqn,))
        c.execute("delete from runs where fqn=?", (fqn,))
        return c.execute("delete from configs where fqn=?", (fqn,)).rowcount > 0


def _under(column: str) -> str:
    """SQL that is true for a table name equal to, or below (schema, catalog), the object `?` names; the second `?` is its LIKE pattern."""
    return f"(lower({column}) = lower(?) or lower({column}) like ? escape '\\')"


def _like(fqn: str) -> str:
    return fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"


def forget_object(fqn: str) -> int:
    """A table was dropped (or every table under a dropped schema or catalog): its profile, runs, metrics and drift go with it. Returns the profile configurations removed."""
    args = (fqn, _like(fqn))
    with _db() as c:
        for table in ("metrics", "drift"):
            c.execute(f"delete from {table} where run_id in (select id from runs where {_under('fqn')})", args)
        c.execute(f"delete from runs where {_under('fqn')}", args)
        return c.execute(f"delete from configs where {_under('fqn')}", args).rowcount


def rename_object(old: str, new: str) -> None:
    """A table was renamed: its profile keeps running under the new name with its history."""
    with _db() as c:
        for table in ("configs", "runs"):
            c.execute(f"update {table} set fqn = ? || substr(fqn, ?) where {_under('fqn')}", (new, len(old) + 1, old, _like(old)))


def due_configs(now: int) -> list[dict[str, Any]]:
    with _db() as c:
        rows = c.execute("select * from configs where enabled=1 and cron is not null and cron != '' and next_run_at is not null and next_run_at <= ?", (now,)).fetchall()
    return [_config(r) for r in rows]  # type: ignore[misc]


def set_next_run(fqn: str, next_run_at: int | None) -> None:
    with _db() as c:
        c.execute("update configs set next_run_at=? where fqn=?", (next_run_at, fqn))


# ---------------------------------------------------------------- runs

def start_run(fqn: str, v: dict[str, Any], now: int) -> int | None:
    """Record a running run, or None when one of this table is running already or the schedule slot already has a run (checked and inserted under one lock and one
    transaction, so a double click and a tick that fires twice for one slot each start one)."""
    with _db() as c:
        if c.execute("select 1 from runs where fqn=? and status='running'", (fqn,)).fetchone():
            return None
        try:
            cur = c.execute(
                "insert into runs (fqn, engine, status, trigger, run_by, slot, mode, timestamp_column, granularity, window_start, window_end, sample_rows, started_at) "
                "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fqn, v["engine"] or "", "running", v["trigger"], v["run_by"], v["slot"], v["mode"], v["timestamp_column"], v["granularity"],
                 v["window_start"], v["window_end"], v["sample_rows"], now))
        except sqlite3.IntegrityError:
            return None
        return int(cur.lastrowid)


def record_finished(fqn: str, v: dict[str, Any], now: int, status: str, error: str) -> int | None:
    """A run that never started (a data policy refuses it, the owner's account is gone), recorded as finished so the schedule shows why. None when the slot has a run already."""
    run_id = start_run(fqn, v, now)
    if run_id is not None:
        finish_run(run_id, status=status, now=now, error=error)
    return run_id


def finish_run(run_id: int, *, status: str, now: int, row_count: int | None = None, rows_profiled: int | None = None, sampled: bool = False,
               metrics: list[dict[str, Any]] | None = None, drift: list[dict[str, Any]] | None = None, compared_run_id: int | None = None, error: str | None = None) -> None:
    """Store the metrics and the drift of a run and close it, in one transaction. Prunes the table's history beyond RUNS_KEEP."""
    metrics = metrics or []
    with _db() as c:
        if c.execute("select 1 from runs where id=?", (run_id,)).fetchone() is None:
            return  # the profile was deleted while this run was going
        c.executemany(
            "insert or replace into metrics (run_id, position, column_name, data_type, status, reason, count, num_nulls, percent_null, distinct_count, percent_distinct, min_value,"
            " max_value, avg, stddev, distribution, distribution_rows, histogram) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(run_id, i, m["column"], m["type"], m["status"], m.get("reason"), m.get("count"), m.get("num_nulls"), m.get("percent_null"), m.get("distinct_count"),
              m.get("percent_distinct"), m.get("min"), m.get("max"), m.get("avg"), m.get("stddev"),
              json.dumps(m["distribution"]) if m.get("distribution") is not None else None, m.get("distribution_rows"),
              json.dumps(m["histogram"]) if m.get("histogram") is not None else None) for i, m in enumerate(metrics)])
        c.executemany(
            "insert or replace into drift (run_id, compared_run_id, column_name, data_type, row_count_delta, percent_null_delta, avg_delta, distinct_delta, psi, js_distance, basis, level)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?)",
            [(run_id, compared_run_id, d["column"], d["type"], d["row_count_delta"], d["percent_null_delta"], d["avg_delta"], d["distinct_delta"], d["psi"],
              d["js_distance"], d["basis"], d["level"]) for d in (drift or [])])
        profiled = sum(1 for m in metrics if m["status"] in ("ok", "sensitive"))
        masked = sum(1 for m in metrics if m["status"] == "masked")
        c.execute("update runs set status=?, finished_at=?, row_count=?, rows_profiled=?, sampled=?, columns_profiled=?, columns_masked=?, error=? where id=?",
                  (status, now, row_count, rows_profiled, int(sampled), profiled, masked, error, run_id))
        fqn = c.execute("select fqn from runs where id=?", (run_id,)).fetchone()["fqn"]
        old = "select id from runs where fqn=? order by id desc limit -1 offset ?"
        for table in ("metrics", "drift"):
            c.execute(f"delete from {table} where run_id in ({old})", (fqn, RUNS_KEEP))
        c.execute(f"delete from runs where id in ({old})", (fqn, RUNS_KEEP))


def fail_interrupted(booted_at: int) -> None:
    """Runs still marked running that were started before this process can never finish."""
    with _db() as c:
        c.execute("update runs set status='failed', finished_at=?, error='Interrupted by server restart' where status='running' and started_at < ?", (booted_at, booted_at))


def get_run(run_id: int) -> dict[str, Any] | None:
    with _db() as c:
        return _run(c.execute("select * from runs where id=?", (run_id,)).fetchone())


def list_runs(fqn: str, limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by id. `after` is a keyset resume clause (app.pagination.sql_after over id) and replaces `offset`."""
    cond, args = (f" and {after[0]}", after[1]) if after and after[0] else ("", [])
    with _db() as c:
        return [_run(r) for r in c.execute(f"select * from runs where fqn=?{cond} order by id desc limit ? offset ?", (fqn, *args, limit, offset))]  # type: ignore[misc]


def latest_run(fqn: str, status: str | None = "success") -> dict[str, Any] | None:
    sql, args = "select * from runs where fqn=?", [fqn]
    if status:
        sql, args = sql + " and status=?", [*args, status]
    with _db() as c:
        return _run(c.execute(sql + " order by id desc limit 1", args).fetchone())


def running_run(fqn: str) -> int | None:
    with _db() as c:
        r = c.execute("select id from runs where fqn=? and status='running' order by id desc limit 1", (fqn,)).fetchone()
    return r["id"] if r else None


def previous_comparable(run: dict[str, Any]) -> dict[str, Any] | None:
    """The newest successful run before `run` that profiled the same way (mode, timestamp column and granularity), the one its drift is measured against."""
    with _db() as c:
        return _run(c.execute(
            "select * from runs where fqn=? and id<? and status='success' and mode=? and coalesce(timestamp_column,'')=coalesce(?,'') and coalesce(granularity,'')=coalesce(?,'') "
            "order by id desc limit 1", (run["fqn"], run["id"], run["mode"], run["timestamp_column"], run["granularity"])).fetchone())


# ---------------------------------------------------------------- metrics and drift

def _metric(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    return {"column": d["column_name"], "type": d["data_type"], "status": d["status"], "reason": d["reason"], "count": d["count"], "num_nulls": d["num_nulls"],
            "percent_null": d["percent_null"], "distinct_count": d["distinct_count"], "percent_distinct": d["percent_distinct"], "min": d["min_value"], "max": d["max_value"],
            "avg": d["avg"], "stddev": d["stddev"], "distribution": json.loads(d["distribution"]) if d["distribution"] else None,
            "distribution_rows": d["distribution_rows"], "histogram": json.loads(d["histogram"]) if d["histogram"] else None}


def metrics_of(run_id: int) -> list[dict[str, Any]]:
    """The profile metrics of a run in column order of the table (the order the run stored them)."""
    with _db() as c:
        return [_metric(r) for r in c.execute("select * from metrics where run_id=? order by position", (run_id,))]


def drift_of(run_id: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [{"column": r["column_name"], "type": r["data_type"], "row_count_delta": r["row_count_delta"], "percent_null_delta": r["percent_null_delta"],
                 "avg_delta": r["avg_delta"], "distinct_delta": r["distinct_delta"], "psi": r["psi"], "js_distance": r["js_distance"], "basis": r["basis"], "level": r["level"]}
                for r in c.execute("select * from drift where run_id=? order by column_name", (run_id,))]


def history(fqn: str, column: str | None, limit: int) -> list[dict[str, Any]]:
    """The newest `limit` successful runs of a table, oldest first, each with the figures of `column` in it (None when it was not profiled in that run)."""
    with _db() as c:
        runs = c.execute("select * from runs where fqn=? and status='success' order by id desc limit ?", (fqn, limit)).fetchall()
        out = []
        for r in reversed(runs):
            m = c.execute("select status, percent_null, distinct_count, avg from metrics where run_id=? and column_name=?", (r["id"], column)).fetchone() if column else None
            out.append({**_run(r), "column_status": m["status"] if m else None, "percent_null": m["percent_null"] if m else None,  # type: ignore[dict-item]
                        "distinct_count": m["distinct_count"] if m else None, "avg": m["avg"] if m else None})
        return out
