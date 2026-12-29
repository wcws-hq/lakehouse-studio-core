# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bearer-token front for the MLflow tracking server and the model-serving and Feast sidecars.

`mlflow server`, `mlflow models serve` and `feast serve` have no authentication of their own, so a page that rebinds its DNS name to 127.0.0.1, or any
other local client, could call them directly and skip the platform's access checks (experiment and model access lists, CAN_QUERY, feature-view checks). These three ASGI
factories run the same applications behind a check for the token that the platform hands only to its own code (`Authorization: Bearer <token>`): the per-start random
token that `app.ml.procs.ManagedProcess` generates for a sidecar, and `app.ml.SERVER_TOKEN` for the tracking server. Only the health probes are open.

Run with `python -m uvicorn --factory app.ml.guard:mlflow_serve` (or `feast_serve`) from the backend directory; the tracking server is started by `app.ml.tracking_server`.
"""
import hmac
import os
from typing import Any

TOKEN_ENV = "LAKEHOUSE_SIDECAR_TOKEN"
MODEL_PATH_ENV = "LAKEHOUSE_SERVE_MODEL_PATH"
REPO_ENV = "LAKEHOUSE_FEAST_REPO"
REGISTRY_TTL_ENV = "LAKEHOUSE_FEAST_REGISTRY_TTL"
OPEN_PATHS = frozenset({"/health", "/ping", "/version"})


class BearerGuard:
    """ASGI wrapper that answers 401 (HTTP) or closes the socket (WebSocket) unless the request carries the token."""

    def __init__(self, app: Any, token: str) -> None:
        if len(token) < 24:
            raise RuntimeError("the sidecar token is missing or too short")
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket") or (scope["type"] == "http" and scope["path"] in OPEN_PATHS and scope["method"] in ("GET", "HEAD")):
            return await self.app(scope, receive, send)
        given = next((v for k, v in scope["headers"] if k == b"authorization"), b"")
        if hmac.compare_digest(given, self._expected):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 4401})
        body = b'{"detail":"Unauthorized"}'
        await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                                                           (b"www-authenticate", b"Bearer")]})
        await send({"type": "http.response.body", "body": body})


def _token() -> str:
    token = os.environ.pop(TOKEN_ENV, "")  # not left in this process's environment for code the model or the repo loads
    if not token:
        raise RuntimeError(f"{TOKEN_ENV} is not set")
    return token


def mlflow_serve() -> Any:
    """The scoring app `mlflow models serve` runs, for the model already downloaded to `LAKEHOUSE_SERVE_MODEL_PATH`."""
    token = _token()
    from mlflow.pyfunc import scoring_server  # noqa: PLC0415 - heavy import, only in the serving process

    return BearerGuard(scoring_server.init(scoring_server.load_model_with_mlflow_config(os.environ[MODEL_PATH_ENV])), token)


def mlflow_tracking() -> Any:
    """The application `mlflow server` runs (REST API, artifact proxy, UI), for the stores the command line named."""
    token = _token()
    from mlflow.server.fastapi_app import app  # noqa: PLC0415 - reads the store settings `mlflow server` put in the environment, so only in the server process

    return BearerGuard(app, token)


def feast_serve() -> Any:
    """The app `feast serve` runs, for the repository in `LAKEHOUSE_FEAST_REPO`."""
    token = _token()
    from feast import FeatureStore  # noqa: PLC0415
    from feast.feature_server import get_app  # noqa: PLC0415
    from feast.permissions.server.utils import ServerType, init_auth_manager, init_security_manager, str_to_auth_manager_type  # noqa: PLC0415

    store = FeatureStore(repo_path=os.environ[REPO_ENV])
    auth_type = str_to_auth_manager_type(store.config.auth_config.type)
    init_security_manager(auth_type=auth_type, fs=store)
    init_auth_manager(auth_type=auth_type, server_type=ServerType.REST, auth_config=store.config.auth_config)
    return BearerGuard(get_app(store, int(os.environ.get(REGISTRY_TTL_ENV, "5"))), token)
