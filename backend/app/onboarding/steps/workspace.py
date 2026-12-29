# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 1, workspace basics: the workspace name, time zones, theme, sign-in branding and the About facts.

The workspace name is a workspace setting (`workspace_name`). The branding that people see before they sign in (organization, product name, accent, welcome text,
support contact, legal links, logo) is an account setting. There is no workspace-wide time zone or theme setting in the platform: a schedule carries its own time
zone, and the theme is a personal choice (saved on the person's account by this step, kept in the browser by Preferences). The steps for those two say so instead of pretending.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app import licensing
from app.auth import branding
from app.helpdocs import anchor
from app.onboarding import store
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.onboarding.steps.security import account_patch
from app.stores import account as account_store
from app.stores import settings as settings_store

PHASE = "workspace"
_NAME_DEF = next(d for d in settings_store.SETTING_DEFS if d["key"] == "workspace_name")
DEFAULT_NAME = _NAME_DEF["default"]


# ------------------------------------------------------------------------------------------------------------------------------------------- name


def _check_name() -> Check:
    name = settings_store.get_setting("workspace_name")
    return check(item("named", "The workspace has its own name", name != DEFAULT_NAME, name if name != DEFAULT_NAME else "Still the default name"))


def _set_name(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise StepError(422, "name must be text of 1 to 80 characters")
    if len(name.strip()) > _NAME_DEF["max"]:
        raise StepError(422, f"name must be at most {_NAME_DEF['max']} characters")
    if any(settings_store.unseen(ch) for ch in name):
        raise StepError(422, "name cannot contain control or invisible characters")
    try:
        _, changes = settings_store.update_settings({"workspace_name": name})
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    if not changes:
        return ActionResult(True, False, "Already named this.")
    ctx.audit("onboarding.workspace.name", "workspace", None, name.strip(), changes)  # the settings route audits this change as settings.update
    return ActionResult(True, True, f"The workspace is now called {name.strip()}.")


def _undo_name(ctx: Ctx, params: dict[str, Any]) -> None:
    settings_store.update_settings({"workspace_name": DEFAULT_NAME})


# ------------------------------------------------------------------------------------------------------------------------------------------- time zones

def _check_zones() -> Check:
    missing = []
    for key in ("UTC", "Europe/London", "America/New_York", "Asia/Tokyo"):
        try:
            ZoneInfo(key)
        except ZoneInfoNotFoundError:
            missing.append(key)
    now = datetime.now().astimezone()
    offset = now.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset else 0
    sign = "+" if minutes >= 0 else "-"
    return check(
        item("database", "The time zone database is installed", not missing, "Found" if not missing else "Missing: install the tzdata package so schedules can use named zones"),
        item("clock", "The server clock is readable", True, f"Server time zone {time.tzname[0]} (UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d})"),
        note="Each schedule (jobs, dashboards, quality checks) has its own time zone, UTC unless you choose another. Pick it when you create the schedule.",
    )


# ------------------------------------------------------------------------------------------------------------------------------------------- theme


THEMES = (("oled", "OLED black"), ("dark", "Dark"), ("light", "Light"), ("system", "Follow my system"))


def _check_theme() -> Check:
    n = store.themes_chosen()
    return check(item("theme", "Someone chose a theme", n > 0, plural(n, "person") + " chose a theme here." if n else "Nobody has chosen one yet."),
                 note="Your choice is saved on your account and applied in this browser. A browser with no theme of its own uses it when you sign in.")


def _set_theme(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    theme = params.get("theme")
    if theme not in dict(THEMES):
        raise StepError(422, "theme must be one of: " + ", ".join(dict(THEMES)) + ".", "invalid")
    changed = store.set_tour(ctx.pid, theme=theme)
    return ActionResult(True, changed, "Theme saved." if changed else "That theme is already your choice.", {"theme": theme})


def _undo_theme(ctx: Ctx, params: dict[str, Any]) -> None:
    store.set_tour(ctx.pid, theme="")


# ------------------------------------------------------------------------------------------------------------------------------------------- branding

# parameter name -> account setting key
_BRANDING = {"account_name": "account_name", "product_name": "brand_product_name", "accent": "brand_accent", "welcome": "brand_welcome",
             "support_contact": "brand_support_contact", "terms_url": "brand_terms_url", "privacy_url": "brand_privacy_url"}
_BRANDING_DEFAULTS = {k: account_store.SETTING_DEFAULTS[v] for k, v in _BRANDING.items()}


def _check_branding() -> Check:
    s = account_store.get_settings()
    named = s["account_name"] != account_store.DEFAULT_ACCOUNT_NAME
    support = bool(s["brand_support_contact"])
    logo = branding.logo_view()["set"]
    look = bool(s["brand_accent"]) or logo
    return check(
        item("organization", "The organization has a name on the sign-in page", named, "Named" if named else "Still the default name"),
        item("support", "People know whom to ask for help", support, "Set" if support else "No support contact yet"),
        item("look", "The sign-in page has your colors or logo", look, ("Logo" if logo else "Accent color") if look else "Default look"),
    )


def _set_branding(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    patch: dict[str, Any] = {}
    for name, key in _BRANDING.items():
        if name in params:
            value = params[name]
            if not isinstance(value, str):
                raise StepError(422, f"{name} must be text")
            patch[key] = value
    if not patch:
        raise StepError(422, "Enter at least one branding value to change")
    changes = account_patch(ctx, patch, "workspace.branding")
    return ActionResult(True, True, "Sign-in page branding saved.") if changes else ActionResult(True, False, "Already set.")


def _undo_branding(ctx: Ctx, params: dict[str, Any]) -> None:
    account_patch(ctx, {_BRANDING[k]: v for k, v in _BRANDING_DEFAULTS.items() if k in params}, None)


# ------------------------------------------------------------------------------------------------------------------------------------------- about


def _check_about() -> Check:
    info = licensing.about()
    docs = info["documents"]
    available = sum(doc["available"] for doc in docs)
    return check(
        item("version", "The version is known", bool(info["version"]), info["version"] or "Not found"),
        item("documents", "The license documents are shipped", available == len(docs), plural(available, "document") + f" of {len(docs)}"),
    )


# ------------------------------------------------------------------------------------------------------------------------------------------- the steps

STEPS: tuple[Step, ...] = (
    Step(
        id="workspace.name", phase=PHASE, title="Name your workspace",
        why="The name shows in the workspace switcher and the account menu, so people know where they are.",
        how=("Choose a short name, for example your team or company.", "Type it in and save.", "Check the account menu to see it."),
        check=_check_name, where=Where("/settings/workspace/appearance", "environment"),
        actions=(Action("set_name", "Set the workspace name", "form", _set_name, ("admin.manage",), fields=(
            Field("name", "Workspace name", "text", required=True, help="Up to 80 characters."),
        ), description="Saves the display name of this workspace.", example={"name": "Acme Analytics"},
            undo=_undo_name),),
        permissions=("admin.manage",), minutes=1,
        docs=(Doc("concepts", "Concepts"),),
    ),
    Step(
        id="workspace.timezone", phase=PHASE, title="Check time zones for schedules",
        why="Schedules run at local times. The server needs its time zone database so a job set to 9 am in your city runs at 9 am there.",
        how=("Read the server time zone shown below.", "Pick the time zone when you create a schedule.", "If the time zone database is missing, install the tzdata package and restart."),
        check=_check_zones, where=Where("/jobs", "nav:/jobs"),
        actions=(Action("open_jobs", "Open Jobs", "link", href="/jobs", description="The schedule dialog has a time zone picker."),),
        permissions=(), minutes=1,
        docs=(Doc("jobs", "Jobs"),),
    ),
    Step(
        id="workspace.theme", phase=PHASE, title="Choose a theme",
        why="Each person can pick an OLED black, dark, light or system theme. The choice is personal.",
        how=("Choose a theme below, or open Preferences from the account menu.", "Choose comfortable or dense tables in Preferences if you like."),
        check=_check_theme, where=Where("/settings/user/preferences", "account"),
        actions=(Action("set_theme", "Choose a theme", "form", _set_theme, (), fields=(Field("theme", "Theme", "select", THEMES, True, "oled"),),
                        description="Saves your choice to your account and applies it in this browser. A browser that already has a theme of its own keeps it.", example={"theme": "dark"}, undo=_undo_theme),
                 Action("open_preferences", "Open Preferences", "link", href="/settings/user/preferences", description="Theme and table density are saved in this browser.")),
        permissions=(), optional=True, minutes=1,
    ),
    Step(
        id="workspace.branding", phase=PHASE, title="Brand the sign-in page",
        why="The sign-in page, invitations and reset pages show your organization, so people trust them.",
        how=("Enter your organization name.", "Add a support contact people can write to.", "Choose an accent color, or upload a logo in the account settings.", "Save."),
        check=_check_branding, where=Where("/account/settings", "account"),
        actions=(
            Action("set_branding", "Set the branding", "form", _set_branding, ("account.admin",), fields=(
                Field("account_name", "Organization name", "text", help="Up to 80 characters."),
                Field("product_name", "Product name", "text", help="Up to 40 characters. Leave empty for Lakehouse Studio."),
                Field("accent", "Accent color", "text", help="A color like #1a2b3c."),
                Field("welcome", "Welcome message", "multiline", help="Up to 240 characters."),
                Field("support_contact", "Support contact", "text", help="An email or a link."),
                Field("terms_url", "Terms of use link", "text", help="A full https address."),
                Field("privacy_url", "Privacy policy link", "text", help="A full https address."),
            ), description="Saves the text and colors of the sign-in page. Only the values you fill in change.",
                   example={"account_name": "Acme Corp", "support_contact": "help@acme.test", "accent": "#3366ff"}, undo=_undo_branding),
            Action("upload_logo", "Upload a logo", "link", href="/account/settings", description="The logo is a picture upload, so it is done on the account settings page."),
        ),
        permissions=("account.admin",), optional=True, minutes=3,
        docs=(Doc("sign-in-and-accounts", "The sign-in page", anchor("The sign-in page")),),
    ),
    Step(
        id="workspace.about", phase=PHASE, title="Know your version and license",
        why="About shows the installed version and the terms for using and distributing the software.",
        how=("Open the account menu and choose About.", "Note the version.", "Review the license and third-party notices."),
        check=_check_about, where=Where("/", "account"),
        actions=(Action("read_licensing", "Read about licensing", "link", href="/help/licensing", description="Read the core license and attribution requirements."),),
        permissions=(), optional=True, minutes=1,
        docs=(Doc("licensing", "Licensing and copyright", anchor("Core license")),),
    ),
)
