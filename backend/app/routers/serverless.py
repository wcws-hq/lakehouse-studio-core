# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serverless compute: pools (templates), their clusters, runs, lifecycle actions, cost guard and SkyPilot previews.

Work arrives from job tasks (run_on a pool), SQL warehouses (engine serverless:<pool>) and the manual run on a pool's page.
See app/serverless/README.md for the design and what was verified.
"""
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from app import pagination as pg
from app.auth import rbac
from app.pagination_routes import bounded, paged
from app.routers import dbt as dbt_router
from app.routers.settings import audit, current_principal, require, store_errors
from app.serverless import bundle as bundles
from app.serverless import engine as serverless_engine
from app.serverless import service, skypilot
from app.serverless.base import BACKEND_OF, BackendError
from app.serverless.credentials import CredentialError
from app.stores import cloud as cloud_store
from app.stores import compute as warehouses
from app.stores import serverless as store
from app.stores.settings import Conflict, Invalid

router = APIRouter(prefix="/api/serverless", tags=["serverless"])
manage = require("engines.manage")

serverless_engine.sync()
service.start_monitor()


@contextmanager
def _errors() -> Iterator[None]:
    """Map service failures to HTTP errors on top of the store errors."""
    try:
        with store_errors():
            yield
    except service.GuardRefused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except CredentialError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except BackendError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


class PoolBody(BaseModel):
    name: str
    kind: str
    connection_id: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class PoolUpdate(BaseModel):
    name: str | None = None
    connection_id: str | None = None
    config: dict[str, Any] | None = None


class StopBody(BaseModel):
    force: bool = False


class RunBody(BaseModel):
    kind: Literal["sql", "shell", "python", "dbt"]
    config: dict[str, Any]


def _may_see_run(p: dict[str, Any], run: dict[str, Any]) -> bool:
    """Run logs and output files can hold command output and data, so they belong to pool managers and to the person who started the run."""
    return rbac.has_permission(p["id"], "engines.manage") or run["actor"] == p["username"]


_CODE_KINDS = {"python": ("code.execute",), "dbt": ("code.execute",), "shell": ("code.execute", "shell.execute")}  # what a run of each kind needs besides engines.manage; SQL runs as a statement


def _require_code(p: dict[str, Any], kind: str) -> None:
    for needed in _CODE_KINDS.get(kind, ()):
        if not rbac.has_permission(p["id"], needed):
            raise HTTPException(status_code=403, detail=f"You cannot run a {kind} on a pool: the {needed} permission is missing from your role. A workspace administrator can grant it.")


def _engine_in_use(pool: dict[str, Any]) -> list[str]:
    return [w["name"] for w in warehouses.warehouses_for_engine(serverless_engine.engine_name(pool["name"]))]


# ---------------------------------------------------------------- catalog of what can be created

@router.get("/meta")
def meta(p: dict[str, Any] = Depends(current_principal)):
    out = service.supported_clouds()
    connections: dict[str, list[dict[str, Any]]] = {}
    for c in cloud_store.list_connections():
        connections.setdefault(c["provider"], []).append({"id": c["id"], "name": c["name"], "status": c["status"]})
    out["connections"] = connections
    out["defaults"] = {k: v for k, v in service.DEFAULTS.items()}
    return out


# ---------------------------------------------------------------- pools

@router.get("/pools", **paged(None, ident=("id",)))
def list_pools(p: dict[str, Any] = Depends(current_principal)):
    return [service.present_pool(x) for x in store.list_pools()]


@router.post("/pools", status_code=201)
def create_pool(body: PoolBody, p: dict[str, Any] = Depends(manage)):
    with _errors():
        name, connection_id, config = service.normalize_pool(body.name, body.kind, body.connection_id, body.config)
        pool = store.create_pool(name, body.kind, connection_id, config, p["username"])
    serverless_engine.sync()
    store.add_event(pool["id"], None, "pool.created", f"Pool {name} created by {p['username']}", {"kind": body.kind})
    audit(p, "serverless.pool_create", "serverless_pool", pool["id"], name, {"kind": body.kind, "connection": connection_id,
          "max_workers": config["max_workers"], "idle_minutes": config["idle_minutes"], "max_daily_spend": config["max_daily_spend"]})
    return service.present_pool(pool, detail=True)


@router.get("/pools/{pid}")
def get_pool(pid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        pool = store.get_pool(pid)
        out = service.present_pool(pool, detail=True)
        out["cluster_list"] = [service.present_cluster(c) for c in store.list_clusters(pid, include_down=False)]
        out["budget"] = service.budget(pool)
    return out


@router.put("/pools/{pid}")
def update_pool(pid: str, body: PoolUpdate, p: dict[str, Any] = Depends(manage)):
    with _errors():
        pool = store.get_pool(pid)
        name, connection_id, config = service.normalize_pool(body.name or pool["name"], pool["kind"], body.connection_id if body.connection_id is not None else pool["connection_id"],
                                                             {**pool["config"], **(body.config or {})})
        if name.lower() != pool["name"].lower() and _engine_in_use(pool):
            raise Conflict(f"SQL warehouse(s) {', '.join(_engine_in_use(pool))} use this pool by name; rename is blocked until they use another engine")
        changed = {k: {"from": pool["config"].get(k), "to": config[k]} for k in config if pool["config"].get(k) != config[k] and k != "setup"}
        updated = store.update_pool(pid, name, connection_id, config)
    serverless_engine.sync()
    store.add_event(pid, None, "pool.updated", f"Pool updated by {p['username']}; running clusters keep their old settings until they restart", {"changed": list(changed)})
    audit(p, "serverless.pool_update", "serverless_pool", pid, name, {"changed": changed})
    return service.present_pool(updated, detail=True)


@router.delete("/pools/{pid}")
def delete_pool(pid: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        pool = store.get_pool(pid)
        if _engine_in_use(pool):
            raise Conflict(f"SQL warehouse(s) {', '.join(_engine_in_use(pool))} use this pool; delete or rebind them first")
        service.delete_pool(pid, p["username"])
    serverless_engine.sync()
    return {"ok": True}


@router.get("/pools/{pid}/estimate")
def estimate(pid: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        pool = store.get_pool(pid)
        return {**service.backend_for(pool).estimate(pool), "budget": service.budget(pool)}


@router.get("/pools/{pid}/task-yaml")
def task_yaml(pid: str, p: dict[str, Any] = Depends(current_principal)):
    """The SkyPilot task YAML that launches this pool's cluster, and the one a task run submits to it."""
    with _errors():
        pool = store.get_pool(pid)
        if BACKEND_OF[pool["kind"]] != "skypilot":
            raise Invalid("only cloud pools are launched with SkyPilot")
        return {"provision": skypilot.task_yaml_for(pool), "run": skypilot.task_yaml_for(pool, run_id=0, bundle=Path("<bundle>")), "infra": skypilot.resource_spec(pool, skypilot.connection(pool))["infra"]}


