# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Feature store: Feast repository driven from warehouse tables (see app/ml/feast_repo.py)."""
import re
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Iterable, Literal

import httpx
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import workers
from app.ai.context import require_unrestricted
from app.auth import rbac
from app.governance import write_access
from app.governance.rewrite import DataPolicyDenied
from app.ml import feast_repo as fr
from app.ml import jobs, warehouse
from app.ml.errors import translate
from app.ml.procs import ProcessError, tail
from app.pagination_routes import paged
from app.routers.ml_permissions import has_level, require_level, runner
from app.routers.settings import audit, current_principal, require
from app.stores import ml as store

FLAG_SERVER = "feast_server"
KIND = "feature-view"


def _need(p: dict[str, Any], name: str, level: str = "CAN_READ") -> dict[str, Any]:
    """The feature view's spec, after checking the caller's level. CAN_READ is the way in: a person who cannot read the view gets the answer a missing one gets (404)."""
    spec = store.get_view(name)
    if spec is None or not has_level(p, KIND, name, "CAN_READ"):
        raise HTTPException(status_code=404, detail="Feature view not found")
    if level != "CAN_READ":
        require_level(p, KIND, name, level)
    return spec


def _readable(p: dict[str, Any], views: Any) -> set[str]:
    return rbac.visible(p["id"], KIND, list(dict.fromkeys(views)), "CAN_READ")


def _services_for(p: dict[str, Any], services: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The services whose every view the caller may read. Feature services have no access list of their own: they are only a named list of views, so they follow the views."""
    ok = _readable(p, (r["view"] for s in services for r in s["features"]))
    return [s for s in services if all(r["view"] in ok for r in s["features"])]


def _holds_all(p: dict[str, Any]) -> bool:
    """True when `p` holds CAN_MANAGE on every feature view (an administrator does). With no feature view yet there is nothing to hold CAN_MANAGE on, so only an administrator."""
    names = [v["name"] for v in store.list_views()]
    return bool(names or _is_admin(p)) and len(rbac.visible(p["id"], KIND, names, "CAN_MANAGE")) == len(names)


def _manage_all(p: dict[str, Any], what: str) -> None:
    """Applying the repository and running the one feature server touch every feature view, so they need CAN_MANAGE on all of them (an administrator holds it).
    With no feature view yet there is nothing to hold CAN_MANAGE on, so the repository and the server are administrators' (admin.manage) until a view exists."""
    if not _holds_all(p):
        raise HTTPException(status_code=403, detail=f"{what} affects every feature view, so it needs CAN_MANAGE on all of them")


def _is_admin(p: dict[str, Any]) -> bool:
    return rbac.has_permission(p["id"], "admin.manage")


def _require_sources(views: Iterable[str]) -> None:
    """A feature view serves what was exported from its source table to everyone who may read the view, so whoever exports, refreshes or reads it must be allowed to SELECT the
    table with no row filter or column mask applying to them (administrators and a workspace with no table rules always are): 403 otherwise."""
    for name in dict.fromkeys(views):
        spec = store.get_view(name)
        if spec is not None:
            require_unrestricted(spec["engine"], spec["schema_name"], spec["table_name"], "A feature view")


@asynccontextmanager
async def _lifespan(_: Any) -> AsyncIterator[None]:
    if workers.is_primary() and store.get_flag(FLAG_SERVER) == "running":
        threading.Thread(target=_restore_server, name="feast-restore", daemon=True).start()
    yield


def _restore_server() -> None:
    try:
        fr.server().start(wait=90)
    except ProcessError:
        pass  # the Server tab shows it as stopped and its log has the reason


router = APIRouter(prefix="/api/features", tags=["features"], lifespan=_lifespan)

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,62}$")
VALUE_TYPES = {"INT64": "int", "STRING": "string"}

