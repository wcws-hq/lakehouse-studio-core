# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The account style of the Databricks Service Principal Secrets API: `/api/2.0/accounts/{account_id}/servicePrincipals/{service_principal}/credentials/secrets`.

Served by the control plane with the other account APIs, for account admins (`account_by_path`: another account id is a 404 once the caller proved to be an account
admin). The secrets are the ones Settings shows (`app/stores/oauth_m2m.py`), the answers are shaped as in the workspace style (`app/routers/sp_secrets.py`), and the changes
are written to the account audit log. Creating a secret needs a browser session, as for API tokens; listing and revoking do not.
"""
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.account.deps import account_by_path
from app.routers.settings import session_only, store_errors
from app.routers.sp_secrets import DatabricksSecretCreate, audit_details, databricks_view, lifetime_of
from app.stores import account as store
from app.stores import oauth_m2m
from app.stores import settings as settings_store

rest_router = APIRouter(prefix="/api/2.0/accounts/{account_id}/servicePrincipals", tags=["service-principal-secrets"])  # not named `router`: scripts/smoke.py takes every `router` in this package to live under /api/account


@rest_router.get("/{pid}/credentials/secrets")
def list_secrets(pid: str, page_size: int = Query(default=100, ge=1, le=1000), page_token: str = Query(default="", max_length=100), _p: dict[str, Any] = Depends(account_by_path)):
    with store_errors():
        if page_token:
            raise settings_store.Invalid("page_token is not one this API handed out")
        return {"secrets": [databricks_view(s) for s in oauth_m2m.list_secrets(pid)[:page_size]]}


@rest_router.post("/{pid}/credentials/secrets")
def create_secret(pid: str, request: Request, body: DatabricksSecretCreate | None = None, p: dict[str, Any] = Depends(account_by_path)):
    session_only(request, "create OAuth secrets")
    with store_errors():
        target = settings_store.get_principal(pid, "service_principal")
        view, plain = oauth_m2m.create_secret(pid, creator=p, lifetime=lifetime_of(body or DatabricksSecretCreate()))
    store.audit(p["username"], "service_principal.secret.create", "service_principal", pid, {"username": target["username"], **audit_details(view)})
    return databricks_view(view, plain)


@rest_router.delete("/{pid}/credentials/secrets/{sid}")
def revoke_secret(pid: str, sid: str, p: dict[str, Any] = Depends(account_by_path)):
    with store_errors():
        target = settings_store.get_principal(pid, "service_principal")
        view = oauth_m2m.revoke_secret(pid, sid)
    store.audit(p["username"], "service_principal.secret.revoke", "service_principal", pid, {"username": target["username"], **audit_details(view)})
    return {}
