# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 6, catalog and governance: schemas and tables, shared metastore, table grants, comments and tags, personal data scans, column masks, row filters, data
contracts, quality suites, anomaly monitors, glossary, domains, lineage, certification and erasure.

Checks read small stores and the engine's catalog metadata only (information_schema, never table data): counts and booleans, never contents. Actions call the same public
functions the feature routers call (`app/stores/*`, `app/quality/*`, `app/kg/build.py`), or the router's own save function where the router holds the validation
(`routers/policies.py`, `routers/contracts.py`, `routers/anomalies.py`), with the same object level guards.

Table based actions take `table` as `catalog.schema.table`, `schema.table` (the default catalog) and, where it says so, can create a small demo table named
`onboarding_demo.orders` first, so every step can be tried on an empty workspace."""
from __future__ import annotations

import importlib.util
import threading
from typing import Any

from fastapi import HTTPException

from app.auth import data_access, rbac
from app.engines import EngineError, get_engine
from app.governance import context as governance_context
from app.governance import data_policy
from app.governance.rewrite import DataPolicyDenied
from app.helpdocs import anchor
from app.lake import uc_server
from app.onboarding.items import governance as shared
from app.onboarding.model import Action, ActionResult, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.quality import common as qcommon
from app.quality import contracts as quality_contracts
from app.quality import pii as pii_scan
from app.quality import scheduler as quality_scheduler
from app.quality import suites as quality_suites
from app.quality.common import QualityError
from app.stores import anomalies as anomaly_store
from app.stores import catalog as catalog_store
from app.stores import contracts as contract_store
from app.stores import discover as discover_store
from app.stores import kg as kg_store
from app.stores import ml as ml_store
from app.stores import pii as pii_store
from app.stores import policies as policy_store
from app.stores import quality as quality_store
from app.stores import settings as settings_store

PHASE = "governance"
WRITE = ("catalog.write",)
DEMO_SCHEMA, DEMO_TABLE = "onboarding_demo", "orders"
DEMO_COLUMNS = (("id", "INTEGER NOT NULL"), ("status", "VARCHAR"), ("amount", "DOUBLE"))
DEMO_ROWS = "(1, 'new', 10.5), (2, 'paid', 20.0), (3, 'void', 0.0)"
DEMO_NAME = f"{DEMO_SCHEMA}.{DEMO_TABLE}"
DEFAULT_SCHEMAS = frozenset({"main", "public", "default"})
MAX_COMMENT, MAX_TAG_KEY, MAX_TAG_VALUE = 4096, 255, 1000
MAX_COLUMNS = 200
_SYSTEM_SCHEMAS = "('information_schema','pg_catalog','pg_toast')"
_HIDDEN_CATALOGS = {"duckdb": {"system", "temp"}}  # engine internal catalogs that hold no user data (the catalog page hides them too)
_COLUMN_TYPE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_ ,()[]<>:")
_PRIVILEGE_CHOICES = ("SELECT", "MODIFY", "USE CATALOG", "USE SCHEMA", "CREATE TABLE", "CREATE SCHEMA", "READ METADATA", "APPLY TAG", "MANAGE", "ALL PRIVILEGES")
_DAILY = "0 6 * * *"
_SCHEDULE_OPTIONS = (("", "Do not schedule"), (_DAILY, "Every day at 06:00 UTC"), ("0 6 * * 1", "Every Monday at 06:00 UTC"))
_TABLE_HELP = "catalog.schema.table, or schema.table in the default catalog."
_DEMO_FIELD = Field("create_demo_table", "Create a small demo table first", "toggle", default=False,
                    help=f"When the table does not exist and its name is {DEMO_NAME}, it is created with three rows so you can try this out.")


# ---------------------------------------------------------------------------------------------------------------------------------- profile rules


def _heavy(profile: dict[str, Any]) -> bool:
    """Governance heavy steps: the workspace chose governance, holds confidential or regulated data, or follows a compliance rule. Nothing known yet keeps them on."""
    goals, sensitivity, compliance = profile.get("goals") or [], profile.get("sensitivity"), profile.get("compliance") or []
    if not goals and not sensitivity and not compliance:
        return True
    return "governance" in goals or sensitivity in ("confidential", "regulated") or any(c != "none" for c in compliance)


def _data_trust(profile: dict[str, Any]) -> bool:
    """Quality checks, contracts and monitors also matter for BI and data engineering."""
    return _heavy(profile) or bool({"bi", "etl"} & set(profile.get("goals") or []))


# ---------------------------------------------------------------------------------------------------------------------------------- params


def _text(params: dict[str, Any], key: str, limit: int, label: str, *, required: bool = False, default: str = "") -> str:
    value = params.get(key, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise StepError(422, f"{label} must be text")
    value = value.strip()
    if required and not value:
        raise StepError(422, f"{label} is required")
    if len(value) > limit:
        raise StepError(422, f"{label} must be at most {limit} characters")
    return value


def _bool(params: dict[str, Any], key: str, default: bool = False) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise StepError(422, f"{key} must be true or false")
    return value


def _names(value: Any, label: str, limit: int = 50) -> list[str]:
    """A multiselect or comma separated list of names, order kept, duplicates dropped."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)) or any(not isinstance(v, str) for v in value):
        raise StepError(422, f"{label} must be a list of names")
    out = list(dict.fromkeys(v.strip() for v in value if v.strip()))
    if len(out) > limit:
        raise StepError(422, f"{label} can hold at most {limit} entries")
    return out


def _guard(call):
    """Run a router function or a store call and turn its refusal into the step error the onboarding router answers with."""
    try:
        return call()
    except HTTPException as e:
        raise StepError(e.status_code, str(e.detail)) from e
    except QualityError as e:
        raise StepError(e.status, str(e)) from e
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    except kg_store.GlossaryError as e:
        raise StepError(e.status, str(e)) from e
    except DataPolicyDenied as e:
        raise StepError(403, str(e), "forbidden") from e
    except EngineError as e:
        raise StepError(422, (str(e).splitlines() or ["The engine refused the statement."])[0]) from e
    except (FileExistsError, LookupError, ValueError) as e:
        raise StepError(409 if isinstance(e, FileExistsError) else 404 if isinstance(e, LookupError) else 422, str(e).strip("'\"")) from e


# ---------------------------------------------------------------------------------------------------------------------------------- catalog metadata


Inventory = dict[str, dict[str, dict[str, str]]]  # {catalog: {schema: {table: "table" | "view"}}}


def _inventory() -> Inventory:
    """Catalogs, schemas and tables of the default engine, from information_schema (metadata only), without the engine's own internal ones."""
    inner = get_engine().inner
    hidden = _HIDDEN_CATALOGS.get(inner.name, set())
    inv: Inventory = {}
    for cat, sch in inner.execute(f"select catalog_name, schema_name from information_schema.schemata where schema_name not in {_SYSTEM_SCHEMAS} order by 1, 2", 100000).rows:
        if cat not in hidden:
            inv.setdefault(cat, {}).setdefault(sch, {})
    for cat, sch, name, kind in inner.execute("select table_catalog, table_schema, table_name, table_type from information_schema.tables "
                                              f"where table_schema not in {_SYSTEM_SCHEMAS} order by 1, 2, 3", 1000000).rows:
        if cat not in hidden:
            inv.setdefault(cat, {}).setdefault(sch, {})[name] = "view" if "VIEW" in str(kind).upper() else "table"
    return inv


def _default_catalog(inv: Inventory) -> str:
    for cat in sorted(inv):
        if "main" in inv[cat]:
            return cat
    if inv:
        return sorted(inv)[0]
    raise StepError(409, "This workspace has no catalog yet.")


def _count_tables(inv: Inventory) -> int:
    return sum(len(tables) for schemas in inv.values() for tables in schemas.values())


def _all_fqns(inv: Inventory) -> list[str]:
    out: list[str] = []
    for cat, schemas in inv.items():
        out.append(cat)
        for sch, tables in schemas.items():
            out.append(f"{cat}.{sch}")
            out.extend(f"{cat}.{sch}.{t}" for t in tables)
    return out


