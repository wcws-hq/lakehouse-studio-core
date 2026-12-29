# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Changing who can do what: custom roles, role assignments, group ownership and membership, approvals and the access review.

Every change here is checked against the same safety rules and recorded in the audit log:
* protected roles (Owner, Admin, Editor, Viewer, Account Admin and the presets) are templates: they are cloned, never edited or deleted;
* nobody may hand out a permission they do not hold themselves (a role with `code.execute` cannot be created, granted or put in a group by someone without it);
* the last standing administrator cannot be removed, demoted, denied, deactivated or deleted, and the owner's Owner assignment cannot be touched (break-glass);
* granting yourself more than you hold is audited as `rbac.self_elevation`; with the setting `require_admin_approval` on, granting an administrative role
  (anything holding admin.manage, identity.manage or account.admin) waits for a second administrator, and a person can never approve their own request;
* a role that is in use cannot be deleted until its assignments are moved to another role.
Decisions themselves are in `rbac.py`; this module only writes.
"""
import csv
import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, NoReturn

from app.auth import permissions as perms
from app.auth import rbac, rbac_schema
from app.auth import scopes as token_scopes
from app.stores import settings as store

Invalid, NotFound, Conflict = store.Invalid, store.NotFound, store.Conflict


class Forbidden(store.StoreError):
    status = 403


# ------------------------------------------------------------------------------------------------------------------------------ helpers


def _audit(actor: dict[str, Any], action: str, target_type: str, target_id: str | None, target_name: str | None, details: dict[str, Any] | None = None,
           outcome: str = "success") -> None:
    store.record_audit(actor["username"], action, target_type, target_id, target_name, details, outcome, actor_id=actor["id"])


def held_by(actor: dict[str, Any], env: str | None = None) -> set[str]:
    """What the actor holds as far as handing out is concerned: their workspace permissions in `env` (default: the active workspace), capped by the token of this
    request, plus their account permissions (never granted through a scope-limited token)."""
    base = set(rbac.access_in(rbac.snapshot(), actor["id"], env).permissions) if env else set(rbac.own_permissions(actor["id"]))
    return set(token_scopes.restrict(actor["id"], base)) | set(rbac.account_permissions(actor["id"]))


def _is_owner(actor: dict[str, Any]) -> bool:
    """The owner holds everything, but not through a scope-limited token: a token only ever narrows what its owner holds."""
    return rbac.is_owner(actor["id"]) and not token_scopes.limited(actor["id"])


def can_manage(actor: dict[str, Any], scope_type: str, scope_id: str | None) -> bool:
    """May the actor change role assignments at this scope? The owner and account admins everywhere; otherwise identity.manage or admin.manage held at that very scope
    (a workspace administrator manages their workspace, not the account). Account scope is never managed through a scope-limited token."""
    if _is_owner(actor) or rbac.has_account_permission(actor["id"], "account.admin"):
        return True
    if scope_type == "account" and token_scopes.limited(actor["id"]):
        return False
    env = scope_id if scope_type == "workspace" else None
    held = rbac.access_in(rbac.snapshot(), actor["id"], env).permissions
    return bool(token_scopes.restrict(actor["id"], set(held & {"identity.manage", "admin.manage"})))


def require_manager(actor: dict[str, Any], scope_type: str, scope_id: str | None) -> None:
    if not can_manage(actor, scope_type, scope_id):
        raise Forbidden("You cannot change roles at this scope. It needs identity.manage there, or the account admin role.")


def _refuse(actor: dict[str, Any], what: str, message: str, target_id: str | None = None) -> NoReturn:
    """Audit a refused identity change as a denial, then refuse it."""
    _audit(actor, "permission.denied", "principal" if target_id else "rbac", target_id, None, {"action": what}, outcome="denied")
    raise Forbidden(message)


def _require_standing(actor: dict[str, Any], scopes: set[tuple[str, str | None]], what: str) -> None:
    """The actor must manage identity at every scope in `scopes` ((`account`, None) or (`workspace`, slug)): what is changed applies there. Refusals are audited."""
    for scope_type, scope_id in sorted(scopes, key=lambda s: (s[0], s[1] or "")):
        if not can_manage(actor, scope_type, scope_id):
            where = "account scope (every workspace)" if scope_type == "account" else f"workspace {scope_id}"
            _refuse(actor, what, f"You cannot {what}: it applies at {where}, where you need identity.manage or the account admin role.")


def require_account_admin(actor: dict[str, Any], what: str) -> None:
    """`what` is for account admins, the owner included; a scope-limited token is never one. A refusal is audited."""
    if not (_is_owner(actor) or rbac.is_account_admin(actor["id"])):
        _refuse(actor, what, f"Only account admins can {what}.")


def guard_target(actor: dict[str, Any], target_id: str, what: str) -> None:
    """Acting on another person's sign-in or existence (`what`: "reset the password of", "delete", "issue a token for", ...) needs standing over everything they command:
    only the owner touches the owner or an account admin, and someone who administers a workspace (or the account) is touched only by people who manage identity
    there. A person with nothing beyond ordinary access needs only the permission of the calling route."""
    if _is_owner(actor):
        return
    who = "the workspace owner" if rbac.is_owner(target_id) else "an account admin" if rbac.is_account_admin(target_id) else None
    if who:
        _refuse(actor, what, f"Only the workspace owner can {what} {who}.", target_id)
    from app.stores import environments as control  # local: the control store is only needed to list workspaces
    s = rbac.snapshot()
    places: list[tuple[str, str | None]] = [("account", None), *(("workspace", e["slug"]) for e in control.list_envs())]
    for scope_type, scope_id in places:
        if rbac.access_in(s, target_id, scope_id).permissions & perms.GRANTS_ADMIN and not can_manage(actor, scope_type, scope_id):
            where = "the account" if scope_type == "account" else f"workspace {scope_id}"
            _refuse(actor, what, f"You cannot {what} someone who administers {where}. It needs identity.manage there, or the account admin role.", target_id)


def guard_removal(actor: dict[str, Any], target_id: str, verb: str) -> None:
    """Deleting or deactivating a person or service principal (`verb`: "delete" or "deactivate"): never the owner, never yourself, and only with standing over whatever
    they administer."""
    if rbac.is_owner(target_id):
        raise Conflict(f"The workspace owner cannot be {verb}d.")
    if target_id == actor["id"]:
        raise Conflict(f"You cannot {verb} yourself.")
    guard_target(actor, target_id, verb)


def _commit(c: sqlite3.Connection) -> None:
    """The last-admin rule, checked on the uncommitted state: refusing raises and the caller's transaction rolls back."""
    if not rbac.standing_admin_exists(c):
        raise Invalid("This would leave no active administrator. At least one active user must keep admin.manage through an assignment that does not expire.")


def _done() -> None:
    rbac.invalidate()


def _role_row(c: sqlite3.Connection, rid: str) -> sqlite3.Row:
    r = c.execute("select * from roles where id=?", (rid,)).fetchone()
    if r is None:
        raise NotFound("role not found")
    return r


def _fold(name: str) -> str:
    """A role name as create_role compares it with the others: SQLite lower(), which folds ASCII letters only."""
    with store._idb() as c:
        return c.execute("select lower(?)", (name,)).fetchone()[0]


def _check_perms(values: list[str]) -> list[str]:
    bad = [p for p in values if p not in perms.PERMISSIONS]
    if bad:
        raise Invalid(f"unknown permissions: {', '.join(bad)}")
    return sorted(set(values))


def _exceeds(actor: dict[str, Any], values: set[str] | frozenset[str], env: str | None = None) -> set[str]:
    """The permissions in `values` the actor may not hand out. The owner may hand out anything; an account admin any workspace permission (they administer the
    account; the audit trail and the approval setting are what watch them), but account permissions only if they hold them."""
    if _is_owner(actor):
        return set()
    over = set(values) - held_by(actor, env)
    if over and "account.admin" in held_by(actor):
        over &= perms.ACCOUNT_PERMISSIONS
    return over


def _require_may_grant(actor: dict[str, Any], values: set[str] | frozenset[str], what: str, env: str | None = None) -> None:
    over = sorted(_exceeds(actor, values, env))
    if over:
        raise Forbidden(f"You cannot {what} permissions you do not hold yourself: {', '.join(over)}.")


def set_account_admin(actor: dict[str, Any], pid: str, on: bool) -> None:
    """Make a user an account admin (the Account Admin role at account scope) or take it away. The owner always administers the account."""
    store.get_principal(pid, "user")
    role = store.get_role(rbac_schema.role_id_by_name(perms.ACCOUNT_ADMIN_ROLE))
    have = [a for a in list_assignments(principal_id=pid, role_id=role["id"], scope_type="account") if a["effect"] == "allow"]
    if on and not have:
        create_assignment(actor, pid, role["id"], "account")
    elif not on:
        for a in have:
            delete_assignment(actor, a["id"])


def forget_workspace(slug: str) -> None:
    """A workspace was deleted: its role assignments go with it."""
    with store._idb() as c:
        c.execute("delete from role_assignments where scope_type='workspace' and scope_id=?", (slug,))
    _done()


# ----------------------------------------------------------------------------------------------------------------------------- settings

SETTING_DEFAULTS: dict[str, Any] = {"require_admin_approval": False, "max_assignment_days": 0}


def get_settings() -> dict[str, Any]:
    with store._idb() as c:
        stored = {r["key"]: json.loads(r["value"]) for r in c.execute("select key, value from rbac_settings")}
    return {**SETTING_DEFAULTS, **{k: v for k, v in stored.items() if k in SETTING_DEFAULTS}}


def _admin_route_refusal(actor: dict[str, Any]) -> str | None:
    """Why `actor` may not hand out administrative power through a route that can neither ask for approval nor set an expiry (a form, a role edit, a role move), or
    None. The owner may, as for assignments. The reason completes "... which/giving it ...": a sentence fragment."""
    if _is_owner(actor):
        return None
    settings = get_settings()
    if settings["require_admin_approval"]:
        return "needs a second administrator's approval"
    if settings["max_assignment_days"]:
        return f"has to expire within {settings['max_assignment_days']} days"
    return None


