# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SCIM 2.0 core, shared by the workspace API (`routers/scim.py`, `/api/2.0/preview/scim/v2`) and the account API (`account/api_scim.py`,
`/api/2.1/accounts/{account_id}/scim/v2` and `/api/2.0/accounts/{account_id}/scim/v2`).

Everything that is the same at both levels lives here: the media type and error bodies, request parsing, the filter language, paging, sorting, `attributes` and
`excludedAttributes`, PATCH operations, and the Users, ServicePrincipals and Groups handlers. What differs is a `Backend`: who may read or write, where the records are
read from, which write functions run (the settings pages for a workspace, the account console for the account, each with its own guards and audit trail) and
the attributes that exist at that level (entitlements in a workspace, the `account_admin` role in the account). The handlers hold no rules of their own about who
may do what.

Shapes follow Databricks (https://docs.databricks.com/api/workspace/users, .../groups, .../serviceprincipals and the account twins): `schemas`, `ListResponse` with
`startIndex` (1 based), `count`, `itemsPerPage`, `totalResults`, filters with `eq`, `ne`, `co`, `sw` (and `ew`) joined by `and` and `or`, `sortBy`, `sortOrder`,
`attributes`, `excludedAttributes`, PATCH `Operations` with `add`, `remove` and `replace`, DELETE answering 204, and errors as
`{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "detail": ..., "status": "409"}` (status as text, `scimType` where SCIM names one).
"""
import functools
import json
import re
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from app.auth.application_id import application_id
from app.pagination_routes import bounded
from app.stores import account as account_store
from app.stores import settings as store

USER, GROUP, SERVICE_PRINCIPAL = ("urn:ietf:params:scim:schemas:core:2.0:User", "urn:ietf:params:scim:schemas:core:2.0:Group",
                                  "urn:ietf:params:scim:schemas:core:2.0:ServicePrincipal")
LIST, PATCH_OP, ERROR = ("urn:ietf:params:scim:api:messages:2.0:ListResponse", "urn:ietf:params:scim:api:messages:2.0:PatchOp", "urn:ietf:params:scim:api:messages:2.0:Error")
MAX_CONDITIONS = 200  # Databricks refuses a filter with more nodes (INVALID_FILTER)
MAX_FILTER = 4000


class Scim(JSONResponse):
    media_type = "application/scim+json"


class ScimError(Exception):
    def __init__(self, status: int, detail: str, scim_type: str | None = None) -> None:
        super().__init__(detail)
        self.status, self.detail, self.scim_type = status, detail, scim_type


def _fail(status: int, detail: str, scim_type: str | None = None) -> Scim:
    body: dict[str, Any] = {"schemas": [ERROR]}
    if scim_type:
        body["scimType"] = scim_type
    return Scim({**body, "detail": detail, "status": str(status)}, status_code=status)


def _type_for(status: int, detail: str) -> str | None:
    if status == 409 and "already exists" in detail:
        return "uniqueness"
    return "invalidValue" if status == 400 else None


def scim(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Every failure of a handler is answered in the SCIM error shape (store errors, guards, HTTP errors raised by the shared functions)."""
    @functools.wraps(fn)
    async def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except ScimError as e:
            return _fail(e.status, e.detail, e.scim_type)
        except HTTPException as e:
            detail = e.detail if isinstance(e.detail, str) else "The request failed."
            return _fail(e.status_code, detail, _type_for(e.status_code, detail))
        except (store.StoreError, account_store.StoreError) as e:
            status = 400 if e.status == 422 else e.status  # the account store answers 422 where the identity store answers 400
            return _fail(status, str(e), _type_for(status, str(e)))
    return run


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise ScimError(400, "Request is unparsable, syntactically incorrect, or violates schema.", "invalidSyntax")
    schemas = body.get("schemas")
    if schemas is not None and not (isinstance(schemas, list) and all(isinstance(s, str) for s in schemas)):
        raise ScimError(400, "schemas must be a list of strings.", "invalidSyntax")
    return body


# ---------------------------------------------------------------------------------------------------------------------------------- the level

class Backend:
    """What a SCIM level supplies. The workspace level is `routers/scim.py` `Workspace`, the account level `account/api_scim.py` `Account`."""

    max_count = 100  # the most a page may hold
    default_count = 100  # the page size when `count` is not sent
    person_attributes: frozenset[str] = frozenset()  # lower case names of the User and ServicePrincipal attributes this level adds (a PATCH on them is `patch_attribute`)
    group_attributes: frozenset[str] = frozenset()  # lower case names of the Group attributes this level adds (a PATCH on them is `group_patch_attribute`)
    group_ignored: frozenset[str] = frozenset()  # attributes of a Group that a PATCH may carry empty (or remove) without it meaning anything

    # ---- who may
    def enter(self, request: Request, p: dict[str, Any]) -> None:
        """First thing every handler does: refuse a request that is not for this level (wrong account id, no standing). Raises `ScimError`."""

    def read(self, p: dict[str, Any]) -> None:
        raise NotImplementedError

    def write(self, p: dict[str, Any]) -> None:
        raise NotImplementedError

    def read_person(self, p: dict[str, Any], pid: str) -> None:
        """Reading one user or service principal."""
        self.read(p)

    def read_group(self, p: dict[str, Any], gid: str) -> None:
        self.read(p)

    def edit_members(self, p: dict[str, Any], gid: str) -> None:
        """Whoever may not change the members of this group is refused here, before anything says whether the group exists."""
        self.write(p)

    # ---- reading
    def principals(self, kind: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def principal(self, pid: str, kind: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def groups(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def group(self, gid: str) -> dict[str, Any]:
        raise NotImplementedError

    def attributes_of(self, n: dict[str, Any]) -> dict[str, Any]:
        """The attributes this level adds to a user or service principal resource."""
        return {}

    # ---- the attributes this level adds to people
    def body_extras(self, kind: str, current: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any]:
        """Checks the level's own attributes in a POST or PUT body (`current` is the person a PUT replaces) and returns the changes they ask for."""
        return {}

    def patch_attribute(self, kind: str, current: dict[str, Any], op: str, attr: str, flt: str | None, value: Any, extra: dict[str, Any]) -> dict[str, Any]:
        """One PATCH operation on an attribute of `person_attributes`; returns the changes it asks for. `extra` is what the operations before it asked for (a later operation
        builds on an earlier one)."""
        raise NotImplementedError

    def extra_changes(self, before: dict[str, Any], extra: dict[str, Any]) -> bool:
        """Would `extra` change the person? When nothing does, the write is skipped and leaves no audit row."""
        return False

    def group_body_extras(self, current: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any]:
        """The same for a Group POST or PUT body (`current` is the group a PUT replaces). A level with no group attributes of its own refuses an `entitlements` with content."""
        if body.get("entitlements"):
            raise ScimError(400, "Groups hold roles, not entitlements. Give a role under Settings > Identity and access > Assignments.", "invalidValue")
        return {}

    def group_patch_attribute(self, current: dict[str, Any], op: str, flt: str | None, value: Any, extra: dict[str, Any]) -> dict[str, Any]:
        """One PATCH operation on an attribute of `group_attributes`; returns the changes it asks for (see `patch_attribute`)."""
        raise NotImplementedError

    def group_extra_changes(self, before: dict[str, Any], extra: dict[str, Any]) -> bool:
        """Would `extra` change the group? When nothing does, the write is skipped and leaves no audit row."""
        return False

    # ---- writing
    def create_person(self, p: dict[str, Any], kind: str, username: str, display: str) -> dict[str, Any]:
        raise NotImplementedError

    def update_person(self, p: dict[str, Any], kind: str, pid: str, display: str | None, active: bool | None, extra: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def delete_person(self, p: dict[str, Any], kind: str, pid: str) -> None:
        raise NotImplementedError

    def create_group(self, p: dict[str, Any], name: str, external_id: str | None) -> dict[str, Any]:
        raise NotImplementedError

    def update_group(self, p: dict[str, Any], gid: str, name: str | None, external_id: str | None, extra: dict[str, Any]) -> None:
        raise NotImplementedError

    def delete_group(self, p: dict[str, Any], gid: str) -> None:
        raise NotImplementedError

    def change_members(self, p: dict[str, Any], gid: str, add: list[str], remove: list[str]) -> dict[str, Any]:
        """The result of `rbac_admin.change_group_members`: `{"pending": approval}` when a second administrator has to decide."""
        raise NotImplementedError

    # ---- shapes (the same at both levels unless a level overrides them)
    def person(self, n: dict[str, Any]) -> dict[str, Any]:
        if n["kind"] == "service_principal":
            return {"schemas": [SERVICE_PRINCIPAL], "id": n["id"], "applicationId": application_id(n["id"]), "displayName": n["display_name"] or n["username"], "active": n["active"],
                    "groups": _group_refs(n["groups"]), **self.attributes_of(n)}
        return {"schemas": [USER], "id": n["id"], "userName": n["username"], "displayName": n["display_name"], "active": n["active"],
                "emails": [{"type": "work", "value": n["username"], "primary": True}], "groups": _group_refs(n["groups"]), **self.attributes_of(n)}

    def group_attributes_of(self, g: dict[str, Any]) -> dict[str, Any]:
        """The attributes this level adds to a group resource."""
        return {}

    def group_resource(self, g: dict[str, Any]) -> dict[str, Any]:
        members = [{"display": m["username"], "value": m["id"], "$ref": _ref(m["kind"], m["id"])} for m in g["members"]]
        members += [{"display": c["name"], "value": c["id"], "$ref": _ref("group", c["id"])} for c in g["child_groups"]]
        out: dict[str, Any] = {"schemas": [GROUP], "id": g["id"], "displayName": g["name"], "members": members, "groups": _group_refs(g["parents"]), **self.group_attributes_of(g)}
        if g["external_id"]:
            out["externalId"] = g["external_id"]
        return out


# ------------------------------------------------------------------------------------------------------------------------------- resources

def _ref(kind: str, rid: str) -> str:
    return f"{ {'user': 'Users', 'service_principal': 'ServicePrincipals', 'group': 'Groups'}[kind] }/{rid}"


def _group_refs(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"display": g["name"], "type": "direct", "value": g["id"], "$ref": f"Groups/{g['id']}"} for g in groups]


# ------------------------------------------------------------------------------------------------------------------- filter, paging, sorting

_CONDITION = re.compile(r"""\s*([A-Za-z][\w.$:\[\]-]*)\s+(eq|ne|co|sw|ew)\s+("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|true|false)""", re.I)
_CONNECTOR = re.compile(r"\s+(and|or)(?=\s)", re.I)


def _literal(raw: str) -> str | bool:
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    inner = raw[1:-1]
    return json.loads(raw) if raw[0] == '"' else inner.replace("\\'", "'").replace("\\\\", "\\")


def _compare(have: Any, op: str, want: str | bool) -> bool:
    if isinstance(want, bool) or isinstance(have, bool):
        same = have is want
        return same if op == "eq" else not same if op == "ne" else False
    a, b = str(have or "").casefold(), str(want).casefold()
    return {"eq": a == b, "ne": a != b, "co": b in a, "sw": a.startswith(b), "ew": a.endswith(b)}[op]


def parse_filter(text: str, fields: dict[str, Callable[[Any], Any]]) -> Callable[[Any], bool]:
    """`attr op value` conditions joined by `and` (binds tighter) and `or`, no parentheses: what Databricks documents ("only simple expressions")."""
    if len(text) > MAX_FILTER:
        raise ScimError(400, "The filter is too long.", "invalidFilter")
    groups: list[list[Callable[[Any], bool]]] = [[]]
    pos, count = 0, 0
    while True:
        m = _CONDITION.match(text, pos)
        if m is None:
            raise ScimError(400, "The filter is not supported. Use conditions such as userName eq \"a@example.com\" joined by and or or.", "invalidFilter")
        attr = m.group(1).casefold().rpartition(":")[2]
        getter = fields.get(attr)
        if getter is None:
            raise ScimError(400, f"Filtering on {m.group(1)} is not supported. Use {', '.join(sorted(fields))}.", "invalidFilter")
        try:
            want, op = _literal(m.group(3)), m.group(2).lower()
        except ValueError as e:
            raise ScimError(400, "The filter holds a value that is not valid.", "invalidFilter") from e
        count += 1
        if count > MAX_CONDITIONS:
            raise ScimError(400, f"The filter has more than {MAX_CONDITIONS} conditions.", "invalidFilter")
        groups[-1].append(lambda r, g=getter, o=op, w=want: _compare(g(r), o, w))
        pos = m.end()
        if not text[pos:].strip():
            break
        c = _CONNECTOR.match(text, pos)
        if c is None:
            raise ScimError(400, "The filter is not supported.", "invalidFilter")
        if c.group(1).lower() == "or":
            groups.append([])
        pos = c.end()
    return lambda r: any(all(cond(r) for cond in conds) for conds in groups)


def _int(raw: str | None, name: str, default: int) -> int:
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as e:
        raise ScimError(400, f"{name} must be a whole number.", "invalidValue") from e


def project(res: dict[str, Any], attributes: str | None, excluded: str | None) -> dict[str, Any]:
    """`attributes` keeps only the named top-level attributes (and `schemas`, `id`), `excludedAttributes` drops the named ones."""
    names = lambda raw: {a.strip().casefold().partition(".")[0] for a in (raw or "").split(",") if a.strip()}  # noqa: E731
    keep, drop = names(attributes), names(excluded)
    if keep:
        return {k: v for k, v in res.items() if k in ("schemas", "id") or k.casefold() in keep}
    return {k: v for k, v in res.items() if k in ("schemas", "id") or k.casefold() not in drop}


def _listing(b: Backend, items: list[Any], resource: Callable[[Any], dict[str, Any]], fields: dict[str, Callable[[Any], Any]], default_sort: str, q: dict[str, str | None]) -> Scim:
    if q["filter"]:
        keep = parse_filter(q["filter"], fields)
        items = [i for i in items if keep(i)]
    sort = (q["sortBy"] or default_sort).casefold().rpartition(":")[2]
    if sort not in fields:
        raise ScimError(400, f"Sorting by {q['sortBy']} is not supported. Use {', '.join(sorted(fields))}.", "invalidPath")
    if (q["sortOrder"] or "ascending").lower() not in ("ascending", "descending"):
        raise ScimError(400, "sortOrder must be ascending or descending.", "invalidValue")
    items = sorted(items, key=lambda i: (str(fields[sort](i) or "").casefold(), i["id"]), reverse=(q["sortOrder"] or "").lower() == "descending")
    start = max(1, _int(q["startIndex"], "startIndex", 1))
    count = min(b.max_count, max(0, _int(q["count"], "count", b.default_count)))
    page = items[start - 1:start - 1 + count]
    return Scim({"schemas": [LIST], "totalResults": len(items), "startIndex": start, "itemsPerPage": len(page),
                 "Resources": [project(resource(i), q["attributes"], q["excludedAttributes"]) for i in page]})


def _query(request: Request) -> dict[str, str | None]:
    qp = request.query_params
    return {k: qp.get(k) for k in ("filter", "sortBy", "sortOrder", "startIndex", "count", "attributes", "excludedAttributes")}


_PERSON_FIELDS: dict[str, Callable[[Any], Any]] = {
    "id": lambda n: n["id"], "username": lambda n: n["username"], "displayname": lambda n: n["display_name"] or (n["username"] if n["kind"] == "service_principal" else ""),
    "emails": lambda n: n["username"], "emails.value": lambda n: n["username"], "active": lambda n: n["active"], "externalid": lambda n: "",
    "applicationid": lambda n: application_id(n["id"]) if n["kind"] == "service_principal" else None}
USER_FIELDS = {k: v for k, v in _PERSON_FIELDS.items() if k != "applicationid"}
SP_FIELDS = {k: v for k, v in _PERSON_FIELDS.items() if k not in ("username", "emails", "emails.value")}
GROUP_FIELDS: dict[str, Callable[[Any], Any]] = {"id": lambda g: g["id"], "displayname": lambda g: g["name"], "externalid": lambda g: g["external_id"] or ""}


# ----------------------------------------------------------------------------------------------------------------------------- write inputs

def text(body: dict[str, Any], key: str, limit: int) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ScimError(400, f"{key} must be text of at most {limit} characters.", "invalidValue")
    return value


def flag(value: Any) -> bool:
    """`active` as IdPs send it: true, "False" (Microsoft Entra ID) or [{"value": "false"}] (the Databricks documentation)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict) and "value" in value[0]:
        return flag(value[0]["value"])
    raise ScimError(400, "active must be true or false.", "invalidValue")


def _display_name(body: dict[str, Any]) -> str | None:
    name = text(body, "displayName", 100)
    if name is None and isinstance(body.get("name"), dict):
        parts = [body["name"].get("givenName"), body["name"].get("familyName")]
        if any(not (p is None or isinstance(p, str)) for p in parts):
            raise ScimError(400, "name.givenName and name.familyName must be text.", "invalidValue")
        name = " ".join(p.strip() for p in parts if p and p.strip())[:100] or None
    return name


def values(raw: Any) -> list[str]:
    """The ids or names in a `value` of a PATCH operation or a list attribute: [{"value": "x"}], ["x"], {"value": "x"} or "x"."""
    items = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for item in items:
        value = item.get("value") if isinstance(item, dict) else item
        if not isinstance(value, str) or not value or len(value) > 200:
            raise ScimError(400, "A list entry needs a text value.", "invalidValue")
        out.append(value)
    return out


def _no_groups(body: dict[str, Any]) -> None:
    if body.get("groups"):
        raise ScimError(400, "Group membership is changed through the Groups resource (its members).", "invalidValue")


def _no_group_roles(body: dict[str, Any]) -> None:
    if body.get("roles"):
        raise ScimError(400, "roles are not supported on a group. Access comes from role assignments.", "invalidValue")


# ---------------------------------------------------------------------------------------------------------------------------- users and SPs

def _make(b: Backend, p: dict[str, Any], kind: str, body: dict[str, Any]) -> Scim:
    b.write(p)
    _no_groups(body)
    extra = b.body_extras(kind, None, body)
    active = flag(body["active"]) if "active" in body else True
    if kind == "user":
        username = text(body, "userName", 320)
        if not username:
            raise ScimError(400, "userName is required.", "invalidValue")
        display = _display_name(body) or ""
    else:
        if body.get("applicationId") is not None:
            raise ScimError(400, "applicationId is assigned by the platform and cannot be chosen.", "invalidValue")
        username = text(body, "displayName", 100)
        if not username or not username.strip():
            raise ScimError(400, "displayName is required.", "invalidValue")
        display = ""
    made = b.create_person(p, kind, username, display)
    if not active or extra:
        try:
            made = b.update_person(p, kind, made["id"], None, None if active else False, extra)
        except Exception:
            b.delete_person(p, kind, made["id"])  # all or nothing: a retry after the fix must not meet "already exists" (the delete is audited like any other)
            raise
    return Scim(b.person(made), status_code=201)


def _update(b: Backend, p: dict[str, Any], kind: str, pid: str, display: str | None, active: bool | None, extra: dict[str, Any]) -> Scim:
    """The same function as the form (guards, audit event) when something changes; an IdP that sends the whole record every sync leaves no audit row."""
    before = b.principal(pid, kind)
    if (display is None or display == before["display_name"]) and (active is None or active == before["active"]) and not b.extra_changes(before, extra):
        return Scim(b.person(before))
    return Scim(b.person(b.update_person(p, kind, pid, display, active, extra)))


def _replace(b: Backend, p: dict[str, Any], kind: str, pid: str, body: dict[str, Any]) -> Scim:
    b.write(p)
    current = b.principal(pid, kind)
    if "groups" in body and set(values(body["groups"])) != {g["id"] for g in current["groups"]}:
        raise ScimError(400, "Group membership is changed through the Groups resource (its members).", "invalidValue")
    extra = b.body_extras(kind, current, body)
    display = _display_name(body) if kind == "user" else text(body, "displayName", 100)
    return _update(b, p, kind, pid, display, flag(body["active"]) if "active" in body else None, extra)


_PATH = re.compile(r"^(?:urn:.*:)?([A-Za-z]+)(?:\[(.*)\])?(?:\.([A-Za-z]+))?$")
BY_VALUE = re.compile(r"""value\s+eq\s+["']([^"']+)["']""", re.I)
# Profile attributes an IdP commonly maps and a PATCH may carry: accepted and not stored (userName and emails cannot be changed, externalId is reserved on users).
_NOT_STORED = frozenset({"name", "username", "emails", "externalid", "title", "locale", "timezone", "usertype", "nickname", "profileurl", "preferredlanguage", "phonenumbers",
                         "addresses", "ims", "photos", "department", "division", "organization", "costcenter", "employeenumber", "manager"})


def _under(attr: str, sub: str | None, value: Any) -> Any:
    """`name.givenName` with a text value is the object {"givenName": value} of `name`, the form the rest of the PATCH handling reads."""
    return {sub: value} if sub and attr.lower() == "name" else value


def operations(body: dict[str, Any]) -> list[tuple[str, str | None, str | None, Any]]:
    """The `Operations` of a PATCH as (op, attribute, filter, value); an operation without a path carries {attribute: value} pairs, which are expanded."""
    schemas = body.get("schemas")
    if schemas is not None and PATCH_OP not in schemas:
        raise ScimError(400, f"schemas must be [\"{PATCH_OP}\"].", "invalidSyntax")
    ops = body.get("Operations", body.get("operations"))
    if not isinstance(ops, list) or not ops or len(ops) > 100 or not all(isinstance(o, dict) for o in ops):
        raise ScimError(400, "Operations must be a list of 1 to 100 operations.", "invalidSyntax")
    out: list[tuple[str, str | None, str | None, Any]] = []
    for o in ops:
        op = str(o.get("op", "")).lower()
        if op not in ("add", "remove", "replace"):
            raise ScimError(400, "op must be add, remove or replace.", "invalidValue")
        path = o.get("path")
        if path is None:
            if op == "remove" or not isinstance(o.get("value"), dict):
                raise ScimError(400, "An operation without a path needs an object value.", "invalidSyntax")
            for k, v in o["value"].items():
                m = _PATH.match(str(k))
                if not m:
                    raise ScimError(400, f"Unsupported attribute {k}.", "invalidPath")
                out.append((op, m.group(1).lower(), None, _under(m.group(1), m.group(3), v)))
            continue
        m = _PATH.match(str(path))
        if not m:
            raise ScimError(400, f"Unsupported path {path}.", "invalidPath")
        out.append((op, m.group(1).lower(), m.group(2), _under(m.group(1), m.group(3), o.get("value"))))
    return out


def _patch_person(b: Backend, p: dict[str, Any], kind: str, pid: str, body: dict[str, Any]) -> Scim:
    b.write(p)
    current = b.principal(pid, kind)
    display: str | None = None
    active: bool | None = None
    given: dict[str, str] = {}
    extra: dict[str, Any] = {}
    for op, attr, flt, value in operations(body):
        if attr == "active" and op != "remove":
            active = flag(value)
        elif attr == "displayname" and op != "remove":
            display = value if isinstance(value, str) and len(value) <= 100 else _bad_value("displayName")
        elif attr == "name" and op != "remove":
            given.update({k.lower(): v for k, v in (value.items() if isinstance(value, dict) else [])})
        elif attr in _NOT_STORED:
            continue
        elif attr in b.person_attributes:
            extra.update(b.patch_attribute(kind, current, op, attr, flt, value, extra))
        elif attr in ("groups", "roles"):
            raise ScimError(400, "Group membership is changed through the Groups resource (its members). roles are not supported.", "invalidPath")
        else:
            raise ScimError(400, f"Unsupported attribute {attr}.", "invalidPath")
    if display is None and kind == "user" and given:
        display = " ".join(str(v).strip() for k, v in sorted(given.items(), key=lambda kv: kv[0] != "givenname") if str(v).strip())[:100] or None
    return _update(b, p, kind, pid, display, active, extra)


def _bad_value(attr: str) -> Any:
    raise ScimError(400, f"{attr} must be text of at most 100 characters.", "invalidValue")


# ------------------------------------------------------------------------------------------------------------------------------------ groups

def _known(b: Backend, ids: list[str]) -> None:
    for member in ids:
        try:
            b.principal(member)
        except store.NotFound:
            try:
                b.group(member)
            except store.NotFound:
                raise ScimError(400, f"Member {member} does not exist.", "invalidValue") from None


def _apply_members(b: Backend, p: dict[str, Any], gid: str, add: list[str], remove: list[str]) -> None:
    if not (add or remove):
        return
    done = b.change_members(p, gid, add, remove)
    if "pending" in done:
        raise ScimError(409, "This group holds an administrative role, so adding to it needs a second administrator's approval. "
                             f"The request was sent (approval {done['pending']['id']}); it is applied when another administrator approves it.")


def _make_group(b: Backend, p: dict[str, Any], body: dict[str, Any]) -> Scim:
    b.write(p)
    _no_groups(body)
    _no_group_roles(body)
    extra = b.group_body_extras(None, body)
    name = text(body, "displayName", 100)
    if not name or not name.strip():
        raise ScimError(400, "displayName is required.", "invalidValue")
    members = list(dict.fromkeys(values(body["members"]))) if body.get("members") else []
    _known(b, members)
    created = b.create_group(p, name, text(body, "externalId", 200))
    try:
        if extra:
            b.update_group(p, created["id"], None, None, extra)
        _apply_members(b, p, created["id"], members, [])
    except Exception:
        b.delete_group(p, created["id"])  # all or nothing: nothing of a failed create stays behind (the delete is audited like any other)
        raise
    return Scim(b.group_resource(b.group(created["id"])), status_code=201)


def _set_attributes(b: Backend, p: dict[str, Any], gid: str, name: str | None, external_id: str | None, extra: dict[str, Any]) -> None:
    current = b.group(gid)
    if name is not None and (not name.strip() or any(g["name"].casefold() == name.strip().casefold() and g["id"] != gid for g in b.groups())):
        raise ScimError(409 if name.strip() else 400, f"A group named {name} already exists." if name.strip() else "displayName cannot be empty.", "uniqueness" if name.strip() else "invalidValue")
    if (name is not None and name != current["name"]) or (external_id is not None and external_id != (current["external_id"] or "")) or b.group_extra_changes(current, extra):
        b.update_group(p, gid, name, external_id, extra)


def _replace_group(b: Backend, p: dict[str, Any], gid: str, body: dict[str, Any]) -> Scim:
    b.write(p)
    current = b.group(gid)
    _no_group_roles(body)
    extra = b.group_body_extras(current, body)
    wanted = list(dict.fromkeys(values(body["members"]))) if "members" in body else None
    if wanted is not None:
        _known(b, wanted)
    name, external = text(body, "displayName", 100), text(body, "externalId", 200)
    _set_attributes(b, p, gid, name, external, extra)
    if wanted is not None:
        have = {m["id"] for m in current["members"]} | {c["id"] for c in current["child_groups"]}
        manual = {m["id"] for m in current["members"] if m["source"] != "sso"} | {c["id"] for c in current["child_groups"] if c["source"] != "sso"}
        _apply_members(b, p, gid, [m for m in wanted if m not in have], sorted(manual - set(wanted)))
    return Scim(b.group_resource(b.group(gid)))


def _patch_group(b: Backend, p: dict[str, Any], gid: str, body: dict[str, Any]) -> Scim:
    b.edit_members(p, gid)  # first: whoever may not change this group is refused before anything says whether it exists
    ops = operations(body)
    if not all(attr == "members" for _, attr, _, _ in ops):
        b.write(p)
    current = b.group(gid)
    have = {m["id"] for m in current["members"]} | {c["id"] for c in current["child_groups"]}
    manual = {m["id"] for m in current["members"] if m["source"] != "sso"} | {c["id"] for c in current["child_groups"] if c["source"] != "sso"}
    final = set(have)
    name: str | None = None
    external: str | None = None
    extra: dict[str, Any] = {}
    for op, attr, flt, value in ops:
        if attr == "members":
            if op == "remove":
                m = BY_VALUE.search(flt or "")
                gone = [m.group(1)] if m else values(value) if value else sorted(manual)
                final -= set(gone)
            else:
                ids = values(value) if value else []
                _known(b, ids)
                final = (final | set(ids)) if op == "add" else (set(ids) | (have - manual))  # replace keeps what a sign-in claim manages
        elif attr == "displayname" and op != "remove":
            name = value if isinstance(value, str) and len(value) <= 100 else _bad_value("displayName")
        elif attr == "externalid":
            external = "" if op == "remove" else value if isinstance(value, str) and len(value) <= 200 else _bad_value("externalId")
        elif attr in b.group_attributes:
            extra.update(b.group_patch_attribute(current, op, flt, value, extra))
        elif attr in b.group_ignored and (op == "remove" or not value):
            continue
        elif attr in ("entitlements", "roles", "groups"):
            raise ScimError(400, "Groups hold roles, not entitlements or instance profiles, and nesting is changed on the parent group (its members).", "invalidPath")
        else:
            raise ScimError(400, f"Unsupported attribute {attr}.", "invalidPath")
    if name is not None or external is not None or extra:
        b.write(p)
        _set_attributes(b, p, gid, name, external, extra)
    _apply_members(b, p, gid, sorted(final - have), sorted((have - final) & manual))
    return Scim(b.group_resource(b.group(gid)))


# ----------------------------------------------------------------------------------------------------------------------------------- routes

def register(router: APIRouter, b: Backend, principal: Callable[..., dict[str, Any]], tag: str) -> None:
    """The Users, ServicePrincipals and Groups routes of one level on `router` (its prefix is the SCIM base URL). `principal` is the dependency that names the caller.
    `tag` prefixes the route names, which stay unique across levels."""

    def person_routes(path: str, kind: str, fields: dict[str, Callable[[Any], Any]], default_sort: str) -> None:
        @router.get(f"/{path}", name=f"{tag}_list_{path}", **bounded("keeps SCIM startIndex/count paging: a missing count is Backend.default_count, any count is capped at Backend.max_count (100) in _listing"))
        @scim
        async def list_(request: Request, p: dict[str, Any] = Depends(principal)):
            def work() -> Scim:
                b.enter(request, p)
                b.read(p)
                return _listing(b, b.principals(kind), b.person, fields, default_sort, _query(request))
            return await run_in_threadpool(work)

        @router.post(f"/{path}", status_code=201, name=f"{tag}_create_{path}")
        @scim
        async def create(request: Request, p: dict[str, Any] = Depends(principal)):
            await run_in_threadpool(b.enter, request, p)  # who is asking is settled before the body is read
            body = await _body(request)
            return await run_in_threadpool(_make, b, p, kind, body)

        @router.get(f"/{path}/{{pid}}", name=f"{tag}_get_{path}")
        @scim
        async def get(pid: str, request: Request, p: dict[str, Any] = Depends(principal)):
            def work() -> Scim:
                b.enter(request, p)
                b.read_person(p, pid)
                q = _query(request)
                return Scim(project(b.person(b.principal(pid, kind)), q["attributes"], q["excludedAttributes"]))
            return await run_in_threadpool(work)

        @router.put(f"/{path}/{{pid}}", name=f"{tag}_replace_{path}")
        @scim
        async def replace(pid: str, request: Request, p: dict[str, Any] = Depends(principal)):
            await run_in_threadpool(b.enter, request, p)
            body = await _body(request)
            return await run_in_threadpool(_replace, b, p, kind, pid, body)

        @router.patch(f"/{path}/{{pid}}", name=f"{tag}_patch_{path}")
        @scim
        async def patch(pid: str, request: Request, p: dict[str, Any] = Depends(principal)):
            await run_in_threadpool(b.enter, request, p)
            body = await _body(request)
            return await run_in_threadpool(_patch_person, b, p, kind, pid, body)

        @router.delete(f"/{path}/{{pid}}", status_code=204, name=f"{tag}_delete_{path}")
        @scim
        async def delete(pid: str, request: Request, p: dict[str, Any] = Depends(principal)):
            def work() -> Response:
                b.enter(request, p)
                b.write(p)
                b.delete_person(p, kind, pid)
                return Response(status_code=204)
            return await run_in_threadpool(work)

    person_routes("Users", "user", USER_FIELDS, "userName")
    person_routes("ServicePrincipals", "service_principal", SP_FIELDS, "displayName")

    @router.get("/Groups", name=f"{tag}_list_groups", **bounded("keeps SCIM startIndex/count paging: a missing count is Backend.default_count, any count is capped at Backend.max_count (100) in _listing"))
    @scim
    async def list_groups(request: Request, p: dict[str, Any] = Depends(principal)):
        def work() -> Scim:
            b.enter(request, p)
            b.read(p)
            return _listing(b, b.groups(), b.group_resource, GROUP_FIELDS, "displayName", _query(request))
        return await run_in_threadpool(work)

    @router.post("/Groups", status_code=201, name=f"{tag}_create_group")
    @scim
    async def create_group(request: Request, p: dict[str, Any] = Depends(principal)):
        await run_in_threadpool(b.enter, request, p)
        body = await _body(request)
        return await run_in_threadpool(_make_group, b, p, body)

    @router.get("/Groups/{gid}", name=f"{tag}_get_group")
    @scim
    async def get_group(gid: str, request: Request, p: dict[str, Any] = Depends(principal)):
        def work() -> Scim:
            b.enter(request, p)
            b.read_group(p, gid)
            q = _query(request)
            return Scim(project(b.group_resource(b.group(gid)), q["attributes"], q["excludedAttributes"]))
        return await run_in_threadpool(work)

    @router.put("/Groups/{gid}", name=f"{tag}_replace_group")
    @scim
    async def replace_group(gid: str, request: Request, p: dict[str, Any] = Depends(principal)):
        await run_in_threadpool(b.enter, request, p)
        body = await _body(request)
        return await run_in_threadpool(_replace_group, b, p, gid, body)

    @router.patch("/Groups/{gid}", name=f"{tag}_patch_group")
    @scim
    async def patch_group(gid: str, request: Request, p: dict[str, Any] = Depends(principal)):
        await run_in_threadpool(b.enter, request, p)
        body = await _body(request)
        return await run_in_threadpool(_patch_group, b, p, gid, body)

    @router.delete("/Groups/{gid}", status_code=204, name=f"{tag}_delete_group")
    @scim
    async def delete_group(gid: str, request: Request, p: dict[str, Any] = Depends(principal)):
        def work() -> Response:
            b.enter(request, p)
            b.write(p)
            b.delete_group(p, gid)
            return Response(status_code=204)
        return await run_in_threadpool(work)
