# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account identity: users, groups and service principals across every workspace, and which workspaces each belongs to.

Users, groups, roles and tokens are the same records Settings > Identity and access edits (the shared identity file of the control
plane); this API adds what only the account layer knows: the account admin flag, workspace assignment with a role per workspace,
and a safe way to do both. Every route needs the account admin role. Guard rails: the account owner cannot be deleted, deactivated,
stripped of the admin role or of the account admin flag; nobody can do those things to themselves; a change that would take admin
access away from the owner or from the person making it is refused (and undone) with 409.
"""
from typing import Any, Callable

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.account import access, assignments, policies
from app.account.deps import account_admin
from app.auth import passwords, rbac, rbac_admin
from app.auth import store as auth_store
from app.routers.settings import TokenCreate, TokenRotate, TokenUpdate, session_only, store_errors, token_audit_details
from app.stores import account as store
from app.stores import environments as control
from app.stores import settings as settings_store

router = APIRouter()

ADMIN_PERMISSION = "admin.manage"


# ---------------------------------------------------------------- views

def _view(p: dict[str, Any], owner: str) -> dict[str, Any]:
    is_user = p["kind"] == "user"
    return {**p, "account_admin": is_user and rbac.is_account_admin(p["id"]), "is_owner": p["id"] == owner,
            "workspaces": assignments.for_principal(p["id"]), "has_password": auth_store.get_hash(p["id"]) is not None,
            "mfa_enabled": auth_store.mfa_enabled(p["id"]) if is_user else False}


def _one(pid: str, kind: str) -> dict[str, Any]:
    with store_errors():
        p = settings_store.get_principal(pid, kind)
    return _view(p, access.owner_id())


def _many(kind: str, q: str | None) -> list[dict[str, Any]]:
    with store_errors():
        people = settings_store.list_principals(kind, q)
    owner = access.owner_id()
    return [_view(p, owner) for p in people]


# ---------------------------------------------------------------- guard rails

def _protected(actor: dict[str, Any]) -> set[str]:
    """The owner and the acting user, when they hold the admin permission now: they must still hold it after a change."""
    return {i for i in {access.owner_id(), actor["id"]} if rbac.has_permission(i, ADMIN_PERMISSION)}


def _guarded(actor: dict[str, Any], change: Callable[[], Any], undo: Callable[[], Any]) -> Any:
    """Runs `change`; when it leaves the owner or the actor without the admin permission, or fails after the store already committed
    part of it (the store checks that an admin remains after writing), `undo` puts the previous state back."""
    protected = _protected(actor)
    try:
        result = change()
    except Exception:
        undo()
        raise
    if all(rbac.has_permission(i, ADMIN_PERMISSION) for i in protected):
        return result
    undo()
    raise store.Conflict("This would take the admin role away from the account owner or from you. Keep at least one admin role for both.")


def _not_owner_or_self(pid: str, actor: dict[str, Any], verb: str) -> None:
    """`verb` is "delete" or "deactivate"."""
    if pid == access.owner_id():
        raise store.Conflict(f"The account owner cannot be {verb}d.")
    if pid == actor["id"]:
        raise store.Conflict(f"You cannot {verb} yourself.")


def _ids(refs: list[dict[str, Any]]) -> list[str]:
    return [r["id"] for r in refs]


# ---------------------------------------------------------------- options for pickers

@router.get("/identity/options")
def identity_options(_p: dict[str, Any] = Depends(account_admin)):
    """Roles, groups and workspaces to pick from in the identity pages."""
    with store_errors():
        return {"roles": settings_store.list_roles(), "groups": [{"id": g["id"], "name": g["name"]} for g in settings_store.list_groups()],
                "workspaces": [{"slug": e["slug"], "name": e["name"]} for e in control.list_envs()]}


# ---------------------------------------------------------------- users and service principals

class PrincipalCreate(BaseModel):
    username: str = Field(max_length=320)
    display_name: str = Field("", max_length=100)
    roles: list[str] = []
    groups: list[str] = []
    password: str | None = Field(None, max_length=1000)  # users only: lets them sign in with a local password


class PrincipalUpdate(BaseModel):
    display_name: str | None = Field(None, max_length=100)
    active: bool | None = None
    roles: list[str] | None = None
    groups: list[str] | None = None
    account_admin: bool | None = None  # users only


class WorkspaceRoles(BaseModel):
    slug: str
    roles: list[str]


class WorkspaceAssignments(BaseModel):
    workspaces: list[WorkspaceRoles]


class PasswordBody(BaseModel):
    password: str = Field(max_length=1000)


def create_principal(kind: str, body: PrincipalCreate, actor: dict[str, Any]) -> dict[str, Any]:
    """Create a user or service principal as the console does (guards, account audit entry); also used by the account SCIM API (`api_scim.py`)."""
    if body.password is not None:
        if kind != "user":
            raise store.Invalid("a service principal signs in with a token, not a password")
        problem = passwords.check_policy(body.password, body.username.strip())
        if problem:
            raise store.Invalid(problem)
    with store_errors():
        username = settings_store.normalize_email(body.username) if kind == "user" else body.username
        rbac_admin.guard_role_grant(actor, None, body.roles)
        rbac_admin.guard_group_membership(actor, None, body.groups)
        created = settings_store.create_principal(kind, username, body.display_name, body.roles, body.groups)
    if body.password is not None:
        auth_store.set_hash(created["id"], passwords.hash_password(body.password))
    store.audit(actor["username"], f"{kind}.create", kind, created["id"],
                {"username": created["username"], "roles": [r["name"] for r in created["roles"]], "groups": [g["name"] for g in created["groups"]],
                 "password_set": body.password is not None})
    return _one(created["id"], kind)


def update_principal(kind: str, pid: str, body: PrincipalUpdate, actor: dict[str, Any]) -> dict[str, Any]:
    """Change a user or service principal as the console does (guard rails, undo, account audit entry); also used by the account SCIM API."""
    with store_errors():
        before = settings_store.get_principal(pid, kind)
    owner = access.owner_id()
    if body.active is False and before["active"]:
        _not_owner_or_self(pid, actor, "deactivate")
        with store_errors():
            rbac_admin.guard_target(actor, pid, "deactivate")
    if body.display_name is not None and body.display_name != before["display_name"] and pid != actor["id"]:
        with store_errors():
            rbac_admin.guard_target(actor, pid, "rename")
    if body.account_admin is not None:
        _check_account_admin(before, body.account_admin, body.active, owner, actor)

    held = rbac_admin.account_roles_of(pid)  # what the default-roles form edits; `before["roles"]` also lists roles from groups and single workspaces, which must not become account-wide

    def change() -> dict[str, Any]:
        with store_errors():
            rbac_admin.guard_role_grant(actor, pid, body.roles)
            rbac_admin.guard_group_membership(actor, pid, body.groups)
            return settings_store.update_principal(pid, kind, body.display_name, body.active, body.roles, body.groups)

    def undo() -> None:
        settings_store.update_principal(pid, kind, before["display_name"], before["active"], held, _ids(before["groups"]))

    after = _guarded(actor, change, undo)
    changes: dict[str, Any] = {}
    for key, was, now in (("display_name", before["display_name"], after["display_name"]), ("active", before["active"], after["active"]),
                          ("roles", sorted(r["name"] for r in before["roles"]), sorted(r["name"] for r in after["roles"])),
                          ("groups", sorted(g["name"] for g in before["groups"]), sorted(g["name"] for g in after["groups"]))):
        if was != now:
            changes[key] = {"from": was, "to": now}
    if changes:
        store.audit(actor["username"], f"{kind}.update", kind, pid, {"username": after["username"], **changes})
    if body.account_admin is not None and body.account_admin != access.holds_account_admin(pid):
        with store_errors():
            rbac_admin.set_account_admin(actor, pid, body.account_admin)
        if access.holds_account_admin(pid) != body.account_admin:  # the setting that asks for a second administrator holds the grant back
            raise store.Conflict("Making someone an account admin needs a second administrator's approval. The request was sent and takes effect when another administrator approves it.")
        store.audit(actor["username"], "account_admin.grant" if body.account_admin else "account_admin.revoke", "user", pid, {"username": after["username"]})
    return _one(pid, kind)


def _check_account_admin(target: dict[str, Any], on: bool, active: bool | None, owner: str, actor: dict[str, Any]) -> None:
    """Refuses a change of the account admin flag that is not allowed, before anything is written."""
    if target["kind"] != "user":
        raise store.Invalid("only users can be account admins")
    if on and not (target["active"] if active is None else active):
        raise store.Invalid("an inactive user cannot be made an account admin")
    if not on and target["id"] == owner:
        raise store.Conflict("The account owner always administers the account.")
    if not on and target["id"] == actor["id"]:
        raise store.Conflict("You cannot remove your own account admin role. Ask another account admin.")


def delete_principal(kind: str, pid: str, actor: dict[str, Any]) -> dict[str, Any]:
    """Delete a user or service principal as the console does (assignments, sessions and tokens go too); also used by the account SCIM API."""
    with store_errors():
        before = settings_store.get_principal(pid, kind)
    _not_owner_or_self(pid, actor, "delete")
    with store_errors():
        rbac_admin.guard_target(actor, pid, "delete")
    for slug in sorted(w["slug"] for w in assignments.for_principal(pid)):
        assignments.unassign(slug, pid, actor["username"])
    with store_errors():
        settings_store.delete_principal(pid, kind)
    auth_store.purge_principal(pid)
    store.forget_principal(pid)
    store.audit(actor["username"], f"{kind}.delete", kind, pid, {"username": before["username"]})
    return {"ok": True}


def _workspace_admins(slug: str) -> set[str]:
    return set(rbac.holders(ADMIN_PERMISSION, slug))


def _assign(kind: str, pid: str, body: WorkspaceAssignments, actor: dict[str, Any]) -> dict[str, Any]:
    """Replace this principal's workspace membership: listed workspaces are assigned (with the listed roles there), the rest are removed.
    A workspace never loses its last administrator, and you keep your own admin access wherever you have it."""
    with store_errors():
        person = settings_store.get_principal(pid, kind)
    roles = {r["name"] for r in settings_store.list_roles()}
    desired: dict[str, list[str]] = {}
    for item in body.workspaces:
        control.get_env(item.slug)
        if item.slug in desired:
            raise store.Invalid(f"workspace listed twice: {item.slug}")
        clean = sorted({r.strip() for r in item.roles if r.strip()})
        if not clean:
            raise store.Invalid(f"choose at least one role for {item.slug}")
        unknown = [r for r in clean if r not in roles]
        if unknown:
            raise store.Invalid(f"unknown roles: {', '.join(unknown)}")
        desired[item.slug] = clean
    current = {w["slug"]: w["roles"] for w in assignments.for_principal(pid)}
    removed = [s for s in current if s not in desired]
    changed = [s for s, r in desired.items() if sorted(current.get(s, [])) != r]
    for slug in [*changed, *removed]:
        was_admin = pid in _workspace_admins(slug)
        now_admin = person["active"] and assignments.would_stay_admin(slug, pid, desired.get(slug))  # removing the assignment leaves the account-wide and group roles
        if was_admin and not now_admin:
            if pid == actor["id"]:
                raise store.Conflict(f"This would remove your own admin access to {slug}. Ask another admin to change it.")
            if _workspace_admins(slug) == {pid}:
                raise store.Conflict(f"{slug} would be left without an administrator. Keep at least one member with the Admin role there.")
    for slug in changed:
        assignments.assign(slug, pid, desired[slug], actor["username"])
    for slug in removed:
        assignments.unassign(slug, pid, actor["username"])
    return _one(pid, kind)


@router.get("/users")
def list_users(q: str | None = None, _p: dict[str, Any] = Depends(account_admin)):
    return _many("user", q)


@router.post("/users", status_code=201)
def create_user(body: PrincipalCreate, p: dict[str, Any] = Depends(account_admin)):
    return create_principal("user", body, p)


@router.get("/users/{pid}")
def get_user(pid: str, _p: dict[str, Any] = Depends(account_admin)):
    return _one(pid, "user")


@router.patch("/users/{pid}")
def update_user(pid: str, body: PrincipalUpdate, p: dict[str, Any] = Depends(account_admin)):
    return update_principal("user", pid, body, p)


@router.delete("/users/{pid}")
def delete_user(pid: str, p: dict[str, Any] = Depends(account_admin)):
    return delete_principal("user", pid, p)


@router.put("/users/{pid}/workspaces")
def put_user_workspaces(pid: str, body: WorkspaceAssignments, p: dict[str, Any] = Depends(account_admin)):
    return _assign("user", pid, body, p)


@router.post("/users/{pid}/password")
def set_user_password(pid: str, body: PasswordBody, p: dict[str, Any] = Depends(account_admin)):
    """Set or reset a local password. The user is signed out everywhere (trusted devices included) and must choose their own password at the next sign-in. Your own
    password changes under Settings > User > Profile. The owner and other account admins are reset only by the owner."""
    with store_errors():
        target = settings_store.get_principal(pid, "user")
        if pid == p["id"]:
            raise store.Conflict("Change your own password under Settings > User > Profile.")
        rbac_admin.guard_target(p, pid, "reset the password of")
    problem = passwords.check_policy(body.password, target["username"], display_name=target["display_name"], principal_id=pid)
    if problem:
        raise store.Invalid(problem)
    auth_store.set_password(pid, passwords.hash_password(body.password), must_change=True, history=policies.password_policy()["history"])
    auth_store.revoke_principal_sessions(pid)
    auth_store.revoke_trusted_devices(pid)
    store.audit(p["username"], "user.password.reset", "user", pid, {"username": target["username"]})
    return {"ok": True}


@router.post("/users/{pid}/mfa/reset")
def reset_user_mfa(pid: str, p: dict[str, Any] = Depends(account_admin)):
    """Remove every second factor of a user who lost their device and recovery codes. They are signed out everywhere (trusted devices included). The owner and other
    account admins are reset only by the owner."""
    with store_errors():
        target = settings_store.get_principal(pid, "user")
        if pid == p["id"]:
            raise store.Conflict("Ask another account admin to reset your second factor.")
        rbac_admin.guard_target(p, pid, "reset the second factor of")
    auth_store.clear_mfa(pid)
    auth_store.revoke_principal_sessions(pid)
    auth_store.revoke_trusted_devices(pid)
    store.audit(p["username"], "user.mfa.reset", "user", pid, {"username": target["username"]})
    return {"ok": True}


@router.get("/service-principals")
def list_service_principals(q: str | None = None, _p: dict[str, Any] = Depends(account_admin)):
    return _many("service_principal", q)


@router.post("/service-principals", status_code=201)
def create_service_principal(body: PrincipalCreate, p: dict[str, Any] = Depends(account_admin)):
    return create_principal("service_principal", body, p)


@router.get("/service-principals/{pid}")
def get_service_principal(pid: str, _p: dict[str, Any] = Depends(account_admin)):
    return _one(pid, "service_principal")


@router.patch("/service-principals/{pid}")
def update_service_principal(pid: str, body: PrincipalUpdate, p: dict[str, Any] = Depends(account_admin)):
    return update_principal("service_principal", pid, body, p)


@router.delete("/service-principals/{pid}")
def delete_service_principal(pid: str, p: dict[str, Any] = Depends(account_admin)):
    return delete_principal("service_principal", pid, p)


@router.put("/service-principals/{pid}/workspaces")
def put_service_principal_workspaces(pid: str, body: WorkspaceAssignments, p: dict[str, Any] = Depends(account_admin)):
    return _assign("service_principal", pid, body, p)


@router.get("/service-principals/{pid}/tokens")
def list_service_principal_tokens(pid: str, _p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        settings_store.get_principal(pid, "service_principal")
        return settings_store.list_tokens(pid)


@router.post("/service-principals/{pid}/tokens", status_code=201)
def issue_service_principal_token(pid: str, body: TokenCreate, request: Request, p: dict[str, Any] = Depends(account_admin)):
    """Issue a token for the service principal. The secret is in this response only; it is stored as a hash. `body.principal_id` is ignored: the path decides."""
    session_only(request, "create other tokens")
    with store_errors():
        target = settings_store.get_principal(pid, "service_principal")
        token, plain = settings_store.create_token(pid, creator=p, comment=body.comment, lifetime_days=body.lifetime_days, no_expiry=body.no_expiry, preset=body.preset,
                                                   scopes=body.scopes, all_permissions=body.all_permissions, allow_admin=body.allow_admin_scopes,
                                                   ip_allowlist=body.ip_allowlist, environments=body.environments, rate_class=body.rate_class)
    store.audit(p["username"], "service_principal.token.issue", "service_principal", pid, {"username": target["username"], "prefix": token["prefix"], **token_audit_details(token)})
    return {**token, "token": plain}


def _own_token(pid: str, tid: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(service principal, token) after checking the token belongs to that service principal."""
    target = settings_store.get_principal(pid, "service_principal")
    token = settings_store.get_token(tid)
    if token["principal_id"] != pid:
        raise settings_store.NotFound("token not found")
    return target, token


