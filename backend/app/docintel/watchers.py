# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Folder watchers: event-driven ingestion with the platform's own file-arrival trigger.

A watcher is an ordinary job (tag `docintel_project`) that has one task of type `docintel` and a file-arrival trigger on the real directory of a volume
folder. The jobs scheduler (`app.routers.jobs`) notices new files, waits for the folder to be quiet for `wait_seconds`, and starts the job; the task
(`app.docintel.jobtask`) then processes the folder with `skip_processed`, so only the new files are processed. Nothing here polls or keeps state: the job shows
up on the Jobs page with its runs and logs, and deleting the watcher deletes the job.

Creating one needs `docintel.manage` on the project (checked by `service.create_watcher`), because it makes a job that processes documents on its own.
"""
from typing import Any

from pydantic import ValidationError

from app.docintel import jobtask
from app.docintel.errors import DocIntelError
from app.stores import docintel as store
from app.stores import jobs as jobs_store

TAG = "docintel_project"
TASK_KEY = "process"


def _is_watcher(job: dict[str, Any]) -> bool:
    return any(t["type"] == "docintel" for t in job["tasks"])


def _of_project(project_id: str) -> list[dict[str, Any]]:
    return [j for j in jobs_store.list_jobs() if j["tags"].get(TAG) == project_id and _is_watcher(j)]


def _view(job: dict[str, Any]) -> dict[str, Any]:
    task = next(t for t in job["tasks"] if t["type"] == "docintel")["config"]
    fa = job["file_arrival"] or {}
    state = job["trigger_state"] or {}
    return {"job_id": job["id"], "name": job["name"], "project_id": job["tags"].get(TAG), "path": task["path"], "pattern": task["pattern"], "recursive": task["recursive"],
            "skip_processed": task["skip_processed"], "wait_seconds": fa.get("wait_seconds", 0), "paused": bool(fa.get("paused")), "owner": job["owner"],
            "created_at": job["created_at"], "last_check": state.get("last_check"), "last_fired": state.get("last_fired"), "last_files": state.get("last_files") or [],
            "last_error": state.get("last_error"), "last_run": jobs_store.latest_run(job["id"])}


def create_watcher(project_id: str, path: str, pattern: str, recursive: bool, wait_seconds: int, options: dict[str, Any], user: str) -> dict[str, Any]:
    """Creates the job `Document Intelligence: <project> <folder>` with the task and the file-arrival trigger, owned by `user`, and returns its description.
    Files that are in the folder now do not fire it; only files that arrive after this call do. Raises `invalid_input` for a folder that does not exist
    or cannot be watched, and `conflict` when the folder is already watched for this project."""
    from fastapi import HTTPException

    from app.docintel.parse import inputs
    from app.routers import jobs as jobs_router

    project = store.get_project(project_id)
    if not project:
        raise DocIntelError("not_found", f"Project {project_id} does not exist")
    _, folder = inputs.resolve_volume_path(path)
    if not folder.is_dir():
        raise DocIntelError("invalid_input", "A watcher needs a folder in a volume, not a file")
    for other in _of_project(project_id):
        if (other["file_arrival"] or {}).get("path") == str(folder):
            raise DocIntelError("conflict", f"This folder is already watched by the job '{other['name']}'", details={"job_id": other["id"]})
    try:
        config = jobtask.validate_task_config({"project_id": project_id, "path": path, "pattern": pattern, "recursive": recursive, "skip_processed": True, "options": options})
        body = jobs_router.JobIn(
            name=f"Document Intelligence: {project['name']} {path.strip().rstrip('/')}"[:200],
            description=f"Processes new files in {path.strip()} through the Document Intelligence project '{project['name']}'.",
            tasks=[jobs_router.TaskIn(task_key=TASK_KEY, type="docintel", description="Process new files", config=config)],
            file_arrival=jobs_router.FileArrivalIn(path=str(folder), wait_seconds=wait_seconds), tags={TAG: project_id})
        data = jobs_router._normalize(body)  # noqa: SLF001 - the same normalization POST /api/jobs applies
    except ValueError as e:
        raise DocIntelError("invalid_input", str(e)) from e
    except ValidationError as e:
        raise DocIntelError("invalid_input", jobtask.first_error(e)) from e
    except HTTPException as e:
        raise DocIntelError("invalid_input", str(e.detail)) from e
    return _view(jobs_store.create_job({**data, "owner": user}))


def list_watchers(project_id: str) -> list[dict[str, Any]]:
    return [_view(j) for j in _of_project(project_id)]


def delete_watcher(project_id: str, job_id: int) -> None:
    """Deletes the watcher job of this project. A run in progress must be cancelled first."""
    from app.routers import jobs as jobs_router

    job = jobs_store.get_job(job_id)
    if job is None or job["tags"].get(TAG) != project_id or not _is_watcher(job):
        raise DocIntelError("not_found", f"Project {project_id} has no watcher with job id {job_id}")
    if jobs_store.count_active_runs(job_id):
        raise DocIntelError("conflict", "The watcher is processing files right now. Cancel its run on the Jobs page first.")
    jobs_store.delete_job(job_id)
    jobs_router._FILE_WATCH.pop(job_id, None)  # noqa: SLF001 - the scheduler's in-memory state for this job
