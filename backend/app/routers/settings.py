# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from contextlib import contextmanager
from typing import Any, Callable, Iterator

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app import notifier, pagination as pg, workspace_settings
from app.auth import config as auth_config
from app.auth import rbac, rbac_admin
from app.auth import store as auth_store
from app.pagination_routes import paged
from app.stores import account as account_store
from app.stores import destinations, workspace
from app.stores import settings as store

router = APIRouter(prefix="/api/settings", tags=["settings"])


@contextmanager
def store_errors() -> Iterator[None]:
    """Map store exceptions (shared by the settings and compute stores) to HTTP errors."""
    try:
        yield
    except store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


def current_principal(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """The signed-in user (session cookie, API token or kernel credential, resolved by the auth middleware).

    With LAKEHOUSE_AUTH=disabled it falls back to a bearer token when supplied, else the workspace owner.
    """
    verified = getattr(request.state, "principal", None)
    if verified is not None:
        return verified
    if auth_config.enabled():
        raise HTTPException(status_code=401, detail="Authentication required")
    if authorization:
        scheme, _, token = authorization.partition(" ")
        try:
            principal = store.authenticate_token(token.strip()) if scheme.lower() == "bearer" else None
        except store.TokenDenied as e:
            raise HTTPException(status_code=e.status, detail=str(e)) from e
        if not principal:
            raise HTTPException(status_code=401, detail="invalid, expired or revoked token")
        return principal
    with store_errors():
        return store.owner()


def require(*permissions: str) -> Callable[..., dict[str, Any]]:
    """A dependency that lets the request through when the caller holds ANY of `permissions` in the active workspace."""
    def dep(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
        if not rbac.has_any(p["id"], *permissions):
            audit(p, "permission.denied", details={"permission": " or ".join(permissions)}, outcome="denied")
            raise HTTPException(status_code=403, detail="requires permission " + " or ".join(permissions))
        return p
    return dep


def audit(p: dict[str, Any], action: str, target_type: str | None = None, target_id: str | None = None,
          target_name: str | None = None, details: dict[str, Any] | None = None, outcome: str = "success") -> None:
    store.record_audit(p["username"], action, target_type, target_id, target_name, details, outcome, actor_id=p["id"])


admin = require("admin.manage")
identity_admin = require("identity.manage", "admin.manage")
identity_reader = require("identity.read", "identity.manage", "admin.manage")  # the full directory: emails, roles, groups, members. Pickers use /api/directory/principals.


# ---------- who am I ----------

@router.get("/whoami")
def whoami(p: dict[str, Any] = Depends(current_principal)):
    workspace.ensure_home(p["username"])  # a person's home folder exists from their first visit to this workspace
    return {**p, "permissions": rbac.effective_permissions(p["id"]), "capabilities": workspace_settings.capabilities()}


# ---------- workspace settings ----------

class SettingsUpdate(BaseModel):
    values: dict[str, Any]


@router.get("/workspace")
def get_workspace_settings(p: dict[str, Any] = Depends(current_principal)):
    return {"definitions": store.SETTING_DEFS, "values": store.get_settings()}


@router.put("/workspace")
def put_workspace_settings(body: SettingsUpdate, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        values, changes = store.update_settings(body.values)
    if changes:
        audit(p, "settings.update", "workspace", details=changes)
    return {"definitions": store.SETTING_DEFS, "values": values}


# ---------- users and service principals (roles are managed under /api/rbac; `roles` here are the default roles a person holds in every workspace) ----------

class PrincipalCreate(BaseModel):
    username: str
    display_name: str = ""
    roles: list[str] = []
    groups: list[str] = []
    entitlements: list[str] = []  # explicit grants on top of the roles (workspace-access, databricks-sql-access, allow-cluster-create, allow-instance-pool-create)


class PrincipalUpdate(BaseModel):
    display_name: str | None = None
    active: bool | None = None
    roles: list[str] | None = None
    groups: list[str] | None = None
    entitlements: list[str] | None = None  # every entitlement the person should hold afterwards; one a role or group gives cannot be taken away here (400)


def _entitlement_names(item: dict[str, Any]) -> list[str]:
    return [e["name"] for e in item["entitlements"]]


def principal_create(p: dict[str, Any], kind: str, body: PrincipalCreate) -> dict[str, Any]:
    """Create a user or service principal as `p`, under the same guards and audit as the form (also used by the SCIM API, `routers/scim.py`)."""
    with store_errors():
        username = store.normalize_email(body.username) if kind == "user" else body.username
        rbac_admin.guard_role_grant(p, None, body.roles)
        rbac_admin.guard_group_membership(p, None, body.groups)
        granted = rbac_admin.guard_entitlement_grant(p, body.entitlements)
        n = store.create_principal(kind, username, body.display_name, body.roles, body.groups)
        if granted and rbac_admin.apply_entitlements(p, rbac_admin.plan_entitlements(p, n["id"], sorted({*_entitlement_names(n), *granted}))):
            n = store.get_principal(n["id"])
    audit(p, f"{kind}.create", kind, n["id"], n["username"], {"roles": [r["name"] for r in n["roles"]], "groups": [g["name"] for g in n["groups"]],
                                                              **({"entitlements": granted} if granted else {})})
    return n


def principal_update(p: dict[str, Any], kind: str, pid: str, body: PrincipalUpdate) -> dict[str, Any]:
    with store_errors():
        before = store.get_principal(pid, kind)
        if body.active is False and before["active"]:
            rbac_admin.guard_removal(p, pid, "deactivate")
        if body.display_name is not None and body.display_name != before["display_name"] and pid != p["id"]:
            rbac_admin.guard_target(p, pid, "rename")
        rbac_admin.guard_role_grant(p, pid, body.roles)
        rbac_admin.guard_group_membership(p, pid, body.groups)
        plan = rbac_admin.plan_entitlements(p, pid, body.entitlements) if body.entitlements is not None else None
        n = store.update_principal(pid, kind, body.display_name, body.active, body.roles, body.groups)
        if plan is not None and rbac_admin.apply_entitlements(p, plan):
            n = store.get_principal(pid, kind)
    changes: dict[str, Any] = {}
    if before["active"] != n["active"]:
        changes["active"] = {"from": before["active"], "to": n["active"]}
    if {r["id"] for r in before["roles"]} != {r["id"] for r in n["roles"]}:
        changes["roles"] = {"from": [r["name"] for r in before["roles"]], "to": [r["name"] for r in n["roles"]]}
    if {g["id"] for g in before["groups"]} != {g["id"] for g in n["groups"]}:
        changes["groups"] = {"from": [g["name"] for g in before["groups"]], "to": [g["name"] for g in n["groups"]]}
    if before["display_name"] != n["display_name"]:
        changes["display_name"] = {"from": before["display_name"], "to": n["display_name"]}
    if _entitlement_names(before) != _entitlement_names(n):
        changes["entitlements"] = {"from": _entitlement_names(before), "to": _entitlement_names(n)}
    audit(p, f"{kind}.update", kind, pid, n["username"], changes or None)
    return n


def principal_delete(p: dict[str, Any], kind: str, pid: str) -> None:
    with store_errors():
        rbac_admin.guard_removal(p, pid, "delete")
        n = store.delete_principal(pid, kind)
    auth_store.purge_principal(pid)
    account_store.forget_principal(pid)
    audit(p, f"{kind}.delete", kind, pid, n["username"])


def _principal_routes(path: str, kind: str) -> None:
    @router.get(f"/{path}", name=f"list_{path}", **paged(None))
    def list_(q: str | None = None, p: dict[str, Any] = Depends(identity_reader)):
        return store.list_principals(kind, q)

    @router.post(f"/{path}", status_code=201, name=f"create_{path}")
    def create(body: PrincipalCreate, p: dict[str, Any] = Depends(identity_admin)):
        return principal_create(p, kind, body)

    @router.get(f"/{path}/{{pid}}", name=f"get_{path}")
    def get(pid: str, p: dict[str, Any] = Depends(current_principal)):
        """Your own profile for anyone; anyone else's needs identity.read, identity.manage or admin.manage (what someone else may do needs identity.manage)."""
        if pid != p["id"] and not rbac.has_any(p["id"], "identity.read", "identity.manage", "admin.manage"):
            audit(p, "permission.denied", details={"permission": "identity.read or identity.manage or admin.manage"}, outcome="denied")
            raise HTTPException(status_code=403, detail="requires permission identity.read or identity.manage or admin.manage")
        with store_errors():
            person = store.get_principal(pid, kind)
        if pid != p["id"] and not rbac.has_any(p["id"], "identity.manage", "admin.manage"):
            return person  # what someone else may do is for the people who manage identity, as in GET /api/rbac/effective/principal/{pid}
        return {**person, "permissions": rbac.effective_permissions(pid)}

    @router.patch(f"/{path}/{{pid}}", name=f"update_{path}")
    def update(pid: str, body: PrincipalUpdate, p: dict[str, Any] = Depends(identity_admin)):
        return principal_update(p, kind, pid, body)

    @router.delete(f"/{path}/{{pid}}", name=f"delete_{path}")
    def delete(pid: str, p: dict[str, Any] = Depends(identity_admin)):
        principal_delete(p, kind, pid)
        return {"ok": True}


_principal_routes("users", "user")
_principal_routes("service-principals", "service_principal")


# ---------- groups ----------

class GroupCreate(BaseModel):
    name: str
    description: str = ""
    members: list[str] = []
    roles: list[str] = []
    external_id: str | None = Field(None, max_length=200)  # the id of the group in the identity provider or directory (SCIM externalId)
    entitlements: list[str] = []  # explicit grants every member gets through the group


class GroupUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    members: list[str] | None = None
    roles: list[str] | None = None
    external_id: str | None = Field(None, max_length=200)
    entitlements: list[str] | None = None  # every entitlement the group should hold afterwards; one a role or another group gives cannot be taken away here (400)


@router.get("/groups", **paged(None))
def list_groups(q: str | None = None, p: dict[str, Any] = Depends(identity_reader)):
    return store.list_groups(q)


@router.post("/groups", status_code=201)
def create_group(body: GroupCreate, p: dict[str, Any] = Depends(identity_admin)):
    with store_errors():
        rbac_admin.guard_role_grant(p, None, body.roles)
        granted = rbac_admin.guard_entitlement_grant(p, body.entitlements)
        g = store.create_group(body.name, body.description, body.members, body.roles, external_id=body.external_id)
        if granted and rbac_admin.apply_entitlements(p, rbac_admin.plan_entitlements(p, g["id"], sorted({*_entitlement_names(g), *granted}))):
            g = store.get_group(g["id"])
    audit(p, "group.create", "group", g["id"], g["name"], {"members": len(g["members"]), "roles": [r["name"] for r in g["roles"]], **({"entitlements": granted} if granted else {})})
    return g


@router.get("/groups/{gid}")
def get_group(gid: str, p: dict[str, Any] = Depends(current_principal)):
    """A group's members, owners and roles: for identity readers, and for the people who own the group (they manage its membership)."""
    if not (rbac.has_any(p["id"], "identity.read", "identity.manage", "admin.manage") or rbac_admin.is_group_owner(p["id"], gid)):
        audit(p, "permission.denied", details={"permission": "identity.read or identity.manage or admin.manage"}, outcome="denied")
        raise HTTPException(status_code=403, detail="requires permission identity.read or identity.manage or admin.manage")
    with store_errors():
        return store.get_group(gid)


@router.patch("/groups/{gid}")
def update_group(gid: str, body: GroupUpdate, p: dict[str, Any] = Depends(identity_admin)):
    with store_errors():
        before = store.get_group(gid)
        rbac_admin.guard_role_grant(p, gid, body.roles)
        rbac_admin.guard_member_change(p, gid, body.members)
        plan = rbac_admin.plan_entitlements(p, gid, body.entitlements) if body.entitlements is not None else None
        g = store.update_group(gid, body.name, body.description, body.members, body.roles, body.external_id)
        if plan is not None and rbac_admin.apply_entitlements(p, plan):
            g = store.get_group(gid)
    changes: dict[str, Any] = {}
    if before["name"] != g["name"]:
        changes["name"] = {"from": before["name"], "to": g["name"]}
    if {m["id"] for m in before["members"]} != {m["id"] for m in g["members"]}:
        changes["members"] = {"from": [m["username"] for m in before["members"]], "to": [m["username"] for m in g["members"]]}
    if {r["id"] for r in before["roles"]} != {r["id"] for r in g["roles"]}:
        changes["roles"] = {"from": [r["name"] for r in before["roles"]], "to": [r["name"] for r in g["roles"]]}
    if _entitlement_names(before) != _entitlement_names(g):
        changes["entitlements"] = {"from": _entitlement_names(before), "to": _entitlement_names(g)}
    audit(p, "group.update", "group", gid, g["name"], changes or None)
    return g


@router.delete("/groups/{gid}")
def delete_group(gid: str, p: dict[str, Any] = Depends(identity_admin)):
    with store_errors():
        rbac_admin.require_group_standing(p, gid, "delete a group that holds roles")
        g = store.delete_group(gid)
    audit(p, "group.delete", "group", gid, g["name"])
    return {"ok": True}


# ---------- tokens ----------

class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field must fail, not be dropped (an ignored `no_expiry` would look like it worked)
    comment: str = Field("", max_length=200)
    principal_id: str | None = None
    lifetime_days: StrictInt | None = Field(default=None, ge=1, le=36500)  # strict: JSON true is not one day, "30" is not 30
    no_expiry: StrictBool = False
    preset: str | None = None
    scopes: list[str] | None = None
    all_permissions: StrictBool = False
    allow_admin_scopes: StrictBool = False
    ip_allowlist: list[str] = Field(default_factory=list, max_length=50)
    environments: list[str] = Field(default_factory=list, max_length=50)
    rate_class: str = "standard"


class TokenPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[str] = Field(default_factory=list, max_length=100)
    all_permissions: StrictBool = False
    allow_admin_scopes: StrictBool = False
    principal_id: str | None = None


class TokenUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=200)
    scopes: list[str] | None = Field(default=None, max_length=100)
    ip_allowlist: list[str] | None = Field(default=None, max_length=50)
    environments: list[str] | None = Field(default=None, max_length=50)
    rate_class: str | None = None
    lifetime_days: StrictInt | None = Field(default=None, ge=1, le=36500)


class TokenRotate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=200)
    lifetime_days: StrictInt | None = Field(default=None, ge=1, le=36500)
    preset: str | None = None
    scopes: list[str] | None = Field(default=None, max_length=100)
    all_permissions: StrictBool = False
    allow_admin_scopes: StrictBool = False
    ip_allowlist: list[str] | None = Field(default=None, max_length=50)
    environments: list[str] | None = Field(default=None, max_length=50)
    rate_class: str | None = None


class TokenPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None
    max_lifetime_days: StrictInt | None = None  # strict: JSON true must not pass as 1 day, nor "yes" as true
    allow_no_expiry: StrictBool | None = None
    allow_admin_scopes: StrictBool | None = None
    disable_legacy: StrictBool | None = None


def session_only(request: Request, what: str) -> None:
    """Creating, changing and rotating tokens, and changing the token policy, need a browser session: a leaked token must not be able to mint
    successors that outlive its own expiry or revocation, or widen what tokens may do."""
    if auth_config.enabled() and getattr(request.state, "auth_via", None) in ("token", "kernel"):
        raise HTTPException(status_code=403, detail=f"API tokens cannot {what}. Sign in to the web app to do this.")


def token_audit_details(token: dict[str, Any]) -> dict[str, Any]:
    """What the audit log keeps about a token: never the secret, always the scopes and limits it was given."""
    return {"owner": token["owner"], "comment": token["comment"], "expires_at": token["expires_at"], "scopes": token["scopes"] if not token["legacy"] else ["legacy"],
            "preset": token["preset"], "all_permissions": token["all_permissions"], "ip_allowlist": token["ip_allowlist"], "environments": token["environments"],
            "rate_class": token["rate_class"]}


def token_for_change(p: dict[str, Any], tid: str) -> dict[str, Any]:
    """The token, after checking that `p` owns it, or holds admin.manage and has standing over the person it belongs to (rotating hands over a working secret)."""
    t = store.get_token(tid)
    if t["principal_id"] != p["id"]:
        if not rbac.has_permission(p["id"], "admin.manage"):
            audit(p, "permission.denied", details={"permission": "admin.manage"}, outcome="denied")
            raise HTTPException(status_code=403, detail="requires permission admin.manage")
        rbac_admin.guard_target(p, t["principal_id"], "change the tokens of")
    return t


@router.get("/tokens", **paged(None))
def list_tokens(all: bool = False, principal_id: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    if all or (principal_id and principal_id != p["id"]):
        if not rbac.has_permission(p["id"], "admin.manage"):
            raise HTTPException(status_code=403, detail="requires permission admin.manage")
        return store.list_tokens(None if all else principal_id)
    return store.list_tokens(p["id"])


@router.post("/tokens", status_code=201)
def create_token(body: TokenCreate, request: Request, p: dict[str, Any] = Depends(current_principal)):
    session_only(request, "create other tokens")
    target = body.principal_id or p["id"]
    needed = "tokens.create" if target == p["id"] else "admin.manage"
    if not rbac.has_permission(p["id"], needed):
        audit(p, "permission.denied", details={"permission": needed}, outcome="denied")
        raise HTTPException(status_code=403, detail=f"requires permission {needed}")
    with store_errors():
        if target != p["id"]:
            rbac_admin.guard_target(p, target, "issue a token for")
        token, plain = store.create_token(target, creator=p, comment=body.comment, lifetime_days=body.lifetime_days, no_expiry=body.no_expiry, preset=body.preset,
                                          scopes=body.scopes, all_permissions=body.all_permissions, allow_admin=body.allow_admin_scopes,
                                          ip_allowlist=body.ip_allowlist, environments=body.environments, rate_class=body.rate_class)
    audit(p, "token.create", "token", token["id"], token["prefix"], token_audit_details(token))
    return {**token, "token": plain}


@router.post("/tokens/preview")
def preview_token(body: TokenPreview, p: dict[str, Any] = Depends(current_principal)):
    """What a token with these scopes could do for its owner, for the live preview in the creation dialog. Creates nothing."""
    target = body.principal_id or p["id"]
    if target != p["id"] and not rbac.has_permission(p["id"], "admin.manage"):
        raise HTTPException(status_code=403, detail="requires permission admin.manage")
    with store_errors():
        return store.preview_token(target, p, scopes=body.scopes, all_permissions=body.all_permissions, allow_admin=body.allow_admin_scopes)


@router.patch("/tokens/{tid}")
def update_token(tid: str, body: TokenUpdate, request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Narrow a token (fewer scopes, a tighter address list, fewer environments, a stricter rate class, an earlier expiry). Never widens."""
    session_only(request, "change tokens")
    with store_errors():
        before = token_for_change(p, tid)
        token = store.update_token(tid, editor=p, **body.model_dump(exclude_unset=True))
    audit(p, "token.update", "token", tid, token["prefix"], {"before": token_audit_details(before), "after": token_audit_details(token)})
    return token


@router.post("/tokens/{tid}/rotate")
def rotate_token(tid: str, body: TokenRotate, request: Request, p: dict[str, Any] = Depends(current_principal)):
    """A new secret for the token; the old secret stops working at once. A legacy token must choose scopes."""
    session_only(request, "rotate tokens")
    with store_errors():
        before = token_for_change(p, tid)
        if before["principal_id"] == p["id"] and not rbac.has_permission(p["id"], "tokens.create"):  # a token an administrator issued is not renewable by someone who may not create tokens
            audit(p, "permission.denied", details={"permission": "tokens.create"}, outcome="denied")
            raise HTTPException(status_code=403, detail="requires permission tokens.create")
        token, plain = store.rotate_token(tid, editor=p, comment=body.comment, lifetime_days=body.lifetime_days, preset=body.preset, scopes=body.scopes,
                                          all_permissions=body.all_permissions, allow_admin=body.allow_admin_scopes, ip_allowlist=body.ip_allowlist,
                                          environments=body.environments, rate_class=body.rate_class)
    audit(p, "token.rotate", "token", tid, token["prefix"], {"before": token_audit_details(before), "after": token_audit_details(token)})
    return {**token, "token": plain}


@router.delete("/tokens/{tid}")
def revoke_token(tid: str, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        t = token_for_change(p, tid)
        store.revoke_token(tid)
    audit(p, "token.revoke", "token", tid, t["prefix"], {"owner": t["owner"]})
    return {"ok": True}


@router.get("/token-policy")
def get_token_policy(p: dict[str, Any] = Depends(current_principal)):
    return store.token_policy()


@router.put("/token-policy")
def put_token_policy(body: TokenPolicyUpdate, request: Request, p: dict[str, Any] = Depends(current_principal)):
    session_only(request, "change the token policy")
    with store_errors():
        rbac_admin.require_account_admin(p, "change the token policy")  # one policy for every workspace
        policy, changes = store.update_token_policy(body.model_dump(exclude_none=True))
    if changes:
        audit(p, "token.policy.update", details=changes)
    return policy


# ---------- audit ----------

@router.get("/audit", **paged("items", mode="native", default=50, maximum=500))
def get_audit(request: Request, actor: str | None = None, action: str | None = None, q: str | None = None,
              limit: int = 50, offset: int = 0, p: dict[str, Any] = Depends(require("audit.read"))):
    pager = pg.from_request(request, default=50, maximum=500, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by the unique id, so rows written while someone pages never shift a page; the filters apply before the cut
        out = store.query_audit(actor, action, q, pager.size + 1, 0, after=pg.sql_after(["id"], pager))
        items, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
        return {**out, "items": items, **({pg.NEXT_TOKEN: token} if token else {})}
    return store.query_audit(actor, action, q, max(1, min(limit, 500)), max(0, offset))


class AuditPurge(BaseModel):
    older_than_days: int | None = Field(default=None, ge=store.MIN_AUDIT_RETENTION_DAYS, le=36500)  # default: the audit_retention_days setting


@router.post("/audit/purge")
def purge_audit(body: AuditPurge, p: dict[str, Any] = Depends(admin)):
    """Audit rows are never deleted on insert; this is the one retention path. The purge itself is audited."""
    cutoff = store.audit_cutoff(body.older_than_days or store.get_setting("audit_retention_days"))
    return {"deleted": store.purge_audit(cutoff, p), "before": cutoff}


# ---------- notification destinations ----------

class DestinationCreate(BaseModel):
    name: str
    url: str


class DestinationUpdate(BaseModel):
    name: str | None = None
    url: str | None = None


@contextmanager
def destination_errors() -> Iterator[None]:
    try:
        yield
    except destinations.DestinationError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


def _destination_out(d: dict[str, Any]) -> dict[str, Any]:
    """Public view: the Apprise URL is replaced by its service name and a masked form."""
    full = destinations.get(d["id"], with_url=True)
    try:
        info = notifier.describe(full["url"])
    except ValueError:
        info = {"service": "unknown", "masked": ""}
    return {**d, **info}


@router.get("/notification-destinations", **paged(None))
def list_destinations(p: dict[str, Any] = Depends(current_principal)):
    """Readable by every signed-in user: alerts and jobs offer these as delivery targets."""
    return [_destination_out(d) for d in sorted(destinations.list_all(), key=lambda d: (d["name"].lower(), d["id"]))]


@router.post("/notification-destinations", status_code=201)
def create_destination(body: DestinationCreate, p: dict[str, Any] = Depends(admin)):
    with destination_errors():
        try:
            notifier.validate(body.url)
        except ValueError as e:
            raise destinations.DestinationError(str(e)) from e
        d = destinations.create(body.name, body.url, p["username"])
    audit(p, "destination.create", "destination", d["id"], d["name"])
    return _destination_out(d)


@router.patch("/notification-destinations/{did}")
def update_destination(did: str, body: DestinationUpdate, p: dict[str, Any] = Depends(admin)):
    with destination_errors():
        if body.url is not None:
            try:
                notifier.validate(body.url)
            except ValueError as e:
                raise destinations.DestinationError(str(e)) from e
        d = destinations.update(did, body.name, body.url)
    audit(p, "destination.update", "destination", did, d["name"], {"url_changed": body.url is not None})
    return _destination_out(d)


@router.delete("/notification-destinations/{did}")
def delete_destination(did: str, p: dict[str, Any] = Depends(admin)):
    with destination_errors():
        d = destinations.delete(did)
    audit(p, "destination.delete", "destination", did, d["name"])
    return {"ok": True}


@router.post("/notification-destinations/{did}/test")
def test_destination(did: str, p: dict[str, Any] = Depends(admin)):
    """Send a short test message and record the outcome on the destination."""
    with destination_errors():
        d = destinations.get(did, with_url=True)
    ok, err = notifier.send(d["url"], "[Lakehouse Studio] Test notification",
                            f"This is a test message for the destination {d['name']}, sent by {p['username']}.", "TEST")
    destinations.record_delivery(did, ok, err)
    audit(p, "destination.test", "destination", did, d["name"], {"ok": ok}, outcome="success" if ok else "failed")
    return {"ok": ok, "error": err}
