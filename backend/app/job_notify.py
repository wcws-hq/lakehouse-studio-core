# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Job run notifications through the workspace notification destinations (Apprise URLs, see stores/destinations.py).

A job's `notifications` setting lists destination ids with the events each one wants (start, success, failure).
Delivery reuses `notifier.send`, so URLs never leave the backend, and records the outcome on the destination.
"""
import logging
import threading
from typing import Any

from app import notifier
from app.auth import config as auth_config
from app.stores import destinations
from app.stores import jobs as store

log = logging.getLogger("uvicorn.error")

EVENTS = ("start", "success", "failure")


def event_for(status: str, notifications: dict[str, Any]) -> str | None:
    """The event a finished run raises, or None when its notifications are muted."""
    if status == "success":
        return "success"
    if status == "failed":
        return "failure"
    if status == "cancelled":
        return None if notifications.get("mute_canceled") else "failure"
    if status == "skipped":
        return None if notifications.get("mute_skipped") else "failure"
    return None


def _message(job: dict[str, Any], run: dict[str, Any], event: str) -> tuple[str, str, str]:
    name, rid = job["name"], run["id"]
    status = {"start": "started", "success": "succeeded", "failure": run["status"] if run["status"] != "failed" else "failed"}[event]
    title = f"[Lakehouse Studio] Job {name}: run #{rid} {status}"
    lines = [f"Job: {name} (id {job['id']})", f"Run: #{rid}", f"Status: {run['status']}", f"Trigger: {run['trigger']}"]
    if run.get("start_time") and run.get("end_time"):
        lines.append(f"Duration: {(run['end_time'] - run['start_time']) / 1000:.1f}s")
    if run.get("error"):
        lines.append(f"Error: {run['error']}")
    lines.append(f"{auth_config.frontend_url()}/jobs/{job['id']}/runs/{rid}")
    return title, "\n".join(lines), {"start": "INFO", "success": "INFO", "failure": "ERROR"}[event]


def _deliver(job: dict[str, Any], run: dict[str, Any], event: str) -> None:
    title, body, kind = _message(job, run, event)
    for item in (job.get("notifications") or {}).get("destinations", []):
        if event not in item["events"]:
            continue
        try:
            dest = destinations.get(item["destination_id"], with_url=True)
        except destinations.NotFound:
            log.warning("job %s: notification destination %s no longer exists", job["id"], item["destination_id"])
            continue
        ok, err = notifier.send(dest["url"], title, body, kind)
        destinations.record_delivery(dest["id"], ok, err)
        if not ok:
            log.warning("job %s: notification to %s failed: %s", job["id"], dest["name"], err)


def notify(job_id: int, run_id: int, event: str) -> None:
    """Fire and forget: slow SMTP or webhook endpoints must never delay a run."""
    job, run = store.get_job(job_id), store.get_run(run_id)
    if job is None or run is None or not (job.get("notifications") or {}).get("destinations"):
        return
    threading.Thread(target=_deliver, args=(job, run, event), daemon=True, name="job-notify").start()


def send_test(job: dict[str, Any], destination_id: str) -> tuple[bool, str | None]:
    dest = destinations.get(destination_id, with_url=True)
    ok, err = notifier.send(dest["url"], f"[Lakehouse Studio] Test notification for job {job['name']}",
                            f"This is a test message for job {job['name']} (id {job['id']}).\n{auth_config.frontend_url()}/jobs/{job['id']}", "TEST")
    destinations.record_delivery(destination_id, ok, err)
    return ok, err
