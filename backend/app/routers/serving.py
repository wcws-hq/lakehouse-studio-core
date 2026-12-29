# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Model serving endpoints: one MLflow scoring process per endpoint (`app.ml.guard:mlflow_serve`, the app `mlflow models serve` runs, behind a per-start bearer token) on 127.0.0.1:5100-5199, queried through a logging proxy.

A model is code: loading it runs its Python and unpickles its objects. So creating, starting, re-pointing and editing an endpoint need the `code.execute` permission on top of the
object level (`ml_permissions.runner`, and the coarse gate `rbac.EXECUTE_ROUTES`), the process runs through the execution sandbox like a hosted app (`app.ml.serve_proc`), and an endpoint that starts
without a request (a restart of the server, a cold start, a wake from zero) runs on the authority of the person who last started or re-pointed it, who must still hold `code.execute`.

Endpoints can scale to zero: the process is stopped after `idle_minutes` without requests and the next invocation starts it again.
Invocations, stops and deletes are gated by the object permissions in `ml_permissions` (kind `serving-endpoint`): the creator holds CAN_MANAGE (stop, delete, read the logs and every request payload, and with `code.execute` also create, start, re-point and edit), CAN_QUERY invokes, CAN_VIEW reads status and metrics. A person with no grant gets 404.
"""
import asyncio
import json
import re
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from mlflow.artifacts import download_artifacts
from pydantic import BaseModel, Field

from app import pagination as pg
from app import diagnostics, notify, workers
from app.auth import rbac
from app.ml import MLFLOW_URI, procs, registry, serve_proc, tracking
from app.ml.errors import translate
from app.ml.procs import ProcessError, http_ok
from app.pagination_routes import paged
from app.routers.ml_permissions import has_level, require_level, runner
from app.paths import port_range
from app.routers.settings import current_principal
from app.stores import ml as store
from app.stores import settings as settings_store
from app.stores.settings import record_audit

PORT_RANGE = port_range("serving", 5100, 5200)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
RESERVED_NAMES = {"new"}
MAX_BODY = 5_000_000
PREVIEW_CHARS = 2000
COLD_START_SECONDS = 180
KIND = "serving-endpoint"
MODEL_KIND = "registered-model"  # the ACL kind of the models an endpoint serves (routers/models.py KIND)
RESTORE_WAIT_SECONDS = 300  # how long a restart waits for the tracking server before marking the endpoints it would start as failed

_serve: dict[str, serve_proc.ServeProcess] = {}
_errors: dict[str, str] = {}
_resolved: dict[str, str] = {}
_starting: set[str] = set()
_pending: set[str] = set()  # restored endpoints waiting for the tracking server before their launch begins
_idle: set[str] = set()  # scale-to-zero endpoints whose process is stopped until the next request
_ready_at: dict[str, float] = {}
_guard = threading.Lock()


@asynccontextmanager
async def _lifespan(_: Any) -> AsyncIterator[None]:
    stop = threading.Event()
    if workers.is_primary():
        threading.Thread(target=_restore, name="serving-restore", daemon=True).start()
        threading.Thread(target=_idle_monitor, args=(stop,), name="serving-idle", daemon=True).start()
    yield
    stop.set()
    await asyncio.to_thread(procs.stop_all)  # uvicorn re-raises SIGTERM after shutdown, which skips atexit handlers


router = APIRouter(prefix="/api/serving", tags=["serving"], lifespan=_lifespan)


def _restore() -> None:
    """Start every endpoint that was running when the API last stopped; scale-to-zero endpoints wait for their first request."""
    wanted = [e for e in store.list_endpoints() if e["desired_state"] == "running"]
    if not wanted:
        return
    waking = [e for e in wanted if not e["scale_to_zero"]]
    _idle.update(e["name"] for e in wanted if e["scale_to_zero"])
    if not waking:
        return
    _pending.update(e["name"] for e in waking)
    deadline = time.monotonic() + RESTORE_WAIT_SECONDS
    while True:  # a cold tracking server on a busy machine outlasts one ensure_server() call (it answers "starting" after 15 s); keep asking
        try:
            tracking.ensure_server()
            break
        except ProcessError as e:
            if time.monotonic() >= deadline:
                for e_ in waking:
                    _errors[e_["name"]] = f"Tracking server unavailable: {e}"
                    _pending.discard(e_["name"])
                return
            time.sleep(2)
    for e in waking:
        _launch(e["name"], wait=False)


def _idle_monitor(stop: threading.Event) -> None:
    """Scale endpoints to zero once they have had no request for `idle_minutes`."""
    while not stop.wait(30):
        try:
            for e in store.list_endpoints():
                name = e["name"]
                if not e["scale_to_zero"] or _status(e) != "ready":
                    continue
                last = max(store.last_request_ts(name) or 0, int(_ready_at.get(name, 0) * 1000))
                if store.now_ms() - last > e["idle_minutes"] * 60_000:
                    with _guard:
                        _stop(name)
                        _idle.add(name)
        except Exception as e:  # noqa: BLE001 - a failed sweep must not end the monitor
            diagnostics.capture("background", e, source="scheduler:serving-idle")
            continue


def _next_port() -> int:
    taken = store.used_ports()
    for p in PORT_RANGE:
        if p not in taken and not procs.port_in_use(p):
            return p
    raise HTTPException(status_code=409, detail="All serving ports (5100-5199) are in use")


def _uri(e: dict[str, Any]) -> str:
    return f"models:/{e['model_name']}/{e['ref']}" if e["ref_type"] == "version" else f"models:/{e['model_name']}@{e['ref']}"


def _resolve_mv(e: dict[str, Any]) -> Any:
    c = tracking.client()
    if e["ref_type"] == "version":
        return c.get_model_version(e["model_name"], e["ref"])
    return c.get_model_version_by_alias(e["model_name"], e["ref"])


def _resolve_version(e: dict[str, Any]) -> str:
    return str(_resolve_mv(e).version)


def _task_of(mv: Any) -> str:
    """Regression or Classification when the version came from a training run that recorded it, else Custom model."""
    if mv.run_id:
        try:
            task = tracking.client().get_run(mv.run_id).data.tags.get("lakehouse.task")
        except Exception:  # noqa: BLE001 - the run may have been deleted; the endpoint still serves
            task = None
        if task:
            return task.capitalize()
    return "Custom model"


def _proc(e: dict[str, Any]) -> serve_proc.ServeProcess:
    p = _serve.get(e["name"])
    if p is None:
        # The model is downloaded once here into the endpoint's own sandbox directory and served by app.ml.serve_proc: MLflow's scoring app behind a per-start bearer token
        # (`mlflow models serve` has no authentication, and anything on this machine can reach 127.0.0.1), inside the execution sandbox when it is installed.
        # No tracking URI reaches the process: the model's own code gets no way into experiments (MLflow refuses it without the platform's credential).
        local = download_artifacts(artifact_uri=_uri(e), dst_path=str(serve_proc.prepare(e["name"])), tracking_uri=MLFLOW_URI, registry_uri=MLFLOW_URI)
        p = serve_proc.ServeProcess(e["name"], e["port"], local, e["workers"])
        _serve[e["name"]] = p
    return p


def _launch_denial(e: dict[str, Any]) -> str | None:
    """Why this endpoint may not start now, or None. The process runs the model's code with nobody to ask (a restart of the server, a cold start from a request, a wake from zero),
    so it runs on the authority of the person who last started or re-pointed it (`started_by`; the creator for endpoints from before that was recorded). That person must still be
    active and hold `code.execute`: a role that lost it, or an account that was deactivated, does not keep a process of theirs coming back."""
    who = e.get("started_by") or e["created_by"]
    person = settings_store.principal_by_username(who)
    if person is not None and rbac.has_permission(person["id"], "code.execute"):
        return None
    return f"{who} last started this endpoint and no longer holds the code.execute permission, so it cannot start. A person with code.execute and CAN_MANAGE on it can start it again."


_error_notice_at: dict[str, float] = {}


def _notify_error(e: dict[str, Any], detail: str) -> None:
    """Tell the endpoint's creator (at most once per 10 minutes per endpoint) that it is failing."""
    now = time.time()
    if now - _error_notice_at.get(e["name"], 0) < 600:
        return
    _error_notice_at[e["name"]] = now
    notify.emit("model_endpoint.error", {"title": f"Model endpoint {e['name']} has errors", "body": detail[:400],
                                         "url": f"/serving/{e['name']}", "owner": e["created_by"]})


