# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read files stored inside a registered model version (MLmodel, input_example.json) through the tracking server."""
import json
import re
import tempfile
from typing import Any
from urllib.parse import quote

import httpx
import yaml
from mlflow import MlflowClient
from mlflow.artifacts import download_artifacts
from mlflow.exceptions import MlflowException

from app.ml import ML_DIR, MLFLOW_URI, server_headers


def model_id_of(mv: Any) -> str | None:
    """The logged model a version points at: `model_id`, or the id inside a `models:/m-...` source."""
    if getattr(mv, "model_id", None):
        return mv.model_id
    src = mv.source or ""
    return src[len("models:/"):] if src.startswith("models:/m-") else None


def read_file(c: MlflowClient, name: str, version: str, path: str) -> str | None:
    """Text of `path` inside the model version, or None when the model does not contain it."""
    mv = c.get_model_version(name, version)
    model_id = model_id_of(mv)
    if model_id:
        loc = c.get_logged_model(model_id).artifact_location
        if loc.startswith("mlflow-artifacts:/"):
            r = httpx.get(f"{MLFLOW_URI}/api/2.0/mlflow-artifacts/artifacts/{quote(loc[len('mlflow-artifacts:/'):].strip('/') + '/' + path)}", headers=server_headers(), timeout=30)
            return r.text if r.status_code == 200 else None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            local = download_artifacts(artifact_uri=f"models:/{name}/{version}/{path}", dst_path=tmp, tracking_uri=MLFLOW_URI, registry_uri=MLFLOW_URI)
            with open(local, encoding="utf-8") as fh:
                return fh.read()
    except (MlflowException, OSError):
        return None


def describe(c: MlflowClient, name: str, version: str) -> dict[str, Any]:
    """Signature, flavors and input example of a model version."""
    out: dict[str, Any] = {"signature": None, "flavors": [], "mlflow_version": None, "python_version": None, "input_example": None}
    text = read_file(c, name, version, "MLmodel")
    if text:
        meta = yaml.safe_load(text) or {}
        sig = meta.get("signature") or {}
        out["signature"] = {k: json.loads(v) if isinstance(v, str) else v for k, v in sig.items()} or None
        out["flavors"] = sorted((meta.get("flavors") or {}).keys())
        out["mlflow_version"] = meta.get("mlflow_version")
        out["python_version"] = (meta.get("flavors") or {}).get("python_function", {}).get("python_version")
    ex = read_file(c, name, version, "input_example.json")
    if ex:
        try:
            out["input_example"] = json.loads(ex)
        except ValueError:
            out["input_example"] = None
    return out


# ---------- three-level names ----------

_PART = r"[A-Za-z0-9_][A-Za-z0-9_-]*"
_UC_NAME = re.compile(rf"^({_PART})\.({_PART})\.({_PART})$")
_PLAIN_NAME = re.compile(r"^[^/\\:%.\s][^/\\:%.]*$")
NAME_RULES = ("Use a Unity Catalog name catalog.schema.model (letters, digits, underscores and hyphens in each part) "
              "or a plain name without periods, slashes, colons or percent signs")


def split_name(name: str) -> tuple[str | None, str | None, str]:
    """`catalog.schema.model` -> (catalog, schema, model); a plain legacy name -> (None, None, name)."""
    m = _UC_NAME.match(name)
    return (m.group(1), m.group(2), m.group(3)) if m else (None, None, name)


def valid_name(name: str) -> bool:
    return len(name) <= 256 and bool(_UC_NAME.match(name) or _PLAIN_NAME.match(name))


# ---------- artifacts and lineage ----------

def model_size(c: MlflowClient, model_id: str | None) -> int | None:
    """Total bytes of a logged model's files in the local artifact store, or None when they are not on this disk."""
    if not model_id:
        return None
    try:
        loc = c.get_logged_model(model_id).artifact_location
    except MlflowException:
        return None
    prefix = "mlflow-artifacts:/"
    if not loc.startswith(prefix):
        return None
    root = ML_DIR / "artifacts" / loc[len(prefix):].strip("/")
    if not root.is_dir():
        return None
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


def run_datasets(run: Any) -> list[dict[str, Any]]:
    """Datasets logged as inputs of a run, plus the warehouse table a sample training run read from."""
    out: list[dict[str, Any]] = []
    for di in run.inputs.dataset_inputs if run.inputs else []:
        d = di.dataset
        out.append({"name": d.name, "digest": d.digest, "source_type": d.source_type, "table": None,
                    "context": next((t.value for t in di.tags if t.key == "mlflow.data.context"), None)})
    table = (run.data.tags or {}).get("lakehouse.table")
    if table and not any(d["name"] == table for d in out):
        out.append({"name": table, "digest": None, "source_type": "table", "table": table, "context": "training"})
    for d in out:
        if d["table"] is None and (d["name"] == table or d["source_type"] in ("table", "delta_table", "spark")):
            d["table"] = d["name"]
    return out
