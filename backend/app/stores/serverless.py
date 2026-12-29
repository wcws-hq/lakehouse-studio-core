# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serverless compute state (SQLite, data_dir("serverless")/serverless.sqlite).

pools      named compute templates (what to launch, where, idle policy, budget)
clusters   the workers a pool has launched: a local worker process, a SkyPilot cluster or an SSH host session
segments   billed uptime intervals per cluster, the basis of the cost guard
events     the lifecycle record: cold start, ready, warm reuse, idle stop, down, guard refusals
runs       one row per task or query executed on a pool, with its streamed log and collected artifacts

Nothing secret is stored here: credentials stay in the cloud store and are read at launch time.
"""
import json
import os
import secrets as pysecrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from app.paths import data_dir
from app.stores.settings import Conflict, Invalid, NotFound

DB_PATH = data_dir("serverless") / "serverless.sqlite"

POOL_KINDS = ("local", "aws", "gcp", "azure", "digitalocean", "host")
CLUSTER_STATES = ("INIT", "UP", "STOPPED", "DOWN", "FAILED")
ACTIVE_RUN = ("queued", "starting", "running")

_SCHEMA = """
create table if not exists pools (
  id text primary key, name text not null unique, kind text not null, connection_id text,
  config text not null default '{}', created_by text not null, created_at text not null, updated_at text not null);
create table if not exists clusters (
  id text primary key, pool_id text not null references pools(id) on delete cascade, name text not null,
  state text not null, detail text, hourly_cost real not null default 0, instance text,
  created_at text not null, started_at text, stopped_at text, last_activity_at text,
  busy text, busy_pid integer, meta text not null default '{}');
create index if not exists clusters_pool on clusters (pool_id, state);
create table if not exists segments (
  id integer primary key autoincrement, cluster_id text not null references clusters(id) on delete cascade,
  pool_id text not null, started_at text not null, ended_at text, hourly_cost real not null);
create index if not exists segments_pool on segments (pool_id, started_at);
create index if not exists segments_cluster on segments (cluster_id, ended_at);
create table if not exists events (
  id integer primary key autoincrement, ts text not null, pool_id text not null, cluster_id text,
  kind text not null, message text not null, details text);
create index if not exists events_pool on events (pool_id, id desc);
create table if not exists runs (
  id integer primary key autoincrement, pool_id text not null, cluster_id text, kind text not null, label text,
  status text not null, cold_start integer not null default 0, queued_at text not null, started_at text, ended_at text,
  error text, job_run_id integer, task_key text, actor text, artifacts text not null default '[]',
  remote_id text, owner_pid integer, log text not null default '');
