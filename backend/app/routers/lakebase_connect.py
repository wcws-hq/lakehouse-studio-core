# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL connection endpoint and activity: `/api/lakebase/{instance}/connect/**` and `/api/lakebase/{instance}/activity/**`.

Connect: the PgBouncer endpoint (state, settings, exposure, certificates) and the database credentials issued through it. Administrators (`engines.manage`)
configure the endpoint and see every credential; a person with `sql.execute` issues, rotates and revokes their own credentials only (another person's
credential answers 404). Activity: sessions of the instance, ending them (administrators), the pooler's pools and its connection log."""
import logging
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from app.auth import rbac, scopes
from app.lakebase import activity, credentials, deps, instances, pooler, tls
from app.lakebase import sql as lbsql
from app.lakebase.errors import LakebaseError
from app.lakebase.instances import Instance
from app.pagination_routes import bounded
from app.routers.settings import require

router = APIRouter(prefix="/api/lakebase", tags=["lakebase"])
log = logging.getLogger("uvicorn.error")

issue = require(*credentials.ISSUE_PERMISSIONS)
HOST_PLACEHOLDER = "your-server-address"
MAX_NAME = 63


def is_manager(p: dict[str, Any]) -> bool:
    return rbac.has_any(p["id"], *credentials.ADMIN_PERMISSIONS)


def _own(p: dict[str, Any]) -> str | None:
    """The owner filter of a credential query: everyone for an administrator, the caller's own otherwise."""
    return None if is_manager(p) else p["id"]


def _client_address(request: Request) -> str | None:
    client = request.scope.get("client")
    return client[0] if client else None


def _sync(inst: Instance, roles: set[str] | None = None) -> bool:
    """Make a running pooler follow a credential change now. False when it could not (the maintenance pass repeats it within seconds)."""
    try:
        pooler.sync(inst)
        if roles:
            pooler.kill_clients(inst, roles)
        return True
    except (LakebaseError, psycopg.Error) as e:
        log.warning("Managed PostgreSQL: the pooler of %s did not follow a credential change: %s", inst.id, e)
        return False


# ------------------------------------------------------------------------------------------------------------------------------ state

def _connection(inst: Instance, state: dict[str, Any]) -> dict[str, Any]:
    """What a client needs to connect: where, which database by default, how TLS is checked."""
    s = state["settings"]
    exposed = state["exposure"]["effective"]
    host = (s["hostnames"][0] if s["hostnames"] else state["exposure"]["public_bind"] if state["exposure"]["public_bind"] not in (None, "0.0.0.0", "::") else HOST_PLACEHOLDER) if exposed else pooler.LOOPBACK
    try:
        database = lbsql.admin_config(inst)["database"]
    except LakebaseError:
        database = None
    tls_mode = s["tls_mode"]
    return {"host": host, "port": state["port"], "database": database, "exposed": exposed, "tls_mode": tls_mode,
            "sslmode": "verify-full" if tls_mode == "require" else "prefer", "ca_available": tls.ca_pem(inst) is not None, "pooling_mode": s["pool_mode"],
            "public_hostnames": s["hostnames"]}


def _state(inst: Instance, p: dict[str, Any], request: Request) -> dict[str, Any]:
    state = pooler.status(inst)
    out = {"instance": inst.id, "connection": _connection(inst, state), "your_address": _client_address(request), "manager": is_manager(p),
           "policy": {"min_password_length": credentials.MIN_PASSWORD_LENGTH, "max_active_per_user": credentials.MAX_ACTIVE_PER_USER, "max_addresses": scopes.MAX_IP_ENTRIES,
                      "token_min_minutes": credentials.TOKEN_MIN_MINUTES, "token_max_minutes": credentials.TOKEN_MAX_MINUTES, "password_max_minutes": credentials.PASSWORD_MAX_MINUTES,
                      "default_connection_limit": credentials.DEFAULT_CONNECTION_LIMIT, "max_connection_limit": credentials.MAX_CONNECTION_LIMIT,
                      "profiles": list(credentials.PROFILES), "kinds": list(credentials.KINDS), "limits": pooler.LIMITS},
           "state": state["state"], "detail": state["detail"], "notes": state["notes"], "enabled": state["enabled"], "tool": {"found": state["tool"]["found"], "version": state["tool"]["version"],
                                                                                                       "install": state["tool"]["install"]},
           "tls": state["tls"] and {k: v for k, v in state["tls"].items() if k in ("ca_fingerprint_sha256", "server_expires_at", "server_days_left", "ca_expires_at", "hostnames")}}
    if is_manager(p):
        out |= {"settings": state["settings"], "exposure": state["exposure"], "pid": state["pid"], "last_error": state["last_error"], "restarts": state["restarts"],
                "tool": state["tool"]}
    return out


