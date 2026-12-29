# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for personal data scans (settings, history, per column findings) and erasure certificates. Timestamps are epoch ms.

Findings hold counts, confidences and entity names only. Scanned text never reaches this module, and an erased identifier is stored
only as a salted scrypt digest inside its certificate (see `app.quality.erasure`).
"""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.paths import data_dir

_SCHEMA = """
create table if not exists configs (
    fqn text primary key,
    engine text not null default '',
    entities text not null,
    threshold real not null,
    sample_size integer not null,
    ratio real not null,
    max_columns integer not null,
    cron text,
    timezone text not null default 'UTC',
    enabled integer not null default 1,
    owner text,
    next_run_at integer,
    last_notified_at integer,
    created_at integer not null,
    updated_at integer not null
);
create table if not exists scans (
    id integer primary key autoincrement,
    fqn text not null,
    engine text not null default '',
    status text not null,
    trigger text not null,
    run_by text,
    started_at integer not null,
    finished_at integer,
    entities text not null,
    threshold real not null,
    ratio real not null,
    sample_size integer not null,
    rows_sampled integer not null default 0,
    governed integer not null default 0,
    columns_scanned integer not null default 0,
    columns_skipped text not null default '[]',
    classified integer not null default 0,
    error text
);
create index if not exists scans_fqn on scans(fqn, id);
create table if not exists findings (
    scan_id integer not null,
    column_name text not null,
    entity_type text not null,
    hit_count integer not null,
    sample_size integer not null,
    max_score real not null,
    avg_score real not null,
    classified integer not null,
    band text not null,
    primary key (scan_id, column_name, entity_type)
);
create table if not exists scan_columns (
    scan_id integer not null,
    column_name text not null,
    data_type text not null,
    values_checked integer not null,
    primary key (scan_id, column_name)
);
create table if not exists certificates (
    id text primary key,
    created_at integer not null,
    requested_by text not null,
    reason text not null,
    tag_key text,
    case_insensitive integer not null,
    tables text not null,
    algorithm text not null,
    salt text not null,
    digest text not null,
    status text not null,
    purges text not null default '[]'
);
"""

_lock = threading.RLock()
_ready: Path | None = None


def _path() -> Path:
    return data_dir("quality") / "pii.sqlite"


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


def _row(r: sqlite3.Row | None, json_keys: tuple[str, ...] = ()) -> dict[str, Any] | None:
    if r is None:
        return None
    d = dict(r)
    for k in json_keys:
        if d.get(k) is not None:
            d[k] = json.loads(d[k])
    return d


# ---------------------------------------------------------------- settings

def get_config(fqn: str) -> dict[str, Any] | None:
    with _db() as c:
        d = _row(c.execute("select * from configs where fqn=?", (fqn,)).fetchone(), ("entities",))
    if d:
        d["enabled"] = bool(d["enabled"])
    return d


def save_config(fqn: str, v: dict[str, Any], now: int) -> dict[str, Any]:
    with _db() as c:
        c.execute(
            "insert into configs (fqn, engine, entities, threshold, sample_size, ratio, max_columns, cron, timezone, enabled, owner, next_run_at, created_at, updated_at) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict (fqn) do update set engine=excluded.engine, entities=excluded.entities, "
            "threshold=excluded.threshold, sample_size=excluded.sample_size, ratio=excluded.ratio, max_columns=excluded.max_columns, cron=excluded.cron, "
            "timezone=excluded.timezone, enabled=excluded.enabled, owner=excluded.owner, next_run_at=excluded.next_run_at, updated_at=excluded.updated_at",
            (fqn, v["engine"], json.dumps(v["entities"]), v["threshold"], v["sample_size"], v["ratio"], v["max_columns"], v["cron"], v["timezone"],
             int(v["enabled"]), v["owner"], v["next_run_at"], now, now))
    return get_config(fqn)  # type: ignore[return-value]


def delete_config(fqn: str) -> bool:
    with _db() as c:
        return c.execute("delete from configs where fqn=?", (fqn,)).rowcount > 0


def _under(column: str) -> str:
    """SQL that is true for a table name equal to, or below (schema, catalog), the object `?` names; the second `?` is its LIKE pattern."""
    return f"(lower({column}) = lower(?) or lower({column}) like ? escape '\\')"


def _like(fqn: str) -> str:
    return fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"


def forget_object(fqn: str) -> int:
    """A table was dropped (or every table under a dropped schema or catalog): its settings, schedule, scans and findings go with it. Erasure certificates stay:
    they are the record that an erasure happened. Returns the configurations removed."""
    args = (fqn, _like(fqn))
    with _db() as c:
        for table in ("findings", "scan_columns"):
            c.execute(f"delete from {table} where scan_id in (select id from scans where {_under('fqn')})", args)
        c.execute(f"delete from scans where {_under('fqn')}", args)
        return c.execute(f"delete from configs where {_under('fqn')}", args).rowcount


def rename_object(old: str, new: str) -> None:
    """A table was renamed: its settings, schedule and scans follow it."""
    with _db() as c:
        for table in ("configs", "scans"):
            c.execute(f"update {table} set fqn = ? || substr(fqn, ?) where {_under('fqn')}", (new, len(old) + 1, old, _like(old)))


def due_configs(now: int) -> list[dict[str, Any]]:
    with _db() as c:
        rows = c.execute("select * from configs where enabled=1 and cron is not null and cron != '' and next_run_at is not null and next_run_at <= ?", (now,)).fetchall()
    return [{**dict(r), "entities": json.loads(r["entities"])} for r in rows]


def set_next_run(fqn: str, next_run_at: int | None) -> None:
    with _db() as c:
        c.execute("update configs set next_run_at=? where fqn=?", (next_run_at, fqn))


def mark_notified(fqn: str, now: int) -> None:
    with _db() as c:
        c.execute("update configs set last_notified_at=? where fqn=?", (now, fqn))


def scheduled_tables() -> list[dict[str, Any]]:
    with _db() as c:
        return [dict(r) for r in c.execute("select fqn, cron, timezone, enabled, next_run_at from configs where cron is not null and cron != '' order by fqn")]


# ---------------------------------------------------------------- scans

def start_scan(fqn: str, engine: str, trigger: str, run_by: str | None, settings: dict[str, Any], now: int) -> int | None:
    """Record a running scan, or None when one of this table is running already (checked and inserted under one lock, so a double submit starts one)."""
    with _db() as c:
        if c.execute("select 1 from scans where fqn=? and status='running'", (fqn,)).fetchone():
            return None
        cur = c.execute(
            "insert into scans (fqn, engine, status, trigger, run_by, started_at, entities, threshold, ratio, sample_size) values (?,?,?,?,?,?,?,?,?,?)",
            (fqn, engine, "running", trigger, run_by, now, json.dumps(settings["entities"]), settings["threshold"], settings["ratio"], settings["sample_size"]))
        return int(cur.lastrowid)


def finish_scan(scan_id: int, *, status: str, now: int, rows_sampled: int = 0, governed: bool = False, columns: list[dict[str, Any]] | None = None,
                skipped: list[dict[str, Any]] | None = None, findings: list[dict[str, Any]] | None = None, error: str | None = None) -> None:
    findings = findings or []
    columns = columns or []
    with _db() as c:
        c.executemany(
            "insert into findings (scan_id, column_name, entity_type, hit_count, sample_size, max_score, avg_score, classified, band) values (?,?,?,?,?,?,?,?,?)",
            [(scan_id, f["column"], f["entity"], f["hit_count"], f["sample_size"], f["max_score"], f["avg_score"], int(f["classified"]), f["band"]) for f in findings])
        c.executemany("insert into scan_columns (scan_id, column_name, data_type, values_checked) values (?,?,?,?)",
                      [(scan_id, col["name"], col["type"], col["values"]) for col in columns])
        classified = len({f["column"] for f in findings if f["classified"]})
        c.execute("update scans set status=?, finished_at=?, rows_sampled=?, governed=?, columns_scanned=?, columns_skipped=?, classified=?, error=? where id=?",
                  (status, now, rows_sampled, int(governed), len(columns), json.dumps(skipped or []), classified, error, scan_id))


def fail_interrupted(booted_at: int) -> None:
    """Scans still marked running that were started before this process can never finish."""
    with _db() as c:
        c.execute("update scans set status='failed', finished_at=?, error='Interrupted by server restart' where status='running' and started_at < ?", (booted_at, booted_at))


def get_scan(scan_id: int) -> dict[str, Any] | None:
    with _db() as c:
        s = _row(c.execute("select * from scans where id=?", (scan_id,)).fetchone(), ("entities", "columns_skipped"))
        if s is None:
            return None
        s["governed"] = bool(s["governed"])
        s["findings"] = [dict(r) for r in c.execute('select column_name as "column", entity_type as entity, hit_count, sample_size, max_score, avg_score, classified, band from findings '
                                                    'where scan_id=? order by column_name, entity_type', (scan_id,))]
        for f in s["findings"]:
            f["classified"] = bool(f["classified"])
        s["columns"] = [{"name": r["column_name"], "type": r["data_type"], "values": r["values_checked"]}
                        for r in c.execute("select column_name, data_type, values_checked from scan_columns where scan_id=? order by rowid", (scan_id,))]
    return s


def list_scans(fqn: str, limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by id. `after` is a keyset resume clause (app.pagination.sql_after over id) and replaces `offset`."""
    cond, args = (f" and {after[0]}", after[1]) if after and after[0] else ("", [])
    with _db() as c:
        return [_row(r, ("entities", "columns_skipped")) for r in c.execute(f"select * from scans where fqn=?{cond} order by id desc limit ? offset ?", (fqn, *args, limit, offset))]  # type: ignore[misc]


