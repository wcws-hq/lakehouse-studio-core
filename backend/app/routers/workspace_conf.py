# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Databricks shaped workspace configuration: `GET /api/2.0/workspace-conf?keys=a,b` and `PATCH /api/2.0/workspace-conf`.

Databricks answers `{key: "true"}`, takes `{key: "true"}` and keeps every value a string. Two keys are served, the two that switch downloads off
(`enableExportNotebook`, `enableResultsDownloading`; see `app/workspace_settings.py`); they are the same settings the Security page edits through `PUT /api/settings/workspace`. Any
other key is a 400 `INVALID_PARAMETER_VALUE` that names it (the token policy, the IP allow list and the rest have their own authority, see `CONF_KEYS`).

Reading is open to every signed-in person, as is `GET /api/settings/workspace` (the web app needs the values to show or hide its buttons); changing needs `admin.manage`, and the
whole body is checked before anything is written, so a body with one bad key changes nothing. The change is audited as `settings.update` with the old and new value of each key
that changed; sending the current value again changes and records nothing.
"""
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse

from app import workspace_settings
from app.routers.settings import admin, audit, current_principal, store_errors
from app.stores import settings as store

router = APIRouter(prefix="/api/2.0/workspace-conf", tags=["workspace-conf"])

MAX_KEYS = 20  # a request names a handful of keys; a long list is refused before it is looked at


def _bad(message: str) -> JSONResponse:
    """Databricks' error object. `detail` stays next to it for this web app; the errorbody layer leaves a body that already carries `error_code` as it is."""
    return JSONResponse({"error_code": "INVALID_PARAMETER_VALUE", "message": message, "detail": message}, status_code=400)


def _unknown(names: list[str]) -> JSONResponse:
    shown = ", ".join(repr(n[:80]) for n in names[:5])
    return _bad(f"Unknown workspace configuration key: {shown}. This workspace serves {', '.join(workspace_settings.CONF_KEYS)}.")


@router.get("")
def get_status(keys: str = Query(..., description="Comma separated configuration keys"), p: dict[str, Any] = Depends(current_principal)):
    names = [k.strip() for k in keys.split(",")]
    if not keys.strip() or len(names) > MAX_KEYS or "" in names:
        return _bad("keys must be a comma separated list of configuration keys.")
    unknown = [n for n in names if n not in workspace_settings.CONF_KEYS]
    if unknown:
        return _unknown(unknown)
    values = store.get_settings()
    return {n: "true" if values[workspace_settings.CONF_KEYS[n]] else "false" for n in dict.fromkeys(names)}


@router.patch("")
def set_status(body: dict[str, Any] = Body(...), p: dict[str, Any] = Depends(admin)):
    if len(body) > MAX_KEYS:
        return _bad(f"A request may change at most {MAX_KEYS} keys.")
    unknown = [k for k in body if k not in workspace_settings.CONF_KEYS]
    if unknown:
        return _unknown(unknown)
    values: dict[str, bool] = {}
    for key, raw in body.items():
        if raw not in ("true", "false"):  # Databricks keeps every value a string; a JSON boolean, a number or "True" is refused rather than guessed at
            return _bad(f"{key} must be the string \"true\" or \"false\".")
        values[workspace_settings.CONF_KEYS[key]] = raw == "true"
    with store_errors():
        _new, changes = store.update_settings(values)
    if changes:
        audit(p, "settings.update", "workspace", details=changes)
    return {}
