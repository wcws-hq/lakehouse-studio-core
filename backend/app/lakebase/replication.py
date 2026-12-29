# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Logical replication out of a managed instance: publications, replication slots and the login a subscriber uses (the other direction, a subscription on the
instance that copies from an external PostgreSQL, is `subscriptions.py`).

Server settings. Publishing needs `wal_level = logical`, which only a restart applies. `apply_settings` writes the choice (see `walconf.py`) and reloads; `status` then
says `restart_required` from `pg_settings.pending_restart`; `restart` is a separate, confirmed step. Nothing here restarts the server by itself, and a restart that
fails puts the settings of the running server back. Publishing cannot be turned off while a logical slot exists: a server with `wal_level` below `logical` refuses to
start with one.

Reach. PostgreSQL listens on 127.0.0.1 only and its port is never opened (docs/managed-postgresql.md). A subscriber therefore has to run on this machine or reach the port through
a tunnel the operator sets up; the connection endpoint (PgBouncer) does not carry replication connections. `status` says so, and no pg_hba rule is added: initdb's
`host replication all 127.0.0.1/32 scram-sha-256` line is what a loopback subscriber uses.

The login. `lakebase_replication` is `LOGIN REPLICATION` and a member of `pg_read_all_data` (a subscriber copies every table it subscribes to), with a generated password
that is shown once and never stored. A publication sends every column and row, so the row filters and column masks of the SQL editor do not apply to it. A clone restored from
a backup keeps no working copy of the login (`lock_role`).

