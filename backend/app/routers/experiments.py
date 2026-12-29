# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Experiments and runs, backed by the managed MLflow tracking server (see app/ml/tracking.py)."""
import json
import mimetypes
import re
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import StreamingResponse
from mlflow.entities import Run, ViewType
from mlflow.exceptions import MlflowException
from pydantic import BaseModel, Field, field_validator

from app import pagination as pg
from app import workers
from app.agents import protect, trace_seal
from app.aiprotect import legal
from app.brand import AI_SLUG
from app.ml import MLFLOW_URI, jobs, server_headers, tracking, trusted_child_env, warehouse
from app.ml.errors import translate
from app.auth import rbac
from app.engines import get_engine
from app.governance import write_access
from app.governance.rewrite import DataPolicyDenied
from app.ingest import sink
from app.pagination_routes import bounded, paged
from app.routers.ml_permissions import has_level, require_level, runner, sees_all
from app.routers.settings import audit, current_principal
from app.stores import ml as ml_store
from app.stores import settings as settings_store
from app.stores import workspace

router = APIRouter(prefix="/api/experiments", tags=["experiments"])

BACKEND_ROOT = Path(__file__).resolve().parents[2]
NOTE_TAG = "mlflow.note.content"
TYPE_TAG = "lakehouse.experiment_type"
OWNER_TAG = "lakehouse.owner"
EXPERIMENT_TYPES = ("agents", "machine_learning")
KIND = "experiment"
# Experiments the platform fills with one trace per request: prompts, SQL and tool results of whoever ran the agent or asked Vyx. Their traces belong to the person who made
# them (see `_trace_scope`), and the names are reserved: nobody creates, renames or trains into one, so nobody can claim the traces of an agent that does not exist yet.
PRIVATE_TRACE_PREFIXES = ("agents/", f"{AI_SLUG}/")
VIEWS = {"active": ViewType.ACTIVE_ONLY, "deleted": ViewType.DELETED_ONLY, "all": ViewType.ALL}
TEXT_EXT = {".txt", ".md", ".log", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".py", ".sql", ".xml", ".html", ".htm", ".svg",
            ".toml", ".ini", ".cfg", ".conf", ".env", ".sh", ".ipynb", ".requirements", ".lock", ".mlmodel"}
TEXT_NAMES = {"MLmodel", "requirements.txt", "conda.yaml", "python_env.yaml", "MLproject"}
SAFE_IMAGE = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ALGORITHMS = [
    {"id": "gradient_boosting", "label": "Gradient boosting", "hyperparameters": [
        {"name": "n_estimators", "default": 100, "label": "Trees"}, {"name": "max_depth", "default": 3, "label": "Max depth"},
        {"name": "learning_rate", "default": 0.1, "label": "Learning rate"}]},
    {"id": "random_forest", "label": "Random forest", "hyperparameters": [
        {"name": "n_estimators", "default": 50, "label": "Trees"}, {"name": "max_depth", "default": "", "label": "Max depth"}]},
    {"id": "linear", "label": "Linear (ridge or logistic)", "hyperparameters": [
        {"name": "alpha", "default": 1.0, "label": "Ridge alpha"}, {"name": "C", "default": 1.0, "label": "Logistic C"}]},
]


def _run(r: Run, logged: dict[str, Any] | None = None) -> dict[str, Any]:
    i, d = r.info, r.data
    tags = d.tags
    return {
        "run_id": i.run_id, "experiment_id": i.experiment_id, "name": i.run_name, "status": i.status,
        "lifecycle_stage": i.lifecycle_stage, "start_time": i.start_time, "end_time": i.end_time,
        "duration_ms": (i.end_time - i.start_time) if i.end_time and i.start_time else None,
        "user": tags.get("mlflow.user") or i.user_id, "source": tags.get("mlflow.source.name"), "source_type": tags.get("mlflow.source.type"),
        "params": dict(d.params), "metrics": {k: v for k, v in d.metrics.items()},
        "tags": {k: v for k, v in tags.items() if not k.startswith("mlflow.")},
        "note": tags.get(NOTE_TAG, ""),
        "models": [_model_ref(o.model_id, (logged or {}).get(o.model_id)) for o in (r.outputs.model_outputs if r.outputs else [])],
    }


def _model_ref(model_id: str, m: Any | None) -> dict[str, Any]:
    return {"model_id": model_id, "name": m.name if m else None}


def _logged_by_id(c: Any, experiment_id: str) -> dict[str, Any]:
    return {m.model_id: m for m in c.search_logged_models(experiment_ids=[experiment_id], max_results=1000)}


def _has_traces(c: Any, experiment_id: str) -> bool:
    try:
        return len(c.search_traces(locations=[experiment_id], max_results=1, include_spans=False)) > 0
    except Exception:  # the trace store is optional for old servers: such an experiment simply has none
        return False


def _owner_name(tag: str | None) -> str | None:
    """Experiments created before users were recorded carry the placeholder `me`: they belong to the workspace owner."""
    if tag != "me":
        return tag
    try:
        return settings_store.owner()["username"]
    except settings_store.StoreError:
        return tag


def _need(p: dict[str, Any], experiment_id: str, level: str = "CAN_READ") -> None:
    """CAN_READ is the way in: a person who cannot read the experiment gets the answer a missing one gets (404), so ids and names cannot be probed. Anything above
    reading answers 403 with the reason."""
    if not has_level(p, KIND, str(experiment_id), "CAN_READ"):
        raise HTTPException(status_code=404, detail="Experiment not found")
    if level != "CAN_READ":
        require_level(p, KIND, str(experiment_id), level)


def _not_reserved(name: str) -> str:
    if name.startswith(PRIVATE_TRACE_PREFIXES):
        raise HTTPException(status_code=400, detail="Names starting with " + " or ".join(PRIVATE_TRACE_PREFIXES) + " are kept for the platform's own traces")
    return name


