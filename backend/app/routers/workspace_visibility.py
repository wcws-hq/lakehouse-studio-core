# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Settings > Identity and access > Workspace items: who sees folders, notebooks, saved queries and dashboards nobody has shared.

`private`: only the creator, workspace administrators and whoever an access list names. `open`: every signed-in person who holds the permission. Everyone signed in may
read the current mode (the Workspace pages explain their empty states with it); changing it needs `admin.manage`. See `auth/workspace_visibility.py`.
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth import workspace_visibility
from app.routers.settings import admin, current_principal, store_errors

router = APIRouter(prefix="/api", tags=["workspace"])

MODE_TEXT = {
    "private": "Folders, notebooks, saved queries and dashboards are visible only to the person who created them, to workspace admins, and to the people and groups they are "
               "shared with. Anything in the Shared folder is open to everyone. Nobody else sees them in lists, search, Recents, lineage or Discover.",
    "open": "Every signed-in person who holds the permission for it can see and open folders, notebooks, saved queries and dashboards that have no access list, "
            "including the ones other people made. Sharing one narrows it to the people named.",
}


class ModeBody(BaseModel):
    mode: Literal["private", "open"]
    dry_run: bool = False


@router.get("/workspace/visibility")
def get_visibility(p: dict[str, Any] = Depends(current_principal)):
    """The mode, for every signed-in person (the Workspace pages explain their empty states with it)."""
    return {"mode": workspace_visibility.mode()}


@router.get("/rbac/workspace-visibility")
def get_settings(p: dict[str, Any] = Depends(admin)):
    return {"mode": workspace_visibility.mode(), "modes": MODE_TEXT, "default": workspace_visibility.DEFAULT, "counts": workspace_visibility.counts()}


@router.post("/rbac/workspace-visibility/preview")
def preview(body: ModeBody, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        return workspace_visibility.preview(body.mode)


@router.put("/rbac/workspace-visibility")
def put_settings(body: ModeBody, p: dict[str, Any] = Depends(admin)):
    """Idempotent: asking for the mode that is already set changes and records nothing. A dry run only previews."""
    with store_errors():
        return workspace_visibility.apply(p, body.mode, dry_run=body.dry_run)
