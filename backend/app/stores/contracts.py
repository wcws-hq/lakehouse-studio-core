# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for data contracts: the current contract per table, its immutable versions and the history of checks.

Stores hold no engine calls. Timestamps are epoch milliseconds. JSON columns are decoded on read (`_JSON`).
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from app.paths import data_dir

MAX_CHECKS_PER_CONTRACT = 200

_SCHEMA = """
create table if not exists contracts (
    id integer primary key autoincrement,
    engine text not null,
    fqn text not null,
    version text not null,
    status text not null default 'draft',
    owner text not null default '',
    description text not null default '',
    schedule text,
    timezone text not null default 'UTC',
    allow_additional integer not null default 0,
    columns text not null default '[]',
    expectations text not null default '[]',
    freshness_sla text,
    consumers_manual text not null default '[]',
    consumers_auto text not null default '[]',
    created_by text not null,
    created_at integer not null,
    updated_at integer not null,
    next_check_at integer,
    last_status text,
    last_checked_at integer,
    broken_notified_at integer,
    unique (engine, fqn)
);
create table if not exists versions (
    contract_id integer not null,
    version text not null,
    bump text not null,
    author text not null,
    created_at integer not null,
    note text not null default '',
    changes text not null default '[]',
    snapshot text not null,
    primary key (contract_id, version)
);
create table if not exists checks (
    id integer primary key autoincrement,
    contract_id integer not null,
    checked_at integer not null,
    trigger text not null,
    actor text,
    status text not null,
    version text not null,
    report text not null
);
create index if not exists checks_contract on checks(contract_id, checked_at);
"""

# Columns added after the first release; applied to databases created before them.
_MIGRATIONS: tuple[tuple[str, str, str], ...] = (("contracts", "run_as", "text not null default ''"),)  # '' = the table's catalog owner

_JSON = ("columns", "expectations", "freshness_sla", "consumers_manual", "consumers_auto", "changes", "snapshot", "report")

_lock = threading.RLock()
_ready = False

# Fields a snapshot (one version of a contract) carries; `columns` is exposed as `schema` by the API.
CONTENT_KEYS = ("description", "owner", "status", "schedule", "timezone", "allow_additional", "columns", "expectations", "freshness_sla", "consumers_manual")


def _path():
    return data_dir("quality") / "contracts.sqlite"


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    with _lock:
        c = sqlite3.connect(_path(), timeout=30)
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


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for k in _JSON:
        if k in d and d[k] is not None:
            d[k] = json.loads(d[k])
    if "allow_additional" in d:
        d["allow_additional"] = bool(d["allow_additional"])
    return d


def _dump(content: dict[str, Any]) -> dict[str, Any]:
    """Content fields as column values (JSON fields encoded)."""
    out = dict(content)
    out["allow_additional"] = int(bool(out["allow_additional"]))
    for k in ("columns", "expectations", "consumers_manual"):
        out[k] = json.dumps(out[k])
    out["freshness_sla"] = json.dumps(out["freshness_sla"]) if out.get("freshness_sla") else None
    return out


def snapshot_of(contract: dict[str, Any]) -> dict[str, Any]:
    return {k: contract[k] for k in CONTENT_KEYS}


def list_contracts() -> list[dict[str, Any]]:
    with _db() as c:
        return [_row(r) for r in c.execute("select * from contracts order by fqn, engine")]  # type: ignore[misc]


def get(contract_id: int) -> dict[str, Any] | None:
    with _db() as c:
        return _row(c.execute("select * from contracts where id = ?", (contract_id,)).fetchone())


def get_by_table(engine: str, fqn: str) -> dict[str, Any] | None:
    with _db() as c:
        return _row(c.execute("select * from contracts where engine = ? and fqn = ?", (engine, fqn)).fetchone())


def create(engine: str, fqn: str, content: dict[str, Any], consumers_auto: list[dict[str, Any]], author: str, changes: list[dict[str, Any]],
           now: int, next_check_at: int | None, version: str = "1.0.0", run_as: str = "") -> int:
    """Insert the contract and its first version. IntegrityError when the table already has one."""
    v = _dump(content)
    with _db() as c:
        cur = c.execute(
            "insert into contracts (engine, fqn, version, status, owner, description, schedule, timezone, allow_additional, columns, expectations, "
            "freshness_sla, consumers_manual, consumers_auto, created_by, created_at, updated_at, next_check_at, run_as) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (engine, fqn, version, v["status"], v["owner"], v["description"], v["schedule"], v["timezone"], v["allow_additional"], v["columns"],
             v["expectations"], v["freshness_sla"], v["consumers_manual"], json.dumps(consumers_auto), author, now, now, next_check_at, run_as))
        cid = int(cur.lastrowid or 0)
        _add_version(c, cid, version, "major", author, now, "", changes, content)
        return cid


def _add_version(c: sqlite3.Connection, contract_id: int, version: str, bump: str, author: str, now: int, note: str,
                 changes: list[dict[str, Any]], content: dict[str, Any]) -> None:
    c.execute("insert into versions (contract_id, version, bump, author, created_at, note, changes, snapshot) values (?,?,?,?,?,?,?,?)",
              (contract_id, version, bump, author, now, note, json.dumps(changes), json.dumps(content)))


