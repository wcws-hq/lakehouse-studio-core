# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unity Catalog OSS sidecar: lifecycle plus a server-side proxy of its REST API.

`/api/uc/<resource>/...` forwards to the UC server's `api/2.1/unity-catalog/<resource>/...` for catalogs, schemas, tables,
volumes, functions, registered models (`models`), permissions, credentials and external locations. The browser never talks to
the UC server directly. Catalog creation gets a managed storage root so managed volumes and models work.
A change to a catalog, schema, table, volume or function is checked as the caller: against the shared metastore's grants when the workspace is attached to one
(`lake/uc_access.py`), else against the table grants of Catalog > Permissions (`governance/write_access.py`, the answer a SQL statement gets). What the person creates they own.
"""
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.auth import data_access, rbac
from app.engines import EngineError, get_engine, uc_engine
from app.pagination_routes import bounded
from app.governance import drop_cleanup, write_access
from app.governance.rewrite import DataPolicyDenied
from app.lake import uc_access, uc_client, uc_server
from app.lake.uc_client import UCError
from app.routers.settings import require
from app.stores import catalog as catalog_store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/uc", tags=["unity-catalog"])
read = require("catalog.read")
write = require("catalog.write")
manage = require("engines.manage")
admin = require("admin.manage")

RESOURCES = {"catalogs", "schemas", "tables", "volumes", "functions", "models", "permissions", "metastore_summary", "credentials", "external-locations"}
ADMIN_ONLY = {"permissions", "credentials", "external-locations"}
CONTAINERS = ("catalogs", "schemas", "tables", "volumes", "functions")  # the resources whose objects have owners and privileges
COLUMN_TYPE = re.compile(r"^[A-Za-z0-9_ ,()\[\]<>:]+$")


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _audit(p: dict[str, Any], action: str, target: str, details: dict[str, Any] | None = None, outcome: str = "success") -> None:
    record_audit(p["username"], action, "unity-catalog", target, target, details, outcome, actor_id=p["id"])


@router.get("/status")
def status(p: dict[str, Any] = Depends(read)):
    return uc_server.status()


@router.post("/install", status_code=202)
def install(p: dict[str, Any] = Depends(manage)):
    """Download and resolve the server in the background; poll /status for progress."""
    if uc_server.installed():
        return uc_server.status()
    uc_server.install_in_background()
    _audit(p, "uc.install", f"unitycatalog-server {uc_server.VERSION}")
    return uc_server.status()


@router.post("/start")
def start(p: dict[str, Any] = Depends(manage)):
    try:
        uc_server.start()
    except EngineError as e:
        _audit(p, "uc.start", "unity-catalog", {"error": str(e)}, outcome="failed")
        raise HTTPException(status_code=400, detail=str(e))
    _audit(p, "uc.start", "unity-catalog")
    return uc_server.status()


@router.post("/stop")
def stop(p: dict[str, Any] = Depends(manage)):
    meta = uc_server.attached()
    if meta:
        raise HTTPException(status_code=409, detail=f"This workspace uses the shared metastore {meta['name']}. Stop it in the account console (Metastores).")
    uc_server.stop()
    _audit(p, "uc.stop", "unity-catalog")
    return uc_server.status()


class NewColumn(BaseModel):
    name: str
    type: str


class NewTable(BaseModel):
    catalog: str
    schema_name: str
    name: str
    columns: list[NewColumn] | None = None
    query: str | None = None
    comment: str | None = None


@router.post("/create-table", status_code=201)
def create_table(body: NewTable, p: dict[str, Any] = Depends(write)):
    """Create an external Delta table under the server's tables directory (the shared metastore's when attached), from a column list or a query over UC tables.
    The statement runs as the caller on the governed engine: CREATE TABLE on the schema, SELECT (and row filters and masks) on what the query reads."""
    engine = get_engine("uc")
    target = ".".join(_ident(n) for n in (body.catalog, body.schema_name, body.name))
    try:
        if body.query and body.query.strip():
            sql = f'create table {target} as {body.query.strip().rstrip(";")}'
        elif body.columns:
            if not all(COLUMN_TYPE.match(c.type) for c in body.columns):
                raise EngineError("column types can contain letters, digits, spaces, commas and brackets only, for example VARCHAR(20) or DECIMAL(10,2)")
            sql = f'create table {target} ({", ".join(f"{_ident(c.name)} {c.type}" for c in body.columns)})'
        else:
            raise EngineError("give a column list or a query")
        engine.execute(sql)
    except UCError as e:
        raise HTTPException(status_code=e.status if 400 <= e.status < 600 else 502, detail=str(e))
    except uc_access.Denied as e:
        raise HTTPException(status_code=403, detail=str(e))
    except DataPolicyDenied as e:
        raise HTTPException(status_code=403, detail=str(e))
    except EngineError as e:
        raise HTTPException(status_code=409 if "already exists" in str(e) else 400, detail=str(e))
    fqn = f"{body.catalog}.{body.schema_name}.{body.name}"
    _audit(p, "uc.create_table", fqn)
    return {"fqn": fqn}


def _authorize_local(method: str, resource: str, path: str, body: Any, p: dict[str, Any]) -> None:
    """The check `uc_access.authorize_rest` makes for a shared metastore, for a workspace that keeps its own catalogs: the grants of Catalog > Permissions, as a SQL statement
    is checked. With a shared metastore attached `write_access` (engine "uc") stands down, so exactly one of the two decides. Storage outside the server's own directories
    is for administrators in both cases."""
    if method == "GET" or resource not in CONTAINERS:
        return
    name = path.strip("/")
    if isinstance(body, dict) and method == "POST" and resource in ("tables", "volumes", "schemas", "catalogs"):
        outside = [v for v in (body.get("storage_location"), body.get("storage_root")) if isinstance(v, str) and v and not uc_server.is_managed_location(v)]
        if outside and not rbac.has_permission(p["id"], "admin.manage"):
            raise HTTPException(status_code=403, detail="Pointing a table, volume, schema or catalog at storage outside the server's own directories needs a workspace administrator: "
                                                      "it would read or write that storage with this server's access.")
    if method == "POST" and not name:
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail="the request body must be a JSON object")
        info = body["function_info"] if isinstance(body.get("function_info"), dict) else body
        catalog, schema, leaf = str(info.get("catalog_name") or ""), str(info.get("schema_name") or ""), str(info.get("name") or "")
        if resource == "catalogs":
            write_access.require("catalog", leaf, "CAN_EDIT", privilege="CREATE CATALOG", engine="uc")
        elif resource == "schemas":
            write_access.create_schema(catalog, leaf, engine="uc")
        elif resource == "tables":
            write_access.create_table(catalog, schema, leaf, engine="uc")
        else:
            write_access.require("schema", f"{catalog}.{schema}", "CAN_EDIT", privilege="CREATE VOLUME" if resource == "volumes" else "CREATE FUNCTION", engine="uc")
    elif name:
        write_access.require(data_access.kind_of(name), name, "CAN_MANAGE", engine="uc")
    else:
        raise HTTPException(status_code=405, detail=f"name the {resource.rstrip('s')} to change, for example {resource}/<name>")


def _record_local_owner(created: str, p: dict[str, Any]) -> None:
    """Without a shared metastore the person who created an object owns it in this workspace's catalog, so table access counts them as its owner (`uc_access.record_owner`
    does the same in a metastore). A new catalog also gets its `default` schema, which its creator owns."""
    if uc_access.metastore() is not None or p.get("anonymous"):
        return
    catalog_store.set_owner_if_new(created.lower(), p["username"])
    if "." not in created:
        catalog_store.set_owner_if_new(f"{created}.default".lower(), p["username"])


_LIST_KEYS = {"catalogs": "catalogs", "schemas": "schemas", "tables": "tables", "volumes": "volumes", "functions": "functions"}


def _visible(p: dict[str, Any], fqn: str) -> bool:
    """May this person see that the catalog, schema or table `fqn` exists: the answer the catalog explorer gives, from the shared metastore's grants when one is attached."""
    meta = uc_server.attached()
    src = data_access.MetastoreSource(meta["id"], fqn) if meta else None
    return rbac.decide_object(p["id"], data_access.kind_of(fqn), fqn, "CAN_VIEW", source=src).allowed


