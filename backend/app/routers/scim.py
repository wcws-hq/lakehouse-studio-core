# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SCIM 2.0 API at `/api/2.0/preview/scim/v2` (Databricks workspace SCIM): Users, Groups, ServicePrincipals and Me.

A thin facade over the identity store. It has no rules of its own: every write goes through the same functions as the Settings > Identity and access pages
(`routers/settings.py` `principal_create`, `principal_update`, `principal_delete`, `create_group`, `update_group`, `delete_group`, and `rbac_admin.change_group_members`),
so the same guards (`rbac_admin.guard_*`, last administrator, group owners, approvals for administrative groups) and the same audit events apply, and the same
permissions decide: reading needs identity.read (or identity.manage, admin.manage), changing needs identity.manage (or admin.manage); a group owner may change the
members of their group; anyone may read their own record (`Me`). API tokens reach it with the `admin.read` and `admin.manage` scopes (`auth/scopes.py`).

The parsing, filters, paging, PATCH handling and handlers are `app/scim_core.py`, shared with the account level (`account/api_scim.py`); this module is the
workspace `Backend` for it and the `Me` route. Shapes follow Databricks (https://docs.databricks.com/api/workspace/users, .../groups, .../serviceprincipals):
`count` is at most 100.

What differs, on purpose:
* `entitlements` (workspace-access, databricks-sql-access, allow-cluster-create, allow-instance-pool-create) are readable and writable on users, service principals and
  groups: each is a named bundle of permissions (`auth/permissions.py`) held through hidden system roles at workspace scope (`rbac_admin.plan_entitlements`), shown as
  every one whose bundle a holder's roles, groups and grants cover. One a role, a group or being the owner gives cannot be removed here (400 saying where it comes
  from); an empty `entitlements` on a POST or PUT changes nothing; `workspace-consume` is a 400 (there is no consumer access here).
* `userName` and `emails` cannot be changed (Databricks ignores such changes too); a user's `groups` are changed through the Group's `members`; `roles` (cloud
  instance profiles) do not exist here. `externalId` is kept on groups only (Databricks reserves it on users).