def _parse_object(raw: str, inv: Inventory) -> tuple[str, str]:
    """(full name, kind) of a catalog, schema, table or view. `main` stands for a schema of the default catalog and `orders_schema.orders` for a table in it."""
    parts = [p.strip() for p in raw.strip().split(".")]
    if not 1 <= len(parts) <= 3 or not all(parts):
        raise StepError(422, "name an object as catalog, catalog.schema or catalog.schema.table")
    default = _default_catalog(inv) if inv else None
    if len(parts) == 1:
        if parts[0] in inv:
            return parts[0], "catalog"
        if default and parts[0] in inv[default]:
            return f"{default}.{parts[0]}", "schema"
    elif len(parts) == 2:
        if parts[0] in inv and parts[1] in inv[parts[0]]:
            return ".".join(parts), "schema"
        if default and parts[0] in inv[default] and parts[1] in inv[default][parts[0]]:
            return f"{default}.{parts[0]}.{parts[1]}", inv[default][parts[0]][parts[1]]
    else:
        kind = inv.get(parts[0], {}).get(parts[1], {}).get(parts[2])
        if kind:
            return ".".join(parts), kind
    raise StepError(404, f"{raw.strip()[:120]} does not exist")


def _table_fqn(raw: str, inv: Inventory) -> str:
    fqn, kind = _parse_object(raw, inv)
    if kind not in ("table", "view"):
        raise StepError(422, f"{raw.strip()[:120]} is not a table or view")
    return fqn


def _need(ctx: Ctx, kind: str, fqn: str, level: str) -> None:
    """The same object level check the catalog router makes: grants, owners, access lists and the table access mode, decided by the one resolver."""
    decision = rbac.decide_object(ctx.pid, "table" if kind == "view" else kind, fqn, level)
    if not decision.allowed:
        raise StepError(403, f"You need {level} on {fqn}.", "forbidden")


