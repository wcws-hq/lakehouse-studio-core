# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 3, people and access: invitations, roles, groups, service principals, the table access mode, the user directory and the access request queue.

Checks read the cached RBAC snapshot and small stores directly: counts and booleans only, never an address of another person. Actions call the same public functions
the feature routers call (`app/auth/api_invites.py`, `app/routers/settings.py`, `app/routers/rbac.py`, `app/routers/data_access.py`) with the same guards."""
from __future__ import annotations

import re
from typing import Any

from app.access_requests import store as request_store
from app.account import policies as account_policies
from app.auth import data_access, data_access_admin, invites, mailer, rbac, rbac_admin, workspace_visibility
from app.auth import permissions as perms
from app.auth import store as auth_store
from app.helpdocs import anchor
from app.onboarding import store as onboarding_store
from app.onboarding.model import Action, ActionResult, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.stores import settings as settings_store

PHASE = "people"
IDENTITY = ("identity.manage", "admin.manage")
ADMIN = ("admin.manage",)  # what PUT /api/rbac/workspace-visibility needs
SETTINGS_USERS = "/settings/workspace/identity-and-access/users"
SETTINGS_GROUPS = "/settings/workspace/identity-and-access/groups"
SETTINGS_SPS = "/settings/workspace/identity-and-access/service-principals"
SETTINGS_ROLES = "/settings/workspace/identity-and-access/roles"
SETTINGS_DATA_ACCESS = "/settings/workspace/identity-and-access/data-access"
SETTINGS_WORKSPACE_ITEMS = "/settings/workspace/identity-and-access/workspace-items"

MAX_INVITE_EMAILS = 50
EXAMPLE_EMAIL = "invitee@onboarding-check.example"
EXAMPLE_GROUP = "Onboarding check group"
EXAMPLE_ROLE = "Onboarding check role"
EXAMPLE_SP = "onboarding-check-automation"


# ---------------------------------------------------------------------------------------------------------------------------------- helpers


def _guarded(call):
    """Run a store call and turn its refusal (a StoreError with a status) into the step error the router answers with."""
    try:
        return call()
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e


def _people() -> list[dict[str, Any]]:
    """Active people (kind user) except the owner and the install placeholder: the teammates."""
    s = rbac.snapshot()
    return [p for p in s.principals.values()
            if p["kind"] == "user" and p["active"] and p["id"] != s.owner_id and not settings_store.is_placeholder(p["username"])]


def _pending_invites() -> list[dict[str, Any]]:
    return auth_store.list_invites("pending")


def _text(params: dict[str, Any], key: str, limit: int, label: str, *, required: bool = False, default: str = "") -> str:
    value = params.get(key, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise StepError(422, f"{label} must be text")
    value = value.strip()
    if required and not value:
        raise StepError(422, f"{label} is required")
    if len(value) > limit:
        raise StepError(422, f"{label} must be at most {limit} characters")
    return value


def _list(value: Any, label: str, limit: int) -> list[str]:
    """An email-list field: a list of strings or one string split on commas, semicolons and whitespace. Order kept, duplicates (ignoring case) dropped."""
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[\s,;]+", value)
    if not isinstance(value, (list, tuple)) or any(not isinstance(v, str) for v in value):
        raise StepError(422, f"{label} must be a list of email addresses")
    out: dict[str, str] = {}
    for v in value:
        for part in re.split(r"[\s,;]+", v):
            if part.strip():
                out.setdefault(part.strip().lower(), part.strip())
    if len(out) > limit:
        raise StepError(422, f"{label} can hold at most {limit} addresses per call")
    return list(out.values())


def _me(ctx: Ctx, names: list[str]) -> list[str]:
    """The word `me` stands for the person who runs the action."""
    return [ctx.username if n.lower() == "me" else n for n in names]


def _role_by_name(name: str) -> dict[str, Any]:
    for r in settings_store.list_roles():
        if r["name"].lower() == name.lower():
            return r
    raise StepError(422, f"role must be the name of an existing role, and {name[:60]} is not one")


def _group_by_name(name: str) -> dict[str, Any] | None:
    return next((g for g in settings_store.list_groups() if g["name"].lower() == name.lower()), None)


# ---------------------------------------------------------------------------------------------------------------------------------- invite


def _check_invite():
    others = _people()
    pending = _pending_invites()
    n = len(others) + len(pending)
    note = "" if mailer.configured() else "No mail server is set up yet, so invitations are not emailed. Copy each invitation link from the users page instead."
    return check(item("people", "Someone besides the owner is invited or has joined", n > 0,
                      f"{plural(len(others), 'teammate')} joined, {plural(len(pending), 'invitation')} pending"), note=note)


def _invite_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    emails = _list(params.get("emails"), "emails", MAX_INVITE_EMAILS)
    if not emails:
        raise StepError(422, "emails must list at least one address")
    role = _role_by_name(_text(params, "role", 100, "role", default="Viewer") or "Viewer")
    try:
        grants = invites.check_grants([role["id"]], [], [])
        invites.vet(ctx.principal, *grants)
        expires_at = invites.expiry_for(None)
    except invites.InviteError as e:
        raise StepError(422, str(e)) from e
    except settings_store.StoreError as e:  # the caller may not hand this role out (403), or it needs a second administrator (409)
        raise StepError(e.status, str(e)) from e
    known = {p["username"].lower() for p in rbac.snapshot().principals.values() if p["kind"] == "user"}
    made: list[tuple[dict[str, Any], str]] = []
    invalid: list[str] = []
    skipped = 0
    for raw in emails:
        try:
            email = invites.clean_email(raw)
        except invites.InviteError as e:
            invalid.append(str(e))
            continue
        if email in known or auth_store.pending_invites_for(email):
            skipped += 1
            continue
        known.add(email)
        invite, token = invites.create(email, grants[0], grants[1], grants[2], "", ctx.principal, expires_at)
        ctx.audit("invite.create", "invite", invite["id"], email, {"roles": grants[0], "groups": grants[1], "workspaces": grants[2], "expires_at": expires_at})
        made.append((invite, token))
    sent = invites.deliver_all(made) if made else []
    emailed = sum(1 for ok, _ in sent if ok)
    parts: list[str] = []
    if made:
        parts.append(f"Invited {plural(len(made), 'person', 'people')} as {role['name']}.")
        parts.append(f"{plural(emailed, 'email')} sent." if emailed else "No email went out because no mail server is set up. Open the users page and use Resend on an invitation to copy its link.")
    if skipped:
        parts.append(f"{plural(skipped, 'address', 'addresses')} already had an account or a pending invitation.")
    if invalid:
        parts.append("Not valid: " + "; ".join(invalid[:5]) + ("." if len(invalid) <= 5 else f"; and {len(invalid) - 5} more."))
    ok = bool(made or skipped)
    return ActionResult(ok=ok, changed=bool(made), message=" ".join(parts) if parts else "Nothing to invite.",
                        data={"invited": len(made), "already": skipped, "invalid": len(invalid), "emailed": emailed})


def _invite_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    for raw in _list(params.get("emails"), "emails", MAX_INVITE_EMAILS):
        for old in auth_store.pending_invites_for(invites.clean_email(raw)):
            auth_store.revoke_invite(old["id"])
            ctx.audit("invite.revoke", "invite", old["id"], old["email"])


# ---------------------------------------------------------------------------------------------------------------------------------- roles


def _check_roles():
    s = rbac.snapshot()
    protected = [n for n in perms.PROTECTED_ROLES if n in s.role_by_name]
    given = sum(1 for p in _people() if any(r["name"] != perms.OWNER_ROLE for r in rbac.roles_of(p["id"])))
    pending_with_roles = sum(1 for i in _pending_invites() if i["role_ids"])
    return check(
        item("presets", "The built-in and preset roles exist", len(protected) == len(perms.PROTECTED_ROLES), f"{len(protected)} of {len(perms.PROTECTED_ROLES)} roles"),
        item("given", "Teammates hold a role, or invitations carry one", given + pending_with_roles > 0,
             f"{plural(given, 'teammate')} with a role, {plural(pending_with_roles, 'invitation')} with a role"))


# ---------------------------------------------------------------------------------------------------------------------------------- custom role


def _check_custom_role():
    n = sum(1 for r in settings_store.list_roles() if r["kind"] == "custom")
    return check(item("custom", "A custom role exists", n > 0, plural(n, "custom role")))


_CLONABLE = tuple((r.name, f"{r.name}: {r.description}") for r in (*perms.SYSTEM_ROLES, *perms.PRESET_ROLES) if r.name != perms.OWNER_ROLE)


def _clone_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*IDENTITY)
    source = _role_by_name(_text(params, "preset", 100, "preset", required=True))
    name = _text(params, "name", 100, "name", required=True)
    if any(r["name"].lower() == name.lower() for r in settings_store.list_roles()):
        return ActionResult(changed=False, message=f"Already done: a role named {name} exists.")
    made = _guarded(lambda: rbac_admin.clone_role(ctx.principal, source["id"], name))  # the role is audited by rbac_admin
    return ActionResult(message=f"Created the role {made['name']} from {source['name']}. Edit its permissions on the roles page.", data={"role_id": made["id"]})


def _clone_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    name = _text(params, "name", 100, "name", required=True)
    role = next((r for r in settings_store.list_roles() if r["name"].lower() == name.lower() and r["kind"] == "custom"), None)
    if role:
        _guarded(lambda: rbac_admin.delete_role(ctx.principal, role["id"]))


# ---------------------------------------------------------------------------------------------------------------------------------- groups


def _check_groups():
    groups = settings_store.list_groups()
    with_members = sum(1 for g in groups if g["members"] or g["child_groups"])
    return check(item("exists", "A group exists", bool(groups), plural(len(groups), "group")),
                 item("members", "A group has members", with_members > 0, plural(with_members, "group") + " with members"))


def _create_group_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*IDENTITY)
    name = _text(params, "name", 100, "name", required=True)
    description = _text(params, "description", 300, "description")
    if _group_by_name(name):
        return ActionResult(changed=False, message=f"Already done: a group named {name} exists.")
    group = _guarded(lambda: settings_store.create_group(name, description, [], []))
    ctx.audit("group.create", "group", group["id"], group["name"], {"members": 0, "roles": []})
    return ActionResult(message=f"Created the group {group['name']}. Add people to it next.", data={"group_id": group["id"]})


def _delete_group(ctx: Ctx, name: str) -> None:
    group = _group_by_name(name)
    if group:
        _guarded(lambda: rbac_admin.require_group_standing(ctx.principal, group["id"], "delete a group that holds roles"))
        _guarded(lambda: settings_store.delete_group(group["id"]))
        ctx.audit("group.delete", "group", group["id"], group["name"])


def _create_group_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    _delete_group(ctx, _text(params, "name", 100, "name", required=True))


def _add_members_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*IDENTITY)
    name = _text(params, "group", 100, "group", required=True)
    wanted = _me(ctx, _list(params.get("members"), "members", 100))
    if not wanted:
        raise StepError(422, "members must list at least one person")
    create_missing = params.get("create_missing", False)
    if not isinstance(create_missing, bool):
        raise StepError(422, "create_missing must be true or false")
    by_name = {p["username"].lower(): p for p in rbac.snapshot().principals.values() if p["kind"] in ("user", "service_principal")}
    unknown = [w for w in wanted if w.lower() not in by_name]
    people = [by_name[w.lower()] for w in wanted if w.lower() in by_name]
    if not people:
        return ActionResult(ok=False, changed=False, message="None of those people have an account yet. People who are only invited can be added after they join.")
    group = _group_by_name(name)
    created = False
    if group is None:
        if not create_missing:
            raise StepError(422, f"group must be an existing group, and {name[:60]} is not one")
        group = _guarded(lambda: settings_store.create_group(name, "", [], []))
        ctx.audit("group.create", "group", group["id"], group["name"], {"members": 0, "roles": []})
        created = True
    have = {m["id"] for m in group["members"]}
    add = [p["id"] for p in people if p["id"] not in have]
    if add:
        _guarded(lambda: rbac_admin.change_group_members(ctx.principal, group["id"], add=add))  # audited by rbac_admin
    msg = [f"Added {plural(len(add), 'person', 'people')} to {group['name']}." if add else f"Already done: everyone is in {group['name']}."]
    if unknown:
        msg.append(f"{plural(len(unknown), 'address', 'addresses')} had no account and were skipped.")
    return ActionResult(changed=bool(add or created), message=" ".join(msg), data={"added": len(add), "group_id": group["id"]})


def _add_members_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    name = _text(params, "group", 100, "group", required=True)
    group = _group_by_name(name)
    if group is None:
        return
    by_name = {p["username"].lower(): p["id"] for p in rbac.snapshot().principals.values()}
    gone = [by_name[w.lower()] for w in _me(ctx, _list(params.get("members"), "members", 100)) if w.lower() in by_name]
    members = {m["id"] for m in group["members"]}
    remove = [g for g in gone if g in members]
    if remove:
        _guarded(lambda: rbac_admin.change_group_members(ctx.principal, group["id"], remove=remove))
    if name == EXAMPLE_GROUP and params.get("create_missing"):
        _delete_group(ctx, name)


# ---------------------------------------------------------------------------------------------------------------------------------- service principals


def _check_service_principals():
    n = sum(1 for p in rbac.snapshot().principals.values() if p["kind"] == "service_principal" and p["active"])
    return check(item("exists", "A service principal exists for automation", n > 0, plural(n, "service principal")))


def _create_sp_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*IDENTITY)
    name = _text(params, "name", 100, "name", required=True)
    role_name = _text(params, "role", 100, "role")
    role_ids = [_role_by_name(role_name)["id"]] if role_name else []
    if settings_store.username_in_use(name):
        return ActionResult(changed=False, message=f"Already done: {name} already exists.")

    def make() -> dict[str, Any]:
        rbac_admin.guard_role_grant(ctx.principal, None, role_ids)
        return settings_store.create_principal("service_principal", name, "", role_ids, [])

    made = _guarded(make)
    ctx.audit("service_principal.create", "service_principal", made["id"], made["username"], {"roles": [r["name"] for r in made["roles"]], "groups": []})
    return ActionResult(message=f"Created the service principal {made['username']}. Create its API token on the service principals page.", data={"principal_id": made["id"]})


def _create_sp_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    name = _text(params, "name", 100, "name", required=True)
    sp = next((p for p in rbac.snapshot().principals.values() if p["kind"] == "service_principal" and p["username"].lower() == name.lower()), None)
    if sp:
        def remove() -> None:
            rbac_admin.guard_removal(ctx.principal, sp["id"], "delete")
            settings_store.delete_principal(sp["id"], "service_principal")
        _guarded(remove)
        auth_store.purge_principal(sp["id"])
        ctx.audit("service_principal.delete", "service_principal", sp["id"], sp["username"])


# ---------------------------------------------------------------------------------------------------------------------------------- table access mode


def _sensitivity() -> str | None:
    profile = onboarding_store.get_profile() or {}
    return profile.get("sensitivity")


def _check_table_access():
    mode = data_access.mode()
    if mode == "grants":
        return check(item("mode", "Tables need a grant", True, "Grants mode"))
    relaxed = _sensitivity() in ("public", "internal")
    return check(item("mode", "Table access matches how sensitive your data is", relaxed,
                      "Open mode: every member who can browse the catalog reads tables nobody restricted" + ("" if relaxed else ". Grants mode is safer for this data")))


def _check_visibility():
    if workspace_visibility.mode() == "private":
        return check(item("visibility", "Notebooks, queries and dashboards are private", True, "Private: seen by their maker, admins and whoever they are shared with"))
    return check(item("visibility", "Notebooks, queries and dashboards are private", False,
                      "Open: everyone with catalog access sees every notebook, saved query and dashboard. Private keeps them to their makers until shared"))


def _visibility_param(params: dict[str, Any]) -> str:
    mode = params.get("mode")
    if mode not in workspace_visibility.MODES:
        raise StepError(422, "mode must be private or open")
    return mode


def _set_visibility(ctx: Ctx, mode: str) -> None:
    _guarded(lambda: workspace_visibility.apply(ctx.principal, mode))  # audited by workspace_visibility, same call as PUT /api/rbac/workspace-visibility


def _visibility_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*ADMIN)
    mode = _visibility_param(params)
    if workspace_visibility.mode() == mode:
        return ActionResult(changed=False, message=f"Already done: workspace items are {mode}.")
    _set_visibility(ctx, mode)
    return ActionResult(message=f"Workspace items are now {mode}.", data={"mode": mode})


def _visibility_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    mode = _visibility_param(params)
    if workspace_visibility.mode() == mode:
        _set_visibility(ctx, "open" if mode == "private" else "private")


def _inventory() -> data_access_admin.Inventory:
    from app.routers import data_access as router  # the router's own inventory: the default engine and Unity Catalog when attached
    return router._inventory()


def _set_mode(ctx: Ctx, mode: str, *, migrate: bool) -> dict[str, Any]:
    return _guarded(lambda: data_access_admin.apply(ctx.principal, mode, _inventory(), migrate=migrate))  # audited by data_access_admin


def _mode_param(params: dict[str, Any]) -> str:
    mode = params.get("mode")
    if mode not in data_access.MODES:
        raise StepError(422, "mode must be open or grants")
    return mode


def _mode_run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*IDENTITY)
    mode = _mode_param(params)
    if data_access.mode() == mode:
        return ActionResult(changed=False, message=f"Already done: table access is {mode}.")
    result = _set_mode(ctx, mode, migrate=True)
    extra = f" {plural(result.get('grants_created', 0), 'grant')} to account users keep today's access." if mode == "grants" else ""
    return ActionResult(message=f"Table access is now {mode}.{extra}", data={"mode": mode, "grants_created": result.get("grants_created", 0)})


def _mode_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    mode = _mode_param(params)
    if data_access.mode() == mode:
        _set_mode(ctx, "open" if mode == "grants" else "grants", migrate=False)


def _mode_preview(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*IDENTITY, "catalog.admin")
    mode = _mode_param(params)
    result = _guarded(lambda: data_access_admin.preview(mode, _inventory()))
    return ActionResult(message=result["summary"], data={k: result[k] for k in ("current", "target", "changes", "becomes_restricted", "becomes_open")})


# ---------------------------------------------------------------------------------------------------------------------------------- directory and access requests


def _check_directory():
    s = rbac.snapshot()
    users = [p for p in s.principals.values() if p["kind"] == "user" and p["active"] and not settings_store.is_placeholder(p["username"])]
    unnamed = sum(1 for p in users if not (p["display_name"] or "").strip())
    return check(item("named", "Every active person has a display name", unnamed == 0,
                      f"{plural(len(users), 'active person', 'active people')}, {plural(unnamed, 'without a name', 'without a name')}"))


def _check_access_requests():
    counts = request_store.counts()
    enabled = bool(account_policies.access_requests()["enabled"])
    waiting = counts["pending"]
    return check(item("queue", "No access request is waiting", waiting == 0, f"{waiting} waiting" + ("" if enabled else ", the request form is off")))


# ---------------------------------------------------------------------------------------------------------------------------------- steps


def _team_applies(profile: dict[str, Any]) -> bool:
    return profile.get("team_size") != "1"


STEPS: tuple[Step, ...] = (
    Step(
        id="people.invite", phase=PHASE, title="Invite your team",
        why="Everyone needs their own account so that every action is traced to a person and every role is given on purpose.",
        how=("Open the users page and choose Invite users.", "Paste the email addresses, up to 50 at a time.", "Pick the role they start with. Viewer is the safest default.",
             "Send. With a mail server set up the links are emailed, otherwise copy them from the invitations tab."),
        check=_check_invite, where=Where(SETTINGS_USERS, "nav:/settings"),
        actions=(
            Action("invite", "Invite people", kind="form", run=_invite_run, permissions=("admin.manage",),
                   description="Sends an invitation to each address with one starting role. Addresses that already have an account or a pending invitation are skipped.",
                   fields=(Field("emails", "Email addresses", "email-list", required=True, help="Up to 50. Separate with commas, spaces or new lines."),
                           Field("role", "Starting role", "text", default="Viewer", help="The name of an existing role, for example Viewer, Analyst or Editor. You can only hand out roles you hold yourself.")),
                   confirm="This sends invitations that let these people create an account.", example={"emails": [EXAMPLE_EMAIL], "role": "Viewer"}, undo=_invite_undo, external=True),
            Action("open_users", "Open users and invitations", kind="link", href=SETTINGS_USERS, description="The users page lists people and their invitations."),
        ),
        permissions=("admin.manage",), applies=_team_applies,
        docs=(Doc("sign-in-and-accounts", "Inviting people", anchor("Inviting people")),), minutes=3,
    ),
    Step(
        id="people.roles", phase=PHASE, title="Review roles",
        why="A role is a bundle of permissions. Giving each person the smallest role that lets them work keeps mistakes and misuse small.",
        how=("Open the roles page and read Owner, Admin, Editor, Analyst, Viewer, Data Engineer, ML Engineer, Auditor and Security Admin.",
             "Give each teammate the role that matches their job, from the users page or an invitation.",
             "Keep Owner and Admin for the few people who run the workspace."),
        check=_check_roles, where=Where(SETTINGS_ROLES, "nav:/settings"),
        actions=(Action("open_roles", "Open roles", kind="link", href=SETTINGS_ROLES, description="See what each role allows and who holds it."),),
        permissions=IDENTITY, depends_on=("people.invite",), applies=_team_applies,
        docs=(Doc("security-guide", "Roles and presets", anchor("Roles and presets")),), minutes=4,
    ),
    Step(
        id="people.custom_role", phase=PHASE, title="Make a custom role",
        why="When no ready-made role fits, copy the closest one and change it. Presets stay untouched so you can always go back.",
        how=("Pick the preset closest to the job.", "Give the copy a clear name.", "Open the roles page and remove permissions the job does not need."),
        check=_check_custom_role, where=Where(SETTINGS_ROLES, "nav:/settings"),
        actions=(
            Action("clone_role", "Copy a preset into a custom role", kind="form", run=_clone_run, permissions=IDENTITY,
                   description="Creates an editable role with the same permissions as the preset. You can only copy a role whose permissions you hold yourself.",
                   fields=(Field("preset", "Preset to copy", "select", options=_CLONABLE, required=True, default="Analyst"),
                           Field("name", "Name of the new role", "text", required=True, help="For example Finance Analyst.")),
                   example={"preset": "Analyst", "name": EXAMPLE_ROLE}, undo=_clone_undo),
            Action("open_roles", "Open roles", kind="link", href=SETTINGS_ROLES, description="Edit the new role's permissions."),
        ),
        permissions=IDENTITY, optional=True,
        docs=(Doc("security-guide", "Roles and presets", anchor("Roles and presets")), Doc("security-guide", "Roles as code", anchor("Roles as code"))), minutes=3,
    ),
    Step(
        id="people.groups", phase=PHASE, title="Create groups",
        why="Groups let you give a role to a team once instead of to each person, and removing someone from the group removes their access.",
        how=("Create a group for each team, for example Finance or Data Platform.", "Add the people who belong to it.", "Give the group a role on the roles or assignments page."),
        check=_check_groups, where=Where(SETTINGS_GROUPS, "nav:/settings"),
        actions=(
            Action("create_group", "Create a group", kind="form", run=_create_group_run, permissions=IDENTITY, description="Creates an empty group with no roles.",
                   fields=(Field("name", "Group name", "text", required=True), Field("description", "What the group is for", "text")),
                   example={"name": EXAMPLE_GROUP, "description": "Created by the setup check"}, undo=_create_group_undo),
            Action("add_members", "Add people to a group", kind="form", run=_add_members_run, permissions=IDENTITY,
                   description="Adds people who already have an account. You cannot add someone to a group that holds permissions you lack yourself.",
                   fields=(Field("group", "Group name", "text", required=True), Field("members", "People (email addresses)", "email-list", required=True, help="Use me to add yourself."),
                           Field("create_missing", "Create the group when it does not exist", "toggle", default=False)),
                   example={"group": EXAMPLE_GROUP, "members": ["me"], "create_missing": True}, undo=_add_members_undo),
            Action("open_groups", "Open groups", kind="link", href=SETTINGS_GROUPS, description="Manage owners, nesting and roles of groups."),
        ),
        permissions=IDENTITY, depends_on=("people.invite",), applies=_team_applies,
        docs=(Doc("security-guide", "Groups", anchor("Groups")),), minutes=3,
    ),
    Step(
        id="people.service_principal", phase=PHASE, title="Create a service principal",
        why="Jobs, scripts and integrations should run as their own identity, not as a person who may leave the company.",
        how=("Give the service principal a name that says what it runs.", "Give it only the role the automation needs.", "Open its page and create an API token for it."),
        check=_check_service_principals, where=Where(SETTINGS_SPS, "nav:/settings"),
        actions=(
            Action("create_service_principal", "Create a service principal", kind="form", run=_create_sp_run, permissions=IDENTITY,
                   description="Creates a non-human identity. Leave the role empty to give it none yet.",
                   fields=(Field("name", "Name", "text", required=True, help="For example nightly-etl."),
                           Field("role", "Role (optional)", "text", help="The name of an existing role. You can only hand out roles you hold yourself.")),
                   example={"name": EXAMPLE_SP}, undo=_create_sp_undo),
            Action("open_service_principals", "Open service principals", kind="link", href=SETTINGS_SPS, description="Create tokens and see what each one can do."),
        ),
        permissions=IDENTITY, optional=True,
        docs=(Doc("security-guide", "The directory of users and groups", anchor("The directory of users and groups")),), minutes=2,
    ),
    Step(
        id="people.table_access", phase=PHASE, title="Decide how table access works",
        why="Open mode lets every member who can browse the catalog read any table nobody restricted. Grants mode needs a grant, ownership or a data steward role for each table.",
        how=("Run the preview to see how many tables would become restricted.", "Choose grants mode for personal, financial or health data.",
             "Switching to grants first creates grants for account users that keep today's access, so nobody loses a table they use now.",
             "Narrow those grants later in Catalog, Permissions."),
        check=_check_table_access, where=Where(SETTINGS_DATA_ACCESS, "nav:/settings"),
        actions=(
            Action("preview_mode", "Preview grants mode", kind="test", run=_mode_preview, permissions=(*IDENTITY, "catalog.admin"), writes=False,
                   description="Shows what switching would change. Nothing is changed.", fields=(Field("mode", "Mode to preview", "select", options=(("grants", "Grants"), ("open", "Open")), default="grants"),)),
            Action("set_mode", "Set table access", kind="form", run=_mode_run, permissions=IDENTITY,
                   description="Switches the workspace between open and grants. Moving to grants first grants SELECT and MODIFY to account users on objects nobody restricted, so current access is kept.",
                   fields=(Field("mode", "Table access mode", "select", options=(("grants", "Grants: a table needs a grant"), ("open", "Open: members read untouched tables")), required=True, default="grants"),),
                   confirm="This changes who can read tables across the whole workspace.", example={"mode": "open"}, undo=_mode_undo),
            Action("open_data_access", "Open data access", kind="link", href=SETTINGS_DATA_ACCESS, description="The full page with preview and migration."),
        ),
        permissions=IDENTITY,
        docs=(Doc("governance", "Table access mode: open or grants", anchor("Table access mode: open or grants")), Doc("security-guide", "Table access", anchor("Table access"))), minutes=3,
    ),
    Step(
        id="people.workspace_items_visibility", phase=PHASE, title="Decide who sees notebooks, queries and dashboards",
        why="In private mode a folder, notebook, saved query or dashboard is seen only by the person who made it, workspace admins and whoever it is shared with. Open mode lets everyone with catalog access see all of them.",
        how=("Keep Private unless your whole team works in the open.", "Tell people to file shared work in the Shared folder or use Share on the item.",
             "Check the counts on the Workspace items page: items with no recorded creator are for admins only until someone shares or moves them."),
        check=_check_visibility, where=Where(SETTINGS_WORKSPACE_ITEMS, "nav:/settings"),
        actions=(
            Action("set_visibility", "Set who sees workspace items", kind="form", run=_visibility_run, permissions=ADMIN,
                   description="Switches the workspace between private and open. Nothing is deleted or shared by the switch.",
                   fields=(Field("mode", "Visibility", "select", options=(("private", "Private: maker, admins and people it is shared with"), ("open", "Open: everyone with catalog access")), required=True, default="private"),),
                   confirm="This changes who can see every notebook, saved query, dashboard and folder in the workspace.", example={"mode": "open"}, undo=_visibility_undo),
            Action("open_workspace_items", "Open workspace items", kind="link", href=SETTINGS_WORKSPACE_ITEMS, description="The full page with a preview of what changes."),
        ),
        permissions=ADMIN,
        docs=(Doc("governance", "Workspace items visibility: private or open", anchor("Workspace items visibility: private or open")), Doc("security-guide", "Workspace items", anchor("Workspace items"))), minutes=3,
    ),
    Step(
        id="people.directory", phase=PHASE, title="Check the user directory",
        why="The directory is where people find each other to share work. A name next to each account makes sharing and audit trails readable.",
        how=("Open the users page.", "Give every account a display name.", "Deactivate accounts of people who left."),
        check=_check_directory, where=Where(SETTINGS_USERS, "nav:/settings"),
        actions=(Action("open_users", "Open users", kind="link", href=SETTINGS_USERS, description="Edit display names and deactivate accounts."),),
        permissions=("identity.read", *IDENTITY), optional=True,
        docs=(Doc("security-guide", "The directory of users and groups", anchor("The directory of users and groups")),), minutes=2,
    ),
    Step(
        id="people.access_requests", phase=PHASE, title="Handle access requests",
        why="People who find your sign-in page can ask for access. Requests are decided in the account console, so nobody waits without an answer.",
        how=("Open the access requests page in the account console.", "Approve to send an invitation with the default role, or decline.", "Turn the request form on or off in the account settings."),
        check=_check_access_requests, where=Where("/account/access-requests", "nav:/account"),
        actions=(Action("open_access_requests", "Open access requests", kind="link", href="/account/access-requests", description="Account level queue. It needs the access_requests.manage permission."),),
        permissions=("access_requests.manage",), optional=True,
        docs=(Doc("access-requests", "Approve and decline", anchor("Approve and decline")), Doc("account-console", "Access requests", anchor("Access requests"))), minutes=2,
    ),
)
