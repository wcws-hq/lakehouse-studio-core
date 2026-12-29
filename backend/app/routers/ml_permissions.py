# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""HTTP face of object access lists: who may view, run, edit or manage one object of any kind in `permissions.OBJECT_KINDS` except warehouses (they keep their own
route). The decisions are `app.auth.rbac`'s (`can_object`, `decide_object`, `acl_restricted`); this module only turns them into 403s and stores the lists.
"""
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import data_access, permissions
from app.auth import rbac
from app.routers.settings import audit, current_principal, store_errors
from app.stores import alerts
from app.stores import ingest
from app.stores import ml as store
from app.stores import workspace
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/ml-permissions", tags=["permissions"])


def sees_all(principal: dict[str, Any]) -> bool:
    """Whether the principal may read other people's private records (agent runs, traces): workspace administrators and audit.read holders."""
    pid = principal.get("id")
    return bool(pid) and rbac.has_any(pid, "admin.manage", "audit.read")


def has_level(principal: dict[str, Any], kind: str, obj: str, needed: str) -> bool:
    return rbac.can_object(principal["id"], kind, obj, needed)


def require_level(principal: dict[str, Any], kind: str, obj: str, needed: str) -> None:
    """Raise 403 with the resolver's reason unless the principal holds `needed` on the object."""
    decision = rbac.decide_object(principal["id"], kind, obj, needed)
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=f"requires {needed} on {kind} {obj}: {decision.steps[-1]['text'] if decision.steps else decision.reason}")