Publications are created by the administrator role, never by the SQL role: `engines/pg_sandbox.py` refuses `CREATE/ALTER/DROP PUBLICATION` to it.
"""
import re
import secrets
from typing import Any, Sequence

import psycopg
from psycopg import sql

from app.engines import EngineError, pg_sandbox
from app.engines.scram import scram_verifier
from app.lakebase import backrest, instances, walconf
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound, Unavailable
from app.lakebase.extensions import database_name

ROLE = "lakebase_replication"
ROLE_CONNECTION_LIMIT = 5
LIST_LIMIT = 200
TABLE_LIMIT = 500
SAMPLE_TABLES = 10
NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
PUBLISH_OPERATIONS = ("insert", "update", "delete", "truncate")
SCHEMA_PUBLICATIONS_MIN_VERSION = 150000  # CREATE PUBLICATION ... FOR TABLES IN SCHEMA
PG_READ_ALL_DATA_MIN_VERSION = 140000
SYSTEM_SCHEMAS = ("information_schema", *pg_sandbox.RESERVED_SCHEMAS)


# ------------------------------------------------------------------------------------------------------------------------------- server settings

def _archiving(inst: instances.Instance) -> bool:
    return backrest.stanza_ready(inst)


def _settings_rows(conn: psycopg.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute("select name, setting, pending_restart from pg_settings where name = any(%s)", ([*walconf.RESTART_SETTINGS, "max_slot_wal_keep_size"],)).fetchall()
    return {r["name"]: {"value": r["setting"], "pending_restart": r["pending_restart"]} for r in rows}


def reach(inst: instances.Instance) -> dict[str, Any]:
    """Who can connect to this instance as a replication subscriber, said plainly."""
    cfg = lbsql.admin_config(inst)
    detail = ("PostgreSQL listens on 127.0.0.1 only and its port is never opened to the network. A subscriber on this machine connects to "
              f"{cfg['host']}:{inst.ports.postgres}. A subscriber on another machine needs a tunnel you set up yourself (for example an SSH port forward to that port). "
              "The connection endpoint (PgBouncer) does not carry replication connections.")
    return {"scope": "this_machine", "external_subscribers": False, "host": cfg["host"], "port": inst.ports.postgres, "detail": detail}


def status(inst: instances.Instance, database: str | None = None) -> dict[str, Any]:
    """The server settings, whether a restart is waiting, who can reach the server as a subscriber, and the login. `available: false` with the reason while the server is stopped."""
    instances.require_managed(inst, "Logical replication")
    values = walconf.load(inst)
    base = {"available": True, "detail": "", "settings": values, "bounds": {k: {"min": lo, "max": hi} for k, (lo, hi) in walconf.BOUNDS.items()}, "reach": reach(inst)}
    try:
        db = database_name(inst, database)
        with lbsql.connect(inst, db) as conn:
            running = _settings_rows(conn)
            role = conn.execute("select rolreplication from pg_roles where rolname = %s", (ROLE,)).fetchone()
            logical_slots = conn.execute("select count(*) as n from pg_replication_slots where slot_type = 'logical'").fetchone()["n"]  # type: ignore[index]
            version = conn.info.server_version
    except Unavailable as e:
        return {**base, "available": False, "detail": e.message, "restart_required": False, "wal_level": None}
    pending = [n for n in walconf.RESTART_SETTINGS if running[n]["pending_restart"]]
    level = running["wal_level"]["value"]
    return {**base, "database": db, "wal_level": level, "ready_to_publish": level == "logical", "restart_required": bool(pending), "pending": pending,
            "running": {n: running[n]["value"] for n in (*walconf.RESTART_SETTINGS, "max_slot_wal_keep_size")},
            "logical_slots": logical_slots, "server_version": version,
            "schema_publications": version >= SCHEMA_PUBLICATIONS_MIN_VERSION,
            "role": {"name": ROLE, "exists": role is not None, "replication": bool(role and role["rolreplication"])}}


def apply_settings(inst: instances.Instance, patch: dict[str, Any]) -> dict[str, Any]:
    """Store the choice, write the `wal` block and reload. The server applies `wal_level` and the slot and sender counts after a restart (`restart_required` says so). Same values, no change."""
    instances.require_managed(inst, "Logical replication")
    before = walconf.load(inst)
    after = walconf.validated(before, patch)
    if before["publishing"] and not after["publishing"]:
        lbsql.require_running(inst)
        if _logical_slots(inst):
            raise Conflict("Publishing cannot be turned off while logical replication slots exist: a server without wal_level logical does not start with one. Drop the slots first.",
                           code="slots_exist")
    walconf.save(inst, after)
    changed = walconf.sync(inst, archiving=_archiving(inst))
    if changed and inst.engine.health()["status"] == "ready":
        try:
            inst.engine.reload()
        except EngineError as e:
            raise LakebaseError(str(e), status=503, code="engine_error") from e
    return {"changed": after != before or changed}


def _logical_slots(inst: instances.Instance) -> list[str]:
    return [r["slot_name"] for r in lbsql.query(inst, "select slot_name from pg_replication_slots where slot_type = 'logical' order by 1")]


def restart(inst: instances.Instance) -> dict[str, Any]:
    """Restart the server so the pending replication settings apply. Refused when nothing is waiting. A server that does not start with them gets the settings of the
    running one back and is started again."""
    instances.require_managed(inst, "Logical replication")
    with lbsql.connect(inst, "postgres") as conn:
        running = _settings_rows(conn)
    if not any(running[n]["pending_restart"] for n in walconf.RESTART_SETTINGS):
        raise Conflict("No replication setting is waiting for a restart.", code="no_restart_needed")
    try:
        inst.engine.restart()
    except EngineError as first:
        previous = walconf.load(inst) | {"publishing": running["wal_level"]["value"] == "logical"}
        for key in ("max_wal_senders", "max_replication_slots"):
            low, high = walconf.BOUNDS[key]
            previous[key] = min(high, max(low, int(running[key]["value"])))
        walconf.save(inst, previous)
        walconf.sync(inst, archiving=_archiving(inst))
        try:
            inst.engine.restart()
            outcome = "The previous settings were put back and the server is running again."
        except EngineError as second:
            outcome = f"The previous settings were put back, but the server still did not start: {second}"
        raise LakebaseError(f"The server did not start with the new replication settings: {first}. {outcome}", status=503, code="restart_failed") from first
    return {"restarted": True}


# ------------------------------------------------------------------------------------------------------------------------------- publications

def _new_name(value: str, what: str) -> str:
    if not NAME.match(value):
        raise LakebaseError(f"{what} starts with a lower-case letter or underscore and uses only lower-case letters, digits and underscores (63 characters at most).", code="invalid_name")
    return value


def _schemas_sql(conn: psycopg.Connection) -> str:
    """The SQL expression for the schemas a publication covers (the catalog of schema publications exists from PostgreSQL 15)."""
    if conn.info.server_version >= SCHEMA_PUBLICATIONS_MIN_VERSION:
        return "(select coalesce(array_agg(n.nspname order by n.nspname), '{}') from pg_publication_namespace pn join pg_namespace n on n.oid = pn.pnnspid where pn.pnpubid = p.oid)"
    return "'{}'::name[]"


def list_publications(inst: instances.Instance, database: str | None) -> dict[str, Any]:
    """The publications of one database with their operations, owner, schemas and a sample of their tables (at most LIST_LIMIT publications)."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    with lbsql.connect(inst, db) as conn:
        schemas = _schemas_sql(conn)
        rows = conn.execute(
            "select p.pubname as name, pg_get_userbyid(p.pubowner) as owner, p.puballtables as all_tables, p.pubinsert as insert, p.pubupdate as update, p.pubdelete as delete, "
            "p.pubtruncate as truncate, p.pubviaroot as via_root, " + schemas + " as schemas, "
            "(select count(*) from pg_publication_tables t where t.pubname = p.pubname) as table_count, "
            "(select coalesce(array_agg(x order by x), '{}') from (select t.schemaname || '.' || t.tablename as x from pg_publication_tables t where t.pubname = p.pubname order by 1 limit %s) s) as sample "  # noqa: S608
            "from pg_publication p order by 1 limit %s", (SAMPLE_TABLES, LIST_LIMIT + 1)).fetchall()
    return {"database": db, "items": rows[:LIST_LIMIT], "truncated": len(rows) > LIST_LIMIT}