def _q(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _sql(statement: str):
    return _guard(lambda: get_engine().execute(statement, 1000))


def _object_name(name: str, what: str) -> str:
    """Schema and table names: any text the engine can quote, except what a dotted name or URL path cannot carry."""
    name = name.strip()
    if not name:
        raise StepError(422, f"{what} name is required")
    if len(name) > 255 or any(ch in "./\\" or ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise StepError(422, f"{what} names are at most 255 characters and cannot contain periods, slashes or control characters")
    return name


# ---------------------------------------------------------------------------------------------------------------------------------- schemas and tables


def _check_schemas() -> Any:
    inv = _inventory()
    own = [(c, s) for c, schemas in inv.items() for s in schemas if s not in DEFAULT_SCHEMAS]
    tables = _count_tables(inv)
    return check(item("schema", "A schema of your own", bool(own), plural(len(own), "schema") if own else "Only the default schema so far"),
                 item("table", "At least one table or view", tables > 0, plural(tables, "table or view") if tables else "No tables yet"))


def _make_schema(ctx: Ctx, catalog: str, name: str) -> bool:
    """Create the schema as the catalog router does (needs CAN_EDIT on the catalog); False when it exists."""
    inv = _inventory()
    if catalog not in inv:
        raise StepError(404, f"catalog {catalog} does not exist")
    _need(ctx, "catalog", catalog, "CAN_EDIT")
    if name in inv[catalog]:
        return False
    _sql(f"create schema {_q(catalog, name)}")
    fqn = f"{catalog}.{name}"
    catalog_store.set_owner_if_new(fqn, ctx.username)
    catalog_store.add_event(fqn, "CREATE SCHEMA", catalog_store.DEFAULT_OWNER)
    ctx.audit("onboarding.governance.schema_create", "schema", fqn, fqn, {"catalog": catalog})
    return True


def _create_schema(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    name = _object_name(_text(params, "name", 255, "name", required=True), "schema")
    inv = _inventory()
    catalog = _text(params, "catalog", 255, "catalog") or _default_catalog(inv)
    if _make_schema(ctx, catalog, name):
        return ActionResult(True, True, f"Schema {catalog}.{name} was created.", {"schema": f"{catalog}.{name}"})
    return ActionResult(True, False, f"Already there: schema {catalog}.{name}.", {"schema": f"{catalog}.{name}"})


def _undo_create_schema(ctx: Ctx, params: dict[str, Any]) -> None:
    inv = _inventory()
    catalog = _text(params, "catalog", 255, "catalog") or _default_catalog(inv)
    name = _text(params, "name", 255, "name", required=True)
    if name not in inv.get(catalog, {}):
        return
    _need(ctx, "schema", f"{catalog}.{name}", "CAN_MANAGE")
    _sql(f"drop schema {_q(catalog, name)}")
    catalog_store.forget(f"{catalog}.{name}")
    ml_store.delete_acl("schema", f"{catalog}.{name}")


def _parse_columns(raw: str) -> list[tuple[str, str]]:
    cols: list[tuple[str, str]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        name, _, ctype = line.partition(" ")
        name, ctype = name.strip(), ctype.strip()
        if not name or not ctype:
            raise StepError(422, "columns needs one column per line, written as: name TYPE")
        if not set(ctype) <= _COLUMN_TYPE_CHARS:
            raise StepError(422, "column types can contain letters, digits, spaces, commas and brackets only, for example VARCHAR(20) or DECIMAL(10,2)")
        cols.append((name, ctype))
    if not cols:
        raise StepError(422, "columns needs at least one column")
    if len(cols) > MAX_COLUMNS:
        raise StepError(422, f"columns can hold at most {MAX_COLUMNS} columns")
    if len({n for n, _ in cols}) != len(cols):
        raise StepError(422, "column names must be unique")
    return cols


def _make_table(ctx: Ctx, catalog: str, schema: str, name: str, cols: list[tuple[str, str]]) -> bool:
    """Create the schema when it is missing, then the table as the catalog router does; False when the table exists."""
    _make_schema(ctx, catalog, schema)
    inv = _inventory()
    _need(ctx, "schema", f"{catalog}.{schema}", "CAN_EDIT")
    if name in inv[catalog][schema]:
        return False
    _sql(f"create table {_q(catalog, schema, name)} ({', '.join(f'{_q(n)} {t}' for n, t in cols)})")
    fqn = f"{catalog}.{schema}.{name}"
    catalog_store.set_owner_if_new(fqn, ctx.username)
    catalog_store.add_event(fqn, "CREATE TABLE", catalog_store.DEFAULT_OWNER, f"{len(cols)} columns")
    ctx.audit("onboarding.governance.table_create", "table", fqn, fqn, {"columns": len(cols)})
    return True


def _split_schema(raw: str, inv: Inventory) -> tuple[str, str]:
    parts = [p.strip() for p in raw.split(".")]
    if len(parts) == 1 and parts[0]:
        return _default_catalog(inv), parts[0]
    if len(parts) == 2 and all(parts):
        return parts[0], parts[1]
    raise StepError(422, "schema must be a schema name, or catalog.schema")


def _create_table(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    inv = _inventory()
    catalog, schema = _split_schema(_text(params, "schema", 600, "schema", required=True), inv)
    name = _object_name(_text(params, "name", 255, "name", required=True), "table")
    cols = _parse_columns(_text(params, "columns", 20000, "columns", required=True))
    fqn = f"{catalog}.{schema}.{name}"
    if _make_table(ctx, catalog, schema, name, cols):
        return ActionResult(True, True, f"Table {fqn} was created.", {"table": fqn})
    return ActionResult(True, False, f"Already there: table {fqn}.", {"table": fqn})


def _undo_create_table(ctx: Ctx, params: dict[str, Any]) -> None:
    inv = _inventory()
    catalog, schema = _split_schema(_text(params, "schema", 600, "schema", required=True), inv)
    name = _text(params, "name", 255, "name", required=True)
    if name not in inv.get(catalog, {}).get(schema, {}):
        return
    fqn = f"{catalog}.{schema}.{name}"
    _need(ctx, "table", fqn, "CAN_MANAGE")
    _sql(f"drop table {_q(catalog, schema, name)}")
    catalog_store.add_event(fqn, "DROP TABLE", catalog_store.DEFAULT_OWNER)
    catalog_store.forget(fqn)
    ml_store.delete_acl("table", fqn)


def _make_demo_table(ctx: Ctx, catalog: str) -> str:
    """The small demo table (three rows), created through the same paths as any table."""
    if _make_table(ctx, catalog, DEMO_SCHEMA, DEMO_TABLE, list(DEMO_COLUMNS)):
        _sql(f"insert into {_q(catalog, DEMO_SCHEMA, DEMO_TABLE)} values {DEMO_ROWS}")
    return f"{catalog}.{DEMO_SCHEMA}.{DEMO_TABLE}"


def _the_table(ctx: Ctx, params: dict[str, Any]) -> str:
    """The table a table based action works on, after the object level checks are left to the caller. Creates the demo table when asked and when it is named so."""
    raw = _text(params, "table", 600, "table", required=True)
    create = _bool(params, "create_demo_table")
    inv = _inventory()
    try:
        return _table_fqn(raw, inv)
    except StepError as e:
        if e.status != 404 or not create:
            raise
    catalog = _default_catalog(inv)
    if raw.lower() not in {DEMO_NAME, f"{catalog}.{DEMO_NAME}".lower()}:
        raise StepError(404, f"{raw[:120]} does not exist. The demo table can only be created under the name {DEMO_NAME}.")
    return _make_demo_table(ctx, catalog)


# ---------------------------------------------------------------------------------------------------------------------------------- shared metastore


def _check_metastore() -> Any:
    meta = uc_server.attached()
    return check(item("attached", "This workspace uses a shared metastore", meta is not None,
                      f"Attached to {meta['name']}" if meta else "Not attached: it keeps its own catalogs"))


# ---------------------------------------------------------------------------------------------------------------------------------- table access


def _check_table_access() -> Any:
    mode = data_access.mode()
    grants = len(catalog_store.all_grants())
    return check(item("mode", "Tables need a grant, an owner or an admin", mode == "grants",
                      "Grants mode" if mode == "grants" else "Open mode: every reader sees every table nobody restricted"),
                 item("grants", "Access has been granted to someone", grants > 0, plural(grants, "grant") if grants else "No grants yet"))


def _principal_names() -> set[str]:
    """Every active user and service principal name and every group name: who a grant may name."""
    people = {p["username"] for kind in ("user", "service_principal") for p in settings_store.list_principals(kind) if p["active"]}
    return people | {g["name"] for g in settings_store.list_groups()}


def _grant(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers import catalog as catalog_router  # local: the privilege lists of each object kind live with the catalog router

    ctx.require(*WRITE)
    inv = _inventory()
    fqn, kind = _parse_object(_text(params, "object", 600, "object", required=True), inv)
    principals = _names(params.get("principal"), "principal", 20)
    privileges = _names(params.get("privileges"), "privileges", 20)
    if not principals or not privileges:
        raise StepError(422, "at least one principal and one privilege are required")
    allowed = catalog_router.PRIVILEGES[kind]
    bad = [p for p in privileges if p not in allowed]
    if bad:
        raise StepError(422, f"{', '.join(bad)} cannot be granted on a {kind}")
    known = _principal_names() | {data_access.ALL_USERS}
    unknown = [p for p in principals if p not in known]
    if unknown:
        raise StepError(422, f"{', '.join(unknown)[:200]} is not a user, service principal or group in this workspace")
    if get_engine().inner.name == "uc" and uc_server.attached():
        raise StepError(409, "This workspace uses a shared metastore: grant on the Permissions tab of the object, where its own rules apply.")
    _need(ctx, kind, fqn, "CAN_MANAGE")
    held = {(g["principal"], g["privilege"]) for g in catalog_store.grants_for(fqn)}
    added = 0
    for principal in principals:
        missing = [p for p in privileges if (principal, p) not in held]
        if missing:
            catalog_store.add_grants(fqn, principal, missing)
            added += len(missing)
    if not added:
        return ActionResult(True, False, f"Already granted on {fqn}.")
    catalog_store.add_event(fqn, "GRANT", catalog_store.DEFAULT_OWNER, f"{', '.join(privileges)} to {', '.join(principals)}")
    ctx.audit("onboarding.governance.grant", kind, fqn, fqn, {"principals": principals, "privileges": privileges})
    return ActionResult(True, True, f"Granted {', '.join(privileges)} on {fqn} to {', '.join(principals)}.", {"object": fqn, "grants": added})


def _undo_grant(ctx: Ctx, params: dict[str, Any]) -> None:
    inv = _inventory()
    fqn, kind = _parse_object(_text(params, "object", 600, "object", required=True), inv)
    _need(ctx, kind, fqn, "CAN_MANAGE")
    for principal in _names(params.get("principal"), "principal", 20):
        for privilege in _names(params.get("privileges"), "privileges", 20):
            catalog_store.remove_grant(fqn, principal, privilege)


# ---------------------------------------------------------------------------------------------------------------------------------- comments and tags


def _check_tags() -> Any:
    inv = _inventory()
    commented = len(catalog_store.comments_under(_all_fqns(inv)))
    tagged = len(catalog_store.all_tags()) + len({(t, c) for t, c, _k, _v in catalog_store.all_column_tags()})
    governed = len(policy_store.list_governed_tags())
    return check(item("comments", "Something has a description", commented > 0, plural(commented, "description") if commented else "No descriptions yet"),
                 item("tags", "Something is tagged", tagged > 0, plural(tagged, "tagged object or column", "tagged objects or columns") if tagged else "No tags yet"),
                 note=f"Governed tags that limit tag values: {governed}." if governed else "")


def _describe(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    inv = _inventory()
    fqn, kind = _parse_object(_text(params, "object", 600, "object", required=True), inv)
    text = _text(params, "text", MAX_COMMENT, "text", required=True)
    _need(ctx, kind, fqn, "CAN_EDIT")
    if catalog_store.comments_for(fqn).get("", "").strip() == text:
        return ActionResult(True, False, f"Already described: {fqn}.")
    catalog_store.set_comment(fqn, "", text)
    ctx.audit("onboarding.governance.describe", kind, fqn, fqn, {"length": len(text)})
    return ActionResult(True, True, f"Saved the description of {fqn}.", {"object": fqn})


def _undo_describe(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn, kind = _parse_object(_text(params, "object", 600, "object", required=True), _inventory())
    _need(ctx, kind, fqn, "CAN_EDIT")
    catalog_store.set_comment(fqn, "", "")


def _tag(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    inv = _inventory()
    fqn, kind = _parse_object(_text(params, "object", 600, "object", required=True), inv)
    key = _text(params, "key", MAX_TAG_KEY, "key", required=True)
    value = _text(params, "value", MAX_TAG_VALUE, "value")
    _need(ctx, kind, fqn, "CAN_EDIT")
    current = {t["key"]: t["value"] for t in catalog_store.tags_for(fqn)}
    if current.get(key) == value:
        return ActionResult(True, False, f"Already tagged: {fqn} has {key}.")
    _guard(lambda: data_policy.check_governed_values({key: value}))
    current[key] = value  # the catalog replaces every tag of an object on write, so the others are kept
    catalog_store.set_tags(fqn, [{"key": k, "value": v} for k, v in current.items()])
    data_policy.forget_tags()
    ctx.audit("onboarding.governance.tag", kind, fqn, fqn, {"key": key})
    return ActionResult(True, True, f"Tagged {fqn} with {key}.", {"object": fqn})


def _undo_tag(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn, kind = _parse_object(_text(params, "object", 600, "object", required=True), _inventory())
    _need(ctx, kind, fqn, "CAN_EDIT")
    key = _text(params, "key", MAX_TAG_KEY, "key", required=True)
    rest = [t for t in catalog_store.tags_for(fqn) if t["key"] != key]
    catalog_store.set_tags(fqn, rest)
    data_policy.forget_tags()


def _governed_tag(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    key = _text(params, "key", MAX_TAG_KEY, "key", required=True)
    allowed = sorted(_names(params.get("values"), "values", 100))
    if not allowed:
        raise StepError(422, "values needs at least one allowed value")
    existing = policy_store.governed_tag(key)
    if existing and existing["allowed_values"] == allowed:
        return ActionResult(True, False, f"Already governed: {key}.")
    policy_store.save_governed_tag(key, _text(params, "description", 500, "description"), allowed)
    ctx.audit("onboarding.governance.governed_tag", "tag", key, key, {"allowed_values": allowed})
    return ActionResult(True, True, f"The tag {key} now accepts only: {', '.join(allowed)}.", {"key": key})


def _undo_governed_tag(ctx: Ctx, params: dict[str, Any]) -> None:
    try:
        policy_store.delete_governed_tag(_text(params, "key", MAX_TAG_KEY, "key", required=True))
    except settings_store.NotFound:
        pass


# ---------------------------------------------------------------------------------------------------------------------------------- personal data


def _scanner_ready() -> bool:
    """The scanner needs Presidio and the spaCy model; both are looked up without importing them."""
    return importlib.util.find_spec("presidio_analyzer") is not None and importlib.util.find_spec("en_core_web_sm") is not None


def _pii_columns() -> list[tuple[str, str, str]]:
    return [(t, c, k) for t, c, k, _v in catalog_store.all_column_tags() if k.startswith("pii.")]


def _check_pii() -> Any:
    inv = _inventory()
    tables = _count_tables(inv)
    scanned = pii_store.latest_classified()
    found = sum(int(r["classified"] or 0) for r in scanned)
    tagged = len(_pii_columns())
    ready = _scanner_ready()
    scan_item = item("scanned", "Tables have been scanned for personal data", bool(scanned),
                     plural(len(scanned), "table") + " scanned" if scanned else ("No tables to scan yet" if tables == 0 else "No scans yet"))
    tag_item = item("tagged", "Personal data columns carry a tag", tagged > 0 or (bool(scanned) and found == 0),
                    plural(tagged, "tagged column") if tagged else ("No personal data was found" if scanned and found == 0 else "Nothing tagged yet"))
    if not ready and not scanned:
        return check(scan_item, tag_item, needs_input=True, note="The scanner needs the spaCy model en_core_web_sm and Presidio on the server. Install them, then scan.")
    return check(scan_item, tag_item)


def _test_scanner(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    if _scanner_ready():
        return ActionResult(True, False, "The scanner is ready: Presidio and the language model are installed.")
    return ActionResult(False, False, "The scanner is not ready: Presidio or the language model en_core_web_sm is missing on the server.")


def _scan_table(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    _need(ctx, "table", fqn, "CAN_READ")
    if pii_store.running_scan(fqn) is not None:
        return ActionResult(True, False, f"A scan of {fqn} is already running.")
    if pii_store.latest_scan(fqn) is not None and not _bool(params, "rescan"):
        return ActionResult(True, False, f"Already scanned: {fqn}. Switch on rescan to scan again.")
    if not _scanner_ready():
        raise StepError(409, "The scanner is not ready: Presidio or the language model en_core_web_sm is missing on the server.")
    saved = pii_store.get_config(fqn) or {}
    settings = pii_scan.normalize({k: saved[k] for k in ("entities", "threshold", "sample_size", "ratio", "max_columns") if k in saved})
    engine = saved.get("engine") or None
    scan_id = _guard(lambda: pii_scan.start(fqn, engine, settings, "manual", ctx.username))
    threading.Thread(target=governance_context.thread_target(pii_scan.run), args=(scan_id, fqn, engine, settings), daemon=True, name=f"pii-scan-{scan_id}").start()
    ctx.audit("onboarding.governance.pii_scan", "table", fqn, fqn, {"scan_id": scan_id, "entities": settings["entities"], "sample_size": settings["sample_size"]})
    return ActionResult(True, True, f"Scanning {fqn} in the background. Come back in a moment and check the findings.", {"scan_id": scan_id})


def _schedule_scan(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    fqn = _the_table(ctx, params)
    _need(ctx, "table", fqn, "CAN_EDIT")
    cron = " ".join(_text(params, "cron", 100, "cron", default="0 3 * * *").split())
    timezone = _text(params, "timezone", 100, "timezone", default="UTC") or "UTC"
    if not cron:
        raise StepError(422, "cron is required, for example 0 3 * * *")
    try:
        quality_scheduler.validate(cron, timezone)
    except ValueError as e:
        raise StepError(422, f"schedule: {e}") from e
    saved = pii_store.get_config(fqn)
    if saved and saved["cron"] == cron and saved["timezone"] == timezone and saved["enabled"]:
        return ActionResult(True, False, f"Already scheduled: {fqn}.")
    base = {k: saved[k] for k in ("entities", "threshold", "sample_size", "ratio", "max_columns") if saved and k in saved}
    settings = _guard(lambda: pii_scan.normalize(base))
    now = qcommon.now_ms()
    pii_store.save_config(fqn, {**settings, "engine": (saved or {}).get("engine", ""), "cron": cron, "timezone": timezone, "enabled": True,
                                "owner": qcommon.owner_of(fqn) or ctx.username, "next_run_at": pii_scan.next_run(cron, timezone, True, now)}, now)
    ctx.audit("onboarding.governance.pii_schedule", "table", fqn, fqn, {"cron": cron, "timezone": timezone})
    return ActionResult(True, True, f"{fqn} will be scanned on schedule {cron} ({timezone}).", {"table": fqn})


def _undo_schedule_scan(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    _need(ctx, "table", fqn, "CAN_EDIT")
    pii_store.delete_config(fqn)


def _apply_pii_tags(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    _need(ctx, "table", fqn, "CAN_EDIT")
    scan = pii_store.latest_scan(fqn)
    if scan is None:
        raise StepError(409, f"{fqn} has no finished scan yet. Scan it first.")
    columns = [t["column"] for t in pii_scan.suggestions(fqn, scan)["tags"] if not t["applied"]]
    if not columns:
        return ActionResult(True, False, f"Already tagged: nothing new to tag on {fqn}.")
    applied = _guard(lambda: pii_scan.apply_tags(fqn, scan, list(dict.fromkeys(columns))))
    ctx.audit("onboarding.governance.pii_tags", "table", fqn, fqn, {"scan_id": scan["id"], "columns": [a["column"] for a in applied]})
    return ActionResult(True, True, f"Tagged {plural(len(applied), 'column')} on {fqn} from the latest scan.", {"columns": len(applied)})


# ---------------------------------------------------------------------------------------------------------------------------------- masks and row filters


def _check_masks() -> Any:
    masks = [m for m in policy_store.list_column_masks() if m["enabled"]]
    by_tag = [m for m in masks if m["target"] == "tag"]
    items = [item("masks", "A column mask is in place", bool(masks), f"{plural(len(masks), 'mask')} ({len(by_tag)} by tag)" if masks else "No masks yet")]
    tags_in_use = sorted({k for _t, _c, k in _pii_columns()})
    if tags_in_use:
        covered = {m["tag_key"] for m in by_tag if not m["tag_value"]}
        open_tags = [k for k in tags_in_use if k not in covered]
        items.append(item("covered", "Personal data tags are masked", not open_tags,
                          "Every tag in use has a mask" if not open_tags else f"{plural(len(open_tags), 'tag')} in use without a mask"))
    return check(*items)


def _mask_pii(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    categories = []
    for raw in _names(params.get("categories"), "categories", 30):
        key = shared.category_key(raw)
        if key is None:
            raise StepError(422, f"categories: {raw[:60]} is not a personal data category the scanner tags")
        categories.append(key)
    if not categories:
        raise StepError(422, "categories needs at least one category")
    style = _text(params, "style", 20, "style", default="partial") or "partial"
    kind = shared.STYLE_KIND.get(style)
    if kind is None:
        raise StepError(422, "style must be partial, hash, redact or nullify")
    ids = shared.create_tag_masks([(c, kind) for c in dict.fromkeys(categories)], ctx.username)
    if not ids:
        return ActionResult(True, False, "Already masked: every chosen category has a mask.")
    ctx.audit("onboarding.governance.mask_tags", "tag", None, None, {"categories": categories, "mask": kind, "policies": len(ids)})
    return ActionResult(True, True, f"Created {plural(len(ids), 'mask')}. Each applies to every column carrying its tag, administrators excepted.", {"masks": len(ids)})


def _undo_mask_pii(ctx: Ctx, params: dict[str, Any]) -> None:
    wanted = {shared.MASK_PREFIX + c for c in (shared.category_key(r) for r in _names(params.get("categories"), "categories", 30)) if c}
    shared.delete_masks([m["id"] for m in policy_store.list_column_masks() if m["target"] == "tag" and m["name"] in wanted])


_PLAIN_CONDITION = {"mode": "exempt", "groups": [], "roles": [], "users": [], "admins_exempt": True}


def _mask_column(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers import policies as policies_router  # local: the router holds the mask validation and its test query

    ctx.require("admin.manage")
    fqn = _the_table(ctx, params)
    column = _text(params, "column", 255, "column", required=True)
    kind = _text(params, "kind", 20, "kind", default="partial") or "partial"
    if kind not in ("hash", "redact", "partial", "email", "nullify"):
        raise StepError(422, "kind must be hash, redact, partial, email or nullify")
    name = _text(params, "name", 80, "name", default=f"Mask {column}") or f"Mask {column}"
    for m in policy_store.list_column_masks(fqn):
        if m["target"] == "column" and m["column"].lower() == column.lower() and m["enabled"]:
            return ActionResult(True, False, f"Already masked: {column} on {fqn}.")
    body = policies_router.ColumnMaskIn(name=name, target="column", fqn=fqn, column=column, mask=policies_router.MaskIn(kind=kind),
                                        condition=policies_router.ConditionIn(**_PLAIN_CONDITION), description="Made by the setup companion. Administrators are exempt.")
    _guard(lambda: policies_router._save_mask(None, body, ctx.principal))  # saves and audits like the policies route
    return ActionResult(True, True, f"{column} on {fqn} is now masked for everyone except administrators.", {"table": fqn})


def _undo_mask_column(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    column = _text(params, "column", 255, "column", required=True).lower()
    for m in policy_store.list_column_masks(fqn):
        if m["target"] == "column" and m["column"].lower() == column:
            policy_store.delete_column_mask(m["id"])


def _check_row_filters() -> Any:
    filters = [f for f in policy_store.list_row_filters() if f["enabled"]]
    return check(item("filters", "A row filter is in place", bool(filters), plural(len(filters), "row filter") if filters else "No row filters yet"))


def _add_row_filter(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers import policies as policies_router

    ctx.require("admin.manage")
    fqn = _the_table(ctx, params)
    predicate = _text(params, "predicate", 2000, "predicate", required=True)
    name = _text(params, "name", 80, "name", default="Row filter") or "Row filter"
    group = _text(params, "group", 200, "group")
    for f in policy_store.list_row_filters(fqn):
        if f["name"] == name:
            return ActionResult(True, False, f"Already there: the row filter {name} on {fqn}.")
    condition = {"mode": "apply_to", "groups": [group], "roles": [], "users": [], "admins_exempt": True} if group else _PLAIN_CONDITION
    body = policies_router.RowFilterIn(name=name, fqn=fqn, predicate=predicate, description="Made by the setup companion. Administrators are exempt.",
                                       condition=policies_router.ConditionIn(**condition))
    _guard(lambda: policies_router._save_filter(None, body, ctx.principal))  # saves and audits like the policies route
    return ActionResult(True, True, f"Row filter {name} now limits the rows of {fqn}.", {"table": fqn})


def _undo_row_filter(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    name = _text(params, "name", 80, "name", default="Row filter") or "Row filter"
    for f in policy_store.list_row_filters(fqn):
        if f["name"] == name:
            policy_store.delete_row_filter(f["id"])


# ---------------------------------------------------------------------------------------------------------------------------------- contracts


def _check_contracts() -> Any:
    rows = contract_store.list_contracts()
    active = sum(1 for c in rows if c["status"] == "active")
    return check(item("contracts", "A table has a data contract", bool(rows), f"{plural(len(rows), 'contract')}, {active} active" if rows else "No contracts yet"))


def _create_contract(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers import contracts as contracts_router

    ctx.require(*WRITE)
    fqn = _the_table(ctx, params)
    _need(ctx, "table", fqn, "CAN_EDIT")
    eng = _guard(lambda: qcommon.engine())
    if contract_store.get_by_table(eng.name, fqn):
        return ActionResult(True, False, f"Already there: {fqn} has a contract.")
    _need(ctx, "table", fqn, "CAN_READ")
    draft = _guard(lambda: quality_contracts.propose(eng, fqn))
    body = contracts_router.ContractCreate.model_validate({
        "table": fqn, "schema": draft["schema"], "description": draft["description"], "owner": draft["owner"] or ctx.username, "status": "active",
        "schedule": quality_contracts.DEFAULT_SCHEDULE, "timezone": "UTC", "change_note": "Made by the setup companion from the live schema."})
    _guard(lambda: contracts_router.create_contract(body, p=ctx.principal))  # creates and audits like the contracts route
    return ActionResult(True, True, f"{fqn} now has an active contract made from its live schema.", {"table": fqn})


def _undo_contract(ctx: Ctx, params: dict[str, Any]) -> None:
    from app.routers import contracts as contracts_router

    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    found = contract_store.get_by_table(get_engine().inner.name, fqn)
    if found:
        _guard(lambda: contracts_router.delete_contract(found["id"], p=ctx.principal))


# ---------------------------------------------------------------------------------------------------------------------------------- quality suites


def _check_quality() -> Any:
    suites = quality_store.list_suites()
    latest = quality_store.latest_runs()
    failing = sum(1 for s in suites if (latest.get(s["id"]) or {}).get("status") in quality_suites.FAILING)
    detail = f"{plural(len(suites), 'suite')}" + (f", {failing} failing now" if failing else "")
    return check(item("suites", "A table has a quality suite", bool(suites), detail if suites else "No suites yet"))


def _starter_checks(cols: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = [{"type": "row_count_between", "params": {"min": 1}, "description": "The table is not empty"}]
    checks += [{"type": "not_null", "column": c["name"], "description": f"{c['name']} has no empty values"} for c in cols if not c["nullable"]][:10]
    return checks


def _create_suite(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    fqn = _the_table(ctx, params)
    name = _text(params, "name", 120, "name", default="Starter checks") or "Starter checks"
    cron = _text(params, "schedule", 100, "schedule", default=_DAILY)
    _need(ctx, "table", fqn, "CAN_EDIT")
    eng = _guard(lambda: qcommon.engine())
    if any(s["name"] == name for s in quality_store.list_suites(fqn, eng.name)):
        return ActionResult(True, False, f"Already there: the suite {name} on {fqn}.")
    cols = _guard(lambda: qcommon.require_columns(eng, fqn))
    values = {"name": name, "description": "Made by the setup companion: the table is not empty, and required columns have values.", "table_fqn": fqn,
              "expectations": _starter_checks(cols), "cron": cron or None, "timezone": "UTC", "notify": True}
    suite = _guard(lambda: quality_suites.create(values, ctx.principal))
    ctx.audit("onboarding.governance.suite_create", "quality_suite", suite["id"], suite["name"],
              {"table": fqn, "expectations": len(suite["expectations"]), "scheduled": bool(suite["cron"])})
    return ActionResult(True, True, f"Created the suite {name} on {fqn} with {plural(len(suite['expectations']), 'check')}.", {"suite": suite["id"]})


def _undo_suite(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    name = _text(params, "name", 120, "name", default="Starter checks") or "Starter checks"
    _need(ctx, "table", fqn, "CAN_EDIT")
    for s in quality_store.list_suites(fqn):
        if s["name"] == name:
            quality_store.delete_suite(s["id"])


# ---------------------------------------------------------------------------------------------------------------------------------- anomalies


def _check_anomalies() -> Any:
    monitors = anomaly_store.list_monitors()
    on = sum(1 for m in monitors if m["enabled"])
    return check(item("monitors", "A table has an anomaly monitor", on > 0, f"{plural(len(monitors), 'monitor')}, {on} on" if monitors else "No monitors yet"))


def _create_monitor(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers import anomalies as anomalies_router

    ctx.require(*WRITE)
    fqn = _the_table(ctx, params)
    _need(ctx, "table", fqn, "CAN_EDIT")
    if anomaly_store.list_monitors(fqn):
        return ActionResult(True, False, f"Already there: {fqn} has a monitor.")
    body = anomalies_router.MonitorIn(table=fqn)
    _guard(lambda: anomalies_router.create_monitor(body, p=ctx.principal))  # creates and audits like the anomalies route
    return ActionResult(True, True, f"{fqn} is now watched every hour for unusual changes.", {"table": fqn})


def _undo_monitor(ctx: Ctx, params: dict[str, Any]) -> None:
    from app.routers import anomalies as anomalies_router

    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    for m in anomaly_store.list_monitors(fqn):
        _guard(lambda m=m: anomalies_router.delete_monitor(m["id"], p=ctx.principal))


# ---------------------------------------------------------------------------------------------------------------------------------- glossary and domains


def _check_glossary() -> Any:
    terms = kg_store.list_terms()
    approved = sum(1 for t in terms if t["status"] == "approved")
    return check(item("terms", "The glossary has a term", bool(terms), f"{plural(len(terms), 'term')}, {approved} approved" if terms else "No terms yet"))


def _add_term(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    name = _text(params, "name", 120, "name", required=True)
    definition = _text(params, "definition", 4000, "definition")
    status = _text(params, "status", 20, "status", default="approved") or "approved"
    if status not in kg_store.STATUSES:
        raise StepError(422, "status must be draft or approved")
    if any(t["name"].lower() == name.lower() for t in kg_store.list_terms()):
        return ActionResult(True, False, f"Already there: the term {name}.")
    term = _guard(lambda: kg_store.create_term(name=name, definition=definition, synonyms=[], owner=ctx.username, status=status, parent_id=None, actor=ctx.username))
    ctx.audit("onboarding.governance.term_create", "glossary_term", term["id"], term["name"], {"status": term["status"]})
    return ActionResult(True, True, f"Added the term {name}.", {"term": term["id"]})


def _undo_add_term(ctx: Ctx, params: dict[str, Any]) -> None:
    name = _text(params, "name", 120, "name", required=True).lower()
    for t in kg_store.list_terms():
        if t["name"].lower() == name:
            kg_store.delete_term(t["id"])


def _check_domains() -> Any:
    domains = discover_store.list_domains()
    return check(item("domains", "A data domain exists", bool(domains), plural(len(domains), "domain") if domains else "No domains yet"))


def _add_domain(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE, "sql.execute")
    name = shared.domain_name(_text(params, "name", 200, "name", required=True))
    if not name:
        raise StepError(422, "name is required, without double quotes")
    description = _text(params, "description", 500, "description")
    if any(d["name"].lower() == name.lower() for d in discover_store.list_domains()):
        return ActionResult(True, False, f"Already there: the domain {name}.")
    domain = _guard(lambda: shared.create_domain(name, description, ctx.username))
    ctx.audit("onboarding.governance.domain_create", "domain", domain["id"], domain["name"])
    return ActionResult(True, True, f"Added the domain {name}.", {"domain": domain["id"]})


def _undo_add_domain(ctx: Ctx, params: dict[str, Any]) -> None:
    name = shared.domain_name(params.get("name")).lower()
    for d in discover_store.list_domains():
        if d["name"].lower() == name:
            discover_store.delete_domain(d["id"])


# ---------------------------------------------------------------------------------------------------------------------------------- lineage and the graph


def _check_lineage() -> Any:
    from app.kg import build  # local: the graph builder pulls in every collector

    last = kg_store.last_build()
    built = last is not None and last["status"] in ("success", "partial")
    minutes = build.interval_minutes()
    return check(item("built", "The knowledge graph has been built", built, f"{plural(last['nodes'], 'node')}, {plural(last['edges'], 'link')}" if built and last else "Not built yet"),
                 item("refresh", "The graph refreshes on its own", minutes > 0, f"Every {minutes} minutes" if minutes > 0 else "Scheduled refresh is off"))


def _build_graph(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.kg import build

    ctx.require(*WRITE)
    last = kg_store.last_build()
    if last is not None and last["status"] in ("success", "partial"):
        return ActionResult(True, False, "Already built. Use Refresh on the Knowledge Graph page to rebuild it.")
    try:
        build.start("onboarding", ctx.username)
    except build.Busy:
        return ActionResult(True, False, "A build is already running.")
    ctx.audit("onboarding.governance.graph_build", "knowledge_graph")
    return ActionResult(True, True, "Building the knowledge graph in the background. Lineage uses the same tables.")


def _set_refresh(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.kg import build

    ctx.require("admin.manage")
    raw = params.get("minutes")
    try:
        minutes = int(str(raw).strip())
    except ValueError as e:
        raise StepError(422, "minutes must be one of " + ", ".join(map(str, build.INTERVALS))) from e
    if minutes not in build.INTERVALS:
        raise StepError(422, "minutes must be one of " + ", ".join(map(str, build.INTERVALS)))
    if build.interval_minutes() == minutes:
        return ActionResult(True, False, f"Already refreshing every {minutes} minutes." if minutes else "Scheduled refresh is already off.")
    before = build.interval_minutes()
    build.set_interval(minutes)
    ctx.audit("onboarding.governance.graph_schedule", "knowledge_graph", None, None, {"interval_minutes": {"from": before, "to": minutes}})
    return ActionResult(True, True, f"The graph now refreshes every {minutes} minutes." if minutes else "Scheduled refresh is off.")


def _undo_set_refresh(ctx: Ctx, params: dict[str, Any]) -> None:
    from app.kg import build

    build.set_interval(build.DEFAULT_INTERVAL_MINUTES)


# ---------------------------------------------------------------------------------------------------------------------------------- certification and erasure


def _check_certification() -> Any:
    found = discover_store.search(q="", filters={"certified": True}, sort="name", limit=1, offset=0)["total"]
    return check(item("certified", "A table or other asset is certified", found > 0, plural(found, "certified asset") if found else "Nothing certified yet"))


def _certify(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.routers import discover as discover_router  # local: the router builds the Discover index

    ctx.require(*WRITE, "sql.execute")
    fqn = _the_table(ctx, params)
    _need(ctx, "table", fqn, "CAN_VIEW")
    kind = _parse_object(fqn, _inventory())[1]
    asset_id = f"{kind}:{fqn}"
    asset = discover_store.get_asset(asset_id)
    if asset is None:
        discover_router.reindex()  # the index is built on demand, as the router does before it reads
        asset = discover_store.get_asset(asset_id)
    if asset is None:
        raise StepError(404, f"{fqn} is not in the Discover index yet. Open Discover once and try again.")
    if asset["certification"]:
        return ActionResult(True, False, f"Already certified: {fqn}.")
    note = _text(params, "note", 500, "note")
    discover_store.certify(asset_id, ctx.username, note)
    ctx.audit("onboarding.governance.certify", "asset", asset_id, asset["name"], {"note": note})
    return ActionResult(True, True, f"{fqn} is now certified.", {"asset": asset_id})


def _undo_certify(ctx: Ctx, params: dict[str, Any]) -> None:
    fqn = _table_fqn(_text(params, "table", 600, "table", required=True), _inventory())
    kind = _parse_object(fqn, _inventory())[1]
    discover_store.uncertify(f"{kind}:{fqn}", ctx.username, "")


def _check_erasure() -> Any:
    certs = pii_store.list_certificates(1000)
    return check(item("certificates", "A personal data erasure has been done and recorded", bool(certs),
                      plural(len(certs), "certificate") if certs else "No erasures recorded"))


# ---------------------------------------------------------------------------------------------------------------------------------- steps

_CAT_DOCS = "catalog"
_GOV_DOC = "governance"
_DQ_DOC = "data-quality"
_KG_DOC = "knowledge-graph"
_TABLE_FIELDS = (Field("table", "Table", "text", required=True, help=_TABLE_HELP), _DEMO_FIELD)
_DEMO_EXAMPLE = {"table": DEMO_NAME, "create_demo_table": True}

STEPS: tuple[Step, ...] = (
    Step(
        id="governance.schemas", phase=PHASE, title="Organize data into schemas and tables",
        why="Schemas group related tables, like folders. A tidy catalog makes access rules, owners and documentation simple to put in place.",
        how=("Open the catalog and look at the default schema.", "Create a schema for each area of your business, for example sales or finance.",
             "Create or load the tables of that area into its schema."),
        check=_check_schemas, where=Where("/catalog", "nav:/catalog"),
        actions=(
            Action("create_schema", "Create a schema", "form", _create_schema, WRITE, fields=(
                Field("name", "Schema name", "text", required=True, help="Letters, digits and underscores, for example sales."),
                Field("catalog", "Catalog", "text", help="Leave empty for the default catalog.")),
                    description="Creates an empty schema in the default catalog and makes you its owner.", example={"name": DEMO_SCHEMA}, undo=_undo_create_schema),
            Action("create_table", "Create a table", "form", _create_table, WRITE, fields=(
                Field("schema", "Schema", "text", required=True, help="A schema name, or catalog.schema. A missing schema is created first."),
                Field("name", "Table name", "text", required=True),
                Field("columns", "Columns", "multiline", required=True, default="id INTEGER\nname VARCHAR", help="One column per line: name TYPE, for example amount DECIMAL(10,2).")),
                   description="Creates an empty table and makes you its owner.",
                   example={"schema": DEMO_SCHEMA, "name": DEMO_TABLE, "columns": "id INTEGER\nstatus VARCHAR\namount DOUBLE"}, undo=_undo_create_table),
            Action("open", "Open the catalog", "link", href="/catalog", description="Browse catalogs, schemas and tables.")),
        permissions=WRITE, docs=(Doc(_CAT_DOCS, "Browsing the catalog", anchor("Browsing the catalog")),), learn=("explore-catalog",), minutes=3),
    Step(
        id="governance.metastore", phase=PHASE, title="Attach a shared metastore",
        why="A shared Unity Catalog metastore lets several workspaces use the same catalogs, tables and grants. Skip this when one workspace is enough.",
        how=("Open the account console and go to Metastores.", "Create a metastore, or pick an existing one.", "Attach this workspace to it."),
        check=_check_metastore, where=Where("/account/metastores", None),
        actions=(Action("open", "Open metastores", "link", href="/account/metastores", description="Create a metastore and attach this workspace in the account console."),),
        permissions=("account.admin",), optional=True, docs=(Doc(_CAT_DOCS, "Unity Catalog (OSS)", anchor("Unity Catalog (OSS)")),), minutes=4),
    Step(
        id="governance.table_access", phase=PHASE, title="Decide who can read which tables",
        why="Grants say who may read and change each catalog, schema and table. Without a grant, only owners and admins can read in grants mode.",
        how=("Open a table, schema or catalog and go to its Permissions tab.", "Grant SELECT to the people or groups who should read it.",
             "Grant to account users only for data that every signed-in person may read."),
        check=_check_table_access, where=Where("/catalog", "nav:/catalog"),
        actions=(
            Action("grant", "Grant access", "form", _grant, WRITE, fields=(
                Field("object", "Catalog, schema or table", "text", required=True, help="For example sales, or warehouse.sales.orders. A single name means a schema of the default catalog."),
                Field("principal", "Who", "text", required=True, default="account users", help="A user, a group or a service principal. account users means every signed-in person."),
                Field("privileges", "Privileges", "multiselect", tuple((p, p) for p in _PRIVILEGE_CHOICES), True, ["SELECT"])),
                   description="Grants the chosen privileges on the object. They reach everything inside it.",
                   confirm="This lets the chosen people read what the object holds, including everything inside it.",
                   example={"object": "main", "principal": data_access.ALL_USERS, "privileges": ["SELECT"]}, undo=_undo_grant),
            Action("open", "Open the catalog", "link", href="/catalog", description="Use the Permissions tab of any object to see and change who has access.")),
        permissions=WRITE, docs=(Doc(_GOV_DOC, "Table access mode: open or grants", anchor("Table access mode: open or grants")),
                                 Doc(_CAT_DOCS, "Permissions and owners", anchor("Permissions and owners"))), minutes=4),
    Step(
        id="governance.tags", phase=PHASE, title="Describe and tag your data",
        why="Descriptions tell people what a table means. Tags mark data for rules, such as masks and search filters.",
        how=("Open a table and write a short description on the Overview tab.", "Add tags such as domain or data_class.", "Restrict a tag to allowed values when people should not invent their own."),
        check=_check_tags, where=Where("/catalog", "nav:/catalog"),
        actions=(
            Action("describe", "Describe an object", "form", _describe, WRITE, fields=(
                Field("object", "Catalog, schema or table", "text", required=True, help="A single name means a schema of the default catalog."),
                Field("text", "Description", "multiline", required=True)),
                   description="Saves the description shown on the object's page.",
                   example={"object": "main", "text": "The default schema."}, undo=_undo_describe),
            Action("tag", "Tag an object", "form", _tag, WRITE, fields=(
                Field("object", "Catalog, schema or table", "text", required=True, help="A single name means a schema of the default catalog."),
                Field("key", "Tag", "text", required=True, help="For example data_class."),
                Field("value", "Value", "text", help="For example internal. Leave empty for a plain label.")),
                   description="Adds the tag to the object and keeps its other tags.",
                   example={"object": "main", "key": "onboarding", "value": "example"}, undo=_undo_tag),
            Action("governed_tag", "Restrict a tag to allowed values", "form", _governed_tag, ("admin.manage",), fields=(
                Field("key", "Tag", "text", required=True), Field("values", "Allowed values", "text", required=True, help="Separated by commas."),
                Field("description", "Description", "text")),
                   description="From now on the tag accepts only these values, everywhere.",
                   example={"key": "onboarding_class", "values": "public, internal, confidential"}, undo=_undo_governed_tag),
            Action("open", "Open the catalog", "link", href="/catalog", description="Edit descriptions and tags on the Overview tab.")),
        permissions=WRITE, optional=True, docs=(Doc(_CAT_DOCS, "Tags, comments and governed tags", anchor("Tags, comments and governed tags")),),
        learn=("explore-catalog",), minutes=3),
    Step(
        id="governance.pii", phase=PHASE, title="Find personal data",
        why="A scan finds columns that hold emails, phone numbers, card numbers and similar data. Tagging them lets masks and AI rules protect them.",
        how=("Scan the tables that may hold personal data.", "Review the findings: names and places can be false hits.",
             "Apply the suggested tags to the real hits.", "Put the tables on a schedule so new columns are found."),
        check=_check_pii, where=Where("/quality/pii", "nav:/quality"),
        actions=(
            Action("test", "Check that the scanner is ready", "test", _test_scanner, WRITE, writes=False,
                   description="Looks for Presidio and the language model on the server. Nothing is scanned."),
            Action("scan", "Scan a table", "form", _scan_table, WRITE, fields=(
                Field("table", "Table", "text", required=True, help=_TABLE_HELP),
                Field("rescan", "Scan again if it was scanned before", "toggle", default=False)),
                   description="Samples text columns as you, in the background. Only counts and column names are kept, never the values."),
            Action("apply_tags", "Tag the columns found", "form", _apply_pii_tags, WRITE, fields=(Field("table", "Table", "text", required=True, help=_TABLE_HELP),),
                   description="Writes the suggested pii tags for the columns of the latest scan and keeps their other tags."),
            Action("schedule", "Scan on a schedule", "form", _schedule_scan, WRITE, fields=(
                *_TABLE_FIELDS, Field("cron", "When", "text", default="0 3 * * *", help="A cron schedule. The default is every night at 03:00."),
                Field("timezone", "Time zone", "text", default="UTC")),
                   description="Rescans the table on the schedule and tells you when something new appears.",
                   example={**_DEMO_EXAMPLE, "cron": "0 3 * * *"}, undo=_undo_schedule_scan),
            Action("open", "Open sensitive data", "link", href="/quality/pii", description="See every scan, finding and schedule.")),
        permissions=WRITE, applies=_heavy, docs=(Doc(_DQ_DOC, "Sensitive data and erasure", anchor("Sensitive data and erasure")),), minutes=5),
    Step(
        id="governance.column_masks", phase=PHASE, title="Mask personal data columns",
        why="A mask shows a safe version of a value, such as j***@example.com, to people who do not need the real one. A mask on a tag protects every column that carries it.",
        how=("Open the Policies tab of a table to mask one column.", "Or create masks for the personal data tags once, here.",
             "Preview as another person to check what they see."),
        check=_check_masks, where=Where("/catalog", "nav:/catalog"),
        actions=(
            Action("mask_pii", "Mask personal data tags", "form", _mask_pii, ("admin.manage",), fields=(
                Field("categories", "Personal data", "multiselect", shared.category_options(), True, ["email"]),
                Field("style", "How to mask", "select", (("partial", "Keep the first character"), ("hash", "Replace with a hash"),
                                                         ("redact", "Replace with fixed text"), ("nullify", "Replace with empty")), False, "partial")),
                   description="Creates a mask on each chosen pii tag. It applies to every column that carries the tag, now or later. Administrators are exempt.",
                   confirm="Everyone except administrators will see masked values in every column that carries these tags.",
                   example={"categories": ["email"], "style": "partial"}, undo=_undo_mask_pii),
            Action("mask_column", "Mask one column", "form", _mask_column, ("admin.manage",), fields=(
                *_TABLE_FIELDS, Field("column", "Column", "text", required=True),
                Field("kind", "How to mask", "select", (("partial", "Keep the first character"), ("hash", "Replace with a hash"), ("redact", "Replace with fixed text"),
                                                        ("email", "Keep the domain of an email"), ("nullify", "Replace with empty")), False, "partial"),
                Field("name", "Name", "text")),
                   description="Masks the column for everyone except administrators.",
                   confirm="Everyone except administrators will see masked values in this column.",
                   example={**_DEMO_EXAMPLE, "column": "status", "kind": "redact"}, undo=_undo_mask_column),
            Action("open", "Open the catalog", "link", href="/catalog", description="Use the Policies tab of a table to see masks and preview as someone else.")),
        permissions=("admin.manage",), applies=_heavy, docs=(Doc(_GOV_DOC, "Data policies: row filters and column masks", anchor("Data policies: row filters and column masks")),),
        minutes=4),
    Step(
        id="governance.row_filters", phase=PHASE, title="Limit which rows people see",
        why="A row filter hides rows from people who should not see them, for example other regions' sales. It applies in every way of running SQL.",
        how=("Open the Policies tab of a table.", "Write the condition a row must meet to be visible.", "Choose who it applies to, and preview as that person."),
        check=_check_row_filters, where=Where("/catalog", "nav:/catalog"),
        actions=(
            Action("add", "Add a row filter", "form", _add_row_filter, ("admin.manage",), fields=(
                *_TABLE_FIELDS, Field("predicate", "Rows that stay visible", "text", required=True, help="A SQL condition, for example region = 'EU'."),
                Field("group", "Apply to the group", "text", help="Leave empty to apply to everyone except administrators."),
                Field("name", "Name", "text", default="Row filter")),
                   description="Hides the rows that do not meet the condition. Administrators are exempt.",
                   confirm="People the filter applies to will no longer see rows that do not meet the condition.",
                   example={**_DEMO_EXAMPLE, "predicate": "id > 0", "name": "Onboarding example"}, undo=_undo_row_filter),
            Action("open", "Open the catalog", "link", href="/catalog", description="Use the Policies tab of a table to see row filters and preview as someone else.")),
        permissions=("admin.manage",), applies=_heavy, optional=True,
        docs=(Doc(_GOV_DOC, "Data policies: row filters and column masks", anchor("Data policies: row filters and column masks")),), minutes=4),
    Step(
        id="governance.contracts", phase=PHASE, title="Write a data contract",
        why="A contract states what a table promises: its columns, types and freshness. Checks tell you when a change breaks the promise before readers notice.",
        how=("Open Contracts and pick an important table.", "Start from its live schema and add checks.", "Activate it so it is checked every day."),
        check=_check_contracts, where=Where("/quality/contracts", "nav:/quality"),
        actions=(
            Action("create", "Create a contract", "form", _create_contract, WRITE, fields=_TABLE_FIELDS,
                   description="Creates an active contract from the table's live schema, checked every day at 06:00 UTC.", example=_DEMO_EXAMPLE, undo=_undo_contract),
            Action("open", "Open contracts", "link", href="/quality/contracts", description="Edit contracts, add checks and see the history.")),
        permissions=WRITE, applies=_data_trust, optional=True, docs=(Doc(_DQ_DOC, "Contracts", anchor("Contracts")),), minutes=4),
    Step(
        id="governance.quality", phase=PHASE, title="Set up data quality checks",
        why="Quality checks catch empty tables, missing values and odd data early, and tell you when they fail.",
        how=("Open Data Quality and pick a table that matters.", "Start with the basics: the table is not empty and key columns have values.",
             "Run it on a schedule and choose who hears about failures."),
        check=_check_quality, where=Where("/quality", "nav:/quality"),
        actions=(
            Action("create_suite", "Create a starter suite", "form", _create_suite, WRITE, fields=(
                *_TABLE_FIELDS, Field("name", "Suite name", "text", default="Starter checks"),
                Field("schedule", "Run", "select", _SCHEDULE_OPTIONS, False, _DAILY)),
                   description="Checks that the table is not empty and that its required columns have values. Add more checks on the Data Quality page.",
                   example=_DEMO_EXAMPLE, undo=_undo_suite),
            Action("open", "Open data quality", "link", href="/quality", description="Add checks, run suites and see trends.")),
        permissions=WRITE, applies=_data_trust, docs=(Doc(_DQ_DOC, "Checks (expectation suites)", anchor("Checks (expectation suites)")),), minutes=4),
    Step(
        id="governance.anomalies", phase=PHASE, title="Watch tables for unusual changes",
        why="A monitor learns what normal looks like for a table, such as its row count, and tells you when it suddenly changes.",
        how=("Open Anomalies and add a monitor for a table that updates often.", "Keep the defaults to start.", "Acknowledge or mute alerts as they come in."),
        check=_check_anomalies, where=Where("/quality/anomalies", "nav:/quality"),
        actions=(
            Action("create_monitor", "Add a monitor", "form", _create_monitor, WRITE, fields=_TABLE_FIELDS,
                   description="Collects the table's metrics every hour and flags unusual values after enough history.", example=_DEMO_EXAMPLE, undo=_undo_monitor),
            Action("open", "Open anomalies", "link", href="/quality/anomalies", description="See monitors and the anomalies they found.")),
        permissions=WRITE, applies=_data_trust, optional=True, docs=(Doc(_DQ_DOC, "Anomalies", anchor("Anomalies")),), minutes=3),
    Step(
        id="governance.glossary", phase=PHASE, title="Define your business terms",
        why="A glossary gives every word your business uses one agreed meaning, and links it to the tables and columns that carry it.",
        how=("Open the Knowledge Graph and go to Glossary.", "Add the terms people argue about, such as customer or active user.", "Link each term to its tables and columns."),
        check=_check_glossary, where=Where("/graph", "nav:/graph"),
        actions=(
            Action("add_term", "Add a term", "form", _add_term, WRITE, fields=(
                Field("name", "Term", "text", required=True), Field("definition", "Definition", "multiline"),
                Field("status", "Status", "select", (("approved", "Approved"), ("draft", "Draft")), False, "approved")),
                   description="Adds the term to the glossary.", example={"name": "Onboarding example term", "definition": "A term made while trying the setup companion."},
                   undo=_undo_add_term),
            Action("open", "Open the glossary", "link", href="/graph?tab=glossary", description="Edit terms and link them to data.")),
        permissions=WRITE, applies=_heavy, docs=(Doc(_KG_DOC, "Glossary", anchor("Glossary")),), minutes=3),
    Step(
        id="governance.domains", phase=PHASE, title="Group data into domains",
        why="Domains group data by business area, such as sales or finance, so people find the right data and know who looks after it.",
        how=("Open Discover and go to Domains.", "Create a domain for each business area.", "Assign tables to the domain, or let a tag do it."),
        check=_check_domains, where=Where("/discover/domains", "nav:/discover"),
        actions=(
            Action("add_domain", "Add a domain", "form", _add_domain, WRITE, fields=(
                Field("name", "Name", "text", required=True), Field("description", "Description", "multiline")),
                   description="Creates the domain. Assign tables to it on the Domains page.",
                   example={"name": "Onboarding example domain", "description": "A domain made while trying the setup companion."}, undo=_undo_add_domain),
            Action("open", "Open domains", "link", href="/discover/domains", description="Create domains and assign data to them.")),
        permissions=WRITE, applies=_heavy, minutes=3),
    Step(
        id="governance.lineage", phase=PHASE, title="Build the lineage and knowledge graph",
        why="Lineage shows where a table comes from and what depends on it, so you can see what a change would break.",
        how=("Build the knowledge graph once.", "Open Lineage and follow a table up and down.", "Keep the scheduled refresh on."),
        check=_check_lineage, where=Where("/lineage", "nav:/lineage"),
        actions=(
            Action("build", "Build the graph now", "apply", _build_graph, WRITE, description="Collects tables, queries, jobs and dashboards into the graph in the background."),
            Action("refresh", "Set how often it refreshes", "form", _set_refresh, ("admin.manage",), fields=(
                Field("minutes", "Refresh", "select", (("0", "Off"), ("15", "Every 15 minutes"), ("60", "Every hour"), ("360", "Every 6 hours"), ("1440", "Every day")),
                      True, "360"),),
                   description="Changes how often the graph is rebuilt on its own.", example={"minutes": "0"}, undo=_undo_set_refresh),
            Action("open", "Open lineage", "link", href="/lineage", description="Follow a table up to its sources and down to what reads it.")),
        permissions=WRITE, applies=_data_trust, docs=(Doc(_KG_DOC, "Lineage", anchor("Lineage")), Doc(_KG_DOC, "Refreshing the graph", anchor("Refreshing the graph"))),
        minutes=3),
    Step(
        id="governance.certification", phase=PHASE, title="Certify trusted tables",
        why="A certification badge tells people which tables are reviewed and safe to build on.",
        how=("Open Discover and find a table you have reviewed.", "Certify it with a short note.", "Ask people to prefer certified tables."),
        check=_check_certification, where=Where("/discover", "nav:/discover"),
        actions=(
            Action("certify", "Certify a table", "form", _certify, (*WRITE, "sql.execute"), fields=(
                *_TABLE_FIELDS, Field("note", "Note", "text", help="Why it is trusted.")),
                   description="Marks the table as certified in Discover.", example=_DEMO_EXAMPLE, undo=_undo_certify),
            Action("open", "Open Discover", "link", href="/discover", description="Find assets and certify them.")),
        permissions=(*WRITE, "sql.execute"), applies=_heavy, optional=True, minutes=2),
    Step(
        id="governance.erasure", phase=PHASE, title="Know how to erase a person's data",
        why="Privacy laws let people ask you to erase their data. An erasure finds their rows, removes them and leaves a certificate you can show.",
        how=("Open Erasure and map the columns that hold a person's identifier.", "Preview how many rows match, then run the erasure.", "Keep the certificate."),
        check=_check_erasure, where=Where("/quality/erasure", "nav:/quality"),
        actions=(Action("open", "Open erasure", "link", href="/quality/erasure", description="Plan, preview and run an erasure. Erasing needs the erase permission."),),
        permissions=("pii.erase",), applies=_heavy, optional=True, docs=(Doc(_DQ_DOC, "Sensitive data and erasure", anchor("Sensitive data and erasure")),), minutes=4),
)
