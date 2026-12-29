# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may do what. One place for the permission and object-level checks of Document Intelligence, used by the service, the REST router and the agent tools.

Workspace permissions (roles): `docintel.read`, `docintel.run`, `docintel.manage`. Object levels (access lists, decided by `auth/rbac.py`): project CAN_VIEW < CAN_RUN < CAN_EDIT
< CAN_MANAGE; schema, taxonomy and policy CAN_VIEW < CAN_USE < CAN_EDIT < CAN_MANAGE; review queue CAN_VIEW < CAN_REVIEW < CAN_MANAGE. The creator of an object holds CAN_MANAGE; a project
and a queue give everyone else at most CAN_VIEW (and only when the workspace shows items to everyone), schemas, taxonomies and policies CAN_USE; more only through an access list
entry. A token's scopes cap both (`auth/scopes.py`).
"""
from typing import Any

from app.auth import permissions as perms
from app.auth import rbac
from app.docintel.errors import DocIntelError
from app.governance import context as governance

PROJECT, SCHEMA, TAXONOMY, POLICY, QUEUE = "docintel-project", "docintel-schema", "docintel-taxonomy", "docintel-policy", "docintel-queue"
CONFIG_ACL = {"schema": SCHEMA, "taxonomy": TAXONOMY, "policy": POLICY}


def principal() -> dict[str, Any]:
    return governance.current_principal()


def username() -> str:
    return principal().get("username") or "unknown"


def has_perm(permission: str) -> bool:
    p = principal()
    return bool(p.get("id")) and rbac.has_permission(p["id"], permission)


def require_perm(permission: str) -> dict[str, Any]:
    p = principal()
    if not p.get("id") or not rbac.has_permission(p["id"], permission):
        raise DocIntelError("forbidden", f"Your account lacks the '{permission}' permission needed for this", details={"permission": permission})
    return p


def can(kind: str, obj_id: str, needed: str) -> bool:
    pid = principal().get("id")
    return bool(pid) and rbac.can_object(pid, kind, obj_id, needed)


def require_level(kind: str, obj_id: str, needed: str) -> None:
    """Raises `not_found` for an object the caller cannot even view (the same answer as an id that does not exist, so names cannot be probed) and `forbidden` when they can view
    it but do not hold `needed`."""
    pid = principal().get("id")
    decision = rbac.decide_object(pid, kind, obj_id, needed) if pid else None
    if decision is None or not decision.allowed:
        if pid and not rbac.can_object(pid, kind, obj_id, perms.LEVELS[kind][0]):
            raise DocIntelError("not_found", f"No {kind} {obj_id}")
        detail = decision.steps[-1]["text"] if decision and decision.steps else "Sign in to continue."
        raise DocIntelError("forbidden", f"requires {needed} on {kind} {obj_id}: {detail}", details={"kind": kind, "object": obj_id, "needed": needed})


def created(kind: str, obj_id: str) -> None:
    """Records the caller as the creator of a new object: the creator holds CAN_MANAGE on it. Every creation path calls this."""
    from app.stores import ml as ml_store

    ml_store.set_owner(kind, obj_id, username())


def forget(kind: str, obj_id: str) -> None:
    """Removes the access list and the creator record of a deleted object."""
    from app.stores import ml as ml_store

    ml_store.delete_acl(kind, obj_id)


def is_admin() -> bool:
    return has_perm("admin.manage")
