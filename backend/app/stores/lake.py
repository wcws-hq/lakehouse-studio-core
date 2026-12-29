# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Registry of Delta tables that live under the lake directory and are exposed in the catalog.

A registered table is a Delta table written with delta-rs under data_dir("lake", "delta") (or an external path),
published in DuckDB as a view over delta_scan(). The registry is what makes the catalog treat that view as a table.
"""
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone

from app.paths import data_dir

_SCHEMA = """
create table if not exists delta_tables (
  catalog text not null, schema text not null, name text not null, path text not null,
  source text not null default '', created_at text not null,
  primary key (catalog, schema, name)
);
"""


_lock = threading.Lock()
_ready: set[str] = set()


def _conn() -> sqlite3.Connection:
    # Every statement the engine runs asks for the registered tables: the schema is applied once per file, not once per connection.
    path = data_dir("lake") / "lake.sqlite"
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    if str(path) not in _ready:
        with _lock:
            c.execute("pragma journal_mode=wal")
            c.executescript(_SCHEMA)
            _ready.add(str(path))
    return c


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def all_tables() -> list[dict]:
    with closing(_conn()) as c:
        return [dict(r) for r in c.execute("select * from delta_tables order by catalog, schema, name")]


def get(catalog: str, schema: str, name: str) -> dict | None:
    with closing(_conn()) as c:
        r = c.execute("select * from delta_tables where catalog = ? and schema = ? and name = ?", (catalog, schema, name)).fetchone()
    return dict(r) if r else None


def find_by_schema(schema: str, name: str) -> list[dict]:
    """Registered tables with this schema and name in any catalog (used when a statement leaves the catalog out)."""
    with closing(_conn()) as c:
        return [dict(r) for r in c.execute("select * from delta_tables where schema = ? and name = ?", (schema, name))]


def add(catalog: str, schema: str, name: str, path: str, source: str = "") -> None:
    with closing(_conn()) as c, c:
        c.execute("insert or replace into delta_tables (catalog, schema, name, path, source, created_at) values (?,?,?,?,?,?)",
                  (catalog, schema, name, path, source, _now()))


def remove(catalog: str, schema: str, name: str) -> None:
    with closing(_conn()) as c, c:
        c.execute("delete from delta_tables where catalog = ? and schema = ? and name = ?", (catalog, schema, name))


def rename(catalog: str, schema: str, name: str, new_name: str) -> None:
    with closing(_conn()) as c, c:
        c.execute("update delta_tables set name = ? where catalog = ? and schema = ? and name = ?", (new_name, catalog, schema, name))


