# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL: the PostgreSQL instances of this environment. This router holds what every instance has: the list, the overview, start and stop, databases and
schemas. Extensions, the Data API, backups and the connection endpoint live in their own routers under the same prefix (`routers/lakebase_*.py`)."""
import re
import shutil
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from psycopg import sql
from pydantic import BaseModel, Field

from app import pagination as pg
from app.engines import pg_sandbox, pg_schemas
from app.engines.admin import describe
from app.lakebase import autostart, deps, instances, restore, tools
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError, NotFound, Unsupported
from app.lakebase.instances import Instance
from app.pagination_routes import paged

router = APIRouter(prefix="/api/lakebase", tags=["lakebase"])

NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
PROTECTED_DATABASES = {"postgres", "template0", "template1"}
PROTECTED_SCHEMAS = {"public", "information_schema", *pg_sandbox.RESERVED_SCHEMAS}  # the platform's own schemas (the guard of the SQL role, the Data API's) are never dropped
CAPABILITIES = ("extensions", "data_api", "backups", "connect", "activity", "replication")


def capabilities(inst: Instance) -> dict[str, dict[str, Any]]:
    """What exists for this kind of instance. SQL-level features work on every PostgreSQL; processes and files need a cluster this application runs."""
    out: dict[str, dict[str, Any]] = {c: {"available": True, "reason": None} for c in CAPABILITIES}
    if inst.kind == "remote":
        why = ("This instance runs on a worker host the application reaches over SSH. It does not run services or read files there, so {} is not available. "
               "Use the managed PostgreSQL instance, or set it up on the host.")
        for key, what in (("data_api", "the Data API"), ("backups", "backups and recovery"), ("connect", "the connection endpoint"), ("replication", "logical replication")):
            out[key] = {"available": False, "reason": why.format(what)}
    elif not inst.engine._cfg()["managed"]:
        why = "This instance is configured to use an external server, which the application does not start. {} needs the managed local cluster."
        for key, what in (("data_api", "The Data API"), ("backups", "Backups and recovery"), ("connect", "The connection endpoint"), ("replication", "Logical replication")):
            out[key] = {"available": False, "reason": why.format(what)}
    return out


def summary(inst: Instance) -> dict[str, Any]:
    d = describe(inst.id)
    status, detail = d["status"], d["detail"]
    if inst.kind == "clone" and restore.restoring(inst.id):
        status, detail = "restoring", "This instance is still being restored from a backup. It is ready when the restore ends."
    return {"id": inst.id, "kind": inst.kind, "label": inst.label, "status": status, "detail": detail, "version": d["version"],
            "managed": inst.managed, "capabilities": capabilities(inst)}


def _not_restoring(inst: Instance) -> None:
    """A clone whose restore is still running has half-written files: starting, stopping or deleting it now would corrupt the restore."""
    if inst.kind == "clone" and restore.restoring(inst.id):
        raise Conflict(f"{inst.label} is still being restored from a backup. Wait until the restore ends.", code="restore_running")


@router.get("/instances", **paged("instances"))
def list_instances(p: dict[str, Any] = Depends(deps.current_principal)):
    return {"instances": [summary(i) for i in instances.list_all()]}


def _tooling(inst: Instance) -> list[dict[str, Any]]:
    server = [{"name": n, "label": n, "purpose": "the PostgreSQL server", "found": inst.engine.binary(n) is not None, "path": inst.engine.binary(n), "version": None,
               "install": {"macos": "brew install postgresql@17", "ubuntu": "sudo apt install postgresql postgresql-contrib", "note": ""}}
              for n in ("initdb", "pg_ctl")] if inst.kind != "remote" else []
    return server + ([tools.status(n) for n in tools.TOOLS] if inst.kind != "remote" else [])


@router.get("/{instance}/overview")
def overview(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """Status, size and connections of one instance; live figures only while the server is reachable."""
    d = describe(inst.id)
    cfg = d["config"]
    host = cfg.get("host")
    out: dict[str, Any] = {
        **summary(inst), "latency_ms": d["latency_ms"], "host": host, "port": cfg.get("port") or cfg.get("remote_port"), "database": cfg.get("database"),
        "user": cfg.get("user"), "can_lifecycle": d["can_lifecycle"], "tooling": _tooling(inst),
        "databases": [], "connections": None, "max_connections": None, "size_bytes": None, "started_at": None, "data_directory": None,
    }
    if d["status"] == "ready":
        with lbsql.connect(inst) as conn:
            dbs = conn.execute("select datname, pg_database_size(datname) as size from pg_database where not datistemplate order by 1").fetchall()
            row = conn.execute("select (select count(*) from pg_stat_activity where datname is not null) as connections, current_setting('max_connections')::int as max_connections, "
                               "pg_postmaster_start_time() as started_at").fetchone()
        out["databases"] = [{"name": r["datname"], "size_bytes": r["size"]} for r in dbs]
        out["size_bytes"] = sum(r["size"] for r in dbs)
        out["connections"], out["max_connections"] = row["connections"], row["max_connections"]
        out["started_at"] = row["started_at"].isoformat(timespec="seconds")
    if inst.kind != "remote":
        out["data_directory"] = str(inst.cluster_dir)
    return out


# ------------------------------------------------------------------------------------------------------------- lifecycle

def _lifecycle(inst: Instance, action: str, p: dict[str, Any]) -> dict[str, Any]:
    if inst.kind == "remote":
        raise Unsupported(f"{inst.label} runs on a worker host. Use its host page to start or stop it.", code="remote_unsupported")
    _not_restoring(inst)
    try:
        getattr(inst.engine, action)()
    except Exception as e:  # noqa: BLE001 - the engine raises EngineError and, from subprocess, OSError; both become a plain refusal below
        deps.audit(p, f"lakebase.{action}", inst, {"error": str(e)}, outcome="failed")
        raise LakebaseError(str(e), status=409 if action == "stop" else 503, code="lifecycle_failed") from e
    (autostart.mark_stopped if action == "stop" else autostart.mark_running)(inst)
    deps.audit(p, f"lakebase.{action}", inst)
    return summary(inst)


@router.post("/{instance}/start")
def start(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    return _lifecycle(inst, "start", p)


@router.post("/{instance}/stop")
def stop(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    return _lifecycle(inst, "stop", p)


@router.post("/{instance}/restart")
def restart(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Stop and start the server. Existing connections are dropped; settings that need a restart (shared_preload_libraries, archive_mode) apply."""
    return _lifecycle(inst, "restart", p)