def update_settings(actor: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """`require_admin_approval`: granting an administrative role needs a second administrator. `max_assignment_days`: 0 or the longest an assignment of an
    administrative role may last (0 means unlimited). They apply to every workspace, so changing them needs account standing."""
    _require_standing(actor, {("account", None)}, "change the access settings")
    for k, v in values.items():
        if k not in SETTING_DEFAULTS:
            raise Invalid(f"unknown access setting: {k}")
        if k == "require_admin_approval" and not isinstance(v, bool):
            raise Invalid("require_admin_approval must be true or false")
        if k == "max_assignment_days" and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 3650):
            raise Invalid("max_assignment_days must be a whole number of days from 0 to 3650")
    before = get_settings()
    with store._idb() as c:
        for k, v in values.items():
            c.execute("insert into rbac_settings (key,value) values (?,?) on conflict(key) do update set value=excluded.value", (k, json.dumps(v)))
    after = get_settings()
    changes = {k: {"from": before[k], "to": after[k]} for k in values if before[k] != after[k]}
    if changes:
        _audit(actor, "rbac.settings.update", "rbac", None, None, changes)
    return after


# ------------------------------------------------------------------------------------------------------------------------------- roles


def role_view(rid: str) -> dict[str, Any]:
    return {**store.get_role(rid), "usage": role_usage(rid, brief=True)}


def create_role(actor: dict[str, Any], name: str, description: str, permission_keys: list[str]) -> dict[str, Any]:
    name = store.clean_name(name, "role name")
    description = store.clean_text(description or "", "role description")
    values = _check_perms(permission_keys)
    if not values:
        raise Invalid("choose at least one permission for the role")
    _require_may_grant(actor, set(values), "put into a role")
    rid = rbac_schema.uid()
    packed = json.dumps(values)
    with store._idb() as c:
        c.execute("begin immediate")  # see settings.create_principal
        if c.execute("select 1 from roles where lower(name)=lower(?)", (name,)).fetchone():
            raise Conflict(f"role {name} already exists")
        c.execute("insert into roles (id,name,description,permissions,builtin,kind,version,updated_at,updated_by) values (?,?,?,?,0,'custom',1,?,?)",
                  (rid, name, description, packed, rbac_schema.now(), actor["username"]))
        c.execute("insert into role_versions values (?,?,?,?,?,?,?,?)", (rid, 1, name, description, packed, actor["username"], rbac_schema.now(), "created"))
    _done()
    _audit(actor, "role.create", "role", rid, name, {"permissions": values, "risk": perms.risk_of(values)})
    return role_view(rid)


def clone_role(actor: dict[str, Any], rid: str, name: str | None = None) -> dict[str, Any]:
    src = store.get_role(rid)
    wanted = (name or f"{src['name']} copy").strip()
    n, candidate = 1, wanted
    with store._idb() as c:
        while c.execute("select 1 from roles where lower(name)=lower(?)", (candidate,)).fetchone():
            n += 1
            candidate = f"{wanted} {n}"
    return create_role(actor, candidate if name is None else wanted, f"Copy of {src['name']}. {src['description']}".strip(), src["permissions"])


def _editable(role: dict[str, Any]) -> None:
    if role["kind"] != "custom":
        raise Invalid(f"{role['name']} is a protected {'preset' if role['kind'] == 'preset' else 'role'} and cannot be edited. Clone it to make your own version.")


def impact_of_role_change(rid: str, new_permissions: list[str] | None) -> dict[str, Any]:
    """Who would see their effective access change if role `rid` held `new_permissions` (None: if it were deleted). Counts and names, with what each gains or loses."""
    s = rbac.snapshot()
    role = s.roles.get(rid)
    if role is None:
        raise NotFound("role not found")
    after_perms = frozenset(_check_perms(new_permissions)) if new_permissions is not None else frozenset()
    alt = rbac.with_role(s, rid, after_perms if new_permissions is not None else None)
    users: list[dict[str, Any]] = []
    groups: dict[str, str] = {}
    for holder, items in s.assignments.items():
        for a in items:
            if a.role_id == rid and holder in s.group_names:
                groups[holder] = s.group_names[holder]
    for pid, p in s.principals.items():
        if not p["active"] or p["kind"] not in ("user", "service_principal"):
            continue
        envs: set[str | None] = set()
        for holder in (pid, *rbac.group_closure(s, pid)):
            for a in s.assignments.get(holder, ()):
                if a.role_id == rid:
                    envs.add(a.scope_id if a.scope_type == "workspace" else None)
        if not envs:
            continue
        gained: set[str] = set()
        lost: set[str] = set()
        for env in envs:
            before, after = rbac.access_in(s, pid, env).permissions, rbac.access_in(alt, pid, env).permissions
            gained |= after - before
            lost |= before - after
        if gained or lost:
            users.append({"id": pid, "username": p["username"], "kind": p["kind"], "gains": sorted(gained), "loses": sorted(lost)})
    return {"role": role.name, "users": users, "groups": [{"id": g, "name": n} for g, n in groups.items()], "user_count": len(users), "group_count": len(groups),
            "summary": f"{len(users)} user{'s' if len(users) != 1 else ''} and {len(groups)} group{'s' if len(groups) != 1 else ''} will change effective access"}


def _guard_role_edit(actor: dict[str, Any], rid: str, role: dict[str, Any], new_perms: list[str]) -> set[str]:
    """The refusals an edit of a custom role to `new_perms` meets (permissions the actor lacks, an in-use role that would make its holders administrators, standing at
    every scope where it is used). Returns the added permissions. One place, so a config import finds them before it writes anything."""
    added = set(new_perms) - set(role["permissions"])
    if added:
        _require_may_grant(actor, added, "add to a role")
        if added & perms.GRANTS_ADMIN and role_usage(rid, brief=True)["assignments"] and (reason := _admin_route_refusal(actor)):
            raise Conflict(f"{role['name']} is in use: adding {', '.join(sorted(added & perms.GRANTS_ADMIN))} would make everyone who holds it an administrator, which {reason}. "
                           "Clone the role, add the permissions to the clone and give the clone through Assignments.")
    if new_perms != role["permissions"]:
        _require_standing(actor, _role_scopes(rid), "change what this role grants")  # roles are account-wide: everyone who holds it, wherever, is affected
    return added


def update_role(actor: dict[str, Any], rid: str, name: str | None, description: str | None, permission_keys: list[str] | None, note: str = "") -> dict[str, Any]:
    role = store.get_role(rid)
    _editable(role)
    new_name = store.clean_name(name, "role name") if name is not None else role["name"]
    new_desc = store.clean_text(description, "role description") if description is not None else role["description"]
    new_perms = _check_perms(permission_keys) if permission_keys is not None else role["permissions"]
    if not new_perms:
        raise Invalid("choose at least one permission for the role")
    if (new_name, new_desc, new_perms) == (role["name"], role["description"], role["permissions"]):
        return role_view(rid)  # a repeated save (double click, retry) changes nothing, so it adds no version and no audit row
    added = _guard_role_edit(actor, rid, role, new_perms)
    impact = impact_of_role_change(rid, new_perms) if new_perms != role["permissions"] else None
    version = role["version"] + 1
    packed = json.dumps(new_perms)
    with store._idb() as c:
        if c.execute("select 1 from roles where lower(name)=lower(?) and id<>?", (new_name, rid)).fetchone():
            raise Conflict(f"role {new_name} already exists")
        c.execute("update roles set name=?, description=?, permissions=?, version=?, updated_at=?, updated_by=? where id=?",
                  (new_name, new_desc, packed, version, rbac_schema.now(), actor["username"], rid))
        c.execute("insert into role_versions values (?,?,?,?,?,?,?,?)", (rid, version, new_name, new_desc, packed, actor["username"], rbac_schema.now(), note.strip()[:200]))
        _commit(c)
    _done()
    _audit(actor, "role.update", "role", rid, new_name, {"version": version, "from": role["permissions"], "to": new_perms, "added": sorted(added),
                                                         "removed": sorted(set(role["permissions"]) - set(new_perms)), "affected_users": impact["user_count"] if impact else 0,
                                                         "affected_groups": impact["group_count"] if impact else 0})
    return role_view(rid)


def role_usage(rid: str, brief: bool = False) -> dict[str, Any]:
    """Who holds the role and where. `brief` returns only the counts."""
    store.get_role(rid)
    with store._idb() as c:
        rows = c.execute("select a.*, p.username puser, p.kind pkind, g.name gname from role_assignments a left join principals p on p.id=a.principal_id "
                         "left join groups g on g.id=a.principal_id where a.role_id=? order by a.created_at, a.id", (rid,)).fetchall()
    items = [{"assignment_id": r["id"], "principal_id": r["principal_id"], "principal_kind": r["principal_kind"], "name": r["gname"] or r["puser"] or r["principal_id"],
              "scope_type": r["scope_type"], "scope_id": r["scope_id"], "effect": r["effect"], "expires_at": r["expires_at"], "source": r["source"]} for r in rows]
    counts = {"assignments": len(items), "users": sum(1 for i in items if i["principal_kind"] == "user"), "groups": sum(1 for i in items if i["principal_kind"] == "group"),
              "service_principals": sum(1 for i in items if i["principal_kind"] == "service_principal")}
    return counts if brief else {**counts, "items": items}


def _role_scopes(rid: str) -> set[tuple[str, str | None]]:
    """Where the role is assigned: (`account`, None) and (`workspace`, slug)."""
    return {(i["scope_type"], i["scope_id"] if i["scope_type"] == "workspace" else None) for i in role_usage(rid)["items"]}


