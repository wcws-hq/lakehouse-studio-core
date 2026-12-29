# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Machine learning plumbing: MLflow server, model serving, sample training, Feast. State lives in backend/data/ml/."""
import os
import secrets

from mlflow.tracking.request_header.abstract_request_header_provider import RequestHeaderProvider
from mlflow.tracking.request_header.registry import _request_header_provider_registry

from app.paths import data_dir, port
from app.subprocess_env import scrubbed

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
# The tracking server is local and already running when a call is made, so an error status is an answer, not an outage. MLflow's default
# of 7 retries with exponential back-off would make a rejected call (renaming a deleted experiment answers 500) hang for minutes.
os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "1")
os.environ.setdefault("MLFLOW_HTTP_REQUEST_BACKOFF_FACTOR", "1")

ML_DIR = data_dir("ml")
MLFLOW_HOST = "127.0.0.1"
MLFLOW_PORT = port("mlflow", 5010)
MLFLOW_URI = f"http://{MLFLOW_HOST}:{MLFLOW_PORT}"

# The credential of the platform's own calls to the managed MLflow server. The server refuses every request without it (app/ml/guard.py), so code on this machine that
# merely finds the port cannot read or change experiments; people and their code reach MLflow through the authorizing endpoint `/api/2.0/mlflow` (app/ml/gateway.py)
# with an API token. New on every start of this process, never written to disk and never put in the environment (child processes copy that): the MLflow client of this
# process sends it through a request header provider, and the two children that must reach the server get it in their own MLFLOW_TRACKING_TOKEN (`child_env`).
SERVER_TOKEN = secrets.token_urlsafe(32)


class _ServerCredential(RequestHeaderProvider):
    def in_context(self) -> bool:
        return True

    def request_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {SERVER_TOKEN}"}


_request_header_provider_registry.register(_ServerCredential)


def server_headers() -> dict[str, str]:
    """The header every direct call of the platform to the managed MLflow server carries (httpx and the like; the MLflow client sends it itself)."""
    return {"Authorization": f"Bearer {SERVER_TOKEN}"}


def child_env(env: dict[str, str]) -> dict[str, str]:
    """`env` for a trusted child process of the platform (training, evaluation) that logs to the managed server with its own MLflow client."""
    return {**env, "MLFLOW_TRACKING_TOKEN": SERVER_TOKEN}


# The settings that tell `app.paths` where this environment's state lives. A child with an allow-list environment needs them: importing anything of `app.ml` there would otherwise
# resolve (and create) the default data directory instead of this environment's.
PATH_SETTINGS = ("LAKEHOUSE_HOME", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_PORT_OFFSET", "LAKEHOUSE_ENV")


def trusted_child_env(extra: dict[str, str]) -> dict[str, str]:
    """`child_env` for a child that gets only the allow-listed part of the server's environment (`subprocess_env.scrubbed`: no signing key, provider keys or cloud credentials),
    the settings that locate this environment's state, `extra` and the credential of the managed MLflow server."""
    return child_env(scrubbed({k: os.environ[k] for k in PATH_SETTINGS if k in os.environ}, extra))
