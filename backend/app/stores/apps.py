# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Hosted apps store (SQLite, backend/data/apps.sqlite).

The database also holds per-app environment variables (including secrets), so the file is kept at mode 600.
Timestamps are epoch milliseconds.
"""
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator
from app.paths import data_file

DB_PATH = data_file("apps.sqlite")

_SCHEMA = """
create table if not exists apps (
    id text primary key,
    name text not null unique collate nocase,
    template text not null,
    kind text not null,
    status text not null default 'stopped',
    port integer,
    pid integer,
    owner_pid integer,
    started_at integer,
    exit_code integer,
    created_at integer not null,
    updated_at integer not null
);
create table if not exists app_env (
    app_id text not null references apps(id) on delete cascade,
    key text not null,
    value text not null,
    primary key (app_id, key)
);
create table if not exists app_resources (
    app_id text not null references apps(id) on delete cascade,
    key text not null,
    type text not null,
    resource_id text not null,
    resource_name text not null,
    permission text not null,
    primary key (app_id, key)
);
create table if not exists app_deployments (
    id text primary key,
    app_id text not null references apps(id) on delete cascade,
    created_at integer not null,
    finished_at integer,
    status text not null,
    source text not null,
    commit_sha text,
    error text
);
"""

# Columns added after the first release; applied to databases created before them.
_ADDED_COLUMNS = {
    "description": "text not null default ''",
    "created_by": "text not null default 'me'",
    "starred": "integer not null default 0",
    "git_url": "text",
    "git_provider": "text",
    "git_ref": "text",
    "git_ref_type": "text",
    "git_path": "text",
    "git_commit": "text",
}

_init_lock = threading.Lock()
_initialized = False

_UPDATABLE = {"name", "status", "port", "pid", "owner_pid", "started_at", "exit_code", "description", "starred", "git_commit"}


class AppNameTaken(Exception):
    pass


def _now() -> int:
    return int(time.time() * 1000)


def _migrate(conn: sqlite3.Connection) -> None:
    have = {r["name"] for r in conn.execute("pragma table_info(apps)")}
    for col, decl in _ADDED_COLUMNS.items():
        if col not in have:
            conn.execute(f"alter table apps add column {col} {decl}")


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _init_lock:
        if not _initialized:
            fd = os.open(DB_PATH, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
            os.chmod(DB_PATH, 0o600)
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


def create(name: str, template: str, kind: str, *, description: str = "", created_by: str = "me",
           git: dict[str, Any] | None = None) -> dict[str, Any]:
    app_id = uuid.uuid4().hex[:8]
    now = _now()
    git = git or {}
    try:
        with _connect() as c:
            c.execute(
                "insert into apps (id, name, template, kind, description, created_by, git_url, git_provider, git_ref, git_ref_type,"
                " git_path, created_at, updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (app_id, name, template, kind, description, created_by, git.get("url"), git.get("provider"), git.get("ref"),
                 git.get("ref_type"), git.get("path"), now, now))
    except sqlite3.IntegrityError:
        raise AppNameTaken(name) from None
    return get(app_id)  # type: ignore[return-value]


def get(app_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from apps where id = ?", (app_id,)).fetchone()
    return dict(r) if r else None


def list_all() -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from apps order by created_at desc, id desc")]


def update(app_id: str, **fields: Any) -> dict[str, Any] | None:
    bad = set(fields) - _UPDATABLE
    if bad:
        raise ValueError(f"cannot update {sorted(bad)}")
    cols = ", ".join(f"{k} = ?" for k in fields)
    try:
        with _connect() as c:
            c.execute(f"update apps set {cols}, updated_at = ? where id = ?", (*fields.values(), _now(), app_id))
    except sqlite3.IntegrityError:
        raise AppNameTaken(str(fields.get("name"))) from None
    return get(app_id)


def set_starred(app_id: str, starred: bool) -> None:
    """Favoriting is a personal bookmark, so it does not touch updated_at."""
    with _connect() as c:
        c.execute("update apps set starred = ? where id = ?", (int(starred), app_id))


def delete(app_id: str) -> bool:
    with _connect() as c:
        return c.execute("delete from apps where id = ?", (app_id,)).rowcount > 0


def get_env(app_id: str) -> dict[str, str]:
    with _connect() as c:
        return {r["key"]: r["value"] for r in c.execute("select key, value from app_env where app_id = ? order by key", (app_id,))}


def set_env(app_id: str, env: dict[str, str]) -> None:
    """Replace the whole environment of an app."""
    with _connect() as c:
        c.execute("delete from app_env where app_id = ?", (app_id,))
        c.executemany("insert into app_env (app_id, key, value) values (?,?,?)", [(app_id, k, v) for k, v in env.items()])
        c.execute("update apps set updated_at = ? where id = ?", (_now(), app_id))


def get_resources(app_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute(
            "select key, type, resource_id, resource_name, permission from app_resources where app_id = ? order by rowid", (app_id,))]


def set_resources(app_id: str, resources: list[dict[str, Any]]) -> None:
    """Replace all resources of an app."""
    with _connect() as c:
        c.execute("delete from app_resources where app_id = ?", (app_id,))
        c.executemany(
            "insert into app_resources (app_id, key, type, resource_id, resource_name, permission) values (?,?,?,?,?,?)",
            [(app_id, r["key"], r["type"], r["resource_id"], r["resource_name"], r["permission"]) for r in resources])
        c.execute("update apps set updated_at = ? where id = ?", (_now(), app_id))


def add_deployment(app_id: str, source: str) -> dict[str, Any]:
    dep_id = uuid.uuid4().hex[:12]
    with _connect() as c:
        c.execute("insert into app_deployments (id, app_id, created_at, status, source) values (?,?,?,?,?)",
                  (dep_id, app_id, _now(), "deploying", source))
        return dict(c.execute("select * from app_deployments where id = ?", (dep_id,)).fetchone())


def finish_deployment(dep_id: str, status: str, commit_sha: str | None = None, error: str | None = None) -> dict[str, Any]:
    with _connect() as c:
        c.execute("update app_deployments set status = ?, finished_at = ?, commit_sha = ?, error = ? where id = ?",
                  (status, _now(), commit_sha, error, dep_id))
        return dict(c.execute("select * from app_deployments where id = ?", (dep_id,)).fetchone())


def fail_interrupted_deployments() -> None:
    """A deployment still `deploying` when the server starts was cut off by a restart: it can never finish, so it is recorded as failed."""
    with _connect() as c:
        c.execute("update app_deployments set status = 'failed', finished_at = ?, error = ? where status = 'deploying'",
                  (_now(), "The server restarted while this deployment was running"))


def list_deployments(app_id: str) -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from app_deployments where app_id = ? order by created_at desc, rowid desc", (app_id,))]