def delete_role(actor: dict[str, Any], rid: str, reassign_to: str | None = None) -> dict[str, Any]:
    role = store.get_role(rid)
    _editable(role)
    usage = role_usage(rid, brief=True)
    if usage["assignments"]:
        _require_standing(actor, _role_scopes(rid), "delete a role that is assigned")
    if usage["assignments"] and not reassign_to:
        raise Conflict(f"{role['name']} is assigned {usage['assignments']} time{'s' if usage['assignments'] != 1 else ''} "
                       f"({usage['users']} users, {usage['groups']} groups, {usage['service_principals']} service principals). Choose a role to move them to, or remove the assignments first.")
    moved = 0
    with store._idb() as c:
        if usage["assignments"]:
            target = store.get_role(reassign_to or "")
            if target["id"] == rid:
                raise Invalid("choose a different role to move the assignments to")
            _require_may_grant(actor, set(target["permissions"]), "hand out")
            if (set(target["permissions"]) - set(role["permissions"])) & perms.GRANTS_ADMIN and (reason := _admin_route_refusal(actor)):
                raise Conflict(f"{target['name']} is administrative and {role['name']} is not: moving its holders there {reason}. Give {target['name']} through Assignments instead.")
            for a in c.execute("select * from role_assignments where role_id=?", (rid,)).fetchall():
                clash = c.execute("select id from role_assignments where principal_id=? and role_id=? and scope_type=? and scope_id=? and effect=?",
                                  (a["principal_id"], target["id"], a["scope_type"], a["scope_id"], a["effect"])).fetchone()
                if clash:
                    c.execute("delete from role_assignments where id=?", (a["id"],))
                else:
                    c.execute("update role_assignments set role_id=? where id=?", (target["id"], a["id"]))
                moved += 1
        c.execute("delete from role_versions where role_id=?", (rid,))
        c.execute("delete from roles where id=?", (rid,))
        _commit(c)
    _done()
    _audit(actor, "role.delete", "role", rid, role["name"], {"reassigned": moved, "reassigned_to": reassign_to})
    return role


def role_versions(rid: str) -> list[dict[str, Any]]:
    store.get_role(rid)
    with store._idb() as c:
        rows = c.execute("select * from role_versions where role_id=? order by version desc", (rid,)).fetchall()
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        now_perms = json.loads(r["permissions"])
        prev = json.loads(rows[i + 1]["permissions"]) if i + 1 < len(rows) else []
        out.append({"version": r["version"], "name": r["name"], "description": r["description"], "permissions": now_perms, "changed_by": r["changed_by"],
                    "changed_at": r["changed_at"], "note": r["note"], "added": sorted(set(now_perms) - set(prev)), "removed": sorted(set(prev) - set(now_perms))})
    return out


# ------------------------------------------------------------------------------------------------------------------------- assignments


def _parse_expiry(expires_at: str | None, days: int | None) -> str | None:
    if days is not None:
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
            raise Invalid("expiry must be between 1 and 3650 days")
        return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
    if not expires_at:
        return None
    try:
        d = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError as e:
        raise Invalid("expiry must be an ISO date or date and time, for example 2026-12-31 or 2026-12-31T17:00:00Z") from e
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if d <= datetime.now(timezone.utc):
        raise Invalid("expiry must be in the future")
    return d.isoformat(timespec="seconds")


def _holder(c: sqlite3.Connection, holder_id: str) -> tuple[str, str]:
    """(principal_kind, display name) of a user, service principal or group."""
    p = c.execute("select kind, username from principals where id=?", (holder_id,)).fetchone()
    if p:
        return p["kind"], p["username"]
    g = c.execute("select name from groups where id=?", (holder_id,)).fetchone()
    if g:
        return "group", g["name"]
    raise NotFound(f"unknown user, service principal or group: {holder_id}")


def _validate_scope(scope_type: str, scope_id: str | None) -> str:
    if scope_type not in perms.SCOPE_TYPES:
        raise Invalid(f"scope must be one of {', '.join(perms.SCOPE_TYPES)}")
    if scope_type == "account":
        return perms.ACCOUNT_SCOPE_ID
    from app.stores import environments as control
    if not scope_id or control.find_env(scope_id) is None:
        raise Invalid(f"unknown workspace: {scope_id}")
    return scope_id


def _grants_admin(values: set[str] | frozenset[str]) -> bool:
    return bool(set(values) & perms.GRANTS_ADMIN)


def _would_self_elevate(actor: dict[str, Any], holder_id: str, role_perms: set[str] | frozenset[str], env: str | None = None) -> bool:
    """True when the holder is the actor, or a group the actor belongs to, and the role adds something the actor does not hold there (an account admin handing
    themselves a workspace role, an administrator handing themselves another workspace's admin role)."""
    return _is_mine(actor, holder_id) and bool(set(role_perms) - held_by(actor, env))


def _is_mine(actor: dict[str, Any], holder_id: str) -> bool:
    """The holder is the actor or a group the actor is in (nested ones included): a change to it is a change to the actor's own access."""
    return holder_id == actor["id"] or holder_id in rbac.group_ids(actor["id"])


def _capped_expiry(actor: dict[str, Any], effect: str, role_perms: set[str] | frozenset[str] | list[str], expiry: str | None, cap_days: int, *, none_means_cap: bool = True) -> str | None:
    """An allow assignment of an administrative role made by anyone but the owner lasts at most `cap_days` (the setting `max_assignment_days`, 0 for no limit): no
    expiry means the longest, a later one is refused (`none_means_cap` False: no expiry is refused too)."""
    if effect != "allow" or not cap_days or not _grants_admin(set(role_perms)) or _is_owner(actor):
        return expiry
    limit = datetime.now(timezone.utc) + timedelta(days=cap_days)
    if expiry is None and none_means_cap:
        return limit.isoformat(timespec="seconds")
    if expiry is None or datetime.fromisoformat(expiry) > limit + timedelta(minutes=1):
        raise Invalid(f"administrative roles can be given for at most {cap_days} days here (access setting max_assignment_days)")
    return expiry


def _check_expiry_change(actor: dict[str, Any], holder_id: str, effect: str, role_perms: set[str] | frozenset[str] | list[str], old: str | None, new: str | None) -> None:
    """Changing when an existing assignment ends (`new` None: it never ends). Nobody lengthens their own grant or shortens a denial that applies to them (the owner
    may), and an administrative grant never outlasts `max_assignment_days`."""
    if _is_owner(actor):
        return
    when_old = datetime.fromisoformat(old) if old else None
    when_new = datetime.fromisoformat(new) if new else None
    longer = when_old is not None and (when_new is None or when_new > when_old)
    shorter = when_new is not None and (when_old is None or when_new < when_old)
    if _is_mine(actor, holder_id) and (longer if effect == "allow" else shorter):
        _refuse(actor, "change the end of your own access", "You cannot lengthen your own access or shorten a denial that applies to you. Another administrator has to.")
    _capped_expiry(actor, effect, role_perms, new, get_settings()["max_assignment_days"], none_means_cap=False)


def _guard_assignment(actor: dict[str, Any], holder_id: str, role: dict[str, Any], scope_type: str, scope_id: str | None, effect: str) -> str:
    """The refusals a new assignment of `role` meets (scope, standing there, a permission the actor lacks, denying the owner, the Owner role). Returns the validated scope
    id. One place, so a config import finds them before it writes anything."""
    scope_id = _validate_scope(scope_type, scope_id)
    require_manager(actor, scope_type, scope_id)
    if scope_type == "workspace" and set(role["permissions"]) <= perms.ACCOUNT_PERMISSIONS:
        raise Invalid(f"{role['name']} only holds account permissions, so it can only be assigned at account scope")
    if effect == "allow":
        _require_may_grant(actor, set(role["permissions"]), "hand out", scope_id if scope_type == "workspace" else None)
    if effect == "deny" and rbac.is_owner(holder_id):
        raise Forbidden("The workspace owner cannot be denied anything (break-glass access).")
    if role["name"] == perms.OWNER_ROLE and not _is_owner(actor):
        raise Forbidden("Only the owner can hand out the Owner role.")
    return scope_id


def create_assignment(actor: dict[str, Any], holder_id: str, role_id: str, scope_type: str, scope_id: str | None = None, *, effect: str = "allow",
                      expires_at: str | None = None, days: int | None = None, note: str = "", source: str = "manual", approved_by: str | None = None) -> dict[str, Any]:
    """Give a role to a user, service principal or group at account or workspace scope. Returns the assignment, or `{"pending": approval}` when the setting
    `require_admin_approval` makes a second administrator decide."""
    if effect not in ("allow", "deny"):
        raise Invalid("effect must be allow or deny")
    note = store.clean_text(note, "note")  # a note shown in lists, approvals and the review export must not reorder or hide text
    role = store.get_role(role_id)
    if role["kind"] == perms.ENTITLEMENT_ROLE_KIND:
        raise Invalid(f"{role['name']} is not a role. Entitlements are given on a person, service principal or group, under their entitlements.")
    scope_id = _guard_assignment(actor, holder_id, role, scope_type, scope_id, effect)
    expiry = _parse_expiry(expires_at, days)
    settings = get_settings()
    admin_role = _grants_admin(role["permissions"])
    expiry = _capped_expiry(actor, effect, role["permissions"], expiry, settings["max_assignment_days"])
    env = scope_id if scope_type == "workspace" else None
    with store._idb() as c:
        kind, name = _holder(c, holder_id)
    self_elevation = effect == "allow" and _would_self_elevate(actor, holder_id, role["permissions"], env)
    if effect == "allow" and admin_role and settings["require_admin_approval"] and approved_by is None and not _is_owner(actor):
        pending = _request_approval(actor, holder_id, name, role, scope_type, scope_id, expiry, note, source)
        return {"pending": pending}
    if self_elevation:
        _audit(actor, "rbac.self_elevation", "role_assignment", None, name, {"role": role["name"], "scope": f"{scope_type}:{scope_id}", "added": sorted(set(role["permissions"]) - held_by(actor, env))})
    aid = rbac_schema.uid()
    with store._idb() as c:
        old = c.execute("select expires_at from role_assignments where principal_id=? and role_id=? and scope_type=? and scope_id=? and effect=?",
                        (holder_id, role_id, scope_type, scope_id, effect)).fetchone()
        if old:
            _check_expiry_change(actor, holder_id, effect, role["permissions"], old["expires_at"], expiry)
            c.execute("update role_assignments set expires_at=?, note=? where principal_id=? and role_id=? and scope_type=? and scope_id=? and effect=?",
                      (expiry, note.strip()[:200], holder_id, role_id, scope_type, scope_id, effect))
            aid = c.execute("select id from role_assignments where principal_id=? and role_id=? and scope_type=? and scope_id=? and effect=?",
                            (holder_id, role_id, scope_type, scope_id, effect)).fetchone()["id"]
        else:
            c.execute("insert into role_assignments (id,principal_kind,principal_id,role_id,scope_type,scope_id,effect,expires_at,created_by,created_at,source,note) "
                      "values (?,?,?,?,?,?,?,?,?,?,?,?)", (aid, kind, holder_id, role_id, scope_type, scope_id, effect, expiry, actor["username"], rbac_schema.now(), source,
                                                           (note.strip()[:200] + (f" (approved by {approved_by})" if approved_by else "")).strip()))
        _commit(c)
    _done()
    _audit(actor, "assignment.create", "role_assignment", aid, name, {"role": role["name"], "effect": effect, "scope": f"{scope_type}:{scope_id}", "expires_at": expiry,
                                                                    "risk": perms.risk_of(role["permissions"]), "self": self_elevation, "approved_by": approved_by})
    return assignment_view(aid)


