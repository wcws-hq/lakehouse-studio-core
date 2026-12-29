# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SQL warehouses: named logical wrappers over an engine, with size, auto stop, scaling and lifecycle."""
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import diagnostics, workers
from app.pagination_routes import bounded, paged
from app.ai.vyx_audit import audit_assistant_run
from app.auth import permissions, rbac
from app.engines import EngineError, default_engine_name, engine_names
from app.engines.admin import admin_for
from app.routers.settings import audit, current_principal, require, store_errors
from app.routers.sql import ParamValue, bind_params, browser_rows, run_and_log, source_label
from app.stores import compute
from app.governance import compute_policy
from app.governance.rewrite import DataPolicyDenied
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/warehouses", tags=["warehouses"])
manage = require("warehouses.manage")
use = require("warehouses.use")


def _engine_in_use_elsewhere(engine: str, except_id: str) -> bool:
    return any(w["id"] != except_id and w["state"] in ("Starting", "Running") for w in compute.warehouses_for_engine(engine))


def _boot(wid: str) -> None:
    """Brings the bound engine up, then marks the warehouse Running. Failure returns it to Stopped with the reason."""
    w = compute.get_warehouse(wid)
    try:
        adm = admin_for(w["engine"])
        if adm.can_lifecycle:
            adm.start()
        elif not adm.is_ready():
            raise EngineError(f"engine {w['engine']} is not reachable: {adm.health()['detail']}")
    except EngineError as e:
        compute.set_state(wid, "Stopped", str(e))
        return
    compute.set_state(wid, "Running")


def _begin_start(w: dict[str, Any], background: bool) -> None:
    if not compute.transition(w["id"], "Stopped", "Starting"):
        return
    if background:
        threading.Thread(target=_boot, args=(w["id"],), daemon=True, name=f"warehouse-start-{w['id']}").start()
    else:
        _boot(w["id"])


def _halt(wid: str) -> dict[str, Any]:
    """Stops a warehouse and releases its engine when no other warehouse needs it. Raises Invalid/EngineError."""
    w = compute.get_warehouse(wid)
    if w["active_queries"]:
        raise compute.Invalid(f"{w['active_queries']} queries are running; wait for them to finish")
    if w["state"] == "Stopped":
        return w
    compute.set_state(wid, "Stopping")
    try:
        if not _engine_in_use_elsewhere(w["engine"], wid):
            adm = admin_for(w["engine"])
            if adm.can_lifecycle:
                adm.stop()
    finally:
        compute.set_state(wid, "Stopped")
    return compute.get_warehouse(wid)


def _wait_running(wid: str, timeout: float = 180) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        w = compute.get_warehouse(wid)
        if w["state"] == "Running":
            return w
        if w["state"] == "Stopped":
            raise compute.Conflict(w["last_error"] or "warehouse failed to start")
        if time.monotonic() > deadline:
            raise compute.Conflict("warehouse did not start in time")
        time.sleep(0.25)


# ---------- background maintenance ----------

def _reconcile() -> None:
    """After a server restart, in-flight transitions are void and engines that lost their process are not Running."""
    for w in compute.list_warehouses():
        if w["state"] in ("Starting", "Stopping"):
            compute.set_state(w["id"], "Stopped")
        elif w["state"] == "Running" and not admin_for(w["engine"]).is_ready():
            compute.set_state(w["id"], "Stopped")


def _reap_idle() -> None:
    now = datetime.now(timezone.utc)
    for w in compute.list_warehouses():
        if w["state"] != "Running" or not w["auto_stop_minutes"] or w["active_queries"]:
            continue
        idle_since = datetime.fromisoformat(w["last_active_at"] or w["started_at"] or w["updated_at"])
        if now - idle_since < timedelta(minutes=w["auto_stop_minutes"]):
            continue
        try:
            _halt(w["id"])
        except (settings_store.StoreError, EngineError) as e:
            diagnostics.capture("background", e, source="scheduler:warehouse-maintenance", context={"warehouse_id": w["id"], "stage": "auto_stop"})
            settings_store.record_audit("system", "warehouse.auto_stop", "warehouse", w["id"], w["name"], {"error": str(e)}, "failed")
        else:
            settings_store.record_audit("system", "warehouse.auto_stop", "warehouse", w["id"], w["name"],
                                        {"idle_minutes": w["auto_stop_minutes"]})