def runner(action: str) -> Callable[..., dict[str, Any]]:
    """A route dependency for an action that starts a process on the server (a serving endpoint, a training run, the feature store's `feast apply`): it needs the `code.execute`
    permission on top of the object level, because the platform's processes run as its operating system user. The answer names the permission and who grants it; the UI reads the
    same permission and disables the control first. The coarse gate `rbac.EXECUTE_ROUTES` refuses the same requests earlier, so this is the second check of the same rule."""
    def dep(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
        if not rbac.has_permission(p["id"], "code.execute"):
            raise HTTPException(status_code=403, detail=f"You cannot {action}: the code.execute permission is missing from your role. A workspace administrator can grant it.")
        return p
    return dep


def require_visible(principal: dict[str, Any], kind: str, obj: str, needed: str, missing: str) -> None:
    """`require_level` for an object that exists: a person who cannot even see it gets the same 404 `missing` as for an object that does not exist, so a name cannot be probed;
    a person who can see it but lacks `needed` gets the 403 that says what is missing."""
    if not rbac.can_object(principal["id"], kind, obj, permissions.LEVELS[kind][0]):
        raise HTTPException(status_code=404, detail=missing)
    require_level(principal, kind, obj, needed)


class Entry(BaseModel):
    principal_kind: str
    principal_id: str
    level: str


class PutBody(BaseModel):
    entries: list[Entry]


def _kind(kind: str) -> str:
    if kind not in permissions.OBJECT_KINDS or kind == "warehouse":
        raise HTTPException(status_code=404, detail=f"unknown object kind {kind}")
    return kind


def _exists(kind: str, obj: str) -> None:
    """A service principal's access list (who may run jobs as it) belongs to a service principal that exists."""
    if kind == "service-principal":
        try:
            settings_store.get_principal(obj, "service_principal")
        except settings_store.NotFound:
            raise HTTPException(status_code=404, detail="service principal not found") from None


def _vyx() -> Any:
    """The Vyx router, imported late because it imports this module."""
    from app.routers import vyx
    return vyx


def _secrets() -> Any:
    """The secrets manager's access rules (a secret with no entries is closed, not open), imported late because they import this module."""
    from app.secrets_manager import access
    return access


def _label(e: dict[str, str]) -> dict[str, Any]:
    if e["principal_kind"] == "all":
        return {**e, "name": "Account users", "detail": "every signed-in person"}
    if e["principal_kind"] == "name":
        return {**e, "name": e["principal_id"], "detail": "granted by name; not a user or group in this workspace"}
    with store_errors():
        if e["principal_kind"] == "group":
            g = settings_store.get_group(e["principal_id"])
            return {**e, "name": g["name"], "detail": f"{len(g['members'])} members"}
        p = settings_store.get_principal(e["principal_id"])
        return {**e, "name": p["display_name"] or p["username"], "detail": p["username"]}


def _labelled(entries: list[dict[str, str]]) -> list[dict[str, Any]]:
    out = []
    for e in entries:
        try:
            out.append(_label(e))
        except HTTPException:
            continue  # principal was deleted after the grant
    return out


@router.get("/{kind}/{obj:path}")
def get_permissions(kind: str, obj: str, p: dict[str, Any] = Depends(current_principal)):
    """The object's own entries (what PUT stores), the entries it inherits from its containers, and the levels of its kind."""
    _kind(kind)
    _exists(kind, obj)
    levels = permissions.LEVELS[kind]
    if kind == "vyx-space":
        _vyx().require_space(obj, p, "CAN_VIEW")
    elif kind == "secret":
        _secrets().require(p, obj, "CAN_MANAGE")  # Databricks: only MANAGE lists or reads a scope's ACLs (secrets/acls/list, acls/get)
    else:
        require_level(p, kind, obj, levels[0])
    return _access_view(kind, obj)


def _access_view(kind: str, obj: str) -> dict[str, Any]:
    """What GET returns and what PUT answers with: a person who removes their own entry still gets the answer to a change that was made (the check belongs to GET)."""
    entries = _labelled(rbac.share_entries(kind, obj))
    creator = rbac.owner_of(kind, obj)
    return {"kind": kind, "object": obj, "levels": permissions.LEVELS[kind], "entries": entries, "inherited": _labelled(rbac.inherited_entries(kind, obj)),
            "restricted": rbac.acl_restricted(kind, obj), "owner": creator if creator not in workspace.PLACEHOLDER_OWNERS else None}


@router.put("/{kind}/{obj:path}")
def put_permissions(kind: str, obj: str, body: PutBody, p: dict[str, Any] = Depends(current_principal)):
    _kind(kind)
    _exists(kind, obj)
    levels = permissions.LEVELS[kind]
    space = None
    secret = None
    if kind == "vyx-space":
        space = _vyx().require_space(obj, p, "CAN_MANAGE")  # the owner, administrators and CAN_MANAGE holders; a space that does not exist is a 404
    elif kind == "secret":
        secret = _secrets().require(p, obj, "CAN_MANAGE")
        if secret["scope"] == "user":
            raise HTTPException(status_code=400, detail="A user secret belongs to one person and has no access list")
    else:
        require_level(p, kind, obj, levels[-1])
        if kind == "alert" and alerts.get_any(obj) is None:
            raise HTTPException(status_code=404, detail="Alert not found")  # only an administrator gets here: anyone else was refused above, as for a hidden alert
        if kind == "ingestion-pipeline" and not ingest.exists(obj):
            raise HTTPException(status_code=404, detail=f"Pipeline {obj} does not exist")  # only an administrator gets here: anyone else was refused above, as for a hidden pipeline
        if kind == "folder" and obj in workspace.ROOTS and not rbac.has_permission(p["id"], "admin.manage"):
            raise HTTPException(status_code=403, detail="The access list of a workspace root folder (Users, Shared, Git folders) is changed by workspace administrators")
    seen: set[tuple[str, str]] = set()
    for e in body.entries:
        if (e.principal_kind, e.principal_id) in seen:
            raise HTTPException(status_code=422, detail="A person or group can be listed once; give them one level")
        seen.add((e.principal_kind, e.principal_id))
        if e.level not in levels:
            raise HTTPException(status_code=422, detail=f"level must be one of {', '.join(levels)}")
        everyone = e.principal_kind == "all" and kind in permissions.WORKSPACE_ITEM_KINDS and e.principal_id == data_access.ALL_USERS
        if not everyone and e.principal_kind not in ("user", "group"):
            raise HTTPException(status_code=422, detail="principal_kind must be user or group" + (f", or all with principal_id '{data_access.ALL_USERS}' to share with every signed-in person" if kind in permissions.WORKSPACE_ITEM_KINDS else ""))
        _label(e.model_dump())  # validates the principal exists
    store.replace_acl(kind, obj, [e.model_dump() for e in body.entries])
    entries = [e.model_dump() for e in body.entries]
    if space is not None:
        audit(p, "vyx.space.share", "vyx_space", obj, space["name"], {"entries": entries})
    elif secret is not None:
        audit(p, "secret.access", "secret", obj, f"{secret['scope']}/{secret['key']}", {"entries": entries})
    else:
        audit(p, "permissions.update", kind, obj, obj, {"entries": entries})
    return _access_view(kind, obj)