@router.delete("/{instance}")
def delete_clone(confirm: str = Query(default=""), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Delete a clone (an instance restored from a backup): stops it and removes its files, services and secrets. The typed name must equal the id.
    Repeating the call after it worked answers 404."""
    if inst.kind != "clone":
        raise Conflict("Only a clone restored from a backup can be deleted. The primary instance and remote servers are managed elsewhere.", code="not_a_clone")
    if confirm != inst.id:
        raise LakebaseError(f"Type the instance name ({inst.id}) to confirm that its data is deleted for good.", status=400, code="confirmation_required")
    _not_restoring(inst)
    try:
        inst.engine.stop()
    except Exception as e:  # noqa: BLE001
        raise Conflict(f"The clone could not be stopped: {e}", code="stop_failed") from e
    instances.run_drop(inst)
    root = inst.engine.root
    instances.drop_clone(inst.id)
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(instances.work_dir(inst.id), ignore_errors=True)
    deps.audit(p, "lakebase.clone.delete", inst)
    return {"deleted": inst.id}


# ------------------------------------------------------------------------------------------------------------- databases


class DatabaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)
    owner: str | None = Field(default=None, max_length=63)


def _name(value: str, what: str) -> str:
    if not NAME.match(value):
        raise LakebaseError(f"{what} must start with a lower-case letter or underscore and use only lower-case letters, digits and underscores (63 characters at most).", code="invalid_name")
    return value


@router.get("/{instance}/databases", **paged("databases", mode="native", default=100, maximum=500))
def databases(request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    pager = pg.from_request(request, default=100, maximum=500)
    after = pg.sql_after(["datname"], pager)[1]  # a page resumes after the last database name shown (unique, and the catalog sorts it bytewise)
    rows = lbsql.query(inst, "select d.datname as name, pg_database_size(d.datname) as size_bytes, pg_get_userbyid(d.datdba) as owner, "
                             "pg_encoding_to_char(d.encoding) as encoding, d.datconnlimit as connection_limit, "
                             "(select count(*) from pg_stat_activity a where a.datname = d.datname) as connections "
                             "from pg_database d where not d.datistemplate" + (" and d.datname > %s::name" if after else "") + " order by 1" + (" limit %s" if pager.active else ""),
                       [*after, *([pager.size + 1] if pager.active else [])] or None)
    if not pager.active:
        return {"databases": rows}
    items, token = pg.keyset_finish(pager, rows, lambda r: [r["name"]])
    return {"databases": items, **({pg.NEXT_TOKEN: token} if token else {})}


@router.post("/{instance}/databases")
def create_database(body: DatabaseIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create a database. Calling it again with the same name answers `created: false`. The new database starts with its `public` schema closed to everyone but the
    owner (see `pg_schemas`): roles the platform issues are granted the schemas they reach by name."""
    name = _name(body.name, "A database name")
    owner = _name(body.owner, "An owner name") if body.owner else None
    with lbsql.connect(inst) as conn:
        if conn.execute("select 1 from pg_database where datname = %s", (name,)).fetchone():
            return {"name": name, "created": False}
        if owner and not conn.execute("select 1 from pg_roles where rolname = %s", (owner,)).fetchone():
            raise NotFound(f"There is no role named {owner}.", code="role_not_found")
        stmt = sql.SQL("create database {}").format(sql.Identifier(name))
        if owner:
            stmt = sql.SQL("{} owner {}").format(stmt, sql.Identifier(owner))
        conn.execute(stmt)
    with lbsql.connect(inst, name) as conn:  # template1 is already closed on a cluster started by this version; this covers one that was started before
        pg_schemas.lock_down_public(conn)
    deps.audit(p, "lakebase.database.create", inst, {"database": name, "owner": owner})
    return {"name": name, "created": True}


@router.delete("/{instance}/databases/{database}")
def drop_database(database: str, confirm: str = Query(default=""), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop a database (the name must be typed in `confirm`). The instance's own database and the system databases cannot be dropped."""
    name = lbsql.existing_name(database, "A database name")
    if name in PROTECTED_DATABASES or name == lbsql.admin_config(inst)["database"]:
        raise Conflict(f"{name} is the database this application itself uses or a system database and cannot be dropped.", code="protected")
    if confirm != name:
        raise LakebaseError(f"Type the database name ({name}) to confirm that its data is deleted for good.", code="confirmation_required")
    with lbsql.connect(inst) as conn:
        if not conn.execute("select 1 from pg_database where datname = %s", (name,)).fetchone():
            return {"name": name, "dropped": False}
        conn.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))
    deps.audit(p, "lakebase.database.drop", inst, {"database": name})
    return {"name": name, "dropped": True}