def assignment_view(aid: str) -> dict[str, Any]:
    items = list_assignments(assignment_id=aid)
    if not items:
        raise NotFound("assignment not found")
    return items[0]


def list_assignments(*, principal_id: str | None = None, role_id: str | None = None, scope_type: str | None = None, scope_id: str | None = None,
                     assignment_id: str | None = None, include_expired: bool = True) -> list[dict[str, Any]]:
    """Role assignments, filtered. The explicit grants of entitlements (hidden roles, see `plan_entitlements`) are listed only when asked for by role or by id; the
    Assignments page, the account console and promotions between workspaces deal in roles people picked."""
    where, args = [], []
    for clause, value in (("a.principal_id=?", principal_id), ("a.role_id=?", role_id), ("a.scope_type=?", scope_type), ("a.scope_id=?", scope_id), ("a.id=?", assignment_id)):
        if value:
            where.append(clause)
            args.append(value)
    if not (role_id or assignment_id):
        where.append("r.kind<>?")
        args.append(perms.ENTITLEMENT_ROLE_KIND)
    sql = ("select a.*, r.name role_name, r.permissions, r.kind role_kind, p.username puser, p.display_name pdisplay, p.active pactive, g.name gname from role_assignments a "
           "join roles r on r.id=a.role_id left join principals p on p.id=a.principal_id left join groups g on g.id=a.principal_id"
           + (f" where {' and '.join(where)}" if where else "") + " order by a.created_at desc, a.id desc")
    with store._idb() as c:
        rows = c.execute(sql, args).fetchall()
    now = datetime.now(timezone.utc)
    owner = rbac.owner_id()
    out = []
    for r in rows:
        expired = bool(r["expires_at"]) and datetime.fromisoformat(r["expires_at"]) <= now
        if expired and not include_expired:
            continue
        values = json.loads(r["permissions"])
        out.append({"id": r["id"], "principal_id": r["principal_id"], "principal_kind": r["principal_kind"], "principal_name": r["gname"] or r["puser"] or r["principal_id"],
                    "principal_display": r["pdisplay"] or r["gname"] or r["puser"] or r["principal_id"], "principal_active": bool(r["pactive"]) if r["puser"] else True,
                    "role_id": r["role_id"], "role_name": r["role_name"], "role_kind": r["role_kind"], "risk": perms.risk_of(values), "scope_type": r["scope_type"],
                    "scope_id": r["scope_id"], "effect": r["effect"], "expires_at": r["expires_at"], "expired": expired, "created_by": r["created_by"], "created_at": r["created_at"],
                    "source": r["source"], "note": r["note"], "protected": r["principal_id"] == owner and r["role_name"] == perms.OWNER_ROLE})
    return out


def update_assignment(actor: dict[str, Any], aid: str, *, expires_at: str | None = None, days: int | None = None, clear_expiry: bool = False, note: str | None = None) -> dict[str, Any]:
    a = assignment_view(aid)
    require_manager(actor, a["scope_type"], a["scope_id"])
    if a["protected"]:
        raise Forbidden("The owner's Owner assignment cannot be changed.")
    expiry = None if clear_expiry else _parse_expiry(expires_at, days)
    note = store.clean_text(note, "note") if note is not None else None
    if not clear_expiry and expiry is None and note is None:
        raise Invalid("give a new expiry, clear it, or change the note")
    if clear_expiry or expiry is not None:
        _check_expiry_change(actor, a["principal_id"], a["effect"], store.get_role(a["role_id"])["permissions"], a["expires_at"], expiry)
    with store._idb() as c:
        if clear_expiry or expiry is not None:
            c.execute("update role_assignments set expires_at=? where id=?", (expiry, aid))
        if note is not None:
            c.execute("update role_assignments set note=? where id=?", (note.strip()[:200], aid))
        _commit(c)
    _done()
    _audit(actor, "assignment.update", "role_assignment", aid, a["principal_name"], {"role": a["role_name"], "from": a["expires_at"], "to": expiry})
    return assignment_view(aid)


def _guard_assignment_removal(actor: dict[str, Any], a: dict[str, Any]) -> None:
    """The refusals removing assignment `a` meets (standing at its scope, the owner's Owner row, identity provider rows, a permission the actor lacks, lifting one's own
    denial). One place, so a config import finds them before it writes anything."""
    require_manager(actor, a["scope_type"], a["scope_id"])
    if a["protected"]:
        raise Forbidden("The owner's Owner assignment cannot be removed. It keeps the workspace recoverable.")
    if a["source"] == "sso":
        raise Conflict("This role comes from the identity provider's claims. Change it there, or remove the role mapping.")
    role = store.get_role(a["role_id"])
    if a["effect"] == "allow":
        _require_may_grant(actor, set(role["permissions"]), "take away", a["scope_id"] if a["scope_type"] == "workspace" else None)
    elif _is_mine(actor, a["principal_id"]) and not _is_owner(actor):
        _refuse(actor, "lift a denial that applies to you", "You cannot lift a denial that applies to you. Another administrator has to.")


def delete_assignment(actor: dict[str, Any], aid: str) -> dict[str, Any]:
    a = assignment_view(aid)
    _guard_assignment_removal(actor, a)
    with store._idb() as c:
        c.execute("delete from role_assignments where id=?", (aid,))
        _commit(c)
    _done()
    _audit(actor, "assignment.delete", "role_assignment", aid, a["principal_name"], {"role": a["role_name"], "scope": f"{a['scope_type']}:{a['scope_id']}", "effect": a["effect"]})
    return a


def bulk_assign(actor: dict[str, Any], holder_ids: list[str], role_id: str, scope_type: str, scope_id: str | None, *, effect: str = "allow", expires_at: str | None = None,
                days: int | None = None, note: str = "") -> dict[str, Any]:
    """Assign one role to many people and groups. Each is its own assignment (and audit row); a failure on one does not stop the rest."""
    done, pending, failed = [], [], []
    for hid in dict.fromkeys(holder_ids):
        try:
            r = create_assignment(actor, hid, role_id, scope_type, scope_id, effect=effect, expires_at=expires_at, days=days, note=note)
            (pending if "pending" in r else done).append(r)
        except store.StoreError as e:
            failed.append({"principal_id": hid, "error": str(e)})
    return {"created": done, "pending": pending, "failed": failed}


def set_workspace_roles(slug: str, holder_id: str, role_ids: list[str], actor: dict[str, Any]) -> None:
    """Make `role_ids` the manual roles of a person, group or service principal in one workspace (what Settings > Environments > Access and the account console's
    workspace assignment edit). Roles they hold there that are not listed are removed."""
    _validate_scope("workspace", slug)
    have = {a["role_id"]: a for a in list_assignments(principal_id=holder_id, scope_type="workspace", scope_id=slug) if a["effect"] == "allow" and a["source"] in ("manual", "migrated")}
    for rid in role_ids:
        if rid not in have:
            create_assignment(actor, holder_id, rid, "workspace", slug)
    for rid, a in have.items():
        if rid not in role_ids:
            delete_assignment(actor, a["id"])


# -------------------------------------------------------------------------------------------------------------------------------------- entitlements
#
# An entitlement is a named bundle of permissions (`permissions.ENTITLEMENT_LIST`) carried by a hidden role of kind `entitlement`. Granting one assigns that role to the
# person, service principal or group at workspace scope (account scope when this process serves no named workspace), with source `entitlement`; taking it away deletes that
# assignment and nothing else. What a holder has is always the union of their roles and their entitlement roles, so a role never loses anything to an entitlement
# and an entitlement never takes away what a role gives. Nobody hands out more than they hold themselves (`_guard_assignment`).


def clean_entitlements(values: Any) -> list[str]:
    """Entitlement API names as a client sends them, checked: a list of known names, each once."""
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) for v in values):
        raise Invalid("entitlements must be a list of entitlement names")
    names = list(dict.fromkeys(v.strip() for v in values))
    valid = ", ".join(perms.ENTITLEMENTS)
    gone = [n for n in names if n in perms.UNSUPPORTED_ENTITLEMENTS]
    if gone:
        raise Invalid(f"{', '.join(gone)} is not an entitlement Lakehouse Studio has. Valid: {valid}.")
    unknown = [n for n in names if n not in perms.ENTITLEMENTS]
    if unknown:
        raise Invalid(f"Unknown entitlement: {', '.join(unknown)}. Valid: {valid}.")
    return names


def _entitlement_scope() -> tuple[str, str]:
    """Where explicit grants are made and removed: this workspace, or account scope (everywhere) when the process serves no named workspace."""
    slug = rbac.active_slug()
    return ("workspace", _validate_scope("workspace", slug)) if slug else ("account", perms.ACCOUNT_SCOPE_ID)


def _entitlement_role(name: str) -> dict[str, Any]:
    return {"name": perms.ENTITLEMENTS[name].role, "permissions": list(perms.ENTITLEMENTS[name].permissions)}


