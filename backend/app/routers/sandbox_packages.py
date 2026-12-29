# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Package installs for notebooks, jobs and apps: the administrator's policy and the wheel cache.

GET and PUT /api/sandbox/packages show and change the policy (index, allow and block lists, offline mode, limits). POST /api/sandbox/packages/wheels uploads a wheel to the
cache that offline mode installs from, DELETE /api/sandbox/packages/wheels/{name} removes one. Everything here needs `admin.manage`, and every change is written to
the audit log. How the installs work is in app/sandbox/packages (see its docstring) and docs/security-guide.md (Package installs).
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt

from app.pagination_routes import bounded
from app.routers.settings import audit, require
from app.sandbox.packages import envs, policy, wheels

router = APIRouter(prefix="/api/sandbox/packages", tags=["sandbox"])


class PolicyUpdate(BaseModel):
    """A partial change: send only what changes. A list replaces the whole list."""
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool | None = None
    index_url: str | None = None
    mode: Literal["any", "allow-list", "block-list"] | None = None
    packages: list[str] | None = None
    allow_sdist: StrictBool | None = None
    allow_urls: StrictBool | None = None
    allow_custom_index: StrictBool | None = None
    extra_hosts: list[str] | None = None
    offline: StrictBool | None = None
    max_download_mb: StrictInt | None = None
    max_env_mb: StrictInt | None = None
    timeout_seconds: StrictInt | None = None
    max_envs: StrictInt | None = None


def _view() -> dict[str, Any]:
    current, problem = policy.load()
    return {"policy": current, "choices": {"mode": list(policy.MODES)}, "bounds": policy.bounds(), "wheels": wheels.listing(), "envs": envs.stats(), "problem": problem}


@router.get("", **bounded("one settings document; its wheel list is capped at wheels.MAX_WHEELS (500) by wheels.add and env stats are two counters"))
def get_packages(p: dict[str, Any] = Depends(require("admin.manage"))):
    return _view()


@router.put("")
def put_packages(body: PolicyUpdate, p: dict[str, Any] = Depends(require("admin.manage"))):
    try:
        _new, changes = policy.update(body.model_dump(exclude_none=True))
    except policy.PolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except OSError:
        raise HTTPException(status_code=500, detail="The package settings could not be saved on this server") from None
    if changes:
        audit(p, "sandbox.packages.update", "sandbox", details=changes)
    return _view()


@router.post("/wheels")
def upload_wheel(request: Request, file: UploadFile = File(...), p: dict[str, Any] = Depends(require("admin.manage"))):
    """Add one wheel (*.whl, at most 500 MB) to the cache. A wheel with the same file name is replaced."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > wheels.MAX_WHEEL_BYTES + 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"The wheel is larger than {wheels.MAX_WHEEL_BYTES // (1024 * 1024)} MB.")
    try:
        info = wheels.add(file.filename or "", file.file)
    except wheels.TooLarge as e:
        raise HTTPException(status_code=413, detail=str(e)) from None
    except wheels.WheelError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except OSError:
        raise HTTPException(status_code=500, detail="The wheel could not be stored on this server") from None
    audit(p, "sandbox.packages.wheel.add", "wheel", info["name"], info["name"], details={"size": info["size"], "sha256": info["sha256"]})
    return _view()


@router.delete("/wheels/{name}")
def delete_wheel(name: str, p: dict[str, Any] = Depends(require("admin.manage"))):
    try:
        wheels.remove(name)
    except wheels.Missing as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except wheels.WheelError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    audit(p, "sandbox.packages.wheel.delete", "wheel", name, name)
    return _view()
