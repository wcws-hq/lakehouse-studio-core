# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The diagnostics SQLite store: schema, connections and the key-value settings rows.

One file per environment: `<data root>/diagnostics/diagnostics.sqlite` (WAL, 10 s busy timeout, incremental auto-vacuum so retention gives space back).
Every `ts` column is integer epoch milliseconds; the API turns them into ISO strings. Writers are the process-local `Sink` (app/diagnostics/sink.py) and the
short transactions of the API's own changes; readers open short connections.
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

from app.paths import data_dir

SCHEMA = """
create table if not exists meta (key text primary key, value text not null);
create table if not exists kv (key text primary key, value text not null, updated_at integer not null default 0);
create table if not exists releases (release text primary key, first_seen integer not null);
create table if not exists issues (
  id integer primary key autoincrement, fingerprint text not null unique, type text not null, source text not null, title text not null, culprit text not null,
  level text not null default 'error', status text not null default 'new', first_seen integer not null, last_seen integer not null, count integer not null default 0,
  users integer not null default 0, environments text not null default '[]', releases text not null default '[]', first_release text, last_release text,
  assignee text, fix_ref text, resolved_at integer, resolved_release text, regressions integer not null default 0, comments integer not null default 0,
  alert_kind text, alert_info text);
create index if not exists issues_last on issues (last_seen);
create index if not exists issues_status on issues (status, last_seen);
create index if not exists issues_alert on issues (alert_kind) where alert_kind is not null;
create table if not exists issue_users (issue_id integer not null, user_id text not null, username text, first_seen integer not null, last_seen integer not null,
  n integer not null default 0, primary key (issue_id, user_id));
create index if not exists issue_users_user on issue_users (user_id);
create table if not exists issue_hourly (issue_id integer not null, hour integer not null, n integer not null, primary key (issue_id, hour));
create index if not exists issue_hourly_hour on issue_hourly (hour);
create table if not exists event_hourly (hour integer not null, type text not null, n integer not null, primary key (hour, type));
create table if not exists event_minute (minute integer primary key, n integer not null);
create table if not exists occurrences (
  id integer primary key autoincrement, issue_id integer not null, ts integer not null, is_first integer not null default 0, trace_id text, request_id text,
  user_id text, username text, role text, environment text, release text, route text, method text, status integer, duration_ms real, session_id text,
  message text, stack text, breadcrumbs text, request text, client text, context text, type_detail text, ip_hash text);
create index if not exists occ_issue on occurrences (issue_id, id);
create index if not exists occ_trace on occurrences (trace_id) where trace_id is not null;
create index if not exists occ_request on occurrences (request_id) where request_id is not null;
create index if not exists occ_user on occurrences (user_id, ts);
create index if not exists occ_ts on occurrences (ts);
create table if not exists comments (id integer primary key autoincrement, issue_id integer not null, ts integer not null, author text not null, text text not null,
  client_id text, unique (issue_id, client_id));
create table if not exists history (id integer primary key autoincrement, issue_id integer not null, ts integer not null, actor text not null, event text not null,
  from_v text, to_v text);
create index if not exists history_issue on history (issue_id, id);
create table if not exists activity (
  id integer primary key autoincrement, ts integer not null, kind text not null default 'request', user_id text, username text, method text, route text, status integer,
  latency_ms real, trace_id text, request_id text, size integer, ip_hash text, ip_raw text, environment text, token_id text, scope_denied text, session_id text);
create index if not exists activity_ts on activity (ts);
create index if not exists activity_user on activity (user_id, ts);
create index if not exists activity_trace on activity (trace_id) where trace_id is not null;
create index if not exists activity_request on activity (request_id) where request_id is not null;
create table if not exists ux_trail (id integer primary key autoincrement, ts integer not null, user_id text not null, username text, session_id text, route text,
  label text, trace_id text);
create index if not exists ux_user on ux_trail (user_id, ts);
create index if not exists ux_ts on ux_trail (ts);
create table if not exists rollup (hour integer not null, method text not null, route text not null, status_class integer not null, n integer not null default 0,
  sum_ms real not null default 0, max_ms real not null default 0, b0 integer not null default 0, b1 integer not null default 0, b2 integer not null default 0,
  b3 integer not null default 0, b4 integer not null default 0, b5 integer not null default 0, b6 integer not null default 0, b7 integer not null default 0,
  b8 integer not null default 0, primary key (hour, method, route, status_class));
create table if not exists reports (id integer primary key autoincrement, ts integer not null, user_id text, username text, client_id text not null unique,
  message text, trace_id text, route text, release text, status text not null default 'new', issue_id integer, breadcrumbs text);
create index if not exists reports_ts on reports (ts);
create table if not exists seen_events (event_id text primary key, ts integer not null);
create table if not exists user_prefs (user_id text primary key, opted_out integer not null default 0, updated_at integer not null);
create table if not exists purges (id integer primary key autoincrement, ts integer not null, actor text not null, detail text not null);
create table if not exists alert_state (key text primary key, last_at integer not null, n integer not null default 0);
create table if not exists digest (id integer primary key autoincrement, ts integer not null, event text not null, title text not null, body text not null, url text);
"""
BUCKET_BOUNDS_MS = (10, 25, 50, 100, 250, 500, 1000, 2500)  # b0 below 10 ms ... b7 below 2.5 s, b8 slower