create index if not exists runs_pool on runs (pool_id, id desc);
create index if not exists runs_cluster on runs (cluster_id, status);
create table if not exists sky_envs (connection_id text primary key, port integer not null unique);
"""

_lock = threading.Lock()
_ready = False


def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_dt().isoformat(timespec="milliseconds")



@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        if not _ready:
            with _lock:
                if not _ready:
                    c.execute("pragma journal_mode=wal")
                    c.executescript(_SCHEMA)
                    c.commit()
                    DB_PATH.chmod(0o600)
                    _ready = True
        c.execute("pragma foreign_keys=on")
        yield c
        c.commit()
    finally:
        c.close()


# ---------------------------------------------------------------- pools

def _pool(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["config"] = json.loads(d["config"])
    return d


def list_pools() -> list[dict[str, Any]]:
    with _db() as c:
        return [_pool(r) for r in c.execute("select * from pools order by name collate nocase")]


def get_pool(pid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from pools where id=?", (pid,)).fetchone()
    if not r:
        raise NotFound("serverless pool not found")
    return _pool(r)


def create_pool(name: str, kind: str, connection_id: str | None, config: dict[str, Any], actor: str) -> dict[str, Any]:
    if kind not in POOL_KINDS:
        raise Invalid(f"unknown pool type: {kind}")
    pid = "sp_" + pysecrets.token_hex(4)
    now = now_iso()
    with _db() as c:
        if c.execute("select 1 from pools where name=? collate nocase", (name,)).fetchone():
            raise Conflict(f"a serverless pool named '{name}' already exists")
        c.execute("insert into pools (id,name,kind,connection_id,config,created_by,created_at,updated_at) values (?,?,?,?,?,?,?,?)",
                  (pid, name, kind, connection_id, json.dumps(config), actor, now, now))
    return get_pool(pid)


def update_pool(pid: str, name: str, connection_id: str | None, config: dict[str, Any]) -> dict[str, Any]:
    get_pool(pid)
    with _db() as c:
        if c.execute("select 1 from pools where name=? collate nocase and id<>?", (name, pid)).fetchone():
            raise Conflict(f"a serverless pool named '{name}' already exists")
        c.execute("update pools set name=?, connection_id=?, config=?, updated_at=? where id=?",
                  (name, connection_id, json.dumps(config), now_iso(), pid))
    return get_pool(pid)


def delete_pool(pid: str) -> None:
    get_pool(pid)
    with _db() as c:
        c.execute("delete from events where pool_id=?", (pid,))
        c.execute("delete from runs where pool_id=?", (pid,))
        c.execute("delete from segments where pool_id=?", (pid,))
        c.execute("delete from pools where id=?", (pid,))


def pools_for_connection(connection_id: str) -> list[dict[str, Any]]:
    return [p for p in list_pools() if p["connection_id"] == connection_id]


# ---------------------------------------------------------------- clusters

def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _cluster(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["meta"] = json.loads(d["meta"])
    if not pid_alive(d.pop("busy_pid")):
        d["busy"] = None  # whoever held it is gone, so nobody does
    return d


def try_hold(cid: str, reason: str) -> bool:
    """Atomically mark a cluster as in use by this process (provisioning, running a task, stopping). False when another live holder has it.
    Stored, not in memory, so that other API processes sharing this database leave it alone."""
    with _db() as c:
        c.execute("begin immediate")
        r = c.execute("select busy, busy_pid from clusters where id=?", (cid,)).fetchone()
        if r is None or (r["busy"] and pid_alive(r["busy_pid"])):
            return False
        c.execute("update clusters set busy=?, busy_pid=? where id=?", (reason, os.getpid(), cid))
    return True


def set_hold(cid: str, reason: str) -> None:
    """Change what this process's hold on a cluster is for (provisioning became a run)."""
    with _db() as c:
        c.execute("update clusters set busy=?, busy_pid=? where id=?", (reason, os.getpid(), cid))


def release_cluster(cid: str) -> None:
    with _db() as c:
        c.execute("update clusters set busy=null, busy_pid=null where id=?", (cid,))


