# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup companion steps for phase 10, Automation and apps: jobs, notifications, outbound webhooks, hosted apps, Delta Sharing, the marketplace and Git folders."""
from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException

from app.notify import service as notify_service
from app.onboarding.model import (
    Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural,
)
from app.ops import webhooks
from app.stores import apps as apps_store
from app.stores import destinations as destinations_store
from app.stores import git as git_store
from app.stores import jobs as jobs_store
from app.stores import marketplace as marketplace_store
from app.stores import ml as ml_store
from app.stores import notify as notify_store
from app.stores import sharing as sharing_store

WRITE = ("catalog.write", "sql.execute", "admin.manage")  # the coarse write gate every changing route sits behind (rbac.route_denial)
STARTER_JOB = "Setup companion: starter job"
STARTER_APP = "Setup companion hello app"
STARTER_SHARE = "setup_companion_share"
BELL_TITLE = "Setup companion: test notification"
SHARE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$")  # routers/sharing.py


# ------------------------------------------------------------------------------------------------------------------------------------ jobs


def _own_jobs() -> list[dict[str, Any]]:
    """Jobs people made, without the one-task jobs that back dashboard refresh schedules (those belong to the Analytics phase)."""
    return [j for j in jobs_store.list_jobs() if j["tags"].get("kind") != "dashboard-subscription"]


def _find_job(owner: str) -> dict[str, Any] | None:
    return next((j for j in jobs_store.list_jobs() if j["name"] == STARTER_JOB and j["owner"] == owner), None)


def _check_first_job() -> Check:
    n = len(_own_jobs())
    return check(item("job", "A job exists", n > 0, plural(n, "job") if n else "No job yet"))


