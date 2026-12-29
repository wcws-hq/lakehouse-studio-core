# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Hosted apps: create from templates, run as managed subprocesses, edit source, logs, env vars, reverse proxy.

Process handling lives in app.apps.manager; metadata and env vars in app.stores.apps.
"""
import asyncio
import os
import re
import stat
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect as ws_connect

from app.apps import resources as app_resources
from app.apps import templates
from app.apps.manager import ACTIVE, LOG_NAME, AppError, app_dir, manager, proxy_prefix
from app.auth import config as auth_config
from app.auth import rbac
from app.engines import EngineError, readonly
from app.governance import context as governance
from app.governance.rewrite import DataPolicyDenied
from app.pagination_routes import bounded, paged
from app.paths import internal_api_url
from app.routers.ml_permissions import require_level
from app.routers.settings import current_principal
from app.routers.sql import run_and_log
from app.stores import apps as store
from app.stores import compute
from app.stores import ml as ml_store
from app.stores import settings as settings_store
from app.stores.settings import record_audit


@asynccontextmanager
async def _lifespan(_: Any):
    # Reconcile stored state with real processes (adopt survivors, clean up leftovers) once the server is up.
    await asyncio.to_thread(manager.startup)
    yield


router = APIRouter(prefix="/api/apps", tags=["apps"], lifespan=_lifespan)

MASK = "••••"
MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 200  # files the source editor may create in one app
MAX_ENV_VARS = 100
MAX_ENV_VALUE = 16 * 1024
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FILE_PART = re.compile(r"^[A-Za-z0-9_\-.]+$")
HIDDEN_DIRS = {"__pycache__"}


def _builder(action: str) -> Callable[..., dict[str, Any]]:
    """Creating, deploying, starting, restarting or editing the source of an app needs `apps.create` on top of the object-level check (CAN_MANAGE on that app): an app is
    author-written code that keeps running on the server with its creator's data access. Stopping, deleting and reading logs stay with CAN_MANAGE, so an Editor who owns an
    app can still shut it down. The answer names the permission and who grants it, so nobody has to guess; the UI reads the same permission and disables the control first."""
    def dep(p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
        if not rbac.has_permission(p["id"], "apps.create"):
            raise HTTPException(status_code=403, detail=f"You cannot {action}: the apps.create permission is missing from your role. A workspace administrator can grant it.")
        return p
    return dep


_create, _start, _restart, _deploy, _edit_source, _edit_env = (Depends(_builder(a)) for a in ("create apps", "start apps", "restart apps", "deploy apps", "edit app source", "edit app variables"))


def _fail(e: AppError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


def _api_url(request: Request) -> str:
    return internal_api_url(request.scope.get("server"))


def _view(app_id: str) -> dict[str, Any]:
    try:
        return manager.view(manager.require(app_id))
    except AppError as e:
        raise _fail(e) from None


def _raw(app_id: str) -> dict[str, Any]:
    try:
        return manager.require(app_id)
    except AppError as e:
        raise _fail(e) from None


def _manage(app_id: str, p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """Changing an app (source, variables, resources, start and stop, deploy, delete) needs CAN_MANAGE: the app runs with its creator's identity and the secrets and
    resources in its settings, so whoever changes it acts as that creator. The creator and admins hold it; nobody else until it is granted. An app that does not exist, or
    that the caller cannot even use, answers 404 (a deleted app is a 404 for everyone, its creator included)."""
    _raw(app_id)
    _seen(app_id, p)
    require_level(p, "app", app_id, "CAN_MANAGE")
    return p


def _inspect(app_id: str, p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """Reading an app's source, logs and variable names needs CAN_MANAGE (the creator, admins or a grant), because source and logs often hold secrets. An app nobody else
    can see answers 404 like a missing one."""
    _raw(app_id)  # 404 for an app that does not exist
    _seen(app_id, p)
    require_level(p, "app", app_id, "CAN_MANAGE")
    return p


def _use(app_id: str, p: dict[str, Any] = Depends(current_principal)) -> dict[str, Any]:
    """Opening the app's UI through the proxy: CAN_USE. It does not open source, variables or resources. An app the caller cannot use answers 404 like a missing one."""
    _seen(app_id, p)
    require_level(p, "app", app_id, "CAN_USE")
    return p


