# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""ASGI middleware enforcing authentication and role-based access on /api/*.

Credentials, in order: bearer API token (settings store), kernel credential (POST on the paths in KERNEL_POSTS only), the hosted-app
SQL hook (POST /api/apps/sql, loopback callers without an Origin header only), and the HttpOnly session cookie.
Cookie requests that change state must carry an allowed Origin (CSRF defence on top of SameSite=Lax).

Roles map to methods (see rbac.route_denial): every signed-in user may use GET/HEAD; changing anything needs a role with catalog.write or
sql.execute (Editor, Admin) and, for engines, warehouses and the AI gateway, the matching management permission.
"""
import re
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlparse

from itsdangerous import BadSignature, URLSafeTimedSerializer
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.account import policies
from app.auth import appframe, config, rbac, scopes, store, tokens
from app.diagnostics import context as diag_context
from app.stores import settings as settings_store

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# /api/webhooks/git/ is authenticated by the per-repository webhook signature (see app.git.webhooks), not by a session.
# /api/sharing/delta/ is the Delta Sharing protocol: recipients send their own bearer token (or a signed file URL), checked in app.sharing.server.
# /api/sql/function-callback is the document functions of a dbt run (app.docintel.sqlfuncs.callbacks): the credential minted for the run is the proof, checked in the route.
PUBLIC_PREFIXES = ("/api/auth/", "/api/webhooks/git/", "/api/sharing/delta/", "/api/sql/function-callback")
# The two request-access endpoints are the public front door (app.routers.access_requests): anonymous visitors ask for access; nothing there reads an account.
PUBLIC_PATHS = {"/api/health", "/api/access-requests", "/api/access-requests/form"}
# Browsers send their error events here before and after sign-in (app.routers.diagnostics): a signed-in session is attached when there is one, anything else is an anonymous caller.
SOFT_PATHS = {"/api/diagnostics/client-events"}

# The only calls a notebook kernel's credential is accepted for: the sql() helper, secrets.get(), dbutils.notebook.run(), and the governed data
# helpers (dbutils.fs, open_volume(), table(): app.routers.kernel_data).
KERNEL_POSTS = {"/api/sql/execute", "/api/secrets/use", "/api/workspace/notebooks/run-child",
                "/api/kernel/volumes/list", "/api/kernel/volumes/read", "/api/kernel/volumes/stat", "/api/kernel/volumes/write",
                "/api/kernel/volumes/delete", "/api/kernel/volumes/mkdir", "/api/kernel/tables/read"}


def session_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret(), salt="lakehouse-session")


def make_session_cookie(session_id: str) -> str:
    return session_serializer().dumps({"sid": session_id})


def _headers(scope: dict[str, Any]) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}


def session_id_from(headers: dict[str, str]) -> str | None:
    raw = headers.get("cookie")
    if not raw:
        return None
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:  # noqa: BLE001 - malformed Cookie headers are simply not a session
        return None
    morsel = jar.get(config.SESSION_COOKIE)
    if morsel is None:
        return None
    try:
        return session_serializer().loads(morsel.value, max_age=policies.session_absolute_seconds())["sid"]
    except (BadSignature, KeyError, TypeError):
        return None


# A Host header is a name, optionally with a port: letters, digits, dots, hyphens, underscores, or a bracketed IPv6 literal. Anything else (userinfo, spaces,
# a second colon) is never a name this server answers to, so it cannot be steered into a comparison.
_HOST_HEADER = re.compile(r"[a-z0-9._-]+(?::[0-9]{1,5})?|\[[0-9a-f:.]+\](?::[0-9]{1,5})?")
HOST_REFUSED = ("This request used a host name this server is not set up to answer to. An administrator adds the name to LAKEHOUSE_ALLOWED_HOSTS "
                "(or, for the web address people sign in at, to LAKEHOUSE_ORIGINS or LAKEHOUSE_PUBLIC_URL) and restarts the platform.")


def host_allowed(headers: dict[str, str]) -> bool:
    """Is the Host header a name this API is configured to answer to (`config.allowed_hosts`: loopback, the hosts of LAKEHOUSE_ORIGINS, LAKEHOUSE_PUBLIC_URL,
    LAKEHOUSE_API_PUBLIC_URL and LAKEHOUSE_ALLOWED_HOSTS)? The one test every Host value passes before anything trusts it. X-Forwarded-Host is never read:
    the proxy has to pass the public Host on (Caddy does, nginx needs `proxy_set_header Host $host`) or its name has to be listed."""
    host = headers.get("host", "").strip().lower()
    return _HOST_HEADER.fullmatch(host) is not None and host_name(host) in config.allowed_hosts()


def _own_origin(headers: dict[str, str], scope: dict[str, Any]) -> str | None:
    """scheme://Host of this request when Host is a configured name (`host_allowed`), else None: a caller cannot make its own Origin look like ours by sending
    the same Host. The scheme is the connection's: `app.clientip` takes it from X-Forwarded-Proto only when the TCP peer is a trusted proxy."""
    if not host_allowed(headers):
        return None
    return f"{scope.get('scheme', 'http').replace('ws', 'http')}://{headers['host'].strip().lower()}"


