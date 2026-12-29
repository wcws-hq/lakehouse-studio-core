# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`/api/environments*`: the control-plane HTTP API, served by the proxy process (never by an environment instance).

Reading needs a signed-in user; switching also needs the workspace to admit them. Creating and deleting environments needs the account admin role. Changing one
environment's settings, variables, access, connections or lifecycle needs admin.manage *in that environment* (its role assignments
apply), and, when the environment lists `settings_editors`, membership in that list; the workspace owner is always allowed so a wrong
list cannot lock everyone out.
"""
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from starlette.middleware.cors import CORSMiddleware

from app import validation
from app.account import access, api_ip_access, api_scim, api_sp_secrets, ip_access
from app.account.deps import account_admin
from app.auth import config as auth_config
from app.auth import rbac
from app.auth import config_view, hashgate
from app.auth import store as auth_store
from app.auth.middleware import AuthMiddleware
from app.env import clone, promotion, provision, restore_api, runtime
from app.env.manager import Manager
from app.governance.context import PrincipalContextMiddleware
from app.routers import account
from app.routers.settings import current_principal
from app.stores import account as account_store
from app.stores import environments as control
from app.stores import settings as settings_store

COOKIE = "ls-env"
COOKIE_MAX_AGE = 365 * 24 * 3600
SWITCH_WAIT_SECONDS = 240.0

manager: Manager = None  # type: ignore[assignment]  # set by the proxy before it serves the first request


def cors_settings() -> dict[str, Any]:
    return {"allow_origins": auth_config.allowed_origins(), "allow_credentials": True, "allow_methods": ["*"], "allow_headers": ["*"]}


api = FastAPI(title="Lakehouse Studio environments", docs_url=None, redoc_url=None, openapi_url=None)
api.add_exception_handler(RequestValidationError, validation.handler)
api.add_exception_handler(OverflowError, validation.overflow_handler)
api.add_exception_handler(hashgate.Busy, hashgate.handler)  # no password-hash slot became free in time: 503 with Retry-After (app/auth/hashgate.py)
api.add_middleware(validation.SurrogateGuardMiddleware)  # innermost: a JSON body with an unpaired surrogate is a 422, never a 500 (app/validation.py)
api.add_middleware(PrincipalContextMiddleware)
api.add_middleware(AuthMiddleware)
api.add_middleware(CORSMiddleware, **cors_settings())


@api.exception_handler(control.StoreError)
async def _store_error(_request: Request, e: control.StoreError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(e)}, status_code=e.status)


@api.exception_handler(account_store.StoreError)
async def _account_store_error(_request: Request, e: account_store.StoreError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(e)}, status_code=e.status)


@api.exception_handler(settings_store.StoreError)
async def _settings_store_error(_request: Request, e: settings_store.StoreError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(e)}, status_code=e.status)


@api.exception_handler(ip_access.IpAccessError)
async def _ip_access_error(_request: Request, e: ip_access.IpAccessError):
    from fastapi.responses import JSONResponse
    return JSONResponse(e.body(), status_code=e.status)


api.include_router(account.control_router)
api.include_router(api_ip_access.rest_router)  # the Databricks IP Access Lists API; served here because the lists are account wide and enforced by this process
api.include_router(api_sp_secrets.rest_router)  # the Databricks account style Service Principal Secrets API (OAuth M2M secrets live in the shared identity file)
api.include_router(api_scim.router)  # the Databricks account SCIM API (`/api/2.1/accounts/{account_id}/scim/v2`, and 2.0): identity is shared by every workspace
api.include_router(restore_api.control_router)  # before the generic `/{slug}/{action}` route below, which would swallow `restore-backup`


# ---------------------------------------------------------------- helpers

def selected_slug(cookie: str | None, header: str | None = None) -> str:
    """The environment of a request: the X-Lakehouse-Env header when sent, even an unknown slug, which the proxy then answers 404 instead of silently working in the default
    environment; else the ls-env cookie when it names an environment (a deleted one falls back); else the default."""
    if header:
        return header
    if cookie and control.find_env(cookie):
        return cookie
    return control.default_env()["slug"]


def view(env: dict[str, Any]) -> dict[str, Any]:
    return {**{k: v for k, v in env.items() if k not in ("duckdb_file", "dbt_dir", "position")}, **manager.status(env["slug"]),
            "suspended": account_store.is_suspended(env["slug"])}


def shown(env: dict[str, Any], principal: dict[str, Any]) -> dict[str, Any]:
    """`view` for a person who only reads: the port, process, error text and data folder of the instance are for the account admins and the admins of that workspace."""
    full = view(env)
    if access.is_account_admin(principal) or "admin.manage" in permissions_in(principal, env["slug"]):
        return full
    return config_view.redact(full, drop=("port_offset", "instance_port", "data_root", "pid", "last_error"))


def permissions_in(principal: dict[str, Any], slug: str) -> set[str]:
    with rbac.use_environment(slug):
        return set(rbac.effective_permissions(principal["id"]))


def env_admin(slug: str, principal: dict[str, Any]) -> dict[str, Any]:
    """The environment, after checking that `principal` may change its settings."""
    env = control.get_env(slug)
    if "admin.manage" not in permissions_in(principal, slug):
        raise HTTPException(status_code=403, detail=f"Changing {env['name']} needs the admin role in that environment.")
    if not runtime.is_settings_editor(principal, env):
        raise HTTPException(status_code=403, detail=f"Only {', '.join(env['settings_editors'])} may change the settings of {env['name']}.",
                            headers={"X-Environment-Code": "settings_restricted"})
    return env


def require_assigned(slug: str, principal: dict[str, Any]) -> None:
    """403 unless the workspace is open to everyone or `principal` is assigned to it (account admins always pass)."""
    if not access.workspace_allowed(principal, slug):
        raise HTTPException(status_code=403, detail=f"You are not assigned to {control.get_env(slug)['name']}. Ask an account admin to add you.",
                            headers={"X-Account-Code": "workspace_not_assigned"})


# ---------------------------------------------------------------- list, switch, create

@api.get("/api/environments")
async def list_environments(request: Request, principal: dict = Depends(current_principal)):
    """Only the workspaces the caller may enter: a workspace restricted to assigned users is hidden from everyone else (account admins see all)."""
    return {"items": [shown(e, principal) for e in control.list_envs() if access.workspace_allowed(principal, e["slug"])],
            "current": selected_slug(request.cookies.get(COOKIE), request.headers.get("x-lakehouse-env")), "managed": True}


class SwitchBody(BaseModel):
    slug: str


@api.post("/api/environments/switch")
async def switch(body: SwitchBody, response: Response, principal: dict = Depends(current_principal)):
    env = control.get_env(body.slug)
    if not access.workspace_allowed(principal, body.slug):
        raise HTTPException(status_code=403, detail=f"You are not assigned to {env['name']}. Ask an account admin to add you.", headers={"X-Account-Code": "workspace_not_assigned"})
    if account_store.is_suspended(body.slug):
        raise HTTPException(status_code=409, detail=f"{env['name']} is suspended by an account admin.", headers={"X-Account-Code": "environment_suspended"})
    if not await manager.ensure(body.slug, SWITCH_WAIT_SECONDS):
        st = manager.status(body.slug)
        raise HTTPException(status_code=503, detail=f"{env['name']} did not start: {st['last_error'] or 'it is still starting, try again in a moment'}")
    response.set_cookie(COOKIE, body.slug, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/", secure=auth_config.cookie_secure("http"))
    auth_store.record_visit(principal["id"], body.slug)  # the workspace picker shows when each workspace was last opened
    return {"current": body.slug, "env": shown(env, principal)}


@api.post("/api/environments", status_code=201)
async def create_environment(body: provision.CreateBody, principal: dict = Depends(account_admin)):
    return view(await provision.create(manager, body, principal["username"]))


# ---------------------------------------------------------------- one environment

@api.get("/api/environments/audit")
async def audit_log(slug: str | None = None, limit: int = 200, p: dict = Depends(current_principal)):
    if slug:
        require_assigned(slug, p)
    return {"items": [r for r in control.list_audit(slug, limit) if r["env"] is None or access.workspace_allowed(p, r["env"])]}


@api.get("/api/environments/connection-kinds")
async def connection_kinds(_p: dict = Depends(current_principal)):
    return {"items": clone.CONNECTION_KINDS}


@api.get("/api/environments/promotions/kinds")
async def promotion_kinds(_p: dict = Depends(current_principal)):
    return {"items": promotion.kinds()}


# ---------------------------------------------------------------- promotion

class MappingBody(BaseModel):
    engine: dict[str, str] | None = None
    warehouse: dict[str, str] | None = None
    catalog: dict[str, str] | None = None
    schema_: dict[str, str] | None = Field(None, alias="schema")
    text: list[dict[str, str]] | None = None

    def clean(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, exclude_none=True)


class PreviewBody(BaseModel):
    source: str
    target: str
    kinds: list[str]
    mapping: MappingBody | None = None


@api.post("/api/environments/promotions/preview")
async def promotion_preview(body: PreviewBody, principal: dict = Depends(current_principal)):
    return await promotion.preview(manager, principal["id"], body.source, body.target, body.kinds, body.mapping.clean() if body.mapping else None)


class ApplyBody(PreviewBody):
    selected: list[dict[str, str]] | None = None
    dry_run: bool = False
    confirm: str | None = None
    note: str = ""


@api.post("/api/environments/promotions")
async def promotion_apply(body: ApplyBody, principal: dict = Depends(current_principal)):
    return await promotion.apply(manager, principal["id"], principal["username"], permissions_in(principal, body.target), source=body.source,
                                 target=body.target, kind_ids=body.kinds, selected=body.selected, mapping=body.mapping.clean() if body.mapping else None,
                                 dry_run=body.dry_run, confirm=body.confirm, note=body.note.strip()[:400])


@api.get("/api/environments/promotions")
async def promotion_history(limit: int = 100, p: dict = Depends(current_principal)):
    return {"items": [r for r in control.list_promotions(limit) if access.workspace_allowed(p, r["source"]) or access.workspace_allowed(p, r["target"])]}


@api.get("/api/environments/promotions/{pid}")
async def promotion_detail(pid: str, p: dict = Depends(current_principal)):
    record = control.get_promotion(pid)
    if record["actor"] != p["username"] and not access.is_account_admin(p) and not any("admin.manage" in permissions_in(p, s) for s in (record["source"], record["target"])):
        raise HTTPException(status_code=403, detail="Only the person who ran this promotion or an admin of its source or target environment may open it.")
    return record


class RollbackBody(BaseModel):
    confirm: str | None = None


@api.post("/api/environments/promotions/{pid}/rollback")
async def promotion_rollback(pid: str, body: RollbackBody, principal: dict = Depends(current_principal)):
    record = control.get_promotion(pid)
    return await promotion.rollback(manager, principal["id"], principal["username"], permissions_in(principal, record["target"]), pid, body.confirm)


@api.get("/api/environments/{slug}")
async def get_environment(slug: str, p: dict = Depends(current_principal)):
    env = control.get_env(slug)
    require_assigned(slug, p)
    return shown(env, p)


class PatchBody(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = None
    description: str | None = None
    color: str | None = None
    protected: bool | None = None
    read_only: bool | None = None
    require_confirm: bool | None = None
    deploy_freeze: bool | None = None
    settings_editors: list[str] | None = None
    run_schedulers: bool | None = None
    idle_stop_minutes: int | None = None
    dbt_target: str | None = None
    dbt_schema_suffix: str | None = None
    default_engine: str | None = None
    default_warehouse: str | None = None
    readonly_allow: list[str] | None = None
    is_default: bool | None = None


@api.patch("/api/environments/{slug}")
async def patch_environment(slug: str, body: PatchBody, principal: dict = Depends(current_principal)):
    env_admin(slug, principal)
    patch = body.model_dump(exclude_unset=True)
    before = control.get_env(slug)
    updated = control.update_env(slug, patch)
    changed = {k: {"from": before[k], "to": updated[k]} for k in patch if before[k] != updated[k]}
    if changed:
        control.audit(principal["username"], "environment.update", slug, {"changes": changed})
    if "run_schedulers" in changed and updated["run_schedulers"] and not account_store.is_suspended(slug):
        await manager.start(slug)
    return view(updated)


@api.delete("/api/environments/{slug}")
async def delete_environment(slug: str, confirm: str = "", delete_data: bool = False, principal: dict = Depends(account_admin)):
    env = control.get_env(slug)
    provision.typed_confirmation(env, confirm, "Deleting")
    await provision.delete(manager, env, principal["username"], delete_data=delete_data)
    return {"ok": True}


# ---------------------------------------------------------------- variables, access, connections

class VariableItem(BaseModel):
    key: str
    value: str | None = None
    secret: bool = False


class VariablesBody(BaseModel):
    items: list[VariableItem]


@api.get("/api/environments/{slug}/variables")
async def get_variables(slug: str, p: dict = Depends(current_principal)):
    require_assigned(slug, p)
    return {"items": control.list_variables(slug)}


@api.put("/api/environments/{slug}/variables")
async def put_variables(slug: str, body: VariablesBody, principal: dict = Depends(current_principal)):
    env_admin(slug, principal)
    items = control.set_variables(slug, [i.model_dump() for i in body.items])
    control.audit(principal["username"], "environment.variables", slug, {"keys": [i["key"] for i in items], "secrets": [i["key"] for i in items if i["secret"]]})
    return {"items": items}


class CopyBody(BaseModel):
    from_: str = Field(alias="from")
    kinds: list[str]


@api.post("/api/environments/{slug}/copy-connections")
async def copy_connections(slug: str, body: CopyBody, principal: dict = Depends(current_principal)):
    env = env_admin(slug, principal)
    source = control.get_env(body.from_)
    if source["slug"] == slug:
        raise HTTPException(status_code=422, detail="choose a different environment to copy from")
    known = {k["id"] for k in clone.CONNECTION_KINDS}
    bad = [k for k in body.kinds if k not in known]
    if bad or not body.kinds:
        raise HTTPException(status_code=422, detail=f"unknown connection kinds: {', '.join(bad)}" if bad else "choose at least one kind of connection")
    was_running = manager.status(slug)["status"] in ("running", "starting")
    restart = not account_store.is_suspended(slug) and (was_running or env["run_schedulers"])
    await manager.stop(slug)
    try:
        copied = await run_in_threadpool(clone.copy_connections, Path(source["data_root"]), Path(env["data_root"]), body.kinds)
    except clone.CloneError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    finally:
        if restart:
            await manager.start(slug)
    control.audit(principal["username"], "environment.copy_connections", slug, {"from": source["slug"], "kinds": copied})
    return {"copied": copied, "restarted": restart}


# Last: `/{slug}/{action}` would otherwise swallow the fixed two-segment routes above.
@api.post("/api/environments/{slug}/{action}")
async def lifecycle(slug: str, action: str, principal: dict = Depends(current_principal)):
    if action not in ("start", "stop", "restart"):
        raise HTTPException(status_code=404, detail="not found")
    env = env_admin(slug, principal)
    if action != "stop" and account_store.is_suspended(slug):
        raise HTTPException(status_code=409, detail=f"{env['name']} is suspended by an account admin. Resume it from the account console first.")
    if action == "start":
        await manager.start(slug)
    elif action == "stop":
        await manager.stop(slug)
    else:
        await manager.restart(slug)
    control.audit(principal["username"], f"environment.{action}", slug)
    return view(control.get_env(slug))
