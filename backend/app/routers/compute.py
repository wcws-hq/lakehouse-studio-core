# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.pagination_routes import bounded, paged
from app.auth import config_view, rbac
from app.cloud import hosts
from app.engines import engine_names
from app.engines.admin import describe
from app.routers.settings import current_principal
from app.stores import cloud as store
from app.stores import settings as audit_store
from app.stores.settings import StoreError

router = APIRouter(prefix="/api/compute", tags=["compute"])

RUNTIME = {"duckdb": "Embedded", "chdb": "Embedded", "postgres": "Local server", "spark": "Local JVM", "uc": "Local server", "serverless": "Serverless pool"}
HOST_STATUS = {"online": "ready", "offline": "unreachable", "key_changed": "unreachable", "auth_failed": "unreachable"}
HOST_DETAIL = {"online": "Online", "offline": "Offline", "key_unpinned": "Host key not pinned", "key_changed": "Host key changed",
               "auth_failed": "Authentication failed", "unknown": "Not checked"}


@router.get("/resources", **paged(None))
def resources(p: dict[str, Any] = Depends(current_principal)):
    """Compute behind the workspace: every registered engine and every registered SSH host.

    Each row has a kind: "engine" rows are addressed by engine name, "host" rows by connection id. The address of a host and the details of a status (they can name
    folders and ports) are for people who manage engines (`config_view`)."""
    out: list[dict[str, Any]] = []
    host_list = hosts.list_hosts()
    for name in engine_names():
        d = describe(name)
        remote = name.startswith("postgres:")
        out.append({"id": name, "kind": "engine", "name": d["label"], "engine": name,
                    "type": "Remote PostgreSQL" if remote else RUNTIME.get(d["kind"], "External"), "status": d["status"],
                    "detail": d["detail"], "version": d["version"], "warehouses": d["warehouses"], "creator": "System default",
                    "can_lifecycle": d["can_lifecycle"], "can_configure": bool(d["fields"]),
                    "host_id": next((h["id"] for h in host_list if h["engine"] == name), None)})
    for h in host_list:
        components = [k for k, c in ((h["worker"] or {}).get("components") or {}).items() if c.get("installed")]
        detail = HOST_DETAIL[h["state"]] + (f" ({h['state_detail']})" if h["state_detail"] else "")
        out.append({"id": h["id"], "kind": "host", "name": h["name"], "engine": h["engine"], "type": "Remote host",
                    "status": HOST_STATUS.get(h["state"], "unknown"), "detail": detail, "version": None, "warehouses": 0,
                    "creator": store.get_connection(h["id"])["created_by"], "can_lifecycle": False, "can_configure": False,
                    "host_id": h["id"], "address": f"{h['address']}:{h['port']}", "components": components})
    return [config_view.for_caller(p, "engines.manage", row, drop=("address",), text=("detail",)) for row in out]


@router.get("/resources/{kind}/{resource_id}/events", **bounded("at most 500 audit rows are read and the limit parameter is clamped to 200 (enforced in the handler)"))
def resource_events(kind: str, resource_id: str, limit: int = 100, p: dict[str, Any] = Depends(current_principal)):
    """Recorded lifecycle and configuration events of one engine or host, newest first. Audit rows carry who did what, so they need `audit.read` or `engines.manage`."""
    if not rbac.has_any(p["id"], "audit.read", "engines.manage"):
        raise HTTPException(status_code=403, detail="requires permission audit.read or engines.manage")
    if kind == "engine":
        if resource_id not in engine_names():
            raise HTTPException(status_code=404, detail=f"unknown engine: {resource_id}")
        target_type, name = "engine", resource_id
    elif kind == "host":
        try:
            conn = store.get_connection(resource_id)
        except StoreError as e:
            raise HTTPException(status_code=e.status, detail=str(e)) from e
        target_type, name = "connection", conn["name"]
    else:
        raise HTTPException(status_code=404, detail=f"unknown resource kind: {kind}")
    found = audit_store.query_audit(None, None, name, 500, 0)["items"]
    items = [i for i in found if i["target_type"] == target_type and i["target_id"] == resource_id]
    return {"events": items[: max(1, min(limit, 200))]}