@router.post("/pools/{pid}/check")
def check(pid: str, p: dict[str, Any] = Depends(manage)):
    """`sky check` for this pool's cloud, with the connection's credentials written for the duration of the call."""
    with _errors():
        pool = store.get_pool(pid)
        if BACKEND_OF[pool["kind"]] != "skypilot":
            raise Invalid("only cloud pools are checked with SkyPilot")
        result = skypilot.BACKEND.check(pool)
    audit(p, "serverless.pool_check", "serverless_pool", pid, pool["name"], {"enabled": result["enabled"]})
    return result


@router.post("/pools/{pid}/plan")
def plan(pid: str, p: dict[str, Any] = Depends(manage)):
    """`sky launch --dryrun`: SkyPilot's optimizer plan for the pool's task. Nothing is created in the cloud."""
    with _errors():
        pool = store.get_pool(pid)
        if BACKEND_OF[pool["kind"]] != "skypilot":
            raise Invalid("only cloud pools are planned with SkyPilot")
        result = skypilot.BACKEND.plan(pool)
        result["task_yaml"] = skypilot.task_yaml_for(pool)
    audit(p, "serverless.pool_plan", "serverless_pool", pid, pool["name"], {"ok": result["ok"]})
    return result


@router.post("/pools/{pid}/start", status_code=202)
def start(pid: str, p: dict[str, Any] = Depends(manage)):
    with _errors():
        cluster = service.start_pool(pid, p["username"])
    return service.present_cluster(cluster)