@router.patch("/service-principals/{pid}/tokens/{tid}")
def update_service_principal_token(pid: str, tid: str, body: TokenUpdate, request: Request, p: dict[str, Any] = Depends(account_admin)):
    """Narrow a service principal's token (fewer scopes, a tighter address list, fewer environments, a stricter rate class, an earlier expiry)."""
    session_only(request, "change tokens")
    with store_errors():
        target, before = _own_token(pid, tid)
        token = settings_store.update_token(tid, editor=p, **body.model_dump(exclude_unset=True))
    store.audit(p["username"], "service_principal.token.update", "service_principal", pid,
                {"username": target["username"], "prefix": token["prefix"], "before": token_audit_details(before), "after": token_audit_details(token)})
    return token


@router.post("/service-principals/{pid}/tokens/{tid}/rotate")
def rotate_service_principal_token(pid: str, tid: str, body: TokenRotate, request: Request, p: dict[str, Any] = Depends(account_admin)):
    """A new secret for the token; the old one stops working at once. A legacy token must choose scopes."""
    session_only(request, "rotate tokens")
    with store_errors():
        target, before = _own_token(pid, tid)
        token, plain = settings_store.rotate_token(tid, editor=p, comment=body.comment, lifetime_days=body.lifetime_days, preset=body.preset, scopes=body.scopes,
                                                   all_permissions=body.all_permissions, allow_admin=body.allow_admin_scopes, ip_allowlist=body.ip_allowlist,
                                                   environments=body.environments, rate_class=body.rate_class)
    store.audit(p["username"], "service_principal.token.rotate", "service_principal", pid,
                {"username": target["username"], "prefix": token["prefix"], "before": token_audit_details(before), "after": token_audit_details(token)})
    return {**token, "token": plain}


