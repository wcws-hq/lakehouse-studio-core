# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Governance API: Cedar compute policies, row filters, column masks, governed tags, Postgres RLS scripts and model access rules.

Everyone signed in may read policies and run the simulators; changing them needs the admin.manage permission.
Enforcement itself lives in app.governance (compute_policy.enforce at the action sites, the governed engine for SQL).
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.engines import DEFAULT_ENGINE, EngineError, engine_names, get_engine
from app.engines._util import json_safe
from app.governance import compute_policy as cedar
from app.governance import data_policy as dp
from app.auth import permissions, rbac
from app.governance import pg, rewrite
from app.governance.context import Identity, identity_of, identity_of_group
from app.pagination_routes import paged
from app.routers.ml_permissions import require_level
from app.routers.settings import admin, audit, current_principal, store_errors
from app.stores import catalog as catalog_store
from app.stores import policies as store
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/policies", tags=["policies"])


def _bad(e: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(e))


# ======================================================================== shared

class PrincipalRef(BaseModel):
    kind: Literal["user", "group", "role"]
    id: str


def _principals(p: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    """What the policy editors pick from. Only identity readers (every administrator) get the people and groups, with emails and member counts; everyone else gets
    the roles alone, since reading a policy needs no directory (changing one needs admin.manage, which holds identity.read)."""
    with store_errors():
        roles = [{"id": r["id"], "name": r["name"], "detail": r["description"]} for r in settings_store.list_roles()]
        if not rbac.has_any(p["id"], "identity.read", "identity.manage", "admin.manage"):
            return {"users": [], "groups": [], "roles": roles}
        users = [{"id": u["id"], "name": u["display_name"] or u["username"], "detail": u["username"], "username": u["username"]}
                 for u in settings_store.list_principals("user", None) if u["active"]]
        groups = [{"id": g["id"], "name": g["name"], "detail": f"{len(g['members'])} members"} for g in settings_store.list_groups(None)]
    return {"users": users, "groups": groups, "roles": roles}


def _ref_name(ref: PrincipalRef) -> str:
    with store_errors():
        if ref.kind == "group":
            return settings_store.get_group(ref.id)["name"]
        if ref.kind == "role":
            return settings_store.get_role(ref.id)["name"]
        return settings_store.get_principal(ref.id, "user")["username"]


def _identity_for(ref: PrincipalRef) -> Identity:
    """The identity a simulator runs as: a real user, or a synthetic member of a group or holder of a role."""
    with store_errors():
        if ref.kind == "user":
            return identity_of(settings_store.get_principal(ref.id, "user"))
        if ref.kind == "group":
            return identity_of_group(settings_store.get_group(ref.id))
        role = settings_store.get_role(ref.id)
    return Identity(None, f"holder of {role['name']}", "", frozenset(), frozenset({role["name"].lower()}), "admin.manage" in role["permissions"], False, (), (role["name"],))


def _identity_json(i: Identity) -> dict[str, Any]:
    return {"username": i.username, "groups": list(i.group_names), "roles": list(i.role_names), "admin": i.admin}


# ======================================================================== compute policies

@router.get("/compute/meta")
def compute_meta(p: dict[str, Any] = Depends(current_principal)):
    return {
        "actions": [{"id": a, **m} for a, m in cedar.ACTIONS.items()],
        "attributes": [{"name": k, "type": t, "help": h} for k, (t, _e, h) in cedar.ATTRS.items()],
        "sizes": [{"name": n, "rank": i} for i, n in enumerate(cedar.SIZE_ORDER, 1)],
        "rule_kinds": [{"id": k, **v} for k, v in cedar.RULE_KINDS.items()],
        "usd_per_dbu_hour": cedar.USD_PER_DBU_HOUR,
        "baseline_id": store.BASELINE_ID,
        "principals": _principals(p),
    }


def _present(p: dict[str, Any]) -> dict[str, Any]:
    try:
        rules = [{"effect": s["effect"], "rule": s["annotations"].get("id") or "unnamed", "message": s["annotations"].get("message")}
                 for s in cedar.split_statements(p["cedar"])]
    except cedar.PolicyError:
        rules = []
    return {**p, "rules": rules}


@router.get("/compute", **paged("policies", ident=("id",)))
def list_compute(_p: dict[str, Any] = Depends(current_principal)):
    return {"policies": [_present(p) for p in store.list_compute_policies()]}


class ComputeIn(BaseModel):
    name: str
    description: str = ""
    cedar: str | None = None
    rules: list[dict[str, Any]] | None = Field(default=None, description="Form builder rules; converted to Cedar and kept so the form can be reopened")
    enabled: bool = True


def _resolve_cedar(body: ComputeIn) -> tuple[str, dict[str, Any] | None]:
    try:
        if body.rules is not None:
            text = cedar.build_cedar(body.rules)
            form: dict[str, Any] | None = {"rules": body.rules}
        elif body.cedar is not None:
            text, form = body.cedar, None
        else:
            raise cedar.PolicyError("provide Cedar text or form rules")
        cedar.validate(text)
        cedar.split_statements(text)
    except cedar.PolicyError as e:
        raise _bad(e) from e
    return text, form


@router.post("/compute", status_code=201)
def create_compute(body: ComputeIn, p: dict[str, Any] = Depends(admin)):
    text, form = _resolve_cedar(body)
    with store_errors():
        created = store.create_compute_policy(body.name, body.description, text, form, body.enabled, p["username"])
    audit(p, "compute_policy.create", "compute_policy", created["id"], created["name"], {"enabled": created["enabled"]})
    return _present(created)


class ComputePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    cedar: str | None = None
    rules: list[dict[str, Any]] | None = None
    enabled: bool | None = None


@router.put("/compute/{pid}")
def update_compute(pid: str, body: ComputePatch, p: dict[str, Any] = Depends(admin)):
    text, form = None, False
    if body.rules is not None or body.cedar is not None:
        text, form = _resolve_cedar(ComputeIn(name="x", cedar=body.cedar, rules=body.rules))
    with store_errors():
        before = store.get_compute_policy(pid)
        updated = store.update_compute_policy(pid, body.name, body.description, text, form, body.enabled)
    audit(p, "compute_policy.update", "compute_policy", pid, updated["name"],
          {"enabled": {"from": before["enabled"], "to": updated["enabled"]}, "text_changed": before["cedar"] != updated["cedar"]})
    return _present(updated)


@router.delete("/compute/{pid}")
def delete_compute(pid: str, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        gone = store.delete_compute_policy(pid)
    audit(p, "compute_policy.delete", "compute_policy", pid, gone["name"])
    return {"ok": True}


class AssignmentsIn(BaseModel):
    entries: list[PrincipalRef]


@router.put("/compute/{pid}/assignments")
def assign_compute(pid: str, body: AssignmentsIn, p: dict[str, Any] = Depends(admin)):
    entries = [{"kind": e.kind, "id": e.id, "name": _ref_name(e)} for e in body.entries]
    with store_errors():
        updated = store.replace_assignments(pid, entries)
    audit(p, "compute_policy.assign", "compute_policy", pid, updated["name"], {"assignments": [f"{e['kind']}:{e['name']}" for e in entries]})
    return _present(updated)


class CedarIn(BaseModel):
    cedar: str


@router.post("/compute/validate")
def validate_compute(body: CedarIn, _p: dict[str, Any] = Depends(current_principal)):
    try:
        cedar.validate(body.cedar)
        statements = cedar.split_statements(body.cedar)
    except cedar.PolicyError as e:
        return {"ok": False, "error": str(e), "statements": 0}
    return {"ok": True, "error": None, "statements": len(statements)}


class BuildIn(BaseModel):
    rules: list[dict[str, Any]]


@router.post("/compute/build")
def build_compute(body: BuildIn, _p: dict[str, Any] = Depends(current_principal)):
    try:
        text = cedar.build_cedar(body.rules)
        cedar.validate(text)
    except cedar.PolicyError as e:
        raise _bad(e) from e
    return {"cedar": text}


class EvaluateIn(BaseModel):
    principal: PrincipalRef
    action: str
    attributes: dict[str, Any] = {}
    draft: CedarIn | None = None
    policy_id: str | None = Field(default=None, description="With a draft: the stored policy the draft replaces; without: the draft is added")


@router.post("/compute/evaluate")
def evaluate_compute(body: EvaluateIn, _p: dict[str, Any] = Depends(current_principal)):
    """Test policy: the Cedar decision for a principal and a described request, with every statement's verdict."""
    ident = _identity_for(body.principal)
    stored = store.snapshot()["compute"]
    chosen = stored
    if body.draft is not None:
        try:
            cedar.validate(body.draft.cedar)
        except cedar.PolicyError as e:
            raise _bad(e) from e
        draft = {"id": body.policy_id or "draft", "name": "Draft policy", "cedar": body.draft.cedar, "assignments": []}
        if body.policy_id:
            existing = next((x for x in stored if x["id"] == body.policy_id), None)
            draft["name"] = existing["name"] if existing else "Draft policy"
            draft["assignments"] = existing["assignments"] if existing else []
            chosen = [draft if x["id"] == body.policy_id else x for x in stored]
            if existing is None:
                chosen = [*stored, draft]
        else:
            chosen = [*stored, draft]
    try:
        result = cedar.evaluate(ident, body.action, cedar.derive(body.action, body.attributes), "test-resource", policies=chosen)
    except cedar.PolicyError as e:
        raise _bad(e) from e
    return {**result, "message": None if result["allowed"] else cedar.denial_message(body.action, result), "principal": _identity_json(ident)}


# ======================================================================== data policies

def _split_fqn(fqn: str) -> tuple[str, str, str]:
    parts = fqn.split(".")
    if len(parts) != 3 or not all(parts):
        raise HTTPException(status_code=422, detail="use the full name catalog.schema.table")
    return parts[0], parts[1], parts[2]


def _raw_engine(name: str | None) -> Any:
    try:
        return getattr(get_engine(name), "inner")
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _columns(engine: str | None, fqn: str) -> list[tuple[str, str]]:
    _split_fqn(fqn)
    inner = _raw_engine(engine)
    cols = rewrite.table_columns(inner, rewrite.dialect_for(inner.name) or "duckdb", fqn.lower())
    if not cols:
        raise HTTPException(status_code=404, detail=f"table {fqn} was not found on engine {inner.name}")
    return cols


def _probe(engine: str | None, sql: str, what: str) -> None:
    """Run a zero-row query on the raw engine so a bad predicate or mask is rejected when it is saved, not when a user queries."""
    inner = _raw_engine(engine)
    try:
        inner.execute(sql, 1)
    except EngineError as e:
        raise HTTPException(status_code=422, detail=f"{what} does not run on this table: {str(e).splitlines()[0]}") from e


def _may_read_policies(p: dict[str, Any], fqn: str) -> bool:
    """Databricks: row filters, column masks and policies are part of what READ METADATA and MANAGE show; BROWSE, SELECT and the usage privileges do not."""
    return rbac.can_object(p["id"], "table", fqn, "CAN_MANAGE") or rbac.holds_privilege(p["id"], "table", fqn, "READ METADATA")


def _veiled_filter(f: dict[str, Any]) -> dict[str, Any]:
    return {**f, "predicate": "hidden: needs MANAGE or READ METADATA", "description": "", "condition": {"mode": "apply_to", "groups": [], "roles": [], "users": [], "admins_exempt": True}}


def _veiled_mask(m: dict[str, Any]) -> dict[str, Any]:
    return {**m, "mask": {"kind": m["mask"].get("kind")}, "description": "", "condition": {"mode": "apply_to", "groups": [], "roles": [], "users": [], "admins_exempt": True}}


@router.get("/data/table")
def table_policies(fqn: str, engine: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Everything the Policies tab shows for one table: its filters, masks (direct and through tags), tags and columns."""
    require_level(p, "table", fqn, "CAN_VIEW")
    cols = _columns(engine, fqn)
    col_tags = catalog_store.column_tags(fqn)
    masks = store.list_column_masks()
    direct = [m for m in masks if m["target"] == "column" and m["fqn"].lower() == fqn.lower()]
    by_tag = []
    for m in masks:
        if m["target"] != "tag":
            continue
        hits = [c for c, _t in cols if any(t["key"] == m["tag_key"] and (not m["tag_value"] or t["value"] == m["tag_value"]) for t in col_tags.get(c, []))]
        by_tag.append({**m, "matching_columns": hits})
    filters = store.list_row_filters(fqn)
    if not _may_read_policies(p, fqn):
        filters, direct, by_tag = [_veiled_filter(f) for f in filters], [_veiled_mask(m) for m in direct], [_veiled_mask(m) for m in by_tag]
    return {
        "fqn": fqn,
        "columns": [{"name": c, "type": t, "tags": col_tags.get(c, [])} for c, t in cols],
        "table_tags": catalog_store.tags_for(fqn),
        "row_filters": filters,
        "column_masks": direct,
        "tag_masks": by_tag,
        "mask_kinds": [{"id": k, "label": v} for k, v in dp.MASK_KINDS.items()],
        "governed_tags": store.list_governed_tags(),
        "principals": _principals(p),
    }


class ConditionIn(BaseModel):
    mode: Literal["apply_to", "exempt"] = "apply_to"
    groups: list[str] = []
    roles: list[str] = []
    users: list[str] = []
    admins_exempt: bool = True


def _condition(c: ConditionIn) -> dict[str, Any]:
    try:
        return dp.normalize_condition(c.model_dump())
    except dp.PolicyDefinitionError as e:
        raise _bad(e) from e


class RowFilterIn(BaseModel):
    name: str
    fqn: str
    predicate: str
    description: str = ""
    condition: ConditionIn
    enabled: bool = True
    engine: str | None = None


def _save_filter(rid: str | None, body: RowFilterIn, p: dict[str, Any]) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="give the row filter a name")
    _columns(body.engine, body.fqn)
    cond = _condition(body.condition)
    dialect = rewrite.dialect_for(body.engine or DEFAULT_ENGINE)
    try:
        dp.parse_condition_sql(body.predicate, dialect)
        probe = dp.bind_identity(dp.parse_condition_sql(body.predicate, dialect), Identity(None, "probe"))
    except dp.PolicyDefinitionError as e:
        raise _bad(e) from e
    cat, schema, table = _split_fqn(body.fqn)
    _probe(body.engine, f'SELECT 1 FROM "{cat}"."{schema}"."{table}" WHERE {probe.sql(dialect=dialect)} LIMIT 0', "The predicate")
    with store_errors():
        saved = store.save_row_filter(rid, name, body.fqn, body.predicate.strip().rstrip(";"), body.description.strip(), cond, body.enabled, p["username"])
    audit(p, "data_policy.row_filter.save", "table", body.fqn, name, {"predicate": saved["predicate"], "condition": cond, "enabled": saved["enabled"]})
    return saved


@router.post("/data/row-filters", status_code=201)
def create_row_filter(body: RowFilterIn, p: dict[str, Any] = Depends(admin)):
    return _save_filter(None, body, p)


@router.put("/data/row-filters/{rid}")
def update_row_filter(rid: str, body: RowFilterIn, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        store.get_row_filter(rid)
    return _save_filter(rid, body, p)


@router.delete("/data/row-filters/{rid}")
def delete_row_filter(rid: str, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        gone = store.delete_row_filter(rid)
    audit(p, "data_policy.row_filter.delete", "table", gone["fqn"], gone["name"])
    return {"ok": True}


class MaskIn(BaseModel):
    kind: str
    text: str | None = None
    keep_first: int | None = None
    keep_last: int | None = None
    sql: str | None = None


class ColumnMaskIn(BaseModel):
    name: str
    target: Literal["column", "tag"] = "column"
    fqn: str = ""
    column: str = ""
    tag_key: str = ""
    tag_value: str = ""
    mask: MaskIn
    description: str = ""
    condition: ConditionIn
    enabled: bool = True
    engine: str | None = None


def _save_mask(mid: str | None, body: ColumnMaskIn, p: dict[str, Any]) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="give the column mask a name")
    cond = _condition(body.condition)
    dialect = rewrite.dialect_for(body.engine or DEFAULT_ENGINE)
    try:
        mask = dp.normalize_mask({k: v for k, v in body.mask.model_dump().items() if v is not None})
        dp.validate_mask_sql(mask, dialect)
    except (dp.PolicyDefinitionError, ValueError) as e:
        raise _bad(e) from e
    values: dict[str, Any] = {"name": name, "target": body.target, "mask": mask, "condition": cond, "description": body.description.strip(), "enabled": body.enabled}
    if body.target == "column":
        cols = dict((c.lower(), (c, t)) for c, t in _columns(body.engine, body.fqn))
        if body.column.lower() not in cols:
            raise HTTPException(status_code=422, detail=f"column {body.column} does not exist on {body.fqn}")
        column, ctype = cols[body.column.lower()]
        expr = dp.mask_expression(mask, column, ctype, dialect, Identity(None, "probe"))
        cat, schema, table = _split_fqn(body.fqn)
        _probe(body.engine, f'SELECT {expr.sql(dialect=dialect)} FROM "{cat}"."{schema}"."{table}" LIMIT 0', "The mask")
        values.update(fqn=body.fqn, column=column)
    else:
        key = body.tag_key.strip()
        if not key:
            raise HTTPException(status_code=422, detail="choose the tag the mask applies to")
        values.update(tag_key=key, tag_value=body.tag_value.strip())
    with store_errors():
        saved = store.save_column_mask(mid, values, p["username"])
    audit(p, "data_policy.column_mask.save", "table" if body.target == "column" else "tag", body.fqn or body.tag_key, name,
          {"mask": mask, "column": saved["column"], "condition": cond, "enabled": saved["enabled"]})
    return saved


@router.post("/data/column-masks", status_code=201)
def create_column_mask(body: ColumnMaskIn, p: dict[str, Any] = Depends(admin)):
    return _save_mask(None, body, p)


@router.put("/data/column-masks/{mid}")
def update_column_mask(mid: str, body: ColumnMaskIn, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        store.get_column_mask(mid)
    return _save_mask(mid, body, p)


@router.delete("/data/column-masks/{mid}")
def delete_column_mask(mid: str, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        gone = store.delete_column_mask(mid)
    audit(p, "data_policy.column_mask.delete", "table" if gone["target"] == "column" else "tag", gone["fqn"] or gone["tag_key"], gone["name"])
    return {"ok": True}


class PreviewIn(BaseModel):
    fqn: str
    principal: PrincipalRef
    sql: str | None = None
    engine: str | None = None
    limit: int = Field(25, ge=1, le=200)


@router.post("/data/preview")
def preview(body: PreviewIn, _p: dict[str, Any] = Depends(admin)):
    """Preview as user or group: the SQL the engine would really run for them, the policies that fired, and the rows they would get."""
    _split_fqn(body.fqn)
    ident = _identity_for(body.principal)
    inner = _raw_engine(body.engine)
    cat, schema, table = _split_fqn(body.fqn)
    original = body.sql.strip() if body.sql and body.sql.strip() else f'SELECT * FROM "{cat}"."{schema}"."{table}"'
    out: dict[str, Any] = {"principal": _identity_json(ident), "original_sql": original, "rewritten_sql": None, "applied": [], "denied": None,
                           "error": None, "columns": [], "rows": [], "truncated": False, "total_rows": None}
    try:
        planned = rewrite.plan(original, inner, inner.name, ident)
    except rewrite.DataPolicyDenied as e:
        out["denied"] = str(e)
        return out
    out["rewritten_sql"] = planned.sql
    out["applied"] = [{"fqn": e.fqn, "filters": e.filters, "masks": e.masks} for e in planned.effects]
    try:
        res = inner.execute(planned.sql, body.limit)
        out.update(columns=res.columns, rows=[[json_safe(v) for v in r] for r in res.rows], truncated=res.truncated)
        if not body.sql:
            out["total_rows"] = int(inner.execute(f'SELECT count(*) FROM "{cat}"."{schema}"."{table}"', 1).rows[0][0])
    except EngineError as e:
        out["error"] = str(e).splitlines()[0]
    return out


# ---------- governed tags ----------

@router.get("/data/tags", **paged("governed", ident=("key",)))
def governed_tags(_p: dict[str, Any] = Depends(current_principal)):
    return {"governed": store.list_governed_tags(), "keys_in_use": catalog_store.tag_keys()}


class GovernedTagIn(BaseModel):
    description: str = ""
    allowed_values: list[str] | None = None


@router.put("/data/tags/governed/{key}")
def save_governed_tag(key: str, body: GovernedTagIn, p: dict[str, Any] = Depends(admin)):
    key = key.strip()
    if not key:
        raise HTTPException(status_code=422, detail="the tag key is empty")
    allowed = sorted({v.strip() for v in body.allowed_values or [] if v.strip()}) or None
    saved = store.save_governed_tag(key, body.description.strip(), allowed)
    audit(p, "data_policy.tag.save", "tag", key, key, {"allowed_values": allowed})
    return saved


@router.delete("/data/tags/governed/{key}")
def delete_governed_tag(key: str, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        store.delete_governed_tag(key)
    audit(p, "data_policy.tag.delete", "tag", key, key)
    return {"ok": True}


class TagItemIn(BaseModel):
    key: str
    value: str = ""


class TagApplyIn(BaseModel):
    fqn: str
    column: str | None = None
    tags: list[TagItemIn]
    engine: str | None = None


@router.put("/data/tags")
def apply_tags(body: TagApplyIn, p: dict[str, Any] = Depends(admin)):
    """Replace the tags of a table or one of its columns, enforcing governed values."""
    cols = {c.lower(): c for c, _t in _columns(body.engine, body.fqn)}
    if body.column is not None and body.column.lower() not in cols:
        raise HTTPException(status_code=422, detail=f"column {body.column} does not exist on {body.fqn}")
    cleaned: dict[str, str] = {}
    for t in body.tags:
        if not t.key.strip():
            raise HTTPException(status_code=422, detail="tag keys cannot be empty")
        cleaned[t.key.strip()] = t.value.strip()
    dp.check_governed_values(cleaned)
    target = f"{body.fqn}#{cols[body.column.lower()]}" if body.column is not None else body.fqn
    catalog_store.set_tags(target, [{"key": k, "value": v} for k, v in cleaned.items()])
    dp.forget_tags()
    audit(p, "data_policy.tag.apply", "table", body.fqn, body.column or body.fqn, {"tags": cleaned})
    return {"fqn": body.fqn, "column": body.column, "tags": catalog_store.tags_for(target)}


# ---------- Postgres defence in depth ----------

def _pg_engine(name: str | None) -> Any:
    name = name or "postgres"
    if not name.startswith("postgres") or name not in engine_names():
        raise HTTPException(status_code=400, detail=f"{name} is not a PostgreSQL engine")
    return _raw_engine(name)


@router.get("/data/postgres-script")
def postgres_script(fqn: str, engine: str | None = None, revert: bool = False, p: dict[str, Any] = Depends(current_principal)):
    require_level(p, "table", fqn, "CAN_VIEW")
    inner = _pg_engine(engine)
    cols = [c for c, _t in _columns(inner.name, fqn)]
    return {"engine": inner.name, **pg.generate(fqn, cols, revert)}


class PostgresApplyIn(BaseModel):
    fqn: str
    engine: str | None = None
    revert: bool = False


@router.post("/data/postgres-apply")
def postgres_apply(body: PostgresApplyIn, p: dict[str, Any] = Depends(admin)):
    inner = _pg_engine(body.engine)
    cols = [c for c, _t in _columns(inner.name, body.fqn)]
    script = pg.generate(body.fqn, cols, body.revert)
    try:
        inner.execute(script["sql"], 1)
    except EngineError as e:
        audit(p, "data_policy.postgres.apply", "table", body.fqn, body.fqn, {"error": str(e), "revert": body.revert}, outcome="failed")
        raise HTTPException(status_code=400, detail=str(e)) from e
    audit(p, "data_policy.postgres.apply", "table", body.fqn, body.fqn, {"engine": inner.name, "revert": body.revert, "roles": script["roles"]})
    return {"ok": True, **script}


# ======================================================================== model and endpoint access rules

@router.get("/models/meta")
def models_meta(p: dict[str, Any] = Depends(current_principal)):
    return {"levels": dict(permissions.LEVELS), "principals": _principals(p)}


@router.get("/models/rules", **paged("rules", ident=("id",)))
def list_rules(kind: str | None = None, object: str | None = None, _p: dict[str, Any] = Depends(current_principal)):
    if kind and kind not in permissions.LEVELS:
        raise HTTPException(status_code=404, detail=f"unknown object kind {kind}")
    return {"rules": store.list_model_rules(kind, object)}


class RuleIn(BaseModel):
    kind: str
    object: str = Field(description="Object name, or * for every object of the kind")
    principal: PrincipalRef
    level: str
    effect: Literal["allow", "deny"]
    note: str = ""


@router.post("/models/rules", status_code=201)
def add_rule(body: RuleIn, p: dict[str, Any] = Depends(admin)):
    levels = permissions.LEVELS.get(body.kind)
    if levels is None:
        raise HTTPException(status_code=404, detail=f"unknown object kind {body.kind}")
    if body.level not in levels:
        raise HTTPException(status_code=422, detail=f"level must be one of {', '.join(levels)}")
    if body.principal.kind == "role":
        raise HTTPException(status_code=422, detail="access rules apply to users and groups")
    obj = body.object.strip()
    if not obj:
        raise HTTPException(status_code=422, detail="name the object, or use * for all")
    name = _ref_name(body.principal)
    with store_errors():
        rule = store.add_model_rule(body.kind, obj, body.principal.kind, body.principal.id, name, body.level, body.effect, body.note.strip(), p["username"])
    audit(p, "model_rule.create", body.kind, obj, obj, {"principal": name, "level": body.level, "effect": body.effect})
    return rule


@router.delete("/models/rules/{rid}")
def delete_rule(rid: str, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        gone = store.delete_model_rule(rid)
    audit(p, "model_rule.delete", gone["kind"], gone["object"], gone["object"], {"principal": gone["principal_name"], "effect": gone["effect"]})
    return {"ok": True}


class CheckIn(BaseModel):
    kind: str
    object: str
    principal: PrincipalRef
    level: str


@router.post("/models/check")
def check_access(body: CheckIn, _p: dict[str, Any] = Depends(current_principal)):
    """Who gets what: the outcome for one user or group at one level, and which ACL entry or rule decided it."""
    levels = permissions.LEVELS.get(body.kind)
    if levels is None or body.level not in levels:
        raise HTTPException(status_code=422, detail="unknown object kind or level")
    ref = body.principal
    if ref.kind == "role":
        raise HTTPException(status_code=422, detail="check a user or a group")
    with store_errors():
        if ref.kind == "user":
            decision = rbac.decide_object(settings_store.get_principal(ref.id, "user")["id"], body.kind, body.object, body.level)
        else:
            settings_store.get_group(ref.id)
            decision = rbac.decide_group_object(ref.id, body.kind, body.object, body.level)
    via = {"admin": "admin", "deny": "deny_rule", "acl": "acl", "rule": "allow_rule", "owner": "owner", "default": "open"}
    last = decision.steps[-1] if decision.steps else {"step": "none", "text": decision.reason}
    return {"allowed": decision.allowed, "via": via.get(last["step"], "none") if decision.allowed or last["step"] == "deny" else "none", "detail": last["text"]}
