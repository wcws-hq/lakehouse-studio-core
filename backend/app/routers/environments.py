# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/environment/*`: what the environment this API instance serves reports about itself, and its side of promotion.

Environment management (create, switch, settings, promote) is `/api/environments*`, served by the control-plane proxy
(app/env/control_api.py). Without the launcher this API is a single workspace and `current` says so.
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import workspace_settings
from app.auth import rbac, rbac_admin
from app.env import runtime
from app.paths import env_slug
from app.pagination_routes import paged
from app.routers.settings import current_principal
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/environment", tags=["environment"])


@router.get("/current")
def current(p: dict[str, Any] = Depends(current_principal)):
    env = runtime.current()
    if env is None:
        return {"managed": False}
    permissions = rbac.effective_permissions(p["id"])
    return {"managed": True, "slug": env["slug"], "name": env["name"], "color": env["color"], "protected": env["protected"],
            "read_only": env["read_only"], "require_confirm": env["require_confirm"], "deploy_freeze": env["deploy_freeze"],
            "dbt_target": env["dbt_target"], "dbt_schema_suffix": env["dbt_schema_suffix"], "default_engine": env["default_engine"],
            "default_warehouse": env["default_warehouse"],
            "can_edit_settings": "admin.manage" in permissions and runtime.is_settings_editor(p, env),
            "permissions": permissions}


def _assets():
    from app.env import assets  # local: loads the store layer of every asset kind, which the other endpoints here do not need
    return assets


def _require_managed() -> None:
    if env_slug() is None:
        raise HTTPException(status_code=404, detail="Environments are not enabled: start the API with backend/run.sh.")


def _kind_ids(kinds: list[str]) -> list[str]:
    known = {k["id"] for k in _assets().KINDS}
    bad = [k for k in kinds if k not in known]
    if bad:
        raise HTTPException(status_code=422, detail=f"unknown asset kinds: {', '.join(bad)}")
    return kinds


def _require_access_manager(kinds: list[str], p: dict[str, Any], what: str) -> None:
    """Who holds which role is for the people who manage access here, not for everyone who may promote: the same rule as the assignments API."""
    if "role_assignments" in kinds and not rbac_admin.can_manage(p, "workspace", env_slug()):
        raise HTTPException(status_code=403, detail=f"{what} role assignments needs identity.manage in {env_slug()}, or the account admin role.")


@router.get("/assets", **paged("items"))
def list_assets(kinds: str, p: dict[str, Any] = Depends(current_principal)):
    _require_managed()
    ids = _kind_ids([k for k in kinds.split(",") if k])
    _require_access_manager(ids, p, "Reading")
    return {"items": _assets().list_assets(ids, viewer=p)}


class ExportBody(BaseModel):
    kinds: list[str]
    names: dict[str, list[str]] | None = None


@router.post("/assets/export")
def export_assets(body: ExportBody, p: dict[str, Any] = Depends(current_principal)):
    _require_managed()
    kinds = _kind_ids(body.kinds)
    _require_access_manager(kinds, p, "Reading")
    if "notebooks" in kinds:
        workspace_settings.require_enabled(workspace_settings.NOTEBOOK_EXPORT)  # promotion copies notebook source out of this workspace
    return {"items": _assets().export_assets(kinds, body.names, viewer=p), "excluded": _assets().excluded_assets(kinds)}


class AssetItem(BaseModel):
    kind: str
    name: str
    payload: Any = None


class ImportBody(BaseModel):
    items: list[AssetItem]
    mapping: dict[str, Any] | None = None
    dry_run: bool = False


class RestoreItem(BaseModel):
    kind: str
    name: str
    previous: Any = None


class RestoreBody(BaseModel):
    items: list[RestoreItem]


# What a person must hold to write each kind of asset (import, restore). Objects that exist already are also checked one by one inside `env/assets.py` (a job needs CAN_MANAGE,
# a Vyx space CAN_EDIT, a notebook, query or dashboard CAN_EDIT); a kind that is workspace configuration with no owner takes the permission that governs it elsewhere.
_WRITE_PERMISSION = {
    "queries": "catalog.write", "notebooks": "catalog.write", "dashboards": "catalog.write", "alerts": "catalog.write", "prep_flows": "catalog.write", "ingestion": "catalog.write",
    "jobs": "sql.execute", "vyx_spaces": "sql.execute", "agents": "code.execute", "skills": "code.execute", "dbt_files": "code.execute", "compute_policies": "admin.manage",
    "docintel_projects": "docintel.manage", "docintel_schemas": "docintel.manage", "docintel_taxonomies": "docintel.manage", "docintel_policies": "docintel.manage",
    "ai_governance_templates": "ai.governance.manage", "ai_governance_assignments": "ai.governance.manage",
}


def _require_write_rights(kinds: list[str], p: dict[str, Any]) -> None:
    for kind in dict.fromkeys(kinds):
        needed = _WRITE_PERMISSION.get(kind)
        if needed and not rbac.has_permission(p["id"], needed):
            raise HTTPException(status_code=403, detail=f"Changing {kind.replace('_', ' ')} needs the {needed} permission.")


def _require_deployable(what: str) -> None:
    reason = runtime.write_block_reason(what) or runtime.deploy_block_reason(what)
    if reason:
        raise HTTPException(status_code=403, detail=reason, headers={"X-Environment-Code": "deploy_freeze" if (runtime.current() or {}).get("deploy_freeze") else "environment_read_only"})


@router.post("/assets/import")
def import_assets(body: ImportBody, p: dict[str, Any] = Depends(current_principal)):
    _require_managed()
    if not body.dry_run:
        _require_deployable("importing assets")
    kinds = _kind_ids([i.kind for i in body.items])
    _require_access_manager(kinds, p, "Comparing" if body.dry_run else "Changing")
    if not body.dry_run:
        _require_write_rights(kinds, p)
    return {"items": _assets().import_assets([i.model_dump() for i in body.items], body.mapping, dry_run=body.dry_run, actor=p["username"], viewer=p)}


@router.post("/assets/restore")
def restore_assets(body: RestoreBody, p: dict[str, Any] = Depends(current_principal)):
    _require_managed()
    _require_deployable("restoring assets")
    kinds = _kind_ids([i.kind for i in body.items])
    _require_access_manager(kinds, p, "Changing")
    _require_write_rights(kinds, p)
    return {"items": _assets().restore_assets([i.model_dump() for i in body.items], actor=p["username"], viewer=p)}


class AuditBody(BaseModel):
    action: str = Field(pattern=r"^promotion\.[a-z_]+$")
    details: dict[str, Any] = {}


@router.post("/audit")
def record_audit(body: AuditBody, request: Request, p: dict[str, Any] = Depends(current_principal)):
    """`promotion.*` entries are written by the control plane only (promotion.py mirrors each promotion into both environments)."""
    if (getattr(request.state, "proxy", None) or {}).get("via") != "control-plane":
        raise HTTPException(status_code=403, detail="Promotion audit entries are written by the control plane only.")
    _require_managed()
    env = runtime.current() or {}
    settings_store.record_audit(p["username"], body.action, "environment", env.get("slug"), env.get("name"), body.details, actor_id=p["id"])
    return {"ok": True}
