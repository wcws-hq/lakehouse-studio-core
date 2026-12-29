# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Anomaly monitors: scheduled collection of table metrics, PyOD scoring and anomaly handling (acknowledge, mute). See app/quality/anomaly.py.

Numbers derived from table data (observed and expected values, the series) are hidden from callers a row filter or column mask applies to,
because they are stored from the monitor owner's view of the table.
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.pagination_routes import bounded, paged
from app.quality import anomaly, anomaly_collect, common
from app.quality.common import QualityError
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import anomalies as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/anomalies", tags=["anomalies"])
read = require("catalog.read")
write = require("catalog.write")

Sensitivity = Literal["low", "medium", "high"]
Detector = Literal["ecod", "iforest"]
Status = Literal["open", "acknowledged", "muted", "resolved", "active"]


class MonitorIn(BaseModel):
    table: str = Field(min_length=1, max_length=400)
    engine: str | None = None
    metrics: list[str] | None = Field(default=None, description="metric keys; omitted means the defaults of the table")
    freshness_column: str | None = None
    interval_minutes: int = Field(default=60, ge=1, le=10080)
    detector: Detector = "ecod"
    sensitivity: Sensitivity = "medium"
    min_history: int = Field(default=24, ge=anomaly.MIN_HISTORY_FLOOR, le=500)
    cooldown_hours: float = Field(default=6, ge=0, le=720)
    enabled: bool = True


class MonitorPatch(BaseModel):
    metrics: list[str] | None = None
    freshness_column: str | None = None
    interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    detector: Detector | None = None
    sensitivity: Sensitivity | None = None
    min_history: int | None = Field(default=None, ge=anomaly.MIN_HISTORY_FLOOR, le=500)
    cooldown_hours: float | None = Field(default=None, ge=0, le=720)
    enabled: bool | None = None


