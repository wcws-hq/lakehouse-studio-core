# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account console: usage and cost, and the account-wide audit log (control plane, account admins only).

Both read the environments' state directories directly and read-only, so they answer while an environment is stopped.
Derivations and limits: `app/account/README.md`, section "Usage and audit".
"""
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.account import audit, usage
from app.account.deps import account_admin, usage_viewer
from app.stores import account as store
from app.stores import environments as control

router = APIRouter()

RATE_NOTE = (f"Warehouse cost is an estimate: DBU-hours times ${usage.DBU_USD:.2f} per DBU. Pool cost is the recorded uptime times the hourly "
             "price saved when each worker started. Nothing here is a bill.")


def _running(slug: str) -> bool:
    from app.env import control_api  # imported late: control_api imports the account router, which imports this module
    manager = control_api.manager
    return manager is not None and manager.status(slug)["status"] == "running"


def _env(slug: str) -> dict[str, Any]:
    env = control.find_env(slug)
    if env is None:
        raise HTTPException(status_code=404, detail=f"workspace not found: {slug}")
    return env


@router.get("/usage/summary")
def usage_summary(days: int = Query(30, ge=1, le=365), _: dict = Depends(usage_viewer)):
    items, daily, cloud = [], [], []
    for env in control.list_envs():
        running = _running(env["slug"])
        item, extra = usage.collect(env, days, running=running)
        items.append({**item, "status": "running" if running else "stopped"})
        daily += extra["daily"]
        cloud += usage.cloud_rows(env, extra["pools"])
    incomplete = [i["slug"] for i in items if i["unavailable"]]
    active = [i for i in items if any(i[k] for k in ("queries", "compute_hours", "job_runs"))]
    return {
        "days": days, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rates": {"dbu_usd": usage.DBU_USD, "note": RATE_NOTE}, "warehouse_history_days": usage.CLUSTER_LOG_DAYS,
        "totals": {"queries": usage.sum_known(items, "queries"), "failed_queries": usage.sum_known(items, "failed_queries"),
                   "compute_hours": usage.sum_known(items, "compute_hours"), "estimated_cost": usage.sum_known(items, "estimated_cost"),
                   "job_runs": usage.sum_known(items, "job_runs"), "workspaces": len(items), "active_workspaces": len(active), "incomplete": incomplete},
        "items": items, "daily": daily, "cloud": cloud,
    }


@router.get("/usage/workspaces/{slug}")
def usage_workspace(slug: str, days: int = Query(30, ge=1, le=365), _: dict = Depends(usage_viewer)):
    env = _env(slug)
    running = _running(slug)
    item, extra = usage.collect(env, days, running=running)
    return {**item, "status": "running" if running else "stopped", "days": days, "rates": {"dbu_usd": usage.DBU_USD, "note": RATE_NOTE}, **extra}


def _since(since: str | None) -> str | None:
    try:
        return audit.normalise_since(since)
    except ValueError:
        raise HTTPException(status_code=422, detail="since must be an ISO date or date-time, for example 2026-01-31 or 2026-01-31T08:00:00Z") from None


@router.get("/audit")
def audit_list(workspace: str | None = None, actor: str | None = None, action: str | None = None, q: str | None = None, since: str | None = None,
               limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0, le=100_000), _: dict = Depends(account_admin)):
    return audit.query(workspace=workspace or None, actor=actor or None, action=action or None, q=q or None, since=_since(since), limit=limit, offset=offset)


@router.get("/audit/export")
def audit_export(workspace: str | None = None, actor: str | None = None, action: str | None = None, q: str | None = None, since: str | None = None,
                 p: dict = Depends(account_admin)):
    filters = {"workspace": workspace or None, "actor": actor or None, "action": action or None, "q": q or None, "since": _since(since)}
    body = audit.export_csv(**filters)
    store.audit(p["username"], "audit.export", "audit", None, {k: v for k, v in filters.items() if v})
    name = f"audit-log-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.csv"
    return Response(body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})
