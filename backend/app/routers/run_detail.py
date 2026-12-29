# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Extra data for the run detail page: datasets (run inputs), registered versions and logged model docs. Traces come from /api/experiments."""
import json
from typing import Any
from urllib.parse import quote

import httpx
import yaml
from fastapi import APIRouter, Depends
from mlflow.entities import Run

from app.auth import rbac
from app.ml import MLFLOW_URI, server_headers, tracking
from app.ml.errors import translate
from app.routers.settings import current_principal
from app.routers.experiments import _run_of
from app.stores import ml as store

router = APIRouter(prefix="/api/run-detail", tags=["experiments"])


def _loads(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _datasets(run: Run) -> list[dict[str, Any]]:
    out = []
    for di in run.inputs.dataset_inputs if run.inputs else []:
        d = di.dataset
        out.append({
            "name": d.name, "digest": d.digest, "source_type": d.source_type, "source": _loads(d.source),
            "schema": _loads(d.schema), "profile": _loads(d.profile),
            "context": next((t.value for t in di.tags if t.key == "mlflow.data.context"), None),
        })
    return out


def _read_model_file(location: str, path: str) -> str | None:
    prefix = "mlflow-artifacts:/"
    if not location.startswith(prefix):
        return None
    r = httpx.get(f"{MLFLOW_URI}/api/2.0/mlflow-artifacts/artifacts/{quote(location[len(prefix):].strip('/') + '/' + path)}", headers=server_headers(), timeout=30)
    return r.text if r.status_code == 200 else None


def _model_doc(c: Any, run_id: str, m: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    text = _read_model_file(m.artifact_location, "MLmodel")
    if text:
        meta = yaml.safe_load(text) or {}
    sig = {k: _loads(v) if isinstance(v, str) else v for k, v in (meta.get("signature") or {}).items()} or None
    flavors = meta.get("flavors") or {}
    example = _loads(_read_model_file(m.artifact_location, "input_example.json"))
    versions = [{"name": v.name, "version": v.version, "stage": v.current_stage, "aliases": sorted(v.aliases or []), "creation_time": v.creation_timestamp}
                for v in c.search_model_versions(f"run_id = '{run_id}'", max_results=1000) if (v.model_id or "") == m.model_id or (v.source or "").endswith(m.model_id)]
    return {
        "model_id": m.model_id, "name": m.name, "creation_time": m.creation_timestamp, "flavors": sorted(flavors.keys()),
        "python_version": (flavors.get("python_function") or {}).get("python_version"), "mlflow_version": meta.get("mlflow_version"),
        "signature": sig, "input_example": example, "registered": versions,
        "endpoints": [{"name": e["name"]} for e in store.list_endpoints()
                      if any(e["model_name"] == v["name"] and ((e["ref_type"] == "version" and e["ref"] == str(v["version"]))
                                                               or (e["ref_type"] == "alias" and e["ref"] in v["aliases"])) for v in versions)],
    }


@router.get("/{run_id}")
@translate
def run_extras(run_id: str, p: dict[str, Any] = Depends(current_principal)):
    c = tracking.client()
    run = _run_of(c, p, run_id)
    logged = [m for m in c.search_logged_models(experiment_ids=[run.info.experiment_id], max_results=1000) if m.source_run_id == run_id]
    models = [_model_doc(c, run_id, m) for m in sorted(logged, key=lambda m: m.creation_timestamp)]
    registered = [{**v, "model_id": m["model_id"]} for m in models for v in m["registered"]]
    # versions registered straight from the run that do not point at one of its logged models
    known = {(v["name"], v["version"]) for v in registered}
    for v in c.search_model_versions(f"run_id = '{run_id}'", max_results=1000):
        if (v.name, v.version) not in known:
            registered.append({"name": v.name, "version": v.version, "stage": v.current_stage, "aliases": sorted(v.aliases or []),
                               "creation_time": v.creation_timestamp, "model_id": v.model_id})
    # the registry and serving objects built from this run are named only to people who may see them
    readable = rbac.visible(p["id"], "registered-model", list({v["name"] for v in registered}), "CAN_READ")
    served = rbac.visible(p["id"], "serving-endpoint", list({e["name"] for m in models for e in m["endpoints"]}), "CAN_VIEW")
    for m in models:
        m["registered"] = [v for v in m["registered"] if v["name"] in readable]
        m["endpoints"] = [e for e in m["endpoints"] if e["name"] in served]
    return {"datasets": _datasets(run), "models": models, "registered": [v for v in registered if v["name"] in readable]}
