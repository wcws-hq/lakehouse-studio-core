# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/account/workspaces`: workspace lifecycle, settings and membership in the account console (account admins only).

A workspace is an environment (`app/env`). Creating, cloning and deleting go through `app.env.provision`, the same code as
Settings > Environments; the account store adds the label, region, owner, suspension and access restriction.
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.account import assignments
from app.account.deps import account_admin
from app.auth import rbac
from app.env import provision
from app.stores import account as store
from app.stores import environments as control
from app.stores import settings as settings_store

router = APIRouter()


def _manager():
    # control_api imports the account router at import time, so it cannot be imported here at module level.
    from app.env import control_api
    return control_api.manager


def _view(request: Request, env: dict[str, Any], state: dict[str, Any] | None = None) -> dict[str, Any]:
    slug = env["slug"]
    state = state or store.workspace_state(slug)
    st = _manager().status(slug)
    return {"slug": slug, "name": env["name"], "description": env["description"], "color": env["color"], "status": st["status"], "last_error": st["last_error"],
            "region": state["region"], "label": state["label"], "url": f"{str(request.base_url).rstrip('/')}/__env/{slug}", "created_at": env["created_at"],
            "owner": state["owner"], "protected": env["protected"], "read_only": env["read_only"], "deploy_freeze": env["deploy_freeze"],
            "suspended": state["suspended"], "suspended_at": state["suspended_at"], "restrict_access": state["restrict_access"],
            "is_default": env["is_default"], "member_count": len(store.member_ids(slug)), "port_offset": env["port_offset"],
            "run_schedulers": env["run_schedulers"]}


@router.get("/workspaces")
async def list_workspaces(request: Request, _p: dict = Depends(account_admin)):
    states = store.all_workspace_states()
    return {"items": [_view(request, e, states.get(e["slug"]) or store.workspace_state(e["slug"])) for e in control.list_envs()]}


class WorkspaceCreate(provision.CreateBody):
    region: str = Field("", max_length=80)
    label: str = Field("", max_length=80)


@router.post("/workspaces", status_code=201)
async def create_workspace(request: Request, body: WorkspaceCreate, p: dict = Depends(account_admin)):
    env = await provision.create(_manager(), body, p["username"], region=body.region.strip(), label=body.label.strip())
    return _view(request, env)


@router.get("/workspaces/{slug}")
async def get_workspace(slug: str, request: Request, _p: dict = Depends(account_admin)):
    return _view(request, control.get_env(slug))