def _seen(app_id: str, p: dict[str, Any]) -> None:
    """404 for an app the caller cannot use, the same answer as an app that does not exist, so names cannot be probed."""
    if not rbac.can_object(p["id"], "app", app_id, "CAN_USE"):
        raise HTTPException(status_code=404, detail=f"App {app_id} not found")


def _shape(view: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """An app as the caller may see it, with `can_manage` so the page offers only what the caller can do: the server folder, process id, direct port URL and resource bindings (warehouse, secret scopes) only for CAN_MANAGE holders."""
    if rbac.can_object(p["id"], "app", view["id"], "CAN_MANAGE"):
        return {**view, "can_manage": True}
    return {**view, "can_manage": False, "directory": None, "pid": None, "direct_url": None, "resources": [], "git": None}


def _may_use(principal: dict[str, Any], app_id: str) -> bool:
    return rbac.can_object(principal["id"], "app", app_id, "CAN_USE")


def _audit(p: dict[str, Any], action: str, app_id: str, name: str | None = None, details: dict[str, Any] | None = None) -> None:
    record_audit(p["username"], action, "app", app_id, name, details, actor_id=p["id"])


def _unsandboxed(app: dict[str, Any]) -> dict[str, Any] | None:
    """Audit detail for a start that ran without the sandbox (the helper is not installed, or the administrator chose best_effort)."""
    return {"unsandboxed": True} if manager.view(app)["sandboxed"] is False else None


# ----- SQL for app processes -----

class AppSql(BaseModel):
    statement: str
    row_limit: int = Field(1000, ge=1, le=100000)


@router.post("/sql")
def app_sql(req: AppSql, request: Request, x_lakehouse_app_id: str | None = Header(None)):
    """Run SQL for a hosted app. Apps cannot open the warehouse file themselves, so they come through here.

    An app with a SQL warehouse resource runs on that warehouse's engine; any other app uses the default engine.
    The statement is read-only (writes are refused at the engine connection, not only by statement text) and runs with the data access
    of the app's creator, so the data policies that apply to the creator apply to everyone who uses the app. A hosted app is never
    an anonymous or unrestricted caller."""
    engine = None
    acting = getattr(request.state, "principal", None)  # a signed-in caller that used this endpoint directly
    if x_lakehouse_app_id:
        app = store.get(x_lakehouse_app_id)
        if not app:
            raise HTTPException(status_code=403, detail="Unknown app")
        if acting is None and auth_config.enabled():
            acting = settings_store.principal_by_username(app["created_by"])
        warehouse = next((r for r in store.get_resources(x_lakehouse_app_id) if r["type"] == "sql_warehouse"), None)
        if warehouse:
            try:
                engine = compute.get_warehouse(warehouse["resource_id"])["engine"]
            except compute.NotFound:
                raise HTTPException(status_code=400, detail=f"The SQL warehouse '{warehouse['resource_name']}' no longer exists") from None
    if acting is None and auth_config.enabled():
        raise HTTPException(status_code=403, detail="This app has no active creator account to run SQL as. Ask an admin to re-create it.")
    if not req.statement.strip():
        raise HTTPException(status_code=400, detail="Statement is empty")
    try:
        with (governance.as_principal(acting) if acting is not None else nullcontext()), readonly.enforced():
            return run_and_log(req.statement, engine=engine, schema_name=None, row_limit=req.row_limit, source="App")
    except DataPolicyDenied as e:
        raise HTTPException(status_code=403, detail=str(e)) from None
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


# ----- apps -----

@router.get("/templates", **bounded("fixed catalogue of built-in app templates (templates.listing)"))
def list_templates():
    return {"items": templates.listing()}


@router.get("", **paged("items"))
def list_apps(p: dict[str, Any] = Depends(current_principal)):
    apps = store.list_all()
    allowed = rbac.visible(p["id"], "app", [a["id"] for a in apps], "CAN_USE")
    return {"items": [_shape(manager.view(a), p) for a in apps if a["id"] in allowed]}


class GitConfig(BaseModel):
    url: str
    provider: Literal["github", "gitlab", "bitbucket", "azure", "other"] = "github"
    ref: str | None = None
    ref_type: Literal["branch", "tag", "commit"] = "branch"
    path: str | None = None


class ResourceIn(BaseModel):
    key: str
    type: str
    resource_id: str
    resource_name: str | None = None
    permission: str | None = None


class CreateApp(BaseModel):
    name: str
    template: str | None = None  # None creates a custom app of the given kind
    kind: str | None = None
    description: str = Field("", max_length=500)
    git: GitConfig | None = None
    resources: list[ResourceIn] = []


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]*$")