def _fqn_of(item: dict[str, Any], resource: str) -> str:
    parts = [item.get("catalog_name"), item.get("schema_name")] if resource != "catalogs" else []
    if resource == "schemas":
        parts = [item.get("catalog_name")]
    return ".".join(str(x) for x in [*parts, item.get("name")] if x)


def _filter_read(resource: str, path: str, out: Any, p: dict[str, Any]) -> Any:
    """What a person may read through the raw REST proxy: the same objects the explorer shows them. Volumes and functions follow their schema, as in the explorer tree.
    A single object they may not see answers 404, like one that does not exist."""
    if resource not in _LIST_KEYS or p.get("anonymous"):
        return out
    name = path.strip("/")
    if name:
        parts = name.split(".")
        owner = ".".join(parts[:2]) if resource in ("volumes", "functions") else name
        if not _visible(p, owner):
            raise HTTPException(status_code=404, detail=f"{resource.rstrip('s')} {name} does not exist")
        return out
    key = _LIST_KEYS[resource]
    if isinstance(out, dict) and isinstance(out.get(key), list):
        seen: dict[str, bool] = {}

        def ok(item: dict[str, Any]) -> bool:
            fqn = _fqn_of(item, resource)
            target = ".".join(fqn.split(".")[:2]) if resource in ("volumes", "functions") else fqn
            if target not in seen:
                seen[target] = _visible(p, target)
            return seen[target]
        return {**out, key: [i for i in out[key] if isinstance(i, dict) and ok(i)]}
    return out


