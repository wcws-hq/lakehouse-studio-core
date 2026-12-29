# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL Data API management: PostgREST per instance, exposed schemas and tables, role mapping and row-level security policies.

Every route sits under /api/lakebase/{instance}/data-api and needs `engines.manage`, except `summary` (status words only). The proxy that serves the
API itself is `routers/lakebase_rest.py`. Every change is audited and every write is safe to repeat: enabling twice, setting the same settings, granting the
same privileges or creating the same policy again changes nothing and says so (`changed: false`, `created: false`).
"""
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app import pagination as pg
from app.lakebase import dataapi, deps, instances, restproxy, rls, tools
from app.lakebase import sql as lbsql
from app.lakebase.errors import Conflict, LakebaseError
from app.lakebase.instances import Instance
from app.pagination_routes import bounded, paged

router = APIRouter(prefix="/api/lakebase/{instance}/data-api", tags=["lakebase-data-api"])

DEFAULT_LOG_LINES = 100
DEFAULT_PAGE = 50
NAME_MAX = 63
SIGNATURE_MAX = 500
EXPRESSION_MAX = rls.MAX_EXPRESSION_LENGTH
PRIVILEGES_MAX = 10


def _audited(p: dict[str, Any], action: str, inst: Instance, fn: Callable[[], dict[str, Any]], details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run `fn`, audit it as `action` (a failure is audited too and re-raised)."""
    try:
        result = fn()
    except LakebaseError as e:
        deps.audit(p, action, inst, {**(details or {}), "error": e.message}, outcome="failed")
        raise
    deps.audit(p, action, inst, {**(details or {}), **{k: v for k, v in result.items() if isinstance(v, (bool, int, str))}})
    return result


def _managed(inst: Instance) -> Instance:
    instances.require_managed(inst, "The Data API")
    return inst


def _database(inst: Instance, requested: str | None) -> str:
    """The database a request is about: the one PostgREST serves. Another database is refused with the way out."""
    served = dataapi.served_database(inst)
    if requested and requested != served:
        raise Conflict(f"The Data API serves the database {served} of this instance. Choose {requested} in the settings first.", code="other_database")
    return served


# ------------------------------------------------------------------------------------------------------------------------------ status