def _explicit_entitlements(holder_id: str) -> dict[str, list[dict[str, Any]]]:
    """The entitlement roles assigned to the holder itself where they apply here (account scope, or this workspace): entitlement name -> its assignments."""
    scope_slug = rbac.active_slug()
    out: dict[str, list[dict[str, Any]]] = {}
    with store._idb() as c:
        rows = c.execute("select a.id, a.role_id, a.scope_type, a.scope_id, r.name role_name from role_assignments a join roles r on r.id=a.role_id "
                         "where a.principal_id=? and a.effect='allow' and r.kind=?", (holder_id, perms.ENTITLEMENT_ROLE_KIND)).fetchall()
    for r in rows:
        if r["scope_type"] == "account" or (scope_slug and r["scope_id"] == scope_slug):
            out.setdefault(perms.ENTITLEMENT_OF_ROLE[r["role_name"]], []).append(
                {"id": r["id"], "role_id": r["role_id"], "scope_type": r["scope_type"], "scope_id": r["scope_id"], "effect": "allow", "source": perms.ENTITLEMENT_SOURCE,
                 "protected": False, "principal_id": holder_id})
    return out


def _inherited_text(entry: dict[str, Any]) -> str:
    """Where an entitlement the holder cannot lose by itself comes from, as the end of a sentence."""
    parts: list[str] = []
    for src in entry["sources"]:
        if src["kind"] == "owner":
            parts.append("being the workspace owner")
        elif src["kind"] == "group":
            parts.append("the group " + " > ".join(src["via"]))
        elif src["kind"] == "role":
            parts.append("the role " + ", ".join(dict.fromkeys(r["role"] + (" through " + " > ".join(r["via"]) if r["via"] else "") for r in src["roles"])))
    return " and ".join(parts) or "something else"


def guard_entitlement_grant(actor: dict[str, Any], wanted: list[str]) -> list[str]:
    """The refusals handing out `wanted` entitlements meets (who may change access here, nothing beyond what the actor holds), before the holder exists. Returns the names."""
    names = clean_entitlements(wanted)
    scope_type, scope_id = _entitlement_scope()
    for n in names:
        _guard_assignment(actor, "", _entitlement_role(n), scope_type, scope_id, "allow")
    return names


def plan_entitlements(actor: dict[str, Any], holder_id: str, wanted: list[str]) -> dict[str, Any]:
    """What making `wanted` the entitlements of a person, service principal or group would do, with every refusal raised before anything is written: names to grant, explicit
    grants to take away. An entitlement the holder already has (whatever gives it) is not granted again. One asked to go that no explicit grant of the holder carries (it
    comes through a role, a group or being the owner) is a 400 saying where it comes from: the role or group is what changes. One that an explicit grant carries is
    taken away even when a role gives it too: the holder then still has it. Refusals are audited as denials."""
    names = clean_entitlements(wanted)
    with store._idb() as c:
        kind, name = _holder(c, holder_id)
    scope_type, scope_id = _entitlement_scope()
    held = {e["name"]: e for e in rbac.entitlements_of(holder_id)}
    have = _explicit_entitlements(holder_id)
    drop = [n for n in dict.fromkeys([*held, *have]) if n not in names]
    stuck = [n for n in drop if n not in have]
    if stuck:
        raise Invalid("; ".join(f"{n} is held through {_inherited_text(held[n])}, so it cannot be removed here. Change that instead" for n in stuck) + ".")
    add = [n for n in names if n not in held and n not in have]
    remove = [a for n in drop for a in have[n]]
    try:
        for n in add:
            _guard_assignment(actor, holder_id, _entitlement_role(n), scope_type, scope_id, "allow")
        for a in remove:
            _guard_assignment_removal(actor, a)
    except Forbidden:
        _audit(actor, "permission.denied", "group" if kind == "group" else "principal", holder_id, name, {"action": "change entitlements", "add": add, "remove": drop}, outcome="denied")
        raise
    return {"holder_id": holder_id, "kind": kind, "name": name, "scope_type": scope_type, "scope_id": scope_id, "add": add, "remove": remove, "drop": drop}


def apply_entitlements(actor: dict[str, Any], plan: dict[str, Any]) -> bool:
    """Write a plan from `plan_entitlements`: one transaction, so a failure leaves nothing half done. True when anything changed; the caller records it in the audit row of
    the person or group (`entitlements` from and to)."""
    if not (plan["add"] or plan["remove"]):
        return False
    with store._idb() as c:
        for n in plan["add"]:
            rbac_schema.assign_row(c, plan["kind"], plan["holder_id"], rbac_schema.role_id(c, perms.ENTITLEMENTS[n].role), plan["scope_type"], plan["scope_id"],
                                   source=perms.ENTITLEMENT_SOURCE, by=actor["username"])
        for a in plan["remove"]:
            c.execute("delete from role_assignments where id=?", (a["id"],))
    _done()
    return True


def entitlement_names(holder_id: str) -> list[str]:
    """The names of the entitlements a holder has in the active workspace (for audit rows and responses)."""
    return [e["name"] for e in rbac.entitlements_of(holder_id)]


def entitlement_overview() -> list[dict[str, Any]]:
    """Every entitlement with its bundle, the visible roles that include it whole, and who holds an explicit grant of it here (names, for people who manage identity)."""
    slug = rbac.active_slug()
    explicit: dict[str, list[dict[str, Any]]] = {n: [] for n in perms.ENTITLEMENTS}
    with store._idb() as c:
        rows = c.execute("select a.principal_id, a.scope_type, a.scope_id, r.name role_name, p.username puser, g.name gname from role_assignments a join roles r on r.id=a.role_id "
                         "left join principals p on p.id=a.principal_id left join groups g on g.id=a.principal_id where a.effect='allow' and r.kind=? order by coalesce(g.name, p.username)",
                         (perms.ENTITLEMENT_ROLE_KIND,)).fetchall()
    for r in rows:
        if r["scope_type"] == "account" or (slug and r["scope_id"] == slug):
            explicit[perms.ENTITLEMENT_OF_ROLE[r["role_name"]]].append({"id": r["principal_id"], "name": r["gname"] or r["puser"] or r["principal_id"],
                                                                       "kind": "group" if r["gname"] else "principal"})
    roles = store.list_roles()
    return [{"name": e.name, "label": e.label, "description": e.description, "permissions": list(e.permissions), "risk": perms.risk_of(e.permissions),
             "roles": [r["name"] for r in roles if set(e.permissions) <= set(r["permissions"])], "explicit": explicit[e.name]} for e in perms.ENTITLEMENT_LIST]


# ------------------------------------------------------------------------------------------------------------------------------ approvals


def _request_approval(actor: dict[str, Any], holder_id: str, holder_name: str, role: dict[str, Any], scope_type: str, scope_id: str, expiry: str | None, note: str, source: str) -> dict[str, Any]:
    payload = {"holder_id": holder_id, "role_id": role["id"], "scope_type": scope_type, "scope_id": scope_id, "expires_at": expiry, "note": note, "source": source}
    summary = f"{actor['username']} asks to give {holder_name} the role {role['name']} at {'account scope' if scope_type == 'account' else 'workspace ' + scope_id}"
    with store._idb() as c:
        for row in c.execute("select id, payload from rbac_approvals where status='pending' and requested_by_id=?", (actor["id"],)).fetchall():
            if json.loads(row["payload"]) == payload:
                return approval_view(row["id"])  # asking twice (a double click, a retry) is still one request
        aid = rbac_schema.uid()
        c.execute("insert into rbac_approvals (id,created_at,requested_by,requested_by_id,summary,payload) values (?,?,?,?,?,?)",
                  (aid, rbac_schema.now(), actor["username"], actor["id"], summary, json.dumps(payload)))
    _audit(actor, "approval.request", "role_assignment", aid, holder_name, {"role": role["name"], "scope": f"{scope_type}:{scope_id}"})
    return approval_view(aid)


def _request_membership_approval(actor: dict[str, Any], group: dict[str, Any], add: list[str], remove: list[str]) -> dict[str, Any]:
    """The approval request for adding people to a group that holds an administrative role (see `change_group_members`). Asking twice is still one request."""
    payload = {"kind": "membership", "group_id": group["id"], "add": add, "remove": remove}
    found = store.directory_lookup(("user", "service_principal", "group"), ids=add, limit=20)
    names = ", ".join(sorted(r.get("username") or r["name"] for r in found)) or f"{len(add)} members"
    summary = f"{actor['username']} asks to add {names} to the group {group['name']}, which holds an administrative role"
    with store._idb() as c:
        for row in c.execute("select id, payload from rbac_approvals where status='pending' and requested_by_id=?", (actor["id"],)).fetchall():
            if json.loads(row["payload"]) == payload:
                return approval_view(row["id"])
        aid = rbac_schema.uid()
        c.execute("insert into rbac_approvals (id,created_at,requested_by,requested_by_id,summary,payload) values (?,?,?,?,?,?)",
                  (aid, rbac_schema.now(), actor["username"], actor["id"], summary, json.dumps(payload)))
    _audit(actor, "approval.request", "group", group["id"], group["name"], {"add": add, "remove": remove})
    return approval_view(aid)


def approval_view(aid: str) -> dict[str, Any]:
    with store._idb() as c:
        r = c.execute("select * from rbac_approvals where id=?", (aid,)).fetchone()
    if r is None:
        raise NotFound("approval request not found")
    return {**{k: r[k] for k in ("id", "created_at", "requested_by", "requested_by_id", "summary", "status", "decided_by", "decided_at", "reason")}, "payload": json.loads(r["payload"])}


def list_approvals(status: str | None = None) -> list[dict[str, Any]]:
    with store._idb() as c:
        rows = c.execute("select id from rbac_approvals" + (" where status=?" if status else "") + " order by created_at desc, id desc", (status,) if status else ()).fetchall()
    return [approval_view(r["id"]) for r in rows]


