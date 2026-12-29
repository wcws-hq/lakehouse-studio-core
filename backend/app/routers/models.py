# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Model registry, backed by the managed MLflow tracking server.

Names are either Unity Catalog style `catalog.schema.model` or plain legacy names. Ownership, creator and certification are kept in
`lakehouse.*` tags that MLflow stores next to the user's own tags and that the API never returns as user tags.
"""
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from mlflow.exceptions import MlflowException
from pydantic import BaseModel, Field

from app import pagination as pg
from app.auth import rbac
from app.ml import registry, tracking
from app.ml.errors import translate
from app.pagination_routes import paged
from app.routers.ml_permissions import has_level, require_level
from app.routers.settings import audit, current_principal, store_errors
from app.stores import ml as store
from app.stores import settings as settings_store
from app.stores import workspace

router = APIRouter(prefix="/api/models", tags=["models"])

STAGES = ["None", "Staging", "Production", "Archived"]
KIND = "registered-model"
OWNER_TAG = "lakehouse.owner"
CREATOR_TAG = "lakehouse.created_by"
CERT_TAG = "lakehouse.certification"
RESERVED = ("lakehouse.", "mlflow.")
Principal = dict[str, Any]


def _user_tags(tags: Any) -> dict[str, str]:
    return {k: v for k, v in dict(tags or {}).items() if not k.startswith(RESERVED)}


def _display_names() -> dict[str, str]:
    return {u["username"]: u["display_name"] or u["username"] for u in settings_store.list_principals("user")}


def _endpoint_refs(endpoints: list[dict[str, Any]], model: str, aliases: dict[str, str], version: str) -> list[str]:
    """Names of the endpoints that run this version, directly or through an alias."""
    return [e["name"] for e in endpoints if e["model_name"] == model and e["desired_state"] == "running" and (
        (e["ref_type"] == "version" and e["ref"] == str(version)) or (e["ref_type"] == "alias" and str(aliases.get(e["ref"])) == str(version)))]


def _version(v: Any, model_aliases: dict[str, str] | None = None, endpoints: list[dict[str, Any]] | None = None, names: dict[str, str] | None = None) -> dict[str, Any]:
    """`model_aliases` (alias -> version) is needed for search results, whose versions come back without aliases."""
    aliases = sorted(a for a, ver in model_aliases.items() if str(ver) == str(v.version)) if model_aliases is not None else sorted(v.aliases or [])
    tags = dict(v.tags or {})
    creator = tags.get(CREATOR_TAG) or v.user_id or None
    return {
        "name": v.name, "version": v.version, "stage": v.current_stage, "status": v.status, "status_message": v.status_message,
        "description": v.description or "", "source": v.source, "run_id": v.run_id, "model_id": registry.model_id_of(v),
        "aliases": aliases, "tags": _user_tags(tags), "creation_time": v.creation_timestamp,
        "last_updated_time": v.last_updated_timestamp, "user_id": v.user_id, "created_by": creator,
        "created_by_name": (names or {}).get(creator, creator) if creator else None,
        "active_endpoints": _endpoint_refs(endpoints or [], v.name, model_aliases or {}, v.version),
    }


def _model(m: Any, versions: list[Any], names: dict[str, str] | None = None, recorded: str | None = None) -> dict[str, Any]:
    """`recorded` is the creator the ML store holds, which wins over the `lakehouse.owner` tag when it is a person."""
    versions = sorted(versions, key=lambda v: int(v.version), reverse=True)
    raw = dict(m.tags or {})
    catalog, schema, short = registry.split_name(m.name)
    owner = recorded if recorded and recorded not in workspace.PLACEHOLDER_OWNERS else raw.get(OWNER_TAG)
    return {
        "name": m.name, "short_name": short, "catalog": catalog, "schema": schema, "location": f"{catalog}.{schema}" if catalog else None,
        "description": m.description or "", "tags": _user_tags(raw), "aliases": dict(m.aliases or {}),
        "creation_time": m.creation_timestamp, "last_updated_time": m.last_updated_timestamp,
        "version_count": len(versions), "latest_version": versions[0].version if versions else None,
        "stages": {v.current_stage: v.version for v in reversed(versions) if v.current_stage != "None"},
        "owner": owner, "owner_name": (names or {}).get(owner, owner) if owner else None,
        "certification": raw.get(CERT_TAG) or None,
    }


def _esc(s: str) -> str:
    return s.replace("'", "''")


def _versions_of(c: Any, name: str) -> list[Any]:
    return list(c.search_model_versions(f"name = '{_esc(name)}'", max_results=10000))


def _all_pages(search: Any, **kwargs: Any) -> list[Any]:
    """Every page of an MLflow search: the list is cut by the paging layer afterwards, so nothing is lost to MLflow's own page limit."""
    found: list[Any] = []
    token = None
    while True:
        batch = search(page_token=token, **kwargs)
        found += batch
        token = batch.token
        if not token:
            return found


