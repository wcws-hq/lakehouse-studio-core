# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Marketplace store: Delta Sharing providers and installed datasets.

Metadata lives in SQLite (backend/data/marketplace.sqlite). Each remote provider's Delta Sharing profile
(which contains the bearer token) is a separate file under backend/data/marketplace/profiles/<id>.json
with mode 600. The token is never part of any row returned from this module. Every provider records who added it
(`added_by`) and every installed table who installed it (`installed_by`); rows made before that was recorded hold NULL,
which no account matches, so only administrators change them.
"""
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.paths import data_dir, data_file

DB_PATH = data_file("marketplace.sqlite")
PROFILE_DIR = data_dir("marketplace", "profiles")
EXAMPLE_ENDPOINT = "local://delta-sharing/example"  # reserved for the built-in provider, never accepted from a profile

_SCHEMA = """
create table if not exists providers (
    id text primary key,
    name text not null,
    endpoint text not null,
    auth_type text not null,
    expiration_time text,
    created_at text not null,
    added_by text
);
create table if not exists installed (
    id text primary key,
    kind text not null,
    provider_id text,
    provider_name text,
    source text not null,
    share text,
    schema_name text,
    table_name text,
    local_schema text not null,
    local_table text not null,
    row_limit integer,
    rows integer not null,
    installed_at text not null,
    refreshed_at text not null,
    installed_by text,
    unique (local_schema, local_table)
);
"""
_ADDED_COLUMNS = (("providers", "added_by"), ("installed", "installed_by"))  # databases made before creators were recorded

_init_lock = threading.Lock()
_initialized = False


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _initialized:
            with _init_lock:
                conn.executescript(_SCHEMA)
                for table, column in _ADDED_COLUMNS:
                    if column not in {r["name"] for r in conn.execute(f"pragma table_info({table})")}:
                        conn.execute(f"alter table {table} add column {column} text")
                _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ---------- providers ----------

def profile_path(provider_id: str) -> Path:
    return PROFILE_DIR / f"{provider_id}.json"


def new_provider_id() -> str:
    return uuid.uuid4().hex[:12]


def write_profile(provider_id: str, profile: dict[str, Any]) -> Path:
    """Write the profile file readable by the owner only, without a window where it is world-readable."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = profile_path(provider_id)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(profile, f, indent=2)
    os.chmod(path, 0o600)
    return path


def add_provider(provider_id: str, name: str, endpoint: str, auth_type: str, expiration_time: str | None, added_by: str | None) -> dict[str, Any]:
    created = _now()
    with _connect() as c:
        c.execute("insert into providers (id, name, endpoint, auth_type, expiration_time, created_at, added_by) values (?,?,?,?,?,?,?)",
                  (provider_id, name, endpoint, auth_type, expiration_time, created, added_by))
    return get_provider(provider_id)  # type: ignore[return-value]


def connect_example(added_by: str) -> tuple[str, bool]:
    """One local example per person, even when two setup actions run at once."""
    with _connect() as c:
        c.execute("begin immediate")
        row = c.execute("select id from providers where endpoint = ? and added_by = ?", (EXAMPLE_ENDPOINT, added_by)).fetchone()
        if row:
            return row["id"], False
        provider_id = new_provider_id()
        c.execute("insert into providers (id, name, endpoint, auth_type, created_at, added_by) values (?,?,?,?,?,?)",
                  (provider_id, "Local Delta Sharing example", EXAMPLE_ENDPOINT, "none", _now(), added_by))
        return provider_id, True


def get_provider(provider_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from providers where id = ?", (provider_id,)).fetchone()
    return dict(r) if r else None


def list_providers() -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from providers order by created_at desc, id desc").fetchall()]


def remove_provider(provider_id: str) -> None:
    with _connect() as c:
        c.execute("delete from providers where id = ?", (provider_id,))
    profile_path(provider_id).unlink(missing_ok=True)


# ---------- installed tables ----------

def record_install(*, kind: str, provider_id: str | None, provider_name: str | None, source: str, share: str | None,
                   schema_name: str | None, table_name: str | None, local_schema: str, local_table: str,
                   row_limit: int | None, rows: int, installed_by: str | None, new_table: bool) -> dict[str, Any]:
    """Insert or update the record for a local table (DuckDB names are case-insensitive, so the lookup is too). Re-installing over the same name keeps one row.
    `installed_by` is kept when the table was refreshed and replaced by `new_table`: the install made a table that did not exist, so its installer is the new one."""
    now = _now()
    with _connect() as c:
        existing = c.execute("select id from installed where lower(local_schema) = lower(?) and lower(local_table) = lower(?)",
                             (local_schema, local_table)).fetchone()
        if existing:
            c.execute(
                "update installed set kind=?, provider_id=?, provider_name=?, source=?, share=?, schema_name=?, table_name=?, "
                "row_limit=?, rows=?, refreshed_at=?, installed_by=case when ? then ? else installed_by end where id=?",
                (kind, provider_id, provider_name, source, share, schema_name, table_name, row_limit, rows, now, int(new_table), installed_by, existing["id"]))
            install_id = existing["id"]
        else:
            install_id = str(uuid.uuid4())
            c.execute(
                "insert into installed (id, kind, provider_id, provider_name, source, share, schema_name, table_name, "
                "local_schema, local_table, row_limit, rows, installed_at, refreshed_at, installed_by) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (install_id, kind, provider_id, provider_name, source, share, schema_name, table_name,
                 local_schema, local_table, row_limit, rows, now, now, installed_by))
    return get_install(install_id)  # type: ignore[return-value]


def get_install(install_id: str) -> dict[str, Any] | None:
    with _connect() as c:
        r = c.execute("select * from installed where id = ?", (install_id,)).fetchone()
    return dict(r) if r else None


def list_installed() -> list[dict[str, Any]]:
    with _connect() as c:
        return [dict(r) for r in c.execute("select * from installed order by refreshed_at desc, id desc").fetchall()]


def forget_install(install_id: str) -> None:
    with _connect() as c:
        c.execute("delete from installed where id = ?", (install_id,))