def _clean_name(name: str) -> str:
    name = name.strip()
    if not 1 <= len(name) <= 60:
        raise HTTPException(status_code=400, detail="Name must be 1 to 60 characters")
    if not NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="Name may contain letters, digits, spaces, dashes, underscores and dots")
    return name


_BOUND_KINDS = {"sql_warehouse": ("warehouse", "CAN_USE"), "vyx_space": ("vyx-space", "CAN_RUN"), "job": ("job", "CAN_VIEW"), "app": ("app", "CAN_USE")}


def _check_bindings(p: dict[str, Any], new: list[dict[str, Any]], current: list[dict[str, Any]]) -> None:
    """A person binds only what they may use themselves (the app runs as its creator with that binding). A binding the app already had stays as it is."""
    have = {(r["type"], r["resource_id"]) for r in current}
    for r in new:
        spec = _BOUND_KINDS.get(r["type"])
        if spec and (r["type"], r["resource_id"]) not in have and not rbac.can_object(p["id"], spec[0], r["resource_id"], spec[1]):
            raise HTTPException(status_code=403, detail=f"You cannot use the {app_resources.TYPES[r['type']]['label']} '{r['resource_name']}', so it cannot be bound to an app")


@router.get("/resource-types", **bounded("fixed catalogue of resource types (app_resources.TYPES)"))
def resource_types():
    return {"items": [{"type": k, **v} for k, v in app_resources.TYPES.items()]}


@router.post("", status_code=201, dependencies=[_create])
def create_app(req: CreateApp, p: dict[str, Any] = Depends(current_principal)):
    """The creator holds CAN_MANAGE and the app runs as the creator: its SQL uses the creator's data access, its variables and resource bindings are the creator's."""
    try:
        _check_bindings(p, app_resources.normalize([r.model_dump() for r in req.resources]), [])
        app = manager.create(_clean_name(req.name), req.template, kind=req.kind, description=req.description.strip(),
                             git=req.git.model_dump() if req.git else None,
                             resources=[r.model_dump() for r in req.resources], created_by=p["username"])
    except app_resources.ResourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except AppError as e:
        raise _fail(e) from None
    _audit(p, "app.create", app["id"], app["name"], {"template": app["template"], "git": bool(req.git)})
    return _shape(manager.view(app), p)


@router.get("/{app_id}")
def get_app(app_id: str, p: dict[str, Any] = Depends(current_principal)):
    _raw(app_id)
    _seen(app_id, p)
    return _shape(_view(app_id), p)


class UpdateApp(BaseModel):
    description: str | None = Field(None, max_length=500)
    starred: bool | None = None


@router.patch("/{app_id}")
def update_app(app_id: str, req: UpdateApp, p: dict[str, Any] = Depends(current_principal)):
    """The name is fixed at creation, as in the live product. Favoriting does not count as an edit."""
    app = _raw(app_id)
    _seen(app_id, p)
    if req.description is not None:
        require_level(p, "app", app_id, "CAN_MANAGE")
        app = store.update(app_id, description=req.description.strip()) or app
        _audit(p, "app.update", app_id, app["name"])
    if req.starred is not None:
        store.set_starred(app_id, req.starred)
        app = store.get(app_id) or app
    return _shape(manager.view(app), p)