_init_lock = threading.Lock()
_initialised: set[str] = set()
_keys: dict[str, bytes] = {}


def default_path() -> Path:
    return data_dir("diagnostics") / "diagnostics.sqlite"


def path_at(root: Path) -> Path:
    """The store of the environment whose data root is `root` (the control-plane proxy writes to the environment it served)."""
    folder = root / "diagnostics"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "diagnostics.sqlite"


def connect(path: Path | None = None, *, readonly: bool = False) -> sqlite3.Connection:
    p = path or default_path()
    key = str(p)
    if key not in _initialised:
        with _init_lock:
            if key not in _initialised:
                c = sqlite3.connect(p, timeout=10)
                try:
                    if c.execute("pragma auto_vacuum").fetchone()[0] == 0 and not c.execute("select 1 from sqlite_master limit 1").fetchone():
                        c.execute("pragma auto_vacuum=incremental")
                    c.execute("pragma journal_mode=wal")
                    c.executescript(SCHEMA)
                    c.commit()
                finally:
                    c.close()
                _initialised.add(key)
    c = sqlite3.connect(p, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("pragma busy_timeout=10000")
    c.execute("pragma synchronous=normal")
    if readonly:
        c.execute("pragma query_only=on")
    return c


def kv_get(c: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = c.execute("select value from kv where key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def kv_set(c: sqlite3.Connection, key: str, value: Any, now_ms: int) -> None:
    c.execute("insert into kv (key, value, updated_at) values (?,?,?) on conflict(key) do update set value=excluded.value, updated_at=excluded.updated_at",
              (key, json.dumps(value), now_ms))


def ip_key(path: Path | None = None) -> bytes:
    """The workspace key IP addresses are hashed with (generated once, stored in the diagnostics database, never returned by the API)."""
    p = str(path or default_path())
    cached = _keys.get(p)
    if cached:
        return cached
    with closing(connect(path)) as c:
        row = c.execute("select value from meta where key='ip_key'").fetchone()
        if row is None:
            c.execute("insert or ignore into meta (key, value) values ('ip_key', ?)", (secrets.token_hex(32),))
            row = c.execute("select value from meta where key='ip_key'").fetchone()
    _keys[p] = bytes.fromhex(row["value"])
    return _keys[p]


def hash_ip(ip: str | None, path: Path | None = None) -> str | None:
    if not ip:
        return None
    return hmac.new(ip_key(path), ip.encode(), hashlib.sha256).hexdigest()[:16]


def used_bytes(c: sqlite3.Connection) -> int:
    """Bytes of pages in use (the file may be larger until incremental vacuum returns free pages)."""
    page = c.execute("pragma page_size").fetchone()[0]
    return page * (c.execute("pragma page_count").fetchone()[0] - c.execute("pragma freelist_count").fetchone()[0])


def file_bytes(path: Path | None = None) -> int:
    p = path or default_path()
    total = 0
    for suffix in ("", "-wal"):
        try:
            total += Path(str(p) + suffix).stat().st_size
        except OSError:
            pass
    return total
