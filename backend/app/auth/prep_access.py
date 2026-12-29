# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may see, run, change and delete a Visual Data Prep flow.

A flow has no access list of its own: it is filed in a workspace folder (its creator's home when nobody filed it elsewhere) and uses that
folder's list. Its creator and people holding `admin.manage` hold every level; everyone else needs the folder level through the resolver (`rbac.can_object`), so a private
home keeps its flows private:

* see in lists, open, duplicate: CAN_VIEW on the folder
* run it (the tables are written with the caller's own privileges) and record the run on the flow: CAN_RUN
* edit, rename, favorite, export as a dbt model: CAN_EDIT
* delete: CAN_MANAGE
"""
from typing import Any

from fastapi import HTTPException

from app.auth import rbac
from app.stores import workspace

VIEW, RUN, EDIT, MANAGE = "CAN_VIEW", "CAN_RUN", "CAN_EDIT", "CAN_MANAGE"


def folder_of(flow: dict[str, Any], places: dict[tuple[str, str], str] | None = None) -> str:
    """The folder the flow is filed in. `places` is `workspace.placements()` when the caller asks about many flows."""
    filed = (places if places is not None else workspace.placements()).get(("prep", str(flow["id"])))
    return filed or workspace.default_parent(flow["owner"])


def can(p: dict[str, Any], flow: dict[str, Any], level: str, places: dict[tuple[str, str], str] | None = None) -> bool:
    if flow["owner"] not in workspace.PLACEHOLDER_OWNERS and flow["owner"] == p["username"]:
        return True
    if rbac.has_permission(p["id"], "admin.manage"):
        return True
    return rbac.can_object(p["id"], "folder", folder_of(flow, places), level)


_REFUSAL = {RUN: "Only the flow's creator, an admin or someone who can run what is in its folder can run it",
            EDIT: "Only the flow's creator, an admin or someone who can edit its folder can change it",
            MANAGE: "Only the flow's creator, an admin or someone who can manage its folder can delete it"}


PRIVATE = "Workspace items are private: this flow is open only to its creator, workspace administrators and the people or groups with access to the folder it is filed in"


def require(p: dict[str, Any], flow: dict[str, Any], level: str) -> dict[str, Any]:
    """The flow when `p` holds `level` on it. A flow the caller may not see answers 403 like every private workspace item; someone who sees it but lacks `level` is told what is needed."""
    if not can(p, flow, VIEW):
        raise HTTPException(status_code=403, detail=PRIVATE)
    if level != VIEW and not can(p, flow, level):
        raise HTTPException(status_code=403, detail=_REFUSAL[level])
    return flow
