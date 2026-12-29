# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Settings > Identity & access > Data access: the workspace's table access mode.

`open`: members with `catalog.read` read every table nobody restricted. `grants`: a table needs a grant, ownership, or a role with `catalog.admin`.
Preview shows how many tables would become restricted; switching to `grants` first creates grants that keep today's access (see `auth/data_access_admin.py`).
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import data_access, data_access_admin, rbac
from app.engines import EngineError, default_engine_name
from app.routers.settings import current_principal, store_errors

router = APIRouter(prefix="/api/rbac/data-access", tags=["access"])


def _managers(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    if not rbac.has_any(p["id"], "identity.manage", "admin.manage", "catalog.admin"):
        raise HTTPException(status_code=403, detail="requires identity.manage, admin.manage or catalog.admin")
    return p


class ModeBody(BaseModel):
    mode: Literal["open", "grants"]
    migrate: bool = True  # moving to grants: first grant today's access to account users
    dry_run: bool = False


def _inventory() -> data_access_admin.Inventory:
    """{catalog: {schema: [table]}} of the default engine, and of Unity Catalog when this workspace is attached to a shared metastore (an engine that does not
    answer is skipped)."""
    from app.lake import uc_server
    from app.routers import catalog as catalog_router
    inv: data_access_admin.Inventory = {}
    for name in dict.fromkeys([default_engine_name(), *(["uc"] if uc_server.attached() else [])]):
        try:
            found = catalog_router._inventory(catalog_router._engine(name), False)
        except (EngineError, HTTPException):
            continue
        for cat, schemas in found.items():
            if cat == "system":  # the system catalog is read with audit.read, never granted (governance/system_tables.py)
                continue
            for sch, tables in schemas.items():
                have = inv.setdefault(cat, {}).setdefault(sch, [])
                have += [t["name"] for t in tables if t["name"] not in have]
    return inv


@router.get("")
def get_mode(p: dict[str, Any] = Depends(_managers)):
    return {"mode": data_access.mode(), "modes": {
        "open": "Members with catalog.read can read every table unless a grant or deny restricts it.",
        "grants": "A table can be read only with a grant on it or its schema or catalog, by its owner, or by a role with catalog.admin."},
        "default_for_new_workspaces": "grants", "can_change": rbac.has_any(p["id"], "identity.manage", "admin.manage")}


@router.post("/preview")
def preview_mode(body: ModeBody, p: dict[str, Any] = Depends(_managers)):
    with store_errors():
        return data_access_admin.preview(body.mode, _inventory())


@router.put("")
def set_mode(body: ModeBody, p: dict[str, Any] = Depends(current_principal)):
    if not rbac.has_any(p["id"], "identity.manage", "admin.manage"):
        raise HTTPException(status_code=403, detail="requires identity.manage or admin.manage")
    with store_errors():
        return data_access_admin.apply(p, body.mode, _inventory(), migrate=body.migrate, dry_run=body.dry_run)
