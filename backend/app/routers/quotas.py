# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Quotas: limits per workspace, per person (default and overrides), and the usage that counts against them (`app/ops/quotas.py`)."""
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.ops import quotas
from app.pagination_routes import bounded, paged
from app.routers.settings import admin, audit, current_principal, store_errors
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/quotas", tags=["quotas"])


class LimitsUpdate(BaseModel):
    """A map left out is not changed; a map sent replaces the whole map (a kind left out of it has no limit)."""
    workspace: dict[str, float | None] | None = None
    user_default: dict[str, float | None] | None = None


class OverrideBody(BaseModel):
    """Limits for one person. A kind set to null is unlimited for them; a kind left out follows the default."""
    limits: dict[str, float | None]


def _kinds() -> list[dict[str, Any]]:
    return [{"id": k, "label": v["label"], "description": v["description"], "unit": v["unit"], "period": v["period"], "scopes": v["scopes"]} for k, v in quotas.KINDS.items()]


def _view() -> dict[str, Any]:
    cfg = quotas.config()
    overrides = [{"principal_id": pid, "username": o.get("username") or pid, "limits": o["limits"], "updated_at": o.get("updated_at"), "updated_by": o.get("updated_by")}
                 for pid, o in cfg["overrides"].items()]
    overrides.sort(key=lambda o: (o["username"].lower(), o["principal_id"]))
    return {"kinds": _kinds(), "workspace": cfg["workspace"], "user_default": cfg["user_default"], "overrides": overrides, "day": quotas.today(), "resets_at": quotas.resets_at()}


@router.get("", **paged("overrides", ident=("principal_id",)))
def get_quotas(p: dict[str, Any] = Depends(admin)):
    return _view()


@router.put("")
def update_quotas(body: LimitsUpdate, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        before, after = quotas.set_defaults(body.workspace, body.user_default, p["username"])
    if before != after:
        audit(p, "quota.update", "quota", "defaults", "Quota limits", {"from": before, "to": after})
    return _view()


@router.put("/users/{principal_id}")
def put_override(principal_id: str, body: OverrideBody, p: dict[str, Any] = Depends(admin)):
    with store_errors():
        person = settings_store.get_principal(principal_id, "user")
        before, after = quotas.set_override(principal_id, person["username"], body.limits, p["username"])
    if before != after:  # the same limits sent again (a retry, a double click) change nothing and leave no second audit row, as for the workspace defaults above
        audit(p, "quota.override.update", "user", principal_id, person["username"], {"from": before, "to": after})
    return _view()


@router.delete("/users/{principal_id}")
def delete_override(principal_id: str, p: dict[str, Any] = Depends(admin)):
    name = quotas.config()["overrides"].get(principal_id, {}).get("username") or principal_id
    before = quotas.remove_override(principal_id)
    if before is not None:
        audit(p, "quota.override.delete", "user", principal_id, name, {"from": before, "to": None})
    return _view()


@router.get("/me")
def my_quotas(p: dict[str, Any] = Depends(current_principal)):
    return quotas.my_usage(p["id"] or quotas.ANONYMOUS, p["username"])


@router.get("/usage", **bounded("one series row per day (days le=120), at most 5 top users per metric (quotas.top_users limit=5), fixed storage and summary figures"))
def usage(days: int = Query(30, ge=1, le=120), p: dict[str, Any] = Depends(admin)):
    return {"days": days, "series": quotas.series(days), "top_users": quotas.top_users(), "storage": quotas.storage(wait=True), "summary": quotas.usage_summary()}
