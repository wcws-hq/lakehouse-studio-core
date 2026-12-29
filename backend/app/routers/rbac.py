# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Access API: the permission registry, roles, role assignments, groups' owners and nesting, approvals, explain, effective access and access reviews.

Everyone signed in may read the registry and the role list (the role picker and share dialogs need them) and ask why they themselves hold something.
Changing roles, assignments and nesting needs `identity.manage` (every Admin holds it); a group's owners may change that group's membership and nothing else.
Decisions come from `app.auth.rbac`, writes from `app.auth.rbac_admin`; this module only maps them to HTTP.
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictBool, StrictInt

from app.auth import permissions as perms
from app.auth import rbac, rbac_admin
from app.pagination_routes import bounded, paged
from app.routers.settings import audit, current_principal, session_only, store_errors
from app.stores import environments as control
from app.stores import settings as store

router = APIRouter(prefix="/api/rbac", tags=["access"])


def _managers(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    if not rbac.has_any(p["id"], "identity.manage", "admin.manage"):
        audit(p, "permission.denied", details={"permission": "identity.manage"}, outcome="denied")
        raise HTTPException(status_code=403, detail="requires permission identity.manage")
    return p


def _readers(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """Who may see the people behind roles and groups (who edited a role, every group): identity.read, identity.manage or admin.manage."""
    if not rbac.has_any(p["id"], "identity.read", "identity.manage", "admin.manage"):
        audit(p, "permission.denied", details={"permission": "identity.read or identity.manage or admin.manage"}, outcome="denied")
        raise HTTPException(status_code=403, detail="requires permission identity.read or identity.manage or admin.manage")
    return p


# ---------------------------------------------------------------------------------------------------------------------------------- registry


@router.get("/registry", **bounded("fixed catalogue of permissions, object kinds, levels and scopes defined in code (app.auth.permissions)"))
def registry(p: dict[str, Any] = Depends(current_principal)):
    """What roles are made of: permissions by area (with plain-language descriptions and risk), the object kinds with their levels, scopes and settings."""
    return {
        "areas": [{"id": a.id, "label": a.label, "description": a.description} for a in perms.AREAS],
        "permissions": [{"key": x.key, "area": x.area, "label": x.label, "description": x.description, "risk": x.risk, "account": x.account} for x in perms.PERMISSION_LIST],
        "risks": list(perms.RISKS),
        "object_kinds": [{"kind": k.kind, "label": k.label, "levels": list(k.levels), "shared": k.shared, "follows_setting": k.follows_setting, "parent": k.parent} for k in perms.OBJECT_KIND_LIST],
        "scope_types": list(perms.SCOPE_TYPES),
        "workspaces": [{"slug": e["slug"], "name": e["name"]} for e in control.list_envs()],
        "entitlements": [{"name": e.name, "label": e.label, "description": e.description, "permissions": list(e.permissions), "risk": perms.risk_of(e.permissions)} for e in perms.ENTITLEMENT_LIST],
        "protected_roles": sorted(perms.PROTECTED_ROLES),
        "active_workspace": rbac.active_slug(),
        "settings": rbac_admin.get_settings(),
    }


@router.get("/entitlements", **bounded("fixed catalogue of the four entitlements defined in code (app.auth.permissions)"))
def list_entitlements(p: dict[str, Any] = Depends(_readers)):
    """The entitlements (named bundles of permissions), each with the roles that include it whole and who holds an explicit grant of it in the active workspace. Explicit
    grants are changed on the person, service principal or group (`entitlements` of PATCH /api/settings/users/{id}, .../service-principals/{id}, .../groups/{id}) or through SCIM."""
    return rbac_admin.entitlement_overview()


# ------------------------------------------------------------------------------------------------------------------------------------ roles


class RoleBody(BaseModel):
    name: str | None = None
    description: str | None = None
    permissions: list[str] | None = None
    note: str = ""


class CloneBody(BaseModel):
    name: str | None = None


class ImpactBody(BaseModel):
    permissions: list[str] | None = None  # None: what if the role were deleted


@router.get("/roles", **paged(None))
def list_roles(p: dict[str, Any] = Depends(current_principal)):
    return [{**r, "usage": rbac_admin.role_usage(r["id"], brief=True)} for r in store.list_roles()]


@router.post("/roles", status_code=201)
def create_role(body: RoleBody, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        return rbac_admin.create_role(p, body.name or "", body.description or "", body.permissions or [])


@router.get("/roles/{rid}")
def get_role(rid: str, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        return rbac_admin.role_view(rid)


@router.patch("/roles/{rid}")
def update_role(rid: str, body: RoleBody, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        return rbac_admin.update_role(p, rid, body.name, body.description, body.permissions, body.note)


@router.delete("/roles/{rid}")
def delete_role(rid: str, reassign_to: str | None = None, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        rbac_admin.delete_role(p, rid, reassign_to)
    return {"ok": True}


@router.post("/roles/{rid}/clone", status_code=201)
def clone_role(rid: str, body: CloneBody, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        return rbac_admin.clone_role(p, rid, body.name)


@router.get("/roles/{rid}/usage", **paged("items", ident=("assignment_id",)))
def role_usage(rid: str, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        return rbac_admin.role_usage(rid)


@router.get("/roles/{rid}/versions", **paged(None, ident=("version",)))
def role_versions(rid: str, p: dict[str, Any] = Depends(_readers)):
    with store_errors():
        return rbac_admin.role_versions(rid)


@router.post("/roles/{rid}/impact")
def role_impact(rid: str, body: ImpactBody, p: dict[str, Any] = Depends(_managers)):
    """Preview: who would change effective access if the role held these permissions (or were deleted). Changes nothing."""
    with store_errors():
        return rbac_admin.impact_of_role_change(rid, body.permissions)


# ----------------------------------------------------------------------------------------------------------------------------- assignments


class AssignmentBody(BaseModel):
    principal_id: str
    role_id: str
    scope_type: str = "workspace"
    scope_id: str | None = None
    effect: str = "allow"
    expires_at: str | None = None
    days: int | None = Field(default=None, ge=1, le=3650)
    note: str = Field(default="", max_length=200)


class BulkBody(BaseModel):
    principal_ids: list[str] = Field(min_length=1, max_length=500)
    role_id: str
    scope_type: str = "workspace"
    scope_id: str | None = None
    effect: str = "allow"
    expires_at: str | None = None
    days: int | None = Field(default=None, ge=1, le=3650)
    note: str = Field(default="", max_length=200)


class AssignmentPatch(BaseModel):
    expires_at: str | None = None
    days: int | None = Field(default=None, ge=1, le=3650)
    clear_expiry: bool = False
    note: str | None = Field(default=None, max_length=200)


@router.get("/assignments", **paged(None))
def list_assignments(principal_id: str | None = None, role_id: str | None = None, scope_type: str | None = None, scope_id: str | None = None,
                     include_expired: bool = True, p: dict[str, Any] = Depends(current_principal)):
    """Role assignments, filtered. Needs identity.manage at the scope asked about (workspace or account), or the account admin role."""
    if scope_type and (scope_type == "account" or scope_id):
        with store_errors():
            rbac_admin.require_manager(p, scope_type, scope_id)
    elif not (rbac.has_any(p["id"], "identity.manage", "admin.manage") or rbac.is_account_admin(p["id"])):
        raise HTTPException(status_code=403, detail="requires permission identity.manage")
    return rbac_admin.list_assignments(principal_id=principal_id, role_id=role_id, scope_type=scope_type, scope_id=scope_id, include_expired=include_expired)


@router.post("/assignments", status_code=201)
def create_assignment(body: AssignmentBody, request: Request, p: dict[str, Any] = Depends(current_principal)):
    session_only(request, "change who holds roles")
    with store_errors():
        return rbac_admin.create_assignment(p, body.principal_id, body.role_id, body.scope_type, body.scope_id, effect=body.effect,
                                            expires_at=body.expires_at, days=body.days, note=body.note)


@router.post("/assignments/bulk")
def bulk_assignments(body: BulkBody, request: Request, p: dict[str, Any] = Depends(current_principal)):
    session_only(request, "change who holds roles")
    with store_errors():
        return rbac_admin.bulk_assign(p, body.principal_ids, body.role_id, body.scope_type, body.scope_id, effect=body.effect,
                                      expires_at=body.expires_at, days=body.days, note=body.note)


@router.patch("/assignments/{aid}")
def update_assignment(aid: str, body: AssignmentPatch, request: Request, p: dict[str, Any] = Depends(current_principal)):
    session_only(request, "change who holds roles")
    with store_errors():
        return rbac_admin.update_assignment(p, aid, expires_at=body.expires_at, days=body.days, clear_expiry=body.clear_expiry, note=body.note)


@router.delete("/assignments/{aid}")
def delete_assignment(aid: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    session_only(request, "change who holds roles")
    with store_errors():
        rbac_admin.delete_assignment(p, aid)
    return {"ok": True}


# -------------------------------------------------------------------------------------------------------------------------------- approvals


class DecisionBody(BaseModel):
    approve: bool
    reason: str = Field(default="", max_length=300)


class SettingsBody(BaseModel):
    require_admin_approval: StrictBool | None = None
    max_assignment_days: StrictInt | None = None  # strict: JSON true must not pass as 1 day, nor "yes" as true


@router.get("/approvals", **paged(None))
def list_approvals(status: str | None = None, p: dict[str, Any] = Depends(_managers)):
    return rbac_admin.list_approvals(status)


@router.post("/approvals/{aid}/decision")
def decide_approval(aid: str, body: DecisionBody, request: Request, p: dict[str, Any] = Depends(_managers)):
    session_only(request, "decide access requests")
    with store_errors():
        return rbac_admin.decide_approval(p, aid, body.approve, body.reason)


@router.get("/settings")
def get_settings(p: dict[str, Any] = Depends(_managers)):
    return rbac_admin.get_settings()


@router.put("/settings")
def put_settings(body: SettingsBody, request: Request, p: dict[str, Any] = Depends(_managers)):
    session_only(request, "change access settings")
    with store_errors():
        return rbac_admin.update_settings(p, body.model_dump(exclude_none=True))


# ------------------------------------------------------------------------------------------------------------------------ explain and effective


def _self_or_manager(p: dict[str, Any], pid: str) -> None:
    if pid != p["id"] and not rbac.has_any(p["id"], "identity.manage", "admin.manage"):
        raise HTTPException(status_code=403, detail="requires permission identity.manage to look at someone else's access")


@router.get("/explain")
def explain(principal_id: str, permission: str | None = None, kind: str | None = None, object: str | None = None, needed: str | None = None,
            workspace: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Why does this person hold (or not hold) a permission, an object level, or both? Returns the chain of grants and denials that decided it."""
    _self_or_manager(p, principal_id)
    if permission and permission not in perms.PERMISSIONS:
        raise HTTPException(status_code=422, detail=f"unknown permission: {permission}")
    if kind and kind not in perms.OBJECT_KINDS:
        raise HTTPException(status_code=422, detail=f"unknown object kind: {kind}")
    if not permission and not (kind and object and needed):
        raise HTTPException(status_code=422, detail="give a permission, or kind, object and needed")
    if not rbac.principal_exists(principal_id):
        raise HTTPException(status_code=404, detail="principal not found")
    if workspace and control.find_env(workspace) is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return rbac.explain(principal_id, permission=permission, kind=kind, obj=object, needed=needed, env=workspace)


@router.get("/effective/principal/{pid}")
def effective_principal(pid: str, workspace: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Everything one person holds in a workspace and where each permission comes from."""
    _self_or_manager(p, pid)
    if not rbac.principal_exists(pid):
        raise HTTPException(status_code=404, detail="principal not found")
    return rbac.effective_access_of_principal(pid, workspace)


@router.get("/effective/object", **paged("principals"))
def effective_object(kind: str, object: str, needed: str | None = None, workspace: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Who holds `needed` (default: the strongest level) on one object, with the reason for each. For people who manage the object or manage identity."""
    spec = perms.OBJECT_KINDS.get(kind)
    if spec is None:
        raise HTTPException(status_code=422, detail=f"unknown object kind: {kind}")
    level = needed or spec.levels[-1]
    if level not in spec.levels:
        raise HTTPException(status_code=422, detail=f"level must be one of {', '.join(spec.levels)}")
    if not (rbac.has_any(p["id"], "identity.manage", "admin.manage") or rbac.can_object(p["id"], kind, object, spec.levels[-1])):
        raise HTTPException(status_code=403, detail="requires identity.manage or the strongest level on the object")
    return {"kind": kind, "object": object, "needed": level, "levels": list(spec.levels), "chain": [{"kind": k, "id": o} for k, o in rbac.chain_of(kind, object)],
            "principals": rbac.who_can(kind, object, level, workspace)}


# ----------------------------------------------------------------------------------------------------------------------------------- reviews


@router.get("/reviews", **paged("items", ident=("id",)))
def reviews(workspace: str | None = None, stale_days: int = Query(rbac_admin.STALE_DAYS, ge=1, le=3650), p: dict[str, Any] = Depends(_managers)):
    """Who has what, how they got it, when it expires and when they last used the workspace. Flags: admin, stale, never_used, expires_soon, expired, inactive."""
    rows = rbac_admin.access_report(workspace=workspace, stale_days=stale_days)
    return {"items": rows, "count": len(rows), "flagged": sum(1 for r in rows if r["flags"])}


@router.get("/reviews.csv")
def reviews_csv(workspace: str | None = None, p: dict[str, Any] = Depends(_managers)):
    rows = rbac_admin.access_report(workspace=workspace)
    audit(p, "rbac.review.export", "rbac", details={"rows": len(rows), "workspace": workspace})
    return Response(rbac_admin.report_csv(rows), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="access-review.csv"'})


# ------------------------------------------------------------------------------------------------------------------------------------ groups


class OwnersBody(BaseModel):
    owners: list[str]


class MembersBody(BaseModel):
    add: list[str] = []
    remove: list[str] = []


class ChildrenBody(BaseModel):
    children: list[str]


@router.get("/groups/tree", **paged("roots"))
def group_tree(p: dict[str, Any] = Depends(current_principal)):
    """Groups as a forest: each node lists its direct people, owners, roles and child groups. A group nested in several parents appears under each. People who
    cannot read the directory (no identity.read, identity.manage or admin.manage) see only the groups they own."""
    groups = {g["id"]: g for g in store.list_groups()}
    owned = {gid for gid in groups if rbac_admin.is_group_owner(p["id"], gid)}
    visible = groups if rbac.has_any(p["id"], "identity.read", "identity.manage", "admin.manage") else {gid: groups[gid] for gid in owned}

    def node(gid: str, path: tuple[str, ...]) -> dict[str, Any]:
        g = groups[gid]
        return {"id": gid, "name": g["name"], "description": g["description"], "source": g["source"], "external_id": g["external_id"], "member_count": len(g["members"]),
                "owners": g["owners"], "roles": g["roles"], "can_manage_members": rbac_admin.can_manage_group_members(p, gid),
                "children": [node(c["id"], (*path, gid)) for c in g["child_groups"] if c["id"] in visible and c["id"] not in path and c["id"] != gid]}

    roots = [g["id"] for g in visible.values() if not any(par["id"] in visible for par in g["parents"])]
    return {"roots": [node(r, ()) for r in sorted(roots, key=lambda i: (groups[i]["name"].lower(), i))], "owned": sorted(owned)}


@router.put("/groups/{gid}/owners")
def set_owners(gid: str, body: OwnersBody, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        return rbac_admin.set_group_owners(p, gid, body.owners)


@router.post("/groups/{gid}/members")
def change_members(gid: str, body: MembersBody, p: dict[str, Any] = Depends(current_principal)):
    """Add or remove members. Group owners may do this for their own groups and nothing else."""
    with store_errors():
        return rbac_admin.change_group_members(p, gid, add=body.add, remove=body.remove)


@router.put("/groups/{gid}/children")
def set_children(gid: str, body: ChildrenBody, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        return rbac_admin.set_group_nesting(p, gid, body.children)


# ---------------------------------------------------------------------------------------------------------------------------- config as code


class ImportBody(BaseModel):
    config: dict[str, Any]
    dry_run: bool = True
    prune: bool = False


@router.get("/config")
def export_config(p: dict[str, Any] = Depends(_managers)):
    return rbac_admin.export_config()


@router.post("/config/import")
def import_config(body: ImportBody, request: Request, p: dict[str, Any] = Depends(_managers)):
    if not body.dry_run:
        session_only(request, "apply an access configuration")
    with store_errors():
        return rbac_admin.import_config(p, body.config, dry_run=body.dry_run, prune=body.prune)
