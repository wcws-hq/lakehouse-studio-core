# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The database role user SQL runs as on a PostgreSQL cluster this application manages.

The cluster's own role (`lakehouse`, made by initdb) is a superuser: it reads `pg_authid`, runs `COPY ... PROGRAM`, `pg_read_file`, `lo_import`, `ALTER SYSTEM`
and `CREATE EXTENSION`. It exists for platform work (backups, extensions, role management) and is never used for a person's statement. A statement a person
writes runs as `lakehouse_sql` instead: `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`, a member of no role, so it holds no server-file or
program privilege, and PostgreSQL itself refuses `pg_authid` and `pg_shadow` to it. The connection logs in as that role directly (never `SET ROLE` from a
superuser session, which the statement could undo), so `SET ROLE`, `RESET ROLE` and `SET SESSION AUTHORIZATION` reach nothing.

`provision` brings a cluster to that state and is safe to repeat (it runs again whenever the role stops accepting the stored password):

* the role, its password (sent as a SCRAM verifier), its connection limit, no memberships and no session defaults a statement could have written with `ALTER ROLE`;
* CONNECT, TEMPORARY and CREATE on the database, and USAGE, CREATE and table privileges on every schema except the reserved ones of this application. Tables, views
  and schemas the cluster role made earlier (user SQL ran as it before this role existed) pass to the sandbox so people can still change and drop them; objects that
  belong to an extension stay where they are;
* an event trigger that refuses `CREATE EXTENSION`, `ALTER EXTENSION`, `CREATE LANGUAGE`, foreign data wrappers, servers and user mappings, and `CREATE`, `ALTER` and `DROP` of
  publications and subscriptions, to the sandbox (an administrator installs extensions on Managed PostgreSQL > Extensions; a trusted extension would otherwise be open to anyone who may
  create objects. Replication is managed on Managed PostgreSQL > Replication, where the administrator role creates publications and subscriptions: a table-level publication of the
  sandbox would send its tables to any subscriber);
* `pg_terminate_backend` and `pg_cancel_backend` withdrawn from PUBLIC, because every person's statements share this one role and a role may end its own sessions.

