# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Administrator connections to an instance, for the Managed PostgreSQL modules (not for users' queries: those go through `get_engine`, which applies data policies).

`connect` opens a short-lived autocommit connection as the instance's admin role (the managed cluster's superuser, or the remote worker's role) to any
database of the instance, with an explicit connect timeout and statement timeout. It works for managed instances (direct, 127.0.0.1) and remote ones (through
the SSH tunnel, with the same error translation as the engine). SQL is always parameterized; identifiers go through `psycopg.sql.Identifier`.
"""
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

import psycopg
from psycopg.rows import dict_row

from app.engines import EngineError
from app.lakebase import instances
from app.lakebase.errors import LakebaseError, Unavailable

CONNECT_TIMEOUT_SECONDS = 5
STATEMENT_TIMEOUT_MS = 30_000
MAX_NAME_BYTES = 63  # PostgreSQL's limit for an identifier


def admin_config(inst: instances.Instance) -> dict[str, Any]:
    """The instance's connection settings (host, port, database, user, password) as the engine uses them. Contains the password: never return it."""
    try:
        return dict(inst.engine._settings() if inst.kind == "remote" else inst.engine._cfg())
    except EngineError as e:
        raise Unavailable(str(e)) from e


def existing_name(value: str, what: str) -> str:
    """A database, schema or role name that already exists, taken from a path or query. Any 1 to 63 bytes without control characters passes: it is looked up with
    parameters and quoted through `psycopg.sql.Identifier`, so names made outside this application (mixed case, dashes, spaces) work. New names use the
    stricter pattern of the router that creates them."""
    if not value or len(value.encode()) > MAX_NAME_BYTES or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise LakebaseError(f"{what} is 1 to {MAX_NAME_BYTES} characters long and holds no control characters.", code="invalid_name")
    return value


def require_running(inst: instances.Instance) -> None:
    if inst.kind != "remote" and inst.engine.health()["status"] != "ready":
        raise Unavailable(f"{inst.label} is not running. Start it first.", code="instance_stopped")


@contextmanager
def connect(inst: instances.Instance, database: str | None = None, *, timeout_ms: int = STATEMENT_TIMEOUT_MS, read_only: bool = False) -> Iterator[psycopg.Connection]:
    """An autocommit admin connection (dict rows) to `database` (default: the instance's own). Closed on exit. Failures are LakebaseError."""
    require_running(inst)
    cfg = admin_config(inst)
    if database:
        cfg["database"] = database
    cfg["statement_timeout_ms"] = timeout_ms
    try:
        conn = inst.engine._connect(cfg, timeout=CONNECT_TIMEOUT_SECONDS, read_only=read_only)
    except psycopg.Error as e:
        raise Unavailable(f"Could not connect to {inst.label}: {str(e).strip()}", code="connect_failed") from e
    except EngineError as e:
        raise Unavailable(str(e), code="connect_failed") from e
    conn.row_factory = dict_row
    try:
        yield conn
    except psycopg.Error as e:
        raise LakebaseError(str(e).strip().splitlines()[0] if str(e).strip() else "The database refused the statement.", code="sql_error") from e
    finally:
        conn.close()


def query(inst: instances.Instance, statement: str, params: Sequence[Any] | None = None, database: str | None = None) -> list[dict[str, Any]]:
    """Run one parameterized statement and return its rows as dicts (empty list when it returns none)."""
    with connect(inst, database) as conn:
        cur = conn.execute(statement, params)  # type: ignore[arg-type]
        return cur.fetchall() if cur.description else []


def execute(inst: instances.Instance, statement: str, params: Sequence[Any] | None = None, database: str | None = None) -> None:
    with connect(inst, database) as conn:
        conn.execute(statement, params)  # type: ignore[arg-type]
