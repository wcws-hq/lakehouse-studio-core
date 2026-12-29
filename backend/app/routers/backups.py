# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/backups`: backups of this environment (see app/ops/backups.py). Reading needs `admin.manage` or `metrics.read`; every change, and the
download (the archive holds the workspace's data), needs `admin.manage`. Restores are control-plane routes (`app/env/restore_api.py`)."""
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth import rbac
from app.ops import backups
from app.pagination_routes import paged
from app.routers.settings import admin, audit, current_principal

router = APIRouter(prefix="/api/backups", tags=["backups"])


def reader(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    if not rbac.has_any(p["id"], "admin.manage", "metrics.read"):
        audit(p, "permission.denied", details={"permission": "metrics.read"}, outcome="denied")
        raise HTTPException(status_code=403, detail="Reading backups needs the admin role or the metrics.read permission.")
    return p


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except backups.BackupError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


class CreateBody(BaseModel):
    include_delta: bool = False
    include_secrets: bool = False
    passphrase: str | None = Field(default=None, max_length=256)
    note: str = Field(default="", max_length=200)


class VerifyBody(BaseModel):
    passphrase: str | None = Field(default=None, max_length=256)


class ScheduleBody(BaseModel):
    enabled: bool
    mode: str = Field(pattern="^(interval|daily)$")
    interval_hours: int = 24
    daily_time: str = "02:00"
    retention_count: int = backups.DEFAULT_RETENTION
    include_delta: bool = False
    encrypt: bool = False
    passphrase: str | None = Field(default=None, max_length=256)


def _slug() -> str:
    return backups.current().slug


@router.get("", **paged("items"))
def list_backups(_p: dict[str, Any] = Depends(reader)):
    items = sorted(backups.list_manifests(_slug()), key=lambda m: (m.get("created_at", ""), m.get("id", "")), reverse=True)  # newest first; the id breaks a tie on the timestamp
    return {"items": [backups.public(m) for m in items]}


@router.get("/status")
def backup_status(_p: dict[str, Any] = Depends(reader)):
    return backups.status()


@router.get("/schedule")
def get_schedule(_p: dict[str, Any] = Depends(reader)):
    return backups.schedule_view()


@router.put("/schedule")
def put_schedule(body: ScheduleBody, p: dict[str, Any] = Depends(admin)):
    with _errors():
        view = backups.save_schedule(body.model_dump(), p["username"])
    audit(p, "backup.schedule.update", "backup", None, None, {"enabled": view["enabled"], "mode": view["mode"], "interval_hours": view["interval_hours"],
                                                              "daily_time": view["daily_time"], "retention_count": view["retention_count"],
                                                              "include_delta": view["include_delta"], "encrypted": view["encrypt"]})
    return view


@router.post("", status_code=202)
def create_backup(body: CreateBody, p: dict[str, Any] = Depends(admin)):
    """Starts the backup on a background thread; the answer is the manifest in status `running`. Poll the list for the outcome."""
    with _errors():
        manifest = backups.start(backups.current(), kind="manual", actor=p["username"], include_delta=body.include_delta, include_secrets=body.include_secrets,
                                 passphrase=body.passphrase or None, note=body.note, hooks=backups.instance_hooks())
    audit(p, "backup.create", "backup", manifest["id"], None, {"kind": "manual", "include_delta": body.include_delta, "include_secrets": body.include_secrets,
                                                               "encrypted": manifest["encrypted"]})
    return manifest


@router.get("/{backup_id}")
def get_backup(backup_id: str, _p: dict[str, Any] = Depends(reader)):
    with _errors():
        return backups.public(backups.get_manifest(_slug(), backup_id))


@router.post("/{backup_id}/verify")
def verify_backup(backup_id: str, body: VerifyBody, p: dict[str, Any] = Depends(admin)):
    with _errors():
        result = backups.verify(_slug(), backup_id, body.passphrase or None, p["username"])
    audit(p, "backup.verify", "backup", backup_id, None, {"ok": result["ok"], "checksum_ok": result["checksum_ok"], "readable": result["readable"]},
          outcome="success" if result["ok"] else "failed")
    return result


@router.get("/{backup_id}/download")
def download_backup(backup_id: str, p: dict[str, Any] = Depends(admin)):
    """Streams the archive as stored: an encrypted backup stays encrypted (decrypt it with `python -m app.ops.backup_crypto decrypt`)."""
    with _errors():
        manifest = backups.get_manifest(_slug(), backup_id)
        if manifest["status"] != "ok":
            raise backups.Invalid("Only a finished backup can be downloaded.")
        path = backups.archive_path(_slug(), backup_id)
        if not path.is_file():
            raise backups.NotFound("The archive file is missing from the backup folder.")
    audit(p, "backup.download", "backup", backup_id, None, {"encrypted": manifest["encrypted"], "size_bytes": manifest["size_bytes"]})

    def chunks() -> Iterator[bytes]:
        with open(path, "rb") as f:
            while block := f.read(1 << 20):
                yield block

    name = f"lakehouse-{manifest['environment']}-{backup_id}.tar.gz" + (".lhbk" if manifest["encrypted"] else "")
    return StreamingResponse(chunks(), media_type="application/octet-stream",
                             headers={"Content-Disposition": f'attachment; filename="{name}"', "Content-Length": str(path.stat().st_size)})


@router.delete("/{backup_id}")
def delete_backup(backup_id: str, p: dict[str, Any] = Depends(admin)):
    with _errors():
        gone = backups.delete(_slug(), backup_id)
    audit(p, "backup.delete", "backup", backup_id, None, {"kind": gone["kind"], "created_at": gone["created_at"], "size_bytes": gone["size_bytes"]})
    return {"ok": True}
