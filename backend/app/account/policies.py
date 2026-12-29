# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account security policies, read by the proxy and by the sign-in code (session length, second factor, sign-in methods, password rules).

Values live in the account store and are cached for a couple of seconds, so a change applies to the next request everywhere
without a restart. The IP access lists are not here: see `app/account/ip_access.py`.
"""
from typing import Any

from app.stores import account as store


def session_idle_seconds() -> int:
    return int(store.get_settings()["session_idle_hours"]) * 3600


def session_absolute_seconds() -> int:
    return int(store.get_settings()["session_absolute_days"]) * 24 * 3600


def mfa_required() -> bool:
    return bool(store.get_settings()["mfa_required"])


def password_policy() -> dict[str, Any]:
    s = store.get_settings()
    return {"min_length": int(s["password_min_length"]), "require_complexity": bool(s["password_require_complexity"]),
            "history": int(s["password_history"]), "breach_check": bool(s["password_breach_check"])}


def trusted_device_seconds() -> int:
    """How long "trust this device" skips the second factor; 0 means the option is off."""
    return int(store.get_settings()["trusted_device_days"]) * 24 * 3600


def invite_expiry_days() -> int:
    return int(store.get_settings()["invite_expiry_days"])


def default_access_role(stored: str) -> str:
    """The role an approved access request is invited with: the saved role id, or the built-in Viewer role when none was chosen (its id differs per installation)."""
    from app.auth import rbac_schema  # local: the identity store imports this module

    return stored or rbac_schema.role_id_by_name("Viewer")


def access_requests() -> dict[str, Any]:
    """The public request-access form's settings: {enabled, default_role (a role id), allowed_domains, daily_cap, retention_days}."""
    s = store.get_settings()
    return {"enabled": bool(s["access_requests_enabled"]), "default_role": default_access_role(s["access_requests_default_role"]),
            "allowed_domains": list(s["access_requests_allowed_domains"]), "daily_cap": int(s["access_requests_daily_cap"]),
            "retention_days": int(s["access_requests_retention_days"])}


def login_methods() -> dict[str, bool]:
    s = store.get_settings()
    return {"password": bool(s["password_login"]), "passkey": bool(s["passkey_login"])}


def sso_available() -> bool:
    """True when at least one identity provider (OIDC or SAML) is enabled."""
    from app.auth import saml_store, store as auth_store  # local: the sign-in store imports this module

    oidc = auth_store.get_sso()
    return bool(oidc["enabled"] and oidc["issuer"] and oidc["client_id"]) or any(c["enabled"] for c in saml_store.list_connections())


def summary() -> dict[str, Any]:
    s = store.get_settings()
    return {"session_idle_hours": s["session_idle_hours"], "session_absolute_days": s["session_absolute_days"], "mfa_required": s["mfa_required"]}