* A service principal's `displayName` is its name; `applicationId` is a stable UUID derived from its id and cannot be chosen.
* Listing people needs identity.read (Directory minimisation); Databricks lets every workspace user list.
* A change that needs a second administrator's approval (adding to a group that holds an administrative role) answers 409 and the request is sent.
"""
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from app import scim_core
from app.auth import rbac, rbac_admin
from app.routers import settings as people
from app.routers.settings import audit, current_principal
from app.scim_core import Scim, ScimError, project, scim, values
from app.stores import settings as store

router = APIRouter(prefix="/api/2.0/preview/scim/v2", tags=["scim"])


class Workspace(scim_core.Backend):
    """The workspace level: the settings pages' functions and permissions, in the workspace the request is for."""

    person_attributes = frozenset({"entitlements"})
    group_attributes = frozenset({"entitlements"})

    # ---- who may
    def _need(self, p: dict[str, Any], *permissions: str) -> None:
        if not rbac.has_any(p["id"], *permissions):
            audit(p, "permission.denied", details={"permission": " or ".join(permissions)}, outcome="denied")
            raise ScimError(403, "requires permission " + " or ".join(permissions))

    def read(self, p: dict[str, Any]) -> None:
        self._need(p, "identity.read", "identity.manage", "admin.manage")

    def write(self, p: dict[str, Any]) -> None:
        self._need(p, "identity.manage", "admin.manage")

    def read_person(self, p: dict[str, Any], pid: str) -> None:
        """Your own record for anyone, anyone else's as for the list."""
        if pid != p["id"]:
            self.read(p)

    def read_group(self, p: dict[str, Any], gid: str) -> None:
        if not (rbac.has_any(p["id"], "identity.read", "identity.manage", "admin.manage") or rbac_admin.is_group_owner(p["id"], gid)):
            self.read(p)

    def edit_members(self, p: dict[str, Any], gid: str) -> None:
        if not rbac_admin.can_manage_group_members(p, gid):
            self.write(p)

    # ---- reading
    def principals(self, kind: str) -> list[dict[str, Any]]:
        return store.list_principals(kind)

    def principal(self, pid: str, kind: str | None = None) -> dict[str, Any]:
        return store.get_principal(pid, kind)

    def groups(self) -> list[dict[str, Any]]:
        return store.list_groups()

    def group(self, gid: str) -> dict[str, Any]:
        return store.get_group(gid)

    def attributes_of(self, n: dict[str, Any]) -> dict[str, Any]:
        return {"entitlements": [{"value": e["name"]} for e in n["entitlements"]]}

    def group_attributes_of(self, g: dict[str, Any]) -> dict[str, Any]:
        return {"entitlements": [{"value": e["name"]} for e in g["entitlements"]]}

    # ---- entitlements and roles
    @staticmethod
    def _entitlements_after(current: dict[str, Any], op: str, flt: str | None, value: Any, extra: dict[str, Any]) -> dict[str, Any]:
        """What one PATCH operation on `entitlements` leaves the holder with, building on the operations before it: add, replace, remove by name (`entitlements[value eq "x"]`
        or a list), and remove with no name (every explicit grant: what a role or group gives stays)."""
        named = [m.group(1)] if (m := scim_core.BY_VALUE.search(flt or "")) else values(value) if value is not None else []
        given = set(rbac_admin.clean_entitlements(named))
        wanted = set(extra["entitlements"]) if "entitlements" in extra else {e["name"] for e in current["entitlements"]}
        if op == "add":
            wanted |= given
        elif op == "replace":
            wanted = given
        elif given:
            wanted -= given
        else:
            wanted = {e["name"] for e in current["entitlements"] if e["inherited"] and not e["direct"]}
        return {"entitlements": sorted(wanted)}

    @staticmethod
    def _entitlements_differ(before: dict[str, Any], extra: dict[str, Any]) -> bool:
        return "entitlements" in extra and set(extra["entitlements"]) != {e["name"] for e in before["entitlements"]}

    def body_extras(self, kind: str, current: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("roles"):
            raise ScimError(400, "roles (cloud instance profiles) are not supported. Access comes from role assignments.", "invalidValue")
        return {"entitlements": rbac_admin.clean_entitlements(values(body["entitlements"]))} if body.get("entitlements") else {}

    def patch_attribute(self, kind: str, current: dict[str, Any], op: str, attr: str, flt: str | None, value: Any, extra: dict[str, Any]) -> dict[str, Any]:
        return self._entitlements_after(current, op, flt, value, extra)

    def extra_changes(self, before: dict[str, Any], extra: dict[str, Any]) -> bool:
        return self._entitlements_differ(before, extra)

    def group_body_extras(self, current: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any]:
        return {"entitlements": rbac_admin.clean_entitlements(values(body["entitlements"]))} if body.get("entitlements") else {}

    def group_patch_attribute(self, current: dict[str, Any], op: str, flt: str | None, value: Any, extra: dict[str, Any]) -> dict[str, Any]:
        return self._entitlements_after(current, op, flt, value, extra)

    def group_extra_changes(self, before: dict[str, Any], extra: dict[str, Any]) -> bool:
        return self._entitlements_differ(before, extra)

    # ---- writing
    def create_person(self, p: dict[str, Any], kind: str, username: str, display: str) -> dict[str, Any]:
        return people.principal_create(p, kind, people.PrincipalCreate(username=username, display_name=display))

    def update_person(self, p: dict[str, Any], kind: str, pid: str, display: str | None, active: bool | None, extra: dict[str, Any]) -> dict[str, Any]:
        return people.principal_update(p, kind, pid, people.PrincipalUpdate(display_name=display, active=active, entitlements=extra.get("entitlements")))

    def delete_person(self, p: dict[str, Any], kind: str, pid: str) -> None:
        people.principal_delete(p, kind, pid)

    def create_group(self, p: dict[str, Any], name: str, external_id: str | None) -> dict[str, Any]:
        return people.create_group(people.GroupCreate(name=name, external_id=external_id), p)

    def update_group(self, p: dict[str, Any], gid: str, name: str | None, external_id: str | None, extra: dict[str, Any]) -> None:
        people.update_group(gid, people.GroupUpdate(name=name, external_id=external_id, entitlements=extra.get("entitlements")), p)

    def delete_group(self, p: dict[str, Any], gid: str) -> None:
        people.delete_group(gid, p)

    def change_members(self, p: dict[str, Any], gid: str, add: list[str], remove: list[str]) -> dict[str, Any]:
        return rbac_admin.change_group_members(p, gid, add=add, remove=remove)


WORKSPACE = Workspace()
scim_core.register(router, WORKSPACE, current_principal, "scim")


@router.get("/Me", name="scim_me")
@scim
async def me(request: Request, p: dict[str, Any] = Depends(current_principal)):
    """The caller's own record: any signed-in person or token (Databricks scope: any scoped token)."""
    q = {k: request.query_params.get(k) for k in ("attributes", "excludedAttributes")}
    return Scim(project(WORKSPACE.person(await run_in_threadpool(store.get_principal, p["id"])), q["attributes"], q["excludedAttributes"]))