def _maintenance_loop() -> None:
    try:
        _reconcile()
    except Exception as e:  # noqa: BLE001 - the loop must survive transient engine or database errors
        diagnostics.capture("background", e, source="scheduler:warehouse-maintenance", context={"stage": "reconcile"})
    while True:
        time.sleep(10)
        try:
            _reap_idle()
        except Exception as e:  # noqa: BLE001
            diagnostics.capture("background", e, source="scheduler:warehouse-maintenance")


if workers.is_primary():
    threading.Thread(target=_maintenance_loop, daemon=True, name="warehouse-maintenance").start()


# ---------- API ----------

class WarehouseCreate(BaseModel):
    name: str
    engine: str
    type: str = "Serverless"
    size: str | None = None
    min_clusters: int = 1
    max_clusters: int = 1
    auto_stop_minutes: int | None = None
    tags: dict[str, str] | None = None
    start: bool = False


class WarehouseUpdate(BaseModel):
    name: str | None = None
    engine: str | None = None
    type: str | None = None
    size: str | None = None
    min_clusters: int | None = None
    max_clusters: int | None = None
    auto_stop_minutes: int | None = None
    tags: dict[str, str] | None = None


class ExecuteBody(BaseModel):
    statement: str
    row_limit: int = Field(1000, ge=1, le=100000)
    schema_name: str | None = None
    params: dict[str, ParamValue] = {}
    source: str | None = Field(None, max_length=40)  # history source label, e.g. "Vyx"; defaults to the warehouse name
    run_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,64}$")  # chosen by the client so it can stop this statement with POST /api/sql/cancel


def _check_engine(engine: str) -> None:
    if engine not in engine_names():
        raise HTTPException(status_code=400, detail=f"unknown engine: {engine}")


@router.get("/meta")
def meta(p: dict[str, Any] = Depends(current_principal)):
    s = settings_store.get_settings()
    return {"sizes": compute.SIZES, "types": compute.TYPES, "engines": engine_names(), "default_engine": default_engine_name(),
            "queries_per_cluster": compute.QUERIES_PER_CLUSTER, "max_clusters": compute.MAX_CLUSTERS_LIMIT,
            "defaults": {"size": s["warehouse_default_size"], "auto_stop_minutes": s["warehouse_default_auto_stop_minutes"]}}


def _my_level(p: dict[str, Any], w: dict[str, Any]) -> str | None:
    """The strongest level the caller holds on the warehouse (what the pages use to show Start, Stop, Edit and Permissions)."""
    return next((lv for lv in reversed(permissions.LEVELS["warehouse"]) if rbac.can_object(p["id"], "warehouse", w["id"], lv)), None)


@router.get("", **paged(None, ident=("id",)))
def list_warehouses(p: dict[str, Any] = Depends(current_principal)):
    return [{**w, "my_level": lv} for w in compute.list_warehouses() if (lv := _my_level(p, w)) is not None]


@router.post("", status_code=201)
def create_warehouse(body: WarehouseCreate, p: dict[str, Any] = Depends(manage)):
    _check_engine(body.engine)
    s = settings_store.get_settings()
    size = body.size or s["warehouse_default_size"]
    auto_stop = s["warehouse_default_auto_stop_minutes"] if body.auto_stop_minutes is None else body.auto_stop_minutes
    requested = compute_policy.warehouse_attrs({**body.model_dump(), "size": size, "auto_stop_minutes": auto_stop})
    compute_policy.enforce("warehouse.create", requested)
    if body.start:
        compute_policy.enforce("warehouse.start", requested)
    with store_errors():
        w = compute.create_warehouse(body.name, body.engine, body.type, size, body.min_clusters, body.max_clusters, auto_stop, p["username"], body.tags)
    audit(p, "warehouse.create", "warehouse", w["id"], w["name"],
          {k: w[k] for k in ("engine", "type", "size", "min_clusters", "max_clusters", "auto_stop_minutes")})
    if body.start:
        _begin_start(w, background=True)
        audit(p, "warehouse.start", "warehouse", w["id"], w["name"])
        w = compute.get_warehouse(w["id"])
    return w


