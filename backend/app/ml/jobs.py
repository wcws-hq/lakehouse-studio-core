# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Background jobs for work that outlasts a request (training, materialization). State is kept in ml.sqlite so the UI can keep polling across API restarts."""
import threading
import time
import uuid
from typing import Any, Callable

from fastapi import HTTPException

from app import diagnostics, workers
from app.auth import rbac
from app.governance.context import thread_target
from app.stores import ml as store

_jobs: dict[str, "Job"] = {}
_lock = threading.Lock()
_swept = False


class Job:
    def __init__(self, kind: str, label: str, owner: str):
        self.id = uuid.uuid4().hex[:12]
        self.owner = owner
        self.kind = kind
        self.label = label
        self.status = "running"
        self.error: str | None = None
        self.result: dict[str, Any] | None = None
        self.started = int(time.time() * 1000)
        self.finished: int | None = None
        self._log: list[str] = []

    def log(self, line: str) -> None:
        self._log.append(line.rstrip("\n"))
        del self._log[:-2000]
        store.save_job(self.as_dict())

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "label": self.label, "status": self.status, "error": self.error, "result": self.result, "owner": self.owner,
                "started_at": self.started, "finished_at": self.finished, "log": "\n".join(self._log)}


def start(kind: str, label: str, owner: str, fn: Callable[[Job], dict[str, Any] | None]) -> Job:
    global _swept
    with _lock:
        if not _swept and workers.is_primary():  # a front must not fail the jobs the primary is running
            store.interrupt_running_jobs()
            _swept = True
    job = Job(kind, label, owner)
    store.save_job(job.as_dict())

    def run() -> None:
        try:
            job.result = fn(job)
            job.status = "succeeded"
            diagnostics.succeeded("ml.job", f"ml-job:{kind}")
        except Exception as e:  # noqa: BLE001 - reported to the UI as the job error
            job.error = str(e) or type(e).__name__
            diagnostics.capture("background", f"ML {kind} job failed ({type(e).__name__})", source="ml.job", group=f"ml-job:{kind}", context={"job_id": job.id, "kind": kind})  # the error text can hold training output
            job.status = "failed"
        finally:
            job.finished = int(time.time() * 1000)
            store.save_job(job.as_dict())

    _jobs[job.id] = job
    # a bare Thread starts with an empty context and would run as the workspace owner: keep the requester, so data policies apply to what the job reads
    threading.Thread(target=thread_target(run), name=f"ml-job-{job.id}", daemon=True).start()
    return job


def get(job_id: str) -> dict[str, Any] | None:
    live = _jobs.get(job_id)
    return live.as_dict() if live else store.get_job(job_id)


def get_for(job_id: str, principal: dict[str, Any]) -> dict[str, Any]:
    """The job, for the person who started it, workspace administrators and audit.read holders (its log holds table names and training output). Anyone else gets the
    answer a job that does not exist gets."""
    job = get(job_id)
    if job is None or not (job.get("owner") == principal["username"] or rbac.has_any(principal["id"], "admin.manage", "audit.read")):
        raise HTTPException(status_code=404, detail="Job not found")
    return job
