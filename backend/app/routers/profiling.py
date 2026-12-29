# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data profiling of a table: its configuration (snapshot or time series, schedule, sample cap), runs, the profile metrics of a run and its drift from the run before.
See app/quality/profiling.py.

Who may do what, on the table (the resolver in app/auth/rbac.py decides every level):

* Set up, change, run or delete a profile: MANAGE (and `catalog.write`). A run is made as the table's owner, as the schedule is, so one history is never fed by two views.
* Read the settings and the figures: SELECT. A person a row filter or column mask applies to, or one without SELECT, gets no number from a stored run (it was measured on the
  whole table, by the owner): the answers carry `values_hidden` and leave the numbers out, as the anomaly series do.
* BROWSE: that a profile exists, whether it ran and when. Nothing else.
"""
import threading
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.governance import context as governance
from app.pagination_routes import bounded, paged
from app.quality import common, profiling
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import profiling as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/profiling", tags=["profiling"])
read = require("catalog.read")
write = require("catalog.write")

_HEALTH = ("id", "status", "trigger", "started_at", "finished_at", "mode", "window_start", "window_end")
_RUN_HIDDEN = ("fqn", "engine", "slot")


class ConfigIn(BaseModel):
    mode: Literal["snapshot", "time_series"]
    timestamp_column: str | None = Field(default=None, max_length=300)
    granularity: str | None = Field(default=None, max_length=30)
    sample_rows: int | None = None
    cron: str | None = Field(default=None, max_length=200)
    timezone: str = Field(default="UTC", max_length=64)
    enabled: bool = True
    engine: str | None = Field(default=None, max_length=100)


def _audit(p: dict[str, Any], verb: str, fqn: str, details: dict[str, Any]) -> None:
    record_audit(p["username"], f"profiling.{verb}", "table", fqn, fqn, details, actor_id=p["id"])


def _fqn(catalog: str, schema: str, table: str) -> str:
    fqn = f"{catalog}.{schema}.{table}"
    with common.errors():
        common.split_fqn(fqn)
    return fqn


def _run_view(run: dict[str, Any] | None, hidden: bool) -> dict[str, Any] | None:
    """A run as the caller may see it: everyone who may browse the table sees that it ran and how it ended; the numbers and the error text need SELECT and no policy."""
    if run is None:
        return None
    if hidden:
        return {k: run[k] for k in _HEALTH}
    return {k: v for k, v in run.items() if k not in _RUN_HIDDEN}


def _metric_view(m: dict[str, Any]) -> dict[str, Any]:
    dist, rows = m["distribution"] or [], m["distribution_rows"] or 0
    return {**m, "top_values": [{"value": v, "count": n, "share": n / rows if rows else None} for v, n in dist[:profiling.TOP_VALUES]]}


def _state(p: dict[str, Any], fqn: str) -> dict[str, Any]:
    cfg = store.get_config(fqn)
    can_manage = rbac.can_object(p["id"], "table", fqn, "CAN_MANAGE")
    can_read = rbac.can_object(p["id"], "table", fqn, "CAN_READ")
    hidden = common.numbers_hidden(p, fqn)
    details = can_read or can_manage
    return {
        "table": fqn, "exists": cfg is not None, "can_manage": can_manage, "can_read": can_read, "values_hidden": hidden,
        "config": cfg if details else None,
        "latest": _run_view(store.latest_run(fqn, None), hidden or not details),
        "latest_success": _run_view(store.latest_run(fqn), hidden or not details),
        "running": store.running_run(fqn) if details else None,
        "options": {**profiling.options(), "time_columns": profiling.time_columns(cfg["engine"] if cfg else None, fqn)} if can_manage else None,
    }


def _view_run(fqn: str, run_id: int | None) -> dict[str, Any] | None:
    """The run asked for (404 when it belongs to another table), else the newest successful one, or None before any run."""
    if run_id is None:
        return store.latest_run(fqn)
    run = store.get_run(run_id)
    if run is None or run["fqn"] != fqn:
        raise HTTPException(status_code=404, detail="run not found")
    return run


@router.get("/{catalog}/{schema}/{table}")
def get_profile(catalog: str, schema: str, table: str, p: dict[str, Any] = Depends(read)):
    """The profile of a table: its settings, the newest run and the newest successful one, and what the caller may do."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_VIEW")
    return _state(p, fqn)


@router.put("/{catalog}/{schema}/{table}")
def save_profile(catalog: str, schema: str, table: str, body: ConfigIn, p: dict[str, Any] = Depends(write)):
    """Create or change the profile of a table. Saving the same settings twice changes nothing."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_MANAGE")  # the schedule reads the table on its own, as the table's owner: setting one is part of managing it
    now = common.now_ms()
    with common.errors():
        cfg = profiling.normalize(body.model_dump(), fqn, store.get_config(fqn), common.owner_of(fqn) or p["username"], now)
        store.save_config(fqn, cfg, now)
    _audit(p, "config", fqn, {"mode": cfg["mode"], "granularity": cfg["granularity"], "sample_rows": cfg["sample_rows"], "cron": cfg["cron"], "enabled": cfg["enabled"]})
    return _state(p, fqn)


@router.delete("/{catalog}/{schema}/{table}")
def delete_profile(catalog: str, schema: str, table: str, p: dict[str, Any] = Depends(write)):
    """Remove the profile with its runs, metrics and drift."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_MANAGE")
    if not store.delete_profile(fqn):
        raise HTTPException(status_code=404, detail="this table has no profile")
    _audit(p, "delete", fqn, {})
    return {"deleted": fqn}


