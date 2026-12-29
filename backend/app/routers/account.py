# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/account*`: the account console API, served by the control-plane proxy (never by an environment instance, which is why this module
exports `control_router` and not `router`: the instance auto-mount only picks up `router`).

The routes live in `app/account/api_*.py`, one module per area, and are composed here. Everything except `/me` needs the account admin role.
"""
from typing import Any

from fastapi import APIRouter, Depends

from app.account import access, api_access_requests, api_branding, api_identity, api_ip_access, api_metastores, api_rbac, api_settings, api_usage, api_workspaces
from app.routers.settings import current_principal
from app.stores import account as store

control_router = APIRouter(prefix="/api/account", tags=["account"])


@control_router.get("/me")
def account_me(p: dict[str, Any] = Depends(current_principal)):
    """Who is asking, and whether they administer the account (the console shows a notice instead of the pages when not)."""
    return {"account_name": store.get_settings()["account_name"], "is_account_admin": access.is_account_admin(p),
            "is_owner": p["id"] == access.owner_id(), "username": p["username"], "display_name": p["display_name"] or p["username"]}


for _module in (api_workspaces, api_identity, api_settings, api_branding, api_usage, api_metastores, api_rbac, api_access_requests, api_ip_access):
    control_router.include_router(_module.router)