class WorkspacePatch(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = None
    description: str | None = None
    color: str | None = None
    label: str | None = Field(None, max_length=80)
    region: str | None = Field(None, min_length=1, max_length=80)
    restrict_access: bool | None = None


@router.patch("/workspaces/{slug}")
async def update_workspace(slug: str, request: Request, body: WorkspacePatch, p: dict = Depends(account_admin)):
    before_env, before_state = control.get_env(slug), store.workspace_state(slug)
    patch = body.model_dump(exclude_none=True)
    env_patch = {k: v for k, v in patch.items() if k in ("name", "description", "color")}
    state_patch = {k: v for k, v in patch.items() if k in ("label", "region", "restrict_access")}
    env = control.update_env(slug, env_patch) if env_patch else before_env
    state = store.set_workspace_state(slug, **state_patch) if state_patch else before_state
    old, new = {**before_env, **before_state}, {**env, **state}
    changes = {k: {"from": old[k], "to": new[k]} for k in patch if old[k] != new[k]}
    if changes:
        control.audit(p["username"], "environment.update", slug, {"changes": changes})
        store.audit(p["username"], "workspace.update", "workspace", slug, {"changes": changes})
    return _view(request, env, state)


@router.post("/workspaces/{slug}/suspend")
async def suspend_workspace(slug: str, request: Request, p: dict = Depends(account_admin)):
    env = control.get_env(slug)
    if env["is_default"]:
        raise HTTPException(status_code=409, detail="The default workspace cannot be suspended, because requests with no workspace chosen go to it. Make another workspace the default first.")
    state = store.set_workspace_state(slug, suspended=True)
    await _manager().stop(slug)
    control.audit(p["username"], "environment.suspend", slug)
    store.audit(p["username"], "workspace.suspend", "workspace", slug, {"name": env["name"]})
    return _view(request, env, state)


@router.post("/workspaces/{slug}/resume")
async def resume_workspace(slug: str, request: Request, p: dict = Depends(account_admin)):
    env = control.get_env(slug)
    state = store.set_workspace_state(slug, suspended=False)
    await _manager().start(slug)
    control.audit(p["username"], "environment.resume", slug)
    store.audit(p["username"], "workspace.resume", "workspace", slug, {"name": env["name"]})
    return _view(request, env, state)


@router.delete("/workspaces/{slug}")
async def delete_workspace(slug: str, confirm: str = "", delete_data: bool = False, p: dict = Depends(account_admin)):
    env = control.get_env(slug)
    provision.typed_confirmation(env, confirm, "Deleting")
    await provision.delete(_manager(), env, p["username"], delete_data=delete_data)
    return {"ok": True}


# ---------------------------------------------------------------- members

class MemberItem(BaseModel):
    principal_id: str
    roles: list[str]


class MembersBody(BaseModel):
    items: list[MemberItem]


def _admins(slug: str) -> set[str]:
    """Principals who can administer the workspace (admin.manage there, from any assignment)."""
    return set(rbac.holders("admin.manage", slug))


def _members_view(slug: str) -> dict[str, Any]:
    items = assignments.for_workspace(slug)
    assigned = {m["principal_id"] for m in items}
    candidates = [{"id": x["id"], "username": x["username"], "display_name": x["display_name"] or x["username"], "kind": x["kind"]}
                  for kind in ("user", "service_principal") for x in settings_store.list_principals(kind) if x["active"] and x["id"] not in assigned]
    return {"items": items, "candidates": candidates, "roles": [r["name"] for r in settings_store.list_roles()]}


@router.get("/workspaces/{slug}/members")
async def get_members(slug: str, _p: dict = Depends(account_admin)):
    control.get_env(slug)
    return _members_view(slug)


@router.put("/workspaces/{slug}/members")
async def put_members(slug: str, body: MembersBody, p: dict = Depends(account_admin)):
    """Replace the workspace's membership with `items`: new ones are assigned, changed ones get their new roles, the rest are removed.
    The workspace always keeps an administrator and the acting user keeps their own admin access."""
    control.get_env(slug)
    roles = {r["name"] for r in settings_store.list_roles()}
    desired: dict[str, list[str]] = {}
    for it in body.items:
        if it.principal_id in desired:
            raise store.Invalid(f"listed twice: {it.principal_id}")
        clean = sorted({r.strip() for r in it.roles if r.strip()})
        if not clean:
            raise store.Invalid("choose at least one role for each member")
        unknown = [r for r in clean if r not in roles]
        if unknown:
            raise store.Invalid(f"unknown roles: {', '.join(unknown)}")
        try:
            settings_store.get_principal(it.principal_id)
        except settings_store.StoreError as e:
            raise store.NotFound(f"unknown user or service principal: {it.principal_id}") from e
        desired[it.principal_id] = clean
    current = {m["principal_id"]: m["roles"] for m in assignments.for_workspace(slug)}
    removed = [pid for pid in current if pid not in desired]
    changed = [pid for pid, r in desired.items() if sorted(current.get(pid, [])) != r]

    before = _admins(slug)
    after = set(before)
    for pid in [*changed, *removed]:
        admin = assignments.would_stay_admin(slug, pid, desired.get(pid))  # without an assignment here they keep the account-wide and group roles
        (after.add if admin else after.discard)(pid)
    if before and not after:
        raise HTTPException(status_code=409, detail="This would leave the workspace without an administrator. Keep at least one member with the Admin role.")
    if p["id"] in before and p["id"] not in after:
        raise HTTPException(status_code=409, detail="This would remove your own admin access to the workspace. Ask another admin to change it.")

    for pid in changed:
        assignments.assign(slug, pid, desired[pid], p["username"])
    for pid in removed:
        assignments.unassign(slug, pid, p["username"])
    if changed or removed:
        control.audit(p["username"], "environment.access", slug, {"assigned": {pid: desired[pid] for pid in changed}, "removed": removed})
    return _members_view(slug)
