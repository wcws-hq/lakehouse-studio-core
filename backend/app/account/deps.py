# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""FastAPI dependencies shared by the account API modules (control plane, served by the proxy)."""
from typing import Any

from fastapi import Depends, HTTPException

from app.account import access
from app.routers.settings import current_principal
from app.stores import account as store


def account_admin(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """The signed-in user, who must be an account admin."""
    if not access.is_account_admin(p):
        raise HTTPException(status_code=403, detail="This needs the account admin role.", headers={"X-Account-Code": "account_admin_required"})
    return p


def account_by_path(account_id: str, p: dict[str, Any] = Depends(account_admin)) -> dict[str, Any]:
    """For the Databricks style routes `/api/2.x/accounts/{account_id}/...`: an account admin who names this account. Another id is 404, answered only after the
    caller proved to be an account admin, so nobody else learns whether an id exists."""
    if account_id != store.account_id():
        raise HTTPException(status_code=404, detail="Account not found.")
    return p


def usage_viewer(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """The signed-in user, who must be an account admin or hold `account.billing.read` (usage and cost reports)."""
    if not access.can_see_usage(p):
        raise HTTPException(status_code=403, detail="This needs the account admin role or the billing viewer role.", headers={"X-Account-Code": "account_admin_required"})
    return p