def create_cluster(pool_id: str, name: str, state: str, hourly_cost: float, meta: dict[str, Any], instance: str | None = None, hold: str | None = None) -> dict[str, Any]:
    """New cluster row. `hold` creates it already held by this process, so no other process ever sees it free."""
    cid = "sc_" + pysecrets.token_hex(4)
    now = now_iso()
    with _db() as c:
        c.execute("insert into clusters (id,pool_id,name,state,instance,hourly_cost,created_at,last_activity_at,busy,busy_pid,meta) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, pool_id, name, state, instance, hourly_cost, now, now, hold, os.getpid() if hold else None, json.dumps(meta)))
    return get_cluster(cid)


def get_cluster(cid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from clusters where id=?", (cid,)).fetchone()
    if not r:
        raise NotFound("cluster not found")
    return _cluster(r)


def list_clusters(pool_id: str | None = None, include_down: bool = False, limit: int = 200) -> list[dict[str, Any]]:
    where, args = [], []
    if pool_id:
        where.append("pool_id=?")
        args.append(pool_id)
    if not include_down:
        where.append("state not in ('DOWN','FAILED')")
    clause = f"where {' and '.join(where)}" if where else ""
    with _db() as c:
        return [_cluster(r) for r in c.execute(f"select * from clusters {clause} order by created_at desc limit ?", [*args, limit])]


def set_cluster(cid: str, meta_update: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    allowed = {"name", "state", "detail", "hourly_cost", "instance", "started_at", "stopped_at", "last_activity_at"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"unknown cluster fields: {sorted(bad)}")
    with _db() as c:
        if meta_update is not None:
            r = c.execute("select meta from clusters where id=?", (cid,)).fetchone()
            if r:
                fields["meta"] = json.dumps({**json.loads(r["meta"]), **meta_update})
        if fields:
            c.execute(f"update clusters set {', '.join(f'{k}=?' for k in fields)} where id=?", [*fields.values(), cid])
    return get_cluster(cid)


def touch_cluster(cid: str) -> None:
    """Mark activity now: a run started or finished. The idle clock restarts from here."""
    with _db() as c:
        c.execute("update clusters set last_activity_at=? where id=?", (now_iso(), cid))


# ---------------------------------------------------------------- billed uptime

def open_segment(cluster_id: str, pool_id: str, hourly_cost: float) -> None:
    with _db() as c:
        if c.execute("select 1 from segments where cluster_id=? and ended_at is null", (cluster_id,)).fetchone():
            return
        c.execute("insert into segments (cluster_id,pool_id,started_at,hourly_cost) values (?,?,?,?)", (cluster_id, pool_id, now_iso(), hourly_cost))


def close_segments(cluster_id: str) -> None:
    with _db() as c:
        c.execute("update segments set ended_at=? where cluster_id=? and ended_at is null", (now_iso(), cluster_id))


def _spend(rows: list[sqlite3.Row], start: datetime, end: datetime) -> float:
    total = 0.0
    now = now_dt()
    for r in rows:
        a = max(datetime.fromisoformat(r["started_at"]), start)
        b = min(datetime.fromisoformat(r["ended_at"]) if r["ended_at"] else now, end)
        if b > a:
            total += (b - a).total_seconds() / 3600 * r["hourly_cost"]
    return total


def spend_today(pool_id: str) -> float:
    """Estimated spend of a pool since 00:00 UTC today: uptime hours times each cluster's hourly price."""
    start = now_dt().replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    with _db() as c:
        rows = c.execute("select * from segments where pool_id=? and (ended_at is null or ended_at>=?) and started_at<?",
                         (pool_id, start.isoformat(), end.isoformat())).fetchall()
    return _spend(rows, start, end)


def spend_by_day(days: int) -> dict[str, float]:
    """{UTC day: estimated spend of every pool} for the last `days` days including today (quotas and the usage charts)."""
    first = now_dt().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    with _db() as c:
        rows = c.execute("select * from segments where ended_at is null or ended_at>=?", (first.isoformat(),)).fetchall()
    return {(first + timedelta(days=i)).date().isoformat(): _spend(rows, first + timedelta(days=i), first + timedelta(days=i + 1)) for i in range(days)}


def spend_all_today() -> float:
    return spend_by_day(1)[now_dt().date().isoformat()]


def cluster_spend(cluster_id: str) -> float:
    with _db() as c:
        rows = c.execute("select * from segments where cluster_id=?", (cluster_id,)).fetchall()
    return _spend(rows, datetime.min.replace(tzinfo=timezone.utc), datetime.max.replace(tzinfo=timezone.utc))


# ---------------------------------------------------------------- events

def add_event(pool_id: str, cluster_id: str | None, kind: str, message: str, details: dict[str, Any] | None = None) -> None:
    with _db() as c:
        c.execute("insert into events (ts,pool_id,cluster_id,kind,message,details) values (?,?,?,?,?,?)",
                  (now_iso(), pool_id, cluster_id, kind, message, json.dumps(details) if details else None))
        c.execute("delete from events where pool_id=? and id not in (select id from events where pool_id=? order by id desc limit 2000)", (pool_id, pool_id))


def list_events(pool_id: str | None = None, cluster_id: str | None = None, limit: int = 100, offset: int = 0, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by id. `after` is a keyset resume clause (app.pagination.sql_after over id)."""
    where, args = [], []
    if pool_id:
        where.append("pool_id=?")
        args.append(pool_id)
    if cluster_id:
        where.append("cluster_id=?")
        args.append(cluster_id)
    if after and after[0]:
        where.append(after[0])
        args.extend(after[1])
    clause = f"where {' and '.join(where)}" if where else ""
    with _db() as c:
        rows = c.execute(f"select * from events {clause} order by id desc limit ? offset ?", [*args, limit, offset]).fetchall()
    return [{**dict(r), "details": json.loads(r["details"]) if r["details"] else None} for r in rows]


# ---------------------------------------------------------------- runs

def create_run(pool_id: str, kind: str, label: str | None, actor: str | None, job_run_id: int | None = None, task_key: str | None = None) -> int:
    with _db() as c:
        cur = c.execute("insert into runs (pool_id,kind,label,status,queued_at,actor,job_run_id,task_key,owner_pid) values (?,?,?,?,?,?,?,?,?)",
                        (pool_id, kind, label, "queued", now_iso(), actor, job_run_id, task_key, os.getpid()))
        return cur.lastrowid  # type: ignore[return-value]


def update_run(rid: int, **fields: Any) -> None:
    allowed = {"cluster_id", "status", "cold_start", "started_at", "ended_at", "error", "artifacts", "remote_id"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"unknown run fields: {sorted(bad)}")
    if "artifacts" in fields:
        fields["artifacts"] = json.dumps(fields["artifacts"])
    with _db() as c:
        c.execute(f"update runs set {', '.join(f'{k}=?' for k in fields)} where id=?", [*fields.values(), rid])


def append_log(rid: int, text: str) -> None:
    with _db() as c:
        c.execute("update runs set log = log || ? where id=?", (text, rid))


def _run(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d.pop("owner_pid", None)
    d["artifacts"] = json.loads(d["artifacts"])
    d["cold_start"] = bool(d["cold_start"])
    return d


def get_run(rid: int, offset: int = 0) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from runs where id=?", (rid,)).fetchone()
    if not r:
        raise NotFound("serverless run not found")
    d = _run(r)
    log = d.pop("log")
    return {"run": d, "log": log[offset:], "next_offset": len(log)}


def list_runs(pool_id: str | None = None, cluster_id: str | None = None, limit: int = 50, offset: int = 0, actor: str | None = None,
              after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Newest first by id. `after` is a keyset resume clause (app.pagination.sql_after over id)."""
    where, args = [], []
    if pool_id:
        where.append("pool_id=?")
        args.append(pool_id)
    if cluster_id:
        where.append("cluster_id=?")
        args.append(cluster_id)
    if actor is not None:
        where.append("actor=?")
        args.append(actor)
    if after and after[0]:
        where.append(after[0])
        args.extend(after[1])
    clause = f"where {' and '.join(where)}" if where else ""
    with _db() as c:
        rows = c.execute(f"select id,pool_id,cluster_id,kind,label,status,cold_start,queued_at,started_at,ended_at,error,job_run_id,task_key,actor,artifacts,remote_id,owner_pid "
                         f"from runs {clause} order by id desc limit ? offset ?", [*args, limit, offset]).fetchall()
    return [_run(r) for r in rows]


def active_runs(cluster_id: str | None = None, pool_id: str | None = None) -> list[dict[str, Any]]:
    where, args = ["status in ('queued','starting','running')"], []
    if cluster_id:
        where.append("cluster_id=?")
        args.append(cluster_id)
    if pool_id:
        where.append("pool_id=?")
        args.append(pool_id)
    with _db() as c:
        rows = c.execute(f"select id,pool_id,cluster_id,kind,label,status from runs where {' and '.join(where)}", args).fetchall()
    return [dict(r) for r in rows]


def interrupt_stale_runs() -> None:
    """Runs whose API process is gone have lost their driver thread and can never finish. Runs of live processes are left alone."""
    with _db() as c:
        rows = c.execute("select id, owner_pid from runs where status in ('queued','starting','running')").fetchall()
        for r in rows:
            if not pid_alive(r["owner_pid"]):
                c.execute("update runs set status='failed', ended_at=?, error='Interrupted by server restart' where id=?", (now_iso(), r["id"]))


def prune_runs(keep: int = 300) -> list[int]:
    """Keep the newest `keep` finished runs per pool. Returns the ids removed so their output files can go too."""
    removed: list[int] = []
    with _db() as c:
        for pool in c.execute("select distinct pool_id from runs").fetchall():
            rows = c.execute("select id from runs where pool_id=? and status not in ('queued','starting','running') order by id desc limit -1 offset ?",
                             (pool["pool_id"], keep)).fetchall()
            removed += [r["id"] for r in rows]
        if removed:
            c.execute(f"delete from runs where id in ({','.join('?' * len(removed))})", removed)
    return removed


# ---------------------------------------------------------------- SkyPilot environments

def env_port(connection_id: str, low: int, high: int, is_free: Any) -> int:
    """The API-server port reserved for a connection's isolated SkyPilot environment (allocated once, kept)."""
    with _db() as c:
        r = c.execute("select port from sky_envs where connection_id=?", (connection_id,)).fetchone()
        if r:
            return r["port"]
        used = {x["port"] for x in c.execute("select port from sky_envs")}
        for port in range(low, high):
            if port not in used and is_free(port):
                c.execute("insert into sky_envs (connection_id,port) values (?,?)", (connection_id, port))
                return port
    raise Conflict("no free port for another SkyPilot environment")