def origin_ok(headers: dict[str, str], scope: dict[str, Any]) -> bool:
    """May a cookie request that changes state come from this page? Its Origin has to be one of LAKEHOUSE_ORIGINS, or this API's own origin on a configured Host."""
    origin = headers.get("origin", "").rstrip("/")
    return bool(origin) and (origin in config.allowed_origins() or origin == _own_origin(headers, scope))


def _is_loopback(scope: dict[str, Any]) -> bool:
    client = scope.get("client")
    return client is not None and client[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def is_public(path: str) -> bool:
    return not path.startswith("/api/") or path in PUBLIC_PATHS or path in SOFT_PATHS or path.startswith(PUBLIC_PREFIXES)


class Resolved:
    __slots__ = ("principal", "via", "error", "service", "token", "extra")

    def __init__(self, principal: dict[str, Any] | None = None, via: str | None = None, error: tuple[int, str] | None = None,
                 service: bool = False, token: str | None = None, extra: dict[str, Any] | None = None) -> None:
        """`token` is the id of the API token the credential stands on (a bearer token, or the token a kernel's cell was started with); `extra` is added to an error body."""
        self.principal, self.via, self.error, self.service, self.token, self.extra = principal, via, error, service, token, extra


def _active_principal(pid: str) -> dict[str, Any] | None:
    try:
        p = settings_store.get_principal(pid)
    except settings_store.StoreError:
        return None
    return p if p["active"] else None


def resolve(headers: dict[str, str], scope: dict[str, Any], method: str, path: str, env: str | None = None) -> Resolved:
    """Synchronous (SQLite) credential lookup; run it in a worker thread. `env` is the environment the request is for (the proxy
    passes it; an environment instance defaults to its own)."""
    auth = headers.get("authorization", "")
    if auth:
        scheme, _, token = auth.partition(" ")
        client = scope.get("client")
        try:
            p = settings_store.authenticate_token(token.strip(), client_ip=client[0] if client else None, env=env) if scheme.lower() == "bearer" else None
        except settings_store.TokenDenied as e:
            return Resolved(error=(e.status, str(e)), extra={"code": e.code})
        return Resolved(p, "token", token=p["token"]["id"]) if p else Resolved(error=(401, "Invalid, expired or revoked API token"))
    kernel = headers.get("x-lakehouse-kernel")
    if kernel and method == "POST" and path in KERNEL_POSTS:
        from app.kernel import manager  # local import: the kernel package is optional for the auth module itself
        who = tokens.verify_kernel_credential(kernel, manager.RUN_TIMEOUT + tokens.SLACK_SECONDS, env)
        if who is None:
            return Resolved(error=(401, "Invalid or expired kernel credential"))
        pid, tid = who
        try:
            p = settings_store.principal_for_token(tid, client_ip=None, env=env, check_ip=False) if tid else _active_principal(pid)
        except settings_store.TokenDenied as e:
            return Resolved(error=(e.status, str(e)), extra={"code": e.code})
        if p is None or p["id"] != pid:
            return Resolved(error=(401, "Invalid or expired kernel credential"))
        return Resolved(p, "kernel", token=tid)
    app_id = headers.get("x-lakehouse-app-id", "")
    if method == "POST" and path == "/api/apps/sql" and app_id and "origin" not in headers and _is_loopback(scope):
        if not tokens.verify_app_token(app_id, headers.get("x-lakehouse-app-token", ""), env):
            return Resolved(error=(401, "Invalid app credential. Restart the app so it receives a new LAKEHOUSE_APP_TOKEN."))
        return Resolved(via="app", service=True)
    sid = session_id_from(headers)
    if sid:
        pid = store.session_principal(sid, active=method not in SAFE_METHODS)  # only a request that changes something counts as the person being active
        p = _active_principal(pid) if pid else None
        if p:
            if method not in SAFE_METHODS and not origin_ok(headers, scope):
                return Resolved(error=(403, "Cross-site request blocked: the Origin header is missing or not allowed"))
            why = appframe.refusal(headers, scope.get("scheme", "http"), path)
            if why:
                return Resolved(error=(403, why))
            return Resolved(p, "session")
    return Resolved(error=(401, "Authentication required"))


def resolve_proxied(claim: dict[str, Any]) -> Resolved:
    """An environment instance does not look at cookies or tokens: the proxy already authenticated the caller and signed who it is. A claim made with an
    API token (or a kernel started with one) names the token, which is looked up again here: a revoked token, a rotated one, or one not valid in this
    environment stops working at once, and its scopes come from the store, not from the claim."""
    if claim.get("service"):
        return Resolved(via="app", service=True)
    pid = claim.get("principal")
    if not pid:
        return Resolved(error=(401, "Authentication required"))
    via = claim.get("via") or "session"
    tid = claim.get("token")
    if tid:
        try:
            p = settings_store.principal_for_token(tid, client_ip=claim.get("client"), check_ip=via == "token")
        except settings_store.TokenDenied as e:
            return Resolved(error=(e.status, str(e)), extra={"code": e.code})
        if p is None or p["id"] != pid:
            return Resolved(error=(401, "Invalid, expired or revoked API token"))
        return Resolved(p, via, token=tid)
    if via == "token":
        return Resolved(error=(401, "Authentication required"))  # a token claim without the token id cannot be scoped: refuse it
    p = _active_principal(pid)
    return Resolved(p, via) if p else Resolved(error=(401, "Authentication required"))


def _resolve_request(scope: dict[str, Any], headers: dict[str, str], method: str, path: str) -> Resolved:
    claim = (scope.get("state") or {}).get("proxy")
    return resolve_proxied(claim) if claim is not None else resolve(headers, scope, method, path)


def _scrub_for_proxy(scope: dict[str, Any]) -> None:
    """Hosted apps run user code behind /api/apps/{id}/proxy; never forward our credentials to them."""
    cleaned = []
    for k, v in scope["headers"]:
        name = k.decode("latin-1").lower()
        if name in ("authorization", "x-lakehouse-kernel"):
            continue
        if name == "cookie":
            kept = "; ".join(part.strip() for part in v.decode("latin-1").split(";") if not part.strip().startswith(config.SESSION_COOKIE + "="))
            if not kept:
                continue
            v = kept.encode("latin-1")
        cleaned.append((k, v))
    scope["headers"] = cleaned


class AuthMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket") or not config.enabled():
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET")
        path = scope["path"]
        if scope["type"] == "http" and method == "OPTIONS":
            return await self.app(scope, receive, send)  # CORS preflight carries no credentials
        public = is_public(path)
        if public and not path.startswith(PUBLIC_PREFIXES) and path not in SOFT_PATHS:
            return await self.app(scope, receive, send)
        headers = _headers(scope)
        if public:
            # Auth endpoints accept anonymous callers, but the ones that need a user (/me, /password, /sso) must see who
            # is calling, so attach the principal when the credentials are valid and never reject here.
            res = await run_in_threadpool(_resolve_request, scope, headers, method, path)
            diag_context.bind(scope, res.principal, res.token, res.via)
            grant = scopes.grant_of(res.principal) if res.principal is not None and path in SOFT_PATHS and res.via != "session" else None
            if grant is not None:  # a scoped token is not a browser: it may not use the diagnostics intake (fail closed, like every other route)
                denial = scopes.authorize_route(grant, method, path)
                if denial:
                    await run_in_threadpool(_audit_denied, res.principal, method, path, denial[1])
                    return await self._deny(scope, receive, send, 403, denial[0], {"code": "token_scope", "needs": list(denial[1])})
            if res.principal is not None and (path not in SOFT_PATHS or res.via == "session"):  # only a browser session is a person on the diagnostics intake
                grant = scopes.grant_of(res.principal)
                if grant is not None and path.startswith("/api/auth/"):  # a scoped token may only ask who it is and read the scope registry here
                    denial = scopes.authorize_route(grant, method, path)
                    if denial:
                        await run_in_threadpool(_audit_denied, res.principal, method, path, denial[1])
                        return await self._deny(scope, receive, send, 403, denial[0], {"code": "token_scope", "needs": list(denial[1])})
                scope.setdefault("state", {}).update(principal=res.principal, auth_via=res.via)
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket" and headers.get("origin") and not origin_ok(headers, scope):
            return await self._deny(scope, receive, send, 403, "Cross-site WebSocket blocked")
        res = await run_in_threadpool(_resolve_request, scope, headers, "GET" if scope["type"] == "websocket" else method, path)
        diag_context.bind(scope, res.principal, res.token, res.via)
        if res.error:
            return await self._deny(scope, receive, send, *res.error, res.extra or None)
        audited = False
        if res.principal is not None:
            grant = scopes.grant_of(res.principal)
            if grant is not None:
                denial = scopes.authorize_route(grant, "WS" if scope["type"] == "websocket" else method, path)
                if denial:
                    diag_context.denied("token_scope", denial[0])
                    await run_in_threadpool(_audit_denied, res.principal, method, path, denial[1])
                    return await self._deny(scope, receive, send, 403, denial[0], {"code": "token_scope", "needs": list(denial[1])})
                audited = scope["type"] == "http" and scopes.sensitive(method, path)
            reason = await run_in_threadpool(rbac.authorize_request, res.principal["id"], method, path)
            if reason:
                diag_context.denied("permission", reason)
                await run_in_threadpool(_audit_denied, res.principal, method, path)
                return await self._deny(scope, receive, send, 403, reason)
            scope.setdefault("state", {})["principal"] = res.principal
        scope.setdefault("state", {})["auth_via"] = res.via
        if path.startswith("/api/apps/") and "/proxy" in path:
            _scrub_for_proxy(scope)
        if not audited:
            return await self.app(scope, receive, send)
        status = {"code": 500}

        async def capture(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            await run_in_threadpool(_audit_token_use, res.principal, method, path, status["code"])

    @staticmethod
    async def _deny(scope: dict[str, Any], receive: Any, send: Any, status: int, detail: str, extra: dict[str, Any] | None = None) -> None:
        if scope["type"] == "websocket":
            await receive()  # the connect message
            await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403})
            return
        await JSONResponse({"detail": detail, **(extra or {})}, status_code=status)(scope, receive, send)


