# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup companion steps for phase 8, Analytics: first query, saved query, notebook, dashboard, publish, schedule, alerts and sharing.

Starter objects are small, clearly named and created by the setup companion on request. They are not sample content (the sample loader tags its own)."""
from __future__ import annotations

import uuid
from typing import Any

from app.auth import rbac
from app.onboarding.model import (
    Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural,
)
from app.stores import alerts as alerts_store
from app.stores import dashboards as dashboards_store
from app.stores import history, ml as ml_store, queries as queries_store, workspace
from app.stores import jobs as jobs_store

# The routers gate every change with a write permission (see rbac.route_denial): an administrator passes too.
WRITE = ("catalog.write", "sql.execute", "admin.manage")
SCHEDULE_KIND = "dashboard-subscription"  # routers/dashboards.py
STARTER_QUERY = "Setup companion: first saved query"
STARTER_NOTEBOOK = "Setup companion: first notebook"
STARTER_DASHBOARD = "Setup companion: first dashboard"
STARTER_ALERT = "Setup companion: first alert"
STARTER_SCHEDULE = "Setup companion: daily refresh"
STARTER_SQL = "SELECT count(*) AS regions FROM (VALUES ('North'), ('South'), ('East'), ('West')) AS t(region)"
STARTER_NOTE = "Created by the setup companion. Safe to rename, edit or delete."
ACL_KINDS = ("query", "notebook", "dashboard", "job", "folder")
MAX_SCAN = 200  # dashboards inspected for a chart: bounds the check


# ------------------------------------------------------------------------------------------------------------------------------------ helpers


def _find_query(owner: str) -> dict[str, Any] | None:
    mine = queries_store.list_all(text=STARTER_QUERY, owner=owner, favorite=False, modified_since=None)
    return next((q for q in mine if q["name"].startswith(STARTER_QUERY)), None)


def _find_notebook(owner: str) -> dict[str, Any] | None:
    listing = workspace.list_nodes(parent_id=workspace.home_for(owner), q=STARTER_NOTEBOOK, kind="notebook", owner=owner)
    return next((n for n in listing["items"] if n["name"].startswith(STARTER_NOTEBOOK)), None)


def _find_dashboard(owner: str) -> dict[str, Any] | None:
    return next((d for d in dashboards_store.list_dashboards(q=STARTER_DASHBOARD, owner=owner) if d["name"] == STARTER_DASHBOARD), None)


def _find_alert(owner: str) -> dict[str, Any] | None:
    return next((a for a in alerts_store.list_all(text=STARTER_ALERT, state=None, owner=owner) if a["name"] == STARTER_ALERT), None)


def _find_schedule(dash_id: str) -> dict[str, Any] | None:
    return next((j for j in jobs_store.list_jobs() if j["tags"].get("kind") == SCHEDULE_KIND and j["tags"].get("dashboard_id") == dash_id), None)


def _ensure_query(ctx: Ctx) -> tuple[dict[str, Any], bool]:
    existing = _find_query(ctx.username)
    if existing:
        return existing, False
    q = queries_store.create(name=STARTER_QUERY, statement=STARTER_SQL, engine=None, schema_name=None, parameters={}, owner=ctx.username,
                             tags=["setup-companion"])
    ctx.audit("onboarding.analytics.query", "query", q["id"], q["name"], {"created_by": "setup companion"})
    return q, True


def _remove_query(query_id: str) -> None:
    if queries_store.delete(query_id):
        workspace.delete_permanently(query_id)  # undo removes it for good, not into the trash


def _viz(chart: str, **patch: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "chart": chart, "x": None, "y": [], "series_kind": {}, "color": None, "size": None, "tooltip": [], "facet": None, "labels": False,
        "stacking": "grouped", "swap_axes": False, "color_scheme": "blues", "series_colors": {}, "x_title": "", "y_title": "", "y_min": None,
        "y_max": None, "y_log": False, "legend": "auto", "bins": 10, "counter_row": "first", "counter_compare": None, "columns": [],
        "page_size": 25, "pivot_rows": [], "pivot_cols": [], "pivot_values": [], "pivot_totals": False}
    base.update(patch)
    return base


def _field(name: str, agg: str = "none") -> dict[str, Any]:
    return {"field": name, "agg": agg, "label": "", "sort": "none", "bin": "none",
            "format": {"type": "auto", "decimals": None, "thousands": True, "prefix": "", "suffix": ""}}


def _widget(kind: str, rect: tuple[int, int, int, int], **extra: Any) -> dict[str, Any]:
    x, y, w, h = rect
    return {"id": uuid.uuid4().hex[:8], "type": kind, "title": "", "show_title": kind == "visualization", "description": "", "show_description": False,
            "x": x, "y": y, "w": w, "h": h, **extra}


def _starter_definition() -> dict[str, Any]:
    ds = {"id": uuid.uuid4().hex[:8], "name": "Units by region (inline values)", "catalog": "", "schema": "", "params": [],
          "sql": "SELECT * FROM (VALUES ('North', 42), ('South', 31), ('East', 27), ('West', 18)) AS t(region, units)"}
    page = {"id": uuid.uuid4().hex[:8], "name": "Overview", "widgets": [
        _widget("text", (0, 0, 6, 1), text="## First dashboard\n" + STARTER_NOTE, show_title=False),
        _widget("visualization", (0, 1, 2, 3), title="Total units", dataset_id=ds["id"], viz=_viz("counter", y=[_field("units", "sum")])),
        _widget("visualization", (2, 1, 4, 5), title="Units by region", dataset_id=ds["id"], viz=_viz("bar", x=_field("region"), y=[_field("units", "sum")])),
    ]}
    return {"version": 2, "datasets": [ds], "pages": [page], "global_filters": [], "settings": {"canvas_width": "fluid"}}


def _has_chart(draft: dict[str, Any]) -> bool:
    pages = draft.get("pages")
    widgets = [w for p in pages for w in p.get("widgets", [])] if isinstance(pages, list) else draft.get("widgets", [])
    return any(isinstance(w, dict) and w.get("type") == "visualization" for w in widgets)


def _can_edit_dashboard(ctx: Ctx, dash_id: str) -> None:
    if not rbac.can_object(ctx.pid, "dashboard", dash_id, "CAN_EDIT"):
        raise StepError(403, "You need edit access on this dashboard.", "forbidden")


# ------------------------------------------------------------------------------------------------------------------------------------ first query


def _check_first_query() -> Check:
    _, total = history.search(text=None, status="FINISHED", engine=None, source="SQL Editor", user=None, statement_id=None, min_duration_ms=None,
                              max_duration_ms=None, since=None, limit=1, offset=0)
    return check(item("ran", "A statement has run in the SQL editor", total > 0, plural(total, "statement") if total else "Nothing run yet"))


# ------------------------------------------------------------------------------------------------------------------------------------ saved query


def _check_saved_query() -> Check:
    n = len(queries_store.list_all(text=None, owner=None, favorite=False, modified_since=None))
    return check(item("saved", "A query is saved", n > 0, plural(n, "saved query", "saved queries") if n else "No saved query yet"))


def _create_query(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    q, created = _ensure_query(ctx)
    if not created:
        return ActionResult(changed=False, message="Already saved: your starter query is in Drafts.", data={"query_id": q["id"]})
    return ActionResult(message="Saved a starter query in Drafts. Open it from Queries.", data={"query_id": q["id"]})


def _undo_query(ctx: Ctx, params: dict[str, Any]) -> None:
    existing = _find_query(ctx.username)
    if existing:
        _remove_query(existing["id"])


# ------------------------------------------------------------------------------------------------------------------------------------ notebook


def _check_notebook() -> Check:
    n = workspace.counts()["notebook"]
    return check(item("notebook", "A notebook exists", n > 0, plural(n, "notebook") if n else "No notebook yet"))


def _create_notebook(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    existing = _find_notebook(ctx.username)
    if existing:
        return ActionResult(changed=False, message="Already created: your starter notebook is in your Home folder.", data={"notebook_id": existing["id"]})
    cell = workspace.new_cell("python")
    cell["source"] = "# " + STARTER_NOTE + "\nprint('Hello from your first notebook')"
    home = workspace.home_for(ctx.username)
    node = workspace.create(home, workspace.unique_name(home, STARTER_NOTEBOOK), "notebook", "python",
                            content={"language": "python", "cells": [cell]}, owner=ctx.username)
    ctx.audit("onboarding.analytics.notebook", "notebook", node["id"], node["name"], {"created_by": "setup companion"})
    return ActionResult(message="Created a starter notebook in your Home folder. Running cells needs the code run permission.", data={"notebook_id": node["id"]})


def _undo_notebook(ctx: Ctx, params: dict[str, Any]) -> None:
    existing = _find_notebook(ctx.username)
    if existing:
        workspace.trash(existing["id"])
        workspace.delete_permanently(existing["id"])


# ------------------------------------------------------------------------------------------------------------------------------------ dashboard


def _check_dashboard() -> Check:
    rows = dashboards_store.list_dashboards()
    charts = sum(1 for d in rows[:MAX_SCAN] if _has_chart(dashboards_store.get(d["id"])["draft"]))
    return check(item("dashboard", "A dashboard exists", bool(rows), plural(len(rows), "dashboard") if rows else "No dashboard yet"),
                 item("chart", "A dashboard has a chart", charts > 0, plural(charts, "dashboard") + " with a chart" if charts else "No chart yet"))


def _create_dashboard(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    existing = _find_dashboard(ctx.username)
    if existing:
        return ActionResult(changed=False, message="Already created: your starter dashboard is in Dashboards.", data={"dashboard_id": existing["id"]})
    d = dashboards_store.create(STARTER_DASHBOARD, _starter_definition(), owner=ctx.username)
    ctx.audit("onboarding.analytics.dashboard", "dashboard", d["id"], d["name"], {"created_by": "setup companion"})
    return ActionResult(message="Created a starter dashboard with a counter and a bar chart.", data={"dashboard_id": d["id"]})


def _undo_dashboard(ctx: Ctx, params: dict[str, Any]) -> None:
    existing = _find_dashboard(ctx.username)
    if existing:
        for job in [j for j in jobs_store.list_jobs() if j["tags"].get("dashboard_id") == existing["id"]]:
            jobs_store.delete_job(job["id"])
        ml_store.delete_acl("dashboard", existing["id"])
        dashboards_store.delete(existing["id"])


def _check_publish() -> Check:
    n = dashboards_store.counts()["published"]
    return check(item("published", "A dashboard is published", n > 0, plural(n, "published dashboard") if n else "Nothing published yet"))


def _publish(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    d = _find_dashboard(ctx.username)
    if d is None:
        raise StepError(409, "Create the starter dashboard first, or publish one of your own from Dashboards.", "blocked")
    _can_edit_dashboard(ctx, d["id"])
    if d["published"]:
        return ActionResult(changed=False, message="Already published.", data={"dashboard_id": d["id"]})
    dashboards_store.publish(d["id"], "publisher", False, ctx.pid)
    ctx.audit("onboarding.analytics.publish", "dashboard", d["id"], d["name"])
    return ActionResult(message="Published the starter dashboard. Viewers now see the published version.", data={"dashboard_id": d["id"]})


def _undo_publish(ctx: Ctx, params: dict[str, Any]) -> None:
    d = _find_dashboard(ctx.username)
    if d and d["published"]:
        dashboards_store.unpublish(d["id"])


# ------------------------------------------------------------------------------------------------------------------------------------ schedule

CRONS = (("0 7 * * *", "Every day at 07:00"), ("0 * * * *", "Every hour"), ("0 7 * * 1-5", "Weekdays at 07:00"))


def _check_schedule() -> Check:
    jobs = [j for j in jobs_store.list_jobs() if j["tags"].get("kind") == SCHEDULE_KIND]
    live = [j for j in jobs if j["schedule"] and not j["schedule"].get("paused")]
    detail = plural(len(live), "active refresh schedule") if live else ("Schedules exist but are paused" if jobs else "No refresh schedule yet")
    return check(item("schedule", "A dashboard refreshes on a schedule", bool(live), detail))


def _create_schedule(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    cron = params.get("cron", CRONS[0][0])
    if cron not in {c for c, _ in CRONS}:
        raise StepError(422, "cron must be one of: " + ", ".join(c for c, _ in CRONS))
    d = _find_dashboard(ctx.username)
    if d is None:
        raise StepError(409, "Create the starter dashboard first, or add a schedule from your own dashboard.", "blocked")
    _can_edit_dashboard(ctx, d["id"])
    if _find_schedule(d["id"]):
        return ActionResult(changed=False, message="Already scheduled.", data={"dashboard_id": d["id"]})
    from app.routers import dashboards as router  # lazy: the same builders the schedule route uses
    from app import dashboard_refresh
    try:
        config = dashboard_refresh.validate_task_config({"dashboard_id": d["id"], "subscribers": [], "subject": "", "use_filters": False, "filter_values": {}})
        data = router._job_data(d["id"], STARTER_SCHEDULE, cron, "UTC", False, config)
    except ValueError as e:
        raise StepError(422, str(e)) from e
    job = jobs_store.create_job({**data, "owner": ctx.username})
    ctx.audit("onboarding.analytics.schedule", "job", str(job["id"]), job["name"], {"dashboard": d["name"], "cron": cron})
    return ActionResult(message="The starter dashboard now refreshes on a schedule.", data={"job_id": job["id"]})


def _undo_schedule(ctx: Ctx, params: dict[str, Any]) -> None:
    d = _find_dashboard(ctx.username)
    job = _find_schedule(d["id"]) if d else None
    if job:
        jobs_store.delete_job(job["id"])


# ------------------------------------------------------------------------------------------------------------------------------------ alerts


def _check_alerts() -> Check:
    n = len(alerts_store.list_all(text=None, state=None, owner=None))
    return check(item("alert", "An alert watches a query", n > 0, plural(n, "alert") if n else "No alert yet"))


def _create_alert(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    existing = _find_alert(ctx.username)
    if existing:
        return ActionResult(changed=False, message="Already created: your starter alert is in Alerts.", data={"alert_id": existing["id"]})
    q, _ = _ensure_query(ctx)
    # Manual only (no schedule) and no destination: it never fires on its own and sends nothing until you add a schedule and a destination.
    a = alerts_store.create(name=STARTER_ALERT, query_id=q["id"], column_name="regions", operator=">", threshold="100", empty_state="UNKNOWN",
                            schedule_cron=None, paused=False, owner=ctx.username, aggregation="first")
    ctx.audit("onboarding.analytics.alert", "alert", a["id"], a["name"], {"created_by": "setup companion"})
    return ActionResult(message="Created a starter alert on your starter query. Add a schedule and a destination to make it useful.", data={"alert_id": a["id"]})


def _undo_alert(ctx: Ctx, params: dict[str, Any]) -> None:
    existing = _find_alert(ctx.username)
    if existing:
        alerts_store.delete(existing["id"])
    q = _find_query(ctx.username)
    if q:
        _remove_query(q["id"])


def _check_alert_delivery() -> Check:
    alerts = alerts_store.list_all(text=None, state=None, owner=None)
    sends = sum(1 for a in alerts if alerts_store.destinations(a["id"]) or alerts_store.linked_destination_ids(a["id"]))
    return check(item("delivery", "An alert sends its result somewhere", sends > 0,
                      plural(sends, "alert") + " with a destination" if sends else ("Alerts have no destination yet" if alerts else "No alert yet")))


# ------------------------------------------------------------------------------------------------------------------------------------ sharing


def _check_sharing() -> Check:
    rules = [e for e in ml_store.all_acl() if e["kind"] in ACL_KINDS]
    objects = len({(e["kind"], e["object"]) for e in rules})
    return check(item("shared", "An asset has an access list", objects > 0,
                      plural(objects, "asset") + " with its own access list" if objects else "Every asset follows the workspace default"))


def _who(name: str) -> tuple[str, str]:
    snap = rbac.snapshot()
    key = name.strip().lower()
    for gid, gname in snap.group_names.items():
        if gname.lower() == key:
            return "group", gid
    for pid, person in snap.principals.items():
        if person["username"].lower() == key:
            return "user", pid
    raise StepError(422, "who must be the name of an existing group or the username of an existing person")


def _starter_of(ctx: Ctx, kind: str) -> tuple[str, str]:
    found = {"query": lambda: _find_query(ctx.username), "notebook": lambda: _find_notebook(ctx.username), "dashboard": lambda: _find_dashboard(ctx.username)}[kind]()
    if not found:
        raise StepError(409, f"Create your starter {kind} first, or share one of your own from its Share button.", "blocked")
    return found["id"], found["name"]


def _share(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require(*WRITE)
    kind, level, who = params.get("kind"), params.get("level", "CAN_VIEW"), params.get("who")
    if kind not in ("query", "notebook", "dashboard"):
        raise StepError(422, "kind must be query, notebook or dashboard")
    if level not in ("CAN_VIEW", "CAN_RUN", "CAN_EDIT"):
        raise StepError(422, "level must be CAN_VIEW, CAN_RUN or CAN_EDIT")
    if not isinstance(who, str) or not 1 <= len(who) <= 200:
        raise StepError(422, "who must be a group name or a username (1 to 200 characters)")
    pkind, pid = _who(who)
    obj, name = _starter_of(ctx, kind)
    if not rbac.can_object(ctx.pid, kind, obj, "CAN_MANAGE"):
        raise StepError(403, "You need manage access on this asset to share it.", "forbidden")
    entries = rbac.share_entries(kind, obj)
    entry = {"principal_kind": pkind, "principal_id": pid, "level": level}
    if entry in entries:
        return ActionResult(changed=False, message="Already shared this way.", data={"object": obj})
    ml_store.replace_acl(kind, obj, [e for e in entries if not (e["principal_kind"] == pkind and e["principal_id"] == pid)] + [entry])
    ctx.audit("permissions.update", kind, obj, obj, {"entries": [entry], "via": "setup companion"})
    return ActionResult(message=f"Shared your starter {kind} ({level.replace('CAN_', '').lower()} access). Everyone else loses access unless named in the list.",
                        data={"object": obj, "name": name})


def _unshare(ctx: Ctx, params: dict[str, Any]) -> None:
    kind = params["kind"]
    pkind, pid = _who(params["who"])
    obj, _ = _starter_of(ctx, kind)
    ml_store.replace_acl(kind, obj, [e for e in rbac.share_entries(kind, obj) if not (e["principal_kind"] == pkind and e["principal_id"] == pid)])


# ------------------------------------------------------------------------------------------------------------------------------------ steps

SQL_DOC = Doc("sql-editor", "SQL editor", "running-queries")

STEPS: tuple[Step, ...] = (
    Step(
        id="analytics.first_query", phase="analytics", title="Run your first SQL query",
        why="A query that runs proves the engine, the catalog and your permissions work together.",
        how=("Open the SQL editor.", "Type a query such as SELECT 1.", "Press Run or Cmd+Enter.", "Check the result grid below the editor."),
        check=_check_first_query, where=Where("/sql", "nav:/sql"),
        actions=(Action(id="open_sql", label="Open the SQL editor", kind="link", href="/sql",
                        description="Opens the editor. A query has to be run by you so it is recorded in your history."),),
        permissions=("sql.execute", "admin.manage"), docs=(SQL_DOC, Doc("sql-editor", "Query history", "query-history")), learn=("sql-basics",), minutes=2),
    Step(
        id="analytics.saved_query", phase="analytics", title="Save a query",
        why="Saved queries can be reused, scheduled, shared and watched by alerts.",
        how=("Write a query in the SQL editor.", "Press Save and give it a name.", "Find it later under Queries."),
        check=_check_saved_query, where=Where("/queries", "nav:/queries"),
        actions=(
            Action(id="create_starter_query", label="Save a starter query", kind="apply", run=_create_query, permissions=WRITE, example={}, undo=_undo_query,
                   description="Saves a small query called 'Setup companion: first saved query' in your Drafts folder. It is not sample content."),
            Action(id="open_queries", label="Open saved queries", kind="link", href="/queries", description="Opens your list of saved queries.")),
        permissions=WRITE, depends_on=("analytics.first_query",), docs=(Doc("sql-editor", "Saving, sharing and versions", "saving-sharing-and-versions"),),
        learn=("sql-basics",), minutes=2),
    Step(
        id="analytics.notebook", phase="analytics", title="Create a notebook",
        why="Notebooks mix code, SQL and notes in one place, and jobs can run them.",
        how=("Open Workspace.", "Choose Create, then Notebook.", "Write a cell and run it (running code needs the code run permission)."),
        check=_check_notebook, where=Where("/workspace", "nav:/workspace"),
        actions=(
            Action(id="create_starter_notebook", label="Create a starter notebook", kind="apply", run=_create_notebook, permissions=WRITE, example={},
                   undo=_undo_notebook, description="Creates a Python notebook called 'Setup companion: first notebook' in your Home folder with one cell."),
            Action(id="open_workspace", label="Open the workspace", kind="link", href="/workspace", description="Opens your folders and notebooks.")),
        permissions=WRITE, goals=("bi", "etl", "ml"), docs=(Doc("concepts", "Queries, notebooks, dashboards", "queries-notebooks-dashboards"),), minutes=2),
    Step(
        id="analytics.dashboard", phase="analytics", title="Build a dashboard with a chart",
        why="Dashboards turn queries into charts that the whole team can read at a glance.",
        how=("Open Dashboards and choose Create.", "Add a dataset with a query.", "Add a chart widget and pick its fields.", "Save the draft."),
        check=_check_dashboard, where=Where("/dashboards", "nav:/dashboards"),
        actions=(
            Action(id="create_starter_dashboard", label="Create a starter dashboard", kind="apply", run=_create_dashboard, permissions=WRITE, example={},
                   undo=_undo_dashboard, description="Creates 'Setup companion: first dashboard' with a counter and a bar chart over inline values, so it needs no tables."),
            Action(id="open_dashboards", label="Open dashboards", kind="link", href="/dashboards", description="Opens the dashboards list.")),
        permissions=WRITE, goals=("bi",), docs=(Doc("concepts", "Queries, notebooks, dashboards", "queries-notebooks-dashboards"),), learn=("dashboards",), minutes=5),
    Step(
        id="analytics.dashboard_publish", phase="analytics", title="Publish a dashboard",
        why="Viewers see the published version, so your edits stay private until you are ready.",
        how=("Open your dashboard.", "Press Publish.", "Choose whose data access the dashboard uses."),
        check=_check_publish, where=Where("/dashboards", "nav:/dashboards"),
        actions=(Action(id="publish_starter_dashboard", label="Publish the starter dashboard", kind="apply", run=_publish, permissions=WRITE, example={},
                        undo=_undo_publish, description="Publishes the starter dashboard using the publisher's data access. Needs the starter dashboard."),),
        permissions=WRITE, goals=("bi",), depends_on=("analytics.dashboard",), docs=(Doc("concepts", "Queries, notebooks, dashboards", "queries-notebooks-dashboards"),),
        learn=("dashboards",), minutes=1),
    Step(
        id="analytics.dashboard_schedule", phase="analytics", title="Refresh a dashboard on a schedule",
        why="A schedule keeps a dashboard current and can email or message the people who rely on it.",
        how=("Open your dashboard.", "Open its schedules.", "Choose how often it refreshes and who is told.", "Save."),
        check=_check_schedule, where=Where("/dashboards", "nav:/dashboards"),
        actions=(Action(
            id="schedule_starter_dashboard", label="Refresh the starter dashboard", kind="form", run=_create_schedule, permissions=WRITE,
            fields=(Field("cron", "How often", "select", options=CRONS, default=CRONS[0][0]),), example={"cron": CRONS[0][0]}, undo=_undo_schedule,
            description="Adds a refresh schedule (a job with one dashboard task, time zone UTC) to the starter dashboard. Nobody is notified."),),
        permissions=WRITE, goals=("bi",), depends_on=("analytics.dashboard",), docs=(Doc("jobs", "Schedule a query", "schedule-a-query"),), learn=("dashboards",), minutes=2),
    Step(
        id="analytics.alerts", phase="analytics", title="Create an alert on a query",
        why="Alerts watch a number for you and say so when it crosses a line.",
        how=("Open Alerts and choose Create.", "Pick a saved query and the column to watch.", "Set the condition and a schedule.", "Add a destination."),
        check=_check_alerts, where=Where("/alerts", "nav:/alerts"),
        actions=(
            Action(id="create_starter_alert", label="Create a starter alert", kind="apply", run=_create_alert, permissions=WRITE, example={}, undo=_undo_alert,
                   description="Creates 'Setup companion: first alert' on your starter query (saved first if missing). It runs by hand only and sends nothing yet."),
            Action(id="open_alerts", label="Open alerts", kind="link", href="/alerts", description="Opens the alerts list.")),
        permissions=WRITE, goals=("bi",), depends_on=("analytics.saved_query",), docs=(Doc("sql-editor", "Schedules and alerts", "schedules-and-alerts"),), minutes=3),
    Step(
        id="analytics.alert_delivery", phase="analytics", title="Send alerts somewhere",
        why="An alert that tells no one is easy to miss. Pick a destination such as Slack or email.",
        how=("Add a notification destination under Settings, Notifications.", "Open your alert.", "Choose the destination."),
        check=_check_alert_delivery, where=Where("/alerts", "nav:/alerts"),
        actions=(Action(id="open_alerts", label="Open alerts", kind="link", href="/alerts", description="Opens the alerts list so you can pick a destination."),),
        permissions=WRITE, goals=("bi",), depends_on=("analytics.alerts",), optional=True, docs=(Doc("sql-editor", "Schedules and alerts", "schedules-and-alerts"),), minutes=2),
    Step(
        id="analytics.sharing", phase="analytics", title="Share an asset and understand access",
        why="Without an access list an asset is open to everyone who can sign in. Naming people or groups closes it to everyone else.",
        how=("Open a saved query, notebook or dashboard.", "Press Share.", "Add a group or person and a level.", "Check who else loses access."),
        check=_check_sharing, where=Where("/workspace", "nav:/workspace"),
        actions=(Action(
            id="share_starter", label="Share a starter asset", kind="form", run=_share, permissions=WRITE,
            fields=(Field("kind", "Asset", "select", options=(("query", "Starter query"), ("notebook", "Starter notebook"), ("dashboard", "Starter dashboard")), required=True, default="query"),
                    Field("who", "Group name or username", "text", required=True, help="Must already exist."),
                    Field("level", "Access", "select", options=(("CAN_VIEW", "View"), ("CAN_RUN", "Run"), ("CAN_EDIT", "Edit")), default="CAN_VIEW")),
            confirm="Once an asset has an access list, only the people and groups named in it (and its owner and admins) can open it. Continue?", undo=_unshare,
            description="Adds a group or a person to the access list of one of your starter assets."),),
        permissions=WRITE, docs=(Doc("governance", "Object access: inheritance and deny", "object-access-inheritance-and-deny"),), minutes=3),
)