@router.delete("/service-principals/{pid}/tokens/{tid}")
def revoke_service_principal_token(pid: str, tid: str, p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        target, token = _own_token(pid, tid)
        settings_store.revoke_token(tid)
    store.audit(p["username"], "service_principal.token.revoke", "service_principal", pid, {"username": target["username"], "prefix": token["prefix"]})
    return {"ok": True}


# ---------------------------------------------------------------- groups

class GroupCreate(BaseModel):
    name: str = Field(max_length=100)
    description: str = Field("", max_length=300)
    members: list[str] = []
    roles: list[str] = []
    external_id: str | None = Field(None, max_length=200)  # the group's id in the identity provider (SCIM externalId)


class GroupUpdate(BaseModel):
    name: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=300)
    members: list[str] | None = None
    roles: list[str] | None = None
    external_id: str | None = Field(None, max_length=200)


def _group_summary(g: dict[str, Any]) -> dict[str, Any]:
    return {"members": sorted(m["username"] for m in g["members"]), "roles": sorted(r["name"] for r in g["roles"])}


def _admin_without_group(pid: str, gid: str) -> bool:
    """Would this principal still hold the admin permission if group `gid` disappeared?"""
    person = settings_store.get_principal(pid)
    if not person["active"]:
        return False
    return rbac.holds_without_group(pid, gid, ADMIN_PERMISSION)