def _check_name(name: str) -> str:
    name = name.strip()
    if not registry.valid_name(name):
        raise HTTPException(status_code=422, detail=registry.NAME_RULES)
    return name


def _check_tag_key(key: str) -> str:
    key = key.strip()
    if not key or key.startswith(RESERVED):
        raise HTTPException(status_code=422, detail="Tag keys must not be empty or start with lakehouse. or mlflow.")
    return key


def _serving_of(name: str) -> list[dict[str, Any]]:
    return [e for e in store.list_endpoints() if e["model_name"] == name]


def _viewable_serving(p: Principal, name: str) -> list[dict[str, Any]]:
    """The endpoints of this model the caller may see: the only ones a model page, lineage or version names."""
    eps = _serving_of(name)
    ok = rbac.visible(p["id"], "serving-endpoint", [e["name"] for e in eps], "CAN_VIEW")
    return [e for e in eps if e["name"] in ok]


def _endpoint_label(p: Principal, e: dict[str, Any]) -> str:
    return f"Serving endpoint {e['name']}" if has_level(p, "serving-endpoint", e["name"], "CAN_VIEW") else "A serving endpoint"


def check_alias_move(p: Principal, name: str, alias: str) -> None:
    """Moving an alias that a serving endpoint follows changes the code that endpoint loads at its next start, which is what pointing the endpoint at another version does: it needs
    `code.execute` too (403 naming the permission). Without it a person with CAN_EDIT on a model could run their own code through an endpoint someone else started."""
    for e in _serving_of(name):
        if e["ref_type"] == "alias" and e["ref"] == alias and not rbac.has_permission(p["id"], "code.execute"):
            raise HTTPException(status_code=403, detail=f"You cannot move this alias: {_endpoint_label(p, e)} follows it, so moving it changes the code that endpoint runs. "
                                                        "The code.execute permission is missing from your role. A workspace administrator can grant it.")


def _need(p: Principal, name: str, level: str = "CAN_READ") -> None:
    """CAN_READ is the way in: a person who cannot read the model gets the answer a missing one gets (404). Anything above reading answers 403 with the reason."""
    if not has_level(p, KIND, name, "CAN_READ"):
        raise HTTPException(status_code=404, detail="Registered model not found")
    if level != "CAN_READ":
        require_level(p, KIND, name, level)


class ModelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    description: str | None = None
    tags: dict[str, str] = {}


class ModelPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = None


class TagBody(BaseModel):
    key: str = Field(min_length=1, max_length=250)
    value: str = Field(max_length=5000)


class VersionCreate(BaseModel):
    run_id: str
    model_id: str | None = None
    description: str | None = None
    tags: dict[str, str] = {}


class VersionPatch(BaseModel):
    description: str


class StageBody(BaseModel):
    stage: Literal["None", "Staging", "Production", "Archived"]
    archive_existing: bool = False


class AliasBody(BaseModel):
    version: str


class OwnerBody(BaseModel):
    principal_id: str


class CertificationBody(BaseModel):
    status: Literal["certified", "deprecated"] | None


