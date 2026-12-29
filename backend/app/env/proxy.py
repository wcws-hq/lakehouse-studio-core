# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The control-plane proxy: the process the browser talks to (:8000), in front of one API instance per environment.

Routing, in order:
    OPTIONS preflight                  answered here (one CORS layer; instances add theirs to real responses)
    /api/health                        proxy health and instance states, no sign-in needed
    /api/auth/*                        sign-in, sessions, SSO: served here from the shared control store
    /api/environments*                 control-plane API (app/env/control_api.py)
    everything else                    authenticated here, then forwarded to the selected environment's instance

The environment is chosen by the path prefix `/__env/<slug>/...` (what notebook kernels, hosted apps and webhook URLs use, so they
always reach their own environment), else the `X-Lakehouse-Env` header, else the `ls-env` cookie, else the default environment.
Forwarding streams bodies both ways (SSE included) and bridges WebSockets. The forwarded request carries a signed claim (see
signing.py) naming the caller; instances accept nothing without it.
"""
import asyncio
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

import httpx
import websockets
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response

from app import admission, concurrency, errorbody, validation
from app.access_requests import purge as access_purge
from app.account import access as account_access
from app.account import metastores as metastore_service
from app.account import api_ip_access, ip_access
from app.auth import config as auth_config
from app.auth import hashgate
from app.auth import oauth_endpoint
from app.auth import rbac
from app.auth import store as auth_store
from app.auth.middleware import SOFT_PATHS, AuthMiddleware, HostGuardMiddleware, Resolved, is_public, origin_ok, resolve
from app.clientip import ClientIPMiddleware
from app.diagnostics import proxy_hook
from app.env import bootstrap, control_api
from app.env.control_api import cors_settings
from app.env.manager import Manager
from app.governance.context import PrincipalContextMiddleware
from app.limits import BodyLimitMiddleware
from app.ops import metrics as ops_metrics
from app.ops.limits import RateLimitMiddleware
from app.routers import sp_secrets
from app.security_headers import SecurityHeadersMiddleware
from app.stores import account as account_store
from app.stores import environments as control

log = logging.getLogger("uvicorn.error")

PREFIX = "/__env/"
HOSTED_MCP = "/mcp"
START_WAIT_SECONDS = 60.0
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade"}
_DROP_REQUEST = HOP_BY_HOP | {"host", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-lakehouse-proxy", "x-lakehouse-env"}
_DROP_RESPONSE = HOP_BY_HOP | {"date"}  # the proxy's own server adds Date again; two would break the single-valued header
_WS_SKIP = {"host", "connection", "upgrade", "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions", "sec-websocket-protocol",
            "sec-websocket-accept", "origin", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-lakehouse-proxy", "x-lakehouse-env"}
_PATH_SAFE = "/:@!$&'()*+,;="  # characters a path segment may carry as they are; everything else is percent-encoded when the proxy rebuilds the upstream URL


def _auth_app() -> FastAPI:
    from app.routers import access_requests, auth  # imported late: they pull in the settings router and its dependencies
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_exception_handler(RequestValidationError, validation.handler)  # 422 lists what is wrong, never the rejected values (a wrong-length password, a lone surrogate)
    app.add_exception_handler(OverflowError, validation.overflow_handler)
    app.add_exception_handler(hashgate.Busy, hashgate.handler)  # no password-hash slot became free in time: 503 with Retry-After (app/auth/hashgate.py)
    app.add_middleware(validation.SurrogateGuardMiddleware)  # innermost: a JSON body with an unpaired surrogate is a 422, never a 500 (app/validation.py)
    app.add_middleware(RateLimitMiddleware)  # the sign-in class of the API rate limits is counted here, for every environment (app/ops/limits.py)
    app.add_middleware(PrincipalContextMiddleware)
    app.add_middleware(AuthMiddleware)
    app.add_middleware(CORSMiddleware, **cors_settings())
    app.add_middleware(hashgate.HashGateMiddleware)  # outermost: sign-ins wait here, in the event loop, for one of the few places a password hash may run in (app/auth/hashgate.py)
    app.include_router(auth.router)
    app.include_router(access_requests.router)  # the public request-access form, anonymous like sign-in: counted in the same strict class (app/ops/limits.py)
    return app


async def _not_found(scope: dict[str, Any], receive: Any, send: Any) -> None:
    await Response(status_code=404)(scope, receive, send)


class Proxy:
    def __init__(self, *, port: int, instance_base_port: int, reload: bool) -> None:
        if not os.environ.get("LAKEHOUSE_IDENTITY_DB"):
            raise RuntimeError("start the proxy through `python -m app.env.launcher` (it prepares LAKEHOUSE_IDENTITY_DB and LAKEHOUSE_AUTH_DIR)")
        self.manager = Manager(proxy_port=port, instance_base_port=instance_base_port, reload=reload)
        control_api.manager = self.manager
        self.auth_app = _auth_app()
        self.preflight = CORSMiddleware(_not_found, **cors_settings())
        # Idle connections are dropped after 2s, before uvicorn's own 5s keep-alive timeout closes them: reusing a connection the instance is just closing would surface as a
        # spurious 502. At most `LAKEHOUSE_MAX_INFLIGHT` requests per environment are forwarded at once (app/admission.py), so the pool is sized above that and a request
        # never waits for a connection; the keep-alive part covers the gate's limit, so a busy proxy does not open and close a socket per request.
        limit = admission.settings()[0]
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=None, write=None, pool=30.0),
                                        limits=httpx.Limits(max_connections=max(400, limit + 64), max_keepalive_connections=min(256, max(50, limit)), keepalive_expiry=2.0))
        # The notifications stream every open tab holds (30 s, then it reconnects) has a pool of its own: with thousands of tabs open they would fill the request pool above
        # and every ordinary request would wait for a connection and then fail with 502.
        self.stream_client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=None, write=None, pool=30.0),
                                               limits=httpx.Limits(max_connections=int(concurrency._number("LAKEHOUSE_MAX_STREAMS", 20_000, 1, 1_000_000)), max_keepalive_connections=0))
        self._gates: dict[str, admission.FairGate | None] = {}
        # ClientIPMiddleware is outermost: every layer below, the account allow-list, the sign-in throttles and the claim sent to instances see the resolved caller address.
        # HostGuardMiddleware(edge=True) refuses an unconfigured Host name with 400 whatever the sign-in mode: every request to a running platform passes here first.
        observer = proxy_hook.ProxyObserver(self._route, self._diagnostics_target)
        guarded = HostGuardMiddleware(BodyLimitMiddleware(observer), edge=True)
        self.app = ClientIPMiddleware(errorbody.ErrorBodyMiddleware(SecurityHeadersMiddleware(guarded)))

    # ------------------------------------------------------------ ASGI entry

    def _diagnostics_target(self, scope: dict[str, Any]) -> tuple[str, Path | None]:
        """The environment a request is recorded under (diagnostics store of its data root), or no root when the environment is unknown."""
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        slug, _ = self._select(scope, headers)
        env = control.find_env(slug)
        return slug, Path(env["data_root"]) if env else None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        await self.app(scope, receive, send)

    async def _route(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            return await self._lifespan(receive, send)
        if scope["type"] not in ("http", "websocket"):
            return
        path = scope["path"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if scope["type"] == "http" and scope["method"] == "OPTIONS" and "access-control-request-method" in headers:
            return await self.preflight(scope, receive, send)
        if any(segment in (".", "..") for segment in scope["path"].split("/")):
            # httpx collapses dot segments when forwarding, so a public prefix like /api/sharing/delta/ could otherwise vouch for any other path
            return await self._respond(scope, receive, send, 400, {"detail": "Invalid path"}) if scope["type"] == "http" else await self._refuse_ws(receive, send)
        slug, path = self._select(scope, headers)
        if scope["type"] == "http" and path == "/api/health":
            envs = control.list_envs()
            states = [self.manager.status(e["slug"])["status"] for e in envs]
            # Counts only (no names): the proxy alone answering is not health, a release whose environment instance cannot start leaves the proxy up. The installer's health
            # check and rollback read `instances.error` and `instances.running`.
            body: dict[str, Any] = {"status": "ok", "proxy": True, "instances": {s: states.count(s) for s in ("running", "starting", "stopped", "error")}}
            if not auth_config.enabled():  # environment names are not for anonymous callers once sign-in is on
                body["environments"] = {e["slug"]: st for e, st in zip(envs, states)}
            return await self._respond(scope, receive, send, 200, body)
        denied = self._account_gate(scope, headers, path)
        if denied:
            return await self._respond(scope, receive, send, *denied) if scope["type"] == "http" else await self._refuse_ws(receive, send)
        if scope["type"] == "http" and (path == "/oidc" or path.startswith("/oidc/")):  # the OAuth token endpoint: public, after the account IP allow-list above, never a browser route (app/auth/oauth_endpoint.py)
            return await oauth_endpoint.handle({**scope, "path": path}, receive, send)
        if scope["type"] == "http" and path == "/api/metrics" and scope["method"] == "GET" and parse_qs(scope.get("query_string", b"").decode("latin-1")).get("environment") == ["all"]:
            return await self._metrics_all(scope, receive, send, headers, slug, path)
        if path.startswith("/api/auth/") or path == "/api/auth":
            with rbac.use_environment(slug):
                return await self.auth_app({**scope, "path": path}, receive, send)
        if path == "/api/access-requests" or path.startswith("/api/access-requests/"):
            return await self.auth_app({**scope, "path": path}, receive, send)
        if path == "/api/environments" or path.startswith("/api/environments/"):
            with rbac.use_environment(slug):  # the coarse write gate asks about the environment the caller works in (as for /api/auth above), not about account scope alone
                return await control_api.api(scope, receive, send)
        if scope["type"] == "http" and path.startswith(sp_secrets.WORKSPACE_STYLE + "/"):  # the workspace style of the secrets API names no account: an instance answers it (and checks admin.manage there), unlike the account style below
            return await self._forward(scope, receive, send, headers, slug, path)
        if path == "/api/account" or path.startswith(("/api/account/", *rbac.ACCOUNT_API_PREFIXES)):  # the console and the Databricks style account APIs (`/api/2.1/accounts/{id}/scim/v2`, ...)
            return await control_api.api(scope, receive, send)
        if path == api_ip_access.PREFIX or path.startswith(api_ip_access.PREFIX + "/"):  # the Databricks IP Access Lists API: account wide, so served here, not by an instance
            return await control_api.api({**scope, "path": path}, receive, send)
        if scope["type"] == "websocket":
            return await self._websocket(scope, receive, send, headers, slug, path)
        await self._forward(scope, receive, send, headers, slug, path)

    async def _lifespan(self, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    concurrency.configure(lanes=False, extra=hashgate.slots())
                    await run_in_threadpool(bootstrap.migrate_identity)
                    await run_in_threadpool(auth_store.announce_setup)
                    auth_config.announce_hosts()
                    created = await run_in_threadpool(control.bootstrap_dev, self.manager.instance_base_port)
                    if created:
                        log.info("environment 'dev' now serves the existing workspace data in %s", created["data_root"])
                    await self.manager.boot()
                    await run_in_threadpool(metastore_service.boot)  # shared metastore servers start in the background
                    access_purge.start_scheduler()  # retention of access requests (control plane state, so one scheduler here rather than one per environment)
                except Exception as e:  # noqa: BLE001 - report startup failures to uvicorn instead of dying silently
                    await send({"type": "lifespan.startup.failed", "message": str(e)})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await self.manager.shutdown()
                await self.client.aclose()
                await self.stream_client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _select(scope: dict[str, Any], headers: dict[str, str]) -> tuple[str, str]:
        path = scope["path"]
        if path.startswith(PREFIX):
            slug, _, rest = path[len(PREFIX):].partition("/")
            return slug, "/" + rest
        cookie = ""
        for part in headers.get("cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == control_api.COOKIE:
                cookie = value
        return control_api.selected_slug(cookie, headers.get("x-lakehouse-env")), path

    @staticmethod
    def _cors_headers(headers: dict[str, str]) -> list[tuple[bytes, bytes]]:
        origin = headers.get("origin", "").rstrip("/")
        if origin and origin in auth_config.allowed_origins():
            return [(b"access-control-allow-origin", origin.encode()), (b"access-control-allow-credentials", b"true"), (b"vary", b"Origin")]
        return []

    async def _respond(self, scope: dict[str, Any], receive: Any, send: Any, status: int, body: dict[str, Any], extra: dict[str, str] | None = None) -> None:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        response = JSONResponse(body, status_code=status, headers=extra)
        response.raw_headers.extend(self._cors_headers(headers))
        await response(scope, receive, send)

    async def _metrics_all(self, scope: dict[str, Any], receive: Any, send: Any, headers: dict[str, str], slug: str, path: str) -> None:
        """`GET /api/metrics?environment=all`: the metrics of every running environment in one Prometheus document, each sample labelled with its
        environment. The caller is authenticated here and each instance decides whether they hold `metrics.read` there; environments that refuse are left out."""
        res = await self._authenticate(scope, headers, slug, path)
        if res.error:
            return await self._respond(scope, receive, send, res.error[0], {"detail": res.error[1], **(res.extra or {})})
        parts: dict[str, str] = {}
        states: dict[str, str] = {}
        for env in control.list_envs():
            status = self.manager.status(env["slug"])["status"]
            states[env["slug"]] = status
            if status != "running":
                continue
            try:
                r = await self.manager.call(env["slug"], "GET", "/api/metrics", principal=res.principal["id"] if res.principal else None, via=res.via or "session",
                                            timeout=15.0, token=res.token)
            except (RuntimeError, httpx.HTTPError):
                continue
            if r.status_code == 200:
                parts[env["slug"]] = r.text
        if not parts:
            return await self._respond(scope, receive, send, 403, {"detail": "You need the metrics.read permission in at least one running environment."})
        body = await run_in_threadpool(ops_metrics.merge, parts, states)
        response = Response(body, media_type="text/plain; version=0.0.4; charset=utf-8", headers={"Cache-Control": "no-store"})
        response.raw_headers.extend(self._cors_headers(headers))
        await response(scope, receive, send)

    @staticmethod
    def _account_gate(scope: dict[str, Any], headers: dict[str, str], path: str) -> tuple[int, dict[str, Any]] | None:
        """The account's IP access lists: (status, body) to refuse with, else None. Every request and WebSocket is judged on the caller's address (`scope["client"]`,
        resolved once by `app/clientip.py`), whatever credential it carries, sign-in and the token endpoint included. The health check and Delta Sharing (recipients
        have their own address lists) are exempt (`ip_access.exempt`)."""
        client = scope.get("client")
        return ip_access.check(client[0] if client else None, path)

    @staticmethod
    async def _refuse_ws(receive: Any, send: Any) -> None:
        await receive()
        await send({"type": "websocket.close", "code": 4403})

    async def _authenticate(self, scope: dict[str, Any], headers: dict[str, str], slug: str, path: str) -> Resolved:
        """Who is calling, from the cookie, token or kernel credential (the token's address and environment limits are checked here, for `slug`).
        With sign-in switched off every caller is the owner, so there is no principal to forward."""
        hosted_mcp = path == HOSTED_MCP and "authorization" in headers  # /mcp checks its own bearer token, but the account rules (assigned workspaces, second factor) still apply to its caller
        if auth_config.enabled() and path in SOFT_PATHS:  # the browser's error events: a session is attached when there is one, anything else is anonymous
            res = await run_in_threadpool(resolve, headers, scope, scope["method"], path, slug)
            return res if res.principal is not None and res.via == "session" else Resolved()
        if not auth_config.enabled() or (is_public(path) and not hosted_mcp):
            return Resolved()
        return await run_in_threadpool(resolve, headers, scope, "GET" if scope["type"] == "websocket" else scope["method"], path, slug)

    def _claim(self, scope: dict[str, Any], headers: dict[str, str], slug: str, res: Resolved) -> str:
        client = scope.get("client")
        return self.manager.claim(slug, principal=res.principal["id"] if res.principal else None, via=res.via, service=res.service, host=headers.get("host"),
                                  scheme="https" if scope.get("scheme") in ("https", "wss") else "http", client=client[0] if client else None, token=res.token, edge=True)

    @staticmethod
    def _principal_gate(principal: dict[str, Any] | None, slug: str, via: str | None) -> tuple[int, dict[str, Any]] | None:
        """Account rules for a signed-in caller: the workspace must admit them, and the account's second-factor policy must be met
        (by browser sessions: API tokens and kernels act for automation, which cannot enrol a factor)."""
        if principal is None:
            return None
        if not account_access.workspace_allowed(principal, slug):
            return 403, {"detail": "You are not assigned to this workspace. Ask an account admin to add you.", "code": "workspace_not_assigned"}
        if via == "session" and account_access.mfa_enrollment_required(principal["id"]):
            return 403, {"detail": "Your account administrator requires a second factor. Add an authenticator app or a passkey in your profile, then sign in again.",
                         "code": "mfa_enrollment_required"}
        return None

    async def _ready(self, slug: str) -> tuple[int, dict[str, Any], dict[str, str]] | None:
        """None when the instance answers; else the error response to give."""
        env = control.find_env(slug)
        if env is None:
            return 404, {"detail": f"unknown environment: {slug}", "code": "environment_unknown"}, {}
        if account_store.is_suspended(slug):
            return 503, {"detail": f"{env['name']} is suspended by an account admin.", "code": "environment_suspended"}, {}
        if await self.manager.ensure(slug, START_WAIT_SECONDS):
            return None
        st = self.manager.status(slug)
        if st["status"] == "starting":
            return 503, {"detail": f"{env['name']} is starting. Try again in a few seconds.", "code": "environment_starting"}, {"Retry-After": "3"}
        return 503, {"detail": f"{env['name']} is not running: {st['last_error'] or 'it was stopped'}", "code": "environment_stopped"}, {"Retry-After": "5"}

    # ------------------------------------------------------------ HTTP

    async def _forward(self, scope: dict[str, Any], receive: Any, send: Any, headers: dict[str, str], slug: str, path: str) -> None:
        res = await self._authenticate(scope, headers, slug, path)
        if res.error:
            return await self._respond(scope, receive, send, res.error[0], {"detail": res.error[1], **(res.extra or {})})
        refused = self._principal_gate(res.principal, slug, res.via)
        if refused:
            return await self._respond(scope, receive, send, *refused)
        not_ready = await self._ready(slug)
        if not_ready:
            return await self._respond(scope, receive, send, *not_ready)
        stream = path.endswith("/stream") or "text/event-stream" in headers.get("accept", "")  # a notifications stream lives for half a minute: it takes no place in the gate and no connection of the request pool
        gate = None if stream else self._gate(slug)
        if gate is None:
            return await self._relay(scope, receive, send, headers, slug, path, res, stream)
        owner = res.principal["id"] if res.principal else (scope.get("client") or ("-",))[0]
        try:
            if "content-length" in headers or "transfer-encoding" in headers or not gate.would_wait():
                await gate.acquire(owner)
            elif not await self._acquire_unless_gone(gate, owner, receive):
                return  # the caller gave up while it waited for a place
        except admission.Refused as r:
            scope.setdefault("state", {})["diag_shed"] = True  # load shedding is the gate doing its job: not a failure to capture in diagnostics
            return await self._respond(scope, receive, send, r.status, {"detail": r.detail, "code": r.code}, {"Retry-After": str(r.retry_after)})
        try:
            await self._relay(scope, receive, send, headers, slug, path, res, stream)
        finally:
            gate.release(owner)

    def _gate(self, slug: str) -> admission.FairGate | None:
        if slug not in self._gates:
            self._gates[slug] = admission.make_gate()
        return self._gates[slug]

    @staticmethod
    async def _acquire_unless_gone(gate: admission.FairGate, owner: str, receive: Any) -> bool:
        """Waits for a place in the gate, but stops waiting (False) when the caller disconnects: an abandoned request must not take a place when its turn comes. Only for requests
        without a body (a body is read later by the forwarding itself)."""
        async def gone() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass

        acquire, left = asyncio.ensure_future(gate.acquire(owner)), asyncio.ensure_future(gone())
        try:
            await asyncio.wait({acquire, left}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            acquire.cancel()
            left.cancel()
            await asyncio.gather(acquire, left, return_exceptions=True)
            raise
        left.cancel()
        if not acquire.done():
            acquire.cancel()
            await asyncio.gather(acquire, return_exceptions=True)
            return False
        acquire.result()  # Refused when the gate would not take it
        if left.done() and not left.cancelled():
            gate.release(owner)  # granted at the moment the caller left
            return False
        return True

    async def _relay(self, scope: dict[str, Any], receive: Any, send: Any, headers: dict[str, str], slug: str, path: str, res: Resolved, stream: bool, *, primary_only: bool = False) -> None:
        """The request, forwarded to the instance and its answer streamed back (the caller holds a place in the gate unless it is a stream). With `LAKEHOUSE_WORKERS` > 1 the
        process that serves it is chosen by `Manager.route`; a front that does not accept the connection costs one retry on the primary, never an error."""
        client = self.stream_client if stream else self.client
        port, worker_name, worker = (control.get_env(slug)["instance_port"], "primary", None) if primary_only else self.manager.route(slug, scope["method"], path)
        out = [(k, v) for k, v in headers.items() if k not in _DROP_REQUEST]
        peer = scope.get("client")
        out += [("host", f"127.0.0.1:{port}"), ("x-forwarded-for", peer[0] if peer else "127.0.0.1"),
                ("x-forwarded-host", headers.get("host", "")), ("x-forwarded-proto", scope.get("scheme", "http")),
                ("x-lakehouse-proxy", self._claim(scope, headers, slug, res))]
        out = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in out]  # decoded as latin-1 above; httpx encodes a str as ASCII and would 500 on any byte above 127 (a non-ASCII bearer token)
        query = scope.get("query_string", b"").decode("latin-1")
        url = f"http://127.0.0.1:{port}{quote(path, safe=_PATH_SAFE)}" + (f"?{query}" if query else "")  # `path` is decoded: a NUL byte, `?` or `#` in it must not reach httpx as is
        has_body = "content-length" in headers or "transfer-encoding" in headers
        body_done = asyncio.Event()
        if not has_body:
            body_done.set()

        async def request_body():
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    break
                if chunk := message.get("body", b""):
                    yield chunk
                if not message.get("more_body"):
                    break
            body_done.set()

        async def watch_disconnect() -> None:
            await body_done.wait()
            while (await receive())["type"] != "http.disconnect":
                pass

        with self.manager.inflight(slug, worker):
            request = client.build_request(scope["method"], url, headers=out, content=request_body() if has_body else None)
            # Wait for the instance's response headers, but give the connection back as soon as the caller goes away: an abandoned
            # request to a slow or frozen instance would otherwise hold one of the pool's connections until the instance answered.
            send_task, gone_task = asyncio.ensure_future(client.send(request, stream=True)), asyncio.ensure_future(watch_disconnect())
            try:
                await asyncio.wait({send_task, gone_task}, return_when=asyncio.FIRST_COMPLETED)
            except BaseException:  # this handler was cancelled
                send_task.cancel()
                gone_task.cancel()
                raise
            caller_left = gone_task.done()
            gone_task.cancel()
            if not send_task.done():
                send_task.cancel()  # the caller left; closing the connection frees its slot in the pool
                await asyncio.gather(send_task, return_exceptions=True)
                return
            try:
                upstream = send_task.result()
                if worker is not None and not has_body and upstream.status_code == 421 and upstream.headers.get("x-lakehouse-retry") == "primary":
                    await upstream.aclose()  # the front has nothing fresh enough to answer from (app/routers/catalog.py `needs_primary`): the primary answers
                    return await self._relay(scope, receive, send, headers, slug, path, res, stream, primary_only=True)
                proxy_hook.mark_forwarded(scope)  # the instance answered: it records this request itself
            except httpx.HTTPError as e:
                if worker is not None and isinstance(e, httpx.ConnectError):  # nothing reached the front: the primary answers instead, and the supervisor replaces the front
                    self.manager.front_failed(slug, worker)
                    return await self._relay(scope, receive, send, headers, slug, path, res, stream, primary_only=True)
                return await self._respond(scope, receive, send, 502, {"detail": f"the {slug} environment did not answer: {e}", "code": "environment_unreachable"})
            try:
                if caller_left:
                    return
                await send({"type": "http.response.start", "status": upstream.status_code,
                            "headers": [*((k, v) for k, v in upstream.headers.raw if k.decode("latin-1").lower() not in _DROP_RESPONSE), (b"x-lakehouse-worker", worker_name.encode())]})

                async def pump() -> None:
                    async for chunk in upstream.aiter_raw():
                        await send({"type": "http.response.body", "body": chunk, "more_body": True})
                    await send({"type": "http.response.body", "body": b"", "more_body": False})

                pump_task, watch_task = asyncio.create_task(pump()), asyncio.create_task(watch_disconnect())
                try:
                    done, _pending = await asyncio.wait({pump_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in (pump_task, watch_task):
                        t.cancel()
                if pump_task in done:
                    pump_task.result()
            finally:
                await upstream.aclose()

    # ------------------------------------------------------------ WebSocket

    async def _websocket(self, scope: dict[str, Any], receive: Any, send: Any, headers: dict[str, str], slug: str, path: str) -> None:
        await receive()  # websocket.connect
        origin = headers.get("origin")
        if origin and not origin_ok(headers, scope):
            return await send({"type": "websocket.close", "code": 4403})
        res = await self._authenticate(scope, headers, slug, path)
        if res.error:
            return await send({"type": "websocket.close", "code": 4401 if res.error[0] == 401 else 4403})
        if self._principal_gate(res.principal, slug, res.via):  # the same account rules as for HTTP: assigned workspace, second factor enrolled
            return await send({"type": "websocket.close", "code": 4403})
        if await self._ready(slug):
            return await send({"type": "websocket.close", "code": 1013})
        extra = [(k, v) for k, v in headers.items() if k not in _WS_SKIP]
        extra += [("x-forwarded-for", (scope.get("client") or ("127.0.0.1",))[0]), ("x-forwarded-host", headers.get("host", "")),
                  ("x-lakehouse-proxy", self._claim(scope, headers, slug, res))]
        query = scope.get("query_string", b"").decode("latin-1")
        url = f"ws://127.0.0.1:{control.get_env(slug)['instance_port']}{quote(path, safe=_PATH_SAFE)}" + (f"?{query}" if query else "")
        wanted = [p.strip() for p in headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
        try:
            upstream = await websockets.connect(url, additional_headers=extra, origin=origin, subprotocols=wanted or None, max_size=None,
                                                open_timeout=15, ping_interval=None)
        except (OSError, websockets.exceptions.WebSocketException, asyncio.TimeoutError):
            return await send({"type": "websocket.close", "code": 1011})
        with self.manager.inflight(slug):
            tasks: list[asyncio.Task[None]] = []
            try:
                await send({"type": "websocket.accept", "subprotocol": upstream.subprotocol})

                async def client_to_upstream() -> None:
                    while True:
                        message = await receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        if message.get("text") is not None:
                            await upstream.send(message["text"])
                        elif message.get("bytes") is not None:
                            await upstream.send(message["bytes"])

                async def upstream_to_client() -> None:
                    try:
                        async for data in upstream:
                            await send({"type": "websocket.send", **({"text": data} if isinstance(data, str) else {"bytes": data})})
                    except websockets.exceptions.ConnectionClosed:
                        pass
                    await send({"type": "websocket.close", "code": upstream.close_code if upstream.close_code and upstream.close_code < 5000 else 1011})

                tasks = [asyncio.create_task(client_to_upstream()), asyncio.create_task(upstream_to_client())]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:  # also when the accept fails or this handler is cancelled: the upstream socket must never outlive the caller's
                for t in tasks:
                    t.cancel()
                await upstream.close()