@router.post("/pools/{pid}/run", status_code=202)
def manual_run(pid: str, body: RunBody, p: dict[str, Any] = Depends(manage)):
    """Run a command or query on the pool now, from its page. The run appears in the pool's run list with its log. A Python script, a dbt command and a shell command run the
    person's own code on the pool's host (this server, for a local pool), so they need `code.execute` (and `shell.execute` for a shell) on top of managing the pool."""
    _require_code(p, body.kind)
    with _errors():
        pool = store.get_pool(pid)
        if body.kind == "sql" and not str(body.config.get("statement", "")).strip():
            raise Invalid("enter a SQL statement")
        if body.kind == "shell" and not str(body.config.get("command", "")).strip():
            raise Invalid("enter a command")
        if body.kind == "python" and not str(body.config.get("code", "")).strip():
            raise Invalid("enter a Python script")
        if body.kind == "dbt":
            try:
                dbt_router.DbtSpec.model_validate(body.config)
            except ValidationError as e:
                first = e.errors()[0]
                raise Invalid(f"dbt {'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from e
        run_id = store.create_run(pid, body.kind, f"manual {body.kind}", p["username"])
    audit(p, "serverless.run", "serverless_pool", pid, pool["name"], {"serverless_run": run_id, "type": body.kind})
    threading.Thread(target=service.run_on_pool, args=(pid, body.kind, body.config, {}), kwargs={"actor": p["username"], "run_id": run_id, "label": f"manual {body.kind}"},
                     daemon=True, name=f"serverless-run-{run_id}").start()
    return {"run_id": run_id}


# ---------------------------------------------------------------- clusters

@router.get("/pools/{pid}/clusters", **bounded("store.list_clusters caps at 200 rows (limit=200 default, newest first)"))
def clusters(pid: str, include_down: bool = False, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        store.get_pool(pid)
    return [service.present_cluster(c) for c in store.list_clusters(pid, include_down=include_down)]


@router.post("/clusters/{cid}/stop")
def stop_cluster(cid: str, body: StopBody, p: dict[str, Any] = Depends(manage)):
    with _errors():
        return service.present_cluster(service.stop_cluster(cid, "stop", p["username"], body.force))


@router.post("/clusters/{cid}/down")
def down_cluster(cid: str, body: StopBody, p: dict[str, Any] = Depends(manage)):
    with _errors():
        return service.present_cluster(service.stop_cluster(cid, "down", p["username"], body.force))


# ---------------------------------------------------------------- events and runs

@router.get("/pools/{pid}/events", **paged(None, mode="native", default=100, maximum=499))
def events(request: Request, response: Response, pid: str, limit: int = 100, offset: int = Query(0, ge=0), cluster: str | None = None,
           p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=100, maximum=499, exclusive=("offset",))
    with _errors():
        store.get_pool(pid)
    if pager.active:  # page_size / page_token: newest first by the unique id, so events written while someone pages never shift a page
        rows, token = pg.keyset_finish(pager, store.list_events(pid, cluster, pager.size + 1, 0, pg.sql_after(["id"], pager)), lambda e: [e["id"]])
        if token:
            response.headers[pg.NEXT_HEADER] = token
        return rows
    return store.list_events(pid, cluster, max(1, min(limit, 500)), offset)


@router.get("/pools/{pid}/runs", **paged(None, mode="native", default=50, maximum=199))
def runs(request: Request, response: Response, pid: str, limit: int = 50, offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(current_principal)):
    pager = pg.from_request(request, default=50, maximum=199, exclusive=("offset",))
    with _errors():
        store.get_pool(pid)
    actor = None if rbac.has_permission(p["id"], "engines.manage") else p["username"]
    if pager.active:  # page_size / page_token: newest first by the unique id, so runs queued while someone pages never shift a page; the actor filter applies before the cut
        rows, token = pg.keyset_finish(pager, store.list_runs(pid, limit=pager.size + 1, actor=actor, after=pg.sql_after(["id"], pager)), lambda r: [r["id"]])
        if token:
            response.headers[pg.NEXT_HEADER] = token
        return rows
    return store.list_runs(pid, limit=max(1, min(limit, 200)), offset=offset, actor=actor)


@router.get("/runs/{rid}")
def run_detail(rid: int, offset: int = 0, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        found = store.get_run(rid, max(0, offset))
    if not _may_see_run(p, found["run"]):
        raise HTTPException(status_code=404, detail="serverless run not found")
    return found


@router.post("/runs/{rid}/cancel")
def cancel_run(rid: int, p: dict[str, Any] = Depends(manage)):
    with _errors():
        run = store.get_run(rid)["run"]
        if run["status"] not in store.ACTIVE_RUN:
            raise Conflict("this run has already finished")
        if not service.cancel_run(rid):
            raise Conflict("this run is not active in this server process")
    audit(p, "serverless.run_cancel", "serverless_run", str(rid), run["label"])
    return {"ok": True}


@router.get("/runs/{rid}/artifacts/{name}")
def artifact(rid: int, name: str, p: dict[str, Any] = Depends(current_principal)):
    with _errors():
        run = store.get_run(rid)["run"]
    if not _may_see_run(p, run):
        raise HTTPException(status_code=404, detail="serverless run not found")
    if name != Path(name).name or name not in {a["name"] for a in run["artifacts"]}:
        raise HTTPException(status_code=404, detail="no such output file")
    path = bundles.artifact_dir(rid) / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="the output file is gone")
    return FileResponse(path, filename=name)
