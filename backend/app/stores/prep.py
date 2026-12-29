# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Visual Data Prep flows. Persisted in backend/data/prep.sqlite."""
import json
import sqlite3
import threading
import time
from typing import Any

from app.ingest.errors import Conflict, NotFound
from app.paths import data_file

DB_PATH = data_file("prep.sqlite")

_SCHEMA = """
create table if not exists flows (
  id integer primary key autoincrement,
  name text not null unique,
  engine text not null,
  graph text not null,
  dbt_export text,
  created_at integer not null,
  updated_at integer not null
);
"""

# Columns added after the first release. Applied once to databases created before them.
_MIGRATIONS = (
    ("owner", "alter table flows add column owner text not null default ''"),
    ("favorite", "alter table flows add column favorite integer not null default 0"),
    ("last_run", "alter table flows add column last_run text"),
)

_lock = threading.Lock()
_ready = False


def _now() -> int:
    return int(time.time() * 1000)


def _db() -> sqlite3.Connection:
    global _ready
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    if not _ready:
        with _lock:
            if not _ready:
                c.execute("pragma journal_mode=wal")
                c.executescript(_SCHEMA)
                have = {r["name"] for r in c.execute("pragma table_info(flows)")}
                for col, ddl in _MIGRATIONS:
                    if col not in have:
                        c.execute(ddl)
                c.commit()
                _ready = True
    return c


def _flow(r: sqlite3.Row, with_graph: bool = True) -> dict[str, Any]:
    graph = json.loads(r["graph"])
    out = {"id": r["id"], "name": r["name"], "engine": r["engine"], "node_count": len(graph.get("nodes", [])),
           "dbt_export": json.loads(r["dbt_export"]) if r["dbt_export"] else None, "created_at": r["created_at"], "updated_at": r["updated_at"],
           "owner": r["owner"], "favorite": bool(r["favorite"]), "last_run": json.loads(r["last_run"]) if r["last_run"] else None}
    if with_graph:
        out["graph"] = graph
    return out


def list_flows() -> list[dict[str, Any]]:
    with _db() as c:
        return [_flow(r, False) for r in c.execute("select * from flows order by updated_at desc")]


def get_flow(fid: int) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from flows where id = ?", (fid,)).fetchone()
    if r is None:
        raise NotFound(f"Flow {fid} does not exist")
    return _flow(r)


def create_flow(name: str, engine: str, graph: dict[str, Any], owner: str) -> dict[str, Any]:
    t = _now()
    with _db() as c:
        if c.execute("select 1 from flows where name = ?", (name,)).fetchone():
            raise Conflict(f"A flow named '{name}' already exists")
        cur = c.execute("insert into flows (name, engine, graph, owner, created_at, updated_at) values (?,?,?,?,?,?)", (name, engine, json.dumps(graph), owner, t, t))
        fid = cur.lastrowid
    return get_flow(fid)


def update_flow(fid: int, name: str, engine: str, graph: dict[str, Any]) -> dict[str, Any]:
    get_flow(fid)
    with _db() as c:
        if c.execute("select 1 from flows where name = ? and id != ?", (name, fid)).fetchone():
            raise Conflict(f"A flow named '{name}' already exists")
        c.execute("update flows set name=?, engine=?, graph=?, updated_at=? where id=?", (name, engine, json.dumps(graph), _now(), fid))
    return get_flow(fid)


def rename_flow(fid: int, name: str) -> dict[str, Any]:
    get_flow(fid)
    with _db() as c:
        if c.execute("select 1 from flows where name = ? and id != ?", (name, fid)).fetchone():
            raise Conflict(f"A flow named '{name}' already exists")
        c.execute("update flows set name=?, updated_at=? where id=?", (name, _now(), fid))
    return get_flow(fid)


def set_favorite(fid: int, favorite: bool) -> dict[str, Any]:
    """Favoriting is not an edit, so the modified time stays."""
    get_flow(fid)
    with _db() as c:
        c.execute("update flows set favorite=? where id=?", (int(favorite), fid))
    return get_flow(fid)


def set_last_run(fid: int, run: dict[str, Any]) -> None:
    with _db() as c:
        c.execute("update flows set last_run=? where id=?", (json.dumps(run), fid))


def set_dbt_export(fid: int, export: dict[str, Any]) -> None:
    with _db() as c:
        c.execute("update flows set dbt_export=? where id=?", (json.dumps(export), fid))


def delete_flow(fid: int) -> dict[str, Any]:
    f = get_flow(fid)
    with _db() as c:
        c.execute("delete from flows where id = ?", (fid,))
    return f
