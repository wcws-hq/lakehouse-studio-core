# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse rbac roles|assign|unassign|assignments|explain|reviews|approvals`: roles and access from a terminal or a CI job."""
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from lakehouse_sdk import LakehouseError

from . import output
from .common import EXIT_ERROR, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Roles, assignments, access explanations, access reviews, approvals and roles as code.", no_args_is_help=True)
roles_app = typer.Typer(help="List, show, create, change, delete, clone, export and import roles.", no_args_is_help=True)
approvals_app = typer.Typer(help="Pending grants of administrative roles that wait for a second administrator.", no_args_is_help=True)
app.add_typer(roles_app, name="roles")
app.add_typer(approvals_app, name="approvals")

ScopeOpt = Annotated[str, typer.Option("--scope", help="account (all workspaces) or workspace.")]
WorkspaceOpt = Annotated[str | None, typer.Option("--workspace", "-w", help="Workspace slug. Default: the selected environment.")]


def _perms(values: list[str] | None) -> list[str]:
    """Permission keys from comma separated and repeated options, without blanks or duplicates."""
    return list(dict.fromkeys(p.strip() for v in values or [] for p in v.split(",") if p.strip()))


def _scope_text(a: dict[str, Any]) -> str:
    return "account" if a["scope_type"] == "account" else f"workspace:{a['scope_id']}"


def _assignment_row(a: dict[str, Any]) -> dict[str, Any]:
    return {**a, "scope": _scope_text(a), "expires": a.get("expires_at") or "never", "principal": a.get("principal_name")}


