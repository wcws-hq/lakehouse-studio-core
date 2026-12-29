# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Things that hang off a saved query: visualizations, comments, versions, compute choice (SQLite, backend/data/query_assets.sqlite)."""
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator
from app.paths import data_file

DB_PATH = data_file("query_assets.sqlite")
MAX_VERSIONS_PER_QUERY = 200

_SCHEMA = """
create table if not exists visualizations (
    id text primary key,
    query_id text not null,
    name text not null,
    type text not null,
    config text not null,
    position integer not null,
    created_at text not null,
    updated_at text not null
);
create index if not exists visualizations_query on visualizations (query_id, position);
create table if not exists comments (
    id text primary key,
    query_id text not null,
    author text not null,
    body text not null,
    created_at text not null
);
create index if not exists comments_query on comments (query_id, created_at);
create table if not exists versions (
    id integer primary key autoincrement,
    query_id text not null,
    statement text not null,
    author text not null,
    created_at text not null
);
create index if not exists versions_query on versions (query_id, id desc);
create table if not exists compute (
    query_id text primary key,
    choice text not null
);
"""

_init_lock = threading.Lock()
_initialized = False


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _initialized:
            with _init_lock:
                conn.executescript(_SCHEMA)
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _viz(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["config"] = json.loads(d["config"])
    return d


# ---------- visualizations ----------

def list_visualizations(query_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        rows = c.execute("select * from visualizations where query_id = ? order by position, created_at, id", (query_id,)).fetchall()
    return [_viz(r) for r in rows]


def get_visualization(query_id: str, viz_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from visualizations where id = ? and query_id = ?", (viz_id, query_id)).fetchone()
    return _viz(r) if r else None


def create_visualization(query_id: str, name: str, type_: str, config: dict[str, Any]) -> dict[str, Any]:
    now = _now()
    vid = str(uuid.uuid4())
    with _connect() as c:
        position = c.execute("select coalesce(max(position) + 1, 0) from visualizations where query_id = ?", (query_id,)).fetchone()[0]
        c.execute("insert into visualizations (id, query_id, name, type, config, position, created_at, updated_at) values (?,?,?,?,?,?,?,?)",
                  (vid, query_id, name, type_, json.dumps(config), position, now, now))
    return get_visualization(query_id, vid)  # type: ignore[return-value]


def update_visualization(query_id: str, viz_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    sets, args = ["updated_at = ?"], [_now()]
    for k, v in fields.items():
        if k in ("name", "type"):
            sets.append(f"{k} = ?")
            args.append(v)
        elif k == "config":
            sets.append("config = ?")
            args.append(json.dumps(v))
    with _connect() as c:
        if c.execute(f"update visualizations set {', '.join(sets)} where id = ? and query_id = ?", [*args, viz_id, query_id]).rowcount == 0:
            return None
    return get_visualization(query_id, viz_id)


def delete_visualization(query_id: str, viz_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from visualizations where id = ? and query_id = ?", (viz_id, query_id)).rowcount > 0


# ---------- comments ----------

def list_comments(query_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from comments where query_id = ? order by created_at, id", (query_id,))]


def add_comment(query_id: str, author: str, body: str) -> dict[str, Any]:
    cid = str(uuid.uuid4())
    with _connect() as c:
        c.execute("insert into comments (id, query_id, author, body, created_at) values (?,?,?,?,?)", (cid, query_id, author, body, _now()))
        return dict(c.execute("select * from comments where id = ?", (cid,)).fetchone())


def get_comment(query_id: str, comment_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from comments where id = ? and query_id = ?", (comment_id, query_id)).fetchone()
        return dict(r) if r else None


def delete_comment(query_id: str, comment_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from comments where id = ? and query_id = ?", (comment_id, query_id)).rowcount > 0


# ---------- versions ----------

def list_versions(query_id: str, limit: int | None = None, before: int | None = None) -> list[dict[str, Any]]:
    """Newest first. `limit` and `before` (only ids below it) serve a paged call; without them every version comes back."""
    where, args = "query_id = ?", [query_id]
    if before is not None:
        where += " and id < ?"
        args.append(before)
    with _connect() as c:
        return [dict(r) for r in c.execute(f"select id, query_id, author, created_at from versions where {where} order by id desc" + (" limit ?" if limit is not None else ""),
                                           args + ([limit] if limit is not None else []))]


def get_version(query_id: str, version_id: int) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from versions where id = ? and query_id = ?", (version_id, query_id)).fetchone()
    return dict(r) if r else None


def add_version(query_id: str, statement: str, author: str) -> dict[str, Any] | None:
    """Records a snapshot unless the statement equals the newest one. Returns None when nothing changed."""
    with _connect() as c:
        last = c.execute("select statement from versions where query_id = ? order by id desc limit 1", (query_id,)).fetchone()
        if last is not None and last["statement"] == statement:
            return None
        cur = c.execute("insert into versions (query_id, statement, author, created_at) values (?,?,?,?)", (query_id, statement, author, _now()))
        c.execute("delete from versions where query_id = ? and id not in (select id from versions where query_id = ? order by id desc limit ?)",
                  (query_id, query_id, MAX_VERSIONS_PER_QUERY))
        return dict(c.execute("select * from versions where id = ?", (cur.lastrowid,)).fetchone())


def clear_versions(query_id: str) -> int:
    with _connect() as c:
        return c.execute("delete from versions where query_id = ?", (query_id,)).rowcount


# ---------- compute choice ----------

def get_compute(query_id: str) -> str | None:
    with _connect() as c:
        r = c.execute("select choice from compute where query_id = ?", (query_id,)).fetchone()
    return r["choice"] if r else None


def set_compute(query_id: str, choice: str) -> None:
    with _connect() as c:
        c.execute("insert into compute (query_id, choice) values (?, ?) on conflict(query_id) do update set choice = excluded.choice", (query_id, choice))


def clear_compute(query_id: str) -> None:
    with _connect() as c:
        c.execute("delete from compute where query_id = ?", (query_id,))


def delete_for_query(query_id: str) -> None:
    """Removes everything attached to a query; call when the query itself is deleted."""
    with _connect() as c:
        for table in ("visualizations", "comments", "versions", "compute"):
            c.execute(f"delete from {table} where query_id = ?", (query_id,))
