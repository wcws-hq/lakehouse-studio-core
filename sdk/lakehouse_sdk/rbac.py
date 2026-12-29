# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.rbac`: roles, assignments, explanations, access reviews, approvals and config as code.

    with Client.from_config() as lh:
        role = lh.rbac.role("Analyst")
        print(lh.rbac.explain("ada", permission="sql.execute")["reason"])

Every method returns the server's JSON as plain dicts and lists (shapes: `/api/rbac/*`, see docs/security-guide.md). Roles and principals
can be named instead of given by id. Errors are the SDK's usual ones."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .errors import LakehouseError, NotFound

if TYPE_CHECKING:
    from .client import Client

BASE = "/api/rbac"


def _seg(value: str) -> str:
    return quote(value, safe="")


def _body(**fields: Any) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}


class Rbac:
    def __init__(self, client: "Client") -> None:
        self._c = client

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._c.call(method, BASE + path, **kwargs)

    # ------------------------------------------------------------------ registry and roles

    def registry(self) -> dict[str, Any]:
        """Permissions, areas, object kinds, workspaces, protected role names and approval settings."""
        return self._call("GET", "/registry")

    def roles(self) -> list[dict[str, Any]]:
        return self._call("GET", "/roles")

    def role(self, ref: str) -> dict[str, Any]:
        """A role by id or name."""
        found = [r for r in self.roles() if ref in (r["id"], r["name"])]
        if not found:
            raise NotFound(404, f"no role '{ref}'")
        return found[0]

    def role_create(self, name: str, permissions: list[str], description: str = "") -> dict[str, Any]:
        return self._call("POST", "/roles", json={"name": name, "description": description, "permissions": permissions})

    def role_update(self, ref: str, *, name: str | None = None, description: str | None = None, permissions: list[str] | None = None,
                    note: str | None = None) -> dict[str, Any]:
        """Edits a custom role. Protected roles are templates: clone them instead."""
        return self._call("PATCH", f"/roles/{_seg(self.role(ref)['id'])}", json=_body(name=name, description=description, permissions=permissions, note=note))

    def role_delete(self, ref: str, *, reassign_to: str | None = None) -> None:
        """Deletes a custom role. A role in use needs `reassign_to` (a role id or name) or the server answers 409."""
        target = self.role(reassign_to)["id"] if reassign_to else None
        self._call("DELETE", f"/roles/{_seg(self.role(ref)['id'])}", params={"reassign_to": target})

    def role_clone(self, ref: str, name: str | None = None) -> dict[str, Any]:
        return self._call("POST", f"/roles/{_seg(self.role(ref)['id'])}/clone", json=_body(name=name))

    def role_usage(self, ref: str) -> dict[str, Any]:
        return self._call("GET", f"/roles/{_seg(self.role(ref)['id'])}/usage")

    def role_versions(self, ref: str) -> list[dict[str, Any]]:
        return self._call("GET", f"/roles/{_seg(self.role(ref)['id'])}/versions")

    # ------------------------------------------------------------------ assignments

    def principal_id(self, ref: str) -> str:
        """The id of a user, service principal or group given by username, display name, group name or id."""
        users = self._c.list_all("/api/settings/users")
        sps = self._c.list_all("/api/settings/service-principals")
        groups = self._c.list_all("/api/settings/groups")
        for p in [*users, *sps, *groups]:
            if ref in (p.get("id"), p.get("username"), p.get("name"), p.get("email")):
                return p["id"]
        raise NotFound(404, f"no user, service principal or group '{ref}'")

    def assignments(self, *, principal: str | None = None, role: str | None = None, scope_type: str | None = None, scope_id: str | None = None,
                    include_expired: bool = False) -> list[dict[str, Any]]:
        params = {"principal_id": self.principal_id(principal) if principal else None, "role_id": self.role(role)["id"] if role else None,
                  "scope_type": scope_type, "scope_id": scope_id, "include_expired": "true" if include_expired else None}
        return self._call("GET", "/assignments", params={k: v for k, v in params.items() if v is not None})

    def assign(self, principal: str, role: str, *, scope: str = "workspace", workspace: str | None = None, effect: str = "allow",
               days: int | None = None, expires_at: str | None = None, note: str | None = None) -> dict[str, Any]:
        """Grants (or, with effect='deny', denies) a role. `scope` is 'account' or 'workspace'; a workspace scope uses `workspace`
        or the client's environment. With `require_admin_approval` on, an administrative role answers `{"pending": {...}}`."""
        if scope not in ("account", "workspace"):
            raise LakehouseError(f"scope must be 'account' or 'workspace', not '{scope}'")
        scope_id = "*" if scope == "account" else (workspace or self._c.env)
        if not scope_id:
            raise LakehouseError("a workspace scope needs a workspace: pass workspace= or select an environment")
        return self._call("POST", "/assignments", json=_body(
            principal_id=self.principal_id(principal), role_id=self.role(role)["id"], scope_type=scope, scope_id=scope_id, effect=effect,
            days=days, expires_at=expires_at, note=note))

    def unassign(self, assignment_id: str) -> None:
        self._call("DELETE", f"/assignments/{_seg(assignment_id)}")

    def find_assignments(self, principal: str, role: str, *, scope: str | None = None, workspace: str | None = None) -> list[dict[str, Any]]:
        """The assignments of a role to a principal, optionally at one scope."""
        scope_id = None if scope is None else ("*" if scope == "account" else (workspace or self._c.env))
        return self.assignments(principal=principal, role=role, scope_type=scope, scope_id=scope_id)

    # ------------------------------------------------------------------ explain, effective access, reviews

    def explain(self, principal: str, *, permission: str | None = None, kind: str | None = None, object: str | None = None,
                needed: str | None = None, workspace: str | None = None) -> dict[str, Any]:
        """Why a person has or lacks a permission, or a level on an object. Give `permission`, or `kind`, `object` and `needed`."""
        if not permission and not (kind and object and needed):
            raise LakehouseError("explain needs a permission, or an object kind, an object and a needed level")
        return self._call("GET", "/explain", params=_body(principal_id=self.principal_id(principal), permission=permission, kind=kind,
                                                          object=object, needed=needed, workspace=workspace))

    def effective(self, principal: str, *, workspace: str | None = None) -> dict[str, Any]:
        """Everything a principal can do in a workspace, with the role and scope each permission comes from."""
        return self._call("GET", f"/effective/principal/{_seg(self.principal_id(principal))}", params=_body(workspace=workspace))

    def effective_object(self, kind: str, object: str, needed: str, *, workspace: str | None = None) -> dict[str, Any]:
        """Who holds at least `needed` on an object."""
        return self._call("GET", "/effective/object", params=_body(kind=kind, object=object, needed=needed, workspace=workspace))

    def reviews(self, *, workspace: str | None = None, stale_days: int | None = None) -> dict[str, Any]:
        """The access review report: one row per assignment with flags (admin, stale, never_used, expires_soon, expired, inactive)."""
        return self._call("GET", "/reviews", params=_body(workspace=workspace, stale_days=stale_days))

    def reviews_csv(self, *, workspace: str | None = None, stale_days: int | None = None) -> str:
        """The same report as CSV text."""
        r = self._c.request("GET", BASE + "/reviews.csv", params=_body(workspace=workspace, stale_days=stale_days))
        return r.text

    # ------------------------------------------------------------------ approvals and settings

    def approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        return self._call("GET", "/approvals", params=_body(status=status))

    def decide(self, approval_id: str, *, approve: bool, reason: str = "") -> dict[str, Any]:
        """Approves or rejects a pending grant of an administrative role. The requester cannot decide their own request."""
        return self._call("POST", f"/approvals/{_seg(approval_id)}/decision", json={"approve": approve, "reason": reason})

    def settings(self) -> dict[str, Any]:
        return self._call("GET", "/settings")

    def set_settings(self, *, require_admin_approval: bool | None = None, max_assignment_days: int | None = None) -> dict[str, Any]:
        return self._call("PUT", "/settings", json=_body(require_admin_approval=require_admin_approval, max_assignment_days=max_assignment_days))

    # ------------------------------------------------------------------ config as code

    def config_export(self) -> dict[str, Any]:
        """Custom roles and every assignment as a `version: 1` document."""
        return self._call("GET", "/config")

    def config_import(self, config: dict[str, Any], *, dry_run: bool = True, prune: bool = False) -> dict[str, Any]:
        """Applies a config document and returns the plan. `dry_run=True` (the default) writes nothing; `prune` removes what the
        document does not list."""
        return self._call("POST", "/config/import", json={"config": config, "dry_run": dry_run, "prune": prune})