def _plan_rows(plan: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for key, value in plan.items():
        if key == "dry_run":
            continue
        rows.append({"change": key, "count": len(value) if isinstance(value, list) else value, "items": ", ".join(map(str, value)) if isinstance(value, list) else ""})
    return rows


# ------------------------------------------------------------------------------------------------ roles


@roles_app.command("list")
def roles_list(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """List roles with their kind, risk and how many assignments use them."""
    with open_client(ctx, url, env, profile) as lh:
        roles = lh.rbac.roles()
    rows = [{**r, "permission_count": len(r["permissions"]), "assignments": (r.get("usage") or {}).get("assignments", 0)} for r in roles]
    output.print_records(rows, ["name", "kind", "risk", "permission_count", "assignments", "description"], as_json=wants_json(ctx, as_json))


@roles_app.command("show")
def roles_show(ctx: typer.Context, role: Annotated[str, typer.Argument(help="Role name or id.")], url: UrlOpt = None, env: EnvOpt = None,
               profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Show one role and its permissions."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.rbac.role(role)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.print_fields([("name", r["name"]), ("id", r["id"]), ("kind", r["kind"]), ("risk", r.get("risk")), ("version", r.get("version")),
                         ("description", r.get("description") or None), ("usage", r.get("usage")), ("permissions", ", ".join(r["permissions"]) or None)])


@roles_app.command("create")
def roles_create(
    ctx: typer.Context, name: Annotated[str, typer.Argument(help="New role name.")],
    permissions: Annotated[list[str] | None, typer.Option("--permission", "-p", help="Permission key, comma separated or repeated.")] = None,
    description: Annotated[str, typer.Option("--description", "-d")] = "",
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Create a custom role."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.rbac.role_create(name, _perms(permissions), description)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.info(f"Role '{r['name']}' created with {len(r['permissions'])} permissions.")


@roles_app.command("update")
def roles_update(
    ctx: typer.Context, role: Annotated[str, typer.Argument(help="Custom role name or id.")],
    name: Annotated[str | None, typer.Option("--name")] = None,
    description: Annotated[str | None, typer.Option("--description", "-d")] = None,
    permissions: Annotated[list[str] | None, typer.Option("--permission", "-p", help="The new full permission list, comma separated or repeated.")] = None,
    note: Annotated[str | None, typer.Option("--note", help="Why, kept in the role's version history.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Change a custom role. Protected roles cannot be changed: clone them first."""
    if name is None and description is None and permissions is None:
        raise typer.BadParameter("nothing to change: give --name, --description or --permission.")
    with open_client(ctx, url, env, profile) as lh:
        r = lh.rbac.role_update(role, name=name, description=description, permissions=_perms(permissions) if permissions is not None else None, note=note)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.info(f"Role '{r['name']}' updated (version {r.get('version')}).")


@roles_app.command("delete")
def roles_delete(
    ctx: typer.Context, role: Annotated[str, typer.Argument(help="Custom role name or id.")],
    reassign_to: Annotated[str | None, typer.Option("--reassign-to", help="Move the role's assignments to this role. Needed when the role is in use.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Delete a custom role."""
    with open_client(ctx, url, env, profile) as lh:
        lh.rbac.role_delete(role, reassign_to=reassign_to)
    output.info(f"Role '{role}' deleted.")


@roles_app.command("clone")
def roles_clone(
    ctx: typer.Context, role: Annotated[str, typer.Argument(help="Role name or id (protected roles included).")],
    name: Annotated[str | None, typer.Option("--name", help="Name of the copy. Default: the server picks one.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Copy a role into a new custom role you can change."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.rbac.role_clone(role, name)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.info(f"Created custom role '{r['name']}' from '{role}'.")


@roles_app.command("export")
def roles_export(
    ctx: typer.Context, file: Annotated[Path | None, typer.Argument(help="Write here. Default: print to standard output.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Write custom roles and assignments as a YAML document (`version: 1`) you can keep in git and import elsewhere."""
    with open_client(ctx, url, env, profile) as lh:
        config = lh.rbac.config_export()
    text = yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
    if file is None:
        sys.stdout.write(text)
    else:
        file.write_text(text, encoding="utf-8")
        output.info(f"Wrote {len(config.get('roles', []))} roles and {len(config.get('assignments', []))} assignments to {file}.")


@roles_app.command("import")
def roles_import(
    ctx: typer.Context, file: Annotated[Path, typer.Argument(help="YAML file written by `lakehouse rbac roles export`.")],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show the plan and change nothing. This is the default.")] = False,
    apply: Annotated[bool, typer.Option("--apply", help="Make the changes.")] = False,
    prune: Annotated[bool, typer.Option("--prune", help="Also remove custom roles and assignments the file does not list.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Compare a YAML file with the server's roles and assignments and, with --apply, make the server match it."""
    if dry_run and apply:
        raise typer.BadParameter("use either --dry-run or --apply, not both.")
    try:
        config = yaml.safe_load(file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise LakehouseError(f"cannot read {file}: {e}") from e
    if not isinstance(config, dict) or config.get("version") != 1:
        raise LakehouseError(f"{file} is not an RBAC config: expected a mapping with 'version: 1'.")
    with open_client(ctx, url, env, profile) as lh:
        plan = lh.rbac.config_import(config, dry_run=not apply, prune=prune)
    if wants_json(ctx, as_json):
        output.print_json(plan)
    else:
        output.print_records(_plan_rows(plan), ["change", "count", "items"], as_json=False)
        output.info("Applied." if apply else "Dry run: nothing changed. Add --apply to make these changes.")
    if plan.get("skipped"):
        output.info(f"{len(plan['skipped'])} entries were skipped.")


# ------------------------------------------------------------------------------------------------ assignments


@app.command("assign")
def assign(
    ctx: typer.Context, principal: Annotated[str, typer.Argument(help="Username, service principal or group name.")],
    role: Annotated[str, typer.Argument(help="Role name or id.")],
    scope: ScopeOpt = "workspace", workspace: WorkspaceOpt = None,
    deny: Annotated[bool, typer.Option("--deny", help="Deny what the role holds instead of granting it. Deny wins over every grant.")] = False,
    days: Annotated[int | None, typer.Option("--days", help="Expire the assignment after this many days.")] = None,
    note: Annotated[str | None, typer.Option("--note")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Give a role to a person, service principal or group, in a workspace or for the whole account."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.rbac.assign(principal, role, scope=scope, workspace=workspace, effect="deny" if deny else "allow", days=days, note=note)
    if wants_json(ctx, as_json):
        output.print_json(r)
    elif r.get("pending"):
        output.info(f"'{role}' is administrative: the grant waits for a second administrator. See `lakehouse rbac approvals list`.")
    else:
        output.info(f"{'Denied' if deny else 'Granted'} '{role}' to {principal} ({_scope_text(r)}).")


@app.command("unassign")
def unassign(
    ctx: typer.Context, principal: Annotated[str, typer.Argument(help="Username, service principal or group name.")],
    role: Annotated[str, typer.Argument(help="Role name or id.")],
    scope: ScopeOpt = "workspace", workspace: WorkspaceOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Remove a role from a principal at one scope."""
    with open_client(ctx, url, env, profile) as lh:
        found = lh.rbac.find_assignments(principal, role, scope=scope, workspace=workspace or lh.env)
        if not found:
            raise LakehouseError(f"{principal} has no '{role}' assignment at that scope.")
        for a in found:
            lh.rbac.unassign(a["id"])
    output.info(f"Removed {len(found)} assignment{'' if len(found) == 1 else 's'} of '{role}' from {principal}.")


@app.command("assignments")
def assignments(
    ctx: typer.Context, principal: Annotated[str | None, typer.Option("--principal", help="Only this principal.")] = None,
    role: Annotated[str | None, typer.Option("--role", help="Only this role.")] = None,
    scope: Annotated[str | None, typer.Option("--scope", help="account or workspace.")] = None, workspace: WorkspaceOpt = None,
    include_expired: Annotated[bool, typer.Option("--include-expired")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List role assignments."""
    with open_client(ctx, url, env, profile) as lh:
        items = lh.rbac.assignments(principal=principal, role=role, scope_type=scope, scope_id=workspace, include_expired=include_expired)
    output.print_records([_assignment_row(a) for a in items], ["principal", "principal_kind", "role_name", "scope", "effect", "expires", "source"], as_json=wants_json(ctx, as_json))


# ------------------------------------------------------------------------------------------------ explain and reviews


@app.command("explain")
def explain(
    ctx: typer.Context, principal: Annotated[str, typer.Option("--principal", help="Username, service principal or group name.")],
    permission: Annotated[str | None, typer.Option("--permission", help="A permission key such as sql.execute.")] = None,
    kind: Annotated[str | None, typer.Option("--kind", help="Object kind such as table or notebook.")] = None,
    obj: Annotated[str | None, typer.Option("--object", help="Object id or name.")] = None,
    needed: Annotated[str | None, typer.Option("--needed", help="Needed level on the object, such as CAN_VIEW or CAN_EDIT.")] = None,
    workspace: WorkspaceOpt = None, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Explain why a principal has or lacks a permission, or a level on an object, step by step."""
    if bool(permission) == bool(kind or obj or needed):
        raise typer.BadParameter("give --permission, or --kind with --object and --needed.")
    if not permission and not (kind and obj and needed):
        raise typer.BadParameter("--kind, --object and --needed go together.")
    with open_client(ctx, url, env, profile) as lh:
        r = lh.rbac.explain(principal, permission=permission, kind=kind, object=obj, needed=needed, workspace=workspace or env)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.print_fields([("allowed", "yes" if r["allowed"] else "no"), ("reason", r.get("reason")), ("workspace", r.get("workspace"))])
        output.print_records(r.get("chain") or [], ["part", "effect", "step", "text"], as_json=False)
    if not r["allowed"]:
        raise typer.Exit(EXIT_ERROR)


@app.command("reviews")
def reviews(
    ctx: typer.Context, workspace: WorkspaceOpt = None,
    stale_days: Annotated[int | None, typer.Option("--stale-days", help="Flag access unused for this many days.")] = None,
    csv_file: Annotated[Path | None, typer.Option("--csv", help="Write the report as CSV to this file.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Access review report: who holds what, how it was granted, when it was last used and what looks wrong."""
    with open_client(ctx, url, env, profile) as lh:
        if csv_file is not None:
            csv_file.write_text(lh.rbac.reviews_csv(workspace=workspace or env, stale_days=stale_days), encoding="utf-8")
            output.info(f"Wrote the access review to {csv_file}.")
            return
        report = lh.rbac.reviews(workspace=workspace or env, stale_days=stale_days)
    if wants_json(ctx, as_json):
        output.print_json(report)
        return
    rows = [{**i, "scope": _scope_text(i), "flags_text": ", ".join(i.get("flags") or [])} for i in report["items"]]
    output.print_records(rows, ["username", "kind", "role", "effect", "scope", "source", "last_used", "flags_text"], as_json=False)
    output.info(f"{report['count']} assignments, {report['flagged']} flagged.")


# ------------------------------------------------------------------------------------------------ approvals


@approvals_app.command("list")
def approvals_list(
    ctx: typer.Context, status: Annotated[str | None, typer.Option("--status", help="pending, approved or rejected.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List approval requests."""
    with open_client(ctx, url, env, profile) as lh:
        items = lh.rbac.approvals(status)
    output.print_records(items, ["id", "status", "requested_by", "summary", "created_at"], as_json=wants_json(ctx, as_json))


def _decide(ctx: typer.Context, approval_id: str, approve: bool, reason: str, url: str | None, env: str | None, profile: str | None) -> None:
    with open_client(ctx, url, env, profile) as lh:
        lh.rbac.decide(approval_id, approve=approve, reason=reason)
    output.info(f"Request {approval_id} {'approved' if approve else 'rejected'}.")


@approvals_app.command("approve")
def approvals_approve(ctx: typer.Context, approval_id: Annotated[str, typer.Argument()], reason: Annotated[str, typer.Option("--reason")] = "",
                      url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
    """Approve a pending request. You cannot approve your own."""
    _decide(ctx, approval_id, True, reason, url, env, profile)


@approvals_app.command("reject")
def approvals_reject(ctx: typer.Context, approval_id: Annotated[str, typer.Argument()], reason: Annotated[str, typer.Option("--reason")] = "",
                     url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
    """Reject a pending request."""
    _decide(ctx, approval_id, False, reason, url, env, profile)
