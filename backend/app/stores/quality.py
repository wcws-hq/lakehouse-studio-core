# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for expectation suites and their runs (Great Expectations checks). Timestamps are epoch milliseconds.

Runs keep counts, percents, aggregate observed values and column names; never unexpected values or cell values. The store makes no
engine calls: running a suite is `app.quality.suites`.
"""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from app.paths import data_dir

DB_PATH = data_dir("quality") / "suites.sqlite"
MAX_RUNS_PER_SUITE = 500

_SCHEMA = """
create table if not exists suites (
    id text primary key,
    name text not null,
    description text not null default '',
    engine text not null,
    table_fqn text not null,
    expectations text not null default '[]',
    sample_rows integer,
    cron text,
    timezone text not null default 'UTC',
    paused integer not null default 0,
    notify integer not null default 1,
    owner text not null,
    created_at integer not null,
    updated_at integer not null,
    next_run_at integer,
    last_status text,
    last_notified_at integer,
    unique (engine, table_fqn, name)
);
create index if not exists suites_table on suites(table_fqn);
create table if not exists runs (
    id text primary key,
    suite_id text not null,
    trigger text not null,
    actor text not null,
    status text not null,
    success integer not null,
    started_at integer not null,
    finished_at integer not null,
    duration_ms integer not null default 0,
    evaluated integer not null default 0,
    failed integer not null default 0,
    error_failed integer not null default 0,
    rows_checked integer not null default 0,
    total_rows integer,
    sampled integer not null default 0,
    governed integer not null default 0,
    results text not null default '[]',
    error text
);
create index if not exists runs_suite on runs(suite_id, started_at);
"""

# Columns added after the first release; applied to databases created before them.
_MIGRATIONS: tuple[tuple[str, str, str], ...] = (("suites", "run_as", "text not null default ''"),)  # '' = the owner

_lock = threading.RLock()
_ready = False

_SUITE_JSON = ("expectations",)
_RUN_JSON = ("results",)
SUITE_FIELDS = ("name", "description", "engine", "table_fqn", "expectations", "sample_rows", "cron", "timezone", "paused", "notify", "run_as")


class Missing(LookupError):
    pass


class Conflict(Exception):
    pass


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
                _ready = True
            yield c
            c.commit()
        finally:
            c.close()


def _suite(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for k in _SUITE_JSON:
        d[k] = json.loads(d[k])
    d["paused"], d["notify"] = bool(d["paused"]), bool(d["notify"])
    return d


def _run(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for k in _RUN_JSON:
        d[k] = json.loads(d[k])
    for k in ("success", "sampled", "governed"):
        d[k] = bool(d[k])
    return d


# ---------------------------------------------------------------- suites

def create_suite(values: dict[str, Any], owner: str, now: int) -> dict[str, Any]:
    sid = uuid.uuid4().hex[:12]
    with _db() as c:
        try:
            c.execute(
                "insert into suites (id,name,description,engine,table_fqn,expectations,sample_rows,cron,timezone,paused,notify,owner,created_at,updated_at,next_run_at)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, values["name"], values.get("description", ""), values["engine"], values["table_fqn"], json.dumps(values["expectations"]),
                 values.get("sample_rows"), values.get("cron"), values.get("timezone") or "UTC", int(values.get("paused", False)),
                 int(values.get("notify", True)), owner, now, now, values.get("next_run_at")),
            )
        except sqlite3.IntegrityError as e:
            raise Conflict("this table already has a suite with that name") from e
    return get_suite(sid)


def get_suite(sid: str) -> dict[str, Any]:
    with _db() as c:
        suite = _suite(c.execute("select * from suites where id=?", (sid,)).fetchone())
    if suite is None:
        raise Missing("suite not found")
    return suite


def list_suites(table: str | None = None, engine: str | None = None) -> list[dict[str, Any]]:
    where, args = [], []
    if table:
        where.append("table_fqn=?")
        args.append(table)
    if engine:
        where.append("engine=?")
        args.append(engine)
    with _db() as c:
        rows = c.execute(f"select * from suites {'where ' + ' and '.join(where) if where else ''} order by table_fqn, name, id", args).fetchall()
    return [_suite(r) for r in rows]  # type: ignore[misc]


def update_suite(sid: str, values: dict[str, Any], now: int) -> dict[str, Any]:
    sets, args = ["updated_at=?"], [now]
    for key, v in values.items():
        if key in SUITE_FIELDS or key == "next_run_at":
            sets.append(f"{key}=?")
            args.append(json.dumps(v) if key == "expectations" else int(v) if isinstance(v, bool) else v)
    with _db() as c:
        try:
            cur = c.execute(f"update suites set {', '.join(sets)} where id=?", [*args, sid])
        except sqlite3.IntegrityError as e:
            raise Conflict("this table already has a suite with that name") from e
        if cur.rowcount == 0:
            raise Missing("suite not found")
    return get_suite(sid)


def delete_suite(sid: str) -> None:
    with _db() as c:
        if c.execute("delete from suites where id=?", (sid,)).rowcount == 0:
            raise Missing("suite not found")
        c.execute("delete from runs where suite_id=?", (sid,))


def _under(column: str) -> str:
    """SQL that is true for a table name equal to, or below (schema, catalog), the object `?` names; the second `?` is its LIKE pattern."""
    return f"(lower({column}) = lower(?) or lower({column}) like ? escape '\\')"


def _like(fqn: str) -> str:
    return fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"


def forget_object(fqn: str) -> int:
    """A table was dropped (or every table under a dropped schema or catalog): its suites and their runs go with it. Returns the suites removed."""
    with _db() as c:
        c.execute(f"delete from runs where suite_id in (select id from suites where {_under('table_fqn')})", (fqn, _like(fqn)))
        return c.execute(f"delete from suites where {_under('table_fqn')}", (fqn, _like(fqn))).rowcount


def rename_object(old: str, new: str) -> None:
    """A table was renamed: its suites keep watching it under the new name."""
    with _db() as c:
        c.execute(f"update suites set table_fqn = ? || substr(table_fqn, ?) where {_under('table_fqn')}", (new, len(old) + 1, old, _like(old)))


def due_suites(now: int) -> list[dict[str, Any]]:
    """Scheduled suites that are not paused and have no next run recorded or whose time has come."""
    with _db() as c:
        rows = c.execute("select * from suites where cron is not null and paused=0 and (next_run_at is null or next_run_at<=?)", (now,)).fetchall()
    return [_suite(r) for r in rows]  # type: ignore[misc]


def set_next_run(sid: str, at: int | None) -> None:
    with _db() as c:
        c.execute("update suites set next_run_at=? where id=?", (at, sid))


def record_outcome(sid: str, status: str, notified_at: int | None = None) -> str | None:
    """Remember the status of the latest run and (when a notification went out) when; returns the previous status."""
    with _db() as c:
        row = c.execute("select last_status from suites where id=?", (sid,)).fetchone()
        if row is None:
            return None
        c.execute("update suites set last_status=?, last_notified_at=coalesce(?, last_notified_at) where id=?", (status, notified_at, sid))
        return row["last_status"]


# ---------------------------------------------------------------- runs

def add_run(run: dict[str, Any]) -> dict[str, Any]:
    rid = uuid.uuid4().hex[:16]
    with _db() as c:
        c.execute(
            "insert into runs (id,suite_id,trigger,actor,status,success,started_at,finished_at,duration_ms,evaluated,failed,error_failed,rows_checked,total_rows,sampled,governed,results,error)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, run["suite_id"], run["trigger"], run["actor"], run["status"], int(run["success"]), run["started_at"], run["finished_at"],
             run.get("duration_ms", 0), run.get("evaluated", 0), run.get("failed", 0), run.get("error_failed", 0), run.get("rows_checked", 0),
             run.get("total_rows"), int(run.get("sampled", False)), int(run.get("governed", False)), json.dumps(run.get("results", [])), run.get("error")),
        )
        c.execute("delete from runs where suite_id=? and id not in (select id from runs where suite_id=? order by started_at desc, rowid desc limit ?)",
                  (run["suite_id"], run["suite_id"], MAX_RUNS_PER_SUITE))
    return get_run(rid)


def get_run(rid: str) -> dict[str, Any]:
    with _db() as c:
        run = _run(c.execute("select * from runs where id=?", (rid,)).fetchone())
    if run is None:
        raise Missing("run not found")
    return run


def list_runs(sid: str, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Newest first, without the per-expectation results (fetch one run for those)."""
    return [run for _, run in keyed_runs(sid, limit, offset)]