def _launch(name: str, wait: bool) -> None:
    """Start the endpoint's process in a thread; the status goes starting -> ready or failed."""
    with _guard:
        if name in _starting:
            return
        _starting.add(name)
        _pending.discard(name)
        _idle.discard(name)
    _errors.pop(name, None)

    def run() -> None:
        try:
            e = store.get_endpoint(name)
            if e is None:
                return
            denied = _launch_denial(e)
            if denied:
                raise ProcessError(denied)
            tracking.ensure_server()
            _resolved[name] = _resolve_version(e)
            _serve.pop(name, None)
            proc = _proc(e)
            proc.start(wait=180)
            _ready_at[name] = time.time()
            current = store.get_endpoint(name)
            if current is None or current["desired_state"] != "running":
                _stop(name)  # stopped or deleted while it was starting
        except Exception as ex:  # noqa: BLE001 - surfaced as endpoint status
            current = store.get_endpoint(name)
            if current is not None and current["desired_state"] == "running":  # a deliberate stop is not a failure
                _errors[name] = str(ex) or type(ex).__name__
                if not isinstance(ex, ProcessError):  # a process that did not start was recorded by ManagedProcess.start
                    diagnostics.capture("background", ex, source=f"sidecar:serving:{name}", group=f"sidecar:serving:{name}", context={"stage": "start"})
                _notify_error(current, f"failed to start: {_errors[name]}")
        finally:
            _starting.discard(name)

    t = threading.Thread(target=run, name=f"serve-start-{name}", daemon=True)
    t.start()
    if wait:
        t.join()