@router.delete("/{app_id}", status_code=204)
def delete_app(app_id: str, p: dict[str, Any] = Depends(_manage)):
    app = store.get(app_id)
    try:
        manager.delete(app_id)
    except AppError as e:
        raise _fail(e) from None
    ml_store.delete_acl("app", app_id)
    _audit(p, "app.delete", app_id, app["name"] if app else None)


@router.post("/{app_id}/start", dependencies=[_start])
def start_app(app_id: str, request: Request, p: dict[str, Any] = Depends(_manage)):
    try:
        app = manager.start(app_id, _api_url(request), p)
    except AppError as e:
        raise _fail(e) from None
    _audit(p, "app.start", app_id, app["name"], _unsandboxed(app))
    return _shape(manager.view(app), p)


@router.post("/{app_id}/stop")
def stop_app(app_id: str, p: dict[str, Any] = Depends(_manage)):
    try:
        app = manager.stop(app_id)
    except AppError as e:
        raise _fail(e) from None
    _audit(p, "app.stop", app_id, app["name"])
    return _shape(manager.view(app), p)


@router.post("/{app_id}/restart", dependencies=[_restart])
def restart_app(app_id: str, request: Request, p: dict[str, Any] = Depends(_manage)):
    try:
        app = manager.restart(app_id, _api_url(request), p)
    except AppError as e:
        raise _fail(e) from None
    _audit(p, "app.restart", app_id, app["name"], _unsandboxed(app))
    return _shape(manager.view(app), p)


@router.post("/{app_id}/deploy", dependencies=[_deploy])
def deploy_app(app_id: str, request: Request, p: dict[str, Any] = Depends(_manage)):
    try:
        app = manager.deploy(app_id, _api_url(request), p)
    except AppError as e:
        raise _fail(e) from None
    _audit(p, "app.deploy", app_id, app["name"], _unsandboxed(app))
    return _shape(manager.view(app), p)


@router.get("/{app_id}/deployments", **paged("items"))
def list_deployments(app_id: str, p: dict[str, Any] = Depends(current_principal)):
    _raw(app_id)
    _seen(app_id, p)
    return {"items": store.list_deployments(app_id)}


class ResourcesUpdate(BaseModel):
    resources: list[ResourceIn]


@router.put("/{app_id}/resources")
def put_resources(app_id: str, req: ResourcesUpdate, p: dict[str, Any] = Depends(_manage)):
    app = _raw(app_id)
    try:
        stored = app_resources.normalize([r.model_dump() for r in req.resources])
    except app_resources.ResourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    _check_bindings(p, stored, store.get_resources(app_id))
    store.set_resources(app_id, stored)
    _audit(p, "app.resources.update", app_id, app["name"], {"keys": [r["key"] for r in stored]})
    return _shape(manager.view(store.get(app_id) or app), p)


@router.get("/{app_id}/logs", **bounded("one log text window, not a record list: tail is at most 5000 lines and an offset read is at most 1 MiB; the caller continues with the returned offset"), dependencies=[Depends(_inspect)])
def app_logs(app_id: str, tail: int = Query(500, ge=1, le=5000), offset: int | None = Query(None, ge=0)):
    try:
        return manager.logs(app_id, tail, offset)
    except AppError as e:
        raise _fail(e) from None


# ----- environment variables -----

class EnvEntry(BaseModel):
    key: str = Field(max_length=128)
    value: str | None = Field(None, max_length=MAX_ENV_VALUE)  # None or the mask keeps the stored value


class EnvUpdate(BaseModel):
    vars: list[EnvEntry] = Field(max_length=MAX_ENV_VARS)


@router.get("/{app_id}/env", **bounded("at most MAX_ENV_VARS (100) variables per app, enforced by EnvUpdate on every write"), dependencies=[Depends(_inspect)])
def get_env(app_id: str):
    _view(app_id)
    return {"vars": [{"key": k, "value": MASK} for k in store.get_env(app_id)]}