@router.get("", **paged("items"))
@translate
def list_models(search: str | None = None, p: Principal = Depends(current_principal)):
    c = tracking.client()
    flt = f"name ILIKE '%{_esc(search).replace('%', '')}%'" if search else None
    models = _all_pages(c.search_registered_models, filter_string=flt, max_results=1000, order_by=["last_updated_timestamp DESC"])
    models.sort(key=lambda m: (-(m.last_updated_timestamp or 0), m.name))  # MLflow's order, with the name settling ties so a page never repeats or skips a model
    by_name: dict[str, list[Any]] = {}
    for v in _all_pages(c.search_model_versions, max_results=10000):
        by_name.setdefault(v.name, []).append(v)
    served = {e["model_name"] for e in store.list_endpoints()}
    names = _display_names()
    readable = rbac.visible(p["id"], KIND, [m.name for m in models], "CAN_READ")
    owners = store.all_owners()
    needle = (search or "").lower()
    return {"items": [{**_model(m, by_name.get(m.name, []), names, owners.get((KIND, m.name))), "served": m.name in served} for m in models if m.name in readable and needle in m.name.lower()],
            "stages": STAGES, "me": {"username": p["username"], "name": p["display_name"] or p["username"]}}


@router.post("", status_code=201)
@translate
def create_model(body: ModelCreate, p: Principal = Depends(current_principal)):
    c = tracking.client()
    name = _check_name(body.name)
    for k in body.tags:
        _check_tag_key(k)
    tags = {**body.tags, OWNER_TAG: p["username"]}
    m = c.create_registered_model(name, description=body.description or None, tags=tags)
    store.set_owner(KIND, m.name, p["username"])
    audit(p, "model.create", "model", m.name, m.name)
    return _model(m, [], _display_names(), p["username"])


@router.get("/{name}", **paged("versions", ident=("version",)))
@translate
def get_model(name: str, p: Principal = Depends(current_principal)):
    _need(p, name)
    c = tracking.client()
    m = c.get_registered_model(name)
    versions = _versions_of(c, name)
    eps = _viewable_serving(p, name)
    aliases = dict(m.aliases or {})
    names = _display_names()
    return {**_model(m, versions, names, store.owner_of(KIND, name)),
            "versions": [_version(v, aliases, eps, names) for v in sorted(versions, key=lambda v: int(v.version), reverse=True)],
            "endpoints": [e["name"] for e in eps], "stages": STAGES,
            "can_manage": has_level(p, KIND, name, "CAN_MANAGE")}


@router.patch("/{name}")
@translate
def update_model(name: str, body: ModelPatch, p: Principal = Depends(current_principal)):
    _need(p, name)
    c = tracking.client()
    final = name
    if body.name and body.name.strip() != name:
        _need(p, name, "CAN_MANAGE")
        new = _check_name(body.name)
        if _serving_of(name):
            raise HTTPException(status_code=409, detail="Delete or re-point the serving endpoints that use this model before renaming it")
        c.rename_registered_model(name, new)
        final = new
        store.rename_acl(KIND, name, final)
        audit(p, "model.rename", "model", final, final, {"from": name})
    if body.description is not None:
        _need(p, final, "CAN_EDIT")
        c.update_registered_model(final, description=body.description)
    m = c.get_registered_model(final)
    return _model(m, _versions_of(c, final), _display_names(), store.owner_of(KIND, final))


