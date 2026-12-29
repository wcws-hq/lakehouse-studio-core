# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The MLflow tracking API of this workspace: what `mlflow.set_tracking_uri("<workspace address>")` talks to, with an API token in `MLFLOW_TRACKING_TOKEN`.

Three prefixes, the ones the `mlflow` client uses: `/api/2.0/mlflow`, `/api/3.0/mlflow` and `/api/2.0/mlflow-artifacts`. The authentication middleware has already
checked the credential (session, API token or OAuth access token) and its token scopes; `app.ml.gateway` decides per object what the person may do, and this module relays
what it allows to the MLflow server on loopback. JSON requests and answers are buffered (they are small); artifact uploads and downloads stream.
"""
import json
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.ml import MLFLOW_URI, gateway, server_headers
from app.pagination_routes import bounded
from app.routers.settings import current_principal

router = APIRouter(tags=["mlflow"])

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
KEEP_HEADERS = ("content-type", "content-disposition", "last-modified", "etag")
UNREACHABLE = {"error_code": "TEMPORARILY_UNAVAILABLE", "message": gateway._UNREACHABLE}  # noqa: SLF001
_client = httpx.AsyncClient(base_url=MLFLOW_URI, headers=server_headers(), timeout=httpx.Timeout(connect=5.0, read=300.0, write=300.0, pool=30.0),
                            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=2.0))


def _refuse(r: gateway.Refusal) -> JSONResponse:
    return JSONResponse(r.body(), status_code=r.status)


def _body(raw: bytes) -> dict[str, Any]:
    """The JSON object of a request ({} for none). The server also accepts a JSON string holding the object (old clients); that is the one form an authorization cannot look into."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise gateway.Refusal("INVALID_PARAMETER_VALUE", "The request body is not valid JSON") from None
    if not isinstance(data, dict):
        raise gateway.Refusal("INVALID_PARAMETER_VALUE", "The request body must be a JSON object")
    return data


def _shown(headers: httpx.Headers) -> dict[str, str]:
    return {k: headers[k] for k in KEEP_HEADERS if k in headers}


async def _serve(request: Request, family: str, version: str, rest: str, p: dict[str, Any]) -> Response:
    method = request.method
    if any(part in (".", "..") for part in rest.split("/")) or any(ord(ch) < 32 for ch in rest):
        return _refuse(gateway.Refusal("INVALID_PARAMETER_VALUE", "Invalid path"))
    uploads = family == "artifacts" and method in ("PUT", "DELETE")
    try:
        raw = b"" if uploads else await request.body()
        call = gateway.Call(p, method, family, version, rest, request.query_params.multi_items(), body=_body(raw), raw=raw)
        plan = await run_in_threadpool(gateway.prepare, call)
    except gateway.Refusal as e:
        return _refuse(e)
    if plan.reply is not None:
        return JSONResponse(plan.reply[1], status_code=plan.reply[0])
    headers = {"accept": "application/json"}
    if (kind := request.headers.get("content-type")) and plan.body is None:
        headers["content-type"] = kind
    if plan.body is not None:
        headers["content-type"] = "application/json"
    if plan.stream_request and (length := request.headers.get("content-length")):
        headers["content-length"] = length
    content = plan.body if plan.body is not None else request.stream() if plan.stream_request else raw or None
    try:
        upstream = await _client.send(_client.build_request(method, plan.path, params=plan.query or None, headers=headers, content=content), stream=True)
    except httpx.HTTPError:
        return JSONResponse(UNREACHABLE, status_code=503)
    if upstream.status_code == 401:  # the server refused the platform's own credential: nothing a caller can fix
        await upstream.aclose()
        return JSONResponse(UNREACHABLE, status_code=503)
    if plan.stream_reply and plan.after is None:
        return StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code, headers=_shown(upstream.headers), background=BackgroundTask(upstream.aclose))
    try:
        data = await upstream.aread()
    except httpx.HTTPError:
        return JSONResponse(UNREACHABLE, status_code=503)
    finally:
        await upstream.aclose()
    status = upstream.status_code
    if plan.after is not None:
        replaced = await run_in_threadpool(plan.after, status, data)
        if replaced is not None:
            status, data = replaced
    return Response(data, status_code=status, headers=_shown(upstream.headers))


def _endpoint(family: str, version: str):
    async def endpoint(request: Request, rest: str, p: dict[str, Any] = Depends(current_principal)) -> Response:
        return await _serve(request, family, version, rest, p)
    return endpoint


for _family, _version, _prefix in (("api", "2.0", "/api/2.0/mlflow"), ("api", "3.0", "/api/3.0/mlflow"), ("artifacts", "2.0", "/api/2.0/mlflow-artifacts")):
    _handler = _endpoint(_family, _version)
    for _method in METHODS:
        router.add_api_route(_prefix + "/{rest:path}", _handler, methods=[_method], name=f"mlflow_{_family}_{_version.replace('.', '_')}",
                             summary="MLflow tracking API of this workspace (authorized per experiment, run, model and artifact)",
                             **bounded("keeps MLflow's own max_results/page_token paging on its list endpoints (passed through, tokens handled in app.ml.gateway); not wrapped"))
