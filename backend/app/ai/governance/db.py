# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one sqlite file of AI governance, `data_dir("ai")/governance.sqlite`: templates, versions and assignments (`templates.py`), plus the tables other
governance modules keep in the same file (decisions, review items, purge history). Each module passes its own schema script to `connect`; the script runs
once per process for each database file, so it MUST be idempotent (`create table if not exists`)."""
import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterator

from app.paths import data_dir

DB_FILE = "governance.sqlite"
BUSY_TIMEOUT_S = 30

_SCHEMA = """
create table if not exists templates (
  id text primary key, name text not null unique, description text not null default '', builtin integer not null default 0,
  base_template_id text, created_at text not null, created_by text not null, archived_at text, current_version integer not null);
create table if not exists template_versions (
  template_id text not null references templates(id), version integer not null, body text not null, hash text not null, note text not null default '',
  created_at text not null, created_by text not null, primary key (template_id, version));
create table if not exists assignments (
  scope_kind text not null check (scope_kind in ('workspace', 'space', 'agent', 'endpoint')), scope_id text not null,
  template_id text not null references templates(id), pinned_version integer, set_by text not null, set_at text not null,
  primary key (scope_kind, scope_id));
create trigger if not exists template_versions_no_update before update on template_versions
  begin select raise(abort, 'template versions are immutable: add a new version instead'); end;
create trigger if not exists template_versions_no_delete before delete on template_versions
  begin select raise(abort, 'template versions are immutable: add a new version instead'); end;
"""

_lock = threading.Lock()
_ready: set[tuple[str, str]] = set()  # (database file, script) pairs already applied in this process


def _apply(conn: sqlite3.Connection, path: str, script: str) -> None:
    key = (path, script)
    if key in _ready:
        return
    with _lock:
        if key not in _ready:
            conn.executescript(script)
            _ready.add(key)


def database_path() -> str:
    return str(data_dir("ai") / DB_FILE)


@contextmanager
def connect(schema: str | None = None, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """A connection to the governance database with rows as `sqlite3.Row`. The block is one transaction: committed when it ends, rolled back when it raises.
    `schema` is the calling module's own idempotent table script. With `write` the transaction takes the write lock at once (`begin immediate`), so a
    read-then-write sequence cannot interleave with another writer."""
    path = database_path()
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma journal_mode = wal")
        conn.execute("pragma foreign_keys = on")
        conn.execute(f"pragma busy_timeout = {BUSY_TIMEOUT_S * 1000}")
        _apply(conn, path, _SCHEMA)
        if schema:
            _apply(conn, path, schema)
        with conn:
            if write:
                conn.execute("begin immediate")
            yield conn
    finally:
        conn.close()