def create_group_record(actor: dict[str, Any], name: str, description: str, members: list[str], roles: list[str], external_id: str | None = None) -> dict[str, Any]:
    """Create a group as the console does (guards, account audit entry); also used by the account SCIM API."""
    with store_errors():
        rbac_admin.guard_role_grant(actor, None, roles)
        g = settings_store.create_group(name, description, members, roles, external_id=external_id)
    store.audit(actor["username"], "group.create", "group", g["id"], {"name": g["name"], **_group_summary(g)})
    return g


def update_group_record(actor: dict[str, Any], gid: str, body: GroupUpdate) -> dict[str, Any]:
    """Change a group as the console does (guard rails, undo, account audit entry); also used by the account SCIM API."""
    with store_errors():
        before = settings_store.get_group(gid)

    def change() -> dict[str, Any]:
        with store_errors():
            rbac_admin.guard_role_grant(actor, gid, body.roles)
            rbac_admin.guard_member_change(actor, gid, body.members)
            return settings_store.update_group(gid, body.name, body.description, body.members, body.roles, body.external_id)

    def undo() -> None:
        settings_store.update_group(gid, before["name"], before["description"], _ids(before["members"]), _ids(before["roles"]), before["external_id"] or "")

    after = _guarded(actor, change, undo)
    changes = {k: {"from": was, "to": now} for k, was, now in (("name", before["name"], after["name"]), ("description", before["description"], after["description"]),
                                                               ("external_id", before["external_id"], after["external_id"]),
                                                               ("members", _group_summary(before)["members"], _group_summary(after)["members"]),
                                                               ("roles", _group_summary(before)["roles"], _group_summary(after)["roles"])) if was != now}
    if changes:
        store.audit(actor["username"], "group.update", "group", gid, {"name": after["name"], **changes})
    return after