# ------------------------------------------------------------------------------------------------------------- schemas


class SchemaIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)


@router.get("/{instance}/databases/{database}/schemas", **paged("schemas", mode="native", default=100, maximum=500))
def schemas(request: Request, database: str, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    pager = pg.from_request(request, default=100, maximum=500)
    after = pg.sql_after(["nspname"], pager)[1]  # resumes after the last schema name shown (unique per database)
    rows = lbsql.query(
        inst,
        "select n.nspname as name, pg_get_userbyid(n.nspowner) as owner, "
        "(select count(*) from pg_class c where c.relnamespace = n.oid and c.relkind in ('r','p','v','m','f')) as tables, "
        "(select coalesce(sum(pg_total_relation_size(c.oid)), 0) from pg_class c where c.relnamespace = n.oid and c.relkind in ('r','p','m')) as size_bytes "
        "from pg_namespace n where n.nspname !~ '^pg_' and n.nspname <> all(%s)" + (" and n.nspname > %s::name" if after else "") + " order by 1" + (" limit %s" if pager.active else ""),
        [list(PROTECTED_SCHEMAS - {"public"}), *after, *([pager.size + 1] if pager.active else [])], database=lbsql.existing_name(database, "A database name"))
    if not pager.active:
        return {"database": database, "schemas": rows}
    items, token = pg.keyset_finish(pager, rows, lambda r: [r["name"]])
    return {"database": database, "schemas": items, **({pg.NEXT_TOKEN: token} if token else {})}


@router.post("/{instance}/databases/{database}/schemas")
def create_schema(database: str, body: SchemaIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create a schema (`created: false` when it exists)."""
    name = _name(body.name, "A schema name")
    with lbsql.connect(inst, lbsql.existing_name(database, "A database name")) as conn:
        exists = conn.execute("select 1 from pg_namespace where nspname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
    if not exists:
        deps.audit(p, "lakebase.schema.create", inst, {"database": database, "schema": name})
    return {"name": name, "created": not exists}


@router.delete("/{instance}/databases/{database}/schemas/{schema}")
def drop_schema(database: str, schema: str, confirm: str = Query(default=""), cascade: bool = Query(default=False),
                inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop a schema. Without `cascade` it must be empty; with it every object in it goes too. The name must be typed in `confirm`."""
    name = lbsql.existing_name(schema, "A schema name")
    if name in PROTECTED_SCHEMAS:
        raise Conflict(f"The {name} schema cannot be dropped.", code="protected")
    if confirm != name:
        raise LakebaseError(f"Type the schema name ({name}) to confirm.", code="confirmation_required")
    with lbsql.connect(inst, lbsql.existing_name(database, "A database name")) as conn:
        if not conn.execute("select 1 from pg_namespace where nspname = %s", (name,)).fetchone():
            return {"name": name, "dropped": False}
        conn.execute(sql.SQL("drop schema {}{}").format(sql.Identifier(name), sql.SQL(" cascade" if cascade else " restrict")))
    deps.audit(p, "lakebase.schema.drop", inst, {"database": database, "schema": name, "cascade": cascade})
    return {"name": name, "dropped": True}
