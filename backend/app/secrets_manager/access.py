# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may see, use and change a secret.

Three levels on the `secret` ACL kind (registered in `auth/permissions.py`), each including the ones before it:
    CAN_READ    see the secret's metadata: name, description, versions, last use. Never the value.
    CAN_USE     reference it from a run (job, notebook, app, dbt, MCP server, Git credential, cloud connection). Using a secret does not read it.
    CAN_MANAGE  write a new version, roll back, delete, change who has access.
The `secrets.read` and `secrets.manage` permissions gate reading and managing on top of the level. Administrators (`admin.manage`) hold every
level. Unlike other object kinds a secret with no access list entries is closed, not open: only administrators, and the creator through the
entry added at creation, reach it. A `user` secret belongs to one person and ignores the access list. The clear value is revealed only by
the audited, rate limited administrator action in the router.
"""
from typing import Any

from fastapi import HTTPException

from app.auth import rbac
from app.stores import secrets as store

KIND = "secret"
READ, USE, MANAGE = "CAN_READ", "CAN_USE", "CAN_MANAGE"
_PERMISSION = {READ: "secrets.read", MANAGE: "secrets.manage"}


def is_admin(principal: dict[str, Any]) -> bool:
    pid = principal.get("id")
    return bool(pid) and rbac.has_permission(pid, "admin.manage")


def holds(principal: dict[str, Any], secret: dict[str, Any], needed: str) -> bool:
    pid = principal.get("id")
    if not pid:
        return False
    if is_admin(principal):
        return True
    perm = _PERMISSION.get(needed)
    if perm and not rbac.has_permission(pid, perm):
        return False
    if secret["scope"] == "user":
        return secret["owner_id"] == pid
    return rbac.can_object(pid, KIND, secret["id"], needed)


def require(principal: dict[str, Any], secret_id: str, needed: str) -> dict[str, Any]:
    """The secret, or 404 when the caller may not even read it (its existence is not disclosed), or 403 when they may read but not `needed`."""
    try:
        s = store.get(secret_id)
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Secret not found") from None
    if holds(principal, s, needed):
        return s
    if needed != READ and holds(principal, s, READ):
        raise HTTPException(status_code=403, detail=f"requires {needed} on this secret")
    raise HTTPException(status_code=404, detail="Secret not found")
