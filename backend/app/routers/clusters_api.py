# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Clusters API at `/api/2.1/clusters` (Databricks workspace Clusters API): list, get, create, edit, start, restart, delete, permanent-delete and events.

A thin facade over the compute that already exists. It has no lifecycle logic of its own: every change calls the same route functions as the Compute pages
(`routers/engines.py`, `routers/serverless.py`), so the same guards, compute policies, audit events and permissions apply.

A Databricks cluster is a compute resource that can be started, restarted and terminated. Two kinds map honestly:

* `engine:<name>`      an engine with a lifecycle (chdb, spark, a managed postgres, uc, a postgres on an SSH host). DuckDB has none and is not a cluster.
* `serverless:<id>`    a serverless pool: start warms a worker, delete scales it to zero, create makes a local pool, permanent-delete removes the pool.

Everything Databricks lets you say about a cluster that has no Lakehouse setting behind it (node types, worker counts, runtime versions, tags, init scripts, ...) is
refused with a 400 that names the field. Nothing is silently ignored. `docs/clusters-api.md` lists every difference.

Errors are `{"error_code": ..., "message": ...}` and nothing else (the `api` decorator), so request bodies are read and checked here, not by pydantic.
"""
import base64
import functools
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.pagination_routes import bounded
from app.auth import rbac
from app.engines import engine_names
from app.engines.admin import admin_for, describe
from app.routers import compute as compute_router
from app.routers import engines as engines_router
from app.routers import serverless as serverless_router
from app.routers.settings import audit, current_principal
from app.serverless import engine as serverless_engine
from app.serverless import service
from app.serverless.base import CLOUD_KINDS, cfg
from app.stores import serverless as pools
from app.stores.settings import NotFound, StoreError

router = APIRouter(prefix="/api/2.1/clusters", tags=["clusters-api"])

ENGINE, SERVERLESS = "engine:", "serverless:"
ENGINE_STATES = {"ready": "RUNNING", "stopped": "TERMINATED", "unreachable": "ERROR", "unavailable": "ERROR"}
# Databricks spark_conf key -> the setting of the Spark engine it is stored in (`engines/spark_engine.py` FIELDS).
SPARK_CONF = {"spark.master": "master", "spark.driver.memory": "driver_memory", "spark.sql.shuffle.partitions": "shuffle_partitions"}
IDLE_MINUTES = (1, 1440)
DEFAULT_PAGE, MAX_LIST_PAGE, MAX_EVENT_PAGE = 20, 100, 500
EVENT_TYPES = frozenset((
    "CREATING", "STARTING", "RESTARTING", "TERMINATING", "EDITED", "RUNNING", "RESIZING", "NODES_LOST", "UPSIZE_COMPLETED", "INIT_SCRIPTS_STARTED", "INIT_SCRIPTS_FINISHED",
    "DID_NOT_EXPAND_DISK", "EXPANDED_DISK", "FAILED_TO_EXPAND_DISK", "DRIVER_HEALTHY", "DRIVER_NOT_RESPONDING", "DRIVER_UNAVAILABLE", "SPARK_EXCEPTION", "METASTORE_DOWN",
    "DBFS_DOWN", "AUTOSCALING_STATS_REPORT", "NODE_BLACKLISTED", "PINNED", "UNPINNED", "NODE_EXCLUDED_DECOMMISSIONED", "ADD_NODES_FAILED", "AUTOSCALING_BACKOFF",
    "AUTOMATIC_CLUSTER_UPDATE", "AUTOSCALING_FAILED", "CLUSTER_MIGRATED", "DECOMMISSION_STARTED", "DECOMMISSION_ENDED", "DEFERRED_POLICY_ENFORCEMENT_SCHEDULED",
    "DEFERRED_POLICY_ENFORCEMENT_FAILED", "UC_VOLUME_MISCONFIGURED"))
# What an engine's audit rows and a pool's events say, in Databricks event types. Rows that fit no type (a refused guard, a failed attempt) are left out.
ENGINE_EVENTS = {"engine.start": "RUNNING", "engine.stop": "TERMINATING", "engine.configure": "EDITED"}
POOL_EVENTS = {"pool.created": "CREATING", "pool.updated": "EDITED", "cluster.cold_start": "STARTING", "cluster.restart": "STARTING", "cluster.ready": "RUNNING",
               "cluster.stop": "TERMINATING", "cluster.down": "TERMINATING", "cluster.idle_stop": "TERMINATING", "cluster.idle_down": "TERMINATING",
               "cluster.stopped": "TERMINATING", "cluster.failed": "TERMINATING"}

_SINGLE_NODE = ("A Lakehouse cluster is one node: there is no worker count and no autoscaling in this API. How many workers a serverless pool may run is a setting of the "
                "pool under Compute > Serverless.")
_RUNTIME = ("Lakehouse has no Databricks Runtime versions. A serverless pool runs a worker image with Python and DuckDB, and the Spark engine runs the Spark version "
            "installed on the server.")
_NODE = ("Lakehouse has no node types. A local serverless pool runs on this machine; a cloud pool takes its instance type in the pool settings under Compute > Serverless.")
_CLOUD = "Placement, disks and cloud credentials belong to a pool's cloud connection and settings (Compute > Serverless). This API creates local pools only."
_ACCESS = "Who may use compute is decided by roles and compute policies (Settings > Identity and access, Governance), not by cluster fields."
_NONE = "Lakehouse has no equivalent, so there is nothing to store it in."
ADVICE: dict[str, str] = {
    **{k: _SINGLE_NODE for k in ("num_workers", "autoscale")},
    **{k: _RUNTIME for k in ("spark_version", "runtime_engine", "use_ml_runtime", "kind", "docker_image")},
    **{k: _NODE for k in ("node_type_id", "driver_node_type_id", "driver_node_type_flexibility", "worker_node_type_flexibility", "enable_elastic_disk",
                          "enable_local_disk_encryption", "remote_disk_throughput", "total_initial_remote_disk_size")},
    **{k: "Lakehouse has no instance pools. A serverless pool is itself the cluster." for k in ("instance_pool_id", "driver_instance_pool_id")},
    **{k: _CLOUD for k in ("aws_attributes", "azure_attributes", "gcp_attributes")},
    **{k: _ACCESS for k in ("data_security_mode", "single_user_name", "policy_id", "apply_policy_default_values")},
    "custom_tags": "Lakehouse compute resources carry no tags.",
    "spark_env_vars": "Lakehouse has no cluster environment variables. Workers get the workspace's own variables and secrets.",
    "init_scripts": "Lakehouse has no init scripts. A pool's setup commands and packages are settings of the pool in the web app.",
    "cluster_log_conf": "Lakehouse has no cluster log delivery. Worker logs are on the pool page.",
    "ssh_public_keys": _NONE,
    "is_single_node": _SINGLE_NODE,
    "workload_type": _NONE,
    "clone_from": _NONE,
    "idempotency_token": "Pool names are unique, so repeating a create with the same cluster_name answers RESOURCE_ALREADY_EXISTS instead of creating a second cluster.",
    "libraries": "Lakehouse has no cluster libraries. A pool's Python packages are a setting of the pool in the web app.",
    "restart_user": "Lakehouse restarts a cluster as itself; there is no restart user.",
    "offset": "Use page_token with page_size. offset is deprecated in Databricks and not offered here.",
}
_SPARK_CONF_ELSEWHERE = ("Only engine:spark takes spark_conf, and only spark.master, spark.driver.memory and spark.sql.shuffle.partitions. "
                         "A serverless pool does not run Spark.")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _bad(message: str) -> ApiError:
    return ApiError(400, "INVALID_PARAMETER_VALUE", message)


def _state(message: str) -> ApiError:
    return ApiError(400, "INVALID_STATE", message)


def _missing(cluster_id: str, why: str = "") -> ApiError:
    return ApiError(404, "RESOURCE_DOES_NOT_EXIST", f"Cluster {cluster_id} does not exist." + (f" {why}" if why else ""))


_HTTP_CODES = {400: ("INVALID_PARAMETER_VALUE", 400), 401: ("UNAUTHENTICATED", 401), 403: ("PERMISSION_DENIED", 403), 404: ("RESOURCE_DOES_NOT_EXIST", 404),
               409: ("INVALID_STATE", 400), 429: ("RESOURCE_EXHAUSTED", 429), 502: ("TEMPORARILY_UNAVAILABLE", 503), 503: ("TEMPORARILY_UNAVAILABLE", 503)}


def _from_http(status: int, detail: Any) -> ApiError:
    code, out = _HTTP_CODES.get(status, ("INTERNAL_ERROR", status))
    return ApiError(out, code, detail if isinstance(detail, str) else "The request failed.")


def api(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Every failure of a handler is answered as exactly `{"error_code", "message"}`: this API's own refusals, the HTTP errors the shared route functions raise (policy
    denials, engine failures, store conflicts) and the store errors."""
    @functools.wraps(fn)
    async def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except ApiError as e:
            err = e
        except HTTPException as e:
            err = _from_http(e.status_code, e.detail)
        except StoreError as e:
            err = _from_http(e.status, str(e))
        return JSONResponse({"error_code": err.code, "message": err.message}, status_code=err.status)
    return run