def _member_names(g: dict[str, Any]) -> list[str]:
    """People and service principals by user name, nested groups as `group:<name>`."""
    return sorted([m["username"] for m in g["members"]] + [f"group:{c['name']}" for c in g["child_groups"]])


def _keep_admin(actor: dict[str, Any], gid: str, removed: list[str]) -> None:
    """Taking someone (or a nested group and everyone in it) out of group `gid` must not take the admin permission away from the account owner or from the person
    doing it, the rule `_guarded` applies to the other group changes. Refused before anything is written."""
    for pid in _protected(actor):
        reached = rbac.group_ids(pid)
        if any(r == pid or r in reached for r in removed) and not _admin_without_group(pid, gid):
            raise store.Conflict("This would take the admin role away from the account owner or from you. Keep at least one admin role for both.")


def change_group_members(actor: dict[str, Any], gid: str, add: list[str], remove: list[str]) -> dict[str, Any]:
    """Add people, service principals or groups to a group, or take them out, as `rbac_admin.change_group_members` does it (nesting, cycles, approval for a group that
    holds an administrative role: the answer is then `{"pending": approval}`), with the console's admin guard rail and account audit entry. Used by the account SCIM API."""
    with store_errors():
        before = settings_store.get_group(gid)
        _keep_admin(actor, gid, remove)
        done = rbac_admin.change_group_members(actor, gid, add=add, remove=remove)
    if "pending" not in done and _member_names(before) != _member_names(done):
        store.audit(actor["username"], "group.update", "group", gid, {"name": done["name"], "members": {"from": _member_names(before), "to": _member_names(done)}})
    return done


