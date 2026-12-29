# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQLite persistence for notifications (data_dir('notify', 'notify.sqlite')): the in-app notification center, per-user
settings, personal Apprise destinations, Web Push subscriptions, per-dashboard viewer lists, the delivery log and the
workspace mail server. Secrets (destination URLs, mail server URL, push keys) are Fernet-encrypted by the caller.
"""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.paths import data_dir

_SCHEMA = """
create table if not exists user_settings (
    principal_id text primary key,
    email text not null default '',
    prefs text not null default '{}',
    updated_at integer not null
);
create table if not exists destinations (
    id text primary key,
    principal_id text not null,
    name text not null,
    service text not null,
    masked text not null,
    url text not null,
    created_at integer not null,
    last_status text,
    last_attempt_at integer,
    last_error text,
    unique (principal_id, name)
);
create table if not exists push_subscriptions (
    id text primary key,
    principal_id text not null,
    endpoint text not null unique,
    keys text not null,
    user_agent text not null default '',
    created_at integer not null,
    last_status text,
    last_attempt_at integer,
    last_error text
);
create table if not exists notifications (
    id integer primary key autoincrement,
    principal_id text not null,
    event text not null,
    title text not null,
    body text not null default '',
    url text,
    created_at integer not null,
    read_at integer
);
create index if not exists notifications_user on notifications(principal_id, id desc);
create table if not exists deliveries (
    id integer primary key autoincrement,
    ts integer not null,
    principal_id text,
    event text not null,
    title text not null,
    channel text not null,
    target text not null,
    ok integer not null,
    error text
);
create index if not exists deliveries_user on deliveries(principal_id, id desc);
create table if not exists dashboard_viewers (
    dashboard_id text primary key,
    users text not null default '[]',
    groups text not null default '[]',
    emails text not null default '[]',
    on_refresh integer not null default 0,
    updated_at integer not null
);
create table if not exists config (
    key text primary key,
    value text not null
);
"""

MAX_NOTIFICATIONS_PER_USER = 500
MAX_DELIVERIES = 2000

_lock = threading.Lock()
_ready = False


class NotifyStoreError(Exception):
    status = 400


class NotFound(NotifyStoreError):
    status = 404


class Conflict(NotifyStoreError):
    status = 409


def now_ms() -> int:
    return int(time.time() * 1000)


def _add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Databases created before a column existed get it on first use."""
    if column not in {r["name"] for r in conn.execute(f"pragma table_info({table})")}:
        conn.execute(f"alter table {table} add column {column} {decl}")


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    global _ready
    conn = sqlite3.connect(data_dir("notify") / "notify.sqlite", timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _ready:
            with _lock:
                if not _ready:
                    conn.execute("pragma journal_mode=wal")
                    conn.executescript(_SCHEMA)
                    _add_column(conn, "notifications", "kind", "text")
                    _add_column(conn, "user_settings", "toast", "text not null default '{}'")
                    _ready = True
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- user settings

def get_user_settings(pid: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from user_settings where principal_id=?", (pid,)).fetchone()
    return {"email": r["email"], "prefs": json.loads(r["prefs"]), "toast": json.loads(r["toast"])} if r else {"email": "", "prefs": {}, "toast": {}}


def save_user_settings(pid: str, email: str, prefs: dict[str, list[str]]) -> None:
    with _db() as c:
        c.execute("insert into user_settings (principal_id,email,prefs,updated_at) values (?,?,?,?) "
                  "on conflict(principal_id) do update set email=excluded.email, prefs=excluded.prefs, updated_at=excluded.updated_at",
                  (pid, email, json.dumps(prefs), now_ms()))


def save_toast_prefs(pid: str, toast: dict[str, Any]) -> None:
    """How this user's toasts look and which ones they want (position, duration, severities, muted events)."""
    with _db() as c:
        c.execute("insert into user_settings (principal_id,toast,updated_at) values (?,?,?) "
                  "on conflict(principal_id) do update set toast=excluded.toast, updated_at=excluded.updated_at",
                  (pid, json.dumps(toast), now_ms()))


def user_email(pid: str) -> str:
    return get_user_settings(pid)["email"]


# ---------------------------------------------------------------- personal destinations (Apprise URLs)

def list_destinations(pid: str, with_url: bool = False, limit: int | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """By name (case-insensitive), then id. `limit` and `after` (a keyset clause from `pagination.sql_after(["lower(name)", "id"], pager, desc=False)`) page it."""
    resume = f" and {after[0]}" if after and after[0] else ""
    with _db() as c:
        rows = c.execute(f"select * from destinations where principal_id=?{resume} order by lower(name), id" + ("" if limit is None else " limit ?"),
                         (pid, *(after[1] if resume else []), *(() if limit is None else (limit,)))).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if not with_url:
            d.pop("url")
        out.append(d)
    return out


def get_destination(did: str, pid: str, with_url: bool = False) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from destinations where id=? and principal_id=?", (did, pid)).fetchone()
    if r is None:
        raise NotFound("Destination not found")
    d = dict(r)
    if not with_url:
        d.pop("url")
    return d


def create_destination(pid: str, name: str, service: str, masked: str, url_enc: str) -> dict[str, Any]:
    did = uuid.uuid4().hex[:12]
    try:
        with _db() as c:
            c.execute("insert into destinations (id,principal_id,name,service,masked,url,created_at) values (?,?,?,?,?,?,?)",
                      (did, pid, name, service, masked, url_enc, now_ms()))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"You already have a destination named {name!r}") from e
    return get_destination(did, pid)


def delete_destination(did: str, pid: str) -> None:
    get_destination(did, pid)
    with _db() as c:
        c.execute("delete from destinations where id=?", (did,))


def record_destination_result(did: str, ok: bool, error: str | None) -> None:
    with _db() as c:
        c.execute("update destinations set last_status=?, last_attempt_at=?, last_error=? where id=?", ("ok" if ok else "failed", now_ms(), error, did))


# ---------------------------------------------------------------- Web Push subscriptions

def list_subscriptions(pid: str | None = None, limit: int | None = None, after: tuple[str, list[Any]] | None = None) -> list[dict[str, Any]]:
    """Oldest first by (created_at, id). `limit` and `after` (a keyset clause from `pagination.sql_after(["created_at", "id"], pager, desc=False)`) page it."""
    where = (["principal_id=?"] if pid else []) + ([after[0]] if after and after[0] else [])
    args = [*((pid,) if pid else ()), *(after[1] if after and after[0] else []), *(() if limit is None else (limit,))]
    with _db() as c:
        rows = c.execute("select * from push_subscriptions" + (f" where {' and '.join(where)}" if where else "") + " order by created_at, id"
                         + ("" if limit is None else " limit ?"), args).fetchall()
    return [dict(r) for r in rows]


def save_subscription(pid: str, endpoint: str, keys_enc: str, user_agent: str) -> dict[str, Any]:
    sid = uuid.uuid4().hex[:12]
    with _db() as c:
        c.execute("delete from push_subscriptions where endpoint=?", (endpoint,))
        c.execute("insert into push_subscriptions (id,principal_id,endpoint,keys,user_agent,created_at) values (?,?,?,?,?,?)",
                  (sid, pid, endpoint, keys_enc, user_agent[:300], now_ms()))
        return dict(c.execute("select * from push_subscriptions where id=?", (sid,)).fetchone())


def delete_subscription(sid: str, pid: str | None) -> bool:
    with _db() as c:
        cur = c.execute("delete from push_subscriptions where id=?" + (" and principal_id=?" if pid else ""), (sid, pid) if pid else (sid,))
        return cur.rowcount > 0


def record_subscription_result(sid: str, ok: bool, error: str | None) -> None:
    with _db() as c:
        c.execute("update push_subscriptions set last_status=?, last_attempt_at=?, last_error=? where id=?", ("ok" if ok else "failed", now_ms(), error, sid))


# ---------------------------------------------------------------- notification center

def add_notification(pid: str, event: str, title: str, body: str, url: str | None, kind: str | None = None) -> int:
    with _db() as c:
        cur = c.execute("insert into notifications (principal_id,event,title,body,url,created_at,kind) values (?,?,?,?,?,?,?)",
                        (pid, event, title[:300], body[:2000], url, now_ms(), kind))
        c.execute("delete from notifications where principal_id=? and id not in (select id from notifications where principal_id=? order by id desc limit ?)",
                  (pid, pid, MAX_NOTIFICATIONS_PER_USER))
        return cur.lastrowid  # type: ignore[return-value]


# ---------------------------------------------------------------- another environment's center

@contextmanager
def _db_at(root: Path) -> Iterator[sqlite3.Connection]:
    """The notification database of the environment whose state directory is `root`, for the control plane, which delivers account-level events (access requests) into each
    environment's own bell and reads each person's channel choices there. The directory must exist: an environment that never started has no one to tell yet."""
    conn = sqlite3.connect(root / "notify" / "notify.sqlite", timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("pragma journal_mode=wal")
        conn.executescript(_SCHEMA)
        _add_column(conn, "notifications", "kind", "text")
        _add_column(conn, "user_settings", "toast", "text not null default '{}'")
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_user_settings_at(root: Path, pid: str) -> dict[str, Any]:
    with _db_at(root) as c:
        r = c.execute("select email, prefs from user_settings where principal_id=?", (pid,)).fetchone()
    return {"email": r["email"], "prefs": json.loads(r["prefs"])} if r else {"email": "", "prefs": {}}


def add_notification_at(root: Path, pid: str, event: str, title: str, body: str, url: str | None, kind: str | None = None) -> None:
    with _db_at(root) as c:
        c.execute("insert into notifications (principal_id,event,title,body,url,created_at,kind) values (?,?,?,?,?,?,?)", (pid, event, title[:300], body[:2000], url, now_ms(), kind))
        c.execute("delete from notifications where principal_id=? and id not in (select id from notifications where principal_id=? order by id desc limit ?)",
                  (pid, pid, MAX_NOTIFICATIONS_PER_USER))


def list_notifications(pid: str, unread_only: bool, limit: int, before_id: int | None) -> dict[str, Any]:
    where, args = ["principal_id=?"], [pid]
    if unread_only:
        where.append("read_at is null")
    if before_id:
        where.append("id < ?")
        args.append(before_id)
    with _db() as c:
        rows = c.execute(f"select * from notifications where {' and '.join(where)} order by id desc limit ?", (*args, limit)).fetchall()
        unread = c.execute("select count(*) n from notifications where principal_id=? and read_at is null", (pid,)).fetchone()["n"]
    return {"items": [dict(r) for r in rows], "unread": unread}


def notifications_after(pid: str, after_id: int, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
    """Notifications newer than `after_id`, oldest first, with the user's unread count (what the live stream sends)."""
    with _db() as c:
        rows = c.execute("select * from notifications where principal_id=? and id > ? order by id asc limit ?", (pid, after_id, limit)).fetchall()
        unread = c.execute("select count(*) n from notifications where principal_id=? and read_at is null", (pid,)).fetchone()["n"]
    return [dict(r) for r in rows], unread


def latest_id(pid: str) -> int:
    with _db() as c:
        return c.execute("select coalesce(max(id), 0) m from notifications where principal_id=?", (pid,)).fetchone()["m"]


def unread_count(pid: str) -> int:
    with _db() as c:
        return c.execute("select count(*) n from notifications where principal_id=? and read_at is null", (pid,)).fetchone()["n"]


def mark_read(pid: str, nid: int | None) -> int:
    """Mark one notification (or all with nid=None) read. Returns how many changed."""
    with _db() as c:
        if nid is None:
            cur = c.execute("update notifications set read_at=? where principal_id=? and read_at is null", (now_ms(), pid))
        else:
            cur = c.execute("update notifications set read_at=? where id=? and principal_id=? and read_at is null", (now_ms(), nid, pid))
        return cur.rowcount


def delete_notification(pid: str, nid: int | None) -> int:
    """Delete one notification, or every read one with nid=None."""
    with _db() as c:
        cur = c.execute("delete from notifications where principal_id=? and id=?", (pid, nid)) if nid is not None else \
            c.execute("delete from notifications where principal_id=? and read_at is not null", (pid,))
        return cur.rowcount


# ---------------------------------------------------------------- delivery log

def record_delivery(pid: str | None, event: str, title: str, channel: str, target: str, ok: bool, error: str | None) -> None:
    with _db() as c:
        c.execute("insert into deliveries (ts,principal_id,event,title,channel,target,ok,error) values (?,?,?,?,?,?,?,?)",
                  (now_ms(), pid, event, title[:300], channel, target[:300], int(ok), error[:500] if error else None))
        c.execute("delete from deliveries where id not in (select id from deliveries order by id desc limit ?)", (MAX_DELIVERIES,))


def list_deliveries(pid: str | None, limit: int, before_id: int | None = None) -> list[dict[str, Any]]:
    """Newest first. `before_id` resumes after the last id of the previous page."""
    where = (["principal_id=?"] if pid else []) + (["id < ?"] if before_id is not None else [])
    args = [*((pid,) if pid else ()), *(() if before_id is None else (before_id,)), limit]
    with _db() as c:
        rows = c.execute("select * from deliveries" + (f" where {' and '.join(where)}" if where else "") + " order by id desc limit ?", args).fetchall()
    return [{**dict(r), "ok": bool(r["ok"])} for r in rows]


# ---------------------------------------------------------------- dashboard viewers

def get_viewers(dashboard_id: str) -> dict[str, Any]:
    with _db() as c:
        r = c.execute("select * from dashboard_viewers where dashboard_id=?", (dashboard_id,)).fetchone()
    if r is None:
        return {"dashboard_id": dashboard_id, "users": [], "groups": [], "emails": [], "on_refresh": False}
    return {"dashboard_id": dashboard_id, "users": json.loads(r["users"]), "groups": json.loads(r["groups"]), "emails": json.loads(r["emails"]),
            "on_refresh": bool(r["on_refresh"])}


def save_viewers(dashboard_id: str, users: list[str], groups: list[str], emails: list[str], on_refresh: bool) -> None:
    with _db() as c:
        c.execute("insert into dashboard_viewers (dashboard_id,users,groups,emails,on_refresh,updated_at) values (?,?,?,?,?,?) "
                  "on conflict(dashboard_id) do update set users=excluded.users, groups=excluded.groups, emails=excluded.emails, "
                  "on_refresh=excluded.on_refresh, updated_at=excluded.updated_at",
                  (dashboard_id, json.dumps(users), json.dumps(groups), json.dumps(emails), int(on_refresh), now_ms()))


def delete_viewers(dashboard_id: str) -> None:
    with _db() as c:
        c.execute("delete from dashboard_viewers where dashboard_id=?", (dashboard_id,))


# ---------------------------------------------------------------- config

def get_config(key: str) -> str | None:
    with _db() as c:
        r = c.execute("select value from config where key=?", (key,)).fetchone()
    return r["value"] if r else None


def set_config(key: str, value: str | None) -> None:
    with _db() as c:
        if value is None:
            c.execute("delete from config where key=?", (key,))
        else:
            c.execute("insert into config (key,value) values (?,?) on conflict(key) do update set value=excluded.value", (key, value))