def keyed_runs(sid: str, limit: int, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[tuple[int, dict[str, Any]]]:
    """`list_runs` as (rowid, run) pairs, ordered by (started_at, rowid) newest first: the pair is the keyset key. `after` is a resume clause
    (app.pagination.sql_after over started_at, rowid) and replaces `offset`."""
    cond, args = (f" and {after[0]}", after[1]) if after and after[0] else ("", [])
    with _db() as c:
        rows = c.execute(f"select rowid as rid, * from runs where suite_id=?{cond} order by started_at desc, rowid desc limit ? offset ?", (sid, *args, limit, offset)).fetchall()
    out = []
    for r in rows:
        d = _run(r)
        assert d is not None
        del d["rid"]
        d["results"] = []
        out.append((r["rid"], d))
    return out


def latest_runs() -> dict[str, dict[str, Any]]:
    """The newest run of every suite, with results, keyed by suite id."""
    with _db() as c:
        rows = c.execute("select r.* from runs r join (select suite_id, max(rowid) as m from runs group by suite_id) l on r.rowid = l.m").fetchall()
    return {r["suite_id"]: _run(r) for r in rows}  # type: ignore[misc]


def run_points(suite_ids: list[str], since: int, limit: int = 1000) -> dict[str, list[dict[str, Any]]]:
    """Oldest first, per suite: when, status and the counts a pass rate is computed from."""
    out: dict[str, list[dict[str, Any]]] = {s: [] for s in suite_ids}
    if not suite_ids:
        return out
    marks = ",".join("?" for _ in suite_ids)
    with _db() as c:
        rows = c.execute(
            f"select suite_id, started_at, status, evaluated, failed, error_failed, rows_checked from runs where suite_id in ({marks}) and started_at>=? order by started_at",
            [*suite_ids, since]).fetchall()
    for r in rows:
        out[r["suite_id"]].append(dict(r))
    return {s: pts[-limit:] for s, pts in out.items()}