@router.put("/{app_id}/env", dependencies=[Depends(_manage), _edit_env])  # the variables reach the process the next time it starts (PYTHONPATH, PATH, LD_PRELOAD): like the source, they need apps.create
def put_env(app_id: str, req: EnvUpdate, p: dict[str, Any] = Depends(_manage)):
    _view(app_id)
    existing = store.get_env(app_id)
    merged: dict[str, str] = {}
    for entry in req.vars:
        key = entry.key.strip()
        if not ENV_KEY.match(key):
            raise HTTPException(status_code=400, detail=f"'{key}' is not a valid variable name (letters, digits and underscores)")
        if key.upper().startswith("LAKEHOUSE_"):
            raise HTTPException(status_code=400, detail="Names starting with LAKEHOUSE_ are set by Lakehouse Studio")
        if key in merged:
            raise HTTPException(status_code=400, detail=f"'{key}' appears twice")
        if entry.value is None or entry.value == MASK:
            if key not in existing:
                raise HTTPException(status_code=400, detail=f"Enter a value for '{key}'")
            merged[key] = existing[key]
        else:
            merged[key] = entry.value
    store.set_env(app_id, merged)
    _audit(p, "app.env.update", app_id, None, {"keys": sorted(merged)})
    return {"vars": [{"key": k, "value": MASK} for k in sorted(merged)]}


# ----- source files -----

def _file_path(app_id: str, rel: str):
    _view(app_id)
    parts = PurePosixPath(rel).parts
    if not parts or rel.startswith("/") or rel == LOG_NAME:
        raise HTTPException(status_code=400, detail="Invalid file path")
    if len(parts) > 5:
        raise HTTPException(status_code=400, detail="A file path can have at most 5 parts, for example pages/reports/q1.py")
    for part in parts:
        if part.startswith(".") or part in HIDDEN_DIRS or not FILE_PART.match(part):
            raise HTTPException(status_code=400, detail=f"'{part}' is not allowed in a file path (letters, digits, - _ . only, no leading dot)")
    root = app_dir(app_id).resolve()
    path = (root / rel).resolve()
    if root not in path.parents:
        raise HTTPException(status_code=400, detail="Invalid file path")
    return path


