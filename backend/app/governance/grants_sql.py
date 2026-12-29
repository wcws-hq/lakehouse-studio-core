# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""GRANT, REVOKE, SHOW GRANTS and ALTER ... OWNER TO in the SQL editor, notebooks, jobs and every other place that runs SQL.

The engines have no such statements (DuckDB answers a parser error), and Databricks people expect them. Each one calls the function the Permissions tab calls
(`routers/catalog.py`: `grant_privileges`, `revoke_privileges`, `transfer_owner`, `grants_get`), so the person needs what the tab needs: ownership, MANAGE or a workspace
administrator to change grants (Databricks: "the owner of the object, the owner of the catalog or schema that contains it, a user with MANAGE, or a metastore admin"),
and the same rules decide who may be named, which privileges a kind of object has and what a repeat does (nothing). SHOW GRANTS returns Databricks' columns
(`principal`, `actionType`, `objectType`, `objectKey`), the grants on the object and the ones it inherits, in full for owners and holders of MANAGE or READ METADATA and
only the caller's own for anyone else.

Only catalogs, schemas, tables, views, volumes and functions are securable objects here. Metastore-level objects (shares, recipients, external locations ...) are
managed in their own pages and named in the error. A statement that is not one of these forms is not handled (`None`).
"""
import re
from typing import Any

from fastapi import HTTPException

from app.engines.base import EngineError, QueryResult

_PART = r"(?:`(?:[^`]|``)+`|\"(?:[^\"]|\"\")+\"|[A-Za-z0-9_\-]+)"
_NAME = rf"{_PART}(?:\.{_PART}){{0,2}}"
_WHO = r"(?:`(?:[^`]|``)+`|\"(?:[^\"]|\"\")+\"|'(?:[^']|'')+'|[^\s,;`\"']+)"
_KIND = r"(catalog|schema|database|table|view|volume|function)"
_FLAGS = re.I | re.S
_END = r"\s*;?\s*$"

_GRANT = re.compile(rf"^\s*grant\s+(.+?)\s+on\s+(?:{_KIND}\s+)?({_NAME})\s+to\s+({_WHO}){_END}", _FLAGS)
_REVOKE = re.compile(rf"^\s*revoke\s+(.+?)\s+on\s+(?:{_KIND}\s+)?({_NAME})\s+from\s+({_WHO}){_END}", _FLAGS)
_SHOW = re.compile(rf"^\s*show\s+grants?\s+(?:({_WHO})\s+)?on\s+(?:{_KIND}\s+)?({_NAME}){_END}", _FLAGS)
_OWNER = re.compile(rf"^\s*alter\s+{_KIND}\s+({_NAME})\s+owner\s+to\s+({_WHO}){_END}", _FLAGS)
_START = re.compile(r"^\s*(grant|revoke|show\s+grants?|alter\s+\w+\s+\S+\s+owner\s+to)\b", re.I)
_OTHER = re.compile(r"\bon\s+(metastore|share|recipient|provider|connection|external\s+location|storage\s+credential|service\s+credential|clean\s+room|any\s+file|anonymous\s+function|catalog\s+share)\b", re.I)


def _unquote(part: str) -> str:
    if part[:1] == "`":
        return part[1:-1].replace("``", "`")
    if part[:1] in "\"'":
        return part[1:-1].replace(part[:1] * 2, part[:1])
    return part


def _parts(text: str) -> list[str]:
    return [_unquote(m) for m in re.findall(_PART, text)]


def _fail(e: HTTPException) -> EngineError:
    from app.governance.rewrite import DataPolicyDenied
    detail = e.detail if isinstance(e.detail, str) else str(e.detail)
    return DataPolicyDenied(detail) if e.status_code == 403 else EngineError(detail)


def statement(text: str, engine: str | None, principal: dict[str, Any] | None = None) -> QueryResult | None:
    """Run `text` when it is GRANT, REVOKE, SHOW GRANTS or ALTER ... OWNER TO on a catalog, schema, table, view, volume or function; None for any other statement."""
    if not _START.match(text):
        return None
    other = _OTHER.search(text)
    if other:
        raise EngineError(f"privileges on {other.group(1).lower()} objects are not managed with SQL here; use their page under Catalog")
    from app.env import runtime as env_runtime
    from app.governance.context import current_principal
    from app.routers import catalog
    reading = text.lstrip()[:4].lower() == "show"
    if not reading and (blocked := env_runtime.sql_block_reason(text)):
        raise EngineError(blocked)
    p = principal or current_principal()
    if not p.get("id"):
        from app.governance.rewrite import DataPolicyDenied
        raise DataPolicyDenied("sign in to change or show privileges")
    try:
        eng = catalog._engine(engine)
        if (m := _SHOW.match(text)) and reading:
            return _show(catalog, eng, p, m.group(2), m.group(3), m.group(1))
        if m := _GRANT.match(text):
            return _change(catalog, eng, p, m.group(2), m.group(3), [x for x in m.group(1).split(",")], m.group(4), grant=True)
        if m := _REVOKE.match(text):
            return _change(catalog, eng, p, m.group(2), m.group(3), [x for x in m.group(1).split(",")], m.group(4), grant=False)
        if m := _OWNER.match(text):
            return _owner(catalog, eng, p, m.group(1), m.group(2), m.group(3))
    except HTTPException as e:
        raise _fail(e) from e
    raise EngineError("this statement is not valid. Use GRANT privilege[, ...] ON [CATALOG | SCHEMA | TABLE | VIEW | VOLUME | FUNCTION] name TO principal, "
                      "REVOKE ... FROM principal, SHOW GRANTS [principal] ON object or ALTER object name OWNER TO principal")


def _resolve(catalog: Any, eng: Any, keyword: str | None, name: str) -> tuple[str, str]:
    """(fqn, kind) of the object the statement names: missing leading parts come from the engine's current catalog and schema, the spelling from the catalog itself."""
    from app.governance import rewrite
    inner = getattr(eng, "inner", eng)
    parts = _parts(name)
    wanted = {"database": "schema"}.get((keyword or "table").lower(), (keyword or "table").lower())
    size = {"catalog": 1, "schema": 2}.get(wanted, 3)
    if len(parts) > size:
        raise EngineError(f"{name} has too many parts for a {wanted}")
    missing = size - len(parts)
    if missing:
        dialect = rewrite.dialect_for(inner.name)
        found = rewrite._defaults(inner, dialect) if dialect else rewrite.Defaults(None, [], set())
        lead = [found.catalog, found.schemas[0] if found.schemas else None][:missing]
        if None in lead or len(lead) < missing:
            raise EngineError(f"{name} needs its catalog and schema spelled out: there is no current catalog or schema")
        parts = [*lead, *parts]
    kind, resolved = catalog._depth_kind(eng, ".".join(parts))  # 404 for what does not exist or what the caller may not see
    family = {"view": "table"}
    if family.get(kind, kind) != family.get(wanted, wanted):
        raise EngineError(f"{'.'.join(resolved)} is a {kind}, not a {wanted}")
    return ".".join(resolved), kind


def _change(catalog: Any, eng: Any, p: dict, keyword: str | None, name: str, privileges: list[str], who: str, *, grant: bool) -> QueryResult:
    fqn, kind = _resolve(catalog, eng, keyword, name)
    catalog._require_manage(eng, fqn, p)
    wanted = [re.sub(r"\s+", " ", x.strip()).upper() for x in privileges if x.strip()]
    wanted = ["ALL PRIVILEGES" if x == "ALL" else x for x in wanted]
    principal = _unquote(who.strip())
    if grant:
        catalog.grant_privileges(p, eng, fqn, kind, [principal], wanted)
    else:
        catalog.revoke_privileges(p, eng, fqn, kind, [(principal, x) for x in wanted])
    return QueryResult([], [], False)


def _show(catalog: Any, eng: Any, p: dict, keyword: str | None, name: str, who: str | None) -> QueryResult:
    fqn, kind = _resolve(catalog, eng, keyword, name)
    shown = catalog.grants_get(fqn, eng.name, p)
    principal = _unquote(who) if who else None
    if principal and shown["own_only"] and principal.lower() not in {p["username"].lower(), *(g.lower() for g in catalog.rbac.group_names(p["id"]))}:
        from app.governance.rewrite import DataPolicyDenied
        raise DataPolicyDenied(f"you can see only your own grants on {fqn}: showing another principal's needs ownership, MANAGE or READ METADATA on it")
    rows = [[g["principal"], g["privilege"], _object_type(g["object"], kind, fqn), g["object"]]
            for g in shown["grants"] if not principal or g["principal"].lower() == principal.lower()]
    return QueryResult(["principal", "actionType", "objectType", "objectKey"], rows, False)


def _object_type(obj: str, kind: str, fqn: str) -> str:
    """The Databricks object type of what a grant was made on: the statement's own object, or the catalog or schema above it."""
    if obj == fqn:
        return {"catalog": "CATALOG", "schema": "SCHEMA", "view": "TABLE"}.get(kind, kind.upper())
    return ("CATALOG", "SCHEMA")[obj.count(".")]


def _owner(catalog: Any, eng: Any, p: dict, keyword: str, name: str, who: str) -> QueryResult:
    fqn, kind = _resolve(catalog, eng, keyword, name)
    catalog._require_manage(eng, fqn, p)
    catalog.transfer_owner(p, eng, fqn, kind, _unquote(who.strip()))
    return QueryResult([], [], False)