def tables(inst: instances.Instance, database: str | None) -> dict[str, Any]:
    """The tables a publication can contain (ordinary and partitioned tables outside the platform's own schemas), with whether they have a primary key and which publications hold them."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    rows = lbsql.query(
        inst, "select n.nspname as schema, c.relname as name, c.relkind = 'p' as partitioned, c.relreplident as replica_identity, "
              "exists (select 1 from pg_index i where i.indrelid = c.oid and i.indisprimary) as primary_key, "
              "(select coalesce(array_agg(t.pubname order by t.pubname), '{}') from pg_publication_tables t where t.schemaname = n.nspname and t.tablename = c.relname) as publications "
              "from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.relkind in ('r', 'p') and n.nspname !~ '^pg_' and n.nspname <> all(%s) "
              "order by 1, 2 limit %s", [list(SYSTEM_SCHEMAS), TABLE_LIMIT + 1], database=db)
    return {"database": db, "tables": rows[:TABLE_LIMIT], "truncated": len(rows) > TABLE_LIMIT}


def _check_tables(conn: psycopg.Connection, refs: list[dict[str, str]]) -> None:
    if not 1 <= len(refs) <= TABLE_LIMIT:
        raise LakebaseError(f"Choose between 1 and {TABLE_LIMIT} tables.", code="tables_required")
    rows = conn.execute("select t.s as schema, t.n as name, c.relkind from unnest(%s::text[], %s::text[]) as t(s, n) "
                        "left join pg_namespace ns on ns.nspname = t.s left join pg_class c on c.relnamespace = ns.oid and c.relname = t.n",
                        ([r["schema"] for r in refs], [r["name"] for r in refs])).fetchall()
    for r in rows:
        label = f"{r['schema']}.{r['name']}"
        if r["schema"] in SYSTEM_SCHEMAS or r["schema"].startswith("pg_"):
            raise LakebaseError(f"{label} is a platform table and cannot be published.", code="table_not_allowed")
        if r["relkind"] is None:
            raise NotFound(f"There is no table {label} in this database.", code="table_not_found")
        if r["relkind"] not in ("r", "p"):
            raise LakebaseError(f"{label} is not a table. Only tables can be published.", code="table_not_allowed")


def _check_schemas(conn: psycopg.Connection, schemas: list[str]) -> None:
    if conn.info.server_version < SCHEMA_PUBLICATIONS_MIN_VERSION:
        raise LakebaseError("Publishing every table of a schema needs PostgreSQL 15 or newer. Choose tables, or all tables.", code="version_unsupported")
    if not 1 <= len(schemas) <= LIST_LIMIT:
        raise LakebaseError("Choose at least one schema.", code="schemas_required")
    found = {r["nspname"] for r in conn.execute("select nspname from pg_namespace where nspname = any(%s)", (schemas,)).fetchall()}
    for s in schemas:
        if s in SYSTEM_SCHEMAS or s.startswith("pg_"):
            raise LakebaseError(f"The {s} schema is a platform schema and cannot be published.", code="schema_not_allowed")
        if s not in found:
            raise NotFound(f"There is no schema {s} in this database.", code="schema_not_found")


def create_publication(inst: instances.Instance, database: str | None, name: str, mode: str, table_refs: list[dict[str, str]], schemas: list[str],
                       publish: Sequence[str], via_root: bool) -> dict[str, Any]:
    """Create a publication as the administrator role: for chosen tables, every table of chosen schemas, or all tables. A name that exists answers `created: false`.
    `warnings` lists tables whose updates or deletes cannot be published (no primary key and no replica identity)."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    pub = _new_name(name, "A publication name")
    ops = [o for o in PUBLISH_OPERATIONS if o in publish]
    if not ops:
        raise LakebaseError("Choose at least one of insert, update, delete and truncate.", code="invalid_operations")
    with lbsql.connect(inst, db) as conn:
        if conn.execute("select 1 from pg_publication where pubname = %s", (pub,)).fetchone():
            return {"name": pub, "created": False, "warnings": []}
        if mode == "tables":
            _check_tables(conn, table_refs)
            scope = sql.SQL("FOR TABLE ") + sql.SQL(", ").join(sql.SQL("{}.{}").format(sql.Identifier(r["schema"]), sql.Identifier(r["name"])) for r in table_refs)
        elif mode == "schemas":
            _check_schemas(conn, schemas)
            scope = sql.SQL("FOR TABLES IN SCHEMA ") + sql.SQL(", ").join(sql.Identifier(s) for s in schemas)
        elif mode == "all_tables":
            scope = sql.Composed([sql.SQL("FOR ALL TABLES")])
        else:
            raise LakebaseError("The mode is tables, schemas or all_tables.", code="invalid_mode")
        conn.execute(sql.SQL("CREATE PUBLICATION {} {} WITH (publish = {}, publish_via_partition_root = {})").format(
            sql.Identifier(pub), scope, sql.Literal(", ".join(ops)), sql.SQL("true" if via_root else "false")))
        warnings: list[str] = []
        if "update" in ops or "delete" in ops:
            bare = [f"{r['schemaname']}.{r['tablename']}" for r in conn.execute(
                "select t.schemaname, t.tablename from pg_publication_tables t join pg_namespace n on n.nspname = t.schemaname join pg_class c on c.relnamespace = n.oid and c.relname = t.tablename "
                "where t.pubname = %s and c.relreplident = 'd' and not exists (select 1 from pg_index i where i.indrelid = c.oid and i.indisprimary) order by 1, 2", (pub,)).fetchall()]
            if bare:
                shown = ", ".join(bare[:5]) + (f" and {len(bare) - 5} more" if len(bare) > 5 else "")
                warnings.append(f"{shown} {'has' if len(bare) == 1 else 'have'} no primary key. Updates and deletes on {'it' if len(bare) == 1 else 'them'} fail until you add one "
                                "or set a replica identity (ALTER TABLE ... REPLICA IDENTITY FULL).")
    return {"name": pub, "created": True, "warnings": warnings}