def delete_group_record(actor: dict[str, Any], gid: str) -> None:
    """Delete a group as the console does (never the one that gives the owner or you the admin role, account audit entry); also used by the account SCIM API."""
    with store_errors():
        g = settings_store.get_group(gid)
        rbac_admin.require_group_standing(actor, gid, "delete a group that holds roles")
    for pid in _protected(actor):
        if pid in _ids(g["members"]) and not _admin_without_group(pid, gid):
            raise store.Conflict("Deleting this group would take the admin role away from the account owner or from you.")
    with store_errors():
        settings_store.delete_group(gid)
    store.audit(actor["username"], "group.delete", "group", gid, {"name": g["name"], **_group_summary(g)})


@router.get("/groups")
def list_groups(q: str | None = None, _p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        return settings_store.list_groups(q)


@router.post("/groups", status_code=201)
def create_group(body: GroupCreate, p: dict[str, Any] = Depends(account_admin)):
    return create_group_record(p, body.name, body.description, body.members, body.roles, body.external_id)


@router.get("/groups/{gid}")
def get_group(gid: str, _p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        return settings_store.get_group(gid)


@router.patch("/groups/{gid}")
def update_group(gid: str, body: GroupUpdate, p: dict[str, Any] = Depends(account_admin)):
    return update_group_record(p, gid, body)


@router.delete("/groups/{gid}")
def delete_group(gid: str, p: dict[str, Any] = Depends(account_admin)):
    delete_group_record(p, gid)
    return {"ok": True}