def _source_files(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    """Every regular file the editor lists, as (path relative to the app folder, stat): no hidden files, caches, links or the log."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in HIDDEN_DIRS]
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            if name.startswith(".") or name.endswith(".pyc") or rel == LOG_NAME:
                continue
            st = os.lstat(full)
            if stat.S_ISREG(st.st_mode):  # a link has nothing the editor can open, and a broken one nothing to stat
                yield rel, st


@router.get("/{app_id}/files", **paged("items", ident=("path",)), dependencies=[Depends(_inspect)])
def list_files(app_id: str):
    _view(app_id)
    items = [{"path": rel, "size": st.st_size, "modified": int(st.st_mtime * 1000)} for rel, st in _source_files(app_dir(app_id))]
    items.sort(key=lambda f: (f["path"] != "app.py", f["path"]))
    return {"items": items}


@router.get("/{app_id}/files/{rel:path}", dependencies=[Depends(_inspect)])
def read_file(app_id: str, rel: str):
    path = _file_path(app_id, rel)
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"{rel} not found")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 1 MB")
    try:
        return {"path": rel, "content": path.read_text(encoding="utf-8")}
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="Binary files cannot be edited here") from None


class FileBody(BaseModel):
    content: str


@router.put("/{app_id}/files/{rel:path}", dependencies=[Depends(_manage), _edit_source])
def write_file(app_id: str, rel: str, body: FileBody):
    path = _file_path(app_id, rel)
    data = body.content.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 1 MB")
    if path.is_dir():
        raise HTTPException(status_code=400, detail=f"{rel} is a directory")
    if not path.exists() and sum(1 for _ in _source_files(app_dir(app_id))) >= MAX_FILES:
        raise HTTPException(status_code=400, detail=f"An app can have at most {MAX_FILES} files")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")  # hidden temp name, then an atomic swap so watchers never see a partial file
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except OSError:
        raise HTTPException(status_code=400, detail=f"{rel} cannot be written here: a folder in its path is a file") from None
    return {"path": rel, "size": len(data), "modified": int(time.time() * 1000)}


@router.delete("/{app_id}/files/{rel:path}", status_code=204, dependencies=[Depends(_manage), _edit_source])
def delete_file(app_id: str, rel: str):
    path = _file_path(app_id, rel)
    if rel == "app.py":
        raise HTTPException(status_code=400, detail="app.py is the entry point and cannot be deleted")
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"{rel} not found")
    path.unlink()
    root = app_dir(app_id).resolve()
    parent = path.parent
    while parent != root and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


# ----- reverse proxy -----

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "host"}
_http: httpx.AsyncClient | None = None


def _client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None), follow_redirects=False,
                                  limits=httpx.Limits(max_connections=200, max_keepalive_connections=20))
    return _http


_IDENTITY_HEADERS = ("x-forwarded-user", "x-forwarded-email", "x-forwarded-preferred-username", "x-forwarded-access-token", "x-forwarded-host", "x-real-ip", "x-request-id")


def _identity_headers(principal: dict[str, Any] | None, client_ip: str | None, host: str | None) -> list[tuple[str, str]]:
    """What the app learns about the person using it (Databricks apps get the same names): never taken from the browser's own request.
    There is no access token: the app acts as its creator, not as the visitor."""
    out: list[tuple[str, str]] = []
    if principal is not None:
        name = principal["username"]
        out += [("x-forwarded-user", principal["id"]), ("x-forwarded-preferred-username", name)]
        if "@" in name:
            out.append(("x-forwarded-email", name))
    if client_ip:
        out.append(("x-real-ip", client_ip))
    if host:
        out.append(("x-forwarded-host", host))
    return [*out, ("x-request-id", str(uuid.uuid4()))]


def _upstream_path(app: dict[str, Any], path: str) -> str:
    # Streamlit is configured with baseUrlPath equal to the proxy prefix, so it expects the prefix; ASGI apps get --root-path.
    return f"{proxy_prefix(app['id'])}/{path}" if app["kind"] == "streamlit" else f"/{path}"


def _scoped_cookie(value: bytes, app_id: str) -> bytes | None:
    """An app's Set-Cookie confined to its own proxy path: Path is forced to the app's prefix and Domain is dropped, so an app cannot
    set or overwrite cookies for the rest of the API. A cookie named like the session cookie (or with a __Host-/__Secure- prefix) is dropped."""
    parts = [p.strip() for p in value.decode("latin-1").split(";")]
    name = parts[0].partition("=")[0].strip()
    if not name or name == auth_config.SESSION_COOKIE or name.startswith(("__Host-", "__Secure-")):
        return None
    attrs = [p for p in parts[1:] if p and p.partition("=")[0].strip().lower() not in ("path", "domain")]
    return "; ".join([parts[0], *attrs, f"Path={proxy_prefix(app_id)}"]).encode("latin-1")


def _notice(title: str, message: str, status: int) -> HTMLResponse:
    html = (f"<!doctype html><meta charset=utf-8><body style=\"margin:0;display:grid;place-items:center;height:100vh;"
            f"background:#12171c;color:#95a3b1;font:14px system-ui\"><div style=\"text-align:center\"><div style=\"color:#e6edf3;"
            f"font-size:16px;margin-bottom:6px\">{title}</div>{message}</div>")
    return HTMLResponse(html, status_code=status)


def _active(app_id: str) -> dict[str, Any] | None:
    app = store.get(app_id)
    return app if app and app["status"] in ACTIVE and app["port"] else None


@router.api_route("/{app_id}/proxy", methods=["GET", "HEAD"], include_in_schema=False)
def proxy_root(app_id: str, request: Request):
    suffix = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"{proxy_prefix(app_id)}/{suffix}", status_code=307)


@router.api_route("/{app_id}/proxy/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
                  include_in_schema=False, dependencies=[Depends(_use)])
async def proxy_http(app_id: str, path: str, request: Request):
    if not store.get(app_id):
        return _notice("App not found", "It may have been deleted.", 404)
    app = _active(app_id)
    if not app:
        return _notice("This app is not running", "Start it from the Lakehouse Studio Apps page.", 503)
    url = f"http://127.0.0.1:{app['port']}{_upstream_path(app, quote(path, safe='/:@!$&()*+,;=-._~'))}"
    if request.url.query:
        url += f"?{request.url.query}"
    has_body = request.method not in ("GET", "HEAD", "OPTIONS") and (
        "content-length" in request.headers or "transfer-encoding" in request.headers)
    headers = [(k, v) for k, v in request.headers.items()
               if k.lower() not in HOP_BY_HOP and k.lower() not in _IDENTITY_HEADERS and (has_body or k.lower() != "content-length")]  # a body-less request must not announce one
    headers += _identity_headers(getattr(request.state, "principal", None), request.headers.get("x-forwarded-for"), request.headers.get("host"))
    upstream_request = _client().build_request(
        request.method, url, headers=headers, content=request.stream() if has_body else None)
    try:
        upstream = await _client().send(upstream_request, stream=True)
    except httpx.RequestError as e:
        return _notice("Could not reach the app", f"{type(e).__name__}. It may still be starting; check the Logs tab.", 502)

    out: list[tuple[bytes, bytes]] = []
    for k, v in upstream.headers.raw:
        name = k.decode("latin-1").lower()
        if name in HOP_BY_HOP or name in ("date", "server"):  # uvicorn adds its own
            continue
        if name == "set-cookie":  # keep each app's cookies (Streamlit's XSRF token) apart on the shared API host
            v = _scoped_cookie(v, app_id)
            if v is None:
                continue
        if name == "location":
            loc = v.decode("latin-1").removeprefix(f"http://127.0.0.1:{app['port']}")
            if app["kind"] != "streamlit" and loc.startswith("/") and not loc.startswith(proxy_prefix(app_id)):
                loc = proxy_prefix(app_id) + loc
            v = loc.encode("latin-1")
        out.append((k.lower(), v))
    response = StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code,
                                 background=BackgroundTask(upstream.aclose))
    response.raw_headers = out
    return response


@router.websocket("/{app_id}/proxy/{path:path}")
async def proxy_ws(ws: WebSocket, app_id: str, path: str):
    app = _active(app_id)
    principal = getattr(ws.state, "principal", None)  # absent when sign-in is off, where everyone is the owner
    if not app or (principal is not None and not await asyncio.to_thread(_may_use, principal, app_id)):
        await ws.close(code=1013 if not app else 1008)
        return
    url = f"ws://127.0.0.1:{app['port']}{_upstream_path(app, quote(path, safe='/:@!$&()*+,;=-._~'))}"
    if ws.url.query:
        url += f"?{ws.url.query}"
    extra = {k: v for k, v in ws.headers.items() if k.lower() in ("cookie", "user-agent")}
    extra.update(_identity_headers(principal, ws.headers.get("x-forwarded-for"), ws.headers.get("host")))
    try:
        upstream = await ws_connect(url, origin=ws.headers.get("origin"), subprotocols=ws.scope.get("subprotocols") or None,
                                    additional_headers=extra, compression=None, max_size=None, open_timeout=10)
    except Exception:
        await ws.close(code=1011)
        return
    await ws.accept(subprotocol=upstream.subprotocol)

    async def client_to_app() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                await upstream.send(msg["bytes"])
            elif msg.get("text") is not None:
                await upstream.send(msg["text"])

    async def app_to_client() -> None:
        async for msg in upstream:
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
            else:
                await ws.send_text(msg)

    tasks = [asyncio.create_task(client_to_app()), asyncio.create_task(app_to_client())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await upstream.close()
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass
