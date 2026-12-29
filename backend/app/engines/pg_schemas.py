# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where things live in a PostgreSQL database this application manages: nothing of the platform's goes in `public`, and `public` is not open to everyone.

PostgreSQL gives every role USAGE on the `public` schema of every database by default (and, before version 15, CREATE too), so whatever is placed there is
visible to every login of the cluster, including a monitoring or reporting tool that connects with an unrelated role. The common rule (the CIS PostgreSQL
benchmark states it) is to keep nothing of the platform in `public` and to withdraw the default access. This module is that rule, in two parts:

* `EXTENSIONS_SCHEMA`: extensions are installed into their own schema, not into `public`. Its USAGE is open to every role, because an extension's types and
  functions (the `vector` type, PostGIS functions) must be usable by the roles that hold tables, and it holds no data a person owns. CREATE is held only by
  the administrator role. It is a reserved schema (`pg_sandbox.RESERVED_SCHEMAS`): never dropped, never served by the Data API, never given to a credential.
* `lock_down_public`: `REVOKE ALL ON SCHEMA public FROM PUBLIC`. The owner of the database keeps its access. Every login the platform issues is granted USAGE on the
  schemas it is meant to reach by name (credentials, the Data API roles, the SQL role), so none of them relied on the default. It is applied to `template1` (so a
  database made by any means, even a bare `CREATE DATABASE`, starts closed), to `postgres`, to the default database at every start, and to each database made
  through the API. It only touches `public`; a person's own schemas keep whatever they were given.
"""
from typing import Any

import psycopg
from psycopg import sql

EXTENSIONS_SCHEMA = "extensions"
SEARCH_PATH_WITH_EXTENSIONS = ("$user", "public", EXTENSIONS_SCHEMA)  # what a database gets when it has no search_path of its own once an extension lives in `extensions`


def _first(row: Any) -> Any:
    """The first column of a row, whether the connection returns tuples or dicts."""
    if row is None:
        return None
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def public_is_open(conn: psycopg.Connection) -> bool:
    """True when PUBLIC (every role) can use or create in the `public` schema of the connected database."""
    row = conn.execute(
        "select exists (select 1 from pg_namespace n, aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a "
        "where n.nspname = 'public' and a.grantee = 0 and a.privilege_type in ('USAGE', 'CREATE'))").fetchone()
    return bool(_first(row))


def lock_down_public(conn: psycopg.Connection) -> bool:
    """Withdraw PUBLIC's access to the `public` schema of the connected database. Safe to repeat; answers whether it changed anything. A database without a `public`
    schema (someone dropped it) is left alone."""
    if not conn.execute("select 1 from pg_namespace where nspname = 'public'").fetchone():
        return False
    if not public_is_open(conn):
        return False
    conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    return True


def ensure_extensions_schema(conn: psycopg.Connection, database: str) -> list[str]:
    """Create the extensions schema in the connected database if it is missing, open its USAGE to every role and make sure sessions can find what is in it.
    Returns notes for the person installing: empty when everything is in place. The database's `search_path` is set to `"$user", public, extensions` only when it has
    none of its own; a custom one is never rewritten (it would be a guess), so the note says to add the schema."""
    conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(EXTENSIONS_SCHEMA)))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO PUBLIC").format(sql.Identifier(EXTENSIONS_SCHEMA)))
    conn.execute(sql.SQL("REVOKE CREATE ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(EXTENSIONS_SCHEMA)))
    current = _first(conn.execute(
        "select s from pg_db_role_setting r join pg_database d on d.oid = r.setdatabase, unnest(r.setconfig) s "
        "where d.datname = %s and r.setrole = 0 and s like 'search_path=%%'", (database,)).fetchone())
    if current is None:
        path = sql.SQL(", ").join(sql.Identifier(n) for n in SEARCH_PATH_WITH_EXTENSIONS)
        conn.execute(sql.SQL("ALTER DATABASE {} SET search_path TO {}").format(sql.Identifier(database), path))
        return []
    if EXTENSIONS_SCHEMA not in current:
        return [f"This database has its own search_path ({current.split('=', 1)[1]}). Add {EXTENSIONS_SCHEMA} to it so the extension's types and functions are found without a prefix."]
    return []