@router.get("/summary")
def summary(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """What the Overview shows: on or off, the process state and the exposed schemas. No secret, no connection detail."""
    if not inst.managed:
        return {"available": False, "enabled": False, "state": "unsupported", "exposed_schemas": [], "detail": "The Data API needs the managed local cluster."}
    cfg = dataapi.settings(inst)
    rt = dataapi.runtime(inst)
    available = tools.find("postgrest") is not None and dataapi.instance_up(inst)
    return {"available": available, "enabled": cfg["enabled"], "state": rt["state"], "exposed_schemas": cfg["exposed_schemas"], "detail": rt["detail"]}


@router.get("")
def status(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    return dataapi.status(_managed(inst))


@router.post("/enable")
def enable(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Turn the Data API on (the instance must be running). Starts PostgREST and creates its roles; calling it again changes nothing."""
    return _audited(p, "lakebase.dataapi.enable", _managed(inst), lambda: dataapi.enable(inst))


@router.post("/disable")
def disable(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Stop PostgREST and block its login role. Grants and policies stay in the database."""
    return _audited(p, "lakebase.dataapi.disable", _managed(inst), lambda: dataapi.disable(inst))


@router.post("/restart")
def restart(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    return _audited(p, "lakebase.dataapi.restart", _managed(inst), lambda: dataapi.restart(inst))


class SettingsIn(BaseModel):
    """Only the fields that are sent change. `database: null` goes back to the instance's own database."""
    exposed_schemas: list[str] | None = Field(default=None, max_length=dataapi.MAX_EXPOSED_SCHEMAS)
    role_mapping: Literal["role", "user"] | None = None
    max_rows: int | None = Field(default=None, ge=1, le=dataapi.MAX_ROWS_LIMIT)
    allow_anon: bool | None = None
    database: str | None = Field(default=None, max_length=NAME_MAX)


@router.put("/settings")
def put_settings(body: SettingsIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Change the exposed schemas, the role mapping mode, the row limit, anonymous access or the served database. A change that alters PostgREST's configuration
    restarts it; the same settings again do nothing."""
    patch = body.model_dump(exclude_unset=True)
    return _audited(p, "lakebase.dataapi.settings", _managed(inst), lambda: dataapi.apply_settings(inst, patch),
                    {"settings": {k: v for k, v in patch.items()}})


class RotateIn(BaseModel):
    from_version: int = Field(ge=1, le=1_000_000, description="The secret_version the page showed. If it is already newer, the secrets were rotated and nothing happens.")


@router.post("/rotate-secret")
def rotate_secret(body: RotateIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Replace the token secret and the login password of PostgREST and restart it. Tokens made with the old secret stop working at once."""
    return _audited(p, "lakebase.dataapi.rotate_secret", _managed(inst), lambda: dataapi.rotate_secrets(inst, body.from_version))


@router.get("/logs", **bounded("the end of the PostgREST log: lines has Query(le=LOG_TAIL_MAX_LINES, 500) and tail_log clamps it"))
def logs(lines: int = Query(default=DEFAULT_LOG_LINES, ge=1, le=dataapi.LOG_TAIL_MAX_LINES), inst: Instance = Depends(deps.instance),
         p: dict[str, Any] = Depends(deps.manage)):
    """The end of the PostgREST log (at most 500 lines)."""
    return {"lines": dataapi.tail_log(_managed(inst), lines)}


@router.get("/roles", **paged("roles", ident=("name",)))
def roles(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The workspace roles and the Postgres role each maps to, and the order in which a person's roles are ranked."""
    _managed(inst)
    return {"mode": dataapi.settings(inst)["role_mapping"], "roles": dataapi.grantable_roles(inst), "claims": restproxy.CLAIMS,
            "precedence": "A person's roles are ranked by how many permissions they hold, most first, then by name. In role mode the first one decides; in user mode "
                          "the person's own database role inherits all of them."}


# ----------------------------------------------------------------------------------------------------------------------------- objects

@router.get("/objects", **paged("items", mode="native", default=DEFAULT_PAGE, maximum=dataapi.OBJECT_PAGE_MAX - 1))
def objects(request: Request, schema: str = Query(min_length=1, max_length=NAME_MAX), database: str | None = Query(default=None, max_length=NAME_MAX),
            kind: Literal["table", "view", "function"] | None = None, q: str | None = Query(default=None, max_length=NAME_MAX),
            limit: int = Query(default=DEFAULT_PAGE, ge=1, le=dataapi.OBJECT_PAGE_MAX), offset: int = Query(default=0, ge=0, le=1_000_000),
            inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """One page of the tables, views and functions of a schema with what the Data API roles may do with each and whether row-level security is on."""
    inst, db = _managed(inst), _database(inst, database)
    pager = pg.from_request(request, default=DEFAULT_PAGE, maximum=dataapi.OBJECT_PAGE_MAX - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: by (kind, name, signature), the order of the list and unique in a schema, so an object created while someone pages never shifts a page
        out = dataapi.list_objects(inst, db, schema, kind, q, pager.size + 1, 0, after=pg.sql_after(["kind", "name", "signature"], pager)[1] or None)
        page, token = pg.keyset_finish(pager, out["items"], lambda o: [o["kind"], o["name"], o["signature"]])
        return {**out, "items": page, "limit": pager.size, **({pg.NEXT_TOKEN: token} if token else {})}
    return dataapi.list_objects(inst, db, schema, kind, q, limit, offset)


class GrantIn(BaseModel):
    role: str = Field(min_length=1, max_length=NAME_MAX, description="A Postgres role from GET /roles")
    privileges: list[str] = Field(max_length=PRIVILEGES_MAX)


class ObjectIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    database: str | None = Field(default=None, max_length=NAME_MAX)
    schema_: str = Field(alias="schema", min_length=1, max_length=NAME_MAX)
    name: str = Field(min_length=1, max_length=NAME_MAX)
    kind: Literal["table", "view", "function"]
    signature: str = Field(default="", max_length=SIGNATURE_MAX, description="Argument types of a function, e.g. 'integer, text'")
    enabled: bool
    grants: list[GrantIn] = Field(default_factory=list, max_length=dataapi.MAX_GRANT_ROLES)
    revoke_public: bool = False


@router.put("/objects")
def put_object(body: ObjectIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Make the privileges of one table, view or function exactly `grants` (enabled) or none (disabled). USAGE on the schema and on the sequences of the table's
    columns follow. The same request again changes nothing. Disabling something PostgreSQL grants to everyone (PUBLIC) needs `revoke_public`."""
    _managed(inst)
    database = _database(inst, body.database)
    wanted: dict[str, list[str]] = {}
    for g in body.grants:
        wanted.setdefault(g.role, [])
        wanted[g.role] += g.privileges
    return _audited(p, "lakebase.dataapi.object.enable" if body.enabled else "lakebase.dataapi.object.disable", inst,
                    lambda: dataapi.set_object_grants(inst, database, body.schema_, body.kind, body.name, body.signature, body.enabled, wanted, body.revoke_public,
                                                       p["username"]),
                    {"schema": body.schema_, "name": body.name, "kind": body.kind, "roles": sorted(wanted)})


# --------------------------------------------------------------------------------------------------------------------------------- RLS

@router.get("/rls", **bounded("the state document of ONE table, not a listing: its columns (PostgreSQL allows at most 1600), its row-level security policies and the workspace roles the policy editor offers"))
def rls_table(schema: str = Query(min_length=1, max_length=NAME_MAX), table: str = Query(min_length=1, max_length=NAME_MAX),
              database: str | None = Query(default=None, max_length=NAME_MAX), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Row-level security of one table: whether it is on, its policies, its columns, and what the policy editor offers."""
    _managed(inst)
    with lbsql.connect(inst, _database(inst, database)) as conn:
        state = rls.table_state(conn, schema, table)
        policies = rls.list_policies(conn, schema, table)
    return {"schema": schema, "table": table, "rls": state["rls"], "force": state["force"], "owner": state["owner"], "columns": state["columns"], "policies": policies,
            "templates": rls.TEMPLATES, "commands": list(rls.COMMANDS), "roles": dataapi.grantable_roles(inst), "claims": restproxy.CLAIMS}


class PolicyIn(BaseModel):
    database: str | None = Field(default=None, max_length=NAME_MAX)
    schema_: str = Field(alias="schema", min_length=1, max_length=NAME_MAX)
    table: str = Field(min_length=1, max_length=NAME_MAX)
    name: str = Field(min_length=1, max_length=NAME_MAX)
    command: Literal["ALL", "SELECT", "INSERT", "UPDATE", "DELETE"] = "ALL"
    permissive: bool = True
    roles: list[str] = Field(default_factory=list, max_length=rls.MAX_POLICY_ROLES, description="Postgres roles from GET /roles; empty means every role")
    template: Literal["owner", "tenant", "role", "custom"]
    column: str | None = Field(default=None, max_length=NAME_MAX)
    role_values: list[str] | None = Field(default=None, max_length=rls.MAX_ROLE_VALUES)
    using: str | None = Field(default=None, max_length=EXPRESSION_MAX)
    check: str | None = Field(default=None, max_length=EXPRESSION_MAX)
    replace: bool = False
    model_config = ConfigDict(populate_by_name=True)


def _spec(inst: Instance, body: PolicyIn, columns: list[str]) -> rls.PolicySpec:
    allowed = {g["pg_role"] for g in dataapi.grantable_roles(inst)}
    unknown = [r for r in body.roles if r not in allowed]
    if unknown:
        raise LakebaseError(f"{unknown[0]} is not a role the Data API uses. Choose roles from the list.", code="unknown_role")
    return rls.build_policy(body.template, name=body.name, command=body.command, permissive=body.permissive, roles=body.roles, columns=columns, column=body.column,
                            role_values=body.role_values, using=body.using, check=body.check)


@router.post("/rls/preview")
def rls_preview(body: PolicyIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """The exact CREATE POLICY statement for these choices. Nothing is run."""
    _managed(inst)
    with lbsql.connect(inst, _database(inst, body.database)) as conn:
        columns = [c["name"] for c in rls.table_state(conn, body.schema_, body.table)["columns"]]
    return {"sql": rls.preview(body.schema_, body.table, _spec(inst, body, columns))}


@router.post("/rls/policies")
def rls_create(body: PolicyIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Create a policy. The same policy again answers `created: false`; a different policy with that name needs `replace`."""
    _managed(inst)

    def run() -> dict[str, Any]:
        with lbsql.connect(inst, _database(inst, body.database)) as conn:
            columns = [c["name"] for c in rls.table_state(conn, body.schema_, body.table)["columns"]]
            spec = _spec(inst, body, columns)
            sql_text = rls.preview(body.schema_, body.table, spec)
            result = rls.create_policy(conn, body.schema_, body.table, spec, body.replace)
        dataapi.reload_schema(inst)
        return {"name": body.name, "result": result, "created": result != "unchanged", "sql": sql_text}

    return _audited(p, "lakebase.dataapi.rls.policy.create", inst, run, {"schema": body.schema_, "table": body.table, "policy": body.name, "template": body.template})


@router.delete("/rls/policies")
def rls_drop(schema: str = Query(min_length=1, max_length=NAME_MAX), table: str = Query(min_length=1, max_length=NAME_MAX),
             name: str = Query(min_length=1, max_length=NAME_MAX), confirm: str = Query(default="", max_length=NAME_MAX),
             database: str | None = Query(default=None, max_length=NAME_MAX), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Drop a policy. The policy's name must be typed in `confirm`. A policy that is already gone answers `dropped: false`."""
    _managed(inst)
    if confirm != name:
        raise LakebaseError(f"Type the policy name ({name}) to confirm.", code="confirmation_required")

    def run() -> dict[str, Any]:
        with lbsql.connect(inst, _database(inst, database)) as conn:
            dropped = rls.drop_policy(conn, schema, table, name)
        dataapi.reload_schema(inst)
        return {"name": name, "dropped": dropped}

    return _audited(p, "lakebase.dataapi.rls.policy.drop", inst, run, {"schema": schema, "table": table, "policy": name})


class RlsTableIn(BaseModel):
    database: str | None = Field(default=None, max_length=NAME_MAX)
    schema_: str = Field(alias="schema", min_length=1, max_length=NAME_MAX)
    table: str = Field(min_length=1, max_length=NAME_MAX)
    enabled: bool
    force: bool = False
    confirm: str = Field(default="", max_length=NAME_MAX, description="The table name, required to turn row-level security off")
    model_config = ConfigDict(populate_by_name=True)


@router.put("/rls/table")
def rls_set(body: RlsTableIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Turn row-level security on or off for a table, and FORCE it (also for the table's owner) while it is on. Turning it off needs the table name in `confirm`
    because every role with access then sees every row. Setting the state a table already has changes nothing."""
    _managed(inst)

    def run() -> dict[str, Any]:
        with lbsql.connect(inst, _database(inst, body.database)) as conn:
            current = rls.table_state(conn, body.schema_, body.table)
            if not body.enabled and current["rls"] and body.confirm != body.table:
                raise LakebaseError(f"Type the table name ({body.table}) to turn row-level security off.", code="confirmation_required")
            state = rls.set_rls(conn, body.schema_, body.table, body.enabled, body.force)
        return {**state, "changed": (state["rls"], state["force"]) != (current["rls"], current["force"])}

    return _audited(p, "lakebase.dataapi.rls.table", inst, run, {"schema": body.schema_, "table": body.table, "enabled": body.enabled, "force": body.force})


# ------------------------------------------------------------------------------------------------------------------------------ OpenAPI

@router.get("/openapi")
def openapi(schema: str | None = Query(default=None, max_length=NAME_MAX), database: str | None = Query(default=None, max_length=NAME_MAX),
            role: str | None = Query(default=None, max_length=NAME_MAX), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """PostgREST's description of the API (tables, columns, operations) as a role sees it, for the explorer: the signed-in person's own role, or `role` (a Postgres
    role from GET /roles) to see what that workspace role can reach. `schema` picks one exposed schema."""
    _managed(inst)
    _database(inst, database)
    if role and role not in {g["pg_role"] for g in dataapi.grantable_roles(inst)}:
        raise LakebaseError(f"{role} is not a role the Data API uses. Choose a role from the list.", code="unknown_role")
    return restproxy.fetch_openapi(inst, p, schema, role)
