# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Engine connection config and SQL warehouses. Persisted in backend/data/compute.sqlite."""
import json
import math
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from app.auth.permissions import LEVELS
from app.git.vault import Vault, VaultError
from app.paths import data_file
from app.stores.settings import WAREHOUSE_SIZES, Conflict, Invalid, NotFound  # shared error types, mapped to HTTP statuses by routers

DB_PATH = data_file("compute.sqlite")

SIZES: list[dict[str, Any]] = [{"name": n, "dbu": d} for n, d in WAREHOUSE_SIZES]
SIZE_NAMES = [s["name"] for s in SIZES]
TYPES = ["Serverless", "Pro", "Classic"]
QUERIES_PER_CLUSTER = 10
MAX_CLUSTERS_LIMIT = 40

_lock = threading.Lock()
_ready = False

SCHEMA = """
create table if not exists engine_config (name text primary key, config text not null, updated_at text not null);
create table if not exists warehouses (
  id text primary key, name text not null unique, engine text not null, type text not null, size text not null,
  min_clusters integer not null, max_clusters integer not null, auto_stop_minutes integer not null,
  state text not null, last_error text, created_by text not null, created_at text not null, updated_at text not null,
  last_active_at text, started_at text);
create table if not exists warehouse_queries (
  id integer primary key autoincrement, warehouse_id text not null, statement text not null, status text not null,
  started_at text not null, duration_ms integer, row_count integer, error text, user text not null);
create index if not exists wq_wh on warehouse_queries (warehouse_id, id desc);
create table if not exists warehouse_clusters (
  id integer primary key autoincrement, warehouse_id text not null, ts text not null, clusters integer not null);
create index if not exists wc_wh on warehouse_clusters (warehouse_id, id desc);
create table if not exists warehouse_acl (
  warehouse_id text not null, principal_kind text not null, principal_id text not null, level text not null,
  primary key (warehouse_id, principal_kind, principal_id));
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db() -> sqlite3.Connection:
    global _ready
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    if not _ready:
        with _lock:
            if not _ready:
                c.execute("pragma journal_mode=wal")
                c.executescript(SCHEMA)
                if "tags" not in {r["name"] for r in c.execute("pragma table_info(warehouses)")}:
                    c.execute("alter table warehouses add column tags text not null default '{}'")
                c.commit()
                DB_PATH.chmod(0o600)
                _ready = True
    return c


# ---------- engine config ----------

SEALED = "enc:v1:"
SECRET_KEYS = ("password", "sql_password", "password_next", "password_history")  # the cluster role's password, the user-SQL role's, a new one being rotated in and the earlier ones (JSON list)
vault = Vault("compute")  # key in data/compute/secret.key (mode 600): the managed cluster's and external servers' passwords are not stored in clear text


def _is_clear(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and not value.startswith(SEALED)


def _seal_config(config: dict[str, Any]) -> dict[str, Any]:
    return {**config, **{k: SEALED + vault.encrypt({"password": config[k]}) for k in SECRET_KEYS if _is_clear(config.get(k))}}


def _open_config(config: dict[str, Any]) -> dict[str, Any]:
    opened = dict(config)
    for key in SECRET_KEYS:
        value = opened.get(key)
        if isinstance(value, str) and value.startswith(SEALED):
            try:
                opened[key] = vault.decrypt(value.removeprefix(SEALED))["password"]
            except VaultError:
                opened[key] = ""  # key file lost: the engine reports an authentication failure and a new password can be set
    return opened


def get_engine_config(name: str) -> dict[str, Any] | None:
    with _db() as c:
        r = c.execute("select config from engine_config where name=?", (name,)).fetchone()
    if not r:
        return None
    stored = json.loads(r["config"])
    if any(_is_clear(stored.get(k)) for k in SECRET_KEYS):
        save_engine_config(name, stored)  # written by an older version in clear text: seal it now
    return _open_config(stored)


def save_engine_config(name: str, config: dict[str, Any]) -> None:
    with _db() as c:
        c.execute("insert into engine_config (name,config,updated_at) values (?,?,?) "
                  "on conflict(name) do update set config=excluded.config, updated_at=excluded.updated_at",
                  (name, json.dumps(_seal_config(config)), _now()))


def delete_engine_config(name: str) -> None:
    """Forget an engine's saved settings (a Managed PostgreSQL clone that was deleted or never finished restoring)."""
    with _db() as c:
        c.execute("delete from engine_config where name=?", (name,))


