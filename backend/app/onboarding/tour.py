# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The per-person tour: the first sign-in trigger, the short product tour for people who are not setting the platform up, and the page tips.

The tour is personal (completed, dismissed, hints). Which steps are shown is decided in engine.py. Stops point at real elements by their `data-tour` value (the web app tags
every sidebar item `nav:<href>` and the top bar `search`, `notifications`, `account`, `apps`, `environment`, `assistant`, `new-menu`); a missing target makes the
client show a centered card instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.auth import rbac
from app.onboarding import store
from app.onboarding.model import Ctx

MANAGE = "onboarding.manage"


@dataclass(frozen=True)
class Stop:
    id: str
    title: str
    body: str
    route: str | None
    target: str | None
    permissions: tuple[str, ...] = ()  # any-of: the stop is part of the tour only for people who hold one (empty: everybody)


STOPS: tuple[Stop, ...] = (
    Stop("search", "Find anything", "Search tables, queries, dashboards, notebooks and docs from one place.", None, "search"),
    Stop("catalog", "Browse your data", "The catalog lists the tables you are allowed to read. Open one to see its columns, sample rows and who owns it.", "/catalog", "nav:/catalog", ("catalog.read",)),
    Stop("sql", "Run SQL", "Write a query, run it and save it. Results respect the access rules your admins set.", "/sql", "nav:/sql", ("sql.execute",)),
    Stop("dashboards", "Build dashboards", "Turn a query into a chart and share the dashboard with your team.", "/dashboards", "nav:/dashboards", ("catalog.write",)),
    Stop("vyx", "Ask Vyx", "Ask a question about your data in plain words and get a query and an answer you can check.", "/vyx", "nav:/vyx", ("catalog.read",)),
    Stop("workspace", "Notebooks and files", "Keep notebooks, queries and folders in your workspace.", "/workspace", "nav:/workspace", ("catalog.write", "code.execute")),
    Stop("jobs", "Schedule work", "Run notebooks, SQL and dbt on a schedule, with retries and alerts when something fails.", "/jobs", "nav:/jobs", ("code.execute",)),
    Stop("docintel", "Process documents", "Turn PDFs, scans and forms into structured data with confidence scores and citations.", "/docintel", "nav:/docintel", ("docintel.read",)),
    Stop("audit", "Check the audit trail", "See who did what in this workspace.", "/settings", "nav:/settings", ("audit.read",)),
    Stop("notifications", "Stay informed", "The bell collects alerts, job results and requests that need you.", None, "notifications"),
    Stop("help", "Help and this tour", "The account menu at the top right has Help, the keyboard shortcuts and a way to open this tour again.", None, "account"),
)

# What the person can do, in one phrase, by the strongest role they hold.
_ROLE_ORDER = ("Owner", "Admin", "Security Admin", "Data Engineer", "ML Engineer", "Editor", "Analyst", "Auditor", "Viewer")


def role_name(pid: str) -> str:
    names = [r["name"] for r in rbac.roles_of(pid)]
    for n in _ROLE_ORDER:
        if n in names:
            return n
    return names[0] if names else "Member"


def role_tour(ctx: Ctx) -> dict[str, Any]:
    stops = [s for s in STOPS if ctx.holds(*s.permissions)]
    return {"stops": [{"id": s.id, "title": s.title, "body": s.body, "route": s.route, "target": s.target} for s in stops]}


def can_manage(pid: str) -> bool:
    return rbac.has_permission(pid, MANAGE)


def view(ctx: Ctx) -> dict[str, Any]:
    """The `tour` object of the state. The Owner and anyone who manages the setup get the full flow; everyone else the role tour, unless an admin turned it off for invited people."""
    mine = store.get_tour(ctx.pid)
    admin = can_manage(ctx.pid)
    enabled = admin or store.get_settings()["invited_tour_enabled"]
    return {"mode": "admin" if admin else "role", "show_welcome": bool(enabled and not mine["completed"] and not mine["dismissed"]), "completed": mine["completed"],
            "dismissed": mine["dismissed"], "hints_dismissed": mine["hints"], "role": role_name(ctx.pid), "role_tour": None if admin else role_tour(ctx)}
