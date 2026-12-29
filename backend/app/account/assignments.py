# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace assignment: which users and service principals belong to which workspace, and with which role there.

Membership (who may enter a workspace that is `restrict_access`) lives in the account store (`workspace_members`). The roles a member holds in one
workspace are role assignments at workspace scope (`role_assignments`, the same records Settings > Identity and access > Assignments edits); they add to
the roles the person holds at account scope and through groups. A workspace flagged `restrict_access` admits only its members and account admins
(enforced in the proxy).
"""
from typing import Any

from app.auth import rbac, rbac_admin
from app.stores import account as store
from app.stores import environments as control
from app.stores import settings as settings_store


def _principal(pid: str) -> dict[str, Any] | None:
    try:
        return settings_store.get_principal(pid)
    except settings_store.StoreError:
        return None


def _actor(username: str) -> dict[str, Any]:
    """The acting principal for a change made under a user name (the account console passes names); the owner when the name belongs to nobody."""
    return settings_store.principal_by_username(username) or settings_store.owner()


def role_ids(roles: list[str]) -> list[str]:
    """Ids of role names, checked: at least one, all known."""
    known = {r["name"]: r["id"] for r in settings_store.list_roles()}
    clean = sorted({r.strip() for r in roles if r and r.strip()})
    if not clean:
        raise store.Invalid("choose at least one role for this workspace")
    bad = [r for r in clean if r not in known]
    if bad:
        raise store.Invalid(f"unknown roles: {', '.join(bad)}")
    return [known[r] for r in clean]


def _workspace_roles(slug: str, principal_id: str) -> list[str]:
    """Names of the roles the principal holds directly at workspace scope in `slug`."""
    return sorted({a["role_name"] for a in rbac_admin.list_assignments(principal_id=principal_id, scope_type="workspace", scope_id=slug, include_expired=False) if a["effect"] == "allow"})


def assign(slug: str, principal_id: str, roles: list[str], actor: str) -> None:
    """Add (or update) a member and set their roles in this workspace."""
    control.get_env(slug)
    if _principal(principal_id) is None:
        raise store.NotFound(f"unknown user or service principal: {principal_id}")
    ids = role_ids(roles)
    rbac_admin.set_workspace_roles(slug, principal_id, ids, _actor(actor))
    store.assign(slug, principal_id, actor)
    store.audit(actor, "workspace.assign", "workspace", slug, {"principal_id": principal_id, "roles": sorted(roles)})


def unassign(slug: str, principal_id: str, actor: str) -> None:
    """Remove a member and the roles they held directly in this workspace."""
    control.get_env(slug)
    rbac_admin.set_workspace_roles(slug, principal_id, [], _actor(actor))
    store.unassign(slug, principal_id)
    store.audit(actor, "workspace.unassign", "workspace", slug, {"principal_id": principal_id})


def for_workspace(slug: str) -> list[dict[str, Any]]:
    """Members of one workspace with their roles there."""
    out = []
    for m in store.members(slug):
        p = _principal(m["principal_id"])
        if p is None:
            continue
        out.append({"principal_id": p["id"], "username": p["username"], "display_name": p["display_name"] or p["username"], "kind": p["kind"],
                    "active": p["active"], "roles": _workspace_roles(slug, p["id"]), "assigned_at": m["assigned_at"], "assigned_by": m["assigned_by"]})
    return out


def for_principal(principal_id: str) -> list[dict[str, Any]]:
    """The workspaces one user belongs to, with their roles in each."""
    out = []
    for slug in store.workspaces_of(principal_id):
        env = control.find_env(slug)
        if env is not None:
            out.append({"slug": slug, "name": env["name"], "roles": _workspace_roles(slug, principal_id)})
    return out


def would_stay_admin(slug: str, principal_id: str, roles: list[str] | None) -> bool:
    """Would the principal still administer `slug` if their own roles there were exactly `roles` (names; None: none)? Used to keep a workspace from losing its last
    administrator, and a person from losing their own admin access, before anything is written."""
    p = _principal(principal_id)
    if p is None or not p["active"]:
        return False
    by_name = {r["name"]: r["id"] for r in settings_store.list_roles()}
    return rbac.holds_if_workspace_roles(principal_id, slug, [by_name[r] for r in roles or [] if r in by_name], "admin.manage")