def decide_approval(actor: dict[str, Any], aid: str, approve: bool, reason: str = "") -> dict[str, Any]:
    reason = store.clean_text(reason, "reason")
    ap = approval_view(aid)
    if ap["status"] != "pending":
        raise Conflict(f"this request was already {ap['status']}")
    if ap["requested_by_id"] == actor["id"]:
        raise Forbidden("You cannot decide your own request. Another administrator has to.")
    if not (rbac.has_permission(actor["id"], "admin.manage") or rbac.has_permission(actor["id"], "identity.manage")):
        raise Forbidden("Only administrators can decide a request.")
    p = ap["payload"]
    if approve:
        handed = _group_perms(p["group_id"]) if p.get("kind") == "membership" else set(store.get_role(p["role_id"])["permissions"])
        _require_may_grant(actor, handed, "approve handing out")
        requester = store.get_principal(ap["requested_by_id"])  # the grant is made by the person who asked, within their own limits
        # applied before the request is marked decided: when the change is refused now (the requester lost their standing, a member is gone, an expiry cap came in) the request stays pending
        if p.get("kind") == "membership":
            change_group_members(requester, p["group_id"], add=p["add"], remove=p["remove"], approved_by=actor["username"])
        else:
            create_assignment(requester, p["holder_id"], p["role_id"], p["scope_type"], p["scope_id"], expires_at=p["expires_at"], note=p["note"], source=p["source"], approved_by=actor["username"])
    with store._idb() as c:
        c.execute("update rbac_approvals set status=?, decided_by=?, decided_at=?, reason=? where id=?",
                  ("approved" if approve else "rejected", actor["username"], rbac_schema.now(), reason.strip()[:300], aid))
    _audit(actor, "approval.approve" if approve else "approval.reject", "role_assignment", aid, ap["summary"], {"reason": reason})
    return approval_view(aid)


# ------------------------------------------------------------------------------------------------------------------------------- groups


def account_roles_of(pid: str) -> list[str]:
    """The ids of the roles set by hand at account scope on a person, service principal or group: what the default-roles forms edit. Roles that come through a group,
    from one workspace, from single sign-on or from config are not in it."""
    return [a["role_id"] for a in list_assignments(principal_id=pid, scope_type="account") if a["effect"] == "allow" and a["source"] in ("manual", "migrated")]


def guard_role_grant(actor: dict[str, Any], holder_id: str | None, role_ids: list[str] | None) -> None:
    """The rules of `create_assignment` for the user and group forms that set a holder's default roles (account scope, so they apply in every workspace): changing them
    needs identity.manage at account scope or the account admin role, nothing beyond your own permissions, the Owner role only from the owner, administrative roles
    through Assignments when approval is on, and self-elevation audited. `holder_id` None: a new person or group."""
    if role_ids is None:
        return
    have = {a["role_id"] for a in list_assignments(principal_id=holder_id, scope_type="account") if a["effect"] == "allow"} if holder_id else set()
    if set(role_ids) ^ have:
        _require_standing(actor, {("account", None)}, "set account-wide roles on a person or group")
    settings = get_settings()
    for rid in set(role_ids) ^ have:
        role = store.get_role(rid)
        _require_may_grant(actor, set(role["permissions"]), "hand out or take away")
        if rid in have:
            continue
        if role["name"] == perms.OWNER_ROLE and not _is_owner(actor):
            raise Forbidden("Only the owner can hand out the Owner role.")
        if _grants_admin(role["permissions"]) and (reason := _admin_route_refusal(actor)):
            raise Conflict(f"{role['name']} is administrative: giving it {reason}. Use Settings > Identity and access > Assignments.")
        if holder_id and _would_self_elevate(actor, holder_id, role["permissions"]):
            _audit(actor, "rbac.self_elevation", "role_assignment", None, actor["username"], {"role": role["name"], "scope": "account:*", "via": "user or group form"})


def guard_sso_mapping(actor: dict[str, Any], role_names: set[str], group_names: set[str]) -> None:
    """Roles and groups a single sign-on connection hands to people when they sign in (the default role, the role mapping and the group mapping). They are
    assignments made by whoever saves the connection, for people who do not exist yet, so the rules of `create_assignment` apply to the saver: nothing beyond
    their own permissions, the Owner role only from the owner, and an administrative role only where an assignment of it needs no second administrator and no expiry.
    `role_names` and `group_names` are the ones the change adds; what a connection already had is left alone."""
    roles = {r["name"]: r for r in store.list_roles()}
    for name in sorted(role_names):
        role = roles.get(name)
        if role is None:
            continue
        if role["name"] == perms.OWNER_ROLE and not _is_owner(actor):
            _refuse(actor, "map sign-in claims to the Owner role", "Only the owner can map a sign-in claim to the Owner role.")
        _require_may_grant(actor, set(role["permissions"]), "map a sign-in claim to a role with")
        if _grants_admin(role["permissions"]) and (reason := _admin_route_refusal(actor)):
            raise Conflict(f"{role['name']} is administrative: handing it out through single sign-on {reason}.")
    groups = {g["name"]: g["id"] for g in store.list_groups()}
    for name in sorted(group_names):
        if (gid := groups.get(name)) is None:
            continue
        held = _group_perms(gid)
        _require_may_grant(actor, held, "map a sign-in claim to a group with")
        if _grants_admin(held) and (reason := _admin_route_refusal(actor)):
            raise Conflict(f"The group {name} holds an administrative role: adding people to it through single sign-on {reason}.")


def _group_scopes(gid: str) -> set[tuple[str, str | None]]:
    """Where the group's members get roles (or denials): the scopes of every assignment of the group and of the groups it is nested in."""
    s = rbac.snapshot()
    return {(a.scope_type, a.scope_id if a.scope_type == "workspace" else None) for holder in (gid, *rbac.group_closure(s, gid)) for a in s.assignments.get(holder, ())}


def require_group_standing(actor: dict[str, Any], gid: str, what: str) -> None:
    """Changing who is in a group, who owns it or whether it exists changes what its members hold wherever the group holds roles (account scope: everywhere)."""
    _require_standing(actor, _group_scopes(gid), what)


def _admin_group_gate(actor: dict[str, Any], gid: str, added: set[str]) -> str | None:
    """What stops `actor` from adding people to group `gid` straight away: "expiry" or "approval", else None. Membership has no expiry and no approval of its own,
    so for a group that holds an administrative role (its own or through a group it is nested in) it follows the access settings an assignment of that role follows.
    The owner is exempt, as for assignments."""
    if not added or _is_owner(actor) or not _grants_admin(_group_perms(gid)):
        return None
    settings = get_settings()
    return "expiry" if settings["max_assignment_days"] else "approval" if settings["require_admin_approval"] else None


def _guard_membership(actor: dict[str, Any], gid: str, added: set[str], removed: set[str], how: str = "membership", via_approval: bool = False) -> None:
    """People or groups join or leave group `gid` (`how`: "membership", or "nesting" for groups). Beyond the standing over the scopes the group holds roles at (an owner's
    delegation covers membership: whoever may name an owner has that standing), adding hands out the group's roles: not beyond what the actor holds, adding
    yourself is audited, and an administrative group follows the access settings (`_admin_group_gate`: `via_approval` is for the one route that can ask for approval)."""
    if not (added or removed):
        return
    if how != "membership" or not is_group_owner(actor["id"], gid):
        require_group_standing(actor, gid, "change who is in a group that holds roles")
    if added:
        _require_may_grant(actor, _group_perms(gid), f"give through group {how}")
        gate = _admin_group_gate(actor, gid, added)
        if gate == "expiry":
            raise Conflict(f"This group holds an administrative role and group {how} never expires, which the access settings do not allow "
                           f"(administrative roles last at most {get_settings()['max_assignment_days']} days). Give the role itself through Assignments with an expiry.")
        if gate == "approval" and not via_approval:
            raise Conflict("This group holds an administrative role: adding to it waits for a second administrator's approval. Add the member from the group's Members tab "
                           "(POST /api/rbac/groups/{id}/members), which sends the request.")
        if actor["id"] in added and (_group_perms(gid) - held_by(actor)):
            _audit(actor, "rbac.self_elevation", "group", gid, actor["username"], {"via": f"group {how}"})


def guard_member_change(actor: dict[str, Any], gid: str, member_ids: list[str] | None) -> None:
    """The group forms set the full list of people: the rules of adding the new ones and removing the others one by one."""
    if member_ids is None:
        return
    people = store.get_group(gid)["members"]
    _guard_membership(actor, gid, set(member_ids) - {m["id"] for m in people}, {m["id"] for m in people if m["source"] != "sso"} - set(member_ids))


def guard_group_membership(actor: dict[str, Any], pid: str | None, group_ids: list[str] | None) -> None:
    """The user and service principal forms set the groups a person is in: the rules of joining or leaving each group. `pid` None: a new person."""
    if group_ids is None:
        return
    have = {g["id"]: g["source"] for g in store.get_principal(pid)["groups"]} if pid else {}
    want = set(group_ids)
    for gid in sorted(want - have.keys()):
        _guard_membership(actor, gid, {pid or ""}, set())
    for gid in sorted({g for g, source in have.items() if source != "sso"} - want):
        _guard_membership(actor, gid, set(), {pid or ""})


def _group_perms(gid: str) -> set[str]:
    out: set[str] = set()
    s = rbac.snapshot()
    for holder in (gid, *rbac.group_closure(s, gid)):
        for a in s.assignments.get(holder, ()):
            if a.effect == "allow":
                out |= s.roles[a.role_id].permissions
    return out


def is_group_owner(pid: str, gid: str) -> bool:
    with store._idb() as c:
        return c.execute("select 1 from group_owners where group_id=? and principal_id=?", (gid, pid)).fetchone() is not None


def can_manage_group_members(actor: dict[str, Any], gid: str) -> bool:
    """Identity managers, administrators, account admins (they administer identity everywhere, as the account console's group page already lets them) and the group's owners.
    What each may add is still bounded by `_guard_membership`."""
    return (rbac.has_permission(actor["id"], "identity.manage") or rbac.has_permission(actor["id"], "admin.manage") or rbac.has_account_permission(actor["id"], "account.admin")
            or is_group_owner(actor["id"], gid))