# ---------- warehouses ----------

_active: dict[str, int] = {}
_peak: dict[str, int] = {}
_active_lock = threading.Lock()
_slot_freed = threading.Condition(_active_lock)  # signalled when a statement finishes, so one that waits for a free slot can start
_queued: dict[str, int] = {}
QUEUE_LIMIT = 20  # statements that may wait for a slot per warehouse (Databricks queues 1,000, but every waiting statement holds one of the API's request threads, so the queue stays short)
QUEUE_WAIT_SECONDS = 600  # a statement that has waited this long for a slot is refused


def active_queries(wid: str) -> int:
    return _active.get(wid, 0)


def capacity(max_clusters: int) -> int:
    return max_clusters * QUERIES_PER_CLUSTER


def _wh(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    active = active_queries(d["id"])
    running = d["state"] == "Running"
    d["active_queries"] = active
    d["queued_queries"] = _queued.get(d["id"], 0)
    d["max_queries"] = capacity(d["max_clusters"])
    d["active_clusters"] = min(d["max_clusters"], max(d["min_clusters"], math.ceil(active / QUERIES_PER_CLUSTER))) if running else 0
    d["peak_queries"] = _peak.get(d["id"], 0)
    d["tags"] = json.loads(d["tags"])
    d["dbu"] = next(s["dbu"] for s in SIZES if s["name"] == d["size"]) * d["active_clusters"]
    return d


def list_warehouses() -> list[dict[str, Any]]:
    with _db() as c:
        return [_wh(r) for r in c.execute("select * from warehouses order by name collate nocase")]


def get_warehouse(wid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from warehouses where id=?", (wid,)).fetchone()
    if not r:
        raise NotFound("warehouse not found")
    return _wh(r)


def _validate(name: str, wtype: str, size: str, min_c: int, max_c: int, auto_stop: int) -> str:
    if not isinstance(name, str) or not name.strip():
        raise Invalid("name cannot be empty")
    if len(name.strip()) > 120:
        raise Invalid("name is limited to 120 characters")
    if wtype not in TYPES:
        raise Invalid(f"type must be one of {', '.join(TYPES)}")
    if size not in SIZE_NAMES:
        raise Invalid(f"size must be one of {', '.join(SIZE_NAMES)}")
    if not 1 <= min_c <= max_c <= MAX_CLUSTERS_LIMIT:
        raise Invalid(f"scaling needs 1 <= min <= max <= {MAX_CLUSTERS_LIMIT}")
    if not 0 <= auto_stop <= 10080:
        raise Invalid("auto stop must be between 0 and 10080 minutes (0 disables it)")
    return name.strip()


def _clean_tags(tags: Any) -> dict[str, str]:
    if not isinstance(tags, dict):
        raise Invalid("tags must be an object of key/value pairs")
    out: dict[str, str] = {}
    for k, v in tags.items():
        k, v = str(k).strip(), str(v).strip()
        if not k:
            raise Invalid("tag keys cannot be empty")
        if len(k) > 128 or len(v) > 256:
            raise Invalid("tag keys are limited to 128 characters and values to 256")
        if k in out:
            raise Invalid(f"tag {k} appears twice")
        out[k] = v
    if len(out) > 20:
        raise Invalid("a warehouse can have at most 20 tags")
    return out


def create_warehouse(name: str, engine: str, wtype: str, size: str, min_clusters: int, max_clusters: int,
                     auto_stop_minutes: int, created_by: str, tags: dict[str, str] | None = None) -> dict[str, Any]:
    name = _validate(name, wtype, size, min_clusters, max_clusters, auto_stop_minutes)
    clean = _clean_tags(tags or {})
    wid = uuid.uuid4().hex[:16]
    with _db() as c:
        if c.execute("select 1 from warehouses where lower(name)=lower(?)", (name,)).fetchone():
            raise Conflict(f"a warehouse named {name} already exists")
        c.execute("insert into warehouses (id,name,engine,type,size,min_clusters,max_clusters,auto_stop_minutes,state,created_by,created_at,updated_at,tags) "
                  "values (?,?,?,?,?,?,?,?,'Stopped',?,?,?,?)",
                  (wid, name, engine, wtype, size, min_clusters, max_clusters, auto_stop_minutes, created_by, _now(), _now(), json.dumps(clean)))
    return get_warehouse(wid)


def update_warehouse(wid: str, fields: dict[str, Any]) -> dict[str, Any]:
    w = get_warehouse(wid)
    merged = {k: fields.get(k, w[k]) for k in ("name", "type", "size", "min_clusters", "max_clusters", "auto_stop_minutes", "engine", "tags")}
    name = _validate(merged["name"], merged["type"], merged["size"], merged["min_clusters"], merged["max_clusters"], merged["auto_stop_minutes"])
    tags = _clean_tags(merged["tags"])
    if merged["engine"] != w["engine"] and w["state"] != "Stopped":
        raise Invalid("stop the warehouse before changing its engine")
    with _db() as c:
        if c.execute("select 1 from warehouses where lower(name)=lower(?) and id<>?", (name, wid)).fetchone():
            raise Conflict(f"a warehouse named {name} already exists")
        c.execute("update warehouses set name=?, type=?, size=?, min_clusters=?, max_clusters=?, auto_stop_minutes=?, engine=?, tags=?, updated_at=? where id=?",
                  (name, merged["type"], merged["size"], merged["min_clusters"], merged["max_clusters"],
                   merged["auto_stop_minutes"], merged["engine"], json.dumps(tags), _now(), wid))
    _log_clusters(wid)
    return get_warehouse(wid)


def delete_warehouse(wid: str) -> dict[str, Any]:
    w = get_warehouse(wid)
    with _db() as c:
        c.execute("delete from warehouse_queries where warehouse_id=?", (wid,))
        c.execute("delete from warehouse_clusters where warehouse_id=?", (wid,))
        c.execute("delete from warehouse_acl where warehouse_id=?", (wid,))
        c.execute("delete from warehouses where id=?", (wid,))
    _active.pop(wid, None)
    _peak.pop(wid, None)
    return w


def set_state(wid: str, state: str, error: str | None = None) -> None:
    now = _now()
    with _db() as c:
        if state == "Running":
            c.execute("update warehouses set state=?, last_error=?, updated_at=?, started_at=?, last_active_at=? where id=?",
                      (state, error, now, now, now, wid))
        else:
            c.execute("update warehouses set state=?, last_error=?, updated_at=? where id=?", (state, error, now, wid))
    _log_clusters(wid)


def transition(wid: str, expect: str, to: str) -> bool:
    """Atomically move from state `expect` to `to`. False if the warehouse was not in `expect`."""
    with _db() as c:
        cur = c.execute("update warehouses set state=?, last_error=null, updated_at=? where id=? and state=?", (to, _now(), wid, expect))
        moved = cur.rowcount == 1
    if moved:
        _log_clusters(wid)
    return moved


def warehouses_for_engine(engine: str) -> list[dict[str, Any]]:
    return [w for w in list_warehouses() if w["engine"] == engine]


# ---------- query tracking ----------

@contextmanager
def query_slot(wid: str, statement: str, user: str) -> Iterator[dict[str, Any]]:
    """Counts a running query against a warehouse and records it. A statement that finds every slot taken waits in the queue for one (Databricks queues
    instead of refusing); a full queue or a wait past `QUEUE_WAIT_SECONDS` is refused. The caller sets rows/error on the yielded dict."""
    deadline = time.monotonic() + QUEUE_WAIT_SECONDS
    with _slot_freed:
        if _active.get(wid, 0) >= capacity(get_warehouse(wid)["max_clusters"]):
            if _queued.get(wid, 0) >= QUEUE_LIMIT:
                raise Invalid(f"warehouse queue is full ({QUEUE_LIMIT} statements are waiting); try again shortly")
            _queued[wid] = _queued.get(wid, 0) + 1
            try:
                while _active.get(wid, 0) >= capacity(get_warehouse(wid)["max_clusters"]):  # re-read the size: an administrator may add clusters while this waits
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise Invalid(f"the statement waited {QUEUE_WAIT_SECONDS // 60} minutes in the warehouse queue and was not started")
                    _slot_freed.wait(min(left, 1.0))
            finally:
                _queued[wid] -= 1
        _active[wid] = _active.get(wid, 0) + 1
        _peak[wid] = max(_peak.get(wid, 0), _active[wid])
    _log_clusters(wid)
    t0 = datetime.now(timezone.utc)
    started = t0.isoformat(timespec="milliseconds")
    info: dict[str, Any] = {"rows": None, "error": None}
    try:
        yield info
    except BaseException as e:
        info["error"] = info["error"] or str(e)
        raise
    finally:
        with _slot_freed:
            _active[wid] = max(0, _active.get(wid, 0) - 1)
            _slot_freed.notify_all()
        _log_clusters(wid)
        ms = int((datetime.now(timezone.utc) - t0).total_seconds() * 1000)
        with _db() as c:
            c.execute("insert into warehouse_queries (warehouse_id,statement,status,started_at,duration_ms,row_count,error,user) values (?,?,?,?,?,?,?,?)",
                      (wid, statement[:20000], "Failed" if info["error"] else "Finished", started, ms, info["rows"], info["error"], user))
            c.execute("update warehouses set last_active_at=? where id=?", (_now(), wid))
            c.execute("delete from warehouse_queries where warehouse_id=? and id not in "
                      "(select id from warehouse_queries where warehouse_id=? order by id desc limit 500)", (wid, wid))


def recent_queries(wid: str, limit: int = 50) -> list[dict[str, Any]]:
    get_warehouse(wid)
    with _db() as c:
        return [dict(r) for r in c.execute("select * from warehouse_queries where warehouse_id=? order by id desc limit ?", (wid, limit))]


def query_stats(wid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select count(*) n, coalesce(sum(status='Failed'),0) failed, coalesce(avg(duration_ms),0) avg_ms "
                      "from warehouse_queries where warehouse_id=?", (wid,)).fetchone()
    return {"total": r["n"], "failed": r["failed"], "avg_duration_ms": round(r["avg_ms"])}


# ---------- cluster history and monitoring ----------

CLUSTER_LOG_DAYS = 15
# range in minutes -> chart bucket in seconds
MONITOR_RANGES = {60: 60, 480: 300, 1440: 900, 4320: 3600, 10080: 7200}


def _log_clusters(wid: str) -> None:
    """Records the warehouse's running cluster count when it differs from the last recorded one."""
    try:
        n = get_warehouse(wid)["active_clusters"]
    except NotFound:
        return
    with _db() as c:
        last = c.execute("select clusters from warehouse_clusters where warehouse_id=? order by id desc limit 1", (wid,)).fetchone()
        if (last["clusters"] if last else 0) == n:
            return
        c.execute("insert into warehouse_clusters (warehouse_id, ts, clusters) values (?,?,?)", (wid, _now(), n))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=CLUSTER_LOG_DAYS)).isoformat(timespec="seconds")
        c.execute("delete from warehouse_clusters where warehouse_id=? and ts<? and id not in "
                  "(select id from warehouse_clusters where warehouse_id=? order by id desc limit 1)", (wid, cutoff, wid))