def _audit_denied(principal: dict[str, Any], method: str, path: str, needs: tuple[str, ...] | None = None) -> None:
    details: dict[str, Any] = {"method": method, "path": path}
    grant = scopes.grant_of(principal)
    if grant is not None:
        details.update(token_id=grant.token_id, scopes=_scope_list(principal), needs=list(needs or ()))
    settings_store.record_audit(principal["username"], "token.denied" if grant is not None and needs is not None else "permission.denied", details=details,
                                outcome="denied", actor_id=principal["id"])


def _scope_list(principal: dict[str, Any]) -> list[str]:
    info = principal["token"]
    return ["legacy"] if info["legacy"] else info["scopes"]


def _audit_token_use(principal: dict[str, Any], method: str, path: str, status: int) -> None:
    """A request made with a token that changes something or touches administration or secrets: who (the owner), which token, which scopes, the outcome."""
    settings_store.record_audit(principal["username"], "token.use", "token", principal["token"]["id"], None,
                                {"method": method, "path": path, "status": status, "token_id": principal["token"]["id"], "scopes": _scope_list(principal)},
                                outcome="success" if status < 400 else "failed", actor_id=principal["id"])


def host_name(host_header: str) -> str:
    """The host name of a Host header value, lower-cased, without port or IPv6 brackets."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1:].partition("]")[0]
    return host.partition(":")[0]


def origin_trusted_unauthenticated(headers: dict[str, str], scope: dict[str, Any]) -> bool:
    """With sign-in off: may a browser page at this Origin make a state-changing request? A request with no Origin is not from a browser page
    (curl, scripts, kernels, hosted apps) and is allowed. Otherwise the Origin must be an allowed origin, this API's own, or on a host name
    that points at this machine (any port, so the web app works at localhost:3000 or 127.0.0.1:3000). A page on another site, or the opaque
    origin "null", is refused."""
    origin = headers.get("origin", "").strip().rstrip("/")
    if not origin:
        return True
    if origin in config.allowed_origins() or origin == _own_origin(headers, scope):
        return True
    try:
        parsed = urlparse(origin)
        return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in config.allowed_hosts()
    except ValueError:
        return False


class HostGuardMiddleware:
    """Refuses a Host header that is not a configured name (`host_allowed`) with 400 and the setting to change, before anything else runs: DNS rebinding pages
    and a forged Host cannot reach the API, and nothing downstream that reads the Host (links, the own-origin test) sees a name nobody configured. At the edge
    (`edge=True`, the control-plane proxy, which every request to a running platform passes) this holds with sign-in on and off. A standalone API process checks it
    only with sign-in off, where it also refuses a state-changing request or WebSocket whose Origin is not trusted (cross-site request defence); with sign-in on,
    credentials and the session Origin check (`origin_ok`) decide."""

    def __init__(self, app: Any, *, edge: bool = False) -> None:
        self.app, self.edge = app, edge

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        signed_in = config.enabled()
        if scope["type"] not in ("http", "websocket") or (signed_in and not self.edge):
            return await self.app(scope, receive, send)
        headers = _headers(scope)
        if not host_allowed(headers):
            return await self._refuse(scope, receive, send, 400, HOST_REFUSED, {"code": "host_not_allowed", "setting": "LAKEHOUSE_ALLOWED_HOSTS"})
        if not signed_in and (scope["type"] == "websocket" or scope.get("method", "GET") not in SAFE_METHODS) and not origin_trusted_unauthenticated(headers, scope):
            return await self._refuse(scope, receive, send, 403, "Cross-site request blocked: the Origin header is not an allowed origin")
        return await self.app(scope, receive, send)

    @staticmethod
    async def _refuse(scope: dict[str, Any], receive: Any, send: Any, status: int, detail: str, extra: dict[str, Any] | None = None) -> None:
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 4403})
        await JSONResponse({"detail": detail, **(extra or {})}, status_code=status)(scope, receive, send)