# Every change to an entity, view or service runs `feast apply` (a process that imports the repository's definitions), materialization writes the online store and the feature server is a
# process of its own: they need `code.execute` (the coarse gate `rbac.EXECUTE_ROUTES` asks first, and the token scope `ml.run`) and, as every change to the catalog, `catalog.write`, on top
# of the object level. Lookups (`online`, `historical`), stopping the server and reading stay with the object levels.
_changes = [Depends(runner("change the feature store")), Depends(require("catalog.write"))]
_starts = [Depends(runner("start the feature server"))]


def _check_name(kind: str, name: str) -> str:
    name = name.strip()
    if not NAME_RE.match(name):
        raise HTTPException(status_code=400, detail=f"{kind} name must start with a letter and use only letters, digits and underscores (max 63)")
    return name


def _sync() -> str:
    """Re-render definitions.py from the stored specs and run `feast apply`."""
    try:
        return fr.apply(store.list_entities(), store.list_views(), store.list_services())
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def _registry_views() -> dict[str, Any]:
    try:
        return {v.name: v for v in fr.store().list_feature_views()}
    except Exception:  # noqa: BLE001 - no registry yet means nothing has been applied
        return {}


def _intervals(fv: Any) -> list[dict[str, Any]]:
    return [{"start": int(a.timestamp() * 1000), "end": int(b.timestamp() * 1000)} for a, b in (fv.materialization_intervals or [])]


def _view(spec: dict[str, Any], fv: Any | None) -> dict[str, Any]:
    iv = _intervals(fv) if fv is not None else []
    return {**spec, "features": [{"name": f.name, "dtype": str(f.dtype).split(".")[-1]} for f in (fv.features if fv is not None else [])],
            "intervals": iv, "last_materialized_at": max((i["end"] for i in iv), default=None),
            "applied": fv is not None}


# ----- status and sources -----

@router.get("/status")
@translate
def status():
    import feast  # noqa: PLC0415
    fr.ensure_repo()
    return {"feast_version": feast.__version__, "repo": str(fr.REPO), "server": fr.server_status(), "counts": {
        "entities": len(store.list_entities()), "views": len(store.list_views()), "services": len(store.list_services())}}