def drop_publication(inst: instances.Instance, database: str | None, name: str) -> dict[str, Any]:
    """Drop a publication. A subscriber that still uses it reports an error until it is refreshed or dropped. `dropped: false` when it is already gone."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    lbsql.existing_name(name, "A publication name")
    with lbsql.connect(inst, db) as conn:
        if not conn.execute("select 1 from pg_publication where pubname = %s", (name,)).fetchone():
            return {"name": name, "dropped": False}
        conn.execute(sql.SQL("DROP PUBLICATION {}").format(sql.Identifier(name)))
    return {"name": name, "dropped": True}


# ------------------------------------------------------------------------------------------------------------------------------- slots

def list_slots(inst: instances.Instance) -> dict[str, Any]:
    """Every replication slot of the server with how far its reader is behind and how much WAL it holds back (at most LIST_LIMIT)."""
    instances.require_managed(inst, "Logical replication")
    rows = lbsql.query(
        inst, "select slot_name as name, plugin, slot_type as type, database, active, active_pid, temporary, wal_status, "
              "restart_lsn::text as restart_lsn, confirmed_flush_lsn::text as confirmed_flush_lsn, "
              "case when pg_is_in_recovery() then null else pg_wal_lsn_diff(pg_current_wal_lsn(), coalesce(confirmed_flush_lsn, restart_lsn))::bigint end as lag_bytes, "
              "safe_wal_size from pg_replication_slots order by 1 limit %s", [LIST_LIMIT + 1], database="postgres")
    return {"items": rows[:LIST_LIMIT], "truncated": len(rows) > LIST_LIMIT}


def drop_slot(inst: instances.Instance, name: str) -> dict[str, Any]:
    """Drop an inactive slot (it holds WAL back until it is dropped). An active one is refused: its reader has to stop first. `dropped: false` when it is already gone."""
    instances.require_managed(inst, "Logical replication")
    lbsql.existing_name(name, "A slot name")
    with lbsql.connect(inst, "postgres") as conn:
        row = conn.execute("select active from pg_replication_slots where slot_name = %s", (name,)).fetchone()
        if row is None:
            return {"name": name, "dropped": False}
        if row["active"]:
            raise Conflict(f"The slot {name} is in use by a subscriber. Stop or drop that subscription first.", code="slot_active")
        conn.execute("select pg_drop_replication_slot(%s)", (name,))
    return {"name": name, "dropped": True}


# ------------------------------------------------------------------------------------------------------------------------------- the subscriber login

def issue_role(inst: instances.Instance) -> dict[str, Any]:
    """Create the replication login or give it a new password; the password is in the answer once and stored nowhere. Open sessions of the login end."""
    instances.require_managed(inst, "Logical replication")
    password = secrets.token_urlsafe(24)
    verifier = scram_verifier(password)
    u = sql.Identifier(ROLE)
    with lbsql.connect(inst, "postgres") as conn:
        conn.execute("set log_min_error_statement = 'panic'")  # the statements below carry the verifier: a failure must not write them to the server log
        exists = conn.execute("select 1 from pg_roles where rolname = %s", (ROLE,)).fetchone() is not None
        conn.execute(sql.SQL(("ALTER" if exists else "CREATE") + " ROLE {} WITH LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS INHERIT "  # noqa: S608
                             "CONNECTION LIMIT {} PASSWORD {} VALID UNTIL 'infinity'").format(u, sql.Literal(ROLE_CONNECTION_LIMIT), sql.Literal(verifier)))
        if conn.info.server_version >= PG_READ_ALL_DATA_MIN_VERSION:
            conn.execute(sql.SQL("GRANT pg_read_all_data TO {}").format(u))
        conn.execute("select pg_terminate_backend(pid) from pg_stat_activity where usename = %s", (ROLE,))
    return {"role": ROLE, "password": password, "created": not exists}


def drop_role(inst: instances.Instance) -> dict[str, Any]:
    """Drop the replication login and end its sessions. A subscriber using it stops. `dropped: false` when it does not exist."""
    instances.require_managed(inst, "Logical replication")
    with lbsql.connect(inst, "postgres") as conn:
        if not conn.execute("select 1 from pg_roles where rolname = %s", (ROLE,)).fetchone():
            return {"role": ROLE, "dropped": False}
        conn.execute("select pg_terminate_backend(pid) from pg_stat_activity where usename = %s", (ROLE,))
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(ROLE)))
    return {"role": ROLE, "dropped": True}


def lock_role(inst: instances.Instance) -> None:
    """A clone restored from a backup holds the source's login with the source's password: remove the ability to log in until someone issues a new password."""
    with lbsql.connect(inst, "postgres") as conn:
        if conn.execute("select 1 from pg_roles where rolname = %s", (ROLE,)).fetchone():
            conn.execute("set log_min_error_statement = 'panic'")
            conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(sql.Identifier(ROLE)))


def subscriber_sql(inst: instances.Instance, database: str, publication: str) -> str:
    """What to run on the subscribing server. The password goes in a password file (mode 0600) the subscriber's operating system user can read, never into this statement:
    PostgreSQL stores the connection string in plain text in its catalog, and so in its backups."""
    host = lbsql.admin_config(inst)["host"]
    return (f"CREATE SUBSCRIPTION from_lakebase\n  CONNECTION 'host={host} port={inst.ports.postgres} dbname={database} user={ROLE} passfile=/path/to/pgpass sslmode=disable'\n"
            f"  PUBLICATION {publication};\n-- /path/to/pgpass holds one line: {host}:{inst.ports.postgres}:*:{ROLE}:<the password shown when the login was issued>")


def connection(inst: instances.Instance, database: str | None) -> dict[str, Any]:
    """What a subscriber on this machine needs: address, database, login and a statement to start from."""
    instances.require_managed(inst, "Logical replication")
    db = database_name(inst, database)
    first = lbsql.query(inst, "select pubname from pg_publication order by 1 limit 1", database=db)
    return {"database": db, "host": lbsql.admin_config(inst)["host"], "port": inst.ports.postgres, "role": ROLE, "sslmode": "disable",
            "sql": subscriber_sql(inst, db, first[0]["pubname"] if first else "<publication>")}
