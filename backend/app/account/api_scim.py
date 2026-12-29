# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account SCIM: `/api/2.1/accounts/{account_id}/scim/v2` and `/api/2.0/accounts/{account_id}/scim/v2` (Users, ServicePrincipals, Groups), served by the control plane.

The account is the one account of this installation, named by the id `stores/account.py account_id()` keeps (shown by `GET /api/account/settings` as `account_id`);
any other id is a 404. Identity is shared by every workspace, so a user, service principal or group made here exists in all of them, and nothing here assigns anyone
to a workspace (the console does that, `api_identity.py`).

This module is the account `Backend` of `app/scim_core.py`, the code the workspace API (`routers/scim.py`) uses too. Every write goes through the account console's
functions (`api_identity.create_principal`, `update_principal`, `delete_principal`, `create_group_record`, `update_group_record`, `delete_group_record`,
`change_group_members`), so the same guard rails (the owner cannot be deleted or deactivated, nobody deletes or deactivates themselves, the owner and you keep the
admin role, only the owner touches an account admin, second administrator approval for administrative groups) and the same account audit entries apply.

Who may: an account admin (the owner, or anyone holding the Account Admin role, a service principal included). That is judged on the person's assignments, so
an API token of an account admin works, and a scope-limited token of one works only with the scopes the route table asks (`admin.read` to read, `admin.manage` to
change, `auth/scopes.py`); the token's cap still applies to every guard behind the write, so a scoped token can never touch what only an account admin may (the
owner, other account admins, the account admin role itself). Anyone else is refused with 403, audited as `permission.denied` in the account trail.

What differs from the workspace API, on purpose:
* `roles` is the account role: `[{"value": "account_admin"}]` on a user makes the user an account admin (POST, PUT and PATCH, `add`, `replace`, `remove`); a PUT that
  sends `roles` makes it the complete list, one that leaves it out changes nothing. Service principals show the role when they hold the Account Admin role (given
  under Assignments) and cannot be given it here. Groups hold roles through Assignments, so a group's `roles` is not written.
* There are no `entitlements`: they are a workspace attribute (the workspace API shows them).
* A user's `groups` are changed through the Group's `members`, as in the workspace API; `userName` and `emails` cannot be changed; `name` is folded into `displayName`;
  `externalId` is kept on groups only.
* `count` is at most 100 (default 100) under 2.1, as Databricks documents, and 10000 (default 10000) under 2.0. Filters are the workspace filters (`eq ne co sw ew`,
  `and`, `or`) at both versions, which includes the exact filters Databricks documents for 2.1.
