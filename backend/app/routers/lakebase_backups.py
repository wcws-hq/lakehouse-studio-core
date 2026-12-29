# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL backups and recovery (`/api/lakebase/{instance}/backups/...`): pgBackRest settings, WAL archiving, backups, history, verify, expire and restore.

Reads of statuses and lists need a signed-in user; settings (repository, schedule, which secrets are stored), check output and everything that changes
something need `engines.manage`. Secrets are write-only: a request carries them, a response only says whether one is stored. The logic is in
`app/lakebase/backrest.py` (backups, archiving, scheduler) and `restore.py` (restore jobs).
"""
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from app import pagination as pg
from app.lakebase import backrest, deps, instances, restore, tools
from app.lakebase.errors import LakebaseError
from app.lakebase.instances import Instance
from app.pagination_routes import paged

router = APIRouter(prefix="/api/lakebase", tags=["lakebase"])

SecretName = Literal["cipher", "s3_key", "s3_key_secret", "s3_token", "azure_key", "gcs_key", "sftp_private_key", "sftp_passphrase"]
SecretValue = Annotated[str, Field(max_length=backrest.SECRET_MAX)]
SHORT = Field(default=None, max_length=255)
KEY = Field(default=None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")  # a client-chosen request key (a UUID works)


class RepoIn(BaseModel):
    type: Literal["posix", "s3", "azure", "gcs", "sftp"]
    path: str | None = Field(default=None, max_length=1024)
    bucket: str | None = SHORT
    container: str | None = SHORT
    account: str | None = SHORT
    endpoint: str | None = SHORT
    region: str | None = SHORT
    host: str | None = SHORT
    user: str | None = SHORT
    host_fingerprint: str | None = Field(default=None, max_length=128)
    port: int | None = Field(default=None, ge=1, le=65535)
    uri_style: Literal["host", "path"] | None = None
    verify_tls: bool | None = None


class RetentionIn(BaseModel):
    full: int = Field(ge=backrest.RETENTION_LIMITS["full"][0], le=backrest.RETENTION_LIMITS["full"][1])
    diff: int = Field(ge=backrest.RETENTION_LIMITS["diff"][0], le=backrest.RETENTION_LIMITS["diff"][1])
    archive: int = Field(ge=backrest.RETENTION_LIMITS["archive"][0], le=backrest.RETENTION_LIMITS["archive"][1])


class ScheduleIn(BaseModel):
    enabled: bool
    time_utc: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    full_weekday: int = Field(ge=0, le=6)
    diff_daily: bool
    incr_every_hours: int = Field(ge=0, le=24)


class SettingsIn(BaseModel):
    repo: RepoIn | None = None
    encrypted: bool | None = None
    retention: RetentionIn | None = None
    schedule: ScheduleIn | None = None
    archive_timeout_seconds: int | None = Field(default=None, ge=backrest.MIN_ARCHIVE_TIMEOUT_SECONDS, le=backrest.MAX_ARCHIVE_TIMEOUT_SECONDS)
    secrets: dict[SecretName, SecretValue] | None = None  # an empty value leaves the stored secret as it is


class ArchivingIn(BaseModel):
    restart: bool = False


class RunIn(BaseModel):
    type: Literal["full", "diff", "incr"]
    request_key: str | None = KEY


class ExpireIn(BaseModel):
    full: int | None = Field(default=None, ge=backrest.RETENTION_LIMITS["full"][0], le=backrest.RETENTION_LIMITS["full"][1])
    diff: int | None = Field(default=None, ge=backrest.RETENTION_LIMITS["diff"][0], le=backrest.RETENTION_LIMITS["diff"][1])
    confirm: bool = False


class RestoreIn(BaseModel):
    mode: Literal["new_instance", "in_place"] = "new_instance"
    target_type: Literal["time", "backup", "latest"] = "latest"
    target: str | None = Field(default=None, max_length=64)  # an ISO time in UTC (target_type time) or a backup label (target_type backup)
    name: str | None = Field(default=None, max_length=60)  # the new instance's name without the `postgres-` prefix (mode new_instance)
    confirm: str | None = Field(default=None, max_length=80)  # the instance id, typed (mode in_place)
    request_key: str | None = KEY


def _managed(inst: Instance) -> None:
    instances.require_managed(inst, "Backups and recovery")


def _repo_types() -> list[dict[str, Any]]:
    return [{"type": t, "fields": list(backrest.REPO_FIELDS[t]), "required_fields": list(backrest.REQUIRED_FIELDS[t]), "secrets": list(backrest.REPO_SECRETS[t]),
             "required_secrets": list(backrest.REQUIRED_SECRETS[t]), "verified": backrest.VERIFIED.get(t, False)} for t in backrest.REPO_TYPES]


def settings_view(inst: Instance) -> dict[str, Any]:
    st = backrest.settings(inst)
    return {"repo": backrest.repo_view(inst, st["repo"]), "encrypted": st["encrypted"], "retention": st["retention"], "schedule": backrest.schedule_view(inst, st),
            "archive_timeout_seconds": st["archive_timeout_seconds"], "secrets": backrest.secret_status(inst, st), "repo_types": _repo_types(),
            "limits": {"retention": backrest.RETENTION_LIMITS, "archive_timeout_seconds": [backrest.MIN_ARCHIVE_TIMEOUT_SECONDS, backrest.MAX_ARCHIVE_TIMEOUT_SECONDS],
                       "min_passphrase": backrest.MIN_PASSPHRASE}}


# ------------------------------------------------------------------------------------------------------------------------------- reads

@router.get("/{instance}/backups/summary")
def summary(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """A small status for the overview page. Never starts pgBackRest."""
    return backrest.summary(inst)


@router.get("/{instance}/backups/status")
def status(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """Everything the Backups tab shows at the top: the tool, archiving, the last backups, the schedule and any running backup or restore. `state` is one of
    tool_missing, stopped, not_enabled, failing, ok."""
    _managed(inst)
    tool = backrest.tool_state()
    ready = backrest.stanza_ready(inst)
    running = inst.engine.health()["status"] == "ready"
    stats = backrest.observe_archive(inst) if ready else None
    st = backrest.settings(inst)
    runs = backrest.last_runs(inst) if ready else {"ok": None, "failed": None}
    last_ok = runs["ok"]["finished_at"] if runs["ok"] else None
    state = ("tool_missing" if not tool["found"] else "not_enabled" if not ready else "stopped" if not running else "failing" if stats and stats["failing"] else "ok")
    jobs = restore.list_jobs(inst, limit=1, offset=0)["items"]
    return {
        "instance": inst.id, "state": state, "tool": tool, "message": tools.missing_message(backrest.TOOL) if not tool["found"] else None, "running": running,
        "archiving": {"configured": ready, "active": bool(stats and stats["archive_mode"] == "on"), "failing": bool(stats and stats["failing"]),
                      "failing_for_seconds": stats["failing_for_seconds"] if stats else 0, "last_archived_at": stats["last_archived_at"] if stats else None,
                      "last_failed_at": stats["last_failed_at"] if stats else None, "wal_lag_bytes": stats["wal_lag_bytes"] if stats else None,
                      "wal_lag_seconds": stats["wal_lag_seconds"] if stats else None, "restart_required": ready and backrest.restart_required_for_secrets(inst)},
        "repo": {"type": st["repo"]["type"], "encrypted": st["encrypted"], "verified": backrest.VERIFIED.get(st["repo"]["type"], False),
                 "verification": None if backrest.VERIFIED.get(st["repo"]["type"], False) else backrest.UNVERIFIED_REASON, "bytes": backrest.repo_bytes(inst) if ready else None},
        "last_ok": runs["ok"], "last_failed": runs["failed"], "age_hours": backrest.age_hours(last_ok), "running_backup": backrest.running_run(inst) if ready else None,
        "restore": jobs[0] if jobs and jobs[0]["status"] == "running" else None, "schedule": backrest.schedule_view(inst, st), "retention": st["retention"],
    }


@router.get("/{instance}/backups/settings")
def get_settings(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    _managed(inst)
    return settings_view(inst)


@router.get("/{instance}/backups/list", **paged("backups", ident=("label",)))
def list_backups(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """The backup sets in the repository (`pgbackrest info`), the WAL range and the span a point-in-time restore can target."""
    backrest.guard(inst)
    if not backrest.stanza_ready(inst):
        return {"backups": [], "wal": {"min": None, "max": None}, "cipher": "none", "stanza": {"code": 3, "message": "Backups are not set up yet."},
                "window": {"earliest": None, "latest": None, "latest_note": None, "backups": []}, "repo_bytes": None}
    listing = backrest.info(inst)
    return {"backups": listing["backups"], "wal": listing["wal"], "cipher": listing["cipher"], "stanza": listing["status"], "window": backrest.restore_window(inst, listing),
            "repo_bytes": backrest.repo_bytes(inst, listing)}


@router.get("/{instance}/backups/runs", **paged("items", mode="native", default=25, maximum=backrest.HISTORY_MAX_PAGE - 1))
def runs(request: Request, limit: int = Query(default=25, ge=1, le=backrest.HISTORY_MAX_PAGE), offset: int = Query(default=0, ge=0), status: Literal["running", "ok", "failed"] | None = None,
         inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    _managed(inst)
    pager = pg.from_request(request, default=25, maximum=backrest.HISTORY_MAX_PAGE - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by the unique id, so a backup started while someone pages never shifts a page; the status filter applies before the cut
        out = backrest.history(inst, limit=pager.size + 1, offset=0, status=status, after=pg.sql_after(["id"], pager))
        page, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
        return {**out, "items": page, "limit": pager.size, **({pg.NEXT_TOKEN: token} if token else {})}
    return backrest.history(inst, limit=limit, offset=offset, status=status)


@router.get("/{instance}/backups/runs/{run_id}")
def get_run(run_id: int, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    _managed(inst)
    return backrest.get_run(inst, run_id)


@router.get("/{instance}/backups/operations", **paged("items", mode="native", default=10, maximum=backrest.HISTORY_MAX_PAGE - 1))
def operations(request: Request, limit: int = Query(default=10, ge=1, le=backrest.HISTORY_MAX_PAGE), offset: int = Query(default=0, ge=0),
               inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Stored results of check, verify and expire (their output)."""
    _managed(inst)
    pager = pg.from_request(request, default=10, maximum=backrest.HISTORY_MAX_PAGE - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by the unique id
        out = backrest.operations(inst, limit=pager.size + 1, offset=0, after=pg.sql_after(["id"], pager))
        page, token = pg.keyset_finish(pager, out["items"], lambda r: [r["id"]])
        return {**out, "items": page, "limit": pager.size, **({pg.NEXT_TOKEN: token} if token else {})}
    return backrest.operations(inst, limit=limit, offset=offset)


# ------------------------------------------------------------------------------------------------------------------------------- writes

@router.put("/{instance}/backups/settings")
def put_settings(body: SettingsIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Change the repository, retention, schedule, archive timeout or stored secrets. Sending the same values again answers `changed: false`."""
    _managed(inst)
    patch = backrest.SettingsPatch(repo=body.repo.model_dump(exclude_none=True) if body.repo else None, encrypted=body.encrypted,
                                   retention=body.retention.model_dump() if body.retention else None, schedule=body.schedule.model_dump() if body.schedule else None,
                                   archive_timeout_seconds=body.archive_timeout_seconds, secrets=dict(body.secrets) if body.secrets else None)
    fields = [k for k in ("repo", "encrypted", "retention", "schedule", "archive_timeout_seconds") if getattr(body, k) is not None]
    try:
        result = backrest.save_settings(inst, patch, p["username"])
    except LakebaseError as e:
        deps.audit(p, "lakebase.backup.settings", inst, {"fields": fields, "error": e.message}, outcome="failed")
        raise
    deps.audit(p, "lakebase.backup.settings", inst, {"fields": fields, "secrets": sorted(body.secrets or {}), "changed": result["changed"]})
    return {**result, "settings": settings_view(inst)}


@router.post("/{instance}/backups/archiving")
def enable_archiving(body: ArchivingIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Turn WAL archiving on and create the stanza. When the server has to restart for it, `restart` must be true (otherwise 409 `restart_required`)."""
    _managed(inst)
    try:
        result = backrest.enable_archiving(inst, restart=body.restart)
    except LakebaseError as e:
        deps.audit(p, "lakebase.backup.archiving", inst, {"error": e.message}, outcome="failed")
        raise
    deps.audit(p, "lakebase.backup.archiving", inst, result)
    return result


@router.post("/{instance}/backups/run")
def run_backup(body: RunIn, response: Response, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Start a backup in the background (202 with the history row; poll `/runs/{id}`). While a backup or restore is running the answer is 409. Repeating a
    request with the same `request_key` answers the first run (200, `created: false`)."""
    _managed(inst)
    row, created = backrest.start_backup(inst, body.type, trigger="manual", actor=p["username"], request_key=body.request_key)
    if created:
        response.status_code = 202
        deps.audit(p, "lakebase.backup.run", inst, {"type": body.type, "run": row["id"]})
    return {"run": row, "created": created}


@router.post("/{instance}/backups/check")
def check(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """`pgbackrest check`: forces a WAL switch and confirms it reaches the repository. The result is stored."""
    _managed(inst)
    return _operation(inst, p, "lakebase.backup.check", lambda: backrest.check(inst, p["username"]))


@router.post("/{instance}/backups/verify")
def verify(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """`pgbackrest verify`: reads the whole repository and checks it. Can take a long time on a large repository."""
    _managed(inst)
    return _operation(inst, p, "lakebase.backup.verify", lambda: backrest.verify(inst, p["username"]))


@router.post("/{instance}/backups/expire")
def expire(body: ExpireIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Apply the retention policy (`pgbackrest expire`). `full` or `diff` keep fewer sets than the policy and need `confirm: true`. Backups are deleted
    only this way, never one by one."""
    _managed(inst)
    return _operation(inst, p, "lakebase.backup.expire", lambda: backrest.expire(inst, p["username"], full=body.full, diff=body.diff, confirmed=body.confirm),
                      {"full": body.full, "diff": body.diff})


def _operation(inst: Instance, p: dict[str, Any], action: str, work: Any, details: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        result = work()
    except LakebaseError as e:
        deps.audit(p, action, inst, {**(details or {}), "error": e.message}, outcome="failed")
        raise
    deps.audit(p, action, inst, {**(details or {}), "operation": result["id"]})
    return result


@router.post("/{instance}/backups/restore")
def start_restore(body: RestoreIn, response: Response, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Restore to a new instance (default) or in place. Answers 202 with a job to poll at `/restores/{id}`. The same `request_key` answers the first job (200,
    `created: false`) and never creates a second instance. A time before the oldest backup or after the newest archived WAL is refused with a plain message."""
    _managed(inst)
    try:
        job, created = restore.request_restore(inst, mode=body.mode, target_type=body.target_type, target=body.target, name=body.name, confirm=body.confirm,
                                               request_key=body.request_key, actor=p["username"])
    except LakebaseError as e:
        deps.audit(p, "lakebase.backup.restore.request", inst, {"mode": body.mode, "target": body.target_type, "error": e.message}, outcome="failed")
        raise
    if created:
        response.status_code = 202
        deps.audit(p, "lakebase.backup.restore.request", inst, {"mode": body.mode, "target_type": body.target_type, "target": job["target"], "job": job["id"], "clone": job["clone_id"]})
    return {"job": job, "created": created}


@router.get("/{instance}/backups/restores", **paged("items", mode="native", default=10, maximum=restore.JOBS_MAX_PAGE - 1))
def restores(request: Request, limit: int = Query(default=10, ge=1, le=restore.JOBS_MAX_PAGE), offset: int = Query(default=0, ge=0),
             inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    _managed(inst)
    pager = pg.from_request(request, default=10, maximum=restore.JOBS_MAX_PAGE - 1, exclusive=("offset",))
    if pager.active:  # page_size / page_token: newest first by (started_at, rowid), so a restore requested while someone pages never shifts a page
        out = restore.list_jobs(inst, limit=pager.size + 1, offset=0, after=pg.sql_after(["started_at", "rowid"], pager))
        page, token = pg.keyset_finish(pager, out["items"], lambda j: [j["started_at"], j["rid"]])
        for job in page:
            del job["rid"]
        return {**out, "items": page, "limit": pager.size, **({pg.NEXT_TOKEN: token} if token else {})}
    return restore.list_jobs(inst, limit=limit, offset=offset)


@router.get("/{instance}/backups/restores/{job_id}")
def get_restore(job_id: str, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    _managed(inst)
    return restore.get_job(inst, job_id)