@router.get("/sources", **paged("schemas", ident=("schema",)))
@translate
def sources(engine: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    """Schemas, tables and typed columns of an engine the caller may see, for pickers (also used by the sample-model dialog). Paged by schema."""
    from app.routers.catalog import _sees  # noqa: PLC0415 - the catalog router's own visibility check, imported late like the one in `warehouse.catalog`
    out = warehouse.catalog(engine, lambda fqn: _sees(p, fqn))
    out["schemas"].sort(key=lambda s: s["schema"])
    return out


# ----- entities -----

class EntityCreate(BaseModel):
    name: str
    join_key: str = Field(min_length=1, max_length=128)
    value_type: Literal["INT64", "STRING"] = "INT64"
    description: str | None = Field(None, max_length=500)


@router.get("/entities", **paged("items", ident=("name",)))
def list_entities(p: dict[str, Any] = Depends(current_principal)):
    """Entities are the shared vocabulary of the feature store (a name and a join key), listed to everyone; the views that use them are named only to people who may read them."""
    views = store.list_views()
    ok = _readable(p, (v["name"] for v in views))
    return {"items": [{**e, "views": [v["name"] for v in views if v["entity"] == e["name"] and v["name"] in ok]} for e in store.list_entities()]}


@router.post("/entities", status_code=201, dependencies=_changes)
@translate
def create_entity(body: EntityCreate, p: dict[str, Any] = Depends(current_principal)):
    name = _check_name("Entity", body.name)
    if store.get_entity(name):
        raise HTTPException(status_code=409, detail=f"Entity {name} already exists")
    if not NAME_RE.match(body.join_key):
        raise HTTPException(status_code=400, detail="Join key must start with a letter and use only letters, digits and underscores")
    try:
        store.put_entity(name, body.join_key, body.value_type, (body.description or "").strip() or None, p["username"])
    except sqlite3.IntegrityError as e:
        raise HTTPException(status_code=409, detail=f"Entity {name} already exists") from e
    try:
        _sync()
    except HTTPException:
        store.delete_entity(name)
        raise
    audit(p, "feature.entity.create", "entity", name, name)
    return store.get_entity(name)


@router.delete("/entities/{name}", status_code=204, dependencies=_changes)
@translate
def delete_entity(name: str, p: dict[str, Any] = Depends(current_principal)):
    entity = store.get_entity(name)
    if not entity:
        raise HTTPException(status_code=404, detail="Entity not found")
    if entity["created_by"] != p["username"] and not _is_admin(p):
        raise HTTPException(status_code=403, detail="Only the person who defined an entity or a workspace administrator can delete it")
    users = [v["name"] for v in store.list_views() if v["entity"] == name]
    if users:
        raise HTTPException(status_code=409, detail="Feature views still use this entity")
    store.delete_entity(name)
    _sync()
    audit(p, "feature.entity.delete", "entity", name, name)


# ----- feature views -----

class ViewCreate(BaseModel):
    name: str
    entity: str
    engine: str | None = None
    schema_name: str
    table: str
    key_column: str
    feature_columns: list[str] = Field(min_length=1)
    timestamp_column: str | None = None
    ttl_days: float | None = Field(None, ge=0)
    online: bool = True
    description: str | None = Field(None, max_length=500)
    tags: dict[str, str] = Field({}, max_length=20)


@router.get("/views", **paged("items", ident=("name",)))
@translate
def list_views(p: dict[str, Any] = Depends(current_principal)):
    reg = _registry_views()
    views = store.list_views()
    ok = _readable(p, (s["name"] for s in views))
    return {"items": [_view(s, reg.get(s["name"])) for s in views if s["name"] in ok]}


@router.post("/views", status_code=201, dependencies=_changes)
@translate
def create_view(body: ViewCreate, p: dict[str, Any] = Depends(current_principal)):
    name = _check_name("Feature view", body.name)
    if store.get_view(name):
        raise HTTPException(status_code=409, detail=f"Feature view {name} already exists")
    entity = store.get_entity(body.entity)
    if entity is None:
        raise HTTPException(status_code=400, detail=f"Entity {body.entity} does not exist. Create it first")
    eng = warehouse.get_engine(body.engine)
    cols = {c["name"]: warehouse.kind_of(c["type"]) for c in eng.columns(body.schema_name, body.table)}
    if not cols:
        if write_access.is_limited(engine=eng.name):  # the engine lists nothing of a table the person may not browse: refuse as table access does, not as missing
            raise DataPolicyDenied(f"Blocked by table access: {body.schema_name}.{body.table} does not exist or you need SELECT on it")
        raise HTTPException(status_code=400, detail=f"Table {body.schema_name}.{body.table} not found")
    require_unrestricted(eng.name, body.schema_name, body.table, "A feature view")  # its export is shared with everyone who reads the view
    for c in [body.key_column, *body.feature_columns, *([body.timestamp_column] if body.timestamp_column else [])]:
        if c not in cols:
            raise HTTPException(status_code=400, detail=f"Column {c} is not in {body.schema_name}.{body.table}")
    if VALUE_TYPES[entity["value_type"]] == "int" and cols[body.key_column] != "int":
        raise HTTPException(status_code=400, detail=f"Entity {entity['name']} has integer keys but {body.key_column} is {cols[body.key_column]}")
    bad = [c for c in body.feature_columns if c in (body.key_column, body.timestamp_column) or c == entity["join_key"]]
    if bad:
        raise HTTPException(status_code=400, detail=f"Feature columns cannot include the key or timestamp column: {', '.join(bad)}")
    if body.timestamp_column and cols[body.timestamp_column] not in ("timestamp", "date"):
        raise HTTPException(status_code=400, detail=f"Timestamp column {body.timestamp_column} must be a date or timestamp, not {cols[body.timestamp_column]}")
    spec = {"name": name, "entity": body.entity, "key_column": body.key_column, "engine": eng.name, "schema_name": body.schema_name,
            "table_name": body.table, "timestamp_column": body.timestamp_column, "feature_columns": list(dict.fromkeys(body.feature_columns)),
            "ttl_days": body.ttl_days or None, "online": body.online, "description": (body.description or "").strip() or None, "tags": body.tags}
    with fr.lock():
        rows = fr.export_source(spec, entity)
        try:
            store.put_view(spec)
        except sqlite3.IntegrityError as e:  # a double submit won the race
            raise HTTPException(status_code=409, detail=f"Feature view {name} already exists") from e
        try:
            _sync()
        except HTTPException:
            store.delete_view(name)
            fr.export_path(name).unlink(missing_ok=True)
            raise
        store.mark_view_exported(name, rows)
        store.set_owner(KIND, name, p["username"])
    audit(p, "feature.view.create", "feature_view", name, name, {"table": f"{body.schema_name}.{body.table}"})
    return _view(store.get_view(name) or spec, _registry_views().get(name))


@router.get("/views/{name}")
@translate
def get_view(name: str, p: dict[str, Any] = Depends(current_principal)):
    spec = _need(p, name)
    fv = _registry_views().get(name)
    sample: dict[str, Any] = {"columns": [], "rows": []}
    path = fr.export_path(name)
    if path.exists():
        sample = fr.frame_json(pd.read_parquet(path).head(10))
    entity = store.get_entity(spec["entity"])
    return {**_view(spec, fv), "entity_detail": entity, "sample": sample,
            "services": [s["name"] for s in _services_for(p, store.list_services()) if any(r["view"] == name for r in s["features"])]}


@router.delete("/views/{name}", status_code=204, dependencies=_changes)
@translate
def delete_view(name: str, p: dict[str, Any] = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")
    users = [s["name"] for s in store.list_services() if any(r["view"] == name for r in s["features"])]
    if users:
        raise HTTPException(status_code=409, detail="Feature services still use this view")
    store.delete_view(name)
    store.delete_acl(KIND, name)
    _sync()
    fr.export_path(name).unlink(missing_ok=True)
    audit(p, "feature.view.delete", "feature_view", name, name)


# ----- feature services -----

class ServiceFeatureRef(BaseModel):
    view: str
    features: list[str] = []


class ServiceCreate(BaseModel):
    name: str
    features: list[ServiceFeatureRef] = Field(min_length=1)
    description: str | None = Field(None, max_length=500)


@router.get("/services", **paged("items", ident=("name",)))
def list_services(p: dict[str, Any] = Depends(current_principal)):
    return {"items": _services_for(p, store.list_services())}


@router.post("/services", status_code=201, dependencies=_changes)
@translate
def create_service(body: ServiceCreate, p: dict[str, Any] = Depends(current_principal)):
    name = _check_name("Feature service", body.name)
    if store.get_service(name):
        raise HTTPException(status_code=409, detail=f"Feature service {name} already exists")
    ok = _readable(p, (r.view for r in body.features))
    for ref in body.features:
        v = store.get_view(ref.view) if ref.view in ok else None
        if v is None:
            raise HTTPException(status_code=400, detail=f"Feature view {ref.view} does not exist")
        unknown = [f for f in ref.features if f not in v["feature_columns"]]
        if unknown:
            raise HTTPException(status_code=400, detail=f"{ref.view} has no feature(s): {', '.join(unknown)}")
    try:
        store.put_service(name, [r.model_dump() for r in body.features], (body.description or "").strip() or None, p["username"])
    except sqlite3.IntegrityError as e:
        raise HTTPException(status_code=409, detail=f"Feature service {name} already exists") from e
    try:
        _sync()
    except HTTPException:
        store.delete_service(name)
        raise
    audit(p, "feature.service.create", "feature_service", name, name)
    return store.get_service(name)


@router.delete("/services/{name}", status_code=204, dependencies=_changes)
@translate
def delete_service(name: str, p: dict[str, Any] = Depends(current_principal)):
    svc = store.get_service(name)
    if svc is None or svc not in _services_for(p, [svc]):
        raise HTTPException(status_code=404, detail="Feature service not found")
    views = [r["view"] for r in svc["features"]]
    if svc["created_by"] != p["username"] and not _is_admin(p) and len(rbac.visible(p["id"], KIND, views, "CAN_MANAGE")) != len(set(views)):
        raise HTTPException(status_code=403, detail="Only the person who made a feature service, someone who manages every view in it, or a workspace administrator can delete it")
    store.delete_service(name)
    _sync()
    audit(p, "feature.service.delete", "feature_service", name, name)


@router.post("/apply", dependencies=_changes)
@translate
def apply_repo(p: dict[str, Any] = Depends(current_principal)):
    """Re-render the repository from the stored specs and run `feast apply` again."""
    _manage_all(p, "Applying the repository")
    return {"output": _sync()}


# ----- materialization -----

class MaterializeRequest(BaseModel):
    views: list[str] = []
    refresh_sources: bool = True


@router.post("/materialize", status_code=202, dependencies=_changes)
@translate
def materialize(body: MaterializeRequest, p: dict[str, Any] = Depends(current_principal)):
    if body.views:
        ok = _readable(p, body.views)
        specs = [store.get_view(n) if n in ok else None for n in body.views]
        if any(s is None for s in specs):
            raise HTTPException(status_code=400, detail="Unknown or no feature views to materialize")
        names = [s["name"] for s in specs if s]
    else:  # every view the caller may change
        all_names = [v["name"] for v in store.list_views()]
        editable = rbac.visible(p["id"], KIND, all_names, "CAN_EDIT")
        names = [n for n in all_names if n in editable]
        if not names:
            raise HTTPException(status_code=400, detail="Unknown or no feature views to materialize")
    for n in names:
        require_level(p, KIND, n, "CAN_EDIT")
    if body.refresh_sources:  # the refresh reads each source table as the caller: refused now, not as a failed job
        _require_sources(names)
    job = jobs.start("materialize", f"Materialize {', '.join(names)}", p["username"], lambda j: _materialize(j, names, body.refresh_sources))
    audit(p, "feature.materialize", "feature_view", ",".join(names), ",".join(names))
    return job.as_dict()


def _materialize(job: jobs.Job, names: list[str], refresh: bool) -> dict[str, Any]:
    with fr.lock():
        fs = fr.store()
        done = []
        for name in names:
            spec = store.get_view(name)
            entity = store.get_entity(spec["entity"]) if spec else None
            if spec is None or entity is None:
                raise RuntimeError(f"Feature view {name} no longer exists")
            if refresh:
                job.log(f"{name}: exporting {spec['schema_name']}.{spec['table_name']} from the {spec['engine']} engine")
                rows = fr.export_source(spec, entity)
                store.mark_view_exported(name, rows)
                job.log(f"{name}: exported {rows} rows")
            fv = fs.get_feature_view(name)
            end = datetime.now(timezone.utc)
            if fv.materialization_intervals:
                job.log(f"{name}: incremental materialization up to {end.isoformat(timespec='seconds')}")
                fs.materialize_incremental(end_date=end, feature_views=[name])
            else:
                ts = spec["timestamp_column"] or fr.SYNTH_TS
                first = pd.read_parquet(fr.export_path(name), columns=[ts])[ts].min()
                start = (first.to_pydatetime() if pd.notna(first) else end) - pd.Timedelta(seconds=1)
                job.log(f"{name}: first materialization from {start.isoformat(timespec='seconds')} to {end.isoformat(timespec='seconds')}")
                fs.materialize(start_date=start, end_date=end, feature_views=[name])
            done.append(name)
            job.log(f"{name}: done")
    return {"views": done}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, p: dict[str, Any] = Depends(current_principal)):
    return jobs.get_for(job_id, p)


# ----- lookups -----

class OnlineRequest(BaseModel):
    features: list[str] = []
    service: str | None = None
    entities: list[dict[str, Any]] = Field(min_length=1, max_length=100)
    via: Literal["sdk", "server"] = "sdk"


def _expand_refs(refs: list[str], ok: set[str]) -> list[str]:
    """`view` expands to every feature of the view; `view:feature` is kept. A view that is not in `ok` (the ones the caller may read) is answered as an unknown one."""
    out: list[str] = []
    for r in refs:
        view, _, feature = r.partition(":")
        v = store.get_view(view) if view in ok else None
        if v is None:
            raise HTTPException(status_code=400, detail=f"Unknown feature view {view}")
        if feature and feature not in v["feature_columns"]:
            raise HTTPException(status_code=400, detail=f"{view} has no feature {feature}")
        out += [r] if feature else [f"{view}:{c}" for c in v["feature_columns"]]
    return out


def _service_of(p: dict[str, Any], name: str) -> dict[str, Any]:
    """The feature service, or the 400 an unknown one gets when the caller may not read every view in it."""
    svc = store.get_service(name)
    if svc is None or svc not in _services_for(p, [svc]):
        raise HTTPException(status_code=400, detail=f"Unknown feature service {name}")
    return svc


def _service_refs(svc: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for r in svc["features"]:
        cols = r["features"] or (store.get_view(r["view"]) or {"feature_columns": []})["feature_columns"]
        out += [f"{r['view']}:{c}" for c in cols]
    return out


def _cast_entities(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key = {e["join_key"]: e for e in store.list_entities()}
    out = []
    for row in rows:
        cast: dict[str, Any] = {}
        for k, val in row.items():
            ent = by_key.get(k)
            if ent is None:
                raise HTTPException(status_code=400, detail=f"{k} is not the join key of any entity")
            try:
                cast[k] = int(val) if ent["value_type"] == "INT64" else str(val)
            except (TypeError, ValueError) as e:
                raise HTTPException(status_code=400, detail=f"{k} must be {ent['value_type'].lower()}, got {val!r}") from e
        out.append(cast)
    return out


@router.post("/online")
@translate
def online(body: OnlineRequest, p: dict[str, Any] = Depends(current_principal)):
    if not body.features and not body.service:
        raise HTTPException(status_code=400, detail="Choose features or a feature service")
    rows = _cast_entities(body.entities)
    t0 = time.perf_counter()
    if body.service:
        svc = _service_of(p, body.service)
        refs = _service_refs(svc)
    else:
        refs = _expand_refs(body.features, _readable(p, (r.partition(":")[0] for r in body.features)))
    _require_sources(r.partition(":")[0] for r in refs)
    if body.via == "server":
        keys = sorted({k for r in rows for k in r})
        payload = {"features": refs, "entities": {k: [r.get(k) for r in rows] for k in keys}}
        try:
            resp = httpx.post(f"{fr.server_status()['url']}/get-online-features", json=payload, headers=fr.server().auth_headers(), timeout=30)
        except httpx.ConnectError as e:
            raise HTTPException(status_code=409, detail="The feature server is not running. Start it from the Server tab") from e
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Feast server did not answer: {e}") from e
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Feast server returned {resp.status_code}: {resp.text[:500]}")
        data = resp.json()
        names = data["metadata"]["feature_names"]
        columns = [{"name": n, "values": r["values"], "status": r["statuses"]} for n, r in zip(names, data["results"])]
        result = {"columns": names, "rows": [[c["values"][i] for c in columns] for i in range(len(rows))],
                  "statuses": [[c["status"][i] for c in columns] for i in range(len(rows))]}
    else:
        with fr.lock():
            try:
                resp = fr.store().get_online_features(features=refs, entity_rows=rows)
            except Exception as e:  # noqa: BLE001 - Feast reports bad references and unservable features with many exception types
                raise HTTPException(status_code=400, detail=f"Feast could not serve this lookup: {e}") from e
        d = resp.to_dict(include_event_timestamps=False)
        order = [k for k in d if ":" not in k and k not in {r.split(":", 1)[1] for r in refs}] + [r.split(":", 1)[1] for r in refs]
        result = {**fr.frame_json(pd.DataFrame(d)[order]), "statuses": None}
    return {**result, "features": refs, "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "via": body.via}


class HistoricalRequest(BaseModel):
    features: list[str] = []
    service: str | None = None
    entities: list[dict[str, Any]] = []
    as_of: datetime | None = None
    sample: int = Field(10, ge=1, le=200)


@router.post("/historical")
@translate
def historical(body: HistoricalRequest, p: dict[str, Any] = Depends(current_principal)):
    """Point-in-time join of features onto entity rows. Without entities, a sample of keys from the first view's export is used."""
    if body.service:
        svc = _service_of(p, body.service)
        refs = _service_refs(svc)
    elif body.features:
        refs = _expand_refs(body.features, _readable(p, (r.partition(":")[0] for r in body.features)))
    else:
        raise HTTPException(status_code=400, detail="Choose features or a feature service")
    _require_sources(r.partition(":")[0] for r in refs)
    first = store.get_view(refs[0].split(":")[0])
    entity = store.get_entity(first["entity"]) if first else None
    if first is None or entity is None:
        raise HTTPException(status_code=400, detail="Unknown feature view")
    as_of = body.as_of or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    if body.entities:
        df = pd.DataFrame(_cast_entities(body.entities))
    else:
        keys = pd.read_parquet(fr.export_path(first["name"]), columns=[entity["join_key"]])[entity["join_key"]].drop_duplicates().head(body.sample)
        df = pd.DataFrame({entity["join_key"]: keys.values})
    df["event_timestamp"] = pd.Timestamp(as_of)
    t0 = time.perf_counter()
    with fr.lock():
        try:
            out = fr.store().get_historical_features(entity_df=df, features=refs).to_df()
        except Exception as e:  # noqa: BLE001 - see the online lookup
            raise HTTPException(status_code=400, detail=f"Feast could not build this dataset: {e}") from e
    keys = [c for c in df.columns if c != "event_timestamp"]
    seen = set(out[keys].itertuples(index=False, name=None))
    lost = df[[row not in seen for row in df[keys].itertuples(index=False, name=None)]]  # Feast drops entity rows that have no feature row at or before the timestamp; they belong in the result with null features
    if len(lost):
        out = pd.concat([out, lost], ignore_index=True)
    return {**fr.frame_json(out), "features": refs, "as_of": as_of.isoformat(), "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}


# ----- feast server -----

def _server_state(p: dict[str, Any]) -> dict[str, Any]:
    """The feature server's status plus whether the caller may start, stop or read the log of it (the page disables those controls instead of sending requests that answer 403)."""
    return {**fr.server_status(), "can_manage": _holds_all(p)}


@router.get("/server")
def server(p: dict[str, Any] = Depends(current_principal)):
    return _server_state(p)


@router.post("/server/start", dependencies=_starts)
@translate
def server_start(p: dict[str, Any] = Depends(current_principal)):
    _manage_all(p, "The feature server")
    fr.ensure_repo()
    if not store.list_views():
        raise HTTPException(status_code=409, detail="Create a feature view first; the server serves what the registry contains")
    fr.server().start(wait=90)
    store.set_flag(FLAG_SERVER, "running")
    return _server_state(p)


@router.post("/server/stop")
def server_stop(p: dict[str, Any] = Depends(current_principal)):
    _manage_all(p, "The feature server")
    store.set_flag(FLAG_SERVER, "stopped")
    fr.server().stop()
    return _server_state(p)


@router.get("/server/logs")
def server_logs(lines: int = Query(200, ge=1, le=2000), p: dict[str, Any] = Depends(current_principal)):
    _manage_all(p, "The feature server log")
    return {"logs": tail(fr.server().log_path, lines)}