* Errors are the SCIM error body, as the workspace API answers them, not Databricks' `{error_code, message}`.
"""
from typing import Any

from fastapi import APIRouter, Request

from app import scim_core
from app.account import access, api_identity
from app.routers.settings import current_principal
from app.scim_core import ScimError, values
from app.stores import account as store
from app.stores import settings as settings_store

ACCOUNT_ADMIN = "account_admin"  # the one account role Databricks has for people and service principals


def _roles(raw: Any) -> set[str]:
    named = set(values(raw)) if raw is not None else set()
    unknown = sorted(named - {ACCOUNT_ADMIN})
    if unknown:
        raise ScimError(400, f"Unknown role: {', '.join(unknown)[:200]}. The only account role is {ACCOUNT_ADMIN}.", "invalidValue")
    return named


class Account(scim_core.Backend):
    """The account level: the console's guarded functions, for an account admin who names this account."""

    person_attributes = frozenset({"roles"})
    group_ignored = frozenset({"entitlements", "roles"})

    def __init__(self, max_count: int) -> None:
        self.max_count = self.default_count = max_count

    # ---- who may: decided once, in `enter`, for every operation
    def enter(self, request: Request, p: dict[str, Any]) -> None:
        if not access.holds_account_admin(p["id"]):
            store.audit(p["username"], "permission.denied", "account", None, {"api": "scim", "method": request.method, "path": request.url.path[:200]}, outcome="denied")
            raise ScimError(403, "This needs the account admin role.")
        if request.path_params.get("account_id") != store.account_id():
            raise ScimError(404, "Account not found.")

    def read(self, p: dict[str, Any]) -> None:
        return None

    def write(self, p: dict[str, Any]) -> None:
        return None

    # ---- reading
    @staticmethod
    def _shown(n: dict[str, Any]) -> dict[str, Any]:
        return {**n, "account_admin": access.holds_account_admin(n["id"])}

    def principals(self, kind: str) -> list[dict[str, Any]]:
        return [self._shown(n) for n in settings_store.list_principals(kind)]

    def principal(self, pid: str, kind: str | None = None) -> dict[str, Any]:
        return self._shown(settings_store.get_principal(pid, kind))

    def groups(self) -> list[dict[str, Any]]:
        return settings_store.list_groups()

    def group(self, gid: str) -> dict[str, Any]:
        return settings_store.get_group(gid)

    def attributes_of(self, n: dict[str, Any]) -> dict[str, Any]:
        return {"roles": [{"value": ACCOUNT_ADMIN}]} if n["account_admin"] else {}

    # ---- the account role
    def body_extras(self, kind: str, current: dict[str, Any] | None, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("entitlements"):
            raise ScimError(400, "entitlements are a workspace attribute. Use the workspace SCIM API for them.", "invalidValue")
        if body.get("roles") is None:
            return {}
        return self._role_change(kind, current, ACCOUNT_ADMIN in _roles(body["roles"]))

    def patch_attribute(self, kind: str, current: dict[str, Any], op: str, attr: str, flt: str | None, value: Any, extra: dict[str, Any]) -> dict[str, Any]:
        named = [m.group(1)] if (m := scim_core.BY_VALUE.search(flt or "")) else sorted(_roles(value))
        _roles(named)
        if op == "remove":
            wanted = False if (not named or ACCOUNT_ADMIN in named) else None
        elif op == "add":
            wanted = True if ACCOUNT_ADMIN in named else None
        else:
            wanted = ACCOUNT_ADMIN in named
        return {} if wanted is None else self._role_change(kind, current, wanted)

    @staticmethod
    def _role_change(kind: str, current: dict[str, Any] | None, wanted: bool) -> dict[str, Any]:
        if kind != "user":
            if wanted != bool(current and current["account_admin"]):
                raise ScimError(400, "A service principal gets the Account Admin role under Settings > Identity and access > Assignments, not through SCIM.", "invalidValue")
            return {}
        return {"account_admin": wanted} if (wanted or current is not None) else {}

    def extra_changes(self, before: dict[str, Any], extra: dict[str, Any]) -> bool:
        return "account_admin" in extra and extra["account_admin"] != before["account_admin"]

    # ---- writing
    def create_person(self, p: dict[str, Any], kind: str, username: str, display: str) -> dict[str, Any]:
        made = api_identity.create_principal(kind, api_identity.PrincipalCreate(username=username, display_name=display), p)
        return self.principal(made["id"], kind)

    def update_person(self, p: dict[str, Any], kind: str, pid: str, display: str | None, active: bool | None, extra: dict[str, Any]) -> dict[str, Any]:
        api_identity.update_principal(kind, pid, api_identity.PrincipalUpdate(display_name=display, active=active, account_admin=extra.get("account_admin")), p)
        return self.principal(pid, kind)

    def delete_person(self, p: dict[str, Any], kind: str, pid: str) -> None:
        api_identity.delete_principal(kind, pid, p)

    def create_group(self, p: dict[str, Any], name: str, external_id: str | None) -> dict[str, Any]:
        return api_identity.create_group_record(p, name, "", [], [], external_id)

    def update_group(self, p: dict[str, Any], gid: str, name: str | None, external_id: str | None, extra: dict[str, Any]) -> None:
        api_identity.update_group_record(p, gid, api_identity.GroupUpdate(name=name, external_id=external_id))

    def delete_group(self, p: dict[str, Any], gid: str) -> None:
        api_identity.delete_group_record(p, gid)

    def change_members(self, p: dict[str, Any], gid: str, add: list[str], remove: list[str]) -> dict[str, Any]:
        return api_identity.change_group_members(p, gid, add, remove)


router = APIRouter()
for _version, _count in (("2.1", 100), ("2.0", 10000)):
    _level = APIRouter(prefix=f"/api/{_version}/accounts/{{account_id}}/scim/v2", tags=["account-scim"])
    scim_core.register(_level, Account(_count), current_principal, f"account_scim_{_version.replace('.', '')}")
    router.include_router(_level)