A connection of the sandbox gets its limits through the startup options (`session_options`), which win over any `ALTER ROLE ... SET` a statement writes. The options
a statement can reset itself (`SET statement_timeout = 0`) are backed by a client-side deadline (`Deadline`) that cancels the statement until the connection is closed.
"""
import threading
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg import sql

from app.engines.pg_schemas import EXTENSIONS_SCHEMA
from app.engines.scram import scram_verifier

SANDBOX_USER = "lakehouse_sql"
CONNECTION_LIMIT = 40
GUARD_SCHEMA = "lakebase_guard"
GUARD_FUNCTION = "deny_privileged_ddl"
GUARD_TRIGGER = "lakebase_deny_privileged_ddl"
SEARCH_SCHEMA = "lakebase_tokenizer"  # the CJK full-text search functions (app/lakebase/search.py): the sandbox may use them, never change them
RESERVED_SCHEMAS = ("information_schema", "lakebase_api", "lakebase_api_none", GUARD_SCHEMA, SEARCH_SCHEMA, EXTENSIONS_SCHEMA)  # the sandbox gets nothing in these (it may use what is in the last one: its USAGE is open to every role)
BLOCKED_DDL = ("CREATE EXTENSION", "ALTER EXTENSION", "CREATE LANGUAGE", "CREATE FOREIGN DATA WRAPPER", "CREATE SERVER", "CREATE USER MAPPING", "IMPORT FOREIGN SCHEMA",
               "CREATE PUBLICATION", "ALTER PUBLICATION", "DROP PUBLICATION", "CREATE SUBSCRIPTION", "ALTER SUBSCRIPTION", "DROP SUBSCRIPTION")
SIGNAL_FUNCTIONS = ("pg_terminate_backend(integer)", "pg_terminate_backend(integer,bigint)", "pg_cancel_backend(integer)")
DEFAULT_STATEMENT_TIMEOUT_MS = 600_000
LOCK_TIMEOUT_MS = 30_000
IDLE_IN_TRANSACTION_TIMEOUT_MS = 60_000
IDLE_SESSION_TIMEOUT_MS = 600_000
DEADLINE_GRACE_SECONDS = 5.0
PROVISION_LOCK_TIMEOUT = "15s"
_OWNED_RELKINDS = ("r", "p", "v", "m", "f", "S")


def session_options(statement_timeout_ms: int | None, read_only: bool) -> str:
    """Startup options of one sandbox connection: the pinned search path, the statement, lock and idle limits, and read-only when the caller must not write."""
    timeout = DEFAULT_STATEMENT_TIMEOUT_MS if statement_timeout_ms is None else statement_timeout_ms
    opts = [f"-c search_path=public,{EXTENSIONS_SCHEMA}", f"-c lock_timeout={LOCK_TIMEOUT_MS}", f"-c idle_in_transaction_session_timeout={IDLE_IN_TRANSACTION_TIMEOUT_MS}",
            f"-c idle_session_timeout={IDLE_SESSION_TIMEOUT_MS}"]
    if timeout:
        opts.append(f"-c statement_timeout={int(timeout)}")
    if read_only:
        opts.append("-c default_transaction_read_only=on")
    return " ".join(opts)


class Deadline:
    """Cancels the running statement of `conn` once `seconds` have passed and keeps cancelling every second until the connection is closed, so a statement that
    switched its own `statement_timeout` off (or a later statement of the same call) cannot run on. `fired` tells the caller why the statement stopped."""

    def __init__(self, conn: psycopg.Connection, seconds: float):
        self.fired = False
        self._stop = threading.Event()
        self._conn = conn
        self._seconds = seconds
        self._thread = threading.Thread(target=self._run, name="pg-sandbox-deadline", daemon=True)

    def _run(self) -> None:
        if self._stop.wait(self._seconds):
            return
        self.fired = True
        while not self._stop.is_set():
            try:
                self._conn.cancel()
            except psycopg.Error:
                pass
            if self._stop.wait(1.0):
                return

    def __enter__(self) -> "Deadline":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2)


@contextmanager
def deadline(conn: psycopg.Connection, statement_timeout_ms: int | None) -> Iterator[Deadline | None]:
    """A `Deadline` for the statement time limit plus a grace period (the server's own `statement_timeout` answers first when the statement left it alone);
    nothing when the limit is 0 (disabled by the administrator)."""
    timeout = DEFAULT_STATEMENT_TIMEOUT_MS if statement_timeout_ms is None else statement_timeout_ms
    if not timeout:
        yield None
        return
    with Deadline(conn, timeout / 1000 + DEADLINE_GRACE_SECONDS) as d:
        yield d


def is_auth_failure(e: BaseException) -> bool:
    """The server refused the login: the password is wrong or the role is gone (what a restore in place, or a statement of the role changing its own password, causes)."""
    state = getattr(e, "sqlstate", None)  # a failure while connecting carries no SQLSTATE in psycopg: its text is what says so
    return state in ("28P01", "28000") or getattr(e, "stage", None) == "pg_auth" or "authentication failed" in str(e)


def provision(conn: psycopg.Connection, *, admin_user: str, user: str, password: str, database: str) -> dict[str, int]:
    """Create or repair the sandbox role in the cluster behind `conn` (an autocommit connection of the cluster's administrator role to `database`) and its
    privileges in that database. Idempotent. Returns how many schemas were prepared and how many objects passed from the administrator role to the sandbox."""
    verifier = scram_verifier(password)
    u = sql.Identifier(user)
    conn.execute("set log_min_error_statement = 'panic'")  # the statements below carry the verifier: a failure must not write them to the server log
    exists = conn.execute("select 1 from pg_roles where rolname = %s", (user,)).fetchone() is not None
    conn.execute(sql.SQL(("ALTER" if exists else "CREATE") + " ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT "  # noqa: S608
                         "CONNECTION LIMIT {} PASSWORD {} VALID UNTIL 'infinity'").format(u, sql.Literal(CONNECTION_LIMIT), sql.Literal(verifier)))
    conn.execute(sql.SQL("ALTER ROLE {} RESET ALL").format(u))
    for (granted,) in conn.execute("select r.rolname from pg_auth_members m join pg_roles r on r.oid = m.roleid join pg_roles u on u.oid = m.member where u.rolname = %s",
                                   (user,)).fetchall():
        conn.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(granted), u))
    conn.execute(sql.SQL("GRANT CONNECT, TEMPORARY, CREATE ON DATABASE {} TO {}").format(sql.Identifier(database), u))
    moved = 0
    with conn.transaction():
        conn.execute(sql.SQL("set local lock_timeout = {}").format(sql.Literal(PROVISION_LOCK_TIMEOUT)))
        _withdraw_signals(conn)
        _install_guard(conn, user)
        schemas = _prepare_schemas(conn, u)
        moved = _hand_over_objects(conn, admin_user, u)
    return {"schemas": schemas, "handed_over": moved}


def _withdraw_signals(conn: psycopg.Connection) -> None:
    for signature in SIGNAL_FUNCTIONS:
        if conn.execute("select to_regprocedure(%s) is not null", (f"pg_catalog.{signature}",)).fetchone()[0]:  # type: ignore[index]
            conn.execute(sql.SQL("REVOKE EXECUTE ON FUNCTION pg_catalog.{} FROM PUBLIC").format(sql.SQL(signature)))
            conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_catalog.{} TO pg_signal_backend").format(sql.SQL(signature)))


def _install_guard(conn: psycopg.Connection, user: str) -> None:
    schema, fn = sql.Identifier(GUARD_SCHEMA), sql.Identifier(GUARD_FUNCTION)
    conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
    body = ("begin if current_user = " + sql.Literal(user).as_string(conn) + " then raise exception 'permission denied to run % as this role', tg_tag "
            "using errcode = '42501', hint = 'An administrator manages extensions on Managed PostgreSQL > Extensions and replication on Managed PostgreSQL > Replication.'; end if; end")
    conn.execute(sql.SQL("CREATE OR REPLACE FUNCTION {}.{}() RETURNS event_trigger LANGUAGE plpgsql AS {}").format(schema, fn, sql.Literal(body)))
    tags = conn.execute("select evttags from pg_event_trigger where evtname = %s", (GUARD_TRIGGER,)).fetchone()
    if tags is not None and sorted(tags[0]) != sorted(BLOCKED_DDL):  # a trigger made before a tag was added: its tags cannot be altered, so it is made again
        conn.execute(sql.SQL("DROP EVENT TRIGGER {}").format(sql.Identifier(GUARD_TRIGGER)))
        tags = None
    if tags is None:
        listed = sql.SQL(", ").join(sql.Literal(t) for t in BLOCKED_DDL)
        conn.execute(sql.SQL("CREATE EVENT TRIGGER {} ON ddl_command_start WHEN TAG IN ({}) EXECUTE FUNCTION {}.{}()").format(sql.Identifier(GUARD_TRIGGER), listed, schema, fn))


def _prepare_schemas(conn: psycopg.Connection, u: sql.Identifier) -> int:
    rows = conn.execute("select nspname from pg_namespace where nspname !~ '^pg_' and nspname <> all(%s) order by 1", (list(RESERVED_SCHEMAS),)).fetchall()
    for (name,) in rows:
        s = sql.Identifier(name)
        conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(s, u))
        conn.execute(sql.SQL("GRANT ALL ON ALL TABLES IN SCHEMA {} TO {}").format(s, u))
        conn.execute(sql.SQL("GRANT ALL ON ALL SEQUENCES IN SCHEMA {} TO {}").format(s, u))
    return len(rows)


def _hand_over_objects(conn: psycopg.Connection, admin_user: str, u: sql.Identifier) -> int:
    """Schemas, tables, views and stand-alone sequences the administrator role owns (outside the reserved schemas, `public` and every extension) go to the sandbox."""
    moved = 0
    reserved = list(RESERVED_SCHEMAS)
    for (name,) in conn.execute(
            "select n.nspname from pg_namespace n where n.nspowner = (select oid from pg_roles where rolname = %s) and n.nspname !~ '^pg_' and n.nspname <> 'public' "
            "and n.nspname <> all(%s) and not exists (select 1 from pg_depend d where d.classid = 'pg_namespace'::regclass and d.objid = n.oid and d.deptype = 'e')",
            (admin_user, reserved)).fetchall():
        conn.execute(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(sql.Identifier(name), u))
        moved += 1
    for schema, rel in conn.execute(
            "select n.nspname, c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where c.relowner = (select oid from pg_roles where rolname = %s) and c.relkind = any(%s) and n.nspname !~ '^pg_' and n.nspname <> all(%s) "
            "and not exists (select 1 from pg_depend d where d.classid = 'pg_class'::regclass and d.objid = c.oid and d.deptype = 'e') "
            "and (c.relkind <> 'S' or not exists (select 1 from pg_depend d where d.classid = 'pg_class'::regclass and d.objid = c.oid and d.deptype in ('a', 'i'))) "
            "order by 1, 2", (admin_user, list(_OWNED_RELKINDS), reserved)).fetchall():
        conn.execute(sql.SQL("ALTER TABLE {}.{} OWNER TO {}").format(sql.Identifier(schema), sql.Identifier(rel), u))
        moved += 1
    return moved
