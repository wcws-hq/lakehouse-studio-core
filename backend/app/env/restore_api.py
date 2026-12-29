# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Control-plane routes for restoring a backup (served by the proxy, included by `control_api.py` before the generic `/{slug}/{action}` route):

    POST /api/environments/restore-from-backup     restore into a NEW environment (account admin, and admin.manage in the source environment)
    POST /api/environments/{slug}/restore-backup   restore IN PLACE (admin.manage in that environment, typed confirmation of its name)
    GET  /api/environments/restore-jobs/{id}       progress of either (the person who started it, account admins, admin.manage in the source)

Both start a background job and answer 202 with the job record; the work is in `app/ops/restore.py`. Backups are read from the source environment's
folder in the control directory; the backup list itself is an instance route (`/api/backups`).
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.account import access
from app.account.deps import account_admin
from app.env import provision
from app.ops import backups, restore
from app.routers.settings import current_principal
from app.stores import account as account_store
from app.stores import environments as control

control_router = APIRouter(tags=["restore"])


def _api():
    from app.env import control_api  # local: control_api includes this router, so it cannot be imported at module level
    return control_api


class RestoreNewBody(BaseModel):
    source_environment: str
    backup_id: str
    new_name: str
    new_slug: str | None = None
    passphrase: str | None = Field(default=None, max_length=256)
    color: str = "gray"
    run_schedulers: bool = True


class RestoreInPlaceBody(BaseModel):
    backup_id: str
    passphrase: str | None = Field(default=None, max_length=256)
    confirm: str | None = None


async def _preflight(source: str, backup_id: str, passphrase: str | None) -> dict[str, Any]:
    if account_store.is_suspended(source):
        raise HTTPException(status_code=409, detail=f"{control.get_env(source)['name']} is suspended by an account admin. Resume it from the account console first.")
    try:
        return await run_in_threadpool(restore.preflight, source, backup_id, passphrase or None)
    except backups.BackupError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


@control_router.post("/api/environments/restore-from-backup", status_code=202)
async def restore_into_new_environment(body: RestoreNewBody, principal: dict[str, Any] = Depends(account_admin)):
    api = _api()
    source = api.env_admin(body.source_environment, principal)
    slug = body.new_slug or provision.slugify(body.new_name)
    control.validate_slug(slug)
    control.validate_name(body.new_name)
    if body.color not in control.COLORS:
        raise HTTPException(status_code=422, detail=f"color must be one of {', '.join(control.COLORS)}")
    if control.find_env(slug):
        raise HTTPException(status_code=409, detail=f"an environment with slug '{slug}' already exists")
    manifest = await _preflight(source["slug"], body.backup_id, body.passphrase)
    create = provision.CreateBody(name=body.new_name.strip(), slug=slug, color=body.color, run_schedulers=body.run_schedulers, template="empty")
    restore.claim(slug)
    try:
        job = restore.new_job("new-environment", environment=slug, source_environment=source["slug"], backup_id=manifest["id"], actor=principal["username"])
        restore.spawn(restore.run_new(api.manager, job, source["slug"], manifest, create, body.passphrase or None, principal["username"]))
    except BaseException:
        restore.release(slug)
        raise
    return job


@control_router.post("/api/environments/{slug}/restore-backup", status_code=202)
async def restore_in_place(slug: str, body: RestoreInPlaceBody, principal: dict[str, Any] = Depends(current_principal)):
    api = _api()
    env = api.env_admin(slug, principal)
    provision.typed_confirmation(env, body.confirm, "Restoring")
    manifest = await _preflight(slug, body.backup_id, body.passphrase)
    if await run_in_threadpool(backups.running, slug):
        raise HTTPException(status_code=409, detail="A backup of this environment is running. Wait for it to finish, then restore.")
    restore.claim(slug)
    try:
        job = restore.new_job("in-place", environment=slug, source_environment=slug, backup_id=manifest["id"], actor=principal["username"])
        restore.spawn(restore.run_in_place(api.manager, job, env, manifest, body.passphrase or None, principal["username"]))
    except BaseException:
        restore.release(slug)
        raise
    return job


@control_router.get("/api/environments/restore-jobs/{job_id}")
async def restore_job(job_id: str, principal: dict[str, Any] = Depends(current_principal)):
    job = restore.get_job(job_id)
    if job["actor"] != principal["username"] and not access.is_account_admin(principal):
        source = control.find_env(job["source_environment"])
        if source is None or "admin.manage" not in _api().permissions_in(principal, source["slug"]):
            raise HTTPException(status_code=403, detail="You did not start this restore and do not administer its environment.")
    return job
