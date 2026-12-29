# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import config_view
from app.engines import EngineError, default_engine_name, engine_names
from app.engines.admin import admin_for, describe, describe_all
from app.governance import compute_policy
from app.pagination_routes import paged
from app.routers.settings import audit, current_principal, require
from app.stores import compute

router = APIRouter(prefix="/api/engines", tags=["engines"])
manage = require("engines.manage")


def _known(name: str) -> None:
    if name not in engine_names():
        raise HTTPException(status_code=404, detail=f"unknown engine: {name}")


def shown(p: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    """An engine as the caller may see it: the folder, host and port of its connection and the dbt profile (which repeats them) are for people who manage engines."""
    return config_view.for_caller(p, "engines.manage", info, blank={"config": {}, "dbt_profile": ""}, text=("detail",))


@router.get("", **paged("engines", ident=("name",)))
def list_engines(p: dict[str, Any] = Depends(current_principal)):
    return {"default": default_engine_name(), "engines": [shown(p, d) for d in describe_all()]}


@router.get("/{name}")
def get_engine_info(name: str, p: dict[str, Any] = Depends(current_principal)):
    _known(name)
    return shown(p, describe(name))


class ConfigBody(BaseModel):
    config: dict[str, Any]


@router.post("/{name}/test")
def test_connection(name: str, body: ConfigBody, p: dict[str, Any] = Depends(manage)):
    _known(name)
    try:
        return admin_for(name).test(body.config)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{name}/config")
def save_config(name: str, body: ConfigBody, p: dict[str, Any] = Depends(manage)):
    _known(name)
    compute_policy.enforce("engine.configure", {"name": name, "engine": name, "host": str(body.config.get("host") or "")}, resource_id=name)
    try:
        admin_for(name).configure(body.config)
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))
    changed = sorted(k for k in body.config if k != "password")
    audit(p, "engine.configure", "engine", name, name, {"fields": changed, "password_changed": bool(body.config.get("password"))})
    return describe(name)


def _lifecycle(name: str, action: str, p: dict[str, Any]) -> dict[str, Any]:
    _known(name)
    adm = admin_for(name)
    if action == "stop":
        busy = [w["name"] for w in compute.warehouses_for_engine(name) if w["state"] in ("Starting", "Running") and w["active_queries"]]
        if busy:
            raise HTTPException(status_code=409, detail=f"warehouses with running queries use this engine: {', '.join(busy)}")
    try:
        getattr(adm, action)()
    except EngineError as e:
        audit(p, f"engine.{action}", "engine", name, name, {"error": str(e)}, outcome="failed")
        raise HTTPException(status_code=400, detail=str(e))
    if action == "stop":
        for w in compute.warehouses_for_engine(name):
            if w["state"] in ("Starting", "Running"):
                compute.set_state(w["id"], "Stopped")
    audit(p, f"engine.{action}", "engine", name, name)
    return describe(name)


@router.post("/{name}/start")
def start_engine(name: str, p: dict[str, Any] = Depends(manage)):
    return _lifecycle(name, "start", p)


@router.post("/{name}/stop")
def stop_engine(name: str, p: dict[str, Any] = Depends(manage)):
    return _lifecycle(name, "stop", p)


@router.post("/{name}/restart")
def restart_engine(name: str, p: dict[str, Any] = Depends(manage)):
    _lifecycle(name, "stop", p)
    return _lifecycle(name, "start", p)
