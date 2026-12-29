# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workspace picker after sign-in: the workspaces this person may enter, their role in each, when they last visited, and the one they chose to
open by default. Entering a workspace is `POST /api/environments/switch` (control plane). Mounted by `routers/auth.py`."""
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.account import access
from app.auth import branding, rbac, store
from app.auth.api_sessions import session_user
from app.pagination_routes import paged
from app.stores import account as account_store
from app.stores import environments as control
from app.stores import settings as settings_store

router = APIRouter()


def _iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


def _contacts() -> list[dict[str, str]]:
    out = []
    for pid in {access.owner_id(), *rbac.account_admin_ids()}:
        try:
            p = settings_store.get_principal(pid)
        except settings_store.StoreError:
            continue
        if p["active"] and p["kind"] == "user":
            out.append({"display_name": p["display_name"] or p["username"], "username": p["username"]})
    return sorted(out, key=lambda c: c["display_name"].lower())


@router.get("/workspaces", **paged("items", ident=("slug",)))
def list_workspaces(request: Request, p: dict[str, Any] = Depends(session_user)):
    """Only workspaces the person may enter (a workspace restricted to assigned users is hidden from everyone else, account admins see all)."""
    from app.env import control_api  # local: the control plane imports this router's dependencies

    managed = control_api.manager is not None
    visits = store.workspace_visits(p["id"])
    items: list[dict[str, Any]] = []
    if managed:
        for env in control.list_envs():
            slug = env["slug"]
            if not access.workspace_allowed(p, slug):
                continue
            suspended = account_store.is_suspended(slug)
            items.append({"slug": slug, "name": env["name"], "description": env["description"], "color": env["color"], "status": control_api.manager.status(slug)["status"],
                          "suspended": suspended, "protected": bool(env["protected"]), "roles": [r["name"] for r in rbac.roles_of(p["id"], slug)],
                          "last_visited_at": _iso(visits.get(slug)), "is_default": False, "is_current": False})
    default = store.get_default_workspace(p["id"])
    default = default if any(i["slug"] == default and not i["suspended"] for i in items) else None
    current = control_api.selected_slug(request.cookies.get(control_api.COOKIE), request.headers.get("x-lakehouse-env")) if managed else None
    for i in items:
        i["is_default"], i["is_current"] = i["slug"] == default, i["slug"] == current
    enterable = [i for i in items if not i["suspended"]]
    return {"managed": managed, "items": items, "default_slug": default, "current_slug": current if any(i["slug"] == current for i in items) else None,
            "needs_choice": len(enterable) > 1 and default is None, "account_admin": access.is_account_admin(p), "contacts": _contacts(),
            "support_contact": branding.public_view()["support_contact"]}


class DefaultBody(BaseModel):
    slug: str | None = Field(None, max_length=80)


@router.put("/workspaces/default")
def set_default(body: DefaultBody, p: dict[str, Any] = Depends(session_user)):
    if body.slug is not None:
        if control.find_env(body.slug) is None or not access.workspace_allowed(p, body.slug):
            raise HTTPException(status_code=404, detail="That workspace is not available to you")
    store.set_default_workspace(p["id"], body.slug)
    return {"ok": True}