@router.post("/{catalog}/{schema}/{table}/run", status_code=202)
def run_now(catalog: str, schema: str, table: str, p: dict[str, Any] = Depends(write)):
    """Start a run in the background as the table's owner, as the schedule does. 409 while one is running; poll `GET .../runs` for its end."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_MANAGE")
    cfg = store.get_config(fqn)
    if cfg is None:
        raise HTTPException(status_code=404, detail="this table has no profile: set one up first")
    with common.errors(), common.as_owner_of(cfg["owner"], p):
        run_id = profiling.begin(cfg, "manual", p["username"])
        threading.Thread(target=governance.thread_target(profiling.execute), args=(run_id, cfg), daemon=True, name=f"profile-{run_id}").start()
    _audit(p, "run", fqn, {"run": run_id, "mode": cfg["mode"]})
    return {"id": run_id, "status": "running"}


@router.get("/{catalog}/{schema}/{table}/runs", **paged("runs", mode="native", default=30, maximum=199))
def list_runs(request: Request, catalog: str, schema: str, table: str, limit: int = Query(default=30, ge=1, le=200), offset: int = Query(default=0, ge=0), p: dict[str, Any] = Depends(read)):
    pager = pg.from_request(request, default=30, maximum=199, exclusive=("offset",))
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_VIEW")
    hidden = common.numbers_hidden(p, fqn)
    if not pager.active:
        return {"table": fqn, "values_hidden": hidden, "runs": [_run_view(r, hidden) for r in store.list_runs(fqn, limit, offset)]}
    # newest first by the unique id: runs recorded while someone pages never shift a page
    page, token = pg.keyset_finish(pager, store.list_runs(fqn, pager.size + 1, after=pg.sql_after(["id"], pager)), lambda r: [r["id"]])
    return {"table": fqn, "values_hidden": hidden, "runs": [_run_view(r, hidden) for r in page], **({pg.NEXT_TOKEN: token} if token else {})}


@router.get("/{catalog}/{schema}/{table}/metrics", **paged("columns", ident=("column",)))
def get_metrics(catalog: str, schema: str, table: str, run_id: int | None = None, p: dict[str, Any] = Depends(read)):
    """The profile metrics of a run (the newest successful one by default): a row per column."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_VIEW")
    hidden = common.numbers_hidden(p, fqn)
    run = _view_run(fqn, run_id)
    return {"table": fqn, "values_hidden": hidden, "run": _run_view(run, hidden),
            "columns": [] if hidden or run is None else [_metric_view(m) for m in store.metrics_of(run["id"])]}


@router.get("/{catalog}/{schema}/{table}/drift", **paged("columns", ident=("column",)))
def get_drift(catalog: str, schema: str, table: str, run_id: int | None = None, p: dict[str, Any] = Depends(read)):
    """How a run differs from the run before it (the newest successful run by default), per column."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_VIEW")
    hidden = common.numbers_hidden(p, fqn)
    run = _view_run(fqn, run_id)
    previous = store.previous_comparable(run) if run is not None and run["status"] == "success" else None
    columns = [] if hidden or run is None or previous is None else store.drift_of(run["id"])
    return {"table": fqn, "values_hidden": hidden, "run": _run_view(run, hidden), "compared": _run_view(previous, hidden), "columns": columns,
            "row_count_delta": None if hidden or not columns else columns[0]["row_count_delta"]}


@router.get("/{catalog}/{schema}/{table}/trend", **bounded("`limit` is capped at 200 by the query parameter (`le=200`, default 60); the points are the newest successful runs"))
def get_trend(catalog: str, schema: str, table: str, column: str | None = Query(default=None, max_length=300), limit: int = Query(default=60, ge=2, le=200),
              p: dict[str, Any] = Depends(read)):
    """The row count of each successful run, oldest first, and with `column` its null share, distinct count and mean in each run."""
    fqn = _fqn(catalog, schema, table)
    require_level(p, "table", fqn, "CAN_VIEW")
    hidden = common.numbers_hidden(p, fqn)
    points = [] if hidden else [{"run_id": r["id"], "at": r["finished_at"], "window_start": r["window_start"], "row_count": r["row_count"], "rows_profiled": r["rows_profiled"],
                                 "sampled": r["sampled"], "column_status": r["column_status"], "percent_null": r["percent_null"], "distinct_count": r["distinct_count"],
                                 "avg": r["avg"]} for r in store.history(fqn, column, limit)]
    return {"table": fqn, "column": column, "values_hidden": hidden, "points": points}


profiling.register()
