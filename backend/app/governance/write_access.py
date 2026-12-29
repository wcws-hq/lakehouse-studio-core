# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The table access check for every write that does not travel through `GovernedEngine.execute`.

A statement run from the SQL editor, a notebook, a dashboard or a job is checked by `rewrite.plan` (`table_access.Guard`): CREATE TABLE on the schema, CREATE SCHEMA on
the catalog, MODIFY on a table that is changed or replaced, MANAGE to drop or alter it, SELECT to read it. Code that changes data, schemas, volumes or catalog objects
some other way (a pandas frame written through a raw DuckDB connection, delta-rs, a subprocess such as dbt, files copied into a volume, a catalog store write) calls
the functions below instead, so the answer is the same one the statement would have got: the resolver in `auth/rbac.py` with the grants of `auth/data_access.py`,
in the workspace's table access mode. Administrators, holders of `catalog.admin` and a workspace that has no grant and no deny rule are not limited (`Guard.for_identity`),
and unattended work runs as the person it was started for (`context.as_principal`, `context.as_owner`), never as an anonymous caller.

A refusal raises `DataPolicyDenied` (an `EngineError`) with the text the SQL path gives, so every caller that reports a refused statement reports this too; the API
answers it with 403 (`main.py` registers the handler). Nothing here writes: call it before the first byte is changed, so a refusal leaves no partial work behind.
"""
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app.governance import table_access
from app.governance.context import Identity, current_principal, identity_of
from app.governance.rewrite import DataPolicyDenied, is_restricted


def _guard(principal: dict[str, Any] | None, engine: str | None) -> table_access.Guard | None:
    return table_access.Guard.for_identity(identity_of(principal if principal is not None else current_principal()), engine)


def _fqn(*parts: str) -> str:
    return ".".join(p.strip().lower() for p in parts)


def require(kind: str, fqn: str, level: str, *, privilege: str | None = None, label: str | None = None, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """Raise `DataPolicyDenied` unless the person (default: the running request's, or the one a job runs as) holds `level` (CAN_VIEW, CAN_READ, CAN_EDIT, CAN_MANAGE) on the
    catalog, schema or table `fqn`. `privilege` names what is missing in the message when it is not the usual one for the level (for example CREATE TABLE), `label` the object when
    it is not named by its kind (a volume)."""
    guard = _guard(principal, engine)
    if guard is None:
        return
    why = guard.refusal_for(kind, fqn.lower(), level, privilege, label)
    if why:
        raise DataPolicyDenied(f"Blocked by table access: {why}")


def create_schema(catalog: str, schema: str, *, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """CREATE SCHEMA: needs the privilege on the catalog."""
    require("catalog", catalog, "CAN_EDIT", privilege="CREATE SCHEMA", principal=principal, engine=engine)


def create_table(catalog: str, schema: str, table: str, *, replace: bool = False, schema_exists: bool = True, table_exists: bool = False,
                 principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """Make a table, view or Delta table: CREATE TABLE on its schema, CREATE SCHEMA on the catalog first when the schema is new, and, to replace a table that exists, MODIFY on
    that table (ownership counts: the owner holds every privilege). Creating over a name that exists without `replace` is the engine's "already exists" to report, not a
    privilege question, but it is still refused for a person who could not have created the table."""
    if not schema_exists:
        create_schema(catalog, schema, principal=principal, engine=engine)
    else:
        require("schema", _fqn(catalog, schema), "CAN_EDIT", privilege="CREATE TABLE", principal=principal, engine=engine)
    if replace and table_exists:
        modify_table(catalog, schema, table, principal=principal, engine=engine)


def modify_table(catalog: str, schema: str, table: str, *, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """INSERT, UPDATE, DELETE, MERGE, TRUNCATE, overwrite, OPTIMIZE, VACUUM, RESTORE, COMMENT: MODIFY on the table."""
    require("table", _fqn(catalog, schema, table), "CAN_EDIT", principal=principal, engine=engine)


def manage_table(catalog: str, schema: str, table: str, *, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """DROP, ALTER, change properties, masks, tags, contracts, retention: MANAGE on the table."""
    require("table", _fqn(catalog, schema, table), "CAN_MANAGE", principal=principal, engine=engine)


def read_table(catalog: str, schema: str, table: str, *, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """SELECT on the table, for code that reads it without running SQL as the person."""
    require("table", _fqn(catalog, schema, table), "CAN_READ", principal=principal, engine=engine)


def read_table_exactly(catalog: str, schema: str, table: str, what: str, *, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """SELECT, and no row filter or column mask: for code that reads the table's files or stored statistics and so cannot apply a policy (`what` names the action in the message).
    Whoever a policy applies to is refused; they run a query instead, which the policy rewrites."""
    require("table", _fqn(catalog, schema, table), "CAN_READ", principal=principal, engine=engine)
    ident: Identity = identity_of(principal if principal is not None else current_principal())
    if is_restricted(_fqn(catalog, schema, table), ident):
        raise DataPolicyDenied(f"Blocked by data policy: {what} is not available on {_fqn(catalog, schema, table)} while a row filter or column mask applies to you. Query it with SQL instead.")


def read_volume(fqn: str, *, principal: dict[str, Any] | None = None, engine: str | None = None) -> None:
    """READ VOLUME on `catalog.schema.volume` (granted on the volume, its schema or its catalog): code that reads the files of a volume. A volume is decided like a table."""
    require("table", fqn, "CAN_READ", privilege="READ VOLUME", label="volume", principal=principal, engine=engine)


def is_limited(principal: dict[str, Any] | None = None, engine: str | None = None) -> bool:
    """Do table grants (or deny rules) limit this person at all? False for administrators, data stewards and a workspace with nothing to enforce."""
    return _guard(principal, engine) is not None


async def handler(_request: Request, exc: DataPolicyDenied) -> JSONResponse:
    """A refusal no route caught answers 403 with the reason (registered in `main.py`), never a 500."""
    return JSONResponse({"detail": str(exc)}, status_code=403)
