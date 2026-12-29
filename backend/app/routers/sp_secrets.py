# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OAuth secrets of a service principal (`app/stores/oauth_m2m.py`) in this workspace.

Two shapes of the same operations, with one rule for who may use them: whoever may issue API tokens for another principal, which is a holder of `admin.manage` who also
has standing over the service principal (`rbac_admin.guard_target`). Creating a secret needs a signed-in browser session (an API token or an OAuth access token cannot mint
credentials); listing and revoking work with a token that holds the matching scope. The secret is in the answer to its creation only.

* `/api/settings/service-principals/{pid}/secrets`: what the Settings page uses (`{client_id, max_secrets, items}`).
* `/api/2.0/accounts/servicePrincipals/{pid}/credentials/secrets`: the Databricks workspace style of the Service Principal Secrets Proxy API (`{secrets: [...]}`, `lifetime`
  as `"31536000s"`, a secret that never says more than id, create_time, update_time, expire_time, status and scopes). The account style, with the account id in the path,
  is served by the control plane (`app/account/api_sp_secrets.py`).

Revoking twice is safe: the second call finds nothing (404) and writes no audit row.
"""
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.auth import rbac_admin
from app.pagination_routes import bounded, paged
from app.routers.settings import admin, audit, session_only, store_errors
from app.stores import oauth_m2m
from app.stores import settings as settings_store

SETTINGS = "/api/settings/service-principals"
WORKSPACE_STYLE = "/api/2.0/accounts/servicePrincipals"
router = APIRouter(tags=["settings"])

_LIFETIME = re.compile(r"^(\d{1,10})s$")


class SecretCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field must fail, not be dropped
    lifetime_days: StrictInt = Field(default=oauth_m2m.DEFAULT_LIFETIME_DAYS, ge=1, le=730)  # strict: JSON true is not one day


class DatabricksSecretCreate(BaseModel):
    """The request of `POST .../credentials/secrets`. `account_id` is accepted and ignored (this workspace is the account's); `scopes` may only be empty or `all-apis`."""
    model_config = ConfigDict(extra="forbid")
    account_id: str | None = Field(default=None, max_length=100)
    lifetime: str | None = Field(default=None, max_length=20)
    scopes: list[str] | None = Field(default=None, max_length=20)


def lifetime_of(body: DatabricksSecretCreate) -> int:
    """The seconds of a Databricks style request: `lifetime` as `"31536000s"`, none meaning 730 days; `scopes` only empty or `all-apis`."""
    if body.scopes and set(body.scopes) != {oauth_m2m.SCOPE}:
        raise settings_store.Invalid(f"Scoped secrets are not supported: leave scopes empty or use {oauth_m2m.SCOPE}.")
    if body.lifetime is None:
        return oauth_m2m.lifetime_seconds()
    m = _LIFETIME.match(body.lifetime)
    if m is None:
        raise settings_store.Invalid("lifetime must be a number of seconds ending in s, for example 31536000s")
    return oauth_m2m.lifetime_seconds(seconds=int(m.group(1)))


def _z(stamp: str) -> str:
    return datetime.fromisoformat(stamp).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def databricks_view(secret: dict[str, Any], plain: str | None = None) -> dict[str, Any]:
    """A secret as the Databricks API shows it. `last_used_time` and `last_used_ip` are additions."""
    out: dict[str, Any] = {"id": secret["id"], "create_time": _z(secret["created_at"]), "update_time": _z(secret["created_at"]), "expire_time": _z(secret["expires_at"]),
                           "status": secret["status"], "scopes": []}
    if secret["last_used_at"]:
        out["last_used_time"], out["last_used_ip"] = _z(secret["last_used_at"]), secret["last_used_ip"]
    if plain is not None:
        out["secret"] = plain
    return out


def audit_details(secret: dict[str, Any]) -> dict[str, Any]:
    """What the audit log keeps about a secret: its id and dates, never its value."""
    return {"secret_id": secret["id"], "client_id": secret["client_id"], "created_at": secret["created_at"], "expires_at": secret["expires_at"]}


def _standing(p: dict[str, Any], pid: str, what: str) -> None:
    rbac_admin.guard_target(p, pid, what)


def _create(p: dict[str, Any], request: Request, pid: str, lifetime: int) -> tuple[dict[str, Any], str]:
    session_only(request, "create OAuth secrets")
    with store_errors():
        target = settings_store.get_principal(pid, "service_principal")
        _standing(p, pid, "create an OAuth secret for")
        view, plain = oauth_m2m.create_secret(pid, creator=p, lifetime=lifetime)
    audit(p, "service_principal.secret.create", "service_principal", pid, target["username"], audit_details(view))
    return view, plain


def _revoke(p: dict[str, Any], pid: str, sid: str) -> None:
    with store_errors():
        target = settings_store.get_principal(pid, "service_principal")
        _standing(p, pid, "revoke an OAuth secret of")
        view = oauth_m2m.revoke_secret(pid, sid)
    audit(p, "service_principal.secret.revoke", "service_principal", pid, target["username"], audit_details(view))


def _list(pid: str) -> list[dict[str, Any]]:
    with store_errors():
        return oauth_m2m.list_secrets(pid)


# ---------------------------------------------------------------- Settings

@router.get(f"{SETTINGS}/{{pid}}/secrets", **paged("items"))
def list_secrets(pid: str, p: dict[str, Any] = Depends(admin)):
    return {"client_id": oauth_m2m.client_id_of(pid), "max_secrets": oauth_m2m.MAX_SECRETS, "default_lifetime_days": oauth_m2m.DEFAULT_LIFETIME_DAYS, "items": _list(pid)}


@router.post(f"{SETTINGS}/{{pid}}/secrets", status_code=201)
def create_secret(pid: str, body: SecretCreate, request: Request, p: dict[str, Any] = Depends(admin)):
    view, plain = _create(p, request, pid, oauth_m2m.lifetime_seconds(days=body.lifetime_days))
    return {**view, "secret": plain}


@router.delete(f"{SETTINGS}/{{pid}}/secrets/{{sid}}")
def revoke_secret(pid: str, sid: str, p: dict[str, Any] = Depends(admin)):
    _revoke(p, pid, sid)
    return {"ok": True}


# ---------------------------------------------------------------- Databricks: workspace style

@router.get(f"{WORKSPACE_STYLE}/{{pid}}/credentials/secrets", **bounded("keeps Databricks page_size paging: at most 5 active secrets per service principal (MAX_SECRETS) plus expired ones kept 30 days, and the handler cuts to page_size <= 1000"))
def databricks_list(pid: str, page_size: int = Query(default=100, ge=1, le=1000), page_token: str = Query(default="", max_length=100), p: dict[str, Any] = Depends(admin)):
    with store_errors():
        if page_token:
            raise settings_store.Invalid("page_token is not one this API handed out")  # a service principal has at most five secrets: one page, never a next_page_token
        return {"secrets": [databricks_view(s) for s in oauth_m2m.list_secrets(pid)[:page_size]]}


@router.post(f"{WORKSPACE_STYLE}/{{pid}}/credentials/secrets")
def databricks_create(pid: str, request: Request, body: DatabricksSecretCreate | None = None, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        lifetime = lifetime_of(body or DatabricksSecretCreate())
    view, plain = _create(p, request, pid, lifetime)
    return databricks_view(view, plain)


@router.delete(f"{WORKSPACE_STYLE}/{{pid}}/credentials/secrets/{{sid}}")
def databricks_revoke(pid: str, sid: str, p: dict[str, Any] = Depends(admin)):
    _revoke(p, pid, sid)
    return {}