def _status(e: dict[str, Any]) -> str:
    name = e["name"]
    p = _serve.get(name)
    if name in _starting or name in _pending:
        return "starting"
    if p is not None and p.alive:
        return "ready" if http_ok(p.health_url, timeout=0.8) else "starting"
    if name in _idle:
        return "scaled_to_zero"
    return "failed" if name in _errors else "stopped"


def _usage(pid: int | None) -> dict[str, float] | None:
    """CPU percent and resident memory of the endpoint's process group, read from `ps` (None when the process is not running)."""
    if pid is None:
        return None
    try:
        out = subprocess.run(["ps", "-axo", "pgid=,%cpu=,rss="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    cpu, rss, found = 0.0, 0, False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == str(pid):
            found = True
            cpu += float(parts[1])
            rss += int(parts[2])
    return {"cpu_percent": round(cpu, 1), "memory_mb": round(rss / 1024, 1)} if found else None


def _view(e: dict[str, Any], detail: bool = False) -> dict[str, Any]:
    status = _status(e)
    p = _serve.get(e["name"])
    day = store.request_stats(e["name"], 86_400_000)
    out = {**e, "status": status, "error": _errors.get(e["name"]), "pid": p.pid if p else None, "sandboxed": p.sandboxed if p else None,
           "resolved_version": _resolved.get(e["name"]), "model_uri": _uri(e),
           "invocations_path": f"/api/serving/{e['name']}/invocations", "last_request_at": store.last_request_ts(e["name"]),
           "requests_24h": day["count"], "errors_24h": day["errors"], "p50_ms": day["p50_ms"], "p99_ms": day["p99_ms"]}
    if detail:
        out["usage"] = _usage(out["pid"])
    return out


def _get(name: str) -> dict[str, Any]:
    e = store.get_endpoint(name)
    if e is None:
        raise HTTPException(status_code=404, detail="Endpoint not found")
    return e


def _need(p: dict[str, Any], name: str, level: str = "CAN_VIEW") -> dict[str, Any]:
    """The endpoint, after checking the caller's level. CAN_VIEW is the way in: a person who cannot even view it gets the answer a missing one gets (404), so names cannot
    be probed. Anything above viewing answers 403 with the reason."""
    e = _get(name)
    if not has_level(p, KIND, name, "CAN_VIEW"):
        raise HTTPException(status_code=404, detail="Endpoint not found")
    if level != "CAN_VIEW":
        require_level(p, KIND, name, level)
    return e


def _need_model(p: dict[str, Any], model_name: str) -> None:
    """Serving a model hands its predictions to every endpoint caller and puts its files on this machine: it needs CAN_READ on the model (404 when it cannot be read)."""
    if not has_level(p, MODEL_KIND, model_name, "CAN_READ"):
        raise HTTPException(status_code=404, detail="Registered model not found")


def _stop(name: str) -> None:
    p = _serve.pop(name, None)
    if p:
        procs.forget(p.key)
    serve_proc.remove(name)
    _errors.pop(name, None)
    _resolved.pop(name, None)
    _ready_at.pop(name, None)
    _idle.discard(name)
    _pending.discard(name)


def _clean_tags(tags: dict[str, str]) -> dict[str, str]:
    out = {k.strip(): v.strip() for k, v in tags.items() if k.strip()}
    if len(out) > 20:
        raise HTTPException(status_code=400, detail="An endpoint can have at most 20 tags")
    if any(len(k) > 128 or len(v) > 256 for k, v in out.items()):
        raise HTTPException(status_code=400, detail="Tag keys are limited to 128 characters and values to 256")
    return out


# Creating, starting, re-pointing and editing an endpoint start a process that runs the model's code, so they need `code.execute` on top of the object level (CAN_MANAGE on that
# endpoint), like apps need `apps.create`: whoever may log or register a model can have an endpoint they own, but not run its code. Stopping, deleting, reading logs and invoking
# stay with the object levels, so a manager without the permission can still shut an endpoint down.
_create, _start, _edit = (Depends(runner(a)) for a in ("create serving endpoints", "start serving endpoints", "edit serving endpoints"))


class EndpointCreate(BaseModel):
    name: str
    model_name: str
    ref_type: Literal["version", "alias"] = "version"
    ref: str = Field(min_length=1)
    description: str | None = Field(None, max_length=2000)
    tags: dict[str, str] = {}
    workers: int = Field(1, ge=1, le=8)
    scale_to_zero: bool = False
    idle_minutes: int = Field(15, ge=1, le=1440)
    start: bool = True


class EndpointPatch(BaseModel):
    model_name: str | None = None
    ref_type: Literal["version", "alias"] | None = None
    ref: str | None = None
    description: str | None = Field(None, max_length=2000)
    tags: dict[str, str] | None = None
    workers: int | None = Field(None, ge=1, le=8)
    scale_to_zero: bool | None = None
    idle_minutes: int | None = Field(None, ge=1, le=1440)


@router.get("", **paged("items", ident=("name",)))
def list_endpoints(p: dict[str, Any] = Depends(current_principal)):
    endpoints = sorted(store.list_endpoints(), key=lambda e: e["name"])
    ok = rbac.visible(p["id"], KIND, [e["name"] for e in endpoints], "CAN_VIEW")
    return {"items": [_view(e) for e in endpoints if e["name"] in ok]}


@router.post("", status_code=201, dependencies=[_create])
@translate
def create_endpoint(body: EndpointCreate, p: dict[str, Any] = Depends(current_principal)):
    name = body.name.strip()
    if not NAME_RE.match(name) or name in RESERVED_NAMES:
        raise HTTPException(status_code=400, detail="Name must be 2-63 characters: lowercase letters, digits, hyphen or underscore, starting with a letter or digit, and not 'new'")
    if store.get_endpoint(name):
        raise HTTPException(status_code=409, detail=f"Endpoint {name} already exists")
    tags = _clean_tags(body.tags)
    _need_model(p, body.model_name)
    mv = _resolve_mv({"model_name": body.model_name, "ref_type": body.ref_type, "ref": body.ref})  # 404/400 when the model, version or alias does not exist
    with _guard:
        port = _next_port()
        e = store.create_endpoint(name=name, model_name=body.model_name, ref_type=body.ref_type, ref=body.ref, port=port,
                                  description=body.description, created_by=p["username"], tags=tags, workers=body.workers,
                                  scale_to_zero=body.scale_to_zero, idle_minutes=body.idle_minutes, task=_task_of(mv))
    store.set_owner(KIND, name, p["username"])
    record_audit(p["username"], "serving.create", "endpoint", name, name, {"model": body.model_name, "ref": body.ref}, actor_id=p["id"])
    if body.start:
        store.update_endpoint(name, desired_state="running", started_by=p["username"])
        _launch(name, wait=False)
    return _view(store.get_endpoint(name) or e)


@router.get("/{name}")
def get_endpoint(name: str, p: dict[str, Any] = Depends(current_principal)):
    """The endpoint with what the caller may do with it: `access.can_query` is CAN_QUERY (the Query dialog, the invocation URL), which a read-only role can hold."""
    return {**_view(_need(p, name), detail=True), "access": {"can_query": has_level(p, KIND, name, "CAN_QUERY")}}


@router.patch("/{name}", dependencies=[_edit])
@translate
def update_endpoint(name: str, body: EndpointPatch, p: dict[str, Any] = Depends(current_principal)):
    e = _need(p, name, "CAN_MANAGE")
    fields = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "description"}
    if "tags" in fields:
        fields["tags"] = _clean_tags(fields["tags"])
    target = {**e, **{k: v for k, v in fields.items() if k in ("model_name", "ref_type", "ref")}}
    if target["model_name"] != e["model_name"]:
        _need_model(p, target["model_name"])  # pointing an endpoint at another model serves that model's files
    if any(target[k] != e[k] for k in ("model_name", "ref_type", "ref")):
        fields["task"] = _task_of(_resolve_mv(target))  # 404/400 when the new reference does not exist
    if any(k in fields for k in ("model_name", "ref_type", "ref", "workers")):
        fields["started_by"] = p["username"]  # whoever points the endpoint at other code vouches for it: later automatic starts run on their authority
    updated = store.update_endpoint(name, **fields) or e
    status = _status(updated)
    relaunch = any(k in fields for k in ("model_name", "ref_type", "ref")) or (updated["workers"] != e["workers"])
    if status in ("ready", "starting") and relaunch:
        _stop(name)
        _launch(name, wait=False)
    elif status == "scaled_to_zero" and not updated["scale_to_zero"]:
        store.update_endpoint(name, started_by=p["username"])
        _launch(name, wait=False)
    elif status == "ready" and updated["scale_to_zero"] and not e["scale_to_zero"]:
        _ready_at[name] = time.time()  # the idle clock starts when scale-to-zero is switched on
    record_audit(p["username"], "serving.update", "endpoint", name, name, fields, actor_id=p["id"])
    return _view(updated, detail=True)


@router.post("/{name}/start", dependencies=[_start])
@translate
def start_endpoint(name: str, p: dict[str, Any] = Depends(current_principal)):
    e = _need(p, name, "CAN_MANAGE")
    if _status(e) in ("ready", "starting"):
        return _view(e, detail=True)
    store.update_endpoint(name, desired_state="running", started_by=p["username"])
    _launch(name, wait=False)
    record_audit(p["username"], "serving.start", "endpoint", name, name, actor_id=p["id"])
    return _view(_get(name), detail=True)


@router.post("/{name}/stop")
def stop_endpoint(name: str, p: dict[str, Any] = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")
    store.update_endpoint(name, desired_state="stopped")
    _stop(name)
    record_audit(p["username"], "serving.stop", "endpoint", name, name, actor_id=p["id"])
    return _view(_get(name), detail=True)


@router.delete("/{name}", status_code=204)
def delete_endpoint(name: str, p: dict[str, Any] = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")
    _stop(name)
    store.delete_endpoint(name)
    store.delete_acl(KIND, name)
    (procs.LOG_DIR / f"serve-{name}.log").unlink(missing_ok=True)
    record_audit(p["username"], "serving.delete", "endpoint", name, name, actor_id=p["id"])


@router.get("/{name}/logs")
def endpoint_logs(name: str, lines: int = Query(200, ge=1, le=2000), p: dict[str, Any] = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")  # the process log can hold a request that failed, with its payload: for managers, like the request payloads
    return {"logs": procs.tail(procs.LOG_DIR / f"serve-{name}.log", lines)}


@router.get("/{name}/requests", **paged("items", mode="native", default=50, maximum=200))
def endpoint_requests(request: Request, name: str, outcome: Literal["all", "success", "error"] = "all", q: str | None = Query(None, max_length=200),
                      before: int | None = None, limit: int = Query(50, ge=1, le=200), p: dict[str, Any] = Depends(current_principal)):
    """Request log, newest first. Pass the last returned `id` as `before` for the next page (or `page_size` and the `next_page_token`). On an endpoint with an access list,
    request and response previews and error text are visible to its managers and to the person who sent the request, not to everyone who can view it."""
    _need(p, name)
    manager = has_level(p, KIND, name, "CAN_MANAGE")
    pager = pg.from_request(request, default=50, maximum=200, exclusive=("before",))
    if pager.active:  # the request ids only grow, so a page never shifts while new requests arrive
        resume = pg.sql_after(["id"], pager)[1]
        rows = store.search_requests(name, outcome=outcome, q=q.strip() if q else None, before=resume[0] if resume else before, limit=pager.size + 1,
                                     payloads_of=None if manager else p["username"])
        items, token = pg.keyset_finish(pager, rows, lambda r: [r["id"]])
        return {"items": items, "has_more": token is not None, **({pg.NEXT_TOKEN: token} if token else {})}
    items = store.search_requests(name, outcome=outcome, q=q.strip() if q else None, before=before, limit=limit + 1, payloads_of=None if manager else p["username"])
    return {"items": items[:limit], "has_more": len(items) > limit}


@router.get("/{name}/metrics")
def endpoint_metrics(name: str, window_seconds: int = Query(3600, ge=60, le=7 * 86400), p: dict[str, Any] = Depends(current_principal)):
    _need(p, name)
    bucket = max(10, -(-window_seconds // 40 // 10) * 10)
    return {**store.request_stats(name, window_seconds * 1000), "window_seconds": window_seconds, "bucket_seconds": bucket,
            "buckets": store.request_buckets(name, window_seconds * 1000, bucket * 1000)}


@router.get("/{name}/example")
@translate
def endpoint_example(name: str, p: dict[str, Any] = Depends(current_principal)):
    """A payload the model accepts: its saved serving example, or one built from its signature."""
    e = _need(p, name)
    c = tracking.client()
    version = _resolved.get(name) or _resolve_version(e)
    text = registry.read_file(c, e["model_name"], version, "serving_input_example.json")
    if text:
        return {"payload": json.loads(text), "source": "serving_input_example.json"}
    sig = registry.describe(c, e["model_name"], version)["signature"]
    if sig and sig.get("inputs"):
        cols = [i for i in sig["inputs"] if i.get("name")]
        blank = {"double": 0.0, "float": 0.0, "long": 0, "integer": 0, "boolean": False, "string": ""}
        if cols:
            return {"payload": {"dataframe_split": {"columns": [i["name"] for i in cols], "data": [[blank.get(i.get("type"), None) for i in cols]]}},
                    "source": "model signature"}
    return {"payload": None, "source": None}


def _wait_started(name: str) -> None:
    """Block until a cold start finishes (ready, failed or stopped) or gives up after COLD_START_SECONDS."""
    deadline = time.monotonic() + COLD_START_SECONDS
    while time.monotonic() < deadline:
        e = store.get_endpoint(name)
        if e is None or _status(e) != "starting":
            return
        time.sleep(0.5)


def _preview(raw: bytes) -> str:
    return raw[:PREVIEW_CHARS].decode("utf-8", "replace")


@router.post("/{name}/invocations")
async def invoke(name: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    e = _need(p, name, "CAN_QUERY")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY:
        raise HTTPException(status_code=413, detail="Request body is larger than 5 MB")
    chunks = bytearray()
    async for chunk in request.stream():  # a chunked upload has no declared size: stop reading at the limit instead of buffering it all
        chunks += chunk
        if len(chunks) > MAX_BODY:
            raise HTTPException(status_code=413, detail="Request body is larger than 5 MB")
    body = bytes(chunks)
    if _status(e) == "scaled_to_zero":
        await asyncio.to_thread(_launch, name, False)
        await asyncio.to_thread(_wait_started, name)
    if _status(e) != "ready":
        raise HTTPException(status_code=409, detail=f"Endpoint is {_status(e).replace('_', ' ')}. Start it and wait until it is ready" + (f". {_errors[name][:300]}" if _status(e) == "failed" and name in _errors else ""))
    t0 = time.perf_counter()
    status, error, content, media = 502, None, b"", "application/json"
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(f"http://127.0.0.1:{e['port']}/invocations", content=body,
                                  headers={"content-type": request.headers.get("content-type", "application/json"), **_serve[name].auth_headers()})
        status, content, media = r.status_code, r.content, r.headers.get("content-type", "application/json")
        if status >= 400:
            error = content.decode("utf-8", "replace")[:500]
    except httpx.HTTPError as ex:
        error = str(ex) or type(ex).__name__
        content = json.dumps({"error": error}).encode()
    store.record_request(name, (time.perf_counter() - t0) * 1000, status, len(body), len(content), p["username"], _preview(body), _preview(content), error)
    if status >= 500:
        _notify_error(e, f"Request returned HTTP {status}: {error or ''}")
    return Response(content=content, status_code=status, media_type=media)
