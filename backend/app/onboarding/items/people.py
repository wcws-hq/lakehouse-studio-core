# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Preset items of the people phase: the table access mode, who sees workspace items, and the recommended groups."""
from __future__ import annotations

from typing import Any

from app.auth import data_access, data_access_admin, rbac_admin, workspace_visibility
from app.onboarding.model import Ctx, PresetItem, StepError
from app.stores import settings as settings_store

IDENTITY = ("identity.manage", "admin.manage")  # what PUT /api/rbac/data-access and POST /api/groups need
ADMIN = ("admin.manage",)  # what PUT /api/rbac/workspace-visibility needs


def _guarded(call):
    try:
        return call()
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e


# ---------------------------------------------------------------------------------------------------------------------------------- table access mode

_MODE_TEXT = {"open": "Open (members read tables nobody restricted)", "grants": "Grants (a table needs a grant)"}


def _mode_current() -> str:
    return data_access.mode()


def _mode_recommend(bundle: dict[str, Any]) -> str | None:
    value = bundle.get("table_access_mode")
    return value if value in data_access.MODES else None


def _set_mode(ctx: Ctx, mode: str, *, migrate: bool) -> dict[str, Any]:
    from app.routers import data_access as router  # the router's own inventory, so the migration sees the same tables
    return _guarded(lambda: data_access_admin.apply(ctx.principal, mode, router._inventory(), migrate=migrate))  # audited by data_access_admin


def _mode_apply(ctx: Ctx, value: Any) -> dict[str, str]:
    """Same call as PUT /api/rbac/data-access with migrate on: moving to grants first grants SELECT and MODIFY to account users on the widest unrestricted objects, so
    everyone keeps the tables they read today (owner and admins included: they hold catalog.admin or admin.manage, which grants never limit)."""
    ctx.require(*IDENTITY)
    if value not in data_access.MODES:
        raise StepError(422, "table_access_mode must be open or grants")
    previous = data_access.mode()
    if previous != value:
        _set_mode(ctx, value, migrate=True)
    return {"previous": previous, "to": value}


def _mode_undo(ctx: Ctx, token: dict[str, str]) -> None:
    """Back to the earlier mode (without new migration grants; the ones the apply created stay, they only keep access). Nothing happens when apply changed nothing or
    the mode has been changed again since."""
    ctx.require(*IDENTITY)
    if token["previous"] != token["to"] and data_access.mode() == token["to"]:
        _set_mode(ctx, token["previous"], migrate=False)


# ---------------------------------------------------------------------------------------------------------------------------------- workspace items visibility

_VISIBILITY_TEXT = {"private": "Private (notebooks, queries and dashboards are seen by their maker, admins and whoever they are shared with)",
                    "open": "Open (everyone with catalog access sees every notebook, query and dashboard)"}


def _visibility_current() -> str:
    return workspace_visibility.mode()


def _visibility_recommend(bundle: dict[str, Any]) -> str | None:
    value = bundle.get("workspace_items_visibility")
    return value if value in workspace_visibility.MODES else None


def _set_visibility(ctx: Ctx, value: str) -> None:
    _guarded(lambda: workspace_visibility.apply(ctx.principal, value))  # audited by workspace_visibility, same call as PUT /api/rbac/workspace-visibility


def _visibility_apply(ctx: Ctx, value: Any) -> dict[str, str]:
    ctx.require(*ADMIN)
    if value not in workspace_visibility.MODES:
        raise StepError(422, "workspace_items_visibility must be private or open")
    previous = workspace_visibility.mode()
    if previous != value:
        _set_visibility(ctx, value)
    return {"previous": previous, "to": value}


def _visibility_undo(ctx: Ctx, token: dict[str, str]) -> None:
    """Back to the earlier mode. Nothing happens when apply changed nothing or the mode has been changed again since."""
    ctx.require(*ADMIN)
    if token["previous"] != token["to"] and workspace_visibility.mode() == token["to"]:
        _set_visibility(ctx, token["previous"])


# ---------------------------------------------------------------------------------------------------------------------------------- groups


def _groups_current() -> list[dict[str, str]]:
    return [{"name": g["name"], "description": g["description"]} for g in settings_store.list_groups()]


def _groups_recommend(bundle: dict[str, Any]) -> list[dict[str, str]] | None:
    """Every existing group plus the recommended ones that are missing (so the item reads as applied once all exist and an existing group with another description is kept)."""
    wanted = bundle.get("groups")
    if not wanted:
        return None
    have = _groups_current()
    names = {g["name"].lower() for g in have}
    extra = []
    for g in wanted:
        if g["name"].lower() not in names:
            names.add(g["name"].lower())
            extra.append({"name": g["name"], "description": g.get("description", "")})
    return have + extra


def _groups_apply(ctx: Ctx, value: Any) -> list[str]:
    """Create the missing groups through the same call as POST /api/groups (no members, no roles). The token is the ids of the groups created here."""
    ctx.require(*IDENTITY)
    if not isinstance(value, list) or any(not isinstance(g, dict) or not isinstance(g.get("name"), str) for g in value):
        raise StepError(422, "groups must be a list of name and description")
    have = {g["name"].lower() for g in settings_store.list_groups()}
    created: list[str] = []
    for g in value:
        if g["name"].strip().lower() in have:
            continue
        have.add(g["name"].strip().lower())
        made = _guarded(lambda g=g: settings_store.create_group(g["name"], str(g.get("description") or ""), [], []))
        created.append(made["id"])
    return created


def _groups_undo(ctx: Ctx, token: list[str]) -> None:
    """Delete only the groups this apply created, and only while nobody added members, nested groups or roles to them since."""
    ctx.require(*IDENTITY)
    existing = {g["id"]: g for g in settings_store.list_groups()}
    for gid in token:
        g = existing.get(gid)
        if g is None or g["members"] or g["child_groups"] or g["roles"]:
            continue
        _guarded(lambda gid=gid: rbac_admin.require_group_standing(ctx.principal, gid, "delete a group that holds roles"))
        _guarded(lambda gid=gid: settings_store.delete_group(gid))


ITEMS: tuple[PresetItem, ...] = (
    PresetItem(
        id="people.table_access_mode", area="people", label="Table access mode",
        why="Grants mode keeps every table closed until someone is granted access. Open mode lets any member who can browse the catalog read tables nobody restricted.",
        permissions=IDENTITY, current=_mode_current, recommend=_mode_recommend, apply=_mode_apply, undo=_mode_undo,
        show=lambda v: _MODE_TEXT.get(v, str(v)),
    ),
    PresetItem(
        id="people.workspace_items_visibility", area="people", label="Who sees workspace items",
        why="Private keeps each notebook, saved query and dashboard to the person who made it, workspace admins and whoever it is shared with. Open lets everyone with catalog access see them all.",
        permissions=ADMIN, current=_visibility_current, recommend=_visibility_recommend, apply=_visibility_apply, undo=_visibility_undo,
        show=lambda v: _VISIBILITY_TEXT.get(v, str(v)),
    ),
    PresetItem(
        id="people.groups", area="people", label="Recommended groups",
        why="Groups let you give access to a team once. The recommended groups are created empty, with no roles.",
        permissions=IDENTITY, current=_groups_current, recommend=_groups_recommend, apply=_groups_apply, undo=_groups_undo,
        show=lambda v: ", ".join(g["name"] for g in v) if v else "No groups",
    ),
)
