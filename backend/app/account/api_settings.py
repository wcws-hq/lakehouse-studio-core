# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account settings: name, session length, second-factor requirement and the other account-wide policies, plus a read-only summary of single sign-on.

The policies are enforced elsewhere (sign-in code for session length, the proxy for the second factor, see `app.account.policies`); this module only reads and writes
them. The IP access lists are separate (`api_ip_access.py`).
"""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from app.account import access, policies
from app.account.deps import account_admin
from app.auth import branding, rbac, saml, saml_store
from app.auth import permissions as perms
from app.auth import store as auth_store
from app.stores import account as store
from app.stores import settings as settings_store

router = APIRouter()


class SettingsPatch(BaseModel):
    """Only the fields sent are changed. Values are checked by the store (types and ranges) and reported as 422."""
    model_config = ConfigDict(extra="forbid")
    account_name: Any = None
    session_idle_hours: Any = None
    session_absolute_days: Any = None
    mfa_required: Any = None
    brand_product_name: Any = None
    brand_accent: Any = None
    brand_welcome: Any = None
    brand_terms_url: Any = None
    brand_privacy_url: Any = None
    brand_support_contact: Any = None
    password_min_length: Any = None
    password_require_complexity: Any = None
    password_history: Any = None
    password_breach_check: Any = None
    password_login: Any = None
    passkey_login: Any = None
    trusted_device_days: Any = None
    invite_expiry_days: Any = None
    access_requests_enabled: Any = None
    access_requests_default_role: Any = None
    access_requests_allowed_domains: Any = None
    access_requests_daily_cap: Any = None
    access_requests_retention_days: Any = None


def _admins() -> list[dict[str, Any]]:
    owner = access.owner_id()
    out = []
    for pid in {owner, *rbac.account_admin_ids()}:
        try:
            p = settings_store.get_principal(pid)
        except settings_store.StoreError:
            continue  # deleted principals are dropped from the admin list when they are deleted; skip a stale row
        out.append({"id": p["id"], "username": p["username"], "display_name": p["display_name"] or p["username"], "active": p["active"], "is_owner": pid == owner})
    return sorted(out, key=lambda a: (not a["is_owner"], a["username"].lower()))


def _sso() -> dict[str, Any]:
    oidc = auth_store.get_sso()
    return {"oidc": {"enabled": bool(oidc["enabled"] and oidc["issuer"] and oidc["client_id"]), "name": oidc["name"], "issuer": oidc["issuer"]},
            "saml": [{"id": c["id"], "name": saml.public_name(c), "provider": c["provider"], "enabled": bool(c["enabled"])} for c in saml_store.list_connections()]}


def _view() -> dict[str, Any]:
    shown = {**store.get_settings(), "access_requests_default_role": policies.access_requests()["default_role"]}  # the Viewer role id when none was chosen
    return {"settings": shown, "account_id": store.account_id(), "admins": _admins(), "sso": _sso(), "logo": branding.logo_view()}


def _check_access_role(role_id: str) -> None:
    """The role an approved access request is invited with must exist and be an ordinary one: nothing administrative, nothing at account level, never the Owner."""
    if not role_id:
        return
    try:
        role = settings_store.get_role(role_id)
    except settings_store.StoreError as e:
        raise store.Invalid("the default role for access requests does not exist") from e
    held = set(role["permissions"])
    if role["name"] == perms.OWNER_ROLE or held & (perms.GRANTS_ADMIN | perms.ACCOUNT_PERMISSIONS):
        raise store.Invalid(f"{role['name']} is administrative, so people who asked for access cannot be invited with it. Choose a role without administration or account permissions")


@router.get("/settings")
def get_settings(_p: dict[str, Any] = Depends(account_admin)):
    return _view()


@router.put("/settings")
def put_settings(body: SettingsPatch, p: dict[str, Any] = Depends(account_admin)):
    patch = store.validate_settings(body.model_dump(exclude_unset=True))
    _check_access_role(patch.get("access_requests_default_role", ""))
    merged = {**store.get_settings(), **patch}
    if merged["session_idle_hours"] > merged["session_absolute_days"] * 24:
        raise store.Invalid("the idle session length cannot be longer than the maximum session length")
    if patch.get("password_login") is False and not policies.sso_available():
        raise store.Conflict("Turn on single sign-on before switching password sign-in off, or nobody could sign in. The owner can always use a password.")
    _, changes = store.update_settings(patch)
    if changes:
        store.audit(p["username"], "account.settings.update", "account", None, changes)
    return _view()
