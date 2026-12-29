# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace toggles that switch a whole class of downloads off, and the one place every route asks before it hands a file to the caller.

Databricks calls them `enableExportNotebook` ("Notebook exporting") and `enableResultsDownloading` ("Results download"); both are on by default and change per workspace
(https://docs.databricks.com/gcp/en/admin/workspace-settings/notebooks, `/api/2.0/workspace-conf`). Here they are two ordinary workspace settings of this environment
(`notebooks.export_enabled`, `results.download_enabled` in `stores/settings.py`), changed by `admin.manage` through `PUT /api/settings/workspace` or `PATCH /api/2.0/workspace-conf`
(`routers/workspace_conf.py`) and audited with the old and the new value.

A route that exports a notebook or writes query or notebook results to a file calls `require_enabled(NOTEBOOK_EXPORT)` or `require_enabled(RESULTS_DOWNLOAD)` before it does any
work. The refusal is a 403 `{detail, code: "workspace_setting_disabled", setting}` whose text says plainly what is off and who can turn it on; showing a result on screen, opening
and editing a notebook are never affected. The web app hides the matching buttons from `capabilities()` (part of `GET /api/settings/whoami`), but only this check enforces.

`DIRECT_ACCESS` (`gateway.direct_access_enabled`) is the same kind of switch for the AI Gateway: when off, `litellm_hooks` refuses every call made with a virtual key and the key
routes refuse to create or rotate one. The workspace's own calls (Playground, Vyx, agents, AI functions) use the proxy's master key and are unaffected.
"""
from typing import Any

from app.stores import settings as store

NOTEBOOK_EXPORT = "notebooks.export_enabled"
RESULTS_DOWNLOAD = "results.download_enabled"
DIRECT_ACCESS = "gateway.direct_access_enabled"

# Databricks workspace-conf key -> the setting behind it. Only these two are served by `/api/2.0/workspace-conf`: the token policy is account wide and needs a browser session
# (`/api/settings/token-policy`), the IP allow list belongs to the account (`/api/account`), so neither is a thin alias.
CONF_KEYS: dict[str, str] = {"enableExportNotebook": NOTEBOOK_EXPORT, "enableResultsDownloading": RESULTS_DOWNLOAD}

_WHAT = {NOTEBOOK_EXPORT: "Notebook exporting", RESULTS_DOWNLOAD: "Results download", DIRECT_ACCESS: "Direct model access (virtual keys)"}
CODE = "workspace_setting_disabled"


class WorkspaceSettingDisabled(Exception):
    """A route was asked for something a workspace administrator turned off. `app.main` answers it with a 403 `{detail, code, setting}`."""

    def __init__(self, setting: str) -> None:
        super().__init__(f"{_WHAT[setting]} is turned off for this workspace. Ask a workspace administrator to turn it on in Settings, Workspace settings, Security.")
        self.setting = setting


def enabled(setting: str) -> bool:
    return bool(store.get_setting(setting))


def require_enabled(setting: str) -> None:
    """Raises `WorkspaceSettingDisabled` (HTTP 403) when `setting` is off. Call it first in the route, before any work and before anything is read for the file."""
    if not enabled(setting):
        raise WorkspaceSettingDisabled(setting)


def capabilities() -> dict[str, bool]:
    """What the caller's buttons may offer, for the web app: one read of the settings, no extra request per button."""
    values = store.get_settings()
    return {"notebook_export": bool(values[NOTEBOOK_EXPORT]), "results_download": bool(values[RESULTS_DOWNLOAD])}


async def handler(_request: object, exc: Exception) -> object:
    """Exception handler for the app (registered in app/main.py): 403 `{detail, code, setting}`."""
    from starlette.responses import JSONResponse

    assert isinstance(exc, WorkspaceSettingDisabled)
    body: dict[str, Any] = {"detail": str(exc), "code": CODE, "setting": exc.setting}
    return JSONResponse(body, status_code=403)
