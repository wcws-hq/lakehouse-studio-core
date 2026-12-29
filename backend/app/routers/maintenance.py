# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Delta maintenance: per-table schedules for OPTIMIZE, VACUUM and checkpoints, manual runs and the run history.

Backed by app.quality.maintenance. Answers carry file counts, byte totals and settings only, never file names or values (see SECURITY.md,
"Delta endpoints and policies").
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.auth import rbac
from app import pagination as pg
from app.pagination_routes import paged
from app.quality import common, maintenance
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import maintenance as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])
read = require("catalog.read")
write = require("catalog.write")


class ScheduleIn(BaseModel):
    enabled: bool = False
    cron: str = Field("", max_length=200)
    timezone: str = Field("UTC", max_length=100)


class OptimizeIn(ScheduleIn):
    z_order: list[str] = Field(default_factory=list, max_length=50)


class VacuumIn(ScheduleIn):
    retention_hours: int = maintenance.MIN_RETENTION_HOURS
    dry_run_first: bool = True
    dry_run_days: int = maintenance.DRY_RUN_DAYS


class PolicyIn(BaseModel):
    engine: str | None = None
    optimize: OptimizeIn = Field(default_factory=OptimizeIn)
    vacuum: VacuumIn = Field(default_factory=VacuumIn)
    checkpoint: ScheduleIn = Field(default_factory=ScheduleIn)
    notify_on_failure: bool = True
    notify_on_success: bool = False


class RunIn(BaseModel):
    operation: Literal["optimize", "vacuum", "checkpoint"]
    dry_run: bool = False
    engine: str | None = None


def _fqn(catalog: str, schema: str, table: str) -> str:
    return f"{catalog}.{schema}.{table}"


def _need(p: dict[str, Any], catalog: str, schema: str, table: str, level: str) -> str:
    """The table's name, after a 403 unless `p` holds `level` on it (the resolver in auth/rbac.py)."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, level)
    return fqn


@router.get("/fleet", **paged("tables", ident=("fqn",)))
def fleet(p: dict[str, Any] = Depends(read)):
    """Every Delta table the caller may see, with its policy, file statistics, last runs and the dry-run-first status."""
    with common.errors():
        return maintenance.fleet(lambda fqn: rbac.can_object(p["id"], "table", fqn, "CAN_VIEW"))


@router.get("/policies/{catalog}/{schema}/{table}")
def get_policy(catalog: str, schema: str, table: str, engine: str | None = None, p: dict[str, Any] = Depends(read)):
    """The table's policy (or the defaults when it has none), its state and whether a VACUUM that deletes is unlocked."""
    fqn = _need(p, catalog, schema, table, "CAN_VIEW")
    with common.errors():
        return maintenance.policy_view(fqn, engine)


@router.put("/policies/{catalog}/{schema}/{table}")
def put_policy(catalog: str, schema: str, table: str, body: PolicyIn, p: dict[str, Any] = Depends(write)):
    fqn = _need(p, catalog, schema, table, "CAN_MANAGE")  # retention and OPTIMIZE and VACUUM schedules are run unattended on the table
    before = store.get_policy(fqn)
    with common.errors():
        saved = maintenance.save_policy(fqn, body.model_dump(), username=p["username"])
    if before is not None and before["updated_at"] == saved["updated_at"]:  # the same settings again: no audit row, nothing changed
        with common.errors():
            return maintenance.policy_view(fqn, saved["engine"])
    record_audit(p["username"], "maintenance.policy", "table", fqn, fqn,
                 {"optimize": saved["optimize"]["enabled"], "vacuum": saved["vacuum"]["enabled"], "checkpoint": saved["checkpoint"]["enabled"],
                  "retention_hours": saved["vacuum"]["retention_hours"], "dry_run_first": saved["vacuum"]["dry_run_first"]}, actor_id=p["id"])
    with common.errors():
        return maintenance.policy_view(fqn, saved["engine"])


@router.delete("/policies/{catalog}/{schema}/{table}", status_code=204)
def delete_policy(catalog: str, schema: str, table: str, p: dict[str, Any] = Depends(write)):
    """Remove the schedule. The run history stays."""
    fqn = _need(p, catalog, schema, table, "CAN_MANAGE")
    if not store.delete_policy(fqn):
        raise HTTPException(status_code=404, detail=f"{fqn} has no maintenance policy")
    record_audit(p["username"], "maintenance.policy.delete", "table", fqn, fqn, None, actor_id=p["id"])
    return Response(status_code=204)


@router.post("/policies/{catalog}/{schema}/{table}/run")
def run_now(catalog: str, schema: str, table: str, body: RunIn, p: dict[str, Any] = Depends(write)):
    """Run one operation now with the table's policy settings (the defaults without a policy) and answer with the recorded run. A VACUUM that deletes
    is refused (409) until a dry run qualifies, and a table that is busy answers with a skipped run."""
    fqn = _need(p, catalog, schema, table, "CAN_EDIT")
    with common.errors():
        return maintenance.execute(fqn, body.operation, trigger="manual", actor=p["username"], actor_id=p["id"],
                                   dry_run=body.dry_run, engine=body.engine)


@router.get("/runs", **paged(None, mode="native", default=50, maximum=499))
def runs(request: Request, response: Response, table: str | None = None, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(read)):
    """Newest first, of the tables the caller may see. Each run has the counts and byte totals of its operation, never file names."""
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    if table:
        require_level(p, "table", table, "CAN_VIEW")
    def can_view(fqn: str) -> bool:
        return rbac.can_object(p["id"], "table", fqn, "CAN_VIEW")

    if not pager.active:
        return store.list_runs(table, limit, can_view, offset)
    # newest first by the unique id: runs recorded while someone pages never shift a page; the visibility check applies before the cut
    page, token = pg.keyset_finish(pager, store.list_runs(table, pager.size + 1, can_view, after=pg.sql_after(["id"], pager)), lambda r: [r["id"]])
    if token:
        response.headers[pg.NEXT_HEADER] = token
    return page


maintenance.start()