def set_group_owners(actor: dict[str, Any], gid: str, owner_ids: list[str]) -> dict[str, Any]:
    g = store.get_group(gid)
    if not (rbac.has_permission(actor["id"], "identity.manage") or rbac.has_permission(actor["id"], "admin.manage")):
        raise Forbidden("Only people who manage identity can change who owns a group.")
    require_group_standing(actor, gid, "change who owns a group that holds roles")
    with store._idb() as c:
        for oid in owner_ids:
            if not c.execute("select 1 from principals where id=? and kind='user'", (oid,)).fetchone():
                raise NotFound(f"user not found: {oid}")
        c.execute("delete from group_owners where group_id=?", (gid,))
        c.executemany("insert into group_owners (group_id, principal_id) values (?,?)", [(gid, o) for o in dict.fromkeys(owner_ids)])
    _done()
    _audit(actor, "group.owners", "group", gid, g["name"], {"owners": owner_ids})
    return store.get_group(gid)


def change_group_members(actor: dict[str, Any], gid: str, *, add: list[str] | None = None, remove: list[str] | None = None, approved_by: str | None = None) -> dict[str, Any]:
    """Add or remove members (people, service principals, groups) by a group owner or anyone who manages identity. Owners change membership only: they cannot hand
    a member permissions the group has and they lack, and members a sign-in claim manages cannot be removed by hand. Adding to a group that holds an administrative role
    follows the access settings like an assignment of that role does: with `require_admin_approval` the answer is `{"pending": approval}` and a second administrator
    decides (`approved_by` is set only by that decision), with `max_assignment_days` it is refused because membership never expires."""
    g = store.get_group(gid)
    if not can_manage_group_members(actor, gid):
        raise Forbidden("You are not an owner of this group.")
    have = {m["id"] for m in g["members"]} | {c["id"] for c in g["child_groups"]}
    manual = {m["id"] for m in g["members"] if m["source"] != "sso"} | {c["id"] for c in g["child_groups"] if c["source"] != "sso"}
    to_add = set(add or []) - have
    _guard_membership(actor, gid, to_add, set(remove or []) & manual, via_approval=True)
    if approved_by is None and _admin_group_gate(actor, gid, to_add) == "approval":
        return {"pending": _request_membership_approval(actor, g, sorted(to_add), sorted(set(remove or [])))}
    with store._idb() as c:
        for pid in add or []:
            kind, _ = _holder(c, pid)
            c.execute("insert or ignore into group_members (group_id, principal_id, member_kind, source, added_by, added_at) values (?,?,?,'manual',?,?)",
                      (gid, pid, "group" if kind == "group" else "principal", actor["username"], rbac_schema.now()))
        for pid in remove or []:
            if c.execute("select 1 from group_members where group_id=? and principal_id=? and source='sso'", (gid, pid)).fetchone() and not c.execute(
                    "select 1 from group_members where group_id=? and principal_id=? and source='manual'", (gid, pid)).fetchone():
                raise Conflict("This membership comes from the identity provider's claims. Change it there, or remove the group mapping.")
            c.execute("delete from group_members where group_id=? and principal_id=? and source='manual'", (gid, pid))
        for pid in add or []:
            if c.execute("select 1 from groups where id=?", (pid,)).fetchone() and (pid == gid or store._reaches(c, gid, pid)):
                raise Invalid("a group cannot be nested inside itself or inside one of its own members")
        _commit(c)
    _done()
    after = store.get_group(gid)
    _audit(actor, "group.members", "group", gid, g["name"], {"added": add or [], "removed": remove or [], "self": actor["id"] in (add or []), "approved_by": approved_by})
    return after


def set_group_nesting(actor: dict[str, Any], gid: str, child_ids: list[str]) -> dict[str, Any]:
    g = store.get_group(gid)
    if not (rbac.has_permission(actor["id"], "identity.manage") or rbac.has_permission(actor["id"], "admin.manage")):
        raise Forbidden("Only people who manage identity can nest groups.")
    current = {c["id"]: c["source"] for c in g["child_groups"]}
    _guard_membership(actor, gid, set(child_ids) - current.keys(), {c for c, source in current.items() if source != "sso"} - set(child_ids), "nesting")
    with store._idb() as c:
        store.set_group_children(c, gid, child_ids)
        _commit(c)
    _done()
    _audit(actor, "group.nesting", "group", gid, g["name"], {"children": child_ids})
    return store.get_group(gid)


def sync_claims(pid: str, role_ids: list[str], group_ids: list[str], managed_roles: set[str], managed_groups: set[str]) -> bool:
    """Apply what a provider's claims say, for the roles and groups the connection maps (the rest is left to administrators). Their rows carry `source='sso'`:
    shown as managed, removed when the claim disappears, never removed by hand. The last administrator is never demoted: that change is skipped. True when anything changed."""
    changed = False
    with store._idb() as c:
        have_roles = {r["role_id"] for r in c.execute("select role_id from role_assignments where principal_id=? and scope_type='account' and effect='allow' and source='sso'", (pid,))}
        have_groups = {r["group_id"] for r in c.execute("select group_id from group_members where principal_id=? and source='sso'", (pid,))}
        for rid in set(role_ids) - have_roles:
            rbac_schema.assign_row(c, "user", pid, rid, "account", perms.ACCOUNT_SCOPE_ID, source="sso", by="sso")
            changed = True
        for rid in (have_roles & managed_roles) - set(role_ids):
            c.execute("delete from role_assignments where principal_id=? and role_id=? and scope_type='account' and effect='allow' and source='sso'", (pid, rid))
            changed = True
        for gid in set(group_ids) - have_groups:
            c.execute("insert or ignore into group_members (group_id, principal_id, member_kind, source, added_by, added_at) values (?,?,'principal','sso','sso',?)", (gid, pid, rbac_schema.now()))
            changed = True
        for gid in (have_groups & managed_groups) - set(group_ids):
            c.execute("delete from group_members where group_id=? and principal_id=? and source='sso'", (gid, pid))
            changed = True
        try:
            _commit(c)
        except Invalid:
            c.rollback()
            return False
    if changed:
        _done()
    return changed


# ------------------------------------------------------------------------------------------------------------------------- access review


def _last_seen() -> dict[str, str]:
    """Latest sign-in or token use per principal id (ISO), from sessions and API tokens."""
    out: dict[str, str] = {}
    from app.auth import store as auth_store
    for pid, ts in auth_store.last_seen_by_principal().items():
        out[pid] = datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
    with store._idb() as c:
        for r in c.execute("select principal_id, max(last_used_at) last from tokens where last_used_at is not null group by principal_id"):
            if r["last"] and (r["principal_id"] not in out or r["last"] > out[r["principal_id"]]):
                out[r["principal_id"]] = r["last"]
    return out


STALE_DAYS = 90


def access_report(*, workspace: str | None = None, stale_days: int = STALE_DAYS) -> list[dict[str, Any]]:
    """One row per person or service principal and assignment (a person with no assignment gets one row): who holds what, how they got it, when it expires and
    when the person last used the workspace. Access-list entries on objects (jobs, secrets, Document Intelligence projects and the rest) add one row each, with
    `source` "object", the level as `role` and `kind:id` of the object as `scope_id`; entries given to a group reach every member. Flags: admin, stale (no use in
    `stale_days`), never_used, expires_soon (30 days), expired, inactive."""
    s = rbac.snapshot()
    last = _last_seen()
    now = datetime.now(timezone.utc)
    rows: list[dict[str, Any]] = []
    with store._idb() as c:
        all_assignments = c.execute("select a.*, r.name role_name, r.permissions from role_assignments a join roles r on r.id=a.role_id order by a.created_at, a.id").fetchall()
    by_holder: dict[str, list[sqlite3.Row]] = {}
    for a in all_assignments:
        by_holder.setdefault(a["principal_id"], []).append(a)
    by_object = _object_entries(workspace)
    for pid, p in sorted(s.principals.items(), key=lambda kv: kv[1]["username"]):
        if p["kind"] not in ("user", "service_principal"):
            continue
        chain = rbac.group_closure(s, pid)
        seen = last.get(pid)
        stale = seen is None or datetime.fromisoformat(seen) < now - timedelta(days=stale_days)
        entries = [(a, ()) for a in by_holder.get(pid, [])] + [(a, via) for g, via in chain.items() for a in by_holder.get(g, [])]
        if workspace:
            entries = [(a, via) for a, via in entries if a["scope_type"] == "account" or a["scope_id"] == workspace]
        if not entries:
            rows.append(_review_row(p, None, (), s, seen, stale, now))
        for a, via in entries:
            rows.append(_review_row(p, a, via, s, seen, stale, now))
        for holder, via in [(pid, ()), ("*", ()), *chain.items()]:
            for kind, obj, level in by_object.get(holder, ()):
                rows.append(_object_row(p, kind, obj, level, via, s, seen, stale))
    for r in rows:  # one person can hold the same assignment through several groups, and several people through one group: a row is told apart by all of these
        r["id"] = "|".join(str(r[k] or "") for k in ("principal_id", "assignment_id", "scope_id", "role")) + "|" + ">".join(r["via"])
    return rows


def _object_entries(workspace: str | None) -> dict[str, list[tuple[str, str, str]]]:
    """Access-list entries and Catalog > Permissions grants by the id of the person or group they name (`*` for `account users`). They belong to the active
    workspace, so another workspace's report has none."""
    active = rbac.active_slug()
    if workspace and active and workspace != active:
        return {}
    from app.auth import data_access
    from app.stores import catalog, ml
    out: dict[str, list[tuple[str, str, str]]] = {}
    for e in ml.all_acl():
        out.setdefault(e["principal_id"], []).append((e["kind"], e["object"], e["level"]))
    index = rbac._name_index(rbac.snapshot())
    for g in catalog.all_grants():
        who = str(g["principal"]).lower()
        holder = "*" if who == data_access.ALL_USERS else (index[who][1] if who in index else None)
        if holder:
            out.setdefault(holder, []).append((data_access.kind_of(g["fqn"]), g["fqn"], g["privilege"]))
    return out


