# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The workspace's front door to PostgREST: `ANY /api/lakebase/{instance}/rest/{path}`.

A request reaches this code only after the application authenticated it (session or API token) and its token scopes (`lakebase.data.read` for reads,
`lakebase.data.write` for the rest) and the role-based route gate passed. Then:

  1. The Data API must be enabled and its process and the instance running, else 503 with a plain reason.
  2. The daily request quota is checked (429 when used up) and the request is counted.
  3. The person is mapped to one Postgres role (`dataapi.map_principal`) and a 60 second HS256 token is signed for just this request.
  4. The request goes to PostgREST on 127.0.0.1 with only these headers of the original: Accept, Content-Type, Prefer, Range, Accept-Profile, Content-Profile,
     If-Match, If-None-Match. Authorization and Cookie are never forwarded; the token above is the only credential PostgREST sees.
  5. PostgREST's status and body come back unchanged (its error bodies included) with an allow-list of its headers; `Location` and `Content-Location` point
     at this proxy. The body is streamed with a size cap.

Every write is audited (method, table, status, rows when PostgREST says; never a body). Reads are audited at most once a minute per person and table.

Claims in the token (read them in policies through the `lakebase_api` functions, see `rls.py`): see `CLAIMS`.
"""
import base64
import dataclasses
import hashlib
import hmac
import json
import time
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx
from fastapi import Request
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response, StreamingResponse

from app.auth import rbac
from app.lakebase import dataapi, deps, instances
from app.lakebase.errors import LakebaseError, Unavailable
from app.ops import quotas

TOKEN_TTL_SECONDS = 60
ISSUER = "lakehouse-studio"
CONNECT_TIMEOUT_SECONDS = 3.0
READ_TIMEOUT_SECONDS = 30.0
WRITE_TIMEOUT_SECONDS = 10.0
POOL_TIMEOUT_SECONDS = 3.0
MAX_REQUEST_BYTES = 5 * 1024 * 1024
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
READ_AUDIT_INTERVAL_SECONDS = 60.0
READ_AUDIT_MAX_KEYS = 10_000
METHODS = ("GET", "HEAD", "POST", "PATCH", "PUT", "DELETE")  # forwarded; OPTIONS is answered here (the sign-in layer lets it pass without credentials, so it cannot be authorised)
ALLOW = ", ".join((*METHODS, "OPTIONS"))
SAFE_METHODS = frozenset({"GET", "HEAD"})
NO_BODY_STATUSES = frozenset({204, 304})
REQUEST_HEADERS = ("accept", "content-type", "prefer", "range", "accept-profile", "content-profile", "if-match", "if-none-match")
RESPONSE_HEADERS = ("content-type", "content-range", "content-location", "location", "etag", "preference-applied", "retry-after", "content-profile")
REWRITTEN_HEADERS = frozenset({"content-location", "location"})

# What the token carries, for the page that documents it and for policy authors.
CLAIMS: list[dict[str, str]] = [
    {"name": "role", "description": "The Postgres role the request runs as (lbapi_<workspace role>, or lbapi_u_<id> in user mode). PostgREST switches to it."},
    {"name": "sub", "description": "The id of the person or service principal. lakebase_api.uid() returns it."},
    {"name": "username", "description": "Their sign-in name (an email address for people)."},
    {"name": "roles", "description": "Their workspace roles, most privileged first (JSON array). lakebase_api.workspace_roles() returns it."},
    {"name": "workspace_role", "description": "The first of those roles. lakebase_api.workspace_role() returns it."},
    {"name": "tenant", "description": "The name of the first of their groups in alphabetical order. Absent when they are in no group. lakebase_api.tenant() returns it."},
    {"name": "groups", "description": "All their group names (JSON array)."},
    {"name": "instance", "description": "The Managed PostgreSQL instance id."},
    {"name": "aud", "description": "lakebase-data-api:<instance>. PostgREST refuses a token for another audience."},
    {"name": "iat / exp", "description": f"Issued at and expiry; a token lives {TOKEN_TTL_SECONDS} seconds and is made for one request."},
]

_read_audited: dict[tuple[str, str, str], float] = {}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign(claims: dict[str, Any], secret: str) -> str:
    """An HS256 JWT over `claims`."""
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    mac = hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(mac)}"


def claims_for(inst: instances.Instance, principal: dict[str, Any], mapped: dataapi.Mapped, now: float | None = None) -> dict[str, Any]:
    issued = int(now if now is not None else time.time())
    groups = rbac.group_names(principal["id"])
    claims: dict[str, Any] = {"iss": ISSUER, "aud": dataapi.jwt_audience(inst), "iat": issued, "exp": issued + TOKEN_TTL_SECONDS, "role": mapped.pg_role,
                              "sub": principal["id"], "username": principal["username"], "roles": list(mapped.roles), "workspace_role": mapped.workspace_role,
                              "groups": groups, "instance": inst.id}
    if groups:
        claims["tenant"] = groups[0]
    return claims


def token_for(inst: instances.Instance, principal: dict[str, Any], as_role: str | None = None) -> tuple[str, dataapi.Mapped]:
    """Map the person to a Postgres role, make sure that role exists and mint the request token. Blocking (database calls); run it in a worker thread.
    `as_role` (a role of `dataapi.grantable_roles`, checked by the caller) replaces the person's own role: the explorer's "view as"."""
    mapped = dataapi.map_principal(inst, principal)
    if as_role:
        mapped = dataclasses.replace(mapped, pg_role=as_role)
    dataapi.ensure_mapped(inst, mapped)
    return sign(claims_for(inst, principal, mapped), dataapi.jwt_secret(inst)), mapped


def base_path(inst: instances.Instance) -> str:
    return f"/api/lakebase/{quote(inst.id, safe='')}/rest"


def _upstream_url(inst: instances.Instance, path: str, query: bytes) -> httpx.URL:
    segments = path.split("/")
    if any(s in ("..", ".") or "\\" in s or "\x00" in s for s in segments):
        raise LakebaseError("That path is not valid.", status=400, code="invalid_path")
    return httpx.URL(f"http://127.0.0.1:{inst.ports.rest}/{quote(path, safe='/:@!$&()*+,;=-._~')}", query=query)


def _rewrite(inst: instances.Instance, value: str) -> str:
    return base_path(inst) + value if value.startswith("/") else value


def _rows(content_range: str | None) -> int | None:
    """Rows a Content-Range header reports ("0-4/*" is 5, "*/0" is 0), None when unknown."""
    if not content_range:
        return None
    span = content_range.split("/")[0]
    if span == "*":
        return 0
    first, _, last = span.partition("-")
    return int(last) - int(first) + 1 if first.isdigit() and last.isdigit() else None


def _table_of(path: str) -> str:
    return "/".join(path.split("/")[:2]) if path.startswith("rpc/") else path.split("/")[0]


def _audit(principal: dict[str, Any], inst: instances.Instance, method: str, table: str, status: int, rows: int | None, role: str) -> None:
    write = method not in SAFE_METHODS
    if not write:
        key, now = (principal["id"], inst.id, table), time.monotonic()
        if now - _read_audited.get(key, -READ_AUDIT_INTERVAL_SECONDS) < READ_AUDIT_INTERVAL_SECONDS:
            return
        if len(_read_audited) >= READ_AUDIT_MAX_KEYS:
            _read_audited.clear()
        _read_audited[key] = now
    outcome = "success" if status < 400 else ("denied" if status in (401, 403) else "failed")
    deps.audit(principal, "lakebase.dataapi.write" if write else "lakebase.dataapi.read", inst,
               {"method": method, "table": table, "status": status, "rows": rows, "role": role}, outcome)


def _refuse(message: str, code: str, status: int) -> LakebaseError:
    return LakebaseError(message, status=status, code=code)


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_REQUEST_BYTES:
        raise _refuse(f"The request body is larger than {MAX_REQUEST_BYTES // (1024 * 1024)} MiB.", "request_too_large", 413)
    size, chunks = 0, []
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_REQUEST_BYTES:
            raise _refuse(f"The request body is larger than {MAX_REQUEST_BYTES // (1024 * 1024)} MiB.", "request_too_large", 413)
        chunks.append(chunk)
    return b"".join(chunks)


async def forward(request: Request, inst: instances.Instance, principal: dict[str, Any], path: str) -> Response:
    """Send the request to PostgREST as the person's Postgres role and return its answer."""
    instances.require_managed(inst, "The Data API")
    if request.method not in METHODS:
        raise _refuse("That method is not supported by the Data API.", "method_not_allowed", 405)
    ok, reason = await run_in_threadpool(dataapi.accepting, inst)
    if not ok:
        raise Unavailable(reason, code="data_api_unavailable")
    url = _upstream_url(inst, path, request.scope.get("query_string", b""))
    await run_in_threadpool(quotas.check_lakebase_request)
    body = b"" if request.method in SAFE_METHODS else await _body(request)
    token, mapped = await run_in_threadpool(token_for, inst, principal)
    await run_in_threadpool(quotas.record_lakebase_request)
    headers = {k: v for k, v in request.headers.items() if k.lower() in REQUEST_HEADERS}
    headers.update({"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"})
    write = request.method not in SAFE_METHODS
    timeout = httpx.Timeout(connect=CONNECT_TIMEOUT_SECONDS, read=WRITE_TIMEOUT_SECONDS if write else READ_TIMEOUT_SECONDS, write=WRITE_TIMEOUT_SECONDS, pool=POOL_TIMEOUT_SECONDS)
    client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        upstream = await client.send(client.build_request(request.method, url, headers=headers, content=body or None), stream=True)
    except httpx.TimeoutException as e:
        await client.aclose()
        raise Unavailable("The Data API did not answer in time.", code="data_api_timeout") from e
    except httpx.HTTPError as e:
        await client.aclose()
        raise Unavailable("The Data API process cannot be reached. It restarts on its own; try again in a few seconds.", code="data_api_unreachable") from e
    out = {k: (_rewrite(inst, v) if k.lower() in REWRITTEN_HEADERS else v) for k, v in upstream.headers.items() if k.lower() in RESPONSE_HEADERS}
    await run_in_threadpool(_audit, principal, inst, request.method, _table_of(path), upstream.status_code, _rows(upstream.headers.get("content-range")), mapped.pg_role)
    declared = upstream.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
        await upstream.aclose()
        await client.aclose()
        raise _refuse(f"The answer is larger than {MAX_RESPONSE_BYTES // (1024 * 1024)} MiB. Ask for fewer rows or columns.", "response_too_large", 502)
    if request.method == "HEAD" or upstream.status_code in NO_BODY_STATUSES:
        await upstream.aclose()
        await client.aclose()
        return Response(status_code=upstream.status_code, headers=out)

    async def stream() -> AsyncIterator[bytes]:
        sent = 0
        async for chunk in upstream.aiter_raw():
            sent += len(chunk)
            if sent > MAX_RESPONSE_BYTES:
                return  # the connection ends early: the caller sees an incomplete answer instead of a silently cut one
            yield chunk

    async def close() -> None:
        await upstream.aclose()
        await client.aclose()

    return StreamingResponse(stream(), status_code=upstream.status_code, headers=out, background=BackgroundTask(close))


def fetch_openapi(inst: instances.Instance, principal: dict[str, Any], profile: str | None, as_role: str | None = None) -> dict[str, Any]:
    """PostgREST's description of the API as a role sees it (the person's own, or `as_role`; blocking). `profile` is an exposed schema (Accept-Profile) or None for the first."""
    instances.require_managed(inst, "The Data API")
    ok, reason = dataapi.accepting(inst)
    if not ok:
        raise Unavailable(reason, code="data_api_unavailable")
    token, _ = token_for(inst, principal, as_role)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/openapi+json", "Accept-Encoding": "identity"}
    if profile:
        headers["Accept-Profile"] = profile
    try:
        r = httpx.get(f"http://127.0.0.1:{inst.ports.rest}/", headers=headers, timeout=httpx.Timeout(READ_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS))
    except httpx.HTTPError as e:
        raise Unavailable("The Data API process cannot be reached.", code="data_api_unreachable") from e
    if r.status_code != 200 or len(r.content) > MAX_RESPONSE_BYTES:
        raise LakebaseError(f"PostgREST answered {r.status_code} for its description: {r.text[:300]}", status=502, code="openapi_failed")
    return r.json()