@router.get("/{instance}/connect/summary")
def connect_summary(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """One small record for the overview: is the endpoint on, where, with TLS, and how many credentials are active."""
    if not inst.managed:
        return {"available": False, "enabled": False, "state": "unavailable", "bind": None, "port": None, "tls_required": False, "credentials": 0,
                "detail": "The connection endpoint needs the managed local cluster."}
    return pooler.summary(inst)


@router.get("/{instance}/connect")
def connect_state(request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(issue)):
    """The endpoint's state and everything a client needs to connect. Settings, exposure and process details only for administrators."""
    instances.require_managed(inst, "The connection endpoint")
    return _state(inst, p, request)


class SettingsIn(BaseModel):
    pool_mode: Literal["transaction", "session"] | None = None
    default_pool_size: int | None = Field(default=None, ge=pooler.LIMITS["default_pool_size"][0], le=pooler.LIMITS["default_pool_size"][1])
    max_client_conn: int | None = Field(default=None, ge=pooler.LIMITS["max_client_conn"][0], le=pooler.LIMITS["max_client_conn"][1])
    server_idle_timeout: int | None = Field(default=None, ge=pooler.LIMITS["server_idle_timeout"][0], le=pooler.LIMITS["server_idle_timeout"][1])
    client_idle_timeout: int | None = Field(default=None, ge=pooler.LIMITS["client_idle_timeout"][0], le=pooler.LIMITS["client_idle_timeout"][1])
    query_timeout: int | None = Field(default=None, ge=pooler.LIMITS["query_timeout"][0], le=pooler.LIMITS["query_timeout"][1])
    tls_mode: Literal["require", "prefer", "allow"] | None = None
    hostnames: list[Annotated[str, Field(max_length=253)]] | None = Field(default=None, max_length=tls.MAX_HOSTNAMES)


@router.put("/{instance}/connect/settings")
def update_settings(body: SettingsIn, request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Change pooling, limits, timeouts, TLS mode or public host names. A running endpoint reloads (it restarts only when its address changes)."""
    patch = body.model_dump(exclude_none=True)
    try:
        pooler.apply_settings(inst, patch)
    except LakebaseError as e:
        deps.audit(p, "lakebase.pooler.settings", inst, {"changes": patch, "error": e.message}, outcome="failed")
        raise
    deps.audit(p, "lakebase.pooler.settings", inst, {"changes": patch})
    return _state(inst, p, request)


@router.post("/{instance}/connect/enable")
def enable_endpoint(request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Start the endpoint and keep it on across restarts. Calling it while it runs changes nothing."""
    try:
        pooler.enable(inst)
    except LakebaseError as e:
        deps.audit(p, "lakebase.pooler.enable", inst, {"error": e.message}, outcome="failed")
        raise
    deps.audit(p, "lakebase.pooler.enable", inst)
    return _state(inst, p, request)


@router.post("/{instance}/connect/disable")
def disable_endpoint(request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Stop the endpoint (clients are disconnected) and keep it off. Calling it twice changes nothing."""
    pooler.disable(inst)
    deps.audit(p, "lakebase.pooler.disable", inst)
    return _state(inst, p, request)


class ExposureIn(BaseModel):
    expose: bool
    confirm: str = Field(default="", max_length=MAX_NAME + 16)


@router.post("/{instance}/connect/exposure")
def set_exposure(body: ExposureIn, request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Let the endpoint listen beyond this machine, or take it back to 127.0.0.1. Turning it on needs the server's public bind setting, required TLS, a
    credential with an allow-list and the instance name typed in `confirm`. Both directions are written to the audit log."""
    instances.require_managed(inst, "The connection endpoint")
    if body.expose and body.confirm != inst.id:
        raise LakebaseError(f"Type the instance name ({inst.id}) to confirm that its database port is opened to the network.", code="confirmation_required")
    try:
        state = pooler.set_exposure(inst, body.expose)
    except LakebaseError as e:
        deps.audit(p, "lakebase.pooler.expose", inst, {"expose": body.expose, "error": e.message}, outcome="failed")
        raise
    deps.audit(p, "lakebase.pooler.expose", inst, {"expose": body.expose, "bind": state["bind"], "port": state["port"]})
    return _state(inst, p, request)


class TlsRotateIn(BaseModel):
    new_ca: bool = False
    confirm: str = Field(default="", max_length=MAX_NAME + 16)


@router.post("/{instance}/connect/tls/rotate")
def rotate_tls(body: TlsRotateIn, request: Request, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Issue a new server certificate now. With `new_ca` the authority is replaced too (every client then needs the new CA: the instance name is typed in
    `confirm`). Calling it again only issues another certificate."""
    instances.require_managed(inst, "The connection endpoint")
    if body.new_ca and body.confirm != inst.id:
        raise LakebaseError(f"Type the instance name ({inst.id}) to confirm that every client must fetch the new CA.", code="confirmation_required")
    tls.rotate(inst, pooler.settings(inst)["hostnames"], new_ca=body.new_ca)
    if pooler.is_running(inst):
        pooler.reload(inst)
    deps.audit(p, "lakebase.tls.rotate", inst, {"new_ca": body.new_ca})
    return _state(inst, p, request)


@router.get("/{instance}/connect/ca.pem")
def ca_certificate(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """The public CA certificate clients use with `sslmode=verify-full` (never a key)."""
    instances.require_managed(inst, "The connection endpoint")
    pem = tls.ca_pem(inst)
    if pem is None:
        raise LakebaseError("No certificate exists yet. Turn the endpoint on first.", status=404, code="no_certificate")
    return Response(pem, media_type="application/x-pem-file", headers={"Content-Disposition": f'attachment; filename="lakebase-{inst.id.replace(":", "_")}-ca.pem"'})


# ------------------------------------------------------------------------------------------------------------------------------ credentials

Schemas = list[Annotated[str, Field(min_length=1, max_length=63)]]
Addresses = list[Annotated[str, Field(min_length=1, max_length=64)]]


class CredentialIn(BaseModel):
    name: str = Field(min_length=2, max_length=40)
    kind: Literal["password", "token"] = "password"
    profile: Literal["read_only", "read_write"] = "read_only"
    database: str = Field(min_length=1, max_length=63)
    schemas: Schemas = Field(min_length=1, max_length=credentials.MAX_SCHEMAS)  # no default: a credential reaches only schemas that were named, and `public` is not assumed
    allowed_addresses: Addresses = Field(default_factory=list, max_length=scopes.MAX_IP_ENTRIES)
    lifetime_minutes: int | None = Field(default=None, ge=1, le=credentials.PASSWORD_MAX_MINUTES)
    connection_limit: int = Field(default=credentials.DEFAULT_CONNECTION_LIMIT, ge=1, le=credentials.MAX_CONNECTION_LIMIT)
    password: str | None = Field(default=None, max_length=credentials.MAX_PASSWORD_LENGTH)


class RotateIn(BaseModel):
    password: str | None = Field(default=None, max_length=credentials.MAX_PASSWORD_LENGTH)
    lifetime_minutes: int | None = Field(default=None, ge=1, le=credentials.PASSWORD_MAX_MINUTES)
    allowed_addresses: Addresses | None = Field(default=None, max_length=scopes.MAX_IP_ENTRIES)


class AllowedIn(BaseModel):
    allowed_addresses: Addresses = Field(max_length=scopes.MAX_IP_ENTRIES)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/{instance}/connect/credentials", **bounded("keeps its own page and page_size paging with a total: page_size at most credentials.PAGE_MAX (200), default 25, enforced by Query(le) and by credentials.listing"))
def list_credentials(q: str = Query(default="", max_length=64), state: Literal["", "active", "expired", "revoked", "pending"] = "",
                     page: int = Query(default=1, ge=1), page_size: int = Query(default=25, ge=1, le=credentials.PAGE_MAX),
                     inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(issue)):
    """One page of credentials: everyone's for an administrator, the caller's own otherwise."""
    instances.require_managed(inst, "Database credentials")
    rows, total = credentials.listing(inst, owner_id=_own(p), q=q, state=state, offset=(page - 1) * page_size, limit=page_size)
    return {"credentials": rows, "total": total, "page": page, "page_size": page_size, "counts": credentials.counts(inst, _own(p))}


@router.post("/{instance}/connect/credentials")
def create_credential(body: CredentialIn, response: Response, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(issue)):
    """Issue a credential. The generated password is in this response once and nowhere else. Creating the same name again as the same person answers
    `created: false` and changes nothing."""
    instances.require_managed(inst, "Database credentials")
    _no_store(response)
    try:
        row, secret, created = credentials.create(inst, name=body.name, owner=p, kind=body.kind, profile=body.profile, database=body.database, schemas=body.schemas,
                                                  allowed=body.allowed_addresses, lifetime_minutes=body.lifetime_minutes, connection_limit=body.connection_limit, password=body.password)
    except LakebaseError as e:
        deps.audit(p, "lakebase.credential.create", inst, {"name": body.name, "profile": body.profile, "database": body.database, "error": e.message}, outcome="failed")
        raise
    synced = True
    if created:
        synced = _sync(inst)
        deps.audit(p, "lakebase.credential.create", inst, credentials.audit_details(row))
    return {"credential": credentials.view(row), "secret": secret, "created": created, "pooler_synced": synced}


@router.post("/{instance}/connect/credentials/{name}/rotate")
def rotate_credential(name: str, response: Response, body: RotateIn | None = None, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(issue)):
    """Give the credential a new password (shown once). The old one stops working and open sessions are ended."""
    instances.require_managed(inst, "Database credentials")
    _no_store(response)
    body = body or RotateIn()
    row = credentials.get(inst, name, _own(p))
    try:
        fresh, secret = credentials.rotate(inst, row, password=body.password, lifetime_minutes=body.lifetime_minutes, allowed=body.allowed_addresses)
    except LakebaseError as e:
        deps.audit(p, "lakebase.credential.rotate", inst, {**credentials.audit_details(row), "error": e.message}, outcome="failed")
        raise
    synced = _sync(inst, {fresh["role"]})
    deps.audit(p, "lakebase.credential.rotate", inst, credentials.audit_details(fresh))
    return {"credential": credentials.view(fresh), "secret": secret, "pooler_synced": synced}


@router.patch("/{instance}/connect/credentials/{name}")
def update_credential(name: str, body: AllowedIn, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(issue)):
    """Replace the credential's allow-list. Connections from addresses that are no longer allowed are dropped."""
    instances.require_managed(inst, "Database credentials")
    row = credentials.get(inst, name, _own(p))
    try:
        fresh = credentials.set_allowed(inst, row, body.allowed_addresses)
    except LakebaseError as e:
        deps.audit(p, "lakebase.credential.update", inst, {**credentials.audit_details(row), "error": e.message}, outcome="failed")
        raise
    synced = _sync(inst, {fresh["role"]})
    deps.audit(p, "lakebase.credential.update", inst, credentials.audit_details(fresh))
    return {"credential": credentials.view(fresh), "pooler_synced": synced}


@router.delete("/{instance}/connect/credentials/{name}")
def revoke_credential(name: str, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(issue)):
    """Revoke: the role is dropped, its sessions are ended and the pooler stops accepting it. Repeating answers `revoked: false`."""
    instances.require_managed(inst, "Database credentials")
    row = credentials.get(inst, name, _own(p))
    try:
        changed = credentials.revoke(inst, row)
    except LakebaseError as e:
        deps.audit(p, "lakebase.credential.revoke", inst, {**credentials.audit_details(row), "error": e.message}, outcome="failed")
        raise
    synced = _sync(inst, {row["role"]})
    if changed:
        deps.audit(p, "lakebase.credential.revoke", inst, credentials.audit_details(credentials.get(inst, name)))
    return {"name": name, "revoked": changed, "pooler_synced": synced}


# ------------------------------------------------------------------------------------------------------------------------------ activity

@router.get("/{instance}/activity/sessions", **bounded("keeps its own page and page_size paging with a total: page_size at most activity.PAGE_MAX (200), default 50, enforced by Query(le) and by activity.sessions"))
def list_sessions(state: str = Query(default="", max_length=32), database: str = Query(default="", max_length=63), user: str = Query(default="", max_length=63),
                  q: str = Query(default="", max_length=100), include_idle: bool = True, page: int = Query(default=1, ge=1),
                  page_size: int = Query(default=50, ge=1, le=activity.PAGE_MAX), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.current_principal)):
    """Client sessions of the instance. Administrators see all of them with the statement text; anyone else sees the sessions of their own credentials."""
    manager = is_manager(p)
    only = None if manager else credentials.owned_roles(inst, p["id"])
    if only is not None and not only:
        return {"sessions": [], "total": 0, "limit": page_size, "offset": (page - 1) * page_size, "scope": "own", "can_end": False}
    with deps.engine_errors():
        result = activity.sessions(inst, only_roles=only, state=state, database=database, user=user, q=q, include_idle=include_idle, offset=(page - 1) * page_size, limit=page_size)
    return {**result, "scope": "all" if manager else "own", "can_end": manager}


def _end(inst: Instance, pid: int, p: dict[str, Any], *, cancel: bool) -> dict[str, Any]:
    action = "lakebase.session.cancel" if cancel else "lakebase.session.terminate"
    try:
        result = activity.end_session(inst, pid, cancel=cancel)
    except LakebaseError as e:
        deps.audit(p, action, inst, {"pid": pid, "error": e.message}, outcome="denied" if e.code == "protected_session" else "failed")
        raise
    deps.audit(p, action, inst, {"pid": pid, "user": result["user"], "database": result["database"], "gone": result["gone"]})
    return result


@router.post("/{instance}/activity/sessions/{pid}/terminate")
def terminate_session(pid: int, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """End a session. A session that is already gone answers `gone: true`; this connection, non-client backends and the administrator role's sessions are refused."""
    return _end(inst, pid, p, cancel=False)


@router.post("/{instance}/activity/sessions/{pid}/cancel")
def cancel_session(pid: int, inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Cancel the statement a session is running and leave the session open."""
    return _end(inst, pid, p, cancel=True)


@router.get("/{instance}/activity/pooler")
def pooler_stats(inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Pools and traffic counters from the PgBouncer console (loopback only)."""
    instances.require_managed(inst, "The connection endpoint")
    return pooler.stats(inst)


@router.get("/{instance}/activity/connections", **bounded("the newest events from the tail of the pooler log, at most activity.LOG_LIMIT_MAX (500): limit has Query(le) and activity.connection_log clamps it"))
def connection_log(kind: Literal["", "connect", "disconnect", "failed_login"] = "", user: str = Query(default="", max_length=63),
                   limit: int = Query(default=100, ge=1, le=activity.LOG_LIMIT_MAX), inst: Instance = Depends(deps.instance), p: dict[str, Any] = Depends(deps.manage)):
    """Recent connects, disconnects and failed logins from the pooler log, newest first."""
    instances.require_managed(inst, "The connection endpoint")
    return activity.connection_log(pooler.log_path(inst), limit=limit, kind=kind, user=user)
