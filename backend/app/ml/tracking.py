# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The managed MLflow tracking + registry server and helpers to talk to it."""
import os
import sqlite3
import sys
import threading
from typing import Any

import mlflow
from mlflow import MlflowClient

from app.ml import ML_DIR, MLFLOW_HOST, MLFLOW_PORT, MLFLOW_URI, PATH_SETTINGS, SERVER_TOKEN
from app import workers
from app.ml.procs import ManagedProcess, ProcessError, http_ok
from app.paths import BACKEND_ROOT

_server: ManagedProcess | None = None
_lock = threading.Lock()


def _build() -> ManagedProcess:
    (ML_DIR / "artifacts").mkdir(parents=True, exist_ok=True)
    argv = [
        sys.executable, "-m", "app.ml.tracking_server",
        "--backend-store-uri", f"sqlite:///{ML_DIR / 'mlflow.db'}",
        "--artifacts-destination", (ML_DIR / "artifacts").as_uri(),
        "--serve-artifacts",
        "--host", MLFLOW_HOST, "--port", str(MLFLOW_PORT),
        "--workers", "1",
    ]
    env = {"MLFLOW_SERVER_ENABLE_JOB_EXECUTION": "false", "PYTHONPATH": str(BACKEND_ROOT), **{k: os.environ[k] for k in PATH_SETTINGS if k in os.environ}}
    return ManagedProcess("mlflow", argv, health_url=f"{MLFLOW_URI}/health", marker="mlflow", port=MLFLOW_PORT, cwd=ML_DIR, env=env, guarded=True, token=SERVER_TOKEN)


def server() -> ManagedProcess:
    global _server
    with _lock:
        if _server is None:
            _server = _build()
        return _server


PROBE_TIMEOUT = 5.0  # a server that is busy (a big experiment, a loaded machine) can take seconds to answer /health
START_WAIT = 15.0  # how long one request waits for a cold start before answering 503 "starting" (the UI retries)
_starter: threading.Thread | None = None
_failure: str | None = None


COLD_START_TIMEOUT = 90.0


def _launch(s: ManagedProcess) -> None:
    global _failure
    try:
        s.start(wait=COLD_START_TIMEOUT)
        _failure = None
    except ProcessError as e:
        _failure = str(e).split("\n", 1)[0] + " The details are in the MLflow log of this environment."


def ensure_server(*, wait: float = START_WAIT) -> None:
    """
    Start the tracking server on first use (about 10 seconds) and re-start it if it died. One background thread does the start; callers wait
    for it at most START_WAIT seconds, then get a 503 "MLflow is starting" instead of pinning a worker thread for the whole start-up.
    A running server that is merely slow is waited for, never killed.
    """
    global _starter, _failure
    s = server()
    if http_ok(s.health_url, PROBE_TIMEOUT):
        return
    workers.require_primary("starting the MLflow server")
    with _lock:
        if _starter is None or not _starter.is_alive():
            _failure = None
            _starter = threading.Thread(target=_launch, args=(s,), name="mlflow-start", daemon=True)
            _starter.start()
        starter = _starter
    starter.join(wait)
    if not starter.is_alive():
        if _failure:
            raise ProcessError(_failure)
        return
    raise ProcessError("MLflow is starting. Try again in a few seconds.")


_configured = False


def _use_managed_server() -> None:
    """Point MLflow's process-wide tracking and registry URIs at the managed server (once).
    `download_artifacts("models:/name/version", registry_uri=...)` resolves the logged model behind a version through the global registry URI,
    whatever `registry_uri` it is given, and answers "Registered Model with name=... not found" in a process that never set it."""
    global _configured
    if not _configured:
        mlflow.set_tracking_uri(MLFLOW_URI)
        mlflow.set_registry_uri(MLFLOW_URI)
        _configured = True


def client(*, wait_for_startup: bool = False) -> MlflowClient:
    if wait_for_startup:
        ensure_server(wait=COLD_START_TIMEOUT)
    else:
        ensure_server()
    _use_managed_server()
    return MlflowClient(tracking_uri=MLFLOW_URI, registry_uri=MLFLOW_URI)


def status() -> dict[str, object]:
    s = server()
    return {"running": http_ok(s.health_url, PROBE_TIMEOUT), "pid": s.pid, "url": MLFLOW_URI, "port": MLFLOW_PORT}


def _stored(sql: str) -> list[tuple[Any, ...]]:
    """Rows from MLflow's own metadata file, opened read-only: [] while the file or its tables do not exist yet. Used where the server must not be started (the startup
    migration of creators)."""
    path = ML_DIR / "mlflow.db"
    if not path.exists():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return []
        raise
    finally:
        conn.close()


def stored_experiments() -> dict[str, tuple[str, str | None]]:
    """Every experiment, deleted ones included: id -> (name, `lakehouse.owner` tag or None)."""
    return {str(i): (name, owner) for i, name, owner in _stored(
        "select e.experiment_id, e.name, (select t.value from experiment_tags t where t.experiment_id = e.experiment_id and t.key = 'lakehouse.owner') from experiments e")}


def stored_models() -> dict[str, str | None]:
    """Every registered model: name -> its `lakehouse.owner` tag or None."""
    return {name: owner for name, owner in _stored(
        "select m.name, (select t.value from registered_model_tags t where t.name = m.name and t.key = 'lakehouse.owner') from registered_models m")}
