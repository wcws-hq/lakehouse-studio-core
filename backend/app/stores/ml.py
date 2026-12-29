# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""ML metadata not kept by MLflow or Feast: serving endpoints, serving request log, Feast object specs (backend/data/ml.sqlite)."""
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterable, Iterator
from app.paths import data_file

DB_PATH = data_file("ml.sqlite")
MAX_REQUESTS_PER_ENDPOINT = 5000

_SCHEMA = """
create table if not exists endpoints (
    name text primary key,
    model_name text not null,
    ref_type text not null,
    ref text not null,
    port integer not null unique,
    desired_state text not null default 'stopped',
    description text,
    created_by text not null,
    created_at integer not null,
    updated_at integer not null
);
create table if not exists requests (
    id integer primary key autoincrement,
    endpoint text not null references endpoints(name) on delete cascade,
    ts integer not null,
    latency_ms real not null,
    status integer not null,
    request_bytes integer not null,
    error text
);
create index if not exists requests_endpoint on requests (endpoint, id desc);
create table if not exists acl (
    kind text not null,
    object text not null,
    principal_kind text not null,
    principal_id text not null,
    level text not null,
    primary key (kind, object, principal_kind, principal_id)
);
create table if not exists flags (
    key text primary key,
    value text not null
);
create table if not exists jobs (
    id text primary key,
    kind text not null,
    label text not null,
    status text not null,
    error text,
    result text,
    log text not null default '',
    started_at integer not null,
    finished_at integer
);
create table if not exists feast_entities (
    name text primary key,
    join_key text not null,
    value_type text not null,
    description text,
    created_at integer not null
);
create table if not exists feast_views (
    name text primary key,
    entity text not null,
    key_column text not null,
    engine text,
    schema_name text not null,
    table_name text not null,
    timestamp_column text,
    feature_columns text not null,
    ttl_days real,
    online integer not null default 1,
    description text,
    tags text not null default '{}',
    exported_at integer,
    exported_rows integer,
    created_at integer not null,
    updated_at integer not null
);
create table if not exists feast_services (
    name text primary key,
    features text not null,
    description text,
    created_at integer not null
);
create table if not exists owners (
    kind text not null,
    object text not null,
    owner text not null,
    created_at integer not null,
    primary key (kind, object)
);
"""

