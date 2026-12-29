# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may do what at account level. Account admins (the `account.admin` permission, held through the Account Admin role at account scope) manage workspaces,
metastores, account identity and policies; workspace admins (`admin.manage` inside one workspace, see Settings > Identity and access > Assignments) manage only
that workspace. Account usage and billing need `account.billing.read` or the account admin role.

The account owner is the break-glass owner (`rbac.owner_id()`); the owner can never lose account admin rights, so the account always has someone who can
administer it.
"""
from typing import Any

from app.account import policies
from app.auth import config as auth_config
from app.auth import rbac
from app.auth import scopes as token_scopes
from app.auth import store as auth_store
from app.stores import account as store
from app.stores import settings as settings_store


def owner_id() -> str:
    return settings_store.owner()["id"]


def is_account_admin(principal: dict[str, Any]) -> bool:
    pid = principal.get("id")
    return bool(pid) and rbac.is_account_admin(pid)


def holds_account_admin(pid: str) -> bool:
    """Whether this person is an account admin by their assignments, whatever token the running request carries (a scope-limited token holds no account permission
    of its own, `rbac.account_permissions`). For stating who is an admin and whether a change is needed; deciding whether a caller may act stays `is_account_admin`."""
    with token_scopes.granted(None):
        return rbac.is_account_admin(pid)


def can_see_usage(principal: dict[str, Any]) -> bool:
    """Account usage and billing reports: account admins and holders of `account.billing.read`."""
    pid = principal.get("id")
    return bool(pid) and (rbac.is_account_admin(pid) or rbac.has_account_permission(pid, "account.billing.read"))


def workspace_allowed(principal: dict[str, Any], slug: str) -> bool:
    """False only when the workspace is restricted to assigned users and this user is neither assigned nor an account admin."""
    state = store.workspace_state(slug)
    if not state["restrict_access"]:
        return True
    return is_account_admin(principal) or principal.get("id") in store.member_ids(slug) or rbac.has_workspace_assignment(principal.get("id", ""), slug)


def mfa_enrollment_required(principal_id: str) -> bool:
    """True when sign-in is enforced, the account requires a second factor and this person signs in with a local password but has none yet.

    Single sign-on users and service principals are exempt: the identity provider owns their second factor, and neither can enrol a
    factor here (that needs the local password, or a browser session).
    """
    return auth_config.enabled() and policies.mfa_required() and auth_store.get_hash(principal_id) is not None and not auth_store.mfa_enabled(principal_id)