@router.get("/{wid}")
def get_warehouse(wid: str, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        w = compute.get_warehouse(wid)
    _seen(p, w)
    return {**w, "stats": compute.query_stats(wid), "my_level": _my_level(p, w)}


@router.patch("/{wid}")
def update_warehouse(wid: str, body: WarehouseUpdate, p: dict[str, Any] = Depends(current_principal)):
    fields = body.model_dump(exclude_none=True)
    if "engine" in fields:
        _check_engine(fields["engine"])
    with store_errors():
        before = compute.get_warehouse(wid)
        _seen(p, before)
        _require_level(p, before, "CAN_MANAGE")
        compute_policy.enforce("warehouse.update", compute_policy.warehouse_attrs({**before, **fields}), resource_id=wid)
        w = compute.update_warehouse(wid, fields)
    changes = {k: {"from": before[k], "to": w[k]} for k in fields if before[k] != w[k]}
    audit(p, "warehouse.update", "warehouse", wid, w["name"], changes or None)
    return w


@router.delete("/{wid}")
def delete_warehouse(wid: str, p: dict[str, Any] = Depends(current_principal)):
    try:
        with store_errors():
            w = compute.get_warehouse(wid)
            _seen(p, w)
            _require_level(p, w, "CAN_MANAGE")
            _halt(wid)
            w = compute.delete_warehouse(wid)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit(p, "warehouse.delete", "warehouse", wid, w["name"])
    return {"ok": True}


@router.post("/{wid}/start")
def start_warehouse(wid: str, p: dict[str, Any] = Depends(current_principal)):
    """Anyone who can run statements on the warehouse (CAN_USE, CAN_MONITOR, CAN_MANAGE, its owner) may start it, as in Databricks."""
    with store_errors():
        w = compute.get_warehouse(wid)
        _seen(p, w)
        _require_level(p, w, "CAN_USE")
        if w["state"] in ("Starting", "Running"):
            return w  # starting what is already starting or running changes nothing
        if w["state"] != "Stopped":
            raise compute.Conflict(f"warehouse is {w['state']}")
    compute_policy.enforce("warehouse.start", compute_policy.warehouse_attrs(w), resource_id=wid)
    _begin_start(w, background=True)
    audit(p, "warehouse.start", "warehouse", wid, w["name"])
    return compute.get_warehouse(wid)


@router.post("/{wid}/stop")
def stop_warehouse(wid: str, p: dict[str, Any] = Depends(current_principal)):
    try:
        with store_errors():
            w = compute.get_warehouse(wid)
            _seen(p, w)
            _require_level(p, w, "CAN_MANAGE")
            if w["state"] not in ("Running", "Stopped"):
                raise compute.Conflict(f"warehouse is {w['state']}")
            out = _halt(wid)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit(p, "warehouse.stop", "warehouse", wid, w["name"])
    return out


@router.get("/{wid}/queries", **bounded("limit is clamped to 200 in the handler (max(1, min(limit, 200)))"))
def warehouse_queries(wid: str, limit: int = 50, p: dict[str, Any] = Depends(current_principal)):
    """Statements run on the warehouse. Other people's statements (and their literals) are listed only to the owner, administrators
    and holders of CAN_MONITOR on the warehouse; everyone else sees their own."""
    with store_errors():
        _seen(p, compute.get_warehouse(wid))
        rows = compute.recent_queries(wid, max(1, min(limit, 200)))
    if rbac.has_permission(p["id"], "admin.manage") or rbac.is_object_owner(p["id"], "warehouse", wid) or (rbac.acl_restricted("warehouse", wid) and rbac.can_object(p["id"], "warehouse", wid, "CAN_MONITOR")):
        return rows
    return [r for r in rows if r["user"] == p["username"]]


@router.get("/{wid}/monitoring")
def warehouse_monitoring(wid: str, minutes: int = 480, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        _seen(p, compute.get_warehouse(wid))
        return compute.monitoring(wid, minutes)


def _label(e: dict[str, str]) -> dict[str, Any]:
    if e["principal_kind"] == "group":
        g = settings_store.get_group(e["principal_id"])
        return {**e, "name": g["name"], "detail": f"{len(g['members'])} members"}
    u = settings_store.get_principal(e["principal_id"])
    return {**e, "name": u["display_name"] or u["username"], "detail": u["username"]}


def _seen(p: dict[str, Any], w: dict[str, Any]) -> None:
    """404 for a warehouse the person cannot view, the same answer as a missing one, so names cannot be probed."""
    if not rbac.can_object(p["id"], "warehouse", w["id"], "CAN_VIEW"):
        raise HTTPException(status_code=404, detail=f"warehouse not found: {w['id']}")


def _require_level(p: dict[str, Any], w: dict[str, Any], needed: str) -> None:
    """403 unless the resolver gives the principal `needed` on the warehouse (its creator and administrators always do; a warehouse with an empty permission
    list stays open to anyone holding the matching workspace role)."""
    if not rbac.can_object(p["id"], "warehouse", w["id"], needed):
        raise HTTPException(status_code=403, detail=f"requires {needed} on warehouse {w['name']}")


def _permissions(w: dict[str, Any]) -> dict[str, Any]:
    entries = []
    for e in sorted(rbac.share_entries("warehouse", w["id"]), key=lambda e: (e["principal_kind"], e["principal_id"])):
        try:
            entries.append(_label(e))
        except settings_store.StoreError:
            continue  # principal was deleted after the grant
    return {"owner": w["created_by"], "levels": permissions.LEVELS["warehouse"], "entries": entries, "restricted": bool(entries)}


class AclEntry(BaseModel):
    principal_kind: str
    principal_id: str
    level: str


class AclBody(BaseModel):
    entries: list[AclEntry]


@router.get("/{wid}/permissions", **paged("entries", ident=("principal_kind", "principal_id")))
def get_permissions(wid: str, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        w = compute.get_warehouse(wid)
        _seen(p, w)
        return _permissions(w)


@router.put("/{wid}/permissions")
def put_permissions(wid: str, body: AclBody, p: dict[str, Any] = Depends(current_principal)):
    with store_errors():
        w = compute.get_warehouse(wid)
        _seen(p, w)
        _require_level(p, w, "CAN_MANAGE")
        entries = [e.model_dump() for e in body.entries]
        for e in entries:
            _label(e)  # validates that the principal exists
        compute.replace_acl(wid, entries)
        out = _permissions(w)
    audit(p, "warehouse.permissions", "warehouse", wid, w["name"], {"entries": entries})
    return out


def open_warehouse(wid: str, p: dict[str, Any]) -> dict[str, Any]:
    """The warehouse `p` may run statements on: needs sql.execute and CAN_USE on it. Call inside `store_errors()`."""
    if not rbac.has_permission(p["id"], "sql.execute"):
        raise HTTPException(status_code=403, detail="requires permission sql.execute")
    w = compute.get_warehouse(wid)
    _require_level(p, w, "CAN_USE")
    return w


def wake_warehouse(w: dict[str, Any]) -> dict[str, Any]:
    """Resumes a stopped warehouse of any type (a statement, a job or an export starts it, as in Databricks) and waits until it runs. One that is stopping is waited for first."""
    deadline = time.monotonic() + 60
    while w["state"] == "Stopping" and time.monotonic() < deadline:
        time.sleep(0.25)
        w = compute.get_warehouse(w["id"])
    if w["state"] == "Stopped":
        compute_policy.enforce("warehouse.start", compute_policy.warehouse_attrs(w), resource_id=w["id"])
        _begin_start(w, background=False)
    return _wait_running(w["id"])


@router.post("/{wid}/execute")
def execute(wid: str, body: ExecuteBody, p: dict[str, Any] = Depends(use)):
    """Runs a statement on the warehouse's engine, recorded in Query History. A stopped warehouse is started first."""
    if not body.statement.strip():
        raise HTTPException(status_code=400, detail="Statement is empty")
    with store_errors():
        w = open_warehouse(wid, p)
        try:
            statement = bind_params(body.statement, body.params, w["engine"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        w = wake_warehouse(w)
        source = source_label(body.source, f"SQL warehouse {w['name']}")
        try:
            with compute.query_slot(wid, statement, p["username"]) as info:
                result = run_and_log(statement, engine=w["engine"], schema_name=body.schema_name, row_limit=body.row_limit, source=source, run_id=body.run_id)
                info["rows"] = result["row_count"]
        except DataPolicyDenied as e:
            audit_assistant_run(p, source, statement, w["engine"], "denied")
            raise HTTPException(status_code=403, detail=str(e))
        except EngineError as e:
            audit_assistant_run(p, source, statement, w["engine"], "failure")
            raise HTTPException(status_code=400, detail=str(e))
    audit_assistant_run(p, source, statement, w["engine"], "success", result["statement_id"])
    result["rows"] = browser_rows(result["rows"])
    return result