def _create_job(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("sql.execute")  # a job with SQL tasks needs it (routers/jobs.py _require_code)
    existing = _find_job(ctx.username)
    if existing:
        return ActionResult(changed=False, message="Already created: your starter job is in Jobs.", data={"job_id": existing["id"]})
    from app.routers import jobs as router  # lazy: a large module, and the same validation the create route applies
    body = router.JobIn(
        name=STARTER_JOB, description="Created by the setup companion. Two SQL steps, the second waits for the first and both retry twice. Not scheduled.",
        tags={"source": "setup-companion"},
        tasks=[router.TaskIn(task_key="prepare", type="sql", retries=2, config={"statement": "SELECT 1 AS ready"}),
               router.TaskIn(task_key="verify", type="sql", depends_on=["prepare"], retries=2, config={"statement": "SELECT 2 AS verified"})])
    try:
        data = router._normalize(body)
    except HTTPException as e:
        raise StepError(422, str(e.detail)) from e
    job = jobs_store.create_job({**data, "owner": ctx.username})
    ctx.audit("onboarding.automation.job", "job", str(job["id"]), job["name"], {"created_by": "setup companion", "tasks": 2})
    return ActionResult(message="Created a starter job with two SQL tasks. The second waits for the first and each retries twice. Open it to run it.",
                        data={"job_id": job["id"]})


def _undo_job(ctx: Ctx, params: dict[str, Any]) -> None:
    job = _find_job(ctx.username)
    if job:
        jobs_store.delete_job(job["id"])
        ml_store.delete_acl("job", str(job["id"]))
        git_store.delete_job_triggers(job["id"])


def _check_job_resilience() -> Check:
    jobs = _own_jobs()
    retrying = sum(1 for j in jobs if (j.get("default_retry") or {}).get("retries") or any(t.get("retries") for t in j["tasks"]))
    graphs = sum(1 for j in jobs if any(t["depends_on"] for t in j["tasks"]))
    return check(item("retries", "A job retries failed tasks", retrying > 0, plural(retrying, "job") if retrying else "No retries set"),
                 item("graph", "A job has tasks that wait for each other", graphs > 0, plural(graphs, "job") if graphs else "No task graph yet"))


def _check_job_run() -> Check:
    ok = jobs_store.list_runs(None, None, ["success"], None, None, None, None, 1)
    return check(item("run", "A job run finished successfully", bool(ok), "At least one successful run" if ok else "No successful run yet"))


def _check_job_triggers() -> Check:
    jobs = _own_jobs()
    live = sum(1 for j in jobs if any(j.get(k) and not j[k].get("paused") for k in ("schedule", "continuous", "file_arrival")))
    return check(item("trigger", "A job starts on its own", live > 0, plural(live, "job") if live else "Every job is started by hand"))


def _check_job_notifications() -> Check:
    jobs = _own_jobs()
    told = sum(1 for j in jobs if (j.get("notifications") or {}).get("destinations"))
    return check(item("notify", "A job reports its result to a destination", told > 0, plural(told, "job") if told else "No job reports to a destination"))


# ------------------------------------------------------------------------------------------------------------------------------------ notifications


def _check_bell() -> Check:
    sent = [d for d in notify_store.list_deliveries(None, 200) if d["channel"] == "in_app" and d["ok"]]
    return check(item("bell", "The in-app bell has delivered a notification", bool(sent), "Delivered" if sent else "Nothing delivered yet"))


def _send_bell(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    if any(d["title"] == BELL_TITLE and d["channel"] == "in_app" and d["ok"] for d in notify_store.list_deliveries(ctx.pid, 200)):
        return ActionResult(changed=False, message="Already sent: look for the test notification under the bell.")
    results = notify_service.deliver(ctx.principal, "job.failed", BELL_TITLE, "The in-app bell works. You will see job and alert messages here.",
                                     "/settings/user/notifications", "test", ["in_app"])
    ok = all(r["ok"] for r in results)
    return ActionResult(ok=ok, changed=ok, message="Sent a test notification. Open the bell to see it." if ok else "The test notification could not be delivered.")


def _check_mail() -> Check:
    configured = notify_service.mail_server_status()["configured"]
    return check(item("mail", "A workspace mail server is set", configured, "Configured" if configured else "Not set yet"), needs_input=not configured,
                 note="" if configured else "Needs the address of an SMTP server from your mail provider.")


def _test_mail(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    url = params.get("url")
    if not isinstance(url, str) or not 1 <= len(url.strip()) <= 2000:
        raise StepError(422, "url must be a mail server address of 1 to 2000 characters")
    try:
        notify_service.validate_mail_server(url)
    except ValueError as e:
        return ActionResult(ok=False, changed=False, message=str(e))
    return ActionResult(changed=False, message="This looks like a valid mail server address. Save it on the notification settings page.")


def _check_destinations() -> Check:
    rows = destinations_store.list_all()
    tested = sum(1 for d in rows if d.get("last_status") == "ok")
    return check(item("destination", "A notification destination exists", bool(rows), plural(len(rows), "destination") if rows else "None yet"),
                 item("tested", "A destination test succeeded", tested > 0, plural(tested, "destination") + " tested" if tested else "Not tested yet"),
                 needs_input=not rows, note="" if rows else "Needs a webhook or chat address from Slack, Teams, email or a similar service.")


def _test_destination_url(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    url = params.get("url")
    if not isinstance(url, str) or not 1 <= len(url.strip()) <= 2000:
        raise StepError(422, "url must be a destination address of 1 to 2000 characters")
    try:
        info = notify_service.validate_apprise(url)
    except ValueError as e:
        return ActionResult(ok=False, changed=False, message=str(e))
    return ActionResult(changed=False, message=f"This is a valid {info['service']} destination. Add it on the destinations page.")


def _test_destination_send(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")  # the route that sends a test is admin only
    from app import notifier
    rows = destinations_store.list_all(with_url=True)
    name = params.get("name")
    if name is not None and not isinstance(name, str):
        raise StepError(422, "name must be text")
    target = next((d for d in rows if name is None or d["name"] == name), None)
    if target is None:
        raise StepError(404, "There is no destination to test yet.")
    ok, err = notifier.send(target["url"], "[Lakehouse Studio] Test notification", f"This is a test message for the destination {target['name']}.", "TEST")
    destinations_store.record_delivery(target["id"], ok, err)
    ctx.audit("destination.test", "destination", target["id"], target["name"], {"ok": ok, "via": "setup companion"}, outcome="success" if ok else "failed")
    return ActionResult(ok=ok, changed=False, message="The test message was delivered." if ok else "The test message failed. Check the address and try again.")



def _check_webhooks() -> Check:
    rows = webhooks.list_subscriptions()
    enabled = sum(1 for r in rows if r["enabled"])
    dead = sum(r["dead"] for r in rows)
    return check(item("subscription", "An outbound webhook is enabled", enabled > 0, plural(enabled, "enabled webhook") if enabled else "None yet"),
                 item("deliveries", "No delivery is stuck", dead == 0, "No dead letters" if dead == 0 else plural(dead, "dead letter")),
                 needs_input=not rows, note="" if rows else "Needs the address of a system that receives events.")


def _test_webhook(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")  # the webhook routes are admin only
    sub = next((r for r in webhooks.list_subscriptions() if r["enabled"]), None)
    if sub is None:
        raise StepError(404, "There is no enabled webhook to test yet.")
    try:
        result = webhooks.send_test(sub["id"], ctx.username)
    except webhooks.WebhookError as e:
        raise StepError(e.status, str(e)) from e
    ctx.audit("webhook.test", "webhook", sub["id"], sub["name"], {"ok": result["ok"], "status_code": result["status_code"], "via": "setup companion"},
              outcome="success" if result["ok"] else "failed")
    return ActionResult(ok=result["ok"], changed=False, message="The receiver accepted the test event." if result["ok"] else "The receiver did not accept the test event.")


# ------------------------------------------------------------------------------------------------------------------------------------ hosted apps


def _find_app() -> dict[str, Any] | None:
    return next((a for a in apps_store.list_all() if a["name"] == STARTER_APP), None)


def _check_apps() -> Check:
    n = len(apps_store.list_all())
    return check(item("app", "A hosted app exists", n > 0, plural(n, "app") if n else "No app yet"))


def _create_app(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("apps.create")  # hosted apps are code that runs on the server, behind their own permission
    existing = _find_app()
    if existing:
        return ActionResult(changed=False, message="Already created: your starter app is in Apps.", data={"app_id": existing["id"]})
    from app.apps.manager import AppError, manager
    try:
        app = manager.create(STARTER_APP, "streamlit_hello", kind=None, description="Created by the setup companion. A Hello world app, not started.",
                             created_by=ctx.username)
    except AppError as e:
        raise StepError(e.status, str(e)) from e
    ctx.audit("app.create", "app", app["id"], app["name"], {"template": app["template"], "git": False, "via": "setup companion"})
    return ActionResult(message="Created a Hello world app. Open it and press Start to run it.", data={"app_id": app["id"]})


def _undo_app(ctx: Ctx, params: dict[str, Any]) -> None:
    app = _find_app()
    if app:
        from app.apps.manager import manager
        manager.delete(app["id"])
        ml_store.delete_acl("app", app["id"])


def _check_app_run() -> Check:
    apps = apps_store.list_all()
    running = sum(1 for a in apps if a["status"] == "running")
    deployed = sum(1 for a in apps if any(d["status"] == "succeeded" for d in apps_store.list_deployments(a["id"])))
    return check(item("run", "An app has been deployed or is running", running + deployed > 0,
                      "Running or deployed" if running + deployed else ("Created, never started" if apps else "No app yet")))


# ------------------------------------------------------------------------------------------------------------------------------------ Delta Sharing and marketplace


def _check_provider() -> Check:
    shares = sharing_store.list_shares()
    with_tables = sum(1 for s in shares if s["tables"] > 0)
    granted = sum(1 for s in shares if s["recipients"] > 0)
    return check(item("share", "A share exists", bool(shares), plural(len(shares), "share") if shares else "No share yet"),
                 item("table", "A share holds a table", with_tables > 0, plural(with_tables, "share") + " with tables" if with_tables else "No tables shared yet"),
                 item("recipient", "A recipient can read a share", granted > 0, plural(granted, "share") + " granted" if granted else "No recipient has access"))


def _create_share(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("catalog.write")
    name = params.get("name", STARTER_SHARE)
    if not isinstance(name, str) or not SHARE_NAME.match(name.strip()):
        raise StepError(422, "name must use letters, digits, underscores and hyphens, up to 128 characters")
    name = name.strip()
    if sharing_store.share_by_name(name):
        return ActionResult(changed=False, message="Already created: this share exists.")
    try:
        share = sharing_store.create_share(name, "Created by the setup companion. Add tables and a recipient on the Delta Sharing page.", ctx.username)
    except sharing_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    ctx.audit("sharing.share.create", "share", share["id"], share["name"], {"via": "setup companion"})
    return ActionResult(message="Created an empty share. Add tables and a recipient on the Delta Sharing page.", data={"share_id": share["id"]})


def _undo_share(ctx: Ctx, params: dict[str, Any]) -> None:
    share = sharing_store.share_by_name(params.get("name", STARTER_SHARE).strip())
    if share:
        sharing_store.delete_share(share["id"])


def _check_consumer() -> Check:
    n = len(marketplace_store.list_providers())
    return check(item("provider", "A Delta Sharing provider is connected", n > 0, plural(n, "provider") if n else "None connected"),
                 note="" if n else "Try the local example or add a profile file from an organization that shares data with you.")


def _connect_demo(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("catalog.write")
    from app.sharing import example

    example.snapshot()  # verify the actual Delta table before registering the provider
    provider_id, changed = marketplace_store.connect_example(ctx.username)
    if changed:
        ctx.audit("marketplace.provider.add", "provider", provider_id, "Local Delta Sharing example",
                  {"endpoint": marketplace_store.EXAMPLE_ENDPOINT, "shares": 1})
    message = "Connected to the local Delta Sharing example." if changed else "Already connected to the local Delta Sharing example."
    return ActionResult(changed=changed, message=message, data={"provider_id": provider_id, "shares": 1})


def _undo_demo(ctx: Ctx, params: dict[str, Any]) -> None:
    for p in marketplace_store.list_providers():
        if p["endpoint"] == marketplace_store.EXAMPLE_ENDPOINT and p["added_by"] == ctx.username:
            marketplace_store.remove_provider(p["id"])


def _check_marketplace() -> Check:
    n = len(marketplace_store.list_installed())
    return check(item("installed", "A dataset or shared table is installed", n > 0, plural(n, "installed table") if n else "Nothing installed yet"))


# ------------------------------------------------------------------------------------------------------------------------------------ Git folders


def _check_git_repo() -> Check:
    n = len(git_store.list_repos())
    return check(item("repo", "A Git repository is cloned", n > 0, plural(n, "repository", "repositories") if n else "None cloned yet"))


def _check_git_credential() -> Check:
    n = len(git_store.list_credentials())
    return check(item("credential", "A Git credential is saved", n > 0, plural(n, "credential") if n else "None saved yet"))


def _check_git_triggers() -> Check:
    n = sum(1 for t in git_store.list_triggers() if t["enabled"])
    return check(item("trigger", "A push starts a job", n > 0, plural(n, "trigger") if n else "No push trigger yet"))


# ------------------------------------------------------------------------------------------------------------------------------------ steps

JOBS_DOC = Doc("jobs", "Jobs", "tasks")


def _link(id: str, label: str, href: str, description: str) -> Action:
    return Action(id=id, label=label, kind="link", href=href, description=description)


STEPS: tuple[Step, ...] = (
    Step(
        id="automation.first_job", phase="automation", title="Create a job",
        why="Jobs run SQL, notebooks, dbt and more without you pressing a button.",
        how=("Open Jobs and choose Create.", "Add a task and choose its type.", "Save the job."),
        check=_check_first_job, where=Where("/jobs", "nav:/jobs"),
        actions=(Action(id="create_starter_job", label="Create a starter job", kind="apply", run=_create_job, permissions=("sql.execute",), example={}, undo=_undo_job,
                        description="Creates 'Setup companion: starter job' with two SQL tasks that retry twice and run in order. It is not scheduled."),
                 _link("open_jobs", "Open jobs", "/jobs", "Opens the jobs list.")),
        permissions=("sql.execute", "code.execute", "admin.manage"), goals=("etl",), docs=(Doc("jobs", "The jobs list", "the-jobs-list"), JOBS_DOC), learn=("jobs",), minutes=3),
    Step(
        id="automation.job_resilience", phase="automation", title="Add retries and a task graph",
        why="Retries absorb short outages. A task graph makes a step wait for the one before it.",
        how=("Open your job.", "Set Retries on a task.", "Choose what each task Depends on.", "Save."),
        check=_check_job_resilience, where=Where("/jobs", "nav:/jobs"),
        actions=(_link("open_jobs", "Open jobs", "/jobs", "Opens the jobs list so you can edit a job."),),
        permissions=("sql.execute", "code.execute", "admin.manage"), goals=("etl",), depends_on=("automation.first_job",),
        docs=(Doc("jobs", "Retries", "retries"), JOBS_DOC), learn=("jobs",), minutes=3),
    Step(
        id="automation.job_run", phase="automation", title="Run a job to success",
        why="A green run shows the engine, your permissions and the job all work.",
        how=("Open your job.", "Press Run now.", "Open the run and read each task log."),
        check=_check_job_run, where=Where("/jobs", "nav:/jobs"),
        actions=(_link("open_jobs", "Open jobs", "/jobs", "Opens the jobs list. Press Run now on a job yourself."),),
        permissions=("sql.execute", "code.execute", "admin.manage"), goals=("etl",), depends_on=("automation.first_job",),
        docs=(Doc("jobs", "Runs", "runs"),), learn=("jobs",), minutes=2),
    Step(
        id="automation.job_triggers", phase="automation", title="Start jobs on a schedule or an event",
        why="Schedules, file arrival and continuous mode make jobs run on their own.",
        how=("Open your job.", "Open Triggers.", "Choose a schedule, file arrival or continuous.", "Save."),
        check=_check_job_triggers, where=Where("/jobs", "nav:/jobs"),
        actions=(_link("open_jobs", "Open jobs", "/jobs", "Opens the jobs list so you can add a trigger."),),
        permissions=("sql.execute", "code.execute", "admin.manage"), goals=("etl",), depends_on=("automation.first_job",), optional=True,
        docs=(Doc("jobs", "Triggers", "triggers"),), minutes=2),
    Step(
        id="automation.job_notifications", phase="automation", title="Tell someone when a job finishes",
        why="Job messages go to a chat or email destination so failures are not found by accident.",
        how=("Add a destination first.", "Open your job.", "Open Notifications.", "Pick the destination and the events."),
        check=_check_job_notifications, where=Where("/jobs", "nav:/jobs"),
        actions=(_link("open_jobs", "Open jobs", "/jobs", "Opens the jobs list so you can add job notifications."),),
        permissions=("sql.execute", "code.execute", "admin.manage"), goals=("etl",), depends_on=("automation.first_job",), optional=True,
        docs=(Doc("jobs", "Notifications", "notifications"),), minutes=2),
    Step(
        id="automation.notify_bell", phase="automation", title="Check the in-app bell",
        why="The bell is the default place for job, alert and ingestion messages.",
        how=("Press Send test.", "Open the bell in the top bar.", "Choose which events reach you under Settings, Notifications."),
        check=_check_bell, where=Where("/settings/user/notifications", None),
        actions=(Action(id="send_test_notification", label="Send a test notification", kind="apply", run=_send_bell, example={},
                        description="Sends a test message to you on the in-app channel only."),
                 _link("open_notification_settings", "Open my notification settings", "/settings/user/notifications", "Choose events and channels.")),
        docs=(Doc("getting-started", "Find your way around", "find-your-way-around"),), minutes=1),
    Step(
        id="automation.notify_email", phase="automation", title="Connect a mail server",
        why="Email delivery needs one workspace mail server. Without it, email channels fail quietly.",
        how=("Get SMTP details from your mail provider.", "Open the notification settings page.", "Paste the mail server address and save.", "Send yourself a test email."),
        check=_check_mail, where=Where("/settings/workspace/notifications", None),
        actions=(Action(id="test_mail_server", label="Check a mail server address", kind="test", run=_test_mail, writes=False, external=True,
                        fields=(Field("url", "Mail server address", "text", required=True, help="For example mailtos://user:app-password@smtp.example.com:587"),),
                        description="Checks the address is a valid email URL and a host this server may reach. Nothing is saved and nothing is sent."),
                 _link("open_mail_settings", "Open notification settings", "/settings/workspace/notifications", "Save the mail server here.")),
        permissions=("admin.manage",), external=True, optional=True, minutes=5),
    Step(
        id="automation.destinations", phase="automation", title="Add a notification destination",
        why="Destinations such as Slack, Teams or a webhook let alerts and jobs reach people outside the app.",
        how=("Copy a webhook or chat address from your service.", "Open Notification destinations.", "Add it with a clear name.", "Press Test."),
        check=_check_destinations, where=Where("/settings/workspace/notifications/notification-destinations", None),
        actions=(Action(id="validate_destination", label="Check a destination address", kind="test", run=_test_destination_url, writes=False, external=True,
                        fields=(Field("url", "Destination address", "text", required=True, help="An Apprise address such as slack://... or mailtos://..."),),
                        description="Checks the address is valid and a host this server may reach. Nothing is saved and nothing is sent."),
                 Action(id="send_destination_test", label="Send a test message", kind="test", run=_test_destination_send, writes=False, external=True,
                        permissions=("admin.manage",), fields=(Field("name", "Destination name", "text", help="Leave empty to test the first one."),),
                        description="Sends one short test message to a saved destination and records the result."),
                 _link("open_destinations", "Open destinations", "/settings/workspace/notifications/notification-destinations", "Add and manage destinations.")),
        permissions=("admin.manage",), external=True, optional=True, minutes=4),
    Step(
        id="automation.webhooks", phase="automation", title="Send events to other systems",
        why="Outbound webhooks push audit and platform events to your tools with a signature you can verify.",
        how=("Open Webhooks.", "Add the receiving address and choose the events.", "Keep the signing secret safe.", "Press Test."),
        check=_check_webhooks, where=Where("/settings/webhooks", None),
        actions=(Action(id="send_webhook_test", label="Send a test event", kind="test", run=_test_webhook, writes=False, external=True, permissions=("admin.manage",),
                        description="Sends one signed test event to the first enabled webhook and reports whether the receiver accepted it."),
                 _link("open_webhooks", "Open webhooks", "/settings/webhooks", "Add and manage outbound webhooks.")),
        permissions=("admin.manage",), external=True, optional=True, minutes=4),
    Step(
        id="automation.apps", phase="automation", title="Create a hosted app",
        why="Hosted apps give your team small Streamlit, Flask or FastAPI tools that sit next to the data.",
        how=("Open Apps and choose Create.", "Pick a template.", "Give the app a name.", "Open it."),
        check=_check_apps, where=Where("/apps", "nav:/apps"),
        actions=(Action(id="create_starter_app", label="Create a Hello world app", kind="apply", run=_create_app, permissions=("apps.create",), example={}, undo=_undo_app,
                        description="Creates 'Setup companion hello app' from the Hello world template. It is not started."),
                 _link("open_apps", "Open apps", "/apps", "Opens the apps list.")),
        permissions=("apps.create",), goals=("apps",), docs=(Doc("concepts", "Workspace and environment", "workspace-and-environment"),), minutes=3),
    Step(
        id="automation.apps_run", phase="automation", title="Start or deploy an app",
        why="An app only helps once it runs. Starting it shows its logs and its address.",
        how=("Open your app.", "Press Start, or Deploy for an app from Git.", "Open the app and read the log if it stops."),
        check=_check_app_run, where=Where("/apps", "nav:/apps"),
        actions=(_link("open_apps", "Open apps", "/apps", "Opens the apps list. Starting an app runs code, so you press Start yourself."),),
        permissions=("apps.create",), goals=("apps",), depends_on=("automation.apps",), minutes=2),
    Step(
        id="automation.sharing_provider", phase="automation", title="Share tables with Delta Sharing",
        why="Delta Sharing lets people outside this workspace read chosen tables with their own token.",
        how=("Open Delta Sharing under Catalog.", "Create a share.", "Add tables to it.", "Create a recipient and grant the share.", "Send the recipient their profile."),
        check=_check_provider, where=Where("/catalog/sharing", None),
        actions=(Action(id="create_share", label="Create a share", kind="form", run=_create_share, permissions=("catalog.write",),
                        fields=(Field("name", "Share name", "text", default=STARTER_SHARE, help="Letters, digits, underscores and hyphens."),),
                        example={"name": STARTER_SHARE}, undo=_undo_share, description="Creates an empty share. Tables and recipients are added on the Delta Sharing page, because a recipient token is shown once."),
                 _link("open_sharing", "Open Delta Sharing", "/catalog/sharing", "Add tables and recipients.")),
        permissions=("catalog.write",), goals=("sharing",), docs=(Doc("catalog", "Delta Sharing", "delta-sharing"),), minutes=5),
    Step(
        id="automation.sharing_consumer", phase="automation", title="Connect to a Delta Sharing provider",
        why="A connected provider lets you read data another organization shares with you.",
        how=("Connect the local example, or get a profile file from your provider.", "Open Connected providers in the marketplace.",
             "If you have a profile, add it here.", "Choose the provider and browse its shared tables."),
        check=_check_consumer, where=Where("/marketplace/consumer/connected-providers", None),
        actions=(Action(id="connect_demo_provider", label="Connect the local example provider", kind="apply", run=_connect_demo, permissions=("catalog.write",),
                        example={}, undo=_undo_demo, description="Adds a sample products table you can preview and install in the marketplace without internet access."),
                 _link("open_providers", "Open connected providers", "/marketplace/consumer/connected-providers", "Add a provider with a profile file.")),
        permissions=("catalog.write",), goals=("sharing",), docs=(Doc("catalog", "Delta Sharing", "delta-sharing"),), minutes=3),
    Step(
        id="automation.marketplace", phase="automation", title="Install a dataset from the marketplace",
        why="The marketplace copies open datasets and shared tables into your warehouse so you can query them.",
        how=("Open the marketplace.", "Pick a dataset or a shared table.", "Press Install and choose a schema and table name.", "Query it in the SQL editor."),
        check=_check_marketplace, where=Where("/marketplace", None),
        actions=(_link("open_marketplace", "Open the marketplace", "/marketplace", "Pick a dataset to install."),),
        permissions=WRITE, goals=("sharing",), optional=True, docs=(Doc("catalog", "Delta Sharing", "delta-sharing"),), minutes=3),
    Step(
        id="automation.git_repo", phase="automation", title="Clone a Git repository",
        why="Git folders keep notebooks and SQL files in version control and let jobs run code straight from a repository.",
        how=("Open Workspace, then Git folders.", "Choose Add Git folder.", "Paste the repository address and pick a credential if it is private.", "Open the folder."),
        check=_check_git_repo, where=Where("/workspace/repos", None),
        actions=(_link("open_repos", "Open Git folders", "/workspace/repos", "Cloning reaches your Git host, so you do it on the page."),),
        permissions=WRITE, optional=True, docs=(Doc("jobs", "Compute for tasks", "compute-for-tasks"),), minutes=3),
    Step(
        id="automation.git_credential", phase="automation", title="Save a Git credential",
        why="Private repositories need a token or an SSH key. Saved credentials keep it out of the repository address.",
        how=("Create a token on your Git host.", "Open Git folders, then Credentials.", "Save it with a clear name.", "Choose whether others may use it."),
        check=_check_git_credential, where=Where("/workspace/repos", None),
        actions=(_link("open_repos", "Open Git folders", "/workspace/repos", "Credentials are secrets, so you enter them on the page."),),
        permissions=WRITE, external=True, optional=True, depends_on=(), minutes=3),
    Step(
        id="automation.git_triggers", phase="automation", title="Start a job on every push",
        why="A push trigger runs a job when someone pushes to a branch, for example to test or deploy.",
        how=("Clone the repository first.", "Open the job.", "Open Triggers and choose Git push.", "Choose the repository and branches."),
        check=_check_git_triggers, where=Where("/jobs", "nav:/jobs"),
        actions=(_link("open_jobs", "Open jobs", "/jobs", "Opens the jobs list so you can add a Git push trigger."),),
        permissions=("sql.execute", "code.execute", "admin.manage"), goals=("etl",), optional=True, depends_on=("automation.first_job",),
        docs=(Doc("jobs", "Triggers", "triggers"),), minutes=3),
)