@router.delete("/{name}", status_code=204)
@translate
def delete_model(name: str, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")
    if _serving_of(name):
        raise HTTPException(status_code=409, detail="Serving endpoints still use this model; delete them first")
    tracking.client().delete_registered_model(name)
    store.delete_acl(KIND, name)
    audit(p, "model.delete", "model", name, name)


@router.put("/{name}/owner")
@translate
def set_owner(name: str, body: OwnerBody, p: Principal = Depends(current_principal)):
    """Hand the model to another person. Needs CAN_MANAGE (its creator, a manager or an administrator); the creator record the access decisions read moves with the tag, so the
    new owner holds CAN_MANAGE and the old creator keeps only what an access list gives them."""
    _need(p, name, "CAN_MANAGE")
    with store_errors():
        target = settings_store.get_principal(body.principal_id, "user")
    c = tracking.client()
    c.set_registered_model_tag(name, OWNER_TAG, target["username"])
    store.set_owner(KIND, name, target["username"])
    audit(p, "model.owner", "model", name, name, {"owner": target["username"]})
    return {"owner": target["username"], "owner_name": target["display_name"] or target["username"]}


@router.put("/{name}/certification")
@translate
def set_certification(name: str, body: CertificationBody, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")
    c = tracking.client()
    if body.status:
        c.set_registered_model_tag(name, CERT_TAG, body.status)
    else:
        c.delete_registered_model_tag(name, CERT_TAG)
    audit(p, "model.certification", "model", name, name, {"status": body.status})
    return {"certification": body.status}


@router.put("/{name}/tags")
@translate
def set_model_tag(name: str, body: TagBody, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    tracking.client().set_registered_model_tag(name, _check_tag_key(body.key), body.value)
    return {"ok": True}


@router.delete("/{name}/tags/{key}", status_code=204)
@translate
def delete_model_tag(name: str, key: str, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    tracking.client().delete_registered_model_tag(name, _check_tag_key(key))


@router.post("/{name}/versions", status_code=201)
@translate
def create_version(name: str, body: VersionCreate, p: Principal = Depends(current_principal)):
    """Register a logged model of a run as a new version, creating the registered model when it does not exist yet."""
    c = tracking.client()
    run = c.get_run(body.run_id)
    if not has_level(p, "experiment", run.info.experiment_id, "CAN_READ"):  # registering copies the run's model and lineage out of its experiment
        raise HTTPException(status_code=404, detail="Run not found")
    model_id = body.model_id
    if model_id and c.get_logged_model(model_id).source_run_id != body.run_id:
        raise HTTPException(status_code=404, detail="Model does not belong to this run")
    if not model_id:
        outs = [o.model_id for o in (run.outputs.model_outputs if run.outputs else [])]
        if not outs:
            raise HTTPException(status_code=400, detail="This run has no logged model to register")
        if len(outs) > 1:
            raise HTTPException(status_code=400, detail="This run logged several models; choose one")
        model_id = outs[0]
    try:
        c.get_registered_model(name)
    except MlflowException:
        name = _check_name(name)
        c.create_registered_model(name, tags={OWNER_TAG: p["username"]})
        store.set_owner(KIND, name, p["username"])
    else:
        if not has_level(p, KIND, name, "CAN_READ"):
            raise HTTPException(status_code=409, detail="That name is already in use.")
        require_level(p, KIND, name, "CAN_EDIT")
    tags = {**body.tags, CREATOR_TAG: p["username"]}
    mv = c.create_model_version(name, source=f"models:/{model_id}", run_id=body.run_id, model_id=model_id, tags=tags, description=body.description or None)
    audit(p, "model.version.create", "model", name, name, {"version": mv.version, "run_id": body.run_id})
    return _version(mv, names=_display_names())


def _run_view(c: Any, p: Principal, run_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The run a version came from, with its datasets; None when it is gone or the caller cannot read its experiment."""
    try:
        r = c.get_run(run_id)
    except MlflowException:
        return None, []
    if not has_level(p, "experiment", r.info.experiment_id, "CAN_READ"):
        return None, []
    try:
        exp_name = c.get_experiment(r.info.experiment_id).name
    except MlflowException:
        exp_name = None
    run = {"run_id": r.info.run_id, "name": r.info.run_name, "experiment_id": r.info.experiment_id, "experiment_name": exp_name,
           "status": r.info.status, "start_time": r.info.start_time, "end_time": r.info.end_time,
           "metrics": dict(r.data.metrics), "params": dict(r.data.params)}
    return run, registry.run_datasets(r)


@router.get("/{name}/versions/{version}")
@translate
def get_version(name: str, version: str, p: Principal = Depends(current_principal)):
    _need(p, name)
    c = tracking.client()
    mv = c.get_model_version(name, version)
    aliases = dict(c.get_registered_model(name).aliases or {})
    names = _display_names()
    eps = _viewable_serving(p, name)
    run, datasets = _run_view(c, p, mv.run_id) if mv.run_id else (None, [])
    out = _version(mv, aliases, eps, names)
    if run and not out["created_by"]:
        try:
            user = c.get_run(run["run_id"]).data.tags.get("mlflow.user")
        except MlflowException:
            user = None
        out["created_by"], out["created_by_name"] = user, names.get(user, user) if user else None
    downstream = [{"name": e["name"], "desired_state": e["desired_state"], "ref_type": e["ref_type"], "ref": e["ref"]} for e in eps
                  if (e["ref_type"] == "version" and e["ref"] == str(version)) or (e["ref_type"] == "alias" and str(aliases.get(e["ref"])) == str(version))]
    return {**out, "run": run, "datasets": datasets, "downstream": downstream, "endpoints": [d["name"] for d in downstream],
            "size_bytes": registry.model_size(c, out["model_id"]), **registry.describe(c, name, version)}


@router.get("/{name}/lineage", **paged("items", mode="native", default=1000, maximum=1000))
@translate
def model_lineage(name: str, request: Request, p: Principal = Depends(current_principal)):
    """Upstream runs and datasets plus downstream serving endpoints for every version of the model."""
    _need(p, name)
    c = tracking.client()
    m = c.get_registered_model(name)
    aliases = dict(m.aliases or {})
    eps = _viewable_serving(p, name)
    rows = []
    versions, token = pg.keyset_slice(pg.from_request(request, default=1000, maximum=1000), _versions_of(c, name), lambda v: [int(v.version)], reverse=True)
    with rbac.bulk_ml():
        for v in versions:
            run, datasets = _run_view(c, p, v.run_id) if v.run_id else (None, [])
            rows.append({
                "version": v.version, "run": {k: run[k] for k in ("run_id", "name", "experiment_id", "experiment_name", "status", "end_time")} if run else None,
                "datasets": datasets,
                "endpoints": [{"name": e["name"], "desired_state": e["desired_state"]} for e in eps
                              if (e["ref_type"] == "version" and e["ref"] == v.version) or (e["ref_type"] == "alias" and aliases.get(e["ref"]) == v.version)],
            })
    return {"items": rows, **({pg.NEXT_TOKEN: token} if token else {})}


@router.patch("/{name}/versions/{version}")
@translate
def update_version(name: str, version: str, body: VersionPatch, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    c = tracking.client()
    return _version(c.update_model_version(name, version, description=body.description), names=_display_names())


@router.put("/{name}/versions/{version}/tags")
@translate
def set_version_tag(name: str, version: str, body: TagBody, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    tracking.client().set_model_version_tag(name, version, _check_tag_key(body.key), body.value)
    return {"ok": True}


@router.delete("/{name}/versions/{version}/tags/{key}", status_code=204)
@translate
def delete_version_tag(name: str, version: str, key: str, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    tracking.client().delete_model_version_tag(name, version, _check_tag_key(key))


@router.delete("/{name}/versions/{version}", status_code=204)
@translate
def delete_version(name: str, version: str, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE")
    c = tracking.client()
    mv = c.get_model_version(name, version)
    for e in store.list_endpoints():
        if e["model_name"] == name and (e["ref_type"] == "version" and e["ref"] == str(version) or e["ref_type"] == "alias" and e["ref"] in (mv.aliases or [])):
            raise HTTPException(status_code=409, detail=f"{_endpoint_label(p, e)} uses this version; delete or re-point it first")
    c.delete_model_version(name, version)
    audit(p, "model.version.delete", "model", name, name, {"version": version})


@router.post("/{name}/versions/{version}/stage")
@translate
def transition_stage(name: str, version: str, body: StageBody, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_MANAGE_STAGING_VERSIONS")
    c = tracking.client()
    mv = c.transition_model_version_stage(name, version, body.stage, archive_existing_versions=body.archive_existing)
    audit(p, "model.version.stage", "model", name, name, {"version": version, "stage": body.stage})
    return _version(mv, names=_display_names())


@router.put("/{name}/aliases/{alias}")
@translate
def set_alias(name: str, alias: str, body: AliasBody, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    check_alias_move(p, name, alias)
    c = tracking.client()
    c.set_registered_model_alias(name, alias, body.version)
    audit(p, "model.alias.set", "model", name, name, {"alias": alias, "version": body.version})
    return {"alias": alias, "version": body.version}


@router.delete("/{name}/aliases/{alias}", status_code=204)
@translate
def delete_alias(name: str, alias: str, p: Principal = Depends(current_principal)):
    _need(p, name, "CAN_EDIT")
    c = tracking.client()
    for e in store.list_endpoints():
        if e["model_name"] == name and e["ref_type"] == "alias" and e["ref"] == alias:
            raise HTTPException(status_code=409, detail=f"{_endpoint_label(p, e)} follows this alias; delete or re-point it first")
    c.delete_registered_model_alias(name, alias)
    audit(p, "model.alias.delete", "model", name, name, {"alias": alias})
