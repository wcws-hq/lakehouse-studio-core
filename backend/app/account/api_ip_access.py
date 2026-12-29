# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""IP access lists over HTTP, served by the control plane (the same process that enforces them).

`rest_router` is the Databricks IP Access Lists API at `/api/2.0/ip-access-lists` (list, create, get, replace, update, delete), usable with a session or an API
token of an account admin. `router`, mounted under `/api/account`, is what the settings page adds: the overview with the caller's own address, the master switch
(Databricks `enableIpAccessLists`) and a preview of what an edit would do. Every route needs the account admin role.

A change that would stop the caller's own address from passing is refused with 409 `ip_lockout`; `?force=true` repeats it anyway. See `ip_access.py`.
"""
from typing import Any

from fastapi import APIRouter, Body, Depends, Request

from app.account import ip_access
from app.account.deps import account_admin

PREFIX = "/api/2.0/ip-access-lists"
rest_router = APIRouter(prefix=PREFIX, tags=["ip-access-lists"])
router = APIRouter(tags=["account"])  # mounted under /api/account by routers/account.py


def _caller_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@rest_router.get("")
def list_lists(_p: dict[str, Any] = Depends(account_admin)):
    return {"ip_access_lists": ip_access.get_all()}


@rest_router.post("")
def create_list(request: Request, body: Any = Body(None), force: bool = False, p: dict[str, Any] = Depends(account_admin)):
    return {"ip_access_list": ip_access.create(body, ip_access.actor_of(p), _caller_ip(request), force)}


@rest_router.get("/{list_id}")
def get_list(list_id: str, _p: dict[str, Any] = Depends(account_admin)):
    return {"ip_access_list": ip_access.get_one(list_id)}


@rest_router.put("/{list_id}")
def replace_list(list_id: str, request: Request, body: Any = Body(None), force: bool = False, p: dict[str, Any] = Depends(account_admin)):
    return {"ip_access_list": ip_access.replace(list_id, body, ip_access.actor_of(p), _caller_ip(request), force)}


@rest_router.patch("/{list_id}")
def update_list(list_id: str, request: Request, body: Any = Body(None), force: bool = False, p: dict[str, Any] = Depends(account_admin)):
    return {"ip_access_list": ip_access.update(list_id, body, ip_access.actor_of(p), _caller_ip(request), force)}


@rest_router.delete("/{list_id}")
def delete_list(list_id: str, request: Request, force: bool = False, p: dict[str, Any] = Depends(account_admin)):
    ip_access.delete(list_id, ip_access.actor_of(p), _caller_ip(request), force)
    return {}


@router.get("/ip-access")
def overview(request: Request, _p: dict[str, Any] = Depends(account_admin)):
    return ip_access.overview(_caller_ip(request))


@router.put("/ip-access/enabled")
def set_enabled(request: Request, body: Any = Body(None), force: bool = False, p: dict[str, Any] = Depends(account_admin)):
    if not isinstance(body, dict) or set(body) != {"enabled"}:
        raise ip_access.invalid("Send {\"enabled\": true} or {\"enabled\": false}.")
    ip_access.set_enabled(ip_access.flag(body["enabled"]), ip_access.actor_of(p), _caller_ip(request), force)
    return ip_access.overview(_caller_ip(request))


@router.post("/ip-access/preview")
def preview(request: Request, body: Any = Body(None), _p: dict[str, Any] = Depends(account_admin)):
    return ip_access.preview(body, _caller_ip(request))
