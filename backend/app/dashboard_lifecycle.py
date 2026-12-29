# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Moving a dashboard into the workspace Trash, taking it out again, and removing it for good.

Databricks keeps what is in the Trash for 30 days (docs.databricks.com/gcp/en/dashboards/manage, "Delete a dashboard"). Here a dashboard in the Trash is hidden
from lists, search, Home and Recents and cannot be opened, edited, published, refreshed or embedded. Its refresh schedules (jobs tagged `dashboard-subscription`)
are paused, not deleted, and the ids of the ones that were running are kept on the dashboard so a restore resumes exactly those. Removing it for good (from the
Trash, `Empty Trash` or the 30 day sweep in `ops/trash_retention.py`) also removes its schedules, viewer lists and access list.
Errors are plain builtins: LookupError (404).
"""
import threading
from typing import Any

from app.stores import dashboards as store
from app.stores import jobs as jobs_store
from app.stores import ml as ml_store
from app.stores import notify as notify_store
from app.stores import workspace

SCHEDULE_KIND = "dashboard-subscription"
ACL_KIND = "dashboard"
# A schedule's config (its subscriber list) is read, changed and written back, and the schedule count is checked before a create: one lock keeps two requests
# (and a trash or restore) from losing each other's change.
SCHEDULE_LOCK = threading.Lock()


def schedule_jobs(dash_id: str | None = None) -> list[dict[str, Any]]:
    """The refresh schedules of one dashboard (all dashboards without `dash_id`)."""
    return [j for j in jobs_store.list_jobs() if j["tags"].get("kind") == SCHEDULE_KIND and (dash_id is None or j["tags"].get("dashboard_id") == dash_id)]


def remove_schedule_job(job: dict[str, Any]) -> None:
    """Deletes a schedule and asks its running refreshes to stop."""
    from app.routers import jobs  # lazy: the jobs router is a much larger module that must not load at import time here
    for run_id in jobs_store.run_ids_by_status(jobs_store.ACTIVE_RUN):
        run = jobs_store.get_run(run_id)
        if run and run["job_id"] == job["id"]:
            jobs.request_cancel(run_id)
    jobs_store.delete_job(job["id"])


def _set_paused(job: dict[str, Any], paused: bool) -> None:
    """Pauses a schedule (no next run) or resumes it (next run from now). Saying the same thing twice changes nothing."""
    from app.routers.jobs import next_fire  # lazy, as above
    sched = job["schedule"]
    if sched is None or sched["paused"] == paused:
        return
    sched = {**sched, "paused": paused}
    jobs_store.update_job(job["id"], {**job, "schedule": sched, "next_run_at": None if paused else next_fire(sched, jobs_store.now_ms())})


def trash(dash_id: str, by: str) -> dict[str, Any]:
    """Moves a live dashboard to the Trash and pauses the schedules that were running. One already in the Trash (or gone) is a LookupError."""
    with SCHEDULE_LOCK:
        store.summary(dash_id)
        running = [j for j in schedule_jobs(dash_id) if j["schedule"] and not j["schedule"]["paused"]]
        out = store.trash(dash_id, by, [j["id"] for j in running])  # recorded first: a crash before the pauses below leaves a record the restore can use
        for job in running:
            _set_paused(job, True)
        return out


def restore(dash_id: str) -> dict[str, Any]:
    """Takes a dashboard out of the Trash and resumes the schedules the trash paused (one the person had paused themselves stays paused)."""
    with SCHEDULE_LOCK:
        out, paused_ids = store.restore(dash_id)
        for job_id in paused_ids:
            job = jobs_store.get_job(job_id)
            if job is not None and job["tags"].get("kind") == SCHEDULE_KIND and job["tags"].get("dashboard_id") == dash_id:
                _set_paused(job, False)
        return out


def purge(dash_id: str) -> None:
    """Removes a dashboard for good with its schedules, viewer lists, access list and the folder it was filed in. Gone already is a LookupError."""
    with SCHEDULE_LOCK:
        store.summary(dash_id, trashed=True)
        for job in schedule_jobs(dash_id):
            remove_schedule_job(job)
        store.delete(dash_id)
    notify_store.delete_viewers(dash_id)
    ml_store.delete_acl(ACL_KIND, dash_id)
    workspace.unplace(ACL_KIND, dash_id)
