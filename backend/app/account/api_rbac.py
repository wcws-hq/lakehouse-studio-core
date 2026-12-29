# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account console: roles and role assignments across the account (control plane, account admins only).

The same records and rules as Settings > Identity and access in a workspace (`app/auth/rbac_admin.py` does the work, the identity file is shared); this API lets an
account admin manage roles, hand out account-level roles (Account Admin, Billing and Ops Viewer, default roles for every workspace) and assign roles in any
workspace without that workspace running. Shapes match `/api/rbac/*` of a workspace.
"""
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.account.deps import account_admin
from app.auth import permissions as perms
from app.auth import rbac_admin
from app.routers.rbac import AssignmentBody, AssignmentPatch, BulkBody, CloneBody, DecisionBody, ImpactBody, RoleBody
from app.routers.settings import session_only, store_errors
from app.stores import environments as control
from app.stores import settings as settings_store

router = APIRouter()


@router.get("/rbac/registry")
def registry(_p: dict[str, Any] = Depends(account_admin)):
    """Permissions by area, scopes and workspaces to build roles and assignments from."""
    return {
        "areas": [{"id": a.id, "label": a.label, "description": a.description} for a in perms.AREAS],
        "permissions": [{"key": x.key, "area": x.area, "label": x.label, "description": x.description, "risk": x.risk, "account": x.account} for x in perms.PERMISSION_LIST],
        "risks": list(perms.RISKS),
        "scope_types": list(perms.SCOPE_TYPES),
        "workspaces": [{"slug": e["slug"], "name": e["name"]} for e in control.list_envs()],
        "protected_roles": sorted(perms.PROTECTED_ROLES),
        "settings": rbac_admin.get_settings(),
    }


@router.get("/rbac/roles")
def list_roles(_p: dict[str, Any] = Depends(account_admin)):
    return [{**r, "usage": rbac_admin.role_usage(r["id"], brief=True)} for r in settings_store.list_roles()]


@router.post("/rbac/roles", status_code=201)
def create_role(body: RoleBody, p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        return rbac_admin.create_role(p, body.name or "", body.description or "", body.permissions or [])


@router.patch("/rbac/roles/{rid}")
def update_role(rid: str, body: RoleBody, p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        return rbac_admin.update_role(p, rid, body.name, body.description, body.permissions, body.note)


@router.delete("/rbac/roles/{rid}")
def delete_role(rid: str, reassign_to: str | None = None, p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        rbac_admin.delete_role(p, rid, reassign_to)
    return {"ok": True}


@router.post("/rbac/roles/{rid}/clone", status_code=201)
def clone_role(rid: str, body: CloneBody, p: dict[str, Any] = Depends(account_admin)):
    with store_errors():
        return rbac_admin.clone_role(p, rid, body.name)


@router.post("/rbac/roles/{rid}/impact")
def role_impact(rid: str, body: ImpactBody, _p: dict[str, Any] = Depends(account_admin)):
    """Who would change effective access if the role held these permissions (or were deleted). Changes nothing."""
    with store_errors():
        return rbac_admin.impact_of_role_change(rid, body.permissions)


@router.get("/rbac/assignments")
def list_assignments(principal_id: str | None = None, role_id: str | None = None, scope_type: str | None = None, scope_id: str | None = None,
                     include_expired: bool = True, _p: dict[str, Any] = Depends(account_admin)):
    return rbac_admin.list_assignments(principal_id=principal_id, role_id=role_id, scope_type=scope_type, scope_id=scope_id, include_expired=include_expired)


@router.post("/rbac/assignments", status_code=201)
def create_assignment(body: AssignmentBody, request: Request, p: dict[str, Any] = Depends(account_admin)):
    session_only(request, "change who holds roles")
    with store_errors():
        return rbac_admin.create_assignment(p, body.principal_id, body.role_id, body.scope_type, body.scope_id, effect=body.effect,
                                            expires_at=body.expires_at, days=body.days, note=body.note)


@router.post("/rbac/assignments/bulk")
def bulk_assignments(body: BulkBody, request: Request, p: dict[str, Any] = Depends(account_admin)):
    session_only(request, "change who holds roles")
    with store_errors():
        return rbac_admin.bulk_assign(p, body.principal_ids, body.role_id, body.scope_type, body.scope_id, effect=body.effect,
                                      expires_at=body.expires_at, days=body.days, note=body.note)


@router.patch("/rbac/assignments/{aid}")
def update_assignment(aid: str, body: AssignmentPatch, request: Request, p: dict[str, Any] = Depends(account_admin)):
    session_only(request, "change who holds roles")
    with store_errors():
        return rbac_admin.update_assignment(p, aid, expires_at=body.expires_at, days=body.days, clear_expiry=body.clear_expiry, note=body.note)


@router.delete("/rbac/assignments/{aid}")
def delete_assignment(aid: str, request: Request, p: dict[str, Any] = Depends(account_admin)):
    session_only(request, "change who holds roles")
    with store_errors():
        rbac_admin.delete_assignment(p, aid)
    return {"ok": True}


@router.get("/rbac/approvals")
def list_approvals(status: str | None = None, _p: dict[str, Any] = Depends(account_admin)):
    return rbac_admin.list_approvals(status)


@router.post("/rbac/approvals/{aid}/decision")
def decide_approval(aid: str, body: DecisionBody, request: Request, p: dict[str, Any] = Depends(account_admin)):
    session_only(request, "decide access requests")
    with store_errors():
        return rbac_admin.decide_approval(p, aid, body.approve, body.reason)
