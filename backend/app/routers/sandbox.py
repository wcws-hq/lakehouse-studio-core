# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where notebook code and hosted apps run: GET /api/sandbox/status for everyone signed in, GET and PUT /api/sandbox/settings for administrators.

The state is decided in app/sandbox (see its docstring). A person gets one sentence about it; an administrator also gets the helper's capabilities,
what is missing and how to fix it. Changing a setting needs `admin.manage` and is written to the audit log with the old and new values.
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app import sandbox
from app.auth import rbac
from app.routers.settings import audit, current_principal, require
from app.sandbox import store

router = APIRouter(prefix="/api/sandbox", tags=["sandbox"])


class SettingsUpdate(BaseModel):
    """A partial change: send only what changes. Limits are merged per kind and name."""
    model_config = ConfigDict(extra="forbid")

    execution_sandbox: Literal["auto", "required", "best_effort"] | None = None
    network_mode: Literal["egress", "none"] | None = None
    blocked_cidrs: list[str] | None = Field(default=None, max_length=store.MAX_CIDRS)
    limits: dict[str, dict[str, StrictInt]] | None = None


def _settings_view() -> dict[str, Any]:
    settings, problem = store.load()
    return {
        "settings": settings, "problem": problem,
        "choices": {"execution_sandbox": list(store.MODES), "network_mode": list(store.NETWORKS)},
        "bounds": {name: {"min": low, "max": high, "default": defaults} for name, (defaults, low, high) in store.LIMIT_FIELDS.items()},
        "state": sandbox.status(admin=True),
    }


@router.get("/status")
def get_status(p: dict[str, Any] = Depends(current_principal)):
    return sandbox.status(admin=rbac.has_permission(p["id"], "admin.manage"))


@router.get("/settings")
def get_settings(p: dict[str, Any] = Depends(require("admin.manage"))):
    return _settings_view()


@router.put("/settings")
def put_settings(body: SettingsUpdate, p: dict[str, Any] = Depends(require("admin.manage"))):
    try:
        _settings, changes = store.update(body.model_dump(exclude_none=True))
    except store.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except OSError:
        raise HTTPException(status_code=500, detail="The sandbox settings could not be saved on this server") from None
    if changes:
        audit(p, "sandbox.settings.update", "sandbox", details=changes)
    return _settings_view()