def _can(p: dict[str, Any], experiment_id: str, level: str = "CAN_READ") -> bool:
    try:
        _need(p, experiment_id, level)
    except HTTPException:
        return False
    return True


def _run_of(c: Any, p: dict[str, Any], run_id: str, level: str = "CAN_READ") -> Run:
    """The run, after checking the caller's level on the experiment it belongs to."""
    r = c.get_run(run_id)
    _need(p, r.info.experiment_id, level)
    return r


def _exp(e: Any, me: str, stats: dict[str, Any] | None = None, traces: bool | None = None, recorded: str | None = None) -> dict[str, Any]:
    """Experiment row. `stats` (from _experiment_stats) fills the run count, the last activity and the creator when no owner tag exists; `recorded` is the creator the
    ML store holds (a person, not a placeholder), which wins over the tag."""
    tags = e.tags
    runs = stats["runs"] if stats else None
    kind = tags.get(TYPE_TAG)
    if kind not in EXPERIMENT_TYPES:
        kind = "agents" if runs == 0 and traces else "machine_learning"
    last = max(e.last_update_time or 0, stats["latest"] if stats else 0) or None
    owner = recorded if recorded and recorded not in workspace.PLACEHOLDER_OWNERS else _owner_name(tags.get(OWNER_TAG) or tags.get("mlflow.ownerEmail") or (stats["first_user"] if stats else None))
    return {"experiment_id": e.experiment_id, "name": e.name, "lifecycle_stage": e.lifecycle_stage, "artifact_location": e.artifact_location,
            "creation_time": e.creation_time, "last_update_time": last,
            "tags": {k: v for k, v in tags.items() if not k.startswith(("mlflow.", "lakehouse."))},
            "run_count": runs, "type": kind, "description": tags.get(NOTE_TAG, ""),
            "created_by": owner, "owned_by_me": owner == me}


def _experiment_stats(c: Any, exp_ids: list[str]) -> dict[str, dict[str, Any]]:
    """One pass over the active runs: count, latest activity and the user of the earliest run per experiment."""
    stats: dict[str, dict[str, Any]] = {i: {"runs": 0, "latest": 0, "first_user": None, "first_time": None} for i in exp_ids}
    if not exp_ids:
        return stats
    token = None
    while True:
        page = c.search_runs(exp_ids, run_view_type=ViewType.ACTIVE_ONLY, max_results=1000, page_token=token)
        for r in page:
            s = stats[r.info.experiment_id]
            s["runs"] += 1
            s["latest"] = max(s["latest"], r.info.end_time or 0, r.info.start_time or 0)
            started = r.info.start_time or 0
            if s["first_time"] is None or started < s["first_time"]:
                s["first_time"], s["first_user"] = started, r.data.tags.get("mlflow.user") or r.info.user_id
        token = page.token
        if not token:
            return stats


# ----- server -----

@router.get("/server")
def server_status():
    return {"running": tracking.status()["running"], "algorithms": ALGORITHMS}


# ----- experiments -----

class ExperimentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    artifact_location: str | None = None

    @field_validator("artifact_location")
    @classmethod
    def _served_location(cls, v: str | None) -> str | None:
        """Artifacts are read back through the tracking server's proxy only, so a location elsewhere (file:, s3:, a path) is refused."""
        if v and (not v.startswith("mlflow-artifacts:/") or ".." in v.split("/")):
            raise ValueError("The artifact location must start with mlflow-artifacts:/ (or be left empty for the default)")
        return v
    type: Literal["agents", "machine_learning"] = "machine_learning"
    description: str = Field("", max_length=5000)
    tags: dict[str, str] = {}


class ExperimentPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = Field(None, max_length=5000)