class AckBody(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class MuteBody(BaseModel):
    metric: str = Field(min_length=1, max_length=300)
    hours: float | None = Field(default=None, gt=0, le=24 * 365, description="omitted mutes until it is lifted")
    note: str = Field(default="", max_length=500)


def _audit(p: dict[str, Any], verb: str, fqn: str, details: dict[str, Any]) -> None:
    record_audit(p["username"], f"anomalies.{verb}", "table", fqn, fqn, details, actor_id=p["id"])


def _can_manage(p: dict[str, Any], monitor: dict[str, Any]) -> bool:
    """The monitor's owner, an administrator, or anyone who manages its table (a monitor is a scheduled read of the table, so it is part of managing it)."""
    return monitor["owner"] == p["username"] or rbac.has_permission(p["id"], "admin.manage") or rbac.can_object(p["id"], "table", monitor["fqn"], "CAN_MANAGE")


def _monitor_or_404(p: dict[str, Any], monitor_id: int, level: str) -> dict[str, Any]:
    """The monitor, after a 404 for an unknown one and a 403 unless `p` holds `level` on its table (the resolver in auth/rbac.py)."""
    monitor = store.get_monitor(monitor_id)
    if monitor is None:
        raise HTTPException(status_code=404, detail="monitor not found")
    require_level(p, "table", monitor["fqn"], level)
    return monitor


def _managed(p: dict[str, Any], monitor_id: int, level: str) -> dict[str, Any]:
    monitor = _monitor_or_404(p, monitor_id, level)
    if not _can_manage(p, monitor):
        raise HTTPException(status_code=403, detail=f"Only {monitor['owner']} or an administrator can change this monitor.")
    return monitor


class _Hidden:
    """Per-request memo of which tables the caller must not see derived numbers of."""

    def __init__(self, p: dict[str, Any]) -> None:
        self.p, self.memo = p, {}

    def __call__(self, fqn: str) -> bool:
        if fqn not in self.memo:
            self.memo[fqn] = common.numbers_hidden(self.p, fqn)  # observed values are data: they need SELECT and no policy on the table
        return self.memo[fqn]


def _monitor_view(monitor: dict[str, Any], p: dict[str, Any], active: dict[int, dict[str, int]], mutes: dict[int, list[dict[str, Any]]]) -> dict[str, Any]:
    return {
        **monitor, "table": monitor["fqn"], "metric_labels": {k: anomaly_collect.describe(k) for k in monitor["metrics"]},
        "open": active.get(monitor["id"], {}), "mutes": mutes.get(monitor["id"], []), "can_manage": _can_manage(p, monitor),
        "scheduled": monitor["enabled"] and monitor["next_run_at"] is not None,
    }


def _views(p: dict[str, Any], fqn: str | None = None) -> list[dict[str, Any]]:
    store.expire_mutes(common.now_ms())
    active = store.active_by_monitor()
    mutes: dict[int, list[dict[str, Any]]] = {}
    for m in store.mutes_of():
        mutes.setdefault(m["monitor_id"], []).append(m)
    return [_monitor_view(m, p, active, mutes) for m in store.list_monitors(fqn) if rbac.can_object(p["id"], "table", m["fqn"], "CAN_VIEW")]


def _anomaly_view(row: dict[str, Any], hidden: _Hidden) -> dict[str, Any]:
    out = {**row, **anomaly_collect.describe(row["metric"]), "values_hidden": hidden(row["fqn"])}
    if out["values_hidden"]:
        out.update(observed=None, expected=None, lower=None, upper=None)
    return out


@router.get("/metrics", **bounded("one descriptor object: the metric catalogue of a single table (a fixed handful of table metrics plus five per column); `max_columns` limits what a monitor measures"))
def metrics_catalog(table: str, engine: str | None = None, p: dict[str, Any] = Depends(read)):
    """The metrics a table offers, with the defaults a new monitor starts from."""
    with common.errors():
        common.split_fqn(table)
        require_level(p, "table", table, "CAN_VIEW")
        return {"table": table, **anomaly_collect.catalog(engine, table), "max_columns": anomaly_collect.MAX_COLUMNS,
                "min_history_floor": anomaly.MIN_HISTORY_FLOOR}


@router.get("/monitors", **paged(None, ident=("id",)))
def list_monitors(table: str | None = None, p: dict[str, Any] = Depends(read)):
    return _views(p, table)


@router.post("/monitors", status_code=201)
def create_monitor(body: MonitorIn, p: dict[str, Any] = Depends(write)):
    fqn = body.table.strip()
    require_level(p, "table", fqn, "CAN_MANAGE")  # Databricks: MANAGE to turn monitoring on; the series is read on a schedule as the creator, so it is part of managing the table
    with common.errors():
        common.split_fqn(fqn)
        common.require_whole_table(fqn, "a monitor")
        metrics, freshness = anomaly_collect.validate_metrics(body.engine, fqn, body.metrics, body.freshness_column)
        try:
            monitor_id = store.create_monitor({
                "fqn": fqn, "engine": body.engine, "owner": p["username"], "enabled": body.enabled, "metrics": metrics, "freshness_column": freshness,
                "interval_minutes": body.interval_minutes, "detector": body.detector, "sensitivity": body.sensitivity,
                "min_history": body.min_history, "cooldown_hours": body.cooldown_hours}, common.now_ms())
        except ValueError as e:
            raise QualityError(str(e), 409) from e
    _audit(p, "monitor_create", fqn, {"monitor": monitor_id, "metrics": len(metrics), "interval_minutes": body.interval_minutes,
                                      "detector": body.detector, "sensitivity": body.sensitivity})
    return next(v for v in _views(p, fqn) if v["id"] == monitor_id)


@router.put("/monitors/{monitor_id}")
def update_monitor(monitor_id: int, body: MonitorPatch, p: dict[str, Any] = Depends(write)):
    monitor = _managed(p, monitor_id, "CAN_EDIT")
    given = body.model_fields_set
    changes: dict[str, Any] = {k: getattr(body, k) for k in ("interval_minutes", "detector", "sensitivity", "min_history", "cooldown_hours", "enabled")
                               if k in given and getattr(body, k) is not None}
    now = common.now_ms()
    with common.errors():
        if "metrics" in given or "freshness_column" in given:
            metrics = body.metrics if "metrics" in given and body.metrics is not None else monitor["metrics"]
            freshness = body.freshness_column if "freshness_column" in given else monitor["freshness_column"]
            changes["metrics"], changes["freshness_column"] = anomaly_collect.validate_metrics(monitor["engine"], monitor["fqn"], metrics, freshness)
    after = {**monitor, **changes}
    if after["enabled"] and (not monitor["enabled"] or "interval_minutes" in changes):
        changes["next_run_at"] = now + (0 if not monitor["enabled"] else anomaly.interval_ms(after))
    elif not after["enabled"]:
        changes["next_run_at"] = None
    store.update_monitor(monitor_id, changes, now)
    _audit(p, "monitor_update", monitor["fqn"], {"monitor": monitor_id, "fields": sorted(k for k in changes if k != "next_run_at")})
    return next(v for v in _views(p, monitor["fqn"]) if v["id"] == monitor_id)


@router.delete("/monitors/{monitor_id}")
def delete_monitor(monitor_id: int, p: dict[str, Any] = Depends(write)):
    monitor = _managed(p, monitor_id, "CAN_EDIT")
    store.delete_monitor(monitor_id)
    _audit(p, "monitor_delete", monitor["fqn"], {"monitor": monitor_id})
    return {"deleted": monitor_id}


@router.post("/monitors/{monitor_id}/collect")
def collect_now(monitor_id: int, p: dict[str, Any] = Depends(write)):
    """Collect the metrics now and score the new points (the scheduled collection does the same). It runs as the monitor's owner, as the schedule does, so an administrator's
    view of the table never lands in a series that the owner's view built."""
    monitor = _managed(p, monitor_id, "CAN_READ")
    with common.errors(), common.as_owner_of(monitor["owner"], p):
        out = anomaly.collect(monitor_id)
    _audit(p, "collect", monitor["fqn"], {"monitor": monitor_id, "collected": out["collected"], "new_anomalies": out["new_anomalies"]})
    return out


@router.get("/monitors/{monitor_id}/series", **paged("points", ident=("ts",)))
def metric_series(monitor_id: int, metric: str, days: int = Query(default=7, ge=1, le=365), p: dict[str, Any] = Depends(read)):
    """Points of one metric with their scores, the expected band and the anomalies of that metric. Values are withheld from restricted callers."""
    monitor = _monitor_or_404(p, monitor_id, "CAN_VIEW")
    since = common.now_ms() - days * 86_400_000
    hidden = _Hidden(p)(monitor["fqn"])
    points = store.series(monitor_id, metric, since)
    if hidden:
        points = [{**pt, "value": None, "expected": None, "lower": None, "upper": None} for pt in points]
    episodes = [_anomaly_view(a, lambda _f: hidden) for a in store.list_anomalies(fqn=None, status=None, severity=None, monitor_id=monitor_id, limit=500)
                if a["metric"] == metric and a["last_ts"] >= since]
    return {"monitor_id": monitor_id, "table": monitor["fqn"], "metric": metric, **anomaly_collect.describe(metric), "values_hidden": hidden,
            "min_history": monitor["min_history"], "points": points, "anomalies": episodes}


@router.post("/monitors/{monitor_id}/mute")
def mute_metric(monitor_id: int, body: MuteBody, p: dict[str, Any] = Depends(write)):
    """Mute a metric for some hours (or until it is lifted). Anomalies keep being recorded but raise no notification."""
    monitor = _monitor_or_404(p, monitor_id, "CAN_READ")
    if body.metric not in monitor["metrics"]:
        raise HTTPException(status_code=404, detail=f"this monitor does not measure '{body.metric}'")
    now = common.now_ms()
    until = None if body.hours is None else now + int(body.hours * 3_600_000)
    store.set_mute(monitor_id, body.metric, until, body.note.strip(), p["username"], now)
    _audit(p, "mute", monitor["fqn"], {"monitor": monitor_id, "metric": body.metric, "hours": body.hours})
    return {"metric": body.metric, "until_ms": until}


@router.delete("/monitors/{monitor_id}/mute")
def unmute_metric(monitor_id: int, metric: str, p: dict[str, Any] = Depends(write)):
    monitor = _monitor_or_404(p, monitor_id, "CAN_READ")
    if not store.clear_mute(monitor_id, metric):
        raise HTTPException(status_code=404, detail=f"'{metric}' is not muted")
    _audit(p, "unmute", monitor["fqn"], {"monitor": monitor_id, "metric": metric})
    return {"metric": metric}


@router.get("", **paged(None, mode="native", default=200, maximum=1000))
def list_anomalies(request: Request, table: str | None = None, status: Status | None = None, severity: Literal["low", "medium", "high", "critical"] | None = None,
                   monitor_id: int | None = None, limit: int = Query(default=200, ge=1, le=1000), p: dict[str, Any] = Depends(read)):
    """Anomalies, newest first. `status=active` is open, acknowledged and muted together."""
    store.expire_mutes(common.now_ms())
    if table:
        require_level(p, "table", table, "CAN_VIEW")
    hidden = _Hidden(p)
    pager = pg.from_request(request, default=200, maximum=1000)
    if not pager.active:
        return [_anomaly_view(a, hidden) for a in store.list_anomalies(fqn=table, status=status, severity=severity, monitor_id=monitor_id, limit=limit)
                if rbac.can_object(p["id"], "table", a["fqn"], "CAN_VIEW")]
    # page_size / page_token: newest first by (last_ts, id). Rows the caller may not see are dropped before the page is cut, fetching further batches until it is full.
    shown: list[dict[str, Any]] = []
    after = pg.sql_after(["last_ts", "id"], pager)
    batch = max(pager.size + 1, 200)
    while len(shown) <= pager.size:
        rows = store.list_anomalies(fqn=table, status=status, severity=severity, monitor_id=monitor_id, limit=batch, after=after)
        for a in rows:
            if rbac.can_object(p["id"], "table", a["fqn"], "CAN_VIEW"):
                shown.append(a)
                if len(shown) > pager.size:
                    break
        if len(rows) < batch:
            break
        after = ("(last_ts, id) < (?, ?)", [rows[-1]["last_ts"], rows[-1]["id"]])
    page, token = pg.keyset_finish(pager, shown, lambda a: [a["last_ts"], a["id"]])
    return JSONResponse([_anomaly_view(a, hidden) for a in page], headers={pg.NEXT_HEADER: token} if token else None)


@router.post("/{anomaly_id}/acknowledge")
def acknowledge(anomaly_id: int, body: AckBody, p: dict[str, Any] = Depends(write)):
    row = store.get_anomaly(anomaly_id)
    if row is None:
        raise HTTPException(status_code=404, detail="anomaly not found")
    require_level(p, "table", row["fqn"], "CAN_READ")
    if not store.acknowledge(anomaly_id, p["username"], (body.note or "").strip() or None, common.now_ms()):
        raise HTTPException(status_code=409, detail=f"this anomaly is {row['status']}, so there is nothing to acknowledge")
    _audit(p, "acknowledge", row["fqn"], {"anomaly": anomaly_id, "metric": row["metric"]})
    return _anomaly_view(store.get_anomaly(anomaly_id) or row, _Hidden(p))


anomaly.register()