# Columns added after the first release: (table, column, definition). Applied to databases created before they existed.
_ADDED_COLUMNS = [
    ("endpoints", "tags", "text not null default '{}'"),
    ("endpoints", "workers", "integer not null default 1"),
    ("endpoints", "scale_to_zero", "integer not null default 0"),
    ("endpoints", "idle_minutes", "integer not null default 15"),
    ("endpoints", "task", "text"),
    ("endpoints", "started_by", "text"),
    ("requests", "response_bytes", "integer not null default 0"),
    ("requests", "requester", "text"),
    ("requests", "request_preview", "text"),
    ("requests", "response_preview", "text"),
    ("feast_entities", "created_by", "text"),
    ("feast_services", "created_by", "text"),
    ("jobs", "owner", "text"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, definition in _ADDED_COLUMNS:
        if column not in {r[1] for r in conn.execute(f"pragma table_info({table})")}:
            conn.execute(f"alter table {table} add column {column} {definition}")


_init_lock = threading.Lock()
_initialized = False


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    try:
        if not _initialized:
            with _init_lock:
                conn.execute("pragma journal_mode=wal")  # readers do not wait for a commit (see stores/workspace.py)
                conn.executescript(_SCHEMA)
                _migrate(conn)
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_ms() -> int:
    return int(time.time() * 1000)


# ----- serving endpoints -----

def _endpoint_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["tags"] = json.loads(d["tags"])
    d["scale_to_zero"] = bool(d["scale_to_zero"])
    return d


def list_endpoints() -> list[dict[str, Any]]:
    with _connect() as c:
        return [_endpoint_row(r) for r in c.execute("select * from endpoints order by name")]


def get_endpoint(name: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from endpoints where name = ?", (name,)).fetchone()
        return _endpoint_row(r) if r else None


def used_ports() -> set[int]:
    with _connect() as c:
        return {r[0] for r in c.execute("select port from endpoints")}


def create_endpoint(*, name: str, model_name: str, ref_type: str, ref: str, port: int, description: str | None, created_by: str,
                    tags: dict[str, str], workers: int, scale_to_zero: bool, idle_minutes: int, task: str) -> dict[str, Any]:
    t = now_ms()
    with _connect() as c:
        c.execute("insert into endpoints (name,model_name,ref_type,ref,port,description,created_by,created_at,updated_at,tags,workers,scale_to_zero,idle_minutes,task) "
                  "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (name, model_name, ref_type, ref, port, description, created_by, t, t, json.dumps(tags), workers, int(scale_to_zero), idle_minutes, task))
    return get_endpoint(name) or {}


def update_endpoint(name: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {"model_name", "ref_type", "ref", "desired_state", "description", "tags", "workers", "scale_to_zero", "idle_minutes", "task", "started_by"}
    sets = {k: (json.dumps(v) if k == "tags" else int(v) if k == "scale_to_zero" else v) for k, v in fields.items() if k in allowed}
    if sets:
        with _connect() as c:
            c.execute(f"update endpoints set {', '.join(f'{k} = ?' for k in sets)}, updated_at = ? where name = ?", (*sets.values(), now_ms(), name))
    return get_endpoint(name)


def delete_endpoint(name: str) -> None:
    with _connect() as c:
        c.execute("delete from endpoints where name = ?", (name,))


def record_request(endpoint: str, latency_ms: float, status: int, request_bytes: int, response_bytes: int, requester: str | None,
                   request_preview: str | None, response_preview: str | None, error: str | None) -> None:
    with _connect() as c:
        c.execute("insert into requests (endpoint,ts,latency_ms,status,request_bytes,response_bytes,requester,request_preview,response_preview,error) values (?,?,?,?,?,?,?,?,?,?)",
                  (endpoint, now_ms(), latency_ms, status, request_bytes, response_bytes, requester, request_preview, response_preview, error))
        c.execute("delete from requests where endpoint = ? and id <= (select max(id) from requests where endpoint = ?) - ?",
                  (endpoint, endpoint, MAX_REQUESTS_PER_ENDPOINT))


def _pct(sorted_values: list[float], p: float) -> float | None:
    return round(sorted_values[min(len(sorted_values) - 1, int(p * len(sorted_values)))], 2) if sorted_values else None


def request_stats(endpoint: str, window_ms: int | None = None) -> dict[str, Any]:
    since = now_ms() - window_ms if window_ms else 0
    with _connect() as c:
        rows = c.execute("select latency_ms, status from requests where endpoint = ? and ts >= ?", (endpoint, since)).fetchall()
    lat = sorted(r["latency_ms"] for r in rows)
    return {"count": len(rows), "errors": sum(1 for r in rows if r["status"] >= 400), "avg_ms": round(sum(lat) / len(lat), 2) if lat else None,
            "p50_ms": _pct(lat, 0.5), "p90_ms": _pct(lat, 0.9), "p99_ms": _pct(lat, 0.99), "max_ms": round(lat[-1], 2) if lat else None}


def request_buckets(endpoint: str, window_ms: int, bucket_ms: int) -> list[dict[str, Any]]:
    """Per-bucket request counts, 4xx/5xx counts, latency percentiles and mean request size across the window (empty buckets included)."""
    end = now_ms()
    first = (end - window_ms) // bucket_ms * bucket_ms
    with _connect() as c:
        rows = c.execute("select ts, latency_ms, status, request_bytes, response_bytes from requests where endpoint = ? and ts >= ? order by ts", (endpoint, first)).fetchall()
    grouped: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        grouped.setdefault(r["ts"] // bucket_ms * bucket_ms, []).append(r)
    out = []
    for start in range(first, end + 1, bucket_ms):
        rs = grouped.get(start, [])
        lat = sorted(r["latency_ms"] for r in rs)
        out.append({"ts": start, "count": len(rs), "qpm": round(len(rs) / (bucket_ms / 60000), 3),
                    "errors_4xx": sum(1 for r in rs if 400 <= r["status"] < 500), "errors_5xx": sum(1 for r in rs if r["status"] >= 500),
                    "p50_ms": _pct(lat, 0.5), "p90_ms": _pct(lat, 0.9), "p99_ms": _pct(lat, 0.99),
                    "avg_request_bytes": round(sum(r["request_bytes"] for r in rs) / len(rs)) if rs else None,
                    "avg_response_bytes": round(sum(r["response_bytes"] for r in rs) / len(rs)) if rs else None})
    return out


def last_request_ts(endpoint: str) -> int | None:
    with _connect() as c:
        r = c.execute("select max(ts) from requests where endpoint = ?", (endpoint,)).fetchone()
        return r[0]


def search_requests(endpoint: str, *, outcome: str, q: str | None, before: int | None, limit: int, payloads_of: str | None = None) -> list[dict[str, Any]]:
    """Newest-first request log page. `outcome` is all|success|error; `q` matches the requester, payload previews and error text.
    With `payloads_of` set, previews and error text are searched and returned only for that requester's rows; other rows keep their metadata."""
    where, args = ["endpoint = ?"], [endpoint]
    if outcome == "success":
        where.append("status < 400")
    elif outcome == "error":
        where.append("status >= 400")
    if before is not None:
        where.append("id < ?")
        args.append(before)
    if q:
        like = f"%{q.replace(chr(92), chr(92) * 2).replace('%', chr(92) + '%').replace('_', chr(92) + '_')}%"
        payload = "coalesce(request_preview,'') like ? escape '\\' or coalesce(response_preview,'') like ? escape '\\' or coalesce(error,'') like ? escape '\\'"
        if payloads_of is None:
            where.append(f"(coalesce(requester,'') like ? escape '\\' or {payload})")
            args += [like] * 4
        else:
            where.append(f"(coalesce(requester,'') like ? escape '\\' or (requester = ? and ({payload})))")
            args += [like, payloads_of, like, like, like]
    with _connect() as c:
        rows = [dict(r) for r in c.execute(
            f"select id, ts, latency_ms, status, request_bytes, response_bytes, requester, request_preview, response_preview, error from requests where {' and '.join(where)} order by id desc limit ?",
            (*args, limit))]
    if payloads_of is not None:
        for r in rows:
            if r["requester"] != payloads_of:
                r["request_preview"] = r["response_preview"] = r["error"] = None
    return rows


# ----- feast specs -----

def _view_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["feature_columns"] = json.loads(d["feature_columns"])
    d["tags"] = json.loads(d["tags"])
    d["online"] = bool(d["online"])
    return d


def list_entities() -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from feast_entities order by name")]


def get_entity(name: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from feast_entities where name = ?", (name,)).fetchone()
        return dict(r) if r else None


def put_entity(name: str, join_key: str, value_type: str, description: str | None, created_by: str) -> None:
    with _connect() as c:
        c.execute("insert into feast_entities (name,join_key,value_type,description,created_at,created_by) values (?,?,?,?,?,?)",
                  (name, join_key, value_type, description, now_ms(), created_by))


def delete_entity(name: str) -> None:
    with _connect() as c:
        c.execute("delete from feast_entities where name = ?", (name,))


def adopt_part_creators(table: str, creators: dict[str, str]) -> None:
    """Record the creator of entities or services made before it was kept: `{name: username}`; a row that already has one is left alone."""
    if table not in ("feast_entities", "feast_services"):
        raise ValueError(table)
    with _connect() as c:
        c.executemany(f"update {table} set created_by = ? where name = ? and created_by is null", [(who, name) for name, who in creators.items()])


def list_views() -> list[dict[str, Any]]:
    with _connect() as c:
        return [_view_row(r) for r in c.execute("select * from feast_views order by name")]


def get_view(name: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from feast_views where name = ?", (name,)).fetchone()
        return _view_row(r) if r else None


def put_view(v: dict[str, Any]) -> None:
    t = now_ms()
    with _connect() as c:
        c.execute(
            "insert into feast_views (name,entity,key_column,engine,schema_name,table_name,timestamp_column,feature_columns,ttl_days,online,description,tags,created_at,updated_at) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (v["name"], v["entity"], v["key_column"], v["engine"], v["schema_name"], v["table_name"], v["timestamp_column"], json.dumps(v["feature_columns"]),
             v["ttl_days"], int(v["online"]), v["description"], json.dumps(v["tags"]), t, t))


def mark_view_exported(name: str, rows: int) -> None:
    with _connect() as c:
        c.execute("update feast_views set exported_at = ?, exported_rows = ? where name = ?", (now_ms(), rows, name))


def delete_view(name: str) -> None:
    with _connect() as c:
        c.execute("delete from feast_views where name = ?", (name,))


def list_services() -> list[dict[str, Any]]:
    with _connect() as c:
        return [{**dict(r), "features": json.loads(r["features"])} for r in c.execute("select * from feast_services order by name")]


def get_service(name: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from feast_services where name = ?", (name,)).fetchone()
        return {**dict(r), "features": json.loads(r["features"])} if r else None


def put_service(name: str, features: list[dict[str, Any]], description: str | None, created_by: str) -> None:
    with _connect() as c:
        c.execute("insert into feast_services (name,features,description,created_at,created_by) values (?,?,?,?,?)",
                  (name, json.dumps(features), description, now_ms(), created_by))


def delete_service(name: str) -> None:
    with _connect() as c:
        c.execute("delete from feast_services where name = ?", (name,))


# ----- background jobs -----

MAX_JOBS = 100


def save_job(j: dict[str, Any]) -> None:
    with _connect() as c:
        c.execute(
            "insert into jobs (id,kind,label,status,error,result,log,started_at,finished_at,owner) values (?,?,?,?,?,?,?,?,?,?) "
            "on conflict(id) do update set status=excluded.status, error=excluded.error, result=excluded.result, log=excluded.log, finished_at=excluded.finished_at",
            (j["id"], j["kind"], j["label"], j["status"], j["error"], json.dumps(j["result"]) if j["result"] is not None else None, j["log"],
             j["started_at"], j["finished_at"], j["owner"]))
        if j["finished_at"]:
            c.execute("delete from jobs where id in (select id from jobs where finished_at is not null order by finished_at desc limit -1 offset ?)", (MAX_JOBS,))


def get_job(job_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from jobs where id = ?", (job_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["result"] = json.loads(d["result"]) if d["result"] else None
    return d


def interrupt_running_jobs() -> None:
    """Jobs run in API threads, so any job still marked running belongs to a process that has exited."""
    with _connect() as c:
        c.execute("update jobs set status = 'failed', error = 'Interrupted by an API restart', finished_at = ? where status = 'running'", (now_ms(),))


# ----- flags -----

def get_flag(key: str) -> str | None:
    with _connect() as c:
        r = c.execute("select value from flags where key = ?", (key,)).fetchone()
        return r[0] if r else None


def set_flag(key: str, value: str) -> None:
    with _connect() as c:
        c.execute("insert into flags (key,value) values (?,?) on conflict(key) do update set value = excluded.value", (key, value))


ACL_GEN = 0  # bumped by every write to `acl`: caches built from access lists (app/auth/data_access.py) reload when it moves


def signature() -> tuple[Any, ...]:
    """Changes when any process writes this database (the modification time and size of the file and of its write-ahead log when that holds frames): a cache built from it
    (`app/auth/rbac.py` keeps every access list and creator in memory) compares it, with ACL_GEN for writes made in this process, before it trusts itself."""
    out: list[Any] = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(f"{DB_PATH}{suffix}")
            out.append(None if suffix and st.st_size == 0 else (st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


# ----- object permissions (serving endpoints, gateway endpoints, registered models, experiments, feature views) -----

def list_acl(kind: str, obj: str) -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute(
            "select principal_kind, principal_id, level from acl where kind = ? and object = ? order by principal_kind, principal_id", (kind, obj))]


def all_acl(kinds: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Every access-list entry of every object kind (or only of `kinds`), for the access review report and the data-access resolver, which wants three kinds out of the
    millions of rows a big workspace holds and reloads them every few seconds."""
    wanted = tuple(kinds) if kinds is not None else None
    where = f" where kind in ({','.join('?' * len(wanted))})" if wanted else ""
    with _connect() as c:
        return [dict(r) for r in c.execute(f"select kind, object, principal_kind, principal_id, level from acl{where} order by kind, object, principal_kind, principal_id", wanted or ())]


def replace_acl(kind: str, obj: str, entries: list[dict[str, str]]) -> None:
    global ACL_GEN
    with _connect() as c:
        c.execute("delete from acl where kind = ? and object = ?", (kind, obj))
        c.executemany("insert into acl (kind, object, principal_kind, principal_id, level) values (?,?,?,?,?)",
                      [(kind, obj, e["principal_kind"], e["principal_id"], e["level"]) for e in entries])
    ACL_GEN += 1


def delete_acl(kind: str, obj: str) -> None:
    """An object was deleted: its access list and its creator record go with it, so a later object of the same name starts clean."""
    global ACL_GEN
    with _connect() as c:
        c.execute("delete from acl where kind = ? and object = ?", (kind, obj))
        c.execute("delete from owners where kind = ? and object = ?", (kind, obj))
    ACL_GEN += 1


def rename_acl(kind: str, old: str, new: str) -> None:
    """An object was renamed (models, endpoints and views are named by their key): its access list and its creator record follow it."""
    global ACL_GEN
    with _connect() as c:
        c.execute("update acl set object = ? where kind = ? and object = ?", (new, kind, old))
        c.execute("update owners set object = ? where kind = ? and object = ?", (new, kind, old))
    ACL_GEN += 1


# ----- creators (who always manages what they made) -----

def set_owner(kind: str, obj: str, owner: str) -> None:
    """The creation of an object: record who made it (replacing a record left by an earlier object of the same name). Every creation path calls this."""
    global ACL_GEN
    with _connect() as c:
        c.execute("insert into owners (kind, object, owner, created_at) values (?,?,?,?) on conflict(kind, object) do update set owner = excluded.owner, created_at = excluded.created_at",
                  (kind, obj, owner, now_ms()))
    ACL_GEN += 1


def adopt_owners(rows: list[tuple[str, str, str]]) -> int:
    """Record creators found elsewhere (the migration of objects made before creators were recorded): [(kind, object, owner)]. A record that exists stays; returns how many were added."""
    global ACL_GEN
    if not rows:
        return 0
    with _connect() as c:
        before = c.total_changes
        c.executemany("insert or ignore into owners (kind, object, owner, created_at) values (?,?,?,?)", [(k, o, w, now_ms()) for k, o, w in rows])
        added = c.total_changes - before
    ACL_GEN += 1
    return added


def owner_of(kind: str, obj: str) -> str | None:
    with _connect() as c:
        r = c.execute("select owner from owners where kind = ? and object = ?", (kind, obj)).fetchone()
        return r[0] if r else None


def all_owners() -> dict[tuple[str, str], str]:
    with _connect() as c:
        return {(r["kind"], r["object"]): r["owner"] for r in c.execute("select kind, object, owner from owners")}
