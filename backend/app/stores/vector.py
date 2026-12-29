# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI Search index metadata and uploaded documents (SQLite, `data_dir("vector")`). The vectors themselves live in LanceDB under `data_dir("vector", "lance")`."""
import os
import sqlite3
from typing import Any

from app.agents.db import Db, dumps, loads, new_id, now_iso, pid_alive

_SCHEMA = """
create table if not exists indexes (
    name text primary key,
    description text not null default '',
    source text not null,
    embedding text not null,
    dimension integer not null default 0,
    hybrid integer not null default 1,
    chunk_size integer not null default 800,
    chunk_overlap integer not null default 100,
    status text not null default 'building',
    error text,
    progress_done integer,
    progress_total integer,
    row_count integer not null default 0,
    created_at text not null,
    updated_at text not null,
    last_synced_at text,
    created_by text not null default '',
    worker integer
);
create table if not exists documents (
    id text primary key,
    index_name text not null references indexes(name) on delete cascade,
    filename text not null,
    size integer not null default 0,
    chunks integer not null default 0,
    status text not null default 'building',
    error text,
    stored_path text,
    added_at text not null,
    worker integer
);
create index if not exists documents_index on documents (index_name, added_at);
"""

_db = Db("vector", "vector.sqlite", _SCHEMA)


class Conflict(Exception):
    """An index with this name already exists."""


def _index(r: sqlite3.Row, doc_count: int) -> dict[str, Any]:
    d = dict(r)
    d.pop("worker", None)
    done, total = d.pop("progress_done"), d.pop("progress_total")
    d["progress"] = {"done": done, "total": total} if total is not None else None
    d["source"] = loads(d["source"], {})
    d["embedding"] = loads(d["embedding"], {})
    d["hybrid"] = bool(d["hybrid"])
    d["doc_count"] = doc_count
    return d


def list_indexes() -> list[dict[str, Any]]:
    with _db.connect() as c:
        counts = {r["index_name"]: r["n"] for r in c.execute("select index_name, count(*) n from documents group by index_name")}
        return [_index(r, counts.get(r["name"], 0)) for r in c.execute("select * from indexes order by name")]


def get_index(name: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from indexes where name = ?", (name,)).fetchone()
        if r is None:
            return None
        n = c.execute("select count(*) n from documents where index_name = ?", (name,)).fetchone()["n"]
    return _index(r, n)


def create_index(*, name: str, description: str, source: dict[str, Any], embedding: dict[str, str], dimension: int, hybrid: bool, chunk_size: int,
                 chunk_overlap: int, created_by: str) -> dict[str, Any]:
    now = now_iso()
    try:
        with _db.connect() as c:
            c.execute("insert into indexes (name, description, source, embedding, dimension, hybrid, chunk_size, chunk_overlap, status, created_at, updated_at, created_by, worker)"
                      " values (?,?,?,?,?,?,?,?, 'building', ?,?,?,?)",
                      (name, description, dumps(source), dumps(embedding), dimension, int(hybrid), chunk_size, chunk_overlap, now, now, created_by, os.getpid()))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"An index named '{name}' already exists") from e
    return get_index(name) or {}


def update_index(name: str, **fields: Any) -> None:
    """Fields: status, error, row_count, last_synced_at, dimension, progress=(done, total)|None."""
    sets, args = [], []
    for k, v in fields.items():
        if k == "progress":
            sets += ["progress_done = ?", "progress_total = ?"]
            args += [None, None] if v is None else [v[0], v[1]]
        else:
            sets.append(f"{k} = ?")
            args.append(v)
    if fields.get("status") == "building":
        sets.append("worker = ?")
        args.append(os.getpid())
    sets.append("updated_at = ?")
    args += [now_iso(), name]
    with _db.connect() as c:
        c.execute(f"update indexes set {', '.join(sets)} where name = ?", args)


def delete_index(name: str) -> bool:
    with _db.connect() as c:
        return c.execute("delete from indexes where name = ?", (name,)).rowcount > 0


def mark_interrupted() -> list[tuple[str, str]]:
    """Indexes and documents still 'building' whose worker process is gone were interrupted by a restart. Rows owned by a live process are left alone.
    A documents index stays usable (its interrupted files show as errors); a table index must be synced again. Returns (index, doc id) of every interrupted document."""
    cut: list[tuple[str, str]] = []
    with _db.connect() as c:
        for r in c.execute("select id, index_name, worker from documents where status = 'building'").fetchall():
            if r["worker"] != os.getpid() and not pid_alive(r["worker"]):
                c.execute("update documents set status = 'error', error = 'The API restarted while this document was processed. Delete and upload it again.' where id = ?", (r["id"],))
                cut.append((r["index_name"], r["id"]))
        for r in c.execute("select name, source, worker from indexes where status = 'building'").fetchall():
            if r["worker"] != os.getpid() and not pid_alive(r["worker"]):
                if loads(r["source"], {}).get("kind") == "documents":
                    c.execute("update indexes set status = 'ready', error = null, progress_done = null, progress_total = null where name = ?", (r["name"],))
                else:
                    c.execute("update indexes set status = 'error', error = 'The API restarted while this index was building. Sync or recreate it.', progress_done = null, progress_total = null where name = ?", (r["name"],))
    return cut


def pending_documents(index_name: str) -> int:
    with _db.connect() as c:
        return c.execute("select count(*) n from documents where index_name = ? and status = 'building'", (index_name,)).fetchone()["n"]


def list_documents(index_name: str, limit: int | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by (added_at, id). `after` is the keyset clause of a page_token, `limit` the page size plus one."""
    sql = "select id, filename, size, chunks, status, error, added_at from documents where index_name = ?" + (f" and {after[0]}" if after else "") + " order by added_at desc, id desc"
    args: list[Any] = [index_name, *(after[1] if after else ())]
    if limit is not None:
        sql += " limit ?"
        args.append(limit)
    with _db.connect() as c:
        return [dict(r) for r in c.execute(sql, args)]


def get_document(index_name: str, doc_id: str) -> dict[str, Any] | None:
    with _db.connect() as c:
        r = c.execute("select * from documents where index_name = ? and id = ?", (index_name, doc_id)).fetchone()
    return dict(r) if r else None


def add_document(index_name: str, filename: str, size: int, stored_path: str) -> dict[str, Any]:
    doc_id = new_id()
    with _db.connect() as c:
        c.execute("insert into documents (id, index_name, filename, size, stored_path, added_at, worker) values (?,?,?,?,?,?,?)",
                  (doc_id, index_name, filename, size, stored_path, now_iso(), os.getpid()))
    return get_document(index_name, doc_id) or {}


def update_document(doc_id: str, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    with _db.connect() as c:
        c.execute(f"update documents set {sets} where id = ?", [*fields.values(), doc_id])


def delete_document(doc_id: str) -> None:
    with _db.connect() as c:
        c.execute("delete from documents where id = ?", (doc_id,))