@router.get("", **paged("items"))
@translate
def list_experiments(search: str | None = Query(None, max_length=200), view: Literal["active", "deleted", "all"] = "active", p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    flt = None
    if search:
        flt = "name ILIKE '%" + search.replace("'", "").replace("%", "") + "%'"
    found: list[Any] = []
    token = None
    while True:  # every page: the list below is cut by the paging layer, so nothing may be lost to MLflow's own 1000 per page
        batch = c.search_experiments(view_type=VIEWS[view], filter_string=flt, max_results=1000, order_by=["last_update_time DESC"], page_token=token)
        found += batch
        token = batch.token
        if not token:
            break
    readable = rbac.visible(p["id"], KIND, [e.experiment_id for e in found], "CAN_READ")
    items = [e for e in found if e.experiment_id in readable and (search or "").lower() in e.name.lower()]
    owners = ml_store.all_owners()
    stats = _experiment_stats(c, [e.experiment_id for e in items if e.lifecycle_stage == "active"])
    rows = []
    for e in items:
        s = stats.get(e.experiment_id)
        untyped_empty = s is not None and s["runs"] == 0 and e.tags.get(TYPE_TAG) not in EXPERIMENT_TYPES
        rows.append(_exp(e, p["username"], s, _has_traces(c, e.experiment_id) if untyped_empty else None, owners.get((KIND, str(e.experiment_id)))))
    rows.sort(key=lambda r: (-(r["last_update_time"] or 0), str(r["experiment_id"])))
    return {"items": rows}


@router.post("", status_code=201)
@translate
def create_experiment(body: ExperimentCreate, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    name = _not_reserved(body.name.strip())
    tags = {**body.tags, TYPE_TAG: body.type, OWNER_TAG: p["username"]}
    if body.description.strip():
        tags[NOTE_TAG] = body.description.strip()
    eid = c.create_experiment(name, artifact_location=body.artifact_location or None, tags=tags)
    ml_store.set_owner(KIND, str(eid), p["username"])
    audit(p, "experiment.create", "experiment", eid, name)
    return _exp(c.get_experiment(eid), p["username"], {"runs": 0, "latest": 0, "first_user": None}, recorded=p["username"])


@router.get("/{experiment_id}", responses={404: {"description": "Not found"}})
@translate
def get_experiment(experiment_id: str, p: dict[str, Any] = Depends(current_principal)):
    _need(p, experiment_id)
    c = tracking.client()
    e = c.get_experiment(experiment_id)
    owner = ml_store.owner_of(KIND, str(experiment_id))
    if e.lifecycle_stage != "active":
        return _exp(e, p["username"], recorded=owner)
    s = _experiment_stats(c, [experiment_id])[experiment_id]
    untyped_empty = s["runs"] == 0 and e.tags.get(TYPE_TAG) not in EXPERIMENT_TYPES
    return _exp(e, p["username"], s, _has_traces(c, experiment_id) if untyped_empty else None, owner)


@router.patch("/{experiment_id}")
@translate
def update_experiment(experiment_id: str, body: ExperimentPatch, p: dict[str, Any] = Depends(current_principal)):
    _need(p, experiment_id, "CAN_EDIT")
    c = tracking.client()
    e = c.get_experiment(experiment_id)
    if e.lifecycle_stage != "active":
        raise HTTPException(status_code=409, detail="This experiment is deleted. Restore it before changing it.")
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(status_code=400, detail="The experiment name cannot be empty")
        if e.name.startswith(PRIVATE_TRACE_PREFIXES):
            raise HTTPException(status_code=400, detail="The platform's own trace experiments cannot be renamed")
        c.rename_experiment(experiment_id, _not_reserved(body.name.strip()))
        audit(p, "experiment.rename", "experiment", experiment_id, body.name)
    if body.description is not None:
        if body.description.strip():
            c.set_experiment_tag(experiment_id, NOTE_TAG, body.description.strip())
        else:
            c.delete_experiment_tag(experiment_id, NOTE_TAG)
        audit(p, "experiment.describe", "experiment", experiment_id)
    return _exp(c.get_experiment(experiment_id), p["username"], recorded=ml_store.owner_of(KIND, str(experiment_id)))


@router.delete("/{experiment_id}", status_code=204)
@translate
def delete_experiment(experiment_id: str, p: dict[str, Any] = Depends(current_principal)):
    _need(p, experiment_id, "CAN_MANAGE")
    c = tracking.client()
    exp = c.get_experiment(experiment_id)
    if exp.lifecycle_stage == "active":  # MLflow keeps it restorable, so its creator and access list stay with it
        c.delete_experiment(experiment_id)
        audit(p, "experiment.delete", "experiment", experiment_id, exp.name)


class RunIds(BaseModel):
    run_ids: list[str] = Field(min_length=1, max_length=500)


# Declared before `/{experiment_id}/restore`, which would otherwise take the word "runs" for an experiment id.
@router.post("/runs/restore")
@translate
def restore_runs(body: RunIds, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    for rid in body.run_ids:
        _run_of(c, p, rid, "CAN_EDIT")
    for rid in body.run_ids:
        c.restore_run(rid)
    audit(p, "run.restore", "run", ",".join(body.run_ids[:20]), None, {"count": len(body.run_ids)})
    return {"restored": len(body.run_ids)}


@router.post("/{experiment_id}/restore")
@translate
def restore_experiment(experiment_id: str, p: dict[str, Any] = Depends(current_principal)):
    _need(p, experiment_id, "CAN_MANAGE")
    c = tracking.client()
    if c.get_experiment(experiment_id).lifecycle_stage != "active":
        c.restore_experiment(experiment_id)
        audit(p, "experiment.restore", "experiment", experiment_id)
    return _exp(c.get_experiment(experiment_id), p["username"], recorded=ml_store.owner_of(KIND, str(experiment_id)))


def _mlflow_paging(request: Request, limit: int, *, default: int, maximum: int) -> tuple[pg.Pager, int, str | None]:
    """MLflow pages with its own token. The caller sees that token inside a signed one (bound to the person, the route and the filters), whether it sizes the page
    with `limit` (as before) or with `page_size`. Returns the pager, the page size and MLflow's token to resume from."""
    pager = pg.from_request(request, default=default, maximum=maximum)
    cursor = (pager.state or {}).get("c")
    if pager.state is not None and not isinstance(cursor, str):
        raise pg.PageError("page_token is not valid for this request")
    return pager, pager.size if pg.PAGE_SIZE in request.query_params else limit, cursor


def _pinned_head(pager: pg.Pager) -> int | None:
    """The newest timestamp the first page of a run or trace list showed, kept in the token: rows newer than it were added while the list was read and are left out of the
    following pages, because MLflow resumes by offset and a row added at the head would otherwise push the last row of a page onto the next one."""
    head = (pager.state or {}).get("t")
    if head is not None and not isinstance(head, int):
        raise pg.PageError("page_token is not valid for this request")
    return head


@router.get("/{experiment_id}/runs", **paged("items", mode="native", default=100, maximum=1000))
@translate
def list_runs(experiment_id: str, request: Request, filter: str = "", order_by: str = "attributes.start_time DESC", view: Literal["active", "deleted", "all"] = "active",
              limit: int = Query(100, ge=1, le=1000), search: str | None = Query(None, max_length=200), started_after: int | None = None,
              p: dict[str, Any] = Depends(current_principal)):
    _need(p, experiment_id)
    pager, size, cursor = _mlflow_paging(request, limit, default=100, maximum=1000)
    c = tracking.client()
    clauses = [filter.strip()] if filter.strip() else []
    if search:
        clauses.append("attributes.run_name ILIKE '%" + search.replace("'", "").replace("%", "") + "%'")
    if started_after is not None:
        clauses.append(f"attributes.start_time >= {int(started_after)}")
    newest_first = order_by == "attributes.start_time DESC"  # a list in any other order resumes by MLflow's offset alone
    head = _pinned_head(pager) if newest_first else None
    if head is not None:
        clauses.append(f"attributes.start_time <= {head}")
    page = c.search_runs([experiment_id], filter_string=" and ".join(clauses), run_view_type=VIEWS[view], max_results=size,
                         order_by=[order_by] if order_by else None, page_token=cursor)
    logged = _logged_by_id(c, experiment_id)
    runs = [_run(r, logged) for r in page]
    if newest_first and head is None and runs:
        head = max(r["start_time"] or 0 for r in runs)
    return {"items": runs, "next_page_token": pager.token({"c": page.token, **({"t": head} if head is not None else {})}) if page.token else None,
            "param_keys": sorted({k for r in runs for k in r["params"]}), "metric_keys": sorted({k for r in runs for k in r["metrics"]}),
            "tag_keys": sorted({k for r in runs for k in r["tags"]})}


@router.get("/{experiment_id}/metric-history", **bounded("runs capped at 100 ids, metric keys at 30, points per series at max_points (at most 5000)"))
@translate
def experiment_metric_history(experiment_id: str, run_ids: str = Query(..., description="comma separated run ids"), keys: str = Query(..., description="comma separated metric keys"),
                              max_points: int = Query(500, ge=10, le=5000), p: dict[str, Any] = Depends(current_principal)):
    """Step history of several metrics for several runs of this experiment: {metric: {run_id: [{step, value, timestamp}]}}."""
    _need(p, experiment_id)
    tracking.ensure_server()
    c = tracking.client()
    wanted = [i for i in run_ids.split(",") if re.fullmatch(r"\w+", i)][:100]
    # only runs of this experiment may be read; ask for exactly the requested ids rather than listing the first 1000 runs
    own = {r.info.run_id for r in c.search_runs([experiment_id], filter_string="attributes.run_id IN (" + ",".join(f"'{i}'" for i in wanted) + ")",
                                                 run_view_type=ViewType.ALL, max_results=len(wanted))} if wanted else set()
    wanted = [i for i in wanted if i in own]
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    if not wanted:
        return out
    with httpx.Client(timeout=60, headers=server_headers()) as http:
        for key in [k for k in keys.split(",") if k][:30]:
            res = http.get(f"{MLFLOW_URI}/ajax-api/2.0/mlflow/metrics/get-history-bulk",
                           params=[*(("run_id", i) for i in wanted), ("metric_key", key), ("max_results", 25000)])
            if res.status_code != 200:
                raise HTTPException(status_code=502, detail=_upstream_message(res.text) or "Could not read metric history")
            per_run: dict[str, list[dict[str, Any]]] = {}
            for m in res.json().get("metrics", []):
                per_run.setdefault(m["run_id"], []).append({"step": m.get("step", 0), "value": m["value"], "timestamp": m["timestamp"]})
            for rid, pts in per_run.items():
                pts.sort(key=lambda p: (p["step"], p["timestamp"]))
                if len(pts) > max_points:
                    stride = len(pts) / max_points
                    pts = [pts[int(i * stride)] for i in range(max_points - 1)] + [pts[-1]]
                per_run[rid] = pts
            out[key] = per_run
    return out


@router.get("/{experiment_id}/models", **paged("items", mode="native", default=1000, maximum=1000))
@translate
def experiment_models(experiment_id: str, request: Request, p: dict[str, Any] = Depends(current_principal)):
    """Logged models of an experiment, newest first."""
    _need(p, experiment_id)
    pager, size, cursor = _mlflow_paging(request, 1000, default=1000, maximum=1000)
    c = tracking.client()
    page = c.search_logged_models(experiment_ids=[experiment_id], max_results=size, order_by=[{"field_name": "creation_time", "ascending": False}], page_token=cursor)
    models = list(page)
    run_names: dict[str, str] = {}
    for rid in {m.source_run_id for m in models if m.source_run_id}:
        run_names[rid] = c.get_run(rid).info.run_name
    return {"items": [{"model_id": m.model_id, "name": m.name, "created": m.creation_timestamp, "run_id": m.source_run_id,
                       "run_name": run_names.get(m.source_run_id or ""), "status": str(m.status)} for m in models],
            **({pg.NEXT_TOKEN: pager.token({"c": page.token})} if page.token else {})}


# ----- traces -----

def _jsonable(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str))


def _state(v: Any) -> str:
    return str(getattr(v, "value", v))


def _trace_row(info: Any) -> dict[str, Any]:
    tags, meta = dict(info.tags or {}), dict(info.trace_metadata or {})
    request, response, locked = trace_seal.row_previews(tags, info.request_preview, info.response_preview)
    row = {"trace_id": info.trace_id, "name": tags.get("mlflow.traceName"), "state": _state(info.state), "request_time": info.request_time,
           "duration_ms": info.execution_duration, "request": request, "response": response,
           "run_id": meta.get("mlflow.sourceRun"), "user": meta.get("mlflow.trace.user"), "session": meta.get("mlflow.trace.session"),
           "tags": trace_seal.public_tags(tags)}
    if locked:
        row["content_locked"] = True
    return row


class TraceIds(BaseModel):
    trace_ids: list[str] = Field(min_length=1, max_length=200)


def _trace_scope(c: Any, p: dict[str, Any], experiment_id: str, level: str = "CAN_READ") -> str | None:
    """The username whose traces alone the caller may see in this experiment, or None when every trace is theirs to see.

    An experiment of the platform's own traces (agent runs, Vyx) holds what many people asked and answered, so its traces belong to whoever ran them: administrators,
    audit.read holders and people holding CAN_MANAGE on the experiment (an agent's creator holds it on `agents/<agent>`) see all of them; everybody else sees and deletes only
    their own, whatever grant they hold, and needs no grant for that. Any other experiment answers to `level` on the experiment itself."""
    if not c.get_experiment(experiment_id).name.startswith(PRIVATE_TRACE_PREFIXES):
        _need(p, experiment_id, level)
        return None
    if sees_all(p) or has_level(p, KIND, str(experiment_id), "CAN_MANAGE"):
        return None
    if not re.fullmatch(r"[\w.@+-]+", p["username"]):
        raise HTTPException(status_code=403, detail="Your user name cannot be used to filter traces")
    return p["username"]


@router.get("/{experiment_id}/traces", **paged("items", mode="native", default=50, maximum=200))
@translate
def list_traces(experiment_id: str, request: Request, state: Literal["ALL", "OK", "ERROR", "IN_PROGRESS"] = "ALL", search: str | None = Query(None, max_length=200),
                limit: int = Query(50, ge=1, le=200), started_after: int | None = None,
                run_id: str | None = Query(None, pattern=r"^\w+$", description="only traces linked to this run"),
                p: dict[str, Any] = Depends(current_principal)):
    pager, size, cursor = _mlflow_paging(request, limit, default=50, maximum=200)
    c = tracking.client()
    own = _trace_scope(c, p, experiment_id)
    clauses = []
    if state != "ALL":
        clauses.append(f"trace.status = '{state}'")
    if search:
        clauses.append("trace.name ILIKE '%" + search.replace("'", "").replace("%", "") + "%'")
    if started_after is not None:
        clauses.append(f"trace.timestamp_ms >= {int(started_after)}")
    if own:
        clauses.append(f"tag.user = '{own}'")
    head = _pinned_head(pager)
    if head is not None:
        clauses.append(f"trace.timestamp_ms <= {head}")
    rows: list[dict[str, Any]] = []
    token = cursor
    while True:
        page = c.search_traces(locations=[experiment_id], run_id=run_id, filter_string=" AND ".join(clauses) or None, max_results=size - len(rows),
                               order_by=["timestamp_ms DESC"], page_token=token, include_spans=False)
        rows += [_trace_row(t.info) for t in page if own is None or t.info.tags.get("user") == own]
        token = page.token or None
        # the owner filter is also sent to MLflow, so a page is normally full; if a row still fails the check, ask for just the missing ones so the page fills up
        if own is None or token is None or len(rows) >= size or not len(page):
            break
    if head is None and rows:
        head = max(r["request_time"] or 0 for r in rows)
    return {"items": rows, "next_page_token": pager.token({"c": token, **({"t": head} if head is not None else {})}) if token else None}


@router.post("/{experiment_id}/traces/delete")
@translate
def delete_traces(experiment_id: str, body: TraceIds, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    own = _trace_scope(c, p, experiment_id, "CAN_EDIT")
    if own:
        for trace_id in body.trace_ids:
            info = c.get_trace(trace_id).info
            if info.experiment_id != str(experiment_id) or info.tags.get("user") != own:
                raise HTTPException(status_code=403, detail="You can delete only your own traces here")
    n = c.delete_traces(experiment_id, trace_ids=body.trace_ids)
    audit(p, "trace.delete", "experiment", experiment_id, None, {"count": len(body.trace_ids)})
    return {"deleted": n}


@router.get("/traces/{trace_id}")
@translate
def get_trace(trace_id: str = PathParam(pattern=r"^[\w.:-]{1,200}$"), p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    t = c.get_trace(trace_id)
    own = _trace_scope(c, p, t.info.experiment_id)
    if own and t.info.tags.get("user") != own:
        raise HTTPException(status_code=404, detail="Trace not found")
    return _trace_view(t)


def _trace_view(t: Any) -> dict[str, Any]:
    """The trace with its spans. Inputs, outputs and sealed attributes are opened for the owner (or under a legal access grant); for anyone else they are null
    and the trace says `content_locked`."""
    rd = protect.Reader(trace_seal.trace_subject(dict(t.info.tags or {})))
    spans = []
    for s in t.data.spans:
        spans.append(trace_seal.open_span({
            "span_id": s.span_id, "parent_id": s.parent_id, "name": s.name, "type": _state(s.span_type) if s.span_type else "UNKNOWN",
            "status": _state(s.status.status_code), "status_message": s.status.description or None,
            "start_ms": s.start_time_ns / 1e6, "end_ms": s.end_time_ns / 1e6 if s.end_time_ns else None,
            "inputs": _jsonable(s.inputs), "outputs": _jsonable(s.outputs),
            "attributes": {k: _jsonable(v) for k, v in s.attributes.items() if not k.startswith("mlflow.")},
            "events": [{"name": e.name, "time_ms": e.timestamp / 1e6, "attributes": _jsonable(e.attributes)} for e in s.events],
        }, rd))
    spans.sort(key=lambda s: s["start_ms"])
    row = _trace_row(t.info)
    if rd.refused:
        row["content_locked"] = True
    assessments = [] if rd.refused else [_assessment(a) for a in (t.info.assessments or []) if a.valid is not False]  # `valid` is False for a feedback that a later one overrides, None for expectations
    return {**row, "spans": spans, "assessments": assessments, "metadata": {k: v for k, v in (t.info.trace_metadata or {}).items() if not k.startswith("mlflow.")}}


def _assessment(a: Any) -> dict[str, Any]:
    """One feedback or expectation logged on a trace (`mlflow.log_feedback`, `mlflow.log_expectation`)."""
    return {"name": a.name, "kind": "expectation" if a.expectation is not None else "feedback", "value": _jsonable(a.value), "rationale": a.rationale,
            "source": _state(a.source.source_type), "source_id": a.source.source_id, "span_id": a.span_id, "created": a.create_time_ms,
            "error": a.error.error_message if a.error else None}


def _legal_traces(owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    return trace_seal.owner_traces(tracking.client(), owner_id, limit, cursor)


def _legal_trace(owner_id: str, trace_id: str) -> dict[str, Any] | None:
    try:
        t = tracking.client().get_trace(trace_id)
    except MlflowException:
        return None
    return _trace_view(t) if trace_seal.is_owned_by(dict(t.info.tags or {}), owner_id) else None


legal.register_reader("trace", _legal_traces, _legal_trace)


# ----- evaluation tables -----

EVAL_RESULTS_FILE = "eval_results_table.json"
MAX_TABLE_ROWS = 1000


def _run_tables(c: Any, run: Run) -> list[str]:
    """Paths of JSON tables a run logged: mlflow.log_table artifacts plus mlflow.evaluate results."""
    found: list[str] = []
    try:
        found += [a["path"] for a in json.loads(run.data.tags.get("mlflow.loggedArtifacts", "[]")) if a.get("type") == "table" and a.get("path")]
    except (ValueError, TypeError, AttributeError):
        pass
    if EVAL_RESULTS_FILE not in found and any(f.path == EVAL_RESULTS_FILE for f in c.list_artifacts(run.info.run_id)):
        found.append(EVAL_RESULTS_FILE)
    return found


@router.get("/{experiment_id}/evaluation", **bounded("at most 100 runs: run_ids is cut to 100 and the default is the latest 50 runs"))
@translate
def evaluation_tables(experiment_id: str, run_ids: str = "", p: dict[str, Any] = Depends(current_principal)):
    """Which of the given runs (default: the latest 50 active runs) logged evaluation tables."""
    _need(p, experiment_id)
    c = tracking.client()
    ids = [i for i in run_ids.split(",") if i][:100]
    runs = [c.get_run(i) for i in ids] if ids else list(c.search_runs([experiment_id], max_results=50, order_by=["attributes.start_time DESC"]))
    runs = [r for r in runs if r.info.experiment_id == experiment_id]
    with ThreadPoolExecutor(max_workers=8) as pool:
        tables = list(pool.map(lambda r: _run_tables(c, r), runs))
    return {"runs": [{"run_id": r.info.run_id, "name": r.info.run_name, "tables": t} for r, t in zip(runs, tables, strict=True) if t]}


@router.get("/runs/{run_id}/table", **bounded("rows capped at MAX_TABLE_ROWS (1000) in code, `truncated` tells when more exist"))
@translate
def read_table(run_id: str, path: str, p: dict[str, Any] = Depends(current_principal)):
    """A JSON table artifact (pandas split, columnar or records orientation) as columns and rows, capped at 1000 rows."""
    _run_of(tracking.client(), p, run_id)
    path = _clean_path(path)
    if not path.endswith(".json"):
        raise HTTPException(status_code=400, detail="Only .json table artifacts can be read")
    with tempfile.TemporaryDirectory(prefix="table-") as tmp:
        local = tracking.client().download_artifacts(run_id, path, tmp)
        try:
            raw = json.loads(Path(local).read_text(encoding="utf-8"))
        except ValueError as e:
            raise HTTPException(status_code=400, detail="The artifact is not valid JSON") from e
    if isinstance(raw, dict) and isinstance(raw.get("columns"), list) and isinstance(raw.get("data"), list):
        columns, rows = [str(c) for c in raw["columns"]], raw["data"]
    elif isinstance(raw, dict) and raw and all(isinstance(v, list) for v in raw.values()):
        columns = [str(k) for k in raw]
        rows = [list(r) for r in zip(*raw.values(), strict=False)]
    elif isinstance(raw, list) and raw and all(isinstance(r, dict) for r in raw):
        columns = list(dict.fromkeys(k for r in raw for k in r))
        rows = [[r.get(k) for k in columns] for r in raw]
    else:
        raise HTTPException(status_code=400, detail="The artifact is not a table")
    rd = protect.Reader(protect.WORKSPACE)  # evaluation tables belong to the workspace: cells are sealed for it
    page = [[trace_seal.open_cell(v, rd) for v in r] if isinstance(r, (list, tuple)) else r for r in rows[:MAX_TABLE_ROWS]]
    out = {"path": path, "columns": columns, "rows": _jsonable(page), "truncated": len(rows) > MAX_TABLE_ROWS}
    if rd.refused:
        out["content_locked"] = True
    return out


# ----- runs -----

class RunPatch(BaseModel):
    name: str | None = Field(None, max_length=250)
    note: str | None = None


class TagBody(BaseModel):
    key: str = Field(min_length=1, max_length=250)
    value: str = Field(max_length=5000)


@router.post("/runs/delete")
@translate
def delete_runs(body: RunIds, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    for rid in body.run_ids:  # every run is checked before any is deleted
        _run_of(c, p, rid, "CAN_EDIT")
    for rid in body.run_ids:
        c.delete_run(rid)
    audit(p, "run.delete", "run", ",".join(body.run_ids[:20]), None, {"count": len(body.run_ids)})
    return {"deleted": len(body.run_ids)}


@router.get("/runs/compare")
@translate
def compare_runs(ids: str = Query(..., description="comma separated run ids"), p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    run_ids = [i for i in ids.split(",") if i]
    if len(run_ids) < 2:
        raise HTTPException(status_code=400, detail="Select at least two runs to compare")
    runs = [_run_of(c, p, i) for i in run_ids]
    logged: dict[str, Any] = {}
    for eid in {r.info.experiment_id for r in runs}:
        logged.update(_logged_by_id(c, eid))
    keys = sorted({k for r in runs for k in r.data.metrics})
    history = {k: {r.info.run_id: _history(c, r.info.run_id, k) for r in runs if k in r.data.metrics} for k in keys}
    return {"runs": [_run(r, logged) for r in runs], "metric_history": history}


def _history(c: Any, run_id: str, key: str) -> list[dict[str, Any]]:
    return [{"step": m.step, "value": m.value, "timestamp": m.timestamp} for m in sorted(c.get_metric_history(run_id, key), key=lambda m: (m.step, m.timestamp))]


@router.get("/runs/{run_id}")
@translate
def get_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    r = _run_of(c, p, run_id)
    exp = c.get_experiment(r.info.experiment_id)
    return {**_run(r, _logged_by_id(c, r.info.experiment_id)), "experiment_name": exp.name, "artifact_uri": r.info.artifact_uri,
            "system_tags": {k: v for k, v in r.data.tags.items() if k.startswith("mlflow.") and k != NOTE_TAG and k != "mlflow.log-model.history"}}


@router.patch("/runs/{run_id}")
@translate
def update_run(run_id: str, body: RunPatch, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    _run_of(c, p, run_id, "CAN_EDIT")
    if body.name is not None:
        c.update_run(run_id, name=body.name.strip())
    if body.note is not None:
        if body.note.strip():
            c.set_tag(run_id, NOTE_TAG, body.note)
        else:
            c.delete_tag(run_id, NOTE_TAG)
    return _run(c.get_run(run_id))


@router.put("/runs/{run_id}/tags")
@translate
def set_run_tag(run_id: str, body: TagBody, p: dict[str, Any] = Depends(current_principal)):
    if body.key.startswith("mlflow."):
        raise HTTPException(status_code=400, detail="Tags starting with mlflow. are reserved")
    c = tracking.client()
    _run_of(c, p, run_id, "CAN_EDIT")
    c.set_tag(run_id, body.key.strip(), body.value)
    return {"ok": True}


@router.delete("/runs/{run_id}/tags/{key}", status_code=204)
@translate
def delete_run_tag(run_id: str, key: str, p: dict[str, Any] = Depends(current_principal)):
    if key.startswith("mlflow."):
        raise HTTPException(status_code=400, detail="Tags starting with mlflow. are reserved")
    c = tracking.client()
    _run_of(c, p, run_id, "CAN_EDIT")
    c.delete_tag(run_id, key)


@router.delete("/runs/{run_id}", status_code=204)
@translate
def delete_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    _run_of(c, p, run_id, "CAN_EDIT")
    c.delete_run(run_id)
    audit(p, "run.delete", "run", run_id)


@router.post("/runs/{run_id}/restore")
@translate
def restore_run(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    _run_of(c, p, run_id, "CAN_EDIT")
    c.restore_run(run_id)
    audit(p, "run.restore", "run", run_id)
    return _run(c.get_run(run_id))


@router.get("/runs/{run_id}/metrics")
@translate
def run_metric_history(run_id: str, keys: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    run = _run_of(c, p, run_id)
    wanted = [k for k in keys.split(",") if k] if keys else sorted(run.data.metrics)
    return {k: _history(c, run_id, k) for k in wanted}


def _artifact_root(c: Any, run_id: str, model_id: str | None) -> str:
    """Location of a run's artifacts, or of one of its logged models, as an mlflow-artifacts proxy path."""
    if model_id:
        m = c.get_logged_model(model_id)
        if m.source_run_id != run_id:
            raise HTTPException(status_code=404, detail="Model does not belong to this run")
        loc = m.artifact_location
    else:
        loc = c.get_run(run_id).info.artifact_uri
    prefix = "mlflow-artifacts:/"
    if not loc.startswith(prefix):
        raise HTTPException(status_code=400, detail=f"Artifacts at {loc} are not served by the tracking server")
    return loc[len(prefix):].strip("/")


def _clean_path(path: str) -> str:
    if path.startswith("/") or ".." in Path(path).parts:
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    return path.strip("/")


@router.get("/runs/{run_id}/artifacts", **paged("items", ident=("path",)))
@translate
def list_artifacts(run_id: str, path: str = "", model_id: str | None = None, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    _run_of(c, p, run_id)
    path = _clean_path(path)
    if model_id:
        if c.get_logged_model(model_id).source_run_id != run_id:
            raise HTTPException(status_code=404, detail="Model does not belong to this run")
        infos = c.list_logged_model_artifacts(model_id, path or None)
    else:
        infos = c.list_artifacts(run_id, path or None)
    items = [{"path": f.path, "name": Path(f.path).name, "is_dir": f.is_dir, "size": f.file_size} for f in infos]
    return {"path": path, "items": sorted(items, key=lambda f: (not f["is_dir"], f["name"].lower(), f["path"]))}


@router.get("/runs/{run_id}/artifact")
@translate
def read_artifact(run_id: str, path: str, model_id: str | None = None, download: bool = False, p: dict[str, Any] = Depends(current_principal)):
    """Stream one artifact through the tracking server. Text is served as text/plain and only raster images as images."""
    path = _clean_path(path)
    if not path:
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    c = tracking.client()
    _run_of(c, p, run_id)
    root = _artifact_root(c, run_id, model_id)
    name = Path(path).name
    guessed = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if download:
        media = "application/octet-stream"
    elif guessed in SAFE_IMAGE:
        media = guessed
    elif name in TEXT_NAMES or Path(name).suffix.lower() in TEXT_EXT or guessed.startswith("text/"):
        media = "text/plain; charset=utf-8"
    else:
        media = "application/octet-stream"
    client = httpx.Client(timeout=60, headers=server_headers())
    try:
        upstream = client.send(client.build_request("GET", f"{MLFLOW_URI}/api/2.0/mlflow-artifacts/artifacts/{quote(root + '/' + path)}"), stream=True)
    except httpx.HTTPError:
        client.close()
        raise
    if upstream.status_code != 200:
        body = upstream.read().decode("utf-8", "replace")
        upstream.close()
        client.close()
        if upstream.status_code == 404:
            raise HTTPException(status_code=404, detail=f"There is no artifact '{path}' in this run")
        raise HTTPException(status_code=502, detail=_upstream_message(body) or "Artifact could not be read")

    def body_iter():
        try:
            yield from upstream.iter_bytes()
        finally:
            upstream.close()
            client.close()

    headers = {"X-Content-Type-Options": "nosniff", "Content-Disposition": f"{'attachment' if download else 'inline'}; filename=\"{_header_name(name)}\""}
    return StreamingResponse(body_iter(), media_type=media, headers=headers)


def _header_name(name: str) -> str:
    """A file name that cannot end the quoted Content-Disposition value or start another header."""
    return re.sub(r'[^\x20-\x7e]|["\\]', "_", name)


def _upstream_message(body: str) -> str:
    try:
        return str(json.loads(body).get("message", ""))
    except (ValueError, AttributeError):
        return body[:300]


# ----- sample training -----

TRAIN_TIMEOUT_SECONDS = 3600  # a training process that runs longer is killed: the job fails with that reason instead of holding a worker for good


class TrainRequest(BaseModel):
    engine: str | None = None
    schema_name: str
    table: str
    target: str
    features: list[str] = Field(min_length=1)
    algorithm: Literal["gradient_boosting", "random_forest", "linear"] = "gradient_boosting"
    task: Literal["auto", "regression", "classification"] = "auto"
    experiment: str = Field("Sample models", min_length=1, max_length=256)
    run_name: str | None = Field(None, max_length=250)
    test_size: float = Field(0.25, gt=0.05, lt=0.6)
    seed: int = 42
    hyperparameters: dict[str, float | int | str | None] = {}
    row_limit: int = Field(200_000, ge=10, le=1_000_000)


def _require_select(engine: str | None, schema: str, table: str) -> None:
    """SELECT on the table to train on, answered now (403) instead of by a job that fails after it started. The rows are read through the governed engine as the caller, so
    a row filter or column mask applies to what the model learns from."""
    eng = get_engine(engine)
    catalog = sink.catalog_of(eng, schema)
    if catalog is None and write_access.is_limited(engine=eng.name):
        raise DataPolicyDenied(f"Blocked by table access: {schema}.{table} does not exist or you need SELECT on it")
    if catalog:
        write_access.read_table(catalog, schema, table, engine=eng.name)


@router.post("/train", status_code=202, dependencies=[Depends(runner("train models"))])
@translate
def train(body: TrainRequest, p: dict[str, Any] = Depends(current_principal)):
    if body.target in body.features:
        raise HTTPException(status_code=400, detail="The target column cannot also be a feature")
    for key in ("n_estimators", "max_depth"):
        v = body.hyperparameters.get(key)
        if v not in (None, "") and not re.fullmatch(r"\d+", str(v)):
            raise HTTPException(status_code=400, detail=f"{key} must be a whole number")
    label = f"{body.schema_name}.{body.table}"
    _not_reserved(body.experiment)
    _require_select(body.engine, body.schema_name, body.table)
    job = jobs.start("train", f"Train on {label}", p["username"], lambda j: _train_job(j, body, label, p))
    audit(p, "experiment.train", "table", label, body.table, {"algorithm": body.algorithm, "target": body.target})
    return job.as_dict()


def _train_job(job: jobs.Job, body: TrainRequest, label: str, p: dict[str, Any]) -> dict[str, Any]:
    """Train into the experiment `body.experiment`: an existing one needs CAN_EDIT, a new one is created for the person who started the job (its creator holds CAN_MANAGE)."""
    job.log("Starting the MLflow tracking server")
    tracking.ensure_server()
    existing = tracking.client().get_experiment_by_name(body.experiment)
    if existing is not None and existing.lifecycle_stage == "active" and not _can(p, existing.experiment_id, "CAN_EDIT"):
        raise PermissionError(f"Training into the experiment '{body.experiment}' needs CAN_EDIT on it")
    job.log(f"Reading {label} from the {body.engine or 'default'} engine")
    df = warehouse.fetch_frame(body.engine, body.schema_name, body.table, [*body.features, body.target], body.row_limit)
    job.log(f"Loaded {len(df)} rows, {len(df.columns)} columns")
    with tempfile.TemporaryDirectory(prefix="train-") as tmp:
        data_path = Path(tmp) / "data.parquet"
        df.to_parquet(data_path)
        spec = {"data_path": str(data_path), "tracking_uri": MLFLOW_URI, "experiment": body.experiment, "table": label,
                "engine": body.engine or "duckdb", "target": body.target, "features": body.features, "algorithm": body.algorithm,
                "task": body.task, "test_size": body.test_size, "seed": body.seed, "hyperparameters": body.hyperparameters,
                "run_name": body.run_name or f"{body.algorithm}-{body.table}", "user": p["username"]}
        spec_path = Path(tmp) / "spec.json"
        spec_path.write_text(json.dumps(spec))
        workers.require_primary("a training run")
        proc = subprocess.Popen([sys.executable, "-m", "app.ml.train_job", str(spec_path)], cwd=BACKEND_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                env=trusted_child_env({"MLFLOW_LOGGING_LEVEL": "ERROR", "MLFLOW_DISABLE_AGENT_HINT": "1", "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "7", "MLFLOW_HTTP_REQUEST_BACKOFF_FACTOR": "2"}))
        assert proc.stdout is not None
        lines: list[str] = []
        timed_out = threading.Event()
        limit = threading.Timer(TRAIN_TIMEOUT_SECONDS, lambda: (timed_out.set(), proc.kill()))
        limit.start()
        try:
            for line in proc.stdout:
                lines.append(line.rstrip("\n"))
                job.log(line)
            code = proc.wait()
        finally:
            limit.cancel()
    if existing is None and (made := tracking.client().get_experiment_by_name(body.experiment)) is not None:
        ml_store.set_owner(KIND, str(made.experiment_id), p["username"])  # the training process created it, even when the training then failed
    if timed_out.is_set():
        raise RuntimeError(f"Training stopped: it ran longer than {TRAIN_TIMEOUT_SECONDS // 60} minutes")
    if code != 0:
        raise RuntimeError("Training failed:\n" + "\n".join(lines[-12:]))
    return json.loads(lines[-1])


@router.get("/train/{job_id}")
def train_status(job_id: str, p: dict[str, Any] = Depends(current_principal)):
    return jobs.get_for(job_id, p)