def update(contract_id: int, content: dict[str, Any], *, new_version: str | None, bump: str | None, author: str, note: str,
           changes: list[dict[str, Any]], consumers_auto: list[dict[str, Any]] | None, now: int, next_check_at: int | None, run_as: str | None = None) -> None:
    """Replace the current content. A `new_version` also records an immutable version row; without one (nothing changed) only the schedule moves.
    `run_as` (when given) replaces the account that scheduled checks run as."""
    v = _dump(content)
    with _db() as c:
        c.execute(
            "update contracts set status=?, owner=?, description=?, schedule=?, timezone=?, allow_additional=?, columns=?, expectations=?, freshness_sla=?, "
            "consumers_manual=?, updated_at=?, next_check_at=? where id=?",
            (v["status"], v["owner"], v["description"], v["schedule"], v["timezone"], v["allow_additional"], v["columns"], v["expectations"],
             v["freshness_sla"], v["consumers_manual"], now, next_check_at, contract_id))
        if run_as is not None:
            c.execute("update contracts set run_as=? where id=?", (run_as, contract_id))
        if consumers_auto is not None:
            c.execute("update contracts set consumers_auto=? where id=?", (json.dumps(consumers_auto), contract_id))
        if new_version and bump:
            c.execute("update contracts set version=? where id=?", (new_version, contract_id))
            _add_version(c, contract_id, new_version, bump, author, now, note, changes, content)


def set_consumers(contract_id: int, consumers: list[dict[str, Any]]) -> None:
    with _db() as c:
        c.execute("update contracts set consumers_auto=? where id=?", (json.dumps(consumers), contract_id))


def delete(contract_id: int) -> None:
    with _db() as c:
        c.execute("delete from checks where contract_id=?", (contract_id,))
        c.execute("delete from versions where contract_id=?", (contract_id,))
        c.execute("delete from contracts where id=?", (contract_id,))


def forget_object(fqn: str) -> int:
    """A table was dropped (or every table under a dropped schema or catalog): its contracts, versions and check history go with it. Returns the contracts removed."""
    like = fqn.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
    under = "(lower(fqn) = lower(?) or lower(fqn) like ? escape '\\')"
    with _db() as c:
        for table in ("checks", "versions"):
            c.execute(f"delete from {table} where contract_id in (select id from contracts where {under})", (fqn, like))
        return c.execute(f"delete from contracts where {under}", (fqn, like)).rowcount


def versions(contract_id: int) -> list[dict[str, Any]]:
    """Newest first, without the snapshot."""
    with _db() as c:
        return [_row(r) for r in c.execute(  # type: ignore[misc]
            "select contract_id, version, bump, author, created_at, note, changes from versions where contract_id=? order by created_at desc, rowid desc", (contract_id,))]


def get_version(contract_id: int, version: str) -> dict[str, Any] | None:
    with _db() as c:
        return _row(c.execute("select * from versions where contract_id=? and version=?", (contract_id, version)).fetchone())


def record_check(contract_id: int, checked_at: int, trigger: str, actor: str | None, status: str, version: str, report: dict[str, Any]) -> None:
    with _db() as c:
        c.execute("insert into checks (contract_id, checked_at, trigger, actor, status, version, report) values (?,?,?,?,?,?,?)",
                  (contract_id, checked_at, trigger, actor, status, version, json.dumps(report)))
        c.execute("update contracts set last_status=?, last_checked_at=? where id=?", (status, checked_at, contract_id))
        c.execute("delete from checks where contract_id=? and id not in (select id from checks where contract_id=? order by id desc limit ?)",
                  (contract_id, contract_id, MAX_CHECKS_PER_CONTRACT))


def checks(contract_id: int, limit: int = 50, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by id, with the report. `after` is a keyset resume clause (app.pagination.sql_after over id) and replaces `offset`."""
    cond, args = (f" and {after[0]}", after[1]) if after and after[0] else ("", [])
    with _db() as c:
        return [_row(r) for r in c.execute(f"select * from checks where contract_id=?{cond} order by id desc limit ? offset ?", (contract_id, *args, limit, offset))]  # type: ignore[misc]


def last_check(contract_id: int) -> dict[str, Any] | None:
    rows = checks(contract_id, 1)
    return rows[0] if rows else None


def set_notified(contract_id: int, at: int | None) -> None:
    with _db() as c:
        c.execute("update contracts set broken_notified_at=? where id=?", (at, contract_id))


def due(now: int) -> list[dict[str, Any]]:
    with _db() as c:
        return [_row(r) for r in c.execute(  # type: ignore[misc]
            "select * from contracts where status='active' and schedule is not null and schedule <> '' and next_check_at is not null and next_check_at <= ?", (now,))]


def set_next_check(contract_id: int, at: int | None) -> None:
    with _db() as c:
        c.execute("update contracts set next_check_at=? where id=?", (at, contract_id))