def _object_row(p: dict[str, Any], kind: str, obj: str, level: str, via: tuple[str, ...], s: rbac.Snapshot, seen: str | None, stale: bool) -> dict[str, Any]:
    flags = (["inactive"] if not p["active"] else []) + (["never_used" if seen is None else "stale"] if p["active"] and stale else [])
    return {"principal_id": p["id"], "username": p["username"], "display_name": p["display_name"], "kind": p["kind"], "active": p["active"],
            "role": level, "effect": "allow", "scope_type": "object", "scope_id": f"{kind}:{obj}",
            "via": [s.group_names.get(g, g) for g in via], "source": "object", "expires_at": None, "granted_by": None,
            "granted_at": None, "risk": "none", "last_used": seen, "assignment_id": None, "flags": flags}


def _review_row(p: dict[str, Any], a: sqlite3.Row | None, via: tuple[str, ...], s: rbac.Snapshot, seen: str | None, stale: bool, now: datetime) -> dict[str, Any]:
    flags: list[str] = []
    values = json.loads(a["permissions"]) if a else []
    if not p["active"]:
        flags.append("inactive")
    if a and a["effect"] == "allow" and _grants_admin(values):
        flags.append("admin")
    if p["active"] and stale:
        flags.append("never_used" if seen is None else "stale")
    exp = a["expires_at"] if a else None
    if exp:
        left = datetime.fromisoformat(exp) - now
        flags.append("expired" if left.total_seconds() <= 0 else ("expires_soon" if left < timedelta(days=30) else "expires"))
    return {"principal_id": p["id"], "username": p["username"], "display_name": p["display_name"], "kind": p["kind"], "active": p["active"],
            "role": a["role_name"] if a else None, "effect": a["effect"] if a else None, "scope_type": a["scope_type"] if a else None, "scope_id": a["scope_id"] if a else None,
            "via": [s.group_names.get(g, g) for g in via], "source": a["source"] if a else None, "expires_at": exp, "granted_by": a["created_by"] if a else None,
            "granted_at": a["created_at"] if a else None, "risk": perms.risk_of(values) if a else "none", "last_used": seen, "assignment_id": a["id"] if a else None,
            "flags": [f for f in flags if f != "expires"]}


REPORT_COLUMNS = ("username", "kind", "active", "role", "effect", "scope_type", "scope_id", "via", "source", "expires_at", "granted_by", "granted_at", "risk", "last_used", "flags")


def _csv_cell(value: Any) -> Any:
    """A user, group or role name is typed by someone else: a cell that starts like a formula gets an apostrophe so a spreadsheet shows it instead of running it."""
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def report_csv(rows: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(REPORT_COLUMNS)
    for r in rows:
        w.writerow([_csv_cell(" > ".join(r[c]) if c == "via" else ";".join(r[c]) if c == "flags" else ("" if r[c] is None else r[c])) for c in REPORT_COLUMNS])
    return out.getvalue()


# ---------------------------------------------------------------------------------------------------------------------- config as code


def export_config() -> dict[str, Any]:
    """Custom roles and manual assignments by name, for review and version control (`lakehouse rbac roles export`). Protected roles are referenced, never exported."""
    with store._idb() as c:
        roles = [{"name": r["name"], "description": r["description"], "permissions": json.loads(r["permissions"])} for r in
                 c.execute("select * from roles where kind='custom' order by name")]
    rows = list_assignments()
    assignments = [{"principal": a["principal_name"], "principal_kind": a["principal_kind"], "role": a["role_name"], "scope": a["scope_type"] + (":" + a["scope_id"] if a["scope_type"] == "workspace" else ""),
                    "effect": a["effect"], "expires_at": a["expires_at"]} for a in rows if a["source"] in ("manual", "config") and not a["protected"] and not a["expired"]]
    return {"version": 1, "roles": roles, "assignments": assignments}


def import_config(actor: dict[str, Any], doc: dict[str, Any], *, dry_run: bool = True, prune: bool = False, promote: bool = False) -> dict[str, Any]:
    """Make the custom roles and assignments of `doc` exist. Never edits a protected role, never creates a permission the actor lacks (the same checks as the API),
    and with `promote` (copying from another workspace) never carries an administrative assignment across or targets a person or group that does not exist here.
    `dry_run` reports the plan without changing anything. `prune` removes manual assignments and custom roles that `doc` does not list. Every step is checked against
    the actor's standing first (the dry run too), so a refusal stops the import before anything is written and a plan never promises what the apply would reject."""
    plan = _import_pass(actor, doc, write=False, prune=prune, promote=promote)
    if dry_run:
        return {"dry_run": True, **plan}
    plan = _import_pass(actor, doc, write=True, prune=prune, promote=promote)
    _audit(actor, "rbac.import", "rbac", None, None, {k: len(v) for k, v in plan.items()})
    return {"dry_run": False, **plan}


def _import_pass(actor: dict[str, Any], doc: dict[str, Any], *, write: bool, prune: bool, promote: bool) -> dict[str, list[Any]]:
    """One walk over `doc`: with `write` False it only checks each step the way the API would (and plans roles it would create, so assignments of them are planned
    too); with `write` True it makes the changes."""
    if not isinstance(doc, dict) or doc.get("version") != 1:
        raise Invalid("the file must be an access configuration with version: 1")
    plan: dict[str, list[Any]] = {"roles_created": [], "roles_updated": [], "roles_unchanged": [], "assignments_created": [], "assignments_unchanged": [], "assignments_removed": [],
                                  "roles_removed": [], "skipped": []}
    roles_doc = doc.get("roles", [])
    if not isinstance(roles_doc, list) or not all(isinstance(s, dict) for s in roles_doc):
        raise Invalid("roles must be a list of role objects")
    existing = {r["name"]: r for r in store.list_roles()}
    # create_role refuses a name that differs from another role's only by case (409). Refuse here, in the dry run too and before anything is created, so a plan
    # never promises a role the apply would reject and an apply never stops half way through the roles.
    taken = {_fold(n) for n in existing}
    declared: set[str] = set()
    for spec in roles_doc:
        fresh = store.clean_name(spec.get("name"), "role name")
        cur = existing.get(fresh)
        if not _check_perms(spec.get("permissions", [])) and (cur is None or cur["kind"] == "custom"):
            raise Invalid("choose at least one permission for the role")  # create_role and update_role refuse the same
        if cur is not None or fresh in declared:
            continue
        if _fold(fresh) in taken:
            raise Conflict(f"role {fresh} already exists")
        declared.add(fresh)
        taken.add(_fold(fresh))
    for spec in roles_doc:
        name = store.clean_name(spec.get("name"), "role name")
        cur = existing.get(name)
        want = _check_perms(spec.get("permissions", []))
        if cur is not None and cur["kind"] != "custom":
            plan["skipped"].append({"role": name, "why": "protected role: cloned, never edited"})
        elif cur is None:
            plan["roles_created"].append(name)
            if write:
                existing[name] = create_role(actor, name, spec.get("description", ""), want)
            else:
                _require_may_grant(actor, set(want), "put into a role")
                existing[name] = {"id": "", "name": name, "description": spec.get("description", ""), "permissions": want, "kind": "custom"}
        elif cur["permissions"] != want or cur["description"] != spec.get("description", cur["description"]):
            plan["roles_updated"].append(name)
            if write:
                update_role(actor, cur["id"], None, spec.get("description"), want, note="imported")
            else:
                _guard_role_edit(actor, cur["id"], cur, want)
        else:
            plan["roles_unchanged"].append(name)
    by_user = {p["username"]: p for k in ("user", "service_principal") for p in store.list_principals(k)}
    by_group = {g["name"]: g for g in store.list_groups()}
    current = list_assignments()
    keep_ids: set[str] = set()
    for spec in doc.get("assignments", []):
        who = by_group.get(spec.get("principal", "")) if spec.get("principal_kind") == "group" else by_user.get(spec.get("principal", ""))
        role = existing.get(spec.get("role", ""))
        scope_type, _, scope_id = str(spec.get("scope", "account")).partition(":")
        label = f"{spec.get('principal')} {spec.get('role')} {spec.get('scope')}"
        if who is None or role is None:
            plan["skipped"].append({"assignment": label, "why": "unknown principal or role"})
            continue
        if promote and (_grants_admin(role["permissions"]) or scope_type == "account"):
            plan["skipped"].append({"assignment": label, "why": "promotion never carries administrative or account-wide assignments"})
            continue
        match = next((a for a in current if a["principal_id"] == who["id"] and a["role_id"] == role["id"] and a["scope_type"] == scope_type
                      and a["scope_id"] == (scope_id or perms.ACCOUNT_SCOPE_ID) and a["effect"] == spec.get("effect", "allow")), None)
        if match:
            keep_ids.add(match["id"])
            plan["assignments_unchanged"].append(label)
            continue
        plan["assignments_created"].append(label)
        effect = spec.get("effect", "allow")
        if write:
            r = create_assignment(actor, who["id"], role["id"], scope_type, scope_id or None, effect=effect, expires_at=spec.get("expires_at"), source="config")
            if "id" in r:
                keep_ids.add(r["id"])
        else:
            _guard_assignment(actor, who["id"], role, scope_type, scope_id or None, effect)
            _capped_expiry(actor, effect, role["permissions"], _parse_expiry(spec.get("expires_at"), None), get_settings()["max_assignment_days"])
    if prune and not promote:
        for a in current:
            if a["source"] in ("manual", "config") and not a["protected"] and a["id"] not in keep_ids:
                plan["assignments_removed"].append(f"{a['principal_name']} {a['role_name']} {a['scope_type']}:{a['scope_id']}")
                if write:
                    delete_assignment(actor, a["id"])
                else:
                    _guard_assignment_removal(actor, a)
        listed = {r.get("name") for r in doc.get("roles", [])}
        for name, r in existing.items():
            if r["kind"] == "custom" and name not in listed and not role_usage(r["id"], brief=True)["assignments"]:
                plan["roles_removed"].append(name)
                if write:
                    delete_role(actor, r["id"])
    return plan