def _forward(method: str, resource: str, path: str, params: dict[str, str], body: Any, p: dict[str, Any]) -> Any:
    if resource not in RESOURCES:
        raise HTTPException(status_code=404, detail=f"unknown Unity Catalog resource: {resource}")
    if ".." in path.split("/"):
        raise HTTPException(status_code=400, detail="invalid path")
    try:
        created = uc_access.authorize_rest(method, resource, path, body)
    except EngineError as e:
        raise HTTPException(status_code=403, detail=str(e))
    _authorize_local(method, resource, path, body, p)
    if method == "POST" and resource == "catalogs" and isinstance(body, dict) and not body.get("storage_root") and body.get("name"):
        body = {**body, "storage_root": uc_server.file_url(uc_server.target().managed_dir / "catalogs" / body["name"])}
    try:
        out = uc_client.request(method, f"{resource}/{path}" if path else resource, params=params, body=body)
        if method == "GET":
            return _filter_read(resource, path, out, p)
        if created:
            uc_access.record_owner(created)
            _record_local_owner(created, p)
        elif method == "DELETE" and resource in CONTAINERS and path.strip("/"):
            uc_access.forget(path.strip("/"))
            if uc_access.metastore() is None:
                drop_cleanup.cleanup(path.strip("/"), resource[:-1], p["username"], p["id"])  # a later object of the same name must not inherit this one's owner, grants, tags or comments
        if method == "POST" and resource == "catalogs" and isinstance(out, dict):
            # Like Databricks, a new catalog gets a `default` schema; the explorer lists catalogs through their schemas.
            uc_engine.UcEngine().create_schema(out["name"], "default", if_not_exists=True)
        return out
    except UCError as e:
        raise HTTPException(status_code=e.status if 400 <= e.status < 600 else 502, detail=str(e))


async def _proxy(request: Request, resource: str, path: str, p: dict[str, Any]) -> Any:
    method = request.method
    body = None
    if method in ("POST", "PATCH", "PUT"):
        raw = await request.body()
        if raw:
            try:
                body = await request.json()
            except ValueError:
                raise HTTPException(status_code=400, detail="the request body must be JSON")
    out = await run_in_threadpool(_forward, method, resource, path, dict(request.query_params), body, p)
    if method != "GET":
        _audit(p, f"uc.{method.lower()}", f"{resource}/{path}".rstrip("/"))
    return out


@router.get("/{resource}", **bounded("keeps Unity Catalog's own paging: max_results and page_token go to the UC server unchanged and its next_page_token comes back in the body"))
@router.get("/{resource}/{path:path}", **bounded("keeps Unity Catalog's own paging: max_results and page_token go to the UC server unchanged and its next_page_token comes back in the body"))
async def proxy_read(request: Request, resource: str, path: str = "", p: dict[str, Any] = Depends(read)):
    if resource in ADMIN_ONLY:
        p = await run_in_threadpool(admin, p)  # storage credentials, external locations and grants are not for every reader
    return await _proxy(request, resource, path, p)


async def proxy_write(request: Request, resource: str, path: str = "", p: dict[str, Any] = Depends(write)):
    if resource in ADMIN_ONLY:
        p = await run_in_threadpool(admin, p)  # granting privileges and managing storage credentials and external locations are admin actions
    return await _proxy(request, resource, path, p)


for _path in ("/{resource}/{path:path}", "/{resource}"):
    for _method in ("POST", "PATCH", "PUT", "DELETE"):
        router.add_api_route(_path, proxy_write, methods=[_method])