def latest_scan(fqn: str, before: int | None = None, status: str | None = "success") -> dict[str, Any] | None:
    sql, args = "select id from scans where fqn=?", [fqn]
    if status:
        sql += " and status=?"
        args.append(status)
    if before is not None:
        sql += " and id<?"
        args.append(before)
    with _db() as c:
        r = c.execute(sql + " order by id desc limit 1", args).fetchone()
    return get_scan(r["id"]) if r else None


def running_scan(fqn: str) -> int | None:
    with _db() as c:
        r = c.execute("select id from scans where fqn=? and status='running' order by id desc limit 1", (fqn,)).fetchone()
    return r["id"] if r else None


def latest_classified() -> list[dict[str, Any]]:
    """The newest successful scan of every table, reduced to its classified (column, entity) pairs: counts only, for lists and summaries."""
    with _db() as c:
        rows = c.execute(
            "select s.fqn, s.id, s.finished_at, "
            "(select count(distinct column_name) from findings f where f.scan_id = s.id and f.classified = 1) as classified "
            "from scans s where s.status='success' and s.id = (select max(id) from scans where fqn = s.fqn and status='success') order by s.fqn").fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- certificates

def add_certificate(v: dict[str, Any], now: int) -> str:
    cid = uuid.uuid4().hex[:16]
    with _db() as c:
        c.execute("insert into certificates (id, created_at, requested_by, reason, tag_key, case_insensitive, tables, algorithm, salt, digest, status) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, now, v["requested_by"], v["reason"], v.get("tag_key"), int(v["case_insensitive"]), json.dumps(v["tables"]), v["algorithm"], v["salt"], v["digest"], v["status"]))
    return cid


def _cert(r: sqlite3.Row | None, secret: bool) -> dict[str, Any] | None:
    d = _row(r, ("tables", "purges"))
    if d is None:
        return None
    d["case_insensitive"] = bool(d["case_insensitive"])
    if not secret:
        d.pop("salt", None)
        d.pop("digest", None)
    return d


def get_certificate(cid: str, secret: bool = False) -> dict[str, Any] | None:
    with _db() as c:
        return _cert(c.execute("select * from certificates where id=?", (cid,)).fetchone(), secret)


def list_certificates(limit: int = 200) -> list[dict[str, Any]]:
    with _db() as c:
        return [_cert(r, False) for r in c.execute("select * from certificates order by created_at desc limit ?", (limit,))]  # type: ignore[misc]


def certificate_secrets(limit: int = 200) -> list[dict[str, Any]]:
    """id, algorithm, salt and digest of the newest certificates, for the verify endpoint."""
    with _db() as c:
        return [dict(r) for r in c.execute("select id, created_at, algorithm, salt, digest from certificates order by created_at desc limit ?", (limit,))]


def certificate_count() -> int:
    with _db() as c:
        return int(c.execute("select count(*) from certificates").fetchone()[0])


def add_purge(cid: str, entry: dict[str, Any]) -> None:
    with _db() as c:
        r = c.execute("select purges from certificates where id=?", (cid,)).fetchone()
        if r is None:
            raise LookupError("certificate not found")
        purges = json.loads(r["purges"])
        purges.append(entry)
        c.execute("update certificates set purges=? where id=?", (json.dumps(purges), cid))