def monitoring(wid: str, minutes: int) -> dict[str, Any]:
    """Per-bucket series for the monitoring charts, derived from recorded queries and cluster changes."""
    get_warehouse(wid)
    if minutes not in MONITOR_RANGES:
        raise Invalid(f"range must be one of {', '.join(str(m) for m in MONITOR_RANGES)} minutes")
    bucket = MONITOR_RANGES[minutes]
    end = datetime.now(timezone.utc).timestamp()
    start = end - minutes * 60
    first = math.floor(start / bucket) * bucket
    count = math.ceil((end - first) / bucket)
    start_iso = datetime.fromtimestamp(start, timezone.utc).isoformat(timespec="seconds")
    with _db() as c:
        rows = c.execute("select started_at, duration_ms, status from warehouse_queries where warehouse_id=? order by id desc limit 500", (wid,)).fetchall()
        before = c.execute("select clusters from warehouse_clusters where warehouse_id=? and ts<? order by id desc limit 1", (wid, start_iso)).fetchone()
        logs = c.execute("select ts, clusters from warehouse_clusters where warehouse_id=? and ts>=? order by id", (wid, start_iso)).fetchall()
    spans = []
    failed = 0
    for r in rows:
        s = datetime.fromisoformat(r["started_at"]).timestamp()
        e = s + (r["duration_ms"] or 0) / 1000
        if e >= start:
            spans.append((s, e))
            failed += r["status"] == "Failed"
    events = [(datetime.fromisoformat(r["ts"]).timestamp(), r["clusters"]) for r in logs]
    level = before["clusters"] if before else 0
    points = []
    i = 0
    for b in range(count):
        bs, be = first + b * bucket, first + (b + 1) * bucket
        inside = [sp for sp in spans if sp[0] < be and sp[1] >= bs]
        marks = {bs, *(sp[0] for sp in inside if bs <= sp[0] < be)}
        peak = max((sum(1 for sp in inside if sp[0] <= t <= sp[1]) for t in marks), default=0)
        done = sum(1 for sp in spans if bs <= sp[1] < be)
        top = level
        while i < len(events) and events[i][0] < be:
            level = events[i][1]
            top = max(top, level)
            i += 1
        points.append({"t": int(bs * 1000), "peak_running": peak, "completed_per_min": round(done / (bucket / 60), 2), "clusters": top})
    return {"start": int(start * 1000), "end": int(end * 1000), "bucket_seconds": bucket, "points": points,
            "totals": {"queries": len(spans), "failed": failed}}


# ---------- permissions ----------

ACL_LEVELS = LEVELS["warehouse"]


def list_acl(wid: str) -> list[dict[str, str]]:
    get_warehouse(wid)
    with _db() as c:
        return [dict(r) for r in c.execute(
            "select principal_kind, principal_id, level from warehouse_acl where warehouse_id=? order by principal_kind, principal_id", (wid,))]


def replace_acl(wid: str, entries: list[dict[str, str]]) -> None:
    get_warehouse(wid)
    for e in entries:
        if e["level"] not in ACL_LEVELS:
            raise Invalid(f"level must be one of {', '.join(ACL_LEVELS)}")
        if e["principal_kind"] not in ("user", "group"):
            raise Invalid("principal_kind must be user or group")
    with _db() as c:
        c.execute("delete from warehouse_acl where warehouse_id=?", (wid,))
        c.executemany("insert or replace into warehouse_acl (warehouse_id, principal_kind, principal_id, level) values (?,?,?,?)",
                      [(wid, e["principal_kind"], e["principal_id"], e["level"]) for e in entries])
