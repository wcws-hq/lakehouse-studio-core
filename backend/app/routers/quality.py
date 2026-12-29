# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data quality: Great Expectations suites per table, runs, trends, failure drill-down and expectation proposals (see app/quality/)."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.pagination_routes import bounded, paged
from app.quality import common, profile, scheduler, suites
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import quality as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/quality", tags=["quality"])


class SuiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    table: str
    engine: str | None = None
    expectations: list[dict[str, Any]]
    sample_rows: int | None = None
    cron: str | None = None
    timezone: str = "UTC"
    paused: bool = False
    notify: bool = True


class SuitePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    expectations: list[dict[str, Any]] | None = None
    sample_rows: int | None = None
    cron: str | None = None
    timezone: str | None = None
    paused: bool | None = None
    notify: bool | None = None


class ProfileIn(BaseModel):
    table: str
    engine: str | None = None
    sample_rows: int | None = None


def _missing(e: store.Missing) -> HTTPException:
    return HTTPException(status_code=404, detail=str(e))


def _suite(p: dict[str, Any], suite_id: str, level: str) -> dict[str, Any]:
    """The suite, after a 404 for an unknown one and a 403 unless `p` holds `level` on its table (the resolver in auth/rbac.py)."""
    try:
        suite = store.get_suite(suite_id)
    except store.Missing as e:
        raise _missing(e) from e
    require_level(p, "table", suite["table_fqn"], level)
    return suite


def _managed(p: dict[str, Any], suite_id: str) -> dict[str, Any]:
    """The suite, after the table level (MODIFY) and then who may change it: its owner, an administrator or anyone who manages its table."""
    suite = _suite(p, suite_id, "CAN_EDIT")
    if not suites.can_manage(p, suite):
        raise HTTPException(status_code=403, detail=f"Only {suite['owner']}, an administrator or someone who manages {suite['table_fqn']} can change this suite. Create your own suite instead.")
    return suite


@router.get("/suites", **paged("suites", ident=("id",)))
def list_suites(table: str | None = None, p: dict[str, Any] = Depends(require("catalog.read"))):
    with common.errors():
        return {"suites": suites.listing(p, table)}


@router.post("/suites")
def create_suite(body: SuiteIn, p: dict[str, Any] = Depends(require("catalog.write"))):
    require_level(p, "table", body.table, "CAN_EDIT")
    with common.errors():
        suite = suites.create({**body.model_dump(exclude={"table"}), "table_fqn": body.table}, p)
    record_audit(p["username"], "quality.suite_create", "quality_suite", suite["id"], suite["name"],
                 {"table": suite["table_fqn"], "expectations": len(suite["expectations"]), "scheduled": bool(suite["cron"])}, actor_id=p["id"])
    return suites.detail(suite["id"], p)


@router.get("/suites/{suite_id}")
def get_suite(suite_id: str, p: dict[str, Any] = Depends(require("catalog.read"))):
    _suite(p, suite_id, "CAN_READ")
    try:
        return suites.detail(suite_id, p)
    except store.Missing as e:
        raise _missing(e) from e


@router.put("/suites/{suite_id}")
def update_suite(suite_id: str, body: SuitePatch, p: dict[str, Any] = Depends(require("catalog.write"))):
    changes = body.model_dump(exclude_unset=True)
    _managed(p, suite_id)
    try:
        with common.errors():
            suite = suites.update(suite_id, changes, p)
    except store.Missing as e:
        raise _missing(e) from e
    record_audit(p["username"], "quality.suite_update", "quality_suite", suite["id"], suite["name"], {"fields": sorted(changes)}, actor_id=p["id"])
    return suites.detail(suite_id, p)


@router.delete("/suites/{suite_id}")
def delete_suite(suite_id: str, p: dict[str, Any] = Depends(require("catalog.write"))):
    suite = _managed(p, suite_id)
    try:
        store.delete_suite(suite_id)
    except store.Missing as e:
        raise _missing(e) from e
    record_audit(p["username"], "quality.suite_delete", "quality_suite", suite_id, suite["name"], {"table": suite["table_fqn"]}, actor_id=p["id"])
    return {"deleted": suite_id}


@router.post("/suites/{suite_id}/run")
def run_suite(suite_id: str, p: dict[str, Any] = Depends(require("catalog.write"))):
    suite = _suite(p, suite_id, "CAN_READ")
    with common.errors():
        common.require_whole_table(suite["table_fqn"], "a run")  # a refused run is not recorded: it would notify the suite's owner of a failure nobody caused
        run = suites.run_suite(suite, "manual", p["username"])
    record_audit(p["username"], "quality.suite_run", "quality_suite", suite_id, suite["name"],
                 {"table": suite["table_fqn"], "status": run["status"], "failed": run["failed"], "evaluated": run["evaluated"]}, actor_id=p["id"])
    return suites.run_detail(run["id"], p)


@router.get("/suites/{suite_id}/runs", **paged("runs", mode="native", default=50, maximum=499))
def list_runs(request: Request, suite_id: str, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(require("catalog.read"))):
    pager = pg.from_request(request, default=50, maximum=499, exclusive=("offset",))
    suite = _suite(p, suite_id, "CAN_VIEW")
    hidden = common.numbers_hidden(p, suite["table_fqn"])
    if not pager.active:
        return {"runs": [suites.present_run(r, hidden, with_results=False) for r in store.list_runs(suite_id, limit, offset)]}
    # newest first by (started_at, rowid): runs recorded while someone pages never shift a page
    rows = store.keyed_runs(suite_id, pager.size + 1, after=pg.sql_after(["started_at", "rowid"], pager))
    page, token = pg.keyset_finish(pager, rows, lambda r: [r[1]["started_at"], r[0]])
    return {"runs": [suites.present_run(r, hidden, with_results=False) for _, r in page], **({pg.NEXT_TOKEN: token} if token else {})}


@router.get("/runs/{run_id}")
def get_run(run_id: str, p: dict[str, Any] = Depends(require("catalog.read"))):
    try:
        _suite(p, store.get_run(run_id)["suite_id"], "CAN_READ")
        return suites.run_detail(run_id, p)
    except store.Missing as e:
        raise _missing(e) from e


@router.get("/suites/{suite_id}/failures", **bounded("rows are cut to `limit`, clamped to 1..200 in quality.suites.failures"))
def failures(suite_id: str, expectation: str, limit: int = Query(20, ge=1, le=200), p: dict[str, Any] = Depends(require("catalog.read"))):
    _suite(p, suite_id, "CAN_READ")
    try:
        with common.errors():
            return suites.failures(suite_id, expectation, limit, p)
    except store.Missing as e:
        raise _missing(e) from e


@router.get("/trends", **paged("series", ident=("suite_id",)))
def trends(table: str | None = None, suite: str | None = None, days: int = Query(30, ge=1, le=365), p: dict[str, Any] = Depends(require("catalog.read"))):
    if suite:
        _suite(p, suite, "CAN_VIEW")
    try:
        return suites.trends(table, suite, days, p)
    except store.Missing as e:
        raise _missing(e) from e


@router.get("/summary", **paged("tables", ident=("table",)))
def summary(table: str | None = None, p: dict[str, Any] = Depends(require("catalog.read"))):
    return suites.summary(p, table)


@router.post("/profile")
def propose(body: ProfileIn, p: dict[str, Any] = Depends(require("catalog.write"))):
    require_level(p, "table", body.table, "CAN_READ")
    with common.errors():
        return profile.propose(body.table, body.engine, body.sample_rows)


scheduler.start()