@contextmanager
def _lifecycle() -> Iterator[None]:
    """A lifecycle call the shared route functions refused for a reason of state (an engine that cannot start, a pool that is busy) is INVALID_STATE."""
    try:
        yield
    except HTTPException as e:
        if e.status_code == 400:
            raise _state(e.detail if isinstance(e.detail, str) else "The cluster is not in a state that allows this.") from e
        raise


# ---------------------------------------------------------------------------------------------------------------------------------- reading the request

async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise ApiError(400, "MALFORMED_REQUEST", "Invalid JSON given in the body of the request - expected a map")
    return body


def _query(request: Request, allowed: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed:
            raise _bad(f"Query parameter '{key}' is not supported here.")
        if key in out:
            raise _bad(f"Query parameter '{key}' was given more than once.")
        out[key] = value
    return out


def _cluster_id(raw: Any) -> str:
    if raw is None or raw == "":
        raise _bad("Missing required field: cluster_id")
    if not isinstance(raw, str):
        raise _bad("cluster_id must be a string")
    return raw


def _reject(body: dict[str, Any], allowed: set[str], kind: str) -> None:
    """A 400 that names every field of `body` the target cannot honor: the ones Databricks has and Lakehouse cannot, and the ones nobody has."""
    notes = []
    for key in body:
        if key in allowed:
            continue
        if key == "spark_conf":
            note = _SPARK_CONF_ELSEWHERE if kind in ("serverless", "create") else "This engine has no Spark settings. Change an engine's connection settings under Compute > Engines."
        elif key == "autotermination_minutes":
            note = "Engines do not stop on their own. Only serverless pools scale to zero when idle."
        else:
            note = ADVICE.get(key)
        notes.append(f"Field '{key}' is not supported. {note}" if note else f"Unknown field '{key}'.")
    if notes:
        raise _bad(" ".join(notes))


def _int(body: dict[str, Any], key: str, low: int, high: int) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _bad(f"{key} must be a whole number between {low} and {high}")
    return value


def _name(body: dict[str, Any]) -> str | None:
    value = body.get("cluster_name")
    if value is None:
        return None
    if not isinstance(value, str) or not service.NAME_RE.match(value.strip()):
        raise _bad("cluster_name must be 1-63 characters: letters, digits, '.', '_' or '-', starting with a letter or digit")
    return value.strip()


def _token(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o{offset}".encode()).decode()


def _offset(token: Any) -> int:
    if token is None or token == "":
        return 0
    try:
        raw = base64.urlsafe_b64decode(str(token).encode()).decode()
        if raw[:1] != "o" or not raw[1:].isdigit():
            raise ValueError(token)
        return int(raw[1:])
    except ValueError as e:
        raise _bad("page_token is not valid. Use next_page_token or prev_page_token from a previous response.") from e


def _page(items: list[Any], offset: int, size: int) -> tuple[list[Any], dict[str, str]]:
    tokens: dict[str, str] = {}
    if offset + size < len(items):
        tokens["next_page_token"] = _token(offset + size)
    if offset > 0:
        tokens["prev_page_token"] = _token(max(0, offset - size))
    return items[offset: offset + size], tokens


def _need_manage(p: dict[str, Any]) -> None:
    if not rbac.has_permission(p["id"], "engines.manage"):
        audit(p, "permission.denied", details={"permission": "engines.manage"}, outcome="denied")
        raise ApiError(403, "PERMISSION_DENIED", "requires permission engines.manage")


# ---------------------------------------------------------------------------------------------------------------------------------- what a cluster is

def _engines() -> list[str]:
    """Engines with a lifecycle. DuckDB runs inside the API process and has none; a serverless pool's engine is the pool, listed as `serverless:`."""
    return [n for n in engine_names() if not n.startswith(serverless_engine.PREFIX) and admin_for(n).can_lifecycle]


def _resolve(cluster_id: str) -> tuple[str, Any]:
    """("engine", name) or ("serverless", pool). Everything else does not exist."""
    if cluster_id.startswith(ENGINE):
        name = cluster_id[len(ENGINE):]
        if name in _engines():
            return "engine", name
        if name in engine_names():
            raise _missing(cluster_id, "This engine has no lifecycle to start or stop, so it is not offered as a cluster.")
    elif cluster_id.startswith(SERVERLESS):
        try:
            return "serverless", pools.get_pool(cluster_id[len(SERVERLESS):])
        except NotFound:
            pass
    raise _missing(cluster_id)


def _ms(iso: str) -> int:
    when = datetime.fromisoformat(iso)
    return int((when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp() * 1000)


def _worker_state(w: dict[str, Any]) -> str:
    if w["busy"] == "stopping":
        return "TERMINATING"
    if w["state"] == "INIT" or w["busy"] == "provisioning":
        return "PENDING"
    if w["state"] == "UP":
        return "RUNNING"
    return "ERROR" if w["state"] == "FAILED" else "TERMINATED"


def _pool_state(workers: list[dict[str, Any]]) -> tuple[str, str]:
    """(state, message) of a pool from its workers, newest first. A pool is RUNNING while any worker is up and TERMINATED when it has none."""
    live = [_worker_state(w) for w in workers if w["state"] not in ("DOWN", "FAILED")]
    for state in ("TERMINATING", "RUNNING", "PENDING"):
        if state in live:
            return state, ""
    if workers and workers[0]["state"] == "FAILED":
        return "ERROR", workers[0]["detail"] or "The worker failed to start."
    return "TERMINATED", ""


def _engine_cluster(name: str) -> dict[str, Any]:
    d = describe(name)
    out: dict[str, Any] = {"cluster_id": ENGINE + name, "cluster_name": d["label"], "state": ENGINE_STATES.get(d["status"], "ERROR"), "state_message": d["detail"]}
    if d["kind"] == "spark":
        out["spark_conf"] = {key: str(d["config"][setting]) for key, setting in SPARK_CONF.items()}
        if out["state"] == "RUNNING" and d["version"]:
            out["spark_version"] = d["version"].removeprefix("Spark ")  # the Apache Spark version of the session, not a Databricks Runtime key
    return out


def _pool_cluster(pool: dict[str, Any]) -> dict[str, Any]:
    c = cfg(pool)
    workers = pools.list_clusters(pool["id"], include_down=True)
    state, message = _pool_state(workers)
    idle = float(c["idle_minutes"])
    out: dict[str, Any] = {"cluster_id": SERVERLESS + pool["id"], "cluster_name": pool["name"], "creator_user_name": pool["created_by"], "state": state,
                           "autotermination_minutes": int(idle) if idle.is_integer() else idle}
    if message:
        out["state_message"] = message
    if pool["kind"] in CLOUD_KINDS and c["instance_type"]:
        out["node_type_id"] = out["driver_node_type_id"] = c["instance_type"]
    started = [w["started_at"] for w in workers if w["started_at"]]
    if started:
        out["start_time"] = _ms(max(started))
    stopped = [w["stopped_at"] for w in workers if w["stopped_at"]]
    if state == "TERMINATED" and stopped:
        out["terminated_time"] = _ms(max(stopped))
    return out


def _present(kind: str, target: Any) -> dict[str, Any]:
    return _engine_cluster(target) if kind == "engine" else _pool_cluster(target)


# ---------------------------------------------------------------------------------------------------------------------------------- list and get

def _list(size: int, offset: int) -> dict[str, Any]:
    items: list[tuple[str, Any]] = [("engine", n) for n in _engines()] + [("serverless", pool) for pool in pools.list_pools()]
    page, tokens = _page(items, offset, size)
    return {"clusters": [_present(kind, target) for kind, target in page], **tokens}


@router.get("/list", **bounded("keeps Databricks Clusters 2.1 paging: page_size (at most MAX_LIST_PAGE), next_page_token, prev_page_token"))
@api
async def list_clusters(request: Request, p: dict[str, Any] = Depends(current_principal)):
    q = _query(request, {"page_size", "page_token"})
    try:
        size = int(q["page_size"]) if "page_size" in q else DEFAULT_PAGE
    except ValueError as e:
        raise _bad(f"page_size must be a whole number between 1 and {MAX_LIST_PAGE}") from e
    if not 1 <= size <= MAX_LIST_PAGE:
        raise _bad(f"page_size must be a whole number between 1 and {MAX_LIST_PAGE}")
    return await run_in_threadpool(_list, size, _offset(q.get("page_token")))


@router.get("/get")
@api
async def get_cluster(request: Request, p: dict[str, Any] = Depends(current_principal)):
    cluster_id = _cluster_id(_query(request, {"cluster_id"}).get("cluster_id"))

    def work() -> dict[str, Any]:
        return _present(*_resolve(cluster_id))
    return await run_in_threadpool(work)


# ---------------------------------------------------------------------------------------------------------------------------------- create and edit

def _create(p: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    _need_manage(p)
    _reject(body, {"cluster_name", "autotermination_minutes"}, "create")
    name, idle = _name(body), _int(body, "autotermination_minutes", *IDLE_MINUTES)
    if name is None:
        raise _bad("Missing required field: cluster_name")
    try:
        pool = serverless_router.create_pool(serverless_router.PoolBody(name=name, kind="local", config={} if idle is None else {"idle_minutes": idle}), p)
    except HTTPException as e:
        if e.status_code == 409:
            raise ApiError(400, "RESOURCE_ALREADY_EXISTS", f"A cluster named '{name}' already exists. Cluster names are unique.") from e
        raise
    cluster_id = SERVERLESS + pool["id"]
    try:
        serverless_router.start(pool["id"], p)  # Databricks starts a cluster when it creates it
    except HTTPException as e:
        raise _state(f"Cluster {cluster_id} was created but did not start: {e.detail}. Start it again with /start.") from e
    return {"cluster_id": cluster_id}


def _spark_patch(conf: Any) -> dict[str, Any]:
    if not isinstance(conf, dict):
        raise _bad("spark_conf must be an object of Spark settings")
    patch: dict[str, Any] = {}
    for key, value in conf.items():
        setting = SPARK_CONF.get(key)
        if setting is None:
            raise _bad(f"Field 'spark_conf.{key}' is not supported. The Spark engine runs in local mode and takes {', '.join(SPARK_CONF)}.")
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise _bad(f"spark_conf.{key} must be a string")
        if setting == "shuffle_partitions":
            text = str(value).strip()
            if not text.isascii() or not text.isdigit():
                raise _bad(f"spark_conf.{key} must be a whole number between 1 and 2000")
            patch[setting] = int(text)
        else:
            patch[setting] = str(value)
    return patch


def _edit_engine(p: dict[str, Any], name: str, body: dict[str, Any]) -> None:
    before = _engine_cluster(name)
    if "cluster_name" in body and body["cluster_name"] != before["cluster_name"]:
        raise _bad(f"Field 'cluster_name' cannot be changed: the name of an engine is fixed ({before['cluster_name']}).")
    if body.get("spark_conf") is None:
        return
    current = {setting: before["spark_conf"][key] for key, setting in SPARK_CONF.items()}
    patch = {s: v for s, v in _spark_patch(body["spark_conf"]).items() if str(v) != current[s]}
    if not patch:  # nothing differs: saving would stop a running session for no reason
        return
    try:
        engines_router.save_config(name, engines_router.ConfigBody(config=patch), p)  # the same call as Compute > Engines: compute policy, validation, audit
    except HTTPException as e:
        if e.status_code == 400:
            raise _bad(f"Field 'spark_conf': {e.detail}") from e
        raise
    if before["state"] == "RUNNING":  # saving stops the session, as in the web app; Databricks restarts an edited running cluster
        with _lifecycle():
            engines_router.start_engine(name, p)


def _edit_pool(p: dict[str, Any], pool: dict[str, Any], body: dict[str, Any]) -> None:
    name, idle = _name(body), _int(body, "autotermination_minutes", *IDLE_MINUTES)
    rename = name if name is not None and name != pool["name"] else None
    config = {"idle_minutes": idle} if idle is not None and float(idle) != float(cfg(pool)["idle_minutes"]) else None
    if rename is None and config is None:
        return
    try:
        serverless_router.update_pool(pool["id"], serverless_router.PoolUpdate(name=rename, config=config), p)
    except HTTPException as e:
        if e.status_code == 409 and "already exists" in str(e.detail):
            raise ApiError(400, "RESOURCE_ALREADY_EXISTS", f"A cluster named '{rename}' already exists. Cluster names are unique.") from e
        raise


def _edit(p: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    _need_manage(p)
    kind, target = _resolve(_cluster_id(body.get("cluster_id")))
    if kind == "engine":
        _reject(body, {"cluster_id", "cluster_name", *(("spark_conf",) if target == "spark" else ())}, kind)
        _edit_engine(p, target, body)
    else:
        _reject(body, {"cluster_id", "cluster_name", "autotermination_minutes"}, kind)
        _edit_pool(p, target, body)
    return {}


@router.post("/create")
@api
async def create_cluster(request: Request, p: dict[str, Any] = Depends(current_principal)):
    return await run_in_threadpool(_create, p, await _body(request))


@router.post("/edit")
@api
async def edit_cluster(request: Request, p: dict[str, Any] = Depends(current_principal)):
    return await run_in_threadpool(_edit, p, await _body(request))


# ---------------------------------------------------------------------------------------------------------------------------------- lifecycle

def _terminate_pool(p: dict[str, Any], pool: dict[str, Any]) -> None:
    """Scale the pool to zero the way its own idle timer does: stop each worker (disk kept), or delete it for a pool whose idle action is down (spot, cloud).
    A worker that is running a task, or still starting, refuses: nothing is cancelled."""
    act = serverless_router.down_cluster if cfg(pool)["idle_action"] == "down" else serverless_router.stop_cluster
    for w in pools.list_clusters(pool["id"]):
        if w["state"] in ("UP", "INIT"):
            with _lifecycle():
                act(w["id"], serverless_router.StopBody(), p)


def _lifecycle_call(p: dict[str, Any], body: dict[str, Any], verb: str) -> dict[str, Any]:
    _need_manage(p)
    cluster_id = _cluster_id(body.get("cluster_id"))
    _reject(body, {"cluster_id"}, "lifecycle")
    kind, target = _resolve(cluster_id)
    state = _present(kind, target)["state"]
    if kind == "engine":
        # Same functions as the Compute page. Databricks does nothing for a cluster that is already where the call would put it.
        if verb == "start" and state != "RUNNING":
            with _lifecycle():
                engines_router.start_engine(target, p)
        elif verb == "restart" and state == "RUNNING":
            with _lifecycle():
                engines_router.restart_engine(target, p)
        elif verb == "delete" and state != "TERMINATED":
            with _lifecycle():
                engines_router.stop_engine(target, p)
        return {}
    if verb == "start":
        if state == "TERMINATING":
            raise _state(f"Cluster {cluster_id} is terminating. Start it once it is TERMINATED.")
        if state in ("TERMINATED", "ERROR"):
            with _lifecycle():
                serverless_router.start(target["id"], p)
    elif verb == "restart":
        if state == "RUNNING":
            _terminate_pool(p, target)
            with _lifecycle():
                serverless_router.start(target["id"], p)
    elif state in ("RUNNING", "PENDING"):
        _terminate_pool(p, target)
    return {}


def _permanent_delete(p: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    _need_manage(p)
    cluster_id = _cluster_id(body.get("cluster_id"))
    _reject(body, {"cluster_id"}, "lifecycle")
    kind, target = _resolve(cluster_id)
    if kind == "engine":
        raise _bad(f"Field 'cluster_id': {cluster_id} is an engine of this installation and cannot be deleted. Terminate it with /delete.")
    with _lifecycle():
        serverless_router.delete_pool(target["id"], p)
    return {}


def _lifecycle_route(path: str, verb: str) -> None:
    @router.post(path, name=f"clusters_api_{verb}")
    @api
    async def handler(request: Request, p: dict[str, Any] = Depends(current_principal)):
        return await run_in_threadpool(_lifecycle_call, p, await _body(request), verb)


_lifecycle_route("/start", "start")
_lifecycle_route("/restart", "restart")
_lifecycle_route("/delete", "delete")


@router.post("/permanent-delete")
@api
async def permanent_delete_cluster(request: Request, p: dict[str, Any] = Depends(current_principal)):
    return await run_in_threadpool(_permanent_delete, p, await _body(request))


# ---------------------------------------------------------------------------------------------------------------------------------- events

def _engine_events(p: dict[str, Any], name: str) -> list[dict[str, Any]]:
    rows = compute_router.resource_events("engine", name, 200, p)["events"]  # audit.read or engines.manage, as on the Compute page
    out = []
    for row in rows:
        kind = ENGINE_EVENTS.get(row["action"])
        if kind and row["outcome"] == "success":
            out.append({"cluster_id": ENGINE + name, "timestamp": _ms(row["ts"]), "type": kind, "details": {"user": row["actor"]}})
    return out


def _pool_events(pool: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for row in pools.list_events(pool["id"], None, MAX_EVENT_PAGE):
        kind = POOL_EVENTS.get(row["kind"])
        if kind:
            event: dict[str, Any] = {"cluster_id": SERVERLESS + pool["id"], "timestamp": _ms(row["ts"]), "type": kind}
            if row["kind"] == "cluster.failed":
                event["details"] = {"reason": {"parameters": {"message": row["message"]}}}
            out.append(event)
    return out


def _events(p: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    kind, target = _resolve(_cluster_id(body.get("cluster_id")))
    _reject(body, {"cluster_id", "start_time", "end_time", "order", "event_types", "limit", "page_size", "page_token"}, kind)
    start, end = _int(body, "start_time", 0, 2 ** 62), _int(body, "end_time", 0, 2 ** 62)
    order = body.get("order", "DESC")
    if order not in ("ASC", "DESC"):
        raise _bad("order must be ASC or DESC")
    types = body.get("event_types")
    if types is not None and not (isinstance(types, list) and all(isinstance(t, str) and t in EVENT_TYPES for t in types)):
        raise _bad("event_types must be a list of cluster event types, for example RUNNING or TERMINATING")
    size = _int(body, "page_size", 0, 2 ** 31 - 1)
    if size is None:
        size = _int(body, "limit", 1, MAX_EVENT_PAGE)
    size = min(size, MAX_EVENT_PAGE) if size else 50
    offset = _offset(body.get("page_token"))
    events = _engine_events(p, target) if kind == "engine" else _pool_events(target)  # newest first
    events = [e for e in events if (start is None or e["timestamp"] >= start) and (end is None or e["timestamp"] <= end) and (not types or e["type"] in types)]
    if order == "ASC":
        events.reverse()
    page, tokens = _page(events, offset, size)
    return {"events": page, **tokens, "total_count": len(events)}


@router.post("/events")
@api
async def cluster_events(request: Request, p: dict[str, Any] = Depends(current_principal)):
    return await run_in_threadpool(_events, p, await _body(request))
